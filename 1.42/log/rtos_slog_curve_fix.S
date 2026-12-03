.syntax unified
.arm
.text
.global slog_neg_x_step, slog_neg_x_end

@ Placed at 0x8000d878 (inside verified 36B zero padding 0x8000d878..0x8000d89b)
@ Entered via branch from 0x8000e064 (displacing `ldr r3, [sp, #0x150]`).
@ Sets negative sub-black X step = 1 (X[0..2] = [-3, -2, -1]) for S-Log2/3 (sb in {3, 4})
@ so C1 spline fitter 0x80390c40 does not halve m_prev across the flat sub-black clamp,
@ while preserving HLG (sb == 5) X[1] = 2 (X[0..2] = [-6, -4, -2]) verbatim.
slog_neg_x_step:
    cmp   sb, #5
    ldreq r3, [sp, #0x150]
    movne r3, #1
    b     0x8000e068

slog_neg_x_end:
