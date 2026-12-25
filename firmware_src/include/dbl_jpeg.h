/*
 * ABayCine — Streaming 24MP Baseline JPEG Decoder + Pixel Blender + Encoder
 * - Processes 16 scanlines (1 MCU strip) at a time -> < 1.2 MB peak RAM for 6000x4000!
 * - Supports Sony ILCE-7C Baseline JPEGs: 4:2:2, 4:2:0, 4:4:4, 4:4:0 + DRI/RST markers
 * - 5 Blend Modes: SCREEN, AVERAGE (weighted), LIGHTEN, ADD, DARKEN
 * - Outputs standard Baseline JFIF 4:2:0 JPEG (Quality ~93) directly via libInfraFsys.so
 * - 100% freestanding ARMv7 Thumb-2, zero libc, zero heap/malloc (uses caller mmap2 workspace)
 */
#ifndef DBL_JPEG_H
#define DBL_JPEG_H

#include <stdint.h>
#include "dbl_fsys.h"

#define DBL_IO_BUF_SZ   16384u
#define DBL_MAX_WIDTH   6144u

enum {
    DBL_BLEND_SCREEN  = 0,
    DBL_BLEND_AVERAGE = 1,
    DBL_BLEND_LIGHTEN = 2,
    DBL_BLEND_ADD     = 3,
    DBL_BLEND_DARKEN  = 4,
    DBL_BLEND_COUNT   = 5
};

static const uint8_t kJpgZigZag[64] = {
     0,  1,  8, 16,  9,  2,  3, 10,
    17, 24, 32, 25, 18, 11,  4,  5,
    12, 19, 26, 33, 40, 48, 41, 34,
    27, 20, 13,  6,  7, 14, 21, 28,
    35, 42, 49, 56, 57, 50, 43, 36,
    29, 22, 15, 23, 30, 37, 44, 51,
    58, 59, 52, 45, 38, 31, 39, 46,
    53, 60, 61, 54, 47, 55, 62, 63
};

static inline uint8_t dbl_clamp8(int v) {
    if (v < 0) return 0u;
    if (v > 255) return 255u;
    return (uint8_t)v;
}

/* =========================================================================
 * 1. Streaming Baseline JPEG Decoder (supports 4:2:2, 4:2:0, 4:4:4 + DRI/RST)
 * ========================================================================= */
struct jdec_huff {
    uint8_t  bits[17];
    uint8_t  hval[256];
    int32_t  maxcode[18];
    int32_t  valoffset[18];
    uint8_t  fast_sym[256];
    uint8_t  fast_len[256];
    int      valid;
};

struct jdec_comp {
    uint8_t  id;
    uint8_t  h;
    uint8_t  v;
    uint8_t  tq;
    uint8_t  td;
    uint8_t  ta;
    int32_t  dc_pred;
};

struct jdec {
    struct dbl_fsys *fs;
    int              fh;
    uint8_t          buf[DBL_IO_BUF_SZ];
    uint32_t         pos;
    uint32_t         len;
    int              eof;
    int              err;

    uint32_t         bitbuf;
    int              bitcnt;

    uint16_t         width;
    uint16_t         height;
    uint8_t          ncomp;
    uint8_t          hmax;
    uint8_t          vmax;
    uint16_t         mcu_w;
    uint16_t         mcu_h;
    uint16_t         mcus_x;
    uint16_t         mcus_y;
    uint16_t         cur_mcu_y;

    uint16_t         restart_interval;
    uint32_t         mcus_until_rst;
    int              rst_seen;

    struct jdec_comp comp[3];
    uint16_t         qt[4][64];
    struct jdec_huff dc_ht[4];
    struct jdec_huff ac_ht[4];
};

static int jdec_refill(struct jdec *d) {
    if (d->eof) return -1;
    int n = d->fs->base.read(d->fh, d->buf, (int32_t)DBL_IO_BUF_SZ);
    if (n <= 0) {
        d->eof = 1;
        d->pos = 0;
        d->len = 0;
        return -1;
    }
    d->pos = 0;
    d->len = (uint32_t)n;
    return 0;
}

static inline int jdec_get_byte(struct jdec *d) {
    if (d->pos >= d->len) {
        if (jdec_refill(d) != 0) return -1;
    }
    return (int)d->buf[d->pos++];
}

static int jdec_get_be16(struct jdec *d) {
    int hi = jdec_get_byte(d);
    int lo = jdec_get_byte(d);
    if (hi < 0 || lo < 0) return -1;
    return (hi << 8) | lo;
}

static int jdec_skip(struct jdec *d, int n) {
    while (n > 0) {
        if (d->pos >= d->len) {
            if (jdec_refill(d) != 0) return -1;
        }
        uint32_t avail = d->len - d->pos;
        uint32_t take = ((uint32_t)n < avail) ? (uint32_t)n : avail;
        d->pos += take;
        n -= (int)take;
    }
    return 0;
}

static void jdec_build_huff(struct jdec_huff *ht) {
    int code = 0;
    int p = 0;
    for (int i = 0; i < 256; i++) ht->fast_len[i] = 0;
    for (int l = 1; l <= 16; l++) {
        int cnt = ht->bits[l];
        ht->valoffset[l] = p - code;
        for (int k = 0; k < cnt; k++) {
            uint8_t sym = ht->hval[p];
            if (l <= 8) {
                int shift = 8 - l;
                int base = code << shift;
                int fill = 1 << shift;
                for (int j = 0; j < fill; j++) {
                    ht->fast_sym[base + j] = sym;
                    ht->fast_len[base + j] = (uint8_t)l;
                }
            }
            p++;
            code++;
        }
        ht->maxcode[l] = (cnt > 0) ? (code - 1) : -1;
        code <<= 1;
    }
    ht->valid = 1;
}

static inline void jdec_ensure_bits(struct jdec *d, int need) {
    while (d->bitcnt < need) {
        int c = 0;
        if (!d->rst_seen) {
            c = jdec_get_byte(d);
            if (c < 0) { c = 0; }
            else if (c == 0xFF) {
                int next = jdec_get_byte(d);
                while (next == 0xFF) next = jdec_get_byte(d);
                if (next != 0x00) {
                    if (next >= 0xD0 && next <= 0xD7) d->rst_seen = 1;
                    c = 0;
                }
            }
        }
        d->bitbuf = (d->bitbuf << 8) | (uint32_t)c;
        d->bitcnt += 8;
    }
}

static inline int jdec_get_bits(struct jdec *d, int n) {
    if (n == 0) return 0;
    jdec_ensure_bits(d, n);
    d->bitcnt -= n;
    return (int)((d->bitbuf >> d->bitcnt) & ((1u << n) - 1u));
}

static inline int jdec_extend(int v, int n) {
    if (n <= 0) return 0;
    int vt = 1 << (n - 1);
    return (v < vt) ? (v - (1 << n) + 1) : v;
}

static int jdec_huff_decode(struct jdec *d, const struct jdec_huff *ht) {
    jdec_ensure_bits(d, 16);
    uint8_t peek8 = (uint8_t)((d->bitbuf >> (d->bitcnt - 8)) & 0xFFu);
    uint8_t fl = ht->fast_len[peek8];
    if (fl) {
        d->bitcnt -= fl;
        return (int)ht->fast_sym[peek8];
    }
    int code = 0;
    for (int l = 1; l <= 16; l++) {
        d->bitcnt--;
        code = (code << 1) | (int)((d->bitbuf >> d->bitcnt) & 1u);
        if (ht->maxcode[l] >= 0 && code <= ht->maxcode[l]) {
            return (int)ht->hval[(code + ht->valoffset[l]) & 0xFF];
        }
    }
    return 0;
}

/* Fast integer 8x8 IDCT (Loeffler-like separable 1D butterfly, 12-bit fixed point) */
static void jdec_idct8x8(const int32_t *in, uint8_t *out, int stride) {
    int32_t tmp[64];
    for (int i = 0; i < 8; i++) {
        int32_t s0 = in[i +  0], s1 = in[i +  8], s2 = in[i + 16], s3 = in[i + 24];
        int32_t s4 = in[i + 32], s5 = in[i + 40], s6 = in[i + 48], s7 = in[i + 56];
        if ((s1 | s2 | s3 | s4 | s5 | s6 | s7) == 0) {
            if (s0 == 0) {
                tmp[i +  0] = 0; tmp[i +  8] = 0; tmp[i + 16] = 0; tmp[i + 24] = 0;
                tmp[i + 32] = 0; tmp[i + 40] = 0; tmp[i + 48] = 0; tmp[i + 56] = 0;
            } else {
                int32_t dc = s0 << 2;
                tmp[i +  0] = dc; tmp[i +  8] = dc; tmp[i + 16] = dc; tmp[i + 24] = dc;
                tmp[i + 32] = dc; tmp[i + 40] = dc; tmp[i + 48] = dc; tmp[i + 56] = dc;
            }
            continue;
        }
        int32_t p2 = s2, p3 = s6;
        int32_t p1 = (p2 + p3) * 2217;
        int32_t t2 = p1 + p3 * -7567;
        int32_t t3 = p1 + p2 *  3135;
        int32_t t0 = (s0 + s4) << 12;
        int32_t t1 = (s0 - s4) << 12;
        int32_t x0 = t0 + t3 + 512;
        int32_t x3 = t0 - t3 + 512;
        int32_t x1 = t1 + t2 + 512;
        int32_t x2 = t1 - t2 + 512;

        t0 = s7; t1 = s5; t2 = s3; t3 = s1;
        p3 = t0 + t2; int32_t p4 = t1 + t3;
        p1 = t0 + t3; p2 = t1 + t2;
        int32_t p5 = (p3 + p4) * 4816;
        t0 *= 1223; t1 *= 8410; t2 *= 12586; t3 *= 6149;
        p1 *= -3685; p2 *= -10497; p3 *= -8034; p4 *= -1597;
        p3 += p5; p4 += p5;
        t0 += p1 + p3; t1 += p2 + p4; t2 += p2 + p3; t3 += p1 + p4;

        tmp[i +  0] = (x0 + t3) >> 10;
        tmp[i + 56] = (x0 - t3) >> 10;
        tmp[i +  8] = (x1 + t2) >> 10;
        tmp[i + 48] = (x1 - t2) >> 10;
        tmp[i + 16] = (x2 + t1) >> 10;
        tmp[i + 40] = (x2 - t1) >> 10;
        tmp[i + 24] = (x3 + t0) >> 10;
        tmp[i + 32] = (x3 - t0) >> 10;
    }
    for (int r = 0; r < 8; r++) {
        const int32_t *row = tmp + r * 8;
        uint8_t *dst = out + r * stride;
        int32_t s0 = row[0], s1 = row[1], s2 = row[2], s3 = row[3];
        int32_t s4 = row[4], s5 = row[5], s6 = row[6], s7 = row[7];
        if ((s1 | s2 | s3 | s4 | s5 | s6 | s7) == 0) {
            uint8_t dc = dbl_clamp8(((s0 + 16) >> 5) + 128);
            dst[0] = dc; dst[1] = dc; dst[2] = dc; dst[3] = dc;
            dst[4] = dc; dst[5] = dc; dst[6] = dc; dst[7] = dc;
            continue;
        }
        int32_t p2 = s2, p3 = s6;
        int32_t p1 = (p2 + p3) * 2217;
        int32_t t2 = p1 + p3 * -7567;
        int32_t t3 = p1 + p2 *  3135;
        int32_t t0 = (s0 + s4) << 12;
        int32_t t1 = (s0 - s4) << 12;
        int32_t x0 = t0 + t3 + 65536 + (128 << 17);
        int32_t x3 = t0 - t3 + 65536 + (128 << 17);
        int32_t x1 = t1 + t2 + 65536 + (128 << 17);
        int32_t x2 = t1 - t2 + 65536 + (128 << 17);

        t0 = s7; t1 = s5; t2 = s3; t3 = s1;
        p3 = t0 + t2; int32_t p4 = t1 + t3;
        p1 = t0 + t3; p2 = t1 + t2;
        int32_t p5 = (p3 + p4) * 4816;
        t0 *= 1223; t1 *= 8410; t2 *= 12586; t3 *= 6149;
        p1 *= -3685; p2 *= -10497; p3 *= -8034; p4 *= -1597;
        p3 += p5; p4 += p5;
        t0 += p1 + p3; t1 += p2 + p4; t2 += p2 + p3; t3 += p1 + p4;

        dst[0] = dbl_clamp8((x0 + t3) >> 17);
        dst[7] = dbl_clamp8((x0 - t3) >> 17);
        dst[1] = dbl_clamp8((x1 + t2) >> 17);
        dst[6] = dbl_clamp8((x1 - t2) >> 17);
        dst[2] = dbl_clamp8((x2 + t1) >> 17);
        dst[5] = dbl_clamp8((x2 - t1) >> 17);
        dst[3] = dbl_clamp8((x3 + t0) >> 17);
        dst[4] = dbl_clamp8((x3 - t0) >> 17);
    }
}

/* Sparse col_mask 8x8 IDCT: skips all-zero columns and row butterflies on col0-only blocks */
static void jdec_idct8x8_masked(const int32_t *in, uint8_t *out, int stride,
                                uint32_t col_mask, uint32_t ac_col_mask) {
    if ((col_mask & ~1u) == 0u && (ac_col_mask & 1u) == 0u) {
        uint8_t dc = dbl_clamp8(((in[0] + 4) >> 3) + 128);
        for (int r = 0; r < 8; r++) {
            uint8_t *dst = out + r * stride;
            dst[0] = dc; dst[1] = dc; dst[2] = dc; dst[3] = dc;
            dst[4] = dc; dst[5] = dc; dst[6] = dc; dst[7] = dc;
        }
        return;
    }
    int32_t tmp[64];
    for (int i = 0; i < 8; i++) {
        uint32_t bit = 1u << i;
        if (!(col_mask & bit)) {
            if (col_mask != 1u) {
                tmp[i +  0] = 0; tmp[i +  8] = 0; tmp[i + 16] = 0; tmp[i + 24] = 0;
                tmp[i + 32] = 0; tmp[i + 40] = 0; tmp[i + 48] = 0; tmp[i + 56] = 0;
            }
            continue;
        }
        if (!(ac_col_mask & bit)) {
            int32_t dc = in[i] << 2;
            tmp[i +  0] = dc; tmp[i +  8] = dc; tmp[i + 16] = dc; tmp[i + 24] = dc;
            tmp[i + 32] = dc; tmp[i + 40] = dc; tmp[i + 48] = dc; tmp[i + 56] = dc;
            continue;
        }
        int32_t s0 = in[i +  0], s1 = in[i +  8], s2 = in[i + 16], s3 = in[i + 24];
        int32_t s4 = in[i + 32], s5 = in[i + 40], s6 = in[i + 48], s7 = in[i + 56];
        int32_t p2 = s2, p3 = s6;
        int32_t p1 = (p2 + p3) * 2217;
        int32_t t2 = p1 + p3 * -7567;
        int32_t t3 = p1 + p2 *  3135;
        int32_t t0 = (s0 + s4) << 12;
        int32_t t1 = (s0 - s4) << 12;
        int32_t x0 = t0 + t3 + 512;
        int32_t x3 = t0 - t3 + 512;
        int32_t x1 = t1 + t2 + 512;
        int32_t x2 = t1 - t2 + 512;

        t0 = s7; t1 = s5; t2 = s3; t3 = s1;
        p3 = t0 + t2; int32_t p4 = t1 + t3;
        p1 = t0 + t3; p2 = t1 + t2;
        int32_t p5 = (p3 + p4) * 4816;
        t0 *= 1223; t1 *= 8410; t2 *= 12586; t3 *= 6149;
        p1 *= -3685; p2 *= -10497; p3 *= -8034; p4 *= -1597;
        p3 += p5; p4 += p5;
        t0 += p1 + p3; t1 += p2 + p4; t2 += p2 + p3; t3 += p1 + p4;

        tmp[i +  0] = (x0 + t3) >> 10;
        tmp[i + 56] = (x0 - t3) >> 10;
        tmp[i +  8] = (x1 + t2) >> 10;
        tmp[i + 48] = (x1 - t2) >> 10;
        tmp[i + 16] = (x2 + t1) >> 10;
        tmp[i + 40] = (x2 - t1) >> 10;
        tmp[i + 24] = (x3 + t0) >> 10;
        tmp[i + 32] = (x3 - t0) >> 10;
    }
    if (col_mask == 1u) {
        for (int r = 0; r < 8; r++) {
            uint8_t *dst = out + r * stride;
            uint8_t dc = dbl_clamp8(((tmp[r * 8] + 16) >> 5) + 128);
            dst[0] = dc; dst[1] = dc; dst[2] = dc; dst[3] = dc;
            dst[4] = dc; dst[5] = dc; dst[6] = dc; dst[7] = dc;
        }
        return;
    }
    for (int r = 0; r < 8; r++) {
        const int32_t *row = tmp + r * 8;
        uint8_t *dst = out + r * stride;
        int32_t s0 = row[0], s1 = row[1], s2 = row[2], s3 = row[3];
        int32_t s4 = row[4], s5 = row[5], s6 = row[6], s7 = row[7];
        if ((s1 | s2 | s3 | s4 | s5 | s6 | s7) == 0) {
            uint8_t dc = dbl_clamp8(((s0 + 16) >> 5) + 128);
            dst[0] = dc; dst[1] = dc; dst[2] = dc; dst[3] = dc;
            dst[4] = dc; dst[5] = dc; dst[6] = dc; dst[7] = dc;
            continue;
        }
        int32_t p2 = s2, p3 = s6;
        int32_t p1 = (p2 + p3) * 2217;
        int32_t t2 = p1 + p3 * -7567;
        int32_t t3 = p1 + p2 *  3135;
        int32_t t0 = (s0 + s4) << 12;
        int32_t t1 = (s0 - s4) << 12;
        int32_t x0 = t0 + t3 + 65536 + (128 << 17);
        int32_t x3 = t0 - t3 + 65536 + (128 << 17);
        int32_t x1 = t1 + t2 + 65536 + (128 << 17);
        int32_t x2 = t1 - t2 + 65536 + (128 << 17);

        t0 = s7; t1 = s5; t2 = s3; t3 = s1;
        p3 = t0 + t2; int32_t p4 = t1 + t3;
        p1 = t0 + t3; p2 = t1 + t2;
        int32_t p5 = (p3 + p4) * 4816;
        t0 *= 1223; t1 *= 8410; t2 *= 12586; t3 *= 6149;
        p1 *= -3685; p2 *= -10497; p3 *= -8034; p4 *= -1597;
        p3 += p5; p4 += p5;
        t0 += p1 + p3; t1 += p2 + p4; t2 += p2 + p3; t3 += p1 + p4;

        dst[0] = dbl_clamp8((x0 + t3) >> 17);
        dst[7] = dbl_clamp8((x0 - t3) >> 17);
        dst[1] = dbl_clamp8((x1 + t2) >> 17);
        dst[6] = dbl_clamp8((x1 - t2) >> 17);
        dst[2] = dbl_clamp8((x2 + t1) >> 17);
        dst[5] = dbl_clamp8((x2 - t1) >> 17);
        dst[3] = dbl_clamp8((x3 + t0) >> 17);
        dst[4] = dbl_clamp8((x3 - t0) >> 17);
    }
}

/* Fast 2-byte non-0xFF refill helper for fused 8-bit Huffman + magnitude AC decode */
static inline void jdec_fast_refill16(struct jdec *d) {
    if (d->bitcnt < 16 && !d->rst_seen && (d->len - d->pos) >= 2u) {
        uint8_t b0 = d->buf[d->pos];
        uint8_t b1 = d->buf[d->pos + 1u];
        if (b0 != 0xFFu && b1 != 0xFFu) {
            d->pos += 2u;
            d->bitbuf = (d->bitbuf << 16) | ((uint32_t)b0 << 8) | (uint32_t)b1;
            d->bitcnt += 16;
        }
    }
}

/* Sparse zigzag DCT decoder: clears only 1..prev_max and returns highest non-zero zigzag index */
static inline int jdec_decode_block_dct_sparse(struct jdec *d, struct jdec_comp *c,
                                               int32_t *zz_out, int prev_max) {
    for (int i = 1; i <= prev_max; i++) zz_out[i] = 0;
    const uint16_t *qt = d->qt[c->tq & 3];
    jdec_fast_refill16(d);
    int s = jdec_huff_decode(d, &d->dc_ht[c->td & 3]);
    int diff = (s > 0) ? jdec_extend(jdec_get_bits(d, s), s) : 0;
    c->dc_pred += diff;
    zz_out[0] = c->dc_pred * (int32_t)qt[0];

    int max_k = 0;
    const struct jdec_huff *ac = &d->ac_ht[c->ta & 3];
    for (int k = 1; k < 64; ) {
        jdec_fast_refill16(d);
        if (d->bitcnt >= 16) {
            uint8_t peek8 = (uint8_t)((d->bitbuf >> (d->bitcnt - 8)) & 0xFFu);
            uint8_t fl = ac->fast_len[peek8];
            if (fl) {
                int rs = ac->fast_sym[peek8];
                d->bitcnt -= fl;
                if (rs == 0) break;
                int run = (rs >> 4) & 0x0F;
                int sz  = rs & 0x0F;
                if (sz == 0) {
                    if (run == 15) { k += 16; continue; }
                    break;
                }
                k += run;
                if (k >= 64) break;
                int raw;
                if (d->bitcnt >= sz) {
                    d->bitcnt -= sz;
                    raw = (int)((d->bitbuf >> d->bitcnt) & ((1u << sz) - 1u));
                } else {
                    raw = jdec_get_bits(d, sz);
                }
                int32_t v = jdec_extend(raw, sz) * (int32_t)qt[k];
                zz_out[k] = v;
                if (v != 0) max_k = k;
                k++;
                continue;
            }
        }
        int rs = jdec_huff_decode(d, ac);
        if (rs == 0) break;
        int run = (rs >> 4) & 0x0F;
        int sz  = rs & 0x0F;
        if (sz == 0) {
            if (run == 15) { k += 16; continue; }
            break;
        }
        k += run;
        if (k >= 64) break;
        int32_t v = jdec_extend(jdec_get_bits(d, sz), sz) * (int32_t)qt[k];
        zz_out[k] = v;
        if (v != 0) max_k = k;
        k++;
    }
    return max_k;
}

/* Decode 1 block's dequantized DCT coefficients in zigzag order (no IDCT!) */
static void jdec_decode_block_dct(struct jdec *d, struct jdec_comp *c, int32_t *zz_out) {
    for (int i = 0; i < 64; i++) zz_out[i] = 0;
    const uint16_t *qt = d->qt[c->tq & 3];

    int s = jdec_huff_decode(d, &d->dc_ht[c->td & 3]);
    int diff = (s > 0) ? jdec_extend(jdec_get_bits(d, s), s) : 0;
    c->dc_pred += diff;
    zz_out[0] = c->dc_pred * (int32_t)qt[0];

    const struct jdec_huff *ac = &d->ac_ht[c->ta & 3];
    for (int k = 1; k < 64; ) {
        int rs = jdec_huff_decode(d, ac);
        if (rs == 0) break;
        int run = (rs >> 4) & 0x0F;
        int sz  = rs & 0x0F;
        if (sz == 0) {
            if (run == 15) { k += 16; continue; }
            break;
        }
        k += run;
        if (k >= 64) break;
        int val = jdec_extend(jdec_get_bits(d, sz), sz);
        zz_out[k] = val * (int32_t)qt[k];
        k++;
    }
}

static int jdec_decode_block(struct jdec *d, struct jdec_comp *c, uint8_t *out, int stride) {
    int32_t blk[64];
    for (int i = 0; i < 64; i++) blk[i] = 0;
    const uint16_t *qt = d->qt[c->tq & 3];

    int s = jdec_huff_decode(d, &d->dc_ht[c->td & 3]);
    int diff = (s > 0) ? jdec_extend(jdec_get_bits(d, s), s) : 0;
    c->dc_pred += diff;
    int32_t dc_val = c->dc_pred * (int32_t)qt[0];
    const struct jdec_huff *ac = &d->ac_ht[c->ta & 3];
    jdec_fast_refill16(d);
    int rs;
    if (d->bitcnt >= 16) {
        uint8_t peek8 = (uint8_t)((d->bitbuf >> (d->bitcnt - 8)) & 0xFFu);
        uint8_t fl = ac->fast_len[peek8];
        if (fl) {
            rs = ac->fast_sym[peek8];
            d->bitcnt -= fl;
        } else {
            rs = jdec_huff_decode(d, ac);
        }
    } else {
        rs = jdec_huff_decode(d, ac);
    }
    if (rs == 0) { /* EOB at k=1: DC-only block bypasses blk[64] stores and IDCT */
        uint8_t dc = dbl_clamp8(((dc_val + 4) >> 3) + 128);
        for (int r = 0; r < 8; r++) {
            uint8_t *dst = out + r * stride;
            dst[0] = dc; dst[1] = dc; dst[2] = dc; dst[3] = dc;
            dst[4] = dc; dst[5] = dc; dst[6] = dc; dst[7] = dc;
        }
        return 0;
    }

    blk[0] = dc_val;
    uint32_t col_mask = (dc_val != 0) ? 1u : 0u;
    uint32_t ac_col_mask = 0u;
    for (int k = 1; ; ) {
        int run = (rs >> 4) & 0x0F;
        int sz  = rs & 0x0F;
        if (sz == 0) {
            if (run != 15) break;
            k += 16;
        } else {
            k += run;
            if (k >= 64) break;
            int raw;
            if (d->bitcnt >= sz) {
                d->bitcnt -= sz;
                raw = (int)((d->bitbuf >> d->bitcnt) & ((1u << sz) - 1u));
            } else {
                raw = jdec_get_bits(d, sz);
            }
            int32_t v = jdec_extend(raw, sz) * (int32_t)qt[k];
            uint8_t pos = kJpgZigZag[k];
            blk[pos] = v;
            if (v != 0) {
                uint32_t bit = 1u << (pos & 7u);
                col_mask |= bit;
                if (pos >= 8u) ac_col_mask |= bit;
            }
            k++;
        }
        if (k >= 64) break;
        jdec_fast_refill16(d);
        if (d->bitcnt >= 16) {
            uint8_t peek8 = (uint8_t)((d->bitbuf >> (d->bitcnt - 8)) & 0xFFu);
            uint8_t fl = ac->fast_len[peek8];
            if (fl) {
                rs = ac->fast_sym[peek8];
                d->bitcnt -= fl;
                if (rs == 0) break;
                continue;
            }
        }
        rs = jdec_huff_decode(d, ac);
        if (rs == 0) break;
    }
    if (col_mask == 0xFFu && ac_col_mask == 0xFFu) {
        jdec_idct8x8(blk, out, stride);
    } else {
        jdec_idct8x8_masked(blk, out, stride, col_mask, ac_col_mask);
    }
    return 0;
}

static int jdec_open(struct jdec *d, struct dbl_fsys *fs, const char *path) {
    uint8_t *p = (uint8_t *)d;
    for (uint32_t i = 0; i < sizeof(*d); i++) p[i] = 0;
    d->fs = fs;
    uint32_t fh = 0u;
    if (fs->base.open(path, &fh, 1) != 0) return -1;
    d->fh = (int)fh;

    /* Check SOI (0xFFD8) */
    if (jdec_get_byte(d) != 0xFF || jdec_get_byte(d) != 0xD8) {
        fs->base.close(d->fh);
        return -2;
    }

    for (;;) {
        int c = jdec_get_byte(d);
        if (c < 0) { fs->base.close(d->fh); return -3; }
        if (c != 0xFF) continue;
        while ((c = jdec_get_byte(d)) == 0xFF) {}
        if (c < 0) { fs->base.close(d->fh); return -3; }

        if (c == 0xD9) { fs->base.close(d->fh); return -4; }
        if (c == 0x01 || (c >= 0xD0 && c <= 0xD7)) continue;

        int seg_len = jdec_get_be16(d);
        if (seg_len < 2) { fs->base.close(d->fh); return -5; }
        int rem = seg_len - 2;

        if (c == 0xDB) { /* DQT */
            while (rem > 0) {
                int pq = jdec_get_byte(d); rem--;
                int prec = (pq >> 4) & 0x0F;
                int tq = pq & 0x03;
                for (int i = 0; i < 64; i++) {
                    if (prec) { d->qt[tq][i] = (uint16_t)jdec_get_be16(d); rem -= 2; }
                    else      { d->qt[tq][i] = (uint16_t)jdec_get_byte(d); rem -= 1; }
                }
            }
        } else if (c == 0xC0) { /* SOF0 Baseline DCT */
            (void)jdec_get_byte(d); /* precision = 8 */
            d->height = (uint16_t)jdec_get_be16(d);
            d->width  = (uint16_t)jdec_get_be16(d);
            d->ncomp  = (uint8_t)jdec_get_byte(d);
            rem -= 6;
            if (d->ncomp != 3 || d->width == 0 || d->width > DBL_MAX_WIDTH || d->height == 0) {
                fs->base.close(d->fh);
                return -6;
            }
            d->hmax = 1; d->vmax = 1;
            for (int i = 0; i < 3; i++) {
                d->comp[i].id = (uint8_t)jdec_get_byte(d);
                int hv = jdec_get_byte(d);
                d->comp[i].h = (uint8_t)((hv >> 4) & 0x0F);
                d->comp[i].v = (uint8_t)(hv & 0x0F);
                d->comp[i].tq = (uint8_t)jdec_get_byte(d);
                rem -= 3;
                if (d->comp[i].h > d->hmax) d->hmax = d->comp[i].h;
                if (d->comp[i].v > d->vmax) d->vmax = d->comp[i].v;
            }
            if (d->hmax > 2 || d->vmax > 2) { fs->base.close(d->fh); return -7; }
            d->mcu_w = (uint16_t)(d->hmax * 8u);
            d->mcu_h = (uint16_t)(d->vmax * 8u);
            d->mcus_x = (uint16_t)((d->width + d->mcu_w - 1u) / d->mcu_w);
            d->mcus_y = (uint16_t)((d->height + d->mcu_h - 1u) / d->mcu_h);
            if (rem > 0) (void)jdec_skip(d, rem);
        } else if (c == 0xC4) { /* DHT */
            while (rem > 0) {
                int tc = jdec_get_byte(d); rem--;
                int cls = (tc >> 4) & 1;
                int idx = tc & 3;
                struct jdec_huff *ht = cls ? &d->ac_ht[idx] : &d->dc_ht[idx];
                int sum = 0;
                for (int i = 1; i <= 16; i++) {
                    ht->bits[i] = (uint8_t)jdec_get_byte(d);
                    sum += ht->bits[i];
                }
                rem -= 16;
                for (int i = 0; i < sum && i < 256; i++) {
                    ht->hval[i] = (uint8_t)jdec_get_byte(d);
                }
                rem -= sum;
                jdec_build_huff(ht);
            }
        } else if (c == 0xDD) { /* DRI */
            d->restart_interval = (uint16_t)jdec_get_be16(d);
            d->mcus_until_rst = d->restart_interval;
            rem -= 2;
            if (rem > 0) (void)jdec_skip(d, rem);
        } else if (c == 0xDA) { /* SOS */
            int ns = jdec_get_byte(d); rem--;
            for (int i = 0; i < ns; i++) {
                int cs = jdec_get_byte(d);
                int tdta = jdec_get_byte(d);
                rem -= 2;
                for (int k = 0; k < 3; k++) {
                    if (d->comp[k].id == cs) {
                        d->comp[k].td = (uint8_t)((tdta >> 4) & 3);
                        d->comp[k].ta = (uint8_t)(tdta & 3);
                    }
                }
            }
            if (rem > 0) (void)jdec_skip(d, rem);
            d->bitbuf = 0;
            d->bitcnt = 0;
            return 0; /* Ready to stream MCU rows! */
        } else {
            if (jdec_skip(d, rem) != 0) { fs->base.close(d->fh); return -8; }
        }
    }
}

static void jdec_close(struct jdec *d) {
    if (d->fs && d->fh) {
        d->fs->base.close(d->fh);
        d->fh = 0;
    }
}

/* Decode 1 MCU row (d->mcu_h scanlines) into RGB24 strip (stride = out_w * 3) */
__attribute__((optimize("O2")))
static int jdec_decode_mcu_row(struct jdec *d, uint8_t *rgb_out, uint32_t out_w) {
    if (d->cur_mcu_y >= d->mcus_y) return 1;
    uint8_t yblk[16 * 16];
    uint8_t cbblk[16 * 16];
    uint8_t crblk[16 * 16];
    int mcu_w = d->mcu_w;
    int mcu_h = d->mcu_h;
    int h0 = d->comp[0].h, v0 = d->comp[0].v;
    int h1 = d->comp[1].h, v1 = d->comp[1].v;

    for (uint16_t mx = 0; mx < d->mcus_x; mx++) {
        if (d->restart_interval) {
            if (d->mcus_until_rst == 0) {
                if (!d->rst_seen) {
                    /* Scan forward to RST0..RST7 marker if not already hit */
                    for (;;) {
                        int b = jdec_get_byte(d);
                        if (b < 0) break;
                        if (b == 0xFF) {
                            int n = jdec_get_byte(d);
                            while (n == 0xFF) n = jdec_get_byte(d);
                            if (n < 0 || (n >= 0xD0 && n <= 0xD7) || n == 0xD9) break;
                        }
                    }
                }
                d->rst_seen = 0;
                d->bitcnt = 0;
                d->bitbuf = 0;
                d->comp[0].dc_pred = 0;
                d->comp[1].dc_pred = 0;
                d->comp[2].dc_pred = 0;
                d->mcus_until_rst = d->restart_interval;
            }
            d->mcus_until_rst--;
        }

        /* Y blocks */
        for (int vy = 0; vy < v0; vy++) {
            for (int hx = 0; hx < h0; hx++) {
                jdec_decode_block(d, &d->comp[0], yblk + (vy * 8) * mcu_w + (hx * 8), mcu_w);
            }
        }
        /* Cb blocks */
        for (int vy = 0; vy < v1; vy++) {
            for (int hx = 0; hx < h1; hx++) {
                jdec_decode_block(d, &d->comp[1], cbblk + (vy * 8) * (h1 * 8) + (hx * 8), h1 * 8);
            }
        }
        /* Cr blocks */
        for (int vy = 0; vy < d->comp[2].v; vy++) {
            for (int hx = 0; hx < d->comp[2].h; hx++) {
                jdec_decode_block(d, &d->comp[2], crblk + (vy * 8) * (d->comp[2].h * 8) + (hx * 8), d->comp[2].h * 8);
            }
        }

        /* Convert MCU YCbCr -> RGB24 directly into rgb_out strip */
        int x_base = (int)mx * mcu_w;
        int x_max = (x_base + mcu_w <= (int)out_w) ? mcu_w : ((int)out_w - x_base);
        int sh_x = (h0 > h1) ? 1 : 0;
        int sh_y = (v0 > v1) ? 1 : 0;
        int c_stride = h1 * 8;

        if (sh_x == 1 && sh_y == 1) {
            /* 4:2:0 fast path: hoist chroma (dr, dg, db) across each 2x2 pixel quad */
            int pairs = x_max & ~1;
            for (int py = 0; py < mcu_h; py += 2) {
                uint8_t *dst0 = rgb_out + ((uint32_t)py * out_w + (uint32_t)x_base) * 3u;
                uint8_t *dst1 = dst0 + out_w * 3u;
                const uint8_t *yp0 = yblk + py * mcu_w;
                const uint8_t *yp1 = yp0 + mcu_w;
                const uint8_t *cbp = cbblk + (py >> 1) * c_stride;
                const uint8_t *crp = crblk + (py >> 1) * c_stride;
                for (int px = 0, cx = 0; px < pairs; px += 2, cx++) {
                    int Cb = (int)cbp[cx] - 128;
                    int Cr = (int)crp[cx] - 128;
                    int dr = (91881 * Cr + 32768) >> 16;
                    int dg = (22554 * Cb + 46802 * Cr + 32768) >> 16;
                    int db = (116130 * Cb + 32768) >> 16;
                    int y00 = yp0[px], y01 = yp0[px + 1];
                    int y10 = yp1[px], y11 = yp1[px + 1];
                    dst0[0] = dbl_clamp8(y00 + dr); dst0[1] = dbl_clamp8(y00 - dg); dst0[2] = dbl_clamp8(y00 + db);
                    dst0[3] = dbl_clamp8(y01 + dr); dst0[4] = dbl_clamp8(y01 - dg); dst0[5] = dbl_clamp8(y01 + db);
                    dst1[0] = dbl_clamp8(y10 + dr); dst1[1] = dbl_clamp8(y10 - dg); dst1[2] = dbl_clamp8(y10 + db);
                    dst1[3] = dbl_clamp8(y11 + dr); dst1[4] = dbl_clamp8(y11 - dg); dst1[5] = dbl_clamp8(y11 + db);
                    dst0 += 6; dst1 += 6;
                }
                if (pairs < x_max) {
                    int cx = pairs >> 1;
                    int Cb = (int)cbp[cx] - 128;
                    int Cr = (int)crp[cx] - 128;
                    int dr = (91881 * Cr + 32768) >> 16;
                    int dg = (22554 * Cb + 46802 * Cr + 32768) >> 16;
                    int db = (116130 * Cb + 32768) >> 16;
                    int y0 = yp0[pairs], y1 = yp1[pairs];
                    dst0[0] = dbl_clamp8(y0 + dr); dst0[1] = dbl_clamp8(y0 - dg); dst0[2] = dbl_clamp8(y0 + db);
                    dst1[0] = dbl_clamp8(y1 + dr); dst1[1] = dbl_clamp8(y1 - dg); dst1[2] = dbl_clamp8(y1 + db);
                }
            }
        } else if (sh_x == 1 && sh_y == 0) {
            /* 4:2:2 fast path (native Sony ILCE-7C 24MP): hoist chroma across each 2x1 horizontal pair */
            int pairs = x_max & ~1;
            for (int py = 0; py < mcu_h; py++) {
                uint8_t *dst = rgb_out + ((uint32_t)py * out_w + (uint32_t)x_base) * 3u;
                const uint8_t *yp  = yblk + py * mcu_w;
                const uint8_t *cbp = cbblk + py * c_stride;
                const uint8_t *crp = crblk + py * c_stride;
                for (int px = 0, cx = 0; px < pairs; px += 2, cx++) {
                    int Cb = (int)cbp[cx] - 128;
                    int Cr = (int)crp[cx] - 128;
                    int dr = (91881 * Cr + 32768) >> 16;
                    int dg = (22554 * Cb + 46802 * Cr + 32768) >> 16;
                    int db = (116130 * Cb + 32768) >> 16;
                    int y0 = yp[px], y1 = yp[px + 1];
                    dst[0] = dbl_clamp8(y0 + dr); dst[1] = dbl_clamp8(y0 - dg); dst[2] = dbl_clamp8(y0 + db);
                    dst[3] = dbl_clamp8(y1 + dr); dst[4] = dbl_clamp8(y1 - dg); dst[5] = dbl_clamp8(y1 + db);
                    dst += 6;
                }
                if (pairs < x_max) {
                    int cx = pairs >> 1;
                    int Cb = (int)cbp[cx] - 128;
                    int Cr = (int)crp[cx] - 128;
                    int y0 = yp[pairs];
                    dst[0] = dbl_clamp8(y0 + ((91881 * Cr + 32768) >> 16));
                    dst[1] = dbl_clamp8(y0 - ((22554 * Cb + 46802 * Cr + 32768) >> 16));
                    dst[2] = dbl_clamp8(y0 + ((116130 * Cb + 32768) >> 16));
                }
            }
        } else {
            for (int py = 0; py < mcu_h; py++) {
                uint8_t *dst = rgb_out + ((uint32_t)py * out_w + (uint32_t)x_base) * 3u;
                const uint8_t *yp = yblk + py * mcu_w;
                const uint8_t *cbp = cbblk + (py >> sh_y) * c_stride;
                const uint8_t *crp = crblk + (py >> sh_y) * c_stride;
                for (int px = 0; px < x_max; px++) {
                    int Y  = yp[px];
                    int Cb = cbp[px >> sh_x] - 128;
                    int Cr = crp[px >> sh_x] - 128;
                    int R = Y + ((91881 * Cr + 32768) >> 16);
                    int G = Y - ((22554 * Cb + 46802 * Cr + 32768) >> 16);
                    int B = Y + ((116130 * Cb + 32768) >> 16);
                    dst[0] = dbl_clamp8(R);
                    dst[1] = dbl_clamp8(G);
                    dst[2] = dbl_clamp8(B);
                    dst += 3;
                }
            }
        }
    }
    d->cur_mcu_y++;
    return 0;
}

/* =========================================================================
 * 2. Pixel-by-Pixel Double Exposure Blender (5 Modes + Opacity 10%..100%)
 *    alpha_256: 26 (~10%) .. 256 (100%) controls how strongly Photo B blends onto Photo A
 * ========================================================================= */
__attribute__((optimize("O2")))
static void dbl_blend_rgb(uint8_t *dst_a, const uint8_t *src_b,
                          uint32_t nbytes, int mode, uint32_t alpha_256) {
    uint32_t inv_a = 256u - alpha_256;
    if (mode == DBL_BLEND_SCREEN) {
        for (uint32_t i = 0; i < nbytes; i++) {
            uint32_t a = dst_a[i];
            uint32_t p = (255u - a) * (255u - src_b[i]) + 128u;
            uint32_t r = 255u - ((p + (p >> 8)) >> 8);
            dst_a[i] = (alpha_256 == 256u) ? (uint8_t)r : (uint8_t)((a * inv_a + r * alpha_256 + 128u) >> 8);
            uint8_t * __restrict da = dst_a;
            const uint8_t * __restrict sb = src_b;
            if (alpha_256 == 256u) {
                for (uint32_t k = 1u; k < nbytes; k++) {
                    uint32_t pk = (255u - da[k]) * (255u - sb[k]) + 128u;
                    da[k] = (uint8_t)(255u - ((pk + (pk >> 8)) >> 8));
                }
            } else {
                for (uint32_t k = 1u; k < nbytes; k++) {
                    uint32_t ak = da[k];
                    uint32_t pk = (255u - ak) * (255u - sb[k]) + 128u;
                    uint32_t rk = 255u - ((pk + (pk >> 8)) >> 8);
                    da[k] = (uint8_t)((ak * inv_a + rk * alpha_256 + 128u) >> 8);
                }
            }
            break;
        }
    } else {
#if !defined(__ARM_NEON) && !defined(__SSE2__)
        /* 32-bit Cortex-A5 SIMD32 (uqadd8 / usub8+sel) & portable 32-bit SWAR fast path */
        uint32_t i = 0u;
        while (i < nbytes && (((uintptr_t)(dst_a + i) & 3u) != 0u)) {
            uint32_t a = dst_a[i], b = src_b[i];
            if (mode == DBL_BLEND_AVERAGE) {
                uint32_t wb = alpha_256 >> 1;
                dst_a[i] = (uint8_t)(((a * (256u - wb)) + (b * wb) + 128u) >> 8);
            } else {
                uint32_t r = (mode == DBL_BLEND_ADD) ? ((a + b > 255u) ? 255u : (a + b))
                           : (mode == DBL_BLEND_LIGHTEN) ? ((b > a) ? b : a)
                           : ((b < a) ? b : a);
                dst_a[i] = (uint8_t)((a * inv_a + r * alpha_256 + 128u) >> 8);
            }
            i++;
        }
        int sb_aligned = (((uintptr_t)(src_b + i) & 3u) == 0u);
        for (; i + 4u <= nbytes; i += 4u) {
            uint32_t va = *(const uint32_t *)(const void *)(dst_a + i);
            uint32_t vb = sb_aligned
                ? *(const uint32_t *)(const void *)(src_b + i)
                : ((uint32_t)src_b[i] | ((uint32_t)src_b[i + 1u] << 8) |
                   ((uint32_t)src_b[i + 2u] << 16) | ((uint32_t)src_b[i + 3u] << 24));
            uint32_t out4;
            if (mode == DBL_BLEND_AVERAGE) {
                uint32_t wb = alpha_256 >> 1;
                if (wb == 128u) {
                    out4 = (va | vb) - (((va ^ vb) & 0xFEFEFEFEu) >> 1);
                } else {
                    uint32_t wa = 256u - wb;
                    uint32_t ae = va & 0x00FF00FFu, be = vb & 0x00FF00FFu;
                    uint32_t ao = (va >> 8) & 0x00FF00FFu, bo = (vb >> 8) & 0x00FF00FFu;
                    out4 = (((ae * wa + be * wb + 0x00800080u) >> 8) & 0x00FF00FFu)
                         | ((ao * wa + bo * wb + 0x00800080u) & 0xFF00FF00u);
                }
            } else {
                uint32_t vr;
                if (mode == DBL_BLEND_ADD) {
#if defined(__ARM_FEATURE_SIMD32)
                    __asm__("uqadd8 %0, %1, %2" : "=r"(vr) : "r"(va), "r"(vb));
#else
                    uint32_t low = (va & 0x7F7F7F7Fu) + (vb & 0x7F7F7F7Fu);
                    uint32_t hi  = (va ^ vb) & 0x80808080u;
                    uint32_t ovf = (((va & vb) | (low & hi)) & 0x80808080u) >> 7;
                    vr = (low ^ hi) | (ovf * 0xFFu);
#endif
                } else if (mode == DBL_BLEND_LIGHTEN) {
#if defined(__ARM_FEATURE_SIMD32)
                    __asm__("usub8 %0, %1, %2\n\tsel %0, %1, %2" : "=&r"(vr) : "r"(va), "r"(vb) : "cc");
#else
                    uint32_t d7 = ((va & 0x7F7F7F7Fu) | 0x80808080u) - (vb & 0x7F7F7F7Fu);
                    uint32_t m  = ((((va & ~vb) | (~(va ^ vb) & d7)) & 0x80808080u) >> 7) * 0xFFu;
                    vr = (va & m) | (vb & ~m);
#endif
                } else {
#if defined(__ARM_FEATURE_SIMD32)
                    __asm__("usub8 %0, %1, %2\n\tsel %0, %2, %1" : "=&r"(vr) : "r"(va), "r"(vb) : "cc");
#else
                    uint32_t d7 = ((va & 0x7F7F7F7Fu) | 0x80808080u) - (vb & 0x7F7F7F7Fu);
                    uint32_t m  = ((((va & ~vb) | (~(va ^ vb) & d7)) & 0x80808080u) >> 7) * 0xFFu;
                    vr = (vb & m) | (va & ~m);
#endif
                }
                if (alpha_256 == 256u) {
                    out4 = vr;
                } else {
                    uint32_t ae = va & 0x00FF00FFu, re = vr & 0x00FF00FFu;
                    uint32_t ao = (va >> 8) & 0x00FF00FFu, ro = (vr >> 8) & 0x00FF00FFu;
                    out4 = (((ae * inv_a + re * alpha_256 + 0x00800080u) >> 8) & 0x00FF00FFu)
                         | ((ao * inv_a + ro * alpha_256 + 0x00800080u) & 0xFF00FF00u);
                }
            }
            *(uint32_t *)(void *)(dst_a + i) = out4;
        }
        for (; i < nbytes; i++) {
            uint32_t a = dst_a[i], b = src_b[i];
            if (mode == DBL_BLEND_AVERAGE) {
                uint32_t wb = alpha_256 >> 1;
                dst_a[i] = (uint8_t)(((a * (256u - wb)) + (b * wb) + 128u) >> 8);
            } else {
                uint32_t r = (mode == DBL_BLEND_ADD) ? ((a + b > 255u) ? 255u : (a + b))
                           : (mode == DBL_BLEND_LIGHTEN) ? ((b > a) ? b : a)
                           : ((b < a) ? b : a);
                dst_a[i] = (uint8_t)((a * inv_a + r * alpha_256 + 128u) >> 8);
            }
        }
#else
        /* NEON / SSE2 host vectorization path with __restrict + alpha==256 lerp elision */
        uint8_t * __restrict da = dst_a;
        const uint8_t * __restrict sb = src_b;
        if (mode == DBL_BLEND_AVERAGE) {
            uint32_t wb = alpha_256 >> 1;
            if (wb == 128u) {
                for (uint32_t i = 0u; i < nbytes; i++) da[i] = (uint8_t)(((uint32_t)da[i] + (uint32_t)sb[i] + 1u) >> 1);
            } else {
                uint32_t wa = 256u - wb;
                for (uint32_t i = 0u; i < nbytes; i++) da[i] = (uint8_t)(((uint32_t)da[i] * wa + (uint32_t)sb[i] * wb + 128u) >> 8);
            }
        } else if (mode == DBL_BLEND_LIGHTEN) {
            if (alpha_256 == 256u) {
                for (uint32_t i = 0u; i < nbytes; i++) { uint8_t a = da[i], b = sb[i]; da[i] = (b > a) ? b : a; }
            } else {
                for (uint32_t i = 0u; i < nbytes; i++) { uint32_t a = da[i], b = sb[i], r = (b > a) ? b : a; da[i] = (uint8_t)((a * inv_a + r * alpha_256 + 128u) >> 8); }
            }
        } else if (mode == DBL_BLEND_ADD) {
            if (alpha_256 == 256u) {
                for (uint32_t i = 0u; i < nbytes; i++) { uint32_t s = (uint32_t)da[i] + (uint32_t)sb[i]; da[i] = (s > 255u) ? 255u : (uint8_t)s; }
            } else {
                for (uint32_t i = 0u; i < nbytes; i++) { uint32_t a = da[i], r = a + sb[i]; if (r > 255u) r = 255u; da[i] = (uint8_t)((a * inv_a + r * alpha_256 + 128u) >> 8); }
            }
        } else {
            if (alpha_256 == 256u) {
                for (uint32_t i = 0u; i < nbytes; i++) { uint8_t a = da[i], b = sb[i]; da[i] = (b < a) ? b : a; }
            } else {
                for (uint32_t i = 0u; i < nbytes; i++) { uint32_t a = da[i], b = sb[i], r = (b < a) ? b : a; da[i] = (uint8_t)((a * inv_a + r * alpha_256 + 128u) >> 8); }
            }
        }
#endif
    }
}

/* Explicit portable 32-bit SWAR blender entry point for host parity verification of Cortex-A5 SWAR math */
static void __attribute__((unused)) dbl_blend_rgb_swar32(uint8_t *dst_a, const uint8_t *src_b,
                                                         uint32_t nbytes, int mode, uint32_t alpha_256) {
    uint32_t inv_a = 256u - alpha_256;
    if (mode == DBL_BLEND_SCREEN) {
        dbl_blend_rgb(dst_a, src_b, nbytes, mode, alpha_256);
        return;
    }
    uint32_t i = 0u;
    while (i < nbytes && (((uintptr_t)(dst_a + i) & 3u) != 0u)) {
        uint32_t a = dst_a[i], b = src_b[i];
        if (mode == DBL_BLEND_AVERAGE) {
            uint32_t wb = alpha_256 >> 1;
            dst_a[i] = (uint8_t)(((a * (256u - wb)) + (b * wb) + 128u) >> 8);
        } else {
            uint32_t r = (mode == DBL_BLEND_ADD) ? ((a + b > 255u) ? 255u : (a + b))
                       : (mode == DBL_BLEND_LIGHTEN) ? ((b > a) ? b : a)
                       : ((b < a) ? b : a);
            dst_a[i] = (uint8_t)((a * inv_a + r * alpha_256 + 128u) >> 8);
        }
        i++;
    }
    for (; i + 4u <= nbytes; i += 4u) {
        uint32_t va = *(const uint32_t *)(const void *)(dst_a + i);
        uint32_t vb = (uint32_t)src_b[i] | ((uint32_t)src_b[i + 1u] << 8) |
                      ((uint32_t)src_b[i + 2u] << 16) | ((uint32_t)src_b[i + 3u] << 24);
        uint32_t out4;
        if (mode == DBL_BLEND_AVERAGE) {
            uint32_t wb = alpha_256 >> 1;
            if (wb == 128u) {
                out4 = (va | vb) - (((va ^ vb) & 0xFEFEFEFEu) >> 1);
            } else {
                uint32_t wa = 256u - wb;
                uint32_t ae = va & 0x00FF00FFu, be = vb & 0x00FF00FFu;
                uint32_t ao = (va >> 8) & 0x00FF00FFu, bo = (vb >> 8) & 0x00FF00FFu;
                out4 = (((ae * wa + be * wb + 0x00800080u) >> 8) & 0x00FF00FFu)
                     | ((ao * wa + bo * wb + 0x00800080u) & 0xFF00FF00u);
            }
        } else {
            uint32_t vr;
            if (mode == DBL_BLEND_ADD) {
                uint32_t low = (va & 0x7F7F7F7Fu) + (vb & 0x7F7F7F7Fu);
                uint32_t hi  = (va ^ vb) & 0x80808080u;
                uint32_t ovf = (((va & vb) | (low & hi)) & 0x80808080u) >> 7;
                vr = (low ^ hi) | (ovf * 0xFFu);
            } else if (mode == DBL_BLEND_LIGHTEN) {
                uint32_t d7 = ((va & 0x7F7F7F7Fu) | 0x80808080u) - (vb & 0x7F7F7F7Fu);
                uint32_t m  = ((((va & ~vb) | (~(va ^ vb) & d7)) & 0x80808080u) >> 7) * 0xFFu;
                vr = (va & m) | (vb & ~m);
            } else {
                uint32_t d7 = ((va & 0x7F7F7F7Fu) | 0x80808080u) - (vb & 0x7F7F7F7Fu);
                uint32_t m  = ((((va & ~vb) | (~(va ^ vb) & d7)) & 0x80808080u) >> 7) * 0xFFu;
                vr = (vb & m) | (va & ~m);
            }
            if (alpha_256 == 256u) {
                out4 = vr;
            } else {
                uint32_t ae = va & 0x00FF00FFu, re = vr & 0x00FF00FFu;
                uint32_t ao = (va >> 8) & 0x00FF00FFu, ro = (vr >> 8) & 0x00FF00FFu;
                out4 = (((ae * inv_a + re * alpha_256 + 0x00800080u) >> 8) & 0x00FF00FFu)
                     | ((ao * inv_a + ro * alpha_256 + 0x00800080u) & 0xFF00FF00u);
            }
        }
        *(uint32_t *)(void *)(dst_a + i) = out4;
    }
    for (; i < nbytes; i++) {
        uint32_t a = dst_a[i], b = src_b[i];
        if (mode == DBL_BLEND_AVERAGE) {
            uint32_t wb = alpha_256 >> 1;
            dst_a[i] = (uint8_t)(((a * (256u - wb)) + (b * wb) + 128u) >> 8);
        } else {
            uint32_t r = (mode == DBL_BLEND_ADD) ? ((a + b > 255u) ? 255u : (a + b))
                       : (mode == DBL_BLEND_LIGHTEN) ? ((b > a) ? b : a)
                       : ((b < a) ? b : a);
            dst_a[i] = (uint8_t)((a * inv_a + r * alpha_256 + 128u) >> 8);
        }
    }
}

/* =========================================================================
 * 3. Streaming Baseline JFIF 4:2:0 JPEG Encoder (Quality ~93, Annex-K)
 * ========================================================================= */
/* High-quality (~93) Luminance & Chrominance quantization tables (named for --data-symbol) */
const uint8_t dbl_jpg_qt[128] __attribute__((visibility("default"))) = {
     2,  2,  2,  2,  3,  2,  2,  2,
     2,  2,  3,  2,  2,  3,  3,  6,
     4,  3,  3,  3,  3,  7,  5,  5,
     4,  6,  8,  7,  9,  8,  8,  7,
     8,  8,  9, 10, 13, 11,  9, 10,
    12, 10,  8,  8, 11, 15, 11, 12,
    13, 14, 14, 14, 14,  9, 11, 16,
    17, 16, 14, 17, 13, 14, 14, 14,
     2,  3,  3,  3,  3,  3,  7,  4,
     4,  7, 14,  9,  8,  9, 14, 14,
    14, 14, 14, 14, 14, 14, 14, 14,
    14, 14, 14, 14, 14, 14, 14, 14,
    14, 14, 14, 14, 14, 14, 14, 14,
    14, 14, 14, 14, 14, 14, 14, 14,
    14, 14, 14, 14, 14, 14, 14, 14,
    14, 14, 14, 14, 14, 14, 14, 14
};
#define kEncQtY (&dbl_jpg_qt[0])
#define kEncQtC (&dbl_jpg_qt[64])

static const uint8_t kStdDcYBits[16] = { 0,1,5,1,1,1,1,1,1,0,0,0,0,0,0,0 };
static const uint8_t kStdDcYVals[12] = { 0,1,2,3,4,5,6,7,8,9,10,11 };
static const uint8_t kStdDcCBits[16] = { 0,3,1,1,1,1,1,1,1,1,1,0,0,0,0,0 };
static const uint8_t kStdDcCVals[12] = { 0,1,2,3,4,5,6,7,8,9,10,11 };

static const uint8_t kStdAcYBits[16] = { 0,2,1,3,3,2,4,3,5,5,4,4,0,0,1,125 };
static const uint8_t kStdAcYVals[162] = {
    0x01,0x02,0x03,0x00,0x04,0x11,0x05,0x12,0x21,0x31,0x41,0x06,0x13,0x51,0x61,0x07,
    0x22,0x71,0x14,0x32,0x81,0x91,0xa1,0x08,0x23,0x42,0xb1,0xc1,0x15,0x52,0xd1,0xf0,
    0x24,0x33,0x62,0x72,0x82,0x09,0x0a,0x16,0x17,0x18,0x19,0x1a,0x25,0x26,0x27,0x28,
    0x29,0x2a,0x34,0x35,0x36,0x37,0x38,0x39,0x3a,0x43,0x44,0x45,0x46,0x47,0x48,0x49,
    0x4a,0x53,0x54,0x55,0x56,0x57,0x58,0x59,0x5a,0x63,0x64,0x65,0x66,0x67,0x68,0x69,
    0x6a,0x73,0x74,0x75,0x76,0x77,0x78,0x79,0x7a,0x83,0x84,0x85,0x86,0x87,0x88,0x89,
    0x8a,0x92,0x93,0x94,0x95,0x96,0x97,0x98,0x99,0x9a,0xa2,0xa3,0xa4,0xa5,0xa6,0xa7,
    0xa8,0xa9,0xaa,0xb2,0xb3,0xb4,0xb5,0xb6,0xb7,0xb8,0xb9,0xba,0xc2,0xc3,0xc4,0xc5,
    0xc6,0xc7,0xc8,0xc9,0xca,0xd2,0xd3,0xd4,0xd5,0xd6,0xd7,0xd8,0xd9,0xda,0xe1,0xe2,
    0xe3,0xe4,0xe5,0xe6,0xe7,0xe8,0xe9,0xea,0xf1,0xf2,0xf3,0xf4,0xf5,0xf6,0xf7,0xf8,
    0xf9,0xfa
};
static const uint8_t kStdAcCBits[16] = { 0,2,1,2,4,4,3,4,7,5,4,4,0,1,2,119 };
static const uint8_t kStdAcCVals[162] = {
    0x00,0x01,0x02,0x03,0x11,0x04,0x05,0x21,0x31,0x06,0x12,0x41,0x51,0x07,0x61,0x71,
    0x13,0x22,0x32,0x81,0x08,0x14,0x42,0x91,0xa1,0xb1,0xc1,0x09,0x23,0x33,0x52,0xf0,
    0x15,0x62,0x72,0xd1,0x0a,0x16,0x24,0x34,0xe1,0x25,0xf1,0x17,0x18,0x19,0x1a,0x26,
    0x27,0x28,0x29,0x2a,0x35,0x36,0x37,0x38,0x39,0x3a,0x43,0x44,0x45,0x46,0x47,0x48,
    0x49,0x4a,0x53,0x54,0x55,0x56,0x57,0x58,0x59,0x5a,0x63,0x64,0x65,0x66,0x67,0x68,
    0x69,0x6a,0x73,0x74,0x75,0x76,0x77,0x78,0x79,0x7a,0x82,0x83,0x84,0x85,0x86,0x87,
    0x88,0x89,0x8a,0x92,0x93,0x94,0x95,0x96,0x97,0x98,0x99,0x9a,0xa2,0xa3,0xa4,0xa5,
    0xa6,0xa7,0xa8,0xa9,0xaa,0xb2,0xb3,0xb4,0xb5,0xb6,0xb7,0xb8,0xb9,0xba,0xc2,0xc3,
    0xc4,0xc5,0xc6,0xc7,0xc8,0xc9,0xca,0xd2,0xd3,0xd4,0xd5,0xd6,0xd7,0xd8,0xd9,0xda,
    0xe2,0xe3,0xe4,0xe5,0xe6,0xe7,0xe8,0xe9,0xea,0xf2,0xf3,0xf4,0xf5,0xf6,0xf7,0xf8,
    0xf9,0xfa
};

struct jenc {
    struct dbl_fsys *fs;
    int              fh;
    uint8_t          buf[DBL_IO_BUF_SZ];
    uint32_t         pos;
    uint32_t         bitbuf;
    int              bitcnt;
    uint16_t         width;
    uint16_t         height;
    int32_t          dc_prev[3];
    uint16_t         dc_y_code[12], dc_c_code[12];
    uint8_t          dc_y_len[12],  dc_c_len[12];
    uint16_t         ac_y_code[256], ac_c_code[256];
    uint8_t          ac_y_len[256],  ac_c_len[256];
    uint16_t         qt_y_recip[64], qt_c_recip[64];
    int              err;
};

static void jenc_flush(struct jenc *e) {
    if (e->pos > 0 && !e->err) {
        int n = e->fs->write(e->fh, e->buf, (int32_t)e->pos);
        if (n != (int)e->pos) e->err = 1;
    }
    e->pos = 0;
}

static inline void jenc_put_byte(struct jenc *e, uint8_t b) {
    e->buf[e->pos++] = b;
    if (e->pos >= DBL_IO_BUF_SZ) jenc_flush(e);
}

static void jenc_put_bytes(struct jenc *e, const uint8_t *src, int n) {
    for (int i = 0; i < n; i++) jenc_put_byte(e, src[i]);
}

static inline void jenc_put_bits(struct jenc *e, uint32_t bits, int n) {
    uint32_t bb = (e->bitbuf << n) | (bits & ((1u << n) - 1u));
    int cnt = e->bitcnt + n;
    if (e->pos + 4u < DBL_IO_BUF_SZ) {
        if (cnt >= 24) {
            uint32_t w3 = (bb >> (cnt - 24)) & 0xFFFFFFu;
            if (((~w3 - 0x010101u) & w3 & 0x808080u) == 0u) {
                uint8_t *p = e->buf + e->pos;
                p[0] = (uint8_t)(w3 >> 16);
                p[1] = (uint8_t)(w3 >> 8);
                p[2] = (uint8_t)w3;
                e->pos += 3u;
                e->bitbuf = bb;
                e->bitcnt = cnt - 24;
                return;
            }
        } else if (cnt >= 16) {
            uint32_t w2 = (bb >> (cnt - 16)) & 0xFFFFu;
            if (((~w2 - 0x0101u) & w2 & 0x8080u) == 0u) {
                uint8_t *p = e->buf + e->pos;
                p[0] = (uint8_t)(w2 >> 8);
                p[1] = (uint8_t)w2;
                e->pos += 2u;
                e->bitbuf = bb;
                e->bitcnt = cnt - 16;
                return;
            }
        } else if (cnt >= 8) {
            uint8_t b = (uint8_t)((bb >> (cnt - 8)) & 0xFFu);
            if (b != 0xFFu) {
                e->buf[e->pos++] = b;
                e->bitbuf = bb;
                e->bitcnt = cnt - 8;
                return;
            }
        } else {
            e->bitbuf = bb;
            e->bitcnt = cnt;
            return;
        }
    }
    e->bitbuf = bb;
    e->bitcnt = cnt;
    while (e->bitcnt >= 8) {
        e->bitcnt -= 8;
        uint8_t b = (uint8_t)((e->bitbuf >> e->bitcnt) & 0xFFu);
        jenc_put_byte(e, b);
        if (b == 0xFFu) jenc_put_byte(e, 0x00u);
    }
}

static inline void jenc_put_huff_val(struct jenc *e, uint32_t code, int clen,
                                     uint32_t val, int vlen) {
    int tot = clen + vlen;
    if (tot <= 24) {
        uint32_t vmask = (1u << vlen) - 1u;
        jenc_put_bits(e, (code << vlen) | (val & vmask), tot);
    } else {
        jenc_put_bits(e, code, clen);
        jenc_put_bits(e, val, vlen);
    }
}

static void jenc_build_huff(const uint8_t *bits16, const uint8_t *vals,
                            uint16_t *codes, uint8_t *lens) {
    uint16_t code = 0;
    int p = 0;
    for (int l = 1; l <= 16; l++) {
        for (int k = 0; k < bits16[l - 1]; k++) {
            uint8_t sym = vals[p++];
            codes[sym] = code++;
            lens[sym] = (uint8_t)l;
        }
        code <<= 1;
    }
}

/* Fast integer 8x8 FDCT (Loeffler 11-bit fixed point) with sparse-column & constant-row bypass */
static uint32_t jenc_fdct8x8_sparse(int32_t *data) {
    uint32_t col_mask = 0u;
    for (int r = 0; r < 8; r++) {
        int32_t *d = data + r * 8;
        int32_t d0 = d[0];
        if (((d0 ^ d[1]) | (d0 ^ d[2]) | (d0 ^ d[3]) | (d0 ^ d[4]) |
             (d0 ^ d[5]) | (d0 ^ d[6]) | (d0 ^ d[7])) == 0) {
            int32_t dc = d0 << 5;
            d[0] = dc;
            d[1] = 0; d[2] = 0; d[3] = 0; d[4] = 0; d[5] = 0; d[6] = 0; d[7] = 0;
            if (dc != 0) col_mask |= 1u;
            continue;
        }
        int32_t tmp0 = d0 + d[7], tmp7 = d0 - d[7];
        int32_t tmp1 = d[1] + d[6], tmp6 = d[1] - d[6];
        int32_t tmp2 = d[2] + d[5], tmp5 = d[2] - d[5];
        int32_t tmp3 = d[3] + d[4], tmp4 = d[3] - d[4];

        int32_t tmp10 = tmp0 + tmp3, tmp13 = tmp0 - tmp3;
        int32_t tmp11 = tmp1 + tmp2, tmp12 = tmp1 - tmp2;

        int32_t o0 = (tmp10 + tmp11) << 2;
        int32_t o4 = (tmp10 - tmp11) << 2;
        int32_t z1 = (tmp12 + tmp13) * 4433;
        int32_t o2 = (z1 + tmp13 * 6270 + 1024) >> 11;
        int32_t o6 = (z1 - tmp12 * 15137 + 1024) >> 11;

        int32_t z2 = tmp4 + tmp6, z3 = tmp5 + tmp7;
        int32_t z4 = tmp4 + tmp7, z5 = tmp5 + tmp6;
        int32_t z6 = (z2 + z3) * 9633;
        int32_t t4 = tmp4 * 2446, t5 = tmp5 * 16819, t6 = tmp6 * 25172, t7 = tmp7 * 12299;
        z2 = z2 * -16069 + z6; z3 = z3 * -3196 + z6;
        z4 *= -7373; z5 *= -20995;

        int32_t o7 = (t4 + z4 + z2 + 1024) >> 11;
        int32_t o5 = (t5 + z5 + z3 + 1024) >> 11;
        int32_t o3 = (t6 + z5 + z2 + 1024) >> 11;
        int32_t o1 = (t7 + z4 + z3 + 1024) >> 11;
        d[0] = o0; d[1] = o1; d[2] = o2; d[3] = o3;
        d[4] = o4; d[5] = o5; d[6] = o6; d[7] = o7;
        col_mask |= (uint32_t)(o0 != 0) | ((uint32_t)(o1 != 0) << 1)
                  | ((uint32_t)(o2 != 0) << 2) | ((uint32_t)(o3 != 0) << 3)
                  | ((uint32_t)(o4 != 0) << 4) | ((uint32_t)(o5 != 0) << 5)
                  | ((uint32_t)(o6 != 0) << 6) | ((uint32_t)(o7 != 0) << 7);
    }
    uint32_t ac_any = col_mask & ~1u;
    for (int c = 0; c < 8; c++) {
        if (!(col_mask & (1u << c))) continue;
        int32_t c0 = data[c + 0];
        if (((c0 ^ data[c + 8]) | (c0 ^ data[c + 16]) | (c0 ^ data[c + 24]) |
             (c0 ^ data[c + 32]) | (c0 ^ data[c + 40]) | (c0 ^ data[c + 48]) |
             (c0 ^ data[c + 56])) == 0) {
            data[c +  0] = (c0 + 2) >> 2;
            data[c +  8] = 0; data[c + 16] = 0; data[c + 24] = 0;
            data[c + 32] = 0; data[c + 40] = 0; data[c + 48] = 0; data[c + 56] = 0;
            continue;
        }
        int32_t tmp0 = c0 + data[c + 56], tmp7 = c0 - data[c + 56];
        int32_t tmp1 = data[c +  8] + data[c + 48], tmp6 = data[c +  8] - data[c + 48];
        int32_t tmp2 = data[c + 16] + data[c + 40], tmp5 = data[c + 16] - data[c + 40];
        int32_t tmp3 = data[c + 24] + data[c + 32], tmp4 = data[c + 24] - data[c + 32];

        int32_t tmp10 = tmp0 + tmp3, tmp13 = tmp0 - tmp3;
        int32_t tmp11 = tmp1 + tmp2, tmp12 = tmp1 - tmp2;

        data[c +  0] = (tmp10 + tmp11 + 16) >> 5;
        data[c + 32] = (tmp10 - tmp11 + 16) >> 5;
        int32_t z1 = (tmp12 + tmp13) * 4433;
        data[c + 16] = (z1 + tmp13 * 6270 + 131072) >> 18;
        data[c + 48] = (z1 - tmp12 * 15137 + 131072) >> 18;

        int32_t z2 = tmp4 + tmp6, z3 = tmp5 + tmp7;
        int32_t z4 = tmp4 + tmp7, z5 = tmp5 + tmp6;
        int32_t z6 = (z2 + z3) * 9633;
        int32_t t4 = tmp4 * 2446, t5 = tmp5 * 16819, t6 = tmp6 * 25172, t7 = tmp7 * 12299;
        z2 = z2 * -16069 + z6; z3 = z3 * -3196 + z6;
        z4 *= -7373; z5 *= -20995;

        data[c + 56] = (t4 + z4 + z2 + 131072) >> 18;
        data[c + 40] = (t5 + z5 + z3 + 131072) >> 18;
        data[c + 24] = (t6 + z5 + z2 + 131072) >> 18;
        data[c +  8] = (t7 + z4 + z3 + 131072) >> 18;
        if (c == 0) ac_any |= 1u;
    }
    return ac_any;
}

static void __attribute__((unused)) jenc_fdct8x8(int32_t *data) {
    (void)jenc_fdct8x8_sparse(data);
}

static inline int jenc_bitlen(int v) {
    uint32_t u = (uint32_t)v;
    uint32_t av = (v < 0) ? (0u - u) : u;
    return av ? (32 - __builtin_clz(av)) : 0;
}

static void jenc_write_block(struct jenc *e, int32_t *blk, int comp_idx) {
    uint32_t ac_any = jenc_fdct8x8_sparse(blk);
    const uint16_t *qtr  = (comp_idx == 0) ? e->qt_y_recip : e->qt_c_recip;
    const uint16_t *dc_c = (comp_idx == 0) ? e->dc_y_code  : e->dc_c_code;
    const uint8_t  *dc_l = (comp_idx == 0) ? e->dc_y_len   : e->dc_c_len;
    const uint16_t *ac_c = (comp_idx == 0) ? e->ac_y_code  : e->ac_c_code;
    const uint8_t  *ac_l = (comp_idx == 0) ? e->ac_y_len   : e->ac_c_len;

    int32_t v0 = blk[0];
    int32_t r0 = (int32_t)qtr[0];
    int32_t q0 = (v0 >= 0) ? ((v0 * r0 + 32768) >> 16) : -((-v0 * r0 + 32768) >> 16);

    /* DC */
    int diff = q0 - e->dc_prev[comp_idx];
    e->dc_prev[comp_idx] = q0;
    int nb = jenc_bitlen(diff);
    if (nb > 11) nb = 11;
    if (nb > 0) {
        int val = (diff < 0) ? (diff + (1 << nb) - 1) : diff;
        jenc_put_huff_val(e, dc_c[nb], dc_l[nb], (uint32_t)val, nb);
    } else {
        jenc_put_bits(e, dc_c[0], dc_l[0]);
    }

    if (!ac_any) {
        jenc_put_bits(e, ac_c[0x00], ac_l[0x00]);
        return;
    }

    /* AC: skip zero FDCT entries and track last_nz inline */
    int32_t q[64];
    int last_nz = 0;
    for (int i = 1; i < 64; i++) {
        int32_t v = blk[kJpgZigZag[i]];
        if (v == 0) { q[i] = 0; continue; }
        int32_t r = (int32_t)qtr[i];
        int32_t qi = (v >= 0) ? ((v * r + 32768) >> 16) : -((-v * r + 32768) >> 16);
        q[i] = qi;
        if (qi != 0) last_nz = i;
    }
    int zrun = 0;
    for (int i = 1; i <= last_nz; i++) {
        int v = q[i];
        if (v == 0) {
            zrun++;
            if (zrun == 16) {
                jenc_put_bits(e, ac_c[0xF0], ac_l[0xF0]);
                zrun = 0;
            }
        } else {
            int sz = jenc_bitlen(v);
            if (sz > 10) sz = 10;
            uint8_t sym = (uint8_t)((zrun << 4) | sz);
            int val = (v < 0) ? (v + (1 << sz) - 1) : v;
            jenc_put_huff_val(e, ac_c[sym], ac_l[sym], (uint32_t)val, sz);
            zrun = 0;
        }
    }
    if (last_nz < 63) {
        jenc_put_bits(e, ac_c[0x00], ac_l[0x00]); /* EOB */
    }
}

static void jenc_write_dct_zz(struct jenc *e, const int32_t *zz_deq, int comp_idx);

static void jenc_write_dct_zz_sparse(struct jenc *e, const int32_t *zz_deq,
                                     int max_k, int comp_idx) {
    if (max_k >= 63) {
        jenc_write_dct_zz(e, zz_deq, comp_idx);
        return;
    }
    const uint16_t *qtr  = (comp_idx == 0) ? e->qt_y_recip : e->qt_c_recip;
    const uint16_t *dc_c = (comp_idx == 0) ? e->dc_y_code  : e->dc_c_code;
    const uint8_t  *dc_l = (comp_idx == 0) ? e->dc_y_len   : e->dc_c_len;
    const uint16_t *ac_c = (comp_idx == 0) ? e->ac_y_code  : e->ac_c_code;
    const uint8_t  *ac_l = (comp_idx == 0) ? e->ac_y_len   : e->ac_c_len;

    int32_t v0 = zz_deq[0];
    int32_t r0 = (int32_t)qtr[0];
    int32_t q0 = (v0 >= 0) ? ((v0 * r0 + 32768) >> 16) : -((-v0 * r0 + 32768) >> 16);
    int diff = q0 - e->dc_prev[comp_idx];
    e->dc_prev[comp_idx] = q0;
    int nb = jenc_bitlen(diff);
    if (nb > 11) nb = 11;
    if (nb > 0) {
        int val = (diff < 0) ? (diff + (1 << nb) - 1) : diff;
        jenc_put_huff_val(e, dc_c[nb], dc_l[nb], (uint32_t)val, nb);
    } else {
        jenc_put_bits(e, dc_c[0], dc_l[0]);
    }

    int32_t q[64];
    int last_nz = 0;
    for (int i = 1; i <= max_k; i++) {
        int32_t v = zz_deq[i];
        if (v == 0) { q[i] = 0; continue; }
        int32_t r = (int32_t)qtr[i];
        int32_t qi = (v >= 0) ? ((v * r + 32768) >> 16) : -((-v * r + 32768) >> 16);
        q[i] = qi;
        if (qi != 0) last_nz = i;
    }
    int zrun = 0;
    for (int i = 1; i <= last_nz; i++) {
        int v = q[i];
        if (v == 0) {
            zrun++;
            if (zrun == 16) { jenc_put_bits(e, ac_c[0xF0], ac_l[0xF0]); zrun = 0; }
        } else {
            int sz = jenc_bitlen(v);
            if (sz > 10) sz = 10;
            uint8_t sym = (uint8_t)((zrun << 4) | sz);
            int val = (v < 0) ? (v + (1 << sz) - 1) : v;
            jenc_put_huff_val(e, ac_c[sym], ac_l[sym], (uint32_t)val, sz);
            zrun = 0;
        }
    }
    if (last_nz < 63) jenc_put_bits(e, ac_c[0x00], ac_l[0x00]);
}

/* Encode a pre-computed zigzag DCT block directly (no FDCT! Used by ~2s DCT AVERAGE) */
static void jenc_write_dct_zz(struct jenc *e, const int32_t *zz_deq, int comp_idx) {
    const uint16_t *qtr  = (comp_idx == 0) ? e->qt_y_recip : e->qt_c_recip;
    const uint16_t *dc_c = (comp_idx == 0) ? e->dc_y_code  : e->dc_c_code;
    const uint8_t  *dc_l = (comp_idx == 0) ? e->dc_y_len   : e->dc_c_len;
    const uint16_t *ac_c = (comp_idx == 0) ? e->ac_y_code  : e->ac_c_code;
    const uint8_t  *ac_l = (comp_idx == 0) ? e->ac_y_len   : e->ac_c_len;

    int32_t q[64];
    for (int i = 0; i < 64; i++) {
        int32_t v = zz_deq[i];
        int32_t r = (int32_t)qtr[i];
        q[i] = (v >= 0) ? ((v * r + 32768) >> 16) : -((-v * r + 32768) >> 16);
    }

    int diff = q[0] - e->dc_prev[comp_idx];
    e->dc_prev[comp_idx] = q[0];
    int nb = jenc_bitlen(diff);
    if (nb > 11) nb = 11;
    jenc_put_bits(e, dc_c[nb], dc_l[nb]);
    if (nb > 0) {
        int val = (diff < 0) ? (diff + (1 << nb) - 1) : diff;
        jenc_put_bits(e, (uint32_t)val, nb);
    }

    int last_nz = 63;
    while (last_nz > 0 && q[last_nz] == 0) last_nz--;
    int zrun = 0;
    for (int i = 1; i <= last_nz; i++) {
        int v = q[i];
        if (v == 0) {
            zrun++;
            if (zrun == 16) { jenc_put_bits(e, ac_c[0xF0], ac_l[0xF0]); zrun = 0; }
        } else {
            int sz = jenc_bitlen(v);
            if (sz > 10) sz = 10;
            uint8_t sym = (uint8_t)((zrun << 4) | sz);
            jenc_put_bits(e, ac_c[sym], ac_l[sym]);
            int val = (v < 0) ? (v + (1 << sz) - 1) : v;
            jenc_put_bits(e, (uint32_t)val, sz);
            zrun = 0;
        }
    }
    if (last_nz < 63) jenc_put_bits(e, ac_c[0x00], ac_l[0x00]);
}

/* Blend 1 MCU row directly in DCT domain (NO IDCT, NO RGB, NO FDCT -> ~2s for 24MP 4:2:2!) */
__attribute__((optimize("O2")))
static int dbl_dct_blend_mcu_row(struct jdec *da, struct jdec *db, struct jenc *e, uint32_t alpha256) {
    if (da->cur_mcu_y >= da->mcus_y || db->cur_mcu_y >= db->mcus_y) return 1;
    int32_t wb = (int32_t)(alpha256 >> 1);
    int32_t wa = 256 - wb;
    int32_t ba[64], bb[64], bo[64];
    int n_y  = da->comp[0].h * da->comp[0].v;
    int n_cb = da->comp[1].h * da->comp[1].v;
    int n_cr = da->comp[2].h * da->comp[2].v;

    (void)jdec_decode_block_dct;
    for (int i = 0; i < 64; i++) { ba[i] = 0; bb[i] = 0; }
    int max_a = 0, max_b = 0;
    for (uint16_t mx = 0; mx < da->mcus_x; mx++) {
        for (int b = 0; b < n_y; b++) {
            max_a = jdec_decode_block_dct_sparse(da, &da->comp[0], ba, max_a);
            max_b = jdec_decode_block_dct_sparse(db, &db->comp[0], bb, max_b);
            int max_k = (max_a > max_b) ? max_a : max_b;
            for (int k = 0; k <= max_k; k++) bo[k] = (ba[k] * wa + bb[k] * wb + 128) >> 8;
            jenc_write_dct_zz_sparse(e, bo, max_k, 0);
        }
        for (int b = 0; b < n_cb; b++) {
            max_a = jdec_decode_block_dct_sparse(da, &da->comp[1], ba, max_a);
            max_b = jdec_decode_block_dct_sparse(db, &db->comp[1], bb, max_b);
            int max_k = (max_a > max_b) ? max_a : max_b;
            for (int k = 0; k <= max_k; k++) bo[k] = (ba[k] * wa + bb[k] * wb + 128) >> 8;
            jenc_write_dct_zz_sparse(e, bo, max_k, 1);
        }
        for (int b = 0; b < n_cr; b++) {
            max_a = jdec_decode_block_dct_sparse(da, &da->comp[2], ba, max_a);
            max_b = jdec_decode_block_dct_sparse(db, &db->comp[2], bb, max_b);
            int max_k = (max_a > max_b) ? max_a : max_b;
            for (int k = 0; k <= max_k; k++) bo[k] = (ba[k] * wa + bb[k] * wb + 128) >> 8;
            jenc_write_dct_zz_sparse(e, bo, max_k, 2);
        }
    }
    da->cur_mcu_y++;
    db->cur_mcu_y++;
    return 0;
}

/* Sparse DCT-domain MCU-row blender with optional inline DC capture for 0-read preview */
static int dbl_dct_blend_mcu_row_dc(struct jdec *da, struct jdec *db, struct jenc *e,
                                    uint32_t alpha256,
                                    uint8_t (*out_y)[1024],
                                    uint8_t (*out_cb)[1024],
                                    uint8_t (*out_cr)[1024]) {
    if (!out_y) return dbl_dct_blend_mcu_row(da, db, e, alpha256);
    if (da->cur_mcu_y >= da->mcus_y || db->cur_mcu_y >= db->mcus_y) return 1;
    int32_t wb = (int32_t)(alpha256 >> 1);
    int32_t wa = 256 - wb;
    int32_t ba[64], bb[64], bo[64];
    (void)jdec_decode_block_dct;
    for (int i = 0; i < 64; i++) { ba[i] = 0; bb[i] = 0; }
    int h0 = da->comp[0].h, v0 = da->comp[0].v;
    int h1 = da->comp[1].h, v1 = da->comp[1].v;
    int h2 = da->comp[2].h, v2 = da->comp[2].v;
    int32_t qy0 = (int32_t)kEncQtY[0];
    int32_t qc0 = (int32_t)kEncQtC[0];
    int max_a = 0, max_b = 0;

    for (uint16_t mx = 0; mx < da->mcus_x; mx++) {
        for (int vy = 0; vy < v0; vy++) {
            for (int hx = 0; hx < h0; hx++) {
                max_a = jdec_decode_block_dct_sparse(da, &da->comp[0], ba, max_a);
                max_b = jdec_decode_block_dct_sparse(db, &db->comp[0], bb, max_b);
                int max_k = (max_a > max_b) ? max_a : max_b;
                for (int k = 0; k <= max_k; k++) bo[k] = (ba[k] * wa + bb[k] * wb + 128) >> 8;
                jenc_write_dct_zz_sparse(e, bo, max_k, 0);
                int x = (int)mx * h0 + hx;
                if (x < 1024) out_y[vy][x] = dbl_clamp8(((e->dc_prev[0] * qy0) >> 3) + 128);
            }
        }
        for (int vy = 0; vy < v1; vy++) {
            for (int hx = 0; hx < h1; hx++) {
                max_a = jdec_decode_block_dct_sparse(da, &da->comp[1], ba, max_a);
                max_b = jdec_decode_block_dct_sparse(db, &db->comp[1], bb, max_b);
                int max_k = (max_a > max_b) ? max_a : max_b;
                for (int k = 0; k <= max_k; k++) bo[k] = (ba[k] * wa + bb[k] * wb + 128) >> 8;
                jenc_write_dct_zz_sparse(e, bo, max_k, 1);
                int x = (int)mx * h1 + hx;
                if (x < 1024) out_cb[vy][x] = dbl_clamp8(((e->dc_prev[1] * qc0) >> 3) + 128);
            }
        }
        for (int vy = 0; vy < v2; vy++) {
            for (int hx = 0; hx < h2; hx++) {
                max_a = jdec_decode_block_dct_sparse(da, &da->comp[2], ba, max_a);
                max_b = jdec_decode_block_dct_sparse(db, &db->comp[2], bb, max_b);
                int max_k = (max_a > max_b) ? max_a : max_b;
                for (int k = 0; k <= max_k; k++) bo[k] = (ba[k] * wa + bb[k] * wb + 128) >> 8;
                jenc_write_dct_zz_sparse(e, bo, max_k, 2);
                int x = (int)mx * h2 + hx;
                if (x < 1024) out_cr[vy][x] = dbl_clamp8(((e->dc_prev[2] * qc0) >> 3) + 128);
            }
        }
    }
    da->cur_mcu_y++;
    db->cur_mcu_y++;
    return 0;
}

static int jenc_open_sub(struct jenc *e, struct dbl_fsys *fs, const char *path,
                         uint16_t width, uint16_t height, uint8_t y_hv) {
    uint8_t *p = (uint8_t *)e;
    for (uint32_t i = 0; i < sizeof(*e); i++) p[i] = 0;
    e->fs = fs;
    e->width = width;
    e->height = height;
    uint32_t fh = 0u;
    if (dbl_fsys_open_write(fs, path, &fh) != 0) return -1;
    e->fh = (int)fh;

    jenc_build_huff(kStdDcYBits, kStdDcYVals, e->dc_y_code, e->dc_y_len);
    jenc_build_huff(kStdDcCBits, kStdDcCVals, e->dc_c_code, e->dc_c_len);
    jenc_build_huff(kStdAcYBits, kStdAcYVals, e->ac_y_code, e->ac_y_len);
    jenc_build_huff(kStdAcCBits, kStdAcCVals, e->ac_c_code, e->ac_c_len);
    for (int i = 0; i < 64; i++) {
        e->qt_y_recip[i] = (uint16_t)((65536u + (uint32_t)(kEncQtY[i] >> 1)) / (uint32_t)kEncQtY[i]);
        e->qt_c_recip[i] = (uint16_t)((65536u + (uint32_t)(kEncQtC[i] >> 1)) / (uint32_t)kEncQtC[i]);
    }

    /* SOI + APP0 JFIF */
    static const uint8_t kHdr[] = {
        0xFF,0xD8, 0xFF,0xE0, 0x00,0x10, 'J','F','I','F',0x00, 0x01,0x01, 0x00, 0x00,0x01, 0x00,0x01, 0x00,0x00
    };
    jenc_put_bytes(e, kHdr, (int)sizeof(kHdr));

    /* DQT Y (0) & C (1) */
    uint8_t dqt_y[5] = { 0xFF, 0xDB, 0x00, 0x43, 0x00 };
    jenc_put_bytes(e, dqt_y, 5); jenc_put_bytes(e, kEncQtY, 64);
    uint8_t dqt_c[5] = { 0xFF, 0xDB, 0x00, 0x43, 0x01 };
    jenc_put_bytes(e, dqt_c, 5); jenc_put_bytes(e, kEncQtC, 64);

    /* SOF0 (y_hv: 0x22=4:2:0, 0x21=4:2:2 native Sony!) */
    uint8_t sof[19] = {
        0xFF,0xC0, 0x00,0x11, 0x08,
        (uint8_t)(height >> 8), (uint8_t)(height & 0xFF),
        (uint8_t)(width  >> 8), (uint8_t)(width  & 0xFF),
        0x03,
        0x01, y_hv, 0x00,
        0x02, 0x11, 0x01,
        0x03, 0x11, 0x01
    };
    jenc_put_bytes(e, sof, 19);

    /* DHT x 4 */
    uint8_t dht_dcy[5] = { 0xFF, 0xC4, 0x00, 0x1F, 0x00 };
    jenc_put_bytes(e, dht_dcy, 5); jenc_put_bytes(e, kStdDcYBits, 16); jenc_put_bytes(e, kStdDcYVals, 12);
    uint8_t dht_acy[5] = { 0xFF, 0xC4, 0x00, 0xB5, 0x10 };
    jenc_put_bytes(e, dht_acy, 5); jenc_put_bytes(e, kStdAcYBits, 16); jenc_put_bytes(e, kStdAcYVals, 162);
    uint8_t dht_dcc[5] = { 0xFF, 0xC4, 0x00, 0x1F, 0x01 };
    jenc_put_bytes(e, dht_dcc, 5); jenc_put_bytes(e, kStdDcCBits, 16); jenc_put_bytes(e, kStdDcCVals, 12);
    uint8_t dht_acc[5] = { 0xFF, 0xC4, 0x00, 0xB5, 0x11 };
    jenc_put_bytes(e, dht_acc, 5); jenc_put_bytes(e, kStdAcCBits, 16); jenc_put_bytes(e, kStdAcCVals, 162);

    /* SOS */
    static const uint8_t kSos[14] = {
        0xFF,0xDA, 0x00,0x0C, 0x03,
        0x01,0x00, 0x02,0x11, 0x03,0x11,
        0x00,0x3F,0x00
    };
    jenc_put_bytes(e, kSos, 14);
    return e->err ? -2 : 0;
}

/* Encode 16 scanlines of RGB24 (width * 3 stride) as 4:2:0 MCU row */
__attribute__((optimize("O2")))
static void jenc_encode_strip16(struct jenc *e, const uint8_t *rgb, int valid_rows) {
    int mcus_x = ((int)e->width + 15) / 16;
    int32_t y_blk[64], cb_blk[64], cr_blk[64];

    for (int mx = 0; mx < mcus_x; mx++) {
        int x0 = mx * 16;
        /* 4 Y blocks (2x2) */
        for (int by = 0; by < 2; by++) {
            if (valid_rows >= 16 && x0 + 16 <= (int)e->width) {
                /* Unclipped 16x16 MCU fast path: fuse 2x1 Y blocks + 2x2 Cb/Cr in one RGB read */
                int32_t y_blk1[64];
                uint32_t stride = (uint32_t)e->width * 3u;
                const uint8_t *base = rgb + (uint32_t)(by * 8) * stride + (uint32_t)x0 * 3u;
                for (int qr = 0; qr < 4; qr++) {
                    const uint8_t *r0 = base + (uint32_t)(qr * 2) * stride;
                    const uint8_t *r1 = r0 + stride;
                    int y_off0 = (qr * 2) * 8;
                    int y_off1 = y_off0 + 8;
                    int c_off  = (by * 4 + qr) * 8;
                    for (int qc = 0; qc < 4; qc++) {
                        int R00 = r0[0], G00 = r0[1], B00 = r0[2];
                        int R01 = r0[3], G01 = r0[4], B01 = r0[5];
                        int R10 = r1[0], G10 = r1[1], B10 = r1[2];
                        int R11 = r1[3], G11 = r1[4], B11 = r1[5];
                        y_blk[y_off0 + qc * 2 + 0] = ((19595 * R00 + 38470 * G00 + 7471 * B00 + 32768) >> 16) - 128;
                        y_blk[y_off0 + qc * 2 + 1] = ((19595 * R01 + 38470 * G01 + 7471 * B01 + 32768) >> 16) - 128;
                        y_blk[y_off1 + qc * 2 + 0] = ((19595 * R10 + 38470 * G10 + 7471 * B10 + 32768) >> 16) - 128;
                        y_blk[y_off1 + qc * 2 + 1] = ((19595 * R11 + 38470 * G11 + 7471 * B11 + 32768) >> 16) - 128;
                        int R = (R00 + R01 + R10 + R11 + 2) >> 2;
                        int G = (G00 + G01 + G10 + G11 + 2) >> 2;
                        int B = (B00 + B01 + B10 + B11 + 2) >> 2;
                        cb_blk[c_off + qc] = ((-11056 * R - 21712 * G + 32768 * B) >> 16);
                        cr_blk[c_off + qc] = (( 32768 * R - 27440 * G -  5328 * B) >> 16);
                        r0 += 6; r1 += 6;
                    }
                    for (int qc = 0; qc < 4; qc++) {
                        int R00 = r0[0], G00 = r0[1], B00 = r0[2];
                        int R01 = r0[3], G01 = r0[4], B01 = r0[5];
                        int R10 = r1[0], G10 = r1[1], B10 = r1[2];
                        int R11 = r1[3], G11 = r1[4], B11 = r1[5];
                        y_blk1[y_off0 + qc * 2 + 0] = ((19595 * R00 + 38470 * G00 + 7471 * B00 + 32768) >> 16) - 128;
                        y_blk1[y_off0 + qc * 2 + 1] = ((19595 * R01 + 38470 * G01 + 7471 * B01 + 32768) >> 16) - 128;
                        y_blk1[y_off1 + qc * 2 + 0] = ((19595 * R10 + 38470 * G10 + 7471 * B10 + 32768) >> 16) - 128;
                        y_blk1[y_off1 + qc * 2 + 1] = ((19595 * R11 + 38470 * G11 + 7471 * B11 + 32768) >> 16) - 128;
                        int R = (R00 + R01 + R10 + R11 + 2) >> 2;
                        int G = (G00 + G01 + G10 + G11 + 2) >> 2;
                        int B = (B00 + B01 + B10 + B11 + 2) >> 2;
                        cb_blk[c_off + 4 + qc] = ((-11056 * R - 21712 * G + 32768 * B) >> 16);
                        cr_blk[c_off + 4 + qc] = (( 32768 * R - 27440 * G -  5328 * B) >> 16);
                        r0 += 6; r1 += 6;
                    }
                }
                jenc_write_block(e, y_blk, 0);
                jenc_write_block(e, y_blk1, 0);
                continue;
            }
            for (int bx = 0; bx < 2; bx++) {
                int idx = 0;
                for (int r = 0; r < 8; r++) {
                    int py = by * 8 + r;
                    if (py >= valid_rows) py = valid_rows - 1;
                    const uint8_t *row = rgb + (uint32_t)py * e->width * 3u;
                    for (int c = 0; c < 8; c++) {
                        int px = x0 + bx * 8 + c;
                        if (px >= (int)e->width) px = (int)e->width - 1;
                        int R = row[px * 3 + 0];
                        int G = row[px * 3 + 1];
                        int B = row[px * 3 + 2];
                        int Y = ((19595 * R + 38470 * G + 7471 * B + 32768) >> 16) - 128;
                        y_blk[idx++] = Y;
                    }
                }
                jenc_write_block(e, y_blk, 0);
            }
        }
        /* 1 Cb + 1 Cr block (2x2 subsampled; already computed on unclipped fast path) */
        if (valid_rows < 16 || x0 + 16 > (int)e->width) {
            int cidx = 0;
            for (int r = 0; r < 8; r++) {
                int py0 = r * 2, py1 = r * 2 + 1;
                if (py0 >= valid_rows) py0 = valid_rows - 1;
                if (py1 >= valid_rows) py1 = valid_rows - 1;
                const uint8_t *r0 = rgb + (uint32_t)py0 * e->width * 3u;
                const uint8_t *r1 = rgb + (uint32_t)py1 * e->width * 3u;
                for (int c = 0; c < 8; c++) {
                    int px0 = x0 + c * 2, px1 = x0 + c * 2 + 1;
                    if (px0 >= (int)e->width) px0 = (int)e->width - 1;
                    if (px1 >= (int)e->width) px1 = (int)e->width - 1;
                    int R = (r0[px0*3+0] + r0[px1*3+0] + r1[px0*3+0] + r1[px1*3+0] + 2) >> 2;
                    int G = (r0[px0*3+1] + r0[px1*3+1] + r1[px0*3+1] + r1[px1*3+1] + 2) >> 2;
                    int B = (r0[px0*3+2] + r0[px1*3+2] + r1[px0*3+2] + r1[px1*3+2] + 2) >> 2;
                    cb_blk[cidx] = ((-11056 * R - 21712 * G + 32768 * B) >> 16);
                    cr_blk[cidx] = (( 32768 * R - 27440 * G -  5328 * B) >> 16);
                    cidx++;
                }
            }
        }
        jenc_write_block(e, cb_blk, 1);
        jenc_write_block(e, cr_blk, 2);
    }
}

static int jenc_close(struct jenc *e) {
    if (e->bitcnt > 0) {
        jenc_put_bits(e, 0x7Fu, 8 - e->bitcnt);
    }
    jenc_put_byte(e, 0xFFu);
    jenc_put_byte(e, 0xD9u); /* EOI */
    jenc_flush(e);
    int rc = e->err ? -1 : 0;
    if (e->fs && e->fh) {
        e->fs->base.close(e->fh);
        e->fh = 0;
    }
    return rc;
}

/* =========================================================================
 * 4. Ultra-Fast 1/8-Scale DC JPEG Thumbnail -> RGBA32 GPU Bitmap (~0.25s!)
 *    Decodes ONLY DC coefficients (zero IDCT!) directly into dst_px (dst_w x dst_h)
 *    with alpha (e.g. 96 for Ghost Overlay on Live View, 255 for Full Preview).
 * ========================================================================= */
struct dbl_dc_tmp {
    struct jdec d;
    uint8_t     row_y[2][1024];
    uint8_t     row_cb[2][1024];
    uint8_t     row_cr[2][1024];
};

__attribute__((optimize("O2")))
static int dbl_decode_dc_rgba(struct dbl_fsys *fs, const char *path,
                              uint32_t *dst_px, int dst_w, int dst_h,
                              uint32_t stride_px, uint8_t alpha) {
    struct dbl_dc_tmp *tmp = (struct dbl_dc_tmp *)zsd_mmap_anon((uint32_t)sizeof(struct dbl_dc_tmp));
    if (!tmp) return -1;
    struct jdec *d = &tmp->d;
    if (jdec_open(d, fs, path) != 0) {
        zsd_munmap_anon(tmp, (uint32_t)sizeof(struct dbl_dc_tmp));
        return -2;
    }

    int h0 = d->comp[0].h, v0 = d->comp[0].v;
    int h1 = d->comp[1].h, v1 = d->comp[1].v;
    int h2 = d->comp[2].h, v2 = d->comp[2].v;
    int dc_w = (int)d->mcus_x * h0;
    int dc_h = (int)d->mcus_y * v0;
    if (dc_w <= 0 || dc_h <= 0) {
        jdec_close(d);
        zsd_munmap_anon(tmp, (uint32_t)sizeof(struct dbl_dc_tmp));
        return -3;
    }

    int next_dy = 0;

    for (uint16_t my = 0; my < d->mcus_y; my++) {
        for (uint16_t mx = 0; mx < d->mcus_x; mx++) {
            if (d->restart_interval) {
                if (d->mcus_until_rst == 0) {
                    if (!d->rst_seen) {
                        for (;;) {
                            int b = jdec_get_byte(d);
                            if (b < 0) break;
                            if (b == 0xFF) {
                                int n = jdec_get_byte(d);
                                while (n == 0xFF) n = jdec_get_byte(d);
                                if (n < 0 || (n >= 0xD0 && n <= 0xD7) || n == 0xD9) break;
                            }
                        }
                    }
                    d->rst_seen = 0;
                    d->bitcnt = 0;
                    d->bitbuf = 0;
                    d->comp[0].dc_pred = 0;
                    d->comp[1].dc_pred = 0;
                    d->comp[2].dc_pred = 0;
                    d->mcus_until_rst = d->restart_interval;
                }
                d->mcus_until_rst--;
            }

            int32_t blk[64];
            for (int vy = 0; vy < v0; vy++) {
                for (int hx = 0; hx < h0; hx++) {
                    jdec_decode_block_dct(d, &d->comp[0], blk);
                    int x = (int)mx * h0 + hx;
                    if (x < 1024) tmp->row_y[vy][x] = dbl_clamp8((blk[0] >> 3) + 128);
                }
            }
            for (int vy = 0; vy < v1; vy++) {
                for (int hx = 0; hx < h1; hx++) {
                    jdec_decode_block_dct(d, &d->comp[1], blk);
                    int x = (int)mx * h1 + hx;
                    if (x < 1024) tmp->row_cb[vy][x] = dbl_clamp8((blk[0] >> 3) + 128);
                }
            }
            for (int vy = 0; vy < v2; vy++) {
                for (int hx = 0; hx < h2; hx++) {
                    jdec_decode_block_dct(d, &d->comp[2], blk);
                    int x = (int)mx * h2 + hx;
                    if (x < 1024) tmp->row_cr[vy][x] = dbl_clamp8((blk[0] >> 3) + 128);
                }
            }
        }

        int src_y0 = (int)my * v0;
        int src_y1 = src_y0 + v0;
        int sh_x = (h0 > h1) ? 1 : 0;
        int sh_y = (v0 > v1) ? 1 : 0;

        while (next_dy < dst_h) {
            int sy = (next_dy * dc_h) / dst_h;
            if (sy >= src_y1) break;
            int ry = sy - src_y0;
            if (ry < 0) ry = 0;
            if (ry >= v0) ry = v0 - 1;
            int cry = ry >> sh_y;
            uint32_t *out_row = dst_px + (uint32_t)next_dy * stride_px;
            for (int dx = 0; dx < dst_w; dx++) {
                /* 2-tap horizontal linear filter eliminates nearest-neighbor moire/jaggies */
                uint32_t fx = ((uint32_t)dx * (uint32_t)dc_w * 256u) / (uint32_t)dst_w;
                int sx0 = (int)(fx >> 8);
                int frac = (int)(fx & 255u);
                if (sx0 >= dc_w) sx0 = dc_w - 1;
                int sx1 = (sx0 + 1 < dc_w) ? (sx0 + 1) : sx0;
                if (sx0 >= 1024) sx0 = 1023;
                if (sx1 >= 1024) sx1 = 1023;
                int Y  = ((int)tmp->row_y[ry][sx0] * (256 - frac) + (int)tmp->row_y[ry][sx1] * frac + 128) >> 8;
                int c0 = sx0 >> sh_x, c1 = sx1 >> sh_x;
                int Cb = (((int)tmp->row_cb[cry][c0] * (256 - frac) + (int)tmp->row_cb[cry][c1] * frac + 128) >> 8) - 128;
                int Cr = (((int)tmp->row_cr[cry][c0] * (256 - frac) + (int)tmp->row_cr[cry][c1] * frac + 128) >> 8) - 128;
                int R = Y + ((91881 * Cr + 32768) >> 16);
                int G = Y - ((22554 * Cb + 46802 * Cr + 32768) >> 16);
                int B = Y + ((116130 * Cb + 32768) >> 16);
                uint32_t r8 = dbl_clamp8(R);
                uint32_t g8 = dbl_clamp8(G);
                uint32_t b8 = dbl_clamp8(B);
                /* Sony 0x300 = 0xRRGGBBAA (little-endian memory: A, B, G, R) */
                out_row[dx] = (uint32_t)alpha | (b8 << 8) | (g8 << 16) | (r8 << 24);
            }
            next_dy++;
        }
    }

    jdec_close(d);
    zsd_munmap_anon(tmp, (uint32_t)sizeof(struct dbl_dc_tmp));
    return 0;
}

#endif /* DBL_JPEG_H */
