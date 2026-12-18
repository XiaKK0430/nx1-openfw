.syntax unified
.text
.global _start
_start:
    ldr r0, [sp]
    add r1, sp, #4
    bic sp, sp, #7
    bl main
    bl exit
.section .note.GNU-stack,"",%progbits