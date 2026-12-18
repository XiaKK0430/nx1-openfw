"""Characterize the state handed to the stubbed OEM error handler, never a real volume."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
SRC = HERE.parent/'r117/src'
INJECT = '''    reset_fs_and_inode();
    init_bh(6952U * 1024U);
    fail_directory = 1;
    assert(test_call_get_block(inode_ptr(), 0ULL, g_bh, 1) == -5);
    assert(g_lock_super_depth == 0 && g_sm_depth == 0 && g_dir_cksum_calls == 0);
    int allocated = 0;
    for (u32 cluster = 100; cluster < 155; cluster++) allocated += !!bitmap_test_clu(cluster);
    unsigned normal_start = rd32(g_ei_and_inode, 0x18);
    int normal_calls = g_alloc_calls;
    assert(rd64(g_ei_and_inode, 0x250) == 0);
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_submit_bio_calls = 0;
    fail_directory = 1;
    slong result = test_call_direct_IO(1, iocb, iovs_mix, 0LL, 8);
    int marked = 0;
    for (u32 cluster = 100; cluster < 356; cluster++) marked += !!bitmap_test_clu(cluster);
    unsigned start = rd32(g_ei_and_inode, 0x18);
    u64 size = rd64(g_ei_and_inode, 0x250);
    assert(result == -5 && g_submit_bio_calls == 0 && g_write_failed_calls == 1);
    assert(g_lock_super_depth == 0 && g_sm_depth == 0 && g_prep_mu_depth == 0);
    assert(g_mock_bio_live == 0 && g_mock_mmap_sem_depth == 0);
    for (u32 page = 0; page < MOCK_MAP_PAGES; page++)
        assert(*(int *)(g_mock_mem_map + (page << 5) + 0x10U) == 1);
    fprintf(stderr, "normal marked=%d first=%u direct result=%ld bios=%d cleanup=%d marked=%d first=%u mmu=%llu\\n",
           allocated, normal_start,
           (long)result, g_submit_bio_calls, g_write_failed_calls, marked, start, (unsigned long long)size);
    if (allocated || normal_calls || normal_start != 0xffffffffU || marked || g_alloc_calls ||
        start != 0xffffffffU || size || g_dir_cksum_calls || g_buf_modify_calls) return 23;
    fail_directory = 0;
'''


def check(previous):
    if not __debug__:
        raise RuntimeError('assertions required')
    hashes = json.loads((SRC.parent/'release-check.json').read_bytes())['src_sha256']
    for name in ('nx1_exfat_fast.c','test_exfat_fast.c'):
        assert hashlib.sha256((SRC/name).read_bytes()).hexdigest()==hashes[name]
    source = (SRC/'test_exfat_fast.c').read_text()
    module = (SRC if previous else HERE/'build')/'nx1_exfat_fast.c'
    for anchor, text in [('static void *mock_get_entry_in_dir(', 'static int fail_directory;\n'),
                         ('    *sec = g_mock_dir_sec;', '    if (fail_directory) { fail_directory = 0; return NULL; }\n'),
                         ('    /* 19 (r106). Mixed 32 MiB', INJECT)]:
        assert source.count(anchor)==1
        source = source.replace(anchor,text+anchor)
    with tempfile.TemporaryDirectory(dir='/dev/shm') as folder:
        target = Path(folder)/'probe'
        subprocess.run(['arm-linux-gnueabihf-gcc','-O2','-static','-Wall','-Wextra','-Werror',
                        '-mcpu=cortex-a9','-marm','-DNX1_EXFAT_TEST_HARNESS',module,
                        '-x','c','-','-o',target],input=source,text=True,check=True)
        result = subprocess.run(['qemu-arm',target],cwd=folder,capture_output=True,text=True,timeout=40)
        print(result.stderr[-450:].strip())
        assert result.returncode==0 and 'normal marked=' in result.stderr and 'ALL 29/29' in result.stdout, result.returncode
        print('PASS 2 directory errors and 29 inherited scenarios',hashlib.sha256(module.read_bytes()).hexdigest())


if __name__=='__main__':
    if sys.argv[1:] not in ([],['--previous']):
        raise SystemExit('use python3 -B check_exfat.py [--previous]')
    check(bool(sys.argv[1:]))