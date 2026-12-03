"""Bounded read-only probes of the shipped NX1 1.42 AE, UI, and writer code."""

import hashlib
import json
import struct
from pathlib import Path

from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, Uc
from unicorn.arm_const import (
    UC_ARM_REG_CPSR, UC_ARM_REG_IP, UC_ARM_REG_LR, UC_ARM_REG_PC,
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
    UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
    UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_SP,
)

ROOT = Path(__file__).resolve().parent
RELEASE = "54579032f71d8fbbcbd9c19b2542ccd2c91faa38caa50d5b1e7f10e0a627a4fd"
RTOS = "13417b632fcf9ca077522cc7b460603d97df94db4908a8e32837e663183d6bd1"
USERLAND = {
    "di-camera-app": "1a432f3a420b9b8b91f01d731b4a7b567275c5bdb3a11e2d4ea6c43e18fc988d",
    "libmmfcore.so": "1004acf4a36599efc2a8d7f886a951907811e17213d6274a32f4cadca8ef59de",
}
SCRATCH = 0x71000000
RETURN = SCRATCH + 0x100
R0, R1, R2, R3, R4, R5, R6, R7, R8, R9, SL, IP = (
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
    UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
    UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_IP,
)


def pinned(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"Unrecognized release bytes: {path}")
    return data


def arm(data):
    m = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    if data[:6] == b"\x7fELF\x01\x01":
        phoff, = struct.unpack_from("<I", data, 28)
        stride, count = struct.unpack_from("<HH", data, 42)
        spans = []
        for i in range(count):
            kind, offset, addr, _, size, memsz, _, _ = struct.unpack_from(
                "<8I", data, phoff + i * stride
            )
            if kind == 1:
                spans.append((addr, memsz, data[offset:offset + size]))
        low = min(a for a, _, _ in spans) & ~4095
        high = (max(a + n for a, n, _ in spans) + 4095) & ~4095
        m.mem_map(low, high - low)
        for addr, _, chunk in spans:
            m.mem_write(addr, chunk)
    else:
        m.mem_map(0x80000000, (len(data) + 4095) & ~4095)
        m.mem_write(0x80000000, data)
    m.mem_map(SCRATCH, 0x10000)
    m.reg_write(UC_ARM_REG_CPSR, 0x13)
    m.reg_write(UC_ARM_REG_SP, SCRATCH + 0x8000)
    m.reg_write(UC_ARM_REG_LR, RETURN)
    return m


def regs(m, values):
    for r, v in values.items():
        m.reg_write(r, v)


def write32(m, a, n):
    m.mem_write(a, struct.pack("<I", n))


def read32(m, a):
    return struct.unpack("<I", m.mem_read(a, 4))[0]


def run(m, start, end=RETURN, count=2000):
    m.emu_start(start, end, count=count)
    assert m.reg_read(UC_ARM_REG_PC) == end, hex(m.reg_read(UC_ARM_REG_PC))


def probe_movie_ae(rtos):
    m = arm(rtos)
    measured = {}
    iq = SCRATCH + 0x200
    for speed in (800, 1000, 1250, 1600, 2000, 2500, 3200, 4000, 5000,
                  6400, 8000, 10000, 12800, 16000, 20000, 25600):
        write32(m, iq + 0x100, speed)  # Auto ISO max; selector 2 reads this IQ field.
        regs(m, {R0: iq, R1: 2, UC_ARM_REG_LR: RETURN})
        run(m, 0x802C3814)
        measured[speed] = m.reg_read(R0)
    assert measured[800] == 0x80 and measured[6400] == 0xB0 and measured[25600] == 0xCE

    p, owner = SCRATCH + 0x1000, SCRATCH + 0x4000
    regs(m, {R4: p, R9: owner, IP: 0, R1: 0})
    run(m, 0x802D5BDC, 0x802D5C14)
    rows = {
        "program_limits": struct.unpack("<3H", m.mem_read(p + 0x1E, 6)),
        "owner_limits": struct.unpack("<3H", m.mem_read(owner + 0x8E8, 6)),
    }
    assert all(v == (176, 176, 176) for v in rows.values())
    regs(m, {R4: owner, R5: p})
    run(m, 0x802E05E8, 0x802E05BC)
    solver_max, = struct.unpack("<H", m.mem_read(owner + 0xFAE, 2))
    assert solver_max == 176

    # Exercise the branch after cap initialization as well. This is a
    # characterization of the shipped selector, not a proposed cap patch.
    cases = []
    for selector, initialized_limit, selected_sv, expected in (
        (4, 206, 144, 206), (5, 206, 144, 144), (5, 128, 144, 128),
    ):
        m.mem_write(p + 0x3A, struct.pack("<H", selector))
        m.mem_write(p + 0x1A, struct.pack("<H", selected_sv))
        m.mem_write(owner + 0xFAE, struct.pack("<H", initialized_limit))
        sp = SCRATCH + 0x8000
        m.mem_write(sp, struct.pack("<4I", 0, owner, p, RETURN))
        regs(m, {R4: owner, R5: p, UC_ARM_REG_SP: sp})
        run(m, 0x802E05BC)
        actual, = struct.unpack("<H", m.mem_read(owner + 0xFAE, 2))
        assert actual == expected
        cases.append(dict(selector=selector, initialized_limit=initialized_limit,
                          selected_sv=selected_sv, limit_after_selection=actual))
    return {"input_iso_to_native_sv_q4": measured, **rows, "secondary_solver_sv_q4": solver_max,
            "secondary_solver_selection": cases}


def probe_movie_menu_slots(app):
    m = arm(app)
    dispatch = {
        "enable": (0x2D086C, 0x2D3080),
        "pure_enable": (0x2D36DC, 0x2D40E8),
        "set": (0x2D4688, 0x2D5038),
        "default": (0x2D55FC, 0x2D5704),
        "change_notification": (0x2D933C, 0x2D9C78),
    }
    for addr, target in dispatch.values():
        assert read32(m, addr) == target
    return {"key": "0x22a", "shipped_default_targets": {
        name: {"slot": hex(addr), "target": hex(target)}
        for name, (addr, target) in dispatch.items()
    }}


def probe_time_ui(app, pref, per_file_seconds):
    m = arm(app)
    calls = {}
    regs(m, {R4: 5780, R7: per_file_seconds, R8: 67108864, R9: 1})

    def services(mu, address, _size, _user):
        if address not in (0x22596C, 0x225AD0, 0x1FDFD8, 0xDBF2C, 0xDD810,
                           0xDBAC4, 0xDC778):
            return
        a, b, c = (mu.reg_read(r) for r in (R0, R1, R2))
        if address == 0x22596C:
            assert a == 0x9CF
            mu.reg_write(R0, pref)
        elif address == 0x225AD0:
            calls[f"UI_{a:#x}"] = b
        elif address == 0x1FDFD8:
            calls["native_size_kib"] = a
            calls["native_time_seconds"] = b
        elif address == 0xDBF2C:
            mu.mem_write(a, bytes([b & 255]) * c)
        elif address == 0xDD810:
            mu.mem_write(a, b"fixture\n\0")
            mu.reg_write(R0, 8)
        elif address == 0xDBAC4:
            length = bytes(mu.mem_read(a, 256)).index(0)
            mu.reg_write(R0, length)
        mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))

    m.hook_add(UC_HOOK_CODE, services)
    run(m, 0x1140B8, 0x1141C0)
    assert calls["UI_0x258"] == 5780
    assert calls["native_size_kib"] == 67108864
    expected = 0x7FFFFFFF if pref else min(1799, per_file_seconds)
    assert calls["UI_0x259"] == calls["native_time_seconds"] == expected
    return dict(preference=pref, per_file_input_seconds=per_file_seconds, **calls)


def probe_mp4_samples(core):
    m = arm(core)
    writer, video, audio = (SCRATCH + off for off in (0x400, 0x1000, 0x1400))
    slots = [0x72000000, 0x74000000]
    for i, pointer in enumerate(slots):
        write32(m, writer + 0x238 + i * 4, pointer)
    regs(m, {R4: writer, R5: video, R2: 0x8E, UC_ARM_REG_CPSR: 0x40000013})
    run(m, 0x1FEE8, 0x1FF00)
    regs(m, {R4: audio, R5: writer, R8: 1})
    run(m, 0x1FDEC, 0x1FE08)

    facts = {}
    for name, track, borrowed in zip(("video", "audio"), (video, audio), slots):
        cap = read32(m, track + 0x68)
        assert cap == 216_000 and read32(m, track + 0x64) == borrowed
        regs(m, {R6: writer, R7: track})
        write32(m, track + 0x2C, cap - 1)
        run(m, 0x23498, 0x234AC)
        assert m.reg_read(R8) == borrowed
        write32(m, track + 0x2C, cap)
        run(m, 0x23498, 0x13C74)
        result = {
            "initial_sample_count_limit": cap,
            "bytes_per_sample": 88,
            "passes_initial_buffer_to_realloc": m.reg_read(R0) == borrowed,
            "requested_bytes": m.reg_read(R1),
            "commits_higher_capacity_before_allocation": read32(m, track + 0x68),
        }
        assert result["passes_initial_buffer_to_realloc"]
        assert result["requested_bytes"] == 19_096_000
        assert result["commits_higher_capacity_before_allocation"] == 217_000
        # Return NULL from the allocator in the emulator. Do not run any
        # store beyond the known buffer; test the writer's next decision.
        regs(m, {R0: 0})
        run(m, 0x2377C, 0x236D0)
        assert m.reg_read(R0) == 1
        assert read32(m, track + 0x64) == borrowed
        assert read32(m, track + 0x68) == 217_000
        run(m, 0x23498, 0x234AC)
        assert m.reg_read(R8) == borrowed
        result.update(null_allocation_status=1, stale_capacity_allows_next_write=True)
        facts[name] = result
    return facts


def probe_mp4_color(core):
    m = arm(core)
    # Resolve local writer calls in the fixture (no ARM dynamic loader).
    for plt, target in ((0x13DAC, None), (0x13AC4, 0x20290), (0x12BE8, 0x20364),
                        (0x1308C, 0x2023C), (0x136BC, 0x20154), (0x12EC4, 0x20348)):
        word = 0xE12FFF1E if target is None else 0xEA000000 | ((target - plt - 8) >> 2 & 0xFFFFFF)
        write32(m, plt, word)

    writer, track, output = (SCRATCH + off for off in (0x400, 0x1000, 0x2000))
    write32(m, writer + 0x274, output)
    write32(m, writer + 0x278, 256)
    tags = {}
    for selector, matrix in ((0, 1), (1, 7), (2, 6), (3, 1)):
        write32(m, writer + 0x27C, 0)
        write32(m, track + 0x20, selector)
        regs(m, {R0: writer, R1: track, UC_ARM_REG_LR: RETURN})
        run(m, 0x22484)
        raw = bytes(m.mem_read(output, read32(m, writer + 0x27C)))
        assert raw == struct.pack(">I4s4s3HB", 19, b"colr", b"nclc", 1, 1, matrix, 0)
        tags[selector] = raw.hex()
    return {"writer": "cMP4Writer::mp4_write_colr", "entry": "0x22484", "atoms_hex": tags,
            "hevc_configuration_writer": "0x20b20 copies prebuilt hvcC from the track"}


def main():
    extracted = ROOT / "evidence" / "shipped-54579032"
    rtos = pinned(
        ROOT.parent / "nx1-slog-caf-physical-iso-142-20261118" / "build" / "rtos-full-comp.bin",
        RTOS,
    )
    app, core = (pinned(extracted / name, digest) for name, digest in USERLAND.items())
    result = {
        "release_sha256": RELEASE,
        "execution_scope": "A32 emulation with I/O fixtures; no firmware or SD writes",
        "movie_ae": probe_movie_ae(rtos),
        "movie_menu_slots": probe_movie_menu_slots(app),
        "duration": [probe_time_ui(app, pref, secs) for pref in (0, 1)
                     for secs in (0, 900, 5400)],
        "mp4_boundary": probe_mp4_samples(core),
        "mp4_color": probe_mp4_color(core),
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
