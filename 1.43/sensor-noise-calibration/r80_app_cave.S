.syntax unified
.arch armv7-a
.arm

@ =============================================================================
@ R80 di-camera-app RX cave @ VA 0x4d2000 .. 0x4da000 (32 KiB verified RX load)
@ Extended .bss @ 0x65c380 .. 0x65ec00 (+0x2880 bytes over R68 0x65c380)
@
@ Preserves Release w/o Lens and R76 Video ISO unlock & Log floor reconciliation.
@ R80 v1.43: Sensor Noise Calibration (0x320) at LCD/EVF and HDMI Setup idx 24.
@   Capture (0x325): confirm 0x7e, then run combined mapping and bias capture.
@   Apply (0x326): No/Yes selector gated on readable paired calibration files.
@   Capture and both Apply directions run with a Busy popup and input locks.
@ =============================================================================

.equ BSS_LCD_NOLENS_CH,   0x0065c380   @ 2 * 36 = 0x48 B
.equ BSS_HDMI_NOLENS_CH,  0x0065c3d0   @ 2 * 36 = 0x48 B
.equ BSS_LCD_PM_SUB,      0x0065c420   @ 2 * 36 = 0x48 B
.equ BSS_HDMI_PM_SUB,     0x0065c470   @ 2 * 36 = 0x48 B

.equ BSS_LCD_CUSTOM_SM,   0x0065c4c0   @ 15 * 36 = 0x21c B
.equ BSS_LCD_CUSTOM_PA,   0x0065c6e0   @ 15 * 36 = 0x21c B
.equ BSS_LCD_CUSTOM_AUTO, 0x0065c900   @ 10 * 36 = 0x168 B
.equ BSS_LCD_CUSTOM_PRO1, 0x0065ca70   @ 11 * 36 = 0x18c B
.equ BSS_LCD_CUSTOM_PRO4, 0x0065cc00   @ 11 * 36 = 0x18c B
.equ BSS_LCD_CUSTOM_PRO6, 0x0065cd90   @ 11 * 36 = 0x18c B
.equ BSS_LCD_SETUP_29,    0x0065cf20   @ 29 * 36 = 0x414 B (staging for 28->29)

.equ BSS_HDMI_CUSTOM_SM,  0x0065d340   @ 15 * 36 = 0x21c B
.equ BSS_HDMI_CUSTOM_PA,  0x0065d560   @ 15 * 36 = 0x21c B
.equ BSS_HDMI_CUSTOM_AUTO,0x0065d780   @ 10 * 36 = 0x168 B
.equ BSS_HDMI_CUSTOM_PRO1,0x0065d8f0   @ 11 * 36 = 0x18c B
.equ BSS_HDMI_CUSTOM_PRO4,0x0065da80   @ 11 * 36 = 0x18c B
.equ BSS_HDMI_CUSTOM_PRO6,0x0065dc10   @ 11 * 36 = 0x18c B
.equ BSS_HDMI_SETUP_29,   0x0065dda0   @ 29 * 36 = 0x414 B (staging for 28->29)

.equ BSS_PM_RUNNING,      0x0065e1c0   @ u32
.equ BSS_PM_DFMS_INIT,    0x0065e1c4   @ u32
.equ BSS_PM_MODE,         0x0065e1c8   @ u32 (2=Capture, 3=Apply On, 4=Apply Off)
.equ BSS_PM_TID,          0x0065e1d0   @ pthread_t (8 B aligned)
.equ BSS_BIAS_APPLY_PEND, 0x0065e1d8   @ u32 (1 while idle callback pending after Depth-3 close)

@ R80 v1.43 extended .bss (merged 29-row Setup menu, 2 Depth-2 children)
.equ BSS_LCD_NOISE_SUB,   0x0065e200   @ 2 * 36 = 0x48 B  (Capture / Apply)
.equ BSS_HDMI_NOISE_SUB,  0x0065e250   @ 2 * 36 = 0x48 B
.equ BSS_LCD_BIAS_CH,     0x0065e2a0   @ 2 * 36 = 0x48 B  (No / Yes)
.equ BSS_HDMI_BIAS_CH,    0x0065e2f0   @ 2 * 36 = 0x48 B
.equ BSS_APPLY_TARGET,    0x0065e340   @ u32 (3=Apply On, 4=Apply Off)

@ Collision-free custom UI IDs
.equ ID_NOISE_PARENT,     0x00000320   @ Depth-1 expand parent ("Sensor Noise Calibration")
.equ ID_BIAS_CAPTURE,     0x00000325   @ Depth-2 action child 0 ("Capture Calibration Frames")
.equ ID_BIAS_APPLY,       0x00000326   @ Depth-2 radio child 1 ("Apply Noise Calibration": No/Yes)

.equ FN_US_GET_VALUE,     0x000db548   @ User_Spec_Get_Value@plt
.equ FN_ACCESS,           0x000db728   @ access@plt
.equ FN_PREF_SAVE,        0x000db8b4   @ pref_save@plt
.equ FN_PTHREAD_CREATE,   0x000dc16c   @ pthread_create@plt
.equ FN_DFMS_START_APP,   0x000dc394   @ dfms_start_app@plt
.equ FN_SYSTEM,           0x000dd390   @ system@plt
.equ FN_DFMS_START_IPCC,  0x000dd39c   @ dfms_start_ipcc@plt
.equ FN_DFMS_REG_APP,     0x000dd624   @ dfms_register_app_func@plt
.equ FN_SNPRINTF,         0x000dd810   @ snprintf@plt
.equ FN_G_IDLE_ADD,       0x000dde1c   @ g_idle_add@plt
.equ FN_PTHREAD_DETACH,   0x000dde58   @ pthread_detach@plt
.equ FN_OSD_GET_TEXT,     0x000e7eec   @ osd_get_text
.equ FN_GET_CUR_MODE,     0x001019b0   @ UI_Get_Current_Mode(bool)
.equ FN_MANAGE_MOVIE_STOP,0x00115f50   @ UI_Manage_Movie_Stop(eUS_REC_STOP_TYPE)
.equ FN_STOP_MOV_PREV_MNU,0x00117058   @ UI_Stop_Mov_Preview_Menu_State()
.equ FN_UI_SET_PWR_TMR,   0x0015aa2c   @ UI_Set_Power_Timer(const char*, int, bool)
.equ FN_UI_SET_MENU_GUI,  0x001e0ecc   @ UI_Set_Menu_Info_By_GUI(tag_MENU_INFO*)
.equ FN_UI_DISP_MANAGE,   0x001e1c24   @ UI_Display_Manage(item, a1, a2, a3, a4)
.equ FN_UI_STLCD_START,   0x001ed20c   @ UI_Status_Lcd_Start()
.equ FN_UI_TOUCH_LOCK,    0x001eeec8   @ UI_Set_Touch_Lock(bool)
.equ FN_UI_KEY_MASK,      0x001ef0e4   @ UI_Set_Key_Mask(int, int, const char*)
.equ FN_UI_KEY_UNMASK,    0x001ef338   @ UI_Set_Key_Unmask(int, int, const char*)
.equ FN_MM_CAM_REC_STBY,  0x001facc0   @ UI_Mm_Camcorder_Record_Stby()
.equ FN_IS_RECORDING,     0x001fc1a8   @ UI_Mm_Camcorder_Is_Recording()
.equ FN_GET_CAM_HANDLE,   0x0020a2c4   @ camera handle getter (reads 0x53e140)
.equ FN_MM_SET_USPEC,     0x0020bbdc   @ UI_Mm_Camera_Set_User_Spec(item, val)
.equ FN_UI_STLCD_SET_FW,  0x002166cc   @ UI_Devman_Status_Lcd_Set_Fw_Upgrade(int)
.equ FN_UI_GET_VALUE,     0x0022596c   @ UI_Get_Value(item)
.equ FN_UI_SET_VALUE,     0x00225ad0   @ UI_Set_Value(item, val)
.equ FN_UI_GET_ENABLE,    0x00225b54   @ UI_Get_Enable_Flag(item)
.equ FN_GUI_SET_SYS_VAL,  0x00368710   @ GUI_Set_System_Value(type, sub, item, val)
.equ FN_HDMI_GET_SVS,     0x003ce0a8   @ CAPPGUIHdmiMenuView::getSVS()
.equ FN_STOCK_ISO_SET,    0x004d1d00   @ stock_iso_set(item, val) -> UI_Set_Value_Capture_Menu

.equ FN_DFMS_CB0,         0x0021b27c
.equ FN_DFMS_CB1,         0x0021abbc
.equ FN_DFMS_CB2,         0x0021aa94
.equ FN_DFMS_CB3,         0x0021ae14
.equ FN_DFMS_CB4,         0x001f5a9c
.equ FN_DFMS_APP_CMD,     0x002ee128

.equ STR_STOCK_OFF,       0x00492d68   @ PICT_SETTINGS_FILE_NAME_OFF ("Off" / "关")
.equ STR_STOCK_ON,        0x00497bf0   @ PICT_SETTINGS_FILE_NAME_ON  ("On"  / "开")
.equ STR_STOCK_EXPAND,    0x00497594   @ stock "expand" marker
.equ ICON_STOCK_SUB,      0x003d3320   @ standard Off/On child icon

.section .r71_cave, "ax", %progbits
.balign 4

.global r71_post_ctor
.global r80_ui_get_value
.global r71_get_default_enable
.global r71_get_enable
.global r71_setup_ok_hook
.global r75_d1_expand_hook
.global r75_d2_click_hook
.global r80_hdmi_d1_ok_hook
.global r80_hdmi_d2_ok_hook
.global r71_gui_set_sys_hook
.global r73_is_common_confirm
.global r73_confirm_5ee_hook
.global r73_common_confirm_resp
.global r71_get_confirm_str
.global r71_confirm_title
.global r71_confirm_buttons
.global r71_confirm_style
.global r71_confirm_style_hdmi
.global r71_confirm_content
.global r71_get_msg_str
.global r71_msg_text
.global r71_msg_busy_check
.global r80_bias_apply_start_idle
.global r71_pm_worker
.global r71_pm_finish_idle
.global r76_is_video_ctx
.global r76_shared_video_tone
.global r76_iso_enable
.global r76_iso_dial
.global r76_reconcile_iso
.global r76_sync_22a_hook
.global r76_standby_enter_hook
.global r76_standby_restart_hook
.global r93_status_lcd_start_hook

@ -----------------------------------------------------------------------------
@ Helper: r71_copy_words(r0=dst, r1=src, r2=n_words) -> returns updated dst in r0
@ -----------------------------------------------------------------------------
r71_copy_words:
    cmp     r2, #0
    bxeq    lr
1:
    ldr     r3, [r1], #4
    str     r3, [r0], #4
    subs    r2, r2, #1
    bne     1b
    bx      lr

@ -----------------------------------------------------------------------------
@ Helper: r71_insert_row(r0=src, r1=dst, r2=old_cnt, r3=ins_idx, [sp]=tpl_ptr)
@ Copies old_cnt 36-byte (9-word) rows from src to dst, inserting tpl_ptr at ins_idx.
@ -----------------------------------------------------------------------------
r71_insert_row:
    push    {r4-r8, lr}
    mov     r4, r0                  @ src
    mov     r5, r1                  @ dst
    mov     r6, r2                  @ old_cnt
    mov     r7, r3                  @ ins_idx
    ldr     r8, [sp, #24]           @ tpl_ptr (6 regs pushed = 24 B)

    @ Part 1: copy ins_idx rows (ins_idx * 9 words)
    mov     r0, r5
    mov     r1, r4
    add     r2, r7, r7, lsl #3
    bl      r71_copy_words

    @ Part 2: insert 1 row (9 words) from tpl_ptr
    mov     r1, r8
    mov     r2, #9
    bl      r71_copy_words

    @ Part 3: copy remaining (old_cnt - ins_idx) rows from src + ins_idx*36
    sub     r3, r6, r7
    add     r2, r3, r3, lsl #3
    add     r1, r7, r7, lsl #3
    add     r1, r4, r1, lsl #2
    bl      r71_copy_words
    pop     {r4-r8, pc}

@ -----------------------------------------------------------------------------
@ 1) Post-constructor hook @ 0x39b6f0
@    Relocates LCD/EVF & HDMI Custom arrays + Setup arrays (28 -> 29 rows):
@      idx 24: Sensor Noise Calibration (0x320, 2 Depth-2 children:
@              0x325 Capture Calibration Frames,
@              0x326 Apply Noise Calibration [No/Yes])
@ -----------------------------------------------------------------------------
r71_post_ctor:
    push    {r4-r8, lr}
    sub     sp, sp, #8

    @ Populate RW child arrays for Release w/o Lens (LCD + HDMI)
    ldr     r0, =BSS_LCD_NOLENS_CH
    ldr     r1, =r71_nolens_children_tpl
    mov     r2, #18
    bl      r71_copy_words

    ldr     r0, =BSS_HDMI_NOLENS_CH
    ldr     r1, =r71_nolens_children_tpl
    mov     r2, #18
    bl      r71_copy_words

    @ R80t: Populate RW Depth-3 No/Yes child arrays for Apply Noise Calibration (LCD + HDMI)
    ldr     r0, =BSS_LCD_BIAS_CH
    ldr     r1, =r80_bias_apply_ch_tpl
    mov     r2, #18
    bl      r71_copy_words

    ldr     r0, =BSS_HDMI_BIAS_CH
    ldr     r1, =r80_bias_apply_ch_tpl
    mov     r2, #18
    bl      r71_copy_words

    @ Populate RW 2-row Depth-2 submenu arrays for Sensor Noise Calibration (LCD + HDMI)
    ldr     r0, =BSS_LCD_NOISE_SUB
    ldr     r1, =r80_lcd_noise_sub_tpl
    mov     r2, #18                 @ 2 * 9 words
    bl      r71_copy_words

    ldr     r0, =BSS_HDMI_NOISE_SUB
    ldr     r1, =r80_hdmi_noise_sub_tpl
    mov     r2, #18                 @ 2 * 9 words
    bl      r71_copy_words

    @ --- A) LCD / EVF Custom arrays (6 tables) ---
    ldr     r4, =r71_lcd_custom_reloc_table
    mov     r5, #6
    ldr     r6, =r71_lcd_nolens_row_tpl
    str     r6, [sp]
.Lreloc_lcd_custom:
    ldmia   r4!, {r0, r1, r2, r3}
    bl      r71_insert_row
    subs    r5, r5, #1
    bne     .Lreloc_lcd_custom

    ldr     r4, =r71_lcd_custom_slots
    mov     r5, #15
.Lupd_lcd_custom:
    ldmia   r4!, {r0, r1, r2}
    str     r1, [r0]
    str     r2, [r0, #4]
    subs    r5, r5, #1
    bne     .Lupd_lcd_custom

    @ --- B) LCD / EVF Setup array: 28 -> 29 (idx 24 = 0x320 Sensor Noise Calibration) ---
    ldr     r6, =r80_lcd_noise_parent_tpl
    str     r6, [sp]
    ldr     r0, =0x005d8388
    ldr     r1, =BSS_LCD_SETUP_29
    mov     r2, #28
    mov     r3, #24
    bl      r71_insert_row

    @ Update all 26 LCD / EVF Setup slots -> (29, BSS_LCD_SETUP_29)
    ldr     r4, =r71_lcd_setup_slots
    mov     r5, #26
    mov     r1, #29
    ldr     r2, =BSS_LCD_SETUP_29
.Lupd_lcd_setup:
    ldr     r0, [r4], #4
    str     r1, [r0]
    str     r2, [r0, #4]
    subs    r5, r5, #1
    bne     .Lupd_lcd_setup

    @ --- C) HDMI Custom arrays (6 tables) ---
    ldr     r4, =r71_hdmi_custom_reloc_table
    mov     r5, #6
    ldr     r6, =r71_hdmi_nolens_row_tpl
    str     r6, [sp]
.Lreloc_hdmi_custom:
    ldmia   r4!, {r0, r1, r2, r3}
    bl      r71_insert_row
    subs    r5, r5, #1
    bne     .Lreloc_hdmi_custom

    ldr     r4, =r71_hdmi_custom_slots
    mov     r5, #15
.Lupd_hdmi_custom:
    ldmia   r4!, {r0, r1, r2}
    str     r1, [r0]
    str     r2, [r0, #4]
    subs    r5, r5, #1
    bne     .Lupd_hdmi_custom

    @ --- D) HDMI Setup array: 28 -> 29 (idx 24 = 0x320 Sensor Noise Calibration) ---
    ldr     r6, =r80_hdmi_noise_parent_tpl
    str     r6, [sp]
    ldr     r0, =0x00603004
    ldr     r1, =BSS_HDMI_SETUP_29
    mov     r2, #28
    mov     r3, #24
    bl      r71_insert_row

    @ Update all 26 HDMI Setup slots -> (29, BSS_HDMI_SETUP_29)
    ldr     r4, =r71_hdmi_setup_slots
    mov     r5, #26
    mov     r1, #29
    ldr     r2, =BSS_HDMI_SETUP_29
.Lupd_hdmi_setup:
    ldr     r0, [r4], #4
    str     r1, [r0]
    str     r2, [r0, #4]
    subs    r5, r5, #1
    bne     .Lupd_hdmi_setup

    add     sp, sp, #8
    pop     {r4-r8, pc}
.ltorg

@ -----------------------------------------------------------------------------
@ 1b) R80 UI_Get_Value hook @ 0x22596c (replaces `push {r3, lr}`)
@     Returns 1 for ID_BIAS_APPLY (0x326) only when the bias, mapped readiness,
@     enable flag, and all three factory files are readable; otherwise returns 0.
@ -----------------------------------------------------------------------------
r80_ui_get_value:
    movw    r3, #ID_BIAS_APPLY
    cmp     r0, r3
    beq     .Lget_bias_apply
    push    {r3, lr}                @ replay displaced instruction
    b       0x00225970

.Lget_bias_apply:
    push    {r4, lr}
    ldr     r0, =str_bias_file
    mov     r1, #4                  @ R_OK
    bl      FN_ACCESS
    cmp     r0, #0
    bne     .Lget_bias_ret0
    ldr     r0, =str_mapped_ready
    mov     r1, #4
    bl      FN_ACCESS
    cmp     r0, #0
    bne     .Lget_bias_ret0
    ldr     r0, =str_bias_en_flag
    mov     r1, #4                  @ R_OK
    bl      FN_ACCESS
    cmp     r0, #0
    bne     .Lget_bias_ret0
    ldr     r0, =str_fac_vfpn
    mov     r1, #4
    bl      FN_ACCESS
    cmp     r0, #0
    bne     .Lget_bias_ret0
    ldr     r0, =str_fac_dpc
    mov     r1, #4
    bl      FN_ACCESS
    cmp     r0, #0
    bne     .Lget_bias_ret0
    ldr     r0, =str_fac_dpc2
    mov     r1, #4
    bl      FN_ACCESS
    cmp     r0, #0
    moveq   r0, #1
    movne   r0, #0
    pop     {r4, pc}
.Lget_bias_ret0:
    mov     r0, #0
    pop     {r4, pc}

@ -----------------------------------------------------------------------------
@ 2) Enable hooks @ 0x225c34 (UI_Get_Default_Enable_Flag) & 0x225b54 (UI_Get_Enable_Flag)
@ -----------------------------------------------------------------------------
r71_get_default_enable:
    ldr     r3, =0x000009d0
    cmp     r0, r3
    moveq   r0, #3
    bxeq    lr
    movw    r3, #ID_NOISE_PARENT
    cmp     r0, r3
    moveq   r0, #3                  @ bits 0..1 enabled (2 Depth-2 children)
    bxeq    lr
    movw    r3, #ID_BIAS_APPLY
    cmp     r0, r3
    moveq   r0, #3                  @ bits 0..1 enabled (No / Yes)
    bxeq    lr
    movw    r3, #ID_BIAS_CAPTURE
    cmp     r0, r3
    moveq   r0, #1                  @ direct-action submenu child enabled
    bxeq    lr
    push    {r3, lr}
    b       0x00225c38

r71_get_enable:
    ldr     r3, =0x000009d0
    cmp     r0, r3
    beq     .Len_nolens
    movw    r3, #ID_NOISE_PARENT
    cmp     r0, r3
    beq     .Len_noise_parent
    movw    r3, #ID_BIAS_CAPTURE
    cmp     r0, r3
    beq     .Len_pm_start
    movw    r3, #ID_BIAS_APPLY
    cmp     r0, r3
    beq     .Len_bias_apply
    push    {r3, lr}
    b       0x00225b58

.Len_nolens:
    push    {r4, lr}
    bl      FN_IS_RECORDING
    cmp     r0, #0
    movne   r0, #0
    moveq   r0, #3
    pop     {r4, pc}

.Len_noise_parent:
    push    {r4, lr}
    ldr     r3, =BSS_PM_RUNNING
    ldr     r3, [r3]
    cmp     r3, #0
    movne   r0, #0
    popne   {r4, pc}
    bl      FN_IS_RECORDING
    cmp     r0, #0
    movne   r0, #0
    moveq   r0, #3                  @ bits 0..1 enabled
    pop     {r4, pc}

.Len_pm_start:
    push    {r4, lr}
    ldr     r3, =BSS_PM_RUNNING
    ldr     r3, [r3]
    cmp     r3, #0
    movne   r0, #0
    popne   {r4, pc}
    bl      FN_IS_RECORDING
    cmp     r0, #0
    movne   r0, #0
    moveq   r0, #1
    pop     {r4, pc}

.Len_bias_apply:
    push    {r4, lr}
    ldr     r3, =BSS_PM_RUNNING
    ldr     r3, [r3]
    cmp     r3, #0
    bne     .Len_ret0
    bl      FN_IS_RECORDING
    cmp     r0, #0
    bne     .Len_ret0
    ldr     r0, =str_bias_file
    mov     r1, #4                  @ R_OK
    bl      FN_ACCESS
    cmp     r0, #0
    bne     .Len_ret0
    ldr     r0, =str_mapped_ready
    mov     r1, #4
    bl      FN_ACCESS
    cmp     r0, #0
    bne     .Len_ret0
    ldr     r0, =str_fac_vfpn
    mov     r1, #4
    bl      FN_ACCESS
    cmp     r0, #0
    bne     .Len_ret0
    ldr     r0, =str_fac_dpc
    mov     r1, #4
    bl      FN_ACCESS
    cmp     r0, #0
    bne     .Len_ret0
    ldr     r0, =str_fac_dpc2
    mov     r1, #4
    bl      FN_ACCESS
    cmp     r0, #0
    bne     .Len_ret0
    mov     r0, #3                  @ bits 0..1 (No & Yes) enabled
    pop     {r4, pc}
.Len_ret0:
    mov     r0, #0
    pop     {r4, pc}

@ -----------------------------------------------------------------------------
@ 3) Depth-1 & Depth-2 OK hooks (LCD/EVF + HDMI)
@ -----------------------------------------------------------------------------
r71_setup_ok_hook:
    movw    r3, #ID_NOISE_PARENT
    cmp     r4, r3
    beq     0x00310db8
    ldr     r3, =0x000009d0
    cmp     r4, r3
    beq     0x00310db8
    movw    r3, #0x1a3              @ replay displaced instruction
    b       0x00310610

r75_d1_expand_hook:
    movw    r1, #0x022c             @ R68 Log Settings
    cmp     r4, r1
    movw    r1, #ID_NOISE_PARENT    @ R80t Sensor Noise Calibration
    cmpne   r4, r1
    beq     0x00310844              @ transitGUI(STATE_MENU_DEPTH1_EXPAND = 0x28, 0)
    mov     r1, #0x29
    b       0x00310dd0

r75_d2_click_hook:
    movw    r0, #ID_BIAS_CAPTURE
    cmp     r5, r0
    bne     0x004d1558              @ R68 r68_d2_click_hook (incl. ID_BIAS_APPLY 0x326 -> Depth-3 No/Yes!)
    mov     r0, #5
    mov     r1, #2
    mov     r2, r5
    mov     r3, #0
    bl      FN_GUI_SET_SYS_VAL
    b       0x00347f64

@ R80t HDMI Depth-1 OK @ 0x327520 (replaces `movw r3, #0x401`):
@ routes 0x22c (Log) and 0x320 (Sensor Noise Calibration) -> HDMI STATE 0x37 expand!
r80_hdmi_d1_ok_hook:
    movw    r3, #0x022c
    cmp     r0, r3
    movw    r3, #ID_NOISE_PARENT
    cmpne   r0, r3
    beq     0x00327558              @ HDMI clear(3) + transitGUI(0x37, 0)
    movw    r3, #0x401              @ replay displaced instruction
    b       0x00327524

@ R80t HDMI Depth-1 Expand OK @ 0x321644 (replaces `push {r3, lr}`):
@ routes Capture Calibration Frames (0x325) -> GUI_Set_System_Value(5,2,0x325,0).
@ ID_BIAS_APPLY (0x326) falls through to stock 0x321648 -> HDMI Depth-3 No/Yes popup (STATE 0x38)!
r80_hdmi_d2_ok_hook:
    push    {r3, lr}
    bl      FN_HDMI_GET_SVS
    movw    r3, #ID_BIAS_CAPTURE
    cmp     r0, r3
    bne     0x00321648              @ stock HDMI Depth-3 popup
    mov     r2, r0
    mov     r0, #5
    mov     r1, #2
    mov     r3, #0
    bl      FN_GUI_SET_SYS_VAL
    mov     r0, #1
    pop     {r3, pc}

@ -----------------------------------------------------------------------------
@ 4) GUI_Set_System_Value hook @ 0x36891c (replaces `bl UI_Set_Menu_Info_By_GUI`)
@ -----------------------------------------------------------------------------
r71_gui_set_sys_hook:
    ldr     r1, [r0, #0]            @ type
    ldr     r2, [r0, #4]            @ subtype
    ldr     r3, [r0, #8]            @ item
    cmp     r1, #5
    cmpeq   r2, #2
    beq     .Lgui_group5
.Lgui_stock:
    b       FN_UI_SET_MENU_GUI

.Lgui_group5:
    ldr     ip, =0x000009d0
    cmp     r3, ip
    beq     .Lset_nolens
    movw    ip, #ID_BIAS_CAPTURE
    cmp     r3, ip
    beq     .Lclick_bias_cap
    movw    ip, #ID_BIAS_APPLY
    cmp     r3, ip
    beq     .Lset_bias_apply
    b       .Lgui_stock

.Lset_nolens:
    push    {r4, r5, r6, lr}
    ldr     r4, [r0, #12]
    cmp     r4, #1
    bhi     .Lret0
    bl      FN_IS_RECORDING
    cmp     r0, #0
    bne     .Lret0
    ldr     r0, =0x000009d0
    mov     r1, r4
    bl      FN_UI_SET_VALUE
    mov     r0, #0
    bl      FN_PREF_SAVE
    b       .Lret0

.Lset_bias_apply:
    push    {r4, r5, r6, lr}
    ldr     r4, [r0, #12]           @ val: 0 = No, 1 = Yes
    cmp     r4, #1
    bhi     .Lret0
    bl      FN_IS_RECORDING
    cmp     r0, #0
    bne     .Lret0
    ldr     r5, =BSS_PM_RUNNING
    ldr     r3, [r5]
    cmp     r3, #0
    bne     .Lret0
    ldr     r6, =BSS_BIAS_APPLY_PEND
    ldr     r3, [r6]
    cmp     r3, #0
    bne     .Lret0
    ldr     r0, =str_txn_state
    mov     r1, #0
    bl      FN_ACCESS
    cmp     r0, #0
    beq     .Lset_bias_apply_spawn
    movw    r0, #ID_BIAS_APPLY
    bl      r80_ui_get_value
    cmp     r0, r4
    beq     .Lret0

.Lset_bias_apply_spawn:
    ldr     r2, =BSS_APPLY_TARGET
    rsb     r3, r4, #4
    str     r3, [r2]
    mov     r3, #1
    str     r3, [r6]

    @ Lock power-off timer, keys, and touchscreen while Depth-3 closes via transitGUI
    ldr     r0, =str_pm_tag
    mov     r1, #1
    mov     r2, #1
    bl      FN_UI_SET_PWR_TMR
    mvn     r0, #0
    mov     r1, #0
    ldr     r2, =str_pm_tag
    bl      FN_UI_KEY_MASK
    mov     r0, #1
    bl      FN_UI_TOUCH_LOCK

    @ Pop up Busy spinner (0xca) & spawn worker on next idle AFTER Depth-3 closes
    ldr     r0, =r80_bias_apply_start_idle
    mov     r1, #0
    bl      FN_G_IDLE_ADD
    cmp     r0, #0
    bne     .Lret0
    @ Defensive fallback if g_idle_add failed
    mov     r3, #0
    str     r3, [r6]
    ldr     r0, =str_pm_tag
    mov     r1, #2
    mov     r2, #0
    bl      FN_UI_SET_PWR_TMR
    mov     r0, #0
    bl      FN_UI_TOUCH_LOCK
    mvn     r0, #0
    mov     r1, #0
    ldr     r2, =str_pm_tag
    bl      FN_UI_KEY_UNMASK
    b       .Lret0

.Lclick_bias_cap:
    push    {r4, r5, r6, lr}
    sub     sp, sp, #8
    ldr     r4, =BSS_PM_RUNNING
    ldr     r3, [r4]
    cmp     r3, #0
    bne     .Lret0_sp8
    bl      FN_IS_RECORDING
    cmp     r0, #0
    bne     .Lret0_sp8
    mov     r3, #0
    str     r3, [sp]
    mov     r0, #13
    mov     r1, #0x7e
    mov     r2, #0
    bl      FN_UI_DISP_MANAGE
.Lret0_sp8:
    add     sp, sp, #8
.Lret0:
    mov     r0, #0
    pop     {r4, r5, r6, pc}

@ -----------------------------------------------------------------------------
@ 4b) Capture confirm popup 0x7e response dispatch
@ -----------------------------------------------------------------------------
r73_is_common_confirm:
    bls     0x00154acc
    cmp     r0, #0x36               @ 0x7e - 0x48 -> Capture Calibration Frames
    beq     0x00154acc
    b       0x00154ba0

r73_confirm_5ee_hook:
    ldr     r1, [r0, #0]
    ldr     r2, [r0, #8]
    cmp     r1, #8
    bne     0x002c66a4
    cmp     r2, #0x7e
    beq     0x002e3780
    b       0x002c66a4

r73_common_confirm_resp:
    cmp     r5, #0x7e
    moveq   r4, #2                  @ mode 2 = Capture Calibration Frames (Phase 1 + Phase 2)
    beq     .Lpm_confirm_resp
    cmp     r5, #9                  @ replay displaced instruction
    b       0x002e43fc

.Lpm_confirm_resp:
    cmp     r7, #1                  @ choice: 1 = Yes/OK, 0 = No/Cancel
    bne     0x002e48c0

    ldr     r5, =BSS_PM_RUNNING
    ldr     r3, [r5]
    cmp     r3, #0
    bne     0x002e48c0
    mov     r3, #1
    str     r3, [r5]
    ldr     r5, =BSS_PM_MODE
    str     r4, [r5]

    @ Exit Movie Standby if active before DFMS capture
    movw    r0, #0x02c9
    bl      FN_UI_GET_VALUE
    cmp     r0, #1
    bne     .Lpm_chk_2cc
    bl      FN_STOP_MOV_PREV_MNU
    b       .Lpm_after_mov_exit
.Lpm_chk_2cc:
    movw    r0, #0x02cc
    bl      FN_UI_GET_VALUE
    cmp     r0, #1
    bne     .Lpm_after_mov_exit
    mov     r0, #6
    bl      FN_MANAGE_MOVIE_STOP
.Lpm_after_mov_exit:

    @ Inhibit auto power-off timer
    ldr     r0, =str_pm_tag
    mov     r1, #1
    mov     r2, #1
    bl      FN_UI_SET_PWR_TMR

    @ Mask all keys & touchscreen during operation
    mvn     r0, #0
    mov     r1, #0
    ldr     r2, =str_pm_tag
    bl      FN_UI_KEY_MASK
    mov     r0, #1
    bl      FN_UI_TOUCH_LOCK

    @ Show native Busy spinner popup 0xc7 (Combined Noise Calibration)
    mov     r3, #0
    str     r3, [sp]
    mov     r0, #12
    mov     r1, #0xc7
    mov     r2, #0
    bl      FN_UI_DISP_MANAGE

    ldr     r6, =BSS_PM_DFMS_INIT
    ldr     r3, [r6]
    cmp     r3, #0
    bne     .Lpm_spawn_thread
    bl      FN_GET_CAM_HANDLE
    mov     r5, r0
    cmp     r5, #0
    ble     .Lpm_spawn_fail

    mov     r0, #0
    ldr     r1, =FN_DFMS_CB0
    bl      FN_DFMS_REG_APP
    mov     r0, #1
    ldr     r1, =FN_DFMS_CB1
    bl      FN_DFMS_REG_APP
    mov     r0, #2
    ldr     r1, =FN_DFMS_CB2
    bl      FN_DFMS_REG_APP
    mov     r0, #3
    ldr     r1, =FN_DFMS_CB3
    bl      FN_DFMS_REG_APP
    mov     r0, #4
    ldr     r1, =FN_DFMS_CB4
    bl      FN_DFMS_REG_APP
    ldr     r0, =FN_DFMS_APP_CMD
    bl      FN_DFMS_START_APP
    mov     r0, r5
    bl      FN_DFMS_START_IPCC
    mov     r3, #1
    str     r3, [r6]

.Lpm_spawn_thread:
    ldr     r0, =BSS_PM_TID
    mov     r1, #0
    ldr     r2, =r71_pm_worker
    mov     r3, #0
    bl      FN_PTHREAD_CREATE
    cmp     r0, #0
    bne     .Lpm_spawn_fail
    ldr     r0, =BSS_PM_TID
    ldr     r0, [r0]
    bl      FN_PTHREAD_DETACH
    b       0x002e48c0

.Lpm_spawn_fail:
    mov     r0, #5                  @ Combined Cal Fail (0xc9)
    bl      r71_pm_finish_idle
    b       0x002e48c0

@ -----------------------------------------------------------------------------
@ 5) Background worker thread & GLib main-loop callbacks
@    idle code:
@      4 = Cal OK (0xc8),     5 = Cal Fail (0xc9)
@      6 = Apply On OK,      7 = Apply On Fail (0xcb)
@      8 = Apply Off OK,     9 = Apply Off Fail (0xcb)
@ -----------------------------------------------------------------------------
r80_bias_apply_start_idle:
    push    {r4, lr}
    sub     sp, sp, #8
    ldr     r3, =BSS_BIAS_APPLY_PEND
    mov     r2, #0
    str     r2, [r3]

    ldr     r4, =BSS_PM_RUNNING
    ldr     r3, [r4]
    cmp     r3, #0
    bne     .Lba_idle_ret0
    mov     r3, #1
    str     r3, [r4]
    ldr     r3, =BSS_APPLY_TARGET
    ldr     r3, [r3]
    ldr     r4, =BSS_PM_MODE
    str     r3, [r4]

    @ CRITICAL: UI_Key_Capture_Menu (0x2b0598) / UI_Key_HDMI_Menu (0x2a3004) calls
    @ UI_Set_Key_Unmask() right after Depth-3 onEventOK returns, scheduling an
    @ ecore_idler (0x1ece90) to wipe g_key_mask=0. Re-calling UI_Set_Key_Mask(-1,0)
    @ here invokes ecore_idler_del() to cancel that unmask idler and locks BOTH
    @ software keys/shutter/touch (0x53dc38=-1) and hardware touch (deviced)!
    mvn     r0, #0
    mov     r1, #0
    ldr     r2, =str_pm_tag
    bl      FN_UI_KEY_MASK
    mov     r0, #1
    bl      FN_UI_TOUCH_LOCK

    @ Show native Busy spinner popup 0xca ("正在应用底噪校准，请稍候...")
    mov     r3, #0
    str     r3, [sp]
    mov     r0, #12
    mov     r1, #0xca
    mov     r2, #0
    bl      FN_UI_DISP_MANAGE

    ldr     r0, =BSS_PM_TID
    mov     r1, #0
    ldr     r2, =r71_pm_worker
    mov     r3, #0
    bl      FN_PTHREAD_CREATE
    cmp     r0, #0
    bne     .Lba_spawn_fail
    ldr     r0, =BSS_PM_TID
    ldr     r0, [r0]
    bl      FN_PTHREAD_DETACH
.Lba_idle_ret0:
    mov     r0, #0                  @ G_SOURCE_REMOVE (run once)
    add     sp, sp, #8
    pop     {r4, pc}

.Lba_spawn_fail:
    mov     r0, #7                  @ Apply Fail (0xcb)
    bl      r71_pm_finish_idle
    b       .Lba_idle_ret0

r71_pm_worker:
    push    {r4, lr}
    ldr     r3, =BSS_PM_MODE
    ldr     r4, [r3]
    ldr     r0, =str_pm_cmd         @ mode 2: combined Phase 1 (VFPN+DPC) + Phase 2 (Bias)
    cmp     r4, #3
    ldreq   r0, =str_noise_apply_on_cmd
    cmp     r4, #4
    ldreq   r0, =str_noise_apply_off_cmd
    bl      FN_SYSTEM
    cmp     r0, #0
    moveq   r1, #0
    movne   r1, #1
    add     r1, r1, r4, lsl #1      @ code = mode*2 + (rc != 0)
    ldr     r0, =r71_pm_finish_idle
    bl      FN_G_IDLE_ADD
    mov     r0, #0
    pop     {r4, pc}

r71_pm_finish_idle:
    push    {r4, lr}
    sub     sp, sp, #8
    mov     r4, r0

    @ Close Busy popup (0xc0)
    mov     r3, #0
    str     r3, [sp]
    mov     r0, #12
    mov     r1, #0xc0
    mov     r2, #0
    bl      FN_UI_DISP_MANAGE

    @ Restore auto power-off timer
    ldr     r0, =str_pm_tag
    mov     r1, #2
    mov     r2, #0
    bl      FN_UI_SET_PWR_TMR

    @ Unlock hardware touch & unmask all keys
    mov     r0, #0
    bl      FN_UI_TOUCH_LOCK
    mvn     r0, #0
    mov     r1, #0
    ldr     r2, =str_pm_tag
    bl      FN_UI_KEY_UNMASK

    @ Clear running & pending flags
    ldr     r3, =BSS_PM_RUNNING
    mov     r2, #0
    str     r2, [r3]
    ldr     r3, =BSS_BIAS_APPLY_PEND
    str     r2, [r3]

    @ Redraw Depth-2 after capture success or either Apply result.
    cmp     r4, #4
    cmpne   r4, #6
    cmpne   r4, #7
    cmpne   r4, #8
    cmpne   r4, #9
    bne     .Lpm_fin_toast
    mov     r3, #0
    str     r3, [sp]
    mov     r0, #19
    mov     r1, #0
    mov     r2, #0
    bl      FN_UI_DISP_MANAGE

    @ Both successful Apply directions return to the menu without a toast.
    cmp     r4, #6
    cmpne   r4, #8
    beq     .Lpm_fin_done

.Lpm_fin_toast:
    mov     r3, #0
    str     r3, [sp]
    mov     r0, #12
    mov     r1, #0xc9
    cmp     r4, #4
    moveq   r1, #0xc8
    cmp     r4, #7
    cmpne   r4, #9
    moveq   r1, #0xcb
    mov     r2, #5
    bl      FN_UI_DISP_MANAGE

.Lpm_fin_done:
    mov     r0, #0
    add     sp, sp, #8
    pop     {r4, pc}

@ -----------------------------------------------------------------------------
@ 6) Native Capture Confirm Popup 0x7e hooks
@ -----------------------------------------------------------------------------
r71_get_confirm_str:
    cmp     r0, #0x7e
    ldreq   r0, =str_confirm_bias_name
    popeq   {r4, pc}
    b       0x0022cfc4

r71_confirm_title:
    cmp     r3, #0x7e
    ldreq   r0, =str_noise_cap_title
    bne     0x00330b04
    bl      FN_OSD_GET_TEXT
    mov     r1, r0
    b       0x00330b08

r71_confirm_buttons:
    cmp     r3, #0x7d               @ 0x7e - 1
    beq     0x00330fc8
    b       0x00331088

r71_confirm_style:
    cmp     r3, #0x7d
    beq     0x003312c4
    b       0x003312a8

r71_confirm_style_hdmi:
    cmp     r3, #0x7d
    beq     0x00331550
    b       0x00331530

r71_confirm_content:
    cmp     r3, #0x7d
    ldreq   r0, =str_noise_confirm_key
    bne     0x003327c4
    bl      FN_OSD_GET_TEXT
    mov     r3, r0
    mov     r0, r4
    mov     r1, r6
    ldr     r2, =str_fmt_s
    bl      FN_SNPRINTF
    b       0x003327c4

@ -----------------------------------------------------------------------------
@ 7) Native Notice/Busy Message Popup 0xc7..0xcb hooks
@ -----------------------------------------------------------------------------
r71_get_msg_str:
    cmp     r0, #0xc7
    ldreq   r0, =str_msg_bias_run_name
    popeq   {r4, pc}
    cmp     r0, #0xc8
    ldreq   r0, =str_msg_bias_done_name
    popeq   {r4, pc}
    cmp     r0, #0xc9
    ldreq   r0, =str_msg_bias_fail_name
    popeq   {r4, pc}
    cmp     r0, #0xca
    ldreq   r0, =str_msg_bias_apply_run_name
    popeq   {r4, pc}
    cmp     r0, #0xcb
    ldreq   r0, =str_msg_bias_apply_fail_name
    popeq   {r4, pc}
    b       0x0022c7fc

r71_msg_text:
    cmp     r3, #0xc7
    ldreq   r0, =str_noise_running_key
    beq     .Lmsg_loc
    cmp     r3, #0xc8
    ldreq   r0, =str_noise_done_key
    beq     .Lmsg_loc
    cmp     r3, #0xc9
    ldreq   r0, =str_noise_fail_key
    beq     .Lmsg_loc
    cmp     r3, #0xca
    ldreq   r0, =str_noise_apply_run_key
    beq     .Lmsg_loc
    cmp     r3, #0xcb
    ldreq   r0, =str_noise_apply_fail_key
    bne     0x003740fc
.Lmsg_loc:
    bl      FN_OSD_GET_TEXT
    mov     r7, r0
    b       0x003742e0

r71_msg_busy_check:
    cmp     r3, #0xc7
    cmpne   r3, #0xca
    beq     0x00374394
    b       0x003743bc
.ltorg

@ -----------------------------------------------------------------------------
@ 8) R76 Video Standby & Recording ISO Range + Log Minimum ISO Enforcement
@    (100% unchanged from R78)
@ -----------------------------------------------------------------------------
r76_is_video_ctx:
    push    {r1, r2, r3, r4, r5, lr}
    mov     r0, #0
    bl      FN_GET_CUR_MODE
    cmp     r0, #0x20
    beq     .Lr76_vctx_yes
    movw    r0, #0x0288
    bl      FN_UI_GET_VALUE
    mov     r4, r0
    cmp     r4, #6
    beq     .Lr76_vctx_yes
    movw    r0, #0x02c9
    bl      FN_UI_GET_VALUE
    cmp     r0, #1
    beq     .Lr76_vctx_yes
    cmp     r4, #1
    beq     .Lr76_vctx_no
    movw    r0, #0x02cc
    bl      FN_UI_GET_VALUE
    cmp     r0, #1
    cmpne   r0, #2
    cmpne   r0, #4
    moveq   r0, #1
    movne   r0, #0
    pop     {r1, r2, r3, r4, r5, pc}
.Lr76_vctx_no:
    mov     r0, #0
    pop     {r1, r2, r3, r4, r5, pc}
.Lr76_vctx_yes:
    mov     r0, #1
    pop     {r1, r2, r3, r4, r5, pc}

r76_shared_video_tone:
    push    {r1, r2, r3, lr}
    bl      r76_is_video_ctx
    cmp     r0, #0
    popeq   {r1, r2, r3, pc}
    movw    r0, #0x0229
    bl      FN_US_GET_VALUE
    pop     {r1, r2, r3, pc}

r76_get_22a_idx:
    push    {r1, lr}
    movw    r0, #0x022a
    bl      FN_US_GET_VALUE
    cmp     r0, #15
    movhi   r0, #9
    pop     {r1, pc}

r76_iso_enable:
    mov     r4, r0
    mov     r5, r2
    mov     r6, r3
    bl      r76_is_video_ctx
    cmp     r0, #0
    beq     .Lr76_en_done

    bl      r76_get_22a_idx
    ldr     r3, =r76_22a_d1_max_lut
    ldrb    r1, [r3, r0]
    add     r3, r0, #10

    movw    r2, #0x2e84
    cmp     r5, r2
    beq     .Lr76_en_hi_r1
    movw    r2, #0x2e88
    cmp     r5, r2
    moveq   r1, r3
    beq     .Lr76_en_hi_r1
    movw    r2, #0x2ee0
    cmp     r5, r2
    subeq   r1, r1, #2
    beq     .Lr76_en_hi_r1
    movw    r2, #0x2ee4
    cmp     r5, r2
    addeq   r1, r0, #8
    bne     .Lr76_en_low

.Lr76_en_hi_r1:
    mov     r2, #2
    lsl     r2, r2, r1
    sub     r2, r2, #1
    and     r4, r4, r2

.Lr76_en_low:
    movw    r0, #0x0229
    bl      FN_US_GET_VALUE
    sub     r0, r0, #1
    cmp     r0, #2
    bhi     .Lr76_en_store
    moveq   r1, #0x02
    movne   r1, #0x0e
    moveq   r3, #0x00
    movne   r3, #0x03
    movw    r2, #0x2e84
    cmp     r5, r2
    biceq   r4, r4, r1
    movw    r2, #0x2ee0
    cmp     r5, r2
    biceq   r4, r4, r3
    cmp     r0, #2
    moveq   r1, #0x0e
    movwne  r1, #0x3fe
    moveq   r3, #0x03
    movne   r3, #0xff
    movw    r2, #0x2e88
    cmp     r5, r2
    biceq   r4, r4, r1
    movw    r2, #0x2ee4
    cmp     r5, r2
    biceq   r4, r4, r3

.Lr76_en_store:
    str     r4, [r6, r5]
.Lr76_en_done:
    mov     r0, r4
    b       0x002d3084

r76_iso_dial:
    push    {r0, r7, r8, lr}
    mov     r7, r0
    bl      r76_is_video_ctx
    cmp     r0, #0
    beq     .Lr76_dial_pass

    movw    r0, #0x0229
    bl      FN_US_GET_VALUE
    sub     r0, r0, #1
    cmp     r0, #2
    movhi   r8, #1
    bhi     .Lr76_dial_max
    moveq   r3, #2
    movne   r3, #4
    moveq   r2, #4
    movne   r2, #10
    cmp     r7, #1
    moveq   r8, r3
    movne   r8, r2

.Lr76_dial_max:
    bl      r76_get_22a_idx
    cmp     r7, #1
    ldreq   r3, =r76_22a_d1_max_lut
    ldrbeq  r3, [r3, r0]
    addne   r3, r0, #10

    cmp     r7, #1
    moveq   r2, r6
    movne   r2, r5

    cmn     r2, #1
    beq     .Lr76_dial_pass
    cmp     r2, #0
    beq     .Lr76_dial_store

    cmp     r2, r8
    bhs     .Lr76_dial_hi_chk
    cmp     r4, #0
    moveq   r2, r8
    movne   r2, #0
    b       .Lr76_dial_store

.Lr76_dial_hi_chk:
    cmp     r2, r3
    bls     .Lr76_dial_store
    cmp     r4, #0
    bne     .Lr76_dial_clamp_hi
    pop     {r0, r7, r8, lr}
    b       0x00104dfc

.Lr76_dial_clamp_hi:
    mov     r2, r3

.Lr76_dial_store:
    cmp     r7, #1
    moveq   r6, r2
    movne   r5, r2

.Lr76_dial_pass:
    pop     {r0, r7, r8, lr}
    cmp     r6, #10
    b       0x00104ad0

r76_reconcile_iso:
    push    {r4-r10, lr}
    bl      r76_is_video_ctx
    cmp     r0, #0
    popeq   {r4-r10, pc}

    bl      r76_get_22a_idx
    ldr     r3, =r76_22a_d1_max_lut
    ldrb    r7, [r3, r0]
    add     r8, r0, #10

    movw    r0, #0x0229
    bl      FN_US_GET_VALUE
    sub     r0, r0, #1
    cmp     r0, #2
    movwhi  r5, #0x0101
    movthi  r5, #0x0000
    bhi     .Lr76_rec_d1
    movweq  r5, #0x0402
    movteq  r5, #0x0200
    movwne  r5, #0x0a04
    movtne  r5, #0x0802

.Lr76_rec_d1:
    mov     r9, #0
    mov     r4, #0
    mov     r10, #0

    uxtb    r6, r5
    mov     r0, #0xd1
    bl      FN_US_GET_VALUE
    cmp     r0, #1
    blo     .Lr76_rec_d2
    mov     r1, r0
    cmp     r1, r6
    movlo   r1, r6
    cmp     r1, r7
    movhi   r1, r7
    cmp     r1, r0
    beq     .Lr76_rec_d2
    mov     r4, r1
    orr     r9, r9, #1
    mov     r0, #0xd1
    bl      FN_STOCK_ISO_SET

.Lr76_rec_d2:
    ubfx    r6, r5, #8, #8
    mov     r0, #0xd2
    bl      FN_US_GET_VALUE
    cmp     r0, #1
    blo     .Lr76_rec_notify
    mov     r1, r0
    cmp     r1, r6
    movlo   r1, r6
    cmp     r1, r8
    movhi   r1, r8
    cmp     r1, r0
    beq     .Lr76_rec_notify
    mov     r10, r1
    orr     r9, r9, #2
    mov     r0, #0xd2
    bl      FN_STOCK_ISO_SET

.Lr76_rec_notify:
    cmp     r9, #0
    beq     .Lr76_rec_111
    movw    r0, #0x0110
    bl      FN_UI_GET_VALUE
    cmp     r0, #1
    beq     .Lr76_rec_notify_1ev
    tst     r9, #1
    movne   r0, #0xd1
    movne   r1, r4
    blne    FN_MM_SET_USPEC
    tst     r9, #2
    movne   r0, #0xd2
    movne   r1, r10
    blne    FN_MM_SET_USPEC
    b       .Lr76_rec_111
.Lr76_rec_notify_1ev:
    tst     r9, #2
    movne   r0, #0xd2
    movne   r1, r10
    blne    FN_MM_SET_USPEC
    tst     r9, #1
    movne   r0, #0xd1
    movne   r1, r4
    blne    FN_MM_SET_USPEC

.Lr76_rec_111:
    ubfx    r6, r5, #16, #8
    cmp     r6, #0
    beq     .Lr76_rec_112
    movw    r0, #0x0111
    bl      FN_US_GET_VALUE
    cmp     r0, r6
    bhs     .Lr76_rec_112
    movw    r0, #0x0111
    mov     r1, r6
    bl      FN_STOCK_ISO_SET
    movw    r0, #0x0111
    mov     r1, r6
    bl      FN_MM_SET_USPEC

.Lr76_rec_112:
    lsr     r6, r5, #24
    cmp     r6, #0
    beq     .Lr76_rec_done
    movw    r0, #0x0112
    bl      FN_US_GET_VALUE
    cmp     r0, r6
    bhs     .Lr76_rec_done
    movw    r0, #0x0112
    mov     r1, r6
    bl      FN_STOCK_ISO_SET
    movw    r0, #0x0112
    mov     r1, r6
    bl      FN_MM_SET_USPEC

.Lr76_rec_done:
    pop     {r4-r10, pc}

r76_sync_22a_hook:
    push    {r4, r5, r6, lr}
    bl      r76_reconcile_iso
    b       0x004d1a08

r76_standby_enter_hook:
    push    {r4, lr}
    bl      r76_reconcile_iso
    pop     {r4, lr}
    b       FN_MM_CAM_REC_STBY

r76_standby_restart_hook:
    push    {r4, lr}
    bl      FN_UI_SET_VALUE
    bl      r76_reconcile_iso
    pop     {r4, pc}

@ -----------------------------------------------------------------------------
@ 9) R93 Top Status LCD Firmware-Upgrade "1-2-3" Clear Hook @ 0x1584e8
@    hibernation.sh leaves MICOM latched in progress 3 ("1-2-3") after a FW
@    update; if first boot enters Date/Time wizard, USB, or Playback before
@    UI_Set_Boot_Mode_Value_And_Draw_Boot_Osd, LCD_FW_CLEAR (14) is never sent.
@    Sending LCD_FW_CLEAR right after UI_Status_Lcd_Start() guarantees "1-2-3"
@    is always cleared on every boot path (and auto-recovers already-stuck bodies).
@ -----------------------------------------------------------------------------
r93_status_lcd_start_hook:
    push    {r4, lr}
    bl      FN_UI_STLCD_START
    mov     r0, #14                 @ LCD_FW_CLEAR ({0x35, 14})
    bl      FN_UI_STLCD_SET_FW
    pop     {r4, pc}

@ -----------------------------------------------------------------------------
@ Literal pool & Read-only templates / relocation tables / strings
@ -----------------------------------------------------------------------------
.ltorg
.balign 4

r76_22a_d1_max_lut:
    .byte   4, 4, 4, 5, 5, 5, 6, 6, 6, 7, 7, 7, 8, 8, 8, 9
.balign 4

r71_nolens_children_tpl:
    .word   STR_STOCK_OFF, ICON_STOCK_SUB, 0, 0, 0, 0, 0, 0, 0
    .word   STR_STOCK_ON,  ICON_STOCK_SUB, 0, 0, 0, 0, 0, 0, 0

r80_bias_apply_ch_tpl:
    @ Child 0: No ("否", value 0)
    .word   str_noise_no,  ICON_STOCK_SUB, 0, 0, 0, 0, 0, 0, 0
    @ Child 1: Yes ("是", value 1)
    .word   str_noise_yes, ICON_STOCK_SUB, 0, 0, 0, 0, 0, 0, 0

r71_lcd_nolens_row_tpl:
    .word   str_nolens_title, 0, 0x000009d0, 2, BSS_LCD_NOLENS_CH, 0, 0, 0, str_nolens_help

r71_hdmi_nolens_row_tpl:
    .word   str_nolens_title, 0, 0x000009d0, 2, BSS_HDMI_NOLENS_CH, 0, 0, 0, str_nolens_help

@ R80t merged Depth-1 parent (Setup idx 24, directly after Sensor Cleaning):
@   "Sensor Noise Calibration", 2 Depth-2 children
r80_lcd_noise_parent_tpl:
    .word   str_noise_title, STR_STOCK_EXPAND, ID_NOISE_PARENT, 2, BSS_LCD_NOISE_SUB, 0, 0, 0, str_noise_help

r80_hdmi_noise_parent_tpl:
    .word   str_noise_title, STR_STOCK_EXPAND, ID_NOISE_PARENT, 2, BSS_HDMI_NOISE_SUB, 0, 0, 0, str_noise_help

@ R80 v1.43 2-row Depth-2 submenu:
@   Child 0: Capture Calibration Frames (0x325, direct action -> Phase 1 VFPN+DPC + Phase 2 Bias)
@   Child 1: Apply Noise Calibration    (0x326, radio No/Yes -> Depth-3)
r80_lcd_noise_sub_tpl:
    .word   str_noise_cap_title,   0, ID_BIAS_CAPTURE, 0, 0,               0, 0, 0, str_noise_cap_help
    .word   str_noise_apply_title, 0, ID_BIAS_APPLY,   2, BSS_LCD_BIAS_CH, 0, 0, 0, str_noise_apply_help

r80_hdmi_noise_sub_tpl:
    .word   str_noise_cap_title,   0, ID_BIAS_CAPTURE, 0, 0,                0, 0, 0, str_noise_cap_help
    .word   str_noise_apply_title, 0, ID_BIAS_APPLY,   2, BSS_HDMI_BIAS_CH, 0, 0, 0, str_noise_apply_help

@ 6 LCD / EVF Custom menu arrays
r71_lcd_custom_reloc_table:
    .word   0x005d78d8, BSS_LCD_CUSTOM_SM,   14, 12
    .word   0x005d7ad0, BSS_LCD_CUSTOM_PA,   14, 12
    .word   0x005d7cc8, BSS_LCD_CUSTOM_AUTO,  9,  7
    .word   0x005d7e0c, BSS_LCD_CUSTOM_PRO1, 10,  8
    .word   0x005d7f74, BSS_LCD_CUSTOM_PRO4, 10,  8
    .word   0x005d80dc, BSS_LCD_CUSTOM_PRO6, 10,  8

r71_lcd_custom_slots:
    .word   0x00513c28, 15, BSS_LCD_CUSTOM_SM
    .word   0x00513cb8, 15, BSS_LCD_CUSTOM_SM
    .word   0x00513b98, 15, BSS_LCD_CUSTOM_PA
    .word   0x00513b08, 10, BSS_LCD_CUSTOM_AUTO
    .word   0x00513d48, 11, BSS_LCD_CUSTOM_PRO1
    .word   0x005140a8, 11, BSS_LCD_CUSTOM_PRO1
    .word   0x00514138, 11, BSS_LCD_CUSTOM_PRO1
    .word   0x005141c8, 11, BSS_LCD_CUSTOM_PRO1
    .word   0x005142e8, 11, BSS_LCD_CUSTOM_PRO1
    .word   0x00514408, 11, BSS_LCD_CUSTOM_PRO1
    .word   0x00514498, 11, BSS_LCD_CUSTOM_PRO1
    .word   0x00514528, 11, BSS_LCD_CUSTOM_PRO1
    .word   0x00514258, 11, BSS_LCD_CUSTOM_PRO4
    .word   0x00514378, 11, BSS_LCD_CUSTOM_PRO6
    .word   0x005145b8, 11, BSS_LCD_CUSTOM_PRO6

r71_lcd_setup_slots:
    .word   0x00513b2c, 0x00513bbc, 0x00513c4c, 0x00513cdc
    .word   0x00513d6c, 0x00513db4, 0x00513dfc, 0x00513e44
    .word   0x00513e8c, 0x00513ed4, 0x00513f1c, 0x00513f64
    .word   0x00513fac, 0x00513ff4, 0x0051403c, 0x005140cc
    .word   0x0051415c, 0x005141ec, 0x0051427c, 0x0051430c
    .word   0x0051439c, 0x0051442c, 0x005144bc, 0x0051454c
    .word   0x005145dc, 0x0051466c

r71_hdmi_custom_reloc_table:
    .word   0x00602554, BSS_HDMI_CUSTOM_SM,   14, 12
    .word   0x0060274c, BSS_HDMI_CUSTOM_PA,   14, 12
    .word   0x00602944, BSS_HDMI_CUSTOM_AUTO,  9,  7
    .word   0x00602a88, BSS_HDMI_CUSTOM_PRO1, 10,  8
    .word   0x00602bf0, BSS_HDMI_CUSTOM_PRO4, 10,  8
    .word   0x00602d58, BSS_HDMI_CUSTOM_PRO6, 10,  8

r71_hdmi_custom_slots:
    .word   0x005205d0, 15, BSS_HDMI_CUSTOM_SM
    .word   0x00520660, 15, BSS_HDMI_CUSTOM_SM
    .word   0x00520540, 15, BSS_HDMI_CUSTOM_PA
    .word   0x005204b0, 10, BSS_HDMI_CUSTOM_AUTO
    .word   0x0051fe80, 11, BSS_HDMI_CUSTOM_PRO1
    .word   0x0051ffa0, 11, BSS_HDMI_CUSTOM_PRO1
    .word   0x00520030, 11, BSS_HDMI_CUSTOM_PRO1
    .word   0x005200c0, 11, BSS_HDMI_CUSTOM_PRO1
    .word   0x005201e0, 11, BSS_HDMI_CUSTOM_PRO1
    .word   0x00520300, 11, BSS_HDMI_CUSTOM_PRO1
    .word   0x00520390, 11, BSS_HDMI_CUSTOM_PRO1
    .word   0x00520420, 11, BSS_HDMI_CUSTOM_PRO1
    .word   0x00520270, 11, BSS_HDMI_CUSTOM_PRO4
    .word   0x0051ff10, 11, BSS_HDMI_CUSTOM_PRO6
    .word   0x00520150, 11, BSS_HDMI_CUSTOM_PRO6

r71_hdmi_setup_slots:
    .word   0x0051fafc, 0x0051fb44, 0x0051fb8c, 0x0051fbd4
    .word   0x0051fc1c, 0x0051fc64, 0x0051fcac, 0x0051fcf4
    .word   0x0051fd3c, 0x0051fd84, 0x0051fe14, 0x0051fea4
    .word   0x0051ff34, 0x0051ffc4, 0x00520054, 0x005200e4
    .word   0x00520174, 0x00520204, 0x00520294, 0x00520324
    .word   0x005203b4, 0x00520444, 0x005204d4, 0x00520564
    .word   0x005205f4, 0x00520684

.balign 4
str_nolens_title:         .asciz "Release w/o Lens"
.balign 4
str_nolens_help:          .asciz "Release w/o Lens Help"
.balign 4
str_noise_title:          .asciz "Sensor Noise Calibration"
.balign 4
str_noise_help:           .asciz "Sensor Noise Calibration Help"
.balign 4
str_noise_cap_title:      .asciz "Capture Calibration Frames"
.balign 4
str_noise_cap_help:       .asciz "Capture Calibration Frames Help"
.balign 4
str_noise_apply_title:    .asciz "Apply Noise Calibration"
.balign 4
str_noise_apply_help:     .asciz "Apply Noise Calibration Help"
.balign 4
str_noise_no:             .asciz "Noise Cal No"
.balign 4
str_noise_yes:            .asciz "Noise Cal Yes"
.balign 4
str_noise_confirm_key:    .asciz "Noise Cal Confirm"
.balign 4
str_noise_running_key:    .asciz "Noise Cal Running"
.balign 4
str_noise_done_key:       .asciz "Noise Cal Done"
.balign 4
str_noise_fail_key:       .asciz "Noise Cal Fail"
.balign 4
str_noise_apply_run_key:  .asciz "Noise Apply Running"
.balign 4
str_noise_apply_fail_key: .asciz "Noise Apply Fail"
.balign 4
str_confirm_bias_name:    .asciz "CONFIRM_NOISE_CAL"
.balign 4
str_msg_bias_run_name:    .asciz "MSG_NOISE_CAL_RUNNING"
.balign 4
str_msg_bias_done_name:   .asciz "MSG_NOISE_CAL_DONE"
.balign 4
str_msg_bias_fail_name:   .asciz "MSG_NOISE_CAL_FAIL"
.balign 4
str_msg_bias_apply_run_name:  .asciz "MSG_NOISE_APPLY_RUNNING"
.balign 4
str_msg_bias_apply_fail_name: .asciz "MSG_NOISE_APPLY_FAIL"
.balign 4
str_pm_tag:               .asciz "PixelMap"
.balign 4
str_pm_cmd:               .asciz "/usr/bin/nx1-pixel-map.sh"
.balign 4
str_noise_apply_on_cmd:   .asciz "/usr/bin/nx1-pixel-map.sh --apply 1"
.balign 4
str_noise_apply_off_cmd:  .asciz "/usr/bin/nx1-pixel-map.sh --apply 0"
.balign 4
str_bias_file:           .asciz "/opt/usr/nx1_bias_cal/master_bias_14b.bin"
.balign 4
str_bias_en_flag:        .asciz "/opt/share/dfms/nx1_bias_enabled"
.balign 4
str_mapped_ready:        .asciz "/opt/share/dfms/nx1_pm_backup/mapped/ready.flag"
.balign 4
str_fac_vfpn:            .asciz "/opt/share/dfms/nx1_pm_backup/factory/adj_vfpn.bin"
.balign 4
str_fac_dpc:             .asciz "/opt/share/dfms/nx1_pm_backup/factory/adj_dpc.bin"
.balign 4
str_fac_dpc2:            .asciz "/opt/share/dfms/nx1_pm_backup/factory/adj_dpc2.bin"
.balign 4
str_txn_state:            .asciz "/opt/share/dfms/nx1_pm_backup/txn.state"
.balign 4
str_fmt_s:               .asciz "%s"
.balign 4
