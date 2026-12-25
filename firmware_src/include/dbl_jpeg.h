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

#if defined(__GNUC__) && !defined(__clang__)
#define DBL_OPT_O2 __attribute__((optimize("O2")))
#else
#define DBL_OPT_O2
#endif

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

    const uint8_t   *mem_data;
    uint32_t         mem_size;
    uint32_t         mem_off;
    uint32_t         file_read_total;
    uint32_t         pad_bytes;
    const uint16_t (*ac_skip)[256];
};

static int jdec_refill(struct jdec *d) {
    if (d->eof) return -1;
    if (d->mem_data) {
        uint32_t rem = d->mem_size - d->mem_off;
        if (rem == 0u) {
            d->eof = 1;
            d->pos = 0;
            d->len = 0;
            return -1;
        }
        uint32_t take = (rem < DBL_IO_BUF_SZ) ? rem : DBL_IO_BUF_SZ;
        for (uint32_t i = 0u; i < take; i++) d->buf[i] = d->mem_data[d->mem_off + i];
        d->mem_off += take;
        d->pos = 0;
        d->len = take;
        d->file_read_total += take;
        return 0;
    }
    int n = d->fs->base.read(d->fh, d->buf, (int32_t)DBL_IO_BUF_SZ);
    if (n <= 0) {
        d->eof = 1;
        d->pos = 0;
        d->len = 0;
        return -1;
    }
    d->pos = 0;
    d->len = (uint32_t)n;
    d->file_read_total += (uint32_t)n;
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
    if (need <= 16 && d->bitcnt < 8 && !d->rst_seen && (d->len - d->pos) >= 2u) {
        uint8_t b0 = d->buf[d->pos];
        uint8_t b1 = d->buf[d->pos + 1u];
        if (b0 != 0xFFu && b1 != 0xFFu) {
            d->pos += 2u;
            d->bitbuf = (d->bitbuf << 16) | ((uint32_t)b0 << 8) | (uint32_t)b1;
            d->bitcnt += 16;
            return;
        }
    }
    while (d->bitcnt < need) {
        int c = 0;
        if (!d->rst_seen) {
            c = jdec_get_byte(d);
            if (c < 0) {
                c = 0;
                d->pad_bytes++;
            } else if (c == 0xFF) {
                int next = jdec_get_byte(d);
                while (next == 0xFF) next = jdec_get_byte(d);
                if (next != 0x00) {
                    if (next >= 0xD0 && next <= 0xD7) d->rst_seen = 1;
                    else d->pad_bytes++;
                    c = 0;
                }
            }
        } else {
            d->pad_bytes++;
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

static inline int jdec_huff_decode(struct jdec *d, const struct jdec_huff *ht) {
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
    d->err = 1;
    return 0;
}

/* Fast integer 8x8 IDCT (Loeffler-like separable 1D butterfly, 12-bit fixed point) */
static void jdec_idct8x8(const int32_t *in, uint8_t *out, int stride) {
    int32_t tmp[64];
    for (int i = 0; i < 8; i++) {
        int32_t s0 = in[i +  0], s1 = in[i +  8], s2 = in[i + 16], s3 = in[i + 24];
        int32_t s4 = in[i + 32], s5 = in[i + 40], s6 = in[i + 48], s7 = in[i + 56];
        if ((s1 | s2 | s3 | s4 | s5 | s6 | s7) == 0) {
            int32_t dc = s0 << 2;
            tmp[i +  0] = dc; tmp[i +  8] = dc; tmp[i + 16] = dc; tmp[i + 24] = dc;
            tmp[i + 32] = dc; tmp[i + 40] = dc; tmp[i + 48] = dc; tmp[i + 56] = dc;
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

/* Dedicated DC-only block decoder: eliminates zz_out[64] zeroing and AC dequantize/zigzag stores */
static inline int32_t jdec_decode_block_dc_only(struct jdec *d, struct jdec_comp *c) {
    int s = jdec_huff_decode(d, &d->dc_ht[c->td & 3]);
    int diff = (s > 0) ? jdec_extend(jdec_get_bits(d, s), s) : 0;
    c->dc_pred += diff;
    int32_t dc_deq = c->dc_pred * (int32_t)d->qt[c->tq & 3][0];

    const struct jdec_huff *ac = &d->ac_ht[c->ta & 3];
    const uint16_t *sk_tbl = d->ac_skip ? d->ac_skip[c->ta & 3] : (const uint16_t *)0;
    for (int k = 1; k < 64; ) {
        if (sk_tbl) {
            if (d->bitcnt < 8) jdec_ensure_bits(d, 16);
            uint8_t peek8 = (uint8_t)((d->bitbuf >> (d->bitcnt - 8)) & 0xFFu);
            uint16_t sk = sk_tbl[peek8];
            if (sk) {
                int step = (int)(sk >> 8);
                if (k + step <= 64) {
                    d->bitcnt -= (int)(sk & 0xFFu);
                    k += step;
                    continue;
                }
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
        (void)jdec_get_bits(d, sz);
        k++;
    }
    return dc_deq;
}

static int jdec_decode_block(struct jdec *d, struct jdec_comp *c, uint8_t *out, int stride) {
    int32_t blk[64];
    for (int i = 0; i < 64; i++) blk[i] = 0;
    const uint16_t *qt = d->qt[c->tq & 3];

    int s = jdec_huff_decode(d, &d->dc_ht[c->td & 3]);
    int diff = (s > 0) ? jdec_extend(jdec_get_bits(d, s), s) : 0;
    c->dc_pred += diff;
    blk[0] = c->dc_pred * (int32_t)qt[0];

    const struct jdec_huff *ac = &d->ac_ht[c->ta & 3];
    for (int k = 1; k < 64; ) {
        int rs = jdec_huff_decode(d, ac);
        if (rs == 0) break; /* EOB */
        int run = (rs >> 4) & 0x0F;
        int sz  = rs & 0x0F;
        if (sz == 0) {
            if (run == 15) { k += 16; continue; }
            break;
        }
        k += run;
        if (k >= 64) break;
        int val = jdec_extend(jdec_get_bits(d, sz), sz);
        blk[kJpgZigZag[k]] = val * (int32_t)qt[k];
        k++;
    }
    jdec_idct8x8(blk, out, stride);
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
    if (!d->mem_data && d->fs && d->fh) {
        d->fs->base.close(d->fh);
        d->fh = 0;
    }
}

/* Decode 1 MCU row (d->mcu_h scanlines) into RGB24 strip (stride = out_w * 3) */
DBL_OPT_O2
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
    d->cur_mcu_y++;
    return 0;
}

/* =========================================================================
 * 2. Pixel-by-Pixel Double Exposure Blender (5 Modes + Opacity 10%..100%)
 *    alpha_256: 26 (~10%) .. 256 (100%) controls how strongly Photo B blends onto Photo A
 * ========================================================================= */
DBL_OPT_O2
static void dbl_blend_rgb(uint8_t *dst_a, const uint8_t *src_b,
                          uint32_t nbytes, int mode, uint32_t alpha_256) {
    uint32_t inv_a = 256u - alpha_256;
    if (mode == DBL_BLEND_SCREEN) {
        for (uint32_t i = 0; i < nbytes; i++) {
            uint32_t a = dst_a[i];
            uint32_t p = (255u - a) * (255u - src_b[i]) + 128u;
            uint32_t r = 255u - ((p + (p >> 8)) >> 8);
            dst_a[i] = (uint8_t)((a * inv_a + r * alpha_256 + 128u) >> 8);
        }
    } else if (mode == DBL_BLEND_AVERAGE) {
        /* At 100% opacity -> classic 50/50; at 50% -> 75% A + 25% B */
        uint32_t wb = alpha_256 >> 1;
        uint32_t wa = 256u - wb;
        for (uint32_t i = 0; i < nbytes; i++) {
            dst_a[i] = (uint8_t)(((uint32_t)dst_a[i] * wa + (uint32_t)src_b[i] * wb + 128u) >> 8);
        }
    } else if (mode == DBL_BLEND_LIGHTEN) {
        for (uint32_t i = 0; i < nbytes; i++) {
            uint32_t a = dst_a[i], b = src_b[i];
            uint32_t r = (b > a) ? b : a;
            dst_a[i] = (uint8_t)((a * inv_a + r * alpha_256 + 128u) >> 8);
        }
    } else if (mode == DBL_BLEND_ADD) {
        for (uint32_t i = 0; i < nbytes; i++) {
            uint32_t a = dst_a[i];
            uint32_t r = a + src_b[i];
            if (r > 255u) r = 255u;
            dst_a[i] = (uint8_t)((a * inv_a + r * alpha_256 + 128u) >> 8);
        }
    } else { /* DBL_BLEND_DARKEN (Canon/Fuji Dark) */
        for (uint32_t i = 0; i < nbytes; i++) {
            uint32_t a = dst_a[i], b = src_b[i];
            uint32_t r = (b < a) ? b : a;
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
    e->bitbuf = (e->bitbuf << n) | (bits & ((1u << n) - 1u));
    e->bitcnt += n;
    while (e->bitcnt >= 8) {
        e->bitcnt -= 8;
        uint8_t b = (uint8_t)((e->bitbuf >> e->bitcnt) & 0xFFu);
        jenc_put_byte(e, b);
        if (b == 0xFFu) jenc_put_byte(e, 0x00u);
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

/* Fast integer 8x8 FDCT (Loeffler 11-bit fixed point) */
static void jenc_fdct8x8(int32_t *data) {
    for (int r = 0; r < 8; r++) {
        int32_t *d = data + r * 8;
        int32_t tmp0 = d[0] + d[7], tmp7 = d[0] - d[7];
        int32_t tmp1 = d[1] + d[6], tmp6 = d[1] - d[6];
        int32_t tmp2 = d[2] + d[5], tmp5 = d[2] - d[5];
        int32_t tmp3 = d[3] + d[4], tmp4 = d[3] - d[4];

        int32_t tmp10 = tmp0 + tmp3, tmp13 = tmp0 - tmp3;
        int32_t tmp11 = tmp1 + tmp2, tmp12 = tmp1 - tmp2;

        d[0] = (tmp10 + tmp11) << 2;
        d[4] = (tmp10 - tmp11) << 2;
        int32_t z1 = (tmp12 + tmp13) * 4433;
        d[2] = (z1 + tmp13 * 6270 + 1024) >> 11;
        d[6] = (z1 - tmp12 * 15137 + 1024) >> 11;

        int32_t z2 = tmp4 + tmp6, z3 = tmp5 + tmp7;
        int32_t z4 = tmp4 + tmp7, z5 = tmp5 + tmp6;
        int32_t z6 = (z2 + z3) * 9633;
        int32_t t4 = tmp4 * 2446, t5 = tmp5 * 16819, t6 = tmp6 * 25172, t7 = tmp7 * 12299;
        z2 = z2 * -16069 + z6; z3 = z3 * -3196 + z6;
        z4 *= -7373; z5 *= -20995;

        d[7] = (t4 + z4 + z2 + 1024) >> 11;
        d[5] = (t5 + z5 + z3 + 1024) >> 11;
        d[3] = (t6 + z5 + z2 + 1024) >> 11;
        d[1] = (t7 + z4 + z3 + 1024) >> 11;
    }
    for (int c = 0; c < 8; c++) {
        int32_t tmp0 = data[c +  0] + data[c + 56], tmp7 = data[c +  0] - data[c + 56];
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
    }
}

static inline int jenc_bitlen(int v) {
    int av = (v < 0) ? -v : v;
    int n = 0;
    while (av > 0) { n++; av >>= 1; }
    return n;
}

static void jenc_write_block(struct jenc *e, int32_t *blk, int comp_idx) {
    jenc_fdct8x8(blk);
    const uint16_t *qtr  = (comp_idx == 0) ? e->qt_y_recip : e->qt_c_recip;
    const uint16_t *dc_c = (comp_idx == 0) ? e->dc_y_code  : e->dc_c_code;
    const uint8_t  *dc_l = (comp_idx == 0) ? e->dc_y_len   : e->dc_c_len;
    const uint16_t *ac_c = (comp_idx == 0) ? e->ac_y_code  : e->ac_c_code;
    const uint8_t  *ac_l = (comp_idx == 0) ? e->ac_y_len   : e->ac_c_len;

    int32_t q[64];
    for (int i = 0; i < 64; i++) {
        int32_t v = blk[kJpgZigZag[i]];
        int32_t r = (int32_t)qtr[i];
        q[i] = (v >= 0) ? ((v * r + 32768) >> 16) : -((-v * r + 32768) >> 16);
    }

    /* DC */
    int diff = q[0] - e->dc_prev[comp_idx];
    e->dc_prev[comp_idx] = q[0];
    int nb = jenc_bitlen(diff);
    if (nb > 11) nb = 11;
    jenc_put_bits(e, dc_c[nb], dc_l[nb]);
    if (nb > 0) {
        int val = (diff < 0) ? (diff + (1 << nb) - 1) : diff;
        jenc_put_bits(e, (uint32_t)val, nb);
    }

    /* AC */
    int last_nz = 63;
    while (last_nz > 0 && q[last_nz] == 0) last_nz--;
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
            jenc_put_bits(e, ac_c[sym], ac_l[sym]);
            int val = (v < 0) ? (v + (1 << sz) - 1) : v;
            jenc_put_bits(e, (uint32_t)val, sz);
            zrun = 0;
        }
    }
    if (last_nz < 63) {
        jenc_put_bits(e, ac_c[0x00], ac_l[0x00]); /* EOB */
    }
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
DBL_OPT_O2
static int dbl_dct_blend_mcu_row(struct jdec *da, struct jdec *db, struct jenc *e, uint32_t alpha256) {
    if (da->cur_mcu_y >= da->mcus_y || db->cur_mcu_y >= db->mcus_y) return 1;
    int32_t wb = (int32_t)(alpha256 >> 1);
    int32_t wa = 256 - wb;
    int32_t ba[64], bb[64], bo[64];
    int n_y  = da->comp[0].h * da->comp[0].v;
    int n_cb = da->comp[1].h * da->comp[1].v;
    int n_cr = da->comp[2].h * da->comp[2].v;

    for (uint16_t mx = 0; mx < da->mcus_x; mx++) {
        for (int b = 0; b < n_y; b++) {
            jdec_decode_block_dct(da, &da->comp[0], ba);
            jdec_decode_block_dct(db, &db->comp[0], bb);
            for (int k = 0; k < 64; k++) bo[k] = (ba[k] * wa + bb[k] * wb + 128) >> 8;
            jenc_write_dct_zz(e, bo, 0);
        }
        for (int b = 0; b < n_cb; b++) {
            jdec_decode_block_dct(da, &da->comp[1], ba);
            jdec_decode_block_dct(db, &db->comp[1], bb);
            for (int k = 0; k < 64; k++) bo[k] = (ba[k] * wa + bb[k] * wb + 128) >> 8;
            jenc_write_dct_zz(e, bo, 1);
        }
        for (int b = 0; b < n_cr; b++) {
            jdec_decode_block_dct(da, &da->comp[2], ba);
            jdec_decode_block_dct(db, &db->comp[2], bb);
            for (int k = 0; k < 64; k++) bo[k] = (ba[k] * wa + bb[k] * wb + 128) >> 8;
            jenc_write_dct_zz(e, bo, 2);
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
DBL_OPT_O2
static void jenc_encode_strip16(struct jenc *e, const uint8_t *rgb, int valid_rows) {
    int mcus_x = ((int)e->width + 15) / 16;
    int32_t y_blk[64], cb_blk[64], cr_blk[64];

    for (int mx = 0; mx < mcus_x; mx++) {
        int x0 = mx * 16;
        /* 4 Y blocks (2x2) */
        for (int by = 0; by < 2; by++) {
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
        /* 1 Cb + 1 Cr block (2x2 subsampled) */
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
 * 4. Ultra-Fast 1/8-Scale DC JPEG Thumbnail -> RGBA32 GPU Bitmap
 *    - Sony EXIF APP1 embedded preview fast path (when dc_w > dst_w*2 && dc_h > dst_h*2)
 *    - Dedicated DC-only block decoder + 8-bit peek AC-skip LUT + hoisted X filter
 * ========================================================================= */
#define DBL_EXIF_WINDOW_BYTES   65536u
#define DBL_EXIF_MAX_PREV_BYTES (2u * 1024u * 1024u)
#define DBL_EXIF_MAX_CANDS      4

struct dbl_exif_cand {
    uint32_t file_off;
    uint32_t byte_len;
    uint32_t tbuf_off;
    uint8_t  in_tbuf;
};

struct dbl_dc_tmp {
    struct jdec d;
    uint8_t     row_y[2][1024];
    uint8_t     row_cb[2][1024];
    uint8_t     row_cr[2][1024];
    uint16_t    ac_skip[4][256];
    uint32_t    x_lut[1024];
};
_Static_assert(sizeof(struct dbl_dc_tmp) <= 65536u, "dbl_dc_tmp exceeds 64KB mmap budget");

static inline uint16_t dbl_tiff_u16(const uint8_t *p, uint32_t off, int is_le) {
    return is_le ? (uint16_t)((uint16_t)p[off] | ((uint16_t)p[off + 1u] << 8))
                 : (uint16_t)(((uint16_t)p[off] << 8) | (uint16_t)p[off + 1u]);
}

static inline uint32_t dbl_tiff_u32(const uint8_t *p, uint32_t off, int is_le) {
    return is_le ? ((uint32_t)p[off] | ((uint32_t)p[off + 1u] << 8) |
                    ((uint32_t)p[off + 2u] << 16) | ((uint32_t)p[off + 3u] << 24))
                 : (((uint32_t)p[off] << 24) | ((uint32_t)p[off + 1u] << 16) |
                    ((uint32_t)p[off + 2u] << 8) | (uint32_t)p[off + 3u]);
}

static int dbl_parse_tiff_cands(const uint8_t *tbuf, uint32_t tlen, uint32_t tiff_file_off,
                                struct dbl_exif_cand *cands, int max_cands) {
    if (tlen < 8u || max_cands <= 0) return 0;
    int is_le = 0;
    if (tbuf[0] == 0x49u && tbuf[1] == 0x49u) is_le = 1;
    else if (tbuf[0] == 0x4Du && tbuf[1] == 0x4Du) is_le = 0;
    else return 0;
    if (dbl_tiff_u16(tbuf, 2u, is_le) != 42u) return 0;

    uint32_t q[8];
    uint32_t visited[8];
    int q_head = 0, q_tail = 0, n_vis = 0, n_cands = 0;
    uint32_t ifd0 = dbl_tiff_u32(tbuf, 4u, is_le);
    if (ifd0 >= 8u && ifd0 < tlen) q[q_tail++] = ifd0;

    while (q_head < q_tail && n_vis < 6) {
        uint32_t ifd_off = q[q_head++];
        int seen = 0;
        for (int v = 0; v < n_vis; v++) {
            if (visited[v] == ifd_off) { seen = 1; break; }
        }
        if (seen) continue;
        visited[n_vis++] = ifd_off;

        if (ifd_off < 8u || ifd_off > tlen || (tlen - ifd_off) < 2u) continue;
        uint32_t nent = dbl_tiff_u16(tbuf, ifd_off, is_le);
        if (nent > 512u) continue;
        uint32_t ent_bytes = nent * 12u;
        if ((tlen - (ifd_off + 2u)) < ent_bytes) continue;

        uint32_t jif_off = 0u, jif_len = 0u;
        int has_off = 0, has_len = 0;
        for (uint32_t e = 0u; e < nent; e++) {
            uint32_t eo = ifd_off + 2u + e * 12u;
            uint16_t tag = dbl_tiff_u16(tbuf, eo, is_le);
            uint16_t typ = dbl_tiff_u16(tbuf, eo + 2u, is_le);
            uint32_t cnt = dbl_tiff_u32(tbuf, eo + 4u, is_le);
            if (cnt == 1u && (typ == 3u || typ == 4u)) {
                uint32_t val = (typ == 3u) ? (uint32_t)dbl_tiff_u16(tbuf, eo + 8u, is_le)
                                           : dbl_tiff_u32(tbuf, eo + 8u, is_le);
                if (tag == 0x0201u) { jif_off = val; has_off = 1; }
                else if (tag == 0x0202u) { jif_len = val; has_len = 1; }
            }
            if (tag == 0x014Au && (typ == 4u || typ == 13u)) {
                if (cnt == 1u) {
                    uint32_t sub = dbl_tiff_u32(tbuf, eo + 8u, is_le);
                    if (sub >= 8u && sub < tlen && q_tail < 8) q[q_tail++] = sub;
                } else if (cnt > 1u && cnt <= 4u) {
                    uint32_t ao = dbl_tiff_u32(tbuf, eo + 8u, is_le);
                    if (ao >= 8u && ao <= tlen && (tlen - ao) >= cnt * 4u) {
                        for (uint32_t k = 0u; k < cnt && q_tail < 8; k++) {
                            uint32_t sub = dbl_tiff_u32(tbuf, ao + k * 4u, is_le);
                            if (sub >= 8u && sub < tlen) q[q_tail++] = sub;
                        }
                    }
                }
            }
        }

        if (has_off && has_len && jif_off > 0u && jif_len >= 16u &&
            jif_len <= DBL_EXIF_MAX_PREV_BYTES && n_cands < max_cands) {
            uint64_t f_off64 = (uint64_t)tiff_file_off + (uint64_t)jif_off;
            uint64_t f_end64 = f_off64 + (uint64_t)jif_len;
            if (f_off64 <= 0x7FFFFFFFULL && f_end64 <= 0x7FFFFFFFULL) {
                cands[n_cands].file_off = (uint32_t)f_off64;
                cands[n_cands].byte_len = jif_len;
                cands[n_cands].tbuf_off = jif_off;
                cands[n_cands].in_tbuf  = ((uint64_t)jif_off + (uint64_t)jif_len <= (uint64_t)tlen) ? 1u : 0u;
                n_cands++;
            }
        }

        uint32_t next_eo = ifd_off + 2u + ent_bytes;
        if ((tlen - next_eo) >= 4u && q_tail < 8) {
            uint32_t next_ifd = dbl_tiff_u32(tbuf, next_eo, is_le);
            if (next_ifd >= 8u && next_ifd < tlen) q[q_tail++] = next_ifd;
        }
    }
    return n_cands;
}

static inline uint32_t jdec_cur_file_off(const struct jdec *d) {
    return d->file_read_total - d->len + d->pos;
}

/* Open main JPEG while opportunistically probing any EXIF APP1 within the first 64 KB */
static int jdec_open_with_exif(struct jdec *d, struct dbl_fsys *fs, const char *path,
                               struct dbl_exif_cand *cands, int *out_ncands,
                               uint8_t **out_tbuf) {
    uint8_t *p = (uint8_t *)d;
    for (uint32_t i = 0u; i < sizeof(*d); i++) p[i] = 0u;
    *out_ncands = 0;
    *out_tbuf = (uint8_t *)0;

    d->fs = fs;
    uint32_t fh = 0u;
    if (fs->base.open(path, &fh, 1) != 0) return -1;
    d->fh = (int)fh;

    if (jdec_get_byte(d) != 0xFF || jdec_get_byte(d) != 0xD8) {
        fs->base.close(d->fh);
        return -2;
    }

    for (;;) {
        int c = jdec_get_byte(d);
        if (c < 0) {
            if (*out_tbuf) { zsd_munmap_anon(*out_tbuf, DBL_EXIF_WINDOW_BYTES); *out_tbuf = (uint8_t *)0; }
            fs->base.close(d->fh);
            return -3;
        }
        if (c != 0xFF) continue;
        while ((c = jdec_get_byte(d)) == 0xFF) {}
        if (c < 0) {
            if (*out_tbuf) { zsd_munmap_anon(*out_tbuf, DBL_EXIF_WINDOW_BYTES); *out_tbuf = (uint8_t *)0; }
            fs->base.close(d->fh);
            return -3;
        }

        if (c == 0xD9) {
            if (*out_tbuf) { zsd_munmap_anon(*out_tbuf, DBL_EXIF_WINDOW_BYTES); *out_tbuf = (uint8_t *)0; }
            fs->base.close(d->fh);
            return -4;
        }
        if (c == 0x01 || (c >= 0xD0 && c <= 0xD7)) continue;

        uint32_t marker_off = jdec_cur_file_off(d);
        int seg_len = jdec_get_be16(d);
        if (seg_len < 2) {
            if (*out_tbuf) { zsd_munmap_anon(*out_tbuf, DBL_EXIF_WINDOW_BYTES); *out_tbuf = (uint8_t *)0; }
            fs->base.close(d->fh);
            return -5;
        }
        int rem = seg_len - 2;

        if (c == 0xE1 && *out_ncands == 0 && marker_off < DBL_EXIF_WINDOW_BYTES && rem >= 14) {
            uint8_t sig[6];
            int ok_sig = 1;
            for (int i = 0; i < 6; i++) {
                int b = jdec_get_byte(d);
                if (b < 0) { ok_sig = 0; break; }
                sig[i] = (uint8_t)b;
            }
            if (!ok_sig) {
                if (*out_tbuf) { zsd_munmap_anon(*out_tbuf, DBL_EXIF_WINDOW_BYTES); *out_tbuf = (uint8_t *)0; }
                fs->base.close(d->fh);
                return -8;
            }
            rem -= 6;
            if (sig[0] == 'E' && sig[1] == 'x' && sig[2] == 'i' &&
                sig[3] == 'f' && sig[4] == 0u  && sig[5] == 0u) {
                uint32_t tiff_off = jdec_cur_file_off(d);
                if (tiff_off < DBL_EXIF_WINDOW_BYTES) {
                    uint32_t max_win = DBL_EXIF_WINDOW_BYTES - tiff_off;
                    uint32_t tcap = ((uint32_t)rem < max_win) ? (uint32_t)rem : max_win;
                    if (!*out_tbuf) *out_tbuf = (uint8_t *)zsd_mmap_anon(DBL_EXIF_WINDOW_BYTES);
                    if (*out_tbuf) {
                        uint32_t got = 0u;
                        while (got < tcap) {
                            if (d->pos >= d->len) {
                                if (jdec_refill(d) != 0) break;
                            }
                            uint32_t avail = d->len - d->pos;
                            uint32_t take = ((tcap - got) < avail) ? (tcap - got) : avail;
                            for (uint32_t k = 0u; k < take; k++) (*out_tbuf)[got + k] = d->buf[d->pos + k];
                            d->pos += take;
                            got += take;
                        }
                        rem -= (int)got;
                        if (got >= 8u) {
                            *out_ncands = dbl_parse_tiff_cands(*out_tbuf, got, tiff_off,
                                                               cands, DBL_EXIF_MAX_CANDS);
                        }
                        if (*out_ncands == 0) {
                            zsd_munmap_anon(*out_tbuf, DBL_EXIF_WINDOW_BYTES);
                            *out_tbuf = (uint8_t *)0;
                        }
                    }
                }
            }
            if (rem > 0 && jdec_skip(d, rem) != 0) {
                if (*out_tbuf) { zsd_munmap_anon(*out_tbuf, DBL_EXIF_WINDOW_BYTES); *out_tbuf = (uint8_t *)0; }
                fs->base.close(d->fh);
                return -8;
            }
        } else if (c == 0xDB) { /* DQT */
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
            (void)jdec_get_byte(d);
            d->height = (uint16_t)jdec_get_be16(d);
            d->width  = (uint16_t)jdec_get_be16(d);
            d->ncomp  = (uint8_t)jdec_get_byte(d);
            rem -= 6;
            if (d->ncomp != 3 || d->width == 0 || d->width > DBL_MAX_WIDTH || d->height == 0) {
                if (*out_tbuf) { zsd_munmap_anon(*out_tbuf, DBL_EXIF_WINDOW_BYTES); *out_tbuf = (uint8_t *)0; }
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
            if (d->hmax > 2 || d->vmax > 2) {
                if (*out_tbuf) { zsd_munmap_anon(*out_tbuf, DBL_EXIF_WINDOW_BYTES); *out_tbuf = (uint8_t *)0; }
                fs->base.close(d->fh);
                return -7;
            }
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
            return 0;
        } else {
            if (jdec_skip(d, rem) != 0) {
                if (*out_tbuf) { zsd_munmap_anon(*out_tbuf, DBL_EXIF_WINDOW_BYTES); *out_tbuf = (uint8_t *)0; }
                fs->base.close(d->fh);
                return -8;
            }
        }
    }
}

/* Strict read-only preflight check on an embedded APP1 preview JPEG buffer */
static int dbl_verify_embedded_jpeg(const uint8_t *emb, uint32_t len,
                                    int dst_w, int dst_h, uint32_t *out_eff_len) {
    if (!emb || len < 32u || dst_w <= 0 || dst_h <= 0) return -1;
    if (emb[0] != 0xFFu || emb[1] != 0xD8u) return -2;

    uint32_t eff = len;
    uint32_t trimmed = 0u;
    while (eff > 16u && trimmed < 16u && emb[eff - 1u] == 0x00u) {
        eff--;
        trimmed++;
    }
    if (eff < 32u || emb[eff - 2u] != 0xFFu || emb[eff - 1u] != 0xD9u) return -3;

    uint32_t pos = 2u;
    int saw_sof0 = 0, saw_sos = 0;
    uint32_t qt_mask = 0u, dc_mask = 0u, ac_mask = 0u;
    uint8_t comp_id[3] = {0u, 0u, 0u};
    uint8_t comp_tq[3] = {0u, 0u, 0u};

    while (pos < eff - 2u) {
        if (emb[pos] != 0xFFu) return -4;
        while (pos < eff && emb[pos] == 0xFFu) pos++;
        if (pos >= eff) return -4;
        uint8_t c = emb[pos++];
        if (c == 0xD9u) return -5;
        if (c == 0x01u || (c >= 0xD0u && c <= 0xD7u)) continue;
        if (eff - pos < 2u) return -6;
        uint32_t seg_len = ((uint32_t)emb[pos] << 8) | (uint32_t)emb[pos + 1u];
        pos += 2u;
        if (seg_len < 2u || (eff - pos) < (seg_len - 2u)) return -6;
        uint32_t rem = seg_len - 2u;
        const uint8_t *sp = emb + pos;

        if (c >= 0xC1u && c <= 0xCFu && c != 0xC4u) {
            return -7; /* Reject SOF2 progressive / lossless / arithmetic */
        } else if (c == 0xC0u) {
            if (rem < 15u || sp[0] != 8u) return -8;
            uint32_t eh = ((uint32_t)sp[1] << 8) | (uint32_t)sp[2];
            uint32_t ew = ((uint32_t)sp[3] << 8) | (uint32_t)sp[4];
            uint8_t ncomp = sp[5];
            if (ncomp != 3u || ew < (uint32_t)dst_w || eh < (uint32_t)dst_h ||
                ew > DBL_MAX_WIDTH || eh > DBL_MAX_WIDTH) {
                return -8;
            }
            for (int i = 0; i < 3; i++) {
                comp_id[i] = sp[6 + i * 3];
                uint8_t hv = sp[7 + i * 3];
                uint8_t h = (uint8_t)((hv >> 4) & 0x0Fu);
                uint8_t v = (uint8_t)(hv & 0x0Fu);
                uint8_t tq = sp[8 + i * 3];
                if (h < 1u || h > 2u || v < 1u || v > 2u || tq > 3u) return -8;
                comp_tq[i] = tq;
            }
            saw_sof0 = 1;
        } else if (c == 0xDBu) {
            uint32_t qpos = 0u;
            while (qpos < rem) {
                uint8_t pq = sp[qpos++];
                uint32_t prec = (uint32_t)((pq >> 4) & 0x0Fu);
                uint32_t tq = (uint32_t)(pq & 0x0Fu);
                uint32_t need = prec ? 128u : 64u;
                if (prec > 1u || tq > 3u || (rem - qpos) < need) return -9;
                uint32_t q0 = prec ? (((uint32_t)sp[qpos] << 8) | (uint32_t)sp[qpos + 1u])
                                   : (uint32_t)sp[qpos];
                if (q0 == 0u) return -9;
                qt_mask |= (1u << tq);
                qpos += need;
            }
        } else if (c == 0xC4u) {
            uint32_t hpos = 0u;
            while (hpos < rem) {
                if ((rem - hpos) < 17u) return -10;
                uint8_t tc = sp[hpos++];
                uint32_t cls = (uint32_t)((tc >> 4) & 0x0Fu);
                uint32_t idx = (uint32_t)(tc & 0x0Fu);
                if (cls > 1u || idx > 3u) return -10;
                uint32_t sum = 0u;
                int code = 0;
                for (uint32_t l = 0u; l < 16u; l++) {
                    uint32_t cnt = sp[hpos + l];
                    sum += cnt;
                    code = (code << 1) + (int)cnt;
                    if (code > (2 << l)) return -10;
                }
                hpos += 16u;
                if (sum > 256u || (rem - hpos) < sum) return -10;
                hpos += sum;
                if (cls) ac_mask |= (1u << idx);
                else     dc_mask |= (1u << idx);
            }
        } else if (c == 0xDAu) {
            if (!saw_sof0 || rem < 10u || sp[0] != 3u) return -11;
            uint32_t matched = 0u;
            for (int i = 0; i < 3; i++) {
                uint8_t cs = sp[1 + i * 2];
                uint8_t tdta = sp[2 + i * 2];
                uint32_t td = (uint32_t)((tdta >> 4) & 0x0Fu);
                uint32_t ta = (uint32_t)(tdta & 0x0Fu);
                if (td > 3u || ta > 3u) return -11;
                if (!(dc_mask & (1u << td)) || !(ac_mask & (1u << ta))) return -11;
                for (int k = 0; k < 3; k++) {
                    if (comp_id[k] == cs) matched |= (1u << k);
                }
            }
            for (int k = 0; k < 3; k++) {
                if (!(qt_mask & (1u << comp_tq[k]))) return -11;
            }
            if (matched != 7u) return -11;
            pos += rem;
            saw_sos = 1;
            break;
        }
        pos += rem;
    }

    if (!saw_sof0 || !saw_sos || pos >= eff - 2u) return -12;
    *out_eff_len = eff;
    return 0;
}

static int jdec_open_mem(struct jdec *d, const uint8_t *data, uint32_t size) {
    uint8_t *p = (uint8_t *)d;
    for (uint32_t i = 0u; i < sizeof(*d); i++) p[i] = 0u;
    d->mem_data = data;
    d->mem_size = size;

    if (jdec_get_byte(d) != 0xFF || jdec_get_byte(d) != 0xD8) return -2;
    for (;;) {
        int c = jdec_get_byte(d);
        if (c < 0) return -3;
        if (c != 0xFF) continue;
        while ((c = jdec_get_byte(d)) == 0xFF) {}
        if (c < 0 || c == 0xD9) return -4;
        if (c == 0x01 || (c >= 0xD0 && c <= 0xD7)) continue;

        int seg_len = jdec_get_be16(d);
        if (seg_len < 2) return -5;
        int rem = seg_len - 2;

        if (c == 0xDB) {
            while (rem > 0) {
                int pq = jdec_get_byte(d); rem--;
                int prec = (pq >> 4) & 0x0F;
                int tq = pq & 0x03;
                for (int i = 0; i < 64; i++) {
                    if (prec) { d->qt[tq][i] = (uint16_t)jdec_get_be16(d); rem -= 2; }
                    else      { d->qt[tq][i] = (uint16_t)jdec_get_byte(d); rem -= 1; }
                }
            }
        } else if (c == 0xC0) {
            (void)jdec_get_byte(d);
            d->height = (uint16_t)jdec_get_be16(d);
            d->width  = (uint16_t)jdec_get_be16(d);
            d->ncomp  = (uint8_t)jdec_get_byte(d);
            rem -= 6;
            if (d->ncomp != 3 || d->width == 0 || d->width > DBL_MAX_WIDTH || d->height == 0) return -6;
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
            if (d->hmax > 2 || d->vmax > 2) return -7;
            d->mcu_w = (uint16_t)(d->hmax * 8u);
            d->mcu_h = (uint16_t)(d->vmax * 8u);
            d->mcus_x = (uint16_t)((d->width + d->mcu_w - 1u) / d->mcu_w);
            d->mcus_y = (uint16_t)((d->height + d->mcu_h - 1u) / d->mcu_h);
            if (rem > 0) (void)jdec_skip(d, rem);
        } else if (c == 0xC4) {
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
        } else if (c == 0xDD) {
            d->restart_interval = (uint16_t)jdec_get_be16(d);
            d->mcus_until_rst = d->restart_interval;
            rem -= 2;
            if (rem > 0) (void)jdec_skip(d, rem);
        } else if (c == 0xDA) {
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
            return 0;
        } else {
            if (jdec_skip(d, rem) != 0) return -8;
        }
    }
}

static void dbl_build_ac_skip(struct dbl_dc_tmp *tmp) {
    for (int t = 0; t < 4; t++) {
        const struct jdec_huff *ht = &tmp->d.ac_ht[t];
        uint16_t *dst = tmp->ac_skip[t];
        if (!ht->valid) {
            for (int i = 0; i < 256; i++) dst[i] = 0u;
            continue;
        }
        for (int i = 0; i < 256; i++) {
            uint8_t fl = ht->fast_len[i];
            uint8_t sym = ht->fast_sym[i];
            uint8_t run = (uint8_t)((sym >> 4) & 0x0Fu);
            uint8_t sz  = (uint8_t)(sym & 0x0Fu);
            if (fl > 0u && sz > 0u && (uint32_t)(fl + sz) <= 8u) {
                dst[i] = (uint16_t)(((uint16_t)(run + 1u) << 8) | (uint16_t)(fl + sz));
            } else {
                dst[i] = 0u;
            }
        }
    }
    tmp->d.ac_skip = (const uint16_t (*)[256])tmp->ac_skip;
}

DBL_OPT_O2
static int dbl_decode_dc_core(struct dbl_dc_tmp *tmp,
                              uint32_t *dst_px, int dst_w, int dst_h,
                              uint32_t stride_px, uint8_t alpha, int is_embedded) {
    struct jdec *d = &tmp->d;
    int h0 = d->comp[0].h, v0 = d->comp[0].v;
    int h1 = d->comp[1].h, v1 = d->comp[1].v;
    int h2 = d->comp[2].h, v2 = d->comp[2].v;
    int dc_w = (int)d->mcus_x * h0;
    int dc_h = (int)d->mcus_y * v0;
    if (dc_w <= 0 || dc_h <= 0) return -3;

    if (is_embedded) {
        if (h0 == (int)d->hmax) {
            int vw = ((int)d->width + 7) >> 3;
            if (vw > 0 && vw < dc_w) dc_w = vw;
        }
        if (v0 == (int)d->vmax) {
            int vh = ((int)d->height + 7) >> 3;
            if (vh > 0 && vh < dc_h) dc_h = vh;
        }
    }

    dbl_build_ac_skip(tmp);

    /* Hoist horizontal (sx0, sx1, frac) stepping out of my x dy loop (1 division vs dst_h*dst_w!) */
    int use_xlut = (dst_w > 0 && dst_w <= 1024);
    uint32_t x_step_num = (uint32_t)dc_w * 256u;
    uint32_t x_den = (dst_w > 0) ? (uint32_t)dst_w : 1u;
    uint32_t x_qstep = x_step_num / x_den;
    uint32_t x_rstep = x_step_num % x_den;
    if (use_xlut) {
        uint32_t fx = 0u, rem = 0u;
        for (int dx = 0; dx < dst_w; dx++) {
            int sx0 = (int)(fx >> 8);
            int frac = (int)(fx & 255u);
            if (sx0 >= dc_w) sx0 = dc_w - 1;
            int sx1 = (sx0 + 1 < dc_w) ? (sx0 + 1) : sx0;
            if (sx0 >= 1024) sx0 = 1023;
            if (sx1 >= 1024) sx1 = 1023;
            tmp->x_lut[dx] = (uint32_t)sx0 | ((uint32_t)sx1 << 10) | ((uint32_t)frac << 20);
            fx += x_qstep;
            rem += x_rstep;
            if (rem >= x_den) { fx += 1u; rem -= x_den; }
        }
    }

    int sh_x = (h0 > h1) ? 1 : 0;
    int sh_y = (v0 > v1) ? 1 : 0;
    uint32_t a32 = (uint32_t)alpha;
    int next_dy = 0;
    int target_sy = (dst_h > 0) ? 0 : dc_h;

    for (uint16_t my = 0; my < d->mcus_y; my++) {
        int src_y0 = (int)my * v0;
        int src_y1 = src_y0 + v0;
        int need_row = (next_dy < dst_h) && (src_y1 > target_sy);

        for (uint16_t mx = 0; mx < d->mcus_x; mx++) {
            if (d->restart_interval) {
                if (d->mcus_until_rst == 0) {
                    if (!d->rst_seen) {
                        for (;;) {
                            int b = jdec_get_byte(d);
                            if (b < 0) { d->pad_bytes += 8u; break; }
                            if (b == 0xFF) {
                                int n = jdec_get_byte(d);
                                while (n == 0xFF) n = jdec_get_byte(d);
                                if (n < 0 || n == 0xD9) { d->pad_bytes += 8u; break; }
                                if (n >= 0xD0 && n <= 0xD7) break;
                            }
                        }
                    } else if (d->pad_bytes <= 4u) {
                        d->pad_bytes = 0u;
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

            if (need_row) {
                for (int vy = 0; vy < v0; vy++) {
                    for (int hx = 0; hx < h0; hx++) {
                        int32_t dc_deq = jdec_decode_block_dc_only(d, &d->comp[0]);
                        int x = (int)mx * h0 + hx;
                        if (x < 1024) tmp->row_y[vy][x] = dbl_clamp8((dc_deq >> 3) + 128);
                    }
                }
                for (int vy = 0; vy < v1; vy++) {
                    for (int hx = 0; hx < h1; hx++) {
                        int32_t dc_deq = jdec_decode_block_dc_only(d, &d->comp[1]);
                        int x = (int)mx * h1 + hx;
                        if (x < 1024) tmp->row_cb[vy][x] = dbl_clamp8((dc_deq >> 3) + 128);
                    }
                }
                for (int vy = 0; vy < v2; vy++) {
                    for (int hx = 0; hx < h2; hx++) {
                        int32_t dc_deq = jdec_decode_block_dc_only(d, &d->comp[2]);
                        int x = (int)mx * h2 + hx;
                        if (x < 1024) tmp->row_cr[vy][x] = dbl_clamp8((dc_deq >> 3) + 128);
                    }
                }
            } else {
                for (int vy = 0; vy < v0; vy++) {
                    for (int hx = 0; hx < h0; hx++) (void)jdec_decode_block_dc_only(d, &d->comp[0]);
                }
                for (int vy = 0; vy < v1; vy++) {
                    for (int hx = 0; hx < h1; hx++) (void)jdec_decode_block_dc_only(d, &d->comp[1]);
                }
                for (int vy = 0; vy < v2; vy++) {
                    for (int hx = 0; hx < h2; hx++) (void)jdec_decode_block_dc_only(d, &d->comp[2]);
                }
            }
        }

        if (!need_row) continue;

        while (next_dy < dst_h) {
            int sy = target_sy;
            if (sy >= src_y1) break;
            int ry = sy - src_y0;
            if (ry < 0) ry = 0;
            if (ry >= v0) ry = v0 - 1;
            int cry = ry >> sh_y;
            const uint8_t *ry_p  = tmp->row_y[ry];
            const uint8_t *rcb_p = tmp->row_cb[cry];
            const uint8_t *rcr_p = tmp->row_cr[cry];
            uint32_t *out_row = dst_px + (uint32_t)next_dy * stride_px;

            if (use_xlut) {
                for (int dx = 0; dx < dst_w; dx++) {
                    uint32_t xl = tmp->x_lut[dx];
                    int sx0  = (int)(xl & 1023u);
                    int sx1  = (int)((xl >> 10) & 1023u);
                    int frac = (int)(xl >> 20);
                    int y0 = (int)ry_p[sx0], y1 = (int)ry_p[sx1];
                    int Y  = ((y0 << 8) + (y1 - y0) * frac + 128) >> 8;
                    int c0 = sx0 >> sh_x, c1 = sx1 >> sh_x;
                    int cb0 = (int)rcb_p[c0], cb1 = (int)rcb_p[c1];
                    int cr0 = (int)rcr_p[c0], cr1 = (int)rcr_p[c1];
                    int Cb = (((cb0 << 8) + (cb1 - cb0) * frac + 128) >> 8) - 128;
                    int Cr = (((cr0 << 8) + (cr1 - cr0) * frac + 128) >> 8) - 128;
                    int R = Y + ((91881 * Cr + 32768) >> 16);
                    int G = Y - ((22554 * Cb + 46802 * Cr + 32768) >> 16);
                    int B = Y + ((116130 * Cb + 32768) >> 16);
                    uint32_t r8 = dbl_clamp8(R);
                    uint32_t g8 = dbl_clamp8(G);
                    uint32_t b8 = dbl_clamp8(B);
                    out_row[dx] = a32 | (b8 << 8) | (g8 << 16) | (r8 << 24);
                }
            } else {
                uint32_t fx = 0u, rem = 0u;
                for (int dx = 0; dx < dst_w; dx++) {
                    int sx0 = (int)(fx >> 8);
                    int frac = (int)(fx & 255u);
                    if (sx0 >= dc_w) sx0 = dc_w - 1;
                    int sx1 = (sx0 + 1 < dc_w) ? (sx0 + 1) : sx0;
                    if (sx0 >= 1024) sx0 = 1023;
                    if (sx1 >= 1024) sx1 = 1023;
                    int y0 = (int)ry_p[sx0], y1 = (int)ry_p[sx1];
                    int Y  = ((y0 << 8) + (y1 - y0) * frac + 128) >> 8;
                    int c0 = sx0 >> sh_x, c1 = sx1 >> sh_x;
                    int cb0 = (int)rcb_p[c0], cb1 = (int)rcb_p[c1];
                    int cr0 = (int)rcr_p[c0], cr1 = (int)rcr_p[c1];
                    int Cb = (((cb0 << 8) + (cb1 - cb0) * frac + 128) >> 8) - 128;
                    int Cr = (((cr0 << 8) + (cr1 - cr0) * frac + 128) >> 8) - 128;
                    int R = Y + ((91881 * Cr + 32768) >> 16);
                    int G = Y - ((22554 * Cb + 46802 * Cr + 32768) >> 16);
                    int B = Y + ((116130 * Cb + 32768) >> 16);
                    uint32_t r8 = dbl_clamp8(R);
                    uint32_t g8 = dbl_clamp8(G);
                    uint32_t b8 = dbl_clamp8(B);
                    out_row[dx] = a32 | (b8 << 8) | (g8 << 16) | (r8 << 24);
                    fx += x_qstep;
                    rem += x_rstep;
                    if (rem >= x_den) { fx += 1u; rem -= x_den; }
                }
            }
            next_dy++;
            if (next_dy < dst_h) {
                target_sy = (next_dy * dc_h) / dst_h;
            }
        }
    }

    if (is_embedded && (d->err || d->pad_bytes > 4u || next_dy < dst_h)) {
        return -10;
    }
    return 0;
}

static int dbl_read_substream_exact(struct dbl_fsys *fs, const char *path,
                                    uint32_t start_off, uint32_t sub_len,
                                    uint8_t *skip_scratch, uint32_t skip_cap,
                                    uint8_t *out_buf) {
    uint32_t fh = 0u;
    if (fs->base.open(path, &fh, 1) != 0) return -1;
    uint32_t rem_skip = start_off;
    while (rem_skip > 0u) {
        uint32_t chunk = (rem_skip < skip_cap) ? rem_skip : skip_cap;
        int n = fs->base.read((int)fh, skip_scratch, (int32_t)chunk);
        if (n <= 0) {
            fs->base.close((int)fh);
            return -2;
        }
        rem_skip -= (uint32_t)n;
    }
    uint32_t got = 0u;
    while (got < sub_len) {
        uint32_t want = sub_len - got;
        if (want > 65536u) want = 65536u;
        int n = fs->base.read((int)fh, out_buf + got, (int32_t)want);
        if (n <= 0) {
            fs->base.close((int)fh);
            return -3; /* off + len > file_size! */
        }
        got += (uint32_t)n;
    }
    fs->base.close((int)fh);
    return 0;
}

DBL_OPT_O2
static int dbl_decode_dc_rgba(struct dbl_fsys *fs, const char *path,
                              uint32_t *dst_px, int dst_w, int dst_h,
                              uint32_t stride_px, uint8_t alpha) {
    struct dbl_dc_tmp *tmp = (struct dbl_dc_tmp *)zsd_mmap_anon((uint32_t)sizeof(struct dbl_dc_tmp));
    if (!tmp) return -1;
    struct jdec *d = &tmp->d;

    struct dbl_exif_cand cands[DBL_EXIF_MAX_CANDS];
    int ncands = 0;
    uint8_t *tbuf = (uint8_t *)0;
    if (jdec_open_with_exif(d, fs, path, cands, &ncands, &tbuf) != 0) {
        if (tbuf) zsd_munmap_anon(tbuf, DBL_EXIF_WINDOW_BYTES);
        zsd_munmap_anon(tmp, (uint32_t)sizeof(struct dbl_dc_tmp));
        return -2;
    }

    int main_dc_w = (int)d->mcus_x * (int)d->comp[0].h;
    int main_dc_h = (int)d->mcus_y * (int)d->comp[0].v;
    if (main_dc_w <= 0 || main_dc_h <= 0) {
        if (tbuf) zsd_munmap_anon(tbuf, DBL_EXIF_WINDOW_BYTES);
        jdec_close(d);
        zsd_munmap_anon(tmp, (uint32_t)sizeof(struct dbl_dc_tmp));
        return -3;
    }

    /* Sony EXIF APP1 embedded preview JPEG fast path for huge full-res JPEGs */
    int main_reopen_needed = 0;
    if (ncands > 0 && dst_w > 0 && dst_h > 0 &&
        main_dc_w > dst_w * 2 && main_dc_h > dst_h * 2) {
        for (int ci = 0; ci < ncands; ci++) {
            const struct dbl_exif_cand *c = &cands[ci];
            uint32_t eff_len = 0u;
            if (c->in_tbuf && tbuf) {
                const uint8_t *emb = tbuf + c->tbuf_off;
                if (dbl_verify_embedded_jpeg(emb, c->byte_len, dst_w, dst_h, &eff_len) == 0) {
                    jdec_close(d);
                    main_reopen_needed = 1;
                    if (jdec_open_mem(d, emb, eff_len) == 0 &&
                        dbl_decode_dc_core(tmp, dst_px, dst_w, dst_h, stride_px, alpha, 1) == 0) {
                        zsd_munmap_anon(tbuf, DBL_EXIF_WINDOW_BYTES);
                        zsd_munmap_anon(tmp, (uint32_t)sizeof(struct dbl_dc_tmp));
                        return 0;
                    }
                }
            } else {
                uint8_t *emb = (uint8_t *)zsd_mmap_anon(c->byte_len);
                if (emb) {
                    int rrc = dbl_read_substream_exact(fs, path, c->file_off, c->byte_len,
                                                       tmp->row_y[0], 2048u, emb);
                    if (rrc == -1 && !main_reopen_needed) {
                        /* Single-handle fsys fallback: close main handle first and retry */
                        jdec_close(d);
                        main_reopen_needed = 1;
                        rrc = dbl_read_substream_exact(fs, path, c->file_off, c->byte_len,
                                                       tmp->row_y[0], 2048u, emb);
                    }
                    if (rrc == 0 &&
                        dbl_verify_embedded_jpeg(emb, c->byte_len, dst_w, dst_h, &eff_len) == 0) {
                        jdec_close(d);
                        main_reopen_needed = 1;
                        if (jdec_open_mem(d, emb, eff_len) == 0 &&
                            dbl_decode_dc_core(tmp, dst_px, dst_w, dst_h, stride_px, alpha, 1) == 0) {
                            zsd_munmap_anon(emb, c->byte_len);
                            if (tbuf) zsd_munmap_anon(tbuf, DBL_EXIF_WINDOW_BYTES);
                            zsd_munmap_anon(tmp, (uint32_t)sizeof(struct dbl_dc_tmp));
                            return 0;
                        }
                    }
                    zsd_munmap_anon(emb, c->byte_len);
                }
            }
        }
    }

    if (tbuf) {
        zsd_munmap_anon(tbuf, DBL_EXIF_WINDOW_BYTES);
        tbuf = (uint8_t *)0;
    }

    if (main_reopen_needed) {
        if (jdec_open(d, fs, path) != 0) {
            zsd_munmap_anon(tmp, (uint32_t)sizeof(struct dbl_dc_tmp));
            return -2;
        }
    }

    int rc = dbl_decode_dc_core(tmp, dst_px, dst_w, dst_h, stride_px, alpha, 0);
    jdec_close(d);
    zsd_munmap_anon(tmp, (uint32_t)sizeof(struct dbl_dc_tmp));
    return rc;
}

#endif /* DBL_JPEG_H */
