.syntax unified
.arch armv7-a
.arm
.text
.balign 4
.global set_hevc_enc_mode_r28, set_hevc_enc_mode_r28_end

@ In-place replacement for cHalHevcVideoEncoder::SetHevcEncMode (0x2d8b4..0x2da0c, 344B).
@ Preserves exact stock stack frame ({r4, lr} + 16B) for .ARM.exidx compatibility.
@ For non-Log modes (color_range != 3), produces 100% bit-identical d5_hevc_enc_params
@ and return value across all gop_type, resolution, and framerate combinations.
@ For S-Log2/S-Log3 (color_range == 3 at [this, #0x49], forwarded from libmmfcore.so):
@   - h_CB_QP_Offset = 0, h_CR_QP_Offset = 0 (removes stock +1 chroma QP penalty; 0 avoids enc_m4 5-bit sign bug)
@   - h_DBLK_Beta_OffsetDiv2 = 4 (+8), h_DBLK_TC_OffsetDiv2 = 4 (+8) (legal unsigned 0..6; activates H.265 Table 8-10 low-QP deblocking down to QP=8)
@   - slice_qp (h_Init_QP) -= 4 when >= 16 (4K 20->16, FHD/HD IPP/AI 24->20, IBP 25->21; also lowers enc_m4 rc_clip_max_qp = init_qp + 17)
set_hevc_enc_mode_r28:
    push   {r4, lr}
    sub    sp, sp, #16
    mov    r4, r0

    mov    r1, #3
    mov    r2, #2
    mov    r3, #1
    str    r1, [r4, #0x134]         @ h_DBLK_Beta_OffsetDiv2 = 3
    str    r2, [r4, #0x138]         @ h_DBLK_TC_OffsetDiv2   = 2
    str    r3, [r4, #0x13c]         @ h_CB_QP_Offset         = 1
    str    r3, [r4, #0x140]         @ h_CR_QP_Offset         = 1

    ldr    r2, [r4, #0x6c]          @ gop_type
    cmp    r2, #0
    beq    .Lgop_ipp
    cmp    r2, #1
    beq    .Lgop_ibp
    cmp    r2, #2
    beq    .Lgop_alli

    ldrh   ip, [r4, #0x82]
    b      .Lapply_log_tuning

.Lgop_ipp:
    ldr    r0, [r4, #0x64]          @ frame_width
    ldrh   ip, [r4, #0x80]          @ framerate
    cmp    r0, #2560
    movhs  r0, #20
    movlo  r0, #24
    strb   r0, [r4, #0x84]          @ slice_qp
    strb   r3, [r4, #0x70]          @ gop_size = 1
    str    r3, [r4, #0x74]          @ enc_mode = 1 (LDLC)
    str    r3, [r4, #0x88]          @ me_8x8_off = 1
    str    r3, [r4, #0x8c]          @ md_mrg_search_level = 1
    lsr    ip, ip, #1               @ intra_period = fps / 2
    cmp    ip, #49
    lsrhi  ip, ip, #1               @ halve again if > 49 (e.g., 120p -> 30)
    strh   ip, [r4, #0x82]
    b      .Lapply_log_tuning

.Lgop_ibp:
    ldrh   r0, [r4, #0x80]          @ framerate
    str    r1, [r4, #0x74]          @ enc_mode = 3 (RALC)
    str    r3, [r4, #0x88]          @ me_8x8_off = 1
    str    r3, [r4, #0x8c]          @ md_mrg_search_level = 1
    mov    r1, #25
    strb   r1, [r4, #0x84]          @ slice_qp = 25
    mov    r1, #4
    strb   r1, [r4, #0x70]          @ gop_size = 4
    subs   ip, r0, #1
    addmi  ip, r0, #6
    ubfx   ip, ip, #3, #16
    lsl    ip, ip, #2
    add    ip, ip, #5
    uxth   ip, ip
    strh   ip, [r4, #0x82]
    b      .Lapply_log_tuning

.Lgop_alli:
    mov    r0, #24
    strb   r3, [r4, #0x70]          @ gop_size = 1
    str    r3, [r4, #0x74]          @ enc_mode = 1
    str    r3, [r4, #0x88]          @ me_8x8_off = 1
    str    r3, [r4, #0x8c]          @ md_mrg_search_level = 1
    strh   r3, [r4, #0x82]          @ intra_period = 1
    strb   r0, [r4, #0x84]          @ slice_qp = 24
    mov    ip, #1

.Lapply_log_tuning:
    ldrb   r3, [r4, #0x49]          @ tVideoCodecConfig+0x1d (color_range: 3 = S-Log2/3)
    cmp    r3, #3
    bne    .Lfinish
    mov    r1, #4
    mov    r2, #0
    str    r1, [r4, #0x134]         @ h_DBLK_Beta_OffsetDiv2 = 4 (+8)
    str    r1, [r4, #0x138]         @ h_DBLK_TC_OffsetDiv2   = 4 (+8)
    str    r2, [r4, #0x13c]         @ h_CB_QP_Offset         = 0
    str    r2, [r4, #0x140]         @ h_CR_QP_Offset         = 0
    ldrb   r3, [r4, #0x84]
    cmp    r3, #16
    subhs  r3, r3, #4
    strbhs r3, [r4, #0x84]

.Lfinish:
    str    ip, [r4, #0x170]         @ m_intraPeriod = intra_period
    ldr    r0, [r4, #0x74]          @ return enc_mode
    add    sp, sp, #16
    pop    {r4, pc}

set_hevc_enc_mode_r28_end:
