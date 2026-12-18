/*
 * test_burst_ext.c - Comprehensive ARM32 QEMU unit test for nx1_burst_ext.c
 */
#include <assert.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef unsigned char       u8;
typedef unsigned short      u16;
typedef unsigned int        u32;
typedef unsigned long       ulong;
typedef unsigned long long  u64;

typedef void *(*fn_dma_alloc_t)(void *dev, ulong size, u32 *dma_handle, u32 gfp, void *attrs);
typedef void  (*fn_dma_free_t)(void *dev, ulong size, void *cpu_addr, u32 dma_handle, void *attrs);
typedef void  (*fn_mmc_pre_req_t)(void *mmc, void *mrq, int is_first_req);
typedef void  (*fn_mmc_post_req_t)(void *mmc, void *mrq, int err);

struct nx1_dma_map_ops {
    fn_dma_alloc_t alloc;
    fn_dma_free_t  free;
};

struct nx1_sg {
    ulong page_link;
    u32   offset;
    u32   length;
    u32   dma_address;
};
_Static_assert(sizeof(struct nx1_sg) == 16U, "struct scatterlist must be 16 B");

struct nx1_vm_ops {
    void (*open)(void *vma);
    void (*close)(void *vma);
    int  (*fault)(void *vma, void *vmf);
    void *pad[5];
};

struct nx1_fops {
    void *owner;
    void *pad0[7];
    long (*unlocked_ioctl)(void *filp, u32 cmd, ulong arg);
    void *compat_ioctl;
    int (*mmap)(void *filp, void *vma);
    int (*open)(void *inode, void *filp);
    void *flush;
    int (*release)(void *inode, void *filp);
    void *pad1[12];
};

struct nx1_miscdev {
    int        minor;
    const char *name;
    const void *fops;
    void      *list_next;
    void      *list_prev;
    void      *parent;
    void      *this_device;
    const char *nodename;
    u16        mode;
    u16        pad;
    u32        pad2;
};

extern int init_module(void);
extern struct nx1_miscdev *test_get_miscdev(void);
extern struct nx1_miscdev *test_get_oc_miscdev(void);
extern int test_get_alloc_cnt(void);
extern int test_get_vma_refs(void);
extern int test_get_open_cnt(void);
extern u32 test_get_zf_hits(void);
extern void test_run_oc_work(void);
extern void test_run_oc_fault_work(void);
extern int  test_call_pm_notify(ulong act);
extern int nx1_burst_ext_resolve_vma(void *vma, ulong uaddr, ulong ulen, u32 *out_pa);

/* Layout inside g_fake_pages (phys_base = 0x80000000):
 *   0x80000000..0x80400000 (4 MiB): heap/non-burst test pages
 *   0x80400000..0x82400000 (32 MiB): simulated stock /dev/blk_burst (8 x 4 MiB)
 *   0x82400000..0x85400000 (48 MiB): simulated CMA pool for /dev/nx1_burst_ext (12 x 4 MiB)
 */
#define FAKE_PHYS_BASE     0x80000000UL
#define FAKE_BLK_BURST_PA  0x80400000U
#define FAKE_BLK_BURST_END (FAKE_BLK_BURST_PA + 32U * 1024U * 1024U)
#define FAKE_CMA_BASE      0x82400000U
#define FAKE_BASE_PG       ((FAKE_CMA_BASE - FAKE_PHYS_BASE) >> 12)
#define FAKE_TOTAL_PGS     (FAKE_BASE_PG + 12U * 1024U)

static u8  g_fake_dev[0x100];
static u8  g_fake_oc_dev[0x100];
static u8  g_fake_sdhci_dev[0x100];
static u8  g_fake_sdhci_drv[0x40];
static u8  g_fake_sh[0x100];
static u8  g_fake_mmc[0x300];
static u32 g_fake_burst_ent[4];
static void *g_fake_mmc_ops[24];
static u8  g_fake_pages[FAKE_TOTAL_PGS * 32U];
static u32 g_fake_cmu[1024];
static u32 g_fake_pmu[256];
static u8  g_fake_ispdvfs[0x100];
static u32 g_fake_ispfreq_lock[16];
static u8  g_fake_sys_share[0x600];
static int g_dvfs_sim_cmdq_timeout = 0;
u8        *mem_map = g_fake_pages;
ulong      __pv_phys_offset = FAKE_PHYS_BASE;
volatile ulong jiffies = 1000UL;

char platform_bus_type[16];

static int g_mu_locked = 0;
static int g_oc_mu_locked = 0;
static int g_isp_mu_locked = 0;
static int g_sdhci_mu_locked = 0;
static int g_sdhci_dev_ref = 0;
static int g_mmc_claimed = 0;
static int g_mmc_claim_calls = 0;
static int g_misc_fail = 0;
static int g_misc_reg_calls = 0;
static int g_misc_dereg_calls = 0;
static int g_pm_reg_calls = 0;
static int g_pm_unreg_calls = 0;
static int g_dvfs_set_calls = 0;
static int g_last_dvfs_set = -1;
static int g_sched_dw_calls = 0;
static ulong g_last_dw_delay = 0UL;
static int g_cancel_dw_calls = 0;
static int g_alloc_calls = 0;
static int g_free_calls = 0;
static int g_fail_on_alloc_idx = -1;
static int g_tail_calls = 0;
static u32 g_live_chunks = 0;
static int g_orig_pre_req_calls = 0;
static int g_orig_post_req_calls = 0;
static u32 g_orig_pre_req_seen_is_burst = 99U;

static void mock_orig_pre_req(void *mmc, void *mrq, int is_first_req) {
    (void)mmc; (void)is_first_req;
    g_orig_pre_req_calls++;
    void *data = *(void **)((u8 *)mrq + 0x08U);
    g_orig_pre_req_seen_is_burst = data ? *(u32 *)((u8 *)data + 0x30U) : 99U;
}

static void mock_orig_post_req(void *mmc, void *mrq, int err) {
    (void)mmc; (void)mrq; (void)err;
    g_orig_post_req_calls++;
}

void *test_get_sdcard_host(void)         { return g_fake_sh; }
void *test_expected_driver(void)         { return g_fake_sdhci_drv; }
void *test_expected_mmc_ops(void)        { return g_fake_mmc_ops; }
fn_mmc_pre_req_t  test_expected_pre_req(void)  { return mock_orig_pre_req; }
fn_mmc_post_req_t test_expected_post_req(void) { return mock_orig_post_req; }
volatile u32 *test_get_cmu_base(void)    { return g_fake_cmu; }
volatile u32 *test_get_pmu_base(void)    { return g_fake_pmu; }
void *test_get_ispdvfs(void)             { return g_fake_ispdvfs; }
void *test_get_ispfreq_lock(void)        { return g_fake_ispfreq_lock; }
void *test_get_sys_share(void)           { return g_fake_sys_share; }

static void reset_cmu_and_dvfs_mock(u32 dvfs_use, u32 cur_scen) {
    memset(g_fake_cmu, 0, sizeof(g_fake_cmu));
    memset(g_fake_pmu, 0, sizeof(g_fake_pmu));
    memset(g_fake_sys_share, 0, sizeof(g_fake_sys_share));
    g_dvfs_sim_cmdq_timeout = 0;
    g_fake_cmu[0x24 >> 2] = 0x00006201U; /* GCLKSEL6: sd_phy = 2 */
    g_fake_cmu[0x28 >> 2] = 0x00000003U; /* GCLKSEL7: MBUS = 400M */
    g_fake_cmu[0x34 >> 2] = 0x00000006U; /* GCLKSEL10: CODEC */
    g_fake_cmu[0x38 >> 2] = 0x00000060U; /* PP */
    g_fake_cmu[0x3c >> 2] = 0x00000006U; /* PP_DMA */
    g_fake_cmu[0x40 >> 2] = 0x00000060U; /* IPC_A */
    g_fake_cmu[0x44 >> 2] = 0x00000060U; /* IPC_B */
    g_fake_cmu[0x48 >> 2] = 0x00000006U; /* IPC_DMA */
    g_fake_cmu[0x4c >> 2] = 0x00000060U; /* EP_A */
    g_fake_cmu[0x50 >> 2] = 0x00000060U; /* EP_B */
    g_fake_cmu[0x58 >> 2] = 0x00000008U; /* DP */
    g_fake_cmu[0x80 >> 2] = 0x0000fdffU; /* CLK_CON1 */
    g_fake_cmu[0x84 >> 2] = 0x07fc1fefU; /* CLK_CON2 */
    g_fake_cmu[0xb0 >> 2] = 0x20020750U; /* SYSPLL2: P=2 M=117 S=0 lock=1 */
    memset(g_fake_ispdvfs, 0, sizeof(g_fake_ispdvfs));
    *(u32 *)(g_fake_ispdvfs + 0x54U) = cur_scen;
    *(u32 *)(g_fake_ispdvfs + 0x68U) = dvfs_use;
    *(u32 *)(g_fake_sys_share + 0x48cU) = dvfs_use;
}

int drime5_isp_dvfs_set(int index) {
    assert(g_isp_mu_locked == 0); /* NEVER call drime5_isp_dvfs_set while holding ispfreq_lock! */
    g_dvfs_set_calls++;
    g_last_dvfs_set = index;
    if (g_dvfs_sim_cmdq_timeout) {
        /* Real #1456 returns 0 on CMDQ timeout WITHOUT updating cur_set! */
        return 0;
    }
    /* Match real #1456 _drime5_isp_dvfs_set early-exit if cur_set == index! */
    if (*(u32 *)(g_fake_ispdvfs + 0x54U) == (u32)index) {
        return 0;
    }
    *(u32 *)(g_fake_ispdvfs + 0x54U) = (u32)index;
    if (index == 25) {
        g_fake_cmu[0x38 >> 2] = 0x60U;
        g_fake_cmu[0x3c >> 2] = 0x06U;
        g_fake_cmu[0x40 >> 2] = 0x60U;
        g_fake_cmu[0x44 >> 2] = 0x60U;
        g_fake_cmu[0x48 >> 2] = 0x06U;
        g_fake_cmu[0x4c >> 2] = 0x60U;
        g_fake_cmu[0x50 >> 2] = 0x60U;
    }
    return 0;
}
int drime5_isp_dvfs_get(void) {
    return (int)(*(u32 *)(g_fake_ispdvfs + 0x54U));
}
int register_pm_notifier(void *nb)   { assert(nb != NULL); g_pm_reg_calls++; return 0; }
int unregister_pm_notifier(void *nb) { assert(nb != NULL); g_pm_unreg_calls++; return 0; }
void init_timer_key(void *timer, const char *name, void *key) {
    assert(timer != NULL); (void)name; (void)key;
}
int schedule_delayed_work(void *dwork, ulong delay) {
    assert(dwork != NULL);
    g_sched_dw_calls++;
    g_last_dw_delay = delay;
    return 1;
}
int cancel_delayed_work_sync(void *dwork) {
    assert(dwork != NULL);
    g_cancel_dw_calls++;
    return 1;
}
ulong msecs_to_jiffies(const u32 m) { return (ulong)((m + 9U) / 10U); }
static int busy_on_target;
void __const_udelay(ulong xloops) {
    assert(xloops > 0UL);
    if (busy_on_target && g_fake_cmu[0xb0U>>2]==0x200208c0U) {
        busy_on_target=0;
        g_fake_pmu[0xc8U>>2]=1U;
    }
}

void *bus_find_device_by_name(void *bus, void *start, const char *name) {
    assert(bus == platform_bus_type && start == NULL && strcmp(name, "cdn-sdhci.0") == 0);
    g_sdhci_dev_ref++;
    return g_fake_sdhci_dev;
}
void *dev_get_drvdata(const void *dev) {
    assert(dev == g_fake_sdhci_dev && g_sdhci_mu_locked == 1);
    return g_fake_sh;
}
void put_device(void *dev) {
    assert(dev == g_fake_sdhci_dev && g_sdhci_mu_locked == 0 && g_mmc_claimed == 0 && g_sdhci_dev_ref > 0);
    g_sdhci_dev_ref--;
}
int __mmc_claim_host(void *host, void *abort) {
    assert(host == g_fake_mmc && abort == NULL && g_mmc_claimed == 0 && g_isp_mu_locked == 0);
    g_mmc_claimed = 1;
    g_mmc_claim_calls++;
    return 0;
}
static int g_host_busy;
int mmc_try_claim_host(void *host) {
    if (g_host_busy) return 0;
    __mmc_claim_host(host,NULL);
    return 1;
}
void mmc_release_host(void *host) {
    assert(host == g_fake_mmc && g_mmc_claimed == 1);
    g_mmc_claimed = 0;
}

static void reset_sdhci_mock(void) {
    memset(g_fake_sdhci_dev, 0, sizeof(g_fake_sdhci_dev));
    memset(g_fake_sdhci_drv, 0, sizeof(g_fake_sdhci_drv));
    memset(g_fake_sh, 0, sizeof(g_fake_sh));
    memset(g_fake_mmc, 0, sizeof(g_fake_mmc));
    for (u32 i = 0; i < 24U; i++) g_fake_mmc_ops[i] = (void *)(uintptr_t)(0xc030a000U + i * 4U);
    g_fake_mmc_ops[2] = (void *)mock_orig_post_req;
    g_fake_mmc_ops[3] = (void *)mock_orig_pre_req;
    *(void **)(g_fake_sdhci_dev + 0x44U) = g_fake_sdhci_drv;
    *(void **)(g_fake_sh + 0x2cU)        = g_fake_mmc;
    *(void **)(g_fake_mmc + 0xe4U)       = g_fake_mmc_ops;
    *(u32   *)(g_fake_mmc + 0x138U)      = 0x00200000U; /* MMC_CAP2_BURST */
    g_fake_burst_ent[2] = FAKE_BLK_BURST_PA;
    g_fake_burst_ent[3] = FAKE_BLK_BURST_END;
    *(void **)(g_fake_mmc + 0x268U)      = g_fake_burst_ent;
    reset_cmu_and_dvfs_mock(0U, 25U);
}

static void reset_page_counts(u32 pa, u32 npages, int val) {
    ulong pfn_off = ((ulong)pa - __pv_phys_offset) >> 12;
    u8 *pg = mem_map + (pfn_off << 5);
    for (u32 i = 0; i < npages; i++) {
        *(u32 *)(pg + (i << 5) + 0x00U) = 0U;
        *(int *)(pg + (i << 5) + 0x10U) = val;
    }
}

static void *mock_dma_alloc(void *dev, ulong size, u32 *dma_handle, u32 gfp, void *attrs) {
    assert(dev == g_fake_dev);
    assert(size == (4U * 1024U * 1024U));
    assert(gfp == 0xd0U);
    assert(attrs != NULL && *(ulong *)attrs == 0xb4UL);
    assert(*(u64 *)(g_fake_dev + 0x80U) == 0xffffffffULL);
    assert(*(u64 **)(g_fake_dev + 0x7cU) != NULL && **(u64 **)(g_fake_dev + 0x7cU) == 0xffffffffULL);

    int idx = g_alloc_calls++;
    if (g_fail_on_alloc_idx >= 0 && idx == g_fail_on_alloc_idx) {
        *dma_handle = 0U;
        return NULL;
    }
    /* Pick disjoint 4 MiB regions inside our fake mem_map (0..11) */
    u32 slot = (u32)(idx % 12);
    u32 pa = FAKE_CMA_BASE + slot * (4U * 1024U * 1024U);
    *dma_handle = pa;
    reset_page_counts(pa, 1024U, 1);
    g_live_chunks++;
    return (void *)(uintptr_t)(0xc0000000U + slot * 0x400000U);
}

static void mock_dma_free(void *dev, ulong size, void *cpu_addr, u32 dma_handle, void *attrs) {
    assert(dev == g_fake_dev);
    assert(size == (4U * 1024U * 1024U));
    assert(cpu_addr != NULL && dma_handle >= FAKE_CMA_BASE);
    assert(attrs != NULL && *(ulong *)attrs == 0xb4UL);
    reset_page_counts(dma_handle, 1024U, 0);
    g_free_calls++;
    assert(g_live_chunks > 0);
    g_live_chunks--;
}

struct nx1_dma_map_ops arm_dma_ops = {
    .alloc = mock_dma_alloc,
    .free  = mock_dma_free,
};

int __get_page_tail(void *page) {
    g_tail_calls++;
    int *cnt = (int *)((u8 *)page + 0x10U);
    (*cnt)++;
    return 1;
}

int misc_register(void *misc) {
    struct nx1_miscdev *m = (struct nx1_miscdev *)misc;
    assert(m->minor == 255);
    int is_ext = (strcmp(m->name, "nx1_burst_ext") == 0);
    int is_oc  = (strcmp(m->name, "nx1_burst_oc") == 0);
    assert(is_ext || is_oc);
    assert(m->mode == 0600);
    assert(m->fops != NULL);
    if (g_misc_fail) return -16;
    m->this_device = is_ext ? (void *)g_fake_dev : (void *)g_fake_oc_dev;
    g_misc_reg_calls++;
    return 0;
}

int misc_deregister(void *misc) {
    struct nx1_miscdev *m = (struct nx1_miscdev *)misc;
    m->this_device = NULL;
    g_misc_dereg_calls++;
    return 0;
}

static void *g_ext_mu_ptr = NULL;
static void *g_oc_mu_ptr  = NULL;

void __mutex_init(void *lock, const char *name, void *key) {
    assert(lock && name && key);
    if (strcmp(name, "nx1_burst_ext_mu") == 0) {
        g_ext_mu_ptr = lock;
        g_mu_locked = 0;
    } else if (strcmp(name, "nx1_burst_oc_mu") == 0) {
        g_oc_mu_ptr = lock;
        g_oc_mu_locked = 0;
    }
}
void mutex_lock(void *lock) {
    if (lock == (void *)(g_fake_sdhci_dev + 0x34U)) {
        assert(g_sdhci_mu_locked == 0 && g_mmc_claimed == 0);
        g_sdhci_mu_locked = 1;
    } else if (lock == (void *)g_fake_ispfreq_lock) {
        assert(g_isp_mu_locked == 0 && g_mmc_claimed == 0);
        g_isp_mu_locked = 1;
    } else if (lock == g_oc_mu_ptr) {
        assert(g_oc_mu_locked == 0 && g_mu_locked == 0);
        g_oc_mu_locked = 1;
    } else {
        assert(g_mu_locked == 0);
        g_mu_locked = 1;
    }
}
void mutex_unlock(void *lock) {
    if (lock == (void *)(g_fake_sdhci_dev + 0x34U)) {
        assert(g_sdhci_mu_locked == 1 && g_mmc_claimed == 0);
        g_sdhci_mu_locked = 0;
    } else if (lock == (void *)g_fake_ispfreq_lock) {
        assert(g_isp_mu_locked == 1 && g_mmc_claimed == 0);
        g_isp_mu_locked = 0;
    } else if (lock == g_oc_mu_ptr) {
        assert(g_oc_mu_locked == 1);
        g_oc_mu_locked = 0;
    } else {
        assert(g_mu_locked == 1);
        g_mu_locked = 0;
    }
}
int printk(const char *fmt, ...) { (void)fmt; return 0; }

static u8 *pa_to_pg(u32 pa) {
    return g_fake_pages + (((pa - (u32)FAKE_PHYS_BASE) >> 12) << 5);
}

static void init_sg(struct nx1_sg *s, u32 pa, u32 len, int is_end) {
    s->page_link   = (ulong)pa_to_pg(pa & ~4095U) | (is_end ? 2UL : 0UL);
    s->offset      = pa & 4095U;
    s->length      = len;
    s->dma_address = 0U;
}

static void run_pre_req(fn_mmc_pre_req_t pre_req, struct nx1_sg *sg, u32 sg_len,
                        u32 init_is_burst, u32 expected_is_burst) {
    u8 mrq[0x20], data[0x40];
    memset(mrq, 0, sizeof(mrq));
    memset(data, 0, sizeof(data));
    *(void **)(mrq + 0x08U)  = data;
    *(u32   *)(data + 0x24U) = sg_len;
    *(void **)(data + 0x28U) = sg;
    *(u32   *)(data + 0x30U) = init_is_burst;

    int prev_calls = g_orig_pre_req_calls;
    g_orig_pre_req_seen_is_burst = 99U;
    pre_req(g_fake_mmc, mrq, 0);
    assert(g_orig_pre_req_calls == prev_calls + 1);
    assert(g_orig_pre_req_seen_is_burst == expected_is_burst);
}

static void init_vma(u8 *vma, ulong start, ulong len, ulong pgoff, u32 flags, u32 prot) {
    memset(vma, 0, 0x60);
    *(ulong *)(vma + 0x04U) = start;
    *(ulong *)(vma + 0x08U) = start + len;
    *(u32   *)(vma + 0x14U) = prot;
    *(u32   *)(vma + 0x18U) = flags;
    *(ulong *)(vma + 0x48U) = pgoff;
}

int main(void) {
    /* T0: misc_register failure never touches mmc->ops; mmc->ops ABI mismatch deregisters miscdev cleanly! */
    reset_sdhci_mock();
    g_misc_fail = 1;
    assert(init_module() == -16);
    assert(*(void **)(g_fake_mmc + 0xe4U) == g_fake_mmc_ops && g_misc_reg_calls == 0);
    g_misc_fail = 0;

    reset_sdhci_mock();
    g_fake_mmc_ops[3] = (void *)(uintptr_t)0xdeadbeefU;
    assert(init_module() == -22);
    assert(*(void **)(g_fake_mmc + 0xe4U) == g_fake_mmc_ops);
    assert(g_misc_reg_calls == 2 && g_misc_dereg_calls == 2 && g_pm_reg_calls == 1 && g_pm_unreg_calls == 1);
    g_misc_reg_calls = 0; g_misc_dereg_calls = 0; g_pm_reg_calls = 0; g_pm_unreg_calls = 0;

    /* T1: init_module registers both miscdevs + PM notifier + hooks pre_req & post_req; ZERO alloc at boot! */
    reset_sdhci_mock();
    assert(init_module() == 0);
    assert(g_misc_reg_calls == 2 && g_pm_reg_calls == 1 && g_sdhci_dev_ref == 0 && g_sdhci_mu_locked == 0 && g_mmc_claimed == 0);
    assert(g_alloc_calls == 0 && g_live_chunks == 0);
    assert(test_get_alloc_cnt() == 0 && test_get_vma_refs() == 0 && test_get_open_cnt() == 0);
    void **cur_mmc_ops = *(void ***)(g_fake_mmc + 0xe4U);
    assert(cur_mmc_ops != g_fake_mmc_ops);
    for (u32 i = 0; i < 24U; i++) {
        if (i != 2U && i != 3U) assert(cur_mmc_ops[i] == g_fake_mmc_ops[i]);
    }
    fn_mmc_post_req_t hooked_post_req = (fn_mmc_post_req_t)cur_mmc_ops[2];
    fn_mmc_pre_req_t  hooked_pre_req  = (fn_mmc_pre_req_t)cur_mmc_ops[3];
    assert(hooked_post_req != mock_orig_post_req && hooked_pre_req != mock_orig_pre_req);
    const struct nx1_fops *fops    = (const struct nx1_fops *)test_get_miscdev()->fops;
    const struct nx1_fops *oc_fops = (const struct nx1_fops *)test_get_oc_miscdev()->fops;

    /* T2: Bad mmap parameters rejected without allocating */
    assert(fops->open(NULL, NULL) == 0);
    assert(fops->open(NULL, NULL) == -16); /* single-opener EBUSY */
    u8 vma[0x60];
    init_vma(vma, 0x40000000UL, 8U << 20, 0, 0x09U, 0x3cU); /* too small (<16M) */
    assert(fops->mmap(NULL, vma) == -22);
    init_vma(vma, 0x40000000UL, 44U << 20, 0, 0x09U, 0x3cU); /* too large (>40M) */
    assert(fops->mmap(NULL, vma) == -22);
    init_vma(vma, 0x40000000UL, (16U << 20) + 4096U, 0, 0x08U, 0x3cU); /* non-4M multiple */
    assert(fops->mmap(NULL, vma) == -22);
    init_vma(vma, 0x40000000UL, 16U << 20, 1, 0x08U, 0x3cU); /* non-zero pgoff */
    assert(fops->mmap(NULL, vma) == -22);
    init_vma(vma, 0x40000000UL, 16U << 20, 0, 0x00U, 0x3cU); /* missing VM_SHARED */
    assert(fops->mmap(NULL, vma) == -22);
    assert(g_alloc_calls == 0 && g_live_chunks == 0);

    /* T3: Partial CMA OOM on chunk 2 cleanly rolls back chunks 0..1 */
    g_fail_on_alloc_idx = 2;
    init_vma(vma, 0x40000000UL, 16U << 20, 0, 0x08U, 0xffU);
    assert(fops->mmap(NULL, vma) == -12);
    assert(g_live_chunks == 0 && g_free_calls == 2 && test_get_alloc_cnt() == 0);
    g_fail_on_alloc_idx = -1;

    /* T4: Full 16 MiB mmap -> noncached + VM_RESERVED|VM_DONTCOPY + vm_fault across all 4 slots */
    g_alloc_calls = 0; g_free_calls = 0;
    init_vma(vma, 0x40000000UL, 16U << 20, 0, 0x08U, 0x3fU);
    assert(fops->mmap(NULL, vma) == 0);
    assert(g_live_chunks == 4 && test_get_alloc_cnt() == 4 && test_get_vma_refs() == 1);
    assert((*(u32 *)(vma + 0x14U) & 0x3cU) == 0U);                 /* pgprot_noncached */
    assert((*(u32 *)(vma + 0x18U) & 0xa0000U) == 0xa0000U);        /* VM_RESERVED | VM_DONTCOPY */
    const struct nx1_vm_ops *vops = *(const struct nx1_vm_ops **)(vma + 0x44U);
    assert(vops && vops->open && vops->close && vops->fault);

    /* Fault pages in all 4 slots + verify PG_tail path + out-of-bounds SIGBUS */
    u8 vmf[0x20];
    for (u32 s = 0; s < 4; s++) {
        memset(vmf, 0, sizeof(vmf));
        *(ulong *)(vmf + 0x08U) = 0x40000000UL + (s << 22) + 0x2000UL; /* page #2 of slot s */
        assert(vops->fault(vma, vmf) == 0);
        u8 *pg = *(u8 **)(vmf + 0x0cU);
        u8 *exp_pg = g_fake_pages + ((FAKE_BASE_PG + (s * 1024U) + 2U) << 5);
        assert(pg == exp_pg);
        assert(*(int *)(pg + 0x10U) == 2); /* incremented 1 -> 2 */
        *(int *)(pg + 0x10U) = 1;          /* simulate PTE teardown put_page */
    }
    /* Test split VMA (vm_pgoff = 2048 -> slot 2) */
    u8 vma_split[0x60];
    init_vma(vma_split, 0x40800000UL, 8U << 20, 2048UL, 0xa0008U, 0x03U);
    vops->open(vma_split);
    assert(test_get_vma_refs() == 2);
    memset(vmf, 0, sizeof(vmf));
    *(ulong *)(vmf + 0x08U) = 0x40800000UL + 0x1000UL; /* slot 2, page 1 */
    u8 *tail_pg = g_fake_pages + ((FAKE_BASE_PG + (2U * 1024U) + 1U) << 5);
    *(u32 *)(tail_pg + 0x00U) = 0x8000U; /* set PG_tail */
    assert(vops->fault(vma_split, vmf) == 0);
    assert(*(u8 **)(vmf + 0x0cU) == tail_pg && g_tail_calls == 1 && *(int *)(tail_pg + 0x10U) == 2);
    *(int *)(tail_pg + 0x10U) = 1;
    *(u32 *)(tail_pg + 0x00U) = 0U;

    /* Out-of-bounds fault returns VM_FAULT_SIGBUS (2) */
    memset(vmf, 0, sizeof(vmf));
    *(ulong *)(vmf + 0x08U) = 0x41000000UL;
    assert(vops->fault(vma, vmf) == 2);

    /* T5: Closing only 1 of 2 split VMAs does NOT free; closing 2nd frees ALL 4 chunks! */
    vops->close(vma_split);
    assert(g_live_chunks == 4 && test_get_vma_refs() == 1);
    vops->close(vma);
    assert(g_live_chunks == 0 && g_free_calls == 4 && test_get_alloc_cnt() == 0 && test_get_vma_refs() == 0);
    assert(fops->release(NULL, NULL) == 0 && test_get_open_cnt() == 0);

    /* T6: Busy-page safety guard: if 1 page in chunk 1 still has _count==2 at vm_close,
     * chunks 0,2,3 are freed and chunk 1 stays safely pinned until idle, then self-heals on next open! */
    g_alloc_calls = 0; g_free_calls = 0;
    assert(fops->open(NULL, NULL) == 0);
    init_vma(vma, 0x40000000UL, 16U << 20, 0, 0x08U, 0x3fU);
    assert(fops->mmap(NULL, vma) == 0);
    u8 *busy_pg = g_fake_pages + ((FAKE_BASE_PG + (1U * 1024U) + 5U) << 5);
    *(int *)(busy_pg + 0x10U) = 2; /* simulate stray in-flight DMA page ref */
    vops->close(vma);
    assert(fops->release(NULL, NULL) == 0);
    assert(g_live_chunks == 1 && g_free_calls == 3 && test_get_alloc_cnt() == 1);
    assert(fops->open(NULL, NULL) == -16); /* still busy -> refuses re-open safely */
    *(int *)(busy_pg + 0x10U) = 1;         /* stray DMA finishes */
    assert(fops->open(NULL, NULL) == 0);   /* self-heals: frees chunk 1 & opens cleanly! */
    assert(g_live_chunks == 0 && g_free_calls == 4 && test_get_alloc_cnt() == 0);

    /* T7: Zero-cache-flush pre_req on WRAPPED /dev/blk_burst (Slot 7 + Slot 0 = 8 MiB wrap!)
     * Stock mmc_burst_pre_req leaves is_burst=0; our hook proves every sg is in blk_burst -> is_burst=1! */
    struct nx1_sg sgs[4];
    init_sg(&sgs[0], FAKE_BLK_BURST_PA + 28U * 1024U * 1024U, 4U * 1024U * 1024U, 0);
    init_sg(&sgs[1], FAKE_BLK_BURST_PA +  0U * 1024U * 1024U, 4U * 1024U * 1024U, 1);
    run_pre_req(hooked_pre_req, sgs, 2U, 0U, 1U);
    assert(test_get_zf_hits() == 1U);

    /* Before ext pool is mapped, CMA address FAKE_CMA_BASE MUST NOT match (stays is_burst=0)! */
    init_sg(&sgs[0], FAKE_CMA_BASE, 4U * 1024U * 1024U, 1);
    run_pre_req(hooked_pre_req, sgs, 1U, 0U, 0U);

    /* T8: Map 16 MiB ext pool -> pure ext, mixed (blk_burst + ext), AND chained scatterlist all set is_burst=1! */
    g_alloc_calls = 0; g_free_calls = 0;
    init_vma(vma, 0x40000000UL, 16U << 20, 0, 0x08U, 0x3fU);
    assert(fops->mmap(NULL, vma) == 0);
    /* Pure ext chunk 0..3 */
    for (u32 k = 0; k < 4U; k++) {
        init_sg(&sgs[k], FAKE_CMA_BASE + k * (4U * 1024U * 1024U), 4U * 1024U * 1024U, (k == 3U));
    }
    run_pre_req(hooked_pre_req, sgs, 4U, 0U, 1U);

    /* Mixed: blk_burst slot 7 + chained ext chunk 0 + ext chunk 3 */
    struct nx1_sg chain_a[2], chain_b[2];
    init_sg(&chain_a[0], FAKE_BLK_BURST_PA + 28U * 1024U * 1024U, 4U * 1024U * 1024U, 0);
    chain_a[1].page_link = ((ulong)&chain_b[0]) | 1UL; /* SG_CHAIN */
    chain_a[1].offset = 0U; chain_a[1].length = 0U; chain_a[1].dma_address = 0U;
    init_sg(&chain_b[0], FAKE_CMA_BASE + 0U * (4U * 1024U * 1024U), 4U * 1024U * 1024U, 0);
    init_sg(&chain_b[1], FAKE_CMA_BASE + 3U * (4U * 1024U * 1024U), 4U * 1024U * 1024U, 1);
    run_pre_req(hooked_pre_req, chain_a, 3U, 0U, 1U);

    /* T9: Mixed burst + 1 heap page (0x80000000) MUST stay is_burst=0 (never skip cache flush on cached page!)
     * EVEN IF stock mmc_burst_pre_req falsely set init_is_burst=1 because sg[0] started in blk_burst! */
    init_sg(&sgs[0], FAKE_CMA_BASE, 4U * 1024U * 1024U, 0);
    init_sg(&sgs[1], (u32)FAKE_PHYS_BASE + 4096U, 4096U, 1);
    run_pre_req(hooked_pre_req, sgs, 2U, 0U, 0U);
    init_sg(&sgs[0], FAKE_BLK_BURST_PA, 4U * 1024U * 1024U, 0);
    init_sg(&sgs[1], (u32)FAKE_PHYS_BASE + 4096U, 4096U, 1);
    run_pre_req(hooked_pre_req, sgs, 2U, 1U, 0U); /* clears stock false-positive 1 -> 0! */

    /* Unmap & free ext pool -> CMA addresses MUST IMMEDIATELY stop matching (stays is_burst=0)! */
    vops->close(vma);
    assert(fops->release(NULL, NULL) == 0);
    assert(g_live_chunks == 0 && test_get_alloc_cnt() == 0);
    init_sg(&sgs[0], FAKE_CMA_BASE, 4U * 1024U * 1024U, 1);
    run_pre_req(hooked_pre_req, sgs, 1U, 0U, 0U);

    /* T10 (r104): 24 MiB (6 chunks) -> ENOMEM on chunk 5 rolls back cleanly & allows immediate
     * 20 MiB (5 chunks) fallback on the SAME open fd, plus full 24 MiB (6 chunks) fault + pre_req! */
    g_alloc_calls = 0; g_free_calls = 0;
    assert(fops->open(NULL, NULL) == 0);
    g_fail_on_alloc_idx = 5; /* fail 6th chunk of 24 MiB */
    init_vma(vma, 0x40000000UL, 24U << 20, 0, 0x08U, 0x3fU);
    assert(fops->mmap(NULL, vma) == -12);
    assert(g_live_chunks == 0 && g_free_calls == 5 && test_get_alloc_cnt() == 0 && test_get_vma_refs() == 0);
    g_fail_on_alloc_idx = -1;

    /* Retry 20 MiB (5 chunks) on SAME open fd -> succeeds! */
    g_alloc_calls = 0; g_free_calls = 0;
    init_vma(vma, 0x40000000UL, 20U << 20, 0, 0x08U, 0x3fU);
    assert(fops->mmap(NULL, vma) == 0);
    assert(g_live_chunks == 5 && test_get_alloc_cnt() == 5 && test_get_vma_refs() == 1);
    /* Chunk 4 (16..20M) faults & matches pre_req; chunk 5 (20..24M) SIGBUS & rejected by pre_req! */
    memset(vmf, 0, sizeof(vmf));
    *(ulong *)(vmf + 0x08U) = 0x40000000UL + (4UL << 22);
    assert(vops->fault(vma, vmf) == 0);
    *(int *)(*(u8 **)(vmf + 0x0cU) + 0x10U) = 1;
    memset(vmf, 0, sizeof(vmf));
    *(ulong *)(vmf + 0x08U) = 0x40000000UL + (5UL << 22);
    assert(vops->fault(vma, vmf) == 2);
    init_sg(&sgs[0], FAKE_CMA_BASE + 4U * (4U * 1024U * 1024U), 4U * 1024U * 1024U, 1);
    run_pre_req(hooked_pre_req, sgs, 1U, 0U, 1U);
    init_sg(&sgs[0], FAKE_CMA_BASE + 5U * (4U * 1024U * 1024U), 4U * 1024U * 1024U, 1);
    run_pre_req(hooked_pre_req, sgs, 1U, 0U, 0U);
    vops->close(vma);
    assert(g_live_chunks == 0 && g_free_calls == 5);

    /* Now map full 40 MiB (10 chunks) -> chunk 9 faults & matches pre_req cleanly! */
    g_alloc_calls = 0; g_free_calls = 0;
    init_vma(vma, 0x40000000UL, 40U << 20, 0, 0x09U, 0x3fU); /* VM_READ | VM_SHARED */
    assert(fops->mmap(NULL, vma) == 0);
    assert(g_live_chunks == 10 && test_get_alloc_cnt() == 10);
    memset(vmf, 0, sizeof(vmf));
    *(ulong *)(vmf + 0x08U) = 0x40000000UL + (9UL << 22) + 0x3000UL;
    assert(vops->fault(vma, vmf) == 0);
    *(int *)(*(u8 **)(vmf + 0x0cU) + 0x10U) = 1;
    init_sg(&sgs[0], FAKE_CMA_BASE + 9U * (4U * 1024U * 1024U), 4U * 1024U * 1024U, 1);
    run_pre_req(hooked_pre_req, sgs, 1U, 0U, 1U);

    /* T11 (r106): nx1_burst_ext_resolve_vma() verifies vma_ops, VM_READ|VM_SHARED,
     * VMA bounds, split-VMA pgoff, AND single-chunk physical contiguity */
    u32 out_pa = 0U;
    assert(nx1_burst_ext_resolve_vma(vma, 0x40000000UL, 4U * 1024U * 1024U, &out_pa) == 1);
    assert(out_pa == FAKE_CMA_BASE);
    assert(nx1_burst_ext_resolve_vma(vma, 0x40000000UL + (9UL << 22) + 4096UL,
                                     4U * 1024U * 1024U - 4096UL, &out_pa) == 1);
    assert(out_pa == FAKE_CMA_BASE + 9U * (4U * 1024U * 1024U) + 4096U);
    /* Split VMA with non-zero vm_pgoff (starts at chunk 8) */
    u8 vma_s8[0x60];
    init_vma(vma_s8, 0x50000000UL, 8U << 20, 8UL * 1024UL, 0x09U, 0x03U);
    *(const void **)(vma_s8 + 0x44U) = *(const void **)(vma + 0x44U);
    assert(nx1_burst_ext_resolve_vma(vma_s8, 0x50400000UL, 4U * 1024U * 1024U, &out_pa) == 1);
    assert(out_pa == FAKE_CMA_BASE + 9U * (4U * 1024U * 1024U));
    /* Chunk-straddling span, unaligned addr/len, zero/oversize len, missing VM_READ, wrong vm_ops MUST reject! */
    assert(nx1_burst_ext_resolve_vma(vma, 0x40200000UL, 4U * 1024U * 1024U, &out_pa) == 0);
    assert(nx1_burst_ext_resolve_vma(vma, 0x40000000UL + 512UL, 4096U, &out_pa) == 0);
    assert(nx1_burst_ext_resolve_vma(vma, 0x40000000UL, 512U, &out_pa) == 0);
    assert(nx1_burst_ext_resolve_vma(vma, 0x40000000UL, 0U, &out_pa) == 0);
    assert(nx1_burst_ext_resolve_vma(vma, 0x40000000UL, 4U * 1024U * 1024U + 4096U, &out_pa) == 0);
    assert(nx1_burst_ext_resolve_vma(vma, 0x40000000UL + (10UL << 22), 4096U, &out_pa) == 0);
    u8 bad_vma[0x60];
    memcpy(bad_vma, vma, sizeof(bad_vma));
    *(u32 *)(bad_vma + 0x18U) = 0x08U; /* missing VM_READ */
    assert(nx1_burst_ext_resolve_vma(bad_vma, 0x40000000UL, 4096U, &out_pa) == 0);
    memcpy(bad_vma, vma, sizeof(bad_vma));
    *(const void **)(bad_vma + 0x44U) = (const void *)bad_vma; /* wrong vm_ops */
    assert(nx1_burst_ext_resolve_vma(bad_vma, 0x40000000UL, 4096U, &out_pa) == 0);

    vops->close(vma);
    assert(fops->release(NULL, NULL) == 0);
    assert(g_live_chunks == 0 && g_free_calls == 10 && test_get_alloc_cnt() == 0);
    /* After free, even a stale VMA with real ext_vops MUST return 0! */
    assert(nx1_burst_ext_resolve_vma(vma, 0x40000000UL, 4U * 1024U * 1024U, &out_pa) == 0);

    /* T12 (r110): unlocked_ioctl(NX1_EXT_IOC_ALLOC=0x4e580101) zero-mmap_sem pre-alloc:
     *   a) Invalid cmd -> -ENOTTY (-25); invalid arg (<4 or >10) -> -EINVAL (-22);
     *      unopened fd -> -ENODEV (-19).
     *   b) Partial CMA availability (req=6, fail chunk #5 -> keeps 5 chunks with
     *      ZERO free/rollback calls and returns 5!), duplicate ioctl -> -EBUSY (-16),
     *      resolve_vma rejected BEFORE mmap (vma_refs==0), then O(1) mmap(20M) binds
     *      with ZERO extra alloc calls!
     *   c) Aborted open (ioctl succeeds, close without mmap) frees all chunks cleanly! */
    assert(fops->unlocked_ioctl != NULL);
    assert(fops->unlocked_ioctl(NULL, 0xdeadbeefU, 5UL) == -25L);
    assert(fops->unlocked_ioctl(NULL, 0x4e580101U, 3UL) == -22L);
    assert(fops->unlocked_ioctl(NULL, 0x4e580101U, 11UL) == -22L);
    assert(fops->unlocked_ioctl(NULL, 0x4e580101U, 5UL) == -19L); /* not open yet */

    assert(fops->open(NULL, NULL) == 0);
    g_alloc_calls = 0; g_free_calls = 0;
    g_fail_on_alloc_idx = 5; /* 6th chunk fails -> MUST keep 5 chunks with 0 rollback! */
    assert(fops->unlocked_ioctl(NULL, 0x4e580101U, 6UL) == 5L);
    g_fail_on_alloc_idx = -1;
    assert(g_live_chunks == 5 && g_free_calls == 0 && test_get_alloc_cnt() == 5 && test_get_vma_refs() == 0);
    assert(fops->unlocked_ioctl(NULL, 0x4e580101U, 5UL) == -16L); /* duplicate ioctl -> EBUSY, keeps 5! */
    assert(g_live_chunks == 5 && g_free_calls == 0);
    /* Before mmap (vma_refs == 0), stale VMA MUST still reject resolve_vma! */
    assert(nx1_burst_ext_resolve_vma(vma, 0x40000000UL, 4U * 1024U * 1024U, &out_pa) == 0);

    int alloc_before_mmap = g_alloc_calls;
    init_vma(vma, 0x40000000UL, 20U << 20, 0, 0x09U, 0x3fU);
    assert(fops->mmap(NULL, vma) == 0);
    assert(g_alloc_calls == alloc_before_mmap && g_free_calls == 0 && test_get_vma_refs() == 1);
    assert(nx1_burst_ext_resolve_vma(vma, 0x40000000UL + (4UL << 22), 4U * 1024U * 1024U, &out_pa) == 1);
    assert(out_pa == FAKE_CMA_BASE + 4U * (4U * 1024U * 1024U));
    vops->close(vma);
    assert(fops->release(NULL, NULL) == 0);
    assert(g_live_chunks == 0 && g_free_calls == 5);

    /* Aborted open after ioctl without mmap MUST free all pre-allocated chunks on release! */
    assert(fops->open(NULL, NULL) == 0);
    g_alloc_calls = 0; g_free_calls = 0;
    assert(fops->unlocked_ioctl(NULL, 0x4e580101U, 5UL) == 5L);
    assert(g_live_chunks == 5 && test_get_vma_refs() == 0);
    assert(fops->release(NULL, NULL) == 0);
    assert(g_live_chunks == 0 && g_free_calls == 5 && test_get_alloc_cnt() == 0);

    /* ==================== r116 Synchronous Pre-Capture Auto-Burst M=140 OC Tests (T13..T21) ==================== */
    assert(oc_fops && oc_fops->open && oc_fops->release && oc_fops->unlocked_ioctl);
    assert(oc_fops->open(NULL, NULL) == 0);
    assert(oc_fops->unlocked_ioctl(NULL, 0xdeadbeefU, 0UL) == -25L);

    /* T13: Single-shot (cap_type=1) & AEB (cap_type=5) stay 100% stock;
     *      KEEPALIVE alone when inactive NEVER engages mid-burst! */
    reset_cmu_and_dvfs_mock(1U, 3U);
    jiffies = 2000UL;
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580201U, 1UL) == 0L); /* SINGLE -> no-op */
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580201U, 5UL) == 0L); /* AEB -> no-op */
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580204U, 0UL) == 0L); /* KEEPALIVE while inactive -> no-op */
    test_run_oc_work();
    assert(g_fake_cmu[0xb0 >> 2] == 0x20020750U);
    assert(g_fake_cmu[0x40 >> 2] == 0x60U && g_fake_cmu[0x4c >> 2] == 0x60U);
    long st = oc_fops->unlocked_ioctl(NULL, 0x4e580203U, 0UL);
    assert((st & 1L) == 0L && ((st >> 8) & 0xffL) == 117L);

    /* T14: ContiHigh with dvfs_use==0 (INIT=25) + ENGAGE_SYNC(CONTINUOUS=2) -> engages
     *      SYNCHRONOUSLY BEFORE real_mm_camera_capture_still (without needing workqueue!),
     *      PP stays 300 MHz, KEEPALIVE extends 2500 ms timer, idle timeout restores stock! */
    reset_cmu_and_dvfs_mock(0U, 25U);
    jiffies = 3000UL;
    int claims_before = g_mmc_claim_calls;
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580201U, 2UL) == 0L); /* ENGAGE_SYNC(CONTINUOUS) */
    assert(g_mmc_claim_calls == claims_before + 1 && g_mmc_claimed == 0);
    assert(g_fake_cmu[0xb0 >> 2] == 0x200208c0U); /* P=2, M=140, S=0, lock=1 IMMEDIATELY! */
    assert(g_fake_cmu[0x38 >> 2] == 0x60U && g_fake_cmu[0x3c >> 2] == 0x06U); /* PP untouched */
    assert(g_fake_cmu[0x40 >> 2] == 0x50U && g_fake_cmu[0x44 >> 2] == 0x50U &&
           g_fake_cmu[0x48 >> 2] == 0x05U && g_fake_cmu[0x4c >> 2] == 0x50U &&
           g_fake_cmu[0x50 >> 2] == 0x50U);
    st = oc_fops->unlocked_ioctl(NULL, 0x4e580203U, 0UL);
    assert((st & 1L) == 1L && ((st >> 8) & 0xffL) == 140L);

    /* Back-to-back burst ENGAGE_SYNC while already active -> fast path (0 extra mmc claims!) */
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580201U, 3UL) == 0L); /* CONTICONTI */
    assert(g_mmc_claim_calls == claims_before + 1);

    /* Advance 2000 ms (<2500 ms) + send KEEPALIVE -> stays active at M=140! */
    jiffies += 200UL;
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580204U, 0UL) == 0L); /* KEEPALIVE */
    test_run_oc_work();
    assert(g_fake_cmu[0xb0 >> 2] == 0x200208c0U && (oc_fops->unlocked_ioctl(NULL, 0x4e580203U, 0UL) & 1L) == 1L);

    /* Advance 2600 ms past keepalive -> cleanly restores ISP 300 MHz + SYSPLL2 1404 MHz! */
    jiffies += 260UL;
    test_run_oc_work();
    assert(g_fake_cmu[0xb0 >> 2] == 0x20020750U);
    assert(g_fake_cmu[0x40 >> 2] == 0x60U && g_fake_cmu[0x48 >> 2] == 0x06U && g_fake_cmu[0x50 >> 2] == 0x60U);
    assert((oc_fops->unlocked_ioctl(NULL, 0x4e580203U, 0UL) & 1L) == 0L);

    /* T15: Normal P/A/S/M mode (dvfs_use==1, LV_S1=6) + ENGAGE_SYNC(CONTINUOUS=2):
     *      promotes to INIT(25) BEFORE capture, locks dvfs_use=0 + sys_share OFF, engages M=140;
     *      even after camera updates cur_set=ST_1(10) -> LV_4(3) while use==0, disengage resets
     *      cur_set=25 BEFORE calling drime5_isp_dvfs_set(3) so DVFS actually restores L3 LiveView! */
    reset_cmu_and_dvfs_mock(1U, 6U); /* LV_S1 */
    g_dvfs_set_calls = 0; g_last_dvfs_set = -1;
    jiffies = 5000UL;
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580201U, 2UL) == 0L); /* ENGAGE_SYNC(CONTINUOUS) */
    assert(g_dvfs_set_calls == 1 && g_last_dvfs_set == 25);
    assert(*(u32 *)(g_fake_ispdvfs + 0x68U) == 0U);
    assert(*(u32 *)(g_fake_sys_share + 0x48cU) == 0U && *(u32 *)(g_fake_sys_share + 0x474U) == 0xffffffffU);
    assert(g_fake_cmu[0xb0 >> 2] == 0x200208c0U && g_fake_cmu[0x40 >> 2] == 0x50U);
    assert((oc_fops->unlocked_ioctl(NULL, 0x4e580203U, 0UL) & 5L) == 5L); /* active=1, took_dvfs=1 */

    /* Simulate camera updating cur_set=10 (ST_1) during burst then cur_set=3 (LV_4) after S2 release */
    *(u32 *)(g_fake_ispdvfs + 0x54U) = 10U;
    test_run_oc_work();
    assert((oc_fops->unlocked_ioctl(NULL, 0x4e580203U, 0UL) & 1L) == 1L);
    *(u32 *)(g_fake_ispdvfs + 0x54U) = 3U;
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580202U, 0UL) == 0L); /* RELEASE */
    test_run_oc_fault_work();
    assert(g_fake_cmu[0xb0 >> 2] == 0x20020750U && g_fake_cmu[0x40 >> 2] == 0x60U);
    assert(*(u32 *)(g_fake_ispdvfs + 0x68U) == 1U && *(u32 *)(g_fake_sys_share + 0x48cU) == 1U);
    assert(g_dvfs_set_calls == 2 && g_last_dvfs_set == 3 && *(u32 *)(g_fake_ispdvfs + 0x54U) == 3U);

    /* T16: Movie (8) & Playback (15) refuse OC; entering Playback while active reverts & restores scen=15! */
    reset_cmu_and_dvfs_mock(0U, 8U); /* MV_UD */
    jiffies = 6000UL;
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580201U, 4UL) == 0L); /* BURST blocked in Movie */
    assert(g_fake_cmu[0xb0 >> 2] == 0x20020750U);

    reset_cmu_and_dvfs_mock(1U, 3U);
    g_dvfs_set_calls = 0; g_last_dvfs_set = -1;
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580201U, 2UL) == 0L);
    assert(g_fake_cmu[0xb0 >> 2] == 0x200208c0U);
    *(u32 *)(g_fake_ispdvfs + 0x54U) = 15U; /* user enters Playback S_PLAY */
    test_run_oc_work();
    assert(g_fake_cmu[0xb0 >> 2] == 0x20020750U && g_fake_cmu[0x40 >> 2] == 0x60U);
    assert(*(u32 *)(g_fake_ispdvfs + 0x68U) == 1U && g_last_dvfs_set == 15); /* restores S_PLAY, not LV_4! */

    /* T17: CMDQ timeout during drime5_isp_dvfs_set(INIT) cleanly aborts & stays 100% stock! */
    reset_cmu_and_dvfs_mock(1U, 3U);
    g_dvfs_sim_cmdq_timeout = 1;
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580201U, 2UL) == 0L);
    assert(g_fake_cmu[0xb0 >> 2] == 0x20020750U && *(u32 *)(g_fake_ispdvfs + 0x68U) == 1U);

    /* T18: CMU isolation guard rejects MBUS on SYSPLL2 (sel=5) AND ST_1 PP on SYSPLL2 (0x56) */
    reset_cmu_and_dvfs_mock(0U, 25U);
    g_fake_cmu[0x28 >> 2] = 0x05U; /* MBUS on SYSPLL2 -> forbidden */
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580201U, 2UL) == 0L);
    assert(g_fake_cmu[0xb0 >> 2] == 0x20020750U && g_fake_cmu[0x40 >> 2] == 0x60U);

    reset_cmu_and_dvfs_mock(0U, 10U);
    g_fake_cmu[0x38 >> 2] = 0x56U; /* ST_1 PP on SYSPLL2/7 -> forbidden */
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580201U, 2UL) == 0L);
    assert(g_fake_cmu[0xb0 >> 2] == 0x20020750U && g_fake_cmu[0x40 >> 2] == 0x60U);

    /* T19: UHS-II post_req error during OC -> immediate auto-fallback & session lockout! */
    reset_cmu_and_dvfs_mock(0U, 25U);
    jiffies = 7000UL;
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580201U, 2UL) == 0L);
    assert(g_fake_cmu[0xb0 >> 2] == 0x200208c0U);

    u8 f_mrq[0x20], f_cmd[0x40], f_data[0x40];
    memset(f_mrq, 0, sizeof(f_mrq));
    memset(f_cmd, 0, sizeof(f_cmd));
    memset(f_data, 0, sizeof(f_data));
    *(void **)(f_mrq + 0x04U)  = f_cmd;
    *(void **)(f_mrq + 0x08U)  = f_data;
    *(int   *)(f_data + 0x10U) = -84; /* EILSEQ UHS-II CRC error */
    int pr_before = g_orig_post_req_calls;
    hooked_post_req(g_fake_mmc, f_mrq, 0);
    assert(g_orig_post_req_calls == pr_before + 1);
    test_run_oc_fault_work();
    assert(g_fake_cmu[0xb0 >> 2] == 0x20020750U && g_fake_cmu[0x40 >> 2] == 0x60U);
    st = oc_fops->unlocked_ioctl(NULL, 0x4e580203U, 0UL);
    assert((st & 3L) == 2L && ((st >> 24) & 0xffL) >= 1L); /* active=0, faulted=1 */
    /* Subsequent burst stays locked out until PM resume */
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580201U, 2UL) == 0L);
    assert(g_fake_cmu[0xb0 >> 2] == 0x20020750U);

    /* T20: PM Suspend/Hibernation mandatory restore + PM Post-Resume re-arms OC cleanly! */
    assert(test_call_pm_notify(0x0002UL) == 1); /* PM_POST_HIBERNATION clears faulted */
    reset_cmu_and_dvfs_mock(0U, 25U);
    jiffies = 8000UL;
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580201U, 2UL) == 0L);
    assert(g_fake_cmu[0xb0 >> 2] == 0x200208c0U);
    int cancel_before = g_cancel_dw_calls;
    assert(test_call_pm_notify(0x0001UL) == 1); /* PM_HIBERNATION_PREPARE */
    assert(g_cancel_dw_calls >= cancel_before + 2);
    assert(g_fake_cmu[0xb0 >> 2] == 0x20020750U && g_fake_cmu[0x40 >> 2] == 0x60U);
    /* While suspending, OC refuses to re-engage */
    assert(oc_fops->unlocked_ioctl(NULL, 0x4e580201U, 2UL) == 0L);
    assert(g_fake_cmu[0xb0 >> 2] == 0x20020750U);
    assert(test_call_pm_notify(0x0004UL) == 1); /* PM_POST_SUSPEND */

    /* r117: guarded entry, recovery, no unowned writes, no stale renewals. */
    #define ENGAGE(t) assert(oc_fops->unlocked_ioctl(NULL,0x4e580201U,(t)) == 0L)
    #define STATUS() oc_fops->unlocked_ioctl(NULL,0x4e580203U,0UL)
    #define ACTIVE() (STATUS() & 1L)
    #define PENDING() (STATUS() & 8L)
    #define RESET() reset_cmu_and_dvfs_mock(0U,25U)
    #define MREG g_fake_cmu[0xb0U>>2]
    #define BUSY g_fake_pmu[0xc8U>>2]
    #define GCLK(n) g_fake_cmu[(0x40U>>2) + (n)-13]
    RESET();
    BUSY=1U;
    int old_claims = g_mmc_claim_calls;
    ENGAGE(2);
    assert(!ACTIVE() && !PENDING() && MREG==0x20020750U);
    assert(g_mmc_claim_calls==old_claims && GCLK(13)==0x60U);

    RESET();
    GCLK(14)=0x50U;
    ENGAGE(2);
    assert(!ACTIVE() && GCLK(14)==0x50U);
    MREG=0x20020800U; /* external owner M=128 */
    ENGAGE(2);
    assert(!ACTIVE() && MREG==0x20020800U && GCLK(14)==0x50U);
    assert(test_call_pm_notify(1UL)==1);
    assert(MREG==0x20020800U && GCLK(14)==0x50U);
    assert(test_call_pm_notify(2UL)==1);
    RESET();
    MREG=0x20020800U;
    ENGAGE(2);
    assert(!ACTIVE() && MREG==0x20020800U);

    /* Simulate a lost selection, one channel at a time, plus an external M=117. */
    for (int drift=11; drift<=18; drift++) {
        RESET();
        ENGAGE(2);
        assert(ACTIVE());
        if (drift==18) MREG=0x20020750U;
        else GCLK(drift) = (drift==11 || drift==12) ? 0x04U :
                           (drift==15 ? 0x06U : 0x60U);
        test_run_oc_work();
        assert(!ACTIVE() && !PENDING() && MREG==0x20020750U);
        assert(test_call_pm_notify(4UL)==1);
    }

    RESET();
    ENGAGE(2);
    GCLK(17)=0x41U; /* another selector took over */
    ENGAGE(2);      /* cannot renew a stale clock state */
    assert(!ACTIVE() && GCLK(17)==0x41U && MREG==0x20020750U);
    assert(test_call_pm_notify(4UL)==1);
    RESET();
    ENGAGE(2);
    ENGAGE(1);
    assert(!ACTIVE() && !PENDING() && MREG==0x20020750U);

    /* Busy on release: don't switch, don't renew. Retry after a real idle sample. */
    RESET();
    ENGAGE(2);
    BUSY=1;
    ENGAGE(1);
    assert(!ACTIVE() && PENDING() && MREG==0x200208c0U && GCLK(14)==0x50U);
    ENGAGE(2);
    assert(!ACTIVE() && PENDING());
    assert(test_call_pm_notify(3UL)==0x8002);
    assert(PENDING() && MREG==0x200208c0U && GCLK(17)==0x50U);
    BUSY=0;
    test_run_oc_work();
    assert(!PENDING() && !ACTIVE() && MREG==0x20020750U && GCLK(17)==0x60U);
    assert(test_call_pm_notify(4UL)==1);

    RESET();
    g_host_busy=1;
    ENGAGE(2);
    assert(!ACTIVE() && !PENDING() && MREG==0x20020750U && !(STATUS()&2L));
    g_host_busy=0;
    ENGAGE(2);
    assert(ACTIVE());
    g_host_busy=1;
    ENGAGE(1);
    assert(!ACTIVE() && PENDING() && MREG==0x200208c0U && GCLK(13)==0x60U);
    g_host_busy=0;
    test_run_oc_work();
    assert(!PENDING() && MREG==0x20020750U);
    /* Lose the idle window exactly after ramping. Do not touch the muxes. */
    RESET();
    busy_on_target=1;
    old_claims=g_mmc_claim_calls;
    ENGAGE(2);
    assert(BUSY && !ACTIVE() && !PENDING() && MREG==0x20020750U);
    assert(g_mmc_claim_calls==old_claims+2 && GCLK(13)==0x60U && GCLK(17)==0x60U);
    RESET();
    GCLK(13)|=0xa500U;
    ENGAGE(2);
    assert(ACTIVE() && GCLK(13)==0xa550U);
    GCLK(13)=0xb650U;
    GCLK(14)=0x56U; /* external SYSPLL2 consumer */
    ENGAGE(1);
    assert(PENDING() && GCLK(13)==0xb660U && GCLK(14)==0x56U && MREG==0x200208c0U);
    GCLK(14)=0x60U;
    test_run_oc_work();
    assert(!PENDING() && MREG==0x20020750U);
    RESET();
    ENGAGE(2);
    MREG=0x20020800U;
    test_run_oc_work();
    assert(!ACTIVE() && PENDING() && MREG==0x20020800U);
    MREG=0x20020750U;
    test_run_oc_work();
    assert(!PENDING());
    /* Roll back only fields the module still owns. */
    reset_cmu_and_dvfs_mock(1U,6U);
    *(u32 *)(g_fake_sys_share + 0x474U)=0x1234U;
    ENGAGE(2);
    assert(ACTIVE());
    ENGAGE(1);
    assert(*(u32 *)(g_fake_sys_share + 0x474U)==0x1234U);
    reset_cmu_and_dvfs_mock(1U,6U);
    ENGAGE(2);
    *(u32 *)(g_fake_sys_share + 0x474U)=0x9876U;
    ENGAGE(1);
    assert(*(u32 *)(g_fake_sys_share + 0x474U)==0x9876U);
    printf("r117: ownership, busy, drift, single and PM cases PASS\n");
    assert(oc_fops->release(NULL, NULL) == 0);

    printf("ALL 20/20 NX1_BURST_EXT ARM32 QEMU TESTS PASSED!\n");
    return 0;
}
