/* M1 Fast Binary TCP Bridge for HP JetDirect 500X (J3265A, J.08.60)
 *
 * Hooks 0x80146E[0xAC] (telnet RX message handler) in RAM — ZERO flash writes.
 * Transmits raw binary TCP segments directly via 0x13F4E / 0x131B8 / 0x13ABA.
 * Pumps J.08.60's 4 cooperative tasks (0x801FAE) so Ethernet/TCP/ARP keep running.
 *
 * Protocol (big-endian):
 *   On start: sends "RDY1" (4 bytes)
 *   0x01 PING:                      -> "PONG" (4 bytes)
 *   0x02 WRITE u32 addr, u32 len,
 *        <len raw bytes>            -> "OK" + u32 len (6 bytes)
 *   0x03 READ  u32 addr, u32 len    -> <len raw bytes>
 *   0x04 CALL  u32 addr, u32 arg    -> "OK" + u32 retval (6 bytes)
 *   0x05 QUIT                       -> "BYE\n" (4 bytes), restores hook & returns
 */

typedef unsigned char  u8;
typedef unsigned short u16;
typedef unsigned int   u32;

/* J.08.60 firmware entry points & globals */
#define FN_MSG_ALLOC    ((u32 (*)(void))0x00013F4E)
#define FN_MSG_FREE     ((void (*)(void *))0x00014034)
#define FN_MSG_SEND     ((int  (*)(void *))0x00013ABA)
#define FN_PKT_ALLOC    ((u32 (*)(u32))0x000131B8)
#define FN_PKT_FREE     ((void (*)(void *, u32))0x0001329A)

#define NET_CFG_BASE    ((volatile u8 *)0x00800BF4)
#define TASK_LIST_HEAD  ((volatile u32 *)0x00801FAE)
#define MSG_TBL_BASE    ((volatile u8 *)0x0080146E)
#define TELNET_OP       0xAC
#define TELNET_ENTRY    ((volatile u32 *)(MSG_TBL_BASE + (TELNET_OP << 4)))

#define EV_TELNET_IDLE  0x051F
#define EV_TCP_RX       0x0521
#define EV_TCP_TX       0x0524
#define EV_TCP_FIN      0x0526
#define EV_TCP_RST      0x0527

#define RING_SIZE       0x8000u   /* 32 KiB */
#define RING_MASK       (RING_SIZE - 1u)
#define MAX_TX_CHUNK    1400u

typedef void (*msg_fn_t)(u8 *msg, u8 *ctx);

/* Placed in NOLOAD .bss (zeroed manually in bridge_main) */
static u8 g_ring[RING_SIZE];
static volatile u32 g_head;
static volatile u32 g_tail;
static volatile u32 g_dropped;
static volatile u8  g_disconnected;
static msg_fn_t g_old_fn;
static u8 *g_session;

static inline u8 *rd_ptr(volatile u8 *base, u32 off) {
    return *(u8 * volatile *)(base + off);
}
static inline void wr_ptr(volatile u8 *base, u32 off, void *val) {
    *(void * volatile *)(base + off) = val;
}
static inline u16 rd16(volatile u8 *base, u32 off) {
    return *(volatile u16 *)(base + off);
}
static inline void wr16(volatile u8 *base, u32 off, u16 val) {
    *(volatile u16 *)(base + off) = val;
}
static inline u32 rd32(volatile u8 *base, u32 off) {
    return *(volatile u32 *)(base + off);
}
static inline void wr32(volatile u8 *base, u32 off, u32 val) {
    *(volatile u32 *)(base + off) = val;
}

static void mem_copy(u8 *dst, const u8 *src, u32 n) {
    /* Fast longword copy when aligned */
    if ((((u32)dst | (u32)src) & 3u) == 0u) {
        u32 *d32 = (u32 *)dst;
        const u32 *s32 = (const u32 *)src;
        while (n >= 4u) {
            *d32++ = *s32++;
            n -= 4u;
        }
        dst = (u8 *)d32;
        src = (const u8 *)s32;
    }
    while (n--) {
        *dst++ = *src++;
    }
}

static void pump_tasks(void) {
    volatile u8 *head = (volatile u8 *)TASK_LIST_HEAD;
    volatile u8 *node = rd_ptr(head, 0);
    while (node != head) {
        void (*fn)(u32) = (void (*)(u32))rd_ptr(node, 8);
        u32 arg = rd32(node, 12);
        if (fn) {
            fn(arg);
        }
        node = rd_ptr(node, 0);
    }
}

/* Replacement handler for 0x80146E[0xAC] */
static void bridge_rx_handler(u8 *msg, u8 *ctx) {
    u16 ev = rd16(msg, 0x18);
    if (ev == EV_TCP_RX) {
        u8 *pkt = rd_ptr(msg, 0x10);
        if (pkt) {
            u8 *data = rd_ptr(pkt, 0x04);
            u32 len  = rd16(pkt, 0x0C);
            u32 h = g_head;
            u32 t = g_tail;
            u32 i;
            for (i = 0; i < len; i++) {
                if ((h - t) < RING_SIZE) {
                    g_ring[h & RING_MASK] = data[i];
                    h++;
                } else {
                    g_dropped++;
                }
            }
            g_head = h;
            FN_PKT_FREE(pkt, 0);
            wr_ptr(msg, 0x10, (void *)0);
        }
        FN_MSG_FREE(msg);
        return;
    }
    if (ev == EV_TELNET_IDLE) {
        /* Swallow J.08.60's 90s telnet idle-timeout event while bridge is active */
        FN_MSG_FREE(msg);
        return;
    }
    if (ev == EV_TCP_FIN || ev == EV_TCP_RST) {
        g_disconnected = 1;
    }
    /* Forward non-data events (FIN/RST/ACK/etc.) to original handler */
    g_old_fn(msg, ctx);
}

static int tcp_send_raw(const u8 *src, u32 len) {
    u32 hdr = (rd16(NET_CFG_BASE, 0) & 1u) ? (0x0Eu + 0x28u) : (0x28u + 0x28u);
    u32 alloc_sz = rd16(NET_CFG_BASE, 0x44);

    while (len > 0u && !g_disconnected) {
        u32 chunk = (len > MAX_TX_CHUNK) ? MAX_TX_CHUNK : len;
        u8 *msg = (u8 *)FN_MSG_ALLOC();
        if (!msg) {
            pump_tasks();
            continue;
        }
        u8 *pkt = (u8 *)FN_PKT_ALLOC(alloc_sz);
        if (!pkt) {
            FN_MSG_FREE(msg);
            pump_tasks();
            continue;
        }
        u8 *p = rd_ptr(pkt, 0x04) + hdr;
        mem_copy(p, src, chunk);
        wr_ptr(pkt, 0x04, p);
        wr16(pkt, 0x0C, (u16)chunk);

        wr16(msg, 0x0C, rd16(g_session, 0x00));
        wr16(msg, 0x0E, 0x0021);
        wr_ptr(msg, 0x10, pkt);
        wr32(msg, 0x14, rd32(g_session, 0x08));
        wr16(msg, 0x18, EV_TCP_TX);
        wr16(msg, 0x1E, 0x0008);

        if (FN_MSG_SEND(msg) != 0) {
            FN_PKT_FREE(pkt, 0x0A);
            wr_ptr(msg, 0x10, (void *)0);
            FN_MSG_FREE(msg);
            pump_tasks();
            continue;
        }
        src += chunk;
        len -= chunk;
        pump_tasks();
    }
    return g_disconnected ? -1 : 0;
}

static int rx_read_exact(u8 *dst, u32 n) {
    while (n > 0u) {
        u32 avail = g_head - g_tail;
        if (avail > 0u) {
            u32 t = g_tail;
            u32 take = (avail < n) ? avail : n;
            u32 i;
            for (i = 0; i < take; i++) {
                dst[i] = g_ring[(t + i) & RING_MASK];
            }
            g_tail = t + take;
            dst += take;
            n   -= take;
        } else {
            if (g_disconnected) return -1;
            pump_tasks();
        }
    }
    return 0;
}

static u32 read_be32(const u8 *b) {
    return ((u32)b[0] << 24) | ((u32)b[1] << 16) | ((u32)b[2] << 8) | (u32)b[3];
}
static void write_be32(u8 *b, u32 v) {
    b[0] = (u8)(v >> 24);
    b[1] = (u8)(v >> 16);
    b[2] = (u8)(v >> 8);
    b[3] = (u8)v;
}

/* Exported RPC table for guest payloads (floppy I/O, input, framebuffer) */
struct RpcTable {
    int (*send)(const u8 *src, u32 len);
    int (*recv)(u8 *dst, u32 len);
    volatile u8 *disconnected;
};
#define RPC_TABLE ((volatile struct RpcTable *)0x008E8800u)

u32 bridge_main(u8 *session) {
    u8 cmd;
    u8 hdr[8];
    u8 rep[8];

    if (!session) session = *(u8 * volatile *)0x0080F572;
    g_session = session;
    g_head = 0;
    g_tail = 0;
    g_dropped = 0;
    g_disconnected = 0;

    RPC_TABLE->send = tcp_send_raw;
    RPC_TABLE->recv = rx_read_exact;
    RPC_TABLE->disconnected = &g_disconnected;

    /* Hook telnet RX opcode 0xAC in RAM */
    g_old_fn = (msg_fn_t)(*TELNET_ENTRY);
    *TELNET_ENTRY = (u32)bridge_rx_handler;

    /* Announce binary mode ready */
    rep[0] = 'R'; rep[1] = 'D'; rep[2] = 'Y'; rep[3] = '1';
    tcp_send_raw(rep, 4);

    while (!g_disconnected) {
        if (rx_read_exact(&cmd, 1) != 0) break;

        if (cmd == 0x01) {
            /* PING */
            rep[0] = 'P'; rep[1] = 'O'; rep[2] = 'N'; rep[3] = 'G';
            tcp_send_raw(rep, 4);
        } else if (cmd == 0x02) {
            /* WRITE addr, len, raw bytes */
            if (rx_read_exact(hdr, 8) != 0) break;
            u32 addr = read_be32(hdr);
            u32 len  = read_be32(hdr + 4);
            if (rx_read_exact((u8 *)addr, len) != 0) break;
            rep[0] = 'O'; rep[1] = 'K';
            write_be32(rep + 2, len);
            tcp_send_raw(rep, 6);
        } else if (cmd == 0x03) {
            /* READ addr, len */
            if (rx_read_exact(hdr, 8) != 0) break;
            u32 addr = read_be32(hdr);
            u32 len  = read_be32(hdr + 4);
            if (tcp_send_raw((const u8 *)addr, len) != 0) break;
        } else if (cmd == 0x04) {
            /* CALL addr, arg */
            if (rx_read_exact(hdr, 8) != 0) break;
            u32 addr = read_be32(hdr);
            u32 arg  = read_be32(hdr + 4);
            u32 ret  = ((u32 (*)(u32))addr)(arg);
            rep[0] = 'O'; rep[1] = 'K';
            write_be32(rep + 2, ret);
            tcp_send_raw(rep, 6);
        } else if (cmd == 0x05) {
            /* QUIT */
            rep[0] = 'B'; rep[1] = 'Y'; rep[2] = 'E'; rep[3] = '\n';
            tcp_send_raw(rep, 4);
            break;
        } else {
            rep[0] = 'E'; rep[1] = 'R'; rep[2] = 'R'; rep[3] = cmd;
            tcp_send_raw(rep, 4);
        }
    }

    /* Always restore original handler */
    *TELNET_ENTRY = (u32)g_old_fn;
    return g_dropped;
}
