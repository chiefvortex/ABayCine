#!/usr/bin/env python3
"""Pure-stdlib unit tests for PyInstaller packaging flags and stdlib SHA-256 Senser auth.

SAFETY: Hard-blocks all real USB / camera hardware modules in sys.modules BEFORE
importing any project module.
"""
from __future__ import annotations

import sys
import types

sys.dont_write_bytecode = True


def _install_usb_hard_block() -> None:
    class BlockedUSBError(OSError):
        pass

    def _blocked(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("REAL USB BLOCKED")

    def _get_or_make_stub(name: str) -> types.ModuleType:
        existing = sys.modules.get(name)
        if existing is not None and getattr(existing, "__file__", None) is None:
            return existing
        mod = types.ModuleType(name)
        sys.modules[name] = mod
        return mod

    usb_mod = _get_or_make_stub("usb")
    usb_core = _get_or_make_stub("usb.core")
    usb_util = _get_or_make_stub("usb.util")
    usb_backend = _get_or_make_stub("usb.backend")
    usb_libusb1 = _get_or_make_stub("usb.backend.libusb1")
    libusb_pkg = _get_or_make_stub("libusb_package")

    if not hasattr(usb_core, "USBError"):
        usb_core.USBError = BlockedUSBError  # type: ignore[attr-defined]
    usb_core.find = _blocked  # type: ignore[attr-defined]

    if not hasattr(usb_util, "dispose_resources"):
        usb_util.dispose_resources = lambda *_a, **_kw: None  # type: ignore[attr-defined]
    usb_util.CTRL_OUT = 0x00  # type: ignore[attr-defined]
    usb_util.CTRL_IN = 0x80  # type: ignore[attr-defined]
    usb_util.CTRL_TYPE_STANDARD = 0x00  # type: ignore[attr-defined]
    usb_util.CTRL_TYPE_CLASS = 0x20  # type: ignore[attr-defined]
    usb_util.CTRL_TYPE_VENDOR = 0x40  # type: ignore[attr-defined]
    usb_util.CTRL_RECIPIENT_DEVICE = 0x00  # type: ignore[attr-defined]
    usb_util.CTRL_RECIPIENT_INTERFACE = 0x01  # type: ignore[attr-defined]
    usb_util.CTRL_RECIPIENT_ENDPOINT = 0x02  # type: ignore[attr-defined]
    usb_util.CTRL_RECIPIENT_OTHER = 0x03  # type: ignore[attr-defined]
    usb_util.ENDPOINT_IN = 0x80  # type: ignore[attr-defined]
    usb_util.ENDPOINT_OUT = 0x00  # type: ignore[attr-defined]
    usb_util.ENDPOINT_TYPE_BULK = 0x02  # type: ignore[attr-defined]
    usb_util.endpoint_direction = lambda addr: addr & 0x80  # type: ignore[attr-defined]
    usb_util.endpoint_type = lambda bm: bm & 0x03  # type: ignore[attr-defined]

    usb_libusb1.get_backend = _blocked  # type: ignore[attr-defined]
    usb_backend.libusb1 = usb_libusb1  # type: ignore[attr-defined]
    libusb_pkg.find_library = _blocked  # type: ignore[attr-defined]

    usb_mod.core = usb_core  # type: ignore[attr-defined]
    usb_mod.util = usb_util  # type: ignore[attr-defined]
    usb_mod.backend = usb_backend  # type: ignore[attr-defined]


_install_usb_hard_block()

import contextlib
import hashlib
import importlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
VENDOR_DIR = REPO_ROOT / "vendor"
for _path in (str(REPO_ROOT), str(VENDOR_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import build_exe  # noqa: E402


CRYPTO_MODULE_NAMES = (
    "Crypto",
    "Crypto.Hash",
    "Crypto.Hash.SHA256",
    "Cryptodome",
    "Cryptodome.Hash",
    "Cryptodome.Hash.SHA256",
)


class _FakeSenserUsbDriver:
    """In-memory fake GenericUsbDriver recording AuthPacket frames."""

    def __init__(
        self,
        *,
        vid: int = 0x054C,
        pid: int = 0x0336,
        responses: list[bytes] | None = None,
    ) -> None:
        self._id = (vid, pid)
        self._responses = list(responses or [])
        self.writes: list[bytes] = []
        self.vendor_out: list[tuple[int, int, int]] = []
        self.reset_calls = 0
        self.raise_on_vendor = False

    def reset(self) -> None:
        self.reset_calls += 1

    def getId(self) -> tuple[int, int]:
        return self._id

    def vendorRequestOut(self, req: int, value: int, index: int) -> None:
        self.vendor_out.append((req, value, index))
        if self.raise_on_vendor:
            from pmca.usb.driver.generic import GenericUsbException

            raise GenericUsbException("simulated vendor request error")

    def write(self, data: bytes) -> None:
        self.writes.append(bytes(data))

    def read(self, length: int) -> bytes:
        if not self._responses:
            raise AssertionError("Unexpected read() with empty response queue")
        pkt = self._responses.pop(0)
        if len(pkt) != length:
            raise AssertionError(f"Expected read({length}), queued packet has {len(pkt)} B")
        return pkt


class UsbHardBlockTests(unittest.TestCase):
    def test_real_usb_and_libusb_package_are_hard_blocked(self) -> None:
        for mod_name in (
            "usb",
            "usb.core",
            "usb.util",
            "usb.backend",
            "usb.backend.libusb1",
            "libusb_package",
        ):
            self.assertIn(mod_name, sys.modules)
            self.assertIsNone(getattr(sys.modules[mod_name], "__file__", None))

        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.core"].find()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.backend.libusb1"].get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["libusb_package"].find_library()


class BuildExeCliAndCommandTests(unittest.TestCase):
    def test_parse_args_defaults_to_onefile_and_abaycine(self) -> None:
        args = build_exe.parse_args([])
        self.assertEqual(args.exe_name, "ABayCine")
        self.assertFalse(args.onedir)

    def test_parse_args_backwards_compatible_custom_exe_name(self) -> None:
        args = build_exe.parse_args(["MyCustomCine"])
        self.assertEqual(args.exe_name, "MyCustomCine")
        self.assertFalse(args.onedir)

    def test_parse_args_explicit_onefile_and_onedir_orders(self) -> None:
        for argv, expected_name, expected_onedir in (
            (["--onefile"], "ABayCine", False),
            (["--onefile", "SingleBin"], "SingleBin", False),
            (["SingleBin", "--onefile"], "SingleBin", False),
            (["--onedir"], "ABayCine", True),
            (["--onedir", "FastDir"], "FastDir", True),
            (["FastDir", "--onedir"], "FastDir", True),
        ):
            with self.subTest(argv=argv):
                args = build_exe.parse_args(argv)
                self.assertEqual(args.exe_name, expected_name)
                self.assertEqual(args.onedir, expected_onedir)

    def test_parse_args_rejects_conflicting_or_invalid_flags(self) -> None:
        for bad_argv in (
            ["--onefile", "--onedir"],
            ["--onedir", "--onefile"],
            ["   "],
            [""],
            ["--unknown-flag"],
        ):
            with self.subTest(argv=bad_argv):
                buf = io.StringIO()
                with contextlib.redirect_stderr(buf):
                    with self.assertRaises(SystemExit):
                        build_exe.parse_args(bad_argv)

    def test_build_cmd_default_onefile_flags_and_exclusions(self) -> None:
        cmd = build_exe.build_pyinstaller_cmd(
            python_exe="/usr/bin/python3",
            platform="win32",
        )
        self.assertEqual(cmd[:5], ["/usr/bin/python3", "-m", "PyInstaller", "--noconfirm", "--onefile"])
        self.assertNotIn("--onedir", cmd)
        self.assertIn("--windowed", cmd)
        self.assertIn("--name=ABayCine", cmd)
        self.assertIn(f"--icon={(REPO_ROOT / 'ui' / 'abaycine.ico').as_posix()}", cmd)
        self.assertEqual(cmd[-1], str(REPO_ROOT / "app.py"))

        # Must NEVER bundle all Crypto/Cryptodome submodules or libusb_package hooks/PyInstaller
        for forbidden in (
            "--collect-submodules=Crypto",
            "--collect-submodules=Cryptodome",
            "--collect-all=libusb_package",
        ):
            self.assertNotIn(forbidden, cmd)
        for token in cmd:
            self.assertFalse(token.startswith("--collect-submodules="), token)
            self.assertFalse(token.startswith("--collect-all="), token)

        # Must preserve all 5 USB/libusb hidden imports
        for hidden in (
            "usb.core",
            "usb.util",
            "usb.backend.libusb1",
            "usb.backend.libusb0",
            "libusb_package",
        ):
            self.assertIn(f"--hidden-import={hidden}", cmd)

        # Must exclude test/build frameworks and Crypto SelfTest suites
        for excluded in (
            "Crypto.SelfTest",
            "Cryptodome.SelfTest",
            "setuptools",
            "PyInstaller",
            "unittest",
            "doctest",
            "pydoc",
            "tkinter",
        ):
            self.assertIn(f"--exclude-module={excluded}", cmd)

    def test_icon_resolution_cross_platform(self) -> None:
        ico_flag = f"--icon={(REPO_ROOT / 'ui' / 'abaycine.ico').as_posix()}"
        # Windows and Linux always pass --icon=ui/abaycine.ico
        self.assertIn(ico_flag, build_exe.build_pyinstaller_cmd(platform="win32", has_pillow=False))
        self.assertIn(ico_flag, build_exe.build_pyinstaller_cmd(platform="linux", has_pillow=False))
        # macOS passes --icon=ui/abaycine.ico when Pillow is available, omits when absent (unless .icns exists)
        self.assertIn(ico_flag, build_exe.build_pyinstaller_cmd(platform="darwin", has_pillow=True))
        darwin_no_pil = build_exe.build_pyinstaller_cmd(platform="darwin", has_pillow=False)
        self.assertFalse(any(a.startswith("--icon=") for a in darwin_no_pil))

        # macOS prefers ui/abaycine.icns when present even without Pillow
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            (tmp_root / "ui").mkdir()
            (tmp_root / "ui" / "abaycine.ico").write_bytes(b"ico")
            (tmp_root / "ui" / "abaycine.icns").write_bytes(b"icns")
            cmd_icns = build_exe.build_pyinstaller_cmd(
                here=tmp_root,
                platform="darwin",
                has_pillow=False,
            )
            self.assertIn(
                f"--icon={(tmp_root.resolve() / 'ui' / 'abaycine.icns').as_posix()}",
                cmd_icns,
            )

    def test_build_cmd_onedir_and_custom_name(self) -> None:
        cmd = build_exe.build_pyinstaller_cmd("ABayCineFast", onedir=True, python_exe="python3")
        self.assertIn("--onedir", cmd)
        self.assertNotIn("--onefile", cmd)
        self.assertIn("--name=ABayCineFast", cmd)

    def test_add_data_uses_os_pathsep_cross_platform(self) -> None:
        for sep in (";", ":"):
            with self.subTest(sep=sep):
                with mock.patch.object(build_exe.os, "pathsep", sep):
                    cmd = build_exe.build_pyinstaller_cmd()
                add_data_args = [arg for arg in cmd if arg.startswith("--add-data=")]
                self.assertEqual(len(add_data_args), 4)
                expected = [
                    f"--add-data={(REPO_ROOT / d).as_posix()}{sep}{d}"
                    for d in ("ui", "payload", "lut_packs_56", "vendor")
                ]
                self.assertEqual(add_data_args, expected)

    def test_build_cmd_missing_icon_raises_system_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit) as ctx:
                build_exe.build_pyinstaller_cmd(here=Path(tmp))
            self.assertIn("Icon not found:", str(ctx.exception))

    def test_dist_output_path_windows_and_posix(self) -> None:
        self.assertEqual(
            build_exe.dist_output_path("ABayCine", onedir=False, here=REPO_ROOT, os_name="nt"),
            REPO_ROOT / "dist" / "ABayCine.exe",
        )
        self.assertEqual(
            build_exe.dist_output_path("ABayCine", onedir=True, here=REPO_ROOT, os_name="nt"),
            REPO_ROOT / "dist" / "ABayCine" / "ABayCine.exe",
        )
        self.assertEqual(
            build_exe.dist_output_path("CineMac", onedir=False, here=REPO_ROOT, os_name="posix"),
            REPO_ROOT / "dist" / "CineMac",
        )
        self.assertEqual(
            build_exe.dist_output_path("CineMac", onedir=True, here=REPO_ROOT, os_name="posix"),
            REPO_ROOT / "dist" / "CineMac" / "CineMac",
        )

    def test_main_invokes_subprocess_without_running_pyinstaller(self) -> None:
        for argv, expected_flag in ((["MyRelease"], "--onefile"), (["--onedir", "MyDir"], "--onedir")):
            with self.subTest(argv=argv):
                out = io.StringIO()
                with mock.patch.object(build_exe.subprocess, "run") as mock_run:
                    with contextlib.redirect_stdout(out):
                        build_exe.main(argv)
                mock_run.assert_called_once()
                called_cmd = mock_run.call_args.args[0]
                self.assertIn(expected_flag, called_cmd)
                self.assertEqual(mock_run.call_args.kwargs.get("cwd"), build_exe.HERE)
                self.assertTrue(mock_run.call_args.kwargs.get("check"))
                self.assertIn("BUILD OK:", out.getvalue())


class SonySenserSha256WithoutCryptoTests(unittest.TestCase):
    """Verify pmca.usb.sony imports and runs SHA-256 auth when Crypto & Cryptodome are absent."""

    @contextlib.contextmanager
    def _crypto_blocked_sony_module(self):
        blocked_entries: dict[str, object] = {name: None for name in CRYPTO_MODULE_NAMES}
        with mock.patch.dict(sys.modules, blocked_entries):
            sys.modules.pop("pmca.usb.sony", None)
            sony_mod = importlib.import_module("pmca.usb.sony")
            yield sony_mod

    @staticmethod
    def _pack_device_reply(sony_mod: types.ModuleType, ret: int, data: bytes = b"", salt: int = 0) -> bytes:
        raw_cmd = (~(ret + salt)) & 0xFFFF
        return sony_mod.SonySenserAuthDevice.AuthPacket.pack(cmd=raw_cmd, salt=salt, data=data)

    def test_import_sony_and_jiritsu_lib_succeed_with_crypto_and_cryptodome_none(self) -> None:
        with self._crypto_blocked_sony_module() as sony_mod:
            with self.assertRaises(ModuleNotFoundError):
                import Crypto  # type: ignore  # noqa: F401
            with self.assertRaises(ModuleNotFoundError):
                import Cryptodome  # type: ignore  # noqa: F401

            self.assertIs(sony_mod.hashlib, hashlib)
            self.assertFalse(hasattr(sony_mod, "SHA256"))

            with mock.patch.dict(os.environ, {"PMCA_ROOT": str(VENDOR_DIR)}):
                sys.modules.pop("jiritsu_lib", None)
                jiritsu_mod = importlib.import_module("jiritsu_lib")
                self.assertIs(jiritsu_mod.SonySenserAuthDevice, sony_mod.SonySenserAuthDevice)

    def test_sha256_known_test_vectors_and_senser_key_vectors(self) -> None:
        # NIST FIPS 180-4 test vectors
        vectors = (
            (b"", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
            (b"abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
            (
                b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
                "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1",
            ),
        )
        for msg, expected_hex in vectors:
            self.assertEqual(hashlib.sha256(msg).hexdigest(), expected_hex)

        # Pinned PyCryptodome Crypto.Hash.SHA256 parity vectors for all 3 Senser 0x0336 rounds
        from pmca.usb import constants

        pinned_round_digests = (
            "7df3230913dfd92169ee0e5acb3d60cf4ba75cc77d740781712699d6c4241d69",
            "24bd0f58789ccb215caabed3b0f75218e9dc5fefd12e73eb298a9c6c105a3b10",
            "d6d0ee8cbb3c439268712a2a71e73db719662bae56e2f9eb4a9f52c699b74b30",
        )
        for i, expected_hex in enumerate(pinned_round_digests):
            ch = bytes(((i * 73 + j * 19 + 5) & 0xFF) for j in range(0x200))
            self.assertEqual(len(constants.senserKeysSha256[i]), 512)
            self.assertEqual(
                hashlib.sha256(ch + constants.senserKeysSha256[i]).hexdigest(),
                expected_hex,
            )

    def test_authenticate_sha256_service_pid_0336_without_crypto(self) -> None:
        with self._crypto_blocked_sony_module() as sony_mod:
            challenges = [
                bytes(((round_idx * 73 + j * 19 + 5) & 0xFF) for j in range(0x200))
                for round_idx in range(3)
            ]
            salts = [0x0017, 0x01A3, 0x0F05]
            responses: list[bytes] = []
            for round_idx in range(3):
                # Reply to cmd=1 with ret=8 (SHA-256 mode) + 512-byte challenge
                responses.append(
                    self._pack_device_reply(
                        sony_mod, ret=8, data=challenges[round_idx], salt=salts[round_idx]
                    )
                )
                # Reply to cmd=3 with ret=4 (round accepted)
                responses.append(self._pack_device_reply(sony_mod, ret=4, salt=round_idx + 1))
            # Final reply to cmd=5 with ret=6 and status byte 1
            responses.append(self._pack_device_reply(sony_mod, ret=6, data=b"\x01", salt=0x0009))

            drv = _FakeSenserUsbDriver(vid=0x054C, pid=0x0336, responses=responses)
            auth = sony_mod.SonySenserAuthDevice(drv)
            self.assertEqual(drv.reset_calls, 1)

            auth.authenticate()
            self.assertEqual(len(drv.writes), 7)

            pkt_struct = sony_mod.SonySenserAuthDevice.AuthPacket
            for i in range(3):
                req1 = pkt_struct.unpack(drv.writes[2 * i])
                self.assertEqual((~req1.cmd) & 0xFFFF, 1)
                self.assertEqual(req1.salt, 0)
                self.assertEqual(req1.data, b"\x00" * 0x200)

                req3 = pkt_struct.unpack(drv.writes[2 * i + 1])
                self.assertEqual((~req3.cmd) & 0xFFFF, 3)
                self.assertEqual(req3.salt, 0)
                expected_digest = hashlib.sha256(
                    challenges[i] + sony_mod.constants.senserKeysSha256[i]
                ).digest()
                self.assertEqual(len(expected_digest), 32)
                self.assertEqual(req3.data[:1], b"\x01")
                self.assertEqual(req3.data[1:33], expected_digest)
                self.assertEqual(req3.data[33:], b"\x00" * (0x200 - 33))

            req5 = pkt_struct.unpack(drv.writes[6])
            self.assertEqual((~req5.cmd) & 0xFFFF, 5)
            self.assertEqual(req5.salt, 0)

    def test_authenticate_sha256_legacy_pid_02a9_hashes_4_byte_prefix(self) -> None:
        with self._crypto_blocked_sony_module() as sony_mod:
            challenges = [
                bytes([0xDE, 0xAD, 0xBE, 0xEF]) + bytes([i + 1]) * (0x200 - 4)
                for i in range(3)
            ]
            responses: list[bytes] = []
            for i in range(3):
                responses.append(self._pack_device_reply(sony_mod, ret=8, data=challenges[i]))
                responses.append(self._pack_device_reply(sony_mod, ret=4))
            responses.append(self._pack_device_reply(sony_mod, ret=6, data=b"\x01"))

            drv = _FakeSenserUsbDriver(vid=0x054C, pid=0x02A9, responses=responses)
            auth = sony_mod.SonySenserAuthDevice(drv)
            auth.authenticate()

            pkt_struct = sony_mod.SonySenserAuthDevice.AuthPacket
            for i in range(3):
                req3 = pkt_struct.unpack(drv.writes[2 * i + 1])
                expected_digest = hashlib.sha256(challenges[i][:4]).digest()
                self.assertEqual(req3.data[:33], b"\x01" + expected_digest)

    def test_authenticate_sha1_faulty_mode_still_works(self) -> None:
        with self._crypto_blocked_sony_module() as sony_mod:
            challenges = [bytes([0x40 + i]) * 0x200 for i in range(3)]
            responses: list[bytes] = []
            for i in range(3):
                responses.append(self._pack_device_reply(sony_mod, ret=2, data=challenges[i]))
                responses.append(self._pack_device_reply(sony_mod, ret=4))
            responses.append(self._pack_device_reply(sony_mod, ret=6, data=b"\x01"))

            drv = _FakeSenserUsbDriver(vid=0x054C, pid=0x0336, responses=responses)
            auth = sony_mod.SonySenserAuthDevice(drv)
            auth.authenticate()

            pkt_struct = sony_mod.SonySenserAuthDevice.AuthPacket
            for i in range(3):
                req3 = pkt_struct.unpack(drv.writes[2 * i + 1])
                expected_sha1 = sony_mod.crypto.sha1_faulty(
                    challenges[i] + sony_mod.constants.senserKeysSha1[i]
                )
                self.assertEqual(len(expected_sha1), 20)
                self.assertEqual(req3.data[:21], b"\x01" + expected_sha1)

    def test_start_stop_and_error_responses(self) -> None:
        with self._crypto_blocked_sony_module() as sony_mod:
            drv = _FakeSenserUsbDriver()
            auth = sony_mod.SonySenserAuthDevice(drv)
            auth.start()
            auth.stop()
            self.assertEqual(
                drv.vendor_out,
                [
                    sony_mod.SonySenserAuthDevice.SONY_VendorRequest_StartSenser,
                    sony_mod.SonySenserAuthDevice.SONY_VendorRequest_StopSenser,
                ],
            )

            # GenericUsbException during start/stop is swallowed cleanly
            drv.raise_on_vendor = True
            auth.start()
            auth.stop()

            # Invalid challenge response code
            bad_drv1 = _FakeSenserUsbDriver(
                responses=[self._pack_device_reply(sony_mod, ret=7, data=b"")]
            )
            with self.assertRaisesRegex(Exception, "Invalid response: 7"):
                sony_mod.SonySenserAuthDevice(bad_drv1).authenticate()

            # Invalid hash ack response code
            bad_drv2 = _FakeSenserUsbDriver(
                responses=[
                    self._pack_device_reply(sony_mod, ret=8, data=b"\x11" * 0x200),
                    self._pack_device_reply(sony_mod, ret=9, data=b""),
                ]
            )
            with self.assertRaisesRegex(Exception, "Invalid response: 9"):
                sony_mod.SonySenserAuthDevice(bad_drv2).authenticate()

            # Senser error status byte on final step
            final_err_responses: list[bytes] = []
            for _ in range(3):
                final_err_responses.append(
                    self._pack_device_reply(sony_mod, ret=8, data=b"\x22" * 0x200)
                )
                final_err_responses.append(self._pack_device_reply(sony_mod, ret=4))
            final_err_responses.append(
                self._pack_device_reply(sony_mod, ret=6, data=b"\x03")
            )
            bad_drv3 = _FakeSenserUsbDriver(responses=final_err_responses)
            with self.assertRaisesRegex(Exception, "Senser error 3"):
                sony_mod.SonySenserAuthDevice(bad_drv3).authenticate()


if __name__ == "__main__":
    unittest.main()
