.syntax unified
.arch armv7-a
.arm
.text
.balign 4
.global pass_color_range_to_hal, pass_color_range_to_hal_end

@ Placed in verified all-zero tail cave 0x4fcfc..0x4fd10 of libmmfcore.so
@ (extending LOAD0 p_filesz/p_memsz from 0x4fcfc -> 0x4fd0c within the 0x50000 page).
@ Detoured from cMmfVideoEncoder::ProcessMetadata at 0x37e98 (`strb r3, [r4, #0x108]`).
@ r2 is dead at 0x37e98 (next call is GetBaseTimeScale at 0x37eac).
@ Writes m_videoInfo.color_range ([r4, #0x78]: 0..2=Stock, 3=S-Log2/3, 4=HLG) into
@ unused struct alignment padding byte tVideoCodecConfig+0x1d ([r4, #0x109]),
@ which cHalHevcVideoEncoder::Configure copies verbatim into [this, #0x49].
pass_color_range_to_hal:
    strb  r3, [r4, #0x108]
    ldrb  r2, [r4, #0x78]
    strb  r2, [r4, #0x109]
    b     0x37e9c
pass_color_range_to_hal_end:
