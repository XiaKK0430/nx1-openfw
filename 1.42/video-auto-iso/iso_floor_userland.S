.syntax unified
.arm
.text
.global notifier, sync_tone, tone_commit, stock_iso_set, iso_enable, iso_dial, video_tone, reconcile_iso, iso_helpers_end

notifier:                          @ 0x4d1800: public notifier entry
    movw ip, #0x1f7
    cmp r0, ip
    beq sync_tone
    movw ip, #0x229
    cmp r0, ip
    beq sync_tone
    push {r3, lr}
    b 0x20bbe0
sync_tone:                         @ also called by record-start 0x4d14a0
    push {r4, r5, r6, lr}
    bl reconcile_iso
    movw r0, #0x229
    bl 0xdb548
    cmp r0, #3
    movhi r0, #0
    cmp r0, #0
    addne r5, r0, #2
    bne 1f
    movw r0, #0x1f7
    bl 0xdb548
    cmp r0, #2
    movhi r0, #0
    mov r5, r0
1:
    bl 0x4d1900
    mov r6, r0
    cmp r6, #0
    beq 2f
    movw r0, #0x116b
    mov r1, #0x6b0000
    orr r1, r1, r5
    blx r6
    mov r4, r0
    mov r0, #0x148
    mov r1, #0
    bl 0x20bbdc
    mov r0, r4
    pop {r4, r5, r6, pc}
2:
    mvn r0, #0
    pop {r4, r5, r6, pc}

.org 0x400
tone_commit:                       @ 0x4d1c00: only Tone bypasses the stock DB
    movw ip, #0x229
    cmp r0, ip
    bne stock_iso_set
    push {r4, r5, r6, lr}
    bl 0xddaec
    movw r0, #0x229
    bl 0x20bbdc
    pop {r4, r5, r6, pc}

.org 0x500
stock_iso_set:                     @ 0x4d1d00: DB-writing stock continuation
    push {r3, lr}
    b 0x2d8260

.org 0x520
iso_enable:                        @ native tail already saved r4-r6/lr
    mov r4, r0
    mov r5, r2
    mov r6, r3
    bl video_tone
    sub r0, r0, #1
    cmp r0, #2
    bhi 10f
    moveq r1, #0x02                @ HLG 0xd1: disable [1]=100; keep Auto & >=200
    movne r1, #0x0e                @ S-Log 0xd1: disable [1..3]=100..400
    moveq r3, #0x00                @ HLG 0x111: [0]=200 already >=200
    movne r3, #0x03                @ S-Log 0x111: disable [0..1]=200..400
    movw r2, #0x2e84
    cmp r5, r2
    biceq r4, r4, r1
    movw r2, #0x2ee0
    cmp r5, r2
    biceq r4, r4, r3
    cmp r0, #2
    moveq r1, #0x0e                @ HLG 0xd2: disable [1..3]=100,125,160
    movwne r1, #0x3fe              @ S-Log 0xd2: disable [1..9]=100..640
    moveq r3, #0x03                @ HLG 0x112: disable [0..1]=125,160
    movne r3, #0xff                @ S-Log 0x112: disable [0..7]=125..640
    movw r2, #0x2e88
    cmp r5, r2
    biceq r4, r4, r1
    movw r2, #0x2ee4
    cmp r5, r2
    biceq r4, r4, r3
    str r4, [r6, r5]
10:
    mov r0, r4
    b 0x2d3084

.org 0x5c0
iso_dial:
    push {r0, lr}                 @ retain native ISO step until ALL calls finish
    bl video_tone
    pop {r1, lr}
    sub r0, r0, #1
    cmp r0, #2
    bhi 14f
    moveq r3, #2                  @ HLG 1-EV floor = 2 (ISO 200)
    movne r3, #4                  @ S-Log 1-EV floor = 4 (ISO 800)
    moveq ip, #4                  @ HLG 1/3-EV floor = 4 (ISO 200)
    movne ip, #10                 @ S-Log 1/3-EV floor = 10 (ISO 800)
    cmp r1, #1
    movne r3, ip
    moveq r2, r6
    movne r2, r5
    sub r2, r2, #1                @ Auto (0) wraps to 0xffffffff -> untouched
    sub r0, r3, #1
    cmp r2, r0
    bhs 14f
    cmp r4, #0
    movne r3, #0
    cmp r1, #1
    moveq r6, r3
    movne r5, r3
14:
    cmp r6, #10
    b 0x104ad0

.org 0x650
video_tone:                        @ return Stock outside video; preserve live dial r1
    push {r1, r2, r3, lr}
    mov r0, #0
    bl 0x1019b0
    cmp r0, #0x20
    beq 15f
    movw r0, #0x288
    bl 0x22596c
    cmp r0, #6
    movne r0, #0
    popne {r1, r2, r3, pc}
15:
    movw r0, #0x229
    bl 0xdb548
    pop {r1, r2, r3, pc}

.org 0x700
reconcile_iso:                     @ 0x4d1f00: nonrecursive, idempotent ISO repair
    push {r4, r5, r6, lr}
    bl video_tone
    sub r0, r0, #1
    cmp r0, #2
    bhi 7f
    movweq r5, #0x0402             @ HLG floors: d1=2, d2=4
    movteq r5, #0x0200             @ HLG floors: 111=0, 112=2
    movwne r5, #0x0a04             @ S-Log floors: d1=4, d2=10
    movtne r5, #0x0802             @ S-Log floors: 111=2, 112=8
    uxtb r6, r5
    mov r0, #0xd1
    bl 0xdb548
    cmp r0, #1
    blo 4f
    cmp r0, r6
    bhs 4f
    mov r0, #0xd1
    mov r1, r6
    bl stock_iso_set
    mov r0, #0xd1
    mov r1, r6
    bl 0x20bbdc
4:
    ubfx r6, r5, #8, #8
    mov r0, #0xd2
    bl 0xdb548
    cmp r0, #1
    blo 5f
    cmp r0, r6
    bhs 5f
    mov r0, #0xd2
    mov r1, r6
    bl stock_iso_set
    mov r0, #0xd2
    mov r1, r6
    bl 0x20bbdc
5:
    ubfx r6, r5, #16, #8
    movw r0, #0x111
    bl 0xdb548
    cmp r0, r6
    bhs 6f
    movw r0, #0x111
    mov r1, r6
    bl stock_iso_set
    movw r0, #0x111
    mov r1, r6
    bl 0x20bbdc
6:
    lsr r6, r5, #24
    movw r0, #0x112
    bl 0xdb548
    cmp r0, r6
    bhs 7f
    movw r0, #0x112
    mov r1, r6
    bl stock_iso_set
    movw r0, #0x112
    mov r1, r6
    bl 0x20bbdc
7:
    pop {r4, r5, r6, pc}
iso_helpers_end:
.if iso_helpers_end - reconcile_iso > 256
    .error "ISO reconciliation exceeds the app RX tail"
.endif
