"""
Isolated unittest and interleaved benchmark suite for Round-10 camera CLI & USB driver guards:
  1. vendor/cam.py: lazy connect(*args, **kwargs) forwarding wrapper so offline imports and
     offline CLI subcommands (--help, parts, pf, snapdiff) do not eagerly load jiritsu_lib / pmca.
  2. vendor/cam.py: bounded 16 KB (1,024-line) block-vectorized cmd_hex formatting via C
     _sub.hex(' ') + 256-byte _sub.translate(_asc).decode('ascii') + batched sys.stdout.write.
  3. vendor/jiritsu_lib.py: fail-fast 0x0336 driver & wrong-mode Sony PID guards inside
     connect_hardened (without wasted reset_devices() loops), preserving transient USB retries.

Safety invariant: ALL usb.* (including libusb1, libusb0, openusb) and libusb_package modules
are hard-blocked in sys.modules BEFORE importing any repository module. Zero real USB access.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time
import types
import unittest
import warnings
from pathlib import Path
from unittest import mock


USB_STUB_MODULES = (
    "usb",
    "usb.core",
    "usb.util",
    "usb.backend",
    "usb.backend.libusb1",
    "usb.backend.libusb0",
    "usb.backend.openusb",
    "libusb_package",
)


def _install_usb_hard_block() -> None:
    """Stub all pyusb / libusb modules in sys.modules to hard-block real USB access."""

    def _blocked(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("REAL USB BLOCKED")

    usb_mod = sys.modules.get("usb") or types.ModuleType("usb")
    usb_core = sys.modules.get("usb.core") or types.ModuleType("usb.core")
    usb_util = sys.modules.get("usb.util") or types.ModuleType("usb.util")
    usb_backend = sys.modules.get("usb.backend") or types.ModuleType("usb.backend")
    usb_libusb1 = sys.modules.get("usb.backend.libusb1") or types.ModuleType(
        "usb.backend.libusb1"
    )
    usb_libusb0 = sys.modules.get("usb.backend.libusb0") or types.ModuleType(
        "usb.backend.libusb0"
    )
    usb_openusb = sys.modules.get("usb.backend.openusb") or types.ModuleType(
        "usb.backend.openusb"
    )
    libusb_pkg = sys.modules.get("libusb_package") or types.ModuleType("libusb_package")

    if not hasattr(usb_core, "USBError"):
        class BlockedUSBError(OSError):
            def __init__(
                self,
                strerror: str = "USBError",
                error_code: int | None = None,
                errno: int | None = None,
            ) -> None:
                super().__init__(errno, strerror)
                self.errno = errno
                self.backend_error_code = error_code

        usb_core.USBError = BlockedUSBError  # type: ignore[attr-defined]
    if not hasattr(usb_core, "NoBackendError"):
        class BlockedNoBackendError(OSError):
            pass

        usb_core.NoBackendError = BlockedNoBackendError  # type: ignore[attr-defined]

    usb_core.find = _blocked  # type: ignore[attr-defined]

    for _noop_attr in ("dispose_resources", "claim_interface", "release_interface"):
        if not hasattr(usb_util, _noop_attr):
            setattr(usb_util, _noop_attr, lambda *_a, **_kw: None)
    for _const, _val in (
        ("ENDPOINT_IN", 0x80),
        ("ENDPOINT_OUT", 0x00),
        ("ENDPOINT_TYPE_BULK", 0x02),
        ("CTRL_OUT", 0x00),
        ("CTRL_IN", 0x80),
        ("CTRL_TYPE_CLASS", 0x20),
        ("CTRL_TYPE_VENDOR", 0x40),
        ("CTRL_RECIPIENT_INTERFACE", 0x01),
        ("CTRL_RECIPIENT_DEVICE", 0x00),
    ):
        if not hasattr(usb_util, _const):
            setattr(usb_util, _const, _val)
    if not hasattr(usb_util, "endpoint_direction"):
        usb_util.endpoint_direction = lambda addr: addr & 0x80  # type: ignore[attr-defined]
    if not hasattr(usb_util, "endpoint_type"):
        usb_util.endpoint_type = lambda bm: bm & 0x03  # type: ignore[attr-defined]
    usb_util.find_descriptor = _blocked  # type: ignore[attr-defined]

    for _be_mod in (usb_libusb1, usb_libusb0, usb_openusb):
        _be_mod.get_backend = _blocked  # type: ignore[attr-defined]

    usb_backend.libusb1 = usb_libusb1  # type: ignore[attr-defined]
    usb_backend.libusb0 = usb_libusb0  # type: ignore[attr-defined]
    usb_backend.openusb = usb_openusb  # type: ignore[attr-defined]

    libusb_pkg.find_library = _blocked  # type: ignore[attr-defined]
    libusb_pkg.get_libusb1_backend = _blocked  # type: ignore[attr-defined]

    usb_mod.core = usb_core  # type: ignore[attr-defined]
    usb_mod.util = usb_util  # type: ignore[attr-defined]
    usb_mod.backend = usb_backend  # type: ignore[attr-defined]

    sys.modules["usb"] = usb_mod
    sys.modules["usb.core"] = usb_core
    sys.modules["usb.util"] = usb_util
    sys.modules["usb.backend"] = usb_backend
    sys.modules["usb.backend.libusb1"] = usb_libusb1
    sys.modules["usb.backend.libusb0"] = usb_libusb0
    sys.modules["usb.backend.openusb"] = usb_openusb
    sys.modules["libusb_package"] = libusb_pkg

    try:
        import Cryptodome.Hash.SHA256  # type: ignore  # noqa: F401
    except Exception:
        try:
            import Crypto.Hash.SHA256  # type: ignore  # noqa: F401
        except Exception:
            cd_mod = sys.modules.get("Cryptodome") or types.ModuleType("Cryptodome")
            cd_hash = sys.modules.get("Cryptodome.Hash") or types.ModuleType(
                "Cryptodome.Hash"
            )
            cd_sha = sys.modules.get("Cryptodome.Hash.SHA256") or types.ModuleType(
                "Cryptodome.Hash.SHA256"
            )
            cd_sha.new = hashlib.sha256  # type: ignore[attr-defined]
            cd_hash.SHA256 = cd_sha  # type: ignore[attr-defined]
            cd_mod.Hash = cd_hash  # type: ignore[attr-defined]
            sys.modules["Cryptodome"] = cd_mod
            sys.modules["Cryptodome.Hash"] = cd_hash
            sys.modules["Cryptodome.Hash.SHA256"] = cd_sha


_PRELOADED_JIRITSU = "jiritsu_lib" in sys.modules
_install_usb_hard_block()

REPO_ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = REPO_ROOT / "vendor"
os.environ.setdefault("PMCA_ROOT", str(VENDOR_DIR))
for _entry in (str(REPO_ROOT), str(VENDOR_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import cam  # type: ignore  # noqa: E402

_CAM_IMPORT_kept_JIRITSU_LAZY = (not _PRELOADED_JIRITSU) and (
    "jiritsu_lib" not in sys.modules
)


def _load_jiritsu_lib() -> types.ModuleType:
    _install_usb_hard_block()
    os.environ.setdefault("PMCA_ROOT", str(VENDOR_DIR))
    import jiritsu_lib as _jl  # type: ignore

    return _jl


def _baseline_hex_format(d: bytes | bytearray | memoryview, offset: int = 0) -> str:
    """Reference baseline b3fcd71 cmd_hex formatter (per-byte generators + print)."""
    buf = io.StringIO()
    raw = bytes(d)
    for i in range(0, len(raw), 16):
        chunk = raw[i : i + 16]
        hexs = " ".join(f"{b:02x}" for b in chunk)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        print(f"{offset + i:08x}  {hexs:<47}  {text}", file=buf)
    return buf.getvalue()


@contextlib.contextmanager
def _clean_lazy_import_context(*, bad_pmca_root: bool = False):
    """Temporarily unload cam, jiritsu_lib, and pmca* to verify clean lazy import behavior."""
    saved_modules: dict[str, types.ModuleType] = {}
    for key in list(sys.modules):
        if (
            key in ("cam", "camdata", "jiritsu_lib")
            or key == "pmca"
            or key.startswith("pmca.")
        ):
            saved_modules[key] = sys.modules.pop(key)
    saved_pmca_env = os.environ.get("PMCA_ROOT")
    saved_path = list(sys.path)
    try:
        if bad_pmca_root:
            os.environ["PMCA_ROOT"] = "/nonexistent/pmca_root_offline_check"
            sys.path[:] = [
                p for p in sys.path if not p.rstrip("/").endswith("pmca")
            ]
        _install_usb_hard_block()
        yield
    finally:
        for key in list(sys.modules):
            if (
                key in ("cam", "camdata", "jiritsu_lib")
                or key == "pmca"
                or key.startswith("pmca.")
            ):
                sys.modules.pop(key, None)
        sys.modules.update(saved_modules)
        sys.path[:] = saved_path
        if saved_pmca_env is None:
            os.environ.pop("PMCA_ROOT", None)
        else:
            os.environ["PMCA_ROOT"] = saved_pmca_env


class TestRealUsbHardBlockAndEncoding(unittest.TestCase):
    def test_all_usb_modules_stubbed_and_raise_real_usb_blocked(self) -> None:
        _install_usb_hard_block()
        for mod_name in USB_STUB_MODULES:
            self.assertIn(mod_name, sys.modules, f"{mod_name} missing from sys.modules")

        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.core"].find(find_all=True)  # type: ignore[attr-defined]
        for be_name in (
            "usb.backend.libusb1",
            "usb.backend.libusb0",
            "usb.backend.openusb",
        ):
            with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
                sys.modules[be_name].get_backend()  # type: ignore[attr-defined]
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["libusb_package"].find_library()  # type: ignore[attr-defined]

        jl = _load_jiritsu_lib()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            jl.find(jl.SVC_PID)
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            jl.scan_sony()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            jl.connect_hardened(attempts=1, timeout=1, verbose=False)

    def test_jiritsu_lib_preserves_utf8_bom(self) -> None:
        raw = (VENDOR_DIR / "jiritsu_lib.py").read_bytes()
        self.assertTrue(
            raw.startswith(b"\xef\xbb\xbf#!/usr/bin/env python3"),
            "vendor/jiritsu_lib.py must preserve leading UTF-8 BOM \\xef\\xbb\\xbf",
        )


class TestLazyCamImportAndOfflineCli(unittest.TestCase):
    def test_initial_and_clean_import_cam_does_not_load_jiritsu_or_pmca(self) -> None:
        if not _PRELOADED_JIRITSU:
            self.assertTrue(_CAM_IMPORT_kept_JIRITSU_LAZY)

        with _clean_lazy_import_context(bad_pmca_root=True):
            import cam as fresh_cam  # type: ignore

            self.assertNotIn("jiritsu_lib", sys.modules)
            self.assertNotIn("pmca.usb.sony", sys.modules)
            self.assertFalse(any(k.startswith("pmca") for k in sys.modules))
            self.assertTrue(callable(fresh_cam.connect))

    def test_offline_cli_commands_never_import_jiritsu_lib(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            snap_root = Path(tmpdir) / "snapshots"
            snap_a = snap_root / "20260101_000000"
            snap_b = snap_root / "20260101_000100"
            snap_a.mkdir(parents=True)
            snap_b.mkdir(parents=True)
            (snap_a / "uname.txt").write_text("Linux cam 3.10.0 #1\n", encoding="utf-8")
            (snap_b / "uname.txt").write_text("Linux cam 3.10.0 #2\n", encoding="utf-8")
            (snap_a / "same.txt").write_text("unchanged\n", encoding="utf-8")
            (snap_b / "same.txt").write_text("unchanged\n", encoding="utf-8")

            with _clean_lazy_import_context(bad_pmca_root=True):
                import cam as fresh_cam  # type: ignore

                with mock.patch.object(fresh_cam, "EVIDENCE_DIR", tmpdir):
                    for argv, expected_substr in (
                        (["cam.py"], "cam.py"),
                        (["cam.py", "--help"], "cam.py"),
                        (["cam.py", "-h"], "cam.py"),
                        (["cam.py", "help"], "cam.py"),
                        (["cam.py", "parts"], "nflasha7"),
                        (["cam.py", "pf"], "0xff01"),
                        (["cam.py", "snapdiff"], "uname.txt"),
                    ):
                        out = io.StringIO()
                        with (
                            warnings.catch_warnings(),
                            mock.patch.object(sys, "argv", argv),
                            contextlib.redirect_stdout(out),
                        ):
                            warnings.simplefilter("ignore", ResourceWarning)
                            rc = fresh_cam.main()
                        self.assertEqual(rc, 0, f"argv={argv} returned {rc}")
                        self.assertIn(expected_substr, out.getvalue())
                        self.assertNotIn(
                            "jiritsu_lib",
                            sys.modules,
                            f"Offline command {argv} eagerly loaded jiritsu_lib",
                        )
                        self.assertNotIn("pmca.usb.sony", sys.modules)

    def test_subprocess_offline_cli_with_usb_blocked_and_no_bytecode(self) -> None:
        script = (
            "import sys, types\n"
            f"for m in {USB_STUB_MODULES!r}:\n"
            "    mod = types.ModuleType(m)\n"
            "    if m == 'usb.core':\n"
            "        def _b(*a, **k): raise RuntimeError('REAL USB BLOCKED')\n"
            "        mod.find = _b\n"
            "    sys.modules[m] = mod\n"
            f"sys.path.insert(0, {str(VENDOR_DIR)!r})\n"
            "import cam\n"
            "assert 'jiritsu_lib' not in sys.modules\n"
            "assert not any(k.startswith('pmca') for k in sys.modules)\n"
            "sys.argv = ['cam.py', 'pf']\n"
            "rc = cam.main()\n"
            "assert rc == 0\n"
            "assert 'jiritsu_lib' not in sys.modules\n"
            "print('SUBPROC_LAZY_OK')\n"
        )
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PMCA_ROOT"] = "/nonexistent/offline_pmca"
        proc = subprocess.run(
            [sys.executable, "-B", "-c", script],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("SUBPROC_LAZY_OK", proc.stdout)

    def test_connect_wrapper_and_C_lazily_load_and_forward(self) -> None:
        with _clean_lazy_import_context(bad_pmca_root=False):
            import cam as fresh_cam  # type: ignore

            self.assertNotIn("jiritsu_lib", sys.modules)
            fake_jl = types.ModuleType("jiritsu_lib")
            calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []
            sentinel_conn = types.SimpleNamespace(stop=lambda: None)

            def _fake_connect(*args: object, **kwargs: object) -> object:
                calls.append(("connect", args, kwargs))
                return sentinel_conn

            def _fake_connect_hardened(*args: object, **kwargs: object) -> object:
                calls.append(("connect_hardened", args, kwargs))
                return sentinel_conn

            fake_jl.connect = _fake_connect  # type: ignore[attr-defined]
            fake_jl.connect_hardened = _fake_connect_hardened  # type: ignore[attr-defined]
            fake_jl.LAST_ERROR = ""  # type: ignore[attr-defined]

            with mock.patch.dict(sys.modules, {"jiritsu_lib": fake_jl}):
                res = fresh_cam.connect(25, verbose=False)
                self.assertIs(res, sentinel_conn)
                self.assertEqual(calls[-1], ("connect", (25,), {"verbose": False}))

                fresh_cam._conn = None
                with mock.patch("atexit.register"):
                    c_res = fresh_cam.C()
                self.assertIs(c_res, sentinel_conn)
                self.assertEqual(calls[-1][0], "connect_hardened")
                fresh_cam._conn = None

        # Also verify real jiritsu_lib loading when cam.connect is invoked.
        with _clean_lazy_import_context(bad_pmca_root=False):
            import cam as fresh_cam2  # type: ignore

            self.assertNotIn("jiritsu_lib", sys.modules)
            jl = _load_jiritsu_lib()
            self.assertIn("jiritsu_lib", sys.modules)
            with mock.patch.object(jl, "connect", return_value="OK_CONN") as m_conn:
                self.assertEqual(fresh_cam2.connect(timeout=11, verbose=False), "OK_CONN")
                m_conn.assert_called_once_with(timeout=11, verbose=False)


class TestCmdHexBlockVectorizedDifferential(unittest.TestCase):
    def _run_cmd_hex(
        self,
        payload: bytes | bytearray | memoryview,
        offset: int | str = 0,
        length: int | str = 256,
        *,
        ls_size: int | None = None,
    ) -> tuple[str, int]:
        raw_len = len(payload)
        size_val = raw_len if ls_size is None else ls_size
        ls_out = f"-rw-r--r-- 1 0 0 {size_val} /remote.bin\n"
        out = io.StringIO()
        write_calls = 0
        orig_write = out.write

        def _counting_write(s: str) -> int:
            nonlocal write_calls
            write_calls += 1
            return orig_write(s)

        out.write = _counting_write  # type: ignore[method-assign]

        def _fake_sh(script: str, timeout: float = 25.0) -> tuple[int, str]:
            if "_hex.bin" in script:
                return 1, ""
            return 0, ls_out

        with (
            mock.patch.object(cam, "sh", side_effect=_fake_sh),
            mock.patch.object(cam, "_sh", return_value=""),
            mock.patch.object(cam, "read", return_value=(1, payload)),
            contextlib.redirect_stdout(out),
        ):
            cam.cmd_hex("/remote.bin", offset, length)
        return out.getvalue(), write_calls

    def test_empty_payloads_emit_zero_bytes_and_zero_writes(self) -> None:
        for blob, off, length in (
            (b"", 0, 256),
            (b"abcdef", 0, 0),
            (b"abcdef", 64, 32),
            (bytearray(), 0, 16),
            (memoryview(b""), 0, 16),
        ):
            actual, writes = self._run_cmd_hex(blob, off, length)
            self.assertEqual(actual, "")
            self.assertEqual(writes, 0)

    def test_partial_tails_1_to_33_and_unaligned_offsets(self) -> None:
        all_256 = bytes(range(256))
        for size in list(range(1, 34)) + [47, 48, 49, 255, 256, 257]:
            blob = (all_256 * ((size // 256) + 2))[:size]
            for off in (0, 1, 7, 0x13, 0x105):
                expected = _baseline_hex_format(blob, off)
                actual, _ = self._run_cmd_hex(b"\x00" * off + blob, off, size)
                self.assertEqual(actual, expected)

        # High 32-bit and >32-bit offsets via sector-windowed staging (no 4 GB allocation)
        for huge_off in (0xDEADBEEF, 0x100000004):
            lead = huge_off % 512
            blob_huge = all_256[:29]
            staged = b"\x00" * lead + blob_huge
            out_huge = io.StringIO()

            def _huge_sh(script: str, timeout: float = 25.0) -> tuple[int, str]:
                if "_hex.bin" in script:
                    return 0, "__HEX_OK__\n"
                return 0, f"-rw-r--r-- 1 0 0 {32 * 1024 * 1024} /dev/nflasha11\n"

            with (
                mock.patch.object(cam, "sh", side_effect=_huge_sh),
                mock.patch.object(cam, "_sh", return_value=""),
                mock.patch.object(cam, "read", return_value=(1, staged)),
                contextlib.redirect_stdout(out_huge),
            ):
                cam.cmd_hex("/dev/nflasha11", huge_off, len(blob_huge))
            self.assertEqual(
                out_huge.getvalue(),
                _baseline_hex_format(blob_huge, huge_off),
            )

        # Direct string hex arguments ("0x13", "0x25")
        sample = bytes(range(0x13 + 0x25))
        expected_hex_arg = _baseline_hex_format(sample[0x13 : 0x13 + 0x25], 0x13)
        actual_hex_arg, _ = self._run_cmd_hex(sample, "0x13", "0x25")
        self.assertEqual(actual_hex_arg, expected_hex_arg)

    def test_all_256_byte_values_and_ascii_boundaries(self) -> None:
        # Exhaustive 0x00..0xFF byte values including 0x1f, 0x20, 0x7e, 0x7f, 0x80, 0xff
        seq = bytes(range(256)) + bytes(reversed(range(256))) + b"\x00\x1f\x20\x7e\x7f\x80\xff"
        expected = _baseline_hex_format(seq, 0x40)
        pad_prefix = b"\xaa" * 0x40
        for container in (
            pad_prefix + seq,
            bytearray(pad_prefix + seq),
        ):
            actual, _ = self._run_cmd_hex(container, 0x40, len(seq))
            self.assertEqual(actual, expected)

        # Explicitly check ASCII boundary row for [0x00, 0x1f, 0x20, 0x7e, 0x7f, 0x80, 0xff]
        tail_line = actual.splitlines()[-1]
        self.assertTrue(tail_line.endswith("  .. ~..."), f"Unexpected tail line: {tail_line!r}")

    def test_16kb_block_boundaries_and_batched_stdout_writes(self) -> None:
        rng = random.Random(20261226)
        base_66k = rng.randbytes(66000)
        for length in (16383, 16384, 16385, 32767, 32768, 32769, 65536, 65551):
            slice_bytes = base_66k[:length]
            expected = _baseline_hex_format(slice_bytes, 0x105)
            padded = b"\x00" * 0x105 + slice_bytes
            actual, writes = self._run_cmd_hex(padded, 0x105, length)
            self.assertEqual(actual, expected, f"Mismatch at length={length}")
            expected_batches = (length + 16383) // 16384
            self.assertEqual(writes, expected_batches)

    def test_large_file_dd_staging_and_pr9_staging_compatibility(self) -> None:
        # 1) Stock > 8 MB dd staging path (/log/camtool/hex.bin) when present, OR PR #9
        #    /tmp/jiritsu/_hex.bin busybox dd staging path when stacked with PR #9.
        offset = 520  # skip=1, rem/lead=8
        length = 37
        sector_data = b"HEADER8!" + bytes(range(37)) + b"PADDING"

        def _staging_sh(script: str, timeout: float = 25.0) -> tuple[int, str]:
            if "_hex.bin" in script:
                return 0, "__HEX_OK__\n"
            return 0, f"-rw-r--r-- 1 0 0 {16 * 1024 * 1024} /dev/nflasha4\n"

        def _staging_read(path: str) -> tuple[int, bytes]:
            if path.endswith("hex.bin"):
                return 1, sector_data
            return 1, b"\x00" * offset + bytes(range(37))

        out = io.StringIO()
        with (
            mock.patch.object(cam, "sh", side_effect=_staging_sh),
            mock.patch.object(cam, "_sh", return_value=""),
            mock.patch.object(cam, "read", side_effect=_staging_read),
            contextlib.redirect_stdout(out),
        ):
            cam.cmd_hex("/dev/nflasha4", offset, length)

        self.assertEqual(
            out.getvalue(),
            _baseline_hex_format(bytes(range(37)), offset),
        )


class TestConnectHardenedFailFastAndRetries(unittest.TestCase):
    def setUp(self) -> None:
        self.jl = _load_jiritsu_lib()
        self.jl.LAST_ERROR = ""

    def test_fail_fast_when_j_is_none_and_non_senser_mtp_pid_present(self) -> None:
        jl = self.jl
        with (
            mock.patch.object(jl, "present", return_value=[jl.MSC_PID]),
            mock.patch.object(jl, "probe_usb_state", return_value="ok"),
            mock.patch.object(jl, "connect", return_value=None) as m_conn,
            mock.patch.object(jl, "scan_sony", return_value=[0x0D96]),
            mock.patch.object(jl, "reset_devices") as m_reset,
        ):
            res = jl.connect_hardened(attempts=4, timeout=60, verbose=False)
        self.assertIsNone(res)
        self.assertEqual(m_conn.call_count, 1)
        m_reset.assert_not_called()
        self.assertIn("0x0D96", jl.LAST_ERROR)
        self.assertIn("MTP/PTP", jl.LAST_ERROR)

    def test_fail_fast_when_j_is_none_and_hid_0994_fallback_after_msc(self) -> None:
        jl = self.jl
        with (
            mock.patch.object(jl, "present", return_value=[jl.MSC_PID]),
            mock.patch.object(jl, "probe_usb_state", return_value="ok"),
            mock.patch.object(jl, "connect", return_value=None) as m_conn,
            mock.patch.object(jl, "scan_sony", return_value=[0x0994]),
            mock.patch.object(jl, "reset_devices") as m_reset,
        ):
            res = jl.connect_hardened(attempts=4, timeout=60, verbose=False)
        self.assertIsNone(res)
        self.assertEqual(m_conn.call_count, 1)
        m_reset.assert_not_called()
        self.assertIn("0x0994", jl.LAST_ERROR)
        self.assertIn("054C:0336", jl.LAST_ERROR)
        self.assertIn("Zadig", jl.LAST_ERROR)

    def test_fail_fast_when_j_is_none_and_svc_pid_has_no_driver(self) -> None:
        jl = self.jl

        def _probe(pid: int | None = None) -> str:
            return "no_driver" if pid == jl.SVC_PID else "ok"

        with (
            mock.patch.object(jl, "present", return_value=[jl.MSC_PID]),
            mock.patch.object(jl, "probe_usb_state", side_effect=_probe),
            mock.patch.object(jl, "connect", return_value=None) as m_conn,
            mock.patch.object(jl, "scan_sony", return_value=[jl.SVC_PID]),
            mock.patch.object(jl, "reset_devices") as m_reset,
        ):
            res = jl.connect_hardened(attempts=4, timeout=60, verbose=False)
        self.assertIsNone(res)
        self.assertEqual(m_conn.call_count, 1)
        m_reset.assert_not_called()
        self.assertIn("054C:0336", jl.LAST_ERROR)
        self.assertIn("Zadig", jl.LAST_ERROR)

    def test_fail_fast_on_not_implemented_error_during_connect(self) -> None:
        jl = self.jl
        with (
            mock.patch.object(jl, "present", return_value=[jl.MSC_PID]),
            mock.patch.object(jl, "probe_usb_state", return_value="ok"),
            mock.patch.object(
                jl,
                "connect",
                side_effect=NotImplementedError(
                    "Operation not supported or unimplemented on this platform"
                ),
            ) as m_conn,
            mock.patch.object(jl, "reset_devices") as m_reset,
        ):
            res = jl.connect_hardened(attempts=4, timeout=60, verbose=False)
        self.assertIsNone(res)
        self.assertEqual(m_conn.call_count, 1)
        m_reset.assert_not_called()
        self.assertIn("054C:0336", jl.LAST_ERROR)
        self.assertIn("Zadig", jl.LAST_ERROR)

    def test_fail_fast_on_usb_error_errno_13_and_minus12_without_real_usb_core(self) -> None:
        jl = self.jl

        class StandaloneUSBError(Exception):
            pass

        class USBError(Exception):
            def __init__(
                self,
                msg: str,
                errno: int | None = None,
                backend_error_code: int | None = None,
            ) -> None:
                super().__init__(msg)
                self.errno = errno
                self.backend_error_code = backend_error_code

        for exc in (
            USBError("Access denied (insufficient permissions)", errno=13),
            USBError("Operation not supported on WinUSB/USBSTOR", errno=-12),
            USBError("LIBUSB_ERROR_NOT_SUPPORTED", errno=None, backend_error_code=-12),
            jl.usb.core.USBError("Access denied", error_code=-3, errno=13),
            jl.usb.core.USBError("Not supported", error_code=-12, errno=-12),
        ):
            jl.LAST_ERROR = ""
            with (
                mock.patch.object(jl, "present", return_value=[jl.MSC_PID]),
                mock.patch.object(jl, "probe_usb_state", return_value="ok"),
                mock.patch.object(jl, "connect", side_effect=exc) as m_conn,
                mock.patch.object(jl, "reset_devices") as m_reset,
            ):
                res = jl.connect_hardened(attempts=4, timeout=60, verbose=False)
            self.assertIsNone(res)
            self.assertEqual(m_conn.call_count, 1)
            m_reset.assert_not_called()
            self.assertIn("054C:0336", jl.LAST_ERROR)
            self.assertIn("Zadig", jl.LAST_ERROR)

        # Standalone non-USBError exception without errno in (13, -12) must NOT fail-fast.
        with (
            mock.patch.object(jl, "present", return_value=[jl.SVC_PID]),
            mock.patch.object(jl, "probe_usb_state", return_value="ok"),
            mock.patch.object(
                jl, "connect", side_effect=StandaloneUSBError("transient reset")
            ) as m_conn2,
            mock.patch.object(jl, "reset_devices") as m_reset2,
        ):
            res2 = jl.connect_hardened(attempts=2, timeout=10, verbose=False)
        self.assertIsNone(res2)
        self.assertEqual(m_conn2.call_count, 2)
        self.assertEqual(m_reset2.call_count, 1)

    def test_preserves_retries_on_transient_usb_stall_timeout_health_and_slow_enum(self) -> None:
        jl = self.jl

        class USBError(OSError):
            def __init__(self, msg: str, errno: int | None = None) -> None:
                super().__init__(errno, msg)
                self.errno = errno

        healthy_j = types.SimpleNamespace(stop=mock.MagicMock())
        unhealthy_j = types.SimpleNamespace(stop=mock.MagicMock())

        # 1) Transient EPIPE (errno=32) followed by timeout (errno=110), then success
        seq_exc = [
            USBError("Pipe error", errno=32),
            USBError("Operation timed out", errno=110),
            healthy_j,
        ]
        timeouts_seen: list[int] = []

        def _flaky_connect(timeout: int = 60, verbose: bool = True) -> object:
            timeouts_seen.append(timeout)
            item = seq_exc.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item

        with (
            mock.patch.object(jl, "present", return_value=[jl.SVC_PID]),
            mock.patch.object(jl, "probe_usb_state", return_value="ok"),
            mock.patch.object(jl, "connect", side_effect=_flaky_connect),
            mock.patch.object(jl, "health", return_value=True),
            mock.patch.object(jl, "reset_devices") as m_reset,
        ):
            res = jl.connect_hardened(attempts=4, timeout=60, verbose=False, verify=True)
        self.assertIs(res, healthy_j)
        self.assertEqual(jl.LAST_ERROR, "")
        self.assertEqual(m_reset.call_count, 2)
        self.assertEqual(timeouts_seen, [60, 120, 180])

        # 2) Transient health(j) == False on attempt 1, then healthy on attempt 2
        with (
            mock.patch.object(jl, "present", return_value=[jl.SVC_PID]),
            mock.patch.object(jl, "probe_usb_state", return_value="ok"),
            mock.patch.object(jl, "connect", side_effect=[unhealthy_j, healthy_j]) as m_c2,
            mock.patch.object(jl, "health", side_effect=[False, True]),
            mock.patch.object(jl, "reset_devices") as m_reset2,
        ):
            res2 = jl.connect_hardened(attempts=3, timeout=60, verbose=False, verify=True)
        self.assertIs(res2, healthy_j)
        unhealthy_j.stop.assert_called_once()
        self.assertEqual(m_c2.call_count, 2)
        self.assertEqual(m_reset2.call_count, 1)
        self.assertEqual(jl.LAST_ERROR, "")

        # 3) Transient j is None when others==[] and SVC_PID is 'absent', then recovery
        def _probe_absent_for_svc(pid: int | None = None) -> str:
            return "absent" if pid == jl.SVC_PID else "ok"

        with (
            mock.patch.object(jl, "present", return_value=[jl.MSC_PID]),
            mock.patch.object(jl, "probe_usb_state", side_effect=_probe_absent_for_svc),
            mock.patch.object(jl, "connect", side_effect=[None, healthy_j]) as m_c3,
            mock.patch.object(jl, "scan_sony", return_value=[jl.MSC_PID]),
            mock.patch.object(jl, "health", return_value=True),
            mock.patch.object(jl, "reset_devices") as m_reset3,
        ):
            res3 = jl.connect_hardened(attempts=3, timeout=60, verbose=False, verify=True)
        self.assertIs(res3, healthy_j)
        self.assertEqual(m_c3.call_count, 2)
        self.assertEqual(m_reset3.call_count, 1)
        self.assertEqual(jl.LAST_ERROR, "")


class TestInterleavedBenchmarks(unittest.TestCase):
    """Interleaved MEASURED + deterministic SIMULATED latency benchmarks."""

    def test_interleaved_measured_and_simulated_benchmarks(self) -> None:
        # 1) MEASURED: in-process fresh import cam (eager jiritsu_lib+pmca vs lazy wrapper)
        eager_import_ms: list[float] = []
        lazy_import_ms: list[float] = []
        for trial in range(7):
            order = ("eager", "lazy") if trial % 2 == 0 else ("lazy", "eager")
            for kind in order:
                with _clean_lazy_import_context(bad_pmca_root=False):
                    t0 = time.perf_counter()
                    import cam as _c  # type: ignore

                    if kind == "eager":
                        import jiritsu_lib as _j  # type: ignore  # noqa: F401
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    self.assertTrue(callable(_c.connect))
                    if kind == "lazy":
                        self.assertNotIn("jiritsu_lib", sys.modules)
                        lazy_import_ms.append(dt_ms)
                    else:
                        self.assertIn("jiritsu_lib", sys.modules)
                        eager_import_ms.append(dt_ms)

        med_eager_imp = statistics.median(eager_import_ms)
        med_lazy_imp = statistics.median(lazy_import_ms)
        self.assertLess(med_lazy_imp, med_eager_imp)

        # 2) MEASURED: cmd_hex formatting throughput on 256 KB (16,384 lines)
        rng = random.Random(1010)
        blob_256k = rng.randbytes(256 * 1024)
        base_hex_ms: list[float] = []
        fast_hex_ms: list[float] = []

        for trial in range(7):
            order = ("base", "fast") if trial % 2 == 0 else ("fast", "base")
            for kind in order:
                if kind == "base":
                    t0 = time.perf_counter()
                    out_b = _baseline_hex_format(blob_256k, 0)
                    base_hex_ms.append((time.perf_counter() - t0) * 1000.0)
                else:
                    buf_f = io.StringIO()
                    with (
                        mock.patch.object(
                            cam,
                            "sh",
                            return_value=(0, f"-rw-r--r-- 1 0 0 {len(blob_256k)} /f\n"),
                        ),
                        mock.patch.object(cam, "read", return_value=(1, blob_256k)),
                        contextlib.redirect_stdout(buf_f),
                    ):
                        t0 = time.perf_counter()
                        cam.cmd_hex("/f", 0, len(blob_256k))
                        fast_hex_ms.append((time.perf_counter() - t0) * 1000.0)
                    out_f = buf_f.getvalue()
            if trial == 0:
                self.assertEqual(out_f, out_b)

        med_base_hex = statistics.median(base_hex_ms)
        med_fast_hex = statistics.median(fast_hex_ms)
        self.assertLess(med_fast_hex * 3.0, med_base_hex)

        # 3) SIMULATED: explicit deterministic virtual-clock USB latency model
        #    Assumptions:
        #      - MSC 0x0D29 auth + 0x0336 re-enumeration: 1,200 ms
        #      - reset_devices(settle=2.5) bus reset + settle: 2,500 ms
        #      - probe_usb_state ctrl_transfer: 5 ms
        #      - Stock connect() wait_for(0x0336, timeout) timeout: timeout * 1,000 ms
        jl = _load_jiritsu_lib()

        def _simulate_driver_missing(*, baseline: bool, drop_back_to_msc: bool) -> float:
            virt_ms = 0.0
            attempt_no = 0

            def _present() -> list[int]:
                if attempt_no == 0 or drop_back_to_msc:
                    return [jl.MSC_PID]
                return [jl.SVC_PID]

            def _probe(pid: int | None = None) -> str:
                nonlocal virt_ms
                virt_ms += 5.0
                if pid == jl.SVC_PID:
                    return "no_driver"
                return "ok"

            def _connect(timeout: int = 60, verbose: bool = True) -> None:
                nonlocal virt_ms, attempt_no
                attempt_no += 1
                virt_ms += 1200.0
                raise NotImplementedError("LIBUSB_ERROR_NOT_SUPPORTED")

            def _reset(settle: float = 2.5, verbose: bool = False) -> list[int]:
                nonlocal virt_ms
                virt_ms += settle * 1000.0
                return [jl.SVC_PID]

            if baseline:
                # Stock b3fcd71 loop: catches Exception generically, calls reset_devices()
                for i in range(1, 5):
                    pids = _present()
                    tpid = jl.SVC_PID if jl.SVC_PID in pids else jl.MSC_PID
                    if _probe(tpid) == "no_driver":
                        break
                    try:
                        _connect()
                    except Exception:
                        pass
                    if i < 4:
                        _reset()
                return virt_ms

            with (
                mock.patch.object(jl, "present", side_effect=_present),
                mock.patch.object(jl, "probe_usb_state", side_effect=_probe),
                mock.patch.object(jl, "connect", side_effect=_connect),
                mock.patch.object(jl, "reset_devices", side_effect=_reset),
            ):
                res = jl.connect_hardened(attempts=4, timeout=60, verbose=False)
            self.assertIsNone(res)
            return virt_ms

        sim_norm_before = _simulate_driver_missing(baseline=True, drop_back_to_msc=False)
        sim_norm_after = _simulate_driver_missing(baseline=False, drop_back_to_msc=False)
        self.assertAlmostEqual(sim_norm_before, 3710.0, places=1)
        self.assertAlmostEqual(sim_norm_after, 1205.0, places=1)
        self.assertGreater(sim_norm_before / sim_norm_after, 3.0)

        # Bad-condition stress case: unclaimed 0x0336 drops back to 0x0D29 across all 4 attempts
        sim_stress_before = _simulate_driver_missing(baseline=True, drop_back_to_msc=True)
        sim_stress_after = _simulate_driver_missing(baseline=False, drop_back_to_msc=True)
        self.assertAlmostEqual(sim_stress_before, 12320.0, places=1)
        self.assertAlmostEqual(sim_stress_after, 1205.0, places=1)
        self.assertGreater(sim_stress_before / sim_stress_after, 10.0)

        # 4) Honest ~1.0x cases:
        #    (a) Default 256 B cmd_hex over simulated 300 ms camera sh() + read() RTT
        small_256b = blob_256k[:256]
        t0 = time.perf_counter()
        _baseline_hex_format(small_256b, 0)
        small_base_total_ms = 300.0 + (time.perf_counter() - t0) * 1000.0

        buf_s = io.StringIO()
        with (
            mock.patch.object(cam, "sh", return_value=(0, "-rw-r--r-- 1 0 0 256 /s\n")),
            mock.patch.object(cam, "read", return_value=(1, small_256b)),
            contextlib.redirect_stdout(buf_s),
        ):
            t0 = time.perf_counter()
            cam.cmd_hex("/s", 0, 256)
            small_fast_total_ms = 300.0 + (time.perf_counter() - t0) * 1000.0

        ratio_honest_hex = small_base_total_ms / small_fast_total_ms
        self.assertAlmostEqual(ratio_honest_hex, 1.0, delta=0.05)

        #    (b) Healthy already-enumerated 0x0336 first-attempt connect_hardened (~1.00x)
        ok_j = types.SimpleNamespace(stop=lambda: None)
        with (
            mock.patch.object(jl, "present", return_value=[jl.SVC_PID]),
            mock.patch.object(jl, "probe_usb_state", return_value="ok") as m_pr,
            mock.patch.object(jl, "connect", return_value=ok_j),
            mock.patch.object(jl, "health", return_value=True),
            mock.patch.object(jl, "scan_sony") as m_scan,
        ):
            got = jl.connect_hardened(attempts=4, timeout=60, verbose=False)
        self.assertIs(got, ok_j)
        self.assertEqual(m_pr.call_count, 1)
        m_scan.assert_not_called()

        if os.environ.get("BENCH_VERBOSE") == "1":
            print(
                f"\n[BENCH] import cam: eager={med_eager_imp:.2f}ms "
                f"lazy={med_lazy_imp:.3f}ms ({med_eager_imp / med_lazy_imp:.1f}x)"
                f"\n[BENCH] cmd_hex 256KB: stock={med_base_hex:.2f}ms "
                f"fast={med_fast_hex:.2f}ms ({med_base_hex / med_fast_hex:.1f}x)"
                f"\n[BENCH] sim driver fail-fast: {sim_norm_before:.1f}ms -> {sim_norm_after:.1f}ms "
                f"(stress: {sim_stress_before:.1f}ms -> {sim_stress_after:.1f}ms)"
                f"\n[BENCH] honest 256B cmd_hex over 300ms USB: "
                f"{small_base_total_ms:.2f}ms -> {small_fast_total_ms:.2f}ms ({ratio_honest_hex:.2f}x)"
            )


if __name__ == "__main__":
    unittest.main()
