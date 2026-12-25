"""
Isolated pure-stdlib unittest + interleaved MEASURED / SIMULATED benchmark suite for
lut_studio.parse_bin_file 20-byte ZVLOOK01 header preflight and bounded .BIN reads.
"""
from __future__ import annotations

import gc
import io
import os
import statistics
import struct
import sys
import tempfile
import time
import tracemalloc
import types
import unittest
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

import app  # noqa: E402
from builtin_18_looks import BUILTIN_18_LOOKS  # noqa: E402
import lut_studio  # noqa: E402


# ---------------------------------------------------------------------------
# Verbatim stock-main (b3fcd71) reference parse_bin_file implementation
# ---------------------------------------------------------------------------

def _ref_parse_bin_file(path: str) -> list[dict[str, Any]]:
    """Stock-main parse_bin_file reading unconditional p.read_bytes()."""
    p = Path(path)
    buf = p.read_bytes()
    if len(buf) < 20 + lut_studio.ZVC_REC_BYTES + 4 or buf[:8] != lut_studio.ZVC_HDR_MAGIC:
        raise ValueError(f"{p.name} không phải gói ZVLOOK01 .BIN hợp lệ")
    ver, cnt, rsz = struct.unpack_from("<III", buf, 8)
    if ver != 1 or cnt < 1 or cnt > lut_studio.ZVC_MAX_SLOTS or rsz != lut_studio.ZVC_REC_BYTES:
        raise ValueError(f"Header ZVLOOK01 không hợp lệ (ver={ver}, cnt={cnt})")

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


# ---------------------------------------------------------------------------
# Raw FileIO byte / syscall counter & cold USB 2.0 SD reader I/O model
# ---------------------------------------------------------------------------

USB2_SD_READ_BYTES_PER_SEC = 22 * 1024 * 1024  # 22 MB/s cold USB 2.0 SD card reader
USB2_SD_OPEN_READ_LATENCY_MS = 0.40            # 0.40 ms open+read latency


class _CountingRawIO(io.RawIOBase):
    """Wrap raw io.FileIO to observe exact OS readinto/read bytes and syscalls."""

    def __init__(self, raw: io.FileIO, stats: dict[str, int]) -> None:
        self._raw = raw
        self._stats = stats

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def fileno(self) -> int:
        return self._raw.fileno()

    def seek(self, pos: int, whence: int = 0) -> int:
        self._stats["seeks"] += 1
        return self._raw.seek(pos, whence)

    def tell(self) -> int:
        return self._raw.tell()

    def readinto(self, b: Any) -> int | None:
        n = self._raw.readinto(b)
        self._stats["syscalls"] += 1
        if n:
            self._stats["bytes"] += int(n)
        return n

    def read(self, size: int = -1) -> bytes | None:
        data = self._raw.read(size)
        self._stats["syscalls"] += 1
        if data:
            self._stats["bytes"] += len(data)
        return data

    def readall(self) -> bytes:
        data = self._raw.readall()
        self._stats["syscalls"] += 1
        if data:
            self._stats["bytes"] += len(data)
        return data

    def close(self) -> None:
        try:
            self._raw.close()
        finally:
            super().close()


def _run_with_counted_io(fn: Callable[[str], Any], path: str) -> tuple[Any, Exception | None, dict[str, int], int]:
    """Execute fn(path) while recording exact Path.open count, FileIO syscalls, raw OS bytes, and CPU ns."""
    stats = {"opens": 0, "syscalls": 0, "bytes": 0, "seeks": 0}
    orig_open = Path.open

    def _patched_open(
        self: Path,
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> Any:
        if "b" in mode and "r" in mode and "+" not in mode and buffering != 0:
            stats["opens"] += 1
            raw = io.FileIO(os.fspath(self), "rb")
            try:
                blk = os.fstat(raw.fileno()).st_blksize
            except OSError:
                blk = 0
            buf_sz = buffering if buffering > 0 else (blk if blk > 1 else io.DEFAULT_BUFFER_SIZE)
            return io.BufferedReader(_CountingRawIO(raw, stats), buffer_size=buf_sz)
        return orig_open(self, mode=mode, buffering=buffering, encoding=encoding, errors=errors, newline=newline)

    Path.open = _patched_open  # type: ignore[assignment]
    res = None
    err: Exception | None = None
    t0 = time.perf_counter_ns()
    try:
        res = fn(path)
    except Exception as exc:  # noqa: BLE001
        err = exc
    t1 = time.perf_counter_ns()
    Path.open = orig_open  # type: ignore[assignment]
    return res, err, stats, (t1 - t0)


def _measure_tracemalloc_peak(fn: Callable[[], Any]) -> int:
    """Measure isolated Python heap peak allocation in bytes during fn()."""
    gc.collect()
    was_tracing = tracemalloc.is_tracing()
    if not was_tracing:
        tracemalloc.start()
    tracemalloc.clear_traces()
    tracemalloc.reset_peak()
    try:
        try:
            fn()
        except ValueError:
            pass
        _cur, peak = tracemalloc.get_traced_memory()
        return int(peak)
    finally:
        if not was_tracing:
            tracemalloc.stop()


def _write_sized_file(path: Path, prefix: bytes, total_bytes: int, materialize: bool = False) -> None:
    """Create a test file of exact total_bytes starting with prefix."""
    assert total_bytes >= len(prefix)
    with path.open("wb") as fh:
        fh.write(prefix)
        rem = total_bytes - len(prefix)
        if rem == 0:
            return
        if not materialize:
            fh.seek(total_bytes - 1)
            fh.write(b"\xa5")
        else:
            chunk = b"\x5a\xa5\xc3\x3c" * (256 * 1024)  # 1 MiB deterministic block
            while rem > 0:
                step = min(rem, len(chunk))
                fh.write(chunk[:step])
                rem -= step


def _build_diverse_looks(count: int) -> list[dict[str, Any]]:
    """Construct 1..18 varied Look dicts covering signed matrix/chroma, UTF-8 names, and 3D grids."""
    out: list[dict[str, Any]] = []
    for i in range(count):
        src = BUILTIN_18_LOOKS[i % len(BUILTIN_18_LOOKS)]
        out.append({
            "id": f"slot_{i+1}_{src['id']}"[:28],
            "name": f"{i+1:02d} Điện Ảnh {src['name']}"[:24],
            "color": src["color"],
            "source": "synthetic",
            "matrix": [
                max(-4096, min(4096, int(v) + ((i - 9) * 3 if idx % 2 == 0 else -(i * 2))))
                for idx, v in enumerate(src["matrix"])
            ],
            "chroma": [
                (-120 + i * 11) if idx < 4 else (40 + ((i * 13 + idx * 7) % 200))
                for idx in range(8)
            ],
            "gamma": [(int(g) + i * 5) % 1024 for g in src["gamma"]],
            "has_grid": 1 if (i % 2 == 0) else 0,
            "grid": [((int(w) ^ ((i + 1) * 0x010203)) & 0x007F7F7F) for w in src["grid"]],
        })
    return out


class TestLutBinHeaderPreflight(unittest.TestCase):
    """Unit tests for 20-byte ZVLOOK01 header preflight and bounded reads in parse_bin_file."""

    def test_usb_and_hardware_stubs_block_real_usb(self) -> None:
        required_mods = (
            "usb",
            "usb.core",
            "usb.util",
            "usb.backend",
            "usb.backend.libusb1",
            "usb.backend.libusb0",
            "usb.backend.openusb",
            "libusb_package",
        )
        for mod_name in required_mods:
            self.assertIn(mod_name, sys.modules, f"Missing stub for {mod_name}")
        with self.assertRaisesRegex(RuntimeError, "^REAL USB BLOCKED$"):
            sys.modules["usb.core"].find()
        usb_state = app.Api().check_usb()
        self.assertFalse(usb_state["connected"])
        self.assertIn("REAL USB BLOCKED", usb_state["mode"])

    def test_valid_1_to_18_slot_parity_and_shipped_packs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            for slot_cnt in range(1, lut_studio.ZVC_MAX_SLOTS + 1):
                raw = lut_studio.pack_zvlook_bin(_build_diverse_looks(slot_cnt))
                self.assertEqual(len(raw), 20 + slot_cnt * lut_studio.ZVC_REC_BYTES + 4)
                p = tdir / f"PACK_{slot_cnt:02d}.BIN"
                p.write_bytes(raw)

                expected = _ref_parse_bin_file(str(p))
                actual_str = lut_studio.parse_bin_file(str(p))
                actual_path = lut_studio.parse_bin_file(p)  # type: ignore[arg-type]
                self.assertEqual(len(actual_str), slot_cnt)
                self.assertEqual(actual_str, expected)
                self.assertEqual(actual_path, expected)

            # Craft edge-case raw record: empty NUL ID -> look_1, empty NUL name -> lid,
            # full 32-byte non-NUL ID and full 68-byte non-NUL UTF-8 name, non-1 truthy has_grid=9.
            rec0 = bytearray(lut_studio.ZVC_REC_BYTES)
            struct.pack_into("<I", rec0, 100, 0)
            struct.pack_into("<9h", rec0, 112, -4096, 0, 4096, -1, 1024, 1, -512, 512, 1023)
            struct.pack_into("<8h", rec0, 132, -256, -1, 0, 255, 0, 128, 200, 255)
            struct.pack_into("<96I", rec0, 148, *range(96))
            struct.pack_into("<405I", rec0, 532, *(i * 17 for i in range(405)))

            rec1 = bytearray(lut_studio.ZVC_REC_BYTES)
            rec1[:32] = b"A" * 32
            rec1[32:100] = ("B" * 68).encode("ascii")
            struct.pack_into("<I", rec1, 100, 9)
            struct.pack_into("<9h", rec1, 112, 1024, 0, 0, 0, 1024, 0, 0, 0, 1024)
            struct.pack_into("<8h", rec1, 132, 0, 0, 0, 0, 128, 128, 128, 128)
            struct.pack_into("<96I", rec1, 148, *(1023 - i for i in range(96)))
            struct.pack_into("<405I", rec1, 532, *((0x007F7F7F - i) for i in range(405)))

            edge_raw = (
                lut_studio.ZVC_HDR_MAGIC
                + struct.pack("<III", 1, 2, lut_studio.ZVC_REC_BYTES)
                + bytes(rec0)
                + bytes(rec1)
                + b"\x00\x00\x00\x00"
            )
            edge_path = tdir / "EDGE_RECORDS.BIN"
            edge_path.write_bytes(edge_raw)
            self.assertEqual(
                lut_studio.parse_bin_file(str(edge_path)),
                _ref_parse_bin_file(str(edge_path)),
            )

        pack_dir = REPO_ROOT / "lut_packs_56"
        shipped = sorted(pack_dir.glob("*.BIN"))
        self.assertGreaterEqual(len(shipped), 4)
        for pack_path in shipped:
            self.assertEqual(
                lut_studio.parse_bin_file(str(pack_path)),
                _ref_parse_bin_file(str(pack_path)),
                f"Parity mismatch on shipped bundle {pack_path.name}",
            )

    def test_short_files_and_non_zvlook01_magic_error_parity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            short_payloads = [
                ("empty.bin", b""),
                ("one.bin", b"Z"),
                ("seven.bin", b"ZVLOOK0"),
                ("magic_only_8b.bin", b"ZVLOOK01"),
                ("partial_hdr_15b.bin", b"ZVLOOK01\x01\x00\x00\x00\x01\x00\x00"),
                ("partial_hdr_19b.bin", b"ZVLOOK01" + struct.pack("<III", 1, 1, 2156)[:11]),
            ]
            for fname, payload in short_payloads:
                p = tdir / fname
                p.write_bytes(payload)
                with self.assertRaises(ValueError) as ref_cm:
                    _ref_parse_bin_file(str(p))
                with self.assertRaises(ValueError) as opt_cm:
                    lut_studio.parse_bin_file(str(p))
                self.assertEqual(str(opt_cm.exception), f"{fname} không phải gói ZVLOOK01 .BIN hợp lệ")
                self.assertEqual(str(opt_cm.exception), str(ref_cm.exception))

            bad_magic_payloads = [
                ("wrong_magic_20b.bin", b"ZVLOOK02" + struct.pack("<III", 1, 1, 2156)),
                ("zeros_2180b.bin", b"\x00" * 2180),
                ("elf_module.bin", b"\x7fELF\x01\x01\x01\x00" + b"\x99" * 4096),
                ("sds_shutter.bin", b"SDS\x00\x01\x02\x03\x04" + b"\x55" * 29432),
                ("misnamed_cube.bin", (b"TITLE \"Test\"\nLUT_1D_SIZE 2\n0 0 0\n1 1 1\n" * 80)),
            ]
            for fname, payload in bad_magic_payloads:
                p = tdir / fname
                p.write_bytes(payload)
                with self.assertRaises(ValueError) as ref_cm:
                    _ref_parse_bin_file(str(p))
                with self.assertRaises(ValueError) as opt_cm:
                    lut_studio.parse_bin_file(str(p))
                self.assertEqual(str(opt_cm.exception), f"{fname} không phải gói ZVLOOK01 .BIN hợp lệ")
                self.assertEqual(str(opt_cm.exception), str(ref_cm.exception))

    def test_truncated_single_slot_and_multislot_bin_raise_value_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)

            # Single-slot valid header (need = 20 + 2156 + 4 = 2180 B) truncated below 2180 B
            full_1 = lut_studio.pack_zvlook_bin(_build_diverse_looks(1))
            for cut_len in (20, 64, 1024, 2176, 2179):
                p = tdir / f"trunc_1slot_{cut_len}.bin"
                p.write_bytes(full_1[:cut_len])
                with self.assertRaises(ValueError) as ref_cm:
                    _ref_parse_bin_file(str(p))
                with self.assertRaises(ValueError) as opt_cm:
                    lut_studio.parse_bin_file(str(p))
                self.assertEqual(str(opt_cm.exception), f"{p.name} không phải gói ZVLOOK01 .BIN hợp lệ")
                self.assertEqual(str(opt_cm.exception), str(ref_cm.exception))

            # Multi-slot cnt=5 (need = 20 + 5 * 2156 + 4 = 10,804 B) truncated to 3,000 B
            # Stock _ref_parse_bin_file crashes mid-loop with struct.error; optimized raises clean ValueError.
            full_5 = lut_studio.pack_zvlook_bin(_build_diverse_looks(5))
            p_3000 = tdir / "trunc_5slot_3000b.bin"
            p_3000.write_bytes(full_5[:3000])
            with self.assertRaises(struct.error):
                _ref_parse_bin_file(str(p_3000))
            with self.assertRaises(ValueError) as opt_cm:
                lut_studio.parse_bin_file(str(p_3000))
            self.assertEqual(
                str(opt_cm.exception),
                "trunc_5slot_3000b.bin không phải gói ZVLOOK01 .BIN hợp lệ",
            )

            # Verify Api.browse_lut_files surfaces the clean Vietnamese ValueError message
            api = app.Api()

            class _StubWin:
                def create_file_dialog(self, *_a: object, **_kw: object) -> list[str]:
                    return [str(p_3000)]

            api.set_window(_StubWin())  # type: ignore[arg-type]
            browse_res = api.browse_lut_files()
            self.assertFalse(browse_res["ok"])
            self.assertEqual(
                browse_res["error"],
                "trunc_5slot_3000b.bin không phải gói ZVLOOK01 .BIN hợp lệ",
            )

            # Other truncated multi-slot lengths (including missing 4-byte file CRC trailer)
            for slot_cnt, cut_len in (
                (5, 2180),
                (5, 20 + 5 * lut_studio.ZVC_REC_BYTES),      # 10,800 B: missing 4-byte file CRC
                (5, 20 + 5 * lut_studio.ZVC_REC_BYTES + 3),  # 10,803 B: 1 byte short of need
                (18, 15000),
                (18, 20 + 18 * lut_studio.ZVC_REC_BYTES + 3),  # 38,831 B: 1 byte short of 38,832 B
            ):
                full_n = lut_studio.pack_zvlook_bin(_build_diverse_looks(slot_cnt))
                p_cut = tdir / f"trunc_{slot_cnt}slot_{cut_len}b.bin"
                p_cut.write_bytes(full_n[:cut_len])
                with self.assertRaises(ValueError) as cm:
                    lut_studio.parse_bin_file(str(p_cut))
                self.assertEqual(
                    str(cm.exception),
                    f"{p_cut.name} không phải gói ZVLOOK01 .BIN hợp lệ",
                )

    def test_bad_header_ver_cnt_rsz_exact_message_parity(self) -> None:
        bad_headers = [
            (0, 1, lut_studio.ZVC_REC_BYTES),
            (2, 1, lut_studio.ZVC_REC_BYTES),
            (99, 5, lut_studio.ZVC_REC_BYTES),
            (0xFFFFFFFF, 1, lut_studio.ZVC_REC_BYTES),
            (1, 0, lut_studio.ZVC_REC_BYTES),
            (1, 19, lut_studio.ZVC_REC_BYTES),
            (1, 999, lut_studio.ZVC_REC_BYTES),
            (1, 0xFFFFFFFF, lut_studio.ZVC_REC_BYTES),
            (1, 1, 0),
            (1, 1, lut_studio.ZVC_REC_BYTES - 1),
            (1, 1, lut_studio.ZVC_REC_BYTES + 1),
            (1, 1, 4096),
            (2, 0, 1234),
        ]
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            for idx, (ver, cnt, rsz) in enumerate(bad_headers):
                hdr = lut_studio.ZVC_HDR_MAGIC + struct.pack("<III", ver, cnt, rsz)
                expected_msg = f"Header ZVLOOK01 không hợp lệ (ver={ver}, cnt={cnt})"

                # Full >= 2,180 B file: compare directly against stock _ref_parse_bin_file
                p_full = tdir / f"bad_full_{idx}.bin"
                p_full.write_bytes(hdr + (b"\x00" * (lut_studio.ZVC_REC_BYTES + 4)))
                with self.assertRaises(ValueError) as ref_cm:
                    _ref_parse_bin_file(str(p_full))
                with self.assertRaises(ValueError) as opt_cm:
                    lut_studio.parse_bin_file(str(p_full))
                self.assertEqual(str(opt_cm.exception), expected_msg)
                self.assertEqual(str(opt_cm.exception), str(ref_cm.exception))

                # Minimal 20 B header-only file: also hits exact invalid-header ValueError
                p_hdr = tdir / f"bad_hdr20_{idx}.bin"
                p_hdr.write_bytes(hdr)
                with self.assertRaises(ValueError) as hdr_cm:
                    lut_studio.parse_bin_file(str(p_hdr))
                self.assertEqual(str(hdr_cm.exception), expected_msg)

    def test_large_12mb_64mb_300mb_tracemalloc_peak_under_32kb(self) -> None:
        max_peak_bytes = 32 * 1024  # 32 KB ceiling
        sizes_mb = (12, 64, 300)

        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            for mb in sizes_mb:
                total_bytes = mb * 1024 * 1024

                # 1. Non-LUT large firmware / NAND dump .bin
                p_non_lut = tdir / f"nand_dump_{mb}mb.bin"
                _write_sized_file(p_non_lut, b"SONYFIRM_NAND_IMG_V203\x00\x00", total_bytes)
                got_err: list[str] = []

                def _call_non_lut(target: Path = p_non_lut) -> None:
                    try:
                        lut_studio.parse_bin_file(str(target))
                    except ValueError as exc:
                        got_err.append(str(exc))
                        raise

                peak_non_lut = _measure_tracemalloc_peak(_call_non_lut)
                self.assertEqual(got_err, [f"{p_non_lut.name} không phải gói ZVLOOK01 .BIN hợp lệ"])
                self.assertLess(
                    peak_non_lut,
                    max_peak_bytes,
                    f"Non-LUT {mb} MB peak heap {peak_non_lut} B exceeded 32 KB",
                )
                p_non_lut.unlink()

                # 2. Corrupt-header large .bin (ZVLOOK01 magic + cnt=999)
                p_corrupt = tdir / f"corrupt_cnt999_{mb}mb.bin"
                corrupt_hdr = lut_studio.ZVC_HDR_MAGIC + struct.pack(
                    "<III", 1, 999, lut_studio.ZVC_REC_BYTES
                )
                _write_sized_file(p_corrupt, corrupt_hdr, total_bytes)
                got_corrupt_err: list[str] = []

                def _call_corrupt(target: Path = p_corrupt) -> None:
                    try:
                        lut_studio.parse_bin_file(str(target))
                    except ValueError as exc:
                        got_corrupt_err.append(str(exc))
                        raise

                peak_corrupt = _measure_tracemalloc_peak(_call_corrupt)
                self.assertEqual(
                    got_corrupt_err,
                    ["Header ZVLOOK01 không hợp lệ (ver=1, cnt=999)"],
                )
                self.assertLess(
                    peak_corrupt,
                    max_peak_bytes,
                    f"Corrupt-header {mb} MB peak heap {peak_corrupt} B exceeded 32 KB",
                )
                p_corrupt.unlink()

    def test_valid_bin_with_trailing_garbage_bounded_read_and_parity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            for slot_cnt in (1, 18):
                clean_bytes = lut_studio.pack_zvlook_bin(_build_diverse_looks(slot_cnt))
                clean_path = tdir / f"TRAILING_TEST_{slot_cnt}.BIN"
                clean_path.write_bytes(clean_bytes)
                expected = _ref_parse_bin_file(str(clean_path))
                clean_peak = _measure_tracemalloc_peak(
                    lambda target=clean_path: lut_studio.parse_bin_file(str(target))
                )
                clean_path.unlink()

                for extra_bytes in (4096, 12 * 1024 * 1024, 64 * 1024 * 1024, 300 * 1024 * 1024):
                    padded_path = tdir / f"TRAILING_TEST_{slot_cnt}.BIN"
                    _write_sized_file(
                        padded_path,
                        clean_bytes + b"TRAILING_GARBAGE_HDR",
                        len(clean_bytes) + 20 + extra_bytes,
                    )
                    res, err, stats, _ns = _run_with_counted_io(
                        lut_studio.parse_bin_file,
                        str(padded_path),
                    )
                    self.assertIsNone(err)
                    self.assertEqual(res, expected)
                    # Max valid 18-slot bundle is 38,832 B; BufferedReader reads at most one
                    # rounding block past need (<= 49,152 B), never megabytes of trailing data.
                    self.assertLessEqual(stats["bytes"], 49152)

                    peak = _measure_tracemalloc_peak(
                        lambda target=padded_path: lut_studio.parse_bin_file(str(target))
                    )
                    # Peak heap matches clean bundle (18 parsed Look dicts ~368 KB) regardless of 300 MB tail.
                    self.assertLess(peak, 512 * 1024)
                    self.assertLess(abs(peak - clean_peak), 16 * 1024)
                    padded_path.unlink()

    def test_interleaved_measured_and_simulated_usb2_benchmark_sanity(self) -> None:
        rows = run_benchmarks(rounds=5, max_mb=64)
        by_name = {r["workload"]: r for r in rows}

        abay = by_name["valid_18slot_abaycine_38_8kb"]
        self.assertEqual(abay["base_raw_bytes"], 38832)
        self.assertEqual(abay["opt_raw_bytes"], 38832)
        self.assertAlmostEqual(abay["sim_speedup"], 1.0, delta=0.15)

        non_lut_64 = by_name["non_lut_64mb_bin"]
        self.assertEqual(non_lut_64["base_raw_bytes"], 64 * 1024 * 1024)
        self.assertLessEqual(non_lut_64["opt_raw_bytes"], 16384)
        self.assertLess(non_lut_64["opt_peak_bytes"], 32 * 1024)
        self.assertGreater(non_lut_64["sim_speedup"], 1000.0)
        self.assertGreater(non_lut_64["meas_speedup"], 5.0)

        corrupt_64 = by_name["corrupt_hdr_cnt999_64mb_bin"]
        self.assertEqual(corrupt_64["base_raw_bytes"], 64 * 1024 * 1024)
        self.assertLessEqual(corrupt_64["opt_raw_bytes"], 16384)
        self.assertLess(corrupt_64["opt_peak_bytes"], 32 * 1024)
        self.assertGreater(corrupt_64["sim_speedup"], 1000.0)


# ---------------------------------------------------------------------------
# Interleaved MEASURED + SIMULATED (22 MB/s cold USB 2.0 SD, 0.40 ms latency)
# ---------------------------------------------------------------------------

def _call_allow_value_error(fn: Callable[[str], Any], path: str) -> Any:
    try:
        return fn(path)
    except ValueError as exc:
        return str(exc)


def _pct_iqr(samples_us: list[float]) -> tuple[float, float, float, float]:
    s = sorted(samples_us)
    n = len(s)
    med = statistics.median(s)
    q1 = s[n // 4]
    q3 = s[(3 * n) // 4]
    return med, (q3 - q1), s[0], s[-1]


def run_benchmarks(rounds: int = 15, max_mb: int = 300) -> list[dict[str, Any]]:
    """Run interleaved MEASURED local wall-clock + SIMULATED cold USB 2.0 SD benchmarks."""
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        valid_1 = lut_studio.pack_zvlook_bin(_build_diverse_looks(1))
        valid_18 = lut_studio.pack_zvlook_bin(_build_diverse_looks(18))
        corrupt_hdr = lut_studio.ZVC_HDR_MAGIC + struct.pack(
            "<III", 1, 999, lut_studio.ZVC_REC_BYTES
        )

        specs: list[tuple[str, str, bytes, int]] = [
            ("valid_1slot_2_1kb", "1-slot valid ZVLOOK01 .BIN (2,180 B)", valid_1, len(valid_1)),
            (
                "valid_18slot_abaycine_38_8kb",
                "18-slot valid ABAYCINE.BIN (38,832 B — honest ~1.0x)",
                valid_18,
                len(valid_18),
            ),
            (
                "non_lut_sds_sound_29kb",
                "Non-LUT Sony SDS shutter sound .bin (29,440 B)",
                b"SDS\x00\x01\x02\x03\x04",
                29440,
            ),
            (
                "valid_18slot_plus_64mb_trailing",
                "18-slot valid .BIN + 64 MB trailing garbage",
                valid_18 + b"TRAILING_GARBAGE",
                len(valid_18) + 64 * 1024 * 1024,
            ),
            ("non_lut_12mb_bin", "12 MB non-LUT firmware/update .bin", b"SONYFIRM_12M", 12 * 1024 * 1024),
            (
                "corrupt_hdr_cnt999_12mb_bin",
                "12 MB corrupt-header (ZVLOOK01 + cnt=999) .bin",
                corrupt_hdr,
                12 * 1024 * 1024,
            ),
            ("non_lut_64mb_bin", "64 MB non-LUT NAND partition .bin", b"SONYFIRM_64M", 64 * 1024 * 1024),
            (
                "corrupt_hdr_cnt999_64mb_bin",
                "64 MB corrupt-header (ZVLOOK01 + cnt=999) .bin",
                corrupt_hdr,
                64 * 1024 * 1024,
            ),
        ]
        if max_mb >= 300:
            specs.extend([
                (
                    "non_lut_300mb_bin",
                    "300 MB non-LUT camera firmware dump .bin",
                    b"SONYFIRM_300M",
                    300 * 1024 * 1024,
                ),
                (
                    "corrupt_hdr_cnt999_300mb_bin",
                    "300 MB corrupt-header (ZVLOOK01 + cnt=999) .bin",
                    corrupt_hdr,
                    300 * 1024 * 1024,
                ),
            ])

        for key, label, prefix, total_bytes in specs:
            fpath = tdir / f"{key}.bin"
            _write_sized_file(fpath, prefix, total_bytes, materialize=True)
            p_str = str(fpath)

            # Warmup & parity verification
            out_base = _call_allow_value_error(_ref_parse_bin_file, p_str)
            out_opt = _call_allow_value_error(lut_studio.parse_bin_file, p_str)
            if out_base != out_opt:
                raise AssertionError(f"Parity mismatch on {key}")

            # Peak Python heap via tracemalloc
            base_peak = _measure_tracemalloc_peak(lambda: _ref_parse_bin_file(p_str))
            opt_peak = _measure_tracemalloc_peak(lambda: lut_studio.parse_bin_file(p_str))

            # Exact observed OS FileIO stats + interleaved SIMULATED USB 2.0 SD samples
            base_sim_ms: list[float] = []
            opt_sim_ms: list[float] = []
            base_stats_last: dict[str, int] = {}
            opt_stats_last: dict[str, int] = {}
            for r in range(rounds):
                if r % 2 == 0:
                    _, _, bs, b_cpu_ns = _run_with_counted_io(_ref_parse_bin_file, p_str)
                    _, _, os_, o_cpu_ns = _run_with_counted_io(lut_studio.parse_bin_file, p_str)
                else:
                    _, _, os_, o_cpu_ns = _run_with_counted_io(lut_studio.parse_bin_file, p_str)
                    _, _, bs, b_cpu_ns = _run_with_counted_io(_ref_parse_bin_file, p_str)
                base_stats_last = bs
                opt_stats_last = os_
                b_io_ms = (
                    bs["opens"] * USB2_SD_OPEN_READ_LATENCY_MS
                    + (bs["bytes"] / USB2_SD_READ_BYTES_PER_SEC) * 1000.0
                )
                o_io_ms = (
                    os_["opens"] * USB2_SD_OPEN_READ_LATENCY_MS
                    + (os_["bytes"] / USB2_SD_READ_BYTES_PER_SEC) * 1000.0
                )
                base_sim_ms.append(b_io_ms + b_cpu_ns / 1_000_000.0)
                opt_sim_ms.append(o_io_ms + o_cpu_ns / 1_000_000.0)

            # Interleaved MEASURED unpatched wall-clock samples (microseconds)
            reps = 25 if total_bytes <= 65536 else 1
            base_meas_us: list[float] = []
            opt_meas_us: list[float] = []
            for r in range(rounds):
                if r % 2 == 0:
                    t0 = time.perf_counter_ns()
                    for _ in range(reps):
                        _call_allow_value_error(_ref_parse_bin_file, p_str)
                    t1 = time.perf_counter_ns()
                    for _ in range(reps):
                        _call_allow_value_error(lut_studio.parse_bin_file, p_str)
                    t2 = time.perf_counter_ns()
                    base_meas_us.append((t1 - t0) / 1000.0 / reps)
                    opt_meas_us.append((t2 - t1) / 1000.0 / reps)
                else:
                    t0 = time.perf_counter_ns()
                    for _ in range(reps):
                        _call_allow_value_error(lut_studio.parse_bin_file, p_str)
                    t1 = time.perf_counter_ns()
                    for _ in range(reps):
                        _call_allow_value_error(_ref_parse_bin_file, p_str)
                    t2 = time.perf_counter_ns()
                    opt_meas_us.append((t1 - t0) / 1000.0 / reps)
                    base_meas_us.append((t2 - t1) / 1000.0 / reps)

            b_med, b_iqr, b_min, b_max = _pct_iqr(base_meas_us)
            o_med, o_iqr, o_min, o_max = _pct_iqr(opt_meas_us)
            bs_med, bs_iqr, bs_min, bs_max = _pct_iqr(base_sim_ms)
            os_med, os_iqr, os_min, os_max = _pct_iqr(opt_sim_ms)

            results.append({
                "workload": key,
                "label": label,
                "file_bytes": total_bytes,
                "base_peak_bytes": base_peak,
                "opt_peak_bytes": opt_peak,
                "base_raw_bytes": base_stats_last["bytes"],
                "opt_raw_bytes": opt_stats_last["bytes"],
                "meas_base": (b_med, b_iqr, b_min, b_max),
                "meas_opt": (o_med, o_iqr, o_min, o_max),
                "meas_speedup": b_med / o_med if o_med > 0 else 0.0,
                "sim_base": (bs_med, bs_iqr, bs_min, bs_max),
                "sim_opt": (os_med, os_iqr, os_min, os_max),
                "sim_speedup": bs_med / os_med if os_med > 0 else 0.0,
            })
            fpath.unlink()

    return results


def _fmt_bytes(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.2f} MiB ({n:,} B)"
    if n >= 1024:
        return f"{n / 1024:.2f} KiB ({n:,} B)"
    return f"{n:,} B"


def _print_benchmark_report(rounds: int = 15) -> None:
    rows = run_benchmarks(rounds=rounds, max_mb=300)
    print(f"### MEASURED (Local macOS APFS wall-clock + `tracemalloc` peak heap, {rounds} interleaved rounds)")
    print("| Workload | Baseline median (IQR; min..max) | Optimized median (IQR; min..max) | Speedup | Baseline peak heap | Optimized peak heap |")
    print("|---|---:|---:|---:|---:|---:|")
    for r in rows:
        bm, bi, bmin, bmax = r["meas_base"]
        om, oi, omin, omax = r["meas_opt"]
        print(
            f"| {r['label']} | {bm:.2f} us (IQR {bi:.2f}; {bmin:.2f}..{bmax:.2f}) | "
            f"{om:.2f} us (IQR {oi:.2f}; {omin:.2f}..{omax:.2f}) | **{r['meas_speedup']:.2f}x** | "
            f"{_fmt_bytes(r['base_peak_bytes'])} | {_fmt_bytes(r['opt_peak_bytes'])} |"
        )
    print()
    print(
        f"### SIMULATED (`22 MB/s` cold USB 2.0 SD card reader, `0.40 ms` open+read latency "
        f"+ measured Python CPU over observed `FileIO` bytes, {rounds} interleaved rounds)"
    )
    print("| Workload | Baseline raw OS bytes | Optimized raw OS bytes | Baseline median (IQR) | Optimized median (IQR) | Speedup |")
    print("|---|---:|---:|---:|---:|---:|")
    for r in rows:
        bm, bi, _bmin, _bmax = r["sim_base"]
        om, oi, _omin, _omax = r["sim_opt"]
        print(
            f"| {r['label']} | {r['base_raw_bytes']:,} B | {r['opt_raw_bytes']:,} B | "
            f"{bm:.3f} ms (IQR {bi:.3f}) | {om:.3f} ms (IQR {oi:.3f}) | **{r['sim_speedup']:.2f}x** |"
        )


if __name__ == "__main__":
    if "--bench" in sys.argv:
        _print_benchmark_report()
    else:
        unittest.main(verbosity=2)
