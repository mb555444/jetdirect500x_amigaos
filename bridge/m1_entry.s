    .section .text.entry, "ax"
    .globl _start
_start:
    movem.l %d2-%d7/%a2-%a6, -(%sp)
    /* Pass current telnet session handle (8(%a6)) to bridge_main */
    move.l  8(%a6), -(%sp)
    jsr     bridge_main
    addq.l  #4, %sp
    movem.l (%sp)+, %d2-%d7/%a2-%a6
    rts
