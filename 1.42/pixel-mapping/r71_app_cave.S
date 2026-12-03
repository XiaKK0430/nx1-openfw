.syntax unified
.arch armv7-a
.arm

@ =============================================================================
@ R72 di-camera-app RX cave @ VA 0x4d2000 .. 0x4da000 (32 KiB verified RX load)
@ Extended .bss @ 0x65c380 .. 0x65e200 (+0x1e80 bytes over R68 0x65c380)
@
@ Implements (for BOTH LCD/EVF CAPPGUIMenuView AND HDMI CAPPGUIHdmiMenuView):
@   1. "Release w/o Lens" ("无镜头释放快门") directly ABOVE "E-Shutter" (0x133)
@      in all 6 LCD/EVF Custom arrays (15 slots) + all 6 HDMI Custom arrays (15 slots),
@      wired to Samsung's native dev pref UI ID 0x9d0 (APP PREF domain 0, offset 0x3071)
@      with native persistence via pref_save(0) and stock still/REC/RTOS gates.
@   2. "Pixel Mapping" ("像素映射") directly AFTER "Sensor Cleaning" (0x17, idx 23)
@      in BOTH LCD/EVF Setup (0x5d8388, 26 slots) and HDMI Setup (0x603004, 26 slots),
@      action ID 0x63 (28 -> 29 rows):
@      - Native 2-button Confirm popup (ID 0x7c, body-cap guidance, default No)
@      - Native Busy spinner popup (ID 0xc1, keys masked, power timer inhibited)
@      - Background pthread running /usr/bin/nx1-pixel-map.sh (Service Manual 8-8
@        VFPN & DEFECT Adjustment with verified 3-partition backup & auto-rollback)
@      - GLib main-loop idle handoff (g_idle_add) closing busy popup, unmasking
@        keys, re-enabling power timer, and showing Done (0xc2) or Fail (0xc3).
@ =============================================================================

.equ BSS_LCD_NOLENS_CH,   0x0065c380   @ 2 * 36 = 0x48 B
.equ BSS_HDMI_NOLENS_CH,  0x0065c3d0   @ 2 * 36 = 0x48 B
.equ BSS_LCD_PM_SUB,      0x0065c420   @ 2 * 36 = 0x48 B (Start Pixel Mapping + Restore Pixel Map)
.equ BSS_HDMI_PM_SUB,     0x0065c470   @ 2 * 36 = 0x48 B

.equ BSS_LCD_CUSTOM_SM,   0x0065c4c0   @ 15 * 36 = 0x21c B
.equ BSS_LCD_CUSTOM_PA,   0x0065c6e0   @ 15 * 36 = 0x21c B
.equ BSS_LCD_CUSTOM_AUTO, 0x0065c900   @ 10 * 36 = 0x168 B
.equ BSS_LCD_CUSTOM_PRO1, 0x0065ca70   @ 11 * 36 = 0x18c B
.equ BSS_LCD_CUSTOM_PRO4, 0x0065cc00   @ 11 * 36 = 0x18c B
.equ BSS_LCD_CUSTOM_PRO6, 0x0065cd90   @ 11 * 36 = 0x18c B
.equ BSS_LCD_SETUP_29,    0x0065cf20   @ 29 * 36 = 0x414 B (ends 0x65d334)

.equ BSS_HDMI_CUSTOM_SM,  0x0065d340   @ 15 * 36 = 0x21c B
.equ BSS_HDMI_CUSTOM_PA,  0x0065d560   @ 15 * 36 = 0x21c B
.equ BSS_HDMI_CUSTOM_AUTO,0x0065d780   @ 10 * 36 = 0x168 B
.equ BSS_HDMI_CUSTOM_PRO1,0x0065d8f0   @ 11 * 36 = 0x18c B
.equ BSS_HDMI_CUSTOM_PRO4,0x0065da80   @ 11 * 36 = 0x18c B
.equ BSS_HDMI_CUSTOM_PRO6,0x0065dc10   @ 11 * 36 = 0x18c B
.equ BSS_HDMI_SETUP_29,   0x0065dda0   @ 29 * 36 = 0x414 B (ends 0x65e1b4)

.equ BSS_PM_RUNNING,      0x0065e1c0   @ u32
.equ BSS_PM_DFMS_INIT,    0x0065e1c4   @ u32
.equ BSS_PM_MODE,         0x0065e1c8   @ u32 (0 = Pixel Mapping, 1 = Restore Factory)
.equ BSS_PM_TID,          0x0065e1d0   @ pthread_t (8 B aligned, ends 0x65e1d8 < 0x65e200)

@ Collision-free custom UI IDs (completely outside all stock UI_Get_Value ranges)
.equ ID_PM_PARENT,        0x00000320   @ Depth-1 expand parent ("Pixel Mapping")
.equ ID_PM_START,         0x00000321   @ Depth-2 action child 0 ("Start Pixel Mapping")
.equ ID_PM_RESTORE,       0x00000322   @ Depth-2 action child 1 ("Restore Pixel Map")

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
.equ FN_UI_KEY_MASK,      0x001ef0e4   @ UI_Set_Key_Mask(int, int, const char*)
.equ FN_UI_KEY_UNMASK,    0x001ef338   @ UI_Set_Key_Unmask(int, int, const char*)
.equ FN_MM_CAM_REC_STBY,  0x001facc0   @ UI_Mm_Camcorder_Record_Stby()
.equ FN_IS_RECORDING,     0x001fc1a8   @ UI_Mm_Camcorder_Is_Recording()
.equ FN_GET_CAM_HANDLE,   0x0020a2c4   @ camera handle getter (reads 0x53e140)
.equ FN_MM_SET_USPEC,     0x0020bbdc   @ UI_Mm_Camera_Set_User_Spec(item, val)
.equ FN_UI_GET_VALUE,     0x0022596c   @ UI_Get_Value(item)
.equ FN_UI_SET_VALUE,     0x00225ad0   @ UI_Set_Value(item, val)
.equ FN_UI_GET_ENABLE,    0x00225b54   @ UI_Get_Enable_Flag(item)
.equ FN_GUI_SET_SYS_VAL,  0x00368710   @ GUI_Set_System_Value(type, sub, item, val)
.equ FN_MENU_SET_POS,     0x00384674   @ CAPPGUIMenuView::setPosition(DEPTH, int)
.equ FN_HDMI_MENU_SET_POS,0x003cd74c   @ CAPPGUIHdmiMenuView::setPosition(DEPTH, int)
.equ FN_STOCK_ISO_SET,    0x004d1d00   @ stock_iso_set(item, val) -> UI_Set_Value_Capture_Menu

.equ FN_DFMS_CB0,         0x0021b27c
.equ FN_DFMS_CB1,         0x0021abbc
.equ FN_DFMS_CB2,         0x0021aa94
.equ FN_DFMS_CB3,         0x0021ae14
.equ FN_DFMS_CB4,         0x001f5a9c
.equ FN_DFMS_APP_CMD,     0x002ee128

.equ STR_STOCK_OFF,       0x00492d68   @ PICT_SETTINGS_FILE_NAME_OFF ("Off" / "关")
.equ STR_STOCK_ON,        0x00497bf0   @ PICT_SETTINGS_FILE_NAME_ON  ("On"  / "开")
.equ STR_STOCK_EXPAND,    0x00497594   @ stock "expand" marker (matches R68 Log Settings)
.equ ICON_STOCK_SUB,      0x003d3320   @ standard Off/On child icon

.section .r71_cave, "ax", %progbits
.balign 4

.global r71_post_ctor
.global r71_get_default_enable
.global r71_get_enable
.global r71_setup_ok_hook
.global r75_d1_expand_hook
.global r75_d2_click_hook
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
    add     r2, r7, r7, lsl #3      @ r2 = ins_idx * 9
    bl      r71_copy_words          @ r0 = dst + ins_idx*36

    @ Part 2: insert 1 row (9 words) from tpl_ptr
    mov     r1, r8
    mov     r2, #9
    bl      r71_copy_words          @ r0 = dst + (ins_idx+1)*36

    @ Part 3: copy remaining (old_cnt - ins_idx) rows from src + ins_idx*36
    sub     r3, r6, r7
    add     r2, r3, r3, lsl #3      @ r2 = (old_cnt - ins_idx) * 9
    add     r1, r7, r7, lsl #3      @ ins_idx * 9
    add     r1, r4, r1, lsl #2      @ src + ins_idx * 36
    bl      r71_copy_words
    pop     {r4-r8, pc}

@ -----------------------------------------------------------------------------
@ 1) Post-constructor hook @ 0x39b6f0 (replaces `bx lr` at end of 0x396eb0,
@    which runs right after .init_array[105]=0x38c4fc LCD/EVF menu ctor).
@    Relocates BOTH LCD/EVF (6 Custom + 1 Setup, 41 slots) AND HDMI (6 Custom + 1 Setup, 41 slots),
@    plus populates RW Depth-2 child arrays for Release w/o Lens & Pixel Mapping submenu.
@ -----------------------------------------------------------------------------
r71_post_ctor:
    push    {r4-r8, lr}
    sub     sp, sp, #8              @ 8-byte stack alignment + arg slot at [sp]

    @ Populate separate RW Off/On child arrays for LCD/EVF and HDMI (18 words each)
    ldr     r0, =BSS_LCD_NOLENS_CH
    ldr     r1, =r71_nolens_children_tpl
    mov     r2, #18
    bl      r71_copy_words

    ldr     r0, =BSS_HDMI_NOLENS_CH
    ldr     r1, =r71_nolens_children_tpl
    mov     r2, #18
    bl      r71_copy_words

    @ Populate separate RW Depth-2 submenu child arrays for Pixel Mapping (2 rows = 18 words each)
    ldr     r0, =BSS_LCD_PM_SUB
    ldr     r1, =r75_lcd_pm_sub_tpl
    mov     r2, #18
    bl      r71_copy_words

    ldr     r0, =BSS_HDMI_PM_SUB
    ldr     r1, =r75_hdmi_pm_sub_tpl
    mov     r2, #18
    bl      r71_copy_words

    @ --- A) LCD / EVF Custom arrays (6 tables) ---
    ldr     r4, =r71_lcd_custom_reloc_table
    mov     r5, #6
    ldr     r6, =r71_lcd_nolens_row_tpl
    str     r6, [sp]
.Lreloc_lcd_custom:
    ldmia   r4!, {r0, r1, r2, r3}   @ src, dst, old_cnt, ins_idx
    bl      r71_insert_row
    subs    r5, r5, #1
    bne     .Lreloc_lcd_custom

    @ Update all 15 LCD / EVF Custom (count_va, ptr_va=count_va+4) slots
    ldr     r4, =r71_lcd_custom_slots
    mov     r5, #15
.Lupd_lcd_custom:
    ldmia   r4!, {r0, r1, r2}       @ count_va, new_cnt, new_ptr
    str     r1, [r0]
    str     r2, [r0, #4]
    subs    r5, r5, #1
    bne     .Lupd_lcd_custom

    @ --- B) LCD / EVF Setup array (0x5d8388 -> BSS_LCD_SETUP_29, 28 -> 29 rows, insert 0x320 expand at idx 24) ---
    ldr     r6, =r75_lcd_pm_parent_tpl
    str     r6, [sp]
    ldr     r0, =0x005d8388
    ldr     r1, =BSS_LCD_SETUP_29
    mov     r2, #28
    mov     r3, #24
    bl      r71_insert_row

    @ Update all 26 LCD / EVF Setup slots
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

    @ Update all 15 HDMI Custom slots
    ldr     r4, =r71_hdmi_custom_slots
    mov     r5, #15
.Lupd_hdmi_custom:
    ldmia   r4!, {r0, r1, r2}
    str     r1, [r0]
    str     r2, [r0, #4]
    subs    r5, r5, #1
    bne     .Lupd_hdmi_custom

    @ --- D) HDMI Setup array (0x603004 -> BSS_HDMI_SETUP_29, 28 -> 29 rows, insert 0x320 expand at idx 24) ---
    ldr     r6, =r75_hdmi_pm_parent_tpl
    str     r6, [sp]
    ldr     r0, =0x00603004
    ldr     r1, =BSS_HDMI_SETUP_29
    mov     r2, #28
    mov     r3, #24
    bl      r71_insert_row

    @ Update all 26 HDMI Setup slots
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

@ -----------------------------------------------------------------------------
@ 2) Enable hooks @ 0x225c34 (UI_Get_Default_Enable_Flag) & 0x225b54 (UI_Get_Enable_Flag)
@ -----------------------------------------------------------------------------
r71_get_default_enable:
    ldr     r3, =0x000009d0
    cmp     r0, r3
    moveq   r0, #3                  @ bits 0..1 (Off & On) enabled
    bxeq    lr
    movw    r3, #ID_PM_PARENT
    cmp     r0, r3
    moveq   r0, #3                  @ bits 0..1 (2 submenu rows) enabled
    bxeq    lr
    movw    r3, #ID_PM_START
    cmp     r0, r3
    movw    r3, #ID_PM_RESTORE
    cmpne   r0, r3
    moveq   r0, #1                  @ direct-action submenu child enabled
    bxeq    lr
    push    {r3, lr}
    b       0x00225c38

r71_get_enable:
    ldr     r3, =0x000009d0
    cmp     r0, r3
    beq     .Len_nolens
    movw    r3, #ID_PM_PARENT
    cmp     r0, r3
    beq     .Len_pm_parent
    movw    r3, #ID_PM_START
    cmp     r0, r3
    beq     .Len_pm_start
    movw    r3, #ID_PM_RESTORE
    cmp     r0, r3
    beq     .Len_pm_restore
    push    {r3, lr}
    b       0x00225b58

.Len_nolens:
    push    {r4, lr}
    bl      FN_IS_RECORDING
    cmp     r0, #0
    movne   r0, #0
    moveq   r0, #3
    pop     {r4, pc}

.Len_pm_parent:
    push    {r4, lr}
    ldr     r3, =BSS_PM_RUNNING
    ldr     r3, [r3]
    cmp     r3, #0
    movne   r0, #0
    popne   {r4, pc}
    bl      FN_IS_RECORDING
    cmp     r0, #0
    movne   r0, #0
    moveq   r0, #3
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

.Len_pm_restore:
    push    {r4, lr}
    ldr     r3, =BSS_PM_RUNNING
    ldr     r3, [r3]
    cmp     r3, #0
    bne     .Len_ret0
    bl      FN_IS_RECORDING
    cmp     r0, #0
    bne     .Len_ret0
    ldr     r0, =str_mapped_flag    @ R77: greyed out whenever currently in factory state (no mapped.flag)
    mov     r1, #4                  @ R_OK
    bl      FN_ACCESS
    cmp     r0, #0
    bne     .Len_ret0
    ldr     r0, =str_fac_vfpn
    mov     r1, #4                  @ R_OK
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
    mov     r0, #1
    pop     {r4, pc}
.Len_ret0:
    mov     r0, #0
    pop     {r4, pc}

@ -----------------------------------------------------------------------------
@ 3) Depth-1 & Depth-2 OK hooks:
@   - r71_setup_ok_hook @ 0x31060c: routes 0x9d0 & 0x320 to 0x310db8 (enable check + transit)
@   - r75_d1_expand_hook @ 0x310dcc: routes 0x22c (Log Settings) & 0x320 (Pixel Mapping) -> STATE 0x28
@   - r75_d2_click_hook @ 0x347f54: routes 0x321 (Start PM) & 0x322 (Restore PM) -> GUI_Set_System_Value(5,2,r5,0)
@     and forwards all other Depth-2 items (including 0x22b Log Sharpness) to R68 @ 0x4d1558.
@ -----------------------------------------------------------------------------
r71_setup_ok_hook:
    movw    r3, #ID_PM_PARENT
    cmp     r4, r3
    beq     0x00310db8              @ check enable flag -> r75_d1_expand_hook -> STATE 0x28 Depth-2 submenu
    ldr     r3, =0x000009d0
    cmp     r4, r3
    beq     0x00310db8              @ check enable flag -> open Depth-3 Off/On list (STATE 0x29)
    movw    r3, #0x1a3              @ replay displaced instruction
    b       0x00310610

r75_d1_expand_hook:
    movw    r1, #0x022c             @ R68 Log Settings expand parent
    cmp     r4, r1
    movw    r1, #ID_PM_PARENT       @ R75 Pixel Mapping expand parent
    cmpne   r4, r1
    beq     0x00310844              @ transitGUI(STATE_MENU_DEPTH1_EXPAND = 0x28, 0)
    mov     r1, #0x29               @ default Depth-3 radio popup
    b       0x00310dd0

r75_d2_click_hook:
    movw    r0, #ID_PM_START
    cmp     r5, r0
    movw    r0, #ID_PM_RESTORE
    cmpne   r5, r0
    bne     0x004d1558              @ R68 r68_d2_click_hook (0x22b slider + stock Depth-2 items)
    mov     r0, #5
    mov     r1, #2
    mov     r2, r5
    mov     r3, #0
    bl      FN_GUI_SET_SYS_VAL
    b       0x00347f64              @ return 1 (identical to stock Sensor Cleaning @ 0x347e24)

@ -----------------------------------------------------------------------------
@ 4) GUI_Set_System_Value hook @ 0x36891c (replaces `bl UI_Set_Menu_Info_By_GUI`)
@    Handles type==5, subtype==2 for Release w/o Lens (0x9d0), Start Pixel Mapping (0x321),
@    and Restore Factory Pixel Map (0x322).
@    Note: type==8 Confirm responses NEVER reach 0x36891c — GUI_Set_System_Value @
@    0x368734 posts GUI_Post_Message(0x5ee, 8, popupId, choice) and zeroes tag_MENU_INFO,
@    which is dispatched by UI_Gui_Event_Manager @ 0x2c9680 -> 0x2c93f8 -> 0x2c952c!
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
    movw    ip, #ID_PM_START
    cmp     r3, ip
    beq     .Lclick_pm
    movw    ip, #ID_PM_RESTORE
    cmp     r3, ip
    beq     .Lclick_pm_restore
    b       .Lgui_stock

.Lset_nolens:
    push    {r4, r5, r6, lr}
    ldr     r4, [r0, #12]           @ val
    cmp     r4, #1                  @ unsigned <= 1 (only 0 or 1 accepted)
    bhi     .Lret0
    bl      FN_IS_RECORDING
    cmp     r0, #0
    bne     .Lret0
    ldr     r0, =0x000009d0
    mov     r1, r4
    bl      FN_UI_SET_VALUE         @ updates APP_base+0x3071 via dev pref index 7
    mov     r0, #0                  @ domain 0 (APP PREF)
    bl      FN_PREF_SAVE            @ persists 0x3071 across cold reboot
    b       .Lret0

.Lclick_pm:
    push    {r4, r5, r6, lr}
    sub     sp, sp, #8
    mov     r5, #0x7c               @ Confirm popup 0x7c (body cap instructions)
    b       .Lclick_pm_common

.Lclick_pm_restore:
    push    {r4, r5, r6, lr}
    sub     sp, sp, #8
    mov     r5, #0x7d               @ Confirm popup 0x7d (restore factory backup)

.Lclick_pm_common:
    ldr     r4, =BSS_PM_RUNNING
    ldr     r3, [r4]
    cmp     r3, #0
    bne     .Lret0_sp8
    bl      FN_IS_RECORDING
    cmp     r0, #0
    bne     .Lret0_sp8
    @ Show native Confirm Popup (0x7c or 0x7d, Yes/No, default No)
    mov     r3, #0
    str     r3, [sp]
    mov     r0, #13
    mov     r1, r5
    mov     r2, #0
    bl      FN_UI_DISP_MANAGE
.Lret0_sp8:
    add     sp, sp, #8
.Lret0:
    mov     r0, #0
    pop     {r4, r5, r6, pc}

@ -----------------------------------------------------------------------------
@ 4b) R73/R74 Confirm Popup 0x7c & 0x7d response dispatch (3 verified native hooks):
@   - r73_is_common_confirm @ 0x154ac8 (replaces `bhi 0x154ba0` in Is_Common_Confirm_Window)
@     Recognizes 0x7c (r0=0x34) & 0x7d (r0=0x35) as valid Common Confirm Windows everywhere.
@   - r73_confirm_5ee_hook @ 0x2c952c (replaces `bl UI_Touch_Event_Manager_To_GUI` in 0x5ee handler)
@     Routes type==8, item in {0x7c, 0x7d} directly to UI_Manage_Common_Menu_Info_By_GUI (0x2e3780).
@   - r73_common_confirm_resp @ 0x2e43f8 (replaces `cmp r5, #9` in UI_Manage_Common_Menu_Info_By_GUI)
@     Handles r5==0x7c (mode 0: Pixel Mapping) & r5==0x7d (mode 1: Restore Factory Map).
@ -----------------------------------------------------------------------------
r73_is_common_confirm:
    bls     0x00154acc              @ original 0x48..0x4c -> TRUE
    cmp     r0, #0x34               @ 0x7c - 0x48 == 0x34 -> Pixel Mapping Confirm
    cmpne   r0, #0x35               @ 0x7d - 0x48 == 0x35 -> Restore Factory Confirm
    beq     0x00154acc              @ -> TRUE
    b       0x00154ba0              @ otherwise -> FALSE (return 0)

r73_confirm_5ee_hook:
    ldr     r1, [r0, #0]            @ info.type
    ldr     r2, [r0, #8]            @ info.item (popupId)
    cmp     r1, #8
    bne     0x002c66a4
    cmp     r2, #0x7c
    cmpne   r2, #0x7d
    beq     0x002e3780              @ tail-call UI_Manage_Common_Menu_Info_By_GUI(r0)
    b       0x002c66a4              @ all other popups -> stock UI_Touch_Event_Manager_To_GUI(r0)

r73_common_confirm_resp:
    cmp     r5, #0x7c
    moveq   r4, #0                  @ mode 0 = Pixel Mapping
    beq     .Lpm_confirm_resp
    cmp     r5, #0x7d
    moveq   r4, #1                  @ mode 1 = Restore Factory Map
    beq     .Lpm_confirm_resp
    cmp     r5, #9                  @ replay displaced instruction
    b       0x002e43fc              @ continue stock Format/Reset/etc. dispatch

.Lpm_confirm_resp:
    cmp     r7, #1                  @ choice: 1 = Yes/OK, 0 = No/Cancel
    bne     0x002e48c0              @ Cancel: confirm popup already closed by 0x2c9418

    @ Guard against double launch & record active mode
    ldr     r5, =BSS_PM_RUNNING
    ldr     r3, [r5]
    cmp     r3, #0
    bne     0x002e48c0
    mov     r3, #1
    str     r3, [r5]
    ldr     r5, =BSS_PM_MODE
    str     r4, [r5]

    @ R77: If starting Pixel Mapping (r4 == 0) while camera is in Movie Standby,
    @ automatically exit Movie Standby (staying inside Setup Menu via stop_type=6)
    @ BEFORE masking keys / launching DFMS so RTOS mmf_camcorder_record_stby never deadlocks.
    cmp     r4, #0
    bne     .Lpm_after_mov_exit
    movw    r0, #0x02c9             @ eCAP_INFO_STATE_MOV_PREVIEW_MENU_FLAG
    bl      FN_UI_GET_VALUE
    cmp     r0, #1
    bne     .Lpm_chk_2cc
    bl      FN_STOP_MOV_PREV_MNU    @ UI_Stop_Mov_Preview_Menu_State() -> UI_Manage_Movie_Stop(6)
    b       .Lpm_after_mov_exit
.Lpm_chk_2cc:
    movw    r0, #0x02cc             @ eCAP_INFO_STATE_MOVIE_REC_STATE (1=STANDBY fallback)
    bl      FN_UI_GET_VALUE
    cmp     r0, #1
    bne     .Lpm_after_mov_exit
    mov     r0, #6                  @ stop_type 6: cancel camcorder standby, stay in Menu
    bl      FN_MANAGE_MOVIE_STOP    @ UI_Manage_Movie_Stop(6)
.Lpm_after_mov_exit:

    @ Inhibit auto power-off timer (same pattern as Format @ 0x148938)
    ldr     r0, =str_pm_tag
    mov     r1, #1
    mov     r2, #1
    bl      FN_UI_SET_PWR_TMR

    @ Mask all keys during operation (same pattern as Format @ 0x148960)
    mvn     r0, #0
    mov     r1, #0
    ldr     r2, =str_pm_tag
    bl      FN_UI_KEY_MASK

    @ Show native Busy spinner popup (0xc1 for Pixel Mapping, 0xc4 for Restore Factory)
    mov     r3, #0
    str     r3, [sp]                @ UI_Manage_Common_Menu_Info_By_GUI already has 276B frame (sp%8==0)
    mov     r0, #12
    cmp     r4, #0
    moveq   r1, #0xc1
    movne   r1, #0xc4
    mov     r2, #0
    bl      FN_UI_DISP_MANAGE

    @ Restore mode (r4 == 1) uses pure prefman -> no DFMS IPC needed!
    cmp     r4, #0
    bne     .Lpm_spawn_thread

    @ One-time idempotent DFMS App IPC init (exact same callbacks as CS Mode 0x2e71d8..0x2e7238)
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
    cmp     r4, #0
    moveq   r0, #1                  @ PM Fail (0xc3)
    movne   r0, #3                  @ Restore Fail (0xc6)
    bl      r71_pm_finish_idle      @ immediately unmask, close busy popup, show Fail
    b       0x002e48c0

@ -----------------------------------------------------------------------------
@ 5) Background worker thread & GLib main-loop completion callback
@    idle code: 0 = PM OK (0xc2), 1 = PM Fail (0xc3), 2 = Restore OK (0xc5), 3 = Restore Fail (0xc6)
@ -----------------------------------------------------------------------------
r71_pm_worker:
    push    {r4, lr}
    ldr     r3, =BSS_PM_MODE
    ldr     r4, [r3]
    cmp     r4, #0
    ldreq   r0, =str_pm_cmd
    ldrne   r0, =str_pm_restore_cmd
    bl      FN_SYSTEM
    cmp     r0, #0
    moveq   r1, #0
    movne   r1, #1
    cmp     r4, #0
    addne   r1, r1, #2
    ldr     r0, =r71_pm_finish_idle
    bl      FN_G_IDLE_ADD
    mov     r0, #0
    pop     {r4, pc}

@ GSourceFunc r71_pm_finish_idle(void *code) -> returns 0 (FALSE, one-shot)
r71_pm_finish_idle:
    push    {r4, lr}
    sub     sp, sp, #8
    mov     r4, r0                  @ 0=PM OK, 1=PM Fail, 2=Restore OK, 3=Restore Fail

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

    @ Unmask keys
    mvn     r0, #0
    mov     r1, #0
    ldr     r2, =str_pm_tag
    bl      FN_UI_KEY_UNMASK

    @ Clear running flag
    ldr     r3, =BSS_PM_RUNNING
    mov     r2, #0
    str     r2, [r3]

    @ R77: On Restore Factory OK (r4 == 2), move Depth-2 cursor off newly-greyed row 1 back to row 0
    @ ("Start Pixel Mapping"), then redraw current Depth-2 menu on BOTH PM OK (r4 == 0) and Restore OK (r4 == 2)
    @ so "Restore Pixel Map" immediately lights up / turns grey before the Done toast appears.
    cmp     r4, #2
    bne     .Lpm_fin_chk_redraw
    mov     r0, #2                  @ DEPTH 2
    mov     r1, #0                  @ row 0 ("Start Pixel Mapping")
    bl      FN_MENU_SET_POS
    mov     r0, #2
    mov     r1, #0
    bl      FN_HDMI_MENU_SET_POS
.Lpm_fin_chk_redraw:
    cmp     r4, #0
    cmpne   r4, #2
    bne     .Lpm_fin_toast
    mov     r3, #0
    str     r3, [sp]
    mov     r0, #19                 @ CURR_REDRAW -> CAPPGUIMenuDepth1ExpandState::onEventCurrRedraw
    mov     r1, #0
    mov     r2, #0
    bl      FN_UI_DISP_MANAGE

.Lpm_fin_toast:
    @ Show Done / Fail message for 5 seconds
    mov     r3, #0
    str     r3, [sp]
    mov     r0, #12
    mov     r1, #0xc3               @ fallback PM Fail
    cmp     r4, #0
    moveq   r1, #0xc2               @ PM Done
    cmp     r4, #2
    moveq   r1, #0xc5               @ Restore Done
    cmp     r4, #3
    moveq   r1, #0xc6               @ Restore Fail
    mov     r2, #5                  @ 5 seconds (UI_Timer_Start takes double seconds)
    bl      FN_UI_DISP_MANAGE

    mov     r0, #0                  @ G_SOURCE_REMOVE
    add     sp, sp, #8
    pop     {r4, pc}

@ -----------------------------------------------------------------------------
@ 6) Native Confirm Popup 0x7c & 0x7d hooks (title, buttons, style, hdmi style, content, str)
@ -----------------------------------------------------------------------------
r71_get_confirm_str:
    cmp     r0, #0x7c
    ldreq   r0, =str_confirm_pm_name
    popeq   {r4, pc}
    cmp     r0, #0x7d
    ldreq   r0, =str_confirm_pm_res_name
    popeq   {r4, pc}
    b       0x0022cfc4

r71_confirm_title:
    cmp     r3, #0x7c
    ldreq   r0, =str_pm_title
    beq     .Lct_loc
    cmp     r3, #0x7d
    ldreq   r0, =str_pm_res_title
    bne     0x00330b04
.Lct_loc:
    bl      FN_OSD_GET_TEXT
    mov     r1, r0
    b       0x00330b08

r71_confirm_buttons:
    cmp     r3, #0x7b               @ r3 = popupId - 1 == 0x7c - 1
    cmpne   r3, #0x7c               @ r3 = popupId - 1 == 0x7d - 1
    beq     0x00330fc8              @ reuse Format's exact 2-button Yes/No (default focus No)
    b       0x00331088

r71_confirm_style:
    cmp     r3, #0x7b
    cmpne   r3, #0x7c
    beq     0x003312c4              @ reuse Format's exact 2-button LCD/EVF style
    b       0x003312a8

r71_confirm_style_hdmi:
    cmp     r3, #0x7b
    cmpne   r3, #0x7c
    beq     0x00331550              @ reuse Format's exact 2-button HDMI style
    b       0x00331530

r71_confirm_content:
    cmp     r3, #0x7b
    ldreq   r0, =str_pm_confirm_key
    beq     .Lcc_loc
    cmp     r3, #0x7c
    ldreq   r0, =str_pm_res_confirm_key
    bne     0x003327c4
.Lcc_loc:
    bl      FN_OSD_GET_TEXT
    mov     r3, r0
    mov     r0, r4                  @ dst buf
    mov     r1, r6                  @ buf size
    ldr     r2, =str_fmt_s
    bl      FN_SNPRINTF
    b       0x003327c4

@ -----------------------------------------------------------------------------
@ 7) Native Notice/Busy Message Popup 0xc1..0xc6 hooks (all > 0xc0, zero stock collision)
@ -----------------------------------------------------------------------------
r71_get_msg_str:
    cmp     r0, #0xc1
    ldreq   r0, =str_msg_pm_run_name
    popeq   {r4, pc}
    cmp     r0, #0xc2
    ldreq   r0, =str_msg_pm_done_name
    popeq   {r4, pc}
    cmp     r0, #0xc3
    ldreq   r0, =str_msg_pm_fail_name
    popeq   {r4, pc}
    cmp     r0, #0xc4
    ldreq   r0, =str_msg_pm_res_run_name
    popeq   {r4, pc}
    cmp     r0, #0xc5
    ldreq   r0, =str_msg_pm_res_done_name
    popeq   {r4, pc}
    cmp     r0, #0xc6
    ldreq   r0, =str_msg_pm_res_fail_name
    popeq   {r4, pc}
    b       0x0022c7fc

r71_msg_text:
    cmp     r3, #0xc1
    ldreq   r0, =str_pm_running_key
    beq     .Lmsg_loc
    cmp     r3, #0xc2
    ldreq   r0, =str_pm_done_key
    beq     .Lmsg_loc
    cmp     r3, #0xc3
    ldreq   r0, =str_pm_fail_key
    beq     .Lmsg_loc
    cmp     r3, #0xc4
    ldreq   r0, =str_pm_res_running_key
    beq     .Lmsg_loc
    cmp     r3, #0xc5
    ldreq   r0, =str_pm_res_done_key
    beq     .Lmsg_loc
    cmp     r3, #0xc6
    ldreq   r0, =str_pm_res_fail_key
    bne     0x003740fc
.Lmsg_loc:
    bl      FN_OSD_GET_TEXT
    mov     r7, r0
    b       0x003742e0              @ bypass special-case switch -> snprintf(r4, r6, r7)

r71_msg_busy_check:
    cmp     r3, #0xc1
    cmpne   r3, #0xc4
    beq     0x00374394              @ native spinning processing indicator (_make_processing_content)
    b       0x003743bc

@ -----------------------------------------------------------------------------
@ 8) R76 Video Standby & Recording ISO Range + Log Minimum ISO Enforcement
@    - Recognizes ALL active video contexts (mode==0x20, 0x288==6, 0x2c9==1
@      Standby ISO Hotkey & Menu, and 0x2cc in {1=STANDBY, 2=REC, 4=PAUSE}),
@      while leaving Photo mode (0x2cc==0, 0x2c9==0, 0x288!=6, mode!=0x20) 100% stock.
@    - Caps Video manual ISO (0xd1/0xd2) AND Video Standby Auto ISO Range menu
@      (0x111/0x112) at Movie Auto ISO Range (0x22a: 0..15 = 800..25600, def 9=6400).
@    - Floors Video ISO at Log minimum (S-Log2/3: 800, HLG: 200, Original: 100),
@      keeping Auto (0) always selectable.
@    - Reconciles manual 0xd1/0xd2 into [Log_min .. 0x22a] on Video Standby entry,
@      Standby restart, Tone/Log change, Movie Auto ISO Range (0x22a) change, and REC start.
@ -----------------------------------------------------------------------------
r76_is_video_ctx:
    push    {r1, r2, r3, r4, r5, lr}@ 24 B -> SP % 8 == 0; preserves r1..r5
    mov     r0, #0
    bl      FN_GET_CUR_MODE         @ UI_Get_Current_Mode(0)
    cmp     r0, #0x20               @ Movie mode (32)?
    beq     .Lr76_vctx_yes
    movw    r0, #0x0288             @ eCAP_INFO_STATE_CURRENT
    bl      FN_UI_GET_VALUE
    mov     r4, r0
    cmp     r4, #6                  @ eUI_CAP_SUB_STATE_MOVIE_REC?
    beq     .Lr76_vctx_yes
    movw    r0, #0x02c9             @ eCAP_INFO_STATE_MOV_PREVIEW_MENU_FLAG (Standby ISO Hotkey / Menu!)
    bl      FN_UI_GET_VALUE
    cmp     r0, #1
    beq     .Lr76_vctx_yes
    cmp     r4, #1                  @ Photo Liveview (0x288==1, 0x2c9==0) is NEVER video context!
    beq     .Lr76_vctx_no
    movw    r0, #0x02cc             @ eCAP_INFO_STATE_MOVIE_REC_STATE (1=STANDBY, 2=REC, 4=PAUSE)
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
    push    {r1, r2, r3, lr}        @ 16 B -> SP % 8 == 0; matches R45 0x4d1e50 ABI (preserves r1..r3)
    bl      r76_is_video_ctx
    cmp     r0, #0
    popeq   {r1, r2, r3, pc}
    movw    r0, #0x0229
    bl      FN_US_GET_VALUE
    pop     {r1, r2, r3, pc}

r76_get_22a_idx:
    push    {r1, lr}                @ 8 B -> SP % 8 == 0
    movw    r0, #0x022a
    bl      FN_US_GET_VALUE
    cmp     r0, #15
    movhi   r0, #9                  @ default 9 = ISO 6400
    pop     {r1, pc}

r76_iso_enable:
    mov     r4, r0                  @ cur_mask
    mov     r5, r2                  @ table_offset (0x2e84 / 0x2e88 / 0x2ee0 / 0x2ee4)
    mov     r6, r3                  @ table_base
    bl      r76_is_video_ctx
    cmp     r0, #0
    beq     .Lr76_en_done           @ Photo mode: 100% stock mask untouched!

    @ 1) Upper bound from Movie Auto ISO Range (0x22a: 0..15 = 800..25600)
    bl      r76_get_22a_idx         @ r0 = idx22a (0..15)
    ldr     r3, =r76_22a_d1_max_lut
    ldrb    r1, [r3, r0]            @ r1 = max_d1 (4..9)
    add     r3, r0, #10             @ r3 = max_d2 (10..25)

    movw    r2, #0x2e84             @ 0xd1 (1-EV Manual ISO)
    cmp     r5, r2
    beq     .Lr76_en_hi_r1
    movw    r2, #0x2e88             @ 0xd2 (1/3-EV Manual ISO)
    cmp     r5, r2
    moveq   r1, r3
    beq     .Lr76_en_hi_r1
    movw    r2, #0x2ee0             @ 0x111 (1-EV Auto ISO Range)
    cmp     r5, r2
    subeq   r1, r1, #2              @ max_111 = max_d1 - 2 (2..7)
    beq     .Lr76_en_hi_r1
    movw    r2, #0x2ee4             @ 0x112 (1/3-EV Auto ISO Range)
    cmp     r5, r2
    addeq   r1, r0, #8              @ max_112 = idx22a + 8 (8..23)
    bne     .Lr76_en_low

.Lr76_en_hi_r1:
    mov     r2, #2
    lsl     r2, r2, r1              @ 2 << max_bit (max_bit <= 25 -> <= 0x04000000)
    sub     r2, r2, #1              @ bits 0..max_bit set; all bits > max_bit (incl. 51200) cleared!
    and     r4, r4, r2

    @ 2) Lower bound from Log Tone (0x229: 1=S-Log2, 2=S-Log3 -> 800; 3=HLG -> 200; 0=Original -> 100+)
.Lr76_en_low:
    movw    r0, #0x0229
    bl      FN_US_GET_VALUE
    sub     r0, r0, #1
    cmp     r0, #2
    bhi     .Lr76_en_store
    moveq   r1, #0x02               @ HLG 0xd1: clear bit 1 (100); keep Auto & >=200
    movne   r1, #0x0e               @ S-Log 0xd1: clear bits 1..3 (100..400); keep Auto & >=800
    moveq   r3, #0x00               @ HLG 0x111: [0]=200 already >=200
    movne   r3, #0x03               @ S-Log 0x111: clear bits 0..1 (200..400)
    movw    r2, #0x2e84
    cmp     r5, r2
    biceq   r4, r4, r1
    movw    r2, #0x2ee0
    cmp     r5, r2
    biceq   r4, r4, r3
    cmp     r0, #2
    moveq   r1, #0x0e               @ HLG 0xd2: clear bits 1..3 (100..160)
    movwne  r1, #0x3fe              @ S-Log 0xd2: clear bits 1..9 (100..640)
    moveq   r3, #0x03               @ HLG 0x112: clear bits 0..1 (125..160)
    movne   r3, #0xff               @ S-Log 0x112: clear bits 0..7 (125..640)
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
    push    {r0, r7, r8, lr}        @ 16 B -> SP % 8 == 0; save step(r0), r7, r8, lr
    mov     r7, r0                  @ r7 = step (1=1-EV, 0=1/3-EV)
    bl      r76_is_video_ctx
    cmp     r0, #0
    beq     .Lr76_dial_pass         @ Photo mode: 100% stock dial

    @ Compute min_idx in r8 from Log Tone (0x229)
    movw    r0, #0x0229
    bl      FN_US_GET_VALUE
    sub     r0, r0, #1
    cmp     r0, #2
    movhi   r8, #1                  @ Original: min manual = 1 (ISO 100)
    bhi     .Lr76_dial_max
    moveq   r3, #2                  @ HLG 1-EV min = 2 (ISO 200)
    movne   r3, #4                  @ S-Log 1-EV min = 4 (ISO 800)
    moveq   r2, #4                  @ HLG 1/3-EV min = 4 (ISO 200)
    movne   r2, #10                 @ S-Log 1/3-EV min = 10 (ISO 800)
    cmp     r7, #1
    moveq   r8, r3
    movne   r8, r2

.Lr76_dial_max:
    @ Compute max_idx in r3 from Movie Auto ISO Range (0x22a)
    bl      r76_get_22a_idx         @ r0 = 0..15
    cmp     r7, #1
    ldreq   r3, =r76_22a_d1_max_lut
    ldrbeq  r3, [r3, r0]            @ 1-EV max_d1 (4..9)
    addne   r3, r0, #10             @ 1/3-EV max_d2 (10..25)

    cmp     r7, #1
    moveq   r2, r6
    movne   r2, r5

    @ Decrementing below Auto (-1 == 0xffffffff) -> let 0x104ad0/0x104ad8 reject cleanly
    cmn     r2, #1
    beq     .Lr76_dial_pass

    @ Auto (0) is always allowed
    cmp     r2, #0
    beq     .Lr76_dial_store

    @ Lower bound check: if 1 <= cand < min_idx -> skip to min_idx (up) or Auto=0 (down)
    cmp     r2, r8
    bhs     .Lr76_dial_hi_chk
    cmp     r4, #0
    moveq   r2, r8
    movne   r2, #0
    b       .Lr76_dial_store

.Lr76_dial_hi_chk:
    @ Upper bound check: if cand > max_idx -> reject increment; clamp decrement back into range
    cmp     r2, r3
    bls     .Lr76_dial_store
    cmp     r4, #0
    bne     .Lr76_dial_clamp_hi
    pop     {r0, r7, r8, lr}
    b       0x00104dfc              @ reject increment past 0x22a ceiling!

.Lr76_dial_clamp_hi:
    mov     r2, r3

.Lr76_dial_store:
    cmp     r7, #1
    moveq   r6, r2
    movne   r5, r2

.Lr76_dial_pass:
    pop     {r0, r7, r8, lr}
    cmp     r6, #10                 @ replay displaced instruction at 0x104acc
    b       0x00104ad0

r76_reconcile_iso:
    push    {r4-r10, lr}            @ 32 B -> SP % 8 == 0
    bl      r76_is_video_ctx
    cmp     r0, #0
    popeq   {r4-r10, pc}            @ Photo mode: never alter Photo ISO!

    @ Upper bounds from Movie Auto ISO Range (0x22a): r7 = max_d1 (4..9), r8 = max_d2 (10..25)
    bl      r76_get_22a_idx
    ldr     r3, =r76_22a_d1_max_lut
    ldrb    r7, [r3, r0]
    add     r8, r0, #10

    @ Lower bounds from Log Tone (0x229) packed in r5: min_d1 | (min_d2<<8) | (min_111<<16) | (min_112<<24)
    movw    r0, #0x0229
    bl      FN_US_GET_VALUE
    sub     r0, r0, #1
    cmp     r0, #2
    movwhi  r5, #0x0101             @ Original: d1>=1, d2>=1, 111>=0, 112>=0
    movthi  r5, #0x0000
    bhi     .Lr76_rec_d1
    movweq  r5, #0x0402             @ HLG: d1>=2, d2>=4, 111>=0, 112>=2
    movteq  r5, #0x0200
    movwne  r5, #0x0a04             @ S-Log2/3: d1>=4, d2>=10, 111>=2, 112>=8
    movtne  r5, #0x0802

.Lr76_rec_d1:
    mov     r9, #0                  @ changed flags: bit0=d1, bit1=d2
    mov     r4, #0                  @ new_d1
    mov     r10, #0                 @ new_d2

    @ Clamp manual 0xd1 (skip Auto==0) into [min_d1 .. max_d1]
    uxtb    r6, r5
    mov     r0, #0xd1
    bl      FN_US_GET_VALUE
    cmp     r0, #1
    blo     .Lr76_rec_d2            @ Auto (0) untouched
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
    @ Clamp manual 0xd2 (skip Auto==0) into [min_d2 .. max_d2]
    ubfx    r6, r5, #8, #8
    mov     r0, #0xd2
    bl      FN_US_GET_VALUE
    cmp     r0, #1
    blo     .Lr76_rec_notify        @ Auto (0) untouched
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
    @ Notify RTOS via 0x20bbdc with the active ISO step (0x110) sent LAST so it wins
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
    @ Keep existing low-floor clamp for 0x111 & 0x112 (never shrinks Photo's Auto ISO max!)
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
    push    {r4, r5, r6, lr}        @ replay displaced prologue of R68 sync_22a_mcb @ 0x4d1a04
    bl      r76_reconcile_iso
    b       0x004d1a08

r76_standby_enter_hook:
    push    {r4, lr}                @ 8 B -> SP % 8 == 0
    bl      r76_reconcile_iso       @ 0x288=6 & 0x2cc=1 already set by UI_Manage_Movie_Standby
    pop     {r4, lr}
    b       FN_MM_CAM_REC_STBY      @ tail-call UI_Mm_Camcorder_Record_Stby

r76_standby_restart_hook:
    push    {r4, lr}                @ 8 B -> SP % 8 == 0
    bl      FN_UI_SET_VALUE         @ UI_Set_Value(0x2cc, 1)
    bl      r76_reconcile_iso       @ 0x288=6 & 0x2cc=1 now set
    pop     {r4, pc}

@ -----------------------------------------------------------------------------
@ Literal pool & Read-only templates / relocation tables / strings
@ -----------------------------------------------------------------------------
.ltorg
.balign 4

@ Maps Movie Auto ISO Range (0x22a idx 0..15 = 800..25600 in 1/3-EV) -> max 1-EV ISO index (4..9 = 800..25600)
r76_22a_d1_max_lut:
    .byte   4, 4, 4, 5, 5, 5, 6, 6, 6, 7, 7, 7, 8, 8, 8, 9
.balign 4

r71_nolens_children_tpl:
    @ Child 0: Off (value 0)
    .word   STR_STOCK_OFF, ICON_STOCK_SUB, 0, 0, 0, 0, 0, 0, 0
    @ Child 1: On (value 1)
    .word   STR_STOCK_ON,  ICON_STOCK_SUB, 0, 0, 0, 0, 0, 0, 0

r71_lcd_nolens_row_tpl:
    .word   str_nolens_title        @ +0x00 title msgid
    .word   0                       @ +0x04
    .word   0x000009d0              @ +0x08 UI ID (native dev pref -> domain 0 +0x3071)
    .word   2                       @ +0x0c sub_count = 2 (Off / On)
    .word   BSS_LCD_NOLENS_CH       @ +0x10 RW children ptr
    .word   0, 0, 0                 @ +0x14, +0x18, +0x1c
    .word   str_nolens_help         @ +0x20 help msgid

r71_hdmi_nolens_row_tpl:
    .word   str_nolens_title
    .word   0
    .word   0x000009d0
    .word   2
    .word   BSS_HDMI_NOLENS_CH
    .word   0, 0, 0
    .word   str_nolens_help

r75_lcd_pm_parent_tpl:
    @ Depth-1 expand row (idx 24, right after Sensor Cleaning 0x17)
    .word   str_pm_title            @ +0x00 title msgid ("Pixel Mapping" / "像素映射")
    .word   STR_STOCK_EXPAND        @ +0x04 "expand" marker (matches R68 Log Settings)
    .word   ID_PM_PARENT            @ +0x08 collision-free UI ID 0x320
    .word   2                       @ +0x0c sub_count = 2 (Start Pixel Mapping + Restore Pixel Map)
    .word   BSS_LCD_PM_SUB          @ +0x10 RW Depth-2 children array
    .word   0, 0, 0                 @ +0x14, +0x18, +0x1c
    .word   str_pm_help             @ +0x20 help msgid

r75_hdmi_pm_parent_tpl:
    .word   str_pm_title
    .word   STR_STOCK_EXPAND
    .word   ID_PM_PARENT
    .word   2
    .word   BSS_HDMI_PM_SUB
    .word   0, 0, 0
    .word   str_pm_help

r75_lcd_pm_sub_tpl:
    @ Depth-2 Child 0: Start Pixel Mapping (0x321) — byte-identical shape to stock Sensor Cleaning 0x17 child[0]
    .word   str_pm_start_title      @ +0x00 ("Start Pixel Mapping" / "开始像素映射")
    .word   0                       @ +0x04 NULL style -> text-only action row
    .word   ID_PM_START             @ +0x08 0x321
    .word   0                       @ +0x0c sub_count = 0 (direct confirm action)
    .word   0                       @ +0x10 sub_ptr = NULL (identical to stock Sensor Cleaning 0x17 child[0])
    .word   0, 0, 0                 @ +0x14, +0x18, +0x1c
    .word   str_pm_help             @ +0x20 help msgid
    @ Depth-2 Child 1: Restore Pixel Map (0x322)
    .word   str_pm_res_title        @ +0x00 ("Restore Pixel Map" / "恢复原厂映射")
    .word   0
    .word   ID_PM_RESTORE           @ +0x08 0x322
    .word   0
    .word   0
    .word   0, 0, 0
    .word   str_pm_res_help

r75_hdmi_pm_sub_tpl:
    @ Depth-2 Child 0: Start Pixel Mapping (0x321)
    .word   str_pm_start_title
    .word   0
    .word   ID_PM_START
    .word   0
    .word   0
    .word   0, 0, 0
    .word   str_pm_help
    @ Depth-2 Child 1: Restore Pixel Map (0x322)
    .word   str_pm_res_title
    .word   0
    .word   ID_PM_RESTORE
    .word   0
    .word   0
    .word   0, 0, 0
    .word   str_pm_res_help

@ 6 LCD / EVF Custom menu arrays: { src, dst, old_cnt, ins_idx }
r71_lcd_custom_reloc_table:
    .word   0x005d78d8, BSS_LCD_CUSTOM_SM,   14, 12
    .word   0x005d7ad0, BSS_LCD_CUSTOM_PA,   14, 12
    .word   0x005d7cc8, BSS_LCD_CUSTOM_AUTO,  9,  7
    .word   0x005d7e0c, BSS_LCD_CUSTOM_PRO1, 10,  8
    .word   0x005d7f74, BSS_LCD_CUSTOM_PRO4, 10,  8
    .word   0x005d80dc, BSS_LCD_CUSTOM_PRO6, 10,  8

@ 15 LCD / EVF Custom menu parent slots: { count_va, new_cnt, new_ptr }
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

@ 26 LCD / EVF Setup menu parent slots: count_va (each receives 29 @ +0 and BSS_LCD_SETUP_29 @ +4)
r71_lcd_setup_slots:
    .word   0x00513b2c, 0x00513bbc, 0x00513c4c, 0x00513cdc
    .word   0x00513d6c, 0x00513db4, 0x00513dfc, 0x00513e44
    .word   0x00513e8c, 0x00513ed4, 0x00513f1c, 0x00513f64
    .word   0x00513fac, 0x00513ff4, 0x0051403c, 0x005140cc
    .word   0x0051415c, 0x005141ec, 0x0051427c, 0x0051430c
    .word   0x0051439c, 0x0051442c, 0x005144bc, 0x0051454c
    .word   0x005145dc, 0x0051466c

@ 6 HDMI Custom menu arrays: { src, dst, old_cnt, ins_idx }
r71_hdmi_custom_reloc_table:
    .word   0x00602554, BSS_HDMI_CUSTOM_SM,   14, 12
    .word   0x0060274c, BSS_HDMI_CUSTOM_PA,   14, 12
    .word   0x00602944, BSS_HDMI_CUSTOM_AUTO,  9,  7
    .word   0x00602a88, BSS_HDMI_CUSTOM_PRO1, 10,  8
    .word   0x00602bf0, BSS_HDMI_CUSTOM_PRO4, 10,  8
    .word   0x00602d58, BSS_HDMI_CUSTOM_PRO6, 10,  8

@ 15 HDMI Custom menu parent slots: { count_va, new_cnt, new_ptr }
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

@ 26 HDMI Setup menu parent slots: count_va (each receives 29 @ +0 and BSS_HDMI_SETUP_29 @ +4)
r71_hdmi_setup_slots:
    .word   0x0051fafc, 0x0051fb44, 0x0051fb8c, 0x0051fbd4
    .word   0x0051fc1c, 0x0051fc64, 0x0051fcac, 0x0051fcf4
    .word   0x0051fd3c, 0x0051fd84, 0x0051fe14, 0x0051fea4
    .word   0x0051ff34, 0x0051ffc4, 0x00520054, 0x005200e4
    .word   0x00520174, 0x00520204, 0x00520294, 0x00520324
    .word   0x005203b4, 0x00520444, 0x005204d4, 0x00520564
    .word   0x005205f4, 0x00520684

.balign 4
str_nolens_title:       .asciz "Release w/o Lens"
.balign 4
str_nolens_help:        .asciz "Release w/o Lens Help"
.balign 4
str_pm_title:           .asciz "Pixel Mapping"
.balign 4
str_pm_start_title:     .asciz "Start Pixel Mapping"
.balign 4
str_pm_help:            .asciz "Pixel Mapping Help"
.balign 4
str_pm_confirm_key:     .asciz "Pixel Mapping Confirm"
.balign 4
str_pm_running_key:     .asciz "Pixel Mapping Running"
.balign 4
str_pm_done_key:        .asciz "Pixel Mapping Done"
.balign 4
str_pm_fail_key:        .asciz "Pixel Mapping Fail"
.balign 4
str_pm_res_title:       .asciz "Restore Pixel Map"
.balign 4
str_pm_res_help:        .asciz "Restore Pixel Map Help"
.balign 4
str_pm_res_confirm_key: .asciz "Restore Pixel Map Confirm"
.balign 4
str_pm_res_running_key: .asciz "Restore Pixel Map Running"
.balign 4
str_pm_res_done_key:    .asciz "Restore Pixel Map Done"
.balign 4
str_pm_res_fail_key:    .asciz "Restore Pixel Map Fail"
.balign 4
str_confirm_pm_name:    .asciz "CONFIRM_PIXEL_MAPPING"
.balign 4
str_confirm_pm_res_name:.asciz "CONFIRM_PM_RESTORE"
.balign 4
str_msg_pm_run_name:    .asciz "MSG_PM_RUNNING"
.balign 4
str_msg_pm_done_name:   .asciz "MSG_PM_DONE"
.balign 4
str_msg_pm_fail_name:   .asciz "MSG_PM_FAIL"
.balign 4
str_msg_pm_res_run_name:.asciz "MSG_PM_RES_RUNNING"
.balign 4
str_msg_pm_res_done_name:.asciz "MSG_PM_RES_DONE"
.balign 4
str_msg_pm_res_fail_name:.asciz "MSG_PM_RES_FAIL"
.balign 4
str_pm_tag:             .asciz "PixelMap"
.balign 4
str_pm_cmd:             .asciz "/usr/bin/nx1-pixel-map.sh"
.balign 4
str_pm_restore_cmd:     .asciz "/usr/bin/nx1-pixel-map.sh --restore-factory"
.balign 4
str_mapped_flag:        .asciz "/opt/share/dfms/nx1_pm_backup/mapped.flag"
.balign 4
str_fac_vfpn:           .asciz "/opt/share/dfms/nx1_pm_backup/factory/adj_vfpn.bin"
.balign 4
str_fac_dpc:            .asciz "/opt/share/dfms/nx1_pm_backup/factory/adj_dpc.bin"
.balign 4
str_fac_dpc2:           .asciz "/opt/share/dfms/nx1_pm_backup/factory/adj_dpc2.bin"
.balign 4
str_fmt_s:              .asciz "%s"
.balign 4
