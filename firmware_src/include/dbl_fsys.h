/*
 * ABayCine — Safe Sony ILCE-7C FW 2.03 libInfraFsys.so Read/Write Helper
 * Used by In-Camera Double Exposure (reads A:/DCIM/..., writes A:/DOUBLE/DBL_XXXX.JPG)
 * Freestanding ARMv7 Thumb-2, zero libc, strict FNV4096 + file-size verification.
 */
#ifndef DBL_FSYS_H
#define DBL_FSYS_H

#include <stdint.h>
#include "a7c_fw203.h"
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-function"
#include "zvc_sd.h"
#pragma GCC diagnostic pop

/* Verified Sony ILCE-7C FW 2.03 /usr/lib/libInfraFsys.so write/mkdir offsets */
#define DBL_FSYS_OFF_WRITE   0x000192a4u
#define DBL_FSYS_OFF_MKDIR   0x0001a8e0u

typedef int (*dbl_fsys_write_fn)(int handle, const void *buf, int32_t len);
typedef int (*dbl_fsys_mkdir_fn)(const char *path);

struct dbl_fsys {
    struct zvc_fsys_api base;
    dbl_fsys_write_fn   write;
    dbl_fsys_mkdir_fn   mkdir;
    int                 ready;
};

static int dbl_fsys_init(struct dbl_fsys *fs) {
    if (fs->ready) return 0;
    if (zsd_fsys_resolve(&fs->base) != 0) return -1;
    uint32_t lib_base = fs->base.base;
    fs->write = (dbl_fsys_write_fn)(uintptr_t)((lib_base + DBL_FSYS_OFF_WRITE) | 1u);
    fs->mkdir = (dbl_fsys_mkdir_fn)(uintptr_t)((lib_base + DBL_FSYS_OFF_MKDIR) | 1u);
    fs->ready = 1;
    return 0;
}

static int dbl_str_cmp_ci(const char *a, const char *b) {
    while (*a && *b) {
        int ca = (*a >= 'a' && *a <= 'z') ? (*a - 32) : *a;
        int cb = (*b >= 'a' && *b <= 'z') ? (*b - 32) : *b;
        if (ca != cb) return ca - cb;
        a++; b++;
    }
    return (unsigned char)*a - (unsigned char)*b;
}

static void dbl_str_copy(char *dst, int cap, const char *src) {
    int i = 0;
    while (src[i] && i < cap - 1) { dst[i] = src[i]; i++; }
    dst[i] = '\0';
}

/* Open output file for create+write+truncate (Sony InfraFsys flags 14, fallback 6) */
static int dbl_fsys_open_write(struct dbl_fsys *fs, const char *path, uint32_t *out_h) {
    int rc = fs->base.open(path, out_h, 14);
    if (rc != 0) rc = fs->base.open(path, out_h, 6);
    return rc;
}

/* "<drv>:/<rel>" */
static int dbl_drive_path(char *dst, int cap, char drv, const char *rel) {
    dst[0] = drv; dst[1] = ':'; dst[2] = '/';
    return cine_str_append(dst, 3, cap, rel);
}

/* Start listing <drv>:/<dir>/. star_dot retries with "*.*" if "*" is refused. */
static int dbl_scan_first(struct dbl_fsys *fs, char drv, const char *dir, int star_dot, uint8_t *dta) {
    char pat[80];
    int p = dbl_drive_path(pat, sizeof(pat), drv, dir);
    p = cine_str_append(pat, p, sizeof(pat), "/*");
    cine_memset(dta, 0, ZSD_FSYS_DTA_BYTES);
    int rc = fs->base.find_first(pat, 0x80u, dta);
    if (rc != 0 && star_dot) {
        (void)cine_str_append(pat, p, sizeof(pat), ".*");
        rc = fs->base.find_first(pat, 0x80u, dta);
    }
    return rc;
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
        int rc = dbl_scan_first(fs, drv, "DCIM", 1, dta);
        int iters = 0;
        while (rc == 0 && iters < 256) {
            iters++;
            const char *fn = zsd_dta_name(dta);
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
        char dir[48];
        int p = cine_str_append(dir, 0, sizeof(dir), "DCIM/");
        p = cine_str_append(dir, p, sizeof(dir), best_dir);

        char top1[32], top2[32];
        top1[0] = '\0';
        top2[0] = '\0';

        rc = dbl_scan_first(fs, drv, dir, 1, dta);
        diag_rc = ((mask & 0xFu) << 24) | (((uint32_t)di & 0xFu) << 20) | ((uint32_t)rc & 0xFFFFu);
        iters = 0;
        while (rc == 0 && iters < 8192) {
            iters++;
            const char *fn = zsd_dta_name(dta);
            uint8_t attr = dta[0x26u];
            if (!(attr & 0x1Eu) && fn[0] && fn[0] != '.' && fn[0] != '_' && zsd_ends_with_ext(fn, 'j', 'p', 'g')) {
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

            (void)cine_str_append(dir, p, sizeof(dir), "/");
            p = dbl_drive_path(path_a, 96, drv, dir);
            (void)cine_str_append(path_a, p, 96, top2);
            p = dbl_drive_path(path_b, 96, drv, dir);
            (void)cine_str_append(path_b, p, 96, top1);
            return 0;
        }
    }
    zsd_munmap_anon(dta, 4096u);
    if (out_diag) *out_diag = diag_rc;
    return -4; /* Need at least 2 JPEGs */
}

/* Create <drv>:/DOUBLE and choose next available <drv>:/DOUBLE/DBL_XXXX.JPG */
static void dbl_next_output_path(struct dbl_fsys *fs, char drv, char *out_path, char *out_short) {
    char dir_path[16];
    (void)dbl_drive_path(dir_path, sizeof(dir_path), drv, "DOUBLE");
    (void)fs->mkdir(dir_path);

    uint32_t max_num = 0u;
    uint8_t dta[ZSD_FSYS_DTA_BYTES];
    int rc = dbl_scan_first(fs, drv, "DOUBLE", 0, dta);
    int iters = 0;
    while (rc == 0 && iters < 2048) {
        iters++;
        const char *fn = zsd_dta_name(dta);
        if ((fn[0] == 'D' || fn[0] == 'd') &&
            (fn[1] == 'B' || fn[1] == 'b') &&
            (fn[2] == 'L' || fn[2] == 'l') &&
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
    out_short[0] = 'D'; out_short[1] = 'B'; out_short[2] = 'L'; out_short[3] = '_';
    out_short[4] = (char)('0' + (next / 1000u) % 10u);
    out_short[5] = (char)('0' + (next / 100u) % 10u);
    out_short[6] = (char)('0' + (next / 10u) % 10u);
    out_short[7] = (char)('0' + (next % 10u));
    out_short[8] = '.'; out_short[9] = 'J'; out_short[10] = 'P'; out_short[11] = 'G';
    out_short[12] = '\0';

    int p = dbl_drive_path(out_path, 64, drv, "DOUBLE/");
    (void)cine_str_append(out_path, p, 64, out_short);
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
        int rc = dbl_scan_first(fs, drv, "DOUBLE", 0, dta);
        int iters = 0;
        while (rc == 0 && iters < 2048) {
            iters++;
            const char *fn = zsd_dta_name(dta);
            if (fn[0] && fn[0] != '.' && zsd_ends_with_ext(fn, 'j', 'p', 'g')) {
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
    int p = dbl_drive_path(out_path, 64, best_drv, "DOUBLE/");
    (void)cine_str_append(out_path, p, 64, best);
    return 0;
}

#endif /* DBL_FSYS_H */
