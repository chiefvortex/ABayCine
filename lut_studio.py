"""
lut_studio.py — Real .CUBE (1D/3D) & ZVLOOK01 .BIN converter / packer for Sony a7C (zvc_fl4.ko).
Pure Python stdlib (zero numpy/scipy dependency) for fast PyInstaller bundling.
"""
from __future__ import annotations

import ctypes
import math
import os
import struct
import zlib
from pathlib import Path
from typing import Any

ZVC_HDR_MAGIC = b"ZVLOOK01"
ZVC_REC_BYTES = 2156
ZVC_MAX_SLOTS = 18

# Built-in reference presets (Matrix 3x3 scaled by 1024 + 96-point gamma 0..1023)
BUILTIN_PRESETS = [
    {
        "id": "kodak_portra_400",
        "name": "Kodak Portra 400",
        "color": "#e07a5f",
        "matrix": [1055, -8, -23, 12, 999, 13, -7, 38, 993],
        "gamma": None,  # computed below
        "curve_params": (1.06, 0.04, 0.96),
    },
    {
        "id": "kodak_gold_200",
        "name": "Kodak Gold 200",
        "color": "#f2cc8f",
        "matrix": [1085, 22, -40, 18, 1015, -10, -25, 20, 940],
        "gamma": None,
        "curve_params": (1.12, 0.02, 0.98),
    },
    {
        "id": "cinestill_800t",
        "name": "CineStill 800T",
        "color": "#ef476f",
        "matrix": [995, -25, 45, -12, 1020, 20, 15, 45, 1090],
        "gamma": None,
        "curve_params": (1.15, 0.03, 0.97),
    },
    {
        "id": "kodak_2383_cine",
        "name": "Kodak 2383 Cinema",
        "color": "#d4a373",
        "matrix": [1090, -42, -24, -18, 1042, 0, -20, 28, 1016],
        "gamma": None,
        "curve_params": (1.22, 0.02, 0.99),
    },
    {
        "id": "fuji_eterna_cine",
        "name": "Fuji Eterna Cinema",
        "color": "#2a9d8f",
        "matrix": [985, 18, 21, 14, 1012, -2, 8, 32, 984],
        "gamma": None,
        "curve_params": (0.94, 0.05, 0.94),
    },
]


def _make_s_curve(contrast: float = 1.0, lift: float = 0.0, gain: float = 1.0) -> list[int]:
    out: list[int] = []
    for i in range(96):
        x = i / 95.0
        # Smooth S-curve around 0.5
        if x <= 0.5:
            y = 0.5 * ((2.0 * x) ** contrast)
        else:
            y = 1.0 - 0.5 * ((2.0 * (1.0 - x)) ** contrast)
        y = lift + y * (gain - lift)
        out.append(max(0, min(1023, int(round(y * 1023.0)))))
    return out


def get_builtin_presets() -> list[dict[str, Any]]:
    from builtin_18_looks import BUILTIN_18_LOOKS
    return [
        {
            "id": p["id"],
            "name": p["name"],
            "color": p["color"],
            "source": p["source"],
            "matrix": list(p["matrix"]),
            "chroma": list(p["chroma"]),
            "gamma": list(p["gamma"]),
            "has_grid": p["has_grid"],
            "grid": list(p["grid"]),
        }
        for p in BUILTIN_18_LOOKS
    ]


def _trilinear(table: list[tuple[float, float, float]], size: int, r: float, g: float, b: float) -> tuple[float, float, float]:
    r = max(0.0, min(1.0, r)) * (size - 1)
    g = max(0.0, min(1.0, g)) * (size - 1)
    b = max(0.0, min(1.0, b)) * (size - 1)
    r0, g0, b0 = int(r), int(g), int(b)
    r1 = min(r0 + 1, size - 1)
    g1 = min(g0 + 1, size - 1)
    b1 = min(b0 + 1, size - 1)
    dr, dg, db = r - r0, g - g0, b - b0

    s2 = size * size
    base = r0 + g0 * size + b0 * s2
    p000 = table[base]
    if dr:
        omr = 1.0 - dr
        p100 = table[base + 1]
        c00_0 = p000[0] * omr + p100[0] * dr
        c00_1 = p000[1] * omr + p100[1] * dr
        c00_2 = p000[2] * omr + p100[2] * dr
    else:
        c00_0, c00_1, c00_2 = p000[0], p000[1], p000[2]

    if dg:
        omg = 1.0 - dg
        p010 = table[base + size]
        if dr:
            p110 = table[base + size + 1]
            c10_0 = p010[0] * omr + p110[0] * dr
            c10_1 = p010[1] * omr + p110[1] * dr
            c10_2 = p010[2] * omr + p110[2] * dr
        else:
            c10_0, c10_1, c10_2 = p010[0], p010[1], p010[2]
        c0_0 = c00_0 * omg + c10_0 * dg
        c0_1 = c00_1 * omg + c10_1 * dg
        c0_2 = c00_2 * omg + c10_2 * dg
    else:
        c0_0, c0_1, c0_2 = c00_0, c00_1, c00_2

    if not db:
        return (c0_0, c0_1, c0_2)

    omb = 1.0 - db
    b_off = base + s2
    p001 = table[b_off]
    if dr:
        p101 = table[b_off + 1]
        c01_0 = p001[0] * omr + p101[0] * dr
        c01_1 = p001[1] * omr + p101[1] * dr
        c01_2 = p001[2] * omr + p101[2] * dr
    else:
        c01_0, c01_1, c01_2 = p001[0], p001[1], p001[2]

    if dg:
        p011 = table[b_off + size]
        if dr:
            p111 = table[b_off + size + 1]
            c11_0 = p011[0] * omr + p111[0] * dr
            c11_1 = p011[1] * omr + p111[1] * dr
            c11_2 = p011[2] * omr + p111[2] * dr
        else:
            c11_0, c11_1, c11_2 = p011[0], p011[1], p011[2]
        c1_0 = c01_0 * omg + c11_0 * dg
        c1_1 = c01_1 * omg + c11_1 * dg
        c1_2 = c01_2 * omg + c11_2 * dg
    else:
        c1_0, c1_1, c1_2 = c01_0, c01_1, c01_2

    return (c0_0 * omb + c1_0 * db, c0_1 * omb + c1_1 * db, c0_2 * omb + c1_2 * db)


def _rgb_to_ycbcr709(r: float, g: float, b: float) -> tuple[float, float, float]:
    """Convert normalized sRGB to BT.709 full-range YCbCr (Y in 0..1, Cb/Cr centered at 0)."""
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    cb = (b - y) / 1.8556
    cr = (r - y) / 1.5748
    return (y, cb, cr)


def _ycbcr709_to_rgb(y: float, cb: float, cr: float) -> tuple[float, float, float]:
    """Convert BT.709 full-range YCbCr back to normalized sRGB (unclamped)."""
    r = y + 1.5748 * cr
    b = y + 1.8556 * cb
    g = (y - 0.2126 * r - 0.0722 * b) / 0.7152
    return (r, g, b)


def _build_residual_grid(
    table: list[tuple[float, float, float]],
    size: int,
    matrix: list[int],
) -> list[int]:
    """Build 405-word (5x9x9) BIONZ X YCbCr residual grid from a 3D .cube LUT."""
    def clamp(v: float, lo: float, hi: float) -> float:
        return lo if v < lo else hi if v > hi else v

    uniq_rgb, slots = _get_residual_grid_plan(clamp)
    m0, m1, m2, m3, m4, m5, m6, m7, m8 = (
        matrix[0], matrix[1], matrix[2],
        matrix[3], matrix[4], matrix[5],
        matrix[6], matrix[7], matrix[8],
    )
    words: list[int] = []
    append_word = words.append
    trilinear = _trilinear
    for r_in, g_in, b_in in uniq_rgb:
        ro, go, bo = trilinear(table, size, r_in, g_in, b_in)
        mr = (m0 * r_in + m1 * g_in + m2 * b_in) / 1024.0
        mg = (m3 * r_in + m4 * g_in + m5 * b_in) / 1024.0
        mb = (m6 * r_in + m7 * g_in + m8 * b_in) / 1024.0
        if mr < 0.0:
            mr = 0.0
        elif mr > 1.0:
            mr = 1.0
        if mg < 0.0:
            mg = 0.0
        elif mg > 1.0:
            mg = 1.0
        if mb < 0.0:
            mb = 0.0
        elif mb > 1.0:
            mb = 1.0

        y_tgt = 0.2126 * ro + 0.7152 * go + 0.0722 * bo
        cb_tgt = (bo - y_tgt) / 1.8556
        cr_tgt = (ro - y_tgt) / 1.5748

        y_mat = 0.2126 * mr + 0.7152 * mg + 0.0722 * mb
        cb_mat = (mb - y_mat) / 1.8556
        cr_mat = (mr - y_mat) / 1.5748

        dy = int(round((y_tgt - y_mat) * 64.0))
        if dy < -63:
            dy = -63
        elif dy > 63:
            dy = 63
        dcb = int(round((cb_tgt - cb_mat) * 127.0))
        if dcb < -63:
            dcb = -63
        elif dcb > 63:
            dcb = 63
        dcr = int(round((cr_tgt - cr_mat) * 127.0))
        if dcr < -63:
            dcr = -63
        elif dcr > 63:
            dcr = 63

        append_word(((dcr & 0x7F) << 16) | ((dcb & 0x7F) << 8) | (dy & 0x7F))
    return [words[idx] for idx in slots]


_RESIDUAL_GRID_PLAN: tuple[tuple[tuple[float, float, float], ...], tuple[int, ...]] | None = None
_STD64_FIT_PLAN: tuple[list[tuple[float, float, float]], tuple[float, ...]] | None = None


def _get_residual_grid_plan(
    clamp_fn: Any,
) -> tuple[tuple[tuple[float, float, float], ...], tuple[int, ...]]:
    global _RESIDUAL_GRID_PLAN
    if _RESIDUAL_GRID_PLAN is None:
        uniq: dict[tuple[float, float, float], int] = {}
        slots: list[int] = []
        for yi in range(5):
            y_in = yi * 0.25
            for cbi in range(-4, 5):
                cb_in = cbi * 0.10
                for cri in range(-4, 5):
                    cr_in = cri * 0.10
                    r_in, g_in, b_in = _ycbcr709_to_rgb(y_in, cb_in, cr_in)
                    rgb = (
                        clamp_fn(r_in, 0.0, 1.0),
                        clamp_fn(g_in, 0.0, 1.0),
                        clamp_fn(b_in, 0.0, 1.0),
                    )
                    idx = uniq.get(rgb)
                    if idx is None:
                        idx = len(uniq)
                        uniq[rgb] = idx
                    slots.append(idx)
        _RESIDUAL_GRID_PLAN = (tuple(uniq.keys()), tuple(slots))
    return _RESIDUAL_GRID_PLAN


def _get_std64_fit_plan() -> tuple[list[tuple[float, float, float]], tuple[float, ...]]:
    global _STD64_FIT_PLAN
    if _STD64_FIT_PLAN is None:
        pts = (0.2, 0.4, 0.6, 0.8)
        std_in = [(r, g, b) for r in pts for g in pts for b in pts]
        xtx = [[0.0] * 3 for _ in range(3)]
        for inp in std_in:
            for i in range(3):
                for j in range(3):
                    xtx[i][j] += inp[i] * inp[j]
        for i in range(3):
            xtx[i][i] += 1e-3
        m = [row[:] for row in xtx]
        divs: list[float] = []
        facs: list[float] = []
        for col in range(3):
            div = m[col][col]
            divs.append(div)
            for j in range(col, 3):
                m[col][j] /= div
            for r in range(3):
                if r != col:
                    fac = m[r][col]
                    facs.append(fac)
                    for j in range(col, 3):
                        m[r][j] -= fac * m[col][j]
        _STD64_FIT_PLAN = (
            std_in,
            (divs[0], facs[0], facs[1], divs[1], facs[2], facs[3], divs[2], facs[4], facs[5]),
        )
    return _STD64_FIT_PLAN


def _solve_3x3(A: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination for 3x3 linear system."""
    M = [A[i][:] + [b[i]] for i in range(3)]
    for col in range(3):
        piv = max(range(col, 3), key=lambda r: abs(M[r][col]))
        M[col], M[piv] = M[piv], M[col]
        if abs(M[col][col]) < 1e-10:
            return [1.0 if col == i else 0.0 for i in range(3)]
        div = M[col][col]
        for j in range(col, 4):
            M[col][j] /= div
        for r in range(3):
            if r != col:
                fac = M[r][col]
                for j in range(col, 4):
                    M[r][j] -= fac * M[col][j]
    return [M[0][3], M[1][3], M[2][3]]


def _fit_color_matrix(samples_in: list[tuple[float, float, float]],
                      samples_out: list[tuple[float, float, float]]) -> list[int]:
    """Least-squares fit 3x3 RGB matrix scaled by 1024 (clamped to -4096..4096)."""
    std_in, factors = _get_std64_fit_plan()
    if len(samples_out) == 64 and samples_in == std_in:
        div0, f01, f02, div1, f10, f12, div2, f20, f21 = factors
        y00 = y01 = y02 = 0.0
        y10 = y11 = y12 = 0.0
        y20 = y21 = y22 = 0.0
        for (ri, gi, bi), (ro, go, bo) in zip(std_in, samples_out):
            y00 += ri * ro
            y10 += ri * go
            y20 += ri * bo
            y01 += gi * ro
            y11 += gi * go
            y21 += gi * bo
            y02 += bi * ro
            y12 += bi * go
            y22 += bi * bo
        y00 += 1e-3
        y11 += 1e-3
        y22 += 1e-3
        mat_fast: list[int] = []
        for b0, b1, b2 in ((y00, y01, y02), (y10, y11, y12), (y20, y21, y22)):
            b0 /= div0
            b1 -= f01 * b0
            b2 -= f02 * b0
            b1 /= div1
            b0 -= f10 * b1
            b2 -= f12 * b1
            b2 /= div2
            b0 -= f20 * b2
            b1 -= f21 * b2
            for v in (b0, b1, b2):
                iv = int(round(v * 1024.0))
                mat_fast.append(-4096 if iv < -4096 else (4096 if iv > 4096 else iv))
        return mat_fast
    XtX = [[0.0] * 3 for _ in range(3)]
    XtY = [[0.0] * 3 for _ in range(3)]  # XtY[out_ch][in_ch]
    for inp, outp in zip(samples_in, samples_out):
        for i in range(3):
            for j in range(3):
                XtX[i][j] += inp[i] * inp[j]
            for c in range(3):
                XtY[c][i] += inp[i] * outp[c]
    # Small ridge regularization toward identity
    for i in range(3):
        XtX[i][i] += 1e-3
        XtY[i][i] += 1e-3
    mat: list[int] = []
    for c in range(3):
        row = _solve_3x3(XtX, XtY[c])
        for v in row:
            mat.append(max(-4096, min(4096, int(round(v * 1024.0)))))
    return mat


def parse_cube_file(path: str) -> dict[str, Any]:
    """Parse a .CUBE (1D or 3D) file into a BIONZ X hardware Look dict."""
    p = Path(path)
    title = p.stem[:24]
    size_3d = 0
    size_1d = 0
    rows: list[tuple[float, float, float]] = []

    with p.open("r", encoding="utf-8", errors="ignore") as f:
        for raw_ln in f:
            ln = raw_ln.strip()
            if not ln or ln.startswith("#"):
                continue
            parts = ln.split()
            key = parts[0].upper()
            if key == "TITLE":
                t = ln[5:].strip().strip('"').strip("'")
                if t:
                    title = t[:24]
            elif key == "LUT_3D_SIZE" and len(parts) >= 2:
                size_3d = int(parts[1])
            elif key == "LUT_1D_SIZE" and len(parts) >= 2:
                size_1d = int(parts[1])
            elif key in ("DOMAIN_MIN", "DOMAIN_MAX", "LUT_1D_INPUT_RANGE", "LUT_3D_INPUT_RANGE"):
                continue
            elif len(parts) >= 3:
                try:
                    rows.append((float(parts[0]), float(parts[1]), float(parts[2])))
                except ValueError:
                    continue

    if size_3d > 1 and len(rows) >= size_3d ** 3:
        table = rows[: size_3d ** 3]
        # 1. Extract 96-point neutral tone curve (luma of gray ramp)
        gamma: list[int] = []
        for i in range(96):
            v = i / 95.0
            ro, go, bo = _trilinear(table, size_3d, v, v, v)
            lum = 0.2126 * ro + 0.7152 * go + 0.0722 * bo
            gamma.append(max(0, min(1023, int(round(lum * 1023.0)))))
        # 2. Fit 3x3 color matrix across mid-tone chromatic cube samples
        s_in, s_out = [], []
        pts = (0.2, 0.4, 0.6, 0.8)
        for r in pts:
            for g in pts:
                for b in pts:
                    s_in.append((r, g, b))
                    s_out.append(_trilinear(table, size_3d, r, g, b))
        matrix = _fit_color_matrix(s_in, s_out)
        # 3. Build 405-word hardware residual grid (5x9x9 YCbCr) for full 3D look
        grid = _build_residual_grid(table, size_3d, matrix)
        has_grid = 1 if any(grid) else 0
    elif size_1d > 1 and len(rows) >= size_1d:
        table = rows[:size_1d]
        gamma = []
        for i in range(96):
            pos = (i / 95.0) * (size_1d - 1)
            i0 = int(pos)
            i1 = min(i0 + 1, size_1d - 1)
            f = pos - i0
            ro = table[i0][0] * (1 - f) + table[i1][0] * f
            go = table[i0][1] * (1 - f) + table[i1][1] * f
            bo = table[i0][2] * (1 - f) + table[i1][2] * f
            lum = 0.2126 * ro + 0.7152 * go + 0.0722 * bo
            gamma.append(max(0, min(1023, int(round(lum * 1023.0)))))
        matrix = [1024, 0, 0, 0, 1024, 0, 0, 0, 1024]
        has_grid = 0
        grid = [0] * 405
    else:
        raise ValueError(f"Không nhận diện được bảng LUT hợp lệ trong {p.name}")

    safe_id = "".join(c if c.isalnum() or c in "_-" else "_" for c in p.stem.lower())[:28] or "custom_lut"
    return {
        "id": safe_id,
        "name": title,
        "color": "#f5a623",
        "source": p.name,
        "matrix": matrix,
        "chroma": [0, 0, 0, 0, 128, 128, 128, 128],
        "gamma": gamma,
        "has_grid": has_grid,
        "grid": grid,
    }


def parse_bin_file(path: str) -> list[dict[str, Any]]:
    """Parse an existing ZVLOOK01 .BIN bundle into a list of Look dicts."""
    p = Path(path)
    buf = p.read_bytes()
    if len(buf) < 20 + ZVC_REC_BYTES + 4 or buf[:8] != ZVC_HDR_MAGIC:
        raise ValueError(f"{p.name} không phải gói ZVLOOK01 .BIN hợp lệ")
    ver, cnt, rsz = struct.unpack_from("<III", buf, 8)
    if ver != 1 or cnt < 1 or cnt > ZVC_MAX_SLOTS or rsz != ZVC_REC_BYTES:
        raise ValueError(f"Header ZVLOOK01 không hợp lệ (ver={ver}, cnt={cnt})")

    looks: list[dict[str, Any]] = []
    src_name = p.name
    u32_from = _S_U32.unpack_from
    mat_from = _S_MAT.unpack_from
    ch_from = _S_CH.unpack_from
    gam_from = _S_GAM.unpack_from
    grid_from = _S_GRID.unpack_from
    for i in range(cnt):
        off = 20 + i * ZVC_REC_BYTES
        id_end = buf.find(0, off, off + 32)
        id_raw = buf[off : (off + 32 if id_end < 0 else id_end)]
        lid = id_raw.decode("utf-8", errors="ignore") or f"look_{i+1}"
        nm_start = off + 32
        nm_end = buf.find(0, nm_start, off + 100)
        nm_raw = buf[nm_start : (off + 100 if nm_end < 0 else nm_end)]
        name = nm_raw.decode("utf-8", errors="ignore") or lid
        has_grid = u32_from(buf, off + 100)[0]
        looks.append({
            "id": lid,
            "name": name[:24],
            "color": "#2dd4bf",
            "source": src_name,
            "matrix": list(mat_from(buf, off + 112)),
            "chroma": list(ch_from(buf, off + 132)),
            "gamma": list(gam_from(buf, off + 148)),
            "has_grid": 1 if has_grid else 0,
            "grid": list(grid_from(buf, off + 532)),
        })
    return looks


_S_HDR = struct.Struct("<8sIII")
_S_U32 = struct.Struct("<I")
_S_MAT = struct.Struct("<9h")
_S_CH = struct.Struct("<8h")
_S_GAM = struct.Struct("<96I")
_S_GRID = struct.Struct("<405I")
_S_REC_BODY = struct.Struct("<32s68sI8x9h2x8h96I405I")
_DEF_MATRIX = (1024, 0, 0, 0, 1024, 0, 0, 0, 1024)
_DEF_CHROMA = (0, 0, 0, 0, 128, 128, 128, 128)
_DEF_GAMMA: list[int] | None = None
_DEF_GRID = (0,) * 405
_PACKED_REC_CACHE_MAX = 256
_PACKED_REC_CACHE: dict[tuple[bytes, bytes, int], tuple[Any, ...]] = {}
_UNTRACKED_SEQ = object()


def pack_zvlook_bin(looks: list[dict[str, Any]]) -> bytes:
    """Pack 1..18 Look dicts into a strict CRC32-verified ZVLOOK01 .BIN bundle."""
    global _DEF_GAMMA
    if not looks:
        raise ValueError("Danh sách LUT trống!")
    items = looks[:ZVC_MAX_SLOTS]
    parts: list[bytes] = [_S_HDR.pack(ZVC_HDR_MAGIC, 1, len(items), ZVC_REC_BYTES)]
    append_part = parts.append
    cache = _PACKED_REC_CACHE
    cache_get = cache.get

    seen_ids: set[bytes] = set()
    add_seen = seen_ids.add
    for idx, lk in enumerate(items):
        lid = lk.get("id")
        raw_id = (lid if lid else f"look_{idx+1}").encode("ascii", errors="ignore")[:28]
        if not raw_id:
            raw_id = f"look_{idx+1}".encode("ascii")
        # Guarantee unique 32-byte ID (zvc_bundle_validate rejects duplicates!)
        cand = raw_id
        if cand in seen_ids:
            prefix = raw_id.decode()[:24]
            n = 1
            while True:
                cand = f"{prefix}_{n}".encode("ascii")
                if cand not in seen_ids:
                    break
                n += 1
        add_seen(cand)

        lname = lk.get("name")
        name_b = (lname.encode("utf-8", errors="ignore") if lname else cand)[:63]
        has_grid = 1 if lk.get("has_grid") else 0

        raw_mat = lk.get("matrix")
        raw_ch = lk.get("chroma")
        raw_gam = lk.get("gamma")
        raw_grid = lk.get("grid")
        fkey = (cand, name_b, has_grid)
        fent = cache_get(fkey)
        if (
            fent is not None
            and type(raw_mat) is type(fent[0]) and raw_mat == fent[0]
            and type(raw_ch) is type(fent[1]) and raw_ch == fent[1]
            and type(raw_gam) is type(fent[2]) and raw_gam == fent[2]
            and type(raw_grid) is type(fent[3]) and raw_grid == fent[3]
        ):
            append_part(fent[4])
            continue

        mat = [
            -4096 if iv < -4096 else (4096 if iv > 4096 else iv)
            for iv in (v if type(v) is int else int(v) for v in (raw_mat or _DEF_MATRIX)[:9])
        ]
        if len(mat) < 9:
            mat.extend([0] * (9 - len(mat)))

        ch = [v if type(v) is int else int(v) for v in (raw_ch or _DEF_CHROMA)[:8]]
        if len(ch) < 8:
            ch.extend([0] * (8 - len(ch)))
        for c in range(4):
            v = ch[c]
            if v < -256:
                ch[c] = -256
            elif v > 255:
                ch[c] = 255
        for c in range(4, 8):
            v = ch[c]
            if v < 0:
                ch[c] = 0
            elif v > 255:
                ch[c] = 255

        if not raw_gam:
            if _DEF_GAMMA is None:
                _DEF_GAMMA = _make_s_curve(1.0)
            gam_src: Any = _DEF_GAMMA
        else:
            gam_src = raw_gam
        gam = [
            0 if iv < 0 else (1023 if iv > 1023 else iv)
            for iv in (v if type(v) is int else int(v) for v in gam_src[:96])
        ]
        if len(gam) < 96:
            gam.extend([1023] * (96 - len(gam)))

        grid = [
            (v if type(v) is int else int(v)) & 0x007F7F7F
            for v in (raw_grid or _DEF_GRID)[:405]
        ]
        if len(grid) < 405:
            grid.extend([0] * (405 - len(grid)))

        rec_body = _S_REC_BODY.pack(cand, name_b, has_grid, *mat, *ch, *gam, *grid)
        rcrc = zlib.crc32(rec_body) & 0xFFFFFFFF
        rec_bytes = rec_body + _S_U32.pack(rcrc)

        s_mat = raw_mat[:] if type(raw_mat) is list else (raw_mat if (raw_mat is None or type(raw_mat) is tuple) else _UNTRACKED_SEQ)
        s_ch = raw_ch[:] if type(raw_ch) is list else (raw_ch if (raw_ch is None or type(raw_ch) is tuple) else _UNTRACKED_SEQ)
        s_gam = raw_gam[:] if type(raw_gam) is list else (raw_gam if (raw_gam is None or type(raw_gam) is tuple) else _UNTRACKED_SEQ)
        s_grid = raw_grid[:] if type(raw_grid) is list else (raw_grid if (raw_grid is None or type(raw_grid) is tuple) else _UNTRACKED_SEQ)
        if _UNTRACKED_SEQ not in (s_mat, s_ch, s_gam, s_grid):
            if len(cache) >= _PACKED_REC_CACHE_MAX and fkey not in cache:
                cache.pop(next(iter(cache)))
            cache[fkey] = (s_mat, s_ch, s_gam, s_grid, rec_bytes)

        append_part(rec_bytes)

    payload = b"".join(parts)
    fcrc = zlib.crc32(payload) & 0xFFFFFFFF
    return payload + _S_U32.pack(fcrc)


def list_sd_drives() -> list[dict[str, Any]]:
    """Detect Windows removable / SD card drives (prioritizing drives with DCIM/PRIVATE/ZVC)."""
    drives: list[dict[str, Any]] = []
    if os.name != "nt":
        return drives
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    mask = kernel32.GetLogicalDrives()
    for i in range(26):
        if not (mask & (1 << i)):
            continue
        letter = f"{chr(65 + i)}:\\"
        dtype = kernel32.GetDriveTypeW(letter)
        if dtype != 2:  # DRIVE_REMOVABLE
            continue
        p = Path(letter)
        is_sony = (p / "PRIVATE" / "M4ROOT").exists() or (p / "DCIM").exists() or (p / "ZVC").exists()
        drives.append({
            "drive": letter,
            "label": f"{letter} {'(Sony SD)' if is_sony else '(Removable)'}",
            "is_sony": is_sony,
        })
    drives.sort(key=lambda d: (not d["is_sony"], d["drive"]))
    return drives
