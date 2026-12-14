/*
 * CineA7C v3 — Independent Cine LookPicker
 * - Full 18 built-in LUTs (zvc_looks_data.h) + Stock
 * - Full 6 real hardware ISP Tune axes (zvc_fl4_fw203.ko) with per-slot memory
 * - Full SD /ZVC/ (.BIN ZVLOOK01) hot-import with CRC32 validation (zvc_sd.h)
 * - Unified Cine Rounded-Corner GPU UI (matches CineMenu 100%)
 */
#include "cine_state.h"
#include "zvc_looks_data.h"
#include "zvc_sd.h"

_Static_assert(sizeof(struct zvc_sd_ctx) <= LP_SD_BUF_BYTES, "sd_buf too small");
#define APP_SD(a) ((struct zvc_sd_ctx *)(void *)(a)->sd_buf)

/* Floating Right Glass Rail geometry (leaves >57% unobstructed Live View on left) */
#define LP_X        368
#define LP_Y        14
#define LP_W        260
#define LP_H        452

#define LP_TAB_Y    58
#define LP_TAB_H    30
#define LP_TAB_W    74
#define LP_TAB_GAP  7

#define LP_ROW_X    (LP_X + 12)
#define LP_ROW_Y    98
#define LP_ROW_W    (LP_W - 24)
#define LP_ROW_H    44
#define LP_ROW_GAP  6

#define LP_SLD_Y    358
#define LP_SLD_H    28

#define LP_FOOT_Y   414
#define LP_FOOT_H   34

static const char kBuiltinNames[LP_TOTAL_ITEMS][24] = {
    "00  Stock (Off)",
    "01  Sony ST",
    "02  Sony PT",
    "03  Sony NT",
    "04  Sony VV",
    "05  Sony VV2",
    "06  Sony FL",
    "07  Sony IN",
    "08  Sony SH",
    "09  Provia STD",
    "10  Velvia VIV",
    "11  Astia SOFT",
    "12  Classic Chr",
    "13  Pro Neg Hi",
    "14  Pro Neg Std",
    "15  Classic Neg",
    "16  Eterna CINE",
    "17  GR Positive",
    "18  GR Negative"
};

static const char kParamNames[LP_NUM_PARAMS][16] = {
    "Contrast",
    "Highlight",
    "Shadow",
    "Fade",
    "Saturation",
    "Strength"
};

static int32_t zvc_write_reg(uint32_t fd, uint32_t arg1, uint32_t arg2) {
    return (int32_t)cine_sc3(4 /* __NR_write */, (long)fd, (long)arg1, (long)arg2);
}

static uint32_t zvc_pack_adj(const struct lp_slot_adj *a) {
    uint32_t con = (uint32_t)(cine_clamp((int32_t)a->contrast, -9, 9) + 9);
    uint32_t sat = (uint32_t)(cine_clamp((int32_t)a->saturation, -9, 9) + 9);
    uint32_t hi  = (uint32_t)(cine_clamp((int32_t)a->highlight, -9, 9) + 9);
    uint32_t shd = (uint32_t)(cine_clamp((int32_t)a->shadow, -9, 9) + 9);
    uint32_t fad = (uint32_t)cine_clamp((int32_t)a->fade, 0, 9);
    uint32_t st  = (uint32_t)cine_clamp((int32_t)a->strength10, 1, 10);
    return con | (sat << 5) | (hi << 10) | (shd << 15) | (fad << 20) | (st << 24);
}

static void lp_reset_adj(struct lp_slot_adj *a) {
    a->contrast   = 0;
    a->saturation = 0;
    a->highlight  = 0;
    a->shadow     = 0;
    a->fade       = 0u;
    a->strength10 = 10u;
    a->pad[0]     = 0u;
    a->pad[1]     = 0u;
}

static void lp_reset_all_adj(struct cine_app *app) {
    for (int i = 0; i < LP_TOTAL_ITEMS; i++) lp_reset_adj(&app->slot_adj[i]);
}

static void lp_load_builtin_names(struct cine_app *app) {
    for (int i = 0; i < LP_TOTAL_ITEMS; i++) {
        (void)cine_utf8_copy(app->look_names[i], 0, 32, kBuiltinNames[i], 31);
    }
}

static int lp_total_items(const struct cine_app *app) {
    int32_t cnt = (app->lp_active_count >= 1 && app->lp_active_count <= (int32_t)ZVC_LOOK_COUNT)
                      ? app->lp_active_count
                      : (int32_t)ZVC_LOOK_COUNT;
    return cnt + 1;
}

static int lp_adj_is_toned(const struct lp_slot_adj *a) {
    return a->contrast != 0 || a->saturation != 0 ||
           a->highlight != 0 || a->shadow != 0 || a->fade != 0u;
}

void cine_lp_update_status(struct cine_app *app) {
    char buf[16];
    int p = 0;
    if (app->lp_sel == 0) {
        p = cine_str_append(buf, p, 16, "Off");
    } else {
        const char *nm = app->look_names[app->lp_sel];
        const struct lp_slot_adj *a = &app->slot_adj[app->lp_sel];
        int pct = (int)a->strength10 * 10;
        int toned = lp_adj_is_toned(a);
        int sfx = 1 + (pct >= 100 ? 3 : 2) + 1 + (toned ? 1 : 0);
        int max_nm = 15 - sfx;
        if (max_nm < 1) max_nm = 1;
        p = cine_utf8_copy(buf, 0, 16, nm, max_nm);
        while (p > 0 && buf[p - 1] == ' ') p--;
        buf[p] = '\0';
        p = cine_str_append(buf, p, 16, " ");
        p = cine_uint_append(buf, p, 16, (uint32_t)pct);
        p = cine_str_append(buf, p, 16, "%");
        if (toned) p = cine_str_append(buf, p, 16, "*");
    }
    buf[p] = '\0';
    cine_memcpy(app->status_text, buf, 16u);
    app->status_magic = 0x46534c31u; /* "FSL1" */
}

static int32_t lp_ensure_catalog(struct cine_app *app) {
    int32_t max_slot = (app->lp_active_count >= 1 && app->lp_active_count <= (int32_t)ZVC_LOOK_COUNT)
                           ? app->lp_active_count : (int32_t)ZVC_LOOK_COUNT;
    int32_t sel = cine_clamp(app->lp_sel, 0, max_slot);
    uint32_t word = (sel == 0) ? ZVC_NEUTRAL_WORD : zvc_pack_adj(&app->slot_adj[sel]);

    if (zvc_write_reg(ZVC_FD_CATALOG, app->lp_cur_digest, ZVC_CATALOG_VERIFY) == 0) {
        int32_t rc = zvc_write_reg(ZVC_FD_APPLY, word, (uint32_t)sel);
        app->lp_catalog_ready = 1;
        app->lp_last_rc = rc;
        return rc;
    }

    int32_t rc = zvc_write_reg(ZVC_FD_CATALOG, 0u, ZVC_LOOK_COUNT);
    if (rc != 0) {
        /* If an older catalog was already loaded in RAM from a prior session, fallback cleanly */
        rc = zvc_write_reg(ZVC_FD_APPLY, ZVC_NEUTRAL_WORD, 0u);
        if (rc == 0) {
            app->lp_catalog_ready = 1;
            app->lp_last_rc = rc;
            return rc;
        }
        app->lp_last_rc = rc;
        return rc;
    }
    for (uint32_t i = 0u; i < ZVC_LOOK_COUNT; i++) {
        rc = zvc_write_reg(ZVC_FD_LOAD, (uint32_t)(uintptr_t)zvc_look_packets[i], ZVC_PKT_BYTES);
        if (rc != 0) { app->lp_last_rc = rc; return rc; }
    }
    rc = zvc_write_reg(ZVC_FD_CATALOG, ZVC_CATALOG_DIGEST, ZVC_CATALOG_COMMIT);
    if (rc == 0) {
        app->lp_catalog_ready = 1;
        app->lp_cur_digest = ZVC_CATALOG_DIGEST;
        app->lp_active_count = (int32_t)ZVC_LOOK_COUNT;
        app->lp_custom_pack = 0;
        rc = zvc_write_reg(ZVC_FD_APPLY, word, (uint32_t)sel);
    }
    app->lp_last_rc = rc;
    return rc;
}

int32_t cine_lp_apply_slot(struct cine_app *app, int32_t slot) {
    int32_t max_slot = (app->lp_active_count >= 1 && app->lp_active_count <= (int32_t)ZVC_LOOK_COUNT)
                           ? app->lp_active_count : (int32_t)ZVC_LOOK_COUNT;
    int32_t target = cine_clamp(slot, 0, max_slot);
    uint32_t word = (target == 0) ? ZVC_NEUTRAL_WORD : zvc_pack_adj(&app->slot_adj[target]);
    int32_t rc = zvc_write_reg(ZVC_FD_APPLY, word, (uint32_t)target);
    if (rc == -22 && !app->lp_catalog_ready) {
        rc = lp_ensure_catalog(app);
        if (rc == 0) rc = zvc_write_reg(ZVC_FD_APPLY, word, (uint32_t)target);
    }
    app->lp_last_rc = rc;
    return rc;
}

__attribute__((noinline))
static int32_t lp_hot_swap_catalog(struct cine_app *app, const uint8_t *bundle_buf,
                                   uint32_t count, uint32_t new_digest) {
    int32_t is_hot = (app->lp_catalog_ready &&
                      zvc_write_reg(ZVC_FD_CATALOG, app->lp_cur_digest, ZVC_CATALOG_VERIFY) == 0);
    if (is_hot) {
        int32_t rc = zvc_write_reg(ZVC_FD_CATALOG, app->lp_cur_digest, 0x200u + count);
        if (rc != 0) return rc;
        for (uint32_t i = 0u; i < count; i++) {
            const uint8_t *pkt_ptr;
            if (bundle_buf) {
                const uint8_t *rec = bundle_buf + ZVC_BUNDLE_HDR_BYTES + i * ZVC_BUNDLE_REC_BYTES;
                zvc_bundle_build_pkt(rec, i, app->pkt_buf);
                pkt_ptr = app->pkt_buf;
            } else {
                pkt_ptr = zvc_look_packets[i];
            }
            rc = zvc_write_reg(ZVC_FD_LOAD, (uint32_t)(uintptr_t)pkt_ptr, ZVC_PKT_BYTES);
            if (rc != 0) {
                (void)zvc_write_reg(ZVC_FD_CATALOG, 0u, ZVC_CATALOG_ABORT);
                return rc;
            }
        }
        rc = zvc_write_reg(ZVC_FD_CATALOG, ZVC_NEUTRAL_WORD, 0x240u);
        if (rc != 0) { (void)zvc_write_reg(ZVC_FD_CATALOG, 0u, ZVC_CATALOG_ABORT); return rc; }
        rc = zvc_write_reg(ZVC_FD_CATALOG, new_digest, 0x260u);
        if (rc != 0) { (void)zvc_write_reg(ZVC_FD_CATALOG, 0u, ZVC_CATALOG_ABORT); return rc; }
        return 0;
    }

    int32_t rc = zvc_write_reg(ZVC_FD_CATALOG, 0u, count);
    if (rc != 0) return rc;
    for (uint32_t i = 0u; i < count; i++) {
        const uint8_t *pkt_ptr;
        if (bundle_buf) {
            const uint8_t *rec = bundle_buf + ZVC_BUNDLE_HDR_BYTES + i * ZVC_BUNDLE_REC_BYTES;
            zvc_bundle_build_pkt(rec, i, app->pkt_buf);
            pkt_ptr = app->pkt_buf;
        } else {
            pkt_ptr = zvc_look_packets[i];
        }
        rc = zvc_write_reg(ZVC_FD_LOAD, (uint32_t)(uintptr_t)pkt_ptr, ZVC_PKT_BYTES);
        if (rc != 0) return rc;
    }
    rc = zvc_write_reg(ZVC_FD_CATALOG, new_digest, ZVC_CATALOG_COMMIT);
    if (rc != 0) return rc;
    return zvc_write_reg(ZVC_FD_APPLY, ZVC_NEUTRAL_WORD, 0u);
}

static void lp_sync_scroll(struct cine_app *app) {
    int total = lp_total_items(app);
    int max_scroll = (total > LP_ROWS) ? (total - LP_ROWS) : 0;
    if (app->lp_cursor < app->lp_scroll) app->lp_scroll = app->lp_cursor;
    if (app->lp_cursor >= app->lp_scroll + LP_ROWS) app->lp_scroll = app->lp_cursor - LP_ROWS + 1;
    app->lp_scroll = cine_clamp(app->lp_scroll, 0, max_scroll);
}

static void lp_sync_tune_scroll(struct cine_app *app) {
    if (app->lp_tune_idx < app->lp_tune_scroll) app->lp_tune_scroll = app->lp_tune_idx;
    if (app->lp_tune_idx >= app->lp_tune_scroll + LP_ROWS) app->lp_tune_scroll = app->lp_tune_idx - LP_ROWS + 1;
    app->lp_tune_scroll = cine_clamp(app->lp_tune_scroll, 0, LP_NUM_PARAMS - LP_ROWS);
}

static void lp_sync_pack_scroll(struct cine_app *app) {
    int total = 1 + APP_SD(app)->pack_count;
    int max_scroll = (total > LP_ROWS) ? (total - LP_ROWS) : 0;
    if (app->lp_pack_cursor < app->lp_pack_scroll) app->lp_pack_scroll = app->lp_pack_cursor;
    if (app->lp_pack_cursor >= app->lp_pack_scroll + LP_ROWS) app->lp_pack_scroll = app->lp_pack_cursor - LP_ROWS + 1;
    app->lp_pack_scroll = cine_clamp(app->lp_pack_scroll, 0, max_scroll);
}

static void lp_select_slot(struct cine_app *app, int32_t slot) {
    int total = lp_total_items(app);
    slot = cine_clamp(slot, 0, total - 1);
    app->lp_ab_orig = 0;
    app->lp_cursor = slot;
    app->lp_sel = slot;
    if (slot > 0) app->lp_last_sel = slot;
    lp_sync_scroll(app);
    (void)cine_lp_apply_slot(app, slot);
    cine_lp_update_status(app);
    app->dirty = 1u;
}

static int32_t lp_get_param(const struct lp_slot_adj *a, int idx) {
    if (idx == PAR_CONTRAST)   return (int32_t)a->contrast;
    if (idx == PAR_HIGHLIGHT)  return (int32_t)a->highlight;
    if (idx == PAR_SHADOW)     return (int32_t)a->shadow;
    if (idx == PAR_FADE)       return (int32_t)a->fade;
    if (idx == PAR_SATURATION) return (int32_t)a->saturation;
    return (int32_t)a->strength10;
}

static void lp_set_param(struct cine_app *app, int idx, int32_t val) {
    int32_t slot = (app->lp_sel > 0) ? app->lp_sel : app->lp_last_sel;
    if (slot < 1 || slot > app->lp_active_count) slot = 1;
    app->lp_sel = slot;
    app->lp_cursor = slot;
    app->lp_ab_orig = 0;
    struct lp_slot_adj *a = &app->slot_adj[slot];
    if (idx == PAR_CONTRAST)        a->contrast   = (int8_t)cine_clamp(val, -9, 9);
    else if (idx == PAR_HIGHLIGHT)  a->highlight  = (int8_t)cine_clamp(val, -9, 9);
    else if (idx == PAR_SHADOW)     a->shadow     = (int8_t)cine_clamp(val, -9, 9);
    else if (idx == PAR_FADE)       a->fade       = (uint8_t)cine_clamp(val, 0, 9);
    else if (idx == PAR_SATURATION) a->saturation = (int8_t)cine_clamp(val, -9, 9);
    else                            a->strength10 = (uint8_t)cine_clamp(val, 1, 10);
    (void)cine_lp_apply_slot(app, slot);
    cine_lp_update_status(app);
    app->dirty = 1u;
}

void cine_lp_reset_active_adj(struct cine_app *app) {
    int32_t slot = (app->lp_sel > 0) ? app->lp_sel : app->lp_last_sel;
    if (slot < 1 || slot > app->lp_active_count) slot = 1;
    app->lp_ab_orig = 0;
    app->lp_sel = slot;
    app->lp_cursor = slot;
    lp_reset_adj(&app->slot_adj[slot]);
    (void)cine_lp_apply_slot(app, slot);
    cine_lp_update_status(app);
    app->dirty = 1u;
}

static void lp_toggle_ab(struct cine_app *app) {
    if (app->lp_ab_orig) {
        app->lp_ab_orig = 0;
        if (app->lp_sel == 0 && app->lp_last_sel > 0) app->lp_sel = app->lp_last_sel;
        (void)cine_lp_apply_slot(app, app->lp_sel);
    } else {
        if (app->lp_sel > 0) app->lp_last_sel = app->lp_sel;
        app->lp_ab_orig = 1;
        (void)cine_lp_apply_slot(app, 0);
    }
    app->dirty = 1u;
}

static void lp_enter_import(struct cine_app *app) {
    app->lp_tab = LP_TAB_IMPORT;
    (void)zvc_sd_scan(APP_SD(app));
    if (app->lp_pack_cursor > APP_SD(app)->pack_count) app->lp_pack_cursor = APP_SD(app)->pack_count;
    lp_sync_pack_scroll(app);
    if (APP_SD(app)->pack_count > 0) {
        int p = cine_str_append(app->pack_banner, 0, 36, "Found ");
        p = cine_uint_append(app->pack_banner, p, 36, (uint32_t)APP_SD(app)->pack_count);
        (void)cine_str_append(app->pack_banner, p, 36, " .BIN in /ZVC/");
    } else {
        (void)cine_str_append(app->pack_banner, 0, 36, "No .BIN in /ZVC/");
    }
    app->dirty = 1u;
}

__attribute__((noinline))
static void lp_import_pack(struct cine_app *app, int32_t pack_idx) {
    if (pack_idx <= 0) {
        int32_t rc = lp_hot_swap_catalog(app, 0, ZVC_LOOK_COUNT, ZVC_CATALOG_DIGEST);
        if (rc != 0) {
            (void)cine_str_append(app->pack_banner, 0, 36, rc == -12 ? "Swap limit hit" : "Restore failed");
            app->dirty = 1u;
            return;
        }
        app->lp_catalog_ready = 1;
        app->lp_cur_digest = ZVC_CATALOG_DIGEST;
        app->lp_active_count = (int32_t)ZVC_LOOK_COUNT;
        app->lp_custom_pack = 0;
        app->lp_pack_applied = 0;
        lp_load_builtin_names(app);
        lp_reset_all_adj(app);
        app->lp_ab_orig = 0;
        app->lp_sel = app->lp_cursor = 0;
        app->lp_last_sel = 1;
        app->lp_scroll = 0;
        app->lp_tab = LP_TAB_LOOKS;
        (void)cine_str_append(app->pack_banner, 0, 36, "Restored 18 built-in");
        cine_lp_update_status(app);
        app->dirty = 1u;
        return;
    }

    if (pack_idx > APP_SD(app)->pack_count) return;
    uint8_t *buf = (uint8_t *)zsd_mmap_anon(65536u);
    if (!buf) {
        (void)cine_str_append(app->pack_banner, 0, 36, "Out of memory");
        app->dirty = 1u;
        return;
    }
    uint32_t blen = 0u, cnt = 0u, fcrc = 0u;
    int rrc = zvc_sd_read_pack(APP_SD(app), pack_idx - 1, buf, ZVC_BUNDLE_MAX_BYTES, &blen);
    if (rrc != 0) {
        zsd_munmap_anon(buf, 65536u);
        (void)cine_str_append(app->pack_banner, 0, 36, "SD read failed");
        app->dirty = 1u;
        return;
    }
    int vrc = zvc_bundle_validate(buf, blen, &cnt, &fcrc);
    if (vrc != 0) {
        zsd_munmap_anon(buf, 65536u);
        (void)cine_str_append(app->pack_banner, 0, 36,
            (vrc == ZSD_ERR_CRC_FILE || vrc == ZSD_ERR_CRC_REC) ? "CRC mismatch" : "Invalid .BIN");
        app->dirty = 1u;
        return;
    }
    int32_t hrc = lp_hot_swap_catalog(app, buf, cnt, fcrc);
    if (hrc != 0) {
        zsd_munmap_anon(buf, 65536u);
        (void)cine_str_append(app->pack_banner, 0, 36, hrc == -12 ? "Swap limit hit" : "Kernel load err");
        app->dirty = 1u;
        return;
    }

    (void)cine_utf8_copy(app->look_names[0], 0, 32, "00  Stock (Off)", 31);
    for (uint32_t i = 0u; i < cnt; i++) {
        const uint8_t *rec = buf + ZVC_BUNDLE_HDR_BYTES + i * ZVC_BUNDLE_REC_BYTES;
        const char *rname = (const char *)(rec + 32u);
        if (!rname[0]) rname = (const char *)rec;
        (void)cine_utf8_copy(app->look_names[i + 1u], 0, 32, rname, 31);
    }
    zsd_munmap_anon(buf, 65536u);

    app->lp_catalog_ready = 1;
    app->lp_cur_digest = fcrc;
    app->lp_active_count = (int32_t)cnt;
    app->lp_custom_pack = 1;
    app->lp_pack_applied = pack_idx;
    lp_reset_all_adj(app);
    app->lp_ab_orig = 0;
    app->lp_sel = app->lp_cursor = (cnt > 0u) ? 1 : 0;
    app->lp_last_sel = (cnt > 0u) ? 1 : 0;
    app->lp_scroll = 0;
    (void)cine_lp_apply_slot(app, app->lp_sel);
    app->lp_tab = LP_TAB_LOOKS;
    (void)cine_str_append(app->pack_banner, 0, 36, "Imported SD pack OK");
    cine_lp_update_status(app);
    app->dirty = 1u;
}

void cine_lp_init(struct cine_app *app) {
    lp_reset_all_adj(app);
    lp_load_builtin_names(app);
    app->lp_active_count = (int32_t)ZVC_LOOK_COUNT;
    app->lp_cur_digest = ZVC_CATALOG_DIGEST;
    app->lp_tab = LP_TAB_LOOKS;
    app->lp_focus_col = 1;
    app->lp_cursor = 0;
    app->lp_sel = 0;
    app->lp_last_sel = 1;
    app->lp_scroll = 0;
    app->lp_ab_orig = 0;
    app->lp_tune_idx = 0;
    app->lp_tune_scroll = 0;
    app->lp_pack_cursor = 0;
    app->lp_pack_scroll = 0;
    app->lp_pack_applied = 0;
    app->lp_custom_pack = 0;
    (void)cine_str_append(app->pack_banner, 0, 36, "SD /ZVC/*.BIN");
    cine_lp_update_status(app);
}

void cine_lp_open(struct cine_app *app) {
    app->active_view = CINE_VIEW_PICKER;
    app->lp_tab = LP_TAB_LOOKS;
    app->lp_ab_orig = 0;
    app->lp_cursor = app->lp_sel;
    lp_sync_scroll(app);
    (void)lp_ensure_catalog(app);
    app->dirty = 1u;
}

void cine_lp_handle_key(struct cine_app *app, uint32_t key) {
    if (key == KEY_MENU_PRESS) {
        if (app->lp_tab != LP_TAB_LOOKS) {
            app->lp_tab = LP_TAB_LOOKS;
            lp_sync_scroll(app);
            app->dirty = 1u;
        } else {
            app->active_view = CINE_VIEW_NONE;
            app->dirty = 1u;
        }
        return;
    }

    if (app->lp_tab == LP_TAB_LOOKS) {
        int total = lp_total_items(app);
        if (key == KEY_UP_PRESS || key == KEY_WHEEL_CCW) {
            lp_select_slot(app, (app->lp_cursor + total - 1) % total);
        } else if (key == KEY_DOWN_PRESS || key == KEY_WHEEL_CW) {
            lp_select_slot(app, (app->lp_cursor + 1) % total);
        } else if (key == KEY_LEFT_PRESS) {
            if (app->lp_sel > 0) {
                int cur = (int)app->slot_adj[app->lp_sel].strength10;
                lp_set_param(app, PAR_STRENGTH, cur - 1);
            }
        } else if (key == KEY_RIGHT_PRESS) {
            if (app->lp_sel > 0) {
                int cur = (int)app->slot_adj[app->lp_sel].strength10;
                lp_set_param(app, PAR_STRENGTH, cur + 1);
            } else {
                lp_enter_import(app);
            }
        } else if (key == KEY_ENTER_PRESS) {
            if (app->lp_sel > 0) {
                app->lp_tab = LP_TAB_TUNE;
                lp_sync_tune_scroll(app);
                app->dirty = 1u;
            } else {
                lp_enter_import(app);
            }
        }
    } else if (app->lp_tab == LP_TAB_TUNE) {
        int32_t slot = (app->lp_sel > 0) ? app->lp_sel : app->lp_last_sel;
        if (slot < 1) slot = 1;
        if (key == KEY_UP_PRESS || key == KEY_WHEEL_CCW) {
            app->lp_tune_idx = (app->lp_tune_idx + LP_NUM_PARAMS - 1) % LP_NUM_PARAMS;
            lp_sync_tune_scroll(app);
            app->dirty = 1u;
        } else if (key == KEY_DOWN_PRESS || key == KEY_WHEEL_CW) {
            app->lp_tune_idx = (app->lp_tune_idx + 1) % LP_NUM_PARAMS;
            lp_sync_tune_scroll(app);
            app->dirty = 1u;
        } else if (key == KEY_LEFT_PRESS) {
            int cur = lp_get_param(&app->slot_adj[slot], app->lp_tune_idx);
            lp_set_param(app, app->lp_tune_idx, cur - 1);
        } else if (key == KEY_RIGHT_PRESS) {
            int cur = lp_get_param(&app->slot_adj[slot], app->lp_tune_idx);
            lp_set_param(app, app->lp_tune_idx, cur + 1);
        } else if (key == KEY_ENTER_PRESS) {
            app->active_view = CINE_VIEW_NONE;
            app->dirty = 1u;
        }
    } else {
        /* LP_TAB_IMPORT */
        int total = 1 + APP_SD(app)->pack_count;
        if (key == KEY_UP_PRESS || key == KEY_WHEEL_CCW) {
            app->lp_pack_cursor = (app->lp_pack_cursor + total - 1) % total;
            lp_sync_pack_scroll(app);
            app->dirty = 1u;
        } else if (key == KEY_DOWN_PRESS || key == KEY_WHEEL_CW) {
            app->lp_pack_cursor = (app->lp_pack_cursor + 1) % total;
            lp_sync_pack_scroll(app);
            app->dirty = 1u;
        } else if (key == KEY_RIGHT_PRESS) {
            lp_enter_import(app); /* Rescan SD */
        } else if (key == KEY_LEFT_PRESS) {
            app->lp_tab = LP_TAB_LOOKS;
            app->dirty = 1u;
        } else if (key == KEY_ENTER_PRESS) {
            lp_import_pack(app, app->lp_pack_cursor);
        }
    }
}

void cine_lp_handle_touch(struct cine_app *app, int x, int y, int pressed) {
    if (!pressed) return;

    /* Tapping unobstructed Live View on the left toggles A/B comparison */
    if (x < LP_X - 8) {
        if (ui_in_rect(x, y, 12, 14, 210, 32)) {
            lp_toggle_ab(app);
        } else {
            app->active_view = CINE_VIEW_NONE;
            app->dirty = 1u;
        }
        return;
    }

    /* Top 3 Tabs: LOOKS / TUNE / IMPORT */
    for (int t = 0; t < LP_TAB_COUNT; t++) {
        int tx = LP_X + 12 + t * (LP_TAB_W + LP_TAB_GAP);
        if (ui_in_rect(x, y, tx, LP_TAB_Y, LP_TAB_W, LP_TAB_H)) {
            if (t == LP_TAB_IMPORT) {
                lp_enter_import(app);
            } else {
                if (t == LP_TAB_TUNE && app->lp_sel == 0 && app->lp_last_sel > 0) {
                    lp_select_slot(app, app->lp_last_sel);
                }
                app->lp_tab = t;
                app->dirty = 1u;
            }
            return;
        }
    }

    /* 5 visible rows */
    for (int r = 0; r < LP_ROWS; r++) {
        int ry = LP_ROW_Y + r * (LP_ROW_H + LP_ROW_GAP);
        if (ui_in_rect(x, y, LP_ROW_X, ry, LP_ROW_W, LP_ROW_H)) {
            if (app->lp_tab == LP_TAB_LOOKS) {
                int idx = app->lp_scroll + r;
                if (idx < lp_total_items(app)) lp_select_slot(app, idx);
            } else if (app->lp_tab == LP_TAB_TUNE) {
                int idx = app->lp_tune_scroll + r;
                if (idx < LP_NUM_PARAMS) {
                    app->lp_tune_idx = idx;
                    app->dirty = 1u;
                }
            } else {
                int idx = app->lp_pack_scroll + r;
                if (idx < (1 + APP_SD(app)->pack_count)) {
                    if (app->lp_pack_cursor == idx) {
                        lp_import_pack(app, idx);
                    } else {
                        app->lp_pack_cursor = idx;
                        app->dirty = 1u;
                    }
                }
            }
            return;
        }
    }

    /* Slider [-] [track] [+] */
    if (app->lp_tab != LP_TAB_IMPORT && ui_in_rect(x, y, LP_ROW_X, LP_SLD_Y, LP_ROW_W, LP_SLD_H + 14)) {
        int param = (app->lp_tab == LP_TAB_TUNE) ? app->lp_tune_idx : PAR_STRENGTH;
        int32_t slot = (app->lp_sel > 0) ? app->lp_sel : app->lp_last_sel;
        if (slot < 1) slot = 1;
        int cur = lp_get_param(&app->slot_adj[slot], param);
        if (x < LP_ROW_X + 38) {
            lp_set_param(app, param, cur - 1);
        } else if (x > LP_ROW_X + LP_ROW_W - 38) {
            lp_set_param(app, param, cur + 1);
        } else {
            /* Direct track tap */
            int tx0 = LP_ROW_X + 42;
            int tw  = LP_ROW_W - 84;
            int rel = cine_clamp(x - tx0, 0, tw);
            if (param == PAR_STRENGTH) {
                lp_set_param(app, param, 1 + (rel * 9) / tw);
            } else if (param == PAR_FADE) {
                lp_set_param(app, param, (rel * 9) / tw);
            } else {
                lp_set_param(app, param, -9 + (rel * 18) / tw);
            }
        }
        return;
    }

    /* Footer 3 buttons: [MODE/RESET/SCAN]  [A/B]  [DONE] */
    if (ui_in_rect(x, y, LP_ROW_X, LP_FOOT_Y, LP_ROW_W, LP_FOOT_H)) {
        int bw = (LP_ROW_W - 12) / 3;
        if (x < LP_ROW_X + bw) {
            if (app->lp_tab == LP_TAB_LOOKS) {
                if (app->lp_sel == 0 && app->lp_last_sel > 0) lp_select_slot(app, app->lp_last_sel);
                app->lp_tab = LP_TAB_TUNE;
                app->dirty = 1u;
            } else if (app->lp_tab == LP_TAB_TUNE) {
                cine_lp_reset_active_adj(app);
            } else {
                lp_enter_import(app);
            }
        } else if (x < LP_ROW_X + 2 * bw + 6) {
            lp_toggle_ab(app);
        } else {
            app->active_view = CINE_VIEW_NONE;
            app->dirty = 1u;
        }
    }
}

void cine_lp_render(struct cine_app *app) {
    struct ui_ctx *ui = &app->ui;
    ui_begin_frame(ui);

    /* 1. Top-Left Floating Live Badge Capsule (unobstructed Live View!) */
    ui_rounded_pill(ui, 12, 14, 210, 32, CINE_COL_BG_GLASS);
    ui_rounded_pill(ui, 18, 22, 8, 16,
                    app->lp_ab_orig ? CINE_COL_RED : (app->lp_sel > 0 ? CINE_COL_AMBER : CINE_COL_TEXT_DIM));
    char badge[40];
    int bp = 0;
    if (app->lp_ab_orig) {
        bp = cine_str_append(badge, bp, 40, "A/B: ORIGINAL");
    } else if (app->lp_sel == 0) {
        bp = cine_str_append(badge, bp, 40, "STOCK (OFF)");
    } else {
        bp = cine_utf8_copy(badge, bp, 40, app->look_names[app->lp_sel], 16);
        bp = cine_str_append(badge, bp, 40, " ");
        bp = cine_uint_append(badge, bp, 40, (uint32_t)app->slot_adj[app->lp_sel].strength10 * 10u);
        bp = cine_str_append(badge, bp, 40, "%");
    }
    ui_text(ui, 32, 14, 184, 32, badge, CINE_COL_TEXT_WHITE, HALIGN_LEFT, 0.72f);

    /* 2. Right Floating Rounded Glass Rail (Identical Cine Style to CineMenu) */
    ui_rounded_box(ui, LP_X, LP_Y, LP_W, LP_H, CINE_COL_BG_GLASS, CINE_COL_BORDER);

    /* Header */
    ui_rounded_pill(ui, LP_X + 12, LP_Y + 12, 5, 18, CINE_COL_AMBER);
    ui_text(ui, LP_X + 24, LP_Y + 8, 150, 26, "CINE LOOKS",
            CINE_COL_TEXT_WHITE, HALIGN_LEFT, 0.80f);

    char cnt_str[16];
    int cp = 0;
    if (app->lp_tab == LP_TAB_LOOKS) {
        cp = cine_uint_append(cnt_str, cp, 16, (uint32_t)app->lp_cursor);
        cp = cine_str_append(cnt_str, cp, 16, "/");
        cp = cine_uint_append(cnt_str, cp, 16, (uint32_t)app->lp_active_count);
    } else if (app->lp_tab == LP_TAB_TUNE) {
        cp = cine_str_append(cnt_str, cp, 16, "6-AXIS");
    } else {
        cp = cine_str_append(cnt_str, cp, 16, "SD /ZVC");
    }
    ui_text(ui, LP_X + 172, LP_Y + 8, 76, 26, cnt_str,
            CINE_COL_AMBER, HALIGN_RIGHT, 0.72f);

    /* 3 Rounded Tabs: LOOKS / TUNE / IMPORT */
    static const char kTabs[LP_TAB_COUNT][12] = { "LOOKS", "TUNE", "IMPORT" };
    for (int t = 0; t < LP_TAB_COUNT; t++) {
        int tx = LP_X + 12 + t * (LP_TAB_W + LP_TAB_GAP);
        int active = (app->lp_tab == t);
        ui_rounded_pill(ui, tx, LP_TAB_Y, LP_TAB_W, LP_TAB_H,
                        active ? CINE_COL_AMBER : CINE_COL_BG_CARD);
        ui_text(ui, tx, LP_TAB_Y, LP_TAB_W, LP_TAB_H, kTabs[t],
                active ? CINE_COL_TEXT_DARK : CINE_COL_TEXT_DIM, HALIGN_CENTER, 0.70f);
    }

    /* 5-Row Content Viewport */
    if (app->lp_tab == LP_TAB_LOOKS) {
        int total = lp_total_items(app);
        for (int r = 0; r < LP_ROWS; r++) {
            int idx = app->lp_scroll + r;
            if (idx >= total) break;
            int ry = LP_ROW_Y + r * (LP_ROW_H + LP_ROW_GAP);
            int focused = (idx == app->lp_cursor);
            ui_rounded_pill(ui, LP_ROW_X, ry, LP_ROW_W, LP_ROW_H,
                            focused ? CINE_COL_AMBER : CINE_COL_BG_CARD);
            ui_text(ui, LP_ROW_X + 10, ry, LP_ROW_W - 20, LP_ROW_H,
                    app->look_names[idx],
                    focused ? CINE_COL_TEXT_DARK : CINE_COL_TEXT_WHITE,
                    HALIGN_LEFT, 0.74f);
        }
    } else if (app->lp_tab == LP_TAB_TUNE) {
        int32_t slot = (app->lp_sel > 0) ? app->lp_sel : app->lp_last_sel;
        if (slot < 1) slot = 1;
        for (int r = 0; r < LP_ROWS; r++) {
            int pidx = app->lp_tune_scroll + r;
            if (pidx >= LP_NUM_PARAMS) break;
            int ry = LP_ROW_Y + r * (LP_ROW_H + LP_ROW_GAP);
            int focused = (pidx == app->lp_tune_idx);
            ui_rounded_pill(ui, LP_ROW_X, ry, LP_ROW_W, LP_ROW_H,
                            focused ? CINE_COL_AMBER : CINE_COL_BG_CARD);
            ui_text(ui, LP_ROW_X + 10, ry, 140, LP_ROW_H, kParamNames[pidx],
                    focused ? CINE_COL_TEXT_DARK : CINE_COL_TEXT_WHITE, HALIGN_LEFT, 0.74f);

            char vbuf[16];
            int vp = 0;
            int32_t v = lp_get_param(&app->slot_adj[slot], pidx);
            if (pidx == PAR_STRENGTH) {
                vp = cine_uint_append(vbuf, vp, 16, (uint32_t)v * 10u);
                vp = cine_str_append(vbuf, vp, 16, "%");
            } else if (pidx == PAR_FADE) {
                vp = cine_uint_append(vbuf, vp, 16, (uint32_t)v);
            } else {
                vp = cine_signed_append(vbuf, vp, 16, v);
            }
            ui_text(ui, LP_ROW_X + 150, ry, LP_ROW_W - 160, LP_ROW_H, vbuf,
                    focused ? CINE_COL_TEXT_DARK : CINE_COL_AMBER, HALIGN_RIGHT, 0.74f);
        }
    } else {
        /* LP_TAB_IMPORT */
        int total = 1 + APP_SD(app)->pack_count;
        for (int r = 0; r < LP_ROWS; r++) {
            int idx = app->lp_pack_scroll + r;
            if (idx >= total) break;
            int ry = LP_ROW_Y + r * (LP_ROW_H + LP_ROW_GAP);
            int focused = (idx == app->lp_pack_cursor);
            ui_rounded_pill(ui, LP_ROW_X, ry, LP_ROW_W, LP_ROW_H,
                            focused ? CINE_COL_AMBER : CINE_COL_BG_CARD);
            const char *pname = (idx == 0) ? "Built-in 18 LUTs"
                                           : APP_SD(app)->packs[idx - 1].name;
            ui_text(ui, LP_ROW_X + 10, ry, LP_ROW_W - 20, LP_ROW_H, pname,
                    focused ? CINE_COL_TEXT_DARK : CINE_COL_TEXT_WHITE, HALIGN_LEFT, 0.72f);
        }
    }

    /* Slider / Banner Area */
    if (app->lp_tab == LP_TAB_IMPORT) {
        ui_rounded_pill(ui, LP_ROW_X, LP_SLD_Y, LP_ROW_W, 38, CINE_COL_BG_DARK);
        ui_text(ui, LP_ROW_X + 8, LP_SLD_Y, LP_ROW_W - 16, 38, app->pack_banner,
                CINE_COL_AMBER, HALIGN_CENTER, 0.68f);
    } else {
        int param = (app->lp_tab == LP_TAB_TUNE) ? app->lp_tune_idx : PAR_STRENGTH;
        int32_t slot = (app->lp_sel > 0) ? app->lp_sel : app->lp_last_sel;
        if (slot < 1) slot = 1;
        int val = lp_get_param(&app->slot_adj[slot], param);
        int min_v = (param == PAR_STRENGTH) ? 1 : ((param == PAR_FADE) ? 0 : -9);
        int max_v = (param == PAR_STRENGTH) ? 10 : 9;
        int bipolar = (min_v < 0);

        ui_rounded_pill(ui, LP_ROW_X, LP_SLD_Y, 32, LP_SLD_H, CINE_COL_BG_CARD);
        ui_text(ui, LP_ROW_X, LP_SLD_Y, 32, LP_SLD_H, "-", CINE_COL_TEXT_WHITE, HALIGN_CENTER, 0.85f);

        ui_slider(ui, LP_ROW_X + 40, LP_SLD_Y + 8, LP_ROW_W - 80, 12,
                  val, min_v, max_v, bipolar, (app->lp_sel > 0));

        ui_rounded_pill(ui, LP_ROW_X + LP_ROW_W - 32, LP_SLD_Y, 32, LP_SLD_H, CINE_COL_BG_CARD);
        ui_text(ui, LP_ROW_X + LP_ROW_W - 32, LP_SLD_Y, 32, LP_SLD_H, "+",
                CINE_COL_TEXT_WHITE, HALIGN_CENTER, 0.85f);
    }

    /* Footer 3 Rounded Action Pills */
    int bw = (LP_ROW_W - 12) / 3;
    const char *f0 = (app->lp_tab == LP_TAB_LOOKS) ? "TUNE"
                   : (app->lp_tab == LP_TAB_TUNE)  ? "RESET" : "SCAN";
    ui_rounded_pill(ui, LP_ROW_X, LP_FOOT_Y, bw, LP_FOOT_H, CINE_COL_BG_CARD);
    ui_text(ui, LP_ROW_X, LP_FOOT_Y, bw, LP_FOOT_H, f0, CINE_COL_TEXT_WHITE, HALIGN_CENTER, 0.70f);

    ui_rounded_pill(ui, LP_ROW_X + bw + 6, LP_FOOT_Y, bw, LP_FOOT_H,
                    app->lp_ab_orig ? CINE_COL_RED : CINE_COL_BG_CARD);
    ui_text(ui, LP_ROW_X + bw + 6, LP_FOOT_Y, bw, LP_FOOT_H, "A/B",
            CINE_COL_TEXT_WHITE, HALIGN_CENTER, 0.70f);

    ui_rounded_pill(ui, LP_ROW_X + 2 * (bw + 6), LP_FOOT_Y, bw, LP_FOOT_H, CINE_COL_AMBER);
    ui_text(ui, LP_ROW_X + 2 * (bw + 6), LP_FOOT_Y, bw, LP_FOOT_H, "DONE",
            CINE_COL_TEXT_DARK, HALIGN_CENTER, 0.72f);

    ui_end_frame(ui);
    ui_set_visible(ui, 1);
}
