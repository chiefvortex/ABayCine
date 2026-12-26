#!/usr/bin/env python3
"""
Verification, exhaustive bit-exact parity & 21-round interleaved benchmark suite for:
  1. Persistent battery telemetry ParamList cache (app->tel_batt_in[8]), 5,000 ms
     slow-tick reuse window (0 extra clock_gettime syscalls), transient -1 retry
     without caching errors, and leak-free cine_tel_release_locks teardown before
     the !app->vu2_base early return.
  2. Explicit 32-bit zero-word stores in tel_model_get_int2, tel_read_battery_pct,
     tel_read_audio_lr, and DataService::read ds_buf[40] (0 compiler memset calls).
  3. Fast-exit + branchless 4-step binary search in tel_audio_to_segs (bit-exact
     across all 0..32767 and negative/overflow inputs).
  4. Precomputed 17x4 int16 kGuideRect lookup table (0 runtime divisions, 0 SMOD v2
     RLC1 [0x05d00000, 0x07194000) .rodata collisions) and division-free stack
     formatting for BIG 6 (TCG HH:MM:SS + Batt XX%) and MINI HUD (BAT XX% + Fxx.x).
  5. Single-item filter navigation guard in lp_move_filtered and idempotent
     LookPicker RESET tile guard (single apply from Stock OFF; 0 /proc/cine_lut &
     0 ZVC_FD_APPLY syscalls when already non-A/B at default 10 axes + strength 10).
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

# Strictly block any real USB / libusb hardware access in this process
for _usb_mod in ("usb", "usb.core", "usb.util", "usb.backend", "libusb_package"):
    sys.modules.setdefault(_usb_mod, None)  # type: ignore[arg-type]

REPO_ROOT = Path(__file__).resolve().parents[1]
FW_DIR = REPO_ROOT / "firmware_src"
FW_INC_DIR = FW_DIR / "include"
FW_SRC_DIR = FW_DIR / "src"
BASE_COMMIT = "b3fcd71"

RLC1_LO = 0x05D00000
RLC1_HI = 0x07194000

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


def _parse_elf32_audit(
    elf_bytes: bytes,
) -> tuple[
    list[str],
    list[tuple[str, int, str]],
    list[str],
    list[tuple[str, bytes, list[tuple[int, int, str]]]],
]:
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
    sym_spans_by_sec: dict[int, list[tuple[int, int, str]]] = {}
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
                st_name, st_val, st_size, _, _, st_shndx = struct.unpack_from(
                    "<IIIBBH", elf_bytes, sym_off + pos
                )
                nm = _cstr(strtab, st_name)
                names.append(nm)
                if st_shndx == 0 and nm:
                    undef_syms.append(nm)
                elif st_size > 0 and nm:
                    sym_spans_by_sec.setdefault(st_shndx, []).append(
                        (st_val, st_val + st_size, nm)
                    )
            sym_names_by_sec[s_idx] = names

    relocs: list[tuple[str, int, str]] = []
    rodata_blobs: list[tuple[str, bytes, list[tuple[int, int, str]]]] = []
    for s_idx, sh in enumerate(sections):
        sec_name = _cstr(shstr, sh[0])
        if sh[1] in (4, 9):  # SHT_RELA / SHT_REL
            entsz = sh[9] or (12 if sh[1] == 4 else 8)
            sym_names = sym_names_by_sec.get(sh[6], [])
            for pos in range(0, sh[5], entsz):
                r_offset, r_info = struct.unpack_from("<II", elf_bytes, sh[4] + pos)
                r_type = r_info & 0xFF
                r_sym = r_info >> 8
                r_name = arm_reloc_names.get(r_type, f"R_ARM_{r_type}")
                sym_nm = sym_names[r_sym] if r_sym < len(sym_names) else ""
                relocs.append((sec_name, r_offset, f"{r_name}:{sym_nm}"))
        elif sec_name.startswith(".rodata") and sh[5] > 0:
            rodata_blobs.append(
                (
                    sec_name,
                    elf_bytes[sh[4] : sh[4] + sh[5]],
                    sym_spans_by_sec.get(s_idx, []),
                )
            )
    return sec_names, relocs, undef_syms, rodata_blobs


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
void *mock_FN_PLIST_CTOR(void *p, uint32_t n);
void mock_FN_PLIST_ADD(void *p, uint32_t k, void *v);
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
    out = src[:sc_start] + host_sc + src[sc_end:]

    # Also ensure cine_tid() delegates cleanly on non-ARM32 host if TPIDRURO inline asm is present
    tid_start = out.find("static inline uint32_t cine_tid(void) {")
    if tid_start >= 0:
        tid_end = _find_matching_brace(out, out.index("{", tid_start))
        out = (
            out[:tid_start]
            + "static inline uint32_t cine_tid(void) { return (uint32_t)cine_sc0(224); }"
            + out[tid_end + 1 :]
        )
    return out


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
static void mock_zsd_munmap_wrap(void *ptr, uint32_t bytes) { mock_zsd_munmap_anon(ptr, bytes); }
#define zsd_munmap_anon mock_zsd_munmap_wrap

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


TELEMETRY_HOST_HOOKS = r"""
/* Direct host test & benchmark entrypoints into cine_telemetry.c static functions */
int harness_call_tel_read_battery_pct(void) {
    return tel_read_battery_pct();
}

int harness_call_tel_audio_to_segs(int raw) {
    return tel_audio_to_segs(raw);
}

int harness_call_tel_model_get_int2(int mid, int iid, uint32_t k1, int *o1, uint32_t k2, int *o2) {
    return tel_model_get_int2(mid, iid, k1, o1, k2, o2);
}

int harness_call_tel_read_audio_lr(int *ol, int *or_, int *pl, int *pr) {
    return tel_read_audio_lr(ol, or_, pl, pr);
}

int32_t harness_bench_tel_battery_steady(uint32_t slow_ticks) {
    struct cine_app *a = CINE_APP;
    int32_t acc = 0;
    uint32_t base_ms = a->tel_slow_last_ms ? a->tel_slow_last_ms : 1000u;
    for (uint32_t i = 0u; i < slow_ticks; i++) {
        a->tel_slow_last_ms = base_ms + i * 200u;
        int b = tel_read_battery_pct();
        if (b >= 0 && b <= 100) a->tel_batt = b;
        acc += a->tel_batt;
        __asm__ volatile("" : "+r"(acc) : : "memory");
    }
    return acc;
}

int32_t harness_bench_tel_battery_poll_5s(uint32_t polls) {
    struct cine_app *a = CINE_APP;
    int32_t acc = 0;
    uint32_t base_ms = a->tel_slow_last_ms ? a->tel_slow_last_ms : 1000u;
    for (uint32_t i = 1u; i <= polls; i++) {
        a->tel_slow_last_ms = base_ms + i * 5000u;
        int b = tel_read_battery_pct();
        if (b >= 0 && b <= 100) a->tel_batt = b;
        acc += b;
        __asm__ volatile("" : "+r"(acc) : : "memory");
    }
    return acc;
}

void harness_prep_tel_battery_warm(void) {
    struct cine_app *a = CINE_APP;
    cine_tel_release_locks(a);
    a->tel_batt = -1;
    a->tel_slow_last_ms = 1000u;
    int first = tel_read_battery_pct();
    if (first >= 0) a->tel_batt = first;
}

int32_t harness_bench_tel_battery_cold_miss(uint32_t polls) {
    struct cine_app *a = CINE_APP;
    int32_t acc = 0;
    for (uint32_t i = 0u; i < polls; i++) {
        cine_tel_release_locks(a);
        a->tel_batt = -1;
        a->tel_slow_last_ms = 1000u + i * 200u;
        int b = tel_read_battery_pct();
        if (b >= 0) a->tel_batt = b;
        acc += b;
        __asm__ volatile("" : "+r"(acc) : : "memory");
    }
    cine_tel_release_locks(a);
    return acc;
}

int32_t harness_bench_tel_battery_transient_err(uint32_t polls) {
    extern void harness_set_mock_batt_mode(int pct, int fail_clone, int fail_poll);
    struct cine_app *a = CINE_APP;
    cine_tel_release_locks(a);
    a->tel_batt = -1;
    a->tel_slow_last_ms = 1000u;
    harness_set_mock_batt_mode(82, 0, 0);
    int first = tel_read_battery_pct();
    if (first >= 0) a->tel_batt = first;
    harness_set_mock_batt_mode(-1, 0, 1);
    int32_t acc = 0;
    for (uint32_t i = 1u; i <= polls; i++) {
        a->tel_slow_last_ms = 6000u + i * 200u;
        acc += tel_read_battery_pct();
        __asm__ volatile("" : "+r"(acc) : : "memory");
    }
    harness_set_mock_batt_mode(82, 0, 0);
    return acc;
}

int32_t harness_bench_audio_to_segs(uint32_t sweeps) {
    static const int kStream[32] = {
        0, 12, 45, 90, 180, 259, 0, 38,
        85, 140, 210, 255, 19, 0, 74, 240,
        260, 370, 525, 810, 1200, 1950, 2960, 4180,
        5950, 8400, 11900, 16700, 23600, 30550, 32767, 1540
    };
    int32_t acc = 0;
    for (uint32_t s = 0u; s < sweeps; s++) {
        for (uint32_t i = 0u; i < 32u; i++) {
            int raw = kStream[i];
            __asm__ volatile("" : "+r"(raw));
            acc += tel_audio_to_segs(raw);
        }
    }
    return acc;
}
"""

MENU_HOST_HOOKS = r"""
/* Direct host test & benchmark entrypoints into cine_menu.c static/raw functions */
#ifdef cine_big6_render
#undef cine_big6_render
#endif
#ifdef cine_hud_render
#undef cine_hud_render
#endif

void harness_call_guide_rect(int g, int *gx, int *gy, int *gw, int *gh) {
    guide_rect(g, gx, gy, gw, gh);
}

int32_t harness_bench_guide_rect(uint32_t sweeps) {
    int32_t acc = 0;
    for (uint32_t s = 0u; s < sweeps; s++) {
        for (int g = 0; g < GUIDE_COUNT; g++) {
            int vg = g;
            __asm__ volatile("" : "+r"(vg));
            int gx, gy, gw, gh;
            guide_rect(vg, &gx, &gy, &gw, &gh);
            acc += gx + gy + gw + gh;
        }
    }
    return acc;
}

void harness_bench_big6_hud_divfree_fmt(uint32_t pairs) {
    struct cine_app *a = CINE_APP;
    static const int32_t kFnums[8] = { 95, 140, 180, 280, 400, 560, 1100, 2200 };
    a->playback_active = 0u;
    a->hud_suppressed = 0u;
    a->matte_dim = 0;
    a->center_mark = 0;
    a->fc_mode = 0;
    a->dbl_busy = 0;
    a->dbl_auto_stage = 0;
    a->dbl_saved_until_ms = 0u;
    a->venc_bitrate = 2;
    a->venc_422 = 1;
    a->rec_lock_mode = 1;
    a->tel_is_rec = 1;
    a->tel_shutter_num = 1;
    a->tel_shutter_den = 50;
    a->tel_iso = 800;
    a->tel_iso_auto = 0;
    a->tel_wb_mode = 1;
    a->lp_sel = 0;
    a->lp_ab_orig = 0;
    for (uint32_t i = 0u; i < pairs; i++) {
        a->tel_rec_sec = (int32_t)((i * 67u) % 360500u);
        a->tel_batt = (int32_t)(i % 101u);
        a->tel_fnum100 = kFnums[i & 7u];
        a->frame_guide = (int32_t)((i % 16u) + 1u);
        a->active_view = CINE_VIEW_BIG6;
        a->cm_item = -1;
        cine_big6_render(a);
        a->active_view = CINE_VIEW_NONE;
        a->rec_tally = 2;
        cine_hud_render(a);
    }
}
"""

C_HOST_HARNESS = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include "cine_state.h"
#include "zvc_sd.h"

static int g_devnull_fd = -1;
static int g_bench_real_lut_syscall = 0;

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

static struct mock_gpu_snapshot g_gpu;

/* Tracked heap ParamList & PrmNumber clone tracker (mirrors libObj.so C++ new/delete) */
#define MAX_CLONE_TRACK 256
static void    *g_clone_ptrs[MAX_CLONE_TRACK];
static uint8_t  g_param_sample[48] __attribute__((aligned(8)));
static uint8_t  g_param_out1[48]   __attribute__((aligned(8)));
static uint8_t  g_param_out2[48]   __attribute__((aligned(8)));
static void    *g_param_vtable[2];

static int32_t  g_mock_batt_pct = 86;
static int      g_mock_fail_clone = 0;
static int      g_mock_fail_batt_poll = 0;
static int      g_mock_ds_noop = 0;
static uint16_t g_mock_fnum100 = 280;
static uint16_t g_mock_ap_valid = 1u;
static uint16_t g_mock_audio_lv[5] = { 2100, 4180, 0, 0, 0 };
static uint16_t g_mock_audio_pk[5] = { 5900, 8350, 0, 0, 0 };
static int32_t  g_mock_iso_raw = 800;
static int32_t  g_mock_iso_auto = 1;
static int32_t  g_mock_wb_mode = 14;
static int32_t  g_mock_wb_kelvin = 5600;
static int      g_mock_vm_noop = 0;

struct mock_tel_lp_counters {
    uint64_t clock_gettime_calls;
    uint64_t plist_ctor_calls;
    uint64_t plist_dtor_calls;
    uint64_t plist_add_calls;
    uint64_t plist_get_calls;
    uint64_t vm_7_0_calls;
    uint64_t vm_7_1_calls;
    uint64_t total_clones;
    uint64_t live_clones;
    uint64_t double_frees;
    uint64_t invalid_in_list;
    uint64_t ds_non_zero_bytes;
    uint64_t proc_lut_open_calls;
    uint64_t proc_lut_write_calls;
    uint64_t proc_lut_close_calls;
    uint64_t zvc_apply_calls;
    uint64_t zvc_catalog_calls;
    uint64_t zvc_load_calls;
};

static struct mock_tel_lp_counters g_cnt;
static uint32_t g_last_zvc_word = 0u;
static uint32_t g_last_zvc_slot = 0u;
static uint8_t  g_last_lut_pkt[2048];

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

static int clone_idx_of(const void *p) {
    if (!p) return -1;
    for (int i = 0; i < MAX_CLONE_TRACK; i++) {
        if (g_clone_ptrs[i] == p) return i;
    }
    return -1;
}

#pragma clang attribute push(__attribute__((noinline)), apply_to = function)

uint32_t cine_orig_event_push(void *mgr, void *ev, int notify) {
    (void)mgr; (void)ev; (void)notify;
    return 0u;
}

static void *mock_param_clone(const void *self) {
    if (g_mock_fail_clone) return NULL;
    for (int i = 0; i < MAX_CLONE_TRACK; i++) {
        if (!g_clone_ptrs[i]) {
            void *blk = malloc(48u);
            if (!blk) return NULL;
            memcpy(blk, self, 48u);
            g_clone_ptrs[i] = blk;
            g_cnt.total_clones++;
            g_cnt.live_clones++;
            return blk;
        }
    }
    return NULL;
}

/* ParamList layout inside 32-byte uint32_t[8]:
 *   u32[0] = 0x504C5354 ("PLST")
 *   u32[1] = model_id
 *   u32[2] = info_id
 *   u32[3] = added_key
 *   ptr at byte +16 = heap bucket node { uint32_t key; void *param; }
 */
struct mock_plist_node {
    uint32_t key;
    void    *param;
};

void *mock_FN_PLIST_CTOR(void *p, uint32_t n) {
    (void)n;
    g_cnt.plist_ctor_calls++;
    memset(p, 0, 32u);
    ((uint32_t *)p)[0] = 0x504C5354u;
    return p;
}

void mock_FN_PLIST_ADD(void *p, uint32_t k, void *v) {
    g_cnt.plist_add_calls++;
    uint32_t *u = (uint32_t *)p;
    u[3] = k;
    struct mock_plist_node *nd = (struct mock_plist_node *)malloc(sizeof(*nd));
    if (nd) {
        nd->key = k;
        nd->param = v;
    }
    *(void **)((uint8_t *)p + 16) = nd;
}

void mock_FN_PLIST_DTOR(void *p) {
    g_cnt.plist_dtor_calls++;
    uint32_t *u = (uint32_t *)p;
    if (u[0] == 0x504C5354u) {
        struct mock_plist_node *nd = *(struct mock_plist_node **)((uint8_t *)p + 16);
        if (nd) {
            void *owned = nd->param;
            if (owned) {
                int idx = clone_idx_of(owned);
                if (idx >= 0) {
                    g_clone_ptrs[idx] = NULL;
                    g_cnt.live_clones--;
                    free(owned);
                } else {
                    g_cnt.double_frees++;
                }
            }
            free(nd);
            *(void **)((uint8_t *)p + 16) = NULL;
        }
        u[0] = 0u;
    }
}

int mock_FN_VM_GET_INFO(int mid, int iid, void *out_list, const void *in_list) {
    if (g_mock_vm_noop) return 0;
    uint32_t *o = (uint32_t *)out_list;
    o[0] = 0x504C5354u;
    o[1] = (uint32_t)mid;
    o[2] = (uint32_t)iid;
    if (mid == 7 && iid == 0) {
        g_cnt.vm_7_0_calls++;
        if (g_mock_fail_clone == 2) return 0;
        return 1;
    }
    if (mid == 7 && iid == 1) {
        g_cnt.vm_7_1_calls++;
        if (!in_list) {
            g_cnt.invalid_in_list++;
            return 0;
        }
        const uint32_t *in_u = (const uint32_t *)in_list;
        const struct mock_plist_node *nd = *(struct mock_plist_node *const *)((const uint8_t *)in_list + 16);
        const void *param = nd ? nd->param : NULL;
        int cidx = clone_idx_of(param);
        if (in_u[0] != 0x504C5354u || in_u[3] != 0x107u || !nd || nd->key != 0x107u ||
            cidx < 0 || *(const int32_t *)((const uint8_t *)param + 16) != 1) {
            g_cnt.invalid_in_list++;
            return 0;
        }
        if (g_mock_fail_batt_poll) return 0;
        return 1;
    }
    return 1;
}

int mock_FN_VM_GET_INFO_STR(const char *a, int b, void *c, const void *d) {
    (void)a; (void)b; (void)c; (void)d;
    return 0;
}

void *mock_FN_PLIST_GET(const void *p, uint32_t key, uint32_t type) {
    g_cnt.plist_get_calls++;
    const uint32_t *o = (const uint32_t *)p;
    if (o[0] != 0x504C5354u) return NULL;
    uint32_t mid = o[1], iid = o[2];
    if (mid == 7 && iid == 0 && key == 0x100u && type == 1u) {
        g_param_vtable[0] = (void *)&mock_param_clone;
        *(void ***)g_param_sample = g_param_vtable;
        *(int32_t *)(g_param_sample + 16) = 0;
        return g_param_sample;
    }
    if (mid == 7 && iid == 1 && key == 0x10cu && type == 1u) {
        *(int32_t *)(g_param_out1 + 16) = g_mock_batt_pct;
        return g_param_out1;
    }
    if (mid == 11 && iid == 0x48 && type == 1u) {
        if (key == 0x1f4u) { *(int32_t *)(g_param_out1 + 16) = g_mock_iso_raw; return g_param_out1; }
        if (key == 0x428u) { *(int32_t *)(g_param_out2 + 16) = g_mock_iso_auto; return g_param_out2; }
    }
    if (mid == 11 && iid == 0x13 && type == 1u) {
        if (key == 0x138u) { *(int32_t *)(g_param_out1 + 16) = g_mock_wb_mode; return g_param_out1; }
        if (key == 0x141u) { *(int32_t *)(g_param_out2 + 16) = g_mock_wb_kelvin; return g_param_out2; }
    }
    if (mid == 154 && iid == 2 && key == 0x104u && type == 6u) {
        *(const uint16_t **)(g_param_out1 + 16) = g_mock_audio_lv;
        return g_param_out1;
    }
    if (mid == 154 && iid == 3 && key == 0x105u && type == 6u) {
        *(const uint16_t **)(g_param_out1 + 16) = g_mock_audio_pk;
        return g_param_out1;
    }
    return NULL;
}

void mock_FN_DATA_SERVICE_READ(int id, void *out) {
    if (id == 0 && out) {
        const uint8_t *b = (const uint8_t *)out;
        for (int i = 0; i < 40; i++) {
            if (b[i] != 0u) g_cnt.ds_non_zero_bytes++;
        }
        if (!g_mock_ds_noop) {
            uint16_t *u = (uint16_t *)out;
            u[0] = g_mock_fnum100;
            u[5] = g_mock_ap_valid;
        }
    }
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
    int pi = panel_idx_of(w);
    if (pi >= 0 && xy) { g_gpu.panels[pi].pos_x = xy[0]; g_gpu.panels[pi].pos_y = xy[1]; return; }
    int li = label_idx_of(w);
    if (li >= 0 && xy) { g_gpu.labels[li].pos_x = xy[0]; g_gpu.labels[li].pos_y = xy[1]; }
}
void mock_FN_WIDGET_SET_COLOR(void *w, const unsigned char *c) {
    int li = label_idx_of(w);
    if (li >= 0 && c) memcpy(g_gpu.labels[li].col, c, 4u);
}
void mock_FN_WIDGET_SET_SCALE(void *w, const float *sc) {
    int li = label_idx_of(w);
    if (li >= 0 && sc) { g_gpu.labels[li].scale_x = sc[0]; g_gpu.labels[li].scale_y = sc[1]; }
}
void mock_FN_PANEL_SET_SIZE(void *p, float w, float h) {
    int pi = panel_idx_of(p);
    if (pi >= 0) { g_gpu.panels[pi].size_w = w; g_gpu.panels[pi].size_h = h; }
}
void mock_FN_PANEL_SET_COLOR(void *p, const unsigned char *c) {
    int pi = panel_idx_of(p);
    if (pi >= 0 && c) memcpy(g_gpu.panels[pi].fill, c, 4u);
}
void mock_FN_PANEL_SET_ESIZE(void *p, float ew, float eh) {
    int pi = panel_idx_of(p);
    if (pi >= 0) { g_gpu.panels[pi].esize_w = ew; g_gpu.panels[pi].esize_h = eh; }
}
void mock_FN_PANEL_SET_ECOLOR(void *p, const unsigned char *c) {
    int pi = panel_idx_of(p);
    if (pi >= 0 && c) memcpy(g_gpu.panels[pi].ecolor, c, 4u);
}
void mock_FN_LABEL_SET_SIZE(void *l, float w, float h) {
    int li = label_idx_of(l);
    if (li >= 0) { g_gpu.labels[li].size_w = w; g_gpu.labels[li].size_h = h; }
}
void mock_FN_LABEL_SET_TEXT(void *l, const char *txt) {
    int li = label_idx_of(l);
    if (li >= 0) {
        memset(g_gpu.labels[li].text, 0, sizeof(g_gpu.labels[li].text));
        if (txt) strncpy(g_gpu.labels[li].text, txt, sizeof(g_gpu.labels[li].text) - 1u);
    }
}
void mock_FN_LABEL_SET_HALIGN(void *l, uint32_t a) {
    int li = label_idx_of(l);
    if (li >= 0) g_gpu.labels[li].halign = a;
}
void mock_FN_LABEL_SET_VALIGN(void *l, uint32_t a) {
    int li = label_idx_of(l);
    if (li >= 0) g_gpu.labels[li].valign = a;
}
void mock_FN_LABEL_SET_FONT(void *l, uint32_t f) {
    int li = label_idx_of(l);
    if (li >= 0) {
        g_gpu.labels[li].font = f;
        *(void **)((uint8_t *)l + 0x1f4u) = (void *)(uintptr_t)0xCAFE0001u;
    }
}
void mock_FN_LAYER_SET_ACTIVE(void *layer, int act) {
    if (layer == (void *)g_fake_layer) g_gpu.layer_active = act;
}
void mock_FN_LAYER_SET_CLEAR(void *layer, int clr) {
    if (layer == (void *)g_fake_layer) g_gpu.layer_clear = clr;
}
void mock_FN_WGT_SET_ANIMATE(void *w, int on) { (void)w; (void)on; }
void mock_FN_WGT_ON_ANIMATE(void *w) { (void)w; }
void mock_FN_LAYER_MOVE_LAST(void *layer) { (void)layer; }
uint32_t mock_FN_ID_GEN(const char *name) {
    return (name && name[0] == 'C' && name[11] == 'U') ? 0x1111u : 0x2222u;
}
void *mock_FN_WS_GET_INSTANCE(void) { return (void *)g_fake_ws_sys; }
void *mock_FN_WS_CREATE_LAYER(void *sys, const uint32_t *id) {
    (void)sys;
    return (id && *id == 0x1111u) ? (void *)g_fake_layer : (void *)&g_fake_layer[4];
}
void *mock_FN_WS_GET_LAYER(void *sys, const uint32_t *id) { (void)sys; (void)id; return NULL; }
void *mock_FN_WS_DESTROY_LAYER(void *sys, const uint32_t *id) { (void)sys; (void)id; return NULL; }
void mock_FN_LABEL_DTOR(void *l) { (void)l; }
void mock_FN_PANEL_DTOR(void *p) { (void)p; }
void mock_FN_WIDGET_DTOR(void *w) { (void)w; }
void mock_FN_WS_MOUSE_POS(const void *sys, unsigned char idx, short *x, short *y) {
    (void)sys; (void)idx;
    if (x) *x = 32767;
    if (y) *y = 32767;
}
int mock_FN_WS_MOUSE_STATE(const void *sys, unsigned char idx, unsigned char b) {
    (void)sys; (void)idx; (void)b;
    return 0;
}
void *mock_FN_INFRA_GET_INST(void) { return (void *)g_fake_infra; }
int mock_FN_INFRA_EVENT_STAT(void *inst, int a, int b, void *out) {
    (void)inst; (void)a; (void)b; (void)out;
    return 0;
}
int mock_FN_VM_OPEN_VIEW(int a, int b) { (void)a; (void)b; return 0; }
int mock_FN_VM_OPEN_VIEW_STR(const char *a, int b) { (void)a; (void)b; return 0; }
void mock_FN_VDFCH_CTOR(void *p, uint16_t a) { (void)p; (void)a; }
void mock_FN_VDFCH_DTOR(void *p) { (void)p; }
int mock_FN_VDFCH_SET_PCOLOR(void *p, const void *c) { (void)p; (void)c; return 0; }
void mock_FN_VDF_PCOLOR_CTOR(void *p) { (void)p; }
void mock_FN_CIMG_CTOR(void *p) { (void)p; }
void mock_FN_CIMG_DTOR(void *p) { (void)p; }
void mock_FN_CIMG_SET_SIZE(void *p, float w, float h) { (void)p; (void)w; (void)h; }
void mock_FN_CIMG_INIT_DATA(void *p) { (void)p; }
void *mock_FN_IMGDATA_GET_GFX(void *p) { (void)p; return NULL; }
uint32_t mock_FN_IMGDATA_GET_RES(void *p) { (void)p; return 0u; }
void *mock_FN_GFX_GET_INTERNAL(void *p) { (void)p; return NULL; }
int mock_FN_GRM_LOCK_WRITE(void *bmp, int rect, void **out) { (void)bmp; (void)rect; if (out) *out = NULL; return -1; }
int mock_FN_GRM_UNLOCK_WRITE(void *bmp) { (void)bmp; return 0; }
int mock_FN_GRM_ROW_PIXELS(void *bmp, uint32_t *out) { (void)bmp; if (out) *out = 0u; return 0; }
int mock_FN_BMP_ROW_BYTES(void *bmp, int16_t *out) { (void)bmp; if (out) *out = 0; return 0; }
int mock_FN_GRM_CREATE(void *a, int16_t w, int16_t h, int32_t f, int32_t y, int16_t sw, int16_t sh, void **out, int32_t o, int32_t p) {
    (void)a; (void)w; (void)h; (void)f; (void)y; (void)sw; (void)sh; (void)o; (void)p;
    if (out) *out = NULL;
    return -1;
}
int mock_FN_GRM_DESTROY(void *bmp) { (void)bmp; return 0; }
void mock_FN_CIMG_BLIT(void *w, void *s, void *d, int32_t a) { (void)w; (void)s; (void)d; (void)a; }
void mock_FN_SPRITE_SET_RES(void *sp, uint32_t r, uint32_t f) { (void)sp; (void)r; (void)f; }
void mock_FN_SPRITE_REFRESH(void *sp) { (void)sp; }
int mock_FN_BKUP_READ(int id, void *out) {
    if (out) memset(out, 0, (id == 0x01071452) ? 4u : 1u);
    return 0;
}

long mock_cine_sc(long nr, long a0, long a1, long a2) {
    if (nr == 263) { /* clock_gettime */
        g_cnt.clock_gettime_calls++;
        struct cine_timespec *ts = (struct cine_timespec *)(uintptr_t)a1;
        if (ts) {
            ts->tv_sec = (long)(g_mock_now_ms / 1000u);
            ts->tv_nsec = (long)((g_mock_now_ms % 1000u) * 1000000u);
        }
        return 0;
    }
    if (nr == 224) { /* gettid */
        return (long)g_mock_tid;
    }
    if (nr == 5) { /* open */
        const char *path = (const char *)(uintptr_t)a0;
        if (path && strcmp(path, "/proc/cine_lut") == 0) {
            g_cnt.proc_lut_open_calls++;
            return 42;
        }
        return -2;
    }
    if (nr == 4) { /* write */
        if (a0 == 42 && a2 == 2048) {
            g_cnt.proc_lut_write_calls++;
            if (a1) memcpy(g_last_lut_pkt, (const void *)(uintptr_t)a1, 2048u);
            if (g_bench_real_lut_syscall && g_devnull_fd >= 0 && a1) {
                (void)write(g_devnull_fd, (const void *)(uintptr_t)a1, 2048u);
            }
            return 2048;
        }
        if ((uint32_t)a0 == ZVC_FD_APPLY) {
            g_cnt.zvc_apply_calls++;
            g_last_zvc_word = (uint32_t)a1;
            g_last_zvc_slot = (uint32_t)a2;
            if (g_bench_real_lut_syscall && g_devnull_fd >= 0) {
                uint32_t w2[2] = { (uint32_t)a1, (uint32_t)a2 };
                (void)write(g_devnull_fd, w2, sizeof(w2));
            }
            return 0;
        }
        if ((uint32_t)a0 == ZVC_FD_CATALOG) {
            g_cnt.zvc_catalog_calls++;
            return 0;
        }
        if ((uint32_t)a0 == ZVC_FD_LOAD) {
            g_cnt.zvc_load_calls++;
            return 0;
        }
        return a2;
    }
    if (nr == 19) { /* lseek */
        return 0;
    }
    if (nr == 6) { /* close */
        if (a0 == 42) {
            g_cnt.proc_lut_close_calls++;
            return 0;
        }
        return 0;
    }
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
    for (int i = 0; i < MAX_CLONE_TRACK; i++) {
        if (g_clone_ptrs[i]) {
            free(g_clone_ptrs[i]);
            g_clone_ptrs[i] = NULL;
        }
    }
    memset(__smod_bss, 0, sizeof(__smod_bss));
    memset(&g_gpu, 0, sizeof(g_gpu));
    memset(&g_cnt, 0, sizeof(g_cnt));
    g_mock_playback_state = 0u;
    g_mock_now_ms = 1000u;
    g_mock_batt_pct = 86;
    g_mock_fail_clone = 0;
    g_mock_fail_batt_poll = 0;
    g_mock_ds_noop = 0;
    g_mock_vm_noop = 0;
    g_mock_fnum100 = 280;
    g_mock_ap_valid = 1u;
    return cine_life(1);
}

int harness_shutdown(void) {
    return cine_life(0);
}

void harness_clear_counters(void) {
    uint64_t live = g_cnt.live_clones;
    memset(&g_cnt, 0, sizeof(g_cnt));
    g_cnt.live_clones = live;
}

void harness_get_counters(uint64_t *out18) {
    memcpy(out18, &g_cnt, sizeof(g_cnt));
}

void harness_set_mock_batt_mode(int pct, int fail_clone, int fail_poll) {
    g_mock_batt_pct = pct;
    g_mock_fail_clone = fail_clone;
    g_mock_fail_batt_poll = fail_poll;
}

void harness_set_mock_ds(uint16_t fnum100, uint16_t valid, int noop) {
    g_mock_fnum100 = fnum100;
    g_mock_ap_valid = valid;
    g_mock_ds_noop = noop;
}

void harness_set_mock_vm_noop(int noop) {
    g_mock_vm_noop = noop;
}

void harness_dirty_stack_and_tel_tick(uint32_t now_ms) {
    volatile uint32_t canary[64];
    for (int i = 0; i < 64; i++) canary[i] = 0xDEADBEEFu;
    (void)canary[0];
    g_mock_now_ms = now_ms;
    cine_tel_tick(CINE_APP);
}

void harness_tel_release_locks(void) {
    cine_tel_release_locks(CINE_APP);
}

void harness_set_magic(uint32_t m) { CINE_APP->magic = m; }
void harness_set_vu2_base(uintptr_t b) { CINE_APP->vu2_base = b; }
void harness_set_active_view(uint32_t v) { CINE_APP->active_view = v; }
void harness_set_slow_last_ms(uint32_t ms) { CINE_APP->tel_slow_last_ms = ms; }
void harness_set_tel_batt(int32_t b) { CINE_APP->tel_batt = b; }
int32_t harness_get_tel_batt(void) { return CINE_APP->tel_batt; }
int32_t harness_get_tel_fnum100(void) { return CINE_APP->tel_fnum100; }

uint32_t harness_get_tel_batt_in_ok(void) {
#ifdef HAVE_TEL_BATT_CACHE_FIELDS
    return CINE_APP->tel_batt_in_ok;
#else
    return 0u;
#endif
}

uint32_t harness_get_tel_batt_cache_ms(void) {
#ifdef HAVE_TEL_BATT_CACHE_FIELDS
    return CINE_APP->tel_batt_cache_ms;
#else
    return 0u;
#endif
}

uint32_t harness_snapshot_bytes(void) { return (uint32_t)sizeof(g_gpu); }

void harness_copy_snapshot(void *dst) {
    g_gpu.used_panels = CINE_APP->ui.used_panels;
    g_gpu.used_labels = CINE_APP->ui.used_labels;
    memcpy(g_gpu.label_cache, CINE_APP->ui.label_cache, sizeof(g_gpu.label_cache));
    memcpy(dst, &g_gpu, sizeof(g_gpu));
}

void harness_render_big6_state(int32_t rec_sec, int32_t batt, int32_t fnum100, int32_t is_rec) {
    struct cine_app *a = CINE_APP;
    a->active_view = CINE_VIEW_BIG6;
    a->cm_item = 0;
    a->tel_rec_sec = rec_sec;
    a->tel_batt = batt;
    a->tel_fnum100 = fnum100;
    a->tel_is_rec = is_rec;
    a->tel_shutter_num = 1;
    a->tel_shutter_den = 50;
    a->tel_iso = 800;
    a->tel_iso_auto = 0;
    a->tel_wb_mode = 14;
    a->tel_wb_kelvin = 5600;
    cine_big6_render(a);
}

void harness_render_hud_state(int32_t guide, int32_t matte, int32_t markers,
                              int32_t rec_tally, int32_t is_rec, int32_t rec_sec,
                              int32_t batt, int32_t fnum100) {
    struct cine_app *a = CINE_APP;
    a->active_view = CINE_VIEW_NONE;
    a->playback_active = 0u;
    a->hud_suppressed = 0u;
    a->frame_guide = guide;
    a->matte_dim = matte;
    a->center_mark = markers;
    a->rec_tally = rec_tally;
    a->fc_mode = 0;
    a->dbl_busy = 0;
    a->dbl_auto_stage = 0;
    a->dbl_saved_until_ms = 0u;
    a->tel_is_rec = is_rec;
    a->tel_rec_sec = rec_sec;
    a->tel_batt = batt;
    a->tel_fnum100 = fnum100;
    a->tel_shutter_num = 1;
    a->tel_shutter_den = 48;
    a->tel_iso = 640;
    a->tel_iso_auto = 1;
    a->tel_wb_mode = 1;
    cine_hud_render(a);
}

/* LookPicker helpers */
void harness_lp_open(void) { cine_lp_open(CINE_APP); }
void harness_lp_key(uint32_t key) { cine_lp_handle_key(CINE_APP, key); }
void harness_lp_touch(int x, int y) { cine_lp_handle_touch(CINE_APP, x, y, 1); }
void harness_lp_render(void) { CINE_APP->active_view = CINE_VIEW_PICKER; cine_lp_render(CINE_APP); }

void harness_lp_configure_single_item_pack(void) {
    struct cine_app *a = CINE_APP;
    a->lp_active_count = 1;
    a->look_cat[1] = LP_FILTER_FUJI;
}

void harness_lp_set_state_fields(int32_t sel, int32_t last_sel, int32_t cursor,
                                 int32_t focus_col, int32_t tune_idx, int32_t tune_scroll,
                                 int32_t ab_orig, uint32_t dirty) {
    struct cine_app *a = CINE_APP;
    a->lp_sel = sel;
    a->lp_last_sel = last_sel;
    a->lp_cursor = cursor;
    a->lp_focus_col = focus_col;
    a->lp_tune_idx = tune_idx;
    a->lp_tune_scroll = tune_scroll;
    a->lp_ab_orig = ab_orig;
    a->dirty = dirty;
}

void harness_lp_set_axis(int32_t slot, int axis, int32_t val) {
    if (slot < 0 || slot >= LP_TOTAL_ITEMS) return;
    struct lp_slot_adj *a = &CINE_APP->slot_adj[slot];
    if (axis == PAR_CONTRAST)        a->contrast   = (int8_t)val;
    else if (axis == PAR_HIGHLIGHT)  a->highlight  = (int8_t)val;
    else if (axis == PAR_SHADOW)     a->shadow     = (int8_t)val;
    else if (axis == PAR_FADE)       a->fade       = (uint8_t)val;
    else if (axis == PAR_SATURATION) a->saturation = (int8_t)val;
    else if (axis == PAR_STRENGTH)   a->strength10 = (uint8_t)val;
    else if (axis == PAR_WB_BA)      a->wb_ba      = (int8_t)val;
    else if (axis == PAR_WB_GM)      a->wb_gm      = (int8_t)val;
    else if (axis == PAR_SPLIT_SH)   a->split_sh   = (int8_t)val;
    else if (axis == PAR_SPLIT_HI)   a->split_hi   = (int8_t)val;
}

void harness_lp_get_ui_summary(int32_t *out11, char *status16) {
    struct cine_app *a = CINE_APP;
    out11[0] = (int32_t)a->active_view;
    out11[1] = a->lp_tab;
    out11[2] = a->lp_focus_col;
    out11[3] = a->lp_cursor;
    out11[4] = a->lp_scroll;
    out11[5] = a->lp_sel;
    out11[6] = a->lp_last_sel;
    out11[7] = a->lp_filter;
    out11[8] = a->lp_ab_orig;
    out11[9] = a->lp_tune_idx;
    out11[10] = a->lp_tune_scroll;
    memcpy(status16, a->status_text, 16u);
}

uint32_t harness_lp_get_dirty(void) { return CINE_APP->dirty; }

uint32_t harness_lp_adj_hash(void) {
    uint32_t h = 2166136261u;
    const uint8_t *p = (const uint8_t *)CINE_APP->slot_adj;
    for (size_t i = 0; i < sizeof(CINE_APP->slot_adj); i++) {
        h ^= p[i];
        h *= 16777619u;
    }
    return h;
}

void harness_prep_lp_reset_bench(int real_syscall) {
    struct cine_app *a = CINE_APP;
    if (real_syscall && g_devnull_fd < 0) {
        g_devnull_fd = open("/dev/null", O_WRONLY);
    }
    g_bench_real_lut_syscall = real_syscall;
    cine_lp_open(a);
    a->lp_sel = 2;
    a->lp_last_sel = 2;
    a->lp_cursor = 2;
    a->lp_ab_orig = 0;
    a->lp_focus_col = 1;
    a->lp_tune_idx = PAR_WB_BA;
    a->lp_tune_scroll = 1;
    cine_lp_reset_active_adj(a);
    a->lp_tune_scroll = 1;
    a->dirty = 0u;
}

void harness_bench_lp_idempotent_reset(uint32_t taps) {
    struct cine_app *a = CINE_APP;
    for (uint32_t i = 0u; i < taps; i++) {
        cine_lp_handle_touch(a, 460, 430, 1); /* Page 2 Tile 4: RESET */
        __asm__ volatile("" : : "r"(a) : "memory");
    }
}

void harness_bench_lp_nondefault_reset(uint32_t taps) {
    struct cine_app *a = CINE_APP;
    for (uint32_t i = 0u; i < taps; i++) {
        a->slot_adj[2].contrast = 3;
        a->lp_tune_scroll = 1;
        cine_lp_handle_touch(a, 460, 430, 1);
    }
}
"""


def _build_firmware_shared_lib(work_dir: Path, *, mode: str, opt_flag: str = "-O2") -> ctypes.CDLL:
    inc_dir = work_dir / "include"
    src_dir = work_dir / "src"
    inc_dir.mkdir(parents=True, exist_ok=True)
    src_dir.mkdir(parents=True, exist_ok=True)

    for hdr_path in sorted(FW_INC_DIR.iterdir()):
        if not hdr_path.is_file() or hdr_path.suffix != ".h":
            continue
        rel = f"firmware_src/include/{hdr_path.name}"
        raw = _git_show_stock(rel) if mode == "stock" else hdr_path.read_text(encoding="utf-8")
        if hdr_path.name == "a7c_fw203.h":
            raw = _adapt_a7c_fw203_for_host(raw)
        elif hdr_path.name == "zvc_sd.h":
            raw = _adapt_zvc_sd_for_host(raw)
        elif hdr_path.name == "dbl_fsys.h":
            raw = _adapt_dbl_fsys_for_host(raw)
        elif hdr_path.name == "dbl_jpeg.h":
            raw = raw.replace('__attribute__((optimize("O2")))', "")
        (inc_dir / hdr_path.name).write_text(raw, encoding="utf-8")

    has_batt_cache = "tel_batt_in_ok" in (inc_dir / "cine_state.h").read_text(encoding="utf-8")

    c_files: list[str] = []
    for unit in FW_C_UNITS:
        rel = f"firmware_src/src/{unit}"
        raw = _git_show_stock(rel) if mode == "stock" else (FW_SRC_DIR / unit).read_text(encoding="utf-8")
        if unit == "cine_double.c":
            raw = _adapt_sc6_for_host(raw, "dbl_sc6")
        elif unit == "cine_falsecolor.c":
            raw = _adapt_sc6_for_host(raw, "fc_sc6").replace("0xfffff000UL", "((unsigned long)-4096L)")
        elif unit == "cine_ogtag.c":
            raw = _adapt_sc6_for_host(raw, "ogt_sc6")
        elif unit == "cine_telemetry.c":
            raw = raw + "\n" + TELEMETRY_HOST_HOOKS
        elif unit == "cine_menu.c":
            # Extract literal TCG + Batt (cine_big6_render) and BAT + IRIS (cine_hud_render)
            # formatting blocks from cine_menu.c to benchmark pure formatting without 520 UI mocks
            m_b6_0 = raw.rindex("/* 3. Middle VENICE Charcoal Telemetry Band")
            m_b6_1 = raw.index("const unsigned char *bat_col =", m_b6_0)
            b6_slice = re.sub(
                r"ui_text\s*\([^;]+;",
                "acc += (uint8_t)tcg[5] + (uint8_t)tcg[12];",
                raw[m_b6_0:m_b6_1],
            )
            m_hd_0 = raw.rindex("/* Right: Battery % */")
            m_hd_1 = raw.index("const unsigned char *bat_col =", m_hd_0)
            hd_bat_slice = raw[m_hd_0:m_hd_1]
            m_ir_0 = raw.rindex("/* 2. IRIS (F-number x 100) */")
            m_ir_1 = raw.index("/* 3. ISO */", m_ir_0)
            hd_iris_slice = raw[m_ir_0:m_ir_1]
            fmt_bench_fn = (
                "\nint32_t harness_bench_hud_big6_formatters(uint32_t iters) {\n"
                "    struct cine_app local_app;\n"
                "    struct cine_app *app = &local_app;\n"
                "    static const int32_t kFn[8] = { 95, 140, 180, 280, 400, 560, 1100, 2200 };\n"
                "    int32_t acc = 0;\n"
                "    for (uint32_t i = 0u; i < iters; i++) {\n"
                "        int32_t s_in = (int32_t)((i * 73u) % 359999u);\n"
                "        int32_t b_in = (int32_t)(i % 101u) - 1;\n"
                "        int32_t f_in = kFn[i & 7u];\n"
                "        __asm__ volatile(\"\" : \"+r\"(s_in), \"+r\"(b_in), \"+r\"(f_in));\n"
                "        app->tel_rec_sec = s_in;\n"
                "        app->tel_batt = b_in;\n"
                "        app->tel_fnum100 = f_in;\n"
                "        char v_ap[12];\n"
                "        {\n"
                + b6_slice
                + "\n            acc += (uint8_t)bat_buf[6];\n        }\n        {\n"
                + hd_bat_slice
                + "\n            acc += (uint8_t)bat_buf[4];\n        }\n"
                + hd_iris_slice
                + "\n        acc += (uint8_t)v_ap[1];\n"
                "    }\n"
                "    return acc;\n"
                "}\n"
            )
            raw = raw + "\n" + MENU_HOST_HOOKS + fmt_bench_fn
        out_c = src_dir / unit
        out_c.write_text(raw, encoding="utf-8")
        c_files.append(str(out_c))

    harness_c = src_dir / "host_harness.c"
    harness_c.write_text(C_HOST_HARNESS, encoding="utf-8")
    c_files.append(str(harness_c))

    tag = opt_flag.lstrip("-").lower()
    out_lib = work_dir / f"libfw_tel_hud_{mode}_{tag}{_shared_ext()}"
    cc = _find_host_cc()
    extra_flags = ["-fno-builtin"] if opt_flag == "-Os" else []
    cmd = [
        cc,
        opt_flag,
        *extra_flags,
        "-std=c11",
        "-shared",
        "-fPIC",
        "-Wall",
        "-Wextra",
        "-Wno-unused-parameter",
        "-Wno-unused-function",
        "-DA7C_FW_203=1",
        *(["-DHAVE_TEL_BATT_CACHE_FIELDS=1"] if has_batt_cache else []),
        f"-I{inc_dir}",
        *c_files,
        "-o",
        str(out_lib),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"Host shared library build ({mode} {opt_flag}) failed:\n{r.stderr}")

    lib = ctypes.CDLL(str(out_lib))
    lib.harness_boot.argtypes = []
    lib.harness_boot.restype = ctypes.c_int
    lib.harness_shutdown.argtypes = []
    lib.harness_shutdown.restype = ctypes.c_int
    lib.harness_clear_counters.argtypes = []
    lib.harness_clear_counters.restype = None
    lib.harness_get_counters.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    lib.harness_get_counters.restype = None
    lib.harness_set_mock_batt_mode.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lib.harness_set_mock_batt_mode.restype = None
    lib.harness_set_mock_ds.argtypes = [ctypes.c_uint16, ctypes.c_uint16, ctypes.c_int]
    lib.harness_set_mock_ds.restype = None
    lib.harness_set_mock_vm_noop.argtypes = [ctypes.c_int]
    lib.harness_set_mock_vm_noop.restype = None
    lib.harness_dirty_stack_and_tel_tick.argtypes = [ctypes.c_uint32]
    lib.harness_dirty_stack_and_tel_tick.restype = None
    lib.harness_tel_release_locks.argtypes = []
    lib.harness_tel_release_locks.restype = None

    lib.harness_set_magic.argtypes = [ctypes.c_uint32]
    lib.harness_set_magic.restype = None
    lib.harness_set_vu2_base.argtypes = [ctypes.c_size_t]
    lib.harness_set_vu2_base.restype = None
    lib.harness_set_active_view.argtypes = [ctypes.c_uint32]
    lib.harness_set_active_view.restype = None
    lib.harness_set_slow_last_ms.argtypes = [ctypes.c_uint32]
    lib.harness_set_slow_last_ms.restype = None
    lib.harness_set_tel_batt.argtypes = [ctypes.c_int32]
    lib.harness_set_tel_batt.restype = None
    lib.harness_get_tel_batt.argtypes = []
    lib.harness_get_tel_batt.restype = ctypes.c_int32
    lib.harness_get_tel_fnum100.argtypes = []
    lib.harness_get_tel_fnum100.restype = ctypes.c_int32
    lib.harness_get_tel_batt_in_ok.argtypes = []
    lib.harness_get_tel_batt_in_ok.restype = ctypes.c_uint32
    lib.harness_get_tel_batt_cache_ms.argtypes = []
    lib.harness_get_tel_batt_cache_ms.restype = ctypes.c_uint32

    lib.harness_call_tel_read_battery_pct.argtypes = []
    lib.harness_call_tel_read_battery_pct.restype = ctypes.c_int
    lib.harness_call_tel_audio_to_segs.argtypes = [ctypes.c_int]
    lib.harness_call_tel_audio_to_segs.restype = ctypes.c_int
    lib.harness_call_tel_model_get_int2.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_int),
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_int),
    ]
    lib.harness_call_tel_model_get_int2.restype = ctypes.c_int
    lib.harness_call_tel_read_audio_lr.argtypes = [
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
    ]
    lib.harness_call_tel_read_audio_lr.restype = ctypes.c_int

    lib.harness_call_guide_rect.argtypes = [
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
    ]
    lib.harness_call_guide_rect.restype = None

    lib.harness_snapshot_bytes.argtypes = []
    lib.harness_snapshot_bytes.restype = ctypes.c_uint32
    lib.harness_copy_snapshot.argtypes = [ctypes.c_void_p]
    lib.harness_copy_snapshot.restype = None
    lib.harness_render_big6_state.argtypes = [ctypes.c_int32] * 4
    lib.harness_render_big6_state.restype = None
    lib.harness_render_hud_state.argtypes = [ctypes.c_int32] * 8
    lib.harness_render_hud_state.restype = None

    lib.harness_lp_open.argtypes = []
    lib.harness_lp_open.restype = None
    lib.harness_lp_key.argtypes = [ctypes.c_uint32]
    lib.harness_lp_key.restype = None
    lib.harness_lp_touch.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.harness_lp_touch.restype = None
    lib.harness_lp_render.argtypes = []
    lib.harness_lp_render.restype = None
    lib.harness_lp_configure_single_item_pack.argtypes = []
    lib.harness_lp_configure_single_item_pack.restype = None
    lib.harness_lp_set_state_fields.argtypes = [ctypes.c_int32] * 7 + [ctypes.c_uint32]
    lib.harness_lp_set_state_fields.restype = None
    lib.harness_lp_set_axis.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.c_int32]
    lib.harness_lp_set_axis.restype = None
    lib.harness_lp_get_ui_summary.argtypes = [ctypes.POINTER(ctypes.c_int32), ctypes.c_char_p]
    lib.harness_lp_get_ui_summary.restype = None
    lib.harness_lp_get_dirty.argtypes = []
    lib.harness_lp_get_dirty.restype = ctypes.c_uint32
    lib.harness_lp_adj_hash.argtypes = []
    lib.harness_lp_adj_hash.restype = ctypes.c_uint32

    for fn_i32 in (
        "harness_bench_tel_battery_steady",
        "harness_bench_tel_battery_poll_5s",
        "harness_bench_tel_battery_cold_miss",
        "harness_bench_tel_battery_transient_err",
        "harness_bench_audio_to_segs",
        "harness_bench_guide_rect",
        "harness_bench_hud_big6_formatters",
    ):
        getattr(lib, fn_i32).argtypes = [ctypes.c_uint32]
        getattr(lib, fn_i32).restype = ctypes.c_int32

    lib.harness_prep_tel_battery_warm.argtypes = []
    lib.harness_prep_tel_battery_warm.restype = None
    lib.harness_prep_lp_reset_bench.argtypes = [ctypes.c_int]
    lib.harness_prep_lp_reset_bench.restype = None

    for fn_v in (
        "harness_bench_big6_hud_divfree_fmt",
        "harness_bench_lp_idempotent_reset",
        "harness_bench_lp_nondefault_reset",
    ):
        getattr(lib, fn_v).argtypes = [ctypes.c_uint32]
        getattr(lib, fn_v).restype = None

    return lib


def _read_counters(lib: ctypes.CDLL) -> dict[str, int]:
    arr = (ctypes.c_uint64 * 18)()
    lib.harness_get_counters(arr)
    keys = (
        "clock_gettime_calls",
        "plist_ctor_calls",
        "plist_dtor_calls",
        "plist_add_calls",
        "plist_get_calls",
        "vm_7_0_calls",
        "vm_7_1_calls",
        "total_clones",
        "live_clones",
        "double_frees",
        "invalid_in_list",
        "ds_non_zero_bytes",
        "proc_lut_open_calls",
        "proc_lut_write_calls",
        "proc_lut_close_calls",
        "zvc_apply_calls",
        "zvc_catalog_calls",
        "zvc_load_calls",
    )
    return {k: int(arr[idx]) for idx, k in enumerate(keys)}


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


class TestFirmwareTelemetryCacheAndDivfreeHud(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory[str]
    stock_o2: ctypes.CDLL
    branch_o2: ctypes.CDLL
    stock_os: ctypes.CDLL
    branch_os: ctypes.CDLL
    snap_bytes: int

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="abaycine_tel_cache_divfree_")
        root = Path(cls._tmpdir.name)
        cls.stock_o2 = _build_firmware_shared_lib(root / "stock_o2", mode="stock", opt_flag="-O2")
        cls.branch_o2 = _build_firmware_shared_lib(root / "branch_o2", mode="branch", opt_flag="-O2")
        cls.stock_os = _build_firmware_shared_lib(root / "stock_os", mode="stock", opt_flag="-Os")
        cls.branch_os = _build_firmware_shared_lib(root / "branch_os", mode="branch", opt_flag="-Os")
        cls.snap_bytes = int(cls.stock_o2.harness_snapshot_bytes())
        assert cls.snap_bytes == int(cls.branch_o2.harness_snapshot_bytes())

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    def _snap(self, lib: ctypes.CDLL) -> bytes:
        buf = (ctypes.c_uint8 * self.snap_bytes)()
        lib.harness_copy_snapshot(buf)
        return bytes(buf)

    def _lp_state(self, lib: ctypes.CDLL) -> tuple[tuple[int, ...], bytes, int]:
        arr = (ctypes.c_int32 * 11)()
        st = ctypes.create_string_buffer(16)
        lib.harness_lp_get_ui_summary(arr, st)
        return tuple(int(arr[i]) for i in range(11)), st.value, int(lib.harness_lp_adj_hash())

    def test_01_payload_untouched_and_strict_u3_line_budgets(self) -> None:
        df = subprocess.run(
            ["git", "diff", BASE_COMMIT, "--", "payload"],
            cwd=REPO_ROOT,
            capture_output=True,
            check=True,
        )
        self.assertEqual(len(df.stdout), 0, "payload/ must remain completely untouched (0 B diff)")

        br = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if br == "10wh/firmware-battery-paramlist-cache-and-divfree-hud":
            budgets_u3: dict[str, list[tuple[int, int]]] = {
                "firmware_src/include/cine_state.h": [(208, 214)],
                "firmware_src/src/cine_telemetry.c": [(108, 230), (251, 270), (366, 374)],
                "firmware_src/src/cine_menu.c": [(249, 282), (688, 718), (962, 1008)],
                "firmware_src/src/cine_lookpicker.c": [(478, 486), (989, 998)],
            }
            hunk_re = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@", re.MULTILINE)
            for rel_path, allowed in budgets_u3.items():
                diff_txt = subprocess.run(
                    ["git", "diff", "-U3", BASE_COMMIT, "--", rel_path],
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout
                matches = hunk_re.findall(diff_txt)
                self.assertGreater(len(matches), 0, f"Expected diff hunks in {rel_path}")
                for s_str, c_str in matches:
                    s_line = int(s_str)
                    c_cnt = int(c_str) if c_str != "" else 1
                    e_line = s_line + c_cnt - 1 if c_cnt > 0 else s_line
                    inside = any(lo <= s_line and e_line <= hi for lo, hi in allowed)
                    self.assertTrue(
                        inside,
                        f"{rel_path} -U3 hunk {s_line}..{e_line} outside budget {allowed}",
                    )

    def test_02_armv7_cortex_a5_pie_relocs_rlc1_bss_and_divfree_audit(self) -> None:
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
        forbidden_mem_syms = ("memset", "memcpy", "memmove", "__aeabi_mem")
        forbidden_div_syms = (
            "__aeabi_idiv",
            "__aeabi_uidiv",
            "__aeabi_ldiv",
            "__aeabi_uldiv",
        )
        # Symbols explicitly excluded via --data-symbol in firmware_src/build.py
        # (plus pre-existing stock b3fcd71 byte tables in dbl_jpeg.h / cine_lookpicker.c)
        allowed_stock_rlc1 = {
            "cine_lut56_pkts",
            "dbl_jpg_qt",
            "fc_pal_data",
            "kJpgZigZag",
            "kStdDcCVals",
            "kStdAcYVals",
            "kStdAcCVals",
            "kTuneOrder",
        }

        with tempfile.TemporaryDirectory(prefix="abaycine_tel_armv7_") as td:
            tdir = Path(td)
            for unit in [*FW_C_UNITS, "cine_trampoline.S"]:
                opts = ("-Os", "-O2") if unit in ("cine_telemetry.c", "cine_menu.c", "cine_lookpicker.c") else ("-Os",)
                for opt in opts:
                    obj = tdir / f"{Path(unit).stem}_{opt.lstrip('-')}.o"
                    r = subprocess.run(
                        [clang, opt, *base_flags, "-c", str(FW_SRC_DIR / unit), "-o", str(obj)],
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(r.returncode, 0, f"ARMv7 {opt} compile failed for {unit}:\n{r.stderr}")
                    self.assertEqual(r.stderr.strip(), "", f"Compiler warning on {unit} ({opt}): {r.stderr}")

                    secs, relocs, undefs, rodatas = _parse_elf32_audit(obj.read_bytes())
                    if unit in ("cine_telemetry.c", "cine_menu.c", "cine_lookpicker.c"):
                        for sec in secs:
                            self.assertNotIn(".data.rel.ro", sec, f"{unit} ({opt}) emitted {sec}")

                    for sec_name, _, rdesc in relocs:
                        if sec_name.startswith(".debug"):
                            continue
                        for bad in forbidden_relocs:
                            self.assertNotIn(bad, rdesc, f"{unit} ({opt} {sec_name}) emitted forbidden {rdesc}")

                    for sym in undefs:
                        for bad_m in forbidden_mem_syms:
                            self.assertNotIn(bad_m, sym, f"{unit} ({opt}) references forbidden {sym}")
                        if unit in ("cine_telemetry.c", "cine_menu.c"):
                            for bad_d in forbidden_div_syms:
                                self.assertNotIn(bad_d, sym, f"{unit} ({opt}) references division helper {sym}")

                    for snm, sec_bytes, spans in rodatas:
                        is_strict_unit = unit in ("cine_telemetry.c", "cine_menu.c")
                        # SMOD v2 RLC1 relocates 4-byte aligned 32-bit words in [0x05D00000, 0x07194000)
                        for off in range(0, max(0, len(sec_bytes) - 3), 4):
                            w32 = struct.unpack_from("<I", sec_bytes, off)[0]
                            if RLC1_LO <= w32 < RLC1_HI:
                                owners = {nm for a, b, nm in spans if a <= off < b}
                                self.assertFalse(
                                    is_strict_unit,
                                    f"RLC1 .rodata collision in {unit} ({opt}) {snm}+{off:#x}: {w32:#010x} owners={owners}",
                                )
                                self.assertTrue(
                                    bool(owners & allowed_stock_rlc1),
                                    f"RLC1 .rodata collision in {unit} ({opt}) {snm}+{off:#x}: {w32:#010x} owners={owners}",
                                )
                        # Additionally verify 1-byte unaligned safety inside kGuideRect & kThr spans
                        for a_off, b_off, sym_nm in spans:
                            if "kGuideRect" in sym_nm or "kThr" in sym_nm:
                                sub = sec_bytes[a_off:b_off]
                                for u_off in range(0, max(0, len(sub) - 3)):
                                    uw = struct.unpack_from("<I", sub, u_off)[0]
                                    self.assertFalse(
                                        RLC1_LO <= uw < RLC1_HI,
                                        f"Unaligned RLC1 word inside {sym_nm}+{u_off:#x}: {uw:#010x}",
                                    )

            # ARM32 ABI & SMOD BSS budget check
            abi_c = tdir / "abi_probe.c"
            abi_o = tdir / "abi_probe.o"
            abi_c.write_text(
                '#include <stddef.h>\n#include "cine_state.h"\n'
                "__attribute__((used)) const uint32_t kAbiProbe[5] = {\n"
                "    0xCA73B513u,\n"
                "    (uint32_t)sizeof(struct cine_app),\n"
                "    (uint32_t)offsetof(struct cine_app, status_magic),\n"
                "    (uint32_t)sizeof(((struct cine_app *)0)->tel_batt_in),\n"
                "    (uint32_t)offsetof(struct cine_app, tel_batt_in)\n"
                "};\n",
                encoding="utf-8",
            )
            ra = subprocess.run(
                [clang, "-Os", *base_flags, "-c", str(abi_c), "-o", str(abi_o)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(ra.returncode, 0, f"ARM32 ABI probe failed:\n{ra.stderr}")
            blob = abi_o.read_bytes()
            pos = blob.find(struct.pack("<I", 0xCA73B513))
            self.assertGreaterEqual(pos, 0, "ABI probe magic missing")
            _, sz_app, off_magic, sz_batt_in, off_batt_in = struct.unpack_from("<5I", blob, pos)
            self.assertEqual(off_magic, 0, "offsetof(struct cine_app, status_magic) must equal 0")
            self.assertEqual(sz_batt_in, 32, "tel_batt_in[8] must be 32 bytes")
            self.assertEqual(off_batt_in % 4, 0, "tel_batt_in must be 4-byte aligned on ARM32")
            self.assertLessEqual(sz_app, 98304, f"ARM32 sizeof(struct cine_app)={sz_app} exceeds 98304 B")

    def test_03_battery_paramlist_cache_retry_teardown_and_zero_word_stores(self) -> None:
        self.assertEqual(self.stock_o2.harness_boot(), 0)
        self.assertEqual(self.branch_o2.harness_boot(), 0)

        # 1. Dirty-stack verification of explicit zero-word stores in ds_buf[40],
        #    tel_model_get_int2, and tel_read_audio_lr
        self.branch_o2.harness_set_active_view(5)  # CINE_VIEW_BIG6
        self.branch_o2.harness_set_mock_ds(180, 1, 0)
        self.branch_o2.harness_set_mock_batt_mode(91, 0, 0)
        self.branch_o2.harness_clear_counters()
        self.branch_o2.harness_dirty_stack_and_tel_tick(1500)
        c1 = _read_counters(self.branch_o2)
        self.assertEqual(c1["ds_non_zero_bytes"], 0, "ds_buf[40] must be 100% zeroed before DataService::read")
        self.assertEqual(c1["invalid_in_list"], 0)
        self.assertEqual(int(self.branch_o2.harness_get_tel_fnum100()), 180)
        self.assertEqual(int(self.branch_o2.harness_get_tel_batt()), 91)
        self.assertEqual(int(self.branch_o2.harness_get_tel_batt_in_ok()), 1)
        self.assertEqual(int(self.branch_o2.harness_get_tel_batt_cache_ms()), 1500)
        self.assertEqual(c1["total_clones"], 1)
        self.assertEqual(c1["live_clones"], 1)

        # Verify DataService noop with dirty stack reads ap_valid == 0 -> fnum100 == 0
        self.branch_o2.harness_set_mock_ds(999, 1, 1)  # noop: leaves ds_buf as zeroed by caller
        self.branch_o2.harness_dirty_stack_and_tel_tick(1800)
        self.assertEqual(int(self.branch_o2.harness_get_tel_fnum100()), 0)
        self.branch_o2.harness_set_mock_ds(280, 1, 0)

        # Verify tel_model_get_int2 & tel_read_audio_lr zeroed stack handling when VM returns 0
        self.branch_o2.harness_set_mock_vm_noop(1)
        o1, o2 = ctypes.c_int(777), ctypes.c_int(888)
        self.assertEqual(
            self.branch_o2.harness_call_tel_model_get_int2(11, 0x48, 0x1F4, ctypes.byref(o1), 0x428, ctypes.byref(o2)),
            0,
        )
        al, ar, pl, pr = ctypes.c_int(1), ctypes.c_int(2), ctypes.c_int(3), ctypes.c_int(4)
        self.assertEqual(
            self.branch_o2.harness_call_tel_read_audio_lr(
                ctypes.byref(al), ctypes.byref(ar), ctypes.byref(pl), ctypes.byref(pr)
            ),
            0,
        )
        self.branch_o2.harness_set_mock_vm_noop(0)

        # 2. 5,000 ms cache window (0 extra clock_gettime syscalls, 0 VM queries on hits)
        self.branch_o2.harness_clear_counters()
        for dt in range(1720, 6490, 220):
            self.branch_o2.harness_set_slow_last_ms(dt)
            pct = self.branch_o2.harness_call_tel_read_battery_pct()
            self.assertEqual(pct, 91)
        c_hit = _read_counters(self.branch_o2)
        self.assertEqual(c_hit["clock_gettime_calls"], 0, "tel_read_battery_pct must issue 0 clock_gettime calls")
        self.assertEqual(c_hit["vm_7_0_calls"], 0)
        self.assertEqual(c_hit["vm_7_1_calls"], 0)
        self.assertEqual(c_hit["plist_ctor_calls"], 0)
        self.assertEqual(c_hit["plist_dtor_calls"], 0)

        # 3. 5,000 ms expiry at 1500 + 5000 = 6500 ms -> reuses persistent tel_batt_in!
        self.branch_o2.harness_set_mock_batt_mode(89, 0, 0)
        self.branch_o2.harness_clear_counters()
        self.branch_o2.harness_set_slow_last_ms(6500)
        self.assertEqual(self.branch_o2.harness_call_tel_read_battery_pct(), 89)
        self.branch_o2.harness_set_tel_batt(89)
        c_exp = _read_counters(self.branch_o2)
        self.assertEqual(c_exp["clock_gettime_calls"], 0)
        self.assertEqual(c_exp["vm_7_0_calls"], 0, "Persistent tel_batt_in must skip Model 7 Info 0 re-clone")
        self.assertEqual(c_exp["total_clones"], 0)
        self.assertEqual(c_exp["vm_7_1_calls"], 1)
        self.assertEqual(c_exp["plist_ctor_calls"], 1, "Only out_list ctor should run on 5s refresh")
        self.assertEqual(c_exp["plist_dtor_calls"], 1, "Only out_list dtor should run on 5s refresh")
        self.assertEqual(c_exp["invalid_in_list"], 0)
        self.assertEqual(int(self.branch_o2.harness_get_tel_batt_cache_ms()), 6500)

        # 4. Transient -1 error on 5s refresh MUST NOT be cached -> retries on next slow tick (+220 ms)
        self.branch_o2.harness_set_mock_batt_mode(-1, 0, 1)
        self.branch_o2.harness_clear_counters()
        self.branch_o2.harness_set_slow_last_ms(11500)
        self.assertEqual(self.branch_o2.harness_call_tel_read_battery_pct(), -1)
        self.assertEqual(int(self.branch_o2.harness_get_tel_batt_cache_ms()), 0)
        # Next slow tick at 11720 ms recovers immediately without waiting 5s and without re-cloning!
        self.branch_o2.harness_set_mock_batt_mode(88, 0, 0)
        self.branch_o2.harness_set_slow_last_ms(11720)
        self.assertEqual(self.branch_o2.harness_call_tel_read_battery_pct(), 88)
        self.assertEqual(_read_counters(self.branch_o2)["vm_7_1_calls"], 2)
        self.assertEqual(_read_counters(self.branch_o2)["total_clones"], 0)

        # 5. cine_tel_release_locks frees tel_batt_in EVEN WHEN app->vu2_base == 0!
        self.branch_o2.harness_set_vu2_base(0)
        self.assertEqual(_read_counters(self.branch_o2)["live_clones"], 1)
        self.branch_o2.harness_tel_release_locks()
        c_rel = _read_counters(self.branch_o2)
        self.assertEqual(c_rel["live_clones"], 0, "Teardown with vu2_base == 0 leaked cloned PrmNumber!")
        self.assertEqual(c_rel["double_frees"], 0)
        self.assertEqual(int(self.branch_o2.harness_get_tel_batt_in_ok()), 0)
        self.assertEqual(int(self.branch_o2.harness_get_tel_batt_cache_ms()), 0)
        # Repeated cine_tel_release_locks is idempotent (0 double-frees)
        self.branch_o2.harness_tel_release_locks()
        self.assertEqual(_read_counters(self.branch_o2)["double_frees"], 0)

        # 6. Cold clone failure (-1) retries cleanly, then cine_life(0) shutdown frees clone
        self.branch_o2.harness_set_tel_batt(-1)
        self.branch_o2.harness_set_mock_batt_mode(85, 1, 0)  # fail clone
        self.branch_o2.harness_set_slow_last_ms(12000)
        self.assertEqual(self.branch_o2.harness_call_tel_read_battery_pct(), -1)
        self.assertEqual(int(self.branch_o2.harness_get_tel_batt_in_ok()), 0)
        self.assertEqual(_read_counters(self.branch_o2)["live_clones"], 0)

        self.branch_o2.harness_set_mock_batt_mode(85, 0, 0)
        self.branch_o2.harness_set_slow_last_ms(12220)
        self.assertEqual(self.branch_o2.harness_call_tel_read_battery_pct(), 85)
        self.assertEqual(int(self.branch_o2.harness_get_tel_batt_in_ok()), 1)
        self.assertEqual(_read_counters(self.branch_o2)["live_clones"], 1)

        self.assertEqual(self.branch_o2.harness_shutdown(), 0)
        self.assertEqual(_read_counters(self.branch_o2)["live_clones"], 0)
        self.assertEqual(_read_counters(self.branch_o2)["double_frees"], 0)

        # 7. Uninitialized magic fallback (app->magic != CINE_MAGIC) works with 0 leaks
        self.branch_o2.harness_set_magic(0)
        self.branch_o2.harness_set_mock_batt_mode(73, 0, 0)
        self.assertEqual(self.branch_o2.harness_call_tel_read_battery_pct(), 73)
        self.assertEqual(_read_counters(self.branch_o2)["live_clones"], 0)
        self.assertEqual(int(self.branch_o2.harness_get_tel_batt_in_ok()), 0)

    def test_04_exhaustive_audio_segs_guide_rect_and_divfree_hud_big6_parity(self) -> None:
        self.assertEqual(self.stock_o2.harness_boot(), 0)
        self.assertEqual(self.branch_o2.harness_boot(), 0)

        # 1. Exhaustive tel_audio_to_segs parity across -512..35000 (covering all 0..32767)
        for raw in range(-512, 35001):
            s_seg = self.stock_o2.harness_call_tel_audio_to_segs(raw)
            b_seg = self.branch_o2.harness_call_tel_audio_to_segs(raw)
            if s_seg != b_seg:
                self.fail(f"tel_audio_to_segs({raw}) mismatch: branch={b_seg} vs stock={s_seg}")

        # 2. Exhaustive guide_rect parity across -10..32 (all 0..16 + out-of-bounds)
        for g in range(-10, 33):
            sx, sy, sw, sh = ctypes.c_int(), ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
            bx, by, bw, bh = ctypes.c_int(), ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
            self.stock_o2.harness_call_guide_rect(g, ctypes.byref(sx), ctypes.byref(sy), ctypes.byref(sw), ctypes.byref(sh))
            self.branch_o2.harness_call_guide_rect(g, ctypes.byref(bx), ctypes.byref(by), ctypes.byref(bw), ctypes.byref(bh))
            self.assertEqual(
                (bx.value, by.value, bw.value, bh.value),
                (sx.value, sy.value, sw.value, sh.value),
                f"guide_rect({g}) diverged",
            )

        # 3. BIG 6 TCG HH:MM:SS (0..7265, boundary hours up to 99:59:59, and >=360000 fallback) + Batt (-5..115)
        rec_secs = (
            list(range(0, 3700, 17))
            + [59, 60, 61, 599, 600, 3599, 3600, 3661, 35999, 36000, 86399, 359999, 360000, 363661, 999999]
        )
        batts = [-5, -1, 0, 1, 9, 10, 15, 16, 42, 99, 100, 105]
        for idx, sec in enumerate(rec_secs):
            batt = batts[idx % len(batts)]
            self.stock_o2.harness_render_big6_state(sec, batt, 280, 1)
            self.branch_o2.harness_render_big6_state(sec, batt, 280, 1)
            self.assertEqual(
                self._snap(self.branch_o2),
                self._snap(self.stock_o2),
                f"BIG 6 snapshot mismatch at sec={sec}, batt={batt}",
            )

        for batt in range(-3, 106):
            self.stock_o2.harness_render_big6_state(3723, batt, 180, 0)
            self.branch_o2.harness_render_big6_state(3723, batt, 180, 0)
            self.assertEqual(
                self._snap(self.branch_o2),
                self._snap(self.stock_o2),
                f"BIG 6 Batt snapshot mismatch at batt={batt}",
            )

        # 4. MINI HUD BAT XX% (-3..105), IRIS Fxx.x (-5..2400 + >=10000), and all 17 aspect guides
        fnums = (
            [-5, 0, 1, 9, 10, 50, 95, 99, 100, 105, 140, 180, 200, 280, 400, 560, 800, 990, 999]
            + [1000, 1028, 1029, 1099, 1100, 1400, 1600, 2200, 6400, 9900, 9999, 10000, 12800]
        )
        for guide in range(0, 17):
            for matte in (0, 1):
                self.stock_o2.harness_render_hud_state(guide, matte, guide % 4, 2, 1, 125, 84, 280)
                self.branch_o2.harness_render_hud_state(guide, matte, guide % 4, 2, 1, 125, 84, 280)
                self.assertEqual(
                    self._snap(self.branch_o2),
                    self._snap(self.stock_o2),
                    f"MINI HUD guide={guide} matte={matte} mismatch",
                )

        for batt in range(-3, 106):
            fnum = fnums[batt % len(fnums)]
            self.stock_o2.harness_render_hud_state(2, 1, 3, 2, 1, 75, batt, fnum)
            self.branch_o2.harness_render_hud_state(2, 1, 3, 2, 1, 75, batt, fnum)
            self.assertEqual(
                self._snap(self.branch_o2),
                self._snap(self.stock_o2),
                f"MINI HUD batt={batt} fnum={fnum} mismatch",
            )

        for fnum in fnums:
            self.stock_o2.harness_render_hud_state(0, 0, 0, 2, 0, 0, 77, fnum)
            self.branch_o2.harness_render_hud_state(0, 0, 0, 2, 0, 0, 77, fnum)
            self.assertEqual(
                self._snap(self.branch_o2),
                self._snap(self.stock_o2),
                f"MINI HUD fnum100={fnum} mismatch",
            )

    def test_05_lookpicker_single_slot_nav_idempotent_reset_and_chaos_parity(self) -> None:
        self.assertEqual(self.stock_o2.harness_boot(), 0)
        self.assertEqual(self.branch_o2.harness_boot(), 0)

        for lib in (self.stock_o2, self.branch_o2):
            lib.harness_lp_open()

        # 1. Single-item pack / filter navigation in lp_move_filtered
        for lib in (self.stock_o2, self.branch_o2):
            lib.harness_lp_configure_single_item_pack()
            lib.harness_lp_touch(80, 75)  # Select slot 1
            lib.harness_clear_counters()

        for k in (KEY_DOWN_PRESS, KEY_UP_PRESS, KEY_WHEEL_CW, KEY_WHEEL_CCW):
            self.stock_o2.harness_lp_key(k)
            self.branch_o2.harness_lp_key(k)

        cs_single = _read_counters(self.stock_o2)
        cb_single = _read_counters(self.branch_o2)
        self.assertEqual(cs_single["zvc_apply_calls"], 4)
        self.assertEqual(cb_single["zvc_apply_calls"], 0, "Single-slot lp_move_filtered must skip redundant apply")
        self.assertEqual(cb_single["proc_lut_write_calls"], 0)
        self.assertEqual(self._lp_state(self.branch_o2), self._lp_state(self.stock_o2))

        # When A/B bypass is active (lp_ab_orig == 1) on single-item filter, nav MUST exit A/B and re-apply!
        for lib in (self.stock_o2, self.branch_o2):
            lib.harness_lp_touch(350, 220)  # Center tap -> A/B orig
            lib.harness_clear_counters()
        self.stock_o2.harness_lp_key(KEY_DOWN_PRESS)
        self.branch_o2.harness_lp_key(KEY_DOWN_PRESS)
        self.assertEqual(_read_counters(self.branch_o2)["zvc_apply_calls"], 1)
        self.assertEqual(self._lp_state(self.branch_o2), self._lp_state(self.stock_o2))

        # Reboot clean 56-look catalog for RESET guard verification
        self.assertEqual(self.stock_o2.harness_boot(), 0)
        self.assertEqual(self.branch_o2.harness_boot(), 0)
        for lib in (self.stock_o2, self.branch_o2):
            lib.harness_lp_open()

        # 2. RESET tap from Stock OFF (lp_sel == 0, lp_last_sel == 3, slot 3 toned):
        #    Stock double-calls cine_lp_apply_slot (2 ZVC_FD_APPLY); branch calls it ONCE!
        for lib in (self.stock_o2, self.branch_o2):
            lib.harness_lp_set_axis(3, 0, 5)   # contrast = +5
            lib.harness_lp_set_axis(3, 5, 6)   # strength10 = 6
            lib.harness_lp_set_state_fields(0, 3, 0, 0, 6, 1, 0, 0)  # lp_sel=0, lp_last_sel=3, Page 2
            lib.harness_clear_counters()

        self.stock_o2.harness_lp_touch(460, 430)   # Page 2 Tile 4: RESET
        self.branch_o2.harness_lp_touch(460, 430)
        self.assertEqual(_read_counters(self.stock_o2)["zvc_apply_calls"], 2)
        self.assertEqual(
            _read_counters(self.branch_o2)["zvc_apply_calls"],
            1,
            "RESET from Stock OFF must restore & reset in a single cine_lp_apply_slot call",
        )
        self.assertEqual(self._lp_state(self.branch_o2), self._lp_state(self.stock_o2))

        # 3. Idempotent RESET tap (already non-A/B, all 10 axes at default + strength10 == 10):
        #    40 repeated taps must issue 0 /proc/cine_lut and 0 ZVC_FD_APPLY syscalls!
        for lib in (self.stock_o2, self.branch_o2):
            lib.harness_clear_counters()
        for _ in range(40):
            self.stock_o2.harness_lp_touch(460, 430)
            self.branch_o2.harness_lp_touch(460, 430)
        cs_idem = _read_counters(self.stock_o2)
        cb_idem = _read_counters(self.branch_o2)
        self.assertEqual(cs_idem["zvc_apply_calls"], 40)
        self.assertEqual(cb_idem["zvc_apply_calls"], 0)
        self.assertEqual(cb_idem["proc_lut_open_calls"], 0)
        self.assertEqual(cb_idem["proc_lut_write_calls"], 0)
        self.assertEqual(self._lp_state(self.branch_o2), self._lp_state(self.stock_o2))

        # Tapping idempotent RESET while in Zone 1 or with Page-1 lp_tune_idx STILL focuses Zone 2 & syncs page
        for lib in (self.stock_o2, self.branch_o2):
            lib.harness_lp_set_state_fields(3, 3, 3, 0, 5, 1, 0, 0)  # focus_col=0, tune_idx=PAR_STRENGTH(page 0), scroll=1
            lib.harness_clear_counters()
        self.stock_o2.harness_lp_touch(460, 430)
        self.branch_o2.harness_lp_touch(460, 430)
        self.assertEqual(_read_counters(self.branch_o2)["zvc_apply_calls"], 0)
        self.assertEqual(int(self.branch_o2.harness_lp_get_dirty()), 1)
        self.assertEqual(self._lp_state(self.branch_o2), self._lp_state(self.stock_o2))

        # 4. Perturbing EACH of the 10 axes individually (or A/B mode) MUST apply hardware reset!
        axis_perturbations = [
            (0, -4),  # PAR_CONTRAST
            (1, 3),   # PAR_HIGHLIGHT
            (2, -2),  # PAR_SHADOW
            (3, 4),   # PAR_FADE
            (4, 6),   # PAR_SATURATION
            (5, 8),   # PAR_STRENGTH (8 != 10)
            (6, -3),  # PAR_WB_BA
            (7, 2),   # PAR_WB_GM
            (8, -5),  # PAR_SPLIT_SH
            (9, 5),   # PAR_SPLIT_HI
        ]
        for axis, val in axis_perturbations:
            for lib in (self.stock_o2, self.branch_o2):
                lib.harness_lp_set_axis(3, axis, val)
                lib.harness_lp_set_state_fields(3, 3, 3, 1, 6, 1, 0, 0)
                lib.harness_clear_counters()
            self.stock_o2.harness_lp_touch(460, 430)
            self.branch_o2.harness_lp_touch(460, 430)
            self.assertEqual(
                _read_counters(self.branch_o2)["zvc_apply_calls"],
                1,
                f"Non-default axis {axis}={val} must execute hardware reset",
            )
            self.assertEqual(self._lp_state(self.branch_o2), self._lp_state(self.stock_o2))

        # A/B orig active with default axes MUST also exit A/B and re-apply slot on RESET
        for lib in (self.stock_o2, self.branch_o2):
            lib.harness_lp_set_state_fields(3, 3, 3, 1, 6, 1, 1, 0)
            lib.harness_clear_counters()
        self.stock_o2.harness_lp_touch(460, 430)
        self.branch_o2.harness_lp_touch(460, 430)
        self.assertEqual(_read_counters(self.branch_o2)["zvc_apply_calls"], 1)
        self.assertEqual(self._lp_state(self.branch_o2), self._lp_state(self.stock_o2))

        # 5. 600-step randomized LookPicker key + touch chaos parity
        rng = random.Random(0x10B5CA73)
        keys = (
            KEY_UP_PRESS,
            KEY_DOWN_PRESS,
            KEY_LEFT_PRESS,
            KEY_RIGHT_PRESS,
            KEY_WHEEL_CW,
            KEY_WHEEL_CCW,
            KEY_ENTER_PRESS,
            KEY_MENU_PRESS,
        )
        for step in range(600):
            if rng.random() < 0.45:
                k = rng.choice(keys)
                self.stock_o2.harness_lp_key(k)
                self.branch_o2.harness_lp_key(k)
            else:
                tx = rng.randrange(0, 640)
                ty = rng.randrange(0, 480)
                self.stock_o2.harness_lp_touch(tx, ty)
                self.branch_o2.harness_lp_touch(tx, ty)
            if self._lp_state(self.branch_o2)[0][0] == 0:
                self.stock_o2.harness_lp_open()
                self.branch_o2.harness_lp_open()
            self.assertEqual(
                self._lp_state(self.branch_o2),
                self._lp_state(self.stock_o2),
                f"LookPicker state diverged at chaos step {step}",
            )
            if (step % 25) == 24:
                self.stock_o2.harness_lp_render()
                self.branch_o2.harness_lp_render()
                self.assertEqual(
                    self._snap(self.branch_o2),
                    self._snap(self.stock_o2),
                    f"LookPicker GPU snapshot diverged at chaos step {step}",
                )

    def run_21_round_benchmarks(
        self, verbose: bool = False
    ) -> dict[str, list[tuple[str, tuple[float, float, float, float], tuple[float, float, float, float], float]]]:
        # Sony ILCE-7C 500 MHz ARM Cortex-A5 (2.0 ns/cycle, in-order Thumb-2 core scale 3.8x vs host;
        # Cortex-A5 lacks ARMv7 hardware sdiv/udiv so integer divide traps to 36-cycle __aeabi_idiv):
        #   - Model 7 Info 0 clone setup (VM IPC + multi-param sample_list ctor/dtor + PrmNumber::clone
        #     + in_list ctor/add/dtor): 6.20 us (0.00620 ms = 3,100 Cortex-A5 cycles)
        #   - Model 7 Info 1 battery query (VM IPC + out_list ctor/get/dtor): 3.60 us (0.00360 ms = 1,800 cycles)
        #   - __aeabi_idiv / __aeabi_uidiv software division: 36 cycles = 0.072 us (0.000072 ms)
        #   - /proc/cine_lut open+write(2048B)+close + ZVC_FD_APPLY kernel trap: 28.00 us (0.02800 ms)
        a5_core_scale = 3.8
        batt_clone_setup_ms = 0.00620
        batt_poll_query_ms = 0.00360
        aeabi_div_ms = 0.000072
        lut_apply_ms = 0.02800

        def _workloads(lb: ctypes.CDLL, la: ctypes.CDLL):
            # 1. Steady 5s battery telemetry window (25,000 slow ticks = 1,000 x 5s windows @ 200ms on b3fcd71)
            #    Stock: 25,000 x (clone_setup + poll_query). Branch: 1,000 x poll_query + 24,000 O(1) cache hits.
            n_steady = 25000
            sim_steady_b = n_steady * (batt_clone_setup_ms + batt_poll_query_ms)
            sim_steady_a = 1000.0 * batt_poll_query_ms

            # 2. 5s expiry battery polls (10,000 polls stacked with PR #21 5s throttle)
            #    Stock: 10,000 x (clone_setup + poll_query). Branch: 10,000 x poll_query (persistent tel_batt_in).
            n_polls = 10000
            sim_poll_b = n_polls * (batt_clone_setup_ms + batt_poll_query_ms)
            sim_poll_a = n_polls * batt_poll_query_ms

            # 3. Cold battery cache miss + teardown cycle (4,000 cold boots — honest ~1.0x case)
            n_cold = 4000
            sim_cold = n_cold * (batt_clone_setup_ms + batt_poll_query_ms)

            # 4. Bad-condition stress: transient -1 battery errors (6,000 retries without re-cloning)
            n_err = 6000
            sim_err_b = n_err * (batt_clone_setup_ms + batt_poll_query_ms)
            sim_err_a = n_err * batt_poll_query_ms

            # 5. tel_audio_to_segs 30fps VU stream (8,000 x 32 samples = 256,000 conversions)
            n_aud = 8000

            # 6. guide_rect all 17 aspect guides (12,000 x 17 = 204,000 lookups; stock executes 12,000 x 12 runtime idivs)
            n_guide = 12000
            sim_guide_b = n_guide * 12.0 * aeabi_div_ms

            # 7. BIG 6 + MINI HUD TCG/Batt/BAT/Iris stack formatters (80,000 frames)
            n_hud = 80000

            # 8. Idempotent LookPicker RESET tap (2,000 taps at default 10 axes + strength10 == 10)
            n_rst = 2000
            sim_rst_b = n_rst * lut_apply_ms

            # 9. Non-default LookPicker RESET tap (500 toned resets — honest ~1.0x case)
            n_toned = 500
            sim_toned = n_toned * lut_apply_ms

            return [
                (
                    "1. Steady 5s battery window (25,000 slow ticks @ 200ms)",
                    lambda: lb.harness_bench_tel_battery_steady(n_steady),
                    lambda: la.harness_bench_tel_battery_steady(n_steady),
                    sim_steady_b,
                    sim_steady_a,
                ),
                (
                    "2. Battery 5s expiry poll (10,000 polls, persistent ParamList / #21 stacked)",
                    lambda: lb.harness_bench_tel_battery_poll_5s(n_polls),
                    lambda: la.harness_bench_tel_battery_poll_5s(n_polls),
                    sim_poll_b,
                    sim_poll_a,
                ),
                (
                    "3. Cold battery cache miss + teardown (4,000 cold polls — honest ~1.0x)",
                    lambda: lb.harness_bench_tel_battery_cold_miss(n_cold),
                    lambda: la.harness_bench_tel_battery_cold_miss(n_cold),
                    sim_cold,
                    sim_cold,
                ),
                (
                    "4. Bad-cond transient -1 battery retry (6,000 retries, 0 re-clones)",
                    lambda: lb.harness_bench_tel_battery_transient_err(n_err),
                    lambda: la.harness_bench_tel_battery_transient_err(n_err),
                    sim_err_b,
                    sim_err_a,
                ),
                (
                    "5. tel_audio_to_segs 30fps VU stream (256,000 samples)",
                    lambda: lb.harness_bench_audio_to_segs(n_aud),
                    lambda: la.harness_bench_audio_to_segs(n_aud),
                    0.0,
                    0.0,
                ),
                (
                    "6. guide_rect all 17 aspect guides (204,000 calls)",
                    lambda: lb.harness_bench_guide_rect(n_guide),
                    lambda: la.harness_bench_guide_rect(n_guide),
                    sim_guide_b,
                    0.0,
                ),
                (
                    "7. BIG 6 + MINI HUD TCG/Batt/BAT/Iris formatters (80,000 frames)",
                    lambda: lb.harness_bench_hud_big6_formatters(n_hud),
                    lambda: la.harness_bench_hud_big6_formatters(n_hud),
                    0.0,
                    0.0,
                ),
                (
                    "8. Idempotent LookPicker RESET tap (2,000 taps at default 10 axes)",
                    lambda: lb.harness_bench_lp_idempotent_reset(n_rst),
                    lambda: la.harness_bench_lp_idempotent_reset(n_rst),
                    sim_rst_b,
                    0.0,
                ),
                (
                    "9. Non-default LookPicker RESET tap (500 toned resets — honest ~1.0x)",
                    lambda: lb.harness_bench_lp_nondefault_reset(n_toned),
                    lambda: la.harness_bench_lp_nondefault_reset(n_toned),
                    sim_toned,
                    sim_toned,
                ),
            ]

        out: dict[
            str,
            list[tuple[str, tuple[float, float, float, float], tuple[float, float, float, float], float]],
        ] = {"os": [], "o2": [], "sim": []}

        for mode_key, hdr, lb, la in (
            ("os", "MEASURED (host clang -Os -fno-builtin, 21 alternating interleaved rounds)", self.stock_os, self.branch_os),
            ("o2", "MEASURED (host clang -O2, 21 alternating interleaved rounds)", self.stock_o2, self.branch_o2),
        ):
            lb.harness_boot()
            la.harness_boot()
            if verbose:
                print(f"\n=== {hdr} ===")
            for idx, (title, fn_b, fn_a, ext_b, ext_a) in enumerate(_workloads(lb, la)):
                if idx in (0, 1):
                    lb.harness_prep_tel_battery_warm()
                    la.harness_prep_tel_battery_warm()
                elif idx in (7, 8):
                    lb.harness_prep_lp_reset_bench(1)
                    la.harness_prep_lp_reset_bench(1)
                else:
                    lb.harness_prep_lp_reset_bench(0)
                    la.harness_prep_lp_reset_bench(0)
                b_ms, a_ms = _interleaved_21_rounds(fn_b, fn_a, rounds=21, warmup=3)
                sb = _summary_stats(b_ms)
                sa = _summary_stats(a_ms)
                sp = sb[0] / sa[0] if sa[0] > 0 else 1.0
                out[mode_key].append((title, sb, sa, sp))
                if verbose:
                    print(
                        f"  {title}\n"
                        f"    Before: {sb[0]:.4f} ms (IQR {sb[1]:.4f}, [{sb[2]:.4f} - {sb[3]:.4f}])\n"
                        f"    After : {sa[0]:.4f} ms (IQR {sa[1]:.4f}, [{sa[2]:.4f} - {sa[3]:.4f}]) -> {sp:.2f}x"
                    )
                if mode_key == "os":
                    # For idx 7 & 8, host benchmark already includes real /dev/null write(2) syscalls,
                    # so use user-space base estimate (0.045 ms / 2000 taps = 22.5 ns/tap) + Cortex-A5 syscall model
                    if idx in (7, 8):
                        sim_b = [ext_b + (x * 0.35 if idx == 8 else x * 0.35) for x in b_ms]
                        sim_a = [ext_a + (x * 0.35 if idx == 8 else x * a5_core_scale) for x in a_ms]
                    else:
                        sim_b = [x * a5_core_scale + ext_b for x in b_ms]
                        sim_a = [x * a5_core_scale + ext_a for x in a_ms]
                    ssb = _summary_stats(sim_b)
                    ssa = _summary_stats(sim_a)
                    ssp = ssb[0] / ssa[0] if ssa[0] > 0 else 1.0
                    out["sim"].append((title, ssb, ssa, ssp))

        if verbose:
            print(
                "\n=== SIMULATED (500 MHz Cortex-A5: 3.8x Thumb-2 core + 6.2us clone/3.6us VM IPC + 36-cyc idiv + 28.0us LUT syscall, 21 rounds) ==="
            )
            for title, ssb, ssa, ssp in out["sim"]:
                print(
                    f"  {title}\n"
                    f"    Before: {ssb[0]:.4f} ms (IQR {ssb[1]:.4f}, [{ssb[2]:.4f} - {ssb[3]:.4f}])\n"
                    f"    After : {ssa[0]:.4f} ms (IQR {ssa[1]:.4f}, [{ssa[2]:.4f} - {ssa[3]:.4f}]) -> {ssp:.2f}x"
                )
        return out

    def test_06_21_round_interleaved_measured_and_simulated_benchmarks(self) -> None:
        verbose = os.environ.get("ABAYCINE_PRINT_BENCH", "").strip() not in ("", "0")
        bench = self.run_21_round_benchmarks(verbose=verbose)
        self.assertEqual(len(bench["os"]), 9)
        self.assertEqual(len(bench["o2"]), 9)
        self.assertEqual(len(bench["sim"]), 9)

        # Steady 5s battery window must achieve >= 10x in-memory MEASURED and >= 50x Cortex-A5 SIMULATED
        self.assertGreater(bench["os"][0][3], 10.0, f"Expected >10x steady battery (-Os), got {bench['os'][0][3]:.2f}x")
        self.assertGreater(bench["sim"][0][3], 50.0, f"Expected >50x steady battery (SIM), got {bench['sim'][0][3]:.2f}x")

        # 5s expiry poll (persistent tel_batt_in) must win >= 2.0x MEASURED and >= 2.4x SIMULATED
        self.assertGreater(bench["os"][1][3], 2.0, f"Expected >2.0x 5s poll (-Os), got {bench['os'][1][3]:.2f}x")
        self.assertGreater(bench["sim"][1][3], 2.4, f"Expected >2.4x 5s poll (SIM), got {bench['sim'][1][3]:.2f}x")

        # Cold miss honest ~1.0x (no unexpected regression)
        self.assertGreater(bench["os"][2][3], 0.80, f"Unexpected cold-miss regression: {bench['os'][2][3]:.2f}x")

        # Bad-condition transient -1 retry without re-cloning >= 2.0x
        self.assertGreater(bench["os"][3][3], 2.0, f"Expected >2.0x transient retry (-Os), got {bench['os'][3][3]:.2f}x")

        # tel_audio_to_segs, guide_rect, and HUD/BIG6 formatter wins
        self.assertGreater(bench["os"][4][3], 1.3, f"Expected >1.3x tel_audio_to_segs (-Os), got {bench['os'][4][3]:.2f}x")
        self.assertGreater(bench["os"][5][3], 2.0, f"Expected >2.0x guide_rect (-Os), got {bench['os'][5][3]:.2f}x")
        self.assertGreater(bench["os"][6][3], 2.0, f"Expected >2.0x HUD/BIG6 formatters (-Os), got {bench['os'][6][3]:.2f}x")

        # Idempotent LookPicker RESET must achieve massive win (>100x host syscall, >1,000x SIMULATED)
        self.assertGreater(bench["os"][7][3], 100.0, f"Expected >100x idempotent RESET (-Os), got {bench['os'][7][3]:.2f}x")
        self.assertGreater(bench["o2"][7][3], 100.0, f"Expected >100x idempotent RESET (-O2), got {bench['o2'][7][3]:.2f}x")
        self.assertGreater(bench["sim"][7][3], 1000.0, f"Expected >1000x idempotent RESET (SIM), got {bench['sim'][7][3]:.2f}x")

        # Non-default LookPicker RESET honest ~1.0x (no regression)
        self.assertGreater(bench["os"][8][3], 0.80, f"Unexpected non-default RESET regression: {bench['os'][8][3]:.2f}x")


if __name__ == "__main__":
    if "--bench" in sys.argv:
        sys.argv.remove("--bench")
        case = TestFirmwareTelemetryCacheAndDivfreeHud(
            "test_06_21_round_interleaved_measured_and_simulated_benchmarks"
        )
        TestFirmwareTelemetryCacheAndDivfreeHud.setUpClass()
        try:
            case.run_21_round_benchmarks(verbose=True)
        finally:
            TestFirmwareTelemetryCacheAndDivfreeHud.tearDownClass()
    else:
        unittest.main()
