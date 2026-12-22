/*
 * CineA7C v3 — 4-Axis Extended Color Math on 2048-byte zvc_fl4 LUT packets
 *
 * Pure C, freestanding: zero libc, zero float, ARMv7 Thumb-2 friendly.
 * Header-only (static inline) so it can be included by the future 10-axis
 * kernel driver / user-space layer without adding link-time symbols.
 *
 * Packet layout (exact parity with zvc_bundle_build_pkt() in zvc_sd.h):
 *   pkt[0..3]     uint32_t slot_idx            (untouched)
 *   pkt[4..7]     uint32_t has_grid            (0 or 1)
 *   pkt[8..25]    int16_t  mat3x3[9]           Q10, 1024 = 1.0, row-major
 *                                              row 0 = R (mat[0..2])
 *                                              row 1 = G (mat[3..5])
 *                                              row 2 = B (mat[6..8])
 *   pkt[26..41]   int16_t  coef8[8]            (untouched)
 *   pkt[42..43]   zero padding                 (untouched)
 *   pkt[44..427]  uint32_t gamma96[96]         (untouched; 44..427 in builder)
 *   pkt[428..2047] uint32_t grid405[405]       5 x 9 x 9 YCbCr residual table,
 *                                              index = yi * 81 + cbi * 9 + cri
 *                                              word = (dcr << 16) | (dcb << 8) | dy
 *                                              each lane is signed 7-bit
 *
 * Extended axes applied by cine_lut_apply_ext_pkt():
 *   wb_ba    -5..+5  Blue <-> Amber   (scales matrix rows: R & B)
 *   wb_gm    -5..+5  Green <-> Magenta (scales matrix row: G)
 *   split_sh -5..+5  Shadow split tone (YCbCr residual grid, luma slices 0/1)
 *   split_hi -5..+5  Highlight split tone (YCbCr residual grid, luma slices 3/4)
 */
#ifndef CINE_LUT_EXT_H
#define CINE_LUT_EXT_H

#include <stdint.h>

#define CINE_LUT_EXT_OFF_HAS_GRID  4u
#define CINE_LUT_EXT_OFF_MAT       8u
#define CINE_LUT_EXT_OFF_COEF      26u
#define CINE_LUT_EXT_OFF_GAMMA     44u
#define CINE_LUT_EXT_OFF_GRID      428u
#define CINE_LUT_EXT_GRID_CELLS    81
#define CINE_LUT_EXT_GRID_SLICES   5

/* ---- Little-endian scalar helpers (no unaligned casts, no strict-aliasing issues) ---- */

static inline uint32_t cine_lut_ext_rd32(const uint8_t *p) {
    return (uint32_t)p[0] |
           ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) |
           ((uint32_t)p[3] << 24);
}

static inline void cine_lut_ext_wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
    p[2] = (uint8_t)((v >> 16) & 0xFFu);
    p[3] = (uint8_t)((v >> 24) & 0xFFu);
}

static inline int32_t cine_lut_ext_rd16s(const uint8_t *p) {
    uint32_t u = (uint32_t)p[0] | ((uint32_t)p[1] << 8);
    return (u & 0x8000u) ? (int32_t)(u | 0xFFFF0000u) : (int32_t)u;
}

static inline void cine_lut_ext_wr16s(uint8_t *p, int32_t v) {
    uint32_t u = (uint32_t)v & 0xFFFFu;
    p[0] = (uint8_t)(u & 0xFFu);
    p[1] = (uint8_t)((u >> 8) & 0xFFu);
}

static inline int cine_lut_ext_clamp_i(int v, int lo, int hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

/* Sign-extend a 7-bit packed residual lane (bit 6 is the sign bit). */
static inline int cine_lut_ext_sext7(int v) {
    v &= 0x7F;
    return (v & 0x40) ? (v | ~0x7F) : v;
}

/*
 * Apply the 4 extended axes (WB Blue<->Amber, WB Green<->Magenta,
 * Shadow/Highlight Split Toning) in-place to one 2048-byte zvc_fl4 packet.
 *
 * When all 4 axes are zero the packet is left byte-for-byte untouched.
 */
static inline void cine_lut_apply_ext_pkt(uint8_t *pkt,
                                          int wb_ba, int wb_gm,
                                          int split_sh, int split_hi)
{
    if (!pkt) return;
    if (wb_ba == 0 && wb_gm == 0 && split_sh == 0 && split_hi == 0) return;

    /* Hardware range guards (-5..+5) */
    wb_ba    = cine_lut_ext_clamp_i(wb_ba, -5, 5);
    wb_gm    = cine_lut_ext_clamp_i(wb_gm, -5, 5);
    split_sh = cine_lut_ext_clamp_i(split_sh, -5, 5);
    split_hi = cine_lut_ext_clamp_i(split_hi, -5, 5);

    /* ---- 1. WB Blue <-> Amber + Green <-> Magenta on mat3x3 (Q10) ---- */
    if (wb_ba != 0 || wb_gm != 0) {
        int32_t r_scale = 1024 + wb_ba * 26; /* Amber boosts Red, Blue cuts Red */
        int32_t g_scale = 1024 - wb_gm * 22; /* Green boosts Green, Magenta cuts Green */
        int32_t b_scale = 1024 - wb_ba * 26; /* Blue boosts Blue, Amber cuts Blue */
        int32_t scale[3];
        scale[0] = r_scale;
        scale[1] = g_scale;
        scale[2] = b_scale;

        for (int row = 0; row < 3; row++) {
            int32_t sc = scale[row];
            for (int col = 0; col < 3; col++) {
                uint32_t off = CINE_LUT_EXT_OFF_MAT + (uint32_t)(row * 3 + col) * 2u;
                int32_t m = cine_lut_ext_rd16s(pkt + off);
                int32_t v = (m * sc + 512) >> 10; /* rounded Q10 rescale */
                if (v < -2048) v = -2048;
                if (v > 2047) v = 2047;
                cine_lut_ext_wr16s(pkt + off, v);
            }
        }
    }

    /* ---- 2. Split Toning (Shadow / Highlight) on grid405 YCbCr residuals ---- */
    if (split_sh != 0 || split_hi != 0) {
        /* A residual grid is now active even if the source LUT had none. */
        cine_lut_ext_wr32(pkt + CINE_LUT_EXT_OFF_HAS_GRID, 1u);

        static const uint8_t kSplitWs[5] = { 4u, 2u, 0u, 0u, 0u };
        static const uint8_t kSplitWh[5] = { 0u, 0u, 0u, 2u, 4u };

        for (int yi = 0; yi < CINE_LUT_EXT_GRID_SLICES; yi++) {
            int ws = (int)kSplitWs[yi];
            int wh = (int)kSplitWh[yi];
            int tone = split_sh * ws + split_hi * wh; /* + = Warm/Amber, - = Cool/Cyan */
            int delta_cr = tone;
            int delta_cb = -tone;

            for (int cell = 0; cell < CINE_LUT_EXT_GRID_CELLS; cell++) {
                uint32_t idx = (uint32_t)(yi * CINE_LUT_EXT_GRID_CELLS + cell);
                uint32_t off = CINE_LUT_EXT_OFF_GRID + idx * 4u;
                uint32_t w = cine_lut_ext_rd32(pkt + off);
                int dy  = cine_lut_ext_sext7((int)(w & 0x7Fu));
                int dcb = cine_lut_ext_sext7((int)((w >> 8) & 0x7Fu));
                int dcr = cine_lut_ext_sext7((int)((w >> 16) & 0x7Fu));

                dcb += delta_cb;
                dcr += delta_cr;

                dy  = cine_lut_ext_clamp_i(dy, -63, 63);
                dcb = cine_lut_ext_clamp_i(dcb, -63, 63);
                dcr = cine_lut_ext_clamp_i(dcr, -63, 63);

                uint32_t packed = ((uint32_t)(dcr & 0x7F) << 16) |
                                  ((uint32_t)(dcb & 0x7F) << 8) |
                                  ((uint32_t)(dy & 0x7F));
                cine_lut_ext_wr32(pkt + off, packed);
            }
        }
    }
}

#endif /* CINE_LUT_EXT_H */
