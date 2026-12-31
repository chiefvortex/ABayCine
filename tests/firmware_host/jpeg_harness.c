/* Host harness for include/dbl_jpeg.h (built by test_slop_audit_fixes.py with ASAN/UBSAN).
 *   decode <in.jpg> <out.rgb>        open + decode every MCU row, print "rc=<n> w=<w> h=<h>"
 *   thumb  <in.jpg>                  1/8-scale preview decode, print "rc=<n>"
 *   blend  <a.jpg> <b.jpg> <out.jpg> <mode> <dct 0|1>
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "a7c_fw203.h"
#include "dbl_jpeg.h"

long mock_sc(long nr, const long *a, int n) {
    (void)a; (void)n;
    fprintf(stderr, "unexpected syscall %ld\n", nr);
    abort();
}
void *mock_mmap_anon(uint32_t bytes) { return calloc(1, bytes); }
void mock_munmap_anon(void *p, uint32_t bytes) { (void)bytes; free(p); }

static FILE *g_files[8];
static int fs_open(const char *path, uint32_t *out, int32_t mode) {
    for (uint32_t i = 1; i < 8; i++) {
        if (g_files[i]) continue;
        g_files[i] = fopen(path, mode == 1 ? "rb" : "wb");
        *out = i;
        return g_files[i] ? 0 : -1;
    }
    return -1;
}
static int fs_read(int fh, void *buf, int32_t len) { return (int)fread(buf, 1, (size_t)len, g_files[fh]); }
static int fs_write(int fh, const void *buf, int32_t len) { return (int)fwrite(buf, 1, (size_t)len, g_files[fh]); }
static int fs_close(int fh) {
    if (!g_files[fh]) { fprintf(stderr, "double close of handle %d\n", fh); abort(); }
    fclose(g_files[fh]);
    g_files[fh] = NULL;
    return 0;
}

static void init_fs(struct dbl_fsys *fs) {
    memset(fs, 0, sizeof(*fs));
    fs->base.open = fs_open;
    fs->base.read = fs_read;
    fs->base.close = fs_close;
    fs->write = fs_write;
    fs->ready = 1;
}

static int decode(struct dbl_fsys *fs, const char *path, uint8_t **out, struct jdec *d) {
    int rc = jdec_open(d, fs, path);
    if (rc != 0) {
        jdec_close(d); /* as dbl_abort_job does after a failed open */
        return rc;
    }
    uint32_t stride = (uint32_t)d->width * 3u;
    *out = calloc((size_t)d->mcus_y * d->mcu_h, stride);
    for (uint32_t y = 0; rc == 0 && d->cur_mcu_y < d->mcus_y; y += d->mcu_h) {
        rc = jdec_decode_mcu_row(d, *out + y * stride, d->width);
    }
    jdec_close(d);
    return rc;
}

static int blend(struct dbl_fsys *fs, char **argv) {
    struct jdec *a = calloc(1, sizeof(*a)), *b = calloc(1, sizeof(*b));
    struct jenc *e = malloc(sizeof(*e));
    int mode = atoi(argv[3]), dct = atoi(argv[4]), rc = 0;
    if (dct) {
        if (jdec_open(a, fs, argv[0]) || jdec_open(b, fs, argv[1])) {
            jdec_close(a);
            jdec_close(b);
            return -100;
        }
        uint8_t hv = (uint8_t)((a->comp[0].h << 4) | a->comp[0].v);
        if (jenc_open_sub(e, fs, argv[2], a->width, a->height, hv)) return -101;
        while (rc == 0 && a->cur_mcu_y < a->mcus_y) rc = dbl_dct_blend_mcu_row(a, b, e, 256u);
        jdec_close(a);
        jdec_close(b);
    } else {
        uint8_t *pa = NULL, *pb = NULL;
        if (decode(fs, argv[0], &pa, a) || decode(fs, argv[1], &pb, b)) return -102;
        uint32_t stride = (uint32_t)a->width * 3u;
        dbl_blend_rgb(pa, pb, stride * a->height, mode, 256u);
        if (jenc_open_sub(e, fs, argv[2], a->width, a->height, 0x22u)) return -103;
        for (int y = 0; y < a->height; y += 16) {
            int rows = a->height - y < 16 ? a->height - y : 16;
            jenc_encode_strip16(e, pa + (uint32_t)y * stride, rows);
        }
        free(pa);
        free(pb);
    }
    int close_rc = jenc_close(e);
    if (rc == 0) rc = close_rc;
    free(a); free(b); free(e);
    return rc;
}

int main(int argc, char **argv) {
    struct dbl_fsys fs;
    init_fs(&fs);
    if (argc == 4 && !strcmp(argv[1], "decode")) {
        struct jdec *d = malloc(sizeof(*d));
        uint8_t *rgb = NULL;
        int rc = decode(&fs, argv[2], &rgb, d);
        printf("rc=%d w=%d h=%d\n", rc, d->width, d->height);
        if (rc == 0) {
            FILE *f = fopen(argv[3], "wb");
            fwrite(rgb, 3u, (size_t)d->width * d->height, f);
            fclose(f);
        }
        free(rgb);
        free(d);
    } else if (argc == 3 && !strcmp(argv[1], "thumb")) {
        uint32_t *px = calloc(24u * 16u, sizeof(*px));
        printf("rc=%d", dbl_decode_dc_rgba(&fs, argv[2], px, 24, 16, 24u, 255u));
        printf(" mid=%08x\n", px[8 * 24 + 12]);
        free(px);
    } else if (argc == 7 && !strcmp(argv[1], "blend")) {
        printf("rc=%d\n", blend(&fs, argv + 2));
    } else {
        return 2;
    }
    for (int i = 0; i < 8; i++) if (g_files[i]) { fprintf(stderr, "leaked handle %d\n", i); return 3; }
    return 0;
}
