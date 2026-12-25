#!/usr/bin/env python3
"""
Isolated verification, 3,600-frame chaos parity & 21-round interleaved benchmark suite
for BIG 6 and MINI HUD slot-targeted live exposure, focus & Auto-DBL diff rendering:
  - payload/ untouched (0 B diff) & strict -U3 base line budget checks vs b3fcd71
  - ARMv7 Cortex-A5 freestanding Thumb-2 PIE compile (-Os and -O2), zero .data.rel.ro
    pointer relocations, zero forbidden relocations/libc symbols,
    offsetof(status_magic) == 0, ARM32 sizeof(struct cine_app) <= 98,304 B
  - Exact setter call-count invariants across BIG 6 (focus X-pos, 12 telemetry labels,
    15-segment VU bars, 0-delta VU frames, band-flip fallback) and MINI HUD / Live View
    (hidden-layer skip, 1 Hz REC MM:SS, codec/lock/battery badges, 6 exposure tiles,
    False Color IRE legend bypass & trailing Auto-DBL progress bar) both standalone
    and stacked with shadow ui_ctx (PR 21) + render-diff keys (PR 31)
  - 3,600 randomized chaos frames verifying 100% bit-exact GPU panel/label snapshot
    parity across stock, standalone branch, and PR 21 + PR 31 stacked branch
  - 21-round interleaved MEASURED (host clang -O2) & SIMULATED (500 MHz Cortex-A5 +
    0.35 us/call libObj.so) benchmarks including honest ~1.0x BIG 6 Top<->Bot band flip
"""
from __future__ import annotations

import ctypes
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

# Strictly block any real USB / libusb hardware access in this test process
for _usb_mod in ("usb", "usb.core", "usb.util", "usb.backend", "libusb_package"):
    sys.modules.setdefault(_usb_mod, None)  # type: ignore[arg-type]

REPO_ROOT = Path(__file__).resolve().parents[1]
FW_DIR = REPO_ROOT / "firmware_src"
FW_INC_DIR = FW_DIR / "include"
FW_SRC_DIR = FW_DIR / "src"
BASE_COMMIT = "b3fcd71"

FW_C_UNITS = [
    "ui_cine.c",
    "cine_telemetry.c",
    "cine_falsecolor.c",
    "cine_ogtag.c",
    "cine_menu.c",
    "cine_lookpicker.c",
    "cine_double.c",
    "main.c",
]


def _find_host_cc() -> str:
    for cand in ("clang", "cc", "gcc"):
        found = shutil.which(cand)
        if found:
            return found
    raise RuntimeError("No host C compiler (clang/cc/gcc) found on PATH")


def _shared_ext() -> str:
    return ".dylib" if sys.platform == "darwin" else ".so"


def _git_show_stock(rel_path: str) -> str:
    for rev in (BASE_COMMIT, "main"):
        r = subprocess.run(
            ["git", "show", f"{rev}:{rel_path}"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if r.returncode == 0 and r.stdout:
            return r.stdout
    raise RuntimeError(f"Unable to read stock baseline {rel_path} from git")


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


def _parse_elf32_audit(
    elf_bytes: bytes,
) -> tuple[list[str], list[tuple[str, int, str]], list[str]]:
    if elf_bytes[:4] != b"\x7fELF" or elf_bytes[4] != 1 or elf_bytes[5] != 1:
        raise ValueError("Expected 32-bit little-endian ARM ELF object")
    if struct.unpack_from("<H", elf_bytes, 18)[0] != 40:
        raise ValueError("Expected EM_ARM (40)")
    e_shoff, _, _, _, _, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from(
        "<IIHHHHHH", elf_bytes, 32
    )
    sections = [
        struct.unpack_from("<10I", elf_bytes, e_shoff + i * e_shentsize)
        for i in range(e_shnum)
    ]
    shstr_off, shstr_sz = sections[e_shstrndx][4], sections[e_shstrndx][5]
    shstr = elf_bytes[shstr_off : shstr_off + shstr_sz]

    def _cstr(blob: bytes, idx: int) -> str:
        end = blob.find(b"\x00", idx)
        return blob[idx : (end if end >= 0 else len(blob))].decode("latin1")

    arm_reloc_names = {
        2: "R_ARM_ABS32",
        21: "R_ARM_GLOB_DAT",
        22: "R_ARM_JUMP_SLOT",
        25: "R_ARM_GOT",
        26: "R_ARM_GOT_BREL",
        27: "R_ARM_PLT32",
        38: "R_ARM_TARGET1",
        96: "R_ARM_GOT_PREL",
    }
    sec_names: list[str] = []
    sym_names_by_sec: dict[int, list[str]] = {}
    undef_syms: list[str] = []

    for s_idx, sh in enumerate(sections):
        sec_names.append(_cstr(shstr, sh[0]))
        if sh[1] == 2:  # SHT_SYMTAB
            sym_off, sym_sz, str_sec, _, entsz = (
                sh[4],
                sh[5],
                sh[6],
                sh[7],
                sh[9] or 16,
            )
            str_off, str_sz = sections[str_sec][4], sections[str_sec][5]
            strtab = elf_bytes[str_off : str_off + str_sz]
            names: list[str] = []
            for pos in range(0, sym_sz, entsz):
                st_name, _, _, _, _, st_shndx = struct.unpack_from(
                    "<IIIBBH", elf_bytes, sym_off + pos
                )
                nm = _cstr(strtab, st_name)
                names.append(nm)
                if st_shndx == 0 and nm:
                    undef_syms.append(nm)
            sym_names_by_sec[s_idx] = names

    relocs: list[tuple[str, int, str]] = []
    for sh in sections:
        if sh[1] in (4, 9):  # SHT_RELA / SHT_REL
            sec_name = _cstr(shstr, sh[0])
            entsz = sh[9] or (12 if sh[1] == 4 else 8)
            sym_names = sym_names_by_sec.get(sh[6], [])
            for pos in range(0, sh[5], entsz):
                r_offset, r_info = struct.unpack_from("<II", elf_bytes, sh[4] + pos)
                r_type = r_info & 0xFF
                r_sym = r_info >> 8
                r_name = arm_reloc_names.get(r_type, f"R_ARM_{r_type}")
                sym_nm = sym_names[r_sym] if r_sym < len(sym_names) else ""
                relocs.append((sec_name, r_offset, f"{r_name}:{sym_nm}"))
    return sec_names, relocs, undef_syms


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

    def _repl_fn(m: re.Match[str]) -> str:
        name = m.group(2)
        if name in ("FN_EVMGR_SLOT", "FN_VIEW_MGR_SLOT"):
            return m.group(0)
        return f"{m.group(1)}{name} ((uintptr_t)&mock_{name}){m.group(4)}"

    src = FN_MACRO_RE.sub(_repl_fn, src)

    fn_decls = """
extern volatile uint32_t g_mock_playback_state;
void mock_FN_WIDGET_CTOR(void *w);
void mock_FN_PANEL_CTOR(void *p);
void mock_FN_LABEL_CTOR(void *l);
void mock_FN_WIDGET_SET_LAYER(void *w, const uint32_t *id);
void mock_FN_WIDGET_SET_POS(void *w, const float *xy);
void mock_FN_WIDGET_SET_COLOR(void *w, const unsigned char *c);
void mock_FN_WIDGET_SET_SCALE(void *w, const float *sc);
void mock_FN_PANEL_SET_SIZE(void *p, float w, float h);
void mock_FN_PANEL_SET_COLOR(void *p, const unsigned char *c);
void mock_FN_PANEL_SET_ESIZE(void *p, float ew, float eh);
void mock_FN_PANEL_SET_ECOLOR(void *p, const unsigned char *c);
void mock_FN_LABEL_SET_SIZE(void *l, float w, float h);
void mock_FN_LABEL_SET_TEXT(void *l, const char *txt);
void mock_FN_LABEL_SET_HALIGN(void *l, uint32_t a);
void mock_FN_LABEL_SET_VALIGN(void *l, uint32_t a);
void mock_FN_LABEL_SET_FONT(void *l, uint32_t f);
void mock_FN_LAYER_SET_ACTIVE(void *layer, int act);
void mock_FN_LAYER_SET_CLEAR(void *layer, int clr);
void mock_FN_WGT_SET_ANIMATE(void *w, int on);
void mock_FN_WGT_ON_ANIMATE(void *w);
void mock_FN_LAYER_MOVE_LAST(void *layer);
uint32_t mock_FN_ID_GEN(const char *name);
void *mock_FN_WS_GET_INSTANCE(void);
void *mock_FN_WS_CREATE_LAYER(void *sys, const uint32_t *id);
void *mock_FN_WS_GET_LAYER(void *sys, const uint32_t *id);
void *mock_FN_WS_DESTROY_LAYER(void *sys, const uint32_t *id);
void mock_FN_LABEL_DTOR(void *l);
void mock_FN_PANEL_DTOR(void *p);
void mock_FN_WIDGET_DTOR(void *w);
void mock_FN_WS_MOUSE_POS(const void *sys, unsigned char idx, short *x, short *y);
int mock_FN_WS_MOUSE_STATE(const void *sys, unsigned char idx, unsigned char b);
void *mock_FN_INFRA_GET_INST(void);
int mock_FN_INFRA_EVENT_STAT(void *inst, int a, int b, void *out);
void mock_FN_DATA_SERVICE_READ(int a, void *out);
int mock_FN_VM_GET_INFO(int a, int b, void *c, const void *d);
int mock_FN_VM_GET_INFO_STR(const char *a, int b, void *c, const void *d);
int mock_FN_VM_OPEN_VIEW(int a, int b);
int mock_FN_VM_OPEN_VIEW_STR(const char *a, int b);
void mock_FN_PLIST_CTOR(void *p, uint32_t n);
int mock_FN_PLIST_ADD(void *p, unsigned long k, void *v);
void *mock_FN_PLIST_GET(const void *p, uint32_t a, uint32_t b);
void mock_FN_PLIST_DTOR(void *p);
void mock_FN_VDFCH_CTOR(void *p, uint16_t a);
void mock_FN_VDFCH_DTOR(void *p);
int mock_FN_VDFCH_SET_PCOLOR(void *p, const void *c);
void mock_FN_VDF_PCOLOR_CTOR(void *p);
void mock_FN_CIMG_CTOR(void *p);
void mock_FN_CIMG_DTOR(void *p);
void mock_FN_CIMG_SET_SIZE(void *p, float w, float h);
void mock_FN_CIMG_INIT_DATA(void *p);
void *mock_FN_IMGDATA_GET_GFX(void *p);
uint32_t mock_FN_IMGDATA_GET_RES(void *p);
void *mock_FN_GFX_GET_INTERNAL(void *p);
int mock_FN_GRM_LOCK_WRITE(void *bmp, int rect, void **out);
int mock_FN_GRM_UNLOCK_WRITE(void *bmp);
int mock_FN_GRM_ROW_PIXELS(void *bmp, uint32_t *out);
int mock_FN_BMP_ROW_BYTES(void *bmp, int16_t *out);
int mock_FN_GRM_CREATE(void *a, int16_t w, int16_t h, int32_t f, int32_t y, int16_t sw, int16_t sh, void **out, int32_t o, int32_t p);
int mock_FN_GRM_DESTROY(void *bmp);
void mock_FN_CIMG_BLIT(void *w, void *s, void *d, int32_t a);
void mock_FN_SPRITE_SET_RES(void *sp, uint32_t r, uint32_t f);
void mock_FN_SPRITE_REFRESH(void *sp);
int mock_FN_BKUP_READ(int id, void *out);
"""

    sc_start = src.find("static inline long cine_sc0(")
    sc_end = src.find("static inline uint32_t cine_now_ms(")
    if sc_start < 0 or sc_end < 0 or sc_end <= sc_start:
        raise RuntimeError("Failed to locate cine_sc0..cine_now_ms in a7c_fw203.h")

    host_sc = (
        fn_decls
        + """
long mock_cine_sc(long nr, long a0, long a1, long a2);
static inline long cine_sc0(long nr) { return mock_cine_sc(nr, 0, 0, 0); }
static inline long cine_sc2(long nr, long a0, long a1) { return mock_cine_sc(nr, a0, a1, 0); }
static inline long cine_sc3(long nr, long a0, long a1, long a2) { return mock_cine_sc(nr, a0, a1, a2); }
"""
    )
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
        return src
    repl = (
        f"extern long mock_sc6(long nr, long a0, long a1, long a2, long a3, long a4, long a5);\n"
        f"static inline long {fn_name}(long n, long a, long b, long c, long d, long e, long f) {{\n"
        f"    return mock_sc6(n, a, b, c, d, e, f);\n"
        f"}}"
    )
    return pat.sub(repl, src, count=1)


# Shadow-caching ui_cine.h / ui_cine.c (PR 21 layout) used when testing OSD_UI_HAS_SHADOW == 1
# on a standalone branch checkout; when already stacked on top of PR 21, the live files are used.
SHADOW_UI_CINE_H = r"""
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

SHADOW_UI_CINE_C = r"""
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
    for (int i = 0; i < UI_MAX_PANELS; i++) init_one_panel(ui->panels[i], ui->layer_id);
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
    dst[0] = src[0]; dst[1] = src[1]; dst[2] = src[2]; dst[3] = src[3];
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
        sh->x = (int16_t)x; sh->y = (int16_t)y; sh->w = (int16_t)w; sh->h = (int16_t)h;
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
        if (px > 0) ui_rect(ui, mid, y + 1, px, h - 2, col, 0, 0);
        else if (px < 0) ui_rect(ui, mid + px, y + 1, -px, h - 2, col, 0, 0);
    } else {
        int fw = ((val - min_v) * w) / (max_v - min_v);
        if (fw > 2) ui_rounded_pill(ui, x, y, fw, h, col);
    }
}

static int str_eq(const char *a, const char *b) {
    while (*a && *b) {
        if (*a != *b) return 0;
        a++; b++;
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
    union { float f; uint32_t u; } sb;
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
            sh->x = (int16_t)x; sh->y = (int16_t)y; sh->w = (int16_t)w; sh->h = (int16_t)h;
            sh->halign = halign; sh->scale_bits = scale_bits;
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

# PR 31 render-diff structs and cine_big6_render / cine_hud_render guards,
# injected into staged branch_stacked when running on a standalone checkout so
# PR 21 + PR 31 stacking is verified even before git-applying PR 31.
PR31_STATE_STRUCTS = r"""
struct cine_big6_key {
    uint32_t look_hash;
    int32_t  tel_rec_sec;
    int32_t  tel_shutter_num;
    int32_t  tel_shutter_den;
    int32_t  tel_fnum100;
    int32_t  tel_iso;
    int32_t  tel_wb_kelvin;
    int32_t  tel_batt;
    int32_t  lp_sel;
    int8_t   cm_item;
    int8_t   tel_wb_mode;
    int8_t   tel_mov_fmt;
    int8_t   tel_mov_fps;
    int8_t   tel_mov_br;
    int8_t   tel_mov_pal;
    int8_t   tel_iso_auto;
    int8_t   tel_is_rec;
    int8_t   lp_ab_orig;
    int8_t   venc_bitrate;
    int8_t   venc_422;
    int8_t   rec_lock_mode;
};

struct cine_hud_key {
    uint32_t look_hash;
    int32_t  tel_shutter_num;
    int32_t  tel_shutter_den;
    int32_t  tel_fnum100;
    int32_t  tel_iso;
    int32_t  tel_wb_kelvin;
    int32_t  tel_batt;
    int32_t  lp_sel;
    int8_t   frame_guide;
    int8_t   matte_dim;
    int8_t   center_mark;
    int8_t   fc_mode;
    int8_t   venc_bitrate;
    int8_t   venc_422;
    int8_t   lock_mask;
    int8_t   tel_iso_auto;
    int8_t   tel_wb_mode;
    int8_t   rec_lock_mode;
    int8_t   lp_ab_orig;
    uint8_t  exp_panels;
    uint8_t  exp_labels;
    uint8_t  pad[3];
};
"""

PR31_STATE_FIELDS = """    int32_t   rec_awb_locked;  /* 1 if WE locked AWB on REC start */
    struct cine_big6_key big6_key;
    struct cine_hud_key  hud_key;
    uint16_t  big6_vu_mask[2];
    uint8_t   big6_valid;
    uint8_t   hud_valid;
    uint8_t   hud_rec_lbl;
    uint8_t   diff_pad;"""

PR31_MENU_HELPERS = r"""
static uint32_t pr31_fnv1a_str(const char *s, int max_n) {
    uint32_t h = 2166136261u;
    for (int i = 0; i < max_n && s[i]; i++) {
        h ^= (uint32_t)(uint8_t)s[i];
        h *= 16777619u;
    }
    return h;
}
static int pr31_bytes_eq(const void *a, const void *b, uint32_t n) {
    const uint8_t *pa = (const uint8_t *)a;
    const uint8_t *pb = (const uint8_t *)b;
    for (uint32_t i = 0u; i < n; i++) if (pa[i] != pb[i]) return 0;
    return 1;
}
static uint16_t pr31_calc_vu(int lv, int pk) {
    uint16_t m = 0u;
    for (int s = 0; s < 15; s++) {
        if ((s < lv) || (pk > 0 && s == (pk - 1))) m |= (uint16_t)(1u << s);
    }
    return m;
}
static void pr31_big6_build_key(const struct cine_app *app, struct cine_big6_key *k) {
    cine_memset(k, 0, (uint32_t)sizeof(*k));
    int32_t sel = app->lp_sel;
    int ab = (app->lp_ab_orig != 0);
    k->look_hash = (sel > 0 && sel < LP_TOTAL_ITEMS && !ab)
                 ? pr31_fnv1a_str(app->look_names[sel], 32) : 0u;
    k->tel_rec_sec = app->tel_rec_sec;
    k->tel_shutter_num = app->tel_shutter_num;
    k->tel_shutter_den = app->tel_shutter_den;
    k->tel_fnum100 = app->tel_fnum100;
    k->tel_iso = app->tel_iso;
    k->tel_wb_kelvin = app->tel_wb_kelvin;
    k->tel_batt = app->tel_batt;
    k->lp_sel = (sel > 0) ? sel : 0;
    k->cm_item = (app->cm_item >= 0 && app->cm_item <= 5) ? (int8_t)app->cm_item : (int8_t)-1;
    k->tel_wb_mode = (app->tel_wb_mode >= 1 && app->tel_wb_mode <= 14) ? (int8_t)app->tel_wb_mode : 0;
    k->tel_mov_fmt = (app->tel_mov_fmt == 11 || app->tel_mov_fmt == 10 || app->tel_mov_fmt == 3)
                   ? (int8_t)app->tel_mov_fmt : 0;
    k->tel_mov_fps = (app->tel_mov_fps >= 1 && app->tel_mov_fps <= 4) ? (int8_t)app->tel_mov_fps : 0;
    k->tel_mov_br  = (app->tel_mov_br == 14 || app->tel_mov_br == 11 || app->tel_mov_br == 10 ||
                      app->tel_mov_br == 6  || app->tel_mov_br == 4) ? (int8_t)app->tel_mov_br : 0;
    k->tel_mov_pal = (int8_t)(app->tel_mov_pal != 0);
    k->tel_iso_auto = (int8_t)(app->tel_iso_auto != 0);
    k->tel_is_rec = (int8_t)(app->tel_is_rec != 0);
    k->lp_ab_orig = (int8_t)ab;
    k->venc_bitrate = (app->venc_bitrate == 2) ? 2 : ((app->venc_bitrate == 1) ? 1 : 0);
    k->venc_422 = (app->venc_422 >= 2) ? 2 : ((app->venc_422 >= 1) ? 1 : 0);
    k->rec_lock_mode = (app->rec_lock_mode >= 1 && app->rec_lock_mode <= 3)
                     ? (int8_t)app->rec_lock_mode : (int8_t)(app->rec_lock_mode ? 4 : 0);
}
static void pr31_hud_build_key(const struct cine_app *app, struct cine_hud_key *k) {
    cine_memset(k, 0, (uint32_t)sizeof(*k));
    int32_t sel = app->lp_sel;
    int ab = (app->lp_ab_orig != 0);
    k->look_hash = (sel > 0 && sel < LP_TOTAL_ITEMS && !ab)
                 ? pr31_fnv1a_str(app->look_names[sel], 32) : 0u;
    k->tel_shutter_num = app->tel_shutter_num;
    k->tel_shutter_den = app->tel_shutter_den;
    k->tel_fnum100 = app->tel_fnum100;
    k->tel_iso = app->tel_iso;
    k->tel_wb_kelvin = app->tel_wb_kelvin;
    k->tel_batt = app->tel_batt;
    k->lp_sel = (sel > 0) ? sel : 0;
    k->frame_guide = (app->frame_guide > GUIDE_OFF && app->frame_guide < GUIDE_COUNT)
                   ? (int8_t)app->frame_guide : 0;
    k->matte_dim = (int8_t)(app->matte_dim != 0);
    k->center_mark = (app->center_mark >= 1 && app->center_mark <= 3)
                   ? (int8_t)app->center_mark : 0;
    k->fc_mode = (int8_t)(app->fc_mode > 0);
    k->venc_bitrate = (app->venc_bitrate == 2) ? 2 : ((app->venc_bitrate == 1) ? 1 : 0);
    k->venc_422 = (int8_t)(app->venc_422 != 0);
    k->lock_mask = (int8_t)(((app->tel_awbl_active || app->rec_awb_locked) ? 1 : 0) |
                            ((app->tel_ael_active  || app->rec_ae_locked)  ? 2 : 0));
    k->tel_iso_auto = (int8_t)(app->tel_iso_auto != 0);
    k->tel_wb_mode = (app->tel_wb_mode >= 1 && app->tel_wb_mode <= 14) ? (int8_t)app->tel_wb_mode : 0;
    k->rec_lock_mode = (app->rec_lock_mode >= 1 && app->rec_lock_mode <= 3)
                     ? (int8_t)app->rec_lock_mode : (int8_t)(app->rec_lock_mode ? 4 : 0);
    k->lp_ab_orig = (int8_t)ab;
}
"""


def _inject_pr31_into_state_h(src: str) -> str:
    if "struct cine_big6_key" in src:
        return src
    src = src.replace(
        "struct cine_app {",
        PR31_STATE_STRUCTS + "\nstruct cine_app {",
        1,
    )
    anchor = "    int32_t   rec_awb_locked;  /* 1 if WE locked AWB on REC start */"
    if anchor not in src:
        raise RuntimeError("Missing rec_awb_locked anchor in cine_state.h")
    return src.replace(anchor, PR31_STATE_FIELDS, 1)


def _inject_pr31_into_menu_c(src: str) -> str:
    if "big6_build_key" in src or "pr31_big6_build_key" in src:
        return src
    src = src.replace(
        "void cine_menu_render(struct cine_app *app) {\n    struct ui_ctx *ui = &app->ui;",
        "void cine_menu_render(struct cine_app *app) {\n    struct ui_ctx *ui = &app->ui;\n"
        "    app->big6_valid = 0u;\n    app->hud_valid = 0u;",
        1,
    )
    b6_hdr = "void cine_big6_render(struct cine_app *app) {\n    struct ui_ctx *ui = &app->ui;\n    ui_begin_frame(ui);"
    b6_repl = (
        PR31_MENU_HELPERS
        + "\nvoid cine_big6_render(struct cine_app *app) {\n"
        "    struct ui_ctx *ui = &app->ui;\n"
        "    app->hud_valid = 0u;\n"
        "    int exp_p = (app->cm_item >= 0 && app->cm_item <= 5) ? 43 : 42;\n"
        "    int vu_b = (app->cm_item >= 0 && app->cm_item <= 2) ? 10 : 9;\n"
        "    struct cine_big6_key bkey;\n"
        "    pr31_big6_build_key(app, &bkey);\n"
        "    uint16_t nm[2] = { pr31_calc_vu(app->tel_audio_l, app->tel_audio_pk_l),\n"
        "                       pr31_calc_vu(app->tel_audio_r, app->tel_audio_pk_r) };\n"
        "    if (app->big6_valid && ui->used_panels == exp_p && ui->used_labels == 21 &&\n"
        "        osd_str_eq(ui->label_cache[0], \"Bitrate\") &&\n"
        "        pr31_bytes_eq(&app->big6_key, &bkey, (uint32_t)sizeof(bkey))) {\n"
        "        int sv = ui->used_panels;\n"
        "        for (int ch = 0; ch < 2; ch++) {\n"
        "            uint16_t df = (uint16_t)(app->big6_vu_mask[ch] ^ nm[ch]);\n"
        "            app->big6_vu_mask[ch] = nm[ch];\n"
        "            for (int s = 0; df != 0u && s < 15; s++, df >>= 1) {\n"
        "                if (!(df & 1u)) continue;\n"
        "                const unsigned char *sc = kOsdColVuOff;\n"
        "                if ((nm[ch] >> s) & 1u) {\n"
        "                    sc = (s >= 13) ? CINE_COL_RED : ((s >= 10) ? CINE_COL_AMBER : kOsdColNeonGrn);\n"
        "                }\n"
        "                ui->used_panels = vu_b + ch * 15 + s;\n"
        "                ui_rect(ui, 570 + ch * 24, 260 - s * 5, 16, 3, sc, 0, 0);\n"
        "            }\n"
        "        }\n"
        "        ui->used_panels = sv;\n"
        "        ui_set_visible(ui, 1);\n"
        "        return;\n"
        "    }\n"
        "    ui_begin_frame(ui);"
    )
    if b6_hdr not in src:
        raise RuntimeError("Missing cine_big6_render header in cine_menu.c")
    src = src.replace(b6_hdr, b6_repl, 1)

    b6_end = "    ui_end_frame(ui);\n    ui_set_visible(ui, 1);\n}\n\n/* =========================================================================\n * Clean Cinema Live View Overlays"
    b6_end_repl = (
        "    ui_end_frame(ui);\n    ui_set_visible(ui, 1);\n"
        "    cine_memcpy(&app->big6_key, &bkey, (uint32_t)sizeof(bkey));\n"
        "    app->big6_vu_mask[0] = nm[0];\n"
        "    app->big6_vu_mask[1] = nm[1];\n"
        "    app->big6_valid = 1u;\n"
        "}\n\n/* =========================================================================\n * Clean Cinema Live View Overlays"
    )
    if b6_end not in src:
        raise RuntimeError("Missing cine_big6_render footer in cine_menu.c")
    src = src.replace(b6_end, b6_end_repl, 1)

    hud_hdr = (
        "    if (!need_hud) {\n"
        "        ui_set_visible(ui, 0);\n"
        "        return;\n"
        "    }\n\n"
        "    ui_begin_frame(ui);"
    )
    hud_repl = (
        "    if (!need_hud) {\n"
        "        app->hud_valid = 0u;\n"
        "        if (ui->layer_visible) ui_set_visible(ui, 0);\n"
        "        return;\n"
        "    }\n"
        "    app->big6_valid = 0u;\n"
        "    int can_fast_hud = (app->rec_tally == 2 && app->tel_is_rec != 0 &&\n"
        "                        !app->dbl_busy && app->dbl_auto_stage <= 0 && !app->dbl_saved_until_ms);\n"
        "    struct cine_hud_key hkey;\n"
        "    if (can_fast_hud) {\n"
        "        pr31_hud_build_key(app, &hkey);\n"
        "        hkey.exp_panels = app->hud_key.exp_panels;\n"
        "        hkey.exp_labels = app->hud_key.exp_labels;\n"
        "        if (app->hud_valid && hkey.exp_labels >= 15u &&\n"
        "            ui->used_panels == (int)hkey.exp_panels &&\n"
        "            ui->used_labels == (int)hkey.exp_labels &&\n"
        "            osd_has_prefix(ui->label_cache[0], \"REC \") &&\n"
        "            pr31_bytes_eq(&app->hud_key, &hkey, (uint32_t)sizeof(hkey))) {\n"
        "            char rbuf[20];\n"
        "            osd_fmt_rec_mmss(rbuf, app->tel_rec_sec);\n"
        "            if (!osd_str_eq(ui->label_cache[0], rbuf)) {\n"
        "                (void)cine_utf8_copy(ui->label_cache[0], 0, 56, rbuf, 55);\n"
        "                ((text_fn)FN_LABEL_SET_TEXT)(ui->labels[0], ui->label_cache[0]);\n"
        "            }\n"
        "            ui_set_visible(ui, 1);\n"
        "            return;\n"
        "        }\n"
        "    }\n"
        "    ui_begin_frame(ui);"
    )
    if hud_hdr not in src:
        raise RuntimeError("Missing cine_hud_render header in cine_menu.c")
    src = src.replace(hud_hdr, hud_repl, 1)

    idx_last = src.rfind("    ui_end_frame(ui);\n    ui_set_visible(ui, 1);\n}")
    if idx_last < 0:
        raise RuntimeError("Missing cine_hud_render footer in cine_menu.c")
    hud_end_repl = (
        "    ui_end_frame(ui);\n    ui_set_visible(ui, 1);\n"
        "    if (can_fast_hud) {\n"
        "        hkey.exp_panels = (uint8_t)ui->used_panels;\n"
        "        hkey.exp_labels = (uint8_t)ui->used_labels;\n"
        "        cine_memcpy(&app->hud_key, &hkey, (uint32_t)sizeof(hkey));\n"
        "        app->hud_rec_lbl = 0u;\n"
        "        app->hud_valid = 1u;\n"
        "    } else {\n"
        "        app->hud_valid = 0u;\n"
        "    }\n"
        "}"
    )
    return src[:idx_last] + hud_end_repl + src[idx_last + len("    ui_end_frame(ui);\n    ui_set_visible(ui, 1);\n}") :]


C_HOST_HARNESS = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include "cine_state.h"
#include "zvc_sd.h"

uint8_t __smod_bss[98304] __attribute__((aligned(16)));
volatile uint32_t g_mock_playback_state = 0u;
static uint32_t g_mock_now_ms = 1000u;
static uint32_t g_mock_tid = 0x1234u;

static uintptr_t g_fake_vtable[44];
static uint64_t  g_fake_ws_sys[8];
static uint64_t  g_fake_infra[8];
static uint64_t  g_fake_layer[8];

struct mock_panel_state {
    float    pos_x, pos_y;
    float    size_w, size_h;
    float    esize_w, esize_h;
    uint8_t  fill[4];
    uint8_t  ecolor[4];
    uint32_t layer_id;
    uint8_t  ctor_ok;
    uint8_t  pad[3];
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
    uint8_t  pad[3];
};

struct mock_gpu_snapshot {
    int32_t  layer_active;
    int32_t  layer_clear;
    int32_t  used_panels;
    int32_t  used_labels;
    struct mock_panel_state panels[UI_MAX_PANELS];
    struct mock_label_state labels[UI_MAX_LABELS];
    char     label_cache[UI_MAX_LABELS][56];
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
    uint64_t layer_move_last;
};

static struct mock_gpu_snapshot g_gpu;
static struct mock_ui_counters  g_cnt;

static int panel_idx_of(void *p) {
    struct ui_ctx *ui = &CINE_APP->ui;
    uintptr_t base = (uintptr_t)&ui->panels[0][0];
    uintptr_t addr = (uintptr_t)p;
    if (addr >= base && addr < base + (uintptr_t)(UI_MAX_PANELS * UI_PANEL_BYTES)) {
        return (int)((addr - base) / UI_PANEL_BYTES);
    }
    return -1;
}

static int label_idx_of(void *l) {
    struct ui_ctx *ui = &CINE_APP->ui;
    uintptr_t base = (uintptr_t)&ui->labels[0][0];
    uintptr_t addr = (uintptr_t)l;
    if (addr >= base && addr < base + (uintptr_t)(UI_MAX_LABELS * UI_LABEL_BYTES)) {
        return (int)((addr - base) / UI_LABEL_BYTES);
    }
    return -1;
}

#pragma clang attribute push(__attribute__((noinline)), apply_to = function)

uint32_t cine_orig_event_push(void *mgr, void *ev, int notify) {
    (void)mgr; (void)ev; (void)notify;
    return 0u;
}

void mock_FN_WIDGET_CTOR(void *w) {
    g_fake_vtable[34] = (uintptr_t)&mock_FN_WGT_ON_ANIMATE;
    *(uintptr_t **)w = &g_fake_vtable[2];
}
void mock_FN_PANEL_CTOR(void *p) {
    int idx = panel_idx_of(p);
    if (idx >= 0) {
        memset(&g_gpu.panels[idx], 0, sizeof(g_gpu.panels[idx]));
        g_gpu.panels[idx].ctor_ok = 1u;
    }
}
void mock_FN_LABEL_CTOR(void *l) {
    int idx = label_idx_of(l);
    if (idx >= 0) {
        memset(&g_gpu.labels[idx], 0, sizeof(g_gpu.labels[idx]));
        g_gpu.labels[idx].ctor_ok = 1u;
    }
}
void mock_FN_WIDGET_SET_LAYER(void *w, const uint32_t *id) {
    int pi = panel_idx_of(w);
    if (pi >= 0) { g_gpu.panels[pi].layer_id = id ? *id : 0u; return; }
    int li = label_idx_of(w);
    if (li >= 0) { g_gpu.labels[li].layer_id = id ? *id : 0u; }
}
void mock_FN_WIDGET_SET_POS(void *w, const float *xy) {
    g_cnt.widget_set_pos++;
    int pi = panel_idx_of(w);
    if (pi >= 0) { g_gpu.panels[pi].pos_x = xy[0]; g_gpu.panels[pi].pos_y = xy[1]; return; }
    int li = label_idx_of(w);
    if (li >= 0) { g_gpu.labels[li].pos_x = xy[0]; g_gpu.labels[li].pos_y = xy[1]; }
}
void mock_FN_WIDGET_SET_COLOR(void *w, const unsigned char *c) {
    g_cnt.widget_set_color++;
    int li = label_idx_of(w);
    if (li >= 0 && c) memcpy(g_gpu.labels[li].col, c, 4);
}
void mock_FN_WIDGET_SET_SCALE(void *w, const float *sc) {
    g_cnt.widget_set_scale++;
    int li = label_idx_of(w);
    if (li >= 0 && sc) { g_gpu.labels[li].scale_x = sc[0]; g_gpu.labels[li].scale_y = sc[1]; }
}
void mock_FN_PANEL_SET_SIZE(void *p, float w, float h) {
    g_cnt.panel_set_size++;
    int pi = panel_idx_of(p);
    if (pi >= 0) { g_gpu.panels[pi].size_w = w; g_gpu.panels[pi].size_h = h; }
}
void mock_FN_PANEL_SET_COLOR(void *p, const unsigned char *c) {
    g_cnt.panel_set_color++;
    int pi = panel_idx_of(p);
    if (pi >= 0 && c) memcpy(g_gpu.panels[pi].fill, c, 4);
}
void mock_FN_PANEL_SET_ESIZE(void *p, float ew, float eh) {
    g_cnt.panel_set_esize++;
    int pi = panel_idx_of(p);
    if (pi >= 0) { g_gpu.panels[pi].esize_w = ew; g_gpu.panels[pi].esize_h = eh; }
}
void mock_FN_PANEL_SET_ECOLOR(void *p, const unsigned char *c) {
    g_cnt.panel_set_ecolor++;
    int pi = panel_idx_of(p);
    if (pi >= 0 && c) memcpy(g_gpu.panels[pi].ecolor, c, 4);
}
void mock_FN_LABEL_SET_SIZE(void *l, float w, float h) {
    g_cnt.label_set_size++;
    int li = label_idx_of(l);
    if (li >= 0) { g_gpu.labels[li].size_w = w; g_gpu.labels[li].size_h = h; }
}
void mock_FN_LABEL_SET_TEXT(void *l, const char *txt) {
    g_cnt.label_set_text++;
    int li = label_idx_of(l);
    if (li >= 0) {
        memset(g_gpu.labels[li].text, 0, sizeof(g_gpu.labels[li].text));
        if (txt) strncpy(g_gpu.labels[li].text, txt, sizeof(g_gpu.labels[li].text) - 1u);
    }
}
void mock_FN_LABEL_SET_HALIGN(void *l, uint32_t a) {
    g_cnt.label_set_halign++;
    int li = label_idx_of(l);
    if (li >= 0) g_gpu.labels[li].halign = a;
}
void mock_FN_LABEL_SET_VALIGN(void *l, uint32_t a) {
    int li = label_idx_of(l);
    if (li >= 0) g_gpu.labels[li].valign = a;
}
void mock_FN_LABEL_SET_FONT(void *l, uint32_t f) {
    *(void **)((uint8_t *)l + 0x1f4u) = (void *)(uintptr_t)0xdeadbeefu;
    int li = label_idx_of(l);
    if (li >= 0) g_gpu.labels[li].font = f;
}
void mock_FN_LAYER_SET_ACTIVE(void *layer, int act) {
    g_cnt.layer_set_active++;
    if (layer == (void *)g_fake_layer) g_gpu.layer_active = act ? 1 : 0;
}
void mock_FN_LAYER_SET_CLEAR(void *layer, int clr) {
    if (layer == (void *)g_fake_layer) g_gpu.layer_clear = clr ? 1 : 0;
}
void mock_FN_WGT_SET_ANIMATE(void *w, int on) { (void)w; (void)on; }
void mock_FN_WGT_ON_ANIMATE(void *w) { (void)w; }
void mock_FN_LAYER_MOVE_LAST(void *layer) { (void)layer; g_cnt.layer_move_last++; }
uint32_t mock_FN_ID_GEN(const char *name) {
    uint32_t h = 2166136261u;
    if (name) while (*name) { h ^= (uint8_t)*name++; h *= 16777619u; }
    return h ? h : 1u;
}
void *mock_FN_WS_GET_INSTANCE(void) { return (void *)g_fake_ws_sys; }
void *mock_FN_WS_CREATE_LAYER(void *sys, const uint32_t *id) {
    (void)sys;
    static uint64_t s_tick_layer[4];
    if (id && *id == mock_FN_ID_GEN("CINE_A7C_V3_UI")) return (void *)g_fake_layer;
    return (void *)s_tick_layer;
}
void *mock_FN_WS_GET_LAYER(void *sys, const uint32_t *id) { (void)sys; (void)id; return 0; }
void *mock_FN_WS_DESTROY_LAYER(void *sys, const uint32_t *id) { (void)sys; (void)id; return 0; }
void mock_FN_LABEL_DTOR(void *l) {
    int li = label_idx_of(l);
    if (li >= 0) g_gpu.labels[li].ctor_ok = 0u;
}
void mock_FN_PANEL_DTOR(void *p) {
    int pi = panel_idx_of(p);
    if (pi >= 0) g_gpu.panels[pi].ctor_ok = 0u;
}
void mock_FN_WIDGET_DTOR(void *w) { (void)w; }
void mock_FN_WS_MOUSE_POS(const void *sys, unsigned char idx, short *x, short *y) {
    (void)sys; (void)idx; if (x) *x = 32767; if (y) *y = 32767;
}
int mock_FN_WS_MOUSE_STATE(const void *sys, unsigned char idx, unsigned char b) {
    (void)sys; (void)idx; (void)b; return 0;
}
void *mock_FN_INFRA_GET_INST(void) { return (void *)g_fake_infra; }
int mock_FN_INFRA_EVENT_STAT(void *inst, int a, int b, void *out) {
    (void)inst; (void)a; (void)b; (void)out; return -1;
}
void mock_FN_DATA_SERVICE_READ(int a, void *out) { (void)a; (void)out; }
int mock_FN_VM_GET_INFO(int a, int b, void *c, const void *d) {
    (void)a; (void)b; (void)c; (void)d; return -1;
}
int mock_FN_VM_GET_INFO_STR(const char *a, int b, void *c, const void *d) {
    (void)a; (void)b; (void)c; (void)d; return -1;
}
int mock_FN_VM_OPEN_VIEW(int a, int b) { (void)a; (void)b; return 0; }
int mock_FN_VM_OPEN_VIEW_STR(const char *a, int b) { (void)a; (void)b; return 0; }
void mock_FN_PLIST_CTOR(void *p, uint32_t n) { (void)p; (void)n; }
int mock_FN_PLIST_ADD(void *p, unsigned long k, void *v) { (void)p; (void)k; (void)v; return 0; }
void *mock_FN_PLIST_GET(const void *p, uint32_t a, uint32_t b) { (void)p; (void)a; (void)b; return 0; }
void mock_FN_PLIST_DTOR(void *p) { (void)p; }
void mock_FN_VDFCH_CTOR(void *p, uint16_t a) { (void)p; (void)a; }
void mock_FN_VDFCH_DTOR(void *p) { (void)p; }
int mock_FN_VDFCH_SET_PCOLOR(void *p, const void *c) { (void)p; (void)c; return 0; }
void mock_FN_VDF_PCOLOR_CTOR(void *p) { (void)p; }
void mock_FN_CIMG_CTOR(void *p) { (void)p; }
void mock_FN_CIMG_DTOR(void *p) { (void)p; }
void mock_FN_CIMG_SET_SIZE(void *p, float w, float h) { (void)p; (void)w; (void)h; }
void mock_FN_CIMG_INIT_DATA(void *p) { (void)p; }
void *mock_FN_IMGDATA_GET_GFX(void *p) { (void)p; return 0; }
uint32_t mock_FN_IMGDATA_GET_RES(void *p) { (void)p; return 0u; }
void *mock_FN_GFX_GET_INTERNAL(void *p) { (void)p; return 0; }
int mock_FN_GRM_LOCK_WRITE(void *bmp, int rect, void **out) { (void)bmp; (void)rect; if (out) *out = 0; return -1; }
int mock_FN_GRM_UNLOCK_WRITE(void *bmp) { (void)bmp; return 0; }
int mock_FN_GRM_ROW_PIXELS(void *bmp, uint32_t *out) { (void)bmp; if (out) *out = 0; return 0; }
int mock_FN_BMP_ROW_BYTES(void *bmp, int16_t *out) { (void)bmp; if (out) *out = 0; return 0; }
int mock_FN_GRM_CREATE(void *a, int16_t w, int16_t h, int32_t f, int32_t y, int16_t sw, int16_t sh, void **out, int32_t o, int32_t p) {
    (void)a; (void)w; (void)h; (void)f; (void)y; (void)sw; (void)sh; (void)o; (void)p;
    if (out) *out = 0;
    return -1;
}
int mock_FN_GRM_DESTROY(void *bmp) { (void)bmp; return 0; }
void mock_FN_CIMG_BLIT(void *w, void *s, void *d, int32_t a) { (void)w; (void)s; (void)d; (void)a; }
void mock_FN_SPRITE_SET_RES(void *sp, uint32_t r, uint32_t f) { (void)sp; (void)r; (void)f; }
void mock_FN_SPRITE_REFRESH(void *sp) { (void)sp; }
int mock_FN_BKUP_READ(int id, void *out) { (void)id; (void)out; return -1; }

long mock_cine_sc(long nr, long a0, long a1, long a2) {
    if (nr == 263 && a1) {
        struct cine_timespec *ts = (struct cine_timespec *)(uintptr_t)a1;
        ts->tv_sec = (long)(g_mock_now_ms / 1000u);
        ts->tv_nsec = (long)((g_mock_now_ms % 1000u) * 1000000u);
        return 0;
    }
    if (nr == 224) return (long)g_mock_tid;
    if (nr == 5) return 19;
    if (nr == 4) {
        if ((uint32_t)a0 == ZVC_FD_CATALOG || (uint32_t)a0 == ZVC_FD_LOAD || (uint32_t)a0 == ZVC_FD_APPLY) {
            return 0;
        }
        return a2;
    }
    if (nr == 6) return 0;
    return -1;
}

long mock_zsd_sc(long nr, long a0, long a1, long a2, long a3, long a4) {
    (void)nr; (void)a0; (void)a1; (void)a2; (void)a3; (void)a4;
    return -1;
}
void *mock_zsd_mmap_anon(uint32_t bytes) { return calloc(1u, bytes); }
void mock_zsd_munmap_anon(void *ptr, uint32_t bytes) { (void)bytes; free(ptr); }
int mock_zsd_fsys_resolve(struct zvc_fsys_api *api) { (void)api; return -1; }
long mock_sc6(long nr, long a0, long a1, long a2, long a3, long a4, long a5) {
    (void)nr; (void)a0; (void)a1; (void)a2; (void)a3; (void)a4; (void)a5;
    return -1;
}

#pragma clang attribute pop

extern int cine_life(int on);

int harness_boot(void) {
    memset(__smod_bss, 0, sizeof(__smod_bss));
    memset(&g_gpu, 0, sizeof(g_gpu));
    memset(&g_cnt, 0, sizeof(g_cnt));
    g_mock_playback_state = 0u;
    g_mock_now_ms = 1000u;
    return cine_life(1);
}

void harness_clear_counters(void) {
    memset(&g_cnt, 0, sizeof(g_cnt));
}

uint64_t harness_setter_calls(void) {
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

uint64_t harness_pos_calls(void)        { return g_cnt.widget_set_pos; }
uint64_t harness_panel_size_calls(void) { return g_cnt.panel_set_size; }
uint64_t harness_panel_col_calls(void)  { return g_cnt.panel_set_color; }
uint64_t harness_label_col_calls(void)  { return g_cnt.widget_set_color; }
uint64_t harness_label_txt_calls(void)  { return g_cnt.label_set_text; }
uint64_t harness_layer_act_calls(void)  { return g_cnt.layer_set_active; }

uint32_t harness_ui_ctx_sizeof(void) {
    return (uint32_t)sizeof(struct ui_ctx);
}

uint32_t harness_has_pr31_keys(void) {
#ifdef HAVE_PR31_KEYS
    return 1u;
#else
    return 0u;
#endif
}

uint32_t harness_snapshot_bytes(void) {
    return (uint32_t)sizeof(g_gpu);
}

void harness_copy_snapshot(void *dst) {
    g_gpu.used_panels = CINE_APP->ui.used_panels;
    g_gpu.used_labels = CINE_APP->ui.used_labels;
    memcpy(g_gpu.label_cache, CINE_APP->ui.label_cache, sizeof(g_gpu.label_cache));
    memcpy(dst, &g_gpu, sizeof(g_gpu));
}

void harness_config_big6(
    int32_t cm_item, int32_t venc_br, int32_t venc_422, int32_t rec_lock,
    int32_t lp_sel, int32_t lp_ab,
    int32_t is_rec, int32_t rec_sec, int32_t sh_num, int32_t sh_den,
    int32_t fnum100, int32_t iso, int32_t iso_auto, int32_t wb_mode, int32_t wb_k,
    int32_t batt, int32_t mov_fmt, int32_t mov_fps, int32_t mov_br, int32_t mov_pal,
    int32_t aud_l, int32_t aud_r, int32_t pk_l, int32_t pk_r
) {
    struct cine_app *a = CINE_APP;
    a->active_view = CINE_VIEW_BIG6;
    a->cm_item = cm_item;
    a->venc_bitrate = venc_br;
    a->venc_422 = venc_422;
    a->rec_lock_mode = rec_lock;
    a->lp_sel = lp_sel;
    a->lp_ab_orig = lp_ab;
    a->tel_is_rec = is_rec;
    a->tel_rec_sec = rec_sec;
    a->tel_shutter_num = sh_num;
    a->tel_shutter_den = sh_den;
    a->tel_fnum100 = fnum100;
    a->tel_iso = iso;
    a->tel_iso_auto = iso_auto;
    a->tel_wb_mode = wb_mode;
    a->tel_wb_kelvin = wb_k;
    a->tel_batt = batt;
    a->tel_mov_fmt = mov_fmt;
    a->tel_mov_fps = mov_fps;
    a->tel_mov_br = mov_br;
    a->tel_mov_pal = mov_pal;
    a->tel_audio_l = aud_l;
    a->tel_audio_r = aud_r;
    a->tel_audio_pk_l = pk_l;
    a->tel_audio_pk_r = pk_r;
}

void harness_config_hud(
    int32_t playback, int32_t suppressed,
    int32_t guide, int32_t matte, int32_t center_mk, int32_t rec_tally, int32_t fc_mode,
    int32_t venc_br, int32_t venc_422, int32_t rec_lock,
    int32_t awbl, int32_t ael, int32_t rec_awb_l, int32_t rec_ae_l,
    int32_t is_rec, int32_t rec_sec,
    int32_t sh_num, int32_t sh_den, int32_t fnum100, int32_t iso, int32_t iso_auto,
    int32_t wb_mode, int32_t wb_k, int32_t batt,
    int32_t lp_sel, int32_t lp_ab,
    int32_t dbl_busy, int32_t dbl_pct, int32_t dbl_auto_stage, uint32_t dbl_saved_until
) {
    struct cine_app *a = CINE_APP;
    a->active_view = CINE_VIEW_NONE;
    a->playback_active = (uint32_t)playback;
    a->hud_suppressed = (uint32_t)suppressed;
    a->frame_guide = guide;
    a->matte_dim = matte;
    a->center_mark = center_mk;
    a->rec_tally = rec_tally;
    a->fc_mode = fc_mode;
    a->venc_bitrate = venc_br;
    a->venc_422 = venc_422;
    a->rec_lock_mode = rec_lock;
    a->tel_awbl_active = awbl;
    a->tel_ael_active = ael;
    a->rec_awb_locked = rec_awb_l;
    a->rec_ae_locked = rec_ae_l;
    a->tel_is_rec = is_rec;
    a->tel_rec_sec = rec_sec;
    a->tel_shutter_num = sh_num;
    a->tel_shutter_den = sh_den;
    a->tel_fnum100 = fnum100;
    a->tel_iso = iso;
    a->tel_iso_auto = iso_auto;
    a->tel_wb_mode = wb_mode;
    a->tel_wb_kelvin = wb_k;
    a->tel_batt = batt;
    a->lp_sel = lp_sel;
    a->lp_ab_orig = lp_ab;
    a->dbl_busy = dbl_busy;
    a->dbl_pct = dbl_pct;
    a->dbl_auto_stage = dbl_auto_stage;
    a->dbl_saved_until_ms = dbl_saved_until;
}

void harness_mutate_look_name(int32_t slot, const char *name) {
    if (slot < 0 || slot >= LP_TOTAL_ITEMS) return;
    memset(CINE_APP->look_names[slot], 0, 32u);
    if (name) strncpy(CINE_APP->look_names[slot], name, 31u);
}

void harness_mutate_dbl_names(const char *name_a, const char *out_name) {
    if (name_a) {
        memset(CINE_APP->dbl_name_a, 0, sizeof(CINE_APP->dbl_name_a));
        strncpy(CINE_APP->dbl_name_a, name_a, sizeof(CINE_APP->dbl_name_a) - 1u);
    }
    if (out_name) {
        memset(CINE_APP->dbl_out_name, 0, sizeof(CINE_APP->dbl_out_name));
        strncpy(CINE_APP->dbl_out_name, out_name, sizeof(CINE_APP->dbl_out_name) - 1u);
    }
}

void harness_corrupt_label0_font(int zero_gpu_label0) {
    memset(CINE_APP->ui.labels[0] + 0x2b4u, 0, 4u);
    if (zero_gpu_label0) {
        g_gpu.labels[0].pos_x = 0.0f;
        g_gpu.labels[0].pos_y = 0.0f;
        g_gpu.labels[0].size_w = 0.0f;
        g_gpu.labels[0].size_h = 0.0f;
        g_gpu.labels[0].scale_x = 0.0f;
        g_gpu.labels[0].scale_y = 0.0f;
        g_gpu.labels[0].halign = 0u;
        memset(g_gpu.labels[0].col, 0, 4u);
        memset(g_gpu.labels[0].text, 0, sizeof(g_gpu.labels[0].text));
    }
}

void harness_corrupt_pr31_label0_cache(void) {
    memset(CINE_APP->ui.labels[0], 0, UI_LABEL_BYTES);
    CINE_APP->ui.label_cache[0][0] = '\0';
    uint32_t font_id = FONT_SONY_CJK;
    memcpy(CINE_APP->ui.labels[0] + 0x2b4u, &font_id, sizeof(font_id));
}

void harness_restore_label0_font(void) {
    uint32_t font_id = FONT_SONY_CJK;
    memcpy(CINE_APP->ui.labels[0] + 0x2b4u, &font_id, sizeof(font_id));
}

int harness_reinit_ui(void) {
    ui_teardown(&CINE_APP->ui);
    return ui_init(&CINE_APP->ui, CINE_APP->ws_sys, "CINE_A7C_V3_UI");
}

void harness_hide_ui_layer(void) {
    ui_set_visible(&CINE_APP->ui, 0);
}

void harness_render_big6(void) { CINE_APP->active_view = CINE_VIEW_BIG6; cine_big6_render(CINE_APP); }
void harness_render_hud(void)  { CINE_APP->active_view = CINE_VIEW_NONE; cine_hud_render(CINE_APP); }
void harness_render_menu(void) { CINE_APP->active_view = CINE_VIEW_MENU; cine_menu_render(CINE_APP); }
void harness_render_lp(void)   { CINE_APP->active_view = CINE_VIEW_PICKER; cine_lp_render(CINE_APP); }
void harness_render_dbl(int prev) {
    CINE_APP->active_view = prev ? CINE_VIEW_DBL_PREV : CINE_VIEW_DOUBLE;
    cine_dbl_render(CINE_APP);
}

/* ---------------- Tight C Benchmark Loops (1,200 frames per round) ---------------- */

void harness_bench_big6_live_shoot(uint32_t frames) {
    struct cine_app *a = CINE_APP;
    static const int32_t kIsos[6] = { 640, 800, 1250, 1600, 3200, 6400 };
    static const int32_t kIris[6] = { 140, 180, 200, 280, 400, 560 };
    a->active_view = CINE_VIEW_BIG6;
    a->cm_item = 0;
    a->venc_bitrate = 2;
    a->venc_422 = 1;
    a->rec_lock_mode = 3;
    a->lp_sel = 2;
    a->lp_ab_orig = 0;
    a->tel_is_rec = 1;
    a->tel_rec_sec = 0;
    a->tel_shutter_num = 1;
    a->tel_shutter_den = 48;
    a->tel_fnum100 = 180;
    a->tel_iso = 800;
    a->tel_iso_auto = 0;
    a->tel_wb_mode = 14;
    a->tel_wb_kelvin = 5600;
    a->tel_batt = 86;
    a->tel_mov_fmt = 11;
    a->tel_mov_fps = 3;
    a->tel_mov_br = 14;
    a->tel_mov_pal = 1;
    a->tel_audio_l = 6;
    a->tel_audio_r = 7;
    a->tel_audio_pk_l = 11;
    a->tel_audio_pk_r = 12;
    cine_big6_render(a);
    memset(&g_cnt, 0, sizeof(g_cnt));

    for (uint32_t f = 0u; f < frames; f++) {
        a->tel_audio_l = (int32_t)((f * 3u + 1u) % 15u);
        a->tel_audio_r = (int32_t)((f * 5u + 4u) % 15u);
        a->tel_audio_pk_l = (a->tel_audio_l > 11) ? a->tel_audio_l : 11;
        a->tel_audio_pk_r = (a->tel_audio_r > 12) ? a->tel_audio_r : 12;
        if ((f % 30u) == 29u) a->tel_rec_sec++;
        if ((f % 10u) == 5u)  a->cm_item = (int32_t)((f / 10u) % 3u);
        if ((f % 12u) == 3u)  a->tel_iso = kIsos[(f / 12u) % 6u];
        if ((f % 15u) == 7u)  a->tel_fnum100 = kIris[(f / 15u) % 6u];
        if ((f % 20u) == 9u)  a->tel_wb_kelvin = 3200 + (int32_t)(((f / 20u) % 8u) * 300u);
        cine_big6_render(a);
    }
}

void harness_bench_mini_hud_live_exposure(uint32_t frames) {
    struct cine_app *a = CINE_APP;
    static const int32_t kIsos[6] = { 400, 800, 1600, 2500, 3200, 6400 };
    static const int32_t kIris[6] = { 140, 200, 280, 400, 560, 800 };
    static const int32_t kShDen[5] = { 48, 50, 60, 100, 120 };
    a->active_view = CINE_VIEW_NONE;
    a->playback_active = 0u;
    a->hud_suppressed = 0u;
    a->frame_guide = GUIDE_239;
    a->matte_dim = 1;
    a->center_mark = 3;
    a->rec_tally = 2;
    a->fc_mode = 0;
    a->venc_bitrate = 2;
    a->venc_422 = 1;
    a->rec_lock_mode = 3;
    a->tel_awbl_active = 1;
    a->tel_ael_active = 1;
    a->tel_is_rec = 1;
    a->tel_rec_sec = 0;
    a->tel_shutter_num = 1;
    a->tel_shutter_den = 48;
    a->tel_fnum100 = 200;
    a->tel_iso = 800;
    a->tel_iso_auto = 1;
    a->tel_wb_mode = 14;
    a->tel_wb_kelvin = 5500;
    a->tel_batt = 84;
    a->lp_sel = 1;
    a->lp_ab_orig = 0;
    a->dbl_busy = 0;
    a->dbl_auto_stage = 0;
    a->dbl_saved_until_ms = 0u;
    cine_hud_render(a);
    memset(&g_cnt, 0, sizeof(g_cnt));

    for (uint32_t f = 0u; f < frames; f++) {
        if ((f & 3u) == 0u)  a->tel_rec_sec++;
        if ((f % 3u) == 1u)  a->tel_fnum100 = kIris[(f / 3u) % 6u];
        if ((f % 5u) == 2u)  a->tel_iso = kIsos[(f / 5u) % 6u];
        if ((f % 7u) == 3u)  a->tel_shutter_den = kShDen[(f / 7u) % 5u];
        if ((f % 11u) == 4u) a->tel_wb_kelvin = 3200 + (int32_t)(((f / 11u) % 9u) * 250u);
        if ((f % 40u) == 39u) a->tel_batt = 84 - (int32_t)((f / 40u) % 30u);
        cine_hud_render(a);
    }
}

void harness_bench_hud_fc_autodbl_sweep(uint32_t frames) {
    struct cine_app *a = CINE_APP;
    a->active_view = CINE_VIEW_NONE;
    a->playback_active = 0u;
    a->hud_suppressed = 0u;
    a->frame_guide = GUIDE_239;
    a->matte_dim = 1;
    a->center_mark = 3;
    a->rec_tally = 3;
    a->tel_is_rec = 1;
    a->fc_mode = 2; /* S-Log3 15-step IRE False Color legend active */
    a->dbl_busy = 1;
    a->dbl_pct = 0;
    a->dbl_auto_stage = 0;
    a->dbl_saved_until_ms = 0u;
    cine_hud_render(a);
    memset(&g_cnt, 0, sizeof(g_cnt));

    for (uint32_t f = 0u; f < frames; f++) {
        a->dbl_pct = (int32_t)((f % 100u) + 1u);
        cine_hud_render(a);
    }
}

void harness_bench_idempotent_steady_ticks(uint32_t frames) {
    struct cine_app *a = CINE_APP;
    a->active_view = CINE_VIEW_BIG6;
    a->cm_item = 1;
    a->tel_is_rec = 1;
    a->tel_rec_sec = 42;
    a->tel_audio_l = 8;
    a->tel_audio_r = 8;
    a->tel_audio_pk_l = 12;
    a->tel_audio_pk_r = 12;
    cine_big6_render(a);
    memset(&g_cnt, 0, sizeof(g_cnt));

    for (uint32_t f = 0u; f < frames; f++) {
        cine_big6_render(a);
    }
}

void harness_bench_heavy_all_field_churn(uint32_t frames) {
    struct cine_app *a = CINE_APP;
    a->active_view = CINE_VIEW_BIG6;
    a->cm_item = 3;
    a->lp_sel = 1;
    a->lp_ab_orig = 0;
    cine_big6_render(a);
    memset(&g_cnt, 0, sizeof(g_cnt));

    for (uint32_t f = 0u; f < frames; f++) {
        a->cm_item = 3 + (int32_t)(f % 3u);
        a->tel_rec_sec = (int32_t)f;
        a->tel_iso = 400 + (int32_t)((f % 16u) * 200u);
        a->tel_shutter_den = 24 + (int32_t)((f % 10u) * 24u);
        a->tel_shutter_num = 1;
        a->tel_fnum100 = 140 + (int32_t)((f % 12u) * 40u);
        a->tel_wb_mode = 14;
        a->tel_wb_kelvin = 3000 + (int32_t)((f % 20u) * 150u);
        a->tel_audio_l = (int32_t)((f * 7u) % 15u);
        a->tel_audio_r = (int32_t)((f * 11u + 3u) % 15u);
        a->tel_audio_pk_l = 14;
        a->tel_audio_pk_r = 14;
        cine_big6_render(a);
    }
}

void harness_bench_big6_band_flip(uint32_t frames) {
    struct cine_app *a = CINE_APP;
    a->active_view = CINE_VIEW_BIG6;
    a->cm_item = 1;
    cine_big6_render(a);
    memset(&g_cnt, 0, sizeof(g_cnt));

    for (uint32_t f = 0u; f < frames; f++) {
        a->cm_item = (f & 1u) ? 1 : 4; /* Top-3 (band 1) <-> Bot-3 (band 2) flip */
        cine_big6_render(a);
    }
}
"""


def _build_firmware_shared_lib(
    work_dir: Path,
    *,
    mode: str,
) -> ctypes.CDLL:
    """
    mode:
      - 'stock': pure b3fcd71 baseline across all headers & C sources
      - 'branch_main': branch firmware with stock ui_cine.h/c (OSD_UI_HAS_SHADOW == 0)
      - 'branch_stacked': branch firmware stacked with PR 21 shadow ui_ctx + PR 31 render keys
    """
    inc_dir = work_dir / "include"
    src_dir = work_dir / "src"
    inc_dir.mkdir(parents=True, exist_ok=True)
    src_dir.mkdir(parents=True, exist_ok=True)

    for hdr_path in sorted(FW_INC_DIR.iterdir()):
        if not hdr_path.is_file() or hdr_path.suffix != ".h":
            continue
        rel = f"firmware_src/include/{hdr_path.name}"
        if mode == "stock":
            raw = _git_show_stock(rel)
        elif hdr_path.name == "ui_cine.h":
            live_ui_h = hdr_path.read_text(encoding="utf-8")
            if mode == "branch_stacked":
                raw = live_ui_h if "ui_panel_shadow" in live_ui_h else SHADOW_UI_CINE_H
            else:
                raw = _git_show_stock(rel)
        elif hdr_path.name == "cine_state.h" and mode == "branch_stacked":
            raw = _inject_pr31_into_state_h(hdr_path.read_text(encoding="utf-8"))
        else:
            raw = hdr_path.read_text(encoding="utf-8")

        if hdr_path.name == "a7c_fw203.h":
            raw = _adapt_a7c_fw203_for_host(raw)
        elif hdr_path.name == "zvc_sd.h":
            raw = _adapt_zvc_sd_for_host(raw)
        elif hdr_path.name == "dbl_fsys.h":
            raw = _adapt_dbl_fsys_for_host(raw)
        elif hdr_path.name == "dbl_jpeg.h":
            raw = raw.replace('__attribute__((optimize("O2")))', "")
        (inc_dir / hdr_path.name).write_text(raw, encoding="utf-8")

    has_pr31 = "struct cine_big6_key" in (inc_dir / "cine_state.h").read_text(encoding="utf-8")

    c_files: list[str] = []
    for unit in FW_C_UNITS:
        rel = f"firmware_src/src/{unit}"
        if mode == "stock":
            raw = _git_show_stock(rel)
        elif unit == "ui_cine.c":
            live_ui_h = (FW_INC_DIR / "ui_cine.h").read_text(encoding="utf-8")
            if mode == "branch_stacked":
                raw = (
                    (FW_SRC_DIR / unit).read_text(encoding="utf-8")
                    if "ui_panel_shadow" in live_ui_h
                    else SHADOW_UI_CINE_C
                )
            else:
                raw = _git_show_stock(rel)
        elif unit == "cine_menu.c" and mode == "branch_stacked":
            raw = _inject_pr31_into_menu_c((FW_SRC_DIR / unit).read_text(encoding="utf-8"))
        else:
            raw = (FW_SRC_DIR / unit).read_text(encoding="utf-8")

        if unit == "cine_double.c":
            raw = _adapt_sc6_for_host(raw, "dbl_sc6")
        elif unit == "cine_falsecolor.c":
            raw = _adapt_sc6_for_host(raw, "fc_sc6")
        elif unit == "cine_ogtag.c":
            raw = _adapt_sc6_for_host(raw, "ogt_sc6")

        out_c = src_dir / unit
        out_c.write_text(raw, encoding="utf-8")
        c_files.append(str(out_c))

    harness_c = src_dir / "host_harness.c"
    harness_c.write_text(C_HOST_HARNESS, encoding="utf-8")
    c_files.append(str(harness_c))

    out_lib = work_dir / f"libfw_big6_hud_{mode}{_shared_ext()}"
    cc = _find_host_cc()
    cmd = [
        cc,
        "-O2",
        "-std=c11",
        "-shared",
        "-fPIC",
        "-Wall",
        "-Wextra",
        "-Wno-unused-parameter",
        "-Wno-unused-function",
        "-DA7C_FW_203=1",
        *([ "-DHAVE_PR31_KEYS=1" ] if has_pr31 else []),
        f"-I{inc_dir}",
        *c_files,
        "-o",
        str(out_lib),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"Host shared library build ({mode}) failed:\n{r.stderr}")

    lib = ctypes.CDLL(str(out_lib))
    lib.harness_boot.argtypes = []
    lib.harness_boot.restype = ctypes.c_int
    lib.harness_clear_counters.argtypes = []
    lib.harness_clear_counters.restype = None

    for fn_u64 in (
        "harness_setter_calls",
        "harness_pos_calls",
        "harness_panel_size_calls",
        "harness_panel_col_calls",
        "harness_label_col_calls",
        "harness_label_txt_calls",
        "harness_layer_act_calls",
    ):
        getattr(lib, fn_u64).argtypes = []
        getattr(lib, fn_u64).restype = ctypes.c_uint64

    for fn_u32 in (
        "harness_ui_ctx_sizeof",
        "harness_has_pr31_keys",
        "harness_snapshot_bytes",
    ):
        getattr(lib, fn_u32).argtypes = []
        getattr(lib, fn_u32).restype = ctypes.c_uint32

    lib.harness_copy_snapshot.argtypes = [ctypes.c_void_p]
    lib.harness_copy_snapshot.restype = None

    lib.harness_config_big6.argtypes = [ctypes.c_int32] * 24
    lib.harness_config_big6.restype = None
    lib.harness_config_hud.argtypes = [ctypes.c_int32] * 29 + [ctypes.c_uint32]
    lib.harness_config_hud.restype = None

    lib.harness_mutate_look_name.argtypes = [ctypes.c_int32, ctypes.c_char_p]
    lib.harness_mutate_look_name.restype = None
    lib.harness_mutate_dbl_names.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    lib.harness_mutate_dbl_names.restype = None
    lib.harness_corrupt_label0_font.argtypes = [ctypes.c_int]
    lib.harness_corrupt_label0_font.restype = None
    lib.harness_corrupt_pr31_label0_cache.argtypes = []
    lib.harness_corrupt_pr31_label0_cache.restype = None
    lib.harness_restore_label0_font.argtypes = []
    lib.harness_restore_label0_font.restype = None
    lib.harness_reinit_ui.argtypes = []
    lib.harness_reinit_ui.restype = ctypes.c_int
    lib.harness_hide_ui_layer.argtypes = []
    lib.harness_hide_ui_layer.restype = None

    for fn_v in (
        "harness_render_big6",
        "harness_render_hud",
        "harness_render_menu",
        "harness_render_lp",
    ):
        getattr(lib, fn_v).argtypes = []
        getattr(lib, fn_v).restype = None
    lib.harness_render_dbl.argtypes = [ctypes.c_int]
    lib.harness_render_dbl.restype = None

    for fn_bench in (
        "harness_bench_big6_live_shoot",
        "harness_bench_mini_hud_live_exposure",
        "harness_bench_hud_fc_autodbl_sweep",
        "harness_bench_idempotent_steady_ticks",
        "harness_bench_heavy_all_field_churn",
        "harness_bench_big6_band_flip",
    ):
        getattr(lib, fn_bench).argtypes = [ctypes.c_uint32]
        getattr(lib, fn_bench).restype = None

    return lib


def _interleaved_21_rounds(
    fn_before,
    fn_after,
    rounds: int = 21,
    warmup: int = 3,
) -> tuple[list[float], list[float]]:
    for _ in range(warmup):
        fn_before()
        fn_after()
    b_samples: list[float] = []
    a_samples: list[float] = []
    for r in range(rounds):
        if (r & 1) == 0:
            t0 = time.perf_counter_ns()
            fn_before()
            t1 = time.perf_counter_ns()
            fn_after()
            t2 = time.perf_counter_ns()
            b_samples.append((t1 - t0) / 1e6)
            a_samples.append((t2 - t1) / 1e6)
        else:
            t0 = time.perf_counter_ns()
            fn_after()
            t1 = time.perf_counter_ns()
            fn_before()
            t2 = time.perf_counter_ns()
            a_samples.append((t1 - t0) / 1e6)
            b_samples.append((t2 - t1) / 1e6)
    return b_samples, a_samples


def _summary_stats(samples: list[float]) -> tuple[float, float, float, float]:
    s = sorted(samples)
    med = statistics.median(s)
    q1 = s[len(s) // 4]
    q3 = s[(3 * len(s)) // 4]
    return med, (q3 - q1), s[0], s[-1]


class TestFirmwareBig6HudLiveDiff(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory[str]
    stock: ctypes.CDLL
    branch_main: ctypes.CDLL
    branch_stacked: ctypes.CDLL
    snap_bytes: int

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="abaycine_big6_hud_live_diff_")
        root = Path(cls._tmpdir.name)
        cls.stock = _build_firmware_shared_lib(root / "stock", mode="stock")
        cls.branch_main = _build_firmware_shared_lib(root / "branch_main", mode="branch_main")
        cls.branch_stacked = _build_firmware_shared_lib(root / "branch_stacked", mode="branch_stacked")
        cls.snap_bytes = int(cls.stock.harness_snapshot_bytes())
        assert cls.snap_bytes == int(cls.branch_main.harness_snapshot_bytes())
        assert cls.snap_bytes == int(cls.branch_stacked.harness_snapshot_bytes())

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    def _boot_all(self) -> tuple[ctypes.CDLL, ctypes.CDLL, ctypes.CDLL]:
        libs = (self.stock, self.branch_main, self.branch_stacked)
        for lib in libs:
            self.assertEqual(lib.harness_boot(), 0)
        return libs

    def _snap(self, lib: ctypes.CDLL) -> bytes:
        buf = (ctypes.c_uint8 * self.snap_bytes)()
        lib.harness_copy_snapshot(buf)
        return bytes(buf)

    def _assert_all_snapshots_equal(self, ctx: str) -> None:
        s0 = self._snap(self.stock)
        s1 = self._snap(self.branch_main)
        s2 = self._snap(self.branch_stacked)
        self.assertEqual(s1, s0, f"branch_main GPU snapshot diverged from stock ({ctx})")
        self.assertEqual(s2, s0, f"branch_stacked GPU snapshot diverged from stock ({ctx})")

    def test_01_payload_untouched_shadow_detection_and_line_budgets(self) -> None:
        df = subprocess.run(
            ["git", "diff", BASE_COMMIT, "--", "payload"],
            cwd=REPO_ROOT,
            capture_output=True,
            check=True,
        )
        self.assertEqual(len(df.stdout), 0, "payload/ must remain completely untouched")

        self.assertLess(int(self.branch_main.harness_ui_ctx_sizeof()), 76800)
        self.assertGreaterEqual(int(self.branch_stacked.harness_ui_ctx_sizeof()), 76800)
        self.assertEqual(int(self.branch_stacked.harness_has_pr31_keys()), 1)

        br = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if br == "10wh/big6-and-hud-live-exposure-slot-diff":
            hunk_re = re.compile(r"^@@ -(\d+),(\d+) \+\d+,\d+ @@", re.MULTILINE)
            st_diff = subprocess.run(
                ["git", "diff", "-U3", BASE_COMMIT, "--", "firmware_src/include/cine_state.h"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            st_hunks = [(int(a), int(a) + int(n) - 1) for a, n in hunk_re.findall(st_diff)]
            self.assertEqual(len(st_hunks), 2, f"Expected 2 hunks in cine_state.h, got {st_hunks}")
            self.assertGreaterEqual(st_hunks[0][0], 284)
            self.assertLessEqual(st_hunks[0][1], 289)
            self.assertGreaterEqual(st_hunks[1][0], 334)
            self.assertLessEqual(st_hunks[1][1], 340)

            cm_diff = subprocess.run(
                ["git", "diff", "-U3", BASE_COMMIT, "--", "firmware_src/src/cine_menu.c"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            cm_hunks = [(int(a), int(a) + int(n) - 1) for a, n in hunk_re.findall(cm_diff)]
            self.assertEqual(len(cm_hunks), 1, f"Expected 1 hunk in cine_menu.c, got {cm_hunks}")
            self.assertGreaterEqual(cm_hunks[0][0], 32)
            self.assertLessEqual(cm_hunks[0][1], 39)

    def test_02_armv7_cortex_a5_pie_relocs_symtab_rodata_and_abi(self) -> None:
        clang = shutil.which("clang")
        if not clang:
            self.skipTest("clang not available on PATH")

        target_triple = "armv7a-linux-gnueabi"
        probe = subprocess.run(
            [
                clang,
                f"--target={target_triple}",
                "-mcpu=cortex-a5",
                "-mthumb",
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
            target_triple = "armv7-none-eabi"
            probe2 = subprocess.run(
                [
                    clang,
                    f"--target={target_triple}",
                    "-mcpu=cortex-a5",
                    "-mthumb",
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
            if probe2.returncode != 0:
                self.skipTest(f"clang lacks ARMv7 backend: {probe2.stderr.strip()}")

        base_flags = [
            f"--target={target_triple}",
            "-mthumb",
            "-mcpu=cortex-a5",
            "-mfpu=vfpv3-d16",
            "-mfloat-abi=softfp",
            "-fpie",
            "-fvisibility=hidden",
            "-fno-jump-tables",
            "-ffreestanding",
            "-fno-builtin",
            "-nostdlib",
            "-fno-stack-protector",
            "-fomit-frame-pointer",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wno-unused-parameter",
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
        forbidden_syms = ("memset", "memcpy", "memmove", "__aeabi_mem")

        with tempfile.TemporaryDirectory(prefix="abaycine_big6_armv7_") as td:
            tdir = Path(td)
            for unit in [*FW_C_UNITS, "cine_trampoline.S"]:
                obj = tdir / f"{Path(unit).stem}.o"
                r = subprocess.run(
                    [clang, "-Os", *base_flags, "-c", str(FW_SRC_DIR / unit), "-o", str(obj)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r.returncode, 0, f"ARMv7 -Os compile failed for {unit}:\n{r.stderr}")
                self.assertEqual(r.stderr.strip(), "", f"Compiler warning on {unit}: {r.stderr}")
                secs, relocs, undefs = _parse_elf32_audit(obj.read_bytes())
                if unit == "cine_menu.c":
                    for sec in secs:
                        self.assertNotIn(".data.rel.ro", sec, f"cine_menu.c emitted {sec}")
                for sec_name, _, rdesc in relocs:
                    if sec_name.startswith(".debug"):
                        continue
                    for bad in forbidden_relocs:
                        self.assertNotIn(bad, rdesc, f"{unit} ({sec_name}) emitted forbidden {rdesc}")
                for sym in undefs:
                    for bad_s in forbidden_syms:
                        self.assertNotIn(bad_s, sym, f"{unit} references forbidden symbol {sym}")

            # Verify cine_menu.c at -O2 emits zero .data.rel.ro and zero loop-idiom memset/memcpy
            cm_o2 = tdir / "cine_menu_o2.o"
            r_o2 = subprocess.run(
                [clang, "-O2", *base_flags, "-c", str(FW_SRC_DIR / "cine_menu.c"), "-o", str(cm_o2)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_o2.returncode, 0, f"ARMv7 -O2 compile failed:\n{r_o2.stderr}")
            secs_o2, rel_o2, und_o2 = _parse_elf32_audit(cm_o2.read_bytes())
            for sec in secs_o2:
                self.assertNotIn(".data.rel.ro", sec, f"cine_menu.c -O2 emitted {sec}")
            for sec_name, _, rdesc in rel_o2:
                if sec_name.startswith(".debug"):
                    continue
                for bad in forbidden_relocs:
                    self.assertNotIn(bad, rdesc)
            for sym in und_o2:
                for bad_s in forbidden_syms:
                    self.assertNotIn(bad_s, sym)

            # Verify exact ARM32 ABI layout of struct cine_app (+64 B headroom for Builder 3)
            abi_c = tdir / "abi_probe.c"
            abi_o = tdir / "abi_probe.o"
            abi_c.write_text(
                '#include <stddef.h>\n#include "cine_state.h"\n'
                "__attribute__((used)) const uint32_t kAbiProbe[5] = {\n"
                "    0xB166A7C3u,\n"
                "    (uint32_t)sizeof(struct cine_app),\n"
                "    (uint32_t)offsetof(struct cine_app, status_magic),\n"
                "    (uint32_t)sizeof(((struct cine_app *)0)->osd_live_cache),\n"
                "    (uint32_t)offsetof(struct cine_app, osd_live_cache)\n"
                "};\n",
                encoding="utf-8",
            )
            ra = subprocess.run(
                [clang, "-Os", *base_flags, "-c", str(abi_c), "-o", str(abi_o)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(ra.returncode, 0, f"ABI probe compile failed:\n{ra.stderr}")
            blob = abi_o.read_bytes()
            pos = blob.find(struct.pack("<I", 0xB166A7C3))
            self.assertGreaterEqual(pos, 0, "ABI probe magic missing in ARM32 object")
            _, sz_app, off_magic, sz_cache, off_cache = struct.unpack_from("<5I", blob, pos)
            self.assertEqual(off_magic, 0, "offsetof(struct cine_app, status_magic) must equal 0")
            self.assertEqual(sz_cache, 128, "osd_live_cache must be exactly 128 bytes")
            self.assertEqual(off_cache % 4, 0, "osd_live_cache must be 4-byte aligned on ARM32")
            self.assertLessEqual(
                sz_app + 64,
                98304,
                f"ARM32 sizeof(struct cine_app)={sz_app} (+64 B Builder 3) exceeds 98304 B",
            )

    def test_03_big6_surgical_call_counts_focus_bands_labels_and_vu(self) -> None:
        libs = self._boot_all()

        base = dict(
            cm_item=0, venc_br=0, venc_422=0, rec_lock=0,
            lp_sel=2, lp_ab=0,
            is_rec=0, rec_sec=0, sh_num=1, sh_den=50,
            fnum100=180, iso=800, iso_auto=0, wb_mode=14, wb_k=5600,
            batt=88, mov_fmt=11, mov_fps=3, mov_br=14, mov_pal=1,
            aud_l=4, aud_r=6, pk_l=10, pk_r=12,
        )

        def _apply_and_render(st: dict[str, int]) -> None:
            args = (
                st["cm_item"], st["venc_br"], st["venc_422"], st["rec_lock"],
                st["lp_sel"], st["lp_ab"],
                st["is_rec"], st["rec_sec"], st["sh_num"], st["sh_den"],
                st["fnum100"], st["iso"], st["iso_auto"], st["wb_mode"], st["wb_k"],
                st["batt"], st["mov_fmt"], st["mov_fps"], st["mov_br"], st["mov_pal"],
                st["aud_l"], st["aud_r"], st["pk_l"], st["pk_r"],
            )
            for lib in libs:
                lib.harness_config_big6(*args)
                lib.harness_clear_counters()
                lib.harness_render_big6()

        for lib in libs:
            lib.harness_mutate_look_name(2, b"Fuji Eterna")
            lib.harness_mutate_look_name(3, b"Kodak 2383")

        _apply_and_render(base)
        self._assert_all_snapshots_equal("big6_cold_top3")

        # 1. Zero-delta VU / idempotent frame -> 0 setter calls (PR 31 frame-19 invariant)
        _apply_and_render(base)
        self._assert_all_snapshots_equal("big6_zero_delta_vu")
        self.assertGreater(int(self.stock.harness_setter_calls()), 380)
        self.assertEqual(int(self.branch_main.harness_setter_calls()), 0)
        self.assertEqual(int(self.branch_stacked.harness_setter_calls()), 0)

        # 2. Top-3 focus step (0 -> 1 -> 2) -> exact 1 FN_WIDGET_SET_POS call
        for focus in (1, 2):
            base["cm_item"] = focus
            _apply_and_render(base)
            self._assert_all_snapshots_equal(f"big6_top_focus_{focus}")
            for br in (self.branch_main, self.branch_stacked):
                self.assertEqual(int(br.harness_setter_calls()), 1)
                self.assertEqual(int(br.harness_pos_calls()), 1)

        # 3. Single VU segment delta (aud_l 4 -> 5, pk_l=10 unchanged) -> exact 1 FN_PANEL_SET_COLOR call
        base["aud_l"] = 5
        _apply_and_render(base)
        self._assert_all_snapshots_equal("big6_1bar_vu")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 1)
            self.assertEqual(int(br.harness_panel_col_calls()), 1)

        # 4. Individual telemetry labels 1, 3, 5, 6, 7, 8, 9, 10, 13, 15, 17, 19
        # Label 3 (ISO), Label 5 (Shutter), Label 6 (TCG), Label 9 (Format/FPS),
        # Label 15 (Iris), Label 17 (Look in-place rename), Label 19 (WB) -> 1 call each!
        single_text_steps = [
            ("iso", 1600, "lbl3_iso"),
            ("sh_den", 100, "lbl5_shutter"),
            ("rec_sec", 3661, "lbl6_tcg"),
            ("mov_fps", 1, "lbl9_row1"),
            ("fnum100", 280, "lbl15_iris"),
            ("wb_k", 4300, "lbl19_wb"),
        ]
        for key, val, tag in single_text_steps:
            base[key] = val
            _apply_and_render(base)
            self._assert_all_snapshots_equal(tag)
            for br in (self.branch_main, self.branch_stacked):
                self.assertEqual(int(br.harness_setter_calls()), 1, tag)
                self.assertEqual(int(br.harness_label_txt_calls()), 1, tag)

        # Label 17: in-place look_names[2] edit on same lp_sel -> 1 call
        for lib in libs:
            lib.harness_mutate_look_name(2, b"S-Cinetone")
        _apply_and_render(base)
        self._assert_all_snapshots_equal("lbl17_inplace_look")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 1)

        # Label 1 + Label 10 (venc_br 0 -> 2 on 4K 100M upgrades both Top Bitrate & row2 200M) -> 2 calls
        base["venc_br"] = 2
        _apply_and_render(base)
        self._assert_all_snapshots_equal("lbl1_and_lbl10_br")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 2)

        # Label 10 color+text (venc_422 0 -> 2 activates 4:2:2 10bit amber) -> 2 calls
        base["venc_422"] = 2
        _apply_and_render(base)
        self._assert_all_snapshots_equal("lbl10_422_amber")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 2)

        # Label 7 battery normal (88 -> 75: 1 call) then low threshold (75 -> 12: 2 calls)
        base["batt"] = 75
        _apply_and_render(base)
        self._assert_all_snapshots_equal("lbl7_batt_75")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 1)
        base["batt"] = 12
        _apply_and_render(base)
        self._assert_all_snapshots_equal("lbl7_batt_12_red")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 2)

        # Label 8 Stby -> REC (green -> red + text) -> 2 calls
        base["is_rec"] = 1
        _apply_and_render(base)
        self._assert_all_snapshots_equal("lbl8_rec")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 2)

        # Label 13 Lock: OFF -> Lock: AWB (dim -> amber + text: 2 calls), then AWB -> BOTH (1 call)
        base["rec_lock"] = 1
        _apply_and_render(base)
        self._assert_all_snapshots_equal("lbl13_lock_awb")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 2)
        base["rec_lock"] = 3
        _apply_and_render(base)
        self._assert_all_snapshots_equal("lbl13_lock_both")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 1)

        # 5. Band flip Top-3 -> Bot-3 (cm_item 2 -> 3), then Bot-3 focus step (3 -> 4 -> 5: 1 call!)
        base["cm_item"] = 3
        _apply_and_render(base)
        self._assert_all_snapshots_equal("big6_band_flip_to_bot3")
        for focus in (4, 5):
            base["cm_item"] = focus
            _apply_and_render(base)
            self._assert_all_snapshots_equal(f"big6_bot_focus_{focus}")
            for br in (self.branch_main, self.branch_stacked):
                self.assertEqual(int(br.harness_setter_calls()), 1)
                self.assertEqual(int(br.harness_pos_calls()), 1)

    def test_04_hud_surgical_call_counts_hidden_skip_fc_and_autodbl(self) -> None:
        libs = self._boot_all()

        hst = dict(
            playback=0, suppressed=0,
            guide=2, matte=1, center_mk=3, rec_tally=2, fc_mode=0,
            venc_br=1, venc_422=0, rec_lock=1,
            awbl=1, ael=0, rec_awb_l=0, rec_ae_l=0,
            is_rec=1, rec_sec=10,
            sh_num=1, sh_den=48, fnum100=200, iso=800, iso_auto=1,
            wb_mode=14, wb_k=5600, batt=80,
            lp_sel=1, lp_ab=0,
            dbl_busy=0, dbl_pct=0, dbl_auto_stage=0, dbl_saved_until=0,
        )

        def _apply_hud(st: dict[str, int]) -> None:
            args = (
                st["playback"], st["suppressed"],
                st["guide"], st["matte"], st["center_mk"], st["rec_tally"], st["fc_mode"],
                st["venc_br"], st["venc_422"], st["rec_lock"],
                st["awbl"], st["ael"], st["rec_awb_l"], st["rec_ae_l"],
                st["is_rec"], st["rec_sec"],
                st["sh_num"], st["sh_den"], st["fnum100"], st["iso"], st["iso_auto"],
                st["wb_mode"], st["wb_k"], st["batt"],
                st["lp_sel"], st["lp_ab"],
                st["dbl_busy"], st["dbl_pct"], st["dbl_auto_stage"], st["dbl_saved_until"],
            )
            for lib in libs:
                lib.harness_config_hud(*args)
                lib.harness_clear_counters()
                lib.harness_render_hud()

        for lib in libs:
            lib.harness_mutate_look_name(1, b"Kodak 2383")
            lib.harness_mutate_dbl_names(b"DSC00123.JPG", b"DBL_0007.JPG")

        _apply_hud(hst)
        self._assert_all_snapshots_equal("hud_cold_mini_rec")

        # 1. 1 Hz MINI HUD REC MM:SS tick -> exact 1 call (PR 31 frame-25 invariant)
        hst["rec_sec"] = 11
        _apply_hud(hst)
        self._assert_all_snapshots_equal("hud_1hz_rec_tick")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 1)
            self.assertEqual(int(br.harness_label_txt_calls()), 1)

        # 2. Codec badge (150M -> 200M 10b422 within venc_hi == 1) -> exact 1 call
        hst["venc_br"] = 2
        hst["venc_422"] = 1
        _apply_hud(hst)
        self._assert_all_snapshots_equal("hud_codec_badge")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 1)

        # 3. Lock badge (AWB-L -> AWB-L AE-L within has_lock == 1) -> exact 1 call
        hst["ael"] = 1
        _apply_hud(hst)
        self._assert_all_snapshots_equal("hud_lock_badge")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 1)

        # 4. Battery badge (80 -> 65: 1 call; 65 -> 14 red: 2 calls)
        hst["batt"] = 65
        _apply_hud(hst)
        self._assert_all_snapshots_equal("hud_batt_65")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 1)
        hst["batt"] = 14
        _apply_hud(hst)
        self._assert_all_snapshots_equal("hud_batt_14")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 2)

        # 5. Bottom 6 exposure tiles (tile_lbl0 + 1..11): 1 call per changed tile
        for key, val, tag in (
            ("sh_den", 96, "tile_shutter"),
            ("fnum100", 280, "tile_iris"),
            ("iso", 1600, "tile_iso"),
            ("wb_k", 4200, "tile_wb"),
            ("rec_lock", 3, "tile_reclock"),
        ):
            hst[key] = val
            _apply_hud(hst)
            self._assert_all_snapshots_equal(tag)
            for br in (self.branch_main, self.branch_stacked):
                self.assertEqual(int(br.harness_setter_calls()), 1, tag)

        # Tile 6 LOOK: in-place rename (1 call), then A/B bypass toggle (amber -> white + text: 2 calls)
        for lib in libs:
            lib.harness_mutate_look_name(1, b"VENICE709")
        _apply_hud(hst)
        self._assert_all_snapshots_equal("tile_look_rename")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 1)
        hst["lp_ab"] = 1
        _apply_hud(hst)
        self._assert_all_snapshots_equal("tile_look_ab")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 2)

        # 6. Hidden layer skip (PR 31 frames 20, 21, 22 invariant):
        #    first hide emits 1 FN_LAYER_SET_ACTIVE(0); second & third emit 0 calls!
        hst["playback"] = 1
        _apply_hud(hst)
        self._assert_all_snapshots_equal("hud_hide_1")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_layer_act_calls()), 1)
        hst["playback"] = 0
        hst["suppressed"] = 1
        _apply_hud(hst)
        self._assert_all_snapshots_equal("hud_hide_2_skip")
        self.assertEqual(int(self.stock.harness_layer_act_calls()), 1)
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_layer_act_calls()), 0)
            self.assertEqual(int(br.harness_setter_calls()), 0)

        # 7. False Color 15-step IRE legend + trailing Auto-DBL progress bar (41% -> 42% -> 2 calls!)
        hst["suppressed"] = 0
        hst["rec_tally"] = 3
        hst["fc_mode"] = 3  # Atomos False Color legend active
        hst["dbl_busy"] = 1
        hst["dbl_pct"] = 41
        _apply_hud(hst)
        self._assert_all_snapshots_equal("hud_fc_autodbl_41")

        hst["dbl_pct"] = 42
        _apply_hud(hst)
        self._assert_all_snapshots_equal("hud_fc_autodbl_42")
        self.assertGreater(int(self.stock.harness_setter_calls()), 200)
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 2)
            self.assertEqual(int(br.harness_panel_size_calls()), 1)
            self.assertEqual(int(br.harness_label_txt_calls()), 1)

        # Auto-DBL stage 1 -> stage 2 -> in-place dbl_name_a -> saved toast -> 1 call each
        hst["dbl_busy"] = 0
        hst["dbl_auto_stage"] = 1
        _apply_hud(hst)
        self._assert_all_snapshots_equal("hud_autodbl_stage1")
        hst["dbl_auto_stage"] = 2
        _apply_hud(hst)
        self._assert_all_snapshots_equal("hud_autodbl_stage2")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 1)
        for lib in libs:
            lib.harness_mutate_dbl_names(b"DSC00999.JPG", None)
        _apply_hud(hst)
        self._assert_all_snapshots_equal("hud_autodbl_rename_a")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 1)
        hst["dbl_saved_until"] = 5000
        _apply_hud(hst)
        self._assert_all_snapshots_equal("hud_autodbl_saved")
        for br in (self.branch_main, self.branch_stacked):
            self.assertEqual(int(br.harness_setter_calls()), 1)

    def test_05_3600_frame_chaos_parity_standalone_and_stacked(self) -> None:
        libs = self._boot_all()
        rng = random.Random(20261226)

        look_pool = [
            b"Fuji Eterna",
            b"Kodak 2383",
            b"S-Cinetone",
            b"VENICE709",
            b"STOCK",
            b"\xe6\x98\xa0\xe7\x94\xbb_Look_56",
            b" Halation_Warm_Pro",
        ]
        photo_pool = [b"DSC00001.JPG", b"DSC01024.JPG", b"DSC09999_LONG_NAME.JPG"]
        out_pool = [b"DBL_0001.JPG", b"DBL_0042.JPG", b"DBL_9999.JPG"]

        for s_idx in range(1, 8):
            nm = look_pool[s_idx % len(look_pool)]
            for lib in libs:
                lib.harness_mutate_look_name(s_idx, nm)

        # Part A: 1,600 BIG 6 chaos frames
        b6 = [
            0, 0, 0, 0, 1, 0,
            0, 0, 1, 50,
            180, 800, 0, 14, 5600,
            85, 11, 3, 14, 1,
            4, 5, 10, 11,
        ]
        for frame in range(1600):
            roll = rng.random()
            if roll < 0.04:
                # Intervening cross-view render, layer hide, UI reinit, or font corruption
                act = frame % 6
                if act == 0:
                    for lib in libs:
                        lib.harness_render_menu()
                elif act == 1:
                    for lib in libs:
                        lib.harness_render_lp()
                elif act == 2:
                    for lib in libs:
                        lib.harness_render_dbl(frame & 1)
                elif act == 3:
                    for lib in libs:
                        lib.harness_hide_ui_layer()
                elif act == 4:
                    for lib in libs:
                        self.assertEqual(lib.harness_reinit_ui(), 0)
                else:
                    if (frame % 12) == 5:
                        for br in (self.branch_main, self.branch_stacked):
                            br.harness_corrupt_label0_font(1)
                    else:
                        for br in (self.branch_main, self.branch_stacked):
                            br.harness_corrupt_pr31_label0_cache()
            elif roll < 0.10:
                # In-place look_names mutation on currently selected slot
                nm = rng.choice(look_pool) + f"_{frame % 97}".encode("ascii")
                for lib in libs:
                    lib.harness_mutate_look_name(max(1, b6[4]), nm[:30])
            elif roll < 0.68:
                # Within-band surgical mutations (VU, focus within band, live telemetry)
                if b6[0] in (0, 1, 2):
                    b6[0] = rng.choice([0, 1, 2])
                elif b6[0] in (3, 4, 5):
                    b6[0] = rng.choice([3, 4, 5])
                for _ in range(rng.randint(0, 3)):
                    fld = rng.randint(0, 15)
                    if fld == 0:   b6[1] = rng.choice([-1, 0, 1, 2, 5])
                    elif fld == 1: b6[2] = rng.choice([0, 1, 2, 3])
                    elif fld == 2: b6[3] = rng.choice([-1, 0, 1, 2, 3, 4])
                    elif fld == 3: b6[4] = rng.randint(0, 7)
                    elif fld == 4: b6[5] = rng.choice([0, 1])
                    elif fld == 5: b6[6] = rng.choice([0, 1])
                    elif fld == 6: b6[7] = rng.randint(0, 36600)
                    elif fld == 7: b6[8], b6[9] = rng.choice([(0, 1), (1, 1), (2, 1), (1, 48), (1, 100), (1, 8000)])
                    elif fld == 8: b6[10] = rng.choice([0, 95, 140, 280, 560, 1100, 2200])
                    elif fld == 9: b6[11], b6[12] = rng.choice([(0, 0), (0, 1), (100, 0), (800, 1), (12800, 0), (-5, 0)])
                    elif fld == 10: b6[13], b6[14] = rng.randint(-1, 16), rng.choice([0, 3200, 5600, 7500])
                    elif fld == 11: b6[15] = rng.choice([-5, -1, 0, 9, 15, 16, 74, 100])
                    elif fld == 12: b6[16] = rng.choice([0, 3, 4, 10, 11])
                    elif fld == 13: b6[17] = rng.randint(0, 5)
                    elif fld == 14: b6[18] = rng.choice([0, 4, 6, 10, 11, 14])
                    else:           b6[19] = rng.choice([0, 1])
                b6[20] = rng.randint(0, 15)
                b6[21] = rng.randint(0, 15)
                b6[22] = rng.randint(0, 15)
                b6[23] = rng.randint(0, 15)
            else:
                # Band flips (-1, 0..2, 3..5, 9) + arbitrary state
                b6[0] = rng.choice([-2, -1, 0, 1, 2, 3, 4, 5, 8])
                b6[1] = rng.choice([0, 1, 2])
                b6[2] = rng.choice([0, 1, 2])
                b6[3] = rng.choice([0, 1, 2, 3])
                b6[4] = rng.randint(0, 7)
                b6[5] = rng.choice([0, 1])
                b6[6] = rng.choice([0, 1])
                b6[7] = rng.randint(0, 9000)

            for lib in libs:
                lib.harness_config_big6(*b6)
                lib.harness_render_big6()
            for br in (self.branch_main, self.branch_stacked):
                br.harness_restore_label0_font()
            self._assert_all_snapshots_equal(f"chaos_big6_frame_{frame}")

        # Part B: 1,600 MINI HUD / False Color / Guides / Auto-DBL chaos frames
        hd = [
            0, 0,
            2, 1, 3, 2, 0,
            1, 0, 1,
            1, 0, 0, 0,
            1, 0,
            1, 48, 200, 800, 1,
            14, 5600, 88,
            1, 0,
            0, 0, 0, 0,
        ]
        for frame in range(1600):
            roll = rng.random()
            if roll < 0.04:
                act = frame % 5
                if act == 0:
                    for lib in libs:
                        lib.harness_render_big6()
                elif act == 1:
                    for lib in libs:
                        lib.harness_render_menu()
                elif act == 2:
                    for lib in libs:
                        lib.harness_render_lp()
                elif act == 3:
                    for lib in libs:
                        lib.harness_render_dbl(frame & 1)
                else:
                    for br in (self.branch_main, self.branch_stacked):
                        br.harness_corrupt_label0_font(0)
            elif roll < 0.10:
                nm_l = rng.choice(look_pool)
                nm_a = rng.choice(photo_pool)
                nm_o = rng.choice(out_pool)
                for lib in libs:
                    lib.harness_mutate_look_name(max(1, hd[24]), nm_l)
                    lib.harness_mutate_dbl_names(nm_a, nm_o)
            elif roll < 0.70:
                # Constant hud_topo surgical live updates
                hd[0] = 0
                hd[1] = 0
                if hd[5] == 2:
                    if hd[14]:
                        hd[15] += rng.choice([0, 1, 5])
                    if hd[7] != 0 or hd[8] != 0:
                        hd[7], hd[8] = rng.choice([(1, 0), (2, 0), (1, 1), (2, 1), (0, 1)])
                    if hd[10] or hd[11] or hd[12] or hd[13]:
                        m = rng.choice([1, 2, 3])
                        hd[10], hd[11], hd[12], hd[13] = (m & 1), ((m >> 1) & 1), 0, 0
                    hd[16], hd[17] = rng.choice([(0, 1), (1, 1), (1, 48), (1, 50), (1, 120)])
                    hd[18] = rng.choice([0, 140, 200, 280, 560, 1600])
                    hd[19], hd[20] = rng.choice([(0, 0), (0, 1), (640, 0), (1600, 1), (6400, 0)])
                    hd[21], hd[22] = rng.randint(0, 15), rng.choice([0, 3200, 5500])
                    hd[23] = rng.choice([-1, 8, 15, 16, 62, 100])
                    hd[9] = rng.choice([-1, 0, 1, 2, 3, 4])
                    hd[24] = rng.randint(0, 7)
                    hd[25] = rng.choice([0, 1])
                if hd[26]:
                    hd[27] = rng.randint(-5, 105)
                elif hd[28] > 0 or hd[29] != 0:
                    sub = rng.choice([(1, 0), (2, 0), (0, 4000), (2, 4000)])
                    hd[28], hd[29] = sub[0], sub[1]
                if hd[6] > 0 and hd[5] != 2:
                    hd[6] = rng.randint(1, 4)
            else:
                # Full hud_topo switches (guides, mattes, markers, tally, FC, MINI, Auto-DBL, hidden)
                hd[0] = 1 if rng.random() < 0.06 else 0
                hd[1] = 1 if rng.random() < 0.06 else 0
                hd[2] = rng.choice([-1, 0, 1, 2, 7, 9, 12, 14, 16, 20])
                hd[3] = rng.choice([0, 1])
                hd[4] = rng.choice([0, 1, 2, 3, 4])
                hd[5] = rng.choice([0, 1, 2, 2, 2, 3])
                hd[6] = rng.choice([0, 0, 1, 2, 3, 4])
                hd[7] = rng.choice([-1, 0, 1, 2])
                hd[8] = rng.choice([0, 1])
                hd[10] = rng.choice([0, 1])
                hd[11] = rng.choice([0, 1])
                hd[14] = rng.choice([0, 1])
                pm = rng.choice([0, 0, 1, 2])
                hd[26] = 1 if pm == 2 else 0
                hd[27] = rng.randint(0, 100) if pm == 2 else 0
                hd[28] = rng.choice([1, 2]) if pm == 1 else 0
                hd[29] = rng.choice([0, 3500]) if pm == 1 else 0

            for lib in libs:
                lib.harness_config_hud(*hd)
                lib.harness_render_hud()
            for br in (self.branch_main, self.branch_stacked):
                br.harness_restore_label0_font()
            self._assert_all_snapshots_equal(f"chaos_hud_frame_{frame}")

        # Part C: 400 rapid cross-view interleaved frames (total = 3,600 frames)
        for frame in range(400):
            v = rng.randint(0, 5)
            if v == 0:
                hd[0] = 0
                hd[1] = 0
                hd[5] = rng.choice([0, 2, 3])
                hd[6] = rng.choice([0, 2])
                hd[26] = rng.choice([0, 1])
                hd[27] = (frame * 7) % 101
                for lib in libs:
                    lib.harness_config_hud(*hd)
                    lib.harness_render_hud()
            elif v == 1:
                b6[0] = rng.choice([-1, 0, 2, 3, 5])
                b6[7] += 1
                b6[20] = (frame * 3) % 15
                for lib in libs:
                    lib.harness_config_big6(*b6)
                    lib.harness_render_big6()
            elif v == 2:
                for lib in libs:
                    lib.harness_render_menu()
            elif v == 3:
                for lib in libs:
                    lib.harness_render_lp()
            else:
                for lib in libs:
                    lib.harness_render_dbl(1 if v == 5 else 0)
            self._assert_all_snapshots_equal(f"chaos_crossview_frame_{frame}")

    def run_21_round_benchmarks(
        self, verbose: bool = False
    ) -> list[tuple[str, float, float, float, int, int]]:
        self._boot_all()
        for lib in (self.stock, self.branch_main):
            lib.harness_mutate_look_name(1, b"Kodak 2383")
            lib.harness_mutate_look_name(2, b"Fuji Eterna")

        frames = 1200
        workloads = [
            (
                "BIG 6 live shoot (30 fps VU + 1 Hz TCG + exposure/focus) x 1,200 frames",
                "harness_bench_big6_live_shoot",
            ),
            (
                "MINI HUD live exposure dials & 1 Hz REC timer x 1,200 frames",
                "harness_bench_mini_hud_live_exposure",
            ),
            (
                "False Color 15-step IRE + 12x Auto-DBL 1%..100% sweeps (1,200 frames)",
                "harness_bench_hud_fc_autodbl_sweep",
            ),
            (
                "Steady-state BIG 6 idempotent 0-delta VU dirty ticks x 1,200 frames",
                "harness_bench_idempotent_steady_ticks",
            ),
            (
                "[Bad cond] Every-tick 8-field + dual-VU full telemetry churn x 1,200 frames",
                "harness_bench_heavy_all_field_churn",
            ),
            (
                "[Honest ~1.0x] BIG 6 Top-3 <-> Bot-3 focus_band flip x 1,200 frames",
                "harness_bench_big6_band_flip",
            ),
        ]

        # Sony ILCE-7C 500 MHz ARM Cortex-A5 (3.8x host CPU scale) + 0.35 us/call libObj.so
        cortex_cpu_scale = 3.8
        libobj_ms_per_call = 0.00035

        results: list[tuple[str, float, float, float, int, int]] = []
        sim_rows: list[tuple[str, list[float], list[float], int, int]] = []

        if verbose:
            print("=== MEASURED (21 alternating interleaved rounds, host clang -O2) ===")

        for title, fn_name in workloads:
            fn_b = getattr(self.stock, fn_name)
            fn_a = getattr(self.branch_main, fn_name)

            fn_b(frames)
            s_calls = int(self.stock.harness_setter_calls())
            fn_a(frames)
            a_calls = int(self.branch_main.harness_setter_calls())

            b_ms, a_ms = _interleaved_21_rounds(
                lambda fb=fn_b: fb(frames),
                lambda fa=fn_a: fa(frames),
                rounds=21,
                warmup=3,
            )
            mb, iqrb, minb, maxb = _summary_stats(b_ms)
            ma, iqra, mina, maxa = _summary_stats(a_ms)
            sp = mb / ma if ma > 0 else 1.0
            results.append((title, mb, ma, sp, s_calls, a_calls))

            if verbose:
                print(
                    f"  {title}\n"
                    f"    Setter calls: {s_calls:,} -> {a_calls:,}\n"
                    f"    Before: {mb:.3f} ms (IQR {iqrb:.3f}, [{minb:.3f} - {maxb:.3f}])\n"
                    f"    After : {ma:.3f} ms (IQR {iqra:.3f}, [{mina:.3f} - {maxa:.3f}]) -> {sp:.2f}x"
                )

            sim_b = [x * cortex_cpu_scale + s_calls * libobj_ms_per_call for x in b_ms]
            sim_a = [x * cortex_cpu_scale + a_calls * libobj_ms_per_call for x in a_ms]
            sim_rows.append((title, sim_b, sim_a, s_calls, a_calls))

        if verbose:
            print(
                "\n=== SIMULATED (21 interleaved rounds, 500 MHz Cortex-A5 + 0.35 us/call libObj.so) ==="
            )
            for title, sb, sa, sc, ac in sim_rows:
                mb, iqrb, minb, maxb = _summary_stats(sb)
                ma, iqra, mina, maxa = _summary_stats(sa)
                sp = mb / ma if ma > 0 else 1.0
                print(
                    f"  {title} (setter calls {sc:,} -> {ac:,})\n"
                    f"    Before: {mb:.3f} ms (IQR {iqrb:.3f}, [{minb:.3f} - {maxb:.3f}])\n"
                    f"    After : {ma:.3f} ms (IQR {iqra:.3f}, [{mina:.3f} - {maxa:.3f}]) -> {sp:.2f}x"
                )
        return results

    def test_06_21_round_interleaved_measured_and_simulated_benchmarks(self) -> None:
        verbose = os.environ.get("ABAYCINE_PRINT_BENCH", "").strip() not in ("", "0")
        rows = self.run_21_round_benchmarks(verbose=verbose)
        self.assertEqual(len(rows), 6)
        self.assertGreater(rows[0][3], 4.0, f"Expected >4x speedup on BIG 6 live shoot, got {rows[0][3]:.2f}x")
        self.assertGreater(rows[1][3], 4.0, f"Expected >4x speedup on MINI HUD live exposure, got {rows[1][3]:.2f}x")
        self.assertGreater(rows[2][3], 5.0, f"Expected >5x speedup on FC + Auto-DBL sweep, got {rows[2][3]:.2f}x")
        self.assertGreater(rows[3][3], 10.0, f"Expected >10x speedup on idempotent ticks, got {rows[3][3]:.2f}x")
        self.assertGreater(rows[4][3], 2.0, f"Expected >2x speedup on heavy churn, got {rows[4][3]:.2f}x")
        self.assertGreater(rows[5][3], 0.80, f"Unexpected regression on BIG 6 band flip: {rows[5][3]:.2f}x")


if __name__ == "__main__":
    if "--bench" in sys.argv:
        sys.argv.remove("--bench")
        case = TestFirmwareBig6HudLiveDiff(
            "test_06_21_round_interleaved_measured_and_simulated_benchmarks"
        )
        TestFirmwareBig6HudLiveDiff.setUpClass()
        try:
            case.run_21_round_benchmarks(verbose=True)
        finally:
            TestFirmwareBig6HudLiveDiff.tearDownClass()
    else:
        unittest.main()
