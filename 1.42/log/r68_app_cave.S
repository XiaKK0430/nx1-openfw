.syntax unified
.arm

/* ============================================================================
 * R68 di-camera-app RX cave extensions (zero PT_LOAD size change!)
 * Fits strictly inside existing R45 cave slices + verified zero gaps in
 * 0x4d1500..0x4d2000, leaving 0x4d1400..0x4d1500, 0x4d15d8..0x4d15fc,
 * 0x4d1700..0x4d1a04, 0x4d1b00..0x4d1b18, 0x4d1c00..0x4d1c20,
 * 0x4d1d00..0x4d1d9c, 0x4d1dc0..0x4d1e84, and 0x4d1f00..0x4d1fe8 UNTOUCHED.
 * ============================================================================ */

/* --- 1. Menu descriptor parent, Log choice ptrs, & strings @ 0x4d1500..0x4d1558 (88 B) --- */
.section .app_rows, "a"
.global row_22c_parent, log_choice_ptrs, str_log_settings, str_log, str_log_sharp, str_plus7
row_22c_parent:
    /* Movie menu row 4: "Log Settings" expand submenu parent (id=0x22c, 2 children @ 0x65c100) */
    .word str_log_settings, 0x00497594, 0x0000022c, 2, 0x0065c100, 0, 0, 0, 0

log_choice_ptrs:
    /* 4 Log choice label pointers populated into writable .bss 0x65c068..0x65c0f8 */
    .word 0x00492d68                /* PICT_SETTINGS_FILE_NAME_OFF ("关"/"Off") */
    .word str_slog2                 /* S-Log2 (S-Gamut) */
    .word str_slog3                 /* S-Log3 (S-Gamut3.Cine) */
    .word str_hlg                   /* HLG (BT.2020) */

str_log_settings:
    .asciz "Log Settings"
str_log:
    .asciz "Log"
str_log_sharp:
    .asciz "Log Sharpness"
str_plus7:
    .asciz "+7"


/* --- 1b. Native Slider Bar (STATE 0x16 / slot 71) helpers @ 0x4d1558..0x4d15d8 (128 B) --- */
.section .app_slider, "ax"
.global r68_d2_click_hook, r68_prep_mbl_slider, r68_set_slot71, r68_tick_hi_tail
/* Hooked at 0x347f54 (Depth-2 default click branch, r5 = item_id).
 * 0x22b (Log Sharpness) opens native Master-Black-Level-style liveview slider bar (-7..+7);
 * all other Depth-2 items (incl. 0x229 Log) continue to Depth-3 radio popup. */
r68_d2_click_hook:
    movw  r0, #0x22b
    cmp   r5, r0
    bne   1f
    mov   r1, #14                   /* max = 14 (0..14 -> -7..+7) */
    movw  r2, #:lower16:str_log_sharp
    movt  r2, #:upper16:str_log_sharp
    bl    r68_set_slot71
    bl    0x3aab80                  /* Set active FnSetting ID = 71 (0x47) */
    b     0x347e6c                  /* bl 0x308ee4; mov r1,#22; mov r2,#76; bl 0x30c198; b 0x347f64 */
1:
    bl    0x308ee4
    b     0x347f58

/* Called via bl from 0x310a0c (Master Black Level Depth-1 click): restores slot 71 to -15..+15. */
r68_prep_mbl_slider:
    mov   r0, #0x208
    mov   r1, #30                   /* max = 30 (0..30 -> -15..+15) */
    movw  r2, #0x112c               /* 0x0049112c 'MENU_MOVIE_MASTER_BLACK_LEVEL' */
    movt  r2, #0x0049
r68_set_slot71:
    movw  r3, #0xcf04
    movt  r3, #0x0052
    str   r1, [r3, #0]              /* [0x52cf04] = max */
    str   r0, [r3, #4]              /* [0x52cf08] = svs_key */
    str   r2, [r3, #16]             /* [0x52cf14] = title_msgid */
    mov   r0, #71
    bx    lr

/* Tail of 0x3abb5c tick-label setter (r4 = max: 14 -> "+7", 30 -> "+15"). */
r68_tick_hi_tail:
    bl    0x3aa7d8                  /* clear tick 0x4b7 */
    movw  r0, #0x4b8
    cmp   r4, #14
    movweq r1, #:lower16:str_plus7
    movteq r1, #:upper16:str_plus7
    movwne r1, #0xdb6c              /* 0x004bdb6c "+15" */
    movtne r1, #0x004b
    bl    0x3aa7d8                  /* set right tick */
    b     0x3abc50


/* --- 2. 18-row Movie menu + Log Settings submenu constructor @ 0x4d1600..0x4d16a8 (168 B) --- */
.section .app_ctor, "ax"
.global movie_menu_18_ctor
movie_menu_18_ctor:
    push  {r0-r12, lr}
    movw  r0, #0xeed8
    movt  r0, #0x0051
    movw  r1, #0xbde0
    movt  r1, #0x0065
    mov   r2, #3                    /* rows 0..2 from stock Movie menu */
1:
    ldmia r0!, {r3-r11}
    stmia r1!, {r3-r11}
    subs  r2, r2, #1
    bne   1b
    mov   lr, r0                    /* save 0x51ef44 (rows 5..17) */
    movw  r0, #0x15d8               /* row 3: row_22a (Auto ISO Max) */
    movt  r0, #0x004d
    ldmia r0!, {r3-r11}
    stmia r1!, {r3-r11}
    sub   r0, r0, #0xfc             /* 0x4d15fc - 0xfc = 0x4d1500 (row_22c_parent) */
    ldmia r0!, {r3-r11}
    stmia r1!, {r3-r11}
    mov   ip, r0                    /* save 0x4d1524 (log_choice_ptrs) */
    mov   r0, lr                    /* restore 0x51ef44 (rows 5..17) */
    mov   r2, #13
2:
    ldmia r0!, {r3-r11}
    stmia r1!, {r3-r11}
    subs  r2, r2, #1
    bne   2b
    /* Populate 4 Log choice rows into writable .bss 0x65c068..0x65c0f8 (stride 36) */
    movw  r4, #0x3320               /* 0x003d3320 " " (right-side text style) */
    movt  r4, #0x003d
    mov   r2, #4
3:
    ldr   r3, [ip], #4
    str   r3, [r1, #0]
    str   r4, [r1, #4]
    add   r1, r1, #36
    subs  r2, r2, #1
    bne   3b
    movw  r0, #0x2088               /* mask_229 = 15 */
    movt  r0, #0x0060
    mov   r3, #15
    str   r3, [r0]
    mov   r0, r1                    /* r1 == 0x65c0f8 (mask_22a)! */
    movw  r3, #0xffff
    str   r3, [r0]
    b     init_log_submenu


/* --- 3. Gamut strings + 0x22b set/default cap @ 0x4d16a8..0x4d1700 (88 B) --- */
.section .app_gamut, "ax"
.global str_slog2, str_slog3, str_hlg, set_22b_cap, default_22b_cap
str_slog2:
    .asciz "S-Log2 (S-Gamut)"
str_slog3:
    .asciz "S-Log3 (S-Gamut3.Cine)"
str_hlg:
    .asciz "HLG (BT.2020)"
    .balign 4

set_22b_cap:
    movw  r2, #0x7fff
    and   r1, r1, r2
    movw  r3, #0xc364
    movt  r3, #0x0065
    str   r1, [r3]
    bx    lr

default_22b_cap:
    movw  r0, #0x7fff
    pop   {r4, r5, r6, pc}


/* --- 4. Atomic MCB 0x116b sync + 0x22a/0x22b/0x22c chains + get_22b_cap @ 0x4d1a04..0x4d1b00 (252 B) --- */
.section .app_mcb, "ax"
.global sync_22a_mcb, pack_22a_into_r1, mm_set_userspec_22a_check, db_get_22a_check, get_22b_cap
sync_22a_mcb:
    push  {r4, r5, r6, lr}
    movw  r0, #0x229
    bl    0xdb548
    cmp   r0, #3
    movhi r0, #0
    cmp   r0, #0
    addne r5, r0, #2
    bne   2f
    movw  r0, #0x1f7
    bl    0xdb548
    cmp   r0, #2
    movhi r0, #0
    mov   r5, r0
2:
    bl    0x4d1900
    subs  r6, r0, #0
    moveq r0, #-1
    beq   1f
    bl    pack_22a_into_r1
    blx   r6
1:
    pop   {r4, r5, r6, pc}

/* Packs r0=0x116b, r1 = 0x006b1000 | (iso_idx << 8) | (sharp_idx << 4) | r5 (tone 0..5). */
pack_22a_into_r1:
    push  {r4, lr}
    movw  r0, #0x22a
    bl    0xdb548
    cmp   r0, #15
    movhi r0, #9
    mov   r4, r0
    movw  r0, #0x22b
    bl    0xdb548
    cmp   r0, #14
    movhi r0, #0
    orr   r1, r5, #0x006b0000
    orr   r1, r1, #0x00001000
    orr   r1, r1, r4, lsl #8
    orr   r1, r1, r0, lsl #4
    movw  r0, #0x116b
    pop   {r4, pc}

mm_set_userspec_22a_check:
    movw  ip, #0x22a
    sub   ip, r0, ip
    cmp   ip, #1
    bls   sync_22a_mcb
    push  {r3, lr}
    b     0x20bbe0

db_get_22a_check:
    movw  ip, #0x22a
    sub   ip, r0, ip
    cmp   ip, #2
    bls   0xdb548
    push  {r4, r5, lr}
    b     0x2d8198

/* GetCap(0x22b) "Log Sharpness": greyed out (0) when Log == Off; enabled (0x7fff) when Log != Off */
get_22b_cap:
    movw  r0, #0x229
    bl    0xdb548
    cmp   r0, #0
    beq   get_22b_ret
    movw  r3, #0xc364
    movt  r3, #0x0065
    ldr   r0, [r3]
    movw  r2, #0x7fff
    and   r0, r0, r2
get_22b_ret:
    add   sp, sp, #8
    pop   {r4, r5, r6, pc}


/* --- 5. Power-on 8-byte loader (backwards-compatible with 4-byte R67) @ 0x4d1b18..0x4d1c00 (232 B) --- */
.section .app_load, "ax"
.global power_on_load_22a, iso_cfg_path
power_on_load_22a:
    push  {r4, r5, r6, lr}
    sub   sp, sp, #8
    bl    0xdb6c8
    mov   r4, r0
    mov   r0, #0
    str   r0, [sp]
    str   r0, [sp, #4]
    adr   r0, iso_cfg_path
    mov   r1, #0
    mov   r2, #0
    bl    0xdc52c
    cmp   r0, #0
    blt   2f
    mov   r5, r0
    mov   r1, sp
    mov   r2, #8
    bl    0xdde7c
    mov   r6, r0
    mov   r0, r5
    bl    0xdb5b4
    cmp   r6, #4
    blt   2f
    ldr   r1, [sp]
    lsr   r2, r1, #8
    movw  r3, #0x4953
    movt  r3, #0x004d
    cmp   r2, r3
    bne   1f
    and   r1, r1, #0xff
    cmp   r1, #15
    bhi   1f
    movw  r0, #0x22a
    bl    0xddaec
1:
    cmp   r6, #8
    bne   2f
    ldr   r1, [sp, #4]
    lsr   r2, r1, #8
    movw  r3, #0x5348               /* 'LSH' = 0x004c5348 */
    movt  r3, #0x004c
    cmp   r2, r3
    bne   2f
    and   r1, r1, #0xff
    cmp   r1, #14
    bhi   2f
    movw  r0, #0x22b
    bl    0xddaec
2:
    bl    sync_22a_mcb
    mov   r0, r4
    add   sp, sp, #8
    pop   {r4, r5, r6, pc}

    .balign 4
iso_cfg_path:
    .asciz "/opt/usr/movie_auto_iso.bin"
    .balign 4


/* --- 6. Persistent 8-byte saver for 0x22a & 0x22b + get_22c_cap @ 0x4d1c20..0x4d1d00 (224 B) --- */
.section .app_save, "ax"
.global save_and_commit_22a, get_22c_cap
save_and_commit_22a:
    movw  ip, #0x22a
    sub   ip, r0, ip
    cmp   ip, #1
    bhi   0x4d1d00
    push  {r4, r5, r6, lr}
    sub   sp, sp, #8
    bl    0xddaec                   /* libuser-spec.so clamps 0x22a<=15, 0x22b<=14! */
    movw  r0, #0x22a
    bl    0xdb548
    movw  r5, #0x5300
    movt  r5, #0x4d49
    orr   r5, r5, r0
    str   r5, [sp]
    movw  r0, #0x22b
    bl    0xdb548
    movw  r5, #0x4800               /* 'LSH\0' = 0x4c534800 */
    movt  r5, #0x4c53
    orr   r5, r5, r0
    str   r5, [sp, #4]
    ldr   r0, iso_cfg_path_ptr
    movw  r1, #0x241                /* O_WRONLY|O_CREAT|O_TRUNC */
    movw  r2, #0x1a4                /* 0644 */
    bl    0xdc52c
    cmp   r0, #0
    blt   4f
    mov   r5, r0
    mov   r1, sp
    mov   r2, #8
    bl    0xdaeac
    mov   r0, r5
    bl    0xddd08
    mov   r0, r5
    bl    0xdb5b4
4:
    bl    sync_22a_mcb
    mov   r0, #0
    b     get_22b_ret

iso_cfg_path_ptr:
    .word iso_cfg_path

/* GetCap(0x22c) "Log Settings" expand parent:
 *   - Recording / Fast-Slow (0x7d1==1 && mode==32): 0 (greyed out like stock 0x1f7/0x212)
 *   - Log != Off (0x229 != 0): 3 (ALWAYS enabled -> zero deadlock!)
 *   - Log == Off && Gamma Control != Normal (0x1f7 != 0): 0 (greyed out, mutually exclusive)
 *   - Otherwise: 3 (enabled)
 */
get_22c_cap:
    movw  r0, #0x229
    bl    0xdb548
    cmp   r0, #0
    bne   5f
    movw  r0, #0x1f7
    bl    0x22596c
    cmp   r0, #0
    movne r0, #0
    bne   get_22b_ret
5:
    mov   r0, #0
    bl    0x1019b0
    mov   r4, r0
    movw  r0, #0x7d1
    bl    0x22596c
    cmp   r0, #1
    cmpeq r4, #32
    moveq r0, #0
    movne r0, #3
    b     get_22b_ret


/* --- 6b. Depth-1 expand click dispatch for 0x22c @ 0x4d1d08..0x4d1d20 (24 B) --- */
.section .app_d1_expand, "ax"
.global r68_d1_expand_hook
/* Replaces `mov r1, #0x29` at 0x310dcc (after UI_Get_Enable_Info(r4) != 0 and bl 0x308ee4). */
r68_d1_expand_hook:
    movw  r1, #0x22c
    cmp   r4, r1
    beq   0x310844                  /* STATE_MENU_DEPTH2 (r1=0x28, r2=0) */
    mov   r1, #0x29                 /* stock STATE_MENU_DEPTH3 */
    b     0x310dd0                  /* r2=0x4c, bl 0x30c198 */


/* --- 7. Picture Wizard (0xda) greying helper @ 0x4d1d9c..0x4d1dc0 (36 B) --- */
.section .app_pw, "ax"
.global pw_da_gamma_or_log
/* Replaces `bl 0x22596c` at 0x2d0c60 (with r0=0x1f7 when 0x2c9==1 Movie mode). */
pw_da_gamma_or_log:
    push  {r4, lr}
    bl    0x22596c                  /* UI_Get_Value(0x1f7) */
    cmp   r0, #0
    popne {r4, pc}                  /* stock Gamma C/DR active -> grey out Picture Wizard */
    movw  r0, #0x229
    bl    0xdb548                   /* Log active (1..3) -> ALSO grey out Picture Wizard! */
    pop   {r4, pc}


/* --- 8. Submenu BSS init @ 0x4d1e84..0x4d1f00 (124 B) --- */
.section .app_sub, "ax"
.global init_log_submenu
init_log_submenu:
    /* On entry from movie_menu_18_ctor, r0 = 0x65c0f8 (mask_22a)! */
    add   r0, r0, #8                /* r0 = 0x65c100 (log_sub_rows[0]) */
    movw  r1, #:lower16:str_log
    movt  r1, #:upper16:str_log
    movw  r2, #0x229
    mov   r3, #4
    sub   r4, r0, #0x98             /* 0x65c068 (log_choices[4]) */
    str   r1, [r0, #0]
    str   r2, [r0, #8]
    str   r3, [r0, #12]
    str   r4, [r0, #16]
    add   r1, r1, #4                /* str_log_sharp = str_log + 4 ("Log\0" is 4 B!) */
    add   r2, r2, #2                /* 0x22b (Log Sharpness) */
    mov   r3, #15
    add   r4, r0, #0x48             /* 0x65c148 (sharp_choices[15]) */
    str   r1, [r0, #36]
    str   r2, [r0, #44]
    str   r3, [r0, #48]
    str   r4, [r0, #52]
    /* Copy 15 sharpness choice rows ("-7".."7", 15*36=540 B) from 0x524014 -> 0x65c148 */
    movw  r0, #0x4014
    movt  r0, #0x0052
    mov   r1, r4
    mov   r2, #15
1:
    ldmia r0!, {r3-r11}
    stmia r1!, {r3-r11}
    subs  r2, r2, #1
    bne   1b
    /* r1 is now 0x65c364 = mask_22b! */
    movw  r3, #0x7fff
    str   r3, [r1]
    pop   {r0-r12, lr}
    b     0x399850


/* --- 9. PureCap(0x22b) + PureCap/DefaultCap(0x22c) @ 0x4d1fe8..0x4d2000 (24 B) --- */
.section .app_tail, "ax"
.global pure_22b_cap, pure_22c_cap, default_22c_cap
pure_22b_cap:
    movw  r0, #0x7fff
    pop   {r3, pc}

pure_22c_cap:
    mov   r0, #3
    pop   {r3, pc}

default_22c_cap:
    mov   r0, #3
    pop   {r4, r5, r6, pc}


/* --- 10. Slider title suppression for 0x22b @ 0x4d1e24..0x4d1e34 (16 B) --- */
.section .app_title22b, "ax"
.global r68_title_22b
/* Branched to from 0x3acdd0 when r2 != 0x208. */
r68_title_22b:
    movw  r1, #0x22b
    cmp   r2, r1
    beq   0x3ad40c
    b     0x3ad358


/* --- 11. In-place slider tick labels (-7/0/+7 vs -15/0/+15) @ 0x3abb5c..0x3abba8 (76 B) --- */
.section .app_ticks_inplace, "ax"
.global r68_ticks_inplace
r68_ticks_inplace:
    movw  r4, #0xcf04
    movt  r4, #0x0052
    ldr   r4, [r4]                  /* [0x52cf04] = max (14 for 0x22b, 30 for 0x208) */
    movw  r0, #0x4b4
    cmp   r4, #14
    movweq r1, #0x8594              /* 0x00498594 "-7" */
    movwne r1, #0x857c              /* 0x0049857c "-15" */
    movt  r1, #0x0049
    bl    0x3aa7d8
    movw  r0, #0x4b5
    mov   r1, #0
    bl    0x3aa7d8
    movw  r0, #0x4b6
    movw  r1, #0xa778               /* 0x003ea778 "0" */
    movt  r1, #0x003e
    bl    0x3aa7d8
    movw  r0, #0x4b7
    mov   r1, #0
    b     r68_tick_hi_tail


/* --- 12. In-place signed slider bubble (center = max >> 1) @ 0x3adf34..0x3adf7c (72 B) --- */
.section .app_bubble_inplace, "ax"
.global r68_bubble_inplace
r68_bubble_inplace:
    ldr   r2, [r3, #8]              /* max (30 for MBL, 14 for Log Sharpness) */
    lsr   r2, r2, #1                /* center (15 for MBL, 7 for Log Sharpness) */
    ldr   r3, [r3, #20]             /* cur_val */
    subs  r3, r3, r2                /* signed offset (-15..+15 or -7..+7) */
    ldr   r0, [pc, #108]            /* 0x3adfb8 (output buffer ptr) */
    mov   r1, #255
    movweq r2, #0xde68              /* 0x004bde68 "  0  " */
    movteq r2, #0x004b
    movwgt r2, #0xde70              /* 0x004bde70 " +%d  " */
    movtgt r2, #0x004b
    movwlt r2, #0xde78              /* 0x004bde78 " %d  " */
    movtlt r2, #0x004b
    bl    0xdd810
    b     0x3adfb0
