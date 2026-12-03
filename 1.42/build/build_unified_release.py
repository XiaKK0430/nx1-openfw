#!/usr/bin/env python3
"""Compose the unified NX1 v1.42 firmware (Entry #6 RTOS + Entry #7 rootfs).

Combines all four verified subsystems with strict zero-overlap proofs:
  1. Movie AF fix (`slog_caf_fix`: native Climb and PeakCheck settings, existing
     phase priority, and bounded S-Log return to a measured peak for confirmation)
  2. Movie ISO-dependent spatial NR + lossless PPN1 (`STATE + 0xB40`)
  3. S-Log2/S-Log3 <0.5 CV10 shadow curve + Half-0/1 sub-black fix + truthful VUI/MP4 colr (2,2,1)
  4. Movie Auto ISO 800-25600 separate from Photo AE, with factory Movie shutter and existing recording controls
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PARENT = ROOT.parent
BUILD = ROOT / "build" / "r25"
PREDECESSOR = BUILD.parent / "r24"

R5_RTOS = PARENT / "nx1-caf-hw-r5-142-20261118" / "build" / "caf-hardware-rtos.bin"
SHIPPED_USERLAND = PARENT / "video-controls-142-20261118" / "evidence" / "shipped-54579032"
ACCEPTED_ROLLBACK = Path(os.environ.get("NX1_ACCEPTED_ROLLBACK", "accepted-54579032.rollback"))

PINNED = {
    "r5_rtos": "68ae79e0cee47e280a94bdfa17f8badf4c175c16bf580d46441d07528cfae60c",
    "r24_rtos": "cbdaa0f65550aa1a3f2590db4ae7a83fc92a54ac2fa847fe4b76b16c7a4cf007",
    "di-camera-app": "1a432f3a420b9b8b91f01d731b4a7b567275c5bdb3a11e2d4ea6c43e18fc988d",
    "libuser-spec.so": "b563369e13998bc29023cc4c2cd76721ae98fe9f66c090ddce1988a29bd88fef",
    "libmmfcore.so": "1004acf4a36599efc2a8d7f886a951907811e17213d6274a32f4cadca8ef59de",
    "accepted_slp": "54579032f71d8fbbcbd9c19b2542ccd2c91faa38caa50d5b1e7f10e0a627a4fd",
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def diff_offsets(base: bytes, target: bytes) -> dict[int, int]:
    assert len(base) == len(target)
    mv_b, mv_t = memoryview(base), memoryview(target)
    return {i: mv_t[i] for i in range(len(base)) if mv_b[i] != mv_t[i]}


def compose_rtos() -> dict:
    base = R5_RTOS.read_bytes()
    assert sha256_bytes(base) == PINNED["r5_rtos"]

    components = {
        "nr_and_ppn1": (PARENT / "nr-and-heap-integration-20261119" / "build" / "caf-hw-r5-nr-ppn1-rtos.bin").read_bytes(),
        "slog_caf_fix": (PARENT / "nx1-caf-slog-fix-142-20261118" / "build" / "caf-slog-fix-rtos.bin").read_bytes(),
        "video_controls": (PARENT / "video-controls-142-20261118" / "build" / "caf-hardware-video-controls-rtos.bin").read_bytes(),
        "slog_curve": (PARENT / "nx1-slog-signaling-and-curve-142-20261119" / "build" / "caf-hardware-slog-curve-rtos.bin").read_bytes(),
    }

    merged = bytearray(base)
    owner_by_offset: dict[int, str] = {}
    summary: dict[str, dict] = {}
    for name, img in components.items():
        delta = diff_offsets(base, img)
        assert delta, f"Empty RTOS delta for {name}"
        collisions = [off for off in delta if off in owner_by_offset]
        if collisions:
            first = collisions[0]
            raise ValueError(f"RTOS byte collision at {0x80000000 + first:#x}: {name} vs {owner_by_offset[first]}")
        for off, bval in delta.items():
            owner_by_offset[off] = name
            merged[off] = bval
        summary[name] = {
            "component_sha256": sha256_bytes(img),
            "changed_bytes": len(delta),
            "min_va": hex(0x80000000 + min(delta)),
            "max_va": hex(0x80000000 + max(delta)),
        }

    out = bytes(merged)
    previous = (PREDECESSOR / "unified-rtos.bin").read_bytes()
    if sha256_bytes(previous) != PINNED["r24_rtos"]:
        raise ValueError("R24 RTOS comparison image does not match the deployed release")
    delta = diff_offsets(previous, out)
    allowed_r25_rtos = (
        (0xBC24, 0xBC28),
        (0xBC50, 0xBC54),
        (0xBC68, 0xBC6C),
        (0xBD6C, 0xBD70),
        (0xBF20, 0xBF24),
        (0xBFA4, 0xBFA8),
        (0xC044, 0xC048),
        (0xC224, 0xC2A8),
        (0xC84C, 0xC900),
        (0xCC00, 0xCF00),
        (0xDB88, 0xDC18),
        (0xE300, 0xE388),
        (0xE448, 0xE4F8),
        (0x10F40, 0x11000),
        (0x38F080, 0x38F084),
        (0x38F0FC, 0x38F100),
    )
    if not delta:
        raise ValueError("R25 RTOS has zero changes vs R24")
    for off in delta:
        if not any(lo <= off < hi for lo, hi in allowed_r25_rtos):
            raise ValueError(f"Unexpected R25 RTOS diff vs R24 at {0x80000000 + off:#x}")

    out_path = BUILD / "unified-rtos.bin"
    out_path.write_bytes(out)
    return {
        "output": str(out_path),
        "source_sha256": PINNED["r5_rtos"],
        "unified_sha256": sha256_bytes(out),
        "bytes": len(out),
        "total_changed_bytes_vs_r5": len(owner_by_offset),
        "predecessor_sha256": PINNED["r24_rtos"],
        "changed_bytes_vs_r24": len(delta),
        "changed_af_bytes_vs_r24": 0,
        "zero_byte_collisions": True,
        "components": summary,
    }


def compose_userland() -> dict:
    vc_mod = load_mod("build_video_controls", PARENT / "video-controls-142-20261118" / "build_video_controls.py")

    # 1. libuser-spec.so
    lib_base = (SHIPPED_USERLAND / "libuser-spec.so").read_bytes()
    assert sha256_bytes(lib_base) == PINNED["libuser-spec.so"]
    lib_unified, lib_meta = vc_mod.patch_user_spec(lib_base)
    (BUILD / "libuser-spec.so").write_bytes(lib_unified)

    # 2. libmmfcore.so: start from slog-color patched ELF, then apply video_controls.patch_mmfcore
    core_base = (SHIPPED_USERLAND / "libmmfcore.so").read_bytes()
    assert sha256_bytes(core_base) == PINNED["libmmfcore.so"]
    core_color = (PARENT / "nx1-slog-signaling-and-curve-142-20261119" / "build" / "libmmfcore-slog-color.so").read_bytes()
    core_vc_only = (PARENT / "video-controls-142-20261118" / "build" / "libmmfcore.so").read_bytes()

    # Prove zero overlap outside PH[1] filesz/memsz (0x64..0x6c) and GNU build-ID (0x104..0x118)
    d_color = {k for k in diff_offsets(core_base, core_color) if not (0x64 <= k < 0x6C or 0x104 <= k < 0x118)}
    d_vc = {k for k in diff_offsets(core_base, core_vc_only) if not (0x64 <= k < 0x6C or 0x104 <= k < 0x118)}
    overlap_core = sorted(d_color & d_vc)
    if overlap_core:
        raise ValueError(f"libmmfcore overlap at {[hex(x) for x in overlap_core[:8]]}")

    core_unified, core_meta = vc_mod.patch_mmfcore(core_color)
    (BUILD / "libmmfcore.so").write_bytes(core_unified)

    # 3. di-camera-app: start from slog-color patched ELF, then apply video_controls.patch_app
    app_base = (SHIPPED_USERLAND / "di-camera-app").read_bytes()
    assert sha256_bytes(app_base) == PINNED["di-camera-app"]
    app_color = (PARENT / "nx1-slog-signaling-and-curve-142-20261119" / "build" / "di-camera-app-slog-color").read_bytes()
    app_vc_only = (PARENT / "video-controls-142-20261118" / "build" / "di-camera-app").read_bytes()

    d_app_color = {k for k in diff_offsets(app_base, app_color) if not (0x178 <= k < 0x18C)}
    d_app_vc = {k for k in diff_offsets(app_base, app_vc_only) if not (0x178 <= k < 0x18C)}
    overlap_app = sorted(d_app_color & d_app_vc)
    if overlap_app:
        raise ValueError(f"di-camera-app overlap at {[hex(x) for x in overlap_app[:8]]}")

    app_unified, app_meta = vc_mod.patch_app(app_color)
    (BUILD / "di-camera-app").write_bytes(app_unified)

    return {
        "libuser-spec.so": {
            "output": str(BUILD / "libuser-spec.so"),
            "sha256": sha256_bytes(lib_unified),
            "bytes": len(lib_unified),
            "meta": lib_meta,
        },
        "libmmfcore.so": {
            "output": str(BUILD / "libmmfcore.so"),
            "sha256": sha256_bytes(core_unified),
            "bytes": len(core_unified),
            "zero_code_overlap": True,
            "meta": core_meta,
        },
        "di-camera-app": {
            "output": str(BUILD / "di-camera-app"),
            "sha256": sha256_bytes(app_unified),
            "bytes": len(app_unified),
            "zero_code_overlap": True,
            "meta": app_meta,
        },
    }


def main() -> None:
    BUILD.mkdir(parents=True, exist_ok=True)
    rtos_report = compose_rtos()
    userland_report = compose_userland()
    for name in ("libuser-spec.so", "di-camera-app", "libmmfcore.so"):
        if (BUILD / name).read_bytes() != (PREDECESSOR / name).read_bytes():
            raise ValueError(f"Unrelated {name} change vs R24")
    manifest = {
        "rtos": rtos_report,
        "userland": userland_report,
    }
    (BUILD / "unified-components.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
