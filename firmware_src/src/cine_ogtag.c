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

#define OGT_NR_READ       3
#define OGT_NR_OPEN       5
#define OGT_NR_CLOSE      6
#define OGT_NR_MPROTECT   125
#define OGT_NR_MMAP2      192
#define OGT_NR_CACHEFLUSH 0xf0002

#define OGT_PROT_RX       5 /* PROT_READ | PROT_EXEC */
#define OGT_PROT_RWX      7 /* PROT_READ | PROT_WRITE | PROT_EXEC */
#define OGT_MAP_PRIV_ANON 0x22 /* MAP_PRIVATE | MAP_ANONYMOUS */

typedef uint32_t (*og_tkhd_fn_t)(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3,
                                 uint8_t *desc, uint32_t a5, uint32_t a6);

static inline long ogt_sc6(long n, long a, long b, long c, long d, long e, long f) {
    register long r0 __asm__("r0") = a;
    register long r1 __asm__("r1") = b;
    register long r2 __asm__("r2") = c;
    register long r3 __asm__("r3") = d;
    register long r4 __asm__("r4") = e;
    register long r5 __asm__("r5") = f;
    register long r7 __asm__("r7") = n;
    __asm__ volatile("svc #0"
                     : "+r"(r0)
                     : "r"(r1), "r"(r2), "r"(r3), "r"(r4), "r"(r5), "r"(r7)
                     : "memory");
    return r0;
}

static uint32_t ogt_parse_hex(const char *s, int len) {
    uint32_t v = 0;
    for (int i = 0; i < len; i++) {
        char c = s[i];
        uint32_t d;
        if (c >= '0' && c <= '9') d = (uint32_t)(c - '0');
        else if (c >= 'a' && c <= 'f') d = (uint32_t)(c - 'a' + 10);
        else if (c >= 'A' && c <= 'F') d = (uint32_t)(c - 'A' + 10);
        else return 0;
        v = (v << 4) | d;
    }
    return v;
}

static int ogt_match_libmpr_line(const char *line, int ll, uintptr_t *out_lo, uintptr_t *out_hi) {
    static const char kName[10] = { '/', 'l', 'i', 'b', 'm', 'p', 'r', '.', 's', 'o' };
    if (ll > 0 && line[ll - 1] == '\r') ll--;
    if (ll < 32 || line[ll - 1] != 'o' || line[ll - 4] != 'r') return 0;
    for (int k = 0; k < 10; k++) {
        if (line[ll - 10 + k] != kName[k]) return 0;
    }
    if (line[8] != '-' || line[17] != ' ' || line[18] != 'r' || line[20] != 'x') return 0;
    *out_lo = (uintptr_t)ogt_parse_hex(line, 8);
    *out_hi = (uintptr_t)ogt_parse_hex(line + 9, 8);
    return (*out_lo != 0u && *out_hi > *out_lo) ? 1 : 0;
}

static int ogt_find_libmpr(uintptr_t *out_lo, uintptr_t *out_hi) {
    int fd = (int)cine_sc3(OGT_NR_OPEN, (long)"/proc/self/maps", 0 /* O_RDONLY */, 0);
    if (fd < 0) return 0;

    char buf[256 + 4096] __attribute__((aligned(4)));
    int carry = 0, found = 0, retries = 0;
    for (;;) {
        long r = cine_sc3(OGT_NR_READ, fd, (long)(buf + carry), 4096);
        if (r == -4 || r == -11) {
            if (++retries <= 32) continue;
            break;
        }
        if (r <= 0) {
            if (r == 0 && carry > 0) {
                found = ogt_match_libmpr_line(buf, carry, out_lo, out_hi);
            }
            break;
        }
        retries = 0;
        int total = carry + (int)r;
        int start = 0;
        int i = carry;
        while (i < total) {
            if ((i & 3) == 0) {
                while (i + 4 <= total) {
                    uint32_t w = *(const uint32_t *)(const void *)(buf + i);
                    uint32_t x = w ^ 0x0a0a0a0au;
                    if (((x - 0x01010101u) & ~x & 0x80808080u) != 0u) break;
                    i += 4;
                }
                if (i >= total) break;
            }
            if (buf[i] != '\n') { i++; continue; }
            if (ogt_match_libmpr_line(buf + start, i - start, out_lo, out_hi)) {
                found = 1;
                break;
            }
            start = ++i;
        }
        if (found) break;
        int rem = total - start;
        if (rem <= 0) {
            carry = 0;
        } else if (rem <= 256) {
            if (start > 0) cine_memcpy(buf, buf + start, (uint32_t)rem);
            carry = rem;
        } else {
            if (start > 0) cine_memcpy(buf, buf + start, 64u);
            cine_memcpy(buf + 64, buf + total - 192, 192u);
            carry = 256;
        }
    }
    (void)cine_sc3(OGT_NR_CLOSE, fd, 0, 0);
    return found;
}

/* Intercepts libmpr.so tkhd payload serializer on recorder thread */
static uint32_t og_tkhd_c(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3,
                          uint8_t *desc, uint32_t a5, uint32_t a6) {
    struct cine_app *app = CINE_APP;
    og_tkhd_fn_t orig = (og_tkhd_fn_t)(app->og_tkhd_tramp | 1u);
    if (!orig) return 0;

    uint32_t saved_h = 0;
    int patched = 0;
    if (app->venc_opengate && desc) {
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

int cine_ogtag_install(struct cine_app *app) {
    if (app->og_tkhd_hooked) return 1;
    uint32_t now = cine_now_ms();
    if (app->og_retry_ms != 0u && (int32_t)(now - app->og_retry_ms) < 0) return 0;
    app->og_retry_ms = (now + 2000u) ? (now + 2000u) : 1u;

    static const uint8_t kProl[12] = {
        0x2d, 0xe9, 0xf0, 0x4f, /* push.w {r4-r11, lr} */
        0xb7, 0xb0,             /* sub sp, #0xdc */
        0x04, 0xaf,             /* add r7, sp, #0x10 */
        0x4f, 0xf0, 0x00, 0x08  /* mov.w r8, #0 */
    };

    uintptr_t lo = 0, hi = 0;
    if (!ogt_find_libmpr(&lo, &hi)) return 0;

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
    long tramp_va = ogt_sc6(OGT_NR_MMAP2, 0, 4096, OGT_PROT_RWX, OGT_MAP_PRIV_ANON, -1, 0);
    if ((unsigned long)tramp_va >= 0xfffff000UL || tramp_va == 0) return 0;

    uint8_t *t = (uint8_t *)(uintptr_t)tramp_va;
    for (int k = 0; k < 12; k++) t[k] = kProl[k];
    /* At offset +12 (4-byte aligned): ldr.w pc, [pc, #0] = df f8 00 f0, followed by resume addr */
    t[12] = 0xdfu; t[13] = 0xf8u; t[14] = 0x00u; t[15] = 0xf0u;
    uint32_t resume = (uint32_t)(hit + 12u) | 1u;
    *(uint32_t *)(t + 16) = resume;
    (void)cine_sc3(OGT_NR_CACHEFLUSH, (long)tramp_va, (long)(tramp_va + 24), 0);

    app->og_tkhd_tramp = (uintptr_t)tramp_va;
    app->og_tkhd_site  = hit;

    /* Patch 12 bytes at hit in libmpr.so -> jump to og_tkhd_c (handles both 2-byte and 4-byte alignment) */
    uintptr_t pg_lo = hit & ~0xfffu;
    uintptr_t pg_hi = (hit + 12u + 0xfffu) & ~0xfffu;
    if (cine_sc3(OGT_NR_MPROTECT, (long)pg_lo, (long)(pg_hi - pg_lo), OGT_PROT_RWX) != 0) {
        return 0;
    }

    uint8_t *dst = (uint8_t *)hit;
    uint32_t target = (uint32_t)(uintptr_t)&og_tkhd_c | 1u;
    if ((hit & 3u) == 0u) {
        /* 4-byte aligned: ldr.w pc, [pc, #0]; .word target; nop; nop */
        dst[0] = 0xdfu; dst[1] = 0xf8u; dst[2] = 0x00u; dst[3] = 0xf0u;
        *(uint32_t *)(dst + 4) = target;
        dst[8] = 0x00u; dst[9] = 0xbfu; dst[10] = 0x00u; dst[11] = 0xbfu;
    } else {
        /* 2-byte aligned: nop; ldr.w pc, [pc, #0]; nop; .word target (Align(hit+2+4,4) = hit+8!) */
        dst[0] = 0x00u; dst[1] = 0xbfu;
        dst[2] = 0xdfu; dst[3] = 0xf8u; dst[4] = 0x00u; dst[5] = 0xf0u;
        dst[6] = 0x00u; dst[7] = 0xbfu;
        *(uint32_t *)(dst + 8) = target;
    }
    (void)cine_sc3(OGT_NR_CACHEFLUSH, (long)hit, (long)(hit + 12u), 0);
    (void)cine_sc3(OGT_NR_MPROTECT, (long)pg_lo, (long)(pg_hi - pg_lo), OGT_PROT_RX);

    app->og_tkhd_hooked = 1;
    return 1;
}
