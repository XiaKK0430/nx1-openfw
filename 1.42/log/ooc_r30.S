.syntax unified
.arch armv7-a
.arm

@ =============================================================================
@ NX1 R53: Dual-Stage Wide-Headroom PP_OOC + Exact TOP_OB 1-ADU IPC WB1
@          + PP_AEAWB OB-Residual Compensation (Patch / SingleWin / Histgram)
@          + Hardware CMU/PMU Gate Guard + Smooth PGA PP_DAMP + Smooth Log AE
@ =============================================================================
@ Fixes R52 whole-frame olive-green AWB cast (proven on SAM_2305/2306 +
@ probe_069/070 vs SAM_2295/probe_065 + Samsung's own 0x802b2640 formula):
@   * R52 locked PP_OOC = 1952 (+80 ADU below TOP_OB ~2032) and canceled exact
@     TOP_OB - PP_OOC in IPC WB1 (0.01-code neutral black floor, 0 OOC steps).
@   * However, PP_AEAWB (0x20803000) sits inside PP_CORE BEFORE IPC WB1, so
@     leaving +80 ADU unsubtracted fed a +5.0 ADU (12-bit = 80/16) gray pedestal
@     into AWB, shrinking G/R and G/B toward 1.0 and slashing AWB_R (-5..-8%)
@     and AWB_B (-10..-12%), which S-Gamut->709 amplified 1.5x harder in S-Log2
@     than S-Gamut3.Cine->709 in S-Log3.
@   * R53 compensates all three CAwbSysDataImpl PP_AEAWB statistics feeds in
@     active Movie Log modes (S-Log2/3, HLG) using Samsung's exact 16->12 bit
@     formula ob_q4 = round((wb - 512) * gain_3a / 512) (with live PP_DAMP b04
@     already in wb - 512 and live PP_AEAWB pre-gain at [PP_3A + 0x34]):
@       1) GetAwbPatch (0x8037bbac): passes ob_4ch = {ob0, ob0, ob1, ob1}
@          (rounded to 12-bit) as the native 5th arg to PP_3A::GetAwbPatch.
@       2) GetAwbSingleWindow (0x8037bbf0): subtracts round(ob_q4*cnt/16)
@          (saturating >= 0) across 6 windows (R/Gr->ob0, Gb/B->ob1).
@       3) GetAwbHistgram (0x8037bc34): subtracts round(ob_q4*cnt/16)
@          (saturating >= 0) across 4 windows (R/Gr->ob0, Gb/B->ob1, matching
@          PP_3A::GetAwbHistgram's R, Gb, Gr, B output buffer layout).
@   * Original (gm=0) & Still remain 100% stock (ob_4ch=NULL, zero subtraction).
@
@ RW BSS @ 0x813c9048..0x813c905b (20 B boot-zeroed dead CRT object.0; printf >= 0x813c9064):
@   [0x813c9048 +  0] = acc0_q4      (filtered TOP_OB row0 in Q4, [0x6000..0xa000])
@   [0x813c9048 +  4] = acc1_q4      (filtered TOP_OB row1 in Q4, [0x6000..0xa000])
@   [0x813c9048 +  8] = packed_c     ([15:0]=c0_raw, [31:16]=c1_raw, [0x600..0xa00])
@   [0x813c9048 + 12] = packed_meta  ([15:0]=prev_mode (0/1/3), [31:16]=ooc_base)
@   [0x813c9048 + 16] = packed_wb    ([15:0]=wb0, [31:16]=wb1, [0x1c0..0x380])
@ =============================================================================

.section .ooc_main, "ax"
.global ooc_r30_entry
ooc_r30_entry:
    push  {r4-r11, lr}
    sub   sp, sp, #20               @ 9*4 + 20 = 56 bytes -> SP % 8 == 0
    mov   r4, r0
    ldr   r9, .Lbss_acc             @ 0x813c9048 (callee-saved across 0x8000ddec / 0x8038eca8 / ooc_val_4h)
    bl    0x8000ddec                @ r2: 0=Original/Still, 1=HLG, 3=S-Log2/3
    subs  r10, r2, #0
    bne   .Lcustom

    bl    ooc_restore_wb1           @ if leaving Log mode, restore WB1=0x02000200 & clear prev_mode
    mov   r0, r4
    mov   r1, #3
    bl    0x8038eca8
    b     .Lret

.Lcustom:
    mov   r0, r4
    mov   r1, #2
    bl    0x8038eca8
    mov   r5, r0                    @ r5 = stock scalar avg return value

    mov   r6, #0x20800000
    ldr   r7, [r6, #0x420]
    ldr   r8, [r6, #0x424]
    mov   r0, r7
    mov   r1, r8
    bl    ooc_val_4h                @ returns -1 if any TOP_OB ch outside [0x600..0xa00]
    cmn   r0, #1
    beq   .Lbad_obd

    @ Compute raw per-row TOP_OB mean in Q4: (Gr+R)<<3 and (B+Gb)<<3
    uxth  r0, r7
    add   r0, r0, r7, lsr #16
    lsl   r0, r0, #3
    uxth  r1, r8
    add   r1, r1, r8, lsr #16
    lsl   r1, r1, #3
    stm   sp, {r0, r1}              @ [sp+0]=meas_r0_q4, [sp+4]=meas_r1_q4

    bl    ooc_cold_check            @ r0=1 (cold -> snap), else r0=0 (warm & 0x500 already ok)
    movs  r11, r0                   @ save cold flag (preserves across warm/snap)
    bne   .Lsnap_all
    bl    ooc_r41_warm              @ r0 = c0_raw, r1 = c1_raw

.Lpack_commit:
    orr   r3, r0, r1, lsl #16
    str   r3, [r9, #8]              @ store packed raw (c1_raw << 16) | c0_raw

    @ Exact TOP_OB active-area target (ped=0; r0 = c0_raw, r1 = c1_raw)
    bl    ooc_select_base           @ r2 = ooc_base (cold: (min-64)&~15; warm: hold [4..128])
    orr   r3, r10, r2, lsl #16
    str   r3, [r9, #12]             @ store packed_meta = (ooc_base << 16) | mode
    bl    wb1_sync_live             @ compute b04-scaled wb0/wb1, store BSS[16], sync IPC WB1; preserves r2
    orr   r7, r2, r2, lsl #16       @ tgt_504 = tgt_508 = (ooc_base << 16) | ooc_base

    cmp   r11, #0                   @ cold snap: always write 0x504/508 & enable 0x500
    bne   .Lcommit_packed
    ldr   r0, [r6, #0x504]
    ldr   r1, [r6, #0x508]
    cmp   r7, r0
    cmpeq r7, r1
    beq   .Ldone                    @ warm & unchanged & 0x500 already verified in ooc_cold_check

.Lcommit_packed:
    str   r7, [sp, #12]
    str   r7, [sp, #16]
    mov   r0, #1
    mov   r1, sp
    bl    0x80490204
.Lenable_ctrl:
    movw  r2, #2
    movt  r2, #1                    @ [sp+0]=2 (mode), [sp+1]=0, [sp+2]=1 (enable), [sp+3]=0
    str   r2, [sp]
    mov   r0, #0
    mov   r1, sp
    bl    0x80490204
    b     .Ldone

.Lfallback_scalar:
    sub   r0, r5, #0x600
    cmp   r0, #0x400
    movls r0, r5
    movwhi r0, #2024
    orr   r7, r0, r0, lsl #16
    b     .Lcommit_packed

.Lbad_obd:
    mov   r0, #0
    str   r0, [r9, #12]             @ invalidate prev_mode & ooc_base so next valid frame cold-snaps
    ldr   r0, [r6, #0x504]
    ldr   r1, [r6, #0x508]
    bl    ooc_val_4h
    cmn   r0, #1
    beq   .Lfallback_scalar

.Ldone:
    mov   r0, r5
.Lret:
    add   sp, sp, #20
    pop   {r4-r11, pc}

.balign 4
.Lbss_acc:   .word 0x813c9048

@ R53 AWB SingleWindow (6 win: R,Gr,Gb,B,cnt) & Histgram (4 win: R,Gb,Gr,B,cnt)
@ Epilogue hooks from 0x8037bc30 & 0x8037bc7c (r4 = buf*, stack = {r4, lr})
@ 34 insns = 136 B contiguous
.global awb_singlewin_hook
awb_singlewin_hook:
    mov   r1, #6                    @ 6 windows; mask = 6+0x16 = 0x1c (11100: R,Gr=ob0; Gb,B=ob1)
    b     awb_sub_wins
.global awb_histwin_hook
awb_histwin_hook:
    mov   r1, #4                    @ 4 windows; mask = 4+0x16 = 0x1a (11010: R,Gr=ob0; Gb,B=ob1)
.global awb_sub_wins
awb_sub_wins:
    push  {r0, r5-r9}               @ 24 B + caller 8 B = 32 B -> SP % 8 == 0; preserves return r0
    cmp   r4, #0
    beq   .Lwin_done
    mov   r5, r1                    @ r5 = n_win (4 or 6)
    bl    awb_calc_ob               @ r0=ob0_q4, r1=ob1_q4, r2=active (0 or 1)
    cmp   r2, #0
    beq   .Lwin_done
    sub   r6, r5, #1                @ i = n_win - 1 .. 0 (independent windows)
    lsl   r7, r5, #2                @ stride = n_win * 4 (16 or 24)
.Lwin_i:
    add   ip, r4, r6, lsl #2        @ p = buf + 4*i
    ldr   r8, [ip, r7, lsl #2]      @ cnt = buf[4*stride + 4*i] (+0x60 for n=6, +0x40 for n=4)
    add   r9, r5, #0x16             @ sentinel bit4=1 + 4-bit channel map (0=ob0, 1=ob1)
.Lwin_c:
    lsrs  r9, r9, #1                @ C = channel bit (0=ob0, 1=ob1)
    movcc r2, r0
    movcs r2, r1
    mul   r2, r2, r8                @ ob_q4 * cnt (4K max 768 * 2.07M = 1.59e9 < 2^31)
    add   r2, r2, #8                @ +0.5 rounding
    ldr   r3, [ip]
    subs  r3, r3, r2, lsr #4        @ unsigned saturating subtract round(ob_q4 * cnt / 16)
    movcc r3, #0
    str   r3, [ip], r7              @ store & advance to next channel array (+stride)
    cmp   r9, #1
    bne   .Lwin_c
    subs  r6, r6, #1
    bpl   .Lwin_i
.Lwin_done:
    pop   {r0, r5-r9}
    pop   {r4, pc}

@ Live IPC WB1 MMIO writer body (9 insns = 36 B; reached ONLY after CMU & PMU gates pass)
@ Inputs: r0 = wb_570, r1 = wb_574
.global wb1_write_ipc_body
wb1_write_ipc_body:
    movw  r2, #0x6a54
    movt  r2, #0x813c               @ 0x813c6a54 (VA_IPC_TBL)
    ldr   r2, [r2, #0xc]            @ ipc_base (0x20810000 when initialized, else 0)
    cmp   r2, #0
    ldrne r3, [r2, #0x570]          @ only write when IPC WB1 already initialized (!= 0)
    cmpne r3, #0
    strne r0, [r2, #0x570]
    strne r1, [r2, #0x574]
    bx    lr

@ R53 AWB OB calculator entry (6 insns = 24 B)
@ Outputs: r0 = ob0_q4, r1 = ob1_q4, r2 = active (0 or 1); preserves r4..r11, sp
.global awb_calc_ob
awb_calc_ob:
    push  {r4, r5, ip, lr}          @ 16 B -> SP % 8 == 0
    bl    r53_load_wb               @ r0=wb0, r1=wb1, r2=active
    cmp   r2, #0
    popeq {r4, r5, ip, pc}          @ Original/Still/cold -> return r2=0
    subs  r4, r0, #512              @ d0 = max(wb0 - 512, 0)
    b     awb_calc_p2

@ R66 Photo->Movie white-flash guard (8 insns = 32 B; b from 0x8000dfe8; total .ooc_main = 524/524 B)
@ While sensor_mode ([0x81d69598]) == 11 (eSensorModeLiveview, 3:2 Photo 0 EV readout), return r0=0,
@ CPSR NE so the frozen 0.4s Photo->Movie transition frame stays clean Rec.709 (zero +3 EV S-Log flash).
.global movie_active_sm_guard
movie_active_sm_guard:
    push  {r1, r2, r3, r4, ip, lr}  @ original instruction at 0x8000dfe8 (SP % 8 == 0)
    movw  r0, #0x9598
    movt  r0, #0x81d6               @ 0x81d69598 = VA_PP_BNR_OBJ + 0x898 (live sensor_mode)
    ldrb  r0, [r0]
    cmp   r0, #11                   @ eSensorModeLiveview (3:2 Photo Liveview)?
    bne   0x8000dfec                @ Movie sensor mode (or 0 in Unicorn) -> normal IQ check
    mov   r0, #0                    @ Photo readout still active -> NOT Movie active yet!
    b     0x8000e01c                @ executes `cmp r0, #1; pop {r1,r2,r3,r4,ip,pc}` -> r0=0, CPSR NE

@ =============================================================================
@ Unified cold-path helper in .ooc_snap @ 0x8000e6f4..0x8000e710 (28 bytes)
@ =============================================================================
.section .ooc_snap, "ax"
.Lsnap_all:
    ldr   r0, [sp, #0]              @ acc0_q4 = meas_r0_q4
    ldr   r1, [sp, #4]              @ acc1_q4 = meas_r1_q4
    stm   r9, {r0, r1}
    mov   r2, #0
    str   r2, [r9, #12]             @ prev_base = 0 -> tells ooc_select_base to cold-init
    bl    ooc_snap_rows             @ r0 = c0_raw, r1 = c1_raw [0x600..0xa00]
    b     .Lpack_commit

@ =============================================================================
@ Anti-Flicker step-quantizer bypass @ 0x8000e710..0x8000e748 (56 bytes; b from 0x802df878)
@ =============================================================================
.section .ae_af2_bypass, "ax"
.global af2_bypass_hook
af2_bypass_hook:
    push  {r0-r4, ip, lr}           @ 28 B + 12 B = 40 B -> SP % 8 == 0
    mrs   r4, cpsr                  @ preserve HI/LS flags from 0x802df860..0x802df864
    bl    0x8000ddec                @ r2 = 0 (Original/Still) or nonzero (active Movie Log)
    cmp   r2, #0
    popne {r0-r4, ip, lr}           @ pop does not modify CPSR (NE still set)
    bne   0x802df884                @ Movie Log: bypass Anti-Flicker quantizer, keep min clamps
    msr   cpsr_f, r4                @ Original/Still: restore HI/LS flags
    pop   {r0-r4, ip, lr}
    bhi   0x802df8bc                @ original instruction at 0x802df878
    b     0x802df87c

@ Tail (16 B; total 56/56 B): CMU[0x84] PP+IPC clock-gate check
.global wb1_gate_p2
wb1_gate_p2:
    and   r3, r3, #0x1f00           @ bits 8..12 = IPC + PP clocks
    cmp   r3, #0x1f00
    bxne  lr                        @ clock gated -> skip direct IPC APB access!
    b     wb1_gate_p3

@ =============================================================================
@ Cold-state check + awb_calc tail in .ooc_svtv @ 0x8000d598..0x8000d614 (124 bytes)
@ Inputs:  r6 = 0x20800000, r9 = 0x813c9048, r10 = mode (1 or 3)
@ Outputs: r0 = 1 (cold), or r0 = 0 (warm & 0x500 already 0x01020000)
@ Preserves: r4, r5, r6, r9, r10, sp, lr
@ =============================================================================
.section .ooc_svtv, "ax"
.global ooc_cold_check
ooc_cold_check:
    ldr   r0, [r6, #0x500]
    ldr   r1, .Lcc_mask
    and   r0, r0, r1
    eor   r0, r0, #0x01000000
    cmp   r0, #0x00020000
    bne   .Lcold_yes
    ldm   r9, {r0, r1, r7, r8}      @ acc0_q4, acc1_q4, packed_c, packed_meta
    uxth  r3, r8                    @ prev_mode
    cmp   r3, r10
    bne   .Lcold_yes
    lsr   r2, r8, #16               @ ooc_base
    tst   r2, #0xf                  @ must be exact 16-ADU multiple
    bne   .Lcold_yes
    sub   r3, r2, #0x600
    cmp   r3, #0x3e0                @ ooc_base in [0x600..0x9e0]?
    subls r3, r0, #0x6000
    cmpls r3, #0x4000               @ acc0_q4 in [0x6000..0xa000]?
    subls r3, r1, #0x6000
    cmpls r3, #0x4000               @ acc1_q4 in [0x6000..0xa000]?
    movls r0, #0
    bxls  lr
.Lcold_yes:
    mov   r0, #1
    bx    lr

.balign 4
.Lcc_mask: .word 0x01030100

@ Tail (28 B; total .ooc_svtv = 96+28 = 124/124 B): awb_calc_ob final multiply/round
.global awb_calc_tail
awb_calc_tail:
    add   r0, r0, #256
    lsr   r0, r0, #9                @ ob0_q4 = round(d0 * gain_3a / 512)
    mul   r1, r5, r3
    add   r1, r1, #256
    lsr   r1, r1, #9                @ ob1_q4 = round(d1 * gain_3a / 512)
    mov   r2, #1
    pop   {r4, r5, ip, pc}

@ =============================================================================
@ Adaptive 1-ADU per-row warm tracker in .ooc_helper @ 0x80011508..0x80011600 (248 bytes)
@ =============================================================================
.section .ooc_helper, "ax"
.global ooc_r41_warm
ooc_r41_warm:
    ldm   sp, {r1, r3}              @ r1 = meas_r0_q4, r3 = meas_r1_q4
    push  {r4, r7, r8, lr}          @ 16 B -> SP % 8 == 0
    mov   r7, r3                    @ r7 = meas_r1_q4
    ldm   r9, {r0, r4, r8}          @ r0 = acc0_q4, r4 = acc1_q4, r8 = packed_c
    uxth  r2, r8                    @ r2 = c0_raw
    bl    .Lw_step                  @ r0 = new acc0_q4, r2 = new c0_raw
    str   r0, [r9, #0]
    mov   r0, r4                    @ r0 = acc1_q4
    mov   r4, r2                    @ r4 = new c0_raw
    lsr   r2, r8, #16               @ r2 = c1_raw
    mov   r1, r7                    @ r1 = meas_r1_q4
    bl    .Lw_step                  @ r0 = new acc1_q4, r2 = new c1_raw
    str   r0, [r9, #4]
    mov   r0, r4                    @ return r0 = new c0_raw
    mov   r1, r2                    @ return r1 = new c1_raw
    pop   {r4, r7, r8, pc}

.Lw_step:
    subs  ip, r1, r0                @ d = meas_q4 - acc_q4
    cmp   ip, #80                   @ d >= +5.0 ADU?
    bge   .Lw_fast
    cmn   ip, #80                   @ d <= -5.0 ADU?
    ble   .Lw_fast
    cmp   ip, #0                    @ steady regime (|d| < 5.0 ADU): /4 IIR
    addgt ip, ip, #3                @ symmetric ceil-away-from-zero for /4
    add   r0, r0, ip, asr #2
    sub   ip, r0, r2, lsl #4        @ e = acc_q4 - (c_raw << 4)
    cmp   ip, #20                   @ e >= +1.25 ADU?
    addge r2, r2, #1                @ if e >= 20, cmn e,#20 is strictly > 0 -> suble never fires
    cmn   ip, #20                   @ e <= -1.25 ADU?
    suble r2, r2, #1
    b     .Lw_clamp
.Lw_fast:
    cmp   ip, #0                    @ fast ramp regime (|d| >= 5.0 ADU): /2 IIR + direct round
    addgt ip, ip, #1                @ symmetric ceil-away-from-zero for /2
    add   r0, r0, ip, asr #1
    add   r2, r0, #8
    asr   r2, r2, #4
.Lw_clamp:
    cmp   r2, #0x600
    movlt r2, #0x600
    cmp   r2, #0xa00
    movgt r2, #0xa00
    bx    lr

.global ae_slew_open_chk
ae_slew_open_chk:
    movge r0, r3                    @ ip >= cur_Av -> hold cur_Av
    bge   .Lae_slew_commit
.global ae_slew_open
ae_slew_open:
    sub   r1, r3, ip
    cmp   r1, #0x40                 @ <= 0.25 EV delta: allow directly
    movle r0, ip
    ble   .Lae_slew_commit
    push  {ip, lr}                  @ 8 B -> SP % 8 == 0
    mov   r0, r8
    sub   r1, r3, #0x40             @ cur_Av - 0.25 EV
    mov   r2, #2                    @ FLOOR-style quantize for opening iris
    bl    0x802dfe7c                @ quantize_Av(owner, cur_Av - 0x40, 2)
    pop   {ip, lr}
    cmp   r0, ip                    @ clamp to >= Av_open
    movlt r0, ip
.Lae_slew_commit:
    uxth  fp, r0
    b     0x802e4e14

@ Tail (24 B; total .ooc_helper = 224+24 = 248/248 B): 4-halfword [0x600..0xa00] validator
@ Inputs: r0 = w0, r1 = w1 -> Output: r0 = 0 (valid) or -1 (invalid); clobbers r2, r3
.global ooc_val_4h
ooc_val_4h:
    mov   r3, #4
.Lv4_loop:
    uxth  r2, r0
    sub   r2, r2, #0x600
    cmp   r2, #0x400
    mvnhi r0, #0
    b     ooc_val_p2

@ =============================================================================
@ Cold Snap Row Rounder + Contiguous ooc_select_base (.ooc_bias @ 0x8000a3ac..0x8000a400, 84 B)
@ R53 GetAwbPatch ob_4ch Helper + PMU Gate (.ooc_bias2 @ 0x8000dfa4..0x8000dfe8, 68 B)
@ =============================================================================
.section .ooc_bias, "ax"
.global ooc_snap_rows
@ Inputs: r0 = acc0_q4, r1 = acc1_q4 (already validated in [0x600..0xa00] so rounded result is guaranteed in range)
ooc_snap_rows:
    add   r0, r0, #8
    asr   r0, r0, #4
    add   r1, r1, #8
    asr   r1, r1, #4
    bx    lr

@ Contiguous cold/warm coarse PP_OOC floor selector (64 B; total .ooc_bias = 20+64 = 84/84 B)
@ Inputs: r0 = a0, r1 = a1 in [0x600..0xa00], r9 = BSS -> Output: r2 = ooc_base in [0x600..0x9e0] (preserves r0, r1)
@ Upper bound <= 0x9e0 is guaranteed: cold (<=0xa00-64)&~15 <= 0x9c0; warm step-up requires min-base>=129 -> base+16<=0x980.
.global ooc_select_base
ooc_select_base:
    ldr   r2, [r9, #12]
    cmp   r0, r1
    movle r3, r0                    @ r3 = min(a0, a1)
    movgt r3, r1
    lsrs  r2, r2, #16               @ prev_base (0 on cold snap; sets Z flag)
    subeq r2, r3, #64               @ cold: (min - 64) & ~15 (64..79 ADU headroom -> 0 steps ISO 100..6400!)
    biceq r2, r2, #15
    beq   .Lsb_clamp
    sub   r3, r3, r2                @ warm: min_a - prev_base
    cmp   r3, #4
    sublt r2, r2, #16               @ min_a < base + 4 -> step floor down 16 ADU
    cmpge r3, #129
    addge r2, r2, #16               @ min_a > base + 128 -> step floor up 16 ADU
.Lsb_clamp:
    cmp   r2, #0x600
    movlt r2, #0x600
    bx    lr

.section .ooc_bias2, "ax"
@ R53 GetAwbPatch ob_4ch helper (called via bl at 0x8037bbc8; 13 insns = 52 B contiguous)
@ Input:  r0 = PP_3A*, caller [sp+8..23] = 16-byte ob_4ch[4] stack buffer
@ Output: r0 preserved (PP_3A*), r2 = &ob_4ch[0] (caller sp+8) if active Movie Log, else 0 (NULL)
.global awb_patch_ob4
awb_patch_ob4:
    push  {r0, lr}                  @ 8 B -> SP % 8 == 0; caller [sp+8] is now [sp+16]
    bl    awb_calc_ob               @ r0=ob0_q4, r1=ob1_q4, r2=active (0 or 1)
    cmp   r2, #0
    addne r0, r0, #8
    lsrne r0, r0, #4                @ ob0_12bit = round(ob0_q4 / 16)
    addne r1, r1, #8
    lsrne r1, r1, #4                @ ob1_12bit = round(ob1_q4 / 16)
    addne r2, sp, #16               @ &ob_4ch[0] in caller frame
    strne r0, [r2, #0]              @ ob_R  = ob0
    strne r0, [r2, #4]              @ ob_Gr = ob0
    strne r1, [r2, #8]              @ ob_Gb = ob1
    strne r1, [r2, #12]             @ ob_B  = ob1
    pop   {r0, pc}                  @ restore PP_3A*, return r2 = &ob_4ch[0] or 0

@ Tail (12 B; total .ooc_bias2 = 52+12 = 64/68 B): PMU[0x70] power-gate check
.global wb1_gate_p4
wb1_gate_p4:
    tst   r3, #0x11                 @ bit 0 PP + bit 4 IPC == 0 when powered ON
    bxne  lr                        @ powered off -> skip direct IPC APB access!
    b     wb1_write_ipc_body

@ =============================================================================
@ R45 Smooth PGA PP_DAMP Hook (.damp_fix @ 0x8000e56c..0x8000e5c4, 88 bytes)
@ =============================================================================
.section .damp_fix, "ax"
.global damp_fix_hook
damp_fix_hook:
    cmp   r7, #0                    @ r7 == 0: Sensor PGA only (no PP_DAMP call)
    beq   .Ldamp_stock
    cmp   r1, #7                    @ r1 == 7: extended digital ISO (r0 >= 1024), preserve digital gain
    beq   .Ldamp_stock
    push  {r0-r3, ip, lr}           @ 24 B -> SP % 8 == 0
    bl    0x8000ddec                @ r2: 0=Original/Still, 1=HLG, 3=S-Log2/3
    cmp   r2, #0
    pop   {r0-r3, ip, lr}           @ pop does not modify CPSR
    bne   .Ldamp_ret                @ Log modes (r1 != 7): keep smooth factory PGA cal fp
.Ldamp_stock:
    add   fp, r0, fp                @ stock instruction at 0x802c1f68
.Ldamp_ret:
    cmp   r7, #1                    @ restore CPSR flags for 0x802c1f6c beq
    b     0x802c1f6c

.global ae_slew_stock
ae_slew_stock:
    cmp   r2, r3
    bgt   0x802e4e14
    b     0x802e50d0

@ Tail (28 B; total .damp_fix = 60+28 = 88/88 B): wb1_offset_hook final call & stock return
.global wb1_hook_p4
wb1_hook_p4:
    bl    0x80474aa4                @ d5_ipc_set_subtop_wb1(bank, &local_cfg)
    add   sp, sp, #24
    pop   {r4-r7, ip, pc}
.global wb1_stock_ret
wb1_stock_ret:
    mov   r0, r4
    mov   r1, r5
    pop   {r4-r7, ip, lr}
    b     0x80474aa4

@ =============================================================================
@ R45 Smooth Log Movie P AE & Anti-Flicker Bypass Hooks (100% preserved)
@ =============================================================================
.section .ae_av, "ax"
.global ae_av_hook
ae_av_hook:
    push  {r2, lr}                  @ 8 B -> SP % 8 == 0; preserve caller r2 & return lr
    bl    0x8000ddec                @ r2 != 0 (CPSR NE) iff active Movie Log
    pop   {r2, lr}                  @ pop does not modify CPSR; restores Original/Still r2
    movne r2, #2                    @ R62 Movie Log: FLOOR quantize Av -> never stop down early & bump ISO above floor!
    b     0x802dfe7c

@ Tail (28 B; total .ae_av = 20+28 = 48/48 B): wb1_offset_hook part 3
.global wb1_hook_p3
wb1_hook_p3:
    add   ip, r5, #8
    ldm   ip, {r2, r3, r6, r7}      @ preserve caller's 4 gain words [8..20] untouched
    stm   sp, {r0, r1, r2, r3, r6, r7}
    mov   r0, r4                    @ restore bank
    mov   r1, sp                    @ local 24-byte stack copy (never mutates caller struct!)
    b     wb1_hook_p4

.section .ae_hyst, "ax"
.global ae_hyst_hook
ae_hyst_hook:
    sub   ip, ip, #0x100            @ R29 safe max-1EV clamp (replaces 0x8000dad4)
    cmp   ip, r7
    movlt ip, r7
    push  {r0-r3, ip, lr}           @ 24 B -> SP % 8 == 0
    bl    0x8038a5e0                @ r0 = bounded IQ Gamma (0..5)
    sub   r0, r0, #3
    cmp   r0, #2                    @ LS iff Gamma in {3, 4, 5} (S-Log2, S-Log3, HLG)
    pop   {r0-r3, ip, lr}           @ pop does not modify CPSR
    addls lr, r7, #0x40             @ R62 Log modes: +0.25 EV (+0x40) iris-open hyst -> 5 Q4 deadband, max +4 Q4 (~ISO 950)!
    b     0x802e4dd4                @ rejoin stock Movie P auto-ISO path

@ Tail (16 B; total .ae_hyst = 40+16 = 56/56 B): read PMU[0x70] (0x10403070)
.global wb1_gate_p3
wb1_gate_p3:
    movw  r2, #0x3070
    movt  r2, #0x1040               @ PMU_OFF_PWR = 0x10403070
    ldr   r3, [r2]
    b     wb1_gate_p4

.section .ae_af_bypass, "ax"
.global af_bypass_hook
af_bypass_hook:
    push  {r2, lr}                  @ 8 B -> SP % 8 == 0; save max_sv (r2) & caller lr
    bl    0x8000ddec                @ r2 = 0 (Original/Still) or nonzero (active Movie Log)
    pop   {r2, lr}                  @ pop does not modify CPSR (NE/EQ intact)
    bxne  lr                        @ Movie Log: bypass Anti-Flicker Tv quantizer
    ldrh  ip, [r1]                  @ Original/Still: original instruction at 0x802dfcb8
    b     0x802dfcbc

@ Tail (24 B; total .ae_af_bypass = 24+24 = 48/48 B): wb1_offset_hook part 2
.global wb1_hook_p2
wb1_hook_p2:
    cmp   r2, #0
    beq   wb1_stock_ret
    sub   sp, sp, #24               @ 24 B -> SP % 8 == 0
    orr   r0, r0, r0, lsl #16       @ wb_570
    orr   r1, r1, r1, lsl #16       @ wb_574
    b     wb1_hook_p3

.section .ae_slew1, "ax"
.global ae_slew1_hook
ae_slew1_hook:
    push  {r0-r3, ip, lr}           @ 24 B -> SP % 8 == 0
    bl    0x8038a5e0                @ r0 = bounded IQ Gamma (0..5)
    sub   r0, r0, #3
    cmp   r0, #2                    @ LS iff Gamma in {3, 4, 5}
    pop   {r0-r3, ip, lr}
    bhi   ae_slew_stock             @ Original/Still: 100% stock
    ldrsh r0, [sp, #80]             @ min_Av_Q8
    cmp   r3, r0                    @ cold start (cur_Av < min_Av): snap directly
    blt   ae_slew_stock
    movw  r0, #0x2568
    movt  r0, #0x81b4               @ 0x81b42568 = VA_AE_METER_LIVE + 0x0c: [15:0]=tv, [31:16]=av
    b     ae_slew_body

.section .ae_slew2, "ax"
.global ae_slew_body
ae_slew_body:
    ldr   r0, [r0]                  @ R66: Photo->Movie reset sets tv!=0 && av==0 -> 0 < r0 < 0x10000
    cmp   r0, #0
    cmphi r0, #0x10000              @ HI iff r0>0; LO iff 0 < r0 < 0x10000 (cold entry -> instant snap!)
    blo   ae_slew_stock
    ldrsh r0, [sp, #108]            @ max_Av_Q8
    cmp   r3, r0                    @ cur_Av > max_Av: snap directly
    bgt   ae_slew_stock
    cmp   r2, r3                    @ Av_stop_down > cur_Av? (closing iris)
    bgt   ae_slew_close
    sxth  ip, ip                    @ sxth(Av_open)
    cmp   ip, r3                    @ Av_open < cur_Av? (opening iris; else hold cur_Av)
    b     ae_slew_open_chk

.section .ae_slew3, "ax"
.global ae_slew_close
ae_slew_close:
    sub   r1, r2, r3
    cmp   r1, #0x40                 @ <= 0.25 EV delta: allow directly (fp already = Av_stop_down)
    ble   0x802e4e14
    push  {r2, lr}                  @ 8 B -> SP % 8 == 0
    mov   r0, r8
    add   r1, r3, #0x40             @ cur_Av + 0.25 EV
    mov   r2, #1                    @ CEIL-style quantize for closing iris
    bl    0x802dfe7c                @ quantize_Av(owner, cur_Av + 0x40, 1)
    pop   {r2, lr}
    cmp   r0, r2                    @ clamp to <= Av_stop_down
    movgt r0, r2
    b     .Lae_slew_commit

@ =============================================================================
@ R51/R53 IPC WB1 + Shared Active-Log WB Loader + AWB OB Calculator
@ (100% Safety-Gate-4 audited dead inter-function caves inside 0x8000a3ac..0x80011000)
@ =============================================================================
.section .wb1_rest, "ax"
.global ooc_restore_wb1
ooc_restore_wb1:
    ldr   r0, [r9, #12]
    tst   r0, #0xff                 @ prev_mode != 0?
    bxeq  lr
    mov   r0, #0
    str   r0, [r9, #12]             @ clear prev_mode & ooc_base
    movw  r0, #0x0200
    movt  r0, #0x0200
    str   r0, [r9, #16]             @ reset BSS packed_wb to stock 0x02000200
    mov   r1, r0
    b     wb1_write_ipc

.section .wb1_scale, "ax"
.global wb1_scale_one
@ Inputs: r0 = a - ooc_base, r3 = live b04 gain [0x0800..0x4000]
@ Output: r0 = clamp(512 + round(d * gain / 4096), 448, 896)
wb1_scale_one:
    mul   r0, r0, r3
    add   r0, r0, #0x200000         @ +512 << 12
    add   r0, r0, #0x800            @ +2048 (round nearest)
    asr   r0, r0, #12
    cmp   r0, #0x1c0                @ clamp >= 448
    movlt r0, #0x1c0
    cmp   r0, #0x380                @ clamp <= 896
    movgt r0, #0x380
    bx    lr

.section .wb1_sync1, "ax"
.global wb1_sync_live
wb1_sync_live:
    push  {r1, r2, r4, lr}          @ 16 B -> SP % 8 == 0
    ldr   r3, [r6, #0xb04]          @ live PP_DAMP gain (low 16 bits, 0x1000 = 1.0x)
    uxth  r3, r3
    sub   ip, r3, #0x0800
    cmp   ip, #0x3800
    movhi r3, #0x1000               @ fallback 1.0x if uninitialized
    sub   r0, r0, r2                @ d0 = a0 - ooc_base
    b     wb1_sync_p2

.section .wb1_sync2, "ax"
.global wb1_sync_p2
wb1_sync_p2:
    bl    wb1_scale_one             @ r0 = wb0
    mov   r4, r0
    ldm   sp, {r1, r2}              @ r1 = a1, r2 = ooc_base
    sub   r0, r1, r2                @ d1 = a1 - ooc_base
    bl    wb1_scale_one             @ r0 = wb1
    orr   r3, r4, r0, lsl #16       @ packed_wb = (wb1 << 16) | wb0
    str   r3, [r9, #16]             @ store BSS[16] for wb1_offset_hook & AWB hooks
    b     wb1_sync_p3

.section .awb_c1, "ax"
.global wb1_sync_p3
wb1_sync_p3:
    orr   r1, r0, r0, lsl #16       @ wb_574 = (wb1 << 16) | wb1
    orr   r0, r4, r4, lsl #16       @ wb_570 = (wb0 << 16) | wb0
    bl    wb1_write_ipc
    pop   {r1, r2, r4, pc}

.section .wb1_gate1, "ax"
.global wb1_write_ipc
wb1_write_ipc:
    movw  r2, #0x0084
    movt  r2, #0x1040               @ CMU_OFF_GATE = 0x10400084
    ldr   r3, [r2]
    b     wb1_gate_p2

.section .wb1_hook1, "ax"
.global wb1_offset_hook
wb1_offset_hook:
    cmp   r1, #0
    beq   0x80474aa4                @ NULL ptr -> stock error path
    push  {r4-r7, ip, lr}           @ 24 B -> SP % 8 == 0
    mov   r4, r0                    @ save bank (0 or 1)
    mov   r5, r1                    @ save caller struct ptr
    bl    r53_load_wb               @ r0=wb0, r1=wb1, r2=active
    b     wb1_hook_p2

@ ooc_val_4h continuation (24 B + 8 B)
.section .wb1_hook2, "ax"
.global ooc_val_p2
ooc_val_p2:
    bxhi  lr
    cmp   r3, #3
    moveq r0, r1
    lsrne r0, r0, #16
    subs  r3, r3, #1
    b     ooc_val_p3

.section .awb_c8, "ax"
.global ooc_val_p3
ooc_val_p3:
    bne   .Lv4_loop
    bx    lr                        @ r0 == 0 on 4th shift (valid!)

@ Shared active-Log WB loader: r53_load_wb (20 insns across 6 caves -> 0 waste)
@ Outputs: r0 = wb0 [448..896], r1 = wb1 [448..896], r2 = active (1 or 0); preserves r4..r11, sp
.section .wb1_hook3, "ax"
.global r53_load_wb
r53_load_wb:
    push  {r3, lr}                  @ 8 B -> SP % 8 == 0
    bl    0x8000ddec                @ r2: 0=Original/Still, 1=HLG, 3=S-Log2/3
    cmp   r2, #0
    popeq {r3, pc}                  @ Original/Still -> return r2=0
    b     r53_lw_p2

.section .wb1_ub3, "ax"
.global r53_lw_p2
r53_lw_p2:
    movw  r3, #0x9048
    movt  r3, #0x813c               @ BSS_ACC = 0x813c9048
    ldr   r0, [r3, #12]             @ packed_meta
    tst   r0, #0xff                 @ prev_mode != 0?
    b     r53_lw_p3

.section .wb1_hook4, "ax"
.global r53_lw_p3
r53_lw_p3:
    moveq r2, #0
    popeq {r3, pc}                  @ cold/invalid -> return r2=0
    ldr   r3, [r3, #16]             @ packed_wb = (wb1 << 16) | wb0
    b     r53_lw_p4

.section .wb1_hook4b, "ax"
.global r53_lw_p4
r53_lw_p4:
    uxth  r0, r3                    @ wb0
    lsr   r1, r3, #16               @ wb1
    sub   r2, r0, #0x1c0
    b     r53_lw_p5

.section .awb_c2, "ax"
.global r53_lw_p5
r53_lw_p5:
    cmp   r2, #0x1c0                @ wb0 in [448..896]?
    subls r2, r1, #0x1c0
    cmpls r2, #0x1c0                @ wb1 in [448..896]?
    b     r53_lw_p6

.section .awb_c3, "ax"
.global r53_lw_p6
r53_lw_p6:
    movls r2, #1
    movhi r2, #0
    pop   {r3, pc}

@ awb_calc_ob continuation (chained through Gate-4 caves to awb_calc_tail in .ooc_svtv)
.section .awb_c4, "ax"
.global awb_calc_p2
awb_calc_p2:
    movlt r4, #0
    subs  r5, r1, #512              @ d1 = max(wb1 - 512, 0)
    b     awb_calc_p3

.section .awb_c5, "ax"
.global awb_calc_p3
awb_calc_p3:
    movlt r5, #0
    bl    0x802a0d9c                @ PP_Mgr* (guaranteed non-null in CAwbSysDataImpl)
    b     awb_calc_p4

.section .awb_c6, "ax"
.global awb_calc_p4
awb_calc_p4:
    ldr   r0, [r0, #20]             @ PP_3A*
    ldr   r3, [r0, #52]             @ live PP_AEAWB pre-gain [256..1023] (512 = 1.0x)
    b     awb_calc_p5

.section .awb_c7, "ax"
.global awb_calc_p5
awb_calc_p5:
    sub   ip, r3, #256
    cmp   ip, #768                  @ valid [256..1024] (0.5x..2.0x in Q9)?
    b     awb_calc_p6

.section .awb_c9, "ax"
.global awb_calc_p6
awb_calc_p6:
    movhi r3, #512                  @ fallback 1.0x
    b     awb_calc_p7

.section .awb_c10, "ax"
.global awb_calc_p7
awb_calc_p7:
    mul   r0, r4, r3                @ d0 * gain_3a
    b     awb_calc_tail

