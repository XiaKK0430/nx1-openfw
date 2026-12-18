"""Fail a new-file directory read before either accelerated allocation mutates the bitmap."""
import difflib
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch

from build128 import BUILD, HERE, OLD, REPO, SRC, digest, need, read, tools, wsl

MODULE = 'nx1_exfat_fast.ko'
OLD_MODULE = '1654d67abc78dfca9ea33677eec61961af440f6f9028697ed94acfee6095cb50'
PRECHECK = '''    if (num_clu == 0U) {
        u32 check_sec = 0;
        s32 entry = (s32)rd32(ei, EI_FID_ENTRY_OFF);
        if (!g_get_entry_in_dir(sb, ei + EI_FID_DIR_OFF, entry + 1, &check_sec) ||
            rd32(p_fs, FS_DEV_EJECT_OFF) != 0U) {
            g_sm_V(v_sem);
            unlock_super(sb);
            return -EIO_ERR;
        }
    }

'''


def derive_exfat():
    source = SRC/'nx1_exfat_fast.c'
    need(digest(source)==read(OLD/'release-check.json')['src_sha256'][source.name], 'exfat baseline changed')
    baseline = source.read_text(encoding='utf8')
    anchor = '    g_fs_set_vol_flags(sb, 2U, 0);\n\n    struct exfat_chain new_clu;'
    need(baseline.count(anchor)==2 and PRECHECK not in baseline, 'allocation sites changed')
    result = baseline.replace(anchor, PRECHECK+anchor)
    need(result.replace(PRECHECK,'')==baseline, 'unexpected changes')
    delta = difflib.unified_diff(baseline.splitlines(True),result.splitlines(True),
                                 'r117/nx1_exfat_fast.c','r128/nx1_exfat_fast.c')
    return result.encode(), ''.join(delta).encode()


def build():
    need(__debug__ and not (HERE/'package.json').exists(),'frozen release')
    legacy = Path(os.environ.get('NX1_R117_DIR', './r117-build'))/MODULE
    need(digest(legacy)==OLD_MODULE, 'old module mismatch')
    source, delta = derive_exfat()
    BUILD.mkdir(exist_ok=True)
    (BUILD/'nx1_exfat_fast.c').write_bytes(source)
    (BUILD/'exfat.diff').write_bytes(delta)
    output = wsl('python3','-B','../r128/check_exfat.py')
    need('PASS 2 directory errors and 29 inherited scenarios '+hashlib.sha256(source).hexdigest() in output, 'test binding')
    print(output.strip(),flush=True)
    with patch.object(tools,'BIAS_DIR',BUILD):
        image = tools.compile_exfat_fast_ko(REPO,BUILD)
    need(image==(BUILD/MODULE).read_bytes(), 'exfat readback')
    report = dict(old=OLD_MODULE, sha256=digest(BUILD/MODULE), bytes=len(image), tests=output.splitlines(),
                  inputs={name:digest(HERE/name) for name in ('exfat128.py','check_exfat.py','build/exfat.diff',
                          'build/nx1_exfat_fast.c','../r117/src/test_exfat_fast.c','../r117/src/nx1_exfat_fast.c')})
    (HERE/'exfat.json').write_text(json.dumps(report,indent=2)+'\n',encoding='ascii',newline='\n')
    print(MODULE,len(image),report['sha256'])


if __name__=='__main__':
    build()