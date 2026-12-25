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
from bisect import bisect_left, bisect_right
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

    def at(ri: int, gi: int, bi: int) -> tuple[float, float, float]:
        # Standard .CUBE order: R fastest, then G, then B
        return table[ri + gi * size + bi * size * size]

    c000, c100 = at(r0, g0, b0), at(r1, g0, b0)
    c010, c110 = at(r0, g1, b0), at(r1, g1, b0)
    c001, c101 = at(r0, g0, b1), at(r1, g0, b1)
    c011, c111 = at(r0, g1, b1), at(r1, g1, b1)

    res = [0.0, 0.0, 0.0]
    for k in range(3):
        c00 = c000[k] * (1 - dr) + c100[k] * dr
        c10 = c010[k] * (1 - dr) + c110[k] * dr
        c01 = c001[k] * (1 - dr) + c101[k] * dr
        c11 = c011[k] * (1 - dr) + c111[k] * dr
        c0 = c00 * (1 - dg) + c10 * dg
        c1 = c01 * (1 - dg) + c11 * dg
        res[k] = c0 * (1 - db) + c1 * db
    return (res[0], res[1], res[2])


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


def _eval_gamma96(gamma: list[int], x: float) -> float:
    """Evaluate the 96-point hardware tone curve like applyLutRgb in ui/index.html."""
    pos = max(0.0, min(1.0, x)) * 95
    i0 = int(pos)
    i1 = min(95, i0 + 1)
    f = pos - i0
    return (gamma[i0] * (1 - f) + gamma[i1] * f) / 1023.0


def _invert_tone_curve(g_curve: list[float], y: float) -> float:
    """Input in 0..1 that a non-decreasing 96-point curve maps to y (plateaus give their midpoint)."""
    if g_curve[95] - g_curve[0] <= 1e-4:
        return y
    if y < g_curve[0]:
        return 0.0
    if y > g_curve[95]:
        return 1.0
    lo, hi = bisect_left(g_curve, y), bisect_right(g_curve, y)
    if lo < hi:
        return (lo + hi - 1) / 2 / 95
    return (lo - 1 + (y - g_curve[lo - 1]) / (g_curve[lo] - g_curve[lo - 1])) / 95


def _build_residual_grid(
    table: list[tuple[float, float, float]],
    size: int,
    matrix: list[int],
    gamma: list[int],
) -> list[int]:
    """Build 405-word (5x9x9) YCbCr grid of what (matrix, then gamma) leaves of a 3D .cube LUT."""
    def clamp(v: float, lo: float, hi: float) -> float:
        return lo if v < lo else hi if v > hi else v

    grid: list[int] = []
    for yi in range(5):
        y_in = yi * 0.25
        for cbi in range(-4, 5):
            cb_in = cbi * 0.10
            for cri in range(-4, 5):
                cr_in = cri * 0.10
                # BT.709 YCbCr -> sRGB
                r_in, g_in, b_in = _ycbcr709_to_rgb(y_in, cb_in, cr_in)
                r_in = clamp(r_in, 0.0, 1.0)
                g_in = clamp(g_in, 0.0, 1.0)
                b_in = clamp(b_in, 0.0, 1.0)

                # Evaluate 3D cube LUT and the matrix + gamma prediction
                ro, go, bo = _trilinear(table, size, r_in, g_in, b_in)
                mr = (matrix[0] * r_in + matrix[1] * g_in + matrix[2] * b_in) / 1024.0
                mg = (matrix[3] * r_in + matrix[4] * g_in + matrix[5] * b_in) / 1024.0
                mb = (matrix[6] * r_in + matrix[7] * g_in + matrix[8] * b_in) / 1024.0
                mr = _eval_gamma96(gamma, mr)
                mg = _eval_gamma96(gamma, mg)
                mb = _eval_gamma96(gamma, mb)

                y_tgt, cb_tgt, cr_tgt = _rgb_to_ycbcr709(ro, go, bo)
                y_mat, cb_mat, cr_mat = _rgb_to_ycbcr709(mr, mg, mb)

                dy = max(-63, min(63, int(round((y_tgt - y_mat) * 64.0))))
                dcb = max(-63, min(63, int(round((cb_tgt - cb_mat) * 127.0))))
                dcr = max(-63, min(63, int(round((cr_tgt - cr_mat) * 127.0))))
                word = ((dcr & 0x7F) << 16) | ((dcb & 0x7F) << 8) | (dy & 0x7F)
                grid.append(word)
    return grid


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
        g_mono: list[float] = []
        for i in range(96):
            v = i / 95.0
            ro, go, bo = _trilinear(table, size_3d, v, v, v)
            lum = 0.2126 * ro + 0.7152 * go + 0.0722 * bo
            gamma.append(max(0, min(1023, int(round(lum * 1023.0)))))
            g_mono.append(max(lum, g_mono[-1]) if g_mono else lum)
        # 2. Fit 3x3 color matrix across mid-tone chromatic cube samples, with the tone curve
        #    divided out: the camera applies gamma after the matrix, so tone must live only in gamma
        s_in, s_out = [], []
        pts = (0.2, 0.4, 0.6, 0.8)
        for r in pts:
            for g in pts:
                for b in pts:
                    s_in.append((r, g, b))
                    ro, go, bo = _trilinear(table, size_3d, r, g, b)
                    s_out.append((
                        _invert_tone_curve(g_mono, ro),
                        _invert_tone_curve(g_mono, go),
                        _invert_tone_curve(g_mono, bo),
                    ))
        matrix = _fit_color_matrix(s_in, s_out)
        # 3. Build 405-word hardware residual grid (5x9x9 YCbCr) for full 3D look
        grid = _build_residual_grid(table, size_3d, matrix, gamma)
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
    for i in range(cnt):
        rec = buf[20 + i * ZVC_REC_BYTES : 20 + (i + 1) * ZVC_REC_BYTES]
        lid = rec[:32].split(b"\x00", 1)[0].decode("utf-8", errors="ignore") or f"look_{i+1}"
        name = rec[32:100].split(b"\x00", 1)[0].decode("utf-8", errors="ignore") or lid
        has_grid = struct.unpack_from("<I", rec, 100)[0]
        matrix = list(struct.unpack_from("<9h", rec, 112))
        chroma = list(struct.unpack_from("<8h", rec, 132))
        gamma = list(struct.unpack_from("<96I", rec, 148))
        grid = list(struct.unpack_from("<405I", rec, 532))
        looks.append({
            "id": lid,
            "name": name[:24],
            "color": "#2dd4bf",
            "source": p.name,
            "matrix": matrix,
            "chroma": chroma,
            "gamma": gamma,
            "has_grid": 1 if has_grid else 0,
            "grid": grid,
        })
    return looks


def pack_zvlook_bin(looks: list[dict[str, Any]]) -> bytes:
    """Pack 1..18 Look dicts into a strict CRC32-verified ZVLOOK01 .BIN bundle."""
    if not looks:
        raise ValueError("Danh sách LUT trống!")
    items = looks[:ZVC_MAX_SLOTS]
    body = bytearray()
    body += ZVC_HDR_MAGIC
    body += struct.pack("<III", 1, len(items), ZVC_REC_BYTES)

    seen_ids: set[bytes] = set()
    for idx, lk in enumerate(items):
        rec = bytearray(ZVC_REC_BYTES)
        raw_id = (lk.get("id") or f"look_{idx+1}").encode("ascii", errors="ignore")[:28]
        if not raw_id:
            raw_id = f"look_{idx+1}".encode("ascii")
        # Guarantee unique 32-byte ID (zvc_bundle_validate rejects duplicates!)
        cand = raw_id
        n = 1
        while cand in seen_ids:
            cand = f"{raw_id.decode()[:24]}_{n}".encode("ascii")
            n += 1
        seen_ids.add(cand)
        rec[0 : len(cand)] = cand

        name_b = (lk.get("name") or cand.decode()).encode("utf-8", errors="ignore")[:63]
        rec[32 : 32 + len(name_b)] = name_b

        has_grid = 1 if lk.get("has_grid") else 0
        struct.pack_into("<I", rec, 100, has_grid)

        mat = [max(-4096, min(4096, int(v))) for v in (lk.get("matrix") or [1024, 0, 0, 0, 1024, 0, 0, 0, 1024])[:9]]
        while len(mat) < 9:
            mat.append(0)
        struct.pack_into("<9h", rec, 112, *mat)

        ch = list(lk.get("chroma") or [0, 0, 0, 0, 128, 128, 128, 128])[:8]
        while len(ch) < 8:
            ch.append(0)
        for c in range(4):
            ch[c] = max(-256, min(255, int(ch[c])))
        for c in range(4, 8):
            ch[c] = max(0, min(255, int(ch[c])))
        struct.pack_into("<8h", rec, 132, *ch)

        gam = [max(0, min(1023, int(v))) for v in (lk.get("gamma") or _make_s_curve(1.0))[:96]]
        while len(gam) < 96:
            gam.append(1023)
        struct.pack_into("<96I", rec, 148, *gam)

        grid = [int(v) & 0x007F7F7F for v in (lk.get("grid") or [0] * 405)[:405]]
        while len(grid) < 405:
            grid.append(0)
        struct.pack_into("<405I", rec, 532, *grid)

        rcrc = zlib.crc32(rec[: ZVC_REC_BYTES - 4]) & 0xFFFFFFFF
        struct.pack_into("<I", rec, ZVC_REC_BYTES - 4, rcrc)
        body += rec

    fcrc = zlib.crc32(body) & 0xFFFFFFFF
    body += struct.pack("<I", fcrc)
    return bytes(body)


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
