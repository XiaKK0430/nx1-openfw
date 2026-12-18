/* NX1 r119b ARM-state CBackend_Ipc_CS_Still::_StartCS patches.
 *
 * Two in-place allowlisted slices:
 *   1) [0x801dbc28, 0x801dbc2c): movne r2, #2 (ContiHigh target=2; HighISO moveq #3 untouched)
 *   2) [0x801dbc50, 0x801dbc98):
 *        - ContiHigh ([r4,#0xd44]!=0): cs0_total=2*cs0_step, cs1_step=(cs1_total+1)>>1
 *        - HighISO   ([r4,#0xd44]==0): cs0_total=3*cs0_step, cs1_step=cs1_total/3 (stock)
 */
.syntax unified
.arm
.arch armv7-a
.text
.global cs0_ipc
cs0_ipc:
    movne r2, #2
.global ipc_s1_end
ipc_s1_end:

    .org  0x801dbc50 - 0x801dbc28
    ldr   r6, [r6, #4]
    mul   r6, r6, r7
    ldrb  r1, [r4, #0xd44]
    cmp   r1, #0
    bne   .L_contihigh
    movw  r1, #0x5556
    movt  r1, #0x5555
    smull r0, r1, r1, r5
    sub   r1, r1, r5, asr #31
    b     .L_args
.L_contihigh:
    add   r1, r5, #1
    lsr   r1, r1, #1
.L_args:
    mov   r3, r5
    mov   r2, r6
    mov   r0, r7
    b     ipc_set_tile_call
    nop
    nop
.global ipc_s2_end
ipc_s2_end:
