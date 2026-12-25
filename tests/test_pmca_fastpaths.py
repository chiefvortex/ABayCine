"""Isolated unit tests for PMCA crypto, driver, backup, installer, and USB backoff fastpaths.

SAFETY: Hard-blocks all real USB / libusb modules in sys.modules BEFORE adding vendor/
to sys.path or importing any project code, so real USB hardware can never be touched.
"""

import ctypes
import hashlib
import hmac
import importlib
import io
import os
import socket
import struct
import sys
import threading
import time
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock
from zipfile import ZipFile


def _block_real_usb(*_args, **_kwargs):
    raise RuntimeError("REAL USB BLOCKED")


def _install_usb_blockers():
    usb_mod = types.ModuleType("usb")
    usb_core = types.ModuleType("usb.core")
    usb_util = types.ModuleType("usb.util")
    usb_backend = types.ModuleType("usb.backend")
    usb_libusb1 = types.ModuleType("usb.backend.libusb1")
    libusb_pkg = types.ModuleType("libusb_package")

    class FakeUSBError(OSError):
        pass

    usb_core.USBError = FakeUSBError
    usb_core.find = _block_real_usb
    usb_util.dispose_resources = _block_real_usb
    usb_util.endpoint_direction = _block_real_usb
    usb_util.endpoint_type = _block_real_usb
    usb_libusb1.get_backend = _block_real_usb
    libusb_pkg.get_libusb1_backend = _block_real_usb
    libusb_pkg.find = _block_real_usb

    usb_mod.core = usb_core
    usb_mod.util = usb_util
    usb_mod.backend = usb_backend
    usb_backend.libusb1 = usb_libusb1

    sys.modules.update(
        {
            "usb": usb_mod,
            "usb.core": usb_core,
            "usb.util": usb_util,
            "usb.backend": usb_backend,
            "usb.backend.libusb1": usb_libusb1,
            "libusb_package": libusb_pkg,
        }
    )


def _install_optional_pure_stdlib_stubs():
    """Install lightweight stdlib-backed stubs only if optional 3rd-party packages are absent."""
    try:
        import Cryptodome.Hash.SHA256  # noqa: F401
        import Cryptodome.Hash.HMAC  # noqa: F401
    except ImportError:
        cryptodome_mod = types.ModuleType("Cryptodome")
        hash_mod = types.ModuleType("Cryptodome.Hash")
        sha256_mod = types.ModuleType("Cryptodome.Hash.SHA256")
        hmac_mod = types.ModuleType("Cryptodome.Hash.HMAC")

        sha256_mod.new = lambda data=b"": hashlib.sha256(data)
        hmac_mod.new = lambda key, msg=b"", digestmod=None: hmac.new(key, msg, hashlib.sha256)

        cryptodome_mod.Hash = hash_mod
        hash_mod.SHA256 = sha256_mod
        hash_mod.HMAC = hmac_mod
        sys.modules.setdefault("Cryptodome", cryptodome_mod)
        sys.modules.setdefault("Cryptodome.Hash", hash_mod)
        sys.modules.setdefault("Cryptodome.Hash.SHA256", sha256_mod)
        sys.modules.setdefault("Cryptodome.Hash.HMAC", hmac_mod)

    try:
        import axmlparserpy.axmlprinter  # noqa: F401
    except ImportError:
        axml_pkg = types.ModuleType("axmlparserpy")
        axml_printer_mod = types.ModuleType("axmlparserpy.axmlprinter")

        class StubAXMLPrinter:
            def __init__(self, raw_bytes):
                self._raw = raw_bytes

            def getBuff(self):
                return self._raw

        axml_printer_mod.AXMLPrinter = StubAXMLPrinter
        axml_pkg.axmlprinter = axml_printer_mod
        sys.modules.setdefault("axmlparserpy", axml_pkg)
        sys.modules.setdefault("axmlparserpy.axmlprinter", axml_printer_mod)

    try:
        import asn1crypto.cms  # noqa: F401
    except ImportError:
        asn1_pkg = types.ModuleType("asn1crypto")
        cms_mod = types.ModuleType("asn1crypto.cms")

        class _StubCert:
            def __init__(self, raw):
                self._raw = raw

            def dump(self):
                return self._raw

        class StubContentInfo:
            @staticmethod
            def load(raw_bytes):
                return {"content": {"certificates": [_StubCert(raw_bytes)]}}

        cms_mod.ContentInfo = StubContentInfo
        asn1_pkg.cms = cms_mod
        sys.modules.setdefault("asn1crypto", asn1_pkg)
        sys.modules.setdefault("asn1crypto.cms", cms_mod)


# Hard-block real USB BEFORE configuring sys.path or importing project modules.
_install_usb_blockers()
_install_optional_pure_stdlib_stubs()

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR_DIR = os.path.join(REPO_ROOT, "vendor")
for _path in (VENDOR_DIR, REPO_ROOT):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from pmca.apk import ApkParser  # noqa: E402
from pmca.backup import (  # noqa: E402
    BackupFile,
    BackupHeader,
    BackupProperty,
    OversizeProperty,
    PropertyTableEntryV2,
    PropertyTableEntryV4,
    SubsystemTableEntry,
    VariableSizeProperty,
)
from pmca.commands.backup import printHexDump  # noqa: E402
from pmca.installer import install as installer_install  # noqa: E402
from pmca.platform.android import AndroidInterface  # noqa: E402
from pmca.platform.backend.usb.transfer import (  # noqa: E402
    USB_SOCKET_BUFFER_SIZE,
    USB_STATUS_EOF,
    UsbSequenceTransfer,
    UsbSequenceTransferHeader,
    UsbSocketHeader,
    usb_transfer_socket,
)
from pmca.usb import crypto  # noqa: E402
from pmca.usb.driver import MSC_SENSE_OK, UsbDeviceHandle  # noqa: E402
from pmca.usb.driver.generic import (  # noqa: E402
    GenericUsbException,
    MtpDriver,
    PtpHeader,
)
from pmca.usb.driver.generic import qemu as qemu_driver  # noqa: E402
from pmca.usb.sony import (  # noqa: E402
    InitResponseMessage,
    RequestMessage,
    ResponseMessage,
    SonyAppInstallCamera,
    SslEndMessage,
    SslSendDataMessage,
    SslStartMessage,
)
from pmca.util import Struct  # noqa: E402


def _ref_sha1(message, length=-1):
    """Reference custom bit-length SHA-1 from base main."""
    if length < 0:
        length = len(message)
    h0 = 0x67452301
    h1 = 0xEFCDAB89
    h2 = 0x98BADCFE
    h3 = 0x10325476
    h4 = 0xC3D2E1F0
    message = bytes(message) + b"\x80"
    message += b"\x00" * ((56 - len(message) % 64) % 64)
    message += struct.pack(b">Q", length * 8)
    for blk in range(0, len(message), 64):
        w = [0] * 80
        for j in range(16):
            w[j] = struct.unpack(b">I", message[blk + j * 4 : blk + j * 4 + 4])[0]
        for j in range(16, 80):
            n = w[j - 3] ^ w[j - 8] ^ w[j - 14] ^ w[j - 16]
            w[j] = ((n << 1) | (n >> 31)) & 0xFFFFFFFF
        a, b, c, d, e = h0, h1, h2, h3, h4
        for r in range(80):
            if 0 <= r <= 19:
                f = d ^ (b & (c ^ d))
                k = 0x5A827999
            elif 20 <= r <= 39:
                f = b ^ c ^ d
                k = 0x6ED9EBA1
            elif 40 <= r <= 59:
                f = (b & c) | (b & d) | (c & d)
                k = 0x8F1BBCDC
            else:
                f = b ^ c ^ d
                k = 0xCA62C1D6
            rot_a = ((a << 5) | (a >> 27)) & 0xFFFFFFFF
            rot_b = ((b << 30) | (b >> 2)) & 0xFFFFFFFF
            a, b, c, d, e = (rot_a + f + e + k + w[r]) & 0xFFFFFFFF, a, rot_b, c, d
        h0 = (h0 + a) & 0xFFFFFFFF
        h1 = (h1 + b) & 0xFFFFFFFF
        h2 = (h2 + c) & 0xFFFFFFFF
        h3 = (h3 + d) & 0xFFFFFFFF
        h4 = (h4 + e) & 0xFFFFFFFF
    return struct.pack(b">5I", h0, h1, h2, h3, h4)


def _ref_print_hex_dump(data, n=16, indent=0):
    out = io.StringIO()
    with redirect_stdout(out):
        for i in range(0, len(data), n):
            line = bytearray(data[i : i + n])
            hx = " ".join("%02x" % c for c in line)
            text = "".join(chr(c) if 0x21 <= c <= 0x7E else "." for c in line)
            print("%*s%-*s %s" % (indent, "", n * 3, hx, text))
    return out.getvalue()


class TestUsbHardwareGuard(unittest.TestCase):
    def test_real_usb_is_hard_blocked(self):
        import libusb_package
        import usb.backend.libusb1
        import usb.core

        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.core.find()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.backend.libusb1.get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            libusb_package.get_libusb1_backend()


class TestCryptoSha1Fastpath(unittest.TestCase):
    def test_sha1_standard_sizes_and_boundaries(self):
        sizes = [0, 1, 55, 56, 63, 64, 65, 4096, 65536, 1024 * 1024]
        for sz in sizes:
            msg = (bytes(range(256)) * ((sz // 256) + 1))[:sz]
            expected = hashlib.sha1(msg).digest()
            self.assertEqual(crypto.sha1(msg), expected, f"default length failed at {sz}")
            self.assertEqual(crypto.sha1(msg, len(msg)), expected, f"explicit len failed at {sz}")
            if sz <= 4096:
                self.assertEqual(crypto.sha1(msg), _ref_sha1(msg))

    def test_sha1_custom_length_and_sha1_faulty_parity(self):
        for sz in [0, 1, 15, 24, 31, 32, 33, 48, 55, 56, 63, 64, 95, 128, 130]:
            msg = bytes((i * 37 + 13) & 0xFF for i in range(sz))
            self.assertEqual(
                crypto.sha1_faulty(msg),
                _ref_sha1(msg, len(msg) & 0x1F),
                f"sha1_faulty mismatch at {sz}",
            )
        sample = b"SonySenserAuthChallengePayload_0123456789abcdef"
        for custom_len in [0, 1, 7, 16, 31, len(sample) - 1, len(sample) + 17]:
            self.assertEqual(
                crypto.sha1(sample, custom_len),
                _ref_sha1(sample, custom_len),
                f"custom length mismatch at {custom_len}",
            )


class _WpdModuleIsolationMixin:
    """Loads pmca.usb.driver.windows.wpd under isolated comtypes stubs using real ctypes."""

    def _load_wpd_with_stubs(self, create_object_fn):
        class GUID(ctypes.Structure):
            _fields_ = [("raw", ctypes.c_char * 64)]

            def __init__(self, text=""):
                super().__init__(text.encode("ascii")[:63])

        class _tagpropertykey(ctypes.Structure):
            _fields_ = [("fmtid", GUID), ("pid", ctypes.c_ulong)]

        class tag_inner_PROPVARIANT(ctypes.Structure):
            _fields_ = [("raw", ctypes.c_ubyte * 24)]

        comtypes_mod = types.ModuleType("comtypes")
        comtypes_mod.GUID = GUID
        comtypes_mod.CoInitialize = lambda: None
        comtypes_mod.CoUninitialize = lambda: None

        automation_mod = types.ModuleType("comtypes.automation")
        automation_mod.VT_UI4 = 19

        gen_helper = types.SimpleNamespace(__verbose__=False, _my_import=lambda name: None)
        client_mod = types.ModuleType("comtypes.client")
        client_mod._generate = gen_helper
        client_mod.GetModule = lambda dll: None
        client_mod.CreateObject = create_object_fn

        gen_pkg = types.ModuleType("comtypes.gen")
        api_lib = types.ModuleType("comtypes.gen.PortableDeviceApiLib")
        api_lib._tagpropertykey = _tagpropertykey
        api_lib.tag_inner_PROPVARIANT = tag_inner_PROPVARIANT
        api_lib.PortableDeviceManager = "PortableDeviceManager"
        api_lib.PortableDevice = "PortableDevice"
        api_lib.__all__ = [
            "tag_inner_PROPVARIANT",
            "PortableDeviceManager",
            "PortableDevice",
        ]

        types_lib = types.ModuleType("comtypes.gen.PortableDeviceTypesLib")
        types_lib._tagpropertykey = _tagpropertykey
        types_lib.PortableDeviceValues = "PortableDeviceValues"
        types_lib.PortableDevicePropVariantCollection = "PortableDevicePropVariantCollection"
        types_lib.__all__ = [
            "_tagpropertykey",
            "PortableDeviceValues",
            "PortableDevicePropVariantCollection",
        ]

        comtypes_mod.automation = automation_mod
        comtypes_mod.client = client_mod
        comtypes_mod.gen = gen_pkg

        stub_mods = {
            "comtypes": comtypes_mod,
            "comtypes.automation": automation_mod,
            "comtypes.client": client_mod,
            "comtypes.gen": gen_pkg,
            "comtypes.gen.PortableDeviceApiLib": api_lib,
            "comtypes.gen.PortableDeviceTypesLib": types_lib,
        }
        with mock.patch.dict(sys.modules, stub_mods):
            sys.modules.pop("pmca.usb.driver.windows.wpd", None)
            wpd_mod = importlib.import_module("pmca.usb.driver.windows.wpd")
            sys.modules.pop("pmca.usb.driver.windows.wpd", None)
        return wpd_mod


class TestWindowsWpdDriver(unittest.TestCase, _WpdModuleIsolationMixin):
    def _make_fake_wpd_env(self, payload_bytes):
        raw_buf = (ctypes.c_ubyte * len(payload_bytes)).from_buffer_copy(payload_bytes)
        ptr_buf = (
            ctypes.cast(raw_buf, ctypes.POINTER(ctypes.c_ubyte))
            if len(payload_bytes) > 0
            else ctypes.POINTER(ctypes.c_ubyte)()
        )
        recorded = {"set_buffers": [], "commands": []}

        class FakeValues:
            def __init__(self):
                self.guids = {}
                self.uints = {}
                self.ulongs = {}
                self.strings = {}
                self.collections = {}
                self.buffer = None

            def SetGuidValue(self, key, val):
                self.guids[key.contents.pid] = bytes(val.raw).rstrip(b"\x00")

            def SetUnsignedIntegerValue(self, key, val):
                self.uints[key.contents.pid] = val

            def SetUnsignedLargeIntegerValue(self, key, val):
                self.ulongs[key.contents.pid] = val

            def SetStringValue(self, key, val):
                self.strings[key.contents.pid] = val

            def SetIPortableDevicePropVariantCollectionValue(self, key, val):
                self.collections[key.contents.pid] = val

            def SetBufferValue(self, key, buf, length):
                self.buffer = (buf, length)
                recorded["set_buffers"].append((buf, length))

            def GetErrorValue(self, _key):
                return 0

            def GetStringValue(self, _key):
                return "ctx-42"

            def GetUnsignedIntegerValue(self, key):
                if key.contents.pid == 1007:  # WPD_PROPERTY_MTP_EXT_TRANSFER_TOTAL_DATA_SIZE
                    return len(payload_bytes)
                if key.contents.pid == 1003:  # WPD_PROPERTY_MTP_EXT_RESPONSE_CODE
                    return 0x2001
                return 0

            def GetBufferValue(self, _key):
                return ptr_buf, len(payload_bytes)

        class FakePropCollection:
            def __init__(self):
                self.items = []

            def Add(self, item):
                self.items.append(item)

        class FakePortableDevice:
            def Open(self, device, values):
                self.opened = (device, values)

            def SendCommand(self, flags, params):
                recorded["commands"].append((flags, params.uints.get(1002)))
                return FakeValues()

        def create_object(cls_token):
            if cls_token == "PortableDevice":
                return FakePortableDevice()
            if cls_token == "PortableDeviceValues":
                return FakeValues()
            if cls_token == "PortableDevicePropVariantCollection":
                return FakePropCollection()
            raise AssertionError(f"Unexpected COM class {cls_token}")

        wpd_mod = self._load_wpd_with_stubs(create_object)
        return wpd_mod, recorded, raw_buf

    def test_wpd_read_pointer_copy_with_embedded_nuls(self):
        payload = b"\x00\x01Sony\x00Backup\xff\x00\x80" * 256
        wpd_mod, recorded, _keepalive = self._make_fake_wpd_env(payload)
        drv = wpd_mod._MtpDriver("\\\\?\\usb#vid_054c&pid_0994#1234")
        code, data = drv.sendReadCommand(0x1001, [1, 2])
        self.assertEqual(code, 0x2001)
        self.assertIs(type(data), bytes)
        self.assertEqual(data, payload)
        self.assertEqual(len(recorded["set_buffers"]), 1)
        alloc_buf, alloc_len = recorded["set_buffers"][0]
        self.assertEqual(alloc_len, len(payload))
        self.assertEqual(ctypes.sizeof(alloc_buf), len(payload))
        # Command sequence: EXECUTE_WITH_DATA_TO_READ (13), READ_DATA (15), END_DATA_TRANSFER (17)
        self.assertEqual([cmd_id for _, cmd_id in recorded["commands"]], [13, 15, 17])

    def test_wpd_read_zero_length_null_pointer(self):
        wpd_mod, recorded, _keepalive = self._make_fake_wpd_env(b"")
        drv = wpd_mod._MtpDriver("\\\\?\\usb#vid_054c&pid_0994#1234")
        code, data = drv.sendReadCommand(0x1001, [])
        self.assertEqual(code, 0x2001)
        self.assertIs(type(data), bytes)
        self.assertEqual(data, b"")
        self.assertEqual(recorded["set_buffers"][0][1], 0)


class _MscModuleIsolationMixin:
    """Loads pmca.usb.driver.windows.msc under isolated win32file + setupapi stubs."""

    def _load_msc_with_stubs(self, win32_state):
        class GUID(ctypes.Structure):
            _fields_ = [("raw", ctypes.c_char * 64)]

            def __init__(self, text=""):
                super().__init__(text.encode("ascii")[:63])

        comtypes_mod = types.ModuleType("comtypes")
        comtypes_mod.GUID = GUID

        win32_mod = types.ModuleType("win32file")
        win32_mod.DRIVE_REMOVABLE = 2
        win32_mod.FILE_SHARE_READ = 1
        win32_mod.FILE_SHARE_WRITE = 2
        win32_mod.GENERIC_READ = 0x80000000
        win32_mod.GENERIC_WRITE = 0x40000000
        win32_mod.OPEN_EXISTING = 3
        win32_mod.GetLogicalDrives = win32_state["GetLogicalDrives"]
        win32_mod.GetDriveType = win32_state["GetDriveType"]
        win32_mod.CreateFile = win32_state["CreateFile"]
        win32_mod.DeviceIoControl = win32_state["DeviceIoControl"]
        win32_mod.CloseHandle = win32_state["CloseHandle"]

        class _FakeDllFunc:
            def __call__(self, *_a, **_kw):
                return 0

        class _FakeDll:
            def __getattr__(self, _name):
                return _FakeDllFunc()

        class _FakeWinDll:
            setupapi = _FakeDll()
            CfgMgr32 = _FakeDll()

        stub_mods = {
            "comtypes": comtypes_mod,
            "win32file": win32_mod,
        }
        with mock.patch.object(ctypes, "windll", _FakeWinDll(), create=True):
            with mock.patch.dict(sys.modules, stub_mods):
                sys.modules.pop("pmca.usb.driver.windows.setupapi", None)
                sys.modules.pop("pmca.usb.driver.windows.msc", None)
                msc_mod = importlib.import_module("pmca.usb.driver.windows.msc")
                sys.modules.pop("pmca.usb.driver.windows.msc", None)
                sys.modules.pop("pmca.usb.driver.windows.setupapi", None)
        return msc_mod


class TestWindowsMscDriver(unittest.TestCase, _MscModuleIsolationMixin):
    def _make_msc_harness(self, read_payload=b"SONY_MSC_PAYLOAD", fail_handles=None):
        fail_handles = set(fail_handles or ())
        log = {
            "create_paths": [],
            "closed_handles": [],
            "ioctl_calls": [],
            "next_handle": 100,
            "always_fail_ioctl": False,
        }

        def create_file(path, access, share, sec, disp, flags, tpl):
            log["next_handle"] += 1
            h = log["next_handle"]
            log["create_paths"].append((h, path, access))
            return h

        def close_handle(h):
            log["closed_handles"].append(h)

        def device_io_control(handle, code, in_buf, out_buf):
            log["ioctl_calls"].append((handle, code))
            if log["always_fail_ioctl"] or handle in fail_handles:
                fail_handles.discard(handle)
                raise OSError("ERROR_INVALID_HANDLE")
            if code == 0x4D014:  # IOCTL_SCSI_PASS_THROUGH_DIRECT
                if in_buf.sptd.DataIn == 1 and in_buf.sptd.DataTransferLength > 0:
                    chunk = read_payload[: in_buf.sptd.DataTransferLength].ljust(
                        in_buf.sptd.DataTransferLength, b"\x00"
                    )
                    ctypes.memmove(in_buf.sptd.DataBuffer, chunk, len(chunk))
                return bytes(in_buf)
            # IOCTL_STORAGE_GET_DEVICE_NUMBER
            dev_type, dev_num = log["storage_numbers"][handle]
            out_buf.DeviceType = dev_type
            out_buf.DeviceNumber = dev_num
            out_buf.PartitionNumber = 1
            return None

        state = {
            "GetLogicalDrives": lambda: 0,
            "GetDriveType": lambda _p: 0,
            "CreateFile": create_file,
            "DeviceIoControl": device_io_control,
            "CloseHandle": close_handle,
        }
        return self._load_msc_with_stubs(state), log, fail_handles

    def test_msc_path_normalization_handle_persistence_and_bytes_return(self):
        msc_mod, log, _ = self._make_msc_harness(read_payload=b"\x12\x00\x05SonyDSC\x00\xff")

        # Both '\\.\E:' (from _listLogicalDrives) and bare 'E:' normalize to '\\.\E:'
        drv_prefixed = msc_mod._MscDriver("\\\\.\\E:")
        drv_bare = msc_mod._MscDriver("E:")
        self.assertEqual(drv_prefixed.device, "\\\\.\\E:")
        self.assertEqual(drv_bare.device, "\\\\.\\E:")

        self.assertEqual(drv_prefixed.sendCommand(b"\x00\x00\x00\x00\x00\x00"), MSC_SENSE_OK)
        self.assertEqual(
            drv_prefixed.sendWriteCommand(b"\x2a\x00", b"1234"), MSC_SENSE_OK
        )
        status, data = drv_prefixed.sendReadCommand(b"\x12\x00\x00\x00\x0c\x00", 12)
        self.assertEqual(status, MSC_SENSE_OK)
        self.assertIs(type(data), bytes)
        self.assertEqual(data, b"\x12\x00\x05SonyDSC\x00\xff")

        # Exactly 1 CreateFile across 3 SCSI commands and 0 CloseHandle calls until close()
        self.assertEqual(len(log["create_paths"]), 1)
        self.assertEqual(log["create_paths"][0][1], "\\\\.\\E:")
        self.assertEqual(log["closed_handles"], [])

        drv_prefixed.close()
        self.assertEqual(log["closed_handles"], [101])
        # Idempotent second close and __del__
        drv_prefixed.close()
        drv_prefixed.__del__()
        self.assertEqual(log["closed_handles"], [101])

        # Verify __del__ closes handle when close() was not explicitly called
        drv_bare.sendCommand(b"\x00")
        self.assertEqual(log["create_paths"][1][1], "\\\\.\\E:")
        drv_bare.__del__()
        self.assertEqual(log["closed_handles"], [101, 102])

    def test_msc_stale_handle_close_and_reopen_retry(self):
        msc_mod, log, fail_handles = self._make_msc_harness()
        drv = msc_mod._MscDriver("\\\\.\\F:")

        # Command 1 opens handle 101
        self.assertEqual(drv.sendCommand(b"\x00"), MSC_SENSE_OK)
        self.assertEqual(drv._handle, 101)

        # Mark handle 101 stale -> Command 2 closes 101, opens 102, retries once and succeeds
        fail_handles.add(101)
        status, payload = drv.sendReadCommand(b"\x12", 16)
        self.assertEqual(status, MSC_SENSE_OK)
        self.assertEqual(payload, b"SONY_MSC_PAYLOAD")
        self.assertEqual(log["closed_handles"], [101])
        self.assertEqual(drv._handle, 102)

        # Command 3 reuses handle 102 without opening 103
        self.assertEqual(drv.sendCommand(b"\x00"), MSC_SENSE_OK)
        self.assertEqual(len(log["create_paths"]), 2)

        # Persistent failure: closes 102, retries once on 103, closes 103, raises
        log["always_fail_ioctl"] = True
        with self.assertRaises(OSError):
            drv.sendCommand(b"\x00")
        self.assertIsNone(drv._handle)
        self.assertEqual(log["closed_handles"], [101, 102, 103])

    def test_msc_vendor_prefilter_and_lazy_logical_drives(self):
        msc_mod, _log, _ = self._make_msc_harness()
        calls = {"logical_drives": 0, "storage_num": [], "children": []}

        usb_devs = [
            (1, ("USB\\VID_0781&PID_5583\\SanDisk", [])),
            (2, ("USB\\VID_0951&PID_1666\\Kingston", [])),
            (3, ("USB\\VID_054C&PID_0994\\SonyCamera", [])),
        ]
        disk_devs = [
            (10, ("DISK1", ["\\\\?\\disk_sandisk"])),
            (20, ("DISK2", ["\\\\?\\disk_kingston"])),
            (30, ("DISK3", ["\\\\?\\disk_sony"])),
        ]
        children_map = {1: [10], 2: [20], 3: [30]}
        storage_map = {
            "\\\\.\\D:": (7, 1),
            "\\\\.\\E:": (7, 3),
            "\\\\?\\disk_sandisk": (7, 1),
            "\\\\?\\disk_kingston": (7, 2),
            "\\\\?\\disk_sony": (7, 3),
        }

        def fake_list_device_class(guid=None):
            if guid is msc_mod.GUID_DEVINTERFACE_USB_DEVICE:
                return usb_devs
            if guid is msc_mod.GUID_DEVINTERFACE_DISK:
                return disk_devs
            return []

        def fake_list_children(inst):
            calls["children"].append(inst)
            return children_map.get(inst, [])

        def fake_logical_drives():
            calls["logical_drives"] += 1
            return ["\\\\.\\D:", "\\\\.\\E:"]

        def fake_get_storage_number(path):
            calls["storage_num"].append(path)
            return storage_map.get(path)

        with mock.patch.multiple(
            msc_mod,
            listDeviceClass=fake_list_device_class,
            listDeviceChildren=fake_list_children,
            _listLogicalDrives=fake_logical_drives,
            _getStorageNumber=fake_get_storage_number,
        ):
            # 1) Unmatched vendor -> zero _listLogicalDrives, zero _getStorageNumber, zero children walks
            none_found = list(msc_mod.MscContext().listDevices(0x1234))
            self.assertEqual(none_found, [])
            self.assertEqual(calls["logical_drives"], 0)
            self.assertEqual(calls["storage_num"], [])
            self.assertEqual(calls["children"], [])

            # 2) Sony vendor present WITHOUT disk child (e.g. MTP mode) -> still zero logical drive probes
            children_map[3] = [999]
            self.assertEqual(list(msc_mod.MscContext().listDevices(0x054C)), [])
            self.assertEqual(calls["logical_drives"], 0)
            self.assertEqual(calls["storage_num"], [])

            # 3) Sony MSC present alongside non-Sony disks -> only Sony disk & logical drives probed
            children_map[3] = [30]
            calls["children"].clear()
            found = list(msc_mod.MscContext().listDevices(0x054C))
            self.assertEqual(found, [UsbDeviceHandle("\\\\.\\E:", 0x054C, 0x0994)])
            self.assertEqual(calls["children"], [3])
            self.assertEqual(calls["logical_drives"], 1)
            self.assertEqual(
                calls["storage_num"], ["\\\\.\\D:", "\\\\.\\E:", "\\\\?\\disk_sony"]
            )

            # 4) Backward-compatible _listDevices() with vendor=None yields all mapped MSC drives
            all_devs = list(msc_mod._listDevices())
            self.assertEqual(
                all_devs,
                [
                    UsbDeviceHandle("\\\\.\\D:", 0x0781, 0x5583),
                    UsbDeviceHandle("\\\\.\\E:", 0x054C, 0x0994),
                ],
            )


class _ScriptedUsbTransfer:
    """Validates strict lockstep header+data framing over UsbSequenceTransfer."""

    def __init__(self, frame_handler):
        self._frame_handler = frame_handler
        self._expect_header = True
        self._last_master = None
        self._last_slave = None
        self.frames = []
        self.seq = UsbSequenceTransfer(self, 0xABCD)

    def sendSonyExtCommand(self, cmd, payload, response_len):
        assert cmd == 0xABCD
        hdr = UsbSequenceTransferHeader.unpack(payload)
        body = payload[UsbSequenceTransferHeader.size :]
        if self._expect_header:
            master = UsbSocketHeader.unpack(body)
            slave_status, slave_rx, slave_tx_bytes = self._frame_handler(
                len(self.frames), master
            )
            self._last_master = master
            self._last_slave = (slave_status, slave_rx, slave_tx_bytes)
            resp_body = UsbSocketHeader.pack(
                status=slave_status,
                rxSize=slave_rx,
                txSize=len(slave_tx_bytes),
            )
            self._expect_header = False
        else:
            master = self._last_master
            slave_status, slave_rx, slave_tx_bytes = self._last_slave
            rx_size = min(master.rxSize, len(slave_tx_bytes))
            tx_size = min(master.txSize, slave_rx)
            assert len(body) == tx_size
            assert response_len == UsbSequenceTransferHeader.size + rx_size
            resp_body = slave_tx_bytes[:rx_size]
            self.frames.append((master, body, resp_body, slave_status))
            self._expect_header = True
        return UsbSequenceTransferHeader.pack(sequence=hdr.sequence) + resp_body


class TestUsbTransferSocket(unittest.TestCase):
    def test_idle_wlist_adaptive_backoff_and_framing(self):
        select_calls = []

        class FakeConn:
            def __init__(self):
                self.sent = bytearray()
                self.closed = False
                self._reads = {2: b"ls\n"}

            def send(self, data):
                # Partial send on first chunk to verify rxBuf wlist=[conn] & timeout=0
                n = 3 if len(data) > 3 and len(self.sent) == 0 else len(data)
                self.sent.extend(data[:n])
                return n

            def recv(self, _bufsize):
                return self._reads.pop(len(select_calls) - 1, b"")

            def close(self):
                self.closed = True

        conn = FakeConn()

        def fake_select(rlist, wlist, xlist, timeout=None):
            idx = len(select_calls)
            select_calls.append((list(rlist), list(wlist), timeout))
            if idx == 2:
                return ([conn], [], [])
            if wlist:
                return ([], [conn], [])
            return ([], [], [])

        # Frame plan:
        # 0: idle -> timeout=0.0, sets idle_delay=0.005
        # 1: idle -> timeout=0.005, sets idle_delay=0.0075
        # 2: conn readable ('ls\n') -> timeout=0.0075, resets idle_delay=0.0, sends 'ls\n'
        # 3: camera sends 'out123' -> timeout=0.0, rxBuf='out123'
        # 4: partial conn.send (3 bytes), rxBuf='123' -> wlist=[conn], timeout=0.0
        # 5: finish conn.send (3 bytes), rxBuf=b'' -> wlist=[conn], timeout=0.0, idle -> 0.005
        # 6..9: 4 more idle frames -> timeouts 0.005, 0.0075, 0.01125, 0.016875 -> caps at 0.025
        # 10: idle at 0.025, slave sends USB_STATUS_EOF -> closes conn
        # 11: master sends USB_STATUS_EOF, slave sends USB_STATUS_EOF -> break
        def handler(frame_idx, _master):
            if frame_idx == 3:
                return (0, USB_SOCKET_BUFFER_SIZE, b"out123")
            if frame_idx >= 10:
                return (USB_STATUS_EOF, 0, b"")
            return (0, USB_SOCKET_BUFFER_SIZE, b"")

        harness = _ScriptedUsbTransfer(handler)
        with mock.patch("pmca.platform.backend.usb.transfer.select.select", side_effect=fake_select):
            with mock.patch("pmca.platform.backend.usb.transfer.time.sleep"):
                t = threading.Thread(target=usb_transfer_socket, args=(harness.seq, conn))
                t.start()
                t.join(timeout=2.0)
                self.assertFalse(t.is_alive())

        self.assertTrue(conn.closed)
        self.assertEqual(bytes(conn.sent), b"out123")
        self.assertEqual(harness.frames[2][1], b"ls\n")

        # Verify wlist is [] whenever rxBuf is empty, and [conn] only when rxBuf != b'' (selects 4 & 5)
        for idx, (_r, w, _to) in enumerate(select_calls):
            if idx in (4, 5):
                self.assertEqual(w, [conn], f"expected wlist=[conn] at select {idx}")
            else:
                self.assertEqual(w, [], f"expected wlist=[] at select {idx}")

        timeouts = [round(to, 6) for _, _, to in select_calls]
        self.assertEqual(
            timeouts,
            [0.0, 0.005, 0.0075, 0.0, 0.0, 0.0, 0.005, 0.0075, 0.01125, 0.016875, 0.025],
        )

    def test_keystroke_wakeup_over_real_socketpair(self):
        host_sock, client_sock = socket.socketpair()
        received_by_camera = threading.Event()
        keystroke_payload = []

        def handler(frame_idx, master):
            if master.txSize > 0:
                return (0, USB_SOCKET_BUFFER_SIZE, b"")
            if received_by_camera.is_set():
                return (USB_STATUS_EOF, 0, b"")
            return (0, USB_SOCKET_BUFFER_SIZE, b"")

        harness = _ScriptedUsbTransfer(handler)
        orig_send = harness.sendSonyExtCommand

        def tracking_send(cmd, payload, response_len):
            res = orig_send(cmd, payload, response_len)
            if harness._expect_header and harness.frames and harness.frames[-1][1]:
                keystroke_payload.append((time.perf_counter(), harness.frames[-1][1]))
                received_by_camera.set()
            return res

        harness.sendSonyExtCommand = tracking_send
        worker = threading.Thread(target=usb_transfer_socket, args=(harness.seq, host_sock))
        worker.start()
        try:
            # Allow loop to settle into 25ms max idle select backoff
            time.sleep(0.08)
            t0 = time.perf_counter()
            client_sock.sendall(b"pwd\n")
            self.assertTrue(received_by_camera.wait(timeout=1.0))
            wakeup_ms = (keystroke_payload[0][0] - t0) * 1000.0
            self.assertEqual(keystroke_payload[0][1], b"pwd\n")
            # Immediate kernel select wakeup (far faster than a blind 25ms sleep)
            self.assertLess(wakeup_ms, 15.0)
            client_sock.close()
            worker.join(timeout=2.0)
            self.assertFalse(worker.is_alive())
        finally:
            client_sock.close()
            host_sock.close()

    def test_closed_eof_wait_sleeps_instead_of_spinning(self):
        sleeps = []

        class ImmediateEofConn:
            def recv(self, _n):
                return b""

            def send(self, data):
                return len(data)

            def close(self):
                pass

        # Slave takes 5 frames after master EOF before acknowledging USB_STATUS_EOF
        def handler(frame_idx, _master):
            if frame_idx >= 5:
                return (USB_STATUS_EOF, 0, b"")
            return (0, USB_SOCKET_BUFFER_SIZE, b"")

        harness = _ScriptedUsbTransfer(handler)
        with mock.patch(
            "pmca.platform.backend.usb.transfer.select.select",
            side_effect=lambda r, w, x, t=0: (r, [], []),
        ):
            with mock.patch(
                "pmca.platform.backend.usb.transfer.time.sleep",
                side_effect=lambda d: sleeps.append(round(d, 6)),
            ):
                t = threading.Thread(
                    target=usb_transfer_socket, args=(harness.seq, ImmediateEofConn())
                )
                t.start()
                t.join(timeout=2.0)
                self.assertFalse(t.is_alive())

        self.assertEqual(sleeps, [0.005, 0.0075, 0.01125, 0.016875, 0.025])

    def test_bidirectional_multichunk_transfer_over_real_socketpair(self):
        host_sock, client_sock = socket.socketpair()
        tx_expected = bytes((i * 19) & 0xFF for i in range(USB_SOCKET_BUFFER_SIZE * 2 + 1234))
        rx_expected = bytes((i * 31) & 0xFF for i in range(USB_SOCKET_BUFFER_SIZE * 2 + 4321))
        camera_received = bytearray()
        rx_cursor = [0]

        def handler(_frame_idx, master):
            remaining_rx = rx_expected[rx_cursor[0] :]
            if not remaining_rx and len(camera_received) >= len(tx_expected):
                return (USB_STATUS_EOF, 0, b"")
            chunk = remaining_rx[:USB_SOCKET_BUFFER_SIZE]
            rx_cursor[0] += min(master.rxSize, len(chunk))
            return (0, USB_SOCKET_BUFFER_SIZE, chunk)

        harness = _ScriptedUsbTransfer(handler)
        orig_send = harness.sendSonyExtCommand

        def capture_send(cmd, payload, response_len):
            was_data = not harness._expect_header
            res = orig_send(cmd, payload, response_len)
            if was_data and harness.frames[-1][1]:
                camera_received.extend(harness.frames[-1][1])
            return res

        harness.sendSonyExtCommand = capture_send
        worker = threading.Thread(target=usb_transfer_socket, args=(harness.seq, host_sock))
        worker.start()

        client_received = bytearray()

        def writer():
            client_sock.sendall(tx_expected)

        w_thread = threading.Thread(target=writer)
        w_thread.start()
        try:
            while True:
                piece = client_sock.recv(65536)
                if not piece:
                    break
                client_received.extend(piece)
            w_thread.join(timeout=2.0)
            worker.join(timeout=2.0)
            self.assertFalse(worker.is_alive())
        finally:
            client_sock.close()
            host_sock.close()

        self.assertEqual(bytes(camera_received), tx_expected)
        self.assertEqual(bytes(client_received), rx_expected)


class TestInstallerAndSonyReceiveResponse(unittest.TestCase):
    def test_installer_ssl_eof_no_storm_sendall_and_idle_select(self):
        sleeps = []
        sendall_payloads = []
        fake_sock_instances = []

        class FakeSocket:
            def __init__(self, *_a, **_kw):
                self.connected_to = None
                self.closed = False
                self._chunks = [b"TLS_SERVER_HELLO", b""]
                fake_sock_instances.append(self)

            def connect(self, addr):
                self.connected_to = addr

            def send(self, _data):
                raise AssertionError("install() must use sock.sendall(), not sock.send()")

            def sendall(self, data):
                sendall_payloads.append(data)

            def recv(self, _n):
                return self._chunks.pop(0) if self._chunks else b""

            def close(self):
                self.closed = True

        class FakeInstallDev:
            def __init__(self):
                self.ssl_data = []
                self.ssl_ends = []
                self.ended = False
                self._queue = [
                    None,  # idle while sock is None -> time.sleep(0.02)
                    SslStartMessage(7, "example.appspot.com", 443),
                    SslSendDataMessage(7, b"CLIENT_HELLO" * 400),
                    None,  # sock readable during idle select -> immediately forwards TLS_SERVER_HELLO
                    None,  # sock hits EOF (b'') -> sends SslEnd ONCE, closes & clears sock
                    None,  # sock is now None -> sleeps 0.02s instead of sendSslEnd storm!
                    None,
                    SslEndMessage(7),  # camera acknowledges close after sock already None
                    RequestMessage(
                        b"POST /task/progress REST/1.0\r\nContent-type: application/json\r\n\r\n"
                        b'{"status": 1, "status text": "Installing", "percent": 50, "total size": 100}'
                    ),
                    RequestMessage(
                        b"POST /task/complete REST/1.0\r\nContent-type: application/json\r\n\r\n"
                        b'{"resultCode": 0, "message": "OK"}'
                    ),
                ]

            def emptyBuffer(self):
                pass

            def sendInit(self):
                pass

            def sendRequest(self, _req):
                return (
                    b"REST/1.0 200 OK\r\nContent-type: application/json\r\n\r\n"
                    b'{"resultCode": 0, "message": "started"}'
                )

            def receive(self):
                return self._queue.pop(0)

            def sendSslData(self, conn_id, data):
                self.ssl_data.append((conn_id, data))

            def sendSslEnd(self, conn_id):
                self.ssl_ends.append(conn_id)

            def sendEnd(self):
                self.ended = True

        dev = FakeInstallDev()
        statuses = []

        def fake_select(rlist, _w, _x, timeout=0):
            s = rlist[0]
            # Trigger readable during the 0.02s wait (and EOF on next check)
            if timeout == 0.02 and s._chunks:
                return ([s], [], [])
            return ([], [], [])

        with mock.patch("pmca.installer.socket.socket", FakeSocket):
            with mock.patch("pmca.installer.select.select", side_effect=fake_select):
                with mock.patch("pmca.installer.time.sleep", side_effect=sleeps.append):
                    result = installer_install(
                        dev, "127.0.0.1", 8443, b"[XPD]", statusFunc=statuses.append
                    )

        self.assertEqual(result.code, 0)
        self.assertTrue(dev.ended)
        self.assertEqual(sendall_payloads, [b"CLIENT_HELLO" * 400])
        self.assertEqual(dev.ssl_data, [(7, b"TLS_SERVER_HELLO")])
        # Crucial: sendSslEnd called EXACTLY ONCE on TCP EOF, zero storm
        self.assertEqual(dev.ssl_ends, [7])
        self.assertTrue(fake_sock_instances[0].closed)
        self.assertEqual(len(statuses), 1)
        self.assertEqual(statuses[0].percent, 50)
        self.assertEqual(sleeps, [0.02, 0.02, 0.02])

    def test_sony_receive_response_sleeps_only_on_none(self):
        class DummySonyDev:
            _receiveResponse = SonyAppInstallCamera._receiveResponse

            def __init__(self, items):
                self._items = list(items)

            def receive(self):
                return self._items.pop(0)

        sleeps = []
        with mock.patch("time.sleep", side_effect=sleeps.append):
            # Immediate response -> 0 sleeps
            fast_dev = DummySonyDev([ResponseMessage(b"ok")])
            self.assertEqual(fast_dev._receiveResponse(ResponseMessage).data, b"ok")
            self.assertEqual(sleeps, [])

            # 3 None polls -> 3 x 0.01s sleeps
            delayed_dev = DummySonyDev([None, None, None, InitResponseMessage([("REST", 1)])])
            res = delayed_dev._receiveResponse(InitResponseMessage)
            self.assertEqual(res.protocols, [("REST", 1)])
            self.assertEqual(sleeps, [0.01, 0.01, 0.01])

            # Wrong response type still raises
            bad_dev = DummySonyDev([ResponseMessage(b"unexpected")])
            with self.assertRaisesRegex(Exception, "Wrong response"):
                bad_dev._receiveResponse(InitResponseMessage)


class TestApkManifestCacheAndInstallSlotDiscovery(unittest.TestCase):
    def _build_apk_bytes(self, pkg="com.sony.testapp"):
        manifest_xml = (
            f'<?xml version="1.0" encoding="utf-8"?>'
            f'<manifest xmlns:android="http://schemas.android.com/apk/res/android" '
            f'package="{pkg}" android:versionCode="42" android:versionName="2.1.0">'
            f'<uses-sdk android:minSdkVersion="10"/></manifest>'
        ).encode("utf-8")
        buf = io.BytesIO()
        with ZipFile(buf, "w") as zf:
            zf.writestr("AndroidManifest.xml", manifest_xml)
            zf.writestr("META-INF/CERT.RSA", b"\x30\x82\x01\x0aSONYCERT")
        buf.seek(0)
        return buf

    def test_apk_parser_caches_manifest(self):
        apk_buf = self._build_apk_bytes()
        parser = ApkParser(apk_buf)
        with mock.patch.object(parser._file, "read", wraps=parser._file.read) as spy_read:
            self.assertEqual(parser.getPackageName(), "com.sony.testapp")
            self.assertEqual(parser.getVersionCode(), 42)
            self.assertEqual(parser.getVersionName(), "2.1.0")
            self.assertEqual(parser.getMinSdkVersion(), 10)
            manifest_reads = [
                c for c in spy_read.call_args_list if c.args and c.args[0] == "AndroidManifest.xml"
            ]
            self.assertEqual(len(manifest_reads), 1)

    def _make_fake_android_backend(self, data_dir, packages_xml_bytes, existing_files):
        files = dict(existing_files)
        files[data_dir + "/system/packages.xml"] = packages_xml_bytes
        read_calls = []
        written = {}

        class FakeBackend:
            def mountAndroidData(self):
                return data_dir

            def readFile(self, path, out_stream):
                read_calls.append(path)
                if path not in files:
                    raise FileNotFoundError(path)
                out_stream.write(files[path])

            def writeFile(self, path, in_stream):
                written[path] = in_stream.read()
                files[path] = written[path]

            def unmountAndroidData(self, commit_backup):
                self.commit_backup = commit_backup

        return FakeBackend(), read_calls, written

    def _packages_xml(self, entries):
        parts = ['<?xml version="1.0" encoding="utf-8"?><packages>']
        for idx, (pkg, code_path) in enumerate(entries, start=1):
            parts.append(
                f'<package name="{pkg}" codePath="{code_path}" version="1">'
                f'<sigs count="1"><cert index="{idx}" key="deadbeef"/></sigs></package>'
            )
        parts.append("</packages>")
        return "".join(parts).encode("utf-8")

    def test_install_apk_contiguous_gaps_orphan_and_malformed_xml(self):
        # 1) Contiguous app-0..app-9 -> only probes app-10.apk once!
        entries = [(f"com.app.{i}", f"/data/app/app-{i}.apk") for i in range(10)]
        existing = {f"/data/app/app-{i}.apk": b"OLD_APK" for i in range(10)}
        backend, reads, written = self._make_fake_android_backend(
            "/data", self._packages_xml(entries), existing
        )
        AndroidInterface(backend).installApk(self._build_apk_bytes("com.new.app"))
        self.assertEqual(reads, ["/data/system/packages.xml", "/data/app/app-10.apk"])
        self.assertIn("/data/app/app-10.apk", written)

        # 2) Gap at index 2 (occupied {0, 1, 3}) with trailing-slash dataDir '/data/' -> selects app-2.apk
        gap_entries = [
            ("com.a", "/data/app/app-0.apk"),
            ("com.b", "/data/app/app-1.apk"),
            ("com.d", "/data/app/app-3.apk"),
        ]
        gap_files = {
            "/data//app/app-0.apk": b"A",
            "/data//app/app-1.apk": b"B",
            "/data//app/app-3.apk": b"D",
        }
        backend2, reads2, written2 = self._make_fake_android_backend(
            "/data/", self._packages_xml(gap_entries), gap_files
        )
        AndroidInterface(backend2).installApk(self._build_apk_bytes("com.gap.app"))
        self.assertEqual(reads2, ["/data//system/packages.xml", "/data//app/app-2.apk"])
        self.assertIn("/data//app/app-2.apk", written2)

        # 3) Untracked orphan APK at gap index 2 -> probes app-2 (exists!), skips occupied 3, writes app-4!
        orphan_files = {
            "/data/app/app-0.apk": b"A",
            "/data/app/app-1.apk": b"B",
            "/data/app/app-2.apk": b"ORPHAN_MUST_NOT_OVERWRITE",
            "/data/app/app-3.apk": b"D",
        }
        backend3, reads3, written3 = self._make_fake_android_backend(
            "/data", self._packages_xml(gap_entries), orphan_files
        )
        AndroidInterface(backend3).installApk(self._build_apk_bytes("com.safe.app"))
        self.assertEqual(
            reads3,
            ["/data/system/packages.xml", "/data/app/app-2.apk", "/data/app/app-4.apk"],
        )
        self.assertNotIn("/data/app/app-2.apk", written3)
        self.assertIn("/data/app/app-4.apk", written3)

        # 4) Malformed packages.xml fallback -> probes from app-0 upward without crashing
        backend4, reads4, written4 = self._make_fake_android_backend(
            "/data",
            b"<packages><package broken",
            {"/data/app/app-0.apk": b"EXISTING_0"},
        )
        AndroidInterface(backend4).installApk(self._build_apk_bytes("com.fallback.app"))
        self.assertEqual(
            reads4,
            ["/data/system/packages.xml", "/data/app/app-0.apk", "/data/app/app-1.apk"],
        )
        self.assertIn("/data/app/app-1.apk", written4)


def _build_synthetic_backup(revision=4, subsystems=None, corrupt_mode=None):
    """Constructs a valid or intentionally corrupted Backup.bin image."""
    prop_entry_cls = PropertyTableEntryV4 if revision >= 4 else PropertyTableEntryV2
    if subsystems is None:
        subsystems = [
            [
                # (attr, kind, data, max_size, reset_data)
                (0x01, "inline", b"\x11\x22\x33\x44", 4, None),
                None,  # 0xffffffff empty slot
                (0x04, "inline", b"ABCD", 4, b"RST!"),  # attr & 0x74 -> resetData
                (0x20, "oversize", bytes(i & 0xFF for i in range(300)), 300, bytes(300)),
            ],
            [
                (0x50, "variable", b"hello", 12, b"world"),
                (0x80, "variable", b"var_no_rst", 16, None),
            ],
        ]

    sub_entries = []
    prop_specs = []
    for sub_props in subsystems:
        sub_entries.append((len(sub_props), len(prop_specs)))
        prop_specs.extend(sub_props)

    sub_offset = BackupHeader.size
    prop_offset = sub_offset + len(sub_entries) * SubsystemTableEntry.size
    data_offset = (prop_offset + len(prop_specs) * prop_entry_cls.size + 15) & ~15

    data_blob = bytearray()
    prop_blobs = []
    for spec in prop_specs:
        if spec is None:
            prop_blobs.append(prop_entry_cls.pack(attr=0, ptr=0xFFFFFFFF))
            continue
        attr, kind, payload, max_size, reset_data = spec
        cur_off = data_offset + len(data_blob)
        if kind == "inline":
            size_tag = len(payload)
            data_blob.extend(payload)
            if attr & 0x74:
                data_blob.extend(reset_data)
        elif kind == "oversize":
            size_tag = 0xFF
            data_blob.extend(OversizeProperty.pack(size=len(payload)))
            data_blob.extend(payload)
            if attr & 0x74:
                data_blob.extend(reset_data)
        elif kind == "variable":
            size_tag = 0x00
            data_blob.extend(VariableSizeProperty.pack(size=len(payload), maxSize=max_size))
            data_blob.extend(payload.ljust(max_size, b"\x00"))
            if attr & 0x74:
                data_blob.extend(reset_data)
        else:
            raise ValueError(kind)

        ptr = (size_tag << 24) | cur_off
        prop_blobs.append(prop_entry_cls.pack(attr=attr, ptr=ptr))

    if corrupt_mode == "invalid_subsystem":
        sub_entries[1] = (sub_entries[1][0] + 10, sub_entries[1][1])
    elif corrupt_mode == "invalid_offset":
        prop_blobs[0] = prop_entry_cls.pack(attr=1, ptr=(4 << 24) | (data_offset - 4))
    elif corrupt_mode == "invalid_size_bounds":
        bad_off = data_offset + len(data_blob) - 2
        prop_blobs[0] = prop_entry_cls.pack(attr=1, ptr=(8 << 24) | bad_off)
    elif corrupt_mode == "invalid_var_gt_max":
        bad_off = data_offset + len(data_blob)
        data_blob.extend(VariableSizeProperty.pack(size=12, maxSize=8))
        data_blob.extend(b"\x00" * 12)
        prop_blobs[0] = prop_entry_cls.pack(attr=1, ptr=(0 << 24) | bad_off)
    elif corrupt_mode == "invalid_oversize_hdr_eof":
        bad_off = data_offset + len(data_blob) - 1
        prop_blobs[0] = prop_entry_cls.pack(attr=1, ptr=(0xFF << 24) | bad_off)

    sub_bytes = b"".join(
        SubsystemTableEntry.pack(numProperties=n, ptr=p) for n, p in sub_entries
    )
    prop_bytes = b"".join(prop_blobs)
    pad_before_data = b"\x00" * (data_offset - prop_offset - len(prop_bytes))

    rev_bytes = f"BK{revision}\0".encode("latin1")
    hdr_zero = BackupHeader.pack(
        magic=0x12345678,
        cookie=1,
        writeComp=1,
        revision=rev_bytes,
        numSubsystems=len(sub_entries),
        numProperties=len(prop_specs),
        dataOffset=data_offset,
        dataSize=len(data_blob),
        checksum=0,
        id1=1,
        version=b"2.03".ljust(0x20, b"\x00"),
        region=b"OVERSEAS".ljust(0x20, b"\x00"),
    )
    full = bytearray(hdr_zero + sub_bytes + prop_bytes + pad_before_data + data_blob)
    checksum = sum(full[:0x20]) + sum(full[0x24:])
    full[0x20:0x24] = struct.pack("<I", checksum)
    return io.BytesIO(bytes(full))


class TestBackupAndHexDumpAndStruct(unittest.TestCase):
    def _reference_list_properties(self, bf):
        result = []
        for i in range(bf.header.numSubsystems):
            for j in range(bf._readSubsystemTable(i).numProperties):
                prop_id = (i << 16) | j
                p = bf._readPropertyTable(prop_id)
                if p.ptr != 0xFFFFFFFF:
                    result.append((prop_id, bf.getProperty(prop_id)))
        return result

    def test_backup_list_properties_v2_and_v4_parity_and_single_read(self):
        for rev in (2, 4):
            raw_stream = _build_synthetic_backup(revision=rev)
            bf = BackupFile(raw_stream)
            expected = self._reference_list_properties(bf)

            with mock.patch.object(bf.file, "read", wraps=bf.file.read) as spy_read:
                actual = list(bf.listProperties())
                self.assertEqual(spy_read.call_count, 1)

            self.assertEqual(actual, expected)
            self.assertEqual(len(actual), 5)
            # Check resetData populated only when attr & 0x74
            self.assertIsNone(actual[0][1].resetData)
            self.assertEqual(actual[1][1], BackupProperty(0x04, b"ABCD", b"RST!"))
            self.assertEqual(len(actual[2][1].data), 300)
            self.assertEqual(actual[3][1], BackupProperty(0x50, b"hello", b"world"))
            self.assertEqual(actual[4][1], BackupProperty(0x80, b"var_no_rst", None))

    def test_backup_list_properties_corrupt_validation_parity(self):
        cases = [
            ("invalid_subsystem", "Invalid subsystem"),
            ("invalid_offset", "Invalid offset"),
            ("invalid_size_bounds", "Invalid size"),
            ("invalid_var_gt_max", "Invalid size"),
            ("invalid_oversize_hdr_eof", "Invalid size"),
        ]
        for mode, expected_msg in cases:
            bf = BackupFile(_build_synthetic_backup(revision=4, corrupt_mode=mode))
            with self.assertRaisesRegex(Exception, expected_msg):
                list(bf.listProperties())

        # Truncated underlying stream after __init__ -> Invalid size
        stream = _build_synthetic_backup(revision=4)
        bf_trunc = BackupFile(stream)
        bf_trunc.file = io.BytesIO(stream.getvalue()[: bf_trunc.size - 5])
        with self.assertRaisesRegex(Exception, "Invalid size"):
            list(bf_trunc.listProperties())

    def test_print_hex_dump_byte_identical_all_256_bytes(self):
        samples = [
            b"",
            b"\x00",
            b"A Bay Cine !~ \x20\x21\x7e\x7f",
            bytes(range(256)),
            bytes(range(31)),
            bytes(range(33)),
        ]
        for sample in samples:
            for n in (8, 16):
                for indent in (0, 2, 4):
                    expected = _ref_print_hex_dump(sample, n=n, indent=indent)
                    for variant in (sample, bytearray(sample), memoryview(sample)):
                        buf = io.StringIO()
                        with redirect_stdout(buf):
                            printHexDump(variant, n=n, indent=indent)
                        self.assertEqual(buf.getvalue(), expected)

    def test_struct_precompiled_zero_copy_and_short_reads(self):
        st = Struct(
            "Sample",
            [
                ("magic", Struct.INT32),
                ("pad", 2),
                ("tag", Struct.STR % 4),
                ("flag", Struct.INT16),
            ],
            byteorder=Struct.BIG_ENDIAN,
        )
        self.assertIsInstance(st._struct, struct.Struct)
        self.assertEqual(st.size, 12)

        packed = st.pack(magic=0xCAFEBABE, tag=b"SONY", flag=0x1234)
        padded_buf = b"\xff\xff\xff" + packed + b"\xee"

        expected = st.tuple(magic=0xCAFEBABE, tag=b"SONY", flag=0x1234)
        self.assertEqual(st.unpack(packed), expected)
        self.assertEqual(st.unpack(padded_buf, 3), expected)
        self.assertEqual(st.unpack(bytearray(padded_buf), 3), expected)
        self.assertEqual(st.unpack(memoryview(padded_buf), 3), expected)
        self.assertEqual(st.unpack(io.BytesIO(padded_buf), 3), expected)

        # Short reads and negative offsets return None cleanly
        self.assertIsNone(st.unpack(packed[:11]))
        self.assertIsNone(st.unpack(padded_buf, len(padded_buf) - 5))
        self.assertIsNone(st.unpack(padded_buf, 999))
        self.assertIsNone(st.unpack(padded_buf, -1))
        self.assertIsNone(st.unpack(padded_buf, -100))
        self.assertIsNone(st.unpack(io.BytesIO(packed[:5]), 0))


class TestGenericMtpAndQemuDrivers(unittest.TestCase):
    def _make_mtp_driver(self, read_chunks):
        chunks = list(read_chunks)

        class FakeEp:
            def __init__(self, addr):
                self.bmAttributes = 2  # BULK
                self.bEndpointAddress = addr

        class FakeBackend:
            def getEndpoints(self):
                return [FakeEp(0x81), FakeEp(0x02)]

            def read(self, _ep, _length, _timeout=None):
                return chunks.pop(0) if chunks else b""

            def write(self, _ep, _data):
                pass

        return MtpDriver(FakeBackend())

    def test_mtp_read_ptp_empty_drop_guard_and_multichunk_join(self):
        # 64 consecutive empty reads -> raises GenericUsbException
        drv_drop = self._make_mtp_driver([b""] * 70)
        with self.assertRaisesRegex(GenericUsbException, "Unexpected empty PTP USB read"):
            drv_drop._readPtp()

        # 63 empty reads followed by valid packet -> succeeds
        pkt = PtpHeader.pack(size=PtpHeader.size + 6, type=2, code=0x1001, transaction=9) + b"ABCDEF"
        drv_ok = self._make_mtp_driver([b""] * 63 + [pkt])
        self.assertEqual(drv_ok._readPtp(), (2, 0x1001, 9, b"ABCDEF"))

        # Multi-chunk > 512 B payload joined cleanly
        big_payload = bytes((i * 7) & 0xFF for i in range(2048))
        full_container = (
            PtpHeader.pack(
                size=PtpHeader.size + len(big_payload),
                type=2,
                code=0x9801,
                transaction=42,
            )
            + big_payload
        )
        pieces = [full_container[i : i + 512] for i in range(0, len(full_container), 512)]
        drv_multi = self._make_mtp_driver(pieces)
        self.assertEqual(drv_multi._readPtp(), (2, 0x9801, 42, big_payload))

        # Dropped endpoint mid-payload -> raises GenericUsbException after 64 empty reads
        drv_mid_drop = self._make_mtp_driver([pieces[0]] + [b""] * 64)
        with self.assertRaisesRegex(GenericUsbException, "Unexpected empty PTP USB read"):
            drv_mid_drop._readPtp()

    def test_qemu_req_no_sleep_first_try_retry_backoff_and_multichunk(self):
        class ScriptedQemuSocket:
            def __init__(self, responses):
                self.sent = []
                self._recv_queue = bytearray()
                for hdr_len, body in responses:
                    self._recv_queue.extend(
                        qemu_driver.TcpUsbHeader.pack(flags=0, ep=0, length=hdr_len)
                    )
                    if body:
                        self._recv_queue.extend(body)

            def sendall(self, data):
                self.sent.append(bytes(data))

            def recv(self, n):
                out = bytes(self._recv_queue[:n])
                del self._recv_queue[:n]
                return out

        sleeps = []
        with mock.patch("pmca.usb.driver.generic.qemu.time.sleep", side_effect=sleeps.append):
            # 1) Immediate multi-chunk DIR_IN read -> 0 sleeps!
            sock_in = ScriptedQemuSocket([(4, b"SONY"), (6, b"CAMERA")])
            backend_in = qemu_driver.UsbBackend(sock_in)
            data = backend_in.read(0x81, 10)
            self.assertEqual(data, b"SONYCAMERA")
            self.assertEqual(sleeps, [])

            # 2) Multi-chunk DIR_OUT write with 2 NAK retries on second chunk -> 2 sleeps of 0.01s
            sock_out = ScriptedQemuSocket(
                [
                    (5, b""),
                    (0x80000001, b""),
                    (0x80000001, b""),
                    (4, b""),
                ]
            )
            backend_out = qemu_driver.UsbBackend(sock_out)
            self.assertEqual(backend_out.write(0x02, b"123456789"), b"")
            self.assertEqual(sleeps, [0.01, 0.01])
            # Verify memoryview slicing sent full '123456789' first, then remaining '6789'
            payload_sends = [s for s in sock_out.sent if len(s) != qemu_driver.TcpUsbHeader.size]
            self.assertEqual(payload_sends, [b"123456789", b"6789", b"6789", b"6789"])

            # 3) USB_RET_STALL raises GenericUsbException immediately with 0 sleeps
            sleeps.clear()
            sock_stall = ScriptedQemuSocket([(qemu_driver.USB_RET_STALL, b"")])
            with self.assertRaises(GenericUsbException):
                qemu_driver.UsbBackend(sock_stall).read(0x81, 4)
            self.assertEqual(sleeps, [])

            # 4) Zero-length control packet (outData=b'') & 100 NAK timeout after 99 sleeps
            sock_zero = ScriptedQemuSocket([(0, b"")])
            self.assertEqual(
                qemu_driver.UsbBackend(sock_zero)._req(0, flags=qemu_driver.UsbBackend.FLAG_RESET),
                b"",
            )
            self.assertEqual(sleeps, [])

            sock_timeout = ScriptedQemuSocket([(0x80000001, b"")] * 100)
            with self.assertRaisesRegex(Exception, "USB timeout"):
                qemu_driver.UsbBackend(sock_timeout).read(0x81, 4)
            self.assertEqual(len(sleeps), 99)


if __name__ == "__main__":
    unittest.main()
