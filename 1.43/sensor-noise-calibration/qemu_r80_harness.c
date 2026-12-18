#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "bias_cal_abi.h"

/* External symbols from bias_cal_rtos.c compiled with -DBIAS_CAL_HOST_TEST */
extern void *bias_normal_recipe_pp_hook(void *recipe_maker, uint32_t arg1);
extern void *bias_add_lrc_hook(void *recipe_maker, void *page, uint32_t mode);
extern uint32_t bias_normal_defer_lv_hook(void *cap_info);
extern void *bias_normal_ipc_hook(void *recipe_maker, void *pp_mat,
                                  uint32_t a2, uint32_t a3, uint32_t a4);
extern void *bias_post_hook(void);
extern int bias_bg_recv_hook(void *receiver);
extern int bias_bg_sleep_hook(uint32_t a0, uint32_t a1, uint32_t a2, uint32_t ms);
extern uint32_t bias_cal_imgopt_hook(void *cap_info);
extern uint32_t bias_cal_nonadjust_mode_hook(void *prop_mgr, uint32_t prop_id);
extern int bias_cal_damp_shift_hook(void *dsh_cfg);
extern int bias_cal_damp_ctrl_hook(void *damp_cfg);
extern uint32_t bias_cal_not_bulb_hook(void *self);

typedef struct {
    uint8_t  enable;
    uint8_t  fmt;
    uint16_t pad;
    uint32_t addr;
    uint32_t width;
    uint32_t height;
    uint32_t stride;
} pp_dma_desc_t;

typedef struct {
    uint32_t width;
    uint32_t height;
    uint8_t  bayer;
    uint8_t  pad[3];
} pp_top_cfg_t;

/* Simulated hardware state */
static bias_cal_mailbox_t g_mbox;
static uint8_t g_host_snapshot[BIAS_MBOX_HOST_SIZE];
static uint32_t g_dcache_inv_host_cnt = 0U;
static uint32_t g_dcache_clean_rtos_cnt = 0U;
static uint32_t g_mmio[0x8000 / 4];  /* 0x20800000..0x20807fff */
static uint32_t g_r40_b0 = 0, g_r40_b1 = 0;
static uint32_t g_cmu_gate = 0x00001800U;
static uint32_t g_pmu_p = 0U, g_pmu_i = 0U, g_pmu_l = 0U;
static uint64_t g_ticks = 1000000ULL;
static volatile uint32_t g_irq_cb[32];
static volatile uint32_t g_path_sh[4];
static volatile uint32_t g_dpc_sh = 0x1U;
static volatile uint32_t g_cfpn_sh = (1U << 29);
static volatile uint32_t g_f00_sh = 0x1U;
static volatile uint32_t g_fc0_sh = 0x1U;

static pp_dma_desc_t g_dma_r0, g_dma_r1, g_dma_w;
static pp_top_cfg_t  g_top_cfg;
static int g_cap_alloc_balance = 0;
static void *g_inject_overlap_once = NULL;
static void *g_overlap_ptr_tag = NULL;
static int g_overlap_freed = 0;
static int g_cap_mgr_ready = 1;
static int g_crecv_calls = 0;
static int g_sleep_wrap_calls = 0;
static uint32_t g_sleep_wrap_total_ms = 0U;
static int g_pp_start_count = 0;
static int g_omit_wdma_irq = 0;
static uint32_t g_recipe_shot_armed = 0U;
static int g_lrc_called_mode = -1;
static int g_add_dep_count = 0;
static void *g_add_dep_mat = NULL;
static void *g_add_dep_dep = NULL;
static uint8_t g_cap_info_buf[0x200];
static const uint8_t *g_ondemand_src_buf = NULL;
static uint16_t *g_captured_accum_copy = NULL;
static int g_fail = 0;

#define CHECK(cond, msg) do { \
    if (!(cond)) { \
        fprintf(stderr, "FAIL [%s:%d]: %s\n", __FILE__, __LINE__, msg); \
        g_fail++; \
    } \
} while (0)

static void snapshot_host_region(void) {
    memcpy(g_host_snapshot, &g_mbox, BIAS_MBOX_HOST_SIZE);
}
static void assert_host_region_untouched(const char *where) {
    if (memcmp(g_host_snapshot, &g_mbox, BIAS_MBOX_HOST_SIZE) != 0) {
        fprintf(stderr, "FAIL: RTOS illegally wrote to Linux Region A (0x000..0x07f) during %s!\n", where);
        g_fail++;
    }
}

static void finish_res_cap_load(const uint8_t *src) {
    CHECK(g_mbox.load_req_pa != 0U, "daemon load has a live destination");
    if (g_mbox.load_req_pa == 0U) return;
    memcpy((void *)(uintptr_t)g_mbox.load_req_pa, src, BIAS_RAW_BYTES);
    g_mbox.load_status = 0U;
    g_mbox.load_done_seq = g_mbox.load_req_seq;
    snapshot_host_region();
}

static void pack4_14b(uint8_t *dst, uint16_t p0, uint16_t p1, uint16_t p2, uint16_t p3) {
    uint32_t u0 = p0 & 0x3fffU, u1 = p1 & 0x3fffU, u2 = p2 & 0x3fffU, u3 = p3 & 0x3fffU;
    dst[0] = (uint8_t)(u0 & 0xffU);
    dst[1] = (uint8_t)(((u0 >> 8) & 0x3fU) | ((u1 & 0x03U) << 6));
    dst[2] = (uint8_t)((u1 >> 2) & 0xffU);
    dst[3] = (uint8_t)(((u1 >> 10) & 0x0fU) | ((u2 & 0x0fU) << 4));
    dst[4] = (uint8_t)((u2 >> 4) & 0xffU);
    dst[5] = (uint8_t)(((u2 >> 12) & 0x03U) | ((u3 & 0x3fU) << 2));
    dst[6] = (uint8_t)((u3 >> 6) & 0xffU);
}

static void unpack4_14b(const uint8_t *s, uint16_t p[4]) {
    uint32_t b0 = s[0], b1 = s[1], b2 = s[2], b3 = s[3], b4 = s[4], b5 = s[5], b6 = s[6];
    p[0] = (uint16_t)((b0 | (b1 << 8)) & 0x3fffU);
    p[1] = (uint16_t)(((b1 >> 6) | (b2 << 2) | (b3 << 10)) & 0x3fffU);
    p[2] = (uint16_t)(((b3 >> 4) | (b4 << 4) | (b5 << 12)) & 0x3fffU);
    p[3] = (uint16_t)(((b5 >> 2) | (b6 << 6)) & 0x3fffU);
}

/* HAL stubs */
bias_cal_mailbox_t *hal_mbox(void) { return &g_mbox; }

uint32_t hal_mmio_rd(uint32_t addr) {
    if (addr == 0x10400084U) return g_cmu_gate;
    if (addr == 0x10403070U) return g_pmu_p;
    if (addr == 0x10403084U) return g_pmu_i;
    if (addr == 0x10403034U) return g_pmu_l;
    if (addr >= 0x20800000U && addr < 0x20808000U) {
        if (addr == 0x20800040U) {
            return (g_mmio[0] & 8U) ? g_r40_b1 : g_r40_b0;
        }
        return g_mmio[(addr - 0x20800000U) >> 2];
    }
    return 0U;
}

void hal_mmio_wr(uint32_t addr, uint32_t val) {
    if (addr >= 0x20800000U && addr < 0x20808000U) {
        if (addr == 0x20800040U) {
            if (g_mmio[0] & 8U) g_r40_b1 = val;
            else g_r40_b0 = val;
            return;
        }
        g_mmio[(addr - 0x20800000U) >> 2] = val;
    }
}

uint64_t hal_ticks26(void) { g_ticks += 260ULL; return g_ticks; }
void hal_dcache(void *addr, uint32_t len, uint32_t op) {
    if (addr == (uint8_t *)&g_mbox + BIAS_MBOX_HOST_OFF && len == BIAS_MBOX_HOST_SIZE && op == 2U) {
        g_dcache_inv_host_cnt++;
    }
    if (addr == (uint8_t *)&g_mbox + BIAS_MBOX_RTOS_OFF && len == BIAS_MBOX_RTOS_SIZE && op == 1U) {
        g_dcache_clean_rtos_cnt++;
    }
}

static uint32_t g_last_alloc_hint = 0U;
static uint32_t g_first_overlap_hint = 0U;
static uint32_t g_race_new_cal_seq = 0U;

void *hal_cap_alloc(uint32_t bytes, uint32_t hint_page) {
    g_last_alloc_hint = hint_page;
    if (g_inject_overlap_once) {
        g_first_overlap_hint = hint_page;
        void *p = g_inject_overlap_once;
        g_inject_overlap_once = NULL;
        g_cap_alloc_balance++;
        return p;
    }
    void *p = malloc(bytes);
    if (p) g_cap_alloc_balance++;
    return p;
}
void hal_cap_free(void *ptr) {
    if (ptr) {
        g_cap_alloc_balance--;
        if (g_race_new_cal_seq != 0U) {
            /* Simulate concurrent Linux advancing Region A to a new session mid-abort-free */
            uint32_t ns = g_race_new_cal_seq;
            g_race_new_cal_seq = 0U;
            g_mbox.cal_cmd = BIAS_CAL_CMD_IDLE;
            g_mbox.cal_cmd_seq = ns;
            g_mbox.cal_cmd = BIAS_CAL_CMD_START;
            snapshot_host_region();
        }
        if (ptr == g_overlap_ptr_tag) {
            g_overlap_freed++;
            return;
        }
        free(ptr);
    }
}
void hal_pp_top(const pp_top_cfg_t *cfg) { g_top_cfg = *cfg; }
void hal_pp_dma(pp_dma_desc_t r0, pp_dma_desc_t r1, pp_dma_desc_t w) {
    g_dma_r0 = r0; g_dma_r1 = r1; g_dma_w = w;
}
void hal_pp_r00_b19(uint32_t arg) {
    if (arg == 0U) g_mmio[0] |= (1U << 19);
    else           g_mmio[0] &= ~(1U << 19);
}
void hal_pp_stop(void) { g_mmio[0] |= (1U << 19) | (1U << 31); }
void hal_pp_sw_reset(void) { }
void *hal_stock_get_pp(void) { return (void *)0x12345678U; }
void *hal_get_capture_info(void *recipe_maker) { (void)recipe_maker; return g_cap_info_buf; }
int hal_cap_mgr_ready(void) { return g_cap_mgr_ready; }
void hal_sleep_ms(uint32_t ms) { g_ticks += (uint64_t)ms * 26000ULL; }
int hal_stock_creceiver_recv(void *receiver) {
    (void)receiver;
    g_crecv_calls++;
    return 0;
}
int hal_stock_sleep_wrap(uint32_t a0, uint32_t a1, uint32_t a2, uint32_t ms) {
    (void)a0; (void)a1; (void)a2;
    g_sleep_wrap_calls++;
    g_sleep_wrap_total_ms += ms;
    g_ticks += (uint64_t)ms * 26000ULL;
    /* Simulate daemon finishing an in-flight background preload during LvErrChk 2s sleep! */
    if (g_mbox.load_req_seq != 0U && g_mbox.load_done_seq != g_mbox.load_req_seq &&
        g_mbox.load_req_pa != 0U && g_ondemand_src_buf != NULL) {
        finish_res_cap_load(g_ondemand_src_buf);
    }
    return 0;
}

uint32_t hal_sv_to_iso(uint32_t sv) {
    /* Exact 1/3-EV points from NX1 RTOS table 0x80554b9c */
    if (sv <= 82U)  return 100U;
    if (sv <= 98U)  return 200U;
    if (sv <= 114U) return 400U;
    if (sv <= 130U) return 800U;
    if (sv <= 141U) return 1250U;
    if (sv <= 146U) return 1600U;
    if (sv <= 151U) return 2000U;
    if (sv <= 157U) return 2500U;
    if (sv <= 162U) return 3200U;
    if (sv <= 167U) return 4000U;
    if (sv <= 173U) return 5000U;
    if (sv <= 178U) return 6400U;
    if (sv <= 183U) return 8000U;
    if (sv <= 189U) return 10000U;
    if (sv <= 194U) return 12800U;
    if (sv <= 199U) return 16000U;
    if (sv <= 205U) return 20000U;
    if (sv <= 210U) return 25600U;
    if (sv <= 215U) return 32000U;
    if (sv <= 221U) return 40000U;
    return 51200U;
}

void *hal_stock_recipe_page_pp(void *recipe_maker, uint32_t arg1) {
    (void)arg1;
    g_recipe_shot_armed = g_mbox.normal_shot_armed;
    /* Simulate RECIPE_PAGE_PP calling AddLRCMaterial(r6, page, 4) ONLY when quality > 3 */
    uint8_t quality = g_cap_info_buf[0x48];
    if (quality > 3U) {
        (void)bias_add_lrc_hook(recipe_maker, (void *)0xabcd0000U, 4U);
    }
    return (void *)0xabcd0000U;
}

void *hal_stock_add_lrc(void *recipe_maker, void *page, uint32_t mode) {
    (void)recipe_maker; (void)page;
    g_lrc_called_mode = (int)mode;
    return (void *)0xdead0000U;
}

void *hal_stock_recipe_page_ipc(void *recipe_maker, void *pp_mat,
                                uint32_t a2, uint32_t a3, uint32_t a4) {
    (void)recipe_maker; (void)pp_mat; (void)a2; (void)a3; (void)a4;
    return (void *)0xbeef0000U;
}

static uint32_t g_stock_high_iso_nr_calls = 0U;
static uint32_t g_stock_high_iso_nr_ret   = 0U;

uint32_t hal_stock_is_high_iso_nr(void *cap_info) {
    (void)cap_info;
    g_stock_high_iso_nr_calls++;
    return g_stock_high_iso_nr_ret;
}

uint32_t hal_material_add_dep(void *mat, void *dep) {
    g_add_dep_count++;
    g_add_dep_mat = mat;
    g_add_dep_dep = dep;
    return 1U;
}

uint32_t hal_stock_get_prop(void *prop_mgr, uint32_t prop_id) {
    (void)prop_mgr;
    return (prop_id == 1U) ? 0x00010006U : 0U; /* Simulate ADJUST_MODE */
}

static uint8_t g_pp_core_if_buf[0x40];
static void *g_last_damp_shift_arg = NULL;
static void *g_last_damp_ctrl_arg  = NULL;
static uint32_t g_stock_is_bulb_ret = 1U;

int hal_stock_damp_shift(void *dsh_cfg) {
    g_last_damp_shift_arg = dsh_cfg;
    return 0;
}

int hal_stock_damp_ctrl(void *damp_cfg) {
    g_last_damp_ctrl_arg = damp_cfg;
    return 0;
}

void *hal_pp_core_if_get(void) {
    return g_pp_core_if_buf;
}

uint32_t hal_stock_is_bulb_mode(void *self) {
    (void)self;
    return g_stock_is_bulb_ret;
}

uint32_t hal_get_prop_u32(uint32_t prop_id) {
    return (prop_id == 0x148U) ? 976U : 0U;
}

volatile uint32_t *hal_irq_cb_tbl(void)     { return g_irq_cb; }
volatile uint32_t *hal_pp_path_shadow(void) { return g_path_sh; }
volatile uint32_t *hal_pp_dpc_shadow(void)  { return &g_dpc_sh; }
volatile uint32_t *hal_pp_cfpn_shadow(void) { return &g_cfpn_sh; }
volatile uint32_t *hal_pp_f00_shadow(void)  { return &g_f00_sh; }
volatile uint32_t *hal_pp_fc0_shadow(void)  { return &g_fc0_sh; }

static int g_abort_on_ready_wait = 0;

void hal_on_poll_wait(void) {
    if (g_mbox.cal_state == BIAS_CAL_READY_FOR_HOST && g_mbox.cal_free_accum_req != g_mbox.cal_cmd_seq) {
        if (g_abort_on_ready_wait) {
            g_mbox.cal_cmd = BIAS_CAL_CMD_ABORT_FREE;
            snapshot_host_region();
            return;
        }
        if (g_captured_accum_copy && g_mbox.cal_accum_pa != 0U) {
            memcpy(g_captured_accum_copy, (const void *)(uintptr_t)g_mbox.cal_accum_pa, BIAS_ACCUM_BYTES);
        }
        g_mbox.cal_free_accum_req = g_mbox.cal_cmd_seq;
        snapshot_host_region();
    }
}

/* Silicon-accurate DRIMe V Path 8 PP_DSR + PP_DAMP emulator */
void hal_pp_start(void) {
    g_pp_start_count++;
    CHECK((g_mmio[0] & (1U << 19)) != 0U, "r00[19] must be 1 for direct writes");
    CHECK(hal_mmio_rd(0x20800024U) == 0x01010010U, "Path 8 mux 0x20800024");
    CHECK(hal_mmio_rd(0x20800800U) == 1U, "PP_DSR enabled");
    CHECK(hal_mmio_rd(0x2080080cU) == 12U, "PP_DSR shift == 12");
    CHECK(hal_mmio_rd(0x20800b00U) == 0x00010101U, "PP_DAMP enabled");
    CHECK(hal_mmio_rd(0x20800b04U) == 0x10001000U, "PP_DAMP 1.0x gain");
    CHECK(g_r40_b0 == 0U && g_r40_b1 == 0U, "DAMP_SHIFT == 0 on both banks");
    CHECK((hal_mmio_rd(0x20801400U) & 1U) == 0U, "OBR1 disabled");
    CHECK((hal_mmio_rd(0x20801800U) & (1U << 28)) == 0U, "LRC disabled");
    CHECK(hal_mmio_rd(0x20800f00U) == 0U, "BNR disabled");
    CHECK(hal_mmio_rd(0x20800c00U) == 0U, "EX disabled");
    CHECK((hal_mmio_rd(0x20805000U) & 1U) == 0U, "DPC1 disabled");
    CHECK((hal_mmio_rd(0x20807000U) & 1U) == 0U, "DPC2 disabled");
    CHECK((hal_mmio_rd(0x20807800U) & 1U) == 0U, "DPC3 disabled");
    CHECK(g_dma_r1.addr == g_dma_w.addr, "In-place WDMA == RDMA1");
    CHECK(g_dma_r0.fmt == 1U && g_dma_r1.fmt == 1U && g_dma_w.fmt == 1U, "14-bit packed fmt=1");

    uint32_t g  = hal_mmio_rd(0x20800810U) & 0x3fffU;
    uint32_t oa = hal_mmio_rd(0x20800b0cU) & 0xffffU;
    uint32_t sh = hal_mmio_rd(0x2080080cU) & 0x1fU;
    CHECK(oa <= 0x1000U, "DAMP_OA within silicon-proven <= 0x1000");

    const uint8_t *dark = (const uint8_t *)(uintptr_t)g_dma_r0.addr;
    const uint8_t *src  = (const uint8_t *)(uintptr_t)g_dma_r1.addr;
    uint8_t       *dst  = (uint8_t       *)(uintptr_t)g_dma_w.addr;
    uint32_t ngroups = g_dma_w.width >> 2U;

    /* Run exact silicon arithmetic on rows 0, 1, 4, and H-1 (full rows) to verify exact math quickly */
    uint32_t test_rows[4] = { 0U, 1U, 4U, g_dma_w.height - 1U };
    for (int ri = 0; ri < 4; ri++) {
        uint32_t y = test_rows[ri];
        const uint8_t *dr = dark + (size_t)y * g_dma_r0.stride;
        const uint8_t *sr = src  + (size_t)y * g_dma_r1.stride;
        uint8_t       *wr = dst  + (size_t)y * g_dma_w.stride;
        for (uint32_t gr = 0; gr < ngroups; gr++) {
            uint16_t dp[4], sp[4], op[4];
            unpack4_14b(dr + gr * 7U, dp);
            unpack4_14b(sr + gr * 7U, sp);
            for (int k = 0; k < 4; k++) {
                int32_t d_sub = (int32_t)(((uint32_t)dp[k] * g) >> sh);
                int32_t val   = (int32_t)sp[k] - d_sub + (int32_t)(oa >> 2);
                if (val < 0) val = 0;
                if (val > 16383) val = 16383;
                op[k] = (uint16_t)val;
            }
            pack4_14b(wr + gr * 7U, op[0], op[1], op[2], op[3]);
        }
    }

    /* Fire simulated WDMA/RDMA ISRs (g_omit_wdma_irq simulates real silicon 6496x4336 r00[19]==1 -> 0x5000!) */
    g_ticks += 26000ULL * 38ULL;
    if (g_irq_cb[12]) ((void (*)(void))(uintptr_t)g_irq_cb[12])();
    if (g_irq_cb[14]) ((void (*)(void))(uintptr_t)g_irq_cb[14])();
    if (!g_omit_wdma_irq && g_irq_cb[6]) ((void (*)(void))(uintptr_t)g_irq_cb[6])();
}

static void setup_stock_still_regs(uint32_t wdma_pa, uint32_t ga, uint32_t dsh, uint32_t lrc_otf) {
    memset(g_mmio, 0, sizeof(g_mmio));
    g_mmio[0x0000 / 4] = 0x00000105U; /* bayer=1, r00[19]=0 like stock Still */
    g_mmio[0x0004 / 4] = 0x00001000U;
    g_mmio[0x0024 / 4] = 0x00000000U;
    g_r40_b0 = dsh;
    g_r40_b1 = dsh;
    g_mmio[0x0338 / 4] = wdma_pa;
    g_mmio[0x033c / 4] = BIAS_STRIDE;
    g_mmio[0x0340 / 4] = (384U << 12) | 3U; /* fmt=1 (14-bit packed -> bits[2:0]=3) */
    g_mmio[0x034c / 4] = (BIAS_WIDTH << 16) | BIAS_HEIGHT;
    g_mmio[0x0400 / 4] = 0x10510060U; /* stock Normal Still PP_OBD_CTL (bit 16 Top OB ON) */
    g_mmio[0x0420 / 4] = (2024U << 16) | 2024U; /* OBD Top OB ch0/ch1 */
    g_mmio[0x0424 / 4] = (2024U << 16) | 2024U; /* OBD Top OB ch2/ch3 */
    g_mmio[0x0500 / 4] = 0x01000001U; /* stock Normal Still PP_OOC_CTL (Live OBD + diff ON) */
    g_mmio[0x0d00 / 4] = 0x065810f0U; /* stock Normal Still PP_CFPN_SH */
    g_mmio[0x0b00 / 4] = 0x00010101U;
    g_mmio[0x0b04 / 4] = (ga << 16) | ga;
    g_mmio[0x0b08 / 4] = (ga << 16) | ga;
    g_mmio[0x0b0c / 4] = 0x02000200U;
    g_mmio[0x0b10 / 4] = 0x02000200U;
    g_mmio[0x1400 / 4] = 1U;
    /* Real silicon ALWAYS has 0x20801800 == 0x10000011 even on uncompressed frames! */
    g_mmio[0x1800 / 4] = 0x10000011U;
    g_mmio[0x1274 / 4] = lrc_otf ? 0x80008600U : 0x00008600U;
    g_mmio[0x5000 / 4] = 1U;
    g_mmio[0x7000 / 4] = 1U;
    g_mmio[0x7800 / 4] = 1U;
    g_irq_cb[6] = 0x80090006U;
    g_irq_cb[12] = 0x80090012U;
    g_irq_cb[14] = 0x80090014U;
    /* Real DRIMe V LRC Encoder flag (0x80493f70 & 0x80494428): sh[0] byte 1 */
    g_path_sh[0] = lrc_otf ? 0x0000010cU : 0x00000003U;
}

    static void check_unready_shot(const char *where) {
        uint64_t before_ticks = g_ticks;
        int before_starts = g_pp_start_count;
        uint32_t before_skips = g_mbox.shots_skipped_notready;
        uint32_t before_applied = g_mbox.shots_applied;
        g_lrc_called_mode = -1;
        CHECK(bias_normal_recipe_pp_hook((void *)1, 0U) == (void *)0xabcd0000U, where);
        CHECK(g_recipe_shot_armed == 0U && g_mbox.normal_shot_armed == 0U &&
            g_mbox.post_shot_pending == 0U && g_mbox.pending_onlylrc_mat == 0U,
            "unready shot does not arm the recipe or post hook");
        CHECK(g_lrc_called_mode == (g_cap_info_buf[0x48] > 3U ? 4 : -1),
            "unready shot keeps stock RAW/JPG LRC behavior");
        CHECK(bias_post_hook() == (void *)0x12345678U, "unready shot returns stock PP");
        CHECK(g_ticks == before_ticks && g_pp_start_count == before_starts,
            "unready shot does not wait or start M2M");
        CHECK(g_mbox.shots_skipped_notready == before_skips + 1U && g_mbox.shots_applied == before_applied,
            "unready shot increments only the not-ready counter");
        assert_host_region_untouched(where);
    }

    #ifndef main
    extern void bias_rtos_boot_hook(void);

    static unsigned int g_boot_epoch_init_calls;

    void hal_stock_boot_init(void) {
        g_boot_epoch_init_calls++;
    }

    static void check_boot_epochs(void) {
        memset(&g_mbox, 0, sizeof(g_mbox));
        snapshot_host_region();
        bias_rtos_boot_hook();
        CHECK(g_mbox.rtos_boot_epoch == 1U && g_mbox.rtos_boot_tag == 0x52383048U,
            "Cold boot advances epoch 0 to 1 and publishes the boot tag");
        CHECK(g_boot_epoch_init_calls == 1U, "Cold boot calls stock boot initialization once");
        assert_host_region_untouched("cold boot");

        memset((uint8_t *)&g_mbox + BIAS_MBOX_RTOS_OFF, 0xa5, 0x1f0U - BIAS_MBOX_RTOS_OFF);
        g_mbox.magic = BIAS_MAILBOX_MAGIC;
        g_mbox.bias_enabled = 1U;
        g_mbox.host_ack_epoch = 1U;
        g_mbox.cal_cmd = BIAS_CAL_CMD_START;
        g_mbox.cal_cmd_seq = 7U;
        snapshot_host_region();
        bias_rtos_boot_hook();
        CHECK(g_mbox.rtos_boot_epoch == 2U && g_mbox.rtos_boot_tag == 0x52383048U,
            "STR wake-up advances epoch 1 to 2 and republishes the boot tag");
        CHECK(g_boot_epoch_init_calls == 2U, "STR wake-up calls stock boot initialization");
        const uint8_t cleared[0x1f0U - 0x084U] = {0};
        CHECK(memcmp((const uint8_t *)&g_mbox + 0x084U, cleared, sizeof(cleared)) == 0,
            "STR clears Region B payload including resident buffer, load request, and shot counters");
        assert_host_region_untouched("STR wake-up");

        CHECK(bias_cal_nonadjust_mode_hook((void *)1, 1U) == 0x00010006U,
            "Stale host_ack_epoch blocks the calibration command");
        g_mbox.host_ack_epoch = 2U;
        snapshot_host_region();
        CHECK(bias_cal_nonadjust_mode_hook((void *)1, 1U) == 0x00010001U,
            "Matching host_ack_epoch permits the calibration command");
        assert_host_region_untouched("epoch handshake");

        g_mbox.rtos_boot_epoch = UINT32_MAX;
        bias_rtos_boot_hook();
        CHECK(g_mbox.rtos_boot_epoch == 1U && g_boot_epoch_init_calls == 3U,
            "Boot epoch wraps from UINT32_MAX to 1 and calls stock initialization");
        assert_host_region_untouched("epoch wraparound");
    }
    #endif

int main(void) {
    /* 1. Test bias_calc_dsr_params across all ISOs 1600..51200 (real silicon cal_ga=4741 = 0x1285) */
    const uint32_t cal_ga = 4741U; /* silicon-measured ISO 1600 DAMP_GA = 0x1285 */
    const uint32_t iso_gains_q12[] = {
        4741U, 5973U, 7526U, 9482U, 11946U, 15052U, 18964U,
        23893U, 30104U, 37928U, 47786U, 60208U, 75856U, 95572U, 120416U, 151712U
    };
    for (size_t i = 0; i < sizeof(iso_gains_q12) / sizeof(iso_gains_q12[0]); i++) {
        uint32_t g = 0, oa = 0;
        int ok = bias_calc_dsr_params(iso_gains_q12[i], cal_ga, 16U, 512U, &g, &oa);
        CHECK(ok == 1, "bias_calc_dsr_params ok");
        CHECK((g & 7U) == 0U, "DSR gain multiple of 8");
        CHECK(g >= 8U && g <= 8192U, "DSR gain in [8, 8192]");
        CHECK(oa <= 0x1000U, "DAMP_OA <= 0x1000");
        uint32_t ped_sub = (512U * g) >> 12;
        uint32_t ped_add = oa >> 2;
        CHECK(ped_sub == ped_add, "0.000 ADU exact pedestal cancellation");
    }

    /* 2. Test strict single-shot (RAW/RAW+JPG/JPG-only) ISO >= 1600 gating */
    memset(&g_mbox, 0, sizeof(g_mbox));
    g_mbox.magic         = BIAS_MAILBOX_MAGIC;
    g_mbox.version       = BIAS_MAILBOX_VERSION;
    g_mbox.bias_enabled  = 1U;
    g_mbox.bias_ready    = 1U;
    g_mbox.bias_buf_mode = BIAS_BUF_SMA_RESIDENT;
    g_mbox.bias_base     = 512U;
    g_mbox.cal_gain_q12  = cal_ga;
    g_mbox.cal_frames    = 16U;
    g_mbox.min_iso       = 1600U;
    snapshot_host_region();

    /* 2a: ISO 1250 (Sv=141), single, RAW -> MUST bypass (mode=4) */
    g_cap_info_buf[0x48] = 4U; g_cap_info_buf[0x49] = 0U;
    *(uint32_t *)(g_cap_info_buf + 0x80) = 141U;
    g_lrc_called_mode = -1;
    bias_normal_recipe_pp_hook((void *)1, 0U);
    assert_host_region_untouched("ISO 1250");
    CHECK(g_lrc_called_mode == 4, "ISO 1250 keeps stock mode=4");
    CHECK(g_mbox.post_shot_pending == 0U, "ISO 1250 does not arm post_shot_pending");
    CHECK(g_mbox.shots_skipped_iso == 1U, "ISO 1250 increments shots_skipped_iso");

    /* 2b: ISO 6400, continuous mid/low drive (drive=3) -> MUST bypass (mode=4) */
    g_cap_info_buf[0x48] = 4U; g_cap_info_buf[0x49] = 3U;
    *(uint32_t *)(g_cap_info_buf + 0x80) = 176U;
    g_lrc_called_mode = -1;
    bias_normal_recipe_pp_hook((void *)1, 0U);
    assert_host_region_untouched("non-single");
    CHECK(g_lrc_called_mode == 4, "Continuous drive=3 keeps stock mode=4");
    CHECK(g_mbox.post_shot_pending == 0U, "Continuous drive=3 does not arm post");
    CHECK(g_mbox.shots_skipped_mode == 1U && g_mbox.armed_drive == 3U, "Continuous drive=3 increments shots_skipped_mode");

    /* 2c: Disabled (bias_enabled=0) at ISO 25600 single RAW -> MUST bypass (mode=4) */
    g_mbox.bias_enabled = 0U;
    snapshot_host_region();
    g_cap_info_buf[0x48] = 5U; g_cap_info_buf[0x49] = 0U;
    *(uint32_t *)(g_cap_info_buf + 0x80) = 208U;
    g_lrc_called_mode = -1;
    bias_normal_recipe_pp_hook((void *)1, 0U);
    assert_host_region_untouched("disabled");
    CHECK(g_lrc_called_mode == 4, "Disabled keeps stock mode=4");
    CHECK(g_mbox.post_shot_pending == 0U, "Disabled does not arm post");
    g_mbox.bias_enabled = 1U;
    snapshot_host_region();

    /* 2d: Hooks 4..9 and R94 Hooks 15..17 when calibration is IDLE -> preserve stock behavior */
    *(uint32_t *)(g_cap_info_buf + 0x194) = 0x00000001U;
    CHECK(bias_cal_imgopt_hook(g_cap_info_buf) == 0x00000001U, "Hook 4 preserves stock imgOpt when IDLE");
    CHECK(bias_cal_nonadjust_mode_hook((void *)1, 1U) == 0x00010006U, "Hooks 5/6 preserve ADJUST_MODE when IDLE");
    g_last_damp_shift_arg = NULL;
    g_last_damp_ctrl_arg  = NULL;
    g_stock_is_bulb_ret   = 1U;
    CHECK(bias_cal_damp_shift_hook(g_pp_core_if_buf + 0x18U) == 0 &&
          g_last_damp_shift_arg == (void *)(g_pp_core_if_buf + 0x18U),
          "Hook 15 preserves stock DSH ptr when IDLE");
    CHECK(bias_cal_damp_ctrl_hook(g_pp_core_if_buf + 0x04U) == 0 &&
          g_last_damp_ctrl_arg == (void *)(g_pp_core_if_buf + 0x04U),
          "Hook 16 preserves stock DAMP ptr when IDLE");
    CHECK(bias_cal_not_bulb_hook((void *)1) == 1U, "Hook 17 preserves stock is_bulb_mode when IDLE");
    assert_host_region_untouched("imgopt/nonadjust/damp idle");

    /* 3. Full-frame 6496x4336 in-place bias subtraction (JPG-only 1/3-EV ISO 2000, RAW ISO 25600, CAP_ONDEMAND ISO 51200) */
    uint8_t *dark_buf = (uint8_t *)calloc(1, BIAS_RAW_BYTES);
    uint8_t *shot_buf = (uint8_t *)calloc(1, BIAS_RAW_BYTES);
    CHECK(dark_buf != NULL && shot_buf != NULL, "alloc test frames");
    if (dark_buf && shot_buf) {
        /* Dark Master Bias: pix0=512 (neutral), pix1=612 (+100 bias), pix2=412 (-100 bias), pix3=1512 (+1000 bias) */
        uint32_t rows[4] = { 0U, 1U, 4U, BIAS_HEIGHT - 1U };
        for (int ri = 0; ri < 4; ri++) {
            pack4_14b(dark_buf + (size_t)rows[ri] * BIAS_STRIDE, 512U, 612U, 412U, 1512U);
            pack4_14b(shot_buf + (size_t)rows[ri] * BIAS_STRIDE, 2000U, 2008U, 1992U, 2078U);
        }
        g_mbox.bias_pa = (uint32_t)(uintptr_t)dark_buf;
        snapshot_host_region();

        /* 3a: JPG-ONLY (quality=1 Super Fine, drive=0, 1/3-EV ISO 2000 Sv=149, ga=5973, dsh=0) */
        g_cap_info_buf[0x48] = 1U; g_cap_info_buf[0x49] = 0U;
        *(uint32_t *)(g_cap_info_buf + 0x80) = 149U;
        g_lrc_called_mode = -1;
        g_add_dep_count = 0;
        g_stock_high_iso_nr_calls = 0U; g_stock_high_iso_nr_ret = 0U;
        bias_normal_recipe_pp_hook((void *)1, 0U);
        CHECK(g_lrc_called_mode == -1, "JPG-only does not call AddLRCMaterial");
        CHECK(g_mbox.post_shot_pending == 1U && g_mbox.armed_iso == 2000U, "JPG-only ISO 2000 arms post_shot_pending");
        CHECK(bias_normal_defer_lv_hook(g_cap_info_buf) == 0U && g_stock_high_iso_nr_calls == 1U,
              "JPG-only ISO 2000 Hook 14 falls through to stock 0x800e1514 (no OnlyLRC)");
        CHECK(bias_normal_ipc_hook((void *)1, (void *)0xabcd0000U, 1U, 0U, 0U) == (void *)0xbeef0000U,
              "JPG-only Hook 10 returns IPC material");
        CHECK(g_add_dep_count == 0, "JPG-only Hook 10 does not add OnlyLRC dependency");
        setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, 5973U, 0U, 0U);
        bias_post_hook();
        assert_host_region_untouched("JPG-only ISO 2000");
        CHECK(g_mbox.shots_applied == 1U && g_mbox.shots_applied_jpg == 1U && g_mbox.shots_applied_raw == 0U,
              "JPG-only ISO 2000 applied & counted as JPG");
        CHECK(g_mbox.last_dsr_gain == 320U && g_mbox.last_damp_oa == 160U,
              "ISO 2000 1/3-EV exact g=320, oa=160 (+40 ADU exact cancel)");
        uint16_t out_jpg[4];
        unpack4_14b(shot_buf, out_jpg);
        CHECK(out_jpg[0] == 2000U && out_jpg[1] == 2001U && out_jpg[2] == 2000U && out_jpg[3] == 2000U,
              "JPG-only ISO 2000 1/3-EV exact in-place pixel calibration");

        /* 3a2: R93 regression — drive==0 RAW & RAW+JPG at ISO 1600..4000 (and ISO >= 5000 High-ISO NR OFF)
         * MUST return 1 from Hook 14 (0x801989d0) so RecipeNormal keeps sl->field_0x178 == 0 and defers
         * CNotify_Permit_Liveview until after OnlyLRC finishes on PP_CORE (0x20800000)! */
        const struct { uint8_t q; uint32_t sv; } defer_cases[] = {
            { 4U, 146U }, /* ISO 1600 RAW */
            { 4U, 162U }, /* ISO 3200 RAW */
            { 4U, 167U }, /* ISO 4000 RAW */
            { 5U, 162U }, /* ISO 3200 RAW+JPG */
            { 4U, 178U }, /* ISO 6400 RAW with High-ISO NR OFF (drive==0, stock 0x800e1514==0) */
        };
        for (size_t di = 0; di < sizeof(defer_cases) / sizeof(defer_cases[0]); di++) {
            g_cap_info_buf[0x48] = defer_cases[di].q;
            g_cap_info_buf[0x49] = 0U;
            *(uint32_t *)(g_cap_info_buf + 0x80) = defer_cases[di].sv;
            g_lrc_called_mode = -1;
            g_add_dep_count = 0;
            g_stock_high_iso_nr_calls = 0U;
            g_stock_high_iso_nr_ret = 0U;
            bias_normal_recipe_pp_hook((void *)1, 0U);
            CHECK(g_lrc_called_mode == 2 && g_mbox.pending_onlylrc_mat == 0xdead0000U,
                  "R93 drive=0 RAW arms OnlyLRC mode=2");
            CHECK(bias_normal_defer_lv_hook(g_cap_info_buf) == 1U && g_stock_high_iso_nr_calls == 0U,
                  "R93 Hook 14 returns 1 to defer Permit_Liveview past OnlyLRC");
            CHECK(bias_normal_ipc_hook((void *)1, (void *)0xabcd0000U, 1U, 0U, 0U) == (void *)0xbeef0000U,
                  "R93 Hook 10 links addDep(IPC, OnlyLRC)");
            CHECK(g_add_dep_count == 1 && g_mbox.pending_onlylrc_mat == 0U,
                  "R93 Hook 10 clears pending_onlylrc_mat");
            CHECK(bias_normal_defer_lv_hook(g_cap_info_buf) == 0U && g_stock_high_iso_nr_calls == 1U,
                  "R93 Hook 14 falls through to stock 0x800e1514 once pending_onlylrc_mat == 0");
            g_mbox.post_shot_pending = 0U;
        }
        /* ISO 1250 RAW (below min_iso) & bias_enabled=0 ISO 3200 RAW MUST keep stock fallthrough */
        g_cap_info_buf[0x48] = 4U; g_cap_info_buf[0x49] = 0U;
        *(uint32_t *)(g_cap_info_buf + 0x80) = 141U;
        g_stock_high_iso_nr_calls = 0U; g_stock_high_iso_nr_ret = 0U;
        bias_normal_recipe_pp_hook((void *)1, 0U);
        CHECK(bias_normal_defer_lv_hook(g_cap_info_buf) == 0U && g_stock_high_iso_nr_calls == 1U,
              "ISO 1250 RAW Hook 14 preserves stock fallthrough");
        g_mbox.bias_enabled = 0U;
        snapshot_host_region();
        *(uint32_t *)(g_cap_info_buf + 0x80) = 162U;
        g_stock_high_iso_nr_calls = 0U; g_stock_high_iso_nr_ret = 1U;
        bias_normal_recipe_pp_hook((void *)1, 0U);
        CHECK(bias_normal_defer_lv_hook(g_cap_info_buf) == 1U && g_stock_high_iso_nr_calls == 1U,
              "Disabled bias Hook 14 returns stock 0x800e1514 verbatim");
        g_mbox.bias_enabled = 1U;
        g_stock_high_iso_nr_ret = 0U;
        snapshot_host_region();

        /* 3b: RAW ISO 25600 Single High-ISO (drive=10, 16x ISO 1600 -> ga=4741, dsh=4 -> g=4096, oa=0x0800 -> +512) */
        for (int ri = 0; ri < 4; ri++) {
            pack4_14b(shot_buf + (size_t)rows[ri] * BIAS_STRIDE, 2000U, 2100U, 16300U, 500U);
        }
        g_cap_info_buf[0x48] = 4U; g_cap_info_buf[0x49] = 10U;
        *(uint32_t *)(g_cap_info_buf + 0x80) = 208U;
        g_lrc_called_mode = -1;
        g_add_dep_count = 0; g_add_dep_mat = NULL; g_add_dep_dep = NULL;
        bias_normal_recipe_pp_hook((void *)1, 0U);
        CHECK(g_lrc_called_mode == 2, "ISO 25600 Single High-ISO (drive=10) RAW switches AddLRCMaterial to mode=2");
        CHECK(g_mbox.post_shot_pending == 1U && g_mbox.pending_onlylrc_mat == 0xdead0000U && g_mbox.armed_drive == 10U,
              "ISO 25600 drive=10 arms post_shot_pending & saves OnlyLRC ptr");
        CHECK(bias_normal_ipc_hook((void *)1, (void *)0xabcd0000U, 1U, 0U, 0U) == (void *)0xbeef0000U,
              "RAW Hook 10 returns IPC material");
        CHECK(g_add_dep_count == 1 && g_add_dep_mat == (void *)0xbeef0000U &&
              g_add_dep_dep == (void *)0xdead0000U && g_mbox.pending_onlylrc_mat == 0U,
              "RAW Hook 10 links addDep(IPC, OnlyLRC) and clears pending ptr");

        setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga, 4U, 0U);
        uint32_t snap_r00 = g_mmio[0x0000 / 4], snap_r24 = g_mmio[0x0024 / 4];
        uint32_t snap_b04 = g_mmio[0x0b04 / 4], snap_1400 = g_mmio[0x1400 / 4];
        uint32_t snap_1800 = g_mmio[0x1800 / 4];
        void *pp = bias_post_hook();
        assert_host_region_untouched("RAW ISO 25600");
        CHECK(pp == (void *)0x12345678U, "bias_post_hook returns stock get_pp");
        CHECK(g_mbox.shots_applied == 2U && g_mbox.shots_applied_raw == 1U, "RAW ISO 25600 applied");
        CHECK(g_mbox.last_dsr_gain == 4096U && g_mbox.last_damp_oa == 0x0800U, "ISO 25600 exact g=4096 oa=0x800");
        CHECK(g_mmio[0x0000 / 4] == snap_r00 && g_mmio[0x0024 / 4] == snap_r24, "r00/r24 restored");
        CHECK(g_mmio[0x0b04 / 4] == snap_b04 && g_mmio[0x1400 / 4] == snap_1400, "b04/1400 restored");
        CHECK(g_mmio[0x1800 / 4] == snap_1800, "r1800 restored to 0x10000011");
        CHECK(g_r40_b0 == 4U && g_r40_b1 == 4U, "DSH banks restored");
        CHECK(g_irq_cb[6] == 0x80090006U && g_path_sh[0] == 0x00000003U, "IRQ & shadow restored");

        /* 3b2: OTF LRC active (sh[0] byte 1 == 1) MUST be rejected by shots_err_fmt */
        bias_normal_recipe_pp_hook((void *)1, 0U);
        setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga, 4U, 1U);
        bias_post_hook();
        CHECK(g_mbox.shots_err_fmt == 1U && g_mbox.shots_applied == 2U, "OTF LRC active safely rejected");

        for (int ri = 0; ri < 4; ri++) {
            uint16_t outp[4];
            unpack4_14b(shot_buf + (size_t)rows[ri] * BIAS_STRIDE, outp);
            CHECK(outp[0] == 2000U && outp[1] == 2000U && outp[2] == 16383U && outp[3] == 0U,
                  "ISO 25600 exact in-place pixel calibration & bidirectional clamp");
        }

        /* 3c: ISO 51200 CAP_ONDEMAND: stock cold/loading shots, then 0x5000 completion on an EVEN tick. */
        for (int ri = 0; ri < 4; ri++) {
            pack4_14b(shot_buf + (size_t)rows[ri] * BIAS_STRIDE, 3000U, 3200U, 2800U, 1000U);
        }
        g_mbox.bias_buf_mode = BIAS_BUF_CAP_ONDEMAND;
        g_mbox.bias_pa = 0U;
        g_mbox.bias_gen = 1U;
        snapshot_host_region();
        g_ondemand_src_buf = dark_buf;
        g_omit_wdma_irq = 1; /* Real silicon 6496x4336 under r00[19]==1 asserts 0x5000 only */
        g_ticks = 100000000ULL; /* EVEN tick: verifies zero unsigned underflow on drain timer! */
        *(uint32_t *)(g_cap_info_buf + 0x80) = 224U;
          setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga * 2U, 4U, 0U);
          check_unready_shot("ISO 51200 CAP_ONDEMAND Shot #1 cold RAW");
          CHECK(g_cap_alloc_balance == 1 && g_mbox.res_cap_pa != 0U && g_mbox.res_cap_gen == 0U &&
              g_mbox.load_req_pa == g_mbox.res_cap_pa && g_mbox.load_req_seq == 1U &&
              g_mbox.load_done_seq != g_mbox.load_req_seq,
              "Shot #1 starts one async load and returns while it is still in flight");

          uint32_t prev_load_seq = g_mbox.load_req_seq;
          uint32_t prev_load_pa = g_mbox.load_req_pa;
          g_cap_info_buf[0x48] = 1U;
          check_unready_shot("ISO 51200 CAP_ONDEMAND Shot #2 JPG while loading");
          CHECK(g_mbox.load_req_seq == prev_load_seq && g_mbox.load_req_pa == prev_load_pa &&
              g_mbox.load_done_seq != g_mbox.load_req_seq && g_cap_alloc_balance == 1,
              "Shot #2 leaves the same async load in flight");
          uint16_t out51k[4];
          unpack4_14b(shot_buf, out51k);
          CHECK(out51k[0] == 3000U && out51k[1] == 3200U && out51k[2] == 2800U && out51k[3] == 1000U,
              "cold and loading shots leave the image unchanged");

          finish_res_cap_load(dark_buf);
          g_cap_info_buf[0x48] = 4U;
        bias_normal_recipe_pp_hook((void *)1, 0U);
          CHECK(g_mbox.res_cap_gen == 1U && g_mbox.load_req_pa == 0U && g_mbox.load_req_seq == prev_load_seq &&
              g_recipe_shot_armed == 1U && g_lrc_called_mode == 2 && g_mbox.post_shot_pending == 1U,
              "Shot #3 reaps the completed load and arms the RAW recipe immediately");
        setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga * 2U, 4U, 0U);
        bias_post_hook();
          assert_host_region_untouched("ISO 51200 CAP_ONDEMAND Shot #3 after daemon completion");
          CHECK(g_mbox.shots_applied == 3U && g_mbox.shots_applied_raw == 2U, "CAP_ONDEMAND Shot #3 applied");
        CHECK(g_mbox.shots_err_timeout == 0U && g_mbox.last_m2m_irq == 0x5000U,
              "0x5000 RDMA0+RDMA1 completion finishes without 500ms timeout");
        CHECK(g_mbox.last_m2m_ticks >= (26U * 39000U) && g_mbox.last_m2m_ticks < (26U * 60000U),
              "M2M time in [39ms, 60ms) with full 1.5ms FIFO drain even on EVEN start tick");
        CHECK(g_mbox.last_dsr_gain == 8192U && g_mbox.last_damp_oa == 0x1000U, "ISO 51200 g=8192 oa=0x1000");
          CHECK(g_cap_alloc_balance == 1 && g_mbox.res_cap_gen == 1U && g_mbox.res_cap_hits == 1U,
              "Shot #3 hits and keeps pool-35 Master Bias resident for subsequent shots");
        unpack4_14b(shot_buf, out51k);
        CHECK(out51k[0] == 3000U && out51k[1] == 3000U && out51k[2] == 3000U && out51k[3] == 0U,
              "ISO 51200 exact 2x DSR scaling & bidirectional clamp");

          /* 3d: Shot #4 hot resident pool-35 hit (ZERO load_req_seq increment, ZERO alloc!) */
        for (int ri = 0; ri < 4; ri++) {
            pack4_14b(shot_buf + (size_t)rows[ri] * BIAS_STRIDE, 3000U, 3200U, 2800U, 1000U);
        }
        bias_normal_recipe_pp_hook((void *)1, 0U);
        setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga * 2U, 4U, 0U);
        bias_post_hook();
          assert_host_region_untouched("ISO 51200 CAP_ONDEMAND Shot #4 hot hit");
          CHECK(g_mbox.load_req_seq == prev_load_seq, "Shot #4 does NOT reload from eMMC (0 ms)");
          CHECK(g_mbox.res_cap_hits == 2U && g_cap_alloc_balance == 1, "Shot #4 persistent cache hit == 2");
          CHECK(g_mbox.shots_applied == 4U && g_mbox.shots_err_timeout == 0U, "Shot #4 applied cleanly");
        unpack4_14b(shot_buf, out51k);
        CHECK(out51k[0] == 3000U && out51k[1] == 3000U && out51k[2] == 3000U && out51k[3] == 0U,
              "Shot #4 pixel result identical");

        /* 3e: bias_gen bump (recalibration) frees stale buffer & reloads once */
        for (int ri = 0; ri < 4; ri++) {
            pack4_14b(shot_buf + (size_t)rows[ri] * BIAS_STRIDE, 3000U, 3200U, 2800U, 1000U);
        }
          bias_normal_recipe_pp_hook((void *)1, 0U);
          CHECK(g_mbox.post_shot_pending == 1U, "shot arms before the generation change");
        g_mbox.bias_gen = 2U;
        snapshot_host_region();
          uint64_t before_stale_ticks = g_ticks;
          uint32_t before_stale_skips = g_mbox.shots_skipped_notready;
          bias_post_hook();
          CHECK(g_ticks == before_stale_ticks && g_mbox.load_req_seq == prev_load_seq &&
              g_mbox.res_cap_gen == 1U && g_cap_alloc_balance == 1 && g_mbox.res_cap_busy == 0U,
              "post hook with a stale buffer neither waits nor starts a load");
          CHECK(g_mbox.shots_skipped_notready == before_stale_skips + 1U &&
              g_mbox.shots_err_load == 0U && g_mbox.shots_applied == 4U && g_mbox.res_cap_hits == 2U,
              "post hook counts the generation race as not ready, not a load error");
          check_unready_shot("shot after generation change");
        CHECK(g_mbox.load_req_seq == prev_load_seq + 1U && g_cap_alloc_balance == 1,
              "bias_gen change frees old pool-35 buffer and starts single reload");
          finish_res_cap_load(dark_buf);
          bias_normal_recipe_pp_hook((void *)1, 0U);
        setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga * 2U, 4U, 0U);
        bias_post_hook();
        CHECK(g_mbox.res_cap_gen == 2U && g_cap_alloc_balance == 1 && g_mbox.shots_applied == 5U,
              "New generation promoted and resident");

        /* 3f: Disabling bias calibration frees persistent NonCache buffer IMMEDIATELY (0 s grace!) */
        g_mbox.bias_enabled = 0U;
      g_mbox.load_req_pa = g_mbox.res_cap_pa;
        snapshot_host_region();
        g_ticks += 26ULL * 30000U;
        bias_bg_recv_hook((void *)1);
        CHECK(g_mbox.res_cap_pa == 0U && g_mbox.res_cap_gen == 0U &&
              g_cap_alloc_balance == 0 && g_mbox.bg_free_count == 1U,
              "Disabling bias frees persistent NonCache buffer immediately with zero grace delay");
      CHECK(g_mbox.load_req_pa == 0U, "Disabling bias clears the freed buffer's load_req_pa");

        /* 3g: R80p CReceiver (Hook 11) + 50ms-sliced LvErrChk (Hook 12) background preload */
        g_mbox.bias_enabled = 1U;
        g_mbox.bias_gen = 3U;
        snapshot_host_region();

        /* 3g-1: Boot guard prevents allocation before CCaptureMemoryManager is ready */
        g_cap_mgr_ready = 0;
        g_ticks += 26ULL * 30000U;
        CHECK(bias_bg_recv_hook((void *)1) == 0, "bias_bg_recv_hook preserves CReceiver return value");
        CHECK(g_mbox.res_cap_pa == 0U && g_cap_alloc_balance == 0, "Boot guard blocks premature alloc");

        /* 3g-2: Once CAP_MEM ready, CReceiver IPC wakes & starts background NonCache preload immediately */
        g_cap_mgr_ready = 1;
        g_ticks += 26ULL * 30000U;
        uint32_t seq_before_bg = g_mbox.load_req_seq;
        bias_bg_recv_hook((void *)1);
        assert_host_region_untouched("CReceiver bg preload start");
        CHECK(g_mbox.res_cap_pa != 0U && g_cap_alloc_balance == 1 &&
              g_mbox.load_req_seq == seq_before_bg + 1U && g_mbox.bg_preload_starts == 1U &&
              g_last_alloc_hint == 0xffffffffU,
              "CReceiver background hook allocates top-down NonCache (-1) & starts async preload");

        /* Simulate Linux daemon streaming Master Bias in background BEFORE Shot #1 */
        finish_res_cap_load(dark_buf);

        /* Next CReceiver IPC promotes res_cap_gen = 3 IMMEDIATELY (unthrottled reap!) */
        bias_bg_recv_hook((void *)1);
        CHECK(g_mbox.res_cap_gen == 3U && g_mbox.res_cap_busy == 0U, "CReceiver promotes preloaded gen=3");
        CHECK(g_mbox.load_req_pa == 0U, "Reaping a successful preload clears its load_req_pa");

        /* Shot #1 after enable -> MUST hit persistent cache directly (0 ms load, hits increments!) */
        for (int ri = 0; ri < 4; ri++) {
            pack4_14b(shot_buf + (size_t)rows[ri] * BIAS_STRIDE, 3000U, 3200U, 2800U, 1000U);
        }
        uint32_t seq_before_s1 = g_mbox.load_req_seq;
        uint32_t hits_before_s1 = g_mbox.res_cap_hits;
        bias_normal_recipe_pp_hook((void *)1, 0U);
        setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga * 2U, 4U, 0U);
        bias_post_hook();
        assert_host_region_untouched("Shot #1 after background preload");
        CHECK(g_mbox.load_req_seq == seq_before_s1, "Shot #1 performs ZERO reload after background preload");
        CHECK(g_mbox.res_cap_hits == hits_before_s1 + 1U, "Shot #1 hits persistent NonCache buffer immediately");
        CHECK(g_mbox.shots_applied == 6U && g_mbox.shots_err_timeout == 0U, "Shot #1 applied in ~39.5ms");
        unpack4_14b(shot_buf, out51k);
        CHECK(out51k[0] == 3000U && out51k[1] == 3000U && out51k[2] == 3000U && out51k[3] == 0U,
              "Shot #1 preloaded calibration exact");

        /* 3g-3: Concurrency guard: when res_cap_busy==1, bg sync refuses to free on OFF */
        g_mbox.bias_enabled = 0U;
        snapshot_host_region();
        g_mbox.res_cap_busy = 1U;
        g_ticks += 26ULL * 30000U;
        bias_bg_recv_hook((void *)1);
        CHECK(g_mbox.res_cap_pa != 0U && g_cap_alloc_balance == 1, "res_cap_busy blocks concurrent free");
        g_mbox.res_cap_busy = 0U;

        /* 3g-4: Once lock released while OFF, CReceiver frees NonCache immediately without any shot! */
        g_ticks += 26ULL * 30000U;
        bias_bg_recv_hook((void *)1);
        CHECK(g_mbox.res_cap_pa == 0U && g_mbox.res_cap_gen == 0U &&
              g_cap_alloc_balance == 0 && g_mbox.bg_free_count == 2U,
              "CReceiver frees NonCache immediately on OFF without taking a shot");

          /* 3g-5: Hook 12 (LvErrChk 2s sleep sliced into 40x50ms) preloads & promotes with 0 IPCs! */
        g_mbox.bias_enabled = 1U;
        snapshot_host_region();
        g_ticks += 26ULL * 30000U;
        g_sleep_wrap_calls = 0;
          g_sleep_wrap_total_ms = 0U;
        CHECK(bias_bg_sleep_hook(0U, 0U, 0U, 2000U) == 0, "LvErrChk sleep hook preserves return");
          CHECK(g_sleep_wrap_calls == 40 && g_sleep_wrap_total_ms == 2000U,
              "LvErrChk uses 40 slices and preserves 2000ms of stock sleep");
        CHECK(g_cap_alloc_balance == 1 && g_mbox.res_cap_pa != 0U && g_mbox.res_cap_gen == 3U &&
              g_mbox.bg_preload_starts == 2U,
              "LvErrChk 50ms-sliced sleep preloads & promotes resident buffer with 0 button presses");
        g_omit_wdma_irq = 0;

        /* 4. Test 16-frame dark calibration session with Hook 4 mode 7 forcing & cache-line split */
        g_captured_accum_copy = (uint16_t *)calloc(1, BIAS_ACCUM_BYTES);
        CHECK(g_captured_accum_copy != NULL, "alloc accum copy");
        if (g_captured_accum_copy) {
            for (uint32_t y = 0; y < BIAS_HEIGHT; y++) {
                uint8_t *r = shot_buf + (size_t)y * BIAS_STRIDE;
                uint16_t base = (y & 1U) ? 132U : 128U;
                pack4_14b(r, base, (uint16_t)(base + 5U), (uint16_t)(base - 3U),
                          (y == 0U) ? 10000U : (uint16_t)(base + 2U));
                if (y == 0U) {
                    /* Exercise ALL 16 lanes (0..15) of the 28-byte UQADD16 fast unpacker */
                    pack4_14b(r +  7,  101U,  202U,  303U,  404U);
                    pack4_14b(r + 14,  505U,  606U, 1707U, 2808U);
                    pack4_14b(r + 21, 3909U, 4095U, 8191U, 16383U);
                }
            }
            g_mbox.cal_target_frames  = BIAS_CAL_FRAMES;
            g_mbox.cal_free_accum_req = 0U;
            g_mbox.cal_cmd_seq        = 1U;
            g_mbox.cal_cmd            = BIAS_CAL_CMD_START;
            snapshot_host_region();

            /* Hook 4 MUST clear bit 0 (1 -> 0), Hooks 5..9 return 0x00010001 (Normal Still),
             * and R94 Hooks 15..17 MUST bypass LTNR/Bulb/SmartScene PP_DAMP & Bulb BNR/DPC during cal! */
            *(uint32_t *)(g_cap_info_buf + 0x194) = 0x00000001U;
            CHECK(bias_cal_imgopt_hook(g_cap_info_buf) == 0x00000000U, "Hook 4 forces Mode 7 during cal");
            CHECK(bias_cal_nonadjust_mode_hook((void *)1, 1U) == 0x00010001U, "Hooks 5..9 return Normal Still during cal");
            uint8_t smart_scene_damp_buf[20] = {0};
            g_last_damp_shift_arg = NULL;
            g_last_damp_ctrl_arg  = NULL;
            g_stock_is_bulb_ret   = 1U;
            CHECK(bias_cal_damp_shift_hook(g_pp_core_if_buf + 0x18U) == 0 &&
                  g_last_damp_shift_arg == (void *)(g_pp_core_if_buf + 0x30U),
                  "R94 Hook 15 redirects DSH to clean r4+0x30 during cal (bypasses LTNR & Bulb)");
            CHECK(bias_cal_damp_ctrl_hook(g_pp_core_if_buf + 0x04U) == 0 &&
                  g_last_damp_ctrl_arg == (void *)(g_pp_core_if_buf + 0x1cU),
                  "R94 Hook 16a redirects SetPPDamp to clean r4+0x1c during cal (bypasses LTNR ga=4096/oa=0 & Bulb oa=0x190)");
            g_last_damp_ctrl_arg = NULL;
            CHECK(bias_cal_damp_ctrl_hook(smart_scene_damp_buf) == 0 &&
                  g_last_damp_ctrl_arg == (void *)(g_pp_core_if_buf + 0x1cU),
                  "R94 Hook 16b redirects StillPPDamp to clean PpCoreIF+0x1c during cal (bypasses Smart Scene WB override)");
            CHECK(bias_cal_not_bulb_hook((void *)1) == 0U,
                  "R94 Hook 17 forces is_bulb_mode == 0 during cal (bypasses Bulb BNR/DPC)");

            /* R80o regression: simulate Samsung CAP_ADJ size=0 unmarked wdma_pa colliding
             * with first hal_cap_alloc() return -> RTOS must NOT zero wdma_pa, must hold
             * overlapping block while allocating a disjoint one, free overlap, and succeed! */
            g_overlap_freed = 0;
            g_overlap_ptr_tag = shot_buf;
            g_inject_overlap_once = shot_buf;
            setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga, 0U, 0U);
            for (uint32_t f = 0U; f < BIAS_CAL_FRAMES; f++) {
                bias_post_hook();
            }
            CHECK(g_overlap_freed == 1 && g_first_overlap_hint == 0x9800U && g_last_alloc_hint == 0x4000U,
                  "Cal accum tries Cached 0xbc000000 (0x9800), detects overlap BEFORE zeroing, holds & retries Cached 0xa6000000 (0x4000) & frees overlap");
            g_overlap_ptr_tag = NULL;
            assert_host_region_untouched("32-frame cal");
            CHECK(g_mbox.cal_count == BIAS_CAL_FRAMES && g_mbox.cal_ack_seq == 1U, "cal_count == 32 & cal_ack_seq == 1");
            CHECK(g_mbox.cal_state == BIAS_CAL_READY_FOR_HOST, "cal_state == READY_FOR_HOST");
            CHECK(g_mbox.cal_free_accum_ack == 1U && g_mbox.cal_accum_pa == 0U, "cal_accum_pa freed after host copy");
            CHECK(g_cap_alloc_balance == 0, "Zero CAP_MEM leaks after 32-frame calibration");
            CHECK(g_mbox.cal_measured_ga == cal_ga && g_mbox.cal_measured_dsh == 0U, "measured cal GA/DSH exact");
            CHECK(g_mbox.cal_shutter_us == 976U, "cal_shutter_us == 976 us");
            CHECK(g_mbox.cal_ooc_ctl == 0x01000001U && g_mbox.cal_obd_ctl == 0x10510060U &&
                  g_mbox.cal_obd_top0 == ((2024U << 16) | 2024U) && g_mbox.cal_cfpn_ctl == 0x065810f0U &&
                  g_mbox.cal_damp_oa == 0x02000200U,
                  "cal PP_CORE telemetry matches Normal Still");
            CHECK((g_mbox.cal_wdma_tl & 0xffffU) == 128U && (g_mbox.cal_wdma_tl >> 16) == 133U,
                  "X-ray cal_wdma_tl exact");
            CHECK((g_mbox.cal_acc_tl & 0xffffU) == 128U * BIAS_CAL_FRAMES &&
                  (g_mbox.cal_acc_tl >> 16) == 133U * BIAS_CAL_FRAMES,
                  "X-ray cal_acc_tl exact");
            CHECK(g_mbox.res_cap_pa == 0U && g_mbox.res_cap_gen == 0U,
                  "Calibration auto-freed persistent NonCache Master Bias buffer");
            CHECK(bias_cal_imgopt_hook(g_cap_info_buf) == 0x00000001U, "Hook 4 restores stock imgOpt after cal ends");
            CHECK(bias_cal_nonadjust_mode_hook((void *)1, 1U) == 0x00010006U, "Hooks 5..9 restore ADJUST_MODE after cal ends");
            g_last_damp_shift_arg = NULL;
            g_last_damp_ctrl_arg  = NULL;
            CHECK(bias_cal_damp_shift_hook(g_pp_core_if_buf + 0x18U) == 0 &&
                  g_last_damp_shift_arg == (void *)(g_pp_core_if_buf + 0x18U),
                  "R94 Hook 15 restores stock DSH ptr after cal ends");
            CHECK(bias_cal_damp_ctrl_hook(g_pp_core_if_buf + 0x04U) == 0 &&
                  g_last_damp_ctrl_arg == (void *)(g_pp_core_if_buf + 0x04U),
                  "R94 Hook 16 restores stock DAMP ptr after cal ends");
            CHECK(bias_cal_not_bulb_hook((void *)1) == 1U, "R94 Hook 17 restores stock is_bulb_mode after cal ends");
            CHECK(g_captured_accum_copy[0] == 128U * BIAS_CAL_FRAMES, "accum[0,0] == 4096");
            CHECK(g_captured_accum_copy[1] == 133U * BIAS_CAL_FRAMES, "accum[0,1] == 4256");
            CHECK(g_captured_accum_copy[2] == 125U * BIAS_CAL_FRAMES, "accum[0,2] == 4000");
            CHECK(g_captured_accum_copy[3] == 65535U,                 "accum[0,3] saturates cleanly at 65535");
            CHECK(g_captured_accum_copy[4] == 101U * BIAS_CAL_FRAMES && g_captured_accum_copy[5] == 202U * BIAS_CAL_FRAMES &&
                  g_captured_accum_copy[6] == 303U * BIAS_CAL_FRAMES && g_captured_accum_copy[7] == 404U * BIAS_CAL_FRAMES,
                  "UQADD16 lanes 4..7 exact");
            CHECK(g_captured_accum_copy[8] == 505U * BIAS_CAL_FRAMES && g_captured_accum_copy[9] == 606U * BIAS_CAL_FRAMES &&
                  g_captured_accum_copy[10] == 1707U * BIAS_CAL_FRAMES && g_captured_accum_copy[11] == 65535U,
                  "UQADD16 lanes 8..11 exact + saturation");
            CHECK(g_captured_accum_copy[12] == 65535U && g_captured_accum_copy[13] == 65535U &&
                  g_captured_accum_copy[14] == 65535U && g_captured_accum_copy[15] == 65535U,
                  "UQADD16 lanes 12..15 saturate cleanly at 65535");
            CHECK(g_captured_accum_copy[BIAS_WIDTH] == 132U * BIAS_CAL_FRAMES, "accum[1,0] == 4224");
            free(g_captured_accum_copy);
            g_captured_accum_copy = NULL;
        }

        /* 5. Test aborted calibration deferred free via BIAS_CAL_CMD_ABORT_FREE (post_hook) */
        g_mbox.cal_cmd_seq        = 2U;
        g_mbox.cal_cmd            = BIAS_CAL_CMD_START;
        g_mbox.cal_free_accum_req = 0U;
        snapshot_host_region();
        setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga, 0U, 0U);
        bias_post_hook(); /* frame 0 allocates accum */
        CHECK(g_cap_alloc_balance == 1 && g_mbox.cal_accum_pa != 0U, "frame 0 allocated accum");
        g_mbox.cal_cmd = BIAS_CAL_CMD_ABORT_FREE;
        snapshot_host_region();
        bias_post_hook(); /* deferred cleanup */
        assert_host_region_untouched("abort cleanup");
        CHECK(g_cap_alloc_balance == 0 && g_mbox.cal_accum_pa == 0U && g_mbox.cal_state == BIAS_CAL_IDLE,
              "aborted calibration freed cleanly");

        /* 5b. Background ABORT_FREE reclaim via bias_bg_sleep_hook (NO next shot!) + res_cap_busy lock */
        g_mbox.bias_ready         = 0U; /* matches run_calibration() step 4 */
        g_mbox.cal_cmd_seq        = 5U;
        g_mbox.cal_cmd            = BIAS_CAL_CMD_START;
        g_mbox.cal_free_accum_req = 0U;
        snapshot_host_region();
        setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga, 0U, 0U);
        bias_post_hook(); /* frame 0 allocates accum */
        CHECK(g_cap_alloc_balance == 1 && g_mbox.cal_accum_pa != 0U, "bg abort test allocated accum");
        g_mbox.cal_cmd = BIAS_CAL_CMD_ABORT_FREE;
        g_mbox.res_cap_busy = 1U; /* simulate active accumulation/host read */
        g_ticks += 26ULL * 50000ULL;
        snapshot_host_region();
        bias_bg_sleep_hook(0U, 0U, 0U, 50U);
        CHECK(g_cap_alloc_balance == 1 && g_mbox.cal_accum_pa != 0U,
              "bg sync respects res_cap_busy and does NOT race active accumulation");
        g_mbox.res_cap_busy = 0U;
        uint32_t cleans_before_bg = g_dcache_clean_rtos_cnt;
        g_ticks += 26ULL * 5000ULL; /* only 5ms (<20ms throttle): single recv tick MUST NOT be throttled while cal_accum_pa != 0 */
        bias_bg_recv_hook((void *)1);
        assert_host_region_untouched("bg abort cleanup");
        CHECK(g_cap_alloc_balance == 0 && g_mbox.cal_accum_pa == 0U &&
              g_mbox.cal_free_accum_ack == 5U && g_mbox.cal_state == BIAS_CAL_IDLE &&
              g_dcache_clean_rtos_cnt > cleans_before_bg,
              "bg sync frees aborted cal_accum_pa on first unthrottled tick & cache-cleans seq ack WITHOUT next shot");

        /* 5b-2. ABORT_FREE when cal_accum_pa == 0 still publishes cache-cleaned seq ack */
        g_mbox.cal_cmd_seq = 8U;
        g_mbox.cal_cmd     = BIAS_CAL_CMD_ABORT_FREE;
        snapshot_host_region();
        cleans_before_bg = g_dcache_clean_rtos_cnt;
        g_ticks += 26ULL * 50000ULL;
        bias_bg_sleep_hook(0U, 0U, 0U, 50U);
        CHECK(g_mbox.cal_accum_pa == 0U && g_mbox.cal_free_accum_ack == 8U &&
              g_mbox.cal_ack_seq == 8U && g_mbox.cal_state == BIAS_CAL_IDLE &&
              g_dcache_clean_rtos_cnt > cleans_before_bg,
              "bg sync publishes cache-cleaned seq ack for ABORT_FREE even when cal_accum_pa == 0");

        /* 5b-3. Cross-generation race guard: if Region A advances to new seq=10 mid-abort-free
         * of seq=9, RTOS must ack ONLY old seq=9 and leave new session seq=10 untouched/active. */
        g_mbox.cal_cmd_seq        = 9U;
        g_mbox.cal_cmd            = BIAS_CAL_CMD_START;
        g_mbox.cal_free_accum_req = 0U;
        snapshot_host_region();
        setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga, 0U, 0U);
        bias_post_hook(); /* allocates accum for seq=9 */
        CHECK(g_cap_alloc_balance == 1 && g_mbox.cal_accum_pa != 0U, "cross-gen race allocated accum seq=9");
        g_mbox.cal_cmd = BIAS_CAL_CMD_ABORT_FREE;
        g_race_new_cal_seq = 10U;
        snapshot_host_region();
        g_ticks += 26ULL * 5000ULL;
        bias_bg_recv_hook((void *)1);
        CHECK(g_race_new_cal_seq == 0U && g_cap_alloc_balance == 0 && g_mbox.cal_accum_pa == 0U &&
              g_mbox.cal_free_accum_ack == 9U && g_mbox.cal_ack_seq == 9U &&
              g_mbox.cal_cmd_seq == 10U && g_mbox.cal_cmd == BIAS_CAL_CMD_START,
              "abort-free acks ONLY snapshotted old seq=9 even if Region A advances to seq=10 mid-free");
        /* Confirm seq=10 is still active and runs cleanly */
        g_mbox.cal_target_frames = 1U;
        setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga, 0U, 0U);
        bias_post_hook();
        g_mbox.cal_target_frames = BIAS_CAL_FRAMES;
        CHECK(g_cap_alloc_balance == 0 && g_mbox.cal_ack_seq == 10U &&
              g_mbox.cal_state == BIAS_CAL_READY_FOR_HOST && g_mbox.cal_free_accum_ack == 10U,
              "new session seq=10 completes cleanly without premature ack");
        g_mbox.bias_ready = 1U;

        /* 5c. Final frame 45s host-read wait immediately exits & frees on ABORT_FREE (zero 45s hang) */
        g_mbox.cal_target_frames  = 1U;
        g_mbox.cal_cmd_seq        = 6U;
        g_mbox.cal_cmd            = BIAS_CAL_CMD_START;
        g_mbox.cal_free_accum_req = 0U;
        g_abort_on_ready_wait     = 1;
        snapshot_host_region();
        uint64_t t_before_wait = g_ticks;
        setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga, 0U, 0U);
        bias_post_hook();
        g_abort_on_ready_wait = 0;
        g_mbox.cal_target_frames = BIAS_CAL_FRAMES;
        CHECK(g_cap_alloc_balance == 0 && g_mbox.cal_accum_pa == 0U &&
              g_mbox.cal_free_accum_ack == 6U && g_mbox.cal_state == BIAS_CAL_IDLE &&
              (g_ticks - t_before_wait) < 26ULL * 1000000ULL,
              "final-frame host wait exits immediately on ABORT_FREE without waiting 45s");

        /* 6. Test calibration rejects OTF LRC active (sh[0] byte 1 == 1) with BIAS_CAL_ERR_FMT */
        g_mbox.cal_cmd_seq        = 3U;
        g_mbox.cal_cmd            = BIAS_CAL_CMD_START;
        g_mbox.cal_free_accum_req = 0U;
        snapshot_host_region();
        setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga, 0U, 1U);
        bias_post_hook();
        assert_host_region_untouched("cal lrc reject");
        CHECK(g_mbox.cal_state == BIAS_CAL_ERR_FMT && g_mbox.cal_ack_seq == 3U &&
              (g_mbox.cal_err_detail & 0x0100U) != 0U,
              "calibration rejects OTF LRC compressed WDMA cleanly");

        /* 6b. Unaligned wdma_pa (pa | 2) rejected with BIAS_CAL_ERR_FMT before any burst access */
        g_mbox.cal_cmd_seq        = 7U;
        g_mbox.cal_cmd            = BIAS_CAL_CMD_START;
        g_mbox.cal_free_accum_req = 0U;
        snapshot_host_region();
        setup_stock_still_regs(((uint32_t)(uintptr_t)shot_buf) | 2U, cal_ga, 0U, 0U);
        bias_post_hook();
        assert_host_region_untouched("cal unaligned reject");
        CHECK(g_mbox.cal_state == BIAS_CAL_ERR_FMT && g_mbox.cal_ack_seq == 7U &&
              g_cap_alloc_balance == 0,
              "calibration rejects unaligned wdma_pa cleanly");

        /* 7. Test hard overlap guard: if wdma_pa == accum_pa, RTOS refuses in-place corruption */
        g_mbox.cal_cmd_seq        = 4U;
        g_mbox.cal_cmd            = BIAS_CAL_CMD_START;
        g_mbox.cal_free_accum_req = 0U;
        snapshot_host_region();
        setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, cal_ga, 0U, 0U);
        bias_post_hook(); /* frame 0 allocates accum_pa */
        CHECK(g_mbox.cal_accum_pa != 0U, "overlap test frame 0 allocated accum");
        setup_stock_still_regs(g_mbox.cal_accum_pa, cal_ga, 0U, 0U); /* simulate wdma == accum! */
        bias_post_hook();
        assert_host_region_untouched("cal overlap guard");
        CHECK(g_mbox.cal_state == BIAS_CAL_ERR_ALLOC && g_mbox.cal_ack_seq == 4U &&
              g_mbox.cal_err_detail == g_mbox.cal_accum_pa,
              "overlap guard aborts with BIAS_CAL_ERR_ALLOC when wdma_pa == accum_pa");
        g_mbox.cal_cmd = BIAS_CAL_CMD_ABORT_FREE;
        bias_post_hook();
        CHECK(g_cap_alloc_balance == 0 && g_mbox.cal_accum_pa == 0U, "overlap test cleaned up accum");

        CHECK(g_dcache_inv_host_cnt >= 20U && g_dcache_clean_rtos_cnt >= 20U,
              "Strict non-coherent dcache inv/clean exercised on every hook");

        free(dark_buf);
        free(shot_buf);
    }

#ifndef main
    check_boot_epochs();
#endif

    if (g_fail == 0) {
        printf("PASS: all R80 RTOS QEMU ARM32 checks passed (pp_starts=%d, inv=%u, clean=%u, alloc_bal=%d)\n",
               g_pp_start_count, g_dcache_inv_host_cnt, g_dcache_clean_rtos_cnt, g_cap_alloc_balance);
        return 0;
    }
    fprintf(stderr, "FAIL: %d check(s) failed\n", g_fail);
    return 1;
}
