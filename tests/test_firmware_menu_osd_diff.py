#!/usr/bin/env python3
"""
Isolated verification, 3,200-frame chaos parity & 21-round interleaved benchmark suite
for 5-tab Cinema Menu slot-targeted incremental OSD diff rendering:
  - payload/* untouched (0 B diff) & strict -U3 base line budget checks vs b3fcd71
  - ARMv7 Cortex-A5 freestanding Thumb-2 PIE cross-compile (-Os and -O2), zero forbidden
    relocations/libc mem* symbols, offsetof(status_magic) == 0, sizeof(struct cine_app)
    with +128 B headroom <= 98,304 B
  - Deterministic widget slot counts & exact setter call-count invariants across
    pill_mode 0 (32p/17l), 1 (34p/18l), and 2 (35p/18l, h=4 < 6 single ui_rect panels[34]),
    both standalone (CM_UI_HAS_SHADOW == 0) and shadow-stacked (CM_UI_HAS_SHADOW == 1)
  - Header Look badge labels[1] exact compare + badge_amber color bit (in-place
    look_names[lp_sel] edits, UTF-8 truncation, same-text "STOCK" color transitions)
  - 5 vertical tabs 3-state diff, 4 right-column items packed uint32_t tab_sig across
    every field read by get_item_label_val, footer hint flip, and Auto-DBL pill updates
  - Cross-view, ui_init/ui_teardown, pool count, and attached font (labels[0] + 0x2b4)
    corruption guards
  - 3,200+ randomized chaos frames verifying 100% bit-exact GPU widget snapshot parity
  - 21-round interleaved MEASURED (host clang -O2) & SIMULATED (500 MHz Cortex-A5 +
    0.35 us/call libObj.so) benchmarks including bad-condition Auto-DBL 1..100% + item
    scroll and honest ~1.0x cold Menu open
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

CM_TAB_HUD = 0
CM_TAB_LOOK = 1
CM_TAB_CINE = 2
CM_TAB_PHOTO = 3
CM_TAB_SYSTEM = 4
CM_TAB_COUNT = 5

GUIDE_COUNT = 17

KEY_ENTER_PRESS = 0x15010042
KEY_UP_PRESS = 0x15010052
KEY_DOWN_PRESS = 0x15010062
KEY_RIGHT_PRESS = 0x15010072
KEY_LEFT_PRESS = 0x15010082
KEY_WHEEL_CW = 0x15010092
KEY_WHEEL_CCW = 0x150100A2
KEY_MENU_PRESS = 0x150100F2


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


def _parse_elf32_relocs_and_syms(
    elf_bytes: bytes,
) -> tuple[list[tuple[str, int, str]], list[str], list[str]]:
    if elf_bytes[:4] != b"\x7fELF" or elf_bytes[4] != 1 or elf_bytes[5] != 1:
        raise ValueError("Expected 32-bit little-endian ARM ELF object")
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
        26: "R_ARM_GOT_BREL",
        27: "R_ARM_PLT32",
        38: "R_ARM_TARGET1",
        96: "R_ARM_GOT_PREL",
    }
    sym_names_by_sec: dict[int, list[str]] = {}
    undef_syms: list[str] = []
    def_syms: list[str] = []

    for s_idx, sh in enumerate(sections):
        if sh[1] == 2:  # SHT_SYMTAB
            sym_off, sym_sz, str_idx, entsz = sh[4], sh[5], sh[6], (sh[9] or 16)
            str_off, str_sz = sections[str_idx][4], sections[str_idx][5]
            strtab = elf_bytes[str_off : str_off + str_sz]
            names: list[str] = []
            for pos in range(0, sym_sz, entsz):
                st_name, _, _, _, _, st_shndx = struct.unpack_from(
                    "<IIIBBH", elf_bytes, sym_off + pos
                )
                nm = _cstr(strtab, st_name)
                names.append(nm)
                if nm:
                    if st_shndx == 0:
                        undef_syms.append(nm)
                    else:
                        def_syms.append(nm)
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
    return relocs, undef_syms, def_syms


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
        "long mock_sc6(long nr, long a0, long a1, long a2, long a3, long a4, long a5);\n"
        f"static inline long {fn_name}(long nr, long a0, long a1, long a2, long a3, long a4, long a5) {{\n"
        "    return mock_sc6(nr, a0, a1, a2, a3, a4, a5);\n"
        "}"
    )
    return pat.sub(repl, src, count=1)


# Exact PR 21 shadow-cached ui_cine.h / ui_cine.c so CM_UI_HAS_SHADOW == 1
# is verified both standalone and when stacked with PR 21.
SHADOW_UI_CINE_H = """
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

SHADOW_UI_CINE_C = """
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
        ui->label_cache[i][0] = '\\0';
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
        ui->label_cache[i][0] = '\\0';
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
        if (ui->label_cache[i][0] != '\\0') {
            ui->label_cache[i][0] = '\\0';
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


C_HOST_HARNESS = r"""
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "cine_state.h"

#pragma clang attribute push(__attribute__((visibility("default"))), apply_to=function)

uint8_t __smod_bss[131072] __attribute__((aligned(16)));
volatile uint32_t g_mock_playback_state = 0u;
static uint32_t g_mock_now_ms = 1000u;
static uint32_t g_mock_tid = 0x777u;

static uintptr_t g_fake_vtable[44];
static uint64_t g_fake_ws[4];
static uint64_t g_fake_infra[4];
static uint64_t g_fake_layer[4];
static uint64_t g_fake_font_obj = 0xF047BEEFULL;

struct gpu_panel_snap {
    float    pos[2];
    float    size[2];
    float    esize[2];
    uint8_t  color[4];
    uint8_t  ecolor[4];
    uint32_t layer_id;
    uint32_t ctor_ok;
};

struct gpu_label_snap {
    float    pos[2];
    float    size[2];
    float    scale[2];
    uint8_t  color[4];
    uint32_t halign;
    uint32_t valign;
    uint32_t font;
    uint32_t layer_id;
    uint32_t ctor_ok;
    char     text[64];
};

struct gpu_full_snapshot {
    int32_t  layer_active;
    int32_t  layer_clear;
    int32_t  used_panels;
    int32_t  used_labels;
    struct gpu_panel_snap panels[UI_MAX_PANELS];
    struct gpu_label_snap labels[UI_MAX_LABELS];
    char     label_cache[UI_MAX_LABELS][56];
};

static struct gpu_full_snapshot g_gpu;

struct call_counters {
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
    uint64_t layer_calls;
};

static struct call_counters g_cnt;

static int panel_idx_of(const void *p) {
    const uint8_t *base = &CINE_APP->ui.panels[0][0];
    const uint8_t *ptr  = (const uint8_t *)p;
    ptrdiff_t d = ptr - base;
    if (d >= 0 && d < (ptrdiff_t)(UI_MAX_PANELS * UI_PANEL_BYTES) && (d % UI_PANEL_BYTES) == 0) {
        return (int)(d / UI_PANEL_BYTES);
    }
    return -1;
}

static int label_idx_of(const void *l) {
    const uint8_t *base = &CINE_APP->ui.labels[0][0];
    const uint8_t *ptr  = (const uint8_t *)l;
    ptrdiff_t d = ptr - base;
    if (d >= 0 && d < (ptrdiff_t)(UI_MAX_LABELS * UI_LABEL_BYTES) && (d % UI_LABEL_BYTES) == 0) {
        return (int)(d / UI_LABEL_BYTES);
    }
    return -1;
}

uint32_t cine_orig_event_push(void *mgr, void *ev, int notify) {
    (void)mgr; (void)ev; (void)notify;
    return 0u;
}

void mock_FN_WGT_ON_ANIMATE(void *w) { (void)w; }

void mock_FN_WIDGET_CTOR(void *w) {
    g_fake_vtable[2 + 32] = (uintptr_t)&mock_FN_WGT_ON_ANIMATE;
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
    if (li >= 0) { g_gpu.labels[li].layer_id = id ? *id : 0u; return; }
}
void mock_FN_WIDGET_SET_POS(void *w, const float *xy) {
    g_cnt.widget_set_pos++;
    int pi = panel_idx_of(w);
    if (pi >= 0) {
        g_gpu.panels[pi].pos[0] = xy[0];
        g_gpu.panels[pi].pos[1] = xy[1];
        return;
    }
    int li = label_idx_of(w);
    if (li >= 0) {
        g_gpu.labels[li].pos[0] = xy[0];
        g_gpu.labels[li].pos[1] = xy[1];
        return;
    }
}
void mock_FN_WIDGET_SET_COLOR(void *w, const unsigned char *c) {
    g_cnt.widget_set_color++;
    int li = label_idx_of(w);
    if (li >= 0 && c) memcpy(g_gpu.labels[li].color, c, 4u);
}
void mock_FN_WIDGET_SET_SCALE(void *w, const float *sc) {
    g_cnt.widget_set_scale++;
    int li = label_idx_of(w);
    if (li >= 0 && sc) {
        g_gpu.labels[li].scale[0] = sc[0];
        g_gpu.labels[li].scale[1] = sc[1];
    }
}
void mock_FN_PANEL_SET_SIZE(void *p, float w, float h) {
    g_cnt.panel_set_size++;
    int pi = panel_idx_of(p);
    if (pi >= 0) {
        g_gpu.panels[pi].size[0] = w;
        g_gpu.panels[pi].size[1] = h;
    }
}
void mock_FN_PANEL_SET_COLOR(void *p, const unsigned char *c) {
    g_cnt.panel_set_color++;
    int pi = panel_idx_of(p);
    if (pi >= 0 && c) memcpy(g_gpu.panels[pi].color, c, 4u);
}
void mock_FN_PANEL_SET_ESIZE(void *p, float ew, float eh) {
    g_cnt.panel_set_esize++;
    int pi = panel_idx_of(p);
    if (pi >= 0) {
        g_gpu.panels[pi].esize[0] = ew;
        g_gpu.panels[pi].esize[1] = eh;
    }
}
void mock_FN_PANEL_SET_ECOLOR(void *p, const unsigned char *c) {
    g_cnt.panel_set_ecolor++;
    int pi = panel_idx_of(p);
    if (pi >= 0 && c) memcpy(g_gpu.panels[pi].ecolor, c, 4u);
}
void mock_FN_LABEL_SET_SIZE(void *l, float w, float h) {
    g_cnt.label_set_size++;
    int li = label_idx_of(l);
    if (li >= 0) {
        g_gpu.labels[li].size[0] = w;
        g_gpu.labels[li].size[1] = h;
    }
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
    *(void **)((uint8_t *)l + 0x1f4u) = &g_fake_font_obj;
    int li = label_idx_of(l);
    if (li >= 0) g_gpu.labels[li].font = f;
}
void mock_FN_LAYER_SET_ACTIVE(void *layer, int act) {
    g_cnt.layer_calls++;
    if (layer == (void *)g_fake_layer) g_gpu.layer_active = act ? 1 : 0;
}
void mock_FN_LAYER_SET_CLEAR(void *layer, int clr) {
    if (layer == (void *)g_fake_layer) g_gpu.layer_clear = clr ? 1 : 0;
}
void mock_FN_WGT_SET_ANIMATE(void *w, int on) { (void)w; (void)on; }
void mock_FN_LAYER_MOVE_LAST(void *layer) {
    (void)layer;
    g_cnt.layer_calls++;
}
uint32_t mock_FN_ID_GEN(const char *name) {
    uint32_t h = 2166136261u;
    while (name && *name) { h = (h ^ (uint8_t)*name++) * 16777619u; }
    return h ? h : 1u;
}
void *mock_FN_WS_GET_INSTANCE(void) { return (void *)g_fake_ws; }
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
struct zvc_fsys_api;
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

uint64_t harness_text_setter_calls(void) {
    return g_cnt.label_set_text;
}

uint64_t harness_layer_calls(void) {
    return g_cnt.layer_calls;
}

uint32_t harness_ui_ctx_sizeof(void) {
    return (uint32_t)sizeof(struct ui_ctx);
}

int32_t harness_used_panels(void) {
    return CINE_APP->ui.used_panels;
}

int32_t harness_used_labels(void) {
    return CINE_APP->ui.used_labels;
}

int32_t harness_active_view(void) {
    return (int32_t)CINE_APP->active_view;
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

void harness_menu_open(void) {
    CINE_APP->active_view = CINE_VIEW_MENU;
    CINE_APP->hud_suppressed = 0u;
    CINE_APP->playback_active = 0u;
    cine_menu_render(CINE_APP);
}

void harness_menu_render(void) {
    cine_menu_render(CINE_APP);
}

void harness_menu_key(uint32_t key) {
    cine_menu_handle_key(CINE_APP, key);
}

void harness_menu_touch(int x, int y, int pressed) {
    cine_menu_handle_touch(CINE_APP, x, y, pressed);
}

void harness_render_lp(void) {
    cine_lp_open(CINE_APP);
    cine_lp_render(CINE_APP);
}

void harness_render_big6(void) {
    CINE_APP->active_view = CINE_VIEW_BIG6;
    cine_big6_render(CINE_APP);
}

void harness_render_dbl(int prev) {
    CINE_APP->active_view = prev ? CINE_VIEW_DBL_PREV : CINE_VIEW_DOUBLE;
    cine_dbl_render(CINE_APP);
}

void harness_render_hud(int frame_guide, int rec_tally, int is_rec, int rec_sec, int fc_mode) {
    CINE_APP->active_view = CINE_VIEW_NONE;
    CINE_APP->frame_guide = frame_guide;
    CINE_APP->rec_tally = rec_tally;
    CINE_APP->tel_is_rec = is_rec;
    CINE_APP->tel_rec_sec = rec_sec;
    CINE_APP->fc_mode = fc_mode;
    CINE_APP->hud_suppressed = 0u;
    CINE_APP->playback_active = 0u;
    cine_hud_render(CINE_APP);
}

int harness_reinit_ui(void) {
    ui_teardown(&CINE_APP->ui);
    return ui_init(&CINE_APP->ui, CINE_APP->ws_sys, "CINE_A7C_V3_UI");
}

void harness_teardown_ui_only(void) {
    ui_teardown(&CINE_APP->ui);
}

void harness_corrupt_label0_font(void) {
    memset(CINE_APP->ui.labels[0] + 0x2b4u, 0, 4u);
}

void harness_restore_label0_font(void) {
    uint32_t font_id = FONT_SONY_CJK;
    memcpy(CINE_APP->ui.labels[0] + 0x2b4u, &font_id, sizeof(font_id));
}

void harness_set_nav(int32_t tab, int32_t focus_col, int32_t item) {
    CINE_APP->cm_tab = tab;
    CINE_APP->cm_focus_col = focus_col;
    CINE_APP->cm_item = item;
}

void harness_set_hud_fields(int32_t guide, int32_t matte, int32_t mark, int32_t tally) {
    CINE_APP->frame_guide = guide;
    CINE_APP->matte_dim = matte;
    CINE_APP->center_mark = mark;
    CINE_APP->rec_tally = tally;
}

void harness_set_look_fields(int32_t sel, int32_t last_sel, int32_t active_cnt,
                             int32_t strength10, int32_t ab_orig, int32_t fc_mode) {
    struct cine_app *a = CINE_APP;
    a->lp_sel = sel;
    a->lp_last_sel = last_sel;
    a->lp_active_count = active_cnt;
    a->lp_ab_orig = ab_orig;
    a->fc_mode = fc_mode;
    int32_t slot = (sel > 0) ? sel : last_sel;
    if (slot >= 0 && slot < LP_TOTAL_ITEMS) {
        a->slot_adj[slot].strength10 = (uint8_t)strength10;
    }
}

void harness_set_cine_fields(int32_t br, int32_t c422, int32_t lock_mode,
                             int32_t opengate, int32_t og_hooked) {
    struct cine_app *a = CINE_APP;
    a->venc_bitrate = br;
    a->venc_422 = c422;
    a->rec_lock_mode = lock_mode;
    a->venc_opengate = opengate;
    a->og_tkhd_hooked = og_hooked;
}

void harness_set_sys_fields(int32_t hold_trash, int32_t sw_picker, int32_t sw_menu) {
    struct cine_app *a = CINE_APP;
    a->opt_hold_trash = hold_trash;
    a->opt_swipe_picker = sw_picker;
    a->opt_swipe_menu = sw_menu;
}

void harness_set_dbl_pill(int32_t busy, int32_t pct, int32_t auto_stage,
                          uint32_t saved_until_ms, const char *name_a, const char *out_name) {
    struct cine_app *a = CINE_APP;
    a->dbl_busy = busy;
    a->dbl_pct = pct;
    a->dbl_auto_stage = auto_stage;
    a->dbl_saved_until_ms = saved_until_ms;
    if (name_a) {
        memset(a->dbl_name_a, 0, sizeof(a->dbl_name_a));
        strncpy(a->dbl_name_a, name_a, sizeof(a->dbl_name_a) - 1u);
    }
    if (out_name) {
        memset(a->dbl_out_name, 0, sizeof(a->dbl_out_name));
        strncpy(a->dbl_out_name, out_name, sizeof(a->dbl_out_name) - 1u);
    }
}

void harness_mutate_look_name_bytes(int32_t slot, const uint8_t *raw, uint32_t n) {
    if (slot < 0 || slot >= LP_TOTAL_ITEMS) return;
    memset(CINE_APP->look_names[slot], 0, 32u);
    if (raw && n > 0u) {
        if (n > 31u) n = 31u;
        memcpy(CINE_APP->look_names[slot], raw, n);
    }
}

void harness_mutate_dbl_strings_bytes(const uint8_t *na, uint32_t na_len,
                                      const uint8_t *no, uint32_t no_len) {
    struct cine_app *a = CINE_APP;
    memset(a->dbl_name_a, 0, sizeof(a->dbl_name_a));
    if (na && na_len > 0u) {
        if (na_len > sizeof(a->dbl_name_a) - 1u) na_len = (uint32_t)sizeof(a->dbl_name_a) - 1u;
        memcpy(a->dbl_name_a, na, na_len);
    }
    memset(a->dbl_out_name, 0, sizeof(a->dbl_out_name));
    if (no && no_len > 0u) {
        if (no_len > sizeof(a->dbl_out_name) - 1u) no_len = (uint32_t)sizeof(a->dbl_out_name) - 1u;
        memcpy(a->dbl_out_name, no, no_len);
    }
}

/* ---------------- Tight C Benchmark Loops (1,000 frames per round) ---------------- */

void harness_bench_item_toggle_and_scroll(uint32_t frames) {
    struct cine_app *a = CINE_APP;
    a->active_view = CINE_VIEW_MENU;
    a->cm_tab = CM_TAB_HUD;
    a->cm_focus_col = 1;
    a->cm_item = 0;
    a->frame_guide = 0;
    a->matte_dim = 0;
    a->center_mark = 0;
    a->rec_tally = 0;
    a->dbl_busy = 0;
    a->dbl_auto_stage = 0;
    a->dbl_saved_until_ms = 0u;
    cine_menu_render(a);
    memset(&g_cnt, 0, sizeof(g_cnt));

    for (uint32_t f = 0u; f < frames; f++) {
        if ((f & 3u) == 3u) {
            a->cm_item = (a->cm_item + 1) % 3; /* cycle items 0..2 */
        } else if (a->cm_item == 0) {
            a->frame_guide = (a->frame_guide + 1) % GUIDE_COUNT;
        } else if (a->cm_item == 1) {
            a->matte_dim = !a->matte_dim;
        } else {
            a->center_mark = (a->center_mark + 1) % 4;
        }
        cine_menu_render(a);
    }
}

void harness_bench_two_col_nav(uint32_t frames) {
    struct cine_app *a = CINE_APP;
    a->active_view = CINE_VIEW_MENU;
    a->cm_tab = CM_TAB_HUD;
    a->cm_focus_col = 0;
    a->cm_item = 0;
    a->dbl_busy = 0;
    a->dbl_auto_stage = 0;
    a->dbl_saved_until_ms = 0u;
    cine_menu_render(a);
    memset(&g_cnt, 0, sizeof(g_cnt));

    for (uint32_t f = 0u; f < frames; f++) {
        uint32_t step = f & 7u;
        if (step == 0u) {
            a->cm_focus_col = 1;
        } else if (step <= 4u) {
            a->cm_item = (a->cm_item + 1) % 4;
        } else if (step == 5u) {
            a->cm_focus_col = 0;
        } else {
            a->cm_tab = (a->cm_tab + 1) % CM_TAB_COUNT;
            a->cm_item = 0;
        }
        cine_menu_render(a);
    }
}

void harness_bench_focus_and_idempotent(uint32_t frames) {
    struct cine_app *a = CINE_APP;
    a->active_view = CINE_VIEW_MENU;
    a->cm_tab = CM_TAB_CINE;
    a->cm_focus_col = 0;
    a->cm_item = 1;
    a->dbl_busy = 0;
    a->dbl_auto_stage = 0;
    a->dbl_saved_until_ms = 0u;
    cine_menu_render(a);
    memset(&g_cnt, 0, sizeof(g_cnt));

    for (uint32_t f = 0u; f < frames; f++) {
        if ((f & 7u) == 0u) {
            a->cm_focus_col = !a->cm_focus_col;
        }
        cine_menu_render(a);
    }
}

void harness_bench_autodbl_busy_and_scroll(uint32_t frames) {
    struct cine_app *a = CINE_APP;
    a->active_view = CINE_VIEW_MENU;
    a->cm_tab = CM_TAB_PHOTO;
    a->cm_focus_col = 1;
    a->cm_item = 0;
    a->dbl_busy = 1;
    a->dbl_pct = 1;
    a->dbl_auto_stage = 0;
    a->dbl_saved_until_ms = 0u;
    cine_menu_render(a);
    memset(&g_cnt, 0, sizeof(g_cnt));

    for (uint32_t f = 0u; f < frames; f++) {
        a->dbl_pct = (int32_t)((f % 100u) + 1u);
        if ((f & 1u) != 0u) {
            a->cm_item = (a->cm_item + 1) % 4;
        }
        cine_menu_render(a);
    }
    a->dbl_busy = 0;
    a->dbl_pct = 0;
}

void harness_bench_inplace_badge_edit(uint32_t frames) {
    struct cine_app *a = CINE_APP;
    a->active_view = CINE_VIEW_MENU;
    a->cm_tab = CM_TAB_LOOK;
    a->cm_focus_col = 1;
    a->cm_item = 2;
    a->lp_sel = 1;
    a->lp_last_sel = 1;
    a->lp_ab_orig = 0;
    a->dbl_busy = 0;
    a->dbl_auto_stage = 0;
    a->dbl_saved_until_ms = 0u;
    cine_menu_render(a);
    memset(&g_cnt, 0, sizeof(g_cnt));

    char orig = a->look_names[1][0];
    for (uint32_t f = 0u; f < frames; f++) {
        a->look_names[1][0] = (char)('A' + (f % 26u));
        if ((f & 7u) == 7u) {
            a->lp_ab_orig = !a->lp_ab_orig;
        }
        cine_menu_render(a);
    }
    a->look_names[1][0] = orig;
    a->lp_ab_orig = 0;
}

void harness_bench_cold_menu_open(uint32_t frames) {
    struct cine_app *a = CINE_APP;
    a->cm_tab = CM_TAB_HUD;
    a->cm_focus_col = 0;
    a->cm_item = 0;
    a->frame_guide = 2; /* 2.39:1 guide active on Live View */
    a->matte_dim = 0;
    a->center_mark = 0;
    a->rec_tally = 0;
    a->fc_mode = 0;
    a->dbl_busy = 0;
    a->dbl_auto_stage = 0;
    a->dbl_saved_until_ms = 0u;
    a->hud_suppressed = 0u;
    a->playback_active = 0u;
    memset(&g_cnt, 0, sizeof(g_cnt));

    for (uint32_t f = 0u; f < frames; f++) {
        a->active_view = CINE_VIEW_NONE;
        cine_hud_render(a);
        a->active_view = CINE_VIEW_MENU;
        cine_menu_render(a);
    }
}
"""


def _strip_menu_fast_from_state_h(state_h: str) -> str:
    state_h = state_h.replace(
        "void cine_menu_render_fast(struct cine_app *app);\n"
        "#define cine_menu_render(app) cine_menu_render_fast(app)\n",
        "",
    )
    return state_h


def _strip_menu_fast_from_menu_c(menu_c: str) -> str:
    out = menu_c.replace("#undef cine_menu_render\n", "", 1)
    start_marker = "#define CM_UI_HAS_SHADOW (sizeof(struct ui_ctx) >= 76800u)\n"
    end_marker = "#define cine_menu_render(app) cine_menu_render_fast(app)\n"
    i0 = out.find(start_marker)
    i1 = out.find(end_marker)
    if i0 < 0 or i1 < 0 or i1 < i0:
        raise RuntimeError("Failed to locate CM_UI_HAS_SHADOW..cine_menu_render block in cine_menu.c")
    return out[:i0] + out[i1 + len(end_marker) :]


def _build_firmware_shared_lib(
    work_dir: Path,
    *,
    is_branch: bool,
    with_shadow_ui: bool,
) -> ctypes.CDLL:
    inc_dir = work_dir / "include"
    src_dir = work_dir / "src"
    inc_dir.mkdir(parents=True, exist_ok=True)
    src_dir.mkdir(parents=True, exist_ok=True)

    for hdr_path in sorted(FW_INC_DIR.iterdir()):
        if not hdr_path.is_file() or hdr_path.suffix != ".h":
            continue
        rel = f"firmware_src/include/{hdr_path.name}"
        if hdr_path.name == "ui_cine.h":
            live_ui_h = hdr_path.read_text(encoding="utf-8")
            if is_branch and with_shadow_ui:
                raw = live_ui_h if "ui_panel_shadow" in live_ui_h else SHADOW_UI_CINE_H
            else:
                raw = _git_show_stock(rel)
        else:
            raw = hdr_path.read_text(encoding="utf-8")
            if hdr_path.name == "cine_state.h" and not is_branch:
                raw = _strip_menu_fast_from_state_h(raw)

        if hdr_path.name == "a7c_fw203.h":
            raw = _adapt_a7c_fw203_for_host(raw)
        elif hdr_path.name == "zvc_sd.h":
            raw = _adapt_zvc_sd_for_host(raw)
        elif hdr_path.name == "dbl_fsys.h":
            raw = _adapt_dbl_fsys_for_host(raw)
        elif hdr_path.name == "dbl_jpeg.h":
            raw = raw.replace('__attribute__((optimize("O2")))', "")
        (inc_dir / hdr_path.name).write_text(raw, encoding="utf-8")

    c_files: list[str] = []
    for unit in FW_C_UNITS:
        rel = f"firmware_src/src/{unit}"
        if unit == "ui_cine.c":
            live_ui_h = (FW_INC_DIR / "ui_cine.h").read_text(encoding="utf-8")
            if is_branch and with_shadow_ui:
                raw = (
                    (FW_SRC_DIR / unit).read_text(encoding="utf-8")
                    if "ui_panel_shadow" in live_ui_h
                    else SHADOW_UI_CINE_C
                )
            else:
                raw = _git_show_stock(rel)
        elif unit == "cine_menu.c" and not is_branch:
            raw = _strip_menu_fast_from_menu_c((FW_SRC_DIR / unit).read_text(encoding="utf-8"))
        else:
            raw = (FW_SRC_DIR / unit).read_text(encoding="utf-8")

        if unit == "cine_double.c":
            raw = _adapt_sc6_for_host(raw, "dbl_sc6")
        elif unit == "cine_falsecolor.c":
            raw = _adapt_sc6_for_host(raw, "fc_sc6")
        elif unit == "cine_ogtag.c":
            raw = _adapt_sc6_for_host(raw, "og_sc6")

        out_c = src_dir / unit
        out_c.write_text(raw, encoding="utf-8")
        c_files.append(str(out_c))

    harness_c = src_dir / "host_harness.c"
    harness_c.write_text(C_HOST_HARNESS, encoding="utf-8")
    c_files.append(str(harness_c))

    out_lib = work_dir / f"libfw_menu_diff{_shared_ext()}"
    cc = _find_host_cc()
    cmd = [
        cc,
        "-O2",
        "-std=c11",
        "-shared",
        "-fPIC",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-Wno-unused-parameter",
        "-Wno-unused-function",
        "-Wno-unknown-attributes",
        "-DA7C_FW_203=1",
        f"-I{inc_dir}",
        *c_files,
        "-o",
        str(out_lib),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(
            f"Host clang -O2 compile failed (branch={is_branch}, shadow={with_shadow_ui}):\n{r.stderr}"
        )

    lib = ctypes.CDLL(str(out_lib))
    lib.harness_boot.restype = ctypes.c_int
    lib.harness_setter_calls.restype = ctypes.c_uint64
    lib.harness_text_setter_calls.restype = ctypes.c_uint64
    lib.harness_layer_calls.restype = ctypes.c_uint64
    lib.harness_ui_ctx_sizeof.restype = ctypes.c_uint32
    lib.harness_used_panels.restype = ctypes.c_int32
    lib.harness_used_labels.restype = ctypes.c_int32
    lib.harness_active_view.restype = ctypes.c_int32
    lib.harness_snapshot_bytes.restype = ctypes.c_uint32
    lib.harness_copy_snapshot.argtypes = [ctypes.c_void_p]
    lib.harness_menu_key.argtypes = [ctypes.c_uint32]
    lib.harness_menu_touch.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lib.harness_render_dbl.argtypes = [ctypes.c_int]
    lib.harness_render_hud.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    lib.harness_reinit_ui.restype = ctypes.c_int
    lib.harness_set_nav.argtypes = [ctypes.c_int32, ctypes.c_int32, ctypes.c_int32]
    lib.harness_set_hud_fields.argtypes = [ctypes.c_int32] * 4
    lib.harness_set_look_fields.argtypes = [ctypes.c_int32] * 6
    lib.harness_set_cine_fields.argtypes = [ctypes.c_int32] * 5
    lib.harness_set_sys_fields.argtypes = [ctypes.c_int32] * 3
    lib.harness_set_dbl_pill.argtypes = [
        ctypes.c_int32,
        ctypes.c_int32,
        ctypes.c_int32,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_char_p,
    ]
    lib.harness_mutate_look_name_bytes.argtypes = [
        ctypes.c_int32,
        ctypes.c_char_p,
        ctypes.c_uint32,
    ]
    lib.harness_mutate_dbl_strings_bytes.argtypes = [
        ctypes.c_char_p,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_uint32,
    ]
    lib.harness_bench_item_toggle_and_scroll.argtypes = [ctypes.c_uint32]
    lib.harness_bench_two_col_nav.argtypes = [ctypes.c_uint32]
    lib.harness_bench_focus_and_idempotent.argtypes = [ctypes.c_uint32]
    lib.harness_bench_autodbl_busy_and_scroll.argtypes = [ctypes.c_uint32]
    lib.harness_bench_inplace_badge_edit.argtypes = [ctypes.c_uint32]
    lib.harness_bench_cold_menu_open.argtypes = [ctypes.c_uint32]
    return lib


def _snapshot(lib: ctypes.CDLL) -> bytes:
    sz = int(lib.harness_snapshot_bytes())
    buf = ctypes.create_string_buffer(sz)
    lib.harness_copy_snapshot(buf)
    return buf.raw


def _summary_stats(samples: list[float]) -> tuple[float, float, float, float]:
    s = sorted(samples)
    n = len(s)
    med = statistics.median(s)
    q1 = s[n // 4]
    q3 = s[(3 * n) // 4]
    return med, (q3 - q1), s[0], s[-1]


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
            b_samples.append((time.perf_counter_ns() - t0) / 1e6)
            t0 = time.perf_counter_ns()
            fn_after()
            a_samples.append((time.perf_counter_ns() - t0) / 1e6)
        else:
            t0 = time.perf_counter_ns()
            fn_after()
            a_samples.append((time.perf_counter_ns() - t0) / 1e6)
            t0 = time.perf_counter_ns()
            fn_before()
            b_samples.append((time.perf_counter_ns() - t0) / 1e6)
    return b_samples, a_samples


class TestFirmwareCinemaMenuOsdDiff(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory[str] | None = None
    stock: ctypes.CDLL
    branch_main: ctypes.CDLL
    branch_shadow: ctypes.CDLL

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="abaycine_menu_osd_diff_")
        root = Path(cls._tmpdir.name)
        cls.stock = _build_firmware_shared_lib(
            root / "stock", is_branch=False, with_shadow_ui=False
        )
        cls.branch_main = _build_firmware_shared_lib(
            root / "branch_main", is_branch=True, with_shadow_ui=False
        )
        cls.branch_shadow = _build_firmware_shared_lib(
            root / "branch_shadow", is_branch=True, with_shadow_ui=True
        )

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._tmpdir is not None:
            cls._tmpdir.cleanup()
            cls._tmpdir = None

    def _boot_all(self) -> tuple[ctypes.CDLL, ctypes.CDLL, ctypes.CDLL]:
        for lib in (self.stock, self.branch_main, self.branch_shadow):
            self.assertEqual(int(lib.harness_boot()), 0)
        return self.stock, self.branch_main, self.branch_shadow

    def _call_all(self, method: str, *args) -> None:
        for lib in (self.stock, self.branch_main, self.branch_shadow):
            getattr(lib, method)(*args)

    def _assert_all_snapshots_equal(self, context: str) -> None:
        s_snap = _snapshot(self.stock)
        m_snap = _snapshot(self.branch_main)
        p_snap = _snapshot(self.branch_shadow)
        self.assertEqual(
            s_snap,
            m_snap,
            f"GPU snapshot mismatch (stock vs branch_main) at {context}",
        )
        self.assertEqual(
            s_snap,
            p_snap,
            f"GPU snapshot mismatch (stock vs branch_shadow) at {context}",
        )

    def test_01_payload_untouched_and_line_budget_invariants(self) -> None:
        # 1. Prebuilt binaries under payload/ must remain 100% untouched (0 B diff)
        st = subprocess.run(
            ["git", "status", "--porcelain", "--", "payload"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(st.stdout.strip(), "", f"payload/ working tree modified:\n{st.stdout}")

        df = subprocess.run(
            ["git", "diff", BASE_COMMIT, "--", "payload"],
            cwd=REPO_ROOT,
            capture_output=True,
            check=True,
        )
        self.assertEqual(len(df.stdout), 0, "payload/ differs from base commit")

        # 2. Verify compile-time CM_UI_HAS_SHADOW threshold split:
        #    branch_main (< 76,800 B) vs branch_shadow (>= 76,800 B)
        self.assertLess(int(self.branch_main.harness_ui_ctx_sizeof()), 76800)
        self.assertGreaterEqual(int(self.branch_shadow.harness_ui_ctx_sizeof()), 76800)

        # 3. On standalone branch, enforce strict -U3 base line budgets vs b3fcd71
        br = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if br == "10wh/cinema-menu-slot-targeted-osd-diff":
            hunk_re = re.compile(r"^@@ -(\d+),(\d+) \+(\d+),(\d+) @@", re.MULTILINE)

            d_state = subprocess.run(
                ["git", "diff", "-U3", BASE_COMMIT, "--", "firmware_src/include/cine_state.h"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            h_state = [(int(a), int(a) + int(b) - 1) for a, b, _, _ in hunk_re.findall(d_state)]
            self.assertEqual(len(h_state), 2, f"Expected 2 hunks in cine_state.h, got {h_state}")
            self.assertGreaterEqual(h_state[0][0], 227)
            self.assertLessEqual(h_state[0][1], 234)
            self.assertGreaterEqual(h_state[1][0], 309)
            self.assertLessEqual(h_state[1][1], 316)

            d_menu = subprocess.run(
                ["git", "diff", "-U3", BASE_COMMIT, "--", "firmware_src/src/cine_menu.c"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            h_menu = [(int(a), int(a) + int(b) - 1) for a, b, _, _ in hunk_re.findall(d_menu)]
            self.assertEqual(len(h_menu), 2, f"Expected 2 hunks in cine_menu.c, got {h_menu}")
            self.assertGreaterEqual(h_menu[0][0], 230)
            self.assertLessEqual(h_menu[0][1], 237)
            self.assertGreaterEqual(h_menu[1][0], 475)
            self.assertLessEqual(h_menu[1][1], 482)
            for s_ln, e_ln in h_menu:
                self.assertTrue(
                    e_ln < 382 or s_ln > 389,
                    f"cine_menu.c hunk {s_ln}..{e_ln} encroaches on PR 31 lines 382..389",
                )

    def test_02_armv7_cortex_a5_thumb2_pie_relocs_symtab_and_abi(self) -> None:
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
                self.skipTest(f"clang lacks ARMv7 target backend: {probe2.stderr.strip()}")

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
        forbidden_syms = ("memset", "memcpy", "memmove", "memcmp", "__aeabi_mem")

        with tempfile.TemporaryDirectory(prefix="abaycine_menu_armv7_") as td:
            tdir = Path(td)
            for opt in ("-Os", "-O2"):
                for unit in [*FW_C_UNITS, "cine_trampoline.S"]:
                    if opt == "-O2" and unit not in ("cine_menu.c", "main.c"):
                        continue
                    obj = tdir / f"{Path(unit).stem}_{opt[1:]}.o"
                    r = subprocess.run(
                        [clang, opt, *base_flags, "-c", str(FW_SRC_DIR / unit), "-o", str(obj)],
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(
                        r.returncode,
                        0,
                        f"ARMv7 {opt} compile failed for {unit}:\n{r.stderr}",
                    )
                    self.assertEqual(r.stderr.strip(), "", f"Compiler warning on {unit}: {r.stderr}")
                    relocs, undefs, defs = _parse_elf32_relocs_and_syms(obj.read_bytes())
                    for sec_name, _, rdesc in relocs:
                        if sec_name.startswith(".debug") or sec_name.startswith(".rel.ARM.exidx"):
                            continue
                        for bad in forbidden_relocs:
                            self.assertNotIn(bad, rdesc, f"{unit} ({sec_name}) emitted {rdesc}")
                    for sym in undefs:
                        for bad_s in forbidden_syms:
                            self.assertNotIn(bad_s, sym, f"{unit} ({opt}) references {sym}")

                    if unit == "cine_menu.c":
                        self.assertIn("cine_menu_render", defs)
                        self.assertIn("cine_menu_render_fast", defs)
                    elif unit == "main.c":
                        self.assertIn("cine_menu_render_fast", undefs)
                        self.assertNotIn("cine_menu_render", undefs)

            # Verify ARM32 ABI layout of struct cine_app (+128 B headroom <= 98,304 B)
            abi_c = tdir / "abi_probe.c"
            abi_o = tdir / "abi_probe.o"
            abi_c.write_text(
                '#include <stddef.h>\n#include "cine_state.h"\n'
                "__attribute__((used)) const uint32_t kAbiProbe[5] = {\n"
                "    0xC14EA7C3u,\n"
                "    (uint32_t)sizeof(struct cine_app),\n"
                "    (uint32_t)offsetof(struct cine_app, status_magic),\n"
                "    (uint32_t)sizeof(((struct cine_app *)0)->cm_ui_cache),\n"
                "    (uint32_t)offsetof(struct cine_app, cm_ui_cache)\n"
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
            pos = blob.find(struct.pack("<I", 0xC14EA7C3))
            self.assertGreaterEqual(pos, 0, "ABI probe magic missing in ARM32 object")
            _, sz_app, off_magic, sz_cache, off_cache = struct.unpack_from("<5I", blob, pos)
            self.assertEqual(off_magic, 0, "offsetof(struct cine_app, status_magic) must equal 0")
            self.assertEqual(sz_cache, 64, "cm_ui_cache must be exactly 64 bytes")
            self.assertEqual(off_cache % 4, 0, "cm_ui_cache must be 4-byte aligned on ARM32")
            self.assertLessEqual(
                sz_app + 128,
                98304,
                f"ARM32 sizeof(struct cine_app)={sz_app} (+128 B headroom) exceeds 98304 B",
            )

    def test_03_exact_slot_call_counts_and_pill_modes(self) -> None:
        self._boot_all()

        # Cold open in pill_mode == 0 -> deterministic 32 panels / 17 labels
        self._call_all("harness_menu_open")
        self._assert_all_snapshots_equal("cold menu open pill_mode 0")
        self.assertEqual(int(self.branch_main.harness_used_panels()), 32)
        self.assertEqual(int(self.branch_main.harness_used_labels()), 17)

        # Idempotent dirty tick -> literally 0 widget setter calls
        for lib in (self.branch_main, self.branch_shadow):
            lib.harness_clear_counters()
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("idempotent dirty tick")
        self.assertEqual(int(self.branch_main.harness_setter_calls()), 0)
        self.assertEqual(int(self.branch_shadow.harness_setter_calls()), 0)

        # Enter right column (cm_focus_col: 0 -> 1) -> 8 setter calls
        for lib in (self.branch_main, self.branch_shadow):
            lib.harness_clear_counters()
        self._call_all("harness_menu_key", KEY_RIGHT_PRESS)
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("focus col 0 -> 1")
        self.assertEqual(int(self.branch_main.harness_setter_calls()), 8)
        self.assertLessEqual(int(self.branch_shadow.harness_setter_calls()), 8)

        # Toggle Aspect Guide (item 0) -> literally 1 setter call (FN_LABEL_SET_TEXT on labels[9])
        for lib in (self.branch_main, self.branch_shadow):
            lib.harness_clear_counters()
        self._call_all("harness_menu_key", KEY_ENTER_PRESS)
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("toggle aspect guide")
        self.assertEqual(int(self.branch_main.harness_setter_calls()), 1)
        self.assertEqual(int(self.branch_main.harness_text_setter_calls()), 1)
        self.assertEqual(int(self.branch_shadow.harness_setter_calls()), 1)

        # Scroll down right column (cm_item: 0 -> 1) -> 8 color setter calls, 0 text setters
        for lib in (self.branch_main, self.branch_shadow):
            lib.harness_clear_counters()
        self._call_all("harness_menu_key", KEY_DOWN_PRESS)
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("item 0 -> 1 scroll")
        self.assertEqual(int(self.branch_main.harness_setter_calls()), 8)
        self.assertEqual(int(self.branch_main.harness_text_setter_calls()), 0)
        self.assertLessEqual(int(self.branch_shadow.harness_setter_calls()), 8)

        # pill_mode 0 -> 1 (Auto 2-Shot stage 1) -> 34 panels / 18 labels
        self._call_all("harness_set_dbl_pill", 0, 0, 1, 0, b"DSC00012.JPG", b"DBL_0007.JPG")
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("pill_mode 0 -> 1 stage 1")
        self.assertEqual(int(self.branch_main.harness_used_panels()), 34)
        self.assertEqual(int(self.branch_main.harness_used_labels()), 18)

        # pill_mode 1 -> 1 (stage 2 & saved toast) -> 1 setter call
        for lib in (self.branch_main, self.branch_shadow):
            lib.harness_clear_counters()
        self._call_all("harness_set_dbl_pill", 0, 0, 2, 0, b"DSC00012.JPG", b"DBL_0007.JPG")
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("pill_mode 1 stage 2")
        self.assertEqual(int(self.branch_main.harness_setter_calls()), 1)

        self._call_all("harness_set_dbl_pill", 0, 0, 0, 2500, b"DSC00012.JPG", b"DBL_0007.JPG")
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("pill_mode 1 saved toast")

        # pill_mode 1 -> 2 (dbl_busy=1, pct=40%) -> 35 panels / 18 labels (panels[34] single ui_rect h=4)
        self._call_all("harness_set_dbl_pill", 1, 40, 0, 0, b"DSC00012.JPG", b"DBL_0007.JPG")
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("pill_mode 1 -> 2 pct 40")
        self.assertEqual(int(self.branch_main.harness_used_panels()), 35)
        self.assertEqual(int(self.branch_main.harness_used_labels()), 18)

        # Steady pill_mode 2 progress step (40% -> 50%) -> 2 setter calls (panels[34] width + labels[17] text)
        for lib in (self.branch_main, self.branch_shadow):
            lib.harness_clear_counters()
        self._call_all("harness_set_dbl_pill", 1, 50, 0, 0, b"DSC00012.JPG", b"DBL_0007.JPG")
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("pill_mode 2 pct 40 -> 50")
        self.assertEqual(int(self.branch_main.harness_setter_calls()), 2)
        self.assertLessEqual(int(self.branch_shadow.harness_setter_calls()), 2)

        # Shrink pill_mode 2 -> 1 -> 0 and 0 -> 2 -> 0
        self._call_all("harness_set_dbl_pill", 0, 0, 1, 0, b"DSC00013.JPG", b"DBL_0008.JPG")
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("pill_mode 2 -> 1")
        self.assertEqual(int(self.branch_main.harness_used_panels()), 34)
        self.assertEqual(int(self.branch_main.harness_used_labels()), 18)

        self._call_all("harness_set_dbl_pill", 0, 0, 0, 0, b"DSC00013.JPG", b"DBL_0008.JPG")
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("pill_mode 1 -> 0")
        self.assertEqual(int(self.branch_main.harness_used_panels()), 32)
        self.assertEqual(int(self.branch_main.harness_used_labels()), 17)

        self._call_all("harness_set_dbl_pill", 1, 1, 0, 0, b"DSC00013.JPG", b"DBL_0008.JPG")
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("pill_mode 0 -> 2 pct 1 (clamped fw=8)")
        self.assertEqual(int(self.branch_main.harness_used_panels()), 35)
        self.assertEqual(int(self.branch_main.harness_used_labels()), 18)

        self._call_all("harness_set_dbl_pill", 0, 0, 0, 0, b"DSC00013.JPG", b"DBL_0008.JPG")
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("pill_mode 2 -> 0")
        self.assertEqual(int(self.branch_main.harness_used_panels()), 32)
        self.assertEqual(int(self.branch_main.harness_used_labels()), 17)

    def test_04_badge_mutations_tab_sig_and_corruption_guards(self) -> None:
        self._boot_all()
        self._call_all("harness_menu_open")

        # 1. Header Look badge in-place mutations, UTF-8 boundary, and "STOCK" color-only flip
        self._call_all("harness_set_look_fields", 2, 2, 56, 8, 0, 0)
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("select look slot 2")

        for nm in (
            b"ETERNA CINE 3D",
            b"KODAK\xe2\x98\x852383\xe6\x98\xa0\xe7\x94\xbbLUT_LONG",
            b"",
            b"STOCK",
        ):
            self._call_all("harness_mutate_look_name_bytes", 2, nm, len(nm))
            self._call_all("harness_menu_render")
            self._assert_all_snapshots_equal(f"in-place look_names[2]={nm!r}")

        # Same "STOCK" badge text, but lp_sel: 2 -> 0 flips badge_amber 1 -> 0 (amber -> dim)
        self._call_all("harness_set_look_fields", 0, 2, 56, 8, 0, 0)
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("same text STOCK amber -> dim")

        # 2. Sweep every tab_sig field across all 5 tabs (+ out-of-range cm_tab/cm_item)
        for tab in (CM_TAB_HUD, CM_TAB_LOOK, CM_TAB_CINE, CM_TAB_PHOTO, CM_TAB_SYSTEM, -1, 5):
            for col in (0, 1, 2):
                for item in (-1, 0, 1, 2, 3, 5):
                    self._call_all("harness_set_nav", tab, col, item)
                    self._call_all("harness_menu_render")
                    self._assert_all_snapshots_equal(f"nav tab={tab} col={col} item={item}")

        self._call_all("harness_set_nav", CM_TAB_CINE, 1, 3)
        for og in (0, 1):
            for hooked in (0, 1):
                for br in (0, 1, 2):
                    for c4 in (0, 1, 2):
                        for rl in (0, 1, 2, 3):
                            self._call_all("harness_set_cine_fields", br, c4, rl, og, hooked)
                            self._call_all("harness_menu_render")
                            self._assert_all_snapshots_equal(
                                f"cine sig br={br} c4={c4} rl={rl} og={og} hk={hooked}"
                            )

        # 3. Cross-view, ui_teardown/ui_init, and font corruption guards
        for label, action in (
            ("BIG6", lambda: self._call_all("harness_render_big6")),
            ("PICKER", lambda: self._call_all("harness_render_lp")),
            ("DOUBLE", lambda: self._call_all("harness_render_dbl", 0)),
            ("DBL_PREV", lambda: self._call_all("harness_render_dbl", 1)),
            ("HUD_ON", lambda: self._call_all("harness_render_hud", 2, 2, 1, 88, 1)),
            ("HUD_OFF", lambda: self._call_all("harness_render_hud", 0, 0, 0, 0, 0)),
        ):
            action()
            self._call_all("harness_menu_open")
            self._assert_all_snapshots_equal(f"return to MENU after {label}")

        # Attached font corruption at ui->labels[0] + 0x2b4 must force clean full rebuild
        self._call_all("harness_corrupt_label0_font")
        for lib in (self.branch_main, self.branch_shadow):
            lib.harness_clear_counters()
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("font corruption rebuild")
        self.assertGreater(int(self.branch_main.harness_setter_calls()), 200)
        self.assertGreater(int(self.branch_shadow.harness_setter_calls()), 200)

        self._call_all("harness_restore_label0_font")
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("font restored rebuild")

        # ui_teardown alone (detached render) followed by ui_init re-attach
        self._call_all("harness_teardown_ui_only")
        self._call_all("harness_menu_render")
        self._assert_all_snapshots_equal("detached render after ui_teardown")

        for lib in (self.stock, self.branch_main, self.branch_shadow):
            self.assertEqual(int(lib.harness_reinit_ui()), 0)
        self._call_all("harness_menu_open")
        self._assert_all_snapshots_equal("render after ui_reinit")

    def test_05_chaos_3200_frames_bit_exact_gpu_snapshot_parity(self) -> None:
        self._boot_all()
        self._call_all("harness_menu_open")
        self._assert_all_snapshots_equal("chaos frame 0")

        rng = random.Random(0xC14EA7C3)
        keys = (
            KEY_UP_PRESS,
            KEY_DOWN_PRESS,
            KEY_LEFT_PRESS,
            KEY_RIGHT_PRESS,
            KEY_ENTER_PRESS,
            KEY_WHEEL_CW,
            KEY_WHEEL_CCW,
        )
        utf8_samples = (
            b"PROVIA/STD",
            b"VELVIA/VIVID",
            b"STOCK",
            b"",
            b"ARRI\xc2\xb7709\xe6\xa0\x87\xe5\x87\x86",
            b"BAD_UTF8_\xff\xfe_TAIL",
            b"VERY_LONG_CUSTOM_3DLUT_NAME_123456789",
        )
        dbl_names = (
            b"DSC00001.JPG",
            b"DSC09999.JPG",
            b"PHOTO_\xe5\x86\x99\xe7\x9c\x9f_01.JPG",
            b"TRUNC_\xf0\x9f\x8e_X.JPG",
        )

        chaos_frames = 3250
        for step in range(1, chaos_frames + 1):
            op = rng.randrange(100)
            if op < 24:
                # Key navigation (avoid opening external views via item activate on view-jump items)
                k = rng.choice(keys)
                self._call_all("harness_menu_key", k)
                if int(self.stock.harness_active_view()) != 1:
                    self._call_all("harness_menu_open")
                else:
                    self._call_all("harness_menu_render")
            elif op < 34:
                # Touchscreen tap inside left tabs or right items
                if rng.randrange(2) == 0:
                    t = rng.randrange(CM_TAB_COUNT)
                    tx, ty = 100, 118 + t * 49
                else:
                    i = rng.randrange(4)
                    tx, ty = 320, 125 + i * 62
                self._call_all("harness_menu_touch", tx, ty, 1)
                if int(self.stock.harness_active_view()) != 1:
                    self._call_all("harness_menu_open")
                else:
                    self._call_all("harness_menu_render")
            elif op < 48:
                # Randomize HUD & navigation state (including out-of-range cm_item from BIG 6)
                self._call_all(
                    "harness_set_nav",
                    rng.choice([0, 1, 2, 3, 4, -1, 5]),
                    rng.choice([0, 1, 2]),
                    rng.choice([-1, 0, 1, 2, 3, 4, 5]),
                )
                self._call_all(
                    "harness_set_hud_fields",
                    rng.randint(-1, GUIDE_COUNT),
                    rng.randint(0, 1),
                    rng.randint(-1, 4),
                    rng.randint(-1, 4),
                )
                self._call_all("harness_menu_render")
            elif op < 62:
                # Randomize Look & Cine & System fields
                self._call_all(
                    "harness_set_look_fields",
                    rng.randint(0, 18),
                    rng.randint(0, 18),
                    rng.choice([0, 18, 56, 64]),
                    rng.choice([0, 1, 2, 5, 10, 12]),
                    rng.randint(0, 1),
                    rng.randint(-1, 5),
                )
                self._call_all(
                    "harness_set_cine_fields",
                    rng.randint(-1, 3),
                    rng.randint(-1, 3),
                    rng.randint(-1, 4),
                    rng.randint(0, 1),
                    rng.randint(0, 1),
                )
                self._call_all(
                    "harness_set_sys_fields",
                    rng.randint(0, 1),
                    rng.randint(0, 1),
                    rng.randint(0, 1),
                )
                self._call_all("harness_menu_render")
            elif op < 76:
                # Randomize Auto-DBL pill across pill_mode 0, 1, and 2
                pm_pick = rng.randrange(4)
                if pm_pick == 0:
                    self._call_all("harness_set_dbl_pill", 0, 0, 0, 0, None, None)
                elif pm_pick == 1:
                    self._call_all(
                        "harness_set_dbl_pill",
                        0,
                        0,
                        rng.choice([1, 2]),
                        0,
                        None,
                        None,
                    )
                elif pm_pick == 2:
                    self._call_all("harness_set_dbl_pill", 0, 0, 0, 1500, None, None)
                else:
                    self._call_all(
                        "harness_set_dbl_pill",
                        1,
                        rng.choice([-5, 0, 1, 2, 15, 50, 99, 100, 115]),
                        rng.choice([0, 1, 2]),
                        rng.choice([0, 1500]),
                        None,
                        None,
                    )
                na = rng.choice(dbl_names)
                no = rng.choice(dbl_names)
                self._call_all("harness_mutate_dbl_strings_bytes", na, len(na), no, len(no))
                self._call_all("harness_menu_render")
            elif op < 86:
                # In-place look_names[] mutation (including UTF-8 & invalid trailing bytes)
                slot = rng.randint(0, 18)
                nm = rng.choice(utf8_samples)
                self._call_all("harness_mutate_look_name_bytes", slot, nm, len(nm))
                self._call_all("harness_menu_render")
            elif op < 92:
                # Idempotent dirty re-render
                self._call_all("harness_menu_render")
            elif op < 98:
                # Cross-view hop then reopen Cinema Menu
                which = rng.randrange(6)
                if which == 0:
                    self._call_all("harness_render_big6")
                elif which == 1:
                    self._call_all("harness_render_lp")
                elif which == 2:
                    self._call_all("harness_render_dbl", 0)
                elif which == 3:
                    self._call_all("harness_render_dbl", 1)
                elif which == 4:
                    self._call_all("harness_render_hud", 3, 2, 1, step, 2)
                else:
                    self._call_all("harness_render_hud", 0, 0, 0, 0, 0)
                self._call_all("harness_menu_open")
            else:
                # Lifecycle / font corruption chaos
                if rng.randrange(2) == 0:
                    self._call_all("harness_corrupt_label0_font")
                    self._call_all("harness_menu_render")
                    self._call_all("harness_restore_label0_font")
                    self._call_all("harness_menu_render")
                else:
                    for lib in (self.stock, self.branch_main, self.branch_shadow):
                        self.assertEqual(int(lib.harness_reinit_ui()), 0)
                    self._call_all("harness_menu_open")

            self._assert_all_snapshots_equal(f"chaos frame {step} (op={op})")

    def run_21_round_benchmarks(
        self, verbose: bool = False
    ) -> list[tuple[str, float, float, float, int, int]]:
        self._boot_all()
        frames = 1000
        workloads = [
            (
                "Right-column item toggle & D-pad scroll x 1,000 frames",
                "harness_bench_item_toggle_and_scroll",
            ),
            (
                "2-column Cinema Menu tab + item navigation x 1,000 frames",
                "harness_bench_two_col_nav",
            ),
            (
                "Column focus flip & idempotent dirty ticks x 1,000 frames",
                "harness_bench_focus_and_idempotent",
            ),
            (
                "[Bad cond] Auto-DBL 1..100% progress + item scroll x 1,000 frames",
                "harness_bench_autodbl_busy_and_scroll",
            ),
            (
                "[Bad cond] In-place look_names[lp_sel] edit & A/B flip x 1,000 frames",
                "harness_bench_inplace_badge_edit",
            ),
            (
                "[Honest ~1.0x] Cold Menu open from Live View HUD x 1,000 frames",
                "harness_bench_cold_menu_open",
            ),
        ]

        # 500 MHz ARM Cortex-A5 (3.8x host CPU scale) + 0.35 us/call (0.00035 ms/call) libObj.so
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
        rows = self.run_21_round_benchmarks(verbose=False)
        self.assertEqual(len(rows), 6)
        self.assertGreater(rows[0][3], 4.0, f"Expected >4x host speedup on item toggle/scroll, got {rows[0][3]:.2f}x")
        self.assertGreater(rows[1][3], 4.0, f"Expected >4x host speedup on 2-col nav, got {rows[1][3]:.2f}x")
        self.assertGreater(rows[2][3], 6.0, f"Expected >6x host speedup on focus/idempotent, got {rows[2][3]:.2f}x")
        self.assertGreater(rows[3][3], 3.0, f"Expected >3x host speedup on Auto-DBL+scroll, got {rows[3][3]:.2f}x")
        self.assertGreater(rows[4][3], 4.0, f"Expected >4x host speedup on in-place badge edit, got {rows[4][3]:.2f}x")
        self.assertGreater(rows[5][3], 0.80, f"Unexpected regression on cold Menu open: {rows[5][3]:.2f}x")


if __name__ == "__main__":
    if "--bench" in sys.argv:
        sys.argv.remove("--bench")
        case = TestFirmwareCinemaMenuOsdDiff(
            "test_06_21_round_interleaved_measured_and_simulated_benchmarks"
        )
        TestFirmwareCinemaMenuOsdDiff.setUpClass()
        try:
            case.run_21_round_benchmarks(verbose=True)
        finally:
            TestFirmwareCinemaMenuOsdDiff.tearDownClass()
    else:
        unittest.main()
