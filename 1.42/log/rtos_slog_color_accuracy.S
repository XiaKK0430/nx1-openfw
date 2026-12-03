.syntax unified
.arch armv7-a
.arm
.text
.balign 4
.global slog_color_acc_start, slog_ooc_4ch_sync, slog_color_acc_end

@ Placed in verified all-zero cave 0x8000AEF4..0x8000B100 (524 bytes available).
@ Uses dedicated 16-byte RW BSS state at 0x813c9048..0x813c9057 (inside boot-zeroed .bss
@ 0x813c9040..0x81dc6f40, MMU RW section 0x81000000..0x83800000, dead CRT frame_dummy slot),
@ 100% isolated from PP_BNR [r4 + 0x8dc..0x8e8] and boot-heap _sbrk (0x81dc2f40..0x81dc6f40).

slog_color_acc_start:

@ ---------------------------------------------------------------------------
@ 4-Channel Per-Bayer-Channel UHD/DCI Movie Optical Black (OBD420/424 -> OOC504/508)
@ Entered via B from 0x8000c194 (hooked by 0x8038f0f8 in PP_BNR_movie_init 0x8038ef8c).
@ Fixes the green-cyan shadow cast and brightness-dependent V/U contour rings caused by
@ stock cmd=3 collapsing OBD420 (R/B) and OBD424 (Gr/Gb) into a single scalar average.
@ ---------------------------------------------------------------------------
slog_ooc_4ch_sync:
    push  {r4-r11, lr}              @ 36B
    sub   sp, sp, #44               @ +44B = 80B -> strict 8-byte AAPCS stack alignment
    mov   r4, r0                    @ r4 = PP_BNR object (0x81d68d00)
    bl    0x8000ddec                @ af_log_shift: r2=0 (Original/Still), 1 (HLG), 3 (S-Log2/3)
    cmp   r2, #0
    bne   .Looc_custom

    @ Original / Vivid / Gamma DR / Still: 100% stock 0x8038eca8(r4, 3)
    mov   r0, r4
    mov   r1, #3
    bl    0x8038eca8
    add   sp, sp, #44
    pop   {r4-r11, pc}

.Looc_custom:
    @ Compute stock scalar average in r5 for return-value compatibility
    mov   r0, r4
    mov   r1, #2
    bl    0x8038eca8
    mov   r5, r0

    @ Unpack hardware OBD420/424 -> sp+0..15 and current OOC504/508 -> sp+16..31
    mov   r6, #0x20800000
    ldr   r7, [r6, #0x420]          @ [31:16] = ch0, [15:0] = ch1
    ldr   r8, [r6, #0x424]          @ [31:16] = ch2, [15:0] = ch3
    lsr   r0, r7, #16
    uxth  r1, r7
    lsr   r2, r8, #16
    uxth  r3, r8
    stm   sp, {r0, r1, r2, r3}

    ldr   r7, [r6, #0x504]
    ldr   r8, [r6, #0x508]
    lsr   r0, r7, #16
    uxth  r1, r7
    lsr   r2, r8, #16
    uxth  r3, r8
    add   ip, sp, #16
    stm   ip, {r0, r1, r2, r3}

    @ Validate all 4 OBD channels in [1536..2560] (0x600..0xa00)
    mov   r11, #0
.Looc_val_obd:
    ldr   r0, [sp, r11, lsl #2]
    sub   r0, r0, #0x600
    cmp   r0, #0x400
    bhi   .Looc_bad_obd
    add   r11, r11, #1
    cmp   r11, #4
    blo   .Looc_val_obd

    ldr   r9, .Looc_bss_acc         @ 0x813c9048 (dedicated 4x u32 Q4 IIR accumulators)
    mov   r10, #0                   @ r10 = need_commit flag
    mov   r11, #0

.Looc_iir_loop:
    ldr   r0, [sp, r11, lsl #2]     @ ch_k
    lsl   r1, r0, #4                @ ch_q4 in [24576..40960]
    ldr   r2, [r9, r11, lsl #2]     @ acc_q4
    sub   r3, r2, #0x6000
    cmp   r3, #0x4000
    bhi   .Looc_seed_ch             @ uninitialized (<24576 or >40960)
    subs  r3, r1, r2                @ delta_q4 = ch_q4 - acc_q4
    rsblt ip, r3, #0
    movge ip, r3
    cmp   ip, #256                  @ >= 16 ADU step (ISO shift) -> 1-frame immediate re-seed
    bhs   .Looc_seed_ch
    add   r3, r3, #4
    add   r2, r2, r3, asr #3        @ 8-frame IIR: acc += (delta + 4) >> 3
    b     .Looc_store_ch

.Looc_seed_ch:
    mov   r2, r1
    mov   r10, #1

.Looc_store_ch:
    str   r2, [r9, r11, lsl #2]
    add   r2, r2, #8
    lsr   r2, r2, #4                @ tgt_k = (acc + 8) >> 4
    str   r2, [sp, r11, lsl #2]
    add   ip, sp, #16
    ldr   r3, [ip, r11, lsl #2]     @ cur_k
    subs  r3, r2, r3
    rsblt r3, r3, #0
    cmp   r3, #2                    @ hysteresis deadband: commit if |tgt_k - cur_k| >= 2
    movhs r10, #1
    add   r11, r11, #1
    cmp   r11, #4
    blo   .Looc_iir_loop

    cmp   r10, #0
    beq   .Looc_check_ctrl

    @ Pack 4-channel OOC words matching 0x20800504 & 0x20800508 layout ([31:16]=ch0/2, [15:0]=ch1/3)
    ldm   sp, {r0, r1, r2, r3}
    orr   r7, r1, r0, lsl #16       @ new_504
    orr   r8, r3, r2, lsl #16       @ new_508
.Looc_commit_packed:
    str   r7, [sp, #12]             @ sp+12 -> 0x20800504 via d5_pp_ooc_set(1, sp)
    str   r8, [sp, #16]             @ sp+16 -> 0x20800508 via d5_pp_ooc_set(1, sp)
    mov   r0, #1
    mov   r1, sp
    bl    0x80490204
.Looc_enable_ctrl:
    mov   r2, #2
    strb  r2, [sp, #0]
    mov   r2, #0
    strb  r2, [sp, #1]
    mov   r2, #1
    strb  r2, [sp, #2]
    mov   r0, #0
    mov   r1, sp
    bl    0x80490204
    b     .Looc_done

.Looc_bad_obd:
    @ Frame-0 unlatched OBD: keep existing OOC if all 4 cur_k in [1536..2560], else seed safe scalar
    add   ip, sp, #16
    mov   r11, #0
.Looc_val_cur:
    ldr   r0, [ip, r11, lsl #2]
    sub   r0, r0, #0x600
    cmp   r0, #0x400
    bhi   .Looc_fallback_scalar
    add   r11, r11, #1
    cmp   r11, #4
    blo   .Looc_val_cur

.Looc_check_ctrl:
    @ Ensure OOC control bits in 0x20800500 (bit[24]=1, bits[17:16]=2, bit[8]=0) are enabled
    ldr   r0, [r6, #0x500]
    ldr   r1, .Looc_ctrl_mask       @ 0x01030100
    ldr   r2, .Looc_ctrl_want       @ 0x01020000
    and   r0, r0, r1
    cmp   r0, r2
    bne   .Looc_enable_ctrl
    b     .Looc_done

.Looc_fallback_scalar:
    @ Validate scalar average r5 in [1536..2560]; if cold/invalid, use stock safe default 2024 (0x7e8)
    sub   r0, r5, #0x600
    cmp   r0, #0x400
    movls r0, r5
    movwhi r0, #2024
    uxth  r0, r0
    orr   r7, r0, r0, lsl #16
    mov   r8, r7
    b     .Looc_commit_packed

.Looc_done:
    mov   r0, r5
    add   sp, sp, #44
    pop   {r4-r11, pc}

.balign 4
.Looc_bss_acc:   .word 0x813c9048
.Looc_ctrl_mask: .word 0x01030100
.Looc_ctrl_want: .word 0x01020000

slog_color_acc_end:
