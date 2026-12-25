/*
 * CineA7C v3 — Independent 4-Tab Cinema Menu + Full ARRI/FX/BMD HUD + FX BIG 6
 * - Floating rounded-corner dialog (does NOT replace Sony stock Menu)
 * - Strict 2-column A7C navigation: Left = 4 vertical tabs, Right = 4 Items
 * - Full Cinema HUD (Top + Bottom telemetry bars, L-brackets, Matte, Tally)
 * - Full-screen Sony FX BIG 6 status view
 */
#include "cine_state.h"

/* Floating dialog geometry (640x480 OSD) */
#define CM_X        52
#define CM_Y        50
#define CM_W        536
#define CM_H        380

#define CM_TAB_X    68
#define CM_TAB_Y    108
#define CM_TAB_W    134
#define CM_TAB_H    42
#define CM_TAB_GAP  7

#define CM_ITEM_X   216
#define CM_ITEM_Y   110
#define CM_ITEM_W   356
#define CM_ITEM_H   52
#define CM_ITEM_GAP 10
#define CM_ITEMS_PER_TAB 4

#define CM_CLOSE_X  (CM_X + CM_W - 44)
#define CM_CLOSE_Y  (CM_Y + 12)
#define CM_CLOSE_W  30
#define CM_CLOSE_H  28

static const unsigned char CINE_COL_MATTE[4] = { 0, 0, 0, 140 };

#undef cine_big6_render
#undef cine_hud_render
void cine_big6_render(struct cine_app *app);
void cine_hud_render(struct cine_app *app);

#define OSD_UI_HAS_SHADOW (sizeof(struct ui_ctx) >= 76800u)
#define OSD_MODE_NONE     0x00u
#define OSD_MODE_BIG6     0xB6u
#define OSD_MODE_HUD      0x5Du

struct osd_live_cache {
    int32_t  tel_rec_sec;
    int32_t  tel_shutter_num;
    int32_t  tel_shutter_den;
    int32_t  tel_fnum100;
    int32_t  tel_iso;
    int32_t  tel_wb_kelvin;
    int32_t  tel_batt;
    int32_t  dbl_pct;
    uint16_t hud_topo;
    uint16_t vu_mask[2];
    int16_t  pill_fw;
    uint8_t  mode;
    uint8_t  exp_panels;
    uint8_t  exp_labels;
    uint8_t  focus_band;
    int8_t   focus_idx;
    int8_t   venc_br;
    uint8_t  venc_422_on;
    int8_t   rec_lock;
    uint8_t  iso_auto;
    int8_t   wb_mode;
    uint8_t  is_rec;
    uint8_t  mov_fmt;
    uint8_t  mov_fps;
    uint8_t  mov_ntsc;
    uint8_t  row2_br;
    uint8_t  row2_422;
    uint8_t  look_active;
    uint8_t  lock_bits;
    uint8_t  pill_sub;
    uint8_t  pad0;
    char     look_str[16];
    char     pill_name[36];
};

_Static_assert(sizeof(struct osd_live_cache) <= 128,
               "struct osd_live_cache exceeds 128-byte osd_live_cache budget");
_Static_assert((sizeof(struct osd_live_cache) & 3u) == 0u,
               "struct osd_live_cache must be 4-byte multiple");
_Static_assert(sizeof(struct osd_live_cache) <= sizeof(((struct cine_app *)0)->osd_live_cache),
               "app->osd_live_cache buffer too small");

static const unsigned char kOsdColPureBlk[4] = {   0,   0,   0, 255 };
static const unsigned char kOsdColFx6Dim[4]  = { 196, 200, 206, 255 };
static const unsigned char kOsdColNeonGrn[4] = {  64, 232,  96, 255 };
static const unsigned char kOsdColVuOff[4]   = {  24,  24,  26, 255 };

static const char kOsdVencBr[3][6] = { "STOCK", "150M", "200M" };
static const char kOsdWb[14][5] = {
    "---", "AWB", "DAY", "SHD", "CLD",
    "FLR", "FLR", "FLR", "FLR", "TNG",
    "FLSH", "C1", "C2", "C3"
};
static const char kOsdBig6Lock[4][12] = {
    "Lock: OFF", "Lock: AWB", "Lock: AE", "Lock: BOTH"
};
static const char kOsdHudLock[4][8] = {
    "OFF", "AWB", "AE", "AWB+AE"
};
static const char kOsdHudLockBadge[4][12] = {
    "", "AWB-L", "AE-L", "AWB-L AE-L"
};
static const char kOsdMovFmt[4][10] = {
    "XAVC S", "AVCHD", "XAVC S HD", "XAVC S 4K"
};
static const char kOsdFpsN[5][5] = { "", "60p", "30p", "24p", "120p" };
static const char kOsdFpsP[5][5] = { "", "50p", "25p", "24p", "100p" };

static void osd_cache_zero(struct osd_live_cache *dst) {
    uint32_t *d = (uint32_t *)(void *)dst;
    for (uint32_t i = 0u; i < (uint32_t)(sizeof(*dst) / 4u); i++) {
        d[i] = 0u;
        __asm__ volatile("" : "+r"(d));
    }
}

static void osd_cache_copy(struct osd_live_cache *dst, const struct osd_live_cache *src) {
    uint32_t *d = (uint32_t *)(void *)dst;
    const uint32_t *s = (const uint32_t *)(const void *)src;
    for (uint32_t i = 0u; i < (uint32_t)(sizeof(*dst) / 4u); i++) {
        d[i] = s[i];
        __asm__ volatile("" : "+r"(d));
    }
}

static int osd_str_eq(const char *a, const char *b) {
    while (*a && *b) {
        if (*a != *b) return 0;
        a++;
        b++;
    }
    return *a == *b;
}

static int osd_has_prefix(const char *s, const char *pfx) {
    while (*pfx) {
        if (*s++ != *pfx++) return 0;
    }
    return 1;
}

static void osd_copy_cstr(char *dst, int cap, const char *src) {
    int i = 0;
    if (cap <= 0) return;
    while (src[i] && i < cap - 1) {
        dst[i] = src[i];
        i++;
        __asm__ volatile("" : "+r"(dst));
    }
    dst[i] = '\0';
}

static int osd_check_font_corrupt(struct ui_ctx *ui, struct osd_live_cache *c) {
    int corrupt = (ui->attached != 0 &&
                   *(const uint32_t *)(const void *)(ui->labels[0] + 0x2b4u) == 0u);
    if (corrupt) {
        c->mode = OSD_MODE_NONE;
        for (int i = 0; i < UI_MAX_LABELS; i++) {
            ui->label_cache[i][0] = '\0';
            __asm__ volatile("" : "+r"(ui));
        }
        if (OSD_UI_HAS_SHADOW) {
            uint8_t *sh_beg = (uint8_t *)(void *)ui->label_cache + sizeof(ui->label_cache);
            uint8_t *sh_end = (uint8_t *)(void *)ui + sizeof(*ui);
            while (sh_beg < sh_end) {
                *sh_beg++ = 0u;
                __asm__ volatile("" : "+r"(sh_beg));
            }
        }
    }
    return corrupt;
}

static uint16_t osd_calc_vu_mask(int32_t lv, int32_t pk) {
    uint16_t m = 0u;
    for (int s = 0; s < 15; s++) {
        if ((s < lv) || (pk > 0 && s == (pk - 1))) {
            m |= (uint16_t)(1u << s);
        }
    }
    return m;
}

static void osd_fmt_iso(char out[16], int32_t iso, uint8_t iso_auto) {
    if (iso > 0) {
        int ip = 0;
        if (iso_auto) ip = cine_str_append(out, ip, 16, "A ");
        (void)cine_uint_append(out, ip, 16, (uint32_t)iso);
    } else if (iso_auto) {
        (void)cine_str_append(out, 0, 16, "AUTO");
    } else {
        (void)cine_str_append(out, 0, 16, "---");
    }
}

static void osd_fmt_shutter(char out[16], int32_t num, int32_t den) {
    if (num > 0 && den > 1) {
        int sp = cine_uint_append(out, 0, 16, (uint32_t)num);
        sp = cine_str_append(out, sp, 16, "/");
        (void)cine_uint_append(out, sp, 16, (uint32_t)den);
    } else if (num > 0) {
        int sp = cine_uint_append(out, 0, 16, (uint32_t)num);
        (void)cine_str_append(out, sp, 16, "\"");
    } else {
        (void)cine_str_append(out, 0, 16, "---");
    }
}

static void osd_fmt_iris(char out[12], int32_t fnum100) {
    if (fnum100 > 0) {
        int w = fnum100 / 100;
        int d = (fnum100 % 100) / 10;
        int ap = cine_str_append(out, 0, 12, "F");
        ap = cine_uint_append(out, ap, 12, (uint32_t)w);
        if (w < 10) {
            ap = cine_str_append(out, ap, 12, ".");
            (void)cine_uint_append(out, ap, 12, (uint32_t)d);
        }
    } else {
        (void)cine_str_append(out, 0, 12, "F--");
    }
}

static void osd_fmt_wb(char out[14], int8_t wb_mode, int32_t wb_kelvin) {
    if (wb_mode == 14 && wb_kelvin > 0) {
        int wp = cine_uint_append(out, 0, 14, (uint32_t)wb_kelvin);
        (void)cine_str_append(out, wp, 14, "K");
    } else {
        const char *wbs = (wb_mode >= 1 && wb_mode <= 13) ? kOsdWb[(int)wb_mode] : kOsdWb[0];
        (void)cine_str_append(out, 0, 14, wbs);
    }
}

static void osd_fmt_tcg(char out[24], int32_t rec_sec) {
    int hh = rec_sec / 3600;
    int mm = (rec_sec % 3600) / 60;
    int ss = rec_sec % 60;
    int tp = cine_str_append(out, 0, 24, "TCG  ");
    if (hh < 10) tp = cine_str_append(out, tp, 24, "0");
    tp = cine_uint_append(out, tp, 24, (uint32_t)hh);
    tp = cine_str_append(out, tp, 24, ":");
    if (mm < 10) tp = cine_str_append(out, tp, 24, "0");
    tp = cine_uint_append(out, tp, 24, (uint32_t)mm);
    tp = cine_str_append(out, tp, 24, ":");
    if (ss < 10) tp = cine_str_append(out, tp, 24, "0");
    (void)cine_uint_append(out, tp, 24, (uint32_t)ss);
}

static void osd_fmt_rec_mmss(char out[20], int32_t rec_sec) {
    int mm = rec_sec / 60;
    int ss = rec_sec % 60;
    int rp = cine_str_append(out, 0, 20, "REC ");
    if (mm < 10) rp = cine_str_append(out, rp, 20, "0");
    rp = cine_uint_append(out, rp, 20, (uint32_t)mm);
    rp = cine_str_append(out, rp, 20, ":");
    if (ss < 10) rp = cine_str_append(out, rp, 20, "0");
    (void)cine_uint_append(out, rp, 20, (uint32_t)ss);
}

static void osd_fmt_batt(char *out, int cap, const char *pfx, const char *empty, int32_t batt) {
    if (batt >= 0) {
        int bp = cine_str_append(out, 0, cap, pfx);
        bp = cine_uint_append(out, bp, cap, (uint32_t)batt);
        (void)cine_str_append(out, bp, cap, "%");
    } else {
        (void)cine_str_append(out, 0, cap, empty);
    }
}

static void osd_patch_label(struct ui_ctx *ui, int slot,
                            int x, int y, int w, int h,
                            const char *txt, const unsigned char col[4],
                            uint32_t halign, float scale,
                            int upd_col, int upd_txt) {
    if (!upd_col && !upd_txt) return;
    if (OSD_UI_HAS_SHADOW) {
        int saved = ui->used_labels;
        ui->used_labels = slot;
        ui_text(ui, x, y, w, h, upd_txt ? txt : ui->label_cache[slot], col, halign, scale);
        ui->used_labels = saved;
    } else {
        void *l = ui->labels[slot];
        if (upd_col) {
            ((color_fn)FN_WIDGET_SET_COLOR)(l, col);
        }
        if (upd_txt) {
            char tmp[56];
            if (!txt) txt = "";
            (void)cine_utf8_copy(tmp, 0, 56, txt, 55);
            if (!osd_str_eq(ui->label_cache[slot], tmp)) {
                osd_copy_cstr(ui->label_cache[slot], 56, tmp);
                ((text_fn)FN_LABEL_SET_TEXT)(l, ui->label_cache[slot]);
            }
        }
    }
}

static void osd_patch_focus_x(struct ui_ctx *ui, int slot, int x, int y) {
    if (OSD_UI_HAS_SHADOW) {
        int saved = ui->used_panels;
        ui->used_panels = slot;
        ui_rect(ui, x, y, 204, 129, kOsdColPureBlk, CINE_COL_AMBER, 2);
        ui->used_panels = saved;
    } else {
        const float pos[2] = { (float)x, (float)y };
        ((vec2_fn)FN_WIDGET_SET_POS)(ui->panels[slot], pos);
    }
}

static void osd_patch_vu_bar(struct ui_ctx *ui, int slot, int vx, int sy,
                             const unsigned char sc[4]) {
    if (OSD_UI_HAS_SHADOW) {
        int saved = ui->used_panels;
        ui->used_panels = slot;
        ui_rect(ui, vx, sy, 16, 3, sc, 0, 0);
        ui->used_panels = saved;
    } else {
        ((color_fn)FN_PANEL_SET_COLOR)(ui->panels[slot], sc);
    }
}

static void osd_patch_bar_w(struct ui_ctx *ui, int slot, int fw) {
    if (OSD_UI_HAS_SHADOW) {
        int saved = ui->used_panels;
        ui->used_panels = slot;
        ui_rect(ui, 140, 72, fw, 4, CINE_COL_AMBER, 0, 0);
        ui->used_panels = saved;
    } else {
        ((size_fn)FN_PANEL_SET_SIZE)(ui->panels[slot], (float)fw, 4.0f);
    }
}

void cine_big6_render_fast(struct cine_app *app) {
    struct ui_ctx *ui = &app->ui;
    struct osd_live_cache *c = (struct osd_live_cache *)(void *)app->osd_live_cache;
    int font_corrupt = osd_check_font_corrupt(ui, c);
    int abnormal = (app->lp_sel >= LP_TOTAL_ITEMS);

    uint8_t focus_band = 0u;
    int8_t  focus_idx = -1;
    int     exp_panels = 42;
    int     vu_base = 9;
    if (app->cm_item >= 0 && app->cm_item <= 2) {
        focus_band = 1u;
        focus_idx = (int8_t)app->cm_item;
        exp_panels = 43;
        vu_base = 10;
    } else if (app->cm_item >= 3 && app->cm_item <= 5) {
        focus_band = 2u;
        focus_idx = (int8_t)app->cm_item;
        exp_panels = 43;
    }

    struct osd_live_cache cur;
    osd_cache_zero(&cur);
    if (!abnormal) {
        cur.mode = OSD_MODE_BIG6;
        cur.exp_panels = (uint8_t)exp_panels;
        cur.exp_labels = 21u;
        cur.focus_band = focus_band;
        cur.focus_idx = focus_idx;
        cur.venc_br = (app->venc_bitrate == 2) ? 2 : ((app->venc_bitrate == 1) ? 1 : 0);
        cur.iso_auto = (app->tel_iso_auto != 0) ? 1u : 0u;
        cur.tel_iso = (app->tel_iso > 0) ? app->tel_iso : 0;
        cur.tel_shutter_num = (app->tel_shutter_num > 0) ? app->tel_shutter_num : 0;
        cur.tel_shutter_den = (cur.tel_shutter_num > 0 && app->tel_shutter_den > 1)
                            ? app->tel_shutter_den : 0;
        cur.tel_fnum100 = (app->tel_fnum100 > 0) ? app->tel_fnum100 : 0;
        cur.look_active = (app->lp_sel > 0 && !app->lp_ab_orig) ? 1u : 0u;
        if (cur.look_active) {
            (void)cine_utf8_copy(cur.look_str, 0, 16, app->look_names[app->lp_sel], 10);
        } else {
            (void)cine_str_append(cur.look_str, 0, 16, "Stock");
        }
        cur.wb_mode = (app->tel_wb_mode >= 1 && app->tel_wb_mode <= 14)
                    ? (int8_t)app->tel_wb_mode : 0;
        cur.tel_wb_kelvin = (cur.wb_mode == 14 && app->tel_wb_kelvin > 0)
                          ? app->tel_wb_kelvin : 0;
        cur.tel_rec_sec = app->tel_rec_sec;
        cur.tel_batt = (app->tel_batt >= 0) ? app->tel_batt : -1;
        cur.is_rec = (app->tel_is_rec != 0) ? 1u : 0u;
        cur.mov_fmt = (app->tel_mov_fmt == 11) ? 3u
                    : ((app->tel_mov_fmt == 10) ? 2u
                    : ((app->tel_mov_fmt == 3) ? 1u : 0u));
        cur.mov_fps = (app->tel_mov_fps >= 1 && app->tel_mov_fps <= 4)
                    ? (uint8_t)app->tel_mov_fps : 0u;
        cur.mov_ntsc = (app->tel_mov_pal != 0) ? 1u : 0u;

        int br_mbps = 0;
        if (app->tel_mov_br == 14)      br_mbps = 100;
        else if (app->tel_mov_br == 11) br_mbps = 60;
        else if (app->tel_mov_br == 10) br_mbps = 50;
        else if (app->tel_mov_br == 6)  br_mbps = 25;
        else if (app->tel_mov_br == 4)  br_mbps = 16;
        int is_s50 = (br_mbps == 50);
        int is_s100 = (br_mbps == 100);
        if (app->tel_mov_fmt == 11 && is_s100) {
            if (app->venc_bitrate == 2)      br_mbps = 200;
            else if (app->venc_bitrate == 1) br_mbps = 150;
        } else if (app->tel_mov_fmt == 10 && is_s50) {
            if (app->venc_bitrate == 2)      br_mbps = 194;
            else if (app->venc_bitrate == 1) br_mbps = 100;
        } else if (app->tel_mov_fmt == 10 && is_s100 && app->tel_mov_fps == 4) {
            if (app->venc_bitrate == 2)      br_mbps = 200;
            else if (app->venc_bitrate == 1) br_mbps = 150;
        }
        int is_422 = (app->venc_422 >= 2 && app->tel_mov_fmt == 11 && is_s100) ||
                     (app->venc_422 >= 1 && app->tel_mov_fmt == 10 &&
                      (is_s50 || (is_s100 && app->tel_mov_fps == 4)));
        cur.row2_br = (uint8_t)br_mbps;
        cur.row2_422 = is_422 ? 1u : 0u;
        cur.rec_lock = (app->rec_lock_mode >= 1 && app->rec_lock_mode <= 3)
                     ? (int8_t)app->rec_lock_mode
                     : (app->rec_lock_mode > 0 ? 4 : (app->rec_lock_mode < 0 ? -1 : 0));
        cur.vu_mask[0] = osd_calc_vu_mask(app->tel_audio_l, app->tel_audio_pk_l);
        cur.vu_mask[1] = osd_calc_vu_mask(app->tel_audio_r, app->tel_audio_pk_r);
    }

    int ui_ok = !abnormal &&
                !font_corrupt &&
                (c->mode == OSD_MODE_BIG6) &&
                (c->focus_band == focus_band) &&
                (!ui->attached || (ui->layer != 0 && ui->layer_visible != 0)) &&
                (ui->used_panels == exp_panels) &&
                (ui->used_labels == 21) &&
                osd_str_eq(ui->label_cache[0], "Bitrate") &&
                osd_str_eq(ui->label_cache[14], "[EXIT]") &&
                osd_str_eq(ui->label_cache[20], "WB");

    if (!ui_ok) {
        ui->used_panels = 0;
        cine_big6_render(app);
        if (!abnormal) {
            osd_cache_copy(c, &cur);
        } else {
            c->mode = OSD_MODE_NONE;
        }
        return;
    }

    if (cur.focus_idx != c->focus_idx) {
        if (focus_band == 1u) {
            osd_patch_focus_x(ui, 9, (int)cur.focus_idx * 213 + 4, 4);
        } else if (focus_band == 2u) {
            osd_patch_focus_x(ui, 42, ((int)cur.focus_idx - 3) * 213 + 4, 347);
        }
    }
    if (cur.venc_br != c->venc_br) {
        osd_patch_label(ui, 1, 4, 48, 204, 78, kOsdVencBr[(int)cur.venc_br],
                        CINE_COL_TEXT_WHITE, HALIGN_CENTER, 1.56f, 0, 1);
    }
    if (cur.tel_iso != c->tel_iso || cur.iso_auto != c->iso_auto) {
        char v_iso[16];
        osd_fmt_iso(v_iso, cur.tel_iso, cur.iso_auto);
        osd_patch_label(ui, 3, 217, 48, 204, 78, v_iso,
                        CINE_COL_TEXT_WHITE, HALIGN_CENTER, 1.56f, 0, 1);
    }
    if (cur.tel_shutter_num != c->tel_shutter_num ||
        cur.tel_shutter_den != c->tel_shutter_den) {
        char v_sh[16];
        osd_fmt_shutter(v_sh, cur.tel_shutter_num, cur.tel_shutter_den);
        osd_patch_label(ui, 5, 430, 48, 204, 78, v_sh,
                        CINE_COL_TEXT_WHITE, HALIGN_CENTER, 1.56f, 0, 1);
    }
    if (cur.tel_rec_sec != c->tel_rec_sec) {
        char tcg[24];
        osd_fmt_tcg(tcg, cur.tel_rec_sec);
        osd_patch_label(ui, 6, 18, 152, 330, 44, tcg,
                        CINE_COL_TEXT_WHITE, HALIGN_LEFT, 1.18f, 0, 1);
    }
    if (cur.tel_batt != c->tel_batt) {
        char bat_buf[18];
        int old_low = (c->tel_batt >= 0 && c->tel_batt <= 15);
        int new_low = (cur.tel_batt >= 0 && cur.tel_batt <= 15);
        osd_fmt_batt(bat_buf, 18, "Batt  ", "Batt  --", cur.tel_batt);
        osd_patch_label(ui, 7, 440, 158, 180, 34, bat_buf,
                        new_low ? CINE_COL_RED : CINE_COL_TEXT_WHITE,
                        HALIGN_RIGHT, 0.88f, new_low != old_low, 1);
    }
    if (cur.is_rec != c->is_rec) {
        osd_patch_label(ui, 8, 32, 212, 110, 38,
                        cur.is_rec ? "REC" : "Stby",
                        cur.is_rec ? CINE_COL_RED : kOsdColNeonGrn,
                        HALIGN_LEFT, 0.96f, 1, 1);
    }
    if (cur.mov_fmt != c->mov_fmt || cur.mov_fps != c->mov_fps ||
        cur.mov_ntsc != c->mov_ntsc) {
        char row1[32];
        int r1 = cine_str_append(row1, 0, 32, "FF  ");
        r1 = cine_str_append(row1, r1, 32, kOsdMovFmt[(int)cur.mov_fmt]);
        if (cur.mov_fps != 0u) {
            const char *fs = cur.mov_ntsc ? kOsdFpsN[(int)cur.mov_fps]
                                          : kOsdFpsP[(int)cur.mov_fps];
            r1 = cine_str_append(row1, r1, 32, "  ");
            (void)cine_str_append(row1, r1, 32, fs);
        }
        osd_patch_label(ui, 9, 170, 208, 370, 28, row1,
                        CINE_COL_TEXT_WHITE, HALIGN_LEFT, 0.78f, 0, 1);
    }
    if (cur.row2_br != c->row2_br || cur.row2_422 != c->row2_422) {
        char row2[36];
        int r2 = 0;
        if (cur.row2_br > 0u) {
            r2 = cine_uint_append(row2, r2, 36, (uint32_t)cur.row2_br);
            r2 = cine_str_append(row2, r2, 36, "M  ");
        }
        (void)cine_str_append(row2, r2, 36,
                              cur.row2_422 ? "4:2:2 10bit" : "4:2:0 8bit");
        osd_patch_label(ui, 10, 170, 246, 370, 28, row2,
                        cur.row2_422 ? CINE_COL_AMBER : CINE_COL_TEXT_WHITE,
                        HALIGN_LEFT, 0.78f, cur.row2_422 != c->row2_422, 1);
    }
    for (int ch = 0; ch < 2; ch++) {
        uint16_t diff = (uint16_t)(c->vu_mask[ch] ^ cur.vu_mask[ch]);
        if (!diff) continue;
        int vx = 570 + ch * 24;
        for (int s = 0; diff != 0u && s < 15; s++, diff >>= 1) {
            if (!(diff & 1u)) continue;
            const unsigned char *sc = kOsdColVuOff;
            if ((cur.vu_mask[ch] >> s) & 1u) {
                if (s >= 13)      sc = CINE_COL_RED;
                else if (s >= 10) sc = CINE_COL_AMBER;
                else              sc = kOsdColNeonGrn;
            }
            osd_patch_vu_bar(ui, vu_base + ch * 15 + s, vx, 260 - s * 5, sc);
        }
    }
    if (cur.rec_lock != c->rec_lock) {
        int old_idx = (c->rec_lock >= 1 && c->rec_lock <= 3) ? (int)c->rec_lock : 0;
        int new_idx = (cur.rec_lock >= 1 && cur.rec_lock <= 3) ? (int)cur.rec_lock : 0;
        int old_on = (c->rec_lock != 0);
        int new_on = (cur.rec_lock != 0);
        osd_patch_label(ui, 13, 360, 298, 155, 30, kOsdBig6Lock[new_idx],
                        new_on ? CINE_COL_AMBER : kOsdColFx6Dim,
                        HALIGN_RIGHT, 0.74f, new_on != old_on, new_idx != old_idx);
    }
    if (cur.tel_fnum100 != c->tel_fnum100) {
        char v_ap[12];
        osd_fmt_iris(v_ap, cur.tel_fnum100);
        osd_patch_label(ui, 15, 4, 356, 204, 78, v_ap,
                        CINE_COL_TEXT_WHITE, HALIGN_CENTER, 1.56f, 0, 1);
    }
    if (!osd_str_eq(cur.look_str, c->look_str)) {
        osd_patch_label(ui, 17, 217, 356, 204, 78, cur.look_str,
                        CINE_COL_TEXT_WHITE, HALIGN_CENTER, 1.05f, 0, 1);
    }
    if (cur.wb_mode != c->wb_mode || cur.tel_wb_kelvin != c->tel_wb_kelvin) {
        char v_wb[14];
        osd_fmt_wb(v_wb, cur.wb_mode, cur.tel_wb_kelvin);
        osd_patch_label(ui, 19, 430, 356, 204, 78, v_wb,
                        CINE_COL_TEXT_WHITE, HALIGN_CENTER, 1.56f, 0, 1);
    }

    osd_cache_copy(c, &cur);
    ui_set_visible(ui, 1);
}

void cine_hud_render_fast(struct cine_app *app) {
    struct ui_ctx *ui = &app->ui;
    struct osd_live_cache *c = (struct osd_live_cache *)(void *)app->osd_live_cache;
    if (app->playback_active || app->hud_suppressed) {
        c->mode = OSD_MODE_NONE;
        if (ui->layer_visible) ui_set_visible(ui, 0);
        return;
    }

    uint16_t pill_mode = (app->dbl_busy != 0) ? 2u
                       : ((app->dbl_auto_stage > 0 || app->dbl_saved_until_ms != 0u) ? 1u : 0u);
    int need_hud = (app->frame_guide != GUIDE_OFF ||
                    app->center_mark != 0 ||
                    app->rec_tally != 0 ||
                    app->fc_mode > 0 ||
                    pill_mode != 0u);
    if (!need_hud) {
        c->mode = OSD_MODE_NONE;
        if (ui->layer_visible) ui_set_visible(ui, 0);
        return;
    }

    int font_corrupt = osd_check_font_corrupt(ui, c);
    uint16_t eff_guide = (app->frame_guide == GUIDE_OFF) ? 0u
                       : ((app->frame_guide >= 1 && app->frame_guide < GUIDE_COUNT)
                          ? (uint16_t)app->frame_guide : 17u);
    uint16_t eff_matte = (eff_guide != 0u && app->matte_dim != 0) ? 1u : 0u;
    uint16_t eff_mark  = (app->center_mark >= 1 && app->center_mark <= 3)
                       ? (uint16_t)app->center_mark : 0u;
    uint16_t tally_frm = ((app->rec_tally == 2 || app->rec_tally == 3) && app->tel_is_rec != 0)
                       ? 1u : 0u;
    uint16_t show_fc   = (app->fc_mode > 0 && app->rec_tally != 2) ? 1u : 0u;
    uint16_t show_mini = (app->rec_tally == 2) ? 1u : 0u;
    uint16_t mini_rec  = (show_mini && app->tel_is_rec != 0) ? 1u : 0u;
    uint16_t venc_hi   = (show_mini && (app->venc_bitrate != 0 || app->venc_422 != 0)) ? 1u : 0u;
    uint8_t  lock_bits = (uint8_t)(((app->tel_awbl_active || app->rec_awb_locked) ? 1u : 0u) |
                                   ((app->tel_ael_active  || app->rec_ae_locked)  ? 2u : 0u));
    uint16_t has_lock  = (show_mini && lock_bits != 0u) ? 1u : 0u;
    uint16_t hud_topo  = (uint16_t)(eff_guide |
                                    (eff_matte << 5) |
                                    (eff_mark  << 6) |
                                    (tally_frm << 8) |
                                    (show_fc   << 9) |
                                    (show_mini << 10) |
                                    (mini_rec  << 11) |
                                    (venc_hi   << 12) |
                                    (has_lock  << 13) |
                                    (pill_mode << 14));

    int abnormal = (show_mini && app->lp_sel >= LP_TOTAL_ITEMS) ||
                   (pill_mode == 2u && (app->dbl_pct < -10000 || app->dbl_pct > 1000));

    struct osd_live_cache cur;
    osd_cache_zero(&cur);
    if (!abnormal) {
        cur.mode = OSD_MODE_HUD;
        cur.hud_topo = hud_topo;
        if (show_mini) {
            cur.tel_rec_sec = mini_rec ? app->tel_rec_sec : 0;
            cur.venc_br = (app->venc_bitrate == 2) ? 2 : ((app->venc_bitrate == 1) ? 1 : 0);
            cur.venc_422_on = (app->venc_422 != 0) ? 1u : 0u;
            cur.lock_bits = lock_bits;
            cur.tel_batt = (app->tel_batt >= 0) ? app->tel_batt : -1;
            cur.tel_shutter_num = (app->tel_shutter_num > 0) ? app->tel_shutter_num : 0;
            cur.tel_shutter_den = (cur.tel_shutter_num > 0 && app->tel_shutter_den > 1)
                                ? app->tel_shutter_den : 0;
            cur.tel_fnum100 = (app->tel_fnum100 > 0) ? app->tel_fnum100 : 0;
            cur.iso_auto = (app->tel_iso_auto != 0) ? 1u : 0u;
            cur.tel_iso = (app->tel_iso > 0) ? app->tel_iso : 0;
            cur.wb_mode = (app->tel_wb_mode >= 1 && app->tel_wb_mode <= 14)
                        ? (int8_t)app->tel_wb_mode : 0;
            cur.tel_wb_kelvin = (cur.wb_mode == 14 && app->tel_wb_kelvin > 0)
                              ? app->tel_wb_kelvin : 0;
            cur.rec_lock = (app->rec_lock_mode >= 1 && app->rec_lock_mode <= 3)
                         ? (int8_t)app->rec_lock_mode
                         : (app->rec_lock_mode > 0 ? 4 : (app->rec_lock_mode < 0 ? -1 : 0));
            cur.look_active = (app->lp_sel > 0 && !app->lp_ab_orig) ? 1u : 0u;
            if (cur.look_active) {
                (void)cine_utf8_copy(cur.look_str, 0, 16, app->look_names[app->lp_sel], 8);
            } else {
                (void)cine_str_append(cur.look_str, 0, 16, "STOCK");
            }
        }
        if (pill_mode == 2u) {
            cur.pill_sub = 1u;
            cur.dbl_pct = app->dbl_pct;
            int fw = (360 * app->dbl_pct) / 100;
            if (fw < 8) fw = 8;
            cur.pill_fw = (int16_t)fw;
        } else if (pill_mode == 1u) {
            if (app->dbl_saved_until_ms != 0u) {
                cur.pill_sub = 2u;
                osd_copy_cstr(cur.pill_name, 36, app->dbl_out_name);
            } else if (app->dbl_auto_stage == 1) {
                cur.pill_sub = 3u;
            } else {
                cur.pill_sub = 4u;
                osd_copy_cstr(cur.pill_name, 36, app->dbl_name_a);
            }
        }
    }

    int req_labels = (pill_mode != 0u) ? 1 : 0;
    if (show_mini) {
        req_labels += 15 + (int)has_lock;
    } else if (show_fc) {
        req_labels += 5;
    }

    int tile_lbl0 = 3 + (int)has_lock;
    int hud_ui_ok = !abnormal &&
                    !font_corrupt &&
                    (c->mode == OSD_MODE_HUD) &&
                    (c->hud_topo == hud_topo) &&
                    ((int)c->exp_labels == req_labels) &&
                    (!ui->attached || (ui->layer != 0 && ui->layer_visible != 0)) &&
                    (ui->used_panels == (int)c->exp_panels) &&
                    (ui->used_labels == req_labels);
    if (hud_ui_ok) {
        if (show_mini) {
            hud_ui_ok = (mini_rec ? osd_has_prefix(ui->label_cache[0], "REC ")
                                  : osd_str_eq(ui->label_cache[0], "STBY")) &&
                        osd_str_eq(ui->label_cache[tile_lbl0], "SHUTTER") &&
                        osd_str_eq(ui->label_cache[tile_lbl0 + 10], "LOOK");
        } else if (show_fc) {
            hud_ui_ok = osd_str_eq(ui->label_cache[0], "20") &&
                        osd_str_eq(ui->label_cache[4], "100");
        } else if (pill_mode == 0u) {
            hud_ui_ok = (ui->label_cache[0][0] == '\0');
        }
        if (hud_ui_ok && pill_mode != 0u) {
            hud_ui_ok = ((int)c->exp_panels >= (pill_mode == 2u ? 3 : 2)) &&
                        osd_has_prefix(ui->label_cache[req_labels - 1], "DBL ");
        }
    }

    if (!hud_ui_ok) {
        ui->used_panels = 0;
        cine_hud_render(app);
        if (!abnormal) {
            cur.exp_panels = (uint8_t)ui->used_panels;
            cur.exp_labels = (uint8_t)ui->used_labels;
            osd_cache_copy(c, &cur);
        } else {
            c->mode = OSD_MODE_NONE;
        }
        return;
    }

    cur.exp_panels = c->exp_panels;
    cur.exp_labels = c->exp_labels;

    if (show_mini) {
        if (mini_rec && cur.tel_rec_sec != c->tel_rec_sec) {
            char rec_buf[20];
            osd_fmt_rec_mmss(rec_buf, cur.tel_rec_sec);
            osd_patch_label(ui, 0, 10, 5, 110, 24, rec_buf,
                            CINE_COL_TEXT_WHITE, HALIGN_CENTER, 0.72f, 0, 1);
        }
        if (cur.venc_br != c->venc_br || cur.venc_422_on != c->venc_422_on) {
            char cod_buf[24];
            int cp = cine_str_append(cod_buf, 0, 24, kOsdVencBr[(int)cur.venc_br]);
            if (cur.venc_422_on) {
                (void)cine_str_append(cod_buf, cp, 24, " 10b422");
            }
            osd_patch_label(ui, 1, 132, 5, 148, 24, cod_buf,
                            venc_hi ? CINE_COL_AMBER : CINE_COL_TEXT_WHITE,
                            HALIGN_CENTER, 0.66f, 0, 1);
        }
        if (has_lock && cur.lock_bits != c->lock_bits) {
            osd_patch_label(ui, 2, 292, 5, 116, 24,
                            kOsdHudLockBadge[(int)cur.lock_bits],
                            CINE_COL_TEXT_DARK, HALIGN_CENTER, 0.66f, 0, 1);
        }
        if (cur.tel_batt != c->tel_batt) {
            char bat_buf[16];
            int old_low = (c->tel_batt >= 0 && c->tel_batt <= 15);
            int new_low = (cur.tel_batt >= 0 && cur.tel_batt <= 15);
            osd_fmt_batt(bat_buf, 16, "BAT ", "BAT --", cur.tel_batt);
            osd_patch_label(ui, 2 + (int)has_lock, 538, 5, 92, 24, bat_buf,
                            new_low ? CINE_COL_RED : CINE_COL_TEAL,
                            HALIGN_CENTER, 0.66f, new_low != old_low, 1);
        }
        if (cur.tel_shutter_num != c->tel_shutter_num ||
            cur.tel_shutter_den != c->tel_shutter_den) {
            char v_sh[16];
            osd_fmt_shutter(v_sh, cur.tel_shutter_num, cur.tel_shutter_den);
            osd_patch_label(ui, tile_lbl0 + 1, 6, 450, 98, 25, v_sh,
                            CINE_COL_TEXT_WHITE, HALIGN_CENTER, 0.72f, 0, 1);
        }
        if (cur.tel_fnum100 != c->tel_fnum100) {
            char v_ap[12];
            osd_fmt_iris(v_ap, cur.tel_fnum100);
            osd_patch_label(ui, tile_lbl0 + 3, 112, 450, 98, 25, v_ap,
                            CINE_COL_TEXT_WHITE, HALIGN_CENTER, 0.72f, 0, 1);
        }
        if (cur.tel_iso != c->tel_iso || cur.iso_auto != c->iso_auto) {
            char v_iso[16];
            osd_fmt_iso(v_iso, cur.tel_iso, cur.iso_auto);
            osd_patch_label(ui, tile_lbl0 + 5, 218, 450, 98, 25, v_iso,
                            CINE_COL_TEXT_WHITE, HALIGN_CENTER, 0.72f, 0, 1);
        }
        if (cur.wb_mode != c->wb_mode || cur.tel_wb_kelvin != c->tel_wb_kelvin) {
            char v_wb[14];
            osd_fmt_wb(v_wb, cur.wb_mode, cur.tel_wb_kelvin);
            osd_patch_label(ui, tile_lbl0 + 7, 324, 450, 98, 25, v_wb,
                            CINE_COL_TEXT_WHITE, HALIGN_CENTER, 0.72f, 0, 1);
        }
        if (cur.rec_lock != c->rec_lock) {
            int old_idx = (c->rec_lock >= 1 && c->rec_lock <= 3) ? (int)c->rec_lock : 0;
            int new_idx = (cur.rec_lock >= 1 && cur.rec_lock <= 3) ? (int)cur.rec_lock : 0;
            int old_on = (c->rec_lock > 0);
            int new_on = (cur.rec_lock > 0);
            osd_patch_label(ui, tile_lbl0 + 9, 430, 450, 98, 25, kOsdHudLock[new_idx],
                            new_on ? CINE_COL_AMBER : CINE_COL_TEXT_WHITE,
                            HALIGN_CENTER, 0.72f, new_on != old_on, new_idx != old_idx);
        }
        if (cur.look_active != c->look_active || !osd_str_eq(cur.look_str, c->look_str)) {
            osd_patch_label(ui, tile_lbl0 + 11, 536, 450, 98, 25, cur.look_str,
                            cur.look_active ? CINE_COL_AMBER : CINE_COL_TEXT_WHITE,
                            HALIGN_CENTER, 0.72f, cur.look_active != c->look_active,
                            !osd_str_eq(cur.look_str, c->look_str));
        }
    }

    if (pill_mode == 2u) {
        if (cur.pill_fw != c->pill_fw) {
            osd_patch_bar_w(ui, (int)cur.exp_panels - 1, (int)cur.pill_fw);
        }
        if (cur.dbl_pct != c->dbl_pct) {
            char msg[56];
            int mp = cine_str_append(msg, 0, 56, "DBL BLENDING... ");
            mp = cine_uint_append(msg, mp, 56, (uint32_t)cur.dbl_pct);
            (void)cine_str_append(msg, mp, 56, "%");
            osd_patch_label(ui, req_labels - 1, 136, 44, 368, 30, msg,
                            CINE_COL_AMBER, HALIGN_CENTER, 0.70f, 0, 1);
        }
    } else if (pill_mode == 1u) {
        if (cur.pill_sub != c->pill_sub || !osd_str_eq(cur.pill_name, c->pill_name)) {
            char msg[56];
            int mp = 0;
            if (cur.pill_sub == 2u) {
                mp = cine_str_append(msg, mp, 56, "DBL SAVED /DOUBLE/");
                (void)cine_str_append(msg, mp, 56, cur.pill_name);
            } else if (cur.pill_sub == 3u) {
                (void)cine_str_append(msg, 0, 56, "DBL 1/2 : SHOOT PHOTO 1");
            } else {
                mp = cine_str_append(msg, mp, 56, "DBL 2/2 : SHOOT PHOTO 2 (");
                mp = cine_str_append(msg, mp, 56, cur.pill_name);
                (void)cine_str_append(msg, mp, 56, ")");
            }
            osd_patch_label(ui, req_labels - 1, 136, 44, 368, 30, msg,
                            CINE_COL_AMBER, HALIGN_CENTER, 0.70f, 0, 1);
        }
    }

    osd_cache_copy(c, &cur);
    ui_set_visible(ui, 1);
}

void cine_menu_init(struct cine_app *app) {
    app->cm_tab = CM_TAB_HUD;
    app->cm_focus_col = 0;
    app->cm_item = 0;
    app->frame_guide = GUIDE_OFF;
    app->center_mark = 0;
    app->rec_tally = 0;
    app->venc_bitrate = 0;        /* STOCK (100M) */
    app->venc_422 = 0;            /* STOCK (4:2:0) */
    app->venc_opengate = 0;       /* OFF */
    app->lcd_color_idx = 7;       /* 7 = Stock Neutral (0..15) */
    app->matte_dim = 0;
    app->opt_hold_trash = 1; /* Safe ON: hardware Playback guard (libObj+0x13E90D0) keeps Delete native in Playback */
    app->opt_swipe_picker = 1;
    app->opt_swipe_menu = 1;
}

static int venc_send_cmd(char c0, char c1) {
    int fd = (int)cine_sc3(5 /* __NR_open */, (long)"/proc/cine_venc", 1 /* O_WRONLY */, 0);
    if (fd >= 0) {
        char buf[2] = { c0, c1 };
        (void)cine_sc3(4 /* __NR_write */, fd, (long)buf, 2);
        (void)cine_sc3(6 /* __NR_close */, fd, 0, 0);
        return 1;
    }
    return 0;
}

static void cine_menu_activate_item(struct cine_app *app, int tab, int item) {
    if (tab == CM_TAB_HUD) {
        if (item == 0) {
            app->frame_guide = (app->frame_guide + 1) % GUIDE_COUNT;
        } else if (item == 1) {
            app->matte_dim = !app->matte_dim;
        } else if (item == 2) {
            app->center_mark = (app->center_mark + 1) % 4;
        } else if (item == 3) {
            app->rec_tally = (app->rec_tally + 1) % 4;
            app->tel_last_ms = 0u; /* Trigger immediate telemetry refresh */
            if (app->rec_tally == 1) {
                /* Open Sony FX6 / VENICE Full-Screen BIG 6 Home Screen immediately! */
                app->active_view = CINE_VIEW_BIG6;
                app->cm_item = -1; /* Clean VENICE look with no focus box until D-pad pressed */
            }
        }
    } else if (tab == CM_TAB_LOOK) {
        if (item == 0) {
            cine_lp_open(app);
            return;
        } else if (item == 1) {
            /* Quick Strength step 10%..100% */
            int32_t slot = (app->lp_sel > 0) ? app->lp_sel : app->lp_last_sel;
            if (slot >= 1 && slot <= app->lp_active_count) {
                uint8_t st = app->slot_adj[slot].strength10;
                st = (st >= 10u) ? 2u : (uint8_t)(st + 2u);
                if (st > 10u) st = 10u;
                app->slot_adj[slot].strength10 = st;
                app->lp_sel = slot;
                app->lp_ab_orig = 0;
                (void)cine_lp_apply_slot(app, slot);
                cine_lp_update_status(app);
            }
        } else if (item == 2) {
            if (app->lp_sel > 0) {
                app->lp_ab_orig = !app->lp_ab_orig;
                (void)cine_lp_apply_slot(app, app->lp_ab_orig ? 0 : app->lp_sel);
            }
        } else if (item == 3) {
            cine_fc_set_mode(app, (app->fc_mode + 1) % 5);
        }
    } else if (tab == CM_TAB_CINE) {
        if (item == 0) {
            app->venc_bitrate = (app->venc_bitrate + 1) % 3;
            (void)venc_send_cmd('B', (char)('0' + app->venc_bitrate));
        } else if (item == 1) {
            app->venc_422 = (app->venc_422 + 1) % 3;
            (void)venc_send_cmd('C', (char)('0' + app->venc_422));
        } else if (item == 2) {
            app->rec_lock_mode = (app->rec_lock_mode + 1) % 4;
            if (app->rec_lock_mode == 0) {
                cine_tel_release_locks(app);
            }
        } else {
            app->venc_opengate = !app->venc_opengate;
            if (app->venc_opengate) (void)cine_ogtag_install(app);
            (void)venc_send_cmd('G', app->venc_opengate ? '1' : '0');
        }
    } else if (tab == CM_TAB_PHOTO) {
        if (item == 0) {
            cine_dbl_open(app);
            return;
        } else if (item == 1) {
            /* Quick toggle Auto 2-Shot right from PHOTO tab (starts immediately to Live View!) */
            cine_dbl_toggle_auto(app);
            return;
        } else if (item == 2) {
            cine_dbl_open_preview(app);
            return;
        } else {
            /* Reserved for Focus Bracketing */
            return;
        }
    } else {
        if (item == 0) {
            app->opt_hold_trash = !app->opt_hold_trash;
        } else if (item == 1) {
            app->opt_swipe_picker = !app->opt_swipe_picker;
        } else if (item == 2) {
            app->opt_swipe_menu = !app->opt_swipe_menu;
        } else {
            app->venc_bitrate = 0;
            app->venc_422 = 0;
            app->venc_opengate = 0;
            app->rec_lock_mode = 0;
            cine_tel_release_locks(app);
            cine_fc_set_mode(app, 0);
            (void)venc_send_cmd('G', '0');
            (void)venc_send_cmd('B', '0');
            (void)venc_send_cmd('C', '0');
            app->frame_guide = GUIDE_OFF;
            app->center_mark = 0;
            app->rec_tally = 0;
        }
    }
    app->dirty = 1u;
}

void cine_menu_handle_key(struct cine_app *app, uint32_t key) {
    if (key == KEY_MENU_PRESS) {
        app->active_view = CINE_VIEW_NONE;
        app->dirty = 1u;
        return;
    }

    if (app->cm_focus_col == 0) {
        if (key == KEY_UP_PRESS || key == KEY_WHEEL_CCW) {
            app->cm_tab = (app->cm_tab + CM_TAB_COUNT - 1) % CM_TAB_COUNT;
            app->cm_item = 0;
            app->dirty = 1u;
        } else if (key == KEY_DOWN_PRESS || key == KEY_WHEEL_CW) {
            app->cm_tab = (app->cm_tab + 1) % CM_TAB_COUNT;
            app->cm_item = 0;
            app->dirty = 1u;
        } else if (key == KEY_RIGHT_PRESS || key == KEY_ENTER_PRESS) {
            app->cm_focus_col = 1;
            app->dirty = 1u;
        } else if (key == KEY_LEFT_PRESS) {
            app->active_view = CINE_VIEW_NONE;
            app->dirty = 1u;
        }
    } else {
        if (key == KEY_UP_PRESS || key == KEY_WHEEL_CCW) {
            app->cm_item = (app->cm_item + CM_ITEMS_PER_TAB - 1) % CM_ITEMS_PER_TAB;
            app->dirty = 1u;
        } else if (key == KEY_DOWN_PRESS || key == KEY_WHEEL_CW) {
            app->cm_item = (app->cm_item + 1) % CM_ITEMS_PER_TAB;
            app->dirty = 1u;
        } else if (key == KEY_LEFT_PRESS) {
            app->cm_focus_col = 0;
            app->dirty = 1u;
        } else if (key == KEY_ENTER_PRESS || key == KEY_RIGHT_PRESS) {
            cine_menu_activate_item(app, app->cm_tab, app->cm_item);
        }
    }
}

void cine_menu_handle_touch(struct cine_app *app, int x, int y, int pressed) {
    if (!pressed) return;

    if (!ui_in_rect(x, y, CM_X, CM_Y, CM_W, CM_H) ||
        ui_in_rect(x, y, CM_CLOSE_X, CM_CLOSE_Y, CM_CLOSE_W, CM_CLOSE_H)) {
        app->active_view = CINE_VIEW_NONE;
        app->dirty = 1u;
        return;
    }

    for (int t = 0; t < CM_TAB_COUNT; t++) {
        int ty = CM_TAB_Y + t * (CM_TAB_H + CM_TAB_GAP);
        if (ui_in_rect(x, y, CM_TAB_X, ty, CM_TAB_W, CM_TAB_H)) {
            app->cm_tab = t;
            app->cm_focus_col = 0;
            app->cm_item = 0;
            app->dirty = 1u;
            return;
        }
    }

    for (int i = 0; i < CM_ITEMS_PER_TAB; i++) {
        int iy = CM_ITEM_Y + i * (CM_ITEM_H + CM_ITEM_GAP);
        if (ui_in_rect(x, y, CM_ITEM_X, iy, CM_ITEM_W, CM_ITEM_H)) {
            app->cm_focus_col = 1;
            app->cm_item = i;
            cine_menu_activate_item(app, app->cm_tab, i);
            return;
        }
    }
}

static const char *venc_br_str(int idx) {
    if (idx == 1) return "150/100/150";
    if (idx == 2) return "200/194/200";
    return "STOCK";
}

static const char *guide_str(int g) {
    static const char kGuides[GUIDE_COUNT][8] = {
        "OFF",    "2.76:1", "2.39:1", "2.35:1", "2.00:1",
        "1.90:1", "1.85:1", "16:9",   "1.66:1", "3:2",
        "1.43:1", "1.37:1", "4:3",    "5:4",    "1:1",
        "4:5",    "9:16"
    };
    if (g < 0 || g >= GUIDE_COUNT) return "OFF";
    return kGuides[g];
}

/* Compute exact frame rectangle (gx, gy, gw, gh) inside 640x480 screen for all 16 ratios */
static void guide_rect(int g, int *gx, int *gy, int *gw, int *gh) {
    /* Ratio * 100 for exact integer math (screen is 640x480, 16:9 live area ~640x360, 3:2 ~640x426) */
    static const uint16_t kRatio100[GUIDE_COUNT] = {
        0, 276, 239, 235, 200, 190, 185, 178, 166, 150, 143, 137, 133, 125, 100, 80, 56
    };
    *gx = 0; *gy = 36; *gw = 640; *gh = 408;
    if (g <= GUIDE_OFF || g >= GUIDE_COUNT) return;
    int r = (int)kRatio100[g];
    if (r >= 133) {
        /* Widescreen letterbox (full width 640, compute height) */
        int h = (640 * 100) / r;
        if (h > 408) h = 408;
        if (h < 120) h = 120;
        *gx = 0;
        *gw = 640;
        *gh = h;
        *gy = 240 - (h / 2);
    } else {
        /* Portrait / Square pillarbox (height 408, compute width) */
        int w = (408 * r) / 100;
        if (w > 640) w = 640;
        if (w < 160) w = 160;
        *gy = 36;
        *gh = 408;
        *gw = w;
        *gx = 320 - (w / 2);
    }
}

static void get_item_label_val(const struct cine_app *app, int tab, int item,
                               const char **out_name, char *val_buf, int val_cap) {
    val_buf[0] = '\0';
    if (tab == CM_TAB_HUD) {
        if (item == 0) {
            *out_name = "Aspect Guide (16)";
            (void)cine_str_append(val_buf, 0, val_cap, guide_str(app->frame_guide));
        } else if (item == 1) {
            *out_name = "Guide Matte";
            (void)cine_str_append(val_buf, 0, val_cap, app->matte_dim ? "DIM 50%" : "LINE");
        } else if (item == 2) {
            *out_name = "Markers";
            const char *mk = "OFF";
            if (app->center_mark == 1) mk = "CROSS";
            else if (app->center_mark == 2) mk = "CORNERS";
            else if (app->center_mark == 3) mk = "BOTH";
            (void)cine_str_append(val_buf, 0, val_cap, mk);
        } else {
            *out_name = "Cinema HUD";
            const char *hm = "OFF";
            if (app->rec_tally == 1) hm = "BIG 6 HOME";
            else if (app->rec_tally == 2) hm = "MINI HUD";
            else if (app->rec_tally == 3) hm = "TALLY";
            (void)cine_str_append(val_buf, 0, val_cap, hm);
        }
    } else if (tab == CM_TAB_LOOK) {
        if (item == 0) {
            *out_name = "Open LookPicker";
            (void)cine_str_append(val_buf, 0, val_cap, "18 LUT >");
        } else if (item == 1) {
            *out_name = "LUT Strength";
            int32_t slot = (app->lp_sel > 0) ? app->lp_sel : app->lp_last_sel;
            uint32_t pct = (slot >= 1 && slot <= app->lp_active_count)
                               ? (uint32_t)app->slot_adj[slot].strength10 * 10u : 100u;
            int p = cine_uint_append(val_buf, 0, val_cap, pct);
            (void)cine_str_append(val_buf, p, val_cap, "%");
        } else if (item == 2) {
            *out_name = "A/B Bypass LUT";
            (void)cine_str_append(val_buf, 0, val_cap,
                (app->lp_sel == 0) ? "STOCK" : (app->lp_ab_orig ? "ORIG" : "LUT ON"));
        } else {
            *out_name = "False Color LCD";
            const char *fm = "OFF";
            if (app->fc_mode == 1) fm = "REC.709";
            else if (app->fc_mode == 2) fm = "S-LOG3";
            else if (app->fc_mode == 3) fm = "ATOMOS";
            else if (app->fc_mode == 4) fm = "SKIN";
            (void)cine_str_append(val_buf, 0, val_cap, fm);
        }
    } else if (tab == CM_TAB_CINE) {
        if (item == 0) {
            *out_name = "Bitrate";
            (void)cine_str_append(val_buf, 0, val_cap, venc_br_str(app->venc_bitrate));
        } else if (item == 1) {
            *out_name = "Chroma 10b 4:2:2";
            const char *cm = "OFF";
            if (app->venc_422 == 1) cm = "1080p";
            else if (app->venc_422 == 2) cm = "4K + HD";
            (void)cine_str_append(val_buf, 0, val_cap, cm);
        } else if (item == 2) {
            *out_name = "REC Auto Lock";
            const char *lm = "OFF";
            if (app->rec_lock_mode == 1) lm = "AWB";
            else if (app->rec_lock_mode == 2) lm = "AE";
            else if (app->rec_lock_mode == 3) lm = "AWB+AE";
            (void)cine_str_append(val_buf, 0, val_cap, lm);
        } else {
            *out_name = "Open Gate 3:2";
            const char *om = "OFF";
            if (app->venc_opengate) om = app->og_tkhd_hooked ? "ON 3:2 TAG" : "ON (4K24)";
            (void)cine_str_append(val_buf, 0, val_cap, om);
        }
    } else if (tab == CM_TAB_PHOTO) {
        if (item == 0) {
            *out_name = "Double Exposure";
            (void)cine_str_append(val_buf, 0, val_cap, "24MP >");
        } else if (item == 1) {
            *out_name = "Auto 2-Shot";
            (void)cine_str_append(val_buf, 0, val_cap, app->dbl_auto_stage ? "ON (STOP)" : "START");
        } else if (item == 2) {
            *out_name = "Preview Double";
            (void)cine_str_append(val_buf, 0, val_cap, "VIEW >");
        } else {
            *out_name = "Focus Bracketing";
            (void)cine_str_append(val_buf, 0, val_cap, "SOON");
        }
    } else {
        if (item == 0) {
            *out_name = "Trash/C -> Menu";
            (void)cine_str_append(val_buf, 0, val_cap, app->opt_hold_trash ? "ON" : "OFF");
        } else if (item == 1) {
            *out_name = "Swipe Left -> Look";
            (void)cine_str_append(val_buf, 0, val_cap, app->opt_swipe_picker ? "ON" : "OFF");
        } else if (item == 2) {
            *out_name = "Swipe Top -> Menu";
            (void)cine_str_append(val_buf, 0, val_cap, app->opt_swipe_menu ? "ON" : "OFF");
        } else {
            *out_name = "Reset All Mods";
            (void)cine_str_append(val_buf, 0, val_cap, "STOCK");
        }
    }
}

void cine_menu_render(struct cine_app *app) {
    struct ui_ctx *ui = &app->ui;
    ui_begin_frame(ui);

    ui_rounded_box(ui, CM_X, CM_Y, CM_W, CM_H, CINE_COL_BG_GLASS, CINE_COL_BORDER);

    ui_rounded_pill(ui, CM_X + 16, CM_Y + 16, 6, 18, CINE_COL_AMBER);
    ui_text(ui, CM_X + 30, CM_Y + 10, 220, 30, "ABAYCINE  MENU",
            CINE_COL_TEXT_WHITE, HALIGN_LEFT, 0.85f);

    char badge[36];
    int bp = 0;
    if (app->lp_sel == 0 || app->lp_ab_orig) {
        bp = cine_str_append(badge, bp, 36, "STOCK");
    } else {
        bp = cine_utf8_copy(badge, bp, 36, app->look_names[app->lp_sel], 16);
    }
    ui_rounded_pill(ui, CM_X + 324, CM_Y + 12, 156, 26, CINE_COL_BG_CARD);
    ui_text(ui, CM_X + 330, CM_Y + 12, 144, 26, badge,
            (app->lp_sel > 0 && !app->lp_ab_orig) ? CINE_COL_AMBER : CINE_COL_TEXT_DIM,
            HALIGN_CENTER, 0.70f);

    ui_rounded_pill(ui, CM_CLOSE_X, CM_CLOSE_Y, CM_CLOSE_W, CM_CLOSE_H, CINE_COL_BG_CARD);
    ui_text(ui, CM_CLOSE_X, CM_CLOSE_Y, CM_CLOSE_W, CM_CLOSE_H, "X",
            CINE_COL_TEXT_WHITE, HALIGN_CENTER, 0.78f);

    ui_rect(ui, CM_X + 14, CM_Y + 46, CM_W - 28, 1, CINE_COL_BORDER, 0, 0);

    static const char kTabNames[CM_TAB_COUNT][12] = {
        "1  HUD", "2  LOOK", "3  CINE", "4  PHOTO", "5  SYS"
    };
    for (int t = 0; t < CM_TAB_COUNT; t++) {
        int ty = CM_TAB_Y + t * (CM_TAB_H + CM_TAB_GAP);
        int selected = (app->cm_tab == t);
        int focused  = selected && (app->cm_focus_col == 0);
        const unsigned char *bg = focused ? CINE_COL_AMBER
                                : (selected ? CINE_COL_AMBER_DIM : CINE_COL_BG_CARD);
        const unsigned char *fg = focused ? CINE_COL_TEXT_DARK : CINE_COL_TEXT_WHITE;
        ui_rounded_pill(ui, CM_TAB_X, ty, CM_TAB_W, CM_TAB_H, bg);
        ui_text(ui, CM_TAB_X + 12, ty, CM_TAB_W - 24, CM_TAB_H,
                kTabNames[t], fg, HALIGN_LEFT, 0.78f);
    }

    ui_rect(ui, CM_TAB_X + CM_TAB_W + 7, CM_TAB_Y, 1, 240, CINE_COL_BORDER, 0, 0);

    for (int i = 0; i < CM_ITEMS_PER_TAB; i++) {
        int iy = CM_ITEM_Y + i * (CM_ITEM_H + CM_ITEM_GAP);
        int focused = (app->cm_focus_col == 1 && app->cm_item == i);
        const unsigned char *bg = focused ? CINE_COL_AMBER : CINE_COL_BG_CARD;
        const unsigned char *fg = focused ? CINE_COL_TEXT_DARK : CINE_COL_TEXT_WHITE;
        const unsigned char *vf = focused ? CINE_COL_TEXT_DARK : CINE_COL_AMBER;

        ui_rounded_pill(ui, CM_ITEM_X, iy, CM_ITEM_W, CM_ITEM_H, bg);
        const char *nm = "";
        char vl[24];
        get_item_label_val(app, app->cm_tab, i, &nm, vl, 24);
        ui_text(ui, CM_ITEM_X + 14, iy, 224, CM_ITEM_H, nm, fg, HALIGN_LEFT, 0.76f);
        ui_text(ui, CM_ITEM_X + 240, iy, 104, CM_ITEM_H, vl, vf, HALIGN_RIGHT, 0.74f);
    }

    const char *hint = (app->cm_focus_col == 0)
        ? "UP/DN: Tab   RIGHT/OK: Enter   TRASH/MENU: Close"
        : "UP/DN: Item   OK: Toggle   LEFT: Tabs   TRASH: Close";
    ui_text(ui, CM_X + 16, CM_Y + CM_H - 28, CM_W - 32, 22,
            hint, CINE_COL_TEXT_DIM, HALIGN_CENTER, 0.64f);

    /* 5. Canon/Fuji Auto Double Exposure Live View Pill */
    if (app->dbl_busy || app->dbl_auto_stage > 0 || app->dbl_saved_until_ms) {
        ui_rounded_pill(ui, 130, 44, 380, 34, CINE_COL_BG_GLASS);
        char msg[56];
        int mp = 0;
        if (app->dbl_busy) {
            mp = cine_str_append(msg, mp, sizeof(msg), "DBL BLENDING... ");
            mp = cine_uint_append(msg, mp, sizeof(msg), (uint32_t)app->dbl_pct);
            (void)cine_str_append(msg, mp, sizeof(msg), "%");
            int fw = (360 * app->dbl_pct) / 100;
            if (fw < 8) fw = 8;
            ui_rounded_pill(ui, 140, 72, fw, 4, CINE_COL_AMBER);
        } else if (app->dbl_saved_until_ms) {
            mp = cine_str_append(msg, mp, sizeof(msg), "DBL SAVED /DOUBLE/");
            (void)cine_str_append(msg, mp, sizeof(msg), app->dbl_out_name);
        } else if (app->dbl_auto_stage == 1) {
            (void)cine_str_append(msg, 0, sizeof(msg), "DBL 1/2 : SHOOT PHOTO 1");
        } else {
            mp = cine_str_append(msg, mp, sizeof(msg), "DBL 2/2 : SHOOT PHOTO 2 (");
            mp = cine_str_append(msg, mp, sizeof(msg), app->dbl_name_a);
            (void)cine_str_append(msg, mp, sizeof(msg), ")");
        }
        ui_text(ui, 136, 44, 368, 30, msg, CINE_COL_AMBER, HALIGN_CENTER, 0.70f);
    }

    ui_end_frame(ui);
    ui_set_visible(ui, 1);
}

/* =========================================================================
 * Full-Screen Sony FX6 / VENICE "BIG 6 (Home) Screen" (640x480)
 * Top 3: CODEC/BR | ISO | SHUTTER
 * Mid:   TCG 00:00:00 · STBY/REC · XAVC S · AWB-L/AE-L · BAT %
 * Bot 3: IRIS     | LOOK | WB
 * ========================================================================= */
/* Verified Sony ILCE-7C FW 2.03 ViewIdSoTable integer ViewIDs */
#define SONY_VIEW_ISO      105 /* 0x69: viewIsoSensitivity.so */
#define SONY_VIEW_SHUTTER  183 /* 0xb7: viewShutterSpeed.so */
#define SONY_VIEW_WB       213 /* 0xd5: viewWhiteBalance.so */

typedef void (*fn_vm_open_view_i_t)(int view_id, int tree_id);

static void big6_open_sony_view_id(struct cine_app *app, int view_id) {
    app->active_view = CINE_VIEW_NONE;
    app->big6_return_pending = 1u;
    app->big6_open_ms = cine_now_ms();
    app->big6_reopen_at_ms = 0u;
    ui_set_visible(&app->ui, 0);
    app->dirty = 0u;
    ((fn_vm_open_view_i_t)FN_VM_OPEN_VIEW)(view_id, 0x20000001);
}

void cine_big6_handle_key(struct cine_app *app, uint32_t key) {
    if (key == KEY_MENU_PRESS) {
        app->active_view = CINE_VIEW_NONE;
        if (app->rec_tally == 1) app->rec_tally = 0;
        app->dirty = 1u;
        return;
    }
    int cur = app->cm_item;
    if (cur < 0 || cur > 5) cur = 0;
    if (key == KEY_LEFT_PRESS || key == KEY_WHEEL_CCW) {
        app->cm_item = (cur + 5) % 6;
        app->dirty = 1u;
    } else if (key == KEY_RIGHT_PRESS || key == KEY_WHEEL_CW) {
        app->cm_item = (cur + 1) % 6;
        app->dirty = 1u;
    } else if (key == KEY_UP_PRESS || key == KEY_DOWN_PRESS) {
        app->cm_item = (cur + 3) % 6;
        app->dirty = 1u;
    } else if (key == KEY_ENTER_PRESS) {
        if (cur == 0) {
            app->venc_bitrate = (app->venc_bitrate + 1) % 3;
            (void)venc_send_cmd('B', (char)('0' + app->venc_bitrate));
            app->dirty = 1u;
        } else if (cur == 1) {
            big6_open_sony_view_id(app, SONY_VIEW_ISO);
        } else if (cur == 2) {
            big6_open_sony_view_id(app, SONY_VIEW_SHUTTER);
        } else if (cur == 4) {
            cine_lp_open(app);
        } else if (cur == 5) {
            big6_open_sony_view_id(app, SONY_VIEW_WB);
        } else {
            app->dirty = 1u;
        }
    }
}

void cine_big6_handle_touch(struct cine_app *app, int x, int y, int pressed) {
    if (!pressed) return;
    /* Top 3 tiles (y = 0..138) */
    if (y < 138) {
        if (x < 213) {
            app->cm_item = 0;
            app->venc_bitrate = (app->venc_bitrate + 1) % 3;
            (void)venc_send_cmd('B', (char)('0' + app->venc_bitrate));
            app->dirty = 1u;
        } else if (x < 426) {
            app->cm_item = 1;
            big6_open_sony_view_id(app, SONY_VIEW_ISO);
        } else {
            app->cm_item = 2;
            big6_open_sony_view_id(app, SONY_VIEW_SHUTTER);
        }
        return;
    }
    /* Bottom 3 tiles (y = 342..480) */
    if (y > 342) {
        if (x < 213) {
            app->cm_item = 3;
            app->dirty = 1u;
        } else if (x < 426) {
            app->cm_item = 4;
            cine_lp_open(app);
        } else {
            app->cm_item = 5;
            big6_open_sony_view_id(app, SONY_VIEW_WB);
        }
        return;
    }
    /* Middle band: tap REC LOCK (x=360..515, y=270..335) -> cycle lock */
    if (ui_in_rect(x, y, 360, 270, 155, 65)) {
        app->rec_lock_mode = (app->rec_lock_mode + 1) % 4;
        if (app->rec_lock_mode == 0) cine_tel_release_locks(app);
        app->dirty = 1u;
        return;
    }
    /* Tap [EXIT] button (x=520..635, y=270..335) -> exit BIG 6 Home to Live View */
    if (ui_in_rect(x, y, 520, 270, 115, 65)) {
        app->active_view = CINE_VIEW_NONE;
        if (app->rec_tally == 1) app->rec_tally = 0;
        app->dirty = 1u;
    }
}

void cine_big6_render(struct cine_app *app) {
    struct ui_ctx *ui = &app->ui;
    ui_begin_frame(ui);

    static const unsigned char COL_PURE_BLK[4]  = {   0,   0,   0, 255 };
    static const unsigned char COL_VEN_MID[4]   = {  38,  38,  38, 255 }; /* Authentic Sony VENICE charcoal band */
    static const unsigned char COL_VEN_LINE[4]  = { 112, 112, 112, 255 }; /* Authentic 3px VENICE gray dividers */
    static const unsigned char COL_FX6_DIM[4]   = { 196, 200, 206, 255 };
    static const unsigned char COL_NEON_GRN[4]  = {  64, 232,  96, 255 }; /* Bright VENICE Stby green */

    /* 1. Pure Pitch-Black Top & Bottom + VENICE Charcoal Middle Band */
    ui_rect(ui, 0,   0, 640, 137, COL_PURE_BLK, 0, 0);
    ui_rect(ui, 0, 137, 640,   3, COL_VEN_LINE, 0, 0);
    ui_rect(ui, 0, 140, 640, 200, COL_VEN_MID,  0, 0);
    ui_rect(ui, 0, 340, 640,   3, COL_VEN_LINE, 0, 0);
    ui_rect(ui, 0, 343, 640, 137, COL_PURE_BLK, 0, 0);

    /* Authentic 3px Vertical Dividers (Top & Bottom bands only) */
    ui_rect(ui, 212,   0, 3, 137, COL_VEN_LINE, 0, 0);
    ui_rect(ui, 425,   0, 3, 137, COL_VEN_LINE, 0, 0);
    ui_rect(ui, 212, 343, 3, 137, COL_VEN_LINE, 0, 0);
    ui_rect(ui, 425, 343, 3, 137, COL_VEN_LINE, 0, 0);

    /* Format live strings */
    char v_cod[16], v_iso[16], v_sh[16], v_ap[12], v_lut[16], v_wb[14];

    if (app->venc_bitrate == 2)      (void)cine_str_append(v_cod, 0, sizeof(v_cod), "200M");
    else if (app->venc_bitrate == 1) (void)cine_str_append(v_cod, 0, sizeof(v_cod), "150M");
    else                             (void)cine_str_append(v_cod, 0, sizeof(v_cod), "STOCK");

    if (app->tel_iso > 0) {
        int ip = 0;
        if (app->tel_iso_auto) ip = cine_str_append(v_iso, ip, sizeof(v_iso), "A ");
        (void)cine_uint_append(v_iso, ip, sizeof(v_iso), (uint32_t)app->tel_iso);
    } else if (app->tel_iso_auto) {
        (void)cine_str_append(v_iso, 0, sizeof(v_iso), "AUTO");
    } else {
        (void)cine_str_append(v_iso, 0, sizeof(v_iso), "---");
    }

    if (app->tel_shutter_num > 0 && app->tel_shutter_den > 1) {
        int sp = cine_uint_append(v_sh, 0, sizeof(v_sh), (uint32_t)app->tel_shutter_num);
        sp = cine_str_append(v_sh, sp, sizeof(v_sh), "/");
        (void)cine_uint_append(v_sh, sp, sizeof(v_sh), (uint32_t)app->tel_shutter_den);
    } else if (app->tel_shutter_num > 0) {
        int sp = cine_uint_append(v_sh, 0, sizeof(v_sh), (uint32_t)app->tel_shutter_num);
        (void)cine_str_append(v_sh, sp, sizeof(v_sh), "\"");
    } else {
        (void)cine_str_append(v_sh, 0, sizeof(v_sh), "---");
    }

    if (app->tel_fnum100 > 0) {
        int w = app->tel_fnum100 / 100;
        int d = (app->tel_fnum100 % 100) / 10;
        int ap = cine_str_append(v_ap, 0, sizeof(v_ap), "F");
        ap = cine_uint_append(v_ap, ap, sizeof(v_ap), (uint32_t)w);
        if (w < 10) {
            ap = cine_str_append(v_ap, ap, sizeof(v_ap), ".");
            (void)cine_uint_append(v_ap, ap, sizeof(v_ap), (uint32_t)d);
        }
    } else {
        (void)cine_str_append(v_ap, 0, sizeof(v_ap), "F--");
    }

    if (app->lp_sel > 0 && !app->lp_ab_orig) {
        (void)cine_utf8_copy(v_lut, 0, sizeof(v_lut), app->look_names[app->lp_sel], 10);
    } else {
        (void)cine_str_append(v_lut, 0, sizeof(v_lut), "Stock");
    }

    if (app->tel_wb_mode == 14 && app->tel_wb_kelvin > 0) {
        int wp = cine_uint_append(v_wb, 0, sizeof(v_wb), (uint32_t)app->tel_wb_kelvin);
        (void)cine_str_append(v_wb, wp, sizeof(v_wb), "K");
    } else {
        const char *wbs = "AWB";
        switch (app->tel_wb_mode) {
            case 2:  wbs = "DAY";  break;
            case 3:  wbs = "SHD";  break;
            case 4:  wbs = "CLD";  break;
            case 5:  case 6: case 7: case 8: wbs = "FLR"; break;
            case 9:  wbs = "TNG";  break;
            case 10: wbs = "FLSH"; break;
            case 11: wbs = "C1";   break;
            case 12: wbs = "C2";   break;
            case 13: wbs = "C3";   break;
            default: wbs = (app->tel_wb_mode == 1) ? "AWB" : "---"; break;
        }
        (void)cine_str_append(v_wb, 0, sizeof(v_wb), wbs);
    }

    int cur = app->cm_item;

    /* 2. Top 3 VENICE Tiles: Small Label ON TOP, Huge Crisp White Value BELOW */
    static const char kTopHdr[3][10] = { "Bitrate", "ISO", "Shutter" };
    const char *top_vals[3] = { v_cod, v_iso, v_sh };
    for (int i = 0; i < 3; i++) {
        int bx = i * 213;
        if (cur == i) {
            ui_rect(ui, bx + 4, 4, 204, 129, COL_PURE_BLK, CINE_COL_AMBER, 2);
        }
        ui_text(ui, bx + 4, 14, 204, 26, kTopHdr[i], COL_FX6_DIM, HALIGN_CENTER, 0.78f);
        ui_text(ui, bx + 4, 48, 204, 78, top_vals[i], CINE_COL_TEXT_WHITE, HALIGN_CENTER, 1.56f);
    }

    /* 3. Middle VENICE Charcoal Telemetry Band (y = 140..340) */
    char tcg[24];
    int hh = app->tel_rec_sec / 3600;
    int mm = (app->tel_rec_sec % 3600) / 60;
    int ss = app->tel_rec_sec % 60;
    int tp = cine_str_append(tcg, 0, sizeof(tcg), "TCG  ");
    if (hh < 10) tp = cine_str_append(tcg, tp, sizeof(tcg), "0");
    tp = cine_uint_append(tcg, tp, sizeof(tcg), (uint32_t)hh);
    tp = cine_str_append(tcg, tp, sizeof(tcg), ":");
    if (mm < 10) tp = cine_str_append(tcg, tp, sizeof(tcg), "0");
    tp = cine_uint_append(tcg, tp, sizeof(tcg), (uint32_t)mm);
    tp = cine_str_append(tcg, tp, sizeof(tcg), ":");
    if (ss < 10) tp = cine_str_append(tcg, tp, sizeof(tcg), "0");
    (void)cine_uint_append(tcg, tp, sizeof(tcg), (uint32_t)ss);
    ui_text(ui, 18, 152, 330, 44, tcg, CINE_COL_TEXT_WHITE, HALIGN_LEFT, 1.18f);

    /* Right Top: Batt % */
    char bat_buf[18];
    if (app->tel_batt >= 0) {
        int bp = cine_str_append(bat_buf, 0, sizeof(bat_buf), "Batt  ");
        bp = cine_uint_append(bat_buf, bp, sizeof(bat_buf), (uint32_t)app->tel_batt);
        (void)cine_str_append(bat_buf, bp, sizeof(bat_buf), "%");
    } else {
        (void)cine_str_append(bat_buf, 0, sizeof(bat_buf), "Batt  --");
    }
    const unsigned char *bat_col = (app->tel_batt >= 0 && app->tel_batt <= 15)
        ? CINE_COL_RED : CINE_COL_TEXT_WHITE;
    ui_text(ui, 440, 158, 180, 34, bat_buf, bat_col, HALIGN_RIGHT, 0.88f);

    /* Middle Rows: Stby (neon green) / REC (red) + Live XAVC S 4K/HD + FPS + Active Bitrate + 4:2:2 */
    ui_text(ui, 32, 212, 110, 38, app->tel_is_rec ? "REC" : "Stby",
            app->tel_is_rec ? CINE_COL_RED : COL_NEON_GRN, HALIGN_LEFT, 0.96f);

    const char *fps_s = "";
    /* 100% Hardware-verified FW 2.03:
     *   0x010704fd == 1 is NTSC, 0 is PAL
     *   FPS (0x01070cd9 / 0x01071468): 1=60p/50p, 2=30p/25p, 3=24p, 4=120p/100p
     *   BR  (0x01071459 / 0x01071469): 14=100M, 11=60M, 10=50M, 6=25M, 4=16M */
    int is_ntsc = (app->tel_mov_pal != 0);
    if (app->tel_mov_fps == 1)      fps_s = is_ntsc ? "60p"  : "50p";
    else if (app->tel_mov_fps == 2) fps_s = is_ntsc ? "30p"  : "25p";
    else if (app->tel_mov_fps == 3) fps_s = "24p";
    else if (app->tel_mov_fps == 4) fps_s = is_ntsc ? "120p" : "100p";

    int br_mbps = 0;
    if (app->tel_mov_br == 14)      br_mbps = 100;
    else if (app->tel_mov_br == 11) br_mbps = 60;
    else if (app->tel_mov_br == 10) br_mbps = 50;
    else if (app->tel_mov_br == 6)  br_mbps = 25;
    else if (app->tel_mov_br == 4)  br_mbps = 16;

    int is_stock_50m = (br_mbps == 50);
    int is_stock_100m = (br_mbps == 100);
    /* Reflect active ABayCine upgraded VENC bitrate */
    if (app->tel_mov_fmt == 11 && is_stock_100m) {
        if (app->venc_bitrate == 2)      br_mbps = 200;
        else if (app->venc_bitrate == 1) br_mbps = 150;
    } else if (app->tel_mov_fmt == 10 && is_stock_50m) {
        if (app->venc_bitrate == 2)      br_mbps = 194;
        else if (app->venc_bitrate == 1) br_mbps = 100;
    } else if (app->tel_mov_fmt == 10 && is_stock_100m && app->tel_mov_fps == 4) {
        if (app->venc_bitrate == 2)      br_mbps = 200;
        else if (app->venc_bitrate == 1) br_mbps = 150;
    }

    char row1[32], row2[36];
    int r1 = cine_str_append(row1, 0, sizeof(row1), "FF  ");
    if (app->tel_mov_fmt == 11)      r1 = cine_str_append(row1, r1, sizeof(row1), "XAVC S 4K");
    else if (app->tel_mov_fmt == 10) r1 = cine_str_append(row1, r1, sizeof(row1), "XAVC S HD");
    else if (app->tel_mov_fmt == 3)  r1 = cine_str_append(row1, r1, sizeof(row1), "AVCHD");
    else                             r1 = cine_str_append(row1, r1, sizeof(row1), "XAVC S");
    if (fps_s[0]) {
        r1 = cine_str_append(row1, r1, sizeof(row1), "  ");
        (void)cine_str_append(row1, r1, sizeof(row1), fps_s);
    }

    int r2 = 0;
    if (br_mbps > 0) {
        r2 = cine_uint_append(row2, r2, sizeof(row2), (uint32_t)br_mbps);
        r2 = cine_str_append(row2, r2, sizeof(row2), "M  ");
    }
    int is_422_active = (app->venc_422 >= 2 && app->tel_mov_fmt == 11 && is_stock_100m) ||
                        (app->venc_422 >= 1 && app->tel_mov_fmt == 10 && (is_stock_50m || (is_stock_100m && app->tel_mov_fps == 4)));
    (void)cine_str_append(row2, r2, sizeof(row2),
                          is_422_active ? "4:2:2 10bit" : "4:2:0 8bit");

    ui_text(ui, 170, 208, 370, 28, row1, CINE_COL_TEXT_WHITE, HALIGN_LEFT, 0.78f);
    ui_text(ui, 170, 246, 370, 28, row2,
            is_422_active ? CINE_COL_AMBER : CINE_COL_TEXT_WHITE, HALIGN_LEFT, 0.78f);

    /* Vertical 2-Channel VENICE / FX6 Audio VU Meter (15 native Sony dB segments + Peak Hold) */
    static const unsigned char COL_VU_OFF[4]  = {  24,  24,  26, 255 };
    static const unsigned char COL_VU_TICK[4] = { 130, 134, 140, 255 };
    int vu_lv[2] = { app->tel_audio_l,    app->tel_audio_r };
    int vu_pk[2] = { app->tel_audio_pk_l, app->tel_audio_pk_r };
    for (int ch = 0; ch < 2; ch++) {
        int vx = 570 + ch * 24;
        for (int s = 0; s < 15; s++) {
            int sy = 260 - s * 5; /* s=0 bottom (260), s=14 top (190), 3px bar + 2px gap */
            int lit = (s < vu_lv[ch]) || (vu_pk[ch] > 0 && s == (vu_pk[ch] - 1));
            const unsigned char *sc = COL_VU_OFF;
            if (lit) {
                if (s >= 13)      sc = CINE_COL_RED;   /* -3dB .. 0dB clip */
                else if (s >= 10) sc = CINE_COL_AMBER; /* -12dB .. -6dB */
                else              sc = COL_NEON_GRN;   /* safe green zone */
            }
            ui_rect(ui, vx, sy, 16, 3, sc, 0, 0);
        }
    }
    /* Subtle VENICE center dB reference ticks between CH1 and CH2 (-12dB, -6dB, 0dB) */
    ui_rect(ui, 589, 211, 2, 2, COL_VU_TICK, 0, 0);
    ui_rect(ui, 589, 201, 2, 2, CINE_COL_AMBER, 0, 0);
    ui_rect(ui, 589, 191, 2, 2, CINE_COL_RED, 0, 0);
    ui_text(ui, 570, 267, 16, 18, "1", COL_FX6_DIM, HALIGN_CENTER, 0.56f);
    ui_text(ui, 594, 267, 16, 18, "2", COL_FX6_DIM, HALIGN_CENTER, 0.56f);

    /* Bottom-Right of Charcoal Band: REC Auto Lock + [EXIT] */
    const char *lk_str = "Lock: OFF";
    if (app->rec_lock_mode == 1)      lk_str = "Lock: AWB";
    else if (app->rec_lock_mode == 2) lk_str = "Lock: AE";
    else if (app->rec_lock_mode == 3) lk_str = "Lock: BOTH";
    ui_text(ui, 360, 298, 155, 30, lk_str,
            app->rec_lock_mode ? CINE_COL_AMBER : COL_FX6_DIM, HALIGN_RIGHT, 0.74f);
    ui_text(ui, 530, 298, 90, 30, "[EXIT]", CINE_COL_TEXT_WHITE, HALIGN_RIGHT, 0.74f);

    /* 4. Bottom 3 VENICE Tiles: Huge Crisp White Value ON TOP, Small Label BELOW */
    static const char kBotHdr[3][10] = { "Iris", "Look", "WB" };
    const char *bot_vals[3] = { v_ap, v_lut, v_wb };
    for (int i = 0; i < 3; i++) {
        int bx = i * 213;
        if (cur == (i + 3)) {
            ui_rect(ui, bx + 4, 347, 204, 129, COL_PURE_BLK, CINE_COL_AMBER, 2);
        }
        ui_text(ui, bx + 4, 356, 204, 78, bot_vals[i], CINE_COL_TEXT_WHITE, HALIGN_CENTER, (i == 1) ? 1.05f : 1.56f);
        ui_text(ui, bx + 4, 442, 204, 26, kBotHdr[i], COL_FX6_DIM, HALIGN_CENTER, 0.78f);
    }

    ui_end_frame(ui);
    ui_set_visible(ui, 1);
}

/* =========================================================================
 * Clean Cinema Live View Overlays (Guides, Markers, Tally, ARRI IRE Legend)
 * ========================================================================= */
void cine_hud_render(struct cine_app *app) {
    struct ui_ctx *ui = &app->ui;
    if (app->playback_active || app->hud_suppressed) {
        ui_set_visible(ui, 0);
        return;
    }

    int need_hud = (app->frame_guide != GUIDE_OFF ||
                    app->center_mark != 0 ||
                    app->rec_tally != 0 ||
                    app->fc_mode > 0 ||
                    app->dbl_auto_stage > 0 ||
                    app->dbl_busy != 0 ||
                    app->dbl_saved_until_ms != 0u);
    if (!need_hud) {
        ui_set_visible(ui, 0);
        return;
    }

    ui_begin_frame(ui);

    /* 1. All 16 Real Aspect Ratio Frame Guides (+ optional 50% Cinema Matte Shading) */
    int gx = 0, gy = 36, gw = 640, gh = 408;
    guide_rect(app->frame_guide, &gx, &gy, &gw, &gh);
    if (app->frame_guide != GUIDE_OFF) {
        if (gx == 0) {
            /* Letterbox (horizontal bars) */
            if (app->matte_dim) {
                if (gy > 36) ui_rect(ui, 0, 36, 640, gy - 36, CINE_COL_MATTE, 0, 0);
                if (gy + gh < 444) ui_rect(ui, 0, gy + gh, 640, 444 - (gy + gh), CINE_COL_MATTE, 0, 0);
            }
            ui_rect(ui, 12, gy, 616, 1, CINE_COL_GUIDE, 0, 0);
            ui_rect(ui, 12, gy + gh, 616, 1, CINE_COL_GUIDE, 0, 0);
        } else {
            /* Pillarbox (vertical bars) */
            if (app->matte_dim) {
                ui_rect(ui, 0, 36, gx, 408, CINE_COL_MATTE, 0, 0);
                ui_rect(ui, gx + gw, 36, 640 - (gx + gw), 408, CINE_COL_MATTE, 0, 0);
            }
            ui_rect(ui, gx, 36, 1, 408, CINE_COL_GUIDE, 0, 0);
            ui_rect(ui, gx + gw, 36, 1, 408, CINE_COL_GUIDE, 0, 0);
        }
    }

    /* 2. 4 White L-Shaped Cinema Corner Brackets (aligned to active guide!) */
    if (app->center_mark == 2 || app->center_mark == 3) {
        int lx0 = gx + 14, lx1 = gx + gw - 14;
        int ly0 = gy + 12, ly1 = gy + gh - 12;
        ui_rect(ui, lx0, ly0, 22, 2, CINE_COL_GUIDE, 0, 0);
        ui_rect(ui, lx0, ly0, 2, 22, CINE_COL_GUIDE, 0, 0);
        ui_rect(ui, lx1 - 22, ly0, 22, 2, CINE_COL_GUIDE, 0, 0);
        ui_rect(ui, lx1 - 2,  ly0, 2, 22, CINE_COL_GUIDE, 0, 0);
        ui_rect(ui, lx0, ly1 - 2, 22, 2, CINE_COL_GUIDE, 0, 0);
        ui_rect(ui, lx0, ly1 - 22, 2, 22, CINE_COL_GUIDE, 0, 0);
        ui_rect(ui, lx1 - 22, ly1 - 2, 22, 2, CINE_COL_GUIDE, 0, 0);
        ui_rect(ui, lx1 - 2,  ly1 - 22, 2, 22, CINE_COL_GUIDE, 0, 0);
    }

    /* 3. Center Crosshair (when Markers = CROSS or BOTH) */
    if (app->center_mark == 1 || app->center_mark == 3) {
        ui_rect(ui, 311, 240, 19, 2, CINE_COL_AMBER, 0, 0);
        ui_rect(ui, 319, 231, 2, 19, CINE_COL_AMBER, 0, 0);
    }

    /* 4. Real Live 4-Edge Red REC Tally Frame (Sony FX3/FX6 style — lights up ONLY while recording!) */
    if ((app->rec_tally == 2 || app->rec_tally == 3) && app->tel_is_rec) {
        ui_rect(ui, 0, 36, 640, 3, CINE_COL_RED, 0, 0);
        ui_rect(ui, 0, 441, 640, 3, CINE_COL_RED, 0, 0);
        ui_rect(ui, 0, 36, 3, 408, CINE_COL_RED, 0, 0);
        ui_rect(ui, 637, 36, 3, 408, CINE_COL_RED, 0, 0);
    }

    /* 4b. Hardware LCD False Color 15-step IRE Legend (drawn on Live View when active) */
    if (app->fc_mode > 0 && app->rec_tally != 2) {
        cine_fc_render_legend(app, ui);
    }

    /* 4c. Live View MINI HUD (Top Status Bar + Bottom 6-Tile Strip) */
    if (app->rec_tally == 2) {
        /* Top Cinema Strip (y = 0..34) */
        ui_rect(ui, 0, 0, 640, 34, CINE_COL_BG_DARK, 0, 0);

        /* Left: STBY / REC + live elapsed MM:SS */
        char rec_buf[20];
        if (app->tel_is_rec) {
            int mm = app->tel_rec_sec / 60;
            int ss = app->tel_rec_sec % 60;
            int rp = cine_str_append(rec_buf, 0, sizeof(rec_buf), "REC ");
            if (mm < 10) rp = cine_str_append(rec_buf, rp, sizeof(rec_buf), "0");
            rp = cine_uint_append(rec_buf, rp, sizeof(rec_buf), (uint32_t)mm);
            rp = cine_str_append(rec_buf, rp, sizeof(rec_buf), ":");
            if (ss < 10) rp = cine_str_append(rec_buf, rp, sizeof(rec_buf), "0");
            (void)cine_uint_append(rec_buf, rp, sizeof(rec_buf), (uint32_t)ss);
            ui_rect(ui, 8, 5, 114, 24, CINE_COL_RED, 0, 0);
            ui_text(ui, 10, 5, 110, 24, rec_buf, CINE_COL_TEXT_WHITE, HALIGN_CENTER, 0.72f);
        } else {
            ui_rect(ui, 8, 5, 86, 24, CINE_COL_BG_CARD, CINE_COL_BORDER, 1);
            ui_text(ui, 10, 5, 82, 24, "STBY", CINE_COL_TEXT_DIM, HALIGN_CENTER, 0.72f);
        }

        /* Codec / VENC Badge */
        char cod_buf[24];
        int cp = 0;
        if (app->venc_bitrate == 2)      cp = cine_str_append(cod_buf, cp, sizeof(cod_buf), "200M");
        else if (app->venc_bitrate == 1) cp = cine_str_append(cod_buf, cp, sizeof(cod_buf), "150M");
        else                             cp = cine_str_append(cod_buf, cp, sizeof(cod_buf), "STOCK");
        if (app->venc_422) {
            (void)cine_str_append(cod_buf, cp, sizeof(cod_buf), " 10b422");
        }
        ui_rect(ui, 130, 5, 152, 24, CINE_COL_BG_CARD,
                (app->venc_bitrate || app->venc_422) ? CINE_COL_AMBER : CINE_COL_BORDER, 1);
        ui_text(ui, 132, 5, 148, 24, cod_buf,
                (app->venc_bitrate || app->venc_422) ? CINE_COL_AMBER : CINE_COL_TEXT_WHITE,
                HALIGN_CENTER, 0.66f);

        /* Live Lock Badges (AWB-L / AE-L) */
        if (app->tel_awbl_active || app->tel_ael_active || app->rec_awb_locked || app->rec_ae_locked) {
            char lkb[20];
            int lp = 0;
            if (app->tel_awbl_active || app->rec_awb_locked) {
                lp = cine_str_append(lkb, lp, sizeof(lkb), "AWB-L");
            }
            if (app->tel_ael_active || app->rec_ae_locked) {
                if (lp > 0) lp = cine_str_append(lkb, lp, sizeof(lkb), " ");
                (void)cine_str_append(lkb, lp, sizeof(lkb), "AE-L");
            }
            ui_rect(ui, 290, 5, 120, 24, CINE_COL_AMBER, 0, 0);
            ui_text(ui, 292, 5, 116, 24, lkb, CINE_COL_TEXT_DARK, HALIGN_CENTER, 0.66f);
        }

        /* Right: Battery % */
        char bat_buf[16];
        if (app->tel_batt >= 0) {
            int bp = cine_str_append(bat_buf, 0, sizeof(bat_buf), "BAT ");
            bp = cine_uint_append(bat_buf, bp, sizeof(bat_buf), (uint32_t)app->tel_batt);
            (void)cine_str_append(bat_buf, bp, sizeof(bat_buf), "%");
        } else {
            (void)cine_str_append(bat_buf, 0, sizeof(bat_buf), "BAT --");
        }
        const unsigned char *bat_col = (app->tel_batt >= 0 && app->tel_batt <= 15)
            ? CINE_COL_RED : CINE_COL_TEAL;
        ui_rect(ui, 536, 5, 96, 24, CINE_COL_BG_CARD, CINE_COL_BORDER, 1);
        ui_text(ui, 538, 5, 92, 24, bat_buf, bat_col, HALIGN_CENTER, 0.66f);

        /* Bottom FX "Big 6" Tiles (6 tiles x 104px + 2px gaps across 640px, y = 434..478) */
        char v_sh[16], v_ap[12], v_iso[16], v_wb[14], v_lk[12], v_lut[16];

        /* 1. SHUTTER */
        if (app->tel_shutter_num > 0 && app->tel_shutter_den > 1) {
            int sp = cine_uint_append(v_sh, 0, sizeof(v_sh), (uint32_t)app->tel_shutter_num);
            sp = cine_str_append(v_sh, sp, sizeof(v_sh), "/");
            (void)cine_uint_append(v_sh, sp, sizeof(v_sh), (uint32_t)app->tel_shutter_den);
        } else if (app->tel_shutter_num > 0) {
            int sp = cine_uint_append(v_sh, 0, sizeof(v_sh), (uint32_t)app->tel_shutter_num);
            (void)cine_str_append(v_sh, sp, sizeof(v_sh), "\"");
        } else {
            (void)cine_str_append(v_sh, 0, sizeof(v_sh), "---");
        }

        /* 2. IRIS (F-number x 100) */
        if (app->tel_fnum100 > 0) {
            int w = app->tel_fnum100 / 100;
            int d = (app->tel_fnum100 % 100) / 10;
            int ap = cine_str_append(v_ap, 0, sizeof(v_ap), "F");
            ap = cine_uint_append(v_ap, ap, sizeof(v_ap), (uint32_t)w);
            if (w < 10) {
                ap = cine_str_append(v_ap, ap, sizeof(v_ap), ".");
                (void)cine_uint_append(v_ap, ap, sizeof(v_ap), (uint32_t)d);
            }
        } else {
            (void)cine_str_append(v_ap, 0, sizeof(v_ap), "F--");
        }

        /* 3. ISO */
        if (app->tel_iso > 0) {
            int ip = 0;
            if (app->tel_iso_auto) ip = cine_str_append(v_iso, ip, sizeof(v_iso), "A ");
            (void)cine_uint_append(v_iso, ip, sizeof(v_iso), (uint32_t)app->tel_iso);
        } else if (app->tel_iso_auto) {
            (void)cine_str_append(v_iso, 0, sizeof(v_iso), "AUTO");
        } else {
            (void)cine_str_append(v_iso, 0, sizeof(v_iso), "---");
        }

        /* 4. WB */
        if (app->tel_wb_mode == 14 && app->tel_wb_kelvin > 0) {
            int wp = cine_uint_append(v_wb, 0, sizeof(v_wb), (uint32_t)app->tel_wb_kelvin);
            (void)cine_str_append(v_wb, wp, sizeof(v_wb), "K");
        } else {
            const char *wbs = "AWB";
            switch (app->tel_wb_mode) {
                case 2:  wbs = "DAY";  break;
                case 3:  wbs = "SHD";  break;
                case 4:  wbs = "CLD";  break;
                case 5:  case 6: case 7: case 8: wbs = "FLR"; break;
                case 9:  wbs = "TNG";  break;
                case 10: wbs = "FLSH"; break;
                case 11: wbs = "C1";   break;
                case 12: wbs = "C2";   break;
                case 13: wbs = "C3";   break;
                default: wbs = (app->tel_wb_mode == 1) ? "AWB" : "---"; break;
            }
            (void)cine_str_append(v_wb, 0, sizeof(v_wb), wbs);
        }

        /* 5. REC LOCK */
        const char *lks = "OFF";
        if (app->rec_lock_mode == 1)      lks = "AWB";
        else if (app->rec_lock_mode == 2) lks = "AE";
        else if (app->rec_lock_mode == 3) lks = "AWB+AE";
        (void)cine_str_append(v_lk, 0, sizeof(v_lk), lks);

        /* 6. LOOK */
        if (app->lp_sel > 0 && !app->lp_ab_orig) {
            (void)cine_utf8_copy(v_lut, 0, sizeof(v_lut), app->look_names[app->lp_sel], 8);
        } else {
            (void)cine_str_append(v_lut, 0, sizeof(v_lut), "STOCK");
        }

        /* Solid opaque bottom backdrop so Sony's stock bottom exposure bar never bleeds through */
        ui_rect(ui, 0, 430, 640, 50, CINE_COL_SOLID_BLK, 0, 0);

        static const char kTileHdr[6][8] = { "SHUTTER", "IRIS", "ISO", "WB", "REC LCK", "LOOK" };
        const char *vals[6] = { v_sh, v_ap, v_iso, v_wb, v_lk, v_lut };
        for (int t = 0; t < 6; t++) {
            int tx = 4 + t * 106;
            const unsigned char *vcol = CINE_COL_TEXT_WHITE;
            if (t == 4 && app->rec_lock_mode > 0) vcol = CINE_COL_AMBER;
            if (t == 5 && app->lp_sel > 0 && !app->lp_ab_orig) vcol = CINE_COL_AMBER;
            ui_rect(ui, tx, 434, 102, 42, CINE_COL_BG_DARK, CINE_COL_BORDER, 1);
            ui_text(ui, tx + 2, 435, 98, 16, kTileHdr[t], CINE_COL_TEXT_DIM, HALIGN_CENTER, 0.52f);
            ui_text(ui, tx + 2, 450, 98, 25, vals[t], vcol, HALIGN_CENTER, 0.72f);
        }
    }

    /* 5. Canon/Fuji Auto Double Exposure Live View Pill */
    if (app->dbl_busy || app->dbl_auto_stage > 0 || app->dbl_saved_until_ms) {
        ui_rounded_pill(ui, 130, 44, 380, 34, CINE_COL_BG_GLASS);
        char msg[56];
        int mp = 0;
        if (app->dbl_busy) {
            mp = cine_str_append(msg, mp, sizeof(msg), "DBL BLENDING... ");
            mp = cine_uint_append(msg, mp, sizeof(msg), (uint32_t)app->dbl_pct);
            (void)cine_str_append(msg, mp, sizeof(msg), "%");
            int fw = (360 * app->dbl_pct) / 100;
            if (fw < 8) fw = 8;
            ui_rounded_pill(ui, 140, 72, fw, 4, CINE_COL_AMBER);
        } else if (app->dbl_saved_until_ms) {
            mp = cine_str_append(msg, mp, sizeof(msg), "DBL SAVED /DOUBLE/");
            (void)cine_str_append(msg, mp, sizeof(msg), app->dbl_out_name);
        } else if (app->dbl_auto_stage == 1) {
            (void)cine_str_append(msg, 0, sizeof(msg), "DBL 1/2 : SHOOT PHOTO 1");
        } else {
            mp = cine_str_append(msg, mp, sizeof(msg), "DBL 2/2 : SHOOT PHOTO 2 (");
            mp = cine_str_append(msg, mp, sizeof(msg), app->dbl_name_a);
            (void)cine_str_append(msg, mp, sizeof(msg), ")");
        }
        ui_text(ui, 136, 44, 368, 30, msg, CINE_COL_AMBER, HALIGN_CENTER, 0.70f);
    }

    ui_end_frame(ui);
    ui_set_visible(ui, 1);
}

