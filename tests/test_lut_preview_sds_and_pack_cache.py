"""
Pure-stdlib unittest + headless Chromium Playwright verification for:
- lut_studio.py sparse _trilinear corner fetching, deduplicated residual grid + 0-ULP
  std-64 matrix solver, and mutation-safe _PACKED_REC_CACHE for ZVLOOK01 .BIN packing.
- ui/index.html multi-stage LUT preview cache (offscreen base RGBA, Float64 unrounded
  full-strength RGB, Uint32Array A/B split compositing, conditional SVG/matrix DOM),
  branch-and-bound encodeSonySds, and cached/race-safe rebuildSoundBin.
"""
from __future__ import annotations

import glob
import json
import math
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import types
import unittest
import zlib
from pathlib import Path
from typing import Any


def _install_hardware_and_ui_stubs() -> None:
    """Block all real USB / camera access in sys.modules before importing project code."""
    def _blocked_usb_find(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("REAL USB BLOCKED")

    for mod_name in (
        "usb",
        "usb.core",
        "usb.util",
        "usb.backend",
        "usb.backend.libusb1",
        "libusb_package",
    ):
        mod = types.ModuleType(mod_name)
        if mod_name == "usb.core":
            mod.find = _blocked_usb_find  # type: ignore[attr-defined]
        sys.modules[mod_name] = mod

    usb_pkg = sys.modules["usb"]
    usb_pkg.core = sys.modules["usb.core"]  # type: ignore[attr-defined]
    usb_pkg.util = sys.modules["usb.util"]  # type: ignore[attr-defined]
    usb_pkg.backend = sys.modules["usb.backend"]  # type: ignore[attr-defined]
    sys.modules["usb.backend"].libusb1 = sys.modules["usb.backend.libusb1"]  # type: ignore[attr-defined]

    if "webview" not in sys.modules:
        wv = types.ModuleType("webview")
        wv.OPEN_DIALOG = 10  # type: ignore[attr-defined]
        wv.SAVE_DIALOG = 20  # type: ignore[attr-defined]
        wv.Window = object  # type: ignore[attr-defined]
        wv.create_window = lambda *a, **kw: None  # type: ignore[attr-defined]
        wv.start = lambda *a, **kw: None  # type: ignore[attr-defined]
        sys.modules["webview"] = wv


_install_hardware_and_ui_stubs()

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app  # noqa: E402
from builtin_18_looks import BUILTIN_18_LOOKS  # noqa: E402
import lut_studio  # noqa: E402


# ---------------------------------------------------------------------------
# Independent stock-main reference implementations for exact parity checking
# ---------------------------------------------------------------------------

def _ref_trilinear(
    table: Any,
    size: int,
    r: float,
    g: float,
    b: float,
) -> tuple[float, float, float]:
    r = max(0.0, min(1.0, r)) * (size - 1)
    g = max(0.0, min(1.0, g)) * (size - 1)
    b = max(0.0, min(1.0, b)) * (size - 1)
    r0, g0, b0 = int(r), int(g), int(b)
    r1 = min(r0 + 1, size - 1)
    g1 = min(g0 + 1, size - 1)
    b1 = min(b0 + 1, size - 1)
    dr, dg, db = r - r0, g - g0, b - b0

    def at(ri: int, gi: int, bi: int) -> tuple[float, float, float]:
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


def _ref_solve_3x3(a_mat: list[list[float]], b_vec: list[float]) -> list[float]:
    m = [a_mat[i][:] + [b_vec[i]] for i in range(3)]
    for col in range(3):
        piv = max(range(col, 3), key=lambda r: abs(m[r][col]))
        m[col], m[piv] = m[piv], m[col]
        if abs(m[col][col]) < 1e-10:
            return [1.0 if col == i else 0.0 for i in range(3)]
        div = m[col][col]
        for j in range(col, 4):
            m[col][j] /= div
        for r in range(3):
            if r != col:
                fac = m[r][col]
                for j in range(col, 4):
                    m[r][j] -= fac * m[col][j]
    return [m[0][3], m[1][3], m[2][3]]


def _ref_fit_color_matrix(
    samples_in: list[tuple[float, float, float]],
    samples_out: list[tuple[float, float, float]],
) -> list[int]:
    xtx = [[0.0] * 3 for _ in range(3)]
    xty = [[0.0] * 3 for _ in range(3)]
    for inp, outp in zip(samples_in, samples_out):
        for i in range(3):
            for j in range(3):
                xtx[i][j] += inp[i] * inp[j]
            for c in range(3):
                xty[c][i] += inp[i] * outp[c]
    for i in range(3):
        xtx[i][i] += 1e-3
        xty[i][i] += 1e-3
    mat: list[int] = []
    for c in range(3):
        row = _ref_solve_3x3(xtx, xty[c])
        for v in row:
            mat.append(max(-4096, min(4096, int(round(v * 1024.0)))))
    return mat


def _ref_build_residual_grid(
    table: list[tuple[float, float, float]],
    size: int,
    matrix: list[int],
) -> list[int]:
    def clamp(v: float, lo: float, hi: float) -> float:
        return lo if v < lo else hi if v > hi else v

    grid: list[int] = []
    for yi in range(5):
        y_in = yi * 0.25
        for cbi in range(-4, 5):
            cb_in = cbi * 0.10
            for cri in range(-4, 5):
                cr_in = cri * 0.10
                r_in, g_in, b_in = lut_studio._ycbcr709_to_rgb(y_in, cb_in, cr_in)
                r_in = clamp(r_in, 0.0, 1.0)
                g_in = clamp(g_in, 0.0, 1.0)
                b_in = clamp(b_in, 0.0, 1.0)

                ro, go, bo = _ref_trilinear(table, size, r_in, g_in, b_in)
                mr = (matrix[0] * r_in + matrix[1] * g_in + matrix[2] * b_in) / 1024.0
                mg = (matrix[3] * r_in + matrix[4] * g_in + matrix[5] * b_in) / 1024.0
                mb = (matrix[6] * r_in + matrix[7] * g_in + matrix[8] * b_in) / 1024.0
                mr = clamp(mr, 0.0, 1.0)
                mg = clamp(mg, 0.0, 1.0)
                mb = clamp(mb, 0.0, 1.0)

                y_tgt, cb_tgt, cr_tgt = lut_studio._rgb_to_ycbcr709(ro, go, bo)
                y_mat, cb_mat, cr_mat = lut_studio._rgb_to_ycbcr709(mr, mg, mb)

                dy = max(-63, min(63, int(round((y_tgt - y_mat) * 64.0))))
                dcb = max(-63, min(63, int(round((cb_tgt - cb_mat) * 127.0))))
                dcr = max(-63, min(63, int(round((cr_tgt - cr_mat) * 127.0))))
                word = ((dcr & 0x7F) << 16) | ((dcb & 0x7F) << 8) | (dy & 0x7F)
                grid.append(word)
    return grid


def _ref_parse_cube_file(path: str) -> dict[str, Any]:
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
        gamma: list[int] = []
        for i in range(96):
            v = i / 95.0
            ro, go, bo = _ref_trilinear(table, size_3d, v, v, v)
            lum = 0.2126 * ro + 0.7152 * go + 0.0722 * bo
            gamma.append(max(0, min(1023, int(round(lum * 1023.0)))))
        s_in, s_out = [], []
        pts = (0.2, 0.4, 0.6, 0.8)
        for r in pts:
            for g in pts:
                for b in pts:
                    s_in.append((r, g, b))
                    s_out.append(_ref_trilinear(table, size_3d, r, g, b))
        matrix = _ref_fit_color_matrix(s_in, s_out)
        grid = _ref_build_residual_grid(table, size_3d, matrix)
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
        raise ValueError(f"Invalid LUT in {p.name}")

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


def _ref_pack_zvlook_bin(looks: list[dict[str, Any]]) -> bytes:
    if not looks:
        raise ValueError("Danh sách LUT trống!")
    items = looks[: lut_studio.ZVC_MAX_SLOTS]
    body = bytearray()
    body += lut_studio.ZVC_HDR_MAGIC
    body += struct.pack("<III", 1, len(items), lut_studio.ZVC_REC_BYTES)

    seen_ids: set[bytes] = set()
    for idx, lk in enumerate(items):
        rec = bytearray(lut_studio.ZVC_REC_BYTES)
        raw_id = (lk.get("id") or f"look_{idx+1}").encode("ascii", errors="ignore")[:28]
        if not raw_id:
            raw_id = f"look_{idx+1}".encode("ascii")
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

        mat = [
            max(-4096, min(4096, int(v)))
            for v in (lk.get("matrix") or [1024, 0, 0, 0, 1024, 0, 0, 0, 1024])[:9]
        ]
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

        gam = [
            max(0, min(1023, int(v)))
            for v in (lk.get("gamma") or lut_studio._make_s_curve(1.0))[:96]
        ]
        while len(gam) < 96:
            gam.append(1023)
        struct.pack_into("<96I", rec, 148, *gam)

        grid = [int(v) & 0x007F7F7F for v in (lk.get("grid") or [0] * 405)[:405]]
        while len(grid) < 405:
            grid.append(0)
        struct.pack_into("<405I", rec, 532, *grid)

        rcrc = zlib.crc32(rec[: lut_studio.ZVC_REC_BYTES - 4]) & 0xFFFFFFFF
        struct.pack_into("<I", rec, lut_studio.ZVC_REC_BYTES - 4, rcrc)
        body += rec

    fcrc = zlib.crc32(body) & 0xFFFFFFFF
    body += struct.pack("<I", fcrc)
    return bytes(body)


def _ref_parse_bin_file(path: str) -> list[dict[str, Any]]:
    p = Path(path)
    buf = p.read_bytes()
    ver, cnt, rsz = struct.unpack_from("<III", buf, 8)
    assert ver == 1 and rsz == lut_studio.ZVC_REC_BYTES
    looks: list[dict[str, Any]] = []
    for i in range(cnt):
        rec = buf[20 + i * lut_studio.ZVC_REC_BYTES : 20 + (i + 1) * lut_studio.ZVC_REC_BYTES]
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


def _write_nonlinear_cube_3d(path: Path, size: int, seed: int) -> None:
    """Write a rich 3D .cube LUT with cross-channel color shift, S-curve, and saturation."""
    lines = [
        f'TITLE "Film_{size}x{size}_{seed}"',
        "# Generated deterministic 3D LUT fixture",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
        f"LUT_3D_SIZE {size}",
    ]
    denom = float(size - 1)
    phase = 0.25 * (seed + 1)
    for bi in range(size):
        b = bi / denom
        for gi in range(size):
            g = gi / denom
            for ri in range(size):
                r = ri / denom
                # Non-separable 3D film response (exercises residual grid + matrix + gamma)
                ro = (r ** 0.92) * 0.94 + 0.06 * g - 0.03 * b + 0.03 * math.sin(phase + r * 3.1 + b)
                go = (g ** 1.05) * 0.93 + 0.04 * r + 0.03 * b + 0.02 * math.cos(phase + g * 2.7)
                bo = (b ** 1.12) * 0.90 - 0.04 * r + 0.08 * g + 0.025 * (1.0 - r * g)
                lines.append(f"{ro:.6f} {go:.6f} {bo:.6f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class _CountingTable:
    """Sequence wrapper around a 3D LUT table that counts exact __getitem__ fetches."""
    def __init__(self, rows: list[tuple[float, float, float]]) -> None:
        self._rows = rows
        self.fetches = 0

    def __len__(self) -> int:
        return len(self._rows)

    def __getitem__(self, idx: int) -> tuple[float, float, float]:
        self.fetches += 1
        return self._rows[idx]


def _find_node_playwright_env() -> dict[str, str] | None:
    """Locate Node.js + Playwright + headless Chromium browser binaries if available."""
    node_bin = shutil.which("node")
    if not node_bin:
        return None

    candidate_pw_dirs: list[Path] = []
    if os.environ.get("PLAYWRIGHT_PW_DIR"):
        candidate_pw_dirs.append(Path(os.environ["PLAYWRIGHT_PW_DIR"]))
    fixed_pw = Path(
        "/private/tmp/claude-501/-Users-vortex--local-share-vortex-task-desk-mac-and-devices/"
        "95be9511-0ff5-42f2-a807-167d9e2d5b05/scratchpad/hunt/render/pw"
    )
    if fixed_pw.exists():
        candidate_pw_dirs.append(fixed_pw)
    for match in sorted(glob.glob("/private/tmp/claude-501/*/*/scratchpad/**/pw", recursive=True)):
        p = Path(match)
        if p not in candidate_pw_dirs:
            candidate_pw_dirs.append(p)

    for pw_dir in candidate_pw_dirs:
        nm = pw_dir / "node_modules"
        br = pw_dir / "browsers"
        if (nm / "playwright").is_dir() and br.is_dir():
            env = dict(os.environ)
            env["NODE_PATH"] = str(nm) + (os.pathsep + env["NODE_PATH"] if env.get("NODE_PATH") else "")
            env["PLAYWRIGHT_BROWSERS_PATH"] = str(br)
            probe = subprocess.run(
                [node_bin, "-e", "require('playwright')"],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            if probe.returncode == 0:
                return env

    # Also check ambient NODE_PATH / global playwright
    probe = subprocess.run(
        [node_bin, "-e", "require('playwright')"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if probe.returncode == 0:
        return dict(os.environ)
    return None


class TestUsbStubGuard(unittest.TestCase):
    def test_real_usb_is_blocked(self) -> None:
        import usb.core  # type: ignore[import-not-found]
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.core.find()
        res = app.Api().check_usb()
        self.assertFalse(res["connected"])
        self.assertIn("REAL USB BLOCKED", res["mode"])


class TestLutStudioParityAndRecordCache(unittest.TestCase):
    def test_trilinear_bit_identical_and_sparse_corner_fetches(self) -> None:
        rng = random.Random(20261225)
        for size in (17, 33, 65):
            raw_table = [
                (rng.uniform(-0.1, 1.1), rng.uniform(-0.1, 1.1), rng.uniform(-0.1, 1.1))
                for _ in range(size ** 3)
            ]
            ct = _CountingTable(raw_table)
            step = 1.0 / (size - 1)

            # Exact grid nodes (including 0.0, 1.0, and out-of-range clamped coordinates) -> 1 fetch
            node_coords = [
                (0.0, 0.0, 0.0),
                (1.0, 1.0, 1.0),
                (-0.35, 1.42, 0.0),
                (3 * step, 7 * step, 11 * step),
            ]
            for r, g, b in node_coords:
                # Choose exact floating grid coordinate k / (size - 1) where k / (size - 1) * (size - 1) == k
                ct.fetches = 0
                got = lut_studio._trilinear(ct, size, r, g, b)  # type: ignore[arg-type]
                ref = _ref_trilinear(raw_table, size, r, g, b)
                self.assertEqual(got, ref)
                if (
                    (max(0.0, min(1.0, r)) * (size - 1)).is_integer()
                    and (max(0.0, min(1.0, g)) * (size - 1)).is_integer()
                    and (max(0.0, min(1.0, b)) * (size - 1)).is_integer()
                ):
                    self.assertEqual(ct.fetches, 1)

            # Exact edge (1 fractional axis: R, G, or B) -> 2 fetches
            for r, g, b in ((0.5 / (size - 1), 0.0, 1.0), (0.0, 1.5 / (size - 1), 0.0), (1.0, 0.0, 2.25 / (size - 1))):
                ct.fetches = 0
                got = lut_studio._trilinear(ct, size, r, g, b)  # type: ignore[arg-type]
                ref = _ref_trilinear(raw_table, size, r, g, b)
                self.assertEqual(got, ref)
                self.assertEqual(ct.fetches, 2)

            # Exact face (2 fractional axes) -> 4 fetches
            for r, g, b in (
                (0.5 / (size - 1), 1.25 / (size - 1), 0.0),
                (0.0, 1.25 / (size - 1), 2.75 / (size - 1)),
                (0.5 / (size - 1), 1.0, 2.75 / (size - 1)),
            ):
                ct.fetches = 0
                got = lut_studio._trilinear(ct, size, r, g, b)  # type: ignore[arg-type]
                ref = _ref_trilinear(raw_table, size, r, g, b)
                self.assertEqual(got, ref)
                self.assertEqual(ct.fetches, 4)

            # Cell interior (3 fractional axes) -> 8 fetches & 0-ULP bit parity
            for _ in range(150):
                r = rng.uniform(-0.2, 1.2)
                g = rng.uniform(-0.2, 1.2)
                b = rng.uniform(-0.2, 1.2)
                ct.fetches = 0
                got = lut_studio._trilinear(ct, size, r, g, b)  # type: ignore[arg-type]
                ref = _ref_trilinear(raw_table, size, r, g, b)
                self.assertEqual(got, ref)
                self.assertLessEqual(ct.fetches, 8)

    def test_fit_color_matrix_std64_and_custom_fallback_parity(self) -> None:
        rng = random.Random(9911)
        pts = (0.2, 0.4, 0.6, 0.8)
        std_in = [(r, g, b) for r in pts for g in pts for b in pts]
        for _ in range(100):
            s_out = [
                (rng.uniform(-0.5, 1.5), rng.uniform(-0.5, 1.5), rng.uniform(-0.5, 1.5))
                for _ in range(64)
            ]
            self.assertEqual(
                lut_studio._fit_color_matrix(std_in, s_out),
                _ref_fit_color_matrix(std_in, s_out),
            )

        # Fallback path: non-standard lattice and truncated samples_out
        custom_in = [(rng.random(), rng.random(), rng.random()) for _ in range(25)]
        custom_out = [(rng.random(), rng.random(), rng.random()) for _ in range(25)]
        self.assertEqual(
            lut_studio._fit_color_matrix(custom_in, custom_out),
            _ref_fit_color_matrix(custom_in, custom_out),
        )
        short_out = custom_out[:10]
        self.assertEqual(
            lut_studio._fit_color_matrix(std_in, short_out),
            _ref_fit_color_matrix(std_in, short_out),
        )

    def test_cube_17_33_65_and_1d_exact_look_dict_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            for idx, size in enumerate((17, 33, 65)):
                cpath = tdir / f"test_look_{size}.cube"
                _write_nonlinear_cube_3d(cpath, size, seed=idx + 7)
                got = lut_studio.parse_cube_file(str(cpath))
                ref = _ref_parse_cube_file(str(cpath))
                self.assertEqual(got, ref, msg=f"Mismatch on {size}^3 .cube")

            # Also verify 1D .cube
            c1d = tdir / "curve_1d.cube"
            lines = ['TITLE "Tone 1D"', "LUT_1D_SIZE 64"] + [
                f"{(i / 63.0) ** 1.18:.6f} {(i / 63.0) ** 1.05:.6f} {(i / 63.0) ** 0.92:.6f}"
                for i in range(64)
            ]
            c1d.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.assertEqual(lut_studio.parse_cube_file(str(c1d)), _ref_parse_cube_file(str(c1d)))

    def test_pack_and_parse_zvlook_bin_byte_for_byte_and_mutations(self) -> None:
        lut_studio._PACKED_REC_CACHE.clear()
        looks = lut_studio.get_builtin_presets()

        # Cold & warm pack parity on all 18 built-in looks
        cold_bytes = lut_studio.pack_zvlook_bin(looks)
        warm_bytes = lut_studio.pack_zvlook_bin(looks)
        ref_bytes = _ref_pack_zvlook_bin(looks)
        self.assertEqual(cold_bytes, ref_bytes)
        self.assertEqual(warm_bytes, ref_bytes)

        # Fresh get_builtin_presets() copies hit cache and match byte-for-byte
        fresh_looks = lut_studio.get_builtin_presets()
        self.assertEqual(lut_studio.pack_zvlook_bin(fresh_looks), ref_bytes)

        # Verify parse_bin_file parity
        with tempfile.TemporaryDirectory() as tmp:
            bpath = Path(tmp) / "ABAYCINE.BIN"
            bpath.write_bytes(warm_bytes)
            self.assertEqual(lut_studio.parse_bin_file(str(bpath)), _ref_parse_bin_file(str(bpath)))

        # In-place mutation safety on EVERY single field of a cached Look dict
        mutations = [
            ("grid[200]", lambda d: d["grid"].__setitem__(200, (d["grid"][200] ^ 0x00341205) & 0x007F7F7F)),
            ("grid[0] unmasked", lambda d: d["grid"].__setitem__(0, -123456789)),
            ("matrix[0]", lambda d: d["matrix"].__setitem__(0, 1337)),
            ("matrix[2] clamp", lambda d: d["matrix"].__setitem__(2, -99999)),
            ("gamma[5]", lambda d: d["gamma"].__setitem__(5, 777)),
            ("gamma[95] clamp", lambda d: d["gamma"].__setitem__(95, 99999)),
            ("chroma[0] neg clamp", lambda d: d["chroma"].__setitem__(0, -999)),
            ("chroma[4] pos clamp", lambda d: d["chroma"].__setitem__(4, 999)),
            ("name utf8", lambda d: d.__setitem__("name", "Màu Phim Điện Ảnh Việt Nam Rất Đẹp 2026 " * 3)),
            ("has_grid flip", lambda d: d.__setitem__("has_grid", 0 if d["has_grid"] else 1)),
            ("id change", lambda d: d.__setitem__("id", "mutated_slot_id")),
        ]
        for label, mut_fn in mutations:
            mut_fn(looks[3])
            got_mut = lut_studio.pack_zvlook_bin(looks)
            ref_mut = _ref_pack_zvlook_bin(looks)
            self.assertEqual(got_mut, ref_mut, msg=f"Mutation not detected or mismatched: {label}")
            # Second warm call after mutation must also match
            self.assertEqual(lut_studio.pack_zvlook_bin(looks), ref_mut)

        # Duplicate IDs, non-ASCII IDs, minimal raw dicts, short/long sequences, tuples, generators
        edge_looks: list[dict[str, Any]] = [
            {"id": "dup_look", "name": "First Dup"},
            {"id": "dup_look", "name": "Second Dup"},
            {"id": "dup_look_1", "name": "Explicit Collision"},
            {"id": "dup_look", "name": "Third Dup"},
            {"id": "tiếng_việt_100%", "name": ""},
            {"id": "仅中文", "name": ""},  # strips to empty ASCII -> fallback look_{idx+1}
            {},  # completely empty minimal dict
            {
                "id": "short_fields",
                "matrix": [500, -500],
                "chroma": [-300, 300],
                "gamma": [-10, 512, 2048],
                "has_grid": True,
                "grid": [0xFFFFFFFF, 0x00112233],
            },
            {
                "id": "tuple_fields",
                "name": "Tuple Look",
                "matrix": tuple(BUILTIN_18_LOOKS[0]["matrix"]),
                "chroma": tuple(BUILTIN_18_LOOKS[0]["chroma"]),
                "gamma": tuple(BUILTIN_18_LOOKS[0]["gamma"]),
                "has_grid": 1,
                "grid": tuple(BUILTIN_18_LOOKS[0]["grid"]),
            },
            {
                "id": "gen_fields",
                "matrix": [1024, 0, 0, 0, 1024, 0, 0, 0, 1024, 999],
                "chroma": [0] * 12,
                "gamma": list(range(120)),
                "grid": [i * 3 for i in range(420)],
            },
        ]
        self.assertEqual(lut_studio.pack_zvlook_bin(edge_looks), _ref_pack_zvlook_bin(edge_looks))
        self.assertEqual(lut_studio.pack_zvlook_bin(edge_looks), _ref_pack_zvlook_bin(edge_looks))

        with self.assertRaises(ValueError):
            lut_studio.pack_zvlook_bin([])

        # Verify cache eviction bound (<= 256 entries)
        for i in range(310):
            lut_studio.pack_zvlook_bin([{"id": f"evict_test_{i:04d}", "name": f"Look {i}"}])
        self.assertLessEqual(len(lut_studio._PACKED_REC_CACHE), 256)


_BROWSER_TEST_JS = r"""
const { chromium } = require('playwright');
const fs = require('fs');

(async () => {
  const htmlPath = process.env.TEST_UI_HTML;
  const looksJsonPath = process.env.TEST_LOOKS_JSON;
  const html = fs.readFileSync(htmlPath, 'utf8');
  const builtinLooks = JSON.parse(fs.readFileSync(looksJsonPath, 'utf8'));

  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
    await page.setContent(html, { waitUntil: 'domcontentloaded' });

    const report = await page.evaluate(async (looksData) => {
      // Reference stock renderPreview pixel computer (on an isolated reference canvas)
      const refCanvas = document.createElement('canvas');
      const liveCanvas = document.getElementById('lutCanvas');
      refCanvas.width = liveCanvas.width;
      refCanvas.height = liveCanvas.height;
      const refCtx = refCanvas.getContext('2d');

      function stockRenderPixels(lk, strPct, splitOn, splitPct, photoImg) {
        const w = refCanvas.width, h = refCanvas.height;
        const str = Number(strPct) / 100;
        const splitRatio = splitOn ? Number(splitPct) / 100 : 0;
        refCtx.clearRect(0, 0, w, h);
        if (photoImg) {
          refCtx.fillStyle = '#0a0d13';
          refCtx.fillRect(0, 0, w, h);
          const scale = Math.max(w / photoImg.width, h / photoImg.height);
          const dw = photoImg.width * scale;
          const dh = photoImg.height * scale;
          refCtx.drawImage(photoImg, (w - dw) / 2, (h - dh) / 2, dw, dh);
        } else {
          drawBaseScene(refCtx, w, h);
        }
        const splitX = Math.round(w * splitRatio);
        const img = refCtx.getImageData(0, 0, w, h);
        const d = img.data;
        for (let y = 0; y < h; y++) {
          for (let x = splitX; x < w; x++) {
            const i = (y * w + x) * 4;
            const [r, g, b] = applyLutRgb(d[i], d[i + 1], d[i + 2], lk, str);
            d[i] = r; d[i + 1] = g; d[i + 2] = b;
          }
        }
        refCtx.putImageData(img, 0, 0);
        if (splitOn) {
          refCtx.strokeStyle = 'rgba(255,255,255,0.85)';
          refCtx.lineWidth = 2;
          refCtx.beginPath();
          refCtx.moveTo(splitX, 0);
          refCtx.lineTo(splitX, h);
          refCtx.stroke();
        }
        return refCtx.getImageData(0, 0, w, h).data;
      }

      function countDiffBytes(a, b) {
        if (a.length !== b.length) return -1;
        let diff = 0;
        for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) diff++;
        return diff;
      }

      // 1. Load all 18 built-in looks into UI state
      looks = JSON.parse(JSON.stringify(looksData));
      const liveCtx = liveCanvas.getContext('2d');
      const w = liveCanvas.width, h = liveCanvas.height;

      const states = [
        { str: 100, splitOn: true, split: 50 },
        { str: 37,  splitOn: true, split: 50 },
        { str: 0,   splitOn: true, split: 50 },
        { str: 100, splitOn: false, split: 50 }, // verify no split line leak when splitOn=false!
        { str: 37,  splitOn: true, split: 0 },
        { str: 37,  splitOn: true, split: 100 },
      ];

      let lutChecks = 0;
      for (let idx = 0; idx < looks.length; idx++) {
        selectedIdx = idx;
        for (const st of states) {
          document.getElementById('slStr').value = String(st.str);
          document.getElementById('chkSplit').checked = st.splitOn;
          document.getElementById('slSplit').value = String(st.split);
          renderPreview();
          const got = liveCtx.getImageData(0, 0, w, h).data;
          const exp = stockRenderPixels(looks[idx], st.str, st.splitOn, st.split, null);
          const diff = countDiffBytes(got, exp);
          if (diff !== 0) {
            throw new Error(`Chart RGBA mismatch at look ${idx} (${looks[idx].id}) state ${JSON.stringify(st)}: ${diff} byte diffs`);
          }
          lutChecks++;
        }
      }

      // Verify SVG & matGrid DOM nodes are NOT rebuilt on Strength/Split slider changes,
      // and ARE rebuilt when Look or in-place matrix/gamma changes.
      selectedIdx = 2;
      document.getElementById('slStr').value = '100';
      document.getElementById('chkSplit').checked = true;
      document.getElementById('slSplit').value = '50';
      renderPreview();
      const polyBefore = document.querySelector('#curveSvg polyline');
      const cellBefore = document.querySelector('#matGrid .mat-cell');
      document.getElementById('slStr').value = '42';
      document.getElementById('slSplit').value = '25';
      renderPreview();
      if (document.querySelector('#curveSvg polyline') !== polyBefore) {
        throw new Error('curveSvg DOM was unexpectedly rebuilt on Strength/Split drag');
      }
      if (document.querySelector('#matGrid .mat-cell') !== cellBefore) {
        throw new Error('matGrid DOM was unexpectedly rebuilt on Strength/Split drag');
      }

      // In-place matrix & gamma mutation on same Look object
      looks[2].matrix[0] += 111;
      looks[2].gamma[10] = Math.min(1023, looks[2].gamma[10] + 77);
      renderPreview();
      if (document.querySelector('#curveSvg polyline') === polyBefore) {
        throw new Error('curveSvg DOM did not update after in-place gamma mutation');
      }
      if (document.querySelector('#matGrid .mat-cell') === cellBefore) {
        throw new Error('matGrid DOM did not update after in-place matrix mutation');
      }
      const mutGot = liveCtx.getImageData(0, 0, w, h).data;
      const mutExp = stockRenderPixels(looks[2], 42, true, 25, null);
      if (countDiffBytes(mutGot, mutExp) !== 0) {
        throw new Error('RGBA mismatch after in-place Look matrix/gamma mutation');
      }

      // 2. Test 24 MP (6000x4000) and 100 MP (12000x8333) custom photos + zero drawImage/getImageData on drags
      async function makeLargePhoto(pw, ph, c0, c1, c2) {
        // Generate an actual large Image via SVG data URL rasterized at pw x ph!
        const svgStr = `<svg xmlns="http://www.w3.org/2000/svg" width="${pw}" height="${ph}" viewBox="0 0 100 100" preserveAspectRatio="none">
          <defs>
            <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0%" stop-color="${c0}"/>
              <stop offset="50%" stop-color="${c1}"/>
              <stop offset="100%" stop-color="${c2}"/>
            </linearGradient>
          </defs>
          <rect width="100" height="100" fill="url(#g)"/>
          <circle cx="35" cy="48" r="22" fill="#e6b08a"/>
          <rect x="60" y="20" width="28" height="55" fill="#2962ff"/>
        </svg>`;
        const blob = new Blob([svgStr], { type: 'image/svg+xml' });
        const url = URL.createObjectURL(blob);
        const img = new Image();
        await new Promise((resolve, reject) => {
          img.onload = resolve;
          img.onerror = reject;
          img.src = url;
        });
        URL.revokeObjectURL(url);
        return img;
      }

      for (const [pw, ph, label] of [[6000, 4000, '24MP'], [12000, 8333, '100MP']]) {
        const bigImg = await makeLargePhoto(pw, ph, '#d9534f', '#5cb85c', '#428bca');
        if (bigImg.width !== pw || bigImg.height !== ph) {
          throw new Error(`Expected ${pw}x${ph} photo, got ${bigImg.width}x${bigImg.height}`);
        }
        customPhotoImg = bigImg;
        selectedIdx = 0;
        document.getElementById('slStr').value = '100';
        document.getElementById('chkSplit').checked = true;
        document.getElementById('slSplit').value = '50';
        renderPreview();

        // Spy on offCtx.drawImage, offCtx.getImageData, and liveCtx.drawImage/getImageData during drags
        let drawCalls = 0, readCalls = 0;
        const origOffDraw = lutPreviewCache.offCtx.drawImage;
        const origOffRead = lutPreviewCache.offCtx.getImageData;
        const origLiveDraw = liveCtx.drawImage;
        const origLiveRead = liveCtx.getImageData;
        lutPreviewCache.offCtx.drawImage = function(...a) { drawCalls++; return origOffDraw.apply(this, a); };
        lutPreviewCache.offCtx.getImageData = function(...a) { readCalls++; return origOffRead.apply(this, a); };
        liveCtx.drawImage = function(...a) { drawCalls++; return origLiveDraw.apply(this, a); };
        liveCtx.getImageData = function(...a) { readCalls++; return origLiveRead.apply(this, a); };

        try {
          for (const [lkIdx, strVal, splitOnVal, splitVal] of [
            [0, 37, true, 50],
            [0, 37, true, 0],
            [0, 37, true, 80],
            [0, 37, false, 80],
            [4, 73, true, 40],
          ]) {
            selectedIdx = lkIdx;
            document.getElementById('slStr').value = String(strVal);
            document.getElementById('chkSplit').checked = splitOnVal;
            document.getElementById('slSplit').value = String(splitVal);
            renderPreview();
          }
        } finally {
          lutPreviewCache.offCtx.drawImage = origOffDraw;
          lutPreviewCache.offCtx.getImageData = origOffRead;
          liveCtx.drawImage = origLiveDraw;
          liveCtx.getImageData = origLiveRead;
        }
        if (drawCalls !== 0 || readCalls !== 0) {
          throw new Error(`${label} slider drags invoked drawImage=${drawCalls}, getImageData=${readCalls}`);
        }

        const photoGot = liveCtx.getImageData(0, 0, w, h).data;
        const photoExp = stockRenderPixels(looks[4], 73, true, 40, bigImg);
        const pDiff = countDiffBytes(photoGot, photoExp);
        if (pDiff !== 0) {
          throw new Error(`${label} photo RGBA mismatch: ${pDiff} byte diffs`);
        }
      }

      // Reset to chart -> must drop cached customPhotoImg reference cleanly
      resetPreviewChart();
      if (customPhotoImg !== null || lutPreviewCache.photoImg !== null || lutPreviewCache.photoSrc !== '') {
        throw new Error('resetPreviewChart did not release lutPreviewCache.photoImg');
      }
      const resetGot = liveCtx.getImageData(0, 0, w, h).data;
      const resetExp = stockRenderPixels(looks[selectedIdx], 73, true, 40, null);
      if (countDiffBytes(resetGot, resetExp) !== 0) {
        throw new Error('RGBA mismatch after resetPreviewChart');
      }

      // 3. Sony SDS ADPCM encoder 100% byte-for-byte parity across diverse & adversarial signals
      function stockEncodeSonySds(floatSamples) {
        const nFrames = Math.ceil(floatSamples.length / SDS_SPF);
        const pcm = new Int16Array(nFrames * SDS_SPF);
        for (let i = 0; i < floatSamples.length; i++) {
          pcm[i] = Math.max(-32767, Math.min(32767, Math.round(floatSamples[i] * 32767)));
        }
        const extraPad = ((nFrames * SDS_BLOCK) % 512 === 0) ? 1 : 0;
        const out = new Uint8Array((nFrames + extraPad) * SDS_BLOCK);
        let prev = 0;
        const cand = new Uint8Array(SDS_BLOCK);
        const best = new Uint8Array(SDS_BLOCK);
        for (let f = 0; f < nFrames; f++) {
          const base = f * SDS_SPF;
          let zero = (prev === 0);
          if (zero) { for (let j = 0; j < SDS_SPF; j++) if (pcm[base + j] !== 0) { zero = false; break; } }
          if (zero) continue;
          let bestErr = Infinity, bestPrev = prev;
          for (let mode = 0; mode <= 1; mode++) {
            for (let sh = 0; sh <= 8; sh++) {
              let p = prev, err = 0;
              cand[0] = (mode << 4) | sh;
              const half = sh > 0 ? (1 << (sh - 1)) : 0;
              for (let j = 0; j < SDS_SPF; j++) {
                const target = pcm[base + j];
                const pred = mode === 0 ? 0 : Math.trunc((p * 15) / 16);
                const diff = target - pred;
                let q = sh === 0 ? diff : (diff >= 0 ? ((diff + half) >> sh) : -((-diff + half) >> sh));
                if (q < -128) q = -128; else if (q > 127) q = 127;
                let rec = pred + (q << sh);
                if (rec < -32768) rec = -32768; else if (rec > 32767) rec = 32767;
                const d = target - rec;
                err += d * d;
                cand[1 + j] = q & 0xff;
                p = rec;
              }
              if (err < bestErr) { bestErr = err; bestPrev = p; best.set(cand); }
            }
          }
          out.set(best, f * SDS_BLOCK);
          prev = bestPrev;
        }
        return out;
      }

      // Deterministic xorshift32 PRNG
      let seed = 0x12345678;
      function nextRand() {
        seed ^= seed << 13; seed ^= seed >>> 17; seed ^= seed << 5;
        return ((seed >>> 0) / 4294967295) * 2 - 1;
      }

      const signals = {
        empty: new Float32Array(0),
        silence_1f: new Float32Array(31),
        silence_512pad: new Float32Array(16 * 31), // 16*32 = 512 -> extraPad = 1
        tiny_1: Float32Array.from([0.42]),
        tiny_30: Float32Array.from({ length: 30 }, (_, i) => Math.sin(i * 0.5) * 0.7),
        tiny_32: Float32Array.from({ length: 32 }, (_, i) => (i % 2 ? -0.33 : 0.33)),
        shutter_1s: Float32Array.from({ length: 24000 }, (_, i) => {
          const t = i / 24000;
          const env = Math.exp(-t * 28) + 0.55 * Math.exp(-Math.max(0, t - 0.045) * 45) * (t >= 0.045 ? 1 : 0);
          return env * (0.65 * Math.sin(i * 0.83) + 0.35 * nextRand());
        }),
        sine_multi: Float32Array.from({ length: 7200 }, (_, i) =>
          0.6 * Math.sin(2 * Math.PI * 440 * i / 24000) + 0.35 * Math.cos(2 * Math.PI * 3100 * i / 24000)
        ),
        white_noise: Float32Array.from({ length: 9600 }, () => nextRand()),
        impulse: Float32Array.from({ length: 1500 }, (_, i) => (i % 97 === 0 ? 1.0 : (i % 97 === 1 ? -1.0 : 0.0))),
        clipping: Float32Array.from({ length: 2400 }, (_, i) => Math.sin(i * 0.19) * 4.5),
      };

      let sdsBytesChecked = 0;
      for (const [name, sig] of Object.entries(signals)) {
        const got = encodeSonySds(sig);
        const exp = stockEncodeSonySds(sig);
        if (countDiffBytes(got, exp) !== 0) {
          throw new Error(`encodeSonySds byte mismatch on signal '${name}'`);
        }
        sdsBytesChecked += got.length;
      }

      // 4. rebuildSoundBin: Gain/Fade skip OfflineAudioContext, 24kHz bypasses OfflineAudioContext,
      // and out-of-order async startRendering completions are cleanly discarded.
      let offCtxConstructs = 0;
      const OrigOfflineAudioContext = window.OfflineAudioContext;
      let interceptMode = 'normal';
      const pendingRenders = [];

      window.OfflineAudioContext = function(...args) {
        offCtxConstructs++;
        const instance = new OrigOfflineAudioContext(...args);
        if (interceptMode === 'manual') {
          const origStart = instance.startRendering.bind(instance);
          instance.startRendering = function() {
            const realPromise = origStart();
            let gateResolve;
            const gate = new Promise((res) => { gateResolve = res; });
            pendingRenders.push({
              release: async () => {
                const buf = await realPromise;
                gateResolve(buf);
              },
            });
            return gate;
          };
        }
        return instance;
      };
      window.OfflineAudioContext.prototype = OrigOfflineAudioContext.prototype;

      // 4a. 48 kHz clip: initial rebuild uses 1 OfflineAudioContext; Gain & Fade drags use 0!
      snd.rate = 48000;
      snd.mono = Float32Array.from({ length: 24000 }, (_, i) => Math.sin(i * 0.21) * 0.75 + Math.cos(i * 0.07) * 0.2);
      snd.startMs = 10;
      snd.durMs = 200;
      snd.gainDb = -1.0;
      snd.fadeMs = 5;
      snd._resCache = null;

      offCtxConstructs = 0;
      await rebuildSoundBin();
      if (offCtxConstructs !== 1) {
        throw new Error(`Expected 1 OfflineAudioContext on initial 48kHz build, got ${offCtxConstructs}`);
      }

      // Compute stock reference for Gain=-4.5, Fade=18
      async function stockRebuildBin(mono, rate, startMs, durMs, gainDb, fadeMs) {
        const s0 = Math.min(mono.length - 1, Math.floor((startMs * rate) / 1000));
        const cnt = Math.max(1, Math.min(mono.length - s0, Math.floor((durMs * rate) / 1000)));
        const slice = mono.subarray(s0, s0 + cnt);
        const outRate = 24000;
        const outFrames = Math.max(1, Math.round((slice.length / rate) * outRate));
        const offCtx = new OrigOfflineAudioContext(1, outFrames, outRate);
        const buf = offCtx.createBuffer(1, slice.length, rate);
        buf.copyToChannel(slice, 0);
        const src = offCtx.createBufferSource();
        src.buffer = buf; src.connect(offCtx.destination); src.start(0);
        const rendered = await offCtx.startRendering();
        const y = new Float32Array(rendered.getChannelData(0));
        let peak = 0;
        for (let i = 0; i < y.length; i++) if (Math.abs(y[i]) > peak) peak = Math.abs(y[i]);
        const g = Math.pow(10, gainDb / 20) / (peak || 1);
        for (let i = 0; i < y.length; i++) y[i] *= g;
        const nf = Math.min(y.length, Math.max(0, Math.floor((outRate * fadeMs) / 1000)));
        for (let i = 0; i < nf; i++) y[y.length - nf + i] *= 1 - (i + 1) / nf;
        return stockEncodeSonySds(y);
      }

      offCtxConstructs = 0;
      snd.gainDb = -4.5;
      await rebuildSoundBin();
      snd.fadeMs = 18;
      await rebuildSoundBin();
      if (offCtxConstructs !== 0) {
        throw new Error(`Expected 0 OfflineAudioContext on Gain/Fade drags, got ${offCtxConstructs}`);
      }
      const ref48Bin = await stockRebuildBin(snd.mono, 48000, 10, 200, -4.5, 18);
      if (countDiffBytes(snd.bin, ref48Bin) !== 0) {
        throw new Error('48kHz Gain/Fade cached rebuildSoundBin output differs from stock');
      }

      // 4b. 24 kHz clip: bypasses OfflineAudioContext synchronously (0 OfflineAudioContext constructs!)
      offCtxConstructs = 0;
      snd.rate = 24000;
      snd.mono = signals.shutter_1s;
      snd.startMs = 15;
      snd.durMs = 180;
      snd.gainDb = -2.0;
      snd.fadeMs = 8;
      await rebuildSoundBin();
      if (offCtxConstructs !== 0) {
        throw new Error(`Expected 0 OfflineAudioContext for 24kHz native audio, got ${offCtxConstructs}`);
      }
      const ref24Bin = await stockRebuildBin(snd.mono, 24000, 15, 180, -2.0, 8);
      if (countDiffBytes(snd.bin, ref24Bin) !== 0) {
        throw new Error('24kHz synchronous bypass rebuildSoundBin output differs from stock');
      }

      // 4c. Out-of-order async completion race safety on 48 kHz trim changes
      interceptMode = 'manual';
      pendingRenders.length = 0;
      snd.rate = 48000;
      snd.mono = Float32Array.from({ length: 48000 }, (_, i) => Math.sin(i * 0.17) * 0.8);
      snd._resCache = null;

      // Launch slow Call #1 (durMs = 300)
      snd.startMs = 0;
      snd.durMs = 300;
      const pSlow = rebuildSoundBin();

      // Launch newer Call #2 (durMs = 120) before Call #1 finishes
      snd.startMs = 20;
      snd.durMs = 120;
      const pFast = rebuildSoundBin();

      if (pendingRenders.length !== 2) {
        throw new Error(`Expected 2 in-flight renders, got ${pendingRenders.length}`);
      }

      // Resolve Call #2 FIRST, then stale Call #1 SECOND!
      await pendingRenders[1].release();
      await pFast;
      const fastBinCopy = new Uint8Array(snd.bin);
      const fastBadge = document.getElementById('sndStatBadge').textContent;

      await pendingRenders[0].release();
      await pSlow;

      if (countDiffBytes(snd.bin, fastBinCopy) !== 0) {
        throw new Error('Stale async rebuildSoundBin overwrote newer snd.bin!');
      }
      if (document.getElementById('sndStatBadge').textContent !== fastBadge) {
        throw new Error('Stale async rebuildSoundBin overwrote newer sndStatBadge!');
      }
      const expRaceBin = await stockRebuildBin(snd.mono, 48000, 20, 120, snd.gainDb, snd.fadeMs);
      if (countDiffBytes(snd.bin, expRaceBin) !== 0) {
        throw new Error('Final race-protected snd.bin does not match Call #2 expected bytes');
      }

      return { lutChecks, sdsBytesChecked };
    }, builtinLooks);

    console.log(JSON.stringify({ ok: true, ...report }));
  } finally {
    await browser.close();
  }
})().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
"""


class TestChromiumUiLutPreviewAndSdsAudio(unittest.TestCase):
    def test_headless_chromium_lut_preview_sds_and_sound_cache_parity(self) -> None:
        pw_env = _find_node_playwright_env()
        if pw_env is None:
            self.skipTest("Node Playwright + Chromium not found in environment")

        node_bin = shutil.which("node")
        assert node_bin is not None
        ui_html = REPO_ROOT / "ui" / "index.html"
        self.assertTrue(ui_html.is_file())

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            looks_json = tdir / "looks.json"
            script_js = tdir / "verify_ui.js"
            looks_json.write_text(json.dumps(lut_studio.get_builtin_presets()), encoding="utf-8")
            script_js.write_text(_BROWSER_TEST_JS, encoding="utf-8")

            env = dict(pw_env)
            env["TEST_UI_HTML"] = str(ui_html)
            env["TEST_LOOKS_JSON"] = str(looks_json)

            proc = subprocess.run(
                [node_bin, str(script_js)],
                env=env,
                capture_output=True,
                text=True,
                timeout=90,
            )
            if proc.returncode != 0:
                self.fail(f"Headless Chromium verification failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")

            result = json.loads(proc.stdout.strip().splitlines()[-1])
            self.assertTrue(result["ok"])
            self.assertEqual(result["lutChecks"], 18 * 6)
            self.assertGreater(result["sdsBytesChecked"], 25000)


if __name__ == "__main__":
    unittest.main()
