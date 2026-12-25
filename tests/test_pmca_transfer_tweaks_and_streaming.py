import sys

sys.dont_write_bytecode = True

import binascii
from collections import OrderedDict
import contextlib
import hashlib
import hmac
import io
import json
import os
import socket
import statistics
import struct
import threading
import time
import types
import unittest
from unittest import mock


# Hard-block any real USB / libusb hardware access BEFORE importing project code.
def _install_usb_block():
    def _blocked(*_args, **_kwargs):
        raise RuntimeError("REAL USB BLOCKED")

    usb_mod = types.ModuleType("usb")
    usb_core = types.ModuleType("usb.core")
    usb_util = types.ModuleType("usb.util")
    usb_backend = types.ModuleType("usb.backend")
    usb_libusb1 = types.ModuleType("usb.backend.libusb1")
    libusb_pkg = types.ModuleType("libusb_package")

    class USBError(OSError):
        pass

    usb_core.find = _blocked
    usb_core.USBError = USBError
    usb_util.CTRL_OUT = 0x00
    usb_util.CTRL_IN = 0x80
    usb_util.CTRL_TYPE_CLASS = 0x20
    usb_util.CTRL_TYPE_VENDOR = 0x40
    usb_util.CTRL_RECIPIENT_INTERFACE = 0x01
    usb_util.CTRL_RECIPIENT_OTHER = 0x03
    usb_util.dispose_resources = _blocked
    usb_libusb1.get_backend = _blocked
    libusb_pkg.find = _blocked
    libusb_pkg.get_libusb1_backend = _blocked

    usb_mod.core = usb_core
    usb_mod.util = usb_util
    usb_mod.backend = usb_backend
    usb_backend.libusb1 = usb_libusb1

    for name, mod in (
        ("usb", usb_mod),
        ("usb.core", usb_core),
        ("usb.util", usb_util),
        ("usb.backend", usb_backend),
        ("usb.backend.libusb1", usb_libusb1),
        ("libusb_package", libusb_pkg),
    ):
        sys.modules[name] = mod


def _install_optional_stdlib_stubs():
    if "config" not in sys.modules:
        cfg = types.ModuleType("config")
        cfg.githubAppListUser = "stub"
        cfg.githubAppListRepo = "stub"
        sys.modules["config"] = cfg

    try:
        __import__("axmlparserpy.axmlprinter")
    except ImportError:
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

    try:
        __import__("asn1crypto.cms")
    except ImportError:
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

    try:
        __import__("tlslite")
    except ImportError:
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
            hmac_mod = types.ModuleType("Cryptodome.Hash.HMAC")
            util_pkg = types.ModuleType("Cryptodome.Util")
            num_mod = types.ModuleType("Cryptodome.Util.number")

            num_mod.bytes_to_long = lambda b: int.from_bytes(b, "big")
            num_mod.long_to_bytes = lambda n: b"\x00" if n == 0 else n.to_bytes((n.bit_length() + 7) // 8, "big")

            class _StdlibRsaKey:
                def __init__(self, n, e):
                    self.n = n
                    self.e = e

                def encrypt(self, _plaintext, _k):
                    raise NotImplementedError("Use _encrypt")

                def _encrypt(self, plaintext_int):
                    return pow(plaintext_int, self.e, self.n)

            rsa_mod.construct = lambda comp: _StdlibRsaKey(comp[0], comp[1])

            class _StdlibAesEcb:
                block_size = 16

                def __init__(self, key):
                    if len(key) not in (16, 24, 32):
                        raise ValueError("Incorrect AES key length")
                    self._k0 = struct.unpack("<Q", hashlib.blake2s(key, person=b"round0", digest_size=8).digest())[0]
                    self._k1 = struct.unpack("<Q", hashlib.blake2s(key, person=b"round1", digest_size=8).digest())[0]

                @staticmethod
                def _prf(val, k):
                    x = (val ^ k) & 0xFFFFFFFFFFFFFFFF
                    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
                    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
                    return (x ^ (x >> 31)) & 0xFFFFFFFFFFFFFFFF

                def encrypt(self, data, output=None):
                    if len(data) % 16 != 0:
                        raise ValueError("Data must be aligned to 16-byte boundary in ECB mode")
                    out = bytearray(len(data)) if output is None else output
                    off = 0
                    for left, right in struct.iter_unpack("<QQ", data):
                        left ^= self._prf(right, self._k0)
                        right ^= self._prf(left, self._k1)
                        struct.pack_into("<QQ", out, off, left, right)
                        off += 16
                    return bytes(out) if output is None else None

                def decrypt(self, data, output=None):
                    if len(data) % 16 != 0:
                        raise ValueError("Data must be aligned to 16-byte boundary in ECB mode")
                    out = bytearray(len(data)) if output is None else output
                    off = 0
                    for left, right in struct.iter_unpack("<QQ", data):
                        right ^= self._prf(left, self._k1)
                        left ^= self._prf(right, self._k0)
                        struct.pack_into("<QQ", out, off, left, right)
                        off += 16
                    return bytes(out) if output is None else None

            aes_mod.MODE_ECB = 1
            aes_mod.block_size = 16
            aes_mod.new = lambda key, _mode: _StdlibAesEcb(key)
            hmac_mod.new = lambda key, msg=b"", digestmod=None: hmac.new(key, msg, hashlib.sha256)
            sha256_mod.new = lambda data=b"": hashlib.sha256(data)

            cipher_pkg.AES = aes_mod
            pubkey_pkg.RSA = rsa_mod
            hash_pkg.SHA256 = sha256_mod
            hash_pkg.HMAC = hmac_mod
            util_pkg.number = num_mod
            crypto_pkg.Cipher = cipher_pkg
            crypto_pkg.PublicKey = pubkey_pkg
            crypto_pkg.Hash = hash_pkg
            crypto_pkg.Util = util_pkg

            for mod_name, mod_obj in (
                ("Cryptodome", crypto_pkg),
                ("Cryptodome.Cipher", cipher_pkg),
                ("Cryptodome.Cipher.AES", aes_mod),
                ("Cryptodome.PublicKey", pubkey_pkg),
                ("Cryptodome.PublicKey.RSA", rsa_mod),
                ("Cryptodome.Hash", hash_pkg),
                ("Cryptodome.Hash.SHA256", sha256_mod),
                ("Cryptodome.Hash.HMAC", hmac_mod),
                ("Cryptodome.Util", util_pkg),
                ("Cryptodome.Util.number", num_mod),
            ):
                sys.modules[mod_name] = mod_obj


_install_usb_block()
_install_optional_stdlib_stubs()

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR_DIR = os.path.join(REPO_ROOT, "vendor")
if VENDOR_DIR not in sys.path:
    sys.path.insert(0, VENDOR_DIR)

from pmca import util as pmca_util  # noqa: E402
from pmca.backup import BackupFile  # noqa: E402
from pmca.commands import usb as cmd_usb  # noqa: E402
from pmca.io import ProgressFile  # noqa: E402
from pmca.platform import CameraShell  # noqa: E402
from pmca.platform import backup as platform_backup  # noqa: E402
from pmca.platform import tweaks as platform_tweaks  # noqa: E402
from pmca.platform.backend import BackupPlatformBackend  # noqa: E402
from pmca.platform.backend.usb import transfer as usb_transfer  # noqa: E402
from pmca.usb import MscDevice, MtpDevice  # noqa: E402
from pmca.usb.driver import (  # noqa: E402
    BaseMscDriver,
    BaseMtpDriver,
    BaseUsbDriver,
    MSC_SENSE_OK,
    USB_CLASS_MSC,
    USB_CLASS_PTP,
    USB_CLASS_VENDOR_SPECIFIC,
    UsbDeviceHandle,
)
from pmca.usb.driver.generic import GenericUsbException  # noqa: E402
from pmca.usb.driver.generic import libusb as libusb_driver  # noqa: E402
from pmca.usb.driver.generic import qemu as qemu_driver  # noqa: E402
from pmca.usb.sony import (  # noqa: E402
    SONY_ID_PRODUCT_SENSER,
    SONY_ID_PRODUCT_UPDATER,
    SONY_ID_VENDOR,
    SONY_MANUFACTURER,
    SONY_MANUFACTURER_SHORT,
    SonyExtCmdCamera,
    SonyExtCmdDevice,
    SonyMscExtCmdDevice,
    SonyMscUpdaterDevice,
    SonyMtpAppInstallDevice,
    SonyMtpExtCmdDevice,
    SonySenserDevice,
)


def _build_bk4_image(region="01_CE", overrides=None):
    """Construct a valid checksummed BK4 Backup.bin containing all BackupInterface properties."""
    from pmca.backup import BackupHeader, PropertyTableEntryV4, SubsystemTableEntry

    props = OrderedDict()
    props[0x01660024] = (0, b"2.3.7\x00\x00\x00")
    props[0x00E70000] = (0, b"\x01\x02\x03\x04\x05")
    props[0x003E0005] = (0, b"ILCE-7C\x00" + b"\x00" * 8)
    props[0x00E70003] = (0, b"\x12\x34\x56\x78")
    for i, b_val in enumerate((0, 29, 50)):
        props[0x003C0373 + i] = (0, bytes([b_val]))
    props[0x003C04B6] = (0, pmca_util.dump16le(5 * 60))
    props[0x01070148] = (0, b"\x00")
    ce_langs = platform_backup.BackupInterface._DEFAULT_LANGUAGES["CE"]
    for i, flag in enumerate(ce_langs):
        props[0x010D008F + i] = (0, bytes([1 if flag else 2]))
    props[0x01640001] = (1, b"\x00")  # protected attr bit set

    if overrides:
        for pid, val in overrides.items():
            attr = props.get(pid, (0, b""))[0]
            props[pid] = (attr, bytes(val))

    by_sub = OrderedDict()
    for pid, entry in props.items():
        sub = pid >> 16
        by_sub.setdefault(sub, {})[pid & 0xFFFF] = entry

    num_subs = max(by_sub.keys()) + 1
    sub_entries = []
    prop_entries = []
    for sub_id in range(num_subs):
        if sub_id not in by_sub:
            sub_entries.append((0, 0))
        else:
            idx_map = by_sub[sub_id]
            n_props = max(idx_map.keys()) + 1
            sub_ptr = len(prop_entries)
            sub_entries.append((n_props, sub_ptr))
            for p_idx in range(n_props):
                prop_entries.append(idx_map.get(p_idx))

    num_props = len(prop_entries)
    data_offset = (
        BackupHeader.size
        + num_subs * SubsystemTableEntry.size
        + num_props * PropertyTableEntryV4.size
    )
    data_offset = (data_offset + 0xF) & ~0xF

    data_area = bytearray()
    packed_props = bytearray()
    for item in prop_entries:
        if item is None:
            packed_props.extend(PropertyTableEntryV4.pack(attr=0, ptr=0xFFFFFFFF))
        else:
            attr, payload = item
            off = data_offset + len(data_area)
            data_area.extend(payload)
            ptr = (len(payload) << 24) | off
            packed_props.extend(PropertyTableEntryV4.pack(attr=attr, ptr=ptr))

    packed_subs = b"".join(
        SubsystemTableEntry.pack(numProperties=n_p, ptr=ptr) for n_p, ptr in sub_entries
    )
    hdr = BackupHeader.pack(
        magic=0,
        cookie=0,
        writeComp=1,
        revision=b"BK4\x00",
        numSubsystems=num_subs,
        numProperties=num_props,
        dataOffset=data_offset,
        dataSize=len(data_area),
        checksum=0,
        id1=1,
        version=b"1.00",
        region=region.encode("latin1"),
    )
    pad_len = data_offset - (len(hdr) + len(packed_subs) + len(packed_props))
    full = bytearray(hdr + packed_subs + bytes(packed_props) + b"\x00" * pad_len + bytes(data_area))
    checksum = sum(full[:0x20]) + sum(full[0x24:])
    struct.pack_into("<I", full, 0x20, checksum & 0xFFFFFFFF)
    # Validate with BackupFile
    _ = BackupFile(io.BytesIO(bytes(full)))
    return bytes(full)


def _encode_ptp_string(text):
    if not text:
        return b"\x00"
    raw = (text + "\x00").encode("utf-16-le")
    return bytes([len(text) + 1]) + raw


def _encode_ptp_u16_array(items):
    return struct.pack("<I%dH" % len(items), len(items), *items)


def _build_mtp_device_info_payload(manufacturer, model, vendor_ext, ops):
    parts = [
        b"\x00" * 8,
        _encode_ptp_string(vendor_ext),
        b"\x00\x00",
        _encode_ptp_u16_array(ops),
        _encode_ptp_u16_array([]),
        _encode_ptp_u16_array([]),
        _encode_ptp_u16_array([]),
        _encode_ptp_u16_array([]),
        _encode_ptp_string(manufacturer),
        _encode_ptp_string(model),
        _encode_ptp_string("1.00"),
        _encode_ptp_string("1234567"),
    ]
    return b"".join(parts)


class _ScriptedQemuSocket:
    """In-memory QEMU TCP-USB virtual device simulator answering EP0 descriptors & bulk URBs."""

    def __init__(self, interface_class=USB_CLASS_PTP, id_vendor=SONY_ID_VENDOR, id_product=0x0999):
        self.interface_class = interface_class
        self.id_vendor = id_vendor
        self.id_product = id_product
        self._rx = bytearray()
        self._pending_setup = None
        self._waiting_out_bytes = 0
        self._current_hdr = None
        self.reset_packets = 0
        self.sendall_calls = 0
        self.bulk_writes = []
        self.bulk_reads = 0
        self.fail_next_descriptor = False
        self.closed = False

    def _build_device_desc(self):
        return qemu_driver.UsbDeviceDescriptor.pack(
            idVendor=self.id_vendor,
            idProduct=self.id_product,
        )

    def _build_config_desc(self):
        ep_in = qemu_driver.UsbEndpointDescriptor.pack(bEndpointAddress=0x81, bmAttributes=2)
        ep_out = qemu_driver.UsbEndpointDescriptor.pack(bEndpointAddress=0x02, bmAttributes=2)
        iface = qemu_driver.UsbInterfaceDescriptor.pack(
            bInterfaceNumber=0,
            bNumEndpoints=2,
            binterfaceClass=self.interface_class,
            bInterfaceSubClass=1,
            bInterfaceProtocol=0x50,
        )
        total = qemu_driver.UsbConfigurationDescriptor.size + len(iface) + len(ep_in) + len(ep_out)
        cfg = qemu_driver.UsbConfigurationDescriptor.pack(
            wTotalLength=total,
            bNumInterfaces=1,
            bConfigurationValue=1,
        )
        return cfg + iface + ep_in + ep_out

    def _queue_resp(self, length, payload=b""):
        self._rx.extend(qemu_driver.TcpUsbHeader.pack(flags=0, ep=0, length=length))
        if payload:
            self._rx.extend(payload)

    def sendall(self, data):
        raw = bytes(data)
        if not raw:
            return
        self.sendall_calls += 1
        if self._waiting_out_bytes > 0:
            hdr = self._current_hdr
            self._waiting_out_bytes = 0
            self._current_hdr = None
            if hdr.flags & qemu_driver.UsbBackend.FLAG_SETUP:
                self._pending_setup = qemu_driver.UsbSetupPacket.unpack(raw)
                self._queue_resp(len(raw))
            else:
                if hdr.ep != 0:
                    self.bulk_writes.append((hdr.ep, raw))
                self._queue_resp(len(raw))
            return

        hdr = qemu_driver.TcpUsbHeader.unpack(raw)
        if hdr.flags & qemu_driver.UsbBackend.FLAG_RESET:
            self.reset_packets += 1
            self._queue_resp(0)
        elif not (hdr.ep & qemu_driver.UsbBackend.DIR_IN):
            if hdr.length == 0:
                self._pending_setup = None
                self._queue_resp(0)
            else:
                self._current_hdr = hdr
                self._waiting_out_bytes = hdr.length
        else:
            if self._pending_setup is not None and hdr.ep == qemu_driver.UsbBackend.DIR_IN:
                setup = self._pending_setup
                self._pending_setup = None
                if self.fail_next_descriptor:
                    self.fail_next_descriptor = False
                    self._queue_resp(qemu_driver.USB_RET_STALL)
                    return
                desc_type = setup.value >> 8
                blob = self._build_device_desc() if desc_type == 1 else self._build_config_desc()
                chunk = blob[: hdr.length]
                self._queue_resp(len(chunk), chunk)
            else:
                self.bulk_reads += 1
                self._queue_resp(hdr.length, b"\xaa" * hdr.length)

    def recv(self, size):
        out = bytes(self._rx[:size])
        del self._rx[:size]
        return out

    def close(self):
        self.closed = True


class PmcaTransferTweaksAndStreamingTests(unittest.TestCase):
    def test_real_usb_is_hard_blocked(self):
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.core"].find(find_all=True)
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            list(libusb_driver._listDevices(SONY_ID_VENDOR, USB_CLASS_MSC))

    def test_util_precompiled_codecs_and_error_parity(self):
        for attr in ("_U32LE", "_U32BE", "_U16LE", "_U16BE", "_U8"):
            self.assertIsInstance(getattr(pmca_util, attr), struct.Struct)

        cases_32 = [0, 1, 0x12345678, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF]
        for v in cases_32:
            le = pmca_util.dump32le(v)
            be = pmca_util.dump32be(v)
            self.assertEqual(le, struct.pack("<I", v))
            self.assertEqual(be, struct.pack(">I", v))
            for wrap in (bytes, bytearray, lambda b: memoryview(b"xx" + b + b"yy")[2:6]):
                self.assertEqual(pmca_util.parse32le(wrap(le)), v)
                self.assertEqual(pmca_util.parse32be(wrap(be)), v)

        cases_16 = [0, 1, 300, 0x7FFF, 0x8000, 0xFFFF]
        for v in cases_16:
            le = pmca_util.dump16le(v)
            be = pmca_util.dump16be(v)
            self.assertEqual(le, struct.pack("<H", v))
            self.assertEqual(be, struct.pack(">H", v))
            for wrap in (bytes, bytearray, lambda b: memoryview(b"x" + b + b"y")[1:3]):
                self.assertEqual(pmca_util.parse16le(wrap(le)), v)
                self.assertEqual(pmca_util.parse16be(wrap(be)), v)

        for v in (0, 1, 127, 128, 255):
            b8 = pmca_util.dump8(v)
            self.assertEqual(b8, struct.pack("B", v))
            for wrap in (bytes, bytearray, lambda b: memoryview(b"z" + b)[1:2]):
                self.assertEqual(pmca_util.parse8(wrap(b8)), v)

        # Exact struct.error parity on empty, short, oversized, negative, and overflow inputs
        for fn, bad_bufs in (
            (pmca_util.parse32le, (b"", b"\x01\x02\x03", b"\x01\x02\x03\x04\x05")),
            (pmca_util.parse32be, (b"", b"\x01\x02\x03", b"\x01\x02\x03\x04\x05")),
            (pmca_util.parse16le, (b"", b"\x01", b"\x01\x02\x03")),
            (pmca_util.parse16be, (b"", b"\x01", b"\x01\x02\x03")),
            (pmca_util.parse8, (b"", b"\x01\x02")),
        ):
            for bad in bad_bufs:
                with self.assertRaises(struct.error):
                    fn(bad)

        for dump_fn, bad_vals in (
            (pmca_util.dump32le, (-1, 1 << 32)),
            (pmca_util.dump32be, (-1, 1 << 32)),
            (pmca_util.dump16le, (-1, 1 << 16)),
            (pmca_util.dump16be, (-1, 1 << 16)),
            (pmca_util.dump8, (-1, 256)),
        ):
            for bad_v in bad_vals:
                with self.assertRaises(struct.error):
                    dump_fn(bad_v)

    def test_usb_transfer_read_fast_path_zero_copy_and_fallbacks(self):
        # Payload spanning multiple full 0xfff8 chunks + partial chunk + EOF
        blob = (b"A7C-READ-" * 22000)[: 2 * 0xFFF8 + 1337]

        class _MockReadExtDev:
            def __init__(self, payload):
                self.payload = payload
                self.offset = 0
                self.calls = []

            def sendSonyExtCommand(self, cmd, req, resp_size):
                seq, status = struct.unpack_from("<II", req, 0)
                self.calls.append((cmd, bytes(req), resp_size))
                if status == usb_transfer.USB_STATUS_CANCEL:
                    chunk = b""
                else:
                    chunk = self.payload[self.offset : self.offset + 0xFFF8]
                    self.offset += len(chunk)
                return struct.pack("<II", seq, len(chunk)) + chunk.ljust(0xFFF8, b"\x00")

        class _ViewTrackingSink:
            def __init__(self):
                self.types = []
                self.buf = bytearray()

            def write(self, data):
                self.types.append(type(data))
                self.buf.extend(data)

        for payload in (b"", b"\x7f", b"X" * 0xFFF8, b"Y" * (0xFFF8 + 1), blob):
            dev = _MockReadExtDev(payload)
            transfer = usb_transfer.UsbSequenceTransfer(dev, 0x23)
            sink = _ViewTrackingSink()
            progress_events = []
            usb_transfer.usb_transfer_read(transfer, sink, total=len(payload), progress=progress_events.append if False else (lambda w, t: progress_events.append((w, t))))
            self.assertEqual(bytes(sink.buf), payload)
            self.assertTrue(all(t is memoryview for t in sink.types))
            self.assertEqual(progress_events[-1], (len(payload), len(payload)))
            self.assertEqual(transfer._sequence, len(dev.calls))

        # Custom mock transfer.send fallback (non-UsbSequenceTransfer + monkeypatched .send)
        tc = self

        class _CustomTransferDouble:
            def __init__(self, payload):
                self.payload = payload
                self.off = 0
                self.send_calls = 0

            def send(self, data, bufferSize):
                self.send_calls += 1
                tc.assertIsInstance(data, bytes)
                tc.assertEqual(len(data), 4)
                tc.assertEqual(bufferSize, 4 + 0xFFF8)
                chunk = self.payload[self.off : self.off + 0xFFF8]
                self.off += len(chunk)
                return struct.pack("<I", len(chunk)) + chunk.ljust(0xFFF8, b"\x00")

        custom_t = _CustomTransferDouble(b"hello-fallback-world")
        out_f = io.BytesIO()
        usb_transfer.usb_transfer_read(custom_t, out_f)
        self.assertEqual(out_f.getvalue(), b"hello-fallback-world")
        self.assertEqual(custom_t.send_calls, 2)

        # Monkeypatched instance .send must also take fallback path
        dev_mp = _MockReadExtDev(b"monkeypatched")
        seq_mp = usb_transfer.UsbSequenceTransfer(dev_mp, 0x23)
        mp_calls = []
        orig_send = seq_mp.send

        def _hooked_send(data, buf_size):
            mp_calls.append((data, buf_size))
            return orig_send(data, buf_size)

        seq_mp.send = _hooked_send
        out_mp = io.BytesIO()
        usb_transfer.usb_transfer_read(seq_mp, out_mp)
        self.assertEqual(out_mp.getvalue(), b"monkeypatched")
        self.assertEqual(len(mp_calls), 2)

        # Bad conditions: sequence mismatch, truncated frame, and oversized msg.size
        class _BadSeqDev:
            def sendSonyExtCommand(self, cmd, req, resp_size):
                return struct.pack("<II", 999, 0) + b"\x00" * 0xFFF8

        with self.assertRaisesRegex(Exception, "Wrong sequence"):
            usb_transfer.usb_transfer_read(usb_transfer.UsbSequenceTransfer(_BadSeqDev(), 0x23), io.BytesIO())

        class _OversizedMsgDev:
            def sendSonyExtCommand(self, cmd, req, resp_size):
                seq = struct.unpack_from("<I", req, 0)[0]
                return struct.pack("<II", seq, 0xFFF9) + b"\x00" * 0xFFF8

        with self.assertRaises(ValueError):
            usb_transfer.usb_transfer_read(usb_transfer.UsbSequenceTransfer(_OversizedMsgDev(), 0x23), io.BytesIO())

    def test_usb_transfer_write_reusable_buffer_padding_hygiene_and_fallbacks(self):
        tc = self

        class _MockWriteExtDev:
            def __init__(self, cancel_after=None):
                self.frames = []
                self.received = bytearray()
                self.cancel_after = cancel_after

            def sendSonyExtCommand(self, cmd, frame, resp_size):
                snap = bytes(frame)
                tc.assertEqual(len(snap), 65536)
                tc.assertEqual(resp_size, 8)
                seq, size = struct.unpack_from("<II", snap, 0)
                self.frames.append((seq, size, snap[8:]))
                self.received.extend(snap[8 : 8 + size])
                # Verify trailing padding bytes [8 + size : 65536] are strictly zeroed!
                tc.assertEqual(snap[8 + size :], b"\x00" * (0xFFF8 - size))
                status = (
                    usb_transfer.USB_STATUS_CANCEL
                    if (self.cancel_after is not None and len(self.frames) >= self.cancel_after)
                    else 0
                )
                return struct.pack("<II", seq, status)

        class _NoReadintoStream:
            def __init__(self, raw):
                self._bio = io.BytesIO(raw)

            def read(self, n=-1):
                return self._bio.read(n)

        payload_multi = bytes((i * 31) & 0xFF for i in range(2 * 0xFFF8 + 137))
        for payload in (b"", b"\xab", b"Z" * 0xFFF8, payload_multi):
            # 1. With readinto (BytesIO)
            dev1 = _MockWriteExtDev()
            tr1 = usb_transfer.UsbSequenceTransfer(dev1, 0x23)
            prog1 = []
            usb_transfer.usb_transfer_write(tr1, io.BytesIO(payload), total=len(payload), progress=lambda w, t: prog1.append((w, t)))
            self.assertEqual(bytes(dev1.received), payload)
            self.assertEqual(dev1.frames[-1][1], 0)
            self.assertEqual(prog1[-1], (len(payload), len(payload)))

            # 2. Without readinto (_NoReadintoStream & ProgressFile)
            dev2 = _MockWriteExtDev()
            tr2 = usb_transfer.UsbSequenceTransfer(dev2, 0x23)
            usb_transfer.usb_transfer_write(tr2, _NoReadintoStream(payload))
            self.assertEqual(bytes(dev2.received), payload)
            self.assertEqual(dev1.frames, dev2.frames)

            dev3 = _MockWriteExtDev()
            tr3 = usb_transfer.UsbSequenceTransfer(dev3, 0x23)
            with mock.patch("builtins.print"):
                usb_transfer.usb_transfer_write(tr3, ProgressFile(io.BytesIO(payload)))
            self.assertEqual(bytes(dev3.received), payload)

        # Remote USB_STATUS_CANCEL stops early after chunk 1
        dev_cancel = _MockWriteExtDev(cancel_after=1)
        tr_cancel = usb_transfer.UsbSequenceTransfer(dev_cancel, 0x23)
        usb_transfer.usb_transfer_write(tr_cancel, io.BytesIO(payload_multi))
        self.assertEqual(len(dev_cancel.frames), 1)
        self.assertEqual(len(dev_cancel.received), 0xFFF8)

        # Custom mock transfer.send fallback
        class _CustomWriteTransfer:
            def __init__(self):
                self.packets = []

            def send(self, data, bufferSize):
                tc.assertIsInstance(data, bytes)
                tc.assertEqual(len(data), 4 + 0xFFF8)
                tc.assertEqual(bufferSize, 4)
                size = struct.unpack_from("<I", data, 0)[0]
                tc.assertEqual(data[4 + size :], b"\x00" * (0xFFF8 - size))
                self.packets.append(data[4 : 4 + size])
                return struct.pack("<I", 0)

        cw = _CustomWriteTransfer()
        usb_transfer.usb_transfer_write(cw, io.BytesIO(b"custom-write-double"))
        self.assertEqual(b"".join(cw.packets), b"custom-write-double")
        self.assertEqual(cw.packets[-1], b"")

    def test_usb_transfer_socket_headers_and_bidirectional_flow(self):
        tc = self

        class _SocketDeviceHarness:
            def __init__(self, rx_chunks):
                self._rx_chunks = list(rx_chunks)
                self.tx_collected = bytearray()
                self._expect_data = False
                self._next_rx = b""
                self._eof = False

            def sendSonyExtCommand(self, cmd, payload, resp_len):
                seq = struct.unpack_from("<I", payload, 0)[0]
                body = payload[4:]
                if not self._expect_data:
                    m_status, m_rx, m_tx = struct.unpack_from("<III", body, 0)
                    if not self._next_rx and self._rx_chunks:
                        self._next_rx = self._rx_chunks.pop(0)
                    if not self._next_rx and not self._rx_chunks:
                        self._eof = True
                    s_status = usb_transfer.USB_STATUS_EOF if self._eof and not self._next_rx else 0
                    s_tx = len(self._next_rx)
                    s_rx = usb_transfer.USB_SOCKET_BUFFER_SIZE
                    self._pending_rx_len = min(m_rx, s_tx)
                    self._pending_tx_len = min(m_tx, s_rx)
                    if not (m_status == usb_transfer.USB_STATUS_EOF and s_status == usb_transfer.USB_STATUS_EOF):
                        self._expect_data = True
                    return struct.pack("<IIII", seq, s_status, s_rx, s_tx)
                else:
                    self._expect_data = False
                    tc.assertEqual(len(body), self._pending_tx_len)
                    self.tx_collected.extend(body)
                    out = self._next_rx[: self._pending_rx_len]
                    self._next_rx = self._next_rx[self._pending_rx_len :]
                    tc.assertEqual(resp_len, 4 + self._pending_rx_len)
                    return struct.pack("<I", seq) + out

        host_a, host_b = socket.socketpair()
        host_a.settimeout(3.0)
        try:
            harness = _SocketDeviceHarness([b"camera-hello-", b"world\n"])
            transfer = usb_transfer.UsbSequenceTransfer(harness, 0x23)
            host_a.sendall(b"echo hi\n")
            worker = threading.Thread(target=usb_transfer.usb_transfer_socket, args=(transfer, host_b))
            worker.start()
            received = bytearray()
            while True:
                chunk = host_a.recv(4096)
                if not chunk:
                    break
                received.extend(chunk)
            worker.join(timeout=3.0)
            self.assertFalse(worker.is_alive())
            self.assertEqual(bytes(received), b"camera-hello-world\n")
            self.assertEqual(bytes(harness.tx_collected), b"echo hi\n")
        finally:
            host_a.close()
            host_b.close()

        # conn=None immediate EOF handshake
        harness_none = _SocketDeviceHarness([])
        usb_transfer.usb_transfer_socket(usb_transfer.UsbSequenceTransfer(harness_none, 0x23), None)

    def test_backup_interface_cache_coherence_and_tweaks(self):
        raw_bk = _build_bk4_image(region="01_CE")

        class _CountingBackend:
            def __init__(self, blob):
                self.blob = bytes(blob)
                self.get_calls = 0
                self.set_calls = 0

            def getBackupData(self):
                self.get_calls += 1
                return self.blob

            def setBackupData(self, data):
                self.set_calls += 1
                self.blob = bytes(data)

        be = _CountingBackend(raw_bk)
        patch_if = platform_backup.BackupPatchDataInterface(be)
        read_spy_count = [0]
        orig_read_prop = patch_if.readProp

        def _counting_read(pid):
            read_spy_count[0] += 1
            return orig_read_prop(pid)

        patch_if.readProp = _counting_read
        bi = platform_backup.BackupInterface(patch_if)

        # First full tweak sweep reads each underlying property ID once (3 + 1 + 35 + 1 + 1 = 41)
        ti = platform_tweaks.TweakInterface(be)
        ti.backupPatch = patch_if
        ti._tweaks.clear()
        ti.addTweak("recLimit", "Disable video recording limit", platform_tweaks.RecLimitTweak(bi))
        ti.addTweak("recLimit4k", "Disable 4K video recording limit", platform_tweaks.RecLimit4kTweak(bi))
        ti.addTweak("language", "Unlock all languages", platform_tweaks.LanguageTweak(bi))
        ti.addTweak("palNtscSelector", "Enable PAL / NTSC selector & warning", platform_tweaks.BooleanBackupTweak(bi, "palNtscSelector"))
        ti.addTweak("usbAppInstaller", "Enable USB app installer", platform_tweaks.BooleanBackupTweak(bi, "usbAppInstaller"))

        first_sweep = list(ti.getTweaks())
        self.assertEqual(read_spy_count[0], 41)
        self.assertEqual(
            first_sweep,
            [
                ("recLimit", "Disable video recording limit", False, "0h 29m 50s"),
                ("recLimit4k", "Disable 4K video recording limit", False, "0h 05m 00s"),
                ("language", "Unlock all languages", False, "17 / 35 languages activated"),
                ("palNtscSelector", "Enable PAL / NTSC selector & warning", False, "Disabled"),
                ("usbAppInstaller", "Enable USB app installer", False, "Disabled"),
            ],
        )

        # Second full sweep hits BackupInterface._propCache -> 0 underlying readProp calls!
        second_sweep = list(ti.getTweaks())
        self.assertEqual(second_sweep, first_sweep)
        self.assertEqual(read_spy_count[0], 41)

        # Toggle tweaks via TweakInterface.setEnabled and verify immediate coherence
        ti.setEnabled("recLimit", True)
        ti.setEnabled("recLimit4k", True)
        ti.setEnabled("language", True)
        ti.setEnabled("usbAppInstaller", True)
        toggled = dict((name, (st, val)) for name, _d, st, val in ti.getTweaks())
        self.assertEqual(toggled["recLimit"], (True, "13h 01m 00s"))
        self.assertEqual(toggled["recLimit4k"], (True, "9h 06m 07s"))
        self.assertEqual(toggled["language"], (True, "35 / 35 languages activated"))
        self.assertEqual(toggled["usbAppInstaller"], (True, "Enabled"))

        # External mutation directly on BackupPatchDataInterface (bypassing BackupInterface.writeProp!)
        patch_if.writeProp(0x01070148, b"\x01")
        self.assertEqual(bi.readProp("palNtscSelector"), b"\x01")
        self.assertTrue(ti.enabled("palNtscSelector"))

        # Direct dict mutation, in-place bytearray mutation inside patch, setPatch, and patch.clear()
        patch_if.patch[0x01070148] = bytearray(b"\x00")
        self.assertEqual(bi.readProp("palNtscSelector"), bytearray(b"\x00"))
        patch_if.patch[0x01070148][0] = 1
        self.assertEqual(bi.readProp("palNtscSelector"), bytearray(b"\x01"))
        patch_if.setPatch({0x01640001: b"\x00"})
        self.assertEqual(bi.readProp("usbAppInstaller"), b"\x00")
        patch_if.patch.clear()
        self.assertEqual(bi.readProp("recLimit4k"), pmca_util.dump16le(5 * 60))

        # addProp invalidates replaced property cache entry
        _ = bi.readProp("modelName")
        bi.addProp("modelName", platform_backup.BackupProp(patch_if, 0x003E0005, 16))
        self.assertNotIn("modelName", bi._propCache)
        self.assertTrue(bi.readProp("modelName").startswith(b"ILCE-7C"))

        # Wrong-size writeProp raises and keeps cache coherent
        with self.assertRaisesRegex(Exception, "Wrong size"):
            bi.writeProp("usbAppInstaller", b"\x01\x02")
        self.assertEqual(bi.readProp("usbAppInstaller"), b"\x00")

        # Return type & mutation safety of RecLimitTweak, LanguageTweak, and getDefaultLanguages
        rec_tweak = platform_tweaks.RecLimitTweak(bi)
        on_ba = rec_tweak.onValue()
        off_ba = rec_tweak.offValue()
        self.assertIsInstance(on_ba, bytearray)
        self.assertIsInstance(off_ba, bytearray)
        on_ba[0] = 99
        self.assertEqual(rec_tweak.onValue(), bytearray([13, 1, 0]))

        lang_tweak = platform_tweaks.LanguageTweak(bi)
        lang_on = lang_tweak.onValue()
        lang_off = lang_tweak.offValue()
        self.assertIsInstance(lang_on, bytearray)
        self.assertIsInstance(lang_off, bytearray)
        lang_on[0] = 99
        lang_off[0] = 99
        self.assertEqual(lang_tweak.onValue()[0], 1)
        self.assertEqual(lang_tweak.offValue()[0], 1)

        langs_ce = bi.getDefaultLanguages("CE")
        self.assertIsInstance(langs_ce, list)
        self.assertEqual(len(langs_ce), 35)
        langs_ce[0] = 999
        self.assertEqual(bi.getDefaultLanguages("CE")[0], 1)
        with self.assertRaises(KeyError):
            bi.getDefaultLanguages("UNKNOWN_REGION")

        # LanguageTweak.available() single-read & bad-condition checks
        class _MockLangBackup:
            def __init__(self, lang_bytes, region="01_CE"):
                self.lang_bytes = lang_bytes
                self.region = region
                self.reads = 0

            def readProp(self, name):
                self.reads += 1
                return self.lang_bytes

            def getRegion(self):
                return self.region

            def getDefaultLanguages(self, reg):
                return list(platform_backup.BackupInterface._DEFAULT_LANGUAGES[reg])

        mb_ok = _MockLangBackup(bytes([1, 2] * 17 + [1]), "01_J1")
        lt_ok = platform_tweaks.LanguageTweak(mb_ok)
        self.assertTrue(lt_ok.available())
        self.assertEqual(mb_ok.reads, 1, "LanguageTweak.available() must read prop once, not twice")
        self.assertEqual(lt_ok.offValue().count(1), 1)  # J1 has only Japanese active
        mb_ok.region = "01_U2"
        self.assertEqual(lt_ok.offValue().count(1), 4)  # Region update refreshes cached offValue

        self.assertFalse(platform_tweaks.LanguageTweak(_MockLangBackup(b"\x01\x03")).available())
        self.assertFalse(platform_tweaks.LanguageTweak(_MockLangBackup(b"\x01\x02", "NOUNDERSCORE")).available())
        self.assertFalse(platform_tweaks.LanguageTweak(_MockLangBackup(b"\x01\x02", "01_BADREG")).available())

    def test_list_devices_eliminates_double_reset_and_preserves_output(self):
        class _FakeMscDrv(BaseMscDriver):
            def __init__(self, vendor="Sony", product="DSC"):
                self.resets = 0
                self.tur_cmds = 0
                self.inquiries = 0
                self._payload = (
                    b"\x00" * 4
                    + bytes([31])
                    + b"\x00" * 3
                    + vendor.encode("latin1").ljust(8, b" ")
                    + product.encode("latin1").ljust(16, b" ")
                )

            def reset(self):
                self.resets += 1

            def sendCommand(self, command):
                if command == 6 * b"\x00":
                    self.tur_cmds += 1
                return MSC_SENSE_OK

            def sendWriteCommand(self, command, data):
                return MSC_SENSE_OK

            def sendReadCommand(self, command, size):
                self.inquiries += 1
                return MSC_SENSE_OK, self._payload[:size]

        class _FakeMtpDrv(BaseMtpDriver):
            def __init__(self, payload):
                self.resets = 0
                self.open_sessions = 0
                self.info_reads = 0
                self._payload = payload

            def reset(self):
                self.resets += 1

            def sendCommand(self, code, args):
                if code == MtpDevice.PTP_OC_OpenSession:
                    self.open_sessions += 1
                return MtpDevice.PTP_RC_OK

            def sendWriteCommand(self, code, args, data):
                return MtpDevice.PTP_RC_OK

            def sendReadCommand(self, code, args):
                self.info_reads += 1
                return MtpDevice.PTP_RC_OK, self._payload

        msc_ext_drv = _FakeMscDrv("Sony", "DSC")
        msc_upd_drv = _FakeMscDrv("Sony", "Camcorder")
        msc_other_drv = _FakeMscDrv("Generic", "FlashDisk")

        mtp_ext_drv = _FakeMtpDrv(
            _build_mtp_device_info_payload(
                SONY_MANUFACTURER,
                "ILCE-7C",
                "",
                [
                    SonyMtpExtCmdDevice.PTP_OC_SonyDiExtCmd_write,
                    SonyMtpExtCmdDevice.PTP_OC_SonyDiExtCmd_read,
                    SonyMtpExtCmdDevice.PTP_OC_SonyReqReconnect,
                ],
            )
        )
        mtp_app_drv = _FakeMtpDrv(
            _build_mtp_device_info_payload(
                SONY_MANUFACTURER,
                "ILCE-7RM2",
                "sony.net/SEN_PRXY_MSG:1.0",
                [
                    SonyMtpAppInstallDevice.PTP_OC_GetProxyMessageInfo,
                    SonyMtpAppInstallDevice.PTP_OC_GetProxyMessage,
                    SonyMtpAppInstallDevice.PTP_OC_SendProxyMessageInfo,
                    SonyMtpAppInstallDevice.PTP_OC_SendProxyMessage,
                ],
            )
        )
        senser_drv = BaseUsbDriver()

        entries = [
            (UsbDeviceHandle(None, SONY_ID_VENDOR, 0x0999), USB_CLASS_MSC, msc_ext_drv),
            (UsbDeviceHandle(None, SONY_ID_VENDOR, SONY_ID_PRODUCT_UPDATER[0]), USB_CLASS_MSC, msc_upd_drv),
            (UsbDeviceHandle(None, SONY_ID_VENDOR, 0x0111), USB_CLASS_MSC, msc_other_drv),
            (UsbDeviceHandle(None, SONY_ID_VENDOR, 0x099A), USB_CLASS_PTP, mtp_ext_drv),
            (UsbDeviceHandle(None, SONY_ID_VENDOR, 0x099B), USB_CLASS_PTP, mtp_app_drv),
            (UsbDeviceHandle(None, SONY_ID_VENDOR, SONY_ID_PRODUCT_SENSER[0]), USB_CLASS_VENDOR_SPECIFIC, senser_drv),
        ]

        class _FakeDriverList:
            def listDevices(self, vendor):
                self.assert_vendor = vendor
                return iter(entries)

        out_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf):
            found = list(cmd_usb.listDevices(_FakeDriverList(), quiet=False))

        self.assertEqual(len(found), 5)
        self.assertIs(type(found[0]), SonyMscExtCmdDevice)
        self.assertIs(found[0].driver, msc_ext_drv)
        self.assertIs(type(found[1]), SonyMscUpdaterDevice)
        self.assertIs(found[1].driver, msc_upd_drv)
        self.assertIs(type(found[2]), SonyMtpExtCmdDevice)
        self.assertIs(found[2].driver, mtp_ext_drv)
        self.assertIs(type(found[3]), SonyMtpAppInstallDevice)
        self.assertIs(found[3].driver, mtp_app_drv)
        self.assertIs(type(found[4]), SonySenserDevice)

        # Single reset + single session/TUR per device instead of double!
        self.assertEqual((msc_ext_drv.resets, msc_ext_drv.tur_cmds), (1, 1))
        self.assertEqual((msc_upd_drv.resets, msc_upd_drv.tur_cmds), (1, 1))
        self.assertEqual((mtp_ext_drv.resets, mtp_ext_drv.open_sessions), (1, 1))
        self.assertEqual((mtp_app_drv.resets, mtp_app_drv.open_sessions), (1, 1))

        printed = out_buf.getvalue()
        self.assertIn("Sony DSC is a camera in mass storage mode", printed)
        self.assertIn("Sony Camcorder is a camera in updater mode", printed)
        self.assertIn("Sony Corporation ILCE-7C is a camera in MTP mode", printed)
        self.assertIn("Sony Corporation ILCE-7RM2 is a camera in app install mode", printed)
        self.assertIn("Found a camera in service mode", printed)

    def test_streaming_and_wifi_commands_and_service_info_unpack(self):
        class _LoopbackExtDev(SonyExtCmdDevice):
            def __init__(self):
                self.social_blob = b""
                self.service_blob = b""
                self.wifi_blob = b""
                self.multi_wifi_blob = b""

            def sendSonyExtCommand(self, cmd_group, frame, read_size):
                hdr = SonyExtCmdCamera.ExtCmdHeader.unpack(frame)
                sub_cmd = hdr.cmd
                body = frame[SonyExtCmdCamera.ExtCmdHeader.size : SonyExtCmdCamera.ExtCmdHeader.size + hdr.dataSize]
                resp = b""
                if (cmd_group, sub_cmd) == SonyExtCmdCamera.SONY_CMD_NetworkServiceInfo_SetLiveStreamingSNSInfo:
                    self.social_blob = body
                elif (cmd_group, sub_cmd) == SonyExtCmdCamera.SONY_CMD_NetworkServiceInfo_GetLiveStreamingSNSInfo:
                    resp = self.social_blob
                elif (cmd_group, sub_cmd) == SonyExtCmdCamera.SONY_CMD_NetworkServiceInfo_SetLiveStreamingServiceInfo:
                    self.service_blob = body
                elif (cmd_group, sub_cmd) == SonyExtCmdCamera.SONY_CMD_NetworkServiceInfo_GetLiveStreamingServiceInfo:
                    resp = self.service_blob
                elif (cmd_group, sub_cmd) == SonyExtCmdCamera.SONY_CMD_NetworkServiceInfo_SetWifiAPInfo:
                    self.wifi_blob = body
                elif (cmd_group, sub_cmd) == SonyExtCmdCamera.SONY_CMD_NetworkServiceInfo_GetWifiAPInfo:
                    resp = self.wifi_blob
                elif (cmd_group, sub_cmd) == SonyExtCmdCamera.SONY_CMD_NetworkServiceInfo_SetMultiWifiAPInfo:
                    self.multi_wifi_blob = body
                elif (cmd_group, sub_cmd) == SonyExtCmdCamera.SONY_CMD_NetworkServiceInfo_GetMultiWifiAPInfo:
                    resp = self.multi_wifi_blob
                if read_size == 0:
                    return b""
                return (
                    SonyExtCmdCamera.ExtCmdHeader.pack(dataSize=len(resp), cmd=sub_cmd, direction=1) + resp
                ).ljust(read_size, b"\x00")

        ext_dev = _LoopbackExtDev()

        @contextlib.contextmanager
        def _stub_driver(_name=None):
            yield "stub"

        streaming_json = [
            ["twitterEnabled", 1],
            ["twitterConsumerKey", "ck_test_123"],
            ["twitterConsumerSecret", "cs_test_456"],
            ["twitterAccessToken1", "at_test_789"],
            ["twitterAccessTokenSecret", "ats_test_000"],
            ["twitterMessage", "Live from camera!"],
            ["facebookEnabled", 0],
            ["facebookAccessToken", "fb_tok_abc"],
            ["facebookMessage", "Streaming now"],
        ]
        for idx in range(3):
            streaming_json.extend(
                [
                    ["service", idx + 1],
                    ["enabled", 1],
                    ["macId", f"mac_id_{idx}"],
                    ["macSecret", f"mac_sec_{idx}"],
                    ["macIssueTime", "0102030405060708"],
                    ["unknown", 0],
                    ["channels", [101 + idx, 202 + idx] if idx != 1 else []],
                    ["shortURL", f"https://example.invalid/s/{idx}"],
                    ["videoFormat", 2 + idx],
                    ["supportedFormats", [1, 2, 4] if idx != 2 else []],
                    ["enableRecordMode", 1],
                    ["videoTitle", f"Title {idx}"],
                    ["videoDescription", f"Description {idx}"],
                    ["videoTag", f"tag{idx}"],
                ]
            )

        with mock.patch.object(cmd_usb, "importDriver", _stub_driver), mock.patch.object(
            cmd_usb, "getDevice", return_value=ext_dev
        ):
            cmd_usb.streamingCommand(write=io.StringIO(json.dumps(streaming_json)))

            # Verify getLiveStreamingServiceInfo parses all 3 service blocks accurately
            cam = SonyExtCmdCamera(ext_dev)
            parsed_services = list(cam.getLiveStreamingServiceInfo())
            self.assertEqual(len(parsed_services), 3)
            self.assertIsInstance(parsed_services[0], OrderedDict)
            self.assertEqual(parsed_services[0]["channels"], [101, 202])
            self.assertEqual(parsed_services[1]["channels"], [])
            self.assertEqual(parsed_services[2]["supportedFormats"], [])
            self.assertEqual(list(parsed_services[0].keys()), [k for k, _ in streaming_json[9:23]])

            # Inject trailing non-ASCII garbage after NUL terminator in C string buffer
            # to verify `find(0)` decodes cleanly without UnicodeDecodeError
            dirty_social = bytearray(ext_dev.social_blob)
            dirty_social[20:24] = b"\xff\xfe\xfd\x80"
            ext_dev.social_blob = bytes(dirty_social)

            read_out = io.StringIO()
            cmd_usb.streamingCommand(file=read_out)
            roundtrip = json.loads(read_out.getvalue())
            self.assertEqual(roundtrip, streaming_json[:23])

            # Wi-Fi single & multi round-trips
            wifi_json = []
            for idx in range(5):
                wifi_json.extend(
                    [
                        ["keyType", 2],
                        ["sid", f"StudioAP_{idx}"],
                        ["key", f"Passphrase_{idx}_secret"],
                    ]
                )
            cmd_usb.wifiCommand(write=io.StringIO(json.dumps(wifi_json)), multi=True)
            wifi_out = io.StringIO()
            cmd_usb.wifiCommand(file=wifi_out, multi=True)
            self.assertEqual(json.loads(wifi_out.getvalue()), wifi_json[:3])

            cmd_usb.wifiCommand(write=io.StringIO(json.dumps(wifi_json[:3])), multi=False)
            wifi_single_out = io.StringIO()
            cmd_usb.wifiCommand(file=wifi_single_out, multi=False)
            self.assertEqual(json.loads(wifi_single_out.getvalue()), wifi_json[:3])

    def test_qemu_shared_socket_reset_dedup_and_post_traffic_reset(self):
        qsock = _ScriptedQemuSocket(interface_class=USB_CLASS_PTP, id_vendor=SONY_ID_VENDOR, id_product=0x099A)
        sleeps = []
        old_sock = qemu_driver.sock
        try:
            qemu_driver.sock = qsock
            with mock.patch.object(qemu_driver.time, "sleep", side_effect=sleeps.append):
                msc_ctx = qemu_driver.MscContext()
                mtp_ctx = qemu_driver.MtpContext()

                # 1. MSC sweep resets once (4 x 1s sleeps, 4 FLAG_RESET packets), sees PTP != MSC
                self.assertEqual(list(msc_ctx.listDevices(SONY_ID_VENDOR)), [])
                self.assertEqual(qsock.reset_packets, 4)
                self.assertEqual(sleeps.count(1), 4)

                # 2. Immediately following MTP sweep shares socket with zero bulk traffic -> 0 extra resets!
                mtp_devs = list(mtp_ctx.listDevices(SONY_ID_VENDOR))
                self.assertEqual(len(mtp_devs), 1)
                self.assertEqual(qsock.reset_packets, 4)
                self.assertEqual(sleeps.count(1), 4)

                # 3. Opening driver (reads endpoints) + driver.reset() before bulk traffic -> still 0 extra resets!
                drv = mtp_ctx.openDevice(mtp_devs[0])
                drv.reset()
                self.assertEqual(qsock.reset_packets, 4)
                self.assertEqual(sleeps.count(1), 4)

                # 4. Bulk write traffic marks shared socket dirty -> next reset() MUST execute full real reset!
                drv.write(b"PTP-CMD-PAYLOAD")
                self.assertEqual(len(qsock.bulk_writes), 1)
                drv.reset()
                self.assertEqual(qsock.reset_packets, 8)
                self.assertEqual(sleeps.count(1), 8)

                # 5. Bulk read traffic on a separate UsbBackend sharing the same raw socket ALSO triggers real reset!
                raw_sock2 = _ScriptedQemuSocket(interface_class=USB_CLASS_MSC)
                b1 = qemu_driver.UsbBackend(raw_sock2)
                b2 = qemu_driver.UsbBackend(raw_sock2)
                b1.reset()
                self.assertEqual(raw_sock2.reset_packets, 4)
                b2.reset()  # Deduplicated!
                self.assertEqual(raw_sock2.reset_packets, 4)
                self.assertEqual(b2.read(0x81, 16), b"\xaa" * 16)
                b1.reset()  # Traffic occurred on b2 -> b1 MUST perform real reset!
                self.assertEqual(raw_sock2.reset_packets, 8)

                # 6. Mid-descriptor stall leaves socket dirty so recovery reset() executes in full
                raw_sock2.fail_next_descriptor = True
                with self.assertRaises(GenericUsbException):
                    b1.getDeviceDescriptor()
                b1.reset()
                self.assertEqual(raw_sock2.reset_packets, 12)
        finally:
            qemu_driver.sock = old_sock

    def test_camera_shell_read_backup_hex_formatting(self):
        class _StubBackupBackend(BackupPlatformBackend):
            def __init__(self):
                self.payload = b""

            def readBackup(self, prop_id):
                self.last_id = prop_id
                return self.payload

            def writeBackup(self, prop_id, data):
                pass

            def syncBackup(self):
                pass

            def getBackupStatus(self):
                return b""

            def getBackupData(self):
                return b""

            def setBackupData(self, data):
                pass

            def setBackupProtection(self, enable):
                pass

        be = _StubBackupBackend()
        shell = CameraShell(be)

        samples = [
            b"",
            b"\x0a",
            bytes(i & 0xFF for i in range(4096)),
            bytes((i * 73 + 19) & 0xFF for i in range(65536)),
        ]
        for raw in samples:
            expected = " ".join("%02x" % b for b in raw)
            for container in (raw, bytearray(raw), memoryview(raw)):
                be.payload = container
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    shell.readBackup("01640001")
                self.assertEqual(be.last_id, 0x01640001)
                self.assertEqual(buf.getvalue(), expected + "\n")

    def test_benchmark_harness_smoke(self):
        results = run_benchmarks(trials=3, quick=True)
        self.assertGreaterEqual(len(results), 8)
        for row in results:
            self.assertGreater(row["before_med"], 0.0)
            self.assertGreater(row["after_med"], 0.0)


def _stats_ms(samples):
    ordered = sorted(samples)
    med = statistics.median(ordered)
    if len(ordered) >= 4:
        q = statistics.quantiles(ordered, n=4)
        p25, p75 = q[0], q[2]
    else:
        p25, p75 = ordered[0], ordered[-1]
    return med, p25, p75


def _interleaved(trials, fn_before, fn_after):
    # Warmup
    fn_before()
    fn_after()
    before_ms = []
    after_ms = []
    for i in range(trials):
        if i % 2 == 0:
            t0 = time.perf_counter()
            fn_before()
            before_ms.append((time.perf_counter() - t0) * 1000.0)
            t0 = time.perf_counter()
            fn_after()
            after_ms.append((time.perf_counter() - t0) * 1000.0)
        else:
            t0 = time.perf_counter()
            fn_after()
            after_ms.append((time.perf_counter() - t0) * 1000.0)
            t0 = time.perf_counter()
            fn_before()
            before_ms.append((time.perf_counter() - t0) * 1000.0)
    return before_ms, after_ms


def run_benchmarks(trials=21, quick=False):
    rows = []

    def _add(label, kind, b_samples, a_samples):
        b_med, b_25, b_75 = _stats_ms(b_samples)
        a_med, a_25, a_75 = _stats_ms(a_samples)
        rows.append(
            {
                "label": label,
                "kind": kind,
                "before_med": b_med,
                "before_p25": b_25,
                "before_p75": b_75,
                "after_med": a_med,
                "after_p25": a_25,
                "after_p75": a_75,
                "speedup": b_med / a_med if a_med > 0 else 1.0,
            }
        )

    # 1. MEASURED: CameraShell.readBackup hex formatting (65 KB property dump)
    blob_65k = bytes((i * 37) & 0xFF for i in range(16384 if quick else 65536))
    b_s, a_s = _interleaved(
        trials,
        lambda: " ".join("%02x" % ord(blob_65k[i : i + 1]) for i in range(len(blob_65k))),
        lambda: blob_65k.hex(" "),
    )
    _add(f"CameraShell.readBackup hex format ({len(blob_65k) // 1024} KiB)", "MEASURED", b_s, a_s)

    # 2. MEASURED: usb_transfer_read zero-copy framing (8 MiB payload, 128 x 64 KiB chunks)
    n_chunks = 16 if quick else 128
    chunk_body = b"R" * 0xFFF8
    prepacked_resps = [struct.pack("<II", i, 0xFFF8) + chunk_body for i in range(n_chunks)] + [
        struct.pack("<II", n_chunks, 0) + b"\x00" * 0xFFF8
    ]

    class _BenchReadDev:
        def __init__(self):
            self.idx = 0

        def sendSonyExtCommand(self, _cmd, _req, _sz):
            r = prepacked_resps[self.idx]
            self.idx += 1
            return r

    def _stock_transfer_read():
        dev = _BenchReadDev()
        tr = usb_transfer.UsbSequenceTransfer(dev, 0x23)
        sink = io.BytesIO()
        while True:
            status = usb_transfer.UsbStatusMsg.tuple(status=0)
            msg = usb_transfer.UsbDataMsg.unpack(
                tr.send(usb_transfer.UsbStatusMsg.pack(**status._asdict()), usb_transfer.UsbDataMsg.size)
            )
            sink.write(msg.data[: msg.size])
            if msg.size == 0:
                break

    def _fast_transfer_read():
        dev = _BenchReadDev()
        tr = usb_transfer.UsbSequenceTransfer(dev, 0x23)
        sink = io.BytesIO()
        usb_transfer.usb_transfer_read(tr, sink)

    b_s, a_s = _interleaved(trials, _stock_transfer_read, _fast_transfer_read)
    _add(f"usb_transfer_read ({n_chunks} x 64 KiB chunks)", "MEASURED", b_s, a_s)

    # 3. MEASURED: usb_transfer_write reusable buffer + readinto (8 MiB payload)
    write_blob = b"W" * (n_chunks * 0xFFF8 + 512)
    status_ok_resps = [struct.pack("<II", i, 0) for i in range(n_chunks + 2)]

    class _BenchWriteDev:
        def __init__(self):
            self.idx = 0

        def sendSonyExtCommand(self, _cmd, _frame, _sz):
            r = status_ok_resps[self.idx]
            self.idx += 1
            return r

    def _stock_transfer_write():
        dev = _BenchWriteDev()
        tr = usb_transfer.UsbSequenceTransfer(dev, 0x23)
        f = io.BytesIO(write_blob)
        while True:
            data = f.read(0xFFF8)
            st = usb_transfer.UsbStatusMsg.unpack(
                tr.send(
                    usb_transfer.UsbDataMsg.pack(size=len(data), data=data.ljust(0xFFF8, b"\x00")),
                    usb_transfer.UsbStatusMsg.size,
                )
            )
            if len(data) == 0 or st.status == usb_transfer.USB_STATUS_CANCEL:
                break

    def _fast_transfer_write():
        dev = _BenchWriteDev()
        tr = usb_transfer.UsbSequenceTransfer(dev, 0x23)
        usb_transfer.usb_transfer_write(tr, io.BytesIO(write_blob))

    b_s, a_s = _interleaved(trials, _stock_transfer_write, _fast_transfer_write)
    _add(f"usb_transfer_write ({n_chunks} x 64 KiB chunks)", "MEASURED", b_s, a_s)

    # 4. MEASURED: TweakInterface.getTweaks() across 5 interactive menu refreshes
    raw_bk = _build_bk4_image("01_CE")

    class _MemBe:
        def getBackupData(self):
            return raw_bk

    ti_fast = platform_tweaks.TweakInterface(_MemBe())
    sweeps = 2 if quick else 5

    def _stock_tweak_sweeps():
        bf = ti_fast.backupPatch.backup
        total = 0
        for _ in range(sweeps):
            # Stock read 158 props + rebuilt 26-region dicts 2x per sweep
            for pid in (0x003C0373, 0x003C0374, 0x003C0375):
                for _k in range(3):
                    total += len(bf.getProperty(pid).data)
            for _k in range(3):
                total += len(bf.getProperty(0x003C04B6).data)
            for _k in range(4):
                b"".join(bf.getProperty(0x010D008F + j).data for j in range(35))
            _ = {k: list(v) for k, v in platform_backup.BackupInterface._DEFAULT_LANGUAGES.items()}["CE"]
            _ = {k: list(v) for k, v in platform_backup.BackupInterface._DEFAULT_LANGUAGES.items()}["ALLLANG"]
            for pid in (0x01070148, 0x01640001):
                for _k in range(3):
                    total += len(bf.getProperty(pid).data)
        return total

    def _fast_tweak_sweeps():
        for _ in range(sweeps):
            list(ti_fast.getTweaks())

    b_s, a_s = _interleaved(trials, _stock_tweak_sweeps, _fast_tweak_sweeps)
    _add(f"TweakInterface.getTweaks() ({sweeps} menu refreshes)", "MEASURED", b_s, a_s)

    # 5. MEASURED: getLiveStreamingServiceInfo unpack (8 service configs, 16 channels/formats each)
    n_svcs = 4 if quick else 8
    svc_parts = [struct.pack("<II", 1, n_svcs)]
    for idx in range(n_svcs):
        svc_parts.append(
            SonyExtCmdCamera.LiveStreamingServiceInfo1.pack(
                service=1,
                enabled=1,
                macId=b"mac_id",
                macSecret=b"mac_secret",
                macIssueTime=b"12345678",
                unknown=0,
            )
        )
        svc_parts.append(struct.pack("<17I", 16, *range(16)))
        svc_parts.append(SonyExtCmdCamera.LiveStreamingServiceInfo2.pack(shortURL=b"https://s.example/1", videoFormat=3))
        svc_parts.append(struct.pack("<17I", 16, *range(16)))
        svc_parts.append(
            SonyExtCmdCamera.LiveStreamingServiceInfo3.pack(
                enableRecordMode=1,
                videoTitle=b"Stream Title",
                videoDescription=b"Stream Description",
                videoTag=b"tag",
            )
        )
    svc_raw = b"".join(svc_parts)

    class _RawSvcCam(SonyExtCmdCamera):
        def __init__(self):
            pass

        def _sendCommand(self, *_a, **_kw):
            return svc_raw

    svc_cam = _RawSvcCam()

    def _stock_parse_svc():
        out = []
        data = io.BytesIO(svc_raw)
        data.read(4)
        for _ in range(struct.unpack("<I", data.read(4))[0]):
            i1 = SonyExtCmdCamera.LiveStreamingServiceInfo1.unpack(data.read(SonyExtCmdCamera.LiveStreamingServiceInfo1.size))
            ch = [struct.unpack("<I", data.read(4))[0] for _ in range(struct.unpack("<I", data.read(4))[0])]
            i2 = SonyExtCmdCamera.LiveStreamingServiceInfo2.unpack(data.read(SonyExtCmdCamera.LiveStreamingServiceInfo2.size))
            fm = [struct.unpack("<I", data.read(4))[0] for _ in range(struct.unpack("<I", data.read(4))[0])]
            i3 = SonyExtCmdCamera.LiveStreamingServiceInfo3.unpack(data.read(SonyExtCmdCamera.LiveStreamingServiceInfo3.size))
            out.append(
                OrderedDict(
                    e
                    for d in [i1._asdict(), {"channels": ch}, i2._asdict(), {"supportedFormats": fm}, i3._asdict()]
                    for e in d.items()
                )
            )
        return out

    iters_svc = 10 if quick else 40
    b_s, a_s = _interleaved(
        trials,
        lambda: [_stock_parse_svc() for _ in range(iters_svc)],
        lambda: [list(svc_cam.getLiveStreamingServiceInfo()) for _ in range(iters_svc)],
    )
    _add(f"getLiveStreamingServiceInfo ({n_svcs} services x {iters_svc})", "MEASURED", b_s, a_s)

    # 6. MEASURED: streamingCommand + NUL-padded field decode & pack (16 service entries)
    n_pack_svcs = 4 if quick else 16
    social_tuple = SonyExtCmdCamera.LiveStreamingSNSInfo.unpack(
        SonyExtCmdCamera.LiveStreamingSNSInfo.pack(
            twitterEnabled=1,
            twitterConsumerKey=b"ck_12345",
            twitterConsumerSecret=b"cs_12345",
            twitterAccessToken1=b"at_12345",
            twitterAccessTokenSecret=b"ats_12345",
            twitterMessage=b"Live!",
            facebookEnabled=1,
            facebookAccessToken=b"fb_12345",
            facebookMessage=b"FB Live!",
        )
    )
    pack_iters = 10 if quick else 50

    def _stock_sns_and_pack():
        for _ in range(pack_iters):
            for k, v in social_tuple._asdict().items():
                if k not in ("twitterEnabled", "facebookEnabled"):
                    _ = v.decode("ascii").split("\x00")[0]
            blob = b"\x01\x00\x00\x00" + struct.pack("<i", n_pack_svcs)
            for _i in range(n_pack_svcs):
                blob += SonyExtCmdCamera.LiveStreamingServiceInfo1.pack(
                    service=1,
                    enabled=1,
                    macId=b"id".ljust(41, b"\x00"),
                    macSecret=b"sec".ljust(41, b"\x00"),
                    macIssueTime=b"12345678",
                    unknown=0,
                )
                for c in [16] + list(range(16)):
                    blob += struct.pack("<i", c)
                blob += SonyExtCmdCamera.LiveStreamingServiceInfo2.pack(
                    shortURL=b"url".ljust(101, b"\x00"), videoFormat=1
                )
                for f_id in [16] + list(range(16)):
                    blob += struct.pack("<i", f_id)
                blob += SonyExtCmdCamera.LiveStreamingServiceInfo3.pack(
                    enableRecordMode=1,
                    videoTitle=b"title".ljust(401, b"\x00"),
                    videoDescription=b"desc".ljust(401, b"\x00"),
                    videoTag=b"tag".ljust(401, b"\x00"),
                )

    def _fast_sns_and_pack():
        ch = list(range(16))
        for _ in range(pack_iters):
            for k, v in zip(social_tuple._fields, social_tuple):
                if k not in ("twitterEnabled", "facebookEnabled"):
                    nul = v.find(0)
                    _ = (v if nul < 0 else v[:nul]).decode("ascii")
            parts = [struct.pack("<ii", 1, n_pack_svcs)]
            for _i in range(n_pack_svcs):
                parts.append(
                    SonyExtCmdCamera.LiveStreamingServiceInfo1.pack(
                        service=1, enabled=1, macId=b"id", macSecret=b"sec", macIssueTime=b"12345678", unknown=0
                    )
                )
                parts.append(struct.pack("<17i", 16, *ch))
                parts.append(SonyExtCmdCamera.LiveStreamingServiceInfo2.pack(shortURL=b"url", videoFormat=1))
                parts.append(struct.pack("<17i", 16, *ch))
                parts.append(
                    SonyExtCmdCamera.LiveStreamingServiceInfo3.pack(
                        enableRecordMode=1, videoTitle=b"title", videoDescription=b"desc", videoTag=b"tag"
                    )
                )
            _ = b"".join(parts)

    b_s, a_s = _interleaved(trials, _stock_sns_and_pack, _fast_sns_and_pack)
    _add(f"streamingCommand pack + NUL decode ({n_pack_svcs} svcs x {pack_iters})", "MEASURED", b_s, a_s)

    # 7. MEASURED: pmca.util dump32le + parse32le codec hot loop (vs stock wrapper functions)
    def _stock_dump32le(value):
        return struct.pack("<I", value)

    def _stock_parse32le(data):
        return struct.unpack("<I", data)[0]

    codec_iters = 5000 if quick else 50000
    b_s, a_s = _interleaved(
        trials,
        lambda: [_stock_parse32le(_stock_dump32le(i)) for i in range(codec_iters)],
        lambda: [pmca_util.parse32le(pmca_util.dump32le(i)) for i in range(codec_iters)],
    )
    _add(f"pmca.util dump32le+parse32le ({codec_iters} round-trips)", "MEASURED", b_s, a_s)

    # 8. MEASURED: wifiCommand multi-AP pack (32 access points x 50)
    n_aps = 8 if quick else 32
    ap_iters = 10 if quick else 50

    def _stock_wifi_pack():
        for _ in range(ap_iters):
            data = struct.pack("<i", n_aps)
            for idx in range(n_aps):
                data += SonyExtCmdCamera.APInfo.pack(
                    keyType=2,
                    sid=b"StudioNetwork".ljust(33, b"\x00"),
                    key=b"SecretPassphrase123".ljust(65, b"\x00"),
                )

    def _fast_wifi_pack():
        for _ in range(ap_iters):
            parts = [struct.pack("<i", n_aps)]
            for idx in range(n_aps):
                parts.append(
                    SonyExtCmdCamera.APInfo.pack(
                        keyType=2,
                        sid=b"StudioNetwork",
                        key=b"SecretPassphrase123",
                    )
                )
            _ = b"".join(parts)

    b_s, a_s = _interleaved(trials, _stock_wifi_pack, _fast_wifi_pack)
    _add(f"wifiCommand multi-AP pack ({n_aps} APs x {ap_iters})", "MEASURED", b_s, a_s)

    # 9. SIMULATED: QEMU shared-socket getDevice() MTP enumeration + open (1000 ms virtual sleep per reset step)
    def _sim_qemu_enum(stock_mode):
        sim_ms = [0.0]
        qsock = _ScriptedQemuSocket(interface_class=USB_CLASS_PTP, id_vendor=SONY_ID_VENDOR, id_product=0x099A)
        old_sock = qemu_driver.sock
        t0 = time.perf_counter()
        try:
            qemu_driver.sock = qsock
            with mock.patch.object(qemu_driver.time, "sleep", side_effect=lambda s: sim_ms.__setitem__(0, sim_ms[0] + s * 1000.0)):
                if stock_mode:
                    # Stock executed 4 full 4.0 s resets: MSC _getDevice, MTP _getDevice, MtpDevice, SonyMtpExtCmdDevice
                    for _ in range(4):
                        qsock._clean_tx_count = -1
                        if hasattr(qemu_driver.sock, "_clean_tx_count"):
                            qemu_driver.sock._clean_tx_count = -1
                        qemu_driver.UsbBackend(qsock).reset()
                else:
                    msc_ctx = qemu_driver.MscContext()
                    mtp_ctx = qemu_driver.MtpContext()
                    list(msc_ctx.listDevices(SONY_ID_VENDOR))
                    devs = list(mtp_ctx.listDevices(SONY_ID_VENDOR))
                    drv = mtp_ctx.openDevice(devs[0])
                    drv.reset()  # MtpDevice.__init__ reset (deduplicated; single SonyMtpExtCmdDevice construction)
        finally:
            qemu_driver.sock = old_sock
        return sim_ms[0] + (time.perf_counter() - t0) * 1000.0

    b_sim = []
    a_sim = []
    for i in range(trials):
        if i % 2 == 0:
            b_sim.append(_sim_qemu_enum(True))
            a_sim.append(_sim_qemu_enum(False))
        else:
            a_sim.append(_sim_qemu_enum(False))
            b_sim.append(_sim_qemu_enum(True))
    _add("QEMU shared-socket getDevice() MTP discovery (4.0 s/reset)", "SIMULATED", b_sim, a_sim)

    # 9b. SIMULATED: listDevices() physical USB MSC+MTP discovery (25 ms reset+session, 8 ms GetDeviceInfo)
    def _sim_list_devices(stock_double_init):
        sim_ms = [0.0]

        class _SimMtpDrv(BaseMtpDriver):
            def __init__(self):
                self._payload = _build_mtp_device_info_payload(
                    SONY_MANUFACTURER,
                    "ILCE-7C",
                    "",
                    [
                        SonyMtpExtCmdDevice.PTP_OC_SonyDiExtCmd_write,
                        SonyMtpExtCmdDevice.PTP_OC_SonyDiExtCmd_read,
                        SonyMtpExtCmdDevice.PTP_OC_SonyReqReconnect,
                    ],
                )

            def reset(self):
                sim_ms[0] += 18.0

            def sendCommand(self, code, args):
                sim_ms[0] += 7.0
                return MtpDevice.PTP_RC_OK

            def sendWriteCommand(self, code, args, data):
                return MtpDevice.PTP_RC_OK

            def sendReadCommand(self, code, args):
                sim_ms[0] += 8.0
                return MtpDevice.PTP_RC_OK, self._payload

        drv = _SimMtpDrv()
        t0 = time.perf_counter()
        if stock_double_init:
            _ = MtpDevice(drv).getDeviceInfo()
            _ = SonyMtpExtCmdDevice(drv)
        else:
            class _DL:
                def listDevices(self, _v):
                    return iter([(UsbDeviceHandle(None, SONY_ID_VENDOR, 0x099A), USB_CLASS_PTP, drv)])

            _ = list(cmd_usb.listDevices(_DL(), quiet=True))
        return sim_ms[0] + (time.perf_counter() - t0) * 1000.0

    b_ld = []
    a_ld = []
    for i in range(trials):
        if i % 2 == 0:
            b_ld.append(_sim_list_devices(True))
            a_ld.append(_sim_list_devices(False))
        else:
            a_ld.append(_sim_list_devices(False))
            b_ld.append(_sim_list_devices(True))
    _add("listDevices() MTP discovery (18 ms reset + 7 ms OpenSession)", "SIMULATED", b_ld, a_ld)

    # 10. Honest ~1.0x case: cold one-shot single-property BackupInterface.readProp
    cold_if = platform_backup.BackupFileDataInterface(io.BytesIO(raw_bk))
    cold_iters = 50 if quick else 300

    def _stock_cold_backup_interface_read():
        props = OrderedDict()
        props["androidPlatformVersion"] = platform_backup.BackupProp(cold_if, 0x01660024, 8)
        props["modelCode"] = platform_backup.BackupProp(cold_if, 0x00E70000, 5)
        props["modelName"] = platform_backup.BackupProp(cold_if, 0x003E0005, 16)
        props["serialNumber"] = platform_backup.BackupProp(cold_if, 0x00E70003, 4)
        props["recLimit"] = platform_backup.CompoundBackupProp(cold_if, [(0x003C0373 + i, 1) for i in range(3)])
        props["recLimit4k"] = platform_backup.BackupProp(cold_if, 0x003C04B6, 2)
        props["palNtscSelector"] = platform_backup.BackupProp(cold_if, 0x01070148, 1)
        props["language"] = platform_backup.CompoundBackupProp(cold_if, [(0x010D008F + i, 1) for i in range(35)])
        props["usbAppInstaller"] = platform_backup.BackupProp(cold_if, 0x01640001, 1)
        return props["usbAppInstaller"].read()

    b_s, a_s = _interleaved(
        trials,
        lambda: [_stock_cold_backup_interface_read() for _ in range(cold_iters)],
        lambda: [platform_backup.BackupInterface(cold_if).readProp("usbAppInstaller") for _ in range(cold_iters)],
    )
    _add(f"Honest baseline: cold one-shot BackupInterface.readProp (x{cold_iters})", "MEASURED", b_s, a_s)

    # 11. Honest ~1.0x case: USB-wire-dominated single 64 KiB chunk read (12 ms simulated USB bulk RTT)
    usb_rtt_ms = 12.0

    def _sim_single_chunk(fast):
        t0 = time.perf_counter()
        dev = _BenchReadDev()
        tr = usb_transfer.UsbSequenceTransfer(dev, 0x23)
        sink = io.BytesIO()
        if fast:
            req = bytearray(8)
            raw = tr.send_raw(req, 4 + 0xFFF8)
            sz = struct.unpack_from("<I", raw, 4)[0]
            sink.write(memoryview(raw)[8 : 8 + sz])
        else:
            st = usb_transfer.UsbStatusMsg.tuple(status=0)
            msg = usb_transfer.UsbDataMsg.unpack(
                tr.send(usb_transfer.UsbStatusMsg.pack(**st._asdict()), usb_transfer.UsbDataMsg.size)
            )
            sink.write(msg.data[: msg.size])
        return usb_rtt_ms + (time.perf_counter() - t0) * 1000.0

    b_one = [_sim_single_chunk(False) for _ in range(trials)]
    a_one = [_sim_single_chunk(True) for _ in range(trials)]
    _add("Honest baseline: 1-chunk USB read at 12 ms bus RTT", "SIMULATED", b_one, a_one)

    return rows


def _print_markdown_table(rows):
    print("| Workload | Before (median [IQR]) | After (median [IQR]) | Speedup | Evidence |")
    print("|---|---:|---:|---:|---|")
    for r in rows:
        print(
            "| {label} | `{b_med:.3f} ms [{b_25:.3f}–{b_75:.3f}]` | `{a_med:.3f} ms [{a_25:.3f}–{a_75:.3f}]` | **`{sp:.2f}x`** | `{kind}` |".format(
                label=r["label"],
                b_med=r["before_med"],
                b_25=r["before_p25"],
                b_75=r["before_p75"],
                a_med=r["after_med"],
                a_25=r["after_p25"],
                a_75=r["after_p75"],
                sp=r["speedup"],
                kind=r["kind"],
            )
        )


if __name__ == "__main__":
    if "--benchmark" in sys.argv:
        sys.argv.remove("--benchmark")
        _print_markdown_table(run_benchmarks(trials=21, quick=False))
    else:
        unittest.main()
