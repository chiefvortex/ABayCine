/* MIT License - See NOTICE in src/mods/look_picker/
 * zvc_sd.h: Independent clean-room read-only SD (/ZVC/) & ZVLOOK01 bundle parser
 * for Sony ILCE-7C FW 2.00 (freestanding ARMv7 Thumb-2, zero libc, zero SD writes).
 *
 * Supports:
 *   1. Mounted SD directories (/mnt/mmca1/ZVC, /media/mmca1/ZVC, /mnt/sd/ZVC, /tmp_bt/ZVC)
 *   2. Raw block-device read-only fallback (/dev/mmca1, /dev/mmca10p1, /dev/mmcblk0p1, /dev/mmca10)
 *      with MBR + FAT32 (LFN+8.3) + 64-bit exFAT (> 4 GiB offset safe via _llseek)
 *   3. Strict ZVLOOK01 bundle & zvc_fl4.ko hardware range validation + 2048 B packet builder
 */
#ifndef ZVC_SD_H
#define ZVC_SD_H

#include <stdint.h>

#define ZVC_MAX_PACKS         12
#define ZVC_PACK_NAME_CAP     32
#define ZVC_BUNDLE_HDR_BYTES  20u
#define ZVC_BUNDLE_REC_BYTES  2156u
#define ZVC_BUNDLE_MAX_SLOTS  18u
#define ZVC_BUNDLE_MAX_BYTES  (ZVC_BUNDLE_HDR_BYTES + ZVC_BUNDLE_MAX_SLOTS * ZVC_BUNDLE_REC_BYTES + 4u) /* 38832 */
#define ZVC_BUNDLE_MIN_BYTES  (ZVC_BUNDLE_HDR_BYTES + ZVC_BUNDLE_REC_BYTES + 4u) /* 2180 */

#define ZSD_SECTOR            512u
#define ZSD_FAT32_EOC         0x0ffffff8u
#define ZSD_EXFAT_EOC         0xfffffff8u

/* Verified ARM32 Linux EABI open() flags & syscall numbers */
#define ZSD_O_RDONLY          0
#define ZSD_O_NONBLOCK        0x0800
#define ZSD_O_DIRECTORY       0x4000
#define ZSD_O_NOFOLLOW        0x8000
#define ZSD_O_LARGEFILE       0x20000

#define ZSD_PROT_RW           0x3
#define ZSD_MAP_PRIV_ANON     0x22

#define ZSD_NR_READ           3
#define ZSD_NR_OPEN           5
#define ZSD_NR_CLOSE          6
#define ZSD_NR_MUNMAP         91
#define ZSD_NR_LLSEEK         140
#define ZSD_NR_MMAP2          192
#define ZSD_NR_GETDENTS64     217

#define ZSD_SRC_NONE          0u
#define ZSD_SRC_FS            1u
#define ZSD_SRC_BLK_FAT32     2u
#define ZSD_SRC_BLK_EXFAT     3u
#define ZSD_SRC_FSYS          4u

/* Verified Sony ILCE-7C FW 2.02 /usr/lib/libInfraFsys.so (extracted from live camera) */
#define ZSD_FSYS_PATH           "/usr/lib/libInfraFsys.so"
#define ZSD_FSYS_FILE_LEN       428492u
#define ZSD_FSYS_FNV4096        0x6ad1d18au
#define ZSD_FSYS_OFF_GET_MOUNTS 0x00018a0cu
#define ZSD_FSYS_OFF_CLOSE      0x00018fc0u
#define ZSD_FSYS_OFF_READ       0x00019088u
#define ZSD_FSYS_OFF_FIND_FIRST 0x00019e88u
#define ZSD_FSYS_OFF_FIND_NEXT  0x0001a074u
#define ZSD_FSYS_OFF_OPEN       0x0001e57cu
#define ZSD_FSYS_DTA_BYTES      0x0828u

#define ZSD_ERR_IO            -1
#define ZSD_ERR_MAGIC         -2
#define ZSD_ERR_COUNT         -3
#define ZSD_ERR_SIZE          -4
#define ZSD_ERR_CRC_FILE      -5
#define ZSD_ERR_CRC_REC       -6
#define ZSD_ERR_DUP_ID        -7
#define ZSD_ERR_RANGE         -8
#define ZSD_ERR_NOMEM         -9

struct zvc_fs_info {
    uint8_t  is_exfat;
    uint8_t  pad[3];
    uint32_t part_lba;
    uint32_t total_sectors;
    uint32_t fat_lba;
    uint32_t fat_sectors;
    uint32_t data_lba;
    uint32_t spc;
    uint32_t max_cluster;
    uint32_t root_cluster;
};

struct zvc_pack_entry {
    char     name[ZVC_PACK_NAME_CAP];
    char     short_name[16];
    uint8_t  src_kind;
    uint8_t  dir_idx;
    uint8_t  no_fat_chain;
    uint8_t  pad;
    uint32_t cluster;
    uint32_t bytes;
};

typedef uint32_t (*zsd_fsys_get_mounts_fn)(void);
typedef int      (*zsd_fsys_open_fn)(const char *path, uint32_t *out_handle, int flags);
typedef int      (*zsd_fsys_read_fn)(int handle, void *buf, int32_t len);
typedef int      (*zsd_fsys_close_fn)(int handle);
typedef int      (*zsd_fsys_find_first_fn)(const char *pattern, uint32_t attr_mask, void *find_info);
typedef int      (*zsd_fsys_find_next_fn)(void *find_info);

struct zvc_fsys_api {
    uint32_t               base;
    zsd_fsys_get_mounts_fn get_mounts;
    zsd_fsys_open_fn       open;
    zsd_fsys_read_fn       read;
    zsd_fsys_close_fn      close;
    zsd_fsys_find_first_fn find_first;
    zsd_fsys_find_next_fn  find_next;
};

struct zvc_sd_ctx {
    int32_t  pack_count;
    int32_t  blk_dev_idx;
    uint32_t diag_code;
    int32_t  last_io_err;
    struct zvc_fsys_api fsys;
    struct zvc_fs_info fs;
    struct zvc_pack_entry packs[ZVC_MAX_PACKS];
    uint8_t  sec_buf[ZSD_SECTOR];
    uint8_t  dent_buf[1024];
};

static const char ZSD_MOUNT_DIRS[4][20] = {
    "/mnt/mmca1/ZVC",
    "/media/mmca1/ZVC",
    "/mnt/sd/ZVC",
    "/tmp_bt/ZVC"
};

static const char ZSD_BLK_DEVS[4][20] = {
    "/dev/mmca1",
    "/dev/mmca",
    "/dev/mmcblk0p1",
    "/dev/mmcblk0"
};

static long zsd_sc1(long n, long a) {
    register long r0 __asm__("r0") = a;
    register long r7 __asm__("r7") = n;
    __asm__ volatile("svc #0" : "+r"(r0) : "r"(r7) : "memory");
    return r0;
}

static long zsd_sc3(long n, long a, long b, long c) {
    register long r0 __asm__("r0") = a;
    register long r1 __asm__("r1") = b;
    register long r2 __asm__("r2") = c;
    register long r7 __asm__("r7") = n;
    __asm__ volatile("svc #0" : "+r"(r0) : "r"(r1), "r"(r2), "r"(r7) : "memory");
    return r0;
}

static long zsd_sc5(long n, long a, long b, long c, long d, long e) {
    register long r0 __asm__("r0") = a;
    register long r1 __asm__("r1") = b;
    register long r2 __asm__("r2") = c;
    register long r3 __asm__("r3") = d;
    register long r4 __asm__("r4") = e;
    register long r7 __asm__("r7") = n;
    __asm__ volatile("svc #0"
                     : "+r"(r0)
                     : "r"(r1), "r"(r2), "r"(r3), "r"(r4), "r"(r7)
                     : "memory");
    return r0;
}

static void *zsd_mmap_anon(uint32_t bytes) {
    register long r0 __asm__("r0") = 0;
    register long r1 __asm__("r1") = (long)bytes;
    register long r2 __asm__("r2") = ZSD_PROT_RW;
    register long r3 __asm__("r3") = ZSD_MAP_PRIV_ANON;
    register long r4 __asm__("r4") = -1;
    register long r5 __asm__("r5") = 0;
    register long r7 __asm__("r7") = ZSD_NR_MMAP2;
    __asm__ volatile("svc #0"
                     : "+r"(r0)
                     : "r"(r1), "r"(r2), "r"(r3), "r"(r4), "r"(r5), "r"(r7)
                     : "memory");
    if ((uint32_t)r0 >= 0xfffff001u) return 0;
    return (void *)(uintptr_t)r0;
}

static void zsd_munmap_anon(void *ptr, uint32_t bytes) {
    if (!ptr || !bytes) return;
    (void)zsd_sc3(ZSD_NR_MUNMAP, (long)(uintptr_t)ptr, (long)bytes, 0);
}

static void zsd_zero(void *dst, uint32_t n) {
    uint8_t *p = (uint8_t *)dst;
    for (uint32_t i = 0; i < n; i++) p[i] = 0u;
}

static void zsd_copy(void *dst, const void *src, uint32_t n) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    for (uint32_t i = 0; i < n; i++) d[i] = s[i];
}

static int zsd_eq_bytes(const void *a, const void *b, uint32_t n) {
    const uint8_t *pa = (const uint8_t *)a;
    const uint8_t *pb = (const uint8_t *)b;
    for (uint32_t i = 0; i < n; i++) {
        if (pa[i] != pb[i]) return 0;
    }
    return 1;
}

static uint16_t zsd_le16(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static uint32_t zsd_le32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint64_t zsd_le64(const uint8_t *p) {
    return (uint64_t)zsd_le32(p) | ((uint64_t)zsd_le32(p + 4) << 32);
}

static char zsd_lower(char c) {
    return (c >= 'A' && c <= 'Z') ? (char)(c + 32) : c;
}

static int zsd_streq_ci(const char *a, const char *b) {
    while (*a && *b) {
        if (zsd_lower(*a) != zsd_lower(*b)) return 0;
        a++;
        b++;
    }
    return *a == '\0' && *b == '\0';
}

static int zsd_ends_with_bin(const char *s) {
    int n = 0;
    while (s[n]) n++;
    if (n < 5) return 0;
    return s[n - 4] == '.' && zsd_lower(s[n - 3]) == 'b' &&
           zsd_lower(s[n - 2]) == 'i' && zsd_lower(s[n - 1]) == 'n';
}

static int zsd_utf8_copy(char *dst, int cap, const char *src) {
    int i = 0;
    int last_good = 0;
    if (cap <= 0) return 0;
    while (src[i] && i < cap - 1) {
        uint8_t c = (uint8_t)src[i];
        int seq_len = 1;
        if (c < 0x80u) seq_len = 1;
        else if ((c & 0xE0u) == 0xC0u) seq_len = 2;
        else if ((c & 0xF0u) == 0xE0u) seq_len = 3;
        else if ((c & 0xF8u) == 0xF0u) seq_len = 4;
        else break;
        if (i + seq_len > cap - 1) break;
        int ok = 1;
        for (int k = 0; k < seq_len; k++) {
            if (!src[i + k]) { ok = 0; break; }
            dst[i + k] = src[i + k];
        }
        if (!ok) break;
        i += seq_len;
        last_good = i;
    }
    dst[last_good] = '\0';
    return last_good;
}

static int zsd_utf16_append_utf8(char *dst, int pos, int cap, uint32_t ch) {
    if (ch == 0u || ch == 0xffffu) return pos;
    if (ch < 0x80u) {
        if (pos + 1 < cap) dst[pos++] = (char)ch;
    } else if (ch < 0x800u) {
        if (pos + 2 < cap) {
            dst[pos++] = (char)(0xC0u | (ch >> 6));
            dst[pos++] = (char)(0x80u | (ch & 0x3Fu));
        }
    } else {
        if (pos + 3 < cap) {
            dst[pos++] = (char)(0xE0u | (ch >> 12));
            dst[pos++] = (char)(0x80u | ((ch >> 6) & 0x3Fu));
            dst[pos++] = (char)(0x80u | (ch & 0x3Fu));
        }
    }
    dst[pos] = '\0';
    return pos;
}

__attribute__((noinline))
static uint32_t zvc_crc32(const uint8_t *data, uint32_t len) {
    static const uint32_t tbl[16] = {
        0x00000000u, 0x1db71064u, 0x3b6e20c8u, 0x26d930acu,
        0x76dc4190u, 0x6b6b51f4u, 0x4db26158u, 0x5005713cu,
        0xedb88320u, 0xf00f9344u, 0xd6d6a3e8u, 0xcb61b38cu,
        0x9b64c2b0u, 0x86d3d2d4u, 0xa00ae278u, 0xbdbdf21cu
    };
    uint32_t crc = 0xffffffffu;
    for (uint32_t i = 0; i < len; i++) {
        crc ^= (uint32_t)data[i];
        crc = (crc >> 4) ^ tbl[crc & 0xfu];
        crc = (crc >> 4) ^ tbl[crc & 0xfu];
    }
    return crc ^ 0xffffffffu;
}

static int zsd_read_exact(int fd, uint8_t *out, uint32_t bytes) {
    uint32_t got = 0u;
    int retries = 0;
    while (got < bytes) {
        long r = zsd_sc3(ZSD_NR_READ, fd, (long)(uintptr_t)(out + got), (long)(bytes - got));
        if (r == -4 || r == -11) {
            if (++retries > 16) return (int)r;
            continue;
        }
        if (r < 0) return (int)r;
        if (r == 0) return -99;
        retries = 0;
        got += (uint32_t)r;
    }
    return 0;
}

__attribute__((noinline))
static int zsd_read_sectors(int fd, uint8_t *out, uint32_t part_lba,
                            uint32_t lba, uint32_t sectors, uint32_t limit_sectors) {
    if (!sectors || sectors > 8u) return -98;
    if (limit_sectors && (lba >= limit_sectors || sectors > limit_sectors - lba)) return -98;
    uint64_t abs_lba = (uint64_t)part_lba + (uint64_t)lba;
    uint64_t off = abs_lba << 9;
    uint64_t res = 0u;
    long lrc = zsd_sc5(ZSD_NR_LLSEEK, fd, (long)(uint32_t)(off >> 32), (long)(uint32_t)off,
                       (long)(uintptr_t)&res, 0);
    if (lrc < 0) {
        return (int)lrc;
    }
    return zsd_read_exact(fd, out, sectors << 9);
}

static int zsd_valid_cluster(const struct zvc_fs_info *fs, uint32_t c) {
    return c >= 2u && c <= fs->max_cluster;
}

static uint32_t zsd_cluster_lba(const struct zvc_fs_info *fs, uint32_t c) {
    return fs->data_lba + (c - 2u) * fs->spc;
}

static int zsd_next_cluster(int fd, struct zvc_sd_ctx *ctx, uint32_t *cluster) {
    uint32_t fat_sec_idx = (*cluster) >> 7;
    uint32_t ent_off = ((*cluster) & 127u) << 2;
    if (fat_sec_idx >= ctx->fs.fat_sectors) return -1;
    if (zsd_read_sectors(fd, ctx->sec_buf, ctx->fs.part_lba,
                         ctx->fs.fat_lba + fat_sec_idx, 1u, ctx->fs.total_sectors)) {
        return -1;
    }
    uint32_t v = zsd_le32(ctx->sec_buf + ent_off);
    *cluster = ctx->fs.is_exfat ? v : (v & 0x0fffffffu);
    return 0;
}

static int zsd_try_parse_vbr(struct zvc_fs_info *fs, const uint8_t *sec, uint32_t part_lba) {
    if (zsd_le16(sec + 510) != 0xaa55u) return -1;
    /* exFAT VBR ("EXFAT   " at offset 3) */
    if (zsd_eq_bytes(sec + 3, "EXFAT   ", 8)) {
        uint32_t bps_shift = sec[108], spc_shift = sec[109], nfats = sec[110];
        uint64_t vol_len = zsd_le64(sec + 72);
        uint32_t fat_off = zsd_le32(sec + 80), fat_len = zsd_le32(sec + 84);
        uint32_t heap_off = zsd_le32(sec + 88), clu_cnt = zsd_le32(sec + 92), root_clu = zsd_le32(sec + 96);
        if (bps_shift != 9u || spc_shift > 12u || (nfats != 1u && nfats != 2u)) return -1;
        if (fat_off < 24u || !fat_len || !clu_cnt || root_clu < 2u || root_clu > clu_cnt + 1u) return -1;
        uint32_t spc = 1u << spc_shift;
        uint64_t min_heap = (uint64_t)fat_off + (uint64_t)nfats * (uint64_t)fat_len;
        uint64_t end_lba = (uint64_t)heap_off + ((uint64_t)clu_cnt << spc_shift);
        if (heap_off < min_heap || end_lba > 0xffffffffULL || (vol_len && end_lba > vol_len)) return -1;
        fs->is_exfat = 1u;
        fs->part_lba = part_lba;
        fs->total_sectors = (vol_len && vol_len <= 0xffffffffULL) ? (uint32_t)vol_len : (uint32_t)end_lba;
        fs->fat_lba = fat_off;
        fs->fat_sectors = fat_len;
        fs->data_lba = heap_off;
        fs->spc = spc;
        fs->max_cluster = clu_cnt + 1u;
        fs->root_cluster = root_clu;
        return 0;
    }

    /* FAT32 VBR/BPB */
    uint32_t bps = zsd_le16(sec + 11), spc = sec[13], rsvd = zsd_le16(sec + 14);
    uint32_t nfats = sec[16], root_ent = zsd_le16(sec + 17), tot16 = zsd_le16(sec + 19);
    uint32_t fatsz16 = zsd_le16(sec + 22), tot32 = zsd_le32(sec + 32);
    uint32_t tot_sec = tot32 ? tot32 : tot16;
    uint32_t fatsz32 = zsd_le32(sec + 36), root_clu = zsd_le32(sec + 44);
    if (bps != ZSD_SECTOR || !spc || (spc & (spc - 1u)) || spc > 128u) return -1;
    if (!rsvd || (nfats != 1u && nfats != 2u) || root_ent != 0u || (tot16 && tot32) || fatsz16 != 0u) return -1;
    if (tot_sec < 2048u || !fatsz32 || root_clu < 2u) return -1;
    uint64_t data_lba = (uint64_t)rsvd + (uint64_t)nfats * (uint64_t)fatsz32;
    if (data_lba >= tot_sec) return -1;
    uint32_t data_secs = tot_sec - (uint32_t)data_lba;
    for (uint32_t s = spc; s > 1u; s >>= 1) data_secs >>= 1;
    if (data_secs < 1u || root_clu > data_secs + 1u) return -1;
    fs->is_exfat = 0u;
    fs->part_lba = part_lba;
    fs->total_sectors = tot_sec;
    fs->fat_lba = rsvd;
    fs->fat_sectors = fatsz32;
    fs->data_lba = (uint32_t)data_lba;
    fs->spc = spc;
    fs->max_cluster = data_secs + 1u;
    fs->root_cluster = root_clu;
    return 0;
}

__attribute__((noinline))
static int zsd_parse_fs(int fd, struct zvc_sd_ctx *ctx) {
    zsd_zero(&ctx->fs, sizeof(ctx->fs));
    int io = zsd_read_sectors(fd, ctx->sec_buf, 0u, 0u, 1u, 0u);
    if (io != 0) {
        ctx->last_io_err = io;
        return -0x1000 - ((-io) & 0xfff);
    }
    if (zsd_try_parse_vbr(&ctx->fs, ctx->sec_buf, 0u) == 0) return 0;

    /* MBR fallback: check partition table entries for FAT32 (0x0B/0x0C) or exFAT (0x07). */
    if (zsd_le16(ctx->sec_buf + 510) != 0xaa55u) return -0x2000;
    uint32_t part_lbas[4];
    uint8_t part_types[4];
    for (int i = 0; i < 4; i++) {
        const uint8_t *pe = ctx->sec_buf + 446 + i * 16;
        part_types[i] = pe[4];
        part_lbas[i] = zsd_le32(pe + 8);
    }
    for (int i = 0; i < 4; i++) {
        uint8_t pt = part_types[i];
        uint32_t lba = part_lbas[i];
        if (!lba) continue;
        if (pt != 0x07u && pt != 0x0bu && pt != 0x0cu && pt != 0x0eu) continue;
        io = zsd_read_sectors(fd, ctx->sec_buf, 0u, lba, 1u, 0u);
        if (io != 0) {
            ctx->last_io_err = io;
            continue;
        }
        if (zsd_try_parse_vbr(&ctx->fs, ctx->sec_buf, lba) == 0) return 0;
    }
    return -0x3000;
}

static void zsd_add_blk_pack(struct zvc_sd_ctx *ctx, const char *name,
                             uint32_t cluster, uint32_t bytes, uint8_t no_fat_chain) {
    if (ctx->pack_count >= ZVC_MAX_PACKS) return;
    if (name[0] == '.' || !zsd_ends_with_bin(name)) return;
    if (bytes < ZVC_BUNDLE_MIN_BYTES || bytes > ZVC_BUNDLE_MAX_BYTES) return;
    struct zvc_pack_entry *pe = &ctx->packs[ctx->pack_count++];
    zsd_zero(pe, sizeof(*pe));
    (void)zsd_utf8_copy(pe->name, ZVC_PACK_NAME_CAP, name);
    pe->src_kind = ctx->fs.is_exfat ? ZSD_SRC_BLK_EXFAT : ZSD_SRC_BLK_FAT32;
    pe->dir_idx = (uint8_t)ctx->blk_dev_idx;
    pe->no_fat_chain = no_fat_chain;
    pe->cluster = cluster;
    pe->bytes = bytes;
}

#define ZSD_DIR_GEAR1_SECS  8u
#define ZSD_DIR_GEAR2_SECS  64u
#define ZSD_DIR_GEAR2_BYTES (ZSD_DIR_GEAR2_SECS * ZSD_SECTOR)

struct zsd_dir_io {
    uint8_t *big_buf;
    uint32_t secs_seen;
    uint32_t run_lba;
    uint32_t rem_clu;
    uint32_t cur_clu;
    uint32_t next_clu;
    uint32_t pos_lba;
    uint8_t  have_next;
    uint8_t  fat_err;
    uint8_t  pos_valid;
    uint8_t  no_chain;
    uint8_t  oom_sticky;
    uint8_t  single_sec;
    uint8_t  stack_buf[ZSD_DIR_GEAR1_SECS * ZSD_SECTOR];
};

static void zsd_dir_io_init(struct zsd_dir_io *io, uint32_t start_clu, uint8_t no_chain) {
    io->big_buf = (uint8_t *)0;
    io->secs_seen = 0u;
    io->run_lba = 0u;
    io->rem_clu = 0u;
    io->cur_clu = 0u;
    io->next_clu = start_clu;
    io->pos_lba = 0u;
    io->have_next = 1u;
    io->fat_err = 0u;
    io->pos_valid = 0u;
    io->no_chain = no_chain;
    io->oom_sticky = 0u;
    io->single_sec = 0u;
}

static void zsd_dir_io_free(struct zsd_dir_io *io) {
    if (io->big_buf) {
        zsd_munmap_anon(io->big_buf, ZSD_DIR_GEAR2_BYTES);
        io->big_buf = (uint8_t *)0;
    }
}

static int zsd_dir_seek_read(int fd, struct zvc_sd_ctx *ctx, struct zsd_dir_io *io,
                             uint8_t *dst, uint32_t lba, uint32_t secs) {
    if (!io->pos_valid || io->pos_lba != lba) {
        uint64_t off = ((uint64_t)ctx->fs.part_lba + (uint64_t)lba) << 9;
        uint64_t res = 0u;
        long lrc = zsd_sc5(ZSD_NR_LLSEEK, fd, (long)(uint32_t)(off >> 32), (long)(uint32_t)off,
                           (long)(uintptr_t)&res, 0);
        if (lrc < 0) {
            io->pos_valid = 0u;
            return (int)lrc;
        }
    }
    int rrc = zsd_read_exact(fd, dst, secs << 9);
    if (rrc != 0) {
        io->pos_valid = 0u;
        return rrc;
    }
    io->pos_valid = 1u;
    io->pos_lba = lba + secs;
    return 0;
}

static int zsd_dir_next_chunk(int fd, struct zvc_sd_ctx *ctx, struct zsd_dir_io *io,
                              uint32_t eoc, const uint8_t **out_buf, uint32_t *out_secs) {
    if (io->secs_seen >= 256u) {
        *out_secs = 0u;
        return 0;
    }
    if (io->rem_clu == 0u) {
        if (io->fat_err) return -1;
        uint32_t clu;
        if (io->have_next) {
            clu = io->next_clu;
            io->have_next = 0u;
        } else if (io->no_chain) {
            clu = io->cur_clu + 1u;
        } else {
            clu = io->cur_clu;
            io->pos_valid = 0u;
            if (zsd_next_cluster(fd, ctx, &clu) != 0) return -1;
        }
        if (clu >= eoc) {
            *out_secs = 0u;
            return 0;
        }
        if (!zsd_valid_cluster(&ctx->fs, clu)) return -1;

        uint32_t spc = ctx->fs.spc;
        uint32_t max_rem = 256u - io->secs_seen;
        uint32_t base_lba = zsd_cluster_lba(&ctx->fs, clu);
        uint32_t run_secs = (spc < max_rem) ? spc : max_rem;
        io->cur_clu = clu;

        if (io->no_chain) {
            while (run_secs < max_rem && io->cur_clu < ctx->fs.max_cluster) {
                uint32_t next_lba = base_lba + run_secs;
                uint32_t add = ((max_rem - run_secs) < spc) ? (max_rem - run_secs) : spc;
                if (ctx->fs.total_sectors &&
                    (next_lba >= ctx->fs.total_sectors || add > ctx->fs.total_sectors - next_lba)) {
                    break;
                }
                io->cur_clu++;
                run_secs += add;
            }
        } else if (io->secs_seen >= ZSD_DIR_GEAR1_SECS) {
            while (run_secs < max_rem) {
                uint32_t cand = io->cur_clu;
                io->pos_valid = 0u;
                if (zsd_next_cluster(fd, ctx, &cand) != 0) {
                    io->fat_err = 1u;
                    break;
                }
                if (cand == io->cur_clu + 1u && cand < eoc && zsd_valid_cluster(&ctx->fs, cand)) {
                    uint32_t next_lba = base_lba + run_secs;
                    uint32_t add = ((max_rem - run_secs) < spc) ? (max_rem - run_secs) : spc;
                    if (ctx->fs.total_sectors &&
                        (next_lba >= ctx->fs.total_sectors || add > ctx->fs.total_sectors - next_lba)) {
                        io->next_clu = cand;
                        io->have_next = 1u;
                        break;
                    }
                    io->cur_clu = cand;
                    run_secs += add;
                } else {
                    io->next_clu = cand;
                    io->have_next = 1u;
                    break;
                }
            }
        }
        io->run_lba = base_lba;
        io->rem_clu = run_secs;
    }

    if (!io->big_buf && !io->oom_sticky && !io->single_sec &&
        io->secs_seen >= ZSD_DIR_GEAR1_SECS && io->rem_clu > ZSD_DIR_GEAR1_SECS) {
        io->big_buf = (uint8_t *)zsd_mmap_anon(ZSD_DIR_GEAR2_BYTES);
        if (!io->big_buf) io->oom_sticky = 1u;
    }

    uint8_t *dst = io->big_buf ? io->big_buf : io->stack_buf;
    uint32_t cap = io->single_sec ? 1u : (io->big_buf ? ZSD_DIR_GEAR2_SECS : ZSD_DIR_GEAR1_SECS);
    uint32_t chunk_secs = (io->rem_clu < cap) ? io->rem_clu : cap;
    uint32_t lba = io->run_lba;
    if (!chunk_secs || (ctx->fs.total_sectors &&
        (lba >= ctx->fs.total_sectors || chunk_secs > ctx->fs.total_sectors - lba))) {
        ctx->last_io_err = -98;
        return -1;
    }

    int rrc = zsd_dir_seek_read(fd, ctx, io, dst, lba, chunk_secs);
    if (rrc != 0 && chunk_secs > 1u) {
        io->single_sec = 1u;
        chunk_secs = 1u;
        rrc = zsd_dir_seek_read(fd, ctx, io, dst, lba, 1u);
    }
    if (rrc != 0) {
        ctx->last_io_err = rrc;
        return -1;
    }

    io->run_lba = lba + chunk_secs;
    io->rem_clu -= chunk_secs;
    io->secs_seen += chunk_secs;
    *out_buf = dst;
    *out_secs = chunk_secs;
    return 1;
}

static int zsd_sfn_is_bin(const uint8_t *e) {
    if (e[0] == '.' || e[0] == ' ') return 0;
    return ((e[8] | 0x20u) == (uint8_t)'b') &&
           ((e[9] | 0x20u) == (uint8_t)'i') &&
           ((e[10] | 0x20u) == (uint8_t)'n');
}

__attribute__((noinline))
static int zsd_scan_fat32_dir(int fd, struct zvc_sd_ctx *ctx, uint32_t start_clu,
                              const char *find_dir, struct zvc_pack_entry *dir_out) {
    static const uint8_t lfn_off[13] = {1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30};
    struct zsd_dir_io dio;
    uint16_t lfn16[65];
    char name_utf8[96];
    zsd_dir_io_init(&dio, start_clu, 0u);
    lfn16[0] = 0u;
    uint32_t remaining = 0u, sequence = 0u;
    uint8_t checksum = 0u;
    int ret = find_dir ? 0 : 1;

    for (;;) {
        const uint8_t *chunk = (const uint8_t *)0;
        uint32_t nsecs = 0u;
        int crc = zsd_dir_next_chunk(fd, ctx, &dio, ZSD_FAT32_EOC, &chunk, &nsecs);
        if (crc < 0) { ret = -1; goto out; }
        if (crc == 0 || !nsecs) break;

        uint32_t nbytes = nsecs << 9;
        for (uint32_t off = 0u; off < nbytes; off += 32u) {
            const uint8_t *e = chunk + off;
            if (e[0] == 0x00u) goto out;
            if (e[0] == 0xe5u) { sequence = 0u; continue; }
            uint8_t attr = e[11];
            if (attr == 0x0fu) {
                uint32_t order = (uint32_t)(e[0] & 31u);
                if (e[0] & 0x40u) {
                    if (order >= 1u && order <= 5u && off + (order << 5) < nbytes) {
                        const uint8_t *sfn = e + (order << 5);
                        int chain_ok = (sfn[0] != 0x00u && sfn[0] != 0xe5u && sfn[11] != 0x0fu);
                        for (uint32_t k = 1u; chain_ok && k < order; k++) {
                            const uint8_t *me = e + (k << 5);
                            if (me[0] == 0x00u || me[11] != 0x0fu) chain_ok = 0;
                        }
                        if (chain_ok) {
                            uint8_t sa = sfn[11];
                            uint32_t sb = zsd_le32(sfn + 28);
                            int skip = ((sa & 0x08u) != 0u) ||
                                       (find_dir ? ((sa & 0x10u) == 0u)
                                                 : (((sa & 0x16u) != 0u) ||
                                                    sb < ZVC_BUNDLE_MIN_BYTES ||
                                                    sb > ZVC_BUNDLE_MAX_BYTES));
                            if (skip) {
                                sequence = 0u;
                                off += (order << 5);
                                continue;
                            }
                        }
                    }
                    sequence = remaining = (order <= 5u) ? order : 0u;
                    checksum = e[13];
                    uint32_t term = order * 13u;
                    lfn16[(term < 64u) ? term : 64u] = 0u;
                }
                if (!order || order != remaining || e[13] != checksum) {
                    sequence = 0u;
                    continue;
                }
                for (uint32_t i = 0u; i < 13u; i++) {
                    uint16_t ch = zsd_le16(e + lfn_off[i]);
                    uint32_t idx = (order - 1u) * 13u + i;
                    if (idx < 64u) lfn16[idx] = (ch == 0xffffu) ? 0u : ch;
                }
                remaining--;
                continue;
            }

            uint32_t had_lfn = (sequence && !remaining);
            sequence = 0u;
            if (attr & 0x08u) continue; /* volume label */
            uint8_t is_dir = (attr & 0x10u) ? 1u : 0u;
            uint32_t bytes = zsd_le32(e + 28);

            /* O(1) attribute & size pre-filter before LFN checksum or UTF-16->UTF-8 */
            if (find_dir) {
                if (!is_dir) continue;
            } else {
                if (is_dir || (attr & 0x06u)) continue;
                if (bytes < ZVC_BUNDLE_MIN_BYTES || bytes > ZVC_BUNDLE_MAX_BYTES) continue;
                if (!had_lfn && !zsd_sfn_is_bin(e)) continue;
            }

            int use_lfn = 0;
            if (had_lfn) {
                uint8_t actual = 0u;
                for (uint32_t i = 0u; i < 11u; i++) {
                    actual = (uint8_t)(((actual & 1u ? 128u : 0u) | (actual >> 1)) + e[i]);
                }
                use_lfn = (actual == checksum);
            }

            if (use_lfn) {
                if (find_dir) {
                    if (find_dir[0] != '.' && lfn16[0] == (uint16_t)'.') continue;
                    if ((uint8_t)find_dir[0] < 0x80u &&
                        (lfn16[0] >= 0x80u || zsd_lower((char)lfn16[0]) != zsd_lower(find_dir[0]))) {
                        continue;
                    }
                } else {
                    if (lfn16[0] == 0u || lfn16[0] == (uint16_t)'.') continue;
                    uint32_t ulen = 0u;
                    while (ulen < 64u && lfn16[ulen]) ulen++;
                    if (ulen < 5u) continue;
                    if (ulen <= 31u &&
                        (lfn16[ulen - 4u] != (uint16_t)'.' ||
                         (lfn16[ulen - 3u] | 0x20u) != (uint16_t)'b' ||
                         (lfn16[ulen - 2u] | 0x20u) != (uint16_t)'i' ||
                         (lfn16[ulen - 1u] | 0x20u) != (uint16_t)'n')) {
                        continue;
                    }
                }
                int pos = 0;
                name_utf8[0] = '\0';
                for (uint32_t i = 0u; i < 64u && lfn16[i]; i++) {
                    pos = zsd_utf16_append_utf8(name_utf8, pos, (int)sizeof(name_utf8), lfn16[i]);
                }
            } else {
                if (!find_dir && !zsd_sfn_is_bin(e)) continue;
                int n = 0;
                for (uint32_t i = 0u; i < 8u && e[i] != ' '; i++) name_utf8[n++] = (char)e[i];
                if (e[8] != ' ') {
                    name_utf8[n++] = '.';
                    for (uint32_t i = 8u; i < 11u && e[i] != ' '; i++) name_utf8[n++] = (char)e[i];
                }
                name_utf8[n] = '\0';
            }

            uint32_t clu = ((uint32_t)zsd_le16(e + 20) << 16) | zsd_le16(e + 26);
            if (find_dir) {
                if (zsd_streq_ci(name_utf8, find_dir)) {
                    dir_out->cluster = clu;
                    dir_out->bytes = bytes;
                    dir_out->no_fat_chain = 0u;
                    ret = 1;
                    goto out;
                }
            } else {
                zsd_add_blk_pack(ctx, name_utf8, clu, bytes, 0u);
                if (ctx->pack_count >= ZVC_MAX_PACKS) { ret = 1; goto out; }
            }
        }
    }
out:
    zsd_dir_io_free(&dio);
    return ret;
}

__attribute__((noinline))
static int zsd_scan_exfat_dir(int fd, struct zvc_sd_ctx *ctx, uint32_t start_clu,
                              uint8_t dir_no_chain, const char *find_dir,
                              struct zvc_pack_entry *dir_out) {
    struct zsd_dir_io dio;
    zsd_dir_io_init(&dio, start_clu, dir_no_chain);
    uint32_t state = 0u, sec_rem = 0u, name_rem = 0u, is_dir = 0u, no_chain = 0u;
    uint32_t first_clu = 0u;
    uint64_t valid_len = 0u, data_len = 0u;
    uint32_t find_len = 0u;
    int find_ascii = 1;
    if (find_dir) {
        while (find_dir[find_len]) {
            if ((uint8_t)find_dir[find_len] >= 0x80u) find_ascii = 0;
            find_len++;
        }
    }
    char name_utf8[96];
    int name_pos = 0;
    name_utf8[0] = '\0';
    int ret = find_dir ? 0 : 1;

    for (;;) {
        const uint8_t *chunk = (const uint8_t *)0;
        uint32_t nsecs = 0u;
        int crc = zsd_dir_next_chunk(fd, ctx, &dio, ZSD_EXFAT_EOC, &chunk, &nsecs);
        if (crc < 0) { ret = -1; goto out; }
        if (crc == 0 || !nsecs) break;

        uint32_t nbytes = nsecs << 9;
        for (uint32_t off = 0u; off < nbytes; off += 32u) {
            const uint8_t *e = chunk + off;
            if (e[0] == 0x00u) goto out;
            if (!(e[0] & 0x80u)) { state = 0u; continue; }
            if (e[0] == 0x85u) {
                sec_rem = e[1];
                is_dir = (zsd_le16(e + 4) & 0x10u) ? 1u : 0u;
                if ((find_dir && !is_dir) || (!find_dir && is_dir)) {
                    state = 0u;
                    continue;
                }
                state = (sec_rem >= 2u) ? 1u : 0u;
                name_pos = 0;
                name_utf8[0] = '\0';
            } else if (state == 1u && e[0] == 0xc0u) {
                no_chain = (e[1] & 2u) ? 1u : 0u;
                name_rem = e[3];
                valid_len = zsd_le64(e + 8);
                first_clu = zsd_le32(e + 20);
                data_len = zsd_le64(e + 24);
                sec_rem--;
                if (name_rem == 0u || name_rem > 64u || sec_rem == 0u ||
                    valid_len > data_len || valid_len > 0xffffffffULL) {
                    state = 0u;
                    continue;
                }
                if (find_dir) {
                    if (find_ascii && name_rem != find_len) { state = 0u; continue; }
                } else {
                    if (name_rem < 5u ||
                        valid_len < ZVC_BUNDLE_MIN_BYTES ||
                        valid_len > ZVC_BUNDLE_MAX_BYTES) {
                        state = 0u;
                        continue;
                    }
                }
                state = 2u;
            } else if (state == 2u && e[0] == 0xc1u) {
                if (name_pos == 0) {
                    uint16_t ch0 = zsd_le16(e + 2u);
                    if (find_dir) {
                        if (find_dir[0] != '.' && ch0 == (uint16_t)'.') { state = 0u; continue; }
                        if ((uint8_t)find_dir[0] < 0x80u &&
                            (ch0 >= 0x80u || zsd_lower((char)ch0) != zsd_lower(find_dir[0]))) {
                            state = 0u;
                            continue;
                        }
                    } else {
                        if (ch0 == 0u || ch0 == (uint16_t)'.') { state = 0u; continue; }
                        if (name_rem <= 15u &&
                            (zsd_le16(e + 2u + ((name_rem - 4u) << 1)) != (uint16_t)'.' ||
                             (zsd_le16(e + 2u + ((name_rem - 3u) << 1)) | 0x20u) != (uint16_t)'b' ||
                             (zsd_le16(e + 2u + ((name_rem - 2u) << 1)) | 0x20u) != (uint16_t)'i' ||
                             (zsd_le16(e + 2u + ((name_rem - 1u) << 1)) | 0x20u) != (uint16_t)'n')) {
                            state = 0u;
                            continue;
                        }
                    }
                }
                for (uint32_t i = 0u; i < 15u && name_rem > 0u; i++, name_rem--) {
                    uint16_t ch = zsd_le16(e + 2u + (i << 1));
                    name_pos = zsd_utf16_append_utf8(name_utf8, name_pos, (int)sizeof(name_utf8), ch);
                }
                sec_rem--;
                if (name_rem == 0u) {
                    state = 0u;
                    if (find_dir) {
                        if (zsd_streq_ci(name_utf8, find_dir)) {
                            dir_out->cluster = first_clu;
                            dir_out->bytes = (uint32_t)valid_len;
                            dir_out->no_fat_chain = (uint8_t)no_chain;
                            ret = 1;
                            goto out;
                        }
                    } else {
                        zsd_add_blk_pack(ctx, name_utf8, first_clu, (uint32_t)valid_len,
                                         (uint8_t)no_chain);
                        if (ctx->pack_count >= ZVC_MAX_PACKS) { ret = 1; goto out; }
                    }
                } else if (sec_rem == 0u) {
                    state = 0u;
                }
            } else {
                state = 0u;
            }
        }
    }
out:
    zsd_dir_io_free(&dio);
    return ret;
}

static void zsd_build_fs_path(char *dst, int cap, uint8_t dir_idx, const char *name) {
    int p = 0;
    const char *dir = ZSD_MOUNT_DIRS[dir_idx & 3u];
    while (*dir && p < cap - 2) dst[p++] = *dir++;
    dst[p++] = '/';
    while (*name && p < cap - 1) dst[p++] = *name++;
    dst[p] = '\0';
}

__attribute__((noinline))
static void zsd_scan_mounted_dir(struct zvc_sd_ctx *ctx, uint8_t dir_idx) {
    int dfd = (int)zsd_sc3(ZSD_NR_OPEN, (long)(uintptr_t)ZSD_MOUNT_DIRS[dir_idx],
                           ZSD_O_RDONLY | ZSD_O_DIRECTORY | ZSD_O_NONBLOCK, 0);
    if (dfd < 0) return;

    for (;;) {
        long nread = zsd_sc3(ZSD_NR_GETDENTS64, dfd, (long)(uintptr_t)ctx->dent_buf,
                             (long)sizeof(ctx->dent_buf));
        if (nread <= 0) break;
        long pos = 0;
        while (pos < nread && ctx->pack_count < ZVC_MAX_PACKS) {
            const uint8_t *de = ctx->dent_buf + pos;
            uint16_t reclen = zsd_le16(de + 16);
            if (reclen < 20u || pos + (long)reclen > nread) break;
            uint8_t dtype = de[18];
            const char *dname = (const char *)(de + 19);
            pos += (long)reclen;
            if (dtype == 4u || dname[0] == '.' || !zsd_ends_with_bin(dname)) continue;

            char fpath[96];
            zsd_build_fs_path(fpath, (int)sizeof(fpath), dir_idx, dname);
            int ffd = (int)zsd_sc3(ZSD_NR_OPEN, (long)(uintptr_t)fpath,
                                   ZSD_O_RDONLY | ZSD_O_NONBLOCK | ZSD_O_NOFOLLOW, 0);
            if (ffd < 0) continue;
            uint8_t hdr[ZVC_BUNDLE_HDR_BYTES];
            int hok = (zsd_read_exact(ffd, hdr, ZVC_BUNDLE_HDR_BYTES) == 0);
            (void)zsd_sc1(ZSD_NR_CLOSE, ffd);
            if (!hok || !zsd_eq_bytes(hdr, "ZVLOOK01", 8u)) continue;
            uint32_t ver = zsd_le32(hdr + 8);
            uint32_t cnt = zsd_le32(hdr + 12);
            uint32_t rsz = zsd_le32(hdr + 16);
            if (ver != 1u || cnt < 1u || cnt > ZVC_BUNDLE_MAX_SLOTS || rsz != ZVC_BUNDLE_REC_BYTES) {
                continue;
            }
            struct zvc_pack_entry *pe = &ctx->packs[ctx->pack_count++];
            zsd_zero(pe, sizeof(*pe));
            (void)zsd_utf8_copy(pe->name, ZVC_PACK_NAME_CAP, dname);
            pe->src_kind = ZSD_SRC_FS;
            pe->dir_idx = dir_idx;
            pe->bytes = ZVC_BUNDLE_HDR_BYTES + cnt * ZVC_BUNDLE_REC_BYTES + 4u;
        }
    }
    (void)zsd_sc1(ZSD_NR_CLOSE, dfd);
}

static void zsd_record_diag(struct zvc_sd_ctx *ctx, uint32_t code) {
    if (ctx->diag_code == 0u || (ctx->diag_code & 0x00ffffffu) == 0x00010002u) {
        ctx->diag_code = code;
    }
}

static uint32_t zsd_fnv1a_step(uint32_t h, const uint8_t *buf, uint32_t len) {
    for (uint32_t i = 0u; i < len; i++) {
        h ^= (uint32_t)buf[i];
        h *= 16777619u;
    }
    return h;
}

static uint32_t zsd_parse_maps_line(const char *line, const char *suffix) {
    uint32_t start = 0u;
    int i = 0;
    while (i < 8) {
        char c = line[i++];
        uint32_t d;
        if (c >= '0' && c <= '9') d = (uint32_t)(c - '0');
        else if (c >= 'a' && c <= 'f') d = (uint32_t)(c - 'a' + 10);
        else if (c >= 'A' && c <= 'F') d = (uint32_t)(c - 'A' + 10);
        else return 0u;
        start = (start << 4) | d;
    }
    if (line[i++] != '-') return 0u;
    while (line[i] && line[i] != ' ') i++;
    if (line[i] != ' ') return 0u;
    i++;
    /* Expect r-xp and file offset 00000000 */
    if (line[i] != 'r' || line[i + 2] != 'x') return 0u;
    while (line[i] && line[i] != ' ') i++;
    if (line[i] != ' ') return 0u;
    i++;
    if (!zsd_eq_bytes(line + i, "00000000 ", 9u)) return 0u;

    int llen = 0;
    while (line[llen]) llen++;
    int slen = 0;
    while (suffix[slen]) slen++;
    if (llen <= slen) return 0u;
    if (line[llen - slen - 1] != ' ' && line[llen - slen - 1] != '\t') return 0u;
    return zsd_eq_bytes(line + llen - slen, suffix, (uint32_t)slen) ? start : 0u;
}

static uint32_t zsd_find_lib_base(const char *suffix, uint8_t *page_buf) {
    int fd = (int)zsd_sc3(ZSD_NR_OPEN, (long)(uintptr_t)"/proc/self/maps",
                          ZSD_O_RDONLY | ZSD_O_NOFOLLOW, 0);
    if (fd < 0) return 0u;
    char *line = (char *)(page_buf + 512u);
    int lp = 0;
    uint32_t found = 0u;
    while (!found) {
        long n = zsd_sc3(ZSD_NR_READ, fd, (long)(uintptr_t)page_buf, 512);
        if (n == -4 || n == -11) continue;
        if (n <= 0) break;
        for (long i = 0; i < n && !found; i++) {
            char ch = (char)page_buf[i];
            if (ch == '\n') {
                line[lp] = '\0';
                found = zsd_parse_maps_line(line, suffix);
                lp = 0;
            } else if (lp < 254) {
                line[lp++] = ch;
            }
        }
    }
    (void)zsd_sc1(ZSD_NR_CLOSE, fd);
    return found;
}

static int zsd_same_code(uint32_t addr, const uint8_t *sig, uint32_t n) {
    const volatile uint8_t *p = (const volatile uint8_t *)(uintptr_t)(addr & ~1u);
    for (uint32_t i = 0u; i < n; i++) {
        if (p[i] != sig[i]) return 0;
    }
    return 1;
}

__attribute__((noinline))
static int zsd_fsys_resolve(struct zvc_fsys_api *api) {
    if (api->base && api->open && api->read && api->close &&
        api->find_first && api->find_next && api->get_mounts) {
        return 0;
    }
    zsd_zero(api, sizeof(*api));

    uint8_t *page = (uint8_t *)zsd_mmap_anon(4096u);
    if (!page) return -5;

    int fd = (int)zsd_sc3(ZSD_NR_OPEN, (long)(uintptr_t)ZSD_FSYS_PATH,
                          ZSD_O_RDONLY | ZSD_O_NOFOLLOW, 0);
    if (fd < 0) {
        zsd_munmap_anon(page, 4096u);
        return -1;
    }
    uint64_t fsz = 0u;
    if (zsd_sc5(ZSD_NR_LLSEEK, fd, 0, 0, (long)(uintptr_t)&fsz, 2 /* SEEK_END */) < 0 ||
        fsz != (uint64_t)ZSD_FSYS_FILE_LEN ||
        zsd_sc5(ZSD_NR_LLSEEK, fd, 0, 0, (long)(uintptr_t)&fsz, 0 /* SEEK_SET */) < 0) {
        (void)zsd_sc1(ZSD_NR_CLOSE, fd);
        zsd_munmap_anon(page, 4096u);
        return -1;
    }
    int rrc = zsd_read_exact(fd, page, 4096u);
    (void)zsd_sc1(ZSD_NR_CLOSE, fd);
    if (rrc != 0 || zsd_fnv1a_step(2166136261u, page, 4096u) != ZSD_FSYS_FNV4096) {
        zsd_munmap_anon(page, 4096u);
        return -2;
    }

    uint32_t base = zsd_find_lib_base(ZSD_FSYS_PATH, page);
    zsd_munmap_anon(page, 4096u);
    if (!base) return -3;

    static const uint8_t SIG_GET_MOUNTS[8] = {0x26, 0x49, 0x01, 0x20, 0xf8, 0xb5, 0x79, 0x44};
    static const uint8_t SIG_CLOSE[8]      = {0x2c, 0x49, 0xf0, 0xb5, 0x04, 0x46, 0x83, 0xb0};
    static const uint8_t SIG_READ[8]       = {0x2d, 0xe9, 0xf0, 0x4f, 0x0e, 0x46, 0x7f, 0x49};
    static const uint8_t SIG_FIND_FIRST[8] = {0x2d, 0xe9, 0xf0, 0x43, 0x88, 0x46, 0xad, 0xf5};
    static const uint8_t SIG_FIND_NEXT[8]  = {0x54, 0x49, 0x2d, 0xe9, 0xf8, 0x43, 0x04, 0x46};
    static const uint8_t SIG_OPEN[8]       = {0x2d, 0xe9, 0xf0, 0x43, 0x0d, 0x46, 0x39, 0x49};

    if (!zsd_same_code(base + ZSD_FSYS_OFF_GET_MOUNTS, SIG_GET_MOUNTS, 8u) ||
        !zsd_same_code(base + ZSD_FSYS_OFF_CLOSE,      SIG_CLOSE,      8u) ||
        !zsd_same_code(base + ZSD_FSYS_OFF_READ,       SIG_READ,       8u) ||
        !zsd_same_code(base + ZSD_FSYS_OFF_FIND_FIRST, SIG_FIND_FIRST, 8u) ||
        !zsd_same_code(base + ZSD_FSYS_OFF_FIND_NEXT,  SIG_FIND_NEXT,  8u) ||
        !zsd_same_code(base + ZSD_FSYS_OFF_OPEN,       SIG_OPEN,       8u)) {
        return -4;
    }

    api->base       = base;
    api->get_mounts = (zsd_fsys_get_mounts_fn)(uintptr_t)((base + ZSD_FSYS_OFF_GET_MOUNTS) | 1u);
    api->close      = (zsd_fsys_close_fn)     (uintptr_t)((base + ZSD_FSYS_OFF_CLOSE)      | 1u);
    api->read       = (zsd_fsys_read_fn)      (uintptr_t)((base + ZSD_FSYS_OFF_READ)       | 1u);
    api->find_first = (zsd_fsys_find_first_fn)(uintptr_t)((base + ZSD_FSYS_OFF_FIND_FIRST) | 1u);
    api->find_next  = (zsd_fsys_find_next_fn) (uintptr_t)((base + ZSD_FSYS_OFF_FIND_NEXT)  | 1u);
    api->open       = (zsd_fsys_open_fn)      (uintptr_t)((base + ZSD_FSYS_OFF_OPEN)       | 1u);
    return 0;
}

static void zsd_build_fsys_path(char *dst, int cap, char drv, const char *name) {
    int p = 0;
    if (p < cap - 7) {
        dst[p++] = drv;
        dst[p++] = ':';
        dst[p++] = '/';
        dst[p++] = 'Z';
        dst[p++] = 'V';
        dst[p++] = 'C';
        dst[p++] = '/';
    }
    while (*name && p < cap - 1) dst[p++] = *name++;
    dst[p] = '\0';
}

__attribute__((noinline))
static int zsd_scan_fsys(struct zvc_sd_ctx *ctx) {
    int res_rc = zsd_fsys_resolve(&ctx->fsys);
    if (res_rc != 0) {
        ctx->diag_code = 0xD0000000u | (uint32_t)(-res_rc);
        return -1;
    }

    uint32_t mask = ctx->fsys.get_mounts();
    if ((mask & 0x03u) == 0u) {
        ctx->diag_code = 0xE1000000u | (mask & 0xffu);
        return 0;
    }

    uint8_t *dta = (uint8_t *)zsd_mmap_anon(4096u);
    if (!dta) {
        ctx->diag_code = 0xE10000FFu;
        return 0;
    }

    uint32_t last_ff_rc = 0u;
    for (int di = 0; di < 2 && ctx->pack_count == 0; di++) {
        if (!(mask & (1u << di))) continue;
        char drv = (char)('A' + di);
        char pat[16];
        zsd_build_fsys_path(pat, (int)sizeof(pat), drv, "*");
        int rc = ctx->fsys.find_first(pat, 0x80u, dta);
        if (rc != 0) {
            last_ff_rc = (uint32_t)rc;
            zsd_build_fsys_path(pat, (int)sizeof(pat), drv, "*.*");
            rc = ctx->fsys.find_first(pat, 0x80u, dta);
            if (rc != 0) last_ff_rc = (uint32_t)rc;
        }
        int iters = 0;
        while (rc == 0 && ctx->pack_count < ZVC_MAX_PACKS && iters < 256) {
            iters++;
            uint32_t disp_addr = zsd_le32(dta + 0x00u);
            const char *s83 = (const char *)(dta + 0x4a2u);
            const char *disp = s83;
            uint32_t dta_base = (uint32_t)(uintptr_t)dta;
            if (disp_addr >= dta_base && disp_addr < dta_base + ZSD_FSYS_DTA_BYTES) {
                const char *cand = (const char *)(uintptr_t)disp_addr;
                if (cand[0]) disp = cand;
            }
            uint32_t sz_lo = zsd_le32(dta + 0x08u);
            uint32_t sz_hi = zsd_le32(dta + 0x0cu);
            uint8_t attr = dta[0x26u];

            if (!(attr & 0x1Eu) && sz_hi == 0u &&
                sz_lo >= ZVC_BUNDLE_MIN_BYTES && sz_lo <= ZVC_BUNDLE_MAX_BYTES &&
                disp[0] && disp[0] != '.' && zsd_ends_with_bin(disp)) {
                struct zvc_pack_entry *pe = &ctx->packs[ctx->pack_count++];
                zsd_zero(pe, sizeof(*pe));
                (void)zsd_utf8_copy(pe->name, ZVC_PACK_NAME_CAP, disp);
                if (s83[0]) {
                    int k = 0;
                    while (s83[k] && k < 15) { pe->short_name[k] = s83[k]; k++; }
                    pe->short_name[k] = '\0';
                }
                pe->src_kind = ZSD_SRC_FSYS;
                pe->dir_idx = (uint8_t)drv;
                pe->bytes = sz_lo;
            }
            rc = ctx->fsys.find_next(dta);
        }
    }
    zsd_munmap_anon(dta, 4096u);

    if (ctx->pack_count > 0) {
        ctx->diag_code = 0xE4000000u | ((uint32_t)ctx->pack_count & 0xffffu);
        return ctx->pack_count;
    }
    ctx->diag_code = last_ff_rc ? (0xE2000000u | (last_ff_rc & 0x00ffffffu)) : 0xE3000000u;
    return 0;
}

__attribute__((noinline))
static int zvc_sd_scan(struct zvc_sd_ctx *ctx) {
    zsd_zero(ctx, sizeof(*ctx));
    ctx->blk_dev_idx = -1;

    for (uint8_t d = 0u; d < 4u; d++) {
        zsd_scan_mounted_dir(ctx, d);
        if (ctx->pack_count > 0) {
            ctx->diag_code = (0xF0u << 24) | ((uint32_t)d << 16) | (uint32_t)ctx->pack_count;
            return ctx->pack_count;
        }
    }

    int fsys_rc = zsd_scan_fsys(ctx);
    if (fsys_rc >= 0) {
        /* libInfraFsys.so resolved & verified (E1/E2/E3/E4): return immediately.
         * Never fall through to raw /dev/mmca* opens while im.elf/PrFILE/mmc_drv owns SD. */
        return ctx->pack_count;
    }
    ctx->diag_code = 0u;

    for (int d = 0; d < 4; d++) {
        int fd = (int)zsd_sc3(ZSD_NR_OPEN, (long)(uintptr_t)ZSD_BLK_DEVS[d],
                              ZSD_O_RDONLY | ZSD_O_NOFOLLOW | ZSD_O_LARGEFILE, 0);
        if (fd < 0) {
            zsd_record_diag(ctx, ((uint32_t)d << 24) | 0x010000u | ((uint32_t)(-fd) & 0xffffu));
            continue;
        }
        ctx->blk_dev_idx = d;
        ctx->last_io_err = 0;
        int prc = zsd_parse_fs(fd, ctx);
        if (prc == 0) {
            struct zvc_pack_entry zvc_dir;
            zsd_zero(&zvc_dir, sizeof(zvc_dir));
            int found = ctx->fs.is_exfat
                            ? zsd_scan_exfat_dir(fd, ctx, ctx->fs.root_cluster, 0u, "ZVC", &zvc_dir)
                            : zsd_scan_fat32_dir(fd, ctx, ctx->fs.root_cluster, "ZVC", &zvc_dir);
            if (found == 1) {
                if (ctx->fs.is_exfat) {
                    (void)zsd_scan_exfat_dir(fd, ctx, zvc_dir.cluster, zvc_dir.no_fat_chain, 0, 0);
                } else {
                    (void)zsd_scan_fat32_dir(fd, ctx, zvc_dir.cluster, 0, 0);
                }
                ctx->diag_code = ((uint32_t)d << 24) | 0x040000u | ((uint32_t)ctx->pack_count & 0xffffu);
                (void)zsd_sc1(ZSD_NR_CLOSE, fd);
                return ctx->pack_count;
            }
            uint32_t sub = (found < 0 ? 0x8000u : 0u) | ((uint32_t)(-ctx->last_io_err) & 0x0fffu);
            zsd_record_diag(ctx, ((uint32_t)d << 24) | 0x030000u | sub);
        } else {
            uint32_t sub = (uint32_t)(-prc) & 0xffffu;
            zsd_record_diag(ctx, ((uint32_t)d << 24) | 0x020000u | sub);
        }
        (void)zsd_sc1(ZSD_NR_CLOSE, fd);
    }
    return ctx->pack_count;
}

__attribute__((noinline))
static int zvc_sd_read_pack(struct zvc_sd_ctx *ctx, int idx,
                            uint8_t *out_buf, uint32_t max_bytes, uint32_t *out_len) {
    if (idx < 0 || idx >= ctx->pack_count || !out_buf || !out_len) return ZSD_ERR_IO;
    const struct zvc_pack_entry *pe = &ctx->packs[idx];
    if (pe->bytes < ZVC_BUNDLE_MIN_BYTES || pe->bytes > max_bytes || pe->bytes > ZVC_BUNDLE_MAX_BYTES) {
        return ZSD_ERR_SIZE;
    }

    if (pe->src_kind == ZSD_SRC_FS) {
        char fpath[96];
        zsd_build_fs_path(fpath, (int)sizeof(fpath), pe->dir_idx, pe->name);
        int fd = (int)zsd_sc3(ZSD_NR_OPEN, (long)(uintptr_t)fpath,
                              ZSD_O_RDONLY | ZSD_O_NONBLOCK | ZSD_O_NOFOLLOW, 0);
        if (fd < 0) return ZSD_ERR_IO;
        int rc = zsd_read_exact(fd, out_buf, pe->bytes);
        (void)zsd_sc1(ZSD_NR_CLOSE, fd);
        if (rc != 0) return ZSD_ERR_IO;
        *out_len = pe->bytes;
        return 0;
    }

    if (pe->src_kind == ZSD_SRC_FSYS) {
        if (zsd_fsys_resolve(&ctx->fsys) != 0) return ZSD_ERR_IO;
        char fpath[64];
        uint32_t fh = 0u;
        zsd_build_fsys_path(fpath, (int)sizeof(fpath), (char)pe->dir_idx, pe->name);
        int orc = ctx->fsys.open(fpath, &fh, 1 /* read-only */);
        if (orc != 0 && pe->short_name[0]) {
            zsd_build_fsys_path(fpath, (int)sizeof(fpath), (char)pe->dir_idx, pe->short_name);
            orc = ctx->fsys.open(fpath, &fh, 1 /* read-only */);
        }
        if (orc != 0) return ZSD_ERR_IO;
        uint32_t got = 0u;
        int rerr = 0;
        while (got < pe->bytes) {
            int n = ctx->fsys.read((int)fh, out_buf + got, (int32_t)(pe->bytes - got));
            if (n <= 0) {
                rerr = ZSD_ERR_IO;
                break;
            }
            got += (uint32_t)n;
        }
        (void)ctx->fsys.close((int)fh);
        if (rerr != 0) return rerr;
        *out_len = pe->bytes;
        return 0;
    }

    if (pe->src_kind != ZSD_SRC_BLK_FAT32 && pe->src_kind != ZSD_SRC_BLK_EXFAT) {
        return ZSD_ERR_IO;
    }
    int fd = (int)zsd_sc3(ZSD_NR_OPEN, (long)(uintptr_t)ZSD_BLK_DEVS[pe->dir_idx & 3u],
                          ZSD_O_RDONLY | ZSD_O_NOFOLLOW | ZSD_O_LARGEFILE, 0);
    if (fd < 0) return ZSD_ERR_IO;

    uint32_t clu = pe->cluster;
    uint32_t rem = pe->bytes;
    uint32_t pos = 0u;
    uint32_t clusters_seen = 0u;
    int err = 0;

    while (rem > 0u) {
        if (!zsd_valid_cluster(&ctx->fs, clu) || ++clusters_seen > 512u) {
            err = ZSD_ERR_IO;
            break;
        }
        uint32_t cur_lba = zsd_cluster_lba(&ctx->fs, clu);
        uint32_t sec_left = ctx->fs.spc;
        while (sec_left > 0u && rem > 0u) {
            uint32_t chunk_secs = (sec_left < 8u) ? sec_left : 8u;
            uint32_t chunk_bytes = chunk_secs << 9;
            if (rem >= chunk_bytes) {
                if (zsd_read_sectors(fd, out_buf + pos, ctx->fs.part_lba,
                                     cur_lba, chunk_secs, ctx->fs.total_sectors) != 0) {
                    err = ZSD_ERR_IO;
                    break;
                }
                pos += chunk_bytes;
                rem -= chunk_bytes;
                cur_lba += chunk_secs;
                sec_left -= chunk_secs;
            } else {
                if (zsd_read_sectors(fd, ctx->sec_buf, ctx->fs.part_lba,
                                     cur_lba, 1u, ctx->fs.total_sectors) != 0) {
                    err = ZSD_ERR_IO;
                    break;
                }
                uint32_t take = (rem < ZSD_SECTOR) ? rem : ZSD_SECTOR;
                zsd_copy(out_buf + pos, ctx->sec_buf, take);
                pos += take;
                rem -= take;
                cur_lba += 1u;
                sec_left -= 1u;
            }
        }
        if (err || rem == 0u) break;
        if (pe->no_fat_chain) clu++;
        else if (zsd_next_cluster(fd, ctx, &clu) != 0) {
            err = ZSD_ERR_IO;
            break;
        }
    }
    (void)zsd_sc1(ZSD_NR_CLOSE, fd);
    if (err != 0) return err;
    *out_len = pe->bytes;
    return 0;
}

__attribute__((noinline))
static int zvc_bundle_validate(const uint8_t *buf, uint32_t len,
                               uint32_t *out_count, uint32_t *out_crc) {
    if (!buf || len < ZVC_BUNDLE_MIN_BYTES || len > ZVC_BUNDLE_MAX_BYTES) return ZSD_ERR_SIZE;
    if (!zsd_eq_bytes(buf, "ZVLOOK01", 8u)) return ZSD_ERR_MAGIC;
    uint32_t ver = zsd_le32(buf + 8);
    uint32_t cnt = zsd_le32(buf + 12);
    uint32_t rsz = zsd_le32(buf + 16);
    if (ver != 1u || cnt < 1u || cnt > ZVC_BUNDLE_MAX_SLOTS || rsz != ZVC_BUNDLE_REC_BYTES) {
        return ZSD_ERR_COUNT;
    }
    uint32_t body_len = ZVC_BUNDLE_HDR_BYTES + cnt * ZVC_BUNDLE_REC_BYTES;
    if (len != body_len + 4u) return ZSD_ERR_SIZE;

    uint32_t stored_fcrc = zsd_le32(buf + body_len);
    uint32_t calc_fcrc = zvc_crc32(buf, body_len);
    if (stored_fcrc != calc_fcrc) return ZSD_ERR_CRC_FILE;

    for (uint32_t i = 0u; i < cnt; i++) {
        const uint8_t *rec = buf + ZVC_BUNDLE_HDR_BYTES + i * ZVC_BUNDLE_REC_BYTES;
        uint32_t stored_rcrc = zsd_le32(rec + ZVC_BUNDLE_REC_BYTES - 4u);
        uint32_t calc_rcrc = zvc_crc32(rec, ZVC_BUNDLE_REC_BYTES - 4u);
        if (stored_rcrc != calc_rcrc) return ZSD_ERR_CRC_REC;
        if (rec[0] == 0u) return ZSD_ERR_RANGE;
        for (uint32_t j = 0u; j < i; j++) {
            const uint8_t *prev = buf + ZVC_BUNDLE_HDR_BYTES + j * ZVC_BUNDLE_REC_BYTES;
            if (zsd_eq_bytes(rec, prev, 32u)) return ZSD_ERR_DUP_ID;
        }
        uint32_t has_grid = zsd_le32(rec + 100);
        if (has_grid > 1u) return ZSD_ERR_RANGE;
        for (uint32_t m = 0u; m < 9u; m++) {
            int16_t v = (int16_t)zsd_le16(rec + 112u + (m << 1));
            if (v < -4096 || v > 4096) return ZSD_ERR_RANGE;
        }
        for (uint32_t c = 0u; c < 4u; c++) {
            int16_t v = (int16_t)zsd_le16(rec + 132u + (c << 1));
            if (v < -256 || v > 255) return ZSD_ERR_RANGE;
        }
        for (uint32_t c = 4u; c < 8u; c++) {
            int16_t v = (int16_t)zsd_le16(rec + 132u + (c << 1));
            if (v < 0 || v > 255) return ZSD_ERR_RANGE;
        }
        for (uint32_t g = 0u; g < 96u; g++) {
            uint32_t gv = zsd_le32(rec + 148u + (g << 2));
            if (gv >= 1024u) return ZSD_ERR_RANGE;
        }
        for (uint32_t q = 0u; q < 405u; q++) {
            uint32_t qv = zsd_le32(rec + 532u + (q << 2));
            if ((qv & ~0x007f7f7fu) != 0u) return ZSD_ERR_RANGE;
        }
    }

    *out_count = cnt;
    *out_crc = stored_fcrc;
    return 0;
}

__attribute__((noinline))
static void zvc_bundle_build_pkt(const uint8_t *rec, uint32_t slot_idx, uint8_t *pkt2048) {
    /* pkt[0:4] = slot_idx, pkt[4:8] = has_grid, pkt[8:26] = matrix[9],
     * pkt[26:42] = chroma[8], pkt[42:44] = 0, pkt[44:428] = gamma[96], pkt[428:2048] = grid[405]. */
    pkt2048[0] = (uint8_t)(slot_idx & 0xffu);
    pkt2048[1] = (uint8_t)((slot_idx >> 8) & 0xffu);
    pkt2048[2] = (uint8_t)((slot_idx >> 16) & 0xffu);
    pkt2048[3] = (uint8_t)((slot_idx >> 24) & 0xffu);
    zsd_copy(pkt2048 + 4u, rec + 100u, 4u);
    zsd_copy(pkt2048 + 8u, rec + 112u, 18u);
    zsd_copy(pkt2048 + 26u, rec + 132u, 16u);
    pkt2048[42] = 0u;
    pkt2048[43] = 0u;
    zsd_copy(pkt2048 + 44u, rec + 148u, 2004u);
}

#endif /* ZVC_SD_H */
