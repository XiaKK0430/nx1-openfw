"""Build, stage, and QEMU-validate NX1 v1.42 R28 (+50% all-format video bitrates + Log HEVC tuning) from sealed R27."""
from __future__ import annotations

import argparse
import hashlib
import json
import mmap
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
UNIFIED_DIR = "nx1-unified-r6-142-20261119"

# Sealed R27 baseline identities
R27_PKG_NAME = "nx1-unified-r27-d8a6575c.bin"
R27_PKG_SHA = "d6e8905250b56a257257167c4bf2a65530ee65f6499cf96811483eafa9ea549c"
R27_RTOS_SHA = "d8a6575c5108ff1595b36d0ce8883ff4b0803b4cbfd5c8424b452f7f595b9a62"
R27_ROOTFS_SHA = "03f7fa37d6a38798193ccab3f07beba324aec7ffc496e79f88fd9f6243039ffd"
R27_APP_SHA = "71da193b98efc5219b5c5a5dc09f31ddac12beb46841c70756e821e92b86e29c"
R27_LIB_SHA = "fc81ce81d8f3dc3a729ec55a8a863d06406ff623ae2729dc417e01b204cce19f"

# Sealed pre-edit input library SHA-256 digests (as shipped inside R27 rootfs)
R27_MMFCORE_SHA = "3bd7415b2392803e927f8c9992e4b1f4d5007a8d9ff3c7757b32558a4260735e"
STOCK_MMFMODULES_SHA = "35f70b084df187526dff7d13e95d0411a9a11a4113ab6ce7da2d85e48a9cf8e3"
STOCK_MMUTIL_SHA = "dfae970a7305647a7471091b30338cdab8ed34e78e4c37b324af4ba55662803c"

# All 27 Thumb-2 bitrate (lo_off, hi_off, reg, stock_bps) pairs in libmmutil_movie.so.0
# Every stock bitrate is an exact multiple of 1,000,000 bps -> * 3 // 2 is exact multiple of 500,000 bps.
BITRATE_SITES = (
    (0x82E, 0x836, 2, 32_000_000, "4f f4 90 42", "c0 f2 e8 12"),
    (0x832, 0x83A, 3, 50_000_000, "4f f2 80 03", "c0 f2 fa 23"),
    (0x86C, 0x870, 3, 30_000_000, "4c f2 80 33", "c0 f2 c9 13"),
    (0x876, 0x87A, 3, 15_000_000, "4e f2 c0 13", "c0 f2 e4 03"),
    (0x896, 0x89E, 2,  8_000_000, "4f f4 90 52", "c0 f2 7a 02"),
    (0x89A, 0x8A2, 3, 15_000_000, "4e f2 c0 13", "c0 f2 e4 03"),
    (0x8C4, 0x8CC, 2, 15_000_000, "4e f2 c0 12", "c0 f2 e4 02"),
    (0x8C8, 0x8D0, 3, 30_000_000, "4c f2 80 33", "c0 f2 c9 13"),
    (0x8EC, 0x8F0, 3, 24_000_000, "4f f4 58 53", "c0 f2 6e 13"),
    (0x92A, 0x932, 2, 19_000_000, "4e f6 c0 22", "c0 f2 21 12"),
    (0x92E, 0x936, 3, 37_000_000, "49 f2 40 33", "c0 f2 34 23"),
    (0x950, 0x962, 2,  9_000_000, "45 f2 40 42", "c0 f2 89 02"),
    (0x954, 0x966, 3, 19_000_000, "4e f6 c0 23", "c0 f2 21 13"),
    (0x958, 0x96A, 2,  6_000_000, "48 f6 80 52", "c0 f2 5b 02"),
    (0x95C, 0x96E, 3, 13_000_000, "45 f6 40 53", "c0 f2 c6 03"),
    (0x988, 0x99A, 2,  3_000_000, "4c f2 c0 62", "c0 f2 2d 02"),
    (0x98C, 0x99E, 3,  7_000_000, "4c f6 c0 73", "c0 f2 6a 03"),
    (0x990, 0x9A2, 2,  2_000_000, "48 f2 80 42", "c0 f2 1e 02"),
    (0x994, 0x9A6, 3,  4_000_000, "4f f4 10 63", "c0 f2 3d 03"),
    (0x9D8, 0x9DC, 3, 80_000_000, "4f f4 34 43", "c0 f2 c4 43"),
    (0xA04, 0xA0C, 2,  7_000_000, "4c f6 c0 72", "c0 f2 6a 02"),
    (0xA08, 0xA10, 3, 13_000_000, "45 f6 40 53", "c0 f2 c6 03"),
    (0xA20, 0xA24, 3, 60_000_000, "4f f4 07 43", "c0 f2 93 33"),
    (0xA2C, 0xA34, 2, 13_000_000, "45 f6 40 52", "c0 f2 c6 02"),
    (0xA30, 0xA38, 3, 25_000_000, "47 f6 40 03", "c0 f2 7d 13"),
    (0xA44, 0xA48, 0, 80_000_000, "4f f4 34 40", "c0 f2 c4 40"),
    (0xA58, 0xA5C, 0, 40_000_000, "4f f4 b4 40", "c0 f2 62 20"),
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def refresh_gnu_build_id(elf_bytes: bytearray, desc_offset: int = 0x104) -> str:
    hdr_off = desc_offset - 16
    if elf_bytes[hdr_off:desc_offset] != b"\x04\x00\x00\x00\x14\x00\x00\x00\x03\x00\x00\x00GNU\x00":
        raise ValueError(f"Missing GNU build-id header at {hdr_off:#x}")
    elf_bytes[desc_offset:desc_offset + 20] = bytes(20)
    digest = hashlib.sha1(elf_bytes).digest()
    elf_bytes[desc_offset:desc_offset + 20] = digest
    return digest.hex()


def thumb2_movw(rd: int, imm16: int) -> bytes:
    """Encode Thumb-2 MOVW Rd, #imm16 (T3 encoding) as 4 little-endian halfword bytes."""
    if not (0 <= rd <= 12 and 0 <= imm16 <= 0xFFFF):
        raise ValueError(f"Invalid movw(r{rd}, {imm16:#x})")
    imm4 = (imm16 >> 12) & 0xF
    i = (imm16 >> 11) & 0x1
    imm3 = (imm16 >> 8) & 0x7
    imm8 = imm16 & 0xFF
    hw1 = 0xF240 | (i << 10) | imm4
    hw2 = (imm3 << 12) | (rd << 8) | imm8
    return struct.pack("<HH", hw1, hw2)


def thumb2_movt(rd: int, imm16: int) -> bytes:
    """Encode Thumb-2 MOVT Rd, #imm16 (T1 encoding) as 4 little-endian halfword bytes."""
    if not (0 <= rd <= 12 and 0 <= imm16 <= 0xFFFF):
        raise ValueError(f"Invalid movt(r{rd}, {imm16:#x})")
    imm4 = (imm16 >> 12) & 0xF
    i = (imm16 >> 11) & 0x1
    imm3 = (imm16 >> 8) & 0x7
    imm8 = imm16 & 0xFF
    hw1 = 0xF2C0 | (i << 10) | imm4
    hw2 = (imm3 << 12) | (rd << 8) | imm8
    return struct.pack("<HH", hw1, hw2)


def arm_branch(src_va: int, dst_va: int, link: bool = False) -> bytes:
    delta = dst_va - (src_va + 8)
    if delta % 4 or not -(1 << 25) <= delta < (1 << 25):
        raise ValueError(f"Out-of-range ARM branch {src_va:#x} -> {dst_va:#x}")
    opcode = 0xEB000000 if link else 0xEA000000
    return struct.pack("<I", opcode | ((delta >> 2) & 0xFFFFFF))


def assemble_arm_section(src_path: Path, base_va: int, entry_sym: str) -> bytes:
    with tempfile.TemporaryDirectory(dir=ROOT) as td:
        work = Path(td)
        prefix = ["wsl", "-d", "Ubuntu-24.04", "--exec"] if os.name == "nt" else []

        def host(p: Path) -> str:
            if not prefix:
                return str(p)
            return subprocess.check_output(prefix + ["wslpath", "-u", str(p)], text=True).strip()

        obj = work / "patch.o"
        elf = work / "patch.elf"
        raw = work / "patch.bin"
        subprocess.run(prefix + ["arm-linux-gnueabihf-as", "-march=armv7-a", "-o", host(obj), host(src_path)], check=True)
        subprocess.run(prefix + ["arm-linux-gnueabihf-ld", "-e", entry_sym, "-Ttext", f"{base_va:#x}",
                                 host(obj), "-o", host(elf)], check=True)
        subprocess.run(prefix + ["arm-linux-gnueabihf-objcopy", "-O", "binary", "-j", ".text",
                                 host(elf), host(raw)], check=True)
        return raw.read_bytes()


def build_mmutil(orig: bytes) -> tuple[bytes, dict]:
    if sha256_bytes(orig) != STOCK_MMUTIL_SHA:
        raise ValueError(f"Unexpected libmmutil_movie.so.0 SHA-256: {sha256_bytes(orig)}")
    out = bytearray(orig)
    patched_sites = []
    for lo_off, hi_off, rd, stock_bps, exp_lo, exp_hi in BITRATE_SITES:
        exp_lo_b = bytes.fromhex(exp_lo)
        exp_hi_b = bytes.fromhex(exp_hi)
        if out[lo_off:lo_off + 4] != exp_lo_b:
            raise ValueError(f"Preimage mismatch at {lo_off:#x}: {out[lo_off:lo_off+4].hex()} != {exp_lo_b.hex()}")
        if out[hi_off:hi_off + 4] != exp_hi_b:
            raise ValueError(f"Preimage mismatch at {hi_off:#x}: {out[hi_off:hi_off+4].hex()} != {exp_hi_b.hex()}")
        new_bps = (stock_bps * 3) // 2
        if new_bps % 100_000 != 0:
            raise ValueError(f"New bitrate {new_bps} is not a multiple of 100,000 bps")
        new_lo = thumb2_movw(rd, new_bps & 0xFFFF)
        new_hi = thumb2_movt(rd, (new_bps >> 16) & 0xFFFF)
        out[lo_off:lo_off + 4] = new_lo
        out[hi_off:hi_off + 4] = new_hi
        patched_sites.append({
            "lo_off": hex(lo_off), "hi_off": hex(hi_off), "reg": f"r{rd}",
            "stock_bps": stock_bps, "new_bps": new_bps,
        })
    build_id = refresh_gnu_build_id(out, 0x104)
    return bytes(out), {
        "source_sha256": STOCK_MMUTIL_SHA,
        "patched_sha256": sha256_bytes(out),
        "bytes": len(out),
        "gnu_build_id": build_id,
        "sites": len(patched_sites),
    }


def build_mmfcore(orig: bytes) -> tuple[bytes, dict]:
    if sha256_bytes(orig) != R27_MMFCORE_SHA:
        raise ValueError(f"Unexpected R27 libmmfcore.so SHA-256: {sha256_bytes(orig)}")
    cave_va = 0x4FCFC
    code = assemble_arm_section(ROOT / "mmfcore_hevc_log.S", cave_va, "pass_color_range_to_hal")
    cave_end = cave_va + len(code)
    if len(code) != 16 or cave_end > 0x50000:
        raise ValueError(f"Unexpected libmmfcore cave size: {len(code)}")
    if orig[cave_va:cave_end] != bytes(len(code)):
        raise ValueError("libmmfcore 0x4fcfc..0x4fd0c is not all-zero")

    out = bytearray(orig)
    # Extend PH[1] PT_LOAD (offset 0x54: p_filesz @ +0x10, p_memsz @ +0x14) from 0x4fcfc -> 0x4fd0c
    ph1_off = 0x34 + 0x20
    p_type, p_offset, p_vaddr, _, p_filesz, p_memsz, p_flags, _ = struct.unpack_from("<8I", out, ph1_off)
    if (p_type, p_offset, p_vaddr, p_filesz, p_memsz, p_flags) != (1, 0, 0, 0x4FCFC, 0x4FCFC, 5):
        raise ValueError(f"Unexpected R27 libmmfcore PT_LOAD[1]: {(p_type, p_offset, p_vaddr, hex(p_filesz), hex(p_memsz), p_flags)}")
    struct.pack_into("<II", out, ph1_off + 0x10, cave_end, cave_end)

    out[cave_va:cave_end] = code
    site_va = 0x37E98
    if out[site_va:site_va + 4] != bytes.fromhex("0831c4e5"):
        raise ValueError(f"Preimage mismatch at libmmfcore {site_va:#x}: {out[site_va:site_va+4].hex()}")
    out[site_va:site_va + 4] = arm_branch(site_va, cave_va, link=False)

    build_id = refresh_gnu_build_id(out, 0x104)
    return bytes(out), {
        "source_sha256": R27_MMFCORE_SHA,
        "patched_sha256": sha256_bytes(out),
        "bytes": len(out),
        "gnu_build_id": build_id,
        "cave_rva_range": [hex(cave_va), hex(cave_end)],
        "detour_va": hex(site_va),
    }


def build_mmfmodules(orig: bytes) -> tuple[bytes, dict]:
    if sha256_bytes(orig) != STOCK_MMFMODULES_SHA:
        raise ValueError(f"Unexpected libmmfmodules.so SHA-256: {sha256_bytes(orig)}")
    fn_va = 0x2D8B4
    fn_end = 0x2DA10
    fn_len = fn_end - fn_va
    code = assemble_arm_section(ROOT / "mmfmodules_hevc_log.S", fn_va, "set_hevc_enc_mode_r28")
    if len(code) % 4 or len(code) > fn_len:
        raise ValueError(f"SetHevcEncMode replacement too large: {len(code)} > {fn_len}")

    out = bytearray(orig)
    if out[fn_va:fn_va + 8] != bytes.fromhex("6c2090e50230a0e3"):
        raise ValueError("Unexpected SetHevcEncMode prologue preimage")
    if out[fn_end - 12:fn_end] != bytes.fromhex("a834010010340100ac350100"):
        raise ValueError("Unexpected SetHevcEncMode tail literal preimage")

    padded = code + b"\x00\x00\xa0\xe1" * ((fn_len - len(code)) // 4)
    assert len(padded) == fn_len
    out[fn_va:fn_end] = padded
    build_id = refresh_gnu_build_id(out, 0x104)
    return bytes(out), {
        "source_sha256": STOCK_MMFMODULES_SHA,
        "patched_sha256": sha256_bytes(out),
        "bytes": len(out),
        "gnu_build_id": build_id,
        "fn_va_range": [hex(fn_va), hex(fn_end)],
        "code_bytes": len(code),
    }


def stage_rootfs_in_wsl(source_root: Path, dest: Path) -> None:
    """Runs inside WSL Ubuntu-24.04 using /dev/shm to update only the 3 libraries in R27's ext4 rootfs."""
    rel = source_root / UNIFIED_DIR
    sys.path[:0] = [str(rel), str(source_root / "fw-142-slog-package")]
    from nx142 import rootfs, slp

    r27_pkg = rel / "build" / "r27" / R27_PKG_NAME
    orig = slp.inspect(r27_pkg)
    entry7 = orig["entries"][6]
    if (orig["sha256"], orig["entries"][5]["sha256"], entry7["sha256"]) != (R27_PKG_SHA, R27_RTOS_SHA, R27_ROOTFS_SHA):
        raise ValueError("R27 baseline package/partition SHA mismatch")

    shm = Path(tempfile.mkdtemp(prefix="nx1-r28-stage-", dir="/dev/shm"))
    try:
        src_lzop = shm / "entry7_r27.lzop"
        raw = shm / "rootfs.img"
        with r27_pkg.open("rb") as f, src_lzop.open("xb") as out:
            f.seek(entry7["offset"])
            rem = entry7["size"]
            while rem:
                chunk = f.read(min(rem, 1 << 20))
                if not chunk:
                    raise ValueError("Truncated R27 entry 7")
                out.write(chunk)
                rem -= len(chunk)
        if sha256_bytes(src_lzop.read_bytes()) != R27_ROOTFS_SHA:
            raise ValueError("Extracted R27 entry 7 SHA mismatch")

        rootfs.decode(src_lzop, raw)
        baseline = rootfs.fsck(raw, shm / "baseline-e2fsck.log")
        if baseline["exit_code"] != 0:
            raise ValueError("Baseline e2fsck failed: " + baseline["output"])

        with raw.open("rb") as f:
            f.seek(1024)
            superblock = f.read(1024)

        replacements = {
            "/usr/lib/libmmutil_movie.so.0": (STOCK_MMUTIL_SHA, (dest / "libmmutil_movie.so.0").read_bytes()),
            "/usr/lib/libmmfcore.so": (R27_MMFCORE_SHA, (dest / "libmmfcore.so").read_bytes()),
            "/usr/lib/libmmfmodules.so": (STOCK_MMFMODULES_SHA, (dest / "libmmfmodules.so").read_bytes()),
        }

        fs = rootfs.Ext4(raw, writable=True)
        originals: dict[str, tuple[int, bytes]] = {}
        targets_report: dict[str, dict] = {}
        try:
            fw_path = "/usr/lib/libfirmware-upgrade.so"
            _, fw_meta = fs.inode(fw_path)
            fw_link = rootfs.inode_fields(fw_meta)["fast_link"]
            if fw_link:
                fw_path = "/usr/lib/" + fw_link
            (dest / "libfirmware-upgrade.so").write_bytes(fs.read(fw_path))

            for req_path, (exp_old_sha, new_bytes) in replacements.items():
                real_path = req_path
                ino, meta = fs.inode(real_path)
                info = rootfs.inode_fields(meta)
                if info["fast_link"]:
                    real_path = str(Path(req_path).parent / info["fast_link"])
                    ino, meta = fs.inode(real_path)
                old_bytes = fs.read(real_path)
                old_sha = sha256_bytes(old_bytes)
                if old_sha != exp_old_sha:
                    raise ValueError(f"Pre-edit SHA mismatch for {real_path}: {old_sha} != {exp_old_sha}")
                originals[real_path] = (ino, meta)
                fs.write(real_path, new_bytes)
                targets_report[real_path] = {
                    "requested_path": req_path,
                    "inode": ino,
                    "old_sha256": old_sha,
                    "new_sha256": sha256_bytes(new_bytes),
                    "new_bytes": len(new_bytes),
                }
        finally:
            fs.close()

        pre = rootfs.fsck(raw, shm / "pre-finalize.log")
        if pre["exit_code"] != 0 or "warning" in pre["output"].lower() or "error" in pre["output"].lower():
            raise ValueError("Pre-finalize e2fsck failed: " + pre["output"])
        fin = rootfs.fsck(raw, shm / "finalize.log", repair=True)
        if fin["exit_code"] not in (0, 1):
            raise ValueError("Finalize e2fsck failed: " + fin["output"])
        chk = rootfs.fsck(raw, shm / "candidate.log")
        if chk["exit_code"] != 0 or "warning" in chk["output"].lower() or "error" in chk["output"].lower():
            raise ValueError("Candidate e2fsck failed: " + chk["output"])

        fs = rootfs.Ext4(raw, writable=False)
        try:
            for real_path, (old_ino, old_meta) in originals.items():
                ino, meta = fs.inode(real_path)
                if ino != old_ino or rootfs.inode_metadata(meta) != rootfs.inode_metadata(old_meta):
                    raise ValueError(f"Inode or SMACK64/mode changed on {real_path}")
                rb_sha = sha256_bytes(fs.read(real_path))
                if rb_sha != targets_report[real_path]["new_sha256"]:
                    raise ValueError(f"Readback SHA mismatch on {real_path}")
                targets_report[real_path]["smack64"] = rootfs.inode_fields(meta)["smack64"]
                targets_report[real_path]["mode"] = oct(rootfs.inode_fields(meta)["mode"])

            assert sha256_bytes(fs.read("/usr/apps/com.samsung.di-camera-app/bin/di-camera-app")) == R27_APP_SHA
            _, umeta = fs.inode("/usr/lib/libuser-spec.so")
            ulink = rootfs.inode_fields(umeta)["fast_link"]
            upath = "/usr/lib/" + ulink if ulink else "/usr/lib/libuser-spec.so"
            assert sha256_bytes(fs.read(upath)) == R27_LIB_SHA
            assert sha256_bytes(fs.read("/usr/share/hevc/enc_m4.bin")) == "cf165580a181a61951e0f200bcafcc56b54118a89d1c39a05aa69b758b0fd09b"
            assert fs.read("/etc/version.info").splitlines()[0] == b"1.42"
            for spath, ssha in rootfs.STOCK_SYSTEMD_UNITS.items():
                assert sha256_bytes(fs.read(spath)) == ssha
            assert sha256_bytes(fs.read(rootfs.AF_WATCH_SERVICE_PATH)) == rootfs.AF_WATCH_UNIT_SHA
        finally:
            fs.close()

        with raw.open("rb") as f:
            f.seek(1024)
            new_sb = f.read(1024)
        for a, b in [(4, 8), (20, 44), (76, 78), (88, 90), (92, 120), (120, 136)]:
            if superblock[a:b] != new_sb[a:b]:
                raise ValueError("ext4 superblock geometry/UUID/features changed")
        if not (struct.unpack_from("<H", new_sb, 58)[0] & 1):
            raise ValueError("ext4 clean flag not set")

        packed = shm / "07_p07.unified-r28.bin"
        changed_blocks = 0
        with src_lzop.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data, \
             raw.open("rb") as image, packed.open("xb") as out:
            out.write(rootfs.HEADER)
            for row in rootfs.records(data):
                old = rootfs.raw_record(data, row)
                new = image.read(row["length"])
                if len(new) != len(old):
                    raise ValueError("Short raw ext4 image")
                if new == old:
                    out.write(data[row["offset"]:row["end"]])
                else:
                    changed_blocks += 1
                    adler = zlib.adler32(new) & 0xFFFFFFFF
                    out.write(struct.pack(">III", len(new), len(new), adler))
                    out.write(new)
            out.write(struct.pack(">I", 0))

        rt_raw = shm / "roundtrip.img"
        rootfs.decode(packed, rt_raw)
        if sha256_bytes(rt_raw.read_bytes()) != sha256_bytes(raw.read_bytes()):
            raise ValueError("LZOP round-trip decode mismatch")

        entry7_out = dest / "07_p07.unified-r28.bin"
        shutil.copyfile(packed, entry7_out)
        stage_info = {
            "entry7": entry7_out.name,
            "entry7_bytes": entry7_out.stat().st_size,
            "entry7_sha256": sha256_bytes(entry7_out.read_bytes()),
            "changed_lzop_blocks": changed_blocks,
            "targets": targets_report,
        }
        (dest / "rootfs-r28-stage.json").write_text(json.dumps(stage_info, indent=2), encoding="utf-8")
    finally:
        shutil.rmtree(shm, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_root", type=Path)
    parser.add_argument("step", choices=("image", "stage-rootfs", "package"))
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("Do not run with -O; assertions are required")

    root = args.source_root.resolve()
    rel = root / UNIFIED_DIR
    r27_dir = rel / "build" / "r27"
    dest = rel / "build" / "r28"
    dest.mkdir(exist_ok=True)

    if args.step == "stage-rootfs":
        stage_rootfs_in_wsl(root, dest)
        return

    util_in = root / "video-controls-142-20261118" / "evidence" / "shipped-54579032" / "libmmutil_movie.so.0"
    mods_in = root / "nx1-slog-signaling-and-curve-142-20261119" / "evidence" / "libmmfmodules.so"
    core_in = r27_dir / "libmmfcore.so"

    new_util, util_meta = build_mmutil(util_in.read_bytes())
    new_core, core_meta = build_mmfcore(core_in.read_bytes())
    new_mods, mods_meta = build_mmfmodules(mods_in.read_bytes())

    if args.step == "image":
        (dest / "libmmutil_movie.so.0").write_bytes(new_util)
        (dest / "libmmfcore.so").write_bytes(new_core)
        (dest / "libmmfmodules.so").write_bytes(new_mods)
        for name, exp_sha in (
            ("unified-rtos.bin", R27_RTOS_SHA),
            ("di-camera-app", R27_APP_SHA),
            ("libuser-spec.so", R27_LIB_SHA),
        ):
            data = (r27_dir / name).read_bytes()
            if sha256_bytes(data) != exp_sha:
                raise ValueError(f"R27 {name} SHA mismatch: {sha256_bytes(data)} != {exp_sha}")
            (dest / name).write_bytes(data)
        manifest = {
            "release": "r28",
            "base_release": "r27",
            "base_package_sha256": R27_PKG_SHA,
            "rtos_sha256": R27_RTOS_SHA,
            "di_camera_app_sha256": R27_APP_SHA,
            "libuser_spec_sha256": R27_LIB_SHA,
            "libmmutil_movie": util_meta,
            "libmmfcore": core_meta,
            "libmmfmodules": mods_meta,
        }
        (dest / "r28-build-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        print(json.dumps(manifest, indent=2))
        return

    if ((dest / "libmmutil_movie.so.0").read_bytes() != new_util
            or (dest / "libmmfcore.so").read_bytes() != new_core
            or (dest / "libmmfmodules.so").read_bytes() != new_mods):
        raise ValueError("Run image step before package")

    sys.path[:0] = [str(rel), str(root / "fw-142-slog-package")]
    import stage_rootfs_and_package as packaging
    from nx142 import slp

    wsl = ["wsl", "-d", "Ubuntu-24.04", "--exec"]

    def mounted(p: Path) -> str:
        return subprocess.check_output(wsl + ["wslpath", "-u", str(p)], text=True).strip()

    try:
        subprocess.run(wsl + ["python3", mounted(Path(__file__).resolve()), mounted(root), "stage-rootfs"], check=True)
        entry7_path = dest / "07_p07.unified-r28.bin"
        base_pkg = r27_dir / R27_PKG_NAME
        orig = slp.inspect(base_pkg)
        if orig["sha256"] != R27_PKG_SHA:
            raise ValueError("Unexpected R27 package SHA")
        stage_meta = json.loads((dest / "rootfs-r28-stage.json").read_bytes())
        out_pkg = dest / f"nx1-unified-r28-{stage_meta['entry7_sha256'][:8]}.bin"
        result = packaging.repack_slp_from_accepted(base_pkg, {7: entry7_path}, out_pkg, expected_base_sha=R27_PKG_SHA)

        for a, b in zip(orig["entries"], result["entries"]):
            if a["number"] == 7:
                continue
            keys = ("number", "name", "size", "sha256", "crc")
            if tuple(a.get(k) for k in keys) != tuple(b.get(k) for k in keys):
                raise ValueError(f"Unrelated SLP entry {a['number']} content changed!")
            if a["number"] < 7 and a["offset"] != b["offset"]:
                raise ValueError(f"Pre-rootfs SLP entry {a['number']} offset shifted!")
        if result["entries"][5]["sha256"] != R27_RTOS_SHA:
            raise ValueError("RTOS entry 6 SHA mismatch")

        admission = packaging.run_qemu_updater_validator(out_pkg, build_dir=dest, release="r28")
    finally:
        (dest / "libfirmware-upgrade.so").unlink(missing_ok=True)
        (dest / "07_p07.unified-r28.bin").unlink(missing_ok=True)

    proof = {
        "package": out_pkg.name,
        "sha256": result["sha256"],
        "bytes": result["bytes"],
        "source_sha256": R27_PKG_SHA,
        "rtos_sha256": result["entries"][5]["sha256"],
        "rootfs_sha256": result["entries"][6]["sha256"],
        "rootfs_stage": stage_meta,
        "qemu": admission,
        "camera_qualified": False,
    }
    (dest / "package-r28-proof.json").write_text(json.dumps(proof, indent=2), encoding="utf-8")
    print(json.dumps(proof, indent=2))


if __name__ == "__main__":
    main()
