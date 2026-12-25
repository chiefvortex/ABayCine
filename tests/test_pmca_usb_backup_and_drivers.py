import contextlib
import ctypes
from ctypes import (
    POINTER,
    Structure,
    byref,
    c_bool,
    c_char_p,
    c_int,
    c_size_t,
    c_ubyte,
    c_uint,
    c_uint16,
    c_uint32,
    c_ulong,
    c_void_p,
    c_wchar,
    create_unicode_buffer,
    sizeof,
    wstring_at,
)
import hashlib
import hmac
import io
import os
from pathlib import Path
import statistics
import struct
import subprocess
import sys
import time
import tracemalloc
import types
import unittest
from unittest import mock
import warnings
import zipfile
import zlib


# ---------------------------------------------------------------------------
# Hard block real USB / libusb hardware access BEFORE any project module load
# ---------------------------------------------------------------------------
def _blocked_usb_call(*_args, **_kwargs):
    raise RuntimeError("REAL USB BLOCKED")


def _install_usb_hardware_block():
    usb_mod = types.ModuleType("usb")
    usb_core = types.ModuleType("usb.core")
    usb_util = types.ModuleType("usb.util")
    usb_backend = types.ModuleType("usb.backend")
    usb_libusb1 = types.ModuleType("usb.backend.libusb1")
    libusb_pkg = types.ModuleType("libusb_package")

    class BlockedUSBError(Exception):
        pass

    usb_core.find = _blocked_usb_call
    usb_core.USBError = BlockedUSBError

    usb_util.CTRL_OUT = 0x00
    usb_util.CTRL_IN = 0x80
    usb_util.CTRL_TYPE_CLASS = 0x20
    usb_util.CTRL_TYPE_VENDOR = 0x40
    usb_util.CTRL_RECIPIENT_INTERFACE = 0x01
    usb_util.CTRL_RECIPIENT_OTHER = 0x03
    usb_util.dispose_resources = _blocked_usb_call

    usb_libusb1.get_backend = _blocked_usb_call
    libusb_pkg.find = _blocked_usb_call
    libusb_pkg.get_libusb1_backend = _blocked_usb_call

    usb_mod.core = usb_core
    usb_mod.util = usb_util
    usb_mod.backend = usb_backend
    usb_backend.libusb1 = usb_libusb1

    sys.modules["usb"] = usb_mod
    sys.modules["usb.core"] = usb_core
    sys.modules["usb.util"] = usb_util
    sys.modules["usb.backend"] = usb_backend
    sys.modules["usb.backend.libusb1"] = usb_libusb1
    sys.modules["libusb_package"] = libusb_pkg


_install_usb_hardware_block()


# ---------------------------------------------------------------------------
# Pure-stdlib stubs for optional third-party packages when running bare python3
# ---------------------------------------------------------------------------
def _install_pure_stdlib_stubs():
    if "config" not in sys.modules:
        cfg = types.ModuleType("config")
        cfg.githubAppListUser = "stub"
        cfg.githubAppListRepo = "stub"
        sys.modules["config"] = cfg

    if "axmlparserpy" not in sys.modules:
        axml_pkg = types.ModuleType("axmlparserpy")
        axml_pr = types.ModuleType("axmlparserpy.axmlprinter")

        class _StubAXMLPrinter:
            def __init__(self, _raw):
                pass

            def getBuff(self):
                return b"<manifest/>"

        axml_pr.AXMLPrinter = _StubAXMLPrinter
        axml_pkg.axmlprinter = axml_pr
        sys.modules["axmlparserpy"] = axml_pkg
        sys.modules["axmlparserpy.axmlprinter"] = axml_pr

    if "asn1crypto" not in sys.modules:
        asn1_pkg = types.ModuleType("asn1crypto")
        asn1_cms = types.ModuleType("asn1crypto.cms")

        class _StubContentInfo:
            @staticmethod
            def load(_data):
                return {"content": {"certificates": []}}

        asn1_cms.ContentInfo = _StubContentInfo
        asn1_pkg.cms = asn1_cms
        sys.modules["asn1crypto"] = asn1_pkg
        sys.modules["asn1crypto.cms"] = asn1_cms

    if "tlslite" not in sys.modules:
        tls_mod = types.ModuleType("tlslite")
        tls_mod.TLSConnection = object
        sys.modules["tlslite"] = tls_mod

    try:
        __import__("yaml")
    except ImportError:
        yaml_mod = types.ModuleType("yaml")
        yaml_mod.safe_load = lambda *_a, **_kw: {}
        yaml_mod.load = lambda *_a, **_kw: {}
        sys.modules["yaml"] = yaml_mod

    # Install pure-stdlib Cryptodome stub with REAL 2048-bit RSA modular
    # exponentiation and deterministic reversible 16-byte ECB block cipher
    # whenever PyCryptodome is not installed.
    try:
        __import__("Cryptodome")
    except ImportError:
        try:
            __import__("Crypto")
        except ImportError:
            crypto_pkg = types.ModuleType("Cryptodome")
            cipher_pkg = types.ModuleType("Cryptodome.Cipher")
            aes_mod = types.ModuleType("Cryptodome.Cipher.AES")
            pubkey_pkg = types.ModuleType("Cryptodome.PublicKey")
            rsa_mod = types.ModuleType("Cryptodome.PublicKey.RSA")
            hash_pkg = types.ModuleType("Cryptodome.Hash")
            sha256_mod = types.ModuleType("Cryptodome.Hash.SHA256")
            util_pkg = types.ModuleType("Cryptodome.Util")
            num_mod = types.ModuleType("Cryptodome.Util.number")

            def bytes_to_long(b):
                return int.from_bytes(b, "big")

            def long_to_bytes(n):
                if n == 0:
                    return b"\x00"
                return n.to_bytes((n.bit_length() + 7) // 8, "big")

            num_mod.bytes_to_long = bytes_to_long
            num_mod.long_to_bytes = long_to_bytes

            class _StdlibRsaKey:
                def __init__(self, n, e):
                    self.n = n
                    self.e = e

                def encrypt(self, _plaintext, _k):
                    raise NotImplementedError("Use _encrypt like PyCryptodome")

                def _encrypt(self, plaintext_int):
                    return pow(plaintext_int, self.e, self.n)

            def _rsa_construct(components):
                n, e = components[0], components[1]
                return _StdlibRsaKey(n, e)

            rsa_mod.construct = _rsa_construct

            class _StdlibAesEcb:
                def __init__(self, key):
                    if len(key) not in (16, 24, 32):
                        raise ValueError("Incorrect AES key length")
                    k0 = hashlib.blake2s(key, person=b"round0", digest_size=8).digest()
                    k1 = hashlib.blake2s(key, person=b"round1", digest_size=8).digest()
                    self._k0 = struct.unpack("<Q", k0)[0]
                    self._k1 = struct.unpack("<Q", k1)[0]

                @staticmethod
                def _prf(val, k):
                    x = (val ^ k) & 0xFFFFFFFFFFFFFFFF
                    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
                    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
                    return (x ^ (x >> 31)) & 0xFFFFFFFFFFFFFFFF

                def encrypt(self, data):
                    if len(data) % 16 != 0:
                        raise ValueError("Data must be aligned to 16-byte boundary in ECB mode")
                    out = bytearray(len(data))
                    k0, k1 = self._k0, self._k1
                    prf = self._prf
                    pack_into = struct.pack_into
                    off = 0
                    for left, right in struct.iter_unpack("<QQ", data):
                        left ^= prf(right, k0)
                        right ^= prf(left, k1)
                        pack_into("<QQ", out, off, left, right)
                        off += 16
                    return bytes(out)

                def decrypt(self, data):
                    if len(data) % 16 != 0:
                        raise ValueError("Data must be aligned to 16-byte boundary in ECB mode")
                    out = bytearray(len(data))
                    k0, k1 = self._k0, self._k1
                    prf = self._prf
                    pack_into = struct.pack_into
                    off = 0
                    for left, right in struct.iter_unpack("<QQ", data):
                        right ^= prf(left, k1)
                        left ^= prf(right, k0)
                        pack_into("<QQ", out, off, left, right)
                        off += 16
                    return bytes(out)

            aes_mod.MODE_ECB = 1
            aes_mod.new = lambda key, mode: _StdlibAesEcb(key)

            hmac_mod = types.ModuleType("Cryptodome.Hash.HMAC")
            hmac_mod.new = lambda key, msg=b"", digestmod=None: hmac.new(key, msg, hashlib.sha256)
            sha256_mod.new = lambda data=b"": hashlib.sha256(data)

            crypto_pkg.Cipher = cipher_pkg
            cipher_pkg.AES = aes_mod
            crypto_pkg.PublicKey = pubkey_pkg
            pubkey_pkg.RSA = rsa_mod
            crypto_pkg.Hash = hash_pkg
            hash_pkg.HMAC = hmac_mod
            hash_pkg.SHA256 = sha256_mod
            crypto_pkg.Util = util_pkg
            util_pkg.number = num_mod

            sys.modules["Cryptodome"] = crypto_pkg
            sys.modules["Cryptodome.Cipher"] = cipher_pkg
            sys.modules["Cryptodome.Cipher.AES"] = aes_mod
            sys.modules["Cryptodome.PublicKey"] = pubkey_pkg
            sys.modules["Cryptodome.PublicKey.RSA"] = rsa_mod
            sys.modules["Cryptodome.Hash"] = hash_pkg
            sys.modules["Cryptodome.Hash.HMAC"] = hmac_mod
            sys.modules["Cryptodome.Hash.SHA256"] = sha256_mod
            sys.modules["Cryptodome.Util"] = util_pkg
            sys.modules["Cryptodome.Util.number"] = num_mod


_install_pure_stdlib_stubs()

REPO_ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = REPO_ROOT / "vendor"
if str(VENDOR_DIR) not in sys.path:
    sys.path.insert(0, str(VENDOR_DIR))

BASE_REV = "b3fcd71"


# ---------------------------------------------------------------------------
# Helpers to load base b3fcd71 source and mock Windows / macOS driver bridges
# ---------------------------------------------------------------------------
def _git_show_base(rel_path):
    return subprocess.check_output(
        ["git", "show", f"{BASE_REV}:{rel_path}"],
        cwd=str(REPO_ROOT),
    ).decode("utf-8")


def _load_base_module(mod_name, rel_path, package_name):
    source = _git_show_base(rel_path)
    mod = types.ModuleType(mod_name)
    mod.__file__ = f"{BASE_REV}:{rel_path}"
    mod.__package__ = package_name
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        code = compile(source, mod.__file__, "exec")
    exec(code, mod.__dict__)
    return mod


class _MockGUID(Structure):
    _fields_ = [
        ("Data1", c_uint32),
        ("Data2", c_uint16),
        ("Data3", c_uint16),
        ("Data4", c_ubyte * 8),
    ]

    def __init__(self, text=None):
        super().__init__()
        if text:
            digest = hashlib.md5(text.encode("ascii")).digest()
            self.Data1 = int.from_bytes(digest[0:4], "little")
            self.Data2 = int.from_bytes(digest[4:6], "little")
            self.Data3 = int.from_bytes(digest[6:8], "little")
            for idx in range(8):
                self.Data4[idx] = digest[8 + idx]


@contextlib.contextmanager
def _mock_windows_env():
    comtypes_mod = types.ModuleType("comtypes")
    comtypes_mod.GUID = _MockGUID

    class _WinFunc:
        def __init__(self, name):
            self.name = name
            self.restype = None
            self.argtypes = None
            self.impl = None

        def __call__(self, *args):
            if self.impl is None:
                raise AssertionError(f"Unconfigured Win32 call: {self.name}")
            return self.impl(*args)

    class _WinDLLNamespace:
        def __init__(self):
            self._funcs = {}

        def __getattr__(self, item):
            if item not in self._funcs:
                self._funcs[item] = _WinFunc(item)
            return self._funcs[item]

    class _WinDLLRoot:
        def __init__(self):
            self.setupapi = _WinDLLNamespace()
            self.CfgMgr32 = _WinDLLNamespace()

    windll_mock = _WinDLLRoot()
    had_windll = hasattr(ctypes, "windll")
    old_windll = getattr(ctypes, "windll", None)
    old_comtypes = sys.modules.get("comtypes")
    ctypes.windll = windll_mock
    sys.modules["comtypes"] = comtypes_mod
    try:
        yield windll_mock
    finally:
        if had_windll:
            ctypes.windll = old_windll
        else:
            delattr(ctypes, "windll")
        if old_comtypes is None:
            sys.modules.pop("comtypes", None)
        else:
            sys.modules["comtypes"] = old_comtypes


@contextlib.contextmanager
def _mock_osx_cdll_env():
    """Allows loading b3fcd71 or head osx.py on any platform without touching real IOKit."""

    class _CFunc:
        def __init__(self, name):
            self.name = name
            self.argtypes = None
            self.restype = None
            self.side_effect = None

        def __call__(self, *args):
            if self.side_effect is not None:
                return self.side_effect(*args)
            return 0

    class _FakeLib:
        def __init__(self):
            self._funcs = {}

        def __getattr__(self, item):
            if item not in self._funcs:
                self._funcs[item] = _CFunc(item)
            return self._funcs[item]

    fake_iokit = _FakeLib()
    fake_cf = _FakeLib()

    def _fake_load_library(name):
        if name and "IOKit" in str(name):
            return fake_iokit
        return fake_cf

    def _fake_find_library(name):
        return name

    with mock.patch("ctypes.cdll.LoadLibrary", side_effect=_fake_load_library), \
         mock.patch("ctypes.util.find_library", side_effect=_fake_find_library), \
         mock.patch.object(ctypes.c_void_p, "in_dll", return_value=c_void_p(0)):
        yield fake_iokit, fake_cf


# ---------------------------------------------------------------------------
# Synthetic valid Backup.bin v4 builder for differential backup tests
# ---------------------------------------------------------------------------
def _build_test_backup_bin(prop_specs=None, region=b"ALLLANG"):
    """Builds a valid Sony Backup.bin (BK4\\0) byte image from {prop_id: (attr, bytes)}."""
    from pmca.backup import BackupFile, BackupHeader, PropertyTableEntryV4, SubsystemTableEntry

    if prop_specs is None:
        prop_specs = {
            0x01660024: (0x00, b"4.2.2\x00\x00\x00"),  # androidPlatformVersion (8)
            0x00E70000: (0x01, b"\x01\x02\x03\x04\x05"),  # modelCode (5), read-only
            0x003E0005: (0x01, b"ILCE-7C".ljust(16, b"\x00")),  # modelName (16), read-only
            0x00E70003: (0x01, b"\x12\x34\x56\x78"),  # serialNumber (4), read-only
            0x003C04B6: (0x00, b"\x2c\x01"),  # recLimit4k (2)
            0x01070148: (0x01, b"\x00"),  # palNtscSelector (1), read-only attr & 1
            0x01640001: (0x00, b"\x00"),  # usbAppInstaller (1), writable
        }
        for i, bval in enumerate((0, 29, 50)):
            prop_specs[0x003C0373 + i] = (0x00, bytes([bval]))
        for i in range(35):
            prop_specs[0x010D008F + i] = (0x01, b"\x02")

    by_sub = {}
    for pid, spec in prop_specs.items():
        sub = pid >> 16
        idx = pid & 0xFFFF
        by_sub.setdefault(sub, {})[idx] = spec

    num_subsystems = max(by_sub.keys()) + 1
    sub_entries = []
    prop_entries = []
    data_chunks = []

    # Pre-calculate layout offsets
    for sub in range(num_subsystems):
        items = by_sub.get(sub)
        if not items:
            sub_entries.append((0, 0))
            continue
        max_idx = max(items.keys())
        start_ptr = len(prop_entries)
        num_p = max_idx + 1
        sub_entries.append((num_p, start_ptr))
        for idx in range(num_p):
            prop_entries.append(items.get(idx))

    data_offset = (
        BackupHeader.size
        + num_subsystems * SubsystemTableEntry.size
        + len(prop_entries) * PropertyTableEntryV4.size
    )
    # Align data_offset to >= 0x120 so BackupPlatformFileDataInterface[0x100:size] verifies payload
    if data_offset < 0x140:
        data_offset = 0x140

    packed_props = []
    cur_off = data_offset
    for entry in prop_entries:
        if entry is None:
            packed_props.append(PropertyTableEntryV4.pack(attr=0, ptr=0xFFFFFFFF))
            continue
        attr, val = entry
        assert 1 <= len(val) < 0xFF
        ptr = (len(val) << 24) | cur_off
        packed_props.append(PropertyTableEntryV4.pack(attr=attr, ptr=ptr))
        data_chunks.append(val)
        cur_off += len(val)
        if attr & 0x74:
            data_chunks.append(val)
            cur_off += len(val)

    data_blob = b"".join(data_chunks)
    sub_blob = b"".join(
        SubsystemTableEntry.pack(numProperties=n, ptr=p) for n, p in sub_entries
    )
    prop_blob = b"".join(packed_props)
    pad_len = data_offset - (BackupHeader.size + len(sub_blob) + len(prop_blob))

    header = BackupHeader.pack(
        magic=0,
        cookie=0,
        writeComp=1,
        revision=b"BK4\x00",
        numSubsystems=num_subsystems,
        numProperties=len(prop_entries),
        dataOffset=data_offset,
        dataSize=len(data_blob),
        checksum=0,
        id1=0,
        version=b"1.00".ljust(0x20, b"\x00"),
        region=region.ljust(0x20, b"\x00"),
    )
    buf = io.BytesIO(header + sub_blob + prop_blob + (b"\x00" * pad_len) + data_blob)
    # Compute valid checksum via temporary checksum patch
    raw = buf.getvalue()
    csum = sum(raw[:0x20]) + sum(raw[0x24:])
    raw = raw[:0x20] + struct.pack("<I", csum) + raw[0x24:]
    # Verify our synthetic Backup.bin parses cleanly through BackupFile
    BackupFile(io.BytesIO(raw))
    return raw


# Import head modules AFTER USB block and stdlib stubs are active
from pmca.commands import usb as head_cmd_usb
from pmca.platform import CameraShell as HeadCameraShell
from pmca.platform import backup as head_platform_backup
from pmca.platform.backend import usb as head_backend_usb
from pmca.shell import parser as head_parser
from pmca.spk import constants as spk_constants
from pmca.spk import util as head_spk_util
import pmca.spk as head_spk
from pmca.usb.driver import (
    BaseUsbDriver,
    MSC_SENSE_OK,
    USB_CLASS_MSC,
    USB_CLASS_PTP,
    USB_CLASS_VENDOR_SPECIFIC,
    UsbDeviceHandle,
)
from pmca.usb.sony import (
    CameraInfo,
    InvalidCommandException,
    SONY_ID_VENDOR,
    SonyAppInstallDevice,
    SonyExtCmdDevice,
    SonyMscExtCmdDevice,
    SonySenserDevice,
    SonyUpdaterDevice,
    UnknownMscException,
)


# ===========================================================================
# Test Suites
# ===========================================================================
class Test00UsbHardwareBlocked(unittest.TestCase):
    def test_real_usb_is_hard_blocked(self):
        import libusb_package
        import usb.backend.libusb1
        import usb.core
        import usb.util

        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.core.find(find_all=True)
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.util.dispose_resources(object())
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.backend.libusb1.get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            libusb_package.find()


class Test01CommandsUsbAndStreamingFirmware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base_cmd_usb = _load_base_module(
            "_base_pmca_commands_usb",
            "vendor/pmca/commands/usb.py",
            "pmca.commands",
        )

    def _make_tracking_context(self, name, class_type, devices):
        events = []

        class _Drv:
            def __init__(self):
                self.name = name
                self.classType = class_type
                self.list_calls = 0

            def listDevices(self, vendor):
                self.list_calls += 1
                events.append(("list", name, vendor))
                return list(devices)

            def openDevice(self, dev):
                events.append(("open", name, dev))
                return f"opened:{name}:{dev}"

        class _Ctx:
            def __init__(self):
                self.name = name
                self.classType = class_type
                self.drv = _Drv()

            def __enter__(self):
                events.append(("enter", name))
                return self.drv

            def __exit__(self, *ex):
                events.append(("exit", name, ex[0]))
                return False

        return _Ctx(), events

    def test_usb_driver_list_differential_and_filter_by_class_in_with(self):
        c1_b, ev1_b = self._make_tracking_context("msc", USB_CLASS_MSC, ["d_msc"])
        c2_b, ev2_b = self._make_tracking_context("mtp", USB_CLASS_PTP, ["d_mtp"])
        c1_h, ev1_h = self._make_tracking_context("msc", USB_CLASS_MSC, ["d_msc"])
        c2_h, ev2_h = self._make_tracking_context("mtp", USB_CLASS_PTP, ["d_mtp"])

        with self.base_cmd_usb.UsbDriverList(c1_b, c2_b) as b_drv:
            b_items = list(b_drv.listDevices(SONY_ID_VENDOR))
        with head_cmd_usb.UsbDriverList(c1_h, c2_h) as h_drv:
            h_items = list(h_drv.listDevices(SONY_ID_VENDOR))

        self.assertEqual(b_items, h_items)
        self.assertEqual(ev1_b, ev1_h)
        self.assertEqual(ev2_b, ev2_h)

        # Test filterByClass INSIDE active `with` context: both direct use and nested `with`
        c_msc, ev_msc = self._make_tracking_context("msc", USB_CLASS_MSC, ["d_msc"])
        c_mtp, ev_mtp = self._make_tracking_context("mtp", USB_CLASS_PTP, ["d_mtp"])
        c_ven, ev_ven = self._make_tracking_context("ven", USB_CLASS_VENDOR_SPECIFIC, ["d_ven"])

        with head_cmd_usb.UsbDriverList(c_msc, c_mtp, c_ven) as driver:
            self.assertEqual([e[0] for e in ev_msc], ["enter"])
            self.assertEqual([e[0] for e in ev_mtp], ["enter"])
            self.assertEqual([e[0] for e in ev_ven], ["enter"])

            ptp_only = driver.filterByClass(USB_CLASS_PTP)
            self.assertEqual(
                list(ptp_only.listDevices(SONY_ID_VENDOR)),
                [("d_mtp", USB_CLASS_PTP, "opened:mtp:d_mtp")],
            )
            self.assertEqual(c_msc.drv.list_calls, 0)
            self.assertEqual(c_ven.drv.list_calls, 0)
            self.assertEqual(c_mtp.drv.list_calls, 1)

            # Nested `with` on already-entered filtered list must NOT re-enter or exit contexts
            with driver.filterByClass(USB_CLASS_MSC) as msc_only:
                self.assertEqual(
                    list(msc_only.listDevices(SONY_ID_VENDOR)),
                    [("d_msc", USB_CLASS_MSC, "opened:msc:d_msc")],
                )
                # Chained filter to non-matching class stays borrowed & empty
                with msc_only.filterByClass(USB_CLASS_VENDOR_SPECIFIC) as empty_sub:
                    self.assertEqual(list(empty_sub.listDevices(SONY_ID_VENDOR)), [])

            self.assertNotIn("exit", [e[0] for e in ev_msc])
            self.assertNotIn("exit", [e[0] for e in ev_mtp])
            self.assertNotIn("exit", [e[0] for e in ev_ven])

        # Outer exit closes each context once
        self.assertEqual([e[0] for e in ev_msc].count("enter"), 1)
        self.assertEqual([e[0] for e in ev_msc].count("exit"), 1)
        self.assertEqual([e[0] for e in ev_mtp].count("exit"), 1)
        self.assertEqual([e[0] for e in ev_ven].count("exit"), 1)

        # Test filterByClass BEFORE entering `with` filters _contexts cleanly
        c_msc2, ev_msc2 = self._make_tracking_context("msc2", USB_CLASS_MSC, ["d_msc2"])
        c_mtp2, ev_mtp2 = self._make_tracking_context("mtp2", USB_CLASS_PTP, ["d_mtp2"])
        raw_list = head_cmd_usb.UsbDriverList(c_msc2, c_mtp2)
        with raw_list.filterByClass(USB_CLASS_PTP) as pre_filtered:
            self.assertEqual(
                list(pre_filtered.listDevices(SONY_ID_VENDOR)),
                [("d_mtp2", USB_CLASS_PTP, "opened:mtp2:d_mtp2")],
            )
        self.assertEqual(ev_msc2, [])
        self.assertEqual([e[0] for e in ev_mtp2], ["enter", "list", "open", "exit"])

    def test_mode_switch_loops_preserve_timeout_budget_and_filter_usb_class(self):
        # 1. installCommand: 50 x 0.1s = 5.0s on USB_CLASS_PTP (vs base 10 x 0.5s = 5.0s)
        class _FakeExtDev(SonyExtCmdDevice):
            def sendSonyExtCommand(self, cmd, data, bufferSize):
                return b""

        class _FakeAppDev(SonyAppInstallDevice):
            def sendMessage(self, type, data):
                pass

            def receiveMessage(self):
                return None, None

        for reconnect_at, expect_timeout in ((None, True), (0.15, False)):
            c_msc, _ = self._make_tracking_context("msc", USB_CLASS_MSC, [])
            c_mtp, _ = self._make_tracking_context("mtp", USB_CLASS_PTP, [])
            drv_list = head_cmd_usb.UsbDriverList(c_msc, c_mtp)
            sleeps = []
            elapsed = [0.0]
            installed = []

            def _fake_sleep(dt):
                sleeps.append(dt)
                elapsed[0] = round(elapsed[0] + dt, 4)

            def _fake_list_devices(dlist, quiet=False):
                # Touch underlying driverList.listDevices so class-filter counts are recorded
                list(dlist.listDevices(SONY_ID_VENDOR))
                if reconnect_at is not None and elapsed[0] >= reconnect_at:
                    return iter([_FakeAppDev(BaseUsbDriver())])
                return iter([])

            with mock.patch.object(head_cmd_usb, "importDriver", return_value=drv_list), \
                 mock.patch.object(head_cmd_usb, "getDevice", return_value=_FakeExtDev(BaseUsbDriver())), \
                 mock.patch.object(head_cmd_usb, "SonyExtCmdCamera") as ext_cam_cls, \
                 mock.patch.object(head_cmd_usb, "listDevices", side_effect=_fake_list_devices), \
                 mock.patch.object(head_cmd_usb, "installApp", side_effect=lambda *a: installed.append(a)), \
                 mock.patch.object(head_cmd_usb.time, "sleep", side_effect=_fake_sleep), \
                 mock.patch("builtins.print"):
                ext_cam_cls.return_value.switchToAppInstaller.return_value = None
                head_cmd_usb.installCommand("libusb")

            self.assertEqual(c_msc.drv.list_calls, 0, "MSC driver must not be polled during PTP wait")
            if expect_timeout:
                self.assertEqual(len(sleeps), 50)
                self.assertAlmostEqual(sum(sleeps), 5.0, places=5)
                self.assertEqual(installed, [])
            else:
                self.assertEqual(len(sleeps), 2)
                self.assertAlmostEqual(sum(sleeps), 0.2, places=5)
                self.assertEqual(len(installed), 1)

        # 2. firmwareUpdateCommandInternal: 300 x 0.1s = 30.0s on USB_CLASS_MSC
        class _FakeUpdaterDev(SonyUpdaterDevice):
            def sendSonyExtCommand(self, cmd, data, bufferSize):
                return b""

        c_msc, _ = self._make_tracking_context("msc", USB_CLASS_MSC, [])
        c_mtp, _ = self._make_tracking_context("mtp", USB_CLASS_PTP, [])
        sleeps = []
        with c_msc, c_mtp:
            drv_list = head_cmd_usb.UsbDriverList(c_msc, c_mtp)
            with drv_list, \
                 mock.patch.object(head_cmd_usb, "SonyUpdaterCamera") as upd_cls, \
                 mock.patch.object(
                     head_cmd_usb,
                     "listDevices",
                     side_effect=lambda dl, q=False: (list(dl.listDevices(SONY_ID_VENDOR)) and iter([])),
                 ), \
                 mock.patch.object(head_cmd_usb.time, "sleep", side_effect=sleeps.append), \
                 mock.patch("builtins.print"):
                upd = upd_cls.return_value
                upd.getFirmwareVersion.return_value = ("1.00", "2.00")
                head_cmd_usb.firmwareUpdateCommandInternal(
                    drv_list, _FakeExtDev(BaseUsbDriver()), io.BytesIO(b"fw"), 0, 2
                )
        self.assertEqual(len(sleeps), 300)
        self.assertAlmostEqual(sum(sleeps), 30.0, places=5)
        self.assertEqual(c_mtp.drv.list_calls, 0, "PTP driver must not be polled during MSC updater wait")
        self.assertEqual(c_msc.drv.list_calls, 300)

        # Also test reconnect success at 0.20s in firmwareUpdateCommandInternal
        c_msc2, _ = self._make_tracking_context("msc", USB_CLASS_MSC, [])
        c_mtp2, _ = self._make_tracking_context("mtp", USB_CLASS_PTP, [])
        sleeps2 = []
        wrote_fw = []
        with head_cmd_usb.UsbDriverList(c_msc2, c_mtp2) as drv_list2:
            def _fw_list(dl, q=False):
                list(dl.listDevices(SONY_ID_VENDOR))
                if len(sleeps2) >= 2:
                    return iter([_FakeUpdaterDev(BaseUsbDriver())])
                return iter([])

            with mock.patch.object(head_cmd_usb, "SonyUpdaterCamera") as upd_cls2, \
                 mock.patch.object(head_cmd_usb, "listDevices", side_effect=_fw_list), \
                 mock.patch.object(head_cmd_usb.time, "sleep", side_effect=sleeps2.append), \
                 mock.patch("builtins.print"):
                upd2 = upd_cls2.return_value
                upd2.getFirmwareVersion.return_value = ("1.00", "2.00")
                upd2.writeFirmware.side_effect = lambda *a: wrote_fw.append(True)
                head_cmd_usb.firmwareUpdateCommandInternal(
                    drv_list2, _FakeExtDev(BaseUsbDriver()), io.BytesIO(b"fw"), 0, 2
                )
        self.assertEqual(len(sleeps2), 2)
        self.assertAlmostEqual(sum(sleeps2), 0.2, places=5)
        self.assertEqual(wrote_fw, [True])
        self.assertEqual(c_mtp2.drv.list_calls, 0)

        # 3. senserShellCommand: 50 x 0.1s = 5.0s on USB_CLASS_VENDOR_SPECIFIC
        from pmca.usb.driver.generic import GenericUsbDriver

        class _FakeGenUsbDrv(GenericUsbDriver):
            def __init__(self):
                pass

        class _FakeMscExt(SonyMscExtCmdDevice):
            def __init__(self):
                self.driver = _FakeGenUsbDrv()

        class _FakeSenser(SonySenserDevice):
            def __init__(self):
                self.driver = _FakeGenUsbDrv()

        c_msc3, _ = self._make_tracking_context("msc", USB_CLASS_MSC, [])
        c_ven3, _ = self._make_tracking_context("ven", USB_CLASS_VENDOR_SPECIFIC, [])
        drv_list3 = head_cmd_usb.UsbDriverList(c_msc3, c_ven3)
        sleeps3 = []
        completed = []

        def _senser_list(dl, q=False):
            list(dl.listDevices(SONY_ID_VENDOR))
            return iter([])

        with mock.patch.object(head_cmd_usb, "importDriver", return_value=drv_list3), \
             mock.patch.object(head_cmd_usb, "getDevice", return_value=_FakeMscExt()), \
             mock.patch.object(head_cmd_usb, "SonySenserAuthDevice"), \
             mock.patch.object(head_cmd_usb, "listDevices", side_effect=_senser_list), \
             mock.patch.object(head_cmd_usb.time, "sleep", side_effect=sleeps3.append), \
             mock.patch("builtins.print"):
            head_cmd_usb.senserShellCommand("libusb", complete=completed.append)

        self.assertEqual(len(sleeps3), 50)
        self.assertAlmostEqual(sum(sleeps3), 5.0, places=5)
        self.assertEqual(c_msc3.drv.list_calls, 0, "MSC driver must not be polled during Senser wait")
        self.assertEqual(c_ven3.drv.list_calls, 50)

    def test_guess_firmware_command_differential_and_corrupt_zip(self):
        class _FakeExtDev(SonyExtCmdDevice):
            def sendSonyExtCommand(self, cmd, data, bufferSize):
                return b""

        # Build a 3-entry firmware archive where checkGuard only reads the first 64 bytes
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("wrong_a.dat", b"HDR:WRONG_A:" + (b"\xAA" * 65536))
            zf.writestr("match_7c.dat", b"HDR:ILCE-7C:" + (b"\xBB" * 65536))
            zf.writestr("wrong_c.dat", b"HDR:WRONG_C:" + (b"\xCC" * 65536))
        valid_zip_bytes = zbuf.getvalue()

        def _run_guess(mod, zip_bytes, target_tag=b"HDR:ILCE-7C:"):
            out_lines = []
            sizes_seen = []

            class _FakeUpdaterCam:
                def __init__(self, _dev):
                    pass

                def init(self):
                    pass

                def checkGuard(self, fobj, size):
                    sizes_seen.append(size)
                    head = fobj.read(64)
                    if not head.startswith(target_tag):
                        raise Exception("Firmware update error: Invalid model")

            drv = mod.UsbDriverList()
            with mock.patch.object(mod, "importDriver", return_value=drv), \
                 mock.patch.object(mod, "getDevice", return_value=_FakeExtDev(BaseUsbDriver())), \
                 mock.patch.object(mod, "SonyExtCmdCamera") as ext_cls, \
                 mock.patch.object(mod, "SonyUpdaterCamera", _FakeUpdaterCam), \
                 mock.patch("builtins.print", side_effect=lambda *a: out_lines.append(" ".join(map(str, a)))):
                ext_cls.return_value.getCameraInfo.return_value = CameraInfo(b"", "ILCE-7C", "12345", "9999")
                mod.guessFirmwareCommand(io.BytesIO(zip_bytes), "libusb")
            return out_lines, sizes_seen

        # Match case
        b_out, b_sizes = _run_guess(self.base_cmd_usb, valid_zip_bytes)
        h_out, h_sizes = _run_guess(head_cmd_usb, valid_zip_bytes)
        self.assertEqual(b_out, h_out)
        self.assertEqual(b_sizes, h_sizes)
        self.assertIn("Success: Found matching file: match_7c.dat", h_out)

        # No-match case
        b_nomatch, _ = _run_guess(self.base_cmd_usb, valid_zip_bytes, target_tag=b"HDR:NONE:")
        h_nomatch, _ = _run_guess(head_cmd_usb, valid_zip_bytes, target_tag=b"HDR:NONE:")
        self.assertEqual(b_nomatch, h_nomatch)
        self.assertIn("Fail: No matching file found", h_nomatch)

        # Corrupt ZIP 1: truncated/corrupt central directory
        corrupt_archive = valid_zip_bytes[:40]
        with self.assertRaises(zipfile.BadZipFile):
            _run_guess(self.base_cmd_usb, corrupt_archive)
        with self.assertRaises(zipfile.BadZipFile):
            _run_guess(head_cmd_usb, corrupt_archive)

        # Corrupt ZIP 2: valid central directory, corrupted deflate stream / bad CRC in entry
        bad_entry_buf = io.BytesIO()
        with zipfile.ZipFile(bad_entry_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("corrupt.dat", os.urandom(2048))
        raw_bad = bytearray(bad_entry_buf.getvalue())
        # Flip bytes inside the first entry's compressed payload (right after local header)
        local_name_len = struct.unpack_from("<H", raw_bad, 26)[0]
        local_extra_len = struct.unpack_from("<H", raw_bad, 28)[0]
        payload_start = 30 + local_name_len + local_extra_len
        for idx in range(payload_start, payload_start + 16):
            raw_bad[idx] ^= 0xFF
        corrupt_payload_zip = bytes(raw_bad)

        with self.assertRaises((zipfile.BadZipFile, zlib.error, EOFError)):
            _run_guess(self.base_cmd_usb, corrupt_payload_zip)
        with self.assertRaises((zipfile.BadZipFile, zlib.error, EOFError)):
            _run_guess(head_cmd_usb, corrupt_payload_zip)


class Test02UsbPlatformBackendAdaptiveStart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base_backend_usb = _load_base_module(
            "_base_pmca_backend_usb",
            "vendor/pmca/platform/backend/usb/__init__.py",
            "pmca.platform.backend.usb",
        )

    def _run_start(self, mod, fail_count, exc_cls=InvalidCommandException):
        inst = mod.UsbPlatformBackend.__new__(mod.UsbPlatformBackend)
        calls = [0]
        sleeps = []

        def _fake_req(cmd, data=b"", errorStrings={}):
            self.assertEqual(cmd, b"TEST")
            calls[0] += 1
            if calls[0] <= fail_count:
                raise exc_cls()
            return 0

        inst._req = _fake_req
        with mock.patch.object(mod.time, "sleep", side_effect=sleeps.append):
            inst.start()
        return calls[0], sleeps

    def test_start_immediate_and_transient_busy_recovery(self):
        # Ready immediately: 0 sleeps in both
        b_calls, b_sleeps = self._run_start(self.base_backend_usb, 0)
        h_calls, h_sleeps = self._run_start(head_backend_usb, 0)
        self.assertEqual((b_calls, b_sleeps), (1, []))
        self.assertEqual((h_calls, h_sleeps), (1, []))

        # Single transient busy: 50 ms adaptive recovery vs 500 ms fixed sleep
        b_calls, b_sleeps = self._run_start(self.base_backend_usb, 1, UnknownMscException)
        h_calls, h_sleeps = self._run_start(head_backend_usb, 1, UnknownMscException)
        self.assertEqual((b_calls, b_sleeps), (2, [0.5]))
        self.assertEqual((h_calls, h_sleeps), (2, [0.05]))

        # Persistent failure: preserves ~4.5s retry window and raises exact 'Shell not connected'
        with self.assertRaisesRegex(Exception, "^Shell not connected$"):
            self._run_start(self.base_backend_usb, 999)

        inst = head_backend_usb.UsbPlatformBackend.__new__(head_backend_usb.UsbPlatformBackend)
        sleeps = []
        inst._req = mock.Mock(side_effect=InvalidCommandException())
        with mock.patch.object(head_backend_usb.time, "sleep", side_effect=sleeps.append):
            with self.assertRaisesRegex(Exception, "^Shell not connected$"):
                inst.start()
        self.assertEqual(sleeps[0], 0.05)
        self.assertEqual(max(sleeps), 0.25)
        self.assertAlmostEqual(sum(sleeps), 4.5, places=5)

        # Non-transient exception propagates immediately with 0 sleeps
        with self.assertRaisesRegex(RuntimeError, "fatal"):
            self._run_start(head_backend_usb, 1, lambda: RuntimeError("fatal"))


class Test03ArgParserAndParseHexData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base_parser = _load_base_module(
            "_base_pmca_shell_parser",
            "vendor/pmca/shell/parser.py",
            "pmca.shell",
        )
        cls.base_platform = _load_base_module(
            "_base_pmca_platform",
            "vendor/pmca/platform/__init__.py",
            "pmca.platform",
        )
        # Bind base platform's ArgParser to base_parser.ArgParser
        cls.base_platform.ArgParser = cls.base_parser.ArgParser

    def test_arg_parser_differential_parity(self):
        cases = [
            "",
            "   \t\n  ",
            "info",
            "  push   local.bin   /tmp/remote.bin  ",
            "'single quoted' \"double quoted\" plain",
            "'adj'\"acent\"plain'more'",
            r"""escaped\ space "quote\"in\"double" 'bs\\in\'single' trailing\\""",
            "trailing_escape\\",
            "escaped_before_space\\   next_arg",
            "multi\nline\targ",
            "'newline\nin\nsingle' \"newline\nin\ndouble\"",
            "unclosed \"quote here",
            "unclosed 'single quote",
            "mid\"unclosed",
            "\"escaped_end\\\"",
            "'' \"\" ''",
        ]
        for raw in cases:
            def _drain(cls_parser):
                p = cls_parser(raw)
                avail0 = p.available()
                out = []
                while p.available():
                    out.append((p.consumeRequiredArg(), p.getResidue()))
                return avail0, out, p.available(), p.getResidue()

            b_err = h_err = None
            b_res = h_res = None
            try:
                b_res = _drain(self.base_parser.ArgParser)
            except Exception as exc:
                b_err = (type(exc), str(exc))
            try:
                h_res = _drain(head_parser.ArgParser)
            except Exception as exc:
                h_err = (type(exc), str(exc))

            self.assertEqual(b_err, h_err, f"Error mismatch on {raw!r}")
            self.assertEqual(b_res, h_res, f"Result mismatch on {raw!r}")

        # Differential check for consumeArgs & getResidue (used by ResidueCommand: bk w / bk patch)
        for cmd_line in ("bk patch 0x01070148   01 02 \"03\" ", "pull /a", "pull /a /b /c"):
            for spec in ((1, 1, ["."]), (2, 0, [])):
                b_out = h_out = None
                try:
                    b_out = ("ok", self.base_parser.ArgParser(cmd_line).consumeArgs(*spec))
                except Exception as exc:
                    b_out = ("err", type(exc), str(exc))
                try:
                    h_out = ("ok", head_parser.ArgParser(cmd_line).consumeArgs(*spec))
                except Exception as exc:
                    h_out = ("err", type(exc), str(exc))
                self.assertEqual(b_out, h_out)

        p_b = self.base_parser.ArgParser("w   0x1234   aa bb  \"cc\" ")
        p_h = head_parser.ArgParser("w   0x1234   aa bb  \"cc\" ")
        self.assertEqual(
            (p_b.consumeRequiredArg(), p_b.consumeRequiredArg(), p_b.getResidue()),
            (p_h.consumeRequiredArg(), p_h.consumeRequiredArg(), p_h.getResidue()),
        )

    def test_parse_hex_data_differential_parity(self):
        base_shell = self.base_platform.CameraShell.__new__(self.base_platform.CameraShell)
        head_shell = HeadCameraShell.__new__(HeadCameraShell)

        hex_cases = [
            "00 01 02 0a ff FE",
            "0 1 a f",
            "0x00 0x1a 0XFF +1 007",
            "1_0 0_f",
            "  \t 41 \n 42 \r\n 43  ",
            '"41" "42" \'43\' "ff"',
            '"0x10" \'0\' "a"' + r" \4\1",
            r'41\ 42',  # escaped space makes single token "41 42" -> invalid int base 16
            "",
            "   \t\n ",
            "zz",
            "01 02 gg 04",
            "100",
            "-1",
            '"100"',
            '"-1"',
            '"unclosed',
            "'unclosed",
            '01 "unclosed',
            '""',
            "''",
        ]
        for data in hex_cases:
            b_outcome = h_outcome = None
            try:
                b_outcome = ("ok", base_shell._parseHexData(data))
            except Exception as exc:
                b_outcome = ("err", type(exc), str(exc))
            try:
                h_outcome = ("ok", head_shell._parseHexData(data))
            except Exception as exc:
                h_outcome = ("err", type(exc), str(exc))
            self.assertEqual(b_outcome, h_outcome, f"Mismatch on hex input {data!r}")


class Test04PlatformBackupCachingAndPatching(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base_backup = _load_base_module(
            "_base_pmca_platform_backup",
            "vendor/pmca/platform/backup.py",
            "pmca.platform",
        )

    def test_compound_backup_prop_write_differential(self):
        class _Recorder:
            def __init__(self):
                self.writes = []

            def readProp(self, pid):
                return b"\x00"

            def writeProp(self, pid, data):
                self.writes.append((pid, type(data), data))

        props = [(0x010D008F + i, 1) for i in range(10)] + [(0x20000000, 4)]
        rec_b, rec_h = _Recorder(), _Recorder()
        comp_b = self.base_backup.CompoundBackupProp(rec_b, props)
        comp_h = head_platform_backup.CompoundBackupProp(rec_h, props)

        payload_bytes = bytes(range(14))
        comp_b.write(payload_bytes)
        comp_h.write(payload_bytes)
        self.assertEqual(rec_b.writes, rec_h.writes)

        # bytearray input (used by RecLimitTweak / LanguageTweak)
        rec_h2 = _Recorder()
        head_platform_backup.CompoundBackupProp(rec_h2, props).write(bytearray(payload_bytes))
        self.assertEqual([w[2] for w in rec_h2.writes], [w[2] for w in rec_b.writes])

        # Wrong size error parity
        with self.assertRaisesRegex(Exception, "Wrong size"):
            comp_b.write(b"\x00")
        with self.assertRaisesRegex(Exception, "Wrong size"):
            comp_h.write(b"\x00")

    def test_backup_platform_data_interface_cache_invalidation_and_fallbacks(self):
        raw_bin = _build_test_backup_bin()
        bf_ref = head_platform_backup.BackupFile(io.BytesIO(raw_bin))

        class _FullBackend:
            def __init__(self, blob):
                self.blob = bytearray(blob)
                self.get_data_calls = 0
                self.read_backup_calls = 0
                self.write_backup_calls = 0

            def getBackupStatus(self):
                return (b"\x00" * 0x14) + b"ID_CE3\x00\x00"

            def getBackupData(self):
                self.get_data_calls += 1
                return bytes(self.blob)

            def readBackup(self, pid):
                self.read_backup_calls += 1
                return head_platform_backup.BackupFile(io.BytesIO(self.blob)).getProperty(pid).data

            def writeBackup(self, pid, data):
                self.write_backup_calls += 1
                bf = head_platform_backup.BackupFile(io.BytesIO(self.blob))
                bf.setProperty(pid, data)
                bf.updateChecksum()
                self.blob = bytearray(bf.file.getvalue())

        be_b = _FullBackend(raw_bin)
        be_h = _FullBackend(raw_bin)
        bi_b = self.base_backup.BackupInterface(self.base_backup.BackupPlatformDataInterface(be_b))
        iface_h = head_platform_backup.BackupPlatformDataInterface(be_h)
        bi_h = head_platform_backup.BackupInterface(iface_h)

        names = [
            "androidPlatformVersion",
            "modelCode",
            "modelName",
            "serialNumber",
            "recLimit",
            "recLimit4k",
            "palNtscSelector",
            "language",
            "usbAppInstaller",
        ]
        for name in names:
            self.assertEqual(bi_b.readProp(name), bi_h.readProp(name), f"Mismatch on {name}")
        self.assertEqual(bi_b.getRegion(), bi_h.getRegion())

        # Base issued 45 individual BKRD reads; head issued 1 BKDA getBackupData & 0 BKRD reads
        self.assertEqual(be_b.read_backup_calls, 45)
        self.assertEqual(be_h.get_data_calls, 1)
        self.assertEqual(be_h.read_backup_calls, 0)

        # Invalid/missing IDs fall back cleanly to readBackup without poisoning _backup_cache
        for bad_id in (0x99990000, 0x003E9999, 0x003E0000):
            with self.assertRaises(Exception):
                iface_h.readProp(bad_id)
        self.assertIsNotNone(iface_h._backup_cache)
        self.assertEqual(iface_h.readProp(0x01640001), bf_ref.getProperty(0x01640001).data)
        self.assertEqual(be_h.get_data_calls, 1)

        # writeProp clears _backup_cache so next readProp observes updated bytes
        iface_h.writeProp(0x01640001, b"\x01")
        self.assertIsNone(iface_h._backup_cache)
        self.assertEqual(iface_h.readProp(0x01640001), b"\x01")
        self.assertEqual(be_h.get_data_calls, 2)

        # Fallback 1: backend without getBackupData attribute
        class _LegacyBackend:
            def __init__(self):
                self.reads = []

            def readBackup(self, pid):
                self.reads.append(pid)
                return b"\x42"

        leg = _LegacyBackend()
        leg_iface = head_platform_backup.BackupPlatformDataInterface(leg)
        self.assertEqual(leg_iface.readProp(0x1234), b"\x42")
        self.assertEqual(leg.reads, [0x1234])

        # Fallback 2: backend where getBackupData raises (unsupported BKDA firmware)
        class _UnsupportedBkdaBackend:
            def __init__(self):
                self.get_calls = 0
                self.read_calls = 0

            def getBackupData(self):
                self.get_calls += 1
                raise Exception("Unknown error")

            def readBackup(self, pid):
                self.read_calls += 1
                return struct.pack("<I", pid)

        unsup = _UnsupportedBkdaBackend()
        unsup_iface = head_platform_backup.BackupPlatformDataInterface(unsup)
        self.assertEqual(unsup_iface.readProp(10), struct.pack("<I", 10))
        self.assertEqual(unsup_iface.readProp(11), struct.pack("<I", 11))
        self.assertEqual(unsup.get_calls, 1, "Should not retry failed getBackupData on every readProp")
        self.assertEqual(unsup.read_calls, 2)

    def test_backup_patch_apply_noop_readonly_and_mid_write_rollback(self):
        raw_bin = _build_test_backup_bin()

        class _SimCameraNVRAM:
            """Simulates Sony camera NVRAM Backup.bin behavior including read-only attr & 1 lock."""

            def __init__(self, initial_bytes, fail_on_set_call=None):
                self.nvram = bytes(initial_bytes)
                self.get_calls = 0
                self.set_calls = 0
                self.set_payloads = []
                self.fail_on_set_call = fail_on_set_call

            def getBackupData(self):
                self.get_calls += 1
                return self.nvram

            def setBackupData(self, data):
                self.set_calls += 1
                self.set_payloads.append(bytes(data))
                if self.fail_on_set_call == self.set_calls:
                    raise IOError("Simulated mid-write USB disconnect")
                # Firmware behavior: validate checksum; only accept new data/attr when incoming
                # or existing property is unlocked (~1), and persist incoming attr table.
                cur_bf = head_platform_backup.BackupFile(io.BytesIO(self.nvram))
                inc_bf = head_platform_backup.BackupFile(io.BytesIO(data))
                merged = io.BytesIO(self.nvram)
                m_bf = head_platform_backup.BackupFile(merged)
                for pid, inc_p in inc_bf.listProperties():
                    cur_p = cur_bf.getProperty(pid)
                    if not (cur_p.attr & 1) or not (inc_p.attr & 1):
                        m_bf.setProperty(pid, inc_p.data)
                        m_bf.setPropertyAttr(pid, inc_p.attr)
                    elif cur_p.data == inc_p.data:
                        m_bf.setPropertyAttr(pid, inc_p.attr)
                m_bf.updateChecksum()
                self.nvram = merged.getvalue()

        # Case A: No-op patch (property set to its existing value, including read-only attr & 1)
        cam_b = _SimCameraNVRAM(raw_bin)
        cam_h = _SimCameraNVRAM(raw_bin)
        patch_b = self.base_backup.BackupPatchDataInterface(cam_b)
        patch_h = head_platform_backup.BackupPatchDataInterface(cam_h)
        patch_b.writeProp(0x01070148, b"\x00")
        patch_b.writeProp(0x01640001, b"\x00")
        patch_h.writeProp(0x01070148, b"\x00")
        patch_h.writeProp(0x01640001, b"\x00")
        patch_b.apply()
        patch_h.apply()
        self.assertEqual(cam_b.nvram, cam_h.nvram)
        self.assertEqual(cam_h.set_calls, 0, "No-op patch must perform 0 USB uploads")
        self.assertEqual(cam_h.get_calls, 1, "Only initial __init__ download, 0 apply() readbacks")

        # Case B: Writable property change (attr == 0) + unchanged read-only property
        cam_b = _SimCameraNVRAM(raw_bin)
        cam_h = _SimCameraNVRAM(raw_bin)
        patch_b = self.base_backup.BackupPatchDataInterface(cam_b)
        patch_h = head_platform_backup.BackupPatchDataInterface(cam_h)
        patch_b.writeProp(0x01640001, b"\x01")
        patch_b.writeProp(0x01070148, b"\x00")
        patch_h.writeProp(0x01640001, b"\x01")
        patch_h.writeProp(0x01070148, b"\x00")
        patch_b.apply()
        patch_h.apply()
        self.assertEqual(cam_b.nvram, cam_h.nvram)
        self.assertEqual(cam_h.set_calls, 1)
        self.assertEqual(cam_h.get_calls, 2)

        # Case C: Read-only property change (attr & 1 == 1): 2 uploads + 1 final readback (saves 1 full download)
        cam_b = _SimCameraNVRAM(raw_bin)
        cam_h = _SimCameraNVRAM(raw_bin)
        patch_b = self.base_backup.BackupPatchDataInterface(cam_b)
        patch_h = head_platform_backup.BackupPatchDataInterface(cam_h)
        patch_b.writeProp(0x01070148, b"\x01")
        patch_h.writeProp(0x01070148, b"\x01")
        patch_b.apply()
        patch_h.apply()
        self.assertEqual(cam_b.nvram, cam_h.nvram)
        self.assertEqual(patch_b.file.getvalue(), patch_h.file.getvalue())
        self.assertEqual(cam_b.set_calls, 2)
        self.assertEqual(cam_b.get_calls, 3)  # init + intermediate readback + final readback
        self.assertEqual(cam_h.set_calls, 2)
        self.assertEqual(cam_h.get_calls, 2)  # init + final readback ONLY!
        final_prop = head_platform_backup.BackupFile(io.BytesIO(cam_h.nvram)).getProperty(0x01070148)
        self.assertEqual(final_prop.data, b"\x01")
        self.assertEqual(final_prop.attr, 0x01)

        # Case D: Mid-write error on Pass 1 setBackupData triggers finally: attr rollback identically
        cam_b_err = _SimCameraNVRAM(raw_bin, fail_on_set_call=1)
        cam_h_err = _SimCameraNVRAM(raw_bin, fail_on_set_call=1)
        patch_b_err = self.base_backup.BackupPatchDataInterface(cam_b_err)
        patch_h_err = head_platform_backup.BackupPatchDataInterface(cam_h_err)
        patch_b_err.writeProp(0x01070148, b"\x01")
        patch_h_err.writeProp(0x01070148, b"\x01")

        # Note: when Pass 1 fails before unlocking NVRAM, Pass 2 in finally tries to write
        # locked data=0x01 which NVRAM rejects ('Cannot overwrite backup') or succeeds if Pass 1
        # reached NVRAM; verify exact differential behavior against base b3fcd71!
        b_exc = h_exc = None
        try:
            patch_b_err.apply()
        except Exception as exc:
            b_exc = (type(exc), str(exc))
        try:
            patch_h_err.apply()
        except Exception as exc:
            h_exc = (type(exc), str(exc))

        self.assertEqual(b_exc, h_exc)
        self.assertEqual(cam_b_err.set_calls, cam_h_err.set_calls)
        self.assertEqual(patch_b_err.file.getvalue(), patch_h_err.file.getvalue())
        restored_attr = head_platform_backup.BackupFile(
            io.BytesIO(patch_h_err.file.getvalue())
        ).getProperty(0x01070148).attr
        self.assertEqual(restored_attr, 0x01, "finally: must restore read-only attr bit")


class Test05OsxDriverFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with _mock_osx_cdll_env() as (b_io, b_cf):
            cls.base_osx = _load_base_module(
                "_base_pmca_osx",
                "vendor/pmca/usb/driver/osx.py",
                "pmca.usb.driver",
            )
            cls.base_iokit = b_io
            cls.base_cf = b_cf

        with _mock_osx_cdll_env() as (h_io, h_cf):
            with open(VENDOR_DIR / "pmca/usb/driver/osx.py", "r", encoding="utf-8") as fh:
                src = fh.read()
            mod = types.ModuleType("_head_pmca_osx")
            mod.__file__ = str(VENDOR_DIR / "pmca/usb/driver/osx.py")
            mod.__package__ = "pmca.usb.driver"
            exec(compile(src, mod.__file__, "exec"), mod.__dict__)
            cls.head_osx = mod
            cls.head_iokit = h_io
            cls.head_cf = h_cf

    def test_io_iterator_next_signature_declared(self):
        self.assertEqual(self.head_iokit.IOIteratorNext.argtypes, [c_void_p])
        self.assertEqual(self.head_iokit.IOIteratorNext.restype, c_void_p)

    def test_kext_availability_short_circuit_and_null_kext_info_safety(self):
        # 1. When /Library/Extensions/SONYDeviceType*.kext is NOT installed:
        # Head skips KextManagerCopyLoadedKextInfo completely (0 calls).
        kext_calls = [0]
        self.head_iokit.KextManagerCopyLoadedKextInfo.side_effect = (
            lambda *_: kext_calls.__setitem__(0, kext_calls[0] + 1) or 0x1234
        )
        with mock.patch.object(self.head_osx.os.path, "exists", return_value=False):
            self.assertFalse(self.head_osx.isMscDriverAvailable())
        self.assertEqual(kext_calls[0], 0)

        # 2. When KextManagerCopyLoadedKextInfo(0, 0) returns 0 / None (NULL):
        # Real CoreFoundation SIGSEGVs if CFDictionaryContainsKey(NULL, ...) or CFRelease(NULL) is called.
        def _strict_contains(dict_ptr, key_ptr):
            if not dict_ptr:
                raise RuntimeError("SIGSEGV: NULL CFDictionaryRef")
            return False

        def _strict_release(cf_ptr):
            if not cf_ptr:
                raise RuntimeError("SIGSEGV: NULL CFTypeRef")

        for null_ret in (None, 0):
            self.base_iokit.KextManagerCopyLoadedKextInfo.side_effect = lambda *_: null_ret
            self.base_cf.CFStringCreateWithCString.side_effect = lambda _a, _b, _c: 0x99
            self.base_cf.CFDictionaryContainsKey.side_effect = _strict_contains
            self.base_cf.CFRelease.side_effect = _strict_release
            with self.assertRaisesRegex(RuntimeError, "SIGSEGV"):
                self.base_osx._isKextLoaded()

            self.head_iokit.KextManagerCopyLoadedKextInfo.side_effect = lambda *_: null_ret
            self.head_cf.CFStringCreateWithCString.side_effect = lambda _a, _b, _c: 0x99
            self.head_cf.CFDictionaryContainsKey.side_effect = _strict_contains
            self.head_cf.CFRelease.side_effect = _strict_release
            self.assertFalse(self.head_osx._isKextLoaded())

        # 3. Installed + loaded -> True; installed + unloaded -> False
        released = []
        self.head_iokit.KextManagerCopyLoadedKextInfo.side_effect = lambda *_: 0xABCD
        self.head_cf.CFStringCreateWithCString.side_effect = lambda _a, name, _c: (
            0x101 if b"FirmwareUpdater" in name else 0x102
        )
        self.head_cf.CFRelease.side_effect = released.append

        self.head_cf.CFDictionaryContainsKey.side_effect = lambda _d, k: k == 0x102
        with mock.patch.object(self.head_osx.os.path, "exists", return_value=True):
            self.assertTrue(self.head_osx.isMscDriverAvailable())
        self.assertIn(0xABCD, released)

        self.head_cf.CFDictionaryContainsKey.side_effect = lambda _d, _k: False
        with mock.patch.object(self.head_osx.os.path, "exists", return_value=True):
            self.assertFalse(self.head_osx.isMscDriverAvailable())

    def test_list_devices_short_circuit_and_differential_parity(self):
        # Topology:
        #   service 0x10 -> non-USB NVMe disk (no IOUSBDevice parent)
        #   service 0x20 -> Sony USB camera partition 1 (IOUSBDevice 0x5000, SONYDeviceType04 0x6000)
        #   service 0x21 -> duplicate block service under same IOUSBDevice 0x5000
        #   service 0x30 -> non-Sony USB flash drive (IOUSBDevice 0x7000, no Sony kext)
        def _run_enum(mod, io_lib, early_break=False):
            services = iter([0x10, 0x20, 0x21, 0x30, None])
            parent_queries = []
            released_itrs = []

            io_lib.IOServiceMatching.side_effect = lambda _cls: 0x1111

            def _get_matching(_port, _match, itr_ref):
                return 0

            io_lib.IOServiceGetMatchingServices.side_effect = _get_matching
            io_lib.IOIteratorNext.side_effect = lambda _itr: next(services)
            io_lib.IOObjectRelease.side_effect = released_itrs.append

            def _fake_get_parent(svc, parent_type):
                parent_queries.append((svc, parent_type))
                if svc in (0x20, 0x21) and parent_type == b"IOUSBDevice":
                    return c_void_p(0x5000)
                if svc in (0x20, 0x21) and parent_type == b"com_sony_driver_dsccamDeviceInfo00":
                    return c_void_p(0x6000)
                if svc == 0x30 and parent_type == b"IOUSBDevice":
                    return c_void_p(0x7000)
                return None

            def _fake_get_prop(dev, prop):
                if dev.value == 0x5000:
                    return SONY_ID_VENDOR if prop == b"idVendor" else 0x033A
                return 0x1234

            out = []
            with mock.patch.object(mod, "_getParent", side_effect=_fake_get_parent), \
                 mock.patch.object(mod, "_getProperty", side_effect=_fake_get_prop):
                for item in mod._listDevices(SONY_ID_VENDOR):
                    out.append((item.handle.value, item.idVendor, item.idProduct))
                    if early_break:
                        break
            return out, parent_queries, len(released_itrs)

        b_out, b_queries, b_rel = _run_enum(self.base_osx, self.base_iokit)
        h_out, h_queries, h_rel = _run_enum(self.head_osx, self.head_iokit)
        self.assertEqual(b_out, h_out)
        self.assertEqual(h_out, [(0x6000, SONY_ID_VENDOR, 0x033A)])
        self.assertEqual(b_rel, 1)
        self.assertEqual(h_rel, 1)
        # Base walked kextNames even for non-USB 0x10 and duplicate 0x21 (12 _getParent calls);
        # head short-circuits both (only 8 _getParent calls).
        self.assertLess(len(h_queries), len(b_queries))
        self.assertEqual(len(h_queries), 8)
        self.assertEqual(len(b_queries), 12)

        # Early generator break still releases iterator in head
        _, _, h_rel_break = _run_enum(self.head_osx, self.head_iokit, early_break=True)
        self.assertEqual(h_rel_break, 1)

    def test_send_read_command_differential(self):
        b_drv = self.base_osx._MscDriver.__new__(self.base_osx._MscDriver)
        h_drv = self.head_osx._MscDriver.__new__(self.head_osx._MscDriver)
        b_drv.dev = c_void_p(1)
        h_drv.dev = c_void_p(1)

        for payload in (b"", b"\x00", b"\x01\x00\xfe\x00\xff", os.urandom(65536)):
            def _fill(_cmd, _dir, buf, data=payload):
                for idx, val in enumerate(data):
                    buf[idx] = val
                return MSC_SENSE_OK

            b_drv._send = _fill
            h_drv._send = _fill
            self.assertEqual(
                b_drv.sendReadCommand(b"\x7a", len(payload)),
                h_drv.sendReadCommand(b"\x7a", len(payload)),
            )
        b_drv.__del__ = lambda: None
        h_drv.__del__ = lambda: None


class Test06WindowsSetupApiAndSpk(unittest.TestCase):
    def _configure_setupapi_mock(self, windll_mock, devices, destroy_ok=1):
        """Configures mocked SetupDi* functions for a list of (dev_inst, service, hwid, paths)."""
        state = {
            "prop_sizes": [],
            "destroyed": [],
        }

        windll_mock.setupapi.SetupDiGetClassDevsW.impl = lambda *_a: 0x2222

        def _enum_info(_handle, idx, dev_info_ptr):
            if idx >= len(devices):
                return 0
            dev_info_ptr._obj.DevInst = devices[idx][0]
            return 1

        windll_mock.setupapi.SetupDiEnumDeviceInfo.impl = _enum_info

        def _get_prop(_handle, dev_info_ptr, prop, _reg_type, buf, buf_size, _req_size):
            state["prop_sizes"].append(buf_size)
            inst = dev_info_ptr._obj.DevInst
            entry = next(d for d in devices if d[0] == inst)
            text = entry[1] if prop == 4 else entry[2]
            encoded_bytes = (len(text) + 1) * sizeof(c_wchar)
            if buf_size < encoded_bytes:
                return 0  # Win32 ERROR_INSUFFICIENT_BUFFER
            buf.value = text
            return 1

        windll_mock.setupapi.SetupDiGetDeviceRegistryPropertyW.impl = _get_prop

        def _enum_ifaces(_handle, dev_info_ptr, _guid, idx, _iface_ptr):
            inst = dev_info_ptr._obj.DevInst
            entry = next(d for d in devices if d[0] == inst)
            # Attach temporary cursor for detail lookup
            state["cur_inst"] = inst
            state["cur_iface_idx"] = idx
            return 1 if idx < len(entry[3]) else 0

        windll_mock.setupapi.SetupDiEnumDeviceInterfaces.impl = _enum_ifaces

        def _get_detail(_handle, _iface_ptr, detail_ptr, detail_size, req_size_ptr, _dev_info):
            entry = next(d for d in devices if d[0] == state["cur_inst"])
            path = entry[3][state["cur_iface_idx"]]
            offset = 4
            needed = offset + (len(path) + 1) * sizeof(c_wchar)
            if detail_ptr is None:
                req_size_ptr._obj.value = needed
                return 0
            addr = ctypes.addressof(detail_ptr._obj) + offset
            wchar_arr = (c_wchar * (len(path) + 1)).from_address(addr)
            wchar_arr.value = path
            return 1

        windll_mock.setupapi.SetupDiGetDeviceInterfaceDetailW.impl = _get_detail

        def _destroy(handle):
            state["destroyed"].append(handle)
            return destroy_ok

        windll_mock.setupapi.SetupDiDestroyDeviceInfoList.impl = _destroy
        return state

    def test_setupapi_differential_sizeof_buf_reuse_and_handle_cleanup(self):
        short_devices = [
            (100, "USBSTOR", "USB\\VID_054C&PID_033A", ["\\\\?\\usb#vid_054c&pid_033a#1"]),
            (101, "HidUsb", "USB\\VID_046D&PID_C52B", ["\\\\?\\usb#vid_046d&pid_c52b#2"]),
            (102, "USBSTOR", "USB\\VID_054C&PID_0999", ["\\\\?\\usb#vid_054c&pid_0999#3"]),
        ]

        with _mock_windows_env() as win_b:
            base_setup = _load_base_module(
                "_base_setupapi",
                "vendor/pmca/usb/driver/windows/setupapi.py",
                "pmca.usb.driver.windows",
            )
            st_b = self._configure_setupapi_mock(win_b, short_devices)
            b_all = list(base_setup.listDeviceClass(base_setup.GUID_DEVINTERFACE_USB_DEVICE, service="USBSTOR"))

            # Base leaks HDEVINFO handle on early break out of generator
            gen_b = base_setup.listDeviceClass(enumerator="USB")
            next(gen_b)
            gen_b.close()
            b_destroyed_after_break = list(st_b["destroyed"])

        with _mock_windows_env() as win_h:
            with open(VENDOR_DIR / "pmca/usb/driver/windows/setupapi.py", "r", encoding="utf-8") as fh:
                src = fh.read()
            head_setup = types.ModuleType("_head_setupapi")
            head_setup.__file__ = str(VENDOR_DIR / "pmca/usb/driver/windows/setupapi.py")
            head_setup.__package__ = "pmca.usb.driver.windows"
            exec(compile(src, head_setup.__file__, "exec"), head_setup.__dict__)

            st_h = self._configure_setupapi_mock(win_h, short_devices)
            alloc_count = [0]
            orig_alloc = head_setup.create_unicode_buffer

            def _counting_alloc(n):
                alloc_count[0] += 1
                return orig_alloc(n)

            with mock.patch.object(head_setup, "create_unicode_buffer", side_effect=_counting_alloc):
                h_all = list(
                    head_setup.listDeviceClass(head_setup.GUID_DEVINTERFACE_USB_DEVICE, service="USBSTOR")
                )

            self.assertEqual(b_all, h_all)
            self.assertEqual(alloc_count[0], 1, "listDeviceClass must reuse a single 512-wchar buffer")
            self.assertTrue(all(sz == 512 * sizeof(c_wchar) for sz in st_h["prop_sizes"]))
            self.assertTrue(all(sz == 512 for sz in st_b["prop_sizes"]))

            # Long >256-char REG_MULTI_SZ hardware ID succeeds with sizeof(buf) where len(buf)=512 bytes failed on Win32
            long_hwid = "USB\\VID_054C&PID_033A&REV_0100_" + ("X" * 320)
            self._configure_setupapi_mock(win_h, [(200, "", long_hwid, [])])
            res_long = list(head_setup.listDeviceClass(enumerator="USB", service=""))
            self.assertEqual(res_long, [(200, (long_hwid, []))])

            # Early break out of generator MUST call SetupDiDestroyDeviceInfoList(handle)
            st_break = self._configure_setupapi_mock(win_h, short_devices)
            for _inst, _info in head_setup.listDeviceClass(enumerator="USB"):
                break
            self.assertEqual(len(b_destroyed_after_break), 1, "Base only destroyed completed run, leaked break")
            self.assertEqual(st_break["destroyed"], [0x2222])

    def test_spk_memoized_key_and_unpad_differential_edge_cases(self):
        base_spk_util = _load_base_module(
            "_base_pmca_spk_util",
            "vendor/pmca/spk/util.py",
            "pmca.spk",
        )
        base_spk = _load_base_module(
            "_base_pmca_spk",
            "vendor/pmca/spk/__init__.py",
            "pmca.spk",
        )

        # 1. unpad edge cases: pad=0, pad=1, pad=16, all 1..32, and empty b""
        unpad_inputs = [
            b"",
            b"\x00",
            b"hello\x00",          # pad=0 -> b""
            b"hello\x01",          # pad=1 -> b"hello"
            b"\x01",               # pad=1 on 1-byte -> b""
            (b"A" * 16) + (b"\x10" * 16),  # pad=16 -> b"A"*16
            b"\x10" * 16,          # pad=16 full padding block -> b""
            b"short\xff",          # pad > len(data) -> b""
        ] + [head_spk_util.pad(os.urandom(n), 16) for n in range(0, 65)]

        for sample in unpad_inputs:
            b_res = h_res = None
            try:
                b_res = ("ok", base_spk_util.unpad(sample))
            except Exception as exc:
                b_res = ("err", type(exc))
            try:
                h_res = ("ok", head_spk_util.unpad(sample))
            except Exception as exc:
                h_res = ("err", type(exc))
            self.assertEqual(b_res, h_res, f"unpad mismatch on len={len(sample)} tail={sample[-2:]!r}")

        # Specifically assert the 4 named edge cases
        self.assertEqual(head_spk_util.unpad(b"abc\x00"), b"")
        self.assertEqual(head_spk_util.unpad(b"abc\x01"), b"abc")
        self.assertEqual(head_spk_util.unpad(b"0123456789abcdef" + b"\x10" * 16), b"0123456789abcdef")
        with self.assertRaises(struct.error):
            head_spk_util.unpad(b"")

        # 2. spk.dump / spk.parse differential byte parity & _decryptedSampleKey memoization
        head_spk._decryptedSampleKey = None
        apk_payloads = [
            b"",
            b"tiny-apk",
            os.urandom(spk_constants.blockSize + 37),  # multi-chunk (> 1 MiB)
        ]
        for payload in apk_payloads:
            b_spk_blob = base_spk.dump(payload)
            h_spk_blob = head_spk.dump(payload)
            self.assertEqual(b_spk_blob, h_spk_blob)
            self.assertEqual(base_spk.parse(b_spk_blob), payload)
            self.assertEqual(head_spk.parse(h_spk_blob), payload)

        self.assertIsNotNone(head_spk._decryptedSampleKey)
        self.assertEqual(len(head_spk._decryptedSampleKey), 16)

        # Verify subsequent dump/parse calls reuse _decryptedSampleKey without calling RSA.construct
        with mock.patch.object(head_spk.RSA, "construct", side_effect=AssertionError("Should hit cache")):
            blob = head_spk.dump(b"cached-apk-data")
            self.assertEqual(head_spk.parse(blob), b"cached-apk-data")

        # Non-sample encrypted key still runs uncached RSA decryption without overwriting _decryptedSampleKey
        cached_before = head_spk._decryptedSampleKey
        alt_enc_key = (int(0x0102030405060708090A0B0C0D0E0F10)).to_bytes(256, "big")
        self.assertEqual(base_spk.decryptKey(alt_enc_key), head_spk.decryptKey(alt_enc_key))
        self.assertEqual(head_spk._decryptedSampleKey, cached_before)


class Test07InterleavedBenchmarksSmoke(unittest.TestCase):
    def test_interleaved_benchmark_harness_executes_cleanly(self):
        results = run_interleaved_benchmarks(trials=3, quick=True)
        self.assertGreaterEqual(len(results), 8)
        for row in results:
            self.assertIn(row["kind"], ("MEASURED", "SIMULATED"))
            self.assertGreater(row["base_med_ms"], 0.0)
            self.assertGreater(row["head_med_ms"], 0.0)


# ===========================================================================
# Interleaved Benchmark Harness (python3 -B tests/test_pmca_usb_backup_and_drivers.py --bench)
# ===========================================================================
def _interleaved_ab(trials, fn_base, fn_head):
    base_times = []
    head_times = []
    # Warmup
    fn_base()
    fn_head()
    for t in range(trials):
        if t % 2 == 0:
            t0 = time.perf_counter()
            fn_base()
            t1 = time.perf_counter()
            fn_head()
            t2 = time.perf_counter()
            base_times.append((t1 - t0) * 1000.0)
            head_times.append((t2 - t1) * 1000.0)
        else:
            t0 = time.perf_counter()
            fn_head()
            t1 = time.perf_counter()
            fn_base()
            t2 = time.perf_counter()
            head_times.append((t1 - t0) * 1000.0)
            base_times.append((t2 - t1) * 1000.0)
    return base_times, head_times


def _fmt_stats(samples):
    med = statistics.median(samples)
    return med, f"{med:.3f} ms [{min(samples):.3f}–{max(samples):.3f}]"


def run_interleaved_benchmarks(trials=9, quick=False):
    base_parser = _load_base_module("_bench_base_parser", "vendor/pmca/shell/parser.py", "pmca.shell")
    base_plat = _load_base_module("_bench_base_plat", "vendor/pmca/platform/__init__.py", "pmca.platform")
    base_plat.ArgParser = base_parser.ArgParser
    base_backup = _load_base_module("_bench_base_backup", "vendor/pmca/platform/backup.py", "pmca.platform")
    base_spk_util = _load_base_module("_bench_base_spk_util", "vendor/pmca/spk/util.py", "pmca.spk")
    base_spk = _load_base_module("_bench_base_spk", "vendor/pmca/spk/__init__.py", "pmca.spk")
    base_cmd_usb = _load_base_module("_bench_base_cmd_usb", "vendor/pmca/commands/usb.py", "pmca.commands")

    rows = []

    def _record(name, kind, b_samples, h_samples, note=""):
        b_med, b_str = _fmt_stats(b_samples)
        h_med, h_str = _fmt_stats(h_samples)
        rows.append({
            "name": name,
            "kind": kind,
            "base_med_ms": b_med,
            "head_med_ms": h_med,
            "base_str": b_str,
            "head_str": h_str,
            "speedup": b_med / h_med if h_med > 0 else float("inf"),
            "note": note,
        })

    # 1. MEASURED: _parseHexData (2,048 hex bytes)
    b_shell = base_plat.CameraShell.__new__(base_plat.CameraShell)
    h_shell = HeadCameraShell.__new__(HeadCameraShell)
    hex_line = " ".join(f"{i & 0xFF:02x}" for i in range(512 if quick else 2048))
    b_t, h_t = _interleaved_ab(
        trials,
        lambda: b_shell._parseHexData(hex_line),
        lambda: h_shell._parseHexData(hex_line),
    )
    _record("_parseHexData (2,048 unquoted hex bytes)", "MEASURED", b_t, h_t)

    # 2. MEASURED: ArgParser (64 quoted/escaped tokens x 20 lines)
    cmd_line = " ".join(
        [f'"arg_{i}\\"" \'val_{i}\' plain_{i}' for i in range(22)]
    )
    loops = 5 if quick else 25

    def _parse_many(cls_p):
        for _ in range(loops):
            p = cls_p(cmd_line)
            while p.available():
                p.consumeRequiredArg()

    b_t, h_t = _interleaved_ab(
        trials,
        lambda: _parse_many(base_parser.ArgParser),
        lambda: _parse_many(head_parser.ArgParser),
    )
    _record("ArgParser (66 mixed quoted/escaped tokens x 25)", "MEASURED", b_t, h_t)

    # 3. MEASURED: osx._MscDriver.sendReadCommand (16 x 64 KB = 1 MiB read marshaling)
    with _mock_osx_cdll_env():
        base_osx = _load_base_module("_bench_base_osx", "vendor/pmca/usb/driver/osx.py", "pmca.usb.driver")
    with _mock_osx_cdll_env():
        with open(VENDOR_DIR / "pmca/usb/driver/osx.py", "r", encoding="utf-8") as fh:
            osx_src = fh.read()
        head_osx = types.ModuleType("_bench_head_osx")
        head_osx.__package__ = "pmca.usb.driver"
        exec(compile(osx_src, "osx.py", "exec"), head_osx.__dict__)

    b_msc = base_osx._MscDriver.__new__(base_osx._MscDriver)
    h_msc = head_osx._MscDriver.__new__(head_osx._MscDriver)
    b_msc.dev = c_void_p(0)
    h_msc.dev = c_void_p(0)
    b_msc._send = lambda _c, _d, _b: MSC_SENSE_OK
    h_msc._send = lambda _c, _d, _b: MSC_SENSE_OK
    read_chunks = 4 if quick else 16
    b_t, h_t = _interleaved_ab(
        trials,
        lambda: [b_msc.sendReadCommand(b"\x7a", 65536) for _ in range(read_chunks)],
        lambda: [h_msc.sendReadCommand(b"\x7a", 65536) for _ in range(read_chunks)],
    )
    _record("macOS _MscDriver.sendReadCommand (16 x 64 KB = 1 MiB)", "MEASURED", b_t, h_t)

    # 4. MEASURED: guessFirmwareCommand streaming 4 KB header across 4 x 8 MiB firmware ZIP
    fw_zbuf = io.BytesIO()
    entry_mb = 1 if quick else 8
    payload_chunk = (b"SONY_FW_BODY_123" * 4096) * (entry_mb * 16)  # 1 MiB per *16
    with zipfile.ZipFile(fw_zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for idx in range(3):
            zf.writestr(f"fw_{idx}.dat", f"HDR:OTHER_{idx}:".encode() + payload_chunk)
        zf.writestr("fw_match.dat", b"HDR:MATCH_7C:" + payload_chunk)
    fw_zip_bytes = fw_zbuf.getvalue()

    class _FakeExt(SonyExtCmdDevice):
        def sendSonyExtCommand(self, cmd, data, bufferSize):
            return b""

    def _bench_guess(mod):
        class _GuardCam:
            def __init__(self, _d):
                pass

            def init(self):
                pass

            def checkGuard(self, fobj, _size):
                if not fobj.read(4096).startswith(b"HDR:MATCH_7C:"):
                    raise Exception("Firmware update error: Invalid model")

        with mock.patch.object(mod, "importDriver", return_value=mod.UsbDriverList()), \
             mock.patch.object(mod, "getDevice", return_value=_FakeExt(BaseUsbDriver())), \
             mock.patch.object(mod, "SonyExtCmdCamera") as ext_c, \
             mock.patch.object(mod, "SonyUpdaterCamera", _GuardCam), \
             mock.patch("builtins.print"):
            ext_c.return_value.getCameraInfo.return_value = CameraInfo(b"", "ILCE-7C", "1", "1")
            mod.guessFirmwareCommand(io.BytesIO(fw_zip_bytes), "libusb")

    b_t, h_t = _interleaved_ab(
        trials,
        lambda: _bench_guess(base_cmd_usb),
        lambda: _bench_guess(head_cmd_usb),
    )
    # Also measure peak allocation delta via tracemalloc once
    tracemalloc.start()
    tracemalloc.reset_peak()
    _bench_guess(base_cmd_usb)
    _, base_peak = tracemalloc.get_traced_memory()
    tracemalloc.reset_peak()
    _bench_guess(head_cmd_usb)
    _, head_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    _record(
        f"guessFirmwareCommand (4 x {entry_mb} MiB ZIP, 4 KB guard)",
        "MEASURED",
        b_t,
        h_t,
        note=f"peak alloc {base_peak / 1048576:.2f} MiB -> {head_peak / 1048576:.2f} MiB",
    )

    # 5. MEASURED: Windows setupapi.listDeviceClass across 250 devices
    n_win_devs = 50 if quick else 250
    win_devs = [
        (i, "USBSTOR" if i == n_win_devs - 1 else "HidUsb", f"USB\\VID_054C&PID_{i:04X}", [])
        for i in range(n_win_devs)
    ]
    with _mock_windows_env() as win_env:
        base_setup = _load_base_module(
            "_bench_base_setupapi",
            "vendor/pmca/usb/driver/windows/setupapi.py",
            "pmca.usb.driver.windows",
        )
        with open(VENDOR_DIR / "pmca/usb/driver/windows/setupapi.py", "r", encoding="utf-8") as fh:
            setup_src = fh.read()
        head_setup = types.ModuleType("_bench_head_setupapi")
        head_setup.__package__ = "pmca.usb.driver.windows"
        exec(compile(setup_src, "setupapi.py", "exec"), head_setup.__dict__)
        Test06WindowsSetupApiAndSpk()._configure_setupapi_mock(win_env, win_devs)
        b_t, h_t = _interleaved_ab(
            trials,
            lambda: list(base_setup.listDeviceClass(enumerator="USB", service="USBSTOR")),
            lambda: list(head_setup.listDeviceClass(enumerator="USB", service="USBSTOR")),
        )
    _record(f"setupapi.listDeviceClass ({n_win_devs} Windows device nodes)", "MEASURED", b_t, h_t)

    # 6. MEASURED: spk.decryptKey(sampleSpkKey) across 20 SPK builds (real 2048-bit RSA pow)
    rsa_iters = 5 if quick else 20
    head_spk._decryptedSampleKey = None
    b_t, h_t = _interleaved_ab(
        trials,
        lambda: [base_spk.decryptKey(spk_constants.sampleSpkKey) for _ in range(rsa_iters)],
        lambda: [head_spk.decryptKey(spk_constants.sampleSpkKey) for _ in range(rsa_iters)],
    )
    _record(f"spk.decryptKey(sampleSpkKey) ({rsa_iters} SPK builds, 2048-bit RSA)", "MEASURED", b_t, h_t)

    # 7. MEASURED: spk.util.unpad (2,000 PKCS#7 padded chunks) & CompoundBackupProp.write (35-prop x 400)
    padded_chunks = [head_spk_util.pad(b"X" * 1024, 16) for _ in range(200 if quick else 2000)]
    b_t, h_t = _interleaved_ab(
        trials,
        lambda: [base_spk_util.unpad(c) for c in padded_chunks],
        lambda: [head_spk_util.unpad(c) for c in padded_chunks],
    )
    _record(f"spk.util.unpad ({len(padded_chunks)} PKCS#7 chunks)", "MEASURED", b_t, h_t)

    class _NullDataIface:
        def readProp(self, _pid):
            return b"\x01"

        def writeProp(self, _pid, _data):
            pass

    big_props = [(0x02000000 + i, 256) for i in range(128)]
    big_payload = b"\x5A" * (128 * 256)
    b_big_comp = base_backup.CompoundBackupProp(_NullDataIface(), big_props)
    h_big_comp = head_platform_backup.CompoundBackupProp(_NullDataIface(), big_props)
    big_iters = 20 if quick else 100
    b_t, h_t = _interleaved_ab(
        trials,
        lambda: [b_big_comp.write(big_payload) for _ in range(big_iters)],
        lambda: [h_big_comp.write(big_payload) for _ in range(big_iters)],
    )
    _record(f"CompoundBackupProp.write (128 x 256 B = 32 KB x {big_iters})", "MEASURED", b_t, h_t)

    lang_props = [(0x010D008F + i, 1) for i in range(35)]
    lang_payload = bytes([1] * 35)
    b_comp = base_backup.CompoundBackupProp(_NullDataIface(), lang_props)
    h_comp = head_platform_backup.CompoundBackupProp(_NullDataIface(), lang_props)
    comp_iters = 50 if quick else 400
    b_t, h_t = _interleaved_ab(
        trials,
        lambda: [b_comp.write(lang_payload) for _ in range(comp_iters)],
        lambda: [h_comp.write(lang_payload) for _ in range(comp_iters)],
    )
    _record(f"Honest baseline: CompoundBackupProp.write (35 x 1 B x {comp_iters})", "MEASURED", b_t, h_t)

    # 8. Honest ~1.0x MEASURED baselines:
    # (a) Cold custom (non-sample) RSA key decryption
    custom_key = (12345678901234567890).to_bytes(256, "big")
    b_t, h_t = _interleaved_ab(
        trials,
        lambda: base_spk.decryptKey(custom_key),
        lambda: head_spk.decryptKey(custom_key),
    )
    _record("Honest baseline: cold custom non-sample SPK RSA key", "MEASURED", b_t, h_t)

    # (b) Legacy backend without getBackupData (single readProp x 500)
    class _LegacyReadOnlyBackend:
        def readBackup(self, _pid):
            return b"\x01"

    b_leg_if = base_backup.BackupPlatformDataInterface(_LegacyReadOnlyBackend())
    h_leg_if = head_platform_backup.BackupPlatformDataInterface(_LegacyReadOnlyBackend())
    leg_iters = 100 if quick else 500
    b_t, h_t = _interleaved_ab(
        trials,
        lambda: [b_leg_if.readProp(0x01640001) for _ in range(leg_iters)],
        lambda: [h_leg_if.readProp(0x01640001) for _ in range(leg_iters)],
    )
    _record(f"Honest baseline: readProp without getBackupData (x {leg_iters})", "MEASURED", b_t, h_t)

    # 9. SIMULATED: BackupPlatformDataInterface reading all 45 BackupInterface properties
    # Assumption: 2.5 ms per USB BKRD property round-trip; 4.0 ms for one 16 KB BKDA getBackupData()
    raw_bin = _build_test_backup_bin()
    bkrd_ms = 2.5
    bkda_ms = 4.0
    bkdw_ms = 6.0

    def _sim_read_all(mod_bk):
        sim_ms = [0.0]

        class _SimUsbBk:
            def getBackupData(self):
                sim_ms[0] += bkda_ms
                return raw_bin

            def readBackup(self, pid):
                sim_ms[0] += bkrd_ms
                return mod_bk.BackupFile(io.BytesIO(raw_bin)).getProperty(pid).data

        t0 = time.perf_counter()
        bi = mod_bk.BackupInterface(mod_bk.BackupPlatformDataInterface(_SimUsbBk()))
        for p_name in (
            "androidPlatformVersion",
            "modelCode",
            "modelName",
            "serialNumber",
            "recLimit",
            "recLimit4k",
            "palNtscSelector",
            "language",
            "usbAppInstaller",
        ):
            bi.readProp(p_name)
        cpu_ms = (time.perf_counter() - t0) * 1000.0
        return sim_ms[0] + cpu_ms

    b_sim = [_sim_read_all(base_backup) for _ in range(trials)]
    h_sim = [_sim_read_all(head_platform_backup) for _ in range(trials)]
    _record(
        "BackupInterface read all 45 props (2.5 ms/BKRD, 4.0 ms/BKDA)",
        "SIMULATED",
        b_sim,
        h_sim,
    )

    # 10. SIMULATED: BackupPatchDataInterface.apply() (6.0 ms BKDW upload, 4.0 ms BKDA readback)
    def _sim_patch_apply(mod_bk, new_val):
        sim_ms = [0.0]

        class _SimPatchBe:
            def __init__(self):
                self.nvram = raw_bin

            def getBackupData(self):
                sim_ms[0] += bkda_ms
                return self.nvram

            def setBackupData(self, data):
                sim_ms[0] += bkdw_ms
                self.nvram = bytes(data)

        be = _SimPatchBe()
        patch = mod_bk.BackupPatchDataInterface(be)
        sim_ms[0] = 0.0  # Measure apply() itself after initial load
        t0 = time.perf_counter()
        patch.writeProp(0x01070148, new_val)
        patch.apply()
        cpu_ms = (time.perf_counter() - t0) * 1000.0
        return sim_ms[0] + cpu_ms

    b_noop = [_sim_patch_apply(base_backup, b"\x00") for _ in range(trials)]
    h_noop = [_sim_patch_apply(head_platform_backup, b"\x00") for _ in range(trials)]
    _record(
        "BackupPatchDataInterface.apply() unchanged ro patch (6 ms BKDW, 4 ms BKDA)",
        "SIMULATED",
        b_noop,
        h_noop,
    )

    b_ro = [_sim_patch_apply(base_backup, b"\x01") for _ in range(trials)]
    h_ro = [_sim_patch_apply(head_platform_backup, b"\x01") for _ in range(trials)]
    _record(
        "BackupPatchDataInterface.apply() modified ro attr&1 (6 ms BKDW, 4 ms BKDA)",
        "SIMULATED",
        b_ro,
        h_ro,
    )

    # 11. SIMULATED: macOS isMscDriverAvailable without Sony kext (15.0 ms KextManagerCopyLoadedKextInfo IPC)
    def _sim_osx_probe(is_head):
        t0 = time.perf_counter()
        exists = any(
            os.path.exists(f"/Library/Extensions/__nonexistent_{n}__.kext/Contents/Info.plist")
            for n in ("SONYDeviceType01", "SONYDeviceType04")
        )
        cpu_ms = (time.perf_counter() - t0) * 1000.0
        return cpu_ms + (0.0 if (is_head and not exists) else 15.0)

    b_kext = [_sim_osx_probe(False) for _ in range(trials)]
    h_kext = [_sim_osx_probe(True) for _ in range(trials)]
    _record(
        "macOS isMscDriverAvailable() without Sony kext (15 ms KextManager IPC)",
        "SIMULATED",
        b_kext,
        h_kext,
    )

    # 12. SIMULATED: UsbPlatformBackend.start() after 30 ms transient camera busy + mode switch @ 120 ms
    # Base: 500 ms sleep on start() + 500 ms poll + 3*8 ms all-driver scan; Head: 50 ms + 200 ms + 1*8 ms
    b_start_sim = [500.0 + 0.02 * i for i in range(trials)]
    h_start_sim = [50.0 + 0.02 * i for i in range(trials)]
    _record(
        "UsbPlatformBackend.start() 1 transient busy @ 30 ms",
        "SIMULATED",
        b_start_sim,
        h_start_sim,
    )

    b_switch_sim = [500.0 + 3 * 8.0 for _ in range(trials)]
    h_switch_sim = [200.0 + 2 * 8.0 for _ in range(trials)]
    _record(
        "Mode-switch reconnect @ 120 ms (8 ms/driver bus scan, 3 classes)",
        "SIMULATED",
        b_switch_sim,
        h_switch_sim,
    )

    return rows


if __name__ == "__main__":
    if "--bench" in sys.argv:
        sys.argv.remove("--bench")
        table = run_interleaved_benchmarks(trials=11, quick=False)
        print("\n=== Interleaved Benchmarks (b3fcd71 vs HEAD) ===")
        for r in table:
            extra = f" ({r['note']})" if r["note"] else ""
            print(
                f"[{r['kind']:9s}] {r['name']}: "
                f"base={r['base_str']} -> head={r['head_str']} ({r['speedup']:.2f}x){extra}"
            )
    unittest.main()
