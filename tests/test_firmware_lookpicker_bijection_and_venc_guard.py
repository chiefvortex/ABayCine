#!/usr/bin/env python3
"""
Pure-stdlib verification & 21-round interleaved benchmark suite for:
  1. LookPicker O(1) LP_FILTER_ALL arithmetic & cached O(1) category filter bijection
     (with automatic invalidation on lp_set_filter and pack-total changes)
  2. Idempotent Tune / LookPicker UI short-circuits (lp_set_param, lp_enter_zone2,
     lp_select_tune, warm cine_lp_open, OFF tab, and Look row taps)
  3. Kernel /proc/cine_venc live-RAM sentinel deduplication, init_module live state
     recovery across rmmod/insmod, and automatic self-healing on RTOS RAM resets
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
import zlib

# Strictly block any real USB / libusb hardware access in this test process
for _usb_mod in ("usb", "usb.core", "usb.util", "usb.backend", "libusb_package"):
    sys.modules.setdefault(_usb_mod, None)  # type: ignore[arg-type]

REPO_ROOT = Path(__file__).resolve().parents[1]
FW_DIR = REPO_ROOT / "firmware_src"
FW_INC_DIR = FW_DIR / "include"
FW_SRC_DIR = FW_DIR / "src"
FW_KRN_DIR = FW_DIR / "kernel"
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

LP_FILTER_ALL = 0
LP_FILTER_FUJI = 1
LP_FILTER_SONY = 2
LP_FILTER_CINE = 3
LP_FILTER_FILM = 4

PAR_CONTRAST = 0
PAR_HIGHLIGHT = 1
PAR_SHADOW = 2
PAR_FADE = 3
PAR_SATURATION = 4
PAR_STRENGTH = 5
PAR_WB_BA = 6
PAR_WB_GM = 7
PAR_SPLIT_SH = 8
PAR_SPLIT_HI = 9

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


def _parse_elf32_relocs_and_undef_syms(elf_bytes: bytes) -> tuple[list[tuple[str, int, str]], list[str]]:
    """Pure-Python ELF32 little-endian relocation & undefined-symbol inspector."""
    if elf_bytes[:4] != b"\x7fELF" or elf_bytes[4] != 1 or elf_bytes[5] != 1:
        raise ValueError("Expected 32-bit little-endian ARM ELF object")
    e_shoff, _, _, _, _, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<IIHHHHHH", elf_bytes, 32)

    sections = [
        struct.unpack_from("<10I", elf_bytes, e_shoff + i * e_shentsize)
        for i in range(e_shnum)
    ]
    shstr_off, shstr_sz = sections[e_shstrndx][4], sections[e_shstrndx][5]
    shstr = elf_bytes[shstr_off : shstr_off + shstr_sz]

    def _cstr(blob: bytes, idx: int) -> str:
        end = blob.find(b"\x00", idx)
        return blob[idx : (end if end >= 0 else len(blob))].decode("latin1")

    sym_names_by_sec: dict[int, list[str]] = {}
    undef_syms: list[str] = []

    for s_idx, sh in enumerate(sections):
        if sh[1] == 2:  # SHT_SYMTAB
            sym_off, sym_sz, str_sec, _, entsz = sh[4], sh[5], sh[6], sh[7], sh[9] or 16
            str_off, str_sz = sections[str_sec][4], sections[str_sec][5]
            strtab = elf_bytes[str_off : str_off + str_sz]
            names: list[str] = []
            for pos in range(0, sym_sz, entsz):
                st_name, _, _, st_info, _, st_shndx = struct.unpack_from("<IIIBBH", elf_bytes, sym_off + pos)
                nm = _cstr(strtab, st_name)
                names.append(nm)
                if st_shndx == 0 and nm and (st_info >> 4) != 0:
                    undef_syms.append(nm)
            sym_names_by_sec[s_idx] = names

    arm_reloc_names = {
        2: "R_ARM_ABS32",
        3: "R_ARM_REL32",
        10: "R_ARM_THM_CALL",
        21: "R_ARM_GLOB_DAT",
        22: "R_ARM_JUMP_SLOT",
        24: "R_ARM_GOTOFF32",
        25: "R_ARM_BASE_PREL",
        26: "R_ARM_GOT_BREL",
        27: "R_ARM_PLT32",
        28: "R_ARM_CALL",
        29: "R_ARM_JUMP24",
        30: "R_ARM_THM_JUMP24",
        38: "R_ARM_TARGET1",
        43: "R_ARM_MOVW_ABS_NC",
        44: "R_ARM_MOVT_ABS",
        45: "R_ARM_MOVW_PREL_NC",
        46: "R_ARM_MOVT_PREL",
        47: "R_ARM_THM_MOVW_ABS_NC",
        48: "R_ARM_THM_MOVT_ABS",
        49: "R_ARM_THM_MOVW_PREL_NC",
        50: "R_ARM_THM_MOVT_PREL",
        96: "R_ARM_GOT_PREL",
    }

    relocs: list[tuple[str, int, str]] = []
    for sh in sections:
        sh_name, sh_type, _, _, sh_off, sh_sz, sh_link, _, _, sh_entsz = sh
        if sh_type not in (4, 9):
            continue
        sec_name = _cstr(shstr, sh_name)
        entsz = sh_entsz or (12 if sh_type == 4 else 8)
        syms = sym_names_by_sec.get(sh_link, [])
        for pos in range(0, sh_sz, entsz):
            _, r_info = struct.unpack_from("<II", elf_bytes, sh_off + pos)
            r_type = r_info & 0xFF
            r_sym = r_info >> 8
            r_name = arm_reloc_names.get(r_type, f"R_ARM_{r_type}")
            s_name = syms[r_sym] if r_sym < len(syms) else ""
            relocs.append((sec_name, r_type, f"{r_name}:{s_name}"))
    return relocs, undef_syms


def _build_zvlook01_bundle(specs: list[tuple[str, str, int]]) -> bytes:
    """Build a valid CRC-verified ZVLOOK01 .BIN bundle with 1..18 3D LUT looks."""
    cnt = len(specs)
    rec_size = 2160
    hdr = struct.pack("<8sHHHH4I", b"ZVLOOK01", 1, cnt, rec_size, 0, 0, 0, 0, 0)
    recs = bytearray()
    for idx, (key_id, disp_name, seed) in enumerate(specs):
        rec = bytearray(rec_size)
        kb = key_id.encode("utf-8")[:31]
        nb = disp_name.encode("utf-8")[:63]
        rec[0 : len(kb)] = kb
        rec[32 : 32 + len(nb)] = nb
        rec[96] = 1
        rec[97] = 1
        mat = [1024 + ((seed + idx * 7) % 41) - 20, -10, 6, -5, 1024, 4, 3, -7, 1024 - ((seed + idx) % 17)]
        for m_i, mv in enumerate(mat):
            struct.pack_into("<h", rec, 112 + m_i * 2, mv)
        coefs = [-12, 10, -6, 15, 32, 64, 96, 128]
        for c_i, cv in enumerate(coefs):
            struct.pack_into("<h", rec, 132 + c_i * 2, cv)
        for g_i in range(96):
            struct.pack_into("<I", rec, 148 + g_i * 4, min(1023, (g_i * 10 + (seed & 7)) & 0x3FF))
        for q_i in range(405):
            dy = (((q_i + seed + idx) % 31) - 15) & 0x7F
            dcb = (((q_i * 3 + seed) % 41) - 20) & 0x7F
            dcr = (((q_i * 5 + idx) % 37) - 18) & 0x7F
            struct.pack_into("<I", rec, 532 + q_i * 4, (dcr << 16) | (dcb << 8) | dy)
        rcrc = zlib.crc32(bytes(rec[:-4])) & 0xFFFFFFFF
        struct.pack_into("<I", rec, rec_size - 4, rcrc)
        recs.extend(rec)
    body = hdr + bytes(recs)
    fcrc = zlib.crc32(body) & 0xFFFFFFFF
    return body + struct.pack("<I", fcrc)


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


C_LP_EXPORT_WRAPPER = r"""
/* Export thin C wrappers around static LookPicker filter & tune helpers for direct verification */
int32_t harness_lp_filtered_count(void) {
    return (int32_t)lp_filtered_count(CINE_APP);
}
int32_t harness_lp_filtered_pos(int32_t slot) {
    return (int32_t)lp_filtered_pos(CINE_APP, slot);
}
int32_t harness_lp_filtered_slot_at(int32_t target_pos) {
    return lp_filtered_slot_at(CINE_APP, (int)target_pos);
}
void harness_lp_set_filter_call(int32_t filter) {
    lp_set_filter(CINE_APP, filter);
}
void harness_lp_set_param_call(int32_t idx, int32_t val) {
    lp_set_param(CINE_APP, (int)idx, val);
}
void harness_lp_enter_zone2_call(void) {
    lp_enter_zone2(CINE_APP);
}
void harness_lp_select_tune_call(int32_t param) {
    lp_select_tune(CINE_APP, param);
}
int32_t harness_lp_get_param_call(int32_t slot, int32_t idx) {
    return lp_get_param(&CINE_APP->slot_adj[slot], (int)idx);
}
"""

C_SMOD_HARNESS = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

volatile uint32_t g_mock_playback_state = 0u;
static uint32_t   g_now_ms = 1000u;
static uintptr_t  g_fake_vtable[48];
static uint8_t    g_fake_ws_sys[64];
static uint8_t    g_fake_infra[64];
static uint8_t    g_fake_layer[64];

struct mock_panel_state {
    float    x, y, w, h;
    float    ew, eh;
    uint8_t  fill[4];
    uint8_t  ecolor[4];
    uint32_t layer_id;
    uint8_t  ctor_ok;
    uint8_t  pad[3];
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
    uint8_t  pad[3];
};

struct mock_gpu_snapshot {
    struct mock_panel_state panels[72];
    struct mock_label_state labels[36];
    int32_t  layer_active;
    int32_t  layer_clear;
};

static struct mock_gpu_snapshot g_gpu;

static uint64_t g_proc_lut_opens = 0;
static uint64_t g_proc_lut_writes = 0;
static uint64_t g_proc_lut_closes = 0;
static uint64_t g_zvc_catalog_calls = 0;
static uint64_t g_zvc_load_calls = 0;
static uint64_t g_zvc_apply_calls = 0;
static uint64_t g_ui_widget_calls = 0;
static uint64_t g_lp_render_frames = 0;

static uint32_t g_last_apply_word = 0u;
static uint32_t g_last_apply_zslot = 0u;
static int      g_apply_fail_einval_once = 0;
static uint8_t  g_last_lut_pkt[2048];

/* Mock SD pack store (up to 6 packs, 64 KB each) */
#define MOCK_MAX_PACKS 6
struct mock_sd_pack {
    int      used;
    char     name[64];
    char     short_name[16];
    uint32_t bytes;
    uint32_t cluster;
    uint8_t  blob[65536];
};
static struct mock_sd_pack g_sd_packs[MOCK_MAX_PACKS];
static int g_sd_scan_idx = -1;
static int g_open_pack_fd_idx = -1;
static uint32_t g_open_pack_off = 0u;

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
void mock_FN_PANEL_DTOR(void *p) { (void)p; }
void mock_FN_LABEL_CTOR(void *l) {
    int idx = label_idx_of(l);
    if (idx >= 0) g_gpu.labels[idx].ctor_ok = 1u;
}
void mock_FN_LABEL_DTOR(void *l) { (void)l; }
void mock_FN_WIDGET_SET_LAYER(void *w, const uint32_t *lid) {
    int pidx = panel_idx_of(w);
    if (pidx >= 0) { g_gpu.panels[pidx].layer_id = lid ? *lid : 0u; return; }
    int lidx = label_idx_of(w);
    if (lidx >= 0) { g_gpu.labels[lidx].layer_id = lid ? *lid : 0u; }
}
void mock_FN_WIDGET_SET_POS(void *w, const float *pos) {
    g_ui_widget_calls++;
    int pidx = panel_idx_of(w);
    if (pidx >= 0) { g_gpu.panels[pidx].x = pos[0]; g_gpu.panels[pidx].y = pos[1]; return; }
    int lidx = label_idx_of(w);
    if (lidx >= 0) { g_gpu.labels[lidx].x = pos[0]; g_gpu.labels[lidx].y = pos[1]; }
}
void mock_FN_WIDGET_SET_COLOR(void *w, const unsigned char *col) {
    g_ui_widget_calls++;
    int lidx = label_idx_of(w);
    if (lidx >= 0) memcpy(g_gpu.labels[lidx].col, col, 4);
}
void mock_FN_WIDGET_SET_SCALE(void *w, const float *sc) {
    g_ui_widget_calls++;
    int lidx = label_idx_of(w);
    if (lidx >= 0) { g_gpu.labels[lidx].sx = sc[0]; g_gpu.labels[lidx].sy = sc[1]; }
}
void mock_FN_PANEL_SET_SIZE(void *p, float w, float h) {
    g_ui_widget_calls++;
    int pidx = panel_idx_of(p);
    if (pidx >= 0) { g_gpu.panels[pidx].w = w; g_gpu.panels[pidx].h = h; }
}
void mock_FN_PANEL_SET_COLOR(void *p, const unsigned char *col) {
    g_ui_widget_calls++;
    int pidx = panel_idx_of(p);
    if (pidx >= 0) memcpy(g_gpu.panels[pidx].fill, col, 4);
}
void mock_FN_PANEL_SET_ESIZE(void *p, float ew, float eh) {
    g_ui_widget_calls++;
    int pidx = panel_idx_of(p);
    if (pidx >= 0) { g_gpu.panels[pidx].ew = ew; g_gpu.panels[pidx].eh = eh; }
}
void mock_FN_PANEL_SET_ECOLOR(void *p, const unsigned char *col) {
    g_ui_widget_calls++;
    int pidx = panel_idx_of(p);
    if (pidx >= 0) memcpy(g_gpu.panels[pidx].ecolor, col, 4);
}
void mock_FN_LABEL_SET_SIZE(void *l, float w, float h) {
    g_ui_widget_calls++;
    int lidx = label_idx_of(l);
    if (lidx >= 0) { g_gpu.labels[lidx].w = w; g_gpu.labels[lidx].h = h; }
}
void mock_FN_LABEL_SET_TEXT(void *l, const char *txt) {
    g_ui_widget_calls++;
    int lidx = label_idx_of(l);
    if (lidx >= 0) {
        memset(g_gpu.labels[lidx].text, 0, sizeof(g_gpu.labels[lidx].text));
        if (txt) strncpy(g_gpu.labels[lidx].text, txt, sizeof(g_gpu.labels[lidx].text) - 1);
    }
}
void mock_FN_LABEL_SET_HALIGN(void *l, uint32_t h) {
    g_ui_widget_calls++;
    int lidx = label_idx_of(l);
    if (lidx >= 0) g_gpu.labels[lidx].halign = h;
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
        g_ui_widget_calls++;
        g_gpu.layer_active = v;
    }
}
void mock_FN_LAYER_SET_CLEAR(void *layer, int v) {
    if (layer == (void *)g_fake_layer) g_gpu.layer_clear = v;
}
void mock_FN_LAYER_MOVE_LAST(void *layer) { (void)layer; }
void mock_FN_WGT_SET_ANIMATE(void *w, int v) { (void)w; (void)v; }
uint32_t mock_FN_ID_GEN(const char *s) { (void)s; return 0x4242u; }
void *mock_FN_WS_GET_INSTANCE(void) { return (void *)g_fake_ws_sys; }
void *mock_FN_INFRA_GET_INST(void) { return (void *)g_fake_infra; }
void *mock_FN_WS_CREATE_LAYER(void *sys, const uint32_t *id) { (void)sys; (void)id; return (void *)g_fake_layer; }
void *mock_FN_WS_GET_LAYER(void *sys, const uint32_t *id) { (void)sys; (void)id; return (void *)g_fake_layer; }
void *mock_FN_WS_DESTROY_LAYER(void *sys, const uint32_t *id) { (void)sys; (void)id; return 0; }
void mock_FN_WS_MOUSE_POS(const void *sys, unsigned char i, short *x, short *y) {
    (void)sys; (void)i;
    if (x) *x = 0;
    if (y) *y = 0;
}
int mock_FN_WS_MOUSE_STATE(const void *sys, unsigned char i, unsigned char j) {
    (void)sys; (void)i; (void)j;
    return 0;
}
int mock_FN_INFRA_EVENT_STAT(void *a, int b, int c, void *d) { (void)a; (void)b; (void)c; (void)d; return 0; }
void mock_FN_DATA_SERVICE_READ(int id, void *buf) { (void)id; (void)buf; }
void *mock_FN_PLIST_CTOR(void *self, uint32_t r) { (void)r; return self; }
void mock_FN_PLIST_DTOR(void *self) { (void)self; }
void mock_FN_PLIST_ADD(void *self, uint32_t key, void *param) { (void)self; (void)key; (void)param; }
void *mock_FN_PLIST_GET(const void *self, uint32_t key, uint32_t type) { (void)self; (void)key; (void)type; return 0; }
int mock_FN_VM_GET_INFO(int model_id, int info_id, void *out_list, const void *in_list) {
    (void)model_id; (void)info_id; (void)out_list; (void)in_list;
    return -1;
}
int mock_FN_VM_GET_INFO_STR(const char *m, int i, void *o, const void *in_l) {
    (void)m; (void)i; (void)o; (void)in_l;
    return -1;
}
void mock_FN_VM_OPEN_VIEW(int v, int t) { (void)v; (void)t; }
void mock_FN_VM_OPEN_VIEW_STR(const char *v, int t) { (void)v; (void)t; }
int mock_FN_BKUP_READ(int id, void *out) { (void)id; (void)out; return -1; }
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

/* Mock InfraFsys callbacks for zvc_sd_scan + zvc_sd_read_pack */
static uint32_t mock_fsys_get_mounts(void) { return 1u; }

static void mock_dta_fill(void *find_info, const struct mock_sd_pack *pk) {
    uint8_t *dta = (uint8_t *)find_info;
    memset(dta, 0, 0x0828u);
    *(uint32_t *)(void *)(dta + 0x08u) = pk->bytes;
    *(uint32_t *)(void *)(dta + 0x0cu) = 0u;
    dta[0x26u] = 0x20u;
    strncpy((char *)(dta + 0x4a2u), pk->name, 63);
}

static int mock_fsys_find_first(const char *pattern, uint32_t attr_mask, void *find_info) {
    (void)attr_mask;
    if (!pattern || (pattern[0] != 'A' && pattern[0] != 'a')) return -1;
    for (int i = 0; i < MOCK_MAX_PACKS; i++) {
        if (g_sd_packs[i].used) {
            g_sd_scan_idx = i;
            mock_dta_fill(find_info, &g_sd_packs[i]);
            return 0;
        }
    }
    g_sd_scan_idx = -1;
    return -1;
}

static int mock_fsys_find_next(void *find_info) {
    if (g_sd_scan_idx < 0) return -1;
    for (int i = g_sd_scan_idx + 1; i < MOCK_MAX_PACKS; i++) {
        if (g_sd_packs[i].used) {
            g_sd_scan_idx = i;
            mock_dta_fill(find_info, &g_sd_packs[i]);
            return 0;
        }
    }
    g_sd_scan_idx = -1;
    return -1;
}

static int mock_fsys_open(const char *path, uint32_t *fd_out, int flags) {
    (void)flags;
    if (!path || !fd_out) return -1;
    const char *fn = path;
    for (const char *p = path; *p; p++) {
        if (*p == '/' || *p == '\\') fn = p + 1;
    }
    for (int i = 0; i < MOCK_MAX_PACKS; i++) {
        if (!g_sd_packs[i].used) continue;
        if (strcmp(fn, g_sd_packs[i].name) == 0 || strcmp(fn, g_sd_packs[i].short_name) == 0) {
            g_open_pack_fd_idx = i;
            g_open_pack_off = 0u;
            *fd_out = 0x5500u + (uint32_t)i;
            return 0;
        }
    }
    return -1;
}

static int mock_fsys_read(int fd, void *buf, int32_t len) {
    int idx = fd - 0x5500;
    if (idx < 0 || idx >= MOCK_MAX_PACKS || idx != g_open_pack_fd_idx || !g_sd_packs[idx].used || len <= 0) return -1;
    uint32_t ulen = (uint32_t)len;
    uint32_t rem = (g_open_pack_off < g_sd_packs[idx].bytes) ? (g_sd_packs[idx].bytes - g_open_pack_off) : 0u;
    uint32_t take = (ulen < rem) ? ulen : rem;
    if (take > 0u) {
        memcpy(buf, g_sd_packs[idx].blob + g_open_pack_off, take);
        g_open_pack_off += take;
    }
    return (int)take;
}

static int mock_fsys_close(int fd) {
    (void)fd;
    g_open_pack_fd_idx = -1;
    g_open_pack_off = 0u;
    return 0;
}

int mock_zsd_fsys_resolve(struct zvc_fsys_api *api) {
    api->base = 0x40000000u;
    api->get_mounts = mock_fsys_get_mounts;
    api->find_first = mock_fsys_find_first;
    api->find_next = mock_fsys_find_next;
    api->open = mock_fsys_open;
    api->read = mock_fsys_read;
    api->close = mock_fsys_close;
    return 0;
}

void *mock_zsd_mmap_anon(uint32_t bytes) {
    return calloc(1u, bytes ? bytes : 1u);
}

void mock_zsd_munmap_anon(void *ptr, uint32_t bytes) {
    (void)bytes;
    free(ptr);
}

long mock_zsd_sc(long nr, long a0, long a1, long a2, long a3, long a4) {
    (void)nr; (void)a0; (void)a1; (void)a2; (void)a3; (void)a4;
    return -1;
}

long mock_sc6(long nr, long a0, long a1, long a2, long a3, long a4, long a5) {
    (void)nr; (void)a0; (void)a1; (void)a2; (void)a3; (void)a4; (void)a5;
    return -1;
}

long mock_cine_sc(long nr, long a0, long a1, long a2) {
    if (nr == 224 /* gettid */) return 101;
    if (nr == 263 /* clock_gettime */) {
        struct cine_timespec *ts = (struct cine_timespec *)(uintptr_t)a1;
        if (ts) {
            ts->tv_sec = (long)(g_now_ms / 1000u);
            ts->tv_nsec = (long)((g_now_ms % 1000u) * 1000000L);
        }
        return 0;
    }
    if (nr == 5 /* open */) {
        const char *path = (const char *)(uintptr_t)a0;
        if (path && strcmp(path, "/proc/cine_lut") == 0) {
            g_proc_lut_opens++;
            return 42;
        }
        if (path && strcmp(path, "/proc/cine_venc") == 0) return 43;
        return -2;
    }
    if (nr == 6 /* close */) {
        if ((int)a0 == 42) g_proc_lut_closes++;
        return 0;
    }
    if (nr == 4 /* write */) {
        uint32_t fd = (uint32_t)a0;
        if (fd == ZVC_FD_CATALOG) {
            g_zvc_catalog_calls++;
            return 0;
        }
        if (fd == ZVC_FD_LOAD) {
            g_zvc_load_calls++;
            return 0;
        }
        if (fd == ZVC_FD_APPLY) {
            g_zvc_apply_calls++;
            if (g_apply_fail_einval_once > 0) {
                g_apply_fail_einval_once--;
                return -22;
            }
            g_last_apply_word = (uint32_t)a1;
            g_last_apply_zslot = (uint32_t)a2;
            return 0;
        }
        if (fd == 42u && (uint32_t)a2 == 2048u) {
            g_proc_lut_writes++;
            memcpy(g_last_lut_pkt, (const void *)(uintptr_t)a1, 2048u);
            return 2048;
        }
        if (fd == 43u) return (long)a2;
    }
    return -1;
}

extern int cine_life(int on);

void harness_reset_all(void) {
    if (CINE_APP->attached) {
        (void)cine_life(0);
    }
    if (CINE_APP->lp_sd_pkts) {
        /* If not freed by teardown (on unstacked stock/branch), free non-arena buffer */
        CINE_APP->lp_sd_pkts = 0;
    }
    memset(__smod_bss, 0, sizeof(__smod_bss));
    memset(&g_gpu, 0, sizeof(g_gpu));
    memset(g_last_lut_pkt, 0, sizeof(g_last_lut_pkt));
    g_now_ms = 1000u;
    g_proc_lut_opens = 0;
    g_proc_lut_writes = 0;
    g_proc_lut_closes = 0;
    g_zvc_catalog_calls = 0;
    g_zvc_load_calls = 0;
    g_zvc_apply_calls = 0;
    g_ui_widget_calls = 0;
    g_lp_render_frames = 0;
    g_last_apply_word = 0u;
    g_last_apply_zslot = 0u;
    g_apply_fail_einval_once = 0;
    CINE_APP->ws_sys = (void *)g_fake_ws_sys;
    CINE_APP->infra_keys = (void *)g_fake_infra;
    (void)ui_init(&CINE_APP->ui, (void *)g_fake_ws_sys, "CineLPTest");
    cine_menu_init(CINE_APP);
    cine_lp_init(CINE_APP);
}

void harness_clear_sd_packs(void) {
    memset(g_sd_packs, 0, sizeof(g_sd_packs));
    g_sd_scan_idx = -1;
    g_open_pack_fd_idx = -1;
    g_open_pack_off = 0u;
}

void harness_set_sd_pack(int idx, const char *name, const char *short_name,
                         const uint8_t *blob, uint32_t bytes, uint32_t cluster) {
    if (idx < 0 || idx >= MOCK_MAX_PACKS || bytes > sizeof(g_sd_packs[idx].blob)) return;
    struct mock_sd_pack *p = &g_sd_packs[idx];
    memset(p, 0, sizeof(*p));
    p->used = 1;
    strncpy(p->name, name, sizeof(p->name) - 1);
    strncpy(p->short_name, short_name, sizeof(p->short_name) - 1);
    p->bytes = bytes;
    p->cluster = cluster;
    memcpy(p->blob, blob, bytes);
}

void harness_reset_counters(void) {
    g_proc_lut_opens = 0;
    g_proc_lut_writes = 0;
    g_proc_lut_closes = 0;
    g_zvc_catalog_calls = 0;
    g_zvc_load_calls = 0;
    g_zvc_apply_calls = 0;
    g_ui_widget_calls = 0;
    g_lp_render_frames = 0;
}

void harness_get_counters(uint64_t *out8) {
    out8[0] = g_proc_lut_opens;
    out8[1] = g_proc_lut_writes;
    out8[2] = g_proc_lut_closes;
    out8[3] = g_zvc_catalog_calls;
    out8[4] = g_zvc_load_calls;
    out8[5] = g_zvc_apply_calls;
    out8[6] = g_ui_widget_calls;
    out8[7] = g_lp_render_frames;
}

void harness_set_apply_einval_once(int n) { g_apply_fail_einval_once = n; }
uint32_t harness_get_last_apply_word(void) { return g_last_apply_word; }
uint32_t harness_get_last_apply_zslot(void) { return g_last_apply_zslot; }
void harness_get_last_lut_pkt(uint8_t *out2048) { memcpy(out2048, g_last_lut_pkt, 2048u); }

void harness_lp_open(void) { cine_lp_open(CINE_APP); }
void harness_lp_key(uint32_t key) { cine_lp_handle_key(CINE_APP, key); }
void harness_lp_touch(int x, int y) { cine_lp_handle_touch(CINE_APP, x, y, 1); }
void harness_lp_render_now(void) {
    cine_lp_render(CINE_APP);
    CINE_APP->dirty = 0u;
    g_lp_render_frames++;
}
void harness_lp_render_if_dirty(void) {
    if (CINE_APP->dirty && CINE_APP->active_view == CINE_VIEW_PICKER) {
        cine_lp_render(CINE_APP);
        CINE_APP->dirty = 0u;
        g_lp_render_frames++;
    }
}

uint32_t harness_get_dirty(void) { return CINE_APP->dirty; }
void harness_set_dirty(uint32_t v) { CINE_APP->dirty = v; }
int32_t harness_get_active_view(void) { return (int32_t)CINE_APP->active_view; }
int32_t harness_get_lp_tab(void) { return CINE_APP->lp_tab; }
int32_t harness_get_lp_focus_col(void) { return CINE_APP->lp_focus_col; }
int32_t harness_get_lp_cursor(void) { return CINE_APP->lp_cursor; }
int32_t harness_get_lp_scroll(void) { return CINE_APP->lp_scroll; }
int32_t harness_get_lp_sel(void) { return CINE_APP->lp_sel; }
int32_t harness_get_lp_last_sel(void) { return CINE_APP->lp_last_sel; }
int32_t harness_get_lp_filter(void) { return CINE_APP->lp_filter; }
int32_t harness_get_lp_ab_orig(void) { return CINE_APP->lp_ab_orig; }
int32_t harness_get_lp_tune_idx(void) { return CINE_APP->lp_tune_idx; }
int32_t harness_get_lp_tune_scroll(void) { return CINE_APP->lp_tune_scroll; }
int32_t harness_get_lp_catalog_ready(void) { return CINE_APP->lp_catalog_ready; }
int32_t harness_get_lp_active_count(void) { return CINE_APP->lp_active_count; }
const char *harness_get_status_text(void) { return CINE_APP->status_text; }

void harness_set_lp_filter_raw(int32_t f) { CINE_APP->lp_filter = f; }
void harness_mutate_pack_cats_raw(int32_t active_count, const uint8_t *cats_1_based) {
    /* Mutates lp_active_count and look_cat[1..active_count] directly WITHOUT calling lp_set_filter! */
    CINE_APP->lp_active_count = active_count;
    CINE_APP->look_cat[0] = 0u;
    for (int32_t i = 1; i <= LP_MAX_SLOTS; i++) {
        CINE_APP->look_cat[i] = (i <= active_count) ? cats_1_based[i - 1] : 0u;
    }
}

uint32_t harness_gpu_snapshot_hash(void) {
    const uint8_t *p = (const uint8_t *)&g_gpu;
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < sizeof(g_gpu); i++) {
        h ^= p[i];
        h *= 16777619u;
    }
    return h;
}

uint32_t harness_adj_snapshot_hash(void) {
    const uint8_t *p = (const uint8_t *)&CINE_APP->slot_adj[0];
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < sizeof(CINE_APP->slot_adj); i++) {
        h ^= p[i];
        h *= 16777619u;
    }
    return h;
}

/* Tight C benchmark loops to avoid Python ctypes FFI overhead distorting microsecond comparisons */
extern int32_t harness_lp_filtered_count(void);
extern int32_t harness_lp_filtered_pos(int32_t slot);
extern int32_t harness_lp_filtered_slot_at(int32_t target_pos);
extern void    harness_lp_set_param_call(int32_t idx, int32_t val);

int32_t harness_bench_filter_scroll_and_lookup(int32_t steps) {
    int32_t acc = 0;
    for (int32_t s = 0; s < steps; s++) {
        if ((s & 63) == 0) {
            int32_t f = (s >> 6) % 5;
            CINE_APP->lp_filter = f;
        }
        int cnt = harness_lp_filtered_count();
        acc += cnt;
        if (cnt > 0) {
            int sc = (int)(s % (cnt > 6 ? (cnt - 5) : 1));
            for (int r = 0; r < 6; r++) {
                int32_t sl = harness_lp_filtered_slot_at(sc + r);
                if (sl > 0) acc += harness_lp_filtered_pos(sl);
            }
        }
    }
    return acc;
}

void harness_bench_idempotent_ui_burst(int32_t events) {
    /* Realistic 60 Hz touch/wheel burst: slider track micro-drags mapping to same quantized value,
     * clamped boundary wheel ticks, tapping active Tune tile / selected Look row / warm open */
    CINE_APP->dirty = 0u;
    for (int32_t i = 0; i < events; i++) {
        int kind = i & 7;
        if (kind <= 2) {
            /* Right slider track tap at top (y=158 -> max_v = 10 on PAR_STRENGTH) */
            cine_lp_handle_touch(CINE_APP, 592, 158, 1);
        } else if (kind <= 4) {
            /* Clamped wheel CW at max value */
            cine_lp_handle_key(CINE_APP, 0x15010092u /* KEY_WHEEL_CW */);
        } else if (kind == 5) {
            /* Tap already-active STR Tune tile (x=130, y=430) */
            cine_lp_handle_touch(CINE_APP, 130, 430, 1);
        } else if (kind == 6) {
            /* Tap already-selected Look 1 card row (x=80, y=75) */
            cine_lp_handle_touch(CINE_APP, 80, 75, 1);
        } else {
            /* Warm cine_lp_open -> clear initial open dirty once if no LUT state changed */
            cine_lp_open(CINE_APP);
            CINE_APP->dirty = 0u;
            /* Re-focus Zone 2 without changing param value */
            CINE_APP->lp_focus_col = 1;
        }
        harness_lp_render_if_dirty();
    }
}

int32_t harness_bench_bad_pack_reload_thrash(int32_t cycles) {
    static const int32_t totals[4] = { 56, 18, 32, 64 };
    int32_t acc = 0;
    for (int32_t c = 0; c < cycles; c++) {
        CINE_APP->lp_active_count = totals[c & 3];
        CINE_APP->lp_filter = (c % 4) + 1; /* FUJI..FILM */
        int cnt = harness_lp_filtered_count();
        acc += cnt;
        for (int r = 0; r < 6; r++) {
            int32_t sl = harness_lp_filtered_slot_at(r);
            if (sl > 0) acc += harness_lp_filtered_pos(sl);
        }
    }
    CINE_APP->lp_active_count = 56;
    return acc;
}

void harness_bench_distinct_tune_sweep(int32_t steps) {
    /* Honest ~1.0x workload: every single step genuinely changes PAR_CONTRAST (-9..+9) */
    cine_lp_handle_touch(CINE_APP, 218, 430, 1); /* Select CON tile */
    harness_lp_render_if_dirty();
    int val = -8;
    int dir = 1;
    for (int32_t i = 0; i < steps; i++) {
        harness_lp_set_param_call(0 /* PAR_CONTRAST */, val);
        harness_lp_render_if_dirty();
        val += dir;
        if (val >= 9) dir = -1;
        else if (val <= -9) dir = 1;
    }
}
"""


def _adapt_cine_venc_for_host(src: str) -> tuple[str, bool]:
    """Adapt kernel/cine_venc.c for 64-bit host execution against a 17 MiB g_avcam_ram buffer.
    Supports both standalone cine_venc.c and PR 28 stacked cine_venc.c."""
    out = src.replace("int init_module(void)", "int venc_kernel_init_module(void)")
    out = out.replace(".init = init_module", ".init = venc_kernel_init_module")
    out = re.sub(r'__attribute__\(\(section\("[^"]+"\),\s*used\)\)', "", out)

    has_pr28 = "static inline volatile uint8_t *venc_u8(uint32_t addr)" in out
    if has_pr28:
        old_helpers = """static inline volatile uint8_t *venc_u8(uint32_t addr) {
    return (volatile uint8_t *)(uintptr_t)addr;
}

static inline volatile uint16_t *venc_u16(uint32_t addr) {
    return (volatile uint16_t *)(uintptr_t)addr;
}

static inline volatile uint32_t *venc_u32(uint32_t addr) {
    return (volatile uint32_t *)(uintptr_t)addr;
}

static inline void dcache_clean_line_mcr(uint32_t line) {
    __asm__ volatile("mcr p15, 0, %0, c7, c10, 1" : : "r"(line) : "memory");
}

static inline void dcache_dsb_barrier(void) {
    __asm__ volatile("dsb" : : : "memory");
}"""
        new_helpers = """extern uint8_t g_avcam_ram[];
extern uint64_t g_mcr_cleans;
extern uint64_t g_dsb_barriers;

static inline volatile uint8_t *venc_u8(uint32_t addr) {
    return (volatile uint8_t *)(g_avcam_ram + (addr - 0x63500000u));
}
static inline volatile uint16_t *venc_u16(uint32_t addr) {
    return (volatile uint16_t *)(void *)(g_avcam_ram + (addr - 0x63500000u));
}
static inline volatile uint32_t *venc_u32(uint32_t addr) {
    return (volatile uint32_t *)(void *)(g_avcam_ram + (addr - 0x63500000u));
}
static inline void dcache_clean_line_mcr(uint32_t line) {
    (void)line;
    g_mcr_cleans++;
}
static inline void dcache_dsb_barrier(void) {
    g_dsb_barriers++;
}"""
        if old_helpers not in out:
            raise RuntimeError("Unexpected venc_u8..dcache_dsb_barrier layout in stacked cine_venc.c")
        out = out.replace(old_helpers, new_helpers, 1)
    else:
        stock_hdr = """extern uint8_t g_avcam_ram[];
extern uint64_t g_mcr_cleans;
extern uint64_t g_dsb_barriers;

static inline volatile uint8_t *venc_u8(uint32_t addr) {
    return (volatile uint8_t *)(g_avcam_ram + (addr - 0x63500000u));
}
static inline volatile uint16_t *venc_u16(uint32_t addr) {
    return (volatile uint16_t *)(void *)(g_avcam_ram + (addr - 0x63500000u));
}
static inline volatile uint32_t *venc_u32(uint32_t addr) {
    return (volatile uint32_t *)(void *)(g_avcam_ram + (addr - 0x63500000u));
}
"""
        out = out.replace(
            "static inline void clean_dcache_addr(uint32_t addr) {",
            stock_hdr + "\nstatic inline void clean_dcache_addr(uint32_t addr) {",
            1,
        )
        out = re.sub(
            r'__asm__\s+volatile\(\s*"mcr p15[^;]+;',
            "(void)line; g_mcr_cleans++; g_dsb_barriers++;",
            out,
        )
        out = re.sub(
            r"\*\(volatile\s+uint(8|16|32)_t\s*\*\)\s*(\([^)]+\)|[A-Za-z0-9_]+(?:->[A-Za-z0-9_]+)?)",
            r"*venc_u\1(\2)",
            out,
        )

    out = out.replace('__asm__ volatile ("dsb sy" ::: "memory");', "")

    fzp_i0 = out.find("static int find_zvc_ptrs(void) {")
    fzp_i1 = out.find("static long cine_lut_write(")
    if fzp_i0 < 0 or fzp_i1 < 0:
        raise RuntimeError("Could not locate find_zvc_ptrs in cine_venc.c")
    host_fzp = """static int find_zvc_ptrs(void) {
    return (g_zvc_catalog != 0u && g_zvc_grdy != 0u) ? 1 : 0;
}

"""
    return out[:fzp_i0] + host_fzp + out[fzp_i1:], has_pr28


C_VENC_HARNESS_TAIL = r"""
#include <stdlib.h>
#include <string.h>

#define AVCAM_SPAN_BYTES 0x01100000u /* 17 MiB covering [0x63500000..0x64600000) */
uint8_t  g_avcam_ram[AVCAM_SPAN_BYTES];
uint64_t g_mcr_cleans = 0;
uint64_t g_dsb_barriers = 0;

static unsigned long host_copy_from_user(void *to, const void *from, unsigned long n) {
    memcpy(to, from, n);
    return 0;
}

static void *host_proc_create_data(const char *name, unsigned short mode,
                                   void *parent, const void *fops, void *data) {
    (void)name; (void)mode; (void)parent; (void)fops; (void)data;
    return (void *)(uintptr_t)1;
}

unsigned long kallsyms_lookup_name(const char *name) {
    if (strcmp(name, "__copy_from_user") == 0) return (unsigned long)(uintptr_t)&host_copy_from_user;
    if (strcmp(name, "proc_create_data") == 0) return (unsigned long)(uintptr_t)&host_proc_create_data;
    return 0;
}

int printk(const char *fmt, ...) {
    (void)fmt;
    return 0;
}

void venc_populate_stock_tables(int with_t14) {
    *venc_u32(AVCAM_MAGIC_ADDR) = AVCAM_MAGIC_ORIL;
    for (int i = 0; i < 3; i++) {
        *venc_u32(kVenc4k100m[i] + VENC_OFF_WH)  = VENC_WH_4K;
        *venc_u32(kVenc4k100m[i] + VENC_OFF_PLC) = 0x01336401u;
        *venc_u32(kVenc4k100m[i] + VENC_OFF_FLG) = 0x00070500u;
        *venc_u32(kVenc4k100m[i] + VENC_OFF_BR)  = VENC_BR_100M;
        *venc_u8(kVenc4k100m[i]  + VENC_OFF_C1)  = 0x07u;
        *venc_u8(kVenc4k100m[i]  + VENC_OFF_C2)  = 0x05u;
        *venc_u32(kTableA4k100m[i] + 0x04u)      = 0x03010100u;
        *venc_u32(kTableA4k100m[i] + 0x08u)      = 0x01000705u;
    }
    for (int i = 0; i < 5; i++) {
        uint32_t lvl = (i < 2) ? 0x2au : 0x29u;
        *venc_u32(kVencFhd50[i] + VENC_OFF_PLC) = (0x01u << 24) | (lvl << 16) | (0x64u << 8) | 0x01u;
        *venc_u32(kVencFhd50[i] + VENC_OFF_FLG) = 0x00070500u;
        *venc_u32(kVencFhd50[i] + VENC_OFF_BR)  = VENC_BR_50M;
        *venc_u8(kVencFhd50[i]  + VENC_OFF_C1)  = 0x06u;
        *venc_u8(kVencFhd50[i]  + VENC_OFF_C2)  = 0x04u;
        *venc_u32(kTableAFhd50[i] + 0x04u)      = 0x03010100u;
        *venc_u32(kTableAFhd50[i] + 0x08u)      = 0x01000705u;
    }
    for (int i = 0; i < 2; i++) {
        *venc_u32(kVencFhd120[i] + VENC_OFF_PLC) = 0x01336401u;
        *venc_u32(kVencFhd120[i] + VENC_OFF_FLG) = 0x00070100u;
        *venc_u32(kVencFhd120[i] + VENC_OFF_BR)  = VENC_BR_100M;
        *venc_u8(kVencFhd120[i]  + VENC_OFF_C1)  = 0x07u;
        *venc_u8(kVencFhd120[i]  + VENC_OFF_C2)  = 0x05u;
        *venc_u32(kTableAFhd120[i] + 0x04u)      = 0x02010100u;
        *venc_u32(kTableAFhd120[i] + 0x08u)      = 0x01000701u;
    }
    for (uint32_t i = 0; i < OG_R726_N_UNITS; i++) {
        const og_unit_t *u = &kOgR726Units[i];
        if (u->width == 1u) *venc_u8(u->va) = (uint8_t)u->stock;
        else if (u->width == 2u) *venc_u16(u->va) = (uint16_t)u->stock;
        else *venc_u32(u->va) = u->stock;
    }
    if (with_t14) {
        uint32_t t14 = 0x64201000u;
        *venc_u32(t14 - 0x78u) = 0x000001c7u;
        *venc_u32(t14 + 0u)    = 0x00000344u;
        *venc_u32(t14 + 4u)    = 0x000006b6u;
        *venc_u32(t14 + 8u)    = 0x00000000u;
        *venc_u32(t14 + 12u)   = 0x00000514u;
        *venc_u8(t14 + 0xde4u) = 0x26u;
    }
}

void venc_harness_boot_stock_ram(int with_t14) {
    memset(g_avcam_ram, 0, sizeof(g_avcam_ram));
    g_t14_rt_ntsc = 0u;
    g_t14_derived_patched = 0;
#ifdef HAS_PR28_VENC_FIELDS
    g_t14_scanned = 0;
    g_lut_last_valid = 0;
    memset(g_lut_last, 0, sizeof(g_lut_last));
#endif
    venc_populate_stock_tables(with_t14);
    g_mcr_cleans = 0;
    g_dsb_barriers = 0;
    (void)venc_kernel_init_module();
}

/* Simulates rmmod + insmod WITHOUT touching live av-cam.bin RAM! */
int venc_harness_reload_module(void) {
    g_t14_rt_ntsc = 0u;
    g_t14_derived_patched = 0;
#ifdef HAS_PR28_VENC_FIELDS
    g_t14_scanned = 0;
    g_lut_last_valid = 0;
#endif
    return venc_kernel_init_module();
}

/* Simulates RTOS av-cam.bin mode-switch table reset WITHOUT unloading kernel module! */
void venc_harness_simulate_rtos_ram_reset(int with_t14) {
    venc_populate_stock_tables(with_t14);
}

void venc_harness_set_u32(uint32_t addr, uint32_t val) {
    *venc_u32(addr) = val;
}

uint32_t venc_harness_get_u32(uint32_t addr) {
    return *venc_u32(addr);
}

void venc_harness_corrupt_og_unit(uint32_t idx, uint32_t bad_val) {
    if (idx < OG_R726_N_UNITS) *venc_u32(kOgR726Units[idx].va) = bad_val;
}

void venc_harness_restore_og_unit_stock(uint32_t idx) {
    if (idx < OG_R726_N_UNITS) {
        const og_unit_t *u = &kOgR726Units[idx];
        if (u->width == 1u) *venc_u8(u->va) = (uint8_t)u->stock;
        else if (u->width == 2u) *venc_u16(u->va) = (uint16_t)u->stock;
        else *venc_u32(u->va) = u->stock;
    }
}

void venc_harness_reset_counts(void) {
    g_mcr_cleans = 0;
    g_dsb_barriers = 0;
}

void venc_harness_get_counts(uint64_t *out2) {
    out2[0] = g_mcr_cleans;
    out2[1] = g_dsb_barriers;
}

long venc_harness_cmd(const char *cmd, unsigned long n) {
    long long pos = 0;
    return cine_venc_write(0, cmd, n, &pos);
}

uint32_t venc_harness_ram_hash(void) {
    uint32_t h = 2166136261u;
    const uint32_t spans[][2] = {
        { 0x635c6000u, 0x100u },
        { 0x63964c80u, 0x40u },
        { 0x63e7d000u, 0x30000u },
        { 0x64200f00u, 0x2000u },
        { 0x645e4500u, 0x1100u },
    };
    for (unsigned int s = 0; s < 5u; s++) {
        const uint8_t *p = g_avcam_ram + (spans[s][0] - 0x63500000u);
        for (uint32_t i = 0; i < spans[s][1]; i++) {
            h ^= p[i];
            h *= 16777619u;
        }
    }
    return h;
}

void venc_harness_bench_poll(int32_t loops) {
    long long pos = 0;
    for (int32_t i = 0; i < loops; i++) {
        (void)cine_venc_write(0, "B2", 2u, &pos);
        (void)cine_venc_write(0, "C2", 2u, &pos);
        (void)cine_venc_write(0, "G1", 2u, &pos);
    }
}

void venc_harness_bench_rtos_reset_storm(int32_t loops) {
    long long pos = 0;
    for (int32_t i = 0; i < loops; i++) {
        if ((i & 3) == 0) {
            venc_populate_stock_tables(1);
        }
        (void)cine_venc_write(0, "B2", 2u, &pos);
        (void)cine_venc_write(0, "C2", 2u, &pos);
        (void)cine_venc_write(0, "G1", 2u, &pos);
    }
}

void venc_harness_bench_distinct_transitions(int32_t loops) {
    long long pos = 0;
    for (int32_t i = 0; i < loops; i++) {
        if ((i & 1) == 0) {
            (void)cine_venc_write(0, "B1", 2u, &pos);
            (void)cine_venc_write(0, "C1", 2u, &pos);
            (void)cine_venc_write(0, "G1", 2u, &pos);
        } else {
            (void)cine_venc_write(0, "B2", 2u, &pos);
            (void)cine_venc_write(0, "C2", 2u, &pos);
            (void)cine_venc_write(0, "G0", 2u, &pos);
        }
    }
}
"""


def _stage_and_build_smod_lib(stage_dir: Path, is_branch: bool) -> ctypes.CDLL:
    inc_dir = stage_dir / "include"
    src_dir = stage_dir / "src"
    inc_dir.mkdir(parents=True, exist_ok=True)
    src_dir.mkdir(parents=True, exist_ok=True)

    for hdr_path in FW_INC_DIR.iterdir():
        if not hdr_path.is_file():
            continue
        rel = f"firmware_src/include/{hdr_path.name}"
        raw = hdr_path.read_text(encoding="utf-8") if is_branch else _git_show_stock(rel)
        if hdr_path.name == "a7c_fw203.h":
            raw = _adapt_a7c_fw203_for_host(raw)
        elif hdr_path.name == "zvc_sd.h":
            raw = _adapt_zvc_sd_for_host(raw)
        elif hdr_path.name == "dbl_fsys.h":
            raw = _adapt_dbl_fsys_for_host(raw)
        elif hdr_path.name == "dbl_jpeg.h":
            raw = raw.replace('__attribute__((optimize("O2")))', "")
        (inc_dir / hdr_path.name).write_text(raw, encoding="utf-8")

    c_paths: list[str] = []
    for unit in FW_C_UNITS:
        rel = f"firmware_src/src/{unit}"
        raw = (FW_SRC_DIR / unit).read_text(encoding="utf-8") if is_branch else _git_show_stock(rel)
        if unit == "cine_double.c":
            raw = _adapt_sc6_for_host(raw, "dbl_sc6")
        elif unit == "cine_falsecolor.c":
            raw = _adapt_sc6_for_host(raw, "fc_sc6").replace("0xfffff000UL", "((unsigned long)-4096L)")
        elif unit == "cine_ogtag.c":
            raw = _adapt_sc6_for_host(raw, "ogt_sc6")
        elif unit == "cine_lookpicker.c":
            raw = raw + "\n" + C_LP_EXPORT_WRAPPER
        dst = src_dir / unit
        dst.write_text(raw, encoding="utf-8")
        c_paths.append(str(dst))

    harness_c = src_dir / "harness.c"
    harness_c.write_text(C_SMOD_HARNESS, encoding="utf-8")
    c_paths.append(str(harness_c))

    out_lib = stage_dir / f"libsmod_{'branch' if is_branch else 'stock'}{_shared_ext()}"
    cc = _find_host_cc()
    cmd = [
        cc,
        "-Os",
        "-fPIC",
        "-shared",
        "-Wno-unused-function",
        "-Wno-unused-parameter",
        "-Wno-unknown-attributes",
        f"-I{inc_dir}",
        *c_paths,
        "-o",
        str(out_lib),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"SMOD host compile failed ({'branch' if is_branch else 'stock'}):\n{r.stderr}")

    lib = ctypes.CDLL(str(out_lib))
    lib.harness_lp_filtered_count.restype = ctypes.c_int32
    lib.harness_lp_filtered_pos.argtypes = [ctypes.c_int32]
    lib.harness_lp_filtered_pos.restype = ctypes.c_int32
    lib.harness_lp_filtered_slot_at.argtypes = [ctypes.c_int32]
    lib.harness_lp_filtered_slot_at.restype = ctypes.c_int32
    lib.harness_lp_set_filter_call.argtypes = [ctypes.c_int32]
    lib.harness_lp_set_param_call.argtypes = [ctypes.c_int32, ctypes.c_int32]
    lib.harness_lp_select_tune_call.argtypes = [ctypes.c_int32]
    lib.harness_lp_get_param_call.argtypes = [ctypes.c_int32, ctypes.c_int32]
    lib.harness_lp_get_param_call.restype = ctypes.c_int32

    lib.harness_set_sd_pack.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
    ]
    lib.harness_get_counters.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    lib.harness_set_apply_einval_once.argtypes = [ctypes.c_int]
    lib.harness_get_last_apply_word.restype = ctypes.c_uint32
    lib.harness_get_last_apply_zslot.restype = ctypes.c_uint32
    lib.harness_get_last_lut_pkt.argtypes = [ctypes.c_void_p]
    lib.harness_lp_key.argtypes = [ctypes.c_uint32]
    lib.harness_lp_touch.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.harness_get_dirty.restype = ctypes.c_uint32
    lib.harness_set_dirty.argtypes = [ctypes.c_uint32]
    lib.harness_get_active_view.restype = ctypes.c_int32
    lib.harness_get_lp_tab.restype = ctypes.c_int32
    lib.harness_get_lp_focus_col.restype = ctypes.c_int32
    lib.harness_get_lp_cursor.restype = ctypes.c_int32
    lib.harness_get_lp_scroll.restype = ctypes.c_int32
    lib.harness_get_lp_sel.restype = ctypes.c_int32
    lib.harness_get_lp_last_sel.restype = ctypes.c_int32
    lib.harness_get_lp_filter.restype = ctypes.c_int32
    lib.harness_get_lp_ab_orig.restype = ctypes.c_int32
    lib.harness_get_lp_tune_idx.restype = ctypes.c_int32
    lib.harness_get_lp_tune_scroll.restype = ctypes.c_int32
    lib.harness_get_lp_catalog_ready.restype = ctypes.c_int32
    lib.harness_get_lp_active_count.restype = ctypes.c_int32
    lib.harness_get_status_text.restype = ctypes.c_char_p
    lib.harness_set_lp_filter_raw.argtypes = [ctypes.c_int32]
    lib.harness_mutate_pack_cats_raw.argtypes = [ctypes.c_int32, ctypes.c_void_p]
    lib.harness_gpu_snapshot_hash.restype = ctypes.c_uint32
    lib.harness_adj_snapshot_hash.restype = ctypes.c_uint32

    lib.harness_bench_filter_scroll_and_lookup.argtypes = [ctypes.c_int32]
    lib.harness_bench_filter_scroll_and_lookup.restype = ctypes.c_int32
    lib.harness_bench_idempotent_ui_burst.argtypes = [ctypes.c_int32]
    lib.harness_bench_bad_pack_reload_thrash.argtypes = [ctypes.c_int32]
    lib.harness_bench_bad_pack_reload_thrash.restype = ctypes.c_int32
    lib.harness_bench_distinct_tune_sweep.argtypes = [ctypes.c_int32]
    return lib


def _stage_and_build_venc_lib(stage_dir: Path, is_branch: bool) -> ctypes.CDLL:
    stage_dir.mkdir(parents=True, exist_ok=True)
    og_raw = (
        (FW_KRN_DIR / "og_a7c_r726.h").read_text(encoding="utf-8")
        if is_branch
        else _git_show_stock("firmware_src/kernel/og_a7c_r726.h")
    )
    (stage_dir / "og_a7c_r726.h").write_text(og_raw, encoding="utf-8")

    venc_raw = (
        (FW_KRN_DIR / "cine_venc.c").read_text(encoding="utf-8")
        if is_branch
        else _git_show_stock("firmware_src/kernel/cine_venc.c")
    )
    adapted, has_pr28 = _adapt_cine_venc_for_host(venc_raw)
    c_file = stage_dir / "cine_venc_host.c"
    c_file.write_text(adapted + "\n" + C_VENC_HARNESS_TAIL, encoding="utf-8")

    out_lib = stage_dir / f"libvenc_{'branch' if is_branch else 'stock'}{_shared_ext()}"
    cc = _find_host_cc()
    cmd = [
        cc,
        "-Os",
        "-fPIC",
        "-shared",
        "-Wno-unused-function",
        "-Wno-unused-parameter",
        "-Wno-unknown-attributes",
        f"-I{stage_dir}",
        *(["-DHAS_PR28_VENC_FIELDS=1"] if has_pr28 else []),
        str(c_file),
        "-o",
        str(out_lib),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"cine_venc host compile failed ({'branch' if is_branch else 'stock'}):\n{r.stderr}")

    lib = ctypes.CDLL(str(out_lib))
    lib.venc_harness_boot_stock_ram.argtypes = [ctypes.c_int]
    lib.venc_harness_reload_module.restype = ctypes.c_int
    lib.venc_harness_simulate_rtos_ram_reset.argtypes = [ctypes.c_int]
    lib.venc_harness_set_u32.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    lib.venc_harness_get_u32.argtypes = [ctypes.c_uint32]
    lib.venc_harness_get_u32.restype = ctypes.c_uint32
    lib.venc_harness_corrupt_og_unit.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    lib.venc_harness_restore_og_unit_stock.argtypes = [ctypes.c_uint32]
    lib.venc_harness_get_counts.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    lib.venc_harness_cmd.argtypes = [ctypes.c_char_p, ctypes.c_ulong]
    lib.venc_harness_cmd.restype = ctypes.c_long
    lib.venc_harness_ram_hash.restype = ctypes.c_uint32
    lib.venc_harness_bench_poll.argtypes = [ctypes.c_int32]
    lib.venc_harness_bench_rtos_reset_storm.argtypes = [ctypes.c_int32]
    lib.venc_harness_bench_distinct_transitions.argtypes = [ctypes.c_int32]
    return lib


def _get_smod_counters(lib: ctypes.CDLL) -> tuple[int, ...]:
    arr = (ctypes.c_uint64 * 8)()
    lib.harness_get_counters(arr)
    return tuple(int(arr[i]) for i in range(8))


def _get_venc_counts(lib: ctypes.CDLL) -> tuple[int, int]:
    arr = (ctypes.c_uint64 * 2)()
    lib.venc_harness_get_counts(arr)
    return int(arr[0]), int(arr[1])


def _summary_stats(samples: list[float]) -> tuple[float, float, float, float]:
    s = sorted(samples)
    n = len(s)
    med = statistics.median(s)
    q1 = s[n // 4]
    q3 = s[(3 * n) // 4]
    return med, (q3 - q1), s[0], s[-1]


def _interleaved_rounds(rounds: int, fn_before, fn_after) -> tuple[list[float], list[float]]:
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


class TestFirmwareLookPickerBijectionAndVencGuard(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory[str] | None = None
    stock: ctypes.CDLL
    branch: ctypes.CDLL
    venc_stock: ctypes.CDLL
    venc_branch: ctypes.CDLL

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="abaycine_lp_bij_venc_")
        root = Path(cls._tmpdir.name)
        cls.stock = _stage_and_build_smod_lib(root / "smod_stock", is_branch=False)
        cls.branch = _stage_and_build_smod_lib(root / "smod_branch", is_branch=True)
        cls.venc_stock = _stage_and_build_venc_lib(root / "venc_stock", is_branch=False)
        cls.venc_branch = _stage_and_build_venc_lib(root / "venc_branch", is_branch=True)

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._tmpdir is not None:
            cls._tmpdir.cleanup()
            cls._tmpdir = None

    def _reset_smod_pair(self) -> None:
        for lib in (self.stock, self.branch):
            lib.harness_clear_sd_packs()
            lib.harness_reset_all()

    def _assert_ui_and_gpu_parity(self, msg: str = "") -> None:
        for getter in (
            "harness_get_active_view",
            "harness_get_lp_tab",
            "harness_get_lp_focus_col",
            "harness_get_lp_cursor",
            "harness_get_lp_scroll",
            "harness_get_lp_sel",
            "harness_get_lp_last_sel",
            "harness_get_lp_filter",
            "harness_get_lp_ab_orig",
            "harness_get_lp_tune_idx",
            "harness_get_lp_tune_scroll",
            "harness_get_lp_active_count",
            "harness_get_status_text",
            "harness_adj_snapshot_hash",
        ):
            gv = getattr(self.branch, getter)()
            sv = getattr(self.stock, getter)()
            self.assertEqual(gv, sv, f"{getter} diverged ({msg}): branch={gv!r} vs stock={sv!r}")

        self.stock.harness_lp_render_now()
        self.branch.harness_lp_render_now()
        self.assertEqual(
            self.branch.harness_gpu_snapshot_hash(),
            self.stock.harness_gpu_snapshot_hash(),
            f"GPU widget snapshot diverged ({msg})",
        )

    def test_01_armv7_cortex_a5_pie_and_kernel_compile_abi_relocs_and_payload_zero(self) -> None:
        diff_payload = subprocess.run(
            ["git", "diff", BASE_COMMIT, "--", "payload/"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(diff_payload.stdout, "", "payload/* must have 0 bytes diff")

        clang = shutil.which("clang")
        if not clang:
            self.skipTest("clang not available on PATH")

        target_triple = "armv7a-linux-gnueabi"
        probe = subprocess.run(
            [clang, f"--target={target_triple}", "-mcpu=cortex-a5", "-mthumb", "-x", "c", "-c", "-", "-o", os.devnull],
            input="int x;\n",
            capture_output=True,
            text=True,
        )
        if probe.returncode != 0:
            target_triple = "armv7-none-eabi"
            probe2 = subprocess.run(
                [clang, f"--target={target_triple}", "-mcpu=cortex-a5", "-mthumb", "-x", "c", "-c", "-", "-o", os.devnull],
                input="int x;\n",
                capture_output=True,
                text=True,
            )
            if probe2.returncode != 0:
                self.skipTest(f"clang lacks ARMv7 target backend: {probe.stderr.strip()}")

        smod_cflags = [
            f"--target={target_triple}",
            "-mthumb",
            "-mcpu=cortex-a5",
            "-mfpu=vfpv3-d16",
            "-mfloat-abi=softfp",
            "-Os",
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
        ko_cflags = [
            f"--target={target_triple}",
            "-mcpu=cortex-a5",
            "-Os",
            "-ffreestanding",
            "-fno-builtin",
            "-nostdlib",
            "-fno-stack-protector",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wno-unused-parameter",
            "-Wno-unknown-attributes",
            f"-I{FW_KRN_DIR}",
        ]

        forbidden_smod_relocs = (
            "R_ARM_ABS32",
            "R_ARM_GOT",
            "R_ARM_TARGET1",
            "R_ARM_PLT32",
            "R_ARM_JUMP_SLOT",
            "R_ARM_GLOB_DAT",
        )
        forbidden_ko_relocs = (
            "R_ARM_GOT",
            "R_ARM_TARGET1",
            "R_ARM_PLT32",
            "R_ARM_JUMP_SLOT",
            "R_ARM_GLOB_DAT",
        )
        forbidden_syms = ("memset", "memcpy", "__aeabi_mem")

        with tempfile.TemporaryDirectory(prefix="abaycine_armv7_chk_") as td:
            tdir = Path(td)
            for unit in [*FW_C_UNITS, "cine_trampoline.S"]:
                obj = tdir / f"{Path(unit).stem}.o"
                r = subprocess.run(
                    [clang, *smod_cflags, "-c", str(FW_SRC_DIR / unit), "-o", str(obj)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r.returncode, 0, f"ARMv7 SMOD compile failed for {unit}:\n{r.stderr}")
                self.assertEqual(r.stderr.strip(), "", f"Unexpected compiler warning on {unit}: {r.stderr}")
                relocs, undefs = _parse_elf32_relocs_and_undef_syms(obj.read_bytes())
                for sec_name, _, rdesc in relocs:
                    if sec_name.startswith(".debug"):
                        continue
                    for bad in forbidden_smod_relocs:
                        self.assertNotIn(bad, rdesc, f"{unit} ({sec_name}) emitted forbidden reloc {rdesc}")
                for sym in undefs:
                    for bad_s in forbidden_syms:
                        self.assertNotIn(bad_s, sym, f"{unit} references forbidden libc/aeabi symbol {sym}")

            venc_obj = tdir / "cine_venc.o"
            rk = subprocess.run(
                [clang, *ko_cflags, "-c", str(FW_KRN_DIR / "cine_venc.c"), "-o", str(venc_obj)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(rk.returncode, 0, f"ARMv7 cine_venc.c compile failed:\n{rk.stderr}")
            self.assertEqual(rk.stderr.strip(), "", f"Unexpected compiler warning on cine_venc.c: {rk.stderr}")
            ko_relocs, ko_undefs = _parse_elf32_relocs_and_undef_syms(venc_obj.read_bytes())
            for sec_name, _, rdesc in ko_relocs:
                if sec_name.startswith(".debug"):
                    continue
                for bad in forbidden_ko_relocs:
                    self.assertNotIn(bad, rdesc, f"cine_venc.c ({sec_name}) emitted forbidden reloc {rdesc}")
            self.assertTrue(
                set(ko_undefs).issubset({"kallsyms_lookup_name", "printk"}),
                f"Unexpected undefined symbols in cine_venc.o: {ko_undefs}",
            )

            # Probe ARM32 ABI layout of struct cine_app
            abi_c = tdir / "abi_probe.c"
            abi_o = tdir / "abi_probe.o"
            abi_c.write_text(
                '#include <stddef.h>\n#include "cine_state.h"\n'
                "__attribute__((used)) const uint32_t kAbiProbe[4] = {\n"
                "    0xC14EA7C3u,\n"
                "    (uint32_t)sizeof(struct cine_app),\n"
                "    (uint32_t)offsetof(struct cine_app, status_magic),\n"
                "    (uint32_t)sizeof(((struct cine_app *)0)->lp_filt_pos)\n"
                "};\n",
                encoding="utf-8",
            )
            ra = subprocess.run([clang, *smod_cflags, "-c", str(abi_c), "-o", str(abi_o)], capture_output=True, text=True)
            self.assertEqual(ra.returncode, 0, f"ABI probe failed:\n{ra.stderr}")
            blob = abi_o.read_bytes()
            pos = blob.find(struct.pack("<I", 0xC14EA7C3))
            self.assertGreaterEqual(pos, 0, "ABI probe magic not found in ARM32 ELF")
            _, sz_app, off_magic, sz_filt_pos = struct.unpack_from("<4I", blob, pos)
            self.assertEqual(off_magic, 0, "offsetof(struct cine_app, status_magic) must stay 0")
            self.assertLessEqual(sz_app, 98304, f"sizeof(struct cine_app)={sz_app} exceeds 98304 B budget")
            self.assertEqual(sz_filt_pos, 65, "lp_filt_pos must cover LP_TOTAL_ITEMS (65)")

    def _verify_exhaustive_bijection(self, label: str) -> None:
        for filt in (-1, LP_FILTER_ALL, LP_FILTER_FUJI, LP_FILTER_SONY, LP_FILTER_CINE, LP_FILTER_FILM, 5):
            if LP_FILTER_ALL <= filt <= LP_FILTER_FILM:
                self.stock.harness_lp_set_filter_call(filt)
                self.branch.harness_lp_set_filter_call(filt)
            else:
                self.stock.harness_set_lp_filter_raw(filt)
                self.branch.harness_set_lp_filter_raw(filt)

            s_cnt = self.stock.harness_lp_filtered_count()
            b_cnt = self.branch.harness_lp_filtered_count()
            self.assertEqual(b_cnt, s_cnt, f"{label} filter={filt} count mismatch: {b_cnt} vs {s_cnt}")

            # Verify slot 0 ALWAYS returns -1 even though lp_filt_pos[0] stores (int8_t)(-total)!
            self.assertEqual(self.branch.harness_lp_filtered_pos(0), -1)

            for q in range(-1, 66):
                s_pos = self.stock.harness_lp_filtered_pos(q)
                b_pos = self.branch.harness_lp_filtered_pos(q)
                self.assertEqual(b_pos, s_pos, f"{label} filter={filt} pos(slot={q}): {b_pos} vs {s_pos}")

                s_slot = self.stock.harness_lp_filtered_slot_at(q)
                b_slot = self.branch.harness_lp_filtered_slot_at(q)
                self.assertEqual(b_slot, s_slot, f"{label} filter={filt} slot_at(pos={q}): {b_slot} vs {s_slot}")

            # Verify strict mathematical bijection on [0 .. b_cnt - 1] <-> matched slots
            for pos in range(b_cnt):
                sl = self.branch.harness_lp_filtered_slot_at(pos)
                self.assertGreater(sl, 0)
                self.assertEqual(self.branch.harness_lp_filtered_pos(sl), pos)

    def test_02_exhaustive_5_filter_x_neg1_65_bijection_and_pack_reload_invalidation(self) -> None:
        self._reset_smod_pair()
        for lib in (self.stock, self.branch):
            lib.harness_lp_open()

        # 1. Built-in 56 catalog (total = 57) across all filters & [-1..65]
        self._verify_exhaustive_bijection("builtin56")

        # 2. Direct pack reload invalidation WITHOUT calling lp_set_filter (changing total across 1..64)!
        rng = random.Random(0x10B17EC7)
        for active_cnt in (18, 33, 64, 1, 7, 12, 56):
            # Include sparse, dense, and empty-SONY / all-FILM distributions
            cats = (ctypes.c_uint8 * 64)()
            for i in range(active_cnt):
                if active_cnt == 12:
                    cats[i] = LP_FILTER_FILM  # FUJI/SONY/CINE all empty!
                elif active_cnt == 7:
                    cats[i] = 0  # uncategorized -> only visible in LP_FILTER_ALL
                else:
                    cats[i] = rng.choice([0, LP_FILTER_FUJI, LP_FILTER_SONY, LP_FILTER_CINE, LP_FILTER_FILM])

            # Keep active filter on FUJI/CINE/FILM WITHOUT calling lp_set_filter and verify auto-rebuild!
            for held_filt in (LP_FILTER_FUJI, LP_FILTER_SONY, LP_FILTER_CINE, LP_FILTER_FILM, LP_FILTER_ALL):
                self.stock.harness_set_lp_filter_raw(held_filt)
                self.branch.harness_set_lp_filter_raw(held_filt)
                self.stock.harness_mutate_pack_cats_raw(active_cnt, cats)
                self.branch.harness_mutate_pack_cats_raw(active_cnt, cats)

                self.assertEqual(
                    self.branch.harness_lp_filtered_count(),
                    self.stock.harness_lp_filtered_count(),
                    f"Auto-rebuild count failed for total={active_cnt + 1}, held_filt={held_filt}",
                )
                for q in range(-1, 66):
                    self.assertEqual(
                        self.branch.harness_lp_filtered_pos(q),
                        self.stock.harness_lp_filtered_pos(q),
                        f"Auto-rebuild pos({q}) failed for total={active_cnt + 1}, held_filt={held_filt}",
                    )
                    self.assertEqual(
                        self.branch.harness_lp_filtered_slot_at(q),
                        self.stock.harness_lp_filtered_slot_at(q),
                        f"Auto-rebuild slot_at({q}) failed for total={active_cnt + 1}, held_filt={held_filt}",
                    )

        # 3. Full UI SD pack import transitions (56 -> 18-slot Pack A -> 10-slot Pack B -> 18-slot Pack C -> Built-in 56)
        self._reset_smod_pair()
        pack_a = _build_zvlook01_bundle(
            [(f"a_{j}", ["Fuji Provia", "Sony Cinetone", "ARRI Alexa", "Kodak Portra"][j % 4], 10 + j) for j in range(18)]
        )
        pack_b = _build_zvlook01_bundle(
            [(f"b_{j}", ["Velvia 50", "Kodak Gold", "Venice 2"][j % 3], 40 + j) for j in range(10)]
        )
        pack_c = _build_zvlook01_bundle(
            [(f"c_{j}", ["Sony FL2", "Ilford HP5"][j % 2], 70 + j) for j in range(18)]
        )
        for lib in (self.stock, self.branch):
            lib.harness_set_sd_pack(0, b"1_MIX18.BIN", b"MIX18.BIN", pack_a, len(pack_a), 100)
            lib.harness_set_sd_pack(1, b"2_TEN10.BIN", b"TEN10.BIN", pack_b, len(pack_b), 200)
            lib.harness_set_sd_pack(2, b"3_SAME18.BIN", b"SAME18.BIN", pack_c, len(pack_c), 300)
            lib.harness_lp_open()

        for pack_row, tag in ((1, "sd18_a"), (2, "sd10_b"), (3, "sd18_c_same_total"), (0, "restore_builtin56")):
            for lib in (self.stock, self.branch):
                lib.harness_lp_touch(477, 28)  # Top SD tab
                lib.harness_lp_touch(80, 75 + pack_row * 54)
            self._verify_exhaustive_bijection(tag)
            self._assert_ui_and_gpu_parity(tag)

    def test_03_idempotent_vs_changing_tune_lut_open_off_row_and_chaos_parity(self) -> None:
        self._reset_smod_pair()

        # 1. Cold cine_lp_open arms catalog once; warm cine_lp_open skips ZVC_FD_CATALOG syscall
        self.stock.harness_reset_counters()
        self.branch.harness_reset_counters()
        self.stock.harness_lp_open()
        self.branch.harness_lp_open()
        self.assertGreaterEqual(_get_smod_counters(self.branch)[3], 1)
        self.assertEqual(self.branch.harness_get_lp_catalog_ready(), 1)
        self._assert_ui_and_gpu_parity("cold_open")

        self.stock.harness_reset_counters()
        self.branch.harness_reset_counters()
        for _ in range(12):
            self.stock.harness_lp_touch(577, 28)  # DONE -> close
            self.stock.harness_lp_open()
            self.branch.harness_lp_touch(577, 28)
            self.branch.harness_lp_open()
        self.assertEqual(_get_smod_counters(self.stock)[3], 12, "Stock calls ZVC_FD_CATALOG on every open")
        self.assertEqual(_get_smod_counters(self.branch)[3], 0, "Warm cine_lp_open must emit 0 catalog syscalls")
        self._assert_ui_and_gpu_parity("warm_open_12x")

        # 2. Idempotent OFF tab taps when already at Stock OFF (lp_sel == 0)
        for lib in (self.stock, self.branch):
            lib.harness_set_dirty(0)
        self.stock.harness_reset_counters()
        self.branch.harness_reset_counters()
        for _ in range(10):
            self.stock.harness_lp_touch(40, 28)  # OFF tab
            self.branch.harness_lp_touch(40, 28)
        self.assertEqual(_get_smod_counters(self.stock)[5], 10)
        self.assertEqual(_get_smod_counters(self.branch)[5], 0, "Idempotent OFF tap must emit 0 ZVC_FD_APPLY calls")
        self.assertEqual(self.branch.harness_get_dirty(), 0, "Idempotent OFF tap must leave dirty == 0")

        # Tapping OFF from SD tab while lp_sel == 0 switches tab & marks dirty, still with 0 ZVC_FD_APPLY calls
        for lib in (self.stock, self.branch):
            lib.harness_lp_touch(477, 28)  # SD tab
            lib.harness_set_dirty(0)
        self.branch.harness_reset_counters()
        self.stock.harness_lp_touch(40, 28)
        self.branch.harness_lp_touch(40, 28)
        self.assertEqual(_get_smod_counters(self.branch)[5], 0)
        self.assertEqual(self.branch.harness_get_dirty(), 1)
        self._assert_ui_and_gpu_parity("off_from_sd_tab")

        # 3. Select Look 1 via Left Dock row 0 (changing), then repeat tap 10x (idempotent)
        for lib in (self.stock, self.branch):
            lib.harness_lp_touch(100, 28)  # ALL filter -> selects Look 1
            lib.harness_set_dirty(0)
        self._assert_ui_and_gpu_parity("select_look_1")

        self.stock.harness_reset_counters()
        self.branch.harness_reset_counters()
        for _ in range(10):
            self.stock.harness_lp_touch(80, 75)  # Row 0 = Look 1 (already selected!)
            self.branch.harness_lp_touch(80, 75)
        self.assertEqual(_get_smod_counters(self.stock)[1], 10)
        self.assertEqual(_get_smod_counters(self.branch)[1], 0, "Idempotent Look row tap must do 0 /proc/cine_lut writes")
        self.assertEqual(_get_smod_counters(self.branch)[5], 0, "Idempotent Look row tap must do 0 ZVC_FD_APPLY writes")
        self.assertEqual(self.branch.harness_get_dirty(), 0, "Idempotent Look row tap must leave dirty == 0")

        # Look row tap while A/B Original is active MUST NOT short-circuit (must exit A/B & re-apply Look 1!)
        for lib in (self.stock, self.branch):
            lib.harness_lp_touch(350, 220)  # center tap -> A/B Original ON
            lib.harness_set_dirty(0)
        self.assertEqual(self.branch.harness_get_lp_ab_orig(), 1)
        self.branch.harness_reset_counters()
        self.stock.harness_lp_touch(80, 75)
        self.branch.harness_lp_touch(80, 75)
        self.assertEqual(self.branch.harness_get_lp_ab_orig(), 0)
        self.assertGreaterEqual(_get_smod_counters(self.branch)[5], 1)
        self.assertEqual(self.branch.harness_get_dirty(), 1)
        self._assert_ui_and_gpu_parity("row_tap_exits_ab")

        # 4. Idempotent vs changing lp_select_tune, lp_enter_zone2, and lp_set_param (wheel + slider)
        for lib in (self.stock, self.branch):
            lib.harness_lp_touch(130, 430)  # Tap STR tile -> enters Zone 2
            lib.harness_set_dirty(0)
        self.assertEqual(self.branch.harness_get_lp_focus_col(), 1)

        # Repeat taps on already-active STR tile, [+] at max STR=10, wheel CW at max STR=10, and top slider track
        self.stock.harness_reset_counters()
        self.branch.harness_reset_counters()
        for _ in range(8):
            for lib in (self.stock, self.branch):
                lib.harness_lp_touch(130, 430)  # same STR tile
                lib.harness_lp_touch(592, 120)  # [+] pill at STR=10 (clamped)
                lib.harness_lp_key(KEY_WHEEL_CW)  # wheel CW at STR=10 (clamped)
                lib.harness_lp_touch(592, 158)  # slider track top -> nv=10 (same)
        self.assertEqual(_get_smod_counters(self.stock)[5], 24)
        self.assertEqual(_get_smod_counters(self.branch)[1], 0)
        self.assertEqual(_get_smod_counters(self.branch)[5], 0)
        self.assertEqual(self.branch.harness_get_dirty(), 0, "Clamped/idempotent tune inputs must leave dirty == 0")

        # Changing STR (10 -> 7) and extended WB_BA (0 -> +3) must apply identically and mark dirty
        for lib in (self.stock, self.branch):
            lib.harness_lp_key(KEY_WHEEL_CCW)
            lib.harness_lp_key(KEY_WHEEL_CCW)
            lib.harness_lp_key(KEY_WHEEL_CCW)
        self.assertEqual(self.branch.harness_lp_get_param_call(1, PAR_STRENGTH), 7)
        self.assertEqual(self.branch.harness_get_dirty(), 1)
        self._assert_ui_and_gpu_parity("str_changed_to_70pct")

        # Same-value lp_set_param while A/B Original is active MUST exit A/B and re-apply hardware LUT!
        for lib in (self.stock, self.branch):
            lib.harness_lp_touch(350, 220)  # A/B ON
            lib.harness_set_dirty(0)
        self.branch.harness_reset_counters()
        self.stock.harness_lp_set_param_call(PAR_STRENGTH, 7)
        self.branch.harness_lp_set_param_call(PAR_STRENGTH, 7)
        self.assertEqual(self.branch.harness_get_lp_ab_orig(), 0)
        self.assertGreaterEqual(_get_smod_counters(self.branch)[5], 1)
        self.assertEqual(self.branch.harness_get_dirty(), 1)
        self._assert_ui_and_gpu_parity("set_param_same_val_exits_ab")

        # Same-value lp_set_param while Stock OFF (lp_sel == 0) MUST restore lp_last_sel and apply!
        for lib in (self.stock, self.branch):
            lib.harness_lp_touch(40, 28)  # Stock OFF (lp_sel=0, lp_last_sel=1)
            lib.harness_set_dirty(0)
        self.branch.harness_reset_counters()
        self.stock.harness_lp_set_param_call(PAR_STRENGTH, 7)
        self.branch.harness_lp_set_param_call(PAR_STRENGTH, 7)
        self.assertEqual(self.branch.harness_get_lp_sel(), 1)
        self.assertGreaterEqual(_get_smod_counters(self.branch)[5], 1)
        self._assert_ui_and_gpu_parity("set_param_from_stock_off")

        # 5. 400-step randomized chaos UI trace (keys + touches across all 4 docks + A/B + filters + tune pages)
        rng = random.Random(0xCA73F203)
        keys = [
            KEY_UP_PRESS,
            KEY_DOWN_PRESS,
            KEY_LEFT_PRESS,
            KEY_RIGHT_PRESS,
            KEY_WHEEL_CW,
            KEY_WHEEL_CCW,
            KEY_ENTER_PRESS,
            KEY_MENU_PRESS,
        ]
        touch_pts = [
            (40, 28), (100, 28), (168, 28), (245, 28), (322, 28), (400, 28),  # OFF..FILM
            (80, 75), (80, 129), (80, 183), (80, 237), (80, 291), (80, 345),   # 6 Look cards
            (50, 430), (130, 430), (218, 430), (306, 430), (394, 430), (482, 430), (570, 430),  # Tune bar
            (592, 120), (592, 158), (592, 200), (592, 243), (592, 295), (592, 328), (592, 360),  # Slider
            (350, 220),  # Center A/B toggle
        ]
        for step in range(400):
            if self.branch.harness_get_active_view() != 2:
                self.stock.harness_lp_open()
                self.branch.harness_lp_open()
            elif rng.random() < 0.45:
                k = rng.choice(keys)
                self.stock.harness_lp_key(k)
                self.branch.harness_lp_key(k)
            else:
                tx, ty = rng.choice(touch_pts)
                self.stock.harness_lp_touch(tx, ty)
                self.branch.harness_lp_touch(tx, ty)
            if self.branch.harness_get_active_view() == 2:
                self._assert_ui_and_gpu_parity(f"chaos_step_{step}")

    def test_04_venc_live_ram_dedup_rtos_reset_self_heal_and_rmmod_insmod_recovery(self) -> None:
        self.venc_stock.venc_harness_boot_stock_ram(1)
        self.venc_branch.venc_harness_boot_stock_ram(1)

        # 1. Boot-time stock RAM detection: B0, C0, G0 are already stock in live RAM -> 0 cleans / 0 DSBs!
        self.venc_branch.venc_harness_reset_counts()
        for cmd in (b"B0", b"C0", b"G0"):
            self.assertEqual(self.venc_stock.venc_harness_cmd(cmd, 2), 2)
            self.assertEqual(self.venc_branch.venc_harness_cmd(cmd, 2), 2)
            self.assertEqual(self.venc_branch.venc_harness_ram_hash(), self.venc_stock.venc_harness_ram_hash())
        self.assertEqual(_get_venc_counts(self.venc_branch), (0, 0), "Stock B0/C0/G0 at boot must emit 0 mcr/dsb")

        # 2. Full mode transitions B1->B2->B0, C1->C2->C0, G1->G0 match stock RAM bit-for-bit,
        #    and duplicate writes immediately afterward emit 0 mcr / 0 dsb!
        for cmd in (b"B1", b"B2", b"B0", b"C1", b"C2", b"C0", b"G1", b"G0"):
            self.venc_stock.venc_harness_reset_counts()
            self.venc_branch.venc_harness_reset_counts()
            self.assertEqual(self.venc_stock.venc_harness_cmd(cmd, 2), 2)
            self.assertEqual(self.venc_branch.venc_harness_cmd(cmd, 2), 2)
            self.assertEqual(
                self.venc_branch.venc_harness_ram_hash(),
                self.venc_stock.venc_harness_ram_hash(),
                f"RAM hash mismatch after transition {cmd!r}",
            )
            self.assertGreater(_get_venc_counts(self.venc_branch)[0], 0)

            # Immediate duplicate write x 5 -> 0 mcr, 0 dsb
            self.venc_branch.venc_harness_reset_counts()
            for _ in range(5):
                self.assertEqual(self.venc_branch.venc_harness_cmd(cmd, 2), 2)
            self.assertEqual(_get_venc_counts(self.venc_branch), (0, 0), f"Duplicate {cmd!r} must emit 0 mcr/dsb")

        # 3. Simulated RTOS av-cam.bin RAM reset while B2 + C2 + G1 are active -> 100% live-sentinel self-heal!
        for cmd in (b"B2", b"C2", b"G1"):
            self.venc_stock.venc_harness_cmd(cmd, 2)
            self.venc_branch.venc_harness_cmd(cmd, 2)
        target_active_hash = self.venc_stock.venc_harness_ram_hash()
        self.assertEqual(self.venc_branch.venc_harness_ram_hash(), target_active_hash)

        # Simulate Sony RTOS resetting av-cam.bin VENC/OG tables in RAM back to stock without reloading .ko
        self.venc_branch.venc_harness_simulate_rtos_ram_reset(1)
        self.assertNotEqual(self.venc_branch.venc_harness_ram_hash(), target_active_hash)

        for cmd in (b"B2", b"C2", b"G1"):
            self.venc_branch.venc_harness_reset_counts()
            self.assertEqual(self.venc_branch.venc_harness_cmd(cmd, 2), 2)
            self.assertGreater(
                _get_venc_counts(self.venc_branch)[0],
                0,
                f"Live-RAM sentinel must detect RTOS reset and self-heal {cmd!r}!",
            )
        self.assertEqual(
            self.venc_branch.venc_harness_ram_hash(),
            target_active_hash,
            "Self-healed RAM after RTOS reset must match active B2+C2+G1 state bit-for-bit!",
        )

        # Partial single-sentinel clobber tests (FHD bitrate only, 4K chroma flag only, last OG unit[217] only)
        partial_sentinels = [
            (0x63EA5D94 + 0x34, 0x000BEBC1, b"B2"),  # kVencFhd50[0] + VENC_OFF_BR reset to 50M while 4K stays 200M
            (0x63EA59AC + 0x24, 0x00070500, b"C2"),  # kVenc4k100m[0] + VENC_OFF_FLG reset to 4:2:0 while FHD stays 4:2:2
        ]
        for addr, clobber_val, heal_cmd in partial_sentinels:
            self.venc_branch.venc_harness_set_u32(addr, clobber_val)
            self.venc_branch.venc_harness_reset_counts()
            self.venc_branch.venc_harness_cmd(heal_cmd, 2)
            self.assertGreater(_get_venc_counts(self.venc_branch)[0], 0, f"Partial clobber on {heal_cmd!r} must heal")
            self.assertEqual(self.venc_branch.venc_harness_ram_hash(), target_active_hash)

        self.venc_branch.venc_harness_restore_og_unit_stock(217)  # last OG unit reset to stock while unit[0] stays target
        self.venc_branch.venc_harness_reset_counts()
        self.venc_branch.venc_harness_cmd(b"G1", 2)
        self.assertGreater(_get_venc_counts(self.venc_branch)[0], 0, "Clobbered kOgR726Units[N-1] must self-heal")

        # 4. Simulated rmmod + insmod while B2 + C1 + G1 are active in live RAM
        self.venc_stock.venc_harness_boot_stock_ram(1)
        self.venc_branch.venc_harness_boot_stock_ram(1)
        for cmd in (b"B2", b"C1", b"G1"):
            self.venc_stock.venc_harness_cmd(cmd, 2)
            self.venc_branch.venc_harness_cmd(cmd, 2)
        active_b2_c1_g1_hash = self.venc_stock.venc_harness_ram_hash()

        self.assertEqual(self.venc_branch.venc_harness_reload_module(), 0)
        self.venc_branch.venc_harness_reset_counts()
        for cmd in (b"B2", b"C1", b"G1"):
            self.assertEqual(self.venc_branch.venc_harness_cmd(cmd, 2), 2)
        self.assertEqual(
            _get_venc_counts(self.venc_branch),
            (0, 0),
            "init_module must recover active B2/C1/G1 from live RAM so post-insmod sync writes emit 0 mcr/dsb!",
        )
        self.assertEqual(self.venc_branch.venc_harness_ram_hash(), active_b2_c1_g1_hash)

        # And restoring B0, C0, G0 after rmmod/insmod cleanly transitions back
        for cmd in (b"B0", b"C0", b"G0"):
            self.venc_branch.venc_harness_reset_counts()
            self.venc_branch.venc_harness_cmd(cmd, 2)
            self.assertGreater(_get_venc_counts(self.venc_branch)[0], 0)

        # 5. Fail-closed OG corrupt unit & temporarily offline ORIL magic must NOT poison g_cur_*
        self.venc_branch.venc_harness_boot_stock_ram(1)
        self.venc_branch.venc_harness_corrupt_og_unit(17, 0xDEADBEEF)
        self.venc_branch.venc_harness_reset_counts()
        self.venc_branch.venc_harness_cmd(b"G1", 2)
        self.assertEqual(_get_venc_counts(self.venc_branch), (0, 0))
        # Repair unit 17 back to stock -> G1 must now succeed (proving g_cur_og was NOT poisoned to 1!)
        self.venc_branch.venc_harness_restore_og_unit_stock(17)
        self.venc_branch.venc_harness_cmd(b"G1", 2)
        self.assertGreater(_get_venc_counts(self.venc_branch)[0], 0)

        # Offline ORIL magic guard
        self.venc_branch.venc_harness_boot_stock_ram(1)
        self.venc_branch.venc_harness_set_u32(0x635C6004, 0)
        self.venc_branch.venc_harness_cmd(b"B2", 2)
        self.venc_branch.venc_harness_set_u32(0x635C6004, 0x4C49524F)
        self.venc_branch.venc_harness_reset_counts()
        self.venc_branch.venc_harness_cmd(b"B2", 2)
        self.assertGreater(_get_venc_counts(self.venc_branch)[0], 0, "Offline ORIL write must not poison g_cur_br")

    def run_21_round_benchmarks(self, verbose: bool = False) -> list[tuple[str, float, float, float, float, float]]:
        rounds = 21

        # Setup LookPicker benchmark state
        self._reset_smod_pair()
        for lib in (self.stock, self.branch):
            lib.harness_lp_open()
            lib.harness_lp_touch(100, 28)  # ALL -> Look 1
            lib.harness_lp_touch(130, 430)  # STR tile (value = 10 = max)
            lib.harness_lp_render_now()

        # M1: 60 fps filtered scroll & 6-row lookup across ALL/FUJI/SONY/CINE/FILM x 4,000 steps
        m1_b, m1_a = _interleaved_rounds(
            rounds,
            lambda: self.stock.harness_bench_filter_scroll_and_lookup(4000),
            lambda: self.branch.harness_bench_filter_scroll_and_lookup(4000),
        )

        # M2: Idempotent Tune slider/wheel/tile/row/warm-open burst x 1,000 events (with dirty-gated render)
        for lib in (self.stock, self.branch):
            lib.harness_lp_open()
            lib.harness_lp_touch(100, 28)
            lib.harness_lp_touch(130, 430)
            lib.harness_lp_render_now()
        m2_b, m2_a = _interleaved_rounds(
            rounds,
            lambda: self.stock.harness_bench_idempotent_ui_burst(1000),
            lambda: self.branch.harness_bench_idempotent_ui_burst(1000),
        )

        # M3: Kernel /proc/cine_venc periodic B2+C2+G1 enforcement poll x 1,000 cycles
        self.venc_stock.venc_harness_boot_stock_ram(1)
        self.venc_branch.venc_harness_boot_stock_ram(1)
        for cmd in (b"B2", b"C2", b"G1"):
            self.venc_stock.venc_harness_cmd(cmd, 2)
            self.venc_branch.venc_harness_cmd(cmd, 2)
        m3_b, m3_a = _interleaved_rounds(
            rounds,
            lambda: self.venc_stock.venc_harness_bench_poll(1000),
            lambda: self.venc_branch.venc_harness_bench_poll(1000),
        )

        # M4 [Bad cond]: Rapid pack-size reload & filter thrash (total 57<->19<->33<->65 every call) x 2,000 cycles
        m4_b, m4_a = _interleaved_rounds(
            rounds,
            lambda: self.stock.harness_bench_bad_pack_reload_thrash(2000),
            lambda: self.branch.harness_bench_bad_pack_reload_thrash(2000),
        )

        # M5 [Bad cond]: RTOS av-cam.bin RAM reset storm every 4th VENC poll x 600 cycles
        m5_b, m5_a = _interleaved_rounds(
            rounds,
            lambda: self.venc_stock.venc_harness_bench_rtos_reset_storm(600),
            lambda: self.venc_branch.venc_harness_bench_rtos_reset_storm(600),
        )

        # M6 [Honest ~1.0x]: Distinct PAR_CONTRAST sweep (-8..+9) where every step changes value x 400 steps
        for lib in (self.stock, self.branch):
            lib.harness_lp_open()
            lib.harness_lp_touch(100, 28)
            lib.harness_lp_render_now()
        m6_b, m6_a = _interleaved_rounds(
            rounds,
            lambda: self.stock.harness_bench_distinct_tune_sweep(400),
            lambda: self.branch.harness_bench_distinct_tune_sweep(400),
        )

        # M7 [Honest ~1.0x]: Distinct VENC mode transitions (B1/C1/G1 <-> B2/C2/G0) every write x 300 loops
        self.venc_stock.venc_harness_boot_stock_ram(1)
        self.venc_branch.venc_harness_boot_stock_ram(1)
        m7_b, m7_a = _interleaved_rounds(
            rounds,
            lambda: self.venc_stock.venc_harness_bench_distinct_transitions(300),
            lambda: self.venc_branch.venc_harness_bench_distinct_transitions(300),
        )

        measured_rows = [
            ("LookPicker 5-filter scroll & 6-row lookup x 4,000", m1_b, m1_a),
            ("Idempotent Tune slider/wheel/tile/row/open burst x 1,000", m2_b, m2_a),
            ("Kernel `/proc/cine_venc` `B2+C2+G1` enforcement poll x 1,000", m3_b, m3_a),
            ("[Bad cond] Pack-total reload (`57/19/33/65`) & filter thrash x 2,000", m4_b, m4_a),
            ("[Bad cond] RTOS `av-cam.bin` RAM reset every 4th VENC poll x 600", m5_b, m5_a),
            ("[Honest ~1.0x] Distinct `PAR_CONTRAST` value sweep x 400", m6_b, m6_a),
            ("[Honest ~1.0x] Distinct VENC transitions (`B1/C1/G1 <-> B2/C2/G0`) x 300", m7_b, m7_a),
        ]

        # Calibrated ARM Cortex-A5 hardware/kernel syscall & CP15 D-cache/DSB cost model (SIMULATED)
        # Collect exact operation counters for one deterministic pass of M2, M3, M5, M6, M7
        for lib in (self.stock, self.branch):
            lib.harness_lp_open()
            lib.harness_lp_touch(100, 28)
            lib.harness_lp_touch(130, 430)
            lib.harness_lp_render_now()
            lib.harness_reset_counters()
            lib.harness_bench_idempotent_ui_burst(1000)
        s_c2 = _get_smod_counters(self.stock)
        b_c2 = _get_smod_counters(self.branch)

        for vlib in (self.venc_stock, self.venc_branch):
            vlib.venc_harness_boot_stock_ram(1)
            for cmd in (b"B2", b"C2", b"G1"):
                vlib.venc_harness_cmd(cmd, 2)
            vlib.venc_harness_reset_counts()
            vlib.venc_harness_bench_poll(1000)
        s_v3 = _get_venc_counts(self.venc_stock)
        b_v3 = _get_venc_counts(self.venc_branch)

        for vlib in (self.venc_stock, self.venc_branch):
            vlib.venc_harness_reset_counts()
            vlib.venc_harness_bench_rtos_reset_storm(600)
        s_v5 = _get_venc_counts(self.venc_stock)
        b_v5 = _get_venc_counts(self.venc_branch)

        # Cortex-A5 504 MHz hardware latency model (ms):
        # /proc/cine_lut open+write(2048)+close = 0.018 ms, ZVC_FD_CATALOG/APPLY syscall = 0.0035 ms,
        # 59-panel/33-label libObj.so GPU frame = 0.145 ms, CP15 mcr clean = 0.00012 ms, DSB = 0.00028 ms
        def _sim_smod_ms(cpu_samples: list[float], cnt: tuple[int, ...]) -> list[float]:
            hw_ms = (
                cnt[1] * 0.018
                + (cnt[3] + cnt[5]) * 0.0035
                + cnt[7] * 0.145
            )
            return [x * 3.8 + hw_ms for x in cpu_samples]

        def _sim_venc_ms(cpu_samples: list[float], vcnt: tuple[int, int]) -> list[float]:
            hw_ms = vcnt[0] * 0.00012 + vcnt[1] * 0.00028
            return [x * 3.8 + hw_ms for x in cpu_samples]

        summary: list[tuple[str, float, float, float, float, float]] = []
        if verbose:
            print("=== MEASURED (21 interleaved rounds, host clang -Os shared libraries) ===")
        for title, sb, sa in measured_rows:
            mb, iqrb, minb, maxb = _summary_stats(sb)
            ma, iqra, mina, maxa = _summary_stats(sa)
            sp = mb / ma if ma > 0 else 1.0
            summary.append((title, mb, ma, sp, iqrb, iqra))
            if verbose:
                print(
                    f"  {title}\n"
                    f"    Before: {mb:.3f} ms (IQR {iqrb:.3f}, [{minb:.3f} - {maxb:.3f}])\n"
                    f"    After : {ma:.3f} ms (IQR {iqra:.3f}, [{mina:.3f} - {maxa:.3f}]) -> {sp:.2f}x"
                )

        if verbose:
            print("\n=== SIMULATED (21 interleaved rounds, Cortex-A5 504 MHz syscall/GPU/CP15 model) ===")
            sim_rows = [
                ("LookPicker 5-filter scroll & 6-row lookup x 4,000", [x * 3.8 for x in m1_b], [x * 3.8 for x in m1_a]),
                (
                    f"Idempotent Tune/UI burst x 1,000 (LUT writes {s_c2[1]}->{b_c2[1]}, apply {s_c2[5]}->{b_c2[5]}, OSD frames {s_c2[7]}->{b_c2[7]})",
                    _sim_smod_ms(m2_b, s_c2),
                    _sim_smod_ms(m2_a, b_c2),
                ),
                (
                    f"Kernel `/proc/cine_venc` `B2+C2+G1` poll x 1,000 (mcr {s_v3[0]}->{b_v3[0]}, dsb {s_v3[1]}->{b_v3[1]})",
                    _sim_venc_ms(m3_b, s_v3),
                    _sim_venc_ms(m3_a, b_v3),
                ),
                (
                    "[Bad cond] Pack-total reload (`57/19/33/65`) & filter thrash x 2,000",
                    [x * 3.8 for x in m4_b],
                    [x * 3.8 for x in m4_a],
                ),
                (
                    f"[Bad cond] RTOS RAM reset every 4th VENC poll x 600 (mcr {s_v5[0]}->{b_v5[0]}, dsb {s_v5[1]}->{b_v5[1]})",
                    _sim_venc_ms(m5_b, s_v5),
                    _sim_venc_ms(m5_a, b_v5),
                ),
                ("[Honest ~1.0x] Distinct `PAR_CONTRAST` value sweep x 400", [x * 3.8 for x in m6_b], [x * 3.8 for x in m6_a]),
                ("[Honest ~1.0x] Distinct VENC transitions x 300", [x * 3.8 for x in m7_b], [x * 3.8 for x in m7_a]),
            ]
            for title, sb, sa in sim_rows:
                mb, iqrb, minb, maxb = _summary_stats(sb)
                ma, iqra, mina, maxa = _summary_stats(sa)
                sp = mb / ma if ma > 0 else 1.0
                print(
                    f"  {title}\n"
                    f"    Before: {mb:.3f} ms (IQR {iqrb:.3f}, [{minb:.3f} - {maxb:.3f}])\n"
                    f"    After : {ma:.3f} ms (IQR {iqra:.3f}, [{mina:.3f} - {maxa:.3f}]) -> {sp:.2f}x"
                )
        return summary

    def test_05_21_round_interleaved_measured_and_simulated_benchmarks(self) -> None:
        rows = self.run_21_round_benchmarks(verbose=False)
        self.assertEqual(len(rows), 7)
        # Filter bijection, idempotent Tune/UI burst, and VENC dedup must show clear repeatable speedups
        self.assertGreater(rows[0][3], 2.0, f"Expected >2x speedup on filter lookup, got {rows[0][3]:.2f}x")
        self.assertGreater(rows[1][3], 5.0, f"Expected >5x speedup on idempotent UI burst, got {rows[1][3]:.2f}x")
        self.assertGreater(rows[2][3], 3.0, f"Expected >3x speedup on VENC dedup poll, got {rows[2][3]:.2f}x")


if __name__ == "__main__":
    if "--bench" in sys.argv:
        sys.argv.remove("--bench")
        suite_case = TestFirmwareLookPickerBijectionAndVencGuard("test_05_21_round_interleaved_measured_and_simulated_benchmarks")
        TestFirmwareLookPickerBijectionAndVencGuard.setUpClass()
        try:
            suite_case.run_21_round_benchmarks(verbose=True)
        finally:
            TestFirmwareLookPickerBijectionAndVencGuard.tearDownClass()
    else:
        unittest.main()
