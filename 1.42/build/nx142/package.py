"""Assemble and verify a local audit candidate; never authorize deployment."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

from . import slp,rootfs,userland

ROOT=Path(__file__).resolve().parents[1]
NX=Path(os.environ.get("NX1_STOCK_ROOT", "./nx1-stock"))
VALIDATOR=NX/"ext/rootfs2/usr/lib/libfirmware-upgrade.so"
APP=NX/"ext/rootfs2/usr/apps/com.samsung.di-camera-app/bin/di-camera-app"


def _local(value):
    p=str(value)
    if os.name=="nt" and p.startswith("/mnt/c/"):return Path("C:\\"+p[7:].replace("/","\\"))
    return Path(p)


def native(path):
    def linux(p):
        value=str(Path(p).resolve())
        return "/mnt/"+value[0].lower()+value[2:].replace("\\","/") if os.name=="nt" else value
    arguments=["build/probe_package.arm",linux(path),linux(VALIDATOR),linux(APP)]
    cmd=["qemu-arm",*arguments]
    if os.name=="nt":
        cmd=["wsl","-d","Ubuntu-24.04","--cd",linux(ROOT),"--exec","qemu-arm",*arguments]
    run=subprocess.run(cmd,cwd=ROOT,capture_output=True,text=True,encoding="utf-8",timeout=180)
    if run.returncode:raise ValueError("actual updater validation failed: "+run.stdout+run.stderr)
    data=json.loads(run.stdout)
    data.update(package_sha256=rootfs.digest(path),validator_sha256=rootfs.digest(VALIDATOR),
                original_app_sha256=rootfs.digest(APP),
                probe_sha256=rootfs.digest(ROOT/"build/probe_package.arm"),
                probe_source_sha256=rootfs.digest(ROOT/"tools/probe_package.c"),
                expected_negative_diagnostics=run.stderr)
    return data


def verify(path,execute_native=False):
    path=Path(path);candidate=slp.inspect(path)
    if candidate["version"]!="1.42":raise ValueError("candidate version must be1.42")
    factory=slp.verify_factory(NX/"fw/NX1.bin")
    lock=slp.verify_recovery_lock(factory,candidate)
    stage=json.loads((ROOT/"build/latest-stage.json").read_text())
    if stage["userland"]["merged_app"]["patched_sha256"]!=userland.MERGED_APP_COMPONENT:
        raise ValueError("final merged menu has not been staged")
    fs=json.loads((ROOT/"build/latest-rootfs.json").read_text())
    expected={6:stage["recording_rtos"]["patched_sha256"],7:fs["packed_sha256"],
              10:stage["snapshot"]["patched_sha256"]}
    for number,sha in expected.items():
        if candidate["entries"][number-1]["sha256"]!=sha:raise ValueError("wrong package component "+str(number))
    for key in ("output","raw_output"):
        if rootfs.digest(_local(fs[key]))!=fs["packed_sha256" if key=="output" else "raw_sha256"]:
            raise ValueError("checked filesystem artifact changed")
    for target,sha in [
            (rootfs.TARGETS[0],userland.MERGED_APP_COMPONENT),
            (rootfs.TARGETS[1],userland.LIB_COMPONENT),
            (rootfs.TARGETS[2],rootfs.digest(_local(stage["locale"]["output"])))]:
        if fs["targets"][target]["new_sha256"]!=sha:raise ValueError("wrong embedded final file "+target)
    if set(fs.get("targets",{}))!=set(rootfs.TARGETS):
        raise ValueError("unexpected rootfs replacement target set")
    for unit_path,expected_sha in rootfs.STOCK_SYSTEMD_UNITS.items():
        u=fs.get("stock_systemd_units",{}).get(unit_path)
        if not u or not u.get("bit_identical") or u.get("sha256")!=expected_sha:
            raise ValueError("factory systemd unit not preserved stock: "+unit_path)
    watch=fs.get("af_watch_unit",{})
    if watch.get("path")!=rootfs.AF_WATCH_SERVICE_PATH or watch.get("sha256")!=rootfs.AF_WATCH_UNIT_SHA or \
       watch.get("mode")!=0o100644 or watch.get("uid")!=0 or watch.get("gid")!=0 or watch.get("smack64")!="_":
        raise ValueError("standalone nx1-af-watch.service missing or invalid")
    if set(watch.get("wants_symlinks",{}))!=set(rootfs.AF_WATCH_WANTS_PATHS):
        raise ValueError("nx1-af-watch.service target wants symlinks incomplete")
    for wpath,wmeta in watch["wants_symlinks"].items():
        if wmeta.get("mode")!=0o120777 or wmeta.get("uid")!=0 or wmeta.get("gid")!=0 or \
           wmeta.get("smack64")!="_" or wmeta.get("target")!=rootfs.AF_WATCH_LINK_TARGET:
            raise ValueError("invalid nx1-af-watch.service wants symlink: "+wpath)
    if fs.get("edited_before_finalize_fsck",{}).get("exit_code")!=0:
        raise ValueError("edited-before-finalize e2fsck did not exit 0")
    evidence_path=ROOT/"evidence/actual-arm-package-proof.json"
    if execute_native:
        evidence=native(path)
        evidence_path.write_text(json.dumps(evidence,indent=2)+"\n")
    else:
        evidence=json.loads(evidence_path.read_text())
        if evidence["package_sha256"]!=candidate["sha256"] or \
           evidence["probe_sha256"]!=rootfs.digest(ROOT/"build/probe_package.arm") or \
           evidence["probe_source_sha256"]!=rootfs.digest(ROOT/"tools/probe_package.c") or \
           evidence["validator_sha256"]!=rootfs.digest(VALIDATOR) or \
           evidence["original_app_sha256"]!=rootfs.digest(APP):
            raise ValueError("package native admission evidence drift")
    if not all(evidence[k] for k in ("native_fw_validate_passed","native_crc_all_entries","ui_body_rule_passed",
                                   "actual_ui_function_executed","wrong_project_rejected","downgrade_rejected")):
        raise ValueError("package native admission did not pass")
    return dict(status="PASS",version="1.42",bytes=candidate["bytes"],sha256=candidate["sha256"],
                locked_entries=lock["locked_entries"],entry_replacements=[6,7,10],
                native_fw_validate_passed=True,ui_body_rule_passed=True,
                actual_admission=evidence,entries=candidate["entries"],audit_only=True,
                approved_for_deployment=False,firmware_container_created=True,
                release_status="AUDIT_PENDING",deployed_to_card=False,camera_qualified=False,
                filesystem_report_sha256=rootfs.digest(ROOT/"build/latest-rootfs.json"))


def create():
    if os.name=="nt":
        subprocess.run(["wsl","-d","Ubuntu-24.04","--cd",
                        "/mnt/"+str(ROOT)[0].lower()+str(ROOT)[2:].replace("\\","/"),
                        "--exec","python3","build.py","build"],check=True)
        return json.loads((ROOT/"build/package-report.json").read_text())
    import build
    build.protected()
    stage=json.loads((ROOT/"build/latest-stage.json").read_text())
    if stage["source_fingerprint"]!=build.source_fingerprint()[0]:raise ValueError("stage sources changed")
    build.verify_userland_evidence(stage);build.verify_rtos_evidence(stage)
    fs=json.loads((ROOT/"build/latest-rootfs.json").read_text())
    if fs["candidate_fsck"]["exit_code"] or not fs["all_output_adlers_verified"]:
        raise ValueError("rootfs has not passed independent integrity checks")
    directory=_local(stage["stage"]);output=ROOT/"build/nx1.bin"
    if output.exists():
        try:
            result=verify(output)
            if result["filesystem_report_sha256"]==rootfs.digest(ROOT/"build/latest-rootfs.json"):
                return result
        except (ValueError,FileNotFoundError):
            pass
    pending=ROOT/"build/nx1.candidate.bin"
    if pending.exists():pending.unlink()
    slp.repack(NX/"fw/NX1.bin",{
        6:directory/"06_p06.recording-sixmode.REVIEW.bin",
        7:_local(fs["output"]),10:directory/"10_p10.S1-invalidated.REVIEW.bin"},pending)
    result=verify(pending,execute_native=True)
    os.replace(pending,output)
    result["output"]=str(output)
    result["source_fingerprint"]=stage["source_fingerprint"]
    (ROOT/"build/package-report.json").write_text(json.dumps(result,indent=2)+"\n")
    build.protected()
    return result
