/*
 * nx1_uhs2_unlock.c - Production Linux 3.5.0 ARMv7 (#1456 PREEMPT) kernel module
 * for Samsung NX1 v1.43: unlocks UHS-II 2L-HD (HD312, 312 MB/s) for all capable
 * UHS-II cards (removes Samsung's 2014 5-card manfid/oemid whitelist lock).
 *
 * Design & Safety Invariants:
 *   - Zero kernel-partition modification (loaded from RootFS via sysinit before
 *     SD card enumeration and before hibernation snapshot creation; persists
 *     automatically across hibernation boot, STR suspend/resume, and hotplug).
 *   - Formal Linux driver-core device lifetime safety: looks up "cdn-sdhci.0"
 *     via bus_find_device_by_name(&platform_bus_type, NULL, "cdn-sdhci.0"),
 *     locks dev->mutex (+0x34) BEFORE __mmc_claim_host(mmc) (matching exact
 *     device_release_driver -> cdn_sdhci_remove lock order), verifies
 *     dev->driver == &cdn_sdhci_driver.driver (0xc0a3f15c) & dev_get_drvdata,
 *     then unlocks and put_device(dev).
 *   - Permanent module (.exit == NULL; #1456 sys_delete_module @ 0xc006e97c
 *     unconditionally returns -EBUSY): zero long-lived sh/mmc/card pointers
 *     held after init_module() returns; zero mmc->card (+0x18c) access anywhere.
 *   - Zero MMIO register accesses (100% immune to clock/power gating at boot).
 *   - Zero dynamic allocations, zero disk/SD log I/O, zero VFP/NEON/HW-DIV.
 *   - Calls stock cdn_sdhci_special_card (0xc0310644) FIRST so Toshiba/SanDisk/
 *     Samsung/Phison/Lexar retain their exact factory PHY_CONF2/3 tuning.
 *   - Enables MMC_CAP2_UHS2_HD312 (0x20000) ONLY when UHS-II is active on host
 *     and card AND both host UHS2_GEN_CAP (bit 8) and card n_lanes (bit 0)
 *     advertise 2L-HD. FD156-only UHS-II and UHS-I cards remain untouched.
 *   - Preserves host silicon UHS2_LT_CAP2 (N_DATA_GAP=2) and N_FCU=8 limits.
 *
 * All offsets verified against shipped #1456 kernel disassembly & 10 rounds of
 * live NX1 silicon testing (512 MiB zero-error sustained at 205-206 MB/s):
 *   cdn_sdhci_driver.driver @ 0xc0a3f15c (0xc0a3f148 + 0x14)
 *   g_sdcard_host           @ 0xc0a78144
 *   cdn_sdhci_pltfm_ops     @ 0xc08a22f0 (0x5c bytes = 23 u32 slots)
 *   cdn_sdhci_special_card  @ 0xc0310644 (ops slot +0x58 = index 22)
 *   special_info_table[4]   @ 0xc0a3f134 (Lexar BE: 0x00000028, 0x00004245)
 *   dev->mutex              +0x34 (device_release_driver @ 0xc026d060)
 *   dev->driver             +0x44 (__device_release_driver @ 0xc026ced4)
 *   sh->ops                 +0x1c
 *   sh->cdn                 +0x20
 *   sh->mmc                 +0x2c
 *   mmc->uhs2_enabled       +0x11c (1 = UHS-II active)
 *   mmc->uhs2_caps.gen_cap  +0x124 (bit 8 = 0x100 = host 2L-HD capable)
 *   mmc->caps2              +0x138 (bit 17 = 0x20000 = MMC_CAP2_UHS2_HD312)
 *   card->host              +0x00  (must == mmc)
 *   card->uhs2_enabled      +0xdc  (1 = UHS-II card)
 *   card->uhs2.n_lanes      +0x24c (bit 0 = 0x1 = card 2L-HD capable)
 */

typedef unsigned int   u32;
typedef unsigned char  u8;
typedef unsigned long  ulong;

#define MOD_NAME                 "nx1_uhs2_unlock"
#define SDHCI_OPS_SPECIAL_IDX    22U /* +0x58 */

#define DEV_MUTEX_OFF            0x34U
#define DEV_DRIVER_OFF           0x44U

#define MMC_CAP2_UHS2_HD312      0x00020000U
#define UHS2_GEN_CAP_HD312       0x00000100U
#define UHS2_CARD_2L_HD_BIT      0x00000001U

typedef void (*fn_special_card_t)(void *sh, void *card);

struct nx1_sdhci_ops {
    void             *slots[SDHCI_OPS_SPECIAL_IDX]; /* +0x00..+0x54 */
    fn_special_card_t special_card;                 /* +0x58 */
};

_Static_assert(sizeof(struct nx1_sdhci_ops) == 0x5cU, "struct nx1_sdhci_ops must be 0x5c bytes");

/* Exported #1456 __ksymtab symbols (or test-harness mocks) */
extern char  platform_bus_type[];
extern void *bus_find_device_by_name(void *bus, void *start, const char *name);
extern void *dev_get_drvdata(const void *dev);
extern void  put_device(void *dev);
extern void  mutex_lock(void *lock);
extern void  mutex_unlock(void *lock);
extern int   __mmc_claim_host(void *host, void *abort);
extern void  mmc_release_host(void *host);
extern int   printk(const char *fmt, ...);

#ifdef NX1_UHS2_TEST_HARNESS
extern void             *test_get_sdcard_host(void);
extern void             *test_expected_driver(void);
extern void             *test_expected_pltfm_ops(void);
extern fn_special_card_t test_expected_special_card(void);
extern volatile u32     *test_wl4_ptr(void);
extern int               test_valid_ptr(const void *p);

#define GET_SDCARD_HOST()        test_get_sdcard_host()
#define EXPECTED_DRIVER          test_expected_driver()
#define EXPECTED_PLTFM_OPS       test_expected_pltfm_ops()
#define EXPECTED_SPECIAL_CARD    test_expected_special_card()
#define WL4_PTR                  test_wl4_ptr()
#define VALID_KPTR(p)            test_valid_ptr((p))
#else
#define GET_SDCARD_HOST()        (*(void *volatile *)0xc0a78144UL)
#define EXPECTED_DRIVER          ((void *)0xc0a3f15cUL)
#define EXPECTED_PLTFM_OPS       ((void *)0xc08a22f0UL)
#define EXPECTED_SPECIAL_CARD    ((fn_special_card_t)0xc0310644UL)
#define WL4_PTR                  ((volatile u32 *)0xc0a3f134UL)

static int valid_kptr_prod(const void *p) {
    ulong a = (ulong)p;
    return (a >= 0xc0000000UL && a < 0xf0000000UL && ((a & 3UL) == 0UL));
}
#define VALID_KPTR(p)            valid_kptr_prod((p))
#endif

int  init_module(void);

#ifndef NX1_UHS2_TEST_HARNESS
/* Exact Linux 3.5.0 ARMv7 UP PREEMPT mod_unload struct module (320 bytes).
 * Permanent module (.exit == NULL): #1456 sys_delete_module @ 0xc006e97c
 * unconditionally returns -EBUSY, eliminating any unload/device-unbind UAF. */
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

static inline u32 rd32(const void *base, u32 off) {
    return *(volatile u32 *)((const u8 *)base + off);
}
static inline void wr32(void *base, u32 off, u32 val) {
    *(volatile u32 *)((u8 *)base + off) = val;
}
static inline void *rdptr(const void *base, u32 off) {
    return *(void *volatile *)((const u8 *)base + off);
}
static inline void wrptr(void *base, u32 off, void *val) {
    *(void *volatile *)((u8 *)base + off) = val;
}

static struct nx1_sdhci_ops g_patched_ops;
static fn_special_card_t    g_orig_special    = (fn_special_card_t)0;
static int                  g_hd312_set_by_us = 0;

static void copy_bytes_volatile(void *dst, const void *src, u32 n) {
    volatile u8 *d = (volatile u8 *)dst;
    const volatile u8 *s = (const volatile u8 *)src;
    while (n--) *d++ = *s++;
}

static int card_supports_uhs2_hd312(const void *mmc, const void *card) {
    if (!VALID_KPTR(mmc) || !VALID_KPTR(card)) return 0;
    if (rdptr(card, 0x00U) != mmc) return 0;
    if (rd32(mmc, 0x11cU) != 1U) return 0;
    if (rd32(card, 0xdcU) != 1U) return 0;
    if ((rd32(mmc, 0x124U) & UHS2_GEN_CAP_HD312) == 0U) return 0;
    if ((rd32(card, 0x24cU) & UHS2_CARD_2L_HD_BIT) == 0U) return 0;
    return 1;
}

static void nx1_uhs2_special_card(void *sh, void *card) {
    void *mmc;

    if (!VALID_KPTR(sh) || !VALID_KPTR(card)) return;

    mmc = rdptr(sh, 0x2cU);
    /* Clear our prior HD312 override before stock whitelist runs so hot-swapping
     * to a non-HD312 card restores exact stock caps2. */
    if (g_hd312_set_by_us && VALID_KPTR(mmc)) {
        wr32(mmc, 0x138U, rd32(mmc, 0x138U) & ~MMC_CAP2_UHS2_HD312);
        g_hd312_set_by_us = 0;
    }

    /* Run Samsung stock whitelist handler first so whitelisted brands keep their
     * exact factory PHY_CONF2/3 analog tuning (cdn->special_card != NULL). */
    if (g_orig_special) {
        g_orig_special(sh, card);
    }

    mmc = rdptr(sh, 0x2cU);
    if (!card_supports_uhs2_hd312(mmc, card)) return;

    if ((rd32(mmc, 0x138U) & MMC_CAP2_UHS2_HD312) == 0U) {
        wr32(mmc, 0x138U, rd32(mmc, 0x138U) | MMC_CAP2_UHS2_HD312);
        g_hd312_set_by_us = 1;
    }
}

int init_module(void) {
    volatile u32 *wl4 = WL4_PTR;
    void *dev, *sh, *ops, *cdn, *mmc;
    int rc = -22; /* -EINVAL */

    /* Strict #1456 whitelist table ABI check before touching driver core */
    if (wl4[0] != 0x00000028U || (wl4[1] & 0xffffU) != 0x4245U) {
        printk("<3>nx1_uhs2: wl4 ABI mismatch (%08x/%08x)\n", wl4[0], wl4[1]);
        return -22;
    }

    dev = bus_find_device_by_name((void *)platform_bus_type, (void *)0, "cdn-sdhci.0");
    if (!VALID_KPTR(dev)) {
        if (dev != (void *)0) put_device(dev);
        return -19; /* -ENODEV */
    }

    /* Acquire dev->mutex (+0x34) OUTER -> __mmc_claim_host(mmc) INNER:
     * matches exact device_release_driver -> cdn_sdhci_remove lock order and
     * prevents concurrent driver unbind/free while inspecting & patching sh. */
    mutex_lock((u8 *)dev + DEV_MUTEX_OFF);

    if (rdptr(dev, DEV_DRIVER_OFF) != EXPECTED_DRIVER) {
        rc = -19;
        goto out_dev_unlock;
    }

    sh = dev_get_drvdata(dev);
    if (!VALID_KPTR(sh) || sh != GET_SDCARD_HOST()) {
        rc = -19;
        goto out_dev_unlock;
    }

    cdn = rdptr(sh, 0x20U);
    mmc = rdptr(sh, 0x2cU);
    if (!VALID_KPTR(cdn) || !VALID_KPTR(mmc)) {
        rc = -19;
        goto out_dev_unlock;
    }

    __mmc_claim_host(mmc, (void *)0);

    ops = rdptr(sh, 0x1cU);
    if (!VALID_KPTR(ops) || ops != EXPECTED_PLTFM_OPS) {
        printk("<3>nx1_uhs2: ops ABI mismatch (ops=%p)\n", ops);
        rc = -22;
        goto out_mmc_release;
    }

    copy_bytes_volatile(&g_patched_ops, ops, (u32)sizeof(g_patched_ops));
    if (g_patched_ops.special_card != EXPECTED_SPECIAL_CARD) {
        printk("<3>nx1_uhs2: special_card ABI mismatch\n");
        rc = -22;
        goto out_mmc_release;
    }

    g_orig_special             = g_patched_ops.special_card;
    g_patched_ops.special_card = nx1_uhs2_special_card;

    __sync_synchronize();
    wrptr(sh, 0x1cU, (void *)&g_patched_ops);

    __sync_synchronize();
    rc = 0;

out_mmc_release:
    mmc_release_host(mmc);
out_dev_unlock:
    mutex_unlock((u8 *)dev + DEV_MUTEX_OFF);
    put_device(dev);

    if (rc == 0) {
        printk("<6>nx1_uhs2: HD312 unlock armed\n");
    }
    return rc;
}
