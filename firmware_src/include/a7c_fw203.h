/*
 * CineA7C v3 — Verified Sony ILCE-7C FW 2.03 (39119_08.2026013101) Hardware & ABI Header
 * Reference libObj.so base: 0x05d00000 (relocated automatically by SMOD v2 RLC1)
 */
#ifndef A7C_FW203_H
#define A7C_FW203_H

#include <stdint.h>
#include <stddef.h>

/* =========================================================================
 * 1. Verified libObj.so GPU Widget & WindowSystem Symbols (FW 2.03)
 * ========================================================================= */
#define LIBOBJ_REF_BASE     0x05d00000u
#define PLAYBACK_STATE_ADDR (LIBOBJ_REF_BASE + 0x013E90D0u) /* 0x0=LiveView, 0x100=Playback (FW 2.03) */
#define FN_EVMGR_SLOT       (LIBOBJ_REF_BASE + 0x0148d210u) /* FW 2.03 (-0x8 vs 2.02) */
#define FN_VIEW_MGR_SLOT    (LIBOBJ_REF_BASE + 0x0148d34cu) /* FW 2.03 (-0x8 vs 2.02) */

#define FN_WIDGET_CTOR      (LIBOBJ_REF_BASE + 0x006138a1u)
#define FN_PANEL_CTOR       (LIBOBJ_REF_BASE + 0x00164271u)
#define FN_LABEL_CTOR       (LIBOBJ_REF_BASE + 0x001159e1u)
#define FN_WIDGET_SET_LAYER (LIBOBJ_REF_BASE + 0x00613801u)
#define FN_WIDGET_SET_POS   (LIBOBJ_REF_BASE + 0x00613751u)
#define FN_WIDGET_SET_COLOR (LIBOBJ_REF_BASE + 0x00613789u)
#define FN_WIDGET_SET_SCALE (LIBOBJ_REF_BASE + 0x006137a5u)
#define FN_PANEL_SET_SIZE   (LIBOBJ_REF_BASE + 0x001646b3u)
#define FN_PANEL_SET_COLOR  (LIBOBJ_REF_BASE + 0x001641a9u)
#define FN_PANEL_SET_ESIZE  (LIBOBJ_REF_BASE + 0x00164697u)
#define FN_PANEL_SET_ECOLOR (LIBOBJ_REF_BASE + 0x00164173u)
#define FN_LABEL_SET_SIZE   (LIBOBJ_REF_BASE + 0x00116021u)
#define FN_LABEL_SET_TEXT   (LIBOBJ_REF_BASE + 0x0011556fu)
#define FN_LABEL_SET_HALIGN (LIBOBJ_REF_BASE + 0x001155ddu)
#define FN_LABEL_SET_VALIGN (LIBOBJ_REF_BASE + 0x0011572bu)
#define FN_LABEL_SET_FONT   (LIBOBJ_REF_BASE + 0x0011564fu)
#define FN_LAYER_SET_ACTIVE (LIBOBJ_REF_BASE + 0x00615423u)
#define FN_LAYER_SET_CLEAR  (LIBOBJ_REF_BASE + 0x0061544du)
#define FN_WGT_SET_ANIMATE  (LIBOBJ_REF_BASE + 0x0062cc49u)
#define FN_WGT_ON_ANIMATE   (LIBOBJ_REF_BASE + 0x0062c8ebu)
#define FN_LAYER_MOVE_LAST  (LIBOBJ_REF_BASE + 0x00627629u)
#define FN_ID_GEN           (LIBOBJ_REF_BASE + 0x0063cbfdu)
#define FN_WS_GET_INSTANCE  (LIBOBJ_REF_BASE + 0x00617025u)
#define FN_WS_CREATE_LAYER  (LIBOBJ_REF_BASE + 0x0061723du)
#define FN_WS_GET_LAYER     (LIBOBJ_REF_BASE + 0x00618d49u)
#define FN_WS_DESTROY_LAYER (LIBOBJ_REF_BASE + 0x00618d67u)
#define FN_LABEL_DTOR       (LIBOBJ_REF_BASE + 0x00116411u)
#define FN_PANEL_DTOR       (LIBOBJ_REF_BASE + 0x001641e1u)
#define FN_WIDGET_DTOR      (LIBOBJ_REF_BASE + 0x0061385du)
#define FN_WS_MOUSE_POS     (LIBOBJ_REF_BASE + 0x0061730du)
#define FN_WS_MOUSE_STATE   (LIBOBJ_REF_BASE + 0x00617339u)
#define FN_INFRA_GET_INST   (LIBOBJ_REF_BASE + 0x008c2361u)
#define FN_INFRA_EVENT_STAT (LIBOBJ_REF_BASE + 0x008c2ac1u)
#define FN_DATA_SERVICE_READ (LIBOBJ_REF_BASE + 0x0012e611u)
#define FN_VM_GET_INFO      (LIBOBJ_REF_BASE + 0x00140d15u)
#define FN_VM_GET_INFO_STR  (LIBOBJ_REF_BASE + 0x00140cb9u)
#define FN_VM_OPEN_VIEW     (LIBOBJ_REF_BASE + 0x00140dddu) /* viewManagerIf::openView(int viewId, int treeId) */
#define FN_VM_OPEN_VIEW_STR (LIBOBJ_REF_BASE + 0x00140fa1u) /* viewManagerIf::openView(const char*, int) */
#define FN_PLIST_CTOR       (LIBOBJ_REF_BASE + 0x008a13b7u)
#define FN_PLIST_ADD        (LIBOBJ_REF_BASE + 0x008a150fu) /* ParamList::add(unsigned long, ParamBase*) */
#define FN_PLIST_GET        (LIBOBJ_REF_BASE + 0x008a11a1u)
#define FN_PLIST_DTOR       (LIBOBJ_REF_BASE + 0x008a0759u)
#define FN_VDFCH_CTOR       (LIBOBJ_REF_BASE + 0x00109ef0u) /* ARM PLT */
#define FN_VDFCH_DTOR       (LIBOBJ_REF_BASE + 0x0010b75cu) /* ARM PLT */
#define FN_VDFCH_SET_PCOLOR (LIBOBJ_REF_BASE + 0x0010f854u) /* ARM PLT */
#define FN_VDF_PCOLOR_CTOR  (LIBOBJ_REF_BASE + 0x003a7af1u) /* Thumb */

/* Verified FW 2.03 GPU Bitmap / GEN_CacheInsImg API (for Ghost Overlay & Preview) */
#define FN_CIMG_CTOR        (LIBOBJ_REF_BASE + 0x00152601u) /* GEN_CacheInsImg::GEN_CacheInsImg() */
#define FN_CIMG_DTOR        (LIBOBJ_REF_BASE + 0x00152561u) /* GEN_CacheInsImg::~GEN_CacheInsImg() */
#define FN_CIMG_SET_SIZE    (LIBOBJ_REF_BASE + 0x00152151u) /* GEN_CacheInsImg::setSize(float,float) */
#define FN_CIMG_INIT_DATA   (LIBOBJ_REF_BASE + 0x00152063u) /* GEN_CacheInsImg::initializeImageData() */
#define FN_IMGDATA_GET_GFX  (LIBOBJ_REF_BASE + 0x0085a785u) /* libra::ImageData::sys_getImageData() */
#define FN_IMGDATA_GET_RES  (LIBOBJ_REF_BASE + 0x0085a95bu) /* libra::ImageData::getResID() */
#define FN_GFX_GET_INTERNAL (LIBOBJ_REF_BASE + 0x0064118du) /* GraphicsImage::sys_getInternalObject() */
#define FN_GRM_LOCK_WRITE   (LIBOBJ_REF_BASE + 0x00684ea5u) /* GRM_bitmapWriteLockBits(bmp,rect,out) */
#define FN_GRM_UNLOCK_WRITE (LIBOBJ_REF_BASE + 0x00684eb5u) /* GRM_bitmapWriteUnlockBits(bmp) */
#define FN_GRM_ROW_PIXELS   (LIBOBJ_REF_BASE + 0x00684fcfu) /* GRM_bitmapGetRowPixelCount(bmp,out) */
#define FN_BMP_ROW_BYTES    (LIBOBJ_REF_BASE + 0x0069cdfdu) /* BMP_GetRowByteCount(bmp,int16_t*) */
#define FN_GRM_CREATE       (LIBOBJ_REF_BASE + 0x00684c11u) /* GRM_bitmapCreate(arena,w,h,fmt,yuv,sw,sh,out,order,pos) */
#define FN_GRM_DESTROY      (LIBOBJ_REF_BASE + 0x00684ed5u) /* GRM_bitmapDestroy(bmp) */
#define FN_CIMG_BLIT        (LIBOBJ_REF_BASE + 0x001527d1u) /* GEN_CacheInsImg::blit(wgt,src_bmp,dst_bmp,async) */
#define FN_SPRITE_SET_RES   (LIBOBJ_REF_BASE + 0x00624e15u) /* Sprite::setResID(sprite,res,0x80) */
#define FN_SPRITE_REFRESH   (LIBOBJ_REF_BASE + 0x00624ef5u) /* Sprite::refresh(sprite) */
#define FN_BKUP_READ        (LIBOBJ_REF_BASE + 0x00168141u) /* BackupManager::Bkup_Read(int, void*) */

/* Label Alignment & Font IDs */
#define HALIGN_LEFT         0x02066025u
#define HALIGN_CENTER       0x02066026u
#define HALIGN_RIGHT        0x02066027u
#define FONT_SONY_CJK       0x02076000u
#define FONT_SONY_ENGLISH   0x02066005u

/* =========================================================================
 * 2. Verified EventManager::push Key Event IDs (Sony ILCE-7C)
 * ========================================================================= */
#define KEY_ENTER_PRESS     0x15010042u
#define KEY_ENTER_REL       0x15010041u
#define KEY_UP_PRESS        0x15010052u
#define KEY_UP_REL          0x15010051u
#define KEY_DOWN_PRESS      0x15010062u
#define KEY_DOWN_REL        0x15010061u
#define KEY_RIGHT_PRESS     0x15010072u
#define KEY_RIGHT_REL       0x15010071u
#define KEY_LEFT_PRESS      0x15010082u
#define KEY_LEFT_REL        0x15010081u
#define KEY_WHEEL_CW        0x15010092u
#define KEY_WHEEL_CCW       0x150100a2u
#define KEY_TRASH_PRESS     0x150100e2u /* Verified on Sony ILCE-7C FW 2.03 Trash/C button */
#define KEY_TRASH_REL       0x150100e1u
#define KEY_TRASH_POLL      0x150100e0u
#define KEY_PLAY_PRESS      0x150100c2u
#define KEY_PLAY_REL        0x150100c1u
#define KEY_MENU_PRESS      0x150100f2u
#define KEY_MENU_REL        0x150100f1u
#define KEY_MENU_POLL       0x150100f0u
#define KEY_SHUTTER_HALF    0x15010002u

/* =========================================================================
 * 3. Kernel Driver zvc_fl4_fw203.ko Protocol (Syscall 4)
 * ========================================================================= */
#define ZVC_FD_LOAD         0x7E5Cu
#define ZVC_FD_APPLY        0x7E5Du
#define ZVC_FD_CATALOG      0x7E5Eu
#define ZVC_CATALOG_DIGEST  0x5c6715ffu
#define ZVC_CATALOG_COMMIT  0x100u
#define ZVC_CATALOG_VERIFY  0x102u
#define ZVC_CATALOG_ABORT   0x261u
#define ZVC_NEUTRAL_WORD    (9u | (9u << 5) | (9u << 10) | (9u << 15) | (0u << 20) | (10u << 24))

/* =========================================================================
 * 4. Function Pointer Typedefs
 * ========================================================================= */
typedef void     (*ctor_fn)(void *);
typedef void     (*unary_fn)(void *);
typedef void     (*bool_fn)(void *, int);
typedef void     (*layer_id_fn)(void *, const uint32_t *);
typedef void     (*vec2_fn)(void *, const float *);
typedef void     (*size_fn)(void *, float, float);
typedef void     (*text_fn)(void *, const char *);
typedef void     (*u32_fn)(void *, uint32_t);
typedef void     (*color_fn)(void *, const unsigned char *);
typedef uint32_t (*id_fn)(const char *);
typedef void    *(*ws_inst_fn)(void);
typedef void    *(*create_layer_fn)(void *, const uint32_t *);
typedef void     (*mouse_pos_fn)(const void *, unsigned char, short *, short *);
typedef int      (*mouse_state_fn)(const void *, unsigned char, unsigned char);
typedef int      (*event_stat_fn)(void *, int, int, void *);
typedef void     (*data_service_read_fn)(int, void *);
typedef int      (*vm_get_info_fn)(int, int, void *, const void *);
typedef int      (*vm_get_info_str_fn)(const char *, int, void *, const void *);
typedef void     (*plist_ctor_fn)(void *, uint32_t);
typedef void    *(*plist_get_fn)(const void *, uint32_t, uint32_t);
typedef void     (*plist_dtor_fn)(void *);
typedef void     (*vdfch_ctor_fn)(void *, uint16_t);
typedef int      (*vdfch_set_pcolor_fn)(void *, const void *);
typedef void    *(*ptr_unary_fn)(void *);
typedef uint32_t (*u32_unary_fn)(void *);
typedef int      (*grm_lock_fn)(void *, int, void **);
typedef int      (*grm_unlock_fn)(void *);
typedef int      (*grm_row_fn)(void *, uint32_t *);
typedef int      (*bmp_row_bytes_fn)(void *, int16_t *);
typedef int      (*grm_create_fn)(void *, int16_t, int16_t, int32_t, int32_t, int16_t, int16_t, void **, int32_t, int32_t);
typedef int      (*grm_destroy_fn)(void *);
typedef void     (*cimg_blit_fn)(void *, void *, void *, int32_t);
typedef void     (*sprite_res_fn)(void *, uint32_t, uint32_t);

/* Trampoline symbols from src/cine_trampoline.S */
extern uint32_t cine_orig_event_push(void *mgr, void *ev, int notify);

/* =========================================================================
 * 5. Freestanding ARM Linux Syscalls & Utilities
 * ========================================================================= */
struct cine_timespec {
    long tv_sec;
    long tv_nsec;
};

static inline long cine_sc0(long nr) {
    register long r7 __asm__("r7") = nr;
    register long r0 __asm__("r0");
    __asm__ volatile("svc #0" : "=r"(r0) : "r"(r7) : "memory");
    return r0;
}

static inline long cine_sc2(long nr, long a0, long a1) {
    register long r7 __asm__("r7") = nr;
    register long r0 __asm__("r0") = a0;
    register long r1 __asm__("r1") = a1;
    __asm__ volatile("svc #0" : "+r"(r0) : "r"(r1), "r"(r7) : "memory");
    return r0;
}

static inline long cine_sc3(long nr, long a0, long a1, long a2) {
    register long r7 __asm__("r7") = nr;
    register long r0 __asm__("r0") = a0;
    register long r1 __asm__("r1") = a1;
    register long r2 __asm__("r2") = a2;
    __asm__ volatile("svc #0" : "+r"(r0) : "r"(r1), "r"(r2), "r"(r7) : "memory");
    return r0;
}

static inline uint32_t cine_now_ms(void) {
    struct cine_timespec ts;
    ts.tv_sec = 0;
    ts.tv_nsec = 0;
    cine_sc2(263 /* __NR_clock_gettime */, 1 /* CLOCK_MONOTONIC */, (long)&ts);
    return (uint32_t)((uint32_t)ts.tv_sec * 1000u + (uint32_t)(ts.tv_nsec / 1000000L));
}

static inline uint32_t cine_tid(void) {
    return (uint32_t)cine_sc0(224 /* __NR_gettid */);
}

static inline void cine_memset(void *dst, uint8_t val, uint32_t n) {
    uint8_t *p = (uint8_t *)dst;
    if (n >= 8u) {
        uint32_t w = (uint32_t)val;
        w |= (w << 8);
        w |= (w << 16);
        while (((uintptr_t)p & 3u) != 0u) {
            *p++ = val;
            n--;
        }
        __asm__ volatile("" : "+r"(w));
        uint32_t *pw = (uint32_t *)(void *)p;
        while (n >= 16u) {
            pw[0] = w;
            pw[1] = w;
            pw[2] = w;
            pw[3] = w;
            pw += 4;
            n -= 16u;
        }
        while (n >= 4u) {
            *pw++ = w;
            n -= 4u;
        }
        p = (uint8_t *)(void *)pw;
    }
    while (n > 0u) {
        *p++ = val;
        __asm__ volatile("" : "+r"(p));
        n--;
    }
}

static inline void cine_memcpy(void *dst, const void *src, uint32_t n) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    if (d == s || n == 0u) return;

    /* Backward overlap safety (dst inside (src, src + n)) */
    if ((uintptr_t)d > (uintptr_t)s &&
        ((uintptr_t)d - (uintptr_t)s) < (uintptr_t)n) {
        while (n > 0u) {
            n--;
            d[n] = s[n];
            __asm__ volatile("" : "+r"(d));
        }
        return;
    }

    /* Small-distance forward overlap fallback */
    if ((uintptr_t)s > (uintptr_t)d &&
        ((uintptr_t)s - (uintptr_t)d) < 4u) {
        while (n > 0u) {
            *d++ = *s++;
            __asm__ volatile("" : "+r"(d));
            n--;
        }
        return;
    }

    if (n >= 8u) {
        while (((uintptr_t)d & 3u) != 0u) {
            *d++ = *s++;
            n--;
        }
        uint32_t *dw = (uint32_t *)(void *)d;
        uint32_t sh = (uint32_t)((uintptr_t)s & 3u);
        if (sh == 0u) {
            const uint32_t *sw = (const uint32_t *)(const void *)s;
            __asm__ volatile("" : "+r"(dw), "+r"(sw));
            while (n >= 16u) {
                uint32_t w0 = sw[0];
                uint32_t w1 = sw[1];
                uint32_t w2 = sw[2];
                uint32_t w3 = sw[3];
                dw[0] = w0;
                dw[1] = w1;
                dw[2] = w2;
                dw[3] = w3;
                sw += 4;
                dw += 4;
                n -= 16u;
            }
            while (n >= 4u) {
                *dw++ = *sw++;
                n -= 4u;
            }
            s = (const uint8_t *)(const void *)sw;
        } else {
            const uint32_t *sw = (const uint32_t *)(const void *)(s - sh);
            uint32_t rsh = sh * 8u;
            uint32_t lsh = 32u - rsh;
            uint32_t w0 = *sw++;
            while (n >= 4u) {
                uint32_t w1 = *sw++;
                *dw++ = (w0 >> rsh) | (w1 << lsh);
                w0 = w1;
                n -= 4u;
            }
            s = ((const uint8_t *)(const void *)(sw - 1)) + sh;
        }
        d = (uint8_t *)(void *)dw;
    }

    while (n > 0u) {
        *d++ = *s++;
        __asm__ volatile("" : "+r"(d));
        n--;
    }
}

static inline int32_t cine_clamp(int32_t v, int32_t lo, int32_t hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

static inline int cine_str_append(char *dst, int pos, int cap, const char *src) {
    if (cap <= 0 || pos >= cap - 1) return pos;
    while (*src && pos < cap - 1) dst[pos++] = *src++;
    dst[pos] = '\0';
    return pos;
}

static inline int cine_uint_append(char *dst, int pos, int cap, uint32_t v) {
    char tmp[12];
    int n = 0;
    if (v == 0u) {
        tmp[n++] = '0';
    } else {
        while (v > 0u && n < 11) {
            tmp[n++] = (char)('0' + (v % 10u));
            v /= 10u;
        }
    }
    while (n > 0 && pos < cap - 1) dst[pos++] = tmp[--n];
    if (cap > 0) dst[pos] = '\0';
    return pos;
}

static inline int cine_signed_append(char *dst, int pos, int cap, int32_t v) {
    if (v > 0) {
        pos = cine_str_append(dst, pos, cap, "+");
        return cine_uint_append(dst, pos, cap, (uint32_t)v);
    }
    if (v < 0) {
        pos = cine_str_append(dst, pos, cap, "-");
        return cine_uint_append(dst, pos, cap, (uint32_t)(-v));
    }
    return cine_str_append(dst, pos, cap, "0");
}

static inline int cine_utf8_copy(char *dst, int pos, int cap, const char *src, int max_bytes) {
    int i = 0;
    int last_good = pos;
    if (cap <= 0 || pos >= cap - 1) return pos;
    int limit = (max_bytes < (cap - 1 - pos)) ? max_bytes : (cap - 1 - pos);
    while (src[i] && i < limit) {
        uint8_t c = (uint8_t)src[i];
        int seq_len = 1;
        if (c < 0x80u) seq_len = 1;
        else if ((c & 0xE0u) == 0xC0u) seq_len = 2;
        else if ((c & 0xF0u) == 0xE0u) seq_len = 3;
        else if ((c & 0xF8u) == 0xF0u) seq_len = 4;
        else break;
        if (i + seq_len > limit) break;
        int ok = 1;
        for (int k = 0; k < seq_len; k++) {
            if (!src[i + k]) { ok = 0; break; }
            dst[pos + i + k] = src[i + k];
        }
        if (!ok) break;
        i += seq_len;
        last_good = pos + i;
    }
    dst[last_good] = '\0';
    return last_good;
}

#endif /* A7C_FW203_H */
