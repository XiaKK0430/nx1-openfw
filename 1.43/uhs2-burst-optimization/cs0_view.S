/* NX1 r119b ARM-state QView + LView CS0 target synchronization (all 7 sites: 4 -> 2).
 *
 * Seven single-word in-place slices:
 *   1) [0x801aa9f8, 0x801aa9fc): moveq r3, #2  (CMaterial_NX1_QView_IPC_CS_Main, mode==2 only; HighISO #3 untouched)
 *   2) [0x801aae60, 0x801aae64): moveq r3, #2  (CMaterial_NX1_LView_IPC_CS_Main, mode==2 only; HighISO #3 untouched)
 *   3) [0x801ab740, 0x801ab744): mov   r3, #2  (CMaterial_NX1_QView_LDC_CS)
 *   4) [0x801abf24, 0x801abf28): mov   r3, #2  (CMaterial_NX1_LView_LDC_CS)
 *   5) [0x801aca40, 0x801aca44): mov   r3, #2  (CMaterial_NX1_QView_3dlut_CS)
 *   6) [0x801ad510, 0x801ad514): mov   r3, #2  (CMaterial_NX1_QView_Resize_CS)
 *   7) [0x801ad71c, 0x801ad720): mov   r3, #2  (CMaterial_NX1_LView_Resize_CS; leaves global mode enum #4 untouched)
 */
.syntax unified
.arm
.arch armv7-a
.text
.global cs0_view
cs0_view:
    /* 0x801aa9f8 */
    moveq r3, #2
.global vw_s1_end
vw_s1_end:

    .org  0x801aae60 - 0x801aa9f8
    /* 0x801aae60 */
    moveq r3, #2
.global vw_s2_end
vw_s2_end:

    .org  0x801ab740 - 0x801aa9f8
    /* 0x801ab740 */
    mov   r3, #2
.global vw_s3_end
vw_s3_end:

    .org  0x801abf24 - 0x801aa9f8
    /* 0x801abf24 */
    mov   r3, #2
.global vw_s4_end
vw_s4_end:

    .org  0x801aca40 - 0x801aa9f8
    /* 0x801aca40 */
    mov   r3, #2
.global vw_s5_end
vw_s5_end:

    .org  0x801ad510 - 0x801aa9f8
    /* 0x801ad510 */
    mov   r3, #2
.global vw_s6_end
vw_s6_end:

    .org  0x801ad71c - 0x801aa9f8
    /* 0x801ad71c */
    mov   r3, #2
.global vw_s7_end
vw_s7_end:
