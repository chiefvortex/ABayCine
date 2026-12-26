/*
 * CineA7C v3 — Safe Context-Aware Event Router & Lifecycle Entry (mlv2 SMOD v2)
 * - Isolates Live View vs Sony Stock Menu vs Playback (never hijacks Playback Trash or Stock Menu)
 * - Routes keys & direct touch cleanly to CineMenu or CineLookPicker on the UI thread
 */
#include "cine_state.h"

static void inq_push(struct cine_app *app, uint32_t key) {
    uint32_t next = (app->inq.head + 1u) % INPUT_Q_CAP;
    if (next == app->inq.tail) return; /* full */
    app->inq.keys[app->inq.head] = key;
    app->inq.head = next;
}

static int inq_pop(struct cine_app *app, uint32_t *out_key) {
    if (app->inq.tail == app->inq.head) return 0;
    *out_key = app->inq.keys[app->inq.tail];
    app->inq.tail = (app->inq.tail + 1u) % INPUT_Q_CAP;
    return 1;
}

static void destroy_ticker_layer(void *sys, uint32_t id) {
    if (!sys || !id) return;
    if (((create_layer_fn)FN_WS_GET_LAYER)(sys, (const uint32_t *)&id)) {
        ((create_layer_fn)FN_WS_DESTROY_LAYER)(sys, (const uint32_t *)&id);
    }
}

/* =========================================================================
 * UI Thread 60fps Ticker (ALL GPU widget calls happen strictly here)
 * ========================================================================= */
static void cine_tick(void *self) {
    struct cine_app *app = CINE_APP;
    if (app->magic != CINE_MAGIC || !app->attached) return;
    if (self != (void *)app->ticker_buf || cine_tid() != app->ui_tid) return;

    uint32_t now = cine_now_ms();

    /* 1. Drain thread-safe key event queue */
    uint32_t key = 0u;
    while (inq_pop(app, &key)) {
        if (app->active_view == CINE_VIEW_MENU) {
            cine_menu_handle_key(app, key);
        } else if (app->active_view == CINE_VIEW_PICKER) {
            cine_lp_handle_key(app, key);
        } else if (app->active_view == CINE_VIEW_DOUBLE || app->active_view == CINE_VIEW_DBL_PREV) {
            cine_dbl_handle_key(app, key);
        } else if (app->active_view == CINE_VIEW_BIG6) {
            cine_big6_handle_key(app, key);
        }
    }

    /* Rate-limit polling to ~100Hz (10ms) */
    if ((now - app->last_tick_ms) < 10u) return;
    app->last_tick_ms = now;

    /* Sync real hardware Playback state (libObj + 0x13E90D0 == 0x100) */
    uint32_t pb_now = ((*(const volatile uint32_t *)PLAYBACK_STATE_ADDR) == 0x100u) ? 1u : 0u;
    if (pb_now != app->playback_active) {
        app->playback_active = pb_now;
        if (pb_now) {
            app->active_view = CINE_VIEW_NONE;
            app->hud_suppressed = 1u;
            cine_dbl_bmp_set_visible(app, 0);
        } else {
            app->hud_suppressed = 0u;
        }
        app->dirty = 1u;
    }

    int on_liveview = (!app->playback_active);

    /* 3. Direct Touchscreen & Edge-Swipe Gestures (independent of Menu Touch Full) */
    if (app->ws_sys) {
        short tx = 32767, ty = 32767;
        int st = 5;

        if (app->active_view == CINE_VIEW_NONE &&
            (!on_liveview || (!app->opt_swipe_picker && !app->opt_swipe_menu))) {
            app->last_touch_state = 5u;
            app->swipe_mode = 0u;
        } else if (app->active_view == CINE_VIEW_NONE) {
            st = ((mouse_state_fn)FN_WS_MOUSE_STATE)(app->ws_sys, 0u, 0u);
            if (st == 5 && (app->last_touch_state != 5u || app->swipe_mode != 0u)) {
                ((mouse_pos_fn)FN_WS_MOUSE_POS)(app->ws_sys, 0u, &tx, &ty);
            }
            if (on_liveview && st == 5) {
                if (app->last_touch_state != 5u) {
                    app->last_touch_state = 5u;
                    app->swipe_x0 = (int32_t)tx;
                    app->swipe_y0 = (int32_t)ty;
                    app->swipe_t0 = now;
                    if (app->opt_swipe_picker && tx >= 0 && tx <= 110 && ty >= 20 && ty <= 460) {
                        app->swipe_mode = 1u; /* Left edge -> LookPicker */
                    } else if (app->opt_swipe_menu && ty >= 0 && ty <= 72 && tx >= 50 && tx <= 590) {
                        app->swipe_mode = 2u; /* Top edge -> Cine Menu */
                    } else {
                        app->swipe_mode = 0u;
                    }
                } else if (app->swipe_mode != 0u && tx >= 0 && tx < 640 && ty >= 0 && ty < 480) {
                    int32_t dx = (int32_t)tx - app->swipe_x0;
                    int32_t dy = (int32_t)ty - app->swipe_y0;
                    if ((now - app->swipe_t0) > 650u) {
                        app->swipe_mode = 0u;
                    } else if (app->swipe_mode == 1u && dx >= 24 && dy > -85 && dy < 85) {
                        app->swipe_mode = 0u;
                        app->wait_touch_release = 1u;
                        app->touch_down = 0;
                        app->hud_suppressed = 0u;
                        cine_lp_open(app);
                    } else if (app->swipe_mode == 2u && dy >= 24 && dx > -95 && dx < 95) {
                        app->swipe_mode = 0u;
                        app->wait_touch_release = 1u;
                        app->touch_down = 0;
                        app->hud_suppressed = 0u;
                        app->active_view = CINE_VIEW_MENU;
                        app->cm_focus_col = 0;
                        app->dirty = 1u;
                    }
                }
            } else {
                app->last_touch_state = (uint32_t)st;
                app->swipe_mode = 0u;
            }
        } else {
            st = ((mouse_state_fn)FN_WS_MOUSE_STATE)(app->ws_sys, 0u, 0u);
            if (st == 5 && !app->wait_touch_release && !app->touch_down) {
                ((mouse_pos_fn)FN_WS_MOUSE_POS)(app->ws_sys, 0u, &tx, &ty);
            }
            /* Wait until finger lifts after swipe-open so lifting never closes the menu! */
            if (app->wait_touch_release) {
                if (st != 5) {
                    app->wait_touch_release = 0u;
                    app->touch_down = 0;
                }
                app->last_touch_state = (uint32_t)st;
            } else if (st == 5 && tx >= 0 && tx < 640 && ty >= 0 && ty < 480) {
                if (!app->touch_down) {
                    app->touch_down = 1;
                    app->touch_x = (int32_t)tx;
                    app->touch_y = (int32_t)ty;
                }
            } else if (st != 5 && app->touch_down) {
                app->touch_down = 0;
                if (app->active_view == CINE_VIEW_MENU) {
                    cine_menu_handle_touch(app, app->touch_x, app->touch_y, 1);
                } else if (app->active_view == CINE_VIEW_PICKER) {
                    cine_lp_handle_touch(app, app->touch_x, app->touch_y, 1);
                } else if (app->active_view == CINE_VIEW_DOUBLE || app->active_view == CINE_VIEW_DBL_PREV) {
                    cine_dbl_handle_touch(app, app->touch_x, app->touch_y, 1);
                } else if (app->active_view == CINE_VIEW_BIG6) {
                    cine_big6_handle_touch(app, app->touch_x, app->touch_y, 1);
                }
            }
            app->last_touch_state = (uint32_t)st;
        }
    }

    /* 3b. Auto-return to BIG 6 HOME after user confirms/cancels Sony ISO/WB/Shutter view */
    if (app->big6_reopen_at_ms && now >= app->big6_reopen_at_ms) {
        app->big6_reopen_at_ms = 0u;
        if (!app->playback_active && app->active_view == CINE_VIEW_NONE) {
            app->hud_suppressed = 0u;
            app->active_view = CINE_VIEW_BIG6;
            app->tel_last_ms = 0u;
            app->tel_slow_last_ms = 0u;
            app->dirty = 1u;
        }
    }

    /* 3c. Non-blocking incremental Double Exposure worker & Auto 2-Shot watcher */
    if (app->dbl_busy || app->dbl_auto_stage > 0 || app->dbl_saved_until_ms) {
        cine_dbl_tick(app);
    }

    /* 3c. Live Big 6 Telemetry & REC Auto AWB/AE Lock (~250ms throttle) */
    if (app->rec_tally != 0 || app->rec_lock_mode != 0 || app->active_view == CINE_VIEW_BIG6) {
        cine_tel_tick(app);
    }

    /* 3d. Hardware LCD False Color watcher (re-applies if Sony resets panel after EVF) */
    if (app->fc_mode > 0) {
        cine_fc_tick(app);
    }

    /* 4. Redraw only when dirty */
    if (app->dirty) {
        app->dirty = 0u;
        if (app->active_view == CINE_VIEW_MENU) {
            cine_dbl_bmp_set_visible(app, 0);
            cine_menu_render(app);
        } else if (app->active_view == CINE_VIEW_PICKER) {
            cine_dbl_bmp_set_visible(app, 0);
            cine_lp_render(app);
        } else if (app->active_view == CINE_VIEW_DOUBLE || app->active_view == CINE_VIEW_DBL_PREV) {
            cine_dbl_render(app);
        } else if (app->active_view == CINE_VIEW_BIG6) {
            cine_dbl_bmp_set_visible(app, 0);
            cine_big6_render(app);
        } else {
            if (app->hud_suppressed || app->playback_active || app->dbl_auto_stage != 2) {
                cine_dbl_bmp_set_visible(app, 0);
            }
            cine_hud_render(app);
        }
    }
}

/* =========================================================================
 * EventManager::push Hook (libObj.so + 0x008a1894)
 * Runs on input thread -> NEVER calls GPU functions directly!
 * ========================================================================= */
uint32_t cine_event_push_hook(void *mgr, void *ev, int notify) {
    struct cine_app *app = CINE_APP;
    if (app->magic != CINE_MAGIC || !ev) {
        return cine_orig_event_push(mgr, ev, notify);
    }

    uint32_t id = *(const volatile uint32_t *)((const uint8_t *)ev + 4u);
    if ((id >> 16) != 0x1501u) {
        return cine_orig_event_push(mgr, ev, notify);
    }

    /* When Cine Menu or LookPicker is open, swallow navigation & Trash toggle cleanly */
    if (app->active_view != CINE_VIEW_NONE) {
        if (id == KEY_TRASH_PRESS && app->opt_hold_trash) {
            app->active_view = CINE_VIEW_NONE;
            app->dirty = 1u;
            return 0u;
        }
        /* In BIG 6 when Iris tile (cm_item == 3) is selected, pass Control Wheel straight to Sony for live F-stop! */
        if (app->active_view == CINE_VIEW_BIG6 && app->cm_item == 3 &&
            (id == KEY_WHEEL_CW || id == KEY_WHEEL_CCW)) {
            app->tel_slow_last_ms = 0u;
            return cine_orig_event_push(mgr, ev, notify);
        }
        if (id == KEY_UP_PRESS || id == KEY_DOWN_PRESS ||
            id == KEY_LEFT_PRESS || id == KEY_RIGHT_PRESS ||
            id == KEY_WHEEL_CW || id == KEY_WHEEL_CCW ||
            id == KEY_ENTER_PRESS || id == KEY_MENU_PRESS) {
            inq_push(app, id);
            return 0u;
        }
        if (id == KEY_UP_REL || id == KEY_DOWN_REL ||
            id == KEY_LEFT_REL || id == KEY_RIGHT_REL ||
            id == KEY_ENTER_REL || id == KEY_MENU_REL ||
            id == KEY_TRASH_REL) {
            return 0u;
        }
        /* Half-press shutter or Playback immediately exits floating overlay! */
        if (id == KEY_SHUTTER_HALF) {
            app->active_view = CINE_VIEW_NONE;
            app->playback_active = 0u;
            app->dirty = 1u;
        } else if (id == KEY_PLAY_PRESS) {
            app->active_view = CINE_VIEW_NONE;
            app->playback_active = 1u;
            app->hud_suppressed = 1u;
            app->dirty = 1u;
        }
        return cine_orig_event_push(mgr, ev, notify);
    }

    /* Record last physical press key ID (0x15010xx2) for 4 SYS key inspector */
    if ((id & 0xffff000fu) == 0x15010002u) {
        app->last_key_id = id;
    }

#define pb_live (((id == KEY_PLAY_PRESS || id == KEY_MENU_PRESS || \
                   id == KEY_TRASH_PRESS || id == KEY_TRASH_REL)) && \
                 (*(const volatile uint32_t *)PLAYBACK_STATE_ADDR) == 0x100u)

    /* Overlay closed: if user was in Sony ISO/WB/Shutter launched from BIG 6, return to BIG 6 on OK/MENU */
    if (app->big6_return_pending) {
        if (id == KEY_ENTER_PRESS || id == KEY_MENU_PRESS) {
            uint32_t now_k = cine_now_ms();
            if ((now_k - app->big6_open_ms) >= 220u) {
                app->big6_return_pending = 0u;
                app->big6_reopen_at_ms = now_k + 180u;
            }
            return cine_orig_event_push(mgr, ev, notify);
        } else if (id == KEY_SHUTTER_HALF || id == KEY_PLAY_PRESS) {
            app->big6_return_pending = 0u;
            app->big6_reopen_at_ms = 0u;
        }
    }

    /* Overlay closed: immediately hide HUD when entering Sony Menu / Playback / Settings */
    if (id == KEY_PLAY_PRESS) {
        app->playback_active = pb_live ? 0u : 1u;
        app->hud_suppressed = app->playback_active ? 1u : 0u;
        app->dirty = 1u;
    } else if (id == KEY_MENU_PRESS) {
        app->playback_active = pb_live ? 1u : 0u;
        /* Always drop HUD when pressing MENU so Sony Stock Menu is NEVER covered! */
        app->hud_suppressed = 1u;
        app->dirty = 1u;
    } else if (id == KEY_SHUTTER_HALF) {
        app->playback_active = 0u;
        app->hud_suppressed = 0u;
        app->dirty = 1u;
    } else if (!pb_live && !app->playback_active && app->opt_hold_trash) {
        if (id == KEY_TRASH_PRESS) {
            /* Instant short-press Trash/C -> open Cine Menu (works in Photo & Movie modes!) */
            app->hud_suppressed = 0u;
            app->active_view = CINE_VIEW_MENU;
            app->cm_focus_col = 0;
            app->dirty = 1u;
            return 0u;
        } else if (id == KEY_TRASH_REL) {
            return 0u;
        }
    }

    return cine_orig_event_push(mgr, ev, notify);
}

/* =========================================================================
 * Ticker Setup & SMOD v2 Lifecycle Entry
 * ========================================================================= */
static int setup_runtime(struct cine_app *app) {
    if (app->attached) return 0;

    void *sys = ((ws_inst_fn)FN_WS_GET_INSTANCE)();
    if ((uintptr_t)sys < 0x10000u) return -1;
    void *keys = ((ws_inst_fn)FN_INFRA_GET_INST)();
    if ((uintptr_t)keys < 0x10000u) return -2;

    app->ws_sys = sys;
    app->infra_keys = keys;
    app->ui_tid = cine_tid();

    int urc = ui_init(&app->ui, sys, "CINE_A7C_V3_UI");
    if (urc != 0) return urc;

    cine_memset(app->ticker_buf, 0, UI_PANEL_BYTES);
    ((ctor_fn)FN_WIDGET_CTOR)(app->ticker_buf);
    uintptr_t *orig_vt = *(uintptr_t *const *)app->ticker_buf;
    if (!orig_vt || orig_vt[32] != (uintptr_t)FN_WGT_ON_ANIMATE) return -5;
    app->orig_ticker_vptr = (uintptr_t)orig_vt;
    cine_memcpy(app->ticker_vtable, orig_vt - 2, sizeof(app->ticker_vtable));
    app->ticker_vtable[34] = (uintptr_t)cine_tick;
    *(uintptr_t **)app->ticker_buf = (uintptr_t *)app->ticker_vtable + 2;

    app->ticker_layer_id = ((id_fn)FN_ID_GEN)("CINE_A7C_V3_TICK");
    destroy_ticker_layer(sys, app->ticker_layer_id);
    app->ticker_layer = ((create_layer_fn)FN_WS_CREATE_LAYER)(sys, &app->ticker_layer_id);
    if (!app->ticker_layer) return -6;
    ((bool_fn)FN_LAYER_SET_CLEAR)(app->ticker_layer, 0);
    ((layer_id_fn)FN_WIDGET_SET_LAYER)(app->ticker_buf, &app->ticker_layer_id);
    ((bool_fn)FN_LAYER_SET_ACTIVE)(app->ticker_layer, 1);

    app->attached = 1;
    ((bool_fn)FN_WGT_SET_ANIMATE)(app->ticker_buf, 1);
    return 0;
}

static void teardown_runtime(struct cine_app *app) {
    if (!app->attached) return;
    if (app->ticker_layer) ((bool_fn)FN_LAYER_SET_ACTIVE)(app->ticker_layer, 0);
    ((bool_fn)FN_WGT_SET_ANIMATE)(app->ticker_buf, 0);
    ui_teardown(&app->ui);
    if (app->orig_ticker_vptr) *(uintptr_t **)app->ticker_buf = (uintptr_t *)app->orig_ticker_vptr;
    ((unary_fn)FN_WIDGET_DTOR)(app->ticker_buf);
    destroy_ticker_layer(app->ws_sys, app->ticker_layer_id);
    app->attached = 0;
    app->ticker_layer = 0;
}

int cine_life(int on) {
    struct cine_app *app = CINE_APP;
    if (!on) {
        if (app->magic == CINE_MAGIC) {
            app->active_view = CINE_VIEW_NONE;
            cine_tel_release_locks(app);
            cine_dbl_teardown(app);
            teardown_runtime(app);
            (void)cine_lp_apply_slot(app, 0);
            app->status_magic = 0u;
            app->magic = 0u;
        }
        return 0;
    }

    if (app->magic == CINE_MAGIC && app->attached) {
        /* Re-entering from Mods tab: open Cine Menu cleanly */
        app->hud_suppressed = 0u;
        app->playback_active = 0u;
        app->active_view = CINE_VIEW_MENU;
        app->cm_focus_col = 0;
        app->dirty = 1u;
        return 0;
    }

    cine_memset(app, 0, sizeof(*app));
    cine_menu_init(app);
    cine_lp_init(app);
    cine_dbl_init(app);
    cine_tel_init(app);

    int rc = setup_runtime(app);
    if (rc != 0) return rc;

    app->magic = CINE_MAGIC;
    app->active_view = CINE_VIEW_NONE; /* Never hijack Sony Menu on boot! */
    app->dirty = 1u;
    return 0;
}
