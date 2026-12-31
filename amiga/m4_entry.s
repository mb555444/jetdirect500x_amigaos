/* M4 Entry / Exit / Device & Exec LVO Trampolines (fixed layout at 0x8F0000)
 * Keeps exact same Kickstart hook slots as gfx_entry.s:
 *   0x8F0000 : _start(mode_and_rpc)
 *   0x8F0010 : m3_exec_ready_entry  (patched Kickstart 0x8A0500)
 *   0x8F0018 : m3_hal_idle_entry    (patched Kickstart 0x8A0F90)
 *   0x8F0020 : gfx_blit_entry       (patched BLTSIZE stubs)
 *   0x8F0028 : gfx_blit_a5m8_entry  (0x0B39A: move.w -8(a5), $58(a1))
 *   0x8F0038 : gfx_blit_a5m6_entry  (0x0D938: move.w -6(a5), $58(a1))
 *   0x8F0048 : m4_loadseg_entry     (patched dos.library InternalLoadSeg exit)
 */
    .section .text.entry, "ax"
    .globl _start
    .globl m3_exec_ready_entry
    .globl m3_hal_idle_entry
    .globl gfx_blit_entry
    .globl m3_exit_to_jd
    .globl m4_prepare_kickstart

_start:
    jmp     _real_start         /* 0x8F0000 */
    .org    0x10
m3_exec_ready_entry:
    jmp     _exec_ready         /* 0x8F0010 */
    .org    0x18
m3_hal_idle_entry:
    jmp     _hal_idle           /* 0x8F0018 */
    .org    0x20
gfx_blit_entry:
    jmp     _do_blit            /* 0x8F0020 */
    .org    0x28
gfx_blit_a5m8_entry:
    move.w  -8(%a5), 0x008E9058 /* 0x8F0028: 8 bytes */
    jmp     _do_blit            /* 6 bytes */
    .org    0x38
gfx_blit_a5m6_entry:
    move.w  -6(%a5), 0x008E9058 /* 0x8F0038: 8 bytes */
    jmp     _do_blit            /* 6 bytes */
    .org    0x48
m4_loadseg_entry:
    jmp     _loadseg_hook       /* 0x8F0048: 6 bytes */
    .org    0x50
m4_rdch_entry:
    jmp     _rdch_fix           /* 0x8F0050: 6 bytes */
    .org    0x58
m4_sysbase_findtask:
    movea.l 0x00820004, %a6     /* 0x8F0058: 6 bytes (patches 0x1377E) */
    jmp     -0x126(%a6)         /* 4 bytes -> FindTask */
    .org    0x64
m4_blit_11b24_entry:
    jmp     _blit_11b24         /* 0x8F0064: 6 bytes (patches 0x11B24) */
    .org    0x6C
m4_blit_layers_d5_entry:
    jmp     _blit_layers_d5     /* 0x8F006C: 6 bytes (patches layers 0x22758, 0x2301A) */
    .org    0x74

_real_start:
    movem.l %d2-%d7/%a2-%a6, -(%sp)
    move.l  48(%sp), g_boot_arg /* saved 11 regs (44 B) + ret (4 B) */
    move.w  %sr, %d0
    move.w  %d0, g_saved_sr
    move.l  %sp, g_saved_sp
    move.l  0x00800064, g_saved_exc
    move.l  #m3_exc_catch, 0x00800064

    /* Relocate the freshly uploaded, unmodified Kickstart with the SKick RTB,
     * then apply the sparse JetDirect hardware patches before executing it. */
    move.w  #0x2700, %sr
    movea.l #0x0089FE00, %sp
    jsr     m4_prepare_kickstart
    tst.l   %d0
    beq.s   3f
    jmp     m3_exit_to_jd       /* return the preparation error in d0 */
3:

    /* Clear Amiga lowmem / shadow vectors / ExecBase area 0x820000..0x820900 */
    movea.l #0x00820000, %a0
    move.w  #((0x0900 / 4) - 1), %d0
1:  clr.l   (%a0)+
    dbra    %d0, 1b

    /* Clear virtual custom + CIA area 0x8E9000..0x8E9400 */
    movea.l #0x008E9000, %a0
    move.w  #((0x0400 / 4) - 1), %d0
2:  clr.l   (%a0)+
    dbra    %d0, 2b

    /* Enter real Kickstart 1.3 exec.library 34.2 @ 0x8A0240 */
    move.w  #0x2700, %sr
    movea.l #0x00820676, %a6
    movea.l #0x0089FE00, %a3
    movea.l #0x00000000, %a4
    movea.l #0x0089FE00, %sp
    jmp     0x008A0240

_exec_ready:
    move.l  g_boot_arg, -(%sp)
    move.l  %a6, -(%sp)
    jsr     m4_main
    addq.l  #8, %sp
    jmp     m3_exit_to_jd

_hal_idle:
    movem.l %d0-%d1/%a0-%a1/%a6, -(%sp)
    move.l  0x00820004, %d0
    beq.s   1f
    movea.l %d0, %a6
    addq.b  #1, 0x127(%a6)      /* Forbid: prevent Exec task switch while on 0x8F8000 stack */
1:  move.l  %sp, %a0
    movea.l #0x008F8000, %sp    /* dedicated 4 KiB idle stack (0x8F7000..0x8F8000) */
    move.l  %a0, -(%sp)
    jsr     m4_hal_idle_c       /* returns d0 = task to signal (0 or &g_input_task_buf) */
    movea.l (%sp)+, %sp         /* restore caller's real stack BEFORE Signal/Permit! */
    move.l  %d0, %d1
    move.l  0x00820004, %d0
    beq.s   3f
    movea.l %d0, %a6
    tst.l   %d1
    beq.s   2f
    movea.l %d1, %a1
    move.l  #0x1000, %d0        /* SIG_INPUT = 1 << 12 */
    jsr     -0x144(%a6)         /* _LVOSignal (still under Forbid, real stack!) */
2:  jsr     -0x8A(%a6)          /* _LVOPermit (safe to reschedule now on real stack!) */
3:  movem.l (%sp)+, %d0-%d1/%a0-%a1/%a6
    rts

_do_blit:
    movem.l %d0-%d1/%a0-%a1, -(%sp)
    moveq   #0, %d0
    move.w  0x008E9058, %d0
    move.l  %d0, -(%sp)
    jsr     amiga_blit
    addq.l  #4, %sp
    movem.l (%sp)+, %d0-%d1/%a0-%a1
    rts

m3_exit_to_jd:
    move.w  #0x2700, %sr
    move.l  g_saved_exc, 0x00800064
    movea.l g_saved_sp, %sp
    move.w  g_saved_sr, %sr
    movem.l (%sp)+, %d2-%d7/%a2-%a6
    rts

m3_exc_catch:
    movea.l #0x008F4100, %a0
    move.l  #0x43524153, (%a0)+
    movea.l %a6, %a1
    moveq   #23, %d0
1:  move.l  (%a1)+, (%a0)+
    dbra    %d0, 1b
    move.l  #0xBAD00001, %d0
    jmp     m3_exit_to_jd

/* Device LVO stubs: Amiga passes ioreq in a1, unit in d0, flags in d1, dev in a6 */
    .text
    .globl noop_lvo
noop_lvo:
    moveq   #0, %d0
    rts

    .globl dev_open_stub
dev_open_stub:
    /* On entry: a1=ioreq, d0=unit, d1=flags, a6=dev */
    movem.l %d1/%a0-%a1, -(%sp)
    move.l  %a6, -(%sp)
    move.l  %d1, -(%sp)
    move.l  %d0, -(%sp)
    move.l  %a1, -(%sp)
    jsr     m4_dev_open
    lea     16(%sp), %sp
    movem.l (%sp)+, %d1/%a0-%a1
    rts

    .globl dev_close_stub
dev_close_stub:
    moveq   #0, %d0
    rts

    .globl dev_expunge_stub
dev_expunge_stub:
    moveq   #0, %d0
    rts

    .globl dev_beginio_stub
dev_beginio_stub:
    /* On entry: a1=ioreq, a6=dev */
    movem.l %d0-%d1/%a0-%a1, -(%sp)
    move.l  %a6, -(%sp)
    move.l  %a1, -(%sp)
    jsr     m4_dev_beginio
    addq.l  #8, %sp
    movem.l (%sp)+, %d0-%d1/%a0-%a1
    rts

    .globl dev_abortio_stub
dev_abortio_stub:
    /* AbortIO: return IOERR_ABORTED (-2) or 0 */
    moveq   #0, %d0
    rts

/* Call an Amiga input handler: void call_input_handler(u32 code, u32 ie, u32 data)
 * Amiga calling convention: A0 = InputEvent*, A1 = is_Data, returns D0 = new InputEvent*
 */
    .globl call_input_handler
call_input_handler:
    movem.l %d2-%d7/%a2-%a6, -(%sp)
    movea.l 48(%sp), %a5    /* code */
    movea.l 52(%sp), %a0    /* InputEvent* */
    movea.l 56(%sp), %a1    /* is_Data */
    jsr     (%a5)
    movem.l (%sp)+, %d2-%d7/%a2-%a6
    rts

/* Call an Amiga input handler for IND_WRITEEVENT on a dedicated 3.5 KiB stack
 * (0x8F4200..0x8F5000) so callers with tiny stacks (e.g. dos.library's BCPL stack)
 * are never overwritten. Serialized with Forbid/Permit (SP restored before Permit).
 */
    .globl call_input_handler_we
call_input_handler_we:
    movem.l %d2-%d7/%a2-%a6, -(%sp)
    movea.l 48(%sp), %a5    /* code */
    movea.l 52(%sp), %a0    /* InputEvent* */
    movea.l 56(%sp), %a1    /* is_Data */
    movea.l 0x00820004, %a6
    addq.b  #1, 0x127(%a6)  /* Forbid: serialize shared 0x8F5000 stack */
    move.l  %sp, %a4
    movea.l #0x008F5000, %sp
    move.l  %a4, -(%sp)
    jsr     (%a5)
    movea.l (%sp)+, %sp
    move.l  %d0, -(%sp)
    movea.l 0x00820004, %a6
    jsr     -0x8A(%a6)      /* _LVOPermit */
    move.l  (%sp)+, %d0
    movem.l (%sp)+, %d2-%d7/%a2-%a6
    rts

/* Exec LVO wrappers */
    .globl exec_init_resident
exec_init_resident:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    movea.l 12(%sp), %a1
    move.l  16(%sp), %d1
    jsr     -0x66(%a6)          /* _LVOInitResident */
    movem.l (%sp)+, %a6
    rts

    .globl exec_open_library
exec_open_library:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    movea.l 12(%sp), %a1
    move.l  16(%sp), %d0
    jsr     -0x228(%a6)         /* _LVOOpenLibrary */
    movem.l (%sp)+, %a6
    rts

    .globl exec_add_mem_list
exec_add_mem_list:
    movem.l %d2/%a2/%a6, -(%sp)
    movea.l 16(%sp), %a6
    move.l  20(%sp), %d0
    move.l  24(%sp), %d1
    move.l  28(%sp), %d2
    movea.l 32(%sp), %a0
    movea.l 36(%sp), %a1
    jsr     -0x26A(%a6)         /* _LVOAddMemList */
    movem.l (%sp)+, %d2/%a2/%a6
    rts

    .globl exec_alloc_abs
exec_alloc_abs:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    move.l  12(%sp), %d0
    movea.l 16(%sp), %a1
    jsr     -0xCC(%a6)          /* _LVOAllocAbs */
    movem.l (%sp)+, %a6
    rts

    .globl exec_add_resource
exec_add_resource:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    movea.l 12(%sp), %a1
    jsr     -0x1E6(%a6)         /* _LVOAddResource */
    movem.l (%sp)+, %a6
    rts

    .globl exec_add_device
exec_add_device:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    movea.l 12(%sp), %a1
    jsr     -0x1B0(%a6)         /* _LVOAddDevice */
    movem.l (%sp)+, %a6
    rts

    .globl exec_reply_msg
exec_reply_msg:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    movea.l 12(%sp), %a1
    jsr     -0x17A(%a6)         /* _LVOReplyMsg */
    movem.l (%sp)+, %a6
    rts

    .globl exec_signal
exec_signal:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    movea.l 12(%sp), %a1
    move.l  16(%sp), %d0
    jsr     -0x144(%a6)         /* _LVOSignal */
    movem.l (%sp)+, %a6
    rts

    .globl exec_alloc_mem
exec_alloc_mem:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    move.l  12(%sp), %d0
    move.l  16(%sp), %d1
    jsr     -0xC6(%a6)          /* _LVOAllocMem */
    movem.l (%sp)+, %a6
    rts

    .globl exec_add_task
exec_add_task:
    movem.l %a2-%a3/%a6, -(%sp)
    movea.l 16(%sp), %a6
    movea.l 20(%sp), %a1        /* task */
    movea.l 24(%sp), %a2        /* initialPC */
    movea.l 28(%sp), %a3        /* finalPC */
    jsr     -0x11A(%a6)         /* _LVOAddTask */
    movem.l (%sp)+, %a2-%a3/%a6
    rts

    .globl exec_wait
exec_wait:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    move.l  12(%sp), %d0        /* sigmask */
    jsr     -0x13E(%a6)         /* _LVOWait */
    movem.l (%sp)+, %a6
    rts

/* Intuition & Graphics LVO wrappers */
    .globl intui_open_screen
intui_open_screen:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    movea.l 12(%sp), %a0
    jsr     -0xC6(%a6)          /* _LVOOpenScreen */
    movem.l (%sp)+, %a6
    rts

    .globl intui_open_window
intui_open_window:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    movea.l 12(%sp), %a0
    jsr     -0xCC(%a6)          /* _LVOOpenWindow */
    movem.l (%sp)+, %a6
    rts

    .globl gfx_set_apen
gfx_set_apen:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    movea.l 12(%sp), %a1
    move.l  16(%sp), %d0
    jsr     -0x156(%a6)
    movem.l (%sp)+, %a6
    rts

    .globl gfx_set_bpen
gfx_set_bpen:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    movea.l 12(%sp), %a1
    move.l  16(%sp), %d0
    jsr     -0x15C(%a6)
    movem.l (%sp)+, %a6
    rts

    .globl gfx_rect_fill
gfx_rect_fill:
    movem.l %d2-%d3/%a6, -(%sp)
    movea.l 16(%sp), %a6
    movea.l 20(%sp), %a1
    move.l  24(%sp), %d0
    move.l  28(%sp), %d1
    move.l  32(%sp), %d2
    move.l  36(%sp), %d3
    jsr     -0x132(%a6)
    movem.l (%sp)+, %d2-%d3/%a6
    rts

    .globl gfx_move
gfx_move:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    movea.l 12(%sp), %a1
    move.l  16(%sp), %d0
    move.l  20(%sp), %d1
    jsr     -0xF0(%a6)
    movem.l (%sp)+, %a6
    rts

    .globl gfx_text
gfx_text:
    movem.l %a6, -(%sp)
    movea.l 8(%sp), %a6
    movea.l 12(%sp), %a1
    movea.l 16(%sp), %a0
    move.l  20(%sp), %d0
    jsr     -0x3C(%a6)
    movem.l (%sp)+, %a6
    rts

    .globl gfx_set_rgb4
gfx_set_rgb4:
    movem.l %d2-%d3/%a6, -(%sp)
    movea.l 16(%sp), %a6
    movea.l 20(%sp), %a0
    move.l  24(%sp), %d0
    move.l  28(%sp), %d1
    move.l  32(%sp), %d2
    move.l  36(%sp), %d3
    jsr     -0x120(%a6)
    movem.l (%sp)+, %d2-%d3/%a6
    rts

_loadseg_hook:
    move.l  12(%a1), %d1
    tst.l   %d1
    beq.s   1f
    movem.l %d0-%d7/%a0-%a6, -(%sp)
    move.l  %d1, -(%sp)
    jsr     m4_post_loadseg
    addq.l  #4, %sp
    movem.l (%sp)+, %d0-%d7/%a0-%a6
1:  jmp     (%a6)

_rdch_fix:
    tst.l   4(%a1)              /* fh_Pos < 0? (e.g. -1 with fh_End == 0) */
    blt.s   1f
    move.l  8(%a1), %d4         /* d4 = fh_End */
    cmp.l   4(%a1), %d4         /* fh_End > fh_Pos? */
    ble.s   1f
    jmp     0x008D566E
1:  move.l  8(%a1), %d4
    jmp     0x008D5660

_blit_11b24:
    add.l   %d1, %d0
    move.w  %d0, 0x008E9058
    jmp     _do_blit

_blit_layers_d5:
    move.l  %d0, 0x54(%a3)
    move.w  %d5, 0x008E9058
    jmp     _do_blit

    .globl m4_rpc_call
m4_rpc_call:
    move.l  %a6, -(%sp)
    movea.l 8(%sp), %a0         /* fn */
    move.l  12(%sp), %d0        /* buf */
    move.l  16(%sp), %d1        /* len */
    movea.l 0x00820004, %a6
    addq.b  #1, 0x127(%a6)      /* Forbid: serialize shared 0x8F7000 RPC stack */
    move.l  %sp, %a1            /* save caller SP */
    movea.l #0x008F7000, %sp    /* dedicated 8 KiB stack (0x8F5000..0x8F7000) */
    move.l  %a1, -(%sp)
    move.l  %d1, -(%sp)
    move.l  %d0, -(%sp)
    jsr     (%a0)
    addq.l  #8, %sp
    movea.l (%sp)+, %sp
    move.l  %d0, -(%sp)         /* preserve return value across Permit */
    movea.l 0x00820004, %a6
    jsr     -0x8A(%a6)          /* _LVOPermit */
    move.l  (%sp)+, %d0
    movea.l (%sp)+, %a6
    rts

    .globl m4_qblit_sync
m4_qblit_sync:
    /* Synchronous QBlit (-0x114) / QBSBlit (-0x126): a1 = struct bltnode* */
    movem.l %d2-%d7/%a2-%a6, -(%sp)
    movea.l %a1, %a3                /* a3 = bltnode */
1:  movea.l #0x008E9000, %a0        /* CustomBase */
    movea.l %a3, %a1                /* bltnode */
    movea.l 4(%a3), %a5             /* bltnode->function */
    jsr     (%a5)
    bne.s   1b                      /* bltnode->function returns Z=1 when done (not d0!) */
    btst.b  #6, 8(%a3)              /* CLEANME? */
    beq.s   2f
    movea.l 14(%a3), %a5            /* bltnode->cleanup */
    move.l  %a5, %d0
    beq.s   2f
    movea.l %a3, %a1
    jsr     (%a5)
2:  movem.l (%sp)+, %d2-%d7/%a2-%a6
    rts

    .bss
    .align 4
g_saved_sr:  .space 4
g_saved_sp:  .space 4
g_saved_exc: .space 4
g_boot_arg:  .space 4
