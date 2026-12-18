.syntax unified
.arm
.arch armv7-a
.arch_extension idiv
.text
.global prefix
prefix:
    add ip, pc, #1
    bx ip
.thumb
    uxth r4, r8
    movs r0, r5
    beq allocate
    blx orig_strlen
allocate:
    adds r0, #8
    bic r0, r0, #7
    sub sp, sp, r0
    add r6, sp, #8
    blx micros
    mov r9, r0
    blx millis
    ldr r1, =1000000
    sdiv r3, r9, r1
    mls r3, r3, r1, r9
    mov r1, #1000
    sdiv r2, r0, r1
    cmp r5, #0
    beq unnamed
    cmp r3, #0
    bmi fallback
    cmp r2, r1
    bhs fallback
    ldr r0, =0x5145535b
    str r0, [r6]
    movs r0, #58
    strb r0, [r6, #4]
    movs r0, #46
    strb r0, [r6, #8]
    movs r1, #14
    mov ip, #10
digits:
    udiv r0, r3, ip
    mls r3, r0, ip, r3
    adds r3, #48
    strb r3, [r6, r1]
    mov r3, r0
    subs r1, #1
    cmp r1, #8
    itt eq
    moveq r1, #7
    moveq r3, r2
    cmp r1, #4
    bne digits
    movs r0, #32
    cmp r2, #100
    it lo
    strblo r0, [r6, #5]
    cmp r2, #10
    it lo
    strblo r0, [r6, #6]
    movs r0, #93
    strb r0, [r6, #15]
    movs r0, #40
    strb r0, [r6, #16]
    add r1, r6, #17
copyname:
    ldrb r0, [r5], #1
    strb r0, [r1], #1
    cmp r0, #0
    bne copyname
    strb r0, [r1, #1]
    movs r0, #41
    strb r0, [r1, #-1]
    movs r0, #32
    strb r0, [r1]
    b prefix_done
fallback:
    ldr.w r1, prefix + (0x8016b0f8 - 0x8016aeac)
    str r5, [sp]
    b format
    .ltorg
.global first_end
first_end:
    .org 0x8016b03c - 0x8016aeac
unnamed:
    cmp r4, #0
    ite eq
    ldreq.w r1, prefix + (0x8016b114 - 0x8016aeac)
    ldrne.w r1, prefix + (0x8016b118 - 0x8016aeac)
format:
    mov r0, r6
    blx orig_sprintf
prefix_done:
    cbz r4, leave
    ldr.w r5, prefix + (0x8016b0fc - 0x8016aeac)
    ldr.w r9, prefix + (0x8016b100 - 0x8016aeac)
    sub.w r1, r5, #0xeb0
    subs r1, #8
    ldr r0, [r1]
    movw r3, #5000
    adds r0, #1
    cmp r0, r3
    it hi
    movhi r0, #0
    str r0, [r1]
    add r0, r0, r0, lsl #1
    add r0, r9, r0, lsl #7
    mov r1, r6
    sub r2, fp, #416
    addw ip, r0, #383
copy:
    cmp r0, ip
    beq terminate
    ldrb r3, [r1], #1
    cbnz r3, emit
    cbz r2, terminate
    movs r3, #32
    mov r1, r2
    movs r2, #0
emit:
    strb r3, [r0], #1
    b copy
terminate:
    movs r3, #0
    strb r3, [r0]
    .balign 4
leave:
    bx pc
    nop
.arm
    cmp r4, #0
    beq console
    b mirror
.global second_end
second_end:
    .org 0x8016b0ac - 0x8016aeac
.global progress
progress:
    ldrb ip, [r0, #8]
    cmp ip, #0
    bne logger
    ldr ip, progress + (0x8016b108 - 0x8016b0ac)
    ldr ip, [ip]
    cmp ip, #2
    bhs logger
    ldr ip, progress + (0x8016b108 - 0x8016b0ac)
    ldr ip, [ip, #8]
    cmp ip, #2
    bxlo lr
    b logger
