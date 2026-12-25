from __future__ import annotations

import ctypes
import glob
import math
import os
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FW_INC_DIR = REPO_ROOT / "firmware_src" / "include"
FW_SRC_DIR = REPO_ROOT / "firmware_src" / "src"
SAMPLE_IMAGES = [
    REPO_ROOT / "docs" / "images" / "sample_double_exposure_v2.jpg",
    REPO_ROOT / "docs" / "images" / "sample_lut_jpeg_1.jpg",
    REPO_ROOT / "docs" / "images" / "sample_lut_jpeg_2.jpg",
]


def _find_host_cc() -> str:
    for cand in ("clang", "cc", "gcc"):
        found = shutil.which(cand)
        if found:
            return found
    raise RuntimeError("No C compiler (clang/cc/gcc) found on PATH")


def _shared_ext() -> str:
    return ".dylib" if sys.platform == "darwin" else ".so"


def _git_show_stock(rel_path: str) -> str:
    for rev in ("b3fcd71", "main", "HEAD~1"):
        r = subprocess.run(
            ["git", "show", f"{rev}:{rel_path}"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if r.returncode == 0 and r.stdout:
            return r.stdout
    raise RuntimeError(f"Unable to load stock baseline {rel_path} from git")


def _patch_stock_zvc_sd_for_host(src: str) -> str:
    start_marker = "static long zsd_sc1("
    end_marker = "static void zsd_zero("
    i0 = src.find(start_marker)
    i1 = src.find(end_marker)
    if i0 < 0 or i1 < 0 or i1 <= i0:
        raise RuntimeError("Unexpected zvc_sd.h syscall section layout in stock baseline")
    return (
        src[:i0]
        + "#ifndef ZSD_CUSTOM_SYSCALLS\n"
        + src[i0:i1]
        + "#endif /* ZSD_CUSTOM_SYSCALLS */\n\n"
        + src[i1:]
    )


C_JPEG_HARNESS = r"""
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define ZSD_CUSTOM_SYSCALLS 1

static uint64_t g_mmap_calls = 0;
static uint64_t g_munmap_calls = 0;
static uint64_t g_live_mmap_bytes = 0;
static uint64_t g_peak_mmap_bytes = 0;

static long zsd_sc1(long n, long a) { (void)n; (void)a; return -1; }
static long zsd_sc3(long n, long a, long b, long c) { (void)n; (void)a; (void)b; (void)c; return -1; }
static long zsd_sc5(long n, long a, long b, long c, long d, long e) {
    (void)n; (void)a; (void)b; (void)c; (void)d; (void)e; return -1;
}

static void *zsd_mmap_anon(uint32_t bytes) {
    if (!bytes) return NULL;
    void *p = calloc(1, bytes);
    if (p) {
        g_mmap_calls++;
        g_live_mmap_bytes += bytes;
        if (g_live_mmap_bytes > g_peak_mmap_bytes) g_peak_mmap_bytes = g_live_mmap_bytes;
    }
    return p;
}

static void zsd_munmap_anon(void *ptr, uint32_t bytes) {
    if (!ptr || !bytes) return;
    g_munmap_calls++;
    if (g_live_mmap_bytes >= bytes) g_live_mmap_bytes -= bytes;
    else g_live_mmap_bytes = 0;
    free(ptr);
}

#include "dbl_jpeg.h"

struct mem_file_slot {
    int            in_use;
    const uint8_t *data;
    uint32_t       size;
    uint32_t       pos;
};

static const uint8_t *g_cur_data = NULL;
static uint32_t       g_cur_size = 0;
static struct mem_file_slot g_slots[8];
static uint64_t       g_fs_opens = 0;
static uint64_t       g_fs_closes = 0;
static uint64_t       g_fs_read_calls = 0;
static uint64_t       g_fs_read_bytes = 0;
static int            g_single_handle_mode = 0;
static uint32_t       g_max_read_chunk = 0xFFFFFFFFu;

static uint32_t mock_get_mounts(void) { return 1u; }

static int mock_open(const char *path, uint32_t *out_handle, int flags) {
    (void)path;
    if (flags != 1 || !g_cur_data) return -1;
    if (g_single_handle_mode) {
        for (int i = 1; i < 8; i++) {
            if (g_slots[i].in_use) return -16; /* EBUSY single-handle simulation */
        }
    }
    for (int i = 1; i < 8; i++) {
        if (!g_slots[i].in_use) {
            g_slots[i].in_use = 1;
            g_slots[i].data = g_cur_data;
            g_slots[i].size = g_cur_size;
            g_slots[i].pos = 0u;
            *out_handle = (uint32_t)i;
            g_fs_opens++;
            return 0;
        }
    }
    return -24;
}

static int mock_read(int handle, void *buf, int32_t len) {
    if (handle <= 0 || handle >= 8 || !g_slots[handle].in_use || len <= 0) return -1;
    g_fs_read_calls++;
    struct mem_file_slot *s = &g_slots[handle];
    if (s->pos >= s->size) return 0;
    uint32_t rem = s->size - s->pos;
    uint32_t take = ((uint32_t)len < rem) ? (uint32_t)len : rem;
    if (take > g_max_read_chunk) take = g_max_read_chunk;
    memcpy(buf, s->data + s->pos, take);
    s->pos += take;
    g_fs_read_bytes += take;
    return (int)take;
}

static int mock_close(int handle) {
    if (handle <= 0 || handle >= 8 || !g_slots[handle].in_use) return -1;
    g_slots[handle].in_use = 0;
    g_fs_closes++;
    return 0;
}

static void init_mock_fsys(struct dbl_fsys *fs) {
    memset(fs, 0, sizeof(*fs));
    fs->base.base = 0x10000000u;
    fs->base.get_mounts = mock_get_mounts;
    fs->base.open = mock_open;
    fs->base.read = mock_read;
    fs->base.close = mock_close;
    fs->ready = 1;
}

int harness_decode_dc_rgba(const uint8_t *jpg_data, uint32_t jpg_len,
                           uint32_t *dst_px, int dst_w, int dst_h,
                           uint32_t stride_px, uint8_t alpha,
                           int single_handle, uint32_t max_chunk,
                           uint64_t *out_stats /* [opens, closes, read_calls, read_bytes, live_mmap, peak_mmap] */) {
    memset(g_slots, 0, sizeof(g_slots));
    g_cur_data = jpg_data;
    g_cur_size = jpg_len;
    g_fs_opens = 0;
    g_fs_closes = 0;
    g_fs_read_calls = 0;
    g_fs_read_bytes = 0;
    g_mmap_calls = 0;
    g_munmap_calls = 0;
    g_live_mmap_bytes = 0;
    g_peak_mmap_bytes = 0;
    g_single_handle_mode = single_handle;
    g_max_read_chunk = max_chunk ? max_chunk : 0xFFFFFFFFu;

    struct dbl_fsys fs;
    init_mock_fsys(&fs);
    int rc = dbl_decode_dc_rgba(&fs, "A:/DCIM/100MSDCF/DSC00001.JPG",
                                dst_px, dst_w, dst_h, stride_px, alpha);
    if (out_stats) {
        out_stats[0] = g_fs_opens;
        out_stats[1] = g_fs_closes;
        out_stats[2] = g_fs_read_calls;
        out_stats[3] = g_fs_read_bytes;
        out_stats[4] = g_live_mmap_bytes;
        out_stats[5] = g_peak_mmap_bytes;
    }
    return rc;
}

uint32_t harness_sizeof_dbl_dc_tmp(void) {
    return (uint32_t)sizeof(struct dbl_dc_tmp);
}

uint32_t harness_sizeof_jdec(void) {
    return (uint32_t)sizeof(struct jdec);
}

#ifdef HARNESS_HAS_DC_ONLY
/* Verify jdec_decode_block_dc_only block-by-block against jdec_decode_block_dct */
int harness_verify_dc_only_blocks(const uint8_t *jpg_data, uint32_t jpg_len, int use_ac_skip,
                                  uint32_t *out_blocks_checked) {
    memset(g_slots, 0, sizeof(g_slots));
    g_cur_data = jpg_data;
    g_cur_size = jpg_len;
    g_single_handle_mode = 0;
    g_max_read_chunk = 0xFFFFFFFFu;

    struct dbl_fsys fs;
    init_mock_fsys(&fs);

    struct dbl_dc_tmp *tmp_fast = (struct dbl_dc_tmp *)calloc(1, sizeof(struct dbl_dc_tmp));
    struct jdec *d_ref = (struct jdec *)calloc(1, sizeof(struct jdec));
    if (!tmp_fast || !d_ref) { free(tmp_fast); free(d_ref); return -100; }

    struct jdec *d_fast = &tmp_fast->d;
    int rc1 = jdec_open(d_fast, &fs, "A:/TEST.JPG");
    int rc2 = jdec_open(d_ref, &fs, "A:/TEST.JPG");
    if (rc1 != 0 || rc2 != 0) {
        jdec_close(d_fast);
        jdec_close(d_ref);
        free(tmp_fast);
        free(d_ref);
        return (rc1 == rc2) ? 0 : -101;
    }
    if (use_ac_skip) dbl_build_ac_skip(tmp_fast);
    else d_fast->ac_skip = NULL;

    uint32_t checked = 0;
    int32_t zz[64];
    int diff_err = 0;
    for (uint16_t my = 0; my < d_ref->mcus_y && !diff_err; my++) {
        for (uint16_t mx = 0; mx < d_ref->mcus_x && !diff_err; mx++) {
            for (int pass = 0; pass < 2; pass++) {
                struct jdec * x = (pass == 0) ? d_ref : d_fast;
                if (x->restart_interval) {
                    if (x->mcus_until_rst == 0) {
                        if (!x->rst_seen) {
                            for (;;) {
                                int b = jdec_get_byte(x);
                                if (b < 0) break;
                                if (b == 0xFF) {
                                    int n = jdec_get_byte(x);
                                    while (n == 0xFF) n = jdec_get_byte(x);
                                    if (n < 0 || (n >= 0xD0 && n <= 0xD7) || n == 0xD9) break;
                                }
                            }
                        }
                        x->rst_seen = 0;
                        x->bitcnt = 0;
                        x->bitbuf = 0;
                        x->comp[0].dc_pred = 0;
                        x->comp[1].dc_pred = 0;
                        x->comp[2].dc_pred = 0;
                        x->mcus_until_rst = x->restart_interval;
                    }
                    x->mcus_until_rst--;
                }
            }
            for (int ci = 0; ci < 3 && !diff_err; ci++) {
                int nb = d_ref->comp[ci].h * d_ref->comp[ci].v;
                for (int bi = 0; bi < nb; bi++) {
                    jdec_decode_block_dct(d_ref, &d_ref->comp[ci], zz);
                    int32_t dc = jdec_decode_block_dc_only(d_fast, &d_fast->comp[ci]);
                    if (dc != zz[0] || d_fast->comp[ci].dc_pred != d_ref->comp[ci].dc_pred) {
                        diff_err = -200 - ci;
                        break;
                    }
                    checked++;
                }
            }
        }
    }
    if (out_blocks_checked) *out_blocks_checked = checked;
    jdec_close(d_fast);
    jdec_close(d_ref);
    free(tmp_fast);
    free(d_ref);
    return diff_err;
}
#endif

/* =========================================================================
 * Flexible Baseline JPEG Generator (supports 4:2:0, 4:2:2, 4:4:4, DRI/RST0..7,
 * configurable Q scale, smooth cinema scenes & high-freq byte-stuffed scenes)
 * ========================================================================= */
struct mem_out_buf {
    uint8_t *data;
    uint32_t len;
    uint32_t cap;
    int      err;
};

static void mob_put(struct mem_out_buf *m, uint8_t b) {
    if (m->err) return;
    if (m->len >= m->cap) {
        uint32_t ncap = m->cap ? (m->cap * 2u) : 65536u;
        uint8_t *np = (uint8_t *)realloc(m->data, ncap);
        if (!np) { m->err = 1; return; }
        m->data = np;
        m->cap = ncap;
    }
    m->data[m->len++] = b;
}

static void mob_put_bytes(struct mem_out_buf *m, const uint8_t *p, uint32_t n) {
    for (uint32_t i = 0; i < n; i++) mob_put(m, p[i]);
}

struct flex_enc {
    struct mem_out_buf out;
    uint32_t bitbuf;
    int      bitcnt;
    int32_t  dc_prev[3];
    uint16_t dc_y_code[12], dc_c_code[12];
    uint8_t  dc_y_len[12],  dc_c_len[12];
    uint16_t ac_y_code[256], ac_c_code[256];
    uint8_t  ac_y_len[256],  ac_c_len[256];
    uint8_t  qt_y[64], qt_c[64];
    uint16_t qt_y_recip[64], qt_c_recip[64];
};

static inline void fenc_put_bits(struct flex_enc *e, uint32_t bits, int n) {
    e->bitbuf = (e->bitbuf << n) | (bits & ((1u << n) - 1u));
    e->bitcnt += n;
    while (e->bitcnt >= 8) {
        e->bitcnt -= 8;
        uint8_t b = (uint8_t)((e->bitbuf >> e->bitcnt) & 0xFFu);
        mob_put(&e->out, b);
        if (b == 0xFFu) mob_put(&e->out, 0x00u);
    }
}

static void fenc_flush_rst(struct flex_enc *e, int rst_idx) {
    if (e->bitcnt > 0) {
        fenc_put_bits(e, 0x7Fu, 8 - e->bitcnt);
    }
    e->bitcnt = 0;
    e->bitbuf = 0;
    mob_put(&e->out, 0xFFu);
    mob_put(&e->out, (uint8_t)(0xD0u + (rst_idx & 7)));
    e->dc_prev[0] = 0;
    e->dc_prev[1] = 0;
    e->dc_prev[2] = 0;
}

static void fenc_write_block(struct flex_enc *e, int32_t *blk, int comp_idx) {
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
    int diff = q[0] - e->dc_prev[comp_idx];
    e->dc_prev[comp_idx] = q[0];
    int nb = jenc_bitlen(diff);
    if (nb > 11) nb = 11;
    fenc_put_bits(e, dc_c[nb], dc_l[nb]);
    if (nb > 0) {
        int val = (diff < 0) ? (diff + (1 << nb) - 1) : diff;
        fenc_put_bits(e, (uint32_t)val, nb);
    }
    int last_nz = 63;
    while (last_nz > 0 && q[last_nz] == 0) last_nz--;
    int zrun = 0;
    for (int i = 1; i <= last_nz; i++) {
        int v = q[i];
        if (v == 0) {
            zrun++;
            if (zrun == 16) { fenc_put_bits(e, ac_c[0xF0], ac_l[0xF0]); zrun = 0; }
        } else {
            int sz = jenc_bitlen(v);
            if (sz > 10) sz = 10;
            uint8_t sym = (uint8_t)((zrun << 4) | sz);
            fenc_put_bits(e, ac_c[sym], ac_l[sym]);
            int val = (v < 0) ? (v + (1 << sz) - 1) : v;
            fenc_put_bits(e, (uint32_t)val, sz);
            zrun = 0;
        }
    }
    if (last_nz < 63) fenc_put_bits(e, ac_c[0x00], ac_l[0x00]);
}

/* Continuous resolution-independent RGB scene so 6000x4000 and 1616x1080 render identical framing */
static inline void synth_pixel_rgb(int px, int py, int w, int h, int pattern,
                                   uint8_t *r_out, uint8_t *g_out, uint8_t *b_out) {
    if (pattern == 0) {
        /* Smooth cinema gradient + soft radial vignette + gentle color bands (ideal for 24MP + APP1 PSNR) */
        uint32_t ux = ((uint32_t)(px * 2 + 1) * 2048u) / (uint32_t)(w * 2);
        uint32_t uy = ((uint32_t)(py * 2 + 1) * 2048u) / (uint32_t)(h * 2);
        int dx = (int)ux - 1024;
        int dy = (int)uy - 1024;
        int rad = (dx * dx + dy * dy) >> 13; /* 0..256 */
        int r = 42 + ((int)ux * 170 >> 11) - (rad >> 2);
        int g = 34 + ((int)uy * 160 >> 11) + (((int)(ux ^ (uy >> 1)) & 128) ? 14 : -14) - (rad >> 3);
        int b = 195 - ((int)ux * 110 >> 11) + ((int)uy * 55 >> 11) - (rad >> 2);
        /* Soft geometric horizon & warm sun disc */
        int sdx = (int)ux - 1380;
        int sdy = (int)uy - 680;
        int sdist = sdx * sdx + sdy * sdy;
        if (sdist < 90000) {
            int boost = (90000 - sdist) * 90 / 90000;
            r += boost;
            g += (boost * 3) >> 2;
            b -= boost >> 2;
        }
        if (uy > 1360u) {
            r = (r * 3) >> 2;
            g = (g * 3 + 40) >> 2;
            b = (b + 110) >> 1;
        }
        *r_out = dbl_clamp8(r);
        *g_out = dbl_clamp8(g);
        *b_out = dbl_clamp8(b);
    } else {
        /* High-frequency edge/checker/hash pattern forcing long AC codes, ZRL 0xF0, no-EOB, 0xFF00 stuffing */
        uint32_t hsh = (uint32_t)(px * 2654435761u) ^ (uint32_t)(py * 2246822519u);
        int chk = ((px ^ py) & 1) ? 245 : 12;
        int band = ((px / 7 + py / 5) & 3);
        int r = (band == 0) ? chk : (int)((px * 29 + py * 13 + (int)(hsh & 63u)) & 255);
        int g = (band == 1) ? (255 - chk) : (int)((px * 17 - py * 31 + (int)((hsh >> 8) & 63u)) & 255);
        int b = (band == 2) ? chk : (int)(((px ^ (py * 3)) * 23 + (int)((hsh >> 16) & 63u)) & 255);
        *r_out = (uint8_t)r;
        *g_out = (uint8_t)g;
        *b_out = (uint8_t)b;
    }
}

uint8_t *harness_build_jpeg(int width, int height, uint8_t y_hv, uint16_t dri,
                            int q_scale, int pattern, uint32_t *out_len) {
    struct flex_enc e;
    memset(&e, 0, sizeof(e));
    if (q_scale < 1) q_scale = 1;

    jenc_build_huff(kStdDcYBits, kStdDcYVals, e.dc_y_code, e.dc_y_len);
    jenc_build_huff(kStdDcCBits, kStdDcCVals, e.dc_c_code, e.dc_c_len);
    jenc_build_huff(kStdAcYBits, kStdAcYVals, e.ac_y_code, e.ac_y_len);
    jenc_build_huff(kStdAcCBits, kStdAcCVals, e.ac_c_code, e.ac_c_len);

    for (int i = 0; i < 64; i++) {
        int qy = (int)kEncQtY[i] * q_scale;
        int qc = (int)kEncQtC[i] * q_scale;
        if (qy > 255) qy = 255;
        if (qc > 255) qc = 255;
        e.qt_y[i] = (uint8_t)qy;
        e.qt_c[i] = (uint8_t)qc;
        e.qt_y_recip[i] = (uint16_t)((65536u + (uint32_t)(qy >> 1)) / (uint32_t)qy);
        e.qt_c_recip[i] = (uint16_t)((65536u + (uint32_t)(qc >> 1)) / (uint32_t)qc);
    }

    static const uint8_t kHdr[] = {
        0xFF,0xD8, 0xFF,0xE0, 0x00,0x10, 'J','F','I','F',0x00, 0x01,0x01, 0x00, 0x00,0x01, 0x00,0x01, 0x00,0x00
    };
    mob_put_bytes(&e.out, kHdr, sizeof(kHdr));

    uint8_t dqt_y[5] = { 0xFF, 0xDB, 0x00, 0x43, 0x00 };
    mob_put_bytes(&e.out, dqt_y, 5); mob_put_bytes(&e.out, e.qt_y, 64);
    uint8_t dqt_c[5] = { 0xFF, 0xDB, 0x00, 0x43, 0x01 };
    mob_put_bytes(&e.out, dqt_c, 5); mob_put_bytes(&e.out, e.qt_c, 64);

    uint8_t sof[19] = {
        0xFF,0xC0, 0x00,0x11, 0x08,
        (uint8_t)(height >> 8), (uint8_t)(height & 0xFF),
        (uint8_t)(width  >> 8), (uint8_t)(width  & 0xFF),
        0x03,
        0x01, y_hv, 0x00,
        0x02, 0x11, 0x01,
        0x03, 0x11, 0x01
    };
    mob_put_bytes(&e.out, sof, 19);

    if (dri > 0) {
        uint8_t dri_seg[6] = {
            0xFF, 0xDD, 0x00, 0x04, (uint8_t)(dri >> 8), (uint8_t)(dri & 0xFF)
        };
        mob_put_bytes(&e.out, dri_seg, 6);
    }

    uint8_t dht_dcy[5] = { 0xFF, 0xC4, 0x00, 0x1F, 0x00 };
    mob_put_bytes(&e.out, dht_dcy, 5); mob_put_bytes(&e.out, kStdDcYBits, 16); mob_put_bytes(&e.out, kStdDcYVals, 12);
    uint8_t dht_acy[5] = { 0xFF, 0xC4, 0x00, 0xB5, 0x10 };
    mob_put_bytes(&e.out, dht_acy, 5); mob_put_bytes(&e.out, kStdAcYBits, 16); mob_put_bytes(&e.out, kStdAcYVals, 162);
    uint8_t dht_dcc[5] = { 0xFF, 0xC4, 0x00, 0x1F, 0x01 };
    mob_put_bytes(&e.out, dht_dcc, 5); mob_put_bytes(&e.out, kStdDcCBits, 16); mob_put_bytes(&e.out, kStdDcCVals, 12);
    uint8_t dht_acc[5] = { 0xFF, 0xC4, 0x00, 0xB5, 0x11 };
    mob_put_bytes(&e.out, dht_acc, 5); mob_put_bytes(&e.out, kStdAcCBits, 16); mob_put_bytes(&e.out, kStdAcCVals, 162);

    static const uint8_t kSos[14] = {
        0xFF,0xDA, 0x00,0x0C, 0x03,
        0x01,0x00, 0x02,0x11, 0x03,0x11,
        0x00,0x3F,0x00
    };
    mob_put_bytes(&e.out, kSos, 14);

    int h0 = (y_hv >> 4) & 0x0F;
    int v0 = y_hv & 0x0F;
    int mcu_w = h0 * 8;
    int mcu_h = v0 * 8;
    int mcus_x = (width + mcu_w - 1) / mcu_w;
    int mcus_y = (height + mcu_h - 1) / mcu_h;
    int total_mcus = mcus_x * mcus_y;
    int mcu_idx = 0;
    int rst_idx = 0;

    uint8_t *strip = (uint8_t *)malloc((size_t)width * (size_t)mcu_h * 3u);
    if (!strip) { free(e.out.data); return NULL; }

    int32_t y_blk[64], cb_blk[64], cr_blk[64];

    for (int my = 0; my < mcus_y; my++) {
        int y_base = my * mcu_h;
        for (int r = 0; r < mcu_h; r++) {
            int py = y_base + r;
            if (py >= height) py = height - 1;
            uint8_t *row = strip + (size_t)r * (size_t)width * 3u;
            for (int px = 0; px < width; px++) {
                synth_pixel_rgb(px, py, width, height, pattern,
                                &row[px * 3 + 0], &row[px * 3 + 1], &row[px * 3 + 2]);
            }
        }

        for (int mx = 0; mx < mcus_x; mx++) {
            int x0 = mx * mcu_w;
            for (int by = 0; by < v0; by++) {
                for (int bx = 0; bx < h0; bx++) {
                    int idx = 0;
                    for (int r = 0; r < 8; r++) {
                        const uint8_t *row = strip + (size_t)(by * 8 + r) * (size_t)width * 3u;
                        for (int c = 0; c < 8; c++) {
                            int px = x0 + bx * 8 + c;
                            if (px >= width) px = width - 1;
                            int R = row[px * 3 + 0], G = row[px * 3 + 1], B = row[px * 3 + 2];
                            y_blk[idx++] = ((19595 * R + 38470 * G + 7471 * B + 32768) >> 16) - 128;
                        }
                    }
                    fenc_write_block(&e, y_blk, 0);
                }
            }

            int cidx = 0;
            for (int r = 0; r < 8; r++) {
                for (int c = 0; c < 8; c++) {
                    int sum_r = 0, sum_g = 0, sum_b = 0;
                    for (int sy = 0; sy < v0; sy++) {
                        const uint8_t *row = strip + (size_t)(r * v0 + sy) * (size_t)width * 3u;
                        for (int sx = 0; sx < h0; sx++) {
                            int px = x0 + c * h0 + sx;
                            if (px >= width) px = width - 1;
                            sum_r += row[px * 3 + 0];
                            sum_g += row[px * 3 + 1];
                            sum_b += row[px * 3 + 2];
                        }
                    }
                    int cnt = h0 * v0;
                    int R = (sum_r + (cnt >> 1)) / cnt;
                    int G = (sum_g + (cnt >> 1)) / cnt;
                    int B = (sum_b + (cnt >> 1)) / cnt;
                    cb_blk[cidx] = ((-11056 * R - 21712 * G + 32768 * B) >> 16);
                    cr_blk[cidx] = (( 32768 * R - 27440 * G -  5328 * B) >> 16);
                    cidx++;
                }
            }
            fenc_write_block(&e, cb_blk, 1);
            fenc_write_block(&e, cr_blk, 2);

            mcu_idx++;
            if (dri > 0 && (mcu_idx % dri) == 0 && mcu_idx < total_mcus) {
                fenc_flush_rst(&e, rst_idx++);
            }
        }
    }
    free(strip);

    if (e.bitcnt > 0) fenc_put_bits(&e, 0x7Fu, 8 - e.bitcnt);
    mob_put(&e.out, 0xFFu);
    mob_put(&e.out, 0xD9u);

    if (e.out.err) {
        free(e.out.data);
        return NULL;
    }
    *out_len = e.out.len;
    return e.out.data;
}

void harness_free_buf(void *p) {
    free(p);
}
"""


C_ZSD_HARNESS = r"""
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define ZSD_CUSTOM_SYSCALLS 1

/* Forward declarations for constants matching zvc_sd.h */
#define HARNESS_NR_READ    3
#define HARNESS_NR_OPEN    5
#define HARNESS_NR_CLOSE   6
#define HARNESS_NR_MUNMAP  91
#define HARNESS_NR_LLSEEK  140

static const uint8_t *g_disk_img = NULL;
static uint64_t       g_disk_len = 0;
static uint64_t       g_fat_lba_start = 0;
static uint64_t       g_fat_lba_end = 0;
static int            g_blk_open = 0;
static uint64_t       g_blk_pos = 0;

static uint64_t       g_total_sec_reads = 0;
static uint64_t       g_fat_sec_reads = 0;
static uint64_t       g_data_sec_reads = 0;
static int            g_fail_on_fat_read_num = -1; /* 1-based FAT read index to fail with -5 (EIO) */

static long zsd_sc1(long n, long a) {
    if (n == HARNESS_NR_CLOSE && a == 42) {
        g_blk_open = 0;
        return 0;
    }
    return -1;
}

static long zsd_sc3(long n, long a, long b, long c) {
    if (n == HARNESS_NR_OPEN) {
        const char *path = (const char *)(uintptr_t)a;
        if (path && strcmp(path, "/dev/mmca1") == 0 && g_disk_img) {
            g_blk_open = 1;
            g_blk_pos = 0;
            return 42;
        }
        return -2; /* ENOENT for /mnt/..., /proc/self/maps, /usr/lib/libInfraFsys.so */
    }
    if (n == HARNESS_NR_READ && a == 42 && g_blk_open) {
        uint8_t *dst = (uint8_t *)(uintptr_t)b;
        uint64_t req = (uint64_t)(uint32_t)c;
        if (g_blk_pos >= g_disk_len) return 0;
        uint64_t avail = g_disk_len - g_blk_pos;
        uint64_t take = (req < avail) ? req : avail;
        uint64_t lba = g_blk_pos >> 9;
        uint64_t nsec = (take + 511ULL) >> 9;
        g_total_sec_reads += nsec;
        if (lba >= g_fat_lba_start && lba < g_fat_lba_end) {
            g_fat_sec_reads += nsec;
            if (g_fail_on_fat_read_num > 0 && (int)g_fat_sec_reads == g_fail_on_fat_read_num) {
                /* Simulate clobbering first 64 bytes before returning -EIO */
                if (take >= 64) memset(dst, 0xA5, 64);
                return -5;
            }
        } else {
            g_data_sec_reads += nsec;
        }
        memcpy(dst, g_disk_img + g_blk_pos, (size_t)take);
        g_blk_pos += take;
        return (long)take;
    }
    return -1;
}

static long zsd_sc5(long n, long a, long b, long c, long d, long e) {
    if (n == HARNESS_NR_LLSEEK && a == 42 && g_blk_open) {
        uint64_t off = ((uint64_t)(uint32_t)b << 32) | (uint64_t)(uint32_t)c;
        uint64_t *res = (uint64_t *)(uintptr_t)d;
        if (e == 0) g_blk_pos = off;
        else if (e == 2) g_blk_pos = g_disk_len;
        else return -22;
        if (res) *res = g_blk_pos;
        return 0;
    }
    return -1;
}

static void *zsd_mmap_anon(uint32_t bytes) {
    return bytes ? calloc(1, bytes) : NULL;
}

static void zsd_munmap_anon(void *ptr, uint32_t bytes) {
    (void)bytes;
    free(ptr);
}

#include "zvc_sd.h"

uint32_t zsd_harness_sizeof_ctx(void) {
    return (uint32_t)sizeof(struct zvc_sd_ctx);
}

struct zvc_sd_ctx *zsd_harness_alloc_ctx(void) {
    struct zvc_sd_ctx *ctx = (struct zvc_sd_ctx *)calloc(1, sizeof(struct zvc_sd_ctx));
    return ctx;
}

void zsd_harness_free_ctx(struct zvc_sd_ctx *ctx) {
    free(ctx);
}

void zsd_harness_mount_image(const uint8_t *img, uint64_t len,
                             uint64_t fat_lba_start, uint64_t fat_lba_end) {
    g_disk_img = img;
    g_disk_len = len;
    g_fat_lba_start = fat_lba_start;
    g_fat_lba_end = fat_lba_end;
    g_blk_open = 0;
    g_blk_pos = 0;
    g_fail_on_fat_read_num = -1;
}

void zsd_harness_reset_counters(int fail_on_fat_read_num) {
    g_total_sec_reads = 0;
    g_fat_sec_reads = 0;
    g_data_sec_reads = 0;
    g_fail_on_fat_read_num = fail_on_fat_read_num;
}

void zsd_harness_get_counters(uint64_t *out3) {
    out3[0] = g_total_sec_reads;
    out3[1] = g_fat_sec_reads;
    out3[2] = g_data_sec_reads;
}

int zsd_harness_scan(struct zvc_sd_ctx *ctx, uint32_t *out_diag) {
    int rc = zvc_sd_scan(ctx);
    if (out_diag) *out_diag = ctx->diag_code;
    return rc;
}

int zsd_harness_get_pack_info(const struct zvc_sd_ctx *ctx, int idx,
                              char *name_out32, uint32_t *meta_out4) {
    if (idx < 0 || idx >= ctx->pack_count) return -1;
    const struct zvc_pack_entry *pe = &ctx->packs[idx];
    memcpy(name_out32, pe->name, 32);
    meta_out4[0] = pe->src_kind;
    meta_out4[1] = pe->no_fat_chain;
    meta_out4[2] = pe->cluster;
    meta_out4[3] = pe->bytes;
    return 0;
}

int zsd_harness_read_pack(struct zvc_sd_ctx *ctx, int idx,
                          uint8_t *out_buf, uint32_t max_bytes, uint32_t *out_len) {
    return zvc_sd_read_pack(ctx, idx, out_buf, max_bytes, out_len);
}

int zsd_harness_reparse_fs(struct zvc_sd_ctx *ctx) {
    int fd = (int)zsd_sc3(ZSD_NR_OPEN, (long)(uintptr_t)"/dev/mmca1", 0, 0);
    if (fd < 0) return -1;
    int rc = zsd_parse_fs(fd, ctx);
    (void)zsd_sc1(ZSD_NR_CLOSE, fd);
    return rc;
}

int zsd_harness_step_cluster(struct zvc_sd_ctx *ctx, uint32_t *inout_cluster) {
    int fd = (int)zsd_sc3(ZSD_NR_OPEN, (long)(uintptr_t)"/dev/mmca1", 0, 0);
    if (fd < 0) return -1;
    int rc = zsd_next_cluster(fd, ctx, inout_cluster);
    (void)zsd_sc1(ZSD_NR_CLOSE, fd);
    return rc;
}

int zsd_harness_validate_bundle(const uint8_t *buf, uint32_t len,
                                uint32_t *out_count, uint32_t *out_crc) {
    return zvc_bundle_validate(buf, len, out_count, out_crc);
}

void zsd_harness_build_pkt(const uint8_t *rec, uint32_t slot_idx, uint8_t *pkt2048) {
    zvc_bundle_build_pkt(rec, slot_idx, pkt2048);
}
"""


def _crc32_zvlook(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def _build_zvlook_bundle(slot_count: int = 18, seed: int = 1) -> bytes:
    assert 1 <= slot_count <= 18
    recs = []
    for i in range(slot_count):
        rec = bytearray(2156)
        look_id = f"LOOK_{seed:02d}_{i:02d}".encode("ascii")
        look_name = f"Cine Look {seed}-{i:02d}".encode("ascii")
        rec[0 : len(look_id)] = look_id
        rec[32 : 32 + len(look_name)] = look_name
        struct.pack_into("<I", rec, 100, 1)  # has_grid = 1
        for m in range(9):
            val = ((i * 137 + m * 511 + seed * 29) % 8193) - 4096
            struct.pack_into("<h", rec, 112 + m * 2, val)
        for c in range(4):
            val = ((i * 43 + c * 71 + seed * 17) % 512) - 256
            struct.pack_into("<h", rec, 132 + c * 2, val)
        for c in range(4, 8):
            val = (i * 31 + c * 19 + seed * 13) % 256
            struct.pack_into("<h", rec, 132 + c * 2, val)
        for g in range(96):
            gv = (g * 10 + i * 7 + seed * 3) & 1023
            struct.pack_into("<I", rec, 148 + g * 4, gv)
        for q in range(405):
            b0 = (q + i * 3 + seed) & 0x7F
            b1 = (q * 5 + i * 11 + seed) & 0x7F
            b2 = (q * 9 + i * 17 + seed) & 0x7F
            struct.pack_into("<I", rec, 532 + q * 4, b0 | (b1 << 8) | (b2 << 16))
        rcrc = _crc32_zvlook(bytes(rec[: 2156 - 4]))
        struct.pack_into("<I", rec, 2156 - 4, rcrc)
        recs.append(bytes(rec))
    hdr = struct.pack("<8sIII", b"ZVLOOK01", 1, slot_count, 2156)
    body = hdr + b"".join(recs)
    fcrc = _crc32_zvlook(body)
    return body + struct.pack("<I", fcrc)


def _wrap_exif_app1(
    main_jpeg: bytes,
    preview_bytes: bytes,
    *,
    little_endian: bool = True,
    in_ifd1: bool = True,
    ifd0_override: int | None = None,
    next_ifd_override: int | None = None,
    jif_off_override: int | None = None,
    jif_len_override: int | None = None,
    external_after_app1: bool = False,
) -> bytes:
    """Inject a Sony-style EXIF APP1 header right after SOI (0xFFD8) of main_jpeg."""
    assert main_jpeg[:2] == b"\xff\xd8"
    endian = "<" if little_endian else ">"
    bo = b"II" if little_endian else b"MM"

    # Build TIFF structure:
    # [0..8): TIFF header
    # [8..38): IFD0 (2 entries: Orientation=1, Software='ILCE-7C') + next_ifd_off
    # [40..70): IFD1 (2 entries: 0x0201 JPEGInterchangeFormat, 0x0202 JPEGInterchangeFormatLength) + next=0
    if in_ifd1:
        ifd0_off = 8
        ifd1_off = 40
        meta_end = 72
    else:
        ifd0_off = 8
        ifd1_off = 0
        meta_end = 40

    # If external_after_app1=True, place preview inside a trailing APP2 container or after EOI
    # so jif_off points outside the 64KB APP1 buffer while remaining within file_size!
    if external_after_app1:
        # Pad APP1 with 1024 bytes of MakerNote dummy so APP1 is valid, and append preview at end of file
        app1_tiff_body = bytearray(meta_end + 1024)
    else:
        app1_tiff_body = bytearray(meta_end + len(preview_bytes))

    app1_tiff_body[0:2] = bo
    struct.pack_into(f"{endian}HI", app1_tiff_body, 2, 42, ifd0_override if ifd0_override is not None else ifd0_off)

    if not external_after_app1:
        actual_jif_off = meta_end
        app1_tiff_body[actual_jif_off : actual_jif_off + len(preview_bytes)] = preview_bytes
    else:
        # APP1 segment starts at file offset 2: FF E1 (2) + seg_len (2) + "Exif\0\0" (6) = tiff_file_off = 10.
        # Final file will be: SOI(2) + APP1(2 + 2 + 6 + len(app1_tiff_body)) + main_jpeg[2:] + preview_bytes
        tiff_file_off = 10
        preview_file_off = 2 + 4 + 6 + len(app1_tiff_body) + (len(main_jpeg) - 2)
        actual_jif_off = preview_file_off - tiff_file_off

    jif_off_val = jif_off_override if jif_off_override is not None else actual_jif_off
    jif_len_val = jif_len_override if jif_len_override is not None else len(preview_bytes)

    if in_ifd1:
        # IFD0: 2 entries (2 + 24 + 4 = 30 bytes -> [8..38))
        struct.pack_into(f"{endian}H", app1_tiff_body, 8, 2)
        struct.pack_into(f"{endian}HHII", app1_tiff_body, 10, 0x0112, 4, 1, 1)  # Orientation
        struct.pack_into(f"{endian}HHII", app1_tiff_body, 22, 0x010F, 2, 4, 0x594E4F53)  # Make
        nxt = next_ifd_override if next_ifd_override is not None else ifd1_off
        struct.pack_into(f"{endian}I", app1_tiff_body, 34, nxt)

        # IFD1 at 40: 2 entries (0x0201, 0x0202)
        if ifd1_off + 30 <= len(app1_tiff_body):
            struct.pack_into(f"{endian}H", app1_tiff_body, ifd1_off, 2)
            struct.pack_into(f"{endian}HHII", app1_tiff_body, ifd1_off + 2, 0x0201, 4, 1, jif_off_val & 0xFFFFFFFF)
            struct.pack_into(f"{endian}HHII", app1_tiff_body, ifd1_off + 14, 0x0202, 4, 1, jif_len_val & 0xFFFFFFFF)
            struct.pack_into(f"{endian}I", app1_tiff_body, ifd1_off + 26, 0)
    else:
        # Put 0x0201 / 0x0202 directly in IFD0 (also test SHORT type=3 when small)
        typ = 3 if (jif_off_val < 65536 and jif_len_val < 65536 and not little_endian) else 4
        struct.pack_into(f"{endian}H", app1_tiff_body, 8, 2)
        if typ == 3:
            struct.pack_into(f"{endian}HHIHH", app1_tiff_body, 10, 0x0201, 3, 1, jif_off_val, 0)
            struct.pack_into(f"{endian}HHIHH", app1_tiff_body, 22, 0x0202, 3, 1, jif_len_val, 0)
        else:
            struct.pack_into(f"{endian}HHII", app1_tiff_body, 10, 0x0201, 4, 1, jif_off_val & 0xFFFFFFFF)
            struct.pack_into(f"{endian}HHII", app1_tiff_body, 22, 0x0202, 4, 1, jif_len_val & 0xFFFFFFFF)
        nxt = next_ifd_override if next_ifd_override is not None else 0
        struct.pack_into(f"{endian}I", app1_tiff_body, 34, nxt)

    app1_payload = b"Exif\x00\x00" + bytes(app1_tiff_body)
    assert len(app1_payload) + 2 <= 65535, f"APP1 too large: {len(app1_payload)}"
    app1_seg = b"\xff\xe1" + struct.pack(">H", len(app1_payload) + 2) + app1_payload
    if external_after_app1:
        return b"\xff\xd8" + app1_seg + main_jpeg[2:] + preview_bytes
    return b"\xff\xd8" + app1_seg + main_jpeg[2:]


def _lfn_checksum(short11: bytes) -> int:
    s = 0
    for b in short11:
        s = (((s & 1) << 7) + (s >> 1) + b) & 0xFF
    return s


def _make_fat32_lfn_dir_entries(long_name: str, short11: bytes, attr: int, first_clu: int, size: int) -> bytes:
    utf16 = [ord(ch) for ch in long_name] + [0x0000]
    while len(utf16) % 13 != 0:
        utf16.append(0xFFFF)
    n_lfn = len(utf16) // 13
    chk = _lfn_checksum(short11)
    lfn_offs = (1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30)
    out = bytearray()
    for seq in range(n_lfn, 0, -1):
        ent = bytearray(b"\xff" * 32)
        ent[0] = seq | (0x40 if seq == n_lfn else 0)
        ent[11] = 0x0F
        ent[12] = 0
        ent[13] = chk
        ent[26] = 0
        ent[27] = 0
        chunk = utf16[(seq - 1) * 13 : seq * 13]
        for idx, ch in enumerate(chunk):
            struct.pack_into("<H", ent, lfn_offs[idx], ch)
        out.extend(ent)
    sfn = bytearray(32)
    sfn[0:11] = short11
    sfn[11] = attr
    struct.pack_into("<H", sfn, 20, (first_clu >> 16) & 0xFFFF)
    struct.pack_into("<H", sfn, 26, first_clu & 0xFFFF)
    struct.pack_into("<I", sfn, 28, size)
    out.extend(sfn)
    return bytes(out)


def _build_fat32_image(
    packs: list[tuple[str, bytes, list[int]]],
    *,
    spc: int = 8,
    part_lba: int = 64,
    zvc_dir_clusters: list[int] | None = None,
) -> tuple[bytes, int, int]:
    """Build a valid MBR + FAT32 disk image containing /ZVC/<pack>.BIN files."""
    rsvd = 32
    nfats = 2
    fatsz32 = 16
    data_lba = rsvd + nfats * fatsz32  # 64
    tot_sec = 4096  # >= 2048 required by zsd_try_parse_vbr
    total_img_secs = part_lba + tot_sec
    img = bytearray(total_img_secs * 512)

    # MBR at sector 0
    pe_off = 446
    img[pe_off + 4] = 0x0C  # FAT32 LBA
    struct.pack_into("<II", img, pe_off + 8, part_lba, tot_sec)
    struct.pack_into("<H", img, 510, 0xAA55)

    # FAT32 VBR at part_lba
    vbr = memoryview(img)[part_lba * 512 : (part_lba + 1) * 512]
    vbr[0:3] = b"\xeb\x58\x90"
    vbr[3:11] = b"MSWIN4.1"
    struct.pack_into("<H", vbr, 11, 512)       # bps
    vbr[13] = spc                              # spc
    struct.pack_into("<H", vbr, 14, rsvd)      # rsvd
    vbr[16] = nfats                            # nfats
    struct.pack_into("<H", vbr, 17, 0)         # root_ent = 0
    struct.pack_into("<H", vbr, 19, 0)         # tot16 = 0
    vbr[21] = 0xF8
    struct.pack_into("<H", vbr, 22, 0)         # fatsz16 = 0
    struct.pack_into("<I", vbr, 32, tot_sec)   # tot32
    struct.pack_into("<I", vbr, 36, fatsz32)   # fatsz32
    struct.pack_into("<I", vbr, 44, 2)         # root_clu = 2
    struct.pack_into("<H", vbr, 510, 0xAA55)

    fat_abs_lba = part_lba + rsvd

    def set_fat(clu: int, val: int) -> None:
        val32 = val & 0x0FFFFFFF
        for f in range(nfats):
            off = (fat_abs_lba + f * fatsz32) * 512 + clu * 4
            struct.pack_into("<I", img, off, val32)

    def clu_off(clu: int) -> int:
        return (part_lba + data_lba + (clu - 2) * spc) * 512

    set_fat(0, 0x0FFFFFF8)
    set_fat(1, 0x0FFFFFFF)
    set_fat(2, 0x0FFFFFFF)  # root dir cluster 2

    if zvc_dir_clusters is None:
        zvc_dir_clusters = [3, 4]
    for i, c in enumerate(zvc_dir_clusters):
        nxt = zvc_dir_clusters[i + 1] if i + 1 < len(zvc_dir_clusters) else 0x0FFFFFFF
        set_fat(c, nxt)

    # Root dir entry: ZVC directory
    root_ent = _make_fat32_lfn_dir_entries("ZVC", b"ZVC        ", 0x10, zvc_dir_clusters[0], 0)
    img[clu_off(2) : clu_off(2) + len(root_ent)] = root_ent

    # Populate /ZVC/ entries & file cluster chains
    dir_stream = bytearray()
    clu_bytes = spc * 512
    for idx, (pname, pdata, pclusters) in enumerate(packs):
        need_clus = (len(pdata) + clu_bytes - 1) // clu_bytes
        assert len(pclusters) == need_clus
        for ci, c in enumerate(pclusters):
            nxt = pclusters[ci + 1] if ci + 1 < len(pclusters) else 0x0FFFFFFF
            set_fat(c, nxt)
            chunk = pdata[ci * clu_bytes : (ci + 1) * clu_bytes]
            off = clu_off(c)
            img[off : off + len(chunk)] = chunk
        short11 = f"PACK{idx:04d}BIN".encode("ascii")[:11]
        dir_stream.extend(_make_fat32_lfn_dir_entries(pname, short11, 0x20, pclusters[0], len(pdata)))

    for ci, c in enumerate(zvc_dir_clusters):
        chunk = dir_stream[ci * clu_bytes : (ci + 1) * clu_bytes]
        if chunk:
            off = clu_off(c)
            img[off : off + len(chunk)] = chunk

    return bytes(img), fat_abs_lba, fat_abs_lba + fatsz32


def _make_exfat_entry_set(name: str, is_dir: bool, no_chain: bool, first_clu: int, size: int) -> bytes:
    u16 = [ord(ch) for ch in name]
    n_name_ents = (len(u16) + 14) // 15
    sec_cnt = 1 + n_name_ents
    out = bytearray()

    e85 = bytearray(32)
    e85[0] = 0x85
    e85[1] = sec_cnt
    struct.pack_into("<H", e85, 4, 0x10 if is_dir else 0x20)
    out.extend(e85)

    ec0 = bytearray(32)
    ec0[0] = 0xC0
    ec0[1] = 0x03 if no_chain else 0x01  # AllocationPossible(1) | NoFatChain(2)
    ec0[3] = len(u16)
    struct.pack_into("<Q", ec0, 8, size)
    struct.pack_into("<I", ec0, 20, first_clu)
    struct.pack_into("<Q", ec0, 24, size)
    out.extend(ec0)

    for ni in range(n_name_ents):
        ec1 = bytearray(32)
        ec1[0] = 0xC1
        chunk = u16[ni * 15 : (ni + 1) * 15]
        for k, ch in enumerate(chunk):
            struct.pack_into("<H", ec1, 2 + k * 2, ch)
        out.extend(ec1)

    return bytes(out)


def _build_exfat_image(
    packs: list[tuple[str, bytes, list[int], bool]],
    *,
    spc_shift: int = 3,  # spc = 8 (4 KB)
    part_lba: int = 32,
) -> tuple[bytes, int, int]:
    spc = 1 << spc_shift
    fat_off = 24
    fat_len = 16
    heap_off = 64
    clu_cnt = 512
    vol_len = heap_off + clu_cnt * spc
    img = bytearray((part_lba + vol_len) * 512)

    # MBR at sector 0 (type 0x07 exFAT)
    img[446 + 4] = 0x07
    struct.pack_into("<II", img, 446 + 8, part_lba, vol_len)
    struct.pack_into("<H", img, 510, 0xAA55)

    # exFAT VBR at part_lba
    vbr = memoryview(img)[part_lba * 512 : (part_lba + 1) * 512]
    vbr[0:3] = b"\xeb\x76\x90"
    vbr[3:11] = b"EXFAT   "
    struct.pack_into("<Q", vbr, 72, vol_len)
    struct.pack_into("<I", vbr, 80, fat_off)
    struct.pack_into("<I", vbr, 84, fat_len)
    struct.pack_into("<I", vbr, 88, heap_off)
    struct.pack_into("<I", vbr, 92, clu_cnt)
    struct.pack_into("<I", vbr, 96, 2)  # root_clu = 2
    vbr[108] = 9          # bps_shift = 9 (512 B)
    vbr[109] = spc_shift  # spc_shift
    vbr[110] = 1          # nfats = 1
    struct.pack_into("<H", vbr, 510, 0xAA55)

    fat_abs_lba = part_lba + fat_off

    def set_fat(clu: int, val: int) -> None:
        struct.pack_into("<I", img, fat_abs_lba * 512 + clu * 4, val & 0xFFFFFFFF)

    def clu_off(clu: int) -> int:
        return (part_lba + heap_off + (clu - 2) * spc) * 512

    set_fat(0, 0xFFFFFFF8)
    set_fat(1, 0xFFFFFFFF)
    set_fat(2, 0xFFFFFFFF)
    set_fat(3, 4)
    set_fat(4, 0xFFFFFFFF)

    # Root dir at cluster 2: ZVC directory (FAT-chained across clusters 3 -> 4)
    root_ent = _make_exfat_entry_set("ZVC", True, False, 3, spc * 512 * 2)
    img[clu_off(2) : clu_off(2) + len(root_ent)] = root_ent

    dir_stream = bytearray()
    clu_bytes = spc * 512
    for pname, pdata, pclusters, no_chain in packs:
        need_clus = (len(pdata) + clu_bytes - 1) // clu_bytes
        assert len(pclusters) == need_clus
        for ci, c in enumerate(pclusters):
            if not no_chain:
                nxt = pclusters[ci + 1] if ci + 1 < len(pclusters) else 0xFFFFFFFF
                set_fat(c, nxt)
            chunk = pdata[ci * clu_bytes : (ci + 1) * clu_bytes]
            off = clu_off(c)
            img[off : off + len(chunk)] = chunk
        dir_stream.extend(_make_exfat_entry_set(pname, False, no_chain, pclusters[0], len(pdata)))

    for ci, c in enumerate((3, 4)):
        chunk = dir_stream[ci * clu_bytes : (ci + 1) * clu_bytes]
        if chunk:
            off = clu_off(c)
            img[off : off + len(chunk)] = chunk

    return bytes(img), fat_abs_lba, fat_abs_lba + fat_len


def _rgba_psnr_db(buf_a: ctypes.Array, buf_b: ctypes.Array, count_px: int) -> float:
    sse = 0
    for i in range(count_px):
        pa = buf_a[i]
        pb = buf_b[i]
        dr = ((pa >> 24) & 0xFF) - ((pb >> 24) & 0xFF)
        dg = ((pa >> 16) & 0xFF) - ((pb >> 16) & 0xFF)
        db = ((pa >> 8) & 0xFF) - ((pb >> 8) & 0xFF)
        sse += dr * dr + dg * dg + db * db
    if sse == 0:
        return 99.0
    mse = sse / float(count_px * 3)
    return 10.0 * math.log10((255.0 * 255.0) / mse)


class FirmwareJpegAndFatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir_obj = tempfile.TemporaryDirectory(prefix="abaycine_fw_test_")
        cls.tmpdir = Path(cls._tmpdir_obj.name)
        cls.cc = _find_host_cc()
        ext = _shared_ext()

        # Prepare stock b3fcd71 include dir and optimized include dir inside temp dir
        stock_inc = cls.tmpdir / "stock_inc"
        opt_inc = cls.tmpdir / "opt_inc"
        stock_inc.mkdir()
        opt_inc.mkdir()

        stock_dbl_jpeg = _git_show_stock("firmware_src/include/dbl_jpeg.h")
        stock_dbl_fsys = _git_show_stock("firmware_src/include/dbl_fsys.h")
        stock_zvc_sd = _patch_stock_zvc_sd_for_host(_git_show_stock("firmware_src/include/zvc_sd.h"))

        (stock_inc / "dbl_jpeg.h").write_text(stock_dbl_jpeg, encoding="utf-8")
        (stock_inc / "dbl_fsys.h").write_text(stock_dbl_fsys, encoding="utf-8")
        (stock_inc / "zvc_sd.h").write_text(stock_zvc_sd, encoding="utf-8")

        for hdr in ("dbl_jpeg.h", "dbl_fsys.h", "zvc_sd.h"):
            shutil.copy2(FW_INC_DIR / hdr, opt_inc / hdr)

        jpeg_src = cls.tmpdir / "jpeg_harness.c"
        jpeg_src.write_text(C_JPEG_HARNESS, encoding="utf-8")
        zsd_src = cls.tmpdir / "zsd_harness.c"
        zsd_src.write_text(C_ZSD_HARNESS, encoding="utf-8")

        cls.lib_jpeg_stock_path = cls.tmpdir / f"libjpeg_stock{ext}"
        cls.lib_jpeg_opt_path = cls.tmpdir / f"libjpeg_opt{ext}"
        cls.lib_zsd_stock_path = cls.tmpdir / f"libzsd_stock{ext}"
        cls.lib_zsd_opt_path = cls.tmpdir / f"libzsd_opt{ext}"

        common_flags = ["-O2", "-shared", "-fPIC", "-Wno-unused-function", "-Wno-unknown-attributes"]
        subprocess.run(
            [cls.cc, *common_flags, "-I", str(stock_inc), str(jpeg_src), "-o", str(cls.lib_jpeg_stock_path)],
            check=True,
        )
        subprocess.run(
            [
                cls.cc,
                *common_flags,
                "-DHARNESS_HAS_DC_ONLY=1",
                "-I",
                str(opt_inc),
                str(jpeg_src),
                "-o",
                str(cls.lib_jpeg_opt_path),
            ],
            check=True,
        )
        subprocess.run(
            [cls.cc, *common_flags, "-I", str(stock_inc), str(zsd_src), "-o", str(cls.lib_zsd_stock_path)],
            check=True,
        )
        subprocess.run(
            [cls.cc, *common_flags, "-I", str(opt_inc), str(zsd_src), "-o", str(cls.lib_zsd_opt_path)],
            check=True,
        )

        cls.jpeg_stock = cls._bind_jpeg_lib(ctypes.CDLL(str(cls.lib_jpeg_stock_path)), has_dc_only=False)
        cls.jpeg_opt = cls._bind_jpeg_lib(ctypes.CDLL(str(cls.lib_jpeg_opt_path)), has_dc_only=True)
        cls.zsd_stock = cls._bind_zsd_lib(ctypes.CDLL(str(cls.lib_zsd_stock_path)))
        cls.zsd_opt = cls._bind_zsd_lib(ctypes.CDLL(str(cls.lib_zsd_opt_path)))

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir_obj.cleanup()

    @staticmethod
    def _bind_jpeg_lib(lib: ctypes.CDLL, *, has_dc_only: bool) -> ctypes.CDLL:
        lib.harness_decode_dc_rgba.argtypes = [
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint32,
            ctypes.c_uint8,
            ctypes.c_int,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint64),
        ]
        lib.harness_decode_dc_rgba.restype = ctypes.c_int
        lib.harness_sizeof_dbl_dc_tmp.argtypes = []
        lib.harness_sizeof_dbl_dc_tmp.restype = ctypes.c_uint32
        lib.harness_sizeof_jdec.argtypes = []
        lib.harness_sizeof_jdec.restype = ctypes.c_uint32
        lib.harness_build_jpeg.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint8,
            ctypes.c_uint16,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.harness_build_jpeg.restype = ctypes.c_void_p
        lib.harness_free_buf.argtypes = [ctypes.c_void_p]
        lib.harness_free_buf.restype = None
        if has_dc_only:
            lib.harness_verify_dc_only_blocks.argtypes = [
                ctypes.c_char_p,
                ctypes.c_uint32,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_uint32),
            ]
            lib.harness_verify_dc_only_blocks.restype = ctypes.c_int
        return lib

    @staticmethod
    def _bind_zsd_lib(lib: ctypes.CDLL) -> ctypes.CDLL:
        lib.zsd_harness_sizeof_ctx.argtypes = []
        lib.zsd_harness_sizeof_ctx.restype = ctypes.c_uint32
        lib.zsd_harness_alloc_ctx.argtypes = []
        lib.zsd_harness_alloc_ctx.restype = ctypes.c_void_p
        lib.zsd_harness_free_ctx.argtypes = [ctypes.c_void_p]
        lib.zsd_harness_free_ctx.restype = None
        lib.zsd_harness_mount_image.argtypes = [
            ctypes.c_char_p,
            ctypes.c_uint64,
            ctypes.c_uint64,
            ctypes.c_uint64,
        ]
        lib.zsd_harness_mount_image.restype = None
        lib.zsd_harness_reset_counters.argtypes = [ctypes.c_int]
        lib.zsd_harness_reset_counters.restype = None
        lib.zsd_harness_get_counters.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
        lib.zsd_harness_get_counters.restype = None
        lib.zsd_harness_scan.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        lib.zsd_harness_scan.restype = ctypes.c_int
        lib.zsd_harness_get_pack_info.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.zsd_harness_get_pack_info.restype = ctypes.c_int
        lib.zsd_harness_read_pack.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.zsd_harness_read_pack.restype = ctypes.c_int
        lib.zsd_harness_reparse_fs.argtypes = [ctypes.c_void_p]
        lib.zsd_harness_reparse_fs.restype = ctypes.c_int
        lib.zsd_harness_step_cluster.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        lib.zsd_harness_step_cluster.restype = ctypes.c_int
        lib.zsd_harness_validate_bundle.argtypes = [
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.zsd_harness_validate_bundle.restype = ctypes.c_int
        lib.zsd_harness_build_pkt.argtypes = [ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p]
        lib.zsd_harness_build_pkt.restype = None
        return lib

    def _build_synth_jpeg(
        self,
        width: int,
        height: int,
        y_hv: int = 0x22,
        dri: int = 0,
        q_scale: int = 1,
        pattern: int = 0,
    ) -> bytes:
        out_len = ctypes.c_uint32(0)
        ptr = self.jpeg_opt.harness_build_jpeg(
            width, height, y_hv, dri, q_scale, pattern, ctypes.byref(out_len)
        )
        self.assertIsNotNone(ptr)
        try:
            return ctypes.string_at(ptr, out_len.value)
        finally:
            self.jpeg_opt.harness_free_buf(ptr)

    def _decode_rgba(
        self,
        lib: ctypes.CDLL,
        jpg_bytes: bytes,
        dst_w: int = 240,
        dst_h: int = 160,
        stride_px: int | None = None,
        alpha: int = 255,
        single_handle: bool = False,
        max_chunk: int = 0,
    ) -> tuple[int, ctypes.Array, tuple[int, ...]]:
        if stride_px is None:
            stride_px = dst_w
        total_words = max(1, stride_px * max(1, dst_h))
        out = (ctypes.c_uint32 * total_words)(*([0xDEADBEEF] * total_words))
        stats = (ctypes.c_uint64 * 6)()
        rc = lib.harness_decode_dc_rgba(
            jpg_bytes,
            len(jpg_bytes),
            out,
            dst_w,
            dst_h,
            stride_px,
            alpha,
            1 if single_handle else 0,
            max_chunk,
            stats,
        )
        # Verify zero leaked anonymous mmap bytes and zero unclosed file handles!
        self.assertEqual(stats[0], stats[1], "Mismatch between fs.open and fs.close calls")
        self.assertEqual(stats[4], 0, "Anonymous mmap memory leak detected")
        return rc, out, tuple(int(x) for x in stats)

    def _assert_bit_exact_parity(
        self,
        jpg_bytes: bytes,
        label: str,
        dims: tuple[tuple[int, int, int, int], ...] = (
            (240, 160, 240, 255),
            (320, 240, 336, 140),
        ),
    ) -> None:
        for dst_w, dst_h, stride_px, alpha in dims:
            rc_s, px_s, _ = self._decode_rgba(
                self.jpeg_stock, jpg_bytes, dst_w, dst_h, stride_px, alpha
            )
            rc_o, px_o, _ = self._decode_rgba(
                self.jpeg_opt, jpg_bytes, dst_w, dst_h, stride_px, alpha
            )
            self.assertEqual(rc_s, rc_o, f"{label}: return code mismatch ({rc_s} != {rc_o})")
            self.assertEqual(
                bytes(px_s),
                bytes(px_o),
                f"{label} ({dst_w}x{dst_h} stride={stride_px} alpha={alpha}): RGBA mismatch!",
            )

    # -------------------------------------------------------------------------
    # 1. Payload Safety & Struct Memory Budget Checks
    # -------------------------------------------------------------------------
    def test_payload_untouched_and_memory_budgets(self) -> None:
        r = subprocess.run(
            ["git", "diff", "payload/"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(r.stdout, "", "payload/ directory MUST NOT be modified!")

        dc_tmp_sz = self.jpeg_opt.harness_sizeof_dbl_dc_tmp()
        jdec_sz_stock = self.jpeg_stock.harness_sizeof_jdec()
        jdec_sz_opt = self.jpeg_opt.harness_sizeof_jdec()
        zsd_ctx_sz = self.zsd_opt.zsd_harness_sizeof_ctx()

        self.assertLessEqual(dc_tmp_sz, 65536, f"dbl_dc_tmp too large: {dc_tmp_sz}")
        self.assertLessEqual(jdec_sz_opt - jdec_sz_stock, 64, "struct jdec must stay lean!")
        self.assertLessEqual(zsd_ctx_sz, 4096, f"zvc_sd_ctx exceeds LP_SD_BUF_BYTES=4096: {zsd_ctx_sz}")

    # -------------------------------------------------------------------------
    # 2. 100% Bit-Exact RGBA Parity on Sample Images & Synthetic JPEG Variants
    # -------------------------------------------------------------------------
    def test_sample_repo_jpegs_bit_exact_parity(self) -> None:
        for img_path in SAMPLE_IMAGES:
            self.assertTrue(img_path.is_file(), f"Missing sample image: {img_path}")
            data = img_path.read_bytes()
            self._assert_bit_exact_parity(
                data,
                img_path.name,
                dims=(
                    (240, 160, 240, 255),
                    (240, 160, 256, 96),
                    (320, 240, 320, 140),
                    (640, 480, 640, 255),
                    (113, 77, 120, 200),
                    (1080, 180, 1088, 255),  # exercises dst_w > 1024 non-LUT stepping path too!
                ),
            )
            # Also verify block-by-block jdec_decode_block_dc_only parity (with and without ac_skip LUT)
            for use_lut in (0, 1):
                blocks = ctypes.c_uint32(0)
                brc = self.jpeg_opt.harness_verify_dc_only_blocks(
                    data, len(data), use_lut, ctypes.byref(blocks)
                )
                self.assertEqual(brc, 0, f"{img_path.name} dc_only block mismatch (lut={use_lut})")
                self.assertGreater(blocks.value, 1000)

    def test_synthetic_subsampling_dri_bytestuffing_odd_and_corrupt_parity(self) -> None:
        cases = [
            ("420_even", 640, 480, 0x22, 0, 1, 0),
            ("422_sony", 640, 480, 0x21, 0, 1, 0),
            ("444_full", 512, 384, 0x11, 0, 1, 0),
            ("420_dri_1", 320, 240, 0x22, 1, 1, 1),    # RST0..7 every single MCU!
            ("422_dri_7", 480, 320, 0x21, 7, 1, 1),    # prime restart interval across rows
            ("444_dri_13", 336, 224, 0x11, 13, 1, 1),  # 4:4:4 with DRI + high-freq
            ("byte_stuffed_hf", 512, 384, 0x22, 0, 1, 1),
            ("odd_333x221_420", 333, 221, 0x22, 0, 1, 1),
            ("odd_257x193_422", 257, 193, 0x21, 5, 1, 0),
            ("odd_71x53_444", 71, 53, 0x11, 3, 1, 1),
        ]
        saw_ff00_count = 0
        saw_rst_markers = set()
        for name, w, h, y_hv, dri, qs, pat in cases:
            jpg = self._build_synth_jpeg(w, h, y_hv=y_hv, dri=dri, q_scale=qs, pattern=pat)
            if name == "byte_stuffed_hf":
                saw_ff00_count = jpg.count(b"\xff\x00")
            if dri > 0:
                for m in range(0xD0, 0xD8):
                    if bytes([0xFF, m]) in jpg:
                        saw_rst_markers.add(m)
            self._assert_bit_exact_parity(jpg, name)
            # Also test small short-read chunks (517 bytes per fs.read) to stress buffer boundaries
            rc_s, px_s, _ = self._decode_rgba(self.jpeg_stock, jpg, 240, 160, max_chunk=517)
            rc_o, px_o, _ = self._decode_rgba(self.jpeg_opt, jpg, 240, 160, max_chunk=517)
            self.assertEqual(rc_s, 0)
            self.assertEqual(rc_o, 0)
            self.assertEqual(bytes(px_s), bytes(px_o), f"{name}: chunked read mismatch")

        self.assertGreater(saw_ff00_count, 20, "High-freq test JPEG must contain 0xFF00 byte-stuffing")
        self.assertEqual(saw_rst_markers, set(range(0xD0, 0xD8)), "All RST0..RST7 markers must be exercised")

        # Corrupt and truncated JPEGs: exact parity with stock b3fcd71
        valid_jpg = self._build_synth_jpeg(400, 300, y_hv=0x22, dri=0, q_scale=1, pattern=1)
        corrupt_cases = [
            ("empty", b""),
            ("bad_soi", b"NOT_A_JPEG_HEADER_1234567890"),
            ("only_soi_eoi", b"\xff\xd8\xff\xd9"),
            ("trunc_header_30b", valid_jpg[:30]),
            ("trunc_scan_25pct", valid_jpg[: len(valid_jpg) // 4]),
            ("trunc_scan_60pct", valid_jpg[: (len(valid_jpg) * 3) // 5]),
            ("trunc_scan_90pct", valid_jpg[: (len(valid_jpg) * 9) // 10]),
        ]
        for cname, cbytes in corrupt_cases:
            self._assert_bit_exact_parity(cbytes, f"corrupt_{cname}")

    # -------------------------------------------------------------------------
    # 3. Sony EXIF APP1 Embedded Preview Fast Path & Fallback Proofs
    # -------------------------------------------------------------------------
    def test_sony_app1_embedded_preview_fast_path_and_fallbacks(self) -> None:
        # 24 MP (6000x4000) Sony 4:2:2 main JPEG (Q93) + matching 1616x1080 embedded preview
        main_24mp = self._build_synth_jpeg(6000, 4000, y_hv=0x21, dri=0, q_scale=1, pattern=0)
        prev_1616 = self._build_synth_jpeg(1616, 1080, y_hv=0x22, dri=0, q_scale=4, pattern=0)
        self.assertLess(len(prev_1616), 60000, "1616x1080 preview should fit inside standard 64KB APP1")

        # Full-scan reference on APP1-less 24 MP main JPEG (must be 100% bit-exact vs stock!)
        rc_ref_s, px_ref_s, st_ref_s = self._decode_rgba(self.jpeg_stock, main_24mp, 240, 160)
        rc_ref_o, px_ref_o, st_ref_o = self._decode_rgba(self.jpeg_opt, main_24mp, 240, 160)
        self.assertEqual(rc_ref_s, 0)
        self.assertEqual(rc_ref_o, 0)
        self.assertEqual(bytes(px_ref_s), bytes(px_ref_o), "24MP APP1-less full scan must be 100% bit-exact!")

        # Variant A: Sony Little-Endian ("II") IFD1 embedded 1616x1080 preview inside 64KB APP1
        sony_jpg_le = _wrap_exif_app1(main_24mp, prev_1616, little_endian=True, in_ifd1=True)
        rc_app1, px_app1, st_app1 = self._decode_rgba(self.jpeg_opt, sony_jpg_le, 240, 160)
        self.assertEqual(rc_app1, 0)
        psnr_240 = _rgba_psnr_db(px_ref_s, px_app1, 240 * 160)
        self.assertGreater(psnr_240, 35.0, f"Expected PSNR > 35 dB on 240x160, got {psnr_240:.2f} dB")
        # Must read only the header window, NOT the full 24MP scan!
        self.assertLess(st_app1[3], 96 * 1024, f"Expected <96KB read on in-APP1 fast path, got {st_app1[3]}")
        self.assertGreater(st_ref_s[3], st_app1[3] * 10, "24MP full scan should read >10x more bytes than APP1 fast path")

        # Also verify 320x240 HUD/preview target & Big-Endian ("MM") IFD0 + external (>64KB offset) preview
        rc_ref_320, px_ref_320, _ = self._decode_rgba(self.jpeg_stock, main_24mp, 320, 240)
        self.assertEqual(rc_ref_320, 0)

        sony_jpg_mm_ext = _wrap_exif_app1(
            main_24mp, prev_1616, little_endian=False, in_ifd1=True, external_after_app1=True
        )
        for single_h in (False, True):
            rc_ext, px_ext, _ = self._decode_rgba(
                self.jpeg_opt, sony_jpg_mm_ext, 320, 240, single_handle=single_h
            )
            self.assertEqual(rc_ext, 0)
            psnr_320 = _rgba_psnr_db(px_ref_320, px_ext, 320 * 240)
            self.assertGreater(psnr_320, 35.0, f"Expected PSNR > 35 dB on 320x240, got {psnr_320:.2f} dB")

        # Interleaved benchmark: stock b3fcd71 vs optimized on 24MP Sony APP1 JPEG (and APP1-less 24MP)
        for _ in range(2):
            self._decode_rgba(self.jpeg_stock, sony_jpg_le, 240, 160)
            self._decode_rgba(self.jpeg_opt, sony_jpg_le, 240, 160)
        t_stock_app1, t_opt_app1 = [], []
        for r in range(7):
            if r % 2 == 0:
                t0 = time.perf_counter()
                self._decode_rgba(self.jpeg_stock, sony_jpg_le, 240, 160)
                t_stock_app1.append((time.perf_counter() - t0) * 1000.0)
                t0 = time.perf_counter()
                self._decode_rgba(self.jpeg_opt, sony_jpg_le, 240, 160)
                t_opt_app1.append((time.perf_counter() - t0) * 1000.0)
            else:
                t0 = time.perf_counter()
                self._decode_rgba(self.jpeg_opt, sony_jpg_le, 240, 160)
                t_opt_app1.append((time.perf_counter() - t0) * 1000.0)
                t0 = time.perf_counter()
                self._decode_rgba(self.jpeg_stock, sony_jpg_le, 240, 160)
                t_stock_app1.append((time.perf_counter() - t0) * 1000.0)
        self.assertGreater(
            statistics.median(t_stock_app1) / max(0.001, statistics.median(t_opt_app1)),
            5.0,
            "Sony APP1 24MP fast path should be >5x faster than stock full 24MP scan",
        )

        # Fallback Proofs (using a faster 1920x1280 main JPEG where dc_w=240*1? Wait: for dst=240x160,
        # dc_w > 480 && dc_h > 320 requires >= 3856x2576; use main_24mp so dc_w=750>480, dc_h=500>320!)
        expected_main_bytes = bytes(px_ref_s)

        # Fallback 1: Tiny 160x120 thumbnail (< 240x160 target)
        tiny_160 = self._build_synth_jpeg(160, 120, y_hv=0x22, q_scale=2, pattern=0)
        jpg_tiny = _wrap_exif_app1(main_24mp, tiny_160, little_endian=True, in_ifd1=True)
        rc_f1, px_f1, _ = self._decode_rgba(self.jpeg_opt, jpg_tiny, 240, 160)
        self.assertEqual(rc_f1, 0)
        self.assertEqual(bytes(px_f1), expected_main_bytes, "Tiny 160x120 APP1 must fall back bit-exactly!")

        # Fallback 2: Progressive SOF2 (0xFFC2) embedded preview
        sof2_prev = bytearray(prev_1616)
        sof0_idx = sof2_prev.find(b"\xff\xc0\x00\x11\x08")
        self.assertGreater(sof0_idx, 0)
        sof2_prev[sof0_idx + 1] = 0xC2  # mutate SOF0 -> SOF2 Progressive
        jpg_sof2 = _wrap_exif_app1(main_24mp, bytes(sof2_prev), little_endian=True, in_ifd1=True)
        rc_f2, px_f2, _ = self._decode_rgba(self.jpeg_opt, jpg_sof2, 240, 160)
        self.assertEqual(rc_f2, 0)
        self.assertEqual(bytes(px_f2), expected_main_bytes, "Progressive SOF2 APP1 must fall back bit-exactly!")

        # Fallback 3a: Truncated preview (missing EOI / cut in half)
        jpg_trunc_a = _wrap_exif_app1(main_24mp, prev_1616[: len(prev_1616) // 2], little_endian=True)
        rc_f3a, px_f3a, _ = self._decode_rgba(self.jpeg_opt, jpg_trunc_a, 240, 160)
        self.assertEqual(rc_f3a, 0)
        self.assertEqual(bytes(px_f3a), expected_main_bytes, "Truncated APP1 (no EOI) must fall back bit-exactly!")

        # Fallback 3b: Truncated entropy stream with fake FF D9 slapped on early!
        jpg_trunc_b = _wrap_exif_app1(
            main_24mp, prev_1616[:1200] + b"\xff\xd9", little_endian=True
        )
        rc_f3b, px_f3b, _ = self._decode_rgba(self.jpeg_opt, jpg_trunc_b, 240, 160)
        self.assertEqual(rc_f3b, 0)
        self.assertEqual(bytes(px_f3b), expected_main_bytes, "Early-EOI corrupt APP1 must fall back bit-exactly!")

        # Fallback 3c: Lying JPEGInterchangeFormatLength (off + len > file_size!)
        jpg_oob_len = _wrap_exif_app1(
            main_24mp,
            prev_1616,
            little_endian=True,
            external_after_app1=True,
            jif_len_override=len(prev_1616) + 50000,
        )
        rc_f3c, px_f3c, _ = self._decode_rgba(self.jpeg_opt, jpg_oob_len, 240, 160)
        self.assertEqual(rc_f3c, 0)
        self.assertEqual(bytes(px_f3c), expected_main_bytes, "off+len > file_size must fall back bit-exactly!")

        # Fallback 4: Out-of-bounds IFD offsets, 32-bit wrap overflow, and cyclic IFD chain
        for label, kw in (
            ("oob_ifd0", {"ifd0_override": 0x00F00000}),
            ("oob_ifd1", {"next_ifd_override": 0x7FFFFFF0}),
            ("cyclic_ifd_no_preview", {"in_ifd1": True, "next_ifd_override": 8}),
            ("wrap_jif_off", {"jif_off_override": 0xFFFFFFF8}),
            ("oob_jif_off", {"jif_off_override": len(main_24mp) + 200000}),
        ):
            bad_jpg = _wrap_exif_app1(main_24mp, prev_1616, **kw)
            rc_bad, px_bad, _ = self._decode_rgba(self.jpeg_opt, bad_jpg, 240, 160)
            self.assertEqual(rc_bad, 0, f"{label}: unexpected rc={rc_bad}")
            self.assertEqual(bytes(px_bad), expected_main_bytes, f"{label}: must fall back bit-exactly!")

    # -------------------------------------------------------------------------
    # 4. zvc_sd.h FAT32 & exFAT Sector Cache + Card Swap + Branchless Validate
    # -------------------------------------------------------------------------
    def _run_sd_suite_on_image(
        self, img: bytes, fat_lba0: int, fat_lba1: int, expected_bundles: list[tuple[str, bytes]]
    ) -> tuple[int, int]:
        """Compare stock vs optimized zvc_sd.h on a disk image; return (stock_fat_reads, opt_fat_reads)."""
        results = {}
        for tag, lib in (("stock", self.zsd_stock), ("opt", self.zsd_opt)):
            lib.zsd_harness_mount_image(img, len(img), fat_lba0, fat_lba1)
            lib.zsd_harness_reset_counters(-1)
            ctx = lib.zsd_harness_alloc_ctx()
            self.assertIsNotNone(ctx)
            try:
                diag = ctypes.c_uint32(0)
                cnt = lib.zsd_harness_scan(ctx, ctypes.byref(diag))
                self.assertEqual(cnt, len(expected_bundles), f"{tag}: pack_count mismatch")
                packs_meta = []
                packs_data = []
                for i in range(cnt):
                    nbuf = ctypes.create_string_buffer(32)
                    meta = (ctypes.c_uint32 * 4)()
                    self.assertEqual(lib.zsd_harness_get_pack_info(ctx, i, nbuf, meta), 0)
                    packs_meta.append((nbuf.value.decode("utf-8"), tuple(int(x) for x in meta)))

                    obuf = ctypes.create_string_buffer(40960)
                    olen = ctypes.c_uint32(0)
                    self.assertEqual(
                        lib.zsd_harness_read_pack(ctx, i, obuf, 38832, ctypes.byref(olen)), 0
                    )
                    raw = obuf.raw[: olen.value]
                    vcnt = ctypes.c_uint32(0)
                    vcrc = ctypes.c_uint32(0)
                    self.assertEqual(
                        lib.zsd_harness_validate_bundle(raw, len(raw), ctypes.byref(vcnt), ctypes.byref(vcrc)),
                        0,
                    )
                    pkt = ctypes.create_string_buffer(2048)
                    lib.zsd_harness_build_pkt(raw[20:], 0, pkt)
                    packs_data.append((raw, vcnt.value, vcrc.value, pkt.raw))

                ctrs = (ctypes.c_uint64 * 3)()
                lib.zsd_harness_get_counters(ctrs)
                results[tag] = (diag.value, packs_meta, packs_data, tuple(int(x) for x in ctrs))
            finally:
                lib.zsd_harness_free_ctx(ctx)

        self.assertEqual(results["stock"][0], results["opt"][0], "diag_code mismatch")
        self.assertEqual(results["stock"][1], results["opt"][1], "pack metadata mismatch")
        self.assertEqual(results["stock"][2], results["opt"][2], "pack payload/pkt mismatch")
        for idx, (exp_name, exp_bytes) in enumerate(expected_bundles):
            self.assertEqual(results["opt"][1][idx][0], exp_name)
            self.assertEqual(results["opt"][2][idx][0], exp_bytes)

        return results["stock"][3][1], results["opt"][3][1]

    def test_fat32_and_exfat_sector_cache_and_card_swap(self) -> None:
        # 1. FAT32 spc=8 (4KB clusters): 6 x 18-slot packs (10 clusters = 9 FAT hops each)
        #    plus 1 pack crossing FAT sector 0 -> 1 boundary (clusters 123..132)
        bundles_fat32 = []
        fat32_specs = []
        cur_clu = 10
        for i in range(6):
            b = _build_zvlook_bundle(18, seed=10 + i)
            name = f"CINE_PACK_{i + 1:02d}.BIN"
            if i < 5:
                clus = list(range(cur_clu, cur_clu + 10))
                cur_clu += 11
            else:
                clus = list(range(123, 133))  # crosses FAT sector 0 (0..127) -> sector 1 (128..255)!
            bundles_fat32.append((name, b))
            fat32_specs.append((name, b, clus))

        fat32_img, fat0, fat1 = _build_fat32_image(fat32_specs, spc=8)
        stock_fat_reads, opt_fat_reads = self._run_sd_suite_on_image(
            fat32_img, fat0, fat1, bundles_fat32
        )
        # Stock does 2 (dir hops) + 6 * 9 (file hops) = 56+ FAT reads; opt does only 3 (sec0 -> sec1)!
        self.assertGreaterEqual(stock_fat_reads / max(1, opt_fat_reads), 12.0)

        # Single 18-slot pack at spc=8 (9x fewer: 9 -> 1) and spc=1 (75x fewer: 75 -> 1)
        b18 = _build_zvlook_bundle(18, seed=99)
        img_spc8, f8_0, f8_1 = _build_fat32_image(
            [("SINGLE8.BIN", b18, list(range(10, 20)))], spc=8, zvc_dir_clusters=[3]
        )
        s8, o8 = self._run_sd_suite_on_image(img_spc8, f8_0, f8_1, [("SINGLE8.BIN", b18)])
        self.assertEqual(s8, 9)
        self.assertEqual(o8, 1)  # 9.0x fewer!

        img_spc1, f1_0, f1_1 = _build_fat32_image(
            [("SINGLE1.BIN", b18, list(range(10, 86)))], spc=1, zvc_dir_clusters=[3]
        )
        s1, o1 = self._run_sd_suite_on_image(img_spc1, f1_0, f1_1, [("SINGLE1.BIN", b18)])
        self.assertEqual(s1, 75)
        self.assertEqual(o1, 1)  # 75.0x fewer!

        # 2. exFAT image with both FAT-chained (no_chain=False) and contiguous (no_chain=True) packs
        b_ex1 = _build_zvlook_bundle(18, seed=201)
        b_ex2 = _build_zvlook_bundle(18, seed=202)
        b_ex3 = _build_zvlook_bundle(12, seed=203)
        exfat_img, ef0, ef1 = _build_exfat_image(
            [
                ("EXFAT_CHAIN_A.BIN", b_ex1, [10, 12, 14, 16, 18, 20, 22, 24, 26, 28], False),
                ("EXFAT_CHAIN_B.BIN", b_ex2, [30, 31, 32, 33, 34, 35, 36, 37, 38, 39], False),
                ("EXFAT_CONTIG.BIN", b_ex3, list(range(50, 57)), True),
            ]
        )
        sex, oex = self._run_sd_suite_on_image(
            exfat_img,
            ef0,
            ef1,
            [("EXFAT_CHAIN_A.BIN", b_ex1), ("EXFAT_CHAIN_B.BIN", b_ex2), ("EXFAT_CONTIG.BIN", b_ex3)],
        )
        self.assertEqual(sex, 18)  # 9 + 9 FAT reads for the two chained 18-slot packs
        self.assertEqual(oex, 1)   # 18.0x fewer!

        # 3. Card-swap cache invalidation test across zsd_parse_fs (identical part_lba & fat_lba!)
        card_a_bundle = _build_zvlook_bundle(4, seed=11)
        card_b_bundle = _build_zvlook_bundle(4, seed=22)
        self.assertNotEqual(card_a_bundle, card_b_bundle)
        # Card A chains cluster 10 -> 11 -> 12; Card B chains cluster 10 -> 25 -> 40 at SAME FAT LBA!
        img_a, fa0, fa1 = _build_fat32_image(
            [("SWAP.BIN", card_a_bundle, [10, 11, 12])], spc=8, zvc_dir_clusters=[3]
        )
        img_b, fb0, fb1 = _build_fat32_image(
            [("SWAP.BIN", card_b_bundle, [10, 25, 40])], spc=8, zvc_dir_clusters=[3]
        )
        self.assertEqual(fa0, fb0)

        ctx = self.zsd_opt.zsd_harness_alloc_ctx()
        try:
            self.zsd_opt.zsd_harness_mount_image(img_a, len(img_a), fa0, fa1)
            diag = ctypes.c_uint32(0)
            self.assertEqual(self.zsd_opt.zsd_harness_scan(ctx, ctypes.byref(diag)), 1)
            obuf = ctypes.create_string_buffer(16384)
            olen = ctypes.c_uint32(0)
            self.assertEqual(
                self.zsd_opt.zsd_harness_read_pack(ctx, 0, obuf, 16384, ctypes.byref(olen)), 0
            )
            self.assertEqual(obuf.raw[: olen.value], card_a_bundle)

            # Swap underlying SD card to Card B and call zsd_parse_fs (must invalidate fat_cached_lba!)
            self.zsd_opt.zsd_harness_mount_image(img_b, len(img_b), fb0, fb1)
            self.assertEqual(self.zsd_opt.zsd_harness_reparse_fs(ctx), 0)
            self.assertEqual(
                self.zsd_opt.zsd_harness_read_pack(ctx, 0, obuf, 16384, ctypes.byref(olen)), 0
            )
            self.assertEqual(
                obuf.raw[: olen.value],
                card_b_bundle,
                "Stale FAT sector cache survived zsd_parse_fs card swap!",
            )

            # Also verify transient FAT read error (-EIO) invalidates fat_cached_lba cleanly
            clu = ctypes.c_uint32(130)  # triggers read of FAT sector 1
            self.zsd_opt.zsd_harness_reset_counters(1)  # fail 1st FAT read with clobbered fat_buf
            self.assertNotEqual(self.zsd_opt.zsd_harness_step_cluster(ctx, ctypes.byref(clu)), 0)
            # Subsequent read of previously cached FAT sector 0 (cluster 10 -> 25) MUST re-read, not use clobber!
            self.zsd_opt.zsd_harness_reset_counters(-1)
            clu = ctypes.c_uint32(10)
            self.assertEqual(self.zsd_opt.zsd_harness_step_cluster(ctx, ctypes.byref(clu)), 0)
            self.assertEqual(clu.value, 25)
        finally:
            self.zsd_opt.zsd_harness_free_ctx(ctx)

    def test_branchless_zvc_bundle_validate_parity(self) -> None:
        base = bytearray(_build_zvlook_bundle(3, seed=77))

        def resign_rec_and_file(buf: bytearray, slot: int) -> bytes:
            roff = 20 + slot * 2156
            rcrc = _crc32_zvlook(bytes(buf[roff : roff + 2152]))
            struct.pack_into("<I", buf, roff + 2152, rcrc)
            fcrc = _crc32_zvlook(bytes(buf[:-4]))
            struct.pack_into("<I", buf, len(buf) - 4, fcrc)
            return bytes(buf)

        # Boundary valid values: gamma=1023, grid=0x007f7f7f
        valid_edge = bytearray(base)
        struct.pack_into("<I", valid_edge, 20 + 148 + 0 * 4, 1023)
        struct.pack_into("<I", valid_edge, 20 + 148 + 95 * 4, 1023)
        struct.pack_into("<I", valid_edge, 20 + 532 + 0 * 4, 0x007F7F7F)
        struct.pack_into("<I", valid_edge, 20 + 532 + 404 * 4, 0x007F7F7F)
        mutations = [("valid_edge", resign_rec_and_file(valid_edge, 0), 0)]

        # Out-of-range gamma values (> 1023u) at first, middle, last index
        for g_idx, bad_g in ((0, 1024), (47, 2048), (95, 0x80000000)):
            m = bytearray(base)
            struct.pack_into("<I", m, 20 + 2156 + 148 + g_idx * 4, bad_g)
            mutations.append((f"bad_gamma_{g_idx}_{bad_g}", resign_rec_and_file(m, 1), -8))

        # Out-of-range grid values (& ~0x007f7f7fu) at first, middle, last index across all 4 bytes
        for q_idx, bad_q in (
            (0, 0x00000080),
            (135, 0x00008000),
            (270, 0x00800000),
            (404, 0x01000000),
            (404, 0x80000000),
        ):
            m = bytearray(base)
            struct.pack_into("<I", m, 20 + 2 * 2156 + 532 + q_idx * 4, bad_q)
            mutations.append((f"bad_grid_{q_idx}_{bad_q:#x}", resign_rec_and_file(m, 2), -8))

        for label, blob, exp_rc in mutations:
            cs, crcs = ctypes.c_uint32(0), ctypes.c_uint32(0)
            co, crco = ctypes.c_uint32(0), ctypes.c_uint32(0)
            rc_s = self.zsd_stock.zsd_harness_validate_bundle(
                blob, len(blob), ctypes.byref(cs), ctypes.byref(crcs)
            )
            rc_o = self.zsd_opt.zsd_harness_validate_bundle(
                blob, len(blob), ctypes.byref(co), ctypes.byref(crco)
            )
            self.assertEqual(rc_s, exp_rc, f"{label}: unexpected stock rc={rc_s}")
            self.assertEqual(rc_o, exp_rc, f"{label}: optimized rc={rc_o} != {exp_rc}")
            if exp_rc == 0:
                self.assertEqual(cs.value, co.value)
                self.assertEqual(crcs.value, crco.value)

    # -------------------------------------------------------------------------
    # 5. ARMv7 Cortex-A5 Freestanding Thumb-2 Cross-Compile & Relocation Check
    # -------------------------------------------------------------------------
    def test_armv7_cortex_a5_freestanding_cross_compile(self) -> None:
        clang_bin = shutil.which("clang")
        self.assertIsNotNone(clang_bin, "clang is required for ARMv7 cross-compile check")

        arm_flags = [
            clang_bin,
            "--target=armv7a-linux-gnueabi",
            "-mthumb",
            "-mcpu=cortex-a5",
            "-mfloat-abi=soft",
            "-fpie",
            "-fvisibility=hidden",
            "-Os",
            "-ffreestanding",
            "-fno-builtin",
            "-nostdlib",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wno-unused-parameter",
            "-Wno-unused-function",
            "-DA7C_FW_203=1",
            "-I",
            str(FW_INC_DIR),
        ]

        with tempfile.TemporaryDirectory(prefix="abaycine_armv7_") as arm_td:
            arm_dir = Path(arm_td)

            # 1. Verify standalone headers compile cleanly with -x c -Werror
            for hdr in ("dbl_jpeg.h", "zvc_sd.h"):
                out_o = arm_dir / f"{hdr}.o"
                r = subprocess.run(
                    [*arm_flags, "-x", "c", "-c", str(FW_INC_DIR / hdr), "-o", str(out_o)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r.returncode, 0, f"ARMv7 header {hdr} failed:\n{r.stderr}")

            # 2. Compile ALL firmware_src/src/*.c into temp dir outside repo
            c_files = sorted(Path(p) for p in glob.glob(str(FW_SRC_DIR / "*.c")))
            self.assertEqual(len(c_files), 8)
            forbidden_relocs = {
                2: "R_ARM_ABS32",
                21: "R_ARM_GLOB_DAT",
                22: "R_ARM_JUMP_SLOT",
                26: "R_ARM_GOT_BREL",
                27: "R_ARM_PLT32",
                38: "R_ARM_TARGET1",
                96: "R_ARM_GOT_PREL",
            }
            for cf in c_files:
                out_o = arm_dir / f"{cf.stem}.o"
                r = subprocess.run(
                    [*arm_flags, "-c", str(cf), "-o", str(out_o)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r.returncode, 0, f"ARMv7 compile failed for {cf.name}:\n{r.stderr}")
                elf = out_o.read_bytes()
                self.assertEqual(elf[:4], b"\x7fELF")
                self.assertEqual(elf[4], 1, "Expected ELFCLASS32")
                e_machine = struct.unpack_from("<H", elf, 18)[0]
                self.assertEqual(e_machine, 40, "Expected EM_ARM (40)")

                # Verify cine_double.o and cine_lookpicker.o emit zero forbidden SMOD v2 relocations
                if cf.name in ("cine_double.c", "cine_lookpicker.c"):
                    e_shoff = struct.unpack_from("<I", elf, 32)[0]
                    e_shentsize, e_shnum = struct.unpack_from("<HH", elf, 46)
                    bad_found = []
                    for si in range(e_shnum):
                        sh = elf[e_shoff + si * e_shentsize : e_shoff + (si + 1) * e_shentsize]
                        sh_type, _, _, sh_offset, sh_size, _, _, _, sh_entsize = struct.unpack_from(
                            "<9I", sh, 4
                        )
                        if sh_type in (4, 9) and sh_entsize:
                            for off in range(sh_offset, sh_offset + sh_size, sh_entsize):
                                _, r_info = struct.unpack_from("<II", elf, off)
                                rtype = r_info & 0xFF
                                if rtype in forbidden_relocs:
                                    bad_found.append(forbidden_relocs[rtype])
                    self.assertEqual(
                        bad_found, [], f"{cf.name} emitted forbidden SMOD v2 relocations: {bad_found}"
                    )


if __name__ == "__main__":
    unittest.main()
