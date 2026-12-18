/*
 * nx1_burst_ext.c - Production Linux 3.5.0 ARMv7 (#1456 PREEMPT) kernel module
 * for Samsung NX1 v1.43:
 *   1) Provides /dev/nx1_burst_ext, a lazy-allocated 16..40 MiB (4..10 x 4 MiB
 *      physically contiguous, noncached CMA) extension pool for libnx1_burst_qd2.so.
 *   2) Wraps cdn-sdhci.0's mmc_host->ops->pre_req (+0x0c) to fix stock
 *      mmc_burst_pre_req's single-range wrap-around bug AND recognize all
 *      noncached /dev/nx1_burst_ext CMA chunks: verifies every scatterlist
 *      segment lies strictly inside noncached /dev/blk_burst or /dev/nx1_burst_ext
 *      and sets data->is_burst (+0x30) = 1 so sdhci_pre_dma_transfer skips
 *      redundant L1/L2 cache flushes across all 12..18 burst slots (48..72 MiB).
 *   3) Exposes nx1_burst_ext_resolve_vma() for nx1_exfat_fast.ko's direct
 *      noncached burst BIO fast path (called under mm->mmap_sem).
 *
 * Design & Safety Invariants:
 *   - ZERO bytes allocated at boot, hibernation snapshot creation, idle,
 *     playback, or 4K video recording (lazy-allocated ONLY when /dev/nx1_burst_ext
 *     is mmap'd by di-camera-app, and freed back to CMA on munmap!).
 *   - Uses ONLY exported #1456 __ksymtab symbols (zero kernel Entry 3 edits,
 *     zero VFP/NEON/HW-DIV):
 *       misc_register, misc_deregister, arm_dma_ops, mem_map, __pv_phys_offset,
 *       __get_page_tail, __mutex_init, mutex_lock, mutex_unlock, printk,
 *       platform_bus_type, bus_find_device_by_name, dev_get_drvdata,
 *       put_device, __mmc_claim_host, mmc_release_host.
 *   - Publishes g_ext_pa[0..3] only after all 4 noncached CMA chunks succeed,
 *     and clears g_ext_pa[k] + dmb BEFORE arm_dma_ops.free() so a re-allocated
 *     cached CMA page can NEVER be matched by ext_mmc_pre_req().
 *   - Refuses to free any 4 MiB chunk unless vma_refs == 0 AND every single one
 *     of its 1,024 struct pages has _count == 1 (impossible to UAF an in-flight
 *     DMA/MDMA page even if userspace dies abnormally).
 *   - Permanent module (.exit == NULL), matching nx1_uhs2_unlock.ko & nx1_exfat_fast.ko.
 *
 * Verified #1456 Linux 3.5.0 ARM32 offsets (all confirmed in kernel.bin disassembly):
 *   cdn_sdhci_driver.driver @ 0xc0a3f15c, g_sdcard_host @ 0xc0a78144
 *   sdhci_ops @ 0xc08a2268 (0x60 B = 24 ptrs), sdhci_pre_req @ 0xc030bfc0 (+0x0c)
 *   dev->mutex (+0x34), dev->driver (+0x44), dev->dma_mask (+0x7c), coherent_dma_mask (+0x80)
 *   sh->mmc (+0x2c), mmc->ops (+0xe4), mmc->caps2 (+0x138, MMC_CAP2_BURST=0x200000),
 *   mmc->burst (+0x268 -> start_pa +0x08, end_pa +0x0c)
 *   mrq->data (+0x08 -> sg_len +0x24, sg +0x28, is_burst +0x30)
 *   struct scatterlist (0x10 B): page_link(+0x00), offset(+0x04), length(+0x08), dma_address(+0x0c)
 *   struct miscdevice (0x28 B), struct file_operations (0x68 B), struct vm_operations_struct (0x20 B)
 */

typedef unsigned char       u8;
typedef unsigned short      u16;
typedef unsigned int        u32;
typedef unsigned long       ulong;
typedef unsigned long long  u64;

#define MOD_NAME                  "nx1_burst_ext"
#define DEV_NAME                  "nx1_burst_ext"
#define OC_DEV_NAME               "nx1_burst_oc"

#define CHUNK_4M                  (4U * 1024U * 1024U)
#define CHUNK_SHIFT               22U
#define CHUNK_PAGES               1024U
#define EXT_MIN_CHUNKS            4U
#define EXT_MAX_CHUNKS            10U
#define EXT_MAX_BYTES             (EXT_MAX_CHUNKS * CHUNK_4M)

#define PAGE_SHIFT                12U
#define PAGE_STRUCT_SIZE          32U
#define PAGE_FLAGS_OFF            0x00U
#define PAGE_COUNT_OFF            0x10U
#define PG_TAIL_BIT               0x00008000U

#define VMA_START_OFF             0x04U
#define VMA_END_OFF               0x08U
#define VMA_PROT_OFF              0x14U
#define VMA_FLAGS_OFF             0x18U
#define VMA_OPS_OFF               0x44U
#define VMA_PGOFF_OFF             0x48U

#define VMF_VADDR_OFF             0x08U
#define VMF_PAGE_OFF              0x0cU

#define VM_READ                   0x00000001U
#define VM_SHARED                 0x00000008U
#define VM_DONTCOPY               0x00020000U
#define VM_RESERVED               0x00080000U
#define VM_FAULT_SIGBUS           0x00000002
#define L_PTE_MT_MASK             0x0000003cU

#define DEV_MUTEX_OFF             0x34U
#define DEV_DRIVER_OFF            0x44U
#define DEV_DMA_MASK_OFF          0x7cU
#define DEV_COHERENT_MASK_OFF     0x80U

#define SH_MMC_OFF                0x2cU
#define MMC_OPS_OFF               0xe4U
#define MMC_CAPS2_OFF             0x138U
#define MMC_BURST_OFF             0x268U
#define MMC_CAP2_BURST            0x00200000U
#define MMC_OPS_SLOTS             24U /* 0x60 B */
#define MMC_OPS_POST_REQ_IDX      2U  /* +0x08 */
#define MMC_OPS_PRE_REQ_IDX       3U  /* +0x0c */

#define BURST_ENT_START_OFF       0x08U
#define BURST_ENT_END_OFF         0x0cU

#define MRQ_CMD_OFF               0x04U
#define MRQ_DATA_OFF              0x08U
#define CMD_ERROR_OFF             0x24U
#define DATA_ERROR_OFF            0x10U
#define DATA_SGLEN_OFF            0x24U
#define DATA_SG_OFF               0x28U
#define DATA_IS_BURST_OFF         0x30U

/* DRIMe5 CMU / ISPFREQ verified #1456 constants (automatic burst M=140 OC) */
#define CMU_OFF_GCLKSEL6          0x24U
#define CMU_OFF_GCLKSEL7          0x28U
#define CMU_OFF_GCLKSEL10         0x34U
#define CMU_OFF_GCLKSEL11         0x38U /* PP */
#define CMU_OFF_GCLKSEL12         0x3cU /* PP_DMA */
#define CMU_OFF_GCLKSEL13         0x40U /* IPC_A */
#define CMU_OFF_GCLKSEL14         0x44U /* IPC_B */
#define CMU_OFF_GCLKSEL15         0x48U /* IPC_DMA */
#define CMU_OFF_GCLKSEL16         0x4cU /* EP_A */
#define CMU_OFF_GCLKSEL17         0x50U /* EP_B */
#define CMU_OFF_GCLKSEL19         0x58U /* DP */
#define CMU_OFF_CLK_CON1          0x80U
#define CMU_OFF_CLK_CON2          0x84U
#define CMU_OFF_SYSPLL2_CON1      0xb0U

#define PLL2553X_P_SHIFT          16U
#define PLL2553X_P_MASK           0x3fU
#define PLL2553X_M_SHIFT          4U
#define PLL2553X_M_MASK           0x3ffU
#define PLL2553X_S_SHIFT          0U
#define PLL2553X_S_MASK           0x7U
#define PLL2553X_PMS_KEEP         0xffc0c008U
#define PLL_BIT29_LOCK            (1U << 29)

#define OC_STOCK_P                2U
#define OC_STOCK_M                117U /* 1404 MHz, RCLK=52.00 MHz */
#define OC_TARGET_M               140U /* 1680 MHz, RCLK=62.22 MHz, ISP/5=336.0 MHz */
#define OC_STOCK_S                0U

#define ISP_STOCK_SEL             0x60U /* SYSPLL1/4 = 300.0 MHz */
#define ISP_OC_SEL                0x50U /* SYSPLL2/5 = 336.0 MHz @ M=140 */
#define DMA_STOCK_SEL             0x06U
#define DMA_OC_SEL                0x05U

#define ISPDVFS_CUR_SET_OFF       0x54U
#define ISPDVFS_USE_OFF           0x68U
#define ISPDVFS_SCEN_LV4          3U
#define ISPDVFS_SCEN_INIT         25U

#define PMU_OFF_BUSY_CHK          0xc8U   /* PMU_BUSY_CHK_REG (PA 0x104030c8, VA 0xf94030c8) */
#define SYS_SHARE_A9_PM_OFF       0x474U  /* SYS_SHARE_SYSTEM_A9_PM_STATUS */
#define SYS_SHARE_ISP_DVFS_OFF    0x48cU  /* SYS_SHARE_SYSTEM_ISP_DVFS_STATUS */
#define WORK_STRUCT_NO_CPU        0x200UL /* #1456 Linux 3.5: NR_CPUS=2 -> NO_CPU=2<<8 */

#define PM_HIBERNATION_PREPARE    0x0001UL
#define PM_POST_HIBERNATION       0x0002UL
#define PM_SUSPEND_PREPARE        0x0003UL
#define PM_POST_SUSPEND           0x0004UL
#define NOTIFY_OK                 0x0001
#define NOTIFY_BAD                0x8002

#define UDELAY_MULT_HZ100         107374UL /* exact #1456: HZ=100 * 2^30 / 1e6 */
#define OC_STEP_UDELAY_US         400U     /* 23 steps * 0.4ms = 9.2 ms total ramp */
#define OC_IDLE_TIMEOUT_MS        2500U    /* keep OC alive through S2->Shot#1 & full SD drain */
#define OC_MONITOR_MS             250U

#define SG_STRIDE                 16U
#define SG_LINK_OFF               0x00U
#define SG_OFFSET_OFF             0x04U
#define SG_LEN_OFF                0x08U
#define SG_CHAIN_BIT              0x01UL
#define SG_END_BIT                0x02UL
#define MAX_SG_SCAN               1024U

#define GFP_KERNEL                0xd0U
#define DMA_ATTRS_BURST           0xb4UL
#define MISC_DYNAMIC_MINOR        255

#define ERR_ENOMEM                (-12)
#define ERR_EBUSY                 (-16)
#define ERR_ENODEV                (-19)
#define ERR_EINVAL                (-22)
#define ERR_ENOTTY                (-25)

#define NX1_EXT_IOC_ALLOC         0x4e580101U
#define NX1_OC_IOC_ENGAGE_SYNC    0x4e580201U /* sync pre-capture engage BEFORE A7 burst starts */
#define NX1_OC_IOC_RELEASE        0x4e580202U
#define NX1_OC_IOC_STATUS         0x4e580203U
#define NX1_OC_IOC_KEEPALIVE      0x4e580204U /* extend active OC timer only; NEVER engages mid-burst */

/* Verified di-camera-app mm_capture_type enum (passed in r2 to mm_camera_capture_still) */
#define NX1_CAP_TYPE_CONTINUOUS   2UL
#define NX1_CAP_TYPE_CONTICONTI   3UL
#define NX1_CAP_TYPE_BURST        4UL

typedef void *(*fn_dma_alloc_t)(void *dev, ulong size, u32 *dma_handle, u32 gfp, void *attrs);
typedef void  (*fn_dma_free_t)(void *dev, ulong size, void *cpu_addr, u32 dma_handle, void *attrs);
typedef void  (*fn_mmc_pre_req_t)(void *mmc, void *mrq, int is_first_req);
typedef void  (*fn_mmc_post_req_t)(void *mmc, void *mrq, int err);

struct nx1_mmc_host_ops {
    void *slots[MMC_OPS_SLOTS]; /* 0x60 B */
};
_Static_assert(sizeof(struct nx1_mmc_host_ops) == 0x60U, "nx1_mmc_host_ops must be 0x60 B");

struct nx1_dma_map_ops {
    fn_dma_alloc_t alloc; /* +0x00 */
    fn_dma_free_t  free;  /* +0x04 */
};

struct nx1_dma_attrs {
    ulong flags;
};

struct nx1_mutex {
    u32 words[16]; /* 64 B aligned; #1456 struct mutex is 12 B */
} __attribute__((aligned(8)));

struct nx1_vm_ops {
    void (*open)(void *vma);               /* +0x00 */
    void (*close)(void *vma);              /* +0x04 */
    int  (*fault)(void *vma, void *vmf);   /* +0x08 */
    void *pad[5];                          /* +0x0c..+0x1f */
};
_Static_assert(sizeof(struct nx1_vm_ops) == 0x20U, "nx1_vm_ops size");

struct nx1_fops {
    void *owner;                                            /* +0x00 */
    void *pad0[7];                                          /* +0x04..+0x1f */
    long (*unlocked_ioctl)(void *filp, u32 cmd, ulong arg); /* +0x20 */
    void *compat_ioctl;                                     /* +0x24 */
    int (*mmap)(void *filp, void *vma);                     /* +0x28 */
    int (*open)(void *inode, void *filp);                   /* +0x2c */
    void *flush;                                            /* +0x30 */
    int (*release)(void *inode, void *filp);                /* +0x34 */
    void *pad1[12];                                         /* +0x38..+0x67 (incl. get_unmapped_area @ +0x4c) */
};
_Static_assert(sizeof(struct nx1_fops) == 0x68U, "nx1_fops must match #1456 struct file_operations (0x68 B)");
_Static_assert(__builtin_offsetof(struct nx1_fops, unlocked_ioctl) == 0x20U, "unlocked_ioctl must be +0x20");
_Static_assert(__builtin_offsetof(struct nx1_fops, mmap) == 0x28U, "mmap must be +0x28");
_Static_assert(__builtin_offsetof(struct nx1_fops, open) == 0x2cU, "open must be +0x2c");
_Static_assert(__builtin_offsetof(struct nx1_fops, release) == 0x34U, "release must be +0x34");

struct nx1_miscdev {
    int        minor;        /* +0x00 */
    const char *name;        /* +0x04 */
    const void *fops;        /* +0x08 */
    void      *list_next;    /* +0x0c */
    void      *list_prev;    /* +0x10 */
    void      *parent;       /* +0x14 */
    void      *this_device;  /* +0x18 */
    const char *nodename;    /* +0x1c */
    u16        mode;         /* +0x20 */
    u16        pad;          /* +0x22 */
    u32        pad2;         /* +0x24 */
};
_Static_assert(sizeof(struct nx1_miscdev) == 0x28U, "nx1_miscdev size");

struct nx1_list_head {
    struct nx1_list_head *next;
    struct nx1_list_head *prev;
};

struct nx1_work_struct {
    ulong                 data;   /* +0x00: atomic_long_t */
    struct nx1_list_head  entry;  /* +0x04..+0x0b */
    void (*func)(void *work);     /* +0x0c */
};
_Static_assert(sizeof(struct nx1_work_struct) == 16U, "nx1_work_struct must be 16 B");

struct nx1_delayed_work {
    struct nx1_work_struct work;     /* +0x00..+0x0f */
    u32                    timer[12]; /* +0x10..+0x3f (#1456 timer_list is 28 B) */
} __attribute__((aligned(8)));
_Static_assert(__builtin_offsetof(struct nx1_delayed_work, timer) == 16U, "timer must be +0x10");

struct nx1_notifier_block {
    int (*notifier_call)(struct nx1_notifier_block *nb, ulong action, void *data); /* +0x00 */
    struct nx1_notifier_block *next;                                               /* +0x04 */
    int priority;                                                                  /* +0x08 */
};
_Static_assert(sizeof(struct nx1_notifier_block) == 12U, "nx1_notifier_block must be 12 B");

/* Exported #1456 __ksymtab symbols (or test-harness mocks) */
extern struct nx1_dma_map_ops arm_dma_ops;
extern u8    *mem_map;
extern ulong  __pv_phys_offset;
extern int    __get_page_tail(void *page);
extern int    misc_register(void *misc);
extern int    misc_deregister(void *misc);
extern void   __mutex_init(void *lock, const char *name, void *key);
extern void   mutex_lock(void *lock);
extern void   mutex_unlock(void *lock);
extern char   platform_bus_type[];
extern void  *bus_find_device_by_name(void *bus, void *start, const char *name);
extern void  *dev_get_drvdata(const void *dev);
extern void   put_device(void *dev);
extern int    __mmc_claim_host(void *host, void *abort);
extern int    mmc_try_claim_host(void *host);
extern void   mmc_release_host(void *host);
extern int    drime5_isp_dvfs_set(int index);
extern int    drime5_isp_dvfs_get(void);
extern int    register_pm_notifier(void *nb);
extern int    unregister_pm_notifier(void *nb);
extern void   init_timer_key(void *timer, const char *name, void *key);
extern int    schedule_delayed_work(void *dwork, ulong delay);
extern int    cancel_delayed_work_sync(void *dwork);
extern ulong  msecs_to_jiffies(const u32 m);
extern volatile ulong jiffies;
extern void   __const_udelay(ulong xloops);
extern int    printk(const char *fmt, ...);

#ifdef NX1_BURST_EXT_TEST_HARNESS
extern void             *test_get_sdcard_host(void);
extern void             *test_expected_driver(void);
extern void             *test_expected_mmc_ops(void);
extern fn_mmc_pre_req_t  test_expected_pre_req(void);
extern fn_mmc_post_req_t test_expected_post_req(void);
extern volatile u32     *test_get_cmu_base(void);
extern volatile u32     *test_get_pmu_base(void);
extern void             *test_get_ispdvfs(void);
extern void             *test_get_ispfreq_lock(void);
extern void             *test_get_sys_share(void);
#define GET_SDCARD_HOST()     test_get_sdcard_host()
#define EXPECTED_DRIVER       test_expected_driver()
#define EXPECTED_MMC_OPS      test_expected_mmc_ops()
#define EXPECTED_PRE_REQ      test_expected_pre_req()
#define EXPECTED_POST_REQ     test_expected_post_req()
#define GET_CMU_BASE()        test_get_cmu_base()
#define GET_PMU_BASE()        test_get_pmu_base()
#define GET_ISPDVFS()         test_get_ispdvfs()
#define GET_ISPFREQ_LOCK()    test_get_ispfreq_lock()
#define GET_SYS_SHARE()       test_get_sys_share()
#else
#define GET_SDCARD_HOST()     (*(void *volatile *)0xc0a78144UL)
#define EXPECTED_DRIVER       ((void *)0xc0a3f15cUL)
#define EXPECTED_MMC_OPS      ((void *)0xc08a2268UL)
#define EXPECTED_PRE_REQ      ((fn_mmc_pre_req_t)0xc030bfc0UL)
#define EXPECTED_POST_REQ     ((fn_mmc_post_req_t)0xc030aac8UL)
#define GET_CMU_BASE()        ((volatile u32 *)0xf9400000UL)
#define GET_PMU_BASE()        ((volatile u32 *)0xf9403000UL)
#define GET_ISPDVFS()         (*(void *volatile *)0xc0a49d90UL)
#define GET_ISPFREQ_LOCK()    ((void *)0xc0a0f588UL)
#define GET_SYS_SHARE()       (*(void *volatile *)0xc0a49fd4UL)
#endif

int init_module(void);

#ifndef NX1_BURST_EXT_TEST_HARNESS
struct nx1_module_stub {
    u8   pad0[0x0c];
    char name[60];
    u8   pad1[0xbc - 0x0c - 60];
    int  (*init)(void);
    u8   pad2[0x138 - 0xbc - 4];
    void (*exit)(void);
    u8   pad3[0x140 - 0x138 - 4];
};
_Static_assert(sizeof(struct nx1_module_stub) == 320U, "struct module must be 320 bytes");

__attribute__((section(".gnu.linkonce.this_module"), used, aligned(4)))
struct nx1_module_stub __this_module = {
    .name = MOD_NAME,
    .init = init_module,
    .exit = (void *)0, /* permanent module */
};

__attribute__((section(".modinfo"), used, aligned(1)))
static const char modinfo_license[]  = "license=GPL";
__attribute__((section(".modinfo"), used, aligned(1)))
static const char modinfo_depends[]  = "depends=";
__attribute__((section(".modinfo"), used, aligned(1)))
static const char modinfo_vermagic[] = "vermagic=3.5.0 preempt mod_unload ARMv7 p2v8 ";
#endif

static struct nx1_mutex     g_ext_mu;
static u64                  g_ext_dmamask = 0xffffffffULL;
static void                *g_ext_cpu[EXT_MAX_CHUNKS];
static volatile u32         g_ext_pa[EXT_MAX_CHUNKS];
static volatile u32         g_mapped_bytes = 0U;
static int                  g_ready          = 0;
static int                  g_open_cnt       = 0;
static int                  g_vma_refs       = 0;
static int                  g_alloc_cnt      = 0;
static int                  g_prealloc_ready = 0;
static struct nx1_mmc_host_ops g_ext_mmc_ops;
static fn_mmc_pre_req_t     g_orig_pre_req  = (fn_mmc_pre_req_t)0;
static fn_mmc_post_req_t    g_orig_post_req = (fn_mmc_post_req_t)0;
static void                *g_mmc_host      = (void *)0;
static u32                  g_stat_zero_flush_hits = 0U;

/* Automatic Burst M=140 Mild-OC state (SYSPLL2 1680 MHz / RCLK 62.22 MHz / ISP 336 MHz) */
static struct nx1_mutex          g_oc_mu;
static struct nx1_delayed_work   g_oc_work;
static struct nx1_delayed_work   g_oc_fault_work;
static struct nx1_notifier_block g_oc_pm_nb;
static struct nx1_miscdev        g_oc_miscdev;
static int                       g_oc_ready         = 0;
static volatile int              g_oc_active        = 0;
static volatile int              g_oc_want          = 0;
static volatile u32              g_oc_trig_mode     = 0U;
static volatile ulong            g_oc_expire_jif    = 0UL;
static volatile int              g_oc_faulted       = 0;
static volatile int              g_oc_pm_suspending = 0;
static int                       g_oc_took_dvfs     = 0;
static int                       g_oc_saved_scen    = (int)ISPDVFS_SCEN_LV4;
/* r117: guarded by g_oc_mu. A failed entry owns only its completed steps. */
static int g_oc_owns_pll;
static u32 g_oc_owned_mux;
static volatile int g_oc_return_pending;
static u32 g_oc_last_m;
static u32 g_oc_saved_pm, g_oc_saved_share;
static int g_oc_share_saved;
static u32                       g_oc_engage_cnt    = 0U;
static volatile u32              g_oc_fault_cnt     = 0U;

static inline u32 cmu_r32(volatile u32 *cmu, u32 off) {
    return cmu[off >> 2];
}

static inline void cmu_w32(volatile u32 *cmu, u32 off, u32 val) {
    cmu[off >> 2] = val;
    __asm__ volatile ("dsb" ::: "memory");
}

static inline u32 pll_get_p(u32 reg) { return (reg >> PLL2553X_P_SHIFT) & PLL2553X_P_MASK; }
static inline u32 pll_get_m(u32 reg) { return (reg >> PLL2553X_M_SHIFT) & PLL2553X_M_MASK; }
static inline u32 pll_get_s(u32 reg) { return (reg >> PLL2553X_S_SHIFT) & PLL2553X_S_MASK; }

static inline u32 pll_with_pms(u32 orig, u32 p, u32 m, u32 s) {
    u32 v = orig & PLL2553X_PMS_KEEP;
    v |= ((p & PLL2553X_P_MASK) << PLL2553X_P_SHIFT);
    v |= ((m & PLL2553X_M_MASK) << PLL2553X_M_SHIFT);
    v |= ((s & PLL2553X_S_MASK) << PLL2553X_S_SHIFT);
    return v;
}

static inline void nx1_udelay(u32 us) {
    __const_udelay((ulong)us * UDELAY_MULT_HZ100);
}

static void init_nx1_dwork(struct nx1_delayed_work *dw, void (*fn)(void *work)) {
    /* #1456 Linux 3.5 INIT_DELAYED_WORK initializes work->data to WORK_STRUCT_NO_CPU (0x200) */
    dw->work.data       = WORK_STRUCT_NO_CPU;
    dw->work.entry.next = &dw->work.entry;
    dw->work.entry.prev = &dw->work.entry;
    dw->work.func       = fn;
    for (u32 i = 0; i < 12U; i++) dw->timer[i] = 0U;
    init_timer_key(dw->timer, (const char *)0, (void *)0);
}

static int scen_blocks_oc(int scen) {
    /* Never allow OC during Movie (5,8,9,20), Playback (15,16,18), WiFi (17,19),
     * DisplayOff (21), or unknown/aux states (22..24). */
    return (scen < 0 || scen > 25 || scen == 5 || scen == 8 || scen == 9 || (scen >= 15 && scen <= 24));
}

static int cap_type_is_burst(ulong cap_type) {
    return (cap_type == NX1_CAP_TYPE_CONTINUOUS ||
            cap_type == NX1_CAP_TYPE_CONTICONTI ||
            cap_type == NX1_CAP_TYPE_BURST);
}

static int oc_cmu_is_isolated(volatile u32 *cmu) {
    u32 c1  = cmu_r32(cmu, CMU_OFF_SYSPLL2_CON1);
    u32 g6  = cmu_r32(cmu, CMU_OFF_GCLKSEL6);
    u32 g7  = cmu_r32(cmu, CMU_OFF_GCLKSEL7);
    u32 g10 = cmu_r32(cmu, CMU_OFF_GCLKSEL10);
    u32 g11 = cmu_r32(cmu, CMU_OFF_GCLKSEL11);
    u32 g12 = cmu_r32(cmu, CMU_OFF_GCLKSEL12);
    u32 g19 = cmu_r32(cmu, CMU_OFF_GCLKSEL19);
    u32 k1  = cmu_r32(cmu, CMU_OFF_CLK_CON1);
    u32 k2  = cmu_r32(cmu, CMU_OFF_CLK_CON2);

    u32 m = pll_get_m(c1);
    if (pll_get_p(c1) != OC_STOCK_P || pll_get_s(c1) != OC_STOCK_S ||
        m < OC_STOCK_M || m > OC_TARGET_M || (c1 & PLL_BIT29_LOCK) == 0U) {
        return 0;
    }
    /* Reject if MBUS, active SD_U1, active CODEC, active DP, or PP/PP_DMA use SYSPLL2 */
    if ((g7 & 7U) == 5U) return 0;
    if ((((g6 >> 4) & 7U) == 5U) && ((k1 & (1U << 1)) != 0U)) return 0;
    if (((g10 & 0xfU) == 9U) && ((k2 & (1U << 13)) != 0U)) return 0;
    if (((g19 & 0xfU) == 7U) && ((k2 & (1U << 3)) != 0U)) return 0;
    if (((g11 >> 4) & 7U) == 5U || (g12 & 7U) == 5U) return 0;
    return 1;
}

/* Bit 0 is an observed idle indication, not a hard real-time guarantee.
 * Never interpret the end of a delay loop as permission to write. */
static int isp_idle(volatile u32 *pmu) {
    return pmu && !(pmu[PMU_OFF_BUSY_CHK >> 2] & 1U);
}

static int wait_enter_idle(volatile u32 *pmu) {
    if (!pmu) return 0;
    for (u32 i=0; i<500U; ++i) {
        if (isp_idle(pmu)) return 1;
        nx1_udelay(50U);
    }
    return isp_idle(pmu);
}

static int oc_wait_isp_idle_blanking(volatile u32 *pmu) {
    if (!pmu) return 0;
    for (u32 i=0; i<360U && isp_idle(pmu); ++i)
        nx1_udelay(50U);
    return wait_enter_idle(pmu);
}

static u32 mux_sel(u32 i, int raised) {
    return i == 2U ? (raised ? DMA_OC_SEL : DMA_STOCK_SEL)
                   : (raised ? ISP_OC_SEL : ISP_STOCK_SEL);
}

static int oc_selectors_match(volatile u32 *cmu, int raised) {
    if ((cmu_r32(cmu,CMU_OFF_GCLKSEL11)&255U) != ISP_STOCK_SEL ||
        (cmu_r32(cmu,CMU_OFF_GCLKSEL12)&255U) != DMA_STOCK_SEL) return 0;
    for (u32 i=0; i<5U; ++i)
        if ((cmu_r32(cmu,CMU_OFF_GCLKSEL13+i*4U)&255U) != mux_sel(i,raised)) return 0;
    return 1;
}

static int oc_state_ok(volatile u32 *cmu, void *isp, u32 m, int raised) {
    return cmu && isp && !g_oc_pm_suspending && !g_oc_faulted &&
        !*(volatile u32 *)((u8 *)isp+ISPDVFS_USE_OFF) &&
        !scen_blocks_oc((int)*(volatile u32 *)((u8 *)isp+ISPDVFS_CUR_SET_OFF)) &&
        oc_cmu_is_isolated(cmu) && pll_get_m(cmu_r32(cmu,CMU_OFF_SYSPLL2_CON1))==m &&
        oc_selectors_match(cmu,raised);
}

/* Preserve unrelated bits. If a different owner has selected a new clock,
 * relinquish that selector without writing our cached initial value. */
static int oc_restore_backend(volatile u32 *cmu, volatile u32 *pmu) {
    if (!g_oc_owned_mux) return 1;
    if (!oc_wait_isp_idle_blanking(pmu)) return 0;
    for (u32 i=0; i<5U; ++i) {
        if (!(g_oc_owned_mux & (1U<<i))) continue;
        u32 off=CMU_OFF_GCLKSEL13+i*4U;
        u32 old=cmu_r32(cmu,off);
        if ((old&255U)==mux_sel(i,1)) {
            if (!isp_idle(pmu)) return 0;
            cmu_w32(cmu,off,(old & ~255U) | mux_sel(i,0));
            if ((cmu_r32(cmu,off)&255U)!=mux_sel(i,0)) return 0;
        }
        g_oc_owned_mux &= ~(1U<<i);
    }
    nx1_udelay(500U);
    return 1;
}

static int oc_enter_backend(volatile u32 *cmu, volatile u32 *pmu, void *isp) {
    if (!oc_wait_isp_idle_blanking(pmu) || !oc_state_ok(cmu,isp,OC_TARGET_M,0)) return 0;
    for (int i=4; i>=0; --i) {
        u32 off=CMU_OFF_GCLKSEL13+(u32)i*4U;
        u32 old=cmu_r32(cmu,off);
        if ((old&255U)!=mux_sel(i,0) || !isp_idle(pmu)) return 0;
        cmu_w32(cmu,off,(old & ~255U) | mux_sel(i,1));
        g_oc_owned_mux |= 1U<<i;
    }
    nx1_udelay(500U);
    return oc_state_ok(cmu,isp,OC_TARGET_M,1);
}

/* Even a selector with an unexpected divider may still source SYSPLL2.
 * Re-check after the host claim and at every step, in either direction. */
static int oc_backend_detached(volatile u32 *cmu) {
    for (u32 i=0; i<5U; ++i) {
        u32 sel=cmu_r32(cmu,CMU_OFF_GCLKSEL13+i*4U);
        if (((sel >> (i==2U ? 0U : 4U))&7U)==5U) return 0;
    }
    return 1;
}

static int oc_step_syspll2_m_locked(volatile u32 *cmu, u32 target_m) {
    if (target_m < OC_STOCK_M || target_m > OC_TARGET_M) return -1;
    u32 rd = cmu_r32(cmu, CMU_OFF_SYSPLL2_CON1);
    u32 cur = pll_get_m(rd);
    if (pll_get_p(rd) != OC_STOCK_P || pll_get_s(rd) != OC_STOCK_S ||
        cur < OC_STOCK_M || cur > OC_TARGET_M) {
        return -1;
    }
    if (target_m==OC_TARGET_M && cur!=OC_STOCK_M) return -1;
    if (cur == target_m) return (rd & PLL_BIT29_LOCK) ? 0 : -1;
    if (target_m==OC_STOCK_M && (!g_oc_owns_pll || cur!=g_oc_last_m)) return -1;

    void *mmc = g_mmc_host;
    /* Never queue behind an outstanding card transaction on the S2 path. */
    if (!mmc || !mmc_try_claim_host(mmc)) return ERR_EBUSY;

    int rc = 0;
    int dir = (target_m > cur) ? 1 : -1;
    while (cur != target_m) {
        u32 next_m = (u32)((int)cur + dir);
        u32 cur_reg = cmu_r32(cmu, CMU_OFF_SYSPLL2_CON1);
        if (!oc_cmu_is_isolated(cmu) || !oc_backend_detached(cmu) || pll_get_m(cur_reg)!=cur ||
            (dir>0 && (g_oc_pm_suspending || g_oc_faulted))) {
            rc=-1;
            break;
        }
        g_oc_owns_pll=1;
        g_oc_last_m=next_m;
        cmu_w32(cmu, CMU_OFF_SYSPLL2_CON1,
                pll_with_pms(cur_reg, OC_STOCK_P, next_m, OC_STOCK_S));
        nx1_udelay(OC_STEP_UDELAY_US);

        int locked = 0;
        for (u32 tries = 0; tries < 40U; tries++) {
            u32 v = cmu_r32(cmu, CMU_OFF_SYSPLL2_CON1);
            if (pll_get_p(v)==OC_STOCK_P && pll_get_s(v)==OC_STOCK_S &&
                pll_get_m(v) == next_m && (v & PLL_BIT29_LOCK) != 0U) {
                locked = 1;
                break;
            }
            nx1_udelay(500U);
        }
        if (!locked) {
            rc = -1;
            break;
        }
        cur = next_m;
    }

    if (mmc) mmc_release_host(mmc);
    return rc;
}

static void oc_retry_later(void) {
    if (!g_oc_pm_suspending)
        schedule_delayed_work(&g_oc_work,msecs_to_jiffies(OC_MONITOR_MS));
}

/* Success means no resources remain under our control. A busy ISP or host
 * leaves a visible pending transaction, serviced by the regular monitor. */
static int oc_disengage_locked(const char *reason) {
    g_oc_active=0;
    g_oc_want=0;
    g_oc_trig_mode=0U;
    if (!g_oc_owned_mux && !g_oc_owns_pll && !g_oc_took_dvfs) {
        g_oc_return_pending=0;
        return 1;
    }
    volatile u32 *cmu=GET_CMU_BASE();
    volatile u32 *pmu=GET_PMU_BASE();
    void *ispdvfs=GET_ISPDVFS();
    void *isp_lock=GET_ISPFREQ_LOCK();
    int repeated=g_oc_return_pending;
    g_oc_return_pending=1;
    if (repeated && g_oc_owned_mux && !isp_idle(pmu)) goto retry;
    if (!cmu || !isp_lock) goto retry;
    if (g_oc_owned_mux) {
        mutex_lock(isp_lock);
        int ok=oc_restore_backend(cmu,pmu);
        mutex_unlock(isp_lock);
        if (!ok) goto retry;
    }
    if (g_oc_owns_pll) {
        if (!oc_cmu_is_isolated(cmu) ||
            oc_step_syspll2_m_locked(cmu,OC_STOCK_M)!=0 ||
            pll_get_m(cmu_r32(cmu,CMU_OFF_SYSPLL2_CON1))!=OC_STOCK_M) goto retry;
        g_oc_owns_pll=0;
    }
    if (g_oc_took_dvfs) {
        if (!ispdvfs) goto retry;
        mutex_lock(isp_lock);
        void *ss=GET_SYS_SHARE();
        if (g_oc_share_saved && ss) {
            volatile u32 *pm=(volatile u32 *)((u8 *)ss+SYS_SHARE_A9_PM_OFF);
            volatile u32 *use=(volatile u32 *)((u8 *)ss+SYS_SHARE_ISP_DVFS_OFF);
            if (*pm==0xffffffffU) *pm=g_oc_saved_pm;
            if (!*use) *use=g_oc_saved_share;
        }
        g_oc_share_saved=0;
        g_oc_took_dvfs=0;
        if (*(volatile u32 *)((u8 *)ispdvfs+ISPDVFS_USE_OFF)) {
            mutex_unlock(isp_lock); /* stock has already resumed policy */
            goto released;
        }
        int latest = (int)(*(volatile u32 *)((u8 *)ispdvfs + ISPDVFS_CUR_SET_OFF));
        int restore_scen = latest;
        if (restore_scen < 0 || restore_scen > (int)ISPDVFS_SCEN_INIT ||
            (restore_scen >= 10 && restore_scen <= 14) ||
            restore_scen == (int)ISPDVFS_SCEN_INIT) {
            restore_scen = g_oc_saved_scen;
        }
        if (restore_scen < 0 || restore_scen > (int)ISPDVFS_SCEN_INIT ||
            (restore_scen >= 10 && restore_scen <= 14) ||
            restore_scen == (int)ISPDVFS_SCEN_INIT) {
            restore_scen = (int)ISPDVFS_SCEN_LV4;
        }
        /* DVFS was parked at INIT (25) during acquisition:
         * reset cur_set=INIT before calling drime5_isp_dvfs_set(restore_scen) so
         * _drime5_isp_dvfs_set does not early-exit when cur_set was updated while use==0. */
        *(volatile u32 *)((u8 *)ispdvfs + ISPDVFS_CUR_SET_OFF) = ISPDVFS_SCEN_INIT;
        *(volatile u32 *)((u8 *)ispdvfs + ISPDVFS_USE_OFF)     = 1U;
        mutex_unlock(isp_lock);
        if (drime5_isp_dvfs_set(restore_scen)!=0 ||
            *(volatile u32 *)((u8 *)ispdvfs+ISPDVFS_CUR_SET_OFF)==ISPDVFS_SCEN_INIT) {
            g_oc_faulted=1;
            g_oc_fault_cnt++;
            printk("nx1_burst_ext: DVFS resume unconfirmed, OC disabled\n");
        }
    }
released:
    g_oc_return_pending=0;
    if (g_oc_engage_cnt<=5U)
        printk("nx1_burst_ext: OC released (%s)\n",reason);
    return 1;
retry:
    oc_retry_later();
    return 0;
}

/* Synchronous pre-capture engage: called ONLY from mm_camera_capture_still
 * BEFORE real_mm_camera_capture_still() starts A7 burst capture (while ISP
 * is idle in LiveView/S1 and SD is idle). NEVER called mid-burst! */
static int oc_engage_locked(u32 cap_type) {
    if (!cap_type_is_burst((ulong)cap_type)) return 0;
    if (g_oc_faulted || g_oc_pm_suspending || g_oc_return_pending) return 0;
    if (g_oc_active) {
        if (!oc_state_ok(GET_CMU_BASE(),GET_ISPDVFS(),OC_TARGET_M,1)) {
            oc_disengage_locked("recheck");
            return 0;
        }
        g_oc_expire_jif = jiffies + msecs_to_jiffies(OC_IDLE_TIMEOUT_MS);
        g_oc_want = 1;
        return 1;
    }

    volatile u32 *cmu = GET_CMU_BASE();
    volatile u32 *pmu = GET_PMU_BASE();
    void *ispdvfs     = GET_ISPDVFS();
    void *isp_lock    = GET_ISPFREQ_LOCK();
    if (!cmu || !ispdvfs || !isp_lock || !pmu ||
        pll_get_m(cmu_r32(cmu,CMU_OFF_SYSPLL2_CON1))!=OC_STOCK_M) return 0;

    mutex_lock(isp_lock);
    u32 dvfs_use = *(volatile u32 *)((u8 *)ispdvfs + ISPDVFS_USE_OFF);
    int cur_scen = (int)(*(volatile u32 *)((u8 *)ispdvfs + ISPDVFS_CUR_SET_OFF));
    mutex_unlock(isp_lock);

    if (scen_blocks_oc(cur_scen) || dvfs_use>1U || !wait_enter_idle(pmu)) {
        return 0;
    }

    if (dvfs_use != 0U) {
        /* Promote cleanly via Samsung drime5_isp_dvfs_set(INIT) BEFORE A7 capture starts,
         * matching isp_dvfs_use_store("0"): guarantees L0 stock voltage + PP=0x60 isolation
         * and prevents ST_1 (pp=0x56 on SYSPLL2) from ever being programmed mid-burst. */
        if (drime5_isp_dvfs_set((int)ISPDVFS_SCEN_INIT) != 0) {
            return 0;
        }
        mutex_lock(isp_lock);
        u32 post_scen = *(volatile u32 *)((u8 *)ispdvfs + ISPDVFS_CUR_SET_OFF);
        if (post_scen != ISPDVFS_SCEN_INIT) {
            mutex_unlock(isp_lock);
            return 0; /* CMDQ timed out -> abort cleanly, stay 100% stock */
        }
        *(volatile u32 *)((u8 *)ispdvfs + ISPDVFS_USE_OFF) = 0U;
        void *ss = GET_SYS_SHARE();
        if (ss) {
            g_oc_saved_share=*(volatile u32 *)((u8 *)ss+SYS_SHARE_ISP_DVFS_OFF);
            g_oc_saved_pm=*(volatile u32 *)((u8 *)ss+SYS_SHARE_A9_PM_OFF);
            g_oc_share_saved=1;
            *(volatile u32 *)((u8 *)ss + SYS_SHARE_ISP_DVFS_OFF) = 0U;
            *(volatile u32 *)((u8 *)ss + SYS_SHARE_A9_PM_OFF)    = 0xffffffffU;
        }
        g_oc_took_dvfs  = 1;
        g_oc_saved_scen = cur_scen;
        mutex_unlock(isp_lock);
    }

    /* Pre-flight CMU isolation + confirm all 7 ISP clocks are at stock 300 MHz (L0) */
    mutex_lock(isp_lock);
    int cmu_ok = oc_state_ok(cmu,ispdvfs,OC_STOCK_M,0);
    mutex_unlock(isp_lock);
    if (!cmu_ok) {
        oc_disengage_locked("preflight");
        return 0;
    }

    /* Step 1: Smooth micro-step SYSPLL2 117 -> 140 under mmc_try_claim_host */
    int pll_rc = oc_step_syspll2_m_locked(cmu, OC_TARGET_M);
    if (pll_rc==ERR_EBUSY) {
        oc_disengage_locked("host_busy");
        return 0;
    }
    if (pll_rc != 0) {
        g_oc_faulted = 1;
        g_oc_fault_cnt++;
        oc_disengage_locked("pll_fail");
        return 0;
    }

    /* Step 2: Switch ISP backend (IPC_A/B/DMA, EP_A/B) onto SYSPLL2/5 = 336 MHz at VSYNC blanking */
    mutex_lock(isp_lock);
    int isp_rc = !oc_enter_backend(cmu, pmu, ispdvfs);
    mutex_unlock(isp_lock);
    if (isp_rc != 0) {
        oc_disengage_locked("isp_mismatch");
        return 0;
    }

    g_oc_active     = 1;
    g_oc_want       = 1;
    g_oc_trig_mode  = cap_type;
    g_oc_expire_jif = jiffies + msecs_to_jiffies(OC_IDLE_TIMEOUT_MS);
    g_oc_engage_cnt++;
    __asm__ volatile ("dsb" ::: "memory");

    ulong delay = msecs_to_jiffies(OC_MONITOR_MS);
    if (delay == 0UL) delay = 1UL;
    schedule_delayed_work(&g_oc_work, delay);

    if (g_oc_engage_cnt <= 5U) {
        printk("nx1_burst_ext: burst OC engaged M=140 pre-capture (SYSPLL2=1680 RCLK=62.22 ISP=336 MHz cap=%u)\n",
               cap_type);
    }
    return 1;
}

/* Monitor & idle-disengage worker ONLY — NEVER engages OC mid-burst! */
static void oc_work_fn(void *work) {
    (void)work;
    mutex_lock(&g_oc_mu);

    if (g_oc_return_pending) {
        oc_disengage_locked("deferred");
        mutex_unlock(&g_oc_mu);
        return;
    }
    if (!g_oc_active) {
        mutex_unlock(&g_oc_mu);
        return;
    }
    if (g_oc_faulted) {
        oc_disengage_locked("uhs2_fault");
        mutex_unlock(&g_oc_mu);
        return;
    }
    if (g_oc_pm_suspending || !g_oc_want) {
        oc_disengage_locked("released");
        mutex_unlock(&g_oc_mu);
        return;
    }
    if ((long)(jiffies - g_oc_expire_jif) >= 0L) {
        oc_disengage_locked("idle_timeout");
        mutex_unlock(&g_oc_mu);
        return;
    }

    /* Active watchdog: revert cleanly if camera left still/burst mode or CMU drifted */
    int healthy=oc_state_ok(GET_CMU_BASE(),GET_ISPDVFS(),OC_TARGET_M,1);
    if (!healthy) {
        oc_disengage_locked("mode_exit");
        mutex_unlock(&g_oc_mu);
        return;
    }

    ulong delay = msecs_to_jiffies(OC_MONITOR_MS);
    if (delay == 0UL) delay = 1UL;
    schedule_delayed_work(&g_oc_work, delay);
    mutex_unlock(&g_oc_mu);
}

static void oc_fault_work_fn(void *work) {
    (void)work;
    mutex_lock(&g_oc_mu);
    if (g_oc_faulted) {
        oc_disengage_locked("uhs2_fault_urgent");
    } else if (!g_oc_want || g_oc_pm_suspending) {
        oc_disengage_locked("release_urgent");
    }
    mutex_unlock(&g_oc_mu);
}

static int oc_pm_notify(struct nx1_notifier_block *nb, ulong action, void *data) {
    (void)nb;
    (void)data;
    if (action == PM_HIBERNATION_PREPARE || action == PM_SUSPEND_PREPARE) {
        g_oc_pm_suspending = 1;
        g_oc_want = 0;
        __asm__ volatile ("dsb" ::: "memory");
        cancel_delayed_work_sync(&g_oc_work);
        cancel_delayed_work_sync(&g_oc_fault_work);
        mutex_lock(&g_oc_mu);
        if (!oc_disengage_locked("pm_prepare")) {
            g_oc_pm_suspending=0;
            oc_retry_later();
            mutex_unlock(&g_oc_mu);
            return NOTIFY_BAD;
        }
        mutex_unlock(&g_oc_mu);
    } else if (action == PM_POST_HIBERNATION || action == PM_POST_SUSPEND) {
        mutex_lock(&g_oc_mu);
        g_oc_pm_suspending = 0;
        g_oc_faulted       = 0; /* re-allow OC cleanly on resume / card swap */
        mutex_unlock(&g_oc_mu);
    }
    return NOTIFY_OK;
}

static int oc_open(void *inode, void *filp) {
    (void)inode;
    (void)filp;
    return g_oc_ready ? 0 : ERR_ENODEV;
}

static int oc_release(void *inode, void *filp) {
    (void)inode;
    (void)filp;
    return 0;
}

static long oc_ioctl(void *filp, u32 cmd, ulong arg) {
    (void)filp;
    if (!g_oc_ready) return (long)ERR_ENODEV;

    if (cmd == NX1_OC_IOC_ENGAGE_SYNC) {
        if (!cap_type_is_burst(arg)) {
            mutex_lock(&g_oc_mu);
            if (!g_oc_pm_suspending) oc_disengage_locked("non_burst");
            mutex_unlock(&g_oc_mu);
            return 0;
        }
        if (g_oc_faulted || g_oc_pm_suspending) {
            return 0;
        }
        mutex_lock(&g_oc_mu);
        (void)oc_engage_locked((u32)arg);
        mutex_unlock(&g_oc_mu);
        return 0;
    }

    if (cmd == NX1_OC_IOC_KEEPALIVE) {
        if (g_oc_active && !g_oc_faulted && !g_oc_pm_suspending) {
            g_oc_expire_jif = jiffies + msecs_to_jiffies(OC_IDLE_TIMEOUT_MS);
            __asm__ volatile ("dsb" ::: "memory");
        }
        return 0;
    }

    if (cmd == NX1_OC_IOC_RELEASE) {
        g_oc_want = 0;
        __asm__ volatile ("dsb" ::: "memory");
        if (g_oc_active) {
            schedule_delayed_work(&g_oc_fault_work, 0UL);
        }
        return 0;
    }

    if (cmd == NX1_OC_IOC_STATUS) {
        volatile u32 *cmu = GET_CMU_BASE();
        u32 cur_m = cmu ? pll_get_m(cmu_r32(cmu, CMU_OFF_SYSPLL2_CON1)) : 0U;
        u32 st = 0U;
        if (g_oc_return_pending) st |= 8U;
        if (g_oc_active)    st |= 1U;
        if (g_oc_faulted)   st |= 2U;
        if (g_oc_took_dvfs) st |= 4U;
        st |= ((cur_m & 0xffU) << 8);
        st |= ((g_oc_engage_cnt & 0xffU) << 16);
        st |= ((g_oc_fault_cnt & 0xffU) << 24);
        return (long)st;
    }

    return (long)ERR_ENOTTY;
}

static const struct nx1_fops g_oc_fops = {
#ifndef NX1_BURST_EXT_TEST_HARNESS
    .owner          = &__this_module,
#else
    .owner          = (void *)0,
#endif
    .unlocked_ioctl = oc_ioctl,
    .open           = oc_open,
    .release        = oc_release,
};

static struct nx1_miscdev g_oc_miscdev = {
    .minor = MISC_DYNAMIC_MINOR,
    .name  = OC_DEV_NAME,
    .fops  = &g_oc_fops,
    .mode  = 0600,
};

static void ext_mmc_post_req(void *mmc, void *mrq, int err) {
    if (g_oc_active && !g_oc_faulted && mrq) {
        int cmd_err = 0;
        int data_err = 0;
        void *cmd  = *(void *volatile *)((u8 *)mrq + MRQ_CMD_OFF);
        void *data = *(void *volatile *)((u8 *)mrq + MRQ_DATA_OFF);
        if (cmd)  cmd_err  = *(volatile int *)((u8 *)cmd + CMD_ERROR_OFF);
        if (data) data_err = *(volatile int *)((u8 *)data + DATA_ERROR_OFF);
        if (err != 0 || cmd_err != 0 || data_err != 0) {
            g_oc_faulted = 1;
            g_oc_want    = 0;
            g_oc_fault_cnt++;
            __asm__ volatile ("dsb" ::: "memory");
            printk("nx1_burst_ext: UHS-II err during OC (err=%d cmd=%d data=%d) -> auto-fallback to stock\n",
                   err, cmd_err, data_err);
            schedule_delayed_work(&g_oc_fault_work, 0UL);
        }
    }
    if (g_orig_post_req) {
        g_orig_post_req(mmc, mrq, err);
    }
}

static inline u8 *phys_to_page_ptr(u32 phys) {
    ulong pfn_off = ((ulong)phys - __pv_phys_offset) >> PAGE_SHIFT;
    return mem_map + (pfn_off << 5);
}

static inline void get_page_atomic(u8 *page) {
    u32 flags = *(volatile u32 *)(page + PAGE_FLAGS_OFF);
    if (flags & PG_TAIL_BIT) {
        if (__get_page_tail(page)) return;
    }
    volatile u32 *cnt = (volatile u32 *)(page + PAGE_COUNT_OFF);
    u32 val, tmp;
    __asm__ volatile (
        "1: ldrex %0, [%2]\n"
        "   add   %0, %0, #1\n"
        "   strex %1, %0, [%2]\n"
        "   teq   %1, #0\n"
        "   bne   1b\n"
        : "=&r"(val), "=&r"(tmp)
        : "r"(cnt)
        : "cc", "memory"
    );
}

static int chunk_all_pages_idle(u32 pa) {
    u8 *pg = phys_to_page_ptr(pa);
    for (u32 i = 0; i < CHUNK_PAGES; i++) {
        int c = *(volatile int *)(pg + (i << 5) + PAGE_COUNT_OFF);
        if (c != 1) return 0;
    }
    return 1;
}

/* Verify that EVERY scatterlist segment in mrq->data->sg[0..sg_len-1] lies
 * strictly inside noncached /dev/blk_burst OR one of our active noncached
 * /dev/nx1_burst_ext CMA chunks. Runs lock-free inside mmc_start_req(). */
static int sg_all_in_noncached_burst(void *mmc, void *data) {
    void *be = *(void *volatile *)((u8 *)mmc + MMC_BURST_OFF);
    u32 be_start = 0U, be_end = 0U;
    if (be) {
        be_start = *(volatile u32 *)((u8 *)be + BURST_ENT_START_OFF);
        be_end   = *(volatile u32 *)((u8 *)be + BURST_ENT_END_OFF);
    }

    __asm__ volatile ("dmb" ::: "memory");
    int ext_mapped = (*(volatile int *)&g_vma_refs > 0);
    u32 epa[EXT_MAX_CHUNKS];
    for (u32 k = 0; k < EXT_MAX_CHUNKS; k++) {
        epa[k] = ext_mapped ? g_ext_pa[k] : 0U;
    }

    u32 sg_len = *(volatile u32 *)((u8 *)data + DATA_SGLEN_OFF);
    u8 *sg     = *(u8 *volatile *)((u8 *)data + DATA_SG_OFF);
    if (!sg || sg_len == 0U || sg_len > MAX_SG_SCAN) return 0;

    ulong mem_base  = (ulong)mem_map;
    u64   phys_base = (u64)__pv_phys_offset;

    for (u32 i = 0; i < sg_len; i++) {
        ulong pl  = *(volatile ulong *)(sg + SG_LINK_OFF);
        u32   off = *(volatile u32   *)(sg + SG_OFFSET_OFF);
        u32   len = *(volatile u32   *)(sg + SG_LEN_OFF);
        if ((pl & SG_CHAIN_BIT) != 0UL || len == 0U) return 0;

        ulong pg = pl & ~3UL;
        if (pg < mem_base || ((pg - mem_base) & (PAGE_STRUCT_SIZE - 1UL)) != 0UL) return 0;

        ulong pfn_off = (pg - mem_base) >> 5;
        u64   pa      = phys_base + ((u64)pfn_off << PAGE_SHIFT) + (u64)off;
        u64   end     = pa + (u64)len;
        if (end < pa) return 0;

        int ok = 0;
        if (be_end > be_start && pa >= (u64)be_start && end <= (u64)be_end) {
            ok = 1;
        } else {
            for (u32 k = 0; k < EXT_MAX_CHUNKS; k++) {
                if (epa[k] != 0U && pa >= (u64)epa[k] && end <= (u64)epa[k] + (u64)CHUNK_4M) {
                    ok = 1;
                    break;
                }
            }
        }
        if (!ok) return 0;

        if (i + 1U < sg_len) {
            if ((pl & SG_END_BIT) != 0UL) return 0;
            u8 *nxt = sg + SG_STRIDE;
            ulong nlink = *(volatile ulong *)(nxt + SG_LINK_OFF);
            if (nlink & SG_CHAIN_BIT) {
                nxt = (u8 *)(nlink & ~3UL);
                if (!nxt) return 0;
            }
            sg = nxt;
        }
    }
    return 1;
}

static void ext_mmc_pre_req(void *mmc, void *mrq, int is_first_req) {
    if (mmc && mrq) {
        u32 caps2 = *(volatile u32 *)((u8 *)mmc + MMC_CAPS2_OFF);
        void *data = *(void *volatile *)((u8 *)mrq + MRQ_DATA_OFF);
        if ((caps2 & MMC_CAP2_BURST) != 0U && data) {
            /* ALWAYS validate every scatterlist segment regardless of stock
             * mmc_burst_pre_req's incoming data->is_burst value: stock only
             * checks sg[0] + total_bytes and can falsely set is_burst=1 when
             * sg[0] is in blk_burst and sg[1+] is a cached page! */
            u32 was_burst = *(volatile u32 *)((u8 *)data + DATA_IS_BURST_OFF);
            if (sg_all_in_noncached_burst(mmc, data)) {
                __asm__ volatile ("dsb" ::: "memory");
                *(volatile u32 *)((u8 *)data + DATA_IS_BURST_OFF) = 1U;
                if (was_burst == 0U) {
                    u32 hits = ++g_stat_zero_flush_hits;
                    if (hits == 1U) {
                        printk("nx1_burst_ext: first zero-flush sg hit (sg_len=%u)\n",
                               *(volatile u32 *)((u8 *)data + DATA_SGLEN_OFF));
                    }
                }
            } else if (was_burst != 0U) {
                *(volatile u32 *)((u8 *)data + DATA_IS_BURST_OFF) = 0U;
                __asm__ volatile ("dsb" ::: "memory");
            }
        }
    }
    if (g_orig_pre_req) {
        g_orig_pre_req(mmc, mrq, is_first_req);
    }
}

static struct nx1_miscdev g_ext_miscdev;

/* Try to return all allocated 4 MiB chunks to CMA when vma_refs == 0.
 * Caller holds g_ext_mu. Leaves any chunk with page_count != 1 safely pinned.
 * Clears g_ext_pa[k] + dmb BEFORE arm_dma_ops.free() so a re-allocated cached
 * CMA page can NEVER be mistaken for a noncached burst page. */
static void try_free_pool_locked(void) {
    if (g_vma_refs != 0 || g_alloc_cnt == 0) return;
    void *dev = g_ext_miscdev.this_device;
    struct nx1_dma_attrs attrs = { .flags = DMA_ATTRS_BURST };
    int remaining = 0;

    g_prealloc_ready = 0;
    g_mapped_bytes   = 0U;
    for (u32 k = 0; k < EXT_MAX_CHUNKS; k++) {
        if (!g_ext_cpu[k]) continue;
        u32 pa = g_ext_pa[k];
        if (!chunk_all_pages_idle(pa)) {
            printk("nx1_burst_ext: deferring free of chunk %u (page busy)\n", k);
            remaining++;
            continue;
        }
        void *cpu = g_ext_cpu[k];
        g_ext_pa[k]  = 0U;
        g_ext_cpu[k] = (void *)0;
        __asm__ volatile ("dmb" ::: "memory");
        arm_dma_ops.free(dev, CHUNK_4M, cpu, pa, &attrs);
    }
    g_alloc_cnt = remaining;
}

static void ext_vm_open(void *vma) {
    (void)vma;
    mutex_lock(&g_ext_mu);
    g_vma_refs++;
    mutex_unlock(&g_ext_mu);
}

static void ext_vm_close(void *vma) {
    (void)vma;
    mutex_lock(&g_ext_mu);
    if (g_vma_refs > 0) g_vma_refs--;
    if (g_vma_refs == 0) try_free_pool_locked();
    mutex_unlock(&g_ext_mu);
}

static int ext_vm_fault(void *vma, void *vmf) {
    ulong mapped_bytes = (ulong)(*(volatile u32 *)&g_mapped_bytes);
    if (mapped_bytes < (EXT_MIN_CHUNKS * CHUNK_4M) || mapped_bytes > EXT_MAX_BYTES)
        return VM_FAULT_SIGBUS;

    ulong vma_start = *(volatile ulong *)((u8 *)vma + VMA_START_OFF);
    ulong vma_pgoff = *(volatile ulong *)((u8 *)vma + VMA_PGOFF_OFF);
    ulong vaddr     = *(volatile ulong *)((u8 *)vmf + VMF_VADDR_OFF);
    if (vaddr < vma_start || vma_pgoff >= (mapped_bytes >> PAGE_SHIFT))
        return VM_FAULT_SIGBUS;

    ulong rel = vaddr - vma_start;
    ulong base_off = vma_pgoff << PAGE_SHIFT;
    if (rel >= mapped_bytes || base_off >= mapped_bytes || rel >= mapped_bytes - base_off)
        return VM_FAULT_SIGBUS;
    ulong off = rel + base_off;

    u32 slot = (u32)(off >> CHUNK_SHIFT);
    if (slot >= EXT_MAX_CHUNKS) return VM_FAULT_SIGBUS;
    u32 slot_off = (u32)(off & (CHUNK_4M - 1U));
    u32 base_pa  = *(volatile u32 *)&g_ext_pa[slot];
    if (base_pa == 0U) return VM_FAULT_SIGBUS;

    u8 *page = phys_to_page_ptr(base_pa + slot_off);
    get_page_atomic(page);
    *(void **)((u8 *)vmf + VMF_PAGE_OFF) = (void *)page;
    return 0;
}

static const struct nx1_vm_ops g_ext_vm_ops = {
    .open  = ext_vm_open,
    .close = ext_vm_close,
    .fault = ext_vm_fault,
};

/* Non-static read-only VMA -> physical-address resolver called by nx1_exfat_fast.ko
 * (resolved via kallsyms_lookup_name("nx1_burst_ext:nx1_burst_ext_resolve_vma"))
 * strictly while caller holds down_read(&mm->mmap_sem). Because ext_vm_close()
 * only executes under down_write(&mm->mmap_sem), an active VMA matching
 * &g_ext_vm_ops guarantees g_vma_refs >= 1 and g_ext_pa[slot] stays pinned
 * while caller increments every page's _count before calling up_read().
 * Returns 1 ONLY when [uaddr, uaddr+ulen) lies strictly within a single active
 * noncached 4 MiB CMA chunk of /dev/nx1_burst_ext. */
int nx1_burst_ext_resolve_vma(void *vma, ulong uaddr, ulong ulen, u32 *out_pa) {
    if (!vma || !out_pa || ulen == 0UL || ulen > CHUNK_4M ||
        (uaddr & 4095UL) != 0UL || (ulen & 4095UL) != 0UL)
        return 0;

    void *vops = *(void *volatile *)((u8 *)vma + VMA_OPS_OFF);
    if (vops != (void *)&g_ext_vm_ops)
        return 0;

    u32 vflags = *(volatile u32 *)((u8 *)vma + VMA_FLAGS_OFF);
    if ((vflags & (VM_READ | VM_SHARED)) != (VM_READ | VM_SHARED))
        return 0;

    ulong vma_start = *(volatile ulong *)((u8 *)vma + VMA_START_OFF);
    ulong vma_end   = *(volatile ulong *)((u8 *)vma + VMA_END_OFF);
    ulong vma_pgoff = *(volatile ulong *)((u8 *)vma + VMA_PGOFF_OFF);
    if (uaddr < vma_start || uaddr + ulen <= uaddr || uaddr + ulen > vma_end)
        return 0;

    __asm__ volatile ("dmb" ::: "memory");
    if (*(volatile int *)&g_vma_refs <= 0)
        return 0;
    ulong mapped_bytes = (ulong)(*(volatile u32 *)&g_mapped_bytes);
    if (mapped_bytes < (EXT_MIN_CHUNKS * CHUNK_4M) || mapped_bytes > EXT_MAX_BYTES)
        return 0;
    if (vma_pgoff >= (mapped_bytes >> PAGE_SHIFT))
        return 0;

    ulong rel      = uaddr - vma_start;
    ulong base_off = vma_pgoff << PAGE_SHIFT;
    if (rel >= mapped_bytes || base_off >= mapped_bytes || rel > mapped_bytes - base_off)
        return 0;
    ulong off = rel + base_off;
    if (ulen > mapped_bytes - off)
        return 0;

    u32 slot     = (u32)(off >> CHUNK_SHIFT);
    u32 end_slot = (u32)((off + ulen - 1UL) >> CHUNK_SHIFT);
    if (slot != end_slot || slot >= EXT_MAX_CHUNKS)
        return 0;

    u32 base_pa = g_ext_pa[slot];
    if (base_pa == 0U || (base_pa & 4095U) != 0U ||
        base_pa < (u32)__pv_phys_offset || base_pa + CHUNK_4M <= base_pa)
        return 0;

    *out_pa = base_pa + (u32)(off & (CHUNK_4M - 1UL));
    return 1;
}

static int ext_open(void *inode, void *filp) {
    (void)inode;
    (void)filp;
    mutex_lock(&g_ext_mu);
    if (!g_ready) {
        mutex_unlock(&g_ext_mu);
        return ERR_ENODEV;
    }
    if (g_vma_refs == 0 && g_open_cnt == 0 && g_alloc_cnt > 0) {
        try_free_pool_locked(); /* self-heal any previously deferred chunk */
    }
    if (g_open_cnt != 0 || g_vma_refs != 0 || g_alloc_cnt != 0) {
        mutex_unlock(&g_ext_mu);
        return ERR_EBUSY;
    }
    g_prealloc_ready = 0;
    g_open_cnt = 1;
    mutex_unlock(&g_ext_mu);
    return 0;
}

static int ext_release(void *inode, void *filp) {
    (void)inode;
    (void)filp;
    mutex_lock(&g_ext_mu);
    if (g_open_cnt > 0) g_open_cnt--;
    if (g_vma_refs == 0) try_free_pool_locked();
    mutex_unlock(&g_ext_mu);
    return 0;
}

/* Allocate [min_chunks .. max_chunks] x 4 MiB noncached CMA chunks under g_ext_mu.
 * When min_chunks < max_chunks (NX1_EXT_IOC_ALLOC) and chunk k >= min_chunks fails,
 * keeps the `got` chunks already allocated (zero rollback + zero double allocation!). */
static int alloc_pool_locked(u32 min_chunks, u32 max_chunks) {
    void *dev = g_ext_miscdev.this_device;
    if (!dev || !arm_dma_ops.alloc || !arm_dma_ops.free) {
        return ERR_ENODEV;
    }

    struct nx1_dma_attrs attrs = { .flags = DMA_ATTRS_BURST };
    void *tmp_cpu[EXT_MAX_CHUNKS];
    u32   tmp_pa[EXT_MAX_CHUNKS];
    u32   got = 0;
    for (u32 k = 0; k < max_chunks; k++) {
        u32 pa = 0U;
        void *cpu = arm_dma_ops.alloc(dev, CHUNK_4M, &pa, GFP_KERNEL, &attrs);
        if (!cpu || pa == 0U || pa < (u32)__pv_phys_offset ||
            ((pa & (4096U - 1U)) != 0U) || (pa + CHUNK_4M < pa)) {
            if (cpu) arm_dma_ops.free(dev, CHUNK_4M, cpu, pa, &attrs);
            if (got >= min_chunks) {
                break; /* keep [0..got-1] without rolling back & re-allocating! */
            }
            for (u32 j = 0; j < got; j++) {
                arm_dma_ops.free(dev, CHUNK_4M, tmp_cpu[j], tmp_pa[j], &attrs);
            }
            return ERR_ENOMEM;
        }
        tmp_cpu[k] = cpu;
        tmp_pa[k]  = pa;
        got++;
    }

    for (u32 k = 0; k < EXT_MAX_CHUNKS; k++) {
        g_ext_cpu[k] = (k < got) ? tmp_cpu[k] : (void *)0;
        g_ext_pa[k]  = (k < got) ? tmp_pa[k]  : 0U;
    }
    g_mapped_bytes = got * CHUNK_4M;
    __asm__ volatile ("dsb" ::: "memory");

    g_alloc_cnt = (int)got;
    return (int)got;
}

/* Pre-allocate [4 .. arg] x 4 MiB CMA chunks OUTSIDE mm->mmap_sem so concurrent
 * O_DIRECT down_read(&mm->mmap_sem) on Worker 0 NEVER blocks on CMA migration!
 * Subsequent ext_mmap() binds the VMA in O(1) (< 3 us) under mmap_sem. */
static long ext_ioctl(void *filp, u32 cmd, ulong arg) {
    (void)filp;
    if (cmd != NX1_EXT_IOC_ALLOC) {
        return (long)ERR_ENOTTY;
    }
    if (arg < (ulong)EXT_MIN_CHUNKS || arg > (ulong)EXT_MAX_CHUNKS) {
        return (long)ERR_EINVAL;
    }

    mutex_lock(&g_ext_mu);
    if (!g_ready || g_open_cnt <= 0) {
        mutex_unlock(&g_ext_mu);
        return (long)ERR_ENODEV;
    }
    if (!g_prealloc_ready && g_vma_refs == 0 && g_alloc_cnt > 0) {
        try_free_pool_locked();
    }
    if (g_prealloc_ready || g_vma_refs != 0 || g_alloc_cnt != 0) {
        mutex_unlock(&g_ext_mu);
        return (long)ERR_EBUSY;
    }

    int got = alloc_pool_locked(EXT_MIN_CHUNKS, (u32)arg);
    if (got >= (int)EXT_MIN_CHUNKS) {
        g_prealloc_ready = 1;
    }
    mutex_unlock(&g_ext_mu);
    return (long)got;
}

static void bind_ext_vma_locked(void *vma, u32 vma_flags) {
    g_prealloc_ready = 0;
    g_vma_refs       = 1;
    __asm__ volatile ("dsb" ::: "memory");

    /* Match stock blk_burst_mmap noncached PTE + VM_RESERVED | VM_DONTCOPY */
    u32 prot = *(volatile u32 *)((u8 *)vma + VMA_PROT_OFF);
    prot &= ~L_PTE_MT_MASK;
    *(volatile u32 *)((u8 *)vma + VMA_PROT_OFF)  = prot;
    *(volatile u32 *)((u8 *)vma + VMA_FLAGS_OFF) = vma_flags | VM_RESERVED | VM_DONTCOPY;
    *(const void **)((u8 *)vma + VMA_OPS_OFF)    = (const void *)&g_ext_vm_ops;
}

static int ext_mmap(void *filp, void *vma) {
    (void)filp;
    ulong vma_start = *(volatile ulong *)((u8 *)vma + VMA_START_OFF);
    ulong vma_end   = *(volatile ulong *)((u8 *)vma + VMA_END_OFF);
    ulong vma_pgoff = *(volatile ulong *)((u8 *)vma + VMA_PGOFF_OFF);
    u32   vma_flags = *(volatile u32   *)((u8 *)vma + VMA_FLAGS_OFF);

    if (vma_end <= vma_start || vma_pgoff != 0UL || (vma_flags & VM_SHARED) == 0U) {
        return ERR_EINVAL;
    }
    ulong req_len = vma_end - vma_start;
    if ((req_len & (CHUNK_4M - 1UL)) != 0UL) {
        return ERR_EINVAL;
    }
    u32 req_chunks = (u32)(req_len >> CHUNK_SHIFT);
    if (req_chunks < EXT_MIN_CHUNKS || req_chunks > EXT_MAX_CHUNKS) {
        return ERR_EINVAL;
    }

    mutex_lock(&g_ext_mu);
    /* Fast O(1) VMA bind when pre-allocated outside mmap_sem via NX1_EXT_IOC_ALLOC */
    if (g_prealloc_ready && g_open_cnt > 0 && g_vma_refs == 0 &&
        g_alloc_cnt == (int)req_chunks && g_mapped_bytes == (u32)req_len) {
        bind_ext_vma_locked(vma, vma_flags);
        mutex_unlock(&g_ext_mu);
        return 0;
    }

    g_prealloc_ready = 0;
    if (g_vma_refs == 0 && g_alloc_cnt > 0) {
        try_free_pool_locked();
    }
    if (g_vma_refs != 0 || g_alloc_cnt != 0) {
        mutex_unlock(&g_ext_mu);
        return ERR_EBUSY;
    }

    int got = alloc_pool_locked(req_chunks, req_chunks);
    if (got < 0) {
        mutex_unlock(&g_ext_mu);
        return got;
    }
    bind_ext_vma_locked(vma, vma_flags);
    mutex_unlock(&g_ext_mu);
    return 0;
}

static const struct nx1_fops g_ext_fops = {
#ifndef NX1_BURST_EXT_TEST_HARNESS
    .owner          = &__this_module,
#else
    .owner          = (void *)0,
#endif
    .unlocked_ioctl = ext_ioctl,
    .mmap           = ext_mmap,
    .open           = ext_open,
    .release        = ext_release,
};

static struct nx1_miscdev g_ext_miscdev = {
    .minor = MISC_DYNAMIC_MINOR,
    .name  = DEV_NAME,
    .fops  = &g_ext_fops,
    .mode  = 0600,
};

/* Permanently wrap cdn-sdhci.0 mmc->ops->pre_req as the FINAL step of
 * init_module(). Because init_module() returns 0 unconditionally once the
 * pointer swap succeeds, g_ext_mmc_ops is NEVER unmapped or rolled back. */
static int install_sdhci_mmc_ops_hook(void) {
    void *dev = bus_find_device_by_name(platform_bus_type, (void *)0, "cdn-sdhci.0");
    if (!dev) return ERR_ENODEV;

    int rc = ERR_EINVAL;
    mutex_lock((u8 *)dev + DEV_MUTEX_OFF);
    void *drv = *(void *volatile *)((u8 *)dev + DEV_DRIVER_OFF);
    if (drv != EXPECTED_DRIVER) {
        rc = ERR_ENODEV;
        goto out_unlock;
    }
    void *sh = dev_get_drvdata(dev);
    if (!sh || sh != GET_SDCARD_HOST()) {
        rc = ERR_EINVAL;
        goto out_unlock;
    }
    void *mmc = *(void *volatile *)((u8 *)sh + SH_MMC_OFF);
    if (!mmc) {
        rc = ERR_EINVAL;
        goto out_unlock;
    }

    __mmc_claim_host(mmc, (void *)0);
    void *cur_ops = *(void *volatile *)((u8 *)mmc + MMC_OPS_OFF);
    if (cur_ops == EXPECTED_MMC_OPS) {
        const struct nx1_mmc_host_ops *src = (const struct nx1_mmc_host_ops *)cur_ops;
        if (src->slots[MMC_OPS_PRE_REQ_IDX] == (void *)EXPECTED_PRE_REQ &&
            src->slots[MMC_OPS_POST_REQ_IDX] == (void *)EXPECTED_POST_REQ) {
            for (u32 i = 0; i < MMC_OPS_SLOTS; i++) {
                g_ext_mmc_ops.slots[i] = src->slots[i];
            }
            g_orig_pre_req  = EXPECTED_PRE_REQ;
            g_orig_post_req = EXPECTED_POST_REQ;
            g_mmc_host      = mmc;
            g_ext_mmc_ops.slots[MMC_OPS_PRE_REQ_IDX]  = (void *)ext_mmc_pre_req;
            g_ext_mmc_ops.slots[MMC_OPS_POST_REQ_IDX] = (void *)ext_mmc_post_req;
            __asm__ volatile ("dmb" ::: "memory");
            *(const void *volatile *)((u8 *)mmc + MMC_OPS_OFF) = &g_ext_mmc_ops;
            rc = 0;
        }
    }
    mmc_release_host(mmc);

out_unlock:
    mutex_unlock((u8 *)dev + DEV_MUTEX_OFF);
    put_device(dev);
    return rc;
}

int init_module(void) {
    static u32 lock_key;
    static u32 oc_lock_key;
    __mutex_init(&g_ext_mu, "nx1_burst_ext_mu", &lock_key);
    __mutex_init(&g_oc_mu,  "nx1_burst_oc_mu",  &oc_lock_key);
    for (u32 k = 0; k < EXT_MAX_CHUNKS; k++) {
        g_ext_cpu[k] = (void *)0;
        g_ext_pa[k]  = 0U;
    }
    g_mapped_bytes = 0U;
    g_ready     = 0;
    g_oc_ready  = 0;
    g_open_cnt  = 0;
    g_vma_refs  = 0;
    g_alloc_cnt = 0;
    g_orig_pre_req  = (fn_mmc_pre_req_t)0;
    g_orig_post_req = (fn_mmc_post_req_t)0;
    g_mmc_host      = (void *)0;
    g_stat_zero_flush_hits = 0U;

    g_oc_active        = 0;
    g_oc_want          = 0;
    g_oc_trig_mode     = 0U;
    g_oc_expire_jif    = 0UL;
    g_oc_faulted       = 0;
    g_oc_pm_suspending = 0;
    g_oc_took_dvfs     = 0;
    g_oc_saved_scen    = (int)ISPDVFS_SCEN_LV4;
    g_oc_engage_cnt    = 0U;
    g_oc_fault_cnt     = 0U;
    init_nx1_dwork(&g_oc_work, oc_work_fn);
    init_nx1_dwork(&g_oc_fault_work, oc_fault_work_fn);
    g_oc_pm_nb.notifier_call = oc_pm_notify;
    g_oc_pm_nb.next          = (struct nx1_notifier_block *)0;
    g_oc_pm_nb.priority      = 0;

    g_ext_miscdev.minor       = MISC_DYNAMIC_MINOR;
    g_ext_miscdev.this_device = (void *)0;
    g_oc_miscdev.minor        = MISC_DYNAMIC_MINOR;
    g_oc_miscdev.this_device  = (void *)0;

    /* Register /dev/nx1_burst_ext & /dev/nx1_burst_oc FIRST while ready==0,
     * then install PM notifier, then install the permanent mmc->ops hook LAST
     * so a failed init_module() NEVER leaves or rolls back a hooked mmc->ops pointer. */
    mutex_lock(&g_ext_mu);
    int rc = misc_register(&g_ext_miscdev);
    if (rc < 0) {
        mutex_unlock(&g_ext_mu);
        printk("nx1_burst_ext: misc_register failed rc=%d\n", rc);
        return rc;
    }
    void *dev = g_ext_miscdev.this_device;
    if (!dev) {
        mutex_unlock(&g_ext_mu);
        misc_deregister(&g_ext_miscdev);
        return ERR_ENODEV;
    }
    *(u64 **)((u8 *)dev + DEV_DMA_MASK_OFF)      = &g_ext_dmamask;
    *(u64  *)((u8 *)dev + DEV_COHERENT_MASK_OFF) = 0xffffffffULL;
    mutex_unlock(&g_ext_mu);

    int oc_reg = (misc_register(&g_oc_miscdev) == 0);
    int pm_reg = 0;
    if (oc_reg) {
        pm_reg = (register_pm_notifier(&g_oc_pm_nb) == 0);
        if (!pm_reg) {
            misc_deregister(&g_oc_miscdev);
            oc_reg = 0;
        }
    }

    rc = install_sdhci_mmc_ops_hook();
    if (rc < 0) {
        if (pm_reg) unregister_pm_notifier(&g_oc_pm_nb);
        if (oc_reg) misc_deregister(&g_oc_miscdev);
        misc_deregister(&g_ext_miscdev);
        printk("nx1_burst_ext: mmc_ops hook failed rc=%d\n", rc);
        return rc;
    }

    mutex_lock(&g_ext_mu);
    g_ready = 1;
    mutex_unlock(&g_ext_mu);
    if (oc_reg && pm_reg) {
        g_oc_ready = 1;
    }

    printk("nx1_burst_ext: ready /dev/%s + /dev/%s (M=140 auto-burst OC=%d)\n",
           DEV_NAME, OC_DEV_NAME, g_oc_ready);
    return 0;
}

#ifdef NX1_BURST_EXT_TEST_HARNESS
struct nx1_miscdev *test_get_miscdev(void)    { return &g_ext_miscdev; }
struct nx1_miscdev *test_get_oc_miscdev(void) { return &g_oc_miscdev; }
int test_get_alloc_cnt(void) { return g_alloc_cnt; }
int test_get_vma_refs(void)  { return g_vma_refs; }
int test_get_open_cnt(void)  { return g_open_cnt; }
u32 test_get_zf_hits(void)   { return g_stat_zero_flush_hits; }
void test_run_oc_work(void)       { oc_work_fn(&g_oc_work.work); }
void test_run_oc_fault_work(void) { oc_fault_work_fn(&g_oc_fault_work.work); }
int  test_call_pm_notify(ulong act) { return oc_pm_notify(&g_oc_pm_nb, act, (void *)0); }
#endif
