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
            app->rec_tally = !app->rec_tally;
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
            app->lp_ab_orig = 0;
            app->lp_sel = 0;
            app->lp_cursor = 0;
            (void)cine_lp_apply_slot(app, 0);
            cine_lp_update_status(app);
        }
    } else if (tab == CM_TAB_CINE) {
        if (item == 0) {
            app->venc_bitrate = (app->venc_bitrate + 1) % 3;
            (void)venc_send_cmd('B', (char)('0' + app->venc_bitrate));
        } else if (item == 1) {
            app->venc_422 = !app->venc_422;
            (void)venc_send_cmd('C', app->venc_422 ? '1' : '0');
        } else if (item == 2) {
            /* Reserved for Open Gate R&D */
            return;
        } else {
            app->venc_bitrate = 0;
            app->venc_422 = 0;
            (void)venc_send_cmd('B', '0');
            (void)venc_send_cmd('C', '0');
            app->frame_guide = GUIDE_OFF;
            app->center_mark = 0;
            app->rec_tally = 0;
        }
    } else if (tab == CM_TAB_PHOTO) {
        if (item == 0) {
            cine_dbl_open(app);
            return;
        } else if (item == 1) {
            /* Quick toggle Auto 2-Shot right from PHOTO tab */
            if (app->dbl_auto_stage > 0) {
                app->dbl_auto_stage = 0;
                cine_dbl_bmp_set_visible(app, 0);
            } else {
                cine_dbl_open(app);
                return;
            }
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
            app->active_view = CINE_VIEW_NONE;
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
    if (idx == 2) return "200/120/180";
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
            *out_name = "REC Tally Frame";
            (void)cine_str_append(val_buf, 0, val_cap, app->rec_tally ? "ON" : "OFF");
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
            *out_name = "Disable LUT";
            (void)cine_str_append(val_buf, 0, val_cap, (app->lp_sel == 0) ? "STOCK" : "SET OFF");
        }
    } else if (tab == CM_TAB_CINE) {
        if (item == 0) {
            *out_name = "Bitrate";
            (void)cine_str_append(val_buf, 0, val_cap, venc_br_str(app->venc_bitrate));
        } else if (item == 1) {
            *out_name = "1080p 10b 4:2:2";
            (void)cine_str_append(val_buf, 0, val_cap, app->venc_422 ? "ON" : "OFF");
        } else if (item == 2) {
            *out_name = "Open Gate 3:2";
            (void)cine_str_append(val_buf, 0, val_cap, "R&D");
        } else {
            *out_name = "Reset All Mods";
            (void)cine_str_append(val_buf, 0, val_cap, "STOCK");
        }
    } else if (tab == CM_TAB_PHOTO) {
        if (item == 0) {
            *out_name = "Double Exposure";
            (void)cine_str_append(val_buf, 0, val_cap, "24MP >");
        } else if (item == 1) {
            *out_name = "Auto 2-Shot";
            (void)cine_str_append(val_buf, 0, val_cap, app->dbl_auto_stage ? "ON (STOP)" : "OPEN >");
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
            *out_name = "Close Cine Menu";
            (void)cine_str_append(val_buf, 0, val_cap, "EXIT");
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

    /* 4. Optional 4-Edge Red REC Tally Frame (Sony FX3/FX6 style) */
    if (app->rec_tally) {
        ui_rect(ui, 0, 36, 640, 3, CINE_COL_RED, 0, 0);
        ui_rect(ui, 0, 441, 640, 3, CINE_COL_RED, 0, 0);
        ui_rect(ui, 0, 36, 3, 408, CINE_COL_RED, 0, 0);
        ui_rect(ui, 637, 36, 3, 408, CINE_COL_RED, 0, 0);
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
