"""Build the r121 writer with checked, reversible local changes only."""
import difflib
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
BUILD = HERE/'build'
sys.path.insert(0, str(HERE.parent/'r127'))
from build127 import OLD, SRC, REPO, ORIGINAL, SONAME, digest, read, need, symbols, tools, wsl


def derive():
    frozen = read(OLD/'release-check.json')['src_sha256']
    need(all(digest(SRC/name)==value for name,value in frozen.items()), 'r117 source changed')
    source = SRC/'nx1_burst_qd2.c'
    need(digest(source)=='88009e6a3e25161736cf4c36fb7436902db3636a047a8672e7d8fd2b529df138', 'writer changed')
    baseline = source.read_bytes()
    changes = [
        (b'int skip_io, int reserved_fallback,', b'int skip_io, int reserved_fallback, const char *path,'),
        (b'aborted_mid, reserve, pool_gen,', b'aborted_mid, reserve, path_ok ? path : NULL, pool_gen,'),
        (b'    if (reserved_fallback) {\n        release_fallback_reservation();', b'''    if (reserved_fallback) {
        if (!ok && path && op->chunk_index > 0U && op->chunk_index < op->total_chunks) {
            pthread_mutex_lock(&g_q_mu);
            record_aborted_path_locked(path);
            pthread_mutex_unlock(&g_q_mu);
        }
        release_fallback_reservation();'''),
        (b'static int         g_sync_deferred          = 0;', b'''static int         g_sync_deferred          = 0;
static uint64_t    g_sync_file_boundary     = 0;'''),
        (b'            g_sync_deferred = 1;', b'''            g_sync_deferred = 1;
            g_sync_file_boundary = g_next_file_seq;'''),
        (b'            if (is_fully_idle && g_sync_deferred) {', b'''            int waiting_for_data = 0;
            if (g_sync_deferred && g_next_cb_seq >= g_sync_file_boundary &&
                g_active_writers == 1 && g_next_file_seq == g_next_cb_seq + 1 &&
                !g_fallback_active && !g_cb_active && !g_draining_unmap) {
                const file_job_t *head = &g_jobs[g_next_cb_seq & JOB_RING_MASK];
                waiting_for_data = head->in_use && head->seq == g_next_cb_seq && head->assigned &&
                                   !head->failed && !head->aborted && head->written > 0 &&
                                   head->written == head->pushed && head->pushed < head->total_chunks;
            }
            if ((is_fully_idle || waiting_for_data) && g_sync_deferred && !g_sync_in_progress) {'''),
        (b'            j->written += n;', b'''            j->written += n;
            if (!is_final_batch && !j->failed && j->written == j->pushed &&
                g_sync_deferred && j->seq >= g_sync_file_boundary) {
                g_sync_defer_since_ns = mono_ns();
                pthread_cond_broadcast(&g_q_cv);
            }''')]
    result = baseline
    for before, after in changes:
        need(result.count(before)==1 and after not in result, 'ambiguous edit: '+repr(before))
        result = result.replace(before, after)
    restored = result
    for before, after in reversed(changes):
        restored = restored.replace(after, before)
    need(restored==baseline and b'nx1-r127' not in result, 'unexpected changes')
    delta = difflib.diff_bytes(difflib.unified_diff,baseline.splitlines(True),result.splitlines(True),
                               b'r117/nx1_burst_qd2.c',b'r128/nx1_burst_qd2.c')
    return result, b''.join(delta)


def build():
    need(os.name=='nt' and __debug__ and not (HERE/'package.json').exists(),'frozen or wrong host')
    source, delta = derive()
    old = Path(os.environ.get('NX1_R117_DIR', './r117-build'))/SONAME
    need(digest(old)==ORIGINAL, 'wrong reference library')
    BUILD.mkdir(exist_ok=True)
    (BUILD/'nx1_burst_qd2.c').write_bytes(source)
    (BUILD/'source.diff').write_bytes(delta)
    with patch.object(tools,'BIAS_DIR',BUILD):
        binary = tools.compile_burst_qd2_so(REPO,BUILD)
    target = BUILD/SONAME
    need(binary==target.read_bytes() and digest(target)!=ORIGINAL, 'wrong ELF')
    entries = symbols(target)
    need(entries==symbols(old), 'dynamic ABI changed')
    print('ARM',len(binary),digest(target),len(entries),'dynamic entries match',flush=True)
    output = wsl('python3','-B','../r128/test_write.py')
    print(output.strip())
    bound = ['build128.py','test_write.py','write.c','build/nx1_burst_qd2.c','build/source.diff',
             '../r127/start.S','../r127/build127.py','../r127/test_switch.py','../r117/release-check.json']
    report = dict(old=ORIGINAL,sha256=digest(target),bytes=len(binary),dynamic_symbols=len(entries),
                  inputs={name:digest(HERE/name) for name in bound}, tests=output.splitlines())
    (HERE/'library.json').write_text(json.dumps(report,indent=2)+'\n',encoding='ascii',newline='\n')


if __name__=='__main__':
    build()