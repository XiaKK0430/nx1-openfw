#ifndef NX1_BIAS_CAL_ABI_H
#define NX1_BIAS_CAL_ABI_H

#include <stdint.h>

/* ============================================================================
 * NX1 R80c In-Camera 2D Sensor Bias Calibration — Shared RTOS <-> Linux ABI
 *
 * RTOS dead-space layout (verified CFEDebugProcess CLI-only):
 *   Code cave: 0x80153200 .. 0x80154bff (6,656 B)
 *   Mailbox:   0x80154c00 .. 0x80154eff (  768 B, 64-byte aligned, boot-zeroed)
 *
 * Master Bias file format (/opt/usr/nx1_bias_cal/master_bias_14b.bin):
 *   [ 0 .. 63 ]               : bias_file_hdr_t (64 B, little-endian, CRC32)
 *   [ 64 .. 64 + 50228223 ]   : 14-bit packed Bayer frame (6496x4336, stride 11584)
 *   Total size                : 50,228,288 B (47.90 MiB)
 *
 * Physics & hardware arithmetic (100% silicon-proven in R79j + R80b):
 *   - Calibrated from N=16 dark frames at ISO 1600 (Tv=160 ~1/1024s, Sv=144, analog 16x max).
 *   - Real NX1 Still PP_CORE WDMA geometry: 6496x4336 (0x1960x0x10f0), stride 11584 (0x2d40).
 *   - Pixel sum accum(x,y) = sum_{k=0..15} frame_k(x,y) is naturally in Q4 (16x ISO 1600).
 *   - Per-Bayer-channel median subtracted; base_bias = 512 added; clamped to [0, 16383].
 *   - At shooting time (single-shot RAW / RAW+JPG / JPG, ISO >= 1600):
 *       G_shot_q12 = DAMP_GA << DSH
 *       g_raw      = round(256 * G_shot_q12 / G_cal_q12)
 *       g          = clamp(round_to_8(g_raw), 8, 8192)    (PP_DSR gain, shift=12)
 *       DAMP_OA    = (g >> 1) & ~3U                       (<= 0x1000, silicon-proven!)
 *       O(x,y)     = clamp_[0,16383](S(x,y) - floor(D(x,y)*g/4096) + (DAMP_OA >> 2))
 *     Since base_bias = 512 and g is a multiple of 8:
 *       floor(512 * g / 4096) == g / 8 == (DAMP_OA >> 2)  -> 0.000 ADU exact pedestal match!
 * ============================================================================ */

#define BIAS_MAILBOX_VA       0x80154c00U
#define BIAS_MAILBOX_SIZE     768U
#define BIAS_MAILBOX_MAGIC    0x4E584243U  /* "NXBC" */
#define BIAS_MAILBOX_VERSION  1U

#define BIAS_FILE_MAGIC       0x3142584EU  /* "NXB1" */
#define BIAS_FILE_VERSION     1U

#define BIAS_WIDTH            6496U        /* 0x1960: silicon-verified Still PP WDMA width */
#define BIAS_HEIGHT           4336U        /* 0x10f0: silicon-verified Still PP WDMA height */
#define BIAS_STRIDE           11584U       /* 0x2d40: silicon-verified Still PP WDMA stride */
#define BIAS_RAW_BYTES        (BIAS_STRIDE * BIAS_HEIGHT)       /* 50,228,224 B */
#define BIAS_ACCUM_BYTES      (BIAS_WIDTH * BIAS_HEIGHT * 2U)   /* 56,333,312 B */
#define BIAS_BASE_PEDESTAL    512U         /* guarantees DAMP_OA <= 0x1000 up to ISO 51200 */
#define BIAS_CAL_FRAMES       32U          /* 32 dark frames averaged (half variance vs 16) */
#define BIAS_STORED_SCALE     16U          /* Master Bias payload normalized to exact Q4 (16x) */
#define BIAS_MIN_ISO          1600U
#define BIAS_DSR_SHIFT        12U
#define BIAS_DSR_MAX_GAIN     8192U        /* -> max DAMP_OA = 0x1000 (+1024 ADU) */

/* Linux -> RTOS calibration command values (written ONLY by Linux in 0x000..0x07f) */
#define BIAS_CAL_CMD_IDLE       0U
#define BIAS_CAL_CMD_START      1U  /* Start/continue N-frame ISO 1600 dark capture */
#define BIAS_CAL_CMD_ABORT_FREE 2U  /* Abort and free cal_accum_pa on next post_hook */

/* RTOS -> Linux calibration status values (written ONLY by RTOS in 0x080..0x1ff) */
#define BIAS_CAL_IDLE           0U
#define BIAS_CAL_CAPTURING      2U  /* RTOS accumulating frames 1..N-1 */
#define BIAS_CAL_READY_FOR_HOST 3U  /* N frames done & D-cache cleaned; Linux reads accum */
#define BIAS_CAL_ERR_ALLOC      4U  /* RTOS hal_cap_alloc(accum) failed */
#define BIAS_CAL_ERR_FMT        5U  /* Unexpected WDMA size/stride/LRC state */

/* Cache-line partition constants (Cortex-A7 64-byte cache lines; A7 & A9 are non-coherent) */
#define BIAS_MBOX_HOST_OFF      0x000U
#define BIAS_MBOX_HOST_SIZE     0x080U  /* 128 B: Linux writes ONLY, RTOS invalidates & reads ONLY */
#define BIAS_MBOX_RTOS_OFF      0x080U
#define BIAS_MBOX_RTOS_SIZE     0x180U  /* 384 B: RTOS writes & cleans ONLY, Linux reads ONLY */

/* Buffer mode published by Linux daemon */
#define BIAS_BUF_NONE           0U
#define BIAS_BUF_SMA_RESIDENT   1U  /* Permanent contiguous PA in /dev/d5_sma (0 B CAP_MEM!) */
#define BIAS_BUF_CAP_ONDEMAND   2U  /* Master Bias cached in Linux RAM; copied into temp CAP_MEM per shot */

/* Persistent storage paths on NX1 */
#define BIAS_DATA_DIR           "/opt/usr/nx1_bias_cal"
#define BIAS_FILE_PATH          "/opt/usr/nx1_bias_cal/master_bias_14b.bin"
#define BIAS_FILE_TMP_PATH      "/opt/usr/nx1_bias_cal/master_bias_14b.tmp"
#define BIAS_ENABLE_FLAG_PATH   "/opt/share/dfms/nx1_bias_enabled"
#define BIAS_SOCK_PATH          "/tmp/nx1-bias-daemon.sock"
#define BIAS_LOCK_PATH          "/tmp/nx1-bias-daemon.lock"

typedef struct __attribute__((packed)) {
    uint32_t magic;            /* BIAS_FILE_MAGIC */
    uint32_t version;          /* BIAS_FILE_VERSION */
    uint32_t width;            /* 6496 */
    uint32_t height;           /* 4336 */
    uint32_t stride;           /* 11584 */
    uint32_t bayer;            /* 0..3 */
    uint32_t base_pedestal;    /* 512 */
    uint32_t cal_frames;       /* 16 */
    uint32_t cal_gain_q12;     /* DAMP_GA << DSH measured at ISO 1600 */
    uint32_t cal_damp_ga;      /* raw DAMP_GA (0..65535) */
    uint32_t cal_damp_dsh;     /* raw DSH (0..4) */
    uint32_t payload_crc32;    /* IEEE CRC32 over BIAS_RAW_BYTES payload */
    uint16_t med_q4[4];        /* per-Bayer-channel median of 16-frame sum */
    uint32_t hdr_crc32;        /* IEEE CRC32 over bytes 0..55 + reserved */
    uint32_t reserved;         /* 0 */
} bias_file_hdr_t;             /* 64 B */

typedef struct {
    /* ========================================================================
     * Region A (0x000..0x07f, 128 B = 2 Cortex-A7 cache lines):
     *   WRITTEN ONLY BY LINUX (O_SYNC); READ ONLY BY RTOS (after dcache inv).
     * ======================================================================== */
    uint32_t magic;                  /* 0x00: BIAS_MAILBOX_MAGIC (written LAST by Linux) */
    uint32_t version;                /* 0x04: BIAS_MAILBOX_VERSION */
    uint32_t daemon_heartbeat;       /* 0x08 */
    uint32_t bias_enabled;           /* 0x0c: 0=Off, 1=On ("应用偏置校准: 是") */

    uint32_t bias_ready;             /* 0x10: 1=valid master bias ready */
    uint32_t bias_buf_mode;          /* 0x14: BIAS_BUF_NONE / SMA_RESIDENT / CAP_ONDEMAND */
    uint32_t bias_pa;                /* 0x18: PA when SMA_RESIDENT; 0 when CAP_ONDEMAND */
    uint32_t bias_width;             /* 0x1c: 6496 */

    uint32_t bias_height;            /* 0x20: 4336 */
    uint32_t bias_stride;            /* 0x24: 11584 */
    uint32_t bias_base;              /* 0x28: 512 */
    uint32_t cal_gain_q12;           /* 0x2c: measured G_cal in Q12 */

    uint32_t cal_frames;             /* 0x30: 16 */
    uint32_t min_iso;                /* 0x34: 1600 */
    volatile uint32_t load_done_seq; /* 0x38: Linux sets == load_req_seq after copy */
    volatile uint32_t load_status;   /* 0x3c: 0=OK, non-zero=ERR */

    volatile uint32_t cal_cmd;            /* 0x40: BIAS_CAL_CMD_* */
    volatile uint32_t cal_cmd_seq;        /* 0x44: incremented per new calibration session */
    volatile uint32_t cal_target_frames;  /* 0x48: 16 */
    volatile uint32_t cal_free_accum_req; /* 0x4c: Linux sets == cal_cmd_seq after copying accum */
    volatile uint32_t bias_gen;           /* 0x50: non-zero generation of active Master Bias file */
    volatile uint32_t host_ack_epoch;     /* 0x54: Linux sets == rtos_boot_epoch after resetting seq/config */
    uint32_t host_pad[10];                /* 0x58..0x7f: pad Region A to exact 128 B */

    /* ========================================================================
     * Region B (0x080..0x1ff, 384 B = 6 Cortex-A7 cache lines):
     *   WRITTEN ONLY BY RTOS (followed by dcache clean); READ ONLY BY LINUX.
     * ======================================================================== */
    uint32_t rtos_boot_tag;          /* 0x80: 0x52383048 ("R80H") */
    volatile uint32_t load_req_seq;  /* 0x84: RTOS increments after setting load_req_pa */
    volatile uint32_t load_req_pa;   /* 0x88: temp CAP_MEM PA allocated by RTOS */
    volatile uint32_t cal_state;     /* 0x8c: BIAS_CAL_* */

    volatile uint32_t cal_ack_seq;        /* 0x90: set == cal_cmd_seq when session ends (done/err/abort) */
    volatile uint32_t cal_active_seq;     /* 0x94: active calibration session seq */
    volatile uint32_t cal_count;          /* 0x98: 0..16 */
    volatile uint32_t cal_accum_pa;       /* 0x9c: PA of 56,333,312 B uint16_t accum in CAP_MEM */

    volatile uint32_t cal_free_accum_ack; /* 0xa0: set == cal_cmd_seq after hal_cap_free(accum) */
    volatile uint32_t cal_measured_ga;    /* 0xa4: live 0x20800b04[15:0] */
    volatile uint32_t cal_measured_dsh;   /* 0xa8: live 0x20800040[3:0] */
    volatile uint32_t cal_measured_damp_ctl; /* 0xac: live 0x20800b00 */

    volatile uint32_t cal_measured_bayer; /* 0xb0: live 0x20800000[9:8] */
    volatile uint32_t cal_measured_w;     /* 0xb4 */
    volatile uint32_t cal_measured_h;     /* 0xb8 */
    volatile uint32_t cal_measured_stride;/* 0xbc */

    volatile uint32_t cal_err_detail;     /* 0xc0: (wdma_ctl&0xff)|(lrc_enc_on<<8)|((r1274>>16)&0x8000) */
    volatile uint32_t normal_shot_armed;  /* 0xc4: 1 only inside Create Normal Recipe (RAW/RAW+JPG) */
    volatile uint32_t post_shot_pending;  /* 0xc8: 1 when upcoming Still_Single::postProcess should run bias sub */
    volatile uint32_t armed_iso;          /* 0xcc */

    volatile uint32_t armed_sv;           /* 0xd0 */
    volatile uint32_t armed_quality;      /* 0xd4: 0..3=JPG, 4+=RAW/RAW+JPG */
    volatile uint32_t isr_irq_mask;       /* 0xd8 */
    volatile uint32_t isr_t_wdma_lo;      /* 0xdc */

    volatile uint32_t isr_t_wdma_hi;      /* 0xe0 */
    uint32_t shots_applied;               /* 0xe4 */
    uint32_t shots_applied_jpg;           /* 0xe8 */
    uint32_t shots_applied_raw;           /* 0xec */

    uint32_t shots_skipped_iso;           /* 0xf0 */
    uint32_t shots_skipped_mode;          /* 0xf4 */
    uint32_t shots_skipped_notready;      /* 0xf8 */
    uint32_t shots_err_gate;              /* 0xfc */

    uint32_t shots_err_fmt;               /* 0x100 */
    uint32_t shots_err_timeout;           /* 0x104 */
    uint32_t shots_err_load;              /* 0x108 */
    uint32_t last_shot_iso;               /* 0x10c */

    uint32_t last_shot_sv;                /* 0x110 */
    uint32_t last_shot_ga;                /* 0x114 */
    uint32_t last_shot_dsh;               /* 0x118 */
    uint32_t last_shot_gain_q12;          /* 0x11c */

    uint32_t last_dsr_gain;               /* 0x120 */
    uint32_t last_damp_oa;                /* 0x124 */
    uint32_t last_m2m_ticks;              /* 0x128 */
    uint32_t last_m2m_irq;                /* 0x12c */

    uint32_t last_wdma_pa;                /* 0x130 */
    uint32_t last_wdma_stride;            /* 0x134 */
    uint32_t last_wdma_wh;                /* 0x138 */
    uint32_t last_wdma_ctl;               /* 0x13c */

    uint32_t cal_ooc_ctl;                 /* 0x140: live 0x20800500 (PP_OOC_CTL) */
    uint32_t cal_obd_ctl;                 /* 0x144: live 0x20800400 (PP_OBD_CTL) */
    uint32_t cal_lob_ctl;                 /* 0x148: live 0x20800600 (PP_LOB_CTL) */
    uint32_t cal_cfpn_ctl;                /* 0x14c: live 0x20800d00 (PP_CFPN_SH) */

    uint32_t cal_damp_oa;                 /* 0x150: live 0x20800b0c (PP_DAMP_OA) */
    uint32_t cal_obd_top0;                /* 0x154: live 0x20800420 (OBD Top OB ch0/ch1) */
    uint32_t cal_obd_top1;                /* 0x158: live 0x20800424 (OBD Top OB ch2/ch3) */
    uint32_t cal_ooc_ob0;                 /* 0x15c: live 0x20800504 (PP_OOC_OB_REG0) */

    uint32_t cal_ooc_diff0;               /* 0x160: live 0x20800514 (PP_OOC_OB_DIFF0) */
    uint32_t cal_px_sample;               /* 0x164: center-row unpacked (p0 | (p1<<16)) */
    uint32_t cal_shutter_us;              /* 0x168: live prop 0x148 (ShutterUs) */
    uint32_t cal_accum_ticks;             /* 0x16c: 26 MHz ticks spent in accum_packed14_frame */

    /* X-ray spatial & RTOS-vs-Linux verification telemetry (0x170..0x1c7, fits inside 0x200) */
    uint32_t cal_top_fmt;                 /* 0x170: live 0x20800004 (PP_TOP_FMT) */
    uint32_t cal_path_mux;                /* 0x174: live 0x20800024 (PP_PATH_MUX) */
    uint32_t cal_ooc_act_x;               /* 0x178: live 0x2080050c (PP_OOC_ACT_X) */
    uint32_t cal_ooc_act_y;               /* 0x17c: live 0x20800510 (PP_OOC_ACT_Y) */

    uint32_t cal_lsc_ctl;                 /* 0x180: live 0x20800700 (PP_LSC_CTL) */
    uint32_t cal_rtos_wdma_mean[4];       /* 0x184..0x193: RTOS mean of wdma_pa (4 ch, every 16th row) */
    uint32_t cal_rtos_acc_mean[4];        /* 0x194..0x1a3: RTOS mean of accum_pa (4 ch, every 16th row) */
    uint32_t cal_wdma_tl;                 /* 0x1a4: wdma (x=0, y=0) p0|(p1<<16) */

    uint32_t cal_wdma_c23;                /* 0x1a8: wdma (x=3248, y=2168) p2|(p3<<16) */
    uint32_t cal_wdma_br;                 /* 0x1ac: wdma (x=6492, y=4335) p0|(p1<<16) */
    uint32_t cal_acc_tl;                  /* 0x1b0: RTOS accum (x=0, y=0) a0|(a1<<16) */
    uint32_t cal_acc_c01;                 /* 0x1b4: RTOS accum (x=3248, y=2168) a0|(a1<<16) */

    uint32_t cal_acc_c23;                 /* 0x1b8: RTOS accum (x=3248, y=2168) a2|(a3<<16) */
    uint32_t cal_acc_br;                  /* 0x1bc: RTOS accum (x=6492, y=4335) a0|(a1<<16) */
    uint32_t cal_wdma_raw0;               /* 0x1c0: raw u32 at wdma (0,0) */
    uint32_t cal_wdma_rawc;               /* 0x1c4: raw u32 at wdma (3248,2168) */
    uint32_t pending_onlylrc_mat;         /* 0x1c8: OnlyLRC mat ptr awaiting addDep(IPC, OnlyLRC) */
    uint32_t armed_drive;                 /* 0x1cc: cap+0x49 drive/mode enum */

    /* R80k/R80l persistent pool-35 Master Bias residency (0x1d0..0x1ef, fits inside 0x200) */
    volatile uint32_t res_cap_pa;         /* 0x1d0: persistent pool-35 PA (0 if unallocated) */
    volatile uint32_t res_cap_gen;        /* 0x1d4: bias_gen valid in res_cap_pa (0 if loading/empty) */
    volatile uint32_t res_cap_pending_gen;/* 0x1d8: bias_gen being loaded by load_req_seq */
    uint32_t res_cap_hits;                /* 0x1dc: 0 ms persistent pool-35 cache hit counter */

    volatile uint32_t res_cap_busy;       /* 0x1e0: atomic A7 task lock across bg & Capture */
    uint32_t bg_last_ticks;               /* 0x1e4: 26 MHz low32 throttle for bg sync */
    uint32_t bg_preload_starts;           /* 0x1e8: background preloads started */
    uint32_t bg_free_count;               /* 0x1ec: background frees completed */

    volatile uint32_t rtos_boot_epoch;   /* 0x1f0: incremented on every A7 reset (cold boot & STR wake-up), never 0 */
    uint32_t mailbox_pad[67];             /* 0x1f4..0x2ff: reserved */
} bias_cal_mailbox_t;

_Static_assert(sizeof(bias_file_hdr_t) == 64U, "bias_file_hdr_t must be 64 bytes");
_Static_assert(__builtin_offsetof(bias_cal_mailbox_t, host_ack_epoch) == 0x54U,
               "host acknowledgment epoch must be at 0x54");
_Static_assert(__builtin_offsetof(bias_cal_mailbox_t, rtos_boot_tag) == BIAS_MBOX_RTOS_OFF,
               "RTOS region must start at 64-byte aligned offset 0x80");
_Static_assert(__builtin_offsetof(bias_cal_mailbox_t, rtos_boot_epoch) == 0x1f0U,
               "RTOS boot epoch must be at 0x1f0");
_Static_assert(__builtin_offsetof(bias_cal_mailbox_t, mailbox_pad) <= (BIAS_MBOX_RTOS_OFF + BIAS_MBOX_RTOS_SIZE),
               "RTOS fields exceed 384 B clean window");
_Static_assert(sizeof(bias_cal_mailbox_t) == BIAS_MAILBOX_SIZE, "mailbox must be 768 bytes");

/* Pure helper shared by RTOS, Linux daemon, and tests:
 * Compute PP_DSR gain (shift=12) and PP_DAMP OA for exact 0.000 ADU pedestal cancellation.
 * Returns 1 on valid calculation, 0 on invalid cal_gain_q12 or shot_gain_q12. */
static inline int bias_calc_dsr_params(
    uint32_t shot_gain_q12, uint32_t cal_gain_q12, uint32_t cal_frames, uint32_t base_pedestal,
    uint32_t *out_dsr_gain, uint32_t *out_damp_oa)
{
    if (cal_gain_q12 == 0U || shot_gain_q12 == 0U || cal_frames == 0U || base_pedestal == 0U) {
        return 0;
    }
    /* Pure 32-bit arithmetic (Cortex-A7 hardware udiv; zero __aeabi_uldivmod in freestanding RTOS).
     * Clamp shot_gain_q12 <= 524288 (128x, well above ISO 51200's ~34x) so 4096*shot < 2^31. */
    if (shot_gain_q12 > 524288U) shot_gain_q12 = 524288U;
    uint32_t den = cal_frames * cal_gain_q12;
    if (den == 0U) return 0;
    uint32_t num = (shot_gain_q12 << BIAS_DSR_SHIFT) + (den >> 1);
    uint32_t g_raw = num / den;
    /* Round g to nearest multiple of 8 so floor(512 * g / 4096) == g/8 == (DAMP_OA >> 2) exactly! */
    uint32_t g = (g_raw + 4U) & ~7U;
    if (g < 8U) g = 8U;
    if (g > BIAS_DSR_MAX_GAIN) g = BIAS_DSR_MAX_GAIN;

    /* Pedestal subtracted by PP_DSR is (base_pedestal * g) >> 12.
     * PP_DAMP adds (DAMP_OA >> 2) at DSH=0 -> set DAMP_OA = ((base_pedestal * g) >> 12) << 2. */
    uint32_t ped = (base_pedestal * g) >> BIAS_DSR_SHIFT;
    uint32_t oa  = ped << 2;
    if (oa > 0x1000U) {
        /* Keep strictly inside silicon-proven DAMP_OA <= 0x1000 range */
        oa = 0x1000U;
    }
    *out_dsr_gain = g;
    *out_damp_oa  = oa;
    return 1;
}

#endif /* NX1_BIAS_CAL_ABI_H */
