/*
 * cine_ogtag.c — Open Gate 3:2 MP4 Track Header (tkhd) Display Aspect Tag Hook for Sony ILCE-7C FW 2.03
 *
 * Scans live /proc/self/maps for /libmpr.so (r-xp) and locates the unique 12-byte Thumb-2 prologue of
 * Sony's tkhd payload serializer (same function on A6400 / A7 III / A7C):
 *   2d e9 f0 4f  b7 b0  04 af  4f f0 00 08
 *   push.w {r4-r11,lr}; sub sp,#0xdc; add r7,sp,#0x10; mov.w r8,#0
 *
 * When app->venc_opengate != 0:
 *   - 3840x2160 (0x0f000000 x 0x08700000) -> 3840x2560 (0x0a000000, DAR 3:2)
 *   - 1280x720  (0x05000000 x 0x02d00000) -> 1280x853  (0x03555555, proxy DAR 3:2)
 * Audio tracks (w == 0, h == 0) and non-Open-Gate clips are untouched.
 *
 * Credits: AlphaPrism-dev/prism-research (mods/opengate_v3, MIT) & abetllacer/a7iii-mods-private (GPL-3.0).
 */
#include "cine_state.h"

#define OGT_NR_MPROTECT   125
#define OGT_NR_CACHEFLUSH 0xf0002

#define OGT_PROT_RX       5 /* PROT_READ | PROT_EXEC */
#define OGT_PROT_RWX      7 /* PROT_READ | PROT_WRITE | PROT_EXEC */

typedef uint32_t (*og_tkhd_fn_t)(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3,
                                 uint8_t *desc, uint32_t a5, uint32_t a6);

/* Intercepts libmpr.so tkhd payload serializer on recorder thread */
static uint32_t og_tkhd_c(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3,
                          uint8_t *desc, uint32_t a5, uint32_t a6) {
    struct cine_app *app = CINE_APP;
    if (!app || !app->og_tkhd_tramp) return 0;
    og_tkhd_fn_t orig = (og_tkhd_fn_t)(app->og_tkhd_tramp | 1u);

    uint32_t saved_h = 0;
    int patched = 0;
    if (app->magic == CINE_MAGIC && app->venc_opengate && desc) {
        volatile uint32_t *pw = (volatile uint32_t *)(desc + 0x5Cu);
        volatile uint32_t *ph = (volatile uint32_t *)(desc + 0x60u);
        uint32_t w = *pw;
        uint32_t h = *ph;
        if (w == 0x0f000000u && h == 0x08700000u) {
            /* Main 4K: 3840x2160 -> 3840x2560 (DAR 3:2) */
            saved_h = h;
            *ph = 0x0a000000u;
            patched = 1;
        } else if (w == 0x05000000u && h == 0x02d00000u) {
            /* Proxy HD: 1280x720 -> 1280x853.33 (DAR 3:2) */
            saved_h = h;
            *ph = 0x03555555u;
            patched = 1;
        }
    }

    uint32_t rc = orig(r0, r1, r2, r3, desc, a5, a6);

    if (patched && desc) {
        *(volatile uint32_t *)(desc + 0x60u) = saved_h;
    }
    return rc;
}

/* Change protection of the page(s) covering the 12 patched prologue bytes */
static long ogt_protect_site(uintptr_t site, long prot) {
    uintptr_t pg_lo = site & ~(uintptr_t)0xfffu;
    uintptr_t pg_hi = (site + 12u + 0xfffu) & ~(uintptr_t)0xfffu;
    return cine_sc3(OGT_NR_MPROTECT, (long)pg_lo, (long)(pg_hi - pg_lo), prot);
}

int cine_ogtag_install(struct cine_app *app) {
    if (app->og_tkhd_hooked) return 1;

    static const uint8_t kProl[12] = {
        0x2d, 0xe9, 0xf0, 0x4f, /* push.w {r4-r11, lr} */
        0xb7, 0xb0,             /* sub sp, #0xdc */
        0x04, 0xaf,             /* add r7, sp, #0x10 */
        0x4f, 0xf0, 0x00, 0x08  /* mov.w r8, #0 */
    };

    uintptr_t lo = 0, hi = 0;
    if (!cine_find_lib("/libmpr.so", &lo, &hi)) return 0;

    uintptr_t hit = 0;
    int count = 0;
    const uint8_t *p = (const uint8_t *)lo;
    uintptr_t len = hi - lo;
    if (len < 16u) return 0;

    for (uintptr_t i = 0; i + 12u <= len; i += 2u) {
        if (p[i] == 0x2du && p[i + 1u] == 0xe9u && p[i + 2u] == 0xf0u && p[i + 3u] == 0x4fu) {
            int ok = 1;
            for (int k = 4; k < 12; k++) {
                if (p[i + (uintptr_t)k] != kProl[k]) { ok = 0; break; }
            }
            if (ok) {
                hit = lo + i;
                count++;
                if (count > 1) return 0; /* Fail closed: must be unique! */
            }
        }
    }
    if (count != 1 || !hit) return 0;

    /* Allocate 1 RWX page for the 20-byte replay trampoline (4-byte aligned) */
    long tramp_va = cine_sc6(CINE_NR_MMAP2, 0, 4096, OGT_PROT_RWX, CINE_MAP_PRIV_ANON, -1, 0);
    if ((unsigned long)tramp_va >= 0xfffff000UL || tramp_va == 0) return 0;

    uint8_t *t = (uint8_t *)(uintptr_t)tramp_va;
    for (int k = 0; k < 12; k++) t[k] = kProl[k];
    /* At offset +12 (4-byte aligned): ldr.w pc, [pc, #0] = df f8 00 f0, followed by resume addr */
    t[12] = 0xdfu; t[13] = 0xf8u; t[14] = 0x00u; t[15] = 0xf0u;
    uint32_t resume = (uint32_t)(hit + 12u) | 1u;
    *(uint32_t *)(t + 16) = resume;
    (void)cine_sc3(OGT_NR_CACHEFLUSH, (long)tramp_va, (long)(tramp_va + 24), 0);

    /* Patch 12 bytes at hit in libmpr.so -> jump to og_tkhd_c (handles both 2-byte and 4-byte alignment) */
    if (ogt_protect_site(hit, OGT_PROT_RWX) != 0) {
        (void)cine_sc2(CINE_NR_MUNMAP, tramp_va, 4096);
        return 0;
    }

    /* og_tkhd_c needs the trampoline as soon as the first patched byte is live */
    app->og_tkhd_tramp = (uintptr_t)tramp_va;
    app->og_tkhd_site  = hit;

    uint8_t *dst = (uint8_t *)hit;
    uint32_t target = (uint32_t)(uintptr_t)&og_tkhd_c | 1u;
    if ((hit & 3u) == 0u) {
        /* 4-byte aligned: ldr.w pc, [pc, #0]; .word target; nop; nop */
        dst[0] = 0xdfu; dst[1] = 0xf8u; dst[2] = 0x00u; dst[3] = 0xf0u;
        *(uint32_t *)(dst + 4) = target;
        dst[8] = 0x00u; dst[9] = 0xbfu; dst[10] = 0x00u; dst[11] = 0xbfu;
    } else {
        /* 2-byte aligned: nop; ldr.w pc, [pc, #0]; .word target; nop
         * The ldr.w sits at hit+2 (4-byte aligned), so its literal is Align(hit+2+4, 4) = hit+6. */
        dst[0] = 0x00u; dst[1] = 0xbfu;
        dst[2] = 0xdfu; dst[3] = 0xf8u; dst[4] = 0x00u; dst[5] = 0xf0u;
        *(uint32_t *)(dst + 6) = target;
        dst[10] = 0x00u; dst[11] = 0xbfu;
    }
    (void)cine_sc3(OGT_NR_CACHEFLUSH, (long)hit, (long)(hit + 12u), 0);
    (void)ogt_protect_site(hit, OGT_PROT_RX);

    app->og_tkhd_hooked = 1;
    return 1;
}

/* Put Sony's prologue back. If libmpr.so cannot be made writable, the hook and its trampoline stay. */
void cine_ogtag_teardown(struct cine_app *app) {
    if (!app->og_tkhd_hooked || !app->og_tkhd_site || !app->og_tkhd_tramp) return;

    uintptr_t site = app->og_tkhd_site;
    if (ogt_protect_site(site, OGT_PROT_RWX) != 0) return;

    cine_memcpy((void *)site, (const void *)app->og_tkhd_tramp, 12u);
    (void)cine_sc3(OGT_NR_CACHEFLUSH, (long)site, (long)(site + 12u), 0);
    (void)ogt_protect_site(site, OGT_PROT_RX);

    uintptr_t tramp = app->og_tkhd_tramp;
    app->og_tkhd_hooked = 0;
    app->og_tkhd_site = 0u;
    app->og_tkhd_tramp = 0u;
    (void)cine_sc2(CINE_NR_MUNMAP, (long)tramp, 4096);
}
