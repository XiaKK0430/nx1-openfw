#include <stdint.h>
#include "bias_cal_abi.h"

/* ============================================================================
 * NX1 R80e In-Camera 2D Sensor Bias Calibration — RTOS Engine
 *
 * Linked at 0x80153200..0x80154bff (verified debug-CLI-only CFEDebugProcess dead space).
 * Mailbox at 0x80154c00..0x80154eff (768 B, 64-byte aligned, boot-zeroed):
 *   0x000..0x07f (128 B): Linux-write / RTOS-read ONLY (inv before read!)
 *   0x080..0x1ff (384 B): RTOS-write / Linux-read ONLY (clean after write!)
 *
 * Nine 4-byte branch hooks in R78 RTOS (ZERO hooks on LiveView/Video/Burst/LTNR):
 *   1) 0x8019e5c8 (Create Normal Recipe -> RECIPE_PAGE_PP):
 *        bl 0x8019fa44 -> bl bias_normal_recipe_pp_hook
 *   2) 0x8019fbb0 (RECIPE_PAGE_PP -> AddLRCMaterial):
 *        bl 0x8019f7ec -> bl bias_add_lrc_hook
 *   3) 0x8018c040 (CMaterial_PP_Core_Still_Single::postProcess):
 *        bl 0x801e672c -> bl bias_post_hook
 *   4) 0x800e7198 (CAP_ADJ image format builder -> get imgOpt):
 *        bl 0x800e1708 -> bl bias_cal_imgopt_hook
 *   5) 0x801e5ca8 (pp_apply_blocks -> get_prop(1) ADJUST_MODE check):
 *        bl 0x8006cb64 -> bl bias_cal_nonadjust_mode_hook
 *   6) 0x802289cc (CPP_Capture::set_crop_obr -> get_prop(1) ADJUST_MODE check):
 *        bl 0x8006cb64 -> bl bias_cal_nonadjust_mode_hook
 *   7) 0x8014f1d4 (CapSetPPCore -> IQ_SetMode(2) Normal Still instead of 4):
 *        bl 0x8006cb64 -> bl bias_cal_nonadjust_mode_hook
 *   8) 0x8014dbf4 (getWaveDetectionWindow -> Normal Still window):
 *        bl 0x8006cb64 -> bl bias_cal_nonadjust_mode_hook
 *   9) 0x800e272c (CAP_ADJ ShutterUs override guard -> keep 976us Tv=160):
 *        bl 0x8006cb64 -> bl bias_cal_nonadjust_mode_hook
 * ============================================================================ */

typedef struct {
    uint8_t  enable;
    uint8_t  fmt;       /* 1=14b packed, 2=12b packed, 3=10b, 4=16b */
    uint16_t pad;
    uint32_t addr;
    uint32_t width;
    uint32_t height;
    uint32_t stride;    /* must be 16-byte aligned */
} pp_dma_desc_t;        /* 20 B — passed by value to 0x80494220 */

typedef struct {
    uint32_t width;
    uint32_t height;
    uint8_t  bayer;     /* 0..3 -> 0x20800000[9:8] */
    uint8_t  pad[3];
} pp_top_cfg_t;

#ifdef BIAS_CAL_HOST_TEST
#include <string.h>

extern bias_cal_mailbox_t *hal_mbox(void);
extern void hal_stock_boot_init(void) __attribute__((weak));
extern uint32_t hal_mmio_rd(uint32_t addr);
extern void hal_mmio_wr(uint32_t addr, uint32_t val);
extern uint64_t hal_ticks26(void);
extern void hal_dcache(void *addr, uint32_t len, uint32_t op);
extern void *hal_cap_alloc(uint32_t bytes, uint32_t hint_page);
extern void hal_cap_free(void *ptr);
extern int hal_cap_mgr_ready(void);
extern void hal_sleep_ms(uint32_t ms);
extern int hal_stock_creceiver_recv(void *receiver);
extern int hal_stock_sleep_wrap(uint32_t a0, uint32_t a1, uint32_t a2, uint32_t ms);
extern void hal_pp_top(const pp_top_cfg_t *cfg);
extern void hal_pp_dma(pp_dma_desc_t r0, pp_dma_desc_t r1, pp_dma_desc_t w);
extern void hal_pp_start(void);
extern void hal_pp_r00_b19(uint32_t arg);
extern void hal_pp_stop(void);
extern void hal_pp_sw_reset(void);
extern void *hal_stock_get_pp(void);
extern void *hal_get_capture_info(void *recipe_maker);
extern uint32_t hal_sv_to_iso(uint32_t sv);
extern void *hal_stock_recipe_page_pp(void *recipe_maker, uint32_t arg1);
extern void *hal_stock_add_lrc(void *recipe_maker, void *page, uint32_t mode);
extern void *hal_stock_recipe_page_ipc(void *recipe_maker, void *pp_mat,
                                       uint32_t a2, uint32_t a3, uint32_t a4);
extern uint32_t hal_stock_is_high_iso_nr(void *cap_info);
extern uint32_t hal_material_add_dep(void *mat, void *dep);
extern uint32_t hal_stock_get_prop(void *prop_mgr, uint32_t prop_id);
extern uint32_t hal_get_prop_u32(uint32_t prop_id);
extern int hal_stock_damp_shift(void *dsh_cfg);
extern int hal_stock_damp_ctrl(void *damp_cfg);
extern void *hal_pp_core_if_get(void);
extern uint32_t hal_stock_is_bulb_mode(void *self);
extern volatile uint32_t *hal_irq_cb_tbl(void);
extern volatile uint32_t *hal_pp_path_shadow(void);
extern volatile uint32_t *hal_pp_dpc_shadow(void);
extern volatile uint32_t *hal_pp_cfpn_shadow(void);
extern volatile uint32_t *hal_pp_fc0_shadow(void);
extern volatile uint32_t *hal_pp_f00_shadow(void);
extern void hal_on_poll_wait(void);
#else
#define MMIO_RD(a)      (*(volatile uint32_t *)(uintptr_t)(a))
#define MMIO_WR(a, v)   (*(volatile uint32_t *)(uintptr_t)(a) = (uint32_t)(v))

static inline bias_cal_mailbox_t *hal_mbox(void) {
    return (bias_cal_mailbox_t *)(uintptr_t)BIAS_MAILBOX_VA;
}
static inline uint32_t hal_mmio_rd(uint32_t addr) { return MMIO_RD(addr); }
static inline void hal_mmio_wr(uint32_t addr, uint32_t val) { MMIO_WR(addr, val); }
static __attribute__((noinline)) void hal_dcache(void *addr, uint32_t len, uint32_t op) {
    ((void (*)(void *, uint32_t, uint32_t))0x804aa458U)(addr, len, op);
}
static __attribute__((noinline)) void hal_cap_free(void *ptr) {
    if (!ptr) return;
    void *mgr = ((void *(*)(void))0x800869f4U)();
    if (!mgr) return;
    uint32_t vt = *(volatile uint32_t *)mgr;
    ((void (*)(void *, void *))(*(volatile uint32_t *)(vt + 0x60U)))(mgr, ptr);
}
static __attribute__((noinline)) void *hal_cap_alloc(uint32_t bytes, uint32_t hint_page) {
    void *mgr = ((void *(*)(void))0x800869f4U)();
    if (!mgr) return 0;
    uint32_t pages = (bytes + 0x3fffU) >> 14U;
    /* Call CCaptureMemoryManager::alloc_core (0x8008b380) directly:
     *   - hint_page == 0xffffffffU: pool=34, start=-1, nonblock=1, dir=2
     *       -> TOP-DOWN NonCache (~0xf7000000 inside [0xc0000000..0xfeafe000)).
     *       Ideal for persistent res_cap_pa (0 MB taken from 416 MB Cached pool,
     *       zero A7 D-cache pollution, >1 GB away from wdma_pa).
     *   - hint_page != 0xffffffffU: pool=35, start=hint_page, nonblock=1, dir=0
     *       -> A7-exclusive CACHED ([0xa6000000..0xbfffffff)) at chosen page.
     *       Ideal for cal_accum_pa so 16-frame CPU RMW stays at full ~630 ms/frame. */
    uint32_t pool = (hint_page == 0xffffffffU) ? 34U : 35U;
    uint32_t dir  = (hint_page == 0xffffffffU) ? 2U  : 0U;
    typedef void *(*cap_alloc_core_fn)(void *, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t);
    void *p = ((cap_alloc_core_fn)0x8008b380U)(mgr, pages, pool, hint_page, 1U, dir);
    uint32_t pa = (uint32_t)(uintptr_t)p;
    if (pa >= 0xa6000000U && pa <= (0xfeafe000U - bytes)) {
        return p;
    }
    if (pa >= 0x96000000U && pa != 0xffffffffU) {
        hal_cap_free(p);
    }
    return 0;
}
static inline int hal_cap_mgr_ready(void) {
    /* Passive read-only check of CCaptureMemoryManager Meyers guard + singleton + init-done
     * (verified at 0x800869f4..0x80086b58 & 0x8008a558..0x8008a5a0):
     *   [mgr+4] bit 0 == 1 (m_bInitialized) && [mgr+0x1a8120] == 0x4000 (0xa6000000 16KB page idx). */
    if ((*(volatile uint32_t *)(uintptr_t)0x81dbdf9cU & 1U) == 0U) return 0;
    uint32_t mgr = *(volatile uint32_t *)(uintptr_t)0x81dbdfc4U;
    if (mgr == 0U) return 0;
    return ((*(volatile uint8_t *)(uintptr_t)(mgr + 4U) & 1U) != 0U) &&
           (*(volatile uint32_t *)(uintptr_t)(mgr + 0x1a8120U) == 0x4000U);
}
static inline void hal_sleep_ms(uint32_t ms) {
    ((void (*)(uint32_t))0x804aa6c8U)(ms);
}
static inline int hal_stock_creceiver_recv(void *receiver) {
    return ((int (*)(void *))0x8005956cU)(receiver);
}
static inline int hal_stock_sleep_wrap(uint32_t a0, uint32_t a1, uint32_t a2, uint32_t ms) {
    return ((int (*)(uint32_t, uint32_t, uint32_t, uint32_t))0x80041260U)(a0, a1, a2, ms);
}
static inline void hal_pp_top(const pp_top_cfg_t *c) { ((void (*)(const pp_top_cfg_t *))0x80493564U)(c); }
static inline void hal_pp_dma(pp_dma_desc_t r0, pp_dma_desc_t r1, pp_dma_desc_t w) {
    ((void (*)(pp_dma_desc_t, pp_dma_desc_t, pp_dma_desc_t))0x80494220U)(r0, r1, w);
}
static inline void hal_pp_start(void) { ((void (*)(void))0x8009b820U)(); }
static inline void hal_pp_r00_b19(uint32_t arg) { ((void (*)(uint32_t))0x8009b5dcU)(arg); }
static inline void hal_pp_stop(void) { ((void (*)(void))0x80494564U)(); }
static inline void hal_pp_sw_reset(void) { ((void (*)(void))0x801e4a5cU)(); }
static inline void *hal_stock_get_pp(void) { return ((void *(*)(void))0x801e672cU)(); }
static void *hal_get_capture_info(void *recipe_maker) {
    void *base = ((void *(*)(void *))0x8016a6e0U)(recipe_maker);
    if (!base) return 0;
    return ((void *(*)(void *, uint32_t, uint32_t, uint32_t))0x804f39c4U)(
        base, 0x806e1d40U, 0x80555840U, 0U);
}
static inline uint32_t hal_sv_to_iso(uint32_t sv) {
    /* Exact match to stock 0x800ce2a0 lookup table at 0x80554760 + 0x43c = 0x80554b9c */
    uint32_t idx = sv - 64U;
    if (idx > 167U) return 100U;
    return ((const uint32_t *)(uintptr_t)0x80554b9cU)[idx];
}
static inline void *hal_stock_recipe_page_pp(void *recipe_maker, uint32_t arg1) {
    return ((void *(*)(void *, uint32_t))0x8019fa44U)(recipe_maker, arg1);
}
static inline void *hal_stock_add_lrc(void *recipe_maker, void *page, uint32_t mode) {
    return ((void *(*)(void *, void *, uint32_t))0x8019f7ecU)(recipe_maker, page, mode);
}
static inline void *hal_stock_recipe_page_ipc(void *recipe_maker, void *pp_mat,
                                              uint32_t a2, uint32_t a3, uint32_t a4) {
    return ((void *(*)(void *, void *, uint32_t, uint32_t, uint32_t))0x801a0ef8U)(
        recipe_maker, pp_mat, a2, a3, a4);
}
static inline uint32_t hal_stock_is_high_iso_nr(void *cap_info) {
    return ((uint32_t (*)(void *))0x800e1514U)(cap_info);
}
static inline uint32_t hal_material_add_dep(void *mat, void *dep) {
    return ((uint32_t (*)(void *, void *))0x80165f44U)(mat, dep);
}
static inline uint32_t hal_stock_get_prop(void *prop_mgr, uint32_t prop_id) {
    return ((uint32_t (*)(void *, uint32_t))0x8006cb64U)(prop_mgr, prop_id);
}
static inline uint32_t hal_get_prop_u32(uint32_t prop_id) {
    void *mgr = ((void *(*)(void))0x8006cdd8U)();
    uint32_t val = 0U;
    if (mgr) {
        ((void (*)(void *, uint32_t, uint32_t *))0x8006cab8U)(mgr, prop_id, &val);
    }
    return val;
}
static inline int hal_stock_damp_shift(void *dsh_cfg) {
    return ((int (*)(void *))0x8049479cU)(dsh_cfg);
}
static inline int hal_stock_damp_ctrl(void *damp_cfg) {
    return ((int (*)(void *))0x80493a34U)(damp_cfg);
}
static inline void *hal_pp_core_if_get(void) {
    return ((void *(*)(void))0x802bae9cU)();
}
static inline uint32_t hal_stock_is_bulb_mode(void *self) {
    return ((uint32_t (*)(void *))0x8038d354U)(self);
}
static inline volatile uint32_t *hal_irq_cb_tbl(void) { return (volatile uint32_t *)0x813cb698U; }
static inline volatile uint32_t *hal_pp_path_shadow(void) { return (volatile uint32_t *)0x81dba804U; }
static inline volatile uint32_t *hal_pp_dpc_shadow(void) { return (volatile uint32_t *)(0x81dba804U - 0x14U); }
static inline volatile uint32_t *hal_pp_cfpn_shadow(void) { return (volatile uint32_t *)(0x81dba804U + 0x180U); }
static inline volatile uint32_t *hal_pp_f00_shadow(void) { return (volatile uint32_t *)(0x81dba804U + 0x178U); }
static inline volatile uint32_t *hal_pp_fc0_shadow(void) { return (volatile uint32_t *)(0x81dba804U + 0x17cU); }
static inline void hal_on_poll_wait(void) { __asm__ volatile("" ::: "memory"); }
#endif

/* A7 reset @ 0x80000ed8: DDR is uncached and no RTOS tasks are running. */
#ifdef BIAS_CAL_HOST_TEST
void bias_rtos_boot_hook(void) {
    bias_cal_mailbox_t *m = hal_mbox();
    memset((uint8_t *)m + BIAS_MBOX_RTOS_OFF, 0,
           __builtin_offsetof(bias_cal_mailbox_t, rtos_boot_epoch) - BIAS_MBOX_RTOS_OFF);
    uint32_t ep = m->rtos_boot_epoch + 1U;
    if (ep == 0U) ep = 1U;
    m->rtos_boot_tag = 0x52383048U;
    m->rtos_boot_epoch = ep;
    if (hal_stock_boot_init) hal_stock_boot_init();
}
#else
__attribute__((naked, used)) void bias_rtos_boot_hook(void) {
    __asm__ volatile(
        "push {r0-r3, lr}\n\t"
        "ldr r0, 2f\n\t"
        "add r1, r0, #0x170\n\t"
        "mov r2, #0\n"
        "1:\n\t"
        "str r2, [r0], #4\n\t"
        "cmp r0, r1\n\t"
        "bcc 1b\n\t"
        "ldr r2, [r1]\n\t"
        "adds r2, r2, #1\n\t"
        "moveq r2, #1\n\t"
        "ldr r3, 3f\n\t"
        "str r3, [r1, #-0x170]\n\t"
        "dsb sy\n\t"
        "str r2, [r1]\n\t"
        "dsb sy\n\t"
        "pop {r0-r3, lr}\n\t"
        "ldr pc, 4f\n"
        "2: .word 0x80154c80\n"
        "3: .word 0x52383048\n"
        "4: .word 0x800002a4\n");
}
#endif

static __attribute__((noinline)) void mem_zero32(void *p, uint32_t nwords) {
    uint32_t *d = (uint32_t *)p;
#ifdef BIAS_CAL_HOST_TEST
    memset(d, 0, (size_t)nwords << 2U);
#else
    uint32_t n8 = nwords >> 3U;
    __asm__ volatile(
        "mov r2, #0\n\t"
        "mov r3, #0\n\t"
        "mov r4, #0\n\t"
        "mov r5, #0\n\t"
        "1:\n\t"
        "stmia %[d]!, {r2-r5}\n\t"
        "stmia %[d]!, {r2-r5}\n\t"
        "subs %[n], %[n], #1\n\t"
        "bne 1b\n\t"
        : [d] "+&r"(d), [n] "+&r"(n8)
        :
        : "r2", "r3", "r4", "r5", "cc", "memory"
    );
#endif
}

static __attribute__((noinline)) void burst_copy32(uint32_t *dst, const uint32_t *src, uint32_t nwords) {
#ifdef BIAS_CAL_HOST_TEST
    memcpy(dst, src, (size_t)nwords << 2U);
#else
    uint32_t n8 = nwords >> 3U;
    if (n8 != 0U) {
        __asm__ volatile(
            "1:\n\t"
            "ldmia %[s]!, {r3-r10}\n\t"
            "stmia %[d]!, {r3-r10}\n\t"
            "subs %[n], %[n], #1\n\t"
            "bne 1b\n\t"
            : [d] "+&r"(dst), [s] "+&r"(src), [n] "+&r"(n8)
            :
            : "r3", "r4", "r5", "r6", "r7", "r8", "r9", "r10", "cc", "memory"
        );
    }
    uint32_t tail = nwords & 7U;
    while (tail--) *dst++ = *src++;
#endif
}

/* Strict non-coherent A7<->A9 cache helpers:
 *   Region A (0x000..0x07f): Linux writes ONLY; RTOS invalidates before read.
 *   Region B (0x080..0x1ff): RTOS writes ONLY; RTOS cleans after write. */
static __attribute__((noinline)) void mbox_inv_host(bias_cal_mailbox_t *m) {
    hal_dcache((uint8_t *)m + BIAS_MBOX_HOST_OFF, BIAS_MBOX_HOST_SIZE, 2U);
}

static __attribute__((noinline)) void mbox_clean_rtos(bias_cal_mailbox_t *m) {
    hal_dcache((uint8_t *)m + BIAS_MBOX_RTOS_OFF, BIAS_MBOX_RTOS_SIZE, 1U);
}

static __attribute__((noinline)) int mbox_valid(bias_cal_mailbox_t *m) {
    mbox_inv_host(m);
    m->rtos_boot_tag = 0x52383048U; /* "R80H" */
    if (m->magic != BIAS_MAILBOX_MAGIC) return 0;
    uint32_t ep = m->rtos_boot_epoch;
    return (ep == 0U || m->host_ack_epoch == ep);
}

static inline int cal_session_active(const bias_cal_mailbox_t *m) {
    return (m->cal_cmd == BIAS_CAL_CMD_START &&
            m->cal_cmd_seq != 0U &&
            m->cal_ack_seq != m->cal_cmd_seq);
}

static __attribute__((noinline)) uint32_t hal_ticks32(void) {
#ifdef BIAS_CAL_HOST_TEST
    return (uint32_t)hal_ticks26();
#else
    /* DRIMe V SYSTIMER (0x06002000): reading HI32 (+0x60) latches LO32 (+0x64)
     * (verified in NX1 bootloader 0x0200119c: ldr r2,[r3,#0x60]; ldr r0,[r3,#0x64]). */
    volatile uint32_t *st = (volatile uint32_t *)(uintptr_t)0x06002000U;
    (void)st[0x60U >> 2];
    return st[0x64U >> 2];
#endif
}

static void isr_wdma_done(void) {
    bias_cal_mailbox_t *m = hal_mbox();
    m->isr_t_wdma_lo = hal_ticks32();
    m->isr_irq_mask |= (1U << 6);
}
static void isr_rdma0_done(void) {
    hal_mbox()->isr_irq_mask |= (1U << 12);
}
static void isr_rdma1_done(void) {
    hal_mbox()->isr_irq_mask |= (1U << 14);
}

static inline uint32_t pp_rd(uint32_t off) {
    return hal_mmio_rd(0x20800000U + off);
}

static inline void pp_wr(uint32_t off, uint32_t val) {
    hal_mmio_wr(0x20800000U + off, val);
}

static void write_damp_shift_both(uint32_t val) {
    uint32_t r00 = pp_rd(0x0000U);
    pp_wr(0x0000U, r00 | 8U);
    pp_wr(0x0040U, val);
    pp_wr(0x0000U, r00 & ~8U);
    pp_wr(0x0040U, val);
}

static inline uint32_t uqadd16_u32(uint32_t a, uint32_t b) {
    uint32_t r;
    __asm__("uqadd16 %0, %1, %2" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

/* Unpack n4 * 4 packed 14-bit Bayer pixels (7 B/group from Normal Cacheable memory; SCTLR.A == 0)
 * using 2 single-cycle ARMv7 loads (bytes [0..3] & [3..6]) + 2 UQADD16 ops, zero stack spills. */
static __attribute__((noinline)) void accum_packed14_chunk(const uint8_t *s, uint32_t *d, uint32_t n4) {
    while (n4--) {
        uint32_t w0, w1;
        __builtin_memcpy(&w0, s, 4U);
        __builtin_memcpy(&w1, s + 3U, 4U);
        s += 7;
        uint32_t p0 =  w0 & 0x3fffU;
        uint32_t p1 = (w0 >> 14) & 0x3fffU;
        uint32_t p2 = (w1 >> 4)  & 0x3fffU;
        uint32_t p3 =  w1 >> 18;
        d[0] = uqadd16_u32(d[0], p0 | (p1 << 16));
        d[1] = uqadd16_u32(d[1], p2 | (p3 << 16));
        d += 2;
    }
}

#define BIAS_THUMB __attribute__((target("thumb")))

/* Cache-aware accumulator for validated 6496x4336 (stride 11584) 14-bit packed frames:
 * runs directly when both buffers are A7 Cached (<0xc0000000), or streams 128-pixel chunks
 * via 32-byte AXI INCR8 bursts (ldmia/stmia {r3-r10}) through 480 B L1-cached stack buffers
 * whenever either wdma_pa or accum_pa is Non-Cached (>=0xc0000000). */
static BIAS_THUMB void accum_packed14_frame(const uint8_t *src, uint16_t *dst) {
    uint32_t src_tmp[56]; /* 224 B = 128 packed 14-bit pixels = 7 x 32 B bursts */
    uint32_t acc_tmp[64]; /* 256 B = 128 uint16_t accum pixels = 8 x 32 B bursts */
#ifdef BIAS_CAL_HOST_TEST
    const uint32_t nc = 3U;
#else
    const uint32_t nc = ((uint32_t)(uintptr_t)src >= 0xc0000000U ? 1U : 0U) |
                        ((uint32_t)(uintptr_t)dst >= 0xc0000000U ? 2U : 0U);
#endif
    for (uint32_t y = 0U; y < BIAS_HEIGHT; y++) {
        const uint8_t *s = src;
        uint32_t *d = (uint32_t *)dst;
        src += BIAS_STRIDE;
        dst += BIAS_WIDTH;
        if (nc == 0U) {
            accum_packed14_chunk(s, d, BIAS_WIDTH >> 2U);
            continue;
        }
        for (uint32_t rem = BIAS_WIDTH >> 4U; rem != 0U; ) {
            uint32_t c16 = (rem > 8U) ? 8U : rem; /* 8*16 = 128 px (tail 6*16 = 96 px) */
            uint32_t sw = c16 * 7U;               /* 56 or 42 u32 words */
            uint32_t dw = c16 << 3U;              /* 64 or 48 u32 words */
            const uint8_t *sp = s;
            uint32_t *dp = d;
            if (nc & 1U) { burst_copy32(src_tmp, (const uint32_t *)s, sw); sp = (const uint8_t *)src_tmp; }
            if (nc & 2U) { burst_copy32(acc_tmp, d, dw); dp = acc_tmp; }
            accum_packed14_chunk(sp, dp, c16 << 2U);
            if (nc & 2U) burst_copy32(d, acc_tmp, dw);
            s += sw << 2U;
            d += dw;
            rem -= c16;
        }
    }
}

/* Offsets from PP_CORE base 0x20800000 (indices 36..40 = 1400, 1800, 2100, 5000, 7800) */
static const uint16_t kSaveOffs[41] = {
    0x0000U, 0x0004U, 0x001cU, 0x0024U, 0x002cU, 0x0040U, 0x0044U, 0x0048U,
    0x0308U, 0x0324U, 0x0340U, 0x0400U, 0x0500U, 0x0600U, 0x0700U, 0x0800U,
    0x0804U, 0x0808U, 0x080cU, 0x0810U, 0x0814U, 0x0818U, 0x081cU, 0x0820U,
    0x0824U, 0x0900U, 0x0a00U, 0x0b00U, 0x0b04U, 0x0b08U, 0x0b0cU, 0x0b10U,
    0x0c00U, 0x1000U, 0x1100U, 0x1274U, 0x1400U, 0x1800U, 0x2100U, 0x5000U,
    0x7800U,
};

/* Silicon-proven R79j 39.134 ms full-frame 14-bit in-place PP_DSR + PP_DAMP pass.
 * Non-destructively saves and restores every PP_CORE register, shadow, and IRQ callback.
 * Returns 1 on WDMA_DONE, 0 on gate/timeout failure. */
static int run_inplace_bias_m2m(
    bias_cal_mailbox_t *m,
    uint32_t wdma_pa, uint32_t dark_pa, uint8_t bayer,
    uint32_t dsr_gain, uint32_t damp_oa)
{
    /* Verify CMU & PMU gates are open */
    uint32_t cmu_g = hal_mmio_rd(0x10400084U);
    uint32_t pmu_b = 0x10403000U;
    uint32_t pmu_p = hal_mmio_rd(pmu_b + 0x70U);
    uint32_t pmu_i = hal_mmio_rd(pmu_b + 0x84U);
    uint32_t pmu_l = hal_mmio_rd(pmu_b + 0x34U);
    uint32_t iso_blocked = (pmu_i != 0xffffffffU) && ((pmu_i & 1U) != 0U);
    if (((cmu_g & 0x1800U) != 0x1800U) || (pmu_p & 1U) || iso_blocked || (pmu_l & 1U)) {
        m->shots_err_gate++;
        return 0;
    }

    /* Snapshot ALL live Still PP_CORE registers */
    uint32_t saved[41];
    for (uint32_t i = 0; i < 41U; i++) saved[i] = pp_rd(kSaveOffs[i]);
    uint32_t old_s7f0  = *hal_pp_dpc_shadow();
    uint32_t old_s97c  = *hal_pp_f00_shadow();
    uint32_t old_s980  = *hal_pp_fc0_shadow();
    uint32_t old_s984  = *hal_pp_cfpn_shadow();
    pp_wr(0x0000U, saved[0] | 8U);
    uint32_t old_r40_b1 = pp_rd(0x0040U);
    pp_wr(0x0000U, saved[0]);

    volatile uint32_t *cb = hal_irq_cb_tbl();
    volatile uint32_t *sh = hal_pp_path_shadow();
    uint32_t old_cb6  = cb[6];
    uint32_t old_cb12 = cb[12];
    uint32_t old_cb14 = cb[14];
    uint32_t old_sh0  = sh[0];
    uint32_t old_sh1  = sh[1];
    uint32_t old_sh2  = sh[2];

    /* Reset & stop PP_CORE, then assert r00[19] = 1 (immediate register writes) */
    hal_pp_sw_reset();
    hal_pp_stop();
    hal_pp_r00_b19(0U);

    /* Disable ALL non-DSR/non-DAMP sub-blocks while r00[19] == 1 */
    static const uint8_t kClrBit0Idx[9] = { 12U, 13U, 14U, 26U, 34U, 36U, 38U, 39U, 40U };
    static const uint16_t kZeroOffs[11] = {
        0x0048U, 0x0900U, 0x0c00U, 0x0f00U, 0x0fc0U,
        0x0804U, 0x0808U, 0x0818U, 0x081cU, 0x0820U, 0x0824U,
    };
    for (uint32_t i = 0U; i < 9U; i++) {
        uint32_t idx = kClrBit0Idx[i];
        pp_wr(kSaveOffs[idx], saved[idx] & ~1U);
    }
    for (uint32_t i = 0U; i < 11U; i++) pp_wr(kZeroOffs[i], 0U);
    pp_wr(0x0400U, saved[11] & ~0x00010001U);
    pp_wr(0x0d00U, old_s984  & ~(1U << 29));
    pp_wr(0x1000U, saved[33] & ~0x10001000U);
    pp_wr(0x1274U, saved[35] & ~0x80000000U);
    pp_wr(0x1800U, saved[37] & ~(1U << 28));
    pp_wr(0x7000U, old_s7f0  & ~1U);
    sh[0] &= ~0x0000ff00U;
    sh[2] &= ~0x0000ff00U;

    cb[6]  = (uint32_t)(uintptr_t)&isr_wdma_done;
    cb[12] = (uint32_t)(uintptr_t)&isr_rdma0_done;
    cb[14] = (uint32_t)(uintptr_t)&isr_rdma1_done;
    pp_wr(0x001cU, (1U << 6) | (1U << 12) | (1U << 14));

    pp_top_cfg_t top;
    top.width  = BIAS_WIDTH;
    top.height = BIAS_HEIGHT;
    top.bayer  = bayer & 3U;
    top.pad[0] = top.pad[1] = top.pad[2] = 0U;
    hal_pp_top(&top);

    /* Exact Path 8 mux WITHOUT clearing r00[19] */
    pp_wr(0x0004U, pp_rd(0x0004U) & ~0x00001000U);
    pp_wr(0x0024U, 0x01010010U);
    sh[0] = (sh[0] & ~0xffU) | 8U;

    /* Configure PP_DSR (Path 8: RDMA0=MasterBias, RDMA1=ShotRAW, shift=12, gain=dsr_gain) */
    uint32_t g32 = ((dsr_gain & 0x3fffU) << 16) | (dsr_gain & 0x3fffU);
    pp_wr(0x080cU, BIAS_DSR_SHIFT);
    pp_wr(0x0810U, g32);
    pp_wr(0x0814U, g32);
    pp_wr(0x0800U, 1U); /* path_sel=0, dsr_en=1 */

    /* Configure PP_DAMP: 1.0x unity gain, DSH=0, OA=damp_oa (bidirectional [0, 16383] clamp!) */
    write_damp_shift_both(0U);
    uint32_t oa32 = ((damp_oa & 0xffffU) << 16) | (damp_oa & 0xffffU);
    pp_wr(0x0b04U, 0x10001000U);
    pp_wr(0x0b08U, 0x10001000U);
    pp_wr(0x0b0cU, oa32);
    pp_wr(0x0b10U, oa32);
    pp_wr(0x0b00U, 0x00010101U);

    /* Configure DMA: RDMA0=MasterBias, RDMA1=WDMA, WDMA=WDMA (IN-PLACE!) */
    pp_dma_desc_t r0, r1, wd;
    r0.enable = 1U; r0.fmt = 1U; r0.pad = 0U; r0.addr = dark_pa;
    r0.width = BIAS_WIDTH; r0.height = BIAS_HEIGHT; r0.stride = BIAS_STRIDE;
    r1 = r0; r1.addr = wdma_pa;
    wd = r1;
    hal_pp_dma(r0, r1, wd);

    /* Exact stock M2M SRAM split: R0=128, R1=128, W=384 (kSaveOffs[8..10] = 0x308/0x324/0x340) */
    for (uint32_t i = 0U; i < 3U; i++) {
        uint32_t off = kSaveOffs[8U + i];
        uint32_t sz  = (i == 2U) ? 384U : 128U;
        pp_wr(off, (pp_rd(off) & ~(0x3ffU << 12)) | (sz << 12));
    }

    m->isr_irq_mask = 0U;
    m->isr_t_wdma_lo = 0U;
    pp_wr(0x0020U, 0xffffffffU);

    uint32_t t0 = hal_ticks32();
    hal_pp_start();

    int ok = 1;
    uint32_t seen_irq = 0U;
    uint32_t t1 = 0U;
    int rdma_seen = 0;
    uint32_t t_rdma_done = 0U;
    const uint32_t limit = 26U * 500000U; /* 500 ms hard safety timeout */
    const uint32_t drain = 26U * 1500U;   /* 1.5 ms WDMA FIFO drain after RDMA0+RDMA1 done */
    while (1) {
        uint32_t hw = pp_rd(0x0018U);
        seen_irq |= m->isr_irq_mask | hw;
        if ((seen_irq & (1U << 6)) != 0U) {
            t1 = m->isr_t_wdma_lo ? m->isr_t_wdma_lo : hal_ticks32();
            break;
        }
        /* Under r00[19]==1 (direct-write mode), PP_TOP holds Still's 6608x4384 shadow height so
         * WDMA writes all 4336 rows cleanly while RDMA0+RDMA1 assert bits 12|14 (0x5000) at ~38ms,
         * and bit 6 waits for phantom rows 4336..4383. Waiting 1.5ms (>250x the ~5us 384-word
         * WDMA SRAM drain) then hal_pp_sw_reset() polling 0x20800124==0xfff guarantees 100% AXI
         * write completion without the 500ms stall. */
        if ((seen_irq & ((1U << 12) | (1U << 14))) == ((1U << 12) | (1U << 14))) {
            uint32_t now = hal_ticks32();
            if (!rdma_seen) {
                t_rdma_done = now;
                rdma_seen   = 1;
            } else if ((uint32_t)(now - t_rdma_done) >= drain) {
                t1 = now;
                break;
            }
        }
        if ((uint32_t)(hal_ticks32() - t0) > limit) {
            ok = 0;
            t1 = hal_ticks32();
            break;
        }
        hal_on_poll_wait();
    }

    hal_pp_stop();
    hal_pp_sw_reset();
    if (!ok) {
        m->shots_err_timeout++;
    }

    /* Exact R79j silicon-proven non-destructive restore of ALL saved PP registers & shadows */
    hal_pp_r00_b19(0U);
    pp_wr(0x0000U, (saved[0] | (1U << 19)) | 8U);
    pp_wr(0x0040U, old_r40_b1);
    pp_wr(0x0000U, (saved[0] | (1U << 19)) & ~8U);

    for (uint32_t i = 1U; i < 41U; i++) pp_wr(kSaveOffs[i], saved[i]);
    pp_wr(0x7000U, old_s7f0);
    pp_wr(0x0f00U, old_s97c);
    pp_wr(0x0fc0U, old_s980);
    pp_wr(0x0d00U, old_s984);
    pp_wr(0x0000U, saved[0]); /* restore r00 (including bit19) LAST */

    cb[6]  = old_cb6;
    cb[12] = old_cb12;
    cb[14] = old_cb14;
    sh[0]  = old_sh0;
    sh[1]  = old_sh1;
    sh[2]  = old_sh2;
    pp_wr(0x0020U, 0xffffffffU);

    m->last_m2m_ticks = (uint32_t)(t1 - t0);
    m->last_m2m_irq   = seen_irq;
    return ok;
}

static BIAS_THUMB __attribute__((noinline)) int ranges_overlap(uint32_t a, uint32_t alen,
                                                               uint32_t b, uint32_t blen) {
    return (a < b + blen) && (b < a + alen);
}

static BIAS_THUMB __attribute__((noinline)) int wdma_snap_valid(bias_cal_mailbox_t *m, uint32_t *out_lrc) {
    uint32_t pa     = pp_rd(0x0338U);
    uint32_t stride = pp_rd(0x033cU);
    uint32_t ctl    = pp_rd(0x0340U);
    uint32_t wh     = pp_rd(0x034cU);
    /* Real DRIMe V LRC Encoder active flag (proven at 0x80493f70 & 0x80494428):
     *   pp_path_shadow[0] byte 1 (0x81dba805): 0=uncompressed WDMA, 1=OTF LRC compressed. */
    uint32_t lrc    = (hal_pp_path_shadow()[0] >> 8) & 0xffU;
    m->last_wdma_pa     = pa;
    m->last_wdma_stride = stride;
    m->last_wdma_wh     = wh;
    m->last_wdma_ctl    = ctl;
    if (out_lrc) *out_lrc = lrc;
    return !(pa == 0U || (pa & 3U) != 0U || pa > (0xffffffffU - BIAS_RAW_BYTES) ||
             wh != ((BIAS_WIDTH << 16) | BIAS_HEIGHT) ||
             stride != BIAS_STRIDE || (ctl & 7U) != 3U || lrc != 0U);
}

static BIAS_THUMB __attribute__((noinline)) uint32_t unpack_2px(const uint8_t *p) {
    uint32_t b0 = p[0], b1 = p[1], b2 = p[2], b3 = p[3];
    uint32_t p0 = (b0 | (b1 << 8)) & 0x3fffU;
    uint32_t p1 = ((b1 >> 6) | (b2 << 2) | (b3 << 10)) & 0x3fffU;
    return p0 | (p1 << 16);
}

static BIAS_THUMB __attribute__((noinline)) uint32_t read_damp_gain(uint32_t *out_ga, uint32_t *out_dsh, uint32_t *out_bayer) {
    uint32_t ctl = pp_rd(0x0b00U);
    uint32_t ga  = pp_rd(0x0b04U) & 0xffffU;
    uint32_t dsh = pp_rd(0x0040U) & 0xfU;
    if ((ctl & 1U) == 0U || ga == 0U) {
        ga  = 4096U;
        dsh = 0U;
    }
    *out_ga    = ga;
    *out_dsh   = dsh;
    *out_bayer = (pp_rd(0x0000U) >> 8) & 3U;
    return ctl;
}

static __attribute__((noinline)) void handle_cal_frame(bias_cal_mailbox_t *m) {
    uint32_t seq         = m->cal_cmd_seq;
    uint32_t lrc_enc_on  = 0U;
    int wdma_ok          = wdma_snap_valid(m, &lrc_enc_on);
    uint32_t wdma_pa     = m->last_wdma_pa;
    uint32_t wdma_stride = m->last_wdma_stride;
    uint32_t wdma_ctl    = m->last_wdma_ctl;
    uint32_t wdma_wh     = m->last_wdma_wh;
    uint32_t lrc_r1274   = pp_rd(0x1274U);
    uint32_t ga = 0U, dsh = 0U, bayer = 0U;
    uint32_t damp_ctl    = read_damp_gain(&ga, &dsh, &bayer);
    uint32_t w           = (wdma_wh >> 16) & 0xffffU;
    uint32_t h           = wdma_wh & 0xffffU;

    m->cal_measured_w        = w;
    m->cal_measured_h        = h;
    m->cal_measured_stride   = wdma_stride;
    m->cal_measured_ga       = ga;
    m->cal_measured_dsh      = dsh;
    m->cal_measured_damp_ctl = damp_ctl;
    m->cal_measured_bayer    = bayer;
    m->cal_ooc_ctl           = pp_rd(0x0500U);
    m->cal_obd_ctl           = pp_rd(0x0400U);
    m->cal_cfpn_ctl          = pp_rd(0x0d00U);
    m->cal_damp_oa           = pp_rd(0x0b0cU);
    m->cal_obd_top0          = pp_rd(0x0420U);
    m->cal_shutter_us        = hal_get_prop_u32(0x148U);

    uint32_t fail_state = 0U;
    uint32_t fail_det   = 0U;

    if (!wdma_ok) {
        fail_det   = (wdma_ctl & 0xffU) | ((lrc_enc_on & 0x7fU) << 8) |
                     ((lrc_r1274 >> 16) & 0x8000U);
        fail_state = BIAS_CAL_ERR_FMT;
        goto cal_fail;
    }

    uint32_t target = m->cal_target_frames;
    if (target == 0U || target > 64U) target = BIAS_CAL_FRAMES;

    /* New calibration session? Allocate disjoint A7 CACHED uint16_t accum buffer BEFORE zeroing.
     * Samsung CAP_ADJ (0x801ee95c) allocates wdma_pa with size=0 (unmarked in CAP_MEM bitmap).
     * Try 3 disjoint A7 Cached hints inside [0xa6000000..0xc0000000): 0xbc000000 (0x9800),
     * 0xa6000000 (0x4000), and 0xb0000000 (0x6800) before ever falling back to NonCache (-1). */
    if (m->cal_active_seq != seq) {
        uint32_t acc_pa = m->cal_accum_pa;
        if (acc_pa != 0U && ranges_overlap(wdma_pa, BIAS_RAW_BYTES, acc_pa, BIAS_ACCUM_BYTES)) {
            hal_cap_free((void *)(uintptr_t)acc_pa);
            acc_pa = 0U;
        }
        if (acc_pa == 0U) {
            /* Try 3 disjoint A7 Cached hints [0xa6000000..0xc0000000): 0xbc000000, 0xa6000000,
             * 0xb0000000; hold rejected blocks across retries so CAP_MEM cannot hand back the
             * same unmarked overlapping block; only fall back to NonCache (0xffffffff) on hi == 3. */
            static const uint16_t kCalHints[3] = { 0x9800U, 0x4000U, 0x6800U };
            void *rej[4];
            uint32_t nrej = 0U;
            for (uint32_t hi = 0U; hi < 4U; hi++) {
                uint32_t hint = (hi < 3U) ? (uint32_t)kCalHints[hi] : 0xffffffffU;
                void *cand = hal_cap_alloc(BIAS_ACCUM_BYTES, hint);
                uint32_t cpa = (uint32_t)(uintptr_t)cand;
                if (cand && (hi == 3U || cpa < 0xc0000000U) &&
                    !ranges_overlap(wdma_pa, BIAS_RAW_BYTES, cpa, BIAS_ACCUM_BYTES)) {
                    acc_pa = cpa;
                    break;
                }
                if (cand) rej[nrej++] = cand;
            }
            while (nrej != 0U) hal_cap_free(rej[--nrej]);
        }
        if (acc_pa == 0U) {
            m->cal_accum_pa = 0U;
            fail_det   = wdma_pa;
            fail_state = BIAS_CAL_ERR_ALLOC;
            goto cal_fail;
        }
        m->cal_accum_pa = acc_pa;
        _Static_assert(BIAS_ACCUM_BYTES >= 32U && (BIAS_ACCUM_BYTES & 31U) == 0U,
                       "BIAS_ACCUM_BYTES must be positive 32-byte multiple");
        mem_zero32((void *)(uintptr_t)acc_pa, BIAS_ACCUM_BYTES >> 2U);
        m->cal_active_seq = seq;
        m->cal_count      = 0U;
        m->cal_err_detail = 0U;
        m->cal_state      = BIAS_CAL_CAPTURING;
        mbox_clean_rtos(m);
    }

    uint32_t acc_pa = m->cal_accum_pa;
    if (acc_pa == 0U || ranges_overlap(wdma_pa, BIAS_RAW_BYTES, acc_pa, BIAS_ACCUM_BYTES)) {
        fail_det   = wdma_pa;
        fail_state = BIAS_CAL_ERR_ALLOC;
        goto cal_fail;
    }

    /* Invalidate A7 cache for DMA-written WDMA buffer (only when Cached <0xc0000000), then accumulate */
    uint32_t ta0 = hal_ticks32();
    if (wdma_pa < 0xc0000000U) {
        hal_dcache((void *)(uintptr_t)wdma_pa, BIAS_RAW_BYTES, 2U);
    }
    m->cal_px_sample = unpack_2px((const uint8_t *)(uintptr_t)wdma_pa
                                  + (h >> 1U) * wdma_stride + ((w >> 3U) * 7U));
    accum_packed14_frame(
        (const uint8_t *)(uintptr_t)wdma_pa,
        (uint16_t *)(uintptr_t)acc_pa);
    m->cal_accum_ticks = (uint32_t)(hal_ticks32() - ta0);

    uint32_t cnt = m->cal_count + 1U;
    m->cal_count = cnt;

    if (cnt >= target) {
        /* Top-left sanity sample on final calibration frame */
        const uint16_t *ab = (const uint16_t *)(uintptr_t)m->cal_accum_pa;
        m->cal_wdma_tl = unpack_2px((const uint8_t *)(uintptr_t)wdma_pa);
        m->cal_acc_tl  = (uint32_t)ab[0] | ((uint32_t)ab[1] << 16);

        /* Clean A7 D-cache so DDR3 holds complete uint16_t sums before notifying Linux */
        if (m->cal_accum_pa < 0xc0000000U) {
            hal_dcache((void *)(uintptr_t)m->cal_accum_pa, BIAS_ACCUM_BYTES, 1U);
        }
        m->cal_state   = BIAS_CAL_READY_FOR_HOST;
        m->cal_ack_seq = seq;
        mbox_clean_rtos(m);

        /* Wait up to 45 seconds for Linux daemon to stream Pass 1 + Pass 2 directly from DDR3,
         * or exit immediately if Linux cancels/aborts the session. */
        uint32_t tw0 = hal_ticks32();
        const uint32_t tw_lim = 26U * 45000000U;
        while ((uint32_t)(hal_ticks32() - tw0) < tw_lim) {
            mbox_inv_host(m);
            if (m->cal_free_accum_req == seq ||
                m->cal_cmd != BIAS_CAL_CMD_START ||
                m->cal_cmd_seq != seq) {
                break;
            }
            hal_on_poll_wait();
        }
        mbox_inv_host(m);
        if ((m->cal_free_accum_req == seq ||
             m->cal_cmd != BIAS_CAL_CMD_START ||
             m->cal_cmd_seq != seq) &&
            m->cal_accum_pa != 0U) {
            hal_cap_free((void *)(uintptr_t)m->cal_accum_pa);
            m->cal_accum_pa       = 0U;
            m->cal_free_accum_ack = seq;
            if (m->cal_cmd != BIAS_CAL_CMD_START) {
                m->cal_state = BIAS_CAL_IDLE;
            }
        }
    }
    mbox_clean_rtos(m);
    return;

cal_fail:
    m->cal_err_detail = fail_det;
    m->cal_state      = fail_state;
    m->cal_ack_seq    = seq;
    mbox_clean_rtos(m);
}

static inline uint32_t effective_bias_gen(const bias_cal_mailbox_t *m) {
    uint32_t gen = m->bias_gen;
    return (gen != 0U) ? gen : 1U;
}

static inline int res_cap_load_in_flight(const bias_cal_mailbox_t *m) {
    return (m->load_req_seq != 0U && m->load_done_seq != m->load_req_seq);
}

static __attribute__((noinline)) int try_lock_res_cap(bias_cal_mailbox_t *m) {
#ifdef BIAS_CAL_HOST_TEST
    if (m->res_cap_busy != 0U) return 0;
    m->res_cap_busy = 1U;
    return 1;
#else
    uint32_t cpsr;
    __asm__ volatile("mrs %0, cpsr\n\tcpsid i" : "=r"(cpsr) :: "memory");
    int got = 0;
    if (m->res_cap_busy == 0U) {
        m->res_cap_busy = 1U;
        got = 1;
    }
    __asm__ volatile("msr cpsr_c, %0" :: "r"(cpsr) : "memory");
    return got;
#endif
}

static __attribute__((noinline)) int lock_res_cap_wait(bias_cal_mailbox_t *m) {
    for (uint32_t i = 0U; i < 200U; i++) {
        if (try_lock_res_cap(m)) return 1;
        hal_sleep_ms(1U); /* yield to lower-priority CSender -> zero priority inversion */
    }
    return 0;
}

static inline void unlock_res_cap(bias_cal_mailbox_t *m) {
    __sync_synchronize();
    m->res_cap_busy = 0U;
}

/* Reclaim cal_accum_pa and publish cache-clean seq ack when Linux cancels/aborts or mailbox is invalid.
 * Caller MUST hold res_cap_busy (excludes active handle_cal_frame & host DDR3 read).
 * Reads cal_cmd_seq BEFORE cal_cmd (reverse of Linux's IDLE -> dmb -> new_seq -> dmb -> START)
 * and reuses that single snapshot seq for all ack writes so preemption + Region-A invalidation
 * can never pair an old ABORT_FREE with a new session's seq. */
static BIAS_THUMB __attribute__((noinline)) int free_cal_accum_if_aborted(bias_cal_mailbox_t *m, int valid) {
    uint32_t seq = m->cal_cmd_seq;
    __sync_synchronize();
    uint32_t cmd = m->cal_cmd;
    if (m->cal_accum_pa != 0U &&
        (!valid || cmd == BIAS_CAL_CMD_IDLE || cmd == BIAS_CAL_CMD_ABORT_FREE)) {
        hal_cap_free((void *)(uintptr_t)m->cal_accum_pa);
        m->cal_accum_pa       = 0U;
        m->cal_free_accum_ack = seq;
        m->cal_ack_seq        = seq;
        m->cal_state          = BIAS_CAL_IDLE;
        return 1;
    }
    if (valid && cmd == BIAS_CAL_CMD_ABORT_FREE &&
        seq != 0U && m->cal_free_accum_ack != seq) {
        m->cal_free_accum_ack = seq;
        m->cal_ack_seq        = seq;
        m->cal_state          = BIAS_CAL_IDLE;
        return 1;
    }
    return 0;
}

static __attribute__((noinline)) int free_res_cap(bias_cal_mailbox_t *m) {
    if (m->res_cap_pa != 0U && !res_cap_load_in_flight(m)) {
        hal_cap_free((void *)(uintptr_t)m->res_cap_pa);
        m->res_cap_pa          = 0U;
        m->res_cap_gen         = 0U;
        m->res_cap_pending_gen = 0U;
        m->load_req_pa         = 0U;
        return 1;
    }
    return 0;
}

static BIAS_THUMB __attribute__((noinline)) int reap_res_cap_load(bias_cal_mailbox_t *m) {
    if (m->res_cap_pa != 0U && m->res_cap_gen == 0U && !res_cap_load_in_flight(m)) {
        uint32_t want_gen = effective_bias_gen(m);
        if (m->load_status == 0U && m->res_cap_pending_gen == want_gen) {
            m->res_cap_gen = want_gen;
            m->load_req_pa = 0U;
        } else {
            (void)free_res_cap(m);
        }
        return 1;
    }
    return 0;
}

static __attribute__((noinline)) int start_res_cap_load(bias_cal_mailbox_t *m) {
    if (res_cap_load_in_flight(m)) return 1;
    (void)free_res_cap(m);
    void *buf = hal_cap_alloc(BIAS_RAW_BYTES, 0xffffffffU);
    if (!buf) return 0;
    uint32_t pa = (uint32_t)(uintptr_t)buf;
    /* Clean & invalidate A7 D-cache if cached (<0xc0000000); NonCache (>=0xc0000000) needs 0 flush. */
    if (pa < 0xc0000000U) {
        hal_dcache(buf, BIAS_RAW_BYTES, 3U);
    }
    uint32_t next_seq = m->load_req_seq + 1U;
    if (next_seq == 0U) next_seq = 1U;
    m->res_cap_pa          = pa;
    m->res_cap_gen         = 0U;
    m->res_cap_pending_gen = effective_bias_gen(m);
    m->load_req_pa         = pa;
    m->load_req_seq        = next_seq;
    mbox_clean_rtos(m);
    return 1;
}

static BIAS_THUMB __attribute__((noinline)) int bias_mode_active(const bias_cal_mailbox_t *m, int valid) {
    return valid && m->bias_enabled == 1U && m->bias_ready == 1U && !cal_session_active(m);
}

static __attribute__((noinline)) void handle_production_bias_sub(bias_cal_mailbox_t *m) {
    if (!bias_mode_active(m, mbox_valid(m))) {
        goto skip_nolock;
    }

    /* Strict hardware validation: uncompressed 14-bit packed 6496x4336 ONLY */
    if (!wdma_snap_valid(m, 0)) {
        goto err_fmt;
    }
    uint32_t wdma_pa = m->last_wdma_pa;

    uint32_t shot_ga = 0U, shot_dsh = 0U, shot_bayer_u32 = 0U;
    (void)read_damp_gain(&shot_ga, &shot_dsh, &shot_bayer_u32);
    uint8_t shot_bayer = (uint8_t)shot_bayer_u32;
    if (shot_dsh > 6U) shot_dsh = 6U;
    uint32_t shot_gain_q12 = shot_ga << shot_dsh;

    uint32_t dsr_gain = 0U, damp_oa = 0U;
    uint32_t cal_frames = (m->cal_frames != 0U) ? m->cal_frames : BIAS_STORED_SCALE;
    uint32_t base_ped   = (m->bias_base  != 0U) ? m->bias_base  : BIAS_BASE_PEDESTAL;
    if (!bias_calc_dsr_params(shot_gain_q12, m->cal_gain_q12, cal_frames, base_ped,
                              &dsr_gain, &damp_oa)) {
        goto err_fmt;
    }

    m->last_shot_iso      = m->armed_iso;
    m->last_shot_sv       = m->armed_sv;
    m->last_shot_ga       = shot_ga;
    m->last_shot_dsh      = shot_dsh;
    m->last_shot_gain_q12 = shot_gain_q12;
    m->last_dsr_gain      = dsr_gain;
    m->last_damp_oa       = damp_oa;

    if (!try_lock_res_cap(m)) {
        goto skip_nolock;
    }

    uint32_t dark_pa = 0U;

    if (m->bias_buf_mode == BIAS_BUF_SMA_RESIDENT && m->bias_pa != 0U) {
        dark_pa = m->bias_pa;
    } else if (m->bias_buf_mode == BIAS_BUF_CAP_ONDEMAND) {
        uint32_t want_gen = effective_bias_gen(m);
        (void)reap_res_cap_load(m);
        if (m->res_cap_pa != 0U && m->res_cap_gen == want_gen) {
            /* 0.000 ms persistent NonCache hit! */
            dark_pa = m->res_cap_pa;
            m->res_cap_hits++;
        } else {
            goto skip_unlock;
        }
        if (ranges_overlap(wdma_pa, BIAS_RAW_BYTES, dark_pa, BIAS_RAW_BYTES)) {
            (void)free_res_cap(m);
            goto err_load;
        }
    } else {
        goto skip_unlock;
    }

    int ok = run_inplace_bias_m2m(m, wdma_pa, dark_pa,
                                  shot_bayer, dsr_gain, damp_oa);
    unlock_res_cap(m);
    if (ok) {
        m->shots_applied++;
        if (m->armed_quality > 3U) m->shots_applied_raw++;
        else                       m->shots_applied_jpg++;
    }
    goto done_clean;

err_fmt:
    m->shots_err_fmt++;
    goto done_clean;

skip_unlock:
    unlock_res_cap(m);
skip_nolock:
    m->shots_skipped_notready++;
    goto done_clean;

err_load:
    unlock_res_cap(m);
    m->shots_err_load++;

done_clean:
    mbox_clean_rtos(m);
}

/* ============================================================================
 * Hook 1: RecipeNormal @ 0x80198968 (replaces bl 0x8019fa44 RECIPE_PAGE_PP)
 * Gates on: single-frame drive (0=Single/Timer standard, 10=Single/Timer High-ISO
 * when High-ISO NR is enabled at Sv>168 / ISO>=5000), RAW / RAW+JPG / JPG-only,
 * ISO >= min_iso (1600, including all 1/3-EV and Auto ISO steps),
 * bias_enabled == 1, bias_ready == 1, and no active calibration session.
 * Also kicks asynchronous 1-time pool-35 load if CSender hasn't preloaded yet.
 * ============================================================================ */
void *bias_normal_recipe_pp_hook(void *recipe_maker, uint32_t arg1) {
    bias_cal_mailbox_t *m = hal_mbox();
    int active = bias_mode_active(m, mbox_valid(m));

    m->normal_shot_armed   = 0U;
    m->post_shot_pending   = 0U;
    m->pending_onlylrc_mat = 0U;

    void *cap = active ? hal_get_capture_info(recipe_maker) : 0;
    uint8_t quality = 0U;
    int want_bias = 0;
    if (cap) {
        quality          = *(const uint8_t  *)((const uint8_t *)cap + 0x48U);
        int8_t   drive   = *(const int8_t   *)((const uint8_t *)cap + 0x49U);
        uint32_t sv      = *(const uint32_t *)((const uint8_t *)cap + 0x80U);
        uint32_t iso     = hal_sv_to_iso(sv);
        uint32_t min_iso = (m->min_iso >= 100U) ? m->min_iso : BIAS_MIN_ISO;

        m->armed_iso     = iso;
        m->armed_sv      = sv;
        m->armed_quality = quality;
        m->armed_drive   = (uint32_t)(uint8_t)drive;

        if (drive != 0 && drive != 10) {
            m->shots_skipped_mode++;
        } else if (iso < min_iso) {
            m->shots_skipped_iso++;
        } else {
            want_bias = 1;
        }
    }

    int buf_ready = (want_bias && m->bias_buf_mode == BIAS_BUF_SMA_RESIDENT && m->bias_pa != 0U);
    if (try_lock_res_cap(m)) {
        (void)reap_res_cap_load(m);
        uint32_t want_gen = effective_bias_gen(m);
        if (!active ||
            m->bias_buf_mode != BIAS_BUF_CAP_ONDEMAND ||
            (m->res_cap_gen != 0U && m->res_cap_gen != want_gen)) {
            (void)free_res_cap(m);
        }
        if (want_bias && m->bias_buf_mode == BIAS_BUF_CAP_ONDEMAND) {
            if (m->res_cap_pa != 0U && m->res_cap_gen == want_gen) {
                buf_ready = 1;
            } else if (m->res_cap_pa == 0U) {
                (void)start_res_cap_load(m);
            }
        }
        unlock_res_cap(m);
    }

    if (want_bias) {
        if (!buf_ready) {
            m->shots_skipped_notready++;
        } else if (quality > 3U) {
            /* RAW / RAW+JPG: arm Hook 2 to switch AddLRCMaterial(4 -> 2) */
            m->normal_shot_armed = 1U;
        } else {
            /* JPG-only: no LRC material -> WDMA is ALREADY uncompressed 14-bit packed! */
            m->post_shot_pending = 1U;
        }
    }

    void *page = hal_stock_recipe_page_pp(recipe_maker, arg1);
    m->normal_shot_armed = 0U;
    if (page == 0) {
        m->post_shot_pending   = 0U;
        m->pending_onlylrc_mat = 0U;
    }
    mbox_clean_rtos(m);
    return page;
}

/* ============================================================================
 * Hook 2: RECIPE_PAGE_PP @ 0x8019fbb0 (replaces bl 0x8019f7ec AddLRCMaterial)
 * Switches OTF LRC (mode=4) -> M2M OnlyLRC (mode=2) ONLY when Hook 1 armed it,
 * and saves the OnlyLRC material pointer for Hook 10 (addDep(IPC, OnlyLRC)).
 * ============================================================================ */
void *bias_add_lrc_hook(void *recipe_maker, void *page, uint32_t mode) {
    bias_cal_mailbox_t *m = hal_mbox();
    if (m->normal_shot_armed == 1U && mode == 4U) {
        void *res = hal_stock_add_lrc(recipe_maker, page, 2U);
        if (res != 0) {
            m->pending_onlylrc_mat = (uint32_t)(uintptr_t)res;
            m->post_shot_pending   = 1U;
        }
        return res;
    }
    return hal_stock_add_lrc(recipe_maker, page, mode);
}

/* ============================================================================
 * Hook 14: RecipeNormal @ 0x801989d0 (replaces bl 0x800e1514 in drive==0 case)
 * When Hook 2 switched RAW/RAW+JPG from OTF LRC (mode=4) to M2M OnlyLRC (mode=2),
 * OnlyLRC runs a second PP_CORE (0x20800000) pass AFTER PP_Core_Still_Single.
 * Stock drive==0 (ISO < 5000, or ISO >= 5000 with High-ISO NR OFF) returned 0
 * here, setting sl->field_0x178 = 1 so PP_Core_Still::onDone fired PERMIT_LIVEVIEW
 * (0xa101) immediately, colliding LiveView with OnlyLRC on PP_CORE and hanging RTOS.
 * Returning 1 whenever pending_onlylrc_mat != 0 forces r6 = 1 so RecipeNormal
 * keeps sl->field_0x178 == 0 and attaches CNotify_Permit_Liveview after OnlyLRC
 * (matching drive==10 / RecipeLTNR / RecipeBulb).
 * ============================================================================ */
uint32_t bias_normal_defer_lv_hook(void *cap_info) {
    bias_cal_mailbox_t *m = hal_mbox();
    if (m->pending_onlylrc_mat != 0U) {
        return 1U;
    }
    return hal_stock_is_high_iso_nr(cap_info);
}

/* ============================================================================
 * Hook 10: RecipeNormal @ 0x801989f8 (replaces bl 0x801a0ef8 RECIPE_PAGE_IPC)
 * Mirrors Samsung LTNR (0x80198108) & Bulb (0x801966b4): adds dependency edge
 * addDep(IPC, OnlyLRC) so OnlyLRC compresses the bias-subtracted WDMA buffer
 * BEFORE IPC demosaics and frees it, and BEFORE SaveFile writes SRW + JPG.
 * ============================================================================ */
void *bias_normal_ipc_hook(void *recipe_maker, void *pp_mat,
                           uint32_t a2, uint32_t a3, uint32_t a4) {
    void *ipc = hal_stock_recipe_page_ipc(recipe_maker, pp_mat, a2, a3, a4);
    bias_cal_mailbox_t *m = hal_mbox();
    uint32_t lrc_addr = m->pending_onlylrc_mat;
    m->pending_onlylrc_mat = 0U;
    if (ipc != 0 && lrc_addr != 0U) {
        hal_material_add_dep(ipc, (void *)(uintptr_t)lrc_addr);
    }
    return ipc;
}

/* ============================================================================
 * Hook 3: CMaterial_PP_Core_Still_Single::postProcess @ 0x8018c040
 * Replaces bl 0x801e672c. Runs strictly BEFORE OrderSheet starts downstream
 * OnlyLRC (SRW) and IPC (demosaic/JPEG).
 * ============================================================================ */
void *bias_post_hook(void) {
    bias_cal_mailbox_t *m = hal_mbox();
    int valid = mbox_valid(m);

    if (valid && cal_session_active(m)) {
        /* Hold res_cap_busy across handle_cal_frame so bg sync never races active accum or host read. */
        m->post_shot_pending = 0U;
        if (lock_res_cap_wait(m)) {
            if (free_res_cap(m)) mbox_clean_rtos(m);
            if (mbox_valid(m) && cal_session_active(m)) {
                handle_cal_frame(m);
            }
            unlock_res_cap(m);
        }
    } else {
        if ((m->cal_accum_pa != 0U || !valid) && try_lock_res_cap(m)) {
            int v2 = mbox_valid(m);
            int dirty = free_cal_accum_if_aborted(m, v2);
            if (!v2) {
                dirty |= reap_res_cap_load(m);
                dirty |= free_res_cap(m);
            }
            if (dirty) mbox_clean_rtos(m);
            unlock_res_cap(m);
        }
        if (m->post_shot_pending != 0U) {
            m->post_shot_pending = 0U;
            handle_production_bias_sub(m);
        }
    }

    return hal_stock_get_pp();
}

/* ============================================================================
 * Shared Non-Blocking Background Preload / Free Sync Core
 * Invoked from two normal RTOS threads (never ISRs):
 *   - Hook 11: CReceiver::t_Main @ 0x800595e8 (8 KB stack, every A9->A7 IPC)
 *   - Hook 12: LvErrChk::t_Main @ 0x800f0528 (4 KB stack, sliced to 50 ms)
 * Frees aborted calibration accum without waiting for another shot, frees
 * NonCache Master Bias when disabled or calibrating once no load is in flight,
 * and preloads asynchronously on enable.
 * ============================================================================ */
static BIAS_THUMB __attribute__((noinline)) void bias_bg_sync_core(void) {
    bias_cal_mailbox_t *m = hal_mbox();
    uint32_t now32 = hal_ticks32();
    /* Reap in-flight preloads or active cal_accum abort checks without throttle; throttle idle checks to 20 ms */
    if (!(m->res_cap_pa != 0U && m->res_cap_gen == 0U) && m->cal_accum_pa == 0U) {
        if ((uint32_t)(now32 - m->bg_last_ticks) < (26U * 20000U)) {
            return;
        }
    }
    m->bg_last_ticks = now32;

    if (!hal_cap_mgr_ready() || !try_lock_res_cap(m)) {
        return;
    }

    int valid  = mbox_valid(m);
    int dirty  = free_cal_accum_if_aborted(m, valid) | reap_res_cap_load(m);
    int active = bias_mode_active(m, valid);

    if (!active || m->bias_buf_mode != BIAS_BUF_CAP_ONDEMAND) {
        if (free_res_cap(m)) {
            m->bg_free_count++;
            dirty = 1;
        }
    } else if (m->normal_shot_armed == 0U && m->post_shot_pending == 0U) {
        uint32_t want_gen = effective_bias_gen(m);
        if (m->res_cap_pa != 0U && m->res_cap_gen != 0U && m->res_cap_gen != want_gen) {
            if (free_res_cap(m)) {
                m->bg_free_count++;
                dirty = 1;
            }
        }
        if (m->res_cap_pa == 0U && start_res_cap_load(m)) {
            m->bg_preload_starts++;
            dirty = 1;
        }
    }

    if (dirty) {
        mbox_clean_rtos(m);
    }
    unlock_res_cap(m);
}

/* Hook 11: CReceiver::t_Main @ 0x800595e8 (replaces bl 0x8005956c) */
int bias_bg_recv_hook(void *receiver) {
    int rc = hal_stock_creceiver_recv(receiver);
    bias_bg_sync_core();
    return rc;
}

/* Hook 12: LvErrChk::t_Main @ 0x800f0528 (replaces bl 0x80041260 sleep 2000ms)
 * Checks for preload work between slices of at most 50ms, preserving total sleep. */
int bias_bg_sleep_hook(uint32_t a0, uint32_t a1, uint32_t a2, uint32_t ms) {
    int rc = 0;
    while (rc == 0 && ms > 0U) {
        bias_bg_sync_core();
        uint32_t step = (ms > 50U) ? 50U : ms;
        rc = hal_stock_sleep_wrap(a0, a1, a2, step);
        ms -= step;
    }
    bias_bg_sync_core();
    return rc;
}

static BIAS_THUMB __attribute__((noinline)) int cal_override_active(void) {
    bias_cal_mailbox_t *m = hal_mbox();
    return mbox_valid(m) && cal_session_active(m);
}

/* ============================================================================
 * Hook 4: CAP_ADJ image format builder @ 0x800e7198 (replaces bl 0x800e1708)
 * Forces imgOpt bit 0 = 0 ONLY during an active bias calibration session so
 * 0x800e7170 selects Mode 7 (14-bit packed 6496x4336, stride 11584 — identical
 * to Normal Still) instead of Mode 8 (16-bit unpacked stride 13216).
 * Stock VFPN / DefectPixel / AWB adjustments stay 100% untouched.
 * ============================================================================ */
uint32_t bias_cal_imgopt_hook(void *cap_info) {
    uint32_t opt = *(const uint32_t *)((const uint8_t *)cap_info + 0x194U);
    if (cal_override_active()) {
        return opt & ~1U;
    }
    return opt;
}

/* ============================================================================
 * Hooks 5..9: prop[1] == 0x00010006 (ADJUST_MODE) bypass during active cal:
 *   0x801e5ca8 (pp_apply_blocks)
 *   0x802289cc (CPP_Capture::set_crop_obr)
 *   0x8014f1d4 (CapSetPPCore -> selects IQ_SetMode(2) Normal Still vs 4 ADJUST)
 *   0x8014dbf4 (getWaveDetectionWindow -> Normal Still window)
 *   0x800e272c (CAP_ADJ 1s ShutterUs override guard -> keeps Tv=160 976us)
 * During our active bias calibration ONLY, return 0x00010001 (Normal Still) so
 * the full IQ + PP_CORE (OBD/OOC/CFPN/BNR/DPC/DAMP) pipeline runs identically
 * to Normal Still capture. Outside our calibration, calls stock 0x8006cb64.
 * ============================================================================ */
uint32_t bias_cal_nonadjust_mode_hook(void *prop_mgr, uint32_t prop_id) {
    if (cal_override_active()) {
        return 0x00010001U;
    }
    return hal_stock_get_prop(prop_mgr, prop_id);
}

/* ============================================================================
 * Hook 15: CIQ_PpCoreIF_D5::SetPPDamp @ 0x802bae1c (replaces bl 0x8049479c)
 * During active Phase 2 dark calibration ONLY, pass the pre-override clean DSH
 * struct at r4+0x30 (dsh_cfg + 0x18) so neither Long Exposure NR (Tv < -32 &&
 * prop 0x5a == 1) nor Bulb mode (prop 0x6f == 7) overrides DAMP_SHIFT.
 * ============================================================================ */
int bias_cal_damp_shift_hook(void *dsh_cfg) {
    if (cal_override_active()) {
        dsh_cfg = (uint8_t *)dsh_cfg + 0x18U;
    }
    return hal_stock_damp_shift(dsh_cfg);
}

/* ============================================================================
 * Hooks 16a/16b: d5_pp_core_damp_control @ 0x802bae24 & 0x8038ea28 (bl 0x80493a34)
 * During active Phase 2 dark calibration ONLY, pass the pre-override clean DAMP
 * struct at CIQ_PpCoreIF_D5::GetInstance() + 0x1c (same as r4+0x1c in SetPPDamp).
 * Neutralizes ALL three user-state PP_DAMP overrides without modifying prefs:
 *   - Long Exposure NR (Tv < -32 && prop 0x5a == 1 -> ga=4096, oa=0)
 *   - Bulb mode (prop 0x6f == 7 -> ga=4096, oa=0x190)
 *   - Smart scene WB-in-DAMP (prop 0x77==6 && prop 0x6f==1 && prop 0x9c==5)
 * ============================================================================ */
int bias_cal_damp_ctrl_hook(void *damp_cfg) {
    if (cal_override_active()) {
        void *pp_if = hal_pp_core_if_get();
        if (pp_if != 0) {
            damp_cfg = (uint8_t *)pp_if + 0x1cU;
        }
    }
    return hal_stock_damp_ctrl(damp_cfg);
}

/* ============================================================================
 * Hooks 17a..17c: is_bulb_mode @ 0x8038fe00, 0x8038d418, 0x8038d4e4 (bl 0x8038d354)
 * During active Phase 2 dark calibration ONLY, return 0 so Bulb-mode BNR/DPC
 * overrides never alter dark calibration if the camera dial is left on Bulb.
 * ============================================================================ */
uint32_t bias_cal_not_bulb_hook(void *self) {
    if (cal_override_active()) {
        return 0U;
    }
    return hal_stock_is_bulb_mode(self);
}
