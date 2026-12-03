.syntax unified
.arm
.text
.global slog_coring_fix, slog_caf_rec_fix, slog_paf_floor_cmp
.global slog_climb_fail_hook, slog_peakcheck_recovery_hook, slog_caf_fix_end

@ Entered from 0x8000b238 (replacing `b 0x803b64b0` at end of diag_coring_hook).
@ Input:
@   r0 = native C1 from 0x803b5d1c(phys_iso = clamp(display_iso >> 3, 100, 6400))
@   r5 = dynamic dark offset from SetCoring caller (0..90 from 0x803682a0 when
@        display AF_ISO > 5619 && Ylevel <= 400000; 0 otherwise).
@ Output:
@   In Movie S-Log2/3 (r2 == 3), branches to 0x803b64cc with r4 = C1=C2 and r6 = C3:
@     Display ISO <= 6400 (phys_C1 <= 43) AND ultra-dark (r5 >= 68, Ylevel <= ~128k):
@       C1=C2 base = max((phys_C1 + 1) >> 1, 22) (20 after proportional dark offset)
@       C3         = 48 (R16's measured deep-shadow bank)
@     Medium/bright (r5 < 68) OR Display ISO > 6400 (phys_C1 > 43):
@       C1=C2 base = C3 = max(phys_C1, 22) (1x physical ISO coring; >=22 floor at low ISO)
@     r5 = rounded native dark offset * C1_base / 1024.
@   In Original / HLG / Still: exact stock r0 and r5 preserved at 0x803b64b0.
slog_coring_fix:
    push {r1-r4, ip, lr}
    mrs r4, cpsr
    push {r0, r4}

    bl 0x8000ddec                  @ r2 == 3 iff Movie standby/rec & S-Log2/3
    mov r3, r2
    push {r3, r5}
    bl 0x802a0d9c                  @ singleton -> [r0, #0x14] = CIQ_CafIF_D5*
    pop {r3, r5}
    cmp r0, #0
    ldrne r0, [r0, #0x14]
    cmpne r0, #0
    beq .Lknee_checked

    ldr r1, [r0, #0x798]           @ cached Knee S0 (1023 iff SLOG_KNEE active)
    movw r2, #1023
    cmp r3, #3
    bne .Lcheck_restore_knee
    cmp r1, r2
    beq .Lknee_checked
    mov r1, #0
    push {r5}
    sub sp, sp, #4
    bl 0x803b5bb8                  @ sync SLOG_KNEE when entering PASM Movie REC
    add sp, sp, #4
    pop {r5}
    mov r3, #3
    b .Lknee_checked

.Lcheck_restore_knee:
    cmp r1, r2
    bne .Lknee_checked
    mov r1, #0
    push {r5}
    sub sp, sp, #4
    bl 0x803b5bb8                  @ restore stock Knee on warm exit from S-Log
    add sp, sp, #4
    pop {r5}
    mov r3, #0

.Lknee_checked:
    pop {r0, r4}                   @ r0 = phys_C1, r4 = saved CPSR
    cmp r3, #3
    beq .Lslog_coring
    msr cpsr_f, r4
    pop {r1-r4, ip, lr}
    b 0x803b64b0

.Lslog_coring:
    msr cpsr_f, r4                 @ restore CPSR_f before clobbering r4
    pop {r1-r4, ip, lr}            @ r0 = phys_C1, r5 = dark_offset; r2-r4/r6/ip scratch
    cmp r0, #43
    bhi .Lhigh_iso_coring
    cmp r5, #68                    @ ultra-dark only (Ylevel <= ~128k at AF_ISO > 5619)
    blo .Lmed_iso_coring
    mov r6, #48
    cmp r0, #1
    bls .Lscale_offset
    add r0, r0, #1
    lsr r0, r0, #1                 @ ultra-dark <=6400: 1/2 of physical-ISO coring
    cmp r0, #22
    movlo r0, #22                  @ low-ISO floor 22
    b .Lscale_offset
.Lmed_iso_coring:
    cmp r0, #22
    movlo r0, #22                  @ keep >=22 floor at ISO 800..3200; 43 at ISO 6400 medium/bright
.Lhigh_iso_coring:
    mov r6, r0                     @ 1x native physical-ISO coring (C1=C2=C3=r0)

.Lscale_offset:
    cmp r5, #0
    ble .Lset_slog_coring
    cmp r5, #90
    movgt r5, #90
    mul r5, r5, r0
    add r5, r5, #512
    lsr r5, r5, #10

.Lset_slog_coring:
    subs r4, r0, r5
    movmi r4, r0
    bmi 0x803b64cc
    cmp r4, #1024
    movge r4, r0
    b 0x803b64cc

@ Entered from 0x8000b23c (diag_caf_rec_hook, reached only when 0x8000ddec r2 == 3).
@ Stack has {r5, r6, r7, r8, r9, lr} from caf_record_compensate; r4 = caf_record*.
slog_caf_rec_fix:
    @ +0x0c (Ylevel), +0x10, +0x14: 16x (<<4), clamped safely at 0x1fffffff
    mov r5, #0x0c
.Lrec_x16_loop:
    ldr r0, [r4, r5]
    lsrs r6, r0, #25               @ r0 >= 0x02000000 -> clamp 0x1fffffff
    mvnne r0, #0xe0000000
    lsleq r0, r0, #4
    str r0, [r4, r5]
    add r5, r5, #4
    cmp r5, #0x18
    blo .Lrec_x16_loop

    @ +0x18 (aux FIR), +0x1c (single-ROI), +0x20 (FIR3), +0x28 (IIR1), +0x2c (IIR2):
    @ 12x ((x * 3) << 2), clamped at 0x01ffffff (max input before clamp: 0x002aaaaa).
    movw r7, #0xaaaa
    movt r7, #0x002a               @ 0x002aaaaa * 12 = 0x01fffff8 <= 0x01ffffff
    mov r5, #0x18
.Lrec_x12_iir_loop:
    cmp r5, #0x24
    beq .Lrec_x12_iir_next
    ldr r0, [r4, r5]
    cmp r0, r7
    mvnhi r0, #0xfe000000          @ 0x01ffffff
    bls .Lrec_x12_mul
    b .Lrec_x12_store
.Lrec_x12_mul:
    add r0, r0, r0, lsl #1         @ r0 * 3
    lsl r0, r0, #2                 @ r0 * 12
.Lrec_x12_store:
    str r0, [r4, r5]
.Lrec_x12_iir_next:
    add r5, r5, #4
    cmp r5, #0x30
    blo .Lrec_x12_iir_loop

    @ +0x24: Ymax[29:14] & Ymin[13:0] -> 16x (<<4), clamped at 4095
    ldr r8, [r4, #0x24]
    movw r6, #0xfff
    ubfx r0, r8, #14, #16
    lsl r0, r0, #4
    cmp r0, r6
    movhi r0, r6
    bfi r8, r0, #14, #16
    ubfx r0, r8, #0, #14
    lsl r0, r0, #4
    cmp r0, r6
    movhi r0, r6
    bfi r8, r0, #0, #14
    str r8, [r4, #0x24]

    pop {r5, r6, r7, r8, r9, pc}

@ Entered from 0x8000f4b8 (replacing `cmp r0, r8` right before `b 0x80316610`).
@ Preserves r8 == 999 (0x3e7) ALWAYS so rejected sub-banks write the genuine >998 invalid
@ sentinel into ratio_sub/ratio_main, while applying S-Log sub-bank contrast floor = 400!
slog_paf_floor_cmp:
    push {r0-r3, ip, lr}
    bl   0x8000ddec
    cmp  r2, #3
    pop  {r0-r3, ip, lr}
    movweq ip, #400
    movwne ip, #999
    cmp  r0, ip
    b    0x80316610

@ Entered via `bl` from 0x8036a9c8 (Climb fail rc=3/4, replacing `blx r3`).
@ When Movie S-Log2/3 (`r2 == 3`) and rc == 4 (no peak after 4 drives), launches full
@ PeakCheck sweep (`0x8036b2bc(r5)`) instead of looping Initialize -> RoughScan -> Climb.
slog_climb_fail_hook:
    push {r0-r3, ip, lr}
    bl   0x8000ddec
    cmp  r2, #3
    pop  {r0-r3, ip, lr}
    bne  .Lclimb_fail_stock
    cmp  r4, #4
    beq  .Lclimb_fail_peakcheck
.Lclimb_fail_stock:
    bx   r3
.Lclimb_fail_peakcheck:
    mov  r2, #0
    strb r2, [r5, #116]
    b    0x8036b2bc

@ PeakCheck::Run has already tried the native decision. rc=19 uses property
@ 0x60026 to return to a candidate, then enters native 0x10f confirmation.
slog_peakcheck_recovery_hook:
    cmp   r0, #0
    cmpne r0, #4
    cmpne r0, #5
    cmpne r0, #10
    cmpne r0, #15
    bne   .Lpk_store
    push  {r4-r6, lr}
    mov   r5, r0
    bl    0x8000ddec
    cmp   r2, #3
    bne   .Lpk_restore
    ldr   r0, [r4, #0xe8]         @ native phase classification
    cmp   r0, #2
    beq   .Lpk_restore
    ldr   r6, =0x81b27858
    ldr   r0, [r6, #0xc94]
    cmp   r0, #3
    ldreq r0, [r6, #0x60]         @ three central CAF windows, standard AF
    cmpeq r0, #1
    ldreq r0, [r6, #0x64]
    cmpeq r0, #0
    bne   .Lpk_restore
    ldr   r0, [r4, #8]
    movw  r1, #0x62
    movt  r1, #6
    bl    0x80335c54
    cmp   r0, #0                  @ leave alternate ROI selection to native AF
    bne   .Lpk_restore
    ldr   r0, [r4, #0x0c]
    ldr   r1, =0x81caa440
    cmp   r0, r1
    bne   .Lpk_restore
    ldr   r1, [r4, #0xd4]         @ frames processed since PeakCheck entry
    ldr   r2, [r6, #0xc64]
    ldr   r3, [r6, #0xc70]
    bl    slog_recover_peak_r19
    cmp   r0, #0
    beq   .Lpk_restore
    mov   r2, r0
    ldr   r0, [r4, #8]
    movw  r1, #0x26
    movt  r1, #6
    bl    0x80335a48
    cmp   r0, #1                  @ native property setter accepted the target
    moveq r5, #19
.Lpk_restore:
    mov   r0, r5
    pop   {r4-r6, lr}
.Lpk_store:
    strb  r0, [r4, #0x38]
    b     0x803bd99c

.ltorg
slog_caf_fix_end:

.section .ext.peak, "ax", %progbits
.balign 4
.global slog_paf_apply_table, slog_paf_kfd_hook, slog_paf_cval_floor_hook
.global slog_roughscan_wobble_hook, slog_obs_ymax_spike_hook
@ Called by both the native PP_PAF initialization return and live AF sync.
@ Change only recognized words so unrelated sensor-mode overrides survive.
slog_paf_apply_table:
    cmp   r7, #3
    mov   r5, #4                   @ word offset of stock column
    bne   .Lpaf_table
    mov   r5, #8                   @ conservative R18 1/24x bank
    ldr   r0, =0x81b27858
    ldr   r1, [r0, #0xf0]         @ central CAF Y level sanity bound
    cmp   r1, #0x20000000
    bcs   .Lpaf_table
    ldr   r1, [r0, #0xc94]
    cmp   r1, #3
    ldreq r1, [r0, #0x60]
    cmpeq r1, #1
    ldreq r1, [r0, #0x64]
    cmpeq r1, #0
    bne   .Lpaf_table
    ldr   r0, =0x81ca8d08
    ldrb  r1, [r0]
    tst   r1, #1
    beq   .Lpaf_table
    push  {r4, lr}
    add   r0, r0, #8             @ initialized AF_Cfg singleton
    movw  r1, #7
    movt  r1, #2
    bl    0x80335c54
    cmp   r0, #800
    blo   .Lpaf_iso_done
    cmp   r0, #1600
    movls r5, #12
.Lpaf_iso_done:
    pop   {r4, lr}
.Lpaf_table:
    ldr   r3, =0x20805000
    adr   r4, .Lpaf_r20_values
    adr   r6, .Lpaf_r20_end
.Lpaf_entry:
    ldr   r0, [r4]
    ldr   ip, [r3, r0]
    ldr   r1, [r4, r5]
    cmp   ip, r1
    beq   .Lpaf_next
    ldr   r2, [r4, #4]
    cmp   ip, r2
    ldrne r2, [r4, #8]
    cmpne ip, r2
    ldrne r2, [r4, #12]
    cmpne ip, r2
    streq r1, [r3, r0]
.Lpaf_next:
    add   r4, r4, #16
    cmp   r4, r6
    blo   .Lpaf_entry
    bx    lr

.balign 4
.Lpaf_r20_values:
    @ Offset, stock, R18 1/24x S-Log, symmetric 1/64x low-ISO (800..1600) S-Log
    .word 0x114, 0x0064000a, 0x00040002, 0x00020001
    .word 0x12c, 0x0050012c, 0x0004000c, 0x00010005
    .word 0x130, 0x03200800, 0x00200055, 0x000d0020
    .word 0x13c, 0x03e80064, 0x002a0004, 0x00100002
    .word 0x14c, 0x00460001, 0x00030001, 0x00010001
    .word 0x150, 0x02bc0001, 0x001d0001, 0x000b0001
    .word 0x160, 0x0032004b, 0x00020003, 0x00010001
    .word 0x164, 0x00000100, 0x0000000a, 0x00000004
.Lpaf_r20_end:

@ Replaces diag_paf_kfd_hook at 0x8000B6E4.
@ 1. Normalizes any prior S-Log 350/650 override back to stock 300 on entry (preserving stock 500).
@ 2. DMA1 (Dual-DMA 0x8031825c or Single-DMA1 +0x350!=1): Kfd ceiling 650 at ISO 800..1600, 350 at ISO > 1600.
@ 3. DMA0 (Dual-DMA 0x80318324 or Single-DMA0 +0x350==1): keeps Kfd <= 300 and ALWAYS rejects weak DMA0 (< 8192).
slog_paf_kfd_hook:
    push  {r0, r1, r2, r3, r5, lr}
    ldr   r0, [r4, #0x60]
    movw  r1, #650
    cmp   r0, r1
    movwne r1, #350
    cmpne r0, r1
    movweq r0, #300
    streq r0, [r4, #0x60]
    bl    0x8000ddec
    cmp   r2, #3
    bne   .Lkfd_accept
    ldr   r5, [sp, #0x34]
    ldr   r3, =0x80318324
    cmp   r5, r3
    beq   .Lkfd_dma0_dual
    ldr   r3, =0x8031825c
    cmp   r5, r3
    beq   .Lkfd_dma1_dual
    ldr   r3, [r4, #0x350]
    cmp   r3, #1
    beq   .Lkfd_dma0_single
    b     .Lkfd_dma1_cap
.Lkfd_dma1_dual:
    ldr   r0, [r4, #0x60]
    str   r0, [sp, #0x58]
    bl    0x8000b798
    str   r0, [sp, #0x5c]
.Lkfd_dma1_cap:
    movw  r5, #350
    ldr   r0, =0x81b27858
    ldr   r1, [r0, #0xc94]
    cmp   r1, #3
    ldreq r1, [r0, #0x60]
    cmpeq r1, #1
    ldreq r1, [r0, #0x64]
    cmpeq r1, #0
    bne   .Lkfd_apply_dma1
    ldr   r0, =0x81ca8d08
    ldrb  r1, [r0]
    tst   r1, #1
    beq   .Lkfd_apply_dma1
    add   r0, r0, #8
    movw  r1, #7
    movt  r1, #2
    bl    0x80335c54
    cmp   r0, #800
    blo   .Lkfd_apply_dma1
    cmp   r0, #1600
    movwls r5, #650
.Lkfd_apply_dma1:
    ldr   r0, [r4, #0x60]
    cmp   r0, r5
    strlt r5, [r4, #0x60]
    b     .Lkfd_accept
.Lkfd_dma0_single:
    bl    0x8000b798
    cmp   r0, #0x2000
    blt   .Lkfd_reject_dma0
    b     .Lkfd_accept
.Lkfd_dma0_dual:
    ldr   r0, [sp, #0x58]
    cmp   r0, #0
    movweq r0, #300
    ldr   r2, [r4, #0x60]
    cmp   r2, r0
    strgt r0, [r4, #0x60]
    bl    0x8000b798
    cmp   r0, #0x2000
    blt   .Lkfd_reject_dma0
    movw  r3, #0x41e
    ldrh  r2, [r4, r3]
    cmp   r2, #0
    beq   .Lkfd_accept
    ldr   r1, [sp, #0x5c]
    cmp   r0, r1, lsr #9
    bge   .Lkfd_accept
.Lkfd_reject_dma0:
    pop   {r0, r1, r2, r3, r5, lr}
    push  {r3, r4, r5, lr}
    b     0x8031658c
.Lkfd_accept:
    pop   {r0, r1, r2, r3, r5, lr}
    b     0x8031656c

@ Hooked via `bl` at 0x8035850C (replacing `bl 0x804d9718` copying CAF ROI eval -> PAF ROI eval).
@ Floors PAF `contrast_val` (+0x6d4) from 0 to 1 in Movie S-Log2/3 so 0x80350dc0 / 0x80351edc
@ never reject valid ModeF=1/2 phase locks via unsigned `0 >= 0`, while keeping CAF roi_iir1 (+0xe4) == 0.
slog_paf_cval_floor_hook:
    push  {r0, lr}
    bl    0x804d9718
    bl    0x8000ddec
    pop   {r0, lr}
    cmp   r2, #3
    bxne  lr
    ldr   r3, [r0]
    cmp   r3, #0
    moveq r3, #1
    streq r3, [r0]
    bx    lr

@ Hooked via `bl` at 0x8036B3F0 (replacing `bl 0x80367800` in Movie 0x010c RoughScan).
@ Skips useless 31/62-frame micro-wobble in Movie S-Log2/3 when center roi0_iir1 == 0
@ (defocused screen) or AF_Lv <= 63 (dark S-Log where 16x single-pixel Ymax noise > 300).
slog_roughscan_wobble_hook:
    push  {r4, lr}
    mov   r4, r0
    bl    0x8000ddec
    cmp   r2, #3
    bne   .Lwobble_stock
    ldr   r3, =0x81b27858
    ldr   r3, [r3, #0xe4]
    cmp   r3, #0
    beq   .Lwobble_skip
    ldr   r0, [r4, #8]
    cmp   r0, #0
    beq   .Lwobble_stock
    movw  r1, #2
    movt  r1, #2
    bl    0x80335c54
    cmp   r0, #63
    ble   .Lwobble_skip
.Lwobble_stock:
    mov   r0, r4
    pop   {r4, lr}
    b     0x80367800
.Lwobble_skip:
    mov   r0, #0
    pop   {r4, pc}

@ Hooked via `b` at 0x8036CB70 (replacing `cmp r7, r6` in Observation::SceneChanged 0x8036CA14).
@ Scales the factory 100-count YMAX-YMIN floor to match slog_caf_rec_fix's 16x (<<4) Ymax/Ymin domain
@ (1600 in bright S-Log, 2400 in dark Ylevel <= 131072 S-Log) across both ROI 1 and ROI 2 checks.
slog_obs_ymax_spike_hook:
    push  {r0-r3, ip, lr}
    bl    0x8000ddec
    cmp   r2, #3
    pop   {r0-r3, ip, lr}
    beq   .Lobs_slog
    cmp   r7, r6
    movgt sl, #1
    bgt   0x8036cbec
    b     0x8036cb7c
.Lobs_slog:
    ldr   ip, [r3, #0xf0]
    cmp   ip, #0x20000
    movwls ip, #2400
    movwhi ip, #1600
    mov   r2, r6
    cmp   r2, ip
    movlt r2, ip
    cmp   r7, r2
    movgt sl, #1
    bgt   0x8036cbec
    cmp   r9, #0
    movne r9, #0
    bne   0x8036cbec
    cmp   sl, #0
    bne   0x8036cbec
    mov   r6, ip
    movw  r2, #0x1230
    ldr   r5, [r3, r2]
    add   r2, r2, #0x118
    ldr   r2, [r3, r2]
    sub   r5, r5, r2
    ldr   r0, [r4, #8]
    movw  r1, #0x60
    movt  r1, #6
    bl    0x80335c54
    movw  r3, #0x6667
    movt  r3, #0x6666
    smull r2, r1, r3, r0
    asr   r2, r0, #31
    rsb   r1, r2, r1, asr #1
    cmp   r1, r6
    movlt r1, r6
    subs  r0, r0, r5
    rsblt r0, r0, #0
    cmp   r0, r1
    movgt sl, #1
    b     0x8036cbec

@ r4 is the native PeakCheck object. Preserve the existing single-pass
@ decision, then allow the two-pass fallback only for ISO 800..6400.
slog_recover_peak_r19:
    push  {r0-r3, r4, lr}
    bl    slog_recover_peak
    cmp   r0, #0
    bne   .Lpeak_done
    ldr   r1, [sp, #4]
    cmp   r1, #17
    blo   .Lpeak_done
    ldr   r0, [r4, #8]
    movw  r1, #7
    movt  r1, #2
    bl    0x80335c54
    cmp   r0, #800
    blo   .Lpeak_none
    cmp   r0, #6400
    bhi   .Lpeak_none
    pop   {r0-r3, r4, lr}
    b     slog_recover_weak_peak
.Lpeak_none:
    mov   r0, #0
.Lpeak_done:
    add   sp, sp, #16
    pop   {r4, pc}
.ltorg

.section .note.GNU-stack, "", %progbits
