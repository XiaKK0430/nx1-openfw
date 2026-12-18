/*
 * test_exfat_fast.c - Comprehensive 14-scenario ARM32 QEMU behavioral test
 * for nx1_exfat_fast.c (real compiled ARMv7 code with exact #1456 struct layout).
 */
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef unsigned char      u8;
typedef unsigned short     u16;
typedef unsigned int       u32;
typedef int                s32;
typedef unsigned long      ulong;
typedef long               slong;
typedef unsigned long long u64;
typedef long long          s64;

struct k_iovec {
    void  *iov_base;
    ulong  iov_len;
};

struct exfat_chain {
    u32 dir;
    s32 size;
    u8  flags;
    u8  pad[3];
};

typedef int (*fn_get_block_t)(void *inode, u64 iblock, void *bh, int create);

extern int   init_module(void);
extern int   test_call_get_block(void *inode, u64 iblock, void *bh, int create);
extern slong test_call_direct_IO(int rw, void *iocb, const struct k_iovec *iov,
                                 s64 offset, ulong nr_segs);
extern u32   test_get_direct_bio_hits(void);
extern u32   test_get_direct_bio_bios(void);
extern u32   test_get_dir_warm_runs(void);
extern void  test_get_stats(u32 *fa, u32 *fc, u32 *fr, u32 *fb, u32 *ah, u32 *as);
extern void  test_reset_stats(void);

/* Simulated ARM32 mem_map + /dev/blk_burst + /dev/nx1_burst_ext VMAs for r106 Direct BIO tests */
#define MOCK_PHYS_BASE      0x80000000UL
#define MOCK_BLK_BURST_PA   0x80400000U
#define MOCK_BLK_BURST_SZ   (32U * 1024U * 1024U)
#define MOCK_EXT_BASE_PA    0x82400000U
#define MOCK_VA_BLK_BASE    0x30000000UL
#define MOCK_VA_EXT_BASE    0x40000000UL
#define MOCK_VA_BAD_BASE    0x50000000UL
#define MOCK_MAP_PAGES      ((0x04000000UL) >> 12) /* 64 MiB span = 16384 struct pages */

static u8    g_mock_mem_map[MOCK_MAP_PAGES * 32U];
u8          *mem_map          = g_mock_mem_map;
ulong        __pv_phys_offset = MOCK_PHYS_BASE;

static u32   g_mock_blk_burst_obj[4] = { 0U, MOCK_BLK_BURST_PA, MOCK_BLK_BURST_SZ, 0U };
static void *g_mock_g_blk_burst      = g_mock_blk_burst_obj;
static int   g_mock_blk_vm_ops_tag   = 0;
static u8    g_mock_mm[0x80];
static u8    g_mock_vma_blk[0x60];
static u8    g_mock_vma_ext[0x60];
static u8    g_mock_vma_bad[0x60];
static int   g_mock_ext_vm_ops_tag   = 0;
static int   g_mock_bad_vm_ops_tag   = 0;
static int   g_mock_mmap_sem_depth   = 0;
static int   g_mock_mmap_sem_locks   = 0;
static int   g_mock_pin_outstanding  = 0;
static int   g_mock_tail_pins        = 0;
static int   g_mock_dio_fallback_calls = 0;

/* Mock BIO & completion machinery for Direct Burst BIO fast path */
#define MAX_MOCK_BIOS 128
struct mock_bio {
    u64   bi_sector;   /* +0x00 */
    u32   pad08;       /* +0x08 */
    void *bi_bdev;     /* +0x0c */
    u32   bi_flags;    /* +0x10 */
    u32   pad14[3];    /* +0x14..+0x1f */
    u32   bi_size;     /* +0x20 */
    u32   pad24[5];    /* +0x24..+0x37 */
    void (*bi_end_io)(void *bio, int err); /* +0x38 */
    void *bi_private;  /* +0x3c */
    int   max_vecs;
    int   cur_vecs;
    int   alive;
    void *pages[256];
};
_Static_assert(offsetof(struct mock_bio, bi_sector)  == 0x00U, "bi_sector");
_Static_assert(offsetof(struct mock_bio, bi_bdev)    == 0x0cU, "bi_bdev");
_Static_assert(offsetof(struct mock_bio, bi_flags)   == 0x10U, "bi_flags");
_Static_assert(offsetof(struct mock_bio, bi_size)    == 0x20U, "bi_size");
_Static_assert(offsetof(struct mock_bio, bi_end_io)  == 0x38U, "bi_end_io");
_Static_assert(offsetof(struct mock_bio, bi_private) == 0x3cU, "bi_private");

static struct mock_bio  g_mock_bio_pool[MAX_MOCK_BIOS];
static int              g_mock_bio_alloc_idx   = 0;
static int              g_mock_bio_live        = 0;
static struct mock_bio *g_mock_queued_bios[MAX_MOCK_BIOS];
static int              g_mock_queued_cnt      = 0;
static u64              g_mock_expected_sec    = 0ULL;
static int              g_mock_check_lba       = 0;
static u64              g_mock_total_bio_bytes = 0ULL;
static int              g_mock_bio_fail_alloc_at = -1;
static int              g_mock_bio_max_pages   = 256;
static int              g_mock_bio_inject_err  = 0;
static int              g_mock_bio_clear_uptodate = 0;
static int              g_mock_wait_calls      = 0;
static int              g_mock_complete_calls  = 0;
static int              g_mock_dio_done_calls  = 0;
static int              g_mock_mu_at_wait      = -1;
static int              g_mock_pins_at_wait    = -1;
static int              g_mock_flushes_at_16m_direct = -1;
static int              g_mock_mu_at_16m_direct      = -1;
static u64              g_mock_flush_pts[8];
static int              g_mock_flush_pt_cnt          = 0;

/* ===== Mock Kernel & exFAT Structures matching exact #1456 offsets ===== */
static u8 g_aops[0x40];
static u8 g_fs_struct_mem[4 * 20];
static u8 g_sb[0x200];
static u8 g_p_fs[0x100];
static u8 g_bdev[0x40];
static u8 g_bd_inode[0x80];
static u8 g_bd_mapping[0x40];
static u8 g_page[0x40];
static u8 g_ei_and_inode[0x268 + 0x100]; /* ei at +0, inode at +0x268 */
static u8 g_bh[0x40];
static u8 g_dir_ep[32];

#define MOCK_MAP_SECS  4
#define MOCK_TOTAL_CLU (2 + MOCK_MAP_SECS * 4096) /* 16386 clusters */
static u8 g_amap_entries[MOCK_MAP_SECS * 8];
static u8 g_amap_bhs[MOCK_MAP_SECS][0x40];
static u8 g_amap_data[MOCK_MAP_SECS][512];

/* Mock call counters & knobs */
static int g_lock_super_depth = 0;
static int g_sm_depth = 0;
static int g_vol_flags_calls = 0;
static u32 g_last_vol_flag = 0;
static int g_alloc_calls = 0;
static s32 g_last_alloc_req = 0;
static int g_dir_cksum_calls = 0;
static int g_buf_modify_calls = 0;
static int g_orig_get_block_calls = 0;
static int g_write_failed_calls = 0;
static s64 g_write_failed_to = 0;
static int g_put_page_calls = 0;
static int g_mock_bdev_has_page = 0;
static ulong g_mock_bdev_page_idx = 0;
static slong g_mock_dio_ret = 0;
static fn_get_block_t g_mock_dio_seen_gb = NULL;

static void wr8(void *b, u32 o, u8 v)     { *(u8 *)((u8 *)b + o) = v; }
static void wr16(void *b, u32 o, u16 v)   { *(u16 *)((u8 *)b + o) = v; }
static void wr32(void *b, u32 o, u32 v)   { *(u32 *)((u8 *)b + o) = v; }
static void wr64(void *b, u32 o, u64 v)   { *(u64 *)((u8 *)b + o) = v; }
static void wrptr(void *b, u32 o, void *v){ *(void **)((u8 *)b + o) = v; }
static u32  rd32(const void *b, u32 o)    { return *(const u32 *)((const u8 *)b + o); }
static u64  rd64(const void *b, u32 o)    { return *(const u64 *)((const u8 *)b + o); }
static void *rdptr(const void *b, u32 o)  { return *(void *const *)((const u8 *)b + o); }

static void bitmap_set_clu(u32 clu) {
    u32 b = clu - 2U;
    u32 s = b >> 12;
    u32 o = b & 4095U;
    g_amap_data[s][o >> 3] |= (u8)(1U << (o & 7U));
}
static int bitmap_test_clu(u32 clu) {
    u32 b = clu - 2U;
    u32 s = b >> 12;
    u32 o = b & 4095U;
    return (g_amap_data[s][o >> 3] >> (o & 7U)) & 1;
}

typedef void (*fn_submit_io_t)(int rw, void *bio, void *inode, s64 file_offset);

static u8 g_fake_task[0x300];
static u8 g_fake_plug[0x20];
static int g_prep_mu_inited = 0;
static int g_prep_mu_depth = 0;
static int g_prep_mu_locks = 0;
static int g_submit_bio_calls = 0;
static int g_plug_finish_calls = 0;
static int g_plug_start_calls = 0;
static int g_mock_sim_bios = 0;       /* 0=none, 1=full 32M, 2=partial 12M then -EIO */
static int g_mu_depth_at_16m = -1;
static int g_flushes_at_16m = -1;
static int g_mu_depth_before_await = -1;
static void *g_mock_dio_seen_submit = NULL;

/* Mock kernel & exfat_core functions */
int test_valid_kptr(const void *p) { return p != NULL; }
void *test_current_task(void) { return g_fake_task; }
void __mutex_init(void *lock, const char *name, void *key) {
    assert(lock && name && key);
    g_prep_mu_inited++;
    g_prep_mu_depth = 0;
}
void mutex_lock(void *lock) {
    assert(lock != NULL && g_prep_mu_depth == 0);
    g_prep_mu_depth++;
    g_prep_mu_locks++;
}
void mutex_unlock(void *lock) {
    assert(lock != NULL && g_prep_mu_depth == 1);
    g_prep_mu_depth--;
}
static void reset_mock_direct_bio(void) {
    memset(g_mock_bio_pool, 0, sizeof(g_mock_bio_pool));
    g_mock_bio_alloc_idx   = 0;
    g_mock_bio_live        = 0;
    g_mock_queued_cnt      = 0;
    g_mock_expected_sec    = 0ULL;
    g_mock_check_lba       = 0;
    g_mock_total_bio_bytes = 0ULL;
    g_mock_bio_fail_alloc_at = -1;
    g_mock_bio_max_pages   = 256;
    g_mock_bio_inject_err  = 0;
    g_mock_bio_clear_uptodate = 0;
    g_mock_wait_calls      = 0;
    g_mock_complete_calls  = 0;
    g_mock_dio_done_calls  = 0;
    g_mock_mu_at_wait      = -1;
    g_mock_pins_at_wait    = -1;
    g_mock_flushes_at_16m_direct = -1;
    g_mock_mu_at_16m_direct      = -1;
    g_mock_flush_pt_cnt          = 0;
    memset(g_mock_flush_pts, 0, sizeof(g_mock_flush_pts));
    g_mock_dio_fallback_calls    = 0;
    g_mock_mmap_sem_depth  = 0;
    g_mock_mmap_sem_locks  = 0;
    g_mock_pin_outstanding = 0;
    for (u32 i = 0; i < MOCK_MAP_PAGES; i++) {
        *(u32 *)(g_mock_mem_map + (i << 5) + 0x00U) = 0U;
        *(int *)(g_mock_mem_map + (i << 5) + 0x10U) = 1;
    }
}

void *bio_alloc(u32 gfp_mask, int nr_iovecs) {
    assert(gfp_mask == 0xd0U && nr_iovecs > 0 && nr_iovecs <= 256);
    int idx = g_mock_bio_alloc_idx++;
    if (g_mock_bio_fail_alloc_at >= 0 && idx == g_mock_bio_fail_alloc_at)
        return NULL;
    assert(idx < MAX_MOCK_BIOS);
    struct mock_bio *b = &g_mock_bio_pool[idx];
    memset(b, 0, sizeof(*b));
    b->bi_flags = 1U; /* BIO_UPTODATE */
    b->max_vecs = nr_iovecs;
    b->alive    = 1;
    g_mock_bio_live++;
    return b;
}

int bio_add_page(void *bio, void *page, u32 len, u32 offset) {
    struct mock_bio *b = (struct mock_bio *)bio;
    assert(b && b->alive && page && len == 4096U && offset == 0U);
    assert((u8 *)page >= g_mock_mem_map &&
           (u8 *)page < g_mock_mem_map + sizeof(g_mock_mem_map));
    /* Every page added to a BIO MUST currently be pinned (_count >= 2)! */
    assert(*(int *)((u8 *)page + 0x10U) >= 2);
    if (b->cur_vecs >= b->max_vecs || b->cur_vecs >= g_mock_bio_max_pages)
        return 0;
    b->pages[b->cur_vecs++] = page;
    b->bi_size += len;
    return (int)len;
}

void bio_put(void *bio) {
    struct mock_bio *b = (struct mock_bio *)bio;
    assert(b && b->alive && g_mock_bio_live > 0);
    b->alive = 0;
    g_mock_bio_live--;
}

void submit_bio(int rw, void *bio) {
    assert(bio != NULL);
    g_submit_bio_calls++;
    /* Direct-BIO pool entries live inside g_mock_bio_pool */
    if ((u8 *)bio >= (u8 *)g_mock_bio_pool &&
        (u8 *)bio < (u8 *)(g_mock_bio_pool + MAX_MOCK_BIOS)) {
        assert(rw == 0x11); /* WRITE | REQ_SYNC (WRITE_ODIRECT) */
        struct mock_bio *b = (struct mock_bio *)bio;
        assert(b->alive && b->bi_bdev == g_bdev && b->bi_size > 0U && b->bi_end_io != NULL);
        if (g_mock_check_lba) {
            assert(b->bi_sector == g_mock_expected_sec);
            g_mock_expected_sec += (u64)(b->bi_size >> 9);
        }
        g_mock_total_bio_bytes += (u64)b->bi_size;
        assert(g_mock_queued_cnt < MAX_MOCK_BIOS);
        g_mock_queued_bios[g_mock_queued_cnt++] = b;
    } else {
        assert((rw & 1) == 1);
    }
}

void blk_finish_plug(void *plug) {
    assert(plug != NULL);
    if (rdptr(g_fake_task, 0x26c) == plug) {
        wrptr(g_fake_task, 0x26c, NULL);
    }
    if (plug == g_fake_plug || g_mock_queued_cnt > 0) {
        g_plug_finish_calls++;
        if (plug == g_fake_plug && g_mock_queued_cnt > 0 && g_mock_flush_pt_cnt < 8) {
            g_mock_flush_pts[g_mock_flush_pt_cnt++] = g_mock_total_bio_bytes;
        }
        if (g_mock_total_bio_bytes == 16ULL * 1024ULL * 1024ULL &&
            g_mock_flushes_at_16m_direct < 0) {
            g_mock_flushes_at_16m_direct = g_plug_finish_calls;
            g_mock_mu_at_16m_direct      = g_prep_mu_depth;
        }
    }
}

void blk_start_plug(void *plug) {
    assert(plug != NULL);
    if (rdptr(g_fake_task, 0x26c) == NULL) {
        wrptr(g_fake_task, 0x26c, plug);
    }
    if (plug == g_fake_plug) {
        g_plug_start_calls++;
    }
}

void __init_waitqueue_head(void *q, const char *name, void *key) {
    assert(q && name && key);
    *(void **)q = q;
    *((void **)q + 1) = q;
}

void complete(void *comp) {
    assert(comp != NULL);
    *(u32 *)comp += 1U;
    g_mock_complete_calls++;
}

void wait_for_completion(void *comp) {
    assert(comp != NULL);
    g_mock_wait_calls++;
    /* Verify prep mutex is ALREADY unlocked AND all DMA pages are STILL pinned before completion! */
    g_mock_mu_at_wait = g_prep_mu_depth;
    int pinned_now = 0;
    for (int i = 0; i < g_mock_queued_cnt; i++) {
        struct mock_bio *b = g_mock_queued_bios[i];
        for (int p = 0; p < b->cur_vecs; p++) {
            assert(*(int *)((u8 *)b->pages[p] + 0x10U) >= 2);
            pinned_now++;
        }
    }
    g_mock_pins_at_wait = pinned_now;
    /* Now fire hardware completion callbacks for all queued BIOs! */
    for (int i = 0; i < g_mock_queued_cnt; i++) {
        struct mock_bio *b = g_mock_queued_bios[i];
        int err = (i == g_mock_queued_cnt - 1) ? g_mock_bio_inject_err : 0;
        if (err != 0 || (i == g_mock_queued_cnt - 1 && g_mock_bio_clear_uptodate))
            b->bi_flags &= ~1U;
        b->bi_end_io(b, err);
    }
    g_mock_queued_cnt = 0;
    assert(*(u32 *)comp >= 1U);
}

void inode_dio_done(void *inode) {
    u32 *cnt = (u32 *)((u8 *)inode + 0xb4U);
    assert(*cnt > 0U);
    (*cnt)--;
    g_mock_dio_done_calls++;
}

int __get_page_tail(void *page) {
    g_mock_tail_pins++;
    *(int *)((u8 *)page + 0x10U) += 1;
    return 1;
}

void lock_super(void *sb)   { (void)sb; assert(g_lock_super_depth == 0); g_lock_super_depth++; }
void unlock_super(void *sb) { (void)sb; assert(g_lock_super_depth == 1); g_lock_super_depth--; }
void add_preempt_count(int v) { (void)v; }
void sub_preempt_count(int v) { (void)v; }
void preempt_schedule(void) {}
int  printk(const char *fmt, ...) { (void)fmt; return 0; }
void put_page(void *pg) {
    if (pg == g_page) {
        g_put_page_calls++;
    } else {
        assert((u8 *)pg >= g_mock_mem_map &&
               (u8 *)pg < g_mock_mem_map + sizeof(g_mock_mem_map));
        int *cnt = (int *)((u8 *)pg + 0x10U);
        assert(*cnt >= 2);
        (*cnt)--;
    }
}

void down_read(void *sem) {
    assert(sem == g_mock_mm + 0x34U && g_mock_mmap_sem_depth == 0);
    /* Verify mmap_sem is NEVER acquired while BIOs are already plugged! */
    assert(g_mock_queued_cnt == 0);
    g_mock_mmap_sem_depth++;
    g_mock_mmap_sem_locks++;
}
void up_read(void *sem) {
    assert(sem == g_mock_mm + 0x34U && g_mock_mmap_sem_depth == 1);
    g_mock_mmap_sem_depth--;
}
void *find_vma(void *mm, ulong addr) {
    assert(mm == g_mock_mm && g_mock_mmap_sem_depth == 1);
    if (addr >= MOCK_VA_BLK_BASE && addr < MOCK_VA_BLK_BASE + 32UL * 1024UL * 1024UL)
        return g_mock_vma_blk;
    if (addr >= MOCK_VA_EXT_BASE && addr < MOCK_VA_EXT_BASE + 24UL * 1024UL * 1024UL)
        return g_mock_vma_ext;
    if (addr >= MOCK_VA_BAD_BASE && addr < MOCK_VA_BAD_BASE + 16UL * 1024UL * 1024UL)
        return g_mock_vma_bad;
    return NULL;
}
static int mock_ext_resolve_vma(void *vma, ulong uaddr, ulong ulen, u32 *out_pa) {
    assert(g_mock_mmap_sem_depth == 1);
    if (vma != g_mock_vma_ext || ulen == 0UL || ulen > (4UL << 20))
        return 0;
    if (rdptr(vma, 0x44U) != (void *)&g_mock_ext_vm_ops_tag)
        return 0;
    ulong rel = uaddr - MOCK_VA_EXT_BASE;
    if ((rel >> 22) != ((rel + ulen - 1UL) >> 22))
        return 0; /* straddles 4 MiB chunk */
    *out_pa = MOCK_EXT_BASE_PA + (u32)rel;
    return 1;
}

static void mock_sm_P(void *sem) {
    assert(sem == g_fs_struct_mem + 20 + 8); /* drv=1 */
    assert(g_sm_depth == 0);
    g_sm_depth++;
}
static void mock_sm_V(void *sem) {
    assert(sem == g_fs_struct_mem + 20 + 8);
    assert(g_sm_depth == 1);
    g_sm_depth--;
}
static void mock_fs_set_vol_flags(void *sb, u32 fl, int sync) {
    assert(sb == g_sb);
    (void)sync;
    g_vol_flags_calls++;
    g_last_vol_flag = fl;
}
static u32 mock_test_alloc_bitmap(void *sb, u32 b_start) {
    assert(sb == g_sb);
    u32 max_b = MOCK_TOTAL_CLU - 2U;
    for (u32 i = 0; i < max_b; i++) {
        u32 idx = (b_start + i) % max_b;
        if (!bitmap_test_clu(idx + 2U))
            return idx + 2U;
    }
    return 0xFFFFFFFFU;
}
static s32 mock_exfat_alloc_cluster(void *sb, s32 num_alloc, struct exfat_chain *pc) {
    assert(sb == g_sb);
    assert(g_lock_super_depth == 1 && g_sm_depth == 1);
    g_alloc_calls++;
    g_last_alloc_req = num_alloc;
    u32 cur = pc->dir;
    s32 got = 0;
    pc->dir = 0xFFFFFFFFU;
    for (s32 i = 0; i < num_alloc; i++) {
        u32 found = mock_test_alloc_bitmap(sb, cur - 2U);
        if (found == 0xFFFFFFFFU) break;
        if (found != cur && pc->flags == 3) pc->flags = 1;
        bitmap_set_clu(found);
        if (pc->dir == 0xFFFFFFFFU) pc->dir = found;
        got++;
        cur = found + 1U;
    }
    pc->size += got;
    wr32(g_p_fs, 0x60, cur < MOCK_TOTAL_CLU ? cur : 2U);
    return got;
}
static u32  g_mock_dir_sec = 999U;
static u8   g_mock_dir_bh[0x40];
static int  g_mock_dir_bh_refs = 0;
static u64  g_mock_warmed_secs[128];
static int  g_mock_warmed_cnt = 0;
static int  g_mock_dir_cache_hit = 0;

void *__find_get_block(void *bdev, u64 block, u32 size) {
    assert(bdev == g_bdev && size == 512U);
    assert(g_lock_super_depth == 0 && g_sm_depth == 0 && g_prep_mu_depth == 1);
    if (g_mock_dir_cache_hit) {
        *(ulong *)(g_mock_dir_bh + 0x00U) = 1UL; /* BH_Uptodate */
        g_mock_dir_bh_refs++;
        return g_mock_dir_bh;
    }
    for (int i = 0; i < g_mock_warmed_cnt; i++) {
        if (g_mock_warmed_secs[i] == block) {
            *(ulong *)(g_mock_dir_bh + 0x00U) = 1UL; /* BH_Uptodate */
            g_mock_dir_bh_refs++;
            return g_mock_dir_bh;
        }
    }
    return NULL;
}
void __breadahead(void *bdev, u64 block, u32 size) {
    assert(bdev == g_bdev && size == 512U);
    assert(g_lock_super_depth == 0 && g_sm_depth == 0 && g_prep_mu_depth == 1);
    assert(g_mock_warmed_cnt < 128);
    g_mock_warmed_secs[g_mock_warmed_cnt++] = block;
}
void __brelse(void *bh) {
    assert(bh == g_mock_dir_bh && g_mock_dir_bh_refs > 0);
    g_mock_dir_bh_refs--;
}

static void *mock_get_entry_in_dir(void *sb, void *dir_chain, s32 entry, u32 *sec) {
    assert(sb == g_sb);
    assert(dir_chain == g_ei_and_inode);
    assert(entry == 42 + 1);
    *sec = g_mock_dir_sec;
    return g_dir_ep;
}
static void mock_buf_modify(void *sb, u32 sec) {
    assert(sb == g_sb && sec == g_mock_dir_sec);
    g_buf_modify_calls++;
}
static void mock_update_cksum(void *sb, void *dir_chain, s32 entry) {
    assert(sb == g_sb && dir_chain == g_ei_and_inode && entry == 42);
    g_dir_cksum_calls++;
}
static u8   mock_get_flag(void *ep)          { return ((u8 *)ep)[1]; }
static void mock_set_flag(void *ep, u8 f)    { ((u8 *)ep)[1] = f; }
static u32  mock_get_clu0(void *ep)          { return *(u32 *)((u8 *)ep + 20); }
static void mock_set_clu0(void *ep, u32 c)   { *(u32 *)((u8 *)ep + 20) = c; }
static u32  mock_find_get_pages(void *mapping, ulong start, u32 nr, void **pages) {
    assert(mapping == g_bd_mapping && nr == 1);
    if (!g_mock_bdev_has_page) return 0;
    if (g_mock_bdev_page_idx < start) return 0;
    wr32(g_page, 0x08, (u32)g_mock_bdev_page_idx);
    pages[0] = g_page;
    return 1;
}
static int mock_orig_get_block(void *inode, u64 iblock, void *bh, int create) {
    (void)inode; (void)iblock; (void)bh; (void)create;
    assert(g_lock_super_depth == 0 && g_sm_depth == 0);
    g_orig_get_block_calls++;
    return 1234; /* sentinel proving fallback fired */
}
static slong mock_orig_direct_IO(int rw, void *iocb, const struct k_iovec *iov,
                                 s64 offset, ulong nr_segs) {
    (void)rw; (void)iocb; (void)iov; (void)offset; (void)nr_segs;
    return 0;
}
static void mock_write_failed(void *mapping, s64 to) {
    (void)mapping;
    g_write_failed_calls++;
    g_write_failed_to = to;
}

slong __blockdev_direct_IO(int rw, void *iocb, void *inode, void *bdev,
                           const struct k_iovec *iov, s64 offset,
                           ulong nr_segs, fn_get_block_t get_block,
                           void *end_io, void *submit_io, int flags) {
    (void)iocb; (void)bdev; (void)iov; (void)nr_segs; (void)end_io;
    assert(flags == 3);
    g_mock_dio_fallback_calls++;
    g_mock_dio_seen_gb = get_block;
    g_mock_dio_seen_submit = submit_io;

    if (g_mock_sim_bios == 1) {
        assert(submit_io != NULL);
        fn_submit_io_t sub = (fn_submit_io_t)submit_io;
        u8 fake_bio[0x40];
        for (int k = 0; k < 8; k++) {
            memset(fake_bio, 0, sizeof(fake_bio));
            wr32(fake_bio, 0x20, 4U * 1024U * 1024U); /* bio->bi_size = 4 MiB */
            sub(rw, fake_bio, inode, offset + (s64)k * 4LL * 1024LL * 1024LL);
            if (k == 3) {
                /* Right at 16 MiB: plug MUST have flushed once, mutex STILL held! */
                g_mu_depth_at_16m = g_prep_mu_depth;
                g_flushes_at_16m  = g_plug_finish_calls;
            }
        }
        /* Right before dio_await_completion() sleeps: mutex MUST already be unlocked! */
        g_mu_depth_before_await = g_prep_mu_depth;
    } else if (g_mock_sim_bios == 2) {
        assert(submit_io != NULL);
        fn_submit_io_t sub = (fn_submit_io_t)submit_io;
        u8 fake_bio[0x40];
        for (int k = 0; k < 3; k++) {
            memset(fake_bio, 0, sizeof(fake_bio));
            wr32(fake_bio, 0x20, 4U * 1024U * 1024U);
            sub(rw, fake_bio, inode, offset + (s64)k * 4LL * 1024LL * 1024LL);
        }
        g_mu_depth_before_await = g_prep_mu_depth; /* Only 12M/32M submitted -> still held! */
    }
    return g_mock_dio_ret;
}

ulong kallsyms_lookup_name(const char *name) {
    if (strstr(name, "exfat_aops"))                return (ulong)g_aops;
    if (strstr(name, "exfat_direct_IO"))           return (ulong)mock_orig_direct_IO;
    if (strstr(name, "exfat_get_block"))           return (ulong)mock_orig_get_block;
    if (strstr(name, "exfat_write_failed"))        return (ulong)mock_write_failed;
    if (strstr(name, "fs_struct"))                 return (ulong)g_fs_struct_mem;
    if (strstr(name, "sm_P"))                      return (ulong)mock_sm_P;
    if (strstr(name, "sm_V"))                      return (ulong)mock_sm_V;
    if (strstr(name, "fs_set_vol_flags"))          return (ulong)mock_fs_set_vol_flags;
    if (strstr(name, "test_alloc_bitmap"))         return (ulong)mock_test_alloc_bitmap;
    if (strstr(name, "get_entry_in_dir"))          return (ulong)mock_get_entry_in_dir;
    if (strstr(name, "buf_modify"))                return (ulong)mock_buf_modify;
    if (strstr(name, "update_dir_checksum"))       return (ulong)mock_update_cksum;
    if (strstr(name, "find_get_pages"))            return (ulong)mock_find_get_pages;
    if (strcmp(name, "blk_burst_vm_ops") == 0)     return (ulong)&g_mock_blk_vm_ops_tag;
    if (strcmp(name, "g_blk_burst") == 0)          return (ulong)&g_mock_g_blk_burst;
    if (strstr(name, "nx1_burst_ext_resolve_vma")) return (ulong)mock_ext_resolve_vma;
    return 0;
}

static void *inode_ptr(void) { return g_ei_and_inode + 0x268; }

static void reset_fs_and_inode(void) {
    memset(g_sb, 0, sizeof(g_sb));
    memset(g_p_fs, 0, sizeof(g_p_fs));
    memset(g_bdev, 0, sizeof(g_bdev));
    memset(g_bd_inode, 0, sizeof(g_bd_inode));
    memset(g_bd_mapping, 0, sizeof(g_bd_mapping));
    memset(g_ei_and_inode, 0, sizeof(g_ei_and_inode));
    memset(g_dir_ep, 0, sizeof(g_dir_ep));
    memset(g_amap_entries, 0, sizeof(g_amap_entries));
    memset(g_amap_bhs, 0, sizeof(g_amap_bhs));
    memset(g_amap_data, 0, sizeof(g_amap_data));

    for (int i = 0; i < MOCK_MAP_SECS; i++) {
        wrptr(g_amap_bhs[i], 0x1c, g_amap_data[i]);
        wrptr(g_amap_entries, (u32)(i * 8 + 4), g_amap_bhs[i]);
    }

    wrptr(g_bdev, 0x08, g_bd_inode);
    wr32(g_bd_inode, 0x5c, 9);
    wrptr(g_bd_inode, 0x20, g_bd_mapping);

    wr8(g_sb, 0x0d, 9);
    wr32(g_sb, 0x10, 512);
    wrptr(g_sb, 0x9c, g_bdev);
    wrptr(g_sb, 0x194, g_p_fs);

    wr32(g_p_fs, 0x00, 1); /* drv = 1 */
    wr32(g_p_fs, 0x04, 7); /* EXFAT */
    wr32(g_p_fs, 0x10, MOCK_TOTAL_CLU);
    wr32(g_p_fs, 0x18, 17); /* 128 KiB */
    wr32(g_p_fs, 0x1c, 256);
    wr32(g_p_fs, 0x20, 8);
    wr32(g_p_fs, 0x34, 4096); /* data_start_sector */
    wr32(g_p_fs, 0x54, MOCK_MAP_SECS);
    wrptr(g_p_fs, 0x58, g_amap_entries);
    wr32(g_p_fs, 0x60, 100); /* clu_srch_ptr */
    wr32(g_p_fs, 0x7c, 0);
    wrptr(g_p_fs, 0x80, (void *)mock_exfat_alloc_cluster);
    wrptr(g_p_fs, 0xb8, (void *)mock_get_flag);
    wrptr(g_p_fs, 0xbc, (void *)mock_set_flag);
    wrptr(g_p_fs, 0xc0, (void *)mock_get_clu0);
    wrptr(g_p_fs, 0xc4, (void *)mock_set_clu0);
    wr32(g_p_fs, 0xd8, 512);
    wr32(g_p_fs, 0xdc, 9);

    void *ino = inode_ptr();
    wr16(ino, 0x00, 0x81a4); /* S_IFREG */
    wrptr(ino, 0x1c, g_sb);
    wr32(ino, 0x28, 1001);
    wr64(ino, 0x38, 0ULL);
    wr32(ino, 0x5c, 9);

    wr32(g_ei_and_inode, 0x0c, 42);         /* fid.entry */
    wr32(g_ei_and_inode, 0x18, 0xFFFFFFFFU);/* empty */
    wr8(g_ei_and_inode, 0x28, 3);           /* ALLOC_NO_FAT_CHAIN */
    wr64(g_ei_and_inode, 0x250, 0ULL);      /* mmu_private = 0 */

    g_lock_super_depth = 0;
    g_sm_depth = 0;
    g_vol_flags_calls = 0;
    g_alloc_calls = 0;
    g_last_alloc_req = 0;
    g_dir_cksum_calls = 0;
    g_buf_modify_calls = 0;
    g_orig_get_block_calls = 0;
    g_write_failed_calls = 0;
    g_put_page_calls = 0;
    g_mock_bdev_has_page = 0;
    test_reset_stats();
}

static void init_bh(u32 b_size) {
    memset(g_bh, 0, sizeof(g_bh));
    wr32(g_bh, 0x18, b_size);
}

int main(void) {
    /* 1. Init refuses mismatched aops, succeeds on valid aops */
    memset(g_aops, 0, sizeof(g_aops));
    wrptr(g_aops, 0x2c, (void *)0xdeadbeefUL);
    assert(init_module() == -22);
    wrptr(g_aops, 0x2c, (void *)mock_orig_direct_IO);
    assert(init_module() == 0);
    assert(rdptr(g_aops, 0x2c) != (void *)mock_orig_direct_IO);
    assert(init_module() == -17); /* -EEXIST if re-armed */
    printf("[PASS 01] init_module safety & aops hook\n");

    /* 2. Brand-new JPG (6952 KiB = 54.3125 clusters -> 55 clusters, tail 80 secs) */
    reset_fs_and_inode();
    init_bh(6952U * 1024U);
    assert(test_call_get_block(inode_ptr(), 0ULL, g_bh, 1) == 0);
    assert(g_alloc_calls == 1 && g_last_alloc_req == 55);
    assert(g_dir_cksum_calls == 1 && g_buf_modify_calls == 1);
    assert(mock_get_clu0(g_dir_ep) == 100 && mock_get_flag(g_dir_ep) == 3);
    assert(rd32(g_ei_and_inode, 0x18) == 100);
    assert(rd64(g_ei_and_inode, 0x250) == 6952ULL * 1024ULL);
    assert(rd32(g_bh, 0x18) == 6952U * 1024U);
    assert(rd64(g_bh, 0x10) == 4096ULL + ((100ULL - 2ULL) << 8));
    assert((rd32(g_bh, 0x00) & 0x60U) == 0x20U); /* BH_Mapped=1, BH_New=0 (no bdev alias!) */
    assert(g_lock_super_depth == 0 && g_sm_depth == 0);
    printf("[PASS 02] brand-new JPG 6952 KiB batch=55 clus, 1 cksum, 0 BH_New\n");

    /* 3. SRW_1 (16 MiB = 128 clus) + contiguous SRW_2 (15544 KiB = 122 clus, 0 cksum!) */
    reset_fs_and_inode();
    init_bh(16U * 1024U * 1024U);
    assert(test_call_get_block(inode_ptr(), 0ULL, g_bh, 1) == 0);
    assert(g_alloc_calls == 1 && g_last_alloc_req == 128 && g_dir_cksum_calls == 1);
    assert(rd64(g_ei_and_inode, 0x250) == 16ULL * 1024ULL * 1024ULL);
    wr64(inode_ptr(), 0x38, 16ULL * 1024ULL * 1024ULL); /* generic_file_direct_write updated i_size */

    init_bh(15544U * 1024U);
    assert(test_call_get_block(inode_ptr(), 32768ULL, g_bh, 1) == 0);
    assert(g_alloc_calls == 2 && g_last_alloc_req == 122);
    assert(g_dir_cksum_calls == 1); /* ZERO extra dir_checksum on SRW_2! */
    assert(rd32(g_ei_and_inode, 0x18) == 100);
    assert(rd32(g_ei_and_inode, 0x38) == 249);
    assert(rd32(g_ei_and_inode, 0x3c) == 100 + 249);
    assert(rd64(g_ei_and_inode, 0x250) == (16384ULL + 15544ULL) * 1024ULL);
    assert(rd64(g_bh, 0x10) == 4096ULL + ((228ULL - 2ULL) << 8));
    assert(rd32(g_bh, 0x18) == 15544U * 1024U);
    printf("[PASS 03] SRW_1 (128 clus, 1 cksum) + SRW_2 (122 clus, 0 cksum)\n");

    /* 4. Large file crossing hint_bmap 1024-cluster (128 MiB) boundary */
    reset_fs_and_inode();
    for (int chunk = 0; chunk < 9; chunk++) {
        init_bh(16U * 1024U * 1024U);
        assert(test_call_get_block(inode_ptr(), (u64)chunk * 32768ULL, g_bh, 1) == 0);
        wr64(inode_ptr(), 0x38, (u64)(chunk + 1) * 16ULL * 1024ULL * 1024ULL);
    }
    assert(rd32(g_ei_and_inode, 0x40) == 2); /* 0 and 1024 populated */
    assert(rd32(g_ei_and_inode, 0x44) == 100);
    assert(rd32(g_ei_and_inode, 0x48) == 100 + 1024);
    printf("[PASS 04] hint_bmap 1024-cluster boundary exact\n");

    /* 5. Bitmap sector boundary crossing (hint=4094 -> crosses bit 4096 into sector 1) */
    reset_fs_and_inode();
    wr32(g_p_fs, 0x60, 4094);
    init_bh(8U * 128U * 1024U);
    assert(test_call_get_block(inode_ptr(), 0ULL, g_bh, 1) == 0);
    assert(g_alloc_calls == 1 && g_last_alloc_req == 8);
    assert(rd32(g_ei_and_inode, 0x18) == 4094);
    for (u32 c = 4094; c < 4102; c++) assert(bitmap_test_clu(c) == 1);
    printf("[PASS 05] bitmap 4096-bit sector boundary crossing exact\n");

    /* 6. bdev page IN range -> MUST set BH_New and call put_page */
    reset_fs_and_inode();
    u64 expect_sec = 4096ULL + ((100ULL - 2ULL) << 8);
    g_mock_bdev_has_page = 1;
    g_mock_bdev_page_idx = (ulong)((expect_sec + 1000ULL) >> 3);
    init_bh(16U * 1024U * 1024U);
    assert(test_call_get_block(inode_ptr(), 0ULL, g_bh, 1) == 0);
    assert((rd32(g_bh, 0x00) & 0x60U) == 0x60U); /* BH_Mapped | BH_New */
    assert(g_put_page_calls == 1);
    printf("[PASS 06] bdev metadata page in range -> BH_New set + put_page\n");

    /* 7. bdev page AFTER range -> skips BH_New and calls put_page */
    reset_fs_and_inode();
    g_mock_bdev_has_page = 1;
    g_mock_bdev_page_idx = (ulong)((expect_sec + 32768ULL + 8ULL) >> 3);
    init_bh(16U * 1024U * 1024U);
    assert(test_call_get_block(inode_ptr(), 0ULL, g_bh, 1) == 0);
    assert((rd32(g_bh, 0x00) & 0x60U) == 0x20U); /* BH_Mapped only */
    assert(g_put_page_calls == 1);
    printf("[PASS 07] bdev page beyond span -> BH_New skipped + put_page\n");

    /* 8. Fragmented run: only 10 free clusters at hint=100, then cluster 110 used */
    reset_fs_and_inode();
    bitmap_set_clu(110);
    init_bh(16U * 1024U * 1024U);
    assert(test_call_get_block(inode_ptr(), 0ULL, g_bh, 1) == 0);
    assert(g_alloc_calls == 1 && g_last_alloc_req == 10);
    assert(rd32(g_bh, 0x18) == 10U * 128U * 1024U);
    /* Next call at iblock = 10*256 hits used cluster 110 -> clean stock fallback! */
    init_bh(16U * 1024U * 1024U);
    assert(test_call_get_block(inode_ptr(), 2560ULL, g_bh, 1) == 1234);
    assert(g_orig_get_block_calls == 1);
    printf("[PASS 08] partial contiguous run (10 clus) + fragmented fallback\n");

    /* 9. Already-fragmented file (fid.flags == 1) -> clean fallback */
    reset_fs_and_inode();
    wr8(g_ei_and_inode, 0x28, 1);
    init_bh(16U * 1024U * 1024U);
    assert(test_call_get_block(inode_ptr(), 0ULL, g_bh, 1) == 1234);
    assert(g_orig_get_block_calls == 1);
    printf("[PASS 09] fragmented file (flags==1) fallback\n");

    /* 10. Sub-cluster offset or sparse hole -> clean fallback */
    reset_fs_and_inode();
    wr32(g_ei_and_inode, 0x18, 100);
    wr64(g_ei_and_inode, 0x250, 6952ULL * 1024ULL); /* partial last cluster */
    wr64(inode_ptr(), 0x38, 6952ULL * 1024ULL);
    init_bh(4U * 1024U * 1024U);
    assert(test_call_get_block(inode_ptr(), 13904ULL, g_bh, 1) == 1234);
    /* Sparse jump past partial cluster */
    init_bh(4U * 1024U * 1024U);
    assert(test_call_get_block(inode_ptr(), 55ULL * 256ULL, g_bh, 1) == 1234);
    assert(g_orig_get_block_calls == 2);
    printf("[PASS 10] sub-cluster & sparse-hole fallback\n");

    /* 11. Fast Path A: preallocated overwrite/read contiguous 16 MiB capped at last_block */
    reset_fs_and_inode();
    wr32(g_ei_and_inode, 0x18, 200);
    wr64(g_ei_and_inode, 0x250, 20ULL * 1024ULL * 1024ULL);
    wr64(inode_ptr(), 0x38, 10ULL * 1024ULL * 1024ULL); /* i_size = 10 MiB */
    init_bh(16U * 1024U * 1024U);
    assert(test_call_get_block(inode_ptr(), 0ULL, g_bh, 1) == 0);
    assert(g_alloc_calls == 0 && g_sm_depth == 0);
    assert(rd32(g_bh, 0x18) == 10U * 1024U * 1024U); /* capped at last_block! */
    assert((rd32(g_bh, 0x00) & 0x60U) == 0x20U);
    assert(rd64(g_bh, 0x10) == 4096ULL + ((200ULL - 2ULL) << 8));
    printf("[PASS 11] Fast Path A contiguous prealloc/read capped at i_size\n");

    /* 12. EOF read (iblock >= last_block && create == 0) -> unmapped 0 */
    reset_fs_and_inode();
    wr64(inode_ptr(), 0x38, 4096ULL);
    init_bh(4096U);
    assert(test_call_get_block(inode_ptr(), 8ULL, g_bh, 0) == 0);
    assert(rd32(g_bh, 0x00) == 0);
    assert(rd32(g_bh, 0x18) == 4096U);
    printf("[PASS 12] EOF read returns unmapped 0\n");

    /* 13. Non-EXFAT / directory / dev_ejected safety */
    reset_fs_and_inode();
    wr32(g_p_fs, 0x04, 15); /* FAT32 */
    init_bh(16U * 1024U * 1024U);
    assert(test_call_get_block(inode_ptr(), 0ULL, g_bh, 1) == 1234);
    reset_fs_and_inode();
    wr16(inode_ptr(), 0x00, 0x41ed); /* S_IFDIR */
    init_bh(16U * 1024U * 1024U);
    assert(test_call_get_block(inode_ptr(), 0ULL, g_bh, 1) == 1234);
    printf("[PASS 13] non-EXFAT & directory fallback\n");

    /* 14. nx1_exfat_direct_IO error propagation -> exfat_write_failed */
    reset_fs_and_inode();
    memset(g_fake_task, 0, sizeof(g_fake_task));
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    u8 iocb[0x40], file[0x100], mapping[0x40];
    memset(iocb, 0, sizeof(iocb));
    memset(file, 0, sizeof(file));
    memset(mapping, 0, sizeof(mapping));
    wrptr(iocb, 0x14, file);
    wrptr(file, 0x80, mapping);
    wrptr(mapping, 0x00, inode_ptr());
    struct k_iovec iovs[2] = { { NULL, 4096 }, { NULL, 8192 } };
    g_mock_dio_ret = -5;
    assert(g_prep_mu_inited == 1);
    assert(test_call_direct_IO(1 /* WRITE */, iocb, iovs, 0x100000000LL, 2) == -5);
    assert(g_mock_dio_seen_gb != NULL);
    assert(g_prep_mu_depth == 0);
    assert(g_write_failed_calls == 1);
    assert(g_write_failed_to == 0x100000000LL + 12288LL);
    printf("[PASS 14] direct_IO error propagation + 64-bit offset exact\n");

    /* 15. 32 MiB SRW writev(8x4M): g_dio_prep_mu held across 16 MiB plug flush,
     *     then flushed & unlocked at 32 MiB BEFORE dio_await_completion()! */
    reset_fs_and_inode();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    g_prep_mu_locks = 0;
    g_submit_bio_calls = 0;
    g_plug_finish_calls = 0;
    g_plug_start_calls = 0;
    g_mu_depth_at_16m = -1;
    g_flushes_at_16m = -1;
    g_mu_depth_before_await = -1;
    g_mock_sim_bios = 1;
    g_mock_dio_ret = 32L * 1024L * 1024L;
    struct k_iovec iovs8[8];
    for (int k = 0; k < 8; k++) {
        iovs8[k].iov_base = NULL;
        iovs8[k].iov_len  = 4U * 1024U * 1024U;
    }
    assert(test_call_direct_IO(1 /* WRITE */, iocb, iovs8, 0LL, 8) == 32L * 1024L * 1024L);
    assert(g_prep_mu_locks == 1);
    assert(g_submit_bio_calls == 8);
    assert(g_flushes_at_16m == 1);         /* Flushed once right at 16 MiB! */
    assert(g_mu_depth_at_16m == 1);        /* Mutex STILL held across chunks 5..8! */
    assert(g_mu_depth_before_await == 0);  /* Mutex ALREADY unlocked before await! */
    assert(g_plug_finish_calls == 2 && g_plug_start_calls == 2);
    assert(g_prep_mu_depth == 0);
    printf("[PASS 15] 32M SRW: 16M early plug flush + unlock before dio_await\n");

    /* 16. Mid-writev -EIO after 12M/32M: cleanup flushes plug & unlocks g_dio_prep_mu */
    reset_fs_and_inode();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    g_submit_bio_calls = 0;
    g_plug_finish_calls = 0;
    g_plug_start_calls = 0;
    g_mu_depth_before_await = -1;
    g_mock_sim_bios = 2;
    g_mock_dio_ret = -5;
    assert(test_call_direct_IO(1 /* WRITE */, iocb, iovs8, 0LL, 8) == -5);
    assert(g_submit_bio_calls == 3);
    assert(g_mu_depth_before_await == 1);  /* Not prematurely unlocked on 12M! */
    assert(g_plug_finish_calls == 1 && g_plug_start_calls == 1);
    assert(g_prep_mu_depth == 0);          /* Fallback cleanup unlocked safely! */
    assert(g_write_failed_calls == 1);
    printf("[PASS 16] partial-BIO error safely flushes plug & unlocks prep mutex\n");

    /* 17. O_DIRECT READ bypasses g_dio_prep_mu and submit_io completely */
    reset_fs_and_inode();
    g_mock_sim_bios = 0;
    g_prep_mu_locks = 0;
    g_mock_dio_ret = 4096;
    assert(test_call_direct_IO(0 /* READ */, iocb, iovs, 0LL, 1) == 4096);
    assert(g_prep_mu_locks == 0);
    assert(g_mock_dio_seen_submit == NULL);
    assert(g_prep_mu_depth == 0);
    printf("[PASS 17] O_DIRECT READ bypasses prep mutex & submit_io\n");

    /* 18. Sub-page O_DIRECT WRITE (offset=512 or len=512) bypasses prep gate
     *     so dio_zero_block boundary BIOs can NEVER skew submitted_bytes! */
    struct k_iovec subpage_iov = { NULL, 512 };
    g_prep_mu_locks = 0;
    g_mock_dio_ret = 512;
    assert(test_call_direct_IO(1 /* WRITE */, iocb, &subpage_iov, 0LL, 1) == 512);
    assert(g_prep_mu_locks == 0 && g_mock_dio_seen_submit == NULL);
    assert(test_call_direct_IO(1 /* WRITE */, iocb, iovs, 512LL, 1) == 512);
    assert(g_prep_mu_locks == 0 && g_mock_dio_seen_submit == NULL);
    printf("[PASS 18] sub-page O_DIRECT WRITE bypasses prep gate cleanly\n");

    /* Setup fake task->mm and VMAs for r106 Direct Noncached Burst BIO tests */
    memset(g_mock_mm, 0, sizeof(g_mock_mm));
    memset(g_mock_vma_blk, 0, sizeof(g_mock_vma_blk));
    memset(g_mock_vma_ext, 0, sizeof(g_mock_vma_ext));
    memset(g_mock_vma_bad, 0, sizeof(g_mock_vma_bad));
    wrptr(g_fake_task, 0xc8, g_mock_mm);

    wr32(g_mock_vma_blk, 0x04, (u32)MOCK_VA_BLK_BASE);
    wr32(g_mock_vma_blk, 0x08, (u32)(MOCK_VA_BLK_BASE + MOCK_BLK_BURST_SZ));
    wr32(g_mock_vma_blk, 0x18, 0x09U); /* VM_READ | VM_SHARED */
    wrptr(g_mock_vma_blk, 0x44, &g_mock_blk_vm_ops_tag);
    wr32(g_mock_vma_blk, 0x48, 0U);
    /* Runtime blk_burst_mmap (0xc01af3a8 patched by __fixup_pv_table) stores phys_to_virt(pa) */
    wr32(g_mock_vma_blk, 0x50, (u32)(MOCK_BLK_BURST_PA - (u32)MOCK_PHYS_BASE + 0xc0000000U));

    wr32(g_mock_vma_ext, 0x04, (u32)MOCK_VA_EXT_BASE);
    wr32(g_mock_vma_ext, 0x08, (u32)(MOCK_VA_EXT_BASE + 24UL * 1024UL * 1024UL));
    wr32(g_mock_vma_ext, 0x18, 0x09U); /* VM_READ | VM_SHARED */
    wrptr(g_mock_vma_ext, 0x44, &g_mock_ext_vm_ops_tag);

    wr32(g_mock_vma_bad, 0x04, (u32)MOCK_VA_BAD_BASE);
    wr32(g_mock_vma_bad, 0x08, (u32)(MOCK_VA_BAD_BASE + 16UL * 1024UL * 1024UL));
    wr32(g_mock_vma_bad, 0x18, 0x09U);
    wrptr(g_mock_vma_bad, 0x44, &g_mock_bad_vm_ops_tag);

    struct k_iovec iovs_mix[8];
    for (int k = 0; k < 4; k++) {
        iovs_mix[k].iov_base = (void *)(MOCK_VA_EXT_BASE + (ulong)k * (4UL << 20));
        iovs_mix[k].iov_len  = 4U << 20;
    }
    for (int k = 0; k < 4; k++) {
        iovs_mix[4 + k].iov_base = (void *)(MOCK_VA_BLK_BASE + (ulong)k * (4UL << 20));
        iovs_mix[4 + k].iov_len  = 4U << 20;
    }

    /* 19 (r106). Mixed 32 MiB SRW (4 ext + 4 blk) -> Direct Burst BIO fast path!
     *  - ZERO __blockdev_direct_IO calls, 1 mmap_sem lock on empty plug!
     *  - 32 x 1 MiB BIOs with exact monotonic LBA, 16M early flush while mutex held,
     *    mutex unlocked BEFORE wait_for_completion, all 8192 pages pinned during DMA
     *    and cleanly unpinned afterward, i_dio_count == 0! */
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_plug_finish_calls = 0;
    g_plug_start_calls  = 0;
    g_submit_bio_calls  = 0;
    g_mock_expected_sec = 4096ULL + ((100ULL - 2ULL) << 8);
    g_mock_check_lba    = 1;
    /* Also set PG_tail on 1 page to exercise __get_page_tail path! */
    u32 tail_pfn = ((MOCK_BLK_BURST_PA - (u32)MOCK_PHYS_BASE) >> 12) + 7U;
    *(u32 *)(g_mock_mem_map + (tail_pfn << 5) + 0x00U) = 0x8000U;
    assert(test_call_direct_IO(1, iocb, iovs_mix, 0LL, 8) == 32L * 1024L * 1024L);
    assert(g_mock_dio_fallback_calls == 0);
    assert(test_get_direct_bio_hits() == 1U);
    assert(g_submit_bio_calls == 32 && g_mock_total_bio_bytes == 32ULL * 1024ULL * 1024ULL);
    assert(g_mock_mmap_sem_locks == 1 && g_mock_mmap_sem_depth == 0);
    assert(g_mock_flushes_at_16m_direct == 1 && g_mock_mu_at_16m_direct == 1);
    assert(g_mock_mu_at_wait == 0 && g_mock_pins_at_wait == 8192);
    assert(g_mock_wait_calls == 1 && g_mock_complete_calls == 1 && g_mock_dio_done_calls == 1);
    assert(g_mock_tail_pins == 1 && g_mock_bio_live == 0 && g_prep_mu_depth == 0);
    assert(rd32(inode_ptr(), 0xb4) == 0U && rd64(g_ei_and_inode, 0x250) == 32ULL * 1024ULL * 1024ULL);
    assert(g_alloc_calls == 1 && g_last_alloc_req == 256 && g_dir_cksum_calls == 1);
    for (u32 i = 0; i < MOCK_MAP_PAGES; i++) assert(*(int *)(g_mock_mem_map + (i << 5) + 0x10U) == 1);
    printf("[PASS 19] r106 direct BIO 32M mixed SRW: 32x1M BIOs, 16M flush, 1 mmap_sem, 0 leaked pins\n");

    /* 20 (r106). Non-cluster-multiple JPG (6,952 KiB = 4096K + 2856K across 2 blk slots) */
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, NULL); /* test local_plug activation when tsk->plug == NULL! */
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_submit_bio_calls  = 0;
    g_mock_expected_sec = 4096ULL + ((100ULL - 2ULL) << 8);
    g_mock_check_lba    = 1;
    struct k_iovec iovs_jpg[2] = {
        { (void *)MOCK_VA_BLK_BASE, 4U << 20 },
        { (void *)(MOCK_VA_BLK_BASE + (4UL << 20)), 2856U * 1024U },
    };
    assert(test_call_direct_IO(1, iocb, iovs_jpg, 0LL, 2) == 6952L * 1024L);
    assert(g_mock_dio_fallback_calls == 0 && g_submit_bio_calls == 7);
    assert(g_mock_total_bio_bytes == 6952ULL * 1024ULL);
    assert(rdptr(g_fake_task, 0x26c) == NULL); /* local_plug cleanly detached! */
    assert(g_alloc_calls == 1 && g_last_alloc_req == 55 && g_dir_cksum_calls == 1);
    assert(rd64(g_ei_and_inode, 0x250) == 6952ULL * 1024ULL && g_mock_bio_live == 0);
    for (u32 i = 0; i < MOCK_MAP_PAGES; i++) assert(*(int *)(g_mock_mem_map + (i << 5) + 0x10U) == 1);
    printf("[PASS 20] r106 direct BIO 6952K JPG + local_plug cleanup + exact 55 clusters\n");

    /* 21 (r106). Contiguous 2-part append (16M + 15,544K): 0 extra dir_checksum, sequential LBA */
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_mock_expected_sec = 4096ULL + ((100ULL - 2ULL) << 8);
    g_mock_check_lba    = 1;
    assert(test_call_direct_IO(1, iocb, iovs_mix, 0LL, 4) == 16L * 1024L * 1024L);
    wr64(inode_ptr(), 0x38, 16ULL * 1024ULL * 1024ULL); /* generic_file_direct_write updated i_size */
    struct k_iovec iovs_p2[4] = {
        { (void *)(MOCK_VA_BLK_BASE + (0UL << 20)), 4U << 20 },
        { (void *)(MOCK_VA_BLK_BASE + (4UL << 20)), 4U << 20 },
        { (void *)(MOCK_VA_BLK_BASE + (8UL << 20)), 4U << 20 },
        { (void *)(MOCK_VA_BLK_BASE + (12UL << 20)), 3256U * 1024U },
    };
    g_mock_bio_alloc_idx = 0;
    assert(test_call_direct_IO(1, iocb, iovs_p2, 16LL * 1024LL * 1024LL, 4) == 15544L * 1024L);
    assert(g_mock_dio_fallback_calls == 0 && g_dir_cksum_calls == 1);
    assert(rd64(g_ei_and_inode, 0x250) == (16384ULL + 15544ULL) * 1024ULL);
    for (u32 i = 0; i < MOCK_MAP_PAGES; i++) assert(*(int *)(g_mock_mem_map + (i << 5) + 0x10U) == 1);
    printf("[PASS 21] r106 direct BIO 2-part contiguous append: 0 extra cksum, exact LBA\n");

    /* 22 (r106). bdev alias in range -> ZERO allocation side effects, clean fallback to __blockdev_direct_IO */
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_mock_bdev_has_page = 1;
    g_mock_bdev_page_idx = (ulong)((4096ULL + ((100ULL - 2ULL) << 8) + 64ULL) >> 3);
    g_mock_sim_bios      = 0;
    g_mock_dio_ret       = 16L * 1024L * 1024L;
    assert(test_call_direct_IO(1, iocb, iovs_mix, 0LL, 4) == 16L * 1024L * 1024L);
    assert(g_mock_dio_fallback_calls == 1 && g_alloc_calls == 0 && rd64(g_ei_and_inode, 0x250) == 0ULL);
    assert(rd32(inode_ptr(), 0xb4) == 0U && g_prep_mu_depth == 0);
    for (u32 i = 0; i < MOCK_MAP_PAGES; i++) assert(*(int *)(g_mock_mem_map + (i << 5) + 0x10U) == 1);
    printf("[PASS 22] r106 bdev alias -> zero side-effect fallback + 0 leaked pins\n");

    /* 23 (r106). Fragmented disk (cluster 110 used) -> ZERO allocation side effects, clean fallback */
    reset_fs_and_inode();
    reset_mock_direct_bio();
    bitmap_set_clu(110);
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_mock_sim_bios = 0;
    g_mock_dio_ret  = 16L * 1024L * 1024L;
    assert(test_call_direct_IO(1, iocb, iovs_mix, 0LL, 4) == 16L * 1024L * 1024L);
    assert(g_mock_dio_fallback_calls == 1 && g_alloc_calls == 0 && rd64(g_ei_and_inode, 0x250) == 0ULL);
    for (u32 i = 0; i < MOCK_MAP_PAGES; i++) assert(*(int *)(g_mock_mem_map + (i << 5) + 0x10U) == 1);
    printf("[PASS 23] r106 fragmented disk -> zero side-effect fallback + 0 leaked pins\n");

    /* 24 (r106). Wrong vm_ops, chunk-straddling ext, nrpages!=0 -> clean fallback, 0 leaked pins */
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_mock_sim_bios = 0;
    g_mock_dio_ret  = 8L * 1024L * 1024L;
    struct k_iovec iovs_bad[2] = {
        { (void *)MOCK_VA_BLK_BASE, 4U << 20 }, /* seg 0 pins 1024 pages, seg 1 fails -> MUST unpin seg 0! */
        { (void *)MOCK_VA_BAD_BASE, 4U << 20 },
    };
    assert(test_call_direct_IO(1, iocb, iovs_bad, 0LL, 2) == 8L * 1024L * 1024L);
    assert(g_mock_dio_fallback_calls == 1);
    for (u32 i = 0; i < MOCK_MAP_PAGES; i++) assert(*(int *)(g_mock_mem_map + (i << 5) + 0x10U) == 1);
    /* mapping->nrpages != 0 MUST fall back so page-cache invalidation runs! */
    wr32(mapping, 0x30, 1U);
    assert(test_call_direct_IO(1, iocb, iovs_mix, 0LL, 4) == 8L * 1024L * 1024L);
    assert(g_mock_dio_fallback_calls == 2);
    wr32(mapping, 0x30, 0U);
    /* Wrong vm_private_data (e.g. unpatched 0x81000000 bias) MUST fail closed! */
    u32 saved_vpriv = rd32(g_mock_vma_blk, 0x50);
    wr32(g_mock_vma_blk, 0x50, (u32)(MOCK_BLK_BURST_PA - 0x81000000U));
    assert(test_call_direct_IO(1, iocb, &iovs_bad[0], 0LL, 1) == 8L * 1024L * 1024L);
    assert(g_mock_dio_fallback_calls == 3);
    wr32(g_mock_vma_blk, 0x50, saved_vpriv);
    printf("[PASS 24] r107 partial-pin + nrpages!=0 + wrong-vpriv reject -> clean fallback, 0 leaked pins\n");

    /* 25 (r106). BIO error (-EIO) & cleared BIO_UPTODATE -> waits, unpins all, write_failed! */
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_mock_bio_inject_err = -5;
    assert(test_call_direct_IO(1, iocb, iovs_mix, 0LL, 4) == -5);
    assert(g_mock_dio_fallback_calls == 0 && g_write_failed_calls == 1);
    assert(g_write_failed_to == 16LL * 1024LL * 1024LL);
    assert(g_mock_bio_live == 0 && rd32(inode_ptr(), 0xb4) == 0U && g_prep_mu_depth == 0);
    for (u32 i = 0; i < MOCK_MAP_PAGES; i++) assert(*(int *)(g_mock_mem_map + (i << 5) + 0x10U) == 1);

    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_mock_bio_clear_uptodate = 1; /* err==0 but BIO_UPTODATE cleared -> -EIO! */
    assert(test_call_direct_IO(1, iocb, iovs_mix, 0LL, 4) == -5);
    assert(g_write_failed_calls == 1 && g_mock_bio_live == 0 && rd32(inode_ptr(), 0xb4) == 0U);
    for (u32 i = 0; i < MOCK_MAP_PAGES; i++) assert(*(int *)(g_mock_mem_map + (i << 5) + 0x10U) == 1);
    printf("[PASS 25] r106 direct BIO -EIO & !BIO_UPTODATE -> waits, unpins, write_failed\n");

    /* 26 (r106). bio_alloc OOM on BIO #5 -> waits for BIOs #0..#4, unpins all, returns -ENOMEM */
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_mock_bio_fail_alloc_at = 5;
    g_submit_bio_calls       = 0;
    assert(test_call_direct_IO(1, iocb, iovs_mix, 0LL, 4) == -12);
    assert(g_submit_bio_calls == 5 && g_mock_wait_calls == 1 && g_mock_complete_calls == 1);
    assert(g_mock_bio_live == 0 && g_write_failed_calls == 1 && rd32(inode_ptr(), 0xb4) == 0U);
    assert(g_prep_mu_depth == 0);
    for (u32 i = 0; i < MOCK_MAP_PAGES; i++) assert(*(int *)(g_mock_mem_map + (i << 5) + 0x10U) == 1);
    printf("[PASS 26] r106 mid-writev bio_alloc OOM -> drains 5 BIOs, 0 leaks, -ENOMEM\n");

    /* 27 (r106). bio_add_page early cap (64 pages = 256 KiB/BIO) -> splits 8M into 32 exact BIOs */
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_mock_bio_max_pages = 64;
    g_submit_bio_calls   = 0;
    g_mock_expected_sec  = 4096ULL + ((100ULL - 2ULL) << 8);
    g_mock_check_lba     = 1;
    assert(test_call_direct_IO(1, iocb, iovs_mix, 0LL, 2) == 8L * 1024L * 1024L);
    assert(g_submit_bio_calls == 32 && g_mock_total_bio_bytes == 8ULL * 1024ULL * 1024ULL);
    assert(g_mock_bio_live == 0 && rd32(inode_ptr(), 0xb4) == 0U && g_prep_mu_depth == 0);
    for (u32 i = 0; i < MOCK_MAP_PAGES; i++) assert(*(int *)(g_mock_mem_map + (i << 5) + 0x10U) == 1);
    printf("[PASS 27] r106 bio_add_page early cap (64p) -> 32x256K exact monotonic BIOs\n");

    /* 28 (r111). Balanced multi-way plug flushes for daytime 9-chunk (36 MiB),
     *    10-chunk (40 MiB), 11-chunk (44 MiB), and 5-chunk (20 MiB) SRWs! */
    struct k_iovec iovs11[11];
    for (int k = 0; k < 6; k++) {
        iovs11[k].iov_base = (void *)(MOCK_VA_EXT_BASE + (ulong)k * (4UL << 20));
        iovs11[k].iov_len  = 4U << 20;
    }
    for (int k = 0; k < 5; k++) {
        iovs11[6 + k].iov_base = (void *)(MOCK_VA_BLK_BASE + (ulong)k * (4UL << 20));
        iovs11[6 + k].iov_len  = 4U << 20;
    }
    /* 36 MiB (9-chunk daytime SRW): exact 12 MiB + 12 MiB + 12 MiB */
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_mock_expected_sec = 4096ULL + ((100ULL - 2ULL) << 8);
    g_mock_check_lba    = 1;
    assert(test_call_direct_IO(1, iocb, iovs11, 0LL, 9) == 36L * 1024L * 1024L);
    assert(g_mock_flush_pt_cnt == 3);
    assert(g_mock_flush_pts[0] == 12ULL << 20);
    assert(g_mock_flush_pts[1] == 24ULL << 20);
    assert(g_mock_flush_pts[2] == 36ULL << 20);
    assert(g_mock_bio_live == 0 && rd32(inode_ptr(), 0xb4) == 0U && g_prep_mu_depth == 0);

    /* 40 MiB (10-chunk heavy SRW): exact 13 MiB + 13 MiB + 14 MiB */
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_mock_expected_sec = 4096ULL + ((100ULL - 2ULL) << 8);
    g_mock_check_lba    = 1;
    assert(test_call_direct_IO(1, iocb, iovs11, 0LL, 10) == 40L * 1024L * 1024L);
    assert(g_mock_flush_pt_cnt == 3);
    assert(g_mock_flush_pts[0] == 13ULL << 20);
    assert(g_mock_flush_pts[1] == 26ULL << 20);
    assert(g_mock_flush_pts[2] == 40ULL << 20);
    assert(g_mock_bio_live == 0 && rd32(inode_ptr(), 0xb4) == 0U && g_prep_mu_depth == 0);

    /* 44 MiB (11-chunk daytime heavy SRW): exact 16 MiB + 16 MiB + 12 MiB */
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_mock_expected_sec = 4096ULL + ((100ULL - 2ULL) << 8);
    g_mock_check_lba    = 1;
    assert(test_call_direct_IO(1, iocb, iovs11, 0LL, 11) == 44L * 1024L * 1024L);
    assert(g_mock_flush_pt_cnt == 3);
    assert(g_mock_flush_pts[0] == 16ULL << 20);
    assert(g_mock_flush_pts[1] == 32ULL << 20);
    assert(g_mock_flush_pts[2] == 44ULL << 20);
    assert(g_mock_bio_live == 0 && rd32(inode_ptr(), 0xb4) == 0U && g_prep_mu_depth == 0);

    /* 20 MiB (5-chunk small SRW): exact 10 MiB + 10 MiB */
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, g_fake_plug);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    g_mock_expected_sec = 4096ULL + ((100ULL - 2ULL) << 8);
    g_mock_check_lba    = 1;
    assert(test_call_direct_IO(1, iocb, iovs11, 0LL, 5) == 20L * 1024L * 1024L);
    assert(g_mock_flush_pt_cnt == 2);
    assert(g_mock_flush_pts[0] == 10ULL << 20);
    assert(g_mock_flush_pts[1] == 20ULL << 20);
    assert(g_mock_bio_live == 0 && rd32(inode_ptr(), 0xb4) == 0U && g_prep_mu_depth == 0);
    printf("[PASS 28] r111 balanced multi-flush: 36M(12+12+12), 40M(13+13+14), 44M(16+16+12), 20M(10+10)\n");

    /* 29 (r111). Parent directory cluster __breadahead pre-warming:
     *   a) First new file in cluster (dir_sec=4106, inside 4096..4351) warms +64 secs
     *      (4107..4170) OUTSIDE lock_super & v_sem, with 0 leaked bh refs.
     *   b) Second new file (dir_sec=4107, next sector 4108 already cached) does 0 readaheads!
     *   c) File near end of directory cluster (dir_sec=4346, 5 secs from 4351) clamps
     *      strictly to 5 secs (4347..4351) and NEVER reads past cluster boundary (4352)! */
    test_reset_stats();
    g_mock_warmed_cnt = 0;
    g_mock_dir_cache_hit = 0;
    g_mock_dir_sec = 4096U + 10U;
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, NULL);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    assert(test_call_direct_IO(1, iocb, iovs_jpg, 0LL, 2) == 6952L * 1024L);
    assert(test_get_dir_warm_runs() == 1U && g_mock_warmed_cnt == 64);
    assert(g_mock_warmed_secs[0] == 4107ULL && g_mock_warmed_secs[63] == 4170ULL);
    assert(g_mock_dir_bh_refs == 0 && rdptr(g_fake_task, 0x26c) == NULL);

    /* Next file at dir_sec=4107: sector 4108 is already in mock cache -> 0 new readaheads! */
    g_mock_dir_sec = 4096U + 11U;
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, NULL);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    assert(test_call_direct_IO(1, iocb, iovs_jpg, 0LL, 2) == 6952L * 1024L);
    assert(test_get_dir_warm_runs() == 0U && g_mock_warmed_cnt == 64 && g_mock_dir_bh_refs == 0);

    /* File 5 sectors before cluster boundary (4096 + 250 = 4346; cluster ends at 4351) */
    g_mock_warmed_cnt = 0;
    g_mock_dir_sec = 4096U + 250U;
    reset_fs_and_inode();
    reset_mock_direct_bio();
    wrptr(g_fake_task, 0x26c, NULL);
    wrptr(g_fake_task, 0xc8, g_mock_mm);
    assert(test_call_direct_IO(1, iocb, iovs_jpg, 0LL, 2) == 6952L * 1024L);
    assert(test_get_dir_warm_runs() == 1U && g_mock_warmed_cnt == 5);
    assert(g_mock_warmed_secs[0] == 4347ULL && g_mock_warmed_secs[4] == 4351ULL);
    assert(g_mock_dir_bh_refs == 0 && rdptr(g_fake_task, 0x26c) == NULL);
    g_mock_dir_sec = 999U;
    printf("[PASS 29] r111 dir-cluster __breadahead: +64 secs, cache-hit skip, strict cluster clamp\n");

    printf("ALL 29/29 EXFAT_FAST UNIT TESTS PASSED!\n");
    return 0;
}
