"""Run the r121 and candidate ARM writers in an isolated WSL temporary directory."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/'r127'))
from test_switch import LIB, OLD, ORIGINAL, SONAME, digest


def run(library, work):
    (work/'lib').symlink_to(LIB, target_is_directory=True)
    (work/'gnu').mkdir()
    (work/'gnu/stubs-soft.h').touch()
    compiler = ['arm-linux-gnueabihf-gcc','-O2','-Wall','-Wextra','-Werror','-U_TIME_BITS','-U_FILE_OFFSET_BITS',
                '-mcpu=cortex-a9','-marm','-mfloat-abi=softfp','-mfpu=vfpv3','-I'+str(work),'-nostdlib',
                '-Wl,-rpath-link,'+str(LIB)]
    libs = [LIB/name for name in ('libpthread.so.0','libc.so.6','libdl.so.2','libgcc_s.so.1')]
    mock = work/'libmock_sif.so'
    subprocess.run(compiler+['-fPIC','-shared','-Wl,--no-undefined','-Wl,-z,noexecstack','-Wl,-soname,libmock_sif.so',
                  OLD/'src/mock_sif.c',*libs[:2],'-o',mock],check=True)
    subprocess.run(compiler+['-Wl,--dynamic-linker=/lib/ld-linux.so.3','-Wl,--export-dynamic',HERE.parent/'r127/start.S',
                   HERE/'write.c',mock,*libs,'-o',work/'write'],check=True)
    device = work/'mock_blk_burst'
    with device.open('xb') as stream:
        stream.truncate(32*1024*1024)
    command = ['qemu-arm','-cpu','cortex-a9','-L',work,'-E','LC_ALL=C','-E',f'LD_LIBRARY_PATH={work}',
               '-E','NX1_BURST_QD2_TEST=1','-E',f'NX1_BURST_TEST_DEV={device}',
               '-E',f'NX1_BURST_EXT_DEV={work}/absent','-E',f'LD_PRELOAD={library}',work/'write',work,device]
    failures = []
    for case in ('storage','write_error','middle','pause','pending'):
        result = subprocess.run(command+[case],cwd=work,capture_output=True,timeout=30)
        print(case,result.returncode,(result.stdout+result.stderr)[-400:].decode(errors='replace').strip())
        if result.returncode or b'PASS ' not in result.stdout:
            failures.append(case)
    assert not failures, failures


if __name__=='__main__':
    if not __debug__ or sys.argv[1:] not in ([],['--previous']):
        raise SystemExit('use python3 -B test_write.py [--previous]')
    previous = Path(os.environ.get('NX1_R117_DIR', './r117-build'))/SONAME
    assert digest(previous)==ORIGINAL
    with tempfile.TemporaryDirectory(dir='/dev/shm') as folder:
        run(previous if sys.argv[1:] else HERE/'build'/SONAME,Path(folder))