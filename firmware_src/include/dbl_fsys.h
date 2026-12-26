/*
 * ABayCine — Safe Sony ILCE-7C FW 2.03 libInfraFsys.so Read/Write Helper
 * Used by In-Camera Double Exposure (reads A:/DCIM/..., writes A:/DOUBLE/DBL_XXXX.JPG)
 * Freestanding ARMv7 Thumb-2, zero libc, strict FNV4096 + file-size verification.
 */
#ifndef DBL_FSYS_H
#define DBL_FSYS_H

#include <stdint.h>
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-function"
#include "zvc_sd.h"
#pragma GCC diagnostic pop

/* Verified Sony ILCE-7C FW 2.03 /usr/lib/libInfraFsys.so write/mkdir offsets */
#define DBL_FSYS_OFF_WRITE   0x000192a4u
#define DBL_FSYS_OFF_REMOVE  0x0001a1dcu
#define DBL_FSYS_OFF_MKDIR   0x0001a8e0u

typedef int (*dbl_fsys_write_fn)(int handle, const void *buf, int32_t len);
typedef int (*dbl_fsys_mkdir_fn)(const char *path);

struct dbl_fsys {
    struct zvc_fsys_api base;
    dbl_fsys_write_fn   write;
    dbl_fsys_mkdir_fn   mkdir;
    uint32_t            lib_base;
    int                 ready;
};

static int dbl_fsys_init(struct dbl_fsys *fs) {
    if (fs->ready) return 0;
    if (zsd_fsys_resolve(&fs->base) != 0) return -1;
    /* Derive libInfraFsys.so base directly from verified open pointer */
    uint32_t open_addr = ((uint32_t)(uintptr_t)fs->base.open) & ~1u;
    uint32_t lib_base = open_addr - ZSD_FSYS_OFF_OPEN;
    fs->lib_base = lib_base;
    fs->write = (dbl_fsys_write_fn)(uintptr_t)((lib_base + DBL_FSYS_OFF_WRITE) | 1u);
    fs->mkdir = (dbl_fsys_mkdir_fn)(uintptr_t)((lib_base + DBL_FSYS_OFF_MKDIR) | 1u);
    fs->ready = 1;
    return 0;
}

static int dbl_str_len(const char *s) {
    int n = 0;
    while (s[n]) n++;
    return n;
}

static int dbl_str_cmp_ci(const char *a, const char *b) {
    while (*a && *a == *b) { a++; b++; }
    while (*a && *b) {
        int ca = (*a >= 'a' && *a <= 'z') ? (*a - 32) : *a;
        int cb = (*b >= 'a' && *b <= 'z') ? (*b - 32) : *b;
        if (ca != cb) return ca - cb;
        a++; b++;
    }
    return (unsigned char)*a - (unsigned char)*b;
}

static int dbl_ends_jpg(const char *s) {
    if (!s[0] || !s[1] || !s[2] || !s[3] || !s[4]) return 0;
    if (s[5] && s[6] && s[7] && s[8] == '.') {
        uint32_t c1 = (uint8_t)s[9];
        if (!c1) return 0;
        uint32_t c2 = (uint8_t)s[10];
        if (!c2) return 0;
        uint32_t c3 = (uint8_t)s[11];
        if (!c3) return 0;
        if (!s[12]) {
            return ((((c1 | 0x20u) ^ 'j') | ((c2 | 0x20u) ^ 'p') |
                     ((c3 | 0x20u) ^ 'g')) == 0u);
        }
    }
    int n = 5 + dbl_str_len(s + 5);
    return (s[n - 4] == '.' &&
            ((((uint32_t)(uint8_t)s[n - 3] | 0x20u) ^ 'j') |
             (((uint32_t)(uint8_t)s[n - 2] | 0x20u) ^ 'p') |
             (((uint32_t)(uint8_t)s[n - 1] | 0x20u) ^ 'g')) == 0u);
}

static void dbl_str_copy(char *dst, int cap, const char *src) {
    int i = 0;
    while (src[i] && i < cap - 1) { dst[i] = src[i]; i++; }
    dst[i] = '\0';
}

static int dbl_str_cat(char *dst, int pos, int cap, const char *src) {
    while (*src && pos < cap - 1) dst[pos++] = *src++;
    dst[pos] = '\0';
    return pos;
}

/* Open output file for create+write+truncate (Sony InfraFsys flags 14, fallback 6) */
static int dbl_fsys_open_write(struct dbl_fsys *fs, const char *path, uint32_t *out_h) {
    int rc = fs->base.open(path, out_h, 14);
    if (rc != 0) rc = fs->base.open(path, out_h, 6);
    return rc;
}

static const char *dbl_dta_name(const uint8_t *dta) {
    uint32_t disp_addr = zsd_le32(dta + 0x00u);
    const char *s83 = (const char *)(dta + 0x4a2u);
    uint32_t dta_base = (uint32_t)(uintptr_t)dta;
    if (disp_addr >= dta_base && disp_addr < dta_base + ZSD_FSYS_DTA_BYTES) {
        const char *cand = (const char *)(uintptr_t)disp_addr;
        if (cand[0]) return cand;
    }
    return s83;
}

/* Find the 2 newest .JPG files in <A|B>:/DCIM/<newest_folder>/ */
static int dbl_find_latest_two_jpgs(struct dbl_fsys *fs,
                                    char *path_a, char *name_a,
                                    char *path_b, char *name_b,
                                    uint32_t *out_diag) {
    if (out_diag) *out_diag = 0u;
    if (dbl_fsys_init(fs) != 0) return -1;
    uint32_t mask = fs->base.get_mounts();
    if ((mask & 0x03u) == 0u) return -2; /* No SD drive mounted */

    uint8_t *dta = (uint8_t *)zsd_mmap_anon(4096u);
    if (!dta) return -1;

    uint32_t diag_rc = 0u;
    for (int di = 0; di < 2; di++) {
        if (!(mask & (1u << di))) continue;
        char drv = (char)('A' + di);
        char best_dir[32];
        best_dir[0] = '\0';

        /* 1. Find newest subfolder inside <drv>:/DCIM (e.g. 100MSDCF, 101MSDCF) */
        char dcim_pat[24];
        dcim_pat[0] = drv; dcim_pat[1] = ':'; dcim_pat[2] = '/';
        int dp = dbl_str_cat(dcim_pat, 3, sizeof(dcim_pat), "DCIM/*");
        for (int i = 0; i < (int)ZSD_FSYS_DTA_BYTES; i++) dta[i] = 0;
        int rc = fs->base.find_first(dcim_pat, 0x80u, dta);
        if (rc != 0) {
            dcim_pat[dp] = '.'; dcim_pat[dp + 1] = '*'; dcim_pat[dp + 2] = '\0';
            rc = fs->base.find_first(dcim_pat, 0x80u, dta);
        }
        int iters = 0;
        while (rc == 0 && iters < 256) {
            iters++;
            const char *fn = dbl_dta_name(dta);
            uint8_t attr = dta[0x26u];
            if ((attr & 0x10u) && fn[0] && fn[0] != '.' && fn[0] != '_') {
                if (!best_dir[0] || dbl_str_cmp_ci(fn, best_dir) > 0) {
                    dbl_str_copy(best_dir, sizeof(best_dir), fn);
                }
            }
            rc = fs->base.find_next(dta);
        }
        if (!best_dir[0]) {
            dbl_str_copy(best_dir, sizeof(best_dir), "100MSDCF");
        }

        /* 2. Scan that folder for the 2 newest .JPG files */
        char pat[80];
        pat[0] = drv; pat[1] = ':'; pat[2] = '/';
        int p = dbl_str_cat(pat, 3, sizeof(pat), "DCIM/");
        p = dbl_str_cat(pat, p, sizeof(pat), best_dir);
        int p_star = dbl_str_cat(pat, p, sizeof(pat), "/*");

        char top1[32], top2[32];
        top1[0] = '\0';
        top2[0] = '\0';

        for (int i = 0; i < (int)ZSD_FSYS_DTA_BYTES; i++) dta[i] = 0;
        rc = fs->base.find_first(pat, 0x80u, dta);
        if (rc != 0) {
            pat[p_star] = '.'; pat[p_star + 1] = '*'; pat[p_star + 2] = '\0';
            rc = fs->base.find_first(pat, 0x80u, dta);
        }
        diag_rc = ((mask & 0xFu) << 24) | (((uint32_t)di & 0xFu) << 20) | ((uint32_t)rc & 0xFFFFu);
        iters = 0;
        while (rc == 0 && iters < 8192) {
            iters++;
            const char *fn = dbl_dta_name(dta);
            uint8_t attr = dta[0x26u];
            if (!(attr & 0x1Eu) && fn[0] && fn[0] != '.' && fn[0] != '_' && dbl_ends_jpg(fn)) {
                if (!top1[0] || dbl_str_cmp_ci(fn, top1) > 0) {
                    dbl_str_copy(top2, sizeof(top2), top1);
                    dbl_str_copy(top1, sizeof(top1), fn);
                } else if (!top2[0] || dbl_str_cmp_ci(fn, top2) > 0) {
                    dbl_str_copy(top2, sizeof(top2), fn);
                }
            }
            rc = fs->base.find_next(dta);
        }
        if (top1[0] && top2[0]) {
            zsd_munmap_anon(dta, 4096u);
            dbl_str_copy(name_a, 32, top2);
            dbl_str_copy(name_b, 32, top1);

            path_a[0] = drv; path_a[1] = ':'; path_a[2] = '/';
            p = dbl_str_cat(path_a, 3, 96, "DCIM/");
            p = dbl_str_cat(path_a, p, 96, best_dir);
            p = dbl_str_cat(path_a, p, 96, "/");
            (void)dbl_str_cat(path_a, p, 96, top2);

            path_b[0] = drv; path_b[1] = ':'; path_b[2] = '/';
            p = dbl_str_cat(path_b, 3, 96, "DCIM/");
            p = dbl_str_cat(path_b, p, 96, best_dir);
            p = dbl_str_cat(path_b, p, 96, "/");
            (void)dbl_str_cat(path_b, p, 96, top1);
            return 0;
        }
    }
    zsd_munmap_anon(dta, 4096u);
    if (out_diag) *out_diag = diag_rc;
    return -4; /* Need at least 2 JPEGs */
}

/* Create <drv>:/DOUBLE and choose next available <drv>:/DOUBLE/DBL_XXXX.JPG */
static int dbl_next_output_path(struct dbl_fsys *fs, char drv, char *out_path, char *out_short) {
    if (dbl_fsys_init(fs) != 0) return -1;
    if (drv != 'A' && drv != 'B') drv = 'A';

    char dir_path[16];
    dir_path[0] = drv; dir_path[1] = ':'; dir_path[2] = '/';
    (void)dbl_str_cat(dir_path, 3, sizeof(dir_path), "DOUBLE");
    (void)fs->mkdir(dir_path);

    char scan_pat[20];
    scan_pat[0] = drv; scan_pat[1] = ':'; scan_pat[2] = '/';
    (void)dbl_str_cat(scan_pat, 3, sizeof(scan_pat), "DOUBLE/*");

    uint32_t max_num = 0u;
    uint8_t dta[ZSD_FSYS_DTA_BYTES] __attribute__((aligned(4)));
    uint32_t *dw = (uint32_t *)(void *)dta;
    for (uint32_t n = ZSD_FSYS_DTA_BYTES / 16u; n != 0u; n--) {
        dw[0] = 0u; dw[1] = 0u; dw[2] = 0u; dw[3] = 0u;
        dw += 4;
        __asm__ volatile("" : "+r"(dw));
    }
    dw[0] = 0u; dw[1] = 0u;
    int rc = fs->base.find_first(scan_pat, 0x80u, dta);
    int iters = 0;
    while (rc == 0 && iters < 2048) {
        iters++;
        const char *fn = dbl_dta_name(dta);
        if (((uint8_t)fn[0] | 0x20u) == 'd' &&
            ((uint8_t)fn[1] | 0x20u) == 'b' &&
            ((uint8_t)fn[2] | 0x20u) == 'l' &&
            fn[3] == '_') {
            uint32_t v = 0u;
            for (int k = 4; k < 8 && fn[k] >= '0' && fn[k] <= '9'; k++) {
                v = v * 10u + (uint32_t)(fn[k] - '0');
            }
            if (v > max_num) max_num = v;
        }
        rc = fs->base.find_next(dta);
    }

    uint32_t next = (max_num < 9999u) ? (max_num + 1u) : 1u;
    uint32_t q1 = (uint32_t)(((uint64_t)next * 0xCCCCCCCDULL) >> 35);
    uint32_t q2 = (uint32_t)(((uint64_t)q1 * 0xCCCCCCCDULL) >> 35);
    uint32_t q3 = (uint32_t)(((uint64_t)q2 * 0xCCCCCCCDULL) >> 35);
    out_short[0] = 'D'; out_short[1] = 'B'; out_short[2] = 'L'; out_short[3] = '_';
    out_short[4] = (char)('0' + q3);
    out_short[5] = (char)('0' + (q2 - q3 * 10u));
    out_short[6] = (char)('0' + (q1 - q2 * 10u));
    out_short[7] = (char)('0' + (next - q1 * 10u));
    out_short[8] = '.'; out_short[9] = 'J'; out_short[10] = 'P'; out_short[11] = 'G';
    out_short[12] = '\0';

    out_path[0] = drv; out_path[1] = ':'; out_path[2] = '/';
    int p = dbl_str_cat(out_path, 3, 64, "DOUBLE/");
    (void)dbl_str_cat(out_path, p, 64, out_short);
    return 0;
}

/* Find newest existing /DOUBLE/DBL_XXXX.JPG for in-camera preview */
static int dbl_find_latest_double(struct dbl_fsys *fs, char *out_path, char *out_short) {
    if (dbl_fsys_init(fs) != 0) return -1;
    uint32_t mask = fs->base.get_mounts();
    uint8_t *dta = (uint8_t *)zsd_mmap_anon(4096u);
    if (!dta) return -1;

    char best[32];
    best[0] = '\0';
    char best_drv = 'A';
    for (int di = 0; di < 2; di++) {
        if (!(mask & (1u << di))) continue;
        char drv = (char)('A' + di);
        char pat[20];
        pat[0] = drv; pat[1] = ':'; pat[2] = '/';
        (void)dbl_str_cat(pat, 3, sizeof(pat), "DOUBLE/*");
        for (int i = 0; i < (int)ZSD_FSYS_DTA_BYTES; i++) dta[i] = 0;
        int rc = fs->base.find_first(pat, 0x80u, dta);
        int iters = 0;
        while (rc == 0 && iters < 2048) {
            iters++;
            const char *fn = dbl_dta_name(dta);
            if (fn[0] && fn[0] != '.' && dbl_ends_jpg(fn)) {
                if (!best[0] || dbl_str_cmp_ci(fn, best) > 0) {
                    dbl_str_copy(best, sizeof(best), fn);
                    best_drv = drv;
                }
            }
            rc = fs->base.find_next(dta);
        }
    }
    zsd_munmap_anon(dta, 4096u);
    if (!best[0]) return -2;
    dbl_str_copy(out_short, 20, best);
    out_path[0] = best_drv; out_path[1] = ':'; out_path[2] = '/';
    int p = dbl_str_cat(out_path, 3, 64, "DOUBLE/");
    (void)dbl_str_cat(out_path, p, 64, best);
    return 0;
}

#endif /* DBL_FSYS_H */
