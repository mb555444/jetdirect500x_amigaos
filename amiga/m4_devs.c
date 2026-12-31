/* M4 Paravirtualized Amiga 1.3 Exec Devices for HP JetDirect 500X (J3265A)
 *
 * Implements:
 *   - timer.device    (backed by 2.500 MHz J3265A timer at 0xE00200/0xE00202)
 *   - trackdisk.device (DF0:, proxying 512 B sectors from wb132.adf via M2DR/M2DS)
 *   - input.device    (full handler chain + synchronous M2IN/M2IR mouse/keyboard injection)
 *   - keyboard.device (minimal matrix/handler stub)
 *   - ciaa/ciab/console stubs (until real console.device is brought up)
 */

typedef unsigned char  u8;
typedef signed char    s8;
typedef unsigned short u16;
typedef unsigned int   u32;
typedef short          s16;
typedef int            s32;

extern void dev_open_stub(void);
extern void dev_close_stub(void);
extern void dev_expunge_stub(void);
extern void dev_beginio_stub(void);
extern void dev_abortio_stub(void);
extern void noop_lvo(void);
extern void exec_add_resource(u32 eb, void *res);
extern void exec_add_device(u32 eb, void *dev);
extern void exec_reply_msg(u32 eb, u32 ioreq);
extern void exec_signal(u32 eb, u32 task, u32 mask);
extern void exec_add_task(u32 eb, u32 task, u32 init_pc, u32 final_pc);
extern u32  exec_wait(u32 eb, u32 sigmask);
extern u32  call_input_handler(u32 code, u32 ie, u32 data);
extern u32  call_input_handler_we(u32 code, u32 ie, u32 data);

/* Optional host RPC table (passed by m1_bridge at 0x8E84C0, NULL in standalone mode) */
struct RpcTable {
    int (*send)(const u8 *src, u32 len);
    int (*recv)(u8 *dst, u32 len);
    volatile u8 *disconnected;
};

#define RPC_PTR_ADDR  0x008F40F0u
extern int m4_rpc_call(const void *fn, const void *buf, u32 len);
extern u32 m4_hal_idle_c(void);
extern int m4_has_rpc(void);

static inline const struct RpcTable *get_rpc(void) {
    return *(const struct RpcTable * volatile *)RPC_PTR_ADDR;
}

/* Amiga IORequest offsets */
#define IO_DEVICE   0x14
#define IO_UNIT     0x18
#define IO_COMMAND  0x1C  /* u16 */
#define IO_FLAGS    0x1E  /* u8 */
#define IO_ERROR    0x1F  /* s8 */
#define IO_ACTUAL   0x20  /* u32 */
#define IO_LENGTH   0x24  /* u32 */
#define IO_DATA     0x28  /* u32 */
#define IO_OFFSET   0x2C  /* u32 */

#define IOF_QUICK   0x01

/* Standard commands */
#define CMD_INVALID   0
#define CMD_RESET     1
#define CMD_READ      2
#define CMD_WRITE     3
#define CMD_UPDATE    4
#define CMD_CLEAR     5
#define CMD_STOP      6
#define CMD_START     7
#define CMD_FLUSH     8

/* trackdisk.device commands */
#define TD_MOTOR         9
#define TD_SEEK          10
#define TD_FORMAT        11
#define TD_REMOVE        12
#define TD_CHANGENUM     13
#define TD_CHANGESTATE   14
#define TD_PROTSTATUS    15
#define TD_RAWREAD       16
#define TD_RAWWRITE      17
#define TD_GETDRIVETYPE  18
#define TD_GETNUMTRACKS  19
#define TD_ADDCHANGEINT  20
#define TD_REMCHANGEINT  21
#define ETD_READ         (0x8000 | CMD_READ)
#define ETD_WRITE        (0x8000 | CMD_WRITE)
#define ETD_UPDATE       (0x8000 | CMD_UPDATE)
#define ETD_CLEAR        (0x8000 | CMD_CLEAR)
#define ETD_MOTOR        (0x8000 | TD_MOTOR)
#define ETD_SEEK         (0x8000 | TD_SEEK)
#define ETD_FORMAT       (0x8000 | TD_FORMAT)

#define TDERR_DiskChanged 29
#define TDERR_WriteProt   28
#define TDERR_SeekError   30
#define TDERR_BadSecNum   23

/* timer.device commands */
#define TR_ADDREQUEST  9
#define TR_GETSYSTIME  10
#define TR_SETSYSTIME  11

/* input.device commands */
#define IND_ADDHANDLER  9
#define IND_REMHANDLER  10
#define IND_WRITEEVENT  11
#define IND_SETTHRESH   12
#define IND_SETPERIOD   13
#define IND_SETMPORT    14
#define IND_SETMTYPE    15
#define IND_SETMTRIG    16

/* keyboard.device commands */
#define KBD_READEVENT       9
#define KBD_READMATRIX      10
#define KBD_ADDRESETHANDLER 11
#define KBD_REMRESETHANDLER 12
#define KBD_RESETHANDLERDONE 13

/* InputEvent classes & codes */
#define IECLASS_RAWKEY     0x01
#define IECLASS_RAWMOUSE   0x02
#define IECLASS_POINTERPOS 0x04
#define IECODE_UP_PREFIX   0x80
#define IECODE_LBUTTON     0x68
#define IECODE_RBUTTON     0x69
#define IECODE_NOBUTTON    0xFF

struct InputEvent {
    u32 ie_NextEvent;
    u8  ie_Class;
    u8  ie_SubClass;
    u16 ie_Code;
    u16 ie_Qualifier;
    s16 ie_X;
    s16 ie_Y;
    u32 ie_TimeStamp_secs;
    u32 ie_TimeStamp_micro;
} __attribute__((packed));

/* Device table layout: 6 LVOs (-36..-6) + 34 B Library header */
struct FakeDev {
    u8  lvo[36];   /* -36 AbortIO, -30 BeginIO, -24 ExtFunc, -18 Expunge, -12 Close, -6 Open */
    u8  hdr[34];
} __attribute__((packed));

static struct FakeDev g_ciaa;
static struct FakeDev g_ciab;
static struct FakeDev g_timer;
static struct FakeDev g_trackdisk;
static struct FakeDev g_input;
static struct FakeDev g_keyboard;

/* Device state */
volatile u32 g_disk_inserted = 0;
volatile u32 g_df1_inserted  = 0;
volatile u32 g_disk_reads    = 0;
volatile u32 g_td_motor      = 0;
volatile u32 g_td_changenum  = 0;
volatile u32 g_timer_reqs    = 0;
volatile u32 g_input_events  = 0;
volatile u32 g_mouse_x       = 0;
volatile u32 g_mouse_y       = 0;
volatile u8  g_mouse_btn     = 0xC0;  /* bit 7 = LMB up, bit 6 = RMB up */
volatile u8  g_key_matrix[16];

#define MAX_TIMERS 8
static u32 g_pending_timers[MAX_TIMERS];
static u32 g_pending_timer_cnt = 0;

/* Input handler list (up to 8 handlers, priority-sorted simple array) */
#define MAX_IH 8
struct IhEntry {
    u32 node;
    u32 code;
    u32 data;
    int pri;
};
static struct IhEntry g_ih[MAX_IH];
static u32 g_ih_count = 0;

static u32 g_sys_secs = 100u;
static u32 g_sys_usecs = 0u;

static void update_sys_time(void) {
    /* Pure-RAM monotonic tick: avoids User-mode access to JetDirect 0xE00200 ASIC timer
     * (in case ASIC enforces Supervisor FC2 on 0xE00xxx and triggers Boot ROM Bus Error). */
    g_sys_usecs += 1000u;
    if (g_sys_usecs >= 1000000u) {
        g_sys_usecs -= 1000000u;
        g_sys_secs++;
    }
}

/* Called from m4_hal_idle_c(): fire oldest queued async timer request so
 * cooperative tasks sleeping on TR_ADDREQUEST wake up cleanly without starving CPU!
 */
void m4_fire_timers(u32 eb) {
    if (g_pending_timer_cnt > 0) {
        u32 ioreq = g_pending_timers[0];
        u32 i;
        for (i = 1; i < g_pending_timer_cnt; i++) {
            g_pending_timers[i - 1] = g_pending_timers[i];
        }
        g_pending_timer_cnt--;
        *(volatile u8 *)(ioreq + IO_ERROR) = 0;
        exec_reply_msg(eb, ioreq);
    }
}

static void zero_b(void *p, u32 n) {
    u8 *b = (u8 *)p;
    while (n--) *b++ = 0;
}

static void set_lvo(u8 *slot, void (*fn)(void)) {
    slot[0] = 0x4E; slot[1] = 0xF9;
    *(u32 *)(slot + 2) = (u32)fn;
}

static void init_dev_hdr(u32 eb, struct FakeDev *d, const char *name, int is_dev) {
    zero_b(d, sizeof(*d));
    set_lvo(d->lvo + 0,  dev_abortio_stub);  /* -36 */
    set_lvo(d->lvo + 6,  dev_beginio_stub);  /* -30 */
    set_lvo(d->lvo + 12, noop_lvo);          /* -24 ExtFunc */
    set_lvo(d->lvo + 18, dev_expunge_stub);  /* -18 Expunge */
    set_lvo(d->lvo + 24, dev_close_stub);    /* -12 Close */
    set_lvo(d->lvo + 30, dev_open_stub);     /* -6  Open */
    d->hdr[8] = is_dev ? 3 : 8;              /* NT_DEVICE=3, NT_RESOURCE=8 */
    *(u32 *)(d->hdr + 10) = (u32)name;
    *(u16 *)(d->hdr + 20) = 34;              /* lib_Version */
    if (is_dev) exec_add_device(eb, d->hdr);
    else        exec_add_resource(eb, d->hdr);
}

static const char s_ciaa[]      = "ciaa.resource";
static const char s_ciab[]      = "ciab.resource";
static const char s_timer[]     = "timer.device";
static const char s_trackdisk[] = "trackdisk.device";
static const char s_input[]     = "input.device";
static const char s_keyboard[]  = "keyboard.device";

#define INPUT_TASK_STACK_LO 0x008F8000u
#define INPUT_TASK_STACK_HI 0x008FA000u
static u8 g_input_task_buf[0x5C] __attribute__((aligned(4)));
static const char s_input_task_name[] = "m4.input";
static void m4_input_task_entry(void);

void m4_init_devices(u32 eb) {
    g_sys_secs = 0;
    g_sys_usecs = 0;
    *(volatile u8 *)0x008E9200u |= 0x40u; /* CIA-A PRA FIR0 (LMB released) */
    g_ih_count = 0;
    zero_b(g_ih, sizeof(g_ih));
    zero_b((void *)g_key_matrix, sizeof(g_key_matrix));

    init_dev_hdr(eb, &g_ciaa,      s_ciaa,      0);
    init_dev_hdr(eb, &g_ciab,      s_ciab,      0);
    init_dev_hdr(eb, &g_timer,     s_timer,     1);
    init_dev_hdr(eb, &g_trackdisk, s_trackdisk, 1);
    init_dev_hdr(eb, &g_input,     s_input,     1);
    init_dev_hdr(eb, &g_keyboard,  s_keyboard,  1);

    /* Dedicated Exec task for input.device handler chain so ObtainSemaphore/Wait works safely */
    zero_b(g_input_task_buf, sizeof(g_input_task_buf));
    g_input_task_buf[8] = 1; /* NT_TASK */
    g_input_task_buf[9] = 20; /* input.device priority */
    *(u32 *)(g_input_task_buf + 0x0A) = (u32)s_input_task_name;
    *(u32 *)(g_input_task_buf + 0x12) = 0x0000FFFFu; /* tc_SigAlloc */
    u32 sp_lo = INPUT_TASK_STACK_LO;
    u32 sp_hi = INPUT_TASK_STACK_HI;
    *(u32 *)(g_input_task_buf + 0x36) = sp_hi; /* tc_SPReg */
    *(u32 *)(g_input_task_buf + 0x3A) = sp_lo; /* tc_SPLower */
    *(u32 *)(g_input_task_buf + 0x3E) = sp_hi; /* tc_SPUpper */
    /* tc_MemEntry (+0x4A) must be a valid empty Exec List */
    *(u32 *)(g_input_task_buf + 0x4A) = (u32)(g_input_task_buf + 0x4E);
    *(u32 *)(g_input_task_buf + 0x4E) = 0;
    *(u32 *)(g_input_task_buf + 0x52) = (u32)(g_input_task_buf + 0x4A);
    g_input_task_buf[0x56] = 10; /* NT_MEMORY */
    exec_add_task(eb, (u32)g_input_task_buf, (u32)m4_input_task_entry, 0);
}

int m4_dev_open(u32 ioreq, u32 unit, u32 flags, u32 dev) {
    (void)flags;
    if (dev == (u32)g_trackdisk.hdr && !(unit == 0u || (unit == 1u && g_df1_inserted))) {
        *(s8 *)(ioreq + IO_ERROR) = -1; /* IOERR_OPENFAIL */
        return -1;
    }
    *(u32 *)(ioreq + IO_DEVICE) = dev;
    *(u32 *)(ioreq + IO_UNIT)   = unit;
    *(s8  *)(ioreq + IO_ERROR)  = 0;
    return 0;
}

/* M2DR/M2DS sector read over M1 TCP (reads `len` bytes starting at byte `offset` on `unit`) */
static int rpc_disk_read(u32 unit, u32 offset, u32 len, u8 *dst) {
    const struct RpcTable *rpc = get_rpc();
    if (!rpc || !rpc->send || !rpc->recv) return -1;

    while (len > 0u) {
        u32 sector = (offset >> 9) | ((unit & 0xFFu) << 24);
        u32 chunk  = (len > 512u) ? 512u : len;
        u8 req[10];
        u8 rep[10];
        req[0] = 'M'; req[1] = '2'; req[2] = 'D'; req[3] = 'R';
        req[4] = (u8)(sector >> 24); req[5] = (u8)(sector >> 16);
        req[6] = (u8)(sector >> 8);  req[7] = (u8)(sector);
        req[8] = (u8)(chunk >> 8);   req[9] = (u8)(chunk);
        if (m4_rpc_call((const void *)rpc->send, req, 10) != 0) return -1;
        if (m4_rpc_call((const void *)rpc->recv, rep, 10) != 0) return -1;
        if (rep[0] != 'M' || rep[1] != '2' || rep[2] != 'D' || rep[3] != 'S') return -1;
        if (m4_rpc_call((const void *)rpc->recv, dst, chunk) != 0) return -1;
        offset += chunk;
        dst    += chunk;
        len    -= chunk;
        g_disk_reads++;
    }
    return 0;
}

/* Dispatch an InputEvent down the registered input.device handler chain */
static void dispatch_input_event(struct InputEvent *ie, int from_host) {
    u32 cur = (u32)ie;
    u32 i;
    for (i = 0; i < g_ih_count && cur; i++) {
        if (!from_host && g_ih[i].pri > 0) {
            /* Internal IND_WRITEEVENT (e.g. console.device class=16): don't let Intuition eat it */
            continue;
        }
        if (g_ih[i].code) {
            u32 ret = from_host
                ? call_input_handler(g_ih[i].code, cur, g_ih[i].data)
                : call_input_handler_we(g_ih[i].code, cur, g_ih[i].data);
            cur = ret;
        }
    }
    g_input_events++;
}

/* Small event queue so multi-event M2IR bursts drain cleanly (1 event per idle cycle) */
#define EV_Q_SIZE 32
static u8 g_ev_q[EV_Q_SIZE][6];
static u32 g_ev_head = 0;
static u32 g_ev_tail = 0;
static int g_input_warmed = 0;

/* Synchronous M2IN / M2IR poll: queues host events and returns m4.input task to wake
 * AFTER caller restores real stack and drops Forbid/g_in_idle. */
int m4_poll_input(u32 *wake_task_out) {
    const struct RpcTable *rpc = get_rpc();
    if (!rpc || !rpc->send || !rpc->recv) return 0;

    if (!g_input_warmed && g_ih_count > 0 && g_disk_inserted) {
        if (wake_task_out) *wake_task_out = (u32)g_input_task_buf;
    }

    if (g_ev_head == g_ev_tail) {
        u8 req[4] __attribute__((aligned(4)));
        u8 hdr[6] __attribute__((aligned(4)));
        req[0] = 'M'; req[1] = '2'; req[2] = 'I'; req[3] = 'N';
        if (m4_rpc_call((const void *)rpc->send, req, 4) != 0) return -1;
        if (m4_rpc_call((const void *)rpc->recv, hdr, 5) != 0) return -1;
        if (hdr[0] != 'M' || hdr[1] != '2' || hdr[2] != 'I' || hdr[3] != 'R') return -1;

        u8 cnt = hdr[4];
        if (cnt > 16) cnt = 16;
        u8 i;
        for (i = 0; i < cnt; i++) {
            u8 rec[6] __attribute__((aligned(2)));
            if (m4_rpc_call((const void *)rpc->recv, rec, 6) != 0) return -1;
            if (rec[0] == 'R') return 1; /* clean exit requested */
            if (!g_disk_inserted) {
                /* On strap "Insert Disk" screen, ignore motion/keys until LMB click
                 * so g_ev_q never fills up and blocks M2IN polling while under Forbid(). */
                if (rec[0] == 'M' && !(rec[1] & 0x80u)) {
                    g_disk_inserted = 1u;
                    g_td_changenum++;
                }
                continue;
            }
            if ((g_ev_head - g_ev_tail) < EV_Q_SIZE) {
                u32 idx = g_ev_head & (EV_Q_SIZE - 1u);
                u32 k;
                for (k = 0; k < 6; k++) g_ev_q[idx][k] = rec[k];
                g_ev_head++;
            }
        }
    }

    if (g_ev_head != g_ev_tail) {
        if (wake_task_out) *wake_task_out = (u32)g_input_task_buf;
    }
    return 0;
}

static void m4_input_task_entry(void) {
    u32 eb = *(volatile u32 *)0x00820004u;
    for (;;) {
        if (!g_input_warmed && g_ih_count > 0 && g_disk_inserted) {
            struct InputEvent ie;
            zero_b(&ie, sizeof(ie));
            update_sys_time();
            ie.ie_Class = IECLASS_RAWKEY;
            ie.ie_Code  = 0x60u; /* Shift down */
            ie.ie_TimeStamp_secs  = g_sys_secs;
            ie.ie_TimeStamp_micro = g_sys_usecs;
            dispatch_input_event(&ie, 1);
            ie.ie_Code  = 0xE0u; /* Shift up */
            dispatch_input_event(&ie, 1);
            g_input_warmed = 1;
        }

        while (g_ev_head != g_ev_tail) {
            u32 idx = g_ev_tail & (EV_Q_SIZE - 1u);
            u8 rec[6];
            u32 k;
            for (k = 0; k < 6; k++) rec[k] = g_ev_q[idx][k];
            g_ev_tail++;

            struct InputEvent ie;
            zero_b(&ie, sizeof(ie));
            update_sys_time();
            ie.ie_TimeStamp_secs  = g_sys_secs;
            ie.ie_TimeStamp_micro = g_sys_usecs;

            if (rec[0] == 'R') continue;
            if (rec[0] == 'M') {
            u8 btn = rec[1];
            u16 x = (u16)(((u16)rec[2] << 8) | rec[3]);
            u16 y = (u16)(((u16)rec[4] << 8) | rec[5]);
            u32 ib = *(volatile u32 *)0x008F4018u;
            s16 dx, dy;
            if (g_disk_inserted && ib >= 0x00820000u && ib < 0x00940000u) {
                /* IntuitionBase->MouseY (+0x44) uses 0..399 virtual coords in 640x200 hires */
                s16 cur_my = *(volatile s16 *)(ib + 0x44u);
                s16 cur_mx = *(volatile s16 *)(ib + 0x46u);
                dx = (s16)((s16)x - cur_mx);
                dy = (s16)(((s16)y * 2) - cur_my);
            } else {
                dx = (s16)x - (s16)g_mouse_x;
                dy = (s16)y - (s16)g_mouse_y;
            }
            g_mouse_x = x;
            g_mouse_y = y;

            /* Sync CIA-A PRA (0x8E9200) bit 6 (FIR0: 0 = LMB pressed, 1 = released) */
            if (btn & 0x80u) *(volatile u8 *)0x008E9200u |= 0x40u;
            else             *(volatile u8 *)0x008E9200u &= (u8)~0x40u;

            /* If waiting on "Insert Disk" (strap mode 3), clicking inserts DF0:! */
            if (!g_disk_inserted && !(btn & 0x80u)) {
                g_disk_inserted = 1u;
                g_td_changenum++;
            }

            ie.ie_Class = IECLASS_RAWMOUSE;
            ie.ie_X = dx;
            ie.ie_Y = dy;
            ie.ie_Qualifier = 0x8000u; /* IEQUALIFIER_RELATIVEMOUSE */
            if (!(btn & 0x80u)) ie.ie_Qualifier |= 0x4000u; /* IEQUALIFIER_LEFTBUTTON */
            if (!(btn & 0x40u)) ie.ie_Qualifier |= 0x2000u; /* IEQUALIFIER_RBUTTON */

            u8 diff = (u8)(btn ^ g_mouse_btn);
            g_mouse_btn = btn;
            if (diff & 0x80u) {
                ie.ie_Code = (btn & 0x80u) ? (IECODE_LBUTTON | IECODE_UP_PREFIX) : IECODE_LBUTTON;
            } else if (diff & 0x40u) {
                ie.ie_Code = (btn & 0x40u) ? (IECODE_RBUTTON | IECODE_UP_PREFIX) : IECODE_RBUTTON;
            } else {
                ie.ie_Code = IECODE_NOBUTTON;
            }
            dispatch_input_event(&ie, 1);
        } else if (rec[0] == 'K' || rec[0] == 'k') {
            u8 code = rec[1] & 0x7Fu;
            int up  = (rec[0] == 'k');
            if (up) g_key_matrix[code >> 3] &= (u8)~(1u << (code & 7));
            else    g_key_matrix[code >> 3] |= (u8)(1u << (code & 7));
            ie.ie_Class = IECLASS_RAWKEY;
            ie.ie_Code  = (u16)(code | (up ? IECODE_UP_PREFIX : 0));
            if (g_key_matrix[0x60 >> 3] & (1u << (0x60 & 7))) ie.ie_Qualifier |= 0x0001u; /* LSHIFT */
            if (g_key_matrix[0x61 >> 3] & (1u << (0x61 & 7))) ie.ie_Qualifier |= 0x0002u; /* RSHIFT */
            if (g_key_matrix[0x63 >> 3] & (1u << (0x63 & 7))) ie.ie_Qualifier |= 0x0008u; /* CONTROL */
            if (g_key_matrix[0x64 >> 3] & (1u << (0x64 & 7))) ie.ie_Qualifier |= 0x0010u; /* LALT */
            dispatch_input_event(&ie, 1);
        }
        }
        exec_wait(eb, (1u << 12));
    }
}

/* PackBits RLE encode `src[0..len-1]` into `dst[0..max_out-1]`; returns encoded len or 0 on overflow */
static u32 rle_pack_append(const u8 *src, u32 len, u8 *dst, u32 pos, u32 max_out) {
    u32 i = 0;
    while (i < len) {
        u32 run = 1;
        while (i + run < len && run < 128u && src[i + run] == src[i]) run++;
        if (run >= 3u) {
            if (pos + 2u > max_out) return 0;
            dst[pos++] = (u8)(257u - run);
            dst[pos++] = src[i];
            i += run;
        } else {
            u32 lit_start = i;
            u32 lit = 0;
            while (i < len && lit < 128u) {
                u32 r2 = 1;
                while (i + r2 < len && r2 < 3u && src[i + r2] == src[i]) r2++;
                if (r2 >= 3u) break;
                i++;
                lit++;
            }
            if (pos + 1u + lit > max_out) return 0;
            dst[pos++] = (u8)(lit - 1u);
            u32 k;
            for (k = 0; k < lit; k++) dst[pos++] = src[lit_start + k];
        }
    }
    return pos;
}

/* Send planar framebuffer via M2FC (PackBits RLE) with M2FB raw fallback */
int m4_send_frame(const u8 *pl0, const u8 *pl1, u32 plane_sz) {
    const struct RpcTable *rpc = get_rpc();
    if (!rpc || !rpc->send) return -1;

    u8 *rle_buf = (u8 *)0x008FA000u;
    u32 max_rle = (plane_sz * 2u < 24576u) ? (plane_sz * 2u) : 24576u;
    u32 pos = rle_pack_append(pl0, plane_sz, rle_buf, 0, max_rle);
    if (pos > 0u) pos = rle_pack_append(pl1, plane_sz, rle_buf, pos, max_rle);
    if (pos > 0u) {
        u8 hdr[12];
        hdr[0] = 'M'; hdr[1] = '2'; hdr[2] = 'F'; hdr[3] = 'C';
        hdr[4]  = (u8)(plane_sz >> 24); hdr[5]  = (u8)(plane_sz >> 16);
        hdr[6]  = (u8)(plane_sz >> 8);  hdr[7]  = (u8)(plane_sz);
        hdr[8]  = (u8)(pos >> 24);      hdr[9]  = (u8)(pos >> 16);
        hdr[10] = (u8)(pos >> 8);       hdr[11] = (u8)(pos);
        if (m4_rpc_call((const void *)rpc->send, hdr, 12) != 0) return -1;
        if (m4_rpc_call((const void *)rpc->send, rle_buf, pos) != 0) return -1;
        return 0;
    }

    u8 hdr[8];
    hdr[0] = 'M'; hdr[1] = '2'; hdr[2] = 'F'; hdr[3] = 'B';
    hdr[4] = (u8)(plane_sz >> 24); hdr[5] = (u8)(plane_sz >> 16);
    hdr[6] = (u8)(plane_sz >> 8);  hdr[7] = (u8)(plane_sz);
    if (m4_rpc_call((const void *)rpc->send, hdr, 8) != 0) return -1;
    if (m4_rpc_call((const void *)rpc->send, pl0, plane_sz) != 0) return -1;
    if (m4_rpc_call((const void *)rpc->send, pl1, plane_sz) != 0) return -1;
    return 0;
}

int m4_send_done(u32 code) {
    const struct RpcTable *rpc = get_rpc();
    if (!rpc || !rpc->send) return -1;
    u8 buf[8];
    buf[0] = 'M'; buf[1] = '2'; buf[2] = 'D'; buf[3] = 'N';
    buf[4] = (u8)(code >> 24); buf[5] = (u8)(code >> 16);
    buf[6] = (u8)(code >> 8);  buf[7] = (u8)(code);
    return m4_rpc_call((const void *)rpc->send, buf, 8);
}

int m4_has_rpc(void) {
    const struct RpcTable *rpc = get_rpc();
    return (rpc && rpc->send && rpc->recv) ? 1 : 0;
}

void m4_dev_beginio(u32 ioreq, u32 dev) {
    u32 eb  = *(volatile u32 *)0x00820004u;
    u16 cmd = *(volatile u16 *)(ioreq + IO_COMMAND);
    u8  flg = *(volatile u8  *)(ioreq + IO_FLAGS);
    s8  err = 0;

    *(volatile u32 *)(ioreq + IO_ACTUAL) = 0;

    if (dev == (u32)g_timer.hdr) {
        update_sys_time();
        if (cmd == TR_GETSYSTIME) {
            *(volatile u32 *)(ioreq + 0x20) = g_sys_secs;
            *(volatile u32 *)(ioreq + 0x24) = g_sys_usecs;
            g_timer_reqs++;
        } else if (cmd == TR_SETSYSTIME) {
            g_sys_secs  = *(volatile u32 *)(ioreq + 0x20);
            g_sys_usecs = *(volatile u32 *)(ioreq + 0x24);
        } else if (cmd == TR_ADDREQUEST) {
            g_timer_reqs++;
            if (!(flg & IOF_QUICK)) {
                /* Async SendIO timer: queue it and fire from m4_hal_idle_c() so
                 * timer tasks don't starve DF0: while still waking up properly!
                 */
                if (g_pending_timer_cnt < MAX_TIMERS) {
                    g_pending_timers[g_pending_timer_cnt++] = ioreq;
                }
                return;
            }
        }
    } else if (dev == (u32)g_trackdisk.hdr) {
        u16 base_cmd = cmd & 0x7FFFu;
        u32 unit = *(volatile u32 *)(ioreq + IO_UNIT);
        u32 ins  = (unit == 1u) ? g_df1_inserted : g_disk_inserted;
        if (base_cmd == CMD_READ) {
            if (!ins) {
                err = TDERR_DiskChanged;
            } else {
                u32 len  = *(volatile u32 *)(ioreq + IO_LENGTH);
                u32 off  = *(volatile u32 *)(ioreq + IO_OFFSET);
                u8 *data = (u8 *)(*(volatile u32 *)(ioreq + IO_DATA));
                if (off + len > 901120u) {
                    err = TDERR_BadSecNum;
                } else if (rpc_disk_read(unit, off, len, data) == 0) {
                    *(volatile u32 *)(ioreq + IO_ACTUAL) = len;
                } else {
                    err = TDERR_DiskChanged;
                }
            }
        } else if (base_cmd == CMD_WRITE || base_cmd == TD_FORMAT) {
            err = TDERR_WriteProt;
        } else if (base_cmd == TD_MOTOR) {
            *(volatile u32 *)(ioreq + IO_ACTUAL) = g_td_motor;
            g_td_motor = *(volatile u32 *)(ioreq + IO_LENGTH) ? 1u : 0u;
        } else if (cmd == TD_CHANGENUM) {
            *(volatile u32 *)(ioreq + IO_ACTUAL) = g_td_changenum;
        } else if (cmd == TD_CHANGESTATE) {
            if (!ins && unit == 0u && m4_has_rpc()) {
                u32 wt = m4_hal_idle_c();
                if (wt) exec_signal(eb, wt, (1u << 12));
                ins = g_disk_inserted;
            }
            *(volatile u32 *)(ioreq + IO_ACTUAL) = ins ? 0u : 1u;
        } else if (cmd == TD_PROTSTATUS) {
            *(volatile u32 *)(ioreq + IO_ACTUAL) = 1u; /* write-protected */
        } else if (cmd == TD_GETDRIVETYPE) {
            *(volatile u32 *)(ioreq + IO_ACTUAL) = 1u; /* DRIVE3_5 */
        } else if (cmd == TD_GETNUMTRACKS) {
            *(volatile u32 *)(ioreq + IO_ACTUAL) = 160u;
        }
    } else if (dev == (u32)g_input.hdr) {
        if (cmd == IND_ADDHANDLER) {
            u32 node = *(volatile u32 *)(ioreq + IO_DATA);
            if (node && g_ih_count < MAX_IH) {
                int pri  = (int)(signed char)(*(volatile u8 *)(node + 9));
                u32 data = *(volatile u32 *)(node + 14);
                u32 code = *(volatile u32 *)(node + 18);
                /* Insert sorted by descending priority (intuition pri=50 before console pri=0!) */
                u32 pos = g_ih_count;
                while (pos > 0 && g_ih[pos - 1].pri < pri) {
                    g_ih[pos].node = g_ih[pos - 1].node;
                    g_ih[pos].pri  = g_ih[pos - 1].pri;
                    g_ih[pos].data = g_ih[pos - 1].data;
                    g_ih[pos].code = g_ih[pos - 1].code;
                    pos--;
                }
                g_ih[pos].node = node;
                g_ih[pos].pri  = pri;
                g_ih[pos].data = data;
                g_ih[pos].code = code;
                g_ih_count++;
            }
        } else if (cmd == IND_REMHANDLER) {
            u32 node = *(volatile u32 *)(ioreq + IO_DATA);
            u32 i;
            for (i = 0; i < g_ih_count; i++) {
                if (g_ih[i].node == node) {
                    u32 last = --g_ih_count;
                    g_ih[i].node = g_ih[last].node;
                    g_ih[i].code = g_ih[last].code;
                    g_ih[i].data = g_ih[last].data;
                    g_ih[i].pri  = g_ih[last].pri;
                    break;
                }
            }
        } else if (cmd == IND_WRITEEVENT) {
            u32 ie = *(volatile u32 *)(ioreq + IO_DATA);
            if (ie) dispatch_input_event((struct InputEvent *)ie, 0);
        }
    } else if (dev == (u32)g_keyboard.hdr) {
        if (cmd == KBD_READMATRIX) {
            u32 len  = *(volatile u32 *)(ioreq + IO_LENGTH);
            u8 *data = (u8 *)(*(volatile u32 *)(ioreq + IO_DATA));
            u32 i;
            if (len > 16u) len = 16u;
            for (i = 0; i < len; i++) data[i] = g_key_matrix[i];
            *(volatile u32 *)(ioreq + IO_ACTUAL) = len;
        }
    }

    *(volatile u8 *)(ioreq + IO_ERROR) = (u8)err;
    if (!(flg & IOF_QUICK)) {
        exec_reply_msg(eb, ioreq);
    }
}

void m4_post_loadseg(u32 seg_bptr)
{
    u32 first_bptr = seg_bptr;
    while (seg_bptr >= 0x200000u && seg_bptr < 0x280000u) {
        u32 seg_addr = seg_bptr << 2;
        u32 size_bytes = *(volatile u32 *)(seg_addr - 4u);
        u32 next_bptr  = *(volatile u32 *)seg_addr;
        if (size_bytes >= 16u && size_bytes < 0x100000u) {
            volatile u16 *w = (volatile u16 *)(seg_addr + 4u);
            u32 nwords = (size_bytes - 8u) >> 1;
            u32 i;
            for (i = 0; i + 2u < nwords; i++) {
                u16 op = w[i];
                /* move.l / movea.l $00000004.l, <ea> -> $00820004.l (SysBase) */
                if ((op & 0xF03Fu) == 0x2039u && w[i + 1] == 0x0000u && w[i + 2] == 0x0004u) {
                    w[i + 1] = 0x0082u;
                }
                /* movea.l $4.w, a0..a6 -> bsr.w nearest 32K trampoline island (Chip or Fast RAM) */
                else if ((op & 0xF1FFu) == 0x2078u && w[i + 1] == 0x0004u) {
                    u32 reg = (op >> 9) & 7u;
                    if (reg < 7u) {
                        u32 pc_next = (u32)(&w[i + 1]);
                        u32 target = 0;
                        if (pc_next >= 0x00900000u && pc_next < 0x00940000u) {
                            u32 k = (pc_next - 0x00900000u) >> 15;
                            target = 0x00907FC0u + k * 0x8000u + reg * 8u;
                        } else if (pc_next >= 0x00828000u && pc_next < 0x00837FC0u) {
                            target = 0x0082FFC0u + reg * 8u;
                        } else if (pc_next >= 0x00840000u && pc_next < 0x0084FFC0u) {
                            target = 0x00847FC0u + reg * 8u;
                        }
                        if (target && *(volatile u16 *)target == (u16)(0x2079u | (reg << 9))) {
                            s32 disp = (s32)target - (s32)pc_next;
                            if (disp >= -32768 && disp <= 32767) {
                                w[i] = 0x6100u;
                                w[i + 1] = (u16)(s16)disp;
                            }
                        }
                    }
                }
                /* move.l a6, $00000000.l (e.g. SetPatch) -> $00820000.l */
                else if (op == 0x23CEu && w[i + 1] == 0x0000u && w[i + 2] == 0x0000u) {
                    w[i + 1] = 0x0082u;
                }
                /* Amiga A500/A2000 RTC @ 0x00DC0000 / 0x00D80000 (c:SetClock) -> zeroed 0x8E9380 */
                else if ((op == 0x00DCu || op == 0x00D8u) && w[i + 1] == 0x0000u) {
                    w[i]     = 0x008Eu;
                    w[i + 1] = 0x9380u;
                }
                /* c:FF (FastFonts) patches graphics.library Text() and loops; skip it cleanly */
                else if (op == 0x1CDAu && w[i + 1] == 0x1D5Au && w[i + 2] == 0x0077u) {
                    volatile u16 *w0 = (volatile u16 *)((first_bptr << 2) + 4u);
                    w0[0] = 0x7000u; /* moveq #0, d0 */
                    w0[1] = 0x4E75u; /* rts */
                    return;
                }
                /* c:SetPatch checks Kickstart for 0xE2EF (`cmpi.w #$e2ef,(a0); beq; tst.w $1.w`)
                 * and overwrites TRAP vectors 0xC0..0xFC; skip it cleanly! */
                else if (i + 4u < nwords &&
                         op == 0x0C50u && w[i + 1] == 0xE2EFu && w[i + 2] == 0x6704u &&
                         w[i + 3] == 0x4A78u && w[i + 4] == 0x0001u) {
                    volatile u16 *w0 = (volatile u16 *)((first_bptr << 2) + 4u);
                    w0[0] = 0x7000u; /* moveq #0, d0 */
                    w0[1] = 0x4E75u; /* rts */
                    return;
                }
            }
            /* In M4 Shell mode (RES->mode == 1), skip LoadWB and EndCLI so S:Startup-Sequence
             * drops cleanly to the interactive `1>` AmigaDOS Shell prompt! */
            if (*(volatile u32 *)0x008F4008u == 1u) {
                volatile u16 *w0 = (volatile u16 *)((first_bptr << 2) + 4u);
                if (seg_bptr == first_bptr && size_bytes == 0x220u &&
                    w[0] == 0x48E7u && w[1] == 0x8080u) {
                    w0[0] = 0x7000u; /* moveq #0, d0 */
                    w0[1] = 0x4E75u; /* rts */
                    return;
                }
                if (seg_bptr == first_bptr && size_bytes == 0x144u &&
                    w[0] == 0x286Au && w[8] == 0x49FAu && w[9] == 0xFFEEu && w[10] == 0x286Cu &&
                    next_bptr >= 0x200000u && next_bptr < 0x280000u &&
                    *(volatile u32 *)((next_bptr << 2) - 4u) < 0x200u) {
                    w0[0] = 0x7000u; /* moveq #0, d0 */
                    w0[1] = 0x4E75u; /* rts (called via jsr 4(a3)) */
                    return;
                }
            }
        }
        seg_bptr = next_bptr;
    }
}
