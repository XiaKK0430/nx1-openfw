.syntax unified
.arch armv7-a
.arm
.text
.balign 4
.global slog_cc_r2y_start, slog_cc_mul_norm128, slog_r2y_bt709_exact, slog_cc_r2y_end

@ Placed in verified all-zero cave 0x8000E674..0x8000E748 (212 bytes available).

slog_cc_r2y_start:

@ ---------------------------------------------------------------------------
@ 1. Exact CC Row-Sum Normalization (row_sum == 128 across all 3 rows)
@    Called via BL from cc_gamut_apply (0x8000e0f0, 0x8000e110, 0x8000e130).
@ ---------------------------------------------------------------------------
slog_cc_mul_norm128:
    push  {r4, lr}                  @ 8B -> preserves 8-byte AAPCS stack alignment
    mov   r4, r0                    @ r4 = out int16_t[9] scratch buffer
    bl    0x80384e8c                @ compute (gamut_q8 * stock_cc_q7 + 128) >> 8
    ldrsh r1, [r4, #2]              @ m01
    ldrsh r2, [r4, #4]              @ m02
    add   r1, r1, r2
    rsb   r1, r1, #128              @ m00 = 128 - (m01 + m02)
    strh  r1, [r4, #0]
    ldrsh r0, [r4, #6]              @ m10
    ldrsh r2, [r4, #10]             @ m12
    add   r0, r0, r2
    rsb   r0, r0, #128              @ m11 = 128 - (m10 + m12)
    strh  r0, [r4, #8]
    ldrsh r0, [r4, #12]             @ m20
    ldrsh r1, [r4, #14]             @ m21
    add   r0, r0, r1
    rsb   r0, r0, #128              @ m22 = 128 - (m20 + m21)
    strh  r0, [r4, #16]
    pop   {r4, pc}

@ ---------------------------------------------------------------------------
@ 2. Exact Unboosted ITU-R BT.709 Full-Range R2Y Chroma Rows for S-Log2/3 & HLG
@    Called via BL from 0x803866e8 (replacing `bl 0x804d9718` in Movie R2Y 0x80386560).
@ ---------------------------------------------------------------------------
slog_r2y_bt709_exact:
    push  {r4, lr}                  @ 8B -> preserves 8-byte AAPCS stack alignment
    mov   r4, r0                    @ r4 = r6 + 76 (&R2Y.Cb_R)
    bl    0x804d9718                @ run stock memcpy first (100% stock for Original/Vivid/DR)
    bl    0x8000d900                @ ei_delta: EQ iff Movie active && Gamma in {3, 4, 5}
    popne {r4, pc}
    mov   r0, r4
    adr   r1, .Lbt709_cbcr_q8
    mov   r2, #12
    bl    0x804d9718                @ alignment-safe copy of [-29,-99,128, 128,-116,-12]
    pop   {r4, pc}

.balign 4
.Lbt709_cbcr_q8:
    .short -29, -99, 128, 128, -116, -12

slog_cc_r2y_end:
