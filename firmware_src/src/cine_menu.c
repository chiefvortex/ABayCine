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

#undef cine_menu_render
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

#define CM_UI_HAS_SHADOW (sizeof(struct ui_ctx) >= 76800u)

struct cm_ui_cache {
    uint32_t tab_sig;
    uint32_t layer_lo;
    uint32_t layer_hi;
    uint32_t layer_id;
    int16_t  pill_fw;
    uint8_t  valid;
    uint8_t  attached;
    uint8_t  used_panels;
    uint8_t  used_labels;
    uint8_t  badge_amber;
    uint8_t  col0;
    int8_t   sel_tab;
    uint8_t  content_tab;
    int8_t   foc_item;
    uint8_t  pill_mode;
    uint8_t  tab_state[CM_TAB_COUNT];
    uint8_t  pad[3];
};

_Static_assert(sizeof(struct cm_ui_cache) <= 64,
               "struct cm_ui_cache exceeds 64-byte cm_ui_cache budget");
_Static_assert(sizeof(struct cm_ui_cache) <= sizeof(((struct cine_app *)0)->cm_ui_cache),
               "app->cm_ui_cache too small for struct cm_ui_cache");
_Static_assert(__builtin_offsetof(struct cine_app, status_magic) == 0,
               "status_magic must remain at offset 0 of struct cine_app");

static int cmfast_cstr_eq(const char *a, const char *b) {
    while (*a && *b) {
        if (*a != *b) return 0;
        a++;
        b++;
    }
    return *a == *b;
}

static void cmfast_cache_zero(struct cm_ui_cache *dst) {
    uint32_t *d = (uint32_t *)(void *)dst;
    for (uint32_t i = 0u; i < (uint32_t)(sizeof(*dst) / 4u); i++) {
        d[i] = 0u;
        __asm__ volatile("" : "+r"(d));
    }
}

static void cmfast_cache_copy(struct cm_ui_cache *dst, const struct cm_ui_cache *src) {
    uint32_t *d = (uint32_t *)(void *)dst;
    const uint32_t *s = (const uint32_t *)(const void *)src;
    for (uint32_t i = 0u; i < (uint32_t)(sizeof(*dst) / 4u); i++) {
        d[i] = s[i];
        __asm__ volatile("" : "+r"(d));
    }
}

static uint32_t cmfast_calc_tab_sig(const struct cine_app *app, int tab) {
    if (tab == CM_TAB_HUD) {
        uint32_t fg = (app->frame_guide >= 0 && app->frame_guide < GUIDE_COUNT)
                          ? (uint32_t)app->frame_guide : 0u;
        uint32_t md = (app->matte_dim != 0) ? 1u : 0u;
        uint32_t cm = (app->center_mark >= 1 && app->center_mark <= 3)
                          ? (uint32_t)app->center_mark : 0u;
        uint32_t rt = (app->rec_tally >= 1 && app->rec_tally <= 3)
                          ? (uint32_t)app->rec_tally : 0u;
        return fg | (md << 5) | (cm << 6) | (rt << 8);
    }
    if (tab == CM_TAB_LOOK) {
        int32_t slot = (app->lp_sel > 0) ? app->lp_sel : app->lp_last_sel;
        uint32_t st = (slot >= 1 && slot <= app->lp_active_count && slot < LP_TOTAL_ITEMS)
                          ? (uint32_t)app->slot_adj[slot].strength10 : 10u;
        uint32_t ab = (app->lp_sel == 0) ? 0u : (app->lp_ab_orig ? 2u : 1u);
        uint32_t fc = (app->fc_mode >= 1 && app->fc_mode <= 4)
                          ? (uint32_t)app->fc_mode : 0u;
        return st | (ab << 8) | (fc << 10);
    }
    if (tab == CM_TAB_CINE) {
        uint32_t br = (app->venc_bitrate == 1 || app->venc_bitrate == 2)
                          ? (uint32_t)app->venc_bitrate : 0u;
        uint32_t c4 = (app->venc_422 == 1 || app->venc_422 == 2)
                          ? (uint32_t)app->venc_422 : 0u;
        uint32_t rl = (app->rec_lock_mode >= 1 && app->rec_lock_mode <= 3)
                          ? (uint32_t)app->rec_lock_mode : 0u;
        uint32_t og = app->venc_opengate ? (app->og_tkhd_hooked ? 2u : 1u) : 0u;
        return br | (c4 << 2) | (rl << 4) | (og << 6);
    }
    if (tab == CM_TAB_PHOTO) {
        return (app->dbl_auto_stage != 0) ? 1u : 0u;
    }
    return ((app->opt_hold_trash != 0) ? 1u : 0u) |
           ((app->opt_swipe_picker != 0) ? 2u : 0u) |
           ((app->opt_swipe_menu != 0) ? 4u : 0u);
}

static void cmfast_format_pill_msg(const struct cine_app *app, char msg[56]) {
    int mp = 0;
    msg[0] = '\0';
    if (app->dbl_busy) {
        mp = cine_str_append(msg, mp, 56, "DBL BLENDING... ");
        mp = cine_uint_append(msg, mp, 56, (uint32_t)app->dbl_pct);
        (void)cine_str_append(msg, mp, 56, "%");
    } else if (app->dbl_saved_until_ms) {
        mp = cine_str_append(msg, mp, 56, "DBL SAVED /DOUBLE/");
        (void)cine_str_append(msg, mp, 56, app->dbl_out_name);
    } else if (app->dbl_auto_stage == 1) {
        (void)cine_str_append(msg, 0, 56, "DBL 1/2 : SHOOT PHOTO 1");
    } else {
        mp = cine_str_append(msg, mp, 56, "DBL 2/2 : SHOOT PHOTO 2 (");
        mp = cine_str_append(msg, mp, 56, app->dbl_name_a);
        (void)cine_str_append(msg, mp, 56, ")");
    }
}

static void cmfast_patch_pill_color(struct ui_ctx *ui, int idx,
                                    int x, int y, int w, int h,
                                    const unsigned char fill[4]) {
    if (CM_UI_HAS_SHADOW) {
        int saved = ui->used_panels;
        ui->used_panels = idx;
        ui_rounded_pill(ui, x, y, w, h, fill);
        ui->used_panels = saved;
    } else {
        ((color_fn)FN_PANEL_SET_COLOR)(ui->panels[idx], fill);
        ((color_fn)FN_PANEL_SET_COLOR)(ui->panels[idx + 1], fill);
    }
}

static void cmfast_patch_rect_w(struct ui_ctx *ui, int idx,
                                int x, int y, int w, int h,
                                const unsigned char fill[4]) {
    if (CM_UI_HAS_SHADOW) {
        int saved = ui->used_panels;
        ui->used_panels = idx;
        ui_rect(ui, x, y, w, h, fill, 0, 0);
        ui->used_panels = saved;
    } else {
        (void)x;
        (void)y;
        (void)fill;
        ((size_fn)FN_PANEL_SET_SIZE)(ui->panels[idx], (float)w, (float)h);
    }
}

static void cmfast_patch_label(struct ui_ctx *ui, int idx,
                               int x, int y, int w, int h,
                               const char *txt, const unsigned char col[4],
                               uint32_t halign, float scale,
                               int upd_col, int upd_txt) {
    if (!upd_col && !upd_txt) return;
    char clean[56];
    if (upd_txt) {
        (void)cine_utf8_copy(clean, 0, 56, txt ? txt : "", 55);
        if (!upd_col && cmfast_cstr_eq(ui->label_cache[idx], clean)) return;
    }
    if (CM_UI_HAS_SHADOW) {
        int saved = ui->used_labels;
        ui->used_labels = idx;
        ui_text(ui, x, y, w, h, upd_txt ? clean : ui->label_cache[idx],
                col, halign, scale);
        ui->used_labels = saved;
    } else {
        void *l = ui->labels[idx];
        if (upd_col) {
            ((color_fn)FN_WIDGET_SET_COLOR)(l, col);
        }
        if (upd_txt && !cmfast_cstr_eq(ui->label_cache[idx], clean)) {
            (void)cine_str_append(ui->label_cache[idx], 0, 56, clean);
            ((text_fn)FN_LABEL_SET_TEXT)(l, ui->label_cache[idx]);
        }
    }
}

static void cmfast_sync_pool_tail(struct ui_ctx *ui, int prev_panels, int prev_labels) {
    if (CM_UI_HAS_SHADOW) {
        ui_end_frame(ui);
        return;
    }
    const float off[2] = { -1000.0f, -1000.0f };
    for (int i = ui->used_panels; i < prev_panels; i++) {
        void *p = ui->panels[i];
        ((vec2_fn)FN_WIDGET_SET_POS)(p, off);
        ((size_fn)FN_PANEL_SET_SIZE)(p, 0.0f, 0.0f);
    }
    for (int i = ui->used_labels; i < prev_labels; i++) {
        void *l = ui->labels[i];
        ((vec2_fn)FN_WIDGET_SET_POS)(l, off);
        if (ui->label_cache[i][0] != '\0') {
            ui->label_cache[i][0] = '\0';
            ((text_fn)FN_LABEL_SET_TEXT)(l, "");
        }
    }
}

void cine_menu_render_fast(struct cine_app *app) {
    struct ui_ctx *ui = &app->ui;
    struct cm_ui_cache *c = (struct cm_ui_cache *)(void *)app->cm_ui_cache;

    int font_corrupt = (ui->attached != 0 &&
                        *(const uint32_t *)(const void *)(ui->labels[0] + 0x2b4u) == 0u);
    if (font_corrupt) {
        for (int i = 0; i < UI_MAX_LABELS; i++) {
            ui->label_cache[i][0] = '\0';
            __asm__ volatile("" : : "r"(i) : "memory");
        }
        if (CM_UI_HAS_SHADOW) {
            uint8_t *sh_beg = (uint8_t *)(void *)ui->label_cache + sizeof(ui->label_cache);
            uint8_t *sh_end = (uint8_t *)(void *)ui + sizeof(*ui);
            while (sh_beg < sh_end) {
                *sh_beg++ = 0u;
                __asm__ volatile("" : "+r"(sh_beg));
            }
        }
    }

    int abnormal = (app->lp_sel < 0 || app->lp_sel >= LP_TOTAL_ITEMS ||
                    app->lp_active_count < 0 || app->lp_active_count > LP_MAX_SLOTS);

    struct cm_ui_cache cur;
    cmfast_cache_zero(&cur);
    uint64_t lptr = (uint64_t)(uintptr_t)ui->layer;
    cur.layer_lo = (uint32_t)lptr;
    cur.layer_hi = (uint32_t)(lptr >> 32);
    cur.layer_id = ui->layer_id;
    cur.attached = (uint8_t)(ui->attached != 0);

    char badge[36];
    badge[0] = '\0';
    if (!abnormal) {
        if (app->lp_sel == 0 || app->lp_ab_orig) {
            (void)cine_str_append(badge, 0, 36, "STOCK");
        } else {
            (void)cine_utf8_copy(badge, 0, 36, app->look_names[app->lp_sel], 16);
        }
        cur.badge_amber = (app->lp_sel > 0 && !app->lp_ab_orig) ? 1u : 0u;
        cur.col0 = (app->cm_focus_col == 0) ? 1u : 0u;
        cur.sel_tab = (app->cm_tab >= 0 && app->cm_tab < CM_TAB_COUNT)
                          ? (int8_t)app->cm_tab : (int8_t)-1;
        cur.content_tab = (app->cm_tab >= 0 && app->cm_tab <= 3)
                              ? (uint8_t)app->cm_tab : (uint8_t)CM_TAB_SYSTEM;
        cur.foc_item = (app->cm_focus_col == 1 &&
                        app->cm_item >= 0 && app->cm_item < CM_ITEMS_PER_TAB)
                           ? (int8_t)app->cm_item : (int8_t)-1;
        for (int t = 0; t < CM_TAB_COUNT; t++) {
            cur.tab_state[t] = (cur.sel_tab == (int8_t)t) ? (cur.col0 ? 2u : 1u) : 0u;
        }
        cur.tab_sig = cmfast_calc_tab_sig(app, (int)cur.content_tab);

        if (app->dbl_busy || app->dbl_auto_stage > 0 || app->dbl_saved_until_ms) {
            if (app->dbl_busy) {
                if (app->dbl_pct < -1000 || app->dbl_pct > 1000) {
                    abnormal = 1;
                } else {
                    int fw = (360 * app->dbl_pct) / 100;
                    if (fw < 8) fw = 8;
                    cur.pill_mode = 2u;
                    cur.pill_fw = (int16_t)fw;
                }
            } else {
                cur.pill_mode = 1u;
            }
        }
    }

    int exp_panels = (cur.pill_mode == 2u) ? 35 : ((cur.pill_mode == 1u) ? 34 : 32);
    int exp_labels = (cur.pill_mode != 0u) ? 18 : 17;

    int ui_ok = !abnormal &&
                !font_corrupt &&
                (c->valid == 1u) &&
                (cur.attached == c->attached) &&
                (cur.layer_lo == c->layer_lo) &&
                (cur.layer_hi == c->layer_hi) &&
                (cur.layer_id == c->layer_id) &&
                (!ui->attached || (ui->layer != 0 && ui->layer_visible != 0)) &&
                (ui->used_panels == (int)c->used_panels) &&
                (ui->used_labels == (int)c->used_labels) &&
                cmfast_cstr_eq(ui->label_cache[0], "ABAYCINE  MENU") &&
                cmfast_cstr_eq(ui->label_cache[2], "X") &&
                cmfast_cstr_eq(ui->label_cache[3], "1  HUD") &&
                cmfast_cstr_eq(ui->label_cache[7], "5  SYS");

    if (ui_ok) {
        static const char kCmFastTabs[CM_TAB_COUNT][12] = {
            "1  HUD", "2  LOOK", "3  CINE", "4  PHOTO", "5  SYS"
        };
        int prev_panels = (int)c->used_panels;
        int prev_labels = (int)c->used_labels;

        /* 1. Header Look badge labels[1] */
        int badge_col_chg = (cur.badge_amber != c->badge_amber);
        int badge_txt_chg = !cmfast_cstr_eq(ui->label_cache[1], badge);
        if (badge_col_chg || badge_txt_chg) {
            cmfast_patch_label(ui, 1, CM_X + 330, CM_Y + 12, 144, 26, badge,
                               cur.badge_amber ? CINE_COL_AMBER : CINE_COL_TEXT_DIM,
                               HALIGN_CENTER, 0.70f, badge_col_chg, badge_txt_chg);
        }

        /* 2. 5 vertical tabs panels[13+2*t .. 14+2*t] + labels[3+t] */
        for (int t = 0; t < CM_TAB_COUNT; t++) {
            uint8_t ns = cur.tab_state[t];
            uint8_t os = c->tab_state[t];
            if (ns != os) {
                int ty = CM_TAB_Y + t * (CM_TAB_H + CM_TAB_GAP);
                const unsigned char *bg = (ns == 2u) ? CINE_COL_AMBER
                                        : ((ns == 1u) ? CINE_COL_AMBER_DIM : CINE_COL_BG_CARD);
                cmfast_patch_pill_color(ui, 13 + 2 * t, CM_TAB_X, ty, CM_TAB_W, CM_TAB_H, bg);
                if ((ns == 2u) != (os == 2u)) {
                    const unsigned char *fg = (ns == 2u) ? CINE_COL_TEXT_DARK : CINE_COL_TEXT_WHITE;
                    cmfast_patch_label(ui, 3 + t, CM_TAB_X + 12, ty, CM_TAB_W - 24, CM_TAB_H,
                                       kCmFastTabs[t], fg, HALIGN_LEFT, 0.78f, 1, 0);
                }
            }
        }

        /* 3. 4 right-column items panels[24+2*i .. 25+2*i], labels[8+2*i], labels[9+2*i] */
        int items_txt_dirty = (cur.content_tab != c->content_tab || cur.tab_sig != c->tab_sig);
        if (items_txt_dirty || cur.foc_item != c->foc_item) {
            for (int i = 0; i < CM_ITEMS_PER_TAB; i++) {
                int nf = (cur.foc_item == (int8_t)i);
                int of = (c->foc_item == (int8_t)i);
                int foc_chg = (nf != of);
                if (!foc_chg && !items_txt_dirty) continue;

                int iy = CM_ITEM_Y + i * (CM_ITEM_H + CM_ITEM_GAP);
                const unsigned char *fg = nf ? CINE_COL_TEXT_DARK : CINE_COL_TEXT_WHITE;
                const unsigned char *vf = nf ? CINE_COL_TEXT_DARK : CINE_COL_AMBER;
                if (foc_chg) {
                    cmfast_patch_pill_color(ui, 24 + 2 * i, CM_ITEM_X, iy, CM_ITEM_W, CM_ITEM_H,
                                            nf ? CINE_COL_AMBER : CINE_COL_BG_CARD);
                }
                if (items_txt_dirty) {
                    const char *nm = "";
                    char vl[24];
                    get_item_label_val(app, app->cm_tab, i, &nm, vl, 24);
                    cmfast_patch_label(ui, 8 + 2 * i, CM_ITEM_X + 14, iy, 224, CM_ITEM_H,
                                       nm, fg, HALIGN_LEFT, 0.76f,
                                       foc_chg, (cur.content_tab != c->content_tab));
                    cmfast_patch_label(ui, 9 + 2 * i, CM_ITEM_X + 240, iy, 104, CM_ITEM_H,
                                       vl, vf, HALIGN_RIGHT, 0.74f, foc_chg, 1);
                } else {
                    cmfast_patch_label(ui, 8 + 2 * i, CM_ITEM_X + 14, iy, 224, CM_ITEM_H,
                                       0, fg, HALIGN_LEFT, 0.76f, 1, 0);
                    cmfast_patch_label(ui, 9 + 2 * i, CM_ITEM_X + 240, iy, 104, CM_ITEM_H,
                                       0, vf, HALIGN_RIGHT, 0.74f, 1, 0);
                }
            }
        }

        /* 4. Footer hint labels[16] */
        const char *hint = cur.col0
            ? "UP/DN: Tab   RIGHT/OK: Enter   TRASH/MENU: Close"
            : "UP/DN: Item   OK: Toggle   LEFT: Tabs   TRASH: Close";
        if (cur.col0 != c->col0 || !cmfast_cstr_eq(ui->label_cache[16], hint)) {
            cmfast_patch_label(ui, 16, CM_X + 16, CM_Y + CM_H - 28, CM_W - 32, 22,
                               hint, CINE_COL_TEXT_DIM, HALIGN_CENTER, 0.64f, 0, 1);
        }

        /* 5. Auto-DBL Live View Pill (panels[32..34] + labels[17]) */
        uint8_t pm = cur.pill_mode;
        uint8_t old_pm = c->pill_mode;
        if (pm != 0u) {
            char msg[56];
            cmfast_format_pill_msg(app, msg);
            if (old_pm == 0u) {
                ui->used_panels = 32;
                ui_rounded_pill(ui, 130, 44, 380, 34, CINE_COL_BG_GLASS);
                if (pm == 2u) {
                    ui_rounded_pill(ui, 140, 72, (int)cur.pill_fw, 4, CINE_COL_AMBER);
                }
                ui->used_labels = 17;
                ui_text(ui, 136, 44, 368, 30, msg, CINE_COL_AMBER, HALIGN_CENTER, 0.70f);
            } else {
                if (pm == 2u) {
                    if (old_pm == 1u) {
                        ui->used_panels = 34;
                        ui_rounded_pill(ui, 140, 72, (int)cur.pill_fw, 4, CINE_COL_AMBER);
                    } else if (cur.pill_fw != c->pill_fw) {
                        cmfast_patch_rect_w(ui, 34, 140, 72, (int)cur.pill_fw, 4, CINE_COL_AMBER);
                    }
                }
                cmfast_patch_label(ui, 17, 136, 44, 368, 30, msg,
                                   CINE_COL_AMBER, HALIGN_CENTER, 0.70f, 0, 1);
            }
        }

        ui->used_panels = exp_panels;
        ui->used_labels = exp_labels;
        if (exp_panels != prev_panels || exp_labels != prev_labels) {
            cmfast_sync_pool_tail(ui, prev_panels, prev_labels);
        }

        cur.valid = 1u;
        cur.used_panels = (uint8_t)exp_panels;
        cur.used_labels = (uint8_t)exp_labels;
        cmfast_cache_copy(c, &cur);
        ui_set_visible(ui, 1);
        return;
    }

    cine_menu_render(app);
    if (!abnormal && !font_corrupt &&
        ui->used_panels == exp_panels &&
        ui->used_labels == exp_labels) {
        cur.valid = 1u;
        cur.used_panels = (uint8_t)exp_panels;
        cur.used_labels = (uint8_t)exp_labels;
        cmfast_cache_copy(c, &cur);
    } else {
        cmfast_cache_zero(c);
    }
}
#define cine_menu_render(app) cine_menu_render_fast(app)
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

