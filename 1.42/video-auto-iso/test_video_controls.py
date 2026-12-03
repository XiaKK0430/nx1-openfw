"""ARM/Unicorn verification suite for NX1 1.42 Review Item 3 (Movie Auto ISO 800-25600 & Unlimited Recording)."""

from __future__ import annotations

import hashlib
import importlib.util
import struct
import sys
from pathlib import Path

import pytest
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UC_MODE_ARM, Uc
from unicorn.arm_const import (
    UC_ARM_REG_CPSR,
    UC_ARM_REG_FP,
    UC_ARM_REG_IP,
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_R5,
    UC_ARM_REG_R6,
    UC_ARM_REG_R7,
    UC_ARM_REG_R8,
    UC_ARM_REG_R9,
    UC_ARM_REG_R10,
    UC_ARM_REG_SP,
)

ROOT = Path(__file__).resolve().parent
SHIPPED = ROOT / "evidence" / "shipped-54579032"
BUILD = ROOT / "build"
RTOS_INPUT = ROOT.parent / "nx1-caf-hw-r5-142-20261118" / "build" / "caf-hardware-rtos.bin"
FACTORY_RTOS = ROOT.parent / "native-af-diagnostic-142-20261114" / "inputs" / "stock-rtos-4f0ac875.bin"
FACTORY_RTOS_SHA = "4f0ac875ea8566925b2049a3f6d582e4164e5b719e95ec725ba77d0c702d5766"

PINNED_SHA256 = {
    "rtos": "68ae79e0cee47e280a94bdfa17f8badf4c175c16bf580d46441d07528cfae60c",
    "di-camera-app": "1a432f3a420b9b8b91f01d731b4a7b567275c5bdb3a11e2d4ea6c43e18fc988d",
    "libuser-spec.so": "b563369e13998bc29023cc4c2cd76721ae98fe9f66c090ddce1988a29bd88fef",
    "libmmfcore.so": "1004acf4a36599efc2a8d7f886a951907811e17213d6274a32f4cadca8ef59de",
    "libmmutil_movie.so.0": "dfae970a7305647a7471091b30338cdab8ed34e78e4c37b324af4ba55662803c",
}

MOVIE_AUTO_ISO_CHOICES = (
    (0, 800, 128),
    (1, 1000, 133),
    (2, 1250, 139),
    (3, 1600, 144),
    (4, 2000, 149),
    (5, 2500, 155),
    (6, 3200, 160),
    (7, 4000, 165),
    (8, 5000, 171),
    (9, 6400, 176),
    (10, 8000, 181),
    (11, 10000, 187),
    (12, 12800, 192),
    (13, 16000, 196),
    (14, 20000, 201),
    (15, 25600, 206),
)

SCRATCH = 0x71000000
RETURN = SCRATCH + 0x100
HEAP_BASE = 0x75000000
HEAP_SIZE = 0x08000000  # 128 MiB for cumulative bump allocations across Close() + multi-track growth

sys.path.insert(0, str(ROOT.parent / "nx1-slog-video-nr-r1-142-20261118" / "tests"))
from native_harness import IQ, IQ_GUARD, STOP, u32, word  # noqa: E402
from test_full_comp import FullCompNative  # noqa: E402


def _read_pinned(path: Path, expected_sha: str) -> bytes:
    data = path.read_bytes()
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected_sha:
        raise ValueError(f"Pinned binary mismatch for {path}: {actual} != {expected_sha}")
    return data


@pytest.fixture(scope="session")
def stock_binaries() -> dict[str, bytes]:
    return {
        "rtos": _read_pinned(RTOS_INPUT, PINNED_SHA256["rtos"]),
        "di-camera-app": _read_pinned(SHIPPED / "di-camera-app", PINNED_SHA256["di-camera-app"]),
        "libuser-spec.so": _read_pinned(SHIPPED / "libuser-spec.so", PINNED_SHA256["libuser-spec.so"]),
        "libmmfcore.so": _read_pinned(SHIPPED / "libmmfcore.so", PINNED_SHA256["libmmfcore.so"]),
        "libmmutil_movie.so.0": _read_pinned(SHIPPED / "libmmutil_movie.so.0", PINNED_SHA256["libmmutil_movie.so.0"]),
    }


@pytest.fixture(scope="session")
def patched_binaries(stock_binaries: dict[str, bytes]) -> dict[str, bytes]:
    candidates = {
        "rtos": BUILD / "caf-hardware-video-controls-rtos.bin",
        "di-camera-app": BUILD / "di-camera-app",
        "libuser-spec.so": BUILD / "libuser-spec.so",
        "libmmfcore.so": BUILD / "libmmfcore.so",
    }
    out = dict(stock_binaries)
    for key, path in candidates.items():
        if path.is_file():
            out[key] = path.read_bytes()
    return out


def _enable_vfp(mu: Uc) -> None:
    # Enable CP10/CP11 in CPACR AND set FPEXC.EN (bit 30) so ARM/Thumb VFPv3 instructions execute natively.
    stub = SCRATCH + 0x40
    code = struct.pack(
        "<7I",
        0xEE110F50,  # mrc 15, 0, r0, cr1, cr0, {2}
        0xE380060F,  # orr r0, r0, #0x00f00000
        0xEE010F50,  # mcr 15, 0, r0, cr1, cr0, {2}
        0xF57FF06F,  # isb sy
        0xE3A00101,  # mov r0, #0x40000000
        0xEEE80A10,  # vmsr fpexc, r0
        0xE12FFF1E,  # bx lr
    )
    mu.mem_write(stub, code)
    mu.reg_write(UC_ARM_REG_LR, RETURN)
    mu.emu_start(stub, RETURN)


def _apply_elf_relocations(mu: Uc, data: bytes, base: int) -> None:
    """Resolve ELF32 SHT_REL (.rel.dyn / .rel.plt) against internal .dynsym symbols like ld-linux.so.3."""
    shoff, = struct.unpack_from("<I", data, 32)
    shentsize, shnum, _ = struct.unpack_from("<3H", data, 46)
    if not shoff or shentsize < 40 or shoff + shentsize * shnum > len(data):
        return
    sections = [struct.unpack_from("<10I", data, shoff + i * shentsize) for i in range(shnum)]
    unresolved_stub = SCRATCH + 0x80
    mu.mem_write(unresolved_stub, struct.pack("<2I", 0xE3A00000, 0xE12FFF1E))  # mov r0, #0; bx lr
    for _, sh_type, _, _, sh_offset, sh_size, sh_link, _, _, sh_entsize in sections:
        if sh_type != 9 or sh_entsize != 8 or sh_link >= shnum:  # SHT_REL
            continue
        sym_sec = sections[sh_link]
        sym_off, sym_sz = sym_sec[4], sym_sec[5]
        for pos in range(sh_offset, sh_offset + sh_size, 8):
            r_offset, r_info = struct.unpack_from("<2I", data, pos)
            r_type = r_info & 0xFF
            sym_idx = r_info >> 8
            target_va = base + r_offset
            sym_val = 0
            if sym_idx * 16 + 16 <= sym_sz:
                _, st_value, _, _, _, st_shndx = struct.unpack_from("<IIIBBH", data, sym_off + sym_idx * 16)
                if st_shndx != 0 and st_value != 0:
                    sym_val = base + st_value
            if r_type == 23:  # R_ARM_RELATIVE
                addend, = struct.unpack("<I", mu.mem_read(target_va, 4))
                mu.mem_write(target_va, struct.pack("<I", (base + addend) & 0xFFFFFFFF))
            elif r_type in (21, 22):  # R_ARM_GLOB_DAT / R_ARM_JUMP_SLOT
                mu.mem_write(target_va, struct.pack("<I", sym_val if sym_val else unresolved_stub))
            elif r_type == 2 and sym_val:  # R_ARM_ABS32
                addend, = struct.unpack("<I", mu.mem_read(target_va, 4))
                mu.mem_write(target_va, struct.pack("<I", (sym_val + addend) & 0xFFFFFFFF))


def load_elf(data: bytes, base: int = 0) -> Uc:
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    phoff, = struct.unpack_from("<I", data, 28)
    stride, count = struct.unpack_from("<HH", data, 42)
    spans = []
    for i in range(count):
        kind, offset, vaddr, _, filesz, memsz, _, _ = struct.unpack_from("<8I", data, phoff + i * stride)
        if kind == 1:
            spans.append((base + vaddr, memsz, data[offset:offset + filesz]))
    low = min(a for a, _, _ in spans) & ~0xFFF
    high = (max(a + n for a, n, _ in spans) + 0xFFF) & ~0xFFF
    mu.mem_map(low, high - low)
    for addr, _, chunk in spans:
        mu.mem_write(addr, chunk)
    mu.mem_map(SCRATCH, 0x40000)
    mu.reg_write(UC_ARM_REG_CPSR, 0x13)
    mu.reg_write(UC_ARM_REG_SP, SCRATCH + 0x20000)
    mu.reg_write(UC_ARM_REG_LR, RETURN)
    _enable_vfp(mu)
    _apply_elf_relocations(mu, data, base)
    return mu


def w32(mu: Uc, addr: int, val: int) -> None:
    mu.mem_write(addr, struct.pack("<I", val & 0xFFFFFFFF))


def r32(mu: Uc, addr: int) -> int:
    return struct.unpack("<I", mu.mem_read(addr, 4))[0]


def r16s(mu: Uc, addr: int) -> int:
    return struct.unpack("<h", mu.mem_read(addr, 2))[0]


def w16(mu: Uc, addr: int, val: int) -> None:
    mu.mem_write(addr, struct.pack("<H", val & 0xFFFF))


def cstring(mu: Uc, addr: int) -> str:
    raw = bytes(mu.mem_read(addr, 256))
    return raw.split(b"\0", 1)[0].decode("utf-8", "replace")


def call_arm(mu: Uc, entry: int, *args: int, stop: int = RETURN, count: int = 200000) -> int:
    for reg, val in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
        mu.reg_write(reg, val & 0xFFFFFFFF)
    mu.reg_write(UC_ARM_REG_LR, stop)
    mu.emu_start(entry, stop, count=count)
    assert mu.reg_read(UC_ARM_REG_PC) == stop, f"Stopped at {mu.reg_read(UC_ARM_REG_PC):#x}"
    return mu.reg_read(UC_ARM_REG_R0)


# ============================================================================
# 1. Feature A1: libuser-spec.so key 0x22a + Movie Manual ISO 25600 Independence
# ============================================================================

def test_userspec_key_22a_roundtrip_default_and_isolation(patched_binaries: dict[str, bytes]) -> None:
    mu = load_elf(patched_binaries["libuser-spec.so"])

    # Fresh zeroed BSS must default key 0x22a to index 9 (ISO 6400) while 0x229 defaults to 0 (Stock).
    assert call_arm(mu, 0x7848, 0x22A) == 9
    assert call_arm(mu, 0xC9E0, 0x22A, 0x20) == 9
    assert call_arm(mu, 0x7848, 0x229) == 0

    # Set Tone 0x229 = 2 (S-Log3) and cycle all 16 Movie Auto ISO indices 0..15 (including 0 = ISO 800).
    call_arm(mu, 0x7650, 0x229, 2)
    for idx, _iso, _sv in MOVIE_AUTO_ISO_CHOICES:
        call_arm(mu, 0x7650, 0x22A, idx)
        assert call_arm(mu, 0x7848, 0x22A) == idx
        assert call_arm(mu, 0x7848, 0x229) == 2

    # Out-of-bounds values sanitize safely without corrupting 0x229.
    call_arm(mu, 0x7650, 0x22A, 99)
    assert call_arm(mu, 0x7848, 0x22A) == 9
    assert call_arm(mu, 0x7848, 0x229) == 2


def test_userspec_movie_manual_iso_allows_25600_independent_of_auto_cap(patched_binaries: dict[str, bytes]) -> None:
    mu = load_elf(patched_binaries["libuser-spec.so"])
    # Set Movie Auto ISO Max (0x22a) to minimum 0 (ISO 800).
    call_arm(mu, 0x7650, 0x22A, 0)

    r5_ptr = SCRATCH + 0x2000
    data_blk = SCRATCH + 0x3000
    w32(mu, r5_ptr, data_blk)
    w32(mu, data_blk + 0x9074, 1)  # is_movie_recording = 1

    # Movie mode (sl=0x20) with Manual ISO 25600 (r8=9 in 1-EV, r7=25 in 1/3-EV), normal drive/HDR:
    # Must NOT branch into the <=6400 clamp (0x18154 / 0x18168); must reach 0x17ddc with r8=9, r7=25!
    mu.reg_write(UC_ARM_REG_R5, r5_ptr)
    mu.reg_write(UC_ARM_REG_R6, 0)   # DRIVE != 3
    mu.reg_write(UC_ARM_REG_R9, 0)   # HDR != 2
    mu.reg_write(UC_ARM_REG_R8, 9)   # ISO 25600 (1-EV)
    mu.reg_write(UC_ARM_REG_R7, 25)  # ISO 25600 (1/3-EV)
    mu.reg_write(UC_ARM_REG_R10, 0x20)

    clamped = []

    def stop_hooks(u: Uc, addr: int, _size: int, _user: object) -> None:
        if addr in (0x17DDC, 0x18154, 0x18168, 0x18178, 0x1818C):
            clamped.append(addr)
            u.emu_stop()

    h = mu.hook_add(UC_HOOK_CODE, stop_hooks)
    mu.emu_start(0x17D8C, RETURN, count=500)
    assert clamped == [0x17DDC], f"Movie Manual ISO 25600 unexpectedly clamped at {[hex(a) for a in clamped]}"

    # Movie mode with ISO 51200 (r8=10) MUST still be clamped to 25600 via 0x1818c!
    clamped.clear()
    mu.reg_write(UC_ARM_REG_R8, 10)
    mu.reg_write(UC_ARM_REG_R7, 26)
    mu.reg_write(UC_ARM_REG_R10, 0x20)
    mu.emu_start(0x17D8C, RETURN, count=500)
    assert clamped == [0x1818C]

    # Still Photo HDR==2 (r9=2, sl=1, is_movie=0) MUST still clamp >6400 via 0x18154!
    clamped.clear()
    w32(mu, data_blk + 0x9074, 0)
    mu.reg_write(UC_ARM_REG_R6, 0)
    mu.reg_write(UC_ARM_REG_R9, 2)
    mu.reg_write(UC_ARM_REG_R8, 9)
    mu.reg_write(UC_ARM_REG_R7, 25)
    mu.reg_write(UC_ARM_REG_R10, 1)
    mu.emu_start(0x17D8C, RETURN, count=500)
    assert clamped == [0x18154]
    mu.hook_del(h)


# ============================================================================
# 2. Feature A2: di-camera-app 18-Row Movie Menu, Persistence & Manual ISO Dial
# ============================================================================

class AppHarness:
    """Bounded Unicorn harness connecting di-camera-app + libuser-spec.so + VFS + MCB capture."""

    def __init__(self, app_bytes: bytes, lib_bytes: bytes, vfs: dict[str, bytes] | None = None):
        self.mu = load_elf(app_bytes)
        self.lib = load_elf(lib_bytes)
        self.vfs = vfs if vfs is not None else {}
        self.fds: dict[int, tuple[str, int, int]] = {}
        self.next_fd = 10
        self.mcb_calls: list[tuple[int, int]] = []
        self.mode = 0x20
        self.rec_state = 0
        self.rec_sub = 0
        self.drive_mode = 0
        self.hdr_mode = 0
        self.iso_step = 0  # 0 = 1/3-EV (0xd2), 1 = 1-EV (0xd1) per 0x104aa8
        self.ui_vals: dict[int, int] = {0xD1: 7, 0xD2: 19, 0x111: 5, 0x112: 17, 0x1F7: 0, 0x148: 0}
        self._install_hooks()

    def _install_hooks(self) -> None:
        def hook(mu: Uc, addr: int, _size: int, _user: object) -> None:
            r0 = mu.reg_read(UC_ARM_REG_R0)
            r1 = mu.reg_read(UC_ARM_REG_R1)
            r2 = mu.reg_read(UC_ARM_REG_R2)

            if addr == 0xDB548:  # User_Spec_Get_Value@plt
                if r0 in (0x229, 0x22A):
                    val = call_arm(self.lib, 0x7848, r0)
                else:
                    val = self.ui_vals.get(r0, 0)
                mu.reg_write(UC_ARM_REG_R0, val & 0xFFFFFFFF)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0xDDAEC:  # User_Spec_Set_Value@plt
                if r0 in (0x229, 0x22A):
                    call_arm(self.lib, 0x7650, r0, r1)
                else:
                    self.ui_vals[r0] = r1
                mu.reg_write(UC_ARM_REG_R0, 0)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0x4D1900:  # loader resolver -> synthetic SetUserDataMCB stub
                mu.reg_write(UC_ARM_REG_R0, SCRATCH + 0x500)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == SCRATCH + 0x500:  # SetUserDataMCB(mcb, payload)
                self.mcb_calls.append((r0, r1))
                mu.reg_write(UC_ARM_REG_R0, 0)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0x1019B0:  # UI_Get_Current_Mode
                mu.reg_write(UC_ARM_REG_R0, self.mode)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0x20BBDC:  # UI_Mm_Camera_Set_User_Spec -> jumps to 0x20bbdc (hooked to 0x4d1800)
                return
            elif addr == 0x20BBE0:  # stock continuation of UI_Mm_Camera_Set_User_Spec
                self.mcb_calls.append((r0, r1))
                mu.reg_write(UC_ARM_REG_R0, 0)
                # Pop pushed {r3, lr} from 0x4d1800's stock tail
                sp = mu.reg_read(UC_ARM_REG_SP)
                _, lr = struct.unpack("<2I", mu.mem_read(sp, 8))
                mu.reg_write(UC_ARM_REG_SP, sp + 8)
                mu.reg_write(UC_ARM_REG_PC, lr)
            elif addr == 0x2D8260:  # stock DB setter continuation
                self.ui_vals[r0] = r1
                sp = mu.reg_read(UC_ARM_REG_SP)
                _, lr = struct.unpack("<2I", mu.mem_read(sp, 8))
                mu.reg_write(UC_ARM_REG_SP, sp + 8)
                mu.reg_write(UC_ARM_REG_R0, 0)
                mu.reg_write(UC_ARM_REG_PC, lr)
            elif addr in (0xDBF14, 0x2D8A90, 0xDC778, 0xDB6C8, 0x11AD34, 0x1E1C24):
                if addr == 0x2D8A90:
                    self.mcb_calls.append((r0, r1))
                mu.reg_write(UC_ARM_REG_R0, 0)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0xDD810:  # snprintf@plt
                mu.mem_write(r0, b"iso\n\0")
                mu.reg_write(UC_ARM_REG_R0, 4)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0xDBF2C:  # memset
                mu.mem_write(r0, bytes([r1 & 0xFF]) * r2)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0xDBAC4:  # strlen
                s = bytes(mu.mem_read(r0, 256))
                mu.reg_write(UC_ARM_REG_R0, s.index(0))
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0xDC52C:  # open64(path, flags, mode)
                path = cstring(mu, r0)
                o_creat = 0o100
                o_trunc = 0o1000
                if (r1 & o_creat) and path not in self.vfs:
                    self.vfs[path] = b""
                if path not in self.vfs:
                    mu.reg_write(UC_ARM_REG_R0, 0xFFFFFFFF)
                else:
                    if r1 & o_trunc:
                        self.vfs[path] = b""
                    fd = self.next_fd
                    self.next_fd += 1
                    self.fds[fd] = (path, r1, 0)
                    mu.reg_write(UC_ARM_REG_R0, fd)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0xDDE7C:  # read(fd, buf, count)
                if r0 not in self.fds:
                    mu.reg_write(UC_ARM_REG_R0, 0xFFFFFFFF)
                else:
                    path, flags, pos = self.fds[r0]
                    chunk = self.vfs.get(path, b"")[pos:pos + r2]
                    if chunk:
                        mu.mem_write(r1, chunk)
                    self.fds[r0] = (path, flags, pos + len(chunk))
                    mu.reg_write(UC_ARM_REG_R0, len(chunk))
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0xDAEAC:  # write(fd, buf, count)
                if r0 not in self.fds:
                    mu.reg_write(UC_ARM_REG_R0, 0xFFFFFFFF)
                else:
                    path, flags, pos = self.fds[r0]
                    payload = bytes(mu.mem_read(r1, r2))
                    cur = bytearray(self.vfs.get(path, b""))
                    cur[pos:pos + r2] = payload
                    self.vfs[path] = bytes(cur)
                    self.fds[r0] = (path, flags, pos + r2)
                    mu.reg_write(UC_ARM_REG_R0, r2)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr in (0xDDD08, 0xDB5B4):  # fsync / close
                if addr == 0xDB5B4:
                    self.fds.pop(r0, None)
                mu.reg_write(UC_ARM_REG_R0, 0)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0x22596C:  # UI_Get_Value intercept for non-capture state keys
                if r0 == 0x7D9:
                    mu.reg_write(UC_ARM_REG_R0, self.mode)
                    mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
                elif r0 == 0x288:
                    mu.reg_write(UC_ARM_REG_R0, self.rec_state)
                    mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
                elif r0 == 0x2C9:
                    mu.reg_write(UC_ARM_REG_R0, self.rec_sub)
                    mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
                elif r0 == 0xF8:
                    mu.reg_write(UC_ARM_REG_R0, self.drive_mode)
                    mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
                elif r0 == 0x106:
                    mu.reg_write(UC_ARM_REG_R0, self.hdr_mode)
                    mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
                elif r0 == 0x110:
                    mu.reg_write(UC_ARM_REG_R0, self.iso_step)
                    mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))

        self.mu.hook_add(UC_HOOK_CODE, hook)


def test_app_movie_menu_18_rows_and_key_22a_dispatch(patched_binaries: dict[str, bytes]) -> None:
    h = AppHarness(patched_binaries["di-camera-app"], patched_binaries["libuser-spec.so"])
    mu = h.mu

    # Run real Movie menu constructor at 0x3995f0 -> 0x399850
    call_arm(mu, 0x3995F0, stop=0x399850)

    # All 8 Movie menu parent descriptors must advertise 18 rows at 0x65bde0
    for va in (0x513B74, 0x513C04, 0x513C94, 0x513D24, 0x51FE5C, 0x52051C, 0x5205AC, 0x52063C):
        cnt, ptr = struct.unpack("<2I", mu.mem_read(va, 8))
        assert (cnt, ptr) == (18, 0x65BDE0), f"Parent descriptor @ {va:#x} has {(cnt, hex(ptr))}"

    tone = struct.unpack("<9I", mu.mem_read(0x65BDE0 + 4 * 36, 36))
    assert tone[2] == 0x229 and tone[3] == 4 and cstring(mu, tone[0]) == "Tone Mode"

    auto_iso = struct.unpack("<9I", mu.mem_read(0x65BDE0 + 3 * 36, 36))
    assert cstring(mu, auto_iso[0]) == "CAP_FN_ISO_RANGE"
    assert auto_iso[2] == 0x22A
    assert auto_iso[3] == 16
    choices_va = auto_iso[4]
    keys = [r32(mu, 0x65BDE0 + i * 36 + 8) for i in range(18)]
    assert keys.count(0x22A) == keys.count(0x229) == 1
    labels = []
    for i in range(16):
        cw = struct.unpack("<9I", mu.mem_read(choices_va + i * 36, 36))
        labels.append(cstring(mu, cw[0]))
        assert "icon_iso_" in cstring(mu, cw[1])
        assert "MSG_CM_AUTO_ISO_RANGE_" in cstring(mu, cw[8])
    assert labels == [str(iso) for _, iso, _ in MOVIE_AUTO_ISO_CHOICES]

    # Exercise all 5 dispatch slots for key 0x22a!
    assert call_arm(mu, 0x225B54, 0x22A) == 0xFFFF  # Get
    assert call_arm(mu, 0x225BB4, 0x22A) == 0xFFFF  # Pure
    assert call_arm(mu, 0x2D503C, 0x22A, 0xFFFF) == 0xFFFF  # Default
    call_arm(mu, 0x225BFC, 0x22A, 0x03FF)  # Set
    assert call_arm(mu, 0x225BB4, 0x22A) == 0x03FF


def test_app_key_22a_persistence_across_cold_reboot_and_mcb_sync(patched_binaries: dict[str, bytes]) -> None:
    shared_vfs: dict[str, bytes] = {}
    boot1 = AppHarness(patched_binaries["di-camera-app"], patched_binaries["libuser-spec.so"], vfs=shared_vfs)

    # Default before any user change: index 9 (ISO 6400)
    assert call_arm(boot1.mu, 0x22596C, 0x22A) == 9

    # User selects index 15 (ISO 25600) in Movie menu -> commits to libuser-spec, VFS, and RTOS MCB!
    call_arm(boot1.lib, 0x7650, 0x229, 1)  # S-Log2 active (tone = 3)
    boot1.mcb_calls.clear()
    call_arm(boot1.mu, 0x225AD0, 0x22A, 15)
    assert call_arm(boot1.mu, 0x22596C, 0x22A) == 15
    assert call_arm(boot1.mu, 0x2D8194, 0x22A) == 15  # DB getter preserves 15 on menu close!
    # CRITICAL REGRESSION GUARD: non-0x22a keys (e.g. 0x229, 0x39 on boot) MUST jump cleanly to 0x2d8198!
    assert call_arm(boot1.mu, 0x2D8194, 0x229) == 1
    assert call_arm(boot1.mu, 0x2D8194, 0x39, stop=0x2D819C) == 0x39
    assert boot1.mcb_calls == [(0x116B, 0x006B1F03)]
    assert "/opt/usr/movie_auto_iso.bin" in shared_vfs

    # Simulate COLD REBOOT: brand-new Unicorn instances with zeroed BSS, retaining ONLY shared_vfs!
    boot2 = AppHarness(patched_binaries["di-camera-app"], patched_binaries["libuser-spec.so"], vfs=shared_vfs)
    call_arm(boot2.lib, 0x7650, 0x229, 2)  # S-Log3 active (tone = 4)
    # Run boot hook at 0x20014c..0x200150
    call_arm(boot2.mu, 0x20014C, stop=0x200150)
    assert call_arm(boot2.mu, 0x22596C, 0x22A) == 15
    assert (0x116B, 0x006B1F04) in boot2.mcb_calls

    # Also verify index 0 (ISO 800) persists cleanly across reboot and record-start (0x4d14a0) without overwriting tone!
    call_arm(boot2.mu, 0x225AD0, 0x22A, 0)
    boot3 = AppHarness(patched_binaries["di-camera-app"], patched_binaries["libuser-spec.so"], vfs=shared_vfs)
    call_arm(boot3.lib, 0x7650, 0x229, 1)  # S-Log2 active (tone = 3)
    call_arm(boot3.mu, 0x20014C, stop=0x200150)
    assert call_arm(boot3.mu, 0x22596C, 0x22A) == 0
    boot3.mcb_calls.clear()
    call_arm(boot3.mu, 0x4D14A0)  # record-start sync: single atomic 0x116b carrying BOTH idx=0 and tone=3!
    assert (0x116B, 0x006B1003) in boot3.mcb_calls
    assert not any(mcb == 0x116B and (val & 0xFFFFF000) == 0x006B0000 for mcb, val in boot3.mcb_calls)


def test_app_manual_movie_iso_menu_and_dial_independent_of_auto_cap(patched_binaries: dict[str, bytes]) -> None:
    h = AppHarness(patched_binaries["di-camera-app"], patched_binaries["libuser-spec.so"])
    mu = h.mu
    call_arm(mu, 0x3995F0, stop=0x399850)

    # Set Movie Auto ISO Max (0x22a) to minimum 0 (ISO 800) — Manual ISO must STILL allow up to 25600!
    call_arm(mu, 0x225AD0, 0x22A, 0)

    for rec in (0, 6):
        h.mode = 0x20
        h.rec_state = rec
        # Stock Tone (0): Auto (0) + 100..25600 (d1 bits 0..9 = 0x3ff; d2 bits 0..25 = 0x03ffffff), 51200 OFF!
        call_arm(h.lib, 0x7650, 0x229, 0)
        assert call_arm(mu, 0x225B54, 0xD1) & 0x7FF == 0x3FF
        assert call_arm(mu, 0x225B54, 0xD2) & 0x07FFFFFF == 0x03FFFFFF

        # S-Log2 Tone (1): Auto (0) + 800..25600 (d1 bits 0, 4..9 = 0x3f1; d2 bits 0, 10..25 = 0x03fffc01)
        call_arm(h.lib, 0x7650, 0x229, 1)
        assert call_arm(mu, 0x225B54, 0xD1) & 0x7FF == 0x3F1
        assert call_arm(mu, 0x225B54, 0xD2) & 0x07FFFFFF == 0x03FFFC01

    # Physical ISO dial during active Movie recording (rec_state = 6):
    # Step 1/3-EV (iso_step = 0) from 19 (6400) -> 20 (8000) -> ... -> 25 (25600), then blocked at 26 (51200)!
    call_arm(h.lib, 0x7650, 0x229, 0)
    h.mode = 4  # Manual mode on dial while recording movie (0x288 == 6)
    h.rec_state = 6
    h.iso_step = 0
    h.ui_vals[0xD2] = 19
    for expected_idx in range(20, 26):
        call_arm(mu, 0x104A68, 0)  # direction 0 = increment
        assert h.ui_vals[0xD2] == expected_idx
    call_arm(mu, 0x104A68, 0)  # try stepping 25 -> 26 (51200) during recording
    assert h.ui_vals[0xD2] == 25


# ============================================================================
# 3. Feature A3: RTOS Movie Auto ISO Ceiling, Manual Independence, Gain/NR/AF/viso
# ============================================================================

def _rtos_send_movie_auto_max(n: FullCompNative, idx: int) -> int:
    m = n.mu
    manager = 0x81E50000
    userdata = 0x81E50100
    # Populate valid synthetic UserData manager (matching probe_userdata_setter.c) so unpatched 0x8006ca10 returns -1 cleanly.
    w32(m, userdata, 0x8055D3D0)
    m.mem_write(userdata + 0x28, bytes(m.mem_read(0x8055CFB8, 0x398)))
    w32(m, manager + 4, userdata)
    w32(m, 0x80146888, 0xE3A00000)  # mov r0, #0 (OS mutex stub)
    w32(m, 0x8014688C, 0xE12FFF1E)  # bx lr
    w32(m, 0x80146820, 0xE3A00000)
    w32(m, 0x80146824, 0xE12FFF1E)
    m.reg_write(UC_ARM_REG_R0, manager)
    m.reg_write(UC_ARM_REG_R1, 0x6B)
    m.reg_write(UC_ARM_REG_R2, 0x006B0100 | idx)
    m.reg_write(UC_ARM_REG_LR, STOP)
    assert n.run(0x8006CA10) == STOP
    return struct.unpack("<i", struct.pack("<I", m.reg_read(UC_ARM_REG_R0)))[0]


def _rtos_ipc_receive_6b(n: FullCompNative, raw_6b_val: int) -> tuple[int, int, int]:
    """Execute the COMPLETE Linux-to-RTOS MCB 0x116b pipeline:
       Stage 1: 0x80048b24 -> 0x8000d8e0 (first-stage MCB admission & normalization)
       Stage 2: 0x800d8ad4 -> 0x800d8ae4 (UserData[0x6b] -> ParamStore[0xb4] writer)
       Stage 3: 0x800a4a9c (PhotoWizard S-Log -40 sharpness reader)
    """
    m = n.mu
    sp = 0x81F08000
    out_key = 0x81E50260
    out_val = 0x81E50264
    w32(m, out_key, 0)
    w32(m, out_val, 0)
    m.reg_write(UC_ARM_REG_SP, sp)
    m.reg_write(UC_ARM_REG_R0, 0x6B)
    m.reg_write(UC_ARM_REG_R1, raw_6b_val)
    m.reg_write(UC_ARM_REG_R2, out_key)
    m.reg_write(UC_ARM_REG_R3, out_val)
    m.reg_write(UC_ARM_REG_LR, STOP)
    assert n.run(0x80048B24) == STOP
    adm_rc = m.reg_read(UC_ARM_REG_R0)
    norm_val = u32(m, out_val)

    mgr = 0x81E50200
    out_slot = 0x81E50280
    m.mem_write(mgr, b"\0" * 0x40)
    w32(m, mgr + 0x0C, 0)
    w32(m, out_slot, 0x00BADBAD)
    m.mem_write(sp - 0x40, b"\0" * 0x80)
    m.reg_write(UC_ARM_REG_SP, sp)
    m.reg_write(UC_ARM_REG_R0, norm_val if adm_rc == 0 else raw_6b_val)
    m.reg_write(UC_ARM_REG_R5, mgr)
    m.reg_write(UC_ARM_REG_R6, out_slot)
    assert n.run(0x800D8AD4, 0x800D1434) == 0x800D1434
    parsed_tone = u32(m, out_slot)

    pw_slot = 0x81E502C0
    m.reg_write(UC_ARM_REG_R2, norm_val if adm_rc == 0 else raw_6b_val)
    m.reg_write(UC_ARM_REG_R4, pw_slot + 4)
    assert n.run(0x800A4A9C, 0x800A4AA4) == 0x800A4AA4
    pw_tone = u32(m, pw_slot)
    return adm_rc, parsed_tone, pw_tone


def test_rtos_all_16_movie_auto_iso_ceilings_and_manual_independence(patched_binaries: dict[str, bytes]) -> None:
    from unicorn import UC_PROT_EXEC, UC_PROT_READ
    n = FullCompNative(patched_binaries["rtos"], gamma=0, app=22, recording=1)
    m = n.mu
    w32(m, u32(m, 0x802D1770), 1)
    # CRITICAL HARDWARE MMU ENFORCEMENT: RTOS region table 0x81004500 maps 0x80000000..0x81000000
    # with attr 0x0000940e (AP[2]=1 READ-ONLY!). Enforce RX-only on 0x80000000..0x802C0000 so any
    # stray write to .text (such as 0x8000d300..0x8000d600) faults with UC_ERR_WRITE_PROT!
    m.mem_protect(0x80000000, 0x002C0000, UC_PROT_READ | UC_PROT_EXEC)
    p = 0x81E51000
    owner = 0x81E52000

    for idx, _iso, expected_sv in MOVIE_AUTO_ISO_CHOICES:
        # Exercise Stage-1 0x80048b24 -> 0x8000d8e0, Stage-2 0x800d8ae4, AND PhotoWizard 0x800a4a9c!
        adm_rc, parsed_tone, pw_tone = _rtos_ipc_receive_6b(n, 0x006B1000 | (idx << 8) | 3)
        assert adm_rc == 0 and parsed_tone == 3 and pw_tone == 3

        # Verify ALL 5 Movie AE modes (15=P, 16=A, 17=S, 18=M, 19=Custom) at 0x802dedb0 AND post-solver 0x802df818!
        for ae_mode in (15, 16, 17, 18, 19):
            ctrl = 0x81E56000
            out_res = 0x81E57200
            m.mem_write(ctrl, b"\0" * 0x1000)
            m.mem_write(out_res, b"\0" * 0x40)
            for ti in range(1792):
                w16(m, ctrl + 0x60 + ti * 2, 2304 + ti)
            w16(m, out_res + 2, 64 << 4)
            w16(m, ctrl + 4 + 0, 160)
            w16(m, ctrl + 4 + 10, 81)  # [ctrl, #14] = Tv_min (81*16=1296 = real 1/30s step)
            w16(m, ctrl + 4 + 12, 81)
            w16(m, ctrl + 4 + 16, 96)
            w16(m, ctrl + 4 + 22, 64)
            w16(m, ctrl + 0x1E, 206)
            w16(m, ctrl + 0x20, 176)  # stale 176 overwritten live by rtos_apply_movie_ceilings!
            w16(m, ctrl + 0x22, 206)
            w16(m, ctrl + 0x24, 224)
            w16(m, ctrl + 0x26, 128)
            w16(m, ctrl + 0x28, 128)
            w16(m, ctrl + 0x2C, 128)
            w16(m, ctrl + 0x36, ae_mode)
            w16(m, ctrl + 0x3C, 128)
            w16(m, ctrl + 0x3E, 81)
            w16(m, ctrl + 0x40, 64)
            w16(m, ctrl + 0x42, 81)
            w16(m, ctrl + 0x44, 0)    # Auto ISO
            w16(m, ctrl + 0x5C, 1)
            m.reg_write(UC_ARM_REG_SP, 0x81F08000)
            m.reg_write(UC_ARM_REG_R0, ctrl)
            m.reg_write(UC_ARM_REG_R1, ctrl + 4)
            m.reg_write(UC_ARM_REG_R2, 0x81E57300)
            m.reg_write(UC_ARM_REG_LR, STOP)
            assert n.run(0x802E5970) == STOP
            m.reg_write(UC_ARM_REG_SP, 0x81F08000)
            m.reg_write(UC_ARM_REG_R0, ctrl)
            m.reg_write(UC_ARM_REG_R1, -0x800)
            m.reg_write(UC_ARM_REG_R2, out_res)
            m.reg_write(UC_ARM_REG_LR, STOP)
            assert n.run(0x802DEDB0) == STOP
            assert (r16s(m, out_res + 4) >> 4) == expected_sv, f"ae_mode={ae_mode} idx={idx}"
            # Also pass out_res through SmartRange+ post-solver 0x802df818 (with [out_res,#30]=0):
            # MUST NOT clamp Sv_q8 back down to 2816 (ISO 6400)!
            w16(m, out_res + 30, 0)
            m.reg_write(UC_ARM_REG_SP, 0x81F08000)
            m.reg_write(UC_ARM_REG_R0, ctrl)
            m.reg_write(UC_ARM_REG_R1, out_res)
            m.reg_write(UC_ARM_REG_LR, STOP)
            assert n.run(0x802DF818) == STOP
            assert (r16s(m, out_res + 4) >> 4) == expected_sv, f"0x802df818 clamped ae_mode={ae_mode} idx={idx}"

        # Also verify legacy dsh 0x8006ca10 path
        assert _rtos_send_movie_auto_max(n, idx) == 0

        # Case 1: Auto ISO (SvSet = [owner + 0x428] = 0)
        m.mem_write(p, b"\0" * 0x100)
        m.mem_write(owner, b"\0" * 0x1200)
        w16(m, owner + 0x424, 15)  # Movie P
        w16(m, owner + 0x428, 0)   # Auto ISO!
        m.reg_write(UC_ARM_REG_R4, p)
        m.reg_write(UC_ARM_REG_R9, owner)
        m.reg_write(UC_ARM_REG_IP, 15)  # 0x802d5b7c loaded owner->AeMode
        m.reg_write(UC_ARM_REG_R1, 0)
        assert n.run(0x802D5BDC, 0x802D5C14) == 0x802D5C14

        assert r16s(m, p + 0x1E) == 206          # Manual Movie ceiling = 25600
        assert r16s(m, p + 0x20) == expected_sv  # Auto Movie ceiling = selected 800..25600
        assert r16s(m, p + 0x22) == 206
        assert r16s(m, owner + 0x8E8) == 206
        assert r16s(m, owner + 0x8EC) == 206     # viso / NR reporting ceiling = 25600

        # Secondary solver setup (0x802e0564..0x802e05e4) with selector 5 (I+0x3A == 5)
        w16(m, p + 0x36, 15)  # Movie P (> 3)
        w16(m, p + 0x3E, 5)   # I + 0x3A == 5
        w16(m, p + 0x44, 0)   # I + 0x40 == 0 (Auto ISO)
        w16(m, p + 0x2C, 80)  # I + 0x28 == 80 (min Sv)
        sp = 0x81F08000
        m.mem_write(sp, struct.pack("<4I", 0, owner, p + 4, STOP))
        m.reg_write(UC_ARM_REG_R4, owner)
        m.reg_write(UC_ARM_REG_R5, p + 4)
        m.reg_write(UC_ARM_REG_SP, sp)
        assert n.run(0x802E0564) == STOP
        assert r16s(m, owner + 0xFAE) == expected_sv

        # Secondary solver evaluation (0x802e0708) clamps high Auto Sv (220) to expected_sv!
        m.reg_write(UC_ARM_REG_R0, owner)
        m.reg_write(UC_ARM_REG_R1, 220)
        m.reg_write(UC_ARM_REG_LR, STOP)
        assert n.run(0x802E0708) == STOP
        assert m.reg_read(UC_ARM_REG_R0) == expected_sv

    # Case 2: Manual ISO independence when Auto ISO Max is set to MINIMUM 800 (idx=0 -> Sv 128)!
    assert _rtos_send_movie_auto_max(n, 0) == 0
    for manual_sv in (144, 176, 192, 206):  # ISO 1600, 6400, 12800, 25600
        m.mem_write(p, b"\0" * 0x100)
        m.mem_write(owner, b"\0" * 0x1200)
        w16(m, owner + 0x424, 15)
        w16(m, owner + 0x428, manual_sv)  # Manual ISO selected!
        m.reg_write(UC_ARM_REG_R4, p)
        m.reg_write(UC_ARM_REG_R9, owner)
        m.reg_write(UC_ARM_REG_IP, 15)
        m.reg_write(UC_ARM_REG_R1, 0)
        assert n.run(0x802D5BDC, 0x802D5C14) == 0x802D5C14
        # P+0x20 MUST lift to 206 when SvSet != 0 so Movie P/A/S Manual branches never clamp to 128!
        assert r16s(m, p + 0x20) == 206

        # Also test live dispatcher refresh (0x802dedb0) when switching Auto <-> Manual dynamically!
        w16(m, p + 0x36, 15)  # Movie P
        w16(m, p + 0x44, 0)   # Switch to Auto ISO -> live refresh lowers P+0x20 to 128!
        m.reg_write(UC_ARM_REG_R0, p)
        assert n.run(0x802DEDB0, 0x802DEDB8) == 0x802DEDB8
        assert r16s(m, p + 0x20) == 128
        w16(m, p + 0x44, manual_sv)  # Switch to Manual ISO -> live refresh lifts P+0x20 to 206!
        m.reg_write(UC_ARM_REG_R0, p)
        assert n.run(0x802DEDB0, 0x802DEDB8) == 0x802DEDB8
        assert r16s(m, p + 0x20) == 206

        # Test secondary solver in Manual ISO (SvSet = manual_sv, selector = 5): must return manual_sv!
        w16(m, p + 0x3E, 5)
        sp = 0x81F08000
        m.mem_write(sp, struct.pack("<4I", 0, owner, p + 4, STOP))
        m.reg_write(UC_ARM_REG_R4, owner)
        m.reg_write(UC_ARM_REG_R5, p + 4)
        m.reg_write(UC_ARM_REG_SP, sp)
        assert n.run(0x802E0564) == STOP
        m.reg_write(UC_ARM_REG_R0, owner)
        m.reg_write(UC_ARM_REG_R1, manual_sv)
        m.reg_write(UC_ARM_REG_LR, STOP)
        assert n.run(0x802E0708) == STOP
        assert m.reg_read(UC_ARM_REG_R0) == manual_sv

        # Test Movie M solver (0x802e56a0) in BOTH Manual ISO (manual_sv) and Auto ISO (capped at 128)!
        out_res = 0x81E53000
        m.mem_write(out_res, struct.pack("<8H", 0, 80, 0, 0, 0, 0, 0, 0))
        w16(m, p + 4 + 0, 160)      # Tv max
        w16(m, p + 4 + 12, 48)      # Av
        w16(m, p + 4 + 0x24, 80)    # Sv min
        w16(m, p + 4 + 0x3E, 96)    # Tv manual
        w16(m, p + 4 + 0x40, manual_sv)
        sp = 0x81F08000
        w32(m, sp, 1)  # caller arg [sp, #0x40] = 1
        m.reg_write(UC_ARM_REG_SP, sp)
        m.reg_write(UC_ARM_REG_R0, owner)
        m.reg_write(UC_ARM_REG_R1, p + 4)
        m.reg_write(UC_ARM_REG_R2, -0x800)  # dark BV forcing max ISO
        m.reg_write(UC_ARM_REG_R3, out_res)
        m.reg_write(UC_ARM_REG_LR, STOP)
        assert n.run(0x802E56A0) == STOP
        assert r16s(m, out_res + 4) == (manual_sv << 4)

        # Now set SvSet = 0 (Auto ISO) on Movie M -> must cap at 128 << 4 (0x800)!
        w16(m, p + 0x44, 0)
        m.reg_write(UC_ARM_REG_R0, p)
        assert n.run(0x802DEDB0, 0x802DEDB8) == 0x802DEDB8
        w32(m, sp, 1)
        m.reg_write(UC_ARM_REG_SP, sp)
        m.reg_write(UC_ARM_REG_R0, owner)
        m.reg_write(UC_ARM_REG_R1, p + 4)
        m.reg_write(UC_ARM_REG_R2, -0x800)
        m.reg_write(UC_ARM_REG_R3, out_res)
        m.reg_write(UC_ARM_REG_LR, STOP)
        assert n.run(0x802E56A0) == STOP
        assert r16s(m, out_res + 4) == (128 << 4)


@pytest.mark.parametrize("photo_mode,manual_sv,warm,cap", [(2, 0, False, 128), (3, 192, True, 128), (28, 0, True, 206)])
def test_still_preview_rebuild_restores_factory_iso_limits(patched_binaries, photo_mode, manual_sv, warm, cap):
    results = []
    for image in (_read_pinned(FACTORY_RTOS, FACTORY_RTOS_SHA), patched_binaries["rtos"]):
        n = FullCompNative(image, gamma=3, app=2, recording=0)
        m = n.mu
        ctrl, owner = 0x81E56000, 0x81E52000
        m.mem_write(0x81DC2F3C, bytes([cap]))
        for mode, sv in ([(15, 0)] if warm else []) + [(photo_mode, manual_sv)]:
            w16(m, owner + 0x424, mode)
            w16(m, owner + 0x428, sv)
            m.reg_write(UC_ARM_REG_R4, ctrl)
            m.reg_write(UC_ARM_REG_R9, owner)
            m.reg_write(UC_ARM_REG_IP, mode)
            m.reg_write(UC_ARM_REG_R1, -80)
            assert n.run(0x802D5BDC, 0x802D5C14) == 0x802D5C14
        results.append(tuple(r16s(m, a) for a in (
            ctrl + 0x1A, ctrl + 0x1E, ctrl + 0x20, ctrl + 0x22,
            owner + 0x8E8, owner + 0x8EA, owner + 0x8EC,
        )))
    assert results[0] == (-80, 176, 176, 176, 176, 176, 176)
    assert results[1] == results[0]


def test_non_movie_solver_does_not_apply_ceiling_on_slog_floor_path(patched_binaries, stock_binaries):
    results = []
    for image in (stock_binaries["rtos"], patched_binaries["rtos"]):
        # A non-Movie AE input can still be evaluated with the existing
        # S-Log minimum while the dedicated movie UI is active.
        n = FullCompNative(image, gamma=3, app=22, recording=0)
        m = n.mu
        ctrl = 0x81E56000
        w16(m, ctrl + 0x36, 2)
        for offset in (0x1E, 0x20, 0x22):
            w16(m, ctrl + offset, 176)
        m.mem_write(0x81DC2F3C, b"\xce")
        m.reg_write(UC_ARM_REG_R0, ctrl)
        assert n.run(0x802DEDB0, 0x802DEDB8) == 0x802DEDB8
        assert r16s(m, ctrl + 0x2C) == 128
        results.append(tuple(r16s(m, ctrl + offset) for offset in (0x1E, 0x20, 0x22)))
    assert results[1] == results[0] == (176, 176, 176)


def test_photo_secondary_solver_preserves_factory_maximum(patched_binaries):
    results = []
    for image in (_read_pinned(FACTORY_RTOS, FACTORY_RTOS_SHA), patched_binaries["rtos"]):
        n = FullCompNative(image, gamma=3, app=2, recording=0)
        m = n.mu
        ctrl, owner, sp = 0x81E56000, 0x81E52000, 0x81F08000
        w16(m, ctrl + 0x36, 28)
        # Leave the selector-specific second clamp disabled to exercise the
        # secondary solver's own maximum rather than the primary one.
        w16(m, ctrl + 0x3E, 0)
        w16(m, ctrl + 0x2C, 80)
        m.mem_write(0x81DC2F3C, b"\xce")
        m.mem_write(sp, struct.pack("<4I", 0, owner, ctrl + 4, STOP))
        m.reg_write(UC_ARM_REG_R4, owner)
        m.reg_write(UC_ARM_REG_R5, ctrl + 4)
        m.reg_write(UC_ARM_REG_SP, sp)
        assert n.run(0x802E0564) == STOP
        results.append(r16s(m, owner + 0xFAE))
    assert results[1] == results[0] == 176


def _movie_tv_context(image, *, fps=60, size=0, flicker=1, mode=15, manual_sv=0):
    n = FullCompNative(image, gamma=0, app=22, recording=1)
    m = n.mu
    owner = u32(m, 0x802D1774)
    ctrl, result = 0x81E56000, 0x81E57200
    w32(m, u32(m, 0x802D1770), 1)
    w32(m, u32(m, 0x802D1388), 1)
    w32(m, u32(m, 0x802D138C) + 0x284, flicker)
    w32(m, IQ + 0x1E8, fps)
    frame = call_arm(m, 0x802C3E7C, IQ, stop=STOP)
    for offset, val in ((0x424, mode), (0x428, manual_sv), (0x472, frame)):
        w16(m, owner + offset, val)
    for offset, val in ((0xE, 64), (0x20, 176), (0x26, 80), (0x30, flicker), (0x36, mode), (0x44, manual_sv)):
        w16(m, ctrl + offset, val)

    # Seed the actual UserData reader's vector and one-byte MOVIESIZE setting.
    # Only the RTOS mutex services are replaced; the native getter must run.
    manager = u32(m, 0x8006CE3C)
    member, vector = 0x81E57500, 0x81E57600
    entry, holder, value, raw = 0x81E57700, 0x81E57740, 0x81E57780, 0x81E577C0
    w32(m, manager - 4, 1)
    w32(m, manager + 4, member)
    w32(m, member, 0x8055D3D0)
    w32(m, member + 0x10, vector)
    w32(m, member + 0x14, vector + 0x36 * 4)
    w32(m, vector + 0x35 * 4, entry)
    w32(m, entry + 0xC, holder)
    w32(m, holder, value)
    w32(m, value + 4, raw)
    w32(m, value + 8, 1)
    m.mem_write(raw, bytes([size]))
    for service in (0x80146888, 0x80146820):
        w32(m, service, 0xE12FFF1E)
    return n, owner, ctrl, result


@pytest.mark.parametrize("flicker,expected", [(0, 95), (1, 106), (2, 95), (3, 106), (4, 95), (5, 106)])
def test_fhd60_auto_shutter_matches_factory_flicker_limit(patched_binaries, flicker, expected):
    for image in (_read_pinned(FACTORY_RTOS, FACTORY_RTOS_SHA), patched_binaries["rtos"]):
        n, owner, _, _ = _movie_tv_context(image, flicker=flicker)
        assert call_arm(n.mu, 0x802D3DD8, owner, stop=STOP) == expected


@pytest.mark.parametrize("kwargs,expected", [
    ({"fps": 50}, 95), ({"fps": 30}, 81), ({"fps": 120}, 111),
    ({"size": 2}, 106), ({"mode": 17}, 106), ({"manual_sv": 144}, 106),
    ({"mode": 2}, 106), ({"flicker": 2}, 95),
])
def test_fhd60_shutter_limit_leaves_other_programs_at_factory_value(patched_binaries, kwargs, expected):
    n, owner, _, _ = _movie_tv_context(patched_binaries["rtos"], **kwargs)
    assert call_arm(n.mu, 0x802D3DD8, owner, stop=STOP) == expected


@pytest.mark.parametrize("site,mode", [(0x802E4EB0, 15), (0x802E5234, 16)])
@pytest.mark.parametrize("flicker,tv", [(0, 95), (1, 95), (2, 95), (5, 107)])
def test_fhd60_p_a_shutter_rounding_matches_factory(patched_binaries, site, mode, flicker, tv):
    results = []
    for image in (_read_pinned(FACTORY_RTOS, FACTORY_RTOS_SHA), patched_binaries["rtos"]):
        n, _, ctrl, result = _movie_tv_context(image, mode=mode, flicker=flicker)
        w16(n.mu, result, tv << 4)
        w16(n.mu, result + 4, 160 << 4)
        call_arm(n.mu, site, ctrl, result, 206 << 4, 0, stop=site + 4)
        results.append((r16s(n.mu, result), r16s(n.mu, result + 4)))
    assert results[1] == results[0]


@pytest.mark.parametrize("tv,offset", [(95, 0), (106, 11), (95, 7)])
def test_fhd60_smart_range_shutter_matches_factory_at_same_iso_cap(patched_binaries, tv, offset):
    results = []
    for image in (_read_pinned(FACTORY_RTOS, FACTORY_RTOS_SHA), patched_binaries["rtos"]):
        n, _, ctrl, result = _movie_tv_context(image)
        w16(n.mu, result, tv << 4)
        w16(n.mu, result + 4, (176 + offset) << 4)
        call_arm(n.mu, 0x802DF818, ctrl, result, stop=STOP)
        results.append((r16s(n.mu, result), r16s(n.mu, result + 4)))
    assert results[1] == results[0]


@pytest.mark.parametrize("site", [0x802E4EB0, 0x802DF818])
def test_fhd60_rounding_respects_manual_iso_in_controller_snapshot(patched_binaries, site):
    results = []
    for image in (_read_pinned(FACTORY_RTOS, FACTORY_RTOS_SHA), patched_binaries["rtos"]):
        n, _, ctrl, result = _movie_tv_context(image)
        m = n.mu
        # A manual setting in the solver's snapshot must win even if the
        # settings owner still exposes Auto ISO during a menu transition.
        w16(m, ctrl + 0x44, 160)
        w16(m, result, 95 << 4)
        w16(m, result + 4, 160 << 4)
        stop = STOP if site == 0x802DF818 else site + 4
        call_arm(m, site, ctrl, result, 176 << 4, 0, stop=stop)
        results.append((r16s(m, result), r16s(m, result + 4)))
    assert results[1] == results[0]


@pytest.mark.parametrize("mode", [15, 16])
@pytest.mark.parametrize("flicker", [1, 2])
def test_fhd60_dark_auto_iso_matches_factory_exposure_solver(patched_binaries, mode, flicker):
    def solve(image):
        n, owner, ctrl, result = _movie_tv_context(image, mode=mode, flicker=flicker)
        m = n.mu
        slow_limit = call_arm(m, 0x802D3DD8, owner, stop=STOP)
        for offset, value in (
            (4, 160), (14, 81), (16, slow_limit), (20, 96), (26, 64),
            (30, 176), (32, 176), (34, 176), (36, 224), (38, 128),
            (40, 128), (44, 128), (60, 128), (62, 81), (64, 64), (66, 81), (92, 1),
        ):
            w16(m, ctrl + offset, value)
        t = (79, 85, 90, 95, 101, 106, 111, 117, 122, 127, 133, 138, 143, 149, 154, 159)
        m.mem_write(ctrl + 0xE60, struct.pack(f"<{len(t)}H", *t))
        w16(m, ctrl + 0xF60, len(t))
        m.mem_write(ctrl + 0x60, struct.pack("<1792H", *range(2304, 4096)))
        call_arm(m, 0x802E5970, ctrl, ctrl + 4, result + 0x100, stop=STOP)
        w16(m, result + 2, 64 << 4)
        call_arm(m, 0x802DEDB0, ctrl, 96 << 4, result, stop=STOP)
        call_arm(m, 0x802DF818, ctrl, result, stop=STOP)
        return tuple(r16s(m, result + offset) for offset in (0, 2, 4))

    factory = solve(_read_pinned(FACTORY_RTOS, FACTORY_RTOS_SHA))
    assert factory[0] == (106 if flicker == 1 else 95) << 4
    assert solve(patched_binaries["rtos"]) == factory


def test_rtos_high_iso_gain_nr_af_and_viso_verification(
    patched_binaries: dict[str, bytes],
) -> None:
    # 1. Gain split verification across Sv 181..206 (ISO 8000..25600) in Original vs S-Log2 (-3 EV = -0x300 Q8)
    for gamma, expected_cut_q8 in ((0, 0), (3, 0x300), (5, 0x100)):
        n = FullCompNative(patched_binaries["rtos"], gamma=gamma, app=22, recording=1)
        m = n.mu
        for _idx, iso, sv_q4 in MOVIE_AUTO_ISO_CHOICES[10:]:  # 8000..25600 (181..206)
            m.reg_write(UC_ARM_REG_R6, sv_q4 << 4)
            m.reg_write(UC_ARM_REG_R0, 0x50)  # base ISO 100 Sv_Q4 = 80
            assert n.run(0x802C1F20, 0x802C1F24) == 0x802C1F24
            phys_ev_q8 = m.reg_read(UC_ARM_REG_R0)
            assert phys_ev_q8 == ((sv_q4 - 80) << 4) - expected_cut_q8
            if gamma == 3:
                # S-Log2 physical Sv = 133..158 (ISO 1000..3200): <=12800 uses pure analog (<=0x400), 25600 is 0x4e0!
                if iso <= 12800:
                    assert phys_ev_q8 <= 0x400
                else:
                    assert 0x400 < phys_ev_q8 <= 0x4E0

            # 2. NR PackKey index verification (BNR, Cfai, Cnr, Wnr): zero OOB across Sv 181..206!
            ipc = 0x81E54000
            obj = 0x81E54400
            m.mem_write(ipc, b"\0" * 0x100)
            m.mem_write(obj, b"\0" * 0x40)
            m.mem_write(ipc + 0, b"\x03")      # Movie mode
            w32(m, ipc + 0x28, sv_q4)          # Movie Sv_Q4 (181..206)
            m.reg_write(UC_ARM_REG_R0, obj)
            m.reg_write(UC_ARM_REG_R1, ipc)
            assert n.run(0x80397D5C, 0x80397D80) == 0x80397D80  # CIpcCfaiD5::PackKey
            assert m.reg_read(UC_ARM_REG_R5) <= 10
            m.reg_write(UC_ARM_REG_R0, obj)
            m.reg_write(UC_ARM_REG_R1, ipc)
            assert n.run(0x80398908, 0x80398930) == 0x80398930  # CIpcCnrD5::PackKey
            assert m.reg_read(UC_ARM_REG_R5) <= 10

            # 3. AF ISO 0x20007 handoff (0x8000b7ec -> 0x803b7d04): Display ISO preserved on unified RTOS,
            #    while standalone R5-based video-controls RTOS still has R5's >>3 until slog_caf_fix merges.
            m.reg_write(UC_ARM_REG_R0, 0x81E54800)
            m.reg_write(UC_ARM_REG_R1, 0x20007)
            m.reg_write(UC_ARM_REG_R2, iso)
            assert n.run(0x8000B7EC, 0x803B7D04) == 0x803B7D04
            af_iso = m.reg_read(UC_ARM_REG_R2)
            assert af_iso in (iso, iso >> 3)

            # 4. RTOS Sv_Q4 -> numeric ISO LUT (0x80611484 + sv_q4 * 2) + selector 0x1b ceiling ([owner + 0x8EC])!
            lut_iso, = struct.unpack("<H", m.mem_read(0x80611484 + sv_q4 * 2, 2))
            assert lut_iso == iso

            # Also verify real 0x802d5bdc -> [owner + 0x8EC] -> 0x802d2078 (selector 0x1b) does NOT clamp 8000..25600 to 6400!
            p_tmp, own_tmp, val_cell = 0x81E54900, 0x81E55000, 0x81E54880
            m.mem_write(p_tmp, b"\0" * 0x80)
            m.mem_write(own_tmp, b"\0" * 0x920)
            w16(m, own_tmp + 0x424, 15)
            m.reg_write(UC_ARM_REG_R4, p_tmp)
            m.reg_write(UC_ARM_REG_R9, own_tmp)
            m.reg_write(UC_ARM_REG_IP, 15)
            m.reg_write(UC_ARM_REG_R1, 0)
            assert n.run(0x802D5BDC, 0x802D5C14) == 0x802D5C14
            w32(m, val_cell, sv_q4)
            m.reg_write(UC_ARM_REG_R5, own_tmp)
            m.reg_write(UC_ARM_REG_R4, val_cell)
            m.reg_write(UC_ARM_REG_LR, STOP)
            assert n.run(0x802D2108, 0x802D20E0) == 0x802D20E0
            assert u32(m, val_cell) == sv_q4, f"Selector 0x1b clamped Sv {sv_q4} down to {u32(m, val_cell)}"

    # Also verify libmmfcore mp4_write_viso encodes 8000..25600 cleanly as 32-bit big-endian RLE!
    core = load_elf(patched_binaries["libmmfcore.so"])
    for plt, target in ((0x13AC4, 0x20290), (0x12BE8, 0x20364), (0x12EC4, 0x20348)):
        w32(core, plt, 0xEA000000 | (((target - plt - 8) >> 2) & 0xFFFFFF))
    writer, track, samples, out_buf = (SCRATCH + off for off in (0x1000, 0x1400, 0x2000, 0x4000))
    w32(core, writer + 0x274, out_buf)
    w32(core, writer + 0x278, 512)
    w32(core, writer + 0x27C, 0)
    w32(core, track + 0x2C, 2)        # 2 frames
    w32(core, track + 0x64, samples)
    w32(core, samples + 0 * 88 + 0x30, 12800)
    w32(core, samples + 1 * 88 + 0x30, 25600)
    call_arm(core, 0x21DA0, writer, track)
    viso_atom = bytes(core.mem_read(out_buf, r32(core, writer + 0x27C)))
    assert viso_atom[4:8] == b"viso"
    assert struct.pack(">II", 1, 12800) in viso_atom and struct.pack(">II", 1, 25600) in viso_atom


# ============================================================================
# 4. Feature B1: Unlimited Video Time Limit, True Capacity OSD, FAT32 vs exFAT
# ============================================================================

@pytest.mark.parametrize("pref", [0, 1])
@pytest.mark.parametrize("is_exfat,free_bytes,video_size_id,multi_motion,expected_max_kib_cap", [
    (1, 128 * 1024**3, 0, 2, None),       # UHD exFAT 128 GiB, normal speed
    (1, 64 * 1024**3, 1, 2, None),        # DCI 4K exFAT 64 GiB, normal speed
    (1, 64 * 1024**3, 4, 0, None),        # FHD 120p (0.25x slow-mo) exFAT
    (1, 64 * 1024**3, 4, 5, None),        # FHD 20x fast-motion exFAT
    (0, 16 * 1024**3, 0, 2, 0x3FFFFF),    # FAT32 16 GiB -> per-file capped at 4 GiB - 1 KiB!
    (1, 2 * 1024**2, 0, 2, None),         # Card full (< 5 MiB reserve) -> 0 seconds!
])
def test_app_unlimited_duration_true_capacity_across_formats_and_filesystems(
    patched_binaries: dict[str, bytes],
    pref: int,
    is_exfat: int,
    free_bytes: int,
    video_size_id: int,
    multi_motion: int,
    expected_max_kib_cap: int | None,
) -> None:
    mu = load_elf(patched_binaries["di-camera-app"])
    util_mu = load_elf(patched_binaries["libmmutil_movie.so.0"])

    ui_store: dict[int, int] = {
        0x825: 0,
        0x10A: 0,             # HQ
        0x109: video_size_id,
        0x10E: 1,             # Voice ON
        0x10B: multi_motion,
        0x9CF: pref,
    }
    target_calls: list[tuple[int, int]] = []
    osd_texts: list[str] = []

    def hooks(u: Uc, addr: int, _size: int, _user: object) -> None:
        a, b, c, d = (u.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3))
        if addr == 0x22596C:
            u.reg_write(UC_ARM_REG_R0, ui_store.get(a, 0))
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0x225AD0:
            ui_store[a] = b
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0x200908:  # UI_Mm_Util_Movie_Get_Audio_Bit_Rate
            w32(u, c, 48000)
            w32(u, d, 128000)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0x113AD8:  # UI_Get_Video_Bit_Rate
            u.reg_write(UC_ARM_REG_R0, 40_000_000 if video_size_id in (0, 1) else 20_000_000)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0x113914:  # UI_Get_Movie_FPS
            u.reg_write(UC_ARM_REG_R0, 30000)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0x148220:  # UI_Get_Storage_Free_Space -> r1:r0 64-bit bytes
            u.reg_write(UC_ARM_REG_R0, free_bytes & 0xFFFFFFFF)
            u.reg_write(UC_ARM_REG_R1, (free_bytes >> 32) & 0xFFFFFFFF)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0xDDB10:   # statfs64@plt inside real UI_System_Storage_Is_exFAT (0x1ecc78)!
            w32(u, b, 0x2011BAB7 if is_exfat else 0x4D44)
            u.reg_write(UC_ARM_REG_R0, 0)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0x200928:  # UI_Mm_Util_Movie_Get_Video_Total_Time(struct by value in r0..r3 + stack)
            sp = u.reg_read(UC_ARM_REG_SP)
            w4, w5 = struct.unpack("<2I", u.mem_read(sp, 8))
            # tag_ui_video_time: a:b = free_bytes (uint64), c = video_bps, d = audio_bps
            if (b << 32 | a) <= 5 * 1024 * 1024:
                secs = 0
            else:
                # Run real libmmutil_movie.so.0 mm_util_movie_record_time (Thumb @ 0x711)!
                secs = call_arm(util_mu, 0x711, a, b, c, d)
            u.reg_write(UC_ARM_REG_R0, secs)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0x1FDFD8:  # UI_Mm_Camcorder_Attr_Target_Max_Info(size_kib, time_limit)
            target_calls.append((a, b))
            u.reg_write(UC_ARM_REG_R0, 0)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0xDBF2C:
            u.mem_write(a, bytes([b & 0xFF]) * c)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0xDD810:  # snprintf
            fmt = cstring(u, c)
            if "%02d:%02d/%02d:%02d" in fmt:
                sp = u.reg_read(UC_ARM_REG_SP)
                s0, m0, m1, s1 = struct.unpack("<4I", u.mem_read(sp + 4, 16))
                stby = cstring(u, r32(u, sp))
                rendered = f"{stby} {s0:02d}:{m0:02d}/{m1:02d}:{s1:02d}".encode() + b"\0"
                u.mem_write(a, rendered)
                u.reg_write(UC_ARM_REG_R0, len(rendered) - 1)
            else:
                u.mem_write(a, b"log\n\0")
                u.reg_write(UC_ARM_REG_R0, 4)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0xDBAC4:
            s = bytes(u.mem_read(a, 256))
            u.reg_write(UC_ARM_REG_R0, s.index(0))
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr in (0xDC778, 0x365D10, 0xE7EEC):
            if addr == 0xE7EEC:
                u.reg_write(UC_ARM_REG_R0, a)  # return "STBY" pointer directly
            else:
                u.reg_write(UC_ARM_REG_R0, 24)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0xE7BF0:  # osd_set_text
            osd_texts.append(cstring(u, b))
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

    mu.hook_add(UC_HOOK_CODE, hooks)
    total_rem = call_arm(mu, 0x113CFC, 1)

    assert len(target_calls) == 1
    size_kib, time_limit = target_calls[0]
    ui_258 = ui_store[0x258]
    ui_259 = ui_store[0x259]
    assert total_rem == ui_258

    if free_bytes <= 5 * 1024 * 1024:
        assert ui_259 == 0 and ui_258 == 0
        assert time_limit == 0
    elif is_exfat:
        assert size_kib == (free_bytes >> 10)
        assert ui_259 == ui_258 > 1799  # Multi-hour capacity on exFAT, NOT 1799 and NOT 0x7fffffff!
        assert ui_259 != 0x7FFFFFFF
        assert time_limit == 0x7FFFFFFF  # Never prematurely cut off VBR recordings by estimated time!
    else:
        assert size_kib == expected_max_kib_cap
        assert 0 < ui_259 < ui_258       # FAT32 per-file ~4GB time (< 16GB card total), unclamped!
        assert ui_259 != 0x7FFFFFFF
        assert time_limit == 0x7FFFFFFF

    # Run real Standby OSD renderer (0x3c9d38..0x3c9dc0) and verify no 35791394:07 corruption!
    call_arm(mu, 0x3C9D38, stop=0x3C9DC0)
    assert osd_texts == [f"STBY 00:00/{ui_259 // 60:02d}:{ui_259 % 60:02d}"]


def test_app_camcorder_callback_ignores_time_limit_preserves_max_size_and_thermal(
    patched_binaries: dict[str, bytes],
) -> None:
    mu = load_elf(patched_binaries["di-camera-app"])
    events: list[str] = []

    def hooks(u: Uc, addr: int, _size: int, _user: object) -> None:
        if addr == 0x22596C:
            u.reg_write(UC_ARM_REG_R0, 0)  # Even when NVRAM 0x9cf == 0!
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0x115F50:  # UI_Manage_Movie_Stop
            events.append(f"stop:{u.reg_read(UC_ARM_REG_R0)}")
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0x114548:  # UI_Operate_Stop_Fader_Out (29:59 auto-stop!)
            events.append("fader_time_stop")
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == 0x113284:  # UI_Get_Display_Temperature_Status
            events.append("thermal_checked")
            u.reg_write(UC_ARM_REG_R0, 0)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

    mu.hook_add(UC_HOOK_CODE, hooks)
    # Trigger MAX_SIZE (0x24ac14) followed by TIME_LIMIT check (0x24ac44) with matching elapsed == limit!
    mu.reg_write(UC_ARM_REG_R5, 1799)
    mu.reg_write(UC_ARM_REG_R6, 1799)
    mu.reg_write(UC_ARM_REG_R7, 0)
    mu.reg_write(UC_ARM_REG_R10, 0)
    call_arm(mu, 0x24AC14, stop=0x24AC80)
    assert events == ["stop:7", "thermal_checked"]


# ============================================================================
# 5. Feature B2: libmmfcore.so Transactional Sample Table Growth, Cleanup & co64
# ============================================================================

class MmfCoreHarness:
    """Executes real libmmfcore.so cMP4Writer with tracked heap & borrowed buffers."""

    BORROWED_0 = 0x72000000
    BORROWED_1 = 0x73800000
    BORROWED_BYTES = 216_000 * 88  # 19,008,000 bytes

    def __init__(self, core_bytes: bytes):
        self.mu = load_elf(core_bytes)
        self.mu.mem_map(self.BORROWED_0, 0x03000000)
        self.mu.mem_map(HEAP_BASE, HEAP_SIZE)
        self.heap_cursor = HEAP_BASE
        self.allocations: dict[int, int] = {}
        self.freed: list[int] = []
        self.realloc_calls: list[tuple[int, int]] = []
        self.malloc_calls: list[int] = []
        self.fail_next_alloc = False
        self.oob_writes: list[int] = []
        self._install_hooks()

    def _alloc(self, size: int) -> int:
        if self.fail_next_alloc or size <= 0 or self.heap_cursor + size > HEAP_BASE + HEAP_SIZE:
            return 0
        ptr = (self.heap_cursor + 15) & ~15
        self.heap_cursor = ptr + size + 64
        self.allocations[ptr] = size
        return ptr

    def _install_hooks(self) -> None:
        # Wire internal cMP4Writer PLTs to their real local implementations in libmmfcore.so!
        local_plts = (
            (0x13DAC, None),     # cMmfDebug::Print -> no-op
            (0x13308, None),     # cMmfDebug ctor -> no-op
            (0x1341C, None),     # cMmfDebug::SetName -> no-op
            (0x13AC4, 0x20290),  # Write32be
            (0x139D4, 0x202CC),  # Write64be
            (0x12BE8, 0x20364),  # WriteTag
            (0x1308C, 0x2023C),  # Write16be
            (0x136BC, 0x20154),  # WriteByte
            (0x12EC4, 0x20348),  # UpdateSize
            (0x13584, 0x22CD4),  # EstimateTrailerSize
            (0x131D0, 0x21428),  # mp4_write_co64
            (0x13A34, 0x213A0),  # mp4_write_stco
            (0x12F90, None),     # mp4_write_stsd (stubbed for fast stbl unit test)
            (0x13740, None),     # mp4_write_stts
            (0x13020, None),     # mp4_write_stsc
            (0x12E94, None),     # mp4_write_stsz
            (0x13D70, None),     # mp4_write_moov (stubbed during Close cleanup test)
        )
        for plt, target in local_plts:
            word_val = 0xE12FFF1E if target is None else (0xEA000000 | (((target - plt - 8) >> 2) & 0xFFFFFF))
            w32(self.mu, plt, word_val)

        def hook(mu: Uc, addr: int, _size: int, _user: object) -> None:
            r0 = mu.reg_read(UC_ARM_REG_R0)
            r1 = mu.reg_read(UC_ARM_REG_R1)
            r2 = mu.reg_read(UC_ARM_REG_R2)

            if addr in (0x13770, 0x13680):  # malloc@plt / operator new[]@plt
                self.malloc_calls.append(r0)
                ptr = self._alloc(r0)
                mu.reg_write(UC_ARM_REG_R0, ptr)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0x13C74:  # realloc@plt
                self.realloc_calls.append((r0, r1))
                assert r0 not in (self.BORROWED_0, self.BORROWED_1), "FATAL: realloc() called on borrowed InfoBuffer!"
                assert r0 in self.allocations, f"FATAL: realloc() called on non-heap pointer {r0:#x}"
                new_ptr = self._alloc(r1)
                if new_ptr:
                    old_sz = self.allocations.pop(r0)
                    copy_len = min(old_sz, r1)
                    # Fast host-side copy in Python for 25 MB buffers!
                    mu.mem_write(new_ptr, bytes(mu.mem_read(r0, copy_len)))
                mu.reg_write(UC_ARM_REG_R0, new_ptr)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr in (0x131F4, 0x12DC8, 0x13980):  # free@plt / operator delete / delete[]
                if r0 != 0:
                    assert r0 not in (self.BORROWED_0, self.BORROWED_1), "FATAL: free() called on borrowed InfoBuffer!"
                    assert r0 in self.allocations, f"FATAL: double-free or invalid free({r0:#x})!"
                    self.allocations.pop(r0)
                    self.freed.append(r0)
                mu.reg_write(UC_ARM_REG_R0, 0)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0x13434:  # memcpy@plt
                mu.mem_write(r0, bytes(mu.mem_read(r1, r2)))
                mu.reg_write(UC_ARM_REG_R0, r0)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0x12F54:  # memset@plt
                mu.mem_write(r0, bytes([r1 & 0xFF]) * r2)
                mu.reg_write(UC_ARM_REG_R0, r0)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0x13938:  # GetBaseTimeScale
                mu.reg_write(UC_ARM_REG_R0, 120000)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            elif addr == 0x13884:  # __aeabi_uldivmod (64-bit unsigned r1:r0 / r3:r2)
                num = ((r1 & 0xFFFFFFFF) << 32) | (r0 & 0xFFFFFFFF)
                den = ((mu.reg_read(UC_ARM_REG_R3) & 0xFFFFFFFF) << 32) | (r2 & 0xFFFFFFFF)
                q, rem = divmod(num, den)
                mu.reg_write(UC_ARM_REG_R0, q & 0xFFFFFFFF)
                mu.reg_write(UC_ARM_REG_R1, (q >> 32) & 0xFFFFFFFF)
                mu.reg_write(UC_ARM_REG_R2, rem & 0xFFFFFFFF)
                mu.reg_write(UC_ARM_REG_R3, (rem >> 32) & 0xFFFFFFFF)
                mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))

        def guard_borrowed_oob(_mu: Uc, _access: int, address: int, size: int, _value: int, _user: object) -> None:
            if self.BORROWED_0 + self.BORROWED_BYTES <= address < self.BORROWED_1:
                self.oob_writes.append(address)
            elif self.BORROWED_1 + self.BORROWED_BYTES <= address < self.BORROWED_0 + 0x03000000:
                self.oob_writes.append(address)

        self.mu.hook_add(UC_HOOK_CODE, hook)
        self.mu.hook_add(UC_HOOK_MEM_WRITE, guard_borrowed_oob, begin=self.BORROWED_0, end=self.BORROWED_0 + 0x03000000 - 1)


def test_mp4writer_transactional_sample_growth_null_safety_and_cleanup(patched_binaries: dict[str, bytes]) -> None:
    h = MmfCoreHarness(patched_binaries["libmmfcore.so"])
    mu = h.mu

    writer = SCRATCH + 0x2000
    vinfo = SCRATCH + 0x3000
    ainfo = SCRATCH + 0x3100
    file_obj = SCRATCH + 0x3200
    file_vtbl = SCRATCH + 0x3300
    stub_ok = SCRATCH + 0x3400

    # Stub iMmfFile virtual methods (Tell -> 0x1000, Seek -> 0, Write -> r2)
    w32(mu, stub_ok + 0, 0xE1A00002)  # mov r0, r2
    w32(mu, stub_ok + 4, 0xE3A01000)  # mov r1, #0
    w32(mu, stub_ok + 8, 0xE12FFF1E)  # bx lr
    for off in (0x0C, 0x10, 0x14):
        w32(mu, file_vtbl + off, stub_ok)
    w32(mu, file_obj, file_vtbl)

    # Construct real cMP4Writer, register 2 borrowed InfoBuffers, and add Video + Audio tracks!
    call_arm(mu, 0x1FF78, writer)
    call_arm(mu, 0x1FCB0, writer, h.BORROWED_0)
    call_arm(mu, 0x1FCB0, writer, h.BORROWED_1)
    w32(mu, writer + 0x270, file_obj)

    mu.mem_write(vinfo, struct.pack("<3If4I", 2, 3840, 2160, 59.94, 0, 0, 0, 0))
    w32(mu, mu.reg_read(UC_ARM_REG_SP) + 0x30 - 0x0C, 0)
    call_arm(mu, 0x1FE10, writer, vinfo, 0, 0)

    mu.mem_write(ainfo, struct.pack("<5I", 1, 2, 16, 48000, 128000))
    call_arm(mu, 0x1FD2C, writer, ainfo, 0, 0)

    video_track = writer + 0x58
    audio_track = writer + 0xD0
    assert r32(mu, writer + 0x248) == 2
    assert r32(mu, video_track + 0x64) == h.BORROWED_0 and r32(mu, video_track + 0x68) == 216_000
    assert r32(mu, audio_track + 0x64) == h.BORROWED_1 and r32(mu, audio_track + 0x68) == 216_000

    # Seed sentinel pattern in sample 0 and sample 215,999 of borrowed video buffer!
    sentinel_first = b"FIRST_SAMPLE_SENTINEL_000000" + bytes(88 - 28)
    sentinel_last = b"LAST__SAMPLE_SENTINEL_215999" + bytes(88 - 28)
    mu.mem_write(h.BORROWED_0, sentinel_first)
    mu.mem_write(h.BORROWED_0 + 215_999 * 88, sentinel_last)

    # 1. Test NULL allocation transactional rollback on sample 216,000 FIRST!
    w32(mu, video_track + 0x2C, 216_000)
    h.fail_next_alloc = True
    mu.reg_write(UC_ARM_REG_R6, writer)
    mu.reg_write(UC_ARM_REG_R7, video_track)
    call_arm(mu, 0x23498, stop=0x236D0)
    assert mu.reg_read(UC_ARM_REG_R0) == 1  # Clean stop status 1
    assert r32(mu, video_track + 0x64) == h.BORROWED_0
    assert r32(mu, video_track + 0x68) == 216_000  # Capacity MUST NOT advance to 217,000 on NULL!
    # Re-trying WriteFrame while allocator still fails must ALSO stop cleanly with ZERO OOB writes!
    mu.reg_write(UC_ARM_REG_R6, writer)
    mu.reg_write(UC_ARM_REG_R7, video_track)
    call_arm(mu, 0x23498, stop=0x236D0)
    assert mu.reg_read(UC_ARM_REG_R0) == 1
    assert not h.oob_writes

    # 2. Allow allocation -> sample 216,000 migrates borrowed -> heap via malloc + memcpy (NOT realloc)!
    h.fail_next_alloc = False
    h.malloc_calls.clear()
    h.realloc_calls.clear()
    mu.reg_write(UC_ARM_REG_R6, writer)
    mu.reg_write(UC_ARM_REG_R7, video_track)
    call_arm(mu, 0x23498, stop=0x23524)
    heap_ptr_1 = r32(mu, video_track + 0x64)
    new_cap_1 = r32(mu, video_track + 0x68)
    assert heap_ptr_1 != h.BORROWED_0 and heap_ptr_1 in h.allocations
    assert new_cap_1 >= 288_000  # Chunked growth (+72,000 samples), not tiny +1,000!
    assert h.realloc_calls == []  # Never passed borrowed_ptr to realloc!
    assert bytes(mu.mem_read(heap_ptr_1, 88)) == sentinel_first
    assert bytes(mu.mem_read(heap_ptr_1 + 215_999 * 88, 88)) == sentinel_last

    # 3. Advance to new_cap_1 -> subsequent growth uses realloc(heap_ptr_1, ...) transactionally!
    w32(mu, video_track + 0x2C, new_cap_1)
    # Test NULL realloc rollback first:
    h.fail_next_alloc = True
    mu.reg_write(UC_ARM_REG_R6, writer)
    mu.reg_write(UC_ARM_REG_R7, video_track)
    call_arm(mu, 0x23498, stop=0x236D0)
    assert mu.reg_read(UC_ARM_REG_R0) == 1
    assert r32(mu, video_track + 0x64) == heap_ptr_1
    assert r32(mu, video_track + 0x68) == new_cap_1

    # Now succeed on second growth:
    h.fail_next_alloc = False
    mu.reg_write(UC_ARM_REG_R6, writer)
    mu.reg_write(UC_ARM_REG_R7, video_track)
    call_arm(mu, 0x23498, stop=0x23524)
    heap_ptr_2 = r32(mu, video_track + 0x64)
    new_cap_2 = r32(mu, video_track + 0x68)
    assert heap_ptr_2 in h.allocations and new_cap_2 >= new_cap_1 + 72_000
    assert len(h.realloc_calls) >= 1 and h.realloc_calls[-1][0] == heap_ptr_1
    assert bytes(mu.mem_read(heap_ptr_2 + 215_999 * 88, 88)) == sentinel_last

    # 4. Close() frees ONLY heap-owned video_track buffer, leaves borrowed audio_track untouched,
    #    and subsequent ~cMP4Writer() does NOT double-free!
    w32(mu, 0x51AA0, 0)  # global mode flag = 0 (direct file write)
    call_arm(mu, 0x239C4, writer)
    assert heap_ptr_2 in h.freed
    assert h.BORROWED_0 not in h.freed and h.BORROWED_1 not in h.freed
    assert r32(mu, video_track + 0x64) == h.BORROWED_0
    assert r32(mu, video_track + 0x68) == 216_000
    # Destructor after Close(): zero double-free!
    call_arm(mu, 0x24260, writer)

    # 5. Abort path: grow audio_track to heap, then call ~cMP4Writer() WITHOUT Close() -> still freed!
    w32(mu, audio_track + 0x2C, 216_000)
    mu.reg_write(UC_ARM_REG_R6, writer)
    mu.reg_write(UC_ARM_REG_R7, audio_track)
    call_arm(mu, 0x23498, stop=0x23524)
    audio_heap = r32(mu, audio_track + 0x64)
    assert audio_heap in h.allocations
    call_arm(mu, 0x24260, writer)
    assert audio_heap in h.freed
    assert not h.allocations  # Zero memory leaks!


def test_mp4writer_co64_unsigned_duration_and_card_full_reserve(patched_binaries: dict[str, bytes]) -> None:
    h = MmfCoreHarness(patched_binaries["libmmfcore.so"])
    mu = h.mu
    writer = SCRATCH + 0x5000
    out_buf = SCRATCH + 0x6000
    call_arm(mu, 0x1FF78, writer)
    track = writer + 0x58
    w32(mu, writer + 0x248, 1)

    # 1. Unsigned 32-bit duration > INT32_MAX (25,000 s = 3,000,000,000 ticks at 120,000 Hz, ~6h56m)
    ticks_6h56m = 3_000_000_000  # 0xB2D05E00 (> 0x7FFFFFFF!)
    w32(mu, track + 0x00, 2)             # video track
    w32(mu, track + 0x2C, 10)            # sample_count > 0
    w32(mu, track + 0x30, 120_000)       # timescale
    mu.mem_write(track + 0x38, struct.pack("<Q", ticks_6h56m))
    w32(mu, track + 0x58, 1)             # track_id

    w32(mu, writer + 0x274, out_buf)
    w32(mu, writer + 0x278, 4096)
    w32(mu, writer + 0x27C, 0)
    call_arm(mu, 0x2038C, writer)        # mp4_write_mvhd
    call_arm(mu, 0x2054C, writer, track) # mp4_write_tkhd
    call_arm(mu, 0x20798, writer, track) # mp4_write_mdhd
    atoms = bytes(mu.mem_read(out_buf, r32(mu, writer + 0x27C)))
    assert atoms.count(struct.pack(">I", ticks_6h56m)) == 3

    # 2. >4 GiB sample offset (5 GiB = 0x1_4000_0000) -> mp4_write_stbl emits co64 (64-bit)!
    samples = h.BORROWED_0
    w32(mu, track + 0x2C, 1)
    w32(mu, track + 0x40, 1)  # chunk count = 1
    w32(mu, track + 0x64, samples)
    mu.mem_write(samples + 8, struct.pack("<Q", 0x140000000))
    w32(mu, samples + 0x10, 1)  # chunk start flag = 1
    w32(mu, writer + 0x27C, 0)
    call_arm(mu, 0x228BC, writer, track)  # mp4_write_stbl
    stbl = bytes(mu.mem_read(out_buf, r32(mu, writer + 0x27C)))
    assert b"co64" in stbl and struct.pack(">Q", 0x140000000) in stbl

    # 3. EstimateTrailerSize scales by 100 bytes/sample for card-full finalization reserve!
    w32(mu, track + 0x2C, 500_000)
    reserve = call_arm(mu, 0x22CD4, writer)
    assert reserve >= 50_000_000


# ============================================================================
# 6. Modular Reversibility & Deterministic Identity Proof
# ============================================================================

def test_patch_builders_are_deterministic_and_reversible(stock_binaries: dict[str, bytes]) -> None:
    builder_path = ROOT / "build_video_controls.py"
    assert builder_path.is_file(), "build_video_controls.py not yet implemented"
    spec = importlib.util.spec_from_file_location("build_video_controls", builder_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    for key, patch_fn, unpatch_fn in (
        ("rtos", mod.patch_rtos, mod.unpatch_rtos),
        ("libuser-spec.so", mod.patch_user_spec, mod.unpatch_user_spec),
        ("di-camera-app", mod.patch_app, mod.unpatch_app),
        ("libmmfcore.so", mod.patch_mmfcore, mod.unpatch_mmfcore),
    ):
        original = stock_binaries[key]
        patched_a, meta_a = patch_fn(original)
        patched_b, _ = patch_fn(original)
        assert patched_a == patched_b, f"Non-deterministic build for {key}"
        assert patched_a != original
        assert meta_a["patched_sha256"] == hashlib.sha256(patched_a).hexdigest()
        restored = unpatch_fn(patched_a)
        assert restored == original, f"unpatch({key}) did not restore exact bit-identical input!"
