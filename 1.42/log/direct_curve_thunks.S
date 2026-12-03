.syntax unified
.arm
.text
.global constructor, capture, capture_bit, luma, stale_sync, direct_gate, direct_xy, clamp_gate, highlight_gate, mcb_gamma, ei_delta, gain_hold, ae_bv_comp, ae_lv_bv, ae_main_fp, auto_iso_min, sv_floor, builder_sv_floor, apply_sv_floor, apply_sv_floor_commit, movie_live_floor, movie_manual_floor, manual_sv_floor, movie_p_knee, movie_a_knee, movie_p_av_quantize, result_sv_floor, ev_limit_gate, ev_backend_gate, custom_ec_active, smart_range_mcb_gate, smart_range_after_gamma, smart_range_alt_mcb_gate, smart_range_effective_getter, af_log_shift, caf_record_aggregate, caf_record_tile, caf_tile_sync_and_comp, caf_record_compensate, paf_reader_simple, paf_reader_merged, paf_reader_batch, movie_active, direct_xy_tail, pw_custom_val, cc_gamut_apply, three_aic_apply_for_s, three_aic_init_ioctl, paf_compute_zc, paf_zc_subcmd, af_hw_live_sync, iq76_commit_sync, rfsm_init_tail, rfsm_enter_paf_initial, ng_drive_focus_entry, mark_caf_peak_locked, caf_peak_lock_608, cf4_then_mark_locked, check_stable_exit, paf_ng_handoff, af_get_physical_iso_20007, caf_set_coring_sync, hpf_coring_calc_s3, af_set_coring_underflow, obs_paf120_arrival_s3, obs_confirmed_arrival_s3, slog2_x_grid, slog3_x_grid, hlg_x_grid, sgamut_q8, sgamut3_cine_q8, bt2020_q8, helpers_end

constructor:
    str r2, [sp, #0x0c]
    mov ip, #1
    str ip, [sp, #0x14]
    mov r1, #8
    b 0x803c7dc4

capture:
    push {r4, lr}
    bl capture_bit
    ldr ip, [sp, #0x1c]
    bic ip, ip, #1
    orr ip, ip, r0
    str ip, [sp, #0x1c]
    pop {r4, pc}

luma:
    push {r4, lr}
    bl movie_active
    cmp r0, #0
    beq 1f
    bl 0x8038a5e0
    sub r0, r0, #3
    cmp r0, #2
    movls r0, #0
    popls {r4, pc}
1:
    b 0x8038a624

stale_sync:
    bl 0x8038a5e0
    cmp r0, #3
    movge r0, #0
    popge {r4, pc}
    mov r3, #0
    b 0x8004cd14

direct_gate:
    ldr r0, [sp, #0x1c]
    tst r0, #1
    beq 2f
    sub r0, r9, #3
    cmp r0, #2
    bls direct_xy
2:
    cmp r9, #5
    movhi r9, #0
    b 0x8038a660

direct_xy:
    add r0, sp, #0x14c
    str r0, [sp, #0x2c]
    b direct_xy_tail

.org 196
clamp_gate:
    ldr r0, [sp, #0x1c]
    and r0, r0, #0x1d
    sub r0, r0, #13
    cmp r0, #8
    tstls r0, #3
    beq 0x80392be0
    ldr r4, [sp, #0x28]
    b 0x80392bb8

highlight_gate:
    @ The first native packer reuses sp+0x1c; 0x80392834 saved this key at fp+0xe40.
    ldr r0, [fp, #0xe40]
    and r0, r0, #0x1d
    sub r0, r0, #13
    cmp r0, #8
    tstls r0, #3
    moveq sl, r5
    beq 0x803931d4
    mov sl, r8
    b 0x803931ac

mcb_gamma:
    cmp r0, #0x6b
    bne 0x8004a06c
    sub ip, r1, #0x6b0000
    cmp ip, #5
    bhi 0x8004a06c
    str r0, [r2]
    str r1, [r3]
    b 0x80048d74

.org 296
ei_delta:                       @ EQ iff movie_active && Gamma3..5; r2=0x300 (3/4) or 0x100 (5)
    push {r0, r1, r3, r4, ip, lr}
    bl movie_active
    bne 3f
    bl 0x8038a5e0
    sub r0, r0, #3
    cmp r0, #2
    movlo r2, #0x300
    moveq r2, #0x100
    cmpls r0, r0
3:
    pop {r0, r1, r3, r4, ip, lr}
    bx lr

.org 352
gain_hold:                      @ change hardware allocation, never the logical r6 publications
    sub r0, r6, r0, lsl #4
    push {ip, lr}
    bl ei_delta
    bne 4f
    subs r0, r0, r2
    movlt r0, #0
4:
    pop {ip, lr}
    b 0x802c1f24

.org 416
auto_iso_min:
    strh r3, [r4, r1]
    push {r0, r1, r2, r4, ip, lr}
    sub r0, r5, #4               @ I may be separate from the cache owner r4.
    bl apply_sv_floor
    pop {r0, r1, r2, r4, ip, lr}
    cmp r2, #0
    cmpgt r3, r2
    movgt r2, r3
    cmp ip, #0
    b 0x802e0584

.org 468
sv_floor:
    push {r0, r1, r2, r4, ip, lr}
    @ r0 is the fresh AE mode, not a cached Gamma or selected Sv.
    sub r0, r0, #15
    cmp r0, #4
    bls 5f
    bl 0x802c3458
    mov r4, r0
    mov r1, #0x76               @ raw eIQ_ID_IS_MOVIE_RECORDING, not normalized bool
    bl context_iq_value
    cmp r0, #1
    beq 5f
    mov r0, r4
    mov r1, #0x6f               @ eIQ_ID_APP_MODE
    bl context_iq_value
    cmp r0, #22
    bne 6f
5:
    @ The bounded IQ Gamma getter is 8038a5e0, not 803907d8 (inside key packing).
    bl 0x8038a5e0
    mov r3, #0x50
    sub r0, r0, #3
    cmp r0, #2
    movlo r3, #0x80
    moveq r3, #0x60
    pop {r0, r1, r2, r4, ip, pc}
6:
    mov r3, #0x50
    pop {r0, r1, r2, r4, ip, pc}

.org 564
context_iq_value:                @ r0=IQ object, r1=id; zero on an unwritten result
    push {r2, lr}
    ldr r3, [r0]
    ldr r3, [r3, #0x10]
    mov r2, #0
    str r2, [sp]
    mov r2, sp
    blx r3
    ldr r0, [sp]
    pop {r2, pc}

builder_sv_floor:
    push {r0, lr}
    add r0, sb, #0x400
    ldrsh r0, [r0, #0x24]
    bl sv_floor
    pop {r0, pc}

apply_sv_floor:                  @ r0=P, r3=floor on return; preserve arguments
    push {r0, r1, r2, r4, ip, lr}
    mov r4, r0
    ldrsh r0, [r4, #0x36]
    bl sv_floor
    cmp r3, #0x50               @ s==0 (Original/Still): return immediately with ZERO stores!
    popeq {r0, r1, r2, r4, ip, pc}
    b apply_sv_floor_commit
    .space 44

movie_live_floor:                @ native push {r4,lr} already executed
    push {r0, r1, r2, lr}
    bl apply_sv_floor
    pop {r0, r1, r2, lr}
    ldrsh r3, [r0, #0x36]
    b 0x802dedb8

movie_manual_floor:              @ native push {r4,r5,lr}: align before BL
    push {r0, r1, r2, ip, lr}
    bl apply_sv_floor
    pop {r0, r1, r2, ip, lr}
    ldrsh r3, [r0, #0x36]
    b 0x802df070

manual_sv_floor:
    push {r0, r1, r3, lr}
    add r0, r4, #0x400
    ldrsh r0, [r0, #0x24]
    bl sv_floor
    cmp r2, r3
    movlt r2, r3
    pop {r0, r1, r3, lr}
    b 0x802d6214

movie_p_knee:                    @ keep max-1EV points inside [minimum,maximum]
    sub ip, ip, #0x100
    cmp ip, r7
    movlt ip, r7
    b 0x802e4dd4

movie_a_knee:
    sub sb, r1, #0x100
    cmp sb, r6
    movlt sb, r6
    b 0x802e516c

result_sv_floor:                 @ both full 802de888 Sv paths join at 802deaa8
    push {r0, r1, r2, r3, ip, lr}
    bl 0x802decbc
    ldrsh r0, [r0, #0x36]
    bl sv_floor
    cmp r3, #0x50
    beq 7f
    lsl r3, r3, #4
    ldrsh r1, [sp, #0x24]       @ caller sp+0x0c: signed final Sv_Q8
    cmp r1, r3
    strhlt r3, [sp, #0x24]
7:
    pop {r0, r1, r2, r3, ip, lr}
    add ip, sp, #8
    b 0x802deaac

.org 848
ae_bv_comp:                     @ r0=raw Q8 error; r1=the statistics frame's Sv_Q4
    push {r1, r2, r3, r4, ip, lr}
    mrs r4, cpsr
    bl ei_delta
    bne 8f
    subs r1, r1, #0x50
    movlt r1, #0
    lsl r1, r1, #4
    cmp r1, r2
    movgt r1, r2
    add r0, r0, r1
8:
    msr cpsr_f, r4
    pop {r1, r2, r3, r4, ip, lr}
    bx lr

.org 900
ae_lv_bv:
    push {r1, lr}
    bl 0x802e6c74
    ldrsh r1, [sp, #0x0c]      @ original caller sp+4
    bl ae_bv_comp
    pop {r1, pc}

ae_main_fp:
    push {r1, lr}
    ldrsh r1, [sp, #0x34]      @ original caller sp+0x2c
    bl ae_bv_comp
    mov fp, r0                 @ seed, retained target and fallback share logical error
    pop {r1, lr}
    b 0x802dbd94

.org 1088
ev_limit_gate:
    push {r1, r2, r3, r4, ip, lr}
    mrs r4, cpsr
    bne 9f
    bl custom_ec_active
    cmp r0, #0
    movne r0, #0x30
    moveq r0, #0x10
9:
    msr cpsr_f, r4              @ native movne r0,#0x50 still uses the BAG flags
    pop {r1, r2, r3, r4, ip, pc}

.org 1136
ev_backend_gate:
    push {r0, r1, r2, r3, r4, r9, ip, lr}
    bl custom_ec_active
    cmp r0, #0
    moveq r4, #0x10
    movne r4, #0x30
    cmp r8, r4
    movge r8, r4
    pop {r0, r1, r2, r3, r4, r9, ip, pc}

.org 1184
custom_ec_active:
    push {r4, lr}
    bl 0x802cbb4c
    bl 0x802cbdfc
    cmp r0, #0
    movne r0, #0
    popne {r4, pc}
    bl 0x8038a5e0
    sub r0, r0, #3
    cmp r0, #2
    movhi r0, #0
    pophi {r4, pc}
    bl 0x802d171c
    add r0, r0, #0x400
    ldrsh r0, [r0, #0x24]
    sub r0, r0, #15
    cmp r0, #4
    bls 10f
    bl 0x802c3458
    mov r4, r0
    mov r1, #0x76
    bl context_iq_value
    cmp r0, #1
    beq 10f
    mov r0, r4
    mov r1, #0x6f
    bl context_iq_value
    cmp r0, #22
    moveq r0, #1
    movne r0, #0
    pop {r4, pc}
10:
    mov r0, #1
    pop {r4, pc}

smart_range_mcb_gate:             @ 0x8000dcf8: suppress active state, not the saved preference
    push {r4, lr}
    mov r4, r0
    bl 0x8038a5e0
    sub r0, r0, #3
    cmp r0, #2
    movls r4, #0
    cmp r4, #1
    movne r4, #0
    bl 0x800952ec
    mov r1, #0x4e
    mov r2, r4
    bl 0x80095584               @ unchanged UserData cannot notify its IQ observer
    mov r0, r4
    pop {r4, lr}
    cmp r0, #0
    b 0x8004f2e8

smart_range_after_gamma:          @ 0x8000dd38: clamp direct writers and heal unchanged UserData
    push {r4, r5, r6, lr}
    mov r5, r0                  @ retain the committing IQ handle across nested observers
    cmp r1, #0x4e
    bne 11f
    push {r0, r1, r2, r3}
    bl 0x8038a5e0
    sub r0, r0, #3
    cmp r0, #2
    pop {r0, r1, r2, r3}
    movls r2, #0
11:
    bl 0x80095584
    cmp r4, #0x6b
    popne {r4, r5, r6, pc}
    mov r6, r0
    mov r0, #0x148
    bl 0x8004e6ec
    bl 0x8038a5e0
    sub r0, r0, #3
    cmp r0, #2
    movls r2, #0
    bls 12f
    mov r0, #0x148
    bl 0x8005f114
    cmp r0, #1
    moveq r2, #1
    movne r2, #0
12:
    mov r0, r5
    mov r1, #0x4e
    bl 0x80095584               @ unchanged UserData[0x15] suppresses its observer
    mov r0, r6
    pop {r4, r5, r6, pc}

smart_range_alt_mcb_gate:        @ 0x8000ddb4: accepted 0x1167 On conversion
    push {r0, r1, r3, lr}
    bl 0x8038a5e0
    sub r0, r0, #3
    cmp r0, #2
    movls r2, #0
    movhi r2, #1
    pop {r0, r1, r3, lr}
    b 0x80048d6c                @ native movt r2,#0x15; store and return

smart_range_effective_getter:    @ 0x8000ddd4: entered only for APP_MODE==22
    ldr r3, [r0, #0x2d4]       @ same IQ object's committed Movie Gamma
    sub r3, r3, #3
    cmp r3, #2
    movls r0, #0
    ldrhi r0, [r0, #0x13c]
    b 0x802c3e48                @ skip the photo ldrne after changing flags

af_log_shift:                    @ r2=0 (Stock/Still), 1 (Movie HLG), 3 (Movie S-Log2/3); Z=1 iff r2==0
    push {r3, lr}
    bl ei_delta
    movne r2, #0
    lsreq r2, r2, #8
    cmp r2, #0
    pop {r3, lr}
    bx lr

.org 1600
caf_record_aggregate:
    str r2, [r4, #0x2c]
    push {r0-r3, r5-r7, lr}
    mrs r7, cpsr
    bl af_hw_live_sync          @ once-per-frame post-DMA transition sync (zero MMIO in steady state)
    bl caf_record_compensate
    msr cpsr_f, r7              @ 802bc268 still consumes selector CMP flags
    pop {r0-r3, r5-r7, lr}
    b 0x802bc268

caf_record_tile:
    str r1, [r4, #0x2c]
    push {r0-r3, r5-r7, lr}
    mrs r7, cpsr
    bl caf_tile_sync_and_comp
    msr cpsr_f, r7
    pop {r0-r3, r5-r7, lr}
    b 0x802bc2d8

caf_record_compensate:          @ r4=private copied record, never the DMA buffer
    push {r5-r9, lr}            @ 24B -> strict 8-byte AAPCS aligned!
    bl af_log_shift
    cmp r2, #3
    popne {r5-r9, pc}           @ s==0 (Original/Still) & s==1 (HLG, 2.0x in 3AIC HW): 100.0% no-op!
    movw r7, #610               @ 610/256 = 2.3828125x: normalizes s9 3AIC 3.359x [252,255,252,101] -> 8.005x!
    mov r5, #0x0c               @ scale +0x0c..+0x1c (IIR1/IIR2/FIR/MBP) & +0x28..+0x2c (SUM_Y); skip +0x20 (AFCN)!
1:
    ldr r0, [r4, r5]
    umull r1, r2, r0, r7        @ 64-bit product r2:r1 = r0 * 610 (zero 32-bit overflow risk!)
    adds r1, r1, #128           @ + 0.5 ULP rounding
    adc r2, r2, #0
    cmp r2, #0x100              @ (product >> 8) >= 2^32?
    lsrlo r0, r1, #8
    orrlo r0, r0, r2, lsl #24
    mvnhs r0, #0                @ unsigned 32-bit saturate to 0xffffffff
    str r0, [r4, r5]
    add r5, r5, #4
    cmp r5, #0x20
    moveq r5, #0x28             @ scale +0x0c..+0x1c & +0x28..+0x2c; leave AFCN +0x20 unscaled!
    cmp r5, #0x30
    blo 1b
    ldr r8, [r4, #0x24]
    movw r6, #0x3fff            @ 14-bit post-Knee maximum (16383) for BOTH YMAX and YMIN!
    ubfx r0, r8, #14, #16       @ native LSR #14 / STRH retains packed bits 29:14 (YMAX)
    mul r0, r0, r7
    add r0, r0, #128
    lsr r0, r0, #8
    cmp r0, r6
    movhi r0, r6
    bfi r8, r0, #14, #16        @ preserve bits 31:30 of +0x24
    ubfx r0, r8, #0, #14        @ YMIN [13:0]
    mul r0, r0, r7
    add r0, r0, #128
    lsr r0, r0, #8
    cmp r0, r6
    movhi r0, r6
    bfi r8, r0, #0, #14
    str r8, [r4, #0x24]
    pop {r5-r9, pc}

paf_reader_simple:             @ both DMA layouts join this native epilogue
    push {r0-r7, ip, lr}
    mrs r7, cpsr
    mov r0, r8
    mov r1, sl
    mov r3, #1
    bl paf_reader_curves
    msr cpsr_f, r7
    pop {r0-r7, ip, lr}
    add sp, sp, #0x0c
    b 0x80303c84

paf_reader_merged:
    push {r0-r7, ip, lr}
    mrs r7, cpsr
    mov r0, r4
    mov r1, r5
    mov r3, #1
    bl paf_reader_curves
    msr cpsr_f, r7
    pop {r0-r7, ip, lr}
    add sp, sp, #8
    b 0x80303e3c

paf_reader_batch:              @ five raw pairs BEFORE 803040e0 reads/derives more curves
    push {r0-r7, ip, lr}
    mrs r7, cpsr
    ldr r0, [sp, #0x30]        @ original sp+8
    ldr r1, [sp, #0x34]        @ original sp+c
    mov r3, #5
    bl paf_reader_curves
    msr cpsr_f, r7
    pop {r0-r7, ip, lr}
    b 0x803251f4               @ replay displaced BL, returning to 8030406c

paf_reader_curves:             @ r0/r1=Points arrays, r3=number of pairs
    push {r4-r6, lr}
    mov r4, r0
    mov r5, r1
    mov r6, r3
    bl af_log_shift
    popeq {r4-r6, pc}          @ s==0 (Stock/Still): 1.0x no-op; s==1 (2x) & s==3 (8x) shift by r2!
2:
    mov r0, r4
    bl paf_scale_curve
    mov r0, r5
    bl paf_scale_curve
    add r4, r4, #0x28
    add r5, r5, #0x28
    subs r6, r6, #1
    bne 2b
    pop {r4-r6, pc}

.org 2064
movie_active:                   @ r0=1 & EQ iff (raw IQ[0x76]==1 || IQ[0x6f]==22); else r0=0 & NE
    push {r1-r4, ip, lr}
    bl 0x802c3458
    mov r4, r0
    mov r1, #0x76
    bl context_iq_value
    cmp r0, #1
    beq 1f
    mov r0, r4
    mov r1, #0x6f
    bl context_iq_value
    cmp r0, #22
    moveq r0, #1
    movne r0, #0
    cmp r0, #1
1:
    pop {r1-r4, ip, pc}

capture_bit:                    @ Stock (Gamma not in 3..5): exact 0x8038a698; Custom 3..5: movie_active
    push {r4, lr}
    bl 0x8038a5e0
    sub r0, r0, #3
    cmp r0, #2
    bls 1f
    pop {r4, lr}
    b 0x8038a698
1:
    bl movie_active
    pop {r4, pc}

direct_xy_tail:
    adr r1, slog2_x_grid
    cmp r9, #4
    adreq r1, slog3_x_grid
    cmp r9, #5
    adreq r1, hlg_x_grid
    mov r2, #0x4c
    bl 0x804d9718
    ldr r3, [sp, #0x150]        @ X[1] -> [-3*X[1], -2*X[1], -X[1]] avoids 0x80392a44 slope clamp
    rsb r3, r3, #0
    lsl r2, r3, #1
    add r1, r2, r3
    add r0, sp, #0x38
    stm r0, {r1, r2, r3}
    movw r1, #0xd610
    movt r1, #0x8000
    mov r2, #0x4c
    mla r1, r9, r2, r1
    add r0, sp, #0x1a4
    bl 0x804d9718
    ldr r0, [sp, #0x190]
    b 0x803929fc

pw_custom_val:                  @ r7=loop idx 0..6, r3=Gamma-3 (0=S-Log2, 1=S-Log3, 2=HLG)
    cmp r7, #3
    movlo r2, #0xff
    movtlo r2, #0x0800
    bxlo lr
    movw r2, #0xd80a
    movt r2, #0x000f
    cmp r7, #4                  @ r7==4 -> IQ[0x56] (eIQ_ID_PW_SHARPNESS)
    movteq r2, #0xff6f          @ minimum sharpness (-10 -> 0) for S-Log2, S-Log3, AND HLG
    bx lr

cc_gamut_apply:                 @ hooked at 0x80386194 (Movie) and 0x80385464 (Live-View)
    push {r4, r5, lr}
    sub sp, sp, #20             @ 12+20=32B -> 8-byte AAPCS aligned scratch int16_t[9]
    bl ei_delta
    bne 1f
    bl 0x8038a5e0
    sub r0, r0, #3
    mov r1, #18
    adr r5, sgamut_q8
    mla r5, r0, r1, r5
    mov r0, sp
    mov r1, r5
    mov r2, r8
    bl 0x80384e8c
    mov r0, r8
    mov r1, sp
    mov r2, #0x12
    bl 0x804d9718
    mov r0, sp
    mov r1, r5
    mov r2, r7
    bl 0x80384e8c
    mov r0, r7
    mov r1, sp
    mov r2, #0x12
    bl 0x804d9718
    mov r0, sp
    mov r1, r5
    mov r2, r6
    bl 0x80384e8c
    mov r0, r6
    mov r1, sp
    mov r2, #0x12
    bl 0x804d9718
1:
    add sp, sp, #20
    pop {r4, r5, lr}
    b 0x802c3458

slog2_x_grid:
    .long 0, 12, 38, 81, 146, 250, 418, 655, 1016, 1516, 2200, 2894, 3824, 5469, 7546, 9600, 11186, 11368, 16383
slog3_x_grid:
    .long 0, 7, 9, 16, 29, 52, 92, 160, 280, 480, 835, 1422, 2311, 3799, 5861, 9076, 12805, 15425, 16383
hlg_x_grid:
    .long 0, 1, 5, 9, 12, 21, 39, 90, 223, 504, 1068, 1721, 2754, 4293, 6499, 9954, 13167, 15208, 16383
sgamut_q8:
    .short 145, 88, 23, 20, 204, 32, 6, 28, 222
sgamut3_cine_q8:
    .short 166, 66, 24, 22, 195, 39, 9, 33, 214
bt2020_q8:
    .short 161, 84, 11, 18, 235, 3, 4, 23, 229
    .short 0

paf_scale_curve:                @ r0=Points*, r2=shift s (1 or 3, preserved!); y vector at +0x24
    ldr r1, [r0, #0x18]
    cmp r1, #0
    bxne lr
    ldr r1, [r0, #0x1c]
    cmp r1, #17
    bxne lr
    ldr r1, [r0, #0x24]
    mov r3, #17
    mvn ip, #0xe0000000         @ 0x1fffffff ceiling: 4*C <= 0x7ffffffc (0x80316240) and (u+v) <= 0x3ffffffe
3:
    ldr r0, [r1]
    cmn r0, #0x80000001         @ preserve the native INT_MAX overflow sentinel
    beq 4f
    cmp r0, #0
    ble 4f                      @ do not turn missing/negative costs into evidence
    cmp r0, ip, lsr r2
    lslls r0, r0, r2            @ << 1 (2.0x) for HLG (s=1), << 3 (8.0x) for S-Log2/3 (s=3)
    movhi r0, ip
    str r0, [r1]
4:
    add r1, r1, #4
    subs r3, r3, #1
    bne 3b
    bx lr

apply_sv_floor_commit:          @ entered from apply_sv_floor only when r3 != 0x50 (HLG 0x60 / S-Log 0x80)
    strh r3, [r4, #0x26]        @ also consumed by native 802df818
    strh r3, [r4, #0x28]        @ I+24: Movie minimum (Auto AND Manual)
    strh r3, [r4, #0x2c]        @ I+28: common minimum
    strh r3, [r4, #0x48]        @ I+44: user Auto minimum
    ldrsh r1, [r4, #0x1e]
    cmp r1, r3
    strhlt r3, [r4, #0x1e]
    ldrsh r1, [r4, #0x20]
    cmp r1, r3
    strhlt r3, [r4, #0x20]
    ldrsh r1, [r4, #0x4c]
    cmp r1, r3
    strhlt r3, [r4, #0x4c]
    pop {r0, r1, r2, r4, ip, pc}

three_aic_apply_for_s:          @ r0=s (0, 1, 3); assumes 3AIC MMIO is clocked; preserves r4..r11
    push {r4, r5}
    mov r2, r0
    movw r0, #0x004b
    movt r0, #0x004c            @ s==0: (76 << 16) | 75 = 0x004c004b (1.000x stock)
    movw r1, #0x004b
    movt r1, #0x001e            @ s==0: (30 << 16) | 75 = 0x001e004b
    cmp r2, #1
    movweq r0, #0x0096
    movteq r0, #0x0098          @ s==1: (152 << 16) | 150 = 0x00980096 (2.000x HLG)
    movweq r1, #0x0096
    movteq r1, #0x003c          @ s==1: (60 << 16) | 150 = 0x003c0096
    cmp r2, #3
    movweq r0, #0x00fc
    movteq r0, #0x00ff          @ s==3: (255 << 16) | 252 = 0x00ff00fc (3.359x max signed 9-bit s9!)
    movweq r1, #0x00fc
    movteq r1, #0x0065          @ s==3: (101 << 16) | 252 = 0x006500fc
    mov r3, #0x2000
    movt r3, #0x2080
    movw r4, #0x01ff
    movt r4, #0x01ff            @ active [24:16] | [8:0] mask; preserve [31:25], [15:9]
    ldr r2, [r3, #0x0c]
    ldr r5, [r3, #0x10]
    and ip, r2, r4
    cmp ip, r0
    andeq ip, r5, r4
    cmpeq ip, r1
    beq 1f
    bic r2, r2, r4
    orr r2, r2, r0
    str r2, [r3, #0x0c]
    bic r5, r5, r4
    orr r5, r5, r1
    str r5, [r3, #0x10]
1:
    pop {r4, r5}
    bx lr

three_aic_init_ioctl:           @ hooked at 0x802bd1dc (CIQ_3AIC init cmd 2 -> 0x80497adc)
    push {r4, lr}
    bl 0x80498840
    movs r4, r0
    bne 1f
    bl af_log_shift
    mov r0, r2
    bl three_aic_apply_for_s
1:
    mov r0, r4
    pop {r4, pc}

paf_compute_zc:                 @ r0=base_zc0 (82), r1=base_zc1 (16), r2=s (0, 1, 3)
    cmp r2, #0
    bxeq lr                     @ s==0 (Original/Still): exact caller [zc0, zc1] ([82, 16])
    cmp r2, #1
    lsreq r0, r0, #1            @ s==1 (HLG): [41, 8] -- 100% UNCHANGED!
    lsreq r1, r1, #1
    beq 1f
    add r0, r0, r0, lsl #1      @ s==3: shot-noise-safe (base * 3 + 4) >> 3 (~sqrt(1/8) = 0.354x, 3-sigma > 1.98 DN)
    add r0, r0, #4
    lsr r0, r0, #3              @ 82 -> 31, 100 -> 38
    add r1, r1, r1, lsl #1
    add r1, r1, #4
    lsr r1, r1, #3              @ 16 -> 6, 20 -> 8 (floored to 1 below)
1:
    cmp r0, #0
    moveq r0, #1
    cmp r1, #0
    moveq r1, #1
    bx lr

paf_zc_subcmd:                  @ hooked at 0x804923c0 (PAF subcmd 0x21); PAF Shading 100% stock!
    push {r4, r5, r6, lr}
    ldr r4, [r0]
    ldr r5, [r0, #4]
    ubfx r4, r4, #0, #10
    ubfx r5, r5, #0, #10
    orr r6, r4, r5, lsl #16
    orr r6, r6, #0x80000000     @ bit 31 = recorded valid caller base Zc
    movw r3, #0x0ff8
    movt r3, #0x8001
    str r6, [r3]                @ 0x80010ff8 = paf_base_zc (private RWX cave tail; zero dlmalloc collision!)
    bl af_log_shift
    mov r0, r4
    mov r1, r5
    bl paf_compute_zc
    mov r3, #0x7000
    movt r3, #0x2080
    ldr r2, [r3, #0x9c]
    bfi r2, r0, #0, #10
    str r2, [r3, #0x9c]
    ldr r2, [r3, #0xa0]
    bfi r2, r1, #0, #10
    str r2, [r3, #0xa0]
    pop {r4, r5, r6, pc}

af_hw_live_sync:                @ hardware-verified self-healing sync; ZERO MMIO writes in steady state!
    push {r4-r7, lr}
    sub sp, sp, #4              @ 24B -> strict 8-byte AAPCS aligned
    bl af_log_shift             @ r2 = s (0, 1, 3)
    mov r7, r2
    movw r4, #0x0ff8
    movt r4, #0x8001

    @ 1. Verify/heal 3AIC (0x2080200c/10) whenever [0x81dba814]&1 != 0 and 0x20802000[28] != 0
    movw r3, #0xa814
    movt r3, #0x81db
    ldr r3, [r3]
    tst r3, #1                  @ pure RAM guard: PP_3A / PP_Core clocked & enabled?
    beq 2f
    mov r3, #0x2000
    movt r3, #0x2080
    ldr r5, [r3]
    tst r5, #0x10000000         @ 3AIC enabled (0x20802000[28])?
    beq 2f
    mov r0, r7
    bl three_aic_apply_for_s    @ compares 0x2080200c/10 &0x01ff01ff against target; skips str when matched!
2:
    @ 2. Verify/heal PAF Zc (0x2080709c/a0) whenever [0x81dba7f0]&1 != 0 (PP_PAF clocked)
    movw r3, #0xa7f0
    movt r3, #0x81db
    ldr r3, [r3]
    tst r3, #1
    beq 9f
    ldr r5, [r4]                @ 0x80010ff8 = paf_base_zc
    tst r5, #0x80000000
    moveq r0, #82
    moveq r1, #16
    ubfxne r0, r5, #0, #10
    ubfxne r1, r5, #16, #10
    mov r2, r7
    bl paf_compute_zc
    mov r3, #0x7000
    movt r3, #0x2080
    ldr ip, [r3, #0x9c]
    ubfx r2, ip, #0, #10
    cmp r2, r0
    bfine ip, r0, #0, #10
    strne ip, [r3, #0x9c]       @ writes ONLY on mismatch (0 MMIO writes in steady state)!
    ldr ip, [r3, #0xa0]
    ubfx r2, ip, #0, #10
    cmp r2, r1
    bfine ip, r1, #0, #10
    strne ip, [r3, #0xa0]       @ writes ONLY on mismatch (0 MMIO writes in steady state)!
9:
    add sp, sp, #4
    pop {r4-r7, pc}

caf_tile_sync_and_comp:         @ called by caf_record_tile: syncs 3AIC & PAF Zc on tile (0,0) (30 Hz)
    push {r3, lr}               @ 8B -> strict 8-byte AAPCS aligned!
    ldr r1, [r4, #4]            @ tile col (0..6)
    ldr r2, [r4, #8]            @ tile row (0..4)
    orrs r1, r1, r2
    bleq af_hw_live_sync        @ col == 0 && row == 0 -> Frame-0 self-heal (0 MMIO writes in steady state)
    pop {r3, lr}
    b caf_record_compensate

iq76_commit_sync:               @ hooked via bl at 0x800cc548 (Record Start) & 0x800cc280 (Record Stop)
    push {r4, r5, r6, lr}       @ 16B -> strict 8-byte AAPCS aligned!
    push {r0-r3}                @ 16B -> preserve caller args (iq_handle, 0x76, val) for 0x80095584!
    bl af_log_shift             @ r2 = s_before (0, 1, or 3)
    mov r5, r2
    pop {r0-r3}
    mov r6, r2                  @ r6 = val (0 on Record Stop, 1 on Record Start)
    movw ip, #0x0fff
    movt ip, #0x8001
    strb r2, [ip]               @ 0x80010fff = movie_rec_active (1 on Start, 0 on Stop; r0-r3 intact!)
    bl 0x80095584               @ commit IQ[0x76] = 1 (Start) or 0 (Stop) first!
    mov r4, r0
    bl 0x802ae51c               @ reset [+0xd2c]=0, [+0xd30]=now, [+0xd34]=2000 ms!
    bl af_log_shift             @ r2 = s_after (0, 1, or 3)
    cmp r2, r5                  @ clear locked_IIR1 & caf_peak_locked when (s_before != s_after) || (val == 0 && s_after == 3)
    bne 0f
    cmp r6, #0
    cmpeq r2, #3
    bne 1f
0:
    movw r3, #0x0ff4
    movt r3, #0x8001
    mov r2, #0
    str r2, [r3]                @ clear locked_IIR1 (0x80010ff4 = 0)
    strb r2, [r3, #10]          @ clear caf_peak_locked (0x80010ffe = 0); NEVER touch dlmalloc heap!
1:
    bl af_hw_live_sync
    mov r0, r4
    pop {r4, r5, r6, pc}

rfsm_init_tail:                 @ hooked via b at 0x8036c134 (RFSM::Initialize tail -> 0x80366cf4; SP % 8 == 0)
    push {r4, r5, r6, lr}       @ 16B -> strict 8-byte AAPCS aligned!
    mov r4, r0
    bl 0x802ae51c               @ reset [+0xd2c]=0, [+0xd30]=now, [+0xd34]=2000 ms!
    bl af_hw_live_sync
    mov r5, #0
    mov r6, #0
    bl af_log_shift             @ r2 = s (0, 1, or 3)
    cmp r2, #0
    beq 1f
    movw r3, #0x0ff4
    movt r3, #0x8001
    ldrb r5, [r3, #10]          @ r5 = caf_peak_locked on entry
    cmp r5, #1
    ldreq r6, [r3]              @ r6 = saved locked_IIR1 when pre-focused sharp!
1:
    mov r0, r4
    bl 0x80366cf4               @ TransitionToProIDSPafInitial (clears 0x80010ff4/0ffe on direct scan aborts)
    cmp r5, #1
    bne 2f
    movw r3, #0x0ff4
    movt r3, #0x8001
    str r6, [r3]                @ restore pre-focused locked_IIR1 across RFSM::Initialize!
    strb r5, [r3, #10]          @ restore caf_peak_locked = 1!
2:
    pop {r4, r5, r6, pc}

rfsm_enter_paf_initial:         @ hooked at 0x80366cf4 (RFSM::TransitionToProIDSPafInitial)
    movw r3, #0x0ff4
    movt r3, #0x8001
    mov r2, #0
    str r2, [r3]                @ clear locked_IIR1 (0x80010ff4 = 0)
    strb r2, [r3, #10]          @ clear caf_peak_locked (0x80010ffe = 0)
    push {r4-fp, lr}
    b 0x80366cf8

ng_drive_focus_entry:           @ hooked at 0x80369514 (NgDriveFocus)
    movw r3, #0x0ff4
    movt r3, #0x8001
    mov r2, #0
    str r2, [r3]                @ clear locked_IIR1 (0x80010ff4 = 0)
    strb r2, [r3, #10]          @ clear caf_peak_locked (0x80010ffe = 0)
    push {r4-r8, lr}
    b 0x80369518

mark_caf_peak_locked:           @ preserves r0-r4 (clobbers ip/CPSR); snapshots cur_IIR1 -> 0x80010ff4 (s==1,3) & sets 0x80010ffe = 1
    push {r0-r4, lr}            @ 24B -> strict 8-byte AAPCS aligned!
    movw r4, #0x0ff4
    movt r4, #0x8001
    bl af_log_shift
    mov r0, #0
    cmp r2, #0
    beq 1f                      @ s==0 (Original/Still): 0 calls to 802f5664/802fa180 (100.0% frozen!)
    bl 0x802f5664               @ r0 = CAF eval singleton
    bl 0x802fa180               @ r0 = cur_IIR1 (>= 1)
1:
    str r0, [r4]                @ 0x80010ff4 = locked_IIR1 (for BOTH s==1 HLG & s==3 S-Log2/3!)
    mov r2, #1
    strb r2, [r4, #10]          @ 0x80010ffe = caf_peak_locked = 1
    pop {r0-r4, pc}

caf_peak_lock_608:              @ hooked at 0x8036701c (after mov r0,r4 + pop {r4-r6,lr}: r0=RFSM*, r1, lr live, SP % 8 == 0!)
    push {r0-r4, lr}            @ 24B -> strict 8-byte AAPCS aligned!
    mov r4, r0                  @ r4 = RFSM* (captured from entry r0!)
    bl af_log_shift             @ r2 = s (0, 1, 3)
    cmp r2, #3
    beq 1f
    bl mark_caf_peak_locked     @ s==0 & s==1: 100.0% identical to V12!
    b 2f
1:
    ldr r3, [r4, #0x3c]         @ s==3: require [RFSM + 0x3c] == 0x0130 (confirmed lock, NOT 0x0121 PAF abort)!
    movw r2, #0x0130
    cmp r3, r2
    bne 2f
    bl 0x802f5664               @ r0 = CAF eval singleton
    bl 0x802fa180               @ r0 = cur_IIR1
    movw r3, #0x0ff4
    movt r3, #0x8001
    cmp r0, #300                @ V16: require cur_IIR1 >= 300 (consistent with paf_ng_handoff)!
    movlo r0, #0
    movlo r2, #0
    movhs r2, #1
    str r0, [r3]                @ 0x80010ff4 = locked_IIR1 = cur_IIR1 (>=300) or 0 (<300)
    strb r2, [r3, #10]          @ 0x80010ffe = caf_peak_locked = 1 (>=300) or 0 (<300)
2:
    pop {r0-r4, lr}
    b 0x8033ecb4

cf4_then_mark_locked:           @ hooked at 0x8036a28c (b), 0x8036b2ac (bl), & 0x8036bbf0 (bl)
    push {r2, lr}               @ 8B -> strict 8-byte AAPCS aligned!
    bl 0x80366cf4               @ clears 0x80010ff4 = 0 and 0x80010ffe = 0
    push {r0, r1}               @ +8B = 16B -> strict 8-byte AAPCS aligned; preserve r0 return!
    bl af_log_shift             @ r2 = s (0, 1, 3)
    cmp r2, #3
    pop {r0, r1}
    blne mark_caf_peak_locked   @ s==0 & s==1: 100.0% frozen! s==3: abort to 0x000b stays unlocked (0, 0)!
    pop {r2, pc}

check_stable_exit:              @ hooked at 0x803419c0 (unified checkSubjectStable exit)
    movs r0, sl
    beq 1f
    movw r3, #0x0ff4
    movt r3, #0x8001
    mov r2, #0
    str r2, [r3]                @ sl != 0 -> clear locked_IIR1 (0x80010ff4 = 0)
    strb r2, [r3, #10]          @ sl != 0 -> clear caf_peak_locked (0x80010ffe = 0)
1:
    b 0x803419c4

paf_ng_handoff:                 @ hooked at 0x80341f64 (stock bls 0x80341a70; r0=elapsed_ms, r2=2999, r6=0x81b27858)
    cmp r0, #0x12c              @ <= 300 ms (~9 frames): fast 2-insn exit for ALL modes (s=0, 1, 3)
    bls 0x80341a70
    push {r0-r5, ip, lr}        @ 32B -> strict 8-byte AAPCS aligned!
    bl af_log_shift             @ r2 = 0 (Original/Still), 1 (HLG), 3 (S-Log2/3)
    cmp r2, #0
    bne 1f
    pop {r0-r5, ip, lr}         @ s==0: 100.0% stock 2999 ms compare
    cmp r0, r2
    bls 0x80341a70
    b 0x80341f68
1:
    mov r5, r2                  @ r5 = s (1 or 3)
    cmp r5, #1                  @ s==1 (HLG): preserve <= 600 ms (0x258) window!
    cmpeq r0, #0x258
    bls 5f                      @ when r5==3, cmp r5,#1 sets C=1,Z=0 (HI), so bls is FALSE -> 300ms handoff!
    movw r4, #0x0ff4
    movt r4, #0x8001
    ldrb r1, [r4, #10]          @ r1 = caf_peak_locked (0x80010ffe)
    cmp r1, #0
    beq 2f                      @ unlocked & (> 300 ms for s==3, > 600 ms for s==1) -> fast CAF RoughScan handoff!
    bl 0x802f5664               @ r0 = CAF eval singleton
    bl 0x802fa180               @ r0 = cur_IIR1 (already 8x/2x normalized!)
    cmp r5, #3
    moveq r2, #300              @ s==3 (S-Log2/3): require cur_IIR1 >= 300 (0x12c)!
    movne r2, #150              @ s==1 (HLG):      require cur_IIR1 >= 150 (0x096)!
    cmp r0, r2
    blo 3f
    ldr r1, [r4]                @ r1 = locked_IIR1 (0x80010ff4)
    cmp r1, #0                  @ when nonzero, require cur_IIR1 in [62.5%..150%] of locked_IIR1 (s==1 & s==3)!
    beq 6f
    mov r2, #5
    umull r5, ip, r1, r2        @ (ip:r5) = 5 * locked_IIR1 (64-bit overflow-proof)
    lsl r2, r0, #3              @ (r3:r2) = 8 * cur_IIR1
    lsr r3, r0, #29
    subs r2, r2, r5
    sbcs r3, r3, ip
    blo 3f                      @ 8 * cur_IIR1 < 5 * locked_IIR1 (< 62.5%) -> clear lock & RESTART!
    mov r2, #3
    umull r5, ip, r1, r2        @ (ip:r5) = 3 * locked_IIR1 (64-bit overflow-proof)
    lsl r2, r0, #1              @ (r3:r2) = 2 * cur_IIR1
    lsr r3, r0, #31
    subs r5, r5, r2
    sbcs ip, ip, r3
    blo 3f                      @ 3 * locked_IIR1 < 2 * cur_IIR1 (> 150%) -> clear lock & RESTART!
6:
    pop {r0-r5, ip, lr}
    mov r3, #0
    str r3, [r6, #0xb08]        @ reset NG timer -> hold focus via native CAF+Lv monitor!
    b 0x80341a70
5:
    pop {r0-r5, ip, lr}
    b 0x80341a70
3:
    mov r1, #0
    str r1, [r4]                @ clear locked_IIR1 (0x80010ff4 = 0)
    strb r1, [r4, #10]          @ clear caf_peak_locked (0x80010ffe = 0)
2:
    pop {r0-r5, ip, lr}
    b 0x80341f68

movie_p_av_quantize:            @ hooked via bl at 0x802e504c (Av_1) & 0x802e5068 (Av_2); ae_mode==15 guaranteed!
    push {r0, r1, r2, r3, ip, lr} @ 24B -> strict 8-byte AAPCS aligned!
    bl 0x8038a5e0               @ r0 = bounded IQ Gamma (0..5), matching sv_floor(ae=15) 100%!
    mov r2, #0
    sub r0, r0, #3
    cmp r0, #2
    movlo r2, #0x300            @ S-Log2 (3) / S-Log3 (4): -3.0 EV logical Sv shift
    moveq r2, #0x100            @ HLG (5):                 -1.0 EV logical Sv shift
    ldr r1, [sp, #4]            @ caller r1 (Av_target_Q8)
    sub r1, r1, r2
    str r1, [sp, #4]
    pop {r0, r1, r2, r3, ip, lr}
    b 0x802dfe7c                @ tail-call stock quantize_Av(owner, Av_target_Q8, sl)

af_get_physical_iso_20007:      @ hooked via bl at 9 Movie AF exposure-domain AF_Get(0x20007) sites (all caller SP % 8 == 0)
    push {r4, lr}               @ 8B -> strict 8-byte AAPCS aligned!
    bl 0x80335c54               @ r0 = logical ISO
    mov r4, r0
    push {r1-r3, ip}            @ +16B = 24B -> strict 8-byte AAPCS aligned!
    bl af_log_shift
    cmp r2, #3
    pop {r1-r3, ip}
    mov r0, r4
    popne {r4, pc}              @ s==0 & s==1: 100.0% stock logical ISO!
    lsr r0, r0, #3              @ s==3: physical sensor ISO = logical ISO >> 3 (800..6400 -> 100..800)
    cmp r0, #100
    movlo r0, #100
    pop {r4, pc}

caf_set_coring_sync:            @ hooked via b at 0x802bef90 (displaces `b 0x80498840`)
    push {r0-r3, ip, lr}        @ 24B -> strict 8-byte AAPCS aligned!
    bl af_hw_live_sync
    pop {r0-r3, ip, lr}
    b 0x80498840

hpf_coring_calc_s3:             @ hooked via bl at 0x803384f4 (AF Init) & 0x80338778 (Movie AF); SP % 8 == 0!
    push {r0-r3, ip, lr}        @ 24B -> strict 8-byte AAPCS aligned! preserves r0-r3, r4..fp, lr!
    bl af_log_shift             @ r2 = 0 (Original/Still), 1 (HLG), 3 (S-Log2/3)
    cmp r2, #3
    pop {r0-r3, ip, lr}
    bne 0x80337bb0              @ s==0 & s==1: 100.0% bit-identical tail-call to stock 0x80337bb0!
    lsr r1, r1, #3              @ s==3: physical sensor ISO = r1 >> 3 (viso 800..6400 -> 100..800)
    cmp r1, #100
    movlo r1, #100              @ max(100, r1 >> 3): keeps 0x50002=0 Normal AF across viso 800..4800!
    mov r4, r1                  @ feed physical sensor ISO into subsequent AF_SetCoring (0x803794c0) too!
    b 0x80337bb0

af_set_coring_underflow:        @ hooked via bmi at 0x803b64b4 (displaces `movmi r4, r0`; SP % 8 == 0!)
    push {r0-r3, ip, lr}        @ 24B -> strict 8-byte AAPCS aligned! preserves r0, r5, r8!
    bl af_log_shift
    cmp r2, #3
    pop {r0-r3, ip, lr}
    moveq r4, #6                @ s==3: clamp negative (r0 - r5 < 0) smoothly to floor 6!
    movne r4, r0                @ s==0 & s==1: exact stock `movmi r4, r0`!
    b 0x803b64c4

obs_paf120_arrival_s3:      @ hooked via b at 0x8036a5b4 (0x0120 motor arrived, r0=RFSM*, SP % 8 == 0!)
    push {r0-r4, lr}        @ 24B -> strict 8-byte AAPCS aligned!
    mov r4, r0
    bl af_log_shift         @ r2 = s (0, 1, 3)
    cmp r2, #3
    bne 2f                  @ s==0 & s==1: 0 calls, 0 RAM writes (100.0% stock!)
    ldr r1, [r4, #0x0c]     @ subs*
    cmp r1, #0
    beq 1f
    ldr r1, [r1, #0x18]     @ MoviePafDrive*
    cmp r1, #0
    beq 1f
    ldr r1, [r1, #0xc0]     @ MoviePafDrive current frame ModeF (0=NG, 1/2=valid PAF)
    cmp r1, #0
    beq 1f
    bl 0x802f5664           @ r0 = CAF eval singleton
    bl 0x802fa180           @ r0 = cur_IIR1
    cmp r0, #300            @ V16: require cur_IIR1 >= 300!
    blo 1f
    movw r3, #0x0ff4
    movt r3, #0x8001
    str r0, [r3]            @ 0x80010ff4 = locked_IIR1 = cur_IIR1
    mov r2, #1
    strb r2, [r3, #10]      @ 0x80010ffe = caf_peak_locked = 1
    b 2f
1:
    movw r3, #0x0ff4
    movt r3, #0x8001
    mov r2, #0
    str r2, [r3]            @ clear stale locked_IIR1 = 0 on ModeF==0 or cur_IIR1 < 300!
    strb r2, [r3, #10]      @ clear stale caf_peak_locked = 0!
2:
    pop {r0-r4, lr}
    b 0x803697d4            @ tail-call stock processObservation_Start(r0)!

obs_confirmed_arrival_s3:   @ hooked via b at 0x8036a4d0 (0x0121 4-sample converged),
                            @ and via bl at 0x8036a9d4 (Track110 eval r0==6), 0x8036a9e8 (Track110 eval r0==5), & 0x8036ab80 (Track110 outer r0==6); r0=RFSM*, SP % 8 == 0!
    push {r0-r4, lr}        @ 24B -> strict 8-byte AAPCS aligned!
    bl af_log_shift         @ r2 = s (0, 1, 3)
    cmp r2, #3
    bne 1f                  @ s==0 & s==1: 0 calls to 0x802f5664/0x802fa180, 0 RAM writes (100.0% stock!)
    bl 0x802f5664           @ r0 = CAF eval singleton
    bl 0x802fa180           @ r0 = cur_IIR1
    movw r3, #0x0ff4
    movt r3, #0x8001
    cmp r0, #300            @ V16: require cur_IIR1 >= 300 (consistent with paf_ng_handoff); clear stale lock if < 300!
    movlo r0, #0
    movlo r2, #0
    movhs r2, #1
    str r0, [r3]            @ 0x80010ff4 = locked_IIR1 = cur_IIR1 (>=300) or 0 (<300)
    strb r2, [r3, #10]      @ 0x80010ffe = caf_peak_locked = 1 (>=300) or 0 (<300)
1:
    pop {r0-r4, lr}
    b 0x803697d4            @ tail-call stock processObservation_Start(r0)!

helpers_end:
.if helpers_end - movie_active > 0x3008
    .error "Direct helpers exceed the stock zero run before private cave state 80010ff0"
.endif
