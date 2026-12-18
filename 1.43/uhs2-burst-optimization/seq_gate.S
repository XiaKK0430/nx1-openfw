/* NX1 r119b (on r118b 1.43) ARM-state CSeqLogger::DebugMessage fast level-3 gate.
 *
 * Fast early-exit (14 insns, zero stack writes, clobbers only ip & CPSR) when:
 *   (flags & 0xffff) >= 3  AND  [self+8] == 0 (intlog=0)
 *   AND [0x810650e0] < 3 (unsigned mirror)  AND  [0x810650e8] < 3 (unsigned console).
 * All other calls (level <= 2, or `st cap seq intlog 1`, or mirror/console >= 3)
 * execute exact stock prologue + _is_task_context + orig_vsprintf + prefix +
 * r118b bounded 384-byte ring copy.
 *
 * Allowlisted ranges: [0x8016ae20, 0x8016af70) and [0x8016b03c, 0x8016b0d8).
 */
.syntax unified
.arm
.arch armv7-a
.arch_extension idiv
.text
.global seq_gate
seq_gate:
    uxth  ip, r1
    cmp   ip, #3
    blo   slow_enter
    ldrb  ip, [r0, #8]
    cmp   ip, #0
    bne   slow_enter
    ldr   ip, seq_gate + (0x8016b108 - 0x8016ae20)
    ldr   ip, [ip]
    cmp   ip, #3
    bhs   slow_enter
    ldr   ip, seq_gate + (0x8016b108 - 0x8016ae20)
    ldr   ip, [ip, #8]
    cmp   ip, #3
    bxlo  lr

slow_enter:
    push  {r3}
    push  {r4, r5, r6, r7, r8, r9, sl, fp, lr}
    add   fp, sp, #32
    sub   sp, sp, #424
    ldrb  r3, [r0, #8]
    mov   r7, r0
    cmp   r3, #0
    mov   r8, r1
    mov   r5, r2
    mov   sl, sp
    bne   do_vsprintf
    ldr   r0, seq_gate + (0x8016b0f0 - 0x8016ae20)
    ldr   r1, seq_gate + (0x8016b0f4 - 0x8016ae20)
    mov   r2, #260
    bl    is_task_context
    cmp   r0, #0
    ble   epilogue

do_vsprintf:
    add   r2, fp, #8
    ldr   r1, [fp, #4]
    sub   r0, fp, #416
    bl    orig_vsprintf
    uxth  r4, r8
    movs  r0, r5
    blne  orig_strlen
    add   r0, r0, #8
    bic   r0, r0, #7
    sub   sp, sp, r0
    add   r6, sp, #8
    bl    micros
    mov   r9, r0
    bl    millis
    ldr   r1, =1000000
    sdiv  r3, r9, r1
    mls   r3, r3, r1, r9
    mov   r1, #1000
    sdiv  r2, r0, r1
    cmp   r5, #0
    beq   unnamed
    ldr   r1, seq_gate + (0x8016b0f8 - 0x8016ae20)
    str   r5, [sp]
    b     format
    .ltorg
.global end1_code
end1_code:
    .rept (0x8016af70 - 0x8016af00) / 4
    nop
    .endr
.global end1
end1:
    .org  0x8016b03c - 0x8016ae20
unnamed:
    cmp   r4, #0
    ldreq r1, seq_gate + (0x8016b114 - 0x8016ae20)
    ldrne r1, seq_gate + (0x8016b118 - 0x8016ae20)
format:
    mov   r0, r6
    bl    orig_sprintf
prefix_done:
    cmp   r4, #0
    beq   console
    ldr   r5, seq_gate + (0x8016b0fc - 0x8016ae20)
    ldr   r9, seq_gate + (0x8016b100 - 0x8016ae20)
    ldr   ip, [r5, #-0xeb8]
    movw  r3, #5000
    add   ip, ip, #1
    cmp   ip, r3
    movhi ip, #0
    str   ip, [r5, #-0xeb8]
    add   r0, ip, ip, lsl #1
    add   r0, r9, r0, lsl #7
    mov   r1, r6
    sub   r2, fp, #0x1a0
    add   ip, r0, #384
    sub   ip, ip, #1
copy:
    ldrb  r3, [r1], #1
    cmp   r3, #0
    cmpne r0, ip
    strbne r3, [r0], #1
    bne   copy
    cmp   r2, #0
    cmpne r0, ip
    movne r3, #32
    strbne r3, [r0], #1
    movne r1, r2
    movne r2, #0
    bne   copy
    mov   r3, #0
    strb  r3, [r0]
    b     mirror
    .ltorg
.global end2_code
end2_code:
    .rept (0x8016b0d8 - 0x8016b0cc) / 4
    nop
    .endr
.global end2
end2:
