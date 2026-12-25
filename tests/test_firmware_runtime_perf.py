from __future__ import annotations

import ctypes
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
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FW_INC_DIR = REPO_ROOT / "firmware_src" / "include"
FW_SRC_DIR = REPO_ROOT / "firmware_src" / "src"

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

    sc_start = src.find("static inline long cine_sc0(")
    sc_end = src.find("static inline uint32_t cine_now_ms(")
    if sc_start < 0 or sc_end < 0 or sc_end <= sc_start:
        raise RuntimeError("Unexpected syscall layout in a7c_fw203.h")

    host_sc = """
long mock_cine_sc(long nr, long a0, long a1, long a2);
extern volatile uint32_t g_mock_playback_state;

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


def _adapt_zvc_sd_for_host(src: str) -> str:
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
static long zsd_sc5(long n, long a, long b, long c, long d, long e) {
    return mock_zsd_sc(n, a, b, c, d, e);
}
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


def _adapt_dbl_jpeg_for_host(src: str) -> str:
    return src.replace('__attribute__((optimize("O2")))', "")


C_HOST_HARNESS = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

/* Enforce non-inlined external DSO boundary on mock_FN_* and mock_cine_sc,
 * matching real SMOD v2 -> libObj.so / Linux svc #0 call boundaries! */
#pragma clang attribute push(__attribute__((noinline)), apply_to = function)
volatile uint32_t g_mock_playback_state = 0u;
static uint32_t g_mock_now_ms = 1000u;
static uint32_t g_mock_tid = 0x1234u;

/* Forward declarations of all mocked libObj.so symbols */
static uintptr_t g_fake_vtable[44];
static uint64_t  g_fake_ws_sys[8];
static uint64_t  g_fake_infra[8];
static uint64_t  g_fake_layer[8];

struct mock_panel_state {
    float   pos_x, pos_y;
    float   size_w, size_h;
    float   esize_w, esize_h;
    uint8_t fill[4];
    uint8_t ecolor[4];
    uint32_t layer_id;
    uint8_t ctor_ok;
    uint8_t dtor_count;
    uint8_t pad[2];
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
    int32_t layer_active;
    int32_t layer_clear;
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
};

static struct mock_gpu_snapshot g_gpu;
static struct mock_ui_counters g_ui_cnt;

/* Syscall & fsys counters */
static uint64_t g_mmap_calls = 0;
static uint64_t g_munmap_calls = 0;
static int64_t  g_live_mmap_bytes = 0;
static uint64_t g_fsys_resolve_calls = 0;
static int      g_fsys_resolve_rc = 0;
static uint32_t g_fsys_mount_mask = 1u;

/* Mock directory entries for DCIM / DOUBLE */
#define MOCK_MAX_FILES 5200
struct mock_dirent {
    char    name[32];
    uint8_t attr;
    uint8_t use_lfn_ptr;
};
static struct mock_dirent g_dcim_root[8];
static int g_dcim_root_count = 0;
static struct mock_dirent g_dcim_files[MOCK_MAX_FILES];
static int g_dcim_file_count = 0;
static struct mock_dirent g_double_files[64];
static int g_double_file_count = 0;
static int g_find_kind = 0; /* 1=dcim_root, 2=dcim_files, 3=double_files */
static int g_find_idx = 0;

/* LUT & procfs counters */
static int      g_proc_lut_available = 1;
static int      g_proc_lut_fail_next_writes = 0;
static int32_t  g_proc_lut_next_fd = 17;
static int32_t  g_proc_lut_open_fd = -1;
static uint64_t g_proc_lut_open_calls = 0;
static uint64_t g_proc_lut_write_calls = 0;
static uint64_t g_proc_lut_close_calls = 0;
static uint64_t g_zvc_apply_calls = 0;
static uint64_t g_zvc_catalog_calls = 0;
static uint64_t g_zvc_load_calls = 0;
static uint32_t g_last_zvc_apply_word = 0;
static uint32_t g_last_zvc_apply_slot = 0;
static uint8_t  g_last_proc_lut_pkt[2048];

/* Telemetry counters & mock values */
static uint64_t g_maps_open_calls = 0;
static uint64_t g_maps_read_calls = 0;
static uint64_t g_batt_poll_calls = 0;
static int32_t  g_mock_batt_pct = 86;
static uint16_t g_mock_audio_lv[5] = { 4200, 5950, 0, 0, 0 };
static uint16_t g_mock_audio_pk[5] = { 8400, 11900, 0, 0, 0 };
static int32_t  g_mock_iso_raw = 800;
static int32_t  g_mock_iso_auto = 1;
static int32_t  g_mock_wb_mode = 14;
static int32_t  g_mock_wb_kelvin = 5600;
static uint16_t g_mock_fnum100 = 280;
static int      g_maps_include_vu2 = 0;
static int      g_maps_fd_open = 0;
static size_t   g_maps_offset = 0;
static char     g_maps_content[2048];

/* Global BSS backing CINE_APP */
uint8_t __smod_bss[98304] __attribute__((aligned(16)));

static uint64_t g_orig_event_push_calls = 0;
uint32_t cine_orig_event_push(void *mgr, void *ev, int notify) {
    (void)mgr; (void)ev; (void)notify;
    g_orig_event_push_calls++;
    return 1u;
}

/* Include cine_state.h AFTER forward setup? No, mock_FN_* must exist before headers are used in C units.
 * We resolve panel/label index directly from CINE_APP->ui addresses! */
static int panel_idx_of(const void *p);
static int label_idx_of(const void *l);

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
        g_gpu.panels[pidx].pos_x = pos[0];
        g_gpu.panels[pidx].pos_y = pos[1];
        return;
    }
    int lidx = label_idx_of(w);
    if (lidx >= 0) {
        g_ui_cnt.widget_set_pos++;
        g_gpu.labels[lidx].pos_x = pos[0];
        g_gpu.labels[lidx].pos_y = pos[1];
    }
}

void mock_FN_PANEL_SET_SIZE(void *p, float w, float h) {
    int pidx = panel_idx_of(p);
    if (pidx >= 0) {
        g_ui_cnt.panel_set_size++;
        g_gpu.panels[pidx].size_w = w;
        g_gpu.panels[pidx].size_h = h;
    }
}

void mock_FN_PANEL_SET_COLOR(void *p, const unsigned char *c) {
    int pidx = panel_idx_of(p);
    if (pidx >= 0 && c) {
        g_ui_cnt.panel_set_color++;
        memcpy(g_gpu.panels[pidx].fill, c, 4);
    }
}

void mock_FN_PANEL_SET_ESIZE(void *p, float ew, float eh) {
    int pidx = panel_idx_of(p);
    if (pidx >= 0) {
        g_ui_cnt.panel_set_esize++;
        g_gpu.panels[pidx].esize_w = ew;
        g_gpu.panels[pidx].esize_h = eh;
    }
}

void mock_FN_PANEL_SET_ECOLOR(void *p, const unsigned char *c) {
    int pidx = panel_idx_of(p);
    if (pidx >= 0 && c) {
        g_ui_cnt.panel_set_ecolor++;
        memcpy(g_gpu.panels[pidx].ecolor, c, 4);
    }
}

void mock_FN_LABEL_SET_SIZE(void *l, float w, float h) {
    int lidx = label_idx_of(l);
    if (lidx >= 0) {
        g_ui_cnt.label_set_size++;
        g_gpu.labels[lidx].size_w = w;
        g_gpu.labels[lidx].size_h = h;
    }
}

void mock_FN_LABEL_SET_HALIGN(void *l, uint32_t ha) {
    int lidx = label_idx_of(l);
    if (lidx >= 0) {
        g_ui_cnt.label_set_halign++;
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
        g_ui_cnt.widget_set_color++;
        memcpy(g_gpu.labels[lidx].col, c, 4);
    }
}

void mock_FN_WIDGET_SET_SCALE(void *l, const float *sc) {
    int lidx = label_idx_of(l);
    if (lidx >= 0 && sc) {
        g_ui_cnt.widget_set_scale++;
        g_gpu.labels[lidx].scale_x = sc[0];
        g_gpu.labels[lidx].scale_y = sc[1];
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

void mock_FN_LAYER_SET_ACTIVE(void *layer, int v) {
    if (layer == (void *)g_fake_layer) g_gpu.layer_active = v;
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
        g_gpu.layer_created = 1u;
        return (void *)g_fake_layer;
    }
    return (void *)(g_fake_layer + 2);
}
void *mock_FN_WS_GET_LAYER(void *sys, const uint32_t *id) {
    (void)sys; (void)id;
    return g_gpu.layer_created ? (void *)g_fake_layer : NULL;
}
void *mock_FN_WS_DESTROY_LAYER(void *sys, const uint32_t *id) {
    (void)sys;
    if (id && *id == mock_FN_ID_GEN("CINE_A7C_V3_UI")) g_gpu.layer_created = 0u;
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

/* Telemetry & ViewManager mocks */
void mock_FN_DATA_SERVICE_READ(int id, void *buf) {
    if (id == 0 && buf) {
        uint16_t *u = (uint16_t *)buf;
        u[0] = g_mock_fnum100;
        u[5] = 1u;
    }
}
void mock_FN_VM_OPEN_VIEW(int vid, int tid) { (void)vid; (void)tid; }
void mock_FN_VM_OPEN_VIEW_STR(const char *s, int tid) { (void)s; (void)tid; }

static uint8_t g_param_sample[32] __attribute__((aligned(8)));
static uint8_t g_param_cloned[32] __attribute__((aligned(8)));
static uint8_t g_param_out1[32]   __attribute__((aligned(8)));
static uint8_t g_param_out2[32]   __attribute__((aligned(8)));
static void   *g_param_vtable[2];

static void *mock_param_clone(const void *self) {
    memcpy(g_param_cloned, self, sizeof(g_param_cloned));
    return g_param_cloned;
}

void *mock_FN_PLIST_CTOR(void *self, uint32_t reserve) {
    (void)reserve;
    memset(self, 0, 32);
    return self;
}
void mock_FN_PLIST_DTOR(void *self) { (void)self; }
void mock_FN_PLIST_ADD(void *self, uint32_t key, void *param) {
    uint32_t *p = (uint32_t *)self;
    p[4] = key;
    p[5] = param ? (uint32_t)(*(int32_t *)((uint8_t *)param + 16)) : 0u;
}
int mock_FN_VM_GET_INFO(int model_id, int info_id, void *out_list, const void *in_list) {
    uint32_t *o = (uint32_t *)out_list;
    o[0] = 0x504C5354u;
    o[1] = (uint32_t)model_id;
    o[2] = (uint32_t)info_id;
    if (model_id == 7 && info_id == 1 && in_list) {
        g_batt_poll_calls++;
    }
    return 1;
}
int mock_FN_VM_GET_INFO_STR(const char *m, int info_id, void *out_list, const void *in_list) {
    (void)m; (void)info_id; (void)out_list; (void)in_list;
    return 0;
}
void *mock_FN_PLIST_GET(const void *self, uint32_t key, uint32_t type) {
    const uint32_t *o = (const uint32_t *)self;
    if (o[0] != 0x504C5354u) return NULL;
    uint32_t mid = o[1], iid = o[2];
    if (mid == 154 && iid == 2 && key == 0x104u && type == 6u) {
        *(const uint16_t **)(g_param_out1 + 16) = g_mock_audio_lv;
        return g_param_out1;
    }
    if (mid == 154 && iid == 3 && key == 0x105u && type == 6u) {
        *(const uint16_t **)(g_param_out1 + 16) = g_mock_audio_pk;
        return g_param_out1;
    }
    if (mid == 11 && iid == 0x48) {
        if (key == 0x1f4u) { *(int32_t *)(g_param_out1 + 16) = g_mock_iso_raw; return g_param_out1; }
        if (key == 0x428u) { *(int32_t *)(g_param_out2 + 16) = g_mock_iso_auto; return g_param_out2; }
    }
    if (mid == 11 && iid == 0x13) {
        if (key == 0x138u) { *(int32_t *)(g_param_out1 + 16) = g_mock_wb_mode; return g_param_out1; }
        if (key == 0x141u) { *(int32_t *)(g_param_out2 + 16) = g_mock_wb_kelvin; return g_param_out2; }
    }
    if (mid == 7 && iid == 0 && key == 0x100u && type == 1u) {
        g_param_vtable[0] = (void *)&mock_param_clone;
        *(void ***)g_param_sample = g_param_vtable;
        *(int32_t *)(g_param_sample + 16) = 0;
        return g_param_sample;
    }
    if (mid == 7 && iid == 1 && key == 0x10cu && type == 1u) {
        if (g_mock_batt_pct < 0) return NULL;
        *(int32_t *)(g_param_out1 + 16) = g_mock_batt_pct;
        return g_param_out1;
    }
    return NULL;
}
int mock_FN_BKUP_READ(int id, void *out) {
    if (!out) return -1;
    if (id == 0x01071452) { *(uint32_t *)out = 11u; return 0; }
    if (id == 0x010704fd) { *(uint8_t *)out = 1u; return 0; }
    if (id == 0x01071459) { *(uint8_t *)out = 14u; return 0; }
    if (id == 0x01070cd9) { *(uint8_t *)out = 3u; return 0; }
    return -1;
}

/* Unused VDF / CIMG / GRM stubs */
void mock_FN_VDFCH_CTOR(void *s, uint16_t a) { (void)s; (void)a; }
void mock_FN_VDFCH_DTOR(void *s) { (void)s; }
int  mock_FN_VDFCH_SET_PCOLOR(void *s, const void *p) { (void)s; (void)p; return 0; }
void mock_FN_VDF_PCOLOR_CTOR(void *s) { (void)s; }
void mock_FN_CIMG_CTOR(void *s) { (void)s; }
void mock_FN_CIMG_DTOR(void *s) { (void)s; }
void mock_FN_CIMG_SET_SIZE(void *s, float w, float h) { (void)s; (void)w; (void)h; }
void mock_FN_CIMG_INIT_DATA(void *s) { (void)s; }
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

/* Syscall & memory mocks */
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

long mock_zsd_sc(long nr, long a0, long a1, long a2, long a3, long a4) {
    (void)nr; (void)a0; (void)a1; (void)a2; (void)a3; (void)a4;
    return -1;
}

long mock_sc6(long n, long a, long b, long c, long d, long e, long f) {
    (void)a; (void)c; (void)d; (void)e; (void)f;
    if (n == 192 /* MMAP2 */ && e == -1) {
        void *p = mock_zsd_mmap_anon((uint32_t)b);
        return p ? (long)(uintptr_t)p : -12L;
    }
    return -1L;
}

long mock_cine_sc(long nr, long a0, long a1, long a2) {
    if (nr == 263 /* clock_gettime */) {
        struct { long tv_sec; long tv_nsec; } *ts = (void *)(uintptr_t)a1;
        if (ts) {
            ts->tv_sec = (long)(g_mock_now_ms / 1000u);
            ts->tv_nsec = (long)((g_mock_now_ms % 1000u) * 1000000u);
        }
        return 0;
    }
    if (nr == 224 /* gettid */) {
        return (long)g_mock_tid;
    }
    if (nr == 91 /* munmap */) {
        mock_zsd_munmap_anon((void *)(uintptr_t)a0, (uint32_t)a1);
        return 0;
    }
    if (nr == 5 /* open */) {
        const char *path = (const char *)(uintptr_t)a0;
        if (path && strcmp(path, "/proc/cine_lut") == 0) {
            g_proc_lut_open_calls++;
            if (!g_proc_lut_available) return -2;
            int32_t fd = g_proc_lut_next_fd++;
            g_proc_lut_open_fd = fd;
            return fd;
        }
        if (path && strcmp(path, "/proc/self/maps") == 0) {
            g_maps_open_calls++;
            g_maps_fd_open = 1;
            g_maps_offset = 0;
            return 99;
        }
        return -2;
    }
    if (nr == 3 /* read */) {
        if (a0 == 99 && g_maps_fd_open) {
            g_maps_read_calls++;
            size_t total = strlen(g_maps_content);
            if (g_maps_offset >= total) return 0;
            size_t rem = total - g_maps_offset;
            size_t want = (size_t)a2;
            if (rem > want) rem = want;
            memcpy((void *)(uintptr_t)a1, g_maps_content + g_maps_offset, rem);
            g_maps_offset += rem;
            return (long)rem;
        }
        return -9;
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
            g_last_zvc_apply_word = (uint32_t)a1;
            g_last_zvc_apply_slot = (uint32_t)a2;
            return 0;
        }
        if ((int32_t)a0 >= 10 && (int32_t)a0 == g_proc_lut_open_fd) {
            g_proc_lut_write_calls++;
            if (g_proc_lut_fail_next_writes > 0) {
                g_proc_lut_fail_next_writes--;
                return -5;
            }
            if (a2 == 2048 && a1 != 0) {
                memcpy(g_last_proc_lut_pkt, (const void *)(uintptr_t)a1, 2048);
            }
            return a2;
        }
        return -9;
    }
    if (nr == 6 /* close */) {
        if (a0 == 99) {
            g_maps_fd_open = 0;
            return 0;
        }
        if ((int32_t)a0 >= 10) {
            g_proc_lut_close_calls++;
            if ((int32_t)a0 == g_proc_lut_open_fd) g_proc_lut_open_fd = -1;
            return 0;
        }
        return -9;
    }
    return -1;
}

/* Mock libInfraFsys.so callbacks */
static uint32_t mock_fsys_get_mounts(void) { return g_fsys_mount_mask; }
static int mock_fsys_open(const char *p, uint32_t *h, int f) { (void)p; (void)h; (void)f; return -1; }
static int mock_fsys_read(int h, void *b, int32_t l) { (void)h; (void)b; (void)l; return -1; }
static int mock_fsys_close(int h) { (void)h; return 0; }
int mock_fsys_write(int h, const void *b, int32_t l) { (void)h; (void)b; (void)l; return -1; }
int mock_fsys_mkdir(const char *p) { (void)p; return 0; }

static void write_mock_dta(uint8_t *dta, const struct mock_dirent *e) {
    dta[0] = 0u; dta[1] = 0u; dta[2] = 0u; dta[3] = 0u;
    dta[0x26u] = e->attr;
    if (e->use_lfn_ptr) {
        char *lfn = (char *)(dta + 0x100u);
        size_t n = strlen(e->name);
        if (n > 31u) n = 31u;
        memcpy(lfn, e->name, n);
        lfn[n] = '\0';
        uint32_t addr32 = (uint32_t)((uintptr_t)dta + 0x100u);
        dta[0] = (uint8_t)(addr32 & 0xFFu);
        dta[1] = (uint8_t)((addr32 >> 8) & 0xFFu);
        dta[2] = (uint8_t)((addr32 >> 16) & 0xFFu);
        dta[3] = (uint8_t)((addr32 >> 24) & 0xFFu);
        memcpy(dta + 0x4a2u, "SHORT~1.JPG", 12);
    } else {
        size_t n = strlen(e->name);
        if (n > 31u) n = 31u;
        memcpy(dta + 0x4a2u, e->name, n);
        dta[0x4a2u + n] = '\0';
    }
}

static int mock_fsys_step_dta(uint8_t *dta) {
    const struct mock_dirent *arr = NULL;
    int count = 0;
    if (g_find_kind == 1) { arr = g_dcim_root; count = g_dcim_root_count; }
    else if (g_find_kind == 2) { arr = g_dcim_files; count = g_dcim_file_count; }
    else if (g_find_kind == 3) { arr = g_double_files; count = g_double_file_count; }
    if (!arr || g_find_idx >= count) return -1;
    write_mock_dta(dta, &arr[g_find_idx++]);
    return 0;
}

static int mock_fsys_find_first(const char *pattern, uint32_t attr_mask, void *find_info) {
    (void)attr_mask;
    g_find_idx = 0;
    if (strstr(pattern, ":/DCIM/*")) {
        g_find_kind = 1;
    } else if (strstr(pattern, ":/DCIM/")) {
        g_find_kind = 2;
    } else if (strstr(pattern, ":/DOUBLE/*")) {
        g_find_kind = 3;
    } else {
        g_find_kind = 0;
        return -1;
    }
    return mock_fsys_step_dta((uint8_t *)find_info);
}

static int mock_fsys_find_next(void *find_info) {
    return mock_fsys_step_dta((uint8_t *)find_info);
}

#pragma clang attribute pop

/* Now include all firmware sources into one unity TU for fast, clean host testing */
#include "cine_state.h"
#include "ui_cine.c"
#include "cine_telemetry.c"
#include "cine_falsecolor.c"
#include "cine_ogtag.c"
#include "cine_menu.c"
#include "cine_lookpicker.c"
#include "cine_double.c"
#include "main.c"

int mock_zsd_fsys_resolve(struct zvc_fsys_api *api) {
    g_fsys_resolve_calls++;
    /* Simulate real zsd_fsys_resolve 4KB scratch mmap+FNV1a+munmap cost cleanly */
    uint8_t *page = (uint8_t *)mock_zsd_mmap_anon(4096u);
    if (!page) return -5;
    uint32_t h = 2166136261u;
    for (uint32_t i = 0; i < 4096u; i++) {
        h ^= (uint32_t)(i & 0xFFu);
        h *= 16777619u;
    }
    (void)h;
    mock_zsd_munmap_anon(page, 4096u);
    if (g_fsys_resolve_rc != 0) return g_fsys_resolve_rc;
    api->base = 0x40100000u;
    api->get_mounts = mock_fsys_get_mounts;
    api->open = mock_fsys_open;
    api->read = mock_fsys_read;
    api->close = mock_fsys_close;
    api->find_first = mock_fsys_find_first;
    api->find_next = mock_fsys_find_next;
    return 0;
}

static int panel_idx_of(const void *p) {
    const uint8_t *base = &CINE_APP->ui.panels[0][0];
    const uint8_t * end = base + (size_t)UI_MAX_PANELS * (size_t)UI_PANEL_BYTES;
    const uint8_t *ptr  = (const uint8_t *)p;
    if (ptr >= base && ptr < end) {
        size_t off = (size_t)(ptr - base);
        if ((off % UI_PANEL_BYTES) == 0u) return (int)(off / UI_PANEL_BYTES);
    }
    return -1;
}

static int label_idx_of(const void *l) {
    const uint8_t *base = &CINE_APP->ui.labels[0][0];
    const uint8_t *end  = base + (size_t)UI_MAX_LABELS * (size_t)UI_LABEL_BYTES;
    const uint8_t *ptr  = (const uint8_t *)l;
    if (ptr >= base && ptr < end) {
        size_t off = (size_t)(ptr - base);
        if ((off % UI_LABEL_BYTES) == 0u) return (int)(off / UI_LABEL_BYTES);
    }
    return -1;
}

/* ======================== Exported C Test & Benchmark API ======================== */

void harness_full_reset(void) {
    g_mock_playback_state = 0u;
    g_mock_now_ms = 1000u;
    g_mock_tid = 0x1234u;
    memset(&g_gpu, 0, sizeof(g_gpu));
    memset(&g_ui_cnt, 0, sizeof(g_ui_cnt));
    memset(__smod_bss, 0, sizeof(__smod_bss));

    g_mmap_calls = 0;
    g_munmap_calls = 0;
    g_live_mmap_bytes = 0;
    g_fsys_resolve_calls = 0;
    g_fsys_resolve_rc = 0;
    g_fsys_mount_mask = 1u;

    g_dcim_root_count = 0;
    g_dcim_file_count = 0;
    g_double_file_count = 0;

    g_proc_lut_available = 1;
    g_proc_lut_fail_next_writes = 0;
    g_proc_lut_next_fd = 17;
    g_proc_lut_open_fd = -1;
    g_proc_lut_open_calls = 0;
    g_proc_lut_write_calls = 0;
    g_proc_lut_close_calls = 0;
    g_zvc_apply_calls = 0;
    g_zvc_catalog_calls = 0;
    g_zvc_load_calls = 0;
    g_last_zvc_apply_word = 0;
    g_last_zvc_apply_slot = 0;
    memset(g_last_proc_lut_pkt, 0, sizeof(g_last_proc_lut_pkt));

    g_maps_open_calls = 0;
    g_maps_read_calls = 0;
    g_batt_poll_calls = 0;
    g_mock_batt_pct = 86;
    g_mock_audio_lv[0] = 4200;
    g_mock_audio_lv[1] = 5950;
    g_mock_audio_pk[0] = 8400;
    g_mock_audio_pk[1] = 11900;
    g_maps_include_vu2 = 0;
    g_maps_fd_open = 0;
    g_maps_offset = 0;
    strcpy(g_maps_content,
           "05d00000-07200000 r-xp 00000000 b3:02 101 /usr/lib/libObj.so\n"
           "40100000-40168000 r-xp 00000000 b3:02 102 /usr/lib/libInfraFsys.so\n"
           "41000000-41120000 r-xp 00000000 b3:02 103 /usr/lib/libc.so.6\n");
}

int harness_boot(void) {
    harness_full_reset();
    return cine_life(1);
}

int harness_shutdown(void) {
    return cine_life(0);
}

void harness_set_now_ms(uint32_t ms) { g_mock_now_ms = ms; }
void harness_clear_ui_counters(void) { memset(&g_ui_cnt, 0, sizeof(g_ui_cnt)); }

uint64_t harness_total_ui_setter_calls(void) {
    return g_ui_cnt.widget_set_pos +
           g_ui_cnt.panel_set_size +
           g_ui_cnt.panel_set_color +
           g_ui_cnt.panel_set_esize +
           g_ui_cnt.panel_set_ecolor +
           g_ui_cnt.label_set_size +
           g_ui_cnt.label_set_halign +
           g_ui_cnt.widget_set_color +
           g_ui_cnt.widget_set_scale +
           g_ui_cnt.label_set_text;
}

void harness_get_ui_counters(uint64_t out10[10]) {
    out10[0] = g_ui_cnt.widget_set_pos;
    out10[1] = g_ui_cnt.panel_set_size;
    out10[2] = g_ui_cnt.panel_set_color;
    out10[3] = g_ui_cnt.panel_set_esize;
    out10[4] = g_ui_cnt.panel_set_ecolor;
    out10[5] = g_ui_cnt.label_set_size;
    out10[6] = g_ui_cnt.label_set_halign;
    out10[7] = g_ui_cnt.widget_set_color;
    out10[8] = g_ui_cnt.widget_set_scale;
    out10[9] = g_ui_cnt.label_set_text;
}

uint32_t harness_gpu_snapshot_bytes(void) {
    return (uint32_t)sizeof(g_gpu);
}

void harness_copy_gpu_snapshot(void *dst) {
    memcpy(dst, &g_gpu, sizeof(g_gpu));
}

void harness_set_view(uint32_t view) {
    CINE_APP->active_view = view;
    CINE_APP->dirty = 1u;
}

void harness_set_big6_audio(int32_t l, int32_t r, int32_t pkl, int32_t pkr, int32_t rec_sec) {
    CINE_APP->tel_audio_l = l;
    CINE_APP->tel_audio_r = r;
    CINE_APP->tel_audio_pk_l = pkl;
    CINE_APP->tel_audio_pk_r = pkr;
    CINE_APP->tel_rec_sec = rec_sec;
}

void harness_set_mini_hud(int32_t is_rec, int32_t rec_sec, int32_t batt) {
    CINE_APP->rec_tally = 2;
    CINE_APP->tel_is_rec = is_rec;
    CINE_APP->tel_rec_sec = rec_sec;
    CINE_APP->tel_batt = batt;
    CINE_APP->hud_suppressed = 0u;
    CINE_APP->playback_active = 0u;
}

void harness_set_dbl_progress(int busy, int pct) {
    CINE_APP->dbl_busy = busy;
    CINE_APP->dbl_pct = pct;
}

void harness_render_big6(void) { cine_big6_render(CINE_APP); }
void harness_render_hud(void) { cine_hud_render(CINE_APP); }
void harness_render_lp(void) { cine_lp_render(CINE_APP); }
void harness_render_dbl(void) { cine_dbl_render(CINE_APP); }
void harness_render_menu(void) { cine_menu_render(CINE_APP); }

void harness_push_key(uint32_t key_id) {
    uint32_t ev[4] = { 0u, key_id, 0u, 0u };
    (void)cine_event_push_hook((void *)0x1, ev, 1);
}

void harness_tick(uint32_t now_ms) {
    g_mock_now_ms = now_ms;
    cine_tick(CINE_APP->ticker_buf);
}

void harness_lp_open(void) { cine_lp_open(CINE_APP); }
void harness_lp_set_zone(int32_t focus_col, int32_t tune_idx) {
    CINE_APP->lp_focus_col = focus_col;
    CINE_APP->lp_tune_idx = tune_idx;
}
int32_t harness_get_lp_sel(void) { return CINE_APP->lp_sel; }
int32_t harness_get_lp_nav_dir(void) { return CINE_APP->lp_nav_dir; }
int32_t harness_get_lp_param(int32_t slot, int32_t pidx) {
    if (slot < 0 || slot >= LP_TOTAL_ITEMS) return 0;
    return lp_get_param(&CINE_APP->slot_adj[slot], (int)pidx);
}
int32_t harness_get_lut_proc_fd(void) {
#ifdef HAS_BRANCH_FIELDS
    return CINE_APP->lut_proc_fd;
#else
    return -999;
#endif
}

void harness_set_proc_lut_config(int available, int fail_next_writes) {
    g_proc_lut_available = available;
    g_proc_lut_fail_next_writes = fail_next_writes;
}

void harness_clear_lut_counters(void) {
    g_proc_lut_open_calls = 0;
    g_proc_lut_write_calls = 0;
    g_proc_lut_close_calls = 0;
    g_zvc_apply_calls = 0;
    g_zvc_catalog_calls = 0;
    g_zvc_load_calls = 0;
}

void harness_get_lut_counters(uint64_t out7[7]) {
    out7[0] = g_proc_lut_open_calls;
    out7[1] = g_proc_lut_write_calls;
    out7[2] = g_proc_lut_close_calls;
    out7[3] = g_zvc_apply_calls;
    out7[4] = (uint64_t)g_last_zvc_apply_word;
    out7[5] = (uint64_t)g_last_zvc_apply_slot;
    out7[6] = (uint64_t)(int64_t)g_proc_lut_open_fd;
}

void harness_copy_last_lut_pkt(uint8_t out_pkt[2048]) {
    memcpy(out_pkt, g_last_proc_lut_pkt, 2048);
}

int32_t harness_apply_slot_direct(int32_t slot) {
    return cine_lp_apply_slot(CINE_APP, slot);
}

/* Custom UI frame sequence tester for edge cases */
void harness_ui_teardown_and_reinit(void) {
    ui_teardown(&CINE_APP->ui);
    (void)ui_init(&CINE_APP->ui, CINE_APP->ws_sys, "CINE_A7C_V3_UI");
}

void harness_ui_custom_frame(int n_panels, int n_labels,
                             int x_off, int edge_mode,
                             float scale, const char *txt_prefix) {
    struct ui_ctx *ui = &CINE_APP->ui;
    ui_begin_frame(ui);
    for (int i = 0; i < n_panels; i++) {
        unsigned char fill[4] = {
            (unsigned char)((i * 17 + x_off) & 0xFF),
            (unsigned char)((i * 31) & 0xFF),
            120, 240
        };
        unsigned char brd[4] = { 245, 166, 35, 255 };
        const unsigned char *bp = NULL;
        int ep = 0;
        if (edge_mode == 1) { bp = brd; ep = 0; }      /* non-NULL border, 0 edge */
        else if (edge_mode == 2) { bp = brd; ep = 2; } /* active border */
        else if (edge_mode == 3) { bp = NULL; ep = 3; }/* NULL border, >0 edge */
        else if (edge_mode == 4) { bp = brd; ep = 200; }/* > int8_t edge */
        ui_rect(ui, x_off + i * 3, 10 + (i % 7) * 5, 24 + (i % 5), 14 + (i % 4), fill, bp, ep);
    }
    for (int j = 0; j < n_labels; j++) {
        unsigned char col[4] = { 240, (unsigned char)((j * 19 + x_off) & 0xFF), 200, 255 };
        char buf[48];
        if (!txt_prefix) {
            buf[0] = '\0';
        } else {
            int p = cine_str_append(buf, 0, sizeof(buf), txt_prefix);
            (void)cine_uint_append(buf, p, sizeof(buf), (uint32_t)j);
        }
        uint32_t ha = (j % 3 == 0) ? HALIGN_LEFT : ((j % 3 == 1) ? HALIGN_CENTER : HALIGN_RIGHT);
        ui_text(ui, 12 + j * 4, 20 + j * 6, 120 + j, 22, txt_prefix ? buf : "", col, ha, scale);
    }
    ui_end_frame(ui);
    ui_set_visible(ui, 1);
}

/* Mock DCIM / DOUBLE setup & fsys tests */
void harness_setup_mock_dcim(int n_files, int use_lfn) {
    g_dcim_root_count = 3;
    strcpy(g_dcim_root[0].name, ".");        g_dcim_root[0].attr = 0x10u; g_dcim_root[0].use_lfn_ptr = 0;
    strcpy(g_dcim_root[1].name, "100MSDCF"); g_dcim_root[1].attr = 0x10u; g_dcim_root[1].use_lfn_ptr = 0;
    strcpy(g_dcim_root[2].name, "102MSDCF"); g_dcim_root[2].attr = 0x10u; g_dcim_root[2].use_lfn_ptr = (uint8_t)use_lfn;

    if (n_files > MOCK_MAX_FILES - 4) n_files = MOCK_MAX_FILES - 4;
    int idx = 0;
    strcpy(g_dcim_files[idx].name, ".");          g_dcim_files[idx].attr = 0x10u; g_dcim_files[idx++].use_lfn_ptr = 0;
    strcpy(g_dcim_files[idx].name, "_DSC0001.JPG"); g_dcim_files[idx].attr = 0x00u; g_dcim_files[idx++].use_lfn_ptr = 0;
    strcpy(g_dcim_files[idx].name, "DSC09999.ARW"); g_dcim_files[idx].attr = 0x00u; g_dcim_files[idx++].use_lfn_ptr = 0;
    for (int i = 1; i <= n_files; i++) {
        char *nm = g_dcim_files[idx].name;
        nm[0] = 'D'; nm[1] = 'S'; nm[2] = 'C';
        nm[3] = (char)('0' + (i / 10000) % 10);
        nm[4] = (char)('0' + (i / 1000) % 10);
        nm[5] = (char)('0' + (i / 100) % 10);
        nm[6] = (char)('0' + (i / 10) % 10);
        nm[7] = (char)('0' + (i % 10));
        nm[8] = '.'; nm[9] = 'J'; nm[10] = 'P'; nm[11] = 'G'; nm[12] = '\0';
        g_dcim_files[idx].attr = 0x20u;
        g_dcim_files[idx].use_lfn_ptr = (uint8_t)(use_lfn && (i >= n_files - 2));
        idx++;
    }
    g_dcim_file_count = idx;

    g_double_file_count = 3;
    strcpy(g_double_files[0].name, "DBL_0001.JPG"); g_double_files[0].attr = 0x20u; g_double_files[0].use_lfn_ptr = 0;
    strcpy(g_double_files[1].name, "DBL_0042.JPG"); g_double_files[1].attr = 0x20u; g_double_files[1].use_lfn_ptr = (uint8_t)use_lfn;
    strcpy(g_double_files[2].name, "DBL_0007.JPG"); g_double_files[2].attr = 0x20u; g_double_files[2].use_lfn_ptr = 0;
}

void harness_set_fsys_state(uint32_t mount_mask, int resolve_rc) {
    g_fsys_mount_mask = mount_mask;
    g_fsys_resolve_rc = resolve_rc;
}

void harness_clear_fsys_counters(void) {
    g_mmap_calls = 0;
    g_munmap_calls = 0;
    g_fsys_resolve_calls = 0;
}

void harness_get_fsys_counters(int64_t out4[4]) {
    out4[0] = (int64_t)g_fsys_resolve_calls;
    out4[1] = (int64_t)g_mmap_calls;
    out4[2] = (int64_t)g_munmap_calls;
    out4[3] = g_live_mmap_bytes;
}

int harness_direct_find_two(int pass_buf, char pa[96], char na[32], char pb[96], char nb[32]) {
    struct dbl_fsys fs;
    memset(&fs, 0, sizeof(fs));
    uint32_t diag = 0u;
#ifdef HAS_BRANCH_FIELDS
    uint8_t *buf = pass_buf ? CINE_APP->dbl_dta : NULL;
    return dbl_find_latest_two_jpgs_buf(&fs, buf, pa, na, pb, nb, &diag);
#else
    (void)pass_buf;
    return dbl_find_latest_two_jpgs(&fs, pa, na, pb, nb, &diag);
#endif
}

int harness_direct_find_double(int pass_buf, char op[64], char os[20]) {
    struct dbl_fsys fs;
    memset(&fs, 0, sizeof(fs));
#ifdef HAS_BRANCH_FIELDS
    uint8_t *buf = pass_buf ? CINE_APP->dbl_dta : NULL;
    return dbl_find_latest_double_buf(&fs, buf, op, os);
#else
    (void)pass_buf;
    return dbl_find_latest_double(&fs, op, os);
#endif
}

void harness_dbl_open_and_poll(int n_polls, char out_na[32], char out_nb[32], char out_prev[64]) {
    cine_dbl_open(CINE_APP);
    strncpy(out_na, CINE_APP->dbl_name_a, 32);
    strncpy(out_nb, CINE_APP->dbl_name_b, 32);
    cine_dbl_toggle_auto(CINE_APP);
    uint32_t t = g_mock_now_ms;
    for (int i = 0; i < n_polls; i++) {
        t += 750u;
        g_mock_now_ms = t;
        cine_dbl_tick(CINE_APP);
    }
    cine_dbl_open_preview(CINE_APP);
    strncpy(out_prev, CINE_APP->dbl_out_path, 64);
}

/* Telemetry getters */
void harness_set_batt_pct(int32_t pct) { g_mock_batt_pct = pct; }
void harness_clear_tel_counters(void) {
    g_maps_open_calls = 0;
    g_maps_read_calls = 0;
    g_batt_poll_calls = 0;
}
void harness_get_tel_counters(uint64_t out4[4]) {
    out4[0] = g_maps_open_calls;
    out4[1] = g_maps_read_calls;
    out4[2] = g_batt_poll_calls;
    out4[3] = (uint64_t)(int64_t)CINE_APP->tel_batt;
}
void harness_tel_tick_at(uint32_t now_ms) {
    g_mock_now_ms = now_ms;
    cine_tel_tick(CINE_APP);
}

/* Direct memops wrappers & microbenchmarks */
void harness_cine_memset(void *dst, uint8_t val, uint32_t n) {
    cine_memset(dst, val, n);
}
void harness_cine_memcpy(void *dst, const void *src, uint32_t n) {
    cine_memcpy(dst, src, n);
}

void harness_bench_memset(void *dst, uint32_t n, uint32_t reps) {
    uint8_t *p = (uint8_t *)dst;
    for (uint32_t r = 0; r < reps; r++) {
        cine_memset(p, (uint8_t)(r & 0xFFu), n);
        __asm__ volatile("" : : "r"(p) : "memory");
    }
}

void harness_bench_memcpy_aligned(void *dst, const void *src, uint32_t n, uint32_t reps) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    for (uint32_t r = 0; r < reps; r++) {
        cine_memcpy(d, s + ((r & 3u) << 2), n);
        __asm__ volatile("" : : "r"(d) : "memory");
    }
}

void harness_bench_memcpy(void *dst, const void *src, uint32_t n, uint32_t reps) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    for (uint32_t r = 0; r < reps; r++) {
        cine_memcpy(d, s + (r & 3u), n);
        __asm__ volatile("" : : "r"(d) : "memory");
    }
}

void harness_bench_wheel_burst_toned(uint32_t bursts, uint32_t clicks_per_burst) {
    uint32_t t = 5000u;
    CINE_APP->active_view = CINE_VIEW_PICKER;
    CINE_APP->lp_focus_col = 0;
    for (int i = 1; i <= 56; i++) {
        CINE_APP->slot_adj[i].wb_ba = 2;
        CINE_APP->slot_adj[i].split_sh = -2;
    }
    for (uint32_t b = 0; b < bursts; b++) {
        for (uint32_t c = 0; c < clicks_per_burst; c++) {
            uint32_t ev[4] = { 0u, KEY_WHEEL_CW, 0u, 0u };
            (void)cine_event_push_hook((void *)0x1, ev, 1);
        }
        t += 16u;
        g_mock_now_ms = t;
        cine_tick(CINE_APP->ticker_buf);
    }
}

void harness_bench_big6_vu(uint32_t frames) {
    CINE_APP->active_view = CINE_VIEW_BIG6;
    for (uint32_t f = 0; f < frames; f++) {
        CINE_APP->tel_audio_l = (int32_t)((f * 3u) % 15u);
        CINE_APP->tel_audio_r = (int32_t)((f * 5u + 2u) % 15u);
        if ((f & 31u) == 0u) CINE_APP->tel_rec_sec++;
        cine_big6_render(CINE_APP);
    }
}

void harness_bench_lp_tune(uint32_t frames) {
    CINE_APP->active_view = CINE_VIEW_PICKER;
    CINE_APP->lp_sel = 3;
    CINE_APP->lp_cursor = 3;
    CINE_APP->lp_focus_col = 1;
    CINE_APP->lp_tune_idx = PAR_CONTRAST;
    for (uint32_t f = 0; f < frames; f++) {
        CINE_APP->slot_adj[3].contrast = (int8_t)(((int)(f % 19u)) - 9);
        cine_lp_render(CINE_APP);
    }
}

void harness_bench_wheel_burst(uint32_t bursts, uint32_t clicks_per_burst) {
    uint32_t t = 5000u;
    CINE_APP->active_view = CINE_VIEW_PICKER;
    CINE_APP->lp_focus_col = 0;
    for (uint32_t b = 0; b < bursts; b++) {
        for (uint32_t c = 0; c < clicks_per_burst; c++) {
            uint32_t ev[4] = { 0u, KEY_WHEEL_CW, 0u, 0u };
            (void)cine_event_push_hook((void *)0x1, ev, 1);
        }
        t += 16u;
        g_mock_now_ms = t;
        cine_tick(CINE_APP->ticker_buf);
    }
}

void harness_bench_dcim_scan(uint32_t scans) {
    for (uint32_t i = 0; i < scans; i++) {
        dbl_scan_pair(CINE_APP);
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


def _stage_and_build_shared_lib(build_dir: Path, is_branch: bool) -> ctypes.CDLL:
    inc_dir = build_dir / "include"
    src_dir = build_dir / "src"
    inc_dir.mkdir(parents=True, exist_ok=True)
    src_dir.mkdir(parents=True, exist_ok=True)

    def _read_rel(rel: str) -> str:
        if is_branch:
            return (REPO_ROOT / rel).read_text(encoding="utf-8")
        return _git_show_stock(rel)

    for hdr in (
        "a7c_fw203.h",
        "cine_looks_56_data.h",
        "cine_lut_ext.h",
        "cine_state.h",
        "dbl_fsys.h",
        "dbl_jpeg.h",
        "ui_cine.h",
        "zvc_looks_data.h",
        "zvc_sd.h",
    ):
        raw = _read_rel(f"firmware_src/include/{hdr}")
        if hdr == "a7c_fw203.h":
            raw = _adapt_a7c_fw203_for_host(raw)
        elif hdr == "zvc_sd.h":
            raw = _adapt_zvc_sd_for_host(raw)
        elif hdr == "dbl_fsys.h":
            raw = _adapt_dbl_fsys_for_host(raw)
        elif hdr == "dbl_jpeg.h":
            raw = _adapt_dbl_jpeg_for_host(raw)
        (inc_dir / hdr).write_text(raw, encoding="utf-8")

    for cf in FW_C_UNITS:
        raw = _read_rel(f"firmware_src/src/{cf}")
        if cf == "cine_double.c":
            raw = _adapt_sc6_unit_for_host(raw, "dbl_sc6")
        elif cf == "cine_falsecolor.c":
            raw = _adapt_sc6_unit_for_host(raw, "fc_sc6")
        elif cf == "cine_ogtag.c":
            raw = _adapt_sc6_unit_for_host(raw, "ogt_sc6")
        (src_dir / cf).write_text(raw, encoding="utf-8")

    harness_c = build_dir / "harness.c"
    harness_c.write_text(C_HOST_HARNESS, encoding="utf-8")

    lib_path = build_dir / f"{'branch' if is_branch else 'stock'}_fw{_shared_ext()}"
    cc = _find_host_cc()
    cmd = [
        cc,
        "-Os",
        "-fPIC",
        "-shared",
        "-fno-builtin",
        "-Wall",
        "-Wextra",
        "-Wno-unused-parameter",
        "-Wno-unused-function",
        "-I",
        str(inc_dir),
        "-I",
        str(src_dir),
    ]
    if is_branch:
        cmd.append("-DHAS_BRANCH_FIELDS=1")
    cmd.extend([str(harness_c), "-o", str(lib_path)])

    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(
            f"Host compile failed ({'branch' if is_branch else 'stock'}):\n"
            f"CMD: {' '.join(cmd)}\nSTDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
        )

    lib = ctypes.CDLL(str(lib_path))
    _bind_signatures(lib)
    return lib


def _bind_signatures(lib: ctypes.CDLL) -> None:
    lib.harness_boot.restype = ctypes.c_int
    lib.harness_shutdown.restype = ctypes.c_int
    lib.harness_set_now_ms.argtypes = [ctypes.c_uint32]
    lib.harness_total_ui_setter_calls.restype = ctypes.c_uint64
    lib.harness_get_ui_counters.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    lib.harness_gpu_snapshot_bytes.restype = ctypes.c_uint32
    lib.harness_copy_gpu_snapshot.argtypes = [ctypes.c_void_p]
    lib.harness_set_view.argtypes = [ctypes.c_uint32]
    lib.harness_set_big6_audio.argtypes = [
        ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32
    ]
    lib.harness_set_mini_hud.argtypes = [ctypes.c_int32, ctypes.c_int32, ctypes.c_int32]
    lib.harness_set_dbl_progress.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.harness_push_key.argtypes = [ctypes.c_uint32]
    lib.harness_tick.argtypes = [ctypes.c_uint32]
    lib.harness_lp_set_zone.argtypes = [ctypes.c_int32, ctypes.c_int32]
    lib.harness_get_lp_sel.restype = ctypes.c_int32
    lib.harness_get_lp_nav_dir.restype = ctypes.c_int32
    lib.harness_get_lp_param.argtypes = [ctypes.c_int32, ctypes.c_int32]
    lib.harness_get_lp_param.restype = ctypes.c_int32
    lib.harness_get_lut_proc_fd.restype = ctypes.c_int32
    lib.harness_set_proc_lut_config.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.harness_get_lut_counters.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    lib.harness_copy_last_lut_pkt.argtypes = [ctypes.c_void_p]
    lib.harness_apply_slot_direct.argtypes = [ctypes.c_int32]
    lib.harness_apply_slot_direct.restype = ctypes.c_int32
    lib.harness_ui_custom_frame.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_float, ctypes.c_char_p
    ]
    lib.harness_setup_mock_dcim.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.harness_set_fsys_state.argtypes = [ctypes.c_uint32, ctypes.c_int]
    lib.harness_get_fsys_counters.argtypes = [ctypes.POINTER(ctypes.c_int64)]
    lib.harness_direct_find_two.argtypes = [
        ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p
    ]
    lib.harness_direct_find_two.restype = ctypes.c_int
    lib.harness_direct_find_double.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p]
    lib.harness_direct_find_double.restype = ctypes.c_int
    lib.harness_dbl_open_and_poll.argtypes = [
        ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p
    ]
    lib.harness_set_batt_pct.argtypes = [ctypes.c_int32]
    lib.harness_get_tel_counters.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    lib.harness_tel_tick_at.argtypes = [ctypes.c_uint32]
    lib.harness_cine_memset.argtypes = [ctypes.c_void_p, ctypes.c_uint8, ctypes.c_uint32]
    lib.harness_cine_memcpy.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    lib.harness_bench_memset.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
    lib.harness_bench_memcpy_aligned.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32
    ]
    lib.harness_bench_memcpy.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32
    ]
    lib.harness_bench_big6_vu.argtypes = [ctypes.c_uint32]
    lib.harness_bench_lp_tune.argtypes = [ctypes.c_uint32]
    lib.harness_bench_wheel_burst.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    lib.harness_bench_wheel_burst_toned.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    lib.harness_bench_dcim_scan.argtypes = [ctypes.c_uint32]
    lib.harness_bench_cold_view_switch.argtypes = [ctypes.c_uint32]


def _gpu_snapshot(lib: ctypes.CDLL) -> bytes:
    sz = lib.harness_gpu_snapshot_bytes()
    buf = ctypes.create_string_buffer(sz)
    lib.harness_copy_gpu_snapshot(buf)
    return buf.raw


def _lut_counters(lib: ctypes.CDLL) -> tuple[int, ...]:
    arr = (ctypes.c_uint64 * 7)()
    lib.harness_get_lut_counters(arr)
    vals = [int(x) for x in arr]
    vals[6] = ctypes.c_int64(arr[6]).value
    return tuple(vals)


def _fsys_counters(lib: ctypes.CDLL) -> tuple[int, ...]:
    arr = (ctypes.c_int64 * 4)()
    lib.harness_get_fsys_counters(arr)
    return tuple(int(x) for x in arr)


def _tel_counters(lib: ctypes.CDLL) -> tuple[int, ...]:
    arr = (ctypes.c_uint64 * 4)()
    lib.harness_get_tel_counters(arr)
    return tuple(int(x) for x in arr)


def _last_lut_pkt(lib: ctypes.CDLL) -> bytes:
    buf = ctypes.create_string_buffer(2048)
    lib.harness_copy_last_lut_pkt(buf)
    return buf.raw


class FirmwareRuntimePerfTests(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory[str] | None = None
    stock: ctypes.CDLL
    branch: ctypes.CDLL

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="abaycine_fw_perf_")
        root = Path(cls._tmpdir.name)
        cls.stock = _stage_and_build_shared_lib(root / "stock", is_branch=False)
        cls.branch = _stage_and_build_shared_lib(root / "branch", is_branch=True)

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._tmpdir is not None:
            cls._tmpdir.cleanup()
            cls._tmpdir = None

    def test_armv7_cortex_a5_freestanding_compile_and_relocs(self) -> None:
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

        objdump = shutil.which("llvm-objdump") or shutil.which("objdump")
        forbidden_relocs = (
            "R_ARM_ABS32",
            "R_ARM_GOT",
            "R_ARM_TARGET1",
            "R_ARM_PLT32",
            "R_ARM_JUMP_SLOT",
            "R_ARM_GLOB_DAT",
        )
        forbidden_mem_syms = ("memset", "memcpy", "__aeabi_mem")

        with tempfile.TemporaryDirectory(prefix="abaycine_armv7_") as td:
            tdir = Path(td)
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
                "-I",
                str(FW_INC_DIR),
            ]
            for unit in FW_C_UNITS:
                obj = tdir / f"{Path(unit).stem}.o"
                r = subprocess.run(
                    [clang, *cflags, "-c", str(FW_SRC_DIR / unit), "-o", str(obj)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    r.returncode, 0, f"ARMv7 compile failed for {unit}:\n{r.stderr}"
                )
                if objdump:
                    rel = subprocess.run(
                        [objdump, "-r", str(obj)],
                        capture_output=True,
                        text=True,
                        check=True,
                    ).stdout
                    for bad in forbidden_relocs:
                        self.assertNotIn(bad, rel, f"Forbidden reloc {bad} in {unit}:\n{rel}")
                    for sym in forbidden_mem_syms:
                        self.assertNotIn(sym, rel, f"External {sym} call in {unit}:\n{rel}")

            tramp_obj = tdir / "cine_trampoline.o"
            tr = subprocess.run(
                [clang, "--target=armv7-none-eabi", "-mcpu=cortex-a5", "-mthumb",
                 "-c", str(FW_SRC_DIR / "cine_trampoline.S"), "-o", str(tramp_obj)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(tr.returncode, 0, tr.stderr)

            # Verify exact ARM32 sizeof(struct cine_app) <= 98304 & offsetof(status_magic) == 0
            probe_c = tdir / "size_probe.c"
            probe_o = tdir / "size_probe.o"
            probe_c.write_text(
                '#include "cine_state.h"\n'
                '__attribute__((section(".cine_probe"), used))\n'
                "const uint32_t probe_vals[3] = {\n"
                "    0xC14E535Au,\n"
                "    (uint32_t)__builtin_offsetof(struct cine_app, status_magic),\n"
                "    (uint32_t)sizeof(struct cine_app)\n"
                "};\n",
                encoding="utf-8",
            )
            sr = subprocess.run(
                [clang, *cflags, "-c", str(probe_c), "-o", str(probe_o)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(sr.returncode, 0, sr.stderr)
            raw_elf = probe_o.read_bytes()
            idx = raw_elf.find(struct.pack("<I", 0xC14E535A))
            self.assertGreaterEqual(idx, 0, "Could not find .cine_probe marker in ARMv7 ELF")
            _, status_off, app_bytes = struct.unpack_from("<III", raw_elf, idx)
            self.assertEqual(status_off, 0)
            self.assertLessEqual(app_bytes, 98304)
            self.assertGreater(app_bytes, 75000)

    def test_ui_shadow_diff_call_reductions_and_exact_parity(self) -> None:
        self.assertEqual(self.stock.harness_boot(), 0)
        self.assertEqual(self.branch.harness_boot(), 0)
        self.assertEqual(_gpu_snapshot(self.stock), _gpu_snapshot(self.branch))

        # 1. Cold enter BIG 6 (30 FPS Audio VU screen)
        for lib in (self.stock, self.branch):
            lib.harness_set_view(5)  # CINE_VIEW_BIG6
            lib.harness_set_big6_audio(6, 8, 10, 11, 0)
            lib.harness_clear_ui_counters()
            lib.harness_render_big6()
        self.assertEqual(_gpu_snapshot(self.stock), _gpu_snapshot(self.branch))

        # 60 frames of 30 FPS BIG 6 Audio VU + 1 Hz TCG updates
        stock_vu_calls = 0
        branch_vu_calls = 0
        for f in range(1, 61):
            lv_l = (f * 2) % 15
            lv_r = (f * 3 + 1) % 15
            pk_l = max(lv_l, 11)
            pk_r = max(lv_r, 12)
            sec = f // 30
            for lib in (self.stock, self.branch):
                lib.harness_set_big6_audio(lv_l, lv_r, pk_l, pk_r, sec)
                lib.harness_clear_ui_counters()
                lib.harness_render_big6()
            stock_vu_calls += int(self.stock.harness_total_ui_setter_calls())
            branch_vu_calls += int(self.branch.harness_total_ui_setter_calls())
            self.assertEqual(
                _gpu_snapshot(self.stock),
                _gpu_snapshot(self.branch),
                f"GPU widget state mismatch on BIG 6 VU frame {f}",
            )
        self.assertGreater(stock_vu_calls, 20000)
        self.assertLess(branch_vu_calls, 1000)
        self.assertGreater(stock_vu_calls / max(branch_vu_calls, 1), 25.0)

        # 2. MINI HUD 1 Hz REC timer tick
        for lib in (self.stock, self.branch):
            lib.harness_set_view(0)  # CINE_VIEW_NONE
            lib.harness_set_mini_hud(1, 10, 84)
            lib.harness_render_hud()
            lib.harness_clear_ui_counters()
            lib.harness_set_mini_hud(1, 11, 84)
            lib.harness_render_hud()
        self.assertEqual(_gpu_snapshot(self.stock), _gpu_snapshot(self.branch))
        stock_hud_tick = int(self.stock.harness_total_ui_setter_calls())
        branch_hud_tick = int(self.branch.harness_total_ui_setter_calls())
        self.assertGreater(stock_hud_tick, 200)
        self.assertEqual(branch_hud_tick, 1)  # Only "REC 00:11" label text!

        # 3. LookPicker cursor move & Tune slider step
        KEY_WHEEL_CW = 0x15010092
        for lib in (self.stock, self.branch):
            lib.harness_lp_open()
            lib.harness_render_lp()
            lib.harness_push_key(KEY_WHEEL_CW)
            lib.harness_tick(2000)
        self.assertEqual(_gpu_snapshot(self.stock), _gpu_snapshot(self.branch))

        for lib in (self.stock, self.branch):
            lib.harness_lp_set_zone(1, 0)  # Zone 2 Tune, PAR_CONTRAST (0 -> +1 inserts bipolar fill panel)
            lib.harness_render_lp()
            lib.harness_clear_ui_counters()
            lib.harness_push_key(KEY_WHEEL_CW)
            lib.harness_tick(2050)
        self.assertEqual(_gpu_snapshot(self.stock), _gpu_snapshot(self.branch))
        stock_tune_step1 = int(self.stock.harness_total_ui_setter_calls())
        branch_tune_step1 = int(self.branch.harness_total_ui_setter_calls())
        self.assertGreater(stock_tune_step1, 450)
        self.assertLessEqual(branch_tune_step1, 60)

        # Next step (+1 -> +2): panel count stable -> < 12 setter calls vs > 450 in stock!
        for lib in (self.stock, self.branch):
            lib.harness_clear_ui_counters()
            lib.harness_push_key(KEY_WHEEL_CW)
            lib.harness_tick(2080)
        self.assertEqual(_gpu_snapshot(self.stock), _gpu_snapshot(self.branch))
        stock_tune_step2 = int(self.stock.harness_total_ui_setter_calls())
        branch_tune_step2 = int(self.branch.harness_total_ui_setter_calls())
        self.assertGreater(stock_tune_step2, 450)
        self.assertLessEqual(branch_tune_step2, 12)

        # 4. Double Exposure % progress tick
        for lib in (self.stock, self.branch):
            lib.harness_set_view(3)  # CINE_VIEW_DOUBLE
            lib.harness_set_dbl_progress(1, 41)
            lib.harness_render_dbl()
            lib.harness_clear_ui_counters()
            lib.harness_set_dbl_progress(1, 42)
            lib.harness_render_dbl()
        self.assertEqual(_gpu_snapshot(self.stock), _gpu_snapshot(self.branch))
        stock_dbl_calls = int(self.stock.harness_total_ui_setter_calls())
        branch_dbl_calls = int(self.branch.harness_total_ui_setter_calls())
        self.assertGreater(stock_dbl_calls, 300)
        self.assertEqual(branch_dbl_calls, 3)  # 2 pill widths + 1 status text!

        # 5. Multi-view cold switches (MENU -> DBL_PREV -> BIG6 -> HUD)
        for view, fn_name in (
            (1, "harness_render_menu"),
            (4, "harness_render_dbl"),
            (5, "harness_render_big6"),
            (2, "harness_render_lp"),
            (0, "harness_render_hud"),
        ):
            for lib in (self.stock, self.branch):
                lib.harness_set_view(view)
                getattr(lib, fn_name)()
            self.assertEqual(
                _gpu_snapshot(self.stock),
                _gpu_snapshot(self.branch),
                f"Mismatch after cold switch to view {view}",
            )

    def test_ui_edge_cases_shrink_grow_teardown_null_border_and_scale(self) -> None:
        self.assertEqual(self.stock.harness_boot(), 0)
        self.assertEqual(self.branch.harness_boot(), 0)

        frames = [
            (72, 36, 5, 2, 0.75, b"Alpha_"),
            (72, 36, 5, 2, 0.75, b"Alpha_"),   # identical 72/36 full-pool frame -> 0 calls
            (18, 7, 5, 0, 0.75, b"Shrink_"),   # shrink 72->18, 36->7, border->NULL
            (18, 7, 5, 1, 0.75, b"Shrink_"),   # non-NULL border with edge_px=0 (still transparent)
            (18, 7, 5, 3, 0.75, b"Shrink_"),   # NULL border with edge_px=3 (still transparent)
            (0, 0, 0, 0, 1.0, None),           # shrink all the way to 0 panels, 0 labels
            (41, 22, 10, 2, 0.05, b"LowSc_"),  # grow from 0 with scale <= 0.1f clamp branch
            (41, 22, 10, 2, 1.40, b"LowSc_"),  # scale-only change -> updates LABEL_SET_SIZE + SET_SCALE
            (12, 5, 50000, 4, 0.80, None),     # out-of-int16 x & out-of-int8 edge_px + empty strings
            (12, 5, 16, 2, 0.80, b"Back_"),    # back inside int16/int8 shadow range
        ]

        for idx, (np, nl, x_off, em, sc, pfx) in enumerate(frames):
            for lib in (self.stock, self.branch):
                lib.harness_clear_ui_counters()
                lib.harness_ui_custom_frame(np, nl, x_off, em, sc, pfx)
            self.assertEqual(
                _gpu_snapshot(self.stock),
                _gpu_snapshot(self.branch),
                f"Parity mismatch at custom UI sequence step {idx}",
            )
            if idx == 1:
                self.assertEqual(int(self.branch.harness_total_ui_setter_calls()), 0)

        # Teardown & re-init must invalidate all shadows and match stock 1:1
        for lib in (self.stock, self.branch):
            lib.harness_ui_teardown_and_reinit()
            lib.harness_ui_custom_frame(25, 14, 8, 2, 0.90, b"Reinit_")
        self.assertEqual(_gpu_snapshot(self.stock), _gpu_snapshot(self.branch))

    def test_dbl_fsys_cache_and_dta_buf_reuse_2_and_5000_files(self) -> None:
        self.assertEqual(self.stock.harness_boot(), 0)
        self.assertEqual(self.branch.harness_boot(), 0)

        # 1. Direct _buf calls on 2-file and 5,000-file mock DCIM folders (including LFN disp_addr)
        for n_files, exp_a, exp_b, use_lfn in (
            (2, b"DSC00001.JPG", b"DSC00002.JPG", 0),
            (5000, b"DSC04999.JPG", b"DSC05000.JPG", 1),
        ):
            for lib in (self.stock, self.branch):
                lib.harness_setup_mock_dcim(n_files, use_lfn)

            pa = ctypes.create_string_buffer(96)
            na = ctypes.create_string_buffer(32)
            pb = ctypes.create_string_buffer(96)
            nb = ctypes.create_string_buffer(32)

            self.branch.harness_clear_fsys_counters()
            rc = self.branch.harness_direct_find_two(1, pa, na, pb, nb)
            self.assertEqual(rc, 0)
            self.assertEqual(na.value, exp_a)
            self.assertEqual(nb.value, exp_b)
            self.assertEqual(pa.value, b"A:/DCIM/102MSDCF/" + exp_a)
            self.assertEqual(pb.value, b"A:/DCIM/102MSDCF/" + exp_b)
            res_calls, mmaps, munmaps, live_b = _fsys_counters(self.branch)
            # 1 mmap inside mock_zsd_fsys_resolve, ZERO mmap/munmap for DTA!
            self.assertEqual(res_calls, 1)
            self.assertEqual(mmaps, 1)
            self.assertEqual(munmaps, 1)
            self.assertEqual(live_b, 0)

            # NULL dta_buf fallback must allocate & free 1 extra 4096B page cleanly
            self.branch.harness_clear_fsys_counters()
            rc_null = self.branch.harness_direct_find_two(0, pa, na, pb, nb)
            self.assertEqual(rc_null, 0)
            self.assertEqual(na.value, exp_a)
            self.assertEqual(nb.value, exp_b)
            _, mmaps_n, munmaps_n, live_n = _fsys_counters(self.branch)
            self.assertEqual(mmaps_n, 2)
            self.assertEqual(munmaps_n, 2)
            self.assertEqual(live_n, 0)

        # Direct dbl_find_latest_double_buf with non-NULL vs NULL
        op = ctypes.create_string_buffer(64)
        os_buf = ctypes.create_string_buffer(20)
        self.branch.harness_clear_fsys_counters()
        self.assertEqual(self.branch.harness_direct_find_double(1, op, os_buf), 0)
        self.assertEqual(os_buf.value, b"DBL_0042.JPG")
        self.assertEqual(op.value, b"A:/DOUBLE/DBL_0042.JPG")
        _, mmaps_d, munmaps_d, live_d = _fsys_counters(self.branch)
        self.assertEqual(mmaps_d, 1)  # fsys_resolve only, 0 DTA mmap
        self.assertEqual(munmaps_d, 1)
        self.assertEqual(live_d, 0)

        self.branch.harness_clear_fsys_counters()
        self.assertEqual(self.branch.harness_direct_find_double(0, op, os_buf), 0)
        _, mmaps_dn, munmaps_dn, live_dn = _fsys_counters(self.branch)
        self.assertEqual(mmaps_dn, 2)  # fsys_resolve + NULL fallback DTA mmap
        self.assertEqual(munmaps_dn, 2)
        self.assertEqual(live_dn, 0)

        # Error paths: no mounts (-2) and <2 JPEGs (-4) leak zero pages
        self.branch.harness_set_fsys_state(0, 0)
        self.assertEqual(self.branch.harness_direct_find_two(0, pa, na, pb, nb), -2)
        self.branch.harness_set_fsys_state(1, 0)
        self.branch.harness_setup_mock_dcim(1, 0)
        self.branch.harness_clear_fsys_counters()
        self.assertEqual(self.branch.harness_direct_find_two(0, pa, na, pb, nb), -4)
        self.assertEqual(_fsys_counters(self.branch)[3], 0)

        # 2. End-to-end cine_double.c caching across open + toggle_auto + 20 Auto 2-Shot polls + preview
        for lib in (self.stock, self.branch):
            lib.harness_boot()
            lib.harness_setup_mock_dcim(5000, 0)
            lib.harness_clear_fsys_counters()

        s_na, s_nb, s_prev = (
            ctypes.create_string_buffer(32),
            ctypes.create_string_buffer(32),
            ctypes.create_string_buffer(64),
        )
        b_na, b_nb, b_prev = (
            ctypes.create_string_buffer(32),
            ctypes.create_string_buffer(32),
            ctypes.create_string_buffer(64),
        )
        self.stock.harness_dbl_open_and_poll(20, s_na, s_nb, s_prev)
        self.branch.harness_dbl_open_and_poll(20, b_na, b_nb, b_prev)

        self.assertEqual(b_na.value, s_na.value)
        self.assertEqual(b_nb.value, s_nb.value)
        self.assertEqual(b_prev.value, s_prev.value)
        self.assertEqual(b_nb.value, b"DSC05000.JPG")
        self.assertEqual(b_prev.value, b"A:/DOUBLE/DBL_0042.JPG")

        s_res, s_mm, s_mu, s_live = _fsys_counters(self.stock)
        b_res, b_mm, b_mu, b_live = _fsys_counters(self.branch)
        self.assertGreaterEqual(s_res, 23)
        self.assertEqual(b_res, 1)  # libInfraFsys.so resolved ONCE and cached in app->dbl_fs_cache!
        # Branch: 1 mmap in single fsys_resolve + 2 in preview JPEG decode (rgba + dc_tmp), 0 DTA mmaps!
        self.assertEqual(b_mm, 3)
        self.assertGreaterEqual(s_mm, 47)
        self.assertEqual(s_live, 0)
        self.assertEqual(b_live, 0)

    def test_cine_memset_and_memcpy_exhaustive_alignments_sizes_and_overlap(self) -> None:
        arena_len = 4200
        guard_pre = 32
        guard_post = 32
        total_buf = guard_pre + 16 + arena_len + guard_post

        c_buf = (ctypes.c_uint8 * total_buf)()
        base_addr = ctypes.addressof(c_buf)

        # 1. Exhaustive cine_memset across all alignments 0..15 and all sizes 0..4099
        for align in range(16):
            for size in range(4100):
                val = ((align * 37 + size * 13 + 0x5A) & 0xFF)
                canary = (val ^ 0xA5) & 0xFF
                span = guard_pre + align + size + guard_post
                ctypes.memset(base_addr, canary, span)
                self.branch.harness_cine_memset(base_addr + guard_pre + align, val, size)
                raw = ctypes.string_at(base_addr, span)
                expected = (
                    bytes([canary]) * (guard_pre + align)
                    + bytes([val]) * size
                    + bytes([canary]) * guard_post
                )
                if raw != expected:
                    self.fail(f"cine_memset mismatch at align={align}, size={size}")

        # 2. cine_memcpy across all (src_align, dst_align) in (0..15)x(0..15) and sizes 0..4099
        src_pattern = bytes(((i * 73 + 19) ^ (i >> 3)) & 0xFF for i in range(total_buf))
        c_src = (ctypes.c_uint8 * total_buf).from_buffer_copy(src_pattern)
        src_base = ctypes.addressof(c_src)

        dense_sizes = list(range(0, 145)) + [
            159, 160, 161, 255, 256, 257, 511, 512, 513,
            1023, 1024, 1025, 2047, 2048, 2049, 4095, 4096, 4097, 4098, 4099,
        ]
        for sa in range(16):
            for da in range(16):
                for size in dense_sizes:
                    canary = 0xCC
                    span = guard_pre + da + size + guard_post
                    ctypes.memset(base_addr, canary, span)
                    s_off = guard_pre + sa
                    d_off = guard_pre + da
                    self.branch.harness_cine_memcpy(base_addr + d_off, src_base + s_off, size)
                    raw = ctypes.string_at(base_addr, span)
                    expected = (
                        b"\xCC" * d_off
                        + src_pattern[s_off : s_off + size]
                        + b"\xCC" * guard_post
                    )
                    if raw != expected:
                        self.fail(f"cine_memcpy mismatch at sa={sa}, da={da}, size={size}")

        # Every exact size 0..4099 across representative aligned & cross-misaligned pairs
        for sa, da in ((0, 0), (0, 1), (0, 2), (0, 3), (1, 0), (2, 0), (3, 0), (3, 1), (7, 10), (15, 13)):
            for size in range(4100):
                canary = 0x33
                span = guard_pre + da + size + guard_post
                ctypes.memset(base_addr, canary, span)
                s_off = guard_pre + sa
                d_off = guard_pre + da
                self.branch.harness_cine_memcpy(base_addr + d_off, src_base + s_off, size)
                raw = ctypes.string_at(base_addr, span)
                expected = (
                    b"\x33" * d_off
                    + src_pattern[s_off : s_off + size]
                    + b"\x33" * guard_post
                )
                if raw != expected:
                    self.fail(f"cine_memcpy full-size mismatch at sa={sa}, da={da}, size={size}")

        # 3. Overlapping forward & backward copies (memmove safety)
        for delta in (-19, -8, -4, -3, -2, -1, 0, 1, 2, 3, 4, 7, 16, 23):
            for size in (0, 1, 3, 4, 7, 8, 15, 16, 17, 31, 32, 63, 64, 129, 260):
                init = bytearray((i * 29 + 7) & 0xFF for i in range(512))
                ref = bytearray(init)
                s_pos = 64
                d_pos = 64 + delta
                ref[d_pos : d_pos + size] = init[s_pos : s_pos + size]
                ov_buf = (ctypes.c_uint8 * 512).from_buffer_copy(init)
                ov_addr = ctypes.addressof(ov_buf)
                self.branch.harness_cine_memcpy(ov_addr + d_pos, ov_addr + s_pos, size)
                self.assertEqual(
                    ctypes.string_at(ov_addr, 512),
                    bytes(ref),
                    f"Overlap mismatch for delta={delta}, size={size}",
                )

    def test_lut_wheel_burst_coalescing_and_persistent_proc_fd(self) -> None:
        KEY_WHEEL_CW = 0x15010092
        self.assertEqual(self.stock.harness_boot(), 0)
        self.assertEqual(self.branch.harness_boot(), 0)

        # lut_proc_fd must be initialized to -1 (not 0/stdin) right after cine_lp_init
        self.assertEqual(self.branch.harness_get_lut_proc_fd(), -1)

        # Open LookPicker on both stock and branch
        for lib in (self.stock, self.branch):
            lib.harness_lp_open()
            lib.harness_clear_lut_counters()

        # Queue 15 wheel clicks in one frame burst and drain via cine_tick
        for lib in (self.stock, self.branch):
            for _ in range(15):
                lib.harness_push_key(KEY_WHEEL_CW)
            lib.harness_tick(3000)

        self.assertEqual(self.branch.harness_get_lp_sel(), 15)
        self.assertEqual(self.stock.harness_get_lp_sel(), 15)

        s_open, s_wr, s_cl, s_ap, s_word, _, _ = _lut_counters(self.stock)
        b_open, b_wr, b_cl, b_ap, b_word, b_zslot, b_live_fd = _lut_counters(self.branch)

        self.assertEqual((s_open, s_wr, s_cl, s_ap), (15, 15, 15, 15))
        # Branch: 1 open (persistent fd!), 1 write, 0 close, 1 ZVC_FD_APPLY commit!
        self.assertEqual((b_open, b_wr, b_cl, b_ap), (1, 1, 0, 1))
        self.assertEqual(b_word, s_word)
        self.assertEqual(_last_lut_pkt(self.branch), _last_lut_pkt(self.stock))
        self.assertGreaterEqual(self.branch.harness_get_lut_proc_fd(), 10)
        self.assertEqual(self.branch.harness_get_lut_proc_fd(), b_live_fd)

        # Second burst (even count = 14 clicks) reuses persistent fd (0 opens!) and toggles zslot 1<->2!
        self.branch.harness_clear_lut_counters()
        for _ in range(14):
            self.branch.harness_push_key(KEY_WHEEL_CW)
        self.branch.harness_tick(3020)
        b2_open, b2_wr, b2_cl, b2_ap, _, b2_zslot, _ = _lut_counters(self.branch)
        self.assertEqual(self.branch.harness_get_lp_sel(), 29)
        self.assertEqual((b2_open, b2_wr, b2_cl, b2_ap), (0, 1, 0, 1))
        self.assertNotEqual(b2_zslot, b_zslot)  # grid_gen toggle guaranteed even on 14-click burst!

        # Zone 2 Tune 10-click burst on extended WB Blue-Amber axis (PAR_WB_BA = 6)
        for lib in (self.stock, self.branch):
            lib.harness_lp_open()
            # Ensure identical slot 29 before tuning
            while lib.harness_get_lp_sel() != 29:
                lib.harness_push_key(KEY_WHEEL_CW)
                lib.harness_tick(3100)
            lib.harness_lp_set_zone(1, 6)  # Zone 2, PAR_WB_BA
            lib.harness_clear_lut_counters()
            for _ in range(4):
                lib.harness_push_key(KEY_WHEEL_CW)
            lib.harness_tick(3200)
        self.assertEqual(self.branch.harness_get_lp_param(29, 6), 4)
        self.assertEqual(_lut_counters(self.branch)[:4], (0, 1, 0, 1))
        self.assertEqual(_last_lut_pkt(self.branch), _last_lut_pkt(self.stock))

        # Reopen once on transient write < 0 (-EIO)
        self.branch.harness_clear_lut_counters()
        self.branch.harness_set_proc_lut_config(1, 1)  # fail next 1 write
        self.assertEqual(self.branch.harness_apply_slot_direct(5), 0)
        r_open, r_wr, r_cl, r_ap, _, _, _ = _lut_counters(self.branch)
        self.assertEqual((r_open, r_wr, r_cl, r_ap), (1, 2, 1, 1))
        self.assertGreaterEqual(self.branch.harness_get_lut_proc_fd(), 10)

        # Fallback to ZVC_FD_APPLY when /proc/cine_lut is unavailable
        self.branch.harness_set_proc_lut_config(0, 2)  # fail writes & fail reopen
        self.branch.harness_clear_lut_counters()
        self.assertEqual(self.branch.harness_apply_slot_direct(6), 0)
        f_open, f_wr, f_cl, f_ap, _, _, _ = _lut_counters(self.branch)
        self.assertEqual((f_open, f_wr, f_cl, f_ap), (1, 1, 1, 1))
        self.assertEqual(self.branch.harness_get_lut_proc_fd(), -1)

        # Re-enable /proc/cine_lut, apply once, then verify cine_life(0) closes persistent fd
        self.branch.harness_set_proc_lut_config(1, 0)
        self.assertEqual(self.branch.harness_apply_slot_direct(4), 0)
        self.assertGreaterEqual(self.branch.harness_get_lut_proc_fd(), 10)
        self.branch.harness_clear_lut_counters()
        self.assertEqual(self.branch.harness_shutdown(), 0)
        sd_open, sd_wr, sd_cl, sd_ap, _, sd_slot, sd_live_fd = _lut_counters(self.branch)
        self.assertEqual(sd_ap, 1)
        self.assertEqual(sd_slot, 0)
        self.assertEqual(sd_cl, 1)
        self.assertEqual(sd_live_fd, -1)
        self.assertEqual(self.branch.harness_get_lut_proc_fd(), -1)

    def test_telemetry_battery_5s_and_missing_vu2_2s_throttling(self) -> None:
        self.assertEqual(self.stock.harness_boot(), 0)
        self.assertEqual(self.branch.harness_boot(), 0)

        for lib in (self.stock, self.branch):
            lib.harness_set_view(5)  # CINE_VIEW_BIG6 (30 FPS fast telemetry)
            lib.harness_set_batt_pct(84)
            lib.harness_clear_tel_counters()

        # Simulate 12.0 seconds of 30 FPS ticks (33ms step -> 364 ticks) with vu2_base == 0
        t = 1000
        for _ in range(364):
            t += 33
            self.stock.harness_tel_tick_at(t)
            self.branch.harness_tel_tick_at(t)

        s_maps_open, _, s_batt_polls, s_batt = _tel_counters(self.stock)
        b_maps_open, _, b_batt_polls, b_batt = _tel_counters(self.branch)

        self.assertEqual(s_batt, 84)
        self.assertEqual(b_batt, 84)
        # Stock opens /proc/self/maps every 33ms (364 times) and polls battery every 200ms (~55 times)
        self.assertEqual(s_maps_open, 364)
        self.assertGreaterEqual(s_batt_polls, 50)
        # Branch throttles missing-vu2 maps scan to 2000ms (6 times in 12s) and battery to 5000ms (3 times in 12s)!
        self.assertEqual(b_maps_open, 6)
        self.assertEqual(b_batt_polls, 3)

        # Verify boot retry when battery service initially returns -1, then locks into 5s throttle once valid
        self.branch.harness_boot()
        self.branch.harness_set_view(5)
        self.branch.harness_set_batt_pct(-1)
        self.branch.harness_clear_tel_counters()
        self.branch.harness_tel_tick_at(2000)
        self.branch.harness_tel_tick_at(2220)
        self.assertEqual(_tel_counters(self.branch)[2], 2)  # retried on next slow tick while tel_batt < 0
        self.branch.harness_set_batt_pct(79)
        self.branch.harness_tel_tick_at(2440)
        self.assertEqual(_tel_counters(self.branch)[2], 3)
        self.assertEqual(_tel_counters(self.branch)[3], 79)
        # Next 4.8 seconds of slow ticks must NOT re-poll battery
        for dt in range(2660, 7200, 220):
            self.branch.harness_tel_tick_at(dt)
        self.assertEqual(_tel_counters(self.branch)[2], 3)
        # At 2440 + 5000 = 7440ms, re-polls once
        self.branch.harness_set_batt_pct(78)
        self.branch.harness_tel_tick_at(7450)
        self.assertEqual(_tel_counters(self.branch)[2], 4)
        self.assertEqual(_tel_counters(self.branch)[3], 78)


def _run_interleaved_benchmarks() -> None:
    with tempfile.TemporaryDirectory(prefix="abaycine_fw_bench_") as td:
        root = Path(td)
        stock = _stage_and_build_shared_lib(root / "stock", is_branch=False)
        branch = _stage_and_build_shared_lib(root / "branch", is_branch=True)

        stock.harness_boot()
        branch.harness_boot()
        stock.harness_setup_mock_dcim(5000, 0)
        branch.harness_setup_mock_dcim(5000, 0)

        buf_dst = (ctypes.c_uint8 * 98304)()
        buf_src = (ctypes.c_uint8 * 98368)()

        def _measure(fn_stock, fn_branch, rounds: int = 15, warmup: int = 3):
            for _ in range(warmup):
                fn_stock()
                fn_branch()
            s_times: list[float] = []
            b_times: list[float] = []
            for r in range(rounds):
                if (r & 1) == 0:
                    t0 = time.perf_counter()
                    fn_stock()
                    s_times.append((time.perf_counter() - t0) * 1000.0)
                    t0 = time.perf_counter()
                    fn_branch()
                    b_times.append((time.perf_counter() - t0) * 1000.0)
                else:
                    t0 = time.perf_counter()
                    fn_branch()
                    b_times.append((time.perf_counter() - t0) * 1000.0)
                    t0 = time.perf_counter()
                    fn_stock()
                    s_times.append((time.perf_counter() - t0) * 1000.0)
            return s_times, b_times

        workloads = [
            (
                "cine_memset(91,728 B struct cine_app) x 2,000",
                lambda: stock.harness_bench_memset(buf_dst, 91728, 2000),
                lambda: branch.harness_bench_memset(buf_dst, 91728, 2000),
            ),
            (
                "cine_memcpy(2,048 B 3D LUT pkt, 4B-aligned) x 50,000",
                lambda: stock.harness_bench_memcpy_aligned(buf_dst, buf_src, 2048, 50000),
                lambda: branch.harness_bench_memcpy_aligned(buf_dst, buf_src, 2048, 50000),
            ),
            (
                "cine_memcpy(2,048 B, mixed unaligned 0..3) x 50,000",
                lambda: stock.harness_bench_memcpy(buf_dst, buf_src, 2048, 50000),
                lambda: branch.harness_bench_memcpy(buf_dst, buf_src, 2048, 50000),
            ),
            (
                "BIG 6 30 FPS Audio VU render x 10,000 frames",
                lambda: stock.harness_bench_big6_vu(10000),
                lambda: branch.harness_bench_big6_vu(10000),
            ),
            (
                "LookPicker 10-axis Tune render x 10,000 frames",
                lambda: stock.harness_bench_lp_tune(10000),
                lambda: branch.harness_bench_lp_tune(10000),
            ),
            (
                "15-click LookPicker wheel burst (neutral ext) x 1,000",
                lambda: stock.harness_bench_wheel_burst(1000, 15),
                lambda: branch.harness_bench_wheel_burst(1000, 15),
            ),
            (
                "15-click LookPicker wheel burst (WB/Split-Tone active) x 1,000",
                lambda: stock.harness_bench_wheel_burst_toned(1000, 15),
                lambda: branch.harness_bench_wheel_burst_toned(1000, 15),
            ),
            (
                "2-file DCIM scan (dbl_scan_pair) x 5,000 scans",
                lambda: (stock.harness_setup_mock_dcim(2, 0), stock.harness_bench_dcim_scan(5000)),
                lambda: (branch.harness_setup_mock_dcim(2, 0), branch.harness_bench_dcim_scan(5000)),
            ),
            (
                "5,000-file DCIM scan (dbl_scan_pair) x 300 scans",
                lambda: (stock.harness_setup_mock_dcim(5000, 0), stock.harness_bench_dcim_scan(300)),
                lambda: (branch.harness_setup_mock_dcim(5000, 0), branch.harness_bench_dcim_scan(300)),
            ),
            (
                "Cold 4-view switch cycle (BIG6->LP->MENU->DBL) x 2,500",
                lambda: stock.harness_bench_cold_view_switch(2500),
                lambda: branch.harness_bench_cold_view_switch(2500),
            ),
        ]

        print("Interleaved Host C Benchmarks (median [min-max] ms):")
        for label, fs, fb in workloads:
            st, bt = _measure(fs, fb)
            sm = statistics.median(st)
            bm = statistics.median(bt)
            ratio = sm / bm if bm > 0 else 0.0
            print(
                f"  {label}:\n"
                f"    stock : {sm:.3f} ms [{min(st):.3f}-{max(st):.3f}]\n"
                f"    branch: {bm:.3f} ms [{min(bt):.3f}-{max(bt):.3f}]  -> {ratio:.2f}x"
            )


if __name__ == "__main__":
    if "--bench" in sys.argv:
        sys.argv.remove("--bench")
        _run_interleaved_benchmarks()
    unittest.main()
