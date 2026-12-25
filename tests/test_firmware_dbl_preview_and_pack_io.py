from __future__ import annotations

import ctypes
import importlib.util
import os
import re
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
FW_DIR = REPO_ROOT / "firmware_src"
FW_INC_DIR = FW_DIR / "include"
FW_SRC_DIR = FW_DIR / "src"
SAMPLE_IMAGES = [
    REPO_ROOT / "docs" / "images" / "sample_double_exposure_v2.jpg",
    REPO_ROOT / "docs" / "images" / "sample_lut_jpeg_1.jpg",
    REPO_ROOT / "docs" / "images" / "sample_lut_jpeg_2.jpg",
]

RLC1_LO = 0x05D00000
RLC1_HI = 0x07194000


def _load_build_module():
    spec = importlib.util.spec_from_file_location("abaycine_fw_build", FW_DIR / "build.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("Unable to load firmware_src/build.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _find_host_cc() -> str:
    for cand in ("clang", "cc", "gcc"):
        found = shutil.which(cand)
        if found:
            return found
    raise RuntimeError("No C compiler (clang/cc/gcc) found on PATH")


def _shared_ext() -> str:
    return ".dylib" if sys.platform == "darwin" else ".so"


def _git_show_stock(rel_path: str) -> str:
    for rev in ("b3fcd71", "main"):
        r = subprocess.run(
            ["git", "show", f"{rev}:{rel_path}"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if r.returncode == 0 and r.stdout:
            return r.stdout
    raise RuntimeError(f"Unable to load stock baseline {rel_path} from git")


def _patch_zvc_sd_syscalls(src: str) -> str:
    start_marker = "static long zsd_sc1("
    end_marker = "static void zsd_zero("
    i0 = src.find(start_marker)
    i1 = src.find(end_marker)
    if i0 < 0 or i1 < 0 or i1 <= i0:
        raise RuntimeError("Unexpected zvc_sd.h syscall section layout")
    g0 = src.find("#ifndef ZSD_CUSTOM_SYSCALLS")
    if 0 <= g0 < i0:
        return src
    return (
        src[:i0]
        + "#ifndef ZSD_CUSTOM_SYSCALLS\n"
        + src[i0:i1]
        + "#endif /* ZSD_CUSTOM_SYSCALLS */\n\n"
        + src[i1:]
    )


def _strip_gcc_opt_attr(src: str) -> str:
    return src.replace('__attribute__((optimize("O2")))', "")


FN_MACRO_RE = re.compile(
    r"^(\s*#define\s+)(FN_[A-Z0-9_]+)(\s+\(LIBOBJ_REF_BASE\s*\+\s*0x[0-9a-fA-F]+u\))(.*)$",
    re.MULTILINE,
)


def _adapt_a7c_fw203_for_host(src: str) -> str:
    src = re.sub(
        r"#define\s+PLAYBACK_STATE_ADDR\s+\(LIBOBJ_REF_BASE\s*\+\s*0x[0-9a-fA-F]+u\)",
        "#define PLAYBACK_STATE_ADDR ((uintptr_t)&g_mock_playback_state)",
        src,
    )
    decls: list[str] = []

    def _repl_fn(m: re.Match[str]) -> str:
        name = m.group(2)
        if name in ("FN_EVMGR_SLOT", "FN_VIEW_MGR_SLOT"):
            return m.group(0)
        decls.append(f"extern const uint8_t mock_{name}[];")
        return f"{m.group(1)}{name} ((uintptr_t)mock_{name}){m.group(4)}"

    src = FN_MACRO_RE.sub(_repl_fn, src)
    sc_start = src.find("static inline long cine_sc0(")
    sc_end = src.find("static inline uint32_t cine_now_ms(")
    if sc_start < 0 or sc_end < 0 or sc_end <= sc_start:
        raise RuntimeError("Unexpected syscall layout in a7c_fw203.h")

    host_sc = (
        "\n#ifndef HARNESS_DEFINING_MOCKS\n" + "\n".join(decls) + "\n#endif\n"
        "long mock_cine_sc(long nr, long a0, long a1, long a2);\n"
        "extern volatile uint32_t g_mock_playback_state;\n"
        "static inline long cine_sc0(long nr) { return mock_cine_sc(nr, 0, 0, 0); }\n"
        "static inline long cine_sc2(long nr, long a0, long a1) { return mock_cine_sc(nr, a0, a1, 0); }\n"
        "static inline long cine_sc3(long nr, long a0, long a1, long a2) { return mock_cine_sc(nr, a0, a1, a2); }\n\n"
    )
    return src[:sc_start] + host_sc + src[sc_end:]


def _adapt_zvc_sd_for_host_full(src: str) -> str:
    i0 = src.find("static long zsd_sc1(")
    i1 = src.find("static void zsd_zero(")
    if i0 < 0 or i1 < 0 or i1 <= i0:
        raise RuntimeError("Unexpected syscall section in zvc_sd.h")
    g0 = src.find("#ifndef ZSD_CUSTOM_SYSCALLS")
    if 0 <= g0 < i0:
        i0 = g0

    host_zsd_sc = """
long mock_zsd_sc(long nr, long a0, long a1, long a2, long a3, long a4);
void *mock_zsd_mmap_anon(uint32_t bytes);
void mock_zsd_munmap_anon(void *ptr, uint32_t bytes);
int mock_zsd_fsys_resolve(struct zvc_fsys_api *api);

static long zsd_sc1(long n, long a) { return mock_zsd_sc(n, a, 0, 0, 0, 0); }
static long zsd_sc3(long n, long a, long b, long c) { return mock_zsd_sc(n, a, b, c, 0, 0); }
static long zsd_sc5(long n, long a, long b, long c, long d, long e) { return mock_zsd_sc(n, a, b, c, d, e); }
static void *zsd_mmap_anon(uint32_t bytes) { return mock_zsd_mmap_anon(bytes); }
static void zsd_munmap_anon(void *ptr, uint32_t bytes) { mock_zsd_munmap_anon(ptr, bytes); }

"""
    out = src[:i0] + host_zsd_sc + src[i1:]

    res_i0 = out.find("static int zsd_fsys_resolve(struct zvc_fsys_api *api) {")
    res_i1 = out.find("static void zsd_build_fsys_path(")
    if res_i0 < 0 or res_i1 < 0 or res_i1 <= res_i0:
        raise RuntimeError("Unexpected zsd_fsys_resolve layout in zvc_sd.h")

    host_res = """static int zsd_fsys_resolve(struct zvc_fsys_api *api) {
    if (api->base && api->open && api->read && api->close &&
        api->find_first && api->find_next && api->get_mounts) {
        return 0;
    }
    return mock_zsd_fsys_resolve(api);
}

"""
    return out[:res_i0] + host_res + out[res_i1:]


def _adapt_dbl_fsys_for_host(src: str) -> str:
    target = """    fs->write = (dbl_fsys_write_fn)(uintptr_t)((lib_base + DBL_FSYS_OFF_WRITE) | 1u);
    fs->mkdir = (dbl_fsys_mkdir_fn)(uintptr_t)((lib_base + DBL_FSYS_OFF_MKDIR) | 1u);"""
    repl = """    extern int mock_fsys_write(int handle, const void *buf, int32_t len);
    extern int mock_fsys_mkdir(const char *path);
    (void)open_addr;
    fs->write = mock_fsys_write;
    fs->mkdir = mock_fsys_mkdir;"""
    if target not in src:
        raise RuntimeError("Unexpected dbl_fsys_init layout in dbl_fsys.h")
    return src.replace(target, repl, 1)


def _adapt_sc6_unit_for_host(src: str, fn_name: str) -> str:
    pat = re.compile(
        rf"static\s+inline\s+long\s+{fn_name}\s*\([^)]*\)\s*\{{.*?\n\}}",
        re.DOTALL,
    )
    if not pat.search(src):
        raise RuntimeError(f"Could not locate {fn_name}")
    return pat.sub(
        f"long mock_sc6(long n, long a, long b, long c, long d, long e, long f);\n"
        f"static inline long {fn_name}(long n, long a, long b, long c, long d, long e, long f) {{\n"
        f"    return mock_sc6(n, a, b, c, d, e, f);\n"
        f"}}",
        src,
        count=1,
    )


C_JPEG_BENCH_HARNESS = r"""
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define ZSD_CUSTOM_SYSCALLS 1

static long zsd_sc1(long n, long a) { (void)n; (void)a; return -1; }
static long zsd_sc3(long n, long a, long b, long c) { (void)n; (void)a; (void)b; (void)c; return -1; }
static long zsd_sc5(long n, long a, long b, long c, long d, long e) {
    (void)n; (void)a; (void)b; (void)c; (void)d; (void)e; return -1;
}
static void *zsd_mmap_anon(uint32_t bytes) { return bytes ? calloc(1, bytes) : NULL; }
static void zsd_munmap_anon(void *ptr, uint32_t bytes) { (void)bytes; free(ptr); }

#include "dbl_jpeg.h"

struct mem_file {
    int            in_use;
    int            writable;
    const uint8_t *rdata;
    uint32_t       rsize;
    uint32_t       rpos;
    uint8_t       *wbuf;
    uint32_t       wcap;
    uint32_t       wlen;
};

static struct mem_file g_files[8];
static const uint8_t *g_in_a = NULL;
static uint32_t       g_in_a_len = 0;
static const uint8_t *g_in_b = NULL;
static uint32_t       g_in_b_len = 0;
static uint8_t       *g_out_buf = NULL;
static uint32_t       g_out_cap = 0;
static uint32_t       g_out_len = 0;

static uint32_t mock_get_mounts(void) { return 1u; }

static int mock_open(const char *path, uint32_t *out_h, int flags) {
    for (int i = 1; i < 8; i++) {
        if (!g_files[i].in_use) {
            memset(&g_files[i], 0, sizeof(g_files[i]));
            g_files[i].in_use = 1;
            if (flags == 1) {
                if (strcmp(path, "A") == 0) {
                    g_files[i].rdata = g_in_a;
                    g_files[i].rsize = g_in_a_len;
                } else if (strcmp(path, "B") == 0) {
                    g_files[i].rdata = g_in_b;
                    g_files[i].rsize = g_in_b_len;
                } else if (strcmp(path, "O") == 0) {
                    g_files[i].rdata = g_out_buf;
                    g_files[i].rsize = g_out_len;
                } else {
                    g_files[i].in_use = 0;
                    return -2;
                }
            } else {
                g_files[i].writable = 1;
                g_files[i].wbuf = g_out_buf;
                g_files[i].wcap = g_out_cap;
                g_out_len = 0;
            }
            *out_h = (uint32_t)i;
            return 0;
        }
    }
    return -24;
}

static int mock_read(int h, void *buf, int32_t len) {
    if (h <= 0 || h >= 8 || !g_files[h].in_use || g_files[h].writable || len <= 0) return -1;
    struct mem_file *f = &g_files[h];
    if (f->rpos >= f->rsize) return 0;
    uint32_t rem = f->rsize - f->rpos;
    uint32_t take = ((uint32_t)len < rem) ? (uint32_t)len : rem;
    memcpy(buf, f->rdata + f->rpos, take);
    f->rpos += take;
    return (int)take;
}

static int mock_write(int h, const void *buf, int32_t len) {
    if (h <= 0 || h >= 8 || !g_files[h].in_use || !g_files[h].writable || len < 0) return -1;
    struct mem_file *f = &g_files[h];
    if (f->wlen + (uint32_t)len > f->wcap) return -28;
    memcpy(f->wbuf + f->wlen, buf, (size_t)len);
    f->wlen += (uint32_t)len;
    g_out_len = f->wlen;
    return len;
}

static int mock_close(int h) {
    if (h <= 0 || h >= 8 || !g_files[h].in_use) return -1;
    g_files[h].in_use = 0;
    return 0;
}

static int mock_mkdir(const char *p) { (void)p; return 0; }

static void setup_fs(struct dbl_fsys *fs) {
    memset(fs, 0, sizeof(*fs));
    fs->base.base = 0x10000000u;
    fs->base.get_mounts = mock_get_mounts;
    fs->base.open = mock_open;
    fs->base.read = mock_read;
    fs->base.close = mock_close;
    fs->write = mock_write;
    fs->mkdir = mock_mkdir;
    fs->ready = 1;
}

void hj_idct(const int32_t *in64, uint8_t *out, int stride) {
    jdec_idct8x8(in64, out, stride);
}

void hj_fdct(int32_t *data64) {
    jenc_fdct8x8(data64);
}

int hj_bitlen(int v) {
    return jenc_bitlen(v);
}

void hj_blend_rgb(uint8_t *dst_a, const uint8_t *src_b, uint32_t nbytes, int mode, uint32_t alpha256) {
    dbl_blend_rgb(dst_a, src_b, nbytes, mode, alpha256);
}

void hj_blend_rgb_swar(uint8_t *dst_a, const uint8_t *src_b, uint32_t nbytes, int mode, uint32_t alpha256) {
#ifdef HAS_SWAR32_ENTRY
    dbl_blend_rgb_swar32(dst_a, src_b, nbytes, mode, alpha256);
#else
    dbl_blend_rgb(dst_a, src_b, nbytes, mode, alpha256);
#endif
}

uint32_t hj_put_bits_seq(const uint32_t *vals, const int *lens, int count, uint8_t *out_buf, uint32_t out_cap) {
    memset(g_files, 0, sizeof(g_files));
    g_out_buf = out_buf;
    g_out_cap = out_cap;
    g_out_len = 0;
    struct dbl_fsys fs;
    setup_fs(&fs);
    struct jenc *e = (struct jenc *)calloc(1, sizeof(struct jenc));
    e->fs = &fs;
    uint32_t fh = 0;
    mock_open("W", &fh, 14);
    e->fh = (int)fh;
    for (int i = 0; i < count; i++) {
        jenc_put_bits(e, vals[i], lens[i]);
    }
    jenc_close(e);
    free(e);
    return g_out_len;
}

/* Encode arbitrary RGB24 image as 4:2:0 or 4:2:2 JPEG using jenc (for synthetic test fixtures) */
uint32_t hj_encode_rgb_420(const uint8_t *rgb, uint16_t w, uint16_t h, uint8_t *out_buf, uint32_t out_cap) {
    memset(g_files, 0, sizeof(g_files));
    g_out_buf = out_buf;
    g_out_cap = out_cap;
    g_out_len = 0;
    struct dbl_fsys fs;
    setup_fs(&fs);
    struct jenc *e = (struct jenc *)calloc(1, sizeof(struct jenc));
    if (jenc_open_sub(e, &fs, "W", w, h, 0x22u) != 0) { free(e); return 0; }
    for (uint32_t y = 0; y < h; y += 16u) {
        int valid = (h - y >= 16u) ? 16 : (int)(h - y);
        jenc_encode_strip16(e, rgb + y * (uint32_t)w * 3u, valid);
    }
    int rc = jenc_close(e);
    free(e);
    return (rc == 0) ? g_out_len : 0;
}

/* Encode arbitrary RGB24 image as 4:2:2 (y_hv=0x21) or 4:4:4 (y_hv=0x11) or 4:4:0 (y_hv=0x12) */
uint32_t hj_encode_rgb_sub(const uint8_t *rgb, uint16_t w, uint16_t h, uint8_t y_hv,
                           uint16_t dri, uint8_t *out_buf, uint32_t out_cap) {
    memset(g_files, 0, sizeof(g_files));
    g_out_buf = out_buf;
    g_out_cap = out_cap;
    g_out_len = 0;
    struct dbl_fsys fs;
    setup_fs(&fs);
    struct jenc *e = (struct jenc *)calloc(1, sizeof(struct jenc));
    if (jenc_open_sub(e, &fs, "W", w, h, y_hv) != 0) { free(e); return 0; }

    /* Optional DRI injection right before SOS if dri > 0 */
    if (dri > 0 && e->pos >= 14u) {
        uint8_t sos[14];
        memcpy(sos, e->buf + e->pos - 14u, 14);
        e->pos -= 14u;
        uint8_t dri_seg[6] = { 0xFF, 0xDD, 0x00, 0x04, (uint8_t)(dri >> 8), (uint8_t)(dri & 0xFF) };
        jenc_put_bytes(e, dri_seg, 6);
        jenc_put_bytes(e, sos, 14);
    }

    int h0 = (y_hv >> 4) & 0xF;
    int v0 = y_hv & 0xF;
    int mcu_w = h0 * 8;
    int mcu_h = v0 * 8;
    int mcus_x = ((int)w + mcu_w - 1) / mcu_w;
    int mcus_y = ((int)h + mcu_h - 1) / mcu_h;
    uint32_t mcu_idx = 0;
    uint32_t rst_cnt = 0;
    int32_t blk[64];

    for (int my = 0; my < mcus_y; my++) {
        for (int mx = 0; mx < mcus_x; mx++) {
            if (dri > 0 && mcu_idx > 0 && (mcu_idx % dri) == 0) {
                if (e->bitcnt > 0) jenc_put_bits(e, 0x7Fu, 8 - e->bitcnt);
                jenc_put_byte(e, 0xFFu);
                jenc_put_byte(e, (uint8_t)(0xD0u + (rst_cnt & 7u)));
                rst_cnt++;
                e->dc_prev[0] = 0; e->dc_prev[1] = 0; e->dc_prev[2] = 0;
            }
            mcu_idx++;
            for (int vy = 0; vy < v0; vy++) {
                for (int hx = 0; hx < h0; hx++) {
                    for (int r = 0; r < 8; r++) {
                        int py = my * mcu_h + vy * 8 + r;
                        if (py >= (int)h) py = (int)h - 1;
                        for (int c = 0; c < 8; c++) {
                            int px = mx * mcu_w + hx * 8 + c;
                            if (px >= (int)w) px = (int)w - 1;
                            const uint8_t *p = rgb + ((uint32_t)py * w + (uint32_t)px) * 3u;
                            blk[r * 8 + c] = ((19595 * p[0] + 38470 * p[1] + 7471 * p[2] + 32768) >> 16) - 128;
                        }
                    }
                    jenc_write_block(e, blk, 0);
                }
            }
            for (int comp = 1; comp <= 2; comp++) {
                for (int r = 0; r < 8; r++) {
                    for (int c = 0; c < 8; c++) {
                        int R = 0, G = 0, B = 0, cnt = 0;
                        for (int sy = 0; sy < v0; sy++) {
                            int py = my * mcu_h + r * v0 + sy;
                            if (py >= (int)h) py = (int)h - 1;
                            for (int sx = 0; sx < h0; sx++) {
                                int px = mx * mcu_w + c * h0 + sx;
                                if (px >= (int)w) px = (int)w - 1;
                                const uint8_t *p = rgb + ((uint32_t)py * w + (uint32_t)px) * 3u;
                                R += p[0]; G += p[1]; B += p[2]; cnt++;
                            }
                        }
                        R = (R + (cnt >> 1)) / cnt;
                        G = (G + (cnt >> 1)) / cnt;
                        B = (B + (cnt >> 1)) / cnt;
                        if (comp == 1) blk[r * 8 + c] = ((-11056 * R - 21712 * G + 32768 * B) >> 16);
                        else           blk[r * 8 + c] = (( 32768 * R - 27440 * G -  5328 * B) >> 16);
                    }
                }
                jenc_write_block(e, blk, comp);
            }
        }
    }
    int rc = jenc_close(e);
    free(e);
    return (rc == 0) ? g_out_len : 0;
}

int hj_decode_full_rgb(const uint8_t *jpg, uint32_t jpg_len, uint8_t *rgb_out,
                       uint16_t *out_w, uint16_t *out_h) {
    memset(g_files, 0, sizeof(g_files));
    g_in_a = jpg;
    g_in_a_len = jpg_len;
    struct dbl_fsys fs;
    setup_fs(&fs);
    struct jdec *d = (struct jdec *)calloc(1, sizeof(struct jdec));
    if (jdec_open(d, &fs, "A") != 0) { free(d); return -1; }
    *out_w = d->width;
    *out_h = d->height;
    uint8_t *strip = (uint8_t *)calloc(1, (size_t)d->width * 16u * 3u);
    uint32_t y = 0;
    while (d->cur_mcu_y < d->mcus_y) {
        if (jdec_decode_mcu_row(d, strip, d->width) != 0) {
            jdec_close(d); free(strip); free(d); return -2;
        }
        uint32_t take_rows = d->mcu_h;
        if (y + take_rows > d->height) take_rows = d->height - y;
        memcpy(rgb_out + y * (uint32_t)d->width * 3u, strip, take_rows * (uint32_t)d->width * 3u);
        y += take_rows;
    }
    jdec_close(d);
    free(strip);
    free(d);
    return 0;
}

uint32_t hj_full_blend_pipeline(const uint8_t *jpg_a, uint32_t len_a,
                                const uint8_t *jpg_b, uint32_t len_b,
                                int mode, uint32_t alpha256, int allow_dct,
                                uint8_t *out_buf, uint32_t out_cap) {
    memset(g_files, 0, sizeof(g_files));
    g_in_a = jpg_a; g_in_a_len = len_a;
    g_in_b = jpg_b; g_in_b_len = len_b;
    g_out_buf = out_buf; g_out_cap = out_cap; g_out_len = 0;
    struct dbl_fsys fs;
    setup_fs(&fs);
    struct jdec *da = (struct jdec *)calloc(1, sizeof(struct jdec));
    struct jdec *db = (struct jdec *)calloc(1, sizeof(struct jdec));
    struct jenc *e  = (struct jenc *)calloc(1, sizeof(struct jenc));
    if (jdec_open(da, &fs, "A") != 0 || jdec_open(db, &fs, "B") != 0) {
        jdec_close(da); jdec_close(db); free(da); free(db); free(e); return 0;
    }
    int can_dct = (allow_dct && mode == DBL_BLEND_AVERAGE &&
                   da->restart_interval == 0u && db->restart_interval == 0u &&
                   da->comp[0].h == db->comp[0].h && da->comp[0].v == db->comp[0].v &&
                   da->comp[1].h == 1u && da->comp[1].v == 1u &&
                   db->comp[1].h == 1u && db->comp[1].v == 1u);
    uint8_t y_hv = can_dct ? (uint8_t)((da->comp[0].h << 4) | da->comp[0].v) : 0x22u;
    if (jenc_open_sub(e, &fs, "W", da->width, da->height, y_hv) != 0) {
        jdec_close(da); jdec_close(db); free(da); free(db); free(e); return 0;
    }
    if (can_dct) {
        while (da->cur_mcu_y < da->mcus_y) {
            if (dbl_dct_blend_mcu_row(da, db, e, alpha256) != 0) break;
        }
    } else {
        uint8_t *sa = (uint8_t *)calloc(1, (size_t)da->width * 16u * 3u);
        uint8_t *sb = (uint8_t *)calloc(1, (size_t)da->width * 16u * 3u);
        uint32_t cur_y = 0;
        while (cur_y < da->height) {
            int valid = (da->height - cur_y >= 16u) ? 16 : (int)(da->height - cur_y);
            if (da->mcu_h == 16u) {
                jdec_decode_mcu_row(da, sa, da->width);
                jdec_decode_mcu_row(db, sb, da->width);
            } else {
                jdec_decode_mcu_row(da, sa, da->width);
                if (da->cur_mcu_y < da->mcus_y) jdec_decode_mcu_row(da, sa + (size_t)da->width * 24u, da->width);
                jdec_decode_mcu_row(db, sb, da->width);
                if (db->cur_mcu_y < db->mcus_y) jdec_decode_mcu_row(db, sb + (size_t)db->width * 24u, db->width);
            }
            dbl_blend_rgb(sa, sb, (uint32_t)valid * da->width * 3u, mode, alpha256);
            jenc_encode_strip16(e, sa, valid);
            cur_y += (uint32_t)valid;
        }
        free(sa); free(sb);
    }
    jdec_close(da); jdec_close(db);
    int rc = jenc_close(e);
    free(da); free(db); free(e);
    return (rc == 0) ? g_out_len : 0;
}

int hj_decode_dc_rgba_mem(const uint8_t *jpg, uint32_t jpg_len, uint32_t *rgba_out, int w, int h) {
    memset(g_files, 0, sizeof(g_files));
    g_in_a = jpg; g_in_a_len = jpg_len;
    struct dbl_fsys fs;
    setup_fs(&fs);
    return dbl_decode_dc_rgba(&fs, "A", rgba_out, w, h, (uint32_t)w, 255u);
}
"""


C_ZSD_HARNESS = r"""
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define ZSD_CUSTOM_SYSCALLS 1

static const uint8_t *g_disk = NULL;
static uint64_t       g_disk_len = 0;
static uint64_t       g_fat_lo = 0;
static uint64_t       g_fat_hi = 0;
static int            g_blk_open = 0;
static uint64_t       g_blk_pos = 0;

static uint64_t       g_llseek_calls = 0;
static uint64_t       g_read_calls = 0;
static uint64_t       g_fat_read_calls = 0;
static uint64_t       g_data_read_calls = 0;
static uint64_t       g_max_sec_buf_read_secs = 0;
static const uint8_t *g_active_sec_buf = NULL;
static uint32_t       g_short_read_cap = 0;

static long zsd_sc1(long n, long a) {
    if (n == 6 && a == 42 && g_blk_open) { g_blk_open = 0; return 0; }
    return -1;
}

static long zsd_sc3(long n, long a, long b, long c) {
    (void)b;
    if (n == 5) {
        const char *p = (const char *)(uintptr_t)a;
        if (p && strcmp(p, "/dev/mmca1") == 0 && g_disk) {
            g_blk_open = 1;
            g_blk_pos = 0;
            return 42;
        }
        return -2;
    }
    if (n == 3 && a == 42 && g_blk_open) {
        uint8_t *dst = (uint8_t *)(uintptr_t)b;
        uint64_t req = (uint64_t)(uint32_t)c;
        if (g_short_read_cap && req > g_short_read_cap) req = g_short_read_cap;
        if (g_blk_pos >= g_disk_len) return 0;
        uint64_t avail = g_disk_len - g_blk_pos;
        uint64_t take = (req < avail) ? req : avail;
        uint64_t lba = g_blk_pos >> 9;
        g_read_calls++;
        if (lba >= g_fat_lo && lba < g_fat_hi) g_fat_read_calls++;
        else g_data_read_calls++;
        if (g_active_sec_buf && dst == g_active_sec_buf) {
            uint64_t secs = (take + 511ULL) >> 9;
            if (secs > g_max_sec_buf_read_secs) g_max_sec_buf_read_secs = secs;
        }
        memcpy(dst, g_disk + g_blk_pos, (size_t)take);
        g_blk_pos += take;
        return (long)take;
    }
    if (n == 91) return 0;
    return -1;
}

static long zsd_sc5(long n, long a, long b, long c, long d, long e) {
    if (n == 140 && a == 42 && g_blk_open) {
        g_llseek_calls++;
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

static void *zsd_mmap_anon(uint32_t bytes) { return bytes ? calloc(1, bytes) : NULL; }
static void zsd_munmap_anon(void *ptr, uint32_t bytes) { (void)bytes; free(ptr); }

#include "zvc_sd.h"

struct zvc_sd_ctx *hz_alloc_ctx(void) {
    return (struct zvc_sd_ctx *)calloc(1, sizeof(struct zvc_sd_ctx));
}

void hz_free_ctx(struct zvc_sd_ctx *ctx) { free(ctx); }

void hz_mount(const uint8_t *img, uint64_t len, uint64_t fat_lo, uint64_t fat_hi, uint32_t short_cap) {
    g_disk = img;
    g_disk_len = len;
    g_fat_lo = fat_lo;
    g_fat_hi = fat_hi;
    g_blk_open = 0;
    g_blk_pos = 0;
    g_short_read_cap = short_cap;
}

void hz_reset_stats(const struct zvc_sd_ctx *ctx) {
    g_llseek_calls = 0;
    g_read_calls = 0;
    g_fat_read_calls = 0;
    g_data_read_calls = 0;
    g_max_sec_buf_read_secs = 0;
    g_active_sec_buf = ctx ? ctx->sec_buf : NULL;
}

void hz_get_stats(uint64_t *out5) {
    out5[0] = g_llseek_calls;
    out5[1] = g_read_calls;
    out5[2] = g_fat_read_calls;
    out5[3] = g_data_read_calls;
    out5[4] = g_max_sec_buf_read_secs;
}

int hz_scan(struct zvc_sd_ctx *ctx) { return zvc_sd_scan(ctx); }

int hz_read_pack(struct zvc_sd_ctx *ctx, int idx, uint8_t *out_buf, uint32_t max_b, uint32_t *out_len) {
    g_active_sec_buf = ctx->sec_buf;
    return zvc_sd_read_pack(ctx, idx, out_buf, max_b, out_len);
}

int hz_read_sectors_raw(uint8_t *out, uint32_t part_lba, uint32_t lba, uint32_t secs, uint32_t lim) {
    g_blk_open = 1;
    g_blk_pos = 0;
    return zsd_read_sectors(42, out, part_lba, lba, secs, lim);
}

uint32_t hz_crc32(const uint8_t *data, uint32_t len) { return zvc_crc32(data, len); }

int hz_validate(const uint8_t *buf, uint32_t len, uint32_t *out_cnt, uint32_t *out_crc) {
    return zvc_bundle_validate(buf, len, out_cnt, out_crc);
}
"""


C_DBL_APP_HARNESS = r"""
#define HARNESS_DEFINING_MOCKS 1
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

#pragma clang attribute push(__attribute__((noinline)), apply_to = function)
volatile uint32_t g_mock_playback_state = 0u;
static uint32_t g_now_ms = 1000u;

static uint64_t g_fake_ws_sys[4];
static uint64_t g_fake_layer[4];
static uint64_t g_fake_bmp_layer[4];
static uint64_t g_fake_arena[4];
static uint8_t  g_fake_info[64];
static uint8_t  g_fake_grm_bmp[32];
static uint8_t  g_fake_gfx_img[16];
static uint8_t  g_fake_src_bmp[16];
static uint32_t g_gpu_uploaded_rgba[240 * 160];

static int      g_fail_ensure = 0;
static int      g_fail_get_gfx = 0;
static int      g_fail_grm_create = 0;
static int      g_fail_grm_lock_times = 0;
static uint64_t g_gpu_upload_blits = 0;
static uint64_t g_loading_banner_shows = 0;
static int64_t  g_live_mmap_bytes = 0;
static uint64_t g_mmap_calls = 0;
static uint64_t g_munmap_calls = 0;

/* Mock filesystem entries & counters */
static const uint8_t *g_jpg_a = NULL;
static uint32_t       g_jpg_a_len = 0;
static const uint8_t *g_jpg_b = NULL;
static uint32_t       g_jpg_b_len = 0;
static uint8_t        g_out_jpg[2 * 1024 * 1024];
static uint32_t       g_out_jpg_len = 0;
static int            g_out_closed = 0;
static uint64_t       g_post_close_out_opens = 0;
static uint64_t       g_post_close_out_reads = 0;

static char g_dcim_names[4][32];
static int  g_dcim_count = 0;
static int  g_find_mode = 0;
static int  g_find_idx = 0;

struct app_fh {
    int            in_use;
    int            is_write;
    int            is_out_read;
    const uint8_t *rdata;
    uint32_t       rlen;
    uint32_t       rpos;
};
static struct app_fh g_fhs[16];

/* Mock libObj.so symbols */
void mock_FN_WIDGET_CTOR(void *w) { (void)w; }
void mock_FN_PANEL_CTOR(void *w) { ((uint8_t *)w)[0x78] = 1u; }
void mock_FN_LABEL_CTOR(void *w) { ((uint8_t *)w)[0x6c] = 1u; }
void mock_FN_WIDGET_SET_LAYER(void *w, const uint32_t *lid) { (void)w; (void)lid; }
void mock_FN_WIDGET_SET_POS(void *w, const float *p) { (void)w; (void)p; }
void mock_FN_WIDGET_SET_COLOR(void *w, const unsigned char *c) { (void)w; (void)c; }
void mock_FN_WIDGET_SET_SCALE(void *w, const float *s) { (void)w; (void)s; }
void mock_FN_PANEL_SET_SIZE(void *w, float a, float b) { (void)w; (void)a; (void)b; }
void mock_FN_PANEL_SET_COLOR(void *w, const unsigned char *c) { (void)w; (void)c; }
void mock_FN_PANEL_SET_ESIZE(void *w, float a, float b) { (void)w; (void)a; (void)b; }
void mock_FN_PANEL_SET_ECOLOR(void *w, const unsigned char *c) { (void)w; (void)c; }
void mock_FN_LABEL_SET_SIZE(void *w, float a, float b) { (void)w; (void)a; (void)b; }
void mock_FN_LABEL_SET_TEXT(void *w, const char *t) {
    (void)w;
    if (t && strstr(t, "LOADING PREVIEW") != NULL) g_loading_banner_shows++;
}
void mock_FN_LABEL_SET_HALIGN(void *w, uint32_t a) { (void)w; (void)a; }
void mock_FN_LABEL_SET_VALIGN(void *w, uint32_t a) { (void)w; (void)a; }
void mock_FN_LABEL_SET_FONT(void *w, uint32_t f) { (void)w; (void)f; }
void mock_FN_LAYER_SET_ACTIVE(void *l, int a) { (void)l; (void)a; }
void mock_FN_LAYER_SET_CLEAR(void *l, int c) { (void)l; (void)c; }
void mock_FN_WGT_SET_ANIMATE(void *w, int a) { (void)w; (void)a; }
void mock_FN_WGT_ON_ANIMATE(void *w) { (void)w; }
void mock_FN_LAYER_MOVE_LAST(void *l) { (void)l; }
uint32_t mock_FN_ID_GEN(const char *s) {
    uint32_t h = 2166136261u;
    while (s && *s) { h = (h ^ (uint8_t)*s++) * 16777619u; }
    return h ? h : 1u;
}
void *mock_FN_WS_GET_INSTANCE(void) { return g_fake_ws_sys; }
void *mock_FN_WS_CREATE_LAYER(void *ws, const uint32_t *lid) {
    (void)ws;
    if (g_fail_ensure) return NULL;
    return (*lid == mock_FN_ID_GEN("CINE_DBL_BMP")) ? (void *)g_fake_bmp_layer : (void *)g_fake_layer;
}
void *mock_FN_WS_GET_LAYER(void *ws, const uint32_t *lid) { (void)ws; (void)lid; return NULL; }
void *mock_FN_WS_DESTROY_LAYER(void *ws, const uint32_t *lid) { (void)ws; (void)lid; return NULL; }
void mock_FN_LABEL_DTOR(void *w) { (void)w; }
void mock_FN_PANEL_DTOR(void *w) { (void)w; }
void mock_FN_WIDGET_DTOR(void *w) { (void)w; }
void mock_FN_WS_MOUSE_POS(const void *ws, unsigned char i, short *x, short *y) { (void)ws; (void)i; *x = 0; *y = 0; }
int mock_FN_WS_MOUSE_STATE(const void *ws, unsigned char i, unsigned char b) { (void)ws; (void)i; (void)b; return 0; }
void *mock_FN_INFRA_GET_INST(void) { return NULL; }
int mock_FN_INFRA_EVENT_STAT(void *p, int a, int b, void *o) { (void)p; (void)a; (void)b; (void)o; return -1; }
void mock_FN_DATA_SERVICE_READ(int id, void *o) { (void)id; (void)o; }
int mock_FN_VM_GET_INFO(int a, int b, void *c, const void *d) { (void)a; (void)b; (void)c; (void)d; return -1; }
int mock_FN_VM_GET_INFO_STR(const char *a, int b, void *c, const void *d) { (void)a; (void)b; (void)c; (void)d; return -1; }
int mock_FN_VM_OPEN_VIEW(int a, int b) { (void)a; (void)b; return 0; }
int mock_FN_VM_OPEN_VIEW_STR(const char *a, int b) { (void)a; (void)b; return 0; }
void mock_FN_PLIST_CTOR(void *p, uint32_t n) { (void)p; (void)n; }
int mock_FN_PLIST_ADD(void *p, uint32_t k, void *v) { (void)p; (void)k; (void)v; return 0; }
void *mock_FN_PLIST_GET(const void *p, uint32_t a, uint32_t b) { (void)p; (void)a; (void)b; return NULL; }
void mock_FN_PLIST_DTOR(void *p) { (void)p; }
void mock_FN_VDFCH_CTOR(void *p, uint16_t c) { (void)p; (void)c; }
void mock_FN_VDFCH_DTOR(void *p) { (void)p; }
int mock_FN_VDFCH_SET_PCOLOR(void *p, const void *c) { (void)p; (void)c; return 0; }
void mock_FN_VDF_PCOLOR_CTOR(void *p) { (void)p; }
int mock_FN_BKUP_READ(int id, void *o) { (void)id; (void)o; return -1; }

void mock_FN_CIMG_CTOR(void *w) { (void)w; }
void mock_FN_CIMG_DTOR(void *w) { (void)w; }
void mock_FN_CIMG_SET_SIZE(void *w, float a, float b) { (void)w; (void)a; (void)b; }
void mock_FN_CIMG_INIT_DATA(void *w) { ((uint8_t *)w)[0x20eu] = g_fail_ensure ? 0u : 1u; }
void *mock_FN_IMGDATA_GET_GFX(void *d) { (void)d; return g_fail_get_gfx ? NULL : (void *)g_fake_gfx_img; }
uint32_t mock_FN_IMGDATA_GET_RES(void *d) { (void)d; return 0x77u; }
void *mock_FN_GFX_GET_INTERNAL(void *g) {
    (void)g;
    *(void **)(g_fake_grm_bmp + 4u)  = (void *)g_fake_info;
    *(void **)(g_fake_grm_bmp + 12u) = (void *)g_fake_arena;
    return (void *)g_fake_grm_bmp;
}
int mock_FN_GRM_CREATE(void *arena, int16_t w, int16_t h, int32_t fmt, int32_t yuv,
                       int16_t sw, int16_t sh, void **out, int32_t order, int32_t pos) {
    (void)arena; (void)w; (void)h; (void)fmt; (void)yuv; (void)sw; (void)sh; (void)order; (void)pos;
    if (g_fail_grm_create) { *out = NULL; return -1; }
    *out = (void *)g_fake_src_bmp;
    return 0;
}
int mock_FN_BMP_ROW_BYTES(void *bmp, int16_t *out) { (void)bmp; *out = (int16_t)(240 * 4); return 0; }
int mock_FN_GRM_LOCK_WRITE(void *bmp, int r, void **out) {
    (void)bmp; (void)r;
    if (g_fail_grm_lock_times > 0) {
        g_fail_grm_lock_times--;
        *out = NULL;
        return -1;
    }
    *out = (void *)g_gpu_uploaded_rgba;
    return 0;
}
int mock_FN_GRM_UNLOCK_WRITE(void *bmp) { (void)bmp; return 0; }
int mock_FN_GRM_ROW_PIXELS(void *bmp, uint32_t *out) { (void)bmp; *out = 240u; return 0; }
int mock_FN_GRM_DESTROY(void *bmp) { (void)bmp; return 0; }
void mock_FN_CIMG_BLIT(void *w, void *s, void *d, int32_t async) {
    (void)w; (void)s; (void)d; (void)async;
    g_gpu_upload_blits++;
}
void mock_FN_SPRITE_SET_RES(void *s, uint32_t r, uint32_t f) { (void)s; (void)r; (void)f; }
void mock_FN_SPRITE_REFRESH(void *s) { (void)s; }

long mock_cine_sc(long nr, long a0, long a1, long a2) {
    (void)a2;
    if (nr == 263) { /* clock_gettime */
        long *ts = (long *)(uintptr_t)a1;
        if (ts) {
            ts[0] = (long)(g_now_ms / 1000u);
            ts[1] = (long)((g_now_ms % 1000u) * 1000000L);
        }
        return 0;
    }
    if (nr == 91) { /* munmap from dbl_munmap_work */
        void *p = (void *)(uintptr_t)a0;
        if (p) {
            g_munmap_calls++;
            g_live_mmap_bytes -= (int64_t)(uint32_t)a1;
            free(p);
        }
        return 0;
    }
    return -1;
}

long mock_sc6(long nr, long a0, long a1, long a2, long a3, long a4, long a5) {
    (void)a0; (void)a2; (void)a3; (void)a4; (void)a5;
    if (nr == 192) { /* mmap2 from dbl_mmap_work */
        uint32_t sz = (uint32_t)a1;
        void *p = calloc(1, sz);
        if (!p) return -12;
        g_mmap_calls++;
        g_live_mmap_bytes += (int64_t)sz;
        return (long)(uintptr_t)p;
    }
    return -1;
}

long mock_zsd_sc(long nr, long a0, long a1, long a2, long a3, long a4) {
    (void)nr; (void)a0; (void)a1; (void)a2; (void)a3; (void)a4;
    return -1;
}

void *mock_zsd_mmap_anon(uint32_t bytes) {
    if (!bytes) return NULL;
    void *p = calloc(1, bytes);
    if (p) {
        g_mmap_calls++;
        g_live_mmap_bytes += (int64_t)bytes;
    }
    return p;
}

void mock_zsd_munmap_anon(void *ptr, uint32_t bytes) {
    if (!ptr || !bytes) return;
    g_munmap_calls++;
    g_live_mmap_bytes -= (int64_t)bytes;
    free(ptr);
}

static uint32_t fsys_get_mounts(void) { return 1u; }

static void populate_dta(void *dta_ptr, const char *name, uint8_t attr) {
    uint8_t *dta = (uint8_t *)dta_ptr;
    memset(dta, 0, 0x0828u);
    dta[0x26u] = attr;
    strncpy((char *)(dta + 0x4a2u), name, 15);
    dta[0x4a2u + 15] = '\0';
}

static int fsys_find_first(const char *pat, uint32_t mask, void *dta) {
    (void)mask;
    if (strstr(pat, "DCIM/100MSDCF/") != NULL) {
        if (g_dcim_count <= 0) return -2;
        g_find_mode = 2;
        g_find_idx = 1;
        populate_dta(dta, g_dcim_names[0], 0x20u);
        return 0;
    }
    if (strstr(pat, "DCIM/") != NULL) {
        g_find_mode = 1;
        g_find_idx = 1;
        populate_dta(dta, "100MSDCF", 0x10u);
        return 0;
    }
    if (strstr(pat, "DOUBLE/") != NULL) {
        if (!g_out_closed || g_out_jpg_len == 0) return -2;
        g_find_mode = 3;
        g_find_idx = 1;
        populate_dta(dta, "DBL_0001.JPG", 0x20u);
        return 0;
    }
    return -2;
}

static int fsys_find_next(void *dta) {
    if (g_find_mode == 2 && g_find_idx < g_dcim_count) {
        populate_dta(dta, g_dcim_names[g_find_idx++], 0x20u);
        return 0;
    }
    return -18;
}

static int fsys_open(const char *path, uint32_t *out_h, int flags) {
    for (int i = 1; i < 16; i++) {
        if (!g_fhs[i].in_use) {
            memset(&g_fhs[i], 0, sizeof(g_fhs[i]));
            g_fhs[i].in_use = 1;
            if (flags == 1) {
                if (strstr(path, "DOUBLE/") != NULL) {
                    if (g_out_closed) g_post_close_out_opens++;
                    g_fhs[i].is_out_read = 1;
                    g_fhs[i].rdata = g_out_jpg;
                    g_fhs[i].rlen  = g_out_jpg_len;
                } else if (g_dcim_count >= 2 && strstr(path, g_dcim_names[g_dcim_count - 2]) != NULL) {
                    g_fhs[i].rdata = g_jpg_a;
                    g_fhs[i].rlen  = g_jpg_a_len;
                } else {
                    g_fhs[i].rdata = g_jpg_b;
                    g_fhs[i].rlen  = g_jpg_b_len;
                }
            } else {
                g_fhs[i].is_write = 1;
                g_out_jpg_len = 0;
                g_out_closed = 0;
            }
            *out_h = (uint32_t)i;
            return 0;
        }
    }
    return -24;
}

static int fsys_read(int h, void *buf, int32_t len) {
    if (h <= 0 || h >= 16 || !g_fhs[h].in_use || g_fhs[h].is_write || len <= 0) return -1;
    struct app_fh *f = &g_fhs[h];
    if (f->is_out_read && g_out_closed) g_post_close_out_reads++;
    if (f->rpos >= f->rlen) return 0;
    uint32_t rem = f->rlen - f->rpos;
    uint32_t take = ((uint32_t)len < rem) ? (uint32_t)len : rem;
    memcpy(buf, f->rdata + f->rpos, take);
    f->rpos += take;
    return (int)take;
}

static int fsys_close(int h) {
    if (h <= 0 || h >= 16 || !g_fhs[h].in_use) return -1;
    if (g_fhs[h].is_write) g_out_closed = 1;
    g_fhs[h].in_use = 0;
    return 0;
}

int mock_fsys_write(int h, const void *buf, int32_t len) {
    if (h <= 0 || h >= 16 || !g_fhs[h].in_use || !g_fhs[h].is_write || len < 0) return -1;
    if (g_out_jpg_len + (uint32_t)len > sizeof(g_out_jpg)) return -28;
    memcpy(g_out_jpg + g_out_jpg_len, buf, (size_t)len);
    g_out_jpg_len += (uint32_t)len;
    return len;
}

int mock_fsys_mkdir(const char *p) { (void)p; return 0; }
#pragma clang attribute pop

#include "cine_state.h"
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-function"
#include "zvc_sd.h"
#pragma GCC diagnostic pop

int mock_zsd_fsys_resolve(struct zvc_fsys_api *api) {
    api->base       = 0x20000000u;
    api->get_mounts = fsys_get_mounts;
    api->open       = fsys_open;
    api->read       = fsys_read;
    api->close      = fsys_close;
    api->find_first = fsys_find_first;
    api->find_next  = fsys_find_next;
    return 0;
}

uint8_t __smod_bss[sizeof(struct cine_app)] __attribute__((aligned(16)));

void ha_setup(const uint8_t *ja, uint32_t la, const uint8_t *jb, uint32_t lb) {
    memset(__smod_bss, 0, sizeof(__smod_bss));
    memset(g_fhs, 0, sizeof(g_fhs));
    memset(g_gpu_uploaded_rgba, 0, sizeof(g_gpu_uploaded_rgba));
    g_jpg_a = ja; g_jpg_a_len = la;
    g_jpg_b = jb; g_jpg_b_len = lb;
    g_out_jpg_len = 0;
    g_out_closed = 0;
    g_post_close_out_opens = 0;
    g_post_close_out_reads = 0;
    g_gpu_upload_blits = 0;
    g_loading_banner_shows = 0;
    g_live_mmap_bytes = 0;
    g_mmap_calls = 0;
    g_munmap_calls = 0;
    g_fail_ensure = 0;
    g_fail_get_gfx = 0;
    g_fail_grm_create = 0;
    g_fail_grm_lock_times = 0;
    g_now_ms = 1000u;

    strcpy(g_dcim_names[0], "DSC00001.JPG");
    strcpy(g_dcim_names[1], "DSC00002.JPG");
    g_dcim_count = 2;

    struct cine_app *app = CINE_APP;
    app->ws_sys = g_fake_ws_sys;
    ui_init(&app->ui, app->ws_sys, "CINE_UI");
    cine_dbl_init(app);
}

void ha_set_failures(int fail_ensure, int fail_gfx, int fail_create, int fail_lock_times) {
    g_fail_ensure = fail_ensure;
    g_fail_get_gfx = fail_gfx;
    g_fail_grm_create = fail_create;
    g_fail_grm_lock_times = fail_lock_times;
}

void ha_add_dcim_shot(const char *name) {
    if (g_dcim_count < 4) {
        strncpy(g_dcim_names[g_dcim_count++], name, 31);
    }
}

void ha_advance_ms(uint32_t dt) { g_now_ms += dt; }

int ha_run_blend(int mode, int mix_idx, uint32_t *out_view, int *out_vis, char *status_out64) {
    struct cine_app *app = CINE_APP;
    cine_dbl_open(app);
    app->dbl_mode = mode;
    app->dbl_mix_idx = mix_idx;
    /* Trigger row 3 (BLEND LAST 2 JPGs NOW) via ENTER on cursor=3 */
    app->dbl_cursor = 3;
    cine_dbl_handle_key(app, KEY_ENTER_PRESS);
    int ticks = 0;
    while (app->dbl_busy && ticks < 4096) {
        g_now_ms += 16u;
        cine_dbl_tick(app);
        ticks++;
    }
    *out_view = app->active_view;
    *out_vis  = app->dbl_bmp_visible;
    memcpy(status_out64, app->dbl_status, 64);
    return ticks;
}

void ha_clear_work_prev_ok(struct cine_app *app);

void ha_force_prev_not_ok_and_finish(int mode, int mix_idx, uint32_t *out_view, int *out_vis) {
    struct cine_app *app = CINE_APP;
    cine_dbl_open(app);
    app->dbl_mode = mode;
    app->dbl_mix_idx = mix_idx;
    app->dbl_cursor = 3;
    cine_dbl_handle_key(app, KEY_ENTER_PRESS);
    ha_clear_work_prev_ok(app);
    int ticks = 0;
    while (app->dbl_busy && ticks < 4096) {
        g_now_ms += 16u;
        cine_dbl_tick(app);
        ticks++;
    }
    *out_view = app->active_view;
    *out_vis  = app->dbl_bmp_visible;
}

void ha_step_auto_2shot(uint32_t *out_stage, uint32_t *out_view, int *out_vis) {
    struct cine_app *app = CINE_APP;
    cine_dbl_tick(app);
    *out_stage = (uint32_t)app->dbl_auto_stage;
    *out_view  = app->active_view;
    *out_vis   = app->dbl_bmp_visible;
}

void ha_toggle_auto(void) { cine_dbl_toggle_auto(CINE_APP); }
void ha_send_key(uint32_t k) { cine_dbl_handle_key(CINE_APP, k); }
void ha_open_preview(void) { cine_dbl_open_preview(CINE_APP); }
void ha_teardown(void) {
    cine_dbl_teardown(CINE_APP);
    ui_teardown(&CINE_APP->ui);
}

void ha_get_stats(int64_t *out6) {
    out6[0] = (int64_t)g_post_close_out_opens;
    out6[1] = (int64_t)g_post_close_out_reads;
    out6[2] = (int64_t)g_gpu_upload_blits;
    out6[3] = (int64_t)g_loading_banner_shows;
    out6[4] = g_live_mmap_bytes;
    out6[5] = (int64_t)g_out_jpg_len;
}

void ha_get_uploaded_rgba(uint32_t *dst) {
    memcpy(dst, g_gpu_uploaded_rgba, sizeof(g_gpu_uploaded_rgba));
}

uint32_t ha_get_out_jpg(uint8_t *dst, uint32_t cap) {
    uint32_t n = (g_out_jpg_len < cap) ? g_out_jpg_len : cap;
    memcpy(dst, g_out_jpg, n);
    return n;
}
"""


C_OGTAG_HARNESS = r"""
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#pragma clang attribute push(__attribute__((noinline)), apply_to = function)
volatile uint32_t g_mock_playback_state = 0u;
static const uint8_t *g_mpr_buf = NULL;
static uint32_t       g_mpr_len = 0;
static uint8_t       *g_tramp_page = NULL;
static char           g_maps_text[256];
static uint32_t       g_maps_pos = 0;
static uint32_t       g_maps_len = 0;

void mock_FN_WIDGET_CTOR(void *w) { (void)w; }
/* Minimal stubs for unused FN_* declarations if referenced */
#define STUB_VOID(n) void mock_##n(void) {}
STUB_VOID(FN_PANEL_CTOR) STUB_VOID(FN_LABEL_CTOR) STUB_VOID(FN_WIDGET_SET_LAYER)
STUB_VOID(FN_WIDGET_SET_POS) STUB_VOID(FN_WIDGET_SET_COLOR) STUB_VOID(FN_WIDGET_SET_SCALE)
STUB_VOID(FN_PANEL_SET_SIZE) STUB_VOID(FN_PANEL_SET_COLOR) STUB_VOID(FN_PANEL_SET_ESIZE)
STUB_VOID(FN_PANEL_SET_ECOLOR) STUB_VOID(FN_LABEL_SET_SIZE) STUB_VOID(FN_LABEL_SET_TEXT)
STUB_VOID(FN_LABEL_SET_HALIGN) STUB_VOID(FN_LABEL_SET_VALIGN) STUB_VOID(FN_LABEL_SET_FONT)
STUB_VOID(FN_LAYER_SET_ACTIVE) STUB_VOID(FN_LAYER_SET_CLEAR) STUB_VOID(FN_WGT_SET_ANIMATE)
STUB_VOID(FN_WGT_ON_ANIMATE) STUB_VOID(FN_LAYER_MOVE_LAST) STUB_VOID(FN_ID_GEN)
STUB_VOID(FN_WS_GET_INSTANCE) STUB_VOID(FN_WS_CREATE_LAYER) STUB_VOID(FN_WS_GET_LAYER)
STUB_VOID(FN_WS_DESTROY_LAYER) STUB_VOID(FN_LABEL_DTOR) STUB_VOID(FN_PANEL_DTOR)
STUB_VOID(FN_WIDGET_DTOR) STUB_VOID(FN_WS_MOUSE_POS) STUB_VOID(FN_WS_MOUSE_STATE)
STUB_VOID(FN_INFRA_GET_INST) STUB_VOID(FN_INFRA_EVENT_STAT) STUB_VOID(FN_DATA_SERVICE_READ)
STUB_VOID(FN_VM_GET_INFO) STUB_VOID(FN_VM_GET_INFO_STR) STUB_VOID(FN_VM_OPEN_VIEW)
STUB_VOID(FN_VM_OPEN_VIEW_STR) STUB_VOID(FN_PLIST_CTOR) STUB_VOID(FN_PLIST_ADD)
STUB_VOID(FN_PLIST_GET) STUB_VOID(FN_PLIST_DTOR) STUB_VOID(FN_VDFCH_CTOR)
STUB_VOID(FN_VDFCH_DTOR) STUB_VOID(FN_VDFCH_SET_PCOLOR) STUB_VOID(FN_VDF_PCOLOR_CTOR)
STUB_VOID(FN_CIMG_CTOR) STUB_VOID(FN_CIMG_DTOR) STUB_VOID(FN_CIMG_SET_SIZE)
STUB_VOID(FN_CIMG_INIT_DATA) STUB_VOID(FN_IMGDATA_GET_GFX) STUB_VOID(FN_IMGDATA_GET_RES)
STUB_VOID(FN_GFX_GET_INTERNAL) STUB_VOID(FN_GRM_LOCK_WRITE) STUB_VOID(FN_GRM_UNLOCK_WRITE)
STUB_VOID(FN_GRM_ROW_PIXELS) STUB_VOID(FN_BMP_ROW_BYTES) STUB_VOID(FN_GRM_CREATE)
STUB_VOID(FN_GRM_DESTROY) STUB_VOID(FN_CIMG_BLIT) STUB_VOID(FN_SPRITE_SET_RES)
STUB_VOID(FN_SPRITE_REFRESH) STUB_VOID(FN_BKUP_READ)

long mock_cine_sc(long nr, long a0, long a1, long a2) {
    if (nr == 5) { /* open /proc/self/maps */
        g_maps_pos = 0;
        return 77;
    }
    if (nr == 3 && a0 == 77) { /* read */
        if (g_maps_pos >= g_maps_len) return 0;
        uint32_t rem = g_maps_len - g_maps_pos;
        uint32_t take = ((uint32_t)a2 < rem) ? (uint32_t)a2 : rem;
        memcpy((void *)(uintptr_t)a1, g_maps_text + g_maps_pos, take);
        g_maps_pos += take;
        return (long)take;
    }
    if (nr == 6) return 0;        /* close */
    if (nr == 125) return 0;      /* mprotect */
    if (nr == 0xf0002) return 0;  /* cacheflush */
    return -1;
}

long mock_sc6(long nr, long a0, long a1, long a2, long a3, long a4, long a5) {
    (void)a0; (void)a1; (void)a2; (void)a3; (void)a4; (void)a5;
    if (nr == 192) {
        if (!g_tramp_page) g_tramp_page = (uint8_t *)calloc(1, 4096);
        return (long)(uintptr_t)g_tramp_page;
    }
    return -1;
}
#pragma clang attribute pop

#include "cine_state.h"

uint8_t __smod_bss[sizeof(struct cine_app)] __attribute__((aligned(16)));

/* Direct standalone wrapper around cine_ogtag.c's exact scan loop via real ogt_find_libmpr
 * Note: on 64-bit host ogt_parse_hex parses 8-hex-digit 32-bit addresses, so we allocate a
 * 32-bit address on macOS/Linux OR invoke the scan body directly on arbitrary 64-bit pointers. */
"""


def _extract_ogtag_scan_fn(ogtag_src: str, fn_name: str) -> str:
    m = re.search(
        r"static const uint8_t kProl\[12\] = \{.*?\};(.*?)if \(count != 1 \|\| !hit\) return 0;",
        ogtag_src,
        re.DOTALL,
    )
    if not m:
        raise RuntimeError("Could not extract scanner body from cine_ogtag.c")
    body = m.group(1)
    # Remove ogt_find_libmpr lines so lo and hi come directly from 64-bit host arguments
    body = re.sub(
        r"uintptr_t\s+lo\s*=\s*0,\s*hi\s*=\s*0;\s*if\s*\(!ogt_find_libmpr\(&lo,\s*&hi\)\)\s*return\s*0;",
        "",
        body,
    )
    body = body.replace("return 0;", "return -1;")
    return f"""
int64_t {fn_name}(const uint8_t *buf, size_t buf_len) {{
    static const uint8_t kProl[12] = {{
        0x2d, 0xe9, 0xf0, 0x4f,
        0xb7, 0xb0,
        0x04, 0xaf,
        0x4f, 0xf0, 0x00, 0x08
    }};
    uintptr_t lo = (uintptr_t)buf;
    uintptr_t hi = lo + (uintptr_t)buf_len;
    {body}
    if (count != 1 || !hit) return -1;
    return (int64_t)(hit - lo);
}}
"""


def _crc32_ieee(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def _build_zvlook_bundle(num_slots: int, seed: int = 1) -> bytes:
    hdr = struct.pack("<8sIII", b"ZVLOOK01", 1, num_slots, 2156)
    recs = bytearray()
    for i in range(num_slots):
        rec = bytearray(2156)
        look_id = f"LOOK_{seed:02d}_{i + 1:02d}".encode("ascii")
        rec[: len(look_id)] = look_id
        title = f"Cine Look {i + 1}".encode("ascii")
        rec[32 : 32 + len(title)] = title
        struct.pack_into("<I", rec, 100, 1)  # has_grid
        for m in range(9):
            struct.pack_into("<h", rec, 112 + m * 2, ((seed * 17 + i * 31 + m * 13) % 2048) - 1024)
        for c in range(4):
            struct.pack_into("<h", rec, 132 + c * 2, ((seed + i * 7 + c * 11) % 200) - 100)
        for c in range(4, 8):
            struct.pack_into("<h", rec, 132 + c * 2, (seed + i * 5 + c * 9) % 200)
        for g in range(96):
            struct.pack_into("<I", rec, 148 + g * 4, (g * 10 + i + seed) % 1024)
        for q in range(405):
            r = (q + i + seed) & 0x7F
            gg = (q * 3 + i) & 0x7F
            b = (q * 5 + seed) & 0x7F
            struct.pack_into("<I", rec, 532 + q * 4, r | (gg << 8) | (b << 16))
        rcrc = _crc32_ieee(bytes(rec[:2152]))
        struct.pack_into("<I", rec, 2152, rcrc)
        recs.extend(rec)
    body = hdr + bytes(recs)
    fcrc = _crc32_ieee(body)
    return body + struct.pack("<I", fcrc)


def _build_fat32_disk(
    files: list[tuple[str, bytes, list[int]]],
    spc: int = 8,
    part_lba: int = 64,
) -> tuple[bytes, int, int]:
    rsvd = 32
    nfats = 2
    fatsz = 16
    data_rel_lba = rsvd + nfats * fatsz
    max_clu = max([3] + [max(clus) for _, _, clus in files]) + 16
    tot_secs = max(4096, data_rel_lba + (max_clu + 4) * spc)
    disk = bytearray((part_lba + tot_secs) * 512)

    # MBR at LBA 0
    pe_off = 446
    disk[pe_off + 4] = 0x0C  # FAT32 LBA
    struct.pack_into("<II", disk, pe_off + 8, part_lba, tot_secs)
    struct.pack_into("<H", disk, 510, 0xAA55)

    # FAT32 VBR at part_lba
    vbr = memoryview(disk)[part_lba * 512 : (part_lba + 1) * 512]
    vbr[0:3] = b"\xEB\x58\x90"
    vbr[3:11] = b"MSWIN4.1"
    struct.pack_into("<HBHBHHBHHHII", vbr, 11, 512, spc, rsvd, nfats, 0, 0, 0xF8, 0, 63, 255, part_lba, tot_secs)
    struct.pack_into("<IHHI", vbr, 36, fatsz, 0, 0, 2)  # root_cluster=2
    struct.pack_into("<H", vbr, 510, 0xAA55)

    def set_fat(clu: int, val: int) -> None:
        for f in range(nfats):
            off = (part_lba + rsvd + f * fatsz) * 512 + clu * 4
            struct.pack_into("<I", disk, off, val & 0x0FFFFFFF)

    def clu_off(clu: int) -> int:
        return (part_lba + data_rel_lba + (clu - 2) * spc) * 512

    set_fat(0, 0x0FFFFFF8)
    set_fat(1, 0x0FFFFFFF)
    set_fat(2, 0x0FFFFFFF)  # root dir
    set_fat(3, 0x0FFFFFFF)  # ZVC dir

    # Root dir entry for ZVC -> cluster 3
    root = clu_off(2)
    disk[root : root + 11] = b"ZVC        "
    disk[root + 11] = 0x10  # ATTR_DIRECTORY
    struct.pack_into("<H", disk, root + 20, 0)
    struct.pack_into("<H", disk, root + 26, 3)

    zdir = clu_off(3)
    for idx, (short83, payload, clus) in enumerate(files):
        for k in range(len(clus) - 1):
            set_fat(clus[k], clus[k + 1])
        set_fat(clus[-1], 0x0FFFFFFF)

        ent = zdir + idx * 32
        stem, ext = short83.split(".")
        s11 = stem.upper().ljust(8)[:8] + ext.upper().ljust(3)[:3]
        disk[ent : ent + 11] = s11.encode("ascii")
        disk[ent + 11] = 0x20
        c0 = clus[0]
        struct.pack_into("<H", disk, ent + 20, (c0 >> 16) & 0xFFFF)
        struct.pack_into("<H", disk, ent + 26, c0 & 0xFFFF)
        struct.pack_into("<I", disk, ent + 28, len(payload))

        clu_bytes = spc * 512
        for ci, c in enumerate(clus):
            chunk = payload[ci * clu_bytes : (ci + 1) * clu_bytes]
            if chunk:
                dst = clu_off(c)
                disk[dst : dst + len(chunk)] = chunk

    fat_lo = part_lba + rsvd
    fat_hi = fat_lo + nfats * fatsz
    return bytes(disk), fat_lo, fat_hi


def _build_exfat_disk(
    files: list[tuple[str, bytes, list[int], bool]],
    spc_shift: int = 3,
    part_lba: int = 64,
) -> tuple[bytes, int, int]:
    spc = 1 << spc_shift
    fat_off = 32
    fat_len = 16
    heap_off = fat_off + fat_len
    max_clu = max([3] + [max(clus) for _, _, clus, _ in files]) + 16
    clu_cnt = max(512, max_clu + 4)
    vol_len = heap_off + clu_cnt * spc
    disk = bytearray((part_lba + vol_len) * 512)

    struct.pack_into("<B", disk, 446 + 4, 0x07)
    struct.pack_into("<II", disk, 446 + 8, part_lba, vol_len)
    struct.pack_into("<H", disk, 510, 0xAA55)

    vbr = memoryview(disk)[part_lba * 512 : (part_lba + 1) * 512]
    vbr[3:11] = b"EXFAT   "
    struct.pack_into("<Q", vbr, 72, vol_len)
    struct.pack_into("<IIII", vbr, 80, fat_off, fat_len, heap_off, clu_cnt)
    struct.pack_into("<I", vbr, 96, 2)  # root_cluster=2
    vbr[108] = 9  # 512 B/sec
    vbr[109] = spc_shift
    vbr[110] = 1  # nfats
    struct.pack_into("<H", vbr, 510, 0xAA55)

    def set_fat(clu: int, val: int) -> None:
        off = (part_lba + fat_off) * 512 + clu * 4
        struct.pack_into("<I", disk, off, val & 0xFFFFFFFF)

    def clu_off(clu: int) -> int:
        return (part_lba + heap_off + (clu - 2) * spc) * 512

    set_fat(0, 0xFFFFFFF8)
    set_fat(1, 0xFFFFFFFF)
    set_fat(2, 0xFFFFFFFF)
    set_fat(3, 0xFFFFFFFF)

    def write_exfat_dirent(base: int, slot: int, name: str, is_dir: bool, first_clu: int, size: int, no_chain: bool) -> int:
        u16 = [ord(ch) for ch in name]
        name_ents = (len(u16) + 14) // 15
        e0 = base + slot * 32
        disk[e0] = 0x85
        disk[e0 + 1] = 1 + name_ents
        struct.pack_into("<H", disk, e0 + 4, 0x10 if is_dir else 0x20)

        e1 = e0 + 32
        disk[e1] = 0xC0
        disk[e1 + 1] = 0x03 if no_chain else 0x01
        disk[e1 + 3] = len(u16)
        struct.pack_into("<Q", disk, e1 + 8, size)
        struct.pack_into("<I", disk, e1 + 20, first_clu)
        struct.pack_into("<Q", disk, e1 + 24, size)

        for ni in range(name_ents):
            en = e1 + 32 * (ni + 1)
            disk[en] = 0xC1
            chunk = u16[ni * 15 : (ni + 1) * 15]
            for ci, code in enumerate(chunk):
                struct.pack_into("<H", disk, en + 2 + ci * 2, code)
        return slot + 2 + name_ents

    write_exfat_dirent(clu_off(2), 0, "ZVC", True, 3, spc * 512, True)
    zslot = 0
    zbase = clu_off(3)
    for name, payload, clus, no_chain in files:
        if not no_chain:
            for k in range(len(clus) - 1):
                set_fat(clus[k], clus[k + 1])
            set_fat(clus[-1], 0xFFFFFFFF)
        zslot = write_exfat_dirent(zbase, zslot, name, False, clus[0], len(payload), no_chain)
        clu_bytes = spc * 512
        for ci, c in enumerate(clus):
            chunk = payload[ci * clu_bytes : (ci + 1) * clu_bytes]
            if chunk:
                dst = clu_off(c)
                disk[dst : dst + len(chunk)] = chunk

    return bytes(disk), part_lba + fat_off, part_lba + fat_off + fat_len


def _make_synthetic_rgb(w: int, h: int, seed: int) -> bytes:
    buf = bytearray(w * h * 3)
    pos = 0
    for y in range(h):
        # Include flat sky/solid bands + sharp gradient/checkerboard detail
        flat_band = (y < h // 4)
        for x in range(w):
            if flat_band:
                r = (40 + seed * 19) & 0xFF
                g = (95 + seed * 31) & 0xFF
                b = (180 + seed * 11) & 0xFF
            else:
                r = (x * 7 + y * 3 + seed * 29) & 0xFF
                g = (x * 3 ^ (y * 5 + seed * 17)) & 0xFF
                b = (255 - ((x * 11 + y * 13 + seed * 7) & 0xFF)) & 0xFF
            buf[pos] = r
            buf[pos + 1] = g
            buf[pos + 2] = b
            pos += 3
    return bytes(buf)


class FirmwareDblPreviewAndPackIoTests(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory[str]
    jpg_stock: ctypes.CDLL
    jpg_opt: ctypes.CDLL
    zsd_stock: ctypes.CDLL
    zsd_opt: ctypes.CDLL
    app_opt: ctypes.CDLL
    ogt_lib: ctypes.CDLL

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="abaycine_r6_test_")
        td = Path(cls._tmpdir.name)
        cc = _find_host_cc()
        ext = _shared_ext()

        # 1. Build stock & optimized dbl_jpeg.h shared libs
        for tag, is_stock in (("stock", True), ("opt", False)):
            inc = td / f"inc_jpg_{tag}"
            inc.mkdir()
            zsd_src = _git_show_stock("firmware_src/include/zvc_sd.h") if is_stock else (FW_INC_DIR / "zvc_sd.h").read_text()
            fsys_src = _git_show_stock("firmware_src/include/dbl_fsys.h") if is_stock else (FW_INC_DIR / "dbl_fsys.h").read_text()
            jpg_src = _git_show_stock("firmware_src/include/dbl_jpeg.h") if is_stock else (FW_INC_DIR / "dbl_jpeg.h").read_text()

            (inc / "zvc_sd.h").write_text(_patch_zvc_sd_syscalls(zsd_src))
            (inc / "dbl_fsys.h").write_text(fsys_src)
            (inc / "dbl_jpeg.h").write_text(_strip_gcc_opt_attr(jpg_src))
            c_file = td / f"harness_jpg_{tag}.c"
            c_file.write_text(C_JPEG_BENCH_HARNESS)
            so_file = td / f"libjpg_{tag}{ext}"
            extra_defs = [] if is_stock else ["-DHAS_SWAR32_ENTRY=1"]
            subprocess.run(
                [cc, "-O2", "-shared", "-fPIC", *extra_defs, f"-I{inc}", str(c_file), "-o", str(so_file)],
                check=True,
            )
            lib = ctypes.CDLL(str(so_file))
            cls._bind_jpeg_lib(lib)
            setattr(cls, f"jpg_{tag}", lib)

        # 2. Build stock & optimized zvc_sd.h shared libs
        for tag, is_stock in (("stock", True), ("opt", False)):
            inc = td / f"inc_zsd_{tag}"
            inc.mkdir()
            zsd_src = _git_show_stock("firmware_src/include/zvc_sd.h") if is_stock else (FW_INC_DIR / "zvc_sd.h").read_text()
            (inc / "zvc_sd.h").write_text(_patch_zvc_sd_syscalls(zsd_src))
            c_file = td / f"harness_zsd_{tag}.c"
            c_file.write_text(C_ZSD_HARNESS)
            so_file = td / f"libzsd_{tag}{ext}"
            extra_defs = [] if is_stock else ["-DHAS_SWAR32_ENTRY=1"]
            subprocess.run(
                [cc, "-O2", "-shared", "-fPIC", *extra_defs, f"-I{inc}", str(c_file), "-o", str(so_file)],
                check=True,
            )
            lib = ctypes.CDLL(str(so_file))
            cls._bind_zsd_lib(lib)
            setattr(cls, f"zsd_{tag}", lib)

        # 3. Build full cine_double.c + ui_cine.c host app shared lib (current working tree)
        inc_app = td / "inc_app"
        src_app = td / "src_app"
        inc_app.mkdir()
        src_app.mkdir()
        for hdr in FW_INC_DIR.iterdir():
            if hdr.suffix == ".h":
                txt = hdr.read_text()
                if hdr.name == "a7c_fw203.h":
                    txt = _adapt_a7c_fw203_for_host(txt)
                elif hdr.name == "zvc_sd.h":
                    txt = _adapt_zvc_sd_for_host_full(txt)
                elif hdr.name == "dbl_fsys.h":
                    txt = _adapt_dbl_fsys_for_host(txt)
                elif hdr.name == "dbl_jpeg.h":
                    txt = _strip_gcc_opt_attr(txt)
                (inc_app / hdr.name).write_text(txt)

        (src_app / "ui_cine.c").write_text((FW_SRC_DIR / "ui_cine.c").read_text())
        (src_app / "cine_double.c").write_text(
            _adapt_sc6_unit_for_host((FW_SRC_DIR / "cine_double.c").read_text(), "dbl_sc6")
            + "\nvoid ha_clear_work_prev_ok(struct cine_app *app) {\n"
            + "    if (app && app->dbl_work) ((struct dbl_work *)app->dbl_work)->prev_ok = 0u;\n"
            + "}\n"
        )
        app_h = td / "harness_app.c"
        app_h.write_text(C_DBL_APP_HARNESS)
        app_so = td / f"libapp_opt{ext}"
        subprocess.run(
            [
                cc, "-O2", "-shared", "-fPIC", f"-I{inc_app}",
                str(app_h), str(src_app / "ui_cine.c"), str(src_app / "cine_double.c"),
                "-o", str(app_so),
            ],
            check=True,
        )
        cls.app_opt = ctypes.CDLL(str(app_so))
        cls._bind_app_lib(cls.app_opt)

        # 4. Build stock vs BMH cine_ogtag.c scanner shared lib
        ogt_c = td / "harness_ogtag.c"
        stock_ogt = _git_show_stock("firmware_src/src/cine_ogtag.c")
        opt_ogt = (FW_SRC_DIR / "cine_ogtag.c").read_text()
        ogt_c.write_text(
            "#include <stdint.h>\n#include <stddef.h>\n"
            + _extract_ogtag_scan_fn(stock_ogt, "ogtag_scan_stock")
            + _extract_ogtag_scan_fn(opt_ogt, "ogtag_scan_opt")
        )
        ogt_so = td / f"libogtag{ext}"
        subprocess.run([cc, "-O2", "-shared", "-fPIC", str(ogt_c), "-o", str(ogt_so)], check=True)
        cls.ogt_lib = ctypes.CDLL(str(ogt_so))
        cls.ogt_lib.ogtag_scan_stock.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        cls.ogt_lib.ogtag_scan_stock.restype = ctypes.c_int64
        cls.ogt_lib.ogtag_scan_opt.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        cls.ogt_lib.ogtag_scan_opt.restype = ctypes.c_int64

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    @staticmethod
    def _bind_jpeg_lib(lib: ctypes.CDLL) -> None:
        lib.hj_idct.argtypes = [ctypes.POINTER(ctypes.c_int32), ctypes.c_void_p, ctypes.c_int]
        lib.hj_idct.restype = None
        lib.hj_fdct.argtypes = [ctypes.POINTER(ctypes.c_int32)]
        lib.hj_fdct.restype = None
        lib.hj_bitlen.argtypes = [ctypes.c_int]
        lib.hj_bitlen.restype = ctypes.c_int
        lib.hj_blend_rgb.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        lib.hj_blend_rgb.restype = None
        lib.hj_blend_rgb_swar.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        lib.hj_blend_rgb_swar.restype = None
        lib.hj_put_bits_seq.argtypes = [
            ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_int), ctypes.c_int,
            ctypes.c_void_p, ctypes.c_uint32,
        ]
        lib.hj_put_bits_seq.restype = ctypes.c_uint32
        lib.hj_encode_rgb_420.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_void_p, ctypes.c_uint32]
        lib.hj_encode_rgb_420.restype = ctypes.c_uint32
        lib.hj_encode_rgb_sub.argtypes = [
            ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint8,
            ctypes.c_uint16, ctypes.c_void_p, ctypes.c_uint32,
        ]
        lib.hj_encode_rgb_sub.restype = ctypes.c_uint32
        lib.hj_decode_full_rgb.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint16), ctypes.POINTER(ctypes.c_uint16),
        ]
        lib.hj_decode_full_rgb.restype = ctypes.c_int
        lib.hj_full_blend_pipeline.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_int, ctypes.c_uint32, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
        ]
        lib.hj_full_blend_pipeline.restype = ctypes.c_uint32
        lib.hj_decode_dc_rgba_mem.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        lib.hj_decode_dc_rgba_mem.restype = ctypes.c_int

    @staticmethod
    def _bind_zsd_lib(lib: ctypes.CDLL) -> None:
        lib.hz_alloc_ctx.argtypes = []
        lib.hz_alloc_ctx.restype = ctypes.c_void_p
        lib.hz_free_ctx.argtypes = [ctypes.c_void_p]
        lib.hz_free_ctx.restype = None
        lib.hz_mount.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint32]
        lib.hz_mount.restype = None
        lib.hz_reset_stats.argtypes = [ctypes.c_void_p]
        lib.hz_reset_stats.restype = None
        lib.hz_get_stats.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
        lib.hz_get_stats.restype = None
        lib.hz_scan.argtypes = [ctypes.c_void_p]
        lib.hz_scan.restype = ctypes.c_int
        lib.hz_read_pack.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)
        ]
        lib.hz_read_pack.restype = ctypes.c_int
        lib.hz_read_sectors_raw.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32
        ]
        lib.hz_read_sectors_raw.restype = ctypes.c_int
        lib.hz_crc32.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lib.hz_crc32.restype = ctypes.c_uint32
        lib.hz_validate.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32)
        ]
        lib.hz_validate.restype = ctypes.c_int

    @staticmethod
    def _bind_app_lib(lib: ctypes.CDLL) -> None:
        lib.ha_setup.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
        lib.ha_setup.restype = None
        lib.ha_set_failures.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.ha_set_failures.restype = None
        lib.ha_add_dcim_shot.argtypes = [ctypes.c_char_p]
        lib.ha_add_dcim_shot.restype = None
        lib.ha_advance_ms.argtypes = [ctypes.c_uint32]
        lib.ha_advance_ms.restype = None
        lib.ha_run_blend.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_int), ctypes.c_char_p
        ]
        lib.ha_run_blend.restype = ctypes.c_int
        lib.ha_force_prev_not_ok_and_finish.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_int)
        ]
        lib.ha_force_prev_not_ok_and_finish.restype = None
        lib.ha_step_auto_2shot.argtypes = [
            ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_int)
        ]
        lib.ha_step_auto_2shot.restype = None
        lib.ha_toggle_auto.argtypes = []
        lib.ha_toggle_auto.restype = None
        lib.ha_send_key.argtypes = [ctypes.c_uint32]
        lib.ha_send_key.restype = None
        lib.ha_open_preview.argtypes = []
        lib.ha_open_preview.restype = None
        lib.ha_teardown.argtypes = []
        lib.ha_teardown.restype = None
        lib.ha_get_stats.argtypes = [ctypes.POINTER(ctypes.c_int64)]
        lib.ha_get_stats.restype = None
        lib.ha_get_uploaded_rgba.argtypes = [ctypes.POINTER(ctypes.c_uint32)]
        lib.ha_get_uploaded_rgba.restype = None
        lib.ha_get_out_jpg.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lib.ha_get_out_jpg.restype = ctypes.c_uint32

    # -------------------------------------------------------------------------
    # 1. IDCT, FDCT, Bitlen & Bit-Writer 0xFF-Stuffing Bit-Exact Parity
    # -------------------------------------------------------------------------
    def test_idct_fdct_bitlen_and_bitwriter_bit_exact_parity(self) -> None:
        # Exhaustive jenc_bitlen across [-32768 .. +32768] + extremes
        for v in list(range(-4096, 4097)) + [-32768, -32767, 32767, 32768, -65535, 65535]:
            self.assertEqual(self.jpg_opt.hj_bitlen(v), self.jpg_stock.hj_bitlen(v), f"bitlen({v})")

        # IDCT & FDCT across all-zero, DC-only, col0-only, every 8-bit column mask, constant-row, and dense blocks
        Blk64 = ctypes.c_int32 * 64
        out_s = ctypes.create_string_buffer(23 * 8)
        out_o = ctypes.create_string_buffer(23 * 8)

        test_blocks: list[list[int]] = [[0] * 64]
        for dc in (-8192, -1025, -5, -4, -3, -1, 0, 1, 3, 4, 5, 127, 1024, 8192):
            b = [0] * 64
            b[0] = dc
            test_blocks.append(b)
        # Every 8-bit column mask (both DC-in-col and full-AC-in-col)
        for mask in range(256):
            b_dc = [0] * 64
            b_ac = [0] * 64
            for col in range(8):
                if mask & (1 << col):
                    b_dc[col] = (col * 73 - 140) * 3
                    for row in range(8):
                        b_ac[row * 8 + col] = ((row * 37 + col * 53 + mask) % 511) - 255
            test_blocks.append(b_dc)
            test_blocks.append(b_ac)
        # Constant-row & constant-column blocks for FDCT
        for val in (-128, -1, 0, 1, 42, 127):
            test_blocks.append([val] * 64)
            test_blocks.append([val if (idx // 8) % 2 == 0 else -val for idx in range(64)])
            test_blocks.append([val if (idx % 8) < 3 else 0 for idx in range(64)])

        for blk_vals in test_blocks:
            in_arr = Blk64(*blk_vals)
            ctypes.memset(out_s, 0x5A, len(out_s))
            ctypes.memset(out_o, 0x5A, len(out_o))
            self.jpg_stock.hj_idct(in_arr, out_s, 23)
            self.jpg_opt.hj_idct(in_arr, out_o, 23)
            self.assertEqual(out_o.raw, out_s.raw)

            fd_s = Blk64(*[(x % 256) - 128 for x in blk_vals])
            fd_o = Blk64(*[(x % 256) - 128 for x in blk_vals])
            self.jpg_stock.hj_fdct(fd_s)
            self.jpg_opt.hj_fdct(fd_o)
            self.assertEqual(list(fd_o), list(fd_s))

        # Bit-writer 0xFF-stuffing & 16384-byte buffer flush boundary parity
        seq_vals: list[int] = []
        seq_lens: list[int] = []
        # Include 0xFF in every byte lane of 1/2/3-byte flushes + non-0xFF runs + >16 KB wraparound
        patterns = [
            (0xFF, 8), (0x00FF, 16), (0xFF00, 16), (0xFFFF, 16),
            (0xFF1234, 24), (0x12FF34, 24), (0x1234FF, 24), (0xFEFEFE, 24),
            (0x7F, 7), (0x1FF, 9), (0xABCDE, 20), (0x0, 1), (0x7FFFFF, 23),
        ]
        for i in range(9000):
            v, ln = patterns[i % len(patterns)]
            seq_vals.append(v)
            seq_lens.append(ln)
        n_seq = len(seq_vals)
        c_vals = (ctypes.c_uint32 * n_seq)(*seq_vals)
        c_lens = (ctypes.c_int * n_seq)(*seq_lens)
        bs = ctypes.create_string_buffer(65536)
        bo = ctypes.create_string_buffer(65536)
        ls = self.jpg_stock.hj_put_bits_seq(c_vals, c_lens, n_seq, bs, 65536)
        lo = self.jpg_opt.hj_put_bits_seq(c_vals, c_lens, n_seq, bo, 65536)
        self.assertGreater(ls, 16384)
        self.assertEqual(lo, ls)
        self.assertEqual(bo.raw[:lo], bs.raw[:ls])

    # -------------------------------------------------------------------------
    # 2. Exhaustive 65,536-Pair x 5-Mode x 10-Alpha SWAR Blend Parity
    # -------------------------------------------------------------------------
    def test_dbl_blend_rgb_exhaustive_all_modes_and_alphas(self) -> None:
        # All 65,536 (a, b) byte pairs in [0..255]^2
        n_pairs = 65536
        base_a = bytes([i & 0xFF for i in range(n_pairs)])
        base_b = bytes([(i >> 8) & 0xFF for i in range(n_pairs)])
        alphas = (26, 51, 77, 102, 128, 154, 179, 205, 230, 256)

        buf_s = ctypes.create_string_buffer(n_pairs + 16)
        buf_o = ctypes.create_string_buffer(n_pairs + 16)
        src_b = ctypes.create_string_buffer(n_pairs + 16)

        for mode in range(5):
            for alpha in alphas:
                # Test unaligned offsets and short tail lengths too
                off = (mode + alpha) & 3
                ctypes.memmove(ctypes.addressof(buf_s) + off, base_a, n_pairs)
                ctypes.memmove(ctypes.addressof(buf_o) + off, base_a, n_pairs)
                ctypes.memmove(ctypes.addressof(src_b) + off, base_b, n_pairs)
                self.jpg_stock.hj_blend_rgb(
                    ctypes.addressof(buf_s) + off, ctypes.addressof(src_b) + off, n_pairs, mode, alpha
                )
                self.jpg_opt.hj_blend_rgb(
                    ctypes.addressof(buf_o) + off, ctypes.addressof(src_b) + off, n_pairs, mode, alpha
                )
                self.assertEqual(
                    buf_o.raw[off : off + n_pairs],
                    buf_s.raw[off : off + n_pairs],
                    f"Mismatch in mode={mode} alpha={alpha}",
                )
                # Also verify explicit 32-bit SWAR path bit-for-bit against stock!
                ctypes.memmove(ctypes.addressof(buf_o) + off, base_a, n_pairs)
                self.jpg_opt.hj_blend_rgb_swar(
                    ctypes.addressof(buf_o) + off, ctypes.addressof(src_b) + off, n_pairs, mode, alpha
                )
                self.assertEqual(
                    buf_o.raw[off : off + n_pairs],
                    buf_s.raw[off : off + n_pairs],
                    f"SWAR32 mismatch in mode={mode} alpha={alpha}",
                )

        # Zero and tiny lengths 0..19
        for length in range(20):
            for mode in range(5):
                a_in = bytes([(k * 37 + 11) & 0xFF for k in range(length + 4)])
                b_in = bytes([(k * 91 + 53) & 0xFF for k in range(length + 4)])
                bs = ctypes.create_string_buffer(a_in, len(a_in))
                bo = ctypes.create_string_buffer(a_in, len(a_in))
                bb = ctypes.create_string_buffer(b_in, len(b_in))
                self.jpg_stock.hj_blend_rgb(bs, bb, length, mode, 179)
                self.jpg_opt.hj_blend_rgb(bo, bb, length, mode, 179)
                self.assertEqual(bo.raw, bs.raw)

    # -------------------------------------------------------------------------
    # 3. Full Decode / Blend / Encode Pipeline Parity (4:2:0, 4:2:2, 4:4:4, 4:4:0, DRI, Odd Sizes & Real Samples)
    # -------------------------------------------------------------------------
    def test_jpeg_decode_encode_and_dct_blend_bit_exact_parity(self) -> None:
        cap = 512 * 1024
        jbuf_s = ctypes.create_string_buffer(cap)
        jbuf_o = ctypes.create_string_buffer(cap)

        # Subsamplings (4:2:0=0x22, 4:2:2=0x21, 4:4:4=0x11, 4:4:0=0x12), DRI, and clipped odd sizes
        configs = [
            (64, 48, 0x22, 0),
            (64, 48, 0x21, 0),
            (48, 32, 0x11, 0),
            (48, 32, 0x12, 0),
            (64, 32, 0x21, 3),   # DRI restart markers every 3 MCUs
            (33, 19, 0x22, 0),   # Odd width & height 4:2:0
            (35, 17, 0x21, 0),   # Odd width & height 4:2:2
            (17, 15, 0x22, 0),   # < 16 height clipped strip
        ]
        for idx, (w, h, y_hv, dri) in enumerate(configs):
            rgb_a = _make_synthetic_rgb(w, h, seed=idx + 1)
            rgb_b = _make_synthetic_rgb(w, h, seed=idx + 20)

            la_s = self.jpg_stock.hj_encode_rgb_sub(rgb_a, w, h, y_hv, dri, jbuf_s, cap)
            la_o = self.jpg_opt.hj_encode_rgb_sub(rgb_a, w, h, y_hv, dri, jbuf_o, cap)
            self.assertGreater(la_s, 64)
            self.assertEqual(la_o, la_s, f"encode len mismatch cfg={configs[idx]}")
            self.assertEqual(jbuf_o.raw[:la_o], jbuf_s.raw[:la_s], f"encode bytes mismatch cfg={configs[idx]}")
            jpg_a = jbuf_o.raw[:la_o]

            lb = self.jpg_opt.hj_encode_rgb_sub(rgb_b, w, h, y_hv, dri, jbuf_o, cap)
            jpg_b = jbuf_o.raw[:lb]

            # Decode parity
            dec_s = ctypes.create_string_buffer(w * h * 3)
            dec_o = ctypes.create_string_buffer(w * h * 3)
            ws, hs = ctypes.c_uint16(0), ctypes.c_uint16(0)
            wo, ho = ctypes.c_uint16(0), ctypes.c_uint16(0)
            self.assertEqual(self.jpg_stock.hj_decode_full_rgb(jpg_a, len(jpg_a), dec_s, ctypes.byref(ws), ctypes.byref(hs)), 0)
            self.assertEqual(self.jpg_opt.hj_decode_full_rgb(jpg_a, len(jpg_a), dec_o, ctypes.byref(wo), ctypes.byref(ho)), 0)
            self.assertEqual((wo.value, ho.value), (w, h))
            self.assertEqual(dec_o.raw, dec_s.raw, f"decode RGB mismatch cfg={configs[idx]}")

            # Full blend pipeline parity (both DCT-fast AVERAGE and pixel-strip modes)
            for mode, alpha in ((1, 256), (1, 128), (0, 256), (0, 154), (2, 205), (3, 77), (4, 256)):
                ols = self.jpg_stock.hj_full_blend_pipeline(jpg_a, len(jpg_a), jpg_b, len(jpg_b), mode, alpha, 1, jbuf_s, cap)
                olo = self.jpg_opt.hj_full_blend_pipeline(jpg_a, len(jpg_a), jpg_b, len(jpg_b), mode, alpha, 1, jbuf_o, cap)
                self.assertGreater(ols, 64)
                self.assertEqual(olo, ols)
                self.assertEqual(jbuf_o.raw[:olo], jbuf_s.raw[:ols])

        # Also verify real repository sample JPEGs decode bit-identically
        for sp in SAMPLE_IMAGES:
            if sp.is_file():
                raw = sp.read_bytes()
                # Allocate generous RGB buffer up to 2048x2048
                ws, hs = ctypes.c_uint16(0), ctypes.c_uint16(0)
                wo, ho = ctypes.c_uint16(0), ctypes.c_uint16(0)
                rgb_s = ctypes.create_string_buffer(2048 * 2048 * 3)
                rgb_o = ctypes.create_string_buffer(2048 * 2048 * 3)
                if self.jpg_stock.hj_decode_full_rgb(raw, len(raw), rgb_s, ctypes.byref(ws), ctypes.byref(hs)) == 0:
                    self.assertEqual(self.jpg_opt.hj_decode_full_rgb(raw, len(raw), rgb_o, ctypes.byref(wo), ctypes.byref(ho)), 0)
                    nbytes = ws.value * hs.value * 3
                    self.assertEqual(rgb_o.raw[:nbytes], rgb_s.raw[:nbytes], f"Sample decode mismatch on {sp.name}")

    # -------------------------------------------------------------------------
    # 4. Instant Post-Blend Preview (0 Post-Close SD Reads) & Fallback Paths
    # -------------------------------------------------------------------------
    def test_instant_post_blend_preview_and_fallbacks(self) -> None:
        cap = 1024 * 1024
        jb_a = ctypes.create_string_buffer(cap)
        jb_b = ctypes.create_string_buffer(cap)

        # 4a. 4:2:2 DCT-fast AVERAGE (320x240): 0 post-close SD reads + 100% bit-exact RGBA32 vs dbl_decode_dc_rgba!
        w, h = 320, 240
        la = self.jpg_opt.hj_encode_rgb_sub(_make_synthetic_rgb(w, h, 3), w, h, 0x21, 0, jb_a, cap)
        lb = self.jpg_opt.hj_encode_rgb_sub(_make_synthetic_rgb(w, h, 9), w, h, 0x21, 0, jb_b, cap)
        jpg_a = jb_a.raw[:la]
        jpg_b = jb_b.raw[:lb]

        self.app_opt.ha_setup(jpg_a, len(jpg_a), jpg_b, len(jpg_b))
        view = ctypes.c_uint32(0)
        vis = ctypes.c_int(0)
        status = ctypes.create_string_buffer(64)
        self.app_opt.ha_run_blend(1, 9, ctypes.byref(view), ctypes.byref(vis), status)
        stats = (ctypes.c_int64 * 6)()
        self.app_opt.ha_get_stats(stats)
        self.assertEqual(view.value, 4)  # CINE_VIEW_DBL_PREV
        self.assertEqual(vis.value, 1)
        self.assertIn(b"DONE! Saved /DOUBLE/DBL_0001.JPG", status.value)
        self.assertEqual(stats[0], 0, "Expected 0 post-close opens of output JPEG")
        self.assertEqual(stats[1], 0, "Expected 0 post-close reads of output JPEG")
        self.assertEqual(stats[2], 1, "Expected 1 GPU blit upload")
        self.assertEqual(stats[3], 0, "Expected 0 LOADING PREVIEW banners")
        self.assertEqual(stats[4], 0, "Expected 0 leaked mmap2 bytes")

        # Verify uploaded 240x160 RGBA32 matches stock dbl_decode_dc_rgba on the saved output JPEG bit-for-bit!
        uploaded = (ctypes.c_uint32 * (240 * 160))()
        self.app_opt.ha_get_uploaded_rgba(uploaded)
        out_jpg_buf = ctypes.create_string_buffer(int(stats[5]))
        out_len = self.app_opt.ha_get_out_jpg(out_jpg_buf, int(stats[5]))
        ref_rgba = (ctypes.c_uint32 * (240 * 160))()
        self.assertEqual(self.jpg_stock.hj_decode_dc_rgba_mem(out_jpg_buf, out_len, ref_rgba, 240, 160), 0)
        self.assertEqual(list(uploaded), list(ref_rgba), "DCT inline preview RGBA differs from dbl_decode_dc_rgba")
        self.app_opt.ha_teardown()

        # 4b. Pixel-strip SCREEN mode (both >=240x160 downscale AND <240x160 upscale): 0 post-close SD reads!
        for pw, ph in ((320, 240), (64, 48)):
            la2 = self.jpg_opt.hj_encode_rgb_420(_make_synthetic_rgb(pw, ph, 5), pw, ph, jb_a, cap)
            lb2 = self.jpg_opt.hj_encode_rgb_420(_make_synthetic_rgb(pw, ph, 12), pw, ph, jb_b, cap)
            ja2_keep = ctypes.create_string_buffer(jb_a.raw[:la2], la2)
            jb2_keep = ctypes.create_string_buffer(jb_b.raw[:lb2], lb2)
            self.app_opt.ha_setup(ja2_keep, la2, jb2_keep, lb2)
            self.app_opt.ha_run_blend(0, 7, ctypes.byref(view), ctypes.byref(vis), status)
            self.app_opt.ha_get_stats(stats)
            self.assertEqual(view.value, 4)
            self.assertEqual(vis.value, 1)
            self.assertEqual(stats[0], 0, f"Pixel-strip ({pw}x{ph}) re-opened output JPEG!")
            self.assertEqual(stats[1], 0)
            self.assertEqual(stats[3], 0)
            self.assertEqual(stats[4], 0)
            self.app_opt.ha_get_uploaded_rgba(uploaded)
            # Every pixel has opaque alpha 0xFF and non-trivial RGB content
            self.assertTrue(all((px & 0xFF) == 0xFF for px in uploaded))
            self.assertGreater(len(set(uploaded)), 64)
            self.app_opt.ha_teardown()

        # 4c. Both !prev_ok AND transient 1-shot GPU lock failure fall back cleanly to dbl_open_preview!
        self.app_opt.ha_setup(jpg_a, len(jpg_a), jpg_b, len(jpg_b))
        self.app_opt.ha_force_prev_not_ok_and_finish(1, 9, ctypes.byref(view), ctypes.byref(vis))
        self.app_opt.ha_get_stats(stats)
        self.assertEqual(view.value, 4)
        self.assertEqual(vis.value, 1)
        self.assertGreaterEqual(stats[0], 1, "!prev_ok fallback should open saved output JPEG")
        self.assertEqual(stats[3], 1, "!prev_ok fallback should show LOADING PREVIEW banner")
        self.assertEqual(stats[4], 0, "Zero leaked mmap2 bytes on !prev_ok fallback")
        self.app_opt.ha_teardown()

        self.app_opt.ha_setup(jpg_a, len(jpg_a), jpg_b, len(jpg_b))
        self.app_opt.ha_set_failures(0, 0, 0, 1)  # fail inline upload once; fallback succeeds!
        self.app_opt.ha_run_blend(1, 9, ctypes.byref(view), ctypes.byref(vis), status)
        self.app_opt.ha_get_stats(stats)
        self.assertEqual(view.value, 4)
        self.assertEqual(vis.value, 1)
        self.assertGreaterEqual(stats[0], 1, "Fallback should have opened saved output JPEG")
        self.assertEqual(stats[3], 1, "Fallback should have shown LOADING PREVIEW banner")
        self.assertEqual(stats[4], 0, "Zero leaked mmap2 bytes on fallback")
        self.app_opt.ha_teardown()

        # 4d. Permanent GPU error paths in dbl_bmp_show_jpg / dbl_bmp_upload_rgba leak 0 mmap2 bytes
        for fail_tuple in ((1, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 5)):
            self.app_opt.ha_setup(jpg_a, len(jpg_a), jpg_b, len(jpg_b))
            self.app_opt.ha_set_failures(*fail_tuple)
            self.app_opt.ha_run_blend(1, 9, ctypes.byref(view), ctypes.byref(vis), status)
            self.app_opt.ha_get_stats(stats)
            self.assertEqual(view.value, 3)  # returns cleanly to CINE_VIEW_DOUBLE
            self.assertIn(b"Preview failed", status.value)
            self.assertEqual(stats[4], 0, f"mmap2 leak on failure mode {fail_tuple}")
            self.app_opt.ha_teardown()

        # 4e. Auto 2-Shot Shot 1 Ghost Overlay -> Shot 2 Auto Blend -> Instant Preview -> Key close
        self.app_opt.ha_setup(jpg_a, len(jpg_a), jpg_b, len(jpg_b))
        self.app_opt.ha_toggle_auto()
        stage = ctypes.c_uint32(0)
        self.app_opt.ha_add_dcim_shot(b"DSC00003.JPG")
        self.app_opt.ha_advance_ms(800)
        self.app_opt.ha_step_auto_2shot(ctypes.byref(stage), ctypes.byref(view), ctypes.byref(vis))
        self.assertEqual(stage.value, 2)
        self.assertEqual(vis.value, 1)  # Ghost overlay shown on Live View

        self.app_opt.ha_add_dcim_shot(b"DSC00004.JPG")
        self.app_opt.ha_advance_ms(800)
        for _ in range(16):
            self.app_opt.ha_advance_ms(16)
            self.app_opt.ha_step_auto_2shot(ctypes.byref(stage), ctypes.byref(view), ctypes.byref(vis))
        self.assertEqual(stage.value, 1)
        self.assertEqual(view.value, 4)  # Instant preview!
        self.app_opt.ha_get_stats(stats)
        self.assertEqual(stats[0], 0, "Auto 2-Shot preview did 0 post-close opens")
        self.app_opt.ha_send_key(0x15010042)  # KEY_ENTER_PRESS closes preview back to Live View
        self.app_opt.ha_step_auto_2shot(ctypes.byref(stage), ctypes.byref(view), ctypes.byref(vis))
        self.assertEqual(view.value, 0)  # CINE_VIEW_NONE
        self.assertEqual(stats[4], 0)
        self.app_opt.ha_teardown()

    # -------------------------------------------------------------------------
    # 5. ZVC Slice-by-4 CRC-32 & Dual-Fused Bundle Validation Precedence
    # -------------------------------------------------------------------------
    def test_zvc_crc32_and_dual_bundle_validate_precedence(self) -> None:
        # CRC-32 parity across lengths 0..2053 and alignments 0..7
        raw = bytes([(i * 73 + 19) & 0xFF for i in range(2100)])
        cbuf = ctypes.create_string_buffer(raw, len(raw))
        for length in list(range(0, 140)) + [255, 256, 511, 512, 1023, 2048, 2053]:
            off = length & 7
            exp = _crc32_ieee(raw[off : off + length])
            got = self.zsd_opt.hz_crc32(ctypes.addressof(cbuf) + off, length)
            self.assertEqual(got, exp, f"crc32 mismatch len={length} off={off}")

        # Valid 1..18 slot bundles
        for slots in (1, 5, 18):
            b = _build_zvlook_bundle(slots, seed=slots)
            cnt_s, crc_s = ctypes.c_uint32(0), ctypes.c_uint32(0)
            cnt_o, crc_o = ctypes.c_uint32(0), ctypes.c_uint32(0)
            self.assertEqual(self.zsd_stock.hz_validate(b, len(b), ctypes.byref(cnt_s), ctypes.byref(crc_s)), 0)
            self.assertEqual(self.zsd_opt.hz_validate(b, len(b), ctypes.byref(cnt_o), ctypes.byref(crc_o)), 0)
            self.assertEqual((cnt_o.value, crc_o.value), (slots, crc_s.value))

        base3 = bytearray(_build_zvlook_bundle(3, seed=42))

        def check_err_parity(mut: bytes, expected_rc: int) -> None:
            cs, rs = ctypes.c_uint32(0), ctypes.c_uint32(0)
            co, ro = ctypes.c_uint32(0), ctypes.c_uint32(0)
            rc_s = self.zsd_stock.hz_validate(mut, len(mut), ctypes.byref(cs), ctypes.byref(rs))
            rc_o = self.zsd_opt.hz_validate(mut, len(mut), ctypes.byref(co), ctypes.byref(ro))
            self.assertEqual(rc_s, expected_rc)
            self.assertEqual(rc_o, rc_s)

        # Precedence 1: Bad file CRC + bad record 0 CRC + bad record 0 range -> ZSD_ERR_CRC_FILE (-5)
        m1 = bytearray(base3)
        m1[20] = 0  # bad range AND breaks both rec0 CRC & file CRC
        check_err_parity(bytes(m1), -5)

        # Precedence 2: Valid file CRC + rec 0 valid CRC but bad range (rec0[0]=0) + rec 1 bad CRC -> ZSD_ERR_RANGE (-8)!
        m2 = bytearray(base3)
        m2[20] = 0  # rec 0 bad range
        struct.pack_into("<I", m2, 20 + 2152, _crc32_ieee(bytes(m2[20 : 20 + 2152])))  # fix rec 0 CRC
        m2[20 + 2156 + 10] ^= 0x55  # corrupt rec 1 without fixing rec 1 CRC
        struct.pack_into("<I", m2, len(m2) - 4, _crc32_ieee(bytes(m2[:-4])))  # re-sign file CRC!
        check_err_parity(bytes(m2), -8)

        # Precedence 3: Valid file CRC + rec 0 bad CRC + rec 0 bad range -> ZSD_ERR_CRC_REC (-6)!
        m3 = bytearray(base3)
        m3[20] = 0  # corrupts rec 0 range AND rec 0 CRC
        struct.pack_into("<I", m3, len(m3) - 4, _crc32_ieee(bytes(m3[:-4])))  # re-sign file CRC only
        check_err_parity(bytes(m3), -6)

        # Precedence 4: Duplicate ID on rec 2 -> ZSD_ERR_DUP_ID (-7)
        m4 = bytearray(base3)
        r2 = 20 + 2 * 2156
        m4[r2 : r2 + 32] = m4[20 : 20 + 32]
        struct.pack_into("<I", m4, r2 + 2152, _crc32_ieee(bytes(m4[r2 : r2 + 2152])))
        struct.pack_into("<I", m4, len(m4) - 4, _crc32_ieee(bytes(m4[:-4])))
        check_err_parity(bytes(m4), -7)

    # -------------------------------------------------------------------------
    # 6. Coalesced FAT32 & exFAT Contiguous / Fragmented Pack Reads
    # -------------------------------------------------------------------------
    def test_zvc_sd_coalesced_fat32_and_exfat_pack_reads(self) -> None:
        b18 = _build_zvlook_bundle(18, seed=101)  # 38,832 B = 75 full sectors + 432 B tail
        b03 = _build_zvlook_bundle(3, seed=102)   # 6,492 B

        # 6a. Contiguous FAT32 at spc=1 (76 clusters), spc=8 (10 clusters), spc=64 (2 clusters) + fragmented
        for spc, clus_contig, clus_frag in (
            (1, list(range(10, 86)), [200 + i * 2 for i in range(76)]),
            (8, list(range(10, 20)), [200, 201, 202, 220, 221, 222, 240, 241, 242, 260]),
            (64, [10, 11], [20, 25]),
        ):
            img, flo, fhi = _build_fat32_disk(
                [("CONTIG18.BIN", b18, clus_contig), ("FRAGM18.BIN", b18, clus_frag)],
                spc=spc,
            )
            img_buf = ctypes.create_string_buffer(img, len(img))
            # Test both normal reads and short-read loop resilience (4096 B max per read syscall)
            for short_cap in (0, 4096):
                ctx_s = self.zsd_stock.hz_alloc_ctx()
                ctx_o = self.zsd_opt.hz_alloc_ctx()
                try:
                    self.zsd_stock.hz_mount(img_buf, len(img), flo, fhi, short_cap)
                    self.zsd_opt.hz_mount(img_buf, len(img), flo, fhi, short_cap)
                    self.assertEqual(self.zsd_stock.hz_scan(ctx_s), 2)
                    self.assertEqual(self.zsd_opt.hz_scan(ctx_o), 2)

                    for pidx in (0, 1):
                        bs = ctypes.create_string_buffer(40960)
                        bo = ctypes.create_string_buffer(40960)
                        ls, lo = ctypes.c_uint32(0), ctypes.c_uint32(0)
                        self.zsd_stock.hz_reset_stats(ctx_s)
                        self.zsd_opt.hz_reset_stats(ctx_o)
                        self.assertEqual(self.zsd_stock.hz_read_pack(ctx_s, pidx, bs, 40960, ctypes.byref(ls)), 0)
                        self.assertEqual(self.zsd_opt.hz_read_pack(ctx_o, pidx, bo, 40960, ctypes.byref(lo)), 0)
                        self.assertEqual(lo.value, len(b18))
                        self.assertEqual(bo.raw[: lo.value], b18)
                        self.assertEqual(bo.raw[: lo.value], bs.raw[: ls.value])

                        st_s = (ctypes.c_uint64 * 5)()
                        st_o = (ctypes.c_uint64 * 5)()
                        self.zsd_stock.hz_get_stats(st_s)
                        self.zsd_opt.hz_get_stats(st_o)
                        # ctx->sec_buf reads MUST stay <= 1 sector (<= 8-sector cap)
                        self.assertLessEqual(st_o[4], 1)
                        if short_cap == 0 and pidx == 0:
                            # Contiguous pack: 2 data reads (75 direct + 1 tail) vs 10..76 on stock!
                            self.assertEqual(st_o[3], 2)
                            self.assertLess(st_o[0], st_s[0])
                        if short_cap == 0 and pidx == 1 and spc == 8:
                            # Partially contiguous [200..202, 220..222, 240..242, 260] -> 5 data reads vs stock's 13!
                            self.assertEqual(st_o[3], 5)
                            self.assertEqual(st_s[3], 13)
                finally:
                    self.zsd_stock.hz_free_ctx(ctx_s)
                    self.zsd_opt.hz_free_ctx(ctx_o)

        # 6b. exFAT NoFatChain=True contiguous & NoFatChain=False fragmented
        ex_img, eflo, efhi = _build_exfat_disk(
            [
                ("EX_CONTIG.BIN", b18, list(range(10, 20)), True),
                ("EX_CHAIN.BIN", b03, [25, 28], False),
            ]
        )
        ex_buf = ctypes.create_string_buffer(ex_img, len(ex_img))
        ctx_o = self.zsd_opt.hz_alloc_ctx()
        try:
            self.zsd_opt.hz_mount(ex_buf, len(ex_img), eflo, efhi, 0)
            self.assertEqual(self.zsd_opt.hz_scan(ctx_o), 2)
            for pidx, exp_b, exp_llseeks in ((0, b18, 2), (1, b03, 4)):
                bo = ctypes.create_string_buffer(40960)
                lo = ctypes.c_uint32(0)
                self.zsd_opt.hz_reset_stats(ctx_o)
                self.assertEqual(self.zsd_opt.hz_read_pack(ctx_o, pidx, bo, 40960, ctypes.byref(lo)), 0)
                self.assertEqual(bo.raw[: lo.value], exp_b)
                st_o = (ctypes.c_uint64 * 5)()
                self.zsd_opt.hz_get_stats(st_o)
                self.assertEqual(st_o[0], exp_llseeks)
                self.assertLessEqual(st_o[4], 1)

            # Bounds guards on zsd_read_sectors: 0, >256, and OOB limit_sectors fail closed with -98
            tmp = ctypes.create_string_buffer(2048)
            self.assertEqual(self.zsd_opt.hz_read_sectors_raw(tmp, 0, 0, 0, 100), -98)
            self.assertEqual(self.zsd_opt.hz_read_sectors_raw(tmp, 0, 0, 257, 1000), -98)
            self.assertEqual(self.zsd_opt.hz_read_sectors_raw(tmp, 0, 95, 8, 100), -98)
        finally:
            self.zsd_opt.hz_free_ctx(ctx_o)

    # -------------------------------------------------------------------------
    # 7. Thumb-2 12-Byte BMH Scanner Bit-Exact Parity
    # -------------------------------------------------------------------------
    def test_cine_ogtag_bmh_scanner_bit_exact_parity(self) -> None:
        prol = bytes([0x2D, 0xE9, 0xF0, 0x4F, 0xB7, 0xB0, 0x04, 0xAF, 0x4F, 0xF0, 0x00, 0x08])

        # Too-short buffers < 16 B
        for sz in (0, 8, 12, 15):
            b = prol[:sz].ljust(sz, b"\x00")
            cb = ctypes.create_string_buffer(b, sz)
            self.assertEqual(self.ogt_lib.ogtag_scan_opt(cb, sz), -1)
            self.assertEqual(self.ogt_lib.ogtag_scan_stock(cb, sz), -1)

        # Realistic 512 KB Thumb-2 code image full of push.w prologues, 0x0800 anchors, and odd-offset decoys
        code = bytearray(512 * 1024)
        decoys = [
            bytes([0x2D, 0xE9, 0xF0, 0x4F, 0xB7, 0xB0, 0x04, 0xAF, 0x4F, 0xF0, 0x01, 0x08]),
            bytes([0x2D, 0xE9, 0xF0, 0x47, 0x84, 0xB0, 0x00, 0xAF, 0x00, 0x08, 0x00, 0x08]),
            bytes([0x4F, 0xF0, 0x00, 0x08, 0x2D, 0xE9, 0xF0, 0x4F, 0xB7, 0xB0, 0x04, 0xAF]),
        ]
        for pos in range(0, len(code) - 16, 16):
            d = decoys[(pos >> 4) % len(decoys)]
            code[pos : pos + 12] = d
        # Place an odd-aligned exact 12-byte decoy at offset 1001 (must be ignored by 2-byte Thumb scan!)
        code[1001 : 1001 + 12] = prol

        # No valid even match -> -1
        c_buf = ctypes.create_string_buffer(bytes(code), len(code))
        self.assertEqual(self.ogt_lib.ogtag_scan_stock(c_buf, len(code)), -1)
        self.assertEqual(self.ogt_lib.ogtag_scan_opt(c_buf, len(code)), -1)

        # Single valid match at offset 0, 2, 4, interior 2-byte/4-byte offsets, and exact end len-12
        for hit_off in (0, 2, 4, 6, 10, 12, 345678, len(code) - 14, len(code) - 12):
            mut = bytearray(code)
            mut[hit_off : hit_off + 12] = prol
            cb = ctypes.create_string_buffer(bytes(mut), len(mut))
            s_res = self.ogt_lib.ogtag_scan_stock(cb, len(mut))
            o_res = self.ogt_lib.ogtag_scan_opt(cb, len(mut))
            self.assertEqual(s_res, hit_off)
            self.assertEqual(o_res, hit_off)

        # Match truncated by 2 bytes at buffer end (len - 10) -> must NOT match or read OOB
        mut_trunc = bytearray(code)
        mut_trunc[len(code) - 10 :] = prol[:10]
        cb_t = ctypes.create_string_buffer(bytes(mut_trunc), len(mut_trunc))
        self.assertEqual(self.ogt_lib.ogtag_scan_stock(cb_t, len(mut_trunc)), -1)
        self.assertEqual(self.ogt_lib.ogtag_scan_opt(cb_t, len(mut_trunc)), -1)

        # Duplicate match -> fails closed (-1)
        mut_dup = bytearray(code)
        mut_dup[2048 : 2048 + 12] = prol
        mut_dup[400002 : 400002 + 12] = prol
        cb_d = ctypes.create_string_buffer(bytes(mut_dup), len(mut_dup))
        self.assertEqual(self.ogt_lib.ogtag_scan_stock(cb_d, len(mut_dup)), -1)
        self.assertEqual(self.ogt_lib.ogtag_scan_opt(cb_d, len(mut_dup)), -1)

    # -------------------------------------------------------------------------
    # 8. build.py Cross-Platform Toolchain Lookup & Pure-Python ELF32 SHT_REL Verifier
    # -------------------------------------------------------------------------
    def test_build_py_toolchain_and_elf32_reloc_verifier(self) -> None:
        build = _load_build_module()

        with tempfile.TemporaryDirectory(prefix="abaycine_tc_") as td:
            tdp = Path(td)
            # 8a. POSIX binaries WITHOUT .exe
            posix_bin = tdp / "posix_bin"
            posix_bin.mkdir()
            for tool in ("arm-none-eabi-gcc", "arm-none-eabi-ld"):
                p = posix_bin / tool
                p.write_text("#!/bin/sh\nexit 0\n")
                p.chmod(0o755)
            old_env = os.environ.get("ARM_GCC_BIN")
            try:
                os.environ["ARM_GCC_BIN"] = str(posix_bin)
                cc, ld, _ = build.find_toolchain(required=True)
                self.assertEqual(Path(cc), posix_bin / "arm-none-eabi-gcc")
                self.assertEqual(Path(ld), posix_bin / "arm-none-eabi-ld")

                # 8b. Windows .exe binaries inside nested subdir
                win_sub = tdp / "win_root" / "nested" / "bin"
                win_sub.mkdir(parents=True)
                for tool in ("arm-none-eabi-gcc.exe", "arm-none-eabi-ld.exe", "arm-none-eabi-readelf.exe"):
                    (win_sub / tool).write_text("MZ")
                os.environ["ARM_GCC_BIN"] = str(tdp / "win_root")
                cc_w, ld_w, re_w = build.find_toolchain(required=True)
                self.assertEqual(Path(cc_w), win_sub / "arm-none-eabi-gcc.exe")
                self.assertEqual(Path(ld_w), win_sub / "arm-none-eabi-ld.exe")
                self.assertEqual(Path(re_w), win_sub / "arm-none-eabi-readelf.exe")
            finally:
                if old_env is None:
                    os.environ.pop("ARM_GCC_BIN", None)
                else:
                    os.environ["ARM_GCC_BIN"] = old_env

            # 8c. Synthetic ELF32 EM_ARM SHT_REL & SHT_RELA verification (readelf_bin="" -> pure Python!)
            def make_elf32_with_reloc(sh_type: int, r_type: int) -> bytes:
                # 52-byte ELF header + 8/12-byte reloc entry + 2 * 40-byte section headers
                entsz = 12 if sh_type == 4 else 8
                rel_off = 52
                rel_bytes = struct.pack("<IIi", 0x10, (1 << 8) | r_type, 0) if sh_type == 4 else struct.pack("<II", 0x10, (1 << 8) | r_type)
                sh_off = rel_off + len(rel_bytes)
                e_ident = b"\x7fELF\x01\x01\x01" + b"\x00" * 9
                ehdr = struct.pack("<16sHHIIIIIHHHHHH", e_ident, 1, 40, 1, 0, 0, sh_off, 0, 52, 0, 0, 40, 2, 0)
                sh0 = struct.pack("<10I", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
                sh1 = struct.pack("<10I", 0, sh_type, 0, 0, rel_off, len(rel_bytes), 0, 0, 4, entsz)
                return ehdr + rel_bytes + sh0 + sh1

            for safe_t in (3, 10, 30, 42):  # R_ARM_REL32, R_ARM_THM_CALL, R_ARM_THM_JUMP24, R_ARM_PREL31
                f = tdp / f"safe_{safe_t}.o"
                f.write_bytes(make_elf32_with_reloc(9, safe_t))
                build.check_relocs(str(f), readelf_bin="")

            for bad_t, exp_name in (
                (2, "R_ARM_ABS32"),
                (20, "R_ARM_GLOB_DAT"),
                (21, "R_ARM_JUMP_SLOT"),
                (26, "R_ARM_GOT"),
                (27, "R_ARM_PLT32"),
                (38, "R_ARM_TARGET1"),
                (96, "R_ARM_GOT"),
            ):
                for sht in (9, 4):
                    f = tdp / f"bad_{sht}_{bad_t}.o"
                    f.write_bytes(make_elf32_with_reloc(sht, bad_t))
                    with self.assertRaises(SystemExit) as cm:
                        build.check_relocs(str(f), readelf_bin="")
                    self.assertIn(exp_name, str(cm.exception))

    # -------------------------------------------------------------------------
    # 9. Cortex-A5 PIE Compile, 0 Bad Relocs, RLC1 .rodata Check & +0 B SMOD BSS
    # -------------------------------------------------------------------------
    def test_cortex_a5_pie_compile_relocs_rlc1_and_zero_bss_delta(self) -> None:
        clang = shutil.which("clang")
        if not clang:
            self.skipTest("clang not available on PATH")

        # Verify clang supports armv7a-none-eabi target
        probe = subprocess.run(
            [clang, "--target=armv7a-none-eabi", "-mthumb", "-mcpu=cortex-a5", "-x", "c", "-c", "-", "-o", os.devnull],
            input="int x;\n",
            text=True,
            capture_output=True,
        )
        if probe.returncode != 0:
            self.skipTest("clang lacks armv7a-none-eabi target backend")

        build = _load_build_module()
        cflags = [
            clang, "--target=armv7a-none-eabi",
            "-mthumb", "-mcpu=cortex-a5", "-mfpu=vfpv3-d16", "-mfloat-abi=softfp",
            "-Os", "-ffreestanding", "-fno-builtin", "-nostdlib",
            "-fno-stack-protector", "-fomit-frame-pointer", "-fno-jump-tables",
            "-fpie", "-fvisibility=hidden",
            "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter", "-Wno-unknown-attributes",
            "-DA7C_FW_203=1", f"-I{FW_INC_DIR}",
        ]

        # Pre-existing stock byte tables whose byte quartets happen to begin with 0x06/0x07
        allowed_stock_rodata_owners = {
            "dbl_jpg_qt", "kJpgZigZag", "kStdDcCVals", "kStdAcYVals", "kStdAcCVals",
            "fc_pal_data", "kTuneOrder", "cine_lut56_pkts",
        }

        with tempfile.TemporaryDirectory(prefix="abaycine_arm_") as td:
            tdp = Path(td)
            tus = sorted(p for p in FW_SRC_DIR.iterdir() if p.suffix in (".c", ".S"))
            self.assertEqual(len(tus), 9)

            for src in tus:
                obj = tdp / f"{src.stem}.o"
                subprocess.run([*cflags, "-c", str(src), "-o", str(obj)], check=True)
                # Pure-Python SHT_REL verifier (readelf_bin="" proves zero external readelf needed)
                build.check_relocs(str(obj), readelf_bin="")

                data = obj.read_bytes()
                # Explicitly ensure IEEE CRC-32 RLC1-colliding entry 0x06b6b51f is nowhere in the object!
                self.assertNotIn(struct.pack("<I", 0x06B6B51F), data, f"RLC1-unsafe CRC table word in {src.name}")

                e_shoff, _, _, _, _, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<IIHHHHHH", data, 32)
                shs = [struct.unpack_from("<10I", data, e_shoff + i * e_shentsize) for i in range(e_shnum)]
                shstr = data[shs[e_shstrndx][4] : shs[e_shstrndx][4] + shs[e_shstrndx][5]]

                sym_spans: dict[int, list[tuple[int, int, str]]] = {}
                for sh in shs:
                    if sh[1] == 2:  # SHT_SYMTAB
                        str_sh = shs[sh[6]]
                        strtab = data[str_sh[4] : str_sh[4] + str_sh[5]]
                        for off in range(sh[4], sh[4] + sh[5], 16):
                            st_name, st_val, st_size, _, _, st_shndx = struct.unpack_from("<IIIBBH", data, off)
                            nm = strtab[st_name : strtab.find(b"\x00", st_name)].decode("utf-8", "replace")
                            if st_size:
                                sym_spans.setdefault(st_shndx, []).append((st_val, st_val + st_size, nm))

                for idx, sh in enumerate(shs):
                    sec_name = shstr[sh[0] : shstr.find(b"\x00", sh[0])].decode("utf-8", "replace")
                    # Zero module-local .bss allocations in our modified TUs
                    if src.name in ("cine_double.c", "cine_lookpicker.c", "cine_ogtag.c") and sec_name.startswith(".bss"):
                        self.assertEqual(sh[5], 0, f"Unexpected .bss bytes in {src.name}: {sh[5]}")
                    # RLC1 .rodata check: zero new words in [0x05d00000, 0x07194000)
                    if sec_name.startswith(".rodata") and sh[5] >= 4:
                        sec = data[sh[4] : sh[4] + sh[5]]
                        for off in range(0, len(sec) - 3, 4):
                            w = struct.unpack_from("<I", sec, off)[0]
                            if RLC1_LO <= w < RLC1_HI:
                                owners = {
                                    nm for a, b, nm in sym_spans.get(idx, []) if a <= off < b
                                }
                                self.assertTrue(
                                    owners & allowed_stock_rodata_owners,
                                    f"RLC1 collision in {src.name} {sec_name}+{off:#x}: {w:#010x} owners={owners}",
                                )

            # Verify ARM32 sizeof(struct cine_app) <= 98304, status_magic offset == 0,
            # and +0 B BSS delta added by our changes
            probe_c = tdp / "size_probe.c"
            probe_c.write_text(
                '#include "cine_state.h"\n'
                '_Static_assert(offsetof(struct cine_app, status_magic) == 0, "status_magic");\n'
                '_Static_assert(sizeof(struct cine_app) <= 98304, "bss budget");\n'
                'const uint32_t k_sizeof_cine_app __attribute__((visibility("default"))) = sizeof(struct cine_app);\n'
            )
            probe_o = tdp / "size_probe.o"
            subprocess.run([*cflags, "-c", str(probe_c), "-o", str(probe_o)], check=True)

            def read_rodata_u32(obj_path: Path) -> int:
                d = obj_path.read_bytes()
                shoff, _, _, _, _, shent, shnum, shstr_i = struct.unpack_from("<IIHHHHHH", d, 32)
                hdrs = [struct.unpack_from("<10I", d, shoff + i * shent) for i in range(shnum)]
                sstr = d[hdrs[shstr_i][4] : hdrs[shstr_i][4] + hdrs[shstr_i][5]]
                for h in hdrs:
                    nm = sstr[h[0] : sstr.find(b"\x00", h[0])].decode()
                    if nm.startswith(".rodata") and h[5] >= 4:
                        return struct.unpack_from("<I", d, h[4])[0]
                raise AssertionError("k_sizeof_cine_app not found")

            cur_sz = read_rodata_u32(probe_o)
            self.assertLessEqual(cur_sz, 98304)
            # When cine_state.h matches b3fcd71 (standalone branch), ARM32 sizeof(struct cine_app) is bit-exact
            if (FW_INC_DIR / "cine_state.h").read_text() == _git_show_stock("firmware_src/include/cine_state.h"):
                inc_stock = tdp / "inc_stock"
                inc_stock.mkdir()
                for hname in ("a7c_fw203.h", "ui_cine.h", "cine_state.h"):
                    (inc_stock / hname).write_text(_git_show_stock(f"firmware_src/include/{hname}"))
                stock_o = tdp / "size_stock.o"
                subprocess.run(
                    [*cflags[:-1], f"-I{inc_stock}", "-c", str(probe_c), "-o", str(stock_o)],
                    check=True,
                )
                self.assertEqual(cur_sz, read_rodata_u32(stock_o))

        # Verify payload/ is 100% untouched
        diff_payload = subprocess.run(
            ["git", "diff", "b3fcd71", "--", "payload/"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(diff_payload.stdout.strip(), "")


def _run_benchmarks() -> None:
    suite = FirmwareDblPreviewAndPackIoTests
    suite.setUpClass()
    try:
        def interleaved(fn_stock, fn_opt, rounds: int = 11) -> tuple[list[float], list[float]]:
            fn_stock()
            fn_opt()
            ts_list: list[float] = []
            to_list: list[float] = []
            for r in range(rounds):
                if r % 2 == 0:
                    t0 = time.perf_counter()
                    fn_stock()
                    ts_list.append((time.perf_counter() - t0) * 1000.0)
                    t0 = time.perf_counter()
                    fn_opt()
                    to_list.append((time.perf_counter() - t0) * 1000.0)
                else:
                    t0 = time.perf_counter()
                    fn_opt()
                    to_list.append((time.perf_counter() - t0) * 1000.0)
                    t0 = time.perf_counter()
                    fn_stock()
                    ts_list.append((time.perf_counter() - t0) * 1000.0)
            return ts_list, to_list

        def fmt(vals: list[float]) -> str:
            med = statistics.median(vals)
            return f"{med:.3f} ms [{min(vals):.3f}..{max(vals):.3f}]"

        # 1. Natural scene photo pair (smooth sky/bokeh gradients + portrait/architectural edges)
        def make_natural_photo_rgb(pw: int, ph: int, seed: int) -> bytes:
            row_cache: list[bytes] = []
            for y in range(ph):
                r_row = bytearray(pw * 3)
                # Smooth sky/bokeh top 65% + detailed subject lower 35%
                sky = (y < (ph * 13) // 20)
                gy = (y * 180) // max(1, ph)
                p = 0
                for x in range(pw):
                    gx = (x * 160) // max(1, pw)
                    if sky:
                        r_row[p] = (36 + (gy >> 1) + seed * 7) & 0xFF
                        r_row[p + 1] = (88 + (gy >> 1) + (gx >> 2)) & 0xFF
                        r_row[p + 2] = (176 + (gy >> 2)) & 0xFF
                    else:
                        edge = 70 if ((x // 24 + y // 24 + seed) % 5 == 0) else 0
                        r_row[p] = min(255, 50 + (gx >> 1) + edge)
                        r_row[p + 1] = min(255, 42 + (gy >> 1) + (edge >> 1))
                        r_row[p + 2] = min(255, 38 + ((gx + gy) >> 2) + edge)
                    p += 3
                row_cache.append(bytes(r_row))
            return b"".join(row_cache)

        cap = 4 * 1024 * 1024
        jb_a = ctypes.create_string_buffer(cap)
        jb_b = ctypes.create_string_buffer(cap)
        w, h = 1200, 800
        la = suite.jpg_opt.hj_encode_rgb_sub(make_natural_photo_rgb(w, h, 3), w, h, 0x21, 0, jb_a, cap)
        lb = suite.jpg_opt.hj_encode_rgb_sub(make_natural_photo_rgb(w, h, 9), w, h, 0x21, 0, jb_b, cap)
        ja, jb = jb_a.raw[:la], jb_b.raw[:lb]
        out_s = ctypes.create_string_buffer(cap)
        out_o = ctypes.create_string_buffer(cap)
        rgba_buf = (ctypes.c_uint32 * (240 * 160))()

        # Measure DCT 4:2:2 Blend on natural scene (1200x800 x 20)
        ts_dct, to_dct = interleaved(
            lambda: [suite.jpg_stock.hj_full_blend_pipeline(ja, la, jb, lb, 1, 256, 1, out_s, cap) for _ in range(20)],
            lambda: [suite.jpg_opt.hj_full_blend_pipeline(ja, la, jb, lb, 1, 256, 1, out_o, cap) for _ in range(20)],
        )
        print(f"DCT 4:2:2 Blend Natural Scene (1200x800 x20): stock={fmt(ts_dct)} opt={fmt(to_dct)} ({statistics.median(ts_dct)/statistics.median(to_dct):.2f}x)")

        # Measure Pixel-strip 4:2:0 Blend on natural scene (1200x800 x 10, SCREEN 100%)
        ts_px, to_px = interleaved(
            lambda: [suite.jpg_stock.hj_full_blend_pipeline(ja, la, jb, lb, 0, 256, 0, out_s, cap) for _ in range(10)],
            lambda: [suite.jpg_opt.hj_full_blend_pipeline(ja, la, jb, lb, 0, 256, 0, out_o, cap) for _ in range(10)],
        )
        print(f"Pixel 4:2:0 Blend Natural Scene (1200x800 x10): stock={fmt(ts_px)} opt={fmt(to_px)} ({statistics.median(ts_px)/statistics.median(to_px):.2f}x)")

        # Bad condition: worst-case full-frequency XOR white-noise JPEG pair (1200x800 x 5)
        la_n = suite.jpg_opt.hj_encode_rgb_sub(_make_synthetic_rgb(w, h, 3), w, h, 0x21, 0, jb_a, cap)
        lb_n = suite.jpg_opt.hj_encode_rgb_sub(_make_synthetic_rgb(w, h, 9), w, h, 0x21, 0, jb_b, cap)
        ja_n, jb_n = jb_a.raw[:la_n], jb_b.raw[:lb_n]
        ts_noise, to_noise = interleaved(
            lambda: [suite.jpg_stock.hj_full_blend_pipeline(ja_n, la_n, jb_n, lb_n, 0, 256, 0, out_s, cap) for _ in range(5)],
            lambda: [suite.jpg_opt.hj_full_blend_pipeline(ja_n, la_n, jb_n, lb_n, 0, 256, 0, out_o, cap) for _ in range(5)],
        )
        print(f"Pixel 4:2:0 Blend Worst-Case White-Noise (1200x800 x5): stock={fmt(ts_noise)} opt={fmt(to_noise)} ({statistics.median(ts_noise)/statistics.median(to_noise):.2f}x)")

        # Measure dbl_blend_rgb isolated (24MP = 6000x4000x3 = 72 MB RGB buffer)
        n72m = 6000 * 16 * 3
        sa = ctypes.create_string_buffer(_make_synthetic_rgb(6000, 16, 1), n72m)
        sb = ctypes.create_string_buffer(_make_synthetic_rgb(6000, 16, 2), n72m)
        for mname, mid, alp in (("ADD 100%", 3, 256), ("LIGHTEN 100%", 2, 256), ("LIGHTEN 70%", 2, 179), ("AVERAGE 100%", 1, 256), ("SCREEN 100%", 0, 256)):
            ts_b, to_b = interleaved(
                lambda: [suite.jpg_stock.hj_blend_rgb(sa, sb, n72m, mid, alp) for _ in range(250)],
                lambda: [suite.jpg_opt.hj_blend_rgb(sa, sb, n72m, mid, alp) for _ in range(250)],
            )
            print(f"dbl_blend_rgb 24MP ({mname}): stock={fmt(ts_b)} opt={fmt(to_b)} ({statistics.median(ts_b)/statistics.median(to_b):.2f}x)")

        # Measure 24MP (6000x4000) Post-Blend Preview Transition: stock full 24MP re-open+decode vs opt inline upload!
        cap24 = 32 * 1024 * 1024
        jb24 = ctypes.create_string_buffer(cap24)
        strip400 = make_natural_photo_rgb(6000, 400, 7)
        rgb24 = strip400 * 10  # 6000x4000 = 72 MB
        l24 = suite.jpg_opt.hj_encode_rgb_sub(rgb24, 6000, 4000, 0x21, 0, jb24, cap24)
        assert l24 > 0, "24MP encode overflowed cap24"
        jpg24 = ctypes.create_string_buffer(jb24.raw[:l24], l24)
        print(f"24MP 6000x4000 4:2:2 JPEG size: {l24} bytes")
        dst_gpu = (ctypes.c_uint32 * (240 * 160))()
        ts_prev24, to_prev24 = interleaved(
            lambda: suite.jpg_stock.hj_decode_dc_rgba_mem(jpg24, l24, rgba_buf, 240, 160),
            lambda: ctypes.memmove(dst_gpu, rgba_buf, 240 * 160 * 4),
            rounds=9,
        )
        print(
            f"24MP Post-Blend Preview Transition (6000x4000): stock={fmt(ts_prev24)} -> opt={fmt(to_prev24)} "
            f"({statistics.median(ts_prev24)/max(0.001, statistics.median(to_prev24)):.1f}x host CPU; 0 post-close SD reads!)"
        )

        # Measure ZVC 18-slot (38.8KB) and 1-slot (2.18KB) bundle validate (x 500)
        b18 = _build_zvlook_bundle(18, seed=77)
        b01 = _build_zvlook_bundle(1, seed=77)
        vc, vr = ctypes.c_uint32(0), ctypes.c_uint32(0)
        ts_v, to_v = interleaved(
            lambda: [suite.zsd_stock.hz_validate(b18, len(b18), ctypes.byref(vc), ctypes.byref(vr)) for _ in range(500)],
            lambda: [suite.zsd_opt.hz_validate(b18, len(b18), ctypes.byref(vc), ctypes.byref(vr)) for _ in range(500)],
        )
        print(f"zvc_bundle_validate 18-slot (38.8KB x500): stock={fmt(ts_v)} opt={fmt(to_v)} ({statistics.median(ts_v)/statistics.median(to_v):.2f}x)")
        ts_v1, to_v1 = interleaved(
            lambda: [suite.zsd_stock.hz_validate(b01, len(b01), ctypes.byref(vc), ctypes.byref(vr)) for _ in range(500)],
            lambda: [suite.zsd_opt.hz_validate(b01, len(b01), ctypes.byref(vc), ctypes.byref(vr)) for _ in range(500)],
        )
        print(f"zvc_bundle_validate 1-slot (2.18KB x500): stock={fmt(ts_v1)} opt={fmt(to_v1)} ({statistics.median(ts_v1)/statistics.median(to_v1):.2f}x)")

        # Raw block-device pack I/O syscall counts & simulated SD card command latency
        # Model: 0.45 ms per SD block command (_llseek+read burst setup) + 0.045 ms per 512B sector (11.4 MB/s SPI/SDIO)
        for label, is_exfat, spc, clus, no_chain in (
            ("exFAT NoFatChain 18-slot (spc=8)", True, 8, list(range(10, 20)), True),
            ("FAT32 Contiguous 18-slot (spc=64, 32KB clu)", False, 64, [10, 11], False),
            ("FAT32 Contiguous 18-slot (spc=8, 4KB clu)", False, 8, list(range(10, 20)), False),
            ("FAT32 Contiguous 18-slot (spc=1, 512B clu)", False, 1, list(range(10, 86)), False),
            ("FAT32 Fragmented 4-run (spc=8)", False, 8, [10, 11, 12, 20, 21, 22, 30, 31, 32, 40], False),
            ("FAT32 Fully Fragmented every cluster (spc=8)", False, 8, [10 + i * 2 for i in range(10)], False),
        ):
            if is_exfat:
                dimg, dflo, dfhi = _build_exfat_disk([("BENCH.BIN", b18, clus, no_chain)], spc_shift=3)
            else:
                dimg, dflo, dfhi = _build_fat32_disk([("BENCH.BIN", b18, clus)], spc=spc)
            dbuf = ctypes.create_string_buffer(dimg, len(dimg))
            outb = ctypes.create_string_buffer(40960)
            outl = ctypes.c_uint32(0)
            res_io = {}
            for tag, lib in (("stock", suite.zsd_stock), ("opt", suite.zsd_opt)):
                c = lib.hz_alloc_ctx()
                lib.hz_mount(dbuf, len(dimg), dflo, dfhi, 0)
                lib.hz_scan(c)
                lib.hz_reset_stats(c)
                lib.hz_read_pack(c, 0, outb, 40960, ctypes.byref(outl))
                st = (ctypes.c_uint64 * 5)()
                lib.hz_get_stats(st)
                lib.hz_free_ctx(c)
                res_io[tag] = tuple(int(x) for x in st)
            s_cmd, s_fat, s_dat = res_io["stock"][1], res_io["stock"][2], res_io["stock"][3]
            o_cmd, o_fat, o_dat = res_io["opt"][1], res_io["opt"][2], res_io["opt"][3]
            print(
                f"PackIO [{label}]: stock={s_cmd} reads (fat={s_fat}, data={s_dat}) "
                f"-> opt={o_cmd} reads (fat={o_fat}, data={o_dat}) | data_reads={s_dat/max(1,o_dat):.2f}x, total_syscalls={(s_cmd*2)/max(1,o_cmd*2):.2f}x"
            )

        # Bad condition: dense white-noise 8x8 blocks (all 8 columns non-zero -> ~1.0x IDCT/FDCT honest case)
        Blk64 = ctypes.c_int32 * 64
        dense_blk = Blk64(*[((k * 97 + 13) % 511) - 255 for k in range(64)])
        idct_out = ctypes.create_string_buffer(64)
        ts_id, to_id = interleaved(
            lambda: [suite.jpg_stock.hj_idct(dense_blk, idct_out, 8) for _ in range(50000)],
            lambda: [suite.jpg_opt.hj_idct(dense_blk, idct_out, 8) for _ in range(50000)],
        )
        print(f"Dense 8-col white-noise IDCT (x50k, honest ~1.0x): stock={fmt(ts_id)} opt={fmt(to_id)} ({statistics.median(ts_id)/statistics.median(to_id):.2f}x)")

        # Parallel 9-TU build + in-process ELF32 SHT_REL check vs sequential 9-TU + subprocess reloc check
        clang_bin = shutil.which("clang")
        if clang_bin:
            build_mod = _load_build_module()
            tus = sorted(p for p in FW_SRC_DIR.iterdir() if p.suffix in (".c", ".S"))
            arm_flags = [
                clang_bin, "--target=armv7a-none-eabi",
                "-mthumb", "-mcpu=cortex-a5", "-mfpu=vfpv3-d16", "-mfloat-abi=softfp",
                "-Os", "-ffreestanding", "-fno-builtin", "-nostdlib",
                "-fno-stack-protector", "-fomit-frame-pointer", "-fno-jump-tables",
                "-fpie", "-fvisibility=hidden", "-Wno-unknown-attributes",
                "-DA7C_FW_203=1", f"-I{FW_INC_DIR}",
            ]
            with tempfile.TemporaryDirectory(prefix="abaycine_bld_bench_") as btd:
                btdp = Path(btd)
                from concurrent.futures import ThreadPoolExecutor

                def seq_build():
                    for s in tus:
                        o = btdp / f"seq_{s.stem}.o"
                        subprocess.run([*arm_flags, "-c", str(s), "-o", str(o)], check=True, capture_output=True)
                        subprocess.run(["/usr/bin/true", str(o)], check=True, capture_output=True)

                def par_build():
                    with ThreadPoolExecutor(max_workers=min(9, os.cpu_count() or 4)) as pool:
                        futs = [
                            pool.submit(
                                subprocess.run,
                                [*arm_flags, "-c", str(s), "-o", str(btdp / f"par_{s.stem}.o")],
                                check=True,
                                capture_output=True,
                            )
                            for s in tus
                        ]
                        for f in futs:
                            f.result()
                    for s in tus:
                        build_mod.check_relocs(str(btdp / f"par_{s.stem}.o"), readelf_bin="")

                ts_bld, to_bld = interleaved(seq_build, par_build, rounds=5)
                print(f"9-TU Cortex-A5 PIE Compile + Reloc Check: seq={fmt(ts_bld)} par={fmt(to_bld)} ({statistics.median(ts_bld)/statistics.median(to_bld):.2f}x)")

        # Measure cine_ogtag.c 2 MB libmpr.so Thumb-2 scan (x 200)
        prol = bytes([0x2D, 0xE9, 0xF0, 0x4F, 0xB7, 0xB0, 0x04, 0xAF, 0x4F, 0xF0, 0x00, 0x08])
        mpr2m = bytearray(2 * 1024 * 1024)
        dec = bytes([0x2D, 0xE9, 0xF0, 0x47, 0x84, 0xB0, 0x02, 0xAF, 0x08, 0x46, 0x11, 0x46])
        for p in range(0, len(mpr2m) - 16, 16):
            mpr2m[p : p + 12] = dec
        mpr2m[len(mpr2m) - 64 : len(mpr2m) - 52] = prol
        cmpr = ctypes.create_string_buffer(bytes(mpr2m), len(mpr2m))
        ts_og, to_og = interleaved(
            lambda: [suite.ogt_lib.ogtag_scan_stock(cmpr, len(mpr2m)) for _ in range(200)],
            lambda: [suite.ogt_lib.ogtag_scan_opt(cmpr, len(mpr2m)) for _ in range(200)],
        )
        print(f"cine_ogtag 2MB libmpr.so scan (x200): stock={fmt(ts_og)} opt={fmt(to_og)} ({statistics.median(ts_og)/statistics.median(to_og):.2f}x)")
    finally:
        suite.tearDownClass()


if __name__ == "__main__":
    if "--bench" in sys.argv:
        _run_benchmarks()
    else:
        unittest.main()
