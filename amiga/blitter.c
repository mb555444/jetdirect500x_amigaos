/* Compact, accurate software Amiga Agnus Blitter for HP JetDirect 500X (68000)
 *
 * Reads/updates standard custom chip registers at 0x8E9000..0x8E907F:
 *   0x40 BLTCON0, 0x42 BLTCON1, 0x44 BLTAFWM, 0x46 BLTALWM
 *   0x48 BLTCPT,  0x4C BLTBPT,  0x50 BLTAPT,  0x54 BLTDPT
 *   0x58 BLTSIZE (trigger: H = (v>>6)&0x3FF, 0->1024; W = v&0x3F, 0->64)
 *   0x60 BLTCMOD, 0x62 BLTBMOD, 0x64 BLTAMOD, 0x66 BLTDMOD
 *   0x70 BLTCDAT, 0x72 BLTBDAT, 0x74 BLTADAT
 *
 * Supports: A/B/C/D channels, full 256-minterm LF table, A/B barrel shifts,
 *           first/last word masks, ascending & descending modes, inclusive/
 *           exclusive fill mode, and line mode (1-pixel Bresenham).
 */

typedef unsigned char  u8;
typedef unsigned short u16;
typedef short          s16;
typedef unsigned int   u32;

#define CUST_BASE 0x008E9000u

static inline u16 cr16(u32 off) { return *(volatile u16 *)(CUST_BASE + off); }
static inline void cw16(u32 off, u16 v) { *(volatile u16 *)(CUST_BASE + off) = v; }
static inline u32 cr32(u32 off) { return *(volatile u32 *)(CUST_BASE + off); }
static inline void cw32(u32 off, u32 v) { *(volatile u32 *)(CUST_BASE + off) = v; }

static inline u16 rd_w(u32 addr) {
    return *(volatile u16 *)(addr & 0x00FFFFFEu);
}
static inline void wr_w(u32 addr, u16 v) {
    /* Safety: only allow writes into Amiga RAM (0x820000..0x9FFFFF) */
    addr &= 0x00FFFFFEu;
    if (addr >= 0x00820000u && addr < 0x00A00000u) {
        *(volatile u16 *)addr = v;
    }
}

static inline u16 minterm(u16 a, u16 b, u16 c, u8 lf) {
    u16 res = 0;
    if (lf & 0x80) res |= (u16)( a &  b &  c);
    if (lf & 0x40) res |= (u16)( a &  b & ~c);
    if (lf & 0x20) res |= (u16)( a & ~b &  c);
    if (lf & 0x10) res |= (u16)( a & ~b & ~c);
    if (lf & 0x08) res |= (u16)(~a &  b &  c);
    if (lf & 0x04) res |= (u16)(~a &  b & ~c);
    if (lf & 0x02) res |= (u16)(~a & ~b &  c);
    if (lf & 0x01) res |= (u16)(~a & ~b & ~c);
    return res;
}

void amiga_blit(u32 bltsize_in) {
    u16 bltsize = (u16)bltsize_in;
    u16 con0 = cr16(0x40);
    u16 con1 = cr16(0x42);
    u16 afwm = cr16(0x44);
    u16 alwm = cr16(0x46);
    u32 cpt  = cr32(0x48);
    u32 bpt  = cr32(0x4C);
    u32 apt  = cr32(0x50);
    u32 dpt  = cr32(0x54);
    s16 cmod = (s16)cr16(0x60);
    s16 bmod = (s16)cr16(0x62);
    s16 amod = (s16)cr16(0x64);
    s16 dmod = (s16)cr16(0x66);
    u16 cdat = cr16(0x70);
    u16 bdat = cr16(0x72);
    u16 adat = cr16(0x74);

    u32 h = (bltsize >> 6) & 0x3FFu;
    u32 w = bltsize & 0x3Fu;
    if (h == 0) h = 1024;
    if (w == 0) w = 64;

    u8  ash  = (u8)(con0 >> 12);
    u8  bsh  = (u8)(con1 >> 12);
    u8  lf   = (u8)(con0 & 0xFFu);
    u8  usea = (u8)((con0 >> 11) & 1u);
    u8  useb = (u8)((con0 >> 10) & 1u);
    u8  usec = (u8)((con0 >>  9) & 1u);
    u8  used = (u8)((con0 >>  8) & 1u);

    /* Line mode (exact Amiga HRM Bresenham: SIGN = bit 6 of BLTCON1, ONEDOT = bit 1) */
    if (con1 & 1u) {
        u16 one_dot = (con1 & 2u) ? 1u : 0u;
        int sign    = (con1 & 0x40u) ? 1 : 0;
        s16 err     = (s16)apt;
        u16 a_shift = ash;
        int sud     = (con1 >> 4) & 1;  /* 0: Y major, 1: X major */
        int sul     = (con1 >> 3) & 1;
        int aul     = (con1 >> 2) & 1;
        int row_drawn = 0;
        u32 row;
        for (row = 0; row < h; row++) {
            u16 cval = usec ? rd_w(cpt) : cdat;
            u16 aval = (u16)(adat >> a_shift);
            u16 bval = (bdat & 1u) ? 0xFFFFu : 0x0000u;
            if (one_dot && row_drawn) aval = 0;
            u16 out = minterm(aval, bval, cval, lf);
            if (used) wr_w(cpt, out);
            row_drawn = 1;
            bdat = (u16)((bdat << 1) | (bdat >> 15));

            int dx = 0, dy = 0;
            /* AUL = major-axis sign, SUL = minor-axis sign (for both SUD=0 Y-major & SUD=1 X-major) */
            if (sud == 0) {
                /* Y major: always step Y (AUL), step X (SUL) when !sign */
                dy = aul ? -1 : 1;
                row_drawn = 0;
                if (!sign) dx = sul ? -1 : 1;
            } else {
                /* X major: always step X (AUL), step Y (SUL) when !sign */
                dx = aul ? -1 : 1;
                if (!sign) { dy = sul ? -1 : 1; row_drawn = 0; }
            }
            if (!sign) {
                err = (s16)(err + amod);
            } else {
                err = (s16)(err + bmod);
            }
            sign = (err < 0) ? 1 : 0;

            if (dx > 0) {
                a_shift++;
                if (a_shift == 16) { a_shift = 0; cpt += 2; }
            } else if (dx < 0) {
                if (a_shift == 0) { a_shift = 15; cpt -= 2; }
                else a_shift--;
            }
            if (dy > 0) cpt += (u32)(s16)cmod;
            else if (dy < 0) cpt -= (u32)(s16)cmod;
        }
        cw32(0x48, cpt);
        cw32(0x54, cpt);
        cw16(0x02, cr16(0x02) & ~(1u << 14));
        return;
    }

    int desc = (con1 & 0x02u) ? 1 : 0;
    int fill_inc = (con1 & 0x08u) ? 1 : 0;
    int fill_exc = (con1 & 0x10u) ? 1 : 0;
    int fill_on  = fill_inc | fill_exc;
    int fci_init = (con1 & 0x04u) ? 1 : 0;

    /* Fast path: solid clear (lf==0x00) or solid fill (lf==0xFF), ascending, no fill */
    if (!desc && !fill_on && used && !usea && !useb && !usec && (lf == 0x00u || lf == 0xFFu)) {
        u16 val = (lf == 0xFFu) ? 0xFFFFu : 0x0000u;
        u32 val32 = (lf == 0xFFu) ? 0xFFFFFFFFu : 0x00000000u;
        u32 dstride = (w << 1) + (u32)(int)dmod;
        u32 y;
        for (y = 0; y < h; y++) {
            u32 addr = dpt & 0x00FFFFFEu;
            if (addr >= 0x00820000u && addr + (w << 1) <= 0x00A00000u) {
                u32 rem = w;
                if ((addr & 3u) && rem) {
                    *(volatile u16 *)addr = val;
                    addr += 2u;
                    rem--;
                }
                volatile u32 *p32 = (volatile u32 *)addr;
                while (rem >= 2u) {
                    *p32++ = val32;
                    rem -= 2u;
                }
                if (rem) {
                    *(volatile u16 *)p32 = val;
                }
            }
            dpt += dstride;
        }
        cw32(0x54, dpt);
        cw16(0x02, cr16(0x02) & ~(1u << 14));
        return;
    }

    /* Fast path: ascending non-fill copy/solid/mask (covers RectFill, Text, gadgets!) */
    if (!desc && !fill_on && used && (ash == 0) && (bsh == 0) && (dpt >= 0x00820000u) && (dpt < 0x00A00000u)) {
        u32 y, x;
        u32 dmod32 = (u32)(int)dmod;
        u32 amod32 = (u32)(int)amod;
        u32 bmod32 = (u32)(int)bmod;
        u32 cmod32 = (u32)(int)cmod;
        for (y = 0; y < h; y++) {
            volatile u16 *dp = (volatile u16 *)(dpt & 0x00FFFFFEu);
            for (x = 0; x < w; x++) {
                u16 a_raw = usea ? rd_w(apt) : adat;
                u16 b_raw = useb ? rd_w(bpt) : bdat;
                u16 c_val = usec ? rd_w(cpt) : cdat;
                if (usea) apt += 2u;
                if (useb) bpt += 2u;
                if (usec) cpt += 2u;
                if (x == 0)     a_raw &= afwm;
                if (x == w - 1) a_raw &= alwm;
                u16 d_val;
                if (lf == 0xF0u)      d_val = a_raw;
                else if (lf == 0xCAu) d_val = (u16)((a_raw & b_raw) | (~a_raw & c_val));
                else if (lf == 0xC0u) d_val = (u16)(a_raw & b_raw);
                else if (lf == 0x0Au) d_val = (u16)(c_val & ~a_raw);
                else if (lf == 0x3Au) d_val = (u16)((c_val & ~a_raw) | (a_raw & ~b_raw));
                else if (lf == 0xFAu) d_val = (u16)(a_raw | c_val);
                else if (lf == 0x00u) d_val = 0;
                else if (lf == 0xFFu) d_val = 0xFFFFu;
                else                  d_val = minterm(a_raw, b_raw, c_val, lf);
                *dp++ = d_val;
            }
            dpt = (u32)dp + dmod32;
            if (usea) apt += amod32;
            if (useb) bpt += bmod32;
            if (usec) cpt += cmod32;
        }
        cw32(0x48, cpt);
        cw32(0x4C, bpt);
        cw32(0x50, apt);
        cw32(0x54, dpt);
        cw16(0x02, cr16(0x02) & ~(1u << 14));
        return;
    }

    u16 a_old = 0, b_old = 0;
    u32 y, x;
    for (y = 0; y < h; y++) {
        int fc = fci_init;
        for (x = 0; x < w; x++) {
            u16 a_raw = usea ? rd_w(apt) : adat;
            u16 b_raw = useb ? rd_w(bpt) : bdat;
            u16 c_val = usec ? rd_w(cpt) : cdat;

            if (usea) apt = desc ? (apt - 2u) : (apt + 2u);
            if (useb) bpt = desc ? (bpt - 2u) : (bpt + 2u);
            if (usec) cpt = desc ? (cpt - 2u) : (cpt + 2u);

            u16 mask = 0xFFFFu;
            if (x == 0)     mask &= afwm;
            if (x == w - 1) mask &= alwm;
            a_raw &= mask;

            u16 a_sh, b_sh;
            if (desc) {
                a_sh = ash ? (u16)(((u32)a_raw << ash) | ((u32)a_old >> (16u - ash))) : a_raw;
                b_sh = bsh ? (u16)(((u32)b_raw << bsh) | ((u32)b_old >> (16u - bsh))) : b_raw;
            } else {
                a_sh = ash ? (u16)(((u32)a_old << (16u - ash)) | ((u32)a_raw >> ash)) : a_raw;
                b_sh = bsh ? (u16)(((u32)b_old << (16u - bsh)) | ((u32)b_raw >> bsh)) : b_raw;
            }
            a_old = a_raw;
            b_old = b_raw;

            u16 d_val = minterm(a_sh, b_sh, c_val, lf);

            if (fill_on) {
                u16 out = 0;
                int bit;
                for (bit = 0; bit < 16; bit++) {
                    int b = (d_val >> bit) & 1;
                    int next_fc = fc ^ b;
                    int ob = fill_inc ? (fc | b) : next_fc;
                    if (ob) out |= (u16)(1u << bit);
                    fc = next_fc;
                }
                d_val = out;
            }

            if (used) {
                wr_w(dpt, d_val);
                dpt = desc ? (dpt - 2u) : (dpt + 2u);
            }
        }
        if (usea) apt = desc ? (apt - (u32)(int)amod) : (apt + (u32)(int)amod);
        if (useb) bpt = desc ? (bpt - (u32)(int)bmod) : (bpt + (u32)(int)bmod);
        if (usec) cpt = desc ? (cpt - (u32)(int)cmod) : (cpt + (u32)(int)cmod);
        if (used) dpt = desc ? (dpt - (u32)(int)dmod) : (dpt + (u32)(int)dmod);
    }

    cw32(0x48, cpt);
    cw32(0x4C, bpt);
    cw32(0x50, apt);
    cw32(0x54, dpt);
    cw16(0x02, cr16(0x02) & ~(1u << 14)); /* BBUSY=0 */
}
