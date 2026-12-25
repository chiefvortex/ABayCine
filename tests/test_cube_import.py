"""Equivalence, edge-case, and fuzz tests for lut_studio.parse_cube_file."""
from __future__ import annotations

import errno
import io
import random
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import lut_studio


def _ref_trilinear(
    table: list[tuple[float, float, float]],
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


def _ref_rgb_to_ycbcr709(r: float, g: float, b: float) -> tuple[float, float, float]:
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    cb = (b - y) / 1.8556
    cr = (r - y) / 1.5748
    return (y, cb, cr)


def _ref_ycbcr709_to_rgb(y: float, cb: float, cr: float) -> tuple[float, float, float]:
    r = y + 1.5748 * cr
    b = y + 1.8556 * cb
    g = (y - 0.2126 * r - 0.0722 * b) / 0.7152
    return (r, g, b)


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
                r_in, g_in, b_in = _ref_ycbcr709_to_rgb(y_in, cb_in, cr_in)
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

                y_tgt, cb_tgt, cr_tgt = _ref_rgb_to_ycbcr709(ro, go, bo)
                y_mat, cb_mat, cr_mat = _ref_rgb_to_ycbcr709(mr, mg, mb)

                dy = max(-63, min(63, int(round((y_tgt - y_mat) * 64.0))))
                dcb = max(-63, min(63, int(round((cb_tgt - cb_mat) * 127.0))))
                dcr = max(-63, min(63, int(round((cr_tgt - cr_mat) * 127.0))))
                word = ((dcr & 0x7F) << 16) | ((dcb & 0x7F) << 8) | (dy & 0x7F)
                grid.append(word)
    return grid


def _reference_parse_cube_file(path: str) -> dict[str, Any]:
    """Independent reference implementation of base b3fcd71 parse_cube_file."""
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


def _make_3d_rows(
    size: int,
    fmt: str = "%.6f",
    sep: str = " ",
    eol: str = "\n",
    shift: float = 0.0,
) -> list[str]:
    d = max(1, size - 1)
    coords = [i / d for i in range(size)]
    out: list[str] = []
    for b in coords:
        for g in coords:
            for r in coords:
                rv = min(1.0, (r ** 0.9) * 0.95 + 0.03 * g + shift)
                gv = g * 0.92 + 0.05 * b * r
                bv = (b ** 1.1) * 0.90 + 0.04 * r
                vals = (rv, gv, bv)
                out.append(sep.join(fmt % v for v in vals) + eol)
    return out


def _header_3d(size: int, title: str = 'Cinema Look 01', eol: str = "\n") -> list[str]:
    return [
        f'TITLE "{title}"{eol}',
        f"# synthetic test cube{eol}",
        f"LUT_3D_SIZE {size}{eol}",
        f"DOMAIN_MIN 0.0 0.0 0.0{eol}",
        f"DOMAIN_MAX 1.0 1.0 1.0{eol}",
    ]


class CubeImportParityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self._tmp.name)
        self._rows_17 = _make_3d_rows(17)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _capture(self, fn: Any, path: str) -> tuple[str, Any]:
        try:
            return ("ok", fn(path))
        except Exception as exc:
            return ("err", type(exc), str(exc))

    def _assert_parity(self, data: bytes, filename: str = "test_look.cube", msg: str = "") -> tuple[str, Any]:
        fpath = self.tmpdir / filename
        fpath.write_bytes(data)
        expected = self._capture(_reference_parse_cube_file, str(fpath))
        actual = self._capture(lut_studio.parse_cube_file, str(fpath))
        self.assertEqual(actual, expected, msg or f"Parity mismatch for {filename}")
        return actual

    def test_3d_sizes_17_33_65(self) -> None:
        for size in (17, 33, 65):
            with self.subTest(size=size):
                payload = "".join(_header_3d(size) + _make_3d_rows(size)).encode("utf-8")
                kind, res = self._assert_parity(payload, f"look_{size}.cube")
                self.assertEqual(kind, "ok")
                self.assertEqual(len(res["gamma"]), 96)
                self.assertEqual(len(res["matrix"]), 9)
                self.assertEqual(len(res["grid"]), 405)

    def test_lazy_rows_only_parses_sampled_entries(self) -> None:
        raw_rows = b"".join(r.encode("ascii") for r in _make_3d_rows(33))
        lazy = lut_studio._LazyRows(raw_rows)
        clean = lut_studio._validate_clean_chunk(raw_rows)
        self.assertIsNotNone(clean)
        assert clean is not None
        lazy.add_clean(0, len(raw_rows), clean[0], clean[1])
        self.assertEqual(len(lazy), 33 ** 3)
        _ = lut_studio._trilinear(lazy, 33, 0.25, 0.5, 0.75)
        self.assertLessEqual(len(lazy.cache), 8)
        self.assertEqual(lazy[-1], lazy[33 ** 3 - 1])
        with self.assertRaises(IndexError):
            _ = lazy[33 ** 3]
        with self.assertRaises(IndexError):
            _ = lazy[-(33 ** 3) - 1]

    def test_1d_luts_normal_short_extra(self) -> None:
        rows_1d = [f"{i / 1023:.6f} {(i / 1023) ** 1.1:.6f} {(i / 1023) * 0.95:.6f}\n" for i in range(1024)]
        normal = "".join(['TITLE "Curve 1D"\n', "LUT_1D_SIZE 1024\n", "LUT_1D_INPUT_RANGE 0 1\n"] + rows_1d).encode()
        kind, res = self._assert_parity(normal, "curve_1d.cube")
        self.assertEqual(kind, "ok")
        self.assertEqual(res["has_grid"], 0)

        extra = "".join(["LUT_1D_SIZE 256\n"] + rows_1d).encode()
        kind, _ = self._assert_parity(extra, "curve_1d_extra.cube")
        self.assertEqual(kind, "ok")

        short = "".join(["LUT_1D_SIZE 1024\n"] + rows_1d[:1023]).encode()
        kind, exc_type, exc_msg = self._assert_parity(short, "curve_1d_short.cube")  # type: ignore[misc]
        self.assertEqual(kind, "err")
        self.assertIs(exc_type, ValueError)
        self.assertEqual(exc_msg, "Không nhận diện được bảng LUT hợp lệ trong curve_1d_short.cube")

    def test_line_endings_and_chunk_boundaries(self) -> None:
        # CRLF (>135 KB, crosses 2 KB header chunk and multiple 64 KB chunks)
        crlf = "".join(_header_3d(17, eol="\r\n") + _make_3d_rows(17, eol="\r\n")).encode()
        self.assertEqual(self._assert_parity(crlf, "crlf.cube")[0], "ok")

        # Lone CR (>135 KB, crosses chunk boundaries without any \n)
        lone_cr = "".join(_header_3d(17, eol="\r") + _make_3d_rows(17, eol="\r")).encode()
        self.assertEqual(self._assert_parity(lone_cr, "lone_cr.cube")[0], "ok")

        # Mixed LF, CRLF, and lone CR inside same chunk
        mixed_rows = []
        for idx, row in enumerate(self._rows_17):
            stem = row[:-1]
            eol = "\n" if idx % 3 == 0 else ("\r\n" if idx % 3 == 1 else "\r")
            mixed_rows.append(stem + eol)
        mixed = "".join(_header_3d(17) + mixed_rows).encode()
        self.assertEqual(self._assert_parity(mixed, "mixed_eol.cube")[0], "ok")

        # CRLF straddling exact 2048-byte initial boundary (\r at 2047, \n at 2048)
        exact_hdr = b"# " + (b"a" * 2045) + b"\r\nLUT_3D_SIZE 17\r\n"
        self.assertEqual(exact_hdr[2047:2049], b"\r\n")
        exact_64k_body = "".join(_make_3d_rows(17, eol="\r\n")).encode()
        self.assertEqual(self._assert_parity(exact_hdr + exact_64k_body, "boundary_2k_crlf.cube")[0], "ok")

        # CRLF straddling exact 65536-byte clean-chunk boundary (\r at pos+65535, \n at pos+65536)
        # 16-byte CRLF rows ("0.00 0.00 0.00\r\n"): 4095 * 16 = 65520; one 17-byte row shifts by +1 -> 65537 (\r at 65535, \n at 65536)
        rows_16b = _make_3d_rows(17, fmt="%.2f", eol="\r\n")
        rows_16b[0] = " " + rows_16b[0]
        body_16b = "".join(rows_16b).encode()
        self.assertEqual(body_16b[65535:65537], b"\r\n")
        hdr_short = b"LUT_3D_SIZE 17\r\n" + (b"# " + b"b" * 2029 + b"\r\n")
        self.assertEqual(len(hdr_short), 2049)
        self.assertEqual(self._assert_parity(hdr_short + body_16b, "boundary_64k_crlf.cube")[0], "ok")

        # Missing trailing newline
        no_trailing_nl = "".join(_header_3d(17) + self._rows_17)[:-1].encode()
        self.assertEqual(self._assert_parity(no_trailing_nl, "no_nl.cube")[0], "ok")

    def test_bom_and_invalid_utf8(self) -> None:
        base_bytes = "".join(_header_3d(17) + self._rows_17).encode()
        # BOM before header comment/TITLE vs directly on LUT_3D_SIZE keyword
        self._assert_parity(b"\xef\xbb\xbf" + base_bytes, "bom_title.cube")
        self._assert_parity(
            b"\xef\xbb\xbfLUT_3D_SIZE 17\n" + "".join(self._rows_17).encode(),
            "bom_size.cube",
        )
        # BOM mid-table on a numeric row
        mid_bom = (
            "".join(_header_3d(17) + self._rows_17[:500]).encode()
            + b"\xef\xbb\xbf0.2 0.3 0.4\n"
            + "".join(self._rows_17[501:]).encode()
        )
        self._assert_parity(mid_bom, "bom_mid.cube")

        # Invalid UTF-8 bytes inside comments, standalone lines, and mid-number tokens
        bad_comment = (
            "".join(_header_3d(17) + self._rows_17[:900]).encode()
            + b"# \xff\xfe\xe2\x82 bad utf8\n"
            + "".join(self._rows_17[900:]).encode()
        )
        self.assertEqual(self._assert_parity(bad_comment, "bad_utf8_comment.cube")[0], "ok")

        bad_in_token = (
            "".join(_header_3d(17) + self._rows_17[:900]).encode()
            + b"0.1\xff25 0.2\xe2\x825 0.375\n"
            + "".join(self._rows_17[901:]).encode()
        )
        self.assertEqual(self._assert_parity(bad_in_token, "bad_utf8_token.cube")[0], "ok")

    def test_whitespace_variants(self) -> None:
        # Tabs, multiple spaces, leading/trailing spaces
        tab_cube = "".join(_header_3d(17) + _make_3d_rows(17, sep="\t")).encode()
        self.assertEqual(self._assert_parity(tab_cube, "tabs.cube")[0], "ok")

        spaced_cube = "".join(_header_3d(17) + ["   " + r.replace(" ", "   ") for r in self._rows_17]).encode()
        self.assertEqual(self._assert_parity(spaced_cube, "multi_space.cube")[0], "ok")

        # \v, \f, Unicode spaces (\u00a0, \u2003), \u2028 (line separator in splitlines, NOT readline!)
        for label, sep in (
            ("vt", "\x0b"),
            ("ff", "\x0c"),
            ("nbsp", "\u00a0"),
            ("emspace", "\u2003"),
            ("ls_u2028", "\u2028"),
            ("ps_u2029", "\u2029"),
        ):
            with self.subTest(sep=label):
                rows = [r.replace(" ", sep, 1) for r in self._rows_17]
                payload = "".join(_header_3d(17) + rows).encode("utf-8")
                self.assertEqual(self._assert_parity(payload, f"ws_{label}.cube")[0], "ok")

    def test_comments_and_blank_lines(self) -> None:
        # Mid-table comments and blank lines (including CRLF blanks)
        interleaved: list[str] = list(_header_3d(17))
        for idx, row in enumerate(self._rows_17):
            if idx % 200 == 0:
                interleaved.append("# mid-table comment 0.5 0.5 0.5\n")
                interleaved.append("\r\n")
                interleaved.append("   \t  \n")
            interleaved.append(row)
        self.assertEqual(self._assert_parity("".join(interleaved).encode(), "comments_blanks.cube")[0], "ok")

        # Inline trailing comment after 3 valid floats vs before 3rd float
        inline_after3 = list(self._rows_17)
        inline_after3[10] = "0.1 0.2 0.3 # inline trailing comment\n"
        self.assertEqual(
            self._assert_parity("".join(_header_3d(17) + inline_after3).encode(), "inline_after3.cube")[0],
            "ok",
        )

        inline_before3 = list(self._rows_17)
        inline_before3[10] = "0.1 0.2 # missing third float\n"
        self._assert_parity("".join(_header_3d(17) + inline_before3).encode(), "inline_before3.cube")

    def test_numeric_formats_and_special_tokens(self) -> None:
        # Negatives, + signs, scientific notation (pos/neg exponents), trailing/leading dots
        neg = "".join(_header_3d(17) + _make_3d_rows(17, shift=-0.05)).encode()
        self.assertEqual(self._assert_parity(neg, "neg.cube")[0], "ok")

        plus = "".join(_header_3d(17) + _make_3d_rows(17, fmt="%+.5f", shift=-0.02)).encode()
        self.assertEqual(self._assert_parity(plus, "plus.cube")[0], "ok")

        sci = "".join(_header_3d(17) + _make_3d_rows(17, fmt="%.6e", shift=-0.01)).encode()
        self.assertEqual(self._assert_parity(sci, "sci.cube")[0], "ok")

        compact = "".join(_header_3d(17) + _make_3d_rows(17, fmt="%.6g")).encode()
        self.assertEqual(self._assert_parity(compact, "compact.cube")[0], "ok")

        # Individual tricky tokens injected both at sampled indices (0, 2456, 4912) and unsampled indices (5, 3000)
        tokens = (
            "1_0.25",
            "0_1",
            "1__0",
            "0.",
            ".5",
            "-.5",
            "+.5",
            "0e0",
            "-0.0",
            "1e-5",
            "-.5e+2",
            "1e999",
            "-1e999",
            "nan",
            "inf",
            "-inf",
            "Infinity",
            ".",
            "-",
            "+",
            "-.",
            "1e",
            "1e-",
            "e5",
            "1.2.3",
            "--1",
            "+-1",
            "1-1",
            "0x10",
            "1,5",
            "1.0f",
            "\u0661.5",  # Arabic-Indic digit
            "\uff11.0",  # Fullwidth digit
        )
        for tok in tokens:
            for pos in (0, 5, 3000, 4912):
                with self.subTest(tok=tok, pos=pos):
                    mutated = list(self._rows_17)
                    cols = mutated[pos].split()
                    cols[1] = tok
                    mutated[pos] = " ".join(cols) + "\n"
                    payload = "".join(_header_3d(17) + mutated).encode("utf-8")
                    self._assert_parity(payload, f"tok_{pos}.cube", f"Token {tok!r} at row {pos}")

    def test_extra_columns_and_extra_rows(self) -> None:
        # 4th column valid float
        col4_num = "".join(_header_3d(17) + [r[:-1] + " 1.0\n" for r in self._rows_17]).encode()
        self.assertEqual(self._assert_parity(col4_num, "col4_num.cube")[0], "ok")

        # 4th column non-numeric text
        col4_txt = "".join(_header_3d(17) + [r[:-1] + " alpha\n" for r in self._rows_17]).encode()
        self.assertEqual(self._assert_parity(col4_txt, "col4_txt.cube")[0], "ok")

        # 4th column made of numeric characters but malformed float ("1.2.3" / "." / "--1")
        col4_badnum = "".join(_header_3d(17) + [r[:-1] + " 1.2.3 --1 .\n" for r in self._rows_17]).encode()
        self.assertEqual(self._assert_parity(col4_badnum, "col4_badnum.cube")[0], "ok")

        # Extra trailing rows ignored beyond size^3
        extra_rows = "".join(_header_3d(17) + self._rows_17 + ["0.9 0.8 0.7\n"] * 100).encode()
        self.assertEqual(self._assert_parity(extra_rows, "extra_rows.cube")[0], "ok")

    def test_headers_metadata_truncation_and_errors(self) -> None:
        cases: dict[str, bytes] = {
            "empty.cube": b"",
            "blank_only.cube": b"   \n\r\n\t\n",
            "comments_only.cube": b"# just a comment\n# another\n",
            "header_after_rows.cube": "".join(self._rows_17 + _header_3d(17)).encode(),
            "header_mid_rows.cube": "".join(self._rows_17[:3000] + _header_3d(17) + self._rows_17[3000:]).encode(),
            "repeated_3d_size.cube": "".join(_header_3d(33) + self._rows_17 + ["LUT_3D_SIZE 17\n"]).encode(),
            "repeated_title.cube": "".join(
                ['TITLE "First"\n', "LUT_3D_SIZE 17\n"] + self._rows_17 + ['TITLE \'Second Title Very Long Name Exceeding 24 Chars\'\n']
            ).encode(),
            "empty_title.cube": "".join(["TITLE\n", 'TITLE ""\n', "LUT_3D_SIZE 17\n"] + self._rows_17).encode(),
            "both_3d_and_1d_valid.cube": "".join(["LUT_1D_SIZE 64\n"] + _header_3d(17) + self._rows_17).encode(),
            "both_3d_short_falls_back_to_1d.cube": "".join(
                ["LUT_1D_SIZE 64\n"] + _header_3d(33) + self._rows_17
            ).encode(),
            "invalid_size_str.cube": "".join(["LUT_3D_SIZE not_an_int\n"] + self._rows_17).encode(),
            "invalid_1d_size_str.cube": "".join(["LUT_1D_SIZE 12.5\n"] + self._rows_17).encode(),
            "size_one.cube": "".join(["LUT_3D_SIZE 1\n", "0.0 0.0 0.0\n"]).encode(),
            "size_negative.cube": "".join(["LUT_3D_SIZE -5\n"] + self._rows_17).encode(),
            "size_missing_arg.cube": "".join(["LUT_3D_SIZE\n"] + self._rows_17).encode(),
            "truncated_one_row_short.cube": "".join(_header_3d(17) + self._rows_17[:-1]).encode(),
            "truncated_mid_token.cube": "".join(_header_3d(17) + self._rows_17)[:-12].encode(),
            "long_single_line_over_64kb.cube": (
                b"# " + b"x" * 80000 + b"\n" + "".join(_header_3d(17) + self._rows_17).encode()
            ),
            "Special Name (1)!.cube": "".join(["LUT_3D_SIZE 17\n"] + self._rows_17).encode(),
            "---.cube": "".join(["LUT_3D_SIZE 17\n"] + self._rows_17).encode(),
            "___.cube": "".join(["LUT_3D_SIZE 17\n"] + self._rows_17).encode(),
            "@@@.cube": "".join(["LUT_3D_SIZE 17\n"] + self._rows_17).encode(),
        }
        for fname, payload in cases.items():
            with self.subTest(case=fname):
                self._assert_parity(payload, fname)

    def test_fuzzed_mutations_including_multi_64kb_chunks(self) -> None:
        rnd = random.Random(20261225)
        insertions = (
            b"\n",
            b" ",
            b"\t",
            b"\r\n",
            b"\r",
            b"-",
            b"+",
            b".",
            b"e-2",
            b"# c\n",
            b"nan",
            b"1_0",
            b"\xff\xfe",
            b"\x0b",
            b"\xc2\xa0",
            b"\nTITLE \"Mut\"\n",
            b"\nLUT_3D_SIZE 5\n",
            b"\nLUT_1D_SIZE 11\n",
            b"0.1 0.2 0.3\n",
        )
        alphabet = b"0123456789.-+eE \t\n\r#_naifTLU\x00\xff\x0b\x0c\x85"

        def mutate(buf: bytes) -> bytes:
            b = bytearray(buf)
            ops = rnd.choice((1, 1, 2, 4, 15))
            for _ in range(ops):
                if not b:
                    b.extend(b"\n")
                idx = rnd.randrange(len(b))
                pick = rnd.random()
                if pick < 0.45:
                    b[idx] = rnd.choice(alphabet)
                elif pick < 0.70:
                    del b[idx : idx + rnd.choice((1, 2, 12, 80))]
                elif pick < 0.92:
                    ins = rnd.choice(insertions)
                    b[idx:idx] = ins
                else:
                    del b[idx:]
            return bytes(b)

        # 200 small/medium fuzzed files + 80 >64 KB (17^3 ~135 KB, 21^3 ~250 KB) fuzzed files
        sizes = [rnd.choice((2, 3, 5, 8, 11)) for _ in range(200)] + [rnd.choice((17, 21)) for _ in range(80)]
        for i, n in enumerate(sizes):
            eol = rnd.choice(("\n", "\n", "\r\n", "\r"))
            sep = rnd.choice((" ", " ", "\t", "  "))
            shift = rnd.choice((0.0, 0.0, -0.04))
            rows = _make_3d_rows(n, sep=sep, eol=eol, shift=shift)
            hdr = _header_3d(n, eol=eol)
            at = rnd.choice((0, 0, 0, len(rows) // 2, len(rows)))
            raw = "".join(rows[:at] + hdr + rows[at:]).encode("utf-8")
            fuzzed = mutate(raw)
            self._assert_parity(fuzzed, f"fuzz_{i}.cube", f"Fuzz iteration {i} (size={n})")

    def test_mid_read_oserror_propagates(self) -> None:
        cube_bytes = "".join(_header_3d(17) + self._rows_17).encode("utf-8")
        cube_path = self.tmpdir / "flaky.cube"
        cube_path.write_bytes(cube_bytes)

        class FlakyRawIO(io.RawIOBase):
            def __init__(self, payload: bytes, fail_after: int) -> None:
                self._payload = payload
                self._pos = 0
                self._fail_after = fail_after

            def readable(self) -> bool:
                return True

            def readinto(self, b: Any) -> int:
                if self._pos >= self._fail_after:
                    raise OSError(errno.EIO, "Simulated mid-read I/O failure")
                chunk = self._payload[self._pos : min(len(self._payload), self._pos + min(len(b), 4096))]
                n = len(chunk)
                b[:n] = chunk
                self._pos += n
                return n

        def flaky_open(self_path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            raw = io.BufferedReader(FlakyRawIO(cube_bytes, fail_after=70000), buffer_size=4096)
            if "b" in mode:
                return raw
            return io.TextIOWrapper(raw, encoding=kwargs.get("encoding", "utf-8"), errors=kwargs.get("errors", "strict"))

        with mock.patch.object(Path, "open", flaky_open):
            with self.assertRaises(OSError) as ref_ctx:
                _reference_parse_cube_file(str(cube_path))
            with self.assertRaises(OSError) as new_ctx:
                lut_studio.parse_cube_file(str(cube_path))
        self.assertEqual(ref_ctx.exception.errno, errno.EIO)
        self.assertEqual(new_ctx.exception.errno, errno.EIO)

        # Missing file also raises FileNotFoundError identically
        missing = str(self.tmpdir / "does_not_exist.cube")
        self.assertEqual(
            self._capture(lut_studio.parse_cube_file, missing),
            self._capture(_reference_parse_cube_file, missing),
        )


if __name__ == "__main__":
    unittest.main()
