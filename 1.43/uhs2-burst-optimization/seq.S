/* NX1 r117 1.43 ARM-state CSeqLogger::DebugMessage.
 * Keep original vsprintf, all gates, index ranges, optional mirror and console.
 * Enter at 8016ae7c.  r5=name r7=self r8=flags r10=frame sp.
 * Leave at 8016af70 (mirror) or afbc (console), never branch into padding.
 */
.syntax unified
.arm
.arch armv7-a
.arch_extension idiv
.text
.global seq
seq:
    uxth r4,r8
    movs r0,r5
    blne orig_strlen
    // 40 bytes below the vsprintf body are free after the call.
    add r0,r0,#8
    bic r0,r0,#7
    sub sp,sp,r0
    add r6,sp,#8
    bl micros
    mov r9,r0
    bl millis
    ldr r1,=1000000
    sdiv r3,r9,r1
    mls r3,r3,r1,r9
    mov r1,#1000
    sdiv r2,r0,r1
    cmp r5,#0
    beq unnamed
    cmp r3,#0
    cmppl r2,r1     // negative remainder already sets C from cmp r3,#0
    bhs fallback
    // fast case 0..999 seconds, nonnegative signed remainder
    ldr r0,=0x5145535b
    str r0,[r6]
    mov r0,#58
    strb r0,[r6,#4]
    mov r0,#46
    strb r0,[r6,#8]
    mov r1,#14
    mov ip,#10
digits:
    udiv r0,r3,ip
    mls r3,r0,ip,r3
    add r3,r3,#48
    strb r3,[r6,r1]
    mov r3,r0
    sub r1,r1,#1
    cmp r1,#8
    moveq r1,#7
    moveq r3,r2
    cmp r1,#4
    bne digits
    mov r0,#32
    cmp r2,#100
    strblo r0,[r6,#5]
    cmp r2,#10
    strblo r0,[r6,#6]
    mov r0,#93
    strb r0,[r6,#15]
    mov r0,#40
    strb r0,[r6,#16]
    add r1,r6,#17
copyname:
    ldrb r0,[r5],#1
    strb r0,[r1],#1
    cmp r0,#0
    bne copyname
    strb r0,[r1,#1]
    mov r0,#41
    strb r0,[r1,#-1]
    mov r0,#32
    strb r0,[r1],#1
    b prefix_done
    .ltorg
.global end1
end1:
.org 0x8016b03c-0x8016ae7c
unnamed:
    cmp r4,#0
    ldreq r1,seq+(0x8016b114-0x8016ae7c)
    ldrne r1,seq+(0x8016b118-0x8016ae7c)
    b format
fallback:
    ldr r1,seq+(0x8016b0f8-0x8016ae7c)
    str r5,[sp]
format:
    mov r0,r6
    bl orig_sprintf
prefix_done:
    cmp r4,#0
    beq console
    ldr r5,seq+(0x8016b0fc-0x8016ae7c)
    ldr r9,seq+(0x8016b100-0x8016ae7c)
    ldr ip,[r5,#-0xeb8]
    movw r3,#5000
    add ip,ip,#1
    cmp ip,r3
    movhi ip,#0
    str ip,[r5,#-0xeb8]
    add r0,ip,ip,lsl #1
    add r0,r9,r0,lsl #7
    mov r1,r6
    sub r2,fp,#0x1a0
    add ip,r0,#384
    sub ip,ip,#1
copy:
    ldrb r3,[r1],#1
    cmp r3,#0
    cmpne r0,ip
    strbne r3,[r0],#1
    bne copy
    cmp r2,#0
    cmpne r0,ip
    movne r3,#32
    strbne r3,[r0],#1
    movne r1,r2
    movne r2,#0
    bne copy
    mov r3,#0
    strb r3,[r0]
    b mirror
    .ltorg
.global end2
end2:
