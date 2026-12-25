#!/usr/bin/env python3
"""
Isolated unittest & 21-round interleaved benchmark suite for the 32-byte
slot-targeted incremental Double Exposure Studio OSD diff renderer
(`firmware_src/include/cine_state.h`, `firmware_src/src/cine_double.c`).

Verifies:
  1. `payload/*` prebuilt binaries untouched and ARMv7 Cortex-A5 freestanding
     Thumb-2 PIE cross-compile + ABI/size invariants (`offsetof(status_magic)==0`,
     `sizeof(dbl_ui_cache)==32`, stacked `sizeof(struct cine_app) <= 98,304 B`).
  2. Exact surgical `libObj.so` widget setter call counts in both standalone
     (`DBL_UI_HAS_SHADOW == 0`) and PR-#21 shadow-coherent (`DBL_UI_HAS_SHADOW == 1`)
     builds, including exact `3` setter calls on `41% -> 42%`, `~2.98` avg calls/tick
     across `1%..100%` vs `310` in stock, `1` call on Blend Mode / Opacity cycling,
     `7.5` avg calls on 4-row cursor moves, and `0` setter calls on idempotent
     `CINE_VIEW_DOUBLE` and `CINE_VIEW_DBL_PREV` ticks while preserving
     `FN_LAYER_MOVE_LAST(app->dbl_bmp_layer)` z-order.
  3. Cross-view, `dbl_show_loading_banner` (6-panel / 2-label collision),
     `ui_teardown`/`ui_init`, detached/attached font (`labels[0] + 0x2b4`),
     SWAR post-NUL garbage masking, UTF-8 truncation, and out-of-range guards.
  4. 100% bit-exact GPU widget & bitmap-layer z-order snapshot parity across
     3,200+ randomized frames (`stock == branch_standalone == branch_shadow`).
  5. 21-round alternating interleaved `MEASURED` (host `clang -O2`) and
     `SIMULATED` Sony ILCE-7C Cortex-A5 (`500 MHz` + `0.35 us/call` `libObj.so`)
     benchmarks, including bad-condition full churn and honest `~1.0x` cold
     `DOUBLE <-> DBL_PREV` switches.
"""
from __future__ import annotations

import ctypes
import os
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
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FW_DIR = REPO_ROOT / "firmware_src"
FW_INC_DIR = FW_DIR / "include"
FW_SRC_DIR = FW_DIR / "src"

BASE_COMMIT = "b3fcd71"

FW_C_UNITS = (
    "ui_cine.c",
    "cine_telemetry.c",
    "cine_falsecolor.c",
    "cine_ogtag.c",
    "cine_menu.c",
    "cine_lookpicker.c",
    "cine_double.c",
    "main.c",
)

ARM_RELOC_NAMES = {
    2: "R_ARM_ABS32",
    21: "R_ARM_GLOB_DAT",
    22: "R_ARM_JUMP_SLOT",
    26: "R_ARM_GOT_BREL",
    27: "R_ARM_PLT32",
    38: "R_ARM_TARGET1",
    96: "R_ARM_GOT_PREL",
    107: "R_ARM_GOT_ABS",
}

# Self-contained PR-#21 shadow-diffing ui_cine.h / ui_cine.c so DBL_UI_HAS_SHADOW == 1
# is verified both standalone and on the combined firmware stack.
PR21_SHADOW_UI_CINE_H = r"""
#ifndef UI_CINE_H
#define UI_CINE_H

#include <stdint.h>
#include "a7c_fw203.h"

#define UI_MAX_PANELS   72
#define UI_MAX_LABELS   36
#define UI_PANEL_BYTES  0x200u
#define UI_LABEL_BYTES  0x400u

static const unsigned char CINE_COL_BG_GLASS[4]    = { 16,  18,  22, 232 };
static const unsigned char CINE_COL_BG_DARK[4]     = { 10,  12,  15, 255 };
static const unsigned char CINE_COL_SOLID_BLK[4]   = {  6,   8,  10, 255 };
static const unsigned char CINE_COL_BG_CARD[4]     = { 28,  31,  38, 235 };
static const unsigned char CINE_COL_BG_CARD_HI[4]  = { 44,  49,  60, 245 };
static const unsigned char CINE_COL_BORDER[4]      = { 58,  64,  76, 220 };
static const unsigned char CINE_COL_BORDER_HI[4]   = { 245, 166, 35, 255 };
static const unsigned char CINE_COL_AMBER[4]       = { 245, 166, 35, 255 };
static const unsigned char CINE_COL_AMBER_DIM[4]   = { 115,  78, 18, 220 };
static const unsigned char CINE_COL_TEAL[4]        = { 52,  211, 153, 255 };
static const unsigned char CINE_COL_RED[4]         = { 239,  68,  68, 255 };
static const unsigned char CINE_COL_TEXT_WHITE[4]  = { 245, 247, 250, 255 };
static const unsigned char CINE_COL_TEXT_DIM[4]    = { 156, 163, 175, 255 };
static const unsigned char CINE_COL_TEXT_DARK[4]   = { 18,   20,  24, 255 };
static const unsigned char CINE_COL_GUIDE[4]       = { 255, 255, 255, 145 };
static const unsigned char CINE_COL_TRANSPARENT[4] = { 0,     0,   0,   0 };

struct ui_panel_shadow {
    int16_t x, y, w, h;
    uint8_t fill[4], border[4];
    int8_t  edge_px;
    uint8_t valid;
};

struct ui_label_shadow {
    int16_t  x, y, w, h;
    uint32_t halign;
    uint32_t scale_bits;
    uint8_t  col[4];
    uint8_t  valid;
};

struct ui_ctx {
    void    *system;
    void    *layer;
    uint32_t layer_id;
    int      attached;
    int      layer_visible;
    int      used_panels;
    int      used_labels;
    int      prev_used_panels;
    int      prev_used_labels;
    uint8_t  panels[UI_MAX_PANELS][UI_PANEL_BYTES];
    uint8_t  labels[UI_MAX_LABELS][UI_LABEL_BYTES];
    char     label_cache[UI_MAX_LABELS][56];
    struct ui_panel_shadow panel_cache[UI_MAX_PANELS];
    struct ui_label_shadow label_cache_geom[UI_MAX_LABELS];
};

int  ui_init(struct ui_ctx *ui, void *ws_sys, const char *layer_name);
void ui_teardown(struct ui_ctx *ui);
void ui_set_visible(struct ui_ctx *ui, int visible);
void ui_raise_top(struct ui_ctx *ui);
void ui_begin_frame(struct ui_ctx *ui);
void ui_end_frame(struct ui_ctx *ui);
void ui_rect(struct ui_ctx *ui, int x, int y, int w, int h,
             const unsigned char fill[4], const unsigned char border[4], int edge_px);
void ui_rounded_box(struct ui_ctx *ui, int x, int y, int w, int h,
                    const unsigned char fill[4], const unsigned char border[4]);
void ui_rounded_pill(struct ui_ctx *ui, int x, int y, int w, int h,
                     const unsigned char fill[4]);
void ui_slider(struct ui_ctx *ui, int x, int y, int w, int h,
               int val, int min_v, int max_v, int bipolar, int active);
void ui_text(struct ui_ctx *ui, int x, int y, int w, int h,
             const char *txt, const unsigned char col[4],
             uint32_t halign, float scale);

static inline int ui_in_rect(int px, int py, int x, int y, int w, int h) {
    return (px >= x && px < (x + w) && py >= y && py < (y + h));
}

#endif
"""

PR21_SHADOW_UI_CINE_C = r"""
#include "ui_cine.h"

static void destroy_layer_if_present(void *sys, uint32_t id) {
    if (!sys || !id) return;
    if (((create_layer_fn)FN_WS_GET_LAYER)(sys, (const uint32_t *)&id)) {
        ((create_layer_fn)FN_WS_DESTROY_LAYER)(sys, (const uint32_t *)&id);
    }
}

static void init_one_panel(void *buf, uint32_t layer_id) {
    cine_memset(buf, 0, UI_PANEL_BYTES);
    ((ctor_fn)FN_PANEL_CTOR)(buf);
    ((layer_id_fn)FN_WIDGET_SET_LAYER)(buf, &layer_id);
    const float off[2] = { -1000.0f, -1000.0f };
    ((vec2_fn)FN_WIDGET_SET_POS)(buf, off);
    ((size_fn)FN_PANEL_SET_SIZE)(buf, 0.0f, 0.0f);
}

static int init_one_label(void *buf, uint32_t layer_id) {
    cine_memset(buf, 0, UI_LABEL_BYTES);
    ((ctor_fn)FN_LABEL_CTOR)(buf);
    uint32_t attrs[6] = {
        FONT_SONY_CJK, 0x0207a00fu, 0x0207a000u, HALIGN_LEFT, 0x02076002u, 0xffffffffu
    };
    cine_memcpy((uint8_t *)buf + 0x2b4u, attrs, sizeof(attrs));
    ((u32_fn)FN_LABEL_SET_FONT)(buf, FONT_SONY_CJK);
    if (!*(void *const *)((const uint8_t *)buf + 0x1f4u)) {
        attrs[0] = FONT_SONY_ENGLISH;
        cine_memcpy((uint8_t *)buf + 0x2b4u, attrs, sizeof(attrs));
        ((u32_fn)FN_LABEL_SET_FONT)(buf, FONT_SONY_ENGLISH);
    }
    ((u32_fn)FN_LABEL_SET_HALIGN)(buf, HALIGN_LEFT);
    ((u32_fn)FN_LABEL_SET_VALIGN)(buf, 1u);
    if (!*(void *const *)((const uint8_t *)buf + 0x1f4u)) return -1;
    ((layer_id_fn)FN_WIDGET_SET_LAYER)(buf, &layer_id);
    const float off[2] = { -1000.0f, -1000.0f };
    ((vec2_fn)FN_WIDGET_SET_POS)(buf, off);
    ((text_fn)FN_LABEL_SET_TEXT)(buf, "");
    return 0;
}

int ui_init(struct ui_ctx *ui, void *ws_sys, const char *layer_name) {
    if (ui->attached) return 0;
    ui->system = ws_sys;
    ui->layer_id = ((id_fn)FN_ID_GEN)(layer_name);
    destroy_layer_if_present(ws_sys, ui->layer_id);
    ui->layer = ((create_layer_fn)FN_WS_CREATE_LAYER)(ws_sys, (const uint32_t *)&ui->layer_id);
    if (!ui->layer) return -3;
    ((bool_fn)FN_LAYER_SET_ACTIVE)(ui->layer, 0);
    ((bool_fn)FN_LAYER_SET_CLEAR)(ui->layer, 0);

    cine_memset(ui->panel_cache, 0, sizeof(ui->panel_cache));
    cine_memset(ui->label_cache_geom, 0, sizeof(ui->label_cache_geom));
    ui->prev_used_panels = 0;
    ui->prev_used_labels = 0;

    for (int i = 0; i < UI_MAX_PANELS; i++) {
        init_one_panel(ui->panels[i], ui->layer_id);
    }
    for (int i = 0; i < UI_MAX_LABELS; i++) {
        ui->label_cache[i][0] = '\0';
        if (init_one_label(ui->labels[i], ui->layer_id) != 0) return -4;
    }
    ui->attached = 1;
    ui->layer_visible = 0;
    ui->used_panels = 0;
    ui->used_labels = 0;
    return 0;
}

void ui_teardown(struct ui_ctx *ui) {
    if (!ui->attached) return;
    if (ui->layer) ((bool_fn)FN_LAYER_SET_ACTIVE)(ui->layer, 0);
    for (int i = UI_MAX_LABELS - 1; i >= 0; i--) {
        ((unary_fn)FN_LABEL_DTOR)(ui->labels[i]);
        ui->label_cache[i][0] = '\0';
    }
    for (int i = UI_MAX_PANELS - 1; i >= 0; i--) {
        ((unary_fn)FN_PANEL_DTOR)(ui->panels[i]);
    }
    destroy_layer_if_present(ui->system, ui->layer_id);
    cine_memset(ui->panel_cache, 0, sizeof(ui->panel_cache));
    cine_memset(ui->label_cache_geom, 0, sizeof(ui->label_cache_geom));
    ui->attached = 0;
    ui->layer = 0;
    ui->layer_visible = 0;
    ui->used_panels = 0;
    ui->used_labels = 0;
    ui->prev_used_panels = 0;
    ui->prev_used_labels = 0;
}

void ui_set_visible(struct ui_ctx *ui, int visible) {
    if (!ui->attached || !ui->layer) return;
    int v = visible ? 1 : 0;
    if (v) ((unary_fn)FN_LAYER_MOVE_LAST)(ui->layer);
    ((bool_fn)FN_LAYER_SET_ACTIVE)(ui->layer, v);
    ui->layer_visible = v;
}

void ui_raise_top(struct ui_ctx *ui) {
    if (!ui->attached || !ui->layer || !ui->layer_visible) return;
    ((unary_fn)FN_LAYER_MOVE_LAST)(ui->layer);
    ((bool_fn)FN_LAYER_SET_ACTIVE)(ui->layer, 1);
}

void ui_begin_frame(struct ui_ctx *ui) {
    ui->used_panels = 0;
    ui->used_labels = 0;
}

void ui_end_frame(struct ui_ctx *ui) {
    const float off[2] = { -1000.0f, -1000.0f };
    for (int i = ui->used_panels; i < ui->prev_used_panels; i++) {
        void *p = ui->panels[i];
        ((vec2_fn)FN_WIDGET_SET_POS)(p, off);
        ((size_fn)FN_PANEL_SET_SIZE)(p, 0.0f, 0.0f);
        ui->panel_cache[i].valid = 0u;
    }
    for (int i = ui->used_labels; i < ui->prev_used_labels; i++) {
        void *l = ui->labels[i];
        ((vec2_fn)FN_WIDGET_SET_POS)(l, off);
        if (ui->label_cache[i][0] != '\0') {
            ui->label_cache[i][0] = '\0';
            ((text_fn)FN_LABEL_SET_TEXT)(l, "");
        }
        ui->label_cache_geom[i].valid = 0u;
    }
    ui->prev_used_panels = ui->used_panels;
    ui->prev_used_labels = ui->used_labels;
}

static inline int rgba4_eq(const uint8_t a[4], const unsigned char b[4]) {
    return a[0] == b[0] && a[1] == b[1] && a[2] == b[2] && a[3] == b[3];
}

static inline void rgba4_copy(uint8_t dst[4], const unsigned char src[4]) {
    dst[0] = src[0];
    dst[1] = src[1];
    dst[2] = src[2];
    dst[3] = src[3];
}

void ui_rect(struct ui_ctx *ui, int x, int y, int w, int h,
             const unsigned char fill[4], const unsigned char border[4], int edge_px) {
    if (ui->used_panels >= UI_MAX_PANELS || w <= 0 || h <= 0) return;
    int idx = ui->used_panels++;
    void *p = ui->panels[idx];
    struct ui_panel_shadow *sh = &ui->panel_cache[idx];
    const unsigned char *eff_fill = fill ? fill : CINE_COL_TRANSPARENT;
    int has_edge = (border != 0 && edge_px > 0);
    int eff_edge = has_edge ? edge_px : 0;
    const unsigned char *eff_border = has_edge ? border : CINE_COL_TRANSPARENT;

    if (sh->valid &&
        sh->x == x && sh->y == y &&
        sh->w == w && sh->h == h &&
        sh->edge_px == eff_edge &&
        rgba4_eq(sh->fill, eff_fill) &&
        (!has_edge || rgba4_eq(sh->border, eff_border))) {
        return;
    }

    int fits = ((int)(int16_t)x == x && (int)(int16_t)y == y &&
                (int)(int16_t)w == w && (int)(int16_t)h == h &&
                (int)(int8_t)eff_edge == eff_edge);
    int valid = sh->valid && fits;

    if (!valid || sh->x != (int16_t)x || sh->y != (int16_t)y) {
        const float pos[2] = { (float)x, (float)y };
        ((vec2_fn)FN_WIDGET_SET_POS)(p, pos);
    }
    if (!valid || sh->w != (int16_t)w || sh->h != (int16_t)h) {
        ((size_fn)FN_PANEL_SET_SIZE)(p, (float)w, (float)h);
    }
    if (!valid || !rgba4_eq(sh->fill, eff_fill)) {
        ((color_fn)FN_PANEL_SET_COLOR)(p, eff_fill);
    }
    if (!valid || sh->edge_px != (int8_t)eff_edge) {
        ((size_fn)FN_PANEL_SET_ESIZE)(p, (float)eff_edge, (float)eff_edge);
    }
    if (!valid || !rgba4_eq(sh->border, eff_border)) {
        ((color_fn)FN_PANEL_SET_ECOLOR)(p, eff_border);
    }

    if (fits) {
        sh->x = (int16_t)x;
        sh->y = (int16_t)y;
        sh->w = (int16_t)w;
        sh->h = (int16_t)h;
        rgba4_copy(sh->fill, eff_fill);
        rgba4_copy(sh->border, eff_border);
        sh->edge_px = (int8_t)eff_edge;
        sh->valid = 1u;
    } else {
        sh->valid = 0u;
    }
}

void ui_rounded_box(struct ui_ctx *ui, int x, int y, int w, int h,
                    const unsigned char fill[4], const unsigned char border[4]) {
    if (w < 10 || h < 10) {
        ui_rect(ui, x, y, w, h, fill, border, border ? 1 : 0);
        return;
    }
    if (border) {
        ui_rect(ui, x + 3, y,     w - 6, h,     border, 0, 0);
        ui_rect(ui, x,     y + 3, w,     h - 6, border, 0, 0);
        ui_rect(ui, x + 1, y + 1, w - 2, h - 2, border, 0, 0);
    }
    ui_rect(ui, x + 3, y + 1, w - 6, h - 2, fill, 0, 0);
    ui_rect(ui, x + 1, y + 3, w - 2, h - 6, fill, 0, 0);
    ui_rect(ui, x + 2, y + 2, w - 4, h - 4, fill, 0, 0);
}

void ui_rounded_pill(struct ui_ctx *ui, int x, int y, int w, int h,
                     const unsigned char fill[4]) {
    if (w < 6 || h < 6) {
        ui_rect(ui, x, y, w, h, fill, 0, 0);
        return;
    }
    ui_rect(ui, x + 2, y,     w - 4, h,     fill, 0, 0);
    ui_rect(ui, x,     y + 2, w,     h - 4, fill, 0, 0);
}

void ui_slider(struct ui_ctx *ui, int x, int y, int w, int h,
               int val, int min_v, int max_v, int bipolar, int active) {
    ui_rounded_pill(ui, x, y, w, h, CINE_COL_BG_DARK);
    if (max_v <= min_v) return;
    val = cine_clamp(val, min_v, max_v);
    const unsigned char *col = active ? CINE_COL_AMBER : CINE_COL_AMBER_DIM;
    if (bipolar) {
        int mid = x + w / 2;
        ui_rect(ui, mid, y - 2, 2, h + 4, CINE_COL_BORDER, 0, 0);
        int span = (max_v - min_v) / 2;
        if (span <= 0) span = 1;
        int px = (val * (w / 2)) / span;
        if (px > 0) {
            ui_rect(ui, mid, y + 1, px, h - 2, col, 0, 0);
        } else if (px < 0) {
            ui_rect(ui, mid + px, y + 1, -px, h - 2, col, 0, 0);
        }
    } else {
        int fw = ((val - min_v) * w) / (max_v - min_v);
        if (fw > 2) {
            ui_rounded_pill(ui, x, y, fw, h, col);
        }
    }
}

static int str_eq(const char *a, const char *b) {
    while (*a && *b) {
        if (*a != *b) return 0;
        a++;
        b++;
    }
    return *a == *b;
}

void ui_text(struct ui_ctx *ui, int x, int y, int w, int h,
             const char *txt, const unsigned char col[4],
             uint32_t halign, float scale) {
    if (ui->used_labels >= UI_MAX_LABELS) return;
    int idx = ui->used_labels++;
    void *l = ui->labels[idx];
    struct ui_label_shadow *sh = &ui->label_cache_geom[idx];
    const unsigned char *eff_col = col ? col : CINE_COL_TEXT_WHITE;
    union {
        float    f;
        uint32_t u;
    } sb;
    sb.f = scale;
    uint32_t scale_bits = sb.u;
    if (!(sh->valid &&
          sh->x == x && sh->y == y &&
          sh->w == w && sh->h == h &&
          sh->halign == halign &&
          sh->scale_bits == scale_bits &&
          rgba4_eq(sh->col, eff_col))) {
        int fits = ((int)(int16_t)x == x && (int)(int16_t)y == y &&
                    (int)(int16_t)w == w && (int)(int16_t)h == h);
        int valid = sh->valid && fits;

        if (!valid || sh->x != (int16_t)x || sh->y != (int16_t)y) {
            const float pos[2] = { (float)x, (float)y };
            ((vec2_fn)FN_WIDGET_SET_POS)(l, pos);
        }
        if (!valid || sh->w != (int16_t)w || sh->h != (int16_t)h || sh->scale_bits != scale_bits) {
            float inv = (scale > 0.1f) ? (1.0f / scale) : 1.0f;
            ((size_fn)FN_LABEL_SET_SIZE)(l, (float)w * inv, (float)h * inv);
        }
        if (!valid || sh->halign != halign) {
            ((u32_fn)FN_LABEL_SET_HALIGN)(l, halign);
        }
        if (!valid || !rgba4_eq(sh->col, eff_col)) {
            ((color_fn)FN_WIDGET_SET_COLOR)(l, eff_col);
        }
        if (!valid || sh->scale_bits != scale_bits) {
            const float sc[2] = { scale, scale };
            ((vec2_fn)FN_WIDGET_SET_SCALE)(l, sc);
        }

        if (fits) {
            sh->x = (int16_t)x;
            sh->y = (int16_t)y;
            sh->w = (int16_t)w;
            sh->h = (int16_t)h;
            sh->halign = halign;
            sh->scale_bits = scale_bits;
            rgba4_copy(sh->col, eff_col);
            sh->valid = 1u;
        } else {
            sh->valid = 0u;
        }
    }

    if (!txt) txt = "";
    if (!str_eq(ui->label_cache[idx], txt)) {
        cine_utf8_copy(ui->label_cache[idx], 0, 56, txt, 55);
        ((text_fn)FN_LABEL_SET_TEXT)(l, ui->label_cache[idx]);
    }
}
"""


def _shared_ext() -> str:
    if sys.platform == "darwin":
        return ".dylib"
    if sys.platform.startswith("win"):
        return ".dll"
    return ".so"


def _find_host_cc() -> str:
    for cand in ("clang", "cc", "gcc"):
        found = shutil.which(cand)
        if found:
            return found
    raise RuntimeError("No host C compiler found (clang/cc/gcc)")


def _git_show_base(rel_path: str) -> str:
    for rev in (BASE_COMMIT, "main"):
        res = subprocess.run(
            ["git", "show", f"{rev}:{rel_path}"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and res.stdout:
            return res.stdout
    raise RuntimeError(f"git show {BASE_COMMIT}:{rel_path} failed")


def _find_matching_brace(text: str, open_idx: int) -> int:
    depth = 0
    for idx in range(open_idx, len(text)):
        ch = text[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return idx
    raise RuntimeError("Unmatched brace in C source")


def _parse_elf32_relocs_and_undef_syms(
    blob: bytes,
) -> tuple[list[tuple[str, int, str]], list[str]]:
    if blob[:4] != b"\x7fELF" or blob[4] != 1 or blob[5] != 1:
        raise RuntimeError("Expected 32-bit little-endian ARM ELF relocatable object")
    e_shoff, _, _, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<I4xHHHHH", blob, 32)
    sections = [
        struct.unpack_from("<10I", blob, e_shoff + idx * e_shentsize)
        for idx in range(e_shnum)
    ]
    shstr_off, shstr_sz = sections[e_shstrndx][4], sections[e_shstrndx][5]
    shstr = blob[shstr_off : shstr_off + shstr_sz]

    def _cstr(buf: bytes, off: int) -> str:
        end = buf.find(b"\x00", off)
        return buf[off : (len(buf) if end < 0 else end)].decode("utf-8", "replace")

    undef_syms: list[str] = []
    for sh in sections:
        _, sh_type, _, _, sh_offset, sh_size, sh_link, _, _, sh_entsize = sh
        if sh_type == 2 and sh_entsize >= 16:  # SHT_SYMTAB
            str_off, str_sz = sections[sh_link][4], sections[sh_link][5]
            strtab = blob[str_off : str_off + str_sz]
            for pos in range(sh_offset, sh_offset + sh_size, sh_entsize):
                st_name, _, _, st_info, _, st_shndx = struct.unpack_from("<IIIBBH", blob, pos)
                bind = st_info >> 4
                if st_shndx == 0 and st_name != 0 and bind in (1, 2):
                    undef_syms.append(_cstr(strtab, st_name))

    relocs: list[tuple[str, int, str]] = []
    for sh in sections:
        sh_name, sh_type, _, _, sh_offset, sh_size, _, _, _, sh_entsize = sh
        sec_name = _cstr(shstr, sh_name)
        if sh_type in (4, 9) and sh_entsize >= 8:
            for pos in range(sh_offset, sh_offset + sh_size, sh_entsize):
                r_offset, r_info = struct.unpack_from("<II", blob, pos)
                r_type = r_info & 0xFF
                relocs.append((sec_name, r_offset, ARM_RELOC_NAMES.get(r_type, f"R_ARM_{r_type}")))
    return relocs, undef_syms


def _adapt_a7c_fw203_for_host(src: str) -> str:
    def _repl_fn(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in ("FN_EVMGR_SLOT", "FN_VIEW_MGR_SLOT"):
            return m.group(0)
        return (
            f"#ifndef HOST_DEFINING_MOCKS\nextern void mock_{name}(void);\n#endif\n"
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
        raise RuntimeError("Unexpected syscall wrappers in a7c_fw203.h")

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
int mock_zsd_fsys_resolve(struct zvc_fsys_api *api);

static long zsd_sc1(long n, long a) { return mock_zsd_sc(n, a, 0, 0, 0, 0); }
static long zsd_sc3(long n, long a, long b, long c) { return mock_zsd_sc(n, a, b, c, 0, 0); }
static long zsd_sc5(long n, long a, long b, long c, long d, long e) {
    return mock_zsd_sc(n, a, b, c, d, e);
}
static void *zsd_mmap_anon(uint32_t bytes) { return mock_zsd_mmap_anon(bytes); }
static void zsd_munmap_anon(void *ptr, uint32_t bytes) { mock_zsd_munmap_anon(ptr, bytes); }

"""
    out = src[:i0] + host_zsd + src[i1:]
    res_i0 = out.find("static int zsd_fsys_resolve(struct zvc_fsys_api *api) {")
    if res_i0 < 0:
        raise RuntimeError("Failed to locate zsd_fsys_resolve in zvc_sd.h")
    brace_end = _find_matching_brace(out, out.index("{", res_i0))
    mock_res = """static int zsd_fsys_resolve(struct zvc_fsys_api *api) {
    if (api->base && api->open && api->read && api->close &&
        api->find_first && api->find_next && api->get_mounts) {
        return 0;
    }
    return mock_zsd_fsys_resolve(api);
}"""
    return out[:res_i0] + mock_res + out[brace_end + 1 :]


def _adapt_dbl_fsys_for_host(src: str) -> str:
    fn_i0 = src.find("static int dbl_fsys_init(struct dbl_fsys *fs) {")
    if fn_i0 < 0:
        raise RuntimeError("Failed to locate dbl_fsys_init in dbl_fsys.h")
    brace_end = _find_matching_brace(src, src.index("{", fn_i0))
    repl = """static int dbl_fsys_init(struct dbl_fsys *fs) {
    if (fs->ready) return 0;
    if (zsd_fsys_resolve(&fs->base) != 0) return -1;
    extern int mock_fsys_write(int handle, const void *buf, int32_t len);
    extern int mock_fsys_mkdir(const char *path);
    fs->lib_base = fs->base.base;
    fs->write = mock_fsys_write;
    fs->mkdir = mock_fsys_mkdir;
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
    return pat.sub(
        f"extern long mock_sc6(long n, long a, long b, long c, long d, long e, long f);\n"
        f"static inline long {fn_name}(long n, long a, long b, long c, long d, long e, long f) {{\n"
        f"    return mock_sc6(n, a, b, c, d, e, f);\n"
        f"}}",
        src,
        count=1,
    )


C_OSD_HARNESS = r"""
#define HOST_DEFINING_MOCKS 1
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

/* Keep every mocked libObj.so entry point across a non-inlined boundary,
 * matching SMOD v2 -> libObj.so calls on ILCE-7C FW 2.03. */
#pragma clang attribute push(__attribute__((noinline)), apply_to = function)

volatile uint32_t g_mock_playback_state = 0u;
static uint32_t   g_mock_now_ms = 1000u;
static uint32_t   g_mock_tid = 0x1234u;

static uintptr_t  g_fake_vtable[44];
static uint64_t   g_fake_ws_sys[8];
static uint64_t   g_fake_infra[8];
static uint64_t   g_fake_ui_layer[8];
static uint64_t   g_fake_bmp_layer[8];
static uint64_t   g_fake_tick_layer[8];

struct mock_panel_state {
    float    pos_x, pos_y;
    float    size_w, size_h;
    float    esize_w, esize_h;
    uint8_t  fill[4];
    uint8_t  ecolor[4];
    uint32_t layer_id;
    uint8_t  ctor_ok;
    uint8_t  dtor_count;
    uint8_t  pad[2];
};

struct mock_label_state {
    float    pos_x, pos_y;
    float    size_w, size_h;
    float    scale_x, scale_y;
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
    int32_t  ui_layer_active;
    int32_t  ui_layer_clear;
    int32_t  bmp_layer_active;
    int32_t  bmp_layer_clear;
    uint32_t ui_layer_move_last;
    uint32_t bmp_layer_move_last;
    uint32_t ui_layer_created;
    uint8_t  z_order[4]; /* bottom->top active stack of {1=UI, 2=BMP} */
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
    uint64_t layer_ops;
};

static struct mock_gpu_snapshot g_gpu;
static struct mock_ui_counters g_cnt;

uint8_t __smod_bss[98304] __attribute__((aligned(16)));

uint32_t cine_orig_event_push(void *mgr, void *ev, int notify) {
    (void)mgr; (void)ev; (void)notify;
    return 1u;
}

#include "cine_state.h"

static int panel_idx_of(const void *p) {
    const uint8_t *base = &CINE_APP->ui.panels[0][0];
    const uint8_t * end = base + sizeof(CINE_APP->ui.panels);
    const uint8_t *  up = (const uint8_t *)p;
    if (up < base || up >= end) return -1;
    size_t off = (size_t)(up - base);
    if ((off % UI_PANEL_BYTES) != 0u) return -1;
    return (int)(off / UI_PANEL_BYTES);
}

static int label_idx_of(const void *l) {
    const uint8_t *base = &CINE_APP->ui.labels[0][0];
    const uint8_t * end = base + sizeof(CINE_APP->ui.labels);
    const uint8_t *  ul = (const uint8_t *)l;
    if (ul < base || ul >= end) return -1;
    size_t off = (size_t)(ul - base);
    if ((off % UI_LABEL_BYTES) != 0u) return -1;
    return (int)(off / UI_LABEL_BYTES);
}

static void z_push_top(uint8_t tag) {
    uint8_t next[4] = { 0u, 0u, 0u, 0u };
    int n = 0;
    for (int i = 0; i < 4; i++) {
        if (g_gpu.z_order[i] != 0u && g_gpu.z_order[i] != tag && n < 3) {
            next[n++] = g_gpu.z_order[i];
        }
    }
    next[n] = tag;
    memcpy(g_gpu.z_order, next, 4);
}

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
    if (pidx >= 0 && pos) {
        g_cnt.widget_set_pos++;
        g_gpu.panels[pidx].pos_x = pos[0];
        g_gpu.panels[pidx].pos_y = pos[1];
        return;
    }
    int lidx = label_idx_of(w);
    if (lidx >= 0 && pos) {
        g_cnt.widget_set_pos++;
        g_gpu.labels[lidx].pos_x = pos[0];
        g_gpu.labels[lidx].pos_y = pos[1];
    }
}

void mock_FN_PANEL_SET_SIZE(void *p, float w, float h) {
    int pidx = panel_idx_of(p);
    if (pidx >= 0) {
        g_cnt.panel_set_size++;
        g_gpu.panels[pidx].size_w = w;
        g_gpu.panels[pidx].size_h = h;
    }
}

void mock_FN_PANEL_SET_COLOR(void *p, const unsigned char *c) {
    int pidx = panel_idx_of(p);
    if (pidx >= 0 && c) {
        g_cnt.panel_set_color++;
        memcpy(g_gpu.panels[pidx].fill, c, 4);
    }
}

void mock_FN_PANEL_SET_ESIZE(void *p, float ew, float eh) {
    int pidx = panel_idx_of(p);
    if (pidx >= 0) {
        g_cnt.panel_set_esize++;
        g_gpu.panels[pidx].esize_w = ew;
        g_gpu.panels[pidx].esize_h = eh;
    }
}

void mock_FN_PANEL_SET_ECOLOR(void *p, const unsigned char *c) {
    int pidx = panel_idx_of(p);
    if (pidx >= 0 && c) {
        g_cnt.panel_set_ecolor++;
        memcpy(g_gpu.panels[pidx].ecolor, c, 4);
    }
}

void mock_FN_LABEL_SET_SIZE(void *l, float w, float h) {
    int lidx = label_idx_of(l);
    if (lidx >= 0) {
        g_cnt.label_set_size++;
        g_gpu.labels[lidx].size_w = w;
        g_gpu.labels[lidx].size_h = h;
    }
}

void mock_FN_LABEL_SET_HALIGN(void *l, uint32_t ha) {
    int lidx = label_idx_of(l);
    if (lidx >= 0) {
        g_cnt.label_set_halign++;
        g_gpu.labels[lidx].halign = ha;
    }
}

void mock_FN_LABEL_SET_VALIGN(void *l, uint32_t va) {
    int lidx = label_idx_of(l);
    if (lidx >= 0) g_gpu.labels[lidx].valign = va;
}

void mock_FN_LABEL_SET_FONT(void *l, uint32_t font) {
    *(void **)((uint8_t *)l + 0x1f4u) = (void *)(uintptr_t)0x1u;
    int lidx = label_idx_of(l);
    if (lidx >= 0) g_gpu.labels[lidx].font = font;
}

void mock_FN_WIDGET_SET_COLOR(void *l, const unsigned char *c) {
    int lidx = label_idx_of(l);
    if (lidx >= 0 && c) {
        g_cnt.widget_set_color++;
        memcpy(g_gpu.labels[lidx].col, c, 4);
    }
}

void mock_FN_WIDGET_SET_SCALE(void *l, const float *sc) {
    int lidx = label_idx_of(l);
    if (lidx >= 0 && sc) {
        g_cnt.widget_set_scale++;
        g_gpu.labels[lidx].scale_x = sc[0];
        g_gpu.labels[lidx].scale_y = sc[1];
    }
}

void mock_FN_LABEL_SET_TEXT(void *l, const char *txt) {
    int lidx = label_idx_of(l);
    if (lidx >= 0) {
        g_cnt.label_set_text++;
        memset(g_gpu.labels[lidx].text, 0, sizeof(g_gpu.labels[lidx].text));
        if (txt) strncpy(g_gpu.labels[lidx].text, txt, sizeof(g_gpu.labels[lidx].text) - 1);
    }
}

void mock_FN_LAYER_SET_ACTIVE(void *layer, int v) {
    g_cnt.layer_ops++;
    if (layer == (void *)g_fake_ui_layer) g_gpu.ui_layer_active = v;
    else if (layer == (void *)g_fake_bmp_layer) g_gpu.bmp_layer_active = v;
}

void mock_FN_LAYER_SET_CLEAR(void *layer, int v) {
    if (layer == (void *)g_fake_ui_layer) g_gpu.ui_layer_clear = v;
    else if (layer == (void *)g_fake_bmp_layer) g_gpu.bmp_layer_clear = v;
}

void mock_FN_LAYER_MOVE_LAST(void *layer) {
    g_cnt.layer_ops++;
    if (layer == (void *)g_fake_ui_layer) {
        g_gpu.ui_layer_move_last++;
        z_push_top(1u);
    } else if (layer == (void *)g_fake_bmp_layer) {
        g_gpu.bmp_layer_move_last++;
        z_push_top(2u);
    }
}

void mock_FN_WGT_SET_ANIMATE(void *w, int v) { (void)w; (void)v; }

uint32_t mock_FN_ID_GEN(const char *s) {
    uint32_t h = 2166136261u;
    if (s) {
        while (*s) { h = (h ^ (uint8_t)*s++) * 16777619u; }
    }
    return h ? h : 1u;
}
void *mock_FN_WS_GET_INSTANCE(void) { return (void *)g_fake_ws_sys; }
void *mock_FN_INFRA_GET_INST(void) { return (void *)g_fake_infra; }
void *mock_FN_WS_CREATE_LAYER(void *sys, const uint32_t *id) {
    (void)sys;
    if (id && *id == mock_FN_ID_GEN("CINE_A7C_V3_UI")) {
        g_gpu.ui_layer_created = 1u;
        return (void *)g_fake_ui_layer;
    }
    if (id && *id == mock_FN_ID_GEN("CINE_DBL_BMP")) {
        return (void *)g_fake_bmp_layer;
    }
    return (void *)g_fake_tick_layer;
}
void *mock_FN_WS_GET_LAYER(void *sys, const uint32_t *id) {
    (void)sys;
    if (id && *id == mock_FN_ID_GEN("CINE_A7C_V3_UI")) {
        return g_gpu.ui_layer_created ? (void *)g_fake_ui_layer : NULL;
    }
    return NULL;
}
void *mock_FN_WS_DESTROY_LAYER(void *sys, const uint32_t *id) {
    (void)sys;
    if (id && *id == mock_FN_ID_GEN("CINE_A7C_V3_UI")) g_gpu.ui_layer_created = 0u;
    return NULL;
}
void mock_FN_WS_MOUSE_POS(const void *sys, unsigned char idx, short *x, short *y) {
    (void)sys; (void)idx;
    if (x) *x = 32767;
    if (y) *y = 32767;
}
int mock_FN_WS_MOUSE_STATE(const void *sys, unsigned char a, unsigned char b) {
    (void)sys; (void)a; (void)b;
    return 0;
}
int mock_FN_INFRA_EVENT_STAT(void *inst, int a, int b, void *out) {
    (void)inst; (void)a; (void)b; (void)out;
    return 0;
}
void mock_FN_DATA_SERVICE_READ(int id, void *buf) {
    if (id == 0 && buf) {
        uint16_t *u = (uint16_t *)buf;
        u[0] = 280u;
        u[5] = 1u;
    }
}
void mock_FN_VM_OPEN_VIEW(int vid, int tid) { (void)vid; (void)tid; }
void mock_FN_VM_OPEN_VIEW_STR(const char *s, int tid) { (void)s; (void)tid; }
int  mock_FN_VM_GET_INFO(int a, int b, void *c, const void *d) {
    (void)a; (void)b; (void)c; (void)d;
    return -1;
}
int  mock_FN_VM_GET_INFO_STR(const char *a, int b, void *c, const void *d) {
    (void)a; (void)b; (void)c; (void)d;
    return -1;
}
void  mock_FN_PLIST_CTOR(void *p, uint32_t n) { (void)p; (void)n; }
int   mock_FN_PLIST_ADD(void *p, uint32_t k, void *v) { (void)p; (void)k; (void)v; return 0; }
void *mock_FN_PLIST_GET(const void *p, uint32_t a, uint32_t b) { (void)p; (void)a; (void)b; return NULL; }
void  mock_FN_PLIST_DTOR(void *p) { (void)p; }
int   mock_FN_BKUP_READ(int id, void *out) {
    if (!out) return -1;
    if (id == 0x01071452) { *(uint32_t *)out = 11u; return 0; }
    if (id == 0x010704fd) { *(uint8_t *)out = 1u; return 0; }
    if (id == 0x01071459) { *(uint8_t *)out = 14u; return 0; }
    if (id == 0x01070cd9) { *(uint8_t *)out = 3u; return 0; }
    return -1;
}
void mock_FN_VDFCH_CTOR(void *s, uint16_t a) { (void)s; (void)a; }
void mock_FN_VDFCH_DTOR(void *s) { (void)s; }
int  mock_FN_VDFCH_SET_PCOLOR(void *s, const void *p) { (void)s; (void)p; return 0; }
void mock_FN_VDF_PCOLOR_CTOR(void *s) { (void)s; }
void mock_FN_CIMG_CTOR(void *s) { (void)s; }
void mock_FN_CIMG_DTOR(void *s) { (void)s; }
void mock_FN_CIMG_SET_SIZE(void *s, float w, float h) { (void)s; (void)w; (void)h; }
void mock_FN_CIMG_INIT_DATA(void *s) { ((uint8_t *)s)[0x20eu] = 1u; }
void *mock_FN_IMGDATA_GET_GFX(void *s) { (void)s; return NULL; }
uint32_t mock_FN_IMGDATA_GET_RES(void *s) { (void)s; return 0u; }
void *mock_FN_GFX_GET_INTERNAL(void *s) { (void)s; return NULL; }
int mock_FN_GRM_LOCK_WRITE(void *b, int r, void **o) { (void)b; (void)r; (void)o; return -1; }
int mock_FN_GRM_UNLOCK_WRITE(void *b) { (void)b; return 0; }
int mock_FN_GRM_ROW_PIXELS(void *b, uint32_t *o) { (void)b; (void)o; return 0; }
int mock_FN_BMP_ROW_BYTES(void *b, int16_t *o) { (void)b; (void)o; return 0; }
int mock_FN_GRM_CREATE(void *a, int16_t w, int16_t h, int32_t f, int32_t y,
                       int16_t sw, int16_t sh, void **o, int32_t ord, int32_t pos) {
    (void)a; (void)w; (void)h; (void)f; (void)y; (void)sw; (void)sh; (void)o; (void)ord; (void)pos;
    return -1;
}
int mock_FN_GRM_DESTROY(void *b) { (void)b; return 0; }
void mock_FN_CIMG_BLIT(void *w, void *s, void *d, int32_t a) { (void)w; (void)s; (void)d; (void)a; }
void mock_FN_SPRITE_SET_RES(void *s, uint32_t r, uint32_t f) { (void)s; (void)r; (void)f; }
void mock_FN_SPRITE_REFRESH(void *s) { (void)s; }

void *mock_zsd_mmap_anon(uint32_t bytes) { return bytes ? calloc(1, bytes) : NULL; }
void  mock_zsd_munmap_anon(void *ptr, uint32_t bytes) { (void)bytes; free(ptr); }
long  mock_zsd_sc(long nr, long a0, long a1, long a2, long a3, long a4) {
    (void)nr; (void)a0; (void)a1; (void)a2; (void)a3; (void)a4;
    return -1;
}
struct zvc_fsys_api;
int   mock_zsd_fsys_resolve(struct zvc_fsys_api *api) { (void)api; return -1; }
int   mock_fsys_write(int handle, const void *buf, int32_t len) {
    (void)handle; (void)buf; (void)len;
    return -1;
}
int   mock_fsys_mkdir(const char *path) { (void)path; return -1; }
long  mock_sc6(long n, long a, long b, long c, long d, long e, long f) {
    (void)a; (void)c; (void)d; (void)e; (void)f;
    if (n == 192 && e == -1) {
        void *p = mock_zsd_mmap_anon((uint32_t)b);
        return p ? (long)(uintptr_t)p : -12L;
    }
    return -1L;
}
long  mock_cine_sc(long nr, long a0, long a1, long a2) {
    (void)a2;
    if (nr == 263) {
        struct { long tv_sec; long tv_nsec; } *ts = (void *)(uintptr_t)a1;
        if (ts) {
            ts->tv_sec = (long)(g_mock_now_ms / 1000u);
            ts->tv_nsec = (long)((g_mock_now_ms % 1000u) * 1000000u);
        }
        return 0;
    }
    if (nr == 224) return (long)g_mock_tid;
    if (nr == 91) { mock_zsd_munmap_anon((void *)(uintptr_t)a0, (uint32_t)a1); return 0; }
    if (nr == 4) return 0;
    return -2;
}

#pragma clang attribute pop

extern int cine_life(int on);

int ho_has_shadow(void) {
    return (int)(sizeof(struct ui_ctx) >= 76800u);
}

int ho_boot(void) {
    memset(__smod_bss, 0, sizeof(__smod_bss));
    memset(&g_gpu, 0, sizeof(g_gpu));
    memset(&g_cnt, 0, sizeof(g_cnt));
    g_mock_playback_state = 0u;
    g_mock_now_ms = 1000u;
    return cine_life(1);
}

void ho_reset_detached(void) {
    memset(__smod_bss, 0, sizeof(__smod_bss));
    memset(&g_gpu, 0, sizeof(g_gpu));
    memset(&g_cnt, 0, sizeof(g_cnt));
    for (int i = 0; i < 72; i++) {
        g_gpu.panels[i].pos_x = -1000.0f;
        g_gpu.panels[i].pos_y = -1000.0f;
    }
    for (int i = 0; i < 36; i++) {
        g_gpu.labels[i].pos_x = -1000.0f;
        g_gpu.labels[i].pos_y = -1000.0f;
    }
    cine_dbl_init(CINE_APP);
}

void ho_ui_reinit_cycle(void) {
    ui_teardown(&CINE_APP->ui);
    (void)ui_init(&CINE_APP->ui, (void *)g_fake_ws_sys, "CINE_A7C_V3_UI");
}

void ho_zero_label0_font_attr(void) {
    memset(CINE_APP->ui.labels[0] + 0x2b4u, 0, 24);
}

void ho_show_loading_banner_sim(const char *msg) {
    struct ui_ctx *ui = &CINE_APP->ui;
    ui_begin_frame(ui);
    ui_rounded_box(ui, 150, 198, 340, 84, CINE_COL_BG_GLASS, CINE_COL_AMBER);
    ui_text(ui, 162, 210, 316, 30, msg, CINE_COL_AMBER, HALIGN_CENTER, 0.80f);
    ui_text(ui, 162, 244, 316, 26, "Decoding 24MP JPEG (~5-10s)...",
            CINE_COL_TEXT_DIM, HALIGN_CENTER, 0.66f);
    ui_end_frame(ui);
    ui_set_visible(ui, 1);
}

void ho_clear_counters(void) {
    memset(&g_cnt, 0, sizeof(g_cnt));
}

uint64_t ho_total_setter_calls(void) {
    return g_cnt.widget_set_pos +
           g_cnt.panel_set_size +
           g_cnt.panel_set_color +
           g_cnt.panel_set_esize +
           g_cnt.panel_set_ecolor +
           g_cnt.label_set_size +
           g_cnt.label_set_halign +
           g_cnt.widget_set_color +
           g_cnt.widget_set_scale +
           g_cnt.label_set_text;
}

uint64_t ho_total_libobj_calls(void) {
    return ho_total_setter_calls() + g_cnt.layer_ops;
}

void ho_get_counters(uint64_t out11[11]) {
    memcpy(out11, &g_cnt, sizeof(g_cnt));
}

void ho_get_snapshot(void *out_buf) {
    memcpy(out_buf, &g_gpu, sizeof(g_gpu));
}

uint32_t ho_snapshot_bytes(void) {
    return (uint32_t)sizeof(g_gpu);
}

void ho_attach_bmp_layer(int ready, int visible) {
    CINE_APP->dbl_bmp_ready = ready;
    CINE_APP->dbl_bmp_layer = ready ? (void *)g_fake_bmp_layer : NULL;
    CINE_APP->dbl_bmp_visible = visible;
    g_gpu.bmp_layer_active = visible;
}

void ho_set_dbl_state(int view, int pair_ok,
                      const uint8_t *raw_name_a32,
                      const uint8_t *raw_name_b32,
                      const uint8_t *raw_out_name20,
                      const uint8_t *raw_status64,
                      int mode, int mix_idx, int cursor,
                      int auto_stage, int busy, int pct) {
    struct cine_app *app = CINE_APP;
    app->active_view = (uint32_t)view;
    app->dbl_pair_ok = pair_ok;
    if (raw_name_a32) memcpy(app->dbl_name_a, raw_name_a32, 32);
    if (raw_name_b32) memcpy(app->dbl_name_b, raw_name_b32, 32);
    if (raw_out_name20) memcpy(app->dbl_out_name, raw_out_name20, 20);
    if (raw_status64) memcpy(app->dbl_status, raw_status64, 64);
    app->dbl_mode = mode;
    app->dbl_mix_idx = mix_idx;
    app->dbl_cursor = cursor;
    app->dbl_auto_stage = auto_stage;
    app->dbl_busy = busy;
    app->dbl_pct = pct;
}

void ho_set_hud_flags(int frame_guide, int rec_tally) {
    CINE_APP->frame_guide = frame_guide;
    CINE_APP->rec_tally = rec_tally;
}

void ho_render_view(int view) {
    struct cine_app *app = CINE_APP;
    app->active_view = (uint32_t)view;
    if (view == CINE_VIEW_MENU) {
        cine_menu_render(app);
    } else if (view == CINE_VIEW_PICKER) {
        cine_lp_render(app);
    } else if (view == CINE_VIEW_DOUBLE || view == CINE_VIEW_DBL_PREV) {
        cine_dbl_render(app);
    } else if (view == CINE_VIEW_BIG6) {
        cine_big6_render(app);
    } else {
        cine_hud_render(app);
    }
}

void ho_bench_setup(int kind) {
    struct cine_app *app = CINE_APP;
    ho_attach_bmp_layer(1, 1);
    strcpy(app->dbl_out_name, "DBL_0042.JPG");
    app->dbl_pair_ok = 1;
    strcpy(app->dbl_name_a, "DSC04120.JPG");
    strcpy(app->dbl_name_b, "DSC04121.JPG");
    strcpy(app->dbl_status, "Blending 24MP... Please wait");
    app->dbl_cursor = (kind == 1) ? 1 : 3;
    app->dbl_mode = 0;
    app->dbl_mix_idx = 9;
    app->dbl_auto_stage = 0;
    if (kind == 0) {
        app->active_view = CINE_VIEW_DOUBLE;
        app->dbl_busy = 1;
        app->dbl_pct = 1;
        cine_dbl_render(app);
    } else if (kind == 1) {
        app->active_view = CINE_VIEW_DOUBLE;
        strcpy(app->dbl_status, "Ready: Press BLEND & SAVE to merge last 2 JPGs");
        app->dbl_busy = 0;
        app->dbl_pct = 0;
        cine_dbl_render(app);
    } else if (kind == 2) {
        app->active_view = CINE_VIEW_DBL_PREV;
        app->dbl_busy = 0;
        app->dbl_pct = 100;
        cine_dbl_render(app);
    } else if (kind == 3) {
        app->active_view = CINE_VIEW_DOUBLE;
        app->dbl_busy = 0;
        app->dbl_pct = 0;
        cine_dbl_render(app);
    } else {
        app->active_view = CINE_VIEW_DBL_PREV;
        app->dbl_busy = 0;
        app->dbl_pct = 100;
        cine_dbl_render(app);
    }
}

/* C-side benchmark loops for 21-round interleaved host & Cortex-A5 evaluation */
void ho_bench_blend_sweep(int sweeps) {
    struct cine_app *app = CINE_APP;
    for (int s = 0; s < sweeps; s++) {
        app->dbl_pct = 1;
        cine_dbl_render(app);
        for (int pct = 2; pct <= 100; pct++) {
            app->dbl_pct = pct;
            cine_dbl_render(app);
        }
    }
}

void ho_bench_studio_interactive(int loops) {
    struct cine_app *app = CINE_APP;
    for (int i = 0; i < loops; i++) {
        app->dbl_mode = (i + 1) % 5;
        cine_dbl_render(app);
        app->dbl_cursor = 2;
        cine_dbl_render(app);
        app->dbl_mix_idx = i % 10;
        cine_dbl_render(app);
        app->dbl_cursor = (i & 3);
        cine_dbl_render(app);
    }
}

void ho_bench_idempotent_double_and_prev(int ticks) {
    struct cine_app *app = CINE_APP;
    for (int i = 0; i < ticks; i++) {
        cine_dbl_render(app);
    }
}

void ho_bench_idempotent_studio_only(int ticks) {
    struct cine_app *app = CINE_APP;
    for (int i = 0; i < ticks; i++) {
        cine_dbl_render(app);
    }
}

void ho_bench_bad_full_churn(int ticks) {
    struct cine_app *app = CINE_APP;
    for (int i = 0; i < ticks; i++) {
        app->dbl_pair_ok = (i & 1);
        app->dbl_name_a[3] = (char)('0' + (i % 10));
        app->dbl_name_b[4] = (char)('0' + ((i / 3) % 10));
        app->dbl_cursor = i & 3;
        app->dbl_mode = i % 5;
        app->dbl_mix_idx = i % 10;
        app->dbl_auto_stage = (i >> 1) & 1;
        app->dbl_busy = i & 1;
        app->dbl_pct = (i & 1) ? ((i % 100) + 1) : 0;
        app->dbl_status[0] = (char)('A' + (i % 26));
        app->dbl_status[1] = '\0';
        cine_dbl_render(app);
    }
}

void ho_bench_cold_double_prev_switch(int pairs) {
    struct cine_app *app = CINE_APP;
    for (int i = 0; i < pairs; i++) {
        app->active_view = CINE_VIEW_DOUBLE;
        cine_dbl_render(app);
        app->active_view = CINE_VIEW_DBL_PREV;
        cine_dbl_render(app);
    }
}
"""


def _compile_osd_lib(work_dir: Path, variant: str) -> ctypes.CDLL:
    """
    Compile full 8-unit firmware OSD harness via host `clang -O2`:
      - 'stock': baseline b3fcd71 sources
      - 'branch_standalone': working-tree sources with stock non-shadow ui_cine.h/ui_cine.c
      - 'branch_shadow': working-tree sources with PR-#21 shadow-diffing ui_cine.h/ui_cine.c
    """
    stage = work_dir / f"osd_{variant}"
    inc = stage / "include"
    src = stage / "src"
    inc.mkdir(parents=True, exist_ok=True)
    src.mkdir(parents=True, exist_ok=True)

    is_branch = variant != "stock"

    for hdr in FW_INC_DIR.iterdir():
        if not hdr.is_file() or hdr.suffix != ".h":
            continue
        rel = f"firmware_src/include/{hdr.name}"
        if hdr.name == "ui_cine.h":
            if variant == "branch_shadow":
                raw = PR21_SHADOW_UI_CINE_H
            else:
                raw = _git_show_base(rel)
        elif is_branch:
            raw = hdr.read_text(encoding="utf-8")
        else:
            try:
                raw = _git_show_base(rel)
            except RuntimeError:
                continue

        if hdr.name == "a7c_fw203.h":
            raw = _adapt_a7c_fw203_for_host(raw)
        elif hdr.name == "zvc_sd.h":
            raw = _adapt_zvc_sd_for_host(raw)
        elif hdr.name == "dbl_fsys.h":
            raw = _adapt_dbl_fsys_for_host(raw)
        elif hdr.name == "dbl_jpeg.h":
            raw = raw.replace('__attribute__((optimize("O2")))', "")
        (inc / hdr.name).write_text(raw, encoding="utf-8")

    c_files: list[str] = []
    for unit in FW_C_UNITS:
        rel = f"firmware_src/src/{unit}"
        if unit == "ui_cine.c":
            if variant == "branch_shadow":
                raw = PR21_SHADOW_UI_CINE_C
            else:
                raw = _git_show_base(rel)
        elif is_branch:
            raw = (FW_SRC_DIR / unit).read_text(encoding="utf-8")
        else:
            raw = _git_show_base(rel)

        if unit == "cine_double.c":
            raw = _adapt_sc6_for_host(raw, "dbl_sc6")
        elif unit == "cine_falsecolor.c":
            raw = _adapt_sc6_for_host(raw, "fc_sc6")
        elif unit == "cine_ogtag.c":
            raw = _adapt_sc6_for_host(raw, "ogt_sc6")

        out_c = src / unit
        out_c.write_text(raw, encoding="utf-8")
        c_files.append(str(out_c))

    harness_c = src / "osd_harness.c"
    harness_c.write_text(C_OSD_HARNESS, encoding="utf-8")
    c_files.append(str(harness_c))

    out_lib = stage / f"libosd_{variant}{_shared_ext()}"
    cc = _find_host_cc()
    subprocess.run(
        [
            cc,
            "-O2",
            "-fPIC",
            "-shared",
            "-fno-builtin",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wno-unused-parameter",
            "-Wno-unused-function",
            "-Wno-unknown-attributes",
            "-DA7C_FW_203=1",
            f"-I{inc}",
            *c_files,
            "-o",
            str(out_lib),
        ],
        check=True,
    )

    lib = ctypes.CDLL(str(out_lib))
    lib.ho_has_shadow.argtypes = []
    lib.ho_has_shadow.restype = ctypes.c_int
    lib.ho_boot.argtypes = []
    lib.ho_boot.restype = ctypes.c_int
    lib.ho_reset_detached.argtypes = []
    lib.ho_reset_detached.restype = None
    lib.ho_ui_reinit_cycle.argtypes = []
    lib.ho_ui_reinit_cycle.restype = None
    lib.ho_zero_label0_font_attr.argtypes = []
    lib.ho_zero_label0_font_attr.restype = None
    lib.ho_show_loading_banner_sim.argtypes = [ctypes.c_char_p]
    lib.ho_show_loading_banner_sim.restype = None
    lib.ho_clear_counters.argtypes = []
    lib.ho_clear_counters.restype = None
    lib.ho_total_setter_calls.argtypes = []
    lib.ho_total_setter_calls.restype = ctypes.c_uint64
    lib.ho_total_libobj_calls.argtypes = []
    lib.ho_total_libobj_calls.restype = ctypes.c_uint64
    lib.ho_get_counters.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    lib.ho_get_counters.restype = None
    lib.ho_get_snapshot.argtypes = [ctypes.c_void_p]
    lib.ho_get_snapshot.restype = None
    lib.ho_snapshot_bytes.argtypes = []
    lib.ho_snapshot_bytes.restype = ctypes.c_uint32
    lib.ho_attach_bmp_layer.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.ho_attach_bmp_layer.restype = None
    lib.ho_set_dbl_state.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    lib.ho_set_dbl_state.restype = None
    lib.ho_set_hud_flags.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.ho_set_hud_flags.restype = None
    lib.ho_render_view.argtypes = [ctypes.c_int]
    lib.ho_render_view.restype = None
    lib.ho_bench_setup.argtypes = [ctypes.c_int]
    lib.ho_bench_setup.restype = None
    lib.ho_bench_blend_sweep.argtypes = [ctypes.c_int]
    lib.ho_bench_blend_sweep.restype = None
    lib.ho_bench_studio_interactive.argtypes = [ctypes.c_int]
    lib.ho_bench_studio_interactive.restype = None
    lib.ho_bench_idempotent_double_and_prev.argtypes = [ctypes.c_int]
    lib.ho_bench_idempotent_double_and_prev.restype = None
    lib.ho_bench_idempotent_studio_only.argtypes = [ctypes.c_int]
    lib.ho_bench_idempotent_studio_only.restype = None
    lib.ho_bench_bad_full_churn.argtypes = [ctypes.c_int]
    lib.ho_bench_bad_full_churn.restype = None
    lib.ho_bench_cold_double_prev_switch.argtypes = [ctypes.c_int]
    lib.ho_bench_cold_double_prev_switch.restype = None
    return lib


def _pad_c_buf(text: bytes, size: int, fill_garbage: bytes = b"\x00") -> bytes:
    clipped = text[: size - 1] + b"\x00"
    rem = size - len(clipped)
    if rem <= 0:
        return clipped[:size]
    pat = fill_garbage if fill_garbage else b"\x00"
    tail = (pat * ((rem // len(pat)) + 1))[:rem]
    return clipped + tail


def _snap_bytes(lib: ctypes.CDLL) -> bytes:
    n = int(lib.ho_snapshot_bytes())
    buf = ctypes.create_string_buffer(n)
    lib.ho_get_snapshot(buf)
    return buf.raw


def _stats_summary(samples: list[float]) -> tuple[float, float, float, float]:
    s = sorted(samples)
    n = len(s)
    med = statistics.median(s)
    q1 = s[n // 4]
    q3 = s[(3 * n) // 4]
    return med, q3 - q1, s[0], s[-1]


class TestFirmwareDblOsdDiff(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory[str]
    stock: ctypes.CDLL
    branch_standalone: ctypes.CDLL
    branch_shadow: ctypes.CDLL

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="abaycine_dbl_osd_")
        work = Path(cls._tmpdir.name)
        cls.stock = _compile_osd_lib(work, "stock")
        cls.branch_standalone = _compile_osd_lib(work, "branch_standalone")
        cls.branch_shadow = _compile_osd_lib(work, "branch_shadow")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    def _all_libs(self) -> tuple[ctypes.CDLL, ctypes.CDLL, ctypes.CDLL]:
        return (self.stock, self.branch_standalone, self.branch_shadow)

    def _assert_parity(self, context: str = "") -> None:
        ref = _snap_bytes(self.stock)
        self.assertEqual(ref, _snap_bytes(self.branch_standalone), f"standalone mismatch: {context}")
        self.assertEqual(ref, _snap_bytes(self.branch_shadow), f"PR-#21 shadow mismatch: {context}")

    def test_01_payload_untouched_and_arm32_abi_invariants(self) -> None:
        diff_payload = subprocess.run(
            ["git", "diff", BASE_COMMIT, "--", "payload/"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(diff_payload.stdout.strip(), "", "payload/* must stay untouched")

        clang = shutil.which("clang")
        if not clang:
            self.skipTest("clang not available for ARMv7 cross-compile")

        probe = subprocess.run(
            [
                clang,
                "--target=armv7a-linux-gnueabi",
                "-mthumb",
                "-mcpu=cortex-a5",
                "-x",
                "c",
                "-c",
                "-",
                "-o",
                os.devnull,
            ],
            input="int x;\n",
            capture_output=True,
            text=True,
        )
        if probe.returncode != 0:
            self.skipTest(f"clang lacks armv7a-linux-gnueabi backend: {probe.stderr.strip()}")

        cflags = [
            "--target=armv7a-linux-gnueabi",
            "-mthumb",
            "-mcpu=cortex-a5",
            "-mfpu=vfpv3-d16",
            "-mfloat-abi=softfp",
            "-fpie",
            "-fvisibility=hidden",
            "-fno-jump-tables",
            "-Os",
            "-ffreestanding",
            "-fno-builtin",
            "-nostdlib",
            "-fno-stack-protector",
            "-fomit-frame-pointer",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wno-unused-parameter",
            "-Wno-unused-function",
            "-Wno-unknown-attributes",
            "-DA7C_FW_203=1",
            f"-I{FW_INC_DIR}",
        ]
        forbidden_relocs = (
            "R_ARM_ABS32",
            "R_ARM_GOT",
            "R_ARM_TARGET1",
            "R_ARM_PLT32",
            "R_ARM_JUMP_SLOT",
            "R_ARM_GLOB_DAT",
        )
        forbidden_syms = ("memset", "memcpy", "__aeabi_mem")

        with tempfile.TemporaryDirectory(prefix="abaycine_dbl_arm32_") as td:
            tdir = Path(td)
            sources = [FW_SRC_DIR / u for u in FW_C_UNITS] + [FW_SRC_DIR / "cine_trampoline.S"]
            for src_path in sources:
                obj_path = tdir / f"{src_path.stem}.o"
                res = subprocess.run(
                    [clang, *cflags, "-c", str(src_path), "-o", str(obj_path)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    res.returncode,
                    0,
                    f"{src_path.name} failed ARMv7 PIE compile:\n{res.stderr}",
                )
                self.assertEqual(res.stderr.strip(), "", f"{src_path.name} emitted warnings")

                relocs, undefs = _parse_elf32_relocs_and_undef_syms(obj_path.read_bytes())
                for sym in undefs:
                    for bad_sym in forbidden_syms:
                        self.assertNotIn(bad_sym, sym, f"{src_path.name} references {sym}")
                for sec, _, rname in relocs:
                    if sec.startswith(".debug"):
                        continue
                    for bad_rel in forbidden_relocs:
                        self.assertNotIn(bad_rel, rname, f"{src_path.name} has {rname} in {sec}")

            # Verify ARM32 ABI layout & stacked budget headroom (<= 98,304 B)
            abi_probe = tdir / "abi_probe.c"
            abi_probe.write_text(
                '#include "cine_state.h"\n'
                "_Static_assert(__builtin_offsetof(struct cine_app, status_magic) == 0, "
                '"status_magic must stay at offset 0");\n'
                "_Static_assert(sizeof(((struct cine_app *)0)->dbl_ui_cache) == 32, "
                '"dbl_ui_cache must be 32 bytes");\n'
                "_Static_assert((__builtin_offsetof(struct cine_app, dbl_ui_cache) & 3u) == 0u, "
                '"dbl_ui_cache must be 4-byte aligned");\n'
                "_Static_assert(sizeof(struct cine_app) <= 98304, "
                '"struct cine_app exceeds 98304-byte SMOD BSS budget");\n'
                "uint32_t g_abi_probe_words[4] = {\n"
                "    0x43413733u,\n"
                "    0x44424c34u,\n"
                "    (uint32_t)sizeof(struct cine_app),\n"
                "    (uint32_t)__builtin_offsetof(struct cine_app, status_magic)\n"
                "};\n",
                encoding="utf-8",
            )
            abi_obj = tdir / "abi_probe.o"
            abi_res = subprocess.run(
                [clang, *cflags, "-c", str(abi_probe), "-o", str(abi_obj)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(abi_res.returncode, 0, abi_res.stderr)

            blob = abi_obj.read_bytes()
            marker = struct.pack("<II", 0x43413733, 0x44424C34)
            mpos = blob.find(marker)
            self.assertGreaterEqual(mpos, 0, "ABI probe marker missing from ARM32 ELF")
            arm32_app_bytes, status_magic_off = struct.unpack_from("<II", blob, mpos + 8)
            self.assertEqual(status_magic_off, 0)
            self.assertGreater(arm32_app_bytes, 75000)
            # Even with sibling Builder 3 (+64 B) stacked on top, must stay well inside 98,304 B
            self.assertLessEqual(arm32_app_bytes + 64, 98304)

    def test_02_surgical_setter_counts_standalone_and_pr21_shadow(self) -> None:
        self.assertEqual(self.stock.ho_has_shadow(), 0)
        self.assertEqual(self.branch_standalone.ho_has_shadow(), 0)
        self.assertEqual(self.branch_shadow.ho_has_shadow(), 1)

        for lib in self._all_libs():
            self.assertEqual(lib.ho_boot(), 0)

        na = _pad_c_buf(b"DSC01234.JPG", 32)
        nb = _pad_c_buf(b"DSC01235.JPG", 32)
        out_n = _pad_c_buf(b"DBL_0001.JPG", 20)
        st = _pad_c_buf(b"Ready: Press BLEND & SAVE to merge last 2 JPGs", 64)

        # 1. Cold CINE_VIEW_DOUBLE entry + idempotent tick -> 0 setter calls
        for lib in self._all_libs():
            lib.ho_set_dbl_state(3, 1, na, nb, out_n, st, 0, 9, 0, 0, 0, 0)
            lib.ho_render_view(3)
        self._assert_parity("cold DOUBLE")

        for lib in self._all_libs():
            lib.ho_clear_counters()
            lib.ho_render_view(3)
        self._assert_parity("idempotent DOUBLE")
        self.assertGreaterEqual(int(self.stock.ho_total_setter_calls()), 300)
        self.assertEqual(int(self.branch_standalone.ho_total_setter_calls()), 0)
        self.assertEqual(int(self.branch_shadow.ho_total_setter_calls()), 0)

        # 2. Blend Mode wheel cycling -> exact 1 setter call per step
        for m in (1, 2, 3, 4, 0):
            for lib in self._all_libs():
                lib.ho_set_dbl_state(3, 1, na, nb, out_n, st, m, 9, 1 if m == 1 else 1, 0, 0, 0)
            if m == 1:
                # First move cursor 0 -> 1, render once, then test pure mode cycle
                for lib in self._all_libs():
                    lib.ho_set_dbl_state(3, 1, na, nb, out_n, st, 0, 9, 1, 0, 0, 0)
                    lib.ho_render_view(3)
                self._assert_parity("focus row 1")
            for lib in self._all_libs():
                lib.ho_clear_counters()
                lib.ho_set_dbl_state(3, 1, na, nb, out_n, st, m, 9, 1, 0, 0, 0)
                lib.ho_render_view(3)
            self._assert_parity(f"mode={m}")
            self.assertEqual(int(self.branch_standalone.ho_total_setter_calls()), 1)
            self.assertEqual(int(self.branch_shadow.ho_total_setter_calls()), 1)

        # 3. Blend Opacity wheel cycling -> exact 1 setter call per step
        for lib in self._all_libs():
            lib.ho_set_dbl_state(3, 1, na, nb, out_n, st, 0, 9, 2, 0, 0, 0)
            lib.ho_render_view(3)
        self._assert_parity("focus row 2")
        for mix in range(10):
            for lib in self._all_libs():
                lib.ho_clear_counters()
                lib.ho_set_dbl_state(3, 1, na, nb, out_n, st, 0, mix, 2, 0, 0, 0)
                lib.ho_render_view(3)
            self._assert_parity(f"mix={mix}")
            self.assertEqual(int(self.branch_standalone.ho_total_setter_calls()), 1)
            self.assertEqual(int(self.branch_shadow.ho_total_setter_calls()), 1)

        # 4. 4-row cursor cycle (0 -> 1 -> 2 -> 3 -> 0) -> 8, 8, 7, 7 = 7.5 avg calls
        for lib in self._all_libs():
            lib.ho_set_dbl_state(3, 1, na, nb, out_n, st, 0, 9, 0, 0, 0, 0)
            lib.ho_render_view(3)
        self._assert_parity("cursor start 0")
        cursor_calls_sa: list[int] = []
        cursor_calls_sh: list[int] = []
        for cur in (1, 2, 3, 0):
            for lib in self._all_libs():
                lib.ho_clear_counters()
                lib.ho_set_dbl_state(3, 1, na, nb, out_n, st, 0, 9, cur, 0, 0, 0)
                lib.ho_render_view(3)
            self._assert_parity(f"cursor->{cur}")
            cursor_calls_sa.append(int(self.branch_standalone.ho_total_setter_calls()))
            cursor_calls_sh.append(int(self.branch_shadow.ho_total_setter_calls()))
        self.assertEqual(cursor_calls_sa, [8, 8, 7, 7])
        self.assertEqual(cursor_calls_sh, [8, 8, 7, 7])
        self.assertAlmostEqual(sum(cursor_calls_sa) / 4.0, 7.5)

        # 5. Full 1%..100% blend progress sweep:
        #    - 1% -> 2% (fill_w stays 12): exact 1 setter call
        #    - 41% -> 42% (fill_w 203 -> 208): exact 3 setter calls (standalone & PR-#21 shadow!)
        #    - 99-step average: 295 / 99 = ~2.98 calls/tick vs 310 in stock
        st_blend = _pad_c_buf(b"Blending 24MP... Please wait", 64)
        for lib in self._all_libs():
            lib.ho_set_dbl_state(3, 1, na, nb, out_n, st_blend, 0, 9, 3, 0, 1, 1)
            lib.ho_render_view(3)
        self._assert_parity("blend pct=1")

        stock_sweep_calls: list[int] = []
        sa_sweep_calls: list[int] = []
        sh_sweep_calls: list[int] = []
        for pct in range(2, 101):
            for lib in self._all_libs():
                lib.ho_clear_counters()
                lib.ho_set_dbl_state(3, 1, na, nb, out_n, st_blend, 0, 9, 3, 0, 1, pct)
                lib.ho_render_view(3)
            self._assert_parity(f"blend pct={pct}")
            s_c = int(self.stock.ho_total_setter_calls())
            sa_c = int(self.branch_standalone.ho_total_setter_calls())
            sh_c = int(self.branch_shadow.ho_total_setter_calls())
            stock_sweep_calls.append(s_c)
            sa_sweep_calls.append(sa_c)
            sh_sweep_calls.append(sh_c)
            if pct == 2:
                self.assertEqual(sa_c, 1)
                self.assertEqual(sh_c, 1)
            else:
                self.assertEqual(sa_c, 3, f"expected 3 calls at pct={pct}")
                self.assertEqual(sh_c, 3, f"expected 3 calls (PR #21 shadow) at pct={pct}")

        self.assertEqual(sa_sweep_calls[42 - 2], 3)
        self.assertEqual(sh_sweep_calls[42 - 2], 3)
        self.assertEqual(sum(stock_sweep_calls), 99 * 310)
        self.assertAlmostEqual(sum(sa_sweep_calls) / 99.0, 295.0 / 99.0, places=4)
        self.assertAlmostEqual(sum(sh_sweep_calls) / 99.0, 295.0 / 99.0, places=4)

        # 6. CINE_VIEW_DBL_PREV idempotent 0-call tick + bitmap layer z-order preservation
        for lib in self._all_libs():
            lib.ho_attach_bmp_layer(1, 1)
            lib.ho_set_dbl_state(4, 1, na, nb, out_n, st_blend, 0, 9, 3, 0, 0, 100)
            lib.ho_render_view(4)
        self._assert_parity("cold DBL_PREV")

        for lib in self._all_libs():
            lib.ho_clear_counters()
            lib.ho_render_view(4)
        self._assert_parity("idempotent DBL_PREV bmp visible")
        self.assertEqual(int(self.branch_standalone.ho_total_setter_calls()), 0)
        self.assertEqual(int(self.branch_shadow.ho_total_setter_calls()), 0)
        # Check z_order tail byte is 2 (BMP_LAYER above UI_LAYER)
        snap_raw = _snap_bytes(self.branch_shadow)
        self.assertIn(snap_raw[-4:], (b"\x01\x02\x00\x00", b"\x02\x00\x00\x00"))
        self.assertEqual(snap_raw[-4:].rstrip(b"\x00")[-1], 2)

        # Updating dbl_out_name inside DBL_PREV -> exact 1 setter call + BMP stays on top
        out_n2 = _pad_c_buf(b"DBL_0002.JPG", 20)
        for lib in self._all_libs():
            lib.ho_clear_counters()
            lib.ho_set_dbl_state(4, 1, na, nb, out_n2, st_blend, 0, 9, 3, 0, 0, 100)
            lib.ho_render_view(4)
        self._assert_parity("DBL_PREV out_name changed")
        self.assertEqual(int(self.branch_standalone.ho_total_setter_calls()), 1)
        self.assertEqual(int(self.branch_shadow.ho_total_setter_calls()), 1)

        # When dbl_bmp_visible == 0, UI_LAYER (1) stays on top instead of BMP_LAYER (2)
        for lib in self._all_libs():
            lib.ho_attach_bmp_layer(1, 0)
            lib.ho_clear_counters()
            lib.ho_render_view(4)
        self._assert_parity("DBL_PREV bmp hidden")
        self.assertEqual(int(self.branch_standalone.ho_total_setter_calls()), 0)
        self.assertEqual(int(self.branch_shadow.ho_total_setter_calls()), 0)
        self.assertEqual(_snap_bytes(self.branch_shadow)[-4:].rstrip(b"\x00")[-1], 1)

    def test_03_cross_view_loading_banner_font_and_teardown_guards(self) -> None:
        for lib in self._all_libs():
            self.assertEqual(lib.ho_boot(), 0)
            lib.ho_attach_bmp_layer(1, 1)

        na = _pad_c_buf(b"DSC07771.JPG", 32, b"\xDE\xAD\xBE\xEF")
        nb = _pad_c_buf(b"DSC07772.JPG", 32, b"\xCA\xFE\xBA\xBE")
        out_n = _pad_c_buf(b"DBL_0077.JPG", 20, b"\xAA\x55")
        st = _pad_c_buf(b"Saved /DOUBLE/DBL_0077.JPG", 64, b"\xFE\xED")

        # 1. DBL_PREV (6 panels, 2 labels) -> dbl_show_loading_banner (ALSO 6 panels, 2 labels!)
        #    -> DBL_PREV with identical dbl_out_name MUST detect label_cache[0] mismatch & rebuild!
        for lib in self._all_libs():
            lib.ho_set_dbl_state(4, 1, na, nb, out_n, st, 1, 5, 0, 0, 0, 0)
            lib.ho_render_view(4)
            lib.ho_show_loading_banner_sim(b"LOADING PREVIEW...")
        self._assert_parity("after loading banner")
        for lib in self._all_libs():
            lib.ho_render_view(4)
        self._assert_parity("DBL_PREV restored after 6p/2l loading banner")

        # 2. SWAR post-NUL garbage bytes change without changing string before NUL -> 0 calls!
        na_same_diff_garbage = _pad_c_buf(b"DSC07771.JPG", 32, b"\x11\x22\x33\x44")
        nb_same_diff_garbage = _pad_c_buf(b"DSC07772.JPG", 32, b"\x99\x88\x77\x66")
        st_same_diff_garbage = _pad_c_buf(b"Saved /DOUBLE/DBL_0077.JPG", 64, b"\x42\x24")
        for lib in self._all_libs():
            lib.ho_set_dbl_state(3, 1, na, nb, out_n, st, 1, 5, 0, 0, 0, 0)
            lib.ho_render_view(3)
        self._assert_parity("DOUBLE initial")
        for lib in self._all_libs():
            lib.ho_clear_counters()
            lib.ho_set_dbl_state(
                3, 1, na_same_diff_garbage, nb_same_diff_garbage, out_n, st_same_diff_garbage,
                1, 5, 0, 0, 0, 0,
            )
            lib.ho_render_view(3)
        self._assert_parity("SWAR post-NUL garbage invariance")
        self.assertEqual(int(self.branch_standalone.ho_total_setter_calls()), 0)
        self.assertEqual(int(self.branch_shadow.ho_total_setter_calls()), 0)

        # 3. Swapping Photo A and Photo B MUST change asymmetric pair_hash -> updates Label 3!
        for lib in self._all_libs():
            lib.ho_clear_counters()
            lib.ho_set_dbl_state(3, 1, nb, na, out_n, st, 1, 5, 0, 0, 0, 0)
            lib.ho_render_view(3)
        self._assert_parity("swapped Photo A <-> Photo B")
        self.assertEqual(int(self.branch_standalone.ho_total_setter_calls()), 1)
        self.assertEqual(int(self.branch_shadow.ho_total_setter_calls()), 1)

        # 4. Progress bar grow (0 -> 25%), shrink (25% -> 0%), then cross-view switches
        #    through MENU (1), PICKER (2), BIG6 (5), HUD hidden (0), HUD active (0), and back!
        for pct in (25, 0, 60):
            for lib in self._all_libs():
                lib.ho_set_dbl_state(3, 1, na, nb, out_n, st, 2, 4, 2, 1, int(pct > 0), pct)
                lib.ho_render_view(3)
            self._assert_parity(f"bar transition pct={pct}")

        for view, guide, tally in (
            (1, 0, 0),
            (3, 0, 0),
            (2, 0, 0),
            (4, 0, 0),
            (5, 0, 0),
            (3, 0, 0),
            (0, 0, 0),  # HUD hidden (ui_set_visible(0) without clearing widgets)
            (3, 0, 0),
            (0, 7, 2),  # HUD active (16:9 guide + MINI HUD)
            (3, 0, 0),
        ):
            for lib in self._all_libs():
                lib.ho_set_hud_flags(guide, tally)
                lib.ho_render_view(view)
            self._assert_parity(f"cross-view hop view={view} guide={guide} tally={tally}")

        # 5. Attached font attribute guard (`labels[0] + 0x2b4 == 0`) & ui_teardown/ui_init cycle
        for lib in self._all_libs():
            lib.ho_zero_label0_font_attr()
            lib.ho_clear_counters()
            lib.ho_render_view(3)
        self._assert_parity("zeroed labels[0]+0x2b4 guard")
        self.assertGreater(int(self.branch_standalone.ho_total_setter_calls()), 200)

        for lib in self._all_libs():
            lib.ho_ui_reinit_cycle()
            lib.ho_render_view(3)
        self._assert_parity("after ui_teardown + ui_init cycle")

        # 6. Detached mode (`ui->attached == 0`) + out-of-range int32 parameters + UTF-8 truncation
        utf8_st = _pad_c_buf(
            "Đã lưu ảnh phơi sáng kép /DOUBLE/DBL_0099_UTF8_BOUNDARY_CHECK.JPG".encode("utf-8"),
            64,
        )
        for lib in self._all_libs():
            lib.ho_reset_detached()
            lib.ho_set_dbl_state(3, 1, na, nb, out_n, utf8_st, -4, 99, -2, 2, 1, 175)
            lib.ho_render_view(3)
        self._assert_parity("detached cold out-of-range + UTF-8")
        for lib in self._all_libs():
            lib.ho_clear_counters()
            lib.ho_render_view(3)
        self._assert_parity("detached warm idempotent")
        self.assertEqual(int(self.branch_standalone.ho_total_setter_calls()), 0)
        self.assertEqual(int(self.branch_shadow.ho_total_setter_calls()), 0)

    def test_04_randomized_3200_frame_parity_standalone_and_shadow(self) -> None:
        for lib in self._all_libs():
            self.assertEqual(lib.ho_boot(), 0)
            lib.ho_attach_bmp_layer(1, 1)

        rng = random.Random(0x10B4DB10)
        names_pool = [
            b"DSC00001.JPG",
            b"DSC00002.JPG",
            b"DSC09999.JPG",
            b"_DSC4012_LONG_RAW_EXPORT.JPG",
            b"A.JPG",
            b"",
        ]
        out_pool = [
            b"DBL_0001.JPG",
            b"DBL_0002.JPG",
            b"DBL_0144.JPG",
            b"DBL_9999.JPG",
        ]
        status_pool = [
            b"",
            b"Ready: Press BLEND & SAVE to merge last 2 JPGs",
            b"Blending 24MP... Please wait",
            b"Fast DCT 24MP 4:2:2...",
            b"DONE! Saved /DOUBLE/DBL_0144.JPG",
            b"No 2 JPGs (d=00020001)",
            "Chế độ phơi sáng kép 24MP — Kiểm tra chuỗi UTF-8 dài vượt 55 byte!".encode("utf-8"),
        ]

        view = 3
        pair_ok = 1
        na = _pad_c_buf(names_pool[0], 32)
        nb = _pad_c_buf(names_pool[1], 32)
        out_n = _pad_c_buf(out_pool[0], 20)
        st = _pad_c_buf(status_pool[1], 64)
        mode = 0
        mix_idx = 9
        cursor = 0
        auto_stage = 0
        busy = 0
        pct = 0
        bmp_ready = 1
        bmp_vis = 1

        total_frames = 0
        step = 0
        while total_frames < 3200:
            op = rng.randrange(100)
            if op < 18:
                # Realistic 1%..100% progress burst segment (8..25 ticks)
                view = 3
                busy = 1
                if pct <= 0 or pct >= 100:
                    pct = 1
                burst = min(rng.randint(8, 25), 100 - pct + 1, 3250 - total_frames)
                for _ in range(burst):
                    for lib in self._all_libs():
                        lib.ho_set_dbl_state(
                            view, pair_ok, na, nb, out_n, st,
                            mode, mix_idx, cursor, auto_stage, busy, pct,
                        )
                        lib.ho_render_view(view)
                    total_frames += 1
                    self._assert_parity(f"rand blend frame={total_frames} pct={pct}")
                    pct = min(100, pct + rng.choice((1, 1, 1, 2)))
                continue

            if op < 30:
                # Idempotent repeat of current DOUBLE or DBL_PREV view
                view = rng.choice((3, 3, 4))
            elif op < 46:
                # Cursor navigation (including occasional out-of-range sentinel)
                view = 3
                cursor = rng.choice((0, 1, 2, 3, 0, 1, 2, 3, -1, 5))
            elif op < 62:
                # Mode or opacity wheel step
                view = 3
                if rng.randrange(2) == 0:
                    mode = rng.choice((0, 1, 2, 3, 4, -1, 7))
                else:
                    mix_idx = rng.choice((0, 1, 2, 3, 4, 5, 6, 7, 8, 9, -1, 12))
            elif op < 74:
                # Pair / auto / busy / status mutation with random post-NUL garbage bytes
                view = 3
                pair_ok = rng.choice((0, 1, 1))
                g1 = bytes([rng.randrange(1, 256) for _ in range(4)])
                g2 = bytes([rng.randrange(1, 256) for _ in range(4)])
                na = _pad_c_buf(rng.choice(names_pool), 32, g1)
                nb = _pad_c_buf(rng.choice(names_pool), 32, g2)
                st = _pad_c_buf(rng.choice(status_pool), 64, g1)
                auto_stage = rng.choice((0, 1, 2))
                busy = rng.choice((0, 1))
                pct = rng.choice((-5, 0, 1, 2, 3, 41, 42, 99, 100, 130))
            elif op < 86:
                # DBL_PREV frame with bitmap z-order variations
                view = 4
                bmp_ready = rng.choice((0, 1, 1, 1))
                bmp_vis = rng.choice((0, 1, 1)) if bmp_ready else 0
                g3 = bytes([rng.randrange(1, 256) for _ in range(3)])
                out_n = _pad_c_buf(rng.choice(out_pool), 20, g3)
                for lib in self._all_libs():
                    lib.ho_attach_bmp_layer(bmp_ready, bmp_vis)
            elif op < 95:
                # Cross-view hop (MENU, PICKER, BIG6, HUD active/hidden, or loading banner)
                other = rng.choice((0, 1, 2, 5, 99))
                guide = rng.choice((0, 7))
                tally = rng.choice((0, 2))
                for lib in self._all_libs():
                    lib.ho_set_hud_flags(guide, tally)
                    if other == 99:
                        lib.ho_show_loading_banner_sim(b"LOADING PREVIEW...")
                    else:
                        lib.ho_render_view(other)
                total_frames += 1
                self._assert_parity(f"rand other={other} frame={total_frames}")
                view = rng.choice((3, 4))
            else:
                # Full UI teardown + re-init lifecycle reset
                for lib in self._all_libs():
                    lib.ho_ui_reinit_cycle()
                    lib.ho_attach_bmp_layer(bmp_ready, bmp_vis)
                view = rng.choice((3, 4))

            for lib in self._all_libs():
                lib.ho_set_dbl_state(
                    view, pair_ok, na, nb, out_n, st,
                    mode, mix_idx, cursor, auto_stage, busy, pct,
                )
                lib.ho_render_view(view)
            total_frames += 1
            step += 1
            self._assert_parity(f"rand step={step} frame={total_frames} view={view}")

        self.assertGreaterEqual(total_frames, 3200)

    def test_05_interleaved_21_round_measured_and_simulated_benchmarks(self) -> None:
        rounds = 21
        for lib in (self.stock, self.branch_standalone):
            self.assertEqual(lib.ho_boot(), 0)

        # Sony ILCE-7C Cortex-A5 (500 MHz in-order ARMv7) + 0.35 us/call libObj.so model:
        #   sim_ms = (measured_host_c_ms * A5_500MHZ_CPU_SCALE) + (setter_calls * 0.00035 ms)
        #            + (layer_ops * 0.00012 ms)
        a5_cpu_scale = 7.5
        libobj_setter_ms = 0.00035  # 0.35 us/call libObj.so widget setter
        libobj_layer_ms = 0.00012   # lightweight layer active / z-order pointer op

        workloads = (
            ("24MP blend OSD 1%..100% sweep (12x 100-tick sweeps)", 0, "ho_bench_blend_sweep", 12),
            ("Interactive Studio wheel/D-pad burst (300x 4-step loops)", 1, "ho_bench_studio_interactive", 300),
            ("Steady-state DBL_PREV redraws w/ BMP z-order (1,200 ticks)", 2, "ho_bench_idempotent_double_and_prev", 1200),
            ("Steady-state DOUBLE Studio idempotent redraws (1,200 ticks)", 3, "ho_bench_idempotent_studio_only", 1200),
            ("[Bad cond] Every-tick full-field churn (800 ticks)", 3, "ho_bench_bad_full_churn", 800),
            ("[Honest ~1.0x] Cold DOUBLE <-> DBL_PREV switch (400 pairs)", 4, "ho_bench_cold_double_prev_switch", 400),
        )

        results: dict[str, tuple[list[float], list[float], list[float], list[float], int, int]] = {}

        for label, setup_kind, fn_name, arg in workloads:
            fn_s = getattr(self.stock, fn_name)
            fn_b = getattr(self.branch_standalone, fn_name)
            # Warmup both sides once before timed rounds
            self.stock.ho_bench_setup(setup_kind)
            fn_s(arg)
            self.branch_standalone.ho_bench_setup(setup_kind)
            fn_b(arg)

            m_stock: list[float] = []
            m_branch: list[float] = []
            sim_stock: list[float] = []
            sim_branch: list[float] = []
            cnt_s_setters = 0
            cnt_b_setters = 0

            for r in range(rounds):
                pair = (
                    ((self.stock, fn_s, m_stock, sim_stock, True),
                     (self.branch_standalone, fn_b, m_branch, sim_branch, False))
                    if (r % 2 == 0)
                    else ((self.branch_standalone, fn_b, m_branch, sim_branch, False),
                          (self.stock, fn_s, m_stock, sim_stock, True))
                )
                for lib, fn, m_sink, s_sink, is_s in pair:
                    lib.ho_bench_setup(setup_kind)
                    lib.ho_clear_counters()
                    t0 = time.perf_counter()
                    fn(arg)
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    setters = int(lib.ho_total_setter_calls())
                    layer_ops = int(lib.ho_total_libobj_calls()) - setters
                    m_sink.append(dt_ms)
                    s_sink.append(
                        dt_ms * a5_cpu_scale
                        + setters * libobj_setter_ms
                        + layer_ops * libobj_layer_ms
                    )
                    if is_s:
                        cnt_s_setters = setters
                    else:
                        cnt_b_setters = setters

            results[label] = (m_stock, m_branch, sim_stock, sim_branch, cnt_s_setters, cnt_b_setters)

        # Verify expected speedups on normal + bad conditions, and honest ~1.0x on cold view switch
        blend_ms_s, blend_ms_b, blend_sim_s, blend_sim_b, bs_cnt, bb_cnt = results[workloads[0][0]]
        self.assertGreater(statistics.median(blend_ms_s) / max(statistics.median(blend_ms_b), 1e-6), 8.0)
        self.assertGreater(statistics.median(blend_sim_s) / max(statistics.median(blend_sim_b), 1e-6), 20.0)
        self.assertGreater(bs_cnt / max(bb_cnt, 1), 80.0)

        inter_ms_s, inter_ms_b, inter_sim_s, inter_sim_b, _, _ = results[workloads[1][0]]
        self.assertGreater(statistics.median(inter_ms_s) / max(statistics.median(inter_ms_b), 1e-6), 8.0)
        self.assertGreater(statistics.median(inter_sim_s) / max(statistics.median(inter_sim_b), 1e-6), 20.0)

        for idx in (2, 3):
            idem_ms_s, idem_ms_b, idem_sim_s, idem_sim_b, _, cb_idem = results[workloads[idx][0]]
            self.assertEqual(cb_idem, 0)
            self.assertGreater(statistics.median(idem_ms_s) / max(statistics.median(idem_ms_b), 1e-6), 15.0)
            self.assertGreater(statistics.median(idem_sim_s) / max(statistics.median(idem_sim_b), 1e-6), 40.0)

        bad_ms_s, bad_ms_b, bad_sim_s, bad_sim_b, _, _ = results[workloads[4][0]]
        self.assertGreater(statistics.median(bad_ms_s) / max(statistics.median(bad_ms_b), 1e-6), 2.0)
        self.assertGreater(statistics.median(bad_sim_s) / max(statistics.median(bad_sim_b), 1e-6), 5.0)

        cold_ms_s, cold_ms_b, cold_sim_s, cold_sim_b, cs_cold, cb_cold = results[workloads[5][0]]
        self.assertEqual(cs_cold, cb_cold)
        cold_ratio = statistics.median(cold_sim_s) / max(statistics.median(cold_sim_b), 1e-6)
        self.assertGreater(cold_ratio, 0.85)
        self.assertLess(cold_ratio, 1.15)

        if os.environ.get("ABAYCINE_PRINT_BENCH") == "1":
            print("\n=== 21-ROUND INTERLEAVED DOUBLE EXPOSURE OSD BENCHMARKS ===")
            for label, _, _, _ in workloads:
                ms_s, ms_b, ss_s, ss_b, cs, cb = results[label]
                m0 = _stats_summary(ms_s)
                m1 = _stats_summary(ms_b)
                s0 = _stats_summary(ss_s)
                s1 = _stats_summary(ss_b)
                print(
                    f"[MEASURED] {label} (setters {cs} -> {cb}):\n"
                    f"  before={m0[0]:.3f}ms (IQR {m0[1]:.3f}, [{m0[2]:.3f} - {m0[3]:.3f}]) -> "
                    f"after={m1[0]:.3f}ms (IQR {m1[1]:.3f}, [{m1[2]:.3f} - {m1[3]:.3f}]) "
                    f"({m0[0]/max(m1[0], 1e-6):.2f}x)"
                )
                print(
                    f"[SIMULATED Cortex-A5 500MHz + 0.35us/call libObj.so] {label}:\n"
                    f"  before={s0[0]:.3f}ms (IQR {s0[1]:.3f}, [{s0[2]:.3f} - {s0[3]:.3f}]) -> "
                    f"after={s1[0]:.3f}ms (IQR {s1[1]:.3f}, [{s1[2]:.3f} - {s1[3]:.3f}]) "
                    f"({s0[0]/max(s1[0], 1e-6):.2f}x)"
                )


if __name__ == "__main__":
    if "--bench" in sys.argv:
        sys.argv.remove("--bench")
        os.environ["ABAYCINE_PRINT_BENCH"] = "1"
    unittest.main()
