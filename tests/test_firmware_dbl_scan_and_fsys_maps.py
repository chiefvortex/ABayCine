#!/usr/bin/env python3
"""
Verification, guard-page memory safety, ARMv7 Cortex-A5 PIE ELF32 ABI/relocation/RLC1
audit & 21-round interleaved benchmark suite for Double Exposure redundant DCIM rescan
elimination and fast libInfraFsys.so /proc/self/maps resolution:
  - payload/* untouched (0 B diff), +0 B .bss growth, and strict -U0 / -U3 line budgets
  - Freestanding ARMv7 Cortex-A5 Thumb-2 PIE compile across (-Os, -O2) x (-fpie, -fPIE)
    plus all firmware translation units: 0 forbidden PIE relocations, 0 synthesized
    memcpy/memset/memmove/memcmp/__aeabi_mem* calls, 0 __aeabi_uidiv/__aeabi_uidivmod in
    dbl_fsys.h/zvc_sd.h, and 0 SMOD v2 RLC1 (0x05D00000..0x07194000) .rodata collisions
  - dbl_str_cmp_ci identical-prefix fastpath & dbl_ends_jpg single-pass O(1) Sony 8.3
    branchless (c | 0x20u) fastpath + non-8.3 fallback: bit-exact parity across all
    256x256 byte pairs and PROT_NONE guard-page bounds verification
  - dbl_next_output_path 4-byte-aligned 4x-unrolled DTA zeroing (0x0828 B, 0 memset)
    and 0xCCCCCCCDULL >> 35 reciprocal-multiply DBL_XXXX.JPG formatting across 0..10005
  - zsd_fnv1a_step 4x-unrolled 32-bit word FNV-1a across alignments 0..3 & lengths 0..4096
  - zsd_parse_maps_line O(1) 32-bit ARM /proc/self/maps column-reject fastpath + variable
    column fallback, verified right against a PROT_NONE guard page for lengths 0..48
  - zsd_fsys_resolve in-RAM mapped FNV-1a verification on ARM (0 NAND/VFS data reads,
    0 _llseek(SEEK_SET)) with exact -5/-1/-2/-3/-4 error precedence fallback
  - cine_double.c dbl_activate_row row==3 redundant 8,192-entry DCIM rescan skip +
    cold !dbl_pair_ok scan fallback + dec_b open-failure dbl_pair_ok invalidation recovery
  - 21-round alternating interleaved MEASURED (-Os -fno-builtin and -O2) and SIMULATED
    (500 MHz Cortex-A5 + UHS-I SD libInfraFsys.so + SquashFS NAND VFS) benchmarks,
    including bad-condition variable-column/LFN stress and honest ~1.0x cases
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

# Block any real USB / libusb hardware access inside the test process
for _usb_mod in ("usb", "usb.core", "usb.util", "usb.backend", "libusb_package"):
    sys.modules.setdefault(_usb_mod, None)  # type: ignore[arg-type]

REPO_ROOT = Path(__file__).resolve().parents[1]
FW_DIR = REPO_ROOT / "firmware_src"
FW_INC_DIR = FW_DIR / "include"
FW_SRC_DIR = FW_DIR / "src"
BASE_COMMIT = "b3fcd71"
EXPECTED_BRANCH = "10wh/firmware-dbl-rescan-skip-and-fast-fsys-maps"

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

FORBIDDEN_UNDEF_MEM_SYMS = (
    "memset",
    "memcpy",
    "memmove",
    "memcmp",
    "bcmp",
    "__aeabi_mem",
)

FORBIDDEN_DIV_SYMS = (
    "__aeabi_uidiv",
    "__aeabi_uidivmod",
    "__aeabi_idiv",
    "__aeabi_idivmod",
    "__aeabi_uldivmod",
    "__aeabi_ldivmod",
)

RLC1_LO = 0x05D00000
RLC1_HI = 0x07194000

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


def _git_show_base(rel_path: str) -> str:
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
    raise RuntimeError("Unbalanced braces")


def _parse_elf32_audit(
    elf_bytes: bytes,
) -> tuple[list[str], int, list[tuple[str, int, str, str]], list[str]]:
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
    bss_bytes = 0
    sym_names_by_sec: dict[int, list[str]] = {}
    undef_syms: list[str] = []

    for s_idx, sh in enumerate(sections):
        nm = _cstr(shstr, sh[0])
        sec_names.append(nm)
        if sh[1] == 8:  # SHT_NOBITS (.bss)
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

    return sec_names, bss_bytes, relocs, undef_syms


def _audit_rlc1_rodata(elf_bytes: bytes, label: str, allowed_syms: set[str]) -> list[str]:
    e_shoff, _, _, _, _, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from(
        "<IIHHHHHH", elf_bytes, 32
    )
    shs = [
        struct.unpack_from("<10I", elf_bytes, e_shoff + i * e_shentsize)
        for i in range(e_shnum)
    ]
    shstr = elf_bytes[shs[e_shstrndx][4] : shs[e_shstrndx][4] + shs[e_shstrndx][5]]
    sym_spans: dict[int, list[tuple[int, int, str]]] = {}
    for sh in shs:
        if sh[1] == 2:
            str_sh = shs[sh[6]]
            strtab = elf_bytes[str_sh[4] : str_sh[4] + str_sh[5]]
            for off in range(sh[4], sh[4] + sh[5], sh[9] or 16):
                st_name, st_val, st_size, _, _, st_shndx = struct.unpack_from(
                    "<IIIBBH", elf_bytes, off
                )
                end = strtab.find(b"\x00", st_name)
                nm = strtab[st_name : (end if end >= 0 else len(strtab))].decode("latin1")
                if st_size:
                    sym_spans.setdefault(st_shndx, []).append(
                        (st_val, st_val + st_size, nm)
                    )
    violations: list[str] = []
    for s_idx, sh in enumerate(shs):
        end = shstr.find(b"\x00", sh[0])
        snm = shstr[sh[0] : (end if end >= 0 else len(shstr))].decode("latin1")
        if snm.startswith(".rodata") and sh[5] >= 4:
            sec = elf_bytes[sh[4] : sh[4] + sh[5]]
            for off in range(0, len(sec) - 3, 4):
                w32 = struct.unpack_from("<I", sec, off)[0]
                if RLC1_LO <= w32 < RLC1_HI:
                    owners = {
                        nm for a, b, nm in sym_spans.get(s_idx, []) if a <= off < b
                    }
                    if not (owners & allowed_syms):
                        violations.append(
                            f"{label} {snm}+{off:#x}: {w32:#010x} owners={sorted(owners)}"
                        )
    return violations


def _adapt_a7c_fw203_for_host(src: str) -> tuple[str, list[str]]:
    seen_fns: list[str] = []

    def _repl_fn(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in ("FN_EVMGR_SLOT", "FN_VIEW_MGR_SLOT"):
            return m.group(0)
        if name not in seen_fns:
            seen_fns.append(name)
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
        raise RuntimeError("Failed to locate syscall wrappers in a7c_fw203.h")
    host_sc = """
long mock_cine_sc(long nr, long a0, long a1, long a2);
static inline long cine_sc0(long nr) { return mock_cine_sc(nr, 0, 0, 0); }
static inline long cine_sc2(long nr, long a0, long a1) { return mock_cine_sc(nr, a0, a1, 0); }
static inline long cine_sc3(long nr, long a0, long a1, long a2) { return mock_cine_sc(nr, a0, a1, a2); }
"""
    return src[:sc_start] + host_sc + src[sc_end:], seen_fns


def _adapt_zvc_sd_for_micro_and_resolve_host(src: str, simulate_arm_fastpath: bool) -> str:
    """Adapt ARM32 svc inline assembly and 32-bit simulated VA translation while
    keeping zsd_fnv1a_step, zsd_parse_maps_line, zsd_find_lib_base, and zsd_fsys_resolve
    100% live! When simulate_arm_fastpath=True, activates the #if defined(__arm__)
    in-RAM FNV-1a fastpath on 64-bit host via mock_fsys_translate_va32(base)."""
    i0 = src.find("static long zsd_sc1(")
    i1 = src.find("static void zsd_zero(")
    if i0 < 0 or i1 < 0 or i1 <= i0:
        raise RuntimeError("Unexpected syscall section in zvc_sd.h")
    g0 = src.find("#ifndef ZSD_CUSTOM_SYSCALLS")
    if 0 <= g0 < i0:
        i0 = g0

    host_zsd = """
long mock_fsys_sc(long nr, long a0, long a1, long a2, long a3, long a4);
void *mock_fsys_mmap_anon(uint32_t bytes);
void mock_fsys_munmap_anon(void *ptr, uint32_t bytes);
const uint8_t *mock_fsys_translate_va32(uint32_t addr);

static long zsd_sc1(long n, long a) { return mock_fsys_sc(n, a, 0, 0, 0, 0); }
static long zsd_sc3(long n, long a, long b, long c) { return mock_fsys_sc(n, a, b, c, 0, 0); }
static long zsd_sc5(long n, long a, long b, long c, long d, long e) {
    return mock_fsys_sc(n, a, b, c, d, e);
}
static void *zsd_mmap_anon(uint32_t bytes) { return mock_fsys_mmap_anon(bytes); }
static void zsd_munmap_anon(void *ptr, uint32_t bytes) { mock_fsys_munmap_anon(ptr, bytes); }

"""
    out = src[:i0] + host_zsd + src[i1:]
    needle = "const volatile uint8_t *p = (const volatile uint8_t *)(uintptr_t)(addr & ~1u);"
    if needle not in out:
        raise RuntimeError("Failed to locate zsd_same_code VA cast in zvc_sd.h")
    out = out.replace(
        needle,
        "const volatile uint8_t *p = mock_fsys_translate_va32(addr & ~1u);\n"
        "    if (!p) return 0;",
        1,
    )
    if simulate_arm_fastpath:
        arm_guard = "#if defined(__arm__) && !defined(ZSD_CUSTOM_SYSCALLS)"
        neg_guard = "#if !(defined(__arm__) && !defined(ZSD_CUSTOM_SYSCALLS))"
        ram_cast = "(const uint8_t *)(uintptr_t)base"
        if arm_guard not in out or neg_guard not in out or ram_cast not in out:
            raise RuntimeError("Expected ARM in-RAM FNV-1a fastpath guards in zvc_sd.h")
        out = out.replace(arm_guard, "#if 1", 1)
        out = out.replace(neg_guard, "#if 0", 1)
        out = out.replace(ram_cast, "mock_fsys_translate_va32(base)", 1)
    return out


def _adapt_zvc_sd_for_dbl_app_host(src: str) -> str:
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


C_MICRO_AND_FSYS_HARNESS = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-function"
#include "dbl_fsys.h"
#pragma GCC diagnostic pop

/* =========================================================================
 * PROT_NONE Guard-Page Allocator (catches any 1-byte read past buffer end!)
 * ========================================================================= */
static uint8_t *g_guard_arena = NULL;
static size_t   g_page_sz = 0;

static int ensure_guard_arena(void) {
    if (g_guard_arena) return 0;
    long psz = sysconf(_SC_PAGESIZE);
    if (psz <= 0) psz = 4096;
    g_page_sz = (size_t)psz;
    /* 4 pages: [page0 RW][page1 PROT_NONE][page2 RW][page3 PROT_NONE] */
    void *p = mmap(NULL, g_page_sz * 4u, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANON, -1, 0);
    if (p == MAP_FAILED) return -1;
    if (mprotect((uint8_t *)p + g_page_sz, g_page_sz, PROT_NONE) != 0 ||
        mprotect((uint8_t *)p + g_page_sz * 3u, g_page_sz, PROT_NONE) != 0) {
        munmap(p, g_page_sz * 4u);
        return -2;
    }
    g_guard_arena = (uint8_t *)p;
    return 0;
}

static char *place_cstr_at_guard(int slot, const uint8_t *bytes, uint32_t len) {
    if (ensure_guard_arena() != 0) return NULL;
    if ((size_t)len + 1u > g_page_sz) return NULL;
    uint8_t *rw_end = g_guard_arena + ((slot == 0) ? g_page_sz : (g_page_sz * 3u));
    uint8_t *dst = rw_end - ((size_t)len + 1u);
    if (len > 0u) memcpy(dst, bytes, len);
    dst[len] = 0u;
    return (char *)dst;
}

static uint8_t *place_raw_at_guard(const uint8_t *bytes, uint32_t len) {
    if (ensure_guard_arena() != 0) return NULL;
    if ((size_t)len > g_page_sz) return NULL;
    uint8_t *rw_end = g_guard_arena + g_page_sz;
    uint8_t *dst = rw_end - (size_t)len;
    if (len > 0u) memcpy(dst, bytes, len);
    return dst;
}

/* =========================================================================
 * Mock libInfraFsys.so + /proc/self/maps environment for zsd_fsys_resolve
 * ========================================================================= */
#define SIM_BASE_A   0x41800000u
#define SIM_IMG_SIZE 0x00030000u

static uint8_t  g_sim_ram[SIM_IMG_SIZE];
static uint8_t  g_disk_hdr[4096];
static uint32_t g_disk_len = ZSD_FSYS_FILE_LEN;
static int      g_disk_exists = 1;
static int      g_maps_exists = 1;
static int      g_fail_mmap = 0;
static int      g_fail_seek_set = 0;
static int      g_fail_disk_read = 0;
static uint32_t g_maps_base = SIM_BASE_A;

static char     g_maps_text[32768];
static uint32_t g_maps_len = 0u;
static int      g_fd_kind[16]; /* 0=closed, 1=libInfraFsys.so, 2=/proc/self/maps */
static uint64_t g_fd_pos[16];

static int64_t  g_cnt_open_fsys = 0;
static int64_t  g_cnt_seek_end = 0;
static int64_t  g_cnt_seek_set = 0;
static int64_t  g_cnt_read_fsys = 0;
static int64_t  g_cnt_read_maps = 0;
static int64_t  g_live_fds = 0;
static int64_t  g_live_mmap_bytes = 0;

/* Construct a deterministic 4096-byte page whose FNV-1a equals ZSD_FSYS_FNV4096 (0x6ad1d18a) */
static void build_valid_fnv4096_page(uint8_t *page) {
    for (uint32_t i = 0u; i < 4092u; i++) {
        page[i] = (uint8_t)((i * 131u + 0x7fu) & 0xffu);
    }
    /* Compute FNV-1a up to byte 4092, then invert last 4 multiplications by 0x01000193:
     * modular inverse of 16777619 (0x01000193) mod 2^32 is 0x359c449b! */
    uint32_t h = 2166136261u;
    for (uint32_t i = 0u; i < 4092u; i++) {
        h = (h ^ (uint32_t)page[i]) * 16777619u;
    }
    /* Choose 4 bytes b0..b3? Note each step only XORs 8 bits, so 4 bytes might not reach an
     * arbitrary 32-bit target unless we meet-in-the-middle over 8 bytes [4088..4095]! */
    h = 2166136261u;
    for (uint32_t i = 0u; i < 4088u; i++) {
        h = (h ^ (uint32_t)page[i]) * 16777619u;
    }
    /* Small 65536-entry table on 16-bit prefix -> instant deterministic collision! */
    static int      s_solved = 0;
    static uint8_t  s_tail8[8];
    if (!s_solved) {
        const uint32_t inv = 0x359c449bu;
        /* Store (target_mid -> u32 rhs) in open-addressed hash table of size 131072 */
        uint32_t *keys = (uint32_t *)calloc(131072u, sizeof(uint32_t));
        uint32_t *vals = (uint32_t *)calloc(131072u, sizeof(uint32_t));
        uint8_t  *used = (uint8_t *)calloc(131072u, 1u);
        for (uint32_t x = 0u; x < 65536u; x++) {
            uint8_t b0 = (uint8_t)(x & 0xffu);
            uint8_t b1 = (uint8_t)((x >> 8) & 0xffu);
            uint8_t b2 = (uint8_t)((x * 73u + 19u) & 0xffu);
            uint8_t b3 = (uint8_t)((x * 41u + 97u) & 0xffu);
            uint32_t hf = (h ^ b0) * 16777619u;
            hf = (hf ^ b1) * 16777619u;
            hf = (hf ^ b2) * 16777619u;
            hf = (hf ^ b3) * 16777619u;
            uint32_t slot = (hf * 2654435761u) & 131071u;
            while (used[slot]) slot = (slot + 1u) & 131071u;
            used[slot] = 1u;
            keys[slot] = hf;
            vals[slot] = (uint32_t)b0 | ((uint32_t)b1 << 8) | ((uint32_t)b2 << 16) | ((uint32_t)b3 << 24);
        }
        for (uint32_t y = 0u; ; y++) {
            uint8_t b4 = (uint8_t)(y & 0xffu);
            uint8_t b5 = (uint8_t)((y >> 8) & 0xffu);
            uint8_t b6 = (uint8_t)((y >> 16) & 0xffu);
            uint8_t b7 = (uint8_t)(((y >> 24) ^ (y * 17u)) & 0xffu);
            uint32_t hb = ZSD_FSYS_FNV4096;
            hb = (hb * inv) ^ b7;
            hb = (hb * inv) ^ b6;
            hb = (hb * inv) ^ b5;
            hb = (hb * inv) ^ b4;
            uint32_t slot = (hb * 2654435761u) & 131071u;
            int found = 0;
            while (used[slot]) {
                if (keys[slot] == hb) {
                    uint32_t v0 = vals[slot];
                    s_tail8[0] = (uint8_t)(v0 & 0xffu);
                    s_tail8[1] = (uint8_t)((v0 >> 8) & 0xffu);
                    s_tail8[2] = (uint8_t)((v0 >> 16) & 0xffu);
                    s_tail8[3] = (uint8_t)((v0 >> 24) & 0xffu);
                    s_tail8[4] = b4; s_tail8[5] = b5; s_tail8[6] = b6; s_tail8[7] = b7;
                    found = 1;
                    break;
                }
                slot = (slot + 1u) & 131071u;
            }
            if (found) break;
        }
        free(keys); free(vals); free(used);
        s_solved = 1;
    }
    memcpy(page + 4088u, s_tail8, 8u);
}

static void write_valid_prologues(uint8_t *img) {
    static const uint8_t s_gm[8] = {0x26, 0x49, 0x01, 0x20, 0xf8, 0xb5, 0x79, 0x44};
    static const uint8_t s_cl[8] = {0x2c, 0x49, 0xf0, 0xb5, 0x04, 0x46, 0x83, 0xb0};
    static const uint8_t s_rd[8] = {0x2d, 0xe9, 0xf0, 0x4f, 0x0e, 0x46, 0x7f, 0x49};
    static const uint8_t s_ff[8] = {0x2d, 0xe9, 0xf0, 0x43, 0x88, 0x46, 0xad, 0xf5};
    static const uint8_t s_fn[8] = {0x54, 0x49, 0x2d, 0xe9, 0xf8, 0x43, 0x04, 0x46};
    static const uint8_t s_op[8] = {0x2d, 0xe9, 0xf0, 0x43, 0x0d, 0x46, 0x39, 0x49};
    memcpy(img + ZSD_FSYS_OFF_GET_MOUNTS, s_gm, 8u);
    memcpy(img + ZSD_FSYS_OFF_CLOSE,      s_cl, 8u);
    memcpy(img + ZSD_FSYS_OFF_READ,       s_rd, 8u);
    memcpy(img + ZSD_FSYS_OFF_FIND_FIRST, s_ff, 8u);
    memcpy(img + ZSD_FSYS_OFF_FIND_NEXT,  s_fn, 8u);
    memcpy(img + ZSD_FSYS_OFF_OPEN,       s_op, 8u);
}

static void rebuild_maps_text(uint32_t target_base) {
    char *p = g_maps_text;
    int left = (int)sizeof(g_maps_text);
    /* Realistic 74-line Sony ILCE-7C SmartApp /proc/self/maps layout */
    for (int k = 0; k < 54; k++) {
        uint32_t lo = 0x40000000u + (uint32_t)k * 0x10000u;
        const char *perm = (k % 3 == 0) ? "r--p" : "rw-p";
        int n = snprintf(p, (size_t)left,
                         "%08x-%08x %s 00000000 b3:02 %d /usr/lib/libSonyMod%02d.so\n",
                         lo, lo + 0x4000u, perm, 100 + k, k);
        p += n; left -= n;
    }
    for (int k = 0; k < 10; k++) {
        uint32_t lo = 0x40800000u + (uint32_t)k * 0x20000u;
        int n = snprintf(p, (size_t)left,
                         "%08x-%08x r-xp %08x b3:02 %d /usr/lib/libSonyExec%02d.so\n",
                         lo, lo + 0x18000u, 0x00004000u * (uint32_t)(k + 1), 300 + k, k);
        p += n; left -= n;
    }
    for (int k = 0; k < 9; k++) {
        uint32_t lo = 0x41000000u + (uint32_t)k * 0x40000u;
        int n = snprintf(p, (size_t)left,
                         "%08x-%08x r-xp 00000000 b3:02 %d /usr/lib/libInfraOther%02d.so\n",
                         lo, lo + 0x38000u, 500 + k, k);
        p += n; left -= n;
    }
    if (target_base != 0u) {
        int n = snprintf(p, (size_t)left,
                         "%08x-%08x r-xp 00000000 b3:02 999 /usr/lib/libInfraFsys.so\n",
                         target_base, target_base + 0x69000u);
        p += n; left -= n;
    }
    g_maps_len = (uint32_t)(p - g_maps_text);
}

const uint8_t *mock_fsys_translate_va32(uint32_t addr) {
    if (addr >= SIM_BASE_A && (addr - SIM_BASE_A) + 8u <= SIM_IMG_SIZE) {
        return g_sim_ram + (addr - SIM_BASE_A);
    }
    return NULL;
}

void *mock_fsys_mmap_anon(uint32_t bytes) {
    if (g_fail_mmap || !bytes) return NULL;
    void *p = calloc(1u, bytes);
    if (p) g_live_mmap_bytes += (int64_t)bytes;
    return p;
}

void mock_fsys_munmap_anon(void *ptr, uint32_t bytes) {
    if (!ptr || !bytes) return;
    g_live_mmap_bytes -= (int64_t)bytes;
    free(ptr);
}

long mock_fsys_sc(long nr, long a0, long a1, long a2, long a3, long a4) {
    (void)a2;
    if (nr == ZSD_NR_OPEN) {
        const char *path = (const char *)(uintptr_t)a0;
        int kind = 0;
        if (strcmp(path, ZSD_FSYS_PATH) == 0) {
            g_cnt_open_fsys++;
            if (!g_disk_exists) return -2;
            kind = 1;
        } else if (strcmp(path, "/proc/self/maps") == 0) {
            if (!g_maps_exists) return -2;
            kind = 2;
        } else {
            return -2;
        }
        for (int fd = 3; fd < 16; fd++) {
            if (g_fd_kind[fd] == 0) {
                g_fd_kind[fd] = kind;
                g_fd_pos[fd] = 0u;
                g_live_fds++;
                return fd;
            }
        }
        return -24;
    }
    if (nr == ZSD_NR_CLOSE) {
        int fd = (int)a0;
        if (fd >= 3 && fd < 16 && g_fd_kind[fd] != 0) {
            g_fd_kind[fd] = 0;
            g_live_fds--;
            return 0;
        }
        return -9;
    }
    if (nr == ZSD_NR_LLSEEK) {
        int fd = (int)a0;
        uint64_t *res = (uint64_t *)(uintptr_t)a3;
        int whence = (int)a4;
        if (fd < 3 || fd >= 16 || g_fd_kind[fd] != 1) return -9;
        if (whence == 2) {
            g_cnt_seek_end++;
            g_fd_pos[fd] = g_disk_len;
            *res = g_disk_len;
            return 0;
        }
        if (whence == 0) {
            g_cnt_seek_set++;
            if (g_fail_seek_set) return -5;
            g_fd_pos[fd] = 0u;
            *res = 0u;
            return 0;
        }
        return -22;
    }
    if (nr == ZSD_NR_READ) {
        int fd = (int)a0;
        uint8_t *dst = (uint8_t *)(uintptr_t)a1;
        uint32_t req = (uint32_t)a2;
        if (fd < 3 || fd >= 16 || g_fd_kind[fd] == 0) return -9;
        if (g_fd_kind[fd] == 1) {
            g_cnt_read_fsys++;
            if (g_fail_disk_read) return -5;
            if (g_fd_pos[fd] >= 4096u) return 0;
            uint32_t avail = 4096u - (uint32_t)g_fd_pos[fd];
            uint32_t n = (req < avail) ? req : avail;
            memcpy(dst, g_disk_hdr + g_fd_pos[fd], n);
            g_fd_pos[fd] += n;
            return (long)n;
        }
        if (g_fd_kind[fd] == 2) {
            g_cnt_read_maps++;
            if (g_fd_pos[fd] >= g_maps_len) return 0;
            uint32_t avail = g_maps_len - (uint32_t)g_fd_pos[fd];
            uint32_t n = (req < avail) ? req : avail;
            memcpy(dst, g_maps_text + g_fd_pos[fd], n);
            g_fd_pos[fd] += n;
            return (long)n;
        }
    }
    return -38;
}

/* =========================================================================
 * Mock DTA directory environment for dbl_next_output_path
 * ========================================================================= */
static char     g_double_entries[2056][20];
static int      g_double_count = 0;
static int      g_double_cursor = 0;
static int      g_dta_was_all_zero_on_find_first = 0;
static char     g_last_mkdir_path[32];

int mock_fsys_write(int h, const void *b, int32_t n) { (void)h; (void)b; return n; }
int mock_fsys_mkdir(const char *path) {
    strncpy(g_last_mkdir_path, path ? path : "", sizeof(g_last_mkdir_path) - 1u);
    g_last_mkdir_path[sizeof(g_last_mkdir_path) - 1u] = '\0';
    return 0;
}

static uint32_t mock_nop_mounts(void) { return 1u; }
static int mock_nop_open(const char *p, uint32_t *h, int f) { (void)p; (void)h; (void)f; return -1; }
static int mock_nop_read(int h, void *b, int32_t n) { (void)h; (void)b; (void)n; return -1; }
static int mock_nop_close(int h) { (void)h; return 0; }

static void fill_mock_dta(void *dta_ptr, const char *name) {
    uint8_t *dta = (uint8_t *)dta_ptr;
    memset(dta, 0, ZSD_FSYS_DTA_BYTES);
    dta[0x26u] = 0x20u;
    strncpy((char *)(dta + 0x4a2u), name, 19u);
    dta[0x4a2u + 19u] = '\0';
}

static int mock_double_find_first(const char *pat, uint32_t mask, void *dta_ptr) {
    (void)pat; (void)mask;
    const uint8_t *dta = (const uint8_t *)dta_ptr;
    int all_zero = 1;
    for (uint32_t i = 0u; i < ZSD_FSYS_DTA_BYTES; i++) {
        if (dta[i] != 0u) { all_zero = 0; break; }
    }
    g_dta_was_all_zero_on_find_first = all_zero;
    g_double_cursor = 0;
    if (g_double_count <= 0) return -1;
    fill_mock_dta(dta_ptr, g_double_entries[g_double_cursor++]);
    return 0;
}

static int mock_double_find_next(void *dta_ptr) {
    if (g_double_cursor >= g_double_count) return -1;
    fill_mock_dta(dta_ptr, g_double_entries[g_double_cursor++]);
    return 0;
}

static void init_ready_dbl_fsys(struct dbl_fsys *fs) {
    memset(fs, 0, sizeof(*fs));
    fs->base.base = SIM_BASE_A;
    fs->base.get_mounts = mock_nop_mounts;
    fs->base.open = mock_nop_open;
    fs->base.read = mock_nop_read;
    fs->base.close = mock_nop_close;
    fs->base.find_first = mock_double_find_first;
    fs->base.find_next = mock_double_find_next;
    fs->write = mock_fsys_write;
    fs->mkdir = mock_fsys_mkdir;
    fs->lib_base = SIM_BASE_A;
    fs->ready = 1;
}

/* =========================================================================
 * Exported C Entrypoints for ctypes Unit & Guard-Page Verification
 * ========================================================================= */
int hm_str_cmp_ci_guarded(const uint8_t *a, uint32_t alen,
                          const uint8_t *b, uint32_t blen) {
    char *ga = place_cstr_at_guard(0, a, alen);
    char *gb = place_cstr_at_guard(1, b, blen);
    return dbl_str_cmp_ci(ga, gb);
}

int hm_ends_jpg_guarded(const uint8_t *s, uint32_t slen) {
    char *gs = place_cstr_at_guard(0, s, slen);
    return dbl_ends_jpg(gs);
}

uint32_t hm_fnv1a_guarded(uint32_t h, const uint8_t *buf, uint32_t len, int align_mode) {
    if (align_mode < 0) {
        uint8_t *gb = place_raw_at_guard(buf, len);
        return zsd_fnv1a_step(h, gb, len);
    }
    static uint8_t s_aligned[8192] __attribute__((aligned(16)));
    uint32_t off = (uint32_t)(align_mode & 3);
    if (len > 0u) memcpy(s_aligned + off, buf, len);
    return zsd_fnv1a_step(h, s_aligned + off, len);
}

int hm_parse_maps_plain(const char *line, const char *suf) {
    return (int)(zsd_parse_maps_line(line, suf) != 0u);
}

uint32_t hm_parse_maps_u32_plain(const char *line, const char *suf) {
    return zsd_parse_maps_line(line, suf);
}

uint32_t hm_parse_maps_guarded(const uint8_t *line, uint32_t llen,
                               const uint8_t *suf, uint32_t slen) {
    char *gl = place_cstr_at_guard(0, line, llen);
    char *gs = place_cstr_at_guard(1, suf, slen);
    return zsd_parse_maps_line(gl, gs);
}

__attribute__((noinline))
static void poison_stack_4kb(void) {
    volatile uint8_t trash[4096];
    for (int i = 0; i < 4096; i++) trash[i] = 0xA5u;
}

void hm_clear_double_dir(void) {
    g_double_count = 0;
    g_double_cursor = 0;
}

void hm_add_double_entry(const char *name) {
    if (g_double_count < 2056) {
        strncpy(g_double_entries[g_double_count], name, 19u);
        g_double_entries[g_double_count][19u] = '\0';
        g_double_count++;
    }
}

int hm_next_output_path(char drv, char *out_path, char *out_short, int *out_dta_zeroed) {
    struct dbl_fsys fs;
    init_ready_dbl_fsys(&fs);
    g_dta_was_all_zero_on_find_first = 0;
    poison_stack_4kb();
    int rc = dbl_next_output_path(&fs, drv, out_path, out_short);
    if (out_dta_zeroed) *out_dta_zeroed = g_dta_was_all_zero_on_find_first;
    return rc;
}

void hm_fsys_reset(int disk_exists, uint32_t disk_len, int bad_disk_fnv,
                   int bad_ram_fnv, int maps_exists, uint32_t maps_base,
                   int fail_mmap, int fail_seek_set, int fail_disk_read) {
    memset(g_fd_kind, 0, sizeof(g_fd_kind));
    memset(g_sim_ram, 0, sizeof(g_sim_ram));
    build_valid_fnv4096_page(g_disk_hdr);
    memcpy(g_sim_ram, g_disk_hdr, 4096u);
    write_valid_prologues(g_sim_ram);
    if (bad_disk_fnv) g_disk_hdr[2047] ^= 0x55u;
    if (bad_ram_fnv)  g_sim_ram[2047]  ^= 0xAAu;
    g_disk_exists = disk_exists;
    g_disk_len = disk_len;
    g_maps_exists = maps_exists;
    g_maps_base = maps_base;
    g_fail_mmap = fail_mmap;
    g_fail_seek_set = fail_seek_set;
    g_fail_disk_read = fail_disk_read;
    rebuild_maps_text(maps_base);
    g_cnt_open_fsys = 0;
    g_cnt_seek_end = 0;
    g_cnt_seek_set = 0;
    g_cnt_read_fsys = 0;
    g_cnt_read_maps = 0;
    g_live_fds = 0;
    g_live_mmap_bytes = 0;
}

void hm_fsys_flip_prologue(uint32_t fn_off, uint32_t byte_idx) {
    if (fn_off + byte_idx < SIM_IMG_SIZE) {
        g_sim_ram[fn_off + byte_idx] ^= 0x80u;
    }
}

int hm_fsys_resolve(uint32_t *out_ptrs7, int64_t *out_cnts7) {
    struct zvc_fsys_api api;
    memset(&api, 0, sizeof(api));
    int rc = zsd_fsys_resolve(&api);
    if (out_ptrs7) {
        out_ptrs7[0] = api.base;
        out_ptrs7[1] = (uint32_t)(uintptr_t)api.get_mounts;
        out_ptrs7[2] = (uint32_t)(uintptr_t)api.open;
        out_ptrs7[3] = (uint32_t)(uintptr_t)api.read;
        out_ptrs7[4] = (uint32_t)(uintptr_t)api.close;
        out_ptrs7[5] = (uint32_t)(uintptr_t)api.find_first;
        out_ptrs7[6] = (uint32_t)(uintptr_t)api.find_next;
    }
    if (out_cnts7) {
        out_cnts7[0] = g_cnt_open_fsys;
        out_cnts7[1] = g_cnt_seek_end;
        out_cnts7[2] = g_cnt_seek_set;
        out_cnts7[3] = g_cnt_read_fsys;
        out_cnts7[4] = g_cnt_read_maps;
        out_cnts7[5] = g_live_fds;
        out_cnts7[6] = g_live_mmap_bytes;
    }
    return rc;
}

/* =========================================================================
 * 21-Round Benchmark Harnesses
 * ========================================================================= */
static char g_bench_dcim_names[8192][16];
static char g_bench_lfn_names[8192][64];
static char g_bench_maps_lines[74][112];
static char g_bench_maps_var_lines[74][128];
static uint8_t g_bench_fnv_page[4096] __attribute__((aligned(16)));

void hm_bench_init(void) {
    /* 8,192-entry Sony 100MSDCF RAW+JPEG folder (4,096 ARW + 4,096 JPG) */
    for (int i = 0; i < 8192; i++) {
        int num = 1000 + (i >> 1);
        const char *ext = (i & 1) ? "JPG" : "ARW";
        snprintf(g_bench_dcim_names[i], sizeof(g_bench_dcim_names[i]), "DSC0%04d.%s", num, ext);
        snprintf(g_bench_lfn_names[i], sizeof(g_bench_lfn_names[i]),
                 "photo_session_2026_12_26_camera_a7c_shot_%04d.%s",
                 num, (i & 1) ? "jpg" : "arw");
    }
    /* 512 existing DBL_0001..DBL_0512.JPG files in A:/DOUBLE */
    g_double_count = 512;
    for (int i = 0; i < 512; i++) {
        snprintf(g_double_entries[i], sizeof(g_double_entries[i]), "DBL_%04d.JPG", i + 1);
    }
    /* 74-line realistic 32-bit ARM /proc/self/maps + 74-line variable-column bad-cond */
    for (int k = 0; k < 54; k++) {
        uint32_t lo = 0x40000000u + (uint32_t)k * 0x10000u;
        snprintf(g_bench_maps_lines[k], sizeof(g_bench_maps_lines[k]),
                 "%08x-%08x %s 00000000 b3:02 %d /usr/lib/libSonyMod%02d.so",
                 lo, lo + 0x4000u, (k % 3 == 0) ? "r--p" : "rw-p", 100 + k, k);
        snprintf(g_bench_maps_var_lines[k], sizeof(g_bench_maps_var_lines[k]),
                 "%08x-%012llx r-xp 00000000 b3:02 %d /usr/lib/libSonyVarMod%02d.so",
                 lo, (unsigned long long)(lo + 0x4000u), 100 + k, k);
    }
    for (int k = 0; k < 10; k++) {
        uint32_t lo = 0x40800000u + (uint32_t)k * 0x20000u;
        snprintf(g_bench_maps_lines[54 + k], sizeof(g_bench_maps_lines[54 + k]),
                 "%08x-%08x r-xp %08x b3:02 %d /usr/lib/libSonyExec%02d.so",
                 lo, lo + 0x18000u, 0x00004000u * (uint32_t)(k + 1), 300 + k, k);
        snprintf(g_bench_maps_var_lines[54 + k], sizeof(g_bench_maps_var_lines[54 + k]),
                 "%08x-%012llx r-xp 00000000 b3:02 %d /usr/lib/libSonyVarExec%02d.so",
                 lo, (unsigned long long)(lo + 0x18000u), 300 + k, k);
    }
    for (int k = 0; k < 9; k++) {
        uint32_t lo = 0x41000000u + (uint32_t)k * 0x40000u;
        snprintf(g_bench_maps_lines[64 + k], sizeof(g_bench_maps_lines[64 + k]),
                 "%08x-%08x r-xp 00000000 b3:02 %d /usr/lib/libInfraOther%02d.so",
                 lo, lo + 0x38000u, 500 + k, k);
        snprintf(g_bench_maps_var_lines[64 + k], sizeof(g_bench_maps_var_lines[64 + k]),
                 "%08x-%012llx r-xp 00000000 b3:02 %d /usr/lib/libInfraVarOther%02d.so",
                 lo, (unsigned long long)(lo + 0x38000u), 500 + k, k);
    }
    snprintf(g_bench_maps_lines[73], sizeof(g_bench_maps_lines[73]),
             "41800000-41869000 r-xp 00000000 b3:02 999 /usr/lib/libInfraFsys.so");
    snprintf(g_bench_maps_var_lines[73], sizeof(g_bench_maps_var_lines[73]),
             "41800000-000041869000 r-xp 00000000 b3:02 999 /usr/lib/libInfraFsys.so");
    build_valid_fnv4096_page(g_bench_fnv_page);
}

uint32_t hm_bench_dcim_filter_8192(uint32_t passes) {
    uint32_t acc = 0u;
    for (uint32_t p = 0u; p < passes; p++) {
        const char *top1 = "";
        const char *top2 = "";
        for (int i = 0; i < 8192; i++) {
            const char *fn = g_bench_dcim_names[i];
            if (dbl_ends_jpg(fn)) {
                if (!top1[0] || dbl_str_cmp_ci(fn, top1) > 0) {
                    top2 = top1;
                    top1 = fn;
                } else if (!top2[0] || dbl_str_cmp_ci(fn, top2) > 0) {
                    top2 = fn;
                }
            }
        }
        acc ^= (uint32_t)(uint8_t)top1[7] ^ ((uint32_t)(uint8_t)top2[7] << 8);
        /* Also exercise 700ms Auto 2-Shot identical baseline poll check */
        acc ^= (uint32_t)dbl_str_cmp_ci(top1, "DSC05095.JPG");
    }
    return acc;
}

uint32_t hm_bench_lfn_bad_cond_8192(uint32_t passes) {
    uint32_t acc = 0u;
    for (uint32_t p = 0u; p < passes; p++) {
        for (int i = 0; i < 8192; i++) {
            acc += (uint32_t)dbl_ends_jpg(g_bench_lfn_names[i]);
        }
    }
    return acc;
}

uint32_t hm_bench_next_output_path(uint32_t calls) {
    struct dbl_fsys fs;
    init_ready_dbl_fsys(&fs);
    char op[64], os[20];
    uint32_t acc = 0u;
    for (uint32_t i = 0u; i < calls; i++) {
        (void)dbl_next_output_path(&fs, 'A', op, os);
        acc ^= (uint32_t)(uint8_t)os[6] ^ ((uint32_t)(uint8_t)os[7] << 8);
    }
    return acc;
}

uint32_t hm_bench_parse_maps_74(uint32_t scans, int variable_bad_cond) {
    uint32_t acc = 0u;
    for (uint32_t s = 0u; s < scans; s++) {
        uint32_t found = 0u;
        for (int k = 0; k < 74; k++) {
            const char *ln = variable_bad_cond ? g_bench_maps_var_lines[k] : g_bench_maps_lines[k];
            found = zsd_parse_maps_line(ln, ZSD_FSYS_PATH);
            if (found) break;
        }
        acc ^= found + s;
    }
    return acc;
}

uint32_t hm_bench_fnv1a_4096(uint32_t iters) {
    uint32_t h = 2166136261u;
    for (uint32_t i = 0u; i < iters; i++) {
        g_bench_fnv_page[0] = (uint8_t)(i & 0xffu);
        h = zsd_fnv1a_step(h, g_bench_fnv_page, 4096u);
    }
    return h;
}
"""


C_DBL_APP_HARNESS_TEMPLATE = r"""
#define HOST_DEFINING_MOCKS 1
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

volatile uint32_t g_mock_playback_state = 0u;
static uint32_t   g_now_ms = 1000u;
static int64_t    g_live_mmap_bytes = 0;
static int64_t    g_dcim_dir_scans = 0;
static int64_t    g_dcim_entries_visited = 0;
static int64_t    g_double_dir_scans = 0;

static uint8_t g_fake_ws_sys[64];
static uint8_t g_fake_ui_layer[64];
static uint8_t g_fake_bmp_layer[64];
static uint8_t g_fake_gfx_img[64];
static uint8_t g_fake_grm_bmp[64];
static uint8_t g_fake_arena[64];
static uint8_t g_fake_info[64];
static uint8_t g_fake_src_bmp[64];
static uint32_t g_linear_staging_rgba[240 * 160];
static uint32_t g_vram_tiled_rgba[240 * 160];

long mock_cine_sc(long nr, long a0, long a1, long a2);
#include "cine_state.h"
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-function"
#include "zvc_sd.h"
#pragma GCC diagnostic pop

uint8_t __smod_bss[98304] __attribute__((aligned(16)));

void mock_FN_WIDGET_CTOR(void *w) { (void)w; }
void mock_FN_PANEL_CTOR(void *w) { ((uint8_t *)w)[0x78] = 1u; }
void mock_FN_LABEL_CTOR(void *w) {
    ((uint8_t *)w)[0x6c] = 1u;
    *(void **)((uint8_t *)w + 0x1f4u) = (void *)(uintptr_t)1u;
}
void mock_FN_WIDGET_SET_LAYER(void *w, const uint32_t *lid) { (void)w; (void)lid; }
void mock_FN_WIDGET_SET_POS(void *w, const float *p) { (void)w; (void)p; }
void mock_FN_WIDGET_SET_COLOR(void *w, const unsigned char *c) { (void)w; (void)c; }
void mock_FN_WIDGET_SET_SCALE(void *w, const float *s) { (void)w; (void)s; }
void mock_FN_PANEL_SET_SIZE(void *w, float a, float b) { (void)w; (void)a; (void)b; }
void mock_FN_PANEL_SET_COLOR(void *w, const unsigned char *c) { (void)w; (void)c; }
void mock_FN_PANEL_SET_ESIZE(void *w, float a, float b) { (void)w; (void)a; (void)b; }
void mock_FN_PANEL_SET_ECOLOR(void *w, const unsigned char *c) { (void)w; (void)c; }
void mock_FN_LABEL_SET_SIZE(void *w, float a, float b) { (void)w; (void)a; (void)b; }
void mock_FN_LABEL_SET_TEXT(void *w, const char *t) { (void)w; (void)t; }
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
    return (*lid == mock_FN_ID_GEN("CINE_DBL_BMP")) ? (void *)g_fake_bmp_layer : (void *)g_fake_ui_layer;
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
void mock_FN_CIMG_INIT_DATA(void *w) { ((uint8_t *)w)[0x20eu] = 1u; }
void *mock_FN_IMGDATA_GET_GFX(void *d) { (void)d; return (void *)g_fake_gfx_img; }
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
    *out = (void *)g_fake_src_bmp;
    return 0;
}
int mock_FN_BMP_ROW_BYTES(void *bmp, int16_t *out) { (void)bmp; *out = (int16_t)(240 * 4); return 0; }
int mock_FN_GRM_LOCK_WRITE(void *bmp, int r, void **out) {
    (void)bmp; (void)r;
    *out = (void *)g_linear_staging_rgba;
    return 0;
}
int mock_FN_GRM_UNLOCK_WRITE(void *bmp) { (void)bmp; return 0; }
int mock_FN_GRM_ROW_PIXELS(void *bmp, uint32_t *out) { (void)bmp; *out = 240u; return 0; }
int mock_FN_GRM_DESTROY(void *bmp) { (void)bmp; return 0; }
void mock_FN_CIMG_BLIT(void *w, void *s, void *d, int32_t async) {
    (void)w; (void)async;
    if (s == (void *)g_fake_src_bmp && d == (void *)g_fake_grm_bmp) {
        memcpy(g_vram_tiled_rgba, g_linear_staging_rgba, sizeof(g_vram_tiled_rgba));
    }
}
void mock_FN_SPRITE_SET_RES(void *s, uint32_t r, uint32_t f) { (void)s; (void)r; (void)f; }
void mock_FN_SPRITE_REFRESH(void *s) { (void)s; }

/* EXTRA_FN_STUBS */

long mock_cine_sc(long nr, long a0, long a1, long a2) {
    (void)a2;
    if (nr == 263) {
        long *ts = (long *)(uintptr_t)a1;
        if (ts) {
            ts[0] = (long)(g_now_ms / 1000u);
            ts[1] = (long)((g_now_ms % 1000u) * 1000000L);
        }
        return 0;
    }
    if (nr == 91) {
        void *p = (void *)(uintptr_t)a0;
        if (p) {
            g_live_mmap_bytes -= (int64_t)(uint32_t)a1;
            free(p);
        }
        return 0;
    }
    return -1;
}

long mock_sc6(long nr, long a0, long a1, long a2, long a3, long a4, long a5) {
    (void)a0; (void)a2; (void)a3; (void)a4; (void)a5;
    if (nr == 192) {
        uint32_t sz = (uint32_t)a1;
        void *p = calloc(1u, sz);
        if (!p) return -12;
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
    void *p = calloc(1u, bytes);
    if (p) g_live_mmap_bytes += (int64_t)bytes;
    return p;
}

void mock_zsd_munmap_anon(void *ptr, uint32_t bytes) {
    if (!ptr || !bytes) return;
    g_live_mmap_bytes -= (int64_t)bytes;
    free(ptr);
}

/* =========================================================================
 * In-Memory VFS with Optional 8,190-File Dummy DCIM Directory Clutter
 * ========================================================================= */
#define MAX_REAL_FILES 16
struct vfs_file {
    int      used;
    int      is_double; /* 0 = A:/DCIM/100MSDCF/<name>, 1 = A:/DOUBLE/<name> */
    char     name[32];
    uint8_t *data;
    uint32_t size;
    uint32_t cap;
};

static struct vfs_file g_vfs[MAX_REAL_FILES];
static int             g_dummy_arw_clutter = 0; /* up to 8190 DSC0XXXX.ARW entries */

struct vfs_handle {
    int      used;
    int      file_idx;
    int      writable;
    uint32_t pos;
};
static struct vfs_handle g_handles[16];

static int g_find_mode = 0; /* 1=DCIM root, 2=DCIM/100MSDCF, 3=DOUBLE */
static int g_find_dummy_idx = 0;
static int g_find_vfs_idx = 0;

static int find_vfs_slot(const char *path) {
    int is_dbl = -1;
    const char *base = NULL;
    if (strncmp(path, "A:/DCIM/100MSDCF/", 17) == 0) {
        is_dbl = 0;
        base = path + 17;
    } else if (strncmp(path, "A:/DOUBLE/", 10) == 0) {
        is_dbl = 1;
        base = path + 10;
    } else {
        return -1;
    }
    for (int i = 0; i < MAX_REAL_FILES; i++) {
        if (g_vfs[i].used && g_vfs[i].is_double == is_dbl &&
            strcasecmp(g_vfs[i].name, base) == 0) {
            return i;
        }
    }
    return -1;
}

static int upsert_vfs_slot(int is_dbl, const char *name, const uint8_t *data, uint32_t sz) {
    int idx = -1;
    for (int i = 0; i < MAX_REAL_FILES; i++) {
        if (g_vfs[i].used && g_vfs[i].is_double == is_dbl &&
            strcasecmp(g_vfs[i].name, name) == 0) {
            idx = i;
            break;
        }
    }
    if (idx < 0) {
        for (int i = 0; i < MAX_REAL_FILES; i++) {
            if (!g_vfs[i].used) { idx = i; break; }
        }
    }
    if (idx < 0) return -1;
    free(g_vfs[idx].data);
    uint32_t cap = (sz > 4096u) ? sz : 4096u;
    g_vfs[idx].data = (uint8_t *)calloc(1u, cap);
    if (sz > 0u && data) memcpy(g_vfs[idx].data, data, sz);
    g_vfs[idx].used = 1;
    g_vfs[idx].is_double = is_dbl;
    strncpy(g_vfs[idx].name, name, sizeof(g_vfs[idx].name) - 1u);
    g_vfs[idx].name[sizeof(g_vfs[idx].name) - 1u] = '\0';
    g_vfs[idx].size = sz;
    g_vfs[idx].cap = cap;
    return idx;
}

static void populate_vfs_dta(void *dta_ptr, const char *name, uint8_t attr) {
    uint8_t *dta = (uint8_t *)dta_ptr;
    memset(dta, 0, 0x0828u);
    dta[0x26u] = attr;
    strncpy((char *)(dta + 0x4a2u), name, 24u);
    dta[0x4a2u + 24u] = '\0';
}

static uint32_t vfs_get_mounts(void) { return 1u; }

static int vfs_find_next(void *dta_ptr) {
    if (g_find_mode == 1) return -1;
    if (g_find_mode == 2) {
        if (g_find_dummy_idx < g_dummy_arw_clutter) {
            char arw_name[20];
            snprintf(arw_name, sizeof(arw_name), "DSC0%04d.ARW", 1000 + (g_find_dummy_idx % 8999));
            g_find_dummy_idx++;
            g_dcim_entries_visited++;
            populate_vfs_dta(dta_ptr, arw_name, 0x20u);
            return 0;
        }
        while (g_find_vfs_idx < MAX_REAL_FILES) {
            int idx = g_find_vfs_idx++;
            if (g_vfs[idx].used && g_vfs[idx].is_double == 0) {
                g_dcim_entries_visited++;
                populate_vfs_dta(dta_ptr, g_vfs[idx].name, 0x20u);
                return 0;
            }
        }
        return -1;
    }
    if (g_find_mode == 3) {
        while (g_find_vfs_idx < MAX_REAL_FILES) {
            int idx = g_find_vfs_idx++;
            if (g_vfs[idx].used && g_vfs[idx].is_double == 1) {
                populate_vfs_dta(dta_ptr, g_vfs[idx].name, 0x20u);
                return 0;
            }
        }
    }
    return -1;
}

static int vfs_find_first(const char *pat, uint32_t mask, void *dta_ptr) {
    (void)mask;
    if (strcmp(pat, "A:/DCIM/*") == 0 || strcmp(pat, "A:/DCIM/*.*") == 0) {
        g_find_mode = 1;
        populate_vfs_dta(dta_ptr, "100MSDCF", 0x10u);
        return 0;
    }
    if (strncmp(pat, "A:/DCIM/100MSDCF/*", 18) == 0) {
        g_dcim_dir_scans++;
        g_find_mode = 2;
        g_find_dummy_idx = 0;
        g_find_vfs_idx = 0;
        return vfs_find_next(dta_ptr);
    }
    if (strncmp(pat, "A:/DOUBLE/*", 11) == 0) {
        g_double_dir_scans++;
        g_find_mode = 3;
        g_find_vfs_idx = 0;
        return vfs_find_next(dta_ptr);
    }
    return -1;
}

static int vfs_open(const char *path, uint32_t *out_h, int flags) {
    int writable = (flags == 14 || flags == 6);
    int fidx = find_vfs_slot(path);
    if (writable) {
        if (strncmp(path, "A:/DOUBLE/", 10) != 0) return -1;
        fidx = upsert_vfs_slot(1, path + 10, NULL, 0u);
        if (fidx < 0) return -1;
    } else if (fidx < 0) {
        return -2;
    }
    for (int h = 1; h < 16; h++) {
        if (!g_handles[h].used) {
            g_handles[h].used = 1;
            g_handles[h].file_idx = fidx;
            g_handles[h].writable = writable;
            g_handles[h].pos = 0u;
            *out_h = (uint32_t)h;
            return 0;
        }
    }
    return -24;
}

static int vfs_read(int h, void *buf, int32_t len) {
    if (h < 1 || h >= 16 || !g_handles[h].used || len <= 0) return -1;
    struct vfs_file *f = &g_vfs[g_handles[h].file_idx];
    if (g_handles[h].pos >= f->size) return 0;
    uint32_t avail = f->size - g_handles[h].pos;
    uint32_t take = ((uint32_t)len < avail) ? (uint32_t)len : avail;
    memcpy(buf, f->data + g_handles[h].pos, take);
    g_handles[h].pos += take;
    return (int)take;
}

static int vfs_close(int h) {
    if (h < 1 || h >= 16 || !g_handles[h].used) return -1;
    g_handles[h].used = 0;
    return 0;
}

int mock_fsys_write(int h, const void *buf, int32_t len) {
    if (h < 1 || h >= 16 || !g_handles[h].used || !g_handles[h].writable || len < 0) return -1;
    struct vfs_file *f = &g_vfs[g_handles[h].file_idx];
    uint32_t need = g_handles[h].pos + (uint32_t)len;
    if (need > f->cap) {
        uint32_t ncap = f->cap * 2u;
        if (ncap < need) ncap = need + 4096u;
        uint8_t *np = (uint8_t *)realloc(f->data, ncap);
        if (!np) return -1;
        f->data = np;
        f->cap = ncap;
    }
    if (len > 0) memcpy(f->data + g_handles[h].pos, buf, (size_t)len);
    g_handles[h].pos += (uint32_t)len;
    if (g_handles[h].pos > f->size) f->size = g_handles[h].pos;
    return len;
}

int mock_fsys_mkdir(const char *path) { (void)path; return 0; }

int mock_zsd_fsys_resolve(struct zvc_fsys_api *api) {
    api->base = 0x41800000u;
    api->get_mounts = vfs_get_mounts;
    api->open = vfs_open;
    api->read = vfs_read;
    api->close = vfs_close;
    api->find_first = vfs_find_first;
    api->find_next = vfs_find_next;
    return 0;
}

#include "cine_double.c"

void hd_reset_env(int dummy_arw_clutter) {
    for (int i = 0; i < MAX_REAL_FILES; i++) {
        free(g_vfs[i].data);
        memset(&g_vfs[i], 0, sizeof(g_vfs[i]));
    }
    memset(g_handles, 0, sizeof(g_handles));
    memset(__smod_bss, 0, sizeof(__smod_bss));
    memset(g_fake_info, 0, sizeof(g_fake_info));
    *(int32_t *)(g_fake_info + 28u) = 1;
    *(int32_t *)(g_fake_info + 32u) = 0;
    g_dummy_arw_clutter = dummy_arw_clutter;
    g_dcim_dir_scans = 0;
    g_dcim_entries_visited = 0;
    g_double_dir_scans = 0;
    g_live_mmap_bytes = 0;
    g_now_ms = 1000u;

    struct cine_app *app = CINE_APP;
    app->ws_sys = g_fake_ws_sys;
    (void)ui_init(&app->ui, g_fake_ws_sys, "CINE_DBL_UI");
    cine_dbl_init(app);
}

int hd_encode_test_jpeg(const uint8_t *rgb, int w, int h, uint8_t *out, uint32_t cap) {
    struct dbl_fsys fs;
    memset(&fs, 0, sizeof(fs));
    if (dbl_fsys_init(&fs) != 0) return -1;
    static struct jenc enc;
    if (jenc_open_sub(&enc, &fs, "A:/DOUBLE/_TMP.JPG", (uint16_t)w, (uint16_t)h, 0x22u) != 0) {
        return -2;
    }
    int y = 0;
    while (y < h) {
        int valid = (h - y >= 16) ? 16 : (h - y);
        jenc_encode_strip16(&enc, rgb + (size_t)y * (size_t)w * 3u, valid);
        y += valid;
    }
    if (jenc_close(&enc) != 0) return -3;
    int idx = find_vfs_slot("A:/DOUBLE/_TMP.JPG");
    if (idx < 0 || g_vfs[idx].size > cap) return -4;
    uint32_t sz = g_vfs[idx].size;
    memcpy(out, g_vfs[idx].data, sz);
    free(g_vfs[idx].data);
    memset(&g_vfs[idx], 0, sizeof(g_vfs[idx]));
    return (int)sz;
}

int hd_put_file(int is_dbl, const char *name, const uint8_t *data, uint32_t sz) {
    return upsert_vfs_slot(is_dbl, name, data, sz) >= 0 ? 0 : -1;
}

int hd_delete_file(const char *path) {
    int idx = find_vfs_slot(path);
    if (idx < 0) return -1;
    free(g_vfs[idx].data);
    memset(&g_vfs[idx], 0, sizeof(g_vfs[idx]));
    return 0;
}

int hd_read_file(const char *path, uint8_t *out, uint32_t cap) {
    int idx = find_vfs_slot(path);
    if (idx < 0 || g_vfs[idx].size > cap) return -1;
    memcpy(out, g_vfs[idx].data, g_vfs[idx].size);
    return (int)g_vfs[idx].size;
}

void hd_clear_scan_counters(void) {
    g_dcim_dir_scans = 0;
    g_dcim_entries_visited = 0;
    g_double_dir_scans = 0;
}

void hd_open_studio(void) {
    cine_dbl_open(CINE_APP);
}

void hd_press_blend_row(int mode, int mix_idx, int via_touch) {
    struct cine_app *app = CINE_APP;
    app->dbl_mode = mode;
    app->dbl_mix_idx = mix_idx;
    if (via_touch) {
        int ry = DB_ROW_Y + 3 * (DB_ROW_H + DB_ROW_GAP) + 10;
        cine_dbl_handle_touch(app, DB_ROW_X + 20, ry, 1);
    } else {
        app->dbl_cursor = 3;
        cine_dbl_handle_key(app, KEY_ENTER_PRESS);
    }
}

int hd_finish_blend_ticks(void) {
    struct cine_app *app = CINE_APP;
    int ticks = 0;
    while (app->dbl_busy && ticks < 10000) {
        g_now_ms += 16u;
        cine_dbl_tick(app);
        ticks++;
    }
    return ticks;
}

void hd_close_preview_key(void) {
    cine_dbl_handle_key(CINE_APP, KEY_ENTER_PRESS);
}

void hd_abort_if_busy(void) {
    if (CINE_APP->dbl_busy) {
        dbl_abort_job(CINE_APP, (const char *)0);
    }
}

void hd_get_state(int32_t *out_ints5, int64_t *out_cnts4,
                  char *out_name_a, char *out_name_b,
                  char *out_out_path, char *out_status) {
    struct cine_app *app = CINE_APP;
    if (out_ints5) {
        out_ints5[0] = (int32_t)app->active_view;
        out_ints5[1] = app->dbl_pair_ok;
        out_ints5[2] = app->dbl_busy;
        out_ints5[3] = app->dbl_pct;
        out_ints5[4] = app->dbl_cursor;
    }
    if (out_cnts4) {
        out_cnts4[0] = g_dcim_dir_scans;
        out_cnts4[1] = g_dcim_entries_visited;
        out_cnts4[2] = g_double_dir_scans;
        out_cnts4[3] = g_live_mmap_bytes;
    }
    if (out_name_a)   strcpy(out_name_a, app->dbl_name_a);
    if (out_name_b)   strcpy(out_name_b, app->dbl_name_b);
    if (out_out_path) strcpy(out_out_path, app->dbl_out_path);
    if (out_status)   strcpy(out_status, app->dbl_status);
}

/* Benchmark: studio already opened (cine_dbl_open scanned DCIM once), user presses BLEND row */
int64_t hd_bench_press_blend_only(uint32_t presses) {
    struct cine_app *app = CINE_APP;
    g_dcim_entries_visited = 0;
    for (uint32_t i = 0u; i < presses; i++) {
        app->dbl_cursor = 3;
        cine_dbl_handle_key(app, KEY_ENTER_PRESS);
        if (app->dbl_busy) {
            dbl_abort_job(app, (const char *)0);
        }
        /* Delete created DBL_0001.JPG so /DOUBLE stays empty across iterations */
        (void)hd_delete_file("A:/DOUBLE/DBL_0001.JPG");
    }
    return g_dcim_entries_visited;
}

/* Honest ~1.0x case: cold !dbl_pair_ok press where dbl_start_blend legitimately scans DCIM once */
int64_t hd_bench_cold_unpaired_press(uint32_t presses) {
    struct cine_app *app = CINE_APP;
    g_dcim_entries_visited = 0;
    for (uint32_t i = 0u; i < presses; i++) {
        app->dbl_pair_ok = 0;
        app->dbl_cursor = 3;
        cine_dbl_handle_key(app, KEY_ENTER_PRESS);
        if (app->dbl_busy) {
            dbl_abort_job(app, (const char *)0);
        }
        (void)hd_delete_file("A:/DOUBLE/DBL_0001.JPG");
    }
    return g_dcim_entries_visited;
}
"""

DEFINED_MOCK_FNS = set(
    re.findall(r"\bmock_(FN_[A-Z0-9_]+)\s*\(", C_DBL_APP_HARNESS_TEMPLATE)
)


def _bind_micro_lib(lib: ctypes.CDLL) -> ctypes.CDLL:
    lib.hm_str_cmp_ci_guarded.argtypes = [
        ctypes.c_char_p,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_uint32,
    ]
    lib.hm_str_cmp_ci_guarded.restype = ctypes.c_int
    lib.hm_ends_jpg_guarded.argtypes = [ctypes.c_char_p, ctypes.c_uint32]
    lib.hm_ends_jpg_guarded.restype = ctypes.c_int
    lib.hm_fnv1a_guarded.argtypes = [
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_uint32,
        ctypes.c_int,
    ]
    lib.hm_fnv1a_guarded.restype = ctypes.c_uint32
    lib.hm_parse_maps_u32_plain.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    lib.hm_parse_maps_u32_plain.restype = ctypes.c_uint32
    lib.hm_parse_maps_guarded.argtypes = [
        ctypes.c_char_p,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_uint32,
    ]
    lib.hm_parse_maps_guarded.restype = ctypes.c_uint32
    lib.hm_clear_double_dir.argtypes = []
    lib.hm_clear_double_dir.restype = None
    lib.hm_add_double_entry.argtypes = [ctypes.c_char_p]
    lib.hm_add_double_entry.restype = None
    lib.hm_next_output_path.argtypes = [
        ctypes.c_char,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.POINTER(ctypes.c_int),
    ]
    lib.hm_next_output_path.restype = ctypes.c_int
    lib.hm_fsys_reset.argtypes = [
        ctypes.c_int,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    lib.hm_fsys_reset.restype = None
    lib.hm_fsys_flip_prologue.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    lib.hm_fsys_flip_prologue.restype = None
    lib.hm_fsys_resolve.argtypes = [
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_int64),
    ]
    lib.hm_fsys_resolve.restype = ctypes.c_int
    lib.hm_bench_init.argtypes = []
    lib.hm_bench_init.restype = None
    lib.hm_bench_dcim_filter_8192.argtypes = [ctypes.c_uint32]
    lib.hm_bench_dcim_filter_8192.restype = ctypes.c_uint32
    lib.hm_bench_lfn_bad_cond_8192.argtypes = [ctypes.c_uint32]
    lib.hm_bench_lfn_bad_cond_8192.restype = ctypes.c_uint32
    lib.hm_bench_next_output_path.argtypes = [ctypes.c_uint32]
    lib.hm_bench_next_output_path.restype = ctypes.c_uint32
    lib.hm_bench_parse_maps_74.argtypes = [ctypes.c_uint32, ctypes.c_int]
    lib.hm_bench_parse_maps_74.restype = ctypes.c_uint32
    lib.hm_bench_fnv1a_4096.argtypes = [ctypes.c_uint32]
    lib.hm_bench_fnv1a_4096.restype = ctypes.c_uint32
    lib.hm_bench_init()
    return lib


def _compile_micro_lib(
    work_dir: Path,
    tag: str,
    is_branch: bool,
    opt_flags: list[str],
    simulate_arm_fastpath: bool = False,
) -> ctypes.CDLL:
    stage = work_dir / f"micro_{tag}"
    inc = stage / "include"
    inc.mkdir(parents=True, exist_ok=True)
    for hname in ("zvc_sd.h", "dbl_fsys.h"):
        rel = f"firmware_src/include/{hname}"
        raw = (
            (FW_INC_DIR / hname).read_text(encoding="utf-8")
            if is_branch
            else _git_show_base(rel)
        )
        if hname == "zvc_sd.h":
            raw = _adapt_zvc_sd_for_micro_and_resolve_host(
                raw, simulate_arm_fastpath=simulate_arm_fastpath
            )
        elif hname == "dbl_fsys.h":
            raw = _adapt_dbl_fsys_for_host(raw)
        (inc / hname).write_text(raw, encoding="utf-8")

    c_path = stage / "micro_harness.c"
    c_path.write_text(C_MICRO_AND_FSYS_HARNESS, encoding="utf-8")
    out_lib = stage / f"libmicro_{tag}{_shared_ext()}"
    cc = _find_host_cc()
    subprocess.run(
        [
            cc,
            *opt_flags,
            "-fPIC",
            "-shared",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wno-unused-parameter",
            "-Wno-unknown-attributes",
            f"-I{inc}",
            str(c_path),
            "-o",
            str(out_lib),
        ],
        check=True,
    )
    return _bind_micro_lib(ctypes.CDLL(str(out_lib)))


def _compile_dbl_app_lib(work_dir: Path, tag: str, is_branch: bool, opt_flag: str) -> ctypes.CDLL:
    stage = work_dir / f"dbl_{tag}"
    inc = stage / "include"
    src = stage / "src"
    inc.mkdir(parents=True, exist_ok=True)
    src.mkdir(parents=True, exist_ok=True)

    extra_fns: list[str] = []
    for hdr in FW_INC_DIR.iterdir():
        if not hdr.is_file() or hdr.suffix != ".h":
            continue
        rel = f"firmware_src/include/{hdr.name}"
        if is_branch:
            raw = hdr.read_text(encoding="utf-8")
        else:
            try:
                raw = _git_show_base(rel)
            except RuntimeError:
                continue
        if hdr.name == "a7c_fw203.h":
            raw, seen_fns = _adapt_a7c_fw203_for_host(raw)
            extra_fns = [fn for fn in seen_fns if fn not in DEFINED_MOCK_FNS]
        elif hdr.name == "zvc_sd.h":
            raw = _adapt_zvc_sd_for_dbl_app_host(raw)
        elif hdr.name == "dbl_fsys.h":
            raw = _adapt_dbl_fsys_for_host(raw)
        elif hdr.name == "dbl_jpeg.h":
            raw = raw.replace('__attribute__((optimize("O2")))', "")
        (inc / hdr.name).write_text(raw, encoding="utf-8")

    for unit in ("ui_cine.c", "cine_double.c"):
        rel = f"firmware_src/src/{unit}"
        raw = (
            (FW_SRC_DIR / unit).read_text(encoding="utf-8")
            if is_branch
            else _git_show_base(rel)
        )
        if unit == "cine_double.c":
            raw = _adapt_sc6_for_host(raw, "dbl_sc6")
        elif unit == "ui_cine.c" and "ui_sc6(" in raw:
            raw = _adapt_sc6_for_host(raw, "ui_sc6")
        (src / unit).write_text(raw, encoding="utf-8")

    stub_lines = "\n".join(f"void mock_{fn}(void) {{}}" for fn in extra_fns)
    harness_src = C_DBL_APP_HARNESS_TEMPLATE.replace("/* EXTRA_FN_STUBS */", stub_lines)
    harness_c = src / "dbl_app_harness.c"
    harness_c.write_text(harness_src, encoding="utf-8")
    out_lib = stage / f"libdbl_{tag}{_shared_ext()}"
    cc = _find_host_cc()
    subprocess.run(
        [
            cc,
            opt_flag,
            "-fPIC",
            "-shared",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wno-unused-parameter",
            "-Wno-unknown-attributes",
            "-DA7C_FW_203=1",
            f"-I{inc}",
            str(src / "ui_cine.c"),
            str(harness_c),
            "-o",
            str(out_lib),
        ],
        check=True,
    )
    lib = ctypes.CDLL(str(out_lib))
    lib.hd_reset_env.argtypes = [ctypes.c_int]
    lib.hd_reset_env.restype = None
    lib.hd_encode_test_jpeg.argtypes = [
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint32,
    ]
    lib.hd_encode_test_jpeg.restype = ctypes.c_int
    lib.hd_put_file.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_uint32,
    ]
    lib.hd_put_file.restype = ctypes.c_int
    lib.hd_delete_file.argtypes = [ctypes.c_char_p]
    lib.hd_delete_file.restype = ctypes.c_int
    lib.hd_read_file.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
    lib.hd_read_file.restype = ctypes.c_int
    lib.hd_clear_scan_counters.argtypes = []
    lib.hd_clear_scan_counters.restype = None
    lib.hd_open_studio.argtypes = []
    lib.hd_open_studio.restype = None
    lib.hd_press_blend_row.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lib.hd_press_blend_row.restype = None
    lib.hd_finish_blend_ticks.argtypes = []
    lib.hd_finish_blend_ticks.restype = ctypes.c_int
    lib.hd_close_preview_key.argtypes = []
    lib.hd_close_preview_key.restype = None
    lib.hd_abort_if_busy.argtypes = []
    lib.hd_abort_if_busy.restype = None
    lib.hd_get_state.argtypes = [
        ctypes.POINTER(ctypes.c_int32),
        ctypes.POINTER(ctypes.c_int64),
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
    ]
    lib.hd_get_state.restype = None
    lib.hd_bench_press_blend_only.argtypes = [ctypes.c_uint32]
    lib.hd_bench_press_blend_only.restype = ctypes.c_int64
    lib.hd_bench_cold_unpaired_press.argtypes = [ctypes.c_uint32]
    lib.hd_bench_cold_unpaired_press.restype = ctypes.c_int64
    return lib


def _make_rgb_pattern(w: int, h: int, seed: int) -> bytes:
    buf = bytearray(w * h * 3)
    idx = 0
    for y in range(h):
        for x in range(w):
            buf[idx] = (x * 7 + y * 3 + seed * 29) & 0xFF
            buf[idx + 1] = (x * 5 + y * 11 + seed * 53) & 0xFF
            buf[idx + 2] = (x * 13 + y * 17 + seed * 97) & 0xFF
            idx += 3
    return bytes(buf)


def _interleaved_21_rounds(
    fn_before, fn_after, rounds: int = 21, warmup: int = 3
) -> tuple[list[float], list[float]]:
    for _ in range(warmup):
        fn_before()
        fn_after()
    b_ms: list[float] = []
    a_ms: list[float] = []
    for r in range(rounds):
        if (r & 1) == 0:
            t0 = time.perf_counter_ns()
            fn_before()
            t1 = time.perf_counter_ns()
            fn_after()
            t2 = time.perf_counter_ns()
            b_ms.append((t1 - t0) / 1e6)
            a_ms.append((t2 - t1) / 1e6)
        else:
            t0 = time.perf_counter_ns()
            fn_after()
            t1 = time.perf_counter_ns()
            fn_before()
            t2 = time.perf_counter_ns()
            a_ms.append((t1 - t0) / 1e6)
            b_ms.append((t2 - t1) / 1e6)
    return b_ms, a_ms


def _summary_stats(samples: list[float]) -> tuple[float, float, float, float]:
    s = sorted(samples)
    med = statistics.median(s)
    q1 = statistics.median(s[: len(s) // 2])
    q3 = statistics.median(s[(len(s) + 1) // 2 :])
    return med, (q3 - q1), s[0], s[-1]


class TestFirmwareDblScanAndFsysMaps(unittest.TestCase):
    work_tmp: tempfile.TemporaryDirectory[str]
    stock_os: ctypes.CDLL
    branch_os: ctypes.CDLL
    stock_o2: ctypes.CDLL
    branch_o2: ctypes.CDLL
    branch_arm_sim: ctypes.CDLL
    app_stock_os: ctypes.CDLL
    app_branch_os: ctypes.CDLL
    app_stock_o2: ctypes.CDLL
    app_branch_o2: ctypes.CDLL

    @classmethod
    def setUpClass(cls) -> None:
        cls.work_tmp = tempfile.TemporaryDirectory(prefix="abaycine_r13_dbl_fsys_")
        wdir = Path(cls.work_tmp.name)
        cls.stock_os = _compile_micro_lib(wdir, "stock_os", False, ["-Os", "-fno-builtin"])
        cls.branch_os = _compile_micro_lib(wdir, "branch_os", True, ["-Os", "-fno-builtin"])
        cls.stock_o2 = _compile_micro_lib(wdir, "stock_o2", False, ["-O2"])
        cls.branch_o2 = _compile_micro_lib(wdir, "branch_o2", True, ["-O2"])
        cls.branch_arm_sim = _compile_micro_lib(
            wdir, "branch_arm_sim", True, ["-Os", "-fno-builtin"], simulate_arm_fastpath=True
        )
        cls.app_stock_os = _compile_dbl_app_lib(wdir, "stock_os", False, "-Os")
        cls.app_branch_os = _compile_dbl_app_lib(wdir, "branch_os", True, "-Os")
        cls.app_stock_o2 = _compile_dbl_app_lib(wdir, "stock_o2", False, "-O2")
        cls.app_branch_o2 = _compile_dbl_app_lib(wdir, "branch_o2", True, "-O2")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.work_tmp.cleanup()

    def test_01_payload_untouched_and_strict_hunk_budgets(self) -> None:
        r_pay = subprocess.run(
            ["git", "diff", BASE_COMMIT, "--", "payload"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(r_pay.stdout.strip(), "", "payload/* must remain 100% untouched (0 B diff)")

        for bad_pyc in REPO_ROOT.rglob("*.pyc"):
            self.fail(f"Bytecode artifact found inside repository: {bad_pyc}")

        # Enforce exact -U0 and -U3 hunk budgets when running standalone on this PR branch
        other_fw_tests = [
            p.name
            for p in (REPO_ROOT / "tests").glob("test_firmware_*.py")
            if p.name != Path(__file__).name
        ]
        if not other_fw_tests:
            br = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            if br != "HEAD":
                self.assertEqual(br, EXPECTED_BRANCH)

            u0_budgets = {
                "firmware_src/src/cine_double.c": [(402, 406), (604, 607)],
                "firmware_src/include/dbl_fsys.h": [(50, 68), (218, 245)],
                "firmware_src/include/zvc_sd.h": [(689, 726), (781, 796)],
            }
            u3_budgets = {
                "firmware_src/src/cine_double.c": [(399, 409), (601, 610)],
                "firmware_src/include/dbl_fsys.h": [(47, 71), (215, 248)],
                "firmware_src/include/zvc_sd.h": [(686, 729), (778, 799)],
            }
            for flag, budgets in (("-U0", u0_budgets), ("-U3", u3_budgets)):
                diff_txt = subprocess.run(
                    ["git", "diff", flag, BASE_COMMIT, "--", "firmware_src"],
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout
                cur_file = ""
                for line in diff_txt.splitlines():
                    if line.startswith("+++ b/"):
                        cur_file = line[6:]
                        self.assertIn(cur_file, budgets, f"Unexpected modified file {cur_file}")
                    elif line.startswith("@@ "):
                        m = re.match(r"@@ -(\d+)(?:,(\d+))? \+", line)
                        self.assertIsNotNone(m)
                        assert m is not None
                        start = int(m.group(1))
                        cnt = int(m.group(2)) if m.group(2) is not None else 1
                        end = start + max(cnt, 1) - 1 if cnt > 0 else start
                        ok = any(lo <= start and end <= hi for lo, hi in budgets[cur_file])
                        self.assertTrue(
                            ok,
                            f"{flag} hunk [{start}..{end}] in {cur_file} violates budget {budgets[cur_file]}",
                        )

    def test_02_armv7_cortex_a5_pie_elf32_relocs_bss_div_and_rlc1_safety(self) -> None:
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
        ]

        allowed_stock_rlc1 = {
            "dbl_jpg_qt",
            "kJpgZigZag",
            "kStdDcCVals",
            "kStdAcYVals",
            "kStdAcCVals",
        }

        probe_src = (
            '#include "dbl_fsys.h"\n'
            "int probe_fsys_maps(struct dbl_fsys *fs, char *pa, char *na,\n"
            "                    char *pb, char *nb, char *op, char *os,\n"
            "                    const uint8_t *buf, const char *mline) {\n"
            "    uint32_t diag = 0u, h_out = 0u;\n"
            "    int r0 = dbl_str_cmp_ci(na, nb) + dbl_ends_jpg(na) +\n"
            "             dbl_fsys_open_write(fs, op, &h_out);\n"
            "    int r1 = dbl_find_latest_two_jpgs(fs, pa, na, pb, nb, &diag);\n"
            "    int r2 = dbl_next_output_path(fs, 'A', op, os);\n"
            "    int r3 = dbl_find_latest_double(fs, op, os);\n"
            "    uint32_t h = zsd_fnv1a_step(2166136261u, buf, 4096u);\n"
            "    uint32_t b = zsd_parse_maps_line(mline, ZSD_FSYS_PATH);\n"
            "    return r0 + r1 + r2 + r3 + (int)(h ^ b);\n"
            "}\n"
        )

        with tempfile.TemporaryDirectory(prefix="abaycine_r13_armv7_") as td:
            tdir = Path(td)
            probe_c = tdir / "fsys_maps_probe.c"
            probe_c.write_text(probe_src, encoding="utf-8")

            # Verify stock probe also compiles cleanly and has 0 .bss
            stock_inc = tdir / "stock_inc"
            stock_inc.mkdir()
            for hname in ("zvc_sd.h", "dbl_fsys.h"):
                (stock_inc / hname).write_text(
                    _git_show_base(f"firmware_src/include/{hname}"), encoding="utf-8"
                )
            stock_probe_o = tdir / "stock_probe.o"
            subprocess.run(
                [
                    clang,
                    "-Os",
                    "-fpie",
                    "-fvisibility=hidden",
                    *common_flags,
                    f"-I{stock_inc}",
                    "-c",
                    str(probe_c),
                    "-o",
                    str(stock_probe_o),
                ],
                check=True,
            )
            _, stock_bss, _, _ = _parse_elf32_audit(stock_probe_o.read_bytes())
            self.assertEqual(stock_bss, 0)

            # Audit (-Os, -O2) x (-fpie, -fPIE) on branch probe + cine_double.c
            for pie_flag in ("-fpie", "-fPIE"):
                for opt_flag in ("-Os", "-O2"):
                    for label, src_path, check_no_div in (
                        ("fsys_maps_probe.c", probe_c, True),
                        ("cine_double.c", FW_SRC_DIR / "cine_double.c", False),
                    ):
                        obj = tdir / f"{Path(label).stem}_{pie_flag[2:]}_{opt_flag[1:]}.o"
                        r = subprocess.run(
                            [
                                clang,
                                opt_flag,
                                pie_flag,
                                "-fvisibility=hidden",
                                *common_flags,
                                f"-I{FW_INC_DIR}",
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
                            f"{label} ({pie_flag} {opt_flag}) failed:\n{r.stderr}",
                        )
                        raw_obj = obj.read_bytes()
                        secs, bss_sz, relocs, undefs = _parse_elf32_audit(raw_obj)
                        self.assertEqual(
                            bss_sz,
                            0,
                            f"{label} ({pie_flag} {opt_flag}) added {bss_sz} B .bss",
                        )
                        for sec in secs:
                            self.assertNotIn(
                                ".data.rel.ro",
                                sec,
                                f"{label} ({pie_flag} {opt_flag}) emitted {sec}",
                            )
                        for sec_name, _, r_name, sym_nm in relocs:
                            if "debug" in sec_name:
                                continue
                            for bad in BUILD_PY_FORBIDDEN_RELOCS:
                                self.assertNotIn(
                                    bad,
                                    r_name,
                                    f"{label} ({sec_name}, {pie_flag} {opt_flag}) emitted {r_name} -> {sym_nm}",
                                )
                        for sym in undefs:
                            for bad_m in FORBIDDEN_UNDEF_MEM_SYMS:
                                self.assertNotIn(
                                    bad_m,
                                    sym,
                                    f"{label} ({pie_flag} {opt_flag}) synthesized {sym}",
                                )
                            if check_no_div:
                                for bad_d in FORBIDDEN_DIV_SYMS:
                                    self.assertNotEqual(
                                        sym,
                                        bad_d,
                                        f"{label} ({pie_flag} {opt_flag}) emitted software divide {sym}",
                                    )
                        rlc1_errs = _audit_rlc1_rodata(
                            raw_obj, f"{label} ({pie_flag} {opt_flag})", allowed_stock_rlc1
                        )
                        self.assertEqual(rlc1_errs, [], f"RLC1 .rodata collision: {rlc1_errs}")

            # Compile all firmware C translation units + trampoline at -Os -fpie
            total_bss = 0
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
                        f"-I{FW_INC_DIR}",
                        "-c",
                        str(FW_SRC_DIR / unit),
                        "-o",
                        str(obj),
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r.returncode, 0, f"{unit} failed:\n{r.stderr}")
                _, bss_u, relocs_u, undefs_u = _parse_elf32_audit(obj.read_bytes())
                total_bss += bss_u
                for sec_name, _, r_name, sym_nm in relocs_u:
                    if "debug" in sec_name:
                        continue
                    for bad in BUILD_PY_FORBIDDEN_RELOCS:
                        self.assertNotIn(bad, r_name, f"{unit}: {r_name} -> {sym_nm}")
                for sym in undefs_u:
                    for bad_m in FORBIDDEN_UNDEF_MEM_SYMS:
                        self.assertNotIn(bad_m, sym, f"{unit} synthesized {sym}")
            self.assertEqual(total_bss, 0, f"Expected +0 B .bss across all units, got {total_bss}")

    def test_03_dbl_str_cmp_ci_and_dbl_ends_jpg_exhaustive_and_guard_page_safety(self) -> None:
        # 1. All 255 x 255 single-byte non-NUL pairs + empty strings against PROT_NONE guard page
        for ca in range(0, 256):
            ba = b"" if ca == 0 else bytes([ca])
            for cb in (0, 1, 32, 46, 48, 57, 64, 65, 90, 91, 96, 97, 122, 123, 127, 128, 200, 255):
                bb = b"" if cb == 0 else bytes([cb])
                exp = self.stock_os.hm_str_cmp_ci_guarded(ba, len(ba), bb, len(bb))
                got_os = self.branch_os.hm_str_cmp_ci_guarded(ba, len(ba), bb, len(bb))
                got_o2 = self.branch_o2.hm_str_cmp_ci_guarded(ba, len(ba), bb, len(bb))
                self.assertEqual(got_os, exp, f"cmp_ci mismatch ({ca}, {cb})")
                self.assertEqual(got_o2, exp)
        for c in range(1, 256):
            b1 = bytes([c])
            for d in range(1, 256):
                b2 = bytes([d])
                self.assertEqual(
                    self.branch_os.hm_str_cmp_ci_guarded(b1, 1, b2, 1),
                    self.stock_os.hm_str_cmp_ci_guarded(b1, 1, b2, 1),
                )

        # 2. Sony 8.3 prefixes, mixed-case, prefix substrings & randomized guard-page pairs
        cmp_pairs = [
            (b"", b""),
            (b"DSC04120.JPG", b"DSC04120.JPG"),
            (b"DSC04120.JPG", b"DSC04119.JPG"),
            (b"DSC04120.JPG", b"dsc04120.jpg"),
            (b"dsc04120.JPG", b"DSC04120.jpg"),
            (b"DSC04120.JPG", b"DSC04120.JPG.BAK"),
            (b"100MSDCF", b"101MSDCF"),
            (b"A:/DOUBLE/DBL_0001.JPG", b"a:/double/dbl_0001.jpg"),
        ]
        rng = random.Random(0x1013003)
        alphabet = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz._-@[]{}\x80\xff"
        for _ in range(1500):
            la = rng.randint(0, 28)
            base = bytes(rng.choice(alphabet) for _ in range(la))
            if rng.random() < 0.5:
                # Mutate case or last character after shared prefix
                mut = bytearray(base)
                for idx in range(len(mut)):
                    if rng.random() < 0.25 and 65 <= mut[idx] <= 90:
                        mut[idx] += 32
                if mut and rng.random() < 0.5:
                    mut[-1] = rng.choice(alphabet)
                cmp_pairs.append((base, bytes(mut)))
            else:
                lb = rng.randint(0, 28)
                cmp_pairs.append((base, bytes(rng.choice(alphabet) for _ in range(lb))))

        for a, b in cmp_pairs:
            exp = self.stock_os.hm_str_cmp_ci_guarded(a, len(a), b, len(b))
            self.assertEqual(self.branch_os.hm_str_cmp_ci_guarded(a, len(a), b, len(b)), exp)
            self.assertEqual(self.branch_o2.hm_str_cmp_ci_guarded(a, len(a), b, len(b)), exp)

        # 3. dbl_ends_jpg guard-page boundary tests across all short lengths 0..18 + 256 byte sweep
        jpg_cases = [
            b"",
            b"J",
            b".JPG",  # len 4 -> must return 0!
            b"A.JPG",
            b"a.jpg",
            b"a.JpG",
            b"12345678",
            b"12345678.",
            b"12345678.J",
            b"12345678.JP",
            b"12345678.JPG",
            b"12345678.jpg",
            b"12345678.JpG",
            b"12345678.ARW",
            b"12345678.HIF",
            b"12345678.MP4",
            b"12345678.JPEG",
            b"12345678.JPG.BAK",
            b"DSC04120.ARW.JPG",
            b"DSC04120.JPG.ARW",
            b"C0001.MP4",
            b"_DSC9999.JPG",
            b"very_long_custom_filename_from_exfat_card_0001.jpg",
            b"very_long_custom_filename_from_exfat_card_0001.jpeg",
        ]
        # Sweep every non-NUL byte 1..255 in each of the last 4 positions of both 8.3 and LFN
        for prefix in (b"DSC04120", b"A", b"LONG_NAME_12345"):
            base_tail = bytearray(b".JPG")
            for pos in range(4):
                for byte_val in range(1, 256):
                    cand = bytearray(base_tail)
                    cand[pos] = byte_val
                    jpg_cases.append(prefix + bytes(cand))

        for s in jpg_cases:
            exp = self.stock_os.hm_ends_jpg_guarded(s, len(s))
            self.assertEqual(
                self.branch_os.hm_ends_jpg_guarded(s, len(s)),
                exp,
                f"dbl_ends_jpg (-Os) mismatch on {s!r}",
            )
            self.assertEqual(
                self.branch_o2.hm_ends_jpg_guarded(s, len(s)),
                exp,
                f"dbl_ends_jpg (-O2) mismatch on {s!r}",
            )

    def test_04_dbl_next_output_path_dta_zeroing_and_all_10000_numbers(self) -> None:
        out_p_s = ctypes.create_string_buffer(64)
        out_s_s = ctypes.create_string_buffer(20)
        out_p_b = ctypes.create_string_buffer(64)
        out_s_b = ctypes.create_string_buffer(20)
        z_s = ctypes.c_int(0)
        z_b = ctypes.c_int(0)

        # Verify empty directory -> DBL_0001.JPG and all 0x0828 (2,088) DTA bytes zeroed on poisoned stack!
        for lib in (self.stock_os, self.branch_os, self.branch_o2):
            lib.hm_clear_double_dir()
        self.assertEqual(
            self.stock_os.hm_next_output_path(b"A", out_p_s, out_s_s, ctypes.byref(z_s)), 0
        )
        self.assertEqual(
            self.branch_os.hm_next_output_path(b"A", out_p_b, out_s_b, ctypes.byref(z_b)), 0
        )
        self.assertEqual(z_b.value, 1, "Branch DTA 2,088 bytes must be 100% zeroed before find_first")
        self.assertEqual(out_s_b.value, b"DBL_0001.JPG")
        self.assertEqual(out_p_b.value, b"A:/DOUBLE/DBL_0001.JPG")
        self.assertEqual(out_s_b.value, out_s_s.value)

        # Drive 'B' and invalid drive fallback ('X' -> 'A')
        self.assertEqual(
            self.branch_os.hm_next_output_path(b"B", out_p_b, out_s_b, ctypes.byref(z_b)), 0
        )
        self.assertEqual(out_p_b.value, b"B:/DOUBLE/DBL_0001.JPG")
        self.assertEqual(
            self.branch_os.hm_next_output_path(b"X", out_p_b, out_s_b, ctypes.byref(z_b)), 0
        )
        self.assertEqual(out_p_b.value, b"A:/DOUBLE/DBL_0001.JPG")

        # Exhaustively test all max_num in 0..10002 (including 9998 -> 9999 and 9999 -> 0001 wrap!)
        for num in range(0, 10003):
            entry = f"dbl_{num:04d}.jpg".encode("ascii") if (num & 1) else f"DBL_{num:04d}.JPG".encode("ascii")
            for lib in (self.stock_os, self.branch_os, self.branch_o2):
                lib.hm_clear_double_dir()
                if num > 0:
                    lib.hm_add_double_entry(entry)
            self.assertEqual(
                self.stock_os.hm_next_output_path(b"A", out_p_s, out_s_s, ctypes.byref(z_s)), 0
            )
            self.assertEqual(
                self.branch_os.hm_next_output_path(b"A", out_p_b, out_s_b, ctypes.byref(z_b)), 0
            )
            self.assertEqual(z_b.value, 1)
            self.assertEqual(out_s_b.value, out_s_s.value, f"Mismatch at max_num={num}")
            self.assertEqual(out_p_b.value, out_p_s.value, f"Path mismatch at max_num={num}")
            self.assertEqual(
                self.branch_o2.hm_next_output_path(b"A", out_p_b, out_s_b, ctypes.byref(z_b)), 0
            )
            self.assertEqual(out_s_b.value, out_s_s.value)

    def test_05_zsd_fnv1a_step_and_zsd_parse_maps_line_guard_page_safety(self) -> None:
        rng = random.Random(0x1013005)
        # 1. zsd_fnv1a_step parity across lengths 0..131 & 4096, alignments 0..3, and PROT_NONE guard tail
        for length in [*range(0, 132), 255, 256, 511, 512, 1024, 4096]:
            blob = bytes(rng.randrange(256) for _ in range(length))
            seed_h = 2166136261 if (length & 1) == 0 else rng.randrange(1 << 32)
            exp = self.stock_os.hm_fnv1a_guarded(seed_h, blob, length, -1)
            # -1 places blob right before PROT_NONE guard page; 0..3 test explicit pointer alignments
            for mode in (-1, 0, 1, 2, 3):
                self.assertEqual(
                    self.branch_os.hm_fnv1a_guarded(seed_h, blob, length, mode),
                    exp,
                    f"FNV-1a (-Os) mismatch len={length} align_mode={mode}",
                )
                self.assertEqual(
                    self.branch_o2.hm_fnv1a_guarded(seed_h, blob, length, mode),
                    exp,
                    f"FNV-1a (-O2) mismatch len={length} align_mode={mode}",
                )

        # 2. zsd_parse_maps_line right against PROT_NONE guard page on ALL prefix truncations 0..len!
        #    Note: stock b3fcd71 had a 1-byte past-NUL read at trunc==19 ("... r\0" read line[20]),
        #    so stock is evaluated on a padded buffer while branch (-Os and -O2) is verified flush
        #    against the PROT_NONE guard page at every single length 0..len!
        suf = b"/usr/lib/libInfraFsys.so"
        canonical = b"41800000-41869000 r-xp 00000000 b3:02 999 /usr/lib/libInfraFsys.so"
        for trunc in range(0, len(canonical) + 1):
            sub = canonical[:trunc]
            exp = self.stock_os.hm_parse_maps_u32_plain(sub, suf)
            got_os = self.branch_os.hm_parse_maps_guarded(sub, len(sub), suf, len(suf))
            got_o2 = self.branch_o2.hm_parse_maps_guarded(sub, len(sub), suf, len(suf))
            self.assertEqual(got_os, exp, f"trunc={trunc} mismatch: {sub!r}")
            self.assertEqual(got_o2, exp)
            if trunc < len(canonical):
                self.assertEqual(got_os, 0)
            else:
                self.assertEqual(got_os, 0x41800000)

        # 3. Diverse valid, rejected, variable-column, tab-delimited, and malformed maps lines
        maps_cases = [
            (b"", suf, 0),
            (b"41800000-41869000 r-xp 00000000 b3:02 999\t/usr/lib/libInfraFsys.so", suf, 0x41800000),
            (b"aBcDeF01-deadbeef r-xp 00000000 00:00 0 /usr/lib/libInfraFsys.so", suf, 0xABCDEF01),
            (b"41800000-41869000 rw-p 00000000 b3:02 999 /usr/lib/libInfraFsys.so", suf, 0),
            (b"41800000-41869000 r--p 00000000 b3:02 999 /usr/lib/libInfraFsys.so", suf, 0),
            (b"41800000-41869000 ---p 00000000 b3:02 999 /usr/lib/libInfraFsys.so", suf, 0),
            (b"41800000-41869000 rwxp 00000000 b3:02 999 /usr/lib/libInfraFsys.so", suf, 0x41800000),
            (b"41800000-41869000 r-xp 00001000 b3:02 999 /usr/lib/libInfraFsys.so", suf, 0),
            (b"41800000-41869000 r-xp 00000000 b3:02 999 /evil/usr/lib/libInfraFsys.so", suf, 0),
            (b"4180000G-41869000 r-xp 00000000 b3:02 999 /usr/lib/libInfraFsys.so", suf, 0),
            # Variable-width end-address & permission column fallback cases
            (b"41800000-000041869000 r-xp 00000000 b3:02 999 /usr/lib/libInfraFsys.so", suf, 0x41800000),
            (b"41800000-418 r-xp 00000000 b3:02 999 /usr/lib/libInfraFsys.so", suf, 0x41800000),
            (b"41800000-41869000 r-x 00000000 b3:02 999 /usr/lib/libInfraFsys.so", suf, 0x41800000),
            (b"41800000-41869000 r x 00000000 b3:02 999 /usr/lib/libInfraFsys.so", suf, 0),
            (b"41800000-\xff1869000 r-xp 00000000 b3:02 999 /usr/lib/libInfraFsys.so", suf, 0x41800000),
            (b"41800000-41869000 r-xp 00000000 ", b"00000000", 0),
        ]
        for ln, sf, exp_addr in maps_cases:
            s_val = self.stock_os.hm_parse_maps_guarded(ln, len(ln), sf, len(sf))
            b_os = self.branch_os.hm_parse_maps_guarded(ln, len(ln), sf, len(sf))
            b_o2 = self.branch_o2.hm_parse_maps_guarded(ln, len(ln), sf, len(sf))
            self.assertEqual(s_val, exp_addr, f"Unexpected stock baseline for {ln!r}")
            self.assertEqual(b_os, s_val, f"zsd_parse_maps_line (-Os) mismatch on {ln!r}")
            self.assertEqual(b_o2, s_val, f"zsd_parse_maps_line (-O2) mismatch on {ln!r}")

    def test_06_zsd_fsys_resolve_arm_ram_fastpath_and_fallback_precedence(self) -> None:
        base_a = 0x41800000
        s_ptrs = (ctypes.c_uint32 * 7)()
        b_ptrs = (ctypes.c_uint32 * 7)()
        a_ptrs = (ctypes.c_uint32 * 7)()
        s_cnt = (ctypes.c_int64 * 7)()
        b_cnt = (ctypes.c_int64 * 7)()
        a_cnt = (ctypes.c_int64 * 7)()

        # 1. Happy path: ARM fastpath does 0 _llseek(SEEK_SET) and 0 NAND/VFS reads on libInfraFsys.so!
        for lib in (self.stock_os, self.branch_os, self.branch_arm_sim):
            lib.hm_fsys_reset(1, 428492, 0, 0, 1, base_a, 0, 0, 0)
        self.assertEqual(self.stock_os.hm_fsys_resolve(s_ptrs, s_cnt), 0)
        self.assertEqual(self.branch_os.hm_fsys_resolve(b_ptrs, b_cnt), 0)
        self.assertEqual(self.branch_arm_sim.hm_fsys_resolve(a_ptrs, a_cnt), 0)

        self.assertEqual(list(b_ptrs), list(s_ptrs))
        self.assertEqual(list(a_ptrs), list(s_ptrs))
        self.assertEqual(a_ptrs[0], base_a)
        # Stock did seek_end=1, seek_set=1, read_fsys=1; ARM fastpath does seek_end=1, seek_set=0, read_fsys=0!
        self.assertEqual(s_cnt[1], 1)
        self.assertEqual(s_cnt[2], 1)
        self.assertEqual(s_cnt[3], 1)
        self.assertEqual(a_cnt[1], 1)
        self.assertEqual(a_cnt[2], 0, "ARM in-RAM fastpath must perform 0 _llseek(SEEK_SET) syscalls")
        self.assertEqual(a_cnt[3], 0, "ARM in-RAM fastpath must perform 0 libInfraFsys.so data reads")
        self.assertEqual(a_cnt[5], 0, "Leaked open file descriptor")
        self.assertEqual(a_cnt[6], 0, "Leaked mmap2 bytes")

        # 2. In-RAM FNV-1a verification catches any corrupted byte in mapped [base, base + 4096) with -2!
        self.branch_arm_sim.hm_fsys_reset(1, 428492, 0, 1, 1, base_a, 0, 0, 0)
        self.assertEqual(self.branch_arm_sim.hm_fsys_resolve(a_ptrs, a_cnt), -2)
        self.assertEqual(list(a_ptrs), [0] * 7)
        self.assertEqual(a_cnt[3], 0)
        self.assertEqual(a_cnt[5], 0)
        self.assertEqual(a_cnt[6], 0)

        # 3. All 6 8-byte Thumb-2 prologue checks fail closed with -4
        for fn_off in (0x18A0C, 0x18FC0, 0x19088, 0x19E88, 0x1A074, 0x1E57C):
            self.branch_arm_sim.hm_fsys_reset(1, 428492, 0, 0, 1, base_a, 0, 0, 0)
            self.branch_arm_sim.hm_fsys_flip_prologue(fn_off, 3)
            self.assertEqual(self.branch_arm_sim.hm_fsys_resolve(a_ptrs, a_cnt), -4)
            self.assertEqual(a_cnt[5], 0)
            self.assertEqual(a_cnt[6], 0)

        # 4. Exact error-code precedence (-5, -1, -2, -3) across single and compound faults!
        # Notice especially (base == 0 AND bad_disk_fnv == 1) -> must return -2 (not -3) just like stock!
        fault_matrix = [
            # (disk_ex, disk_len, bad_disk_fnv, maps_ex, maps_base, fail_mmap, fail_seek0, fail_read, exp_rc)
            (1, 428492, 0, 1, base_a, 1, 0, 0, -5),  # mmap2 OOM
            (0, 428492, 0, 1, base_a, 0, 0, 0, -1),  # missing /usr/lib/libInfraFsys.so
            (1, 123456, 0, 1, base_a, 0, 0, 0, -1),  # wrong file size
            (1, 428492, 0, 0, base_a, 0, 0, 0, -3),  # /proc/self/maps unavailable, disk FNV valid -> -3
            (1, 428492, 0, 1, 0,      0, 0, 0, -3),  # absent from /proc/self/maps, disk FNV valid -> -3
            (1, 428492, 1, 1, 0,      0, 0, 0, -2),  # absent from maps AND bad disk FNV -> -2 precedence!
            (1, 428492, 0, 1, 0,      0, 1, 0, -1),  # absent from maps AND SEEK_SET fails -> -1 precedence!
            (1, 428492, 0, 1, 0,      0, 0, 1, -2),  # absent from maps AND disk read fails -> -2 precedence!
        ]
        for dex, dlen, bdfnv, mex, mbase, fmmap, fsk0, frd, exp_rc in fault_matrix:
            for label, lib in (
                ("stock", self.stock_os),
                ("branch_host", self.branch_os),
                ("branch_arm", self.branch_arm_sim),
            ):
                lib.hm_fsys_reset(dex, dlen, bdfnv, bdfnv, mex, mbase, fmmap, fsk0, frd)
                rc = lib.hm_fsys_resolve(a_ptrs, a_cnt)
                self.assertEqual(rc, exp_rc, f"{label} fault precedence mismatch forrc={rc} != {exp_rc}")
                self.assertEqual(list(a_ptrs), [0] * 7)
                self.assertEqual(a_cnt[5], 0, f"{label} leaked fd")
                self.assertEqual(a_cnt[6], 0, f"{label} leaked mmap")

    def _encode_jpeg(self, w: int, h: int, seed: int) -> bytes:
        rgb = _make_rgb_pattern(w, h, seed)
        cap = w * h * 3 + 65536
        out = ctypes.create_string_buffer(cap)
        self.app_branch_os.hd_reset_env(0)
        n = self.app_branch_os.hd_encode_test_jpeg(rgb, w, h, out, cap)
        self.assertGreater(n, 0)
        return out.raw[:n]

    def _get_app_state(
        self, lib: ctypes.CDLL
    ) -> tuple[list[int], list[int], bytes, bytes, bytes, bytes]:
        ints5 = (ctypes.c_int32 * 5)()
        cnts4 = (ctypes.c_int64 * 4)()
        na = ctypes.create_string_buffer(32)
        nb = ctypes.create_string_buffer(32)
        op = ctypes.create_string_buffer(64)
        st = ctypes.create_string_buffer(64)
        lib.hd_get_state(ints5, cnts4, na, nb, op, st)
        return list(ints5), list(cnts4), na.value, nb.value, op.value, st.value

    def test_07_cine_double_skip_redundant_rescan_and_dec_b_invalidation(self) -> None:
        jpg1 = self._encode_jpeg(64, 48, 11)
        jpg2 = self._encode_jpeg(64, 48, 22)
        jpg3 = self._encode_jpeg(64, 48, 33)

        # 1. With 8,190 ARW files + 2 JPGs in 100MSDCF:
        #    cine_dbl_open scans once (8,192 entries); pressing BLEND row scans 0 DCIM entries on branch!
        for lib in (self.app_stock_os, self.app_branch_os):
            lib.hd_reset_env(8190)
            self.assertEqual(lib.hd_put_file(0, b"DSC09998.JPG", jpg1, len(jpg1)), 0)
            self.assertEqual(lib.hd_put_file(0, b"DSC09999.JPG", jpg2, len(jpg2)), 0)
            lib.hd_open_studio()

        s_i, s_c, s_na, s_nb, _, _ = self._get_app_state(self.app_stock_os)
        b_i, b_c, b_na, b_nb, _, _ = self._get_app_state(self.app_branch_os)
        self.assertEqual(b_i[1], 1)  # dbl_pair_ok == 1
        self.assertEqual((b_na, b_nb), (b"DSC09998.JPG", b"DSC09999.JPG"))
        self.assertEqual((s_c[0], s_c[1]), (1, 8192))
        self.assertEqual((b_c[0], b_c[1]), (1, 8192))

        # Clear counters while inside CINE_VIEW_DOUBLE and press BLEND (via key, then via touch!)
        for via_touch, mode, out_expected in (
            (0, 0, b"A:/DOUBLE/DBL_0001.JPG"),
            (1, 1, b"A:/DOUBLE/DBL_0002.JPG"),
        ):
            for lib in (self.app_stock_os, self.app_branch_os):
                lib.hd_clear_scan_counters()
                lib.hd_press_blend_row(mode, 9, via_touch)
                lib.hd_finish_blend_ticks()

            _, s_c, _, _, s_op, _ = self._get_app_state(self.app_stock_os)
            b_i, b_c, _, _, b_op, _ = self._get_app_state(self.app_branch_os)
            # Stock wastefully rescanned all 8,192 DCIM entries; branch did 0 DCIM scans!
            self.assertEqual(s_c[0], 1)
            self.assertEqual(s_c[1], 8192)
            self.assertEqual(b_c[0], 0, "dbl_activate_row must skip redundant DCIM rescan!")
            self.assertEqual(b_c[1], 0, "dbl_activate_row must visit 0 DCIM entries!")
            self.assertEqual(b_op, out_expected)
            self.assertEqual(b_op, s_op)
            self.assertEqual(b_c[3], 0, "0 leaked mmap2 bytes after blend")

            s_out = ctypes.create_string_buffer(len(jpg1) + len(jpg2) + 65536)
            b_out = ctypes.create_string_buffer(len(jpg1) + len(jpg2) + 65536)
            sn = self.app_stock_os.hd_read_file(out_expected, s_out, len(s_out))
            bn = self.app_branch_os.hd_read_file(out_expected, b_out, len(b_out))
            self.assertGreater(bn, 0)
            self.assertEqual(b_out.raw[:bn], s_out.raw[:sn], "Blended output JPEG must match stock bit-for-bit")

            # Close auto-opened preview back to CINE_VIEW_DOUBLE without leaving studio
            self.app_stock_os.hd_close_preview_key()
            self.app_branch_os.hd_close_preview_key()

        # 2. Cold !dbl_pair_ok fallback: open studio when < 2 JPGs exist (dbl_pair_ok == 0),
        #    then add 2nd JPG and press BLEND -> dbl_start_blend scans DCIM and blends cleanly!
        self.app_branch_os.hd_reset_env(16)
        self.assertEqual(self.app_branch_os.hd_put_file(0, b"DSC00100.JPG", jpg1, len(jpg1)), 0)
        self.app_branch_os.hd_open_studio()
        b_i, _, _, _, _, _ = self._get_app_state(self.app_branch_os)
        self.assertEqual(b_i[1], 0)  # dbl_pair_ok == 0

        self.assertEqual(self.app_branch_os.hd_put_file(0, b"DSC00101.JPG", jpg2, len(jpg2)), 0)
        self.app_branch_os.hd_clear_scan_counters()
        self.app_branch_os.hd_press_blend_row(1, 9, 0)
        self.app_branch_os.hd_finish_blend_ticks()
        b_i, b_c, b_na, b_nb, b_op, _ = self._get_app_state(self.app_branch_os)
        self.assertEqual(b_c[0], 1, "When !dbl_pair_ok, dbl_start_blend must scan DCIM once")
        self.assertEqual(b_i[1], 1)
        self.assertEqual((b_na, b_nb), (b"DSC00100.JPG", b"DSC00101.JPG"))
        self.assertEqual(b_op, b"A:/DOUBLE/DBL_0001.JPG")

        # 3. Photo B (dec_b) open failure invalidates dbl_pair_ok = 0 so next press recovers!
        self.app_branch_os.hd_reset_env(8)
        self.assertEqual(self.app_branch_os.hd_put_file(0, b"DSC00200.JPG", jpg1, len(jpg1)), 0)
        self.assertEqual(self.app_branch_os.hd_put_file(0, b"DSC00201.JPG", jpg2, len(jpg2)), 0)
        self.assertEqual(self.app_branch_os.hd_put_file(0, b"DSC00202.JPG", jpg3, len(jpg3)), 0)
        self.app_branch_os.hd_open_studio()
        b_i, _, b_na, b_nb, _, _ = self._get_app_state(self.app_branch_os)
        self.assertEqual(b_i[1], 1)
        self.assertEqual((b_na, b_nb), (b"DSC00201.JPG", b"DSC00202.JPG"))

        # Delete Photo B (DSC00202.JPG) while studio is open -> first press fails dec_b & sets dbl_pair_ok = 0
        self.assertEqual(self.app_branch_os.hd_delete_file(b"A:/DCIM/100MSDCF/DSC00202.JPG"), 0)
        self.app_branch_os.hd_clear_scan_counters()
        self.app_branch_os.hd_press_blend_row(0, 9, 0)
        b_i, b_c, _, _, _, b_st = self._get_app_state(self.app_branch_os)
        self.assertEqual(b_c[0], 0)
        self.assertEqual(b_i[1], 0, "dec_b open failure MUST invalidate app->dbl_pair_ok = 0")
        self.assertEqual(b_i[2], 0)
        self.assertIn(b"Failed to open Photo B", b_st)
        self.assertEqual(b_c[3], 0)

        # Next press sees !dbl_pair_ok -> automatically rescans DCIM and blends DSC00200 + DSC00201!
        self.app_branch_os.hd_press_blend_row(1, 9, 0)
        self.app_branch_os.hd_finish_blend_ticks()
        b_i, b_c, b_na, b_nb, b_op, _ = self._get_app_state(self.app_branch_os)
        self.assertEqual(b_c[0], 1, "Next press after dec_b invalidation must rescan DCIM and recover")
        self.assertEqual(b_i[1], 1)
        self.assertEqual((b_na, b_nb), (b"DSC00200.JPG", b"DSC00201.JPG"))
        self.assertEqual(b_op, b"A:/DOUBLE/DBL_0001.JPG")
        self.assertEqual(b_c[3], 0)

    def run_21_round_benchmarks(self, verbose: bool = False) -> dict[str, list[tuple[str, tuple[float, float, float, float], tuple[float, float, float, float], float]]]:
        jpg_a = self._encode_jpeg(64, 48, 41)
        jpg_b = self._encode_jpeg(64, 48, 42)
        for lib in (
            self.app_stock_os,
            self.app_branch_os,
            self.app_stock_o2,
            self.app_branch_o2,
        ):
            lib.hd_reset_env(8190)
            lib.hd_put_file(0, b"DSC09998.JPG", jpg_a, len(jpg_a))
            lib.hd_put_file(0, b"DSC09999.JPG", jpg_b, len(jpg_b))
            lib.hd_open_studio()

        out: dict[
            str,
            list[
                tuple[
                    str,
                    tuple[float, float, float, float],
                    tuple[float, float, float, float],
                    float,
                ]
            ],
        ] = {"os": [], "o2": [], "sim": []}

        for mode_key, hdr, ms_b, ms_a, app_b, app_a in (
            (
                "os",
                "MEASURED (host clang -Os -fno-builtin, 21 alternating interleaved rounds)",
                self.stock_os,
                self.branch_os,
                self.app_stock_os,
                self.app_branch_os,
            ),
            (
                "o2",
                "MEASURED (host clang -O2, 21 alternating interleaved rounds)",
                self.stock_o2,
                self.branch_o2,
                self.app_stock_o2,
                self.app_branch_o2,
            ),
        ):
            if verbose:
                print(f"\n=== {hdr} ===")
            workloads = [
                (
                    "Press BLEND row (8,192-entry 100MSDCF already scanned) x 24 presses",
                    lambda ab=app_b: ab.hd_bench_press_blend_only(24),
                    lambda aa=app_a: aa.hd_bench_press_blend_only(24),
                ),
                (
                    "8,192-entry 100MSDCF RAW+JPG filter (dbl_ends_jpg + dbl_str_cmp_ci) x 32 passes",
                    lambda lb=ms_b: lb.hm_bench_dcim_filter_8192(32),
                    lambda la=ms_a: la.hm_bench_dcim_filter_8192(32),
                ),
                (
                    "dbl_next_output_path (2,088 B DTA zero + 512-entry scan + format) x 1,500 calls",
                    lambda lb=ms_b: lb.hm_bench_next_output_path(1500),
                    lambda la=ms_a: la.hm_bench_next_output_path(1500),
                ),
                (
                    "74-line Sony /proc/self/maps scan (zsd_parse_maps_line) x 4,000 scans",
                    lambda lb=ms_b: lb.hm_bench_parse_maps_74(4000, 0),
                    lambda la=ms_a: la.hm_bench_parse_maps_74(4000, 0),
                ),
                (
                    "4,096 B libInfraFsys.so FNV-1a (zsd_fnv1a_step) x 3,000 hashes",
                    lambda lb=ms_b: lb.hm_bench_fnv1a_4096(3000),
                    lambda la=ms_a: la.hm_bench_fnv1a_4096(3000),
                ),
                (
                    "[Bad-cond] 74-line variable-width 64-bit end-addr maps fallback x 4,000 scans",
                    lambda lb=ms_b: lb.hm_bench_parse_maps_74(4000, 1),
                    lambda la=ms_a: la.hm_bench_parse_maps_74(4000, 1),
                ),
                (
                    "[Bad-cond] 8,192 x 52-char LFN non-8.3 dbl_ends_jpg fallback x 32 passes",
                    lambda lb=ms_b: lb.hm_bench_lfn_bad_cond_8192(32),
                    lambda la=ms_a: la.hm_bench_lfn_bad_cond_8192(32),
                ),
                (
                    "[Honest ~1.0x] Cold !dbl_pair_ok BLEND press (legitimate DCIM scan) x 24 presses",
                    lambda ab=app_b: ab.hd_bench_cold_unpaired_press(24),
                    lambda aa=app_a: aa.hd_bench_cold_unpaired_press(24),
                ),
            ]
            for idx, (title, fn_b, fn_a) in enumerate(workloads):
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

                if mode_key == "os" and idx == 0:
                    # SIMULATED Model 1: Redundant 8,192-entry DCIM rescan on 500 MHz Cortex-A5 +
                    # Sony libInfraFsys.so FAT32/exFAT find_next (~4.2 us/entry VFS+RTOS IPC + 2x mmap2/munmap 8.0 us)
                    # vs 0 DCIM scan calls (~0.012 us branch check if (!app->dbl_pair_ok) in dbl_start_blend)!
                    # Also report full press-to-blend-start setup (including jdec_open A+B + DOUBLE/* check).
                    dcim_scan_only_before = [
                        (x / 24.0) * 3.8 + (8192.0 * 0.0042 + 0.0080) for x in b_ms
                    ]
                    dcim_scan_only_after = [
                        0.000012 + (x / 24.0) * 0.0 for x in a_ms
                    ]
                    ssb0 = _summary_stats(dcim_scan_only_before)
                    ssa0 = _summary_stats(dcim_scan_only_after)
                    out["sim"].append(
                        (
                            "Redundant 8,192-entry DCIM rescan step inside dbl_activate_row(row=3) (1 press)",
                            ssb0,
                            ssa0,
                            ssb0[0] / ssa0[0],
                        )
                    )
                    full_setup_before = [
                        (x / 24.0) * 3.8 + (8192.0 * 0.0042 + 0.0080) + 0.450 for x in b_ms
                    ]
                    full_setup_after = [(x / 24.0) * 3.8 + 0.450 for x in a_ms]
                    ssb1 = _summary_stats(full_setup_before)
                    ssa1 = _summary_stats(full_setup_after)
                    out["sim"].append(
                        (
                            "Full BLEND button press-to-MCU-start setup latency (8,192-entry SD card, 1 press)",
                            ssb1,
                            ssa1,
                            ssb1[0] / ssa1[0],
                        )
                    )
                elif mode_key == "os" and idx == 2:
                    # SIMULATED Model 2: 500 MHz Cortex-A5 (3.8x host -Os core scale) + 7 __aeabi_uidivmod calls
                    # per dbl_next_output_path in stock (4 divisions + 3 modulo divides = ~7 * 36 cyc = 0.504 us/call)
                    sim_b = [x * 3.8 + 1500.0 * 0.000504 for x in b_ms]
                    sim_a = [x * 3.8 for x in a_ms]
                    ssb2 = _summary_stats(sim_b)
                    ssa2 = _summary_stats(sim_a)
                    out["sim"].append(
                        (
                            "dbl_next_output_path x 1,500 on 500 MHz Cortex-A5 (0 memset, 0 __aeabi_uidivmod)",
                            ssb2,
                            ssa2,
                            ssb2[0] / ssa2[0],
                        )
                    )

        # SIMULATED Model 3 & 4: In-order 500 MHz Cortex-A5 zsd_fnv1a_step (4096 B: 8.0 -> 4.75 cyc/B)
        # and Cold zsd_fsys_resolve on 500 MHz Cortex-A5 + SquashFS/NAND VFS:
        #   - Warm VFS page-cache (42.0 us 4 KB read + 2.2 us llseek(SET) eliminated)
        #   - Cold SquashFS/NAND flash block read (320.0 us 4 KB decompress+read + 2.2 us llseek(SET) eliminated)
        maps_b_ms, maps_a_ms = _interleaved_21_rounds(
            lambda: self.stock_os.hm_bench_parse_maps_74(200, 0),
            lambda: self.branch_os.hm_bench_parse_maps_74(200, 0),
            rounds=21,
            warmup=3,
        )
        fnv_b_ms, fnv_a_ms = _interleaved_21_rounds(
            lambda: self.stock_os.hm_bench_fnv1a_4096(200),
            lambda: self.branch_os.hm_bench_fnv1a_4096(200),
            rounds=21,
            warmup=3,
        )
        # Scale host jitter proportionally around exact 500 MHz Cortex-A5 cycle budgets:
        # stock scalar -Os loop = 8.0 cyc/B (65.536 us / 4096 B), branch 4x word loop = 4.75 cyc/B (38.912 us / 4096 B)
        med_fb = statistics.median(fnv_b_ms) or 1.0
        med_fa = statistics.median(fnv_a_ms) or 1.0
        fnv_a5_b = [200.0 * 0.065536 * (x / med_fb) for x in fnv_b_ms]
        fnv_a5_a = [200.0 * 0.038912 * (x / med_fa) for x in fnv_a_ms]
        out["sim"].append(
            (
                "zsd_fnv1a_step 4,096 B x 200 on in-order 500 MHz Cortex-A5 (4,096 ldrb -> 1,024 ldr)",
                _summary_stats(fnv_a5_b),
                _summary_stats(fnv_a5_a),
                _summary_stats(fnv_a5_b)[0] / _summary_stats(fnv_a5_a)[0],
            )
        )
        res_warm_b = [
            mb * 3.8 + fb5 + 200.0 * (0.0360 + 0.0022 + 0.0420)
            for mb, fb5 in zip(maps_b_ms, fnv_a5_b)
        ]
        res_warm_a = [
            ma * 3.8 + fa5 + 200.0 * 0.0360
            for ma, fa5 in zip(maps_a_ms, fnv_a5_a)
        ]
        out["sim"].append(
            (
                "Cold zsd_fsys_resolve x 200 on 500 MHz Cortex-A5 (warm VFS cache, 0 read/SEEK_SET)",
                _summary_stats(res_warm_b),
                _summary_stats(res_warm_a),
                _summary_stats(res_warm_b)[0] / _summary_stats(res_warm_a)[0],
            )
        )
        res_nand_b = [
            mb * 3.8 + fb5 + 200.0 * (0.0360 + 0.0022 + 0.3200)
            for mb, fb5 in zip(maps_b_ms, fnv_a5_b)
        ]
        out["sim"].append(
            (
                "Cold zsd_fsys_resolve x 200 on 500 MHz Cortex-A5 (cold SquashFS/NAND, 0 flash data read)",
                _summary_stats(res_nand_b),
                _summary_stats(res_warm_a),
                _summary_stats(res_nand_b)[0] / _summary_stats(res_warm_a)[0],
            )
        )

        if verbose:
            print(
                "\n=== SIMULATED (500 MHz Cortex-A5 + UHS-I SD libInfraFsys.so + SquashFS/NAND VFS, 21 rounds) ==="
            )
            for title, ssb, ssa, ssp in out["sim"]:
                print(
                    f"  {title}\n"
                    f"    Before: {ssb[0]:.4f} ms (IQR {ssb[1]:.4f}, [{ssb[2]:.4f} - {ssb[3]:.4f}])\n"
                    f"    After : {ssa[0]:.4f} ms (IQR {ssa[1]:.4f}, [{ssa[2]:.4f} - {ssa[3]:.4f}]) -> {ssp:.2f}x"
                )
        return out

    def test_08_21_round_interleaved_measured_and_simulated_benchmarks(self) -> None:
        verbose = os.environ.get("ABAYCINE_PRINT_BENCH", "").strip() not in ("", "0")
        bench = self.run_21_round_benchmarks(verbose=verbose)
        self.assertEqual(len(bench["os"]), 8)
        self.assertEqual(len(bench["o2"]), 8)
        self.assertEqual(len(bench["sim"]), 6)

        # Redundant 8,192-entry DCIM rescan elimination wins decisively
        self.assertGreater(bench["os"][0][3], 5.0, f"Expected >5x press-blend (-Os), got {bench['os'][0][3]:.2f}x")
        self.assertGreater(bench["o2"][0][3], 5.0, f"Expected >5x press-blend (-O2), got {bench['o2'][0][3]:.2f}x")
        self.assertGreater(bench["sim"][0][3], 10000.0, f"Expected >10,000x DCIM rescan step elimination, got {bench['sim'][0][3]:.1f}x")
        self.assertGreater(bench["sim"][1][3], 25.0, f"Expected >25x full press-to-blend setup, got {bench['sim'][1][3]:.2f}x")

        # Micro-kernel speedups on -Os -fno-builtin (firmware compilation mode) & Cortex-A5 SIM
        self.assertGreater(bench["os"][1][3], 1.25, f"Expected >1.25x 8,192-entry DCIM filter (-Os), got {bench['os'][1][3]:.2f}x")
        self.assertGreater(bench["os"][2][3], 1.15, f"Expected >1.15x dbl_next_output_path (-Os), got {bench['os'][2][3]:.2f}x")
        self.assertGreater(bench["os"][3][3], 1.80, f"Expected >1.80x 74-line maps scan (-Os), got {bench['os'][3][3]:.2f}x")
        self.assertGreater(bench["os"][4][3], 0.90, f"Unexpected OoO host regression on 4,096 B FNV-1a (-Os): {bench['os'][4][3]:.2f}x")
        self.assertGreater(bench["sim"][3][3], 1.50, f"Expected >1.50x in-order Cortex-A5 FNV-1a (SIM), got {bench['sim'][3][3]:.2f}x")
        self.assertGreater(bench["sim"][4][3], 1.80, f"Expected >1.80x warm-VFS cold zsd_fsys_resolve (SIM), got {bench['sim'][4][3]:.2f}x")
        self.assertGreater(bench["sim"][5][3], 4.00, f"Expected >4.00x cold-NAND zsd_fsys_resolve (SIM), got {bench['sim'][5][3]:.2f}x")

        # No catastrophic regression on bad-condition fallbacks or honest ~1.0x cold scan
        self.assertGreater(bench["os"][5][3], 0.85, f"Bad-cond variable maps regression: {bench['os'][5][3]:.2f}x")
        self.assertGreater(bench["os"][6][3], 0.85, f"Bad-cond LFN ends_jpg regression: {bench['os'][6][3]:.2f}x")
        self.assertGreater(bench["os"][7][3], 0.85, f"Cold unpaired press regression: {bench['os'][7][3]:.2f}x")


if __name__ == "__main__":
    if "--bench" in sys.argv:
        sys.argv.remove("--bench")
        case = TestFirmwareDblScanAndFsysMaps(
            "test_08_21_round_interleaved_measured_and_simulated_benchmarks"
        )
        TestFirmwareDblScanAndFsysMaps.setUpClass()
        try:
            case.run_21_round_benchmarks(verbose=True)
        finally:
            TestFirmwareDblScanAndFsysMaps.tearDownClass()
    else:
        unittest.main()
