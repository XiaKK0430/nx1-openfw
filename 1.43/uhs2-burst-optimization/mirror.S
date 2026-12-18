.syntax unified
.arch armv7-a
.text
.thumb
.global mirror
.thumb_func
mirror:
.Lcopy:
    ldr.n r3, mirror + (0x8016b108 - 0x8016af68)
    ldr r3, [r3]
    cmp r4, r3
    bhi.n .Lreturn
    ldr r3, [r7, #12]
    subw r1, r5, #3768
    ldr r1, [r1]
    adds r3, #1
    cmp.w r3, #2000
    it hi
    movhi r3, #0
    str r3, [r7, #12]
    add r1, r1, r1, lsl #1
    add r1, r9, r1, lsl #7
    subs r2, r0, r1
    ldr.n r0, mirror + (0x8016b10c - 0x8016af68)
    add r3, r3, r3, lsl #1
    add r0, r0, r3, lsl #7
    cmp.w r2, #384
    bhs changed_slot
    adds r2, #1
    blx orig_memcpy
.Lreturn:
    b leave
changed_slot:
    mov r2, r1
    ldr.n r1, mirror + (0x8016b110 - 0x8016af68)
    blx orig_sprintf
    b leave
.global mirror_end
mirror_end:
    .org 0x8016b09c - 0x8016af68
.global dispatch
dispatch:
    cbz r4, leave
    b.n .Lcopy
leave:
    bx pc
    nop
.arm
    b console
    nop
