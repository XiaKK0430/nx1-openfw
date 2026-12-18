/* A7 MakerNote staging, only the two fixed transfers in this routine.
 * Original getter at 802ba3c4 returns 0534, plus 2148 = 267c.
 * Keep both processing calls, the original short memcpy, method and tail.
 */
.syntax unified
.arm
.arch armv7-a
.text
.global mn
mn:
    push {r0,r1,r4,lr}
    cmp r1,#0
    popeq {r0,r1,r4,pc}
    mov r4,r0
    movw r0,#0x267c
    add r0,r1,r0
    mov r1,r2
    movw r2,#0x52e
    bl orig_memcpy
    ldm sp,{r0,r1}
    add r0,r0,#4
    bl fixed_copy
    mov r0,r4
    bl process1
    mov r0,r4
    bl process2
    ldr r0,[sp,#4]
    add r1,r4,#4
    bl fixed_copy
    bl query
    ldr r3,[r0]
    mov r1,#0x73
    ldr r3,[r3,#0xc]
    blx r3
    cmp r0,#0
    popne {r1,r2,r4,pc}
    pop {r0,r1,r4,lr}
    b tail
fixed_copy:
    movw r2,#0x9770
    orr r3,r0,r1
    ands r3,r3,#3
    subeq r3,r0,r1
    // Unaligned or dst within the unread source (incl identical addresses).
    cmp r3,r2
    blo orig_memcpy
    lsr r2,r2,#2
    b burst_copy32
.global end_mn
end_mn:
