/*
 * CineA7C v3 — In-Camera 24MP Double Exposure Studio (Pure-RAM, Non-Blocking)
 * - Blends the 2 newest JPEGs from A:/DCIM/ into A:/DOUBLE/DBL_XXXX.JPG
 * - Uses streaming 16-row MCU strips (< 1.2 MB temp mmap2, freed immediately)
 * - Processes 2 strips per UI tick so camera LCD & watchdog never stall
 */
#include "cine_state.h"
#include "dbl_jpeg.h"

#define DB_X        52
#define DB_Y        50
#define DB_W        536
#define DB_H        380
#define DB_CLOSE_X  (DB_X + DB_W - 44)
#define DB_CLOSE_Y  (DB_Y + 12)
#define DB_CLOSE_W  30
#define DB_CLOSE_H  28

#define DB_PREV_X   (DB_X + DB_W - 148)
#define DB_PREV_Y   (DB_Y + 12)
#define DB_PREV_W   96
#define DB_PREV_H   28

#define DB_BMP_W    240
#define DB_BMP_H    160

#define DB_ROW_X    72
#define DB_ROW_Y    146
#define DB_ROW_W    496
#define DB_ROW_H    46
#define DB_ROW_GAP  8
#define DB_ROWS     4

/* Temporary mmap2 workspace (~1.1 MB) allocated ONLY while blending */
struct dbl_work {
    struct dbl_fsys fs;
    struct jdec     dec_a;
    struct jdec     dec_b;
    struct jenc     enc;
    uint16_t        out_w;
    uint16_t        out_h;
    uint16_t        cur_y;
    uint16_t        dct_fast; /* 1 = Direct 4:2:2 DCT-domain AVERAGE (~2s for 24MP!) */
    uint8_t         strip_a[DBL_MAX_WIDTH * 16u * 3u];
    uint8_t         strip_b[DBL_MAX_WIDTH * 16u * 3u];
};

static inline long dbl_sc6(long nr, long a0, long a1, long a2, long a3, long a4, long a5) {
    register long r7 __asm__("r7") = nr;
    register long r0 __asm__("r0") = a0;
    register long r1 __asm__("r1") = a1;
    register long r2 __asm__("r2") = a2;
    register long r3 __asm__("r3") = a3;
    register long r4 __asm__("r4") = a4;
    register long r5 __asm__("r5") = a5;
    __asm__ volatile("svc #0"
                     : "+r"(r0)
                     : "r"(r1), "r"(r2), "r"(r3), "r"(r4), "r"(r5), "r"(r7)
                     : "memory");
    return r0;
}

static inline void *dbl_mmap_work(uint32_t sz) {
    uint32_t aligned = (sz + 4095u) & ~4095u;
    long p = dbl_sc6(ZSD_NR_MMAP2, 0, (long)aligned, ZSD_PROT_RW, ZSD_MAP_PRIV_ANON, -1, 0);
    if (p < 0 && p > -4096) return (void *)0;
    return (void *)(uintptr_t)p;
}

static inline void dbl_munmap_work(void *ptr, uint32_t sz) {
    if (!ptr) return;
    uint32_t aligned = (sz + 4095u) & ~4095u;
    (void)cine_sc2(ZSD_NR_MUNMAP, (long)(uintptr_t)ptr, (long)aligned);
}

static const char *dbl_mode_str(int m) {
    static const char kModes[DBL_BLEND_COUNT][10] = {
        "SCREEN", "AVERAGE", "BRIGHT", "ADDITIVE", "DARK"
    };
    if (m < 0 || m >= DBL_BLEND_COUNT) return "SCREEN";
    return kModes[m];
}

static const char *dbl_mix_str(int idx) {
    static const char kMix[10][6] = {
        "10%", "20%", "30%", "40%", "50%", "60%", "70%", "80%", "90%", "100%"
    };
    if (idx < 0 || idx >= 10) return "100%";
    return kMix[idx];
}

static uint32_t dbl_mix_alpha256(int idx) {
    static const uint16_t kA[10] = { 26u, 51u, 77u, 102u, 128u, 154u, 179u, 205u, 230u, 256u };
    if (idx < 0 || idx >= 10) return 256u;
    return kA[idx];
}

static void dbl_set_status(struct cine_app *app, const char *msg) {
    (void)cine_str_append(app->dbl_status, 0, sizeof(app->dbl_status), msg);
}

/* =========================================================================
 * GPU Bitmap Layer (GEN_CacheInsImg 480x320) for Ghost Overlay & Preview
 * ========================================================================= */
void cine_dbl_bmp_set_visible(struct cine_app *app, int vis) {
    if (!app->dbl_bmp_ready || !app->dbl_bmp_layer) return;
    if (app->dbl_bmp_visible == vis) return;
    app->dbl_bmp_visible = vis;
    ((bool_fn)FN_LAYER_SET_ACTIVE)(app->dbl_bmp_layer, vis ? 1 : 0);
}

static int dbl_bmp_ensure(struct cine_app *app) {
    if (app->dbl_bmp_ready) return 0;
    if (!app->ws_sys) return -1;

    uint32_t lid = ((id_fn)FN_ID_GEN)("CINE_DBL_BMP");
    if (((create_layer_fn)FN_WS_GET_LAYER)(app->ws_sys, &lid)) {
        ((create_layer_fn)FN_WS_DESTROY_LAYER)(app->ws_sys, &lid);
    }
    void *layer = ((create_layer_fn)FN_WS_CREATE_LAYER)(app->ws_sys, &lid);
    if (!layer) return -2;
    ((bool_fn)FN_LAYER_SET_CLEAR)(layer, 0);
    ((bool_fn)FN_LAYER_SET_ACTIVE)(layer, 0);

    cine_memset(app->dbl_bmp_wgt, 0, sizeof(app->dbl_bmp_wgt));
    ((ctor_fn)FN_CIMG_CTOR)(app->dbl_bmp_wgt);
    ((layer_id_fn)FN_WIDGET_SET_LAYER)(app->dbl_bmp_wgt, &lid);
    ((size_fn)FN_CIMG_SET_SIZE)(app->dbl_bmp_wgt, (float)DB_BMP_W, (float)DB_BMP_H);
    app->dbl_bmp_wgt[0x20cu] = 1u; /* enable initializeImageData */
    ((unary_fn)FN_CIMG_INIT_DATA)(app->dbl_bmp_wgt);

    if (app->dbl_bmp_wgt[0x20eu] == 0u) {
        ((unary_fn)FN_CIMG_DTOR)(app->dbl_bmp_wgt);
        ((create_layer_fn)FN_WS_DESTROY_LAYER)(app->ws_sys, &lid);
        return -3;
    }

    app->dbl_bmp_layer = layer;
    app->dbl_bmp_layer_id = lid;
    app->dbl_bmp_ready = 1;
    app->dbl_bmp_visible = 0;
    return 0;
}

static void dbl_bmp_teardown(struct cine_app *app) {
    if (!app->dbl_bmp_ready) return;
    cine_dbl_bmp_set_visible(app, 0);
    ((unary_fn)FN_CIMG_DTOR)(app->dbl_bmp_wgt);
    if (app->ws_sys && app->dbl_bmp_layer_id) {
        if (((create_layer_fn)FN_WS_GET_LAYER)(app->ws_sys, &app->dbl_bmp_layer_id)) {
            ((create_layer_fn)FN_WS_DESTROY_LAYER)(app->ws_sys, &app->dbl_bmp_layer_id);
        }
    }
    app->dbl_bmp_layer = (void *)0;
    app->dbl_bmp_layer_id = 0u;
    app->dbl_bmp_ready = 0;
    app->dbl_bmp_visible = 0;
}

static int dbl_bmp_show_jpg(struct cine_app *app, const char *path, uint8_t alpha, int ghost_full) {
    /* 1. Decode 240x160 RGBA thumbnail into mmap2 RAM FIRST (NEVER hold GPU lock during SD I/O!) */
    uint32_t tmp_bytes = (uint32_t)DB_BMP_W * (uint32_t)DB_BMP_H * 4u;
    uint32_t *rgba = (uint32_t *)zsd_mmap_anon(tmp_bytes);
    if (!rgba) return -1;

    struct dbl_fsys fs;
    cine_memset(&fs, 0, sizeof(fs));
    if (dbl_fsys_init(&fs) != 0) {
        zsd_munmap_anon(rgba, tmp_bytes);
        return -10;
    }
    int rc = dbl_decode_dc_rgba(&fs, path, rgba, DB_BMP_W, DB_BMP_H, (uint32_t)DB_BMP_W, alpha);
    if (rc != 0) {
        zsd_munmap_anon(rgba, tmp_bytes);
        return -2;
    }

    /* 2. Now ensure GPU widget and copy pixels in < 0.5ms with zero I/O inside GPU lock */
    if (dbl_bmp_ensure(app) != 0) {
        zsd_munmap_anon(rgba, tmp_bytes);
        return -3;
    }
    void *img_data = (void *)(app->dbl_bmp_wgt + 0x15cu);
    void *sprite   = (void *)(app->dbl_bmp_wgt + 0x164u);
    void *gfx_img  = ((ptr_unary_fn)FN_IMGDATA_GET_GFX)(img_data);
    if (!gfx_img) { zsd_munmap_anon(rgba, tmp_bytes); return -4; }
    void *grm_bmp  = ((ptr_unary_fn)FN_GFX_GET_INTERNAL)(gfx_img);
    if (!grm_bmp) { zsd_munmap_anon(rgba, tmp_bytes); return -5; }

    /* Create temporary LINEAR (sortingOrder=0) bitmap, copy pixels, then hardware-blit to tiled grm_bmp */
    void *arena = *(void *const *)((const uint8_t *)grm_bmp + 12u);
    const uint8_t *info = *(const uint8_t *const *)((const uint8_t *)grm_bmp + 4u);
    if (!arena || !info) { zsd_munmap_anon(rgba, tmp_bytes); return -7; }
    int32_t fmt = *(const int32_t *)(info + 28u);
    int32_t yuv = *(const int32_t *)(info + 32u);

    void *src_bmp = (void *)0;
    if (((grm_create_fn)FN_GRM_CREATE)(arena, (int16_t)DB_BMP_W, (int16_t)DB_BMP_H,
                                       fmt, yuv, (int16_t)DB_BMP_W, (int16_t)DB_BMP_H,
                                       &src_bmp, 0 /* LINEAR */, 0) != 0 || !src_bmp) {
        zsd_munmap_anon(rgba, tmp_bytes);
        return -8;
    }

    int16_t row_bytes = 0;
    (void)((bmp_row_bytes_fn)FN_BMP_ROW_BYTES)(src_bmp, &row_bytes);
    uint32_t stride_bytes = (row_bytes >= (int16_t)(DB_BMP_W * 4) && row_bytes <= 8192)
                          ? (uint32_t)row_bytes : (uint32_t)(DB_BMP_W * 4);

    void *px = (void *)0;
    if (((grm_lock_fn)FN_GRM_LOCK_WRITE)(src_bmp, -1, &px) != 0 || !px) {
        (void)((grm_destroy_fn)FN_GRM_DESTROY)(src_bmp);
        zsd_munmap_anon(rgba, tmp_bytes);
        return -6;
    }

    uint8_t *dst_base = (uint8_t *)px;
    for (int y = 0; y < DB_BMP_H; y++) {
        const uint32_t *srow = rgba + (uint32_t)y * (uint32_t)DB_BMP_W;
        uint32_t *drow = (uint32_t *)(dst_base + (uint32_t)y * stride_bytes);
        for (int x = 0; x < DB_BMP_W; x++) drow[x] = srow[x];
    }
    (void)((grm_unlock_fn)FN_GRM_UNLOCK_WRITE)(src_bmp);
    zsd_munmap_anon(rgba, tmp_bytes);

    /* Hardware GPU blit (linear src_bmp -> tiled grm_bmp, synchronous) */
    ((cimg_blit_fn)FN_CIMG_BLIT)(app->dbl_bmp_wgt, src_bmp, grm_bmp, 0);
    (void)((grm_destroy_fn)FN_GRM_DESTROY)(src_bmp);

    uint32_t res_id = ((u32_unary_fn)FN_IMGDATA_GET_RES)(img_data);
    ((sprite_res_fn)FN_SPRITE_SET_RES)(sprite, res_id, 0x80u);
    ((unary_fn)FN_SPRITE_REFRESH)(sprite);

    float pos[2];
    float sc[2];
    if (ghost_full) {
        pos[0] = 0.0f;  pos[1] = 27.0f;
        sc[0]  = 2.6667f; sc[1] = 2.6667f;
    } else {
        pos[0] = 80.0f; pos[1] = 74.0f;
        sc[0]  = 2.0f;  sc[1]  = 2.0f;
    }
    ((vec2_fn)FN_WIDGET_SET_POS)(app->dbl_bmp_wgt, pos);
    ((vec2_fn)FN_WIDGET_SET_SCALE)(app->dbl_bmp_wgt, sc);
    if (app->dbl_bmp_layer) {
        ((unary_fn)FN_LAYER_MOVE_LAST)(app->dbl_bmp_layer);
    }
    cine_dbl_bmp_set_visible(app, 1);
    return 0;
}

static void dbl_show_loading_banner(struct cine_app *app, const char *msg) {
    struct ui_ctx *ui = &app->ui;
    ui_begin_frame(ui);
    ui_rounded_box(ui, 150, 198, 340, 84, CINE_COL_BG_GLASS, CINE_COL_AMBER);
    ui_text(ui, 162, 210, 316, 30, msg, CINE_COL_AMBER, HALIGN_CENTER, 0.80f);
    ui_text(ui, 162, 244, 316, 26, "Decoding 24MP JPEG (~5-10s)...",
            CINE_COL_TEXT_DIM, HALIGN_CENTER, 0.66f);
    ui_end_frame(ui);
    ui_set_visible(ui, 1);
}

static void dbl_open_preview(struct cine_app *app, const char *path_opt) {
    char pbuf[64], nbuf[20];
    if (path_opt && path_opt[0]) {
        dbl_str_copy(pbuf, sizeof(pbuf), path_opt);
    } else {
        struct dbl_fsys fs;
        cine_memset(&fs, 0, sizeof(fs));
        if (dbl_find_latest_double(&fs, pbuf, nbuf) != 0) {
            dbl_set_status(app, "No saved /DOUBLE/ photo yet!");
            app->active_view = CINE_VIEW_DOUBLE;
            app->dirty = 1u;
            return;
        }
        dbl_str_copy(app->dbl_out_name, sizeof(app->dbl_out_name), nbuf);
        dbl_str_copy(app->dbl_out_path, sizeof(app->dbl_out_path), pbuf);
    }
    /* Show immediate feedback before the ~5-10s 24MP JPEG decode starts */
    dbl_show_loading_banner(app, "LOADING PREVIEW...");
    int brc = dbl_bmp_show_jpg(app, pbuf, 255u, 0);
    if (brc != 0) {
        int p = cine_str_append(app->dbl_status, 0, sizeof(app->dbl_status), "Preview failed (rc=");
        p = cine_signed_append(app->dbl_status, p, sizeof(app->dbl_status), brc);
        (void)cine_str_append(app->dbl_status, p, sizeof(app->dbl_status), ")");
        app->active_view = CINE_VIEW_DOUBLE;
        app->dirty = 1u;
        return;
    }
    app->active_view = CINE_VIEW_DBL_PREV;
    app->dirty = 1u;
}

void cine_dbl_open_preview(struct cine_app *app) {
    dbl_open_preview(app, (const char *)0);
}

static void dbl_abort_job(struct cine_app *app, const char *msg) {
    if (app->dbl_work) {
        struct dbl_work *w = (struct dbl_work *)app->dbl_work;
        jdec_close(&w->dec_a);
        jdec_close(&w->dec_b);
        if (w->enc.fh) (void)jenc_close(&w->enc);
        dbl_munmap_work(w, (uint32_t)sizeof(*w));
        app->dbl_work = (void *)0;
    }
    app->dbl_busy = 0;
    app->dbl_pct = 0;
    if (msg) dbl_set_status(app, msg);
    app->dirty = 1u;
}

static void dbl_scan_pair(struct cine_app *app) {
    struct dbl_fsys fs;
    cine_memset(&fs, 0, sizeof(fs));
    uint32_t diag = 0u;
    int rc = dbl_find_latest_two_jpgs(&fs,
                                      app->dbl_path_a, app->dbl_name_a,
                                      app->dbl_path_b, app->dbl_name_b,
                                      &diag);
    if (rc == 0) {
        app->dbl_pair_ok = 1;
        dbl_set_status(app, "Ready: Press BLEND & SAVE to merge last 2 JPGs");
    } else {
        app->dbl_pair_ok = 0;
        app->dbl_name_a[0] = '\0';
        app->dbl_name_b[0] = '\0';
        if (rc == -1)      dbl_set_status(app, "Fsys init failed (FW 2.03 check)");
        else if (rc == -2) dbl_set_status(app, "SD card not ready");
        else {
            int p = cine_str_append(app->dbl_status, 0, sizeof(app->dbl_status), "No 2 JPGs (d=");
            static const char kHex[] = "0123456789ABCDEF";
            for (int sh = 28; sh >= 0 && p < (int)sizeof(app->dbl_status) - 2; sh -= 4) {
                app->dbl_status[p++] = kHex[(diag >> sh) & 0xFu];
            }
            app->dbl_status[p++] = ')';
            app->dbl_status[p] = '\0';
        }
    }
}

void cine_dbl_init(struct cine_app *app) {
    app->dbl_mode = DBL_BLEND_SCREEN;
    app->dbl_mix_idx = 9; /* 100% default */
    app->dbl_cursor = 0;  /* Focus Auto 2-Shot */
    app->dbl_busy = 0;
    app->dbl_pct = 0;
    app->dbl_pair_ok = 0;
    app->dbl_auto_stage = 0;
    app->dbl_last_poll_ms = 0u;
    app->dbl_saved_until_ms = 0u;
    app->dbl_work = (void *)0;
    app->dbl_baseline[0] = '\0';
    app->dbl_name_a[0] = '\0';
    app->dbl_name_b[0] = '\0';
    app->dbl_status[0] = '\0';
}

void cine_dbl_open(struct cine_app *app) {
    cine_dbl_bmp_set_visible(app, 0);
    if (!app->dbl_busy) {
        dbl_scan_pair(app);
    }
    app->active_view = CINE_VIEW_DOUBLE;
    app->dirty = 1u;
}

void cine_dbl_teardown(struct cine_app *app) {
    if (app->dbl_work) {
        dbl_abort_job(app, (const char *)0);
    }
    dbl_bmp_teardown(app);
}

static void dbl_start_blend(struct cine_app *app) {
    if (app->dbl_busy) return;
    if (!app->dbl_pair_ok) {
        dbl_scan_pair(app);
        if (!app->dbl_pair_ok) { app->dirty = 1u; return; }
    }

    struct dbl_work *w = (struct dbl_work *)dbl_mmap_work((uint32_t)sizeof(*w));
    if (!w) {
        dbl_set_status(app, "Out of RAM (mmap2 failed)");
        app->dirty = 1u;
        return;
    }
    cine_memset(&w->fs, 0, sizeof(w->fs));
    w->dec_a.fh = 0;
    w->dec_b.fh = 0;
    w->enc.fh = 0;
    app->dbl_work = w;

    if (dbl_fsys_init(&w->fs) != 0) {
        dbl_abort_job(app, "Fsys init failed");
        return;
    }
    if (jdec_open(&w->dec_a, &w->fs, app->dbl_path_a) != 0) {
        dbl_abort_job(app, "Failed to open Photo A (Baseline JPG?)");
        return;
    }
    if (jdec_open(&w->dec_b, &w->fs, app->dbl_path_b) != 0) {
        dbl_abort_job(app, "Failed to open Photo B (Baseline JPG?)");
        return;
    }
    if (w->dec_a.width != w->dec_b.width || w->dec_a.height != w->dec_b.height) {
        dbl_abort_job(app, "Size mismatch! Both photos must be same size");
        return;
    }

    /* Use ultra-fast 4:2:2 DCT-domain path for AVERAGE when both JPEGs match subsampling & no DRI */
    int can_dct = (app->dbl_mode == DBL_BLEND_AVERAGE &&
                   w->dec_a.restart_interval == 0u && w->dec_b.restart_interval == 0u &&
                   w->dec_a.comp[0].h == w->dec_b.comp[0].h &&
                   w->dec_a.comp[0].v == w->dec_b.comp[0].v &&
                   w->dec_a.comp[1].h == 1u && w->dec_a.comp[1].v == 1u &&
                   w->dec_b.comp[1].h == 1u && w->dec_b.comp[1].v == 1u);
    uint8_t y_hv = can_dct ? (uint8_t)((w->dec_a.comp[0].h << 4) | w->dec_a.comp[0].v) : 0x22u;

    if (dbl_next_output_path(&w->fs, app->dbl_path_a[0], app->dbl_out_path, app->dbl_out_name) != 0) {
        dbl_abort_job(app, "Cannot create A:/DOUBLE/");
        return;
    }
    if (jenc_open_sub(&w->enc, &w->fs, app->dbl_out_path, w->dec_a.width, w->dec_a.height, y_hv) != 0) {
        dbl_abort_job(app, "Failed to create output JPG");
        return;
    }

    w->out_w = w->dec_a.width;
    w->out_h = w->dec_a.height;
    w->cur_y = 0u;
    w->dct_fast = (uint16_t)can_dct;
    app->dbl_busy = 1;
    app->dbl_pct = 1;
    dbl_set_status(app, can_dct ? "Fast DCT 24MP 4:2:2..." : "Blending 24MP... Please wait");
    app->dirty = 1u;
}

/* Decode 16 scanlines from a jdec (handles both mcu_h=8 [4:2:2] and mcu_h=16 [4:2:0]) */
static int dbl_decode_16(struct jdec *d, uint8_t *strip, uint32_t w) {
    if (d->mcu_h == 16u) {
        return jdec_decode_mcu_row(d, strip, w);
    }
    /* mcu_h == 8 (Sony 4:2:2 or 4:4:4): decode 2 MCU rows into 16-row strip */
    int rc = jdec_decode_mcu_row(d, strip, w);
    if (rc != 0) return rc;
    if (d->cur_mcu_y < d->mcus_y) {
        (void)jdec_decode_mcu_row(d, strip + w * 8u * 3u, w);
    }
    return 0;
}

/* Non-blocking incremental worker + Canon/Fuji Auto 2-Shot watcher */
void cine_dbl_tick(struct cine_app *app) {
    uint32_t now = cine_now_ms();

    /* Clear temporary SAVED banner after timeout */
    if (app->dbl_saved_until_ms && (int32_t)(now - app->dbl_saved_until_ms) >= 0) {
        app->dbl_saved_until_ms = 0u;
        app->dirty = 1u;
    }

    if (app->dbl_busy && app->dbl_work) {
        struct dbl_work *w = (struct dbl_work *)app->dbl_work;
        uint32_t alpha256 = dbl_mix_alpha256(app->dbl_mix_idx);

        if (w->dct_fast) {
            /* Ultra-fast 4:2:2 DCT-domain AVERAGE: 24 MCU rows/tick -> ~2 seconds for 24MP! */
            for (int step = 0; step < 24 && w->dec_a.cur_mcu_y < w->dec_a.mcus_y; step++) {
                if (dbl_dct_blend_mcu_row(&w->dec_a, &w->dec_b, &w->enc, alpha256) != 0) {
                    dbl_abort_job(app, "DCT blend error");
                    return;
                }
                if (w->enc.err) {
                    dbl_abort_job(app, "SD write error (Card full?)");
                    return;
                }
                uint32_t y_done = (uint32_t)w->dec_a.cur_mcu_y * (uint32_t)w->dec_a.mcu_h;
                w->cur_y = (y_done >= w->out_h) ? w->out_h : (uint16_t)y_done;
            }
        } else {
            /* 4 strips (64 rows) per tick with zero-divide fast path -> ~12-18s for 24MP! */
            for (int step = 0; step < 4 && w->cur_y < w->out_h; step++) {
                int rows_left = (int)(w->out_h - w->cur_y);
                int valid_rows = (rows_left >= 16) ? 16 : rows_left;
                if (dbl_decode_16(&w->dec_a, w->strip_a, w->out_w) != 0 ||
                    dbl_decode_16(&w->dec_b, w->strip_b, w->out_w) != 0) {
                    dbl_abort_job(app, "Decode error mid-image");
                    return;
                }
                dbl_blend_rgb(w->strip_a, w->strip_b, (uint32_t)valid_rows * w->out_w * 3u,
                              app->dbl_mode, alpha256);
                jenc_encode_strip16(&w->enc, w->strip_a, valid_rows);
                if (w->enc.err) {
                    dbl_abort_job(app, "SD write error (Card full?)");
                    return;
                }
                w->cur_y = (uint16_t)(w->cur_y + (uint16_t)valid_rows);
            }
        }

        int32_t pct = (int32_t)(((uint32_t)w->cur_y * 100u) / (uint32_t)w->out_h);
        if (pct > 100) pct = 100;
        if (pct != app->dbl_pct) {
            app->dbl_pct = pct;
            app->dirty = 1u;
        }

        if (w->cur_y >= w->out_h) {
            jdec_close(&w->dec_a);
            jdec_close(&w->dec_b);
            int enc_rc = jenc_close(&w->enc);
            dbl_munmap_work(w, (uint32_t)sizeof(*w));
            app->dbl_work = (void *)0;
            app->dbl_busy = 0;
            if (enc_rc == 0) {
                app->dbl_pct = 100;
                int p = cine_str_append(app->dbl_status, 0, sizeof(app->dbl_status), "DONE! Saved /DOUBLE/");
                (void)cine_str_append(app->dbl_status, p, sizeof(app->dbl_status), app->dbl_out_name);
                app->dbl_saved_until_ms = now + 4500u;
                /* Auto-show full-color In-Camera Preview of finished Double Exposure! */
                if (app->dbl_auto_stage > 0) {
                    app->dbl_auto_stage = 1; /* Ready for next 2-shot pair after preview */
                }
                dbl_open_preview(app, app->dbl_out_path);
                return;
            } else {
                dbl_set_status(app, "Failed to finalize output JPG");
            }
            if (app->dbl_auto_stage > 0) {
                app->dbl_auto_stage = 1; /* Ready for next 2-shot pair! */
            }
            app->dirty = 1u;
        }
        return;
    }

    /* Canon/Fuji Auto 2-Shot watcher: poll SD every 700ms on Live View */
    if (app->dbl_auto_stage > 0 && !app->playback_active &&
        (now - app->dbl_last_poll_ms) >= 700u) {
        app->dbl_last_poll_ms = now;
        struct dbl_fsys fs;
        cine_memset(&fs, 0, sizeof(fs));
        char pa[96], na[32], pb[96], nb[32];
        if (dbl_find_latest_two_jpgs(&fs, pa, na, pb, nb, (uint32_t *)0) == 0) {
            if (dbl_str_cmp_ci(nb, app->dbl_baseline) != 0) {
                dbl_str_copy(app->dbl_baseline, sizeof(app->dbl_baseline), nb);
                if (app->dbl_auto_stage == 1) {
                    /* Shot 1 captured! Lock Photo A and show 38% Ghost Overlay on Live View! */
                    dbl_str_copy(app->dbl_path_a, sizeof(app->dbl_path_a), pb);
                    dbl_str_copy(app->dbl_name_a, sizeof(app->dbl_name_a), nb);
                    app->dbl_auto_stage = 2;
                    app->dbl_saved_until_ms = 0u;
                    if (app->active_view == CINE_VIEW_NONE && !app->hud_suppressed) {
                        (void)dbl_bmp_show_jpg(app, app->dbl_path_a, 140u, 1);
                    }
                    app->dirty = 1u;
                } else if (app->dbl_auto_stage == 2) {
                    /* Shot 2 captured! Hide Ghost Overlay and auto-blend immediately */
                    cine_dbl_bmp_set_visible(app, 0);
                    dbl_str_copy(app->dbl_path_b, sizeof(app->dbl_path_b), pb);
                    dbl_str_copy(app->dbl_name_b, sizeof(app->dbl_name_b), nb);
                    app->dbl_pair_ok = 1;
                    dbl_start_blend(app);
                }
            }
        }
    }
}

static void dbl_toggle_auto(struct cine_app *app) {
    if (app->dbl_auto_stage > 0) {
        app->dbl_auto_stage = 0;
        cine_dbl_bmp_set_visible(app, 0);
        dbl_set_status(app, "Auto 2-Shot OFF");
        app->dirty = 1u;
        return;
    }
    /* Capture current newest JPG as baseline so only NEW shots trigger 1/2 & 2/2 */
    dbl_scan_pair(app);
    dbl_str_copy(app->dbl_baseline, sizeof(app->dbl_baseline),
                 app->dbl_pair_ok ? app->dbl_name_b : "");
    app->dbl_auto_stage = 1;
    app->dbl_last_poll_ms = cine_now_ms();
    app->dbl_saved_until_ms = 0u;
    app->active_view = CINE_VIEW_NONE; /* Exit immediately to Live View to shoot! */
    app->hud_suppressed = 0u;
    app->dirty = 1u;
}

void cine_dbl_toggle_auto(struct cine_app *app) {
    dbl_toggle_auto(app);
}

static void dbl_activate_row(struct cine_app *app, int row, int dir) {
    if (app->dbl_busy) return;
    if (row == 0) {
        dbl_toggle_auto(app);
        return;
    } else if (row == 1) {
        app->dbl_mode = (app->dbl_mode + DBL_BLEND_COUNT + dir) % DBL_BLEND_COUNT;
    } else if (row == 2) {
        app->dbl_mix_idx = (app->dbl_mix_idx + 10 + dir) % 10;
    } else {
        dbl_scan_pair(app);
        dbl_start_blend(app);
    }
    app->dirty = 1u;
}

void cine_dbl_handle_key(struct cine_app *app, uint32_t key) {
    if (app->active_view == CINE_VIEW_DBL_PREV) {
        /* Any key closes the full-color Double Exposure Preview cleanly */
        cine_dbl_bmp_set_visible(app, 0);
        app->active_view = (app->dbl_auto_stage > 0) ? CINE_VIEW_NONE : CINE_VIEW_DOUBLE;
        app->dirty = 1u;
        return;
    }
    if (key == KEY_MENU_PRESS) {
        if (app->dbl_busy) {
            dbl_abort_job(app, "Cancelled by user");
            return;
        }
        app->active_view = CINE_VIEW_MENU;
        app->dirty = 1u;
        return;
    }
    if (app->dbl_busy) return;

    if (key == KEY_UP_PRESS || key == KEY_WHEEL_CCW) {
        app->dbl_cursor = (app->dbl_cursor + DB_ROWS - 1) % DB_ROWS;
        app->dirty = 1u;
    } else if (key == KEY_DOWN_PRESS || key == KEY_WHEEL_CW) {
        app->dbl_cursor = (app->dbl_cursor + 1) % DB_ROWS;
        app->dirty = 1u;
    } else if (key == KEY_LEFT_PRESS) {
        if (app->dbl_cursor == 1 || app->dbl_cursor == 2) {
            dbl_activate_row(app, app->dbl_cursor, -1);
        } else {
            app->active_view = CINE_VIEW_MENU;
            app->dirty = 1u;
        }
    } else if (key == KEY_RIGHT_PRESS || key == KEY_ENTER_PRESS) {
        dbl_activate_row(app, app->dbl_cursor, 1);
    }
}

void cine_dbl_handle_touch(struct cine_app *app, int x, int y, int pressed) {
    if (!pressed) return;
    if (app->active_view == CINE_VIEW_DBL_PREV) {
        cine_dbl_bmp_set_visible(app, 0);
        app->active_view = (app->dbl_auto_stage > 0) ? CINE_VIEW_NONE : CINE_VIEW_DOUBLE;
        app->dirty = 1u;
        return;
    }
    if (!ui_in_rect(x, y, DB_X, DB_Y, DB_W, DB_H) ||
        ui_in_rect(x, y, DB_CLOSE_X, DB_CLOSE_Y, DB_CLOSE_W, DB_CLOSE_H)) {
        if (app->dbl_busy) {
            dbl_abort_job(app, "Cancelled by user");
            return;
        }
        app->active_view = CINE_VIEW_MENU;
        app->dirty = 1u;
        return;
    }
    if (app->dbl_busy) return;

    if (ui_in_rect(x, y, DB_PREV_X, DB_PREV_Y, DB_PREV_W, DB_PREV_H)) {
        dbl_open_preview(app, (const char *)0);
        return;
    }

    for (int i = 0; i < DB_ROWS; i++) {
        int ry = DB_ROW_Y + i * (DB_ROW_H + DB_ROW_GAP);
        if (ui_in_rect(x, y, DB_ROW_X, ry, DB_ROW_W, DB_ROW_H)) {
            app->dbl_cursor = i;
            dbl_activate_row(app, i, 1);
            return;
        }
    }
}

#define DBL_UI_HAS_SHADOW (sizeof(struct ui_ctx) >= 76800u)

struct dbl_ui_cache {
    uint32_t pair_hash;
    uint32_t status_hash;
    int32_t  pct;
    int16_t  fill_w;
    uint8_t  valid;
    uint8_t  view;      /* 1 = CINE_VIEW_DOUBLE, 2 = CINE_VIEW_DBL_PREV */
    uint8_t  attached;
    uint8_t  busy;
    uint8_t  pair_ok;
    uint8_t  auto_on;
    int8_t   cursor;
    uint8_t  mode;
    uint8_t  mix_idx;
    uint8_t  has_bar;
    uint8_t  pad[8];
};

_Static_assert(sizeof(struct dbl_ui_cache) <= 32,
               "struct dbl_ui_cache exceeds 32-byte dbl_ui_cache budget");
_Static_assert(sizeof(struct dbl_ui_cache) <= sizeof(((struct cine_app *)0)->dbl_ui_cache),
               "dbl_ui_cache buffer too small");
_Static_assert((__builtin_offsetof(struct cine_app, dbl_name_a) & 3u) == 0u &&
               (__builtin_offsetof(struct cine_app, dbl_name_b) & 3u) == 0u &&
               (__builtin_offsetof(struct cine_app, dbl_out_name) & 3u) == 0u &&
               (__builtin_offsetof(struct cine_app, dbl_status) & 3u) == 0u,
               "Double Exposure strings must stay 4-byte aligned for SWAR hash");

static inline uint32_t dbl_swar_hash_acc(uint32_t h, const char *s, uint32_t max_words) {
    const uint32_t *wp = (const uint32_t *)(const void *)s;
    for (uint32_t i = 0u; i < max_words; i++) {
        uint32_t w = wp[i];
        uint32_t nul = (w - 0x01010101u) & ~w & 0x80808080u;
        if (nul != 0u) {
            uint32_t lsb = nul & (0u - nul);
            uint32_t tail = w & ((lsb >> 7) - 1u);
            h = (h ^ tail ^ lsb) * 0x9e3779b1u;
            break;
        }
        h = (h ^ w) * 0x9e3779b1u;
    }
    h ^= h >> 16;
    h *= 0x85ebca6bu;
    h ^= h >> 13;
    return h;
}

static inline int dbl_str_eq(const char *a, const char *b) {
    while (*a && *b) {
        if (*a != *b) return 0;
        a++;
        b++;
    }
    return *a == *b;
}

static inline int dbl_has_prefix(const char *s, const char *pfx) {
    while (*pfx) {
        if (*s++ != *pfx++) return 0;
    }
    return 1;
}

static void dbl_format_pair(const struct cine_app *app, uint8_t pair_ok, char pair[72]) {
    int pp = 0;
    if (pair_ok) {
        pp = cine_str_append(pair, pp, 72, "A: ");
        pp = cine_str_append(pair, pp, 72, app->dbl_name_a);
        pp = cine_str_append(pair, pp, 72, "   +   B: ");
        (void)cine_str_append(pair, pp, 72, app->dbl_name_b);
    } else {
        (void)cine_str_append(pair, 0, 72, "No 2 JPGs found in A:/DCIM/ (Shoot 2 photos first)");
    }
}

static void dbl_format_act(uint8_t busy, int32_t pct, char act[40]) {
    if (busy) {
        int p = cine_str_append(act, 0, 40, "BLENDING... ");
        p = cine_uint_append(act, p, 40, (uint32_t)pct);
        (void)cine_str_append(act, p, 40, "%");
    } else {
        (void)cine_str_append(act, 0, 40, "BLEND LAST 2 JPGs NOW");
    }
}

static void dbl_update_text_only(struct ui_ctx *ui, int slot, const char *txt) {
    char tmp[56];
    if (!txt) txt = "";
    cine_utf8_copy(tmp, 0, 56, txt, 55);
    if (!dbl_str_eq(ui->label_cache[slot], tmp)) {
        int i = 0;
        do {
            ui->label_cache[slot][i] = tmp[i];
        } while (tmp[i++]);
        ((text_fn)FN_LABEL_SET_TEXT)(ui->labels[slot], ui->label_cache[slot]);
    }
}

static void dbl_update_label_col_text(struct ui_ctx *ui, int slot,
                                      int x, int y, int w, int h,
                                      const char *txt, const unsigned char col[4],
                                      uint32_t halign, float scale, int text_changed) {
    if (DBL_UI_HAS_SHADOW) {
        int saved = ui->used_labels;
        ui->used_labels = slot;
        ui_text(ui, x, y, w, h, text_changed ? txt : ui->label_cache[slot], col, halign, scale);
        ui->used_labels = saved;
    } else {
        ((color_fn)FN_WIDGET_SET_COLOR)(ui->labels[slot], col);
        if (text_changed) {
            dbl_update_text_only(ui, slot, txt);
        }
    }
}

static void dbl_update_pill_color(struct ui_ctx *ui, int slot,
                                  int x, int y, int w, int h,
                                  const unsigned char fill[4]) {
    if (DBL_UI_HAS_SHADOW) {
        int saved = ui->used_panels;
        ui->used_panels = slot;
        ui_rounded_pill(ui, x, y, w, h, fill);
        ui->used_panels = saved;
    } else {
        ((color_fn)FN_PANEL_SET_COLOR)(ui->panels[slot], fill);
        ((color_fn)FN_PANEL_SET_COLOR)(ui->panels[slot + 1], fill);
    }
}

void cine_dbl_render(struct cine_app *app) {
    struct ui_ctx *ui = &app->ui;
    struct dbl_ui_cache *c = (struct dbl_ui_cache *)(void *)app->dbl_ui_cache;
    uint8_t att = (ui->attached != 0) ? 1u : 0u;
    int font_ok = !att || (ui->layer != (void *)0 &&
                  *(const uint32_t *)(const void *)(ui->labels[0] + 0x2b4u) != 0u);

    if (app->active_view == CINE_VIEW_DBL_PREV) {
        uint32_t shash = dbl_swar_hash_acc(0x811c9dc5u, app->dbl_out_name, 5u);
        if (c->valid == 1u && c->view == 2u && c->attached == att && font_ok &&
            ui->used_panels == 6 && ui->used_labels == 2 &&
            dbl_has_prefix(ui->label_cache[0], "PREVIEW: /DOUBLE/") &&
            dbl_str_eq(ui->label_cache[1], "OK / MENU / Tap anywhere to close")) {
            if (c->status_hash != shash) {
                char hdr[48];
                int hp = cine_str_append(hdr, 0, sizeof(hdr), "PREVIEW: /DOUBLE/");
                (void)cine_str_append(hdr, hp, sizeof(hdr), app->dbl_out_name);
                dbl_update_text_only(ui, 0, hdr);
                c->status_hash = shash;
            }
            ui_set_visible(ui, 1);
            if (app->dbl_bmp_layer && app->dbl_bmp_visible) {
                ((unary_fn)FN_LAYER_MOVE_LAST)(app->dbl_bmp_layer);
            }
            return;
        }

        ui_begin_frame(ui);
        /* Crisp frame around the 480x320 GPU Bitmap Preview at (80, 74) */
        ui_rounded_box(ui, 64, 34, 512, 412, CINE_COL_BG_GLASS, CINE_COL_AMBER);
        char hdr[48];
        int hp = cine_str_append(hdr, 0, sizeof(hdr), "PREVIEW: /DOUBLE/");
        (void)cine_str_append(hdr, hp, sizeof(hdr), app->dbl_out_name);
        ui_text(ui, 78, 40, 484, 28, hdr, CINE_COL_AMBER, HALIGN_CENTER, 0.74f);
        ui_text(ui, 78, 404, 484, 30, "OK / MENU / Tap anywhere to close",
                CINE_COL_TEXT_DIM, HALIGN_CENTER, 0.68f);
        ui_end_frame(ui);
        ui_set_visible(ui, 1);
        /* Keep GPU bitmap layer on top of our frame background! */
        if (app->dbl_bmp_layer && app->dbl_bmp_visible) {
            ((unary_fn)FN_LAYER_MOVE_LAST)(app->dbl_bmp_layer);
        }
        cine_memset(c, 0, (uint32_t)sizeof(*c));
        c->status_hash = shash;
        c->valid = 1u;
        c->view = 2u;
        c->attached = att;
        return;
    }

    uint8_t  pair_ok = (app->dbl_pair_ok != 0) ? 1u : 0u;
    uint32_t phash = pair_ok
        ? dbl_swar_hash_acc(dbl_swar_hash_acc(0x811c9dc5u, app->dbl_name_a, 8u) ^ 0x9e3779b9u,
                            app->dbl_name_b, 8u)
        : 0u;
    uint32_t shash = dbl_swar_hash_acc(0x811c9dc5u, app->dbl_status, 16u);
    int32_t  pct = app->dbl_pct;
    uint8_t  has_bar = (pct > 0) ? 1u : 0u;
    int16_t  fill_w = 0;
    if (has_bar) {
        int fw = (pct >= 100) ? DB_ROW_W : ((DB_ROW_W * (int)pct) / 100);
        if (fw < 12) fw = 12;
        fill_w = (int16_t)fw;
    }
    uint8_t busy = (app->dbl_busy != 0) ? 1u : 0u;
    uint8_t auto_on = (app->dbl_auto_stage != 0) ? 1u : 0u;
    int8_t  cursor = (app->dbl_cursor >= 0 && app->dbl_cursor < DB_ROWS)
                   ? (int8_t)app->dbl_cursor : (int8_t)-1;
    uint8_t mode = (app->dbl_mode >= 0 && app->dbl_mode < DBL_BLEND_COUNT)
                 ? (uint8_t)app->dbl_mode : 0u;
    uint8_t mix_idx = (app->dbl_mix_idx >= 0 && app->dbl_mix_idx < 10)
                    ? (uint8_t)app->dbl_mix_idx : 9u;
    int     bar_y = DB_Y + DB_H - 54;

    if (c->valid == 1u && c->view == 1u && c->attached == att && font_ok &&
        ui->used_panels == (c->has_bar ? 27 : 25) &&
        ui->used_labels == 12 &&
        dbl_str_eq(ui->label_cache[0], "DOUBLE EXPOSURE STUDIO") &&
        dbl_str_eq(ui->label_cache[1], "PREVIEW")) {
        /* 1. Source Pair Banner (Label 3) */
        if (c->pair_ok != pair_ok || c->pair_hash != phash) {
            char pair[72];
            dbl_format_pair(app, pair_ok, pair);
            if (c->pair_ok != pair_ok) {
                dbl_update_label_col_text(ui, 3, DB_ROW_X + 12, DB_Y + 58, DB_ROW_W - 24, 34,
                                          pair, pair_ok ? CINE_COL_AMBER : CINE_COL_TEXT_DIM,
                                          HALIGN_CENTER, 0.68f, 1);
            } else {
                dbl_update_text_only(ui, 3, pair);
            }
            c->pair_ok = pair_ok;
            c->pair_hash = phash;
        }

        /* 2. Rows 0..2 (Panels 15..20, Labels 4..9) */
        for (int i = 0; i < 3; i++) {
            int foc_old = (c->cursor == i);
            int foc_new = (cursor == i);
            int val_chg = (i == 0) ? (c->auto_on != auto_on)
                        : ((i == 1) ? (c->mode != mode) : (c->mix_idx != mix_idx));
            if (foc_old == foc_new && !val_chg) continue;

            int ry = DB_ROW_Y + i * (DB_ROW_H + DB_ROW_GAP);
            const char *val_s = (i == 0) ? (auto_on ? "ON (STOP)" : "START >")
                              : ((i == 1) ? dbl_mode_str((int)mode) : dbl_mix_str((int)mix_idx));
            if (foc_old != foc_new) {
                const unsigned char *bg = foc_new ? CINE_COL_AMBER : CINE_COL_BG_CARD;
                const unsigned char *fg = foc_new ? CINE_COL_TEXT_DARK : CINE_COL_TEXT_WHITE;
                const unsigned char *vf = foc_new ? CINE_COL_TEXT_DARK : CINE_COL_AMBER;
                float sc = (i == 0) ? 0.75f : 0.76f;
                int vx = (i == 0) ? (DB_ROW_X + 296) : (DB_ROW_X + 300);
                int vw = (i == 0) ? 186 : 182;
                dbl_update_pill_color(ui, 15 + i * 2, DB_ROW_X, ry, DB_ROW_W, DB_ROW_H, bg);
                dbl_update_label_col_text(ui, 4 + i * 2, DB_ROW_X + 14, ry, 280, DB_ROW_H,
                                          (const char *)0, fg, HALIGN_LEFT, sc, 0);
                dbl_update_label_col_text(ui, 5 + i * 2, vx, ry, vw, DB_ROW_H,
                                          val_s, vf, HALIGN_RIGHT, sc, val_chg);
            } else {
                dbl_update_text_only(ui, 5 + i * 2, val_s);
            }
        }

        /* 3. Row 3 Action / Progress Button (Panels 21..22, Label 10) */
        {
            int ry3 = DB_ROW_Y + 3 * (DB_ROW_H + DB_ROW_GAP);
            int foc3_old = (c->cursor == 3);
            int foc3_new = (cursor == 3);
            const unsigned char *bg3_old = (!c->busy)
                ? (foc3_old ? CINE_COL_AMBER : CINE_COL_AMBER_DIM)
                : (foc3_old ? CINE_COL_AMBER : CINE_COL_BG_CARD);
            const unsigned char *bg3_new = (!busy)
                ? (foc3_new ? CINE_COL_AMBER : CINE_COL_AMBER_DIM)
                : (foc3_new ? CINE_COL_AMBER : CINE_COL_BG_CARD);
            if (bg3_old != bg3_new) {
                dbl_update_pill_color(ui, 21, DB_ROW_X, ry3, DB_ROW_W, DB_ROW_H, bg3_new);
            }
            int act_chg = (c->busy != busy) || (busy && c->pct != pct);
            if (foc3_old != foc3_new || act_chg) {
                char act[40];
                if (act_chg) dbl_format_act(busy, pct, act);
                if (foc3_old != foc3_new) {
                    dbl_update_label_col_text(ui, 10, DB_ROW_X + 14, ry3, DB_ROW_W - 28, DB_ROW_H,
                                              act, foc3_new ? CINE_COL_TEXT_DARK : CINE_COL_TEXT_WHITE,
                                              HALIGN_CENTER, 0.76f, act_chg);
                } else {
                    dbl_update_text_only(ui, 10, act);
                }
            }
        }

        /* 4. Progress Bar Fill Pill (Panels 25..26) */
        if (c->has_bar != has_bar) {
            if (has_bar) {
                ui->used_panels = 25;
                ui_rounded_pill(ui, DB_ROW_X, bar_y, (int)fill_w, 12, CINE_COL_AMBER);
                if (DBL_UI_HAS_SHADOW) ui_end_frame(ui);
            } else if (DBL_UI_HAS_SHADOW) {
                ui->used_panels = 25;
                ui_end_frame(ui);
            } else {
                const float off[2] = { -1000.0f, -1000.0f };
                ((vec2_fn)FN_WIDGET_SET_POS)(ui->panels[25], off);
                ((size_fn)FN_PANEL_SET_SIZE)(ui->panels[25], 0.0f, 0.0f);
                ((vec2_fn)FN_WIDGET_SET_POS)(ui->panels[26], off);
                ((size_fn)FN_PANEL_SET_SIZE)(ui->panels[26], 0.0f, 0.0f);
                ui->used_panels = 25;
            }
        } else if (has_bar && c->fill_w != fill_w) {
            if (DBL_UI_HAS_SHADOW) {
                ui->used_panels = 25;
                ui_rounded_pill(ui, DB_ROW_X, bar_y, (int)fill_w, 12, CINE_COL_AMBER);
                ui->used_panels = 27;
            } else {
                ((size_fn)FN_PANEL_SET_SIZE)(ui->panels[25], (float)((int)fill_w - 4), 12.0f);
                ((size_fn)FN_PANEL_SET_SIZE)(ui->panels[26], (float)fill_w, 8.0f);
            }
        }

        /* 5. Status Line (Label 11) */
        if (c->status_hash != shash) {
            dbl_update_text_only(ui, 11, app->dbl_status);
            c->status_hash = shash;
        }

        c->pct = pct;
        c->fill_w = fill_w;
        c->busy = busy;
        c->auto_on = auto_on;
        c->cursor = cursor;
        c->mode = mode;
        c->mix_idx = mix_idx;
        c->has_bar = has_bar;
        ui_set_visible(ui, 1);
        return;
    }

    ui_begin_frame(ui);

    ui_rounded_box(ui, DB_X, DB_Y, DB_W, DB_H, CINE_COL_BG_GLASS, CINE_COL_BORDER);

    ui_rounded_pill(ui, DB_X + 16, DB_Y + 16, 6, 18, CINE_COL_AMBER);
    ui_text(ui, DB_X + 30, DB_Y + 10, 290, 30, "DOUBLE EXPOSURE STUDIO",
            CINE_COL_TEXT_WHITE, HALIGN_LEFT, 0.80f);

    ui_rounded_pill(ui, DB_PREV_X, DB_PREV_Y, DB_PREV_W, DB_PREV_H, CINE_COL_AMBER_DIM);
    ui_text(ui, DB_PREV_X, DB_PREV_Y, DB_PREV_W, DB_PREV_H, "PREVIEW",
            CINE_COL_TEXT_WHITE, HALIGN_CENTER, 0.70f);

    ui_rounded_pill(ui, DB_CLOSE_X, DB_CLOSE_Y, DB_CLOSE_W, DB_CLOSE_H, CINE_COL_BG_CARD);
    ui_text(ui, DB_CLOSE_X, DB_CLOSE_Y, DB_CLOSE_W, DB_CLOSE_H, "X",
            CINE_COL_TEXT_WHITE, HALIGN_CENTER, 0.78f);

    ui_rect(ui, DB_X + 14, DB_Y + 46, DB_W - 28, 1, CINE_COL_BORDER, 0, 0);

    /* Source Pair Banner */
    ui_rounded_pill(ui, DB_ROW_X, DB_Y + 58, DB_ROW_W, 34, CINE_COL_BG_CARD);
    char pair[72];
    dbl_format_pair(app, pair_ok, pair);
    ui_text(ui, DB_ROW_X + 12, DB_Y + 58, DB_ROW_W - 24, 34, pair,
            pair_ok ? CINE_COL_AMBER : CINE_COL_TEXT_DIM, HALIGN_CENTER, 0.68f);

    /* 4 Interactive Rows */
    for (int i = 0; i < DB_ROWS; i++) {
        int ry = DB_ROW_Y + i * (DB_ROW_H + DB_ROW_GAP);
        int foc = (cursor == i);
        const unsigned char *bg = (i == 3 && !busy)
            ? (foc ? CINE_COL_AMBER : CINE_COL_AMBER_DIM)
            : (foc ? CINE_COL_AMBER : CINE_COL_BG_CARD);
        const unsigned char *fg = foc ? CINE_COL_TEXT_DARK : CINE_COL_TEXT_WHITE;
        const unsigned char *vf = foc ? CINE_COL_TEXT_DARK : CINE_COL_AMBER;

        ui_rounded_pill(ui, DB_ROW_X, ry, DB_ROW_W, DB_ROW_H, bg);
        if (i == 0) {
            ui_text(ui, DB_ROW_X + 14, ry, 280, DB_ROW_H, "Auto 2-Shot Mode", fg, HALIGN_LEFT, 0.75f);
            ui_text(ui, DB_ROW_X + 296, ry, 186, DB_ROW_H,
                    auto_on ? "ON (STOP)" : "START >", vf, HALIGN_RIGHT, 0.75f);
        } else if (i == 1) {
            ui_text(ui, DB_ROW_X + 14, ry, 280, DB_ROW_H, "Blend Mode", fg, HALIGN_LEFT, 0.76f);
            ui_text(ui, DB_ROW_X + 300, ry, 182, DB_ROW_H, dbl_mode_str((int)mode), vf, HALIGN_RIGHT, 0.76f);
        } else if (i == 2) {
            ui_text(ui, DB_ROW_X + 14, ry, 280, DB_ROW_H, "Blend Opacity (%)", fg, HALIGN_LEFT, 0.76f);
            ui_text(ui, DB_ROW_X + 300, ry, 182, DB_ROW_H, dbl_mix_str((int)mix_idx), vf, HALIGN_RIGHT, 0.76f);
        } else {
            char act[40];
            dbl_format_act(busy, pct, act);
            ui_text(ui, DB_ROW_X + 14, ry, DB_ROW_W - 28, DB_ROW_H, act, fg, HALIGN_CENTER, 0.76f);
        }
    }

    /* Progress bar (when busy or 100%) */
    ui_rounded_pill(ui, DB_ROW_X, bar_y, DB_ROW_W, 12, CINE_COL_BG_CARD);
    if (has_bar) {
        ui_rounded_pill(ui, DB_ROW_X, bar_y, (int)fill_w, 12, CINE_COL_AMBER);
    }

    /* Status line */
    ui_text(ui, DB_X + 16, DB_Y + DB_H - 32, DB_W - 32, 24,
            app->dbl_status, CINE_COL_TEXT_DIM, HALIGN_CENTER, 0.65f);

    ui_end_frame(ui);
    ui_set_visible(ui, 1);

    cine_memset(c, 0, (uint32_t)sizeof(*c));
    c->pair_hash = phash;
    c->status_hash = shash;
    c->pct = pct;
    c->fill_w = fill_w;
    c->valid = 1u;
    c->view = 1u;
    c->attached = att;
    c->busy = busy;
    c->pair_ok = pair_ok;
    c->auto_on = auto_on;
    c->cursor = cursor;
    c->mode = mode;
    c->mix_idx = mix_idx;
    c->has_bar = has_bar;
}
