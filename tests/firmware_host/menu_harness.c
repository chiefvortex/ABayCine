/* Host harness for src/cine_menu.c (built by test_slop_audit_fixes.py with ASAN/UBSAN).
 * Every other firmware function is a weak no-op from stubs_weak.c; the ones below record calls. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cine_state.h"

/* libObj.so entry used by the BIG 6 tiles */
void mock_FN_VM_OPEN_VIEW(int view_id, int tree_id) { (void)view_id; (void)tree_id; }

#include "cine_menu.c"

#define CHECK(c) do { if (!(c)) { fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #c); exit(1); } } while (0)

static int g_lp_off, g_auto_toggles, g_saw_422;

long mock_sc(long nr, const long *a, int n) { (void)nr; (void)a; (void)n; return -2; /* no /proc nodes */ }
int cine_ogtag_install(struct cine_app *app) { (void)app; return 0; }
void cine_lp_off(struct cine_app *app) { (void)app; g_lp_off++; }
void cine_dbl_toggle_auto(struct cine_app *app) { g_auto_toggles++; app->dbl_auto_stage = 0; }
void ui_text(struct ui_ctx *ui, int x, int y, int w, int h, const char *txt, const unsigned char col[4],
             uint32_t halign, float scale) {
    (void)ui; (void)x; (void)y; (void)w; (void)h; (void)col; (void)halign; (void)scale;
    if (txt && strstr(txt, "10b422")) g_saw_422 = 1;
}

static int hud_claims_422(struct cine_app *app, int mode, int fmt, int br, int fps) {
    app->venc_422 = mode;
    app->tel_mov_fmt = fmt;
    app->tel_mov_br = br;
    app->tel_mov_fps = fps;
    g_saw_422 = 0;
    cine_hud_render(app);
    return g_saw_422;
}

int main(void) {
    struct cine_app *app = calloc(1, sizeof(*app));
    const char *name = "";
    char val[32];

    /* The LookPicker row names the number of looks that are really loaded */
    app->lp_active_count = 56;
    get_item_label_val(app, CM_TAB_LOOK, 0, &name, val, sizeof(val));
    CHECK(strcmp(val, "56 LUT >") == 0);
    app->lp_active_count = 8;
    get_item_label_val(app, CM_TAB_LOOK, 0, &name, val, sizeof(val));
    CHECK(strcmp(val, "8 LUT >") == 0);

    /* Every frame guide has its labelled aspect ratio (x100) and stays on screen */
    static const int want[GUIDE_COUNT] = {
        0, 276, 239, 235, 200, 190, 185, 178, 166, 150, 143, 137, 133, 125, 100, 80, 56
    };
    for (int g = 1; g < GUIDE_COUNT; g++) {
        int x, y, w, h;
        guide_rect(g, &x, &y, &w, &h);
        CHECK(x >= 0 && y >= 36 && w > 0 && x + w <= 640 && h > 0 && y + h <= 444);
        CHECK(abs(w * 100 / h - want[g]) <= 1);
    }

    /* MINI HUD claims 4:2:2 only for formats the driver lifts (mode 1 = HD, mode 2 = 4K + HD) */
    app->rec_tally = 2;
    CHECK(!hud_claims_422(app, 1, 11, 14, 2)); /* 4K 100M in HD-only mode */
    CHECK(hud_claims_422(app, 2, 11, 14, 2));
    CHECK(!hud_claims_422(app, 2, 11, 11, 2)); /* 4K 60M */
    CHECK(hud_claims_422(app, 1, 10, 10, 2));  /* HD 50M */
    CHECK(hud_claims_422(app, 1, 10, 14, 4));  /* HD 100M 120p */
    CHECK(!hud_claims_422(app, 0, 10, 10, 2));

    /* SYS > Reset All Mods also drops the LUT, the matte and a running Auto 2-Shot */
    app->lp_sel = 3;
    app->matte_dim = 1;
    app->dbl_auto_stage = 2;
    cine_menu_activate_item(app, CM_TAB_SYSTEM, 3);
    CHECK(g_lp_off == 1 && g_auto_toggles == 1 && !app->matte_dim && !app->dbl_auto_stage);
    cine_menu_activate_item(app, CM_TAB_SYSTEM, 3);
    CHECK(g_lp_off == 2 && g_auto_toggles == 1); /* reset never turns Auto 2-Shot on */

    free(app);
    puts("OK");
    return 0;
}
