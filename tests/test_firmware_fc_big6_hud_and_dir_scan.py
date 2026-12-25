#!/usr/bin/env python3
"""
Pure-stdlib verification & 15-round interleaved benchmark suite for:
  1. Hardware False Color persistent VPH mmap2, 51-word LUT diff, brightness re-snapshot & teardown
  2. /proc/cine_venc hardware shadow dedup, single-FD batched Reset All Mods & 2000 ms backoff
  3. 30 fps BIG 6 Audio-VU bitmask diff renderer & 1 Hz MINI HUD REC MM:SS fast path
  4. Adaptive 2-gear (4 KB stack -> lazy 32 KB mmap) FAT32/exFAT sequential cluster dir reader
  5. 4096 B in-place /proc/self/maps scanner, 2000 ms libmpr.so backoff & 100 Hz tick pre-gating
"""
from __future__ import annotations

import ctypes
import glob
import os
from pathlib import Path
import random
import re
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import unittest

# Strictly block any real USB / libusb hardware access in this process
for _usb_mod in ("usb", "usb.core", "usb.util", "usb.backend", "libusb_package"):
    sys.modules.setdefault(_usb_mod, None)  # type: ignore[arg-type]

REPO_ROOT = Path(__file__).resolve().parent.parent
FW_DIR = REPO_ROOT / "firmware_src"
FW_INC_DIR = FW_DIR / "include"
FW_SRC_DIR = FW_DIR / "src"
BASE_COMMIT = "b3fcd71"


def _git_show_base(rel_path: str) -> str:
    for rev in (BASE_COMMIT, "HEAD"):
        r = subprocess.run(
            ["git", "show", f"{rev}:{rel_path}"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if r.returncode == 0:
            return r.stdout
    raise RuntimeError(f"Unable to read baseline {rel_path} from git")


def _find_matching_brace(src: str, open_brace_idx: int) -> int:
    depth = 0
    for idx in range(open_brace_idx, len(src)):
        ch = src[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return idx
    raise RuntimeError("Unmatched brace in C source")


def _adapt_a7c_fw203_for_host(src: str) -> str:
    def _repl_fn(m: re.Match[str]) -> str:
        name = m.group(1)
        return (
            f"#ifndef HOST_HARNESS_IMPL\nextern void mock_{name}(void);\n#endif\n"
            f"#define {name} ((uintptr_t)&mock_{name})"
        )

    src = re.sub(
        r"^#define\s+(FN_[A-Z0-9_]+)\s+\(LIBOBJ_REF_BASE\s*\+\s*0x[0-9a-fA-F]+u\)",
        _repl_fn,
        src,
        flags=re.MULTILINE,
    )
    src = re.sub(
        r"^#define\s+PLAYBACK_STATE_ADDR\s+.*$",
        "extern volatile uint32_t g_mock_playback_state;\n"
        "#define PLAYBACK_STATE_ADDR ((uintptr_t)&g_mock_playback_state)",
        src,
        flags=re.MULTILINE,
    )

    sc_start = src.find("static inline long cine_sc0(")
    sc_end = src.find("static inline uint32_t cine_now_ms(")
    if sc_start < 0 or sc_end < 0 or sc_end <= sc_start:
        raise RuntimeError("Failed to locate cine_sc0..cine_now_ms in a7c_fw203.h")

    host_sc = """
long mock_cine_sc(long nr, long a0, long a1, long a2);
static inline long cine_sc0(long nr) { return mock_cine_sc(nr, 0, 0, 0); }
static inline long cine_sc2(long nr, long a0, long a1) { return mock_cine_sc(nr, a0, a1, 0); }
static inline long cine_sc3(long nr, long a0, long a1, long a2) { return mock_cine_sc(nr, a0, a1, a2); }
"""
    return src[:sc_start] + host_sc + src[sc_end:]


def _adapt_zvc_sd_for_host(src: str) -> str:
    i0 = src.find("static long zsd_sc1(")
    i1 = src.find("static void zsd_zero(")
    if i0 < 0 or i1 < 0 or i1 <= i0:
        raise RuntimeError("Unexpected syscall section in zvc_sd.h")
    g0 = src.find("#ifndef ZSD_CUSTOM_SYSCALLS")
    if 0 <= g0 < i0:
        i0 = g0

    host_zsd = """
long mock_zsd_sc(long nr, long a0, long a1, long a2, long a3, long a4);
void *mock_zsd_mmap_anon(uint32_t bytes);
void mock_zsd_munmap_anon(void *ptr, uint32_t bytes);
static long zsd_sc1(long n, long a) { return mock_zsd_sc(n, a, 0, 0, 0, 0); }
static long zsd_sc3(long n, long a, long b, long c) { return mock_zsd_sc(n, a, b, c, 0, 0); }
static long zsd_sc5(long n, long a, long b, long c, long d, long e) { return mock_zsd_sc(n, a, b, c, d, e); }
static void *zsd_mmap_anon(uint32_t bytes) { return mock_zsd_mmap_anon(bytes); }
static void zsd_munmap_anon(void *ptr, uint32_t bytes) { mock_zsd_munmap_anon(ptr, bytes); }

"""
    out = src[:i0] + host_zsd + src[i1:]

    res_i0 = out.find("static int zsd_fsys_resolve(struct zvc_fsys_api *api) {")
    if res_i0 < 0:
        raise RuntimeError("Failed to find zsd_fsys_resolve in zvc_sd.h")
    brace_end = _find_matching_brace(out, out.index("{", res_i0))
    mock_resolve = """static int zsd_fsys_resolve(struct zvc_fsys_api *api) {
    extern int mock_zsd_fsys_resolve(struct zvc_fsys_api *api);
    return mock_zsd_fsys_resolve(api);
}"""
    return out[:res_i0] + mock_resolve + out[brace_end + 1 :]


def _adapt_dbl_fsys_for_host(src: str) -> str:
    fn_i0 = src.find("static int dbl_fsys_init(struct dbl_fsys *fs) {")
    if fn_i0 < 0:
        raise RuntimeError("Failed to find dbl_fsys_init in dbl_fsys.h")
    brace_end = _find_matching_brace(src, src.index("{", fn_i0))
    repl = """static int dbl_fsys_init(struct dbl_fsys *fs) {
    if (fs->ready) return 0;
    if (zsd_fsys_resolve(&fs->base) != 0) return -1;
    extern int mock_dbl_fsys_bind_extra(struct dbl_fsys *fs);
    if (mock_dbl_fsys_bind_extra(fs) != 0) return -2;
    fs->ready = 1;
    return 0;
}"""
    return src[:fn_i0] + repl + src[brace_end + 1 :]


def _adapt_sc6_for_host(src: str, fn_name: str) -> str:
    pat = re.compile(
        rf"static\s+inline\s+long\s+{re.escape(fn_name)}\s*\([^)]*\)\s*\{{.*?\n\}}",
        flags=re.DOTALL,
    )
    if not pat.search(src):
        raise RuntimeError(f"Failed to locate {fn_name}")
    repl = (
        f"extern long mock_sc6(long nr, long a0, long a1, long a2, long a3, long a4, long a5);\n"
        f"static inline long {fn_name}(long n, long a, long b, long c, long d, long e, long f) {{\n"
        f"    return mock_sc6(n, a, b, c, d, e, f);\n"
        f"}}"
    )
    return pat.sub(repl, src, count=1)


def _adapt_falsecolor_for_host(src: str) -> str:
    out = _adapt_sc6_for_host(src, "fc_sc6")
    # 64-bit host pointers are > 0xfffff000UL; preserve Linux -4095..-1 errno check on LP64
    out = out.replace("0xfffff000UL", "((unsigned long)-4096L)")
    # Instrument VPH MMIO register writes without changing control flow or values
    out = "extern void mock_note_vph_yc_write(void);\nextern void mock_note_vph_lut_write(void);\n" + out
    out = re.sub(
        r"\byc\[i\]\s*=\s*([^;]+);",
        r"(mock_note_vph_yc_write(), yc[i] = (\1));",
        out,
    )
    out = re.sub(
        r"\blut\[w\]\s*=\s*([^;]+);",
        r"(mock_note_vph_lut_write(), lut[w] = (\1));",
        out,
    )
    return out


HOST_HARNESS_C = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>

volatile uint32_t g_mock_playback_state = 0u;
static uint32_t   g_mock_now_ms = 1000u;
static uint32_t   g_mock_tid = 0x777u;

static uintptr_t  g_fake_vtable[48];
static uint8_t    g_fake_ws_sys[64];
static uint8_t    g_fake_infra[64];
static uint8_t    g_fake_layer[64];
static uint8_t    g_fake_tick_layer[64];
static uint8_t    g_fake_dbl_layer[64];

struct mock_panel_state {
    float    x, y, w, h;
    float    ew, eh;
    uint8_t  fill[4];
    uint8_t  ecolor[4];
    uint32_t layer_id;
    uint8_t  ctor_ok;
    uint8_t  dtor_count;
    uint8_t  pad[2];
};

struct mock_label_state {
    float    x, y, w, h;
    float    sx, sy;
    uint32_t halign;
    uint32_t valign;
    uint32_t font;
    uint32_t layer_id;
    uint8_t  col[4];
    char     text[64];
    uint8_t  ctor_ok;
    uint8_t  dtor_count;
    uint8_t  pad[2];
};

struct mock_gpu_snapshot {
    struct mock_panel_state panels[72];
    struct mock_label_state labels[36];
    int32_t  layer_active;
    int32_t  layer_clear;
    uint32_t layer_move_last;
    uint32_t layer_created;
};

struct mock_ui_counters {
    uint64_t widget_set_pos;
    uint64_t panel_set_size;
    uint64_t panel_set_color;
    uint64_t panel_set_esize;
    uint64_t panel_set_ecolor;
    uint64_t label_set_size;
    uint64_t label_set_halign;
    uint64_t widget_set_color;
    uint64_t widget_set_scale;
    uint64_t label_set_text;
    uint64_t layer_set_active;
};

static struct mock_gpu_snapshot g_gpu;
static struct mock_ui_counters  g_ui_cnt;

/* False Color /dev/mem & VPH 4 KB simulated hardware page */
static uint8_t  g_vph_page[4096] __attribute__((aligned(4096)));
static int      g_devmem_allow = 1;
static int      g_devmem_fd_open = 0;
static int      g_vph_mapped = 0;
static uint64_t g_devmem_opens = 0;
static uint64_t g_devmem_closes = 0;
static uint64_t g_vph_mmaps = 0;
static uint64_t g_vph_munmaps = 0;
static uint64_t g_vph_yc_writes = 0;
static uint64_t g_vph_lut_writes = 0;

static int      g_sim_hw_cost = 0;
static volatile uint32_t g_sim_sink = 0u;

static inline void sim_burn_cycles(uint32_t spins) {
    if (!g_sim_hw_cost) return;
    uint32_t x = g_sim_sink;
    for (uint32_t i = 0; i < spins; i++) {
        x = x * 1664525u + 1013904223u + i;
    }
    g_sim_sink = x;
}

void mock_note_vph_yc_write(void)  { g_vph_yc_writes++;  if (g_sim_hw_cost) sim_burn_cycles(12u); }
void mock_note_vph_lut_write(void) { g_vph_lut_writes++; if (g_sim_hw_cost) sim_burn_cycles(12u); }

/* /proc/cine_venc tracking */
static int      g_venc_allow = 1;
static int      g_venc_fail_write = 0;
static int      g_venc_fd_open = 0;
static uint64_t g_venc_opens = 0;
static uint64_t g_venc_writes = 0;
static uint64_t g_venc_closes = 0;
static char     g_venc_log[256];
static int      g_venc_log_len = 0;

/* /proc/self/maps tracking */
static const char *g_maps_buf = NULL;
static uint32_t    g_maps_len = 0;
static uint32_t    g_maps_off = 0;
static int         g_maps_fd_open = 0;
static uint32_t    g_maps_max_chunk = 0xFFFFFFFFu;
static uint32_t    g_maps_eintr_every = 0; /* if >0, return -4 every Nth read attempt */
static uint64_t    g_maps_read_attempts = 0;
static uint64_t    g_maps_opens = 0;
static uint64_t    g_maps_reads = 0;
static uint64_t    g_maps_closes = 0;

/* Clock & telemetry tracking */
static uint64_t g_clock_gettime_calls = 0;
static uint64_t g_bkup_read_calls = 0;
int             g_mock_force_movie_run = -1;
static int32_t  g_mock_is_rec = 0;
static int32_t  g_mock_sh_num = 1;
static int32_t  g_mock_sh_den = 50;
static uint16_t g_mock_fnum100 = 280;
static int32_t  g_mock_iso_raw = 800;
static int32_t  g_mock_iso_auto = 0;
static int32_t  g_mock_wb_mode = 14;
static int32_t  g_mock_wb_kelvin = 5600;
static int32_t  g_mock_batt_pct = 85;
static uint16_t g_mock_audio_lv[5] = { 4200, 5950, 0, 0, 0 };
static uint16_t g_mock_audio_pk[5] = { 8400, 11900, 0, 0, 0 };

/* Raw block device & anonymous mmap tracking for zvc_sd.h */
static const uint8_t *g_blk_img = NULL;
static uint64_t       g_blk_len = 0;
static uint64_t       g_blk_pos = 0;
static int            g_blk_open = 0;
static int            g_blk_fail_lba = -1;
static uint32_t       g_blk_max_read = 0xFFFFFFFFu;
static uint64_t       g_blk_opens = 0;
static uint64_t       g_blk_closes = 0;
static uint64_t       g_blk_seeks = 0;
static uint64_t       g_blk_reads = 0;
static uint64_t       g_blk_bytes_read = 0;

static int            g_zsd_oom_32k = 0;
static uint64_t       g_zsd_mmaps = 0;
static uint64_t       g_zsd_munmaps = 0;
static int64_t        g_zsd_live_bytes = 0;
static int64_t        g_zsd_peak_bytes = 0;

/* Include firmware headers AFTER forward globals */
#define HOST_HARNESS_IMPL 1
void mock_FN_WGT_ON_ANIMATE(void *w);
void mock_FN_WIDGET_CTOR(void *w);
void mock_FN_WIDGET_DTOR(void *w);
void mock_FN_PANEL_CTOR(void *p);
void mock_FN_PANEL_DTOR(void *p);
void mock_FN_LABEL_CTOR(void *l);
void mock_FN_LABEL_DTOR(void *l);
void mock_FN_WIDGET_SET_LAYER(void *w, const uint32_t *lid);
void mock_FN_WIDGET_SET_POS(void *w, const float *pos);
void mock_FN_WIDGET_SET_COLOR(void *w, const unsigned char *col);
void mock_FN_WIDGET_SET_SCALE(void *w, const float *sc);
void mock_FN_PANEL_SET_SIZE(void *p, float w, float h);
void mock_FN_PANEL_SET_COLOR(void *p, const unsigned char *col);
void mock_FN_PANEL_SET_ESIZE(void *p, float ew, float eh);
void mock_FN_PANEL_SET_ECOLOR(void *p, const unsigned char *col);
void mock_FN_LABEL_SET_SIZE(void *l, float w, float h);
void mock_FN_LABEL_SET_TEXT(void *l, const char *txt);
void mock_FN_LABEL_SET_HALIGN(void *l, uint32_t h);
void mock_FN_LABEL_SET_VALIGN(void *l, uint32_t v);
void mock_FN_LABEL_SET_FONT(void *l, uint32_t f);
void mock_FN_LAYER_SET_ACTIVE(void *layer, int v);
void mock_FN_LAYER_SET_CLEAR(void *layer, int v);
void mock_FN_LAYER_MOVE_LAST(void *layer);
void mock_FN_WGT_SET_ANIMATE(void *w, int v);
uint32_t mock_FN_ID_GEN(const char *s);
void *mock_FN_WS_GET_INSTANCE(void);
void *mock_FN_INFRA_GET_INST(void);
void *mock_FN_WS_CREATE_LAYER(void *sys, const uint32_t *id);
void *mock_FN_WS_GET_LAYER(void *sys, const uint32_t *id);
void *mock_FN_WS_DESTROY_LAYER(void *sys, const uint32_t *id);
void mock_FN_WS_MOUSE_POS(const void *sys, unsigned char i, short *x, short *y);
int mock_FN_WS_MOUSE_STATE(const void *sys, unsigned char i, unsigned char j);
int mock_FN_INFRA_EVENT_STAT(void *a, int b, int c, void *d);
void mock_FN_DATA_SERVICE_READ(int id, void *buf);
void *mock_FN_PLIST_CTOR(void *self, uint32_t r);
void mock_FN_PLIST_DTOR(void *self);
void mock_FN_PLIST_ADD(void *self, uint32_t key, void *param);
void *mock_FN_PLIST_GET(const void *self, uint32_t key, uint32_t type);
int mock_FN_VM_GET_INFO(int model_id, int info_id, void *out_list, const void *in_list);
int mock_FN_VM_GET_INFO_STR(const char *m, int i, void *o, const void *in_l);
void mock_FN_VM_OPEN_VIEW(int v, int t);
void mock_FN_VM_OPEN_VIEW_STR(const char *v, int t);
int mock_FN_BKUP_READ(int id, void *out);
void mock_FN_VDFCH_CTOR(void);
void mock_FN_VDFCH_DTOR(void);
void mock_FN_VDFCH_SET_PCOLOR(void);
void mock_FN_VDF_PCOLOR_CTOR(void);
void mock_FN_CIMG_CTOR(void);
void mock_FN_CIMG_DTOR(void);
void mock_FN_CIMG_SET_SIZE(void);
void mock_FN_CIMG_INIT_DATA(void);
void mock_FN_IMGDATA_GET_GFX(void);
void mock_FN_IMGDATA_GET_RES(void);
void mock_FN_GFX_GET_INTERNAL(void);
void mock_FN_GRM_LOCK_WRITE(void);
void mock_FN_GRM_UNLOCK_WRITE(void);
void mock_FN_GRM_ROW_PIXELS(void);
void mock_FN_BMP_ROW_BYTES(void);
void mock_FN_GRM_CREATE(void);
void mock_FN_GRM_DESTROY(void);
void mock_FN_CIMG_BLIT(void);
void mock_FN_SPRITE_SET_RES(void);
void mock_FN_SPRITE_REFRESH(void);
void mock_FN_EVMGR_SLOT(void);
void mock_FN_VIEW_MGR_SLOT(void);

#include "cine_state.h"
#include "zvc_sd.h"

uint8_t __smod_bss[98304] __attribute__((aligned(16)));

uint32_t cine_orig_event_push(void *mgr, void *ev, int notify) {
    (void)mgr; (void)ev; (void)notify;
    return 1u;
}

static int panel_idx_of(const void *p) {
    const uint8_t *bp = (const uint8_t *)p;
    const uint8_t *base = &CINE_APP->ui.panels[0][0];
    ptrdiff_t d = bp - base;
    if (d >= 0 && d < (ptrdiff_t)(UI_MAX_PANELS * UI_PANEL_BYTES) && (d % UI_PANEL_BYTES) == 0) {
        return (int)(d / UI_PANEL_BYTES);
    }
    return -1;
}

static int label_idx_of(const void *l) {
    const uint8_t *bl = (const uint8_t *)l;
    const uint8_t *base = &CINE_APP->ui.labels[0][0];
    ptrdiff_t d = bl - base;
    if (d >= 0 && d < (ptrdiff_t)(UI_MAX_LABELS * UI_LABEL_BYTES) && (d % UI_LABEL_BYTES) == 0) {
        return (int)(d / UI_LABEL_BYTES);
    }
    return -1;
}

/* Mock Sony libObj.so symbols */
void mock_FN_WGT_ON_ANIMATE(void *w) { (void)w; }
void mock_FN_WIDGET_CTOR(void *w) {
    g_fake_vtable[2 + 32] = (uintptr_t)&mock_FN_WGT_ON_ANIMATE;
    *(uintptr_t **)w = &g_fake_vtable[2];
}
void mock_FN_WIDGET_DTOR(void *w) { (void)w; }
void mock_FN_PANEL_CTOR(void *p) {
    int idx = panel_idx_of(p);
    if (idx >= 0) g_gpu.panels[idx].ctor_ok = 1u;
}
void mock_FN_PANEL_DTOR(void *p) {
    int idx = panel_idx_of(p);
    if (idx >= 0) g_gpu.panels[idx].dtor_count++;
}
void mock_FN_LABEL_CTOR(void *l) {
    int idx = label_idx_of(l);
    if (idx >= 0) g_gpu.labels[idx].ctor_ok = 1u;
}
void mock_FN_LABEL_DTOR(void *l) {
    int idx = label_idx_of(l);
    if (idx >= 0) g_gpu.labels[idx].dtor_count++;
}
void mock_FN_WIDGET_SET_LAYER(void *w, const uint32_t *lid) {
    int pidx = panel_idx_of(w);
    if (pidx >= 0) { g_gpu.panels[pidx].layer_id = lid ? *lid : 0u; return; }
    int lidx = label_idx_of(w);
    if (lidx >= 0) { g_gpu.labels[lidx].layer_id = lid ? *lid : 0u; }
}
void mock_FN_WIDGET_SET_POS(void *w, const float *pos) {
    int pidx = panel_idx_of(w);
    if (pidx >= 0) {
        g_ui_cnt.widget_set_pos++;
        g_gpu.panels[pidx].x = pos[0];
        g_gpu.panels[pidx].y = pos[1];
        return;
    }
    int lidx = label_idx_of(w);
    if (lidx >= 0) {
        g_ui_cnt.widget_set_pos++;
        g_gpu.labels[lidx].x = pos[0];
        g_gpu.labels[lidx].y = pos[1];
    }
}
void mock_FN_WIDGET_SET_COLOR(void *w, const unsigned char *col) {
    int lidx = label_idx_of(w);
    if (lidx >= 0) {
        g_ui_cnt.widget_set_color++;
        memcpy(g_gpu.labels[lidx].col, col, 4);
    }
}
void mock_FN_WIDGET_SET_SCALE(void *w, const float *sc) {
    int lidx = label_idx_of(w);
    if (lidx >= 0) {
        g_ui_cnt.widget_set_scale++;
        g_gpu.labels[lidx].sx = sc[0];
        g_gpu.labels[lidx].sy = sc[1];
    }
}
void mock_FN_PANEL_SET_SIZE(void *p, float w, float h) {
    int pidx = panel_idx_of(p);
    if (pidx >= 0) {
        g_ui_cnt.panel_set_size++;
        g_gpu.panels[pidx].w = w;
        g_gpu.panels[pidx].h = h;
    }
}
void mock_FN_PANEL_SET_COLOR(void *p, const unsigned char *col) {
    int pidx = panel_idx_of(p);
    if (pidx >= 0) {
        g_ui_cnt.panel_set_color++;
        memcpy(g_gpu.panels[pidx].fill, col, 4);
    }
}
void mock_FN_PANEL_SET_ESIZE(void *p, float ew, float eh) {
    int pidx = panel_idx_of(p);
    if (pidx >= 0) {
        g_ui_cnt.panel_set_esize++;
        g_gpu.panels[pidx].ew = ew;
        g_gpu.panels[pidx].eh = eh;
    }
}
void mock_FN_PANEL_SET_ECOLOR(void *p, const unsigned char *col) {
    int pidx = panel_idx_of(p);
    if (pidx >= 0) {
        g_ui_cnt.panel_set_ecolor++;
        memcpy(g_gpu.panels[pidx].ecolor, col, 4);
    }
}
void mock_FN_LABEL_SET_SIZE(void *l, float w, float h) {
    int lidx = label_idx_of(l);
    if (lidx >= 0) {
        g_ui_cnt.label_set_size++;
        g_gpu.labels[lidx].w = w;
        g_gpu.labels[lidx].h = h;
    }
}
void mock_FN_LABEL_SET_TEXT(void *l, const char *txt) {
    int lidx = label_idx_of(l);
    if (lidx >= 0) {
        g_ui_cnt.label_set_text++;
        memset(g_gpu.labels[lidx].text, 0, sizeof(g_gpu.labels[lidx].text));
        if (txt) strncpy(g_gpu.labels[lidx].text, txt, sizeof(g_gpu.labels[lidx].text) - 1);
    }
}
void mock_FN_LABEL_SET_HALIGN(void *l, uint32_t h) {
    int lidx = label_idx_of(l);
    if (lidx >= 0) {
        g_ui_cnt.label_set_halign++;
        g_gpu.labels[lidx].halign = h;
    }
}
void mock_FN_LABEL_SET_VALIGN(void *l, uint32_t v) {
    int lidx = label_idx_of(l);
    if (lidx >= 0) g_gpu.labels[lidx].valign = v;
}
void mock_FN_LABEL_SET_FONT(void *l, uint32_t f) {
    int lidx = label_idx_of(l);
    if (lidx >= 0) g_gpu.labels[lidx].font = f;
    *(void **)((uint8_t *)l + 0x1f4u) = (void *)0x12345678u;
}
void mock_FN_LAYER_SET_ACTIVE(void *layer, int v) {
    if (layer == (void *)g_fake_layer) {
        g_ui_cnt.layer_set_active++;
        g_gpu.layer_active = v;
    }
}
void mock_FN_LAYER_SET_CLEAR(void *layer, int v) {
    if (layer == (void *)g_fake_layer) g_gpu.layer_clear = v;
}
void mock_FN_LAYER_MOVE_LAST(void *layer) {
    if (layer == (void *)g_fake_layer) g_gpu.layer_move_last++;
}
void mock_FN_WGT_SET_ANIMATE(void *w, int v) { (void)w; (void)v; }

uint32_t mock_FN_ID_GEN(const char *s) {
    uint32_t h = 2166136261u;
    if (s) { while (*s) h = (h ^ (uint8_t)*s++) * 16777619u; }
    return h ? h : 1u;
}
void *mock_FN_WS_GET_INSTANCE(void) { return (void *)g_fake_ws_sys; }
void *mock_FN_INFRA_GET_INST(void)  { return (void *)g_fake_infra; }
void *mock_FN_WS_CREATE_LAYER(void *sys, const uint32_t *id) {
    (void)sys;
    if (!id) return NULL;
    if (*id == mock_FN_ID_GEN("CINE_A7C_V3_UI")) {
        g_gpu.layer_created++;
        return (void *)g_fake_layer;
    }
    if (*id == mock_FN_ID_GEN("CINE_A7C_V3_TICK")) return (void *)g_fake_tick_layer;
    return (void *)g_fake_dbl_layer;
}
void *mock_FN_WS_GET_LAYER(void *sys, const uint32_t *id) {
    (void)sys; (void)id; return NULL;
}
void *mock_FN_WS_DESTROY_LAYER(void *sys, const uint32_t *id) {
    (void)sys; (void)id; return NULL;
}
void mock_FN_WS_MOUSE_POS(const void *sys, unsigned char i, short *x, short *y) {
    (void)sys; (void)i; *x = 32767; *y = 32767;
}
int mock_FN_WS_MOUSE_STATE(const void *sys, unsigned char i, unsigned char j) {
    (void)sys; (void)i; (void)j; return 0;
}
int mock_FN_INFRA_EVENT_STAT(void *a, int b, int c, void *d) {
    (void)a; (void)b; (void)c; (void)d; return 0;
}

/* Telemetry & viewUnified2 mock objects */
struct mock_param {
    void    *vptr;
    uint8_t  pad[8];
    uintptr_t val_or_ptr;
};
static void *mock_param_clone(const void *self) {
    static struct mock_param s_cloned;
    memcpy(&s_cloned, self, sizeof(struct mock_param));
    return &s_cloned;
}
static void *g_param_vtable[2] = { (void *)&mock_param_clone, NULL };
static struct mock_param g_prm_a, g_prm_b;

void mock_FN_DATA_SERVICE_READ(int id, void *buf) {
    if (id == 0 && buf) {
        memset(buf, 0, 36);
        *(uint16_t *)((uint8_t *)buf + 0) = g_mock_fnum100;
        *(uint16_t *)((uint8_t *)buf + 10) = 1u;
    }
}
void *mock_FN_PLIST_CTOR(void *self, uint32_t r) {
    (void)r;
    if (self) memset(self, 0, 32);
    return self;
}
void mock_FN_PLIST_DTOR(void *self) { (void)self; }
void mock_FN_PLIST_ADD(void *self, uint32_t key, void *param) {
    (void)self; (void)key; (void)param;
}
void *mock_FN_PLIST_GET(const void *self, uint32_t key, uint32_t type) {
    const uint32_t *pl = (const uint32_t *)self;
    if (!pl) return NULL;
    uint32_t tag = pl[0];
    g_prm_a.vptr = g_param_vtable;
    g_prm_b.vptr = g_param_vtable;
    if (tag == 0x1148u && type == 1u) {
        if (key == 0x1f4u) { *(int32_t *)((uint8_t *)&g_prm_a + 16) = g_mock_iso_raw; return &g_prm_a; }
        if (key == 0x428u) { *(int32_t *)((uint8_t *)&g_prm_b + 16) = g_mock_iso_auto; return &g_prm_b; }
    } else if (tag == 0x1113u && type == 1u) {
        if (key == 0x138u) { *(int32_t *)((uint8_t *)&g_prm_a + 16) = g_mock_wb_mode; return &g_prm_a; }
        if (key == 0x141u) { *(int32_t *)((uint8_t *)&g_prm_b + 16) = g_mock_wb_kelvin; return &g_prm_b; }
    } else if (tag == 0x0700u && key == 0x100u && type == 1u) {
        *(int32_t *)((uint8_t *)&g_prm_a + 16) = 1;
        return &g_prm_a;
    } else if (tag == 0x0701u && key == 0x10cu && type == 1u) {
        *(int32_t *)((uint8_t *)&g_prm_a + 16) = g_mock_batt_pct;
        return &g_prm_a;
    } else if (tag == 0x9a02u && key == 0x104u && type == 6u) {
        *(const uint16_t **)((uint8_t *)&g_prm_a + 16) = g_mock_audio_lv;
        return &g_prm_a;
    } else if (tag == 0x9a03u && key == 0x105u && type == 6u) {
        *(const uint16_t **)((uint8_t *)&g_prm_a + 16) = g_mock_audio_pk;
        return &g_prm_a;
    }
    return NULL;
}
int mock_FN_VM_GET_INFO(int model_id, int info_id, void *out_list, const void *in_list) {
    (void)in_list;
    uint32_t *pl = (uint32_t *)out_list;
    if (!pl) return 0;
    pl[0] = ((uint32_t)(model_id & 0xff) << 8) | (uint32_t)(info_id & 0xff);
    return 1;
}
int mock_FN_VM_GET_INFO_STR(const char *m, int i, void *o, const void *in_l) {
    (void)m; (void)i; (void)o; (void)in_l; return 0;
}
void mock_FN_VM_OPEN_VIEW(int v, int t) { (void)v; (void)t; }
void mock_FN_VM_OPEN_VIEW_STR(const char *v, int t) { (void)v; (void)t; }
int mock_FN_BKUP_READ(int id, void *out) {
    g_bkup_read_calls++;
    if (!out) return -1;
    if (id == 0x01071452) { *(uint32_t *)out = 11u; return 0; }
    if (id == 0x010704fd) { *(uint8_t *)out = 1u; return 0; }
    if (id == 0x01071459 || id == 0x01071469) { *(uint8_t *)out = 14u; return 0; }
    if (id == 0x01070cd9 || id == 0x01071468) { *(uint8_t *)out = 3u; return 0; }
    return 0;
}

/* Unused bitmap/VDF stubs */
void mock_FN_VDFCH_CTOR(void) {}
void mock_FN_VDFCH_DTOR(void) {}
void mock_FN_VDFCH_SET_PCOLOR(void) {}
void mock_FN_VDF_PCOLOR_CTOR(void) {}
void mock_FN_CIMG_CTOR(void) {}
void mock_FN_CIMG_DTOR(void) {}
void mock_FN_CIMG_SET_SIZE(void) {}
void mock_FN_CIMG_INIT_DATA(void) {}
void mock_FN_IMGDATA_GET_GFX(void) {}
void mock_FN_IMGDATA_GET_RES(void) {}
void mock_FN_GFX_GET_INTERNAL(void) {}
void mock_FN_GRM_LOCK_WRITE(void) {}
void mock_FN_GRM_UNLOCK_WRITE(void) {}
void mock_FN_GRM_ROW_PIXELS(void) {}
void mock_FN_BMP_ROW_BYTES(void) {}
void mock_FN_GRM_CREATE(void) {}
void mock_FN_GRM_DESTROY(void) {}
void mock_FN_CIMG_BLIT(void) {}
void mock_FN_SPRITE_SET_RES(void) {}
void mock_FN_SPRITE_REFRESH(void) {}
void mock_FN_EVMGR_SLOT(void) {}
void mock_FN_VIEW_MGR_SLOT(void) {}

int mock_zsd_fsys_resolve(struct zvc_fsys_api *api) {
    (void)api;
    return -1; /* force raw block fallback in zvc_sd_scan when testing raw FAT32/exFAT */
}
int mock_dbl_fsys_bind_extra(struct dbl_fsys *fs) { (void)fs; return -1; }

/* Syscall mocks */
#define MOCK_FD_DEVMEM  51
#define MOCK_FD_VENC    52
#define MOCK_FD_MAPS    53
#define MOCK_FD_LUT     54
#define MOCK_FD_BLK     60

long mock_cine_sc(long nr, long a0, long a1, long a2) {
    if (nr == 224 /* gettid */) {
        return (long)g_mock_tid;
    }
    if (nr == 263 /* clock_gettime */) {
        g_clock_gettime_calls++;
        struct cine_timespec *ts = (struct cine_timespec *)(uintptr_t)a1;
        if (ts) {
            ts->tv_sec = (long)(g_mock_now_ms / 1000u);
            ts->tv_nsec = (long)((g_mock_now_ms % 1000u) * 1000000u);
        }
        return 0;
    }
    if (nr == 5 /* open */) {
        const char *path = (const char *)(uintptr_t)a0;
        if (!path) return -14;
        if (strcmp(path, "/dev/mem") == 0) {
            g_devmem_opens++;
            sim_burn_cycles(220u); /* Linux VFS open(/dev/mem, O_SYNC) */
            if (!g_devmem_allow) return -13; /* -EACCES */
            g_devmem_fd_open = 1;
            return MOCK_FD_DEVMEM;
        }
        if (strcmp(path, "/proc/cine_venc") == 0) {
            g_venc_opens++;
            sim_burn_cycles(140u); /* procfs open */
            if (!g_venc_allow) return -2; /* -ENOENT */
            g_venc_fd_open = 1;
            return MOCK_FD_VENC;
        }
        if (strcmp(path, "/proc/self/maps") == 0) {
            g_maps_opens++;
            sim_burn_cycles(180u); /* procfs seq_file open */
            if (!g_maps_buf) return -2;
            g_maps_fd_open = 1;
            g_maps_off = 0u;
            return MOCK_FD_MAPS;
        }
        if (strcmp(path, "/proc/cine_lut") == 0) {
            return MOCK_FD_LUT;
        }
        return -2;
    }
    if (nr == 3 /* read */) {
        if (a0 == MOCK_FD_MAPS && g_maps_fd_open && g_maps_buf) {
            g_maps_read_attempts++;
            if (g_maps_eintr_every > 0 && (g_maps_read_attempts % g_maps_eintr_every) == 0) {
                return -4; /* -EINTR */
            }
            g_maps_reads++;
            sim_burn_cycles(120u); /* seq_read VMA walk + syscall boundary */
            if (g_maps_off >= g_maps_len) return 0;
            uint32_t rem = g_maps_len - g_maps_off;
            uint32_t req = (uint32_t)a2;
            uint32_t take = (req < rem) ? req : rem;
            if (take > g_maps_max_chunk) take = g_maps_max_chunk;
            memcpy((void *)(uintptr_t)a1, g_maps_buf + g_maps_off, take);
            g_maps_off += take;
            return (long)take;
        }
        return -9;
    }
    if (nr == 4 /* write */) {
        if (a0 == ZVC_FD_LOAD || a0 == ZVC_FD_APPLY || a0 == ZVC_FD_CATALOG) {
            return (long)a2;
        }
        if (a0 == MOCK_FD_LUT) {
            return (long)a2;
        }
        if (a0 == MOCK_FD_VENC && g_venc_fd_open) {
            g_venc_writes++;
            sim_burn_cycles(90u);
            if (g_venc_fail_write) return -5;
            const char *s = (const char *)(uintptr_t)a1;
            if (s && a2 == 2 && g_venc_log_len + 3 < (int)sizeof(g_venc_log)) {
                if (g_venc_log_len > 0) g_venc_log[g_venc_log_len++] = ',';
                g_venc_log[g_venc_log_len++] = s[0];
                g_venc_log[g_venc_log_len++] = s[1];
                g_venc_log[g_venc_log_len] = '\0';
            }
            return (long)a2;
        }
        return -9;
    }
    if (nr == 6 /* close */) {
        sim_burn_cycles(70u);
        if (a0 == MOCK_FD_DEVMEM) { g_devmem_closes++; g_devmem_fd_open = 0; return 0; }
        if (a0 == MOCK_FD_VENC)   { g_venc_closes++;   g_venc_fd_open = 0;   return 0; }
        if (a0 == MOCK_FD_MAPS)   { g_maps_closes++;   g_maps_fd_open = 0;   return 0; }
        if (a0 == MOCK_FD_LUT)    { return 0; }
        return 0;
    }
    if (nr == 91 /* munmap */) {
        if ((uintptr_t)a0 == (uintptr_t)g_vph_page && a1 == 4096) {
            g_vph_munmaps++;
            g_vph_mapped = 0;
            sim_burn_cycles(320u); /* VMA teardown + ARM TLB shootdown */
            return 0;
        }
        return 0;
    }
    if (nr == 125 /* mprotect */ || nr == 0xf0002 /* cacheflush */) {
        return 0;
    }
    return -1;
}

long mock_sc6(long nr, long a0, long a1, long a2, long a3, long a4, long a5) {
    (void)a0; (void)a2; (void)a3;
    if (nr == 192 /* mmap2 */) {
        if (a4 == MOCK_FD_DEVMEM && a1 == 4096 && (uint32_t)a5 == (0xF3445000u >> 12)) {
            if (!g_devmem_fd_open) return -9;
            g_vph_mmaps++;
            g_vph_mapped = 1;
            sim_burn_cycles(340u); /* uncached O_SYNC PTE install */
            return (long)(uintptr_t)g_vph_page;
        }
        if (a4 == -1) {
            void *p = calloc(1, (size_t)a1);
            return p ? (long)(uintptr_t)p : -12;
        }
    }
    return -12;
}

void *mock_zsd_mmap_anon(uint32_t bytes) {
    if (!bytes) return NULL;
    if (g_zsd_oom_32k && bytes >= 32768u) return NULL;
    void *p = calloc(1, bytes);
    if (p) {
        g_zsd_mmaps++;
        g_zsd_live_bytes += (int64_t)bytes;
        if (g_zsd_live_bytes > g_zsd_peak_bytes) g_zsd_peak_bytes = g_zsd_live_bytes;
    }
    return p;
}

void mock_zsd_munmap_anon(void *ptr, uint32_t bytes) {
    if (!ptr || !bytes) return;
    g_zsd_munmaps++;
    g_zsd_live_bytes -= (int64_t)bytes;
    if (g_zsd_live_bytes < 0) g_zsd_live_bytes = 0;
    free(ptr);
}

long mock_zsd_sc(long nr, long a0, long a1, long a2, long a3, long a4) {
    (void)a4;
    if (nr == ZSD_NR_OPEN) {
        const char *path = (const char *)(uintptr_t)a0;
        if (path && strcmp(path, "/dev/mmca1") == 0 && g_blk_img) {
            g_blk_open = 1;
            g_blk_pos = 0;
            g_blk_opens++;
            return MOCK_FD_BLK;
        }
        return -2;
    }
    if (nr == ZSD_NR_CLOSE) {
        if (a0 == MOCK_FD_BLK && g_blk_open) {
            g_blk_open = 0;
            g_blk_closes++;
            return 0;
        }
        return -9;
    }
    if (nr == ZSD_NR_LLSEEK && a0 == MOCK_FD_BLK && g_blk_open) {
        g_blk_seeks++;
        sim_burn_cycles(85u); /* Linux _llseek + block request boundary */
        uint64_t off = ((uint64_t)(uint32_t)a1 << 32) | (uint64_t)(uint32_t)a2;
        g_blk_pos = off;
        if (a3) *(uint64_t *)(uintptr_t)a3 = off;
        return 0;
    }
    if (nr == ZSD_NR_READ && a0 == MOCK_FD_BLK && g_blk_open) {
        g_blk_reads++;
        sim_burn_cycles(240u); /* MMC CMD17/CMD18 per-request command/DMA overhead */
        if (g_blk_pos >= g_blk_len) return 0;
        uint64_t avail = g_blk_len - g_blk_pos;
        uint64_t req = (uint64_t)(uint32_t)a2;
        uint64_t take = (req < avail) ? req : avail;
        if (take > g_blk_max_read) take = g_blk_max_read;
        uint64_t start_lba = g_blk_pos >> 9;
        uint64_t end_lba = (g_blk_pos + take + 511ULL) >> 9;
        if (g_blk_fail_lba >= 0 &&
            (uint64_t)g_blk_fail_lba >= start_lba &&
            (uint64_t)g_blk_fail_lba < end_lba) {
            return -5; /* -EIO */
        }
        memcpy((void *)(uintptr_t)a1, g_blk_img + g_blk_pos, (size_t)take);
        g_blk_pos += take;
        g_blk_bytes_read += take;
        return (long)take;
    }
    return -1;
}

/* Forward access to static helpers in translation units via wrapper functions */
int cine_life(int on);

int harness_boot(uint32_t now_ms) {
    memset(&g_gpu, 0, sizeof(g_gpu));
    memset(&g_ui_cnt, 0, sizeof(g_ui_cnt));
    memset(__smod_bss, 0, sizeof(__smod_bss));
    g_mock_playback_state = 0u;
    g_mock_now_ms = now_ms;
    g_devmem_allow = 1;
    g_devmem_fd_open = 0;
    g_vph_mapped = 0;
    g_devmem_opens = g_devmem_closes = g_vph_mmaps = g_vph_munmaps = 0;
    g_vph_yc_writes = g_vph_lut_writes = 0;
    g_venc_allow = 1;
    g_venc_fail_write = 0;
    g_venc_fd_open = 0;
    g_venc_opens = g_venc_writes = g_venc_closes = 0;
    g_venc_log[0] = '\0';
    g_venc_log_len = 0;
    g_clock_gettime_calls = 0;
    g_bkup_read_calls = 0;
    g_mock_force_movie_run = -1;
    return cine_life(1);
}

int harness_shutdown(void) {
    return cine_life(0);
}

void harness_set_now(uint32_t now_ms) { g_mock_now_ms = now_ms; }

void harness_get_gpu_snapshot(struct mock_gpu_snapshot *out) {
    memcpy(out, &g_gpu, sizeof(g_gpu));
}

void harness_clear_ui_counters(void) {
    memset(&g_ui_cnt, 0, sizeof(g_ui_cnt));
}

uint64_t harness_total_ui_setter_calls(void) {
    return g_ui_cnt.widget_set_pos + g_ui_cnt.panel_set_size + g_ui_cnt.panel_set_color +
           g_ui_cnt.panel_set_esize + g_ui_cnt.panel_set_ecolor + g_ui_cnt.label_set_size +
           g_ui_cnt.label_set_halign + g_ui_cnt.widget_set_color + g_ui_cnt.widget_set_scale +
           g_ui_cnt.label_set_text;
}

uint64_t harness_layer_set_active_calls(void) {
    return g_ui_cnt.layer_set_active;
}

/* False Color test entry points */
void harness_vph_seed_stock_curve(uint32_t seed) {
    memset(g_vph_page, 0, sizeof(g_vph_page));
    uint32_t *yc = (uint32_t *)(g_vph_page + 0x12Cu);
    for (int i = 0; i < 4; i++) {
        yc[i] = 0x01020304u + seed * 0x1111u + (uint32_t)i * 0x17u;
    }
    const uint32_t offs[3] = { 0x400u, 0x450u, 0x4A0u };
    for (int c = 0; c < 3; c++) {
        uint32_t *lut = (uint32_t *)(g_vph_page + offs[c]);
        for (int w = 0; w < 17; w++) {
            uint32_t even_v = ((uint32_t)(w * 60 + c * 7) + seed * 13u) & 0x3ffu;
            uint32_t odd_v  = ((uint32_t)(w * 60 + 30 + c * 7) + seed * 13u) & 0x3ffu;
            lut[w] = even_v | (odd_v << 16);
        }
    }
}

void harness_vph_clobber_yc(int idx, uint32_t val, int also_clobber_lut) {
    uint32_t *yc = (uint32_t *)(g_vph_page + 0x12Cu);
    if (idx >= 0 && idx < 4) yc[idx] = val;
    if (also_clobber_lut) {
        uint32_t *lut0 = (uint32_t *)(g_vph_page + 0x400u);
        for (int w = 0; w < 17; w++) lut0[w] ^= 0x01ff01ffu;
    }
}

void harness_vph_copy_out(uint8_t *dst4096) {
    memcpy(dst4096, g_vph_page, 4096);
}

void harness_fc_set_devmem_allow(int allow) { g_devmem_allow = allow; }

void harness_fc_clear_counters(void) {
    g_devmem_opens = g_devmem_closes = g_vph_mmaps = g_vph_munmaps = 0;
    g_vph_yc_writes = g_vph_lut_writes = 0;
}

void harness_fc_get_stats(uint64_t *out8) {
    out8[0] = g_devmem_opens;
    out8[1] = g_devmem_closes;
    out8[2] = g_vph_mmaps;
    out8[3] = g_vph_munmaps;
    out8[4] = g_vph_yc_writes;
    out8[5] = g_vph_lut_writes;
    out8[6] = (uint64_t)g_vph_mapped;
    out8[7] = (uint64_t)(CINE_APP->fc_panel_va != 0u ? 1u : 0u);
}

int32_t harness_fc_get_mode(void) { return CINE_APP->fc_mode; }
int32_t harness_fc_get_bak_valid(void) { return CINE_APP->fc_bak_valid; }

void harness_fc_set_mode(int mode, uint32_t now_ms) {
    g_mock_now_ms = now_ms;
    cine_fc_set_mode(CINE_APP, mode);
}

void harness_fc_tick(uint32_t now_ms) {
    g_mock_now_ms = now_ms;
    cine_fc_tick(CINE_APP);
}

/* Menu & /proc/cine_venc helpers */
void harness_venc_config(int allow, int fail_write) {
    g_venc_allow = allow;
    g_venc_fail_write = fail_write;
}

void harness_venc_clear(void) {
    g_venc_opens = g_venc_writes = g_venc_closes = 0;
    g_venc_log[0] = '\0';
    g_venc_log_len = 0;
}

void harness_venc_get_stats(uint64_t *out3, char *log_out, int log_cap) {
    out3[0] = g_venc_opens;
    out3[1] = g_venc_writes;
    out3[2] = g_venc_closes;
    if (log_out && log_cap > 0) {
        strncpy(log_out, g_venc_log, (size_t)(log_cap - 1));
        log_out[log_cap - 1] = '\0';
    }
}

void harness_menu_activate(int tab, int item, uint32_t now_ms) {
    g_mock_now_ms = now_ms;
    CINE_APP->active_view = CINE_VIEW_MENU;
    CINE_APP->cm_focus_col = 1;
    CINE_APP->cm_tab = tab;
    CINE_APP->cm_item = item;
    cine_menu_handle_key(CINE_APP, KEY_ENTER_PRESS);
}

void harness_big6_activate_bitrate_key(uint32_t now_ms) {
    g_mock_now_ms = now_ms;
    CINE_APP->active_view = CINE_VIEW_BIG6;
    CINE_APP->cm_item = 0;
    cine_big6_handle_key(CINE_APP, KEY_ENTER_PRESS);
}

/* BIG 6 & MINI HUD state configuration + rendering */
void harness_config_big6_state(
    int32_t cm_item, int32_t venc_br, int32_t venc_422, int32_t rec_lock,
    int32_t lp_sel, int32_t lp_ab, const char *look_name,
    int32_t is_rec, int32_t rec_sec, int32_t sh_num, int32_t sh_den,
    int32_t fnum100, int32_t iso, int32_t iso_auto, int32_t wb_mode, int32_t wb_k,
    int32_t batt, int32_t mov_fmt, int32_t mov_fps, int32_t mov_br, int32_t mov_pal,
    int32_t aud_l, int32_t aud_r, int32_t pk_l, int32_t pk_r
) {
    CINE_APP->active_view = CINE_VIEW_BIG6;
    CINE_APP->cm_item = cm_item;
    CINE_APP->venc_bitrate = venc_br;
    CINE_APP->venc_422 = venc_422;
    CINE_APP->rec_lock_mode = rec_lock;
    CINE_APP->lp_sel = lp_sel;
    CINE_APP->lp_ab_orig = lp_ab;
    if (look_name && lp_sel >= 0 && lp_sel < LP_TOTAL_ITEMS) {
        memset(CINE_APP->look_names[lp_sel], 0, 32);
        strncpy(CINE_APP->look_names[lp_sel], look_name, 31);
    }
    CINE_APP->tel_is_rec = is_rec;
    CINE_APP->tel_rec_sec = rec_sec;
    CINE_APP->tel_shutter_num = sh_num;
    CINE_APP->tel_shutter_den = sh_den;
    CINE_APP->tel_fnum100 = fnum100;
    CINE_APP->tel_iso = iso;
    CINE_APP->tel_iso_auto = iso_auto;
    CINE_APP->tel_wb_mode = wb_mode;
    CINE_APP->tel_wb_kelvin = wb_k;
    CINE_APP->tel_batt = batt;
    CINE_APP->tel_mov_fmt = mov_fmt;
    CINE_APP->tel_mov_fps = mov_fps;
    CINE_APP->tel_mov_br = mov_br;
    CINE_APP->tel_mov_pal = mov_pal;
    CINE_APP->tel_audio_l = aud_l;
    CINE_APP->tel_audio_r = aud_r;
    CINE_APP->tel_audio_pk_l = pk_l;
    CINE_APP->tel_audio_pk_r = pk_r;
}

void harness_config_hud_state(
    int32_t playback, int32_t suppressed,
    int32_t guide, int32_t matte, int32_t center_mk, int32_t rec_tally, int32_t fc_mode,
    int32_t venc_br, int32_t venc_422, int32_t rec_lock,
    int32_t awbl, int32_t ael, int32_t is_rec, int32_t rec_sec,
    int32_t sh_num, int32_t sh_den, int32_t fnum100, int32_t iso, int32_t iso_auto,
    int32_t wb_mode, int32_t wb_k, int32_t batt,
    int32_t lp_sel, int32_t lp_ab, const char *look_name,
    int32_t dbl_busy, int32_t dbl_pct, int32_t dbl_auto_stage
) {
    CINE_APP->active_view = CINE_VIEW_NONE;
    CINE_APP->playback_active = (uint32_t)playback;
    CINE_APP->hud_suppressed = (uint32_t)suppressed;
    CINE_APP->frame_guide = guide;
    CINE_APP->matte_dim = matte;
    CINE_APP->center_mark = center_mk;
    CINE_APP->rec_tally = rec_tally;
    CINE_APP->fc_mode = fc_mode;
    CINE_APP->venc_bitrate = venc_br;
    CINE_APP->venc_422 = venc_422;
    CINE_APP->rec_lock_mode = rec_lock;
    CINE_APP->tel_awbl_active = awbl;
    CINE_APP->tel_ael_active = ael;
    CINE_APP->tel_is_rec = is_rec;
    CINE_APP->tel_rec_sec = rec_sec;
    CINE_APP->tel_shutter_num = sh_num;
    CINE_APP->tel_shutter_den = sh_den;
    CINE_APP->tel_fnum100 = fnum100;
    CINE_APP->tel_iso = iso;
    CINE_APP->tel_iso_auto = iso_auto;
    CINE_APP->tel_wb_mode = wb_mode;
    CINE_APP->tel_wb_kelvin = wb_k;
    CINE_APP->tel_batt = batt;
    CINE_APP->lp_sel = lp_sel;
    CINE_APP->lp_ab_orig = lp_ab;
    if (look_name && lp_sel >= 0 && lp_sel < LP_TOTAL_ITEMS) {
        memset(CINE_APP->look_names[lp_sel], 0, 32);
        strncpy(CINE_APP->look_names[lp_sel], look_name, 31);
    }
    CINE_APP->dbl_busy = dbl_busy;
    CINE_APP->dbl_pct = dbl_pct;
    CINE_APP->dbl_auto_stage = dbl_auto_stage;
}

void harness_corrupt_ui_label0(void) {
    memset(CINE_APP->ui.labels[0], 0, UI_LABEL_BYTES);
    CINE_APP->ui.label_cache[0][0] = '\0';
}

void harness_restore_ui_label0_font(void) {
    uint32_t font_id = FONT_SONY_CJK;
    memcpy(CINE_APP->ui.labels[0] + 0x2b4u, &font_id, sizeof(font_id));
}

void harness_render_big6(void) { cine_big6_render(CINE_APP); }
void harness_render_hud(void)  { cine_hud_render(CINE_APP); }
void harness_render_menu(void) { cine_menu_render(CINE_APP); }
void harness_render_lp(void)   { cine_lp_render(CINE_APP); }
void harness_render_dbl(void)  { cine_dbl_render(CINE_APP); }

/* /proc/self/maps & cine_ogtag_install helpers */
int test_call_ogt_find_libmpr(uintptr_t *lo, uintptr_t *hi);
uintptr_t test_call_tel_find_vu2_base(void);

void harness_maps_config(const char *txt, uint32_t len, uint32_t max_chunk, uint32_t eintr_every) {
    g_maps_buf = txt;
    g_maps_len = len;
    g_maps_off = 0u;
    g_maps_fd_open = 0;
    g_maps_max_chunk = max_chunk ? max_chunk : 0xFFFFFFFFu;
    g_maps_eintr_every = eintr_every;
    g_maps_read_attempts = 0;
    g_maps_opens = g_maps_reads = g_maps_closes = 0;
}

void harness_maps_get_stats(uint64_t *out3) {
    out3[0] = g_maps_opens;
    out3[1] = g_maps_reads;
    out3[2] = g_maps_closes;
}

int harness_ogt_find(uint64_t *out_lo, uint64_t *out_hi) {
    uintptr_t lo = 0, hi = 0;
    int rc = test_call_ogt_find_libmpr(&lo, &hi);
    *out_lo = (uint64_t)lo;
    *out_hi = (uint64_t)hi;
    return rc;
}

uint64_t harness_tel_find_vu2(void) {
    return (uint64_t)test_call_tel_find_vu2_base();
}

int harness_ogtag_install(uint32_t now_ms) {
    g_mock_now_ms = now_ms;
    return cine_ogtag_install(CINE_APP);
}

/* Telemetry & 100 Hz tick pre-gating helpers */
static uint8_t g_fake_vu2[0x600000];
static int mock_vu2_movie_run(void)   { return g_mock_is_rec; }
static int mock_vu2_shutter_num(void) { return g_mock_sh_num; }
static int mock_vu2_shutter_den(void) { return g_mock_sh_den; }
static int mock_vu2_iso_to_int(int r) { return r; }
static int mock_vu2_get_ael(void)     { return 1; }
static int mock_vu2_set_ael(int v)    { (void)v; return 0; }
static int mock_vu2_get_awbl(void)    { return 1; }
static int mock_vu2_set_awbl(int v)   { (void)v; return 0; }

/* Because ARM Thumb offsets cannot be jumped to as native x86/arm64 code, we test
 * cine_tick + cine_tel_tick with vu2_base == 0 (using FN_BKUP_READ & Model getters)
 * and drive tel_is_rec / tel_rec_start_ms directly when testing 1 Hz dirty gating. */
void harness_clear_tick_counters(void) {
    g_clock_gettime_calls = 0;
    g_bkup_read_calls = 0;
}

void harness_get_tick_counters(uint64_t *out_clk, uint64_t *out_bkup, uint32_t *out_dirty) {
    *out_clk = g_clock_gettime_calls;
    *out_bkup = g_bkup_read_calls;
    *out_dirty = CINE_APP->dirty;
    (void)g_fake_vu2;
    (void)mock_vu2_movie_run;
    (void)mock_vu2_shutter_num;
    (void)mock_vu2_shutter_den;
    (void)mock_vu2_iso_to_int;
    (void)mock_vu2_get_ael;
    (void)mock_vu2_set_ael;
    (void)mock_vu2_get_awbl;
    (void)mock_vu2_set_awbl;
}

void harness_run_100hz_ticks(uint32_t start_ms, uint32_t count, int rec_tally, int fc_on, int auto_stage) {
    g_maps_buf = NULL; /* keep vu2_base == 0 with fast ENOENT */
    CINE_APP->active_view = CINE_VIEW_NONE;
    CINE_APP->hud_suppressed = 0u;
    CINE_APP->playback_active = 0u;
    CINE_APP->rec_tally = rec_tally;
    CINE_APP->dbl_auto_stage = auto_stage;
    CINE_APP->dbl_last_poll_ms = start_ms;
    CINE_APP->dbl_saved_until_ms = start_ms + 4500u;
    if (fc_on) {
        harness_vph_seed_stock_curve(1u);
        harness_fc_set_mode(1, start_ms);
    }
    CINE_APP->tel_last_ms = start_ms;
    CINE_APP->last_tick_ms = start_ms;
    CINE_APP->dirty = 0u;
    harness_clear_tick_counters();
    for (uint32_t i = 1; i <= count; i++) {
        g_mock_now_ms = start_ms + i * 10u;
        typedef void (*tick_fn)(void *);
        tick_fn fn = (tick_fn)CINE_APP->ticker_vtable[34];
        fn(CINE_APP->ticker_buf);
    }
}

void harness_force_rec_state(int is_rec, uint32_t start_ms, int32_t rec_sec) {
    CINE_APP->tel_is_rec = is_rec;
    CINE_APP->tel_rec_start_ms = start_ms;
    CINE_APP->tel_rec_sec = rec_sec;
}

uint32_t harness_test_1hz_rec_dirty(int active_view, int rec_tally, int rec_lock_mode) {
    g_maps_buf = NULL;
    g_mock_force_movie_run = 1;
    CINE_APP->active_view = (uint32_t)active_view;
    CINE_APP->hud_suppressed = 0u;
    CINE_APP->playback_active = 0u;
    CINE_APP->rec_tally = rec_tally;
    CINE_APP->rec_lock_mode = rec_lock_mode;
    CINE_APP->tel_is_rec = 1;
    CINE_APP->tel_rec_start_ms = 1000u;
    CINE_APP->tel_rec_sec = 0;
    CINE_APP->tel_last_ms = 1000u;
    CINE_APP->tel_slow_last_ms = 1000u;
    /* Prime initial telemetry values so slow telemetry itself doesn't report changes */
    g_mock_now_ms = 1500u;
    cine_tel_tick(CINE_APP);
    CINE_APP->dirty = 0u;
    /* Advance across 1 Hz boundary (1500ms -> 2100ms, tel_rec_sec: 0 -> 1) */
    g_mock_now_ms = 2100u;
    cine_tel_tick(CINE_APP);
    g_mock_force_movie_run = -1;
    return CINE_APP->dirty;
}

/* Raw FAT32 / exFAT directory scan entry point */
int harness_zsd_scan_blk(
    const uint8_t *img, uint64_t img_len, int oom_32k, uint32_t max_read, int fail_lba,
    uint32_t *out_diag, int32_t *out_count,
    char *out_names /* 12 * 32 */, uint32_t *out_clus /* 12 */,
    uint32_t *out_sizes /* 12 */, uint8_t *out_nofat /* 12 */,
    uint64_t *out_io_stats /* [opens, closes, seeks, reads, bytes_read, mmaps, munmaps, live_bytes, peak_bytes] */
) {
    g_blk_img = img;
    g_blk_len = img_len;
    g_blk_pos = 0;
    g_blk_open = 0;
    g_blk_fail_lba = fail_lba;
    g_blk_max_read = max_read ? max_read : 0xFFFFFFFFu;
    g_blk_opens = g_blk_closes = g_blk_seeks = g_blk_reads = g_blk_bytes_read = 0;
    g_zsd_oom_32k = oom_32k;
    g_zsd_mmaps = g_zsd_munmaps = 0;
    g_zsd_live_bytes = g_zsd_peak_bytes = 0;

    struct zvc_sd_ctx *ctx = (struct zvc_sd_ctx *)calloc(1, sizeof(struct zvc_sd_ctx));
    if (!ctx) return -999;
    int rc = zvc_sd_scan(ctx);
    *out_diag = ctx->diag_code;
    *out_count = ctx->pack_count;
    for (int i = 0; i < 12; i++) {
        memset(out_names + i * 32, 0, 32);
        if (i < ctx->pack_count) {
            memcpy(out_names + i * 32, ctx->packs[i].name, 32);
            out_clus[i] = ctx->packs[i].cluster;
            out_sizes[i] = ctx->packs[i].bytes;
            out_nofat[i] = ctx->packs[i].no_fat_chain;
        } else {
            out_clus[i] = 0u;
            out_sizes[i] = 0u;
            out_nofat[i] = 0u;
        }
    }
    out_io_stats[0] = g_blk_opens;
    out_io_stats[1] = g_blk_closes;
    out_io_stats[2] = g_blk_seeks;
    out_io_stats[3] = g_blk_reads;
    out_io_stats[4] = g_blk_bytes_read;
    out_io_stats[5] = g_zsd_mmaps;
    out_io_stats[6] = g_zsd_munmaps;
    out_io_stats[7] = (uint64_t)g_zsd_live_bytes;
    out_io_stats[8] = (uint64_t)g_zsd_peak_bytes;
    free(ctx);
    return rc;
}

void harness_set_sim_hw_cost(int on) { g_sim_hw_cost = on; }

/* Tight C benchmark loops for 15-round interleaved measurements */
void harness_bench_fc_cycle(uint32_t iters) {
    uint32_t t = 1000u;
    for (uint32_t i = 0; i < iters; i++) {
        g_mock_now_ms = t;
        cine_fc_set_mode(CINE_APP, 1); /* Rec.709 */
        cine_fc_set_mode(CINE_APP, 2); /* S-Log3  */
        cine_fc_set_mode(CINE_APP, 1); /* Rec.709 */
        cine_fc_set_mode(CINE_APP, 3); /* Atomos  */
        cine_fc_set_mode(CINE_APP, 4); /* Skin    */
        cine_fc_set_mode(CINE_APP, 0); /* OFF     */
        t += 16u;
    }
}

void harness_bench_big6_vu(uint32_t frames) {
    CINE_APP->active_view = CINE_VIEW_BIG6;
    CINE_APP->cm_item = 1;
    CINE_APP->tel_rec_sec = 0;
    for (uint32_t f = 0; f < frames; f++) {
        CINE_APP->tel_audio_l = (int32_t)((f * 3u) % 15u);
        CINE_APP->tel_audio_r = (int32_t)((f * 5u + 2u) % 15u);
        CINE_APP->tel_audio_pk_l = (CINE_APP->tel_audio_l > 11) ? CINE_APP->tel_audio_l : 11;
        CINE_APP->tel_audio_pk_r = (CINE_APP->tel_audio_r > 12) ? CINE_APP->tel_audio_r : 12;
        if ((f & 31u) == 0u && f > 0u) CINE_APP->tel_rec_sec++;
        cine_big6_render(CINE_APP);
    }
}

void harness_bench_mini_hud_1hz(uint32_t ticks) {
    CINE_APP->active_view = CINE_VIEW_NONE;
    CINE_APP->playback_active = 0u;
    CINE_APP->hud_suppressed = 0u;
    CINE_APP->rec_tally = 2;
    CINE_APP->frame_guide = GUIDE_239;
    CINE_APP->matte_dim = 1;
    CINE_APP->center_mark = 3;
    CINE_APP->tel_is_rec = 1;
    CINE_APP->tel_batt = 82;
    for (uint32_t i = 0; i < ticks; i++) {
        CINE_APP->tel_rec_sec = (int32_t)i;
        cine_hud_render(CINE_APP);
    }
}

void harness_bench_dir_scan(const uint8_t *img, uint64_t img_len, int oom_32k, uint32_t iters) {
    g_blk_img = img;
    g_blk_len = img_len;
    g_blk_fail_lba = -1;
    g_blk_max_read = 0xFFFFFFFFu;
    g_zsd_oom_32k = oom_32k;
    struct zvc_sd_ctx *ctx = (struct zvc_sd_ctx *)calloc(1, sizeof(struct zvc_sd_ctx));
    if (!ctx) return;
    for (uint32_t i = 0; i < iters; i++) {
        (void)zvc_sd_scan(ctx);
    }
    free(ctx);
}

void harness_bench_maps_scan(const char *txt, uint32_t len, uint32_t iters) {
    harness_maps_config(txt, len, 0, 0);
    uintptr_t lo = 0, hi = 0;
    for (uint32_t i = 0; i < iters; i++) {
        (void)test_call_ogt_find_libmpr(&lo, &hi);
        (void)test_call_tel_find_vu2_base();
    }
}

void harness_bench_venc_reset_stock(uint32_t iters) {
    /* Sync to known stock once, then measure repeated Reset All Mods */
    harness_menu_activate(CM_TAB_SYSTEM, 3, 1000u);
    for (uint32_t i = 0; i < iters; i++) {
        harness_menu_activate(CM_TAB_SYSTEM, 3, 1000u + i);
    }
}

void harness_bench_missing_backoff_storm(uint32_t iters) {
    g_venc_allow = 0;
    g_maps_buf = "01000000-01010000 r-xp 00000000 b3:02 10 /lib/libc.so.6\n";
    g_maps_len = (uint32_t)strlen(g_maps_buf);
    for (uint32_t i = 0; i < iters; i++) {
        g_mock_now_ms = 2000u + (i / 2u); /* advances ~500 ms across 1000 retries */
        (void)cine_ogtag_install(CINE_APP);
        harness_big6_activate_bitrate_key(g_mock_now_ms);
    }
}

void harness_bench_cold_view_switch(uint32_t cycles) {
    for (uint32_t c = 0; c < cycles; c++) {
        CINE_APP->active_view = CINE_VIEW_BIG6;
        cine_big6_render(CINE_APP);
        CINE_APP->active_view = CINE_VIEW_PICKER;
        cine_lp_render(CINE_APP);
        CINE_APP->active_view = CINE_VIEW_MENU;
        cine_menu_render(CINE_APP);
        CINE_APP->active_view = CINE_VIEW_DOUBLE;
        cine_dbl_render(CINE_APP);
    }
}
"""


def _stage_and_build_host_lib(build_dir: Path, is_branch: bool) -> ctypes.CDLL:
    inc_dir = build_dir / "include"
    src_dir = build_dir / "src"
    inc_dir.mkdir(parents=True, exist_ok=True)
    src_dir.mkdir(parents=True, exist_ok=True)

    def _read_rel(rel: str) -> str:
        if is_branch:
            return (REPO_ROOT / rel).read_text(encoding="utf-8")
        return _git_show_base(rel)

    for hdr in (
        "a7c_fw203.h",
        "cine_looks_56_data.h",
        "cine_lut_ext.h",
        "cine_state.h",
        "dbl_fsys.h",
        "dbl_jpeg.h",
        "ui_cine.h",
        "zvc_sd.h",
    ):
        txt = _read_rel(f"firmware_src/include/{hdr}")
        if hdr == "a7c_fw203.h":
            txt = _adapt_a7c_fw203_for_host(txt)
        elif hdr == "zvc_sd.h":
            txt = _adapt_zvc_sd_for_host(txt)
        elif hdr == "dbl_fsys.h":
            txt = _adapt_dbl_fsys_for_host(txt)
        elif hdr == "dbl_jpeg.h":
            txt = txt.replace('__attribute__((optimize("O2")))', "")
        (inc_dir / hdr).write_text(txt, encoding="utf-8")

    c_names = (
        "ui_cine.c",
        "cine_telemetry.c",
        "cine_falsecolor.c",
        "cine_ogtag.c",
        "cine_menu.c",
        "cine_lookpicker.c",
        "cine_double.c",
        "main.c",
    )
    c_paths: list[str] = []
    for cname in c_names:
        txt = _read_rel(f"firmware_src/src/{cname}")
        if cname == "cine_double.c":
            txt = _adapt_sc6_for_host(txt, "dbl_sc6")
        elif cname == "cine_falsecolor.c":
            txt = _adapt_falsecolor_for_host(txt)
        elif cname == "cine_ogtag.c":
            txt = _adapt_sc6_for_host(txt, "ogt_sc6")
            txt += (
                "\nint test_call_ogt_find_libmpr(uintptr_t *lo, uintptr_t *hi) {\n"
                "    return ogt_find_libmpr(lo, hi);\n"
                "}\n"
            )
        elif cname == "cine_telemetry.c":
            txt = txt.replace(
                "    if (app->vu2_base) {\n"
                "        is_rec = (((fn_vu2_get_i_t)(app->vu2_base + VU2_OFF_MOVIE_RUN))() != 0) ? 1 : 0;\n"
                "    }",
                "    extern int g_mock_force_movie_run;\n"
                "    if (g_mock_force_movie_run >= 0) {\n"
                "        is_rec = g_mock_force_movie_run;\n"
                "    } else if (app->vu2_base) {\n"
                "        is_rec = (((fn_vu2_get_i_t)(app->vu2_base + VU2_OFF_MOVIE_RUN))() != 0) ? 1 : 0;\n"
                "    }",
                1,
            )
            txt += (
                "\nuintptr_t test_call_tel_find_vu2_base(void) {\n"
                "    return tel_find_vu2_base();\n"
                "}\n"
            )
        out_p = src_dir / cname
        out_p.write_text(txt, encoding="utf-8")
        c_paths.append(str(out_p))

    harness_p = src_dir / "host_harness.c"
    harness_p.write_text(HOST_HARNESS_C, encoding="utf-8")
    c_paths.append(str(harness_p))

    cc = shutil.which("clang") or shutil.which("gcc")
    if not cc:
        raise RuntimeError("No host C compiler (clang/gcc) found")

    ext = ".dylib" if sys.platform == "darwin" else ".so"
    so_path = build_dir / f"libcine_host_{'branch' if is_branch else 'stock'}{ext}"
    cmd = [
        cc,
        "-shared",
        "-fPIC",
        "-O2",
        "-Wno-unused-parameter",
        "-Wno-unused-function",
        "-DA7C_FW_203=1",
        f"-I{inc_dir}",
        *c_paths,
        "-o",
        str(so_path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"Host C build failed ({'branch' if is_branch else 'stock'}):\n{r.stderr}")

    lib = ctypes.CDLL(str(so_path))
    lib.harness_boot.argtypes = [ctypes.c_uint32]
    lib.harness_boot.restype = ctypes.c_int
    lib.harness_shutdown.argtypes = []
    lib.harness_shutdown.restype = ctypes.c_int
    lib.harness_set_now.argtypes = [ctypes.c_uint32]
    lib.harness_set_now.restype = None
    lib.harness_total_ui_setter_calls.argtypes = []
    lib.harness_total_ui_setter_calls.restype = ctypes.c_uint64
    lib.harness_layer_set_active_calls.argtypes = []
    lib.harness_layer_set_active_calls.restype = ctypes.c_uint64
    lib.harness_tel_find_vu2.argtypes = []
    lib.harness_tel_find_vu2.restype = ctypes.c_uint64
    return lib


GPU_SNAPSHOT_BYTES = 72 * 40 + 36 * 108 + 16  # generous upper bound; exact sizeof checked via buffer
# Exact C struct layout size on LP64 / ILP32:
# mock_panel_state = 6*4 + 4 + 4 + 4 + 4 = 40 B -> 72 * 40 = 2880 B
# mock_label_state = 6*4 + 4*4 + 4 + 64 + 4 = 112 B -> 36 * 112 = 4032 B
# tail = 4 * 4 = 16 B -> total = 6928 B
EXACT_GPU_SNAPSHOT_BYTES = 72 * 40 + 36 * 112 + 16


def _gpu_snapshot_bytes(lib: ctypes.CDLL) -> bytes:
    buf = (ctypes.c_uint8 * EXACT_GPU_SNAPSHOT_BYTES)()
    lib.harness_get_gpu_snapshot(buf)
    return bytes(buf)


# =============================================================================
# Pure-Python Raw FAT32 & exFAT Disk Image Builders for Cluttered Multi-Cluster Tests
# =============================================================================

def _fat_sfn_checksum(sfn11: bytes) -> int:
    chk = 0
    for b in sfn11:
        chk = (((chk & 1) << 7) | (chk >> 1)) + b
        chk &= 0xFF
    return chk


def _make_fat32_sfn_entry(
    sfn11: bytes, attr: int, cluster: int, size: int
) -> bytes:
    assert len(sfn11) == 11
    ent = bytearray(32)
    ent[0:11] = sfn11
    ent[11] = attr
    struct.pack_into("<H", ent, 20, (cluster >> 16) & 0xFFFF)
    struct.pack_into("<H", ent, 26, cluster & 0xFFFF)
    struct.pack_into("<I", ent, 28, size & 0xFFFFFFFF)
    return bytes(ent)


def _make_fat32_lfn_entries(
    long_name: str, sfn11: bytes, attr: int, cluster: int, size: int, bad_checksum: bool = False
) -> bytes:
    lfn_offs = (1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30)
    u16 = [ord(c) for c in long_name]
    chk = _fat_sfn_checksum(sfn11)
    if bad_checksum:
        chk = (chk ^ 0x55) & 0xFF
    n_parts = (len(u16) + 12) // 13
    if n_parts < 1:
        n_parts = 1
    padded = list(u16)
    if len(padded) < n_parts * 13:
        padded.append(0x0000)
    while len(padded) < n_parts * 13:
        padded.append(0xFFFF)

    out = bytearray()
    for order in range(n_parts, 0, -1):
        e = bytearray(b"\xFF" * 32)
        e[0] = order | (0x40 if order == n_parts else 0)
        e[11] = 0x0F
        e[12] = 0
        e[13] = chk
        e[26] = 0
        e[27] = 0
        chunk = padded[(order - 1) * 13 : order * 13]
        for idx, code in enumerate(chunk):
            struct.pack_into("<H", e, lfn_offs[idx], code)
        out.extend(e)
    out.extend(_make_fat32_sfn_entry(sfn11, attr, cluster, size))
    return bytes(out)


def _build_fat32_image(
    spc: int,
    root_entries: bytes,
    zvc_clusters: list[int],
    zvc_data: bytes,
    part_lba: int = 64,
) -> bytes:
    max_clu = max([2, *zvc_clusters]) + 8
    rsvd = 32
    fat_secs = ((max_clu + 2) * 4 + 511) // 512
    if fat_secs < 4:
        fat_secs = 4
    nfats = 2
    data_lba = rsvd + nfats * fat_secs
    total_data_secs = max((max_clu - 1) * spc + 32, 2048)
    tot_secs = data_lba + total_data_secs
    disk_secs = part_lba + tot_secs
    img = bytearray(disk_secs * 512)

    # MBR at LBA 0
    if part_lba > 0:
        img[446 + 4] = 0x0C  # FAT32 LBA
        struct.pack_into("<I", img, 446 + 8, part_lba)
        struct.pack_into("<I", img, 446 + 12, tot_secs)
        struct.pack_into("<H", img, 510, 0xAA55)

    # FAT32 VBR at part_lba
    vbr_off = part_lba * 512
    img[vbr_off : vbr_off + 3] = b"\xEB\x58\x90"
    img[vbr_off + 3 : vbr_off + 11] = b"MSWIN4.1"
    struct.pack_into("<H", img, vbr_off + 11, 512)
    img[vbr_off + 13] = spc
    struct.pack_into("<H", img, vbr_off + 14, rsvd)
    img[vbr_off + 16] = nfats
    struct.pack_into("<H", img, vbr_off + 17, 0)
    struct.pack_into("<H", img, vbr_off + 19, 0)
    img[vbr_off + 21] = 0xF8
    struct.pack_into("<H", img, vbr_off + 22, 0)
    struct.pack_into("<I", img, vbr_off + 32, tot_secs)
    struct.pack_into("<I", img, vbr_off + 36, fat_secs)
    struct.pack_into("<I", img, vbr_off + 44, 2)  # root_cluster = 2
    struct.pack_into("<H", img, vbr_off + 510, 0xAA55)

    # Populate FAT1 (and mirror to FAT2)
    def _set_fat(clu: int, val: int) -> None:
        for fi in range(nfats):
            foff = (part_lba + rsvd + fi * fat_secs) * 512 + clu * 4
            struct.pack_into("<I", img, foff, val & 0x0FFFFFFF)

    _set_fat(0, 0x0FFFFFF8)
    _set_fat(1, 0x0FFFFFFF)
    _set_fat(2, 0x0FFFFFFF)  # root cluster = 2 (1 cluster)

    for idx, c in enumerate(zvc_clusters):
        nxt = zvc_clusters[idx + 1] if idx + 1 < len(zvc_clusters) else 0x0FFFFFFF
        _set_fat(c, nxt)

    def _clu_byte_off(c: int) -> int:
        return (part_lba + data_lba + (c - 2) * spc) * 512

    img[_clu_byte_off(2) : _clu_byte_off(2) + len(root_entries)] = root_entries

    clu_bytes = spc * 512
    for idx, c in enumerate(zvc_clusters):
        chunk = zvc_data[idx * clu_bytes : (idx + 1) * clu_bytes]
        if chunk:
            dst = _clu_byte_off(c)
            img[dst : dst + len(chunk)] = chunk

    return bytes(img)


def _make_exfat_entry_set(
    name: str, is_dir: bool, first_clu: int, valid_len: int, no_chain: bool, data_len: int | None = None
) -> bytes:
    u16 = [ord(c) for c in name]
    n_fn = (len(u16) + 14) // 15
    if n_fn < 1:
        n_fn = 1
    sec_cnt = 1 + n_fn
    if data_len is None:
        data_len = valid_len

    out = bytearray()
    # 0x85 File Directory Entry
    e85 = bytearray(32)
    e85[0] = 0x85
    e85[1] = sec_cnt
    struct.pack_into("<H", e85, 4, 0x0010 if is_dir else 0x0020)
    out.extend(e85)

    # 0xC0 Stream Extension
    ec0 = bytearray(32)
    ec0[0] = 0xC0
    ec0[1] = 0x03 if no_chain else 0x01
    ec0[3] = len(u16)
    struct.pack_into("<Q", ec0, 8, valid_len)
    struct.pack_into("<I", ec0, 20, first_clu)
    struct.pack_into("<Q", ec0, 24, data_len)
    out.extend(ec0)

    # 0xC1 File Name Entries
    for p in range(n_fn):
        ec1 = bytearray(32)
        ec1[0] = 0xC1
        part = u16[p * 15 : (p + 1) * 15]
        for idx, ch in enumerate(part):
            struct.pack_into("<H", ec1, 2 + idx * 2, ch)
        out.extend(ec1)

    return bytes(out)


def _build_exfat_image(
    spc_shift: int,
    root_entries: bytes,
    zvc_clusters: list[int],
    zvc_no_chain: bool,
    zvc_data: bytes,
    part_lba: int = 64,
) -> bytes:
    spc = 1 << spc_shift
    max_clu = max([2, *zvc_clusters]) + 8
    fat_off = 32
    fat_len = ((max_clu + 4) * 4 + 511) // 512
    if fat_len < 4:
        fat_len = 4
    heap_off = fat_off + fat_len
    clu_cnt = max(max_clu + 4, 64)
    vol_len = heap_off + clu_cnt * spc
    img = bytearray((part_lba + vol_len) * 512)

    if part_lba > 0:
        img[446 + 4] = 0x07  # exFAT
        struct.pack_into("<I", img, 446 + 8, part_lba)
        struct.pack_into("<I", img, 446 + 12, vol_len)
        struct.pack_into("<H", img, 510, 0xAA55)

    vbr = part_lba * 512
    img[vbr : vbr + 3] = b"\xEB\x76\x90"
    img[vbr + 3 : vbr + 11] = b"EXFAT   "
    struct.pack_into("<Q", img, vbr + 64, part_lba)
    struct.pack_into("<Q", img, vbr + 72, vol_len)
    struct.pack_into("<I", img, vbr + 80, fat_off)
    struct.pack_into("<I", img, vbr + 84, fat_len)
    struct.pack_into("<I", img, vbr + 88, heap_off)
    struct.pack_into("<I", img, vbr + 92, clu_cnt)
    struct.pack_into("<I", img, vbr + 96, 2)  # root_cluster = 2
    img[vbr + 108] = 9  # 512 B/sector
    img[vbr + 109] = spc_shift
    img[vbr + 110] = 1  # 1 FAT
    struct.pack_into("<H", img, vbr + 510, 0xAA55)

    def _set_fat(clu: int, val: int) -> None:
        foff = (part_lba + fat_off) * 512 + clu * 4
        struct.pack_into("<I", img, foff, val & 0xFFFFFFFF)

    _set_fat(0, 0xFFFFFFF8)
    _set_fat(1, 0xFFFFFFFF)
    _set_fat(2, 0xFFFFFFFF)
    if not zvc_no_chain:
        for idx, c in enumerate(zvc_clusters):
            nxt = zvc_clusters[idx + 1] if idx + 1 < len(zvc_clusters) else 0xFFFFFFFF
            _set_fat(c, nxt)

    def _clu_off(c: int) -> int:
        return (part_lba + heap_off + (c - 2) * spc) * 512

    img[_clu_off(2) : _clu_off(2) + len(root_entries)] = root_entries
    clu_bytes = spc * 512
    for idx, c in enumerate(zvc_clusters):
        chunk = zvc_data[idx * clu_bytes : (idx + 1) * clu_bytes]
        if chunk:
            dst = _clu_off(c)
            img[dst : dst + len(chunk)] = chunk

    return bytes(img)


def _build_cluttered_fat32_disk(n_sectors: int = 256, spc: int = 8) -> tuple[bytes, list[tuple[str, int, int]]]:
    """Build a multi-cluster cluttered FAT32 disk image with ~1,300 realistic clutter entries + valid .BIN packs."""
    # Fragmented + contiguous cluster runs: [5..12], [20..27], [30..max]
    n_clusters = (n_sectors + spc - 1) // spc
    zvc_clusters: list[int] = []
    for i in range(n_clusters):
        if i < 4:
            zvc_clusters.append(5 + i)       # contiguous run 1 (32 sectors)
        elif i < 8:
            zvc_clusters.append(20 + (i - 4))  # contiguous run 2 after FAT jump (32 sectors)
        else:
            zvc_clusters.append(40 + (i - 8))  # large contiguous run 3 (192 sectors)

    root = bytearray()
    # Clutter in root before ZVC
    root.extend(_make_fat32_sfn_entry(b"SONY    VOL", 0x08, 0, 0))  # volume label
    root.extend(_make_fat32_lfn_entries("DCIM", b"DCIM       ", 0x10, 3, 0))
    root.extend(_make_fat32_lfn_entries("PRIVATE", b"PRIVATE    ", 0x10, 4, 0))
    root.extend(_make_fat32_lfn_entries("README.BIN", b"README  BIN", 0x20, 99, 8640))  # file in root, not dir
    root.extend(_make_fat32_lfn_entries("zVc", b"ZVC        ", 0x10, zvc_clusters[0], 0))
    root.extend(b"\x00" * 32)

    zvc = bytearray()
    expected: list[tuple[str, int, int]] = []

    # 1. Valid pack near start (pure 8.3)
    zvc.extend(_make_fat32_sfn_entry(b"CLASSIC BIN", 0x20, 200, 10824))
    expected.append(("CLASSIC.BIN", 200, 10824))

    # 2. Orphaned/corrupt LFN checksum whose 8.3 fallback IS a valid .BIN!
    zvc.extend(
        _make_fat32_lfn_entries(
            "Stale_Deleted_Photo.JPG", b"FALLBCK BIN", 0x20, 201, 6512, bad_checksum=True
        )
    )
    expected.append(("FALLBCK.BIN", 201, 6512))

    # 3. Massive realistic SD card clutter (~1,250 entries filling up to ~245 sectors)
    target_clutter_bytes = (n_sectors - 6) * 512
    idx = 0
    while len(zvc) < target_clutter_bytes:
        kind = idx % 8
        if kind == 0:
            # macOS AppleDouble dotfile WITH valid .BIN suffix and valid bundle byte size!
            sfn = f"_{idx % 9999:04d}   BIN".encode("ascii")[:11]
            zvc.extend(_make_fat32_lfn_entries(f"._Kodak_Pack_{idx:04d}.BIN", sfn, 0x20, 300, 4340))
        elif kind == 1:
            # 24MP JPEG with LFN
            sfn = f"DSC{idx % 99999:05d}JPG".encode("ascii")[:11]
            zvc.extend(_make_fat32_lfn_entries(f"DSC{idx:05d}_24MP_Still.JPG", sfn, 0x20, 301, 12_500_000))
        elif kind == 2:
            # .CUBE text LUT (valid size window 2180..38832, wrong extension!)
            sfn = f"LUT{idx % 99999:05d}CUB".encode("ascii")[:11]
            zvc.extend(_make_fat32_lfn_entries(f"Cinema_Grade_{idx:04d}.cube", sfn, 0x20, 302, 18_000))
        elif kind == 3:
            # Deleted 0xE5 entry
            del_ent = bytearray(_make_fat32_sfn_entry(b"OLD     BIN", 0x20, 303, 8640))
            del_ent[0] = 0xE5
            zvc.extend(del_ent)
        elif kind == 4:
            # Subdirectory named Something.BIN (must be rejected because is_dir == 1)
            sfn = f"SUB{idx % 99999:05d}BIN".encode("ascii")[:11]
            zvc.extend(_make_fat32_lfn_entries(f"SubFolder_{idx:04d}.BIN", sfn, 0x10, 304, 8640))
        elif kind == 5:
            # Hidden/system .BIN (attr & 0x06 != 0 -> rejected on FAT32)
            sfn = f"HID{idx % 99999:05d}BIN".encode("ascii")[:11]
            zvc.extend(_make_fat32_lfn_entries(f"Hidden_{idx:04d}.BIN", sfn, 0x22, 305, 8640))
        elif kind == 6:
            # Too-small and too-large .BIN files
            sfn1 = f"SML{idx % 99999:05d}BIN".encode("ascii")[:11]
            sfn2 = f"BIG{idx % 99999:05d}BIN".encode("ascii")[:11]
            zvc.extend(_make_fat32_lfn_entries(f"TooSmall_{idx:04d}.BIN", sfn1, 0x20, 306, 2179))
            zvc.extend(_make_fat32_lfn_entries(f"TooLarge_{idx:04d}.BIN", sfn2, 0x20, 307, 38833))
        else:
            # Pure 8.3 ARW RAW file
            sfn = f"RAW{idx % 99999:05d}ARW".encode("ascii")[:11]
            zvc.extend(_make_fat32_sfn_entry(sfn, 0x20, 308, 25_800_000))
        idx += 1

    # 4. Valid Unicode LFN & multi-part LFN .BIN packs near the very end of the 256-sector directory!
    zvc.extend(
        _make_fat32_lfn_entries("Fuji_Eterna_Film_3D.BiN", b"FUJIET~1BIN", 0x20, 210, 38832)
    )
    expected.append(("Fuji_Eterna_Film_3D.BiN", 210, 38832))

    zvc.extend(
        _make_fat32_lfn_entries("シネマ東京_LookPack.bin", b"CINETK~1BIN", 0x20, 211, 2180)
    )
    expected.append(("シネマ東京_LookPack.bin", 211, 2180))

    zvc.extend(b"\x00" * 32)
    img = _build_fat32_image(spc=spc, root_entries=bytes(root), zvc_clusters=zvc_clusters, zvc_data=bytes(zvc))
    return img, expected


def _build_cluttered_exfat_disk(
    n_sectors: int = 256, spc_shift: int = 3, dir_no_chain: bool = True
) -> tuple[bytes, list[tuple[str, int, int, int]]]:
    spc = 1 << spc_shift
    n_clusters = (n_sectors + spc - 1) // spc
    if dir_no_chain:
        zvc_clusters = [10 + i for i in range(n_clusters)]
    else:
        zvc_clusters = (
            [10 + i for i in range(min(4, n_clusters))]
            + [30 + (i - 4) for i in range(4, n_clusters)]
        )

    root = bytearray()
    root.extend(_make_exfat_entry_set("DCIM", True, 3, 0, True))
    root.extend(_make_exfat_entry_set("MP_ROOT", True, 4, 0, True))
    root.extend(_make_exfat_entry_set("NOTDIR", False, 5, 8640, True))  # 3-char file named NOTDIR/ZVC
    root.extend(_make_exfat_entry_set("ZVC", False, 6, 8640, True))     # file named ZVC (not dir!)
    root.extend(_make_exfat_entry_set("ZvC", True, zvc_clusters[0], n_sectors * 512, dir_no_chain))
    root.extend(b"\x00" * 32)

    zvc = bytearray()
    expected: list[tuple[str, int, int, int]] = []

    zvc.extend(_make_exfat_entry_set("VENICE_Base.bin", False, 150, 12980, True))
    expected.append(("VENICE_Base.bin", 150, 12980, 1))

    target_clutter_bytes = (n_sectors - 6) * 512
    idx = 0
    while len(zvc) < target_clutter_bytes:
        kind = idx % 7
        if kind == 0:
            zvc.extend(_make_exfat_entry_set(f"._AppleDouble_{idx:04d}.bin", False, 300, 6512, True))
        elif kind == 1:
            zvc.extend(_make_exfat_entry_set(f"C{idx:04d}_4K_OpenGate.MP4", False, 301, 450_000_000, True))
        elif kind == 2:
            zvc.extend(_make_exfat_entry_set(f"Grade_{idx:04d}.cube", False, 302, 16_384, True))
        elif kind == 3:
            # Deleted exFAT entry set (high bit 0x80 cleared -> 0x05, 0x40, 0x41)
            raw_del = bytearray(_make_exfat_entry_set("Deleted_Pack.bin", False, 303, 8640, True))
            for off in range(0, len(raw_del), 32):
                raw_del[off] &= 0x7F
            zvc.extend(raw_del)
        elif kind == 4:
            # Subdirectory ending in .bin
            zvc.extend(_make_exfat_entry_set(f"Folder_{idx:04d}.bin", True, 304, 8640, True))
        elif kind == 5:
            # Invalid valid_len > data_len
            zvc.extend(_make_exfat_entry_set(f"CorruptLen_{idx:04d}.bin", False, 305, 8640, True, data_len=4096))
        else:
            # Size outside ZVC bundle bounds
            zvc.extend(_make_exfat_entry_set(f"Tiny_{idx:04d}.bin", False, 306, 1024, True))
        idx += 1

    # Multi-0xC1 (>15 UTF-16 chars) + Unicode CJK pack near end of 256 sectors
    zvc.extend(_make_exfat_entry_set("Kodak_2383_Print_Master.BIN", False, 160, 38832, False))
    expected.append(("Kodak_2383_Print_Master.BIN", 160, 38832, 0))

    zvc.extend(_make_exfat_entry_set("映画ルック_56.bin", False, 161, 2180, True))
    expected.append(("映画ルック_56.bin", 161, 2180, 1))

    zvc.extend(b"\x00" * 32)
    img = _build_exfat_image(
        spc_shift=spc_shift,
        root_entries=bytes(root),
        zvc_clusters=zvc_clusters,
        zvc_no_chain=dir_no_chain,
        zvc_data=bytes(zvc),
    )
    return img, expected


def _build_46kb_maps_text(include_libmpr: bool = True, include_vu2: bool = True) -> bytes:
    lines: list[str] = []
    addr = 0x01000000
    for i in range(588):
        hi = addr + 0x10000
        perms = "r-xp" if (i % 3 == 0) else ("r--p" if (i % 3 == 1) else "rw-p")
        if i == 120:
            # Decoy non-executable r--p mappings for libmpr.so and viewUnified2.so (must NOT match!)
            lines.append(f"{addr:08x}-{hi:08x} r--p 00000000 b3:02 {1000 + i:<6d}     /usr/lib/libmpr.so\n")
        elif i == 121:
            lines.append(f"{addr:08x}-{hi:08x} rw-p 00010000 b3:02 {1000 + i:<6d}     /usr/lib/viewUnified2.so\n")
        else:
            lines.append(
                f"{addr:08x}-{hi:08x} {perms} 00000000 b3:02 {1000 + i:<6d}     /usr/lib/libSonyMod_{i:03d}.so\n"
            )
        addr = hi

    if include_vu2:
        lines.append("05100000-0589a000 r-xp 00000000 b3:02 8801       /usr/lib/viewUnified2.so\n")
    if include_libmpr:
        lines.append("04a10000-04b28000 r-xp 00000000 b3:02 8802       /usr/lib/libmpr.so\n")
    for j in range(10):
        hi = addr + 0x10000
        lines.append(f"{addr:08x}-{hi:08x} rw-p 00000000 00:00 0          [anon_{j:02d}]\n")
        addr = hi
    lines.append("be800000-be821000 rw-p 00000000 00:00 0          [stack]\n")
    blob = "".join(lines).encode("ascii")
    assert 44_000 <= len(blob) <= 48_000, f"Unexpected maps size {len(blob)}"
    return blob


# =============================================================================
# Unit Tests
# =============================================================================

class FirmwareFcBig6HudAndDirScanTests(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory[str]
    stock: ctypes.CDLL
    branch: ctypes.CDLL

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="abaycine_fw_fc_big6_test_")
        root = Path(cls._tmpdir.name)
        cls.stock = _stage_and_build_host_lib(root / "stock", is_branch=False)
        cls.branch = _stage_and_build_host_lib(root / "branch", is_branch=True)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    # -------------------------------------------------------------------------
    # 1. ARMv7 Cortex-A5 Freestanding Thumb-2 PIE Cross-Compile & ELF Audit
    # -------------------------------------------------------------------------
    def test_armv7_cortex_a5_freestanding_pie_cross_compile_and_elf_audit(self) -> None:
        arm_gcc = shutil.which("arm-none-eabi-gcc")
        clang_bin = shutil.which("clang")
        if not arm_gcc and not clang_bin:
            self.skipTest("Neither arm-none-eabi-gcc nor clang ARMv7 backend available")

        if arm_gcc:
            cc_cmd = [
                arm_gcc,
                "-mthumb",
                "-mcpu=cortex-a5",
                "-mfpu=vfpv3-d16",
                "-mfloat-abi=softfp",
            ]
        else:
            cc_cmd = [
                clang_bin,
                "--target=armv7a-linux-gnueabi",
                "-mthumb",
                "-mcpu=cortex-a5",
                "-mfloat-abi=soft",
                "-fno-jump-tables",
                "-Wno-unknown-attributes",
            ]

        common_flags = [
            *cc_cmd,
            "-Os",
            "-ffreestanding",
            "-fno-builtin",
            "-nostdlib",
            "-fno-stack-protector",
            "-fomit-frame-pointer",
            "-fpie",
            "-fvisibility=hidden",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wno-unused-parameter",
            f"-I{FW_INC_DIR}",
            "-DA7C_FW_203=1",
        ]

        forbidden_relocs = {
            2: "R_ARM_ABS32",
            21: "R_ARM_GLOB_DAT",
            22: "R_ARM_JUMP_SLOT",
            25: "R_ARM_GOT",
            26: "R_ARM_GOT_BREL",
            27: "R_ARM_PLT32",
            38: "R_ARM_TARGET1",
            96: "R_ARM_GOT_PREL",
        }
        forbidden_undef = {
            "memset",
            "memcpy",
            "memmove",
            "__aeabi_memset",
            "__aeabi_memset4",
            "__aeabi_memset8",
            "__aeabi_memclr",
            "__aeabi_memclr4",
            "__aeabi_memclr8",
            "__aeabi_memcpy",
            "__aeabi_memcpy4",
            "__aeabi_memcpy8",
            "__aeabi_memmove",
            "__aeabi_memmove4",
            "__aeabi_memmove8",
        }

        with tempfile.TemporaryDirectory(prefix="abaycine_arm32_") as arm_td:
            arm_dir = Path(arm_td)

            for hdr in ("cine_state.h", "zvc_sd.h", "dbl_jpeg.h"):
                out_o = arm_dir / f"{hdr}.o"
                r = subprocess.run(
                    [*common_flags, "-Wno-unused-function", "-x", "c", "-c", str(FW_INC_DIR / hdr), "-o", str(out_o)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r.returncode, 0, f"ARMv7 header compile failed for {hdr}:\n{r.stderr}")

            c_files = sorted(Path(p) for p in glob.glob(str(FW_SRC_DIR / "*.c")))
            self.assertEqual(len(c_files), 8)
            for cf in c_files:
                out_o = arm_dir / f"{cf.stem}.o"
                r = subprocess.run(
                    [*common_flags, "-c", str(cf), "-o", str(out_o)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r.returncode, 0, f"ARMv7 compile failed for {cf.name}:\n{r.stderr}")
                elf = out_o.read_bytes()
                self.assertEqual(elf[:4], b"\x7fELF")
                self.assertEqual(elf[4], 1, "Expected 32-bit ELFCLASS32")
                self.assertEqual(struct.unpack_from("<H", elf, 18)[0], 40, "Expected EM_ARM (40)")

                e_shoff = struct.unpack_from("<I", elf, 32)[0]
                e_shentsize, e_shnum = struct.unpack_from("<HH", elf, 46)
                shdrs = [
                    struct.unpack_from("<10I", elf, e_shoff + i * e_shentsize)
                    for i in range(e_shnum)
                ]
                for sh in shdrs:
                    sh_type, _, _, sh_offset, sh_size, sh_link, _, _, sh_entsize = sh[1:]
                    if sh_type in (4, 9) and sh_entsize:
                        for off in range(sh_offset, sh_offset + sh_size, sh_entsize):
                            _, r_info = struct.unpack_from("<II", elf, off)
                            rtype = r_info & 0xFF
                            self.assertNotIn(
                                rtype,
                                forbidden_relocs,
                                f"{cf.name} emitted forbidden relocation {forbidden_relocs.get(rtype)}",
                            )
                    elif sh_type == 2 and sh_entsize:  # SHT_SYMTAB
                        str_sh = shdrs[sh_link]
                        strtab = elf[str_sh[4] : str_sh[4] + str_sh[5]]
                        for off in range(sh_offset, sh_offset + sh_size, sh_entsize):
                            st_name, _, _, _, _, st_shndx = struct.unpack_from("<IIIBBH", elf, off)
                            end = strtab.find(b"\x00", st_name)
                            nm = strtab[st_name:end].decode("utf-8", "replace")
                            if st_shndx == 0:
                                self.assertNotIn(
                                    nm,
                                    forbidden_undef,
                                    f"{cf.name} emitted external libc/aeabi symbol {nm}",
                                )

            # Check ARM32 offsetof(status_magic) == 0 and sizeof(struct cine_app) <= 92.5 KB << 98,304 B
            probe_c = arm_dir / "probe_layout.c"
            probe_o = arm_dir / "probe_layout.o"
            probe_c.write_text(
                '#include "cine_state.h"\n'
                "_Static_assert(__builtin_offsetof(struct cine_app, status_magic) == 0, \"status_magic != 0\");\n"
                "_Static_assert(sizeof(struct cine_app) <= 94720, \"cine_app > 92.5 KB\");\n"
                "_Static_assert(sizeof(struct cine_app) <= 98304, \"cine_app > 98304 B\");\n"
                "char cine_app_size_probe[sizeof(struct cine_app)];\n",
                encoding="utf-8",
            )
            rp = subprocess.run(
                [*common_flags, "-c", str(probe_c), "-o", str(probe_o)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(rp.returncode, 0, f"Layout probe failed:\n{rp.stderr}")

    # -------------------------------------------------------------------------
    # 2. False Color Persistent VPH mmap2, 51-Word LUT Diff, Re-Snapshot & Teardown
    # -------------------------------------------------------------------------
    def test_falsecolor_persistent_mmap_lut_diff_resnapshot_clobber_eacces_and_teardown(self) -> None:
        self.assertEqual(self.stock.harness_boot(1000), 0)
        self.assertEqual(self.branch.harness_boot(1000), 0)

        for lib in (self.stock, self.branch):
            lib.harness_vph_seed_stock_curve(10)

        vph_s = (ctypes.c_uint8 * 4096)()
        vph_b = (ctypes.c_uint8 * 4096)()
        st = (ctypes.c_uint64 * 8)()

        def _assert_vph_parity(msg: str) -> None:
            self.stock.harness_vph_copy_out(vph_s)
            self.branch.harness_vph_copy_out(vph_b)
            self.assertEqual(bytes(vph_b), bytes(vph_s), msg)

        # 0 -> Rec.709 (mode 1): 1 open, 1 mmap2, 1 close, 0 munmap, 4 yc + 51 lut = 55 writes
        self.branch.harness_fc_clear_counters()
        self.stock.harness_fc_set_mode(1, 1100)
        self.branch.harness_fc_set_mode(1, 1100)
        _assert_vph_parity("0 -> Rec.709 mismatch")
        self.branch.harness_fc_get_stats(st)
        self.assertEqual(tuple(st[:6]), (1, 1, 1, 0, 4, 51))

        # Same-mode call (Rec.709 -> Rec.709): 55 -> 0 MMIO writes!
        self.branch.harness_fc_clear_counters()
        self.stock.harness_fc_set_mode(1, 1120)
        self.branch.harness_fc_set_mode(1, 1120)
        _assert_vph_parity("Rec.709 same-mode mismatch")
        self.branch.harness_fc_get_stats(st)
        self.assertEqual(tuple(st[:6]), (0, 0, 0, 0, 0, 0))

        # Rec.709 <-> S-Log3: 55 -> 9 MMIO writes (0 yc + 9 lut), 0 syscalls!
        for target_mode in (2, 1):
            self.branch.harness_fc_clear_counters()
            self.stock.harness_fc_set_mode(target_mode, 1150)
            self.branch.harness_fc_set_mode(target_mode, 1150)
            _assert_vph_parity(f"Rec.709 <-> S-Log3 (mode={target_mode}) mismatch")
            self.branch.harness_fc_get_stats(st)
            self.assertEqual(tuple(st[:6]), (0, 0, 0, 0, 0, 9))

        # Switch to Atomos (mode 3), then Atomos <-> Skin (mode 4): 55 -> 9 MMIO writes!
        self.stock.harness_fc_set_mode(3, 1200)
        self.branch.harness_fc_set_mode(3, 1200)
        _assert_vph_parity("S-Log3 -> Atomos mismatch")

        for target_mode in (4, 3):
            self.branch.harness_fc_clear_counters()
            self.stock.harness_fc_set_mode(target_mode, 1250)
            self.branch.harness_fc_set_mode(target_mode, 1250)
            _assert_vph_parity(f"Atomos <-> Skin (mode={target_mode}) mismatch")
            self.branch.harness_fc_get_stats(st)
            self.assertEqual(tuple(st[:6]), (0, 0, 0, 0, 0, 9))

        # Turn OFF (mode 0): restores stock VPH 1:1, keeps fc_panel_va mapped (0 munmaps!), clears fc_bak_valid = 0
        self.branch.harness_fc_clear_counters()
        self.stock.harness_fc_set_mode(0, 1300)
        self.branch.harness_fc_set_mode(0, 1300)
        _assert_vph_parity("OFF restore curve 10 mismatch")
        self.branch.harness_fc_get_stats(st)
        self.assertEqual(st[3], 0)  # 0 munmaps on OFF
        self.assertEqual(st[6], 1)  # VPH page remains mapped
        self.assertEqual(st[7], 1)  # fc_panel_va != 0
        self.assertEqual(self.branch.harness_fc_get_bak_valid(), 0)

        # Simulate Sony Monitor Brightness edit while FC is OFF (new stock curve 77)!
        for lib in (self.stock, self.branch):
            lib.harness_vph_seed_stock_curve(77)

        # Next 0 -> Rec.709 MUST re-snapshot new curve 77 with ZERO /dev/mem or mmap2 syscalls!
        self.branch.harness_fc_clear_counters()
        self.stock.harness_fc_set_mode(1, 1400)
        self.branch.harness_fc_set_mode(1, 1400)
        _assert_vph_parity("Re-snapshot new brightness curve 77 while ON mismatch")
        self.branch.harness_fc_get_stats(st)
        self.assertEqual(tuple(st[:4]), (0, 0, 0, 0))
        self.assertEqual(tuple(st[4:6]), (4, 51))

        # Turn OFF again -> MUST restore curve 77 (NOT stale curve 10!)
        self.stock.harness_fc_set_mode(0, 1450)
        self.branch.harness_fc_set_mode(0, 1450)
        _assert_vph_parity("Restore updated brightness curve 77 on OFF mismatch")

        # Turn ON (Skin = 4), then simulate Sony EVF->LCD clobbering yc[3] + LUT registers
        self.stock.harness_fc_set_mode(4, 1500)
        self.branch.harness_fc_set_mode(4, 1500)
        self.branch.harness_vph_clobber_yc(3, 0x00440022, 1)
        self.branch.harness_fc_clear_counters()
        self.branch.harness_fc_tick(1750)  # >= 200ms -> full 55-word self-heal!
        self.branch.harness_fc_get_stats(st)
        self.assertEqual(tuple(st[4:6]), (4, 51))
        _assert_vph_parity("EVF->LCD yc[3] clobber self-heal mismatch")

        # cine_life(0) while FC is STILL ON must restore stock curve 77 AND munmap(fc_panel_va, 4096)
        self.stock.harness_fc_set_mode(0, 1800)  # reference restored curve 77 on stock
        self.branch.harness_fc_clear_counters()
        self.assertEqual(self.branch.harness_shutdown(), 0)
        self.branch.harness_fc_get_stats(st)
        self.assertEqual(st[3], 1)  # 1 munmap on cine_life(0)
        self.assertEqual(st[6], 0)  # unmapped
        self.assertEqual(st[7], 0)  # fc_panel_va == 0
        _assert_vph_parity("cine_life(0) VPH stock restore before munmap mismatch")

        # /dev/mem -EACCES fail-safe on fresh boot
        self.assertEqual(self.branch.harness_boot(2000), 0)
        self.branch.harness_fc_set_devmem_allow(0)
        self.branch.harness_fc_clear_counters()
        self.branch.harness_fc_set_mode(2, 2100)
        self.branch.harness_fc_get_stats(st)
        self.assertEqual(self.branch.harness_fc_get_mode(), 0)
        self.assertEqual(self.branch.harness_fc_get_bak_valid(), 0)
        self.assertEqual(tuple(st[:6]), (1, 0, 0, 0, 0, 0))
        self.assertEqual(st[7], 0)
        self.assertEqual(self.branch.harness_shutdown(), 0)

    # -------------------------------------------------------------------------
    # 3. 90-Frame Chaos BIG 6 & MINI HUD Bit-Exact GPU Snapshot Parity
    # -------------------------------------------------------------------------
    def test_90_frame_chaos_big6_and_mini_hud_gpu_snapshot_parity(self) -> None:
        self.assertEqual(self.stock.harness_boot(1000), 0)
        self.assertEqual(self.branch.harness_boot(1000), 0)

        rng = random.Random(20261225)
        look_pool = [
            b"Fuji Eterna",
            b"Kodak 2383",
            b"S-Cinetone",
            b"VENICE Rec709",
            b"CustomSD_V1",
            b"CustomSD_V2_Renamed",
        ]

        # Part A: 90-frame BIG 6 chaos sequence (covering vu_base=9 & vu_base=10, Look rename on same slot,
        # zero-delta VU frame, intervening Menu/LP/DBL/HUD views, and ui.labels[0] sanity guard)
        state = {
            "cm_item": -1,
            "venc_br": 0,
            "venc_422": 0,
            "rec_lock": 0,
            "lp_sel": 2,
            "lp_ab": 0,
            "look_name": b"Fuji Eterna",
            "is_rec": 0,
            "rec_sec": 0,
            "sh_num": 1,
            "sh_den": 50,
            "fnum100": 180,
            "iso": 800,
            "iso_auto": 0,
            "wb_mode": 14,
            "wb_k": 5600,
            "batt": 88,
            "mov_fmt": 11,
            "mov_fps": 3,
            "mov_br": 14,
            "mov_pal": 1,
            "aud_l": 4,
            "aud_r": 6,
            "pk_l": 9,
            "pk_r": 11,
        }

        vu_fast_frames = 0
        for frame in range(90):
            if frame in (12, 41):
                # Intervening view render without changing BIG 6 fields
                for lib in (self.stock, self.branch):
                    if frame == 12:
                        lib.harness_render_lp()
                    else:
                        lib.harness_render_menu()
            elif frame == 27:
                # Corrupt ui.labels[0] on branch only to test ui.labels[0] sanity guard, then restore font word
                self.branch.harness_corrupt_ui_label0()
                self.branch.harness_restore_ui_label0_font()
            elif frame == 33:
                # Mutate look_names[lp_sel] IN-PLACE on the SAME lp_sel (FNV-1a hash must trigger full redraw!)
                state["look_name"] = b"CustomSD_V2_Renamed"
            elif frame % 3 != 0:
                # Pure 30 fps Audio VU update (fast path!)
                if frame != 19:  # frame 19 tests 0-delta identical VU mask
                    state["aud_l"] = rng.randint(0, 15)
                    state["aud_r"] = rng.randint(0, 15)
                    state["pk_l"] = max(state["aud_l"], rng.randint(0, 15))
                    state["pk_r"] = max(state["aud_r"], rng.randint(0, 15))
                vu_fast_frames += 1
            else:
                # Mutate non-VU BIG 6 state (cm_item switches vu_base 9 <-> 10, telemetry, codecs, etc.)
                state["cm_item"] = rng.choice([-1, 0, 1, 2, 3, 4, 5])
                state["venc_br"] = rng.choice([0, 1, 2])
                state["venc_422"] = rng.choice([0, 1, 2])
                state["rec_lock"] = rng.choice([0, 1, 2, 3])
                state["lp_sel"] = rng.choice([0, 1, 2, 5])
                state["lp_ab"] = rng.choice([0, 1])
                state["look_name"] = rng.choice(look_pool)
                state["is_rec"] = rng.choice([0, 1])
                state["rec_sec"] = rng.randint(0, 7500)
                state["sh_num"] = rng.choice([0, 1, 2])
                state["sh_den"] = rng.choice([1, 48, 50, 100])
                state["fnum100"] = rng.choice([0, 140, 280, 1100])
                state["iso"] = rng.choice([0, 640, 3200, 12800])
                state["iso_auto"] = rng.choice([0, 1])
                state["wb_mode"] = rng.randint(0, 15)
                state["wb_k"] = rng.choice([3200, 5500])
                state["batt"] = rng.choice([-1, 9, 15, 74, 100])
                state["mov_fmt"] = rng.choice([3, 4, 10, 11])
                state["mov_fps"] = rng.choice([1, 2, 3, 4])
                state["mov_br"] = rng.choice([4, 6, 10, 11, 14])
                state["mov_pal"] = rng.choice([0, 1])
                state["aud_l"] = rng.randint(0, 15)
                state["aud_r"] = rng.randint(0, 15)
                state["pk_l"] = rng.randint(0, 15)
                state["pk_r"] = rng.randint(0, 15)

            args = (
                state["cm_item"], state["venc_br"], state["venc_422"], state["rec_lock"],
                state["lp_sel"], state["lp_ab"], state["look_name"],
                state["is_rec"], state["rec_sec"], state["sh_num"], state["sh_den"],
                state["fnum100"], state["iso"], state["iso_auto"], state["wb_mode"], state["wb_k"],
                state["batt"], state["mov_fmt"], state["mov_fps"], state["mov_br"], state["mov_pal"],
                state["aud_l"], state["aud_r"], state["pk_l"], state["pk_r"],
            )
            for lib in (self.stock, self.branch):
                lib.harness_config_big6_state(*args)
                lib.harness_clear_ui_counters()
                lib.harness_render_big6()

            self.assertEqual(
                _gpu_snapshot_bytes(self.branch),
                _gpu_snapshot_bytes(self.stock),
                f"BIG 6 GPU snapshot mismatch at chaos frame {frame} (cm_item={state['cm_item']})",
            )
            if frame == 19:
                # Zero-delta VU frame must emit 0 widget setter calls!
                self.assertEqual(self.branch.harness_total_ui_setter_calls(), 0)

        self.assertGreater(vu_fast_frames, 40)

        # Part B: 90-frame MINI HUD chaos sequence (1 Hz REC MM:SS ticks, hidden-layer skip, guides, locks, DBL pill)
        hstate = {
            "playback": 0,
            "suppressed": 0,
            "guide": 2,
            "matte": 1,
            "center_mk": 3,
            "rec_tally": 2,
            "fc_mode": 0,
            "venc_br": 2,
            "venc_422": 1,
            "rec_lock": 3,
            "awbl": 1,
            "ael": 0,
            "is_rec": 1,
            "rec_sec": 0,
            "sh_num": 1,
            "sh_den": 48,
            "fnum100": 200,
            "iso": 800,
            "iso_auto": 1,
            "wb_mode": 14,
            "wb_k": 5600,
            "batt": 91,
            "lp_sel": 1,
            "lp_ab": 0,
            "look_name": b"Kodak 2383",
            "dbl_busy": 0,
            "dbl_pct": 0,
            "dbl_auto": 0,
        }

        for frame in range(90):
            if frame in (15, 55):
                for lib in (self.stock, self.branch):
                    if frame == 15:
                        lib.harness_render_big6()
                    else:
                        lib.harness_render_dbl()
            elif frame in (20, 21, 22):
                # Hidden HUD frames: frame 20 hides layer (1 call), frames 21-22 skip ui_set_visible(0) (0 calls!)
                hstate["playback"] = 1 if frame == 20 else 0
                hstate["suppressed"] = 1 if frame == 21 else 0
                if frame == 22:
                    hstate["guide"] = 0
                    hstate["center_mk"] = 0
                    hstate["rec_tally"] = 0
                    hstate["fc_mode"] = 0
            elif frame == 23:
                # Restore MINI HUD recording
                hstate["playback"] = 0
                hstate["suppressed"] = 0
                hstate["guide"] = 2
                hstate["center_mk"] = 3
                hstate["rec_tally"] = 2
                hstate["is_rec"] = 1
            elif frame == 38:
                # Same-slot look name change
                hstate["look_name"] = b"S-Cinetone"
            elif frame % 3 != 0 and hstate["rec_tally"] == 2 and hstate["is_rec"] == 1 and hstate["dbl_busy"] == 0:
                # Pure 1 Hz REC MM:SS tick!
                hstate["rec_sec"] += 1
            else:
                hstate["playback"] = 0
                hstate["suppressed"] = 0
                hstate["guide"] = rng.randint(0, 16)
                hstate["matte"] = rng.choice([0, 1])
                hstate["center_mk"] = rng.randint(0, 3)
                hstate["rec_tally"] = rng.choice([2, 2, 2, 1, 3, 0])
                hstate["fc_mode"] = rng.choice([0, 1, 3])
                hstate["venc_br"] = rng.choice([0, 1, 2])
                hstate["venc_422"] = rng.choice([0, 1])
                hstate["rec_lock"] = rng.choice([0, 1, 2, 3])
                hstate["awbl"] = rng.choice([0, 1])
                hstate["ael"] = rng.choice([0, 1])
                hstate["is_rec"] = rng.choice([1, 1, 0])
                hstate["rec_sec"] = rng.randint(0, 3599)
                hstate["batt"] = rng.choice([-1, 12, 65])
                hstate["wb_mode"] = rng.randint(1, 14)
                hstate["lp_sel"] = rng.choice([0, 1, 3])
                hstate["lp_ab"] = rng.choice([0, 1])
                hstate["look_name"] = rng.choice(look_pool)
                hstate["dbl_busy"] = 1 if frame == 66 else 0
                hstate["dbl_pct"] = 45 if frame == 66 else 0

            hargs = (
                hstate["playback"], hstate["suppressed"],
                hstate["guide"], hstate["matte"], hstate["center_mk"], hstate["rec_tally"], hstate["fc_mode"],
                hstate["venc_br"], hstate["venc_422"], hstate["rec_lock"],
                hstate["awbl"], hstate["ael"], hstate["is_rec"], hstate["rec_sec"],
                hstate["sh_num"], hstate["sh_den"], hstate["fnum100"], hstate["iso"], hstate["iso_auto"],
                hstate["wb_mode"], hstate["wb_k"], hstate["batt"],
                hstate["lp_sel"], hstate["lp_ab"], hstate["look_name"],
                hstate["dbl_busy"], hstate["dbl_pct"], hstate["dbl_auto"],
            )
            for lib in (self.stock, self.branch):
                lib.harness_config_hud_state(*hargs)
                lib.harness_clear_ui_counters()
                lib.harness_render_hud()

            self.assertEqual(
                _gpu_snapshot_bytes(self.branch),
                _gpu_snapshot_bytes(self.stock),
                f"MINI HUD GPU snapshot mismatch at chaos frame {frame}",
            )
            if frame in (21, 22):
                # Layer was already hidden on frame 20 -> 0 redundant FN_LAYER_SET_ACTIVE(0) calls!
                self.assertEqual(self.branch.harness_layer_set_active_calls(), 0)
                self.assertEqual(self.stock.harness_layer_set_active_calls(), 1)
            if frame == 25:
                # Frame 24 was full MINI HUD render after frame 23 restore, frame 25 is pure 1 Hz REC tick -> 1 call!
                self.assertEqual(self.branch.harness_total_ui_setter_calls(), 1)

    # -------------------------------------------------------------------------
    # 4. /proc/cine_venc Dedup, Single-FD Batched Reset & 2000 ms Negative Backoff
    # -------------------------------------------------------------------------
    def test_proc_cine_venc_shadow_dedup_batched_reset_and_backoff(self) -> None:
        self.assertEqual(self.stock.harness_boot(1000), 0)
        self.assertEqual(self.branch.harness_boot(1000), 0)

        st = (ctypes.c_uint64 * 3)()
        log_buf = ctypes.create_string_buffer(256)

        # 1. Right after boot, shadows are -1 (unknown). First Reset All Mods uses 1 open (3 -> 1 open)
        self.branch.harness_venc_clear()
        self.branch.harness_menu_activate(4, 3, 1000)  # CM_TAB_SYSTEM, Reset All Mods
        self.branch.harness_venc_get_stats(st, log_buf, 256)
        self.assertEqual(tuple(st), (1, 3, 1))
        self.assertEqual(log_buf.value, b"G0,B0,C0")

        # 2. Now VENC is known stock (0, 0, 0): Reset All Mods performs 9 -> 0 syscalls!
        self.branch.harness_venc_clear()
        self.branch.harness_menu_activate(4, 3, 1050)
        self.branch.harness_venc_get_stats(st, log_buf, 256)
        self.assertEqual(tuple(st), (0, 0, 0))
        self.assertEqual(log_buf.value, b"")

        # 3. Dirty ONLY Bitrate (0 -> 1 -> B1), then Reset All Mods -> 1 open, 1 write ("B0"), 1 close!
        self.branch.harness_venc_clear()
        self.branch.harness_menu_activate(2, 0, 1100)  # CM_TAB_CINE, Bitrate -> 1
        self.branch.harness_venc_get_stats(st, log_buf, 256)
        self.assertEqual(tuple(st), (1, 1, 1))
        self.assertEqual(log_buf.value, b"B1")

        self.branch.harness_venc_clear()
        self.branch.harness_menu_activate(4, 3, 1150)  # Reset All Mods -> only B0 needed!
        self.branch.harness_venc_get_stats(st, log_buf, 256)
        self.assertEqual(tuple(st), (1, 1, 1))
        self.assertEqual(log_buf.value, b"B0")

        # 4. Cycle Bitrate 0 -> 1 -> 2 -> 0 manually, then Reset All Mods -> 0 syscalls on reset!
        for t_ms in (1200, 1210, 1220):
            self.branch.harness_menu_activate(2, 0, t_ms)
        self.branch.harness_venc_clear()
        self.branch.harness_menu_activate(4, 3, 1250)
        self.branch.harness_venc_get_stats(st, log_buf, 256)
        self.assertEqual(tuple(st), (0, 0, 0))

        # 5. Missing /proc/cine_venc -> 2000 ms negative backoff
        self.branch.harness_venc_config(0, 0)  # /proc/cine_venc returns -ENOENT
        self.branch.harness_venc_clear()
        self.branch.harness_big6_activate_bitrate_key(2000)  # 1st open fails at t=2000
        self.branch.harness_venc_get_stats(st, log_buf, 256)
        self.assertEqual(st[0], 1)

        # Next 1999 ms (t=2000..3999): 0 open syscalls across repeated toggles!
        for t_ms in (2000, 2900, 3999):
            self.branch.harness_big6_activate_bitrate_key(t_ms)
        self.branch.harness_venc_get_stats(st, log_buf, 256)
        self.assertEqual(st[0], 1)

        # At t=4000 (+2000 ms), driver becomes available -> retries and writes active non-stock mode ("B2")!
        self.branch.harness_venc_config(1, 0)
        self.branch.harness_big6_activate_bitrate_key(4000)
        self.branch.harness_venc_get_stats(st, log_buf, 256)
        self.assertEqual(tuple(st), (2, 1, 1))
        self.assertEqual(log_buf.value, b"B2")

    # -------------------------------------------------------------------------
    # 5. /proc/self/maps 4096 B Scanner, Straddling, Short Reads, -EINTR & Backoff
    # -------------------------------------------------------------------------
    def test_maps_4096_scanner_straddling_short_reads_eintr_and_ogtag_backoff(self) -> None:
        self.assertEqual(self.stock.harness_boot(1000), 0)
        self.assertEqual(self.branch.harness_boot(1000), 0)

        maps_46k = _build_46kb_maps_text(include_libmpr=True, include_vu2=True)
        ms_s = (ctypes.c_uint64 * 3)()
        ms_b = (ctypes.c_uint64 * 3)()
        lo_s, hi_s = ctypes.c_uint64(0), ctypes.c_uint64(0)
        lo_b, hi_b = ctypes.c_uint64(0), ctypes.c_uint64(0)

        # 1. Full 46 KB maps syscall count reduction: 91 -> 13/12 syscalls
        self.stock.harness_maps_config(maps_46k, len(maps_46k), 0, 0)
        self.branch.harness_maps_config(maps_46k, len(maps_46k), 0, 0)
        self.assertEqual(self.stock.harness_ogt_find(ctypes.byref(lo_s), ctypes.byref(hi_s)), 1)
        self.assertEqual(self.branch.harness_ogt_find(ctypes.byref(lo_b), ctypes.byref(hi_b)), 1)
        self.assertEqual((lo_b.value, hi_b.value), (0x04A10000, 0x04B28000))
        self.assertEqual((lo_b.value, hi_b.value), (lo_s.value, hi_s.value))
        self.stock.harness_maps_get_stats(ms_s)
        self.branch.harness_maps_get_stats(ms_b)
        self.assertGreaterEqual(ms_s[0] + ms_s[1] + ms_s[2], 90)
        self.assertLessEqual(ms_b[0] + ms_b[1] + ms_b[2], 14)

        # Verify tel_find_vu2_base parity + 91 -> 12/13 syscalls
        self.stock.harness_maps_config(maps_46k, len(maps_46k), 0, 0)
        self.branch.harness_maps_config(maps_46k, len(maps_46k), 0, 0)
        vu2_s = self.stock.harness_tel_find_vu2()
        vu2_b = self.branch.harness_tel_find_vu2()
        self.assertEqual(vu2_b, 0x05100000)
        self.assertEqual(vu2_b, vu2_s)
        self.branch.harness_maps_get_stats(ms_b)
        self.assertLessEqual(ms_b[0] + ms_b[1] + ms_b[2], 14)

        # 2. Exact 4096 B chunk-boundary straddling at EVERY byte position inside target lines!
        libmpr_line = b"04a10000-04b28000 r-xp 00000000 b3:02 8802       /usr/lib/libmpr.so\n"
        vu2_line = b"05100000-0589a000 r-xp 00000000 b3:02 8801       /usr/lib/viewUnified2.so\n"
        filler_line = b"01000000-01010000 r-xp 00000000 b3:02 1001       /usr/lib/libFiller00.so\n"  # 73 B
        base_pad = filler_line * (4096 // len(filler_line))  # 4088 B

        for split_pos in range(len(libmpr_line) + 2):
            need_before = 4096 - split_pos
            prefix = base_pad[:need_before - 1] + b"\n" if need_before >= 1 else b""
            blob = prefix + libmpr_line + vu2_line
            self.branch.harness_maps_config(blob, len(blob), 0, 0)
            self.assertEqual(
                self.branch.harness_ogt_find(ctypes.byref(lo_b), ctypes.byref(hi_b)),
                1,
                f"Failed straddling 4096 B boundary at split_pos={split_pos}",
            )
            self.assertEqual((lo_b.value, hi_b.value), (0x04A10000, 0x04B28000))
            self.branch.harness_maps_config(blob, len(blob), 0, 0)
            self.assertEqual(self.branch.harness_tel_find_vu2(), 0x05100000)

        # 3. Short reads (1 B, 7 B, 63 B, 513 B) + injected -EINTR (-4 every 3rd read) + >320 B long path + no final \n
        long_dir = b"/very_long_dir" * 24
        tricky_maps = (
            b"01000000-01010000 r-xp 00000000 b3:02 1 /lib/ld.so\n"
            + b"05100000-0589a000 r-xp 00000000 b3:02 2 " + long_dir + b"/viewUnified2.so\n"
            + b"04a10000-04b28000 r-xp 00000000 b3:02 3 " + long_dir + b"/libmpr.so"  # no trailing \n!
        )
        for chunk_sz in (1, 7, 63, 513, 4096):
            self.branch.harness_maps_config(tricky_maps, len(tricky_maps), chunk_sz, 3)
            self.assertEqual(
                self.branch.harness_ogt_find(ctypes.byref(lo_b), ctypes.byref(hi_b)),
                1,
                f"Failed short-read/{chunk_sz}B + EINTR on ogt_find_libmpr",
            )
            self.assertEqual((lo_b.value, hi_b.value), (0x04A10000, 0x04B28000))

            self.branch.harness_maps_config(tricky_maps, len(tricky_maps), chunk_sz, 3)
            self.assertEqual(
                self.branch.harness_tel_find_vu2(),
                0x05100000,
                f"Failed short-read/{chunk_sz}B + EINTR on tel_find_vu2_base",
            )

        # 4. cine_ogtag_install 2000 ms negative backoff when libmpr.so is not yet loaded
        self.assertEqual(self.branch.harness_boot(5000), 0)
        maps_no_mpr = _build_46kb_maps_text(include_libmpr=False, include_vu2=True)
        self.branch.harness_maps_config(maps_no_mpr, len(maps_no_mpr), 0, 0)
        self.assertEqual(self.branch.harness_ogtag_install(5000), 0)
        self.branch.harness_maps_get_stats(ms_b)
        self.assertEqual(ms_b[0], 1)

        # 20 calls across t=5000..6999 must hit 2000 ms backoff (0 additional /proc/self/maps opens!)
        for dt in range(0, 2000, 100):
            self.assertEqual(self.branch.harness_ogtag_install(5000 + dt), 0)
        self.branch.harness_maps_get_stats(ms_b)
        self.assertEqual(ms_b[0], 1)

        # At t=7000 (+2000 ms), backoff expires and retries /proc/self/maps once
        self.assertEqual(self.branch.harness_ogtag_install(7000), 0)
        self.branch.harness_maps_get_stats(ms_b)
        self.assertEqual(ms_b[0], 2)

    # -------------------------------------------------------------------------
    # 6. 100 Hz Tick Pre-Gating, MINI HUD Bkup_Read Skip & 1 Hz dirty Gating
    # -------------------------------------------------------------------------
    def test_100hz_tick_pregating_minihud_bkup_skip_and_1hz_dirty_gate(self) -> None:
        self.assertEqual(self.stock.harness_boot(1000), 0)
        self.assertEqual(self.branch.harness_boot(1000), 0)

        clk_s, bkup_s, dirty_s = ctypes.c_uint64(0), ctypes.c_uint64(0), ctypes.c_uint32(0)
        clk_b, bkup_b, dirty_b = ctypes.c_uint64(0), ctypes.c_uint64(0), ctypes.c_uint32(0)

        # 10 seconds at 100 Hz (1,000 ticks) in MINI HUD + False Color + Auto 2-Shot
        self.stock.harness_run_100hz_ticks(1000, 1000, 2, 1, 1)
        self.branch.harness_run_100hz_ticks(1000, 1000, 2, 1, 1)
        self.stock.harness_get_tick_counters(ctypes.byref(clk_s), ctypes.byref(bkup_s), ctypes.byref(dirty_s))
        self.branch.harness_get_tick_counters(ctypes.byref(clk_b), ctypes.byref(bkup_b), ctypes.byref(dirty_b))

        # Stock does ~4 clock_gettime calls per 10ms tick (~4,000) + 4 Bkup_Read calls per 220ms tick (~180)
        self.assertGreaterEqual(clk_s.value, 3900)
        self.assertGreaterEqual(bkup_s.value, 160)
        # Branch pre-gates dbl/tel/fc using cine_tick's already-fetched `now` (~1,110 calls) and 0 Bkup_Read in MINI HUD!
        self.assertLessEqual(clk_b.value, 1150)
        self.assertEqual(bkup_b.value, 0)

        # 1 Hz tel_rec_sec tick dirty gating:
        #   - TALLY only (rec_tally == 3) and REC Auto Lock only (rec_tally == 0, rec_lock == 3): dirty stays 0!
        #   - MINI HUD (rec_tally == 2) and BIG 6 (active_view == 5): dirty becomes 1!
        self.assertEqual(self.stock.harness_test_1hz_rec_dirty(0, 3, 0), 1)
        self.assertEqual(self.branch.harness_test_1hz_rec_dirty(0, 3, 0), 0)
        self.assertEqual(self.stock.harness_test_1hz_rec_dirty(0, 0, 3), 1)
        self.assertEqual(self.branch.harness_test_1hz_rec_dirty(0, 0, 3), 0)
        self.assertEqual(self.branch.harness_test_1hz_rec_dirty(0, 2, 0), 1)
        self.assertEqual(self.branch.harness_test_1hz_rec_dirty(5, 0, 0), 1)

    # -------------------------------------------------------------------------
    # 7. Two-Gear FAT32 & exFAT Cluttered Multi-Cluster Directory Scans & OOM
    # -------------------------------------------------------------------------
    def _run_blk_scan(
        self, lib: ctypes.CDLL, img: bytes, oom_32k: int = 0, max_read: int = 0, fail_lba: int = -1
    ) -> tuple[int, int, list[tuple[str, int, int, int]], tuple[int, ...]]:
        diag = ctypes.c_uint32(0)
        cnt = ctypes.c_int32(0)
        names = (ctypes.c_char * (12 * 32))()
        clus = (ctypes.c_uint32 * 12)()
        sizes = (ctypes.c_uint32 * 12)()
        nofat = (ctypes.c_uint8 * 12)()
        stats = (ctypes.c_uint64 * 9)()
        rc = lib.harness_zsd_scan_blk(
            img, len(img), oom_32k, max_read, fail_lba,
            ctypes.byref(diag), ctypes.byref(cnt),
            names, clus, sizes, nofat, stats,
        )
        raw_names = bytes(names)
        packs: list[tuple[str, int, int, int]] = []
        for i in range(cnt.value):
            nb = raw_names[i * 32 : (i + 1) * 32].split(b"\x00", 1)[0].decode("utf-8")
            packs.append((nb, int(clus[i]), int(sizes[i]), int(nofat[i])))
        return rc, int(diag.value), packs, tuple(int(x) for x in stats)

    def test_two_gear_fat32_and_exfat_cluttered_scans_small_gear1_and_oom_fallback(self) -> None:
        # 1. Small 1-cluster FAT32 directory (<= 8 sectors): must stay in Gear 1 (0 mmap!)
        small_root = (
            _make_fat32_lfn_entries("ZVC", b"ZVC        ", 0x10, 5, 0) + b"\x00" * 32
        )
        small_zvc = (
            _make_fat32_lfn_entries("PackA.bin", b"PACKA   BIN", 0x20, 40, 6512)
            + _make_fat32_lfn_entries("._PackA.bin", b"_PACKA  BIN", 0x20, 41, 4096)
            + b"\x00" * 32
        )
        small_img = _build_fat32_image(spc=8, root_entries=small_root, zvc_clusters=[5], zvc_data=small_zvc)
        rc_s, diag_s, packs_s, _ = self._run_blk_scan(self.stock, small_img)
        rc_b, diag_b, packs_b, st_b = self._run_blk_scan(self.branch, small_img)
        self.assertEqual((rc_b, diag_b, packs_b), (rc_s, diag_s, packs_s))
        self.assertEqual(packs_b, [("PackA.bin", 40, 6512, 0)])
        self.assertEqual(st_b[5], 0)  # 0 mmaps in Gear 1!
        self.assertEqual(st_b[7], 0)  # 0 live bytes

        # 2. Cluttered 256-sector (32-cluster, fragmented + contiguous) FAT32 directory
        fat32_img, exp_f32 = _build_cluttered_fat32_disk(n_sectors=256, spc=8)
        rc_fs, diag_fs, packs_fs, st_fs = self._run_blk_scan(self.stock, fat32_img)
        rc_fb, diag_fb, packs_fb, st_fb = self._run_blk_scan(self.branch, fat32_img)
        self.assertEqual((rc_fb, diag_fb, packs_fb), (rc_fs, diag_fs, packs_fs))
        self.assertEqual([(p[0], p[1], p[2]) for p in packs_fb], exp_f32)
        # Stock seeks + reads every single sector (>250 seeks, >250 reads); branch uses 1 lazy 32KB mmap & <45 seeks!
        self.assertGreater(st_fs[2] + st_fs[3], 500)
        self.assertLess(st_fb[2] + st_fb[3], 90)
        self.assertEqual(st_fb[5], 1)  # 1 lazy 32768 B mmap
        self.assertEqual(st_fb[6], 1)  # 1 munmap
        self.assertEqual(st_fb[7], 0)  # 0 leaked bytes
        self.assertEqual(st_fb[8], 32768)

        # 3. OOM fallback on 256-sector FAT32 directory + short-read simulation (max_read = 1500 B)
        rc_oom, diag_oom, packs_oom, st_oom = self._run_blk_scan(
            self.branch, fat32_img, oom_32k=1, max_read=1500
        )
        self.assertEqual((rc_oom, diag_oom, packs_oom), (rc_fs, diag_fs, packs_fs))
        self.assertEqual(st_oom[5], 0)  # 0 successful mmaps
        self.assertEqual(st_oom[7], 0)  # 0 leaked bytes

        # 4. Cluttered 256-sector exFAT directory (both dir_no_chain=True and dir_no_chain=False)
        for no_chain in (True, False):
            ex_img, exp_ex = _build_cluttered_exfat_disk(n_sectors=256, spc_shift=3, dir_no_chain=no_chain)
            rc_es, diag_es, packs_es, st_es = self._run_blk_scan(self.stock, ex_img)
            rc_eb, diag_eb, packs_eb, st_eb = self._run_blk_scan(self.branch, ex_img)
            self.assertEqual((rc_eb, diag_eb, packs_eb), (rc_es, diag_es, packs_es))
            self.assertEqual(packs_eb, exp_ex)
            self.assertGreater(st_es[2] + st_es[3], 500)
            if no_chain:
                # Contiguous NoFatChain exFAT: MBR(1)+VBR(1)+Root(1)+ZVC_start(1) = only 4 seeks total for 128 KB!!
                self.assertLessEqual(st_eb[2], 5)
                self.assertLessEqual(st_eb[3], 10)
            self.assertEqual(st_eb[5], 1)
            self.assertEqual(st_eb[6], 1)
            self.assertEqual(st_eb[7], 0)


# =============================================================================
# 15-Round Interleaved Benchmark Runner (Median + IQR + Min-Max)
# =============================================================================

def _iqr(vals: list[float]) -> float:
    s = sorted(vals)
    n = len(s)
    q1 = s[n // 4]
    q3 = s[(3 * n) // 4]
    return q3 - q1


def run_interleaved_benchmarks(rounds: int = 15) -> None:
    assert rounds >= 15
    with tempfile.TemporaryDirectory(prefix="abaycine_r8_bench_") as td:
        root = Path(td)
        stock = _stage_and_build_host_lib(root / "stock", is_branch=False)
        branch = _stage_and_build_host_lib(root / "branch", is_branch=True)

        stock.harness_boot(1000)
        branch.harness_boot(1000)
        stock.harness_vph_seed_stock_curve(10)
        branch.harness_vph_seed_stock_curve(10)

        fat32_256_img, _ = _build_cluttered_fat32_disk(n_sectors=256, spc=8)
        exfat_256_img, _ = _build_cluttered_exfat_disk(n_sectors=256, spc_shift=3, dir_no_chain=True)
        maps_46k = _build_46kb_maps_text(include_libmpr=True, include_vu2=True)

        small_root = _make_fat32_lfn_entries("ZVC", b"ZVC        ", 0x10, 5, 0) + b"\x00" * 32
        small_zvc = (
            _make_fat32_lfn_entries("Pack1.bin", b"PACK1   BIN", 0x20, 40, 6512)
            + _make_fat32_lfn_entries("Pack2.bin", b"PACK2   BIN", 0x20, 41, 8640)
            + b"\x00" * 32
        )
        small_1sec_img = _build_fat32_image(spc=1, root_entries=small_root, zvc_clusters=[5], zvc_data=small_zvc)

        # Configure clean initial BIG 6 & MINI HUD states
        for lib in (stock, branch):
            lib.harness_config_big6_state(
                1, 2, 1, 3, 2, 0, b"Fuji Eterna",
                1, 10, 1, 50, 280, 800, 0, 14, 5600,
                85, 11, 3, 14, 1, 4, 6, 10, 11,
            )
            lib.harness_render_big6()

        workloads = [
            (
                "False Color VPH toggle & 4-palette cycle x 4,000",
                lambda: stock.harness_bench_fc_cycle(4000),
                lambda: branch.harness_bench_fc_cycle(4000),
            ),
            (
                "BIG 6 30 fps Audio-VU render x 10,000 frames",
                lambda: stock.harness_bench_big6_vu(10000),
                lambda: branch.harness_bench_big6_vu(10000),
            ),
            (
                "MINI HUD 1 Hz REC MM:SS timer tick x 10,000 frames",
                lambda: stock.harness_bench_mini_hud_1hz(10000),
                lambda: branch.harness_bench_mini_hud_1hz(10000),
            ),
            (
                "Cluttered 256-sec (128 KB) FAT32 raw dir scan x 500",
                lambda: stock.harness_bench_dir_scan(fat32_256_img, len(fat32_256_img), 0, 500),
                lambda: branch.harness_bench_dir_scan(fat32_256_img, len(fat32_256_img), 0, 500),
            ),
            (
                "Cluttered 256-sec (128 KB) exFAT raw dir scan x 500",
                lambda: stock.harness_bench_dir_scan(exfat_256_img, len(exfat_256_img), 0, 500),
                lambda: branch.harness_bench_dir_scan(exfat_256_img, len(exfat_256_img), 0, 500),
            ),
            (
                "46 KB /proc/self/maps dual library scan x 2,000",
                lambda: stock.harness_bench_maps_scan(maps_46k, len(maps_46k), 2000),
                lambda: branch.harness_bench_maps_scan(maps_46k, len(maps_46k), 2000),
            ),
            (
                "Reset All Mods when VENC is stock x 20,000",
                lambda: (stock.harness_venc_config(1, 0), stock.harness_bench_venc_reset_stock(20000)),
                lambda: (branch.harness_venc_config(1, 0), branch.harness_bench_venc_reset_stock(20000)),
            ),
            (
                "[Bad cond] 256-sec FAT32 scan under 32 KB mmap OOM x 500",
                lambda: stock.harness_bench_dir_scan(fat32_256_img, len(fat32_256_img), 1, 500),
                lambda: branch.harness_bench_dir_scan(fat32_256_img, len(fat32_256_img), 1, 500),
            ),
            (
                "[Bad cond] Missing /proc/cine_venc & libmpr.so retry storm x 1,000",
                lambda: stock.harness_bench_missing_backoff_storm(1000),
                lambda: branch.harness_bench_missing_backoff_storm(1000),
            ),
            (
                "[Honest ~1.0x] Tiny 1-sector FAT32 /ZVC dir scan x 5,000",
                lambda: stock.harness_bench_dir_scan(small_1sec_img, len(small_1sec_img), 0, 5000),
                lambda: branch.harness_bench_dir_scan(small_1sec_img, len(small_1sec_img), 0, 5000),
            ),
            (
                "[Honest ~1.0x] Cold 4-view full redraw switch cycle x 2,500",
                lambda: stock.harness_bench_cold_view_switch(2500),
                lambda: branch.harness_bench_cold_view_switch(2500),
            ),
        ]

        print(f"=== MEASURED: Pure Host C CPU + In-RAM Mock ({rounds} interleaved rounds) ===")
        for label, fn_s, fn_b in workloads:
            stock.harness_set_sim_hw_cost(0)
            branch.harness_set_sim_hw_cost(0)
            fn_s()
            fn_b()
            s_ms: list[float] = []
            b_ms: list[float] = []
            for r in range(rounds):
                if (r & 1) == 0:
                    t0 = time.perf_counter()
                    fn_s()
                    s_ms.append((time.perf_counter() - t0) * 1000.0)
                    t0 = time.perf_counter()
                    fn_b()
                    b_ms.append((time.perf_counter() - t0) * 1000.0)
                else:
                    t0 = time.perf_counter()
                    fn_b()
                    b_ms.append((time.perf_counter() - t0) * 1000.0)
                    t0 = time.perf_counter()
                    fn_s()
                    s_ms.append((time.perf_counter() - t0) * 1000.0)

            sm, bm = statistics.median(s_ms), statistics.median(b_ms)
            siqr, biqr = _iqr(s_ms), _iqr(b_ms)
            spd = sm / bm if bm > 0 else 0.0
            print(
                f"- {label}\n"
                f"    before: {sm:7.3f} ms (IQR {siqr:5.3f}, [{min(s_ms):7.3f} - {max(s_ms):7.3f}])\n"
                f"    after : {bm:7.3f} ms (IQR {biqr:5.3f}, [{min(b_ms):7.3f} - {max(b_ms):7.3f}])  => {spd:.2f}x"
            )

        sim_workloads = [
            (
                "[SIMULATED VPH O_SYNC + MMIO] False Color toggle & 4-palette cycle x 2,000",
                lambda: stock.harness_bench_fc_cycle(2000),
                lambda: branch.harness_bench_fc_cycle(2000),
            ),
            (
                "[SIMULATED SD/MMC I/O] Cluttered 256-sec FAT32 raw dir scan x 200",
                lambda: stock.harness_bench_dir_scan(fat32_256_img, len(fat32_256_img), 0, 200),
                lambda: branch.harness_bench_dir_scan(fat32_256_img, len(fat32_256_img), 0, 200),
            ),
            (
                "[SIMULATED SD/MMC I/O] Cluttered 256-sec exFAT raw dir scan x 200",
                lambda: stock.harness_bench_dir_scan(exfat_256_img, len(exfat_256_img), 0, 200),
                lambda: branch.harness_bench_dir_scan(exfat_256_img, len(exfat_256_img), 0, 200),
            ),
            (
                "[SIMULATED procfs seq_file] 46 KB /proc/self/maps dual scan x 1,000",
                lambda: stock.harness_bench_maps_scan(maps_46k, len(maps_46k), 1000),
                lambda: branch.harness_bench_maps_scan(maps_46k, len(maps_46k), 1000),
            ),
            (
                "[SIMULATED procfs VENC] Reset All Mods when VENC is stock x 5,000",
                lambda: (stock.harness_venc_config(1, 0), stock.harness_bench_venc_reset_stock(5000)),
                lambda: (branch.harness_venc_config(1, 0), branch.harness_bench_venc_reset_stock(5000)),
            ),
            (
                "[SIMULATED Bad cond] 256-sec FAT32 scan under 32 KB mmap OOM x 200",
                lambda: stock.harness_bench_dir_scan(fat32_256_img, len(fat32_256_img), 1, 200),
                lambda: branch.harness_bench_dir_scan(fat32_256_img, len(fat32_256_img), 1, 200),
            ),
            (
                "[SIMULATED Bad cond] Missing /proc/cine_venc & libmpr.so retry storm x 1,000",
                lambda: stock.harness_bench_missing_backoff_storm(1000),
                lambda: branch.harness_bench_missing_backoff_storm(1000),
            ),
        ]

        print(f"\n=== SIMULATED: Kernel Syscall / VPH O_SYNC mmap2 / SD-MMC Seek-Read Model ({rounds} interleaved rounds) ===")
        for label, fn_s, fn_b in sim_workloads:
            stock.harness_set_sim_hw_cost(1)
            branch.harness_set_sim_hw_cost(1)
            fn_s()
            fn_b()
            s_ms = []
            b_ms = []
            for r in range(rounds):
                if (r & 1) == 0:
                    t0 = time.perf_counter()
                    fn_s()
                    s_ms.append((time.perf_counter() - t0) * 1000.0)
                    t0 = time.perf_counter()
                    fn_b()
                    b_ms.append((time.perf_counter() - t0) * 1000.0)
                else:
                    t0 = time.perf_counter()
                    fn_b()
                    b_ms.append((time.perf_counter() - t0) * 1000.0)
                    t0 = time.perf_counter()
                    fn_s()
                    s_ms.append((time.perf_counter() - t0) * 1000.0)

            sm, bm = statistics.median(s_ms), statistics.median(b_ms)
            siqr, biqr = _iqr(s_ms), _iqr(b_ms)
            spd = sm / bm if bm > 0 else 0.0
            print(
                f"- {label}\n"
                f"    before: {sm:7.3f} ms (IQR {siqr:5.3f}, [{min(s_ms):7.3f} - {max(s_ms):7.3f}])\n"
                f"    after : {bm:7.3f} ms (IQR {biqr:5.3f}, [{min(b_ms):7.3f} - {max(b_ms):7.3f}])  => {spd:.2f}x"
            )
        stock.harness_set_sim_hw_cost(0)
        branch.harness_set_sim_hw_cost(0)


if __name__ == "__main__":
    if "--bench" in sys.argv:
        sys.argv.remove("--bench")
        run_interleaved_benchmarks(15)
    unittest.main()
