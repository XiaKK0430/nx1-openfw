/* NX1 r119b ARM-state CBackend_EpOtf_CS patches (ContiHigh CS0 repeat 4 -> 2).
 *
 * Four in-place allowlisted slices:
 *   1) [0x801089bc, 0x801089c0): mov r5, #2
 *   2) [0x80108a84, 0x80108a88): mov r3, #21
 *   3) [0x80108be8, 0x80108c38): keep exact DebugMessage + cs1_step = (cs1_total + 1) >> 1
 *   4) [0x80108f48, 0x80108f4c): mov r1, r2 (stop CS0 at done=1, stop CS1 at done=2)
 */
.syntax unified
.arm
.arch armv7-a
.text
.global cs0_ep
cs0_ep:
    mov   r5, #2
.global ep_s1_end
ep_s1_end:

    .org  0x80108a84 - 0x801089bc
    mov   r3, #21
.global ep_s2_end
ep_s2_end:

    .org  0x80108be8 - 0x801089bc
    add   r0, sp, #20
    ldm   r0, {r1, r2, r3, ip}
    stm   sp, {r1, r2, r3, ip}
    bl    seq_get_instance
    mov   r1, #0x10000003
    ldr   r2, cs0_ep + (0x80108c5c - 0x801089bc)
    ldr   r3, cs0_ep + (0x80108c64 - 0x801089bc)
    bl    seq_debug_message
    add   ip, sp, #20
    ldm   ip, {r0, r1, r2, r3}
    mul   ip, r2, r3
    mov   r2, r0
    mov   r3, r0
    add   r0, ip, #1
    lsr   r0, r0, #1
    b     ep_join
    nop
    nop
    nop
    nop
.global ep_s3_end
ep_s3_end:

    .org  0x80108f48 - 0x801089bc
    mov   r1, r2
.global ep_s4_end
ep_s4_end:
