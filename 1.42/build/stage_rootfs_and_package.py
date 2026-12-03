#!/usr/bin/env python3
"""Stage Entry #7 ext4 rootfs in WSL, repack the SLP, and run the updater admission check."""

from __future__ import annotations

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
PARENT = ROOT.parent
BUILD = ROOT / "build"
RELEASE = "r10"
ENTRY7_NAME = f"07_p07.unified-{RELEASE}.bin"
R10_PACKAGE = BUILD / "nx1-unified-r10-b3be3331.bin"
R10_PACKAGE_SHA = "681ac620765cda37459bd6f2ec2cb23c9f100a1ff61702fb0f739a9e02b697e7"
R11_PACKAGE = BUILD / "r11" / "nx1-unified-r11-f1135f94.bin"
R11_PACKAGE_SHA = "07603fcc49477a766cb06e85dbe7cc2020a6c60172a36c2daa907d81d2957785"
R12_PACKAGE = BUILD / "r12" / "nx1-unified-r12-003211da.bin"
R12_PACKAGE_SHA = "feb58c27161218f2d244dabd989e1977f64ef5214a18291bf0afcd9e86045686"
R13_PACKAGE = BUILD / "r13" / "nx1-unified-r13-c64bc0ec.bin"
R13_PACKAGE_SHA = "ee1281987845468f2ef7855c916904a7cbcdc21725c7065a458c61e101750afa"
R14_PACKAGE = BUILD / "r14" / "nx1-unified-r14-ec303733.bin"
R14_PACKAGE_SHA = "9f12795525a3ec1a9ba4ef108876e4a88f017763c33907fd572d2edbad3c65da"
R15_PACKAGE = BUILD / "r15" / "nx1-unified-r15-9ef313ef.bin"
R15_PACKAGE_SHA = "474cbd73d716232b5e81371dd35132f37d257cb03086f66c9e2be8dc9f7c4932"
R16_PACKAGE = BUILD / "r16" / "nx1-unified-r16-967b9b88.bin"
R16_PACKAGE_SHA = "0a9fe0dbed0be65b71ddc065606fc899f9c09a159bedceef5cf0496f24f932e7"
R17_PACKAGE = BUILD / "r17" / "nx1-unified-r17-a651a330.bin"
R17_PACKAGE_SHA = "19d94b2e886f53e6d3968dbef7c815f5d4b9cbec0d01f6791a1ac6b017ff599a"
R18_PACKAGE = BUILD / "r18" / "nx1-unified-r18-603afca8.bin"
R18_PACKAGE_SHA = "0da07a931ecf5065f16bb10693035b9c40548aeb5d64ad0caf6311489f9706fc"
R19_PACKAGE = BUILD / "r19" / "nx1-unified-r19-5eecbf1b.bin"
R19_PACKAGE_SHA = "ef2dc4b36b3cb53f15372605ffbec96a4d903ffc851d289749745390a1aeff55"
R22_PACKAGE = BUILD / "r22" / "nx1-unified-r22-a7760932.bin"
R22_PACKAGE_SHA = "db0b54b1f9d6ca49803043046702ae93dbdf5a7c44014d68d63ca3f3021dde99"
R23_PACKAGE = BUILD / "r23" / "nx1-unified-r23-ad0e1b98.bin"
R23_PACKAGE_SHA = "d0a71fcb4880f3363883ed9dfbb73161fe1fc88294d016929c4d6e3451242fca"
R24_PACKAGE = BUILD / "r24" / "nx1-unified-r24-cbdaa0f6.bin"
R24_PACKAGE_SHA = "3fb49e055117118ff900fb6e0397986946a18132a62ff1587bfc73cae0515c6f"
RTOS_ONLY_BASES = {
    "r11": (R10_PACKAGE, R10_PACKAGE_SHA),
    "r12": (R11_PACKAGE, R11_PACKAGE_SHA),
    "r13": (R12_PACKAGE, R12_PACKAGE_SHA),
    "r14": (R13_PACKAGE, R13_PACKAGE_SHA),
    "r15": (R14_PACKAGE, R14_PACKAGE_SHA),
    "r16": (R15_PACKAGE, R15_PACKAGE_SHA),
    "r17": (R16_PACKAGE, R16_PACKAGE_SHA),
    "r18": (R17_PACKAGE, R17_PACKAGE_SHA),
    "r19": (R18_PACKAGE, R18_PACKAGE_SHA),
    "r20": (R19_PACKAGE, R19_PACKAGE_SHA),
    "r23": (R22_PACKAGE, R22_PACKAGE_SHA),
    "r24": (R23_PACKAGE, R23_PACKAGE_SHA),
    "r25": (R24_PACKAGE, R24_PACKAGE_SHA),
}
PKG_ROOT = PARENT / "fw-142-slog-package"
sys.path.insert(0, str(PKG_ROOT))


def digest_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1048576), b""):
            h.update(chunk)
    return h.hexdigest()


def stage_rootfs_in_wsl(build_dir: Path = BUILD, release: str = RELEASE) -> None:
    """Runs inside WSL Ubuntu-24.04 using a private staging directory."""
    from nx142 import rootfs

    entry7_name = f"07_p07.unified-{release}.bin"
    shm = Path(tempfile.mkdtemp(prefix=f"nx1-{release}-stage-", dir="/dev/shm"))

    try:
        src_lzop = build_dir / "entry7_base.lzop"
        raw = shm / "rootfs.img"
        decoded = rootfs.decode(src_lzop, raw)
        baseline = rootfs.fsck(raw, shm / "baseline-e2fsck.log")
        if baseline["exit_code"] != 0:
            raise ValueError("Baseline e2fsck failed: " + baseline["output"])

        with raw.open("rb") as f:
            f.seek(1024)
            superblock = f.read(1024)

        replacements = {
            "/usr/apps/com.samsung.di-camera-app/bin/di-camera-app": (
                "1a432f3a420b9b8b91f01d731b4a7b567275c5bdb3a11e2d4ea6c43e18fc988d",
                (build_dir / "di-camera-app").read_bytes(),
            ),
            "/usr/lib/libuser-spec.so": (
                "b563369e13998bc29023cc4c2cd76721ae98fe9f66c090ddce1988a29bd88fef",
                (build_dir / "libuser-spec.so").read_bytes(),
            ),
            "/usr/lib/libmmfcore.so": (
                "1004acf4a36599efc2a8d7f886a951907811e17213d6274a32f4cadca8ef59de",
                (build_dir / "libmmfcore.so").read_bytes(),
            ),
        }

        fs = rootfs.Ext4(raw, writable=True)
        resolved_paths: dict[str, str] = {}
        originals: dict[str, tuple[int, bytes, bytes]] = {}
        targets_report: dict[str, dict] = {}
        try:
            # Extract genuine libfirmware-upgrade.so for qemu-arm admission verification
            fw_up_path = "/usr/lib/libfirmware-upgrade.so"
            _, fw_meta = fs.inode(fw_up_path)
            fw_info = rootfs.inode_fields(fw_meta)
            if fw_info["fast_link"]:
                fw_up_path = "/usr/lib/" + fw_info["fast_link"]
            (build_dir / "libfirmware-upgrade.so").write_bytes(fs.read(fw_up_path))

            for req_path, (exp_old_sha, new_bytes) in replacements.items():
                real_path = req_path
                ino, meta = fs.inode(real_path)
                info = rootfs.inode_fields(meta)
                if info["fast_link"]:
                    real_path = str(Path(req_path).parent / info["fast_link"])
                    ino, meta = fs.inode(real_path)
                old_bytes = fs.read(real_path)
                old_sha = hashlib.sha256(old_bytes).hexdigest()
                if old_sha != exp_old_sha:
                    raise ValueError(f"Unexpected pre-edit SHA-256 for {real_path}: {old_sha} != {exp_old_sha}")
                resolved_paths[req_path] = real_path
                originals[real_path] = (ino, meta, old_bytes)
                fs.write(real_path, new_bytes)
                targets_report[real_path] = {
                    "requested_path": req_path,
                    "inode": ino,
                    "old_sha256": old_sha,
                    "new_sha256": hashlib.sha256(new_bytes).hexdigest(),
                    "new_bytes": len(new_bytes),
                }
        finally:
            fs.close()

        before_finalize = rootfs.fsck(raw, shm / "edited-before-finalize.log")
        if before_finalize["exit_code"] != 0 or "warning" in before_finalize["output"].lower() or "error" in before_finalize["output"].lower():
            raise ValueError("Edited filesystem failed pre-finalize e2fsck: " + before_finalize["output"])
        finalize = rootfs.fsck(raw, shm / "finalize.log", repair=True)
        if finalize["exit_code"] not in (0, 1):
            raise ValueError("Finalize e2fsck failed: " + finalize["output"])
        checked = rootfs.fsck(raw, shm / "candidate.log")
        if checked["exit_code"] != 0 or "warning" in checked["output"].lower() or "error" in checked["output"].lower():
            raise ValueError("Candidate e2fsck failed: " + checked["output"])

        # Read-only metadata & content verification
        fs = rootfs.Ext4(raw, writable=False)
        try:
            for real_path, (old_ino, old_meta, _) in originals.items():
                ino, meta = fs.inode(real_path)
                if ino != old_ino or rootfs.inode_metadata(meta) != rootfs.inode_metadata(old_meta):
                    raise ValueError(f"Inode or SMACK64/mode metadata changed on {real_path}")
                rb_sha = hashlib.sha256(fs.read(real_path)).hexdigest()
                if rb_sha != targets_report[real_path]["new_sha256"]:
                    raise ValueError(f"Readback SHA-256 mismatch on {real_path}")
                targets_report[real_path]["smack64"] = rootfs.inode_fields(meta)["smack64"]
                targets_report[real_path]["mode"] = oct(rootfs.inode_fields(meta)["mode"])

            # Verify /etc/version.info, stock systemd units, and nx1-af-watch.service remain intact
            ver = fs.read("/etc/version.info")
            if ver.splitlines()[0] != b"1.42":
                raise ValueError("Unexpected /etc/version.info first line")
            for upath, usha in rootfs.STOCK_SYSTEMD_UNITS.items():
                if hashlib.sha256(fs.read(upath)).hexdigest() != usha:
                    raise ValueError(f"Stock systemd unit altered: {upath}")
            if hashlib.sha256(fs.read(rootfs.AF_WATCH_SERVICE_PATH)).hexdigest() != rootfs.AF_WATCH_UNIT_SHA:
                raise ValueError("nx1-af-watch.service altered")
        finally:
            fs.close()

        with raw.open("rb") as f:
            f.seek(1024)
            new_sb = f.read(1024)
        for a, b in [(4, 8), (20, 44), (76, 78), (88, 90), (92, 120), (120, 136)]:
            if superblock[a:b] != new_sb[a:b]:
                raise ValueError("ext4 superblock UUID/geometry/features changed")
        if not (struct.unpack_from("<H", new_sb, 58)[0] & 1):
            raise ValueError("ext4 clean flag not set")

        packed = shm / entry7_name
        changed = []
        raw_at = 0
        with src_lzop.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data, raw.open("rb") as image, packed.open("xb") as out:
            out.write(rootfs.HEADER)
            for idx, row in enumerate(rootfs.records(data)):
                old = rootfs.raw_record(data, row)
                new = image.read(row["length"])
                if len(new) != len(old):
                    raise ValueError("Short raw image")
                if new == old:
                    out.write(data[row["offset"]:row["end"]])
                else:
                    out.write(struct.pack(">III", len(new), len(new), zlib.adler32(new) & 0xFFFFFFFF))
                    out.write(new)
                    changed.append({"index": idx, "raw_offset": raw_at, "bytes": len(new)})
                raw_at += len(new)
            out.write(bytes(4))
            out.flush()
            os.fsync(out.fileno())

        # Full independent decode + Adler32 + SHA-256 verification
        raw_sha = digest_file(raw)
        verify_img = shm / "verify.img"
        rb = rootfs.decode(packed, verify_img, raw_sha)
        assert rb["sha256"] == raw_sha
        verify_img.unlink()

        final_e7 = build_dir / entry7_name
        if final_e7.exists():
            final_e7.unlink()
        shutil.copyfile(packed, final_e7)

        report = {
            "status": "PASS",
            "raw_bytes": decoded["bytes"],
            "raw_sha256": raw_sha,
            "packed_bytes": final_e7.stat().st_size,
            "packed_sha256": digest_file(final_e7),
            "changed_lzop_records": len(changed),
            "targets": targets_report,
            "edited_before_finalize_exit": before_finalize["exit_code"],
            "candidate_fsck_exit": checked["exit_code"],
        }
        (build_dir / f"rootfs-{release}-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2))
    finally:
        shutil.rmtree(shm, ignore_errors=True)


def repack_slp_from_accepted(accepted_path: Path, replacements: dict[int, Path], output: Path, *,
                            expected_base_sha="54579032f71d8fbbcbd9c19b2542ccd2c91faa38caa50d5b1e7f10e0a627a4fd") -> dict:
    from nx142 import slp

    base = slp.inspect(accepted_path)
    assert base["version"] == "1.42"
    assert base["sha256"] == expected_base_sha
    assert set(replacements).issubset({6, 7})

    identities = {}
    for num, p in replacements.items():
        sz = 0
        crc = 0
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1048576), b""):
                sz += len(chunk)
                crc = zlib.crc32(chunk, crc)
                h.update(chunk)
        identities[num] = (sz, (~crc) & 0xFFFFFFFF, h.hexdigest())

    header = bytearray.fromhex(base["header_hex"])
    cursor = slp.HEADER_SIZE
    for idx, entry in enumerate(base["entries"]):
        num = idx + 1
        sz, crc = identities[num][:2] if num in identities else (entry["size"], entry["crc32"])
        struct.pack_into("<4I", header, 0x40 + idx * 24, sz, crc, cursor, entry["flags"])
        cursor += sz

    if output.exists():
        output.unlink()
    with output.open("xb") as dst, accepted_path.open("rb") as src:
        dst.write(header)
        for entry in base["entries"]:
            num = entry["number"]
            if num in identities:
                rem = identities[num][0]
                with replacements[num].open("rb") as rf:
                    while rem:
                        c = rf.read(min(1048576, rem))
                        dst.write(c)
                        rem -= len(c)
            else:
                src.seek(entry["offset"])
                rem = entry["size"]
                while rem:
                    c = src.read(min(1048576, rem))
                    dst.write(c)
                    rem -= len(c)
        dst.flush()
        os.fsync(dst.fileno())

    cand = slp.inspect(output)
    assert cand["version"] == "1.42"
    # Verify all non-replaced entries are bit-identical to the pinned source.
    for a, b in zip(base["entries"], cand["entries"]):
        assert a["number"] == b["number"] and a["flags"] == b["flags"] and a["name_hex"] == b["name_hex"]
        if a["number"] not in replacements:
            assert (a["size"], a["crc32"], a["sha256"]) == (b["size"], b["crc32"], b["sha256"])
        else:
            assert b["sha256"] == identities[a["number"]][2]
    return cand


def run_qemu_updater_validator(slp_path: Path, *, build_dir=BUILD, release=RELEASE) -> dict:
    def wsl(p: Path) -> str:
        s = str(p.resolve())
        return f"/mnt/{s[0].lower()}{s[2:].replace(chr(92), '/')}"

    probe_c = wsl(PKG_ROOT / "tools" / "probe_package.c")
    probe_bin = f"/dev/shm/probe_package_{release}.arm"
    subprocess.run(
        ["wsl", "-d", "Ubuntu-24.04", "--exec", "arm-linux-gnueabihf-gcc", "-O2", "-static", probe_c, "-o", probe_bin],
        check=True,
    )
    run = subprocess.run(
        [
            "wsl", "-d", "Ubuntu-24.04", "--exec", "qemu-arm", probe_bin,
            wsl(slp_path), wsl(build_dir / "libfirmware-upgrade.so"), wsl(build_dir / "di-camera-app"),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
    )
    subprocess.run(["wsl", "-d", "Ubuntu-24.04", "--exec", "rm", "-f", probe_bin], check=True)
    res = json.loads(run.stdout)
    assert all(res[k] for k in (
        "native_fw_validate_passed", "native_crc_all_entries", "ui_body_rule_passed",
        "actual_ui_function_executed", "wrong_project_rejected", "downgrade_rejected",
    ))
    return res


def _rootfs_source_for_rtos_only(release: str) -> tuple[Path, str, Path, Path]:
    if release in ("r23", "r24", "r25"):
        return R22_PACKAGE, R22_PACKAGE_SHA, BUILD / "r22", BUILD / "r22" / "rootfs-r22-report.json"
    return R10_PACKAGE, R10_PACKAGE_SHA, BUILD, BUILD / "rootfs-r10-report.json"


def extract_rtos_only_updater_in_wsl(release: str) -> None:
    from nx142 import rootfs, slp

    src_pkg, src_sha, _userland_dir, report_path = _rootfs_source_for_rtos_only(release)
    base_slp = slp.inspect(src_pkg)
    if base_slp["sha256"] != src_sha:
        raise ValueError("Base package identity mismatch")
    entry = base_slp["entries"][6]
    with tempfile.TemporaryDirectory(prefix=f"nx1-{release}-readonly-", dir="/dev/shm") as d:
        work = Path(d)
        packed, raw = work / "rootfs.lzop", work / "rootfs.img"
        with src_pkg.open("rb") as src, packed.open("xb") as dst:
            src.seek(entry["offset"])
            remaining = entry["size"]
            while remaining:
                data = src.read(min(1048576, remaining))
                if not data:
                    raise ValueError("Truncated base rootfs")
                dst.write(data)
                remaining -= len(data)
        if digest_file(packed) != entry["sha256"]:
            raise ValueError("Base rootfs hash mismatch")
        proof = json.loads(report_path.read_text(encoding="utf-8"))
        rootfs.decode(packed, raw, proof["raw_sha256"])
        fs = rootfs.Ext4(raw, writable=False)
        try:
            path = "/usr/lib/libfirmware-upgrade.so"
            _, inode = fs.inode(path)
            link = rootfs.inode_fields(inode)["fast_link"]
            if link:
                path = str(Path(path).parent / link)
            (BUILD / release / "libfirmware-upgrade.so").write_bytes(fs.read(path))
        finally:
            fs.close()


def package_rtos_only(release: str) -> None:
    from nx142 import slp

    base_path, base_sha = RTOS_ONLY_BASES[release]
    _src_pkg, _src_sha, userland_dir, report_path = _rootfs_source_for_rtos_only(release)
    build_dir = BUILD / release
    rtos = build_dir / "unified-rtos.bin"
    for name in ("di-camera-app", "libuser-spec.so", "libmmfcore.so"):
        if digest_file(build_dir / name) != digest_file(userland_dir / name):
            raise ValueError(f"{name} unexpectedly changed for RTOS-only release")

    base = slp.inspect(base_path)
    if base["sha256"] != base_sha or rtos.stat().st_size != base["entries"][5]["size"]:
        raise ValueError(f"{release} requires its pinned base package and an equal-length RTOS")
    rootfs_proof = json.loads(report_path.read_text(encoding="utf-8"))
    if base["entries"][6]["sha256"] != rootfs_proof["packed_sha256"]:
        raise ValueError("Base rootfs differs from the verified updater source")
    out = build_dir / f"nx1-unified-{release}-{digest_file(rtos)[:8]}.bin"
    packaged = repack_slp_from_accepted(base_path, {6: rtos}, out, expected_base_sha=base_sha)

    old_header = bytearray.fromhex(base["header_hex"])
    new_header = bytes.fromhex(packaged["header_hex"])
    crc_offset = 0x40 + 5 * 24 + 4
    old_header[crc_offset:crc_offset + 4] = new_header[crc_offset:crc_offset + 4]
    if bytes(old_header) != new_header:
        raise ValueError("An SLP field other than Entry 6 CRC changed")

    s = str(Path(__file__).resolve())
    wsl_self = f"/mnt/{s[0].lower()}{s[2:].replace(chr(92), '/')}"
    updater = build_dir / "libfirmware-upgrade.so"
    try:
        subprocess.run(["wsl", "-d", "Ubuntu-24.04", "--exec", "python3", wsl_self,
                        f"--{release}-extract-updater"], check=True)
        admission = run_qemu_updater_validator(out, build_dir=build_dir, release=release)
    finally:
        updater.unlink(missing_ok=True)

    report = {
        "package_path": str(out),
        "package_sha256": packaged["sha256"],
        "package_bytes": packaged["bytes"],
        "version": packaged["version"],
        "source_package_sha256": base_sha,
        "entry6_rtos_sha256": packaged["entries"][5]["sha256"],
        "entry7_rootfs_sha256": packaged["entries"][6]["sha256"],
        "locked_entries_verified": [1, 2, 3, 4, 5, 7, 8, 9, 10],
        "qemu_arm_native_updater_admission": admission,
        "camera_qualified": False,
    }
    text = json.dumps(report, indent=2) + "\n"
    (build_dir / f"package-{release}-proof.json").write_text(text, encoding="utf-8")
    print(text)


def package_full_subdir(release: str) -> None:
    from nx142 import slp

    build_dir = BUILD / release
    entry7_name = f"07_p07.unified-{release}.bin"
    accepted = Path(os.environ.get("NX1_ACCEPTED_ROLLBACK", "accepted-54579032.rollback"))
    base = slp.inspect(accepted)
    if base["sha256"] != "54579032f71d8fbbcbd9c19b2542ccd2c91faa38caa50d5b1e7f10e0a627a4fd":
        raise ValueError("Accepted rollback SLP identity mismatch")
    e7_entry = base["entries"][6]
    src_lzop = build_dir / "entry7_base.lzop"
    if src_lzop.exists():
        src_lzop.unlink()
    with accepted.open("rb") as src, src_lzop.open("xb") as dst:
        src.seek(e7_entry["offset"])
        rem = e7_entry["size"]
        while rem:
            chunk = src.read(min(1048576, rem))
            if not chunk:
                raise ValueError("Truncated accepted Entry 7")
            dst.write(chunk)
            rem -= len(chunk)
    if digest_file(src_lzop) != e7_entry["sha256"]:
        src_lzop.unlink(missing_ok=True)
        raise ValueError("Extracted Entry 7 base SHA-256 mismatch")

    s = str(Path(__file__).resolve())
    wsl_self = f"/mnt/{s[0].lower()}{s[2:].replace(chr(92), '/')}"
    try:
        subprocess.run(
            ["wsl", "-d", "Ubuntu-24.04", "--exec", "python3", wsl_self, "--wsl-stage-subdir", release],
            check=True,
        )
    finally:
        src_lzop.unlink(missing_ok=True)

    rtos_path = build_dir / "unified-rtos.bin"
    e7_path = build_dir / entry7_name
    out_slp = build_dir / f"nx1-unified-{release}-{digest_file(rtos_path)[:8]}.bin"
    try:
        cand = repack_slp_from_accepted(accepted, {6: rtos_path, 7: e7_path}, out_slp)
        admission = run_qemu_updater_validator(out_slp, build_dir=build_dir, release=release)
        e7_sha = cand["entries"][6]["sha256"]
    finally:
        e7_path.unlink(missing_ok=True)
        (build_dir / "libfirmware-upgrade.so").unlink(missing_ok=True)

    pkg_report = {
        "package_path": str(out_slp),
        "package_sha256": cand["sha256"],
        "package_bytes": cand["bytes"],
        "version": cand["version"],
        "source_package_sha256": base["sha256"],
        "entry6_rtos_sha256": cand["entries"][5]["sha256"],
        "entry6_rtos_crc32": hex(cand["entries"][5]["crc32"]),
        "entry7_rootfs_sha256": e7_sha,
        "entry7_rootfs_crc32": hex(cand["entries"][6]["crc32"]),
        "locked_entries_verified": [1, 2, 3, 4, 5, 8, 9, 10],
        "qemu_arm_native_updater_admission": admission,
        "camera_qualified": False,
    }
    text = json.dumps(pkg_report, indent=2) + "\n"
    (build_dir / f"package-{release}-proof.json").write_text(text, encoding="utf-8")
    print(text)


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--wsl-stage-subdir":
        rel = sys.argv[2]
        stage_rootfs_in_wsl(build_dir=BUILD / rel, release=rel)
        return
    if len(sys.argv) == 2 and sys.argv[1].startswith("--") and sys.argv[1].endswith("-full"):
        rel = sys.argv[1][2:-5]
        package_full_subdir(rel)
        return
    for release in RTOS_ONLY_BASES:
        if sys.argv[1:] == [f"--{release}-rtos-only"]:
            package_rtos_only(release)
            return
        if sys.argv[1:] == [f"--{release}-extract-updater"]:
            extract_rtos_only_updater_in_wsl(release)
            return
    if len(sys.argv) > 1 and sys.argv[1] == "--wsl-stage":
        stage_rootfs_in_wsl()
        return

    s = str(Path(__file__).resolve())
    wsl_self = f"/mnt/{s[0].lower()}{s[2:].replace(chr(92), '/')}"
    subprocess.run(["wsl", "-d", "Ubuntu-24.04", "--exec", "python3", wsl_self, "--wsl-stage"], check=True)

    # Remove temporary entry7_base.lzop to keep C: clean
    (BUILD / "entry7_base.lzop").unlink(missing_ok=True)

    rtos_sha8 = digest_file(BUILD / "unified-rtos.bin")[:8]
    out_slp = BUILD / f"nx1-unified-{RELEASE}-{rtos_sha8}.bin"
    cand = repack_slp_from_accepted(
        Path(os.environ.get("NX1_ACCEPTED_ROLLBACK", "accepted-54579032.rollback")),
        {6: BUILD / "unified-rtos.bin", 7: BUILD / ENTRY7_NAME},
        out_slp,
    )
    admission = run_qemu_updater_validator(out_slp)

    # Remove the intermediate rootfs after successful SLP repack and admission check.
    e7_sha = cand["entries"][6]["sha256"]
    (BUILD / ENTRY7_NAME).unlink(missing_ok=True)
    (BUILD / "libfirmware-upgrade.so").unlink(missing_ok=True)

    pkg_report = {
        "package_path": str(out_slp),
        "package_sha256": cand["sha256"],
        "package_bytes": cand["bytes"],
        "version": cand["version"],
        "entry6_rtos_sha256": cand["entries"][5]["sha256"],
        "entry6_rtos_crc32": hex(cand["entries"][5]["crc32"]),
        "entry7_rootfs_sha256": e7_sha,
        "entry7_rootfs_crc32": hex(cand["entries"][6]["crc32"]),
        "locked_entries_verified": [1, 2, 3, 4, 5, 8, 9, 10],
        "qemu_arm_native_updater_admission": admission,
    }
    (BUILD / f"package-{RELEASE}-proof.json").write_text(json.dumps(pkg_report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(pkg_report, indent=2))


if __name__ == "__main__":
    main()
