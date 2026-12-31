/* Runtime Kickstart relocation and JetDirect-specific patch application. */
typedef unsigned char  u8;
typedef unsigned short u16;
typedef unsigned int   u32;

#define ROM_ADDR       0x008A0000u
#define ROM_SIZE       0x00040000u
#define ROM_OLD_BASE   0x00FC0000u
#define ROM_DELTA      0x00720000u
#define BPTR_DELTA     0x001C8000u
#define ROMDATA_ADDR   0x008E9400u
#define RTB_SIZE       4020u
#define ROMDATA_LIMIT  0x008F0000u

static u32 read_be32(const volatile u8 *p) {
    return ((u32)p[0] << 24) | ((u32)p[1] << 16) | ((u32)p[2] << 8) | p[3];
}

static u16 read_be16(const volatile u8 *p) {
    return (u16)(((u16)p[0] << 8) | p[1]);
}

static void write_be32(volatile u8 *p, u32 v) {
    p[0] = (u8)(v >> 24);
    p[1] = (u8)(v >> 16);
    p[2] = (u8)(v >> 8);
    p[3] = (u8)v;
}

static u32 amiga_checksum(const u8 *rom) {
    u32 sum = 0;
    u32 off;
    for (off = 0; off < ROM_SIZE; off += 4) {
        u32 value = read_be32(rom + off);
        u32 next = sum + value;
        if (next < sum) next++;
        sum = next;
    }
    return sum;
}

static int rtb_byte(const u8 *rtb, u32 *pos, u32 end, u8 *out) {
    if (*pos >= end) return 0;
    *out = rtb[(*pos)++];
    return 1;
}

static int rtb_long(const u8 *rtb, u32 *pos, u32 end, u32 *out) {
    u8 a, b, c, d;
    if (!rtb_byte(rtb, pos, end, &a) ||
        !rtb_byte(rtb, pos, end, &b) ||
        !rtb_byte(rtb, pos, end, &c) ||
        !rtb_byte(rtb, pos, end, &d)) return 0;
    *out = ((u32)a << 24) | ((u32)b << 16) | ((u32)c << 8) | d;
    return 1;
}

static int apply_plain_reloc(u8 *rom, u32 offset) {
    u32 value;
    if (offset > ROM_SIZE - 4u || (offset & 1u)) return 0;
    value = read_be32(rom + offset);
    if (value >= ROM_OLD_BASE && value < 0x01000000u)
        write_be32(rom + offset, value - ROM_DELTA);
    return 1;
}

static int apply_rtb(u8 *rom, const u8 *rtb) {
    u32 pos = 8;
    u32 address;
    u32 delta;
    u32 offset;
    u8 byte, high;

    address = read_be32(rtb + 4);
    if (!apply_plain_reloc(rom, address)) return 0;

    for (;;) {
        if (!rtb_byte(rtb, &pos, RTB_SIZE, &byte)) return 0;
        if (byte) {
            address += byte;
        } else {
            if ((pos - 4u) & 1u) {
                if (!rtb_byte(rtb, &pos, RTB_SIZE, &byte)) return 0;
            }
            if (!rtb_byte(rtb, &pos, RTB_SIZE, &high)) return 0;
            if (high) {
                if (!rtb_byte(rtb, &pos, RTB_SIZE, &byte)) return 0;
                delta = ((u32)high << 8) | byte;
            } else {
                while ((pos - 4u) & 3u) {
                    if (!rtb_byte(rtb, &pos, RTB_SIZE, &byte)) return 0;
                }
                if (!rtb_long(rtb, &pos, RTB_SIZE, &delta)) return 0;
                if (delta == 0xFFFFFFFFu) break;
                if (delta == 0) return 0;
            }
            address += delta;
        }
        if (!apply_plain_reloc(rom, address)) return 0;
    }

    /* SKick stores the 1.3 BCPL BPTR slots as absolute ROM offsets. */
    for (;;) {
        if (!rtb_long(rtb, &pos, RTB_SIZE, &offset)) return 0;
        if (!offset) break;
        if (offset > ROM_SIZE - 4u || (offset & 1u)) return 0;
        address = read_be32(rom + offset);
        if (address < 0x003F3000u || address >= 0x003FFFFFu) return 0;
        write_be32(rom + offset, address - BPTR_DELTA);
    }
    return 1;
}

static int apply_runtime_patch_manifest(u8 *rom, const u8 *manifest, u32 limit) {
    u32 pos = 12;
    u32 count;
    u32 total;
    u32 i;

    if (manifest[0] != 'M' || manifest[1] != '4' ||
        manifest[2] != 'P' || manifest[3] != 'T') return 0;
    if (read_be16(manifest + 4) != 1) return 0;
    count = read_be16(manifest + 6);
    total = read_be32(manifest + 8);
    if (total < 12u || total > limit) return 0;

    for (i = 0; i < count; i++) {
        u32 offset;
        u16 length;
        u32 j;
        if (pos > total - 6u) return 0;
        offset = read_be32(manifest + pos);
        length = read_be16(manifest + pos + 4);
        pos += 6;
        if (!length || offset > ROM_SIZE || length > ROM_SIZE - offset ||
            length > total - pos) return 0;
        for (j = 0; j < length; j++) rom[offset + j] = manifest[pos + j];
        pos += length;
    }
    return pos == total;
}

/* Called by _real_start after the raw 34.5 ROM is uploaded, before its first instruction. */
u32 m4_prepare_kickstart(void) {
    u8 *rom = (u8 *)ROM_ADDR;
    const u8 *rtb = (const u8 *)ROMDATA_ADDR;
    const u8 *manifest = rtb + RTB_SIZE;

    /* The canonical unmodified 34.5 image has an Amiga end-around checksum of FFFFFFFF. */
    if (amiga_checksum(rom) != 0xFFFFFFFFu) return 0xE001u;
    if (!apply_rtb(rom, rtb)) return 0xE002u;
    if (!apply_runtime_patch_manifest(rom, manifest, ROMDATA_LIMIT - (u32)manifest))
        return 0xE003u;
    return 0;
}
