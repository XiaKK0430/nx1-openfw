.syntax unified
.arm
.text
.global mmfcore_cave_start
.global mp4_colr_entry, mp4_colr_prim, mp4_colr_trc, mp4_colr_exit
.global tl_colr_entry, tl_colr_exit
.global patch_hvcc_slog_vui, stby_to_rec_colr_sync, mmfcore_cave_end

mmfcore_cave_start:

@ Detour from cMP4Writer::mp4_write_colr (0x22484: push {r4, r5, r6, lr})
mp4_colr_entry:
    push  {r4, r5, r6, r7, lr}      @ 20B + 4B pad + 0x10B frame = 40B (8-byte AAPCS aligned)
    sub   sp, sp, #4
    ldr   r7, [r1, #0x20]           @ track->color_range (0..2=Stock, 3=S-Log2/3, 4=HLG)
    b     0x22488

@ CICP colour_primaries selector (called from 0x2252c, 0x1a280); keeps exact 18-insn offset to 0x4f98c!
mp4_colr_prim:
    cmp   r7, #3
    moveq r1, #2                    @ S-Log2 / S-Log3: Unspecified (2)
    bne   mp4_colr_prim_other
    bx    lr

@ Epilogue detour from cMP4Writer::mp4_write_colr (0x2256c: pop {r4, r5, r6, lr})
mp4_colr_exit:
    add   sp, sp, #4
    pop   {r4, r5, r6, r7, lr}
    b     0x12ec4

@ Detour from cTimeLapseWriter::mp4_write_colr (0x1a1dc: push {r4, r5, lr})
tl_colr_entry:
    push  {r4, r5, r7, lr}          @ 16B + 4B pad + 0x14B frame = 40B (8-byte AAPCS aligned)
    sub   sp, sp, #4
    ldr   r7, [r1, #0x20]
    b     0x1a1e0

@ Epilogue detour from cTimeLapseWriter::mp4_write_colr (0x1a2ac: pop {r4, r5, lr})
tl_colr_exit:
    add   sp, sp, #4
    pop   {r4, r5, r7, lr}
    b     0x13d28

@ Called via BL from cMmfVideoEncoder::ProcessMetadata (0x37f24: ldr sl, [sp, #0x7c])
@ Address MUST remain 0x4f98c.
@   r4 = &m_videoInfo ([r4, #0x04] = codec, [r4, #0x20] = video-color-range: 3=S-Log2/3, 4=HLG)
@   r5 = downstream buffer status (>= 0 on valid allocation)
@   r8 = extraData.buf (hvcC configuration record)
@   [sp, #0x7c] = extraData.size (loaded into sl)
patch_hvcc_slog_vui:
    ldr   sl, [sp, #0x7c]
    cmp   r5, #0
    bxlt  lr
    ldr   ip, [r4, #0x04]
    cmp   ip, #0x0b                 @ HEVC codec == 0x0b
    bxne  lr
    ldr   ip, [r4, #0x20]
    sub   ip, ip, #3
    cmp   ip, #1                    @ selector in {3 (S-Log2/3), 4 (HLG)}
    bxhi  lr
    cmp   r8, #0
    bxeq  lr
    cmp   sl, #36
    bxlt  lr
    push  {r0-r7, r9, lr}           @ 40B -> strict 8-byte AAPCS alignment; [sp, #16] = entry r4
    ldrb  r0, [r8]                  @ HEVCDecoderConfigurationRecord.configurationVersion
    cmp   r0, #1
    bne   9f
    ldrb  r6, [r8, #22]             @ numOfArrays
    mov   r7, #23                   @ byte cursor inside hvcC
1:
    cmp   r6, #0
    beq   9f
    add   r1, r8, r7
    add   r7, r7, #3
    cmp   r7, sl
    bgt   9f
    ldrb  r4, [r1]
    and   r4, r4, #0x3f             @ array NAL_unit_type
    ldrb  r5, [r1, #1]
    ldrb  r1, [r1, #2]
    orr   r5, r1, r5, lsl #8        @ numNalus
2:
    cmp   r5, #0
    beq   8f
    add   r7, r7, #2
    cmp   r7, sl
    bgt   9f
    add   r0, r8, r7
    ldrb  r9, [r0, #-2]
    ldrb  r1, [r0, #-1]
    orr   r9, r1, r9, lsl #8        @ nalUnitLength
    add   r0, r7, r9
    cmp   r0, sl
    bgt   9f
    cmp   r9, #16
    blt   7f
    ldrb  r1, [r8, r7]
    ubfx  r1, r1, #1, #6
    cmp   r4, #33                   @ SPS NAL_unit_type == 33
    cmpeq r1, #33
    bne   7f
    @ Load last 7 bytes of SPS NAL at r0 = r8 + r7 + r9 - 7 into 56-bit BE (r1=hi24, r2=lo32)
    add   r0, r8, r0
    sub   r0, r0, #7
    ldrb  r1, [r0, #6]              @ final byte containing rbsp_stop_one_bit
    cmp   r1, #0
    beq   7f
    rbit  r3, r1
    clz   r3, r3                    @ r3 = t = ctz(last_byte) in 0..7
    mov   r1, #0
    mov   r2, #0
    mov   ip, #0
4:
    ldrb  lr, [r0, ip]
    lsl   r1, r1, #8
    orr   r1, r1, r2, lsr #24
    lsl   r2, r2, #8
    orr   r2, r2, lr
    add   ip, ip, #1
    cmp   ip, #7
    bne   4b
    @ Right-align VUI+rbsp_stop_one_bit by t bits into (ip:lr) (ARM LSL_reg by 32 yields 0 when t==0)
    rsb   ip, r3, #32
    lsr   lr, r2, r3
    orr   lr, lr, r1, lsl ip
    lsr   ip, r1, r3
    @ Fail-closed check of exact 42-bit DRIMeV VUI+stop signature 0x26e_0202_0201
    ubfx  ip, ip, #0, #10
    sub   ip, ip, #0x260
    cmp   ip, #0x0e
    bne   7f
    movw  ip, #0x0201
    movt  ip, #0x0202
    cmp   lr, ip
    bne   7f
    @ Selector 3 (S-Log2/3): (1,1,1)->(2,2,1) via XOR 0x06060000 << t
    @ Selector 4 (HLG):      (1,1,1)->(9,18,1) via XOR 0x10260000 << t
    ldr   ip, [sp, #16]
    ldr   ip, [ip, #0x20]
    cmp   ip, #4
    mov   lr, #0
    movteq lr, #0x1026
    movtne lr, #0x0606
    rsb   ip, r3, #32
    lsr   ip, lr, ip
    eor   r1, r1, ip
    lsl   ip, lr, r3
    eor   r2, r2, ip
    @ Store updated 7 BE bytes back into [r0..r0+6]
    mov   ip, #6
5:
    strb  r2, [r0, ip]
    lsr   r2, r2, #8
    orr   r2, r2, r1, lsl #24
    lsr   r1, r1, #8
    subs  ip, ip, #1
    bpl   5b
7:
    add   r7, r7, r9
    subs  r5, r5, #1
    bne   2b
8:
    subs  r6, r6, #1
    bne   1b
9:
    pop   {r0-r7, r9, pc}

mp4_colr_prim_other:
    cmp   r7, #4
    moveq r1, #9                    @ HLG: ITU-R BT.2020 (9)
    movne r1, #1                    @ Stock (0..2): BT.709 (1)
    bx    lr

@ CICP transfer_characteristics selector (called from 0x22538, 0x1a28c)
mp4_colr_trc:
    cmp   r7, #4
    moveq r1, #18                   @ HLG: ARIB STD-B67 / BT.2100 HLG (18)
    bxeq  lr
    b     mp4_colr_prim             @ r7==3 -> 2, else -> 1

@ Detour from cMmfRecorder::StbyToRecord (0x3e2a0: ldr sl, [r4, #0x130])
@ Copies m_param.color_range ([r4, #0xe8]) into m_colorRange ([r4, #0x1dc]),
@ matching cMmfRecorder::Record (0x3e56c..0x3e57c) for both normal and TimeLapse standby starts.
stby_to_rec_colr_sync:
    ldr   ip, [r4, #0xe8]
    str   ip, [r4, #0x1dc]
    ldr   sl, [r4, #0x130]
    b     0x3e2a4

mmfcore_cave_end:
