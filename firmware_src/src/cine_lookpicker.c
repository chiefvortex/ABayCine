/*
 * CineA7C v3 — Independent Cine LookPicker (HUD v3 — Luxury Cinema Edition)
 * - Leica / ARRI inspired Obsidian / Graphite / Champagne Gold restyle (1:1 with lookpicker_mockup.html)
 * - 4 x sleek translucent Obsidian Glass docks (alpha=215) let Live View softly show through
 * - Real-hardware a7C touch dead-zone safe margin: all buttons insetted 10-12px from bezel edges
 * - 1px hairline cinema viewfinder frame around unobstructed center Live View
 *   (x=196..552, y=54..398) — tap center toggles A/B compare
 * - Top dock: OFF | ALL | SONY | FUJI | CINE | FILM | SD flat tabs (2px gold underline) + DONE pill
 * - Left dock: 6 sleek 174x48 Look cards (or SD /ZVC/ .BIN packs), elevated active card + 3px gold bar
 * - Right dock: axis readout, [+]/[-] pills (14px clear of right edge), slim 4px track, zero tick, gold fill, pill thumb
 * - Bottom dock: TUNE 1/2 soft-gold pill + 6 Tune tiles (10 axes across 2 pages) + 2px gold top accent
 * - 3-Zone Hardware Focus: 0 = Brand & Look browsing, 1 = Bottom Tune Bar, 2 = Top DONE focused
 *   (LEFT/RIGHT cycle OFF..SD..DONE; ENTER/MENU exits Tune -> Zone 1 instantly)
 * - Fits strictly inside UI_MAX_PANELS=72 & UI_MAX_LABELS=36 (max 59 panels / 33 labels)
 */
#include "cine_state.h"
#include "cine_looks_56_data.h"
#include "cine_lut_ext.h"
#include "zvc_sd.h"

#define ZVC_PKT_BYTES      2048u
#undef ZVC_CATALOG_DIGEST
#define ZVC_CATALOG_DIGEST 0x41423536u /* "AB56" */

_Static_assert(sizeof(struct zvc_sd_ctx) <= LP_SD_BUF_BYTES, "sd_buf too small");
#define APP_SD(a) ((struct zvc_sd_ctx *)(void *)(a)->sd_buf)

/* =========================================================================
 * Exact Luxury Cinema Geometry (640x480, Obsidian Glass Docks alpha=215,
 * 10-12px Touch Dead-Zone Safe Margin, Rounded Pills)
 * Sony a7C LCD ignores taps within ~8px of bezel edges -> every interactive
 * button is inset 10-12px from all 4 screen edges and made chunkier.
 * ========================================================================= */

/* 1. Top Dock (x=0, y=0, w=640, h=54) — tabs y=10..48, 10px below top edge, 12px clear right */
#define TOP_Y           0
#define TOP_H           54
#define TOP_TAB_Y       10
#define TOP_TAB_H       38
#define TOP_DONE_X      526
#define TOP_DONE_Y      10
#define TOP_DONE_W      102
#define TOP_DONE_H      38
#define TOP_UNDER_Y     (TOP_TAB_Y + TOP_TAB_H - 2)
#define TOP_BTN_COUNT   8
#define TOP_DONE_IDX    7

/* 2. Left Look Dock (x=0, y=54, w=196, h=344) — 6 cards: x=12, w=174, h=48, y=60+r*54..378 */
#define LEFT_DOCK_X     0
#define LEFT_DOCK_Y     54
#define LEFT_DOCK_W     196
#define LEFT_DOCK_H     344
#define LIST_X          12
#define LIST_Y0         60
#define LIST_W          174
#define LIST_ROW_H      48
#define LIST_ROW_GAP    6
#define LIST_ROW_STEP   (LIST_ROW_H + LIST_ROW_GAP)
#define LIST_SB_X       4
#define LIST_SB_W       3
#define LIST_ACCENT_W   3

/* 3. Right Vertical Slider Dock (x=552, y=54, w=88, h=344) */
#define RIGHT_DOCK_X    552
#define RIGHT_DOCK_Y    54
#define RIGHT_DOCK_W    88
#define RIGHT_DOCK_H    344
#define SLD_HDR_X       554
#define SLD_HDR_Y       58
#define SLD_HDR_W       76
#define SLD_HDR_NAME_H  20
#define SLD_HDR_VAL_Y   78
#define SLD_HDR_VAL_H   24
#define SLD_PLUS_X      562
#define SLD_PLUS_Y      106
#define SLD_BTN_W       64
#define SLD_BTN_H       40
#define SLD_TRK_X       592
#define SLD_TRK_Y       156
#define SLD_TRK_W       4
#define SLD_TRK_H       174
#define SLD_ZERO_X      582
#define SLD_ZERO_W      24
#define SLD_KNOB_X      579
#define SLD_KNOB_W      30
#define SLD_KNOB_H      10
#define SLD_MINUS_Y     340

/* 4. Bottom Tune Dock (x=0, y=398, w=640, h=82) — 12px clear of left & bottom edges */
#define BOT_DOCK_Y      398
#define BOT_DOCK_H      82
#define BOT_Y           406
#define BOT_H           62
#define PAGE_X          12
#define PAGE_W          78
#define TILE_X0         96
#define TILE_W          82
#define TILE_GAP        6
#define TILE_STEP       (TILE_W + TILE_GAP)
#define TILE_COUNT      6
#define TILE_ACCENT_DX  13
#define TILE_ACCENT_W   56

/* 5. Optional Center Status Toast (x=250, y=66, w=240, h=28) */
#define TOAST_X         250
#define TOAST_Y         66
#define TOAST_W         240
#define TOAST_H         28

/* Exact Luxury Cinema palette — sleek translucent Obsidian Glass docks (alpha = 215) */
static const unsigned char kLuxDock[4]      = {  11,  13,  17, 215 }; /* #0B0D11 Obsidian glass dock */
static const unsigned char kLuxHairline[4]  = {  35,  41,  54, 255 }; /* #232936 1px viewfinder frame */
static const unsigned char kLuxCardIdle[4]  = {  20,  24,  32, 232 }; /* #141820 subtle idle card */
static const unsigned char kLuxCardElev[4]  = {  34,  40,  56, 248 }; /* #222838 elevated active card */
static const unsigned char kLuxTabAct[4]    = {  26,  32,  44, 240 }; /* #1A202C active top tab bg */
static const unsigned char kLuxGoldSoft[4]  = {  42,  34,  22, 238 }; /* #2A2216 subtle gold pill (TUNE 1/2) */
static const unsigned char kLuxGold[4]      = { 232, 168,  56, 255 }; /* #E8A838 Champagne Gold accent */
static const unsigned char kLuxTrack[4]     = {  28,  34,  46, 255 }; /* #1C222E slim slider track */
static const unsigned char kLuxZero[4]      = {  59,  68,  86, 255 }; /* #3B4456 slider zero tick */
static const unsigned char kLuxRed[4]       = { 185,  28,  28, 255 }; /* #B91C1C refined cinema red */
static const unsigned char kLuxTxtDim[4]    = { 123, 134, 152, 255 }; /* #7B8698 muted label */
static const unsigned char kLuxTxtSoft[4]   = { 226, 232, 240, 255 }; /* #E2E8F0 soft white */
static const unsigned char kLuxTxtPure[4]   = { 248, 250, 252, 255 }; /* #F8FAFC crisp white */

/* Top bar buttons: x, w, label (OFF..SD tabs + DONE pill), x=12..628 (12px clear of edges) */
static const int16_t kTopX[TOP_BTN_COUNT] = { 12, 72, 132, 210, 288, 366, 444, 526 };
static const int16_t kTopW[TOP_BTN_COUNT] = { 56, 56, 74, 74, 74, 74, 66, 102 };
static const char    kTopLbl[TOP_BTN_COUNT][8] = {
    "OFF", "ALL", "SONY", "FUJI", "CINE", "FILM", "SD", "DONE"
};
/* Top pill -> LP_FILTER_* (-1 OFF, -2 SD, -3 DONE) */
static const int8_t  kTopTabFilter[TOP_BTN_COUNT] = {
    -1, LP_FILTER_ALL, LP_FILTER_SONY, LP_FILTER_FUJI,
    LP_FILTER_CINE, LP_FILTER_FILM, -2, -3
};

/* 10 Tune axes in navigation order (page 1 first 6, page 2 last 4) */
static const uint8_t kTuneOrder[LP_NUM_PARAMS] = {
    PAR_STRENGTH, PAR_CONTRAST, PAR_HIGHLIGHT, PAR_SHADOW, PAR_FADE, PAR_SATURATION,
    PAR_WB_BA, PAR_WB_GM, PAR_SPLIT_SH, PAR_SPLIT_HI
};
/* Bottom Tune Page 1 tiles: STR, CON, HI, SHD, FAD, SAT */
static const uint8_t kPage1Tiles[TILE_COUNT] = {
    PAR_STRENGTH, PAR_CONTRAST, PAR_HIGHLIGHT, PAR_SHADOW, PAR_FADE, PAR_SATURATION
};
/* Bottom Tune Page 2 axis tiles: B-A, G-M, SP-S, SP-H (+ RESET, A/B specials) */
static const uint8_t kPage2Tiles[4] = {
    PAR_WB_BA, PAR_WB_GM, PAR_SPLIT_SH, PAR_SPLIT_HI
};
/* Axis short names indexed by PAR_* id */
static const char kParamShort[LP_NUM_PARAMS][6] = {
    "CON", "HI", "SHD", "FAD", "SAT", "STR", "B-A", "G-M", "SP-S", "SP-H"
};

static int32_t zvc_write_reg(uint32_t fd, uint32_t arg1, uint32_t arg2) {
    return (int32_t)cine_sc3(4 /* __NR_write */, (long)fd, (long)arg1, (long)arg2);
}

/* Pack the 6 active hardware ISP axes into the zvc_fl4_fw203.ko register word.
 * The 4 extended axes (wb_ba/wb_gm/split_sh/split_hi) are persisted in
 * app->slot_adj[] for the upcoming 10-axis kernel driver and intentionally
 * do NOT change this 32-bit word (keeps old zvc_fl4_fw203.ko 100% compatible). */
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
    a->wb_ba      = 0;
    a->wb_gm      = 0;
    a->split_sh   = 0;
    a->split_hi   = 0;
    a->pad[0]     = 0u;
    a->pad[1]     = 0u;
}

static void lp_reset_all_adj(struct cine_app *app) {
    for (int i = 0; i < LP_TOTAL_ITEMS; i++) lp_reset_adj(&app->slot_adj[i]);
}

static char lp_lower(char c) {
    return (c >= 'A' && c <= 'Z') ? (char)(c + 32) : c;
}

static int lp_match_tail_ci(const char *s, const char *tail) {
    while (*tail) {
        if (!*s || lp_lower(*s) != *tail) return 0;
        s++;
        tail++;
    }
    return 1;
}

static uint8_t lp_classify_look_name(const char *name) {
    if (!name || !name[0]) return 0u;
    uint8_t best = 5u;
    for (int i = 0; name[i]; i++) {
        char c0 = lp_lower(name[i]);
        if (c0 < 'a' || c0 > 'z') continue;
        const char *s = name + i + 1;
        if (c0 == 'a') {
            if (lp_match_tail_ci(s, "stia") || lp_match_tail_ci(s, "cros")) return LP_FILTER_FUJI;
            if (best > LP_FILTER_CINE && (lp_match_tail_ci(s, "rri") || lp_match_tail_ci(s, "lexa"))) best = LP_FILTER_CINE;
        } else if (c0 == 'b') {
            if (best > LP_FILTER_CINE && lp_match_tail_ci(s, "leach")) best = LP_FILTER_CINE;
        } else if (c0 == 'c') {
            if (lp_match_tail_ci(s, "lassic")) return LP_FILTER_FUJI;
            if (best > LP_FILTER_SONY && lp_match_tail_ci(s, "inetone")) best = LP_FILTER_SONY;
            else if (best > LP_FILTER_CINE && lp_match_tail_ci(s, "ine")) best = LP_FILTER_CINE;
        } else if (c0 == 'e') {
            if (best > LP_FILTER_CINE && (lp_match_tail_ci(s, "terna") || lp_match_tail_ci(s, "astman"))) best = LP_FILTER_CINE;
            else if (best > LP_FILTER_FILM && lp_match_tail_ci(s, "ktar")) best = LP_FILTER_FILM;
        } else if (c0 == 'f') {
            if (lp_match_tail_ci(s, "uji")) return LP_FILTER_FUJI;
            if (best > LP_FILTER_SONY && (lp_match_tail_ci(s, "l2") || lp_match_tail_ci(s, "l3"))) best = LP_FILTER_SONY;
            else if (best > LP_FILTER_FILM && lp_match_tail_ci(s, "ilm")) best = LP_FILTER_FILM;
        } else if (c0 == 'g') {
            if (best > LP_FILTER_FILM && (lp_match_tail_ci(s, "r ") || lp_match_tail_ci(s, "old"))) best = LP_FILTER_FILM;
        } else if (c0 == 'h') {
            if (best > LP_FILTER_CINE && lp_match_tail_ci(s, "ncs")) best = LP_FILTER_CINE;
            else if (best > LP_FILTER_FILM && lp_match_tail_ci(s, "assel")) best = LP_FILTER_FILM;
        } else if (c0 == 'i') {
            if (best > LP_FILTER_FILM && lp_match_tail_ci(s, "lford")) best = LP_FILTER_FILM;
        } else if (c0 == 'k') {
            if (best > LP_FILTER_FILM && lp_match_tail_ci(s, "odak")) best = LP_FILTER_FILM;
        } else if (c0 == 'l') {
            if (best > LP_FILTER_CINE && lp_match_tail_ci(s, "ogc")) best = LP_FILTER_CINE;
            else if (best > LP_FILTER_FILM && lp_match_tail_ci(s, "eica")) best = LP_FILTER_FILM;
        } else if (c0 == 'n') {
            if (lp_match_tail_ci(s, "c") || lp_match_tail_ci(s, "ostalgic")) return LP_FILTER_FUJI;
            if (best > LP_FILTER_FILM && lp_match_tail_ci(s, "egative")) best = LP_FILTER_FILM;
        } else if (c0 == 'p') {
            if (lp_match_tail_ci(s, "rovia") || lp_match_tail_ci(s, "ro neg")) return LP_FILTER_FUJI;
            if (best > LP_FILTER_FILM && (lp_match_tail_ci(s, "ositive") || lp_match_tail_ci(s, "ortra"))) best = LP_FILTER_FILM;
        } else if (c0 == 'r') {
            if (lp_match_tail_ci(s, "eala")) return LP_FILTER_FUJI;
            if (best > LP_FILTER_FILM && lp_match_tail_ci(s, "icoh")) best = LP_FILTER_FILM;
        } else if (c0 == 's') {
            if (best > LP_FILTER_SONY && lp_match_tail_ci(s, "ony")) best = LP_FILTER_SONY;
            else if (best > LP_FILTER_CINE && lp_match_tail_ci(s, "log")) best = LP_FILTER_CINE;
        } else if (c0 == 't') {
            if (best > LP_FILTER_CINE && lp_match_tail_ci(s, "eal")) best = LP_FILTER_CINE;
        } else if (c0 == 'v') {
            if (lp_match_tail_ci(s, "elvia")) return LP_FILTER_FUJI;
            if (best > LP_FILTER_CINE && lp_match_tail_ci(s, "enice")) best = LP_FILTER_CINE;
        } else if (c0 == 'z') {
            if (best > LP_FILTER_SONY && lp_match_tail_ci(s, "v")) best = LP_FILTER_SONY;
        }
    }
    return (best <= LP_FILTER_FILM) ? best : LP_FILTER_CINE;
}

static void lp_load_builtin_names(struct cine_app *app) {
    (void)cine_utf8_copy(app->look_names[0], 0, 32, "Stock (Off)", 31);
    app->look_cat[0] = 0u;
    for (uint32_t i = 0u; i < CINE_LUT56_COUNT; i++) {
        (void)cine_utf8_copy(app->look_names[i + 1u], 0, 32, cine_lut56_names[i], 31);
        app->look_cat[i + 1u] = cine_lut56_cats[i];
    }
    for (int i = (int)CINE_LUT56_COUNT + 1; i < LP_TOTAL_ITEMS; i++) {
        app->look_names[i][0] = '\0';
        app->look_cat[i] = 0u;
    }
}

static int32_t lp_ui_slot_count(const struct cine_app *app) {
    return (app->lp_active_count >= 1 && app->lp_active_count <= LP_MAX_SLOTS)
               ? app->lp_active_count
               : (int32_t)CINE_LUT56_COUNT;
}

static int lp_total_items(const struct cine_app *app) {
    return (int)lp_ui_slot_count(app) + 1;
}

/* Filter list excludes slot 0 (Stock Off has its own dedicated OFF button in top bar) */
static int lp_filter_match(const struct cine_app *app, int32_t slot) {
    if (slot <= 0) return 0;
    if (app->lp_filter <= LP_FILTER_ALL) return 1;
    uint8_t cat = app->look_cat[slot];
    return cat >= LP_FILTER_FUJI && cat <= LP_FILTER_FILM &&
           (int32_t)cat == app->lp_filter;
}

static int lp_filtered_count(const struct cine_app *app) {
    int total = lp_total_items(app);
    int n = 0;
    for (int i = 1; i < total; i++) {
        if (lp_filter_match(app, i)) n++;
    }
    return n;
}

static int lp_filtered_pos(const struct cine_app *app, int32_t slot) {
    int total = lp_total_items(app);
    int pos = 0;
    for (int i = 1; i < total; i++) {
        if (!lp_filter_match(app, i)) continue;
        if (i == slot) return pos;
        pos++;
    }
    return -1;
}

static int32_t lp_filtered_slot_at(const struct cine_app *app, int target_pos) {
    if (target_pos < 0) return -1;
    int total = lp_total_items(app);
    int pos = 0;
    for (int i = 1; i < total; i++) {
        if (!lp_filter_match(app, i)) continue;
        if (pos == target_pos) return i;
        pos++;
    }
    return -1;
}

static int lp_adj_is_toned(const struct lp_slot_adj *a) {
    return a->contrast != 0 || a->saturation != 0 ||
           a->highlight != 0 || a->shadow != 0 || a->fade != 0u ||
           a->wb_ba != 0 || a->wb_gm != 0 ||
           a->split_sh != 0 || a->split_hi != 0;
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
    if (zvc_write_reg(ZVC_FD_CATALOG, app->lp_cur_digest, ZVC_CATALOG_VERIFY) == 0) {
        app->lp_catalog_ready = 1;
        app->lp_cur_digest = ZVC_CATALOG_DIGEST;
        app->lp_last_rc = 0;
        return 0;
    }

    /* Arm zvc_fl4 with 2 live slots (Slot 1 & Slot 2) so ping-ponging 1 <-> 2
     * ALWAYS triggers sel != prev_sel (flags |= 8) and increments grid_gen! */
    int32_t rc = zvc_write_reg(ZVC_FD_CATALOG, 0u, 2u);
    if (rc == 0) {
        cine_memcpy(app->pkt_buf, cine_lut56_pkts[0], ZVC_PKT_BYTES);
        app->pkt_buf[0] = 0u; app->pkt_buf[1] = 0u; app->pkt_buf[2] = 0u; app->pkt_buf[3] = 0u;
        rc = zvc_write_reg(ZVC_FD_LOAD, (uint32_t)(uintptr_t)app->pkt_buf, ZVC_PKT_BYTES);
    }
    if (rc == 0) {
        app->pkt_buf[0] = 1u; app->pkt_buf[1] = 0u; app->pkt_buf[2] = 0u; app->pkt_buf[3] = 0u;
        rc = zvc_write_reg(ZVC_FD_LOAD, (uint32_t)(uintptr_t)app->pkt_buf, ZVC_PKT_BYTES);
    }
    if (rc == 0) {
        rc = zvc_write_reg(ZVC_FD_CATALOG, ZVC_CATALOG_DIGEST, ZVC_CATALOG_COMMIT);
    }
    if (rc == 0) {
        app->lp_catalog_ready = 1;
        app->lp_cur_digest = ZVC_CATALOG_DIGEST;
    }
    app->lp_last_rc = rc;
    return rc;
}

static int32_t lp_write_proc_lut(const uint8_t *pkt2048) {
    int32_t fd = (int32_t)cine_sc3(5 /* __NR_open */, (long)"/proc/cine_lut", 1 /* O_WRONLY */, 0);
    if (fd < 0) return fd;
    int32_t wr = (int32_t)cine_sc3(4 /* __NR_write */, (long)fd, (long)pkt2048, (long)ZVC_PKT_BYTES);
    (void)cine_sc3(6 /* __NR_close */, (long)fd, 0, 0);
    return (wr == (int32_t)ZVC_PKT_BYTES) ? 0 : -5;
}

int32_t cine_lp_apply_slot(struct cine_app *app, int32_t slot) {
    int32_t max_slot = lp_ui_slot_count(app);
    int32_t target = cine_clamp(slot, 0, max_slot);
    if (!app->lp_catalog_ready) (void)lp_ensure_catalog(app);

    if (target == 0) {
        int32_t rc = zvc_write_reg(ZVC_FD_APPLY, ZVC_NEUTRAL_WORD, 0u);
        app->lp_last_rc = rc;
        return rc;
    }

    const uint8_t *base;
    if (app->lp_custom_pack && app->lp_sd_pkts) {
        base = app->lp_sd_pkts + (uint32_t)(target - 1) * ZVC_PKT_BYTES;
    } else {
        base = cine_lut56_pkts[target - 1];
    }
    cine_memcpy(app->pkt_buf, base, ZVC_PKT_BYTES);
    const struct lp_slot_adj *a = &app->slot_adj[target];
    cine_lut_apply_ext_pkt(app->pkt_buf, a->wb_ba, a->wb_gm, a->split_sh, a->split_hi);
    (void)lp_write_proc_lut(app->pkt_buf);

    /* Alternate Slot 1 <-> Slot 2 so zvc_fl4 publish() ALWAYS increments grid_gen */
    app->lp_nav_dir = (app->lp_nav_dir == 1) ? 2 : 1;
    uint32_t zslot = (uint32_t)app->lp_nav_dir;
    uint32_t word = zvc_pack_adj(a);
    int32_t rc = zvc_write_reg(ZVC_FD_APPLY, word, zslot);
    if (rc == -22) {
        (void)lp_ensure_catalog(app);
        (void)lp_write_proc_lut(app->pkt_buf);
        rc = zvc_write_reg(ZVC_FD_APPLY, word, zslot);
    }
    app->lp_last_rc = rc;
    return rc;
}

static void lp_sync_scroll(struct cine_app *app) {
    int total = lp_filtered_count(app);
    int pos = lp_filtered_pos(app, app->lp_cursor);
    if (pos < 0) pos = 0;
    int max_scroll = (total > LP_ROWS) ? (total - LP_ROWS) : 0;
    if (pos < app->lp_scroll) app->lp_scroll = pos;
    if (pos >= app->lp_scroll + LP_ROWS) app->lp_scroll = pos - LP_ROWS + 1;
    app->lp_scroll = cine_clamp(app->lp_scroll, 0, max_scroll);
}

static void lp_sync_pack_scroll(struct cine_app *app) {
    int total = 1 + APP_SD(app)->pack_count;
    int max_scroll = (total > LP_ROWS) ? (total - LP_ROWS) : 0;
    if (app->lp_pack_cursor < app->lp_pack_scroll) app->lp_pack_scroll = app->lp_pack_cursor;
    if (app->lp_pack_cursor >= app->lp_pack_scroll + LP_ROWS) app->lp_pack_scroll = app->lp_pack_cursor - LP_ROWS + 1;
    app->lp_pack_scroll = cine_clamp(app->lp_pack_scroll, 0, max_scroll);
}

void cine_lp_teardown(struct cine_app *app) {
    if (!app) return;
    if (app->lp_sd_arena) {
        zsd_munmap_anon(app->lp_sd_arena, app->lp_sd_arena_bytes);
    } else if (app->lp_sd_pkts) {
        zsd_munmap_anon(app->lp_sd_pkts, 65536u);
    }
    app->lp_sd_pkts = 0;
    app->lp_sd_arena = 0;
    app->lp_sd_arena_bytes = 0u;
    app->lp_hw_valid = 0u;
}

int32_t cine_lp_apply_hw_adj(struct cine_app *app, int32_t slot) {
    int32_t max_slot = lp_ui_slot_count(app);
    int32_t target = cine_clamp(slot, 0, max_slot);
    if (target == 0) {
        if (app->lp_catalog_ready && app->lp_hw_valid &&
            app->lp_hw_nav_dir == (uint8_t)app->lp_nav_dir) {
            int32_t rc = zvc_write_reg(ZVC_FD_APPLY, ZVC_NEUTRAL_WORD, 0u);
            if (rc != -22) {
                app->lp_last_rc = rc;
                return rc;
            }
            app->lp_catalog_ready = 0;
            app->lp_hw_valid = 0u;
        }
        return cine_lp_apply_slot(app, 0);
    }

    const struct lp_slot_adj *a = &app->slot_adj[target];
    if (app->lp_catalog_ready && app->lp_hw_valid &&
        app->lp_hw_nav_dir == (uint8_t)app->lp_nav_dir &&
        (app->lp_nav_dir == 1 || app->lp_nav_dir == 2) &&
        app->lp_hw_slot == (int16_t)target &&
        app->lp_hw_wb_ba == a->wb_ba &&
        app->lp_hw_wb_gm == a->wb_gm &&
        app->lp_hw_split_sh == a->split_sh &&
        app->lp_hw_split_hi == a->split_hi) {
        int32_t rc = zvc_write_reg(ZVC_FD_APPLY, zvc_pack_adj(a), (uint32_t)app->lp_nav_dir);
        if (rc != -22) {
            app->lp_last_rc = rc;
            return rc;
        }
        app->lp_catalog_ready = 0;
    }

    app->lp_hw_valid = 0u;
    uint8_t prev_dir = (uint8_t)app->lp_nav_dir;
    uint16_t prev_gen = app->lp_pack_gen;
    int32_t rc = cine_lp_apply_slot(app, target);
    if (rc == 0 && (uint8_t)app->lp_nav_dir != prev_dir && app->lp_pack_gen == prev_gen) {
        app->lp_hw_valid = 1u;
        app->lp_hw_nav_dir = (uint8_t)app->lp_nav_dir;
        app->lp_hw_slot = (int16_t)target;
        app->lp_hw_wb_ba = a->wb_ba;
        app->lp_hw_wb_gm = a->wb_gm;
        app->lp_hw_split_sh = a->split_sh;
        app->lp_hw_split_hi = a->split_hi;
    }
    return rc;
}

static void lp_select_slot(struct cine_app *app, int32_t slot) {
    int total = lp_total_items(app);
    slot = cine_clamp(slot, 0, total - 1);
    app->lp_ab_orig = 0;
    app->lp_cursor = slot;
    app->lp_sel = slot;
    if (slot > 0) app->lp_last_sel = slot;
    app->lp_hw_valid = 0u;
    lp_sync_scroll(app);
    (void)cine_lp_apply_hw_adj(app, slot);
    cine_lp_update_status(app);
    app->dirty = 1u;
}

static void lp_reveal_cursor(struct cine_app *app) {
    if (app->lp_cursor > 0 && lp_filtered_pos(app, app->lp_cursor) < 0) {
        app->lp_filter = LP_FILTER_ALL;
    }
    lp_sync_scroll(app);
}

static void lp_set_filter(struct cine_app *app, int32_t filter) {
    filter = cine_clamp(filter, LP_FILTER_ALL, LP_FILTER_FILM);
    app->lp_tab = LP_TAB_LOOKS;
    app->lp_focus_col = 0; /* Zone 1: Brand & Look browsing */
    app->lp_filter = filter;
    app->lp_scroll = 0;
    if (lp_filtered_pos(app, app->lp_cursor) < 0) {
        int32_t first = lp_filtered_slot_at(app, 0);
        if (first > 0) {
            lp_select_slot(app, first);
            return;
        }
    }
    lp_sync_scroll(app);
    app->dirty = 1u;
}

static void lp_move_filtered(struct cine_app *app, int delta) {
    int count = lp_filtered_count(app);
    if (count <= 0) return;
    int pos = lp_filtered_pos(app, app->lp_cursor);
    if (pos < 0) {
        /* No current look inside this filter (e.g. Stock OFF): enter from either end */
        int32_t target = lp_filtered_slot_at(app, (delta < 0) ? (count - 1) : 0);
        if (target > 0) lp_select_slot(app, target);
        return;
    }
    int npos = (pos + delta) % count;
    if (npos < 0) npos += count;
    int32_t slot = lp_filtered_slot_at(app, npos);
    if (slot > 0) lp_select_slot(app, slot);
}

/* ---------------- 10-Axis Tune Helpers ---------------- */

static int32_t lp_param_min(int idx) {
    if (idx == PAR_STRENGTH) return 1;
    if (idx == PAR_FADE) return 0;
    if (idx == PAR_WB_BA || idx == PAR_WB_GM ||
        idx == PAR_SPLIT_SH || idx == PAR_SPLIT_HI) return -5;
    return -9;
}

static int32_t lp_param_max(int idx) {
    if (idx == PAR_STRENGTH) return 10;
    if (idx == PAR_FADE) return 9;
    if (idx == PAR_WB_BA || idx == PAR_WB_GM ||
        idx == PAR_SPLIT_SH || idx == PAR_SPLIT_HI) return 5;
    return 9;
}

static int32_t lp_param_default(int idx) {
    return (idx == PAR_STRENGTH) ? 10 : 0;
}

static int32_t lp_get_param(const struct lp_slot_adj *a, int idx) {
    if (idx == PAR_CONTRAST)   return (int32_t)a->contrast;
    if (idx == PAR_HIGHLIGHT)  return (int32_t)a->highlight;
    if (idx == PAR_SHADOW)     return (int32_t)a->shadow;
    if (idx == PAR_FADE)       return (int32_t)a->fade;
    if (idx == PAR_SATURATION) return (int32_t)a->saturation;
    if (idx == PAR_STRENGTH)   return (int32_t)a->strength10;
    if (idx == PAR_WB_BA)      return (int32_t)a->wb_ba;
    if (idx == PAR_WB_GM)      return (int32_t)a->wb_gm;
    if (idx == PAR_SPLIT_SH)   return (int32_t)a->split_sh;
    return (int32_t)a->split_hi;
}

static void lp_set_param(struct cine_app *app, int idx, int32_t val) {
    if (idx < 0 || idx >= LP_NUM_PARAMS) return;
    int32_t slot = (app->lp_sel > 0) ? app->lp_sel : app->lp_last_sel;
    if (slot < 1 || slot > lp_ui_slot_count(app)) slot = 1;
    app->lp_sel = slot;
    app->lp_cursor = slot;
    app->lp_ab_orig = 0;
    struct lp_slot_adj *a = &app->slot_adj[slot];
    int32_t v = cine_clamp(val, lp_param_min(idx), lp_param_max(idx));
    if (idx == PAR_CONTRAST)        a->contrast   = (int8_t)v;
    else if (idx == PAR_HIGHLIGHT)  a->highlight  = (int8_t)v;
    else if (idx == PAR_SHADOW)     a->shadow     = (int8_t)v;
    else if (idx == PAR_FADE)       a->fade       = (uint8_t)v;
    else if (idx == PAR_SATURATION) a->saturation = (int8_t)v;
    else if (idx == PAR_STRENGTH)   a->strength10 = (uint8_t)v;
    else if (idx == PAR_WB_BA)      a->wb_ba      = (int8_t)v;
    else if (idx == PAR_WB_GM)      a->wb_gm      = (int8_t)v;
    else if (idx == PAR_SPLIT_SH)   a->split_sh   = (int8_t)v;
    else                            a->split_hi   = (int8_t)v;
    (void)cine_lp_apply_hw_adj(app, slot);
    cine_lp_update_status(app);
    app->dirty = 1u;
}

void cine_lp_reset_active_adj(struct cine_app *app) {
    int32_t slot = (app->lp_sel > 0) ? app->lp_sel : app->lp_last_sel;
    if (slot < 1 || slot > lp_ui_slot_count(app)) slot = 1;
    app->lp_ab_orig = 0;
    app->lp_sel = slot;
    app->lp_cursor = slot;
    lp_reset_adj(&app->slot_adj[slot]);
    app->lp_hw_valid = 0u;
    (void)cine_lp_apply_hw_adj(app, slot);
    cine_lp_update_status(app);
    app->dirty = 1u;
}

static void lp_toggle_ab(struct cine_app *app) {
    if (app->lp_ab_orig) {
        app->lp_ab_orig = 0;
        if (app->lp_sel == 0 && app->lp_last_sel > 0) app->lp_sel = app->lp_last_sel;
        (void)cine_lp_apply_hw_adj(app, app->lp_sel);
    } else {
        if (app->lp_sel > 0) app->lp_last_sel = app->lp_sel;
        app->lp_ab_orig = 1;
        (void)cine_lp_apply_hw_adj(app, 0);
    }
    app->dirty = 1u;
}

static int lp_tune_pos(int32_t param) {
    for (int i = 0; i < LP_NUM_PARAMS; i++) {
        if ((int32_t)kTuneOrder[i] == param) return i;
    }
    return 0;
}

/* 0 = Page 1/2 (STR..SAT), 1 = Page 2/2 (B-A..SP-H) */
static int32_t lp_param_page(int32_t param) {
    return (lp_tune_pos(param) >= 6) ? 1 : 0;
}

static void lp_sync_tune_page(struct cine_app *app) {
    app->lp_tune_scroll = lp_param_page(app->lp_tune_idx);
}

/* Enter Zone 2 (Bottom Tune Bar); if Stock OFF, restore lp_last_sel first */
static void lp_enter_zone2(struct cine_app *app) {
    if (app->lp_sel == 0) {
        int32_t slot = app->lp_last_sel;
        if (slot < 1 || slot > lp_ui_slot_count(app)) slot = 1;
        lp_select_slot(app, slot);
        lp_reveal_cursor(app);
    }
    lp_sync_tune_page(app);
    app->lp_focus_col = 1;
    app->dirty = 1u;
}

/* Step the active Tune axis by delta (clamped to its hardware range) */
static void lp_adjust_tune(struct cine_app *app, int delta) {
    int32_t slot = (app->lp_sel > 0) ? app->lp_sel : app->lp_last_sel;
    if (slot < 1 || slot > lp_ui_slot_count(app)) slot = 1;
    int param = cine_clamp(app->lp_tune_idx, 0, LP_NUM_PARAMS - 1);
    int cur = lp_get_param(&app->slot_adj[slot], param);
    lp_set_param(app, param, cur + delta);
}

/* Select a Tune axis (touch tile) and focus Zone 2 */
static void lp_select_tune(struct cine_app *app, int32_t param) {
    param = cine_clamp(param, 0, LP_NUM_PARAMS - 1);
    lp_enter_zone2(app);
    app->lp_tune_idx = param;
    lp_sync_tune_page(app);
    app->dirty = 1u;
}

/* Toggle Bottom Tune page 0 <-> 1; keep the active axis visible on the shown page */
static void lp_toggle_tune_page(struct cine_app *app) {
    int32_t page = (app->lp_tune_scroll == 0) ? 1 : 0;
    if (lp_param_page(app->lp_tune_idx) != page) {
        app->lp_tune_idx = (int32_t)((page == 0) ? kPage1Tiles[0] : kPage2Tiles[0]);
    }
    app->lp_tune_scroll = page;
    app->dirty = 1u;
}

static void lp_enter_import(struct cine_app *app);

/* Current Top Bar slot: 0 OFF, 1..5 ALL..FILM, 6 SD, 7 DONE */
static int lp_top_tab_index(const struct cine_app *app) {
    if (app->lp_focus_col == 2) return TOP_DONE_IDX;
    if (app->lp_tab == LP_TAB_IMPORT) return 6; /* SD */
    if (app->lp_sel == 0) return 0;             /* OFF */
    for (int i = 1; i <= 5; i++) {
        if (app->lp_filter == (int32_t)kTopTabFilter[i]) return i;
    }
    return 1; /* ALL */
}

/* Cycle Top Bar: OFF <-> ALL <-> SONY <-> FUJI <-> CINE <-> FILM <-> SD <-> DONE
 * Cycling onto DONE sets lp_focus_col = 2 so hardware ENTER presses it. */
static void lp_cycle_top_tab(struct cine_app *app, int dir) {
    int tab = lp_top_tab_index(app);
    int next = (tab + dir) % TOP_BTN_COUNT;
    if (next < 0) next += TOP_BTN_COUNT;
    if (next == TOP_DONE_IDX) {
        app->lp_focus_col = 2; /* DONE focused: ENTER closes, LEFT -> SD, RIGHT -> OFF */
        app->dirty = 1u;
        return;
    }
    app->lp_focus_col = 0;
    if (next == 0) {
        app->lp_tab = LP_TAB_LOOKS;
        lp_select_slot(app, 0); /* Stock OFF */
    } else if (next >= 1 && next <= 5) {
        lp_set_filter(app, (int32_t)kTopTabFilter[next]);
    } else if (app->lp_tab != LP_TAB_IMPORT) {
        lp_enter_import(app); /* SD */
    }
}

#define LP_SD_ARENA_BYTES  262144u
#define LP_SD_ARENA_BANKS  4
#define LP_SD_STAGE_BYTES  65536u
#define LP_SD_BANK_PKTS    (ZVC_BUNDLE_MAX_SLOTS * ZVC_PKT_BYTES)

struct lp_sd_bank_meta {
    uint8_t  valid;
    uint8_t  src_kind;
    uint8_t  dir_idx;
    uint8_t  no_fat_chain;
    uint32_t lru_tick;
    int32_t  active_count;
    uint32_t first_cluster;
    uint32_t bytes;
    char     name[64];
    char     short_name[16];
    char     look_names[ZVC_BUNDLE_MAX_SLOTS + 1u][32];
    uint8_t  look_cat[ZVC_BUNDLE_MAX_SLOTS + 1u];
};

struct lp_sd_bank {
    uint8_t                pkts[LP_SD_BANK_PKTS] __attribute__((aligned(8)));
    struct lp_sd_bank_meta meta;
};

struct lp_sd_arena {
    uint32_t          lru_clock;
    uint32_t          reserved;
    struct lp_sd_bank banks[LP_SD_ARENA_BANKS];
    uint8_t           stage[LP_SD_STAGE_BYTES] __attribute__((aligned(8)));
};

_Static_assert(sizeof(struct zvc_fsys_api) <= sizeof(((struct cine_app *)0)->lp_fsys_cache),
               "lp_fsys_cache too small for struct zvc_fsys_api");
_Static_assert(LP_SD_ARENA_BANKS * (LP_SD_BANK_PKTS + sizeof(struct lp_sd_bank_meta)) + LP_SD_STAGE_BYTES <= LP_SD_ARENA_BYTES,
               "4-way SD pack arena banks + metadata + stage exceeds 262144 bytes");
_Static_assert(sizeof(struct lp_sd_arena) <= LP_SD_ARENA_BYTES,
               "struct lp_sd_arena exceeds 262144-byte mmap2 budget");

static int lp_str_eq_cap(const char *a, const char *b, int cap) {
    for (int i = 0; i < cap; i++) {
        if (a[i] != b[i]) return 0;
        if (a[i] == '\0') return 1;
    }
    return 1;
}

static uint32_t lp_arena_next_tick(struct lp_sd_arena *arena) {
    if (arena->lru_clock >= 0xfffffff0u) {
        for (int i = 0; i < LP_SD_ARENA_BANKS; i++) {
            if (arena->banks[i].meta.valid) {
                arena->banks[i].meta.lru_tick = (uint32_t)(i + 1);
            }
        }
        arena->lru_clock = (uint32_t)LP_SD_ARENA_BANKS;
    }
    return ++arena->lru_clock;
}

static void lp_arena_invalidate_path(struct lp_sd_arena *arena, const struct zvc_pack_entry *pe) {
    for (int i = 0; i < LP_SD_ARENA_BANKS; i++) {
        struct lp_sd_bank_meta *m = &arena->banks[i].meta;
        if (m->valid && m->src_kind == pe->src_kind && m->dir_idx == pe->dir_idx &&
            zsd_streq_ci(m->name, pe->name)) {
            m->valid = 0u;
        }
    }
}

static void lp_enter_import(struct cine_app *app) {
    app->lp_tab = LP_TAB_IMPORT;
    app->lp_focus_col = 0;
    (void)zvc_sd_scan_cached(APP_SD(app), (struct zvc_fsys_api *)(void *)app->lp_fsys_cache);
    if (app->lp_sd_arena && APP_SD(app)->pack_count == 0 &&
        (APP_SD(app)->diag_code & 0xFF000000u) == 0xE1000000u) {
        struct lp_sd_arena *arena = (struct lp_sd_arena *)app->lp_sd_arena;
        for (int i = 0; i < LP_SD_ARENA_BANKS; i++) arena->banks[i].meta.valid = 0u;
    }
    if (app->lp_pack_cursor > APP_SD(app)->pack_count) app->lp_pack_cursor = APP_SD(app)->pack_count;
    lp_sync_pack_scroll(app);
    if (APP_SD(app)->pack_count > 0) {
        int p = cine_str_append(app->pack_banner, 0, 36, "SD: ");
        p = cine_uint_append(app->pack_banner, p, 36, (uint32_t)APP_SD(app)->pack_count);
        (void)cine_str_append(app->pack_banner, p, 36, " packs in /ZVC/");
    } else {
        (void)cine_str_append(app->pack_banner, 0, 36, "No .BIN in /ZVC/");
    }
    app->dirty = 1u;
}

__attribute__((noinline))
static void lp_import_pack(struct cine_app *app, int32_t pack_idx) {
    if (pack_idx <= 0) {
        app->lp_pack_gen++;
        app->lp_hw_valid = 0u;
        app->lp_custom_pack = 0;
        app->lp_pack_applied = 0;
        app->lp_active_count = (int32_t)CINE_LUT56_COUNT;
        lp_load_builtin_names(app);
        lp_reset_all_adj(app);
        app->lp_ab_orig = 0;
        app->lp_sel = app->lp_cursor = 1;
        app->lp_last_sel = 1;
        app->lp_scroll = 0;
        app->lp_filter = LP_FILTER_ALL;
        app->lp_focus_col = 0;
        app->lp_tab = LP_TAB_LOOKS;
        lp_sync_tune_page(app);
        (void)cine_lp_apply_hw_adj(app, 1);
        (void)cine_str_append(app->pack_banner, 0, 36, "Loaded Built-in 56");
        cine_lp_update_status(app);
        app->dirty = 1u;
        return;
    }

    if (pack_idx > APP_SD(app)->pack_count) return;
    const struct zvc_pack_entry *pe = &APP_SD(app)->packs[pack_idx - 1];

    if (!app->lp_sd_arena && !app->lp_sd_pkts) {
        void *mem = zsd_mmap_anon(LP_SD_ARENA_BYTES);
        if (mem) {
            struct lp_sd_arena *ar = (struct lp_sd_arena *)mem;
            ar->lru_clock = 0u;
            ar->reserved = 0u;
            for (int i = 0; i < LP_SD_ARENA_BANKS; i++) ar->banks[i].meta.valid = 0u;
            app->lp_sd_arena = mem;
            app->lp_sd_arena_bytes = LP_SD_ARENA_BYTES;
        }
    }

    if (app->lp_sd_arena) {
        struct lp_sd_arena *arena = (struct lp_sd_arena *)app->lp_sd_arena;
        int hit = -1;
        for (int i = 0; i < LP_SD_ARENA_BANKS; i++) {
            struct lp_sd_bank_meta *m = &arena->banks[i].meta;
            if (!m->valid) continue;
            if (m->active_count >= 1 && m->active_count <= (int32_t)ZVC_BUNDLE_MAX_SLOTS &&
                m->src_kind == pe->src_kind && m->dir_idx == pe->dir_idx &&
                m->no_fat_chain == pe->no_fat_chain && m->first_cluster == pe->cluster &&
                m->bytes == pe->bytes &&
                lp_str_eq_cap(m->name, pe->name, 64) &&
                lp_str_eq_cap(m->short_name, pe->short_name, 16)) {
                hit = i;
                break;
            }
            if (m->src_kind == pe->src_kind && m->dir_idx == pe->dir_idx &&
                zsd_streq_ci(m->name, pe->name)) {
                m->valid = 0u;
            }
        }

        struct lp_sd_bank *bank = 0;
        if (hit >= 0) {
            bank = &arena->banks[hit];
            bank->meta.lru_tick = lp_arena_next_tick(arena);
        } else {
            uint32_t blen = 0u, cnt = 0u, fcrc = 0u;
            int rrc = zvc_sd_read_pack(APP_SD(app), pack_idx - 1, arena->stage,
                                       ZVC_BUNDLE_MAX_BYTES, &blen);
            if (rrc != 0) {
                lp_arena_invalidate_path(arena, pe);
                (void)cine_str_append(app->pack_banner, 0, 36, "SD read failed");
                app->dirty = 1u;
                return;
            }
            int vrc = zvc_bundle_validate(arena->stage, blen, &cnt, &fcrc);
            if (vrc != 0) {
                lp_arena_invalidate_path(arena, pe);
                (void)cine_str_append(app->pack_banner, 0, 36,
                    (vrc == ZSD_ERR_CRC_FILE || vrc == ZSD_ERR_CRC_REC) ? "CRC mismatch" : "Invalid .BIN");
                app->dirty = 1u;
                return;
            }

            int vic = -1;
            for (int i = 0; i < LP_SD_ARENA_BANKS; i++) {
                if (!arena->banks[i].meta.valid) { vic = i; break; }
            }
            if (vic < 0) {
                vic = 0;
                for (int i = 1; i < LP_SD_ARENA_BANKS; i++) {
                    if (arena->banks[i].meta.lru_tick < arena->banks[vic].meta.lru_tick) vic = i;
                }
            }
            bank = &arena->banks[vic];
            struct lp_sd_bank_meta *m = &bank->meta;
            m->valid = 0u;
            (void)cine_utf8_copy(m->look_names[0], 0, 32, "Stock (Off)", 31);
            m->look_cat[0] = 0u;
            for (uint32_t i = 0u; i < cnt; i++) {
                const uint8_t *rec = arena->stage + ZVC_BUNDLE_HDR_BYTES + i * ZVC_BUNDLE_REC_BYTES;
                zvc_bundle_build_pkt(rec, i, bank->pkts + i * ZVC_PKT_BYTES);
                const char *rname = (const char *)(rec + 32u);
                if (!rname[0]) rname = (const char *)rec;
                (void)cine_utf8_copy(m->look_names[i + 1u], 0, 32, rname, 31);
                m->look_cat[i + 1u] = lp_classify_look_name(rname);
            }
            for (uint32_t i = cnt; i < ZVC_BUNDLE_MAX_SLOTS; i++) {
                m->look_names[i + 1u][0] = '\0';
                m->look_cat[i + 1u] = 0u;
            }
            m->src_kind = pe->src_kind;
            m->dir_idx = pe->dir_idx;
            m->no_fat_chain = pe->no_fat_chain;
            m->active_count = (int32_t)cnt;
            m->first_cluster = pe->cluster;
            m->bytes = pe->bytes;
            cine_memset(m->name, 0, sizeof(m->name));
            (void)cine_utf8_copy(m->name, 0, (int)sizeof(m->name), pe->name, (int)sizeof(m->name) - 1);
            cine_memset(m->short_name, 0, sizeof(m->short_name));
            (void)cine_utf8_copy(m->short_name, 0, (int)sizeof(m->short_name), pe->short_name,
                                 (int)sizeof(m->short_name) - 1);
            m->lru_tick = lp_arena_next_tick(arena);
            m->valid = 1u;
        }

        app->lp_pack_gen++;
        app->lp_hw_valid = 0u;
        app->lp_sd_pkts = bank->pkts;
        int32_t cnt = bank->meta.active_count;
        for (int32_t i = 0; i <= cnt; i++) {
            cine_memcpy(app->look_names[i], bank->meta.look_names[i], 32u);
            app->look_cat[i] = bank->meta.look_cat[i];
        }
        for (int32_t i = cnt + 1; i <= LP_MAX_SLOTS; i++) {
            app->look_names[i][0] = '\0';
            app->look_cat[i] = 0u;
        }

        app->lp_active_count = cnt;
        app->lp_custom_pack = 1;
        app->lp_pack_applied = pack_idx;
        lp_reset_all_adj(app);
        app->lp_ab_orig = 0;
        app->lp_sel = app->lp_cursor = 1;
        app->lp_last_sel = 1;
        app->lp_scroll = 0;
        app->lp_filter = LP_FILTER_ALL;
        app->lp_focus_col = 0;
        app->lp_tab = LP_TAB_LOOKS;
        lp_sync_tune_page(app);
        (void)cine_lp_apply_hw_adj(app, 1);
        (void)cine_str_append(app->pack_banner, 0, 36, "Imported SD pack OK");
        cine_lp_update_status(app);
        app->dirty = 1u;
        return;
    }

    if (!app->lp_sd_pkts) {
        app->lp_sd_pkts = (uint8_t *)zsd_mmap_anon(65536u);
        if (!app->lp_sd_pkts) {
            (void)cine_str_append(app->pack_banner, 0, 36, "Out of memory");
            app->dirty = 1u;
            return;
        }
    }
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

    app->lp_pack_gen++;
    app->lp_hw_valid = 0u;
    (void)cine_utf8_copy(app->look_names[0], 0, 32, "Stock (Off)", 31);
    app->look_cat[0] = 0u;
    for (uint32_t i = 0u; i < cnt; i++) {
        const uint8_t *rec = buf + ZVC_BUNDLE_HDR_BYTES + i * ZVC_BUNDLE_REC_BYTES;
        zvc_bundle_build_pkt(rec, i, app->lp_sd_pkts + i * ZVC_PKT_BYTES);
        const char *rname = (const char *)(rec + 32u);
        if (!rname[0]) rname = (const char *)rec;
        (void)cine_utf8_copy(app->look_names[i + 1u], 0, 32, rname, 31);
        app->look_cat[i + 1u] = lp_classify_look_name(rname);
    }
    for (uint32_t i = cnt; i < (uint32_t)LP_MAX_SLOTS; i++) {
        app->look_names[i + 1u][0] = '\0';
        app->look_cat[i + 1u] = 0u;
    }
    zsd_munmap_anon(buf, 65536u);

    app->lp_active_count = (int32_t)cnt;
    app->lp_custom_pack = 1;
    app->lp_pack_applied = pack_idx;
    lp_reset_all_adj(app);
    app->lp_ab_orig = 0;
    app->lp_sel = app->lp_cursor = 1;
    app->lp_last_sel = 1;
    app->lp_scroll = 0;
    app->lp_filter = LP_FILTER_ALL;
    app->lp_focus_col = 0;
    app->lp_tab = LP_TAB_LOOKS;
    lp_sync_tune_page(app);
    (void)cine_lp_apply_hw_adj(app, 1);
    (void)cine_str_append(app->pack_banner, 0, 36, "Imported SD pack OK");
    cine_lp_update_status(app);
    app->dirty = 1u;
}

/* STR -> 100%, FAD -> 0, B-A -> B3/0/A3, G-M -> G3/0/M3, others -> +2/0/-2 */
static void lp_format_param_val(char *dst, int cap, int pidx, int32_t v) {
    int p = 0;
    if (pidx == PAR_STRENGTH) {
        p = cine_uint_append(dst, p, cap, (uint32_t)v * 10u);
        p = cine_str_append(dst, p, cap, "%");
    } else if (pidx == PAR_FADE) {
        p = cine_uint_append(dst, p, cap, (uint32_t)v);
    } else if (pidx == PAR_WB_BA || pidx == PAR_WB_GM) {
        if (v == 0) {
            p = cine_str_append(dst, p, cap, "0");
        } else {
            char ch[2];
            ch[0] = (pidx == PAR_WB_BA) ? ((v > 0) ? 'A' : 'B')
                                        : ((v > 0) ? 'M' : 'G');
            ch[1] = '\0';
            p = cine_str_append(dst, p, cap, ch);
            p = cine_uint_append(dst, p, cap, (uint32_t)((v > 0) ? v : -v));
        }
    } else {
        p = cine_signed_append(dst, p, cap, v);
    }
    dst[p] = '\0';
}

void cine_lp_init(struct cine_app *app) {
    lp_reset_all_adj(app);
    lp_load_builtin_names(app);
    app->lp_active_count = (int32_t)CINE_LUT56_COUNT;
    app->lp_catalog_ready = 0;
    app->lp_cur_digest = ZVC_CATALOG_DIGEST;
    app->lp_tab = LP_TAB_LOOKS;
    app->lp_focus_col = 0; /* Zone 1 default */
    app->lp_cursor = 0;
    app->lp_sel = 0;
    app->lp_last_sel = 1;
    app->lp_scroll = 0;
    app->lp_filter = LP_FILTER_ALL;
    app->lp_nav_dir = 0;
    app->lp_nav_ms = 0u;
    app->lp_ab_orig = 0;
    app->lp_tune_idx = PAR_STRENGTH;
    app->lp_tune_scroll = 0;
    app->lp_pack_cursor = 0;
    app->lp_pack_scroll = 0;
    app->lp_pack_applied = 0;
    app->lp_custom_pack = 0;
    app->lp_sd_pkts = 0;
    app->lp_sd_arena = 0;
    app->lp_sd_arena_bytes = 0u;
    app->lp_pack_gen = 1u;
    app->lp_hw_valid = 0u;
    app->lp_hw_nav_dir = 0u;
    app->lp_hw_slot = 0;
    cine_memset(app->lp_fsys_cache, 0, sizeof(app->lp_fsys_cache));
    (void)cine_str_append(app->pack_banner, 0, 36, "SD /ZVC/*.BIN");
    cine_lp_update_status(app);
}

void cine_lp_open(struct cine_app *app) {
    app->active_view = CINE_VIEW_PICKER;
    app->lp_tab = LP_TAB_LOOKS;
    app->lp_ab_orig = 0;
    app->lp_focus_col = 0; /* Zone 1: Brand & Look List on open */
    app->lp_cursor = app->lp_sel;
    if (app->lp_tune_idx < 0 || app->lp_tune_idx >= LP_NUM_PARAMS) {
        app->lp_tune_idx = PAR_STRENGTH;
    }
    lp_sync_tune_page(app);
    lp_reveal_cursor(app);
    (void)lp_ensure_catalog(app);
    app->dirty = 1u;
}

/* =========================================================================
 * Smooth 3-Zone Hardware Key & Wheel Controls (exact +-1 steps, no jump)
 * lp_focus_col: 0 = Zone 1 (Brand & Look List), 1 = Zone 2 (Bottom Tune Bar),
 *               2 = Top DONE button focused (pressable with ENTER)
 * ========================================================================= */
void cine_lp_handle_key(struct cine_app *app, uint32_t key) {
    if (key == KEY_MENU_PRESS) {
        if (app->lp_focus_col == 1) {
            app->lp_focus_col = 0; /* Zone 2 (Tune) -> Zone 1 instantly: never trapped! */
            app->dirty = 1u;
        } else if (app->lp_focus_col == 0 && app->lp_tab == LP_TAB_IMPORT) {
            app->lp_tab = LP_TAB_LOOKS; /* SD mode -> Look list */
            lp_reveal_cursor(app);
            app->dirty = 1u;
        } else {
            app->active_view = CINE_VIEW_NONE; /* Zone 1 or DONE focused: close LookPicker */
            app->dirty = 1u;
        }
        return;
    }

    /* Zone 3: Top DONE button focused (lp_focus_col == 2) */
    if (app->lp_focus_col == 2) {
        if (key == KEY_ENTER_PRESS) {
            app->active_view = CINE_VIEW_NONE; /* DONE: close LookPicker immediately */
            app->dirty = 1u;
        } else if (key == KEY_LEFT_PRESS) {
            app->lp_focus_col = 0;
            lp_enter_import(app); /* LEFT: back to SD (focus Zone 1) */
        } else if (key == KEY_RIGHT_PRESS) {
            app->lp_focus_col = 0;
            app->lp_tab = LP_TAB_LOOKS;
            lp_select_slot(app, 0); /* RIGHT: wrap around to OFF */
        } else if (key == KEY_UP_PRESS || key == KEY_WHEEL_CCW ||
                   key == KEY_DOWN_PRESS || key == KEY_WHEEL_CW) {
            if (app->lp_tab == LP_TAB_IMPORT) {
                app->lp_tab = LP_TAB_LOOKS; /* leave SD tab to browse Looks */
                lp_reveal_cursor(app);
            }
            app->lp_focus_col = 0;
            int delta = (key == KEY_DOWN_PRESS || key == KEY_WHEEL_CW) ? +1 : -1;
            lp_move_filtered(app, delta); /* back to Zone 1 and browse Looks */
        }
        return;
    }

    /* SD Mode: pick a /ZVC/ .BIN pack */
    if (app->lp_tab == LP_TAB_IMPORT) {
        int total = 1 + APP_SD(app)->pack_count;
        if (key == KEY_UP_PRESS || key == KEY_WHEEL_CCW) {
            app->lp_pack_cursor = (app->lp_pack_cursor + total - 1) % total;
            lp_sync_pack_scroll(app);
            app->dirty = 1u;
        } else if (key == KEY_DOWN_PRESS || key == KEY_WHEEL_CW) {
            app->lp_pack_cursor = (app->lp_pack_cursor + 1) % total;
            lp_sync_pack_scroll(app);
            app->dirty = 1u;
        } else if (key == KEY_ENTER_PRESS) {
            lp_import_pack(app, app->lp_pack_cursor);
            app->lp_focus_col = 0;
        } else if (key == KEY_LEFT_PRESS || key == KEY_RIGHT_PRESS) {
            app->lp_tab = LP_TAB_LOOKS;
            app->lp_focus_col = 0;
            lp_reveal_cursor(app);
            app->dirty = 1u;
        }
        return;
    }

    /* Zone 1: Brand & Look browsing */
    if (app->lp_focus_col == 0) {
        if (key == KEY_UP_PRESS || key == KEY_WHEEL_CCW) {
            lp_move_filtered(app, -1); /* previous look, wraps smoothly */
        } else if (key == KEY_DOWN_PRESS || key == KEY_WHEEL_CW) {
            lp_move_filtered(app, +1); /* next look, wraps smoothly */
        } else if (key == KEY_LEFT_PRESS) {
            lp_cycle_top_tab(app, -1);
        } else if (key == KEY_RIGHT_PRESS) {
            lp_cycle_top_tab(app, +1);
        } else if (key == KEY_ENTER_PRESS) {
            lp_enter_zone2(app); /* Zone 1 -> Zone 2 (restores last look if OFF) */
        }
        return;
    }

    /* Zone 2: Bottom Tune Bar (10 axes across 2 pages) */
    if (key == KEY_LEFT_PRESS || key == KEY_RIGHT_PRESS) {
        int pos = lp_tune_pos(app->lp_tune_idx) + ((key == KEY_RIGHT_PRESS) ? 1 : -1);
        pos = (pos + LP_NUM_PARAMS) % LP_NUM_PARAMS; /* cycle all 10 axes */
        app->lp_tune_idx = (int32_t)kTuneOrder[pos];
        app->lp_tune_scroll = (pos >= 6) ? 1 : 0; /* auto-flip Page 1/2 <-> Page 2/2 */
        app->dirty = 1u;
    } else if (key == KEY_UP_PRESS || key == KEY_WHEEL_CW) {
        lp_adjust_tune(app, +1);
    } else if (key == KEY_DOWN_PRESS || key == KEY_WHEEL_CCW) {
        lp_adjust_tune(app, -1);
    } else if (key == KEY_ENTER_PRESS) {
        app->lp_focus_col = 0; /* ENTER exits Tune -> Zone 1 immediately */
        app->dirty = 1u;
    }
}

/* =========================================================================
 * Touch Controls — Luxury Cinema Geometry (10-12px Safe Margin, Chunkier Pills)
 * Every hitbox generously covers the dock padding around its visual button.
 * ========================================================================= */
void cine_lp_handle_touch(struct cine_app *app, int x, int y, int pressed) {
    if (!pressed) return;

    /* 1. Top Dock (y < 54): OFF..SD flat tabs (y=10, h=38) + DONE pill (526, 10, 102, 38)
     * Generous hitboxes: full dock height, split at the gap midpoints between tabs. */
    if (y < TOP_H) {
        for (int i = 0; i < TOP_BTN_COUNT; i++) {
            int hx0 = (i == 0) ? 0 : (kTopX[i - 1] + kTopW[i - 1] + kTopX[i]) / 2;
            int hx1 = (i == TOP_BTN_COUNT - 1)
                          ? 640
                          : (kTopX[i] + kTopW[i] + kTopX[i + 1]) / 2;
            if (x < hx0 || x >= hx1) continue;
            if (i == 0) {
                app->lp_tab = LP_TAB_LOOKS;
                app->lp_focus_col = 0;
                lp_select_slot(app, 0); /* Stock OFF */
            } else if (i >= 1 && i <= 5) {
                lp_set_filter(app, (int32_t)kTopTabFilter[i]); /* ALL..FILM (sets Zone 1) */
            } else if (i == 6) {
                if (app->lp_tab == LP_TAB_IMPORT) {
                    app->lp_tab = LP_TAB_LOOKS;
                    app->lp_focus_col = 0;
                    lp_reveal_cursor(app);
                    app->dirty = 1u;
                } else {
                    lp_enter_import(app);
                }
            } else {
                app->active_view = CINE_VIEW_NONE; /* DONE: close LookPicker */
                app->dirty = 1u;
            }
            return;
        }
        return;
    }

    /* 2. Bottom Tune Dock (y >= 398): TUNE pill (12, 406, 78, 62) + 6 Tune tiles (x=96+i*88, 406, 82, 62)
     * Generous hitboxes: TUNE covers x < 92, each tile extends to the gap midpoints. */
    if (y >= BOT_DOCK_Y) {
        if (x < (TILE_X0 - 4)) {
            lp_toggle_tune_page(app);
            lp_enter_zone2(app);
            return;
        }
        for (int i = 0; i < TILE_COUNT; i++) {
            int tx = TILE_X0 + i * TILE_STEP;
            int hx0 = (i == 0) ? (TILE_X0 - 4) : (tx - TILE_GAP / 2);
            int hx1 = (i == TILE_COUNT - 1) ? 640 : (tx + TILE_W + TILE_GAP / 2);
            if (x < hx0 || x >= hx1) continue;
            if (app->lp_tune_scroll == 0) {
                lp_select_tune(app, (int32_t)kPage1Tiles[i]);
            } else if (i < 4) {
                lp_select_tune(app, (int32_t)kPage2Tiles[i]);
            } else if (i == 4) {
                lp_enter_zone2(app);
                cine_lp_reset_active_adj(app); /* RESET -> ZERO */
            } else {
                lp_toggle_ab(app); /* A/B -> ORIG / LOOK */
                app->lp_focus_col = 1;
                app->dirty = 1u;
            }
            return;
        }
        return;
    }

    /* 3. Left Look Dock (x < 196, y=54..398): 6 Look / SD Pack cards (x=12, w=174, h=48, y=60+r*54)
     * Generous hitboxes: full dock width and gap midpoints (first to dock top, last to dock bottom). */
    if (x < LEFT_DOCK_W && y >= LEFT_DOCK_Y && y < (LEFT_DOCK_Y + LEFT_DOCK_H)) {
        for (int r = 0; r < LP_ROWS; r++) {
            int ry = LIST_Y0 + r * LIST_ROW_STEP;
            int hy0 = (r == 0) ? LEFT_DOCK_Y : (ry - LIST_ROW_GAP / 2);
            int hy1 = (r == LP_ROWS - 1) ? (LEFT_DOCK_Y + LEFT_DOCK_H)
                                         : (ry + LIST_ROW_H + LIST_ROW_GAP / 2);
            if (y < hy0 || y >= hy1) continue;
            if (app->lp_tab == LP_TAB_IMPORT) {
                int idx = app->lp_pack_scroll + r;
                if (idx < (1 + APP_SD(app)->pack_count)) {
                    app->lp_pack_cursor = idx;
                    lp_import_pack(app, idx); /* load immediately, returns to Look mode */
                    app->lp_focus_col = 0;
                }
            } else {
                int32_t slot = lp_filtered_slot_at(app, app->lp_scroll + r);
                if (slot > 0) {
                    app->lp_focus_col = 0;
                    lp_select_slot(app, slot);
                }
            }
            return;
        }
        return;
    }

    /* 4. Right Slider Dock (x >= 552, y=54..398): readout (554,58,76), [+] (562,106,64,40),
     * track (592,156,4,174), [-] (562,340,64,40). Generous full-width hit zones. */
    if (x >= RIGHT_DOCK_X && y >= RIGHT_DOCK_Y && y < (RIGHT_DOCK_Y + RIGHT_DOCK_H)) {
        int param = cine_clamp(app->lp_tune_idx, 0, LP_NUM_PARAMS - 1);
        if (y < 152) {
            lp_enter_zone2(app);
            lp_adjust_tune(app, +1); /* [+] pill + padding above it */
        } else if (y >= (SLD_MINUS_Y - 6)) {
            lp_enter_zone2(app);
            lp_adjust_tune(app, -1); /* [-] pill + padding below it */
        } else {
            /* Track zone: Top = max_v, Bottom = min_v */
            lp_enter_zone2(app);
            int rel_from_bottom = cine_clamp((SLD_TRK_Y + SLD_TRK_H) - y, 0, SLD_TRK_H);
            int32_t min_v = lp_param_min(param);
            int32_t max_v = lp_param_max(param);
            int32_t span = max_v - min_v;
            int32_t nv = min_v + (rel_from_bottom * span + SLD_TRK_H / 2) / SLD_TRK_H;
            lp_set_param(app, param, nv);
        }
        return;
    }

    /* 5. Open Center Live View (x=196..552, y=54..398): instant A/B compare! */
    lp_toggle_ab(app);
}

/* Slim left-rail scrollbar: graphite track + Champagne Gold thumb (2 panels, only when count > 6) */
static void lp_draw_scrollbar(struct ui_ctx *ui, int count, int scroll) {
    if (count <= LP_ROWS) return;
    int track_h = LP_ROWS * LIST_ROW_STEP - LIST_ROW_GAP;
    int thumb_h = (track_h * LP_ROWS) / count;
    if (thumb_h < 24) thumb_h = 24;
    int max_s = count - LP_ROWS;
    int sc = cine_clamp(scroll, 0, max_s);
    int thumb_y = LIST_Y0 + ((track_h - thumb_h) * sc) / max_s;
    ui_rect(ui, LIST_SB_X, LIST_Y0, LIST_SB_W, track_h, kLuxTrack, 0, 0);
    ui_rect(ui, LIST_SB_X, thumb_y, LIST_SB_W, thumb_h, kLuxGold, 0, 0);
}

/* One left-rail card (2-3 panels, 1 label): elevated bg + 3px gold left accent bar when selected */
static void lp_draw_look_row(struct ui_ctx *ui, int ry, const char *name, int selected) {
    ui_rounded_pill(ui, LIST_X, ry, LIST_W, LIST_ROW_H,
                    selected ? kLuxCardElev : kLuxCardIdle);
    if (selected) {
        ui_rect(ui, LIST_X, ry + 8, LIST_ACCENT_W, LIST_ROW_H - 16, kLuxGold, 0, 0);
    }
    ui_text(ui, LIST_X + 14, ry, LIST_W - 20, LIST_ROW_H, name,
            selected ? kLuxTxtPure : kLuxTxtSoft, HALIGN_LEFT, 0.74f);
}

/* =========================================================================
 * Render — Luxury Cinema Edition (max 59 panels / 33 labels)
 * ========================================================================= */
void cine_lp_render(struct cine_app *app) {
    struct ui_ctx *ui = &app->ui;
    ui_begin_frame(ui);

    int in_sd = (app->lp_tab == LP_TAB_IMPORT) ? 1 : 0;
    int32_t active_slot = (app->lp_sel > 0) ? app->lp_sel : app->lp_last_sel;
    if (active_slot < 1 || active_slot > lp_ui_slot_count(app)) active_slot = 1;
    int param = cine_clamp(app->lp_tune_idx, 0, LP_NUM_PARAMS - 1);
    const struct lp_slot_adj *adj = &app->slot_adj[active_slot];

    /* ---------- 0. FOUR OBSIDIAN GLASS DOCKS (alpha=215) + 1px VIEWFINDER HAIRLINES (8 panels) ---------- */
    ui_rect(ui, 0, TOP_Y, 640, TOP_H, kLuxDock, 0, 0);                                 /* Top Dock (0,0,640,54) */
    ui_rect(ui, LEFT_DOCK_X, LEFT_DOCK_Y, LEFT_DOCK_W, LEFT_DOCK_H, kLuxDock, 0, 0);   /* Left Look Dock (0,54,196,344) */
    ui_rect(ui, RIGHT_DOCK_X, RIGHT_DOCK_Y, RIGHT_DOCK_W, RIGHT_DOCK_H, kLuxDock, 0, 0); /* Right Slider Dock (552,54,88,344) */
    ui_rect(ui, 0, BOT_DOCK_Y, 640, BOT_DOCK_H, kLuxDock, 0, 0);                       /* Bottom Tune Dock (0,398,640,82) */
    ui_rect(ui, 196, 54, 356, 1, kLuxHairline, 0, 0);                                  /* Frame top (196..552, y=54) */
    ui_rect(ui, 196, 397, 356, 1, kLuxHairline, 0, 0);                                 /* Frame bottom (196..552, y=397) */
    ui_rect(ui, 196, 54, 1, 344, kLuxHairline, 0, 0);                                  /* Frame left (x=196) */
    ui_rect(ui, 551, 54, 1, 344, kLuxHairline, 0, 0);                                  /* Frame right (x=551) */

    /* ---------- 1. TOP BAR: 7 flat tabs + 2px gold underline + DONE pill (10 panels, 8 labels) ---------- */
    for (int i = 0; i < TOP_BTN_COUNT; i++) {
        if (i == TOP_DONE_IDX) {
            /* DONE: bright white pill when hardware-focused (lp_focus_col == 2), else Champagne Gold */
            int done_focus = (app->lp_focus_col == 2);
            ui_rounded_pill(ui, TOP_DONE_X, TOP_DONE_Y, TOP_DONE_W, TOP_DONE_H,
                            done_focus ? kLuxTxtPure : kLuxGold);
            ui_text(ui, TOP_DONE_X, TOP_DONE_Y, TOP_DONE_W, TOP_DONE_H, kTopLbl[i],
                    CINE_COL_TEXT_DARK, HALIGN_CENTER, 0.72f);
            continue;
        }
        int active;
        if (i == 0) {
            active = (!in_sd && app->lp_sel == 0); /* OFF */
        } else if (i >= 1 && i <= 5) {
            active = (!in_sd && app->lp_sel > 0 &&
                      app->lp_filter == (int32_t)kTopTabFilter[i]);
        } else {
            active = in_sd; /* SD */
        }
        /* Minimal flat tab (1 panel): Obsidian idle / elevated active + 2px gold underline */
        ui_rect(ui, kTopX[i], TOP_TAB_Y, kTopW[i], TOP_TAB_H,
                active ? kLuxTabAct : kLuxDock, 0, 0);
        ui_text(ui, kTopX[i], TOP_TAB_Y, kTopW[i], TOP_TAB_H, kTopLbl[i],
                active ? kLuxTxtPure : kLuxTxtDim, HALIGN_CENTER, 0.72f);
        if (active) {
            ui_rect(ui, kTopX[i] + 10, TOP_UNDER_Y, kTopW[i] - 20, 2, kLuxGold, 0, 0);
        }
    }

    /* ---------- 2. LEFT LOOK RAIL: 6 sleek cards + 3px gold accent (15 panels, 6 labels) ---------- */
    if (in_sd) {
        int total = 1 + APP_SD(app)->pack_count;
        for (int r = 0; r < LP_ROWS; r++) {
            int idx = app->lp_pack_scroll + r;
            if (idx >= total) break;
            int ry = LIST_Y0 + r * LIST_ROW_STEP;
            const char *pname = (idx == 0) ? "Built-in 56 (3D)"
                                           : APP_SD(app)->packs[idx - 1].name;
            lp_draw_look_row(ui, ry, pname, idx == app->lp_pack_cursor);
        }
        lp_draw_scrollbar(ui, total, app->lp_pack_scroll);
    } else {
        int fcount = lp_filtered_count(app);
        if (fcount <= 0) {
            ui_rounded_pill(ui, LIST_X, LIST_Y0, LIST_W, LIST_ROW_H, kLuxCardIdle);
            ui_text(ui, LIST_X, LIST_Y0, LIST_W, LIST_ROW_H, "Empty filter",
                    kLuxTxtDim, HALIGN_CENTER, 0.70f);
        } else {
            for (int r = 0; r < LP_ROWS; r++) {
                int32_t slot = lp_filtered_slot_at(app, app->lp_scroll + r);
                if (slot < 0) break;
                int ry = LIST_Y0 + r * LIST_ROW_STEP;
                lp_draw_look_row(ui, ry, app->look_names[slot], slot == app->lp_sel);
            }
        }
        lp_draw_scrollbar(ui, fcount, app->lp_scroll);
    }

    /* ---------- 3. RIGHT VERTICAL SLIDER: readout, slim track, pill thumb (9 panels, 4 labels) ---------- */
    int32_t pval = lp_get_param(adj, param);
    int32_t min_v = lp_param_min(param);
    int32_t max_v = lp_param_max(param);
    int bipolar = (min_v < 0);

    /* Top axis readout (554, 58, 76): axis name in gold + formatted value in crisp white */
    char vbuf[16];
    lp_format_param_val(vbuf, 16, param, pval);
    ui_text(ui, SLD_HDR_X, SLD_HDR_Y, SLD_HDR_W, SLD_HDR_NAME_H, kParamShort[param],
            kLuxGold, HALIGN_CENTER, 0.66f);
    ui_text(ui, SLD_HDR_X, SLD_HDR_VAL_Y, SLD_HDR_W, SLD_HDR_VAL_H, vbuf,
            kLuxTxtPure, HALIGN_CENTER, 0.78f);

    /* [+] pill (562, 106, 64, 40) — 14px clear of right edge */
    ui_rounded_pill(ui, SLD_PLUS_X, SLD_PLUS_Y, SLD_BTN_W, SLD_BTN_H, kLuxCardIdle);
    ui_text(ui, SLD_PLUS_X, SLD_PLUS_Y, SLD_BTN_W, SLD_BTN_H, "+",
            kLuxTxtSoft, HALIGN_CENTER, 0.90f);

    /* Sleek 4px vertical track (592, 156, 4, 174) + 1px zero tick + 4px gold fill + pill thumb */
    ui_rect(ui, SLD_TRK_X, SLD_TRK_Y, SLD_TRK_W, SLD_TRK_H, kLuxTrack, 0, 0);
    int32_t span = max_v - min_v;
    int knob_y = SLD_TRK_Y + SLD_TRK_H - (int)(((pval - min_v) * SLD_TRK_H) / span);
    if (bipolar) {
        int mid_y = SLD_TRK_Y + SLD_TRK_H / 2; /* 243 */
        ui_rect(ui, SLD_ZERO_X, mid_y, SLD_ZERO_W, 1, kLuxZero, 0, 0);
        int fy = (knob_y < mid_y) ? knob_y : mid_y;
        int fh = (knob_y < mid_y) ? (mid_y - knob_y) : (knob_y - mid_y);
        if (fh > 0) {
            ui_rect(ui, SLD_TRK_X, fy, SLD_TRK_W, fh, kLuxGold, 0, 0);
        }
    } else {
        int fh = (SLD_TRK_Y + SLD_TRK_H) - knob_y;
        if (fh > 0) {
            ui_rect(ui, SLD_TRK_X, knob_y, SLD_TRK_W, fh, kLuxGold, 0, 0);
        }
    }
    ui_rounded_pill(ui, SLD_KNOB_X, knob_y - SLD_KNOB_H / 2, SLD_KNOB_W, SLD_KNOB_H,
                    kLuxTxtPure);

    /* [-] pill (562, 340, 64, 40) — 14px clear of right edge */
    ui_rounded_pill(ui, SLD_PLUS_X, SLD_MINUS_Y, SLD_BTN_W, SLD_BTN_H, kLuxCardIdle);
    ui_text(ui, SLD_PLUS_X, SLD_MINUS_Y, SLD_BTN_W, SLD_BTN_H, "-",
            kLuxTxtSoft, HALIGN_CENTER, 0.90f);

    /* ---------- 4. BOTTOM TUNE DOCK (y=398..480): TUNE pill (12,406,78,62) + 6 tiles (96+i*88, 406, 82, 62) + gold accent (15 panels, 14 labels) ---------- */
    ui_rounded_pill(ui, PAGE_X, BOT_Y, PAGE_W, BOT_H, kLuxGoldSoft);
    ui_text(ui, PAGE_X, BOT_Y + 8, PAGE_W, 20, "TUNE",
            kLuxGold, HALIGN_CENTER, 0.62f);
    ui_text(ui, PAGE_X, BOT_Y + 30, PAGE_W, 26,
            (app->lp_tune_scroll == 0) ? "1 / 2" : "2 / 2",
            kLuxTxtPure, HALIGN_CENTER, 0.74f);

    for (int i = 0; i < TILE_COUNT; i++) {
        int tx = TILE_X0 + i * TILE_STEP;
        if (app->lp_tune_scroll == 0 ||
            (app->lp_tune_scroll == 1 && i < 4)) {
            int pidx = (app->lp_tune_scroll == 0)
                           ? (int)kPage1Tiles[i]
                           : (int)kPage2Tiles[i];
            int is_active = (pidx == param);
            int32_t v = lp_get_param(adj, pidx);
            int changed = (v != lp_param_default(pidx));
            char tv[16];
            lp_format_param_val(tv, 16, pidx, v);
            ui_rounded_pill(ui, tx, BOT_Y, TILE_W, BOT_H,
                            is_active ? kLuxCardElev : kLuxCardIdle);
            if (is_active) {
                /* 2px Champagne Gold top accent bar */
                ui_rect(ui, tx + TILE_ACCENT_DX, BOT_Y, TILE_ACCENT_W, 2, kLuxGold, 0, 0);
            }
            ui_text(ui, tx, BOT_Y + 8, TILE_W, 20, kParamShort[pidx],
                    is_active ? kLuxGold : kLuxTxtDim,
                    HALIGN_CENTER, 0.62f);
            ui_text(ui, tx, BOT_Y + 30, TILE_W, 26, tv,
                    is_active ? kLuxTxtPure
                              : (changed ? kLuxGold : kLuxTxtSoft),
                    HALIGN_CENTER, 0.74f);
        } else if (i == 4) {
            /* RESET -> ZERO */
            ui_rounded_pill(ui, tx, BOT_Y, TILE_W, BOT_H, kLuxCardIdle);
            ui_text(ui, tx, BOT_Y + 8, TILE_W, 20, "RESET",
                    kLuxTxtDim, HALIGN_CENTER, 0.62f);
            ui_text(ui, tx, BOT_Y + 30, TILE_W, 26, "ZERO",
                    kLuxTxtSoft, HALIGN_CENTER, 0.74f);
        } else {
            /* A/B -> ORIG / LOOK (active = refined cinema red + crisp white text) */
            int ab = app->lp_ab_orig;
            ui_rounded_pill(ui, tx, BOT_Y, TILE_W, BOT_H,
                            ab ? kLuxRed : kLuxCardIdle);
            ui_text(ui, tx, BOT_Y + 8, TILE_W, 20, "A/B",
                    ab ? kLuxTxtPure : kLuxTxtDim,
                    HALIGN_CENTER, 0.62f);
            ui_text(ui, tx, BOT_Y + 30, TILE_W, 26, ab ? "ORIG" : "LOOK",
                    ab ? kLuxTxtPure : kLuxTxtSoft,
                    HALIGN_CENTER, 0.74f);
        }
    }

    /* ---------- 5. OPTIONAL CENTER STATUS TOAST (x=250, y=66, w=240, h=28 — 2 panels, 1 label) ---------- */
    if (app->lp_ab_orig) {
        ui_rounded_pill(ui, TOAST_X, TOAST_Y, TOAST_W, TOAST_H, kLuxRed);
        ui_text(ui, TOAST_X, TOAST_Y, TOAST_W, TOAST_H, "A/B · ORIGINAL",
                kLuxTxtPure, HALIGN_CENTER, 0.72f);
    } else if (in_sd) {
        ui_rounded_pill(ui, TOAST_X, TOAST_Y, TOAST_W, TOAST_H, kLuxDock);
        ui_text(ui, TOAST_X, TOAST_Y, TOAST_W, TOAST_H, app->pack_banner,
                kLuxTxtSoft, HALIGN_CENTER, 0.70f);
    }

    ui_end_frame(ui);
    ui_set_visible(ui, 1);
}
