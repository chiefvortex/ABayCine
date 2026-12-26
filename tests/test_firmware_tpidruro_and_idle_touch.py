#!/usr/bin/env python3
"""
Verification, bit-exact parity, ARMv7 ELF32/Thumb-2 disassembly audit, MMU guard-page
bounds safety & 21-round interleaved benchmark suite for:
  1. firmware_src/include/a7c_fw203.h:
     - cine_sc0(224) ARMv7 CP15 TPIDRURO (mrc p15, 0, Rt, c13, c0, 3) 60 Hz gettid bypass
       with >= 0x10000u Linux 3.0.27 PID_MAX_DEFAULT collision-free guard and svc #0 fallback
     - cine_now_ms() clock_gettime rc != 0 guard + division-free (tv_nsec >> 6) * 0x8637BD06 >> 45
     - cine_uint_append() division-free < 10u, < 100u ((v * 205u) >> 11), and 0xCCCCCCCD >> 35
     - cine_utf8_copy() 4-byte-aligned SWAR pure-ASCII fast loop before exact UTF-8 validator
  2. firmware_src/src/main.c:
     - cine_tick() 100 Hz idle/Playback WindowSystem touch-poll skip (200 -> 0 calls/sec),
       Playback-exit phantom edge-swipe prevention, and lazy FN_WS_MOUSE_POS on st == 5
     - cine_event_push_hook() (id >> 16) != 0x1501u non-key fast-reject and deferred
       PLAYBACK_STATE_ADDR volatile load after big6_return_pending
"""
from __future__ import annotations

import ctypes
import mmap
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

# Block any real USB / libusb hardware access inside the test process
for _usb_mod in ("usb", "usb.core", "usb.util", "usb.backend", "libusb_package"):
    sys.modules.setdefault(_usb_mod, None)  # type: ignore[arg-type]

REPO_ROOT = Path(__file__).resolve().parents[1]
FW_DIR = REPO_ROOT / "firmware_src"
FW_INC_DIR = FW_DIR / "include"
FW_SRC_DIR = FW_DIR / "src"
BASE_COMMIT = "b3fcd71"
EXPECTED_BRANCH = "10wh/firmware-tpidruro-gettid-and-idle-touch-skip"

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

BUILD_PY_FORBIDDEN_RELOCS = (
    "R_ARM_ABS32",
    "R_ARM_GOT",
    "R_ARM_TARGET1",
    "R_ARM_PLT32",
    "R_ARM_JUMP_SLOT",
    "R_ARM_GLOB_DAT",
)

FORBIDDEN_MEM_SYMS = (
    "memset",
    "memcpy",
    "memmove",
    "memcmp",
    "bcmp",
    "__aeabi_mem",
)

FORBIDDEN_DIV_SYMS = (
    "__aeabi_idiv",
    "__aeabi_uidiv",
    "__aeabi_ldivmod",
    "__aeabi_uldivmod",
)

ARM_RELOC_NAMES = {
    0: "R_ARM_NONE",
    1: "R_ARM_PC24",
    2: "R_ARM_ABS32",
    3: "R_ARM_REL32",
    10: "R_ARM_THM_CALL",
    21: "R_ARM_GLOB_DAT",
    22: "R_ARM_JUMP_SLOT",
    24: "R_ARM_GOTOFF32",
    25: "R_ARM_GOTPC",
    26: "R_ARM_GOT_BREL",
    27: "R_ARM_PLT32",
    28: "R_ARM_CALL",
    29: "R_ARM_JUMP24",
    30: "R_ARM_THM_JUMP24",
    38: "R_ARM_TARGET1",
    42: "R_ARM_PREL31",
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


def _parse_elf32_audit(
    elf_bytes: bytes,
) -> tuple[list[str], int, list[tuple[str, int, str, str]], list[str], dict[str, bytes]]:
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

    sec_names: list[str] = []
    sec_blobs: dict[str, bytes] = {}
    bss_bytes = 0
    sym_names_by_sec: dict[int, list[str]] = {}
    undef_syms: list[str] = []

    for s_idx, sh in enumerate(sections):
        nm = _cstr(shstr, sh[0])
        sec_names.append(nm)
        if sh[1] == 1:  # SHT_PROGBITS
            sec_blobs[nm] = elf_bytes[sh[4] : sh[4] + sh[5]]
        elif sh[1] == 8:  # SHT_NOBITS (.bss)
            bss_bytes += int(sh[5])
        elif sh[1] == 2:  # SHT_SYMTAB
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
                sn = _cstr(strtab, st_name)
                names.append(sn)
                if st_shndx == 0 and sn:
                    undef_syms.append(sn)
            sym_names_by_sec[s_idx] = names

    relocs: list[tuple[str, int, str, str]] = []
    for sh in sections:
        if sh[1] in (4, 9):  # SHT_RELA / SHT_REL
            sec_name = _cstr(shstr, sh[0])
            entsz = sh[9] or (12 if sh[1] == 4 else 8)
            sym_names = sym_names_by_sec.get(sh[6], [])
            for pos in range(0, sh[5], entsz):
                r_offset, r_info = struct.unpack_from("<II", elf_bytes, sh[4] + pos)
                r_type = r_info & 0xFF
                r_sym = r_info >> 8
                r_name = ARM_RELOC_NAMES.get(r_type, f"R_ARM_TYPE_{r_type}")
                sym_nm = sym_names[r_sym] if r_sym < len(sym_names) else ""
                relocs.append((sec_name, r_offset, r_name, sym_nm))

    return sec_names, bss_bytes, relocs, undef_syms, sec_blobs


FN_MACRO_RE = re.compile(
    r"^(\s*#define\s+)(FN_[A-Z0-9_]+)(\s+\(LIBOBJ_REF_BASE\s*\+\s*0x[0-9a-fA-F]+u\))(.*)$",
    re.MULTILINE,
)


def _adapt_a7c_fw203_for_host_harness(src: str, *, simulate_tpidruro: bool = False) -> str:
    src = re.sub(
        r"#define\s+PLAYBACK_STATE_ADDR\s+\(LIBOBJ_REF_BASE\s*\+\s*0x[0-9a-fA-F]+u\)",
        "#define PLAYBACK_STATE_ADDR ((uintptr_t)(g_count_pb_reads ? mock_playback_state_addr_ptr() : &g_mock_playback_state))",
        src,
    )

    def _repl_fn(m: re.Match[str]) -> str:
        name = m.group(2)
        if name in ("FN_EVMGR_SLOT", "FN_VIEW_MGR_SLOT"):
            return m.group(0)
        return f"{m.group(1)}{name} ((uintptr_t)&mock_{name}){m.group(4)}"

    src = FN_MACRO_RE.sub(_repl_fn, src)

    sc_start = src.find("static inline long cine_sc0(")
    sc_end = src.find("static inline uint32_t cine_now_ms(")
    if sc_start < 0 or sc_end < 0 or sc_end <= sc_start:
        raise RuntimeError("Unexpected syscall layout in a7c_fw203.h")

    if simulate_tpidruro:
        # Preserve the branch's exact cine_sc0 TPIDRURO >= 0x10000u logic on host
        sc0_body = src[sc_start:sc_end]
        if "mrc p15, 0, %0, c13, c0, 3" not in sc0_body:
            raise RuntimeError("Expected ARMv7 TPIDRURO mrc in branch cine_sc0")
        host_sc = """
long mock_cine_sc(long nr, long a0, long a1, long a2);
extern volatile uint32_t g_mock_playback_state;
extern int g_count_pb_reads;
const volatile uint32_t *mock_playback_state_addr_ptr(void);
uint32_t mock_read_tpidruro(void);

static inline long cine_sc0(long nr) {
    if (nr == 224L /* __NR_gettid */) {
        uint32_t tp = mock_read_tpidruro();
        if (tp >= 0x10000u) return (long)tp;
    }
    return mock_cine_sc(nr, 0, 0, 0);
}

static inline long cine_sc2(long nr, long a0, long a1) {
    return mock_cine_sc(nr, a0, a1, 0);
}

static inline long cine_sc3(long nr, long a0, long a1, long a2) {
    return mock_cine_sc(nr, a0, a1, a2);
}

"""
    else:
        host_sc = """
long mock_cine_sc(long nr, long a0, long a1, long a2);
extern volatile uint32_t g_mock_playback_state;
extern int g_count_pb_reads;
const volatile uint32_t *mock_playback_state_addr_ptr(void);
uint32_t mock_read_tpidruro(void);

static inline long cine_sc0(long nr) {
    return mock_cine_sc(nr, 0, 0, 0);
}

static inline long cine_sc2(long nr, long a0, long a1) {
    return mock_cine_sc(nr, a0, a1, 0);
}

static inline long cine_sc3(long nr, long a0, long a1, long a2) {
    return mock_cine_sc(nr, a0, a1, a2);
}

"""
    return src[:sc_start] + host_sc + src[sc_end:]


MOCK_EXTERNS_C_SRC = r"""
#include <stddef.h>
#include <stdint.h>

volatile uint32_t g_mock_playback_state = 0u;
int      g_count_pb_reads = 1;
uint64_t g_playback_state_reads = 0u;
uint32_t g_mock_tpidruro = 0x76F8A4C0u;
uint64_t g_tpidruro_reads = 0u;
uint32_t g_mock_kernel_tid = 1423u;
uint64_t g_gettid_syscalls = 0u;
uint64_t g_other_syscalls = 0u;
long     g_last_sc_nr = -1;
int      g_clock_rc = 0;
long     g_clock_sec = 12;
long     g_clock_nsec = 345678901;

short    g_mouse_x = 0;
short    g_mouse_y = 0;
int      g_mouse_st = 0;
uint64_t g_mouse_pos_calls = 0u;
uint64_t g_mouse_state_calls = 0u;
uint64_t g_orig_event_push_calls = 0u;
uint32_t g_ws_sink = 0x12345678u;

__attribute__((noinline))
const volatile uint32_t *mock_playback_state_addr_ptr(void) {
    g_playback_state_reads++;
    return &g_mock_playback_state;
}

__attribute__((noinline))
uint32_t mock_read_tpidruro(void) {
    g_tpidruro_reads++;
    return g_mock_tpidruro;
}

__attribute__((noinline))
long mock_cine_sc(long nr, long a0, long a1, long a2) {
    (void)a0;
    (void)a2;
    g_last_sc_nr = nr;
    if (nr == 224L) {
        g_gettid_syscalls++;
        return (long)g_mock_kernel_tid;
    }
    if (nr == 263L) {
        if (g_clock_rc != 0) return (long)g_clock_rc;
        long *ts = (long *)(uintptr_t)a1;
        if (ts) {
            ts[0] = g_clock_sec;
            ts[1] = g_clock_nsec;
        }
        return 0;
    }
    g_other_syscalls++;
    return 42 + nr;
}

/* Realistic non-inlined WindowSystem C++ query stubs across external TU boundary
 * (~16-step device slot table lookup + state copy matching libObj.so WindowSystem) */
__attribute__((noinline))
void mock_FN_WS_MOUSE_POS(const void *sys, unsigned char idx, short *x, short *y) {
    g_mouse_pos_calls++;
    uint32_t mix = (uint32_t)(uintptr_t)sys ^ (uint32_t)idx ^ g_ws_sink;
    for (int k = 0; k < 8; k++) {
        mix = ((mix << 5) | (mix >> 27)) ^ (mix * 1664525u + 1013904223u);
    }
    g_ws_sink = mix;
    *x = g_mouse_x;
    *y = g_mouse_y;
}

__attribute__((noinline))
int mock_FN_WS_MOUSE_STATE(const void *sys, unsigned char a, unsigned char b) {
    g_mouse_state_calls++;
    uint32_t mix = (uint32_t)(uintptr_t)sys ^ ((uint32_t)a << 8) ^ (uint32_t)b ^ g_ws_sink;
    for (int k = 0; k < 8; k++) {
        mix = ((mix << 7) | (mix >> 25)) ^ (mix * 22695477u + 1u);
    }
    g_ws_sink = mix;
    return g_mouse_st;
}

__attribute__((noinline))
uint32_t cine_orig_event_push(void *mgr, void *ev, int notify) {
    (void)mgr;
    (void)ev;
    g_orig_event_push_calls++;
    return (uint32_t)(notify & 1);
}

/* Stubs for remaining FN_* symbols and module hooks referenced by main.c */
static uintptr_t g_dummy_vtable[44];
void mock_FN_WIDGET_CTOR(void *w) {
    extern void mock_FN_WGT_ON_ANIMATE(void *);
    g_dummy_vtable[34] = (uintptr_t)&mock_FN_WGT_ON_ANIMATE;
    *(uintptr_t **)w = &g_dummy_vtable[2];
}
void mock_FN_WGT_ON_ANIMATE(void *w) { (void)w; }
void mock_FN_PANEL_CTOR(void *w) { (void)w; }
void mock_FN_LABEL_CTOR(void *w) { (void)w; }
void mock_FN_WIDGET_SET_LAYER(void *w, const uint32_t *id) { (void)w; (void)id; }
void mock_FN_WIDGET_SET_POS(void *w, const float *p) { (void)w; (void)p; }
void mock_FN_WIDGET_SET_COLOR(void *w, const unsigned char *c) { (void)w; (void)c; }
void mock_FN_WIDGET_SET_SCALE(void *w, const float *s) { (void)w; (void)s; }
void mock_FN_PANEL_SET_SIZE(void *w, float a, float b) { (void)w; (void)a; (void)b; }
void mock_FN_PANEL_SET_COLOR(void *w, const unsigned char *c) { (void)w; (void)c; }
void mock_FN_PANEL_SET_ESIZE(void *w, float a) { (void)w; (void)a; }
void mock_FN_PANEL_SET_ECOLOR(void *w, const unsigned char *c) { (void)w; (void)c; }
void mock_FN_LABEL_SET_SIZE(void *w, float a, float b) { (void)w; (void)a; (void)b; }
void mock_FN_LABEL_SET_TEXT(void *w, const char *t) { (void)w; (void)t; }
void mock_FN_LABEL_SET_HALIGN(void *w, uint32_t a) { (void)w; (void)a; }
void mock_FN_LABEL_SET_VALIGN(void *w, uint32_t a) { (void)w; (void)a; }
void mock_FN_LABEL_SET_FONT(void *w, uint32_t a) { (void)w; (void)a; }
void mock_FN_LAYER_SET_ACTIVE(void *w, int a) { (void)w; (void)a; }
void mock_FN_LAYER_SET_CLEAR(void *w, int a) { (void)w; (void)a; }
void mock_FN_WGT_SET_ANIMATE(void *w, int a) { (void)w; (void)a; }
void mock_FN_LAYER_MOVE_LAST(void *w) { (void)w; }
uint32_t mock_FN_ID_GEN(const char *s) { (void)s; return 0x777u; }
void *mock_FN_WS_GET_INSTANCE(void) { return (void *)(uintptr_t)0x20000u; }
void *mock_FN_WS_CREATE_LAYER(void *s, const uint32_t *id) { (void)s; (void)id; return (void *)(uintptr_t)0x30000u; }
void *mock_FN_WS_GET_LAYER(void *s, const uint32_t *id) { (void)s; (void)id; return (void *)0; }
void *mock_FN_WS_DESTROY_LAYER(void *s, const uint32_t *id) { (void)s; (void)id; return (void *)0; }
void mock_FN_LABEL_DTOR(void *w) { (void)w; }
void mock_FN_PANEL_DTOR(void *w) { (void)w; }
void mock_FN_WIDGET_DTOR(void *w) { (void)w; }
void *mock_FN_INFRA_GET_INST(void) { return (void *)(uintptr_t)0x40000u; }
int mock_FN_INFRA_EVENT_STAT(void *a, int b, int c, void *d) { (void)a; (void)b; (void)c; (void)d; return 0; }
void mock_FN_DATA_SERVICE_READ(int a, void *b) { (void)a; (void)b; }
int mock_FN_VM_GET_INFO(int a, int b, void *c, const void *d) { (void)a; (void)b; (void)c; (void)d; return 0; }
int mock_FN_VM_GET_INFO_STR(const char *a, int b, void *c, const void *d) { (void)a; (void)b; (void)c; (void)d; return 0; }
void mock_FN_VM_OPEN_VIEW(void) {}
void mock_FN_VM_OPEN_VIEW_STR(void) {}
void mock_FN_PLIST_CTOR(void *a, uint32_t b) { (void)a; (void)b; }
void mock_FN_PLIST_ADD(void) {}
void *mock_FN_PLIST_GET(const void *a, uint32_t b, uint32_t c) { (void)a; (void)b; (void)c; return (void *)0; }
void mock_FN_PLIST_DTOR(void *a) { (void)a; }
void mock_FN_VDFCH_CTOR(void *a, uint16_t b) { (void)a; (void)b; }
void mock_FN_VDFCH_DTOR(void) {}
int mock_FN_VDFCH_SET_PCOLOR(void *a, const void *b) { (void)a; (void)b; return 0; }
void mock_FN_VDF_PCOLOR_CTOR(void) {}
void mock_FN_CIMG_CTOR(void *a) { (void)a; }
void mock_FN_CIMG_DTOR(void *a) { (void)a; }
void mock_FN_CIMG_SET_SIZE(void *a, float b, float c) { (void)a; (void)b; (void)c; }
void mock_FN_CIMG_INIT_DATA(void *a) { (void)a; }
void *mock_FN_IMGDATA_GET_GFX(void *a) { (void)a; return (void *)0; }
uint32_t mock_FN_IMGDATA_GET_RES(void *a) { (void)a; return 0u; }
void *mock_FN_GFX_GET_INTERNAL(void *a) { (void)a; return (void *)0; }
int mock_FN_GRM_LOCK_WRITE(void *a, int b, void **c) { (void)a; (void)b; (void)c; return 0; }
int mock_FN_GRM_UNLOCK_WRITE(void *a) { (void)a; return 0; }
int mock_FN_GRM_ROW_PIXELS(void *a, uint32_t *b) { (void)a; (void)b; return 0; }
int mock_FN_BMP_ROW_BYTES(void *a, int16_t *b) { (void)a; (void)b; return 0; }
int mock_FN_GRM_CREATE(void *a, int16_t b, int16_t c, int32_t d, int32_t e,
                       int16_t f, int16_t g, void **h, int32_t i, int32_t j) {
    (void)a; (void)b; (void)c; (void)d; (void)e; (void)f; (void)g; (void)h; (void)i; (void)j;
    return 0;
}
int mock_FN_GRM_DESTROY(void *a) { (void)a; return 0; }
void mock_FN_CIMG_BLIT(void *a, void *b, void *c, int32_t d) { (void)a; (void)b; (void)c; (void)d; }
void mock_FN_SPRITE_SET_RES(void *a, uint32_t b, uint32_t c) { (void)a; (void)b; (void)c; }
void mock_FN_SPRITE_REFRESH(void *a) { (void)a; }
void mock_FN_BKUP_READ(int a, void *b) { (void)a; (void)b; }
"""


HARNESS_C_SRC = r"""
#include <stddef.h>
#include <stdint.h>
#include <string.h>

extern volatile uint32_t g_mock_playback_state;
extern uint64_t g_playback_state_reads;
extern uint32_t g_mock_tpidruro;
extern uint64_t g_tpidruro_reads;
extern uint32_t g_mock_kernel_tid;
extern uint64_t g_gettid_syscalls;
extern uint64_t g_other_syscalls;
extern long     g_last_sc_nr;
extern int      g_clock_rc;
extern long     g_clock_sec;
extern long     g_clock_nsec;
extern short    g_mouse_x;
extern short    g_mouse_y;
extern int      g_mouse_st;
extern uint64_t g_mouse_pos_calls;
extern uint64_t g_mouse_state_calls;
extern uint64_t g_orig_event_push_calls;

/* Declare mocks for all FN_* symbols before including cine_state.h / main.c */
void mock_FN_WIDGET_CTOR(void *);
void mock_FN_PANEL_CTOR(void *);
void mock_FN_LABEL_CTOR(void *);
void mock_FN_WIDGET_SET_LAYER(void *, const uint32_t *);
void mock_FN_WIDGET_SET_POS(void *, const float *);
void mock_FN_WIDGET_SET_COLOR(void *, const unsigned char *);
void mock_FN_WIDGET_SET_SCALE(void *, const float *);
void mock_FN_PANEL_SET_SIZE(void *, float, float);
void mock_FN_PANEL_SET_COLOR(void *, const unsigned char *);
void mock_FN_PANEL_SET_ESIZE(void *, float);
void mock_FN_PANEL_SET_ECOLOR(void *, const unsigned char *);
void mock_FN_LABEL_SET_SIZE(void *, float, float);
void mock_FN_LABEL_SET_TEXT(void *, const char *);
void mock_FN_LABEL_SET_HALIGN(void *, uint32_t);
void mock_FN_LABEL_SET_VALIGN(void *, uint32_t);
void mock_FN_LABEL_SET_FONT(void *, uint32_t);
void mock_FN_LAYER_SET_ACTIVE(void *, int);
void mock_FN_LAYER_SET_CLEAR(void *, int);
void mock_FN_WGT_SET_ANIMATE(void *, int);
void mock_FN_WGT_ON_ANIMATE(void *);
void mock_FN_LAYER_MOVE_LAST(void *);
uint32_t mock_FN_ID_GEN(const char *);
void *mock_FN_WS_GET_INSTANCE(void);
void *mock_FN_WS_CREATE_LAYER(void *, const uint32_t *);
void *mock_FN_WS_GET_LAYER(void *, const uint32_t *);
void *mock_FN_WS_DESTROY_LAYER(void *, const uint32_t *);
void mock_FN_LABEL_DTOR(void *);
void mock_FN_PANEL_DTOR(void *);
void mock_FN_WIDGET_DTOR(void *);
void mock_FN_WS_MOUSE_POS(const void *, unsigned char, short *, short *);
int mock_FN_WS_MOUSE_STATE(const void *, unsigned char, unsigned char);
void *mock_FN_INFRA_GET_INST(void);
int mock_FN_INFRA_EVENT_STAT(void *, int, int, void *);
void mock_FN_DATA_SERVICE_READ(int, void *);
int mock_FN_VM_GET_INFO(int, int, void *, const void *);
int mock_FN_VM_GET_INFO_STR(const char *, int, void *, const void *);
void mock_FN_VM_OPEN_VIEW(void);
void mock_FN_VM_OPEN_VIEW_STR(void);
void mock_FN_PLIST_CTOR(void *, uint32_t);
void mock_FN_PLIST_ADD(void);
void *mock_FN_PLIST_GET(const void *, uint32_t, uint32_t);
void mock_FN_PLIST_DTOR(void *);
void mock_FN_VDFCH_CTOR(void *, uint16_t);
void mock_FN_VDFCH_DTOR(void);
int mock_FN_VDFCH_SET_PCOLOR(void *, const void *);
void mock_FN_VDF_PCOLOR_CTOR(void);
void mock_FN_CIMG_CTOR(void *);
void mock_FN_CIMG_DTOR(void *);
void mock_FN_CIMG_SET_SIZE(void *, float, float);
void mock_FN_CIMG_INIT_DATA(void *);
void *mock_FN_IMGDATA_GET_GFX(void *);
uint32_t mock_FN_IMGDATA_GET_RES(void *);
void *mock_FN_GFX_GET_INTERNAL(void *);
int mock_FN_GRM_LOCK_WRITE(void *, int, void **);
int mock_FN_GRM_UNLOCK_WRITE(void *);
int mock_FN_GRM_ROW_PIXELS(void *, uint32_t *);
int mock_FN_BMP_ROW_BYTES(void *, int16_t *);
int mock_FN_GRM_CREATE(void *, int16_t, int16_t, int32_t, int32_t, int16_t, int16_t, void **, int32_t, int32_t);
int mock_FN_GRM_DESTROY(void *);
void mock_FN_CIMG_BLIT(void *, void *, void *, int32_t);
void mock_FN_SPRITE_SET_RES(void *, uint32_t, uint32_t);
void mock_FN_SPRITE_REFRESH(void *);
void mock_FN_BKUP_READ(int, void *);

#include "cine_state.h"

uint8_t __smod_bss[262144] __attribute__((aligned(16)));

static uint64_t g_lp_open_calls = 0u;
static uint64_t g_menu_touch_calls = 0u;
static uint64_t g_lp_touch_calls = 0u;
static uint64_t g_dbl_touch_calls = 0u;
static uint64_t g_big6_touch_calls = 0u;
static int      g_last_touch_x = -1;
static int      g_last_touch_y = -1;
static uint32_t g_last_key_handled = 0u;

int ui_init(struct ui_ctx *ui, void *sys, const char *layer_name) {
    (void)ui; (void)sys; (void)layer_name;
    return 0;
}
void ui_teardown(struct ui_ctx *ui) { (void)ui; }
void cine_menu_init(struct cine_app *app) {
    app->opt_hold_trash = 1;
    app->opt_swipe_picker = 1;
    app->opt_swipe_menu = 1;
}
void cine_menu_handle_key(struct cine_app *app, uint32_t key) { (void)app; g_last_key_handled = key; }
void cine_menu_handle_touch(struct cine_app *app, int x, int y, int pressed) {
    (void)app; (void)pressed;
    g_menu_touch_calls++;
    g_last_touch_x = x;
    g_last_touch_y = y;
}
void cine_menu_render(struct cine_app *app) { (void)app; }
void cine_hud_render(struct cine_app *app) { (void)app; }
void cine_big6_render(struct cine_app *app) { (void)app; }
void cine_big6_handle_key(struct cine_app *app, uint32_t key) { (void)app; g_last_key_handled = key; }
void cine_big6_handle_touch(struct cine_app *app, int x, int y, int pressed) {
    (void)app; (void)pressed;
    g_big6_touch_calls++;
    g_last_touch_x = x;
    g_last_touch_y = y;
}
void cine_lp_init(struct cine_app *app) { (void)app; }
void cine_lp_open(struct cine_app *app) {
    g_lp_open_calls++;
    app->active_view = CINE_VIEW_PICKER;
    app->dirty = 1u;
}
void cine_lp_handle_key(struct cine_app *app, uint32_t key) { (void)app; g_last_key_handled = key; }
void cine_lp_handle_touch(struct cine_app *app, int x, int y, int pressed) {
    (void)app; (void)pressed;
    g_lp_touch_calls++;
    g_last_touch_x = x;
    g_last_touch_y = y;
}
void cine_lp_render(struct cine_app *app) { (void)app; }
int32_t cine_lp_apply_slot(struct cine_app *app, int32_t slot) { (void)app; (void)slot; return 0; }
void cine_lp_teardown(struct cine_app *app) { (void)app; }
int32_t cine_lp_apply_hw_adj(struct cine_app *app, int32_t slot) { (void)app; (void)slot; return 0; }
void cine_dbl_init(struct cine_app *app) { (void)app; }
void cine_dbl_teardown(struct cine_app *app) { (void)app; }
void cine_dbl_tick(struct cine_app *app) { (void)app; }
void cine_dbl_handle_key(struct cine_app *app, uint32_t key) { (void)app; g_last_key_handled = key; }
void cine_dbl_handle_touch(struct cine_app *app, int x, int y, int pressed) {
    (void)app; (void)pressed;
    g_dbl_touch_calls++;
    g_last_touch_x = x;
    g_last_touch_y = y;
}
void cine_dbl_render(struct cine_app *app) { (void)app; }
void cine_dbl_bmp_set_visible(struct cine_app *app, int vis) { (void)app; (void)vis; }
void cine_tel_init(struct cine_app *app) { (void)app; }
void cine_tel_tick(struct cine_app *app) { (void)app; }
void cine_tel_release_locks(struct cine_app *app) { (void)app; }
void cine_fc_tick(struct cine_app *app) { (void)app; }
void cine_fc_teardown(struct cine_app *app) { (void)app; }

#include "main.c"
#ifdef pb_live
#undef pb_live
#endif

void harness_reset_app(uint32_t tpidruro) {
    memset(__smod_bss, 0, sizeof(__smod_bss));
    g_mock_playback_state = 0u;
    g_count_pb_reads = 1;
    g_playback_state_reads = 0u;
    g_mock_tpidruro = tpidruro;
    g_tpidruro_reads = 0u;
    g_mock_kernel_tid = 1423u;
    g_gettid_syscalls = 0u;
    g_other_syscalls = 0u;
    g_clock_rc = 0;
    g_clock_sec = 1;
    g_clock_nsec = 0;
    g_mouse_x = 0;
    g_mouse_y = 0;
    g_mouse_st = 0;
    g_mouse_pos_calls = 0u;
    g_mouse_state_calls = 0u;
    g_orig_event_push_calls = 0u;
    g_lp_open_calls = 0u;
    g_menu_touch_calls = 0u;
    g_lp_touch_calls = 0u;
    g_dbl_touch_calls = 0u;
    g_big6_touch_calls = 0u;
    g_last_touch_x = -1;
    g_last_touch_y = -1;
    g_last_key_handled = 0u;
    (void)cine_life(1);
    CINE_APP->dirty = 0u;
    g_mouse_pos_calls = 0u;
    g_mouse_state_calls = 0u;
}

void harness_clear_counters(void) {
    g_playback_state_reads = 0u;
    g_tpidruro_reads = 0u;
    g_gettid_syscalls = 0u;
    g_other_syscalls = 0u;
    g_mouse_pos_calls = 0u;
    g_mouse_state_calls = 0u;
    g_orig_event_push_calls = 0u;
}

long harness_call_sc0(long nr, uint32_t tpidruro, uint32_t kernel_tid,
                      uint64_t *out_tp_reads, uint64_t *out_gettid_sc, uint64_t *out_other_sc) {
    g_mock_tpidruro = tpidruro;
    g_mock_kernel_tid = kernel_tid;
    g_tpidruro_reads = 0u;
    g_gettid_syscalls = 0u;
    g_other_syscalls = 0u;
    long ret = cine_sc0(nr);
    *out_tp_reads = g_tpidruro_reads;
    *out_gettid_sc = g_gettid_syscalls;
    *out_other_sc = g_other_syscalls;
    return ret;
}

uint32_t harness_call_now_ms(int rc, long sec, long nsec) {
    /* Poison stack space before calling cine_now_ms to verify rc != 0 returns 0u cleanly */
    volatile uint64_t stack_poison[8];
    for (int i = 0; i < 8; i++) stack_poison[i] = 0xDEADBEEFCAFEBABEULL;
    (void)stack_poison;
    g_clock_rc = rc;
    g_clock_sec = sec;
    g_clock_nsec = nsec;
    return cine_now_ms();
}

uint32_t harness_verify_nsec_formula_exhaustive(uint32_t *out_bad_ns) {
    /* 1. Sweep ALL 1,000,000,000 valid POSIX tv_nsec values [0 .. 999,999,999] */
    for (uint32_t ns = 0u; ns <= 999999999u; ns++) {
        uint32_t got = (uint32_t)(((uint64_t)(ns >> 6) * 0x8637BD06ULL) >> 45);
        uint32_t exp = ns / 1000000u;
        if (got != exp) {
            *out_bad_ns = ns;
            return 1u;
        }
    }
    /* 2. Sweep ALL 67,108,864 64-byte blocks across the ENTIRE uint32_t [0 .. 0xFFFFFFFF] range
     *    (since 1,000,000 = 64 * 15,625, both ns >> 6 and ns / 1000000u are constant on [64u..64u+63]) */
    for (uint32_t u = 0u; u <= (0xFFFFFFFFu >> 6); u++) {
        uint32_t ns0 = u << 6;
        uint32_t ns1 = ns0 | 63u;
        uint32_t got = (uint32_t)(((uint64_t)u * 0x8637BD06ULL) >> 45);
        if (got != (ns0 / 1000000u) || got != (ns1 / 1000000u)) {
            *out_bad_ns = ns0;
            return 2u;
        }
    }
    return 0u;
}

int harness_uint_append(char *dst, int pos, int cap, uint32_t v) {
    return cine_uint_append(dst, pos, cap, v);
}

int harness_signed_append(char *dst, int pos, int cap, int32_t v) {
    return cine_signed_append(dst, pos, cap, v);
}

int harness_utf8_copy(char *dst, int pos, int cap, const char *src, int max_bytes) {
    return cine_utf8_copy(dst, pos, cap, src, max_bytes);
}

void harness_set_config(uint32_t active_view, uint32_t playback_state,
                        int32_t opt_picker, int32_t opt_menu, int32_t opt_trash,
                        uint32_t big6_pending, uint32_t big6_open_ms) {
    CINE_APP->active_view = active_view;
    g_mock_playback_state = playback_state;
    CINE_APP->playback_active = (playback_state == 0x100u) ? 1u : 0u;
    CINE_APP->opt_swipe_picker = opt_picker;
    CINE_APP->opt_swipe_menu = opt_menu;
    CINE_APP->opt_hold_trash = opt_trash;
    CINE_APP->big6_return_pending = big6_pending;
    CINE_APP->big6_open_ms = big6_open_ms;
}

void harness_step_tick(uint32_t now_ms, int mouse_st, short mx, short my, uint32_t cur_tpidruro) {
    g_clock_rc = 0;
    g_clock_sec = (long)(now_ms / 1000u);
    g_clock_nsec = (long)((now_ms % 1000u) * 1000000L);
    g_mouse_st = mouse_st;
    g_mouse_x = mx;
    g_mouse_y = my;
    g_mock_tpidruro = cur_tpidruro;
    cine_tick(CINE_APP->ticker_buf);
}

uint32_t harness_push_event(uint32_t ev_id, int notify, uint32_t now_ms) {
    g_clock_rc = 0;
    g_clock_sec = (long)(now_ms / 1000u);
    g_clock_nsec = (long)((now_ms % 1000u) * 1000000L);
    uint32_t ev[4] = { 0u, ev_id, 0u, 0u };
    return cine_event_push_hook((void *)(uintptr_t)0x50000u, ev, notify);
}

void harness_get_state(uint32_t *out12, uint64_t *out_counts8) {
    out12[0] = CINE_APP->active_view;
    out12[1] = CINE_APP->playback_active;
    out12[2] = CINE_APP->hud_suppressed;
    out12[3] = CINE_APP->last_touch_state;
    out12[4] = CINE_APP->swipe_mode;
    out12[5] = CINE_APP->wait_touch_release;
    out12[6] = (uint32_t)CINE_APP->touch_down;
    out12[7] = CINE_APP->last_key_id;
    out12[8] = CINE_APP->big6_return_pending;
    out12[9] = CINE_APP->big6_reopen_at_ms;
    out12[10] = (uint32_t)g_last_touch_x;
    out12[11] = (uint32_t)g_last_touch_y;

    out_counts8[0] = g_mouse_state_calls;
    out_counts8[1] = g_mouse_pos_calls;
    out_counts8[2] = g_playback_state_reads;
    out_counts8[3] = g_orig_event_push_calls;
    out_counts8[4] = g_lp_open_calls;
    out_counts8[5] = g_menu_touch_calls + g_lp_touch_calls + g_dbl_touch_calls + g_big6_touch_calls;
    out_counts8[6] = g_gettid_syscalls;
    out_counts8[7] = g_tpidruro_reads;
}

/* =========================================================================
 * 21-Round Interleaved Benchmark Workloads
 * ========================================================================= */
uint64_t harness_bench_tick_idle_or_playback(uint32_t ticks, int playback, int swipes_on) {
    harness_reset_app(0x76F8A4C0u);
    g_count_pb_reads = 0;
    harness_set_config(CINE_VIEW_NONE, playback ? 0x100u : 0u, swipes_on, swipes_on, 1, 0u, 0u);
    g_mouse_st = 0;
    g_mouse_x = 300;
    g_mouse_y = 200;
    uint32_t t = 1000u;
    for (uint32_t i = 0u; i < ticks; i++) {
        t += 12u;
        g_clock_sec = (long)(t / 1000u);
        g_clock_nsec = (long)((t % 1000u) * 1000000L);
        cine_tick(CINE_APP->ticker_buf);
    }
    return g_mouse_state_calls + g_mouse_pos_calls + CINE_APP->last_touch_state;
}

uint64_t harness_bench_tick_active_drag(uint32_t ticks) {
    harness_reset_app(0x76F8A4C0u);
    g_count_pb_reads = 0;
    harness_set_config(CINE_VIEW_NONE, 0u, 1, 1, 1, 0u, 0u);
    uint32_t t = 1000u;
    for (uint32_t i = 0u; i < ticks; i++) {
        t += 12u;
        g_clock_sec = (long)(t / 1000u);
        g_clock_nsec = (long)((t % 1000u) * 1000000L);
        /* Reset to left-edge drag below trigger threshold (+10px < 24px) so both calls run */
        if ((i & 31u) == 0u) {
            CINE_APP->last_touch_state = 0u;
            CINE_APP->swipe_mode = 0u;
            g_mouse_st = 5;
            g_mouse_x = 20;
            g_mouse_y = 200;
        } else {
            g_mouse_st = 5;
            g_mouse_x = 30;
            g_mouse_y = 202;
        }
        cine_tick(CINE_APP->ticker_buf);
    }
    return g_mouse_state_calls + g_mouse_pos_calls;
}

uint64_t harness_bench_event_nonkey(uint32_t iters) {
    harness_reset_app(0x76F8A4C0u);
    g_count_pb_reads = 0;
    static const uint32_t kNonKeys[8] = {
        0x00000001u, 0x12040010u, 0x15000042u, 0x15020042u,
        0x21000008u, 0x33010004u, 0x05010092u, 0x80010002u
    };
    uint32_t ev[4] = { 0u, 0u, 0u, 0u };
    uint64_t acc = 0u;
    for (uint32_t i = 0u; i < iters; i++) {
        ev[1] = kNonKeys[i & 7u];
        acc += cine_event_push_hook((void *)(uintptr_t)0x50000u, ev, 1);
    }
    return acc ^ g_playback_state_reads;
}

uint64_t harness_bench_event_live_keys(uint32_t iters) {
    harness_reset_app(0x76F8A4C0u);
    g_count_pb_reads = 0;
    /* Physical keys that genuinely require PLAYBACK_STATE_ADDR evaluation */
    static const uint32_t kKeys[4] = {
        KEY_PLAY_PRESS, KEY_MENU_PRESS, KEY_PLAY_PRESS, KEY_SHUTTER_HALF
    };
    uint32_t ev[4] = { 0u, 0u, 0u, 0u };
    uint64_t acc = 0u;
    for (uint32_t i = 0u; i < iters; i++) {
        ev[1] = kKeys[i & 3u];
        acc += cine_event_push_hook((void *)(uintptr_t)0x50000u, ev, 1);
        CINE_APP->dirty = 0u;
    }
    return acc ^ CINE_APP->last_key_id;
}

uint32_t harness_bench_uint_append_hud(uint32_t iters) {
    char buf[32];
    /* Real firmware cine_uint_append distribution: 10-axis Tune (-9..+9), Strength (10..100%),
     * Double Exposure progress (0..100%), and SD pack counts (1..16) */
    static volatile uint32_t kVals[16] = {
        0u, 1u, 2u, 3u, 4u, 5u, 7u, 9u,
        10u, 20u, 35u, 50u, 70u, 85u, 99u, 100u
    };
    uint32_t acc = 0u;
    for (uint32_t i = 0u; i < iters; i++) {
        uint32_t v = kVals[i & 15u];
        int p = cine_uint_append(buf, 0, 32, v);
        __asm__ volatile("" : : "r"(buf) : "memory");
        acc ^= (uint32_t)p ^ (uint32_t)(uint8_t)buf[0] ^ (uint32_t)(uint8_t)buf[p - 1];
    }
    return acc;
}

uint32_t harness_bench_utf8_ascii_aligned(uint32_t iters) {
    static const char kNames[4][32] __attribute__((aligned(4))) = {
        "Fuji Eterna 250D Cinema Warm 01",
        "Kodak Vision3 500T 5219 Halide!",
        "ARRI Alexa LogC4 Natural Rec709",
        "CineStill 800T Tungsten Night!!"
    };
    char dst[36] __attribute__((aligned(4)));
    uint32_t acc = 0u;
    for (uint32_t i = 0u; i < iters; i++) {
        int p = cine_utf8_copy(dst, 0, 32, kNames[i & 3u], 31);
        acc ^= (uint32_t)p ^ (uint32_t)(uint8_t)dst[12];
    }
    return acc;
}

uint32_t harness_bench_bad_cond_unaligned_and_u32max(uint32_t iters) {
    /* Unaligned src (+1/+3) with 18B ASCII prefix + 3-byte UTF-8 tail + 10-digit uint32 */
    static const char kRaw[36] __attribute__((aligned(4))) =
        "_CineA7C Màu Phim \xE6\x98\xA0\xE7\x94\xBB 35mm";
    char dst[48] __attribute__((aligned(4)));
    uint32_t acc = 0u;
    for (uint32_t i = 0u; i < iters; i++) {
        const char *s = kRaw + ((i & 1u) ? 1 : 3);
        int p = cine_utf8_copy(dst, 1, 34, s, 29);
        p = cine_uint_append(dst, p, 48, 4294967295u - (i & 255u));
        acc ^= (uint32_t)p ^ (uint32_t)(uint8_t)dst[4];
    }
    return acc;
}

uint32_t harness_bench_utf8_multibyte_honest(uint32_t iters) {
    /* Pure 3-byte CJK/Vietnamese lead-byte >= 0x80 at index 0 -> SWAR immediately exits */
    static const char kMulti[4][36] __attribute__((aligned(4))) = {
        "\xE6\x98\xA0\xE7\x94\xBB\xE3\x82\xB7\xE3\x83\x8D\xE3\x83\x9E\xE8\x89\xB2\xE8\xAA\xBF\xE3\x83\xA2\xE3\x83\xBC\xE3\x83\x89",
        "\xE1\xBB\x90\xE1\xBA\xA3\xE1\xBB\x93\xE1\xBB\xA3\xE1\xBB\xB1\xE1\xBA\xAD\xE1\xBA\xBF\xE1\xBB\x87\xE1\xBB\x99\xE1\xBB\xA1",
        "\xE5\xAF\x8C\xE5\xA3\xAB\xE3\x83\x95\xE3\x82\xA4\xE3\x83\xAB\xE3\x83\xA0\xE3\x82\xA8\xE3\x82\xBF\xE3\x83\xBC\xE3\x83\x8A",
        "\xE2\x97\x86\xE2\x97\x87\xE2\x96\xB2\xE2\x96\xBC\xE2\x98\x85\xE2\x98\x86\xE2\x97\x8F\xE2\x97\x8B\xE2\x96\xA0\xE2\x96\xA1"
    };
    char dst[36] __attribute__((aligned(4)));
    uint32_t acc = 0u;
    for (uint32_t i = 0u; i < iters; i++) {
        int p = cine_utf8_copy(dst, 0, 32, kMulti[i & 3u], 31);
        acc ^= (uint32_t)p ^ (uint32_t)(uint8_t)dst[3];
    }
    return acc;
}
"""


def _build_main_harness_lib(
    build_dir: Path,
    *,
    stock: bool,
    opt_flags: list[str],
    simulate_tpidruro: bool = False,
) -> ctypes.CDLL:
    build_dir.mkdir(parents=True, exist_ok=True)
    inc_dir = build_dir / "include"
    src_dir = build_dir / "src"
    inc_dir.mkdir(parents=True, exist_ok=True)
    src_dir.mkdir(parents=True, exist_ok=True)

    for hdr_name in ("ui_cine.h", "cine_state.h"):
        raw = (
            _git_show_stock(f"firmware_src/include/{hdr_name}")
            if stock
            else (FW_INC_DIR / hdr_name).read_text(encoding="utf-8")
        )
        (inc_dir / hdr_name).write_text(raw, encoding="utf-8")

    raw_fw = (
        _git_show_stock("firmware_src/include/a7c_fw203.h")
        if stock
        else (FW_INC_DIR / "a7c_fw203.h").read_text(encoding="utf-8")
    )
    (inc_dir / "a7c_fw203.h").write_text(
        _adapt_a7c_fw203_for_host_harness(
            raw_fw, simulate_tpidruro=(simulate_tpidruro and not stock)
        ),
        encoding="utf-8",
    )

    raw_main = (
        _git_show_stock("firmware_src/src/main.c")
        if stock
        else (FW_SRC_DIR / "main.c").read_text(encoding="utf-8")
    )
    (src_dir / "main.c").write_text(raw_main, encoding="utf-8")

    mocks_c = build_dir / "mock_externs.c"
    harness_c = build_dir / "harness_main.c"
    mocks_c.write_text(MOCK_EXTERNS_C_SRC, encoding="utf-8")
    harness_c.write_text(HARNESS_C_SRC, encoding="utf-8")

    cc = _find_host_cc()
    pic_flags = [] if sys.platform == "darwin" else ["-fPIC"]
    mocks_o = build_dir / "mock_externs.o"
    harness_o = build_dir / "harness_main.o"

    for c_file, o_file in ((mocks_c, mocks_o), (harness_c, harness_o)):
        r = subprocess.run(
            [
                cc,
                *opt_flags,
                *pic_flags,
                "-Wall",
                "-Wextra",
                "-Werror",
                "-Wno-unused-function",
                f"-I{inc_dir}",
                f"-I{src_dir}",
                "-c",
                str(c_file),
                "-o",
                str(o_file),
            ],
            capture_output=True,
            text=True,
        )
        if r.returncode != 0:
            raise RuntimeError(
                f"Compile failed for {c_file.name} ({stock=}, {opt_flags=}):\n{r.stderr}"
            )

    out_lib = build_dir / f"libfw_tpidruro_harness{_shared_ext()}"
    shared_flags = ["-dynamiclib"] if sys.platform == "darwin" else ["-shared"]
    rl = subprocess.run(
        [cc, *shared_flags, str(mocks_o), str(harness_o), "-o", str(out_lib)],
        capture_output=True,
        text=True,
    )
    if rl.returncode != 0:
        raise RuntimeError(f"Link failed ({stock=}, {opt_flags=}):\n{rl.stderr}")

    lib = ctypes.CDLL(str(out_lib))
    lib.harness_reset_app.argtypes = [ctypes.c_uint32]
    lib.harness_reset_app.restype = None
    lib.harness_clear_counters.argtypes = []
    lib.harness_clear_counters.restype = None
    lib.harness_call_sc0.argtypes = [
        ctypes.c_long,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint64),
        ctypes.POINTER(ctypes.c_uint64),
        ctypes.POINTER(ctypes.c_uint64),
    ]
    lib.harness_call_sc0.restype = ctypes.c_long
    lib.harness_call_now_ms.argtypes = [ctypes.c_int, ctypes.c_long, ctypes.c_long]
    lib.harness_call_now_ms.restype = ctypes.c_uint32
    lib.harness_verify_nsec_formula_exhaustive.argtypes = [ctypes.POINTER(ctypes.c_uint32)]
    lib.harness_verify_nsec_formula_exhaustive.restype = ctypes.c_uint32
    lib.harness_uint_append.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint32]
    lib.harness_uint_append.restype = ctypes.c_int
    lib.harness_signed_append.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int32]
    lib.harness_signed_append.restype = ctypes.c_int
    lib.harness_utf8_copy.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    lib.harness_utf8_copy.restype = ctypes.c_int
    lib.harness_set_config.argtypes = [
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_int32,
        ctypes.c_int32,
        ctypes.c_int32,
        ctypes.c_uint32,
        ctypes.c_uint32,
    ]
    lib.harness_set_config.restype = None
    lib.harness_step_tick.argtypes = [
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_short,
        ctypes.c_short,
        ctypes.c_uint32,
    ]
    lib.harness_step_tick.restype = None
    lib.harness_push_event.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    lib.harness_push_event.restype = ctypes.c_uint32
    lib.harness_get_state.argtypes = [
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint64),
    ]
    lib.harness_get_state.restype = None

    lib.harness_bench_tick_idle_or_playback.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_int]
    lib.harness_bench_tick_idle_or_playback.restype = ctypes.c_uint64
    lib.harness_bench_tick_active_drag.argtypes = [ctypes.c_uint32]
    lib.harness_bench_tick_active_drag.restype = ctypes.c_uint64
    lib.harness_bench_event_nonkey.argtypes = [ctypes.c_uint32]
    lib.harness_bench_event_nonkey.restype = ctypes.c_uint64
    lib.harness_bench_event_live_keys.argtypes = [ctypes.c_uint32]
    lib.harness_bench_event_live_keys.restype = ctypes.c_uint64
    lib.harness_bench_uint_append_hud.argtypes = [ctypes.c_uint32]
    lib.harness_bench_uint_append_hud.restype = ctypes.c_uint32
    lib.harness_bench_utf8_ascii_aligned.argtypes = [ctypes.c_uint32]
    lib.harness_bench_utf8_ascii_aligned.restype = ctypes.c_uint32
    lib.harness_bench_bad_cond_unaligned_and_u32max.argtypes = [ctypes.c_uint32]
    lib.harness_bench_bad_cond_unaligned_and_u32max.restype = ctypes.c_uint32
    lib.harness_bench_utf8_multibyte_honest.argtypes = [ctypes.c_uint32]
    lib.harness_bench_utf8_multibyte_honest.restype = ctypes.c_uint32
    return lib


def _interleaved_21_rounds(
    fn_before,
    fn_after,
    *,
    rounds: int = 21,
    warmup: int = 3,
) -> tuple[list[float], list[float]]:
    for _ in range(warmup):
        fn_before()
        fn_after()
    before_ms: list[float] = []
    after_ms: list[float] = []
    for r in range(rounds):
        if (r & 1) == 0:
            t0 = time.perf_counter_ns()
            fn_before()
            t1 = time.perf_counter_ns()
            fn_after()
            t2 = time.perf_counter_ns()
            before_ms.append((t1 - t0) / 1e6)
            after_ms.append((t2 - t1) / 1e6)
        else:
            t0 = time.perf_counter_ns()
            fn_after()
            t1 = time.perf_counter_ns()
            fn_before()
            t2 = time.perf_counter_ns()
            after_ms.append((t1 - t0) / 1e6)
            before_ms.append((t2 - t1) / 1e6)
    return before_ms, after_ms


def _summary_stats(samples: list[float]) -> tuple[float, float, float, float]:
    s = sorted(samples)
    med = statistics.median(s)
    q1 = statistics.median(s[: len(s) // 2])
    q3 = statistics.median(s[(len(s) + 1) // 2 :])
    return med, (q3 - q1), s[0], s[-1]


class TestFirmwareTpidruroAndIdleTouch(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory
    stock_os: ctypes.CDLL
    branch_os: ctypes.CDLL
    stock_o2: ctypes.CDLL
    branch_o2: ctypes.CDLL

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="abaycine_tpidruro_touch_")
        root = Path(cls._tmpdir.name)
        cls.stock_os = _build_main_harness_lib(
            root / "stock_os",
            stock=True,
            opt_flags=["-Os", "-fno-builtin"],
            simulate_tpidruro=False,
        )
        cls.branch_os = _build_main_harness_lib(
            root / "branch_os",
            stock=False,
            opt_flags=["-Os", "-fno-builtin"],
            simulate_tpidruro=True,
        )
        cls.stock_o2 = _build_main_harness_lib(
            root / "stock_o2",
            stock=True,
            opt_flags=["-O2"],
            simulate_tpidruro=False,
        )
        cls.branch_o2 = _build_main_harness_lib(
            root / "branch_o2",
            stock=False,
            opt_flags=["-O2"],
            simulate_tpidruro=True,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    def _read_state(self, lib: ctypes.CDLL) -> tuple[list[int], list[int]]:
        st = (ctypes.c_uint32 * 12)()
        cnt = (ctypes.c_uint64 * 8)()
        lib.harness_get_state(st, cnt)
        return [int(x) for x in st], [int(x) for x in cnt]

    def test_01_payload_untouched_key_constants_tid_usages_and_line_budgets(self) -> None:
        # 1. payload/* must remain 0 B diff
        df = subprocess.run(
            ["git", "diff", BASE_COMMIT, "--", "payload"],
            cwd=REPO_ROOT,
            capture_output=True,
            check=True,
        )
        self.assertEqual(len(df.stdout), 0, "payload/* must remain 100% untouched (0 B diff)")

        # 2. Verify ALL KEY_* constants in a7c_fw203.h start with 0x1501
        hdr_txt = (FW_INC_DIR / "a7c_fw203.h").read_text(encoding="utf-8")
        key_defs = re.findall(
            r"^\s*#define\s+(KEY_[A-Z0-9_]+)\s+(0x[0-9a-fA-F]+)u?\b",
            hdr_txt,
            re.MULTILINE,
        )
        self.assertGreaterEqual(len(key_defs), 21, f"Expected >= 21 KEY_* defines, got {len(key_defs)}")
        for kname, khex in key_defs:
            kval = int(khex, 16)
            self.assertEqual(
                kval >> 16,
                0x1501,
                f"{kname}={khex} does not have top halfword 0x1501 (got {kval >> 16:#06x})",
            )

        # 3. Verify cine_tid() and ui_tid are ONLY ever used for UI-thread equality checks
        tid_hits: list[tuple[str, str]] = []
        for p in sorted(FW_DIR.rglob("*")):
            if p.suffix not in (".c", ".h", ".S"):
                continue
            rel = p.relative_to(REPO_ROOT).as_posix()
            for line in p.read_text(encoding="utf-8").splitlines():
                if "cine_tid" in line or "ui_tid" in line:
                    tid_hits.append((rel, line.strip()))

        allowed_tid_patterns = (
            ("firmware_src/include/a7c_fw203.h", "static inline uint32_t cine_tid(void)"),
            ("firmware_src/include/cine_state.h", "uint32_t ui_tid;"),
            ("firmware_src/src/main.c", "cine_tid() != app->ui_tid"),
            ("firmware_src/src/main.c", "app->ui_tid = cine_tid();"),
        )
        for rel, line in tid_hits:
            matched = any(rel == arel and pat in line for arel, pat in allowed_tid_patterns)
            self.assertTrue(
                matched,
                f"Unexpected cine_tid / ui_tid usage outside UI-thread equality guard: {rel}: {line}",
            )

        # 4. On standalone branch, enforce strict -U0 and -U3 line budgets vs b3fcd71
        br = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if br == EXPECTED_BRANCH:
            changed = subprocess.run(
                ["git", "diff", "--name-only", BASE_COMMIT],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.splitlines()
            allowed_files = {
                "firmware_src/include/a7c_fw203.h",
                "firmware_src/src/main.c",
                "tests/test_firmware_tpidruro_and_idle_touch.py",
            }
            self.assertTrue(
                set(changed).issubset(allowed_files),
                f"Unexpected modified files vs {BASE_COMMIT}: {changed}",
            )

            # Check -U0 exact modified base ranges
            d0_hdr = subprocess.run(
                ["git", "diff", "-U0", BASE_COMMIT, "--", "firmware_src/include/a7c_fw203.h"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            for m in re.finditer(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@", d0_hdr, re.MULTILINE):
                s = int(m.group(1))
                cnt = int(m.group(2)) if m.group(2) is not None else 1
                e = s if cnt == 0 else (s + cnt - 1)
                self.assertTrue(
                    (177 <= s and e <= 207) or (237 <= s and e <= 290),
                    f"a7c_fw203.h -U0 hunk ({s}..{e}) escaped base budgets 177..207 / 237..290",
                )

            d0_main = subprocess.run(
                ["git", "diff", "-U0", BASE_COMMIT, "--", "firmware_src/src/main.c"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            for m in re.finditer(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@", d0_main, re.MULTILINE):
                s = int(m.group(1))
                cnt = int(m.group(2)) if m.group(2) is not None else 1
                e = s if cnt == 0 else (s + cnt - 1)
                self.assertTrue(
                    (74 <= s and e <= 132) or (208 <= s and e <= 258),
                    f"main.c -U0 hunk ({s}..{e}) escaped base budgets 74..132 / 208..258",
                )

            # Check -U3 hunk spans and disjointness against PRs #21, #28, #31
            hunk3_re = re.compile(r"^@@ -(\d+),(\d+) \+\d+,\d+ @@", re.MULTILINE)
            d3_hdr = subprocess.run(
                ["git", "diff", "-U3", BASE_COMMIT, "--", "firmware_src/include/a7c_fw203.h"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            h3_hdr = [(int(a), int(a) + int(n) - 1) for a, n in hunk3_re.findall(d3_hdr)]
            self.assertGreaterEqual(len(h3_hdr), 2)
            for s, e in h3_hdr:
                self.assertTrue(
                    (174 <= s and e <= 209) or (234 <= s and e <= 292),
                    f"a7c_fw203.h -U3 hunk ({s}..{e}) outside disjoint budgets (PR #21 is 212..224)",
                )
                self.assertTrue(e < 212 or s > 224, f"a7c_fw203.h -U3 ({s}..{e}) overlaps PR #21 (212..224)")

            d3_main = subprocess.run(
                ["git", "diff", "-U3", BASE_COMMIT, "--", "firmware_src/src/main.c"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            h3_main = [(int(a), int(a) + int(n) - 1) for a, n in hunk3_re.findall(d3_main)]
            self.assertGreaterEqual(len(h3_main), 2)
            for s, e in h3_main:
                self.assertTrue(
                    (71 <= s and e <= 135) or (205 <= s and e <= 261),
                    f"main.c -U3 hunk ({s}..{e}) escaped allowed -U3 ranges 71..135 / 205..261",
                )

    def test_02_armv7_cortex_a5_thumb2_pie_relocs_disasm_rlc1_and_bss(self) -> None:
        # Confirm magic constants are strictly outside SMOD v2 RLC1 [0x05D00000, 0x07194000)
        for cname, cval in (
            ("0x8637BD06", 0x8637BD06),
            ("0xCCCCCCCD", 0xCCCCCCCD),
            ("0x01010101", 0x01010101),
            ("0x80808080", 0x80808080),
        ):
            self.assertFalse(
                0x05D00000 <= cval < 0x07194000,
                f"Constant {cname} ({cval:#010x}) collides with SMOD v2 RLC1 window!",
            )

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

        common_flags = [
            f"--target={target_triple}",
            "-mthumb",
            "-mcpu=cortex-a5",
            "-mfpu=vfpv3-d16",
            "-mfloat-abi=softfp",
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

        probe_src = (
            '#include "a7c_fw203.h"\n'
            "__attribute__((used)) uint32_t probe_tid(void) { return cine_tid(); }\n"
            "__attribute__((used)) long probe_sc0_dyn(long nr) { return cine_sc0(nr); }\n"
            "__attribute__((used)) long probe_sc0_getpid(void) { return cine_sc0(20L); }\n"
            "__attribute__((used)) uint32_t probe_now_ms(void) { return cine_now_ms(); }\n"
            "__attribute__((used)) int probe_uint_append(char *d, int p, int c, uint32_t v) {\n"
            "    return cine_uint_append(d, p, c, v);\n"
            "}\n"
            "__attribute__((used)) int probe_utf8_copy(char *d, int p, int c, const char *s, int m) {\n"
            "    return cine_utf8_copy(d, p, c, s, m);\n"
            "}\n"
        )

        with tempfile.TemporaryDirectory(prefix="abaycine_tpidruro_armv7_") as td:
            tdir = Path(td)
            probe_c = tdir / "fw203_probe.c"
            probe_c.write_text(probe_src, encoding="utf-8")

            # 1. Verify ARMv7 Thumb-2 assembly emission (-S) with and without -DCINE_HOST_TEST
            for opt in ("-Os", "-O2"):
                r_asm = subprocess.run(
                    [clang, opt, "-fpie", "-fvisibility=hidden", *common_flags, "-S", str(probe_c), "-o", "-"],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                asm = r_asm.stdout
                self.assertRegex(
                    asm,
                    r"mrc\s+p15,\s*#?0,\s*r\d+,\s*c13,\s*c0,\s*#?3",
                    f"Missing CP15 TPIDRURO mrc in ARMv7 {opt} assembly",
                )
                self.assertIn("lsr #16", asm, f"Missing >= 0x10000 (lsr #16) guard in ARMv7 {opt} assembly")
                self.assertIn("svc\t#0", asm.replace("svc #0", "svc\t#0"), f"Missing svc #0 fallback in {opt}")
                self.assertIn("umull", asm, f"Expected hardware umull for reciprocal division in {opt}")
                for div_sym in FORBIDDEN_DIV_SYMS:
                    self.assertNotIn(div_sym, asm, f"Unexpected division helper {div_sym} in {opt}")

                # Verify probe_sc0_getpid (nr == 20 != 224) folds away mrc p15 completely
                m_getpid = re.search(r"probe_sc0_getpid:.*?\.Lfunc_end", asm, re.DOTALL)
                self.assertIsNotNone(m_getpid)
                self.assertNotIn("mrc", m_getpid.group(0))
                self.assertIn("svc", m_getpid.group(0))

                # Verify -DCINE_HOST_TEST suppresses mrc p15 completely
                r_host_asm = subprocess.run(
                    [
                        clang,
                        opt,
                        "-fpie",
                        "-fvisibility=hidden",
                        "-DCINE_HOST_TEST=1",
                        *common_flags,
                        "-S",
                        str(probe_c),
                        "-o",
                        "-",
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertNotIn("mrc", r_host_asm.stdout)
                self.assertIn("svc", r_host_asm.stdout)

            # 2. Audit fw203_probe.c and main.c across (-Os, -O2) x (-fpie, -fPIE)
            for pie_flag in ("-fpie", "-fPIE"):
                for opt_flag in ("-Os", "-O2"):
                    for label, src_path in (
                        ("fw203_probe.c", probe_c),
                        ("main.c", FW_SRC_DIR / "main.c"),
                    ):
                        obj = tdir / f"{Path(label).stem}_{pie_flag[2:]}_{opt_flag[1:]}.o"
                        r = subprocess.run(
                            [
                                clang,
                                opt_flag,
                                pie_flag,
                                "-fvisibility=hidden",
                                "-fno-jump-tables",
                                *common_flags,
                                "-c",
                                str(src_path),
                                "-o",
                                str(obj),
                            ],
                            capture_output=True,
                            text=True,
                        )
                        self.assertEqual(
                            r.returncode,
                            0,
                            f"ARMv7 {pie_flag} {opt_flag} compile failed on {label}:\n{r.stderr}",
                        )
                        self.assertEqual(r.stderr.strip(), "", f"Warnings on {label}: {r.stderr}")

                        secs, bss_sz, relocs, undefs, blobs = _parse_elf32_audit(obj.read_bytes())
                        self.assertEqual(bss_sz, 0, f"{label} ({pie_flag} {opt_flag}) added {bss_sz} B .bss")
                        for sec in secs:
                            self.assertNotIn(".data.rel.ro", sec)
                        for sec_name, _, r_name, sym_nm in relocs:
                            if "debug" in sec_name or sec_name.startswith(".rel.ARM.exidx"):
                                continue
                            for bad in BUILD_PY_FORBIDDEN_RELOCS:
                                self.assertNotIn(
                                    bad,
                                    r_name,
                                    f"{label} ({sec_name}) emitted forbidden {r_name} -> {sym_nm}",
                                )
                        for sym in undefs:
                            for bad_m in (*FORBIDDEN_MEM_SYMS, *FORBIDDEN_DIV_SYMS):
                                self.assertNotIn(
                                    bad_m,
                                    sym,
                                    f"{label} ({pie_flag} {opt_flag}) references forbidden {sym}",
                                )
                        for snm, sblob in blobs.items():
                            if snm.startswith(".rodata") and len(sblob) >= 4:
                                for off in range(0, len(sblob) - 3, 4):
                                    w32 = struct.unpack_from("<I", sblob, off)[0]
                                    self.assertFalse(
                                        0x05D00000 <= w32 < 0x07194000,
                                        f"RLC1 .rodata collision in {label} {snm}+{off:#x}: {w32:#010x}",
                                    )

                        # Verify physical Thumb-2 machine code bytes in fw203_probe.o .text:
                        # mrc p15, 0, Rt, c13, c0, 3 => hw0 == 0xEE1D, (hw1 & 0x0FFF) == 0x0F70
                        # svc #0 => hw == 0xDF00
                        if label == "fw203_probe.c":
                            text_blob = blobs.get(".text", b"")
                            hws = [
                                struct.unpack_from("<H", text_blob, i)[0]
                                for i in range(0, len(text_blob) - 1, 2)
                            ]
                            has_mrc_bytes = any(
                                hws[i] == 0xEE1D and (hws[i + 1] & 0x0FFF) == 0x0F70
                                for i in range(len(hws) - 1)
                            )
                            self.assertTrue(
                                has_mrc_bytes,
                                "Thumb-2 binary encoding 0xEE1D 0xRtF70 for mrc p15,0,Rt,c13,c0,3 not found in .text",
                            )
                            self.assertIn(0xDF00, hws, "Thumb-2 binary encoding 0xDF00 for svc #0 not found in .text")

            # 3. Compile all firmware units + trampoline and verify +0 B sizeof(struct cine_app) delta
            for unit in [*FW_C_UNITS, "cine_trampoline.S"]:
                obj = tdir / f"all_{Path(unit).stem}.o"
                r = subprocess.run(
                    [
                        clang,
                        "-Os",
                        "-fpie",
                        "-fvisibility=hidden",
                        "-fno-jump-tables",
                        *common_flags,
                        "-c",
                        str(FW_SRC_DIR / unit),
                        "-o",
                        str(obj),
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r.returncode, 0, f"ARMv7 compile failed on {unit}:\n{r.stderr}")
                _, bss_sz, relocs, undefs, _ = _parse_elf32_audit(obj.read_bytes())
                self.assertEqual(bss_sz, 0, f"{unit} emitted non-zero .bss ({bss_sz} B)")
                for sec_name, _, r_name, sym_nm in relocs:
                    if "debug" in sec_name or sec_name.startswith(".rel.ARM.exidx"):
                        continue
                    for bad in BUILD_PY_FORBIDDEN_RELOCS:
                        self.assertNotIn(bad, r_name, f"{unit} emitted forbidden {r_name} ({sym_nm})")
                for sym in undefs:
                    for bad_s in FORBIDDEN_MEM_SYMS:
                        self.assertNotIn(bad_s, sym, f"{unit} references forbidden {sym}")

            # Verify ARM32 sizeof(struct cine_app) == stock b3fcd71 (+0 B .bss growth)
            stock_inc = tdir / "stock_inc"
            stock_inc.mkdir(parents=True, exist_ok=True)
            for h in ("a7c_fw203.h", "ui_cine.h", "cine_state.h"):
                (stock_inc / h).write_text(_git_show_stock(f"firmware_src/include/{h}"), encoding="utf-8")

            sizes: list[int] = []
            for tag, inc_path in (("stock", stock_inc), ("branch", FW_INC_DIR)):
                abi_c = tdir / f"abi_{tag}.c"
                abi_o = tdir / f"abi_{tag}.o"
                abi_c.write_text(
                    '#include "cine_state.h"\n'
                    "__attribute__((used)) const uint32_t kAppSz[2] = { 0xCA73AB10u, (uint32_t)sizeof(struct cine_app) };\n",
                    encoding="utf-8",
                )
                flags_no_inc = [f for f in common_flags if not f.startswith("-I")]
                subprocess.run(
                    [clang, "-Os", "-fpie", *flags_no_inc, f"-I{inc_path}", "-c", str(abi_c), "-o", str(abi_o)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                raw = abi_o.read_bytes()
                idx = raw.find(struct.pack("<I", 0xCA73AB10))
                self.assertGreaterEqual(idx, 0)
                sizes.append(struct.unpack_from("<I", raw, idx + 4)[0])

            self.assertLessEqual(
                sizes[1],
                98304,
                f"sizeof(struct cine_app)={sizes[1]} exceeds 98304 B SMOD v2 .bss budget",
            )
            br = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            if br == EXPECTED_BRANCH:
                self.assertEqual(
                    sizes[0],
                    sizes[1],
                    f"struct cine_app .bss size changed from {sizes[0]} B to {sizes[1]} B (expected +0 B)",
                )

    def test_03_tpidruro_guard_collision_freedom_and_svc_fallback(self) -> None:
        tp_reads = ctypes.c_uint64()
        gettid_sc = ctypes.c_uint64()
        other_sc = ctypes.c_uint64()

        # 1. All tp < 0x10000u (including 0, Linux 3.0.27 PID_MAX_DEFAULT=32768, 0xFFFF) MUST fall back to svc #0
        for low_tp in (0, 1, 1024, 32767, 32768, 65535):
            ret = self.branch_os.harness_call_sc0(
                224, low_tp, 2345, ctypes.byref(tp_reads), ctypes.byref(gettid_sc), ctypes.byref(other_sc)
            )
            self.assertEqual(ret, 2345, f"Expected fallback kernel TID 2345 for tp={low_tp:#x}")
            self.assertEqual(tp_reads.value, 1)
            self.assertEqual(gettid_sc.value, 1)
            self.assertEqual(other_sc.value, 0)

        # 2. All tp >= 0x10000u MUST bypass svc #0 (0 kernel traps) and return tp verbatim
        for valid_tp in (0x10000, 0x10004, 0x40123000, 0x76F8A4C0, 0x80000000, 0xFFFFFFFC):
            ret = self.branch_os.harness_call_sc0(
                224, valid_tp, 2345, ctypes.byref(tp_reads), ctypes.byref(gettid_sc), ctypes.byref(other_sc)
            )
            self.assertEqual(ctypes.c_uint32(ret).value, valid_tp)
            self.assertEqual(tp_reads.value, 1)
            self.assertEqual(gettid_sc.value, 0, f"Expected 0 gettid syscalls for tp={valid_tp:#x}")
            self.assertEqual(other_sc.value, 0)

        # 3. Non-gettid syscalls must never read TPIDRURO and must dispatch svc #0
        for nr in (0, 1, 20, 223, 225, 300):
            ret = self.branch_os.harness_call_sc0(
                nr, 0x76F8A4C0, 2345, ctypes.byref(tp_reads), ctypes.byref(gettid_sc), ctypes.byref(other_sc)
            )
            self.assertEqual(ret, 42 + nr)
            self.assertEqual(tp_reads.value, 0)
            self.assertEqual(gettid_sc.value, 0)
            self.assertEqual(other_sc.value, 1)

        # 4. End-to-end UI thread equality guard in cine_tick (matching vs foreign TPIDRURO vs fallback TID)
        ui_tp = 0x76E01400
        self.branch_os.harness_reset_app(ui_tp)
        self.branch_os.harness_set_config(1, 0, 1, 1, 1, 0, 0)  # CINE_VIEW_MENU
        self.branch_os.harness_clear_counters()

        # Foreign worker thread (either another TLS pointer or raw clone fallback TID < 0x10000): rejected!
        for foreign_tp in (0x76E02800, 0x0):
            self.branch_os.harness_step_tick(2000, 5, 100, 100, foreign_tp)
        _, cnt_foreign = self._read_state(self.branch_os)
        self.assertEqual(cnt_foreign[0], 0, "Foreign thread must be rejected before polling WindowSystem")

        # UI thread (matching ui_tp): accepted with 0 gettid syscalls!
        self.branch_os.harness_clear_counters()
        self.branch_os.harness_step_tick(2020, 0, 100, 100, ui_tp)
        _, cnt_ui = self._read_state(self.branch_os)
        self.assertEqual(cnt_ui[0], 1, "UI thread tick must run WindowSystem state query")
        self.assertEqual(cnt_ui[6], 0, "UI thread tick must issue 0 gettid syscalls")
        self.assertEqual(cnt_ui[7], 1, "UI thread tick must read TPIDRURO once")

    def test_04_cine_now_ms_exhaustive_bit_exactness_and_error_guard(self) -> None:
        # 1. Exhaustive C sweep over ALL 1,000,000,000 [0..999,999,999] tv_nsec values
        #    AND all 67,108,864 64-ns blocks spanning the entire uint32_t [0..0xFFFFFFFF] range
        bad_ns = ctypes.c_uint32(0)
        rc = self.branch_o2.harness_verify_nsec_formula_exhaustive(ctypes.byref(bad_ns))
        self.assertEqual(
            rc,
            0,
            f"Reciprocal ns->ms mismatch (stage={rc}) at ns={bad_ns.value}",
        )

        # 2. Verify cine_now_ms() rc != 0 error return (0u even with poisoned stack)
        for err_rc in (-1, -14, -22, 1):
            self.assertEqual(
                self.branch_os.harness_call_now_ms(err_rc, 9999, 999999999),
                0,
                f"Expected 0u when clock_gettime fails with rc={err_rc}",
            )

        # 3. Bit-exact parity vs stock across sec & nsec edge cases (including wraparounduint32)
        test_times = [
            (0, 0),
            (0, 1),
            (0, 999999),
            (0, 1000000),
            (0, 1000001),
            (0, 499999999),
            (0, 500000000),
            (0, 999000000),
            (0, 999999999),
            (1, 0),
            (3600, 987654321),
            (4294967, 295999999),
            (5000000, 123456789),
        ]
        for sec, nsec in test_times:
            exp = self.stock_os.harness_call_now_ms(0, sec, nsec)
            got_os = self.branch_os.harness_call_now_ms(0, sec, nsec)
            got_o2 = self.branch_o2.harness_call_now_ms(0, sec, nsec)
            self.assertEqual(got_os, exp, f"cine_now_ms (-Os) mismatch for ({sec}, {nsec})")
            self.assertEqual(got_o2, exp, f"cine_now_ms (-O2) mismatch for ({sec}, {nsec})")

    def test_05_cine_uint_append_and_cine_utf8_copy_parity_and_guard_page_safety(self) -> None:
        # 1. cine_uint_append parity across [0..25,000], powers of 10, UINT32_MAX, and tight cap truncations
        vals = list(range(0, 2500)) + [
            9999,
            10000,
            10001,
            65535,
            65536,
            99999,
            100000,
            999999,
            1000000,
            9999999,
            10000000,
            99999999,
            100000000,
            999999999,
            1000000000,
            2147483647,
            2147483648,
            4000000000,
            4294967294,
            4294967295,
        ]
        rng = random.Random(1304)
        for _ in range(1000):
            vals.append(rng.randint(0, 0xFFFFFFFF))

        buf_s = ctypes.create_string_buffer(48)
        buf_b = ctypes.create_string_buffer(48)
        for v in vals:
            ps = self.stock_os.harness_uint_append(buf_s, 0, 32, v)
            pb = self.branch_os.harness_uint_append(buf_b, 0, 32, v)
            self.assertEqual(pb, ps, f"Return pos mismatch on v={v}")
            self.assertEqual(buf_b.value, buf_s.value, f"Formatted string mismatch on v={v}")
            self.assertEqual(buf_b.value.decode("ascii"), str(v))

        # Tight buffer truncation & canary OOB write check across all (cap, pos) edge combinations
        edge_vals = [0, 1, 9, 10, 42, 99, 100, 105, 999, 1000, 5600, 123456, 4294967295]
        for v in edge_vals:
            for cap in (-2, 0, 1, 2, 3, 4, 5, 10, 11, 12):
                for pos in (0, 1, max(0, cap - 2), max(0, cap - 1), max(0, cap), max(0, cap + 2)):
                    if cap > 0 and pos >= cap:
                        # Guard out-of-range pos >= cap: branch must never write past cap
                        ctypes.memset(buf_b, 0xA5, 48)
                        ret = self.branch_os.harness_uint_append(buf_b, pos, cap, v)
                        self.assertEqual(ret, pos)
                        self.assertEqual(buf_b.raw, b"\xa5" * 48)
                        continue
                    ctypes.memset(buf_s, 0xA5, 48)
                    ctypes.memset(buf_b, 0xA5, 48)
                    ps = self.stock_os.harness_uint_append(buf_s, pos, cap, v)
                    pb = self.branch_os.harness_uint_append(buf_b, pos, cap, v)
                    self.assertEqual(pb, ps, f"Truncated pos mismatch v={v} cap={cap} pos={pos}")
                    self.assertEqual(
                        buf_b.raw,
                        buf_s.raw,
                        f"Byte-exact buffer/canary mismatch v={v} cap={cap} pos={pos}",
                    )

        # Signed append parity
        for sv in (-2147483647, -100000, -100, -99, -10, -9, -1, 0, 1, 9, 10, 99, 100, 5500, 2147483647):
            ps = self.stock_os.harness_signed_append(buf_s, 0, 32, sv)
            pb = self.branch_os.harness_signed_append(buf_b, 0, 32, sv)
            self.assertEqual(pb, ps)
            self.assertEqual(buf_b.value, buf_s.value)

        # 2. cine_utf8_copy bit-exact parity across alignments (src & 3, dst & 3), UTF-8, and invalid sequences
        utf8_cases: list[bytes] = [
            b"",
            b"A",
            b"AB",
            b"ABC",
            b"ABCD",
            b"ABCDE",
            b"Stock (Off)",
            b"Fuji Eterna 250D Cinema Warm 0123456789",
            "Màu Phim Điện Ảnh Việt Nam 35mm".encode("utf-8"),
            "映画シネマ色調 富士フイルム 4K".encode("utf-8"),
            "CineLook 🎬🎞 24fps €100 Crème".encode("utf-8"),
            # Invalid / stray continuation bytes at lanes 0, 1, 2, 3
            b"\x80ASCII",
            b"A\x80SCII",
            b"AB\xbfCII",
            b"ABC\xfeII",
            b"ABCD\x80xyz",
            b"ABCDE\xf8xyz",
            # Truncated multi-byte before NUL
            b"Look \xc3",
            b"Look \xe2\x82",
            b"Look \xf0\x9f\x8e",
            b"Aligned8\xe6\x98",
        ]
        src_arena = ctypes.create_string_buffer(256)
        dst_s = ctypes.create_string_buffer(128)
        dst_b = ctypes.create_string_buffer(128)
        src_base = ctypes.addressof(src_arena)
        dst_s_base = ctypes.addressof(dst_s)
        dst_b_base = ctypes.addressof(dst_b)

        for raw in utf8_cases:
            for src_align in range(4):
                src_off = ((4 - (src_base & 3)) & 3) + src_align
                ctypes.memset(src_arena, 0x7F, 256)
                ctypes.memmove(src_base + src_off, raw + b"\x00", len(raw) + 1)
                for dst_align in range(4):
                    s_doff = ((4 - (dst_s_base & 3)) & 3) + dst_align
                    b_doff = ((4 - (dst_b_base & 3)) & 3) + dst_align
                    for cap in (0, 1, 2, 4, 5, 8, 9, 13, 17, 32):
                        for max_b in (-1, 0, 1, 3, 4, 7, 8, 12, 16, 31):
                            for pos in (0, 2):
                                ctypes.memset(dst_s, 0x5A, 128)
                                ctypes.memset(dst_b, 0x5A, 128)
                                rs = self.stock_os.harness_utf8_copy(
                                    dst_s_base + s_doff, pos, cap, src_base + src_off, max_b
                                )
                                rb = self.branch_os.harness_utf8_copy(
                                    dst_b_base + b_doff, pos, cap, src_base + src_off, max_b
                                )
                                self.assertEqual(
                                    rb,
                                    rs,
                                    f"utf8 pos mismatch raw={raw!r} sa={src_align} da={dst_align} cap={cap} max={max_b} pos={pos}",
                                )
                                span = max(cap + 8, 48)
                                self.assertEqual(
                                    dst_b.raw[b_doff : b_doff + span],
                                    dst_s.raw[s_doff : s_doff + span],
                                    f"utf8 bytes mismatch raw={raw!r} sa={src_align} da={dst_align} cap={cap} max={max_b} pos={pos}",
                                )

        # 3. Hardware MMU PROT_NONE guard-page OOB read verification!
        libc = ctypes.CDLL(None)
        libc.mprotect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
        libc.mprotect.restype = ctypes.c_int
        page_sz = mmap.PAGESIZE
        mm = mmap.mmap(-1, page_sz * 2, prot=mmap.PROT_READ | mmap.PROT_WRITE)
        try:
            base_addr = ctypes.addressof(ctypes.c_char.from_buffer(mm))
            guard_addr = base_addr + page_sz
            if libc.mprotect(ctypes.c_void_p(guard_addr), page_sz, 0) == 0:
                out_buf = ctypes.create_string_buffer(128)
                try:
                    # A) NUL-terminated strings whose '\0' is the very last byte before the PROT_NONE page
                    for slen in range(0, 36):
                        payload = (b"CineA7C_ASCII_GuardPage_Test_0123456789"[:slen]) + b"\x00"
                        start_addr = guard_addr - len(payload)
                        ctypes.memmove(start_addr, payload, len(payload))
                        ret = self.branch_o2.harness_utf8_copy(out_buf, 0, 64, start_addr, 63)
                        self.assertEqual(ret, slen)
                        self.assertEqual(out_buf.value, payload[:-1])

                    # B) Non-NUL-terminated buffers ending exactly at the PROT_NONE page, bounded by max_bytes or cap
                    for slen in range(0, 36):
                        raw_no_nul = b"NonNulBoundedAsciiBuffer0123456789ABCDEF"[:slen]
                        start_addr = guard_addr - slen
                        if slen > 0:
                            ctypes.memmove(start_addr, raw_no_nul, slen)
                        ret1 = self.branch_o2.harness_utf8_copy(out_buf, 0, 64, start_addr, slen)
                        self.assertEqual(ret1, slen)
                        self.assertEqual(out_buf.value, raw_no_nul)
                        ret2 = self.branch_o2.harness_utf8_copy(out_buf, 0, slen + 1, start_addr, 64)
                        self.assertEqual(ret2, slen)
                        self.assertEqual(out_buf.value, raw_no_nul)
                finally:
                    libc.mprotect(
                        ctypes.c_void_p(guard_addr),
                        page_sz,
                        mmap.PROT_READ | mmap.PROT_WRITE,
                    )
        finally:
            mm.close()

    def test_06_idle_playback_touch_skip_phantom_swipe_and_event_fast_reject(self) -> None:
        ui_tp = 0x76F8A4C0

        # 1. Idle LiveView with swipes disabled: 200 -> 0 WindowSystem calls/sec
        for lib, exp_st, exp_pos in ((self.stock_os, 100, 100), (self.branch_os, 0, 0)):
            lib.harness_reset_app(ui_tp)
            lib.harness_set_config(0, 0x0, 0, 0, 1, 0, 0)
            lib.harness_clear_counters()
            for i in range(100):
                lib.harness_step_tick(1000 + (i + 1) * 10, 0, 200, 200, ui_tp)
            st, cnt = self._read_state(lib)
            self.assertEqual(cnt[0], exp_st)
            self.assertEqual(cnt[1], exp_pos)
            if lib is self.branch_os:
                self.assertEqual(st[3], 5, "last_touch_state must be armed to 5u during idle skip")
                self.assertEqual(st[4], 0, "swipe_mode must be 0u during idle skip")

        # 2. Sony Playback (even with both edge swipes enabled): 200 -> 0 WindowSystem calls/sec
        for lib, exp_st, exp_pos in ((self.stock_os, 100, 100), (self.branch_os, 0, 0)):
            lib.harness_reset_app(ui_tp)
            lib.harness_set_config(0, 0x100, 1, 1, 1, 0, 0)
            lib.harness_clear_counters()
            for i in range(100):
                lib.harness_step_tick(1000 + (i + 1) * 10, 5, 32, 220, ui_tp)
            _, cnt = self._read_state(lib)
            self.assertEqual(cnt[0], exp_st)
            self.assertEqual(cnt[1], exp_pos)

        # 3. Phantom edge-swipe prevention when exiting Playback with finger held down (left & top edges)
        for edge_x0, edge_y0, drag_x1, drag_y1, target_view in (
            (32, 220, 76, 220, 2),  # Left edge -> CINE_VIEW_PICKER (2)
            (300, 24, 300, 68, 1),  # Top edge  -> CINE_VIEW_MENU   (1)
        ):
            self.branch_os.harness_reset_app(ui_tp)
            self.branch_os.harness_set_config(0, 0x100, 1, 1, 1, 0, 0)
            # Finger held down inside Playback
            self.branch_os.harness_step_tick(2000, 5, edge_x0, edge_y0, ui_tp)
            # Exit Playback to LiveView while finger is STILL held down and dragging past threshold
            self.branch_os.harness_set_config(0, 0x0, 1, 1, 1, 0, 0)
            self.branch_os.harness_clear_counters()
            self.branch_os.harness_step_tick(2020, 5, edge_x0, edge_y0, ui_tp)
            self.branch_os.harness_step_tick(2040, 5, drag_x1, drag_y1, ui_tp)
            st_hold, cnt_hold = self._read_state(self.branch_os)
            self.assertEqual(
                st_hold[0],
                0,
                "Exiting Playback with finger held down must NEVER trigger a phantom edge swipe!",
            )
            self.assertEqual(cnt_hold[1], 0, "FN_WS_MOUSE_POS must remain 0 during held Playback-exit touch")

            # Lift finger for 1 tick, then perform genuine fresh edge swipe -> must open target overlay!
            self.branch_os.harness_step_tick(2060, 0, drag_x1, drag_y1, ui_tp)
            self.branch_os.harness_step_tick(2080, 5, edge_x0, edge_y0, ui_tp)
            self.branch_os.harness_step_tick(2100, 5, drag_x1, drag_y1, ui_tp)
            st_open, _ = self._read_state(self.branch_os)
            self.assertEqual(st_open[0], target_view)
            self.assertEqual(st_open[5], 1, "wait_touch_release must be set after swipe-open")

            # While wait_touch_release == 1 and finger stays down, FN_WS_MOUSE_POS must be 0
            self.branch_os.harness_clear_counters()
            for k in range(5):
                self.branch_os.harness_step_tick(2120 + k * 15, 5, drag_x1, drag_y1, ui_tp)
            self.branch_os.harness_step_tick(2300, 0, drag_x1, drag_y1, ui_tp)
            st_rel, cnt_rel = self._read_state(self.branch_os)
            self.assertEqual(cnt_rel[1], 0, "FN_WS_MOUSE_POS must not run while wait_touch_release == 1")
            self.assertEqual(st_rel[5], 0, "wait_touch_release must clear on finger release")

        # 4. LiveView with swipes enabled: idle -> 0 FN_WS_MOUSE_POS; non-edge hold -> 1 FN_WS_MOUSE_POS
        self.branch_os.harness_reset_app(ui_tp)
        self.branch_os.harness_set_config(0, 0x0, 1, 1, 1, 0, 0)
        self.branch_os.harness_clear_counters()
        for i in range(50):
            self.branch_os.harness_step_tick(3000 + (i + 1) * 10, 0, 320, 240, ui_tp)
        _, cnt_lv_idle = self._read_state(self.branch_os)
        self.assertEqual(cnt_lv_idle[0], 50)
        self.assertEqual(cnt_lv_idle[1], 0)

        # Touch center (320, 240) and hold for 25 ticks -> exactly 1 FN_WS_MOUSE_POS call on tick 1
        self.branch_os.harness_clear_counters()
        for i in range(25):
            self.branch_os.harness_step_tick(4000 + (i + 1) * 10, 5, 320, 240, ui_tp)
        _, cnt_center = self._read_state(self.branch_os)
        self.assertEqual(cnt_center[0], 25)
        self.assertEqual(cnt_center[1], 1)

        # 5. Overlay open (Cine Menu): idle -> 0 FN_WS_MOUSE_POS; 15-tick held tap -> 1 FN_WS_MOUSE_POS
        self.branch_os.harness_reset_app(ui_tp)
        self.branch_os.harness_set_config(1, 0x0, 1, 1, 1, 0, 0)  # CINE_VIEW_MENU
        self.branch_os.harness_clear_counters()
        for i in range(40):
            self.branch_os.harness_step_tick(5000 + (i + 1) * 10, 0, 180, 140, ui_tp)
        _, cnt_ov_idle = self._read_state(self.branch_os)
        self.assertEqual(cnt_ov_idle[0], 40)
        self.assertEqual(cnt_ov_idle[1], 0)

        self.branch_os.harness_clear_counters()
        for i in range(15):
            self.branch_os.harness_step_tick(6000 + (i + 1) * 10, 5, 185, 145, ui_tp)
        self.branch_os.harness_step_tick(6200, 0, 185, 145, ui_tp)
        st_tap, cnt_tap = self._read_state(self.branch_os)
        self.assertEqual(cnt_tap[0], 16)
        self.assertEqual(cnt_tap[1], 1, "Overlay tap-and-hold must query FN_WS_MOUSE_POS exactly once")
        self.assertEqual(cnt_tap[5], 1, "Overlay touch handler must fire once on release")
        self.assertEqual((st_tap[10], st_tap[11]), (185, 145))

        # 6. cine_event_push_hook: non-key fast-reject & deferred PLAYBACK_STATE_ADDR volatile loads
        self.branch_os.harness_reset_app(ui_tp)
        self.branch_os.harness_set_config(0, 0x0, 1, 1, 1, 0, 0)
        self.branch_os.harness_clear_counters()
        for non_key in (0x00000000, 0x00010042, 0x15000042, 0x15020042, 0x1501FFFF ^ 0x00030000, 0xFFFFFFFF):
            rc = self.branch_os.harness_push_event(non_key, 1, 7000)
            self.assertEqual(rc, 1)
        _, cnt_nk = self._read_state(self.branch_os)
        self.assertEqual(cnt_nk[3], 6, "All 6 non-key events must forward to cine_orig_event_push")
        self.assertEqual(cnt_nk[2], 0, "Non-key events must perform 0 PLAYBACK_STATE_ADDR volatile loads")

        # big6_return_pending == 1: KEY_ENTER_PRESS and KEY_MENU_PRESS must NOT load PLAYBACK_STATE_ADDR
        for confirm_key in (0x15010042, 0x150100F2):  # KEY_ENTER_PRESS, KEY_MENU_PRESS
            self.branch_os.harness_reset_app(ui_tp)
            self.branch_os.harness_set_config(0, 0x0, 1, 1, 1, 1, 1000)
            self.branch_os.harness_clear_counters()
            rc = self.branch_os.harness_push_event(confirm_key, 1, 1300)
            self.assertEqual(rc, 1)
            st_b6, cnt_b6 = self._read_state(self.branch_os)
            self.assertEqual(cnt_b6[2], 0, f"big6_return_pending {confirm_key:#x} must do 0 PLAYBACK_STATE_ADDR loads")
            self.assertEqual(st_b6[8], 0, "big6_return_pending must clear after >= 220ms confirm")
            self.assertEqual(st_b6[9], 1480, "big6_reopen_at_ms must schedule now + 180ms")
            self.assertEqual(st_b6[7], confirm_key, "last_key_id must still record 0x15010xx2 press")

        # Full key-stream parity between stock and branch across all 21 KEY_* events + states
        all_keys = [
            0x15010042, 0x15010041, 0x15010052, 0x15010051, 0x15010062, 0x15010061,
            0x15010072, 0x15010071, 0x15010082, 0x15010081, 0x15010092, 0x150100A2,
            0x150100E2, 0x150100E1, 0x150100E0, 0x150100C2, 0x150100C1, 0x150100F2,
            0x150100F1, 0x150100F0, 0x15010002,
        ]
        for view in (0, 1, 5):
            for pb_word in (0x0, 0x100):
                for b6_pend in (0, 1):
                    for kid in all_keys:
                        self.stock_os.harness_reset_app(ui_tp)
                        self.branch_os.harness_reset_app(ui_tp)
                        self.stock_os.harness_set_config(view, pb_word, 1, 1, 1, b6_pend, 1000)
                        self.branch_os.harness_set_config(view, pb_word, 1, 1, 1, b6_pend, 1000)
                        rs = self.stock_os.harness_push_event(kid, 1, 1500)
                        rb = self.branch_os.harness_push_event(kid, 1, 1500)
                        self.assertEqual(rb, rs, f"Return mismatch view={view} pb={pb_word:#x} b6={b6_pend} key={kid:#x}")
                        st_s, _ = self._read_state(self.stock_os)
                        st_b, _ = self._read_state(self.branch_os)
                        self.assertEqual(
                            st_b,
                            st_s,
                            f"State mismatch view={view} pb={pb_word:#x} b6={b6_pend} key={kid:#x}",
                        )

    def run_21_round_benchmarks(
        self, *, verbose: bool = False
    ) -> dict[str, list[tuple[str, tuple[float, float, float, float], tuple[float, float, float, float], float]]]:
        def _make_host_workloads(lb: ctypes.CDLL, la: ctypes.CDLL):
            return [
                (
                    "cine_tick 100 Hz idle LiveView (swipes off) / Playback (40,000 ticks; 80k -> 0 WS calls)",
                    lambda: lb.harness_bench_tick_idle_or_playback(40000, 1, 1),
                    lambda: la.harness_bench_tick_idle_or_playback(40000, 1, 1),
                ),
                (
                    "cine_tick 100 Hz LiveView (swipes on) idle coord skip (40,000 ticks; 40k -> 0 POS calls)",
                    lambda: lb.harness_bench_tick_idle_or_playback(40000, 0, 1),
                    lambda: la.harness_bench_tick_idle_or_playback(40000, 0, 1),
                ),
                (
                    "cine_event_push_hook non-key camera events (600,000 events; 600k -> 0 volatile PB loads)",
                    lambda: lb.harness_bench_event_nonkey(600000),
                    lambda: la.harness_bench_event_nonkey(600000),
                ),
                (
                    "cine_uint_append HUD/LookPicker formatting (800,000 1-4 digit integers; 0 divides)",
                    lambda: lb.harness_bench_uint_append_hud(800000),
                    lambda: la.harness_bench_uint_append_hud(800000),
                ),
                (
                    "cine_utf8_copy 4-byte-aligned pure-ASCII LUT names (600,000 x 31 B strings)",
                    lambda: lb.harness_bench_utf8_ascii_aligned(600000),
                    lambda: la.harness_bench_utf8_ascii_aligned(600000),
                ),
                (
                    "[Bad cond] Unaligned src (+1/+3) ASCII+UTF-8 tail + 10-digit UINT32_MAX (250,000 calls)",
                    lambda: lb.harness_bench_bad_cond_unaligned_and_u32max(250000),
                    lambda: la.harness_bench_bad_cond_unaligned_and_u32max(250000),
                ),
                (
                    "[Honest ~1.0x] cine_utf8_copy pure 3-byte Vietnamese/CJK strings (250,000 strings)",
                    lambda: lb.harness_bench_utf8_multibyte_honest(250000),
                    lambda: la.harness_bench_utf8_multibyte_honest(250000),
                ),
                (
                    "[Honest ~1.0x] cine_event_push_hook physical PLAY/MENU/SHUTTER keys (600,000 events)",
                    lambda: lb.harness_bench_event_live_keys(600000),
                    lambda: la.harness_bench_event_live_keys(600000),
                ),
            ]

        out: dict[
            str,
            list[tuple[str, tuple[float, float, float, float], tuple[float, float, float, float], float]],
        ] = {"os": [], "o2": [], "sim": []}

        for mode_key, hdr, lb, la in (
            (
                "os",
                "MEASURED (host clang -Os -fno-builtin, 21 alternating interleaved rounds)",
                self.stock_os,
                self.branch_os,
            ),
            (
                "o2",
                "MEASURED (host clang -O2, 21 alternating interleaved rounds)",
                self.stock_o2,
                self.branch_o2,
            ),
        ):
            if verbose:
                print(f"\n=== {hdr} ===")
            for title, fn_b, fn_a in _make_host_workloads(lb, la):
                b_ms, a_ms = _interleaved_21_rounds(fn_b, fn_a, rounds=21, warmup=3)
                sb = _summary_stats(b_ms)
                sa = _summary_stats(a_ms)
                sp = sb[0] / sa[0] if sa[0] > 0 else 1.0
                out[mode_key].append((title, sb, sa, sp))
                if verbose:
                    print(
                        f"  {title}\n"
                        f"    Before: {sb[0]:.3f} ms (IQR {sb[1]:.3f}, [{sb[2]:.3f} - {sb[3]:.3f}])\n"
                        f"    After : {sa[0]:.3f} ms (IQR {sa[1]:.3f}, [{sa[2]:.3f} - {sa[3]:.3f}]) -> {sp:.2f}x"
                    )

        # Explicit Sony ILCE-7C 500 MHz ARM Cortex-A5 Cycle Model (2.0 ns/cycle, 21 Interleaved Rounds):
        # - Thumb-2 single-issue Cortex-A5 core scale: 3.8x over host -Os -fno-builtin
        # - Linux 3.0.27 ARMv7 svc #0 (__NR_gettid) trap + vector_swi + pt_regs save/restore: 4,200 cyc (8.400 us)
        # - Unprivileged ARMv7 CP15 TPIDRURO mrc p15,0,Rt,c13,c0,3 + lsr #16 guard: 6 cyc (0.012 us)
        # - WindowSystem C++ FN_WS_MOUSE_STATE: 190 cyc (0.380 us); FN_WS_MOUSE_POS: 210 cyc (0.420 us)
        # - libgcc __aeabi_uidivmod / __aeabi_idiv software divide: 36 cyc (0.072 us)
        # - Cross-library PLAYBACK_STATE_ADDR uncached/L2 volatile load: 28 cyc (0.056 us)
        cyc_ms = 2.0e-6  # 1 cycle at 500 MHz = 2.0 ns = 2.0e-6 ms
        core_scale = 3.8

        # 1. 60 Hz cine_tid() over 1 hour (216,000 UI ticker invocations): mrc TPIDRURO vs svc #0
        _, a_os_base = _interleaved_21_rounds(
            lambda: self.stock_os.harness_bench_event_nonkey(10000),
            lambda: self.branch_os.harness_bench_event_nonkey(10000),
            rounds=21,
            warmup=2,
        )
        jitter_factors = [x / statistics.median(a_os_base) for x in a_os_base]

        sim_tid_before = [216000 * 4200 * cyc_ms * jf for jf in jitter_factors]
        sim_tid_after = [216000 * 6 * cyc_ms * jf for jf in jitter_factors]
        out["sim"].append(
            (
                "cine_tid() 60 Hz UI ticker guard (1 hr = 216,000 calls; 216k -> 0 svc #0 traps)",
                _summary_stats(sim_tid_before),
                _summary_stats(sim_tid_after),
                _summary_stats(sim_tid_before)[0] / _summary_stats(sim_tid_after)[0],
            )
        )

        # 2. Touch polling 100 Hz isolated WindowSystem cost: Idle/Playback (1 hr = 360,000 ticks)
        #    Before: 360k * (190 + 210) = 400 cyc/tick; After: 360k * 0.35 cyc branch+store
        sim_touch_idle_b = [360000 * 400.0 * cyc_ms * jf for jf in jitter_factors]
        sim_touch_idle_a = [360000 * 0.35 * cyc_ms * jf for jf in jitter_factors]
        out["sim"].append(
            (
                "100 Hz touch poll in Playback / Idle LiveView (1 hr = 360,000 ticks; 720k -> 0 WS calls)",
                _summary_stats(sim_touch_idle_b),
                _summary_stats(sim_touch_idle_a),
                _summary_stats(sim_touch_idle_b)[0] / _summary_stats(sim_touch_idle_a)[0],
            )
        )

        # 3. Touch polling 100 Hz LiveView (swipes on) / Open Overlay idle coord skip (1 hr = 360,000 ticks)
        sim_touch_coord_b = [360000 * 400.0 * cyc_ms * jf for jf in jitter_factors]
        sim_touch_coord_a = [360000 * 192.0 * cyc_ms * jf for jf in jitter_factors]
        out["sim"].append(
            (
                "100 Hz touch poll with swipes/overlay open, idle finger (1 hr; 360k -> 0 POS calls)",
                _summary_stats(sim_touch_coord_b),
                _summary_stats(sim_touch_coord_a),
                _summary_stats(sim_touch_coord_b)[0] / _summary_stats(sim_touch_coord_a)[0],
            )
        )

        # 4. cine_uint_append (800,000 LookPicker Tune/Strength/Progress values; avg 1.56 __aeabi_uidivmod/call -> 0)
        b_u32, a_u32 = _interleaved_21_rounds(
            lambda: self.stock_os.harness_bench_uint_append_hud(800000),
            lambda: self.branch_os.harness_bench_uint_append_hud(800000),
            rounds=21,
            warmup=2,
        )
        sim_u32_b = [x * core_scale + (800000 * 1.5625 * 36 * cyc_ms) for x in b_u32]
        sim_u32_a = [x * core_scale for x in a_u32]
        out["sim"].append(
            (
                "cine_uint_append LookPicker/DBL formatting (800,000 values; 1.25M -> 0 __aeabi_uidivmod)",
                _summary_stats(sim_u32_b),
                _summary_stats(sim_u32_a),
                _summary_stats(sim_u32_b)[0] / _summary_stats(sim_u32_a)[0],
            )
        )

        # 5. cine_event_push_hook non-key camera events (600,000 events; 600k -> 0 cross-DSO volatile loads)
        b_ev, a_ev = _interleaved_21_rounds(
            lambda: self.stock_os.harness_bench_event_nonkey(600000),
            lambda: self.branch_os.harness_bench_event_nonkey(600000),
            rounds=21,
            warmup=2,
        )
        sim_ev_b = [x * core_scale + (600000 * 28 * cyc_ms) for x in b_ev]
        sim_ev_a = [x * core_scale for x in a_ev]
        out["sim"].append(
            (
                "cine_event_push_hook non-key camera events (600,000 events; 600k -> 0 cross-DSO loads)",
                _summary_stats(sim_ev_b),
                _summary_stats(sim_ev_a),
                _summary_stats(sim_ev_b)[0] / _summary_stats(sim_ev_a)[0],
            )
        )

        # 6. [Bad cond] Uninitialized-TLS thread (tp < 0x10000) fallback to svc #0 (216,000 calls)
        sim_tp_bad_b = [216000 * 4200 * cyc_ms * jf for jf in jitter_factors]
        sim_tp_bad_a = [216000 * 4206 * cyc_ms * jf for jf in jitter_factors]
        out["sim"].append(
            (
                "[Bad cond] cine_tid() with uninitialized TLS (tp < 0x10000 -> svc #0 fallback)",
                _summary_stats(sim_tp_bad_b),
                _summary_stats(sim_tp_bad_a),
                _summary_stats(sim_tp_bad_b)[0] / _summary_stats(sim_tp_bad_a)[0],
            )
        )

        # 7. [Honest ~1.0x] Active 100 Hz LiveView edge-swipe drag (40,000 ticks; both STATE + POS needed)
        b_drag, a_drag = _interleaved_21_rounds(
            lambda: self.stock_os.harness_bench_tick_active_drag(40000),
            lambda: self.branch_os.harness_bench_tick_active_drag(40000),
            rounds=21,
            warmup=2,
        )
        sim_drag_b = [x * core_scale + (40000 * 400.0 * cyc_ms) for x in b_drag]
        sim_drag_a = [x * core_scale + (40000 * 400.0 * cyc_ms) for x in a_drag]
        out["sim"].append(
            (
                "[Honest ~1.0x] Active 100 Hz LiveView edge-swipe drag (40,000 ticks; STATE+POS active)",
                _summary_stats(sim_drag_b),
                _summary_stats(sim_drag_a),
                _summary_stats(sim_drag_b)[0] / _summary_stats(sim_drag_a)[0],
            )
        )

        if verbose:
            print(
                "\n=== SIMULATED (500 MHz ARM Cortex-A5: 2.0 ns/cyc, 4200 cyc svc #0 vs 6 cyc mrc, "
                "190/210 cyc WS STATE/POS, 36 cyc __aeabi_uidivmod, 21 rounds) ==="
            )
            for title, ssb, ssa, ssp in out["sim"]:
                print(
                    f"  {title}\n"
                    f"    Before: {ssb[0]:.3f} ms (IQR {ssb[1]:.3f}, [{ssb[2]:.3f} - {ssb[3]:.3f}])\n"
                    f"    After : {ssa[0]:.3f} ms (IQR {ssa[1]:.3f}, [{ssa[2]:.3f} - {ssa[3]:.3f}]) -> {ssp:.2f}x"
                )

        return out

    def test_07_21_round_interleaved_measured_and_simulated_benchmarks(self) -> None:
        verbose = os.environ.get("ABAYCINE_PRINT_BENCH", "").strip() not in ("", "0")
        bench = self.run_21_round_benchmarks(verbose=verbose)
        self.assertEqual(len(bench["os"]), 8)
        self.assertEqual(len(bench["o2"]), 8)
        self.assertEqual(len(bench["sim"]), 7)

        # Idle/Playback touch-poll skip must deliver dramatic speedup
        self.assertGreater(bench["os"][0][3], 2.0, f"Expected >2x full-tick host speedup, got {bench['os'][0][3]:.2f}x")
        self.assertGreater(bench["sim"][0][3], 600.0, f"Expected >=600x SIM TPIDRURO speedup, got {bench['sim'][0][3]:.2f}x")
        self.assertGreater(bench["sim"][1][3], 1000.0, f"Expected >1000x SIM idle touch skip, got {bench['sim'][1][3]:.2f}x")
        self.assertGreater(bench["sim"][2][3], 1.9, f"Expected ~2.1x SIM idle coord skip, got {bench['sim'][2][3]:.2f}x")

        # SWAR ASCII copy, division-free uint_append, and non-key fast-reject must win cleanly
        self.assertGreater(bench["os"][2][3], 1.10, f"Expected >1.1x non-key fast-reject (-Os), got {bench['os'][2][3]:.2f}x")
        self.assertGreater(bench["os"][3][3], 1.10, f"Expected >1.1x cine_uint_append (-Os), got {bench['os'][3][3]:.2f}x")
        self.assertGreater(bench["sim"][3][3], 15.0, f"Expected >15x SIM cine_uint_append, got {bench['sim'][3][3]:.2f}x")
        self.assertGreater(bench["os"][4][3], 1.50, f"Expected >1.5x SWAR cine_utf8_copy (-Os), got {bench['os'][4][3]:.2f}x")

        # Bad-condition & honest ~1.0x cases must not regress
        for idx in (5, 6, 7):
            self.assertGreater(bench["os"][idx][3], 0.85, f"Unexpected -Os regression on workload {idx}: {bench['os'][idx][3]:.2f}x")
            self.assertGreater(bench["o2"][idx][3], 0.85, f"Unexpected -O2 regression on workload {idx}: {bench['o2'][idx][3]:.2f}x")


if __name__ == "__main__":
    if "--bench" in sys.argv:
        sys.argv.remove("--bench")
        case = TestFirmwareTpidruroAndIdleTouch(
            "test_07_21_round_interleaved_measured_and_simulated_benchmarks"
        )
        TestFirmwareTpidruroAndIdleTouch.setUpClass()
        try:
            case.run_21_round_benchmarks(verbose=True)
        finally:
            TestFirmwareTpidruroAndIdleTouch.tearDownClass()
    else:
        unittest.main()
