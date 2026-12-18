"""Windows release gate. Test the actual package, no media or camera operations."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from unittest.mock import patch

from build128 import BUILD, HERE, OLD, SONAME, digest, need, read, tools, wsl
from container128 import BASE, EXFAT, LEGACY, LIBRARY, RTOS, SOURCE, save, slp
from exfat128 import MODULE
import memory128
import release127 as legacy
import test_r80 as suite

EXPECTED = '96cc96f16cbf64f7b7fce2e46e897ca464e4c2a6c2c3cfe0296e1e033aa623e5'
IMAGE = HERE/'candidate/nx1-unified-143-r128-96cc96f1.bin'
PACKAGE = HERE/'package.json'


def regression(pending):
    entry = slp.inspect(pending)['entries'][5]
    with pending.open('rb') as stream:
        stream.seek(entry['offset'])
        rtos = stream.read(entry['size'])
    decisions = memory128.check(rtos)
    need(decisions==80,'capture decisions')
    outputs = [wsl('python3','-B','../r128/'+script) for script in ('test_write.py','check_exfat.py')]
    need(outputs[0].splitlines()==read(HERE/'library.json')['tests'] and
         outputs[1].splitlines()==read(HERE/'exfat.json')['tests'],'directed tests changed')
    print('PASS',decisions,'RTOS decisions, five ARM writes, 2+29 exFAT',flush=True)
    extra = [suite.test_rtos_plan_a_patches_qemu_arm32,suite.test_uhs2_hd312_unlock_module_qemu_arm32,
             suite.test_exfat_fast_module_qemu_arm32]
    with tempfile.TemporaryDirectory(dir=os.environ['TEMP']) as folder:
        work = Path(folder)
        (work/'unified-rtos.bin').write_bytes(rtos)
        for source in [LEGACY/'nx1_uhs2_unlock.ko',BUILD/MODULE,BUILD/'nx1_exfat_fast.c',OLD/'src/test_exfat_fast.c']:
            shutil.copyfile(source,work/source.name)
            need(digest(work/source.name)==digest(source),'staging error')
        with patch.object(suite,'R80_OUT',work):
            for test in extra:
                with patch.object(suite,'BIAS_DIR',work if test==extra[-1] else OLD/'src'):
                    test(work)
                print('PASS',test.__name__,flush=True)
    with patch.object(legacy,'BUILD',BUILD),patch.object(legacy,'LIBRARY',LIBRARY):
        log,tests = legacy.regression(pending)
    print('PASS inherited RTOS 85',flush=True)
    return ''.join(outputs)+log,tests+[test.__name__ for test in extra],decisions


def qualify(pending):
    qa = legacy.reference()
    names = ['release128.py','container128.py','audit128.py','memory128.py','library.json','exfat.json',
             '../r127/container127.py','../r127/audit127.py','../r127/release127.py','../compare.py',
             '../r121/package.json','../r120/regress.py','../r120/candidate.py','../../fw-142-slog-package/nx142/slp.py',
             '../../fw-142-slog-package/nx142/rootfs.py','build/'+SONAME,'build/'+MODULE,
             *read(HERE/'library.json')['inputs'],*read(HERE/'exfat.json')['inputs'],
             *('../r117/src/'+name for name in read(OLD/'release-check.json')['src_sha256'])]
    inputs = {name:digest(HERE/name) for name in names}
    package = save(pending)
    need(package['sha256']==EXPECTED and digest(SOURCE)==BASE,'trial mismatch')
    audit = json.loads(wsl('python3','-B','../r128/audit128.py',tools._wsl_path(pending)))
    need(audit['sha256']==EXPECTED and audit['restored'] and audit['driver']==legacy.DRIVER and
         audit['rootfs'][1]['library']==LIBRARY and audit['rootfs'][1]['module_sha256']==EXFAT and
         audit['entries'][5]['sha256']==RTOS and audit['entries'][6]['sha256']==package['entry_sha256'],'audit failed')
    print('PASS RootFS',audit['paths'],audit['locales'],flush=True)
    log,tests,decisions = regression(pending)
    updater = tools.run_qemu_updater_validator_143(pending,build_dir=LEGACY,release='r128')
    need(updater['same_version_143_passed'] and updater['native_crc_all_entries'] and updater['native_fw_validate_passed']
         and not updater['flash_entry_invoked'] and updater['system_commands_blocked'],'native upgrade gate')
    need(legacy.reference()==qa and digest(pending)==EXPECTED and
         all(digest(HERE/name)==value for name,value in inputs.items()),'release drift')
    inputs['build/nx1_burst_ext.ko'] = legacy.DRIVER
    report = dict(variant='r128',version='1.43',candidate=IMAGE.name,base_sha256=BASE,rtos_sha256=RTOS,
                  audit=audit,tests=tests,inherited=85,capture_checks=decisions,qemu_inputs=qa,updater=updater,
                  inputs=inputs,camera_qualified=False,sd_card_written=False,**package)
    return report,log


def main():
    need(os.name=='nt' and __debug__ and len(sys.argv)==1,'run python -B release128.py on Windows')
    checksum = IMAGE.with_suffix('.bin.sha256')
    results = HERE/'inherited.txt'
    need(not any(path.exists() for path in (IMAGE,PACKAGE,checksum,results)),'occupied release path')
    os.environ.setdefault('TEMP', tempfile.gettempdir())
    os.environ.setdefault('TMP', os.environ['TEMP'])
    IMAGE.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=IMAGE.parent) as folder:
        pending = Path(folder)/IMAGE.name
        report,log = qualify(pending)
        pending.rename(IMAGE)
    need(digest(IMAGE)==EXPECTED,'release readback')
    for target,text in [(checksum,f'{EXPECTED}  {IMAGE.name}\n'),(results,log)]:
        with target.open('x',encoding='utf8',newline='\n') as output:
            output.write(text)
        report['inputs'][target.relative_to(HERE).as_posix()] = digest(target)
    with PACKAGE.open('x',encoding='utf8',newline='\n') as output:
        json.dump(report,output,indent=2)
        output.write('\n')
    need(read(PACKAGE)==report,'receipt readback')
    print('OFFLINE PASS 1.43, native CRC 10/10, no flash',EXPECTED,'receipt',digest(PACKAGE))


if __name__=='__main__':
    main()