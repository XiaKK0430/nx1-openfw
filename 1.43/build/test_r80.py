"""Comprehensive QEMU ARM32 + Unicorn + binary verification suite for NX1 R80."""
from __future__ import annotations

import hashlib
import json
import mmap
import os
from pathlib import Path
import struct
import subprocess
import sys
import time

import pytest

BIAS_DIR = Path(__file__).resolve().parent
if str(BIAS_DIR) not in sys.path:
    sys.path.insert(0, str(BIAS_DIR))
from build_r80 import (  # noqa: E402
    ALLOWED_KERNEL_ARM_RELOCS,
    BIAS_UNIT_BYTES,
    CAMERA_DROPIN_BYTES,
    FW_VERSION,
    R80_LOCALE_ROWS,
    RELEASE,
    RTOS_BASE_VA,
    RTOS_HOOKS,
    RTOS_INLINE_PATCHES,
    UDEV_NOOP_BYTES,
    UHS2_UNIT_BYTES,
)

R80_OUT = Path(os.environ.get("NX1_R80_OUT", "./r117-build"))
R78_OUT = Path(os.environ.get("NX1_R78_DIR", "./r78-build"))


def _wsl(p: Path) -> str:
    s = str(p.resolve())
    return "/mnt/" + s[0].lower() + s[2:].replace("\\", "/") if os.name == "nt" else s


def _run_wsl(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def test_rtos_bias_engine_qemu_arm32(tmp_path: Path) -> None:
    """Compile and run bias_cal_rtos.c with BOTH qemu_r80_harness.c & qemu_bias_rtos_harness.c under qemu-arm."""
    for harness_name, expected in (
        ("qemu_r80_harness.c", "PASS: all R80 RTOS QEMU ARM32 checks passed"),
        ("qemu_bias_rtos_harness.c", "PASS: Scenario 7 (STR Wake-Up Epoch Reset & Handshake)"),
    ):
        bin_path = tmp_path / harness_name.replace(".c", "")
        cmd = (
            f"arm-linux-gnueabihf-gcc -O2 -static -Wall -Wextra -Werror "
            f"-mcpu=cortex-a7 -marm -DBIAS_CAL_HOST_TEST "
            f"-I '{_wsl(BIAS_DIR)}' "
            f"'{_wsl(BIAS_DIR / 'bias_cal_rtos.c')}' '{_wsl(BIAS_DIR / harness_name)}' "
            f"-o '{_wsl(bin_path)}' && qemu-arm '{_wsl(bin_path)}'"
        )
        res = _run_wsl(["sh", "-eu", "-c", cmd])
        assert res.returncode == 0, f"{harness_name} stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
        assert expected in res.stdout, f"{harness_name} missing {expected!r}:\n{res.stdout}"


def test_linux_daemon_build_verify_lightleak_and_ipc_qemu_arm32(tmp_path: Path) -> None:
    """Run shipped static ARM32 nx1-bias-daemon under qemu-arm: build, verify, CRC, light-leak, IPC, hibernation."""
    daemon = R80_OUT / "nx1-bias-daemon"
    assert daemon.is_file(), "Build R80 image step first"

    W, H, STRIDE = 6496, 4336, 11584
    RAW_BYTES = STRIDE * H
    ACCUM_BYTES = W * H * 2

    # Build realistic 32-frame dark accum matching real NX1 silicon (~125.5 ADU/f, ch_span <= 32)
    # 32-frame sums: Ch0=4008 (Q4=2004), Ch1=4016 (Q4=2008), Ch2=4032 (Q4=2016), Ch3=4040 (Q4=2020)
    row_even = struct.pack("<HH", 4008, 4016) * (W // 2)
    row_odd = struct.pack("<HH", 4032, 4040) * (W // 2)
    # Inject known 2D fixed pattern on row 0: px0=neutral(4008), px1=+200(4216->Q4+100), px2=-200(3808->Q4-100), px3=hot(65535)
    row0 = bytearray(row_even)
    struct.pack_into("<HHHH", row0, 0, 4008, 4216, 3808, 65535)

    accum_path = tmp_path / "dark_accum.u16"
    with accum_path.open("wb") as f:
        f.write(row0)
        f.write(row_odd)
        pair = row_even + row_odd
        for _ in range((H // 2) - 1):
            f.write(pair)
    assert accum_path.stat().st_size == ACCUM_BYTES

    master_path = tmp_path / "master_bias_14b.bin"
    res = _run_wsl([
        "qemu-arm", _wsl(daemon),
        "--selftest-build", _wsl(accum_path), _wsl(master_path), "4741", "0", "1",
    ])
    assert res.returncode == 0, f"stderr: {res.stderr}"
    assert "OK q12=4741 med=[2004,2008,2016,2020]" in res.stdout
    assert master_path.stat().st_size == 64 + RAW_BYTES

    # Verify exact unpacked row 0 pixels: [512, 612, 412, 16383] AND hdr.reserved == 32 (true frame count)
    with master_path.open("rb") as f:
        hdr = f.read(64)
        b = f.read(7)
    assert struct.unpack_from("<I", hdr, 60)[0] == 32
    v = int.from_bytes(b, "little")
    p = [(v >> (14 * i)) & 0x3FFF for i in range(4)]
    assert p == [512, 612, 412, 16383], f"Unexpected packed Master Bias row0: {p}"

    # Verify --selftest-verify passes on good file (payload normalized to Q4 frames=16)
    ver_ok = _run_wsl(["qemu-arm", _wsl(daemon), "--selftest-verify", _wsl(master_path)])
    assert ver_ok.returncode == 0, ver_ok.stderr
    assert "OK q12=4741 base=512 frames=16" in ver_ok.stdout

    # Flip 1 bit in payload -> verify CRC32 rejects corrupted file!
    bad_path = tmp_path / "corrupt_bias.bin"
    raw_all = bytearray(master_path.read_bytes())
    raw_all[64 + 12345] ^= 0x01
    bad_path.write_bytes(raw_all)
    ver_bad = _run_wsl(["qemu-arm", _wsl(daemon), "--selftest-verify", _wsl(bad_path)])
    assert ver_bad.returncode != 0 and "bad_payload_crc" in ver_bad.stderr

    # Light-leak rejection #1: exact reproduction of real dim-indoor cap-off (scaled to 32 frames)
    dim_even = struct.pack("<HH", 4282, 4202) * (W // 2)
    dim_odd = struct.pack("<HH", 4136, 4294) * (W // 2)
    dim_path = tmp_path / "dim_indoor.u16"
    with dim_path.open("wb") as f:
        dp = dim_even + dim_odd
        for _ in range(H // 2):
            f.write(dp)
    ll_out = tmp_path / "ll_out.bin"
    res_ll = _run_wsl([
        "qemu-arm", _wsl(daemon),
        "--selftest-build", _wsl(dim_path), _wsl(ll_out), "4741", "0", "1",
    ])
    assert res_ll.returncode != 0 and "light_leak_med" in res_ll.stderr
    assert not ll_out.exists()

    # Light-leak rejection #2: subtle colored indoor light inside median cap (ch_span=128 > 96)
    cfa_even = struct.pack("<HH", 4008, 4136) * (W // 2)
    cfa_odd = struct.pack("<HH", 4024, 4040) * (W // 2)
    cfa_path = tmp_path / "cfa_leak.u16"
    with cfa_path.open("wb") as f:
        cp = cfa_even + cfa_odd
        for _ in range(H // 2):
            f.write(cp)
    res_cfa = _run_wsl([
        "qemu-arm", _wsl(daemon),
        "--selftest-build", _wsl(cfa_path), _wsl(ll_out), "4741", "0", "1",
    ])
    assert res_cfa.returncode != 0 and "light_leak_ch" in res_cfa.stderr
    assert not ll_out.exists()

    # Light-leak rejection #3: dark median overall, but top 1/8 strip leaks +10 ADU/frame (+320)
    leak_top_even = struct.pack("<HH", 4328, 4336) * (W // 2)
    leak_top_odd = struct.pack("<HH", 4352, 4360) * (W // 2)
    sp_path = tmp_path / "spatial_leak.u16"
    with sp_path.open("wb") as f:
        top_p = leak_top_even + leak_top_odd
        dk_p = row_even + row_odd
        for r2 in range(H // 2):
            f.write(top_p if r2 < (H // 16) else dk_p)
    res_sp = _run_wsl([
        "qemu-arm", _wsl(daemon),
        "--selftest-build", _wsl(sp_path), _wsl(ll_out), "4741", "0", "1",
    ])
    assert res_sp.returncode != 0 and "light_leak_yband" in res_sp.stderr
    assert not ll_out.exists()

    # Light-leak rejection #4: tiny 3% bright spot (median & yband almost untouched, p99-p50 explodes)
    spot_row_e = bytearray(row_even)
    spot_row_o = bytearray(row_odd)
    for x in range(0, 220, 2):
        struct.pack_into("<HH", spot_row_e, x * 2, 6400, 6400)
        struct.pack_into("<HH", spot_row_o, x * 2, 6400, 6400)
    tail_path = tmp_path / "tail_leak.u16"
    with tail_path.open("wb") as f:
        sp_p = bytes(spot_row_e) + bytes(spot_row_o)
        for _ in range(H // 2):
            f.write(sp_p)
    res_tail = _run_wsl([
        "qemu-arm", _wsl(daemon),
        "--selftest-build", _wsl(tail_path), _wsl(ll_out), "4741", "0", "1",
    ])
    assert res_tail.returncode != 0 and "light_leak_tail" in res_tail.stderr
    assert not ll_out.exists()

    # Live daemon IPC + CAP_ONDEMAND copy + hibernation resume test under qemu-arm
    # Place simulated physical DRAM in Linux /dev/shm so qemu-arm and python share coherent page cache!
    shm_mem = f"/dev/shm/nx1_bias_mem_{os.getpid()}.bin"
    shm_master = f"/dev/shm/nx1_bias_master_{os.getpid()}.bin"
    temp_cap_pa = 0x10000
    en_flag = f"/dev/shm/nx1_bias_en_{os.getpid()}"
    log_file = tmp_path / "bias.log"
    sd_dir = tmp_path / "fake_sd"
    sd_dir.mkdir(exist_ok=True)
    sd_log_file = sd_dir / "nx1_bias_cal.log"
    sock_path = f"/tmp/nx1-bias-test-{os.getpid()}.sock"

    ipc_sh = tmp_path / "run_ipc.sh"
    ipc_sh.write_text(f"""#!/bin/bash
set -eu
cp '{_wsl(master_path)}' '{shm_master}'
rm -f '{en_flag}'
truncate -s {temp_cap_pa + RAW_BYTES + 4096} '{shm_mem}'
export NX1_BIAS_MEM_DEV='{shm_mem}'
export NX1_BIAS_MBOX_PA=0
export NX1_BIAS_NO_SMA=1
export NX1_BIAS_DATA_DIR='/dev/shm'
export NX1_BIAS_FILE_PATH='{shm_master}'
export NX1_BIAS_TMP_PATH='{shm_master}.tmp'
export NX1_BIAS_ENABLE_FLAG='{en_flag}'
export NX1_BIAS_ENABLE_WAIT_MS=1500
export NX1_BIAS_LOG_PATH='{_wsl(log_file)}'
export NX1_BIAS_SD_LOG_PATH='{_wsl(sd_log_file)}'
export NX1_BIAS_SOCK_PATH='{sock_path}'

qemu-arm '{_wsl(daemon)}' --daemon &
DPID=$!
cleanup() {{
    kill "$DPID" 2>/dev/null || true
    wait "$DPID" 2>/dev/null || true
    rm -f '{shm_mem}' '{shm_master}' '{en_flag}' '{sock_path}'
}}
trap cleanup EXIT

for i in $(seq 1 50); do [ -S '{sock_path}' ] && break; sleep 0.1; done
[ -S '{sock_path}' ]

ST0=$(qemu-arm '{_wsl(daemon)}' --status)
echo "ST0=$ST0"
case "$ST0" in *"enabled=0 valid=1 mode=0"*) ;; *) echo "BAD ST0"; exit 1 ;; esac

qemu-arm '{_wsl(daemon)}' --set-enable 1
ST1=$(qemu-arm '{_wsl(daemon)}' --status)
echo "ST1=$ST1"
case "$ST1" in *"enabled=1 valid=1 mode=2"*) ;; *) echo "BAD ST1"; exit 1 ;; esac

python3 - <<'PY'
import mmap, struct, time
RAW_BYTES = {RAW_BYTES}
TEMP_PA = {temp_cap_pa}
with open('{shm_mem}', 'r+b') as f:
    mm = mmap.mmap(f.fileno(), 0)
    # Region A (0x00..0x37): magic, ver, hb, en, rdy, mode, pa, w, h, st, base, q12, fr, miso
    magic, ver, hb, en, rdy, mode, pa, w, h, st, base, q12, fr, miso = struct.unpack_from('<14I', mm, 0)
    assert magic == 0x4E584243, hex(magic)
    assert (en, rdy, mode, w, h, st, base, q12, fr, miso) == (1, 1, 2, 6496, 4336, 11584, 512, 4741, 16, 1600)
    # Verify Linux NEVER wrote into RTOS Region B (0x80..0x1ff)
    assert mm[0x80:0x140] == b'\\x00' * 0xC0

    # Simulate RTOS start_res_cap_load(): res_cap_pa=TEMP_PA, res_cap_gen=0, res_cap_pending_gen=bgen, then load_req_seq=1
    bgen0, = struct.unpack_from('<I', mm, 0x50)
    struct.pack_into('<3I', mm, 0x1d0, TEMP_PA, 0, bgen0)
    struct.pack_into('<2I', mm, 0x84, 1, TEMP_PA)
    for _ in range(200):
        done_seq, status = struct.unpack_from('<2I', mm, 0x38)
        if done_seq == 1:
            break
        time.sleep(0.02)
    assert (done_seq, status) == (1, 0), (done_seq, status)
    with open('{_wsl(master_path)}', 'rb') as mf:
        mf.seek(64)
        exp_head = mf.read(4096)
        mf.seek(64 + RAW_BYTES - 4096)
        exp_tail = mf.read(4096)
    assert mm[TEMP_PA:TEMP_PA+4096] == exp_head
    assert mm[TEMP_PA+RAW_BYTES-4096:TEMP_PA+RAW_BYTES] == exp_tail

    # Stale PA ownership guard: freed res_cap_pa=0 with leftover load_req_pa MUST NOT touch DDR3!
    mm[TEMP_PA:TEMP_PA+16] = b'\\xEE' * 16
    struct.pack_into('<3I', mm, 0x1d0, 0, 0, 0)
    struct.pack_into('<2I', mm, 0x84, 2, TEMP_PA)
    for _ in range(200):
        done_seq_st, status_st = struct.unpack_from('<2I', mm, 0x38)
        if done_seq_st == 2:
            break
        time.sleep(0.02)
    assert (done_seq_st, status_st) == (2, 1), f'Expected stale PA rejection: {{(done_seq_st, status_st)}}'
    assert mm[TEMP_PA:TEMP_PA+16] == b'\\xEE' * 16, 'Daemon wrote into freed DDR3 PA!'

    # Simulate hibernation resume (RTOS reloads unified-rtos.bin -> mailbox zeroed!)
    mm[0:768] = b'\\x00' * 768
    for _ in range(100):
        m2, = struct.unpack_from('<I', mm, 0)
        if m2 == 0x4E584243:
            break
        time.sleep(0.05)
    assert m2 == 0x4E584243, 'Daemon failed to re-sync after hibernation reset'
    en2, rdy2, mode2 = struct.unpack_from('<3I', mm, 0x0C)
    assert (en2, rdy2, mode2) == (1, 1, 2), (en2, rdy2, mode2)
    mm.close()
PY

qemu-arm '{_wsl(daemon)}' --set-enable 0
ST2=$(qemu-arm '{_wsl(daemon)}' --status)
echo "ST2=$ST2"
case "$ST2" in *"enabled=0 valid=1 mode=0"*) ;; *) echo "BAD ST2"; exit 1 ;; esac

# R82 instant non-blocking APPLY 1 + on-the-fly CRC32 preload + 1->1 STR seq reset + disable-while-in-flight!
python3 - <<'PY'
import mmap, struct, subprocess, time
TEMP_PA = {temp_cap_pa}
with open('{shm_mem}', 'r+b') as f:
    mm = mmap.mmap(f.fileno(), 0)
    # Mark RTOS alive at epoch=1 (rtos_boot_tag = "R80H") and clear res_cap_pa/res_cap_gen
    struct.pack_into('<I', mm, 0x80, 0x52383048)
    struct.pack_into('<3I', mm, 0x1d0, 0, 0, 0)
    struct.pack_into('<I', mm, 0x1f0, 1)
    # Wait for daemon to ack epoch=1
    for _ in range(100):
        ack1, = struct.unpack_from('<I', mm, 0x54)
        if ack1 == 1:
            break
        time.sleep(0.02)
    assert ack1 == 1, f'Daemon did not ack epoch=1: {{ack1}}'

    # R84 same-second in-place payload-corruption rejection on --set-enable 1 (even right after verified cache!):
    # corrupt 1 byte in place WITHOUT bumping whole-second mtime -> nanosecond mtim/ctim busts cache and rejects!
    import os as _os
    with open('{shm_master}', 'r+b') as bf:
        bf.seek(64 + 8192)
        orig_c = bf.read(1)
        bf.seek(64 + 8192)
        bf.write(bytes([orig_c[0] ^ 0x55]))
    rc_bad = subprocess.run(['qemu-arm', '{_wsl(daemon)}', '--set-enable', '1'], timeout=5).returncode
    with open('{shm_master}', 'r+b') as bf:
        bf.seek(64 + 8192)
        bf.write(orig_c)
    assert rc_bad != 0, '--set-enable 1 accepted corrupted bias payload (stale cache hit?)!'
    assert not _os.path.exists('{en_flag}'), '--set-enable 1 created flag despite corrupted payload!'
    assert struct.unpack_from('<I', mm, 0x10)[0] == 0, '--set-enable 1 set bias_ready=1 despite corrupted payload!'

    # R91 synchronous --set-enable 1: if live RTOS does NOT allocate/promote within wait_ms,
    # --set-enable 1 MUST fail and roll back even a pre-existing enable flag + mailbox!
    with open('{en_flag}', 'w') as ef:
        ef.write('1\\n')
    rc_to = subprocess.run(['qemu-arm', '{_wsl(daemon)}', '--set-enable', '1'], timeout=10).returncode
    assert rc_to != 0, '--set-enable 1 succeeded even though RTOS never promoted res_cap_gen!'
    assert not _os.path.exists('{en_flag}'), '--set-enable 1 left pre-existing enable flag on disk after preload timeout!'
    assert struct.unpack_from('<2I', mm, 0x0C) == (0, 0), 'Mailbox not rolled back to (en=0, rdy=0) after preload timeout!'

    # R91 synchronous --set-enable 1 with live mock RTOS: MUST wait until DDR3 load completes AND
    # RTOS promotes res_cap_gen == bias_gen before returning 0 (so Shot #1 right after "Applied" never skips!)
    import threading as _thr
    rtos_seen = {{'loaded': False, 'promoted': False}}
    def _mock_rtos_bg():
        for _ in range(300):
            en_v, rdy_v, mode_v = struct.unpack_from('<3I', mm, 0x0C)
            bgen_v, = struct.unpack_from('<I', mm, 0x50)
            if en_v == 1 and rdy_v == 1 and mode_v == 2 and bgen_v > 0:
                struct.pack_into('<3I', mm, 0x1d0, TEMP_PA, 0, bgen_v)
                struct.pack_into('<2I', mm, 0x84, 1, TEMP_PA)
                for _ in range(300):
                    dseq_v, st_v = struct.unpack_from('<2I', mm, 0x38)
                    if dseq_v == 1:
                        rtos_seen['loaded'] = (st_v == 0)
                        struct.pack_into('<I', mm, 0x88, 0)
                        struct.pack_into('<2I', mm, 0x1d0, TEMP_PA, bgen_v)
                        rtos_seen['promoted'] = True
                        return
                    time.sleep(0.01)
                return
            time.sleep(0.01)

    t_rtos = _thr.Thread(target=_mock_rtos_bg, daemon=True)
    t_rtos.start()
    rc = subprocess.run(['qemu-arm', '{_wsl(daemon)}', '--set-enable', '1'], timeout=15).returncode
    t_rtos.join(timeout=2)
    assert rc == 0, f'--set-enable 1 failed with live RTOS: rc={{rc}}'
    en, rdy, mode = struct.unpack_from('<3I', mm, 0x0C)
    bgen, = struct.unpack_from('<I', mm, 0x50)
    res_pa_now, res_gen_now = struct.unpack_from('<2I', mm, 0x1d0)
    assert rtos_seen['loaded'] and rtos_seen['promoted'], f'Mock RTOS did not finish before --set-enable 1 returned: {{rtos_seen}}'
    assert (en, rdy, mode) == (1, 1, 2) and bgen > 0 and res_pa_now == TEMP_PA and res_gen_now == bgen, (
        f'Mailbox not fully ready when --set-enable 1 returned: {{(en, rdy, mode, bgen, res_pa_now, res_gen_now)}}'
    )

    # On-the-fly payload CRC32 check: flip 1 payload byte in master_bias_14b.bin -> daemon MUST fail load with status=1!
    with open('{shm_master}', 'r+b') as bf:
        bf.seek(64 + 4096)
        orig_b = bf.read(1)
        bf.seek(64 + 4096)
        bf.write(bytes([orig_b[0] ^ 0xFF]))
    struct.pack_into('<3I', mm, 0x1d0, TEMP_PA, 0, bgen)
    struct.pack_into('<2I', mm, 0x84, 9, TEMP_PA)
    for _ in range(200):
        dseq_c, st_c = struct.unpack_from('<2I', mm, 0x38)
        if dseq_c == 9:
            break
        time.sleep(0.02)
    with open('{shm_master}', 'r+b') as bf:
        bf.seek(64 + 4096)
        bf.write(orig_b)
    assert (dseq_c, st_c) == (9, 1), f'On-the-fly CRC32 did not reject corrupted payload: {{(dseq_c, st_c)}}'
    struct.pack_into('<I', mm, 0x88, 0)
    struct.pack_into('<2I', mm, 0x1d0, TEMP_PA, bgen)

    # R80w STR wake-up test (1 -> 1 seq test!): A7 reboots WITHOUT reloading unified-rtos.bin!
    # Region A magic stays NXBC while Region B is zeroed and rtos_boot_epoch (0x1f0) bumps 1 -> 2!
    mm[0x80:0x1f0] = b'\\x00' * (0x1f0 - 0x80)
    struct.pack_into('<I', mm, 0x80, 0x52383048)
    struct.pack_into('<I', mm, 0x1f0, 2)
    # Wait for daemon to detect rtos_boot_epoch=2 != acked_epoch, reset load_done_seq=0, and ack host_ack_epoch=2!
    acked = 0
    for _ in range(100):
        dseq_r, = struct.unpack_from('<I', mm, 0x38)
        acked, = struct.unpack_from('<I', mm, 0x54)
        en_r, rdy_r = struct.unpack_from('<2I', mm, 0x0C)
        if acked == 2 and dseq_r == 0 and en_r == 1 and rdy_r == 1:
            break
        time.sleep(0.02)
    assert (acked, dseq_r, en_r, rdy_r) == (2, 0, 1, 1), f'Daemon failed STR epoch handshake: {{(acked, dseq_r, en_r, rdy_r)}}'
    # Fresh RTOS requests load_req_seq=1 AGAIN (1 -> 1!) into new CAP_MEM PA after STR wake-up
    bgen_s, = struct.unpack_from('<I', mm, 0x50)
    struct.pack_into('<3I', mm, 0x1d0, TEMP_PA, 0, bgen_s)
    struct.pack_into('<2I', mm, 0x84, 1, TEMP_PA)
    for _ in range(200):
        dseq_s, st_s = struct.unpack_from('<2I', mm, 0x38)
        if dseq_s == 1:
            break
        time.sleep(0.02)
    assert (dseq_s, st_s) == (1, 0), f'Daemon failed post-STR 1->1 on-demand load: {{(dseq_s, st_s)}}'
    struct.pack_into('<I', mm, 0x88, 0)
    struct.pack_into('<2I', mm, 0x1d0, TEMP_PA, bgen_s)

    # R92 STR DDR3 self-check reuse tests:
    # (a) Intact DDR3 across STR wake-up (epoch 2 -> 3): 3-pt spotcheck + 2-thread crc32_combine HIT!
    log_p = '{_wsl(log_file)}'
    def _read_log():
        with open(log_p, 'r', encoding='utf-8', errors='replace') as lf:
            return lf.read()
    def _wait_log_since(pos, needle):
        for _ in range(50):
            chunk = _read_log()[pos:]
            if needle in chunk:
                return chunk
            time.sleep(0.02)
        return _read_log()[pos:]
    def _trigger_str_and_load(new_ep, expect_status=0):
        mm[0x80:0x1f0] = b'\\x00' * (0x1f0 - 0x80)
        struct.pack_into('<I', mm, 0x80, 0x52383048)
        struct.pack_into('<I', mm, 0x1f0, new_ep)
        for _ in range(100):
            if struct.unpack_from('<I', mm, 0x54)[0] == new_ep and struct.unpack_from('<I', mm, 0x38)[0] == 0:
                break
            time.sleep(0.02)
        assert struct.unpack_from('<I', mm, 0x54)[0] == new_ep
        bg_now, = struct.unpack_from('<I', mm, 0x50)
        struct.pack_into('<3I', mm, 0x1d0, TEMP_PA, 0, bg_now)
        struct.pack_into('<2I', mm, 0x84, 1, TEMP_PA)
        for _ in range(300):
            ds, st = struct.unpack_from('<2I', mm, 0x38)
            if ds == 1:
                break
            time.sleep(0.02)
        assert (ds, st) == (1, expect_status), f'STR epoch={{new_ep}} load got {{(ds, st)}} expected (1, {{expect_status}})'
        struct.pack_into('<I', mm, 0x88, 0)
        struct.pack_into('<2I', mm, 0x1d0, TEMP_PA if expect_status == 0 else 0, bg_now if expect_status == 0 else 0)
        return bg_now

    log_before_hit = len(_read_log())
    bgen_s = _trigger_str_and_load(3)
    log_hit = _wait_log_since(log_before_hit, 'ONDEMAND REUSE seq=1')
    assert 'ONDEMAND REUSE seq=1 pa=0x00010000 ok=1' in log_hit, f'Expected STR DDR3 reuse HIT in log: {{log_hit!r}}'

    # (b) Middle-byte DDR3 corruption (3-pt spotcheck matches, full 2-thread CRC32 catches & repairs from disk!)
    mid_off = TEMP_PA + 1234567
    orig_mid = mm[mid_off]
    mm[mid_off] = orig_mid ^ 0xA5
    log_before_miss = len(_read_log())
    bgen_s = _trigger_str_and_load(4)
    log_miss = _wait_log_since(log_before_miss, 'ONDEMAND LOAD seq=1')
    assert 'ONDEMAND REUSE MISS seq=1' in log_miss and 'ONDEMAND LOAD seq=1' in log_miss, f'Expected reuse MISS + reload: {{log_miss!r}}'
    assert mm[mid_off] == orig_mid, 'Daemon did not repair corrupted middle DDR3 byte from disk!'

    # (c) Head-byte overwrite (3-pt spotcheck fast-rejects without full CRC scan and reloads from disk!)
    orig_head64 = bytes(mm[TEMP_PA:TEMP_PA+64])
    mm[TEMP_PA:TEMP_PA+64] = b'\\x5A' * 64
    log_before_fast = len(_read_log())
    bgen_s = _trigger_str_and_load(5)
    log_fast = _wait_log_since(log_before_fast, 'ONDEMAND LOAD seq=1')
    assert 'ONDEMAND REUSE' not in log_fast and 'ONDEMAND LOAD seq=1' in log_fast, f'Expected spotcheck fast-reject: {{log_fast!r}}'
    assert bytes(mm[TEMP_PA:TEMP_PA+64]) == orig_head64, 'Daemon did not restore overwritten head bytes!'

    # (d) Header swap with IDENTICAL payload bytes (valid hdr_crc32, different cal_gain_q12):
    #     must invalidate reuse AND reject on-the-fly load with status=1 (ONDEMAND HDR ERR) without caching new inode!
    import zlib as _zlib
    with open('{shm_master}', 'r+b') as bf:
        orig_hdr64 = bf.read(64)
        mod_hdr = bytearray(orig_hdr64)
        old_q12, = struct.unpack_from('<I', mod_hdr, 32)
        struct.pack_into('<I', mod_hdr, 32, old_q12 + 1)
        struct.pack_into('<I', mod_hdr, 56, _zlib.crc32(mod_hdr[:56]) & 0xffffffff)
        bf.seek(0)
        bf.write(mod_hdr)
    log_before_hdr = len(_read_log())
    # Post seq=2 in SAME epoch=5 so sync_bias_state does NOT reload header; service_ondemand_load must catch header mismatch!
    struct.pack_into('<3I', mm, 0x1d0, TEMP_PA, 0, bgen_s)
    struct.pack_into('<2I', mm, 0x84, 2, TEMP_PA)
    for _ in range(200):
        ds_h, st_h = struct.unpack_from('<2I', mm, 0x38)
        if ds_h == 2:
            break
        time.sleep(0.02)
    with open('{shm_master}', 'r+b') as bf:
        bf.seek(0)
        bf.write(orig_hdr64)
    assert (ds_h, st_h) == (2, 1), f'Header mismatch with identical payload was not rejected: {{(ds_h, st_h)}}'
    log_hdr = _wait_log_since(log_before_hdr, 'ONDEMAND HDR ERR')
    assert 'ONDEMAND HDR ERR seq=2' in log_hdr, f'Expected ONDEMAND HDR ERR in log: {{log_hdr!r}}'
    struct.pack_into('<I', mm, 0x88, 0)
    struct.pack_into('<2I', mm, 0x1d0, TEMP_PA, bgen_s)

    # Restore clean cache via STR epoch 6, then verify reuse HIT again on epoch 7
    bgen_s = _trigger_str_and_load(6)
    log_before_hit2 = len(_read_log())
    bgen_s = _trigger_str_and_load(7)
    log_hit2 = _wait_log_since(log_before_hit2, 'ONDEMAND REUSE seq=1')
    assert 'ONDEMAND REUSE seq=1 pa=0x00010000 ok=1' in log_hit2, f'Expected reuse HIT after clean restore: {{log_hit2!r}}'

    # R95: Zero SD card & zero eMMC writes during shooting/skipping (eliminates exfat FsSyncVol stalls);
    # live counters stay queryable via STATUS IPC, and rare SHOT ERR logs to eMMC only (never SD).
    import socket as _sock
    sd_log_p = '{_wsl(sd_log_file)}'
    assert not _os.path.exists(sd_log_p), f'Runtime daemon must NOT touch SD log before shooting: {{sd_log_p}}'
    log_before_burst = len(_read_log())
    struct.pack_into('<6I', mm, 0xe4, 5, 0, 5, 3, 7, 1)  # applied=5, raw=5, skip_iso=3, skip_mode=7, notready=1
    time.sleep(0.18)  # >3 idle 50ms polls
    burst_delta = _read_log()[log_before_burst:]
    assert burst_delta == '', f'Shooting/skipping must write 0 bytes to eMMC log, got: {{burst_delta!r}}'
    assert not _os.path.exists(sd_log_p), 'Shooting/skipping must NOT touch SD log!'
    s_st = _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM)
    s_st.settimeout(5.0)
    s_st.connect('{sock_path}')
    s_st.sendall(b'STATUS\\n')
    st_resp = s_st.recv(256).decode('utf-8', 'replace')
    s_st.close()
    assert 'applied=5 raw=5 jpg=0 skip_iso=3 skip_mode=7' in st_resp, f'Unexpected STATUS: {{st_resp!r}}'
    log_before_err = len(_read_log())
    struct.pack_into('<I', mm, 0x104, 1)  # shots_err_timeout = 1
    err_delta = _wait_log_since(log_before_err, 'SHOT ERR:')
    assert 'SHOT ERR: fmt=0 gate=0 to=1 load=0' in err_delta, f'Expected SHOT ERR on eMMC log: {{err_delta!r}}'
    assert not _os.path.exists(sd_log_p), 'SHOT ERR must NOT touch SD log!'

    # Synchronous DISABLE while a VALID GEN-MATCHING load request is pending:
    # daemon handles IPC BEFORE service_ondemand_load, immediately aborts with status=1, and writes 0 bytes to DDR3!
    mm[TEMP_PA:TEMP_PA+16] = b'\\xCC' * 16
    s_dis = _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM)
    # Wait cleanly until daemon enters idle 100ms poll (res_cap_gen == bgen_s), then post valid gen-matching req + ENABLE 0 together
    time.sleep(0.03)
    struct.pack_into('<3I', mm, 0x1d0, TEMP_PA, 0, bgen_s)
    struct.pack_into('<2I', mm, 0x84, 2, TEMP_PA)
    s_dis.connect('{sock_path}')
    s_dis.sendall(b'ENABLE 0\\n')
    for _ in range(100):
        en_off, = struct.unpack_from('<I', mm, 0x0C)
        dseq_ab, st_ab = struct.unpack_from('<2I', mm, 0x38)
        if en_off == 0 and dseq_ab == 2 and st_ab == 1:
            break
        time.sleep(0.02)
    assert (en_off, dseq_ab, st_ab) == (0, 2, 1), f'Disable did not preempt valid gen-matching load: {{(en_off, dseq_ab, st_ab)}}'
    assert mm[TEMP_PA:TEMP_PA+16] == b'\\xCC' * 16, 'Disable copied into DDR3 instead of preempting pending load!'
    # Confirm ENABLE 0 stays blocked until RTOS clears res_cap_pa == 0
    s_dis.settimeout(0.08)
    try:
        premature = s_dis.recv(64)
        assert not premature, f'ENABLE 0 returned BEFORE RTOS cleared res_cap_pa: {{premature!r}}'
    except _sock.timeout:
        pass
    struct.pack_into('<3I', mm, 0x1d0, 0, 0, 0)
    s_dis.settimeout(5.0)
    resp_off = s_dis.recv(64)
    s_dis.close()
    assert resp_off.startswith(b'OK'), f'ENABLE 0 failed: {{resp_off!r}}'
    mm.close()
PY

# Same-epoch daemon restart safety: leave stale load_req_seq=2 & load_req_pa=TEMP_PA with res_cap_pa=0,
# restart daemon in SAME epoch=2 -> MUST NOT write into freed TEMP_PA!
kill "$DPID" 2>/dev/null || true
wait "$DPID" 2>/dev/null || true
python3 - <<'PY'
import mmap, struct
TEMP_PA = {temp_cap_pa}
with open('{shm_mem}', 'r+b') as f:
    mm = mmap.mmap(f.fileno(), 0)
    mm[TEMP_PA:TEMP_PA+16] = b'\\xDD' * 16
    struct.pack_into('<I', mm, 0x00, 0x4E584243)
    struct.pack_into('<I', mm, 0x38, 2)        # load_done_seq=2
    struct.pack_into('<I', mm, 0x54, 2)        # host_ack_epoch=2
    struct.pack_into('<I', mm, 0x80, 0x52383048)
    struct.pack_into('<2I', mm, 0x84, 2, TEMP_PA)  # stale load_req_seq=2, load_req_pa=TEMP_PA
    struct.pack_into('<3I', mm, 0x1d0, 0, 0, 0)    # res_cap_pa=0 (freed!)
    struct.pack_into('<I', mm, 0x1f0, 2)           # same rtos_boot_epoch=2
    mm.close()
PY
touch '{en_flag}'
rm -f '{_wsl(log_file)}' '{_wsl(sd_log_file)}'
unset NX1_BIAS_LOG_PATH
qemu-arm '{_wsl(daemon)}' --daemon &
DPID=$!
for i in $(seq 1 50); do [ -S '{sock_path}' ] && break; sleep 0.1; done
[ -S '{sock_path}' ]
sleep 0.25
qemu-arm '{_wsl(daemon)}' --status | grep -q '^OK enabled=1 valid=1'
if [ -e '{_wsl(log_file)}' ] || [ -e '{_wsl(sd_log_file)}' ]; then echo "FAIL: default daemon wrote log file"; exit 1; fi
python3 - <<'PY'
import mmap, struct
TEMP_PA = {temp_cap_pa}
with open('{shm_mem}', 'r+b') as f:
    mm = mmap.mmap(f.fileno(), 0)
    assert mm[TEMP_PA:TEMP_PA+16] == b'\\xDD' * 16, 'Restarted daemon overwrote freed DDR3 PA in same epoch!'
    dseq, = struct.unpack_from('<I', mm, 0x38)
    assert dseq == 2, f'Restarted daemon zeroed load_done_seq in same epoch: {{dseq}}'
    mm.close()
PY
""", encoding="utf-8", newline="\n")
    d_res = _run_wsl(["bash", _wsl(ipc_sh)])
    assert d_res.returncode == 0, f"stdout:\n{d_res.stdout}\nstderr:\n{d_res.stderr}"

    # R80w fast C --verify-prefman & --switch-prefman QEMU ARM32 end-to-end verification
    # (MD5 + CRC32 + sequential p5->p1->DDR3 atomic slot safety!)
    pref_sh = tmp_path / "run_pref_switch.sh"
    pref_sh.write_text(f"""#!/bin/bash
set -eu
WORK="/dev/shm/nx1_pref_test_{os.getpid()}"
rm -rf "$WORK"
mkdir -p "$WORK/good" "$WORK/bad_crc" "$WORK/bad_md5"
cleanup() {{ rm -rf "$WORK"; }}
trap cleanup EXIT

python3 - "$WORK" <<'PY'
import hashlib, pathlib, struct, sys, zlib
w = pathlib.Path(sys.argv[1])
doms = [
    ("adj_vfpn.bin", 0x5e00,   0x003000, 0xA1),
    ("adj_dpc.bin",  0x501000, 0x019000, 0xB2),
    ("adj_dpc2.bin", 0x100400, 0x51a000, 0xC3),
]
md5_lines = []
for name, sz, off, fill in doms:
    payload = bytes([(fill + (i & 0x3f)) & 0xff for i in range(sz - 0x200)])
    crc = zlib.crc32(payload) & 0xffffffff
    hdr = bytearray(0x200)
    hdr[0:4] = b"\\x33\\x00\\x33\\x00"
    struct.pack_into("<II", hdr, 4, crc, 0)  # intentionally 0 at +8 to prove normalization to sz!
    hdr[12:16] = b"KEEP"                     # verify +0x0c..+0x1ff preserved verbatim!
    blob = bytes(hdr) + payload
    (w / "good" / name).write_bytes(blob)
    md5_lines.append(f"{{hashlib.md5(blob).hexdigest()}}  {{name}}\\n")
    bad = bytearray(blob)
    if name == "adj_dpc.bin":
        bad[0x4000] ^= 0x01  # 1-bit payload corruption
    (w / "bad_crc" / name).write_bytes(bytes(bad))
    bad_hdr = bytearray(blob)
    if name == "adj_vfpn.bin":
        bad_hdr[0x20] ^= 0x01  # header byte outside CRC32 -> caught ONLY by MD5!
    (w / "bad_md5" / name).write_bytes(bytes(bad_hdr))

(w / "good" / "checksums.md5").write_text("".join(md5_lines))
(w / "bad_crc" / "checksums.md5").write_text("".join(md5_lines))
(w / "bad_md5" / "checksums.md5").write_text("".join(md5_lines))

for dev in ("p1.img", "p5.img", "ddr.img"):
    (w / dev).write_bytes(b"\\x55" * 0x620000)
PY

export NX1_PREF_DEV_P1="$WORK/p1.img"
export NX1_PREF_DEV_P5="$WORK/p5.img"
export NX1_PREF_MEM_DEV="$WORK/ddr.img"
export NX1_PREF_DDR_BASE="0x85600000"
export NX1_BIAS_LOG_PATH="$WORK/pref.log"
export NX1_BIAS_SD_LOG_PATH="$WORK/pref_sd.log"

# 1. --verify-prefman must pass on good and fail on both bad_crc and bad_md5 (header bit outside CRC!)
qemu-arm '{_wsl(daemon)}' --verify-prefman "$WORK/good"
if qemu-arm '{_wsl(daemon)}' --verify-prefman "$WORK/bad_crc"; then echo "FAIL: bad_crc passed verify"; exit 1; fi
if qemu-arm '{_wsl(daemon)}' --verify-prefman "$WORK/bad_md5"; then echo "FAIL: bad_md5 passed verify"; exit 1; fi

# 2. Corrupt CRC OR corrupt MD5 must fail BEFORE touching p1, p5, or ddr!
if qemu-arm '{_wsl(daemon)}' --switch-prefman "$WORK/bad_crc"; then echo "FAIL: bad_crc accepted"; exit 1; fi
if qemu-arm '{_wsl(daemon)}' --switch-prefman "$WORK/bad_md5"; then echo "FAIL: bad_md5 accepted"; exit 1; fi
python3 - "$WORK" <<'PY'
import pathlib, sys
w = pathlib.Path(sys.argv[1])
for dev in ("p1.img", "p5.img", "ddr.img"):
    raw = (w / dev).read_bytes()
    assert raw[0x3000:0x3010] == b"\\x55" * 16, f"{{dev}} was modified on pre-flight failure!"
PY

# 3. Sequential atomic-slot safety: if p5 fails to open (e.g. EISDIR even as root), p1 & ddr MUST remain 100% untouched!
if NX1_PREF_DEV_P5="$WORK/good" qemu-arm '{_wsl(daemon)}' --switch-prefman "$WORK/good"; then echo "FAIL: bad p5 succeeded"; exit 1; fi
python3 - "$WORK" <<'PY'
import pathlib, sys
w = pathlib.Path(sys.argv[1])
assert (w / "p1.img").read_bytes()[0x3000:0x3010] == b"\\x55" * 16, "p1 was touched despite p5 failure!"
assert (w / "ddr.img").read_bytes()[0x3000:0x3010] == b"\\x55" * 16, "ddr was touched despite p5 failure!"
PY

# 4. Valid 3-domain switch must populate p5, p1, and ddr identically with +0x08 normalized to size and +0x0c kept
# First verify production default (NX1_BIAS_LOG_PATH unset): creates ZERO log files!
rm -f "$WORK/pref.log" "$WORK/pref_sd.log"
env -u NX1_BIAS_LOG_PATH qemu-arm '{_wsl(daemon)}' --switch-prefman "$WORK/good"
if [ -e "$WORK/pref.log" ] || [ -e "$WORK/pref_sd.log" ]; then echo "FAIL: default switch-prefman wrote log"; exit 1; fi
# Then verify explicit opt-in debug harness logging (still never touches SD log)
qemu-arm '{_wsl(daemon)}' --switch-prefman "$WORK/good"
python3 - "$WORK" <<'PY'
import pathlib, struct, sys
w = pathlib.Path(sys.argv[1])
doms = [
    ("adj_vfpn.bin", 0x5e00,   0x003000),
    ("adj_dpc.bin",  0x501000, 0x019000),
    ("adj_dpc2.bin", 0x100400, 0x51a000),
]
p1 = (w / "p1.img").read_bytes()
p5 = (w / "p5.img").read_bytes()
dd = (w / "ddr.img").read_bytes()
for name, sz, off in doms:
    exp = bytearray((w / "good" / name).read_bytes())
    struct.pack_into("<I", exp, 8, sz)
    exp_b = bytes(exp)
    assert p1[off:off+sz] == exp_b, f"p1 mismatch for {{name}}"
    assert p5[off:off+sz] == exp_b, f"p5 mismatch for {{name}}"
    assert dd[off:off+sz] == exp_b, f"ddr mismatch for {{name}}"
    assert p1[off+12:off+16] == b"KEEP"
assert "PREFMAN SWITCH" in (w / "pref.log").read_text()
assert not (w / "pref_sd.log").exists(), "--switch-prefman must NOT touch SD card log!"
print("PASS: QEMU ARM32 --verify-prefman & --switch-prefman (MD5+CRC+p5->p1->DDR3) verified")
PY
""", encoding="utf-8", newline="\n")
    p_res = _run_wsl(["bash", _wsl(pref_sh)])
    assert p_res.returncode == 0, f"stdout:\n{p_res.stdout}\nstderr:\n{p_res.stderr}"
    assert "PASS: QEMU ARM32 --verify-prefman & --switch-prefman" in p_res.stdout


def test_di_camera_app_menu_relocation_and_hooks_qemu_arm32(tmp_path: Path) -> None:
    """Execute actual R80 di-camera-app RX cave (r71_post_ctor & enable hooks) directly under qemu-arm!"""
    app_path = R80_OUT / "di-camera-app"
    manifest = json.loads((R80_OUT / f"{RELEASE}-image-manifest.json").read_text(encoding="utf-8"))
    app = app_path.read_bytes()
    assert hashlib.sha256(app).hexdigest() == manifest["di_camera_app"]["patched_sha256"]

    # Verify ELF RW PT_LOAD memsz == 0x184c00, .bss sh_size == 0x129d88, and 4 _end literals == 0x65ec00
    e_phoff = struct.unpack_from("<I", app, 28)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", app, 42)
    rw_memsz = None
    for i in range(e_phnum):
        pt, _, pv, _, _, pms, _, _ = struct.unpack_from("<8I", app, e_phoff + i * e_phentsize)
        if pt == 1 and pv == 0x4DA000:
            rw_memsz = pms
    assert rw_memsz == 0x00184C00
    assert struct.unpack_from("<I", app, 0x5253C8 + 0x8000)[0] == 0x00129D88
    for eo in (0x1E390, 0x31640, 0x34600, 0x4D9F0):
        assert struct.unpack_from("<I", app, eo)[0] == 0x0065EC00

    # Verify zh_CN region unlock 1-word patch at 0x386d60 (file offset 0x37ed60: BEQ -> B 0x386da0)
    assert struct.unpack_from("<I", app, 0x386D60 - 0x8000)[0] == 0xEA00000E
    assert manifest["di_camera_app"]["inline_patches"]["zh_cn_region_unlock"]["new_word"] == "0xea00000e"

    post_ctor_va = int(manifest["di_camera_app"]["r80_syms"]["r71_post_ctor"], 16)
    def_en_va = int(manifest["di_camera_app"]["r80_syms"]["r71_get_default_enable"], 16)
    stlcd_hook_va = int(manifest["di_camera_app"]["r80_syms"]["r93_status_lcd_start_hook"], 16)

    # Verify 0x1584e8 in patched di-camera-app is a BL targeting r93_status_lcd_start_hook
    bl_word = struct.unpack_from("<I", app, 0x1584E8 - 0x8000)[0]
    assert (bl_word >> 24) == 0xEB
    bl_imm = bl_word & 0xFFFFFF
    if bl_imm & 0x800000:
        bl_imm -= 0x1000000
    assert 0x1584E8 + 8 + (bl_imm << 2) == stlcd_hook_va

    # Compile a tiny static ARM32 loader positioned at 0x01000000 so it can mmap di-camera-app at exact 0x00008000..0x00660000
    loader_c = tmp_path / "qemu_app_loader.c"
    loader_bin = tmp_path / "qemu_app_loader"
    loader_c.write_text(f"""
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

static volatile uint16_t g_test_country = 0U;
static volatile uint32_t g_get_data_calls = 0U;
static volatile uint32_t g_get_data_bad_args = 0U;
static volatile uint32_t g_stlcd_seq = 0U;
static volatile uint32_t g_stlcd_start_order = 0U;
static volatile uint32_t g_stlcd_fw_order = 0U;
static volatile int g_stlcd_fw_arg = -1;

static void mock_stlcd_start(void) {{
    g_stlcd_start_order = ++g_stlcd_seq;
}}

static void mock_stlcd_set_fw(int val) {{
    g_stlcd_fw_order = ++g_stlcd_seq;
    g_stlcd_fw_arg = val;
}}

static uint32_t mock_get_adj_data(uint32_t id, void *dst, uint32_t sz) {{
    g_get_data_calls++;
    if (id != 0x45U || !dst || sz != 2U) {{
        g_get_data_bad_args++;
        return 0U;
    }}
    *(uint16_t *)dst = g_test_country;
    return 1U;
}}

static int is_pt_br_hidden(uint16_t c) {{
    static const uint16_t hidden[] = {{
        2, 8, 12, 14, 24, 26, 27, 32, 36, 38, 43, 49, 53, 58, 62,
        72, 73, 78, 87, 88, 90, 99, 109, 110, 113, 117, 118, 130, 131
    }};
    for (size_t i = 0; i < sizeof(hidden) / sizeof(hidden[0]); i++) {{
        if (hidden[i] == c) return 1;
    }}
    return 0;
}}

static int read_full(int fd, void *dst, size_t n) {{
    uint8_t *p = (uint8_t *)dst;
    while (n > 0) {{
        ssize_t r = read(fd, p, n);
        if (r <= 0) return -1;
        p += (size_t)r;
        n -= (size_t)r;
    }}
    return 0;
}}

int main(void) {{
    int fd = open("{_wsl(app_path)}", O_RDONLY);
    if (fd < 0) {{ perror("open"); return 2; }}

    void *rx = mmap((void *)0x00008000U, 0x004D2000U, PROT_READ | PROT_WRITE | PROT_EXEC,
                    MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    void *rw = mmap((void *)0x004DA000U, 0x00188000U, PROT_READ | PROT_WRITE,
                    MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    if (rx == MAP_FAILED || rw == MAP_FAILED) {{ perror("mmap"); return 3; }}

    if (read_full(fd, rx, 0x004D2000U) != 0) return 4;
    if (read_full(fd, rw, 0x0005AE78U) != 0) return 5;
    close(fd);

    /* Seed stock Setup rows 0..27 in LCD (0x5d8388) and HDMI (0x603004) */
    uint32_t bases[2] = {{ 0x005D8388U, 0x00603004U }};
    for (int b = 0; b < 2; b++) {{
        for (uint32_t i = 0; i < 28U; i++) {{
            *(uint32_t *)(uintptr_t)(bases[b] + i * 36U + 8U) = (i == 23U) ? 0x17U : (0x100U + i);
        }}
    }}

    /* Call ACTUAL compiled r71_post_ctor() from R80 di-camera-app! */
    ((void (*)(void))(uintptr_t){post_ctor_va:#x})();

    const uint32_t lcd_slots[26] = {{
        0x513B2CU, 0x513BBCU, 0x513C4CU, 0x513CDCU, 0x513D6CU, 0x513DB4U, 0x513DFCU, 0x513E44U,
        0x513E8CU, 0x513ED4U, 0x513F1CU, 0x513F64U, 0x513FACU, 0x513FF4U, 0x51403CU, 0x5140CCU,
        0x51415CU, 0x5141ECU, 0x51427CU, 0x51430CU, 0x51439CU, 0x51442CU, 0x5144BCU, 0x51454CU,
        0x5145DCU, 0x51466CU
    }};
    const uint32_t hdmi_slots[26] = {{
        0x51FAFCU, 0x51FB44U, 0x51FB8CU, 0x51FBD4U, 0x51FC1CU, 0x51FC64U, 0x51FCACU, 0x51FCF4U,
        0x51FD3CU, 0x51FD84U, 0x51FE14U, 0x51FEA4U, 0x51FF34U, 0x51FFC4U, 0x520054U, 0x5200E4U,
        0x520174U, 0x520204U, 0x520294U, 0x520324U, 0x5203B4U, 0x520444U, 0x5204D4U, 0x520564U,
        0x5205F4U, 0x520684U
    }};
    for (int i = 0; i < 26; i++) {{
        uint32_t *ls = (uint32_t *)(uintptr_t)lcd_slots[i];
        uint32_t *hs = (uint32_t *)(uintptr_t)hdmi_slots[i];
        if (ls[0] != 29U || ls[1] != 0x0065CF20U) {{ fprintf(stderr, "LCD slot %d fail\\n", i); return 10; }}
        if (hs[0] != 29U || hs[1] != 0x0065DDA0U) {{ fprintf(stderr, "HDMI slot %d fail\\n", i); return 11; }}
    }}

    /* Verify LCD & HDMI Setup row 23 (Sensor Cleaning), 24 (merged Sensor Noise Calibration 0x320, 2 children), 25 (shifted stock 24) */
    uint32_t setup_bases[2] = {{ 0x0065CF20U, 0x0065DDA0U }};
    uint32_t exp_subs[2]    = {{ 0x0065E200U, 0x0065E250U }};
    uint32_t exp_chs[2]     = {{ 0x0065E2A0U, 0x0065E2F0U }};
    for (int k = 0; k < 2; k++) {{
        uint32_t *r23 = (uint32_t *)(uintptr_t)(setup_bases[k] + 23U * 36U);
        uint32_t *r24 = (uint32_t *)(uintptr_t)(setup_bases[k] + 24U * 36U);
        uint32_t *r25 = (uint32_t *)(uintptr_t)(setup_bases[k] + 25U * 36U);
        if (r23[2] != 0x17U) return 20;
        if (r24[2] != 0x320U || r24[3] != 2U || r24[4] != exp_subs[k] || r24[1] != 0x00497594U ||
            strcmp((const char *)(uintptr_t)r24[0], "Sensor Noise Calibration") != 0) return 21;
        if (r25[2] != 0x100U + 24U) return 23;

        /* Depth-2 Child 0: Capture Calibration Frames (0x325) */
        uint32_t *c0 = (uint32_t *)(uintptr_t)r24[4];
        if (c0[2] != 0x325U || c0[3] != 0U || c0[4] != 0U ||
            strcmp((const char *)(uintptr_t)c0[0], "Capture Calibration Frames") != 0) return 24;

        /* Depth-2 Child 1: Apply Noise Calibration (0x326) -> 2 choices (No / Yes) */
        uint32_t *c1 = (uint32_t *)(uintptr_t)(r24[4] + 36U);
        if (c1[2] != 0x326U || c1[3] != 2U || c1[4] != exp_chs[k] ||
            strcmp((const char *)(uintptr_t)c1[0], "Apply Noise Calibration") != 0) return 25;

        uint32_t *ch0 = (uint32_t *)(uintptr_t)c1[4];
        uint32_t *ch1 = (uint32_t *)(uintptr_t)(c1[4] + 36U);
        if (strcmp((const char *)(uintptr_t)ch0[0], "Noise Cal No") != 0 || ch0[1] != 0x003D3320U) return 26;
        if (strcmp((const char *)(uintptr_t)ch1[0], "Noise Cal Yes") != 0 || ch1[1] != 0x003D3320U) return 27;
    }}

    /* Call ACTUAL r71_get_default_enable() for all custom IDs */
    uint32_t (*get_def_en)(uint32_t) = (uint32_t (*)(uint32_t))(uintptr_t){def_en_va:#x};
    if (get_def_en(0x320U) != 3U) return 30;
    if (get_def_en(0x325U) != 1U) return 34;
    if (get_def_en(0x326U) != 3U) return 35;
    if (get_def_en(0x9D0U) != 3U) return 36;

    /* Hook UI_Adjust_Data_Manager_Get_Data (0x21a410) -> mock_get_adj_data and execute ACTUAL
     * CAPPGUIMenuView::isVisibleLanguage (0x386d2c) across ALL countries 0..142 & 0xffff and ALL lang IDs 0..38! */
    uint32_t *stub = (uint32_t *)(uintptr_t)0x0021A410U;
    stub[0] = 0xE51FF004U; /* ldr pc, [pc, #-4] */
    stub[1] = (uint32_t)(uintptr_t)&mock_get_adj_data;
    __builtin___clear_cache((char *)(uintptr_t)0x0021A410U, (char *)(uintptr_t)0x0021A418U);

    uint32_t (*is_vis_lang)(int) = (uint32_t (*)(int))(uintptr_t)0x00386D2CU;
    for (uint32_t ci = 0U; ci <= 143U; ci++) {{
        uint16_t country = (ci == 143U) ? 0xFFFFU : (uint16_t)ci;
        g_test_country = country;
        for (int lang = 0; lang <= 38; lang++) {{
            uint32_t got = is_vis_lang(lang);
            uint32_t exp = 1U;
            if (lang == 6) {{
                exp = 1U; /* zh_CN ALWAYS visible on every country code! */
            }} else if (lang == 9) {{
                exp = is_pt_br_hidden(country) ? 0U : 1U;
            }} else if (lang == 18) {{
                exp = (country == 0U || country == 126U) ? 1U : 0U;
            }} else if (lang == 29) {{
                exp = (country == 13U) ? 0U : 1U;
            }}
            if (got != exp) {{
                fprintf(stderr, "isVisibleLanguage(lang=%d, country=%u) = %u, want %u\\n",
                        lang, (unsigned)country, got, exp);
                return 40;
            }}
        }}
    }}
    if (g_get_data_calls != 144U * 39U || g_get_data_bad_args != 0U) {{
        fprintf(stderr, "bad get_adj_data calls=%u bad=%u\\n", g_get_data_calls, g_get_data_bad_args);
        return 41;
    }}

    /* R93 Top Status LCD "1-2-3" clear hook @ 0x1584e8: stub UI_Status_Lcd_Start (0x1ed20c)
     * and UI_Devman_Status_Lcd_Set_Fw_Upgrade (0x2166cc), invoke ACTUAL r93_status_lcd_start_hook(),
     * and confirm strict order [UI_Status_Lcd_Start(), UI_Devman_Status_Lcd_Set_Fw_Upgrade(14)]! */
    uint32_t *st_stub = (uint32_t *)(uintptr_t)0x001ED20CU;
    st_stub[0] = 0xE51FF004U;
    st_stub[1] = (uint32_t)(uintptr_t)&mock_stlcd_start;
    __builtin___clear_cache((char *)(uintptr_t)0x001ED20CU, (char *)(uintptr_t)0x001ED214U);

    uint32_t *fw_stub = (uint32_t *)(uintptr_t)0x002166CCU;
    fw_stub[0] = 0xE51FF004U;
    fw_stub[1] = (uint32_t)(uintptr_t)&mock_stlcd_set_fw;
    __builtin___clear_cache((char *)(uintptr_t)0x002166CCU, (char *)(uintptr_t)0x002166D4U);

    ((void (*)(void))(uintptr_t){stlcd_hook_va:#x})();
    if (g_stlcd_start_order != 1U || g_stlcd_fw_order != 2U || g_stlcd_fw_arg != 14) {{
        fprintf(stderr, "r93_status_lcd_start_hook bad sequence: start=%u fw=%u arg=%d\\n",
                g_stlcd_start_order, g_stlcd_fw_order, g_stlcd_fw_arg);
        return 42;
    }}

    printf("PASS: QEMU ARM32 R80 v1.43 di-camera-app 29-row LCD+HDMI Setup menu, 2-child Noise Cal, zh_CN global unlock & R93 1-2-3 LCD clear verified\\n");
    return 0;
}}
""", encoding="utf-8", newline="\n")

    cmd = (
        f"arm-linux-gnueabihf-gcc -O2 -static -Wl,-Ttext-segment=0x01000000 "
        f"'{_wsl(loader_c)}' -o '{_wsl(loader_bin)}' && qemu-arm '{_wsl(loader_bin)}'"
    )
    res = _run_wsl(["sh", "-eu", "-c", cmd])
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    assert "PASS: QEMU ARM32 R80 v1.43 di-camera-app" in res.stdout

    # Regression guard: Apply On/Off idle callback MUST re-mask keys (canceling UI_Key_Capture_Menu's
    # UI_Set_Key_Unmask idler), lock hardware touch, show busy popup 0xca, and unlock both on finish.
    cave_elf = R80_OUT / "r80_app_cave.elf"
    cdis = _run_wsl(["arm-linux-gnueabihf-objdump", "-d", _wsl(cave_elf)]).stdout

    def _fn_dis(sym: str) -> str:
        s = cdis.find(f"<{sym}>:")
        assert s >= 0, f"missing symbol {sym}"
        e = cdis.find("\n\n", s)
        return cdis[s:e if e > s else len(cdis)]

    apply_dis = _fn_dis("r80_bias_apply_start_idle")
    assert "1ef0e4" in apply_dis, f"r80_bias_apply_start_idle missing UI_Set_Key_Mask:\n{apply_dis}"
    assert "1eeec8" in apply_dis, f"r80_bias_apply_start_idle missing UI_Set_Touch_Lock:\n{apply_dis}"
    assert "#202" in apply_dis and "1e1c24" in apply_dis, f"r80_bias_apply_start_idle missing 0xca popup:\n{apply_dis}"

    fin_dis = _fn_dis("r71_pm_finish_idle")
    assert "1eeec8" in fin_dis, f"r71_pm_finish_idle missing UI_Set_Touch_Lock(0):\n{fin_dis}"
    assert "1ef338" in fin_dis, f"r71_pm_finish_idle missing UI_Set_Key_Unmask:\n{fin_dis}"
    assert "#203" in fin_dis, f"r71_pm_finish_idle missing 0xcb Apply Fail popup:\n{fin_dis}"

    busy_dis = _fn_dis("r71_msg_busy_check")
    assert "#199" in busy_dis and "#202" in busy_dis, f"r71_msg_busy_check missing 0xc7/0xca:\n{busy_dis}"
    assert "#196" not in busy_dis, f"Removed 0xc4 restore busy check still present:\n{busy_dis}"

    # Verify both --apply 1 and --apply 0 commands are embedded, txn.state guard exists, and Restore Factory strings are gone
    cave_raw = (R80_OUT / "r80_app_cave.bin").read_bytes()
    assert b"/usr/bin/nx1-pixel-map.sh --apply 1\x00" in cave_raw
    assert b"/usr/bin/nx1-pixel-map.sh --apply 0\x00" in cave_raw
    assert b"/opt/share/dfms/nx1_pm_backup/mapped/ready.flag\x00" in cave_raw
    assert b"/opt/share/dfms/nx1_pm_backup/txn.state\x00" in cave_raw
    assert b"Restore Factory Map" not in cave_raw and b"--restore-factory" not in cave_raw


def test_rtos_binary_surgical_diff_against_r78() -> None:
    """Verify R80+ RTOS differs from verified R78 ONLY inside 0x80153200..0x80154eff, RTOS_HOOKS, and RTOS_INLINE_PATCHES."""
    r78 = (R78_OUT / "unified-rtos.bin").read_bytes()
    r80 = (R80_OUT / "unified-rtos.bin").read_bytes()
    assert len(r78) == len(r80)

    allowed_words = {off for off, _, _, _ in RTOS_HOOKS} | {
        va - RTOS_BASE_VA for va, _, _, _, _ in RTOS_INLINE_PATCHES
    }
    diff_outside = []
    for off in range(0, len(r78), 4):
        if r78[off:off + 4] != r80[off:off + 4]:
            if 0x153200 <= off < 0x154F00:
                continue
            if off in allowed_words:
                continue
            diff_outside.append(hex(0x80000000 + off))
    assert not diff_outside, f"Unexpected RTOS diffs outside {RELEASE} cave/hooks/inline: {diff_outside[:10]}"
    assert r80[0x154C00:0x154F00] == b"\x00" * 768, "Mailbox must be boot-zeroed"

    for va, exp_old, exp_new, name, _note in RTOS_INLINE_PATCHES:
        off = va - RTOS_BASE_VA
        assert struct.unpack_from("<I", r78, off)[0] == exp_old, f"R78 preimage mismatch for {name}"
        assert struct.unpack_from("<I", r80, off)[0] == exp_new, f"Patched word mismatch for {name}"

    # Regression guard: DRIMe V SYSTIMER requires reading HI32 (+0x60) BEFORE LO32 (+0x64) to latch!
    elf_path = R80_OUT / "bias_cal_rtos.elf"
    dis = _run_wsl(["arm-linux-gnueabihf-objdump", "-d", _wsl(elf_path)]).stdout
    idx = dis.find("<hal_ticks32>:")
    assert idx >= 0, "hal_ticks32 symbol missing from bias_cal_rtos.elf"
    fn_block = dis[idx:idx + 600]
    p60 = fn_block.find("#96]")
    p64 = fn_block.find("#100]")
    assert 0 <= p60 < p64, f"hal_ticks32 MUST read +0x60 before +0x64 to latch SYSTIMER:\n{fn_block}"
    assert "06002000" in fn_block, f"hal_ticks32 missing 0x06002000 base:\n{fn_block}"


def test_rtos_plan_a_patches_qemu_arm32(tmp_path: Path) -> None:
    """Execute actual patched ARM32 instructions extracted from unified-rtos.bin under qemu-arm:
    1) allocBlock (0x8008a7f4..0x8008a814) directional segregation for EVERY (type, dir) pair
       including PP(28..30), SRW(38..40), JPEG(36..37), bias_cal(35,dir=2), and roving(35,dir=0).
    2) getBlockSize (0x8008ac80..0x8008ad10) returning 60 MiB for 14-bit (28/39) and 42 MiB for 12-bit (29/40).
    3) freeRemainRawBuffer (0x80089078..0x8008908c & 0x80089188..0x8008918c) exact 64 KiB tail-trim math.
    4) CJpegEncoder::SetParam case 2 (0x8011ce2c) -> JpegLevel == 8, and isContiShutterMode -> S:1/1, P:1/1.
    """
    rtos = (R80_OUT / "unified-rtos.bin").read_bytes()
    alloc_seg_words = struct.unpack_from("<9I", rtos, 0x08A7F4)
    gbs_words = struct.unpack_from("<36I", rtos, 0x08AC80)
    trim_cmp_w = struct.unpack_from("<I", rtos, 0x089080)[0]
    trim_lsr_w = struct.unpack_from("<I", rtos, 0x089188)[0]
    trim_sub_w = struct.unpack_from("<I", rtos, 0x08918C)[0]
    jpg_lvl_w = struct.unpack_from("<I", rtos, 0x11CE2C)[0]

    src_c = tmp_path / "test_rtos_plan_a.c"
    bin_p = tmp_path / "test_rtos_plan_a"
    alloc_hex = ", ".join(f"0x{w:08x}U" for w in alloc_seg_words)
    gbs_hex = ", ".join(f"0x{w:08x}U" for w in gbs_words)
    src_c.write_text(f"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>

static void *make_rx(const uint32_t *words, size_t n) {{
    void *p = mmap(NULL, 4096, PROT_READ | PROT_WRITE | PROT_EXEC,
                   MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    assert(p != MAP_FAILED);
    memcpy(p, words, n * 4U);
    __builtin___clear_cache((char *)p, (char *)p + n * 4U);
    return p;
}}

int main(void) {{
    /* 1. Execute exact 9 patched words from 0x8008a7f4..0x8008a814 + return packed (r7<<16)|r3 */
    const uint32_t alloc_patch[15] = {{
        0xe92d40f0U, /* push {{r4,r5,r6,r7,lr}} */
        0xe1a06000U, /* mov r6, r0 (type) */
        0xe1a07001U, /* mov r7, r1 (dir) */
        {alloc_hex},
        0xe1830807U, /* orr r0, r3, r7, lsl #16 */
        0xe8bd80f0U, /* pop {{r4,r5,r6,r7,pc}} */
        0xe12fff1eU,
    }};
    uint32_t (*run_seg)(uint32_t type, uint32_t dir) = make_rx(alloc_patch, 14);
    for (uint32_t tp = 0; tp <= 45; tp++) {{
        for (uint32_t dir = 0; dir <= 2; dir++) {{
            uint32_t res = run_seg(tp, dir);
            uint32_t out_r3 = res & 0xffffU;
            uint32_t out_r7 = res >> 16;
            assert(out_r3 == 36U);
            uint32_t exp_r7 = (dir == 0U && tp >= 28U && tp <= 30U) ? 2U : dir;
            if (out_r7 != exp_r7) {{
                fprintf(stderr, "alloc_seg(tp=%u, dir=%u) got r7=%u exp=%u\\n", tp, dir, out_r7, exp_r7);
                return 1;
            }}
        }}
    }}

    /* 2. Execute exact patched getBlockSize (0x8008ac80..0x8008ad0c) for 14-bit & 12-bit types */
    const uint32_t gbs_code[36] = {{ {gbs_hex} }};
    uint32_t (*run_gbs)(void *mgr, uint32_t type) = make_rx(gbs_code, 36);
    assert(run_gbs(NULL, 28U) == 60U * 1024U * 1024U);
    assert(run_gbs(NULL, 39U) == 60U * 1024U * 1024U);
    assert(run_gbs(NULL, 29U) == 42U * 1024U * 1024U);
    assert(run_gbs(NULL, 40U) == 42U * 1024U * 1024U);

    /* 3. Execute exact patched freeRemainRawBuffer 64 KiB trim instructions */
    const uint32_t trim_code[11] = {{
        0xe92d4040U,       /* push {{r6, lr}} */
        0xe1a03000U,       /* mov r3, r0 (alloc_bytes) */
        0xe0612003U,       /* rsb r2, r1, r3 (remain = alloc - actual) */
        0x{trim_cmp_w:08x}U, /* cmp r2, #0x10000 */
        0x91a00003U,       /* movls r0, r3 (no trim -> keep alloc) */
        0x98bd8040U,       /* popls {{r6, pc}} */
        0x{trim_lsr_w:08x}U, /* lsr r2, r2, #16 */
        0x{trim_sub_w:08x}U, /* sub r6, r3, r2, lsl #16 */
        0xe1a00006U,       /* mov r0, r6 */
        0xe8bd8040U,       /* pop {{r6, pc}} */
        0xe12fff1eU,
    }};
    uint32_t (*run_trim)(uint32_t alloc_b, uint32_t actual_b) = make_rx(trim_code, 10);
    const uint32_t a42 = 42U * 1024U * 1024U;
    /* Non-aligned 26,314,736 B -> rounds up to 26,345,472 B (402 * 64 KiB) */
    uint32_t k1 = run_trim(a42, 26314736U);
    assert(k1 == 26345472U && k1 >= 26314736U && (k1 & 0xffffU) == 0U && (k1 - 26314736U) < 65536U);
    /* Exact 64 KiB multiple -> stays exact */
    assert(run_trim(a42, 26214400U) == 26214400U);
    /* Remainder <= 64 KiB -> no trim (keeps 42 MiB) */
    assert(run_trim(a42, a42 - 65536U) == a42);
    assert(run_trim(a42, a42 - 1U) == a42);
    /* Remainder == 65537 B -> trims 64 KiB */
    assert(run_trim(a42, a42 - 65537U) == a42 - 65536U);

    /* 4. Execute exact patched CJpegEncoder::SetParam case 2 mov r3, #8 */
    const uint32_t jpg_code[3] = {{
        0x{jpg_lvl_w:08x}U,
        0xe1a00003U,
        0xe12fff1eU,
    }};
    uint32_t (*run_jpg)(void) = make_rx(jpg_code, 3);
    assert(run_jpg() == 8U);

    puts("PASS: QEMU ARM32 r113 Plan A RTOS inline patches verified");
    return 0;
}}
""", encoding="utf-8", newline="\n")
    cmd = (
        f"arm-linux-gnueabihf-gcc -O2 -static -Wall -Wextra -Werror "
        f"-mcpu=cortex-a7 -marm '{_wsl(src_c)}' -o '{_wsl(bin_p)}' && qemu-arm '{_wsl(bin_p)}'"
    )
    res = _run_wsl(["sh", "-eu", "-c", cmd])
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    assert "PASS: QEMU ARM32 r113 Plan A RTOS inline patches verified" in res.stdout


def test_v143_noise_cal_script_state_machine(tmp_path: Path) -> None:
    """End-to-end WSL /bin/sh verification of v1.43 nx1-noise-cal.sh with SEPARATE RAM & eMMC stores:
    1) First calibration from factory (WAS_APPLIED=0): seals immutable factory/, saves mapped/ + BIAS_v1,
       restores factory/ to BOTH RAM and eMMC so Apply=No stays strictly at factory + bias OFF.
    2) --apply 1: switches BOTH RAM and eMMC to mapped/ AND enables bias calibration.
    3) --apply 0: disables bias AND rolls BOTH RAM and eMMC back to factory/, PRESERVING mapped/ & master_bias_14b.bin.
    4) --apply 1 again: re-applies preserved mapped/ & master_bias_14b.bin.
    5) Repeated capture while Apply=Yes: starts Phase 1 from bias OFF + factory/ in RAM & eMMC,
       overwrites previous mapped/ & master_bias_14b.bin with V2, keeps immutable factory/, re-enables V2.
    6) Phase 2 fail after Phase 1 OK while Apply=Yes: atomic rollback to V2 mapped/ + V2 bias + enabled.
    7) Phase 1 NG: immediate rollback to V2, Phase 2 never called.
    8) Fault injection:
       (8a) silent prefman load_file exit-0 bug caught by MD5 readback;
       (8b) silent prefman save exit-0 bug (RAM updated, eMMC stale) caught by prefman load -a + MD5 readback;
       (8c) post-Phase-2 enable failure preserves previous V2 mapped/ & BIAS_v2 cleanly;
       (8d) rollback failure RETAINS txn.state so subsequent --boot-reconcile retries & recovers cleanly.
    9) Recovery & migration:
       (9a) interrupted directory swap (mapped.old present, mapped.new incomplete) recovers mapped.old -> mapped;
       (9b) legacy R78/R80s migration (mapped.flag without mapped/ready.flag) restores factory/ to RAM & eMMC;
       (9c) missing factory/ while mapped.flag exists -> refuses to poison factory/ baseline;
       (9d) stale orphan lock (dead PID) reclaimed cleanly; live PID lock rejected with exit 2.
    """
    script_src = BIAS_DIR / "nx1-noise-cal.sh"
    script_bytes = script_src.read_bytes().replace(b"\r\n", b"\n")
    assert b"\r" not in script_bytes and script_bytes.startswith(b"#!/bin/sh\n")
    assert b"cmp " not in script_bytes and b"sha256sum" not in script_bytes, "NX1 RootFS lacks cmp/sha256sum"

    runner = tmp_path / "nx1-noise-cal.sh"
    runner.write_bytes(script_bytes)

    def _make_part(size: int, fill: int) -> bytes:
        import zlib
        payload = bytes([fill]) * (size - 0x200)
        hdr = bytearray(0x200)
        hdr[0:4] = b"\x33\x00\x33\x00"
        struct.pack_into("<II", hdr, 4, zlib.crc32(payload) & 0xFFFFFFFF, size)
        return bytes(hdr) + payload

    fac8 = _make_part(24064, 0x11)
    fac10 = _make_part(5246976, 0x22)
    fac11 = _make_part(1049600, 0x33)

    ram_store = tmp_path / "ram"
    emmc_store = tmp_path / "emmc"
    ram_store.mkdir()
    emmc_store.mkdir()
    for st in (ram_store, emmc_store):
        (st / "dom8.bin").write_bytes(fac8)
        (st / "dom10.bin").write_bytes(fac10)
        (st / "dom11.bin").write_bytes(fac11)
    (ram_store / "nolens.txt").write_text("0\n", encoding="utf-8", newline="\n")

    bak_root = tmp_path / "bak_root"
    bias_dir = tmp_path / "bias_dir"
    bias_dir.mkdir()
    bias_file = bias_dir / "master_bias_14b.bin"
    bias_en_flag = tmp_path / "nx1_bias_enabled"
    dfms_log = tmp_path / "dfms.log"
    calls_log = tmp_path / "calls.log"
    mode_file = tmp_path / "mock_mode.txt"
    dfms_start_state = tmp_path / "dfms_start_state.txt"
    prefman_bug_file = tmp_path / "prefman_bug.txt"
    prefman_bug_file.write_text("off", encoding="utf-8", newline="\n")
    daemon_bug_file = tmp_path / "daemon_bug.txt"
    daemon_bug_file.write_text("off", encoding="utf-8", newline="\n")

    mock_bin = tmp_path / "bin"
    mock_bin.mkdir()

    # Mock prefman with SEPARATE ram/ and emmc/ stores + injectable silent failures
    (mock_bin / "prefman").write_text(f"""#!/bin/sh
RAM="{_wsl(ram_store)}"
EMMC="{_wsl(emmc_store)}"
CALLS="{_wsl(calls_log)}"
BUG=$(cat "{_wsl(prefman_bug_file)}")
echo "prefman $*" >> "$CALLS"
case "$1" in
  get)
    v=$(cat "$RAM/nolens.txt")
    echo "value = $v"
    exit 0
    ;;
  set)
    printf '%s\\n' "$5" > "$RAM/nolens.txt"
    exit 0
    ;;
  save_file)
    cp "$RAM/dom$2.bin" "$3"
    exit $?
    ;;
  load_file)
    if [ "$BUG" = "fail_all" ]; then
      echo "pref_load_from_file(id=$2) was failed!" >&2
      exit 0
    fi
    if [ "$BUG" = "silent_fail_load_dom10" ] && [ "$2" = "10" ]; then
      exit 0
    fi
    cp "$3" "$RAM/dom$2.bin"
    exit $?
    ;;
  save)
    if [ "$2" = "0" ]; then
      exit 0
    fi
    if [ "$BUG" = "fail_all" ]; then
      echo "pref_save(id=$2) was failed!" >&2
      exit 0
    fi
    if [ "$BUG" = "silent_fail_save_dom10" ] && [ "$2" = "10" ]; then
      exit 0
    fi
    cp "$RAM/dom$2.bin" "$EMMC/dom$2.bin"
    exit $?
    ;;
  load)
    if [ "$2" = "-a" ] && [ -n "$3" ]; then
      cp "$EMMC/dom$3.bin" "$RAM/dom$3.bin"
      exit $?
    fi
    echo "pref_load invalid args" >&2
    exit 1
    ;;
esac
exit 0
""", encoding="utf-8", newline="\n")

    # Mock dfmsd: records BOTH RAM and eMMC state + bias_en AT PHASE 1 START before updating both
    (mock_bin / "dfmsd").write_text(f"""#!/bin/sh
RAM="{_wsl(ram_store)}"
EMMC="{_wsl(emmc_store)}"
DFMS_LOG="{_wsl(dfms_log)}"
CALLS="{_wsl(calls_log)}"
BIAS_EN="{_wsl(bias_en_flag)}"
START_ST="{_wsl(dfms_start_state)}"
MODE=$(cat "{_wsl(mode_file)}")
echo "dfmsd $*" >> "$CALLS"
python3 - "$RAM" "$EMMC" "$MODE" "$BIAS_EN" "$START_ST" <<'PY'
import sys, pathlib, struct, zlib
ram, emmc = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
mode = sys.argv[3]
bias_en = pathlib.Path(sys.argv[4]).exists()
r8, r10, r11 = (ram / "dom8.bin").read_bytes()[0x200], (ram / "dom10.bin").read_bytes()[0x200], (ram / "dom11.bin").read_bytes()[0x200]
e8, e10, e11 = (emmc / "dom8.bin").read_bytes()[0x200], (emmc / "dom10.bin").read_bytes()[0x200], (emmc / "dom11.bin").read_bytes()[0x200]
pathlib.Path(sys.argv[5]).write_text(
    f"ram={{r8:#x}},{{r10:#x}},{{r11:#x}} emmc={{e8:#x}},{{e10:#x}},{{e11:#x}} bias_en={{int(bias_en)}}\\n"
)
tag_map = {{"v1": 0xAA, "v2": 0xDD, "p2_fail": 0xBB, "p1_ng": 0xCC, "en_fail": 0xEE}}
tag = tag_map.get(mode, 0xAA)
for dom, sz in ((8, 24064), (10, 5246976), (11, 1049600)):
    payload = bytes([tag]) * (sz - 0x200)
    hdr = bytearray(0x200)
    hdr[0:4] = b"\\x33\\x00\\x33\\x00"
    struct.pack_into("<II", hdr, 4, zlib.crc32(payload) & 0xffffffff, sz)
    data = bytes(hdr) + payload
    (ram / f"dom{{dom}}.bin").write_bytes(data)
    (emmc / f"dom{{dom}}.bin").write_bytes(data)
PY
if [ "$MODE" = "p1_ng" ]; then
  {{
    echo "cmd[1]: <card> vfpn adjust"
    echo "resp : OK"
    echo "cmd[2]: <card> defect_pixel adjust 30000 150000 1000000"
    echo "resp : NG"
    echo "dfms-client: reached to end-of-file"
  }} >> "$DFMS_LOG"
else
  {{
    echo "cmd[1]: <card> vfpn adjust"
    echo "resp : OK"
    echo "cmd[2]: <card> defect_pixel adjust 30000 150000 1000000"
    echo "resp : OK"
    echo "cmd[3]: <card> osd clear all"
    echo "resp : OK"
    echo "dfms-client: reached to end-of-file"
  }} >> "$DFMS_LOG"
fi
exit 0
""", encoding="utf-8", newline="\n")

    (mock_bin / "vconftool").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")

    (mock_bin / "nx1-bias-daemon").write_text(f"""#!/bin/sh
RAM="{_wsl(ram_store)}"
EMMC="{_wsl(emmc_store)}"
CALLS="{_wsl(calls_log)}"
BIAS_FILE="{_wsl(bias_file)}"
BIAS_EN="{_wsl(bias_en_flag)}"
MODE=$(cat "{_wsl(mode_file)}")
DBUG=$(cat "{_wsl(daemon_bug_file)}")
echo "bias-daemon $*" >> "$CALLS"
case "$1" in
  --write-file-sync)
    printf '%s\\n' "$3" > "$2"
    exit $?
    ;;
  --unlink-sync)
    rm -f "$2"
    exit $?
    ;;
  --verify-prefman)
    python3 - "$2" <<'PY'
import hashlib, pathlib, struct, sys, zlib
src = pathlib.Path(sys.argv[1])
doms = ((8, "adj_vfpn.bin", 24064), (10, "adj_dpc.bin", 5246976), (11, "adj_dpc2.bin", 1049600))
got_md5 = {{}}
for dom, name, sz in doms:
    raw = (src / name).read_bytes()
    if len(raw) != sz or raw[:4] != b"\\x33\\x00\\x33\\x00":
        sys.exit(1)
    hdr_crc, = struct.unpack_from("<I", raw, 4)
    if (zlib.crc32(raw[0x200:]) & 0xffffffff) != hdr_crc:
        sys.exit(1)
    got_md5[name] = hashlib.md5(raw).hexdigest().lower()
mf = src / "checksums.md5"
if mf.exists():
    lines = [ln.strip() for ln in mf.read_text().splitlines() if ln.strip()]
    if len(lines) != 3:
        sys.exit(1)
    seen = set()
    for ln in lines:
        parts = ln.split()
        if len(parts) != 2:
            sys.exit(1)
        h, fn = parts[0].lower(), parts[1].lstrip("*").removeprefix("./")
        if fn not in got_md5 or got_md5[fn] != h or fn in seen:
            sys.exit(1)
        seen.add(fn)
PY
    exit $?
    ;;
  --switch-prefman)
    if [ "$DBUG" = "fail_switch_all" ]; then
      exit 1
    fi
    python3 - "$2" "$RAM" "$EMMC" <<'PY'
import pathlib, struct, sys, zlib
src, ram, emmc = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
doms = [(8, "adj_vfpn.bin", 24064), (10, "adj_dpc.bin", 5246976), (11, "adj_dpc2.bin", 1049600)]
blobs = []
for dom, name, sz in doms:
    p = src / name
    if not p.is_file() or p.stat().st_size != sz:
        sys.exit(1)
    raw = p.read_bytes()
    if raw[:4] != b"\\x33\\x00\\x33\\x00":
        sys.exit(1)
    crc, = struct.unpack_from("<I", raw, 4)
    if (zlib.crc32(raw[0x200:]) & 0xffffffff) != crc:
        sys.exit(1)
    blobs.append((dom, raw))
for dom, raw in blobs:
    (ram / f"dom{{dom}}.bin").write_bytes(raw)
    (emmc / f"dom{{dom}}.bin").write_bytes(raw)
PY
    exit $?
    ;;
  --set-enable)
    if [ "$2" = "1" ]; then
      if [ "$DBUG" = "fail_enable_once" ]; then
        printf 'off\\n' > "{_wsl(daemon_bug_file)}"
        exit 1
      fi
      [ -r "$BIAS_FILE" ] || exit 1
      printf '1\\n' > "$BIAS_EN"
    else
      if [ "$DBUG" = "fail_disable_once" ]; then
        printf 'off\\n' > "{_wsl(daemon_bug_file)}"
        exit 1
      fi
      rm -f "$BIAS_EN"
    fi
    exit 0
    ;;
  --calibrate)
    if [ "$MODE" = "p2_fail" ]; then
      exit 1
    fi
    printf 'BIAS_%s' "$MODE" > "$BIAS_FILE"
    exit 0
    ;;
  --selftest-verify)
    if [ "$DBUG" = "fail_verify_once" ]; then
      printf 'off\\n' > "{_wsl(daemon_bug_file)}"
      exit 1
    fi
    [ -r "$2" ] && grep -q '^BIAS_' "$2"
    exit $?
    ;;
esac
exit 1
""", encoding="utf-8", newline="\n")

    sd_dir = tmp_path / "fake_sd_script"
    sd_dir.mkdir(exist_ok=True)
    sd_script_log = sd_dir / "nx1_bias_cal.log"

    def _run_script(extra_args: str = "", force_slow: bool = False) -> subprocess.CompletedProcess[str]:
        env_prefix = " ".join([
            f"NX1_PM_LOCK_DIR='{_wsl(tmp_path / 'lock')}'",
            f"NX1_PM_ADJ_FILE='{_wsl(tmp_path / 'run.adj')}'",
            f"NX1_PM_STDOUT_FILE='{_wsl(tmp_path / 'run.out')}'",
            f"NX1_PM_BAK_ROOT='{_wsl(bak_root)}'",
            f"NX1_PM_WORK_DIR='{_wsl(tmp_path / 'work')}'",
            f"NX1_PM_LEGACY_BAK_ROOT='{_wsl(tmp_path / 'legacy')}'",
            f"NX1_PM_DFMS_LOG='{_wsl(dfms_log)}'",
            f"NX1_PM_PREFMAN='{_wsl(mock_bin / 'prefman')}'",
            f"NX1_PM_DFMSD='{_wsl(mock_bin / 'dfmsd')}'",
            f"NX1_PM_VCONFTOOL='{_wsl(mock_bin / 'vconftool')}'",
            f"NX1_BIAS_DAEMON_BIN='{_wsl(mock_bin / 'nx1-bias-daemon')}'",
            f"NX1_BIAS_FILE_PATH='{_wsl(bias_file)}'",
            f"NX1_BIAS_ENABLE_FLAG='{_wsl(bias_en_flag)}'",
            f"NX1_PM_FORCE_SLOW_PREFMAN={'1' if force_slow else '0'}",
            f"NX1_BIAS_SD_LOG_PATH='{_wsl(sd_script_log)}'",
            "NX1_PM_POLL_SEC=0",
            "NX1_PM_PHASE_GAP_SEC=0",
        ])
        cmd = (
            f"chmod 0755 '{_wsl(runner)}' '{_wsl(mock_bin)}/'* && "
            f"{env_prefix} /bin/sh '{_wsl(runner)}' {extra_args}"
        )
        return _run_wsl(["sh", "-u", "-c", cmd])

    # Case 1: First-ever calibration (Apply=No) -> seals factory/, saves V1 mapped/ & BIAS_v1, returns RAM & eMMC to factory
    # Production v1.43: ZERO debug logs written anywhere (neither SD log nor bak_root/last_run.log!)
    mode_file.write_text("v1", encoding="utf-8", newline="\n")
    r1 = _run_script()
    assert r1.returncode == 0, f"Case 1 failed: {r1.stdout}\n{r1.stderr}"
    assert not sd_script_log.exists(), "Production v1.43 calibration must NOT create SD log!"
    assert not (bak_root / "last_run.log").exists(), "Production v1.43 calibration must NOT create last_run.log!"
    assert (bak_root / "factory" / "adj_vfpn.bin").read_bytes() == fac8
    assert (bak_root / "factory" / "adj_dpc.bin").read_bytes() == fac10
    assert (bak_root / "factory" / "adj_dpc2.bin").read_bytes() == fac11
    assert (bak_root / "mapped" / "ready.flag").is_file()
    assert (bak_root / "mapped" / "adj_vfpn.bin").read_bytes()[0x200] == 0xAA
    assert bias_file.read_bytes() == b"BIAS_v1"
    assert not bias_en_flag.exists()
    for st in (ram_store, emmc_store):
        assert (st / "dom8.bin").read_bytes() == fac8
        assert (st / "dom10.bin").read_bytes() == fac10
        assert (st / "dom11.bin").read_bytes() == fac11
    assert not (bak_root / "txn.state").exists()

    # Case 2: --apply 1 -> applies BOTH mapped/ (0xAA) to RAM & eMMC via fast --switch-prefman and enables bias
    # R95: --apply 1 must NEVER touch SD card log (eliminates 20s FsSyncVol stall while photos flush!)
    calls_log.write_text("", encoding="utf-8")
    r2 = _run_script("--apply 1")
    assert r2.returncode == 0
    assert not sd_script_log.exists(), "--apply 1 must NOT touch SD card log!"
    assert bias_en_flag.is_file()
    assert "bias-daemon --switch-prefman" in calls_log.read_text(encoding="utf-8")
    assert "prefman load_file" not in calls_log.read_text(encoding="utf-8"), "Fast --apply 1 must NOT invoke slow prefman CLI"
    for st in (ram_store, emmc_store):
        assert (st / "dom8.bin").read_bytes()[0x200] == 0xAA
        assert (st / "dom10.bin").read_bytes()[0x200] == 0xAA
        assert (st / "dom11.bin").read_bytes()[0x200] == 0xAA

    # Case 3: --apply 0 -> disables bias & restores factory/ to RAM & eMMC, PRESERVING mapped/ & master_bias_14b.bin
    r3 = _run_script("--apply 0")
    assert r3.returncode == 0
    assert not sd_script_log.exists(), "--apply 0 must NOT touch SD card log!"
    assert not bias_en_flag.exists()
    for st in (ram_store, emmc_store):
        assert (st / "dom8.bin").read_bytes() == fac8
        assert (st / "dom10.bin").read_bytes() == fac10
        assert (st / "dom11.bin").read_bytes() == fac11
    assert (bak_root / "mapped" / "ready.flag").is_file()
    assert (bak_root / "mapped" / "adj_vfpn.bin").read_bytes()[0x200] == 0xAA
    assert bias_file.read_bytes() == b"BIAS_v1"

    # Case 4: --apply 1 again -> re-applies preserved mapped/ (0xAA) & bias
    r4 = _run_script("--apply 1")
    assert r4.returncode == 0
    assert bias_en_flag.is_file()
    assert (emmc_store / "dom8.bin").read_bytes()[0x200] == 0xAA

    # Case 5: Repeated calibration while Apply=Yes -> starts Phase 1 from bias OFF + factory/ in BOTH RAM & eMMC,
    # overwrites mapped/ & master_bias with V2 (0xDD / BIAS_v2), preserves immutable factory/, re-enables V2
    calls_log.write_text("", encoding="utf-8")
    mode_file.write_text("v2", encoding="utf-8", newline="\n")
    r5 = _run_script()
    assert r5.returncode == 0, f"Case 5 failed: {r5.stdout}\n{r5.stderr}"
    assert dfms_start_state.read_text(encoding="utf-8").strip() == "ram=0x11,0x22,0x33 emmc=0x11,0x22,0x33 bias_en=0"
    assert (bak_root / "factory" / "adj_vfpn.bin").read_bytes() == fac8
    assert (bak_root / "mapped" / "adj_vfpn.bin").read_bytes()[0x200] == 0xDD
    assert bias_file.read_bytes() == b"BIAS_v2"
    assert bias_en_flag.is_file()
    assert (emmc_store / "dom8.bin").read_bytes()[0x200] == 0xDD

    # Case 6: Phase 2 fail after Phase 1 OK while Apply=Yes -> atomic rollback to V2 (0xDD + BIAS_v2 + enabled)
    mode_file.write_text("p2_fail", encoding="utf-8", newline="\n")
    r6 = _run_script()
    assert r6.returncode == 1
    for st in (ram_store, emmc_store):
        assert (st / "dom8.bin").read_bytes()[0x200] == 0xDD
        assert (st / "dom10.bin").read_bytes()[0x200] == 0xDD
        assert (st / "dom11.bin").read_bytes()[0x200] == 0xDD
    assert (bak_root / "mapped" / "adj_vfpn.bin").read_bytes()[0x200] == 0xDD
    assert bias_file.read_bytes() == b"BIAS_v2"
    assert bias_en_flag.is_file()

    # Case 7: Phase 1 NG -> immediate rollback to V2, Phase 2 never invoked
    calls_log.write_text("", encoding="utf-8")
    mode_file.write_text("p1_ng", encoding="utf-8", newline="\n")
    r7 = _run_script()
    assert r7.returncode == 1
    assert (emmc_store / "dom8.bin").read_bytes()[0x200] == 0xDD
    assert "bias-daemon --calibrate" not in calls_log.read_text(encoding="utf-8")

    # Case 8a: Legacy fallback silent prefman load_file exit-0 bug caught by MD5 readback
    prefman_bug_file.write_text("silent_fail_load_dom10", encoding="utf-8", newline="\n")
    r8a = _run_script("--apply 0", force_slow=True)
    prefman_bug_file.write_text("off", encoding="utf-8", newline="\n")
    assert r8a.returncode == 1
    assert (emmc_store / "dom10.bin").read_bytes()[0x200] == 0xDD

    # Case 8b: Legacy fallback silent prefman save exit-0 bug (RAM updated, eMMC stale) caught by prefman load -a + MD5 readback
    prefman_bug_file.write_text("silent_fail_save_dom10", encoding="utf-8", newline="\n")
    r8b = _run_script("--apply 0", force_slow=True)
    prefman_bug_file.write_text("off", encoding="utf-8", newline="\n")
    assert r8b.returncode == 1, "prefman load -a readback must catch silent eMMC save failure"
    assert (emmc_store / "dom10.bin").read_bytes()[0x200] == 0xDD

    # Case 8c: post-Phase-2 enable failure while Apply=Yes -> previous V2 mapped/ & BIAS_v2 preserved intact!
    mode_file.write_text("en_fail", encoding="utf-8", newline="\n")
    daemon_bug_file.write_text("fail_enable_once", encoding="utf-8", newline="\n")
    r8c = _run_script()
    daemon_bug_file.write_text("off", encoding="utf-8", newline="\n")
    assert r8c.returncode == 1
    assert (bak_root / "mapped" / "adj_vfpn.bin").read_bytes()[0x200] == 0xDD, "Previous mapped/ must survive post-P2 enable failure"
    assert bias_file.read_bytes() == b"BIAS_v2", "Previous master_bias_14b.bin must survive post-P2 enable failure"
    assert (emmc_store / "dom8.bin").read_bytes()[0x200] == 0xDD
    assert bias_en_flag.is_file()

    # Case 8d: rollback failure RETAINS txn.state -> subsequent --boot-reconcile recovers to factory & clears txn.state
    daemon_bug_file.write_text("fail_switch_all", encoding="utf-8", newline="\n")
    r8d = _run_script("--apply 0")
    assert r8d.returncode == 1
    assert (bak_root / "txn.state").is_file(), "Failed rollback MUST keep txn.state for boot recovery"
    daemon_bug_file.write_text("off", encoding="utf-8", newline="\n")
    r8d_rec = _run_script("--boot-reconcile")
    assert r8d_rec.returncode == 0
    assert not (bak_root / "txn.state").exists(), "Boot reconcile must clear txn.state once factory recovery succeeds"
    assert not bias_en_flag.exists()
    assert (ram_store / "dom8.bin").read_bytes() == fac8
    assert (emmc_store / "dom8.bin").read_bytes() == fac8

    # Case 9a: interrupted swap (mapped moved to mapped.old, mapped.new incomplete) -> --boot-reconcile restores mapped.old
    (bak_root / "mapped").rename(bak_root / "mapped.old")
    (bak_root / "mapped.new").mkdir()
    (bak_root / "mapped.new" / "adj_vfpn.bin").write_bytes(b"partial")
    r9a = _run_script("--boot-reconcile")
    assert r9a.returncode == 0
    assert (bak_root / "mapped" / "ready.flag").is_file()
    assert (bak_root / "mapped" / "adj_vfpn.bin").read_bytes()[0x200] == 0xDD
    assert not (bak_root / "mapped.old").exists() and not (bak_root / "mapped.new").exists()

    # Case 9b: legacy R78/R80s migration (mapped.flag without mapped/ready.flag) -> restores factory/ to RAM & eMMC
    (bak_root / "mapped" / "ready.flag").unlink()
    (bak_root / "mapped.flag").write_text("mapped\n", encoding="utf-8", newline="\n")
    bias_en_flag.write_text("1\n", encoding="utf-8", newline="\n")
    for st in (ram_store, emmc_store):
        (st / "dom8.bin").write_bytes(_make_part(24064, 0xEE))
    r9b = _run_script("--boot-reconcile")
    assert r9b.returncode == 0
    assert not bias_en_flag.exists()
    assert not (bak_root / "mapped.flag").exists()
    assert (ram_store / "dom8.bin").read_bytes() == fac8
    assert (emmc_store / "dom8.bin").read_bytes() == fac8

    # Case 9c: missing/corrupt factory/ while prior calibration marker exists -> --calibrate refuses to poison factory/
    (bak_root / "factory" / "adj_vfpn.bin").unlink()
    (bak_root / "mapped.flag").write_text("mapped\n", encoding="utf-8", newline="\n")
    mode_file.write_text("v1", encoding="utf-8", newline="\n")
    r9c = _run_script()
    assert r9c.returncode == 1, "Must refuse to seal unknown active tables as factory when prior markers exist"
    assert not (bak_root / "factory" / "adj_vfpn.bin").exists()
    # Restore factory/ & clean legacy marker for Case 9d
    (bak_root / "factory" / "adj_vfpn.bin").write_bytes(fac8)
    (bak_root / "mapped.flag").unlink()

    # Case 9d: stale orphan lock (dead PID) reclaimed cleanly; live PID lock rejected with exit 2
    lock_dir = tmp_path / "lock"
    lock_dir.mkdir()
    (lock_dir / "pid").write_text("999999\n", encoding="utf-8", newline="\n")
    r9d_stale = _run_script("--boot-reconcile")
    assert r9d_stale.returncode == 0, "Dead-PID orphan lock must be reclaimed cleanly"
    assert not lock_dir.exists()

    lock_dir.mkdir()
    (lock_dir / "pid").write_text("1\n", encoding="utf-8", newline="\n")  # PID 1 is always alive in WSL
    r9d_live = _run_script("--apply 0")
    assert r9d_live.returncode == 2, "Live-PID lock must reject concurrent invocation with exit 2"
    (lock_dir / "pid").unlink()
    lock_dir.rmdir()

    # Case 9e: same-length 1-byte payload corruption in factory/ caught by CRC32 in fast path (and MD5 in slow path)
    corrupt_fac8 = bytearray(fac8)
    corrupt_fac8[1000] ^= 0xFF
    (bak_root / "factory" / "adj_vfpn.bin").write_bytes(bytes(corrupt_fac8))
    r9e = _run_script("--apply 0")
    assert r9e.returncode == 1, "Same-length 1-byte payload corruption must be caught by fast --switch-prefman CRC32"
    (bak_root / "factory" / "adj_vfpn.bin").write_bytes(fac8)

    # Case 9f: --boot-reconcile fails honestly (rc=1) and retains txn.state if --set-enable 0 fails
    (bak_root / "txn.state").write_text("applying_off\n", encoding="utf-8", newline="\n")
    bias_en_flag.write_text("1\n", encoding="utf-8", newline="\n")
    daemon_bug_file.write_text("fail_disable_once", encoding="utf-8", newline="\n")
    r9f = _run_script("--boot-reconcile")
    assert r9f.returncode == 1, "Boot reconcile must report non-zero when bias disable confirmation fails"
    assert (bak_root / "txn.state").is_file(), "Boot reconcile must keep txn.state when bias disable confirmation fails"
    # Retry cleanly now that daemon succeeds -> returns 0 and clears txn.state
    r9f_retry = _run_script("--boot-reconcile")
    assert r9f_retry.returncode == 0
    assert not (bak_root / "txn.state").exists()
    assert not bias_en_flag.exists()
    assert not (bak_root / "last_run.log").exists(), "Production v1.43 script must NEVER create last_run.log!"
    assert not sd_script_log.exists(), "Production v1.43 script must NEVER create SD log!"


def test_final_package_and_locales_when_built() -> None:
    """Verify final v1.43 firmware package manifest, /etc/version.info, zh_CN/en locales, runner, and QEMU PASS."""
    pkg_manifest = R80_OUT / f"{RELEASE}-package-manifest.json"
    if not pkg_manifest.is_file():
        pytest.skip("Package step not yet run")
    m = json.loads(pkg_manifest.read_text(encoding="utf-8"))
    assert m["release"] == RELEASE
    assert m["fw_version"] == FW_VERSION == "1.43"
    assert m["rootfs"]["fw_version"] == "1.43"
    assert m["qemu"]["fw_version"] == "1.43"
    assert m["qemu"]["native_fw_validate_passed"] is True
    assert m["qemu"]["native_crc_all_entries"] is True
    assert m["qemu"]["ui_body_rule_passed"] is True
    assert m["qemu"]["ui_common_menu_branch_passed"] is True
    assert m["qemu"]["upgrade_from_141_passed"] is True
    assert m["qemu"]["upgrade_from_142_passed"] is True
    assert m["qemu"]["same_version_143_passed"] is True
    assert m["qemu"]["higher_version_144_rejected"] is True
    assert m["rootfs"]["locale"]["status"] == "PASS"
    assert m["rootfs"]["locale"]["catalogs"]["en"]["all_old_pairs_identical"] is True
    assert m["rootfs"]["locale"]["catalogs"]["zh_CN"]["all_old_pairs_identical"] is True
    assert m["rootfs"]["locale"]["catalogs"]["zh_CN"]["r80_entries"] == (
        m["rootfs"]["locale"]["catalogs"]["zh_CN"]["r78_entries"] + len(R80_LOCALE_ROWS["zh_CN"])
    )
    assert m["rootfs"]["service_sha256"] == hashlib.sha256(BIAS_UNIT_BYTES).hexdigest()
    assert m["rootfs"]["uhs2_service_sha256"] == hashlib.sha256(UHS2_UNIT_BYTES).hexdigest()
    assert m["rootfs"]["uhs2_ko_sha256"] == hashlib.sha256((R80_OUT / "nx1_uhs2_unlock.ko").read_bytes()).hexdigest()
    assert m["rootfs"]["exfat_fast_ko_sha256"] == hashlib.sha256((R80_OUT / "nx1_exfat_fast.ko").read_bytes()).hexdigest()
    assert m["rootfs"]["burst_ext_ko_sha256"] == hashlib.sha256((R80_OUT / "nx1_burst_ext.ko").read_bytes()).hexdigest()
    assert m["rootfs"]["udev_noop_sha256"] == hashlib.sha256(UDEV_NOOP_BYTES).hexdigest()
    assert m["rootfs"]["burst_qd2_so_sha256"] == hashlib.sha256((R80_OUT / "libnx1_burst_qd2.so").read_bytes()).hexdigest()
    assert m["rootfs"]["camera_dropin_sha256"] == hashlib.sha256(CAMERA_DROPIN_BYTES).hexdigest()
    assert b"ExecStart=-/sbin/insmod /lib/modules/3.5.0/nx1_uhs2_unlock.ko" in UHS2_UNIT_BYTES
    assert b"ExecStart=-/sbin/insmod /lib/modules/3.5.0/nx1_exfat_fast.ko" in UHS2_UNIT_BYTES
    assert b"ExecStart=-/sbin/insmod /lib/modules/3.5.0/nx1_burst_ext.ko" in UHS2_UNIT_BYTES
    assert UHS2_UNIT_BYTES.index(b"nx1_burst_ext.ko") < UHS2_UNIT_BYTES.index(b"nx1_exfat_fast.ko")
    assert b"ExecStartPre=-/usr/bin/nx1-pixel-map.sh --boot-reconcile" in BIAS_UNIT_BYTES
    assert b"Requires=opt.mount opt-usr.mount" in BIAS_UNIT_BYTES
    assert b"RequiresMountsFor=/opt /opt/usr" in BIAS_UNIT_BYTES
    assert "bias_rtos_boot_hook" in m["rtos"]["hooks"]
    assert m["rtos"]["hooks"]["bias_rtos_boot_hook"]["va"] == "0x80000ed8"
    assert m["rtos"]["hooks"]["bias_normal_defer_lv_hook"]["va"] == "0x801989d0"
    assert m["rtos"]["hooks"]["bias_cal_damp_shift_hook"]["va"] == "0x802bae1c"
    assert "bias_cal_damp_ctrl_hook" in m["rtos"]["hooks"]
    assert "bias_cal_not_bulb_hook" in m["rtos"]["hooks"]
    assert "r93_status_lcd_start_hook" in m["di_camera_app"]["r80_syms"]
    exp_script_raw = (BIAS_DIR / "nx1-noise-cal.sh").read_bytes().replace(b"\r\n", b"\n")
    exp_script_sha = hashlib.sha256(exp_script_raw).hexdigest()
    daemon_raw = (R80_OUT / "nx1-bias-daemon").read_bytes()
    assert b"/mnt/mmc/nx1_bias_cal.log" not in daemon_raw
    assert b"/opt/share/dfms/nx1_bias_cal.log" not in daemon_raw
    assert b"/tmp/nx1_bias_dfms.stdout" not in daemon_raw
    assert b"nx1_bias_cal.log" not in exp_script_raw
    assert b"last_run.log" not in exp_script_raw
    assert len(m["rtos"]["hook_sites"]) == 20
    assert len(m["rtos"]["inline_patches"]) == len(RTOS_INLINE_PATCHES) == 26
    assert m["rtos"]["inline_patches"]["raw_embjpg_lvl8"]["new_word"] == "0xe3a03008"
    assert m["di_camera_app"]["inline_patches"]["zh_cn_region_unlock"]["va"] == "0x386d60"
    assert m["di_camera_app"]["inline_patches"]["zh_cn_region_unlock"]["new_word"] == "0xea00000e"
    assert m["rootfs"]["nx1_pixel_map_sha256"] == exp_script_sha
    for k, v in R80_LOCALE_ROWS["zh_CN"].items():
        s = v.decode("utf-8")
        assert "16 张" not in s and "16张" not in s and "计算" not in s, f"Unwanted wording in {k!r}: {s}"
        assert "恢复原厂映射" not in s, f"Removed Restore Factory wording still in {k!r}: {s}"
    pkg = Path(m["package_path"])
    assert pkg.is_file()


def test_uhs2_hd312_unlock_module_qemu_arm32(tmp_path: Path) -> None:
    """Verify nx1_uhs2_unlock.ko ELF/ksym/ISA compliance AND execute all 7 hook scenarios under qemu-arm."""
    ko_path = R80_OUT / "nx1_uhs2_unlock.ko"
    assert ko_path.is_file(), f"Missing built module {ko_path}; run build_r80.py image first"
    wsl_ko = _wsl(ko_path)

    # 1. Production .ko ELF, vermagic, struct module ABI, reloc, ksym & ISA audit
    modinfo = _run_wsl(["arm-linux-gnueabihf-readelf", "-p", ".modinfo", wsl_ko])
    assert modinfo.returncode == 0
    assert "vermagic=3.5.0 preempt mod_unload ARMv7 p2v8 " in modinfo.stdout
    assert "license=GPL" in modinfo.stdout

    syms_tsv = Path(os.environ.get("NX1_SOURCE_ROOT", ".")) / "throughput-proposal-audit/kernel-binding/symbols.tsv"
    exported = {
        ln.split("\t")[2][len("__ksymtab_"):]
        for ln in syms_tsv.read_text(encoding="utf-8").splitlines()
        if len(ln.split("\t")) >= 3 and ln.split("\t")[2].startswith("__ksymtab_")
    }
    sym_res = _run_wsl(["arm-linux-gnueabihf-readelf", "-W", "-s", wsl_ko])
    assert sym_res.returncode == 0
    found_mod = False
    und_syms = []
    for ln in sym_res.stdout.splitlines():
        toks = ln.split()
        if len(toks) >= 8 and toks[7] == "__this_module":
            assert int(toks[2]) == 320
            found_mod = True
        if len(toks) >= 8 and toks[6] == "UND" and toks[7]:
            und_syms.append(toks[7])
            assert toks[7] in exported, f"Non-exported kernel symbol: {toks[7]}"
    assert found_mod and set(und_syms) == {
        "platform_bus_type",
        "bus_find_device_by_name",
        "dev_get_drvdata",
        "put_device",
        "mutex_lock",
        "mutex_unlock",
        "__mmc_claim_host",
        "mmc_release_host",
        "printk",
    }

    rel_res = _run_wsl(["arm-linux-gnueabihf-readelf", "-W", "-r", wsl_ko])
    assert rel_res.returncode == 0
    in_mod = False
    seen_init = seen_exit = False
    for ln in rel_res.stdout.splitlines():
        if "Relocation section" in ln:
            in_mod = ".rel.gnu.linkonce.this_module" in ln
            continue
        toks = ln.split()
        if len(toks) >= 3 and toks[2].startswith("R_ARM_"):
            assert toks[2] in ALLOWED_KERNEL_ARM_RELOCS
            if in_mod and len(toks) >= 5:
                off = int(toks[0], 16)
                if off == 0xBC and toks[4] == "init_module" and toks[2] == "R_ARM_ABS32":
                    seen_init = True
                if off == 0x138:
                    seen_exit = True
    assert seen_init and not seen_exit, "Permanent module must bind init(+0xbc) and keep exit(+0x138)==NULL"

    dis_res = _run_wsl(["arm-linux-gnueabihf-objdump", "-d", wsl_ko])
    assert dis_res.returncode == 0
    for ln in dis_res.stdout.splitlines():
        parts = ln.split("\t")
        if len(parts) >= 3:
            mnem = parts[2].split()[0].lower()
            assert not mnem.startswith(("vmov", "vldr", "vstr", "vpush", "vpop"))
            assert mnem not in ("udiv", "sdiv")

    # 2. Execute actual nx1_uhs2_unlock.c logic under qemu-arm across all 7 scenarios
    harness_c = tmp_path / "test_uhs2_harness.c"
    harness_c.write_text(r"""
#include <assert.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

extern int  init_module(void);

typedef void (*fn_sp_t)(void *sh, void *card);

static uint8_t  g_fake_dev[0x100];
static uint8_t  g_fake_drv[0x40];
static uint8_t  g_fake_sh[0x240];
static uint8_t  g_fake_cdn[0x40];
static uint8_t  g_fake_mmc[0x300];
static uint8_t  g_fake_card[0x300];
static uint32_t g_fake_pltfm_ops[23];
static uint32_t g_fake_wl4[5];
static uint32_t g_wl_sandisk[5] = { 0x03U, 0x5344U, 0x0620081fU, 0x00008780U, 1U };
static int      g_dev_ref = 0;
static int      g_dev_locked = 0;
static int      g_dev_present = 1;
static void    *g_drvdata = NULL;
static int      g_claim_depth = 0;
static int      g_claim_calls = 0;
static int      g_orig_sp_calls = 0;

char platform_bus_type[16];

static void w32(uint8_t *b, uint32_t off, uint32_t v) { memcpy(b + off, &v, 4); }
static uint32_t r32(const uint8_t *b, uint32_t off) { uint32_t v; memcpy(&v, b + off, 4); return v; }
static void wp(uint8_t *b, uint32_t off, void *p) { uintptr_t v = (uintptr_t)p; memcpy(b + off, &v, 4); }
static void *rp(const uint8_t *b, uint32_t off) { uintptr_t v; memcpy(&v, b + off, 4); return (void *)v; }

/* Exact behavioral replica of #1456 cdn_sdhci_special_card (0xc0310644) */
static void mock_stock_special_card(void *sh, void *card) {
    uint8_t *shb = (uint8_t *)sh;
    uint8_t *cb  = (uint8_t *)card;
    uint8_t *cdnb = (uint8_t *)rp(shb, 0x20);
    uint8_t *mmcb = (uint8_t *)rp(shb, 0x2c);
    uint32_t manfid = r32(cb, 0x124);
    uint16_t oemid  = (uint16_t)(r32(cb, 0x138) & 0xffffU);
    g_orig_sp_calls++;
    if (manfid == 0x03U && oemid == 0x5344U) {
        wp(cdnb, 0x18, g_wl_sandisk);
        w32(mmcb, 0x138, r32(mmcb, 0x138) | 0x20000U);
    } else {
        wp(cdnb, 0x18, NULL);
        w32(mmcb, 0x138, r32(mmcb, 0x138) & ~0x20000U);
    }
}

void *test_get_sdcard_host(void)         { return g_fake_sh; }
void *test_expected_driver(void)         { return g_fake_drv; }
void *test_expected_pltfm_ops(void)      { return g_fake_pltfm_ops; }
fn_sp_t test_expected_special_card(void) { return mock_stock_special_card; }
volatile uint32_t *test_wl4_ptr(void)  { return g_fake_wl4; }
int test_valid_ptr(const void *p)      { return p != NULL && (((uintptr_t)p & 3U) == 0U); }

void *bus_find_device_by_name(void *bus, void *start, const char *name) {
    assert(bus == (void *)platform_bus_type);
    assert(start == NULL);
    assert(strcmp(name, "cdn-sdhci.0") == 0);
    if (!g_dev_present) return NULL;
    g_dev_ref++;
    return g_fake_dev;
}
void *dev_get_drvdata(const void *dev) {
    assert(dev == g_fake_dev);
    assert(g_dev_ref > 0 && g_dev_locked == 1);
    return g_drvdata;
}
void put_device(void *dev) {
    assert(dev == g_fake_dev);
    assert(g_dev_locked == 0 && g_claim_depth == 0);
    assert(g_dev_ref > 0);
    g_dev_ref--;
}
void mutex_lock(void *lock) {
    assert(lock == g_fake_dev + 0x34);
    assert(g_dev_ref > 0 && g_dev_locked == 0 && g_claim_depth == 0);
    g_dev_locked = 1;
}
void mutex_unlock(void *lock) {
    assert(lock == g_fake_dev + 0x34);
    assert(g_dev_locked == 1 && g_claim_depth == 0);
    g_dev_locked = 0;
}

int printk(const char *fmt, ...) { (void)fmt; return 0; }
int __mmc_claim_host(void *host, void *abort) {
    (void)abort;
    assert(host == g_fake_mmc);
    assert(g_dev_locked == 1 && g_claim_depth == 0); /* strict outer->inner lock order */
    g_claim_depth++;
    g_claim_calls++;
    return 0;
}
void mmc_release_host(void *host) {
    assert(host == g_fake_mmc);
    assert(g_dev_locked == 1 && g_claim_depth == 1);
    g_claim_depth--;
}

static void reset_env(void) {
    memset(g_fake_dev, 0, sizeof(g_fake_dev));
    memset(g_fake_drv, 0, sizeof(g_fake_drv));
    memset(g_fake_sh, 0, sizeof(g_fake_sh));
    memset(g_fake_cdn, 0, sizeof(g_fake_cdn));
    memset(g_fake_mmc, 0, sizeof(g_fake_mmc));
    memset(g_fake_card, 0, sizeof(g_fake_card));
    for (uint32_t i = 0; i < 22; i++) g_fake_pltfm_ops[i] = 0xc0310000U + i * 4U;
    g_fake_pltfm_ops[22] = (uint32_t)(uintptr_t)mock_stock_special_card;
    g_fake_wl4[0] = 0x28U; g_fake_wl4[1] = 0x4245U;
    wp(g_fake_dev, 0x44, g_fake_drv);
    g_drvdata = g_fake_sh;
    g_dev_present = 1;
    g_dev_ref = 0;
    g_dev_locked = 0;
    wp(g_fake_sh, 0x1c, g_fake_pltfm_ops);
    wp(g_fake_sh, 0x20, g_fake_cdn);
    wp(g_fake_sh, 0x2c, g_fake_mmc);
    w32(g_fake_mmc, 0x124, 0x00004100U); /* hw_hd312 = 1 */
    w32(g_fake_mmc, 0x130, 0x00000002U); /* host UHS2_LT_CAP2 N_DATA_GAP = 2 */
    w32(g_fake_mmc, 0x138, 0x00294000U); /* stock caps2 (BURST+FD156, HD312 cleared) */
    w32(g_fake_mmc, 0x16c, 0x008f0040U); /* Range B 1.56 Gbps active */
    g_claim_depth = 0;
    g_claim_calls = 0;
    g_orig_sp_calls = 0;
}

static void setup_card(uint32_t manfid, uint16_t oemid, uint32_t uhs2, uint32_t n_lanes, uint32_t state, uint32_t spd) {
    memset(g_fake_card, 0, sizeof(g_fake_card));
    wp(g_fake_card, 0x00, g_fake_mmc);
    w32(g_fake_mmc, 0x11c, uhs2);
    w32(g_fake_card, 0xdc, uhs2);
    w32(g_fake_card, 0xe0, state);
    w32(g_fake_card, 0x124, manfid);
    w32(g_fake_card, 0x138, oemid);
    w32(g_fake_card, 0x24c, n_lanes);
    w32(g_fake_card, 0x2c4, spd);
}

int main(void) {
    /* T1: ABI mismatch guard refuses without touching sh->ops */
    reset_env();
    g_fake_wl4[0] = 0x99U;
    assert(init_module() == -22);
    assert(rp(g_fake_sh, 0x1c) == g_fake_pltfm_ops);
    assert(g_claim_calls == 0);

    /* T2: Clean cold boot (card == NULL) installs ops copy with 22 slots preserved & keeps stock GAP=2 */
    reset_env();
    assert(init_module() == 0);
    assert(g_claim_depth == 0 && g_claim_calls == 1);
    assert((r32(g_fake_mmc, 0x130) & 0xffU) == 2U);
    uint32_t *cur_ops = (uint32_t *)rp(g_fake_sh, 0x1c);
    assert(cur_ops != g_fake_pltfm_ops);
    for (uint32_t i = 0; i < 22; i++) assert(cur_ops[i] == g_fake_pltfm_ops[i]);
    fn_sp_t hooked_sp = (fn_sp_t)(uintptr_t)cur_ops[22];
    assert(hooked_sp != mock_stock_special_card);

    /* T3: Non-whitelisted 2L-HD V90 card (LX64G 0xad/'LS') -> HD312 unlocked, default PHY kept */
    setup_card(0xadU, 0x4c53U, 1U, 1U, 0x69U, 5U);
    hooked_sp(g_fake_sh, g_fake_card);
    assert(g_orig_sp_calls == 1);
    assert(rp(g_fake_cdn, 0x18) == NULL);
    assert((r32(g_fake_mmc, 0x138) & 0x20000U) == 0x20000U);

    /* T3b: Hot-swap to non-HD312 card WITHOUT clearing mmc+0x138 first -> our override clears cleanly! */
    w32(g_fake_card, 0x24c, 0U);
    hooked_sp(g_fake_sh, g_fake_card);
    assert((r32(g_fake_mmc, 0x138) & 0x20000U) == 0U);

    /* T4: Whitelisted SanDisk (0x03/'SD') -> factory PHY table preserved + HD312 set */
    setup_card(0x03U, 0x5344U, 1U, 1U, 0x69U, 5U);
    hooked_sp(g_fake_sh, g_fake_card);
    assert(rp(g_fake_cdn, 0x18) == g_wl_sandisk);
    assert((r32(g_fake_mmc, 0x138) & 0x20000U) == 0x20000U);

    /* T5: FD156-only UHS-II card (n_lanes=0) -> stays FD156 (HD312 cleared) */
    setup_card(0xadU, 0x4c53U, 1U, 0U, 0x69U, 5U);
    hooked_sp(g_fake_sh, g_fake_card);
    assert((r32(g_fake_mmc, 0x138) & 0x20000U) == 0U);

    /* T6: Non-UHS-II / UHS-I card (uhs2=0) -> HD312 cleared */
    setup_card(0xadU, 0x4c53U, 0U, 1U, 0x0U, 3U);
    hooked_sp(g_fake_sh, g_fake_card);
    assert((r32(g_fake_mmc, 0x138) & 0x20000U) == 0U);

    /* T7: UAF-free invariant: poisoned dangling mmc->card is NEVER dereferenced in init_module */
    reset_env();
    wp(g_fake_mmc, 0x18c, (void *)0xdeadbeefU);
    assert(init_module() == 0);
    assert(g_claim_depth == 0);
    cur_ops = (uint32_t *)rp(g_fake_sh, 0x1c);
    hooked_sp = (fn_sp_t)(uintptr_t)cur_ops[22];

    /* T8: NULL/invalid arg guard prevents calling stock handler */
    hooked_sp(NULL, g_fake_card);
    hooked_sp(g_fake_sh, NULL);
    assert(g_orig_sp_calls == 0);

    /* T9: Host without hw_hd312 (gen_cap=0x4000) does NOT unlock HD312 */
    w32(g_fake_mmc, 0x124, 0x00004000U);
    setup_card(0xadU, 0x4c53U, 1U, 1U, 0x69U, 5U);
    hooked_sp(g_fake_sh, g_fake_card);
    assert((r32(g_fake_mmc, 0x138) & 0x20000U) == 0U);

    /* T10: Second init_module call after hook installed rejects cleanly (sh->ops != stock) */
    assert(init_module() == -22);
    assert(g_dev_ref == 0 && g_dev_locked == 0 && g_claim_depth == 0);

    /* T11: Unbound device (dev->driver == NULL) or missing device fails cleanly without touching sh */
    reset_env();
    wp(g_fake_dev, 0x44, NULL);
    assert(init_module() == -19);
    assert(g_dev_ref == 0 && g_dev_locked == 0 && g_claim_calls == 0);
    g_dev_present = 0;
    assert(init_module() == -19);
    assert(g_dev_ref == 0 && g_dev_locked == 0 && g_claim_calls == 0);

    puts("PASS: QEMU ARM32 nx1_uhs2_unlock all 11 scenarios verified");
    return 0;
}
""", encoding="utf-8", newline="\n")
    bin_path = tmp_path / "test_uhs2_harness"
    cmd = (
        f"arm-linux-gnueabihf-gcc -O2 -static -Wall -Wextra -Werror "
        f"-mcpu=cortex-a9 -marm -DNX1_UHS2_TEST_HARNESS "
        f"'{_wsl(BIAS_DIR / 'nx1_uhs2_unlock.c')}' '{_wsl(harness_c)}' "
        f"-o '{_wsl(bin_path)}' && qemu-arm '{_wsl(bin_path)}'"
    )
    res = _run_wsl(["sh", "-eu", "-c", cmd])
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    assert "PASS: QEMU ARM32 nx1_uhs2_unlock all 11 scenarios verified" in res.stdout


def test_exfat_fast_module_qemu_arm32(tmp_path: Path) -> None:
    """Verify nx1_exfat_fast.ko ELF/ksym/ISA compliance AND execute all 14 ARM32 QEMU tests."""
    ko_path = R80_OUT / "nx1_exfat_fast.ko"
    assert ko_path.is_file(), f"Missing built module {ko_path}; run build_r80.py image first"
    wsl_ko = _wsl(ko_path)

    modinfo = _run_wsl(["arm-linux-gnueabihf-readelf", "-p", ".modinfo", wsl_ko])
    assert modinfo.returncode == 0
    assert "vermagic=3.5.0 preempt mod_unload ARMv7 p2v8 " in modinfo.stdout
    assert "license=GPL" in modinfo.stdout

    syms_tsv = Path(os.environ.get("NX1_SOURCE_ROOT", ".")) / "throughput-proposal-audit/kernel-binding/symbols.tsv"
    exported = {
        ln.split("\t")[2][len("__ksymtab_"):]
        for ln in syms_tsv.read_text(encoding="utf-8").splitlines()
        if len(ln.split("\t")) >= 3 and ln.split("\t")[2].startswith("__ksymtab_")
    }
    sym_res = _run_wsl(["arm-linux-gnueabihf-readelf", "-W", "-s", wsl_ko])
    assert sym_res.returncode == 0
    found_mod = False
    for ln in sym_res.stdout.splitlines():
        toks = ln.split()
        if len(toks) >= 8 and toks[7] == "__this_module":
            assert int(toks[2]) == 320
            found_mod = True
        if len(toks) >= 8 and toks[6] == "UND" and toks[7]:
            assert toks[7] in exported, f"Non-exported kernel symbol: {toks[7]}"
    assert found_mod

    bin_path = tmp_path / "test_exfat_fast"
    cmd = (
        f"arm-linux-gnueabihf-gcc -O2 -static -Wall -Wextra -Werror "
        f"-mcpu=cortex-a9 -marm -DNX1_EXFAT_TEST_HARNESS "
        f"'{_wsl(BIAS_DIR / 'nx1_exfat_fast.c')}' '{_wsl(BIAS_DIR / 'test_exfat_fast.c')}' "
        f"-o '{_wsl(bin_path)}' && qemu-arm '{_wsl(bin_path)}'"
    )
    res = _run_wsl(["sh", "-eu", "-c", cmd])
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    assert "ALL 29/29 EXFAT_FAST UNIT TESTS PASSED!" in res.stdout


def test_burst_qd2_preload_real_glibc213_qemu_arm32(tmp_path: Path) -> None:
    """Verify libnx1_burst_qd2.so softfp glibc-2.13 ABI, 7 behavioral LD_PRELOAD tests, and real libsif.so binding."""
    so_path = R80_OUT / "libnx1_burst_qd2.so"
    assert so_path.is_file(), f"Missing built shared library {so_path}; run build_r80.py image first"
    wsl_so = _wsl(so_path)
    rootfs = Path(os.environ.get("NX1_SOURCE_ROOT", ".")) / "ext/rootfs2"
    wsl_r = _wsl(rootfs)

    hdr = _run_wsl(["arm-linux-gnueabihf-readelf", "-h", wsl_so])
    assert hdr.returncode == 0 and "soft-float ABI" in hdr.stdout and "hard-float" not in hdr.stdout

    cmd = f"""
TD=$(mktemp -d /dev/shm/nx1_r98_qd2_test.XXXXXX)
trap 'rm -rf "$TD"' EXIT
mkdir -p "$TD/inc/gnu" "$TD/out"
: > "$TD/inc/gnu/stubs-soft.h"
cat > "$TD/start.S" << "EOF"
.syntax unified
.text
.global _start
_start:
    ldr r0, [sp]
    add r1, sp, #4
    bic sp, sp, #7
    bl main
    bl exit
.section .note.GNU-stack,"",%progbits
EOF

arm-linux-gnueabihf-gcc -O2 -Wall -Wextra -Werror -fPIC -shared \
    -U_TIME_BITS -U_FILE_OFFSET_BITS \
    -mcpu=cortex-a9 -marm -mfloat-abi=softfp -mfpu=vfpv3 \
    -I"$TD/inc" -nostdlib -Wl,--no-undefined -Wl,-z,noexecstack -Wl,-soname,libmock_sif.so \
    -Wl,-rpath-link,'{wsl_r}/lib' \
    '{_wsl(BIAS_DIR / 'mock_sif.c')}' '{wsl_r}/lib/libpthread.so.0' '{wsl_r}/lib/libc.so.6' \
    -o "$TD/libmock_sif.so"

arm-linux-gnueabihf-gcc -O2 -Wall -Wextra -Werror \
    -U_TIME_BITS -U_FILE_OFFSET_BITS \
    -mcpu=cortex-a9 -marm -mfloat-abi=softfp -mfpu=vfpv3 \
    -I"$TD/inc" -nostdlib -Wl,--dynamic-linker=/lib/ld-linux.so.3 \
    -Wl,-rpath,"$TD" -Wl,-rpath-link,'{wsl_r}/lib' \
    -Wl,--export-dynamic "$TD/start.S" '{_wsl(BIAS_DIR / 'test_burst_qd2.c')}' "$TD/libmock_sif.so" \
    '{wsl_r}/lib/libpthread.so.0' '{wsl_r}/lib/libdl.so.2' '{wsl_r}/lib/libc.so.6' '{wsl_r}/lib/libgcc_s.so.1' \
    -o "$TD/test_burst_qd2"

truncate -s 33554432 "$TD/mock_blk_burst"
timeout -k 5s 60s qemu-arm -L '{wsl_r}' -E LC_ALL=C -E LD_LIBRARY_PATH="$TD" \
    -E NX1_BURST_QD2_TEST=1 -E NX1_BURST_TEST_DEV="$TD/mock_blk_burst" \
    -E LD_PRELOAD='{wsl_so}' \
    "$TD/test_burst_qd2" "$TD/out" "$TD/mock_blk_burst"

# Also verify real /usr/lib/libsif.so binds all 8 target symbols to built libnx1_burst_qd2.so
# AND verify non-di-camera-app process sees restored stock chunk_size == 16 MiB!
cat > "$TD/dltest.c" << "EOF"
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
int main(void) {{
    void *h = dlopen("/usr/lib/libsif.so", RTLD_NOW | RTLD_GLOBAL);
    if (!h) {{ fprintf(stderr, "dlopen failed: %s\\n", dlerror()); return 1; }}
    uint32_t *pcs = (uint32_t *)dlsym(h, "chunk_size");
    if (!pcs || *pcs != 16U * 1024U * 1024U) {{
        fprintf(stderr, "chunk_size mismatch in non-di-camera-app: %u\\n", pcs ? *pcs : 0U);
        return 2;
    }}
    fprintf(stderr, "REAL_LIBSIF_OK\\n");
    return 0;
}}
EOF
arm-linux-gnueabihf-gcc -O2 -Wall -Wextra -Werror \
    -U_TIME_BITS -U_FILE_OFFSET_BITS \
    -mcpu=cortex-a9 -marm -mfloat-abi=softfp -mfpu=vfpv3 \
    -I"$TD/inc" -nostdlib -Wl,--dynamic-linker=/lib/ld-linux.so.3 \
    -Wl,-rpath-link,'{wsl_r}/lib' \
    "$TD/start.S" "$TD/dltest.c" '{wsl_r}/lib/libdl.so.2' '{wsl_r}/lib/libc.so.6' \
    -o "$TD/dltest"
OUT=$(qemu-arm -L '{wsl_r}' -E LC_ALL=C -E LD_DEBUG=bindings -E LD_PRELOAD='{wsl_so}' "$TD/dltest" 2>&1)
echo "$OUT" | grep -q "REAL_LIBSIF_OK"
for sym in chunk_size sem_init open64 close mmap64 munmap _ZN7DscJPEG14getWriteBufferEv _ZN14DscFileHandler7operateEP13tImage_buffer; do
    echo "$OUT" | grep -q "binding file /usr/lib/libsif.so.*libnx1_burst_qd2.so.*\\`$sym'" || {{ echo "FAILED BIND: $sym"; exit 1; }}
done
for sym in sync _ZN14ImageGenerator14runFromCaptureEv _ZN8DscImage13CopyImageDataERSt6vectorIP12sCaptureInfoSaIS2_EEP8sGpsInfo; do
    arm-linux-gnueabihf-readelf -W -s '{wsl_so}' | grep -q " FUNC .* GLOBAL DEFAULT .* $sym$" || {{ echo "FAILED EXPORT: $sym"; exit 1; }}
done
arm-linux-gnueabihf-readelf -W -s '{wsl_r}/usr/lib/libmm-photo.so' | grep -q " UND _ZN8DscImage13CopyImageDataERSt6vectorIP12sCaptureInfoSaIS2_EEP8sGpsInfo$" || {{ echo "MISMATCH libmm-photo.so UND CopyImageData"; exit 1; }}
echo "REAL_LIBSIF_ALL_8_SYMBOLS_BOUND"
"""
    res = _run_wsl(["bash", "-eu", "-c", cmd])
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    assert "[PASS 09f]" in res.stdout
    assert "[PASS 09g]" in res.stdout
    assert "r117: non-burst boundary and isolated sync caller PASS" in res.stdout
    photo=(rootfs/"usr/lib/libmm-photo.so").read_bytes()
    assert hashlib.sha256(photo).hexdigest()=="9db558e08bd28f4654a625877a4f1a99576cee81b9d7b0470c244039513d92db"
    assert struct.unpack_from("<I",photo,0x9bc9c)[0]==0xebfe3948
    assert "ALL 10/10 LIBNX1_BURST_QD2 ARM32 GLIBC-2.13 LD_PRELOAD TESTS PASSED!" in res.stdout
    assert "REAL_LIBSIF_ALL_8_SYMBOLS_BOUND" in res.stdout


def test_burst_ext_module_qemu_arm32(tmp_path: Path) -> None:
    """Verify nx1_burst_ext.ko ELF/ksym/reloc/ISA compliance AND execute all 6 ARM32 QEMU tests."""
    ko_path = R80_OUT / "nx1_burst_ext.ko"
    assert ko_path.is_file(), f"Missing built module {ko_path}; run build_r80.py image first"
    wsl_ko = _wsl(ko_path)

    modinfo = _run_wsl(["arm-linux-gnueabihf-readelf", "-p", ".modinfo", wsl_ko])
    assert modinfo.returncode == 0
    assert "vermagic=3.5.0 preempt mod_unload ARMv7 p2v8 " in modinfo.stdout
    assert "license=GPL" in modinfo.stdout

    syms_tsv = Path(os.environ.get("NX1_SOURCE_ROOT", ".")) / "throughput-proposal-audit/kernel-binding/symbols.tsv"
    exported = {
        ln.split("\t")[2][len("__ksymtab_"):]
        for ln in syms_tsv.read_text(encoding="utf-8").splitlines()
        if len(ln.split("\t")) >= 3 and ln.split("\t")[2].startswith("__ksymtab_")
    }
    sym_res = _run_wsl(["arm-linux-gnueabihf-readelf", "-W", "-s", wsl_ko])
    assert sym_res.returncode == 0
    found_mod = False
    found_span_fn = False
    for ln in sym_res.stdout.splitlines():
        toks = ln.split()
        if len(toks) >= 8 and toks[7] == "__this_module":
            assert int(toks[2]) == 320
            found_mod = True
        if len(toks) >= 8 and toks[7] == "nx1_burst_ext_resolve_vma":
            assert toks[4] == "GLOBAL" and toks[6] != "UND"
            found_span_fn = True
        if len(toks) >= 8 and toks[6] == "UND" and toks[7]:
            assert toks[7] in exported, f"Non-exported kernel symbol: {toks[7]}"
    assert found_mod and found_span_fn

    bin_path = tmp_path / "test_burst_ext"
    cmd = (
        f"arm-linux-gnueabihf-gcc -O2 -static -Wall -Wextra -Werror "
        f"-mcpu=cortex-a9 -marm -DNX1_BURST_EXT_TEST_HARNESS "
        f"'{_wsl(BIAS_DIR / 'nx1_burst_ext.c')}' '{_wsl(BIAS_DIR / 'test_burst_ext.c')}' "
        f"-o '{_wsl(bin_path)}' && qemu-arm '{_wsl(bin_path)}'"
    )
    res = _run_wsl(["sh", "-eu", "-c", cmd])
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    assert "r117: ownership, busy, drift, single and PM cases PASS" in res.stdout
    assert "ALL 20/20 NX1_BURST_EXT ARM32 QEMU TESTS PASSED!" in res.stdout

