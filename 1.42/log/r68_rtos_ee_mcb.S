.syntax unified
.arm

/* ============================================================================
 * R68 RTOS Extensions — placed strictly inside already-allocated NR dead slots
 * inside SAFE_CAVE_RANGES (zero new caves, zero RomInfo/BSS conflicts):
 *   .r68_ee   @ 0x8000bbc4..0x8000bc24 (96 B cap) — CIpcEeD5 Log Sharpness LUT
 *   .r68_mcb1 @ 0x8000bc94..0x8000bce8 (84 B cap) — MCB 0x116b sharp_idx gates
 *   .r68_mcb2 @ 0x8000bd38..0x8000bd70 (56 B cap) — Stage-1 48b24 sharp_idx gate
 * ============================================================================ */

.section .r68_ee, "ax"
.global r68_ee_log_sharp, r68_ee_sl_lut, r68_ee_r9_lut
r68_ee_log_sharp:
    cmp   r2, #0
    beq   1f                        @ Original / Gamma C / DR / Still -> keep stock sl & r9
    movw  r0, #0x2f3d               @ g_log_sharp_idx @ 0x81dc2f3d (boot 0 = -7 off)
    movt  r0, #0x81dc
    ldrb  r1, [r0]
    cmp   r1, #14
    movhi r1, #0
    adr   r0, r68_ee_sl_lut
    ldrb  sl, [r0, r1]              @ sl in 10..20 (CIpcEeD5 LUT index)
    adr   r0, r68_ee_r9_lut
    ldrb  r9, [r0, r1]              @ r9 in 0..100 (CIpcEeD5 gain %)
1:
    pop   {r0, r1, r2, r3, ip, lr}
    cmp   r6, #10
    b     0x8039aee0

/* Sony Picture Profile Detail scale: UI -7..+7 (idx 0..14)
 * CIpcEeD5 gain multiplier = floor(ee_lut[sl] * r9 / 100) / 256.0
 *   idx  0 (-7): (10,   0) ->   0/256 = 0.00x (all EE gains zeroed, matches R67)
 *   idx  7 ( 0): (10, 100) -> 256/256 = 1.00x (exact stock Original)
 *   idx 14 (+7): (20, 100) -> 460/256 = 1.80x (exact stock hardware max)
 */
r68_ee_sl_lut:
    .byte 10, 10, 10, 10, 10, 10, 10, 10, 12, 14, 15, 17, 18, 19, 20
r68_ee_r9_lut:
    .byte  0, 14, 29, 43, 57, 71, 86,100,100,100,100,100,100,100,100
    .balign 4


.section .r68_mcb1, "ax"
.global r68_mcb_6b_entry_tail, r68_gate_ipc_sharp

/* Called via bl from 0x8000d338 in rtos_mcb_6b_entry (r3 = raw - 0x006b0000).
 * Stores sharp_idx = bits[7:4] (clamp >14 -> 0) into 0x81dc2f3d, masks r3 &= 0x0f. */
r68_mcb_6b_entry_tail:
    push  {r0, r1}
    ubfx  r0, r3, #4, #4
    cmp   r0, #14
    movhi r0, #0
    movw  r1, #0x2f3d
    movt  r1, #0x81dc
    strb  r0, [r1]
    and   r3, r3, #0x0f
    pop   {r0, r1}
    bx    lr

/* Jumped to from 0x8000d3fc in rtos_ipc_6b_gate (r1 = 0x81dc2f3c, r2 = sv, r3 = raw - 0x6b0000). */
r68_gate_ipc_sharp:
    strb  r2, [r1]                  @ [0x81dc2f3c] = sv
    ubfx  r2, r3, #4, #4
    cmp   r2, #14
    movhi r2, #0
    strb  r2, [r1, #1]              @ [0x81dc2f3d] = sharp_idx
    pop   {r1, r2}
    and   r3, r3, #0x0f
    b     0x8000d408


.section .r68_mcb2, "ax"
.global r68_gate_48b24_sharp

/* Jumped to from 0x8000d38c in rtos_mcb_48b24_6b_gate (ip = raw - 0x6b0000, r5 = tone <= 5). */
r68_gate_48b24_sharp:
    ubfx  r4, ip, #4, #4
    cmp   r4, #14
    movhi r4, #0
    push  {r0}
    movw  r0, #0x2f3d
    movt  r0, #0x81dc
    strb  r4, [r0]                  @ [0x81dc2f3d] = sharp_idx
    pop   {r0}
    ubfx  r4, ip, #8, #4            @ restore overwritten instruction
    b     0x8000d390
