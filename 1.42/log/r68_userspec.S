.syntax unified
.arm
.text

/* ============================================================================
 * R68 libuser-spec.so extension — appended at VA 0x401d0 (file 0x381d0)
 * Adds keys:
 *   0x22b — Log Sharpness (0..14 -> UI -7..+7, default 0 = -7 off) @ bss_22b_sym (0x3ccb4)
 *   0x22c — Log Settings parent container (always 0)               @ bss_22c_sym (0x3ccbc)
 * Chains all other keys to existing R45 0x22a handlers (0x40118 / 0x4015c / 0x40190).
 * ============================================================================ */

.global point_menu_r68, set_value_r68, default_r68

point_menu_r68:
    movw  ip, #0x22b
    cmp   r0, ip
    bne   10f
    ldr   r0, bss_22b_pic
1:  add   r0, pc, r0
    ldr   r2, [r0, #4]
    cmp   r2, #0
    moveq r2, #0
    streq r2, [r0]
    moveq r2, #1
    streq r2, [r0, #4]
    ldr   r2, [r0]
    cmp   r2, #14
    movhi r2, #0
    strhi r2, [r0]
    bx    lr
10:
    movw  ip, #0x22c
    cmp   r0, ip
    bne   0x40118                   @ chain to R45 point_menu_22a
    ldr   r0, bss_22c_pic
2:  add   r0, pc, r0
    mov   r2, #0
    str   r2, [r0]
    bx    lr

bss_22b_pic:
    .word bss_22b_sym - (1b + 8)
bss_22c_pic:
    .word bss_22c_sym - (2b + 8)

set_value_r68:
    movw  ip, #0x22b
    cmp   r0, ip
    bne   20f
    cmp   r1, #14
    movhi r1, #0
    ldr   r2, bss_22b_set_pic
3:  add   r2, pc, r2
    str   r1, [r2]
    mov   r3, #1
    str   r3, [r2, #4]
    mov   r0, #0
    bx    lr
20:
    movw  ip, #0x22c
    cmp   r0, ip
    bne   0x4015c                   @ chain to R45 set_value_22a
    mov   r0, #0                    @ 0x22c is read-only container (always 0)
    bx    lr

bss_22b_set_pic:
    .word bss_22b_sym - (3b + 8)

default_r68:
    movw  ip, #0x22b
    cmp   r0, ip
    moveq r0, #0
    bxeq  lr
    movw  ip, #0x22c
    cmp   r0, ip
    moveq r0, #0
    bxeq  lr
    b     0x40190                   @ chain to R45 default_22a
