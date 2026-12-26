"""Unit and interop tests for PMCA driver memoization, zero-copy SonySenserCamera,
SPK RSA/AES-ECB fast path, lazy pmca.platform & CameraShell.tweak() dirty guard,
and BackupPatchDataInterface property-size memoization.

SAFETY: Stubs usb, usb.core, usb.util, usb.backend, usb.backend.libusb1,
usb.backend.libusb0, usb.backend.openusb, and libusb_package in sys.modules
with usb.core.find raising RuntimeError("REAL USB BLOCKED") BEFORE importing
any project module.
"""

import sys

sys.dont_write_bytecode = True


def _blocked_usb(*_args, **_kwargs):
    raise RuntimeError("REAL USB BLOCKED")


def _install_usb_hardware_block():
    import types

    usb_mod = types.ModuleType("usb")
    usb_core = types.ModuleType("usb.core")
    usb_util = types.ModuleType("usb.util")
    usb_backend = types.ModuleType("usb.backend")
    usb_libusb1 = types.ModuleType("usb.backend.libusb1")
    usb_libusb0 = types.ModuleType("usb.backend.libusb0")
    usb_openusb = types.ModuleType("usb.backend.openusb")
    libusb_pkg = types.ModuleType("libusb_package")

    class BlockedUSBError(OSError):
        pass

    usb_core.USBError = BlockedUSBError
    usb_core.find = _blocked_usb

    usb_util.CTRL_OUT = 0x00
    usb_util.CTRL_IN = 0x80
    usb_util.CTRL_TYPE_CLASS = 0x20
    usb_util.CTRL_TYPE_VENDOR = 0x40
    usb_util.CTRL_RECIPIENT_INTERFACE = 0x01
    usb_util.CTRL_RECIPIENT_OTHER = 0x03
    usb_util.ENDPOINT_IN = 0x80
    usb_util.ENDPOINT_OUT = 0x00
    usb_util.ENDPOINT_TYPE_BULK = 0x02
    usb_util.dispose_resources = _blocked_usb
    usb_util.endpoint_direction = _blocked_usb
    usb_util.endpoint_type = _blocked_usb

    usb_libusb1.get_backend = _blocked_usb
    usb_libusb0.get_backend = _blocked_usb
    usb_openusb.get_backend = _blocked_usb
    libusb_pkg.find = _blocked_usb
    libusb_pkg.find_library = _blocked_usb
    libusb_pkg.get_libusb1_backend = _blocked_usb

    usb_mod.core = usb_core
    usb_mod.util = usb_util
    usb_mod.backend = usb_backend
    usb_backend.libusb1 = usb_libusb1
    usb_backend.libusb0 = usb_libusb0
    usb_backend.openusb = usb_openusb

    for name, mod in (
        ("usb", usb_mod),
        ("usb.core", usb_core),
        ("usb.util", usb_util),
        ("usb.backend", usb_backend),
        ("usb.backend.libusb1", usb_libusb1),
        ("usb.backend.libusb0", usb_libusb0),
        ("usb.backend.openusb", usb_openusb),
        ("libusb_package", libusb_pkg),
    ):
        sys.modules[name] = mod


# Install USB hardware block BEFORE adding vendor/ or importing project modules.
_install_usb_hardware_block()

from array import array
import contextlib
import functools
import hashlib
import hmac
import io
import os
from pathlib import Path
import struct
import subprocess
import types
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = REPO_ROOT / "vendor"
if str(VENDOR_DIR) not in sys.path:
    sys.path.insert(0, str(VENDOR_DIR))


class _DeterministicAesEcb:
    """Reversible 16-byte Feistel block cipher supporting PyCryptodome's
    optional `output=` buffer keyword for zero-copy in-place tests.
    """

    def __init__(self, key, allow_output=True, require_bytes=False):
        raw_key = bytes(key)
        if len(raw_key) not in (16, 24, 32):
            raise ValueError("Invalid AES key size")
        self._allow_output = allow_output
        self._require_bytes = require_bytes
        k0 = hashlib.blake2s(raw_key, person=b"aes-r0", digest_size=8).digest()
        k1 = hashlib.blake2s(raw_key, person=b"aes-r1", digest_size=8).digest()
        self._k0 = struct.unpack("<Q", k0)[0]
        self._k1 = struct.unpack("<Q", k1)[0]

    @staticmethod
    def _mix(val, subkey):
        x = (val ^ subkey) & 0xFFFFFFFFFFFFFFFF
        x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
        x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
        return (x ^ (x >> 31)) & 0xFFFFFFFFFFFFFFFF

    def encrypt(self, plaintext, output=None):
        if output is not None and not self._allow_output:
            raise TypeError("encrypt() got an unexpected keyword argument 'output'")
        if self._require_bytes and not isinstance(plaintext, bytes):
            raise TypeError("Expected bytes")
        mv = memoryview(plaintext)
        if mv.itemsize != 1 or mv.ndim != 1:
            mv = mv.cast("B")
        n = len(mv)
        if n % 16 != 0:
            mv.release()
            raise ValueError("Data must be padded to 16 byte boundary in ECB mode")
        dst = bytearray(n) if output is None else None
        dst_mv = memoryview(dst if output is None else output)
        if len(dst_mv) != n:
            dst_mv.release()
            mv.release()
            raise ValueError("Output buffer size mismatch")
        k0, k1 = self._k0, self._k1
        mix = self._mix
        pack_into = struct.pack_into
        off = 0
        for left, right in struct.iter_unpack("<QQ", mv):
            left ^= mix(right, k0)
            right ^= mix(left, k1)
            pack_into("<QQ", dst_mv, off, left, right)
            off += 16
        dst_mv.release()
        mv.release()
        return bytes(dst) if output is None else None

    def decrypt(self, ciphertext, output=None):
        if output is not None and not self._allow_output:
            raise TypeError("decrypt() got an unexpected keyword argument 'output'")
        if self._require_bytes and not isinstance(ciphertext, bytes):
            raise TypeError("Expected bytes")
        mv = memoryview(ciphertext)
        if mv.itemsize != 1 or mv.ndim != 1:
            mv = mv.cast("B")
        n = len(mv)
        if n % 16 != 0:
            mv.release()
            raise ValueError("Data must be padded to 16 byte boundary in ECB mode")
        dst = bytearray(n) if output is None else None
        dst_mv = memoryview(dst if output is None else output)
        if len(dst_mv) != n:
            dst_mv.release()
            mv.release()
            raise ValueError("Output buffer size mismatch")
        k0, k1 = self._k0, self._k1
        mix = self._mix
        pack_into = struct.pack_into
        off = 0
        for left, right in struct.iter_unpack("<QQ", mv):
            right ^= mix(left, k1)
            left ^= mix(right, k0)
            pack_into("<QQ", dst_mv, off, left, right)
            off += 16
        dst_mv.release()
        mv.release()
        return bytes(dst) if output is None else None


def _install_optional_stdlib_fallbacks():
    if "config" not in sys.modules:
        cfg = types.ModuleType("config")
        cfg.githubAppListUser = "stub-user"
        cfg.githubAppListRepo = "stub-repo"
        cfg.appengineServer = "stub.local"
        sys.modules["config"] = cfg

    has_crypto = False
    for pkg in ("Cryptodome", "Crypto"):
        try:
            __import__(f"{pkg}.Cipher.AES")
            __import__(f"{pkg}.PublicKey.RSA")
            __import__(f"{pkg}.Util.number")
            __import__(f"{pkg}.Hash.SHA256")
            has_crypto = True
            break
        except ImportError:
            continue

    if not has_crypto:
        crypto_pkg = types.ModuleType("Cryptodome")
        cipher_pkg = types.ModuleType("Cryptodome.Cipher")
        aes_mod = types.ModuleType("Cryptodome.Cipher.AES")
        pubkey_pkg = types.ModuleType("Cryptodome.PublicKey")
        rsa_mod = types.ModuleType("Cryptodome.PublicKey.RSA")
        util_pkg = types.ModuleType("Cryptodome.Util")
        num_mod = types.ModuleType("Cryptodome.Util.number")
        hash_pkg = types.ModuleType("Cryptodome.Hash")
        sha256_mod = types.ModuleType("Cryptodome.Hash.SHA256")
        hmac_mod = types.ModuleType("Cryptodome.Hash.HMAC")

        aes_mod.MODE_ECB = 1
        aes_mod.new = lambda key, mode=1: _DeterministicAesEcb(key, allow_output=True)

        class _StdlibRsa:
            def __init__(self, n, e):
                self.n = n
                self.e = e

            def encrypt(self, _plaintext, _k):
                raise NotImplementedError("PyCryptodome _encrypt path")

            def _encrypt(self, m_int):
                return pow(m_int, self.e, self.n)

        rsa_mod.construct = lambda tup: _StdlibRsa(tup[0], tup[1])
        num_mod.bytes_to_long = lambda b: int.from_bytes(b, "big")
        num_mod.long_to_bytes = lambda n: (
            b"\x00" if n == 0 else n.to_bytes((n.bit_length() + 7) // 8, "big")
        )
        sha256_mod.new = lambda data=b"": hashlib.sha256(data)
        hmac_mod.new = lambda key, msg=b"", digestmod=None: hmac.new(key, msg, hashlib.sha256)

        crypto_pkg.Cipher = cipher_pkg
        cipher_pkg.AES = aes_mod
        crypto_pkg.PublicKey = pubkey_pkg
        pubkey_pkg.RSA = rsa_mod
        crypto_pkg.Util = util_pkg
        util_pkg.number = num_mod
        crypto_pkg.Hash = hash_pkg
        hash_pkg.SHA256 = sha256_mod
        hash_pkg.HMAC = hmac_mod

        sys.modules.update(
            {
                "Cryptodome": crypto_pkg,
                "Cryptodome.Cipher": cipher_pkg,
                "Cryptodome.Cipher.AES": aes_mod,
                "Cryptodome.PublicKey": pubkey_pkg,
                "Cryptodome.PublicKey.RSA": rsa_mod,
                "Cryptodome.Util": util_pkg,
                "Cryptodome.Util.number": num_mod,
                "Cryptodome.Hash": hash_pkg,
                "Cryptodome.Hash.SHA256": sha256_mod,
                "Cryptodome.Hash.HMAC": hmac_mod,
            }
        )

    has_real_axml = True
    try:
        __import__("axmlparserpy.axmlprinter")
    except ImportError:
        has_real_axml = False
        axml_pkg = types.ModuleType("axmlparserpy")
        axml_pr = types.ModuleType("axmlparserpy.axmlprinter")

        class _StubAXMLPrinter:
            def __init__(self, raw):
                self._raw = bytes(raw) if raw else b""

            def getBuff(self):
                if self._raw.lstrip().startswith(b"<"):
                    return self._raw
                return b'<manifest package="com.example.test"/>'

        axml_pr.AXMLPrinter = _StubAXMLPrinter
        axml_pkg.axmlprinter = axml_pr
        sys.modules["axmlparserpy"] = axml_pkg
        sys.modules["axmlparserpy.axmlprinter"] = axml_pr

    has_real_asn1 = True
    try:
        __import__("asn1crypto.cms")
    except ImportError:
        has_real_asn1 = False
        asn1_pkg = types.ModuleType("asn1crypto")
        asn1_cms = types.ModuleType("asn1crypto.cms")
        asn1_cms.ContentInfo = types.SimpleNamespace(load=lambda _b: None)
        asn1_pkg.cms = asn1_cms
        sys.modules["asn1crypto"] = asn1_pkg
        sys.modules["asn1crypto.cms"] = asn1_cms

    try:
        __import__("yaml")
    except ImportError:
        yaml_mod = types.ModuleType("yaml")

        class SafeLoader:
            pass

        class CSafeLoader(SafeLoader):
            pass

        def _parse_docs(stream):
            text = stream.read() if hasattr(stream, "read") else str(stream)
            for raw_doc in text.split("\n---"):
                lines = [
                    ln
                    for ln in raw_doc.splitlines()
                    if ln.strip() and not ln.strip().startswith("#") and ln.strip() != "---"
                ]
                if not lines:
                    continue
                doc = {}
                cur = None
                for ln in lines:
                    if ln.startswith(" ") and cur is not None:
                        k, _, v = ln.strip().partition(":")
                        cur[k.strip()] = v.strip().strip("'\"")
                    else:
                        k, _, v = ln.partition(":")
                        k, v = k.strip(), v.strip()
                        if not v:
                            cur = {}
                            doc[k] = cur
                        else:
                            cur = None
                            doc[k] = v.strip("'\"")
                yield doc

        def load_all(stream, Loader=None):
            if Loader is None:
                raise TypeError("load_all() missing Loader")
            return _parse_docs(stream)

        yaml_mod.SafeLoader = SafeLoader
        yaml_mod.CSafeLoader = CSafeLoader
        yaml_mod.load_all = load_all
        yaml_mod.safe_load_all = lambda stream: load_all(stream, Loader=SafeLoader)
        yaml_mod.safe_load = lambda stream: next(_parse_docs(stream), None)
        yaml_mod.load = lambda stream, *_a, **_kw: next(_parse_docs(stream), None)
        sys.modules["yaml"] = yaml_mod

    try:
        __import__("tlslite")
    except ImportError:
        tlslite_mod = types.ModuleType("tlslite")

        class _StubTLSConnection:
            def __init__(self, sock=None):
                self.sock = sock

            def recv_into(self, _b):
                return 0

        tlslite_mod.TLSConnection = _StubTLSConnection
        tlslite_mod.X509CertChain = lambda: types.SimpleNamespace(parsePemList=lambda _c: None)
        tlslite_mod.parsePEMKey = lambda *_a, **_kw: None
        sys.modules["tlslite"] = tlslite_mod

    return has_real_axml, has_real_asn1


_HAD_REAL_AXML, _HAD_REAL_ASN1 = _install_optional_stdlib_fallbacks()

import pmca.backup as pmca_backup_raw
from pmca.commands import usb as usb_cmd
import pmca.platform as pmca_platform
from pmca.platform import backup as platform_backup
from pmca.platform import tweaks as platform_tweaks
import pmca.spk as pmca_spk
from pmca.spk import constants as spk_constants
from pmca.usb import sony as pmca_sony
from pmca.usb.sony import SonySenserCamera, SonySenserDevice

if not _HAD_REAL_AXML:
    sys.modules.pop("axmlparserpy.axmlprinter", None)
    sys.modules.pop("axmlparserpy", None)
if not _HAD_REAL_ASN1:
    sys.modules.pop("asn1crypto.cms", None)
    sys.modules.pop("asn1crypto", None)


def _build_bk4_image(prop_map, region="Overseas_CE", readonly_ids=frozenset()):
    """Construct a valid BK4 Backup.bin binary image containing `prop_map`
    (`{prop_id: bytes}`), including subsystem/property tables and checksum.
    """
    subsystems = {}
    for prop_id, val in prop_map.items():
        sub = prop_id >> 16
        idx = prop_id & 0xFFFF
        subsystems.setdefault(sub, {})[idx] = bytes(val)

    num_subsystems = (max(subsystems.keys()) + 1) if subsystems else 1
    sub_entries = []
    prop_entries = []
    data_chunks = []

    header_size = pmca_backup_raw.BackupHeader.size
    sub_table_size = num_subsystems * pmca_backup_raw.SubsystemTableEntry.size

    # Pre-count properties to compute dataOffset.
    total_props = 0
    for s in range(num_subsystems):
        s_props = subsystems.get(s)
        if s_props:
            total_props += max(s_props.keys()) + 1

    prop_table_size = total_props * pmca_backup_raw.PropertyTableEntryV4.size
    data_offset = (header_size + sub_table_size + prop_table_size + 15) & ~15

    cur_prop_ptr = 0
    cur_data_off = data_offset
    for s in range(num_subsystems):
        s_props = subsystems.get(s)
        if not s_props:
            sub_entries.append(
                pmca_backup_raw.SubsystemTableEntry.pack(numProperties=0, ptr=cur_prop_ptr)
            )
            continue
        count = max(s_props.keys()) + 1
        sub_entries.append(
            pmca_backup_raw.SubsystemTableEntry.pack(numProperties=count, ptr=cur_prop_ptr)
        )
        cur_prop_ptr += count
        for idx in range(count):
            full_id = (s << 16) | idx
            if idx not in s_props:
                prop_entries.append(
                    pmca_backup_raw.PropertyTableEntryV4.pack(attr=0, ptr=0xFFFFFFFF)
                )
            else:
                raw = s_props[idx]
                size = len(raw)
                assert 1 <= size < 0xFF
                attr = 1 if full_id in readonly_ids else 0
                ptr = (size << 24) | cur_data_off
                prop_entries.append(
                    pmca_backup_raw.PropertyTableEntryV4.pack(attr=attr, ptr=ptr)
                )
                data_chunks.append(raw)
                cur_data_off += size

    pad_before_data = data_offset - (header_size + sub_table_size + prop_table_size)
    data_blob = b"".join(data_chunks)
    header_zero_csum = pmca_backup_raw.BackupHeader.pack(
        magic=0x12345678,
        cookie=1,
        writeComp=1,
        revision=b"BK4\x00",
        numSubsystems=num_subsystems,
        numProperties=total_props,
        dataOffset=data_offset,
        dataSize=len(data_blob),
        checksum=0,
        id1=0,
        version=b"1.00".ljust(0x20, b"\x00"),
        region=region.encode("latin1").ljust(0x20, b"\x00"),
    )
    body = b"".join(sub_entries) + b"".join(prop_entries) + (b"\x00" * pad_before_data) + data_blob
    full = bytearray(header_zero_csum + body)
    checksum = sum(full[:0x20]) + sum(full[0x24:])
    struct.pack_into("<I", full, 0x20, checksum)
    return bytes(full)


class _FakeBackupBackend(pmca_platform.BackupPlatformBackend):
    def __init__(self, blob, region="Overseas_CE"):
        self.blob = bytes(blob)
        self.region = region
        self.set_data_calls = 0
        self.protection_calls = []

    def readBackup(self, prop_id):
        return pmca_backup_raw.BackupFile(io.BytesIO(self.blob)).getProperty(prop_id).data

    def writeBackup(self, prop_id, data):
        bf = pmca_backup_raw.BackupFile(io.BytesIO(self.blob))
        bf.setProperty(prop_id, data)
        bf.updateChecksum()
        self.blob = bf.file.getvalue()

    def syncBackup(self):
        pass

    def getBackupStatus(self):
        return (b"\x00" * 0x14) + self.region.encode("latin1") + b"\x00"

    def getBackupData(self):
        return self.blob

    def setBackupData(self, data):
        self.set_data_calls += 1
        self.blob = bytes(data)

    def setBackupProtection(self, enable):
        self.protection_calls.append(bool(enable))


def _default_tweak_props():
    props = {
        0x01660024: b"2.3.5\x00\x00\x00",
        0x00E70000: b"\x01\x02\x03\x04\x05",
        0x003E0005: b"ILCE-7C".ljust(16, b"\x00"),
        0x00E70003: b"\x12\x34\x56\x78",
        0x003C0373: b"\x00",
        0x003C0374: b"\x1d",
        0x003C0375: b"\x32",
        0x003C04B6: struct.pack("<H", 300),
        0x01070148: b"\x00",
        0x01640001: b"\x00",
    }
    ce_langs = [
        1, 0, 1, 1, 1, 1, 1, 0, 0, 0, 0, 1, 1, 0, 0, 1, 1, 1,
        1, 1, 1, 1, 0, 0, 0, 1, 0, 1, 0, 0, 0, 0, 0, 0, 0,
    ]
    for idx, enabled in enumerate(ce_langs):
        props[0x010D008F + idx] = bytes((1 if enabled else 2,))
    return props


class Test00UsbHardwareBlock(unittest.TestCase):
    def test_real_usb_is_hard_blocked(self):
        import usb.core

        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.core.find()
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


class Test01ImportDriverMemoAndDarwinKextSkip(unittest.TestCase):
    def setUp(self):
        usb_cmd.importDriver.__dict__.clear()

    def tearDown(self):
        usb_cmd.importDriver.__dict__.clear()

    @staticmethod
    def _make_ctx_cls(label):
        class _Ctx:
            name = label

            def __enter__(self):
                return self

            def __exit__(self, *_ex):
                return False

        return _Ctx

    def test_darwin_skips_osx_import_when_kext_absent_and_not_preloaded(self):
        fake_libusb = types.ModuleType("pmca.usb.driver.generic.libusb")
        fake_libusb.MscContext = self._make_ctx_cls("libusb-MSC")
        fake_libusb.MtpContext = self._make_ctx_cls("libusb-MTP")
        fake_libusb.VendorSpecificContext = self._make_ctx_cls("libusb-Vendor")

        saved_osx = sys.modules.pop("pmca.usb.driver.osx", None)
        try:
            with mock.patch.object(sys, "platform", "darwin"), mock.patch.dict(
                sys.modules, {"pmca.usb.driver.generic.libusb": fake_libusb}
            ), mock.patch.object(os.path, "exists", return_value=False) as ex_mock:
                buf1 = io.StringIO()
                with contextlib.redirect_stdout(buf1):
                    d1 = usb_cmd.importDriver(None)
                self.assertNotIn("pmca.usb.driver.osx", sys.modules)
                self.assertEqual(ex_mock.call_count, 2)
                self.assertEqual(
                    buf1.getvalue().splitlines(),
                    [
                        "Native driver not installed",
                        "Using drivers libusb-MSC, libusb-MTP, libusb-Vendor",
                    ],
                )

                buf2 = io.StringIO()
                with contextlib.redirect_stdout(buf2):
                    d2 = usb_cmd.importDriver(None)
                self.assertNotIn("pmca.usb.driver.osx", sys.modules)
                self.assertEqual(buf2.getvalue(), buf1.getvalue())
                # Fresh context instances on every call
                self.assertEqual(len(d1._contexts), 3)
                for c1, c2 in zip(d1._contexts, d2._contexts):
                    self.assertIsNot(c1, c2)
        finally:
            if saved_osx is not None:
                sys.modules["pmca.usb.driver.osx"] = saved_osx

    def test_preloaded_osx_mock_honored_memoized_and_auto_invalidated(self):
        fake_libusb = types.ModuleType("pmca.usb.driver.generic.libusb")
        fake_libusb.MscContext = self._make_ctx_cls("libusb-MSC")
        fake_libusb.MtpContext = self._make_ctx_cls("libusb-MTP")
        fake_libusb.VendorSpecificContext = self._make_ctx_cls("libusb-Vendor")

        fake_osx = types.ModuleType("pmca.usb.driver.osx")
        fake_osx.MscContext = self._make_ctx_cls("OS-X-MSC")
        calls = []

        def _avail_true():
            calls.append("T")
            return True

        fake_osx.isMscDriverAvailable = _avail_true

        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(
            os.path, "exists", return_value=False
        ), mock.patch.dict(
            sys.modules,
            {
                "pmca.usb.driver.osx": fake_osx,
                "pmca.usb.driver.generic.libusb": fake_libusb,
            },
        ):
            out1 = io.StringIO()
            with contextlib.redirect_stdout(out1):
                drv1 = usb_cmd.importDriver()
            out2 = io.StringIO()
            with contextlib.redirect_stdout(out2):
                drv2 = usb_cmd.importDriver()

            # Called once and memoized on 2nd call, even with kext plist absent on disk
            self.assertEqual(calls, ["T"])
            self.assertEqual(
                out1.getvalue().splitlines(),
                ["Using drivers OS-X-MSC, libusb-MTP, libusb-Vendor"],
            )
            self.assertEqual(out2.getvalue(), out1.getvalue())
            self.assertIsNot(drv1._contexts[0], drv2._contexts[0])

            # Mutating osx.isMscDriverAvailable invalidates memo cache automatically
            def _avail_false():
                calls.append("F")
                return False

            fake_osx.isMscDriverAvailable = _avail_false
            out3 = io.StringIO()
            with contextlib.redirect_stdout(out3):
                usb_cmd.importDriver()
            self.assertEqual(calls, ["T", "F"])
            self.assertEqual(
                out3.getvalue().splitlines(),
                [
                    "Native driver not installed",
                    "Using drivers libusb-MSC, libusb-MTP, libusb-Vendor",
                ],
            )

            # Replacing sys.modules entry invalidates memo cache automatically
            fake_libusb_v2 = types.ModuleType("pmca.usb.driver.generic.libusb")
            fake_libusb_v2.MscContext = self._make_ctx_cls("libusb2-MSC")
            fake_libusb_v2.MtpContext = self._make_ctx_cls("libusb2-MTP")
            fake_libusb_v2.VendorSpecificContext = self._make_ctx_cls("libusb2-Vendor")
            sys.modules["pmca.usb.driver.generic.libusb"] = fake_libusb_v2

            out4 = io.StringIO()
            with contextlib.redirect_stdout(out4):
                usb_cmd.importDriver()
            self.assertEqual(
                out4.getvalue().splitlines(),
                [
                    "Native driver not installed",
                    "Using drivers libusb2-MSC, libusb2-MTP, libusb2-Vendor",
                ],
            )

    def test_win32_linux_qemu_libusb_and_unknown_driver(self):
        fake_libusb = types.ModuleType("pmca.usb.driver.generic.libusb")
        fake_libusb.MscContext = self._make_ctx_cls("libusb-MSC")
        fake_libusb.MtpContext = self._make_ctx_cls("libusb-MTP")
        fake_libusb.VendorSpecificContext = self._make_ctx_cls("libusb-Vendor")

        fake_qemu = types.ModuleType("pmca.usb.driver.generic.qemu")
        fake_qemu.MscContext = self._make_ctx_cls("qemu-MSC")
        fake_qemu.MtpContext = self._make_ctx_cls("qemu-MTP")

        fake_wmsc = types.ModuleType("pmca.usb.driver.windows.msc")
        fake_wmsc.MscContext = self._make_ctx_cls("win-MSC")
        fake_wwpd = types.ModuleType("pmca.usb.driver.windows.wpd")
        fake_wwpd.MtpContext = self._make_ctx_cls("win-WPD")
        fake_wdrv = types.ModuleType("pmca.usb.driver.windows.driverless")
        fake_wdrv.VendorSpecificContext = self._make_ctx_cls("win-Driverless")

        with mock.patch.dict(
            sys.modules,
            {
                "pmca.usb.driver.generic.libusb": fake_libusb,
                "pmca.usb.driver.generic.qemu": fake_qemu,
                "pmca.usb.driver.windows.msc": fake_wmsc,
                "pmca.usb.driver.windows.wpd": fake_wwpd,
                "pmca.usb.driver.windows.driverless": fake_wdrv,
            },
        ):
            with mock.patch.object(sys, "platform", "linux"):
                out_lin = io.StringIO()
                with contextlib.redirect_stdout(out_lin):
                    usb_cmd.importDriver(None)
                self.assertEqual(
                    out_lin.getvalue().splitlines(),
                    [
                        "No native drivers available",
                        "Using drivers libusb-MSC, libusb-MTP, libusb-Vendor",
                    ],
                )

            with mock.patch.object(sys, "platform", "win32"):
                out_win = io.StringIO()
                with contextlib.redirect_stdout(out_win):
                    usb_cmd.importDriver(None)
                self.assertEqual(
                    out_win.getvalue().splitlines(),
                    [
                        "Using drivers win-MSC, win-WPD, win-Driverless, "
                        "libusb-MSC, libusb-MTP, libusb-Vendor"
                    ],
                )

                out_q = io.StringIO()
                with contextlib.redirect_stdout(out_q):
                    usb_cmd.importDriver("qemu")
                self.assertEqual(
                    out_q.getvalue().splitlines(),
                    ["Using drivers qemu-MSC, qemu-MTP"],
                )

                out_lu = io.StringIO()
                with contextlib.redirect_stdout(out_lu):
                    usb_cmd.importDriver("libusb")
                self.assertEqual(
                    out_lu.getvalue().splitlines(),
                    ["Using drivers libusb-MSC, libusb-MTP, libusb-Vendor"],
                )

                with self.assertRaisesRegex(Exception, "Unknown driver"):
                    usb_cmd.importDriver("nonexistent")

    def test_darwin_kext_present_on_disk_imports_osx_driver(self):
        fake_libusb = types.ModuleType("pmca.usb.driver.generic.libusb")
        fake_libusb.MscContext = self._make_ctx_cls("libusb-MSC")
        fake_libusb.MtpContext = self._make_ctx_cls("libusb-MTP")
        fake_libusb.VendorSpecificContext = self._make_ctx_cls("libusb-Vendor")

        fake_osx = types.ModuleType("pmca.usb.driver.osx")
        fake_osx.MscContext = self._make_ctx_cls("OS-X-MSC")
        fake_osx.isMscDriverAvailable = lambda: True

        orig_import = __import__

        def _intercept_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name.endswith("usb.driver.osx") or (level == 2 and name == "usb.driver.osx"):
                sys.modules["pmca.usb.driver.osx"] = fake_osx
                return fake_osx
            return orig_import(name, globals, locals, fromlist, level)

        saved_osx = sys.modules.pop("pmca.usb.driver.osx", None)
        try:
            with mock.patch.object(sys, "platform", "darwin"), mock.patch.dict(
                sys.modules, {"pmca.usb.driver.generic.libusb": fake_libusb}
            ), mock.patch.object(
                os.path,
                "exists",
                side_effect=lambda p: p.endswith("SONYDeviceType04.kext/Contents/Info.plist"),
            ), mock.patch("builtins.__import__", side_effect=_intercept_import):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    usb_cmd.importDriver(None)
                self.assertEqual(
                    buf.getvalue().splitlines(),
                    ["Using drivers OS-X-MSC, libusb-MTP, libusb-Vendor"],
                )
        finally:
            if saved_osx is not None:
                sys.modules["pmca.usb.driver.osx"] = saved_osx
            else:
                sys.modules.pop("pmca.usb.driver.osx", None)


class _LoopbackSenserDriver:
    """In-memory USB driver emulating a Senser service-mode endpoint (PID 0x0336)."""

    def __init__(self, response_code=1, response_payload=b""):
        self.writes = []
        self.response_code = response_code
        self.response_payload = response_payload
        self._last_seq = 1

    def getId(self):
        return (0x054C, 0x0336)

    def reset(self):
        pass

    def write(self, packet):
        self.writes.append(bytes(packet))
        self._last_seq = struct.unpack_from("<H", packet, 6)[0]

    def read(self, size):
        hdr = SonySenserDevice.SenserPacketHeader.pack(
            size=len(self.response_payload),
            pFunc=0,
            sequence=self._last_seq,
            version=0,
            miconType=0,
            offsetType=0,
            response=self.response_code,
        )
        if size == SonySenserDevice.SenserPacketHeader.size:
            return hdr
        return self.response_payload[:size]


class Test02SonySenserCameraZeroCopyAndPR8Interop(unittest.TestCase):
    def test_prefixed_payload_view_semantics(self):
        view_cls = pmca_sony._PrefixedPayloadView
        self.assertEqual(view_cls.__slots__, ("_prefix", "_mv"))

        raw = bytearray(b"0123456789abcdef")
        v = view_cls(b"HDR!", memoryview(raw))
        self.assertEqual(len(v), 20)
        self.assertTrue(bool(v))
        self.assertFalse(v == b"")
        self.assertTrue(v != b"")
        self.assertEqual(v[:8], b"HDR!0123")
        self.assertIs(type(v[:8]), bytes)
        self.assertEqual(v[:2], b"HD")

        # Tail advance past prefix returns native C memoryview (0-copy)
        tail = v[6:]
        self.assertIsInstance(tail, memoryview)
        self.assertEqual(bytes(tail), b"23456789abcdef")
        raw[2] = ord("Z")
        self.assertEqual(bytes(tail), b"Z3456789abcdef")

        # Tail advance inside prefix returns narrowed _PrefixedPayloadView
        sub = v[2:]
        self.assertIsInstance(sub, view_cls)
        self.assertEqual(sub[:4], b"R!01")

        # Non-byte memoryview cast('H') normalization
        arr = array("H", [0x4241, 0x4443])
        va = view_cls(b"P", memoryview(arr))
        self.assertEqual(len(va), 5)
        self.assertEqual(va[:5], b"P" + arr.tobytes())
        self.assertEqual(bytes(va[1:]), arr.tobytes())

        empty_v = view_cls(b"", memoryview(b""))
        self.assertTrue(empty_v == b"")
        self.assertFalse(empty_v != b"")

    def test_precompiled_headers_small_commands_and_subclass_overrides(self):
        calls = []

        def _rec(pFunc, data, *extra):
            calls.append((pFunc, data, extra))
            if pFunc == SonySenserCamera.SONY_PFUNC_AdjustControl:
                return 0, b"\x01"
            return 1, b"OK"

        dev = types.SimpleNamespace(sendSenserPacket=_rec)
        cam = SonySenserCamera(dev)

        self.assertEqual(cam.readHasp(), b"OK")
        self.assertEqual(calls[-1], (0x10, struct.pack("<HHB", 0, 0x001F, 0), ()))

        cam.readFile("/a/b")
        self.assertEqual(
            calls[-1],
            (0xFF01, struct.pack("<HH", 2, 8) + b"/a/b\x00\x00\x00\x00", (None,)),
        )

        cam.deleteFile("/x")
        self.assertEqual(
            calls[-1],
            (0xFF01, struct.pack("<HH", 3, 4) + b"/x\x00\x00", (None,)),
        )

        cam.readMemory(0xFFFF0000, 0x6000)
        self.assertEqual(
            calls[-1],
            (0xFF03, struct.pack("<II", 0xFFFF0000, 0x6000), (None,)),
        )

        cam.writeMemory(0x1000, b"ABCD")
        self.assertEqual(
            calls[-1],
            (0xFF03, struct.pack("<II", 0x1000, 4) + b"ABCD", (None,)),
        )

        cam.setTerminalEnable(True)
        self.assertEqual(calls[-2], (0x10, struct.pack("<HHB", 0, 0x00F1, 1), ()))
        self.assertEqual(calls[-1], (0x40, struct.pack("<HHB", 0x0601, 0x1F, 2), ()))

        cam.readBackup(0x01070148)
        self.assertEqual(
            calls[-1],
            (0x40, struct.pack("<HHI", 0x0603, 1, 0x01070148), ()),
        )

        cam.writeBackup(0x01070148, b"\x01")
        self.assertEqual(
            calls[-1],
            (0x40, struct.pack("<HHI", 0x0603, 2, 0x01070148) + b"\x01", ()),
        )

        cam.saveBackup(3)
        self.assertEqual(calls[-1], (0x40, struct.pack("<HHH", 0x0603, 3, 3), ()))

        cam.setBackupPresetData(2, b"DATA")
        self.assertEqual(
            calls[-1],
            (0x40, struct.pack("<HHI", 0x0603, 4, 2) + b"DATA", ()),
        )

        cam.getBackupPresetData(True)
        self.assertEqual(calls[-1], (0x40, struct.pack("<HHB", 0x0603, 5, 1), ()))

        cam.getBackupPresetDataStatus()
        self.assertEqual(calls[-1], (0x40, struct.pack("<HH", 0x0603, 6), ()))

        self.assertEqual(cam.setBackupId1(True), 1)
        self.assertEqual(calls[-1], (0x40, struct.pack("<HHB", 0x0603, 15, 1), ()))

        # Recorder receives plain bytes even for large payloads (> 0x8000)
        big = b"X" * 0x10000
        cam.writeFile("/tmp/big.bin", big)
        self.assertIs(type(calls[-1][1]), bytes)
        self.assertEqual(len(calls[-1][1]), 4 + 16 + 0x10000)

        # Subclass override fallback works cleanly
        intercepted = []

        class _CustomCam(SonySenserCamera):
            def _sendAdjustControlPacket(self, block, code, data=b""):
                intercepted.append((block, code, data))
                return b"\x00"

        sub = _CustomCam(dev)
        sub.saveBackup(7)
        self.assertEqual(intercepted, [(0x0603, 3, struct.pack("<H", 7))])

    def test_large_payload_stock_senser_device_zero_copy_multi_chunk_and_64k(self):
        # 1) 64 KiB (> 0x8000, <= SenserMaxSize 0x100000): single packet edge case
        drv_64k = _LoopbackSenserDriver(response_code=1)
        dev_64k = SonySenserDevice(drv_64k)
        seen_types = []
        orig_send = dev_64k.sendSenserPacket

        @functools.wraps(orig_send)
        def _spy_send(pFunc, data, oData=None):
            seen_types.append(type(data))
            return orig_send(pFunc, data, oData)

        dev_64k.sendSenserPacket = _spy_send
        cam_64k = SonySenserCamera(dev_64k)
        payload_64k = os.urandom(0x10000)
        cam_64k.writeFile("/tmp/f", payload_64k)
        expected_type = (
            memoryview
            if "memoryview" in orig_send.__code__.co_names
            else pmca_sony._PrefixedPayloadView
        )
        self.assertIs(seen_types[0], expected_type)
        self.assertEqual(len(drv_64k.writes), 1)
        fn_padded = b"/tmp/f\x00\x00"
        expected_64k = struct.pack("<HH", 1, len(fn_padded)) + fn_padded + payload_64k
        self.assertEqual(drv_64k.writes[0][12:], expected_64k)

        # Explicitly verify stock chunk-slicing loop target always receives _PrefixedPayloadView
        stock_seen = []

        class _StockLoopDevice:
            SenserMaxSize = 0x10000

            def __init__(self):
                self.written = []

            def sendSenserPacket(self, pFunc, data, oData=None):
                stock_seen.append(type(data))
                while data != b"":
                    self.written.append(b"HDR!" + data[: self.SenserMaxSize])
                    data = data[self.SenserMaxSize :]
                return 1, b""

        sdev = _StockLoopDevice()
        SonySenserCamera(sdev).writeFile("/tmp/f", payload_64k)
        self.assertEqual(stock_seen, [pmca_sony._PrefixedPayloadView])
        self.assertEqual(b"".join(w[4:] for w in sdev.written), expected_64k)

        # 2) Multi-chunk 2.5 MiB (> 2 * SenserMaxSize): eliminates O(N^2) tail slicing
        drv_big = _LoopbackSenserDriver(response_code=1)
        dev_big = SonySenserDevice(drv_big)
        cam_big = SonySenserCamera(dev_big)
        payload_big = (b"0123456789ABCDEF" * 163840) + b"TAIL!"
        caller_mv = memoryview(payload_big)
        cam_big.writeFile("/fw/payload.bin", caller_mv)
        # Caller's memoryview must NOT be released by writeFile
        self.assertEqual(len(caller_mv), len(payload_big))

        fn2 = b"/fw/payload.bin\x00"
        expected_full = struct.pack("<HH", 1, len(fn2)) + fn2 + payload_big
        self.assertEqual(len(drv_big.writes), 3)
        reassembled = bytearray()
        rem = len(expected_full)
        for pkt in drv_big.writes:
            hdr = SonySenserDevice.SenserPacketHeader.unpack(pkt[:12])
            self.assertEqual(hdr.size, rem)
            self.assertEqual(hdr.pFunc, SonySenserCamera.SONY_PFUNC_FileControl)
            chunk = pkt[12:]
            self.assertLessEqual(len(chunk), SonySenserDevice.SenserMaxSize)
            reassembled.extend(chunk)
            rem -= len(chunk)
        self.assertEqual(bytes(reassembled), expected_full)

    def test_pr8_memoryview_sendSenserPacket_and_wrapped_exchange_interop(self):
        """When stacked with ABayCine#8 (`mv = memoryview(data)` inside
        `sendSenserPacket` or `_exchange`), SonySenserCamera must pass a
        `memoryview` over a single assembled `bytearray` so `memoryview(data)`
        never raises `TypeError`.
        """
        received_types = []

        class _PR8SenserDevice:
            SenserMaxSize = 0x10000

            def __init__(self):
                self.chunks = []

            def _exchange(self, pFunc, data, oData=None):
                received_types.append(type(data))
                mv = memoryview(data)
                total = len(mv)
                offset = 0
                while True:
                    self.chunks.append((pFunc, total - offset, bytes(mv[offset : offset + self.SenserMaxSize])))
                    offset += self.SenserMaxSize
                    if offset >= total:
                        break
                mv.release()
                return 0, b""

            def sendSenserPacket(self, pFunc, data, oData=None):
                return self._exchange(pFunc, data, oData)

        pr8_dev = _PR8SenserDevice()
        cam = SonySenserCamera(pr8_dev)
        blob = os.urandom(0x25000)
        cam.setBackupPresetData(2, blob)

        self.assertEqual(received_types, [memoryview])
        expected = struct.pack("<HHI", 0x0603, 4, 2) + blob
        self.assertEqual(b"".join(c[2] for c in pr8_dev.chunks), expected)
        self.assertEqual([c[1] for c in pr8_dev.chunks], [len(expected), len(expected) - 0x10000, len(expected) - 0x20000])

        # Also test direct (unwrapped) PR#8 sendSenserPacket + error responses
        direct_types = []

        class _DirectPR8Device:
            SenserMaxSize = 0x10000

            def __init__(self):
                self.out = bytearray()

            def sendSenserPacket(self, pFunc, data, oData=None):
                direct_types.append(type(data))
                mv = memoryview(data)
                for off in range(0, len(mv), self.SenserMaxSize):
                    self.out.extend(mv[off : off + self.SenserMaxSize])
                mv.release()
                return 1, b""

        ddev = _DirectPR8Device()
        dcam = SonySenserCamera(ddev)
        dcam.writeMemory(0x2000, blob)
        self.assertEqual(direct_types, [memoryview])
        self.assertEqual(bytes(ddev.out), struct.pack("<II", 0x2000, len(blob)) + blob)

        err_dev = types.SimpleNamespace(sendSenserPacket=lambda *_a: (9, b""))
        err_cam = SonySenserCamera(err_dev)
        with self.assertRaisesRegex(Exception, "Senser product info error 9"):
            err_cam.readHasp()
        with self.assertRaisesRegex(Exception, "Senser adjust control error 9"):
            err_cam.readBackup(1)
        with self.assertRaisesRegex(Exception, "Senser file control error 9"):
            err_cam.readFile("/f")
        with self.assertRaisesRegex(Exception, "Senser memory dump error 9"):
            err_cam.readMemory(0, 4)


class _StdlibRsaFallback:
    def __init__(self, n, e):
        self.n = n
        self.e = e

    def encrypt(self, _plaintext, _k):
        raise NotImplementedError("PyCryptodome _encrypt path")

    def _encrypt(self, m_int):
        return pow(m_int, self.e, self.n)


class Test03SpkParseFastPathRsaCacheAndPkcs7(unittest.TestCase):
    def setUp(self):
        pmca_spk._RSA_KEY_CACHE.clear()
        try:
            probe_rsa = pmca_spk.RSA.construct((15, 3))
            probe_aes = pmca_spk.AES.new(b"\x00" * 16, pmca_spk.AES.MODE_ECB)
            need_patch = probe_rsa is None or probe_aes is None
        except Exception:
            need_patch = True
        if need_patch:
            aes_ns = types.SimpleNamespace(
                MODE_ECB=1,
                new=lambda key, mode=1: _DeterministicAesEcb(key, allow_output=True),
            )
            rsa_ns = types.SimpleNamespace(
                construct=lambda tup: _StdlibRsaFallback(tup[0], tup[1]),
            )
            patcher = mock.patch.multiple(
                pmca_spk,
                AES=aes_ns,
                RSA=rsa_ns,
                bytes_to_long=lambda b: int.from_bytes(b, "big"),
                long_to_bytes=lambda n: (
                    b"\x00" if n == 0 else n.to_bytes((n.bit_length() + 7) // 8, "big")
                ),
            )
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def _reference_parse(blob):
        enc_key, enc_data = pmca_spk.parseContainer(bytes(blob))
        key = pmca_spk.decryptKey(enc_key)
        return pmca_spk.decryptData(key, enc_data)

    def test_spk_round_trip_parity_across_sizes_and_buffer_types(self):
        bs = spk_constants.blockSize
        payloads = [
            b"",
            b"A",
            b"0123456789abcde",
            b"0123456789abcdef",
            b"0123456789abcdef!",
            os.urandom(bs),
            (b"SONY-APK-BLOCK!?" * (bs // 16)) * 2 + b"END-37-BYTES-123456789012345678901234",
        ]
        for raw in payloads:
            spk_blob = pmca_spk.dump(raw)
            self.assertEqual(pmca_spk.parse(spk_blob), raw)
            self.assertEqual(pmca_spk.parse(bytearray(spk_blob)), raw)
            self.assertEqual(pmca_spk.parse(memoryview(spk_blob)), raw)
            if len(spk_blob) % 2 == 0:
                self.assertEqual(pmca_spk.parse(memoryview(spk_blob).cast("H")), raw)
            self.assertEqual(pmca_spk.parse(spk_blob), self._reference_parse(spk_blob))

        # Non-zero keyOffset header support
        enc_key, enc_data = pmca_spk.parseContainer(pmca_spk.dump(b"offset-apk"))
        shifted = (
            pmca_spk.SpkHeader.pack(magic=pmca_spk.spkHeaderMagic, keyOffset=12)
            + (b"\xAA" * 12)
            + pmca_spk.SpkKeyHeader.pack(keySize=len(enc_key))
            + enc_key
            + enc_data
        )
        self.assertEqual(pmca_spk.parse(shifted), b"offset-apk")

    def test_spk_invalid_headers_and_invalid_pkcs7_rejected(self):
        with self.assertRaisesRegex(Exception, "Wrong magic"):
            pmca_spk.parse(b"BAD!\x00\x00\x00\x00")
        with self.assertRaises(ValueError):
            pmca_spk.parse(b"1spk")
        with self.assertRaises(ValueError):
            pmca_spk.parse(b"1spk\xFF\x00\x00\x00")
        with self.assertRaises(ValueError):
            pmca_spk.parse(b"1spk\x00\x00\x00\x00\xFF\x00\x00\x00short")

        valid_spk = bytearray(pmca_spk.dump(b"valid-payload"))
        # Non-16-byte-aligned encrypted data
        with self.assertRaises(ValueError):
            pmca_spk.parse(bytes(valid_spk) + b"\x00")

        # Craft invalid PKCS#7 blocks encrypted under the real unwrapped AES key
        key = pmca_spk.decryptKey(spk_constants.sampleSpkKey)
        aes = pmca_spk.AES.new(key, pmca_spk.AES.MODE_ECB)
        for bad_plain in (
            b"0123456789abcde\x00",  # padLen == 0
            b"0123456789abcde\x11",  # padLen == 17 > 16
            b"0123456789abcd\x01\x02",  # mismatched PKCS#7 bytes
        ):
            bad_spk = pmca_spk.dumpContainer(spk_constants.sampleSpkKey, aes.encrypt(bad_plain))
            with self.assertRaisesRegex(ValueError, "PKCS#7"):
                pmca_spk.parse(bad_spk)

    def test_rsa_key_cache_bounded_64_fifo_and_fallback_paths(self):
        created_keys = []
        bytes_only_calls = []

        class _AnyKeyCipher:
            def __init__(self, key):
                created_keys.append(key)

            def decrypt(self, chunk, output=None):
                if output is not None:
                    raise TypeError("no output keyword")
                if not isinstance(chunk, bytes):
                    bytes_only_calls.append(type(chunk))
                    raise TypeError("bytes only")
                return chunk

        plain_padded = b"hello-world!" + (b"\x04" * 4)
        pmca_spk._RSA_KEY_CACHE.clear()
        with mock.patch.object(spk_constants, "rsaExponent", 3), mock.patch.object(
            spk_constants, "rsaModulus", 65537
        ), mock.patch.object(pmca_spk.AES, "new", side_effect=lambda k, _m: _AnyKeyCipher(k)):
            enc_keys = []
            for idx in range(1, 72):
                ek = idx.to_bytes(4, "big")
                enc_keys.append(ek)
                blob = pmca_spk.dumpContainer(ek, plain_padded)
                self.assertEqual(pmca_spk.parse(blob), b"hello-world!")

            self.assertEqual(len(pmca_spk._RSA_KEY_CACHE), 64)
            # First 7 keys (1..7) evicted in FIFO order; keys 8..71 retained
            for evicted in enc_keys[:7]:
                self.assertNotIn(evicted, pmca_spk._RSA_KEY_CACHE)
            for retained in enc_keys[7:]:
                self.assertIn(retained, pmca_spk._RSA_KEY_CACHE)

        # Restoring constants invalidates toy cache automatically on next parse
        real_blob = pmca_spk.dump(b"after-restore")
        self.assertEqual(pmca_spk.parse(real_blob), b"after-restore")
        self.assertIn(spk_constants.sampleSpkKey, pmca_spk._RSA_KEY_CACHE)
        self.assertEqual(len(pmca_spk._RSA_KEY_CACHE), 1)

        # Monkeypatching decryptData triggers fallback path cleanly
        with mock.patch.object(pmca_spk, "decryptData", return_value=b"PATCHED"):
            self.assertEqual(pmca_spk.parse(real_blob), b"PATCHED")


class Test04LazyPlatformAndCameraShellTweak(unittest.TestCase):
    def test_fresh_import_pmca_platform_is_lazy_and_star_import_works(self):
        code = """
import sys, types
sys.dont_write_bytecode = True
for n in ("usb", "usb.core", "usb.util", "usb.backend", "usb.backend.libusb1", "libusb_package"):
    m = types.ModuleType(n)
    m.find = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("REAL USB BLOCKED"))
    sys.modules[n] = m
import pmca.platform as p
lazy = (
    "pmca.platform.android",
    "pmca.platform.backup",
    "pmca.platform.properties",
    "pmca.platform.tweaks",
    "pmca.shell.interactive",
)
for mod_name in lazy:
    assert mod_name not in sys.modules, f"{mod_name} eagerly imported!"
assert hasattr(p, "CameraShell")
assert hasattr(p, "BackupPlatformBackend")
# Accessing TweakInterface loads only tweaks (+ backup), not android or interactive
_ = p.TweakInterface
assert "pmca.platform.tweaks" in sys.modules
assert "pmca.platform.android" not in sys.modules
assert "pmca.shell.interactive" not in sys.modules
# Calling CameraShell.info() before PropertyInterface was imported resolves it lazily
class _MinBackend(p.PlatformBackend):
    pass
p.CameraShell(_MinBackend()).info()
assert "pmca.platform.properties" in sys.modules
print("LAZY_OK")
"""
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(VENDOR_DIR))
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("LAZY_OK", proc.stdout)

        # Verify `from pmca.platform import *` populates all expected public names
        extra_mods = {}
        if "pmca.apk" not in sys.modules:
            stub_apk = types.ModuleType("pmca.apk")
            stub_apk.ApkParser = object
            extra_mods["pmca.apk"] = stub_apk
        ns = {}
        with mock.patch.dict(sys.modules, extra_mods):
            exec("from pmca.platform import *", ns)
        for expected in (
            "CameraShell",
            "TweakInterface",
            "AndroidInterface",
            "PropertyInterface",
            "BackupPatchDataInterface",
            "BackupInterface",
            "run_interactive_shell",
            "PlatformBackend",
            "ProgressFile",
            "Shell",
            "ArgParser",
        ):
            self.assertIn(expected, ns)

        with self.assertRaises(AttributeError):
            getattr(pmca_platform, "NoSuchPlatformSymbol")

    def test_camera_shell_tweak_incremental_noop_reverted_and_empty(self):
        # 1) Clean no-op exit (`0`): getTweaks() once, apply() NOT called
        backend = _FakeBackupBackend(_build_bk4_image(_default_tweak_props()))
        shell = pmca_platform.CameraShell(backend)

        orig_get = platform_tweaks.TweakInterface.getTweaks
        orig_apply = platform_tweaks.TweakInterface.apply

        with mock.patch.object(
            platform_tweaks.TweakInterface,
            "getTweaks",
            autospec=True,
            side_effect=orig_get,
        ) as spy_get, mock.patch.object(
            platform_tweaks.TweakInterface,
            "apply",
            autospec=True,
            side_effect=orig_apply,
        ) as spy_apply, mock.patch("builtins.input", side_effect=["0"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                shell.tweak()
            self.assertEqual(spy_get.call_count, 1)
            self.assertEqual(spy_apply.call_count, 0)
            self.assertEqual(backend.set_data_calls, 0)
            self.assertIn("1: [ ] Disable video recording limit", out.getvalue())

        # 2) Reverted toggle (`1`, `1`, `0`): toggled ON then back OFF -> apply() NOT called
        with mock.patch.object(
            platform_tweaks.TweakInterface,
            "getTweaks",
            autospec=True,
            side_effect=orig_get,
        ) as spy_get, mock.patch.object(
            platform_tweaks.TweakInterface,
            "apply",
            autospec=True,
            side_effect=orig_apply,
        ) as spy_apply, mock.patch("builtins.input", side_effect=["1", "1", "0"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                shell.tweak()
            self.assertEqual(spy_get.call_count, 1)
            self.assertEqual(spy_apply.call_count, 0)
            self.assertEqual(backend.set_data_calls, 0)
            self.assertIn("1: [X] Disable video recording limit", out.getvalue())

        # 3) Dirty toggle (`bad`, `99`, `1`, `5`, `0`): getTweaks() ONCE, apply() ONCE
        with mock.patch.object(
            platform_tweaks.TweakInterface,
            "getTweaks",
            autospec=True,
            side_effect=orig_get,
        ) as spy_get, mock.patch.object(
            platform_tweaks.TweakInterface,
            "apply",
            autospec=True,
            side_effect=orig_apply,
        ) as spy_apply, mock.patch(
            "builtins.input", side_effect=["invalid", "99", "1", "5", "0"]
        ):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                shell.tweak()
            self.assertEqual(spy_get.call_count, 1)
            self.assertEqual(spy_apply.call_count, 1)
            self.assertEqual(backend.set_data_calls, 1)
            self.assertIn("13h 01m 00s", out.getvalue())

        # Verify persisted changes in backend Backup.bin
        verify_iface = platform_tweaks.TweakInterface(backend)
        self.assertTrue(verify_iface.enabled("recLimit"))
        self.assertTrue(verify_iface.enabled("usbAppInstaller"))

        # 4) KeyboardInterrupt exits cleanly without calling apply()
        with mock.patch.object(
            platform_tweaks.TweakInterface,
            "apply",
            side_effect=AssertionError("apply must not run on KeyboardInterrupt"),
        ), mock.patch("builtins.input", side_effect=KeyboardInterrupt):
            out_ki = io.StringIO()
            with contextlib.redirect_stdout(out_ki):
                shell.tweak()

        # 5) Empty tweaks -> prints 'No tweaks available' and returns cleanly
        empty_backend = _FakeBackupBackend(_build_bk4_image({0x00010000: b"\xAA"}))
        empty_shell = pmca_platform.CameraShell(empty_backend)
        out_empty = io.StringIO()
        with contextlib.redirect_stdout(out_empty):
            empty_shell.tweak()
        self.assertEqual(out_empty.getvalue().strip(), "No tweaks available")


class Test05BackupPatchDataInterfaceMemo(unittest.TestCase):
    def test_read_prop_fastpath_write_prop_size_memo_and_backup_replacement(self):
        blob1 = _build_bk4_image({0x01070148: b"\x00", 0x003C04B6: b"\x2c\x01"})
        backend = _FakeBackupBackend(blob1)
        patch = platform_backup.BackupPatchDataInterface(backend)

        # Unpatched read falls through to BackupFile
        self.assertEqual(patch.readProp(0x01070148), b"\x00")

        # Repeated writeProp calls look up BackupFile.getProperty only ONCE per prop
        with mock.patch.object(
            patch.backup, "getProperty", wraps=patch.backup.getProperty
        ) as spy_gp:
            for val in (b"\x01", b"\x00", b"\x01", b"\x02"):
                patch.writeProp(0x01070148, val)
            self.assertEqual(spy_gp.call_count, 1)
            self.assertIn((id(patch.backup), 0x01070148), patch._propSizes)
            self.assertEqual(patch._propSizes[(id(patch.backup), 0x01070148)], 1)

            # Wrong size still raises
            with self.assertRaisesRegex(Exception, "Wrong data size"):
                patch.writeProp(0x01070148, b"\x01\x02")
            self.assertEqual(spy_gp.call_count, 1)

        # Patched readProp returns directly from self.patch without touching self.backup
        with mock.patch.object(
            patch.backup, "getProperty", side_effect=AssertionError("Should not read backup")
        ):
            self.assertEqual(patch.readProp(0x01070148), b"\x02")

        # Replacing self.backup invalidates stale _propSizes cleanly
        blob2 = _build_bk4_image({0x01070148: b"\xAA\xBB\xCC"})
        new_backup = pmca_backup_raw.BackupFile(io.BytesIO(blob2))
        old_backup_id = id(patch.backup)
        patch.backup = new_backup

        with self.assertRaisesRegex(Exception, "Wrong data size"):
            patch.writeProp(0x01070148, b"\x01")
        patch.writeProp(0x01070148, b"\x11\x22\x33")
        self.assertNotIn((old_backup_id, 0x01070148), patch._propSizes)
        self.assertEqual(patch._propSizes[(id(new_backup), 0x01070148)], 3)
        self.assertEqual(patch.readProp(0x01070148), b"\x11\x22\x33")


if __name__ == "__main__":
    unittest.main()
