"""
Pure-stdlib unit tests for batch LUT import tail-pruning, non-blocking Windows SD probing,
atomic 56-pack SD installation, cached built-in presets, and coalesced console logging.
"""
from __future__ import annotations

import ctypes
import json
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path, PureWindowsPath
from unittest import mock


def _install_hardware_and_ui_stubs() -> None:
    """Block all real USB hardware access before importing any project module."""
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


def _write_synthetic_cube_3d(path: Path, size: int, idx: int) -> None:
    """Write a deterministic valid 3D .cube LUT with unique per-index color transform."""
    gain_r = 0.80 + (idx % 37) * 0.01
    gain_g = 0.85 + (idx % 29) * 0.01
    gain_b = 0.75 + (idx % 41) * 0.01
    lift = (idx % 11) * 0.005
    lines = [
        f'TITLE "Look {idx:03d}"',
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
        f"LUT_3D_SIZE {size}",
    ]
    denom = float(size - 1)
    for bi in range(size):
        b = bi / denom
        for gi in range(size):
            g = gi / denom
            for ri in range(size):
                r = ri / denom
                ro = min(1.0, max(0.0, lift + r * gain_r + 0.02 * g))
                go = min(1.0, max(0.0, lift + g * gain_g + 0.01 * b))
                bo = min(1.0, max(0.0, lift + b * gain_b + 0.02 * r))
                lines.append(f"{ro:.6f} {go:.6f} {bo:.6f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_synthetic_cube_1d(path: Path, size: int, idx: int) -> None:
    lines = [f'TITLE "Curve1D {idx:03d}"', f"LUT_1D_SIZE {size}"]
    denom = float(size - 1)
    gamma = 0.85 + (idx % 15) * 0.03
    for i in range(size):
        v = (i / denom) ** gamma
        lines.append(f"{v:.6f} {v:.6f} {v:.6f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _naive_full_import(paths: list[Path], max_slots: int = 18) -> tuple[list[dict], int]:
    loaded: list[dict] = []
    for p in paths:
        low = p.name.lower()
        if low.endswith(".cube"):
            loaded.append(lut_studio.parse_cube_file(str(p)))
        elif low.endswith(".bin"):
            loaded.extend(lut_studio.parse_bin_file(str(p)))
    return loaded[-max_slots:], len(loaded)


class TestUsbStubGuard(unittest.TestCase):
    def test_real_usb_is_blocked(self) -> None:
        import usb.core  # type: ignore[import-not-found]
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.core.find()
        res = app.Api().check_usb()
        self.assertFalse(res["connected"])
        self.assertIn("REAL USB BLOCKED", res["mode"])


class TestBatchLutImport(unittest.TestCase):
    def test_import_lut_paths_1_18_50_200_equivalence_and_tail_only_parse(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            all_paths: list[Path] = []
            for i in range(200):
                p = root / f"look_{i:03d}.cube"
                if i % 25 == 7:
                    _write_synthetic_cube_1d(p, 32, i)
                else:
                    _write_synthetic_cube_3d(p, 5, i)
                all_paths.append(p)

            for count in (1, 18, 50, 200):
                subset = all_paths[:count]
                expected_looks, expected_total = _naive_full_import(subset, max_slots=18)

                orig_parse_cube = lut_studio.parse_cube_file
                with mock.patch.object(
                    lut_studio, "parse_cube_file", wraps=orig_parse_cube
                ) as spy_parse:
                    res = app.import_lut_paths(subset, max_slots=18)

                self.assertTrue(res["ok"], msg=f"Failed for count={count}: {res}")
                self.assertEqual(res["total_count"], expected_total)
                self.assertEqual(res["total_count"], count)
                self.assertEqual(len(res["looks"]), min(count, 18))
                self.assertEqual(res["looks"], expected_looks)
                self.assertEqual(spy_parse.call_count, min(count, 18))

    def test_corrupt_or_missing_in_pruned_prefix_rejected_identically(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths: list[Path] = []
            for i in range(200):
                p = root / f"lut_{i:03d}.cube"
                _write_synthetic_cube_3d(p, 4, i)
                paths.append(p)

            # 1. Missing file in first 182 files (index 0, 91, 181)
            for missing_idx in (0, 91, 181):
                mutated = list(paths)
                mutated[missing_idx] = root / f"missing_{missing_idx}.cube"
                res = app.import_lut_paths(mutated, max_slots=18)
                self.assertFalse(res["ok"])
                self.assertIn("missing_", res["error"])

            # 2. Corrupt small files in first 182 files
            bad_cases = [
                (0, "empty.cube", ""),
                (45, "header_only.cube", 'TITLE "Only Header"\nLUT_3D_SIZE 4\n'),
                (120, "bad_size_int.cube", "LUT_3D_SIZE not_an_int\n0 0 0\n"),
                (150, "size_one.cube", "LUT_3D_SIZE 1\n0.0 0.0 0.0\n"),
                (181, "truncated_rows.cube", "LUT_3D_SIZE 4\n" + ("0.1 0.2 0.3\n" * 63)),
            ]
            for idx, name, content in bad_cases:
                bad_file = root / name
                bad_file.write_text(content, encoding="utf-8")
                with self.assertRaises(ValueError) as expected_exc:
                    lut_studio.parse_cube_file(str(bad_file))

                mutated = list(paths)
                mutated[idx] = bad_file
                res = app.import_lut_paths(mutated, max_slots=18)
                self.assertFalse(res["ok"], msg=f"Should reject {name} at {idx}")
                self.assertEqual(res["error"], str(expected_exc.exception))

            # 3. Large (> 64 KB) 33^3 .cube file truncated at 85% or tail-corrupted in first 182 files
            large_valid = root / "large_33.cube"
            _write_synthetic_cube_3d(large_valid, 33, 999)
            self.assertGreater(large_valid.stat().st_size, 65536)
            raw_lines = large_valid.read_text(encoding="utf-8").splitlines()

            large_trunc = root / "large_33_trunc.cube"
            large_trunc.write_text("\n".join(raw_lines[:30000]) + "\n", encoding="utf-8")
            self.assertGreater(large_trunc.stat().st_size, 65536)

            large_tail_bad = root / "large_33_tail_bad.cube"
            corrupted_lines = raw_lines[:-1] + ["CORRUPT_ROW_DATA xyz 123"]
            large_tail_bad.write_text("\n".join(corrupted_lines) + "\n", encoding="utf-8")

            for bad_large in (large_trunc, large_tail_bad):
                with self.assertRaises(ValueError) as expected_exc:
                    lut_studio.parse_cube_file(str(bad_large))
                mutated = list(paths)
                mutated[77] = bad_large
                res = app.import_lut_paths(mutated, max_slots=18)
                self.assertFalse(res["ok"])
                self.assertEqual(res["error"], str(expected_exc.exception))

    def test_mixed_multi_slot_bin_and_cube_boundary_and_corrupt_bin(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            presets = lut_studio.get_builtin_presets()

            # Build three .bin bundles: 12 looks, 10 looks, and 6 looks
            bin_early = root / "early_12.bin"
            bin_early.write_bytes(lut_studio.pack_zvlook_bin(presets[:12]))

            bin_straddle = root / "straddle_10.bin"
            bin_straddle.write_bytes(lut_studio.pack_zvlook_bin(presets[2:12]))

            bin_tail = root / "tail_6.bin"
            bin_tail.write_bytes(lut_studio.pack_zvlook_bin(presets[12:18]))

            cubes = []
            for i in range(30):
                cp = root / f"mix_{i:02d}.cube"
                _write_synthetic_cube_3d(cp, 4, i + 500)
                cubes.append(cp)

            # Order: 25 cubes + early_12.bin + 3 cubes + straddle_10.bin + 2 cubes + tail_6.bin + 2 cubes
            # Total looks = 25 + 12 + 3 + 10 + 2 + 6 + 2 = 60 looks.
            # Last 18 looks come from: last 8 of straddle_10.bin + 2 cubes + tail_6.bin (6) + 2 cubes = 18!
            mixed: list[Path] = (
                cubes[:25]
                + [bin_early]
                + cubes[25:28]
                + [bin_straddle]
                + cubes[28:30]
                + [bin_tail]
            )
            tail_extra_1 = root / "tail_extra_1.cube"
            tail_extra_2 = root / "tail_extra_2.cube"
            _write_synthetic_cube_3d(tail_extra_1, 4, 801)
            _write_synthetic_cube_3d(tail_extra_2, 4, 802)
            mixed.extend([tail_extra_1, tail_extra_2])

            expected_looks, expected_total = _naive_full_import(mixed, max_slots=18)
            orig_parse_bin = lut_studio.parse_bin_file
            orig_parse_cube = lut_studio.parse_cube_file
            with mock.patch.object(lut_studio, "parse_bin_file", wraps=orig_parse_bin) as spy_bin, \
                 mock.patch.object(lut_studio, "parse_cube_file", wraps=orig_parse_cube) as spy_cube:
                res = app.import_lut_paths(mixed, max_slots=18)

            self.assertTrue(res["ok"])
            self.assertEqual(res["total_count"], expected_total)
            self.assertEqual(res["total_count"], 60)
            self.assertEqual(res["looks"], expected_looks)
            # early_12.bin and first 28 cubes must NOT be full-parsed!
            self.assertEqual(spy_bin.call_count, 2)   # straddle_10.bin + tail_6.bin
            self.assertEqual(spy_cube.call_count, 4)  # cubes[28:30] + tail_extra_1..2

            # Corrupt CRC in early_12.bin (in pruned prefix) must still be rejected!
            corrupt_bin = root / "corrupt_crc.bin"
            raw = bytearray(bin_early.read_bytes())
            raw[64] ^= 0xFF
            corrupt_bin.write_bytes(bytes(raw))
            mutated = list(mixed)
            mutated[25] = corrupt_bin
            bad_res = app.import_lut_paths(mutated, max_slots=18)
            self.assertFalse(bad_res["ok"])
            self.assertIn("CRC32", bad_res["error"])

    def test_browse_lut_files_and_crlf_chunk_boundary(self) -> None:
        api = app.Api()
        self.assertFalse(api.browse_lut_files()["ok"])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Build a >64KB CRLF .cube file whose header has comments padding across 8192B boundary
            padded_crlf = root / "padded_crlf.cube"
            comment_pad = ("# " + ("x" * 76) + "\r\n") * 105  # ~8,400 bytes
            body_lines = [comment_pad + 'TITLE "CRLF Padded"\r\nLUT_3D_SIZE 17\r\n']
            for i in range(17 ** 3):
                v = (i % 17) / 16.0
                body_lines.append(f"{v:.6f} {v:.6f} {v:.6f}\r\n")
            padded_crlf.write_bytes("".join(body_lines).encode("utf-8"))
            self.assertGreater(padded_crlf.stat().st_size, 65536)
            self.assertEqual(lut_studio.validate_lut_file_quick(padded_crlf), 1)

            files = [padded_crlf]
            for i in range(24):
                p = root / f"dlg_{i:02d}.cube"
                _write_synthetic_cube_3d(p, 4, i)
                files.append(p)

            fake_win = types.SimpleNamespace(create_file_dialog=lambda *a, **kw: files)
            api.set_window(fake_win)  # type: ignore[arg-type]
            res = api.browse_lut_files()
            self.assertTrue(res["ok"])
            self.assertEqual(res["total_count"], 25)
            self.assertEqual(len(res["looks"]), 18)

            fake_cancel = types.SimpleNamespace(create_file_dialog=lambda *a, **kw: None)
            api.set_window(fake_cancel)  # type: ignore[arg-type]
            self.assertEqual(api.browse_lut_files(), {"ok": True, "looks": [], "total_count": 0})


class _FakeKernel32:
    """Mock Windows kernel32 DLL simulating a 4-slot USB card reader + fixed OS drive."""

    def __init__(
        self,
        *,
        has_thread_err_mode: bool = True,
        thread_err_mode_succeeds: bool = True,
        initial_mode: int = 0x0004,
        fail_in_probe: bool = False,
    ) -> None:
        self.mode = initial_mode
        self.thread_mode_calls: list[tuple[int, bool]] = []
        self.proc_mode_calls: list[int] = []
        self.vol_info_calls: list[str] = []
        self._thread_err_mode_succeeds = thread_err_mode_succeeds
        self._fail_in_probe = fail_in_probe

        # Drives present: C:\ (fixed=3), E:\ F:\ G:\ (empty removable=2), H:\ (Sony SD=2), I:\ (plain SD=2)
        self._drive_types = {
            "C:\\": 3,
            "E:\\": 2,
            "F:\\": 2,
            "G:\\": 2,
            "H:\\": 2,
            "I:\\": 2,
        }
        self._ready_volumes = {"H:\\", "I:\\"}

        if has_thread_err_mode:
            self.SetThreadErrorMode = self._set_thread_error_mode

    def _set_thread_error_mode(self, new_mode: int, old_mode_ptr: object) -> int:
        self.thread_mode_calls.append((new_mode, old_mode_ptr is not None))
        if not self._thread_err_mode_succeeds:
            return 0
        prev = self.mode
        self.mode = new_mode
        if old_mode_ptr is not None:
            ctypes.cast(old_mode_ptr, ctypes.POINTER(ctypes.c_uint))[0] = prev  # type: ignore[arg-type]
        return 1

    def SetErrorMode(self, new_mode: int) -> int:
        self.proc_mode_calls.append(new_mode)
        prev = self.mode
        self.mode = new_mode
        return prev

    def GetLogicalDrives(self) -> int:
        mask = 0
        for letter in self._drive_types:
            idx = ord(letter[0]) - 65
            mask |= 1 << idx
        return mask

    def GetDriveTypeW(self, letter: str) -> int:
        return self._drive_types.get(letter, 1)

    def GetVolumeInformationW(
        self,
        root: str,
        vol_name_buf: object,
        vol_name_sz: int,
        serial_ptr: object,
        max_comp_ptr: object,
        flags_ptr: object,
        fs_name_buf: object,
        fs_name_sz: int,
    ) -> int:
        self.vol_info_calls.append(root)
        if self._fail_in_probe and root == "F:\\":
            raise OSError("Simulated Win32 I/O error")
        return 1 if root in self._ready_volumes else 0


class TestListSdDrivesWindows(unittest.TestCase):
    def _run_with_fake_kernel32(
        self, fake_k32: _FakeKernel32, existing_paths: set[str]
    ) -> tuple[list[dict], list[str]]:
        exists_calls: list[str] = []

        class _FakeWinPath(PureWindowsPath):
            def exists(self) -> bool:
                norm = str(self)
                exists_calls.append(norm)
                return norm in existing_paths

        fake_windll = types.SimpleNamespace(kernel32=fake_k32)
        with mock.patch.object(lut_studio.os, "name", "nt"), \
             mock.patch.object(lut_studio.ctypes, "windll", fake_windll, create=True), \
             mock.patch.object(lut_studio, "Path", _FakeWinPath):
            result = lut_studio.list_sd_drives()
        return result, exists_calls

    def test_four_slot_reader_skips_unready_slots_with_zero_exists_calls(self) -> None:
        fake_k32 = _FakeKernel32(initial_mode=0x0002)
        # H:\ has DCIM (depth 1); I:\ is ready plain removable (no Sony folders)
        drives, exists_calls = self._run_with_fake_kernel32(fake_k32, {"H:\\DCIM"})

        self.assertEqual(
            drives,
            [
                {"drive": "H:\\", "label": "H:\\ (Sony SD)", "is_sony": True},
                {"drive": "I:\\", "label": "I:\\ (Removable)", "is_sony": False},
            ],
        )
        # Volume readiness checked once per removable drive
        self.assertEqual(fake_k32.vol_info_calls, ["E:\\", "F:\\", "G:\\", "H:\\", "I:\\"])
        # ZERO .exists() calls on unready E:\, F:\, G:\ or fixed C:\!
        for called in exists_calls:
            self.assertFalse(
                called.startswith(("C:\\", "E:\\", "F:\\", "G:\\")),
                msg=f"Unexpected .exists() on unready/fixed drive: {called}",
            )
        # Depth-1 DCIM short-circuited on H:\ in a single .exists() check!
        h_calls = [c for c in exists_calls if c.startswith("H:\\")]
        self.assertEqual(h_calls, ["H:\\DCIM"])
        # I:\ checked DCIM, ZVC, then PRIVATE\M4ROOT
        i_calls = [c for c in exists_calls if c.startswith("I:\\")]
        self.assertEqual(i_calls, ["I:\\DCIM", "I:\\ZVC", "I:\\PRIVATE\\M4ROOT"])
        # SetThreadErrorMode set SEM_FAILCRITICALERRORS (0x0001) and restored 0x0002
        self.assertEqual(fake_k32.thread_mode_calls, [(0x0001, True), (0x0002, False)])
        self.assertEqual(fake_k32.mode, 0x0002)

    def test_set_thread_error_mode_restored_on_exception(self) -> None:
        fake_k32 = _FakeKernel32(initial_mode=0x0006, fail_in_probe=True)
        with self.assertRaisesRegex(OSError, "Simulated Win32 I/O error"):
            self._run_with_fake_kernel32(fake_k32, set())
        self.assertEqual(fake_k32.thread_mode_calls, [(0x0001, True), (0x0006, False)])
        self.assertEqual(fake_k32.mode, 0x0006)

    def test_set_error_mode_fallback_when_thread_mode_missing_or_fails(self) -> None:
        for has_attr in (False, True):
            fake_k32 = _FakeKernel32(
                has_thread_err_mode=has_attr,
                thread_err_mode_succeeds=False,
                initial_mode=0x8000,
            )
            drives, _ = self._run_with_fake_kernel32(fake_k32, {"H:\\ZVC"})
            self.assertEqual(drives[0]["drive"], "H:\\")
            self.assertTrue(drives[0]["is_sony"])
            self.assertEqual(fake_k32.proc_mode_calls, [0x0001, 0x8000])
            self.assertEqual(fake_k32.mode, 0x8000)


class TestInstall56PacksAndPresets(unittest.TestCase):
    def test_install_56_packs_single_pass_and_atomic_bad_magic_preflight(self) -> None:
        api = app.Api()
        with tempfile.TemporaryDirectory() as td:
            sd_root = Path(td) / "SD_CARD"
            sd_root.mkdir()
            res = api.install_56_packs_to_sd(str(sd_root))
            self.assertTrue(res["ok"], msg=str(res))
            self.assertEqual(res["count"], 4)
            src_packs = sorted((REPO_ROOT / "lut_packs_56").glob("*.BIN"))
            self.assertEqual(len(src_packs), 4)
            expected_bytes = sum(p.stat().st_size for p in src_packs)
            self.assertEqual(res["bytes"], expected_bytes)
            for src in src_packs:
                dst = sd_root / "ZVC" / src.name
                self.assertTrue(dst.is_file())
                self.assertEqual(dst.read_bytes(), src.read_bytes())

            # Atomic failure test: pack #3 has bad magic -> clean SD stays untouched!
            bad_res_root = Path(td) / "bad_resources"
            bad_pack_dir = bad_res_root / "lut_packs_56"
            bad_pack_dir.mkdir(parents=True)
            for idx, src in enumerate(src_packs):
                payload = src.read_bytes()
                if idx == 2:
                    payload = b"BADMAGIC" + payload[8:]
                (bad_pack_dir / src.name).write_bytes(payload)

            fresh_sd = Path(td) / "FRESH_SD"
            fresh_sd.mkdir()
            # Also seed an existing SD with sentinel content to verify zero partial overwrite
            existing_sd = Path(td) / "EXISTING_SD"
            (existing_sd / "ZVC").mkdir(parents=True)
            sentinel = existing_sd / "ZVC" / src_packs[0].name
            sentinel.write_bytes(b"ORIGINAL_KEEP_INTACT")

            with mock.patch.object(app, "resource_dir", return_value=bad_res_root):
                r_fresh = api.install_56_packs_to_sd(str(fresh_sd))
                r_exist = api.install_56_packs_to_sd(str(existing_sd))

            self.assertFalse(r_fresh["ok"])
            self.assertIn("Invalid ZVLOOK01 pack", r_fresh["error"])
            self.assertFalse((fresh_sd / "ZVC").exists())

            self.assertFalse(r_exist["ok"])
            self.assertEqual(sentinel.read_bytes(), b"ORIGINAL_KEEP_INTACT")
            self.assertEqual(list((existing_sd / "ZVC").iterdir()), [sentinel])

    def test_get_builtin_presets_equality_and_mutation_isolation(self) -> None:
        first = lut_studio.get_builtin_presets()
        self.assertEqual(len(first), 18)
        for got, ref in zip(first, BUILTIN_18_LOOKS):
            for key in ("id", "name", "color", "source", "has_grid", "matrix", "chroma", "gamma", "grid"):
                self.assertEqual(got[key], ref[key])

        # Mutate returned list, top-level dict fields, and every nested list
        first[0]["id"] = "mutated_id"
        first[0]["name"] = "Mutated Name"
        first[0]["matrix"][0] = -99999
        first[0]["chroma"].clear()
        first[0]["gamma"][0] = 77777
        first[0]["grid"][3] = -12345
        first.pop()

        second = lut_studio.get_builtin_presets()
        self.assertEqual(len(second), 18)
        for got, ref in zip(second, BUILTIN_18_LOOKS):
            for key in ("id", "name", "color", "source", "has_grid", "matrix", "chroma", "gamma", "grid"):
                self.assertEqual(got[key], ref[key])


class TestCoalescedApiLog(unittest.TestCase):
    def test_single_line_immediate_and_burst_coalesced_zero_loss(self) -> None:
        js_calls: list[str] = []
        fake_win = types.SimpleNamespace(evaluate_js=lambda code: js_calls.append(code))
        api = app.Api()
        api.set_window(fake_win)  # type: ignore[arg-type]

        # Single line after quiet gap flushes immediately via addLog(...)
        special = 'Quote " & backslash \\ & </script>\nline2'
        api._log(special)
        self.assertEqual(len(js_calls), 1)
        self.assertEqual(js_calls[0], f"addLog({json.dumps(special)})")

        # Rapid burst right after first flush coalesces into addLogs([...])
        js_calls.clear()
        burst_msgs = [f"step-{i}" for i in range(40)]
        for m in burst_msgs:
            api._log(m)
        api._flush_logs()

        # Verify far fewer evaluate_js calls than 40, and 100% exact ordered delivery
        self.assertLess(len(js_calls), 5)
        delivered: list[str] = []
        for call in js_calls:
            if call.startswith("addLog("):
                delivered.append(json.loads(call[len("addLog(") : -1]))
            else:
                prefix = "(window.addLogs ? window.addLogs("
                self.assertTrue(call.startswith(prefix), msg=call)
                arr_json = call[len(prefix) :].split(") : ", 1)[0]
                delivered.extend(json.loads(arr_json))
        self.assertEqual(delivered, burst_msgs)

        # Verify quiet gap (>=16 ms) gives immediate first line, then timer flushes burst
        time.sleep(0.025)
        js_calls.clear()
        api._log("first-immediate")
        self.assertEqual(len(js_calls), 1)
        api._log("second-queued")
        api._log("third-queued")
        time.sleep(0.05)
        self.assertEqual(len(js_calls), 2)
        self.assertIn("first-immediate", js_calls[0])
        self.assertIn("second-queued", js_calls[1])
        self.assertIn("third-queued", js_calls[1])

    def test_install_mod_and_restore_flush_logs_synchronously_in_finally(self) -> None:
        js_calls: list[str] = []
        fake_win = types.SimpleNamespace(evaluate_js=lambda code: js_calls.append(code))
        api = app.Api()
        api.set_window(fake_win)  # type: ignore[arg-type]

        class _FakeDeployer:
            def __init__(self, log_fn: object) -> None:
                self._log_fn = log_fn
                self.tr = types.SimpleNamespace(reset_conn=lambda: None)

            def install_ram(self) -> str:
                for i in range(10):
                    self._log_fn(f"ram-{i}")  # type: ignore[operator]
                return "ok-ram"

            def restore_stock(self) -> str:
                for i in range(5):
                    self._log_fn(f"rest-{i}")  # type: ignore[operator]
                raise RuntimeError("simulated deploy failure")

        with mock.patch.object(app, "FW203Deployer", _FakeDeployer):
            r_ok = api.install_mod("ram")
            self.assertTrue(r_ok["ok"])
            # All 10 messages must already be flushed before install_mod returns!
            joined_ok = "\n".join(js_calls)
            for i in range(10):
                self.assertIn(f"ram-{i}", joined_ok)

            js_calls.clear()
            r_err = api.restore_stock()
            self.assertFalse(r_err["ok"])
            joined_err = "\n".join(js_calls)
            for i in range(5):
                self.assertIn(f"rest-{i}", joined_err)


if __name__ == "__main__":
    unittest.main()
