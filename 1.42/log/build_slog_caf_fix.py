"""Build the S-Log Movie AF overlay with ISO- and luminance-dependent coring."""
import hashlib
import json
import os
import struct
import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent
BUILD = ROOT / "build"
INPUT = ROOT.parent / "nx1-caf-hw-r5-142-20261118" / "build" / "caf-hardware-rtos.bin"
INPUT_SHA = "68ae79e0cee47e280a94bdfa17f8badf4c175c16bf580d46441d07528cfae60c"
BASE, CAVE, LIMIT = 0x80000000, 0x8000D000, 0x8000D300
EXT_CAVE, EXT_LIMIT = 0x8000A400, 0x8000AFB0
SITES = (
    (0x8000B54C, "4c319fe5", False, "slog_paf_apply_table"),
    (0x8000B6E4, "2f402de9", False, "slog_paf_kfd_hook"),
    (0x8000B238, "9cac0eea", False, "slog_coring_fix"),
    (0x8000B23C, "0c50a0e3", False, "slog_caf_rec_fix"),
    (0x8000F4B8, "080050e1", False, "slog_paf_floor_cmp"),
    (0x8035850C, "810406eb", True,  "slog_paf_cval_floor_hook"),
    (0x8036A9C8, "33ff2fe1", True,  "slog_climb_fail_hook"),
    (0x8036B3F0, "02f1ffeb", True,  "slog_roughscan_wobble_hook"),
    (0x8036CB70, "060057e1", False, "slog_obs_ymax_spike_hook"),
    (0x803BD998, "3800c4e5", False, "slog_peakcheck_recovery_hook"),
)

# Exact word patches (va, expected_le_hex, new_le_hex, purpose)
WORD_PATCHES = (
    # SetKnee uses Q8 slopes plus intercepts, not the ordinate at each pivot.
    # Keep X, slopes, and the 4094 plateau; join the seven segments continuously.
    (0x8000B1E0, "00020000", "00000000", "S-Log CAF Knee intercept 1"),
    (0x8000B1E4, "ff030000", "00000000", "S-Log CAF Knee intercept 2"),
    (0x8000B1E8, "fe070000", "fe030000", "S-Log CAF Knee intercept 3"),
    (0x8000B1EC, "fe0b0000", "fe070000", "S-Log CAF Knee intercept 4"),
    (0x8000B1F0, "fe0d0000", "fe0a0000", "S-Log CAF Knee intercept 5"),
    # 1. Convert Display AF_ISO -> physical ISO (>>3) ONLY inside SetCoring (0x8000b21c)
    (0x8000B21C, "00f020e3", "a111a0e1", "SetCoring: lsr r1, r1, #3 (Display ISO -> physical sensor ISO)"),
    # 2. Keep AF_ISO (0x20007) at true Display ISO across all 26 software AF consumers & fix AF_Lv (+10 instead of +48)
    (0x8000B7E0, "30408402", "0a408402", "diag_ae_lv_hook: addeq r4, r4, #10 (match measured solver_lv delta)"),
    (0x8000B824, "30208202", "0a208202", "diag_af_param_set_hook: addeq r2, r2, #10 on 0x20002 (AF_Lv)"),
    (0x8000B82C, "a221a0e1", "00f020e3", "diag_af_param_set_hook: nop (keep 0x20007 at true Display ISO)"),
    (0x8000B830, "640052e3", "00f020e3", "diag_af_param_set_hook: nop"),
    (0x8000B834, "6420a033", "00f020e3", "diag_af_param_set_hook: nop"),
    # 3. Restore AEisConverging (0x803681a4) & dark ISO-6400 gates (0x80337b48/84) to stock Display-ISO domain
    (0x803681A4, "a58df2eb", "1c8ffdeb", "AEisConverging: stock bl 0x802cbe1c matching Display AF_ISO"),
    (0x80337B48, "eb51f3ea", "190c58e3", "0x80337b48: stock cmp r8, #6400"),
    (0x80337B84, "de51f3ea", "190c58e3", "0x80337b84: stock cmp r8, #6400"),
    # 4. PAF hardware correlation thresholds: 1/24x (passes -3 EV defocused phase correlation while rejecting 1-LSB noise)
    (0x8000B59C, "01000200", "02000400", "PAF 0x5114: 4|2 (1/24x of 100|10)"),
    (0x8000B5A8, "05000100", "0c000400", "PAF 0x512c: 4|12 (1/24x of 80|300)"),
    (0x8000B5B4, "20000d00", "55002000", "PAF 0x5130: 32|85 (1/24x of 800|2048)"),
    (0x8000B5C0, "02001000", "04002a00", "PAF 0x513c: 42|4 (1/24x of 1000|100)"),
    (0x8000B5CC, "01000100", "01000300", "PAF 0x514c: 3|1 (1/24x of 70|1)"),
    (0x8000B5D8, "01000b00", "01001d00", "PAF 0x5150: 29|1 (1/24x of 700|1)"),
    (0x8000B5E4, "01000100", "03000200", "PAF 0x5160: 2|3 (1/24x of 50|75)"),
    (0x8000B5F0, "04000000", "0a000000", "PAF 0x5164: 10 (1/24x of 256)"),
    # 5. Keep r8 == 999 (>998 invalid-ratio sentinel!) ALWAYS (Kfd/DMA0 handled by slog_paf_kfd_hook)
    (0x8000B6D8, "f4810003", "e7830003", "diag_paf_floor_hook: movweq r8, #999 (preserve >998 sentinel!)"),
)


def _wsl_path(p: Path) -> str:
    s = str(p.resolve())
    return f"/mnt/{s[0].lower()}{s[2:].replace(chr(92), '/')}"


def _run_arm_tool(args: list[str]) -> bytes:
    cmd = ["wsl", "-d", "Ubuntu-24.04", "--exec", *args] if os.name == "nt" else args
    return subprocess.check_output(cmd)


def apply_slog_af_overlay(base_image: bytes | bytearray) -> tuple[bytearray, dict]:
    image = bytearray(base_image)
    if len(image) != 11751744:
        raise ValueError("Unexpected RTOS image size")
    if any(image[CAVE - BASE:LIMIT - BASE]):
        raise ValueError("Proposed code cave 0x8000D000..0x8000D300 is not empty")
    if any(image[EXT_CAVE - BASE:EXT_LIMIT - BASE]):
        raise ValueError(f"Proposed extension code cave {EXT_CAVE:#x}..{EXT_LIMIT:#x} is not empty")
    for site, preimage, _, _ in SITES:
        if image[site - BASE:site - BASE + 4] != bytes.fromhex(preimage):
            raise ValueError(f"Preimage mismatch at {site:#x}: {image[site-BASE:site-BASE+4].hex()}")
    for va, old_hex, _, purpose in WORD_PATCHES:
        cur = image[va - BASE:va - BASE + 4]
        if cur != bytes.fromhex(old_hex):
            raise ValueError(f"Preimage mismatch at {va:#x} ({purpose}): {cur.hex()} != {old_hex}")

    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD) as d:
        dp = Path(d)
        obj, peak_obj, elf, binary, ext_binary = (
            dp / f"slog_caf_fix.{ext}" for ext in ("o", "peak.o", "elf", "bin", "ext.bin")
        )
        _run_arm_tool(["arm-linux-gnueabihf-as", "-march=armv7-a", _wsl_path(ROOT / "slog_caf_fix.S"), "-o", _wsl_path(obj)])
        _run_arm_tool([
            "arm-linux-gnueabihf-gcc", "-march=armv7-a", "-mthumb", "-mfloat-abi=soft",
            "-Os", "-ffreestanding", "-fno-pic", "-fno-pie", "-fno-stack-protector",
            "-fno-unwind-tables", "-fno-asynchronous-unwind-tables", "-Wall", "-Wextra", "-Werror",
            "-c", _wsl_path(ROOT / "peak_recovery.c"), "-o", _wsl_path(peak_obj),
        ])
        _run_arm_tool([
            "arm-linux-gnueabihf-ld", f"-Ttext={CAVE:#x}", f"--section-start=.ext.peak={EXT_CAVE:#x}",
            "-e", "slog_coring_fix", _wsl_path(obj), _wsl_path(peak_obj), "-o", _wsl_path(elf),
        ])
        _run_arm_tool(["arm-linux-gnueabihf-objcopy", "-O", "binary", "--only-section=.text", _wsl_path(elf), _wsl_path(binary)])
        _run_arm_tool(["arm-linux-gnueabihf-objcopy", "-O", "binary", "--only-section=.ext.peak", _wsl_path(elf), _wsl_path(ext_binary)])
        code = binary.read_bytes()
        ext_code = ext_binary.read_bytes()
        nm_out = _run_arm_tool(["arm-linux-gnueabihf-nm", "-n", _wsl_path(elf)]).decode("utf-8")
        symbols = {name: int(addr, 16) for addr, _, name in (s.split() for s in nm_out.splitlines())}
        end = CAVE + len(code)
        ext_end = EXT_CAVE + len(ext_code)
        if (symbols["slog_coring_fix"], symbols["slog_caf_fix_end"]) != (CAVE, end) or not code or end > LIMIT:
            raise ValueError(f"Assembled .text helper escaped its verified range: {end:#x} > {LIMIT:#x}")
        if symbols["slog_paf_apply_table"] != EXT_CAVE or not ext_code or ext_end > EXT_LIMIT:
            raise ValueError(f"Assembled recovery helper escaped its verified range: {ext_end:#x} > {EXT_LIMIT:#x}")
        if any(symbols[x] != symbols["_end"] for x in ("__bss_start", "__bss_end__") if x in symbols):
            raise ValueError("Recovery helper must not allocate writable globals")
        for site, _, link, sym in SITES:
            target = symbols[sym]
            delta = target - site - 8
            in_main = CAVE <= target < end
            in_ext = EXT_CAVE <= target < ext_end
            if not (in_main or in_ext) or delta % 4 or not -(1 << 25) <= delta < (1 << 25):
                raise ValueError(f"Branch target out of range for {site:#x} -> {target:#x}")
            opcode = 0xEB000000 if link else 0xEA000000
            struct.pack_into("<I", image, site - BASE, opcode | ((delta >> 2) & 0xFFFFFF))
        (BUILD / "slog-caf-fix.dis").write_bytes(_run_arm_tool(["arm-linux-gnueabihf-objdump", "-dr", _wsl_path(elf)]))

    for va, _, new_hex, _ in WORD_PATCHES:
        image[va - BASE:va - BASE + 4] = bytes.fromhex(new_hex)
    image[CAVE - BASE:end - BASE] = code
    image[EXT_CAVE - BASE:ext_end - BASE] = ext_code
    report = {
        "source_rtos_sha256": hashlib.sha256(base_image).hexdigest(),
        "rtos_sha256": hashlib.sha256(image).hexdigest(),
        "hook_sites": [hex(s) for s, _, _, _ in SITES],
        "word_patch_sites": [hex(va) for va, _, _, _ in WORD_PATCHES],
        "helper_range": [hex(CAVE), hex(end)],
        "ext_helper_range": [hex(EXT_CAVE), hex(ext_end)],
        "af_domain_policy": "0x20007 retains Display ISO and the native software HPF/scan tables; 0x20002 AF_Lv +10",
        "coring_policy": "R17 C1/C2 and medium/bright C3 retained; ultra-dark <=6400 C3 restored to the R16 value 48; >6400 physical-ISO 1x bank unchanged",
        "climb_policy": "Native instance size, sample timing, step size and decision thresholds; retain S-Log fallback on Climb rc=4",
        "peakcheck_policy": "Native decision and R18 single-pass recovery first; two-pass fallback at ISO <=6400 (including near-start Pass 1) requires contiguous opposing passes with overlapping IIR peak bands before native fine confirmation",
        "roughscan_wobble_policy": "Skip 31/62-frame micro-wobble in Movie S-Log2/3 when center roi0_iir1 == 0 or AF_Lv <= 63",
        "observation_policy": "Scale Observation YMAX-YMIN floor to match 16x S-Log Ymax/Ymin domain (1600 bright, 2400 dark Ylevel <= 131072) across ROI 1 and ROI 2 checks",
        "knee_policy": "Correct S-Log only to continuous Q8 affine segments; X, slopes and top plateau are unchanged",
        "caf_rec_policy": "Ylevel 16x (<=0x1fffffff), FIR/IIR1/IIR2 12x (<=0x01ffffff), Ymax/Ymin 16x (<=4095)",
        "paf_policy": "Central Movie S-Log2/3 at ISO 800..1600 uses symmetric 1/64x values across all 8 correlation/noise registers and DMA1 Kfd<=650; ISO >1600 keeps 1/24x and Kfd<=350; DMA0 max>=8192 enforced unconditionally; PAF contrast_val floored at 1 in Movie S-Log2/3",
        "camera_qualified": False,
    }
    return image, report


def main():
    raw = INPUT.read_bytes()
    if hashlib.sha256(raw).hexdigest() != INPUT_SHA:
        raise ValueError("R5 input identity mismatch")
    image, report = apply_slog_af_overlay(raw)
    (BUILD / "caf-slog-fix-rtos.bin").write_bytes(image)
    (BUILD / "build-proof.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(report["rtos_sha256"])


if __name__ == "__main__":
    main()
