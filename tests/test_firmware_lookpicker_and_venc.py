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
import zlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FW_INC_DIR = REPO_ROOT / "firmware_src" / "include"
FW_SRC_DIR = REPO_ROOT / "firmware_src" / "src"
FW_KRN_DIR = REPO_ROOT / "firmware_src" / "kernel"
LUT_PACKS_DIR = REPO_ROOT / "lut_packs_56"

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


def _fnv1a_32(data: bytes, h: int = 2166136261) -> int:
    for b in data:
        h ^= b
        h = (h * 16777619) & 0xFFFFFFFF
    return h


def _make_fsys_4096_matching_fnv(target_fnv: int = 0x6AD1D18A) -> bytes:
    """Construct a deterministic 4096-byte ELF-like prefix with exact FNV-1a."""
    out = b"\x7fELF\x01\x01\x01\x00" + bytes(i & 0xFF for i in range(4082)) + bytes([3, 130, 60, 0, 83, 1])
    if len(out) != 4096 or _fnv1a_32(out) != target_fnv:
        raise RuntimeError("FNV-1a fixture invariant mismatch")
    return out


def _make_realistic_proc_maps(target_offset_bytes: int = 36400) -> bytes:
    """Build a realistic Sony ILCE-7C /proc/self/maps (~37 KiB) so 512B reads take 72 calls."""
    lines: list[str] = []
    cur_len = 0
    idx = 0
    while cur_len < target_offset_bytes:
        lo = 0x04000000 + idx * 0x10000
        hi = lo + 0x8000
        ln = f"{lo:08x}-{hi:08x} r-xp 00000000 b3:02 {1000 + idx} /usr/lib/libSonyMod_{idx:03d}.so\n"
        lines.append(ln)
        cur_len += len(ln)
        idx += 1
    lines.append("41800000-41868000 r-xp 00000000 b3:02 2048 /usr/lib/libInfraFsys.so\n")
    lines.append("41868000-4186a000 rw-p 00068000 b3:02 2048 /usr/lib/libInfraFsys.so\n")
    return "".join(lines).encode("ascii")


def _build_zvlook01_bundle(looks: list[tuple[str, str, int]], corrupt_file_crc: bool = False,
                           corrupt_rec_crc: bool = False) -> bytes:
    """Build a valid (or intentionally CRC-corrupted) ZVLOOK01 .BIN bundle."""
    cnt = len(looks)
    rec_size = 2156
    hdr = struct.pack("<8sIII", b"ZVLOOK01", 1, cnt, rec_size)
    recs = bytearray()
    for idx, (rec_id, disp_name, seed) in enumerate(looks):
        rec = bytearray(rec_size)
        id_b = rec_id.encode("utf-8")[:31]
        nm_b = disp_name.encode("utf-8")[:31]
        rec[0 : len(id_b)] = id_b
        rec[32 : 32 + len(nm_b)] = nm_b
        struct.pack_into("<I", rec, 100, 1)  # has_grid = 1
        # Matrix 3x3 at 112..130 (Q10, [-4096..4096])
        mat = [1024 + ((seed + idx * 7) % 41) - 20, -12, 8, -6, 1024, 5, 4, -9, 1024 - ((seed + idx) % 19)]
        for m_i, mv in enumerate(mat):
            struct.pack_into("<h", rec, 112 + m_i * 2, mv)
        # Chroma coef8 at 132..148 (first 4 in [-256..255], next 4 in [0..255])
        coefs = [-15, 12, -8, 19, 32, 64, 96, 128]
        for c_i, cv in enumerate(coefs):
            struct.pack_into("<h", rec, 132 + c_i * 2, cv)
        # Gamma96 at 148..532 (0..1023)
        for g_i in range(96):
            gv = min(1023, (g_i * 10 + (seed & 7)) & 0x3FF)
            struct.pack_into("<I", rec, 148 + g_i * 4, gv)
        # Grid405 at 532..2152 (3 x 7-bit lanes masked by 0x007f7f7f, avoiding -64 0x40)
        for q_i in range(405):
            dy = (((q_i + seed + idx) % 31) - 15) & 0x7F
            dcb = (((q_i * 3 + seed) % 41) - 20) & 0x7F
            dcr = (((q_i * 5 + idx) % 37) - 18) & 0x7F
            qv = (dcr << 16) | (dcb << 8) | dy
            struct.pack_into("<I", rec, 532 + q_i * 4, qv)
        rcrc = zlib.crc32(bytes(rec[:-4])) & 0xFFFFFFFF
        if corrupt_rec_crc and idx == cnt - 1:
            rcrc ^= 0x00000001
        struct.pack_into("<I", rec, rec_size - 4, rcrc)
        recs.extend(rec)
    body = hdr + bytes(recs)
    fcrc = zlib.crc32(body) & 0xFFFFFFFF
    if corrupt_file_crc:
        fcrc ^= 0x80000000
    return body + struct.pack("<I", fcrc)


def _parse_elf32_relocs_and_undef_syms(elf_bytes: bytes) -> tuple[list[tuple[str, int, str]], list[str]]:
    """Pure-Python ELF32 little-endian relocation & undefined-symbol inspector."""
    if elf_bytes[:4] != b"\x7fELF" or elf_bytes[4] != 1 or elf_bytes[5] != 1:
        raise ValueError("Expected 32-bit little-endian ARM ELF object")
    e_shoff, _, _, _, _, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<IIHHHHHH", elf_bytes, 32)

    sections = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        sections.append(struct.unpack_from("<10I", elf_bytes, off))

    shstr_off, shstr_sz = sections[e_shstrndx][4], sections[e_shstrndx][5]
    shstr = elf_bytes[shstr_off : shstr_off + shstr_sz]

    def _cstr(blob: bytes, idx: int) -> str:
        end = blob.find(b"\x00", idx)
        return blob[idx : (end if end >= 0 else len(blob))].decode("latin1")

    sym_names_by_sec: dict[int, list[str]] = {}
    undef_syms: list[str] = []

    for s_idx, sh in enumerate(sections):
        sh_type = sh[1]
        if sh_type == 2:  # SHT_SYMTAB
            sym_off, sym_sz, str_sec, _, entsz = sh[4], sh[5], sh[6], sh[7], sh[9] or 16
            str_off, str_sz = sections[str_sec][4], sections[str_sec][5]
            strtab = elf_bytes[str_off : str_off + str_sz]
            names: list[str] = []
            for pos in range(0, sym_sz, entsz):
                st_name, _, _, st_info, _, st_shndx = struct.unpack_from("<IIIBBH", elf_bytes, sym_off + pos)
                nm = _cstr(strtab, st_name)
                names.append(nm)
                st_bind = st_info >> 4
                if st_shndx == 0 and nm and st_bind != 0:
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
        if sh_type not in (4, 9):  # SHT_RELA, SHT_REL
            continue
        sec_name = _cstr(shstr, sh_name)
        entsz = sh_entsz or (12 if sh_type == 9 else 8)
        syms = sym_names_by_sec.get(sh_link, [])
        for pos in range(0, sh_sz, entsz):
            _, r_info = struct.unpack_from("<II", elf_bytes, sh_off + pos)
            r_type = r_info & 0xFF
            r_sym = r_info >> 8
            r_name = arm_reloc_names.get(r_type, f"R_ARM_{r_type}")
            s_name = syms[r_sym] if r_sym < len(syms) else ""
            relocs.append((sec_name, r_type, f"{r_name}:{s_name}"))

    return relocs, undef_syms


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
        decls.append(f"extern uint8_t mock_{name}[];")
        return f"{m.group(1)}{name} ((uintptr_t)mock_{name}){m.group(4)}"

    src = FN_MACRO_RE.sub(_repl_fn, src)
    decl_block = "#ifndef CINE_HARNESS_TU\n" + "\n".join(decls) + "\n#endif\n\n"

    sc_start = src.find("static inline long cine_sc0(")
    sc_end = src.find("static inline uint32_t cine_now_ms(")
    if sc_start < 0 or sc_end < 0 or sc_end <= sc_start:
        raise RuntimeError("Unexpected syscall layout in a7c_fw203.h")

    host_sc = """
long mock_cine_sc(long nr, long a0, long a1, long a2);
extern volatile uint32_t g_mock_playback_state;

static inline long cine_sc0(long nr) { return mock_cine_sc(nr, 0, 0, 0); }
static inline long cine_sc2(long nr, long a0, long a1) { return mock_cine_sc(nr, a0, a1, 0); }
static inline long cine_sc3(long nr, long a0, long a1, long a2) { return mock_cine_sc(nr, a0, a1, a2); }

"""
    return src[:sc_start] + decl_block + host_sc + src[sc_end:]


def _adapt_zvc_sd_for_host(src: str) -> str:
    """Replace only ARM32 svc inline assembly and ARM32 Thumb signature dereference so the
    REAL zsd_fsys_resolve (mmap2 + open + 2x llseek + read + FNV-1a + zsd_find_lib_base + munmap)
    runs verbatim on 64-bit host!"""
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
int mock_zsd_bind_fsys_sigs(uint32_t base, void *api);

static long zsd_sc1(long n, long a) { return mock_zsd_sc(n, a, 0, 0, 0, 0); }
static long zsd_sc3(long n, long a, long b, long c) { return mock_zsd_sc(n, a, b, c, 0, 0); }
static long zsd_sc5(long n, long a, long b, long c, long d, long e) {
    return mock_zsd_sc(n, a, b, c, d, e);
}
static void *zsd_mmap_anon(uint32_t bytes) { return mock_zsd_mmap_anon(bytes); }
static void zsd_munmap_anon(void *ptr, uint32_t bytes) { mock_zsd_munmap_anon(ptr, bytes); }

"""
    out = src[:i0] + host_zsd_sc + src[i1:]

    # Suppress unused warning on zsd_same_code while keeping the real file/FNV/maps syscalls live!
    out = out.replace(
        "static int zsd_same_code(",
        "__attribute__((unused)) static int zsd_same_code(",
        1,
    )
    sig_start = out.find("    static const uint8_t SIG_GET_MOUNTS[8]")
    res_end = out.find("static void zsd_build_fsys_path(")
    if sig_start < 0 or res_end < 0 or res_end <= sig_start:
        raise RuntimeError("Unexpected zsd_fsys_resolve tail in zvc_sd.h")

    host_bind = """    return mock_zsd_bind_fsys_sigs(base, api);
}

"""
    return out[:sig_start] + host_bind + out[res_end:]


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


C_SMOD_HARNESS = r"""
#define CINE_HARNESS_TU 1
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "cine_state.h"

extern int cine_life(int on);
void mock_FN_WGT_ON_ANIMATE(void *w);

uint8_t __smod_bss[98304] __attribute__((aligned(16)));
volatile uint32_t g_mock_playback_state = 0u;

uint32_t cine_orig_event_push(void *mgr, void *ev, int notify) {
    (void)mgr; (void)ev; (void)notify;
    return 0u;
}

static uintptr_t g_fake_vtable[44];
static uint32_t g_fake_layer_obj = 0x12345678u;
static uint32_t g_now_ms = 1000u;

/* Mock libObj function targets */
void mock_FN_WIDGET_CTOR(void *w) {
    g_fake_vtable[34] = (uintptr_t)&mock_FN_WGT_ON_ANIMATE;
    *(uintptr_t **)w = &g_fake_vtable[2];
}
void mock_FN_PANEL_CTOR(void *w) { mock_FN_WIDGET_CTOR(w); }
void mock_FN_LABEL_CTOR(void *w) {
    mock_FN_WIDGET_CTOR(w);
    *(void **)((uint8_t *)w + 0x1f4u) = (void *)(uintptr_t)1u;
}
void mock_FN_WIDGET_SET_LAYER(void *w, const uint32_t *id) { (void)w; (void)id; }
void mock_FN_WIDGET_SET_POS(void *w, const float *xy) { (void)w; (void)xy; }
void mock_FN_WIDGET_SET_COLOR(void *w, const unsigned char *c) { (void)w; (void)c; }
void mock_FN_WIDGET_SET_SCALE(void *w, float sx, float sy) { (void)w; (void)sx; (void)sy; }
void mock_FN_PANEL_SET_SIZE(void *w, float sw, float sh) { (void)w; (void)sw; (void)sh; }
void mock_FN_PANEL_SET_COLOR(void *w, const unsigned char *c) { (void)w; (void)c; }
void mock_FN_PANEL_SET_ESIZE(void *w, float ew, float eh) { (void)w; (void)ew; (void)eh; }
void mock_FN_PANEL_SET_ECOLOR(void *w, const unsigned char *c) { (void)w; (void)c; }
void mock_FN_LABEL_SET_SIZE(void *w, float sw, float sh) { (void)w; (void)sw; (void)sh; }
void mock_FN_LABEL_SET_TEXT(void *w, const char *s) { (void)w; (void)s; }
void mock_FN_LABEL_SET_HALIGN(void *w, uint32_t a) { (void)w; (void)a; }
void mock_FN_LABEL_SET_VALIGN(void *w, uint32_t a) { (void)w; (void)a; }
void mock_FN_LABEL_SET_FONT(void *w, uint32_t f) { (void)w; (void)f; }
void mock_FN_LAYER_SET_ACTIVE(void *l, int a) { (void)l; (void)a; }
void mock_FN_LAYER_SET_CLEAR(void *l, int c) { (void)l; (void)c; }
void mock_FN_WGT_SET_ANIMATE(void *w, int a) { (void)w; (void)a; }
void mock_FN_WGT_ON_ANIMATE(void *w) { (void)w; }
void mock_FN_LAYER_MOVE_LAST(void *s, void *l) { (void)s; (void)l; }
uint32_t mock_FN_ID_GEN(const char *s) { return s ? 0x77u : 0x11u; }
void *mock_FN_WS_GET_INSTANCE(void) { return (void *)(uintptr_t)0x20000u; }
void *mock_FN_WS_CREATE_LAYER(void *s, const uint32_t *id) { (void)s; (void)id; return &g_fake_layer_obj; }
void *mock_FN_WS_GET_LAYER(void *s, const uint32_t *id) { (void)s; (void)id; return &g_fake_layer_obj; }
void *mock_FN_WS_DESTROY_LAYER(void *s, const uint32_t *id) { (void)s; (void)id; return 0; }
void mock_FN_LABEL_DTOR(void *w) { (void)w; }
void mock_FN_PANEL_DTOR(void *w) { (void)w; }
void mock_FN_WIDGET_DTOR(void *w) { (void)w; }
void mock_FN_WS_MOUSE_POS(const void *s, unsigned char i, short *x, short *y) { (void)s; (void)i; *x = -1; *y = -1; }
int mock_FN_WS_MOUSE_STATE(const void *s, unsigned char a, unsigned char b) { (void)s; (void)a; (void)b; return 0; }
void *mock_FN_INFRA_GET_INST(void) { return (void *)(uintptr_t)0x30000u; }
int mock_FN_INFRA_EVENT_STAT(void *k, int a, int b, void *o) { (void)k; (void)a; (void)b; (void)o; return 0; }
void mock_FN_DATA_SERVICE_READ(int id, void *out) { (void)id; (void)out; }
int mock_FN_VM_GET_INFO(int a, int b, void *c, const void *d) { (void)a; (void)b; (void)c; (void)d; return -1; }
int mock_FN_VM_GET_INFO_STR(const char *a, int b, void *c, const void *d) { (void)a; (void)b; (void)c; (void)d; return -1; }
int mock_FN_VM_OPEN_VIEW(int a, int b) { (void)a; (void)b; return 0; }
int mock_FN_VM_OPEN_VIEW_STR(const char *a, int b) { (void)a; (void)b; return 0; }
void mock_FN_PLIST_CTOR(void *p, uint32_t n) { (void)p; (void)n; }
void mock_FN_PLIST_ADD(void *p, uint32_t k, void *v) { (void)p; (void)k; (void)v; }
void *mock_FN_PLIST_GET(const void *p, uint32_t k, uint32_t d) { (void)p; (void)k; (void)d; return 0; }
void mock_FN_PLIST_DTOR(void *p) { (void)p; }
void mock_FN_VDFCH_CTOR(void *p, uint16_t ch) { (void)p; (void)ch; }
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
int mock_FN_GRM_LOCK_WRITE(void *b, int r, void **o) { (void)b; (void)r; *o = 0; return -1; }
int mock_FN_GRM_UNLOCK_WRITE(void *b) { (void)b; return 0; }
int mock_FN_GRM_ROW_PIXELS(void *b, uint32_t *o) { (void)b; *o = 480u; return 0; }
int mock_FN_BMP_ROW_BYTES(void *b, int16_t *o) { (void)b; *o = 1920; return 0; }
int mock_FN_GRM_CREATE(void *ar, int16_t w, int16_t h, int32_t f, int32_t y, int16_t sw, int16_t sh, void **o, int32_t ord, int32_t pos) {
    (void)ar; (void)w; (void)h; (void)f; (void)y; (void)sw; (void)sh; (void)ord; (void)pos; *o = 0; return -1;
}
int mock_FN_GRM_DESTROY(void *b) { (void)b; return 0; }
void mock_FN_CIMG_BLIT(void *w, void *s, void *d, int32_t a) { (void)w; (void)s; (void)d; (void)a; }
void mock_FN_SPRITE_SET_RES(void *s, uint32_t r, uint32_t f) { (void)s; (void)r; (void)f; }
void mock_FN_SPRITE_REFRESH(void *s) { (void)s; }
void mock_FN_BKUP_READ(int id, void *o) { (void)id; (void)o; }

int mock_fsys_write(int handle, const void *buf, int32_t len) { (void)handle; (void)buf; return len; }
int mock_fsys_mkdir(const char *path) { (void)path; return 0; }
long mock_sc6(long n, long a, long b, long c, long d, long e, long f) {
    (void)n; (void)a; (void)b; (void)c; (void)d; (void)e; (void)f;
    return -1;
}

/* ---- Syscall & hardware ISP register counters ---- */
static uint64_t g_zsd_syscalls = 0;
static uint64_t g_zsd_mmap_calls = 0;
static uint64_t g_zsd_munmap_calls = 0;
static uint64_t g_zsd_live_mmap_bytes = 0;
static uint32_t g_fail_mmap_min_bytes = 0; /* >0: fail mmap >= this size */

static uint64_t g_proc_lut_opens = 0;
static uint64_t g_proc_lut_writes = 0;
static uint64_t g_proc_lut_closes = 0;
static uint8_t  g_last_proc_lut_pkt[2048];

static uint64_t g_zvc_apply_calls = 0;
static uint64_t g_zvc_catalog_calls = 0;
static uint64_t g_zvc_load_calls = 0;
static uint32_t g_last_apply_word = 0;
static uint32_t g_last_apply_zslot = 0;
static int      g_zvc_apply_fail_einval_once = 0;
int             g_simulate_batch_defer = 0;
static int      g_proc_lut_open_fd = -1;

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
            g_proc_lut_open_fd = 42;
            return 42;
        }
        if (path && strcmp(path, "/proc/cine_venc") == 0) return 43;
        return -2;
    }
    if (nr == 6 /* close */) {
        if ((int)a0 == 42) {
            g_proc_lut_closes++;
            g_proc_lut_open_fd = -1;
        }
        return 0;
    }
    if (nr == 4 /* write */) {
        uint32_t fd = (uint32_t)a0;
        if (fd == 0x7E5Eu /* ZVC_FD_CATALOG */) {
            g_zvc_catalog_calls++;
            return 0;
        }
        if (fd == 0x7E5Cu /* ZVC_FD_LOAD */) {
            g_zvc_load_calls++;
            return 0;
        }
        if (fd == 0x7E5Du /* ZVC_FD_APPLY */) {
            g_zvc_apply_calls++;
            if (g_zvc_apply_fail_einval_once > 0) {
                g_zvc_apply_fail_einval_once--;
                return -22;
            }
            g_last_apply_word = (uint32_t)a1;
            g_last_apply_zslot = (uint32_t)a2;
            return 0;
        }
        if ((int)a0 == 42 && a2 == 2048) {
            g_proc_lut_writes++;
            memcpy(g_last_proc_lut_pkt, (const void *)(uintptr_t)a1, 2048);
            return 2048;
        }
        if ((int)a0 == 43) return a2;
    }
    return -1;
}

/* ---- Virtual FS for /usr/lib/libInfraFsys.so, /proc/self/maps, /mnt/mmca1/ZVC, and InfraFsys DTA ---- */
static uint8_t  g_fsys_so_4096[4096];
static uint32_t g_fsys_so_total_len = 428492u;
static int      g_fsys_available = 1;
static int      g_fsys_sig_ok = 1;
static uint8_t *g_maps_blob = 0;
static uint32_t g_maps_len = 0;

struct mock_pack_file {
    int      present;
    char     name[64];
    char     short_name[16];
    uint8_t *data;
    uint32_t size;
    uint32_t cluster;
    uint8_t  no_fat_chain;
    int      fail_read;
};

#define MAX_MOCK_PACKS 12
static struct mock_pack_file g_sd_packs[MAX_MOCK_PACKS];
static int      g_sd_pack_count = 0;
static uint32_t g_fsys_mount_mask = 1u;
static int      g_posix_mnt_enabled = 0;
static uint64_t g_sd_pack_read_calls = 0;
static uint64_t g_sd_pack_read_bytes = 0;

/* Open VFS file descriptors for mock_zsd_sc */
struct mock_vfs_fd {
    int      in_use;
    int      kind; /* 1=fsys.so, 2=maps, 3=posix_dir, 4=posix_file */
    uint64_t pos;
    int      pack_idx;
};
static struct mock_vfs_fd g_vfs_fds[16];

static int alloc_vfs_fd(int kind, int pack_idx) {
    for (int i = 3; i < 16; i++) {
        if (!g_vfs_fds[i].in_use) {
            g_vfs_fds[i].in_use = 1;
            g_vfs_fds[i].kind = kind;
            g_vfs_fds[i].pos = 0;
            g_vfs_fds[i].pack_idx = pack_idx;
            return i;
        }
    }
    return -24;
}

void *mock_zsd_mmap_anon(uint32_t bytes) {
    g_zsd_syscalls++;
    if (!bytes) return 0;
    if (g_fail_mmap_min_bytes > 0u && bytes >= g_fail_mmap_min_bytes) {
        return 0;
    }
    void *p = malloc(bytes);
    if (p) {
        /* Fill with non-zero pattern on purpose to verify code never assumes pre-zeroed malloc
         * where explicit init is required, except kernel mmap2 returns zeroed pages so zero it: */
        memset(p, 0, bytes);
        g_zsd_mmap_calls++;
        g_zsd_live_mmap_bytes += bytes;
    }
    return p;
}

void mock_zsd_munmap_anon(void *ptr, uint32_t bytes) {
    if (!ptr || !bytes) return;
    g_zsd_syscalls++;
    g_zsd_munmap_calls++;
    if (g_zsd_live_mmap_bytes >= bytes) g_zsd_live_mmap_bytes -= bytes;
    else g_zsd_live_mmap_bytes = 0;
    free(ptr);
}

long mock_zsd_sc(long nr, long a0, long a1, long a2, long a3, long a4) {
    (void)a1;
    g_zsd_syscalls++;
    if (nr == 5 /* ZSD_NR_OPEN */) {
        const char *path = (const char *)(uintptr_t)a0;
        if (!path) return -22;
        if (strcmp(path, "/usr/lib/libInfraFsys.so") == 0) {
            if (!g_fsys_available) return -2;
            return alloc_vfs_fd(1, -1);
        }
        if (strcmp(path, "/proc/self/maps") == 0) {
            if (!g_maps_blob) return -2;
            return alloc_vfs_fd(2, -1);
        }
        if (g_posix_mnt_enabled && strcmp(path, "/mnt/mmca1/ZVC") == 0) {
            return alloc_vfs_fd(3, -1);
        }
        if (g_posix_mnt_enabled && strncmp(path, "/mnt/mmca1/ZVC/", 15) == 0) {
            const char *fn = path + 15;
            for (int i = 0; i < g_sd_pack_count; i++) {
                if (g_sd_packs[i].present && strcmp(g_sd_packs[i].name, fn) == 0) {
                    return alloc_vfs_fd(4, i);
                }
            }
            return -2;
        }
        return -2;
    }
    if (nr == 6 /* ZSD_NR_CLOSE */) {
        int fd = (int)a0;
        if (fd >= 3 && fd < 16) g_vfs_fds[fd].in_use = 0;
        return 0;
    }
    if (nr == 140 /* ZSD_NR_LLSEEK */) {
        int fd = (int)a0;
        if (fd < 3 || fd >= 16 || !g_vfs_fds[fd].in_use) return -9;
        uint64_t off = ((uint64_t)(uint32_t)a1 << 32) | (uint32_t)a2;
        uint64_t *res = (uint64_t *)(uintptr_t)a3;
        int whence = (int)a4;
        uint64_t fsz = (g_vfs_fds[fd].kind == 1) ? g_fsys_so_total_len : 0;
        if (whence == 0) g_vfs_fds[fd].pos = off;
        else if (whence == 2) g_vfs_fds[fd].pos = fsz + off;
        else return -22;
        if (res) *res = g_vfs_fds[fd].pos;
        return 0;
    }
    if (nr == 3 /* ZSD_NR_READ */) {
        int fd = (int)a0;
        if (fd < 3 || fd >= 16 || !g_vfs_fds[fd].in_use) return -9;
        uint8_t *dst = (uint8_t *)(uintptr_t)a1;
        uint32_t want = (uint32_t)a2;
        struct mock_vfs_fd *f = &g_vfs_fds[fd];
        if (f->kind == 1) {
            if (f->pos >= 4096u) return 0;
            uint32_t rem = 4096u - (uint32_t)f->pos;
            uint32_t take = (want < rem) ? want : rem;
            memcpy(dst, g_fsys_so_4096 + f->pos, take);
            f->pos += take;
            return (long)take;
        }
        if (f->kind == 2) {
            if (f->pos >= g_maps_len) return 0;
            uint32_t rem = g_maps_len - (uint32_t)f->pos;
            uint32_t take = (want < rem) ? want : rem;
            memcpy(dst, g_maps_blob + f->pos, take);
            f->pos += take;
            return (long)take;
        }
        if (f->kind == 4) {
            struct mock_pack_file *pf = &g_sd_packs[f->pack_idx];
            if (pf->fail_read) return -5;
            if (f->pos >= pf->size) return 0;
            uint32_t rem = pf->size - (uint32_t)f->pos;
            uint32_t take = (want < rem) ? want : rem;
            memcpy(dst, pf->data + f->pos, take);
            f->pos += take;
            g_sd_pack_read_calls++;
            g_sd_pack_read_bytes += take;
            return (long)take;
        }
        return -9;
    }
    if (nr == 217 /* ZSD_NR_GETDENTS64 */) {
        int fd = (int)a0;
        if (fd < 3 || fd >= 16 || !g_vfs_fds[fd].in_use || g_vfs_fds[fd].kind != 3) return -9;
        uint8_t *buf = (uint8_t *)(uintptr_t)a1;
        uint32_t cap = (uint32_t)a2;
        uint32_t out_pos = 0;
        while (g_vfs_fds[fd].pos < (uint64_t)g_sd_pack_count) {
            int idx = (int)g_vfs_fds[fd].pos;
            if (!g_sd_packs[idx].present) {
                g_vfs_fds[fd].pos++;
                continue;
            }
            uint32_t nlen = (uint32_t)strlen(g_sd_packs[idx].name) + 1u;
            uint32_t reclen = (19u + nlen + 7u) & ~7u;
            if (out_pos + reclen > cap) break;
            memset(buf + out_pos, 0, reclen);
            buf[out_pos + 16] = (uint8_t)(reclen & 0xFFu);
            buf[out_pos + 17] = (uint8_t)((reclen >> 8) & 0xFFu);
            buf[out_pos + 18] = 8u; /* DT_REG */
            memcpy(buf + out_pos + 19, g_sd_packs[idx].name, nlen);
            out_pos += reclen;
            g_vfs_fds[fd].pos++;
        }
        return (long)out_pos;
    }
    return -1;
}

/* ---- Simulated libInfraFsys.so in-process callbacks (0 kernel syscalls!) ---- */
static int g_ff_cursor = 0;
static int g_fsys_open_idx = -1;
static uint32_t g_fsys_open_pos = 0;

static uint32_t host_fsys_get_mounts(void) {
    return g_fsys_mount_mask;
}

static void fill_dta_entry(uint8_t *dta, const struct mock_pack_file *pf) {
    memset(dta, 0, 0x0828u);
    /* Keep disp_addr (dta[0..3]) == 0 on 64-bit host so zsd_scan_fsys uses s83 (dta + 0x4a2u)
     * with its full 64-bit pointer rather than zero-extending a 32-bit DTA address into __PAGEZERO. */
    strncpy((char *)(dta + 0x4a2u), pf->name, 63);
    uint32_t sz = pf->size;
    dta[8]  = (uint8_t)(sz & 0xFFu);
    dta[9]  = (uint8_t)((sz >> 8) & 0xFFu);
    dta[10] = (uint8_t)((sz >> 16) & 0xFFu);
    dta[11] = (uint8_t)((sz >> 24) & 0xFFu);
    dta[0x26u] = 0x20u; /* archive regular file */
}

static int host_fsys_find_next(void *find_info) {
    uint8_t *dta = (uint8_t *)find_info;
    while (g_ff_cursor < g_sd_pack_count) {
        int idx = g_ff_cursor++;
        if (g_sd_packs[idx].present) {
            fill_dta_entry(dta, &g_sd_packs[idx]);
            return 0;
        }
    }
    return -1;
}

static int host_fsys_find_first(const char *pattern, uint32_t attr_mask, void *find_info) {
    (void)attr_mask;
    if (!pattern || strncmp(pattern, "A:/ZVC/", 7) != 0) return -2;
    g_ff_cursor = 0;
    return host_fsys_find_next(find_info);
}

static int host_fsys_open(const char *path, uint32_t *out_handle, int flags) {
    (void)flags;
    if (!path || strncmp(path, "A:/ZVC/", 7) != 0) return -2;
    const char *fn = path + 7;
    for (int i = 0; i < g_sd_pack_count; i++) {
        if (!g_sd_packs[i].present) continue;
        if (strcmp(g_sd_packs[i].name, fn) == 0 ||
            (g_sd_packs[i].short_name[0] && strcmp(g_sd_packs[i].short_name, fn) == 0)) {
            if (g_sd_packs[i].fail_read) return -5;
            g_fsys_open_idx = i;
            g_fsys_open_pos = 0u;
            *out_handle = 1u;
            return 0;
        }
    }
    return -2;
}

static int host_fsys_read(int handle, void *buf, int32_t len) {
    if (handle != 1 || g_fsys_open_idx < 0 || len <= 0) return -1;
    struct mock_pack_file *pf = &g_sd_packs[g_fsys_open_idx];
    if (pf->fail_read) return -5;
    if (g_fsys_open_pos >= pf->size) return 0;
    uint32_t rem = pf->size - g_fsys_open_pos;
    uint32_t take = ((uint32_t)len < rem) ? (uint32_t)len : rem;
    memcpy(buf, pf->data + g_fsys_open_pos, take);
    g_fsys_open_pos += take;
    g_sd_pack_read_calls++;
    g_sd_pack_read_bytes += take;
    return (int)take;
}

static int host_fsys_close(int handle) {
    (void)handle;
    g_fsys_open_idx = -1;
    return 0;
}

typedef uint32_t (*h_get_mounts_fn)(void);
typedef int      (*h_open_fn)(const char *, uint32_t *, int);
typedef int      (*h_read_fn)(int, void *, int32_t);
typedef int      (*h_close_fn)(int);
typedef int      (*h_ff_fn)(const char *, uint32_t, void *);
typedef int      (*h_fn_fn)(void *);

struct host_fsys_api_mirror {
    uint32_t        base;
    h_get_mounts_fn get_mounts;
    h_open_fn       open;
    h_read_fn       read;
    h_close_fn      close;
    h_ff_fn         find_first;
    h_fn_fn         find_next;
};

int mock_zsd_bind_fsys_sigs(uint32_t base, void *api_raw) {
    struct host_fsys_api_mirror *api = (struct host_fsys_api_mirror *)api_raw;
    if (!g_fsys_sig_ok) return -4;
    api->base       = base;
    api->get_mounts = host_fsys_get_mounts;
    api->open       = host_fsys_open;
    api->read       = host_fsys_read;
    api->close      = host_fsys_close;
    api->find_first = host_fsys_find_first;
    api->find_next  = host_fsys_find_next;
    return 0;
}

/* ---- Exported test & benchmark entry points ---- */
#include "cine_lut_ext.h"

int harness_boot(void) {
    if (CINE_APP->magic == CINE_MAGIC) (void)cine_life(0);
    g_zsd_live_mmap_bytes = 0;
    memset(__smod_bss, 0, sizeof(__smod_bss));
    return cine_life(1);
}

int harness_shutdown(void) {
    return cine_life(0);
}

void harness_setup_fsys_fixtures(const uint8_t *so4096, uint32_t so_total_len,
                                 const uint8_t *maps_data, uint32_t maps_len,
                                 int avail, int sig_ok, uint32_t mount_mask, int posix_mnt) {
    if (so4096) memcpy(g_fsys_so_4096, so4096, 4096);
    g_fsys_so_total_len = so_total_len;
    free(g_maps_blob);
    g_maps_blob = 0;
    g_maps_len = 0;
    if (maps_data && maps_len > 0) {
        g_maps_blob = (uint8_t *)malloc(maps_len);
        memcpy(g_maps_blob, maps_data, maps_len);
        g_maps_len = maps_len;
    }
    g_fsys_available = avail;
    g_fsys_sig_ok = sig_ok;
    g_fsys_mount_mask = mount_mask;
    g_posix_mnt_enabled = posix_mnt;
}

void harness_clear_sd_packs(void) {
    for (int i = 0; i < MAX_MOCK_PACKS; i++) {
        free(g_sd_packs[i].data);
        memset(&g_sd_packs[i], 0, sizeof(g_sd_packs[i]));
    }
    g_sd_pack_count = 0;
}

void harness_set_sd_pack(int idx, const char *name, const char *short_name,
                         const uint8_t *data, uint32_t size, uint32_t cluster,
                         uint8_t no_fat_chain, int fail_read) {
    if (idx < 0 || idx >= MAX_MOCK_PACKS) return;
    free(g_sd_packs[idx].data);
    memset(&g_sd_packs[idx], 0, sizeof(g_sd_packs[idx]));
    g_sd_packs[idx].present = 1;
    strncpy(g_sd_packs[idx].name, name, 63);
    if (short_name) strncpy(g_sd_packs[idx].short_name, short_name, 15);
    if (data && size > 0) {
        g_sd_packs[idx].data = (uint8_t *)malloc(size);
        memcpy(g_sd_packs[idx].data, data, size);
    }
    g_sd_packs[idx].size = size;
    g_sd_packs[idx].cluster = cluster;
    g_sd_packs[idx].no_fat_chain = no_fat_chain;
    g_sd_packs[idx].fail_read = fail_read;
    if (idx + 1 > g_sd_pack_count) g_sd_pack_count = idx + 1;
}

void harness_reset_counters(void) {
    g_zsd_syscalls = 0;
    g_zsd_mmap_calls = 0;
    g_zsd_munmap_calls = 0;
    g_proc_lut_opens = 0;
    g_proc_lut_writes = 0;
    g_proc_lut_closes = 0;
    g_zvc_apply_calls = 0;
    g_zvc_catalog_calls = 0;
    g_zvc_load_calls = 0;
    g_sd_pack_read_calls = 0;
    g_sd_pack_read_bytes = 0;
}

void harness_get_counters(uint64_t *out10) {
    out10[0] = g_zsd_syscalls;
    out10[1] = g_zsd_mmap_calls;
    out10[2] = g_zsd_munmap_calls;
    out10[3] = g_zsd_live_mmap_bytes;
    out10[4] = g_proc_lut_opens;
    out10[5] = g_proc_lut_writes;
    out10[6] = g_proc_lut_closes;
    out10[7] = g_zvc_apply_calls;
    out10[8] = g_sd_pack_read_calls;
    out10[9] = g_sd_pack_read_bytes;
}

void harness_set_fail_mmap(uint32_t min_bytes) { g_fail_mmap_min_bytes = min_bytes; }
void harness_set_apply_einval_once(int n) { g_zvc_apply_fail_einval_once = n; }
void harness_set_simulate_batch_defer(int on) { g_simulate_batch_defer = on; }
uint32_t harness_get_last_apply_word(void) { return g_last_apply_word; }
uint32_t harness_get_last_apply_zslot(void) { return g_last_apply_zslot; }
void harness_get_last_lut_pkt(uint8_t *out2048) { memcpy(out2048, g_last_proc_lut_pkt, 2048); }

void harness_lp_open(void) { cine_lp_open(CINE_APP); }
void harness_lp_key(uint32_t key) { cine_lp_handle_key(CINE_APP, key); }
void harness_lp_touch(int x, int y) { cine_lp_handle_touch(CINE_APP, x, y, 1); }
void harness_menu_key(uint32_t key) { cine_menu_handle_key(CINE_APP, key); }
void harness_reset_active_adj(void) { cine_lp_reset_active_adj(CINE_APP); }

int32_t harness_get_lp_tab(void) { return CINE_APP->lp_tab; }
int32_t harness_get_lp_sel(void) { return CINE_APP->lp_sel; }
int32_t harness_get_lp_active_count(void) { return CINE_APP->lp_active_count; }
int32_t harness_get_lp_custom_pack(void) { return CINE_APP->lp_custom_pack; }
int32_t harness_get_lp_nav_dir(void) { return CINE_APP->lp_nav_dir; }
uintptr_t harness_get_lp_sd_pkts_ptr(void) { return (uintptr_t)CINE_APP->lp_sd_pkts; }
const char *harness_get_pack_banner(void) { return CINE_APP->pack_banner; }
const char *harness_get_status_text(void) { return CINE_APP->status_text; }
const char *harness_get_look_name(int slot) { return CINE_APP->look_names[slot]; }
uint8_t harness_get_look_cat(int slot) { return CINE_APP->look_cat[slot]; }

void harness_apply_ext_pkt(uint8_t *pkt, int wb_ba, int wb_gm, int split_sh, int split_hi) {
    cine_lut_apply_ext_pkt(pkt, wb_ba, wb_gm, split_sh, split_hi);
}

double harness_bench_ext_pkt(uint8_t *pkt_template, int iters, int wb_ba, int wb_gm, int split_sh, int split_hi) {
    uint8_t work[2048] __attribute__((aligned(16)));
    uint32_t acc = 0u;
    for (int i = 0; i < iters; i++) {
        memcpy(work, pkt_template, 2048);
        cine_lut_apply_ext_pkt(work, wb_ba, wb_gm, split_sh, split_hi);
        acc ^= work[432 + (i & 63)];
    }
    if (acc == 0xdeadbeefu) g_now_ms++;
    return 0.0;
}
"""

C_BRANCH_EXTRAS = r"""
#include "zvc_sd.h"

void harness_lp_teardown(void) { cine_lp_teardown(CINE_APP); }
int32_t harness_apply_hw_adj(int32_t slot) { return cine_lp_apply_hw_adj(CINE_APP, slot); }
uint8_t harness_get_lp_hw_valid(void) { return CINE_APP->lp_hw_valid; }
int16_t harness_get_lp_hw_slot(void) { return CINE_APP->lp_hw_slot; }
uint8_t harness_get_lp_hw_nav_dir(void) { return CINE_APP->lp_hw_nav_dir; }
uintptr_t harness_get_lp_sd_arena_ptr(void) { return (uintptr_t)CINE_APP->lp_sd_arena; }
uint32_t harness_get_lp_sd_arena_bytes(void) { return CINE_APP->lp_sd_arena_bytes; }

void harness_corrupt_fsys_cache_partial(void) {
    struct host_fsys_api_mirror *m = (struct host_fsys_api_mirror *)(void *)CINE_APP->lp_fsys_cache;
    m->base = 0x41800000u;
    m->find_first = 0; /* NULL pointer inside non-zero base must trigger full re-verify */
}

void harness_mutate_sd_entry_meta(int pack_zero_idx, uint32_t new_bytes, uint32_t new_cluster) {
    struct zvc_sd_ctx *sd = (struct zvc_sd_ctx *)(void *)CINE_APP->sd_buf;
    if (pack_zero_idx >= 0 && pack_zero_idx < sd->pack_count) {
        sd->packs[pack_zero_idx].bytes = new_bytes;
        sd->packs[pack_zero_idx].cluster = new_cluster;
    }
}

uint32_t harness_get_sd_diag_code(void) {
    const struct zvc_sd_ctx *sd = (const struct zvc_sd_ctx *)(const void *)CINE_APP->sd_buf;
    return sd->diag_code;
}

int32_t harness_get_sd_pack_count(void) {
    const struct zvc_sd_ctx *sd = (const struct zvc_sd_ctx *)(const void *)CINE_APP->sd_buf;
    return sd->pack_count;
}

void harness_test_zsd_copy(void *dst, const void *src, uint32_t n) {
    zsd_copy(dst, src, n);
}
"""


def _adapt_cine_venc_for_host(src: str, is_branch: bool) -> str:
    """Adapt kernel/cine_venc.c so av-cam.bin RAM [0x635c0000..0x64600000) maps into a
    17 MiB host buffer and every CP15 D-cache clean / DSB barrier is counted accurately."""
    out = src.replace("int init_module(void)", "int venc_kernel_init_module(void)")
    out = out.replace(".init = init_module", ".init = venc_kernel_init_module")
    # Strip ELF section attributes unsupported by Mach-O on macOS
    out = re.sub(r'__attribute__\(\(section\("[^"]+"\),\s*used\)\)', "", out)

    if is_branch:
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
extern uint64_t g_lut_dsb_barriers;
extern uint64_t g_t14_probe_reads;

static inline volatile uint8_t *venc_u8(uint32_t addr) {
    return (volatile uint8_t *)(g_avcam_ram + (addr - 0x63500000u));
}
static inline volatile uint16_t *venc_u16(uint32_t addr) {
    return (volatile uint16_t *)(void *)(g_avcam_ram + (addr - 0x63500000u));
}
static inline volatile uint32_t *venc_u32(uint32_t addr) {
    if (addr >= 0x64180000u && addr < 0x642e0000u) g_t14_probe_reads++;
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
            raise RuntimeError("Could not locate venc_u8..dcache_dsb_barrier in branch cine_venc.c")
        out = out.replace(old_helpers, new_helpers, 1)
        out = out.replace(
            '__asm__ volatile ("dsb sy" ::: "memory");',
            "g_lut_dsb_barriers++;",
        )
    else:
        # Stock cine_venc.c adaptation
        stock_hdr = """extern uint8_t g_avcam_ram[];
extern uint64_t g_mcr_cleans;
extern uint64_t g_dsb_barriers;
extern uint64_t g_lut_dsb_barriers;
extern uint64_t g_t14_probe_reads;

static inline volatile uint8_t *venc_u8(uint32_t addr) {
    return (volatile uint8_t *)(g_avcam_ram + (addr - 0x63500000u));
}
static inline volatile uint16_t *venc_u16(uint32_t addr) {
    return (volatile uint16_t *)(void *)(g_avcam_ram + (addr - 0x63500000u));
}
static inline volatile uint32_t *venc_u32(uint32_t addr) {
    if (addr >= 0x64180000u && addr < 0x642e0000u) g_t14_probe_reads++;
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
        out = out.replace(
            '__asm__ volatile ("dsb sy" ::: "memory");',
            "g_lut_dsb_barriers++;",
        )

    # Adapt find_zvc_ptrs to accept host pointer setup cleanly
    fzp_i0 = out.find("static int find_zvc_ptrs(void) {")
    fzp_i1 = out.find("static long cine_lut_write(")
    if fzp_i0 < 0 or fzp_i1 < 0:
        raise RuntimeError("Could not locate find_zvc_ptrs in cine_venc.c")
    host_fzp = """static int find_zvc_ptrs(void) {
    return (g_zvc_catalog != 0u && g_zvc_grdy != 0u) ? 1 : 0;
}

"""
    return out[:fzp_i0] + host_fzp + out[fzp_i1:]


C_VENC_HARNESS_TAIL = r"""
#include <stdlib.h>
#include <string.h>

#define AVCAM_SPAN_BYTES 0x01100000u /* 17 MiB: covers 0x63500000..0x64600000 */
uint8_t  g_avcam_ram[AVCAM_SPAN_BYTES];
uint64_t g_mcr_cleans = 0;
uint64_t g_dsb_barriers = 0;
uint64_t g_lut_dsb_barriers = 0;
uint64_t g_t14_probe_reads = 0;

static int g_fail_copy_from_user = 0;
static uint8_t g_mock_zvc_cat_arena[4096 + 64] __attribute__((aligned(16)));
static uint8_t g_mock_zvc_grdy_arena[128]      __attribute__((aligned(16)));

static unsigned long host_copy_from_user(void *to, const void *from, unsigned long n) {
    if (g_fail_copy_from_user) return n;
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

void venc_harness_init_ram(int with_t14) {
    memset(g_avcam_ram, 0, sizeof(g_avcam_ram));
    *venc_u32(AVCAM_MAGIC_ADDR) = AVCAM_MAGIC_ORIL;
    for (int i = 0; i < 3; i++) {
        *venc_u32(kVenc4k100m[i] + VENC_OFF_WH) = VENC_WH_4K;
    }
    for (uint32_t i = 0; i < OG_R726_N_UNITS; i++) {
        const og_unit_t *u = &kOgR726Units[i];
        if (u->width == 1u) *venc_u8(u->va) = (uint8_t)u->stock;
        else if (u->width == 2u) *venc_u16(u->va) = (uint16_t)u->stock;
        else *venc_u32(u->va) = u->stock;
    }
    g_t14_rt_ntsc = 0u;
    g_t14_derived_patched = 0;
#ifdef CINE_VENC_IS_BRANCH
    g_t14_scanned = 0;
    g_lut_last_valid = 0;
    memset(g_lut_last, 0, sizeof(g_lut_last));
#endif
    if (with_t14) {
        uint32_t t14 = 0x64201000u;
        *venc_u32(t14 - 0x78u) = 0x000001c7u;
        *venc_u32(t14 + 0u)    = 0x00000344u;
        *venc_u32(t14 + 4u)    = 0x000006b6u;
        *venc_u32(t14 + 8u)    = 0x00000000u;
        *venc_u32(t14 + 12u)   = 0x00000514u;
        *venc_u8(t14 + 0xde4u) = 0x26u;
    }
    memset(g_mock_zvc_cat_arena, 0, sizeof(g_mock_zvc_cat_arena));
    memset(g_mock_zvc_grdy_arena, 0, sizeof(g_mock_zvc_grdy_arena));
    g_zvc_catalog = (uintptr_t)g_mock_zvc_cat_arena;
    g_zvc_grdy    = (uintptr_t)g_mock_zvc_grdy_arena;
    g_fail_copy_from_user = 0;
    (void)venc_kernel_init_module();
}

void venc_harness_set_magic(uint32_t magic) {
    *venc_u32(AVCAM_MAGIC_ADDR) = magic;
}

void venc_harness_corrupt_og_unit(uint32_t idx, uint32_t bad_val) {
    if (idx < OG_R726_N_UNITS) *venc_u32(kOgR726Units[idx].va) = bad_val;
}

void venc_harness_reset_counts(void) {
    g_mcr_cleans = 0;
    g_dsb_barriers = 0;
    g_lut_dsb_barriers = 0;
    g_t14_probe_reads = 0;
}

void venc_harness_get_counts(uint64_t *out4) {
    out4[0] = g_mcr_cleans;
    out4[1] = g_dsb_barriers;
    out4[2] = g_lut_dsb_barriers;
    out4[3] = g_t14_probe_reads;
}

long venc_harness_cmd(const char *cmd, unsigned long n) {
    long long pos = 0;
    return cine_venc_write(0, cmd, n, &pos);
}

void venc_harness_set_lut_ptrs(int avail, int misalign, int fail_cfu) {
    g_fail_copy_from_user = fail_cfu;
    if (!avail) {
        g_zvc_catalog = 0u;
        g_zvc_grdy = 0u;
    } else {
        g_zvc_catalog = (uintptr_t)(g_mock_zvc_cat_arena + (misalign ? 1 : 0));
        g_zvc_grdy    = (uintptr_t)(g_mock_zvc_grdy_arena + (misalign ? 1 : 0));
    }
}

long venc_harness_lut_write(const uint8_t *pkt, unsigned long len) {
    long long pos = 0;
    return cine_lut_write(0, (const char *)pkt, len, &pos);
}

void venc_harness_set_grdy_all(uint8_t val, int misalign) {
    memset(g_mock_zvc_grdy_arena + (misalign ? 1 : 0), val, 36);
}

void venc_harness_get_lut_state(uint8_t *cat0_out, uint8_t *cat1_out, uint8_t *grdy_out, int misalign) {
    uint8_t *c0 = g_mock_zvc_cat_arena + (misalign ? 1 : 0);
    memcpy(cat0_out, c0, 2048);
    memcpy(cat1_out, c0 + 2048, 2048);
    memcpy(grdy_out, g_mock_zvc_grdy_arena + (misalign ? 1 : 0), 36);
}

void venc_harness_clobber_cat0_byte(int off, uint8_t val, int misalign) {
    g_mock_zvc_cat_arena[(misalign ? 1 : 0) + off] = val;
}

uint32_t venc_harness_ram_crc32(void) {
    /* Fast FNV-1a digest over touched av-cam.bin regions */
    uint32_t h = 2166136261u;
    const uint32_t spans[][2] = {
        { 0x635c6000u, 0x100u },
        { 0x63964c80u, 0x40u },
        { 0x63e7d000u, 0x30000u },
        { 0x64200f00u, 0x1000u },
        { 0x645e4500u, 0x1100u },
    };
    for (unsigned int s = 0; s < 5; s++) {
        const uint8_t *p = g_avcam_ram + (spans[s][0] - 0x63500000u);
        for (uint32_t i = 0; i < spans[s][1]; i++) {
            h ^= p[i];
            h *= 16777619u;
        }
    }
    return h;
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
            raw = _adapt_sc6_unit_for_host(raw, "dbl_sc6")
        elif unit == "cine_falsecolor.c":
            raw = _adapt_sc6_unit_for_host(raw, "fc_sc6")
        elif unit == "cine_ogtag.c":
            raw = _adapt_sc6_unit_for_host(raw, "ogt_sc6")
        elif unit == "cine_lookpicker.c" and is_branch:
            raw = raw.replace(
                "int32_t cine_lp_apply_slot(struct cine_app *app, int32_t slot) {",
                "extern int g_simulate_batch_defer;\n"
                "int32_t cine_lp_apply_slot(struct cine_app *app, int32_t slot) {\n"
                "    if (g_simulate_batch_defer) { app->lp_last_rc = 0; return 0; }",
                1,
            )
        dst = src_dir / unit
        dst.write_text(raw, encoding="utf-8")
        c_paths.append(str(dst))

    harness_c = src_dir / "harness.c"
    harness_src = C_SMOD_HARNESS + (C_BRANCH_EXTRAS if is_branch else "")
    harness_c.write_text(harness_src, encoding="utf-8")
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
        raise RuntimeError(f"SMOD host compile failed:\n{r.stderr}")

    lib = ctypes.CDLL(str(out_lib))
    lib.harness_boot.restype = ctypes.c_int
    lib.harness_shutdown.restype = ctypes.c_int
    lib.harness_setup_fsys_fixtures.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.c_int, ctypes.c_int, ctypes.c_uint32, ctypes.c_int,
    ]
    lib.harness_set_sd_pack.argtypes = [
        ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p,
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint8, ctypes.c_int,
    ]
    lib.harness_get_counters.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    lib.harness_set_fail_mmap.argtypes = [ctypes.c_uint32]
    lib.harness_set_apply_einval_once.argtypes = [ctypes.c_int]
    if is_branch:
        lib.harness_set_simulate_batch_defer.argtypes = [ctypes.c_int]
    lib.harness_get_last_apply_word.restype = ctypes.c_uint32
    lib.harness_get_last_apply_zslot.restype = ctypes.c_uint32
    lib.harness_get_last_lut_pkt.argtypes = [ctypes.c_void_p]
    lib.harness_lp_key.argtypes = [ctypes.c_uint32]
    lib.harness_lp_touch.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.harness_menu_key.argtypes = [ctypes.c_uint32]
    lib.harness_get_lp_tab.restype = ctypes.c_int32
    lib.harness_get_lp_sel.restype = ctypes.c_int32
    lib.harness_get_lp_active_count.restype = ctypes.c_int32
    lib.harness_get_lp_custom_pack.restype = ctypes.c_int32
    lib.harness_get_lp_nav_dir.restype = ctypes.c_int32
    lib.harness_get_lp_sd_pkts_ptr.restype = ctypes.c_size_t
    lib.harness_get_pack_banner.restype = ctypes.c_char_p
    lib.harness_get_status_text.restype = ctypes.c_char_p
    lib.harness_get_look_name.argtypes = [ctypes.c_int]
    lib.harness_get_look_name.restype = ctypes.c_char_p
    lib.harness_get_look_cat.argtypes = [ctypes.c_int]
    lib.harness_get_look_cat.restype = ctypes.c_uint8
    lib.harness_apply_ext_pkt.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int
    ]
    lib.harness_bench_ext_pkt.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int
    ]
    lib.harness_bench_ext_pkt.restype = ctypes.c_double

    if is_branch:
        lib.harness_apply_hw_adj.argtypes = [ctypes.c_int32]
        lib.harness_apply_hw_adj.restype = ctypes.c_int32
        lib.harness_get_lp_hw_valid.restype = ctypes.c_uint8
        lib.harness_get_lp_hw_slot.restype = ctypes.c_int16
        lib.harness_get_lp_hw_nav_dir.restype = ctypes.c_uint8
        lib.harness_get_lp_sd_arena_ptr.restype = ctypes.c_size_t
        lib.harness_get_lp_sd_arena_bytes.restype = ctypes.c_uint32
        lib.harness_mutate_sd_entry_meta.argtypes = [ctypes.c_int, ctypes.c_uint32, ctypes.c_uint32]
        lib.harness_get_sd_diag_code.restype = ctypes.c_uint32
        lib.harness_get_sd_pack_count.restype = ctypes.c_int32
        lib.harness_test_zsd_copy.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]

    return lib


def _stage_and_build_venc_lib(stage_dir: Path, is_branch: bool) -> ctypes.CDLL:
    stage_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FW_KRN_DIR / "og_a7c_r726.h", stage_dir / "og_a7c_r726.h")
    raw = (
        (FW_KRN_DIR / "cine_venc.c").read_text(encoding="utf-8")
        if is_branch
        else _git_show_stock("firmware_src/kernel/cine_venc.c")
    )
    adapted = _adapt_cine_venc_for_host(raw, is_branch=is_branch)
    prefix = "#define CINE_VENC_IS_BRANCH 1\n" if is_branch else ""
    venc_c = stage_dir / "cine_venc_host.c"
    venc_c.write_text(prefix + adapted + "\n" + C_VENC_HARNESS_TAIL, encoding="utf-8")

    out_lib = stage_dir / f"libvenc_{'branch' if is_branch else 'stock'}{_shared_ext()}"
    cc = _find_host_cc()
    rv = subprocess.run(
        [
            cc, "-Os", "-fPIC", "-shared",
            "-Wno-unused-function", "-Wno-unused-parameter",
            f"-I{stage_dir}", str(venc_c), "-o", str(out_lib),
        ],
        capture_output=True,
        text=True,
    )
    if rv.returncode != 0:
        raise RuntimeError(f"VENC host compile failed:\n{rv.stderr}")
    lib = ctypes.CDLL(str(out_lib))
    lib.venc_harness_init_ram.argtypes = [ctypes.c_int]
    lib.venc_harness_set_magic.argtypes = [ctypes.c_uint32]
    lib.venc_harness_corrupt_og_unit.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    lib.venc_harness_get_counts.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    lib.venc_harness_cmd.argtypes = [ctypes.c_char_p, ctypes.c_ulong]
    lib.venc_harness_cmd.restype = ctypes.c_long
    lib.venc_harness_set_lut_ptrs.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lib.venc_harness_lut_write.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    lib.venc_harness_lut_write.restype = ctypes.c_long
    lib.venc_harness_set_grdy_all.argtypes = [ctypes.c_uint8, ctypes.c_int]
    lib.venc_harness_get_lut_state.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
    lib.venc_harness_clobber_cat0_byte.argtypes = [ctypes.c_int, ctypes.c_uint8, ctypes.c_int]
    lib.venc_harness_ram_crc32.restype = ctypes.c_uint32
    return lib


def _set_sd_pack(
    lib: ctypes.CDLL,
    idx: int,
    name: str | bytes,
    short_name: str | bytes,
    blob: bytes,
    cluster: int,
    no_fat_chain: int = 0,
    fail_read: int = 0,
) -> None:
    nm_b = name.encode("utf-8") if isinstance(name, str) else name
    sn_b = short_name.encode("utf-8") if isinstance(short_name, str) else short_name
    lib.harness_set_sd_pack(idx, nm_b, sn_b, blob, len(blob), cluster, no_fat_chain, fail_read)


def _get_smod_counters(lib: ctypes.CDLL) -> tuple[int, ...]:
    arr = (ctypes.c_uint64 * 10)()
    lib.harness_get_counters(arr)
    return tuple(int(arr[i]) for i in range(10))


def _get_venc_counts(lib: ctypes.CDLL) -> tuple[int, int, int, int]:
    arr = (ctypes.c_uint64 * 4)()
    lib.venc_harness_get_counts(arr)
    return int(arr[0]), int(arr[1]), int(arr[2]), int(arr[3])


KEY_ENTER_PRESS = 0x15010042
KEY_UP_PRESS    = 0x15010052
KEY_DOWN_PRESS  = 0x15010062
KEY_RIGHT_PRESS = 0x15010072
KEY_LEFT_PRESS  = 0x15010082
KEY_WHEEL_CW    = 0x15010092
KEY_WHEEL_CCW   = 0x150100A2


class TestFirmwareLookPickerAndVenc(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory[str] | None = None
    stock: ctypes.CDLL
    branch: ctypes.CDLL
    venc_stock: ctypes.CDLL
    venc_branch: ctypes.CDLL
    fsys_so_4096: bytes
    proc_maps_blob: bytes
    real_packs: list[tuple[str, bytes]]

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="abaycine_lp_venc_")
        root = Path(cls._tmpdir.name)
        cls.stock = _stage_and_build_smod_lib(root / "smod_stock", is_branch=False)
        cls.branch = _stage_and_build_smod_lib(root / "smod_branch", is_branch=True)
        cls.venc_stock = _stage_and_build_venc_lib(root / "venc_stock", is_branch=False)
        cls.venc_branch = _stage_and_build_venc_lib(root / "venc_branch", is_branch=True)
        cls.fsys_so_4096 = _make_fsys_4096_matching_fnv(0x6AD1D18A)
        cls.proc_maps_blob = _make_realistic_proc_maps(36400)

        cls.real_packs = []
        if LUT_PACKS_DIR.is_dir():
            for p in sorted(LUT_PACKS_DIR.glob("*.BIN")):
                cls.real_packs.append((p.name, p.read_bytes()))
        while len(cls.real_packs) < 4:
            k = len(cls.real_packs) + 1
            cls.real_packs.append(
                (
                    f"{k}_SYNTH_3D.BIN",
                    _build_zvlook01_bundle([(f"id_{k}_{j}", f"Fuji Look {j}", k * 31 + j) for j in range(18)]),
                )
            )

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._tmpdir is not None:
            cls._tmpdir.cleanup()
            cls._tmpdir = None

    def _reset_libs(self, mount_mask: int = 1, avail: int = 1, sig_ok: int = 1, posix_mnt: int = 0) -> None:
        self.branch.harness_set_simulate_batch_defer(0)
        for lib in (self.stock, self.branch):
            lib.harness_set_fail_mmap(0)
            lib.harness_set_apply_einval_once(0)
            lib.harness_clear_sd_packs()
            lib.harness_setup_fsys_fixtures(
                self.fsys_so_4096,
                428492,
                self.proc_maps_blob,
                len(self.proc_maps_blob),
                avail,
                sig_ok,
                mount_mask,
                posix_mnt,
            )
            self.assertEqual(lib.harness_boot(), 0)

    def test_01_armv7_cortex_a5_cross_compile_relocs_symbols_and_payload_clean(self) -> None:
        # payload/* must have 0 bytes diff vs b3fcd71
        diff_payload = subprocess.run(
            ["git", "diff", "b3fcd71", "--", "payload/"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(diff_payload.stdout, "", "payload/* must remain 100% untouched")

        clang = shutil.which("clang")
        if not clang:
            self.skipTest("clang not available on PATH")
        probe = subprocess.run(
            [clang, "--target=armv7-none-eabi", "-mcpu=cortex-a5", "-mthumb", "-x", "c", "-c", "-", "-o", os.devnull],
            input="int x;\n",
            capture_output=True,
            text=True,
        )
        if probe.returncode != 0:
            self.skipTest(f"clang lacks armv7-none-eabi target: {probe.stderr.strip()}")

        cflags = [
            "--target=armv7-none-eabi",
            "-mcpu=cortex-a5",
            "-mthumb",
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

        objdump = shutil.which("llvm-objdump") or shutil.which("objdump")

        with tempfile.TemporaryDirectory(prefix="abaycine_armv7_") as td:
            tdir = Path(td)
            targets = [(FW_SRC_DIR / u, False) for u in FW_C_UNITS] + [(FW_KRN_DIR / "cine_venc.c", True)]
            for src_path, is_ko in targets:
                obj_path = tdir / f"{src_path.stem}.o"
                res = subprocess.run(
                    [clang, *cflags, "-c", str(src_path), "-o", str(obj_path)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, f"{src_path.name} failed ARMv7 compile:\n{res.stderr}")
                relocs, undefs = _parse_elf32_relocs_and_undef_syms(obj_path.read_bytes())

                for sym in undefs:
                    for bad_sym in forbidden_syms:
                        self.assertNotIn(bad_sym, sym, f"{src_path.name} references external {sym}")

                bad_reloc_set = forbidden_ko_relocs if is_ko else forbidden_smod_relocs
                for sec, _, rdesc in relocs:
                    if sec.startswith(".debug"):
                        continue
                    for bad_rel in bad_reloc_set:
                        self.assertNotIn(bad_rel, rdesc, f"{src_path.name} has forbidden reloc {rdesc} in {sec}")

                if objdump:
                    od = subprocess.run([objdump, "-r", "-t", str(obj_path)], capture_output=True, text=True, check=True).stdout
                    for line in od.splitlines():
                        if "*UND*" in line:
                            tok = line.split()[-1]
                            self.assertNotIn(tok, ("memset", "memcpy"), f"{src_path.name} has undefined {tok}")
                            self.assertFalse(tok.startswith("__aeabi_mem"), f"{src_path.name} has undefined {tok}")
                    for bad_rel in bad_reloc_set:
                        self.assertNotIn(bad_rel, od, f"{src_path.name} objdump shows {bad_rel}")

            # Probe exact ARM32 struct cine_app size and status_magic offset 0
            probe_c = tdir / "abi_probe.c"
            probe_o = tdir / "abi_probe.o"
            probe_c.write_text(
                '#include "cine_state.h"\n'
                '__attribute__((used, section(".probe")))\n'
                "const uint32_t k_abi[4] = {\n"
                "    0xC14E535Au,\n"
                "    (uint32_t)sizeof(struct cine_app),\n"
                "    (uint32_t)__builtin_offsetof(struct cine_app, status_magic),\n"
                "    (uint32_t)sizeof(((struct cine_app *)0)->lp_fsys_cache)\n"
                "};\n",
                encoding="utf-8",
            )
            subprocess.run([clang, *cflags, "-c", str(probe_c), "-o", str(probe_o)], check=True)
            raw_elf = probe_o.read_bytes()
            idx = raw_elf.find(struct.pack("<I", 0xC14E535A))
            self.assertGreaterEqual(idx, 0)
            _, sz_app, off_status, sz_fcache = struct.unpack_from("<4I", raw_elf, idx)
            self.assertEqual(off_status, 0, "status_magic must remain at offset 0")
            self.assertLessEqual(sz_app, 98304, f"sizeof(struct cine_app)={sz_app} exceeds 98304 B")
            self.assertEqual(sz_fcache, 32, "ARM32 lp_fsys_cache must be 32 B")

    def test_02_zvc_sd_scan_cached_87_to_0_warm_syscalls_and_fail_closed_cases(self) -> None:
        self._reset_libs(mount_mask=1, avail=1, sig_ok=1, posix_mnt=0)
        for lib in (self.stock, self.branch):
            for idx, (nm, blob) in enumerate(self.real_packs[:4]):
                _set_sd_pack(lib, idx, nm, f"PACK{idx + 1}.BIN", blob, 100 + idx * 20)
            lib.harness_lp_open()

        # Tap top-bar SD tab (x=477, y=28 -> button index 6 = SD)
        self.stock.harness_reset_counters()
        self.stock.harness_lp_touch(477, 28)
        s_cold = _get_smod_counters(self.stock)
        # Stock: 4 /mnt opens + 1 mmap + 5 fsys.so + 1 maps open + 72x512B maps reads + 1 close + 1 munmap + 1 DTA mmap + 1 DTA munmap = 87 syscalls!
        self.assertEqual(s_cold[0], 87)
        self.assertEqual(s_cold[1], 2)  # 2 mmaps (page + DTA)
        self.assertEqual(s_cold[2], 2)  # 2 munmaps

        # Branch cold scan: skips 4 /mnt opens, reads maps in 3584B chunks (11 reads), uses stack DTA (1 mmap total)
        self.branch.harness_reset_counters()
        self.branch.harness_lp_touch(477, 28)
        b_cold = _get_smod_counters(self.branch)
        self.assertLessEqual(b_cold[0], 20)
        self.assertEqual(b_cold[1], 1)  # 0 DTA mmap!
        self.assertEqual(b_cold[2], 1)
        self.assertEqual(self.branch.harness_get_sd_pack_count(), 4)
        self.assertEqual(self.branch.harness_get_pack_banner(), b"SD: 4 packs in /ZVC/")

        # Warm SD tab entries: toggle back to ALL (x=100, y=28) and back to SD (x=477, y=28) 5 times
        for _ in range(5):
            self.stock.harness_lp_touch(100, 28)
            self.stock.harness_reset_counters()
            self.stock.harness_lp_touch(477, 28)
            self.assertEqual(_get_smod_counters(self.stock)[0], 87)

            self.branch.harness_lp_touch(100, 28)
            self.branch.harness_reset_counters()
            self.branch.harness_lp_touch(477, 28)
            b_warm = _get_smod_counters(self.branch)
            self.assertEqual(b_warm[0], 0, "Warm zvc_sd_scan_cached must perform 0 Linux syscalls!")
            self.assertEqual(b_warm[1], 0, "Warm zvc_sd_scan_cached must perform 0 mmap2 calls!")
            self.assertEqual(self.branch.harness_get_sd_pack_count(), 4)

        # Unmounted card (0xE1000000) and empty /ZVC/ (0xE3000000) on warm cache still perform 0 syscalls (skip /mnt probes)
        self.branch.harness_setup_fsys_fixtures(
            self.fsys_so_4096, 428492, self.proc_maps_blob, len(self.proc_maps_blob), 1, 1, 0, 0
        )
        self.branch.harness_lp_touch(100, 28)
        self.branch.harness_reset_counters()
        self.branch.harness_lp_touch(477, 28)
        self.assertEqual(_get_smod_counters(self.branch)[0], 0)
        self.assertEqual(self.branch.harness_get_sd_diag_code() & 0xFF000000, 0xE1000000)
        self.assertEqual(self.branch.harness_get_pack_banner(), b"No .BIN in /ZVC/")

        self.branch.harness_clear_sd_packs()
        self.branch.harness_setup_fsys_fixtures(
            self.fsys_so_4096, 428492, self.proc_maps_blob, len(self.proc_maps_blob), 1, 1, 1, 0
        )
        self.branch.harness_lp_touch(100, 28)
        self.branch.harness_reset_counters()
        self.branch.harness_lp_touch(477, 28)
        self.assertEqual(_get_smod_counters(self.branch)[0], 0)
        self.assertEqual(self.branch.harness_get_sd_diag_code() >> 24, 0xE2)

        # Directory present with only non-.BIN file -> 0xE3000000 and still 0 syscalls
        _set_sd_pack(self.branch, 0, "README.TXT", "README.TXT", b"hello", 10)
        self.branch.harness_lp_touch(100, 28)
        self.branch.harness_reset_counters()
        self.branch.harness_lp_touch(477, 28)
        self.assertEqual(_get_smod_counters(self.branch)[0], 0)
        self.assertEqual(self.branch.harness_get_sd_diag_code(), 0xE3000000)

        # Partial/corrupted lp_fsys_cache (non-zero base, NULL fn ptr) re-verifies cleanly
        nm0, blob0 = self.real_packs[0]
        _set_sd_pack(self.branch, 0, nm0, "PACK1.BIN", blob0, 100)
        self.branch.harness_corrupt_fsys_cache_partial()
        self.branch.harness_lp_touch(100, 28)
        self.branch.harness_reset_counters()
        self.branch.harness_lp_touch(477, 28)
        self.assertGreater(_get_smod_counters(self.branch)[0], 0)
        self.assertEqual(self.branch.harness_get_sd_pack_count(), 1)
        # Next warm call is back to 0 syscalls
        self.branch.harness_lp_touch(100, 28)
        self.branch.harness_reset_counters()
        self.branch.harness_lp_touch(477, 28)
        self.assertEqual(_get_smod_counters(self.branch)[0], 0)

        # Fail-closed fallback: when libInfraFsys.so signature/FNV fails, clears cache and falls back to POSIX /mnt/mmca1/ZVC
        self._reset_libs(mount_mask=1, avail=1, sig_ok=0, posix_mnt=1)
        _set_sd_pack(self.branch, 0, nm0, "PACK1.BIN", blob0, 0)
        self.branch.harness_lp_open()
        self.branch.harness_lp_touch(477, 28)
        self.assertEqual(self.branch.harness_get_sd_pack_count(), 1)
        self.assertEqual(self.branch.harness_get_sd_diag_code() >> 24, 0xF0)

    def test_03_zsd_copy_word_wide_and_unaligned_parity(self) -> None:
        guard = 32
        cap = 4300
        src_bytes = bytes(((i * 97 + 13) ^ (i >> 4)) & 0xFF for i in range(cap))
        src_buf = (ctypes.c_uint8 * cap).from_buffer_copy(src_bytes)
        dst_buf = (ctypes.c_uint8 * cap)()
        s_addr = ctypes.addressof(src_buf)
        d_addr = ctypes.addressof(dst_buf)

        sizes = list(range(0, 69)) + [127, 128, 129, 511, 512, 513, 2004, 2047, 2048, 2049, 4096]
        for sa in range(8):
            for da in range(8):
                for n in sizes:
                    span = guard + da + n + guard
                    ctypes.memset(d_addr, 0xA5, span)
                    self.branch.harness_test_zsd_copy(d_addr + guard + da, s_addr + guard + sa, n)
                    got = ctypes.string_at(d_addr, span)
                    exp = b"\xA5" * (guard + da) + src_bytes[guard + sa : guard + sa + n] + b"\xA5" * guard
                    self.assertEqual(got, exp, f"zsd_copy mismatch sa={sa} da={da} n={n}")

    def test_04_lp_classify_look_name_exact_priority_parity(self) -> None:
        # Build a 500+ adversarial look-name corpus testing priority FUJI -> SONY -> CINE -> FILM
        tokens = [
            "Fuji", "PROVIA", "velvia", "Astia", "Classic", "Pro Neg", "Nostalgic", "Reala", "Acros", "NC",
            "Sony", "ZV", "Cinetone", "FL2", "FL3",
            "Cine", "Eterna", "Venice", "ARRI", "Alexa", "HNCS", "Bleach", "Eastman", "SLog", "LogC", "Teal",
            "Film", "Negative", "Positive", "GR ", "Kodak", "Portra", "Gold", "Ektar", "Leica", "Hassel", "Ricoh", "Ilford",
            "M2_ST", "Neutral", "IceBlue", "G9_MonoD", "PX_Vibrant", "GR_Vivid", "CineD2",
        ]
        rng = random.Random(0xA7C203)
        names: list[str] = list(tokens)
        for i in range(460):
            parts = [rng.choice(tokens) for _ in range(rng.randint(1, 4))]
            sep = rng.choice(["_", " ", "-", ""])
            nm = sep.join(parts)
            if i % 3 == 0:
                nm = nm.upper()
            elif i % 3 == 1:
                nm = nm.lower()
            names.append(nm[:31])

        # Import in batches of 18 looks into both stock and branch and verify 100% look_cat[1..cnt] parity
        self._reset_libs(mount_mask=1, avail=1, sig_ok=1, posix_mnt=0)
        for batch_start in range(0, len(names), 18):
            chunk = names[batch_start : batch_start + 18]
            bundle = _build_zvlook01_bundle(
                [(f"k_{batch_start}_{j}", nm, j + 1) for j, nm in enumerate(chunk)]
            )
            for lib in (self.stock, self.branch):
                _set_sd_pack(lib, 0, f"CAT_{batch_start}.BIN", "CAT.BIN", bundle, 50 + batch_start)
                lib.harness_lp_open()
                lib.harness_lp_touch(477, 28)  # enter SD tab
                # Row 0 is Built-in 56, Row 1 (y=130, x=80) is Pack 1
                lib.harness_lp_touch(80, 130)

            for slot in range(1, len(chunk) + 1):
                s_cat = self.stock.harness_get_look_cat(slot)
                b_cat = self.branch.harness_get_look_cat(slot)
                self.assertEqual(
                    b_cat, s_cat,
                    f"Category mismatch for {chunk[slot - 1]!r}: branch={b_cat} vs stock={s_cat}",
                )

    def test_05_lru_4way_sd_pack_arena_hits_eviction_mutation_crc_oom_and_teardown(self) -> None:
        self._reset_libs(mount_mask=1, avail=1, sig_ok=1, posix_mnt=0)
        packs5 = list(self.real_packs[:4]) + [
            (
                "5_EXTRA_FILM.BIN",
                _build_zvlook01_bundle([(f"ex_{j}", f"Kodak Portra {j}", 90 + j) for j in range(18)]),
            )
        ]
        for lib in (self.stock, self.branch):
            for idx, (nm, blob) in enumerate(packs5):
                _set_sd_pack(lib, idx, nm, f"PK{idx + 1}.BIN", blob, 200 + idx * 32)
            lib.harness_lp_open()

        # Lazy allocation: 0 arena bytes before first SD pack import
        self.assertEqual(self.branch.harness_get_lp_sd_arena_ptr(), 0)
        self.assertEqual(self.branch.harness_get_lp_sd_arena_bytes(), 0)

        def _import_pack_via_ui(lib: ctypes.CDLL, pack_1_based: int) -> None:
            if lib.harness_get_lp_tab() != 2:  # LP_TAB_IMPORT == 2
                lib.harness_lp_touch(477, 28)
            lib.harness_lp_touch(80, 75 + pack_1_based * 54)

        # Cold-import Packs 1..4 into both stock and branch; check byte-exact LUT packet parity
        bank_ptrs: dict[int, int] = {}
        for p_idx in (1, 2, 3, 4):
            self.stock.harness_reset_counters()
            _import_pack_via_ui(self.stock, p_idx)
            s_pkt = (ctypes.c_uint8 * 2048)()
            self.stock.harness_get_last_lut_pkt(s_pkt)

            self.branch.harness_reset_counters()
            _import_pack_via_ui(self.branch, p_idx)
            b_cnt = _get_smod_counters(self.branch)
            b_pkt = (ctypes.c_uint8 * 2048)()
            self.branch.harness_get_last_lut_pkt(b_pkt)

            self.assertGreater(b_cnt[8], 0, f"Cold import of Pack {p_idx} must read from SD")
            if p_idx == 1:
                self.assertEqual(self.branch.harness_get_lp_sd_arena_bytes(), 262144)
                # 1 mmap for fsys_resolve on first SD scan + 1 mmap for 262144B arena
            else:
                # 0 mmaps and 0 munmaps on subsequent cold imports!
                self.assertEqual(b_cnt[1], 0)
                self.assertEqual(b_cnt[2], 0)
            self.assertEqual(bytes(b_pkt), bytes(s_pkt))
            self.assertEqual(self.branch.harness_get_status_text(), self.stock.harness_get_status_text())
            bank_ptrs[p_idx] = self.branch.harness_get_lp_sd_pkts_ptr()

        self.assertEqual(len(set(bank_ptrs.values())), 4, "4 cached packs must occupy 4 distinct arena banks")

        # Warm hits across Packs 1..4 AND switching to Built-in 56 (row 0) and back -> 0 SD reads, 0 syscalls!
        for p_idx in (3, 1, 4, 2):
            self.branch.harness_reset_counters()
            _import_pack_via_ui(self.branch, p_idx)
            b_hit = _get_smod_counters(self.branch)
            self.assertEqual(b_hit[8], 0, f"Warm hit on Pack {p_idx} must do 0 SD reads")
            self.assertEqual(b_hit[9], 0, f"Warm hit on Pack {p_idx} must read 0 SD bytes")
            self.assertEqual(b_hit[0], 0, f"Warm hit on Pack {p_idx} must do 0 zsd syscalls")
            self.assertEqual(self.branch.harness_get_lp_sd_pkts_ptr(), bank_ptrs[p_idx])

        # Switch to Built-in 56 (pack_idx = 0, row 0 at y=75) -> frees nothing -> switch back to Pack 1 -> 0 SD reads!
        _import_pack_via_ui(self.branch, 0)
        self.assertEqual(self.branch.harness_get_lp_custom_pack(), 0)
        self.assertEqual(self.branch.harness_get_lp_active_count(), 56)
        self.assertNotEqual(self.branch.harness_get_lp_sd_arena_ptr(), 0)

        self.branch.harness_reset_counters()
        _import_pack_via_ui(self.branch, 1)
        self.assertEqual(_get_smod_counters(self.branch)[8], 0, "Return from Built-in 56 to cached Pack 1 must do 0 SD reads")

        # Current LRU order from oldest to newest: Pack 3 (oldest), Pack 4, Pack 2, Pack 1 (newest).
        # Corrupt 5th pack BEFORE eviction must fail closed in stage buffer without evicting Pack 3 or breaking active Pack 1!
        bad_crc_blob = _build_zvlook01_bundle([("bad0", "Bad CRC", 1)], corrupt_file_crc=True)
        _set_sd_pack(self.branch, 4, "5_EXTRA_FILM.BIN", "PK5.BIN", bad_crc_blob, 328)
        _import_pack_via_ui(self.branch, 5)
        self.assertEqual(self.branch.harness_get_pack_banner(), b"CRC mismatch")
        self.assertEqual(self.branch.harness_get_lp_custom_pack(), 1)
        self.assertEqual(self.branch.harness_get_lp_sd_pkts_ptr(), bank_ptrs[1], "Active Pack 1 must remain intact on CRC failure")

        # Pack 3 must STILL be a warm 0-read hit because failed Pack 5 never evicted it!
        self.branch.harness_reset_counters()
        _import_pack_via_ui(self.branch, 3)
        self.assertEqual(_get_smod_counters(self.branch)[8], 0)

        # Now LRU oldest is Pack 4 (order: 4, 2, 1, 3). Restore valid Pack 5 and import it -> evicts Pack 4!
        nm5, blob5 = packs5[4]
        _set_sd_pack(self.branch, 4, nm5, "PK5.BIN", blob5, 328)
        self.branch.harness_reset_counters()
        _import_pack_via_ui(self.branch, 5)
        self.assertGreater(_get_smod_counters(self.branch)[8], 0)
        self.assertEqual(self.branch.harness_get_lp_sd_pkts_ptr(), bank_ptrs[4], "LRU victim Pack 4 bank should be reused")

        # Packs 2, 1, 3, 5 are all 0-read hits; evicted Pack 4 requires 1 fresh SD read
        for keep_idx in (2, 1, 3, 5):
            self.branch.harness_reset_counters()
            _import_pack_via_ui(self.branch, keep_idx)
            self.assertEqual(_get_smod_counters(self.branch)[8], 0)

        self.branch.harness_reset_counters()
        _import_pack_via_ui(self.branch, 4)
        self.assertGreater(_get_smod_counters(self.branch)[8], 0, "Evicted Pack 4 must re-read from SD")

        # Mutate Pack 5 on SD to a corrupt-CRC bundle with new byte length: must miss, invalidate Pack 5, and fail closed
        mut_bad = _build_zvlook01_bundle([("m1", "Mut1", 1), ("m2", "Mut2", 2)], corrupt_rec_crc=True)
        _set_sd_pack(self.branch, 4, nm5, "PK5.BIN", mut_bad, 500)
        _import_pack_via_ui(self.branch, 5)
        self.assertEqual(self.branch.harness_get_pack_banner(), b"CRC mismatch")

        # Teardown via cine_life(0) must unmap 262,144 B arena leaving 0 live mmap bytes
        self.assertEqual(_get_smod_counters(self.branch)[3], 262144)
        self.assertEqual(self.branch.harness_shutdown(), 0)
        self.assertEqual(_get_smod_counters(self.branch)[3], 0, "cine_lp_teardown must free 100% of mmap bytes")
        self.assertEqual(self.branch.harness_get_lp_sd_arena_ptr(), 0)
        self.assertEqual(self.branch.harness_get_lp_sd_pkts_ptr(), 0)

        # Fallback when 262,144 B mmap2 fails: 65,536 B lp_sd_pkts + buf fallback succeeds and frees cleanly on shutdown
        self._reset_libs(mount_mask=1, avail=1, sig_ok=1, posix_mnt=0)
        self.branch.harness_set_fail_mmap(262144)
        nm0, blob0 = self.real_packs[0]
        _set_sd_pack(self.branch, 0, nm0, "PK1.BIN", blob0, 100)
        self.branch.harness_lp_open()
        _import_pack_via_ui(self.branch, 1)
        self.assertEqual(self.branch.harness_get_lp_sd_arena_ptr(), 0)
        self.assertNotEqual(self.branch.harness_get_lp_sd_pkts_ptr(), 0)
        self.assertEqual(self.branch.harness_get_pack_banner(), b"Imported SD pack OK")
        self.assertEqual(_get_smod_counters(self.branch)[3], 65536)
        self.assertEqual(self.branch.harness_shutdown(), 0)
        self.assertEqual(_get_smod_counters(self.branch)[3], 0)

    def test_06_hw_isp_register_only_tune_ab_toggle_einval_and_slot_coherence(self) -> None:
        self._reset_libs()
        for lib in (self.stock, self.branch):
            lib.harness_lp_open()
            # Select Look 1 (DOWN) then enter Zone 2 Tune bar (ENTER)
            lib.harness_lp_key(KEY_DOWN_PRESS)
            lib.harness_lp_key(KEY_ENTER_PRESS)

        self.assertEqual(self.branch.harness_get_lp_sel(), 1)
        self.assertEqual(self.branch.harness_get_lp_hw_valid(), 1)
        self.assertEqual(self.branch.harness_get_lp_hw_slot(), 1)

        # Sweep all 6 hardware ISP axes (STR, CON, HI, SHD, FAD, SAT -> first 6 in kTuneOrder) x 4 clicks each = 24 steps
        self.stock.harness_reset_counters()
        self.branch.harness_reset_counters()
        for axis_step in range(6):
            for click in range(4):
                key = KEY_WHEEL_CCW if (axis_step == 0 and click < 2) else KEY_WHEEL_CW
                self.stock.harness_lp_key(key)
                self.branch.harness_lp_key(key)
                self.assertEqual(
                    self.branch.harness_get_last_apply_word(),
                    self.stock.harness_get_last_apply_word(),
                )
            if axis_step < 5:
                self.stock.harness_lp_key(KEY_RIGHT_PRESS)
                self.branch.harness_lp_key(KEY_RIGHT_PRESS)

        s_cnt = _get_smod_counters(self.stock)
        b_cnt = _get_smod_counters(self.branch)
        self.assertEqual(s_cnt[5], 24, "Stock writes /proc/cine_lut on all 24 HW tune steps")
        self.assertEqual(b_cnt[5], 0, "Branch must perform 0 /proc/cine_lut writes across all 24 HW tune steps!")
        self.assertEqual(b_cnt[7], 24, "Branch must issue 24 direct ZVC_FD_APPLY register writes")
        self.assertEqual(self.branch.harness_get_status_text(), self.stock.harness_get_status_text())

        # Step onto extended axis #7 (PAR_WB_BA): must invalidate, write /proc/cine_lut once, and re-cache
        self.stock.harness_lp_key(KEY_RIGHT_PRESS)
        self.branch.harness_lp_key(KEY_RIGHT_PRESS)
        self.branch.harness_reset_counters()
        self.stock.harness_lp_key(KEY_WHEEL_CW)
        self.branch.harness_lp_key(KEY_WHEEL_CW)
        self.assertEqual(_get_smod_counters(self.branch)[5], 1, "Extended axis WB_BA must reload /proc/cine_lut")
        self.assertEqual(self.branch.harness_get_lp_hw_valid(), 1)
        s_pkt = (ctypes.c_uint8 * 2048)()
        b_pkt = (ctypes.c_uint8 * 2048)()
        self.stock.harness_get_last_lut_pkt(s_pkt)
        self.branch.harness_get_last_lut_pkt(b_pkt)
        self.assertEqual(bytes(b_pkt), bytes(s_pkt))

        # Return to HW axis (LEFT -> PAR_SATURATION) on that WB-toned look: 0 /proc/cine_lut writes again!
        self.branch.harness_lp_key(KEY_LEFT_PRESS)
        self.branch.harness_reset_counters()
        self.branch.harness_lp_key(KEY_WHEEL_CCW)
        self.assertEqual(_get_smod_counters(self.branch)[5], 0)

        # A/B toggle via center Live View tap (x=350, y=220) back and forth 6 times -> 0 /proc/cine_lut writes!
        self.branch.harness_reset_counters()
        for _ in range(6):
            self.branch.harness_lp_touch(350, 220)
        self.assertEqual(_get_smod_counters(self.branch)[5], 0, "A/B toggle Orig<->Look must do 0 /proc/cine_lut writes")
        self.assertEqual(_get_smod_counters(self.branch)[7], 6)

        # Reset active adj: reloads neutral LUT once and re-arms lp_hw_valid = 1
        self.branch.harness_reset_counters()
        self.branch.harness_reset_active_adj()
        self.assertEqual(_get_smod_counters(self.branch)[5], 1)
        self.assertEqual(self.branch.harness_get_lp_hw_valid(), 1)

        # -22 (-EINVAL) recovery on fast path (both target > 0 and target == 0)
        self.branch.harness_reset_counters()
        self.branch.harness_set_apply_einval_once(1)
        self.assertEqual(self.branch.harness_apply_hw_adj(1), 0)
        self.assertEqual(_get_smod_counters(self.branch)[5], 1, "-22 on fast path must re-init catalog & reload LUT")
        self.assertEqual(self.branch.harness_get_lp_hw_valid(), 1)

        self.branch.harness_reset_counters()
        self.branch.harness_set_apply_einval_once(1)
        self.assertEqual(self.branch.harness_apply_hw_adj(0), 0)
        self.assertEqual(self.branch.harness_get_lp_hw_valid(), 0)

        # Even/odd lp_select_slot coherence: select slot 1, then 2 even switches (1 -> 2 -> 3) returning to same lp_nav_dir
        self.branch.harness_lp_key(KEY_ENTER_PRESS)  # exit Zone 2 -> Zone 1
        self.branch.harness_lp_touch(80, 75)  # row 0 = Look 1
        dir_slot1 = self.branch.harness_get_lp_nav_dir()
        self.branch.harness_lp_key(KEY_DOWN_PRESS)  # Look 2 (odd switch)
        self.assertNotEqual(self.branch.harness_get_lp_nav_dir(), dir_slot1)
        self.branch.harness_lp_key(KEY_DOWN_PRESS)  # Look 3 (even switch -> same lp_nav_dir as Look 1!)
        self.assertEqual(self.branch.harness_get_lp_nav_dir(), dir_slot1)
        self.assertEqual(self.branch.harness_get_lp_hw_slot(), 3)
        # Applying slot 1 now MUST NOT falsely hit stale slot 1 despite matching lp_nav_dir!
        self.branch.harness_reset_counters()
        self.assertEqual(self.branch.harness_apply_hw_adj(1), 0)
        self.assertEqual(_get_smod_counters(self.branch)[5], 1, "Must reload Slot 1 after even slot switches!")
        self.assertEqual(self.branch.harness_get_lp_hw_slot(), 1)

        # cine_menu.c CM_TAB_LOOK quick strength / A/B invalidates lp_hw_valid cleanly
        self.branch.harness_menu_key(KEY_DOWN_PRESS)   # CM_TAB_HUD -> CM_TAB_LOOK
        self.branch.harness_menu_key(KEY_RIGHT_PRESS)  # focus items
        self.branch.harness_menu_key(KEY_DOWN_PRESS)   # item 1: Quick Strength
        self.branch.harness_menu_key(KEY_ENTER_PRESS)
        self.assertEqual(self.branch.harness_get_lp_hw_valid(), 0)

        # Batch-coalesced deferred-commit coherence: when cine_lp_apply_slot defers without toggling lp_nav_dir,
        # cine_lp_apply_hw_adj MUST NOT mark lp_hw_valid = 1 prematurely!
        self.branch.harness_set_simulate_batch_defer(1)
        self.assertEqual(self.branch.harness_apply_hw_adj(4), 0)
        self.assertEqual(self.branch.harness_get_lp_hw_valid(), 0)
        self.branch.harness_set_simulate_batch_defer(0)
        self.assertEqual(self.branch.harness_apply_hw_adj(4), 0)
        self.assertEqual(self.branch.harness_get_lp_hw_valid(), 1)
        self.assertEqual(self.branch.harness_get_lp_hw_slot(), 4)

    def test_07_cine_lut_apply_ext_pkt_bit_exact_14641_combos_and_1200_adversarial_pkts(self) -> None:
        rng = random.Random(0xC14E707)
        # 1. Exhaustive (-5..+5)^4 = 14,641 parameter combinations on a worst-case boundary packet
        boundary_pkt = bytearray(2048)
        struct.pack_into("<II", boundary_pkt, 0, 7, 0)
        mat_vals = [-4096, -2048, -1024, -1, 0, 1, 1024, 2047, 4096]
        for i, mv in enumerate(mat_vals):
            struct.pack_into("<h", boundary_pkt, 8 + i * 2, mv)
        lane_interesting = [0x00, 0x01, 0x3E, 0x3F, 0x40, 0x41, 0x42, 0x7F, 0x80, 0xC0, 0xC1, 0xFF]
        for idx in range(405):
            b0 = lane_interesting[idx % len(lane_interesting)]
            b1 = lane_interesting[(idx // 3) % len(lane_interesting)]
            b2 = lane_interesting[(idx // 9) % len(lane_interesting)]
            b3 = 0xFF if (idx % 5 == 0) else 0x00  # dirty top byte
            struct.pack_into("<I", boundary_pkt, 428 + idx * 4, b0 | (b1 << 8) | (b2 << 16) | (b3 << 24))

        s_buf = (ctypes.c_uint8 * 2056)()
        b_buf = (ctypes.c_uint8 * 2056)()
        s_base = ctypes.addressof(s_buf)
        b_base = ctypes.addressof(b_buf)
        raw_boundary = bytes(boundary_pkt)

        # Sample full (-5..+5)^4 grid across cycling alignments 0..3!
        combo_idx = 0
        for wb_ba in range(-5, 6):
            for wb_gm in range(-5, 6):
                for split_sh in range(-5, 6):
                    for split_hi in range(-5, 6):
                        al = combo_idx & 3
                        combo_idx += 1
                        ctypes.memmove(s_base + al, raw_boundary, 2048)
                        ctypes.memmove(b_base + al, raw_boundary, 2048)
                        self.stock.harness_apply_ext_pkt(s_base + al, wb_ba, wb_gm, split_sh, split_hi)
                        self.branch.harness_apply_ext_pkt(b_base + al, wb_ba, wb_gm, split_sh, split_hi)
                        if ctypes.string_at(b_base + al, 2048) != ctypes.string_at(s_base + al, 2048):
                            self.fail(
                                f"SWAR mismatch at ({wb_ba},{wb_gm},{split_sh},{split_hi}) align={al}"
                            )

        # 2. 1,200 random adversarial packets (dirty bits 7,15,23..31, -64 0x40, out-of-range args, alignments 0..3)
        for p_i in range(1200):
            pkt = bytearray(rng.randbytes(2048))
            al = p_i & 3
            if p_i == 0:
                wb_ba, wb_gm, split_sh, split_hi = 0, 0, 0, 0  # (0,0,0,0) must leave dirty bytes untouched
            elif p_i % 4 == 1:
                wb_ba, wb_gm, split_sh, split_hi = rng.randint(-5, 5), rng.randint(-5, 5), rng.randint(-5, 5), 0
            elif p_i % 4 == 2:
                wb_ba, wb_gm, split_sh, split_hi = rng.randint(-5, 5), rng.randint(-5, 5), 0, rng.randint(-5, 5)
            else:
                wb_ba = rng.randint(-12, 12)
                wb_gm = rng.randint(-12, 12)
                split_sh = rng.randint(-12, 12)
                split_hi = rng.randint(-12, 12)
            raw_p = bytes(pkt)
            ctypes.memmove(s_base + al, raw_p, 2048)
            ctypes.memmove(b_base + al, raw_p, 2048)
            self.stock.harness_apply_ext_pkt(s_base + al, wb_ba, wb_gm, split_sh, split_hi)
            self.branch.harness_apply_ext_pkt(b_base + al, wb_ba, wb_gm, split_sh, split_hi)
            self.assertEqual(
                ctypes.string_at(b_base + al, 2048),
                ctypes.string_at(s_base + al, 2048),
                f"Adversarial packet #{p_i} mismatch for ({wb_ba},{wb_gm},{split_sh},{split_hi}) align={al}",
            )

    def test_08_kernel_cine_venc_dcache_coalesce_t14_neg_cache_and_lut_dedup(self) -> None:
        # 1. Bitrate, Chroma 4:2:2, and Open Gate R726 (with t14 present): 100% RAM parity + coalesced D-cache & 1 DSB
        self.venc_stock.venc_harness_init_ram(1)
        self.venc_branch.venc_harness_init_ram(1)

        expected_max_mcr = {
            b"B1": 15, b"B2": 15, b"B0": 15,
            b"C1": 22, b"C2": 22, b"C0": 22,
            b"G1": 112, b"G0": 112,
        }
        stock_exact_dsb = {
            b"B1": 30, b"B2": 30, b"B0": 30,
            b"C1": 40, b"C2": 40, b"C0": 40,
            b"G1": 221, b"G0": 221,
        }
        for cmd in (b"B1", b"B2", b"B0", b"C1", b"C2", b"C0", b"G1", b"G0"):
            self.venc_stock.venc_harness_reset_counts()
            self.venc_branch.venc_harness_reset_counts()
            self.assertEqual(self.venc_stock.venc_harness_cmd(cmd, 2), 2)
            self.assertEqual(self.venc_branch.venc_harness_cmd(cmd, 2), 2)

            s_mcr, s_dsb, _, _ = _get_venc_counts(self.venc_stock)
            b_mcr, b_dsb, _, _ = _get_venc_counts(self.venc_branch)
            self.assertEqual(
                self.venc_branch.venc_harness_ram_crc32(),
                self.venc_stock.venc_harness_ram_crc32(),
                f"av-cam.bin RAM state diverged after {cmd!r}",
            )
            self.assertEqual(s_dsb, stock_exact_dsb[cmd])
            self.assertEqual(b_dsb, 1, f"{cmd!r} must emit strictly 1 trailing DSB (got {b_dsb})")
            self.assertLessEqual(b_mcr, expected_max_mcr[cmd], f"{cmd!r} mcr count {b_mcr} not coalesced (stock {s_mcr})")

        # Fail-closed OG verify mismatch leaves RAM untouched and emits 0 mcr / 0 dsb
        self.venc_branch.venc_harness_corrupt_og_unit(17, 0xDEADBEEF)
        crc_before = self.venc_branch.venc_harness_ram_crc32()
        self.venc_branch.venc_harness_reset_counts()
        self.venc_branch.venc_harness_cmd(b"G1", 2)
        self.assertEqual(self.venc_branch.venc_harness_ram_crc32(), crc_before)
        self.assertEqual(_get_venc_counts(self.venc_branch)[:2], (0, 0))

        # 2. Negative find_t14_rt_ntsc() cache when t14 is absent (PAL / non-NTSC timing table)
        self.venc_stock.venc_harness_init_ram(0)
        self.venc_branch.venc_harness_init_ram(0)

        # If av-cam magic is temporarily offline, negative cache must NOT be poisoned
        self.venc_branch.venc_harness_set_magic(0)
        self.venc_branch.venc_harness_cmd(b"G1", 2)
        self.venc_branch.venc_harness_set_magic(0x4C49524F)

        self.venc_stock.venc_harness_reset_counts()
        self.venc_branch.venc_harness_reset_counts()
        self.venc_stock.venc_harness_cmd(b"G1", 2)
        self.venc_branch.venc_harness_cmd(b"G1", 2)
        self.assertEqual(_get_venc_counts(self.venc_stock)[3], 360416)
        self.assertEqual(_get_venc_counts(self.venc_branch)[3], 360416)

        # Second G0 + G1 cycle: stock scans 360,416 words again; branch does 0 probes!
        self.venc_stock.venc_harness_cmd(b"G0", 2)
        self.venc_branch.venc_harness_cmd(b"G0", 2)
        self.venc_stock.venc_harness_reset_counts()
        self.venc_branch.venc_harness_reset_counts()
        self.venc_stock.venc_harness_cmd(b"G1", 2)
        self.venc_branch.venc_harness_cmd(b"G1", 2)
        self.assertEqual(_get_venc_counts(self.venc_stock)[3], 360416)
        self.assertEqual(_get_venc_counts(self.venc_branch)[3], 0, "Cached negative t14 scan must do 0 RAM probes!")

        # 3. cine_lut_write: error guards, word-wide copy, shadow-buffer dedup preserving grid_ready[0..35], and misaligned fallback
        for misalign in (0, 1):
            self.venc_stock.venc_harness_init_ram(0)
            self.venc_branch.venc_harness_init_ram(0)
            self.venc_stock.venc_harness_set_lut_ptrs(1, misalign, 0)
            self.venc_branch.venc_harness_set_lut_ptrs(1, misalign, 0)

            pkt_a = bytearray((i * 37 + 11) & 0xFF for i in range(2048))
            struct.pack_into("<I", pkt_a, 0, 5)
            c_pkt_a = (ctypes.c_uint8 * 2048).from_buffer_copy(pkt_a)

            if misalign == 0:
                self.assertEqual(self.venc_branch.venc_harness_lut_write(c_pkt_a, 1024), -22)
                self.venc_branch.venc_harness_set_lut_ptrs(0, 0, 0)
                self.assertEqual(self.venc_branch.venc_harness_lut_write(c_pkt_a, 2048), -19)
                self.venc_branch.venc_harness_set_lut_ptrs(1, 0, 1)
                self.assertEqual(self.venc_branch.venc_harness_lut_write(c_pkt_a, 2048), -14)
                self.venc_branch.venc_harness_set_lut_ptrs(1, 0, 0)

            self.venc_stock.venc_harness_set_grdy_all(1, misalign)
            self.venc_branch.venc_harness_set_grdy_all(1, misalign)
            self.venc_branch.venc_harness_reset_counts()

            self.assertEqual(self.venc_stock.venc_harness_lut_write(c_pkt_a, 2048), 2048)
            self.assertEqual(self.venc_branch.venc_harness_lut_write(c_pkt_a, 2048), 2048)
            self.assertEqual(_get_venc_counts(self.venc_branch)[2], 1)

            s_c0, s_c1, s_gr = (ctypes.c_uint8 * 2048)(), (ctypes.c_uint8 * 2048)(), (ctypes.c_uint8 * 36)()
            b_c0, b_c1, b_gr = (ctypes.c_uint8 * 2048)(), (ctypes.c_uint8 * 2048)(), (ctypes.c_uint8 * 36)()
            self.venc_stock.venc_harness_get_lut_state(s_c0, s_c1, s_gr, misalign)
            self.venc_branch.venc_harness_get_lut_state(b_c0, b_c1, b_gr, misalign)
            self.assertEqual(bytes(b_c0), bytes(s_c0))
            self.assertEqual(bytes(b_c1), bytes(s_c1))
            self.assertEqual(bytes(b_gr), b"\x00" * 36)

            # Simulate zvc_fl4 completing 3D grid build (grid_ready[0..35] = 1), then re-send duplicate payload with different slot_idx!
            self.venc_stock.venc_harness_set_grdy_all(1, misalign)
            self.venc_branch.venc_harness_set_grdy_all(1, misalign)
            pkt_a_dup = bytearray(pkt_a)
            struct.pack_into("<I", pkt_a_dup, 0, 99)  # bytes 0..3 differ, payload 4..2047 identical
            c_pkt_dup = (ctypes.c_uint8 * 2048).from_buffer_copy(pkt_a_dup)

            self.venc_branch.venc_harness_reset_counts()
            self.assertEqual(self.venc_stock.venc_harness_lut_write(c_pkt_dup, 2048), 2048)
            self.assertEqual(self.venc_branch.venc_harness_lut_write(c_pkt_dup, 2048), 2048)
            self.venc_stock.venc_harness_get_lut_state(s_c0, s_c1, s_gr, misalign)
            self.venc_branch.venc_harness_get_lut_state(b_c0, b_c1, b_gr, misalign)

            self.assertEqual(bytes(s_gr), b"\x00" * 36, "Stock wipes grid_ready[0..35] on duplicate write")
            self.assertEqual(bytes(b_gr), b"\x01" * 36, "Branch dedup must preserve grid_ready[0..35]!")
            self.assertEqual(_get_venc_counts(self.venc_branch)[2], 0, "Duplicate write must skip dsb sy")

            # External clobber of cat0 (e.g. ZVC_FD_LOAD reload) must defeat dedup and re-sync catalog + clear grid_ready
            self.venc_branch.venc_harness_clobber_cat0_byte(12, 0xEE, misalign)
            self.assertEqual(self.venc_branch.venc_harness_lut_write(c_pkt_dup, 2048), 2048)
            self.venc_branch.venc_harness_get_lut_state(b_c0, b_c1, b_gr, misalign)
            self.assertEqual(bytes(b_c0), bytes(s_c0))
            self.assertEqual(bytes(b_gr), b"\x00" * 36)

    def test_09_interleaved_15_round_benchmarks(self) -> None:
        self._reset_libs(mount_mask=1, avail=1, sig_ok=1, posix_mnt=0)
        for lib in (self.stock, self.branch):
            for idx, (nm, blob) in enumerate(self.real_packs[:4]):
                _set_sd_pack(lib, idx, nm, f"PK{idx + 1}.BIN", blob, 100 + idx * 32)
            lib.harness_lp_open()
            # Prime warm caches on branch (and baseline state on stock)
            lib.harness_lp_touch(477, 28)
            for p_idx in (1, 2, 3, 4):
                lib.harness_lp_touch(477, 28)
                lib.harness_lp_touch(80, 75 + p_idx * 54)

        rounds = 15

        def _interleaved(fn_stock, fn_branch) -> tuple[list[float], list[float]]:
            s_times: list[float] = []
            b_times: list[float] = []
            for r in range(rounds):
                if r % 2 == 0:
                    t0 = time.perf_counter_ns()
                    fn_stock()
                    s_times.append((time.perf_counter_ns() - t0) / 1e6)
                    t0 = time.perf_counter_ns()
                    fn_branch()
                    b_times.append((time.perf_counter_ns() - t0) / 1e6)
                else:
                    t0 = time.perf_counter_ns()
                    fn_branch()
                    b_times.append((time.perf_counter_ns() - t0) / 1e6)
                    t0 = time.perf_counter_ns()
                    fn_stock()
                    s_times.append((time.perf_counter_ns() - t0) / 1e6)
            return s_times, b_times

        # 1. Warm SD tab scan (100 entries per round)
        def _sd_scan_100(lib: ctypes.CDLL) -> None:
            for _ in range(100):
                lib.harness_lp_touch(100, 28)
                lib.harness_lp_touch(477, 28)

        s_scan, b_scan = _interleaved(lambda: _sd_scan_100(self.stock), lambda: _sd_scan_100(self.branch))

        # 2. 4-pack SD switching loop (40 pack switches across Packs 1..4 per round)
        def _pack_switch_40(lib: ctypes.CDLL) -> None:
            for i in range(40):
                p_idx = (i & 3) + 1
                lib.harness_lp_touch(477, 28)
                lib.harness_lp_touch(80, 75 + p_idx * 54)

        s_pack, b_pack = _interleaved(lambda: _pack_switch_40(self.stock), lambda: _pack_switch_40(self.branch))

        # 3. 6-axis HW ISP Tune sweep (200 slider/wheel steps on Look 1 with split-tone active so stock runs ext math + /proc/cine_lut)
        for lib in (self.stock, self.branch):
            lib.harness_lp_touch(477, 28)
            lib.harness_lp_touch(80, 75)  # Built-in 56
            lib.harness_lp_key(KEY_ENTER_PRESS)  # Zone 2
            # Set split_sh = +2 once so active look has non-zero extended tone
            for _ in range(8):
                lib.harness_lp_key(KEY_RIGHT_PRESS)
            lib.harness_lp_key(KEY_WHEEL_CW)
            lib.harness_lp_key(KEY_WHEEL_CW)
            for _ in range(8):
                lib.harness_lp_key(KEY_LEFT_PRESS)  # Back to PAR_STRENGTH

        def _hw_tune_200(lib: ctypes.CDLL) -> None:
            for i in range(200):
                lib.harness_lp_key(KEY_WHEEL_CCW if (i & 1) == 0 else KEY_WHEEL_CW)

        s_tune, b_tune = _interleaved(lambda: _hw_tune_200(self.stock), lambda: _hw_tune_200(self.branch))

        # 4. cine_lut_apply_ext_pkt single split-tone axis (2,000 packets per round)
        pkt_bench = bytearray(2048)
        for q in range(405):
            struct.pack_into("<I", pkt_bench, 428 + q * 4, ((q & 31) << 16) | (((q * 3) & 31) << 8) | (q & 15))
        c_bench = (ctypes.c_uint8 * 2048).from_buffer_copy(pkt_bench)

        s_lut, b_lut = _interleaved(
            lambda: self.stock.harness_bench_ext_pkt(c_bench, 2000, 2, -1, 3, 0),
            lambda: self.branch.harness_bench_ext_pkt(c_bench, 2000, 2, -1, 3, 0),
        )

        # 5. Kernel cine_venc negative t14 G1/G0 toggle (10 cycles per round) + duplicate cine_lut_write (2,000 writes per round)
        self.venc_stock.venc_harness_init_ram(0)
        self.venc_branch.venc_harness_init_ram(0)
        self.venc_stock.venc_harness_cmd(b"G1", 2)
        self.venc_stock.venc_harness_cmd(b"G0", 2)
        self.venc_branch.venc_harness_cmd(b"G1", 2)
        self.venc_branch.venc_harness_cmd(b"G0", 2)

        def _og_toggle_10(vlib: ctypes.CDLL) -> None:
            for _ in range(10):
                vlib.venc_harness_cmd(b"G1", 2)
                vlib.venc_harness_cmd(b"G0", 2)

        s_og, b_og = _interleaved(lambda: _og_toggle_10(self.venc_stock), lambda: _og_toggle_10(self.venc_branch))

        self.venc_stock.venc_harness_set_lut_ptrs(1, 0, 0)
        self.venc_branch.venc_harness_set_lut_ptrs(1, 0, 0)
        self.venc_stock.venc_harness_lut_write(c_bench, 2048)
        self.venc_branch.venc_harness_lut_write(c_bench, 2048)

        def _lut_dup_2000(vlib: ctypes.CDLL) -> None:
            for _ in range(2000):
                vlib.venc_harness_lut_write(c_bench, 2048)

        s_kdup, b_kdup = _interleaved(
            lambda: _lut_dup_2000(self.venc_stock),
            lambda: _lut_dup_2000(self.venc_branch),
        )

        for label, st, bt in (
            ("Warm SD scan x100", s_scan, b_scan),
            ("4-way SD pack switch x40", s_pack, b_pack),
            ("HW ISP Tune sweep x200", s_tune, b_tune),
            ("SWAR cine_lut_apply_ext_pkt x2000", s_lut, b_lut),
            ("Kernel OpenGate neg-t14 x10", s_og, b_og),
            ("Kernel cine_lut_write dedup x2000", s_kdup, b_kdup),
        ):
            s_med = statistics.median(st)
            b_med = statistics.median(bt)
            self.assertLess(b_med, s_med, f"Expected speedup on {label}: stock={s_med:.3f}ms branch={b_med:.3f}ms")
            if os.environ.get("CINE_BENCH_REPORT") == "1":
                sq = statistics.quantiles(st, n=4)
                bq = statistics.quantiles(bt, n=4)
                print(
                    f"[BENCH] {label}: stock med={s_med:.3f}ms (min={min(st):.3f}, max={max(st):.3f}, IQR={sq[2]-sq[0]:.3f}) "
                    f"| branch med={b_med:.3f}ms (min={min(bt):.3f}, max={max(bt):.3f}, IQR={bq[2]-bq[0]:.3f}) "
                    f"| speedup={s_med / max(b_med, 1e-9):.2f}x"
                )


if __name__ == "__main__":
    unittest.main()
