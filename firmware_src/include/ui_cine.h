/*
 * CineA7C v3 — Shared Cine Rounded-Corner GPU UI Engine
 * Provides identical cinema-grade rounded dialogs, pills, sliders, and typography
 * for both CineMenu and CineLookPicker on Sony ILCE-7C (640x480 OSD).
 */
#ifndef UI_CINE_H
#define UI_CINE_H

#include <stdint.h>
#include "a7c_fw203.h"

#define UI_MAX_PANELS   72
#define UI_MAX_LABELS   36
#define UI_PANEL_BYTES  0x200u
#define UI_LABEL_BYTES  0x400u

/* Unified Cine Color Palette (R, G, B, A) — static const for zero GOT relocs */
static const unsigned char CINE_COL_BG_GLASS[4]    = { 16,  18,  22, 232 };
static const unsigned char CINE_COL_BG_DARK[4]     = { 10,  12,  15, 255 };
static const unsigned char CINE_COL_SOLID_BLK[4]   = {  6,   8,  10, 255 };
static const unsigned char CINE_COL_BG_CARD[4]     = { 28,  31,  38, 235 };
static const unsigned char CINE_COL_BORDER[4]      = { 58,  64,  76, 220 };
static const unsigned char CINE_COL_AMBER[4]       = { 245, 166, 35, 255 };
static const unsigned char CINE_COL_AMBER_DIM[4]   = { 115,  78, 18, 220 };
static const unsigned char CINE_COL_TEAL[4]        = { 52,  211, 153, 255 };
static const unsigned char CINE_COL_RED[4]         = { 239,  68,  68, 255 };
static const unsigned char CINE_COL_TEXT_WHITE[4]  = { 245, 247, 250, 255 };
static const unsigned char CINE_COL_TEXT_DIM[4]    = { 156, 163, 175, 255 };
static const unsigned char CINE_COL_TEXT_DARK[4]   = { 18,   20,  24, 255 };
static const unsigned char CINE_COL_GUIDE[4]       = { 255, 255, 255, 145 };
static const unsigned char CINE_COL_TRANSPARENT[4] = { 0,     0,   0,   0 };

struct ui_ctx {
    void    *system;
    void    *layer;
    uint32_t layer_id;
    int      attached;
    int      used_panels;
    int      used_labels;
    uint8_t  panels[UI_MAX_PANELS][UI_PANEL_BYTES];
    uint8_t  labels[UI_MAX_LABELS][UI_LABEL_BYTES];
    char     label_cache[UI_MAX_LABELS][56];
};

int  ui_init(struct ui_ctx *ui, void *ws_sys, const char *layer_name);
void ui_teardown(struct ui_ctx *ui);
void ui_set_visible(struct ui_ctx *ui, int visible);

/* Destroy layer id if the window system still has one (also used for non-ui_ctx layers) */
void destroy_layer_if_present(void *sys, uint32_t id);

/* Immediate-mode frame helpers (allocates from static pool, auto-hides unused) */
void ui_begin_frame(struct ui_ctx *ui);
void ui_end_frame(struct ui_ctx *ui);

void ui_rect(struct ui_ctx *ui, int x, int y, int w, int h,
             const unsigned char fill[4], const unsigned char border[4], int edge_px);

/* True rounded-corner dialog box (3px stepped radius with 1px crisp outline) */
void ui_rounded_box(struct ui_ctx *ui, int x, int y, int w, int h,
                    const unsigned char fill[4], const unsigned char border[4]);

/* Lightweight rounded pill (2px stepped radius, ideal for buttons, tabs, badges) */
void ui_rounded_pill(struct ui_ctx *ui, int x, int y, int w, int h,
                     const unsigned char fill[4]);

void ui_text(struct ui_ctx *ui, int x, int y, int w, int h,
             const char *txt, const unsigned char col[4],
             uint32_t halign, float scale);

/* Floating 536x380 dialog shared by the Cine Menu and Double Exposure Studio */
#define UI_DLG_X        52
#define UI_DLG_Y        50
#define UI_DLG_W        536
#define UI_DLG_H        380
#define UI_DLG_CLOSE_X  (UI_DLG_X + UI_DLG_W - 44)
#define UI_DLG_CLOSE_Y  (UI_DLG_Y + 12)
#define UI_DLG_CLOSE_W  30
#define UI_DLG_CLOSE_H  28

/* Dialog box, title bar and [X] button. Extra title-bar widgets are drawn by the caller. */
void ui_dialog_frame(struct ui_ctx *ui, const char *title, int title_w, float title_scale);

static inline int ui_in_rect(int px, int py, int x, int y, int w, int h) {
    return (px >= x && px < (x + w) && py >= y && py < (y + h));
}

#endif /* UI_CINE_H */
