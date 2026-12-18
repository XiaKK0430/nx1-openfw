/*
 * nx1_exfat_fast.c - Multi-cluster O_DIRECT exFAT accelerator for Samsung NX1
 * Linux 3.5.0 ARMv7 (#1456 PREEMPT).
 *
 * Eliminates the 3 verified stock exfat_fs/exfat_core bottlenecks on O_DIRECT:
 *   1. Single-cluster (128 KiB) allocation loop in exfat_get_block + ffsMapCluster
 *      (128 lock_super + 128 sm_P + 128 alloc(1) per 16 MiB -> 1 batch alloc).
 *   2. 127/128 redundant update_dir_checksum() calls on contiguous cluster appends
 *      where neither start_clu nor flags in the directory entry changed.
 *   3. 32,768 per-sector __find_get_block_slow() radix-tree lookups per 16 MiB
 *      in clean_blockdev_aliases() when bdev page_tree has 0 metadata pages in
 *      the newly allocated cluster span (verified O(1) via find_get_pages).
 *
 * Safety & Correctness Invariants:
 *   - Hooks ONLY exfat_aops.direct_IO (+0x2c), verified against kallsyms
 *     exfat_direct_IO before patching. Permanent (.exit == NULL) to eliminate
 *     any unload/in-flight UAF.
 *   - Strict fast-path preconditions: vol_type == EXFAT (7), S_ISREG, non-root,
 *     512B blocksize, contiguous ALLOC_NO_FAT_CHAIN (flags==3), exact EOF
 *     cluster alignment (sec_offset == 0 && mmu_private == clu_offset << shift),
 *     pre-verified contiguous free bitmap run under lock_super + sm_P.
 *   - ANY fragmented, non-contiguous, sparse, sub-cluster, FAT12/16/32, or
 *     edge-case request falls back 100% untouched to stock exfat_get_block().
 *   - Zero dynamic allocation, zero VFP/NEON/HW-DIV, zero 64-bit division,
 *     zero printk on the hot path after 1-shot arm confirmation.
 */

typedef unsigned char      u8;
typedef unsigned short     u16;
typedef unsigned int       u32;
typedef int                s32;
typedef unsigned long      ulong;
typedef long               slong;
typedef unsigned long long u64;
typedef long long          s64;

#define MOD_NAME            "nx1_exfat_fast"
#define EXFAT_VOL_TYPE      7U
#define ALLOC_NO_FAT_CHAIN  3U
#define CLUSTER_INVALID     0xFFFFFFFFU
#define MAX_BATCH_CLUSTERS  512U   /* up to 64 MiB per get_block() on 128 KiB clusters */

/* Verified #1456 / exfat_fs.ko / exfat_core.ko struct offsets */
#define AOPS_DIRECT_IO_OFF  0x2cU  /* exfat_aops + 0x2c == exfat_direct_IO */

#define IOCB_FILP_OFF       0x14U  /* kiocb->ki_filp */
#define FILE_MAPPING_OFF    0x80U  /* file->f_mapping */
#define MAPPING_HOST_OFF    0x00U  /* mapping->host */
#define MAPPING_NRPAGES_OFF 0x30U  /* mapping->nrpages (u32, verified 0xc0080a64) */

#define INODE_MODE_OFF      0x00U  /* inode->i_mode (u16) */
#define INODE_SB_OFF        0x1cU  /* inode->i_sb */
#define INODE_MAPPING_OFF   0x20U  /* inode->i_mapping */
#define INODE_INO_OFF       0x28U  /* inode->i_ino */
#define INODE_SIZE_OFF      0x38U  /* inode->i_size (s64) */
#define INODE_BLKBITS_OFF   0x5cU  /* inode->i_blkbits (u32) */
#define INODE_DIO_CNT_OFF   0xb4U  /* inode->i_dio_count (atomic_t, verified 0xc00d3c14) */

#define SB_BLKBITS_OFF      0x0dU  /* sb->s_blocksize_bits (u8) */
#define SB_BLKSIZE_OFF      0x10U  /* sb->s_blocksize (u32) */
#define SB_BDEV_OFF         0x9cU  /* sb->s_bdev */
#define SB_FS_INFO_OFF      0x194U /* sb->s_fs_info (FS_INFO_T *) */

#define BDEV_INODE_OFF      0x08U  /* bdev->bd_inode */
#define PAGE_FLAGS_OFF      0x00U  /* page->flags (u32, PG_tail = 0x8000) */
#define PAGE_INDEX_OFF      0x08U  /* page->index (ulong) */
#define PAGE_COUNT_OFF      0x10U  /* page->_count (atomic_t) */
#define PG_TAIL_BIT         0x00008000U

#define BH_STATE_OFF        0x00U  /* bh->b_state (ulong) */
#define BH_BLOCKNR_OFF      0x10U  /* bh->b_blocknr (u64) */
#define BH_SIZE_OFF         0x18U  /* bh->b_size (u32) */
#define BH_DATA_OFF         0x1cU  /* bh->b_data */
#define BH_BDEV_OFF         0x20U  /* bh->b_bdev */
#define BH_UPTODATE_BIT     0x01UL /* bit 0 (verified in exfat_core buf_getblk 0xd2ac) */
#define BH_MAPPED_BIT       0x20UL /* bit 5 */
#define BH_NEW_BIT          0x40UL /* bit 6 */
#define DIR_WARM_MAX_SECS   64U    /* 32 KiB (170 RAW+JPG pairs) strictly inside dir cluster */

#define EI_DELTA_FROM_INODE 0x268U /* ei = (u8 *)inode - 0x268 */
#define EI_FID_DIR_OFF      0x00U  /* CHAIN_T fid.dir */
#define EI_FID_ENTRY_OFF    0x0cU  /* s32 fid.entry */
#define EI_FID_START_OFF    0x18U  /* u32 fid.start_clu */
#define EI_FID_SIZE_OFF     0x20U  /* u64 fid.size */
#define EI_FID_FLAGS_OFF    0x28U  /* u8  fid.flags */
#define EI_FID_RWOFF_OFF    0x30U  /* u64 fid.rwoffset */
#define EI_FID_HLOFF_OFF    0x38U  /* s32 fid.hint_last_off */
#define EI_FID_HLCLU_OFF    0x3cU  /* u32 fid.hint_last_clu */
#define EI_FID_HBCNT_OFF    0x40U  /* s32 fid.hint_bmap count */
#define EI_FID_HBMAP_OFF    0x44U  /* u32 fid.hint_bmap[128] */
#define EI_MMU_PRIV_OFF     0x250U /* s64 mmu_private */

#define FS_DRV_OFF          0x00U  /* u32 drv */
#define FS_VOL_TYPE_OFF     0x04U  /* u32 vol_type (7 = EXFAT) */
#define FS_NUM_CLU_OFF      0x10U  /* u32 num_clusters */
#define FS_CLU_BITS_OFF     0x18U  /* u32 cluster_size_bits */
#define FS_SPC_OFF          0x1cU  /* u32 sectors_per_clu */
#define FS_SPC_BITS_OFF     0x20U  /* u32 sectors_per_clu_bits */
#define FS_DATA_START_OFF   0x34U  /* u32 data_start_sector */
#define FS_MAP_SECS_OFF     0x54U  /* u32 map_sectors */
#define FS_VOL_AMAP_OFF     0x58U  /* struct { u8 dirty; u8 pad[3]; void *bh; } * */
#define FS_CLU_SRCH_OFF     0x60U  /* u32 clu_srch_ptr */
#define FS_DEV_EJECT_OFF    0x7cU  /* u32 dev_ejected */
#define FS_FN_ALLOC_OFF     0x80U  /* s32 (*alloc_cluster)(sb, s32, CHAIN_T *) */
#define FS_FN_GET_FLAG_OFF  0xb8U  /* u8  (*get_entry_flag)(void *ep) */
#define FS_FN_SET_FLAG_OFF  0xbcU  /* void (*set_entry_flag)(void *ep, u8 flag) */
#define FS_FN_GET_CLU0_OFF  0xc0U  /* u32 (*get_entry_clu0)(void *ep) */
#define FS_FN_SET_CLU0_OFF  0xc4U  /* void (*set_entry_clu0)(void *ep, u32 clu) */
#define FS_SEC_SIZE_OFF     0xd8U  /* u32 bd.sector_size */
#define FS_SEC_BITS_OFF     0xdcU  /* u32 bd.sector_size_bits */

#define FS_STRUCT_STRIDE    20U    /* sizeof(FS_STRUCT_T) */
#define FS_STRUCT_SEM_OFF   8U     /* offsetof(FS_STRUCT_T, v_sem) */

#define DIO_LOCKING_SKIP    3      /* DIO_LOCKING | DIO_SKIP_HOLES */
#define BIO_SECTOR_OFF      0x00U  /* bio->bi_sector (u64, verified 0xc00efcb8) */
#define BIO_BDEV_OFF        0x0cU  /* bio->bi_bdev   (verified 0xc00efcac) */
#define BIO_FLAGS_OFF       0x10U  /* bio->bi_flags  (bit 0 = BIO_UPTODATE, 0xc00eb1f4) */
#define BIO_SIZE_OFF        0x20U  /* bio->bi_size   (u32, verified 0xc01a1cd8) */
#define BIO_ENDIO_OFF       0x38U  /* bio->bi_end_io (verified 0xc00efcdc) */
#define BIO_PRIVATE_OFF     0x3cU  /* bio->bi_private (verified 0xc00ef598) */
#define BIO_UPTODATE_BIT    0x01U
#define REQ_SYNC_BIT        0x10   /* WRITE_ODIRECT = WRITE | REQ_SYNC (0xc00f1a64) */
#define BIO_MAX_PAGES_1M    256U   /* 256 x 4 KiB = 1 MiB per BIO */
#define GFP_KERNEL_VAL      0xd0U  /* verified in do_direct_IO 0xc00efca4 */

#define TASK_MM_OFF         0xc8U  /* current->mm (verified in get_user_pages_fast 0xc00978c8) */
#define TASK_PLUG_OFF       0x26cU /* current->plug (verified in schedule/blk_start_plug) */
#define MM_MMAP_SEM_OFF     0x34U  /* mm->mmap_sem (verified in get_user_pages_fast 0xc00978cc) */
#define VMA_START_OFF       0x04U  /* vma->vm_start */
#define VMA_END_OFF         0x08U  /* vma->vm_end */
#define VMA_FLAGS_OFF       0x18U  /* vma->vm_flags */
#define VMA_OPS_OFF         0x44U  /* vma->vm_ops */
#define VMA_PGOFF_OFF       0x48U  /* vma->vm_pgoff */
#define VMA_PRIV_OFF        0x50U  /* vma->vm_private_data (blk_burst_mmap 0xc01af3ac) */
#define VM_READ_BIT         0x00000001U
#define VM_SHARED_BIT       0x00000008U
#define BLK_BURST_PA_OFF    0x04U  /* g_blk_burst->pa   (verified 0xc01af3a4) */
#define BLK_BURST_SZ_OFF    0x08U  /* g_blk_burst->size (verified 0xc01af4c4) */
#define PAGE_OFFSET_VAL     0xc0000000U /* ARM32 PAGE_OFFSET; blk_burst_mmap (0xc01af3a8 in __pv_table) stores phys_to_virt(pa) */

#define MAX_PREP_SEGS       16U    /* up to 64 MiB (16 x 4 MiB) per writev */
#define CHUNK_4M_BYTES      (4U * 1024U * 1024U)
#define MAX_FAST_TOTAL_64M  (64ULL * 1024ULL * 1024ULL)
#define FLUSH_16M_BYTES     (16ULL * 1024ULL * 1024ULL)
#define EIO_ERR             5
#define ENOMEM_ERR          12
#define ENOENT_ERR          2
#define EINVAL_ERR          22
#define EEXIST_ERR          17

struct nx1_mutex {
    u32 words[16]; /* 64 B aligned; #1456 struct mutex is 12 B */
} __attribute__((aligned(8)));

struct nx1_blk_plug {
    u32 words[16]; /* 64 B aligned; #1456 struct blk_plug is 24 B */
} __attribute__((aligned(8)));

/* Layout matches #1456 struct completion (UP): +0x00 done (u32), +0x04 wait_queue_head_t (8 B) */
struct nx1_burst_dio_ctx {
    u32          done_cnt;   /* +0x00 completion.done */
    void        *wq_next;    /* +0x04 completion.wait.task_list.next */
    void        *wq_prev;    /* +0x08 completion.wait.task_list.prev */
    u32          wq_pad[4];  /* +0x0c..+0x1b safety padding */
    volatile s32 pending;    /* atomic in-flight BIO count + 1 sentinel */
    volatile int err;        /* first non-zero BIO error */
} __attribute__((aligned(8)));

struct nx1_burst_seg {
    u8  *pg0;
    u32  npages;
};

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

typedef int   (*fn_get_block_t)(void *inode, u64 iblock, void *bh, int create);
typedef void  (*fn_submit_io_t)(int rw, void *bio, void *inode, s64 file_offset);
typedef slong (*fn_direct_io_t)(int rw, void *iocb, const struct k_iovec *iov,
                                s64 offset, ulong nr_segs);
typedef void  (*fn_write_failed_t)(void *mapping, s64 to);
typedef void  (*fn_sm_t)(void *sem);
typedef void  (*fn_set_vol_flags_t)(void *sb, u32 new_flag, int sync);
typedef u32   (*fn_test_bitmap_t)(void *sb, u32 clu_minus_2);
typedef s32   (*fn_alloc_clu_t)(void *sb, s32 num_alloc, struct exfat_chain *p_chain);
typedef void *(*fn_get_entry_t)(void *sb, void *dir_chain, s32 entry, u32 *sector);
typedef void  (*fn_buf_modify_t)(void *sb, u32 sector);
typedef void  (*fn_update_cksum_t)(void *sb, void *dir_chain, s32 entry);
typedef u8    (*fn_get_flag_t)(void *ep);
typedef void  (*fn_set_flag_t)(void *ep, u8 flag);
typedef u32   (*fn_get_clu0_t)(void *ep);
typedef void  (*fn_set_clu0_t)(void *ep, u32 clu);
typedef u32   (*fn_find_get_pages_t)(void *mapping, ulong start, u32 nr, void **pages);
typedef int   (*fn_ext_resolve_vma_t)(void *vma, ulong uaddr, ulong ulen, u32 *out_pa);

/* Exported #1456 __ksymtab kernel symbols (or unit-test mocks) */
extern ulong kallsyms_lookup_name(const char *name);
extern void  lock_super(void *sb);
extern void  unlock_super(void *sb);
extern void  __mutex_init(void *lock, const char *name, void *key);
extern void  mutex_lock(void *lock);
extern void  mutex_unlock(void *lock);
extern void *bio_alloc(u32 gfp_mask, int nr_iovecs);
extern int   bio_add_page(void *bio, void *page, u32 len, u32 offset);
extern void  bio_put(void *bio);
extern void  submit_bio(int rw, void *bio);
extern void  blk_start_plug(void *plug);
extern void  blk_finish_plug(void *plug);
extern void  __init_waitqueue_head(void *q, const char *name, void *key);
extern void  complete(void *comp);
extern void  wait_for_completion(void *comp);
extern void  inode_dio_done(void *inode);
extern slong __blockdev_direct_IO(int rw, void *iocb, void *inode, void *bdev,
                                  const struct k_iovec *iov, s64 offset,
                                  ulong nr_segs, fn_get_block_t get_block,
                                  void *end_io, void *submit_io, int flags);
extern void *find_vma(void *mm, ulong addr);
extern void  down_read(void *sem);
extern void  up_read(void *sem);
extern void *__find_get_block(void *bdev, u64 block, u32 size);
extern void  __breadahead(void *bdev, u64 block, u32 size);
extern void  __brelse(void *bh);
extern u8   *mem_map;
extern ulong __pv_phys_offset;
extern int   __get_page_tail(void *page);
extern void  put_page(void *page);
extern void  add_preempt_count(int val);
extern void  sub_preempt_count(int val);
extern void  preempt_schedule(void);
extern int   printk(const char *fmt, ...);

#ifdef NX1_EXFAT_TEST_HARNESS
extern int   test_valid_kptr(const void *p);
extern void *test_current_task(void);
#define VALID_KPTR(p)   test_valid_kptr((p))
#define CURRENT_TASK()  test_current_task()
static inline void flush_task_plug(void *tsk) {
    if (!tsk) return;
    void *plug = *(void *volatile *)((u8 *)tsk + TASK_PLUG_OFF);
    if (plug) {
        blk_finish_plug(plug);
        blk_start_plug(plug);
    }
}
static inline u64 read_i_size_safe(const void *inode) {
    return *(const volatile u64 *)((const u8 *)inode + INODE_SIZE_OFF);
}
static inline void bh_or_state(void *bh, ulong bits) {
    *(volatile ulong *)((u8 *)bh + BH_STATE_OFF) |= bits;
}
#else
static int valid_kptr_prod(const void *p) {
    ulong a = (ulong)p;
    return (a >= 0xbf000000UL && a < 0xf0000000UL && ((a & 3UL) == 0UL));
}
#define VALID_KPTR(p) valid_kptr_prod((p))

static inline void *current_task_prod(void) {
    ulong sp_val;
    __asm__ volatile ("mov %0, sp" : "=r"(sp_val));
    ulong ti = sp_val & ~0x1fffUL;
    return *(void *volatile *)(ti + 0x0cUL);
}
#define CURRENT_TASK() current_task_prod()

static inline void flush_task_plug(void *tsk) {
    if (!tsk) return;
    void *plug = *(void *volatile *)((u8 *)tsk + TASK_PLUG_OFF);
    if (plug) {
        blk_finish_plug(plug);
        blk_start_plug(plug);
    }
}

static inline u64 read_i_size_safe(const void *inode) {
    u64 sz;
    ulong sp_val;
    add_preempt_count(1);
    __asm__ volatile ("" ::: "memory");
    sz = *(const volatile u64 *)((const u8 *)inode + INODE_SIZE_OFF);
    __asm__ volatile ("" ::: "memory");
    sub_preempt_count(1);
    __asm__ volatile ("mov %0, sp" : "=r"(sp_val));
    if (*(volatile ulong *)(sp_val & ~0x1fffUL) & 2UL)
        preempt_schedule();
    return sz;
}

static inline void bh_or_state(void *bh, ulong bits) {
    ulong flags;
    __asm__ volatile (
        "mrs %0, cpsr\n\t"
        "cpsid i"
        : "=r"(flags) :: "memory"
    );
    *(volatile ulong *)((u8 *)bh + BH_STATE_OFF) |= bits;
    __asm__ volatile (
        "msr cpsr_c, %0"
        :: "r"(flags) : "memory"
    );
}
#endif

int init_module(void);

#ifndef NX1_EXFAT_TEST_HARNESS
struct nx1_module_stub {
    u8   pad0[0x0c];
    char name[60];
    u8   pad1[0xbc - 0x0c - 60];
    int  (*init)(void);
    u8   pad2[0x138 - 0xbc - 4];
    void (*exit)(void);
    u8   pad3[0x140 - 0x138 - 4];
};

__attribute__((section(".gnu.linkonce.this_module"), used, aligned(4)))
struct nx1_module_stub __this_module = {
    .name = MOD_NAME,
    .init = init_module,
    .exit = (void (*)(void))0,
};

__attribute__((section(".modinfo"), used, aligned(1)))
static const char modinfo_license[]  = "license=GPL";
__attribute__((section(".modinfo"), used, aligned(1)))
static const char modinfo_depends[]  = "depends=";
__attribute__((section(".modinfo"), used, aligned(1)))
static const char modinfo_vermagic[] = "vermagic=3.5.0 preempt mod_unload ARMv7 p2v8 ";
#endif

static inline u8 rd8(const void *base, u32 off) {
    return *(const volatile u8 *)((const u8 *)base + off);
}
static inline void wr8(void *base, u32 off, u8 v) {
    *(volatile u8 *)((u8 *)base + off) = v;
}
static inline u16 rd16(const void *base, u32 off) {
    return *(const volatile u16 *)((const u8 *)base + off);
}
static inline u32 rd32(const void *base, u32 off) {
    return *(const volatile u32 *)((const u8 *)base + off);
}
static inline void wr32(void *base, u32 off, u32 v) {
    *(volatile u32 *)((u8 *)base + off) = v;
}
static inline u64 rd64(const void *base, u32 off) {
    return *(const volatile u64 *)((const u8 *)base + off);
}
static inline void wr64(void *base, u32 off, u64 v) {
    *(volatile u64 *)((u8 *)base + off) = v;
}
static inline void *rdptr(const void *base, u32 off) {
    return *(void *volatile *)((const u8 *)base + off);
}
static inline void wrptr(void *base, u32 off, void *v) {
    *(void *volatile *)((u8 *)base + off) = v;
}

/* Resolved runtime pointers */
static void                *g_exfat_aops       = (void *)0;
static fn_direct_io_t       g_orig_direct_IO   = (fn_direct_io_t)0;
static fn_get_block_t       g_orig_get_block   = (fn_get_block_t)0;
static fn_write_failed_t    g_write_failed     = (fn_write_failed_t)0;
static void                *g_fs_struct        = (void *)0;
static fn_sm_t              g_sm_P             = (fn_sm_t)0;
static fn_sm_t              g_sm_V             = (fn_sm_t)0;
static fn_set_vol_flags_t   g_fs_set_vol_flags = (fn_set_vol_flags_t)0;
static fn_test_bitmap_t     g_test_bitmap      = (fn_test_bitmap_t)0;
static fn_get_entry_t       g_get_entry_in_dir = (fn_get_entry_t)0;
static fn_buf_modify_t      g_buf_modify       = (fn_buf_modify_t)0;
static fn_update_cksum_t    g_update_cksum     = (fn_update_cksum_t)0;
static fn_find_get_pages_t  g_find_get_pages   = (fn_find_get_pages_t)0;

/* Diagnostic counters (zero printk after first hit) */
static u32 g_stat_fast_alloc_calls = 0;
static u32 g_stat_fast_alloc_clus  = 0;
static u32 g_stat_fast_read_calls  = 0;
static u32 g_stat_fallback_calls   = 0;
static u32 g_stat_alias_hits       = 0;
static u32 g_stat_alias_skips      = 0;
static u32 g_stat_direct_bio_hits  = 0;
static u32 g_stat_direct_bio_srw   = 0;
static u32 g_stat_direct_bio_bios  = 0;
static u32 g_stat_blk_vma_rejects  = 0;
static u32 g_stat_dir_warm_runs    = 0;

/* Directory cluster readahead state (guarded by g_dio_prep_mu) */
static void *g_dir_warm_bdev       = (void *)0;
static u32   g_dir_warm_lo         = 0U;
static u32   g_dir_warm_hi         = 0U;

/* Serialized DIO BIO-prep state (g_dio_prep_mu) */
static struct nx1_mutex     g_dio_prep_mu;
static void *volatile       g_prep_owner           = (void *)0;
static void *volatile       g_prep_inode           = (void *)0;
static u64                  g_prep_total_bytes     = 0ULL;
static u64                  g_prep_submitted_bytes = 0ULL;
static int                  g_prep_flushed16m      = 0;

/* Read-only burst VMA resolver state (ZERO kernel global mutation!) */
static void                *g_blk_burst_vm_ops     = (void *)0;
static void *volatile      *g_blk_burst_ptr        = (void *volatile *)0;
static fn_ext_resolve_vma_t g_ext_resolve_vma      = (fn_ext_resolve_vma_t)0;
static u32                  g_ext_lookup_tries     = 0U;

static void *lookup_sym2(const char *scoped, const char *plain) {
    char tmp[96];
    const char *q = scoped;
    if (scoped) {
        u32 i = 0U;
        while (i + 1U < sizeof(tmp) && scoped[i] != '\0') {
            tmp[i] = scoped[i];
            i++;
        }
        if (scoped[i] == '\0') {
            tmp[i] = '\0';
            q = tmp; /* writable stack buffer: module_kallsyms_lookup_name mutates ':' */
        }
    }
    ulong a = kallsyms_lookup_name(q);
    if (!a && plain)
        a = kallsyms_lookup_name(plain);
    return (void *)a;
}

static inline u8 *phys_to_page_ptr(u32 phys) {
    ulong pfn_off = ((ulong)phys - __pv_phys_offset) >> 12;
    return mem_map + (pfn_off << 5);
}

static inline void atomic_inc_u32(volatile u32 *addr) {
    u32 val, tmp;
    __asm__ volatile (
        "1: ldrex %0, [%2]\n"
        "   add   %0, %0, #1\n"
        "   strex %1, %0, [%2]\n"
        "   teq   %1, #0\n"
        "   bne   1b\n"
        : "=&r"(val), "=&r"(tmp)
        : "r"(addr)
        : "cc", "memory"
    );
}

static inline void atomic_inc_i32(volatile s32 *addr) {
    s32 val;
    u32 tmp;
    __asm__ volatile (
        "1: ldrex %0, [%2]\n"
        "   add   %0, %0, #1\n"
        "   strex %1, %0, [%2]\n"
        "   teq   %1, #0\n"
        "   bne   1b\n"
        : "=&r"(val), "=&r"(tmp)
        : "r"(addr)
        : "cc", "memory"
    );
}

static inline int atomic_dec_and_test_i32(volatile s32 *addr) {
    s32 val;
    u32 tmp;
    __asm__ volatile ("dmb" ::: "memory");
    __asm__ volatile (
        "1: ldrex %0, [%2]\n"
        "   sub   %0, %0, #1\n"
        "   strex %1, %0, [%2]\n"
        "   teq   %1, #0\n"
        "   bne   1b\n"
        : "=&r"(val), "=&r"(tmp)
        : "r"(addr)
        : "cc", "memory"
    );
    __asm__ volatile ("dmb" ::: "memory");
    return (val == 0);
}

static inline void get_page_atomic(u8 *page) {
    u32 flags = *(volatile u32 *)(page + PAGE_FLAGS_OFF);
    if (flags & PG_TAIL_BIT) {
        if (__get_page_tail(page))
            return;
    }
    atomic_inc_u32((volatile u32 *)(page + PAGE_COUNT_OFF));
}

static void unpin_burst_segs(const struct nx1_burst_seg *segs, u32 nsegs) {
    for (u32 k = 0; k < nsegs; k++) {
        u8 *pg = segs[k].pg0;
        u32 np = segs[k].npages;
        for (u32 p = 0; p < np; p++) {
            put_page(pg + (p << 5));
        }
    }
}

static void prep_release_locked(void *me) {
    flush_task_plug(me);
    g_prep_owner = (void *)0;
    g_prep_inode = (void *)0;
    __asm__ volatile ("dmb" ::: "memory");
    mutex_unlock(&g_dio_prep_mu);
}

/*
 * Count consecutive free (bit==0) clusters in p_fs->vol_amap starting at
 * cluster `start_clu`, bounded by `want_clu` and `total_clusters`.
 * Must be called with lock_super(sb) and sm_P(&fs_struct[drv].v_sem) held.
 */
static u32 count_contig_free_clusters(const void *p_fs, u32 start_clu, u32 want_clu) {
    u32 total_clu = rd32(p_fs, FS_NUM_CLU_OFF);
    u32 map_secs  = rd32(p_fs, FS_MAP_SECS_OFF);
    u32 sec_sz    = rd32(p_fs, FS_SEC_SIZE_OFF);
    u32 sec_bits  = rd32(p_fs, FS_SEC_BITS_OFF);
    const u8 *vol_amap = (const u8 *)rdptr(p_fs, FS_VOL_AMAP_OFF);

    if (!vol_amap || start_clu < 2U || start_clu >= total_clu ||
        sec_sz == 0U || (sec_sz & (sec_sz - 1U)) != 0U || sec_bits > 16U)
        return 0U;

    u32 bit_shift = sec_bits + 3U;
    u32 bit_mask  = (sec_sz << 3) - 1U;
    u32 avail_end = total_clu - start_clu;
    if (want_clu > avail_end)
        want_clu = avail_end;

    u32 count = 0U;
    while (count < want_clu) {
        u32 b_idx   = (start_clu + count) - 2U;
        u32 map_idx = b_idx >> bit_shift;
        if (map_idx >= map_secs)
            break;
        const void *bh = rdptr(vol_amap, (map_idx << 3) | 4U);
        if (!bh)
            break;
        const u8 *bdata = (const u8 *)rdptr(bh, BH_DATA_OFF);
        if (!bdata)
            break;
        u32 bit_off = b_idx & bit_mask;
        u8  byte_v  = bdata[bit_off >> 3];
        if ((byte_v >> (bit_off & 7U)) & 1U)
            break;
        count++;
    }
    return count;
}

/*
 * Check in O(1) via find_get_pages() whether bdev->bd_inode->i_mapping holds
 * ANY page overlapping [phys_sec, phys_sec + mapped - 1].
 * Returns 1 if any page exists in range (or on any uncertain boundary),
 * meaning caller MUST set BH_New so clean_blockdev_aliases() runs.
 * Returns 0 ONLY when provably zero bdev pages overlap the span.
 */
static int bdev_has_pages_in_range(void *bdev, u64 phys_sec, u32 mapped) {
    if (!bdev || mapped == 0U || !g_find_get_pages)
        return 1;
    void *bd_inode = rdptr(bdev, BDEV_INODE_OFF);
    if (!bd_inode)
        return 1;
    u32 bd_blkbits = rd32(bd_inode, INODE_BLKBITS_OFF);
    if (bd_blkbits > 12U)
        return 1;
    void *bd_mapping = rdptr(bd_inode, INODE_MAPPING_OFF);
    if (!bd_mapping)
        return 1;

    u32 shift = 12U - bd_blkbits;
    u64 first64 = phys_sec >> shift;
    u64 last64  = (phys_sec + (u64)(mapped - 1U)) >> shift;
    if (last64 > 0xFFFFFFFFULL || last64 < first64)
        return 1;

    void *pg = (void *)0;
    u32 n = g_find_get_pages(bd_mapping, (ulong)first64, 1U, &pg);
    if (n == 0U || !pg)
        return 0;

    ulong pg_idx = *(volatile ulong *)((const u8 *)pg + PAGE_INDEX_OFF);
    put_page(pg);
    return (pg_idx <= (ulong)last64) ? 1 : 0;
}

static int nx1_exfat_get_block_multi(void *inode, u64 iblock,
                                     void *bh_result, int create) {
    void *sb = rdptr(inode, INODE_SB_OFF);
    if (!sb)
        goto fallback_unlocked;
    void *p_fs = rdptr(sb, SB_FS_INFO_OFF);
    if (!p_fs)
        goto fallback_unlocked;

    /* Strict fast-path gate: regular EXFAT file, 512B blocksize, non-root */
    if (rd32(p_fs, FS_VOL_TYPE_OFF) != EXFAT_VOL_TYPE)
        goto fallback_unlocked;
    if ((rd16(inode, INODE_MODE_OFF) & 0xf000U) != 0x8000U)
        goto fallback_unlocked;
    if (rd32(inode, INODE_INO_OFF) == 1U)
        goto fallback_unlocked;
    if (iblock > 0x7FFFFFFFULL)
        goto fallback_unlocked;

    u32 blkbits    = rd32(inode, INODE_BLKBITS_OFF);
    u32 sb_blkbits = (u32)rd8(sb, SB_BLKBITS_OFF);
    u32 sb_blksize = rd32(sb, SB_BLKSIZE_OFF);
    if (blkbits != 9U || sb_blkbits != 9U || sb_blksize != 512U)
        goto fallback_unlocked;

    u32 max_blocks = rd32(bh_result, BH_SIZE_OFF) >> 9;
    if (max_blocks <= 1U)
        goto fallback_unlocked;

    lock_super(sb);

    u32 sec_per_clu  = rd32(p_fs, FS_SPC_OFF);
    u32 spc_bits     = rd32(p_fs, FS_SPC_BITS_OFF);
    u32 clu_bits     = rd32(p_fs, FS_CLU_BITS_OFF);
    u32 data_start   = rd32(p_fs, FS_DATA_START_OFF);
    u32 total_clu    = rd32(p_fs, FS_NUM_CLU_OFF);

    if (rd32(p_fs, FS_DEV_EJECT_OFF) != 0U ||
        sec_per_clu == 0U || (sec_per_clu & (sec_per_clu - 1U)) != 0U ||
        spc_bits > 20U || clu_bits != (spc_bits + 9U) || total_clu <= 2U) {
        unlock_super(sb);
        goto fallback_unlocked;
    }

    u64 i_size     = read_i_size_safe(inode);
    u64 last_block = (i_size + (u64)(sb_blksize - 1U)) >> sb_blkbits;

    if (iblock >= last_block && !create) {
        /* EOF read: leave bh_result unmapped, matching stock exfat_get_block */
        unlock_super(sb);
        return 0;
    }
    if (iblock < last_block) {
        create = 0;
    }

    u8  *ei          = (u8 *)inode - EI_DELTA_FROM_INODE;
    u64  mmu_priv    = rd64(ei, EI_MMU_PRIV_OFF);
    u32  num_clu     = (mmu_priv == 0ULL)
                       ? 0U
                       : (u32)(((mmu_priv - 1ULL) >> clu_bits) + 1ULL);
    u32  clu_offset  = (u32)(iblock >> spc_bits);
    u32  sec_offset  = (u32)(iblock & (u64)(sec_per_clu - 1U));
    u32  start_clu   = rd32(ei, EI_FID_START_OFF);
    u8   fid_flags   = rd8(ei, EI_FID_FLAGS_OFF);
    void *bdev       = rdptr(sb, SB_BDEV_OFF);

    /* === FAST PATH A: Contiguous already-allocated span (read / overwrite) === */
    if (!create) {
        if (fid_flags == ALLOC_NO_FAT_CHAIN &&
            start_clu >= 2U && start_clu < total_clu &&
            clu_offset < num_clu &&
            start_clu + num_clu <= total_clu) {
            u64 alloc_left = ((u64)(num_clu - clu_offset) << spc_bits) - (u64)sec_offset;
            u64 file_left  = last_block - iblock;
            u64 avail      = (alloc_left < file_left) ? alloc_left : file_left;
            u32 mapped     = ((u64)max_blocks < avail) ? max_blocks : (u32)avail;
            if (mapped >= 1U) {
                u32 phys_clu = start_clu + clu_offset;
                u64 phys_sec = (u64)data_start + ((u64)(phys_clu - 2U) << spc_bits) + (u64)sec_offset;
                u32 end_clu_off = clu_offset + ((sec_offset + mapped - 1U) >> spc_bits);

                wr64(ei, EI_FID_SIZE_OFF, i_size);
                wr64(ei, EI_FID_RWOFF_OFF, (u64)end_clu_off << clu_bits);
                wr32(ei, EI_FID_HLOFF_OFF, end_clu_off);
                wr32(ei, EI_FID_HLCLU_OFF, start_clu + end_clu_off);

                bh_or_state(bh_result, BH_MAPPED_BIT);
                wr64(bh_result, BH_BLOCKNR_OFF, phys_sec);
                wrptr(bh_result, BH_BDEV_OFF, bdev);
                wr32(bh_result, BH_SIZE_OFF, mapped << 9);

                g_stat_fast_read_calls++;
                if (g_stat_fast_read_calls == 1U)
                    printk("nx1_exfat_fast: first fast_read mapped=%u secs\n", mapped);

                unlock_super(sb);
                return 0;
            }
        }
        unlock_super(sb);
        goto fallback_unlocked;
    }

    /* === FAST PATH B: Contiguous multi-cluster append allocation === */
    u32 want_clu = (max_blocks + sec_per_clu - 1U) >> spc_bits;
    if (want_clu > MAX_BATCH_CLUSTERS)
        want_clu = MAX_BATCH_CLUSTERS;

    if (sec_offset != 0U || clu_offset != num_clu || want_clu < 2U ||
        mmu_priv != ((u64)clu_offset << clu_bits) ||
        fid_flags != ALLOC_NO_FAT_CHAIN) {
        unlock_super(sb);
        goto fallback_unlocked;
    }

    if (num_clu == 0U) {
        if (start_clu != CLUSTER_INVALID) {
            unlock_super(sb);
            goto fallback_unlocked;
        }
    } else {
        if (start_clu < 2U || start_clu + num_clu >= total_clu) {
            unlock_super(sb);
            goto fallback_unlocked;
        }
    }

    u32 drv = rd32(p_fs, FS_DRV_OFF);
    void *v_sem = (u8 *)g_fs_struct + drv * FS_STRUCT_STRIDE + FS_STRUCT_SEM_OFF;
    g_sm_P(v_sem);

    if (rd32(p_fs, FS_DEV_EJECT_OFF) != 0U) {
        g_sm_V(v_sem);
        unlock_super(sb);
        return -EIO_ERR;
    }

    u32 hint;
    if (num_clu == 0U) {
        u32 srch = rd32(p_fs, FS_CLU_SRCH_OFF);
        if (srch < 2U || srch >= total_clu)
            srch = 2U;
        hint = g_test_bitmap(sb, srch - 2U);
        if (hint == CLUSTER_INVALID || hint < 2U || hint >= total_clu) {
            g_sm_V(v_sem);
            unlock_super(sb);
            goto fallback_unlocked;
        }
    } else {
        hint = start_clu + num_clu;
    }

    u32 contig = count_contig_free_clusters(p_fs, hint, want_clu);
    if (contig < 2U) {
        g_sm_V(v_sem);
        unlock_super(sb);
        goto fallback_unlocked;
    }

    fn_alloc_clu_t alloc_fn = (fn_alloc_clu_t)rdptr(p_fs, FS_FN_ALLOC_OFF);
    if (!alloc_fn) {
        g_sm_V(v_sem);
        unlock_super(sb);
        goto fallback_unlocked;
    }

    /* Mark volume dirty once before bitmap mutation (matches ffsMapCluster) */
    if (num_clu == 0U) {
        u32 check_sec = 0;
        s32 entry = (s32)rd32(ei, EI_FID_ENTRY_OFF);
        if (!g_get_entry_in_dir(sb, ei + EI_FID_DIR_OFF, entry + 1, &check_sec) ||
            rd32(p_fs, FS_DEV_EJECT_OFF) != 0U) {
            g_sm_V(v_sem);
            unlock_super(sb);
            return -EIO_ERR;
        }
    }

    g_fs_set_vol_flags(sb, 2U, 0);

    struct exfat_chain new_clu;
    new_clu.dir   = hint;
    new_clu.size  = 0;
    new_clu.flags = ALLOC_NO_FAT_CHAIN;
    new_clu.pad[0] = new_clu.pad[1] = new_clu.pad[2] = 0;

    s32 got = alloc_fn(sb, (s32)contig, &new_clu);
    if (got <= 0) {
        g_sm_V(v_sem);
        unlock_super(sb);
        return -28; /* -ENOSPC */
    }
    if ((u32)got != contig || new_clu.dir != hint || new_clu.flags != ALLOC_NO_FAT_CHAIN) {
        printk("nx1_exfat_fast: unexpected alloc got=%d req=%u dir=%u hint=%u fl=%u\n",
               got, contig, new_clu.dir, hint, (u32)new_clu.flags);
        g_sm_V(v_sem);
        unlock_super(sb);
        return -EIO_ERR;
    }

    u32 alloc_n = (u32)got;

    if (num_clu == 0U) {
        /* First allocation of brand-new file: record start_clu & update stream dir entry ONCE */
        wr8(ei, EI_FID_FLAGS_OFF, new_clu.flags);
        wr32(ei, EI_FID_START_OFF, new_clu.dir);

        u32 dir_sec = 0;
        s32 fid_entry = (s32)rd32(ei, EI_FID_ENTRY_OFF);
        void *ep = g_get_entry_in_dir(sb, ei + EI_FID_DIR_OFF, fid_entry + 1, &dir_sec);
        if (!ep) {
            g_sm_V(v_sem);
            unlock_super(sb);
            return -EIO_ERR;
        }
        fn_get_flag_t gf = (fn_get_flag_t)rdptr(p_fs, FS_FN_GET_FLAG_OFF);
        fn_set_flag_t sf = (fn_set_flag_t)rdptr(p_fs, FS_FN_SET_FLAG_OFF);
        fn_get_clu0_t gc = (fn_get_clu0_t)rdptr(p_fs, FS_FN_GET_CLU0_OFF);
        fn_set_clu0_t sc = (fn_set_clu0_t)rdptr(p_fs, FS_FN_SET_CLU0_OFF);
        if (gf(ep) != new_clu.flags)
            sf(ep, new_clu.flags);
        if (gc(ep) != new_clu.dir)
            sc(ep, new_clu.dir);
        g_buf_modify(sb, dir_sec);
        g_update_cksum(sb, ei + EI_FID_DIR_OFF, fid_entry);
    }

    /* Keep fid metadata & hint_bmap bit-exact with stock ffsMapCluster */
    u32 f_start  = rd32(ei, EI_FID_START_OFF);
    u32 last_off = clu_offset + alloc_n - 1U;
    u32 last_phy = new_clu.dir + alloc_n - 1U;
    wr64(ei, EI_FID_SIZE_OFF, i_size);
    wr64(ei, EI_FID_RWOFF_OFF, (u64)last_off << clu_bits);
    wr32(ei, EI_FID_HLOFF_OFF, last_off);
    wr32(ei, EI_FID_HLCLU_OFF, last_phy);

    u32 hcnt = rd32(ei, EI_FID_HBCNT_OFF);
    while (hcnt <= 127U && (hcnt << 10) <= last_off) {
        wr32(ei, EI_FID_HBMAP_OFF + (hcnt << 2), f_start + (hcnt << 10));
        hcnt++;
    }
    wr32(ei, EI_FID_HBCNT_OFF, hcnt);

    int ejected = (rd32(p_fs, FS_DEV_EJECT_OFF) != 0U);
    g_sm_V(v_sem);

    if (ejected) {
        unlock_super(sb);
        return -EIO_ERR;
    }

    u32 mapped = alloc_n << spc_bits;
    if (mapped > max_blocks)
        mapped = max_blocks;

    u64 phys_sec = (u64)data_start + ((u64)(new_clu.dir - 2U) << spc_bits);
    wr64(ei, EI_MMU_PRIV_OFF, mmu_priv + ((u64)mapped << 9));

    /* Check in O(1) if bdev cache holds any page in [phys_sec, phys_sec+mapped-1].
     * On exFAT (blkfactor == 0), BH_New is ONLY used by clean_blockdev_aliases(). */
    ulong bh_bits = BH_MAPPED_BIT;
    if (bdev_has_pages_in_range(bdev, phys_sec, mapped)) {
        bh_bits |= BH_NEW_BIT;
        g_stat_alias_hits++;
    } else {
        g_stat_alias_skips++;
    }

    bh_or_state(bh_result, bh_bits);
    wr64(bh_result, BH_BLOCKNR_OFF, phys_sec);
    wrptr(bh_result, BH_BDEV_OFF, bdev);
    wr32(bh_result, BH_SIZE_OFF, mapped << 9);

    g_stat_fast_alloc_calls++;
    g_stat_fast_alloc_clus += alloc_n;
    if (g_stat_fast_alloc_calls == 1U)
        printk("nx1_exfat_fast: first fast_alloc clus=%u mapped=%u bh_new=%u\n",
               alloc_n, mapped, (u32)((bh_bits & BH_NEW_BIT) != 0));

    unlock_super(sb);
    return 0;

fallback_unlocked:
    g_stat_fallback_calls++;
    return g_orig_get_block(inode, iblock, bh_result, create);
}

/*
 * Zero-side-effect atomic full-span exFAT cluster allocator for the Direct
 * Noncached Burst BIO Fast Path.
 *
 * Returns:
 *   1   -> ALL want_clu clusters allocated contiguously with provably ZERO
 *          overlapping bdev metadata aliases; *out_phys_sec & *out_bdev set.
 *   0   -> Precondition not met (fragmented disk, bdev alias exists, overwrite,
 *          sub-cluster offset, tiny <2-cluster file, non-EXFAT): ZERO metadata
 *          mutated so caller can fall back 100% cleanly to __blockdev_direct_IO.
 *  <0   -> Real fatal error (-ENOSPC / -EIO).
 */
static int nx1_exfat_alloc_full_clean(void *inode, u64 iblock, u32 total_blocks,
                                      u64 *out_phys_sec, void **out_bdev,
                                      u32 *out_dir_sec, u32 *out_dir_warm_cnt) {
    if (out_dir_sec) *out_dir_sec = 0U;
    if (out_dir_warm_cnt) *out_dir_warm_cnt = 0U;
    if (total_blocks == 0U || iblock > 0x7FFFFFFFULL)
        return 0;

    void *sb = rdptr(inode, INODE_SB_OFF);
    if (!sb) return 0;
    void *p_fs = rdptr(sb, SB_FS_INFO_OFF);
    if (!p_fs) return 0;

    if (rd32(p_fs, FS_VOL_TYPE_OFF) != EXFAT_VOL_TYPE) return 0;
    if ((rd16(inode, INODE_MODE_OFF) & 0xf000U) != 0x8000U) return 0;
    if (rd32(inode, INODE_INO_OFF) == 1U) return 0;
    if (rd32(inode, INODE_BLKBITS_OFF) != 9U ||
        rd8(sb, SB_BLKBITS_OFF) != 9U ||
        rd32(sb, SB_BLKSIZE_OFF) != 512U)
        return 0;

    lock_super(sb);

    u32 sec_per_clu = rd32(p_fs, FS_SPC_OFF);
    u32 spc_bits    = rd32(p_fs, FS_SPC_BITS_OFF);
    u32 clu_bits    = rd32(p_fs, FS_CLU_BITS_OFF);
    u32 data_start  = rd32(p_fs, FS_DATA_START_OFF);
    u32 total_clu   = rd32(p_fs, FS_NUM_CLU_OFF);

    if (rd32(p_fs, FS_DEV_EJECT_OFF) != 0U ||
        sec_per_clu == 0U || (sec_per_clu & (sec_per_clu - 1U)) != 0U ||
        spc_bits > 20U || clu_bits != (spc_bits + 9U) || total_clu <= 2U) {
        unlock_super(sb);
        return 0;
    }

    u64 i_size     = read_i_size_safe(inode);
    u64 last_block = (i_size + 511ULL) >> 9;
    if (iblock < last_block) {
        /* Overwrite of existing range -> fall back to __blockdev_direct_IO */
        unlock_super(sb);
        return 0;
    }

    u8   *ei         = (u8 *)inode - EI_DELTA_FROM_INODE;
    u64   mmu_priv   = rd64(ei, EI_MMU_PRIV_OFF);
    u32   num_clu    = (mmu_priv == 0ULL)
                       ? 0U
                       : (u32)(((mmu_priv - 1ULL) >> clu_bits) + 1ULL);
    u32   clu_offset = (u32)(iblock >> spc_bits);
    u32   sec_offset = (u32)(iblock & (u64)(sec_per_clu - 1U));
    u32   start_clu  = rd32(ei, EI_FID_START_OFF);
    u8    fid_flags  = rd8(ei, EI_FID_FLAGS_OFF);
    void *bdev       = rdptr(sb, SB_BDEV_OFF);
    u32   want_clu   = (total_blocks + sec_per_clu - 1U) >> spc_bits;

    if (!bdev || sec_offset != 0U || clu_offset != num_clu ||
        want_clu < 2U || want_clu > MAX_BATCH_CLUSTERS ||
        mmu_priv != ((u64)clu_offset << clu_bits) ||
        fid_flags != ALLOC_NO_FAT_CHAIN) {
        unlock_super(sb);
        return 0;
    }

    if (num_clu == 0U) {
        if (start_clu != CLUSTER_INVALID) {
            unlock_super(sb);
            return 0;
        }
    } else {
        if (start_clu < 2U || start_clu + num_clu >= total_clu) {
            unlock_super(sb);
            return 0;
        }
    }

    u32 drv = rd32(p_fs, FS_DRV_OFF);
    void *v_sem = (u8 *)g_fs_struct + drv * FS_STRUCT_STRIDE + FS_STRUCT_SEM_OFF;
    g_sm_P(v_sem);

    if (rd32(p_fs, FS_DEV_EJECT_OFF) != 0U) {
        g_sm_V(v_sem);
        unlock_super(sb);
        return -EIO_ERR;
    }

    u32 hint;
    if (num_clu == 0U) {
        u32 srch = rd32(p_fs, FS_CLU_SRCH_OFF);
        if (srch < 2U || srch >= total_clu)
            srch = 2U;
        hint = g_test_bitmap(sb, srch - 2U);
        if (hint == CLUSTER_INVALID || hint < 2U || hint >= total_clu) {
            g_sm_V(v_sem);
            unlock_super(sb);
            return 0;
        }
    } else {
        hint = start_clu + num_clu;
    }

    u32 contig = count_contig_free_clusters(p_fs, hint, want_clu);
    if (contig < want_clu) {
        /* Fragmented run: ZERO mutations, let __blockdev_direct_IO handle */
        g_sm_V(v_sem);
        unlock_super(sb);
        return 0;
    }

    u64 cand_phys_sec = (u64)data_start + ((u64)(hint - 2U) << spc_bits);
    u32 alloc_secs    = want_clu << spc_bits;
    if (bdev_has_pages_in_range(bdev, cand_phys_sec, alloc_secs)) {
        /* Rare bdev metadata alias: ZERO mutations, let __blockdev_direct_IO clean aliases */
        g_stat_alias_hits++;
        g_sm_V(v_sem);
        unlock_super(sb);
        return 0;
    }

    fn_alloc_clu_t alloc_fn = (fn_alloc_clu_t)rdptr(p_fs, FS_FN_ALLOC_OFF);
    if (!alloc_fn) {
        g_sm_V(v_sem);
        unlock_super(sb);
        return 0;
    }

    if (num_clu == 0U) {
        u32 check_sec = 0;
        s32 entry = (s32)rd32(ei, EI_FID_ENTRY_OFF);
        if (!g_get_entry_in_dir(sb, ei + EI_FID_DIR_OFF, entry + 1, &check_sec) ||
            rd32(p_fs, FS_DEV_EJECT_OFF) != 0U) {
            g_sm_V(v_sem);
            unlock_super(sb);
            return -EIO_ERR;
        }
    }

    g_fs_set_vol_flags(sb, 2U, 0);

    struct exfat_chain new_clu;
    new_clu.dir   = hint;
    new_clu.size  = 0;
    new_clu.flags = ALLOC_NO_FAT_CHAIN;
    new_clu.pad[0] = new_clu.pad[1] = new_clu.pad[2] = 0;

    s32 got = alloc_fn(sb, (s32)want_clu, &new_clu);
    if (got <= 0) {
        g_sm_V(v_sem);
        unlock_super(sb);
        return -28; /* -ENOSPC */
    }
    if ((u32)got != want_clu || new_clu.dir != hint || new_clu.flags != ALLOC_NO_FAT_CHAIN) {
        printk("nx1_exfat_fast: direct_bio unexpected alloc got=%d req=%u dir=%u hint=%u fl=%u\n",
               got, want_clu, new_clu.dir, hint, (u32)new_clu.flags);
        g_sm_V(v_sem);
        unlock_super(sb);
        return -EIO_ERR;
    }

    u32 warm_dir_sec = 0U;
    u32 warm_dir_cnt = 0U;
    if (num_clu == 0U) {
        wr8(ei, EI_FID_FLAGS_OFF, new_clu.flags);
        wr32(ei, EI_FID_START_OFF, new_clu.dir);

        u32 dir_sec = 0;
        s32 fid_entry = (s32)rd32(ei, EI_FID_ENTRY_OFF);
        void *ep = g_get_entry_in_dir(sb, ei + EI_FID_DIR_OFF, fid_entry + 1, &dir_sec);
        if (!ep) {
            g_sm_V(v_sem);
            unlock_super(sb);
            return -EIO_ERR;
        }
        fn_get_flag_t gf = (fn_get_flag_t)rdptr(p_fs, FS_FN_GET_FLAG_OFF);
        fn_set_flag_t sf = (fn_set_flag_t)rdptr(p_fs, FS_FN_SET_FLAG_OFF);
        fn_get_clu0_t gc = (fn_get_clu0_t)rdptr(p_fs, FS_FN_GET_CLU0_OFF);
        fn_set_clu0_t sc = (fn_set_clu0_t)rdptr(p_fs, FS_FN_SET_CLU0_OFF);
        if (gf(ep) != new_clu.flags)
            sf(ep, new_clu.flags);
        if (gc(ep) != new_clu.dir)
            sc(ep, new_clu.dir);
        g_buf_modify(sb, dir_sec);
        g_update_cksum(sb, ei + EI_FID_DIR_OFF, fid_entry);

        /* Compute safe readahead span strictly inside this SAME allocated
         * directory cluster (eliminates 10+ mid-burst 512 B CMD17 dir reads!). */
        u64 data_end_sec = (u64)data_start + ((u64)(total_clu - 2U) << spc_bits);
        if ((u64)dir_sec >= (u64)data_start && (u64)dir_sec < data_end_sec) {
            u32 off_in_clu = (u32)(((u64)dir_sec - (u64)data_start) &
                                   (u64)(sec_per_clu - 1U));
            u32 rem_in_clu = (sec_per_clu - 1U) - off_in_clu;
            if (rem_in_clu > DIR_WARM_MAX_SECS)
                rem_in_clu = DIR_WARM_MAX_SECS;
            if (rem_in_clu > 0U) {
                warm_dir_sec = dir_sec;
                warm_dir_cnt = rem_in_clu;
            }
        }
    }

    u32 f_start  = rd32(ei, EI_FID_START_OFF);
    u32 last_off = clu_offset + want_clu - 1U;
    u32 last_phy = new_clu.dir + want_clu - 1U;
    wr64(ei, EI_FID_SIZE_OFF, i_size);
    wr64(ei, EI_FID_RWOFF_OFF, (u64)last_off << clu_bits);
    wr32(ei, EI_FID_HLOFF_OFF, last_off);
    wr32(ei, EI_FID_HLCLU_OFF, last_phy);

    u32 hcnt = rd32(ei, EI_FID_HBCNT_OFF);
    while (hcnt <= 127U && (hcnt << 10) <= last_off) {
        wr32(ei, EI_FID_HBMAP_OFF + (hcnt << 2), f_start + (hcnt << 10));
        hcnt++;
    }
    wr32(ei, EI_FID_HBCNT_OFF, hcnt);

    int ejected = (rd32(p_fs, FS_DEV_EJECT_OFF) != 0U);
    g_sm_V(v_sem);

    if (ejected) {
        unlock_super(sb);
        return -EIO_ERR;
    }

    wr64(ei, EI_MMU_PRIV_OFF, mmu_priv + ((u64)total_blocks << 9));
    g_stat_alias_skips++;
    g_stat_fast_alloc_calls++;
    g_stat_fast_alloc_clus += want_clu;

    unlock_super(sb);

    *out_phys_sec = cand_phys_sec;
    *out_bdev     = bdev;
    if (out_dir_sec) *out_dir_sec = warm_dir_sec;
    if (out_dir_warm_cnt) *out_dir_warm_cnt = warm_dir_cnt;
    return 1;
}

/* Pre-warm up to 64 remaining 512 B sectors (32 KiB = 170 RAW+JPG pairs) strictly
 * inside the active parent directory cluster (e.g. DCIM/101PHOTO) into Linux's bdev
 * buffer cache via ONE plugged asynchronous CMD18 readahead. Called under g_dio_prep_mu
 * OUTSIDE lock_super & v_sem, BEFORE write BIOs enter local_plug. */
static __attribute__((noinline)) void nx1_exfat_warm_dir_sectors(void *bdev,
                                                                 u32 dir_sec,
                                                                 u32 warm_cnt) {
    if (!bdev || warm_cnt == 0U || warm_cnt > DIR_WARM_MAX_SECS)
        return;

    void *bh = __find_get_block(bdev, (u64)dir_sec + 1ULL, 512U);
    if (bh) {
        ulong st = *(volatile ulong *)((u8 *)bh + BH_STATE_OFF);
        __brelse(bh);
        if ((st & BH_UPTODATE_BIT) != 0UL ||
            (bdev == g_dir_warm_bdev && dir_sec >= g_dir_warm_lo &&
             (u64)dir_sec + 1ULL <= (u64)g_dir_warm_hi)) {
            return;
        }
    }

    struct nx1_blk_plug ra_plug;
    for (u32 z = 0; z < 16U; z++) ra_plug.words[z] = 0U;
    blk_start_plug(&ra_plug);
    for (u32 s = 1U; s <= warm_cnt; s++) {
        __breadahead(bdev, (u64)dir_sec + (u64)s, 512U);
    }
    blk_finish_plug(&ra_plug);

    g_dir_warm_bdev = bdev;
    g_dir_warm_lo   = dir_sec;
    g_dir_warm_hi   = dir_sec + warm_cnt;
    u32 runs = ++g_stat_dir_warm_runs;
    if (runs == 1U) {
        printk("nx1_exfat_fast: warmed dir cluster +%u secs @ %u\n", warm_cnt, dir_sec);
    }
}

static void nx1_burst_bio_end_io(void *bio, int err) {
    struct nx1_burst_dio_ctx *ctx = (struct nx1_burst_dio_ctx *)rdptr(bio, BIO_PRIVATE_OFF);
    int bio_err = err;
    if (bio_err == 0 && (rd32(bio, BIO_FLAGS_OFF) & BIO_UPTODATE_BIT) == 0U)
        bio_err = -EIO_ERR;
    if (ctx) {
        if (bio_err != 0 && ctx->err == 0)
            ctx->err = bio_err;
        bio_put(bio);
        if (atomic_dec_and_test_i32(&ctx->pending))
            complete(&ctx->done_cnt);
    } else {
        bio_put(bio);
    }
}

/*
 * Direct Noncached Burst BIO Fast Path (r106):
 *   - Eliminates do_direct_IO's get_user_pages_fast loops, flush_dcache_page
 *     calls, and mid-plug mmap_sem sleeps (which caused 530 ms Worker Sys CPU
 *     and 7 mid-plug SRW splits during shutter-held in R26!).
 *   - Acquires down_read(&mm->mmap_sem) ONCE on an EMPTY current->plug,
 *     validates every iov[k] against /dev/blk_burst OR /dev/nx1_burst_ext,
 *     pins all struct pages before up_read(&mm->mmap_sem), allocates all
 *     clusters contiguously under g_dio_prep_mu, submits 1 MiB BIOs with
 *     16.00 MiB early plug flush, unlocks g_dio_prep_mu before waiting,
 *     waits for completion, unpins pages, and calls inode_dio_done(inode).
 *   - ZERO mutation of any global kernel pointer (burst_blk untouched!).
 *
 * Returns 1 if handled (*out_ret set), or 0 for clean zero-side-effect fallback.
 */
static int nx1_exfat_burst_dio_write(int rw, void *mapping, void *inode,
                                     const struct k_iovec *iov, s64 offset,
                                     ulong nr_segs, u64 total, void *me,
                                     slong *out_ret) {
    if (!g_blk_burst_vm_ops || !g_blk_burst_ptr || !iov || !mapping ||
        nr_segs == 0UL || nr_segs > MAX_PREP_SEGS ||
        total < 4096ULL || total > MAX_FAST_TOTAL_64M || offset < 0LL)
        return 0;

    /* Preserve page-cache invalidation if any cached pages exist on this inode */
    if (rd32(mapping, MAPPING_NRPAGES_OFF) != 0U)
        return 0;

    for (ulong k = 0; k < nr_segs; k++) {
        ulong va  = (ulong)iov[k].iov_base;
        ulong len = iov[k].iov_len;
        if (len == 0UL || len > CHUNK_4M_BYTES ||
            (va & 4095UL) != 0UL || (len & 4095UL) != 0UL || va + len <= va)
            return 0;
    }

    void *mm = rdptr(me, TASK_MM_OFF);
    if (!mm)
        return 0;

    /* Lazily resolve nx1_burst_ext_resolve_vma BEFORE acquiring mmap_sem */
    if (!g_ext_resolve_vma && g_ext_lookup_tries < 8U) {
        g_ext_lookup_tries++;
        void *fn = lookup_sym2("nx1_burst_ext:nx1_burst_ext_resolve_vma",
                               "nx1_burst_ext_resolve_vma");
        if (VALID_KPTR(fn))
            g_ext_resolve_vma = (fn_ext_resolve_vma_t)fn;
    }

    /* Step 1: Resolve & pin ALL segments ONCE while current->plug is EMPTY! */
    struct nx1_burst_seg segs[MAX_PREP_SEGS];
    u32 pinned_segs = 0U;
    int all_ok = 1;
    int blk_rej = 0;
    u32 rej_pa = 0U, rej_sz = 0U, rej_vpriv = 0U, rej_exp = 0U;

    down_read((u8 *)mm + MM_MMAP_SEM_OFF);
    for (ulong k = 0; k < nr_segs; k++) {
        ulong uaddr = (ulong)iov[k].iov_base;
        ulong ulen  = iov[k].iov_len;
        void *vma   = find_vma(mm, uaddr);
        if (!vma) {
            all_ok = 0;
            break;
        }
        ulong vstart = *(volatile ulong *)((u8 *)vma + VMA_START_OFF);
        ulong vend   = *(volatile ulong *)((u8 *)vma + VMA_END_OFF);
        u32   vflags = rd32(vma, VMA_FLAGS_OFF);
        if (uaddr < vstart || uaddr + ulen > vend ||
            (vflags & (VM_READ_BIT | VM_SHARED_BIT)) != (VM_READ_BIT | VM_SHARED_BIT)) {
            all_ok = 0;
            break;
        }

        void *vops = rdptr(vma, VMA_OPS_OFF);
        u32   pa   = 0U;
        int   ok   = 0;

        if (vops == g_blk_burst_vm_ops) {
            void *be = *g_blk_burst_ptr;
            if (VALID_KPTR(be)) {
                u32   b_pa    = rd32(be, BLK_BURST_PA_OFF);
                u32   b_sz    = rd32(be, BLK_BURST_SZ_OFF);
                ulong vpgoff  = *(volatile ulong *)((u8 *)vma + VMA_PGOFF_OFF);
                u32   vpriv   = rd32(vma, VMA_PRIV_OFF);
                ulong rel     = uaddr - vstart;
                /* blk_burst_mmap (0xc01af3a8, patched by __fixup_pv_table) stores
                 * phys_to_virt(b_pa) = b_pa - __pv_phys_offset + PAGE_OFFSET (0xc0000000). */
                u32   exp_vpriv = b_pa - (u32)__pv_phys_offset + PAGE_OFFSET_VAL;
                if (vpgoff == 0UL && b_sz > 0U &&
                    (b_pa & 4095U) == 0U && (b_sz & 4095U) == 0U &&
                    b_pa >= (u32)__pv_phys_offset && (b_pa + b_sz) > b_pa &&
                    vpriv == exp_vpriv &&
                    rel < (ulong)b_sz && ulen <= (ulong)b_sz - rel) {
                    pa = b_pa + (u32)rel;
                    ok = 1;
                } else {
                    blk_rej   = 1;
                    rej_pa    = b_pa;
                    rej_sz    = b_sz;
                    rej_vpriv = vpriv;
                    rej_exp   = exp_vpriv;
                }
            }
        } else if (g_ext_resolve_vma) {
            ok = g_ext_resolve_vma(vma, uaddr, ulen, &pa);
        }

        if (!ok || (pa & 4095U) != 0U || pa < (u32)__pv_phys_offset ||
            (u64)pa + (u64)ulen > 0xFFFFFFFFULL) {
            all_ok = 0;
            break;
        }

        u8 *pg0    = phys_to_page_ptr(pa);
        u32 npages = (u32)(ulen >> 12);
        for (u32 p = 0; p < npages; p++) {
            get_page_atomic(pg0 + (p << 5));
        }
        segs[k].pg0    = pg0;
        segs[k].npages = npages;
        pinned_segs    = (u32)k + 1U;
    }
    up_read((u8 *)mm + MM_MMAP_SEM_OFF);

    if (!all_ok) {
        unpin_burst_segs(segs, pinned_segs);
        if (blk_rej) {
            u32 rc = ++g_stat_blk_vma_rejects;
            if (rc == 1U) {
                printk("nx1_exfat_fast: blk_burst vma reject pa=%08x sz=%08x vpriv=%08x exp=%08x\n",
                       rej_pa, rej_sz, rej_vpriv, rej_exp);
            }
        }
        return 0;
    }

    /* Step 2: Account active DIO + atomically allocate full contiguous span */
    atomic_inc_u32((volatile u32 *)((u8 *)inode + INODE_DIO_CNT_OFF));
    mutex_lock(&g_dio_prep_mu);

    u64   phys_sec     = 0ULL;
    void *bdev         = (void *)0;
    u32   dir_warm_sec = 0U;
    u32   dir_warm_cnt = 0U;
    int   alloc_rc     = nx1_exfat_alloc_full_clean(inode, (u64)offset >> 9,
                                                    (u32)(total >> 9),
                                                    &phys_sec, &bdev,
                                                    &dir_warm_sec, &dir_warm_cnt);
    if (alloc_rc <= 0) {
        mutex_unlock(&g_dio_prep_mu);
        inode_dio_done(inode);
        unpin_burst_segs(segs, pinned_segs);
        if (alloc_rc < 0) {
            *out_ret = (slong)alloc_rc;
            return 1;
        }
        return 0; /* zero-side-effect fallback to __blockdev_direct_IO */
    }

    if (dir_warm_cnt > 0U) {
        nx1_exfat_warm_dir_sectors(bdev, dir_warm_sec, dir_warm_cnt);
    }

    /* Step 3: Submit 1 MiB BIOs with balanced SD-request plug flushes:
     *   <=16 MiB (JPG)           : 1 request (no early flush)
     *   16..26 MiB (small SRW)   : half_mb + rem (2 balanced requests >= 8 MiB)
     *   26..32 MiB (8-chunk SRW) : 16 MiB + 10..16 MiB (tail >= 10 MiB, matches R28)
     *   32..36 MiB (9-chunk SRW) : 12 + 12 + 8..12 MiB
     *   36..40 MiB (10-chunk SRW): 13 + 13 + 10..14 MiB (verified 243..248 MB/s in R31!)
     *   >40 MiB (11..12-chunk)   : 16 + 16 + 8..16 MiB */
    u64 flush1 = 0ULL;
    u64 flush2 = 0ULL;
    if (total > (40ULL * 1024ULL * 1024ULL)) {
        flush1 = 16ULL * 1024ULL * 1024ULL;
        flush2 = 32ULL * 1024ULL * 1024ULL;
    } else if (total > (36ULL * 1024ULL * 1024ULL)) {
        flush1 = 13ULL * 1024ULL * 1024ULL;
        flush2 = 26ULL * 1024ULL * 1024ULL;
    } else if (total > (32ULL * 1024ULL * 1024ULL)) {
        flush1 = 12ULL * 1024ULL * 1024ULL;
        flush2 = 24ULL * 1024ULL * 1024ULL;
    } else if (total > (26ULL * 1024ULL * 1024ULL)) {
        flush1 = FLUSH_16M_BYTES;
    } else if (total > FLUSH_16M_BYTES) {
        u32 half_mb = (u32)((total >> 20) >> 1);
        if (half_mb < 8U) half_mb = 8U;
        flush1 = (u64)half_mb << 20;
    }

    struct nx1_burst_dio_ctx ctx;
    ctx.done_cnt = 0U;
    ctx.wq_next  = (void *)0;
    ctx.wq_prev  = (void *)0;
    for (u32 z = 0; z < 4U; z++) ctx.wq_pad[z] = 0U;
    ctx.pending  = 1;
    ctx.err      = 0;
    static u32 dio_wq_key;
    __init_waitqueue_head(&ctx.wq_next, "nx1_bdio_wq", &dio_wq_key);

    struct nx1_blk_plug local_plug;
    for (u32 z = 0; z < 16U; z++) local_plug.words[z] = 0U;
    blk_start_plug(&local_plug);

    u32   rem_pages  = (u32)(total >> 12);
    u64   cur_sec    = phys_sec;
    u64   submitted  = 0ULL;
    int   bio_rw     = rw | REQ_SYNC_BIT;
    int   flushed1   = 0;
    int   flushed2   = 0;
    int   submit_err = 0;
    void *bio        = (void *)0;
    u32   bio_bytes  = 0U;
    u32   bio_pages  = 0U;
    u32   bio_cap    = 0U;

    for (ulong k = 0; k < nr_segs && submit_err == 0; k++) {
        u32 p = 0U;
        while (p < segs[k].npages && submit_err == 0) {
            if (!bio) {
                u32 want_vecs = (rem_pages > BIO_MAX_PAGES_1M)
                                ? BIO_MAX_PAGES_1M : rem_pages;
                bio = bio_alloc(GFP_KERNEL_VAL, (int)want_vecs);
                if (!bio) {
                    submit_err = -ENOMEM_ERR;
                    break;
                }
                wr64(bio, BIO_SECTOR_OFF, cur_sec);
                wrptr(bio, BIO_BDEV_OFF, bdev);
                wrptr(bio, BIO_ENDIO_OFF, (void *)nx1_burst_bio_end_io);
                wrptr(bio, BIO_PRIVATE_OFF, (void *)&ctx);
                bio_bytes = 0U;
                bio_pages = 0U;
                bio_cap   = want_vecs;
            }

            u8  *pg    = segs[k].pg0 + (p << 5);
            int  added = bio_add_page(bio, pg, 4096U, 0U);
            if (added < 4096) {
                if (bio_bytes == 0U) {
                    bio_put(bio);
                    bio        = (void *)0;
                    submit_err = -EIO_ERR;
                    break;
                }
                atomic_inc_i32(&ctx.pending);
                submit_bio(bio_rw, bio);
                bio = (void *)0;
                g_stat_direct_bio_bios++;
                cur_sec   += (u64)(bio_bytes >> 9);
                submitted += (u64)bio_bytes;
                if (flush1 != 0ULL && !flushed1 &&
                    submitted >= flush1 && submitted < total) {
                    flushed1 = 1;
                    flush_task_plug(me);
                } else if (flush2 != 0ULL && !flushed2 &&
                           submitted >= flush2 && submitted < total) {
                    flushed2 = 1;
                    flush_task_plug(me);
                }
                continue; /* retry exact same (k, p) on a fresh BIO */
            }

            bio_bytes += 4096U;
            bio_pages++;
            rem_pages--;
            p++;

            if (bio_pages == bio_cap || rem_pages == 0U) {
                atomic_inc_i32(&ctx.pending);
                submit_bio(bio_rw, bio);
                bio = (void *)0;
                g_stat_direct_bio_bios++;
                cur_sec   += (u64)(bio_bytes >> 9);
                submitted += (u64)bio_bytes;
                if (flush1 != 0ULL && !flushed1 &&
                    submitted >= flush1 && submitted < total) {
                    flushed1 = 1;
                    flush_task_plug(me);
                } else if (flush2 != 0ULL && !flushed2 &&
                           submitted >= flush2 && submitted < total) {
                    flushed2 = 1;
                    flush_task_plug(me);
                }
            }
        }
    }

    if (bio) {
        if (bio_bytes > 0U) {
            atomic_inc_i32(&ctx.pending);
            submit_bio(bio_rw, bio);
            g_stat_direct_bio_bios++;
        } else {
            bio_put(bio);
        }
        bio = (void *)0;
    }

    flush_task_plug(me);
    blk_finish_plug(&local_plug);
    mutex_unlock(&g_dio_prep_mu);

    /* Step 4: Wait for hardware completion, then unpin pages & finish DIO */
    if (atomic_dec_and_test_i32(&ctx.pending))
        complete(&ctx.done_cnt);
    wait_for_completion(&ctx.done_cnt);

    unpin_burst_segs(segs, pinned_segs);
    inode_dio_done(inode);

    u32 hits = ++g_stat_direct_bio_hits;
    if (hits == 1U) {
        printk("nx1_exfat_fast: first direct_bio hit (segs=%u total=%u KiB)\n",
               (u32)nr_segs, (u32)(total >> 10));
    }
    if (total > FLUSH_16M_BYTES) {
        u32 shits = ++g_stat_direct_bio_srw;
        if (shits == 1U) {
            printk("nx1_exfat_fast: first SRW direct_bio hit (segs=%u total=%u KiB)\n",
                   (u32)nr_segs, (u32)(total >> 10));
        }
    }

    int final_err = (submit_err != 0) ? submit_err : ctx.err;
    *out_ret = (final_err != 0) ? (slong)final_err : (slong)total;
    return 1;
}

static void nx1_exfat_submit_io(int rw, void *bio, void *inode, s64 file_offset) {
    (void)file_offset;
    u32 bi_size = bio ? rd32(bio, BIO_SIZE_OFF) : 0U;
    submit_bio(rw, bio);

    void *me = CURRENT_TASK();
    if (me && g_prep_owner == me && inode == g_prep_inode && bi_size > 0U) {
        g_prep_submitted_bytes += (u64)bi_size;

        /* Kick off the first 16.00 MiB request to mmcqd/0 immediately on multi-16M
         * SRW writes while keeping g_dio_prep_mu held across chunks 5..8 so all
         * clusters stay 100% contiguous AND the SD card never waits! */
        if (!g_prep_flushed16m &&
            g_prep_total_bytes > FLUSH_16M_BYTES &&
            g_prep_submitted_bytes >= FLUSH_16M_BYTES &&
            g_prep_submitted_bytes < g_prep_total_bytes) {
            g_prep_flushed16m = 1;
            flush_task_plug(me);
        }

        /* Final BIO of this writev() submitted: flush remaining BIOs into noop in
         * strict order and release g_dio_prep_mu BEFORE dio_await_completion() sleeps! */
        if (g_prep_submitted_bytes >= g_prep_total_bytes) {
            prep_release_locked(me);
        }
    }
}

static slong nx1_exfat_direct_IO(int rw, void *iocb, const struct k_iovec *iov,
                                 s64 offset, ulong nr_segs) {
    void *file    = rdptr(iocb, IOCB_FILP_OFF);
    void *mapping = rdptr(file, FILE_MAPPING_OFF);
    void *inode   = rdptr(mapping, MAPPING_HOST_OFF);
    void *sb      = rdptr(inode, INODE_SB_OFF);
    void *bdev    = rdptr(sb, SB_BDEV_OFF);

    u64 total = 0ULL;
    ulong align_or = 0UL;
    int total_overflow = 0;
    if ((rw & 1) != 0 && iov && nr_segs > 0UL) {
        if (offset < 0LL) {
            total_overflow = 1;
        } else {
            align_or = (ulong)((u64)offset & 4095ULL);
            u64 max_rem = 0x7FFFFFFFFFFFFFFFULL - (u64)offset;
            for (ulong i = 0; i < nr_segs; i++) {
                u64 seg_len = (u64)iov[i].iov_len;
                align_or |= ((ulong)iov[i].iov_base & 511UL) | (iov[i].iov_len & 4095UL);
                if (seg_len > max_rem - total) {
                    total_overflow = 1;
                    break;
                }
                total += seg_len;
            }
        }
    }

    /* Require 4096B (PAGE_SIZE) offset & length alignment + 512B buffer alignment
     * for serialize_prep so dio_zero_block() sub-page boundary BIOs are 100%
     * unreachable and sum(bio->bi_size) equals total bytes identically! */
    void *me = ((rw & 1) != 0) ? CURRENT_TASK() : (void *)0;
    int serialize_prep = 0;
    if (me != (void *)0 && !total_overflow && total > 0ULL && align_or == 0UL &&
        inode && sb && bdev &&
        (rd16(inode, INODE_MODE_OFF) & 0xf000U) == 0x8000U &&
        rd32(inode, INODE_INO_OFF) != 1U &&
        rd32(inode, INODE_BLKBITS_OFF) == 9U &&
        rd8(sb, SB_BLKBITS_OFF) == 9U &&
        rd32(sb, SB_BLKSIZE_OFF) == 512U) {
        serialize_prep = 1;
    }

    slong ret = 0;
    if (serialize_prep) {
        if (nx1_exfat_burst_dio_write(rw, mapping, inode, iov, offset, nr_segs,
                                      total, me, &ret)) {
            if (ret < 0 && !total_overflow) {
                g_write_failed(mapping, offset + (s64)total);
            }
            return ret;
        }

        mutex_lock(&g_dio_prep_mu);
        g_prep_owner           = me;
        g_prep_inode           = inode;
        g_prep_total_bytes     = total;
        g_prep_submitted_bytes = 0ULL;
        g_prep_flushed16m      = 0;
        __asm__ volatile ("dmb" ::: "memory");

        ret = __blockdev_direct_IO(rw, iocb, inode, bdev, iov, offset, nr_segs,
                                   nx1_exfat_get_block_multi,
                                   (void *)0, (void *)nx1_exfat_submit_io,
                                   DIO_LOCKING_SKIP);

        if (g_prep_owner == me) {
            prep_release_locked(me);
        }
    } else {
        ret = __blockdev_direct_IO(rw, iocb, inode, bdev, iov, offset, nr_segs,
                                   nx1_exfat_get_block_multi,
                                   (void *)0, (void *)0, DIO_LOCKING_SKIP);
    }

    if (ret < 0 && (rw & 1) && !total_overflow) {
        g_write_failed(mapping, offset + (s64)total);
    }
    return ret;
}

int init_module(void) {
    g_exfat_aops       = lookup_sym2("exfat_fs:exfat_aops", "exfat_aops");
    g_orig_direct_IO   = (fn_direct_io_t)lookup_sym2("exfat_fs:exfat_direct_IO", "exfat_direct_IO");
    g_orig_get_block   = (fn_get_block_t)lookup_sym2("exfat_fs:exfat_get_block", "exfat_get_block");
    g_write_failed     = (fn_write_failed_t)lookup_sym2("exfat_fs:exfat_write_failed", "exfat_write_failed");
    g_fs_struct        = lookup_sym2("exfat_core:fs_struct", "fs_struct");
    g_sm_P             = (fn_sm_t)lookup_sym2("exfat_core:sm_P", "sm_P");
    g_sm_V             = (fn_sm_t)lookup_sym2("exfat_core:sm_V", "sm_V");
    g_fs_set_vol_flags = (fn_set_vol_flags_t)lookup_sym2("exfat_core:fs_set_vol_flags", "fs_set_vol_flags");
    g_test_bitmap      = (fn_test_bitmap_t)lookup_sym2("exfat_core:test_alloc_bitmap", "test_alloc_bitmap");
    g_get_entry_in_dir = (fn_get_entry_t)lookup_sym2("exfat_core:get_entry_in_dir", "get_entry_in_dir");
    g_buf_modify       = (fn_buf_modify_t)lookup_sym2("exfat_core:buf_modify", "buf_modify");
    g_update_cksum     = (fn_update_cksum_t)lookup_sym2("exfat_core:update_dir_checksum", "update_dir_checksum");
    g_find_get_pages   = (fn_find_get_pages_t)lookup_sym2("find_get_pages", (const char *)0);

    if (!VALID_KPTR(g_exfat_aops) || !VALID_KPTR((void *)g_orig_direct_IO) ||
        !VALID_KPTR((void *)g_orig_get_block) || !VALID_KPTR((void *)g_write_failed) ||
        !VALID_KPTR(g_fs_struct) || !VALID_KPTR((void *)g_sm_P) || !VALID_KPTR((void *)g_sm_V) ||
        !VALID_KPTR((void *)g_fs_set_vol_flags) || !VALID_KPTR((void *)g_test_bitmap) ||
        !VALID_KPTR((void *)g_get_entry_in_dir) || !VALID_KPTR((void *)g_buf_modify) ||
        !VALID_KPTR((void *)g_update_cksum) || !VALID_KPTR((void *)g_find_get_pages)) {
        printk("nx1_exfat_fast: abort - missing symbol(s)\n");
        return -ENOENT_ERR;
    }

    void *cur = rdptr(g_exfat_aops, AOPS_DIRECT_IO_OFF);
    if (cur == (void *)nx1_exfat_direct_IO) {
        printk("nx1_exfat_fast: already armed\n");
        return -EEXIST_ERR;
    }
    if (cur != (void *)g_orig_direct_IO) {
        printk("nx1_exfat_fast: abort - aops.direct_IO=%p != expected %p\n",
               cur, (void *)g_orig_direct_IO);
        return -EINVAL_ERR;
    }

    static u32 prep_lock_key;
    __mutex_init(&g_dio_prep_mu, "nx1_exfat_prep_mu", &prep_lock_key);
    g_prep_owner           = (void *)0;
    g_prep_inode           = (void *)0;
    g_prep_total_bytes     = 0ULL;
    g_prep_submitted_bytes = 0ULL;
    g_prep_flushed16m      = 0;

    g_blk_burst_vm_ops = (void *)0;
    g_blk_burst_ptr    = (void *volatile *)0;
    g_ext_resolve_vma  = (fn_ext_resolve_vma_t)0;
    g_ext_lookup_tries = 0U;

    void *vmops = lookup_sym2("blk_burst_vm_ops", (const char *)0);
    void *volatile *gbp = (void *volatile *)lookup_sym2("g_blk_burst", (const char *)0);
    if (VALID_KPTR(vmops) && VALID_KPTR((const void *)gbp)) {
        g_blk_burst_vm_ops = vmops;
        g_blk_burst_ptr    = gbp;
    }

    /* Pre-resolve nx1_burst_ext_resolve_vma at boot (when nx1_burst_ext.ko loads first)
     * so Shot #1 writev() NEVER scans 35,000+ core kallsyms during t=0! */
    void *ext_fn = lookup_sym2("nx1_burst_ext:nx1_burst_ext_resolve_vma",
                               "nx1_burst_ext_resolve_vma");
    if (VALID_KPTR(ext_fn)) {
        g_ext_resolve_vma = (fn_ext_resolve_vma_t)ext_fn;
    }

    wrptr(g_exfat_aops, AOPS_DIRECT_IO_OFF, (void *)nx1_exfat_direct_IO);
    __asm__ volatile ("" ::: "memory");

    printk("nx1_exfat_fast: armed (aops=%p direct_IO=%p->%p direct_bio_vmops=%p g_blk_burst=%p ext_vma=%p)\n",
           g_exfat_aops, (void *)g_orig_direct_IO, (void *)nx1_exfat_direct_IO,
           g_blk_burst_vm_ops, (void *)g_blk_burst_ptr, (void *)g_ext_resolve_vma);
    return 0;
}

#ifdef NX1_EXFAT_TEST_HARNESS
/* Test-harness accessors (compiled ONLY for offline ARM32 QEMU unit tests) */
int test_call_get_block(void *inode, u64 iblock, void *bh, int create) {
    return nx1_exfat_get_block_multi(inode, iblock, bh, create);
}
slong test_call_direct_IO(int rw, void *iocb, const struct k_iovec *iov,
                          s64 offset, ulong nr_segs) {
    return nx1_exfat_direct_IO(rw, iocb, iov, offset, nr_segs);
}
u32 test_get_direct_bio_hits(void) {
    return g_stat_direct_bio_hits;
}
u32 test_get_direct_bio_bios(void) {
    return g_stat_direct_bio_bios;
}
u32 test_get_dir_warm_runs(void) {
    return g_stat_dir_warm_runs;
}
void test_get_stats(u32 *fa, u32 *fc, u32 *fr, u32 *fb, u32 *ah, u32 *as) {
    *fa = g_stat_fast_alloc_calls;
    *fc = g_stat_fast_alloc_clus;
    *fr = g_stat_fast_read_calls;
    *fb = g_stat_fallback_calls;
    *ah = g_stat_alias_hits;
    *as = g_stat_alias_skips;
}
void test_reset_stats(void) {
    g_stat_fast_alloc_calls = 0;
    g_stat_fast_alloc_clus = 0;
    g_stat_fast_read_calls = 0;
    g_stat_fallback_calls = 0;
    g_stat_alias_hits = 0;
    g_stat_alias_skips = 0;
    g_stat_dir_warm_runs = 0;
    g_dir_warm_bdev = (void *)0;
    g_dir_warm_lo = 0U;
    g_dir_warm_hi = 0U;
}
#endif
