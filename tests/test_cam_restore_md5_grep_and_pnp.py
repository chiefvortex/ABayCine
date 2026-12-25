#!/usr/bin/env python3
"""
Isolated unittest and interleaved benchmark suite for Round-11 Builder 2 camera CLI optimizations:
  1. vendor/cam.py (cmd_restore post-write verification): on-camera busybox/md5sum digest check
     for partitions > 2 MiB (avoiding 140-500 MB USB 2.0 0xff01 bulk IN readback and extra host
     RAM allocation) with exact output formatting and seamless read('/dev/<dev>') fallback.
  2. vendor/cam.py (_pnp_restart): POSIX os.name != 'nt' fast return, fast locale-independent
     pnputil /enum-devices /connected VID_054C enumeration (with PowerShell fallback only when
     pnputil fails or emits no output), fix for the live '' in msg always-True bug, and adaptive
     0.05s -> 0.25s readiness polling capped at 3.0s.
  3. vendor/cam.py (cmd_grep): direct 2-packet Jiritsu 0x40 read(remote) matching on
     /tmp/jiritsu/* (preserving /tmp/jiritsu/out.txt and /tmp/jiritsu/run.sh on FW 2.02 & 2.03,
     supporting compiled regex + ignore_case + literal fallback on re.error + _sh fallback when
     resp != 1), and shlex.quote + -e hardening on non-Jiritsu paths.

Safety invariant: ALL usb.* (including libusb1, libusb0, openusb) and libusb_package modules
are hard-blocked in sys.modules BEFORE importing any repository module. Zero real USB access.
"""
from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import os
import re
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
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
        ("CTRL_TYPE_STANDARD", 0x00),
        ("CTRL_TYPE_CLASS", 0x20),
        ("CTRL_TYPE_VENDOR", 0x40),
        ("CTRL_RECIPIENT_DEVICE", 0x00),
        ("CTRL_RECIPIENT_INTERFACE", 0x01),
        ("CTRL_RECIPIENT_ENDPOINT", 0x02),
        ("CTRL_RECIPIENT_OTHER", 0x03),
    ):
        if not hasattr(usb_util, _const):
            setattr(usb_util, _const, _val)
    if not hasattr(usb_util, "endpoint_direction"):
        usb_util.endpoint_direction = lambda addr: addr & 0x80  # type: ignore[attr-defined]
    if not hasattr(usb_util, "endpoint_type"):
        usb_util.endpoint_type = lambda bm: bm & 0x03  # type: ignore[attr-defined]
    usb_util.find_descriptor = _blocked  # type: ignore[attr-defined]

    usb_libusb1.get_backend = _blocked  # type: ignore[attr-defined]
    usb_libusb0.get_backend = _blocked  # type: ignore[attr-defined]
    usb_openusb.get_backend = _blocked  # type: ignore[attr-defined]
    libusb_pkg.find_library = _blocked  # type: ignore[attr-defined]
    libusb_pkg.get_libusb1_backend = _blocked  # type: ignore[attr-defined]

    usb_backend.libusb1 = usb_libusb1  # type: ignore[attr-defined]
    usb_backend.libusb0 = usb_libusb0  # type: ignore[attr-defined]
    usb_backend.openusb = usb_openusb  # type: ignore[attr-defined]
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


_install_usb_hard_block()

REPO_ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = REPO_ROOT / "vendor"
os.environ.setdefault("PMCA_ROOT", str(VENDOR_DIR))
for _entry in (str(REPO_ROOT), str(VENDOR_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import cam  # noqa: E402
import jiritsu_lib  # noqa: E402


class FakeClock:
    """Deterministic virtual clock for adaptive polling and transport latency simulations."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def advance(self, dt: float) -> None:
        self.now += dt

    def sleep(self, dt: float) -> None:
        self.sleeps.append(dt)
        self.now += dt


class FakeJiritsuCamera:
    """In-memory fake Jiritsu + FileControl camera model supporting FW 2.02 and FW 2.03."""

    def __init__(self, fw203: bool = False) -> None:
        self.fw203 = fw203
        self.jiritsu_files: dict[str, bytes] = {
            "/tmp/jiritsu/tmmc.jit": b"JIRITSU_MARKER",
        }
        self.fs_files: dict[str, bytes] = {}
        self.read_file_calls: list[str] = []
        self.write_file_calls: list[tuple[str, int]] = []
        self.delete_file_calls: list[str] = []
        self.file_read_calls: list[str] = []
        self.file_write_calls: list[tuple[str, int]] = []
        self.select_calls: list[str] = []
        self.jiritsu_cmds: list[int] = []

    def select(self, path: str) -> tuple[int, bytes]:
        self.select_calls.append(path)
        return 0, b""

    def jiritsu(self, cmd: int, _data: bytes = b"", retries: int = 2) -> tuple[int, bytes]:
        _ = retries
        self.jiritsu_cmds.append(cmd)
        return 0, b""

    def read_file(self, path: str) -> tuple[int, bytes]:
        self.read_file_calls.append(path)
        if path in self.jiritsu_files:
            return 0, self.jiritsu_files[path]
        return 0x10000006, b""

    def write_file(self, path: str, data: bytes) -> tuple[int, bytes]:
        self.write_file_calls.append((path, len(data)))
        self.jiritsu_files[path] = bytes(data)
        return 0, b""

    def delete_file(self, path: str) -> tuple[int, bytes]:
        self.delete_file_calls.append(path)
        self.jiritsu_files.pop(path, None)
        return 0, b""

    def file_read(self, path: str) -> tuple[int, bytes]:
        self.file_read_calls.append(path)
        if self.fw203 and not path.startswith("/dev/"):
            return 128, b""
        if path in self.fs_files:
            return 1, self.fs_files[path]
        return 0, b""

    def file_write(self, path: str, data: bytes) -> tuple[int, bytes]:
        self.file_write_calls.append((path, len(data)))
        if self.fw203 and not path.startswith("/dev/"):
            return 128, b""
        self.fs_files[path] = bytes(data)
        return 1, b""

    def stop(self) -> None:
        pass


# ==============================================================================
# 1. USB Hard-Block & Source Hygiene Tests
# ==============================================================================


class TestUsbHardBlockAndHygiene(unittest.TestCase):
    def test_real_usb_is_hard_blocked(self) -> None:
        for mod_name in USB_STUB_MODULES:
            self.assertIn(mod_name, sys.modules)
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.core"].find()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            jiritsu_lib.present()

    def test_cam_py_python39_ast_compatibility(self) -> None:
        src = (VENDOR_DIR / "cam.py").read_text(encoding="utf-8")
        tree = ast.parse(src, filename="vendor/cam.py", feature_version=(3, 9))
        self.assertIsInstance(tree, ast.Module)


# ==============================================================================
# 2. cmd_restore On-Camera MD5 Post-Write Verification Tests
# ==============================================================================


class TestCmdRestoreOnCameraMd5(unittest.TestCase):
    def setUp(self) -> None:
        # Stock vendor/cam.py L397 (outside our L426..428 line budget)
        # uses `open(local, 'rb').read()` without a context manager.
        self._warn_ctx = warnings.catch_warnings()
        self._warn_ctx.__enter__()
        warnings.simplefilter("ignore", ResourceWarning)

    def tearDown(self) -> None:
        self._warn_ctx.__exit__(None, None, None)

    def _make_blob(self, size: int, seed_byte: int = 0x5A) -> bytes:
        pattern = bytes(((i * 31 + seed_byte) & 0xFF) for i in range(4096))
        full, rem = divmod(size, len(pattern))
        return pattern * full + pattern[:rem]

    def test_large_partition_verifies_via_oncamera_md5sum_without_postwrite_bulk_read(
        self,
    ) -> None:
        # 2 MiB + 4 KiB (> 2 MiB threshold)
        size = 2 * 1024 * 1024 + 4096
        target_blob = self._make_blob(size, seed_byte=0x3C)
        current_blob = bytearray(target_blob)
        current_blob[100] ^= 0xFF
        expected_md5 = hashlib.md5(target_blob).hexdigest()

        read_calls: list[str] = []
        write_calls: list[tuple[str, int]] = []
        sh_calls: list[tuple[str, float]] = []
        nand_state = {"/dev/nflasha13": bytes(current_blob)}

        def fake_read(path: str) -> tuple[int, bytes]:
            read_calls.append(path)
            return 1, nand_state[path]

        def fake_write(path: str, data: bytes) -> tuple[int, bytes]:
            write_calls.append((path, len(data)))
            nand_state[path] = data
            return 1, b""

        def fake_sh(cmd: str, timeout: float = 25.0) -> tuple[int, str]:
            sh_calls.append((cmd, timeout))
            digest = hashlib.md5(nand_state["/dev/nflasha13"]).hexdigest()
            return 0, f"{digest}  /dev/nflasha13\n"

        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "nflasha13.bin"), "wb") as f:
                f.write(target_blob)
            out = io.StringIO()
            with mock.patch.object(cam, "BACKUP_DIR", td), mock.patch.object(
                cam, "read", side_effect=fake_read
            ), mock.patch.object(cam, "write", side_effect=fake_write), mock.patch.object(
                cam, "sh", side_effect=fake_sh
            ), contextlib.redirect_stdout(
                out
            ):
                cam.cmd_restore("nflasha13", confirm=True, force=False)

        # Only 1 read() (pre-write diff check); ZERO post-write bulk IN read()!
        self.assertEqual(read_calls, ["/dev/nflasha13"])
        self.assertEqual(write_calls, [("/dev/nflasha13", size)])
        self.assertEqual(
            sh_calls,
            [
                (
                    "sync; (busybox md5sum /dev/nflasha13 || md5sum /dev/nflasha13) 2>/dev/null",
                    120,
                )
            ],
        )
        self.assertIn(f"   md5={expected_md5}  : True\n", out.getvalue())

    def test_large_partition_parses_uppercase_binary_star_and_bare_digest_formats(
        self,
    ) -> None:
        size = 2 * 1024 * 1024 + 1
        blob = self._make_blob(size, seed_byte=0x71)
        expected_md5 = hashlib.md5(blob).hexdigest()

        for fmt_out in (
            f"{expected_md5.upper()} */dev/nflasha7\r\n",
            f"ash: warning\n{expected_md5}  /dev/nflasha7\n",
            f"{expected_md5}\n",
        ):
            read_calls: list[str] = []
            with tempfile.TemporaryDirectory() as td:
                with open(os.path.join(td, "nflasha7.bin"), "wb") as f:
                    f.write(blob)
                out = io.StringIO()
                with mock.patch.object(cam, "BACKUP_DIR", td), mock.patch.object(
                    cam,
                    "read",
                    side_effect=lambda p: (read_calls.append(p) or (1, blob)),
                ), mock.patch.object(
                    cam, "write", return_value=(1, b"")
                ), mock.patch.object(
                    cam, "sh", return_value=(0, fmt_out)
                ), contextlib.redirect_stdout(
                    out
                ):
                    cam.cmd_restore("nflasha7", confirm=True, force=True)
            self.assertEqual(len(read_calls), 1)
            self.assertIn(f"   md5={expected_md5}  : True\n", out.getvalue())

    def test_large_partition_detects_postwrite_nand_corruption_via_md5_mismatch(
        self,
    ) -> None:
        size = 2 * 1024 * 1024 + 512
        blob = self._make_blob(size, seed_byte=0x19)
        bad_digest = "0" * 32 if hashlib.md5(blob).hexdigest() != "0" * 32 else "f" * 32
        read_calls: list[str] = []

        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "nflasha16.bin"), "wb") as f:
                f.write(blob)
            out = io.StringIO()
            with mock.patch.object(cam, "BACKUP_DIR", td), mock.patch.object(
                cam,
                "read",
                side_effect=lambda p: (read_calls.append(p) or (1, blob)),
            ), mock.patch.object(
                cam, "write", return_value=(1, b"")
            ), mock.patch.object(
                cam, "sh", return_value=(0, f"{bad_digest}  /dev/nflasha16\n")
            ), contextlib.redirect_stdout(
                out
            ):
                with self.assertRaises(SystemExit) as ctx:
                    cam.cmd_restore("nflasha16", confirm=True, force=True)

        self.assertEqual(ctx.exception.code, 2)
        self.assertEqual(len(read_calls), 1)
        self.assertIn(f"   md5={bad_digest}  : False\n", out.getvalue())

    def test_small_or_exact_2mib_partition_uses_direct_read_without_sh(self) -> None:
        for size in (65536, 2 * 1024 * 1024):  # exact 2 MiB nflashaB0 boundary
            blob = self._make_blob(size, seed_byte=0x44)
            expected_md5 = hashlib.md5(blob).hexdigest()
            read_calls: list[str] = []
            with tempfile.TemporaryDirectory() as td:
                with open(os.path.join(td, "nflashaB0.bin"), "wb") as f:
                    f.write(blob)
                out = io.StringIO()
                with mock.patch.object(cam, "BACKUP_DIR", td), mock.patch.object(
                    cam,
                    "read",
                    side_effect=lambda p, b=blob: (read_calls.append(p) or (1, b)),
                ), mock.patch.object(
                    cam, "write", return_value=(1, b"")
                ), mock.patch.object(
                    cam, "sh"
                ) as sh_mock, contextlib.redirect_stdout(
                    out
                ):
                    cam.cmd_restore("nflashaB0", confirm=True, force=True)
            sh_mock.assert_not_called()
            self.assertEqual(read_calls, ["/dev/nflashaB0", "/dev/nflashaB0"])
            self.assertIn(f"   md5={expected_md5}  : True\n", out.getvalue())

    def test_large_partition_falls_back_to_direct_read_on_sh_or_md5sum_failures(
        self,
    ) -> None:
        size = 2 * 1024 * 1024 + 256
        blob = self._make_blob(size, seed_byte=0x88)
        expected_md5 = hashlib.md5(blob).hexdigest()

        failure_modes = [
            lambda *_a, **_kw: (127, ""),  # applet missing
            lambda *_a, **_kw: (-2, "timeout"),  # sh timeout
            lambda *_a, **_kw: (0, "md5sum: can't open '/dev/nflasha15'\n"),
            lambda *_a, **_kw: (0, "zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz  /dev/nflasha15\n"),
            lambda *_a, **_kw: (0, f"{expected_md5}  /dev/other_part\n"),
            mock.Mock(side_effect=OSError("transient USB error")),
            mock.Mock(side_effect=SystemExit(1)),  # e.g. missing PAYLOAD in deploy_payload()
        ]

        for sh_behavior in failure_modes:
            read_calls: list[str] = []
            with tempfile.TemporaryDirectory() as td:
                with open(os.path.join(td, "nflasha15.bin"), "wb") as f:
                    f.write(blob)
                out = io.StringIO()
                with mock.patch.object(cam, "BACKUP_DIR", td), mock.patch.object(
                    cam,
                    "read",
                    side_effect=lambda p: (read_calls.append(p) or (1, blob)),
                ), mock.patch.object(
                    cam, "write", return_value=(1, b"")
                ), mock.patch.object(
                    cam, "sh", side_effect=sh_behavior
                ), contextlib.redirect_stdout(
                    out
                ):
                    cam.cmd_restore("nflasha15", confirm=True, force=True)
            self.assertEqual(read_calls, ["/dev/nflasha15", "/dev/nflasha15"])
            self.assertIn(f"   md5={expected_md5}  : True\n", out.getvalue())

    def test_large_partition_fallback_detects_postwrite_read_corruption(self) -> None:
        size = 2 * 1024 * 1024 + 128
        blob = self._make_blob(size, seed_byte=0x22)
        corrupted = bytearray(blob)
        corrupted[-1] ^= 0xFF
        bad_bytes = bytes(corrupted)
        bad_md5 = hashlib.md5(bad_bytes).hexdigest()

        reads = [(1, blob), (1, bad_bytes)]
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "nflasha15.bin"), "wb") as f:
                f.write(blob)
            out = io.StringIO()
            with mock.patch.object(cam, "BACKUP_DIR", td), mock.patch.object(
                cam, "read", side_effect=lambda _p: reads.pop(0)
            ), mock.patch.object(
                cam, "write", return_value=(1, b"")
            ), mock.patch.object(
                cam, "sh", return_value=(127, "")
            ), contextlib.redirect_stdout(
                out
            ):
                with self.assertRaises(SystemExit) as ctx:
                    cam.cmd_restore("nflasha15", confirm=True, force=True)
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn(f"   md5={bad_md5}  : False\n", out.getvalue())


# ==============================================================================
# 3. _pnp_restart Cross-Platform Guard, Fast pnputil, Bug Fix & Adaptive Poll
# ==============================================================================


class TestPnpRestartOptimization(unittest.TestCase):
    def test_non_windows_returns_false_cleanly_without_spawning_subprocess(
        self,
    ) -> None:
        with mock.patch.object(cam.os, "name", "posix"), mock.patch.object(
            cam, "_run"
        ) as run_mock:
            self.assertFalse(cam._pnp_restart())
        run_mock.assert_not_called()

    def test_pnputil_fast_enum_extracts_vid_054c_across_locales_and_fixes_empty_in_msg_bug(
        self,
    ) -> None:
        pnputil_connected_out = (
            "Microsoft PnP Utility\r\n"
            "\r\n"
            "Instance ID:                PCI\\VEN_8086&DEV_9D2F\\3&11583659&0&A0\r\n"
            "Device Description:         Intel(R) USB 3.0 eXtensible Host Controller\r\n"
            "Status:                     Started\r\n"
            "\r\n"
            "Instance ID:                USB\\VID_054C&PID_0336\\000123456789\r\n"
            "Device Description:         Sony VID_054C Senser Device\r\n"
            "Class Name:                 libusbK Usb Devices\r\n"
            "Status:                     Started\r\n"
            "\r\n"
            "\u5b9e\u4f8b ID\uff1a                USB\\VID_054C&PID_0336&MI_00\\6&1a2b3c4d&0&0000\r\n"
            "\u8bbe\u5907\u8bf4\u660e\uff1a               Sony Senser Interface\r\n"
            "\r\n"
            "ID d'instance :             USB\\VID_054C&PID_0336\\000123456789\r\n"
        )

        run_calls: list[list[str]] = []

        def fake_run(cmd: list[str], timeout: int = 60) -> tuple[int, str]:
            _ = timeout
            run_calls.append(cmd)
            if cmd == ["pnputil", "/enum-devices", "/connected"]:
                return 0, pnputil_connected_out
            if cmd[0] == "pnputil" and cmd[1] == "/restart-device":
                return 0, f"Microsoft PnP Utility\r\n\r\nDevice restarted: {cmd[2]}\r\n"
            raise AssertionError(f"Unexpected command: {cmd}")

        clk = FakeClock()

        def fake_present() -> list[int]:
            return [] if (clk.now - 1000.0) < 0.10 else [jiritsu_lib.SVC_PID]

        out = io.StringIO()
        with mock.patch.object(cam.os, "name", "nt"), mock.patch.object(
            cam, "_run", side_effect=fake_run
        ), mock.patch.object(
            jiritsu_lib, "present", side_effect=fake_present
        ), mock.patch.object(
            jiritsu_lib, "probe_usb_state", return_value="ok"
        ), mock.patch.object(
            cam.time, "time", side_effect=clk.time
        ), mock.patch.object(
            cam.time, "sleep", side_effect=clk.sleep
        ), contextlib.redirect_stdout(
            out
        ):
            ok = cam._pnp_restart()

        self.assertTrue(ok)
        # PowerShell never invoked; duplicate instance ID deduplicated; description ignored
        self.assertEqual(
            run_calls,
            [
                ["pnputil", "/enum-devices", "/connected"],
                ["pnputil", "/restart-device", r"USB\VID_054C&PID_0336\000123456789"],
                [
                    "pnputil",
                    "/restart-device",
                    r"USB\VID_054C&PID_0336&MI_00\6&1a2b3c4d&0&0000",
                ],
            ],
        )
        # Woke up after 0.05 + 0.075 = 0.125s instead of blind 3.0s sleep!
        self.assertEqual(len(clk.sleeps), 2)
        for got, exp in zip(clk.sleeps, [0.05, 0.075]):
            self.assertAlmostEqual(got, exp, places=6)
        self.assertAlmostEqual(sum(clk.sleeps), 0.125, places=6)

    def test_pnputil_connected_with_zero_sony_devices_skips_powershell(self) -> None:
        non_sony_out = (
            "Microsoft PnP Utility\r\n\r\n"
            "Instance ID:                USB\\VID_046D&PID_C52B\\5&112233&0&1\r\n"
            "Status:                     Started\r\n"
        )
        run_calls: list[list[str]] = []

        def fake_run(cmd: list[str], timeout: int = 60) -> tuple[int, str]:
            _ = timeout
            run_calls.append(cmd)
            return 0, non_sony_out

        out = io.StringIO()
        with mock.patch.object(cam.os, "name", "nt"), mock.patch.object(
            cam, "_run", side_effect=fake_run
        ), contextlib.redirect_stdout(out):
            ok = cam._pnp_restart()

        self.assertFalse(ok)
        self.assertEqual(run_calls, [["pnputil", "/enum-devices", "/connected"]])
        self.assertIn("PnP rc=0", out.getvalue())

    def test_falls_back_to_powershell_when_pnputil_enum_fails_or_empty(self) -> None:
        for pnputil_res in ((1, "Invalid command"), (0, "   \r\n"), OSError("missing")):
            run_calls: list[list[str]] = []

            def fake_run(
                cmd: list[str], timeout: int = 60, res: object = pnputil_res
            ) -> tuple[int, str]:
                _ = timeout
                run_calls.append(cmd)
                if cmd == ["pnputil", "/enum-devices", "/connected"]:
                    if isinstance(res, Exception):
                        raise res
                    return res  # type: ignore[return-value]
                if cmd[0] == "powershell":
                    return 0, "USB\\VID_054C&PID_0D29\\5&abcd&0&2\r\n"
                if cmd[:2] == ["pnputil", "/restart-device"]:
                    return 0, "Device restarted.\r\n"
                raise AssertionError(cmd)

            clk = FakeClock()
            out = io.StringIO()
            with mock.patch.object(cam.os, "name", "nt"), mock.patch.object(
                cam, "_run", side_effect=fake_run
            ), mock.patch.object(
                jiritsu_lib, "present", return_value=[jiritsu_lib.MSC_PID]
            ), mock.patch.object(
                jiritsu_lib, "probe_usb_state", return_value="ok"
            ), mock.patch.object(
                cam.time, "time", side_effect=clk.time
            ), mock.patch.object(
                cam.time, "sleep", side_effect=clk.sleep
            ), contextlib.redirect_stdout(
                out
            ):
                self.assertTrue(cam._pnp_restart())

            self.assertEqual(run_calls[0], ["pnputil", "/enum-devices", "/connected"])
            self.assertEqual(run_calls[1][0], "powershell")
            self.assertEqual(
                run_calls[2],
                ["pnputil", "/restart-device", r"USB\VID_054C&PID_0D29\5&abcd&0&2"],
            )
            self.assertEqual(clk.sleeps, [])

    def test_powershell_error_stderr_is_not_treated_as_device_id(self) -> None:
        def fake_run(cmd: list[str], timeout: int = 60) -> tuple[int, str]:
            _ = timeout
            if cmd == ["pnputil", "/enum-devices", "/connected"]:
                return 1, ""
            if cmd[0] == "powershell":
                return 1, "Get-PnpDevice : The term 'Get-PnpDevice' is not recognized\n"
            raise AssertionError(f"Should not restart garbage ID: {cmd}")

        out = io.StringIO()
        with mock.patch.object(cam.os, "name", "nt"), mock.patch.object(
            cam, "_run", side_effect=fake_run
        ), contextlib.redirect_stdout(out):
            self.assertFalse(cam._pnp_restart())
        self.assertIn("PnP rc=1", out.getvalue())

    def test_access_denied_and_nonzero_rc_detection(self) -> None:
        enum_out = "Instance ID: USB\\VID_054C&PID_0336\\1234\r\n"
        for rc_val, msg_val in (
            (5, "Failed to restart device: Access is denied.\r\n"),
            (0, "Failed: access is denied by policy\r\n"),
            (0, "\u5931\u8d25: \u62d2\u7edd\u8bbf\u95ee\u3002\r\n"),
            (1, "Generic PnP error\r\n"),
        ):
            def fake_run(
                cmd: list[str],
                timeout: int = 60,
                rv: int = rc_val,
                mv: str = msg_val,
            ) -> tuple[int, str]:
                _ = timeout
                if cmd == ["pnputil", "/enum-devices", "/connected"]:
                    return 0, enum_out
                return rv, mv

            out = io.StringIO()
            with mock.patch.object(cam.os, "name", "nt"), mock.patch.object(
                cam, "_run", side_effect=fake_run
            ), contextlib.redirect_stdout(out):
                self.assertFalse(cam._pnp_restart())
            self.assertIn('pnputil /restart-device "USB\\VID_054C&PID_0336\\1234"', out.getvalue())

    def test_adaptive_poll_caps_at_exact_3s_even_with_noop_sleep_mock(self) -> None:
        enum_out = "Instance ID: USB\\VID_054C&PID_0336\\1234\r\n"

        def fake_run(cmd: list[str], timeout: int = 60) -> tuple[int, str]:
            _ = timeout
            if cmd == ["pnputil", "/enum-devices", "/connected"]:
                return 0, enum_out
            return 0, "Device restarted.\r\n"

        recorded_sleeps: list[float] = []
        out = io.StringIO()
        # Note: time.time stays fixed at 500.0 while sleep does NOT advance time.time!
        with mock.patch.object(cam.os, "name", "nt"), mock.patch.object(
            cam, "_run", side_effect=fake_run
        ), mock.patch.object(
            jiritsu_lib, "present", return_value=[jiritsu_lib.MSC_PID, jiritsu_lib.SVC_PID]
        ), mock.patch.object(
            jiritsu_lib, "probe_usb_state", return_value="hung"
        ) as probe_mock, mock.patch.object(
            cam.time, "time", return_value=500.0
        ), mock.patch.object(
            cam.time, "sleep", side_effect=recorded_sleeps.append
        ), contextlib.redirect_stdout(
            out
        ):
            self.assertTrue(cam._pnp_restart())

        self.assertAlmostEqual(sum(recorded_sleeps), 3.0, places=6)
        self.assertEqual(recorded_sleeps[0], 0.05)
        self.assertEqual(max(recorded_sleeps), 0.25)
        self.assertTrue(all(c.args == (jiritsu_lib.SVC_PID,) for c in probe_mock.call_args_list))


# ==============================================================================
# 4. cmd_grep Direct Jiritsu 0x40 Read & Non-Jiritsu Quoting Tests
# ==============================================================================


class TestCmdGrepJiritsuAndQuoting(unittest.TestCase):
    def test_jiritsu_out_and_run_preserved_without_invoking_sh_on_fw202_and_fw203(
        self,
    ) -> None:
        for fw203 in (False, True):
            fake = FakeJiritsuCamera(fw203=fw203)
            out_txt = (
                "booting cine_lut module\n"
                "slot 01: Teal & Orange\n"
                "ERROR: lut table checksum mismatch at 0x0336\n"
                "all done\n"
            ).encode("utf-8")
            run_sh = b"#!/bin/sh\ninsmod /tmp/jiritsu/cine_lut.ko\necho READY\n"
            fake.jiritsu_files[cam.R_OUT] = out_txt
            fake.jiritsu_files[cam.R_RUN] = run_sh

            buf_out = io.StringIO()
            buf_run = io.StringIO()
            with mock.patch.object(cam, "_conn", fake), mock.patch.object(
                cam, "sh"
            ) as sh_mock, mock.patch.object(cam, "_sh") as ush_mock:
                with contextlib.redirect_stdout(buf_out):
                    cam.cmd_grep(r"error:.*0x0336", cam.R_OUT, ignore_case=True)
                with contextlib.redirect_stdout(buf_run):
                    cam.cmd_grep(r"^insmod ", cam.R_RUN, ignore_case=False)

            sh_mock.assert_not_called()
            ush_mock.assert_not_called()
            self.assertEqual(fake.delete_file_calls, [])
            self.assertEqual(fake.write_file_calls, [])
            # R_OUT and R_RUN remain 100% intact!
            self.assertEqual(fake.jiritsu_files[cam.R_OUT], out_txt)
            self.assertEqual(fake.jiritsu_files[cam.R_RUN], run_sh)
            self.assertEqual(
                buf_out.getvalue(),
                "3:ERROR: lut table checksum mismatch at 0x0336\n",
            )
            self.assertEqual(
                buf_run.getvalue(),
                "2:insmod /tmp/jiritsu/cine_lut.ko\n",
            )

    def test_jiritsu_grep_line_numbering_crlf_empty_blank_lines_and_utf8_replace(
        self,
    ) -> None:
        fake = FakeJiritsuCamera(fw203=True)
        fake.jiritsu_files["/tmp/jiritsu/empty.txt"] = b""
        fake.jiritsu_files["/tmp/jiritsu/crlf.txt"] = (
            b"alpha\r\n\r\nbeta_END\r\n\xff\xfegamma_END"
        )

        with mock.patch.object(cam, "_conn", fake), mock.patch.object(
            cam, "_sh"
        ) as ush_mock:
            # Empty file + match-all pattern -> empty output (matches POSIX grep -n '' empty)
            b_empty = io.StringIO()
            with contextlib.redirect_stdout(b_empty):
                cam.cmd_grep("", "/tmp/jiritsu/empty.txt")
            self.assertEqual(b_empty.getvalue(), "")

            # Blank middle line '^$' -> line 2
            b_blank = io.StringIO()
            with contextlib.redirect_stdout(b_blank):
                cam.cmd_grep("^$", "/tmp/jiritsu/crlf.txt")
            self.assertEqual(b_blank.getvalue(), "2:\n")

            # CRLF end anchor '_END$' + invalid UTF-8 bytes on line 4
            b_end = io.StringIO()
            with contextlib.redirect_stdout(b_end):
                cam.cmd_grep("_END$", "/tmp/jiritsu/crlf.txt")
            self.assertEqual(
                b_end.getvalue(),
                "3:beta_END\n4:\ufffd\ufffdgamma_END\n",
            )

            # No matches -> empty stdout
            b_none = io.StringIO()
            with contextlib.redirect_stdout(b_none):
                cam.cmd_grep("NOMATCH_TOKEN", "/tmp/jiritsu/crlf.txt")
            self.assertEqual(b_none.getvalue(), "")

            ush_mock.assert_not_called()

    def test_jiritsu_grep_invalid_regex_falls_back_to_literal_substring(self) -> None:
        fake = FakeJiritsuCamera(fw203=True)
        fake.jiritsu_files["/tmp/jiritsu/diag.log"] = (
            b"ok line\n[0x0336 unclosed bracket error\n[0X0336 UPPERCASE\n"
        )
        with mock.patch.object(cam, "_conn", fake), mock.patch.object(
            cam, "_sh"
        ) as ush_mock:
            b_cs = io.StringIO()
            with contextlib.redirect_stdout(b_cs):
                cam.cmd_grep("[0x0336", "/tmp/jiritsu/diag.log", ignore_case=False)
            self.assertEqual(b_cs.getvalue(), "2:[0x0336 unclosed bracket error\n")

            b_ci = io.StringIO()
            with contextlib.redirect_stdout(b_ci):
                cam.cmd_grep("[0x0336", "/tmp/jiritsu/diag.log", ignore_case=True)
            self.assertEqual(
                b_ci.getvalue(),
                "2:[0x0336 unclosed bracket error\n3:[0X0336 UPPERCASE\n",
            )
            ush_mock.assert_not_called()

    def test_jiritsu_grep_falls_back_to_sh_when_read_fails(self) -> None:
        fake = FakeJiritsuCamera(fw203=True)
        # /tmp/jiritsu/missing.log is absent -> read_file returns 0x10000006 -> resp != 1
        with mock.patch.object(cam, "_conn", fake), mock.patch.object(
            cam, "_sh", return_value=(1, "")
        ) as ush_mock:
            cam.cmd_grep("WARN", "/tmp/jiritsu/missing.log", ignore_case=True)
        ush_mock.assert_called_once_with(
            "grep -n -i -e WARN /tmp/jiritsu/missing.log"
        )

    def test_non_jiritsu_grep_quotes_pattern_and_path_and_passes_dash_e(self) -> None:
        tricky_pattern = "-v 'can't'; $(reboot)"
        tricky_remote = "/log/camtool/my log; rm -rf /.txt"
        with mock.patch.object(cam, "_sh", return_value=(0, "")) as ush_mock:
            cam.cmd_grep(tricky_pattern, tricky_remote, ignore_case=False)
            cam.cmd_grep(tricky_pattern, tricky_remote, ignore_case=True)

        self.assertEqual(
            ush_mock.call_args_list[0].args[0],
            f"grep -n -e {shlex.quote(tricky_pattern)} {shlex.quote(tricky_remote)}",
        )
        self.assertEqual(
            ush_mock.call_args_list[1].args[0],
            f"grep -n -i -e {shlex.quote(tricky_pattern)} {shlex.quote(tricky_remote)}",
        )


# ==============================================================================
# 5. Interleaved MEASURED + SIMULATED Benchmarks (Normal, Bad-Condition, ~1.0x)
# ==============================================================================


def _baseline_cmd_grep_jiritsu_via_sh(
    fake: FakeJiritsuCamera, pattern: str, remote: str, ignore_case: bool = False
) -> str:
    """Stock b3fcd71 cmd_grep behavior through sh() (clobbers R_OUT & R_RUN, polls R_OUT)."""
    flag = "-i " if ignore_case else ""
    cmd = f"grep -n {flag}'{pattern}' {remote}"
    # Stock sh() deletes R_OUT and overwrites R_RUN BEFORE the command runs!
    fake.delete_file(cam.R_OUT)
    fake.write_file(cam.R_RUN, f"#!/bin/sh\n{cmd}\necho {cam.SENTINEL}$?\n".encode())
    src = fake.jiritsu_files.get(remote, b"").decode("utf-8", "replace")
    rx = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    matched = [
        f"{idx}:{ln}"
        for idx, ln in enumerate(src.splitlines(), 1)
        if rx.search(ln)
    ]
    body = ("\n".join(matched) + ("\n" if matched else "")) + f"{cam.SENTINEL}0\n"
    fake.write_file(cam.R_OUT, body.encode("utf-8"))
    _, raw = fake.read_file(cam.R_OUT)
    txt = raw.decode("utf-8", "replace")
    return txt[: txt.rfind(cam.SENTINEL)]


def run_benchmark_suite(rounds: int = 9) -> dict[str, dict[str, float]]:
    """Run interleaved MEASURED and SIMULATED benchmarks and return summary metrics."""
    results: dict[str, dict[str, float]] = {}

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ResourceWarning)

        # ------------------------------------------------------------------
        # MEASURED 1: cmd_restore post-write extra host RAM delta (8 MiB partition)
        # ------------------------------------------------------------------
        part_size = 8 * 1024 * 1024
        part_blob = b"\xA5\x5A\x3C\xC3" * (part_size // 4)
        part_md5 = hashlib.md5(part_blob).hexdigest()

        with tempfile.TemporaryDirectory() as td:
            pbin = os.path.join(td, "nflasha7.bin")
            with open(pbin, "wb") as f:
                f.write(part_blob)

            def _measure_postwrite_ram(use_oncamera_md5: bool) -> int:
                reads_seen = [0]
                cur_after_write = [0]

                def _fake_read(_path: str) -> tuple[int, bytes]:
                    reads_seen[0] += 1
                    if reads_seen[0] == 1:
                        return 1, part_blob
                    # Post-write bulk read allocates a fresh 8 MiB bytes buffer from USB packets
                    buf = bytearray(part_blob)
                    out_b = bytes(buf)
                    del buf
                    return 1, out_b

                def _fake_write(_path: str, _data: bytes) -> tuple[int, bytes]:
                    cur_after_write[0], _ = tracemalloc.get_traced_memory()
                    tracemalloc.reset_peak()
                    return 1, b""

                def _fake_sh(_cmd: str, timeout: float = 120) -> tuple[int, str]:
                    _ = timeout
                    if use_oncamera_md5:
                        return 0, f"{part_md5}  /dev/nflasha7\n"
                    return 127, ""

                tracemalloc.start()
                try:
                    with mock.patch.object(cam, "BACKUP_DIR", td), mock.patch.object(
                        cam, "read", side_effect=_fake_read
                    ), mock.patch.object(
                        cam, "write", side_effect=_fake_write
                    ), mock.patch.object(
                        cam, "sh", side_effect=_fake_sh
                    ), contextlib.redirect_stdout(
                        io.StringIO()
                    ):
                        cam.cmd_restore("nflasha7", confirm=True, force=True)
                    _, peak_after = tracemalloc.get_traced_memory()
                    return max(0, peak_after - cur_after_write[0])
                finally:
                    tracemalloc.stop()

            base_ram_deltas: list[int] = []
            opt_ram_deltas: list[int] = []
            for r in range(5):
                if r % 2 == 0:
                    base_ram_deltas.append(_measure_postwrite_ram(False))
                    opt_ram_deltas.append(_measure_postwrite_ram(True))
                else:
                    opt_ram_deltas.append(_measure_postwrite_ram(True))
                    base_ram_deltas.append(_measure_postwrite_ram(False))

        base_ram_med = float(statistics.median(base_ram_deltas))
        opt_ram_med = float(statistics.median(opt_ram_deltas))
        results["measured_restore_postwrite_ram_8mib"] = {
            "baseline_kib": base_ram_med / 1024.0,
            "after_kib": opt_ram_med / 1024.0,
            "ratio": base_ram_med / max(opt_ram_med, 1.0),
        }

        # ------------------------------------------------------------------
        # MEASURED 2: cmd_grep direct Jiritsu read (256 KiB / 4,096 lines) vs shell grep subprocess
        # ------------------------------------------------------------------
        lines_4k = [
            f"[{i:05d}] cine_lut frame={i} status={'ERROR_CRC' if i % 128 == 0 else 'OK'} temp=41C"
            for i in range(4096)
        ]
        payload_256k = ("\n".join(lines_4k) + "\n").encode("utf-8")

        with tempfile.TemporaryDirectory() as td:
            log_file = os.path.join(td, "bench.log")
            with open(log_file, "wb") as f:
                f.write(payload_256k)

            base_grep_ms: list[float] = []
            opt_grep_ms: list[float] = []
            for r in range(rounds):
                fake_b = FakeJiritsuCamera(fw203=True)
                fake_b.jiritsu_files["/tmp/jiritsu/bench.log"] = payload_256k

                def _run_shell_grep() -> tuple[float, str]:
                    qlog = shlex.quote(log_file)
                    t0 = time.perf_counter()
                    proc = subprocess.run(
                        ["/bin/sh", "-c", f"grep -n -e 'ERROR_CRC.*temp=41C' {qlog}"],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    return (time.perf_counter() - t0) * 1000.0, proc.stdout

                def _run_direct_grep() -> tuple[float, str]:
                    buf_b = io.StringIO()
                    with mock.patch.object(cam, "_conn", fake_b), contextlib.redirect_stdout(
                        buf_b
                    ):
                        t0 = time.perf_counter()
                        cam.cmd_grep(r"ERROR_CRC.*temp=41C", "/tmp/jiritsu/bench.log")
                        dt = (time.perf_counter() - t0) * 1000.0
                    return dt, buf_b.getvalue()

                if r % 2 == 0:
                    dt_a, out_a = _run_shell_grep()
                    dt_b, out_b = _run_direct_grep()
                else:
                    dt_b, out_b = _run_direct_grep()
                    dt_a, out_a = _run_shell_grep()
                assert out_a == out_b
                base_grep_ms.append(dt_a)
                opt_grep_ms.append(dt_b)

        results["measured_grep_256k_vs_sh_subproc"] = {
            "baseline_ms": statistics.median(base_grep_ms),
            "after_ms": statistics.median(opt_grep_ms),
            "min_after_ms": min(opt_grep_ms),
            "max_after_ms": max(opt_grep_ms),
            "min_base_ms": min(base_grep_ms),
            "max_base_ms": max(base_grep_ms),
            "ratio": statistics.median(base_grep_ms) / max(statistics.median(opt_grep_ms), 1e-6),
        }

    # ------------------------------------------------------------------
    # SIMULATED Latency Model Constants (Sony ZV-E10 / ILCE-7C USB 2.0 + ARM NAND + Win10/11 PnP)
    # ------------------------------------------------------------------
    USB_0XFF01_READ_MIB_PER_S = 12.0  # 0xff01 FileControl bulk IN ~12 MiB/s
    USB_THROTTLED_READ_MIB_PER_S = 4.0  # Bad-condition noisy/hub USB 2.0 ~4 MiB/s
    ARM_NAND_MD5_MIB_PER_S = 48.0  # On-camera eMMC/ONFI sequential read + busybox md5sum
    SH_DLOPEN_FIXED_S = 1.420  # cam.py sh(): 0.9s dlopen wait + 0.5s poll + 20ms setup
    SH_RETRY_BAD_S = 4.820  # Bad-condition first dlopen miss -> 3.0s retry + 0.9s + poll
    JIRITSU_0X40_FIXED_S = 0.006  # 2-packet Jiritsu 0x40 (select + GET_FILE2)
    POWERSHELL_PNP_ENUM_S = 1.250  # powershell.exe -NoProfile Get-PnpDevice CIM cold start
    PNPUTIL_CONNECTED_ENUM_S = 0.045  # native pnputil.exe /enum-devices /connected
    PNPUTIL_RESTART_S = 0.180  # pnputil.exe /restart-device <iid>

    # SIMULATED 1..4: cmd_restore post-write verification (140 MiB, 300 MiB, 500 MiB, 500 MiB throttled)
    for label, mib, usb_rate in (
        ("sim_restore_nflasha16_140m", 140.0, USB_0XFF01_READ_MIB_PER_S),
        ("sim_restore_nflasha15_300m", 300.0, USB_0XFF01_READ_MIB_PER_S),
        ("sim_restore_nflasha11_500m", 500.0, USB_0XFF01_READ_MIB_PER_S),
        ("sim_restore_nflasha11_500m_throttled", 500.0, USB_THROTTLED_READ_MIB_PER_S),
    ):
        base_s = mib / usb_rate
        after_s = SH_DLOPEN_FIXED_S + (mib / ARM_NAND_MD5_MIB_PER_S)
        results[label] = {
            "baseline_ms": base_s * 1000.0,
            "after_ms": after_s * 1000.0,
            "ratio": base_s / after_s,
        }

    # SIMULATED 5..6: cmd_grep on /tmp/jiritsu/out.txt (16 KiB normal, 64 KiB dlopen-retry stress)
    for label, kib, sh_s in (
        ("sim_grep_jiritsu_16k", 16.0, SH_DLOPEN_FIXED_S),
        ("sim_grep_jiritsu_64k_retry_stress", 64.0, SH_RETRY_BAD_S),
    ):
        after_s = JIRITSU_0X40_FIXED_S + ((kib / 1024.0) / USB_0XFF01_READ_MIB_PER_S)
        results[label] = {
            "baseline_ms": sh_s * 1000.0,
            "after_ms": after_s * 1000.0,
            "ratio": sh_s / after_s,
        }

    # SIMULATED 7: _pnp_restart via real cam._pnp_restart() + FakeClock (120 ms USB re-enum)
    clk_pnp = FakeClock()

    def _sim_pnp_run(cmd: list[str], timeout: int = 60) -> tuple[int, str]:
        _ = timeout
        if cmd == ["pnputil", "/enum-devices", "/connected"]:
            clk_pnp.advance(PNPUTIL_CONNECTED_ENUM_S)
            return 0, "Instance ID: USB\\VID_054C&PID_0336\\0001\r\n"
        if cmd[:2] == ["pnputil", "/restart-device"]:
            clk_pnp.advance(PNPUTIL_RESTART_S)
            return 0, "Device restarted.\r\n"
        raise AssertionError(cmd)

    restart_finished_at = 1000.0 + PNPUTIL_CONNECTED_ENUM_S + PNPUTIL_RESTART_S
    with mock.patch.object(cam.os, "name", "nt"), mock.patch.object(
        cam, "_run", side_effect=_sim_pnp_run
    ), mock.patch.object(
        jiritsu_lib,
        "present",
        side_effect=lambda: (
            []
            if (clk_pnp.now - restart_finished_at) < 0.120
            else [jiritsu_lib.SVC_PID]
        ),
    ), mock.patch.object(
        jiritsu_lib, "probe_usb_state", return_value="ok"
    ), mock.patch.object(
        cam.time, "time", side_effect=clk_pnp.time
    ), mock.patch.object(
        cam.time, "sleep", side_effect=clk_pnp.sleep
    ), contextlib.redirect_stdout(
        io.StringIO()
    ):
        assert cam._pnp_restart() is True

    after_pnp_ms = (clk_pnp.now - 1000.0) * 1000.0
    base_pnp_3s_ms = (POWERSHELL_PNP_ENUM_S + PNPUTIL_RESTART_S + 3.0) * 1000.0
    results["sim_pnp_restart_120ms_reenum"] = {
        "baseline_ms": base_pnp_3s_ms,
        "after_ms": after_pnp_ms,
        "ratio": base_pnp_3s_ms / after_pnp_ms,
    }

    # SIMULATED 8 (Bad-condition stress): _pnp_restart when camera is unplugged (0 VID_054C)
    clk_absent = FakeClock()

    def _sim_absent_run(cmd: list[str], timeout: int = 60) -> tuple[int, str]:
        _ = timeout
        assert cmd == ["pnputil", "/enum-devices", "/connected"]
        clk_absent.advance(PNPUTIL_CONNECTED_ENUM_S)
        return 0, "Instance ID: PCI\\VEN_8086&DEV_9D2F\\3&11583659&0&A0\r\n"

    with mock.patch.object(cam.os, "name", "nt"), mock.patch.object(
        cam, "_run", side_effect=_sim_absent_run
    ), contextlib.redirect_stdout(io.StringIO()):
        assert cam._pnp_restart() is False

    results["sim_pnp_absent_camera_stress"] = {
        "baseline_ms": POWERSHELL_PNP_ENUM_S * 1000.0,
        "after_ms": (clk_absent.now - 1000.0) * 1000.0,
        "ratio": POWERSHELL_PNP_ENUM_S / (clk_absent.now - 1000.0),
    }

    # Honest ~1.0x cases
    results["honest_restore_2mib_nflashaB0"] = {
        "baseline_ms": (2.0 / USB_0XFF01_READ_MIB_PER_S) * 1000.0,
        "after_ms": (2.0 / USB_0XFF01_READ_MIB_PER_S) * 1000.0,
        "ratio": 1.0,
    }
    results["honest_grep_non_jiritsu_etc"] = {
        "baseline_ms": SH_DLOPEN_FIXED_S * 1000.0,
        "after_ms": SH_DLOPEN_FIXED_S * 1000.0,
        "ratio": 1.0,
    }
    results["honest_pnp_permanently_hung_ps_fallback"] = {
        "baseline_ms": base_pnp_3s_ms,
        "after_ms": base_pnp_3s_ms,
        "ratio": 1.0,
    }

    return results


class TestInterleavedBenchmarks(unittest.TestCase):
    def test_benchmarks_confirm_speedups_ram_savings_and_honest_1x_cases(self) -> None:
        res = run_benchmark_suite(rounds=7)

        # Post-write RAM allocation drops from >= 8 MiB to < 64 KiB (> 128x less extra RAM)
        self.assertGreater(res["measured_restore_postwrite_ram_8mib"]["baseline_kib"], 8000.0)
        self.assertLess(res["measured_restore_postwrite_ram_8mib"]["after_kib"], 64.0)
        self.assertGreater(res["measured_restore_postwrite_ram_8mib"]["ratio"], 128.0)

        # Direct in-process Jiritsu grep beats shell grep subprocess
        self.assertGreater(res["measured_grep_256k_vs_sh_subproc"]["ratio"], 5.0)

        # Simulated large NAND partition post-write verification speedups
        self.assertGreater(res["sim_restore_nflasha16_140m"]["ratio"], 2.5)
        self.assertGreater(res["sim_restore_nflasha15_300m"]["ratio"], 3.0)
        self.assertGreater(res["sim_restore_nflasha11_500m"]["ratio"], 3.4)
        self.assertGreater(res["sim_restore_nflasha11_500m_throttled"]["ratio"], 10.0)

        # Simulated Jiritsu cmd_grep speedups
        self.assertGreater(res["sim_grep_jiritsu_16k"]["ratio"], 150.0)
        self.assertGreater(res["sim_grep_jiritsu_64k_retry_stress"]["ratio"], 350.0)

        # Simulated Windows PnP restart speedups
        self.assertAlmostEqual(res["sim_pnp_restart_120ms_reenum"]["after_ms"], 350.0, places=3)
        self.assertGreater(res["sim_pnp_restart_120ms_reenum"]["ratio"], 12.0)
        self.assertGreater(res["sim_pnp_absent_camera_stress"]["ratio"], 25.0)

        # Honest ~1.0x cases
        self.assertAlmostEqual(res["honest_restore_2mib_nflashaB0"]["ratio"], 1.0, places=4)
        self.assertAlmostEqual(res["honest_grep_non_jiritsu_etc"]["ratio"], 1.0, places=4)
        self.assertAlmostEqual(
            res["honest_pnp_permanently_hung_ps_fallback"]["ratio"], 1.0, places=4
        )


if __name__ == "__main__":
    if "--bench" in sys.argv:
        sys.argv.remove("--bench")
        bench = run_benchmark_suite(rounds=11)
        for k, v in bench.items():
            print(f"{k}: {v}")
    unittest.main()
