/* NX1 r119b ARM-state Still Material CS0 completion target synchronization (all 5 sites: 4 -> 2).
 *
 * Five single-word in-place slices:
 *   1) [0x801850f0, 0x801850f4): mov r3, #2  (CMaterial_NX1_Still_Ldc_CS::SetParam branch 1 -> [r4+0x130])
 *   2) [0x80185104, 0x80185108): mov r3, #2  (CMaterial_NX1_Still_Ldc_CS::SetParam branch 2 -> [r4+0x130])
 *   3) [0x80185c08, 0x80185c0c): mov r3, #2  (CMaterial_NX1_Still_Resize_CS::SetParam -> [r4+0x130])
 *   4) [0x80188d08, 0x80188d0c): cmp r3, #2  (CMaterial_NX1_Still_3dlut_CS::_onCallback -> NotifyDone gate)
 *   5) [0x80188f14, 0x80188f18): mov r3, #2  (CMaterial_NX1_Still_3dlut_CS::SetParam -> [r4+0x12c])
 */
.syntax unified
.arm
.arch armv7-a
.text
.global cs0_still
cs0_still:
    /* 0x801850f0 */
    mov   r3, #2
.global st_s1_end
st_s1_end:

    .org  0x80185104 - 0x801850f0
    /* 0x80185104 */
    mov   r3, #2
.global st_s2_end
st_s2_end:

    .org  0x80185c08 - 0x801850f0
    /* 0x80185c08 */
    mov   r3, #2
.global st_s3_end
st_s3_end:

    .org  0x80188d08 - 0x801850f0
    /* 0x80188d08 */
    cmp   r3, #2
.global st_s4_end
st_s4_end:

    .org  0x80188f14 - 0x801850f0
    /* 0x80188f14 */
    mov   r3, #2
.global st_s5_end
st_s5_end:
