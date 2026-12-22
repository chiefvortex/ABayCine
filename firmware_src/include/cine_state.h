/*
 * CineA7C v3 — Unified Clean State (Context Guard + CineMenu + CineLookPicker)
 */
#ifndef CINE_STATE_H
#define CINE_STATE_H

#include <stdint.h>
#include "a7c_fw203.h"
#include "ui_cine.h"

#define CINE_MAGIC          0x43413733u /* "CA73" */
#define CINE_HOLD_MS        550u

#define LP_TOTAL_ITEMS      19          /* 0 = Stock, 1..18 = LUT slots */
#define LP_ROWS             5
#define LP_NUM_PARAMS       6
#define LP_PKT_BYTES        2048u
#define LP_SD_BUF_BYTES     4096u

/* Active overlay view (mutually exclusive floating dialogs) */
enum {
    CINE_VIEW_NONE     = 0,  /* Stock Live View (+ optional Cine HUD overlay) */
    CINE_VIEW_MENU     = 1,  /* Independent floating Cine Menu (does NOT replace Sony Menu) */
    CINE_VIEW_PICKER   = 2,  /* Independent Cine LookPicker (18 LUTs + 6-axis Tune + SD Import) */
    CINE_VIEW_DOUBLE   = 3,  /* In-Camera 24MP Double Exposure Studio */
    CINE_VIEW_DBL_PREV = 4,  /* In-Camera Full-Color Preview of /DOUBLE/DBL_XXXX.JPG */
    CINE_VIEW_BIG6     = 5   /* Full-Screen Sony FX6 / VENICE BIG 6 (Home) Screen */
};

/* Cine HUD overlay style on Live View */
enum {
    HUD_OFF     = 0,
    HUD_ARRI    = 1,
    HUD_SONY_FX = 2,
    HUD_BMD     = 3,
    HUD_BIG_SIX = 4,
    HUD_COUNT   = 5
};

/* 16 real Aspect Ratio frame guides (+ OFF) */
enum {
    GUIDE_OFF   = 0,
    GUIDE_276   = 1,  /* 2.76:1 Ultra Panavision */
    GUIDE_239   = 2,  /* 2.39:1 Anamorphic Scope */
    GUIDE_235   = 3,  /* 2.35:1 Cinemascope */
    GUIDE_200   = 4,  /* 2.00:1 Univisium */
    GUIDE_190   = 5,  /* 1.90:1 DCI Full */
    GUIDE_185   = 6,  /* 1.85:1 Cinema Flat */
    GUIDE_169   = 7,  /* 16:9   Widescreen */
    GUIDE_166   = 8,  /* 1.66:1 European Flat */
    GUIDE_32    = 9,  /* 3:2    Full Sensor */
    GUIDE_143   = 10, /* 1.43:1 IMAX */
    GUIDE_137   = 11, /* 1.37:1 Academy */
    GUIDE_43    = 12, /* 4:3    Classic */
    GUIDE_54    = 13, /* 5:4    Large Format */
    GUIDE_11    = 14, /* 1:1    Square */
    GUIDE_45    = 15, /* 4:5    Social Vertical */
    GUIDE_916   = 16, /* 9:16   Reels / Vertical */
    GUIDE_COUNT = 17
};

/* Cine Menu Tabs (5 vertical tabs on left column) */
enum {
    CM_TAB_HUD    = 0,
    CM_TAB_LOOK   = 1,
    CM_TAB_CINE   = 2,
    CM_TAB_PHOTO  = 3,
    CM_TAB_SYSTEM = 4,
    CM_TAB_COUNT  = 5
};

/* LookPicker Tabs (3 clear tabs) */
enum {
    LP_TAB_LOOKS  = 0,
    LP_TAB_TUNE   = 1,
    LP_TAB_IMPORT = 2,
    LP_TAB_COUNT  = 3
};

/* 6 real hardware ISP axes supported by zvc_fl4_fw203.ko */
enum {
    PAR_CONTRAST   = 0,
    PAR_HIGHLIGHT  = 1,
    PAR_SHADOW     = 2,
    PAR_FADE       = 3,
    PAR_SATURATION = 4,
    PAR_STRENGTH   = 5
};

/* Per-slot 6-axis hardware ISP memory */
struct lp_slot_adj {
    int8_t  contrast;   /* -9..+9 */
    int8_t  saturation; /* -9..+9 */
    int8_t  highlight;  /* -9..+9 */
    int8_t  shadow;     /* -9..+9 */
    uint8_t fade;       /*  0..9  */
    uint8_t strength10; /*  1..10 */
    uint8_t pad[2];
};

/* Thread-safe input event ring (written by EventManager::push hook, drained on UI thread) */
#define INPUT_Q_CAP 16
struct input_queue {
    volatile uint32_t head;
    volatile uint32_t tail;
    volatile uint32_t keys[INPUT_Q_CAP];
};

struct cine_app {
    /* mlv2 Mods menu live status header (must stay at offset 0) */
    uint32_t status_magic;     /* 0x46534c31u ("FSL1") */
    char     status_text[16];

    uint32_t magic;
    int32_t  attached;
    uint32_t ui_tid;
    uint32_t last_tick_ms;

    /* System handles & Ticker widget */
    void    *ws_sys;
    void    *infra_keys;
    void    *ticker_layer;
    uint32_t ticker_layer_id;
    uintptr_t orig_ticker_vptr;
    uintptr_t ticker_vtable[42];
    uint8_t  ticker_buf[UI_PANEL_BYTES];

    /* Shared Cine Rounded UI Engine */
    struct ui_ctx ui;

    /* Context Isolation (Live View vs Sony Menu vs Playback) */
    volatile uint32_t hud_suppressed;     /* 1 while user opened Sony Menu / Settings / Playback */
    volatile uint32_t playback_active;    /* 1 while user is inside Sony Playback */
    volatile uint32_t active_view;        /* CINE_VIEW_NONE / MENU / PICKER */
    uint32_t dirty;                       /* 1 = redraw needed on UI thread */

    /* Hold-Trash detector (short press = Sony EVF/LCD intact; hold >= 550ms = Cine Menu) */
    volatile uint32_t trash_down;
    volatile uint32_t trash_down_ms;
    volatile uint32_t trash_hold_fired;
    volatile uint32_t trash_replaying;    /* 1 while re-injecting short Trash to Sony */
    void             *evmgr_ptr;          /* captured EventManager* for safe short-press replay */

    /* Input queue (input thread -> UI thread) */
    struct input_queue inq;

    /* Touch & Swipe state (independent of Menu Touch Full) */
    uint32_t last_touch_state;
    uint32_t swipe_mode;       /* 0=none, 1=left->right (Picker), 2=top->down (Menu) */
    int32_t  swipe_x0;
    int32_t  swipe_y0;
    uint32_t swipe_t0;
    int32_t  touch_down;
    int32_t  touch_x;
    int32_t  touch_y;
    uint32_t wait_touch_release; /* Prevents swipe-lift from immediately closing overlay */

    /* ---------------- Cine Menu State (2-column A7C nav) ---------------- */
    int32_t  cm_tab;           /* 0..2 (HUD / LOOK / SYSTEM) */
    int32_t  cm_focus_col;     /* 0 = Tab column (left), 1 = Item list (right) */
    int32_t  cm_item;          /* 0..3 selected item inside current tab */

    /* Cine HUD & Video Recording Settings */
    int32_t  frame_guide;      /* GUIDE_OFF .. GUIDE_916 */
    int32_t  center_mark;      /* 0=OFF, 1=CROSS, 2=CORNERS, 3=BOTH */
    int32_t  rec_tally;        /* 0=OFF, 1=BIG 6 HUD, 2=REC TALLY, 3=BIG6+TALLY */
    int32_t  rec_lock_mode;    /* 0=OFF, 1=AWB, 2=AE, 3=AWB+AE (Auto lock on REC!) */
    int32_t  venc_bitrate;     /* 0=STOCK(100M), 1=150M, 2=200M (real /proc/cine_venc B0..B2) */
    int32_t  venc_422;         /* 0=4:2:0, 1=1080p 10-bit 4:2:2 (real /proc/cine_venc C0..C1) */
    int32_t  venc_opengate;    /* 0=OFF, 1=Open Gate 3:2 6K 24p/25p (real /proc/cine_venc O0..O1) */
    int32_t  lcd_color_idx;    /* 0..15 (7 = Stock Neutral) Monitor-Only LCD/EVF PanelColor */
    int32_t  matte_dim;        /* 0=LINE, 1=DIM 50% */

    /* ---------------- Live Telemetry & REC Auto-Lock (Wave 2 Big 6) ---------------- */
    uintptr_t vu2_base;        /* runtime r-xp base of /usr/lib/viewUnified2.so */
    uint32_t  tel_last_ms;     /* fast tick (~33ms in BIG 6 for 30fps Audio VU) */
    uint32_t  tel_slow_last_ms;/* slow tick (~200ms for ISO/WB/Shutter/Batt) */
    uint32_t  tel_rec_start_ms;
    int32_t   tel_is_rec;      /* 0=STBY, 1=REC */
    int32_t   tel_rec_sec;     /* elapsed seconds while recording */
    int32_t   tel_shutter_num;
    int32_t   tel_shutter_den;
    int32_t   tel_fnum100;     /* e.g. 180 -> F1.8, 280 -> F2.8, 0 -> -- */
    int32_t   tel_iso;         /* e.g. 800, 0 -> -- */
    int32_t   tel_iso_auto;    /* 1 if ISO AUTO */
    int32_t   tel_wb_mode;     /* 1=AWB, 2=DAY, ..., 14=CTEMP */
    int32_t   tel_wb_kelvin;   /* e.g. 5500 */
    int32_t   tel_batt;        /* 0..100, -1=unknown */
    int32_t   tel_audio_l;     /* CH1 audio level (0..15 segments, PPM smoothed) */
    int32_t   tel_audio_r;     /* CH2 audio level (0..15 segments, PPM smoothed) */
    int32_t   tel_audio_pk_l;  /* CH1 Sony hardware peak hold (0..15) */
    int32_t   tel_audio_pk_r;  /* CH2 Sony hardware peak hold (0..15) */
    int32_t   tel_mov_fmt;     /* 11=XAVC S 4K, 10=XAVC S HD, 3=AVCHD, 4=MP4 */
    int32_t   tel_mov_fps;     /* 10=60p/50p, 14=30p/25p, 11=24p, 4/6=120p/100p */
    int32_t   tel_mov_br;      /* 2=100M, 3=60M, 1=50M, 4=25M, 5/6=16M */
    int32_t   tel_mov_pal;     /* 0=NTSC, 1=PAL (0x010704fd) */
    int32_t   tel_ael_active;  /* 1 if AE locked */
    int32_t   tel_awbl_active; /* 1 if AWB locked */
    int32_t   rec_ae_locked;   /* 1 if WE locked AE on REC start */
    int32_t   rec_awb_locked;  /* 1 if WE locked AWB on REC start */
    volatile uint32_t big6_return_pending; /* 1 while inside Sony native ISO/WB/Shutter view */
    volatile uint32_t big6_open_ms;        /* timestamp when Sony native view was opened */
    volatile uint32_t big6_reopen_at_ms;   /* non-zero: reopen BIG 6 at this timestamp */
    volatile uint32_t last_key_id; /* Live hex key detector */
    int32_t  opt_hold_trash;   /* 1 = Short-press Trash opens Cine Menu */
    int32_t  opt_swipe_picker; /* 1 = Swipe Left opens LookPicker */
    int32_t  opt_swipe_menu;   /* 1 = Swipe Top opens Cine Menu */

    /* ---------------- Cine LookPicker State (Full 18 LUTs + 6 Tune + SD) ---------------- */
    int32_t  lp_tab;           /* LP_TAB_LOOKS / TUNE / IMPORT */
    int32_t  lp_focus_col;     /* 0 = Top tabs, 1 = Content list */
    int32_t  lp_cursor;        /* 0 = Stock, 1..active_count */
    int32_t  lp_scroll;        /* rolling 5-row window */
    int32_t  lp_sel;           /* currently applied LUT slot (0..18) */
    int32_t  lp_last_sel;      /* last non-zero LUT slot (1..18) */
    int32_t  lp_ab_orig;       /* 1 = A/B comparing original Stock */
    int32_t  lp_tune_idx;      /* 0..5 hardware axis */
    int32_t  lp_tune_scroll;   /* 0..1 */
    int32_t  lp_pack_cursor;   /* 0 = Built-in 18, 1..sd.pack_count */
    int32_t  lp_pack_scroll;
    int32_t  lp_pack_applied;
    int32_t  lp_catalog_ready;
    int32_t  lp_last_rc;
    int32_t  lp_active_count;  /* 1..18 */
    int32_t  lp_custom_pack;   /* 0 = Built-in, 1 = SD Pack */
    uint32_t lp_cur_digest;

    struct lp_slot_adj slot_adj[LP_TOTAL_ITEMS];
    uint8_t  sd_buf[LP_SD_BUF_BYTES] __attribute__((aligned(8)));
    uint8_t  pkt_buf[LP_PKT_BYTES];
    char     look_names[LP_TOTAL_ITEMS][32];
    char     pack_banner[36];

    /* ---------------- In-Camera Double Exposure Studio ---------------- */
    int32_t  dbl_mode;         /* 0=SCREEN, 1=AVERAGE, 2=LIGHTEN, 3=ADD, 4=DARKEN */
    int32_t  dbl_mix_idx;      /* 0..4 (50/50, 60/40, 70/30, 40/60, 30/70) */
    int32_t  dbl_cursor;       /* 0..3 */
    int32_t  dbl_busy;         /* 1 while streaming MCU blend in progress */
    int32_t  dbl_pct;          /* 0..100 */
    int32_t  dbl_pair_ok;      /* 1 if 2 newest JPGs found */
    int32_t  dbl_auto_stage;   /* 0=OFF, 1=WAIT_SHOT1, 2=WAIT_SHOT2 (Canon/Fuji Auto 2-Shot!) */
    uint32_t dbl_last_poll_ms; /* throttle SD poll to ~700ms in Auto 2-Shot mode */
    uint32_t dbl_saved_until_ms; /* show brief SAVED toast on Live View */
    void    *dbl_work;         /* temporary mmap2 workspace (freed on finish/abort) */
    char     dbl_baseline[32]; /* newest JPG filename when Auto 2-Shot started */
    char     dbl_path_a[96];
    char     dbl_path_b[96];
    char     dbl_name_a[32];
    char     dbl_name_b[32];
    char     dbl_out_name[20];
    char     dbl_out_path[64];
    char     dbl_status[64];

    /* GPU Bitmap Layer (GEN_CacheInsImg 480x320) for Ghost Overlay & Preview */
    void    *dbl_bmp_layer;
    uint32_t dbl_bmp_layer_id;
    int32_t  dbl_bmp_ready;
    int32_t  dbl_bmp_visible;
    uint8_t  dbl_bmp_wgt[640] __attribute__((aligned(8)));

    /* ---------------- Hardware LCD False Color (VPH 0xF3445000) ---------------- */
    int32_t   fc_mode;          /* 0=OFF, 1=Rec.709, 2=S-Log3, 3=Atomos, 4=Skin */
    int32_t   fc_bak_valid;     /* 1 if stock LCD chroma + LUT backed up */
    uintptr_t fc_panel_va;      /* mmap2 VA of 0xF3445000 */
    uint32_t  fc_last_ms;       /* watcher tick throttle */
    uint32_t  fc_bak_yc[4];     /* backup of 0xF344512C..0xF3445138 */
    uint32_t  fc_bak_lut[3][17];/* backup of 0xF3445400/450/4A0 */

    /* ---------------- Open Gate 3:2 libmpr.so tkhd File Tag Hook ---------------- */
    int32_t   og_tkhd_hooked;   /* 1 if libmpr.so tkhd serializer hooked */
    uintptr_t og_tkhd_site;     /* live VA in libmpr.so */
    uintptr_t og_tkhd_tramp;    /* mmap2 RWX replay trampoline */
};

/* Global BSS state (linker places __smod_bss right after .text) */
extern uint8_t __smod_bss[] __attribute__((visibility("hidden")));
#define CINE_APP ((struct cine_app *)(void *)__smod_bss)

/* Module APIs */
void cine_menu_init(struct cine_app *app);
void cine_menu_handle_key(struct cine_app *app, uint32_t key);
void cine_menu_handle_touch(struct cine_app *app, int x, int y, int pressed);
void cine_menu_render(struct cine_app *app);
void cine_hud_render(struct cine_app *app);
void cine_big6_render(struct cine_app *app);
void cine_big6_handle_key(struct cine_app *app, uint32_t key);
void cine_big6_handle_touch(struct cine_app *app, int x, int y, int pressed);

void cine_lp_init(struct cine_app *app);
void cine_lp_open(struct cine_app *app);
void cine_lp_handle_key(struct cine_app *app, uint32_t key);
void cine_lp_handle_touch(struct cine_app *app, int x, int y, int pressed);
void cine_lp_render(struct cine_app *app);
void cine_lp_update_status(struct cine_app *app);
int32_t cine_lp_apply_slot(struct cine_app *app, int32_t slot);
void cine_lp_reset_active_adj(struct cine_app *app);

void cine_dbl_init(struct cine_app *app);
void cine_dbl_open(struct cine_app *app);
void cine_dbl_open_preview(struct cine_app *app);
void cine_dbl_toggle_auto(struct cine_app *app);
void cine_dbl_teardown(struct cine_app *app);
void cine_dbl_tick(struct cine_app *app);
void cine_dbl_handle_key(struct cine_app *app, uint32_t key);
void cine_dbl_handle_touch(struct cine_app *app, int x, int y, int pressed);
void cine_dbl_render(struct cine_app *app);
void cine_dbl_bmp_set_visible(struct cine_app *app, int vis);

void cine_tel_init(struct cine_app *app);
void cine_tel_tick(struct cine_app *app);
void cine_tel_release_locks(struct cine_app *app);

void cine_fc_set_mode(struct cine_app *app, int mode);
void cine_fc_tick(struct cine_app *app);
void cine_fc_render_legend(const struct cine_app *app, struct ui_ctx *ui);

int cine_ogtag_install(struct cine_app *app);

#endif /* CINE_STATE_H */
