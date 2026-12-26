"""
Isolated pure-stdlib unittest + 21-round interleaved MEASURED benchmark suite for
lut_studio._make_s_curve bounded FIFO memoization and (1.0, 0.0, 1.0) identity pre-seeding.
"""
from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
import gc
import inspect
import math
import statistics
import struct
import subprocess
import sys
import time
import types
import unittest
import zlib
from pathlib import Path
from typing import Any, Callable


def _install_usb_and_ui_stubs() -> None:
    """Stub all USB / libusb / webview modules in sys.modules before importing repo code."""
    def _blocked_usb_find(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("REAL USB BLOCKED")

    for mod_name in (
        "usb",
        "usb.core",
        "usb.util",
        "usb.backend",
        "usb.backend.libusb1",
        "usb.backend.libusb0",
        "usb.backend.openusb",
        "libusb_package",
    ):
        mod = types.ModuleType(mod_name)
        if mod_name == "usb.core":
            mod.find = _blocked_usb_find  # type: ignore[attr-defined]
        elif mod_name == "libusb_package":
            mod.find = _blocked_usb_find  # type: ignore[attr-defined]
            mod.get_libusb1_backend = lambda *a, **kw: None  # type: ignore[attr-defined]
        sys.modules[mod_name] = mod

    usb_pkg = sys.modules["usb"]
    usb_pkg.core = sys.modules["usb.core"]  # type: ignore[attr-defined]
    usb_pkg.util = sys.modules["usb.util"]  # type: ignore[attr-defined]
    usb_pkg.backend = sys.modules["usb.backend"]  # type: ignore[attr-defined]
    backend_pkg = sys.modules["usb.backend"]
    backend_pkg.libusb1 = sys.modules["usb.backend.libusb1"]  # type: ignore[attr-defined]
    backend_pkg.libusb0 = sys.modules["usb.backend.libusb0"]  # type: ignore[attr-defined]
    backend_pkg.openusb = sys.modules["usb.backend.openusb"]  # type: ignore[attr-defined]

    if "webview" not in sys.modules:
        wv = types.ModuleType("webview")
        wv.OPEN_DIALOG = 10  # type: ignore[attr-defined]
        wv.SAVE_DIALOG = 20  # type: ignore[attr-defined]
        wv.Window = object  # type: ignore[attr-defined]
        wv.create_window = lambda *a, **kw: None  # type: ignore[attr-defined]
        wv.start = lambda *a, **kw: None  # type: ignore[attr-defined]
        sys.modules["webview"] = wv


_install_usb_and_ui_stubs()

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import lut_studio  # noqa: E402

# Capture import-time pre-seed snapshot before any test invokes _make_s_curve.
_IMPORT_TIME_CACHE_SNAPSHOT = dict(lut_studio._S_CURVE_CACHE)


# ---------------------------------------------------------------------------
# Verbatim stock-main (b3fcd71) reference implementations
# ---------------------------------------------------------------------------

def _ref_make_s_curve(contrast: float = 1.0, lift: float = 0.0, gain: float = 1.0) -> list[int]:
    """Verbatim stock-main _make_s_curve without memoization."""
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


def _ref_pack_zvlook_bin(looks: list[dict[str, Any]]) -> bytes:
    """Verbatim stock-main pack_zvlook_bin calling uncached _ref_make_s_curve(1.0)."""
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

        gam = [max(0, min(1023, int(v))) for v in (lk.get("gamma") or _ref_make_s_curve(1.0))[:96]]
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


def _reset_scurve_cache_to_preseed() -> None:
    """Restore lut_studio._S_CURVE_CACHE to its exact import-time pre-seeded state."""
    lut_studio._S_CURVE_CACHE.clear()
    lut_studio._S_CURVE_CACHE[(1.0, 0.0, 1.0)] = tuple(
        max(0, min(1023, int(round((i / 95.0) * 1023.0)))) for i in range(96)
    )


class TestLutSCurveMemo(unittest.TestCase):
    """Unit tests for lut_studio._make_s_curve memoization and identity pre-seeding."""

    def setUp(self) -> None:
        _reset_scurve_cache_to_preseed()

    def tearDown(self) -> None:
        _reset_scurve_cache_to_preseed()

    def test_usb_stubs_and_signature_hygiene(self) -> None:
        for mod_name in (
            "usb",
            "usb.core",
            "usb.util",
            "usb.backend",
            "usb.backend.libusb1",
            "usb.backend.libusb0",
            "usb.backend.openusb",
            "libusb_package",
        ):
            self.assertIn(mod_name, sys.modules)
        with self.assertRaisesRegex(RuntimeError, "^REAL USB BLOCKED$"):
            sys.modules["usb.core"].find()

        sig = inspect.signature(lut_studio._make_s_curve)
        self.assertEqual(list(sig.parameters.keys()), ["contrast", "lift", "gain"])
        self.assertEqual(sig.parameters["contrast"].default, 1.0)
        self.assertEqual(sig.parameters["lift"].default, 0.0)
        self.assertEqual(sig.parameters["gain"].default, 1.0)

        payload_diff = subprocess.run(
            ["git", "diff", "--name-only", "--", "payload"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        if payload_diff.returncode == 0:
            self.assertEqual(payload_diff.stdout.strip(), "")

    def test_identity_preseed_bit_for_bit_equality(self) -> None:
        expected_tuple = tuple(max(0, min(1023, int(round((i / 95.0) * 1023.0)))) for i in range(96))
        baseline_list = _ref_make_s_curve(1.0, 0.0, 1.0)

        # Verify import-time pre-seed existed before any _make_s_curve call
        self.assertIn((1.0, 0.0, 1.0), _IMPORT_TIME_CACHE_SNAPSHOT)
        self.assertEqual(len(_IMPORT_TIME_CACHE_SNAPSHOT), 1)
        preseeded = _IMPORT_TIME_CACHE_SNAPSHOT[(1.0, 0.0, 1.0)]
        self.assertIsInstance(preseeded, tuple)
        self.assertEqual(len(preseeded), 96)
        self.assertEqual(preseeded, expected_tuple)
        self.assertEqual(list(preseeded), baseline_list)
        for idx, (got, want) in enumerate(zip(preseeded, baseline_list)):
            self.assertIs(type(got), int, f"Non-int element at index {idx}")
            self.assertEqual(got, want, f"Mismatch at index {idx}")

        # Verify all default-arg and keyword-arg call styles hit pre-seed without growing cache
        for actual in (
            lut_studio._make_s_curve(),
            lut_studio._make_s_curve(1.0),
            lut_studio._make_s_curve(1.0, 0.0),
            lut_studio._make_s_curve(1.0, 0.0, 1.0),
            lut_studio._make_s_curve(gain=1.0, lift=0.0, contrast=1.0),
        ):
            self.assertIs(type(actual), list)
            self.assertEqual(actual, baseline_list)
        self.assertEqual(len(lut_studio._S_CURVE_CACHE), 1)

    def test_all_builtin_presets_curve_params_equivalence(self) -> None:
        self.assertGreaterEqual(len(lut_studio.BUILTIN_PRESETS), 5)
        for preset in lut_studio.BUILTIN_PRESETS:
            params = preset["curve_params"]
            expected = _ref_make_s_curve(*params)

            # Cold cache miss
            cold = lut_studio._make_s_curve(*params)
            # Warm cache hit
            warm = lut_studio._make_s_curve(*params)

            self.assertEqual(len(cold), 96)
            self.assertEqual(cold, expected, f"Cold miss mismatch for {preset['id']}")
            self.assertEqual(warm, expected, f"Warm hit mismatch for {preset['id']}")
            self.assertIsNot(cold, warm)
            self.assertIn(params, lut_studio._S_CURVE_CACHE)
            self.assertIsInstance(lut_studio._S_CURVE_CACHE[params], tuple)

    def test_negative_zero_vs_positive_zero_parity(self) -> None:
        z_pairs = [0.0, -0.0]
        contrasts = [0.0, -0.0, 0.5, 1.0, 1.35, 3.0]
        lifts = [0.0, -0.0, -0.25, 0.15, 1.0]
        gains = [0.0, -0.0, -1.0, 0.85, 1.0, 1.5]

        # Specifically verify baseline (1.0, 0.0, 1.0) == baseline (1.0, -0.0, 1.0)
        self.assertEqual((1.0, 0.0, 1.0), (1.0, -0.0, 1.0))
        self.assertEqual(
            _ref_make_s_curve(1.0, 0.0, 1.0),
            _ref_make_s_curve(1.0, -0.0, 1.0),
        )
        self.assertEqual(
            lut_studio._make_s_curve(1.0, -0.0, 1.0),
            _ref_make_s_curve(1.0, -0.0, 1.0),
        )

        for c in contrasts:
            for l in lifts:
                for g in gains:
                    c_pos = 0.0 if c == 0.0 else c
                    l_pos = 0.0 if l == 0.0 else l
                    g_pos = 0.0 if g == 0.0 else g
                    ref_signed = _ref_make_s_curve(c, l, g)
                    ref_pos = _ref_make_s_curve(c_pos, l_pos, g_pos)
                    self.assertEqual(ref_signed, ref_pos, f"Baseline -0.0 divergence on {(c, l, g)}")
                    got = lut_studio._make_s_curve(c, l, g)
                    self.assertEqual(got, ref_signed, f"Memo -0.0 divergence on {(c, l, g)}")

        for c0 in z_pairs:
            for l0 in z_pairs:
                for g0 in z_pairs:
                    _reset_scurve_cache_to_preseed()
                    self.assertEqual(
                        lut_studio._make_s_curve(c0, l0, g0),
                        _ref_make_s_curve(c0, l0, g0),
                    )

    def test_wide_parameter_grid_and_extreme_values(self) -> None:
        contrasts = (0.0, 1e-12, 0.08, 0.35, 0.75, 1.0, 1.18, 2.5, 8.0, 100.0, 1e308, float("inf"))
        lifts = (-5.0, -0.5, -0.02, 0.0, 0.04, 0.5, 1.0, 3.0)
        gains = (-2.0, 0.0, 0.3, 0.96, 1.0, 1.4, 5.0)

        for c in contrasts:
            for l in lifts:
                for g in gains:
                    expected = _ref_make_s_curve(c, l, g)
                    got_miss = lut_studio._make_s_curve(c, l, g)
                    got_hit = lut_studio._make_s_curve(c, l, g)
                    self.assertEqual(got_miss, expected, f"Miss mismatch on {(c, l, g)}")
                    self.assertEqual(got_hit, expected, f"Hit mismatch on {(c, l, g)}")
                    self.assertLessEqual(len(lut_studio._S_CURVE_CACHE), 256)

    def test_nan_inf_negative_contrast_and_non_standard_types(self) -> None:
        nan1 = float("nan")
        nan2 = float("nan")
        pos_inf = float("inf")
        neg_inf = float("-inf")

        class _CustomNumber:
            def __init__(self, v: float) -> None:
                self.v = v

            def __rpow__(self, base: float) -> float:
                return float(base ** self.v)

        error_or_value_cases: list[tuple[Any, ...]] = [
            # NaN inputs (including repeated identical NaN object)
            (nan1, 0.0, 1.0),
            (nan1, 0.0, 1.0),
            (1.0, nan1, 1.0),
            (1.0, nan1, 1.0),
            (1.0, 0.0, nan1),
            (nan1, nan2, nan1),
            (1, nan1, 1.0),
            # Infinity inputs (valid & invalid)
            (pos_inf, 0.0, 1.0),
            (pos_inf, 0.1, 0.9),
            (neg_inf, 0.0, 1.0),
            (1.0, pos_inf, 1.0),
            (1.0, neg_inf, 1.0),
            (1.0, 0.0, pos_inf),
            (1.0, 0.0, neg_inf),
            (1.0, pos_inf, neg_inf),
            (0.0, 0.0, pos_inf),
            # Extreme exponents & overflow
            (1.0, 1e307, 1e307),
            (1.0, -1e307, -1e307),
            (10**400, 0.0, 1.0),
            (1, 10**400, 1),
            (-1, 10**400, 1),
            # Negative contrast -> ZeroDivisionError at x=0.0
            (-1e-15, 0.0, 1.0),
            (-0.5, 0.0, 1.0),
            (-1.0, 0.0, 1.0),
            (-50.0, 0.1, 0.9),
            # int and bool inputs
            (1, 0, 1),
            (2, 0, 1),
            (0, 0, 1),
            (True, False, True),
            (False, False, True),
            # Non-standard numeric types that hash-equal (1.0, 0.0, 1.0)
            (1.0 + 0.0j, 0.0, 1.0),
            (1.0, 0.0 + 0.0j, 1.0),
            (1.0 + 2.0j, 0.0, 1.0),
            (1.0, Decimal("0.0"), 1.0),
            (Decimal("1.0"), Decimal("0.0"), Decimal("1.0")),
            (Fraction(1, 1), Fraction(0, 1), Fraction(1, 1)),
            (Fraction(6, 5), Fraction(1, 25), Fraction(24, 25)),
            (_CustomNumber(1.2), 0.02, 0.98),
            # Unhashable / invalid types
            ([1.0], 0.0, 1.0),
            (1.0, {"lift": 0.0}, 1.0),
            ("1.0", 0.0, 1.0),
            (None, 0.0, 1.0),
        ]

        for args in error_or_value_cases:
            ref_val: list[int] | None = None
            ref_exc: Exception | None = None
            opt_val: list[int] | None = None
            opt_exc: Exception | None = None

            try:
                ref_val = _ref_make_s_curve(*args)
            except Exception as exc:  # noqa: BLE001
                ref_exc = exc

            try:
                opt_val = lut_studio._make_s_curve(*args)
            except Exception as exc:  # noqa: BLE001
                opt_exc = exc

            if ref_exc is not None:
                self.assertIsNotNone(opt_exc, f"Expected {type(ref_exc).__name__} for {args!r}, got {opt_val!r}")
                self.assertIs(type(opt_exc), type(ref_exc), f"Exception type mismatch for {args!r}")
                self.assertEqual(str(opt_exc), str(ref_exc), f"Exception message mismatch for {args!r}")
            else:
                self.assertIsNone(opt_exc, f"Unexpected {opt_exc!r} for {args!r}")
                self.assertEqual(opt_val, ref_val, f"Value mismatch for {args!r}")

            # Verify cache integrity after every single edge case
            self.assertLessEqual(len(lut_studio._S_CURVE_CACHE), 256)
            for k, v in lut_studio._S_CURVE_CACHE.items():
                self.assertEqual(len(k), 3)
                for elem in k:
                    self.assertIs(type(elem), float)
                    self.assertFalse(math.isnan(elem), f"NaN leaked into cache key {k!r}")
                self.assertIsInstance(v, tuple)
                self.assertEqual(len(v), 96)

        # Pre-seeded identity curve must remain uncorrupted
        self.assertEqual(lut_studio._make_s_curve(1.0, 0.0, 1.0), _ref_make_s_curve(1.0, 0.0, 1.0))

    def test_caller_mutation_isolation(self) -> None:
        # 1. Mutate result from pre-seeded (1.0, 0.0, 1.0) hit
        ident_orig = _ref_make_s_curve(1.0, 0.0, 1.0)
        hit1 = lut_studio._make_s_curve(1.0, 0.0, 1.0)
        self.assertEqual(hit1, ident_orig)
        hit1[0] = 999
        hit1[48] = -777
        hit1.append(12345)
        hit1.clear()

        hit2 = lut_studio._make_s_curve(1.0, 0.0, 1.0)
        self.assertEqual(hit2, ident_orig)
        self.assertIsNot(hit1, hit2)

        # 2. Mutate result returned directly from cold cache miss
        params = (1.17, 0.035, 0.965)
        expected = _ref_make_s_curve(*params)
        miss = lut_studio._make_s_curve(*params)
        self.assertEqual(miss, expected)
        miss[0] = -1
        miss[-1] = 999999
        miss.pop()

        warm = lut_studio._make_s_curve(*params)
        self.assertEqual(warm, expected)
        self.assertIsNot(miss, warm)
        self.assertEqual(list(lut_studio._S_CURVE_CACHE[params]), expected)

    def test_fifo_eviction_bound_256(self) -> None:
        self.assertEqual(len(lut_studio._S_CURVE_CACHE), 1)
        self.assertEqual(list(lut_studio._S_CURVE_CACHE.keys()), [(1.0, 0.0, 1.0)])

        # Insert 255 distinct entries -> fills cache to exact 256 limit (with pre-seed first)
        keys_255 = [(1.01 + i * 0.002, 0.01, 0.99) for i in range(255)]
        for idx, k in enumerate(keys_255, start=2):
            res = lut_studio._make_s_curve(*k)
            self.assertEqual(res, _ref_make_s_curve(*k))
            self.assertEqual(len(lut_studio._S_CURVE_CACHE), idx)

        self.assertEqual(len(lut_studio._S_CURVE_CACHE), 256)
        self.assertEqual(next(iter(lut_studio._S_CURVE_CACHE)), (1.0, 0.0, 1.0))

        # Reading an existing entry in FIFO cache must NOT exceed 256 or alter order
        _ = lut_studio._make_s_curve(1.0, 0.0, 1.0)
        self.assertEqual(len(lut_studio._S_CURVE_CACHE), 256)
        self.assertEqual(next(iter(lut_studio._S_CURVE_CACHE)), (1.0, 0.0, 1.0))

        # 257th unique entry evicts oldest entry ((1.0, 0.0, 1.0)) and keeps len == 256
        extra_0 = (2.25, 0.02, 0.98)
        self.assertEqual(lut_studio._make_s_curve(*extra_0), _ref_make_s_curve(*extra_0))
        self.assertEqual(len(lut_studio._S_CURVE_CACHE), 256)
        self.assertNotIn((1.0, 0.0, 1.0), lut_studio._S_CURVE_CACHE)
        self.assertEqual(next(iter(lut_studio._S_CURVE_CACHE)), keys_255[0])

        # Push another 300 unique entries -> strictly bounded at 256 in exact FIFO order
        more_keys = [(2.30 + i * 0.002, 0.02, 0.98) for i in range(300)]
        for i, k in enumerate(more_keys):
            self.assertEqual(lut_studio._make_s_curve(*k), _ref_make_s_curve(*k))
            self.assertEqual(len(lut_studio._S_CURVE_CACHE), 256)
            if i < 254:
                self.assertEqual(next(iter(lut_studio._S_CURVE_CACHE)), keys_255[i + 1])

        expected_tail = [extra_0] + more_keys
        self.assertEqual(list(lut_studio._S_CURVE_CACHE.keys()), expected_tail[-256:])

        # Re-requesting evicted (1.0, 0.0, 1.0) recomputes exact identity curve within <= 256
        self.assertEqual(lut_studio._make_s_curve(1.0, 0.0, 1.0), _ref_make_s_curve(1.0, 0.0, 1.0))
        self.assertEqual(len(lut_studio._S_CURVE_CACHE), 256)
        self.assertIn((1.0, 0.0, 1.0), lut_studio._S_CURVE_CACHE)

    def test_pack_zvlook_bin_bit_exactness_including_missing_gamma(self) -> None:
        presets_18 = lut_studio.get_builtin_presets()

        # Looks omitting gamma in every way: missing key, gamma=None, gamma=[], plus custom curves
        mixed_looks: list[dict[str, Any]] = [
            {"id": "missing_gamma_key", "name": "Missing Gamma Key"},
            {"id": "none_gamma", "name": "None Gamma", "gamma": None},
            {"id": "empty_gamma", "name": "Empty Gamma", "gamma": []},
            {
                "id": "short_gamma",
                "name": "Short Explicit Gamma",
                "gamma": [0, 64, 128, 256, 512],
            },
        ]
        for p in lut_studio.BUILTIN_PRESETS:
            mixed_looks.append({
                "id": p["id"],
                "name": p["name"],
                "matrix": list(p["matrix"]),
                "gamma": None,
            })
            mixed_looks.append({
                "id": f"{p['id']}_curved",
                "name": f"{p['name']} Curved",
                "matrix": list(p["matrix"]),
                "gamma": lut_studio._make_s_curve(*p["curve_params"]),
            })
        for lk in presets_18[:4]:
            mixed_looks.append(dict(lk))

        # Test single-slot missing-gamma looks and full 18-slot mixed bundle
        for batch in (
            [{"id": "only_missing"}],
            [{"id": "only_none", "gamma": None}],
            [{"id": "only_empty", "gamma": []}],
            mixed_looks[:18],
            presets_18[:18],
        ):
            expected_bytes = _ref_pack_zvlook_bin(batch)
            actual_bytes = lut_studio.pack_zvlook_bin(batch)
            self.assertEqual(actual_bytes, expected_bytes)

            # Verify CRC32 trailer and parsed gamma curves
            ver, cnt, rsz = struct.unpack_from("<III", actual_bytes, 8)
            self.assertEqual((ver, cnt, rsz), (1, min(len(batch), 18), lut_studio.ZVC_REC_BYTES))
            expected_fcrc = zlib.crc32(actual_bytes[:-4]) & 0xFFFFFFFF
            actual_fcrc = struct.unpack_from("<I", actual_bytes, len(actual_bytes) - 4)[0]
            self.assertEqual(actual_fcrc, expected_fcrc)


# ---------------------------------------------------------------------------
# 21-Round Interleaved A/B/B/A MEASURED Benchmark Suite
# ---------------------------------------------------------------------------

def _pct_iqr(samples: list[float]) -> tuple[float, float, float, float]:
    """Return (median, IQR=Q3-Q1, min, max) for a sample vector."""
    s = sorted(samples)
    n = len(s)
    med = statistics.median(s)
    if n >= 4:
        qs = statistics.quantiles(s, n=4, method="inclusive")
        iqr = qs[2] - qs[0]
    else:
        iqr = s[-1] - s[0]
    return (med, iqr, s[0], s[-1])


def run_benchmarks(rounds: int = 21) -> list[dict[str, Any]]:
    """Run 21 interleaved A/B/B/A rounds across cached, thrash, and honest ~1.0x workloads."""
    preset_params = [tuple(p["curve_params"]) for p in lut_studio.BUILTIN_PRESETS]
    missing_gamma_18 = [
        {
            "id": f"slot_{i+1}",
            "name": f"Slot {i+1}",
            "matrix": [1024, 0, 0, 0, 1024, 0, 0, 0, 1024],
            "gamma": None if (i % 3 != 2) else [],
            "has_grid": 0,
        }
        for i in range(18)
    ]
    thrash_512 = [(0.80 + i * 0.0015, (i % 17) * 0.005, 1.0 - (i % 13) * 0.004) for i in range(512)]
    thrash_prefill_256 = [(2.50 + i * 0.002, 0.01, 0.99) for i in range(256)]
    uncached_200 = [(0.65 + i * 0.0045, (i % 19) * 0.004, 0.92 + (i % 11) * 0.007) for i in range(200)]

    def _prep_warm_presets() -> None:
        _reset_scurve_cache_to_preseed()
        for p in preset_params:
            lut_studio._make_s_curve(*p)

    def _prep_thrash_full() -> None:
        lut_studio._S_CURVE_CACHE.clear()
        for k in thrash_prefill_256:
            lut_studio._make_s_curve(*k)

    workloads: list[tuple[str, str, int, Callable[[], None], Callable[[], None], Callable[[], None]]] = [
        (
            "default_identity",
            "`_make_s_curve(1.0, 0.0, 1.0)` default identity pre-seed (`2,000` calls/round)",
            2000,
            _reset_scurve_cache_to_preseed,
            lambda: _loop_default(_ref_make_s_curve, 2000),
            lambda: _loop_default(lut_studio._make_s_curve, 2000),
        ),
        (
            "repeated_presets",
            "Repeated `BUILTIN_PRESETS` 5 curves (`2,000` calls/round)",
            2000,
            _prep_warm_presets,
            lambda: _loop_presets(_ref_make_s_curve, preset_params, 400),
            lambda: _loop_presets(lut_studio._make_s_curve, preset_params, 400),
        ),
        (
            "pack_18slot_missing_gamma",
            "`pack_zvlook_bin` 18-slot bundle missing `gamma` (`40` bundles/round, per bundle)",
            40,
            _reset_scurve_cache_to_preseed,
            lambda: _loop_pack(_ref_pack_zvlook_bin, missing_gamma_18, 40),
            lambda: _loop_pack(lut_studio.pack_zvlook_bin, missing_gamma_18, 40),
        ),
        (
            "bad_cache_thrash_512",
            "**[Bad-condition]** Cache-thrash stress (`512 > 256` unique float triples, 100% eviction)",
            len(thrash_512),
            _prep_thrash_full,
            lambda: _loop_triples(_ref_make_s_curve, thrash_512),
            lambda: _loop_triples(lut_studio._make_s_curve, thrash_512),
        ),
        (
            "honest_uncached_200",
            "**[Honest `~1.0x`]** Cold uncached unique float triples (`200` never-repeated triples)",
            len(uncached_200),
            _reset_scurve_cache_to_preseed,
            lambda: _loop_triples(_ref_make_s_curve, uncached_200),
            lambda: _loop_triples(lut_studio._make_s_curve, uncached_200),
        ),
    ]

    results: list[dict[str, Any]] = []
    gc_was_enabled = gc.isenabled()
    for key, label, ops, prep_fn, base_fn, opt_fn in workloads:
        # Warmup once before timed rounds
        prep_fn()
        base_fn()
        prep_fn()
        opt_fn()

        base_us: list[float] = []
        opt_us: list[float] = []
        gc.disable()
        try:
            for r in range(rounds):
                if r % 2 == 0:
                    prep_fn()
                    t0 = time.perf_counter_ns()
                    base_fn()
                    t1 = time.perf_counter_ns()
                    prep_fn()
                    t2 = time.perf_counter_ns()
                    opt_fn()
                    t3 = time.perf_counter_ns()
                    base_us.append((t1 - t0) / 1000.0 / ops)
                    opt_us.append((t3 - t2) / 1000.0 / ops)
                else:
                    prep_fn()
                    t0 = time.perf_counter_ns()
                    opt_fn()
                    t1 = time.perf_counter_ns()
                    prep_fn()
                    t2 = time.perf_counter_ns()
                    base_fn()
                    t3 = time.perf_counter_ns()
                    opt_us.append((t1 - t0) / 1000.0 / ops)
                    base_us.append((t3 - t2) / 1000.0 / ops)
        finally:
            if gc_was_enabled:
                gc.enable()
            gc.collect()

        b_stats = _pct_iqr(base_us)
        o_stats = _pct_iqr(opt_us)
        results.append({
            "key": key,
            "label": label,
            "base": b_stats,
            "opt": o_stats,
            "speedup": (b_stats[0] / o_stats[0]) if o_stats[0] > 0 else 0.0,
        })

    _reset_scurve_cache_to_preseed()
    return results


def _loop_default(fn: Callable[..., list[int]], reps: int) -> None:
    for _ in range(reps):
        fn(1.0, 0.0, 1.0)


def _loop_presets(
    fn: Callable[..., list[int]],
    presets: list[tuple[float, float, float]],
    loops: int,
) -> None:
    for _ in range(loops):
        for c, l, g in presets:
            fn(c, l, g)


def _loop_triples(
    fn: Callable[..., list[int]],
    triples: list[tuple[float, float, float]],
) -> None:
    for c, l, g in triples:
        fn(c, l, g)


def _loop_pack(
    fn: Callable[[list[dict[str, Any]]], bytes],
    looks: list[dict[str, Any]],
    reps: int,
) -> None:
    for _ in range(reps):
        fn(looks)


def _print_benchmark_report(rounds: int = 21) -> None:
    rows = run_benchmarks(rounds=rounds)
    py_ver = sys.version.split()[0]
    print(f"### MEASURED (Local macOS Python {py_ver}, {rounds} interleaved A/B/B/A rounds, per-call / per-bundle wall-clock)")
    print("| Workload | Baseline median (IQR; min..max) | Optimized median (IQR; min..max) | Speedup |")
    print("|---|---:|---:|---:|")
    for r in rows:
        bm, bi, bmin, bmax = r["base"]
        om, oi, omin, omax = r["opt"]
        print(
            f"| {r['label']} | "
            f"`{bm:.3f} us` (IQR `{bi:.3f}`; `{bmin:.3f}..{bmax:.3f}`) | "
            f"`{om:.3f} us` (IQR `{oi:.3f}`; `{omin:.3f}..{omax:.3f}`) | "
            f"**{r['speedup']:.2f}x** |"
        )


if __name__ == "__main__":
    if "--bench" in sys.argv:
        _print_benchmark_report(rounds=21)
    else:
        unittest.main(verbosity=2)
