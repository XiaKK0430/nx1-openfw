.syntax unified
.arm
.text
.global app_cave_start, slog_color_range_tail, tone_notifier_with_colr_sync
.global record_with_colr_sync, app_cave_end

app_cave_start:

@ Tail of VA 0x4d14a0 (file 0x4c94a0), entered at VA 0x4d1768 (file 0x4c9768)
@ Incoming: r0 = UI_Get_Value(0x229) (0=Stock, 1=S-Log2, 2=S-Log3, 3=HLG)
@           r5 = stock Luminance selector (0=BT.709, 1=SMPTE240M, 2=BT.601)
slog_color_range_tail:
    cmp   r0, #3
    movhi r3, #0                    @ unexpected (>3): fallback 0
    moveq r3, #4                    @ Tone == 3 (HLG): selector 4 -> VUI/nclc (9, 18, 1)
    movlo r3, #3                    @ Tone in {1, 2} (S-Log2/3): selector 3 -> VUI/nclc (2, 2, 1)
    cmp   r0, #0
    moveq r3, r5                    @ Tone == 0 (Original/Vivid/DR): preserve stock r5 (0..2)
    pop   {r0, r1, r2, pc}

@ Redirected from 0x4d1808 & 0x4d1814 (UI_Send_Message_Changed_Attributes for 0x1f7/0x229).
@ Queries real mmf_camcorder state via 0x1f9500 (bitmask 0xcc = states {2 READY, 3 PREPARE,
@ 6 PAUSED, 7 MOVIE_PREVIEW}; skips 0/1 NULL and 4/5 CAPTURING/RECORDING).
tone_notifier_with_colr_sync:
    push  {r4, lr}                  @ 8B -> preserves 8-byte AAPCS stack alignment
    bl    0x4d1820                  @ existing Gamma1f7 / Tone229 -> RTOS sync
    movs  r4, r0
    bmi   1f
    movw  r3, #0xe0d8
    movt  r3, #0x0053
    ldr   r0, [r3]                  @ g_hCamcorder (NULL iff camcorder not created)
    cmp   r0, #0
    beq   1f
    bl    0x1f9500                  @ get_camcorder_state() -> MM_CAMCORDER_STATE_* (0..7)
    cmp   r0, #8
    bhs   1f
    mov   r1, #0xcc                 @ states {2, 3, 6, 7}
    lsr   r1, r1, r0
    tst   r1, #1
    beq   1f
    movw  r0, #0x209                @ Luminance Level preference
    bl    0x22596c
    bl    0x1fd8c8                  @ commit updated "video-color-range" to mmf_camcorder
1:
    mov   r0, r4
    pop   {r4, pc}

@ Hooked via BL at 0x1fb1ac (replacing `bl 0xdcc7c` = mmf_camcorder_record inside 0x1fb0c0).
@ Guarantees every recording refreshes "video-color-range" immediately before record start,
@ even when Tone changed inside MENU while g_hCamcorder was NULL.
record_with_colr_sync:
    push  {r4, lr}
    mov   r4, r0
    cmp   r4, #0
    beq   2f
    movw  r0, #0x209
    bl    0x22596c
    bl    0x1fd8c8
2:
    mov   r0, r4
    pop   {r4, lr}
    b     0xdcc7c

app_cave_end:
