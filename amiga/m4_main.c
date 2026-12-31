/* Amiga Kickstart 1.3 + Workbench 1.3.2 harness for HP JetDirect 500X (J3265A)
 *
 * Boot arg (passed in d0/stack to _start, low nibble = mode, bit 4 = DF1 present):
 *   mode 0 : Real Kickstart 1.3 "Insert Disk" screen only
 *   mode 1 : AmigaDOS Shell (DF0: = wb132.adf)
 *   mode 2 : Direct Workbench 1.3.2 desktop
 *   mode 3 : "Insert Disk" screen -> click -> Workbench 1.3.2
 */

typedef unsigned char  u8;
typedef unsigned short u16;
typedef unsigned int   u32;
typedef short          s16;

extern u32  exec_init_resident(u32 eb, u32 romtag, u32 seglist);
extern u32  exec_open_library(u32 eb, const char *name, u32 ver);
extern void exec_add_mem_list(u32 eb, u32 size, u32 attr, int pri, u32 base, const char *name);
extern u32  exec_alloc_abs(u32 eb, u32 bytes, u32 addr);
extern void exec_signal(u32 eb, u32 task, u32 mask);
extern void noop_lvo(void);
extern void m3_exit_to_jd(u32 code);

extern void m4_init_devices(u32 eb);
extern void m4_fire_timers(u32 eb);
extern int  m4_poll_input(u32 *wake_task_out);
extern int  m4_send_frame(const u8 *pl0, const u8 *pl1, u32 plane_sz);
extern int  m4_send_done(u32 code);
extern int  m4_has_rpc(void);

extern volatile u32 g_disk_inserted;
extern volatile u32 g_df1_inserted;
extern volatile u32 g_disk_reads;
extern volatile u32 g_timer_reqs;
extern volatile u32 g_input_events;

#define MEMF_PUBLIC (1u << 0)
#define MEMF_FAST   (1u << 2)

/* Relocated Kickstart 1.3 RomTags (0xFCxxxx -> 0x8Axxxx) */
#define RT_EXEC       0x008A00B6u
#define RT_EXPANSION  0x008A4B64u
#define RT_GRAPHICS   0x008A53E4u
#define RT_LAYERS     0x008C09A4u
#define RT_INTUITION  0x008B3D8Cu
#define RT_KEYMAP     0x008C4B44u
#define RT_RAMLIB     0x008C4528u
#define RT_CONSOLE    0x008C4C6Cu
#define RT_MATHFFP    0x008C3DA4u
#define RT_STRAP      0x008C83E0u
#define RT_WORKBENCH  0x008CB47Cu
#define RT_DOS        0x008D3E62u

static const u32 g_res_modules[] = {
    RT_EXEC, RT_EXPANSION, RT_KEYMAP, RT_RAMLIB, RT_GRAPHICS,
    RT_LAYERS, RT_CONSOLE, RT_INTUITION, RT_MATHFFP, RT_DOS,
    RT_WORKBENCH, RT_STRAP, 0
};

#define RPC_PTR_ADDR  0x008F40F0u

struct M4Result {
    u32 magic;       /* "M4OK" */
    u32 stage;
    u32 mode;
    u32 exec_base;
    u32 gfx_base;
    u32 layers_base;
    u32 intui_base;
    u32 exp_base;
    u32 dos_base;
    u32 disk_reads;
    u32 timer_reqs;
    u32 input_events;
    u32 plane0;
    u32 plane1;
    u16 width;
    u16 height;
    u16 bpr;
    u16 depth;
};

#define RES ((volatile struct M4Result *)0x008F4000)

static const char s_gfx[]   = "graphics.library";
static const char s_lay[]   = "layers.library";
static const char s_intui[] = "intuition.library";
static const char s_exp[]   = "expansion.library";
static const char s_dos[]   = "dos.library";
static const char s_fast[]  = "fast memory";

static void zero_m(void *p, u32 n) {
    u8 *b = (u8 *)p;
    while (n--) *b++ = 0;
}

static u32 hash_planes(const u32 *p0, const u32 *p1, u32 words) {
    u32 h = 0x811C9DC5u;
    u32 i;
    for (i = 0; i < words; i++) {
        h = ((h << 5) | (h >> 27)) ^ p0[i];
        h = ((h << 5) | (h >> 27)) ^ p1[i];
    }
    return h;
}

static volatile u32 g_last_fb_hash = 0;
static volatile u32 g_idle_ticks   = 0;

static volatile u32 g_in_idle = 0;

u32 m4_hal_idle_c(void) {
    if (g_in_idle) return 0;
    g_in_idle = 1;
    u32 wake_task = 0;
    u32 eb = *(volatile u32 *)0x00820004u;
    g_idle_ticks++;

    if (eb) {
        u32 tw = *(volatile u32 *)(eb + 0x1A4);
        if (tw && *(volatile u32 *)tw) {
            u32 sw = *(volatile u32 *)(tw + 0x16);
            if (sw & 0x10u) exec_signal(eb, tw, 0x10u);
        }
        /* Wake up tasks waiting on async timer.device TR_ADDREQUEST */
        m4_fire_timers(eb);
    }

    if (!m4_has_rpc()) {
        if (g_idle_ticks > 200u) {
            RES->disk_reads   = g_disk_reads;
            RES->timer_reqs   = g_timer_reqs;
            RES->input_events = g_input_events;
            m3_exit_to_jd(0xDEAD0002u);
        }
        g_in_idle = 0;
        return 0;
    }

    /* Interactive RPC mode: check framebuffer delta + poll M2IN/M2IR */
    u32 ib = RES->intui_base;
    if (ib && (g_idle_ticks >= 4u || (RES->dos_base == 0 && (RES->mode == 0u || RES->mode == 3u)))) {
        u32 scr = *(volatile u32 *)(ib + 0x3Cu); /* IntuitionBase->ActiveScreen */
        u32 p0 = 0, p1 = 0, psz = 0;
        u16 bpr = 0, h = 0;
        u8  dep = 0;
        if (scr >= 0x00820000u && scr < 0x00940000u) {
            u32 bm  = scr + 0xB8u;
            bpr = *(volatile u16 *)(bm + 0);
            h   = *(volatile u16 *)(bm + 2);
            dep = *(volatile u8  *)(bm + 5);
            p0  = *(volatile u32 *)(bm + 8);
            p1  = *(volatile u32 *)(bm + 12);
            if ((bpr == 80 || bpr == 40) && h >= 100 && h <= 256 && dep >= 2 &&
                p0 >= 0x00820000u && p0 < 0x00900000u &&
                p1 >= 0x00820000u && p1 < 0x00900000u) {
                psz = (u32)bpr * (u32)h;
            } else {
                psz = 0;
            }
        } else if (RES->dos_base == 0 && (RES->mode == 0u || (RES->mode == 3u && !g_disk_inserted))) {
            /* strap 34.4 has no ActiveScreen; 0x82304A is its BitMap struct,
             * not plane 0. Stream the plane pointers stored in that structure. */
            u32 bm = 0x0082304Au;
            bpr = *(volatile u16 *)(bm + 0);
            h   = *(volatile u16 *)(bm + 2);
            dep = *(volatile u8  *)(bm + 5);
            p0  = *(volatile u32 *)(bm + 8);
            p1  = *(volatile u32 *)(bm + 12);
            if (bpr == 40 && h == 200 && dep >= 2 &&
                p0 >= 0x00820000u && p0 < 0x00900000u &&
                p1 >= 0x00820000u && p1 < 0x00900000u) {
                psz = (u32)bpr * (u32)h;
            }
        }
        if (psz) {
            u32 hh = hash_planes((const u32 *)p0, (const u32 *)p1, psz >> 2);
            if (hh != g_last_fb_hash) {
                g_last_fb_hash = hh;
                RES->plane0 = p0;
                RES->plane1 = p1;
                RES->bpr    = bpr;
                RES->height = h;
                RES->depth  = dep;
                RES->width  = (u16)(bpr * 8);
                m4_send_frame((const u8 *)p0, (const u8 *)p1, psz);
                /* In mode 3 (Insert Disk -> click -> WB), once strap has drawn the floppy
                 * (row 100 non-zero), poll M2IN continuously until the user clicks! */
                if (RES->dos_base == 0 && RES->mode == 3u && !g_disk_inserted &&
                    *(const volatile u32 *)(p0 + 40u * 100u + 16u) != 0u) {
                    while (!g_disk_inserted) {
                        volatile u32 d = 0;
                        while (++d < 20000u) {}
                        if (m4_poll_input(&wake_task) != 0) {
                            m4_send_done(0x4D344F4Bu);
                            m3_exit_to_jd(0x4D344F4Bu);
                        }
                    }
                }
            }
        }
        /* Poll keyboard/mouse/quit from host (only after first idle burst so boot is fast) */
        int pr = m4_poll_input(&wake_task);
        if (pr != 0) {
            RES->disk_reads   = g_disk_reads;
            RES->timer_reqs   = g_timer_reqs;
            RES->input_events = g_input_events;
            RES->magic        = 0x4D344F4Bu;
            m4_send_done(0x4D344F4Bu);
            m3_exit_to_jd(0x4D344F4Bu);
        }
    }
    g_in_idle = 0;
    return wake_task;
}

extern void m4_qblit_sync(void);

static void hook_gfx_display_lvos(u32 gb) {
    static const short noop_lvos[] = { -0xD8, -0xDE };
    u32 i;
    for (i = 0; i < 2; i++) {
        u8 *j = (u8 *)(gb + noop_lvos[i]);
        j[0] = 0x4E; j[1] = 0xF9;
        *(u32 *)(j + 2) = (u32)noop_lvo;
    }
    /* Hook LoadView (-0xD2) & WaitTOF (-0x10E) -> _hal_idle (0x8F0018) for strap M2FC/M2IN */
    u8 *lv = (u8 *)(gb - 0xD2);
    lv[0] = 0x4E; lv[1] = 0xF9;
    *(u32 *)(lv + 2) = 0x008F0018u;
    u8 *wt = (u8 *)(gb - 0x10E);
    wt[0] = 0x4E; wt[1] = 0xF9;
    *(u32 *)(wt + 2) = 0x008F0018u;
    /* Hook QBlit (-0x114) & QBSBlit (-0x126) -> synchronous bltnode runner (no CIA-B TOD IRQ) */
    u8 *qb = (u8 *)(gb - 0x114);
    qb[0] = 0x4E; qb[1] = 0xF9;
    *(u32 *)(qb + 2) = (u32)m4_qblit_sync;
    u8 *qbs = (u8 *)(gb - 0x126);
    qbs[0] = 0x4E; qbs[1] = 0xF9;
    *(u32 *)(qbs + 2) = (u32)m4_qblit_sync;
}

static void install_4w_island(u32 island) {
    volatile u16 *p = (volatile u16 *)island;
    u32 r;
    for (r = 0; r < 7u; r++) {
        p[0] = (u16)(0x2079u | (r << 9)); /* movea.l 0x00820004.l, aN */
        p[1] = 0x0082u;
        p[2] = 0x0004u;
        p[3] = 0x4E75u;                   /* rts */
        p += 4;
    }
}

u32 m4_main(u32 eb, u32 boot_arg) {
    u32 mode = boot_arg & 0x0Fu;
    u32 df1_flag = (boot_arg & 0x10u) ? 1u : 0u;
    u32 rpc_ptr = boot_arg & 0xFFFFFFE0u;
    g_df1_inserted = df1_flag;

    zero_m((void *)RES, sizeof(*RES));
    *(volatile u32 *)RPC_PTR_ADDR = rpc_ptr;
    RES->stage = 1;
    RES->mode  = mode;
    RES->exec_base = eb;

    /* Populate ExecBase->ResModules (+0x12C) so FindResident("ramlib.library"/"dos.library"/etc.) works! */
    *(volatile u32 *)(eb + 0x12Cu) = (u32)g_res_modules;

    /* Reserve 64 B trampoline islands at 0x82FFC0 (covers 0x828000..0x837FBF) and
     * 0x847FC0 (covers 0x840000..0x84FFBF), keeping 0x848000..0x89FB00 (~351 KiB) contiguous. */
    if (exec_alloc_abs(eb, 64u, 0x0082FFC0u)) {
        install_4w_island(0x0082FFC0u);
    }
    if (exec_alloc_abs(eb, 64u, 0x00847FC0u)) {
        install_4w_island(0x00847FC0u);
    }

    /* 256 KiB Fast RAM @ 0x900000..0x93FFFF in 32 KiB chunks, leaving 64 B trampoline
     * islands at 0x907FC0, 0x90FFC0, ..., 0x93FFC0 for bsr.w $4.w -> 0x820004 patching. */
    {
        u32 k;
        for (k = 0; k < 8u; k++) {
            u32 chunk_base = 0x00900000u + k * 0x8000u;
            u32 island     = chunk_base + 0x7FC0u;
            exec_add_mem_list(eb, 0x7FC0u, MEMF_FAST | MEMF_PUBLIC, 10, chunk_base, s_fast);
            install_4w_island(island);
        }
    }

    /* Install paravirtualized ciaa/ciab/timer/trackdisk/input/keyboard */
    m4_init_devices(eb);
    RES->stage = 2;

    /* Real Kickstart 1.3 expansion.library */
    exec_init_resident(eb, RT_EXPANSION, 0);
    RES->exp_base = exec_open_library(eb, s_exp, 0);
    RES->stage = 3;

    /* Real Kickstart 1.3 graphics.library */
    exec_init_resident(eb, RT_GRAPHICS, 0);
    u32 gb = exec_open_library(eb, s_gfx, 0);
    RES->gfx_base = gb;
    RES->stage = 4;
    if (!gb) return 0xE001u;
    hook_gfx_display_lvos(gb);

    /* Real Kickstart 1.3 layers + intuition */
    exec_init_resident(eb, RT_LAYERS, 0);
    RES->layers_base = exec_open_library(eb, s_lay, 0);
    RES->stage = 5;
    if (!RES->layers_base) return 0xE002u;

    /* Real Kickstart 1.3 keymap.resource + console.device (needed by intuition.library!) */
    exec_init_resident(eb, RT_KEYMAP, 0);
    exec_init_resident(eb, RT_CONSOLE, 0);

    exec_init_resident(eb, RT_INTUITION, 0);
    RES->intui_base = exec_open_library(eb, s_intui, 0);
    RES->stage = 6;
    if (!RES->intui_base) return 0xE003u;

    if (mode == 0 || mode == 3) {
        /* Mode 0 / 3: Run real Kickstart 1.3 strap 34.4 (Insert Workbench v1.3 disk screen!) */
        g_disk_inserted = 0;
        exec_init_resident(eb, RT_STRAP, 0);
        RES->stage = 7;
    }
    if (mode != 0) {
        /* Mode 1 / 2 / 3: Boot real dos.library 34.3 with DF0: = wb132.adf! */
        g_disk_inserted = 1;
        exec_init_resident(eb, RT_DOS, 0);
        exec_init_resident(eb, RT_RAMLIB, 0);
        RES->stage = 7;
        RES->dos_base = exec_open_library(eb, s_dos, 0);
        RES->stage = 8;
    }

    RES->disk_reads   = g_disk_reads;
    RES->timer_reqs   = g_timer_reqs;
    RES->input_events = g_input_events;
    RES->magic        = 0x4D344F4Bu;  /* "M4OK" */
    return 0x4D344F4Bu;
}
