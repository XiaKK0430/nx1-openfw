/*
 * test_burst_qd2.c - Full ARM32 glibc-2.13 LD_PRELOAD behavioral test for
 * libnx1_burst_qd2.so using exact libsif.so binary layout & symbol names.
 *
 * Compiled as a dynamic ARM32 softfp binary linked against NX1's real
 * libc.so.6/libpthread.so.0/libdl.so.2 and executed under qemu-arm -L rootfs2
 * with -E LD_PRELOAD=libnx1_burst_qd2.so!
 */
#define _GNU_SOURCE
#include <assert.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <sys/wait.h>
#include <unistd.h>

/* Exact libsif.so symbols imported from libmock_sif.so (overridden by LD_PRELOAD!) */
extern sem_t _ZN7DscJPEG13m_semFileSaveE;
extern int g_mock_fallback_operate;
extern int g_mock_fallback_write;
extern int g_mock_dtor_calls;
extern int g_mock_delete_calls;
extern int g_mock_cap_still_calls;
extern int g_mock_run_cap_calls;
extern void *g_mock_run_cap_last;
extern int g_mock_sync_calls;
typedef void (*mock_run_cap_hook_t)(void *self);
extern mock_run_cap_hook_t g_mock_run_cap_hook;
extern int      g_mock_copy_img_calls;
extern uint32_t g_mock_copy_enc_type;
extern uint32_t g_mock_copy_main_addr;
extern uint32_t g_mock_copy_main_size;
extern uint32_t g_mock_copy_scr_addr;
extern uint32_t g_mock_copy_scr_size;
extern uint32_t g_mock_copy_raw_addr;
extern uint32_t g_mock_copy_raw_size;
extern uint32_t g_mock_copy_main_w;
extern uint32_t g_mock_copy_main_h;
extern void    *g_mock_copy_last_gps;

extern uint32_t mock_sif_get_chunk_size(void);
extern int      mock_sif_open_burst(const char *p);
extern void    *mock_sif_mmap_burst(int fd);
extern int      mock_sif_munmap_burst(void *p);
extern int      mock_sif_sem_init(void);
extern void    *mock_sif_get_wbuf(void);
extern void     mock_sif_operate(void *fh, void *buf);
extern int      mock_sif_call_capture_still(void);
extern int      mock_sif_call_capture_still_type(uint32_t cap_type);
extern void     mock_sif_call_run_from_capture(void *self);
extern void     mock_sif_call_copy_img_data(void *self, void *vec_ptr, void *gps_ptr);
extern void     mock_sif_call_sync(void);
extern void     _ZN7DscJPEG12fileSaveDoneEv(void);

struct sif_chunk {
    void     *ptr;
    uint32_t  len;
    uint8_t   flag0;
    uint8_t   flag1;
    uint8_t   pad[2];
};

typedef void (*fn_done_cb_t)(void *img_buf, int a, int b);
typedef void (*fn_void_t)(void);

struct sif_file_op {
    struct sif_chunk *vec_begin;
    struct sif_chunk *vec_end;
    struct sif_chunk *vec_cap;
    const char       *path_cstr;
    uint32_t          total_chunks;
    uint32_t          chunk_index;
    fn_done_cb_t      done_cb;
    /* test-only backing storage appended after libsif fields */
    struct sif_chunk  chunk_storage;
    char              path_buf[256];
};

struct mock_img_buf {
    uint8_t             pad[0x2c];
    struct sif_file_op *op;
    int                 file_id;
    uint32_t            expected_seed;
    size_t              expected_len;
    size_t              final_chunk_off;
    size_t              final_chunk_len;
};

struct mock_fh {
    uint8_t   pad[0x48];
    uint8_t   storage_exception;
    uint8_t   pad2[3];
    fn_void_t write_done_cb;
};

/* Done callback tracker: verifies strict in-order non-concurrent invocation
 * AND verifies final chunk's /dev/blk_burst slot is still intact (0 UAF!). */
static pthread_mutex_t g_cb_chk_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t  g_cb_chk_cv = PTHREAD_COND_INITIALIZER;
static int g_cb_depth = 0;
static pthread_t g_cb_owner;
static int g_cb_count = 0;
static int g_cb_order[128];
static struct mock_fh *g_reent_fh = NULL;
static int g_reent_triggered = 0;

static void fill_deterministic(uint8_t *dst, size_t off, size_t len, uint32_t seed);

static void on_file_done(void *img_buf, int a, int b) {
    struct mock_img_buf *m = (struct mock_img_buf *)img_buf;
    assert(a == 0 && b == 0);
    pthread_mutex_lock(&g_cb_chk_mu);
    if (g_cb_depth > 0) {
        assert(pthread_equal(g_cb_owner, pthread_self())); /* NEVER concurrent across threads! */
    } else {
        g_cb_owner = pthread_self();
    }
    g_cb_depth++;
    pthread_mutex_unlock(&g_cb_chk_mu);

    /* Verify final chunk slot STILL contains intact bytes while done_cb executes! */
    if (m->op && m->final_chunk_len > 0) {
        size_t chk = (m->final_chunk_len > 4096U) ? 4096U : m->final_chunk_len;
        uint8_t expect[4096];
        fill_deterministic(expect, m->final_chunk_off, chk, m->expected_seed);
        assert(memcmp(m->op->vec_begin[0].ptr, expect, chk) == 0);
    }
    usleep(500);
    pthread_mutex_lock(&g_cb_chk_mu);
    assert(g_cb_count < 128);
    g_cb_order[g_cb_count++] = m->file_id;
    pthread_cond_broadcast(&g_cb_chk_cv);
    pthread_mutex_unlock(&g_cb_chk_mu);

    /* Re-entrancy test: on file_id 60, re-enter operate() with a non-burst fallback
     * while file_id 61 is still queued/writing -> MUST NOT deadlock! */
    if (m->file_id == 60 && g_reent_fh && !g_reent_triggered) {
        g_reent_triggered = 1;
        static uint8_t reent_heap[4096];
        struct mock_img_buf *rmb = calloc(1, sizeof(*rmb));
        struct sif_file_op  *rop = calloc(1, sizeof(*rop));
        assert(rmb && rop);
        rop->chunk_storage.ptr = reent_heap;
        rop->chunk_storage.len = sizeof(reent_heap);
        rop->vec_begin = &rop->chunk_storage;
        rop->vec_end   = &rop->chunk_storage + 1;
        rop->vec_cap   = &rop->chunk_storage + 1;
        snprintf(rop->path_buf, sizeof(rop->path_buf), "/tmp/reent.jpg");
        rop->path_cstr    = rop->path_buf;
        rop->total_chunks = 1;
        rop->chunk_index  = 1;
        rmb->op           = rop;
        mock_sif_operate(g_reent_fh, rmb);
    }

    pthread_mutex_lock(&g_cb_chk_mu);
    g_cb_depth--;
    pthread_mutex_unlock(&g_cb_chk_mu);
}

static void fill_deterministic(uint8_t *dst, size_t off, size_t len, uint32_t seed) {
    uint32_t *w = (uint32_t *)dst;
    size_t nwords = len >> 2;
    size_t base_w = off >> 2;
    for (size_t i = 0; i < nwords; i++) {
        w[i] = seed ^ (uint32_t)((base_w + i) * 2654435761U);
    }
    for (size_t i = nwords << 2; i < len; i++) {
        dst[i] = (uint8_t)((seed + off + i) & 0xffU);
    }
}

static void verify_file_exact(const char *path, size_t raw_len, uint32_t seed) {
    size_t aligned = (raw_len + 4095U) & ~4095U;
    int fd = open(path, O_RDONLY);
    assert(fd >= 0);
    off_t fsz = lseek(fd, 0, SEEK_END);
    assert(fsz >= 0 && (size_t)fsz == aligned);
    uint8_t *rb = malloc(1024U * 1024U);
    uint8_t *ex = malloc(1024U * 1024U);
    assert(rb && ex);
    size_t off = 0;
    while (off < raw_len) {
        size_t want = (raw_len - off > 1024U * 1024U) ? (1024U * 1024U) : (raw_len - off);
        ssize_t n = pread(fd, rb, want, (off_t)off);
        assert(n == (ssize_t)want);
        fill_deterministic(ex, off, want, seed);
        assert(memcmp(rb, ex, want) == 0);
        off += want;
    }
    if (aligned > raw_len) {
        size_t tail = aligned - raw_len;
        ssize_t n = pread(fd, rb, tail, (off_t)raw_len);
        assert(n == (ssize_t)tail);
        memset(ex, 0, tail);
        assert(memcmp(rb, ex, tail) == 0); /* 4K tail MUST be zero-padded! */
    }
    free(rb);
    free(ex);
    close(fd);
}

static void submit_one_chunk(struct mock_fh *fh, const char *path, size_t off,
                             size_t this_len, uint32_t idx, uint32_t total,
                             int file_id, uint32_t seed, size_t raw_len) {
    assert(sem_wait(&_ZN7DscJPEG13m_semFileSaveE) == 0);
    uint8_t *slot = (uint8_t *)mock_sif_get_wbuf();
    assert(slot != NULL);

    if (this_len > 0) {
        fill_deterministic(slot, off, this_len, seed);
    }
    /* Deliberately poison 4K tail with 0xCC to prove libnx1_burst_qd2 zero-fills it! */
    size_t aligned = (this_len + 4095U) & ~4095U;
    if (aligned > this_len) memset(slot + this_len, 0xCC, aligned - this_len);

    struct mock_img_buf *mb = calloc(1, sizeof(*mb));
    struct sif_file_op  *op = calloc(1, sizeof(*op));
    assert(mb && op);
    op->chunk_storage.ptr = slot;
    op->chunk_storage.len = (uint32_t)this_len;
    op->vec_begin = &op->chunk_storage;
    op->vec_end   = &op->chunk_storage + 1;
    op->vec_cap   = &op->chunk_storage + 1;
    snprintf(op->path_buf, sizeof(op->path_buf), "%s", path);
    op->path_cstr    = op->path_buf;
    op->total_chunks = total;
    op->chunk_index  = idx;
    op->done_cb      = on_file_done;

    mb->op              = op;
    mb->file_id         = file_id;
    mb->expected_seed   = seed;
    mb->expected_len    = raw_len;
    mb->final_chunk_off = off;
    mb->final_chunk_len = this_len;

    mock_sif_operate(fh, mb);
}

static void submit_file(struct mock_fh *fh, const char *path, size_t raw_len,
                        int file_id, uint32_t seed, int set_exc_after_chunk) {
    uint32_t cs = mock_sif_get_chunk_size();
    uint32_t total = (uint32_t)(raw_len / cs) + 1U; /* exact libsif.so formula! */
    size_t off = 0;
    for (uint32_t idx = 1; idx <= total; idx++) {
        size_t this_len = (raw_len - off > cs) ? cs : (raw_len - off);
        if (set_exc_after_chunk > 0 && (int)idx == set_exc_after_chunk) {
            fh->storage_exception = 1;
        }
        submit_one_chunk(fh, path, off, this_len, idx, total, file_id, seed, raw_len);
        off += this_len;
    }
}

static void wait_cb_count(int target) {
    pthread_mutex_lock(&g_cb_chk_mu);
    while (g_cb_count < target) pthread_cond_wait(&g_cb_chk_cv, &g_cb_chk_mu);
    pthread_mutex_unlock(&g_cb_chk_mu);
}

static void wait_sem_val(int want) {
    int sval = 0;
    for (int w = 0; w < 300; w++) {
        assert(sem_getvalue(&_ZN7DscJPEG13m_semFileSaveE, &sval) == 0);
        if (sval == want) return;
        usleep(10000);
    }
    fprintf(stderr, "wait_sem_val(%d) timed out at %d\n", want, sval);
    assert(sval == want);
}

static void wait_sem_8(void) { wait_sem_val(8); }

static pthread_mutex_t g_batch_test_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_batch_test_cv = PTHREAD_COND_INITIALIZER;
static int g_batch_test_active;
static int g_supply_first_pair;
static int g_leader_entered;
static int g_release_leader;
static int g_follower_waiting;
static size_t g_follower_first_bytes;
static int g_follower_writev_calls;

ssize_t writev(int fd, const struct iovec *iov, int iov_count) {
    pthread_mutex_lock(&g_batch_test_mu);
    if (g_batch_test_active) {
        if (!g_leader_entered) {
            g_leader_entered = 1;
            pthread_cond_broadcast(&g_batch_test_cv);
            while (!g_release_leader) pthread_cond_wait(&g_batch_test_cv, &g_batch_test_mu);
        } else {
            size_t tot = 0;
            for (int index = 0; index < iov_count; index++) {
                tot += iov[index].iov_len;
            }
            if (g_follower_first_bytes == 0) {
                g_follower_first_bytes = tot;
            }
            g_follower_writev_calls++;
            pthread_cond_broadcast(&g_batch_test_cv);
        }
    }
    pthread_mutex_unlock(&g_batch_test_mu);
    return syscall(SYS_writev, fd, iov, iov_count);
}

int observe_batch_wait(pthread_cond_t *cond, pthread_mutex_t *mutex,
                       const struct timespec *deadline) __asm__("pthread_cond_timedwait");

int observe_batch_wait(pthread_cond_t *cond, pthread_mutex_t *mutex,
                       const struct timespec *deadline) {
    pthread_mutex_lock(&g_batch_test_mu);
    int first_wait = g_batch_test_active && g_leader_entered &&
                     !g_follower_waiting && g_follower_first_bytes == 0;
    if (first_wait) {
        g_follower_waiting = 1;
        pthread_cond_broadcast(&g_batch_test_cv);
    }
    int wait_for_producer = first_wait && g_supply_first_pair;
    pthread_mutex_unlock(&g_batch_test_mu);
    if (wait_for_producer) return pthread_cond_wait(cond, mutex);
    typedef int (*timedwait_fn)(pthread_cond_t *, pthread_mutex_t *, const struct timespec *);
    timedwait_fn real_timedwait = (timedwait_fn)dlsym(RTLD_NEXT, "pthread_cond_timedwait");
    assert(real_timedwait != NULL);
    return real_timedwait(cond, mutex, deadline);
}

static void test_first_batch_overlap(struct mock_fh *fh, const char *test_dir,
                                     uint32_t cs, int supply_five) {
    char leader_path[256], follower_path[256];
    snprintf(leader_path, sizeof(leader_path), "%s/BATCH_LEADER.JPG", test_dir);
    snprintf(follower_path, sizeof(follower_path), "%s/BATCH_FOLLOWER.SRW", test_dir);
    /* Realistic R17 sizes: 3-chunk JPG (8.42 MiB) + 9-chunk SRW (32.64 MiB) */
    const size_t leader_bytes = 2U * cs + 442368U;
    const size_t follower_bytes = 8U * cs + 655360U;
    const uint32_t leader_seed = 0x80808080U;
    const uint32_t follower_seed = 0x81818181U;
    const int original_callbacks = g_cb_count;
    pthread_mutex_lock(&g_batch_test_mu);
    g_supply_first_pair = supply_five;
    g_leader_entered = g_release_leader = g_follower_waiting = 0;
    g_follower_first_bytes = 0;
    g_follower_writev_calls = 0;
    g_batch_test_active = 1;
    pthread_mutex_unlock(&g_batch_test_mu);

    submit_file(fh, leader_path, leader_bytes, 80, leader_seed, 0);
    pthread_mutex_lock(&g_batch_test_mu);
    while (!g_leader_entered) pthread_cond_wait(&g_batch_test_cv, &g_batch_test_mu);
    pthread_mutex_unlock(&g_batch_test_mu);

    submit_one_chunk(fh, follower_path, 0, cs, 1, 9, 81, follower_seed, follower_bytes);
    if (supply_five) {
        pthread_mutex_lock(&g_batch_test_mu);
        while (!g_follower_waiting && g_follower_first_bytes == 0) {
            pthread_cond_wait(&g_batch_test_cv, &g_batch_test_mu);
        }
        pthread_mutex_unlock(&g_batch_test_mu);
        for (uint32_t idx = 2; idx <= 5; idx++) {
            submit_one_chunk(fh, follower_path, (idx - 1U) * cs, cs, idx, 9, 81,
                             follower_seed, follower_bytes);
        }
    }

    pthread_mutex_lock(&g_batch_test_mu);
    while (g_follower_first_bytes == 0) pthread_cond_wait(&g_batch_test_cv, &g_batch_test_mu);
    size_t first_bytes = g_follower_first_bytes;
    int saw_coalesce_wait = g_follower_waiting;
    g_batch_test_active = 0;
    g_release_leader = 1;
    pthread_cond_broadcast(&g_batch_test_cv);
    pthread_mutex_unlock(&g_batch_test_mu);
    size_t expected_bytes = (supply_five ? 20U : 4U) * 1024U * 1024U;
    if (!saw_coalesce_wait || first_bytes != expected_bytes) {
        fprintf(stderr, "overlapped RAW first write: %zu bytes, expected %zu; saw wait=%d\n",
                first_bytes, expected_bytes, saw_coalesce_wait);
        abort();
    }

    uint32_t start_idx = supply_five ? 6U : 2U;
    for (uint32_t idx = start_idx; idx <= 9; idx++) {
        size_t off = (size_t)(idx - 1U) * cs;
        size_t len = (follower_bytes - off > cs) ? cs : (follower_bytes - off);
        submit_one_chunk(fh, follower_path, off, len, idx, 9, 81, follower_seed, follower_bytes);
    }
    wait_cb_count(original_callbacks + 2);
    wait_sem_8();
    verify_file_exact(leader_path, leader_bytes, leader_seed);
    verify_file_exact(follower_path, follower_bytes, follower_seed);
    assert(unlink(leader_path) == 0 && unlink(follower_path) == 0);
}

/* Regression test for r100 bug: leader holds 5 slots (e.g. 10-chunk SRW final batch),
 * follower is a 3-chunk JPG (8.42 MiB). Producer checks out the 8th (LAST) slot via
 * getWriteBuffer() -> g_free_slots==0, g_in_copy_slots==1! Deterministically wait
 * until worker enters pthread_cond_timedwait (proving it checked free==0, in_copy==1
 * and did NOT prematurely split!) before pushing chunk 3 -> MUST emit 1 writev! */
static void test_last_slot_in_copy_coalescing(struct mock_fh *fh, const char *test_dir, uint32_t cs) {
    char leader_path[256], jpg_path[256];
    snprintf(leader_path, sizeof(leader_path), "%s/INCOPY_LEADER.SRW", test_dir);
    snprintf(jpg_path, sizeof(jpg_path), "%s/INCOPY_FOLLOWER.JPG", test_dir);
    const size_t leader_bytes = 4U * cs + 655360U; /* 5 chunks -> holds 5 slots */
    const size_t jpg_bytes    = 2U * cs + 442368U; /* 3 chunks -> needs all 3 remaining slots */
    const uint32_t lseed = 0x91919191U, jseed = 0x92929292U;
    const int cb0 = g_cb_count;

    pthread_mutex_lock(&g_batch_test_mu);
    g_supply_first_pair = 1; /* trap worker deterministically inside observe_batch_wait */
    g_leader_entered = g_release_leader = g_follower_waiting = 0;
    g_follower_first_bytes = 0;
    g_follower_writev_calls = 0;
    g_batch_test_active = 1;
    pthread_mutex_unlock(&g_batch_test_mu);

    submit_file(fh, leader_path, leader_bytes, 82, lseed, 0);
    pthread_mutex_lock(&g_batch_test_mu);
    while (!g_leader_entered) pthread_cond_wait(&g_batch_test_cv, &g_batch_test_mu);
    pthread_mutex_unlock(&g_batch_test_mu);

    /* Grab ALL 3 remaining slots BEFORE pushing chunk 1/2 so g_free_slots == 0
     * BEFORE the worker even wakes up for chunk 1! */
    uint8_t *s1, *s2, *s3;
    assert(sem_wait(&_ZN7DscJPEG13m_semFileSaveE) == 0);
    s1 = (uint8_t *)mock_sif_get_wbuf();
    assert(sem_wait(&_ZN7DscJPEG13m_semFileSaveE) == 0);
    s2 = (uint8_t *)mock_sif_get_wbuf();
    assert(sem_wait(&_ZN7DscJPEG13m_semFileSaveE) == 0);
    s3 = (uint8_t *)mock_sif_get_wbuf();
    assert(s1 && s2 && s3);

    /* Push chunks 1 & 2 while s3 is STILL checked out (g_free_slots==0, g_in_copy_slots==1!) */
    for (uint32_t idx = 1; idx <= 2; idx++) {
        uint8_t *sp = (idx == 1) ? s1 : s2;
        size_t off = (size_t)(idx - 1U) * cs;
        fill_deterministic(sp, off, cs, jseed);
        struct mock_img_buf *mb = calloc(1, sizeof(*mb));
        struct sif_file_op  *op = calloc(1, sizeof(*op));
        assert(mb && op);
        op->chunk_storage.ptr = sp;
        op->chunk_storage.len = cs;
        op->vec_begin = &op->chunk_storage;
        op->vec_end   = &op->chunk_storage + 1;
        op->vec_cap   = &op->chunk_storage + 1;
        snprintf(op->path_buf, sizeof(op->path_buf), "%s", jpg_path);
        op->path_cstr = op->path_buf;
        op->total_chunks = 3;
        op->chunk_index = idx;
        op->done_cb = on_file_done;
        mb->op = op; mb->file_id = 83; mb->expected_seed = jseed;
        mb->expected_len = jpg_bytes; mb->final_chunk_off = off; mb->final_chunk_len = cs;
        mock_sif_operate(fh, mb);
    }

    /* Wait deterministically for worker to enter coalesce wait (with g_free==0, g_in_copy==1!) */
    pthread_mutex_lock(&g_batch_test_mu);
    while (!g_follower_waiting && g_follower_first_bytes == 0) {
        pthread_cond_wait(&g_batch_test_cv, &g_batch_test_mu);
    }
    int entered_wait_at_zero_free = g_follower_waiting && (g_follower_first_bytes == 0);
    pthread_mutex_unlock(&g_batch_test_mu);
    assert(entered_wait_at_zero_free);

    /* Now deliver chunk 3 from s3 -> wakes worker & emits ALL 3 chunks in 1 writev! */
    fill_deterministic(s3, 2U * cs, jpg_bytes - 2U * cs, jseed);
    struct mock_img_buf *mb3 = calloc(1, sizeof(*mb3));
    struct sif_file_op  *op3 = calloc(1, sizeof(*op3));
    assert(mb3 && op3);
    op3->chunk_storage.ptr = s3;
    op3->chunk_storage.len = (uint32_t)(jpg_bytes - 2U * cs);
    op3->vec_begin = &op3->chunk_storage;
    op3->vec_end   = &op3->chunk_storage + 1;
    op3->vec_cap   = &op3->chunk_storage + 1;
    snprintf(op3->path_buf, sizeof(op3->path_buf), "%s", jpg_path);
    op3->path_cstr    = op3->path_buf;
    op3->total_chunks = 3;
    op3->chunk_index  = 3;
    op3->done_cb      = on_file_done;
    mb3->op              = op3;
    mb3->file_id         = 83;
    mb3->expected_seed   = jseed;
    mb3->expected_len    = jpg_bytes;
    mb3->final_chunk_off = 2U * cs;
    mb3->final_chunk_len = jpg_bytes - 2U * cs;
    mock_sif_operate(fh, mb3);

    pthread_mutex_lock(&g_batch_test_mu);
    while (g_follower_first_bytes == 0) pthread_cond_wait(&g_batch_test_cv, &g_batch_test_mu);
    size_t got_bytes = g_follower_first_bytes;
    int got_calls = g_follower_writev_calls;
    g_batch_test_active = 0;
    g_release_leader = 1;
    pthread_cond_broadcast(&g_batch_test_cv);
    pthread_mutex_unlock(&g_batch_test_mu);

    size_t exp_aligned = (jpg_bytes + 4095U) & ~4095U;
    if (got_bytes != exp_aligned || got_calls != 1) {
        fprintf(stderr, "last-slot in_copy JPG split! first=%zu exp=%zu calls=%d\n",
                got_bytes, exp_aligned, got_calls);
        abort();
    }
    wait_cb_count(cb0 + 2);
    wait_sem_8();
    verify_file_exact(leader_path, leader_bytes, lseed);
    verify_file_exact(jpg_path, jpg_bytes, jseed);
    assert(unlink(leader_path) == 0 && unlink(jpg_path) == 0);
}

/* Deadlock/no-wait proof for RAW-only overlap: leader holds 4 slots, follower is a
 * 9-chunk SRW (want_n=5) that pushes all 4 remaining chunks (all 8 slots busy,
 * g_free==0, g_in_copy==0). Worker MUST break out immediately (never timing out
 * in observe_batch_wait — verified via g_supply_first_pair=1 which would hang forever
 * if the worker entered timedwait after chunk 4, plus elapsed wall < 15 ms)! */
static void test_zero_free_zero_incopy_immediate(struct mock_fh *fh, const char *test_dir, uint32_t cs) {
    char leader_path[256], srw_path[256];
    snprintf(leader_path, sizeof(leader_path), "%s/RAW_LEADER.SRW", test_dir);
    snprintf(srw_path, sizeof(srw_path), "%s/RAW_FOLLOWER.SRW", test_dir);
    const size_t leader_bytes = 3U * cs + 655360U;  /* 4 chunks -> holds 4 slots */
    const size_t srw_bytes    = 8U * cs + 655360U;  /* 9 chunks -> want_n=5, only 4 free */
    const uint32_t lseed = 0x93939393U, sseed = 0x94949494U;
    const int cb0 = g_cb_count;

    pthread_mutex_lock(&g_batch_test_mu);
    g_supply_first_pair = 0;
    g_leader_entered = g_release_leader = g_follower_waiting = 0;
    g_follower_first_bytes = 0;
    g_follower_writev_calls = 0;
    g_batch_test_active = 1;
    pthread_mutex_unlock(&g_batch_test_mu);

    submit_file(fh, leader_path, leader_bytes, 84, lseed, 0);
    pthread_mutex_lock(&g_batch_test_mu);
    while (!g_leader_entered) pthread_cond_wait(&g_batch_test_cv, &g_batch_test_mu);
    pthread_mutex_unlock(&g_batch_test_mu);

    for (uint32_t idx = 1; idx <= 4; idx++) {
        submit_one_chunk(fh, srw_path, (idx - 1U) * cs, cs, idx, 9, 85, sseed, srw_bytes);
    }
    struct { int32_t tv_sec; int32_t tv_nsec; } t0 = {0, 0}, t1 = {0, 0};
    syscall(SYS_clock_gettime, 1 /* CLOCK_MONOTONIC */, &t0);

    pthread_mutex_lock(&g_batch_test_mu);
    while (g_follower_first_bytes == 0) pthread_cond_wait(&g_batch_test_cv, &g_batch_test_mu);
    syscall(SYS_clock_gettime, 1 /* CLOCK_MONOTONIC */, &t1);
    size_t got_bytes = g_follower_first_bytes;
    g_batch_test_active = 0;
    g_release_leader = 1;
    pthread_cond_broadcast(&g_batch_test_cv);
    pthread_mutex_unlock(&g_batch_test_mu);

    long dt_ms = (long)(t1.tv_sec - t0.tv_sec) * 1000L + (t1.tv_nsec - t0.tv_nsec) / 1000000L;
    if (got_bytes != 4U * cs || dt_ms >= 15L) {
        fprintf(stderr, "RAW-only 4-free overlap wrote %zu bytes in %ld ms (expected %u in <15ms)\n",
                got_bytes, dt_ms, 4U * cs);
        abort();
    }
    for (uint32_t idx = 5; idx <= 9; idx++) {
        size_t off = (size_t)(idx - 1U) * cs;
        size_t len = (srw_bytes - off > cs) ? cs : (srw_bytes - off);
        submit_one_chunk(fh, srw_path, off, len, idx, 9, 85, sseed, srw_bytes);
    }
    wait_cb_count(cb0 + 2);
    wait_sem_8();
    verify_file_exact(leader_path, leader_bytes, lseed);
    verify_file_exact(srw_path, srw_bytes, sseed);
    assert(unlink(leader_path) == 0 && unlink(srw_path) == 0);
}

/* 12-slot (48 MiB) test: 3-chunk JPG (8.42 MiB) + 9-chunk SRW (32.66 MiB) = 12 slots!
 * Proves lazy attach (8 -> 12 on first write), ALL 9 SRW chunks coalesced into ONE single
 * writev(34,246,656 B) while JPG is writing, byte-exact data across both base+ext pools,
 * idle auto-detach (12 -> 8), and seamless re-attach (8 -> 12) on the next burst! */
static void test_ext_12slot_full_srw_and_idle_detach(struct mock_fh *fh, const char *test_dir,
                                                     const char *burst_dev, uint32_t cs) {
    char ext_dev[256];
    snprintf(ext_dev, sizeof(ext_dev), "%s/mock_burst_ext", test_dir);
    int efd = open64(ext_dev, O_RDWR | O_CREAT | O_TRUNC, 0600);
    assert(efd >= 0);
    assert(ftruncate(efd, 16 * 1024 * 1024) == 0);
    close(efd);

    assert(setenv("NX1_BURST_EXT_DEV", ext_dev, 1) == 0);
    assert(setenv("NX1_BURST_EXT_IDLE_MS", "150", 1) == 0);

    int bfd = mock_sif_open_burst(burst_dev);
    assert(bfd >= 0);
    void *base = mock_sif_mmap_burst(bfd);
    assert(base != MAP_FAILED);
    assert(mock_sif_sem_init() == 0);
    int sval = 0;
    /* Before first SD write, ext pool MUST NOT be attached yet (0 B at boot/hibernation)! */
    assert(sem_getvalue(&_ZN7DscJPEG13m_semFileSaveE, &sval) == 0 && sval == 8);

    char jpg_path[256], srw_path[256];
    snprintf(jpg_path, sizeof(jpg_path), "%s/EXT12_LEADER.JPG", test_dir);
    snprintf(srw_path, sizeof(srw_path), "%s/EXT12_FOLLOWER.SRW", test_dir);
    const size_t jpg_bytes = 2U * cs + 442368U; /* 3 chunks (8.42 MiB) */
    const size_t srw_bytes = 8U * cs + 655360U; /* 9 chunks (32.66 MiB = 34,246,656 B) */
    const uint32_t jseed = 0xa1a1a1a1U, sseed = 0xa2a2a2a2U;
    const int cb0 = g_cb_count;

    pthread_mutex_lock(&g_batch_test_mu);
    g_supply_first_pair = 1; /* deterministically hold worker in coalesce wait */
    g_leader_entered = g_release_leader = g_follower_waiting = 0;
    g_follower_first_bytes = 0;
    g_follower_writev_calls = 0;
    g_batch_test_active = 1;
    pthread_mutex_unlock(&g_batch_test_mu);

    submit_file(fh, jpg_path, jpg_bytes, 90, jseed, 0);
    pthread_mutex_lock(&g_batch_test_mu);
    while (!g_leader_entered) pthread_cond_wait(&g_batch_test_cv, &g_batch_test_mu);
    pthread_mutex_unlock(&g_batch_test_mu);

    /* Submit chunk 1 of 9-chunk SRW -> worker waits for ALL 9 chunks! */
    submit_one_chunk(fh, srw_path, 0, cs, 1, 9, 91, sseed, srw_bytes);
    pthread_mutex_lock(&g_batch_test_mu);
    while (!g_follower_waiting && g_follower_first_bytes == 0) {
        pthread_cond_wait(&g_batch_test_cv, &g_batch_test_mu);
    }
    pthread_mutex_unlock(&g_batch_test_mu);

    /* Deliver chunks 2..9 (uses slots 3..11 across BOTH /dev/blk_burst AND /dev/nx1_burst_ext!) */
    for (uint32_t idx = 2; idx <= 9; idx++) {
        size_t off = (size_t)(idx - 1U) * cs;
        size_t len = (srw_bytes - off > cs) ? cs : (srw_bytes - off);
        submit_one_chunk(fh, srw_path, off, len, idx, 9, 91, sseed, srw_bytes);
    }

    pthread_mutex_lock(&g_batch_test_mu);
    while (g_follower_first_bytes == 0) pthread_cond_wait(&g_batch_test_cv, &g_batch_test_mu);
    size_t got_bytes = g_follower_first_bytes;
    int got_calls = g_follower_writev_calls;
    g_batch_test_active = 0;
    g_release_leader = 1;
    pthread_cond_broadcast(&g_batch_test_cv);
    pthread_mutex_unlock(&g_batch_test_mu);

    size_t exp_srw_aligned = (srw_bytes + 4095U) & ~4095U;
    if (got_bytes != exp_srw_aligned || got_calls != 1) {
        fprintf(stderr, "12-slot full SRW split! got=%zu exp=%zu calls=%d\n",
                got_bytes, exp_srw_aligned, got_calls);
        abort();
    }
    wait_cb_count(cb0 + 2);
    verify_file_exact(jpg_path, jpg_bytes, jseed);
    verify_file_exact(srw_path, srw_bytes, sseed);
    assert(unlink(jpg_path) == 0 && unlink(srw_path) == 0);

    /* Idle auto-detach: after >150 ms idle, Worker 0 MUST release 16 MiB ext pool (sem 12 -> 8)! */
    wait_sem_val(8);

    /* Re-attach on next burst (8 -> 12): verify 2nd heavy pair works seamlessly! */
    submit_file(fh, jpg_path, jpg_bytes, 92, 0xa3a3a3a3U, 0);
    submit_file(fh, srw_path, srw_bytes, 93, 0xa4a4a4a4U, 0);
    wait_cb_count(cb0 + 4);
    verify_file_exact(jpg_path, jpg_bytes, 0xa3a3a3a3U);
    verify_file_exact(srw_path, srw_bytes, 0xa4a4a4a4U);
    assert(unlink(jpg_path) == 0 && unlink(srw_path) == 0);

    /* Wait for clean munmap while ext pool is attached (tests joint 32+16 MiB teardown) */
    assert(mock_sif_munmap_burst(base) == 0);
    close(bfd);
    unsetenv("NX1_BURST_EXT_DEV");
    unsetenv("NX1_BURST_EXT_IDLE_MS");
    unlink(ext_dev);
}

/* r104 14-slot (56 MiB) test: proves
 *   1) Dynamic 6-chunk (24 MiB) lazy attach (sem 8 -> 14),
 *   2) Base-first slot selection (first 8 getWriteBuffer calls ALWAYS land inside
 *      [base, base+32M), and slots 9..14 spill cleanly to ext),
 *   3) Idle-bus zero-delay 16 MiB (4-chunk) kickoff: when bus is idle (no leader)
 *      and 5 chunks of an 8-chunk SRW are pushed, worker submits exact 16 MiB (4 chunks,
 *      zero 4 MiB stub!) immediately without sleeping 24 ms, then completes chunks 5..8!
 *   4) Idle auto-detach from 14 -> 8! */
static void test_ext_14slot_base_first_and_idle_kickoff(struct mock_fh *fh, const char *test_dir,
                                                        const char *burst_dev, uint32_t cs) {
    char ext_dev[256];
    snprintf(ext_dev, sizeof(ext_dev), "%s/mock_burst_ext24", test_dir);
    int efd = open64(ext_dev, O_RDWR | O_CREAT | O_TRUNC, 0600);
    assert(efd >= 0);
    assert(ftruncate(efd, 24 * 1024 * 1024) == 0);
    close(efd);

    assert(setenv("NX1_BURST_EXT_DEV", ext_dev, 1) == 0);
    assert(setenv("NX1_BURST_EXT_SLOTS", "6", 1) == 0);
    assert(setenv("NX1_BURST_EXT_IDLE_MS", "150", 1) == 0);

    int bfd = mock_sif_open_burst(burst_dev);
    assert(bfd >= 0);
    uint8_t *base = (uint8_t *)mock_sif_mmap_burst(bfd);
    assert(base != (uint8_t *)MAP_FAILED);
    assert(mock_sif_sem_init() == 0);

    /* r112: Verify mm_camera_capture_still() ARM32 naked tail-call trampoline:
     *   a) Forwards handle + 64-byte by-value stack struct + return value 0x13572468 bit-identically!
     *   b) Pre-attaches 6-chunk ext pool (sem 8 -> 14) BEFORE getWriteBuffer() or operate()!
     *   c) If capture is cancelled (0 photos written), idle timer auto-detaches back to 8! */
    int sval_pre = 0;
    assert(sem_getvalue(&_ZN7DscJPEG13m_semFileSaveE, &sval_pre) == 0 && sval_pre == 8);
    assert(g_mock_cap_still_calls == 0);
    assert(mock_sif_call_capture_still() == 0x13572468);
    assert(g_mock_cap_still_calls == 1);
    wait_sem_val(14); /* S2 press pre-attached all 6 ext slots BEFORE Shot #1! */
    wait_sem_val(8);  /* Cancelled capture with 0 writes MUST still auto-detach after 150 ms! */

    /* r112: Verify ImageGenerator::runFromCapture(self) forwards self & pre-attaches 8 -> 14! */
    void *fake_ig = (void *)(uintptr_t)0x2468ace0U;
    mock_sif_call_run_from_capture(fake_ig);
    assert(g_mock_run_cap_calls == 1 && g_mock_run_cap_last == fake_ig);
    wait_sem_val(14);
    wait_sem_val(8);

    /* r111: Verify first getWriteBuffer() also pre-attaches 6-chunk ext pool BEFORE operate()! */
    assert(sem_wait(&_ZN7DscJPEG13m_semFileSaveE) == 0);
    uint8_t *pre_slot = (uint8_t *)mock_sif_get_wbuf();
    assert(pre_slot != NULL && pre_slot >= base && pre_slot < base + 8U * cs);
    wait_sem_val(13); /* 7 remaining base + 6 pre-attached ext = 13 BEFORE operate()! */

    /* Complete that 1-chunk JPG to release pre_slot -> sem 14 */
    char trig_path[256];
    snprintf(trig_path, sizeof(trig_path), "%s/EXT14_TRIG.JPG", test_dir);
    int cb0 = g_cb_count;
    {
        fill_deterministic(pre_slot, 0, 4096U * 16U, 0xb1b1b1b1U);
        struct mock_img_buf *mb = calloc(1, sizeof(*mb));
        struct sif_file_op  *op = calloc(1, sizeof(*op));
        assert(mb && op);
        op->chunk_storage.ptr = pre_slot; op->chunk_storage.len = 4096U * 16U;
        op->vec_begin = &op->chunk_storage; op->vec_end = &op->chunk_storage + 1; op->vec_cap = op->vec_end;
        snprintf(op->path_buf, sizeof(op->path_buf), "%s", trig_path);
        op->path_cstr = op->path_buf; op->total_chunks = 1; op->chunk_index = 1; op->done_cb = on_file_done;
        mb->op = op; mb->file_id = 94; mb->expected_seed = 0xb1b1b1b1U;
        mb->expected_len = 4096U * 16U; mb->final_chunk_off = 0; mb->final_chunk_len = 4096U * 16U;
        mock_sif_operate(fh, mb);
    }
    wait_cb_count(cb0 + 1);
    wait_sem_val(14);
    assert(unlink(trig_path) == 0);

    /* Verify base-first slot selection: when all 14 slots are free, the first 8
     * allocations MUST all come from /dev/blk_burst [base, base + 32 MiB), and
     * allocations 9..14 MUST come from /dev/nx1_burst_ext (outside [base, base + 32 MiB))! */
    uint8_t *picked[14];
    for (int i = 0; i < 14; i++) {
        assert(sem_wait(&_ZN7DscJPEG13m_semFileSaveE) == 0);
        picked[i] = (uint8_t *)mock_sif_get_wbuf();
        assert(picked[i] != NULL);
        int in_base = (picked[i] >= base && picked[i] < base + 8U * cs);
        if (i < 8) assert(in_base);
        else       assert(!in_base);
    }
    /* Return all 14 slots via an 11-chunk (42.4 MB) daytime SRW + 3-chunk JPG (r111 MAX_BATCH_CHUNKS=12!) */
    char p11[256], p3[256];
    snprintf(p11, sizeof(p11), "%s/EXT14_RET11.SRW", test_dir);
    snprintf(p3,  sizeof(p3),  "%s/EXT14_RET3.JPG",  test_dir);
    size_t len11 = 10U * cs + 524288U; /* 40.5 MiB = 42.47 MB (11 chunks!) */
    for (uint32_t idx = 1; idx <= 11; idx++) {
        uint8_t *sp = picked[idx - 1];
        size_t off = (size_t)(idx - 1U) * cs;
        size_t clen = (len11 - off > cs) ? cs : (len11 - off);
        fill_deterministic(sp, off, clen, 0xb2b2b2b2U);
        struct mock_img_buf *mb = calloc(1, sizeof(*mb));
        struct sif_file_op  *op = calloc(1, sizeof(*op));
        assert(mb && op);
        op->chunk_storage.ptr = sp; op->chunk_storage.len = clen;
        op->vec_begin = &op->chunk_storage; op->vec_end = &op->chunk_storage + 1; op->vec_cap = op->vec_end;
        snprintf(op->path_buf, sizeof(op->path_buf), "%s", p11);
        op->path_cstr = op->path_buf; op->total_chunks = 11; op->chunk_index = idx; op->done_cb = on_file_done;
        mb->op = op; mb->file_id = 95; mb->expected_seed = 0xb2b2b2b2U;
        mb->expected_len = len11; mb->final_chunk_off = off; mb->final_chunk_len = clen;
        mock_sif_operate(fh, mb);
    }
    for (uint32_t idx = 1; idx <= 3; idx++) {
        uint8_t *sp = picked[11 + idx - 1];
        size_t off = (size_t)(idx - 1U) * cs;
        fill_deterministic(sp, off, cs, 0xb3b3b3b3U);
        struct mock_img_buf *mb = calloc(1, sizeof(*mb));
        struct sif_file_op  *op = calloc(1, sizeof(*op));
        assert(mb && op);
        op->chunk_storage.ptr = sp; op->chunk_storage.len = cs;
        op->vec_begin = &op->chunk_storage; op->vec_end = &op->chunk_storage + 1; op->vec_cap = op->vec_end;
        snprintf(op->path_buf, sizeof(op->path_buf), "%s", p3);
        op->path_cstr = op->path_buf; op->total_chunks = 3; op->chunk_index = idx; op->done_cb = on_file_done;
        mb->op = op; mb->file_id = 96; mb->expected_seed = 0xb3b3b3b3U;
        mb->expected_len = 3U * cs; mb->final_chunk_off = off; mb->final_chunk_len = cs;
        mock_sif_operate(fh, mb);
    }
    wait_cb_count(cb0 + 3);
    wait_sem_val(14);
    verify_file_exact(p11, len11, 0xb2b2b2b2U);
    verify_file_exact(p3,   3U * cs, 0xb3b3b3b3U);
    assert(unlink(p11) == 0 && unlink(p3) == 0);

    /* Test r110 zero-dead-air solo kickoff + almost-full (7/8) coalescing:
     * 1) Pre-filled 7/8 chunks (cur_ready + 1 >= want_n): waits <=6 ms for final chunk #8
     *    and coalesces all 8 chunks into ONE single writev!
     * 2) Solo 5/8 chunks with SD bus idle (g_active_writers == 1, >=2 chunks missing):
     *    kicks off exact 4-chunk (16.00 MiB) batch IMMEDIATELY (0 ms wait -> sem 9 -> 13),
     *    then writes chunks 5..8 contiguously! */
    usleep(5000);
    char fast_srw[256];
    snprintf(fast_srw, sizeof(fast_srw), "%s/EXT14_FAST8.SRW", test_dir);
    size_t solo_bytes = 7U * cs + 524288U;
    uint8_t *p7[7];
    for (int i = 0; i < 7; i++) {
        assert(sem_wait(&_ZN7DscJPEG13m_semFileSaveE) == 0);
        p7[i] = (uint8_t *)mock_sif_get_wbuf();
        assert(p7[i] != NULL);
        fill_deterministic(p7[i], (size_t)i * cs, cs, 0xb4b4b4b4U);
    }
    for (uint32_t idx = 1; idx <= 7; idx++) {
        struct mock_img_buf *mb = calloc(1, sizeof(*mb));
        struct sif_file_op  *op = calloc(1, sizeof(*op));
        assert(mb && op);
        op->chunk_storage.ptr = p7[idx - 1]; op->chunk_storage.len = cs;
        op->vec_begin = &op->chunk_storage; op->vec_end = &op->chunk_storage + 1; op->vec_cap = op->vec_end;
        snprintf(op->path_buf, sizeof(op->path_buf), "%s", fast_srw);
        op->path_cstr = op->path_buf; op->total_chunks = 8; op->chunk_index = idx; op->done_cb = on_file_done;
        mb->op = op; mb->file_id = 97; mb->expected_seed = 0xb4b4b4b4U;
        mb->expected_len = solo_bytes; mb->final_chunk_off = (size_t)(idx - 1U) * cs; mb->final_chunk_len = cs;
        mock_sif_operate(fh, mb);
    }
    usleep(2000); /* 2 ms < COALESCE_ALMOST_FULL_MS (6 ms): 7/8 must still be coalescing! */
    int sem_mid = 0;
    assert(sem_getvalue(&_ZN7DscJPEG13m_semFileSaveE, &sem_mid) == 0);
    assert(sem_mid == 7); /* Proves 7/8 almost-full SRW coalesces for final chunk! */
    submit_one_chunk(fh, fast_srw, 7U * cs, 524288U, 8, 8, 97, 0xb4b4b4b4U, solo_bytes);
    wait_cb_count(cb0 + 4);
    wait_sem_val(14);
    verify_file_exact(fast_srw, solo_bytes, 0xb4b4b4b4U);
    assert(unlink(fast_srw) == 0);

    usleep(4000);
    char solo_srw[256];
    snprintf(solo_srw, sizeof(solo_srw), "%s/EXT14_SOLO.SRW", test_dir);
    struct { int32_t tv_sec; int32_t tv_nsec; } t0 = {0, 0}, t1 = {0, 0};
    for (uint32_t idx = 1; idx <= 5; idx++) {
        submit_one_chunk(fh, solo_srw, (idx - 1U) * cs, cs, idx, 8, 98, 0xb5b5b5b5U, solo_bytes);
    }
    syscall(SYS_clock_gettime, 1, &t0);
    /* Immediate 0 ms 4-chunk (16 MiB) kickoff releases 4 non-final slots -> sem 9 -> 13! */
    wait_sem_val(13);
    syscall(SYS_clock_gettime, 1, &t1);
    long dt_ms = (long)(t1.tv_sec - t0.tv_sec) * 1000L + (t1.tv_nsec - t0.tv_nsec) / 1000000L;
    assert(dt_ms < 25L); /* Proves 0 ms zero-dead-air 4-chunk (16 MiB) kickoff! */
    for (uint32_t idx = 6; idx <= 8; idx++) {
        size_t off = (size_t)(idx - 1U) * cs;
        size_t len = (solo_bytes - off > cs) ? cs : (solo_bytes - off);
        submit_one_chunk(fh, solo_srw, off, len, idx, 8, 98, 0xb5b5b5b5U, solo_bytes);
    }
    wait_cb_count(cb0 + 5);
    verify_file_exact(solo_srw, solo_bytes, 0xb5b5b5b5U);
    assert(unlink(solo_srw) == 0);

    /* Idle auto-detach: 14 -> 8! */
    wait_sem_val(8);
    assert(mock_sif_munmap_burst(base) == 0);
    close(bfd);
    unsetenv("NX1_BURST_EXT_DEV");
    unsetenv("NX1_BURST_EXT_SLOTS");
    unsetenv("NX1_BURST_EXT_IDLE_MS");
    unlink(ext_dev);
}

static void test_ext_18slot_full_srw_precopy_and_detach(struct mock_fh *fh,
                                                        const char *test_dir,
                                                        const char *burst_dev,
                                                        uint32_t cs) {
    char ext_dev[256];
    snprintf(ext_dev, sizeof(ext_dev), "%s/ext_40m.bin", test_dir);
    int efd = open64(ext_dev, O_RDWR | O_CREAT | O_TRUNC, 0600);
    assert(efd >= 0);
    assert(ftruncate(efd, (off_t)(10U * cs)) == 0);
    close(efd);

    setenv("NX1_BURST_EXT_DEV", ext_dev, 1);
    setenv("NX1_BURST_EXT_SLOTS", "10", 1);
    setenv("NX1_BURST_EXT_IDLE_MS", "200", 1);

    int bfd = mock_sif_open_burst(burst_dev);
    assert(bfd >= 0);
    void *base = mock_sif_mmap_burst(bfd);
    assert(base != MAP_FAILED);
    assert(mock_sif_sem_init() == 0);
    int sval = 0;
    assert(sem_getvalue(&_ZN7DscJPEG13m_semFileSaveE, &sval) == 0 && sval == 8);

    /* First write triggers lazy attach of 10 ext chunks (40 MiB) -> 18 total slots (72 MiB)! */
    int cb0 = g_cb_count;
    char p_init[256];
    snprintf(p_init, sizeof(p_init), "%s/EXT18_INIT.JPG", test_dir);
    submit_file(fh, p_init, 6952U * 1024U, 100, 0xc0c0c0c0U, 0);
    wait_cb_count(cb0 + 1);
    wait_sem_val(18);
    verify_file_exact(p_init, 6952U * 1024U, 0xc0c0c0c0U);
    assert(unlink(p_init) == 0);

    /* Hold 18 distinct 4 MiB slots simultaneously (8 base SRW #N + 2 ext JPG + 8 ext SRW #N+1)! */
    char p_srw1[256], p_jpg[256], p_srw2[256];
    snprintf(p_srw1, sizeof(p_srw1), "%s/EXT18_SRW1.SRW", test_dir);
    snprintf(p_jpg,  sizeof(p_jpg),  "%s/EXT18_JPG2.JPG", test_dir);
    snprintf(p_srw2, sizeof(p_srw2), "%s/EXT18_SRW2.SRW", test_dir);
    submit_file(fh, p_srw1, 8U * cs, 101, 0xc1c1c1c1U, 0);
    submit_file(fh, p_jpg,  2U * cs, 102, 0xc2c2c2c2U, 0);
    submit_file(fh, p_srw2, 8U * cs, 103, 0xc3c3c3c3U, 0);
    wait_cb_count(cb0 + 4);
    wait_sem_val(18);
    verify_file_exact(p_srw1, 8U * cs, 0xc1c1c1c1U);
    verify_file_exact(p_jpg,  2U * cs, 0xc2c2c2c2U);
    verify_file_exact(p_srw2, 8U * cs, 0xc3c3c3c3U);
    assert(unlink(p_srw1) == 0 && unlink(p_jpg) == 0 && unlink(p_srw2) == 0);

    /* Idle auto-detach: 18 -> 8! */
    wait_sem_val(8);
    assert(mock_sif_munmap_burst(base) == 0);
    close(bfd);
    unsetenv("NX1_BURST_EXT_DEV");
    unsetenv("NX1_BURST_EXT_SLOTS");
    unsetenv("NX1_BURST_EXT_IDLE_MS");
    unlink(ext_dev);
}

/* r113 mid-burst sync() coalescer test:
 *   1) Non-burst idle sync() (outside active window) passes straight through synchronously!
 *   2) 5 consecutive JPGs each calling sync() right after completion -> 0 immediate syncs
 *      during the burst, followed by EXACTLY 1 coalesced sync() after SYNC_IDLE_MS!
 *   3) Deferred sync() + immediate munmap() (before SYNC_IDLE_MS expires) -> flushed
 *      synchronously inside munmap() before returning! */
static void test_mid_burst_sync_coalescer(struct mock_fh *fh,
                                          const char *test_dir,
                                          const char *burst_dev,
                                          uint32_t cs) {
    assert(setenv("NX1_BURST_SYNC_WINDOW_MS", "200", 1) == 0);
    assert(setenv("NX1_BURST_SYNC_IDLE_MS", "120", 1) == 0);

    int bfd = mock_sif_open_burst(burst_dev);
    assert(bfd >= 0);
    void *base = mock_sif_mmap_burst(bfd);
    assert(base != MAP_FAILED);
    assert(mock_sif_sem_init() == 0);

    /* 1. Wait past any earlier test activity (>200 ms) so non-burst sync() runs synchronously! */
    usleep(260000);
    int s0 = __sync_fetch_and_add(&g_mock_sync_calls, 0);
    mock_sif_call_sync();
    assert(__sync_fetch_and_add(&g_mock_sync_calls, 0) == s0 + 1);

    assert(mock_sif_call_capture_still_type(2U)==0x13572468);
    /* 2. 5 consecutive JPGs calling sync() right after each file -> 0 mid-burst syncs, then 1 idle sync! */
    int cb0 = g_cb_count;
    int s_burst0 = __sync_fetch_and_add(&g_mock_sync_calls, 0);
    for (int i = 0; i < 5; i++) {
        char jp[256];
        snprintf(jp, sizeof(jp), "%s/SYNC_JPG_%d.JPG", test_dir, i);
        submit_file(fh, jp, cs + 524288U, 110 + i, 0xd0000000U + (uint32_t)i, 0);
        wait_cb_count(cb0 + i + 1);
        mock_sif_call_sync(); /* simulates libmm-photo.so SIFListener sync() on every single JPG! */
        assert(__sync_fetch_and_add(&g_mock_sync_calls, 0) == s_burst0); /* MUST be deferred! */
        if (i==1) {
            sync(); /* a different call site MUST pass through even mid-burst */
            s_burst0++;
            assert(__sync_fetch_and_add(&g_mock_sync_calls,0)==s_burst0);
        }
        verify_file_exact(jp, cs + 524288U, 0xd0000000U + (uint32_t)i);
        assert(unlink(jp) == 0);
    }
    /* Wait up to 600 ms for Worker 0 to flush the SINGLE coalesced sync() after 120 ms idle */
    int flushed = 0;
    for (int t = 0; t < 60; t++) {
        if (__sync_fetch_and_add(&g_mock_sync_calls, 0) == s_burst0 + 1) {
            flushed = 1;
            break;
        }
        usleep(10000);
    }
    assert(flushed == 1);
    usleep(160000);
    assert(__sync_fetch_and_add(&g_mock_sync_calls, 0) == s_burst0 + 1); /* NEVER double-flushed! */

    /* 3. Deferred sync() + immediate munmap() MUST flush synchronously inside munmap()! */
    char jp_end[256];
    snprintf(jp_end, sizeof(jp_end), "%s/SYNC_TEARDOWN.JPG", test_dir);
    submit_file(fh, jp_end, 4096U * 32U, 116, 0xd0000099U, 0);
    wait_cb_count(cb0 + 6);
    int s_td0 = __sync_fetch_and_add(&g_mock_sync_calls, 0);
    mock_sif_call_sync();
    assert(__sync_fetch_and_add(&g_mock_sync_calls, 0) == s_td0); /* still deferred */
    assert(mock_sif_munmap_burst(base) == 0);
    assert(__sync_fetch_and_add(&g_mock_sync_calls, 0) == s_td0 + 1); /* flushed on teardown! */
    assert(unlink(jp_end) == 0);
    close(bfd);

    unsetenv("NX1_BURST_SYNC_WINDOW_MS");
    unsetenv("NX1_BURST_SYNC_IDLE_MS");
}

struct test_cap_vec {
    void **begin;
    void **end;
    void **cap;
};

struct test_img_comp {
    uint32_t enc_type;
    uint32_t pad04;
    uint32_t raw_addr;
    uint32_t pad0c[4];
    uint32_t raw_size;
    uint32_t pad20[3];
    uint32_t main_width;
    uint32_t main_height;
    uint32_t main_addr;
    uint32_t main_size;
    uint32_t pad3c;
    uint32_t scr_width;
    uint32_t scr_height;
    uint32_t scr_addr;
    uint32_t scr_size;
    uint32_t pad50;
    uint32_t thumb_width;
    uint32_t thumb_height;
    uint32_t thumb_addr;
    uint32_t thumb_size;
    uint32_t pad64;
};

struct test_cap_info {
    struct test_img_comp *comp;
    void *exif;
    void *mknote;
    void *raw_mknote;
};

struct dedup_ctx {
    int mode; /* 0=RAW+JPG, 1=RAW-only, 2=JPG-only, 3=MPO(2-elem), 4=RAW+JPG bad scr */
    struct test_img_comp comp;
    struct test_cap_info ci;
    void *ci_arr[2];
    struct test_cap_vec vec;
};

static void fill_fake_jpeg(uint8_t *buf, uint32_t len, uint8_t fill) {
    memset(buf, fill, len);
    buf[0] = 0xFF;
    buf[1] = 0xD8;
    buf[len - 2] = 0xFF;
    buf[len - 1] = 0xD9;
}

static void dedup_run_cap_hook(void *self) {
    struct dedup_ctx *ctx = (struct dedup_ctx *)self;
    void *gps = (void *)0xdeadbeefU;
    if (ctx->mode == 0 || ctx->mode == 4) {
        /* RAW+JPG: i=1 external JPG (enc_type=0), i=2 companion SRW (enc_type=1) */
        uint32_t orig_main_addr = ctx->comp.main_addr;
        uint32_t orig_main_size = ctx->comp.main_size;
        uint32_t scr_addr       = ctx->comp.scr_addr;
        uint32_t scr_size       = ctx->comp.scr_size;

        ctx->comp.enc_type = 0U;
        mock_sif_call_copy_img_data((void *)0x1234U, &ctx->vec, gps);
        /* External JPG MUST be 100% untouched! */
        assert(g_mock_copy_enc_type == 0U);
        assert(g_mock_copy_main_addr == orig_main_addr);
        assert(g_mock_copy_main_size == orig_main_size);
        assert(g_mock_copy_last_gps == gps);

        ctx->comp.enc_type = 1U;
        mock_sif_call_copy_img_data((void *)0x1234U, &ctx->vec, gps);
        /* Caller's struct MUST ALWAYS be restored after CopyImageData returns! */
        assert(ctx->comp.main_addr == orig_main_addr);
        assert(ctx->comp.main_size == orig_main_size);
        assert(g_mock_copy_enc_type == 1U);
        assert(g_mock_copy_raw_addr == ctx->comp.raw_addr);
        assert(g_mock_copy_raw_size == ctx->comp.raw_size);
        assert(g_mock_copy_main_w == 6480U && g_mock_copy_main_h == 4320U);
        if (ctx->mode == 0 && !getenv("NX1_BURST_DISABLE_SRW_DEDUP")) {
            /* Valid RAW+JPG companion SRW -> main aliased to Screen JPEG! */
            assert(g_mock_copy_main_addr == scr_addr);
            assert(g_mock_copy_main_size == scr_size);
        } else {
            /* Invalid Screen JPEG or disabled -> untouched! */
            assert(g_mock_copy_main_addr == orig_main_addr);
            assert(g_mock_copy_main_size == orig_main_size);
        }
    } else if (ctx->mode == 1) {
        /* RAW-only: single CopyImageData(enc_type=1) -> MUST stay 28MP untouched! */
        uint32_t orig_main_addr = ctx->comp.main_addr;
        uint32_t orig_main_size = ctx->comp.main_size;
        ctx->comp.enc_type = 1U;
        mock_sif_call_copy_img_data((void *)0x1234U, &ctx->vec, NULL);
        assert(g_mock_copy_enc_type == 1U);
        assert(g_mock_copy_main_addr == orig_main_addr);
        assert(g_mock_copy_main_size == orig_main_size);
    } else if (ctx->mode == 2) {
        /* JPG-only: single CopyImageData(enc_type=0) */
        ctx->comp.enc_type = 0U;
        mock_sif_call_copy_img_data((void *)0x1234U, &ctx->vec, NULL);
        assert(g_mock_copy_enc_type == 0U);
        assert(g_mock_copy_main_addr == ctx->comp.main_addr);
    } else if (ctx->mode == 3) {
        /* 3D MPO (2-element vector): MUST stay untouched even if enc_type flips */
        ctx->comp.enc_type = 0U;
        mock_sif_call_copy_img_data((void *)0x1234U, &ctx->vec, NULL);
        ctx->comp.enc_type = 1U;
        mock_sif_call_copy_img_data((void *)0x1234U, &ctx->vec, NULL);
        assert(g_mock_copy_main_addr == ctx->comp.main_addr);
        assert(g_mock_copy_main_size == ctx->comp.main_size);
    }
}

static void test_rawjpg_srw_dedup(void) {
    static uint8_t main_buf[65536]  __attribute__((aligned(64)));
    static uint8_t scr_buf[16384]   __attribute__((aligned(64)));
    static uint8_t thumb_buf[4096]  __attribute__((aligned(64)));
    static uint8_t raw_buf[131072]  __attribute__((aligned(64)));

    fill_fake_jpeg(main_buf, sizeof(main_buf), 0x11);
    fill_fake_jpeg(scr_buf, sizeof(scr_buf), 0x22);
    fill_fake_jpeg(thumb_buf, sizeof(thumb_buf), 0x33);
    memset(raw_buf, 0x44, sizeof(raw_buf));

    struct dedup_ctx ctx;
    memset(&ctx, 0, sizeof(ctx));
    ctx.comp.raw_addr     = (uint32_t)(uintptr_t)raw_buf;
    ctx.comp.raw_size     = sizeof(raw_buf);
    ctx.comp.main_width   = 6480U;
    ctx.comp.main_height  = 4320U;
    ctx.comp.main_addr    = (uint32_t)(uintptr_t)main_buf;
    ctx.comp.main_size    = sizeof(main_buf);
    ctx.comp.scr_width    = 1616U;
    ctx.comp.scr_height   = 1080U;
    ctx.comp.scr_addr     = (uint32_t)(uintptr_t)scr_buf;
    ctx.comp.scr_size     = sizeof(scr_buf);
    ctx.comp.thumb_width  = 320U;
    ctx.comp.thumb_height = 216U;
    ctx.comp.thumb_addr   = (uint32_t)(uintptr_t)thumb_buf;
    ctx.comp.thumb_size   = sizeof(thumb_buf);
    ctx.ci.comp           = &ctx.comp;
    ctx.ci_arr[0]         = &ctx.ci;
    ctx.ci_arr[1]         = &ctx.ci;
    ctx.vec.begin         = &ctx.ci_arr[0];
    ctx.vec.end           = &ctx.ci_arr[1];
    ctx.vec.cap           = &ctx.ci_arr[2];

    g_mock_run_cap_hook = dedup_run_cap_hook;

    /* Case 1: Valid RAW+JPG -> companion SRW deduplicated, external JPG & caller restored */
    ctx.mode = 0;
    mock_sif_call_run_from_capture(&ctx);

    /* Case 2: RAW-only alone -> 28MP embedded JPEG 100% untouched */
    ctx.mode = 1;
    mock_sif_call_run_from_capture(&ctx);

    /* Case 3: JPG-only followed by RAW-only reusing IDENTICAL buffer addresses -> untouched! */
    ctx.mode = 2;
    mock_sif_call_run_from_capture(&ctx);
    ctx.mode = 1;
    mock_sif_call_run_from_capture(&ctx);

    /* Case 4: RAW+JPG with corrupted Screen JPEG EOI -> safely untouched */
    scr_buf[sizeof(scr_buf) - 1] = 0x00;
    ctx.mode = 4;
    mock_sif_call_run_from_capture(&ctx);
    scr_buf[sizeof(scr_buf) - 1] = 0xD9;

    /* Case 5: RAW+JPG with unaligned scr_addr -> safely untouched */
    uint8_t *unaligned_scr = scr_buf + 4;
    fill_fake_jpeg(unaligned_scr, 8192U, 0x22);
    ctx.comp.scr_addr = (uint32_t)(uintptr_t)unaligned_scr;
    ctx.comp.scr_size = 8192U;
    ctx.mode = 4;
    mock_sif_call_run_from_capture(&ctx);
    fill_fake_jpeg(scr_buf, sizeof(scr_buf), 0x22);
    ctx.comp.scr_addr = (uint32_t)(uintptr_t)scr_buf;
    ctx.comp.scr_size = sizeof(scr_buf);

    /* Case 6: 2-element vector (3D MPO) -> untouched */
    ctx.vec.end = &ctx.ci_arr[2];
    ctx.mode = 3;
    mock_sif_call_run_from_capture(&ctx);
    ctx.vec.end = &ctx.ci_arr[1];

    /* Case 7: Non-capture caller (outside runFromCapture) -> untouched */
    ctx.comp.enc_type = 0U;
    mock_sif_call_copy_img_data((void *)0x1234U, &ctx.vec, NULL);
    ctx.comp.enc_type = 1U;
    mock_sif_call_copy_img_data((void *)0x1234U, &ctx.vec, NULL);
    assert(g_mock_copy_main_addr == ctx.comp.main_addr);
    assert(g_mock_copy_main_size == ctx.comp.main_size);

    /* Case 8: Explicit opt-out env NX1_BURST_DISABLE_SRW_DEDUP=1 -> untouched */
    assert(setenv("NX1_BURST_DISABLE_SRW_DEDUP", "1", 1) == 0);
    ctx.mode = 0;
    mock_sif_call_run_from_capture(&ctx);
    unsetenv("NX1_BURST_DISABLE_SRW_DEDUP");

    g_mock_run_cap_hook = NULL;
}

static void test_auto_burst_oc_trigger(const char *test_dir, const char *burst_dev) {
    char oc_log[256];
    snprintf(oc_log, sizeof(oc_log), "%s/oc_events.log", test_dir);
    unlink(oc_log);
    assert(setenv("NX1_BURST_OC_LOG", oc_log, 1) == 0);

    int bfd = mock_sif_open_burst(burst_dev);
    assert(bfd >= 0);
    void *base = mock_sif_mmap_burst(bfd);
    assert(base != MAP_FAILED);

    /* 1. SINGLE (cap_type=1) + runFromCapture MUST NOT emit ENGAGE or KEEPALIVE! */
    assert(mock_sif_call_capture_still_type(1U) == 0x13572468);
    g_mock_run_cap_hook = NULL;
    mock_sif_call_run_from_capture(NULL);
    usleep(30000);
    mock_sif_call_run_from_capture(NULL);

    FILE *f = fopen(oc_log, "r");
    assert(f != NULL);
    char buf[512];
    size_t n = fread(buf, 1, sizeof(buf) - 1, f);
    fclose(f);
    buf[n] = '\0';
    assert(strcmp(buf, "REAL_CAPTURE_START\n") == 0);
    unlink(oc_log);

    /* 2. CONTINUOUS (cap_type=2) MUST emit ENGAGE_CONTINUOUS STRICTLY BEFORE REAL_CAPTURE_START! */
    assert(mock_sif_call_capture_still_type(2U) == 0x13572468);
    usleep(270000); /* > OC_KEEPALIVE_MIN_NS (250 ms) */
    mock_sif_call_run_from_capture(NULL); /* emits KEEPALIVE only, NEVER re-engages! */

    /* End the previous epoch before SINGLE. Later frames must not renew it. */
    assert(mock_sif_call_capture_still_type(1U)==0x13572468);
    usleep(270000);
    mock_sif_call_run_from_capture(NULL);
    assert(mock_sif_call_capture_still_type(4U)==0x13572468);
    /* 3. Teardown munmap -> emits RELEASE */
    assert(mock_sif_munmap_burst(base) == 0);
    close(bfd);
    unsetenv("NX1_BURST_OC_LOG");

    f = fopen(oc_log, "r");
    assert(f != NULL);
    n = fread(buf, 1, sizeof(buf) - 1, f);
    fclose(f);
    buf[n] = '\0';
    const char *p_eng = strstr(buf, "ENGAGE_CONTINUOUS\n");
    const char *p_cap = strstr(buf, "REAL_CAPTURE_START\n");
    const char *p_ka  = strstr(buf, "KEEPALIVE\n");
    const char *p_rel = strstr(buf, "RELEASE\n");
    assert(p_eng != NULL && p_cap != NULL && p_ka != NULL && p_rel != NULL);
    assert(p_eng < p_cap && p_cap < p_ka && p_ka < p_rel);
    assert(strcmp(p_ka,"KEEPALIVE\nEND_BEFORE_SINGLE\nREAL_CAPTURE_START\nENGAGE_BURST\nREAL_CAPTURE_START\nRELEASE\n")==0);
    printf("r117: non-burst boundary and isolated sync caller PASS\n");
    unlink(oc_log);
}

int main(int argc, char **argv) {
    assert(argc >= 3);
    const char *test_dir = argv[1];
    const char *burst_dev = argv[2];

    /* 1. Verify chunk_size interposition (4 MiB) inside libmock_sif.so! */
    uint32_t cs = mock_sif_get_chunk_size();
    assert(cs == 4U * 1024U * 1024U);
    printf("[PASS 01] chunk_size interposed inside libmock_sif.so to %u B (4 MiB)\n", cs);

    /* 2. Exact DscJPEG::DscJPEG open64 + mmap64(2*chunk_size -> 32 MiB) + sem_init(2 -> 8) */
    int bfd = mock_sif_open_burst(burst_dev);
    assert(bfd >= 0);
    void *base = mock_sif_mmap_burst(bfd);
    assert(base != MAP_FAILED);
    assert(mock_sif_sem_init() == 0);
    int sval = 0;
    assert(sem_getvalue(&_ZN7DscJPEG13m_semFileSaveE, &sval) == 0 && sval == 8);

    /* Verify 8 distinct 4 MiB slots are returned */
    for (uint32_t i = 0; i < 8; i++) {
        void *si = mock_sif_get_wbuf();
        assert((uint8_t *)si == (uint8_t *)base + i * cs);
    }
    assert(mock_sif_munmap_burst(base) == 0);
    close(bfd);

    /* 3. Verify close(burst_fd) + fd reuse does NOT hijack an unrelated 8 MiB mmap! */
    int bfd_tmp = mock_sif_open_burst(burst_dev);
    assert(bfd_tmp >= 0);
    close(bfd_tmp);
    char other_path[256];
    snprintf(other_path, sizeof(other_path), "%s/other8m.bin", test_dir);
    int ofd = open64(other_path, O_RDWR | O_CREAT | O_TRUNC, 0600);
    assert(ofd >= 0);
    assert(ftruncate(ofd, 8 * 1024 * 1024) == 0);
    void *other_m = mmap64(NULL, 8 * 1024 * 1024, PROT_READ | PROT_WRITE, MAP_SHARED, ofd, 0);
    assert(other_m != MAP_FAILED);
    /* Pool MUST NOT have been activated by unrelated file even if ofd == bfd_tmp! */
    assert(mock_sif_sem_init() == 0);
    assert(sem_getvalue(&_ZN7DscJPEG13m_semFileSaveE, &sval) == 0 && sval == 2);
    assert(munmap(other_m, 8 * 1024 * 1024) == 0);
    close(ofd);
    unlink(other_path);
    printf("[PASS 02] mmap64(8M->32M), sem_init(2->8), 8 distinct slots & close/fd-reuse safe\n");

    /* Now reopen /dev/blk_burst cleanly for main burst tests */
    bfd = mock_sif_open_burst(burst_dev);
    assert(bfd >= 0);
    base = mock_sif_mmap_burst(bfd);
    assert(base != MAP_FAILED);
    assert(mock_sif_sem_init() == 0);
    assert(sem_getvalue(&_ZN7DscJPEG13m_semFileSaveE, &sval) == 0 && sval == 8);

    struct mock_fh fh;
    memset(&fh, 0, sizeof(fh));
    fh.write_done_cb = _ZN7DscJPEG12fileSaveDoneEv;

    /* 4. Burst stress: 12 mixed files covering ALL size classes + exact 4M/32M 0-tail + zero-UAF */
    const size_t sizes[12] = {
        6952U * 1024U,      /* 0: JPG 2-chunk (6.79M) */
        32694272U,          /* 1: SRW 8-chunk */
        8830976U,           /* 2: JPG 3-chunk (8.42M) */
        34246656U,          /* 3: SRW 9-chunk (32.66M) */
        4194304U,           /* 4: exact 4.000 MiB (0-len tail chunk 2/2!) */
        33554432U,          /* 5: exact 32.000 MiB (0-len tail chunk 9/9!) */
        7100000U,           /* 6: non-4K raw_len JPG */
        38000000U,          /* 7: ultra-heavy 10-chunk SRW (36.24 MiB) */
        22000000U,          /* 8: 6-chunk light SRW (tests 3+3 split) */
        32288768U,          /* 9: SRW 8-chunk */
        9200U * 1024U,      /* 10: JPG 3-chunk */
        34100000U,          /* 11: SRW 9-chunk */
    };
    char paths[12][256];
    for (int i = 0; i < 12; i++) {
        snprintf(paths[i], sizeof(paths[i]), "%s/SAM_%04d.%s",
                 test_dir, 1000 + i, (i & 1) ? "SRW" : "JPG");
        submit_file(&fh, paths[i], sizes[i], i, 0x10000000U + (uint32_t)i * 0x111111U, 0);
    }
    wait_cb_count(12);
    wait_sem_8();
    for (int i = 0; i < 12; i++) {
        assert(g_cb_order[i] == i);
        verify_file_exact(paths[i], sizes[i], 0x10000000U + (uint32_t)i * 0x111111U);
        unlink(paths[i]);
    }
    printf("[PASS 03] 12 mixed files (2/3/6/8/9/10 chunks, 0-tail, 0-UAF final slot in done_cb) & strict order\n");

    /* 5. Mid-file storageException on a 9-chunk SRW: MUST NOT deadlock, return all 8 slots, skip done_cb, unlink partial */
    int cb_before = g_cb_count;
    char exc_path[256];
    snprintf(exc_path, sizeof(exc_path), "%s/EXC_0001.SRW", test_dir);
    submit_file(&fh, exc_path, 34246656U, 99, 0xdeadbeefU, 3);
    wait_sem_8();
    assert(g_cb_count == cb_before);
    assert(access(exc_path, F_OK) != 0); /* Partial failed file MUST be unlinked! */
    fh.storage_exception = 0;
    printf("[PASS 04] mid-file storageException zero deadlock, 8 slots returned, done_cb skipped & partial unlinked\n");

    /* 6. Interleaved multi-chunk files (A1 -> B1 -> A2 -> B2) */
    char pa[256], pb[256];
    snprintf(pa, sizeof(pa), "%s/INTER_A.JPG", test_dir);
    snprintf(pb, sizeof(pb), "%s/INTER_B.JPG", test_dir);
    size_t len_a = cs + 200000U;
    size_t len_b = cs + 350000U;
    submit_one_chunk(&fh, pa, 0,  cs,      1, 2, 20, 0xaaaa0001U, len_a);
    submit_one_chunk(&fh, pb, 0,  cs,      1, 2, 21, 0xbbbb0002U, len_b);
    submit_one_chunk(&fh, pa, cs, 200000U, 2, 2, 20, 0xaaaa0001U, len_a);
    submit_one_chunk(&fh, pb, cs, 350000U, 2, 2, 21, 0xbbbb0002U, len_b);
    wait_cb_count(cb_before + 2);
    wait_sem_8();
    assert(g_cb_order[cb_before] == 20 && g_cb_order[cb_before + 1] == 21);
    verify_file_exact(pa, len_a, 0xaaaa0001U);
    verify_file_exact(pb, len_b, 0xbbbb0002U);
    unlink(pa);
    unlink(pb);
    cb_before = g_cb_count;
    printf("[PASS 05] interleaved A1->B1->A2->B2 files byte-exact & strict cb order\n");

    /* 7. Back-to-back same-path overwrite (must serialize, zero O_TRUNC race) */
    char same_path[256];
    snprintf(same_path, sizeof(same_path), "%s/SAME_0001.JPG", test_dir);
    submit_file(&fh, same_path, 7000000U, 30, 0x30303030U, 0);
    submit_file(&fh, same_path, 8500000U, 31, 0x31313131U, 0);
    wait_cb_count(cb_before + 2);
    wait_sem_8();
    assert(g_cb_order[cb_before] == 30 && g_cb_order[cb_before + 1] == 31);
    verify_file_exact(same_path, 8500000U, 0x31313131U);
    unlink(same_path);
    cb_before = g_cb_count;
    printf("[PASS 06] same-path back-to-back overwrite serialized cleanly\n");

    /* 8. Non-4K non-final chunk fallback with burst slot (must NOT corrupt offset or UAF or leak slot) */
    char nf_path[256];
    snprintf(nf_path, sizeof(nf_path), "%s/NON4K_FALLBACK.JPG", test_dir);
    int fb_w_before = g_mock_fallback_write;
    submit_one_chunk(&fh, nf_path, 0, 12345U, 1, 2, 40, 0x40404040U, 20000U);
    submit_one_chunk(&fh, nf_path, 12345U, 7655U, 2, 2, 40, 0x40404040U, 20000U);
    wait_sem_8();
    assert(g_mock_fallback_write == fb_w_before + 2);
    assert(g_cb_count == cb_before + 1 && g_cb_order[cb_before] == 40);
    unlink(nf_path);
    cb_before = g_cb_count;
    printf("[PASS 07] non-4K non-final chunk fallback clean & 0 slot leak\n");

    /* 9. Non-/dev/blk_burst buffer fallback (e.g., heap buffer -> forwarded to real_operate) */
    uint8_t dummy_heap[4096];
    struct mock_img_buf *hmb = calloc(1, sizeof(*hmb));
    struct sif_file_op  *hop = calloc(1, sizeof(*hop));
    hop->chunk_storage.ptr = dummy_heap;
    hop->chunk_storage.len = sizeof(dummy_heap);
    hop->vec_begin = &hop->chunk_storage;
    hop->vec_end   = &hop->chunk_storage + 1;
    hop->vec_cap   = &hop->chunk_storage + 1;
    snprintf(hop->path_buf, sizeof(hop->path_buf), "%s/heap.jpg", test_dir);
    hop->path_cstr = hop->path_buf;
    hop->total_chunks = 1;
    hop->chunk_index  = 1;
    hmb->op = hop;
    mock_sif_operate(&fh, hmb);
    assert(g_mock_fallback_operate == 1);
    printf("[PASS 08] non-blk_burst heap buffer forwarded untouched to real operate\n");

    /* 9b. Re-entrant done_cb(A) calling operate() while BOTH B and C are queued/writing */
    g_reent_fh = &fh;
    char r60[256], r61[256], r62[256];
    snprintf(r60, sizeof(r60), "%s/REENT_60.JPG", test_dir);
    snprintf(r61, sizeof(r61), "%s/REENT_61.JPG", test_dir);
    snprintf(r62, sizeof(r62), "%s/REENT_62.JPG", test_dir);
    submit_file(&fh, r60, 4096U * 100U, 60, 0x60606060U, 0);
    submit_file(&fh, r61, 4096U * 200U, 61, 0x61616161U, 0);
    submit_file(&fh, r62, 4096U * 300U, 62, 0x62626262U, 0);
    wait_cb_count(cb_before + 3);
    wait_sem_8();
    assert(g_reent_triggered == 1 && g_mock_fallback_operate == 2);
    assert(g_cb_order[cb_before] == 60 && g_cb_order[cb_before + 1] == 61 &&
           g_cb_order[cb_before + 2] == 62);
    verify_file_exact(r60, 4096U * 100U, 0x60606060U);
    verify_file_exact(r61, 4096U * 200U, 0x61616161U);
    verify_file_exact(r62, 4096U * 300U, 0x62626262U);
    unlink(r60);
    unlink(r61);
    unlink(r62);
    g_reent_fh = NULL;
    cb_before = g_cb_count;
    printf("[PASS 08b] re-entrant done_cb(A) with B & C queued -> zero worker/cb_mu deadlock\n");

    /* 9c. Pathological 5-file interleaving (A1 -> B1 -> C1 -> D1 -> E1 + heap fallback -> A2):
     * proves ZERO slot exhaustion AND unrelated fallback does NOT abort incomplete A! */
    char ia[256], ib[256], ic[256], id_p[256], ie[256];
    snprintf(ia, sizeof(ia), "%s/STRESS_A.JPG", test_dir);
    snprintf(ib, sizeof(ib), "%s/STRESS_B.JPG", test_dir);
    snprintf(ic, sizeof(ic), "%s/STRESS_C.JPG", test_dir);
    snprintf(id_p, sizeof(id_p), "%s/STRESS_D.JPG", test_dir);
    snprintf(ie, sizeof(ie), "%s/STRESS_E.JPG", test_dir);
    int fb_w_pre = g_mock_fallback_write;
    submit_one_chunk(&fh, ia, 0, cs, 1, 2, 70, 0x70707070U, cs + 8192U);
    submit_one_chunk(&fh, ib, 0, 40960U, 1, 1, 71, 0x71717171U, 40960U);
    submit_one_chunk(&fh, ic, 0, 40960U, 1, 1, 72, 0x72727272U, 40960U);
    submit_one_chunk(&fh, id_p, 0, 40960U, 1, 1, 73, 0x73737373U, 40960U);
    submit_one_chunk(&fh, ie, 0, 40960U, 1, 1, 74, 0x74747474U, 40960U);
    /* Inject unrelated heap fallback right before A2 -> MUST NOT abort A! */
    struct mock_img_buf *hmb2 = calloc(1, sizeof(*hmb2));
    struct sif_file_op  *hop2 = calloc(1, sizeof(*hop2));
    hop2->chunk_storage.ptr = dummy_heap;
    hop2->chunk_storage.len = sizeof(dummy_heap);
    hop2->vec_begin = &hop2->chunk_storage;
    hop2->vec_end   = &hop2->chunk_storage + 1;
    hop2->vec_cap   = &hop2->chunk_storage + 1;
    snprintf(hop2->path_buf, sizeof(hop2->path_buf), "%s/mid_heap.jpg", test_dir);
    hop2->path_cstr = hop2->path_buf;
    hop2->total_chunks = 1;
    hop2->chunk_index  = 1;
    hmb2->op = hop2;
    mock_sif_operate(&fh, hmb2);
    assert(g_mock_fallback_operate == 3);
    /* Now deliver A2: MUST still have free slot and complete A byte-exact! */
    submit_one_chunk(&fh, ia, cs, 8192U, 2, 2, 70, 0x70707070U, cs + 8192U);
    wait_cb_count(cb_before + 5);
    wait_sem_8();
    assert(g_mock_fallback_write == fb_w_pre + 4); /* B, C, D, E bounded to sync fallback */
    verify_file_exact(ia, cs + 8192U, 0x70707070U);
    verify_file_exact(ib, 40960U, 0x71717171U);
    verify_file_exact(ic, 40960U, 0x72727272U);
    verify_file_exact(id_p, 40960U, 0x73737373U);
    verify_file_exact(ie, 40960U, 0x74747474U);
    unlink(ia);
    unlink(ib);
    unlink(ic);
    unlink(id_p);
    unlink(ie);
    cb_before = g_cb_count;
    printf("[PASS 08c] 5-file interleave + mid-file fallback -> 0 slot deadlock, all 5 files byte-exact\n");

    test_first_batch_overlap(&fh, test_dir, cs, 1);
    test_first_batch_overlap(&fh, test_dir, cs, 0);
    puts("[PASS BATCH] 20 MiB (5x4M) with producer overlap; 4 MiB if subsequent chunks are late");

    test_last_slot_in_copy_coalescing(&fh, test_dir, cs);
    puts("[PASS INCOPY] 3-chunk JPG coalesced in 1 writev even when 8th slot was checked out (g_free==0, g_in_copy==1)");

    test_zero_free_zero_incopy_immediate(&fh, test_dir, cs);
    puts("[PASS RAW4] 9-chunk RAW overlapped with 4-slot leader submits 16 MiB immediately when 0 free / 0 in_copy");
    cb_before = g_cb_count;

    /* 10. Incomplete multi-chunk job + munmap MUST abort cleanly without hanging & unlink partial! */
    char inc_path[256];
    snprintf(inc_path, sizeof(inc_path), "%s/INCOMPLETE_ABORT.SRW", test_dir);
    submit_one_chunk(&fh, inc_path, 0, cs, 1, 3, 50, 0x50505050U, cs * 2 + 4096U);
    usleep(5000);
    assert(mock_sif_munmap_burst(base) == 0);
    close(bfd);
    assert(access(inc_path, F_OK) != 0); /* Aborted incomplete file MUST be unlinked! */
    assert(g_cb_count == cb_before); /* Aborted incomplete file MUST NOT fire done_cb */
    assert(g_mock_dtor_calls == g_mock_delete_calls && g_mock_dtor_calls > 35);
    printf("[PASS 09] incomplete multi-chunk job + munmap abort without hang, unlinked & balanced dtor/delete (%d)\n",
           g_mock_dtor_calls);

    /* 10b. 12-slot (48 MiB) lazy ext pool: 0 B at boot, full 9-chunk SRW (34.2 MB) in 1 writev,
     * idle auto-detach (12 -> 8), seamless re-attach (8 -> 12), and joint 32+16 MiB munmap! */
    test_ext_12slot_full_srw_and_idle_detach(&fh, test_dir, burst_dev, cs);
    printf("[PASS 09b] 12-slot (48 MiB) lazy attach, 1-writev 34.2 MB SRW, idle detach 12->8 & re-attach\n");

    test_ext_14slot_base_first_and_idle_kickoff(&fh, test_dir, burst_dev, cs);
    printf("[PASS 09c] 14-slot (56 MiB) base-first allocator, 0ms 16MiB idle kickoff & detach 14->8\n");

    test_ext_18slot_full_srw_precopy_and_detach(&fh, test_dir, burst_dev, cs);
    printf("[PASS 09d] 18-slot (72 MiB) full SRW+JPG+SRW pre-copy & idle detach 18->8\n");

    test_mid_burst_sync_coalescer(&fh, test_dir, burst_dev, cs);
    printf("[PASS 09e] mid-burst sync() storm coalesced to 1 idle sync, teardown flush & non-burst passthrough\n");

    test_rawjpg_srw_dedup();
    printf("[PASS 09f] RAW+JPG companion SRW preview dedup (8 edge-case guards, RAW-only 28MP untouched)\n");

    test_auto_burst_oc_trigger(test_dir, burst_dev);
    printf("[PASS 09g] r115 auto-burst M=140 OC trigger sequence (S2 -> BURST -> RELEASE)\n");

    /* 11. fork() child pass-through (simulates di-camera-app spawning dfmsd/sh) */
    pid_t pid = fork();
    assert(pid >= 0);
    if (pid == 0) {
        int tfd = open64("/dev/null", O_RDWR);
        _exit(tfd >= 0 ? 0 : 1);
    }
    int st = 0;
    assert(waitpid(pid, &st, 0) == pid && WIFEXITED(st) && WEXITSTATUS(st) == 0);
    printf("[PASS 10] fork() child transparent pass-through\n");

    printf("ALL 10/10 LIBNX1_BURST_QD2 ARM32 GLIBC-2.13 LD_PRELOAD TESTS PASSED!\n");
    return 0;
}
