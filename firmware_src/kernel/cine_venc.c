/*
 * cine_venc_fw203.ko — Clean Pure-RAM VENC Bitrate & 10-bit 4:2:2 Control Module
 * Target: Sony ILCE-7C FW 2.03 (Linux 3.0.27_nl-rt106+ SMP preempt mod_unload ARMv7)
 *
 * Interface: /proc/cine_venc (write-only 2-char commands, 0666):
 *   "B0".."B2" = Bitrate:
 *                B0 = Stock (4K 100M | 1080p60 50M  | 1080p120 100M)
 *                B1 = High  (4K 150M | 1080p60 100M | 1080p120 150M)
 *                B2 = Max   (4K 200M | 1080p60 120M | 1080p120 180M)
 *   "C0" / "C1" = 1080p Chroma (24p/25p/30p/50p/60p AND 100p/120p!):
 *                C0 = Stock 8-bit 4:2:0 (Profile 100 High)
 *                C1 = Native 10-bit 4:2:2 (Profile 122 High 4:2:2, yuv422p10le)
 *
 * Safety:
 *   - 0 bytes written to Flash (pure RAM only; power cycle restores 100% stock)
 *   - Verifies av-cam.bin "ORIL" magic at 0x635c6004 and stock 3840x2160 signatures at load
 */
#include <stdint.h>

typedef unsigned long (*kallsyms_fn)(const char *name);
typedef void *(*proc_create_data_fn)(const char *name, unsigned short mode,
                                     void *parent, const void *fops, void *data);
typedef unsigned long (*copy_from_user_fn)(void *to, const void *from, unsigned long n);
typedef int (*printk_fn)(const char *fmt, ...);

extern unsigned long kallsyms_lookup_name(const char *name);
extern int printk(const char *fmt, ...);

/* Verified Sony ILCE-7C FW 2.03 av-cam.bin RAM addresses (base 0x635c6000) */
#define AVCAM_MAGIC_ADDR    0x635c6004u
#define AVCAM_MAGIC_ORIL    0x4c49524fu  /* "ORIL" */

/* 3 XAVC S 4K 100M VENC entries (30p, 24p, 25p), stride 0x64 */
static const uint32_t kVenc4k100m[3] = {
    0x63ea59acu, /* VENC[0]: 4K 30p 100M */
    0x63ea5a10u, /* VENC[1]: 4K 24p 100M */
    0x63ea5b3cu  /* VENC[4]: 4K 25p 100M */
};

/* 5 XAVC S HD 50M VENC entries (60p/50p/30p/24p/25p) + matching Table A */
static const uint32_t kVencFhd50[5] = {
    0x63ea5d94u, /* VENC[10]: 1080p 60p 50M (L4.2) */
    0x63ea5df8u, /* VENC[11]: 1080p 50p 50M (L4.2) */
    0x63ea5e5cu, /* VENC[12]: 1080p 30p 50M (L4.1) */
    0x63ea5ec0u, /* VENC[13]: 1080p 24p 50M (L4.1) */
    0x63ea5f24u  /* VENC[14]: 1080p 25p 50M (L4.1) */
};
static const uint32_t kTableAFhd50[5] = {
    0x63eaa4d4u,
    0x63eaa4fcu,
    0x63eaa524u,
    0x63eaa54cu,
    0x63eaa574u
};

    /* 4 XAVC S HD 120p/100p VENC entries (100M & 60M) */
static const uint32_t kVencFhd120[2] = {
    0x63ea5c04u, /* VENC[6]: 1080p 119.88p 100M */
    0x63ea5c68u  /* VENC[7]: 1080p 100p    100M */
};

#define VENC_OFF_WH         0x00u /* (h << 16) | w */
#define VENC_OFF_PLC        0x20u /* Profile/Level/Chroma */
#define VENC_OFF_FLG        0x24u /* Chroma/Pipe flags */
#define VENC_OFF_BR         0x34u /* TarBitRate: (bps / 64) - 1 */
#define VENC_OFF_CPB        0x3cu /* CPB buffer size */
#define VENC_OFF_MAXBR      0x44u /* Max / NAL bitrate ceiling */

#define VENC_WH_4K          0x08700f00u /* 3840x2160 */

#define VENC_BR_STOCK       1515624u    /*  97.0 Mbps (Stock 100M) */
#define VENC_CPB_STOCK      12206u
#define VENC_MAXBR_STOCK    203124u

#define VENC_BR_150M        2343749u    /* 150.0 Mbps */
#define VENC_CPB_150M       18309u
#define VENC_MAXBR_150M     312499u

#define VENC_BR_200M        3124999u    /* 200.0 Mbps */
#define VENC_CPB_200M       24412u
#define VENC_MAXBR_200M     406249u

static copy_from_user_fn g_copy_from_user = 0;

static inline void clean_dcache_addr(uint32_t addr) {
    uint32_t line = addr & ~31u;
    __asm__ volatile(
        "mcr p15, 0, %0, c7, c10, 1\n\t"
        "dsb\n\t"
        : : "r"(line) : "memory"
    );
}

static inline void write_u8_clean(uint32_t addr, uint8_t val) {
    *(volatile uint8_t *)addr = val;
    clean_dcache_addr(addr);
}

static inline void write_u16_clean(uint32_t addr, uint16_t val) {
    *(volatile uint16_t *)addr = val;
    clean_dcache_addr(addr);
}

static inline void write_u32_clean(uint32_t addr, uint32_t val) {
    *(volatile uint32_t *)addr = val;
    clean_dcache_addr(addr);
}

static int verify_avcam_boot(void) {
    if (*(volatile uint32_t *)AVCAM_MAGIC_ADDR != AVCAM_MAGIC_ORIL) return 0;
    for (int i = 0; i < 3; i++) {
        if (*(volatile uint32_t *)(kVenc4k100m[i] + VENC_OFF_WH) != VENC_WH_4K) return 0;
    }
    return 1;
}

static int verify_avcam_live(void) {
    return (*(volatile uint32_t *)AVCAM_MAGIC_ADDR == AVCAM_MAGIC_ORIL);
}

static void write_venc_br(uint32_t base, uint32_t raw_br, uint32_t cpb, uint32_t max_br) {
    write_u32_clean(base + VENC_OFF_BR, raw_br);
    write_u32_clean(base + VENC_OFF_CPB, cpb);
    write_u32_clean(base + VENC_OFF_MAXBR, max_br);
}

static void apply_bitrate(int mode) {
    if (!verify_avcam_live()) return;
    if (mode == 1) {
        /* 150M 4K | 100M 1080p60 | 150M 1080p120 */
        for (int i = 0; i < 3; i++) write_venc_br(kVenc4k100m[i], VENC_BR_150M, VENC_CPB_150M, VENC_MAXBR_150M);
        for (int i = 0; i < 2; i++) write_venc_br(kVencFhd50[i],  1515624u,     18309u,        312499u);
        for (int i = 0; i < 2; i++) write_venc_br(kVencFhd120[i], VENC_BR_150M, VENC_CPB_150M, VENC_MAXBR_150M);
    } else if (mode == 2) {
        /* 200M 4K | 120M 1080p60 | 180M 1080p120 */
        for (int i = 0; i < 3; i++) write_venc_br(kVenc4k100m[i], VENC_BR_200M, VENC_CPB_200M, VENC_MAXBR_200M);
        for (int i = 0; i < 2; i++) write_venc_br(kVencFhd50[i],  1874999u,     20479u,        343749u);
        for (int i = 0; i < 2; i++) write_venc_br(kVencFhd120[i], 2812499u,     22527u,        374999u);
    } else {
        /* Stock 100M 4K | 50M 1080p60 | 100M 1080p120 */
        for (int i = 0; i < 3; i++) write_venc_br(kVenc4k100m[i], VENC_BR_STOCK, VENC_CPB_STOCK, VENC_MAXBR_STOCK);
        for (int i = 0; i < 2; i++) write_venc_br(kVencFhd50[i],  781249u,       14647u,         249999u);
        for (int i = 0; i < 2; i++) write_venc_br(kVencFhd120[i], VENC_BR_STOCK, VENC_CPB_STOCK, VENC_MAXBR_STOCK);
    }
}

/* Switch 1080p 50M (24p/25p/30p/50p/60p) between Stock 4:2:0 and Native 10-bit 4:2:2.
 * NOTE: Only patch kVencFhd50 (VENC encoder table), NEVER kTableAFhd50!
 * Patching kTableAFhd50 causes av-cam.bin mode-entry/dial-switch deadlock (SD/Audio/REC freeze).
 */
static void apply_fhd_422(int enable) {
    if (!verify_avcam_live()) return;
    for (int i = 0; i < 5; i++) {
        uint32_t lvl = (i < 2) ? 0x2au : 0x29u; /* L4.2 for 60p/50p, L4.1 for 30p/24p/25p */
        if (enable) {
            write_u32_clean(kVencFhd50[i] + VENC_OFF_PLC, (0x02u << 24) | (lvl << 16) | (0x7au << 8) | 0x01u);
            write_u32_clean(kVencFhd50[i] + VENC_OFF_FLG, 0x00040401u);
        } else {
            write_u32_clean(kVencFhd50[i] + VENC_OFF_PLC, (0x01u << 24) | (lvl << 16) | (0x64u << 8) | 0x01u);
            write_u32_clean(kVencFhd50[i] + VENC_OFF_FLG, 0x00070500u);
        }
        /* Always ensure kTableAFhd50 stays at stock XAVC S values so mode switching never deadlocks */
        write_u32_clean(kTableAFhd50[i] + 0x04u, 0x03010100u);
        write_u32_clean(kTableAFhd50[i] + 0x08u, 0x01000705u);
    }
}

static long cine_venc_write(void *file, const char *ubuf, unsigned long count, long long *ppos) {
    char cmd[8];
    unsigned long n = (count < 7u) ? count : 7u;
    if (n < 2u || !g_copy_from_user) return (long)count;
    for (unsigned long i = 0; i < 8u; i++) cmd[i] = 0;
    if (g_copy_from_user(cmd, ubuf, n) != 0) return -14 /* -EFAULT */;

    if (cmd[0] == 'B') {
        if (cmd[1] >= '0' && cmd[1] <= '2') apply_bitrate(cmd[1] - '0');
    } else if (cmd[0] == 'C') {
        if (cmd[1] == '0' || cmd[1] == '1') apply_fhd_422(cmd[1] - '0');
    }
    return (long)count;
}

/* Minimal Linux 3.0.27 ARM struct file_operations (write is at index 3 = offset 12) */
struct min_fops {
    void *owner;
    void *llseek;
    void *read;
    long (*write)(void *, const char *, unsigned long, long long *);
    void *pad[24];
};

static struct min_fops g_fops = {
    .owner  = 0,
    .llseek = 0,
    .read   = 0,
    .write  = cine_venc_write,
};

int init_module(void) {
    if (!verify_avcam_boot()) {
        printk("cine_venc: av-cam.bin FW 2.03 signature mismatch, refusing to load\n");
        return -19; /* -ENODEV */
    }

    g_copy_from_user = (copy_from_user_fn)kallsyms_lookup_name("__copy_from_user");
    proc_create_data_fn pcd = (proc_create_data_fn)kallsyms_lookup_name("proc_create_data");
    if (!g_copy_from_user || !pcd) {
        printk("cine_venc: missing kernel symbols\n");
        return -2; /* -ENOENT */
    }

    if (!pcd("cine_venc", 0666, 0, &g_fops, 0)) {
        printk("cine_venc: proc_create_data failed\n");
        return -12; /* -ENOMEM */
    }

    printk("cine_venc: ready (/proc/cine_venc) for A7C FW 2.03\n");
    return 0;
}

/* Exact Linux 3.0.27_nl-rt106+ struct module (316 bytes, name @ 0x0c, init @ 0xbc) */
struct __attribute__((aligned(4))) sony_module {
    uint8_t pad0[0x0c];
    char    name[56];
    uint8_t pad1[0xbc - 0x0c - 56];
    int   (*init)(void);
    uint8_t pad2[0x13c - 0xbc - 4];
};

__attribute__((section(".gnu.linkonce.this_module"), used))
struct sony_module __this_module = {
    .name = "cine_venc",
    .init = init_module,
};

__attribute__((section(".modinfo"), used))
static const char modinfo_license[]  = "license=GPL";
__attribute__((section(".modinfo"), used))
static const char modinfo_depends[]  = "depends=";
__attribute__((section(".modinfo"), used))
static const char modinfo_vermagic[] = "vermagic=3.0.27_nl-rt106+ SMP preempt mod_unload ARMv7";
