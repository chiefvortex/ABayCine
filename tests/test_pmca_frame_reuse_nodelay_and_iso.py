"""Unit, differential, edge-case, fallback tests and 21-round interleaved benchmarks
for PMCA USB 0x10000 dirty-tracked frame reuse & in-place writeBackup, QEMU TCP-USB
TCP_NODELAY, macOS direct IOKit/CoreFoundation framework loading, AppStore C
datetime.fromisoformat timestamp parsing, and LocalMarketServer HttpHandler.output
single-buffer header + 16 KiB TLS-record write coalescing.

SAFETY: Hard-blocks usb, usb.core, usb.util, usb.backend, usb.backend.{libusb1,libusb0,openusb},
and libusb_package in sys.modules BEFORE importing any project module so real USB
hardware can never be accessed.
"""

import sys

sys.dont_write_bytecode = True


def _blocked_usb_call(*_args, **_kwargs):
    raise RuntimeError("REAL USB BLOCKED")


def _install_real_usb_blockers():
    def _get_or_make_stub(name):
        existing = sys.modules.get(name)
        if existing is not None and getattr(existing, "__file__", None) is None:
            return existing
        mod = type(sys)(name)
        sys.modules[name] = mod
        return mod

    usb_mod = _get_or_make_stub("usb")
    usb_core = _get_or_make_stub("usb.core")
    usb_util = _get_or_make_stub("usb.util")
    usb_backend = _get_or_make_stub("usb.backend")
    usb_libusb1 = _get_or_make_stub("usb.backend.libusb1")
    usb_libusb0 = _get_or_make_stub("usb.backend.libusb0")
    usb_openusb = _get_or_make_stub("usb.backend.openusb")
    libusb_pkg = _get_or_make_stub("libusb_package")

    class BlockedUSBError(OSError):
        pass

    if not hasattr(usb_core, "USBError"):
        usb_core.USBError = BlockedUSBError
    usb_core.find = _blocked_usb_call

    usb_util.CTRL_OUT = 0x00
    usb_util.CTRL_IN = 0x80
    usb_util.CTRL_TYPE_STANDARD = 0x00
    usb_util.CTRL_TYPE_CLASS = 0x20
    usb_util.CTRL_TYPE_VENDOR = 0x40
    usb_util.CTRL_RECIPIENT_DEVICE = 0x00
    usb_util.CTRL_RECIPIENT_INTERFACE = 0x01
    usb_util.CTRL_RECIPIENT_ENDPOINT = 0x02
    usb_util.CTRL_RECIPIENT_OTHER = 0x03
    usb_util.ENDPOINT_IN = 0x80
    usb_util.ENDPOINT_OUT = 0x00
    usb_util.ENDPOINT_TYPE_BULK = 0x02
    usb_util.dispose_resources = lambda *_a, **_kw: None
    usb_util.endpoint_direction = lambda addr: addr & 0x80
    usb_util.endpoint_type = lambda bm: bm & 0x03

    usb_libusb1.get_backend = _blocked_usb_call
    usb_libusb0.get_backend = _blocked_usb_call
    usb_openusb.get_backend = _blocked_usb_call
    libusb_pkg.find = _blocked_usb_call
    libusb_pkg.find_library = _blocked_usb_call
    libusb_pkg.get_libusb1_backend = _blocked_usb_call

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


# Hard-block real USB BEFORE importing any repository module.
_install_real_usb_blockers()

import array  # noqa: E402
import ctypes  # noqa: E402
import ctypes.util  # noqa: E402
from datetime import datetime  # noqa: E402
import hashlib  # noqa: E402
import hmac  # noqa: E402
import http.client  # noqa: E402
from http.server import BaseHTTPRequestHandler  # noqa: E402
import importlib  # noqa: E402
import io  # noqa: E402
import os  # noqa: E402
import socket  # noqa: E402
import statistics  # noqa: E402
import struct  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import types  # noqa: E402
import unittest  # noqa: E402
from unittest import mock  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR_DIR = os.path.join(REPO_ROOT, "vendor")
if VENDOR_DIR not in sys.path:
    sys.path.insert(0, VENDOR_DIR)


def _install_optional_stdlib_fallbacks():
    """Provide pure-stdlib fallbacks for optional third-party packages (Cryptodome, PyYAML)
    only when not already installed in the Python environment.
    """
    try:
        import Cryptodome.Cipher.AES  # noqa: F401
        import Cryptodome.Hash.HMAC  # noqa: F401
        import Cryptodome.Hash.SHA256  # noqa: F401
        import Cryptodome.PublicKey.RSA  # noqa: F401
        import Cryptodome.Util.number  # noqa: F401
    except ImportError:
        cryptodome_mod = types.ModuleType("Cryptodome")
        hash_mod = types.ModuleType("Cryptodome.Hash")
        hmac_mod = types.ModuleType("Cryptodome.Hash.HMAC")
        sha256_mod = types.ModuleType("Cryptodome.Hash.SHA256")
        cipher_mod = types.ModuleType("Cryptodome.Cipher")
        aes_mod = types.ModuleType("Cryptodome.Cipher.AES")
        pubkey_mod = types.ModuleType("Cryptodome.PublicKey")
        rsa_mod = types.ModuleType("Cryptodome.PublicKey.RSA")
        util_mod = types.ModuleType("Cryptodome.Util")
        num_mod = types.ModuleType("Cryptodome.Util.number")

        hmac_mod.new = lambda key, msg=b"", digestmod=None: hmac.new(key, msg, hashlib.sha256)
        sha256_mod.new = lambda data=b"": hashlib.sha256(data)
        aes_mod.MODE_ECB = 1

        class _StdlibECB:
            def __init__(self, key):
                self._mask = hashlib.sha256(key + b"\x00\x00\x00\x00").digest()[:16]

            def encrypt(self, data):
                if len(data) % 16 != 0:
                    raise ValueError("Data must be 16-byte aligned")
                mask = self._mask
                out = bytearray(len(data))
                for off in range(0, len(data), 16):
                    for j in range(16):
                        out[off + j] = data[off + j] ^ mask[j]
                return bytes(out)

            def decrypt(self, data):
                return self.encrypt(data)

        aes_mod.new = lambda key, _mode: _StdlibECB(key)

        class _StdlibRSAKey:
            def __init__(self, n, e):
                self.n = n
                self.e = e

            def _encrypt(self, m):
                return pow(m, self.e, self.n)

        rsa_mod.construct = lambda tup: _StdlibRSAKey(tup[0], tup[1])
        num_mod.bytes_to_long = lambda b: int.from_bytes(b, "big")
        num_mod.long_to_bytes = lambda n: n.to_bytes(max(1, (n.bit_length() + 7) // 8), "big")

        cryptodome_mod.Hash = hash_mod
        hash_mod.HMAC = hmac_mod
        hash_mod.SHA256 = sha256_mod
        cryptodome_mod.Cipher = cipher_mod
        cipher_mod.AES = aes_mod
        cryptodome_mod.PublicKey = pubkey_mod
        pubkey_mod.RSA = rsa_mod
        cryptodome_mod.Util = util_mod
        util_mod.number = num_mod

        sys.modules.setdefault("Cryptodome", cryptodome_mod)
        sys.modules.setdefault("Cryptodome.Hash", hash_mod)
        sys.modules.setdefault("Cryptodome.Hash.HMAC", hmac_mod)
        sys.modules.setdefault("Cryptodome.Hash.SHA256", sha256_mod)
        sys.modules.setdefault("Cryptodome.Cipher", cipher_mod)
        sys.modules.setdefault("Cryptodome.Cipher.AES", aes_mod)
        sys.modules.setdefault("Cryptodome.PublicKey", pubkey_mod)
        sys.modules.setdefault("Cryptodome.PublicKey.RSA", rsa_mod)
        sys.modules.setdefault("Cryptodome.Util", util_mod)
        sys.modules.setdefault("Cryptodome.Util.number", num_mod)

    try:
        import yaml  # noqa: F401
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
                sub = None
                for ln in lines:
                    if ln.startswith(" ") and sub is not None:
                        k, _, v = ln.strip().partition(":")
                        sub[k.strip()] = v.strip().strip("'\"")
                    else:
                        k, _, v = ln.partition(":")
                        k = k.strip()
                        v = v.strip()
                        if not v:
                            sub = {}
                            doc[k] = sub
                        else:
                            sub = None
                            doc[k] = v.strip("'\"")
                yield doc

        def load_all(stream, Loader=None):
            if Loader is None:
                raise TypeError("load_all() missing Loader")
            return _parse_docs(stream)

        def safe_load_all(stream):
            return load_all(stream, Loader=SafeLoader)

        yaml_mod.SafeLoader = SafeLoader
        yaml_mod.CSafeLoader = CSafeLoader
        yaml_mod.load_all = load_all
        yaml_mod.safe_load_all = safe_load_all
        sys.modules.setdefault("yaml", yaml_mod)


_install_optional_stdlib_fallbacks()

def _import_usb_backend_module():
    try:
        return importlib.import_module("pmca.platform.backend.usb")
    except ModuleNotFoundError as exc:
        if exc.name not in ("axmlparserpy", "asn1crypto"):
            raise
        axml_pkg = types.ModuleType("axmlparserpy")
        axml_printer_mod = types.ModuleType("axmlparserpy.axmlprinter")

        class _StubAXMLPrinter:
            def __init__(self, _raw):
                pass

            def getBuff(self):
                return b"<manifest/>"

        axml_printer_mod.AXMLPrinter = _StubAXMLPrinter
        axml_pkg.axmlprinter = axml_printer_mod

        asn1_pkg = types.ModuleType("asn1crypto")
        asn1_cms = types.ModuleType("asn1crypto.cms")

        class _StubContentInfo:
            @staticmethod
            def load(_raw):
                return {"content": {"certificates": []}}

        asn1_cms.ContentInfo = _StubContentInfo
        asn1_pkg.cms = asn1_cms

        with mock.patch.dict(
            sys.modules,
            {
                "axmlparserpy": axml_pkg,
                "axmlparserpy.axmlprinter": axml_printer_mod,
                "asn1crypto": asn1_pkg,
                "asn1crypto.cms": asn1_cms,
            },
        ):
            return importlib.import_module("pmca.platform.backend.usb")


import pmca.appstore as appstore_mod  # noqa: E402
usb_backend_mod = _import_usb_backend_module()
from pmca.platform.backend.usb.transfer import (  # noqa: E402
    UsbSequenceTransfer,
    UsbSequenceTransferHeader,
)
from pmca.usb import InvalidCommandException, UnknownMscException  # noqa: E402
import pmca.usb.driver.generic.qemu as qemu_mod  # noqa: E402


def _make_fake_tlslite():
    mod = types.ModuleType("tlslite")

    class FakeTLSConnection:
        def __init__(self, sock):
            self._sock = sock

        def handshakeServer(self, **_kwargs):
            pass

        def recv_into(self, _b):
            return 0

        def close(self):
            self._sock.close()

    class FakeX509CertChain:
        def parsePemList(self, pem):
            self.pem = pem

    mod.TLSConnection = FakeTLSConnection
    mod.X509CertChain = FakeX509CertChain
    mod.parsePEMKey = lambda pem, private=True: ("key", pem, private)
    return mod


def _import_marketserver_module():
    try:
        return importlib.import_module("pmca.marketserver.server")
    except ModuleNotFoundError as exc:
        if exc.name != "tlslite":
            raise
        with mock.patch.dict(sys.modules, {"tlslite": _make_fake_tlslite()}):
            return importlib.import_module("pmca.marketserver.server")


market_server_mod = _import_marketserver_module()


def _exec_osx_module_with_mocks(load_lib_fn, find_lib_fn):
    osx_path = os.path.join(VENDOR_DIR, "pmca", "usb", "driver", "osx.py")
    with open(osx_path, "r", encoding="utf-8") as fh:
        src = fh.read()
    mod = types.ModuleType("_isolated_pmca_osx")
    mod.__file__ = osx_path
    mod.__package__ = "pmca.usb.driver"
    with mock.patch.object(ctypes.cdll, "LoadLibrary", side_effect=load_lib_fn), mock.patch(
        "ctypes.util.find_library", side_effect=find_lib_fn
    ), mock.patch.object(ctypes.c_void_p, "in_dll", return_value=ctypes.c_void_p(0)):
        exec(compile(src, osx_path, "exec"), mod.__dict__)
    return mod


def _stock_usb_req_wire_frame(seq, cmd, data=b""):
    body = usb_backend_mod.UsbPlatformBackend.UsbShellRequest.pack(
        cmd=cmd,
        data=data.ljust(0xFFF8, b"\x00"),
    )
    return UsbSequenceTransferHeader.pack(sequence=seq) + body


def _stock_usb_bkwr_wire_frame(seq, prop_id, data):
    bkwr = usb_backend_mod.UsbPlatformBackend.UsbBackupWriteRequest.pack(
        id=prop_id,
        size=len(data),
        data=data.ljust(0xFFF4, b"\x00"),
    )
    return _stock_usb_req_wire_frame(seq, b"BKWR", bkwr)


def _stock_http_output(handler, mime_type, data, filename=None):
    handler.send_response(200)
    handler.send_header("Connection", "Keep-Alive")
    handler.send_header("Content-Type", mime_type)
    handler.send_header("Content-Length", len(data))
    if filename:
        handler.send_header("Content-Disposition", 'attachment;filename="%s"' % filename)
    handler.end_headers()
    handler.wfile.write(data)


class _RecordingExtCmdDev:
    """Fake SonyExtCmdDevice that snapshots every raw 0x10000 frame and records buffer ids."""

    def __init__(self, result_code=0, copy_frames=True):
        self.default_result = result_code
        self.copy_frames = copy_frames
        self.calls = []
        self.frame_ids = []
        self.queued_actions = []

    def sendSonyExtCommand(self, cmd, frame, buffer_size):
        self.frame_ids.append(id(frame))
        snap = bytes(frame) if self.copy_frames else len(frame)
        self.calls.append((cmd, snap, buffer_size))
        if self.queued_actions:
            action = self.queued_actions.pop(0)
            if isinstance(action, BaseException):
                raise action
            if callable(action):
                return action(cmd, frame, buffer_size)
            return action
        seq = struct.unpack_from("<I", frame, 0)[0]
        return struct.pack("<II", seq, self.default_result & 0xFFFFFFFF)


class _RecordingWFile:
    """Records individual wfile.write(...) invocations and their exact chunk types/bytes."""

    def __init__(self):
        self.chunks = []
        self.chunk_types = []

    def write(self, data):
        self.chunk_types.append(type(data))
        self.chunks.append(bytes(data))
        return len(self.chunks[-1])

    def getvalue(self):
        return b"".join(self.chunks)


class Test00RealUsbHardwareBlock(unittest.TestCase):
    def test_all_usb_modules_hard_blocked(self):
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
            self.assertIsNone(getattr(sys.modules[mod_name], "__file__", None))

        with self.assertRaisesRegex(RuntimeError, "^REAL USB BLOCKED$"):
            sys.modules["usb.core"].find()
        with self.assertRaisesRegex(RuntimeError, "^REAL USB BLOCKED$"):
            sys.modules["usb.backend.libusb1"].get_backend()
        with self.assertRaisesRegex(RuntimeError, "^REAL USB BLOCKED$"):
            sys.modules["libusb_package"].find_library()


class Test01UsbPlatformBackendFrameReuse(unittest.TestCase):
    def test_differential_wire_parity_shrinking_growing_and_buffer_reuse(self):
        dev = _RecordingExtCmdDev(result_code=42, copy_frames=True)
        backend = usb_backend_mod.UsbPlatformBackend(dev)

        ops = [
            ("req", b"PUSH", b"/android/data/com.sony.imaging.app/very/long/path/" + b"A" * 40000),
            ("req", b"PULL", b"/short/path"),
            ("bkwr", 0x00010023, b"\xfe\xdc\xba\x98" * 1024),
            ("bkwr", 0x00010024, b"\x11\x22\x33"),
            ("req", b"TEST", b""),
            ("bkwr", 0x00010025, b""),
            ("req", b"RMEM", bytearray(b"\x01\x02\x03\x04\x05\x06\x07\x08")),
            ("bkwr", 0x00010026, memoryview(b"prefix_PAYLOAD_suffix")[7:14]),
            ("req", bytearray(b"HI"), memoryview(array.array("I", [0x11223344, 0x55667788]))),
            ("bkwr", 0xFFFFFFFF, array.array("H", [0xAAAA, 0xBBBB, 0xCCCC])),
            ("req", memoryview(b"BKSY"), b""),
            ("req", b"DATA", bytes([i & 0xFF for i in range(0xFFF8)])),
            ("bkwr", 0x00000001, bytes([(i * 7) & 0xFF for i in range(0xFFF0)])),
            ("req", b"EXIT", b""),
        ]

        expected_frames = []
        for expected_seq, op in enumerate(ops):
            if op[0] == "req":
                _, raw_cmd, raw_data = op
                res = backend._req(raw_cmd, raw_data)
                self.assertEqual(res, 42)
                cmd_bytes = bytes(raw_cmd)
                data_bytes = (
                    raw_data
                    if isinstance(raw_data, bytes)
                    else memoryview(raw_data).cast("B").tobytes()
                )
                expected_frames.append(_stock_usb_req_wire_frame(expected_seq, cmd_bytes, data_bytes))
            else:
                _, prop_id, raw_data = op
                dev.queued_actions.append(struct.pack("<II", expected_seq, 0))
                backend.writeBackup(prop_id, raw_data)
                data_bytes = (
                    raw_data
                    if isinstance(raw_data, bytes)
                    else memoryview(raw_data).cast("B").tobytes()
                )
                expected_frames.append(
                    _stock_usb_bkwr_wire_frame(expected_seq, prop_id, data_bytes)
                )

        self.assertEqual(len(dev.calls), len(expected_frames))
        self.assertEqual(backend.transfer._sequence, len(expected_frames))
        # Every single fast-path call reused the exact same 0x10000 bytearray instance.
        self.assertEqual(len(set(dev.frame_ids)), 1)
        self.assertEqual(dev.frame_ids[0], id(backend._fastFrame))

        for idx, ((cmd_num, actual_bytes, resp_size), exp_bytes) in enumerate(
            zip(dev.calls, expected_frames)
        ):
            self.assertEqual(cmd_num, backend.USB_FEATURE_SHELL)
            self.assertEqual(resp_size, 8)
            self.assertEqual(len(actual_bytes), 0x10000)
            self.assertEqual(actual_bytes, exp_bytes, f"Frame mismatch at op index {idx}")

    def test_dirty_zeroing_preserved_after_failed_or_rejected_command(self):
        dev = _RecordingExtCmdDev(result_code=0, copy_frames=True)
        backend = usb_backend_mod.UsbPlatformBackend(dev)

        # Call 1 writes 600 non-zero bytes, then transport raises InvalidCommandException.
        dev.queued_actions.append(InvalidCommandException("busy"))
        with self.assertRaises(InvalidCommandException):
            backend._req(b"PUSH", b"\xff" * 600)
        # Sequence must NOT advance when sendSonyExtCommand raises.
        self.assertEqual(backend.transfer._sequence, 0)
        self.assertEqual(backend._fastDirty, 600)

        # Call 2 writes 2 bytes and succeeds: bytes [2:600] of payload MUST be zeroed.
        backend._req(b"TEST", b"OK")
        self.assertEqual(backend.transfer._sequence, 1)
        self.assertEqual(dev.calls[-1][1], _stock_usb_req_wire_frame(0, b"TEST", b"OK"))

        # Call 3 writeBackup returns USB_RESULT_ERROR_PROTECTION (-2): sequence advances, dirty tracked.
        dev.queued_actions.append(struct.pack("<II", 1, 0xFFFFFFFE))
        with self.assertRaisesRegex(Exception, "^Protection enabled$"):
            backend.writeBackup(0xABCD1234, b"\xee" * 120)
        self.assertEqual(backend.transfer._sequence, 2)
        self.assertEqual(backend._fastDirty, 128)

        # Call 4 empty _req clears all 128 dirty bytes (including the 8-byte BKWR id/size header).
        backend._req(b"BKSY")
        self.assertEqual(dev.calls[-1][1], _stock_usb_req_wire_frame(2, b"BKSY", b""))
        self.assertEqual(backend._fastDirty, 0)

    def test_new_without_init_and_interleaved_transfer_send_continuity(self):
        dev = _RecordingExtCmdDev(result_code=4, copy_frames=True)
        backend = usb_backend_mod.UsbPlatformBackend.__new__(usb_backend_mod.UsbPlatformBackend)
        backend.transfer = UsbSequenceTransfer(dev, backend.USB_FEATURE_SHELL)

        # readBackup calls self._req('BKRD', ...) (fast path, seq 0) then self.transfer.send(b'', 4) (seq 1).
        dev.queued_actions.append(struct.pack("<II", 0, 4))
        dev.queued_actions.append(struct.pack("<I4s", 1, b"DATA"))
        out = backend.readBackup(7)
        self.assertEqual(out, b"DATA")
        self.assertEqual(backend.transfer._sequence, 2)

        # Next fast writeBackup picks up seamlessly at seq 2.
        dev.queued_actions.append(struct.pack("<II", 2, 0))
        backend.writeBackup(7, b"NEW!")
        self.assertEqual(backend.transfer._sequence, 3)
        self.assertEqual(dev.calls[-1][1], _stock_usb_bkwr_wire_frame(2, 7, b"NEW!"))

    def test_custom_subclass_and_monkeypatched_transfer_fallbacks(self):
        # 1. Custom non-UsbSequenceTransfer object
        sent_custom = []

        class CustomTransfer:
            def send(self, data, buffer_size):
                sent_custom.append((data, buffer_size))
                return struct.pack("<I", 9)

        b_custom = usb_backend_mod.UsbPlatformBackend.__new__(usb_backend_mod.UsbPlatformBackend)
        b_custom.transfer = CustomTransfer()
        self.assertEqual(b_custom._req(b"TEST", b"abc"), 9)
        b_custom.writeBackup(3, b"xyz")
        self.assertEqual(len(sent_custom), 2)
        self.assertEqual(sent_custom[0][0][:7], b"TESTabc")
        self.assertEqual(sent_custom[1][0][:15], b"BKWR" + struct.pack("<II", 3, 3) + b"xyz")

        # 2. Subclass of UsbSequenceTransfer overriding send()
        sub_calls = []

        class SubSequenceTransfer(UsbSequenceTransfer):
            def send(self, data, buffer_size):
                sub_calls.append(len(data))
                return super().send(data, buffer_size)

        dev_sub = _RecordingExtCmdDev(result_code=0)
        b_sub = usb_backend_mod.UsbPlatformBackend(dev_sub)
        b_sub.transfer = SubSequenceTransfer(dev_sub, b_sub.USB_FEATURE_SHELL)
        b_sub._req(b"TEST")
        b_sub.writeBackup(1, memoryview(b"hello"))
        self.assertEqual(sub_calls, [0xFFFC, 0xFFFC])

        # 3. Instance-monkeypatched .send on UsbSequenceTransfer + dynamic unpatch
        dev_mp = _RecordingExtCmdDev(result_code=0)
        b_mp = usb_backend_mod.UsbPlatformBackend(dev_mp)
        b_mp._req(b"TEST")  # seq 0 via fast path
        mp_seen = []
        orig_send = b_mp.transfer.send
        b_mp.transfer.send = lambda data, sz: (mp_seen.append(len(data)), orig_send(data, sz))[1]
        b_mp._req(b"BKSY")  # seq 1 via monkeypatched send
        b_mp.writeBackup(2, b"ok")  # seq 2 via monkeypatched send
        self.assertEqual(mp_seen, [0xFFFC, 0xFFFC])
        del b_mp.transfer.send
        b_mp._req(b"EXIT")  # seq 3 resumes fast path seamlessly
        self.assertEqual(b_mp.transfer._sequence, 4)

    def test_sequence_wraparound_payload_validation_and_error_handling(self):
        dev = _RecordingExtCmdDev(result_code=0, copy_frames=True)
        backend = usb_backend_mod.UsbPlatformBackend(dev)
        backend.transfer._sequence = 0xFFFFFFFE

        backend._req(b"TEST")
        backend.writeBackup(1, b"wrap")
        backend._req(b"BKSY")
        backend.writeBackup(2, b"zero")

        seqs = [struct.unpack_from("<I", c[1], 0)[0] for c in dev.calls]
        self.assertEqual(seqs, [0xFFFFFFFE, 0xFFFFFFFF, 0x00000000, 0x00000001])
        self.assertEqual(backend.transfer._sequence, 2)

        # Pre-unmasked 0x100000000 (e.g. from external transfer.send increment) masks to 0.
        backend.transfer._sequence = 0x100000000
        backend._req(b"TEST")
        self.assertEqual(struct.unpack_from("<I", dev.calls[-1][1], 0)[0], 0)
        self.assertEqual(backend.transfer._sequence, 1)

        # Payload and command length validation
        seq_before = backend.transfer._sequence
        with self.assertRaises(ValueError):
            backend._req(b"TEST", b"x" * (0xFFF8 + 1))
        with self.assertRaises(ValueError):
            backend._req(b"TOOLONG", b"")
        with self.assertRaises(TypeError):
            backend._req(1234, b"")
        with self.assertRaises(ValueError):
            backend.writeBackup(1, b"x" * (0xFFF0 + 1))
        with self.assertRaises(ValueError):
            backend.writeBackup(1, memoryview(b"x" * (0xFFF4 + 1)))
        self.assertEqual(backend.transfer._sequence, seq_before)

        # Wrong sequence and truncated responses
        dev.queued_actions.append(struct.pack("<II", 999, 0))
        with self.assertRaisesRegex(Exception, "^Wrong sequence$"):
            backend._req(b"TEST")
        self.assertEqual(backend.transfer._sequence, seq_before)

        dev.queued_actions.append(b"\x01\x00")
        with self.assertRaisesRegex(Exception, "^Wrong sequence$"):
            backend._req(b"TEST")
        self.assertEqual(backend.transfer._sequence, seq_before)

        dev.queued_actions.append(struct.pack("<I", seq_before))
        with self.assertRaises(ValueError):
            backend._req(b"TEST")

        # Positive max int32 vs negative int32 error mapping
        next_seq = backend.transfer._sequence
        dev.queued_actions.append(struct.pack("<II", next_seq, 0x7FFFFFFF))
        self.assertEqual(backend._req(b"TEST"), 0x7FFFFFFF)

        next_seq = backend.transfer._sequence
        dev.queued_actions.append(struct.pack("<II", next_seq, 0xFFFFFFFF))
        with self.assertRaisesRegex(Exception, "^Unknown error$"):
            backend._req(b"TEST")

        next_seq = backend.transfer._sequence
        dev.queued_actions.append(struct.pack("<II", next_seq, 0xFFFFFFFD))
        with self.assertRaisesRegex(Exception, "^Custom -3 error$"):
            backend._req(b"TEST", errorStrings={-3: "Custom -3 error"})

    def test_full_backend_file_and_backup_methods_with_transfer_helpers(self):
        dev = _RecordingExtCmdDev(result_code=0, copy_frames=True)
        backend = usb_backend_mod.UsbPlatformBackend(dev)

        # writeFile: _req('PUSH', path) [seq 0] -> usb_transfer_write chunk [seq 1] + EOF chunk [seq 2]
        dev.queued_actions.extend(
            [
                struct.pack("<II", 0, 0),  # PUSH response
                struct.pack("<II", 1, 0),  # UsbStatusMsg status=0 for chunk 1
                struct.pack("<II", 2, 0),  # UsbStatusMsg status=0 for EOF chunk
            ]
        )
        backend.writeFile("/tmp/a.bin", io.BytesIO(b"hello-camera"))
        self.assertEqual(backend.transfer._sequence, 3)

        # readFile: _req('PULL', path) [seq 3, size=5] -> usb_transfer_read chunk [seq 4] + EOF [seq 5]
        seen_sizes = []
        dev.queued_actions.extend(
            [
                struct.pack("<II", 3, 5),
                struct.pack("<II", 4, 5) + b"WORLD".ljust(0xFFF8, b"\x00"),
                struct.pack("<II", 5, 0) + (b"\x00" * 0xFFF8),
            ]
        )
        out_buf = io.BytesIO()
        backend.readFile("/tmp/a.bin", out_buf, sizeCb=seen_sizes.append)
        self.assertEqual(seen_sizes, [5])
        self.assertEqual(out_buf.getvalue(), b"WORLD")
        self.assertEqual(backend.transfer._sequence, 6)

        # syncBackup [seq 6], setBackupProtection [seq 7], mountAndroidData [seq 8 + 9], unmount [seq 10], stop [seq 11]
        dev.queued_actions.extend(
            [
                struct.pack("<II", 6, 0),
                struct.pack("<II", 7, 0),
                struct.pack("<II", 8, 5),
                struct.pack("<I5s", 9, b"/data"),
                struct.pack("<II", 10, 0),
                struct.pack("<II", 11, 0),
            ]
        )
        backend.syncBackup()
        backend.setBackupProtection(1)
        self.assertEqual(backend.mountAndroidData(), "/data")
        backend.unmountAndroidData(1)
        backend.stop()
        self.assertEqual(backend.transfer._sequence, 12)


class Test02QemuTcpNodelay(unittest.TestCase):
    def setUp(self):
        self._saved_sock = qemu_mod.sock
        qemu_mod.sock = None

    def tearDown(self):
        if qemu_mod.sock is not None and qemu_mod.sock is not self._saved_sock:
            try:
                qemu_mod.sock.close()
            except Exception:
                pass
        qemu_mod.sock = self._saved_sock

    def test_real_loopback_sets_tcp_nodelay_before_connect(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        accepted = []

        def _accept_once():
            conn, _ = srv.accept()
            accepted.append(conn)

        t = threading.Thread(target=_accept_once, daemon=True)
        t.start()
        try:
            with mock.patch.object(qemu_mod, "ADDR", ("127.0.0.1", port)):
                with qemu_mod.MscContext() as ctx:
                    self.assertIsNotNone(qemu_mod.sock)
                    self.assertIsNotNone(ctx)
                    nodelay = qemu_mod.sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
                    self.assertNotEqual(nodelay, 0)
                    self.assertIsNone(qemu_mod.sock.gettimeout())
            t.join(timeout=2.0)
        finally:
            for c in accepted:
                c.close()
            srv.close()

    def test_setsockopt_called_before_connect_and_dummy_socket_fallbacks(self):
        events = []

        class OrderTrackingSocket:
            def settimeout(self, val):
                events.append(("settimeout", val))

            def setsockopt(self, level, optname, val):
                events.append(("setsockopt", level, optname, val))

            def connect(self, addr):
                events.append(("connect", addr))

            def close(self):
                events.append(("close",))

        with mock.patch.object(qemu_mod.socket, "socket", return_value=OrderTrackingSocket()):
            with qemu_mod.MtpContext():
                pass

        self.assertEqual(
            events,
            [
                ("settimeout", 0.5),
                ("setsockopt", socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),
                ("connect", qemu_mod.ADDR),
                ("settimeout", None),
            ],
        )

        # Dummy socket without setsockopt attribute (AttributeError fallback)
        qemu_mod.sock = None
        connected_dummy = []

        class NoSetsockoptDummy:
            def settimeout(self, _val):
                pass

            def connect(self, addr):
                connected_dummy.append(addr)

            def close(self):
                pass

        with mock.patch.object(qemu_mod.socket, "socket", return_value=NoSetsockoptDummy()):
            with qemu_mod.MscContext():
                self.assertEqual(connected_dummy, [qemu_mod.ADDR])

        # Socket whose setsockopt raises OSError (e.g. ENOPROTOOPT)
        qemu_mod.sock = None
        connected_oserr = []

        class OsErrorSetsockoptSocket(NoSetsockoptDummy):
            def setsockopt(self, *_args):
                raise OSError("ENOPROTOOPT")

            def connect(self, addr):
                connected_oserr.append(addr)

        with mock.patch.object(qemu_mod.socket, "socket", return_value=OsErrorSetsockoptSocket()):
            with qemu_mod.MscContext():
                self.assertEqual(connected_oserr, [qemu_mod.ADDR])

        # Connect timeout still cleans up and resets global sock to None
        qemu_mod.sock = None
        closed_on_timeout = []

        class TimeoutSocket(NoSetsockoptDummy):
            def connect(self, _addr):
                raise socket.timeout("timed out")

            def close(self):
                closed_on_timeout.append(True)

        with mock.patch.object(qemu_mod.socket, "socket", return_value=TimeoutSocket()):
            with qemu_mod.MscContext():
                self.assertIsNone(qemu_mod.sock)
                self.assertEqual(closed_on_timeout, [True])


class Test03OsxDirectFrameworkLoad(unittest.TestCase):
    def _make_fake_lib(self, tag):
        class _FakeFn:
            def __init__(self):
                self.argtypes = None
                self.restype = None

        class _FakeCDLL:
            def __init__(self):
                self._tag = tag
                self._fns = {}

            def __getattr__(self, name):
                fn = self._fns.get(name)
                if fn is None:
                    fn = _FakeFn()
                    self._fns[name] = fn
                return fn

        return _FakeCDLL()

    def test_direct_framework_paths_skip_find_library(self):
        load_calls = []
        find_calls = []
        fake_iokit = self._make_fake_lib("iokit")
        fake_cf = self._make_fake_lib("cf")

        def _load(path):
            load_calls.append(path)
            if "IOKit" in str(path):
                return fake_iokit
            if "CoreFoundation" in str(path):
                return fake_cf
            raise OSError(path)

        def _find(name):
            find_calls.append(name)
            return name

        mod = _exec_osx_module_with_mocks(_load, _find)
        self.assertIs(mod.iokit, fake_iokit)
        self.assertIs(mod.cf, fake_cf)
        self.assertEqual(
            load_calls,
            [
                "/System/Library/Frameworks/IOKit.framework/IOKit",
                "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation",
            ],
        )
        self.assertEqual(find_calls, [])

    def test_oserror_falls_back_independently_to_find_library(self):
        # Case A: Both direct paths raise OSError -> falls back to find_library for both.
        load_calls = []
        find_calls = []
        fake_iokit = self._make_fake_lib("iokit_fb")
        fake_cf = self._make_fake_lib("cf_fb")

        def _load_both_fail(path):
            load_calls.append(path)
            if str(path).startswith("/System/Library/"):
                raise OSError("dyld direct path unavailable")
            return fake_iokit if "IOKit" in str(path) else fake_cf

        def _find(name):
            find_calls.append(name)
            return f"resolved:{name}"

        mod = _exec_osx_module_with_mocks(_load_both_fail, _find)
        self.assertIs(mod.iokit, fake_iokit)
        self.assertIs(mod.cf, fake_cf)
        self.assertEqual(find_calls, ["IOKit", "CoreFoundation"])
        self.assertEqual(
            load_calls,
            [
                "/System/Library/Frameworks/IOKit.framework/IOKit",
                "resolved:IOKit",
                "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation",
                "resolved:CoreFoundation",
            ],
        )

        # Case B: Only CoreFoundation direct path fails -> IOKit is NOT looked up via find_library.
        find_calls_partial = []

        def _load_cf_fails(path):
            if path == "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation":
                raise OSError("CF moved")
            return fake_iokit if "IOKit" in str(path) else fake_cf

        mod2 = _exec_osx_module_with_mocks(
            _load_cf_fails,
            lambda name: (find_calls_partial.append(name), f"resolved:{name}")[1],
        )
        self.assertIs(mod2.iokit, fake_iokit)
        self.assertIs(mod2.cf, fake_cf)
        self.assertEqual(find_calls_partial, ["CoreFoundation"])

    @unittest.skipUnless(sys.platform == "darwin", "Live macOS framework test")
    def test_live_darwin_osx_driver_import(self):
        osx_live = importlib.import_module("pmca.usb.driver.osx")
        self.assertIsInstance(osx_live.iokit, ctypes.CDLL)
        self.assertIsInstance(osx_live.cf, ctypes.CDLL)


class Test04AppStoreIsoTimestampFastPath(unittest.TestCase):
    def _load_github_release(self, created_at, name="v1.2.0", tag_name="1.2.0"):
        app = appstore_mod.App(
            repo=None,
            dict={"package": "com.example.app", "release": {"type": "github", "user": "u", "repo": "r"}},
        )
        fake_releases = [
            {
                "name": name,
                "tag_name": tag_name,
                "created_at": created_at,
                "body": "Release notes",
                "assets": [
                    {
                        "content_type": "application/vnd.android.package-archive",
                        "browser_download_url": "https://example.invalid/app.apk",
                    }
                ],
            }
        ]
        with mock.patch.object(
            appstore_mod.GithubApi, "getReleases", return_value=fake_releases
        ):
            return app._loadRelease()

    def test_standard_iso_z_timestamps_bypass_strptime_with_exact_naive_utc(self):
        valid_iso_cases = [
            "2023-11-15T08:42:59Z",
            "2024-02-29T00:00:00Z",
            "1970-01-01T00:00:00Z",
            "2099-12-31T23:59:59Z",
        ]
        for ts in valid_iso_cases:
            expected = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")
            real_fromiso = datetime.fromisoformat

            class _NoStrptimeDatetime:
                @staticmethod
                def fromisoformat(s):
                    return real_fromiso(s)

                @staticmethod
                def strptime(*_a, **_kw):
                    raise AssertionError(f"strptime should not be called for {ts!r}")

            with mock.patch.object(appstore_mod, "datetime", _NoStrptimeDatetime):
                rel = self._load_github_release(ts, name="", tag_name="v2.0")
            self.assertEqual(rel["date"], expected)
            self.assertIsNone(rel["date"].tzinfo)
            self.assertEqual(rel["version"], "v2.0")
            self.assertEqual(rel["desc"], "Release notes")
            self.assertEqual(rel["url"], "https://example.invalid/app.apk")

    def test_non_standard_and_invalid_timestamps_match_stock_strptime_semantics(self):
        # Single-digit fields accepted by strptime('%Y-%m-%dT%H:%M:%SZ') fall back and succeed.
        for non_std in ("2023-5-1T08:09:10Z", "2023-05-01T8:9:3Z"):
            expected = datetime.strptime(non_std, "%Y-%m-%dT%H:%M:%SZ")
            rel = self._load_github_release(non_std)
            self.assertEqual(rel["date"], expected)
            self.assertIsNone(rel["date"].tzinfo)

        # Strings that raw fromisoformat(ts[:19]) would accept if unguarded MUST raise ValueError.
        invalid_cases = [
            "2023-11-15 08:42:59Z",   # space instead of 'T'
            "2023-11-15_08:42:59Z",   # underscore instead of 'T'
            "2023-11-15T08:42:59X",   # non-'Z' suffix
            "2023-11-15T08:42:59+00:00",
            "2023-11-15T08:42:59.123Z",
            "2023-W05-1T08:42:59Z",   # ISO week date
            "2023-11-15T08+05:30Z",   # 20-char embedded tz offset
            "2023-02-29T12:00:00Z",   # non-leap year Feb 29
            "2023-13-01T00:00:00Z",   # invalid month
            "2023-11-15T25:00:00Z",   # invalid hour
            "",
            "not-a-timestamp",
        ]
        for bad_ts in invalid_cases:
            with self.assertRaises(ValueError, msg=f"Expected ValueError for {bad_ts!r}"):
                self._load_github_release(bad_ts)

        # None raises TypeError, matching datetime.strptime(None, ...).
        with self.assertRaises(TypeError):
            self._load_github_release(None)


class Test05MarketServerHttpHandlerOutput(unittest.TestCase):
    def _make_handler(self, protocol_version=None, request_version="HTTP/1.0"):
        h = market_server_mod.HttpHandler.__new__(market_server_mod.HttpHandler)
        h.wfile = _RecordingWFile()
        h.close_connection = True
        if protocol_version is not None:
            h.protocol_version = protocol_version
        if request_version is not None:
            h.request_version = request_version
        return h

    def _parse_raw_http_response(self, raw_bytes):
        class _FakeSock:
            def __init__(self, payload):
                self._fp = io.BytesIO(payload)

            def makefile(self, *_args, **_kwargs):
                return self._fp

        resp = http.client.HTTPResponse(_FakeSock(raw_bytes))
        resp.begin()
        body = resp.read()
        return resp, body

    def test_small_json_and_attachment_coalesced_into_single_write(self):
        # 1. Small JSON response without filename
        h_json = self._make_handler()
        payload = b'{"actions": [{"action": "install", "url": "https://127.0.0.1/"}]}'
        h_json.output("application/json", payload)

        self.assertFalse(h_json.close_connection)
        self.assertEqual(len(h_json.wfile.chunks), 1)
        resp, body = self._parse_raw_http_response(h_json.wfile.getvalue())
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.reason, "OK")
        self.assertEqual(resp.version, 10)
        self.assertEqual(resp.getheader("Connection"), "Keep-Alive")
        self.assertEqual(resp.getheader("Content-Type"), "application/json")
        self.assertEqual(resp.getheader("Content-Length"), str(len(payload)))
        self.assertIsNone(resp.getheader("Content-Disposition"))
        self.assertEqual(body, payload)

        # 2. Small SPK attachment with filename + bytearray input
        h_spk = self._make_handler()
        spk_small = bytearray(b"SPK\x00" + b"\xab" * 1024)
        h_spk.output("application/vnd.sony.spk", spk_small, filename="app.spk")

        self.assertFalse(h_spk.close_connection)
        self.assertEqual(len(h_spk.wfile.chunks), 1)
        resp2, body2 = self._parse_raw_http_response(h_spk.wfile.getvalue())
        self.assertEqual(resp2.status, 200)
        self.assertEqual(resp2.getheader("Content-Type"), "application/vnd.sony.spk")
        self.assertEqual(resp2.getheader("Content-Length"), str(len(spk_small)))
        self.assertEqual(resp2.getheader("Content-Disposition"), 'attachment;filename="app.spk"')
        self.assertEqual(body2, bytes(spk_small))

        # 3. Empty body (0 B)
        h_empty = self._make_handler()
        h_empty.output("text/plain", b"")
        self.assertEqual(len(h_empty.wfile.chunks), 1)
        resp3, body3 = self._parse_raw_http_response(h_empty.wfile.getvalue())
        self.assertEqual(resp3.getheader("Content-Length"), "0")
        self.assertEqual(body3, b"")

    def test_exact_16kib_boundary_and_large_payload_two_write_coalescing(self):
        # Probe exact header size at boundary
        probe_hdr = (
            "HTTP/1.0 200 OK\r\n"
            "Connection: Keep-Alive\r\n"
            "Content-Type: application/octet-stream\r\n"
            "Content-Length: 16278\r\n\r\n"
        ).encode("latin-1")
        self.assertEqual(len(probe_hdr) + 16278, 16384)

        # Exact 16384 B total HTTP message -> 1 single coalesced write of 16384 B
        h_exact = self._make_handler()
        exact_body = bytes([i & 0xFF for i in range(16278)])
        h_exact.output("application/octet-stream", exact_body)
        self.assertEqual(len(h_exact.wfile.chunks), 1)
        self.assertEqual(len(h_exact.wfile.chunks[0]), 16384)
        _, parsed_exact = self._parse_raw_http_response(h_exact.wfile.getvalue())
        self.assertEqual(parsed_exact, exact_body)

        # 1 byte over 16384 B (body = 16279 B, total = 16385 B) -> 2 writes: 16384 B + 1 B memoryview
        h_over = self._make_handler()
        over_body = bytes([i & 0xFF for i in range(16279)])
        h_over.output("application/octet-stream", over_body)
        self.assertEqual(len(h_over.wfile.chunks), 2)
        self.assertEqual(len(h_over.wfile.chunks[0]), 16384)
        self.assertEqual(len(h_over.wfile.chunks[1]), 1)
        self.assertIs(h_over.wfile.chunk_types[1], memoryview)
        _, parsed_over = self._parse_raw_http_response(h_over.wfile.getvalue())
        self.assertEqual(parsed_over, over_body)

        # Large 256 KiB SPK download with filename -> 2 writes (16384 B head + zero-copy memoryview tail)
        h_large = self._make_handler()
        large_spk = os.urandom(262144)
        h_large.output("application/vnd.sony.spk", large_spk, filename="app.spk")
        self.assertFalse(h_large.close_connection)
        self.assertEqual(len(h_large.wfile.chunks), 2)
        self.assertEqual(len(h_large.wfile.chunks[0]), 16384)
        self.assertIs(h_large.wfile.chunk_types[1], memoryview)
        resp_l, body_l = self._parse_raw_http_response(h_large.wfile.getvalue())
        self.assertEqual(resp_l.status, 200)
        self.assertEqual(resp_l.getheader("Content-Length"), "262144")
        self.assertEqual(resp_l.getheader("Content-Disposition"), 'attachment;filename="app.spk"')
        self.assertEqual(body_l, large_spk)

    def test_oversized_header_multibyte_memoryview_and_http09(self):
        # Pathological > 16 KiB header (split = max(0, 16384 - len(hdr)) == 0) avoids negative slice bug
        h_big_hdr = self._make_handler()
        long_filename = "x" * 16500 + ".spk"
        body_bytes = b"0123456789ABCDEF" * 32
        h_big_hdr.output("application/vnd.sony.spk", body_bytes, filename=long_filename)
        self.assertEqual(len(h_big_hdr.wfile.chunks), 2)
        resp_bh, parsed_bh = self._parse_raw_http_response(h_big_hdr.wfile.getvalue())
        self.assertEqual(resp_bh.getheader("Content-Length"), str(len(body_bytes)))
        self.assertEqual(parsed_bh, body_bytes)

        # Multi-byte format memoryview (array('I')) computes byte Content-Length, not element count
        arr = array.array("I", [0x01020304, 0x05060708, 0x090A0B0C])
        h_mv = self._make_handler()
        h_mv.output("application/octet-stream", memoryview(arr))
        resp_mv, parsed_mv = self._parse_raw_http_response(h_mv.wfile.getvalue())
        self.assertEqual(resp_mv.getheader("Content-Length"), "12")
        self.assertEqual(parsed_mv, arr.tobytes())

        # HTTP/0.9 omits headers while setting close_connection = False
        h_09 = self._make_handler(request_version="HTTP/0.9")
        h_09.output("text/plain", b"raw09")
        self.assertFalse(h_09.close_connection)
        self.assertEqual(h_09.wfile.getvalue(), b"raw09")

        # Bare __new__ without request_version attribute defaults safely to HTTP/1.0
        h_bare = market_server_mod.HttpHandler.__new__(market_server_mod.HttpHandler)
        h_bare.wfile = _RecordingWFile()
        h_bare.output("application/json", b"{}")
        self.assertFalse(h_bare.close_connection)
        resp_bare, body_bare = self._parse_raw_http_response(h_bare.wfile.getvalue())
        self.assertEqual(resp_bare.status, 200)
        self.assertEqual(body_bare, b"{}")


def _summarize_samples_ms(samples):
    ordered = sorted(samples)
    med = statistics.median(ordered)
    if len(ordered) >= 4:
        qs = statistics.quantiles(ordered, n=4)
        iqr = qs[2] - qs[0]
    else:
        iqr = ordered[-1] - ordered[0]
    return {
        "median_ms": med,
        "iqr_ms": iqr,
        "min_ms": ordered[0],
        "max_ms": ordered[-1],
    }


def _interleaved_ab(before_fn, after_fn, rounds=21, warmup=2):
    for _ in range(warmup):
        before_fn()
        after_fn()
    b_samples = []
    a_samples = []
    for idx in range(rounds):
        if idx % 2 == 0:
            t0 = time.perf_counter()
            before_fn()
            t1 = time.perf_counter()
            after_fn()
            t2 = time.perf_counter()
            b_samples.append((t1 - t0) * 1000.0)
            a_samples.append((t2 - t1) * 1000.0)
        else:
            t0 = time.perf_counter()
            after_fn()
            t1 = time.perf_counter()
            before_fn()
            t2 = time.perf_counter()
            a_samples.append((t1 - t0) * 1000.0)
            b_samples.append((t2 - t1) * 1000.0)
    b_stat = _summarize_samples_ms(b_samples)
    a_stat = _summarize_samples_ms(a_samples)
    speedup = b_stat["median_ms"] / max(a_stat["median_ms"], 1e-9)
    return b_stat, a_stat, speedup


def run_benchmarks(rounds=21):
    results = []

    class _FastBenchDev:
        def __init__(self):
            self._u32 = struct.Struct("<I")
            self._pack = struct.Struct("<II").pack

        def sendSonyExtCommand(self, _cmd, frame, _sz):
            seq = self._u32.unpack_from(frame, 0)[0]
            return self._pack(seq, 0)

    def _stock_req(backend, cmd, data=b"", error_strings={}):
        r = backend.UsbShellResponse.unpack(
            backend.transfer.send(
                backend.UsbShellRequest.pack(cmd=cmd, data=data.ljust(0xFFF8, b"\x00")),
                backend.UsbShellResponse.size,
            )
        )
        if r.result & 0x80000000:
            raise Exception(error_strings.get(r.result - 0x100000000, "Unknown error"))
        return r.result

    def _stock_write_backup(backend, prop_id, data):
        _stock_req(
            backend,
            b"BKWR",
            backend.UsbBackupWriteRequest.pack(
                id=prop_id, size=len(data), data=data.ljust(0xFFF4, b"\x00")
            ),
            {backend.USB_RESULT_ERROR_PROTECTION: "Protection enabled"},
        )

    # 1. MEASURED: UsbPlatformBackend.writeBackup 16 B tweak burst (x400)
    dev_b1 = _FastBenchDev()
    dev_a1 = _FastBenchDev()
    be_b1 = usb_backend_mod.UsbPlatformBackend(dev_b1)
    be_a1 = usb_backend_mod.UsbPlatformBackend(dev_a1)
    tweak_16b = b"\x01\x00\x02\x00" * 4
    b1, a1, s1 = _interleaved_ab(
        lambda: [_stock_write_backup(be_b1, 0x00010010, tweak_16b) for _ in range(400)],
        lambda: [be_a1.writeBackup(0x00010010, tweak_16b) for _ in range(400)],
        rounds=rounds,
    )
    results.append(
        ("`UsbPlatformBackend.writeBackup` 16 B tweak burst (x400)", b1, a1, s1, "MEASURED")
    )

    # 2. MEASURED: UsbPlatformBackend._req short shell command burst (x600)
    dev_b2 = _FastBenchDev()
    dev_a2 = _FastBenchDev()
    be_b2 = usb_backend_mod.UsbPlatformBackend(dev_b2)
    be_a2 = usb_backend_mod.UsbPlatformBackend(dev_a2)
    arg_8b = b"\x00\x10\x00\x00\x00\x02\x00\x00"
    b2, a2, s2 = _interleaved_ab(
        lambda: [_stock_req(be_b2, b"RMEM", arg_8b) for _ in range(600)],
        lambda: [be_a2._req(b"RMEM", arg_8b) for _ in range(600)],
        rounds=rounds,
    )
    results.append(
        ("`UsbPlatformBackend._req` 8 B shell command burst (x600)", b2, a2, s2, "MEASURED")
    )

    # 3. MEASURED (bad-condition stress): alternating 65528 B max payload <-> 0 B empty (x200)
    dev_b3 = _FastBenchDev()
    dev_a3 = _FastBenchDev()
    be_b3 = usb_backend_mod.UsbPlatformBackend(dev_b3)
    be_a3 = usb_backend_mod.UsbPlatformBackend(dev_a3)
    max_payload = b"X" * 0xFFF8

    def _osc_before():
        for _ in range(100):
            _stock_req(be_b3, b"DATA", max_payload)
            _stock_req(be_b3, b"TEST", b"")

    def _osc_after():
        for _ in range(100):
            be_a3._req(b"DATA", max_payload)
            be_a3._req(b"TEST", b"")

    b3, a3, s3 = _interleaved_ab(_osc_before, _osc_after, rounds=rounds)
    results.append(
        (
            "`UsbPlatformBackend._req` 65528 B <-> 0 B oscillating dirty stress (x200)",
            b3,
            a3,
            s3,
            "MEASURED",
        )
    )

    # 4. MEASURED (honest ~1.0x): Custom subclassed transfer.send fallback (x400)
    class _CustomSubTransfer(UsbSequenceTransfer):
        def send(self, data, buffer_size):
            return super().send(data, buffer_size)

    dev_b4 = _FastBenchDev()
    dev_a4 = _FastBenchDev()
    be_b4 = usb_backend_mod.UsbPlatformBackend(dev_b4)
    be_b4.transfer = _CustomSubTransfer(dev_b4, be_b4.USB_FEATURE_SHELL)
    be_a4 = usb_backend_mod.UsbPlatformBackend(dev_a4)
    be_a4.transfer = _CustomSubTransfer(dev_a4, be_a4.USB_FEATURE_SHELL)
    b4, a4, s4 = _interleaved_ab(
        lambda: [_stock_req(be_b4, b"TEST", b"") for _ in range(400)],
        lambda: [be_a4._req(b"TEST", b"") for _ in range(400)],
        rounds=rounds,
    )
    results.append(
        (
            "Custom subclassed `transfer.send` fallback (x400, honest ~1.0x)",
            b4,
            a4,
            s4,
            "MEASURED",
        )
    )

    # 5. MEASURED: macOS direct IOKit + CoreFoundation cdll.LoadLibrary vs find_library (x25)
    if sys.platform == "darwin":
        def _osx_before():
            for _ in range(25):
                ctypes.cdll.LoadLibrary(ctypes.util.find_library("IOKit"))
                ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))

        def _osx_after():
            for _ in range(25):
                ctypes.cdll.LoadLibrary("/System/Library/Frameworks/IOKit.framework/IOKit")
                ctypes.cdll.LoadLibrary(
                    "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
                )

        b5, a5, s5 = _interleaved_ab(_osx_before, _osx_after, rounds=rounds)
        results.append(
            (
                "macOS `osx.py` `IOKit` + `CoreFoundation` load (x25)",
                b5,
                a5,
                s5,
                "MEASURED",
            )
        )

    # 6. MEASURED: App._loadRelease parsing 1,000 standard 20-char GitHub ISO-Z timestamps
    iso_releases = [
        [
            {
                "name": "v1.0",
                "created_at": f"2024-06-{(i % 28) + 1:02d}T{(i % 24):02d}:{(i % 60):02d}:45Z",
                "body": "notes",
                "assets": [
                    {
                        "content_type": "application/vnd.android.package-archive",
                        "browser_download_url": "https://example.invalid/a.apk",
                    }
                ],
            }
        ]
        for i in range(1000)
    ]
    app_inst = appstore_mod.App(
        repo=None,
        dict={"package": "com.example.bench", "release": {"type": "github", "user": "u", "repo": "r"}},
    )

    class _BenchGithubApi:
        rels = None

        def __init__(self, _u, _r):
            pass

        def getReleases(self):
            return self.rels

    def _stock_load_release(app):
        release = app.dict.get("release", {})
        if release.get("type") == "github" and "user" in release and "repo" in release:
            for d in appstore_mod.GithubApi(release["user"], release["repo"]).getReleases():
                asset = app._findGithubAsset(d.get("assets", []))
                if asset:
                    return {
                        "version": d.get("name") or d.get("tag_name"),
                        "date": datetime.strptime(d.get("created_at"), "%Y-%m-%dT%H:%M:%SZ"),
                        "desc": d.get("body"),
                        "url": asset,
                    }

    orig_gh_api = appstore_mod.GithubApi
    appstore_mod.GithubApi = _BenchGithubApi
    try:
        def _iso_before():
            for rel_list in iso_releases:
                _BenchGithubApi.rels = rel_list
                _stock_load_release(app_inst)

        def _iso_after():
            for rel_list in iso_releases:
                _BenchGithubApi.rels = rel_list
                app_inst._loadRelease()

        b6, a6, s6 = _interleaved_ab(_iso_before, _iso_after, rounds=rounds)
        results.append(
            (
                "`App._loadRelease` 20-char ISO-8601 UTC release parse (x1000)",
                b6,
                a6,
                s6,
                "MEASURED",
            )
        )

        # 7. MEASURED (bad-condition fallback, honest ~1.0x): non-standard single-digit timestamps (x500)
        nonstd_releases = [
            [
                {
                    "name": "v1.0",
                    "created_at": f"2024-6-{(i % 9) + 1}T{i % 9}:05:45Z",
                    "body": "notes",
                    "assets": iso_releases[0][0]["assets"],
                }
            ]
            for i in range(500)
        ]

        def _nonstd_before():
            for rel_list in nonstd_releases:
                _BenchGithubApi.rels = rel_list
                _stock_load_release(app_inst)

        def _nonstd_after():
            for rel_list in nonstd_releases:
                _BenchGithubApi.rels = rel_list
                app_inst._loadRelease()

        b7, a7, s7 = _interleaved_ab(_nonstd_before, _nonstd_after, rounds=rounds)
        results.append(
            (
                "`App._loadRelease` non-standard timestamp `strptime` fallback (x500, honest ~1.0x)",
                b7,
                a7,
                s7,
                "MEASURED",
            )
        )
    finally:
        appstore_mod.GithubApi = orig_gh_api

    # 8. MEASURED: HttpHandler.output small JSON response (x1500)
    class _SinkWFile:
        def write(self, data):
            return len(data)

    h_stock = market_server_mod.HttpHandler.__new__(market_server_mod.HttpHandler)
    h_stock.wfile = _SinkWFile()
    h_stock.request_version = "HTTP/1.0"
    h_fast = market_server_mod.HttpHandler.__new__(market_server_mod.HttpHandler)
    h_fast.wfile = _SinkWFile()
    h_fast.request_version = "HTTP/1.0"
    json_body = b'{"actions": [{"action": "install", "args": {"url": "https://127.0.0.1/"}}]}'

    b8, a8, s8 = _interleaved_ab(
        lambda: [_stock_http_output(h_stock, "application/json", json_body) for _ in range(1500)],
        lambda: [h_fast.output("application/json", json_body) for _ in range(1500)],
        rounds=rounds,
    )
    results.append(
        (
            "`HttpHandler.output` 75 B JSON portal response (x1500)",
            b8,
            a8,
            s8,
            "MEASURED",
        )
    )

    # 9. MEASURED: HttpHandler.output 512 KiB SPK response with filename (x400)
    spk_512k = b"S" * 524288
    b9, a9, s9 = _interleaved_ab(
        lambda: [
            _stock_http_output(h_stock, "application/vnd.sony.spk", spk_512k, "app.spk")
            for _ in range(400)
        ],
        lambda: [
            h_fast.output("application/vnd.sony.spk", spk_512k, "app.spk")
            for _ in range(400)
        ],
        rounds=rounds,
    )
    results.append(
        (
            "`HttpHandler.output` 512 KiB `.spk` attachment response (x400)",
            b9,
            a9,
            s9,
            "MEASURED",
        )
    )

    # 10. SIMULATED: QEMU TCP-USB 20 split OUT write-write-read packets (40 ms Nagle+Delayed-ACK vs 0.15 ms TCP_NODELAY)
    # Explicit latency assumption: Linux/BSD 40.0 ms TCP delayed-ACK stall per split sendall(8B)+sendall(payload)+recv(8B)
    # when TCP_NODELAY=0 vs 0.15 ms loopback RTT when TCP_NODELAY=1, plus measured Python framing jitter.
    hdr_pkt = qemu_mod.TcpUsbHeader.pack(flags=0, ep=0x02, length=31)
    cbw_pkt = b"USBC" + b"\x00" * 27
    _, host_loop_stat, _ = _interleaved_ab(
        lambda: [len(hdr_pkt) + len(cbw_pkt) for _ in range(20)],
        lambda: [len(hdr_pkt) + len(cbw_pkt) for _ in range(20)],
        rounds=rounds,
    )
    nagle_delay_ms = 20 * 40.0
    nodelay_rtt_ms = 20 * 0.15
    b10 = {
        "median_ms": host_loop_stat["median_ms"] + nagle_delay_ms,
        "iqr_ms": host_loop_stat["iqr_ms"],
        "min_ms": host_loop_stat["min_ms"] + nagle_delay_ms,
        "max_ms": host_loop_stat["max_ms"] + nagle_delay_ms,
    }
    a10 = {
        "median_ms": host_loop_stat["median_ms"] + nodelay_rtt_ms,
        "iqr_ms": host_loop_stat["iqr_ms"],
        "min_ms": host_loop_stat["min_ms"] + nodelay_rtt_ms,
        "max_ms": host_loop_stat["max_ms"] + nodelay_rtt_ms,
    }
    results.append(
        (
            "QEMU TCP-USB 20 OUT transfers (40 ms Nagle/Delayed-ACK vs 0.15 ms `TCP_NODELAY`)",
            b10,
            a10,
            b10["median_ms"] / a10["median_ms"],
            "SIMULATED",
        )
    )

    # 11. SIMULATED: LocalMarketServer JSON response over Sony USB-proxied TLS (2 TLS records / 4 PTP cmds vs 1 TLS record / 2 PTP cmds @ 1.5 ms/cmd)
    # Explicit latency assumption: each unbuffered wfile.write emits 1 TLS record proxied via SONY_MSG_Tcp_ProxyData
    # (SendProxyMessageInfo + SendProxyMessage = 2 PTP USB transactions @ 1.5 ms each = 3.0 ms per TLS record).
    b11 = {
        "median_ms": (b8["median_ms"] / 1500.0) + 6.0,
        "iqr_ms": b8["iqr_ms"] / 1500.0,
        "min_ms": (b8["min_ms"] / 1500.0) + 6.0,
        "max_ms": (b8["max_ms"] / 1500.0) + 6.0,
    }
    a11 = {
        "median_ms": (a8["median_ms"] / 1500.0) + 3.0,
        "iqr_ms": a8["iqr_ms"] / 1500.0,
        "min_ms": (a8["min_ms"] / 1500.0) + 3.0,
        "max_ms": (a8["max_ms"] / 1500.0) + 3.0,
    }
    results.append(
        (
            "`LocalMarketServer` JSON reply over USB-proxied TLS (2 vs 1 TLS record @ 3.0 ms/rec)",
            b11,
            a11,
            b11["median_ms"] / a11["median_ms"],
            "SIMULATED",
        )
    )

    # 12. SIMULATED (honest ~1.0x): 512 KiB SPK download over USB-proxied TLS (33 vs 33 TLS records @ 3.0 ms/rec)
    # 512 KiB = 32 x 16 KiB records + header: stock sends 1 header record + 32 body records (33 records = 99.0 ms);
    # coalesced sends 1 full 16 KiB (hdr+head) record + 32 tail records (last partial, 33 records = 99.0 ms, honest ~1.00x wire-bound).
    b12 = {
        "median_ms": (b9["median_ms"] / 400.0) + 99.0,
        "iqr_ms": b9["iqr_ms"] / 400.0,
        "min_ms": (b9["min_ms"] / 400.0) + 99.0,
        "max_ms": (b9["max_ms"] / 400.0) + 99.0,
    }
    a12 = {
        "median_ms": (a9["median_ms"] / 400.0) + 99.0,
        "iqr_ms": a9["iqr_ms"] / 400.0,
        "min_ms": (a9["min_ms"] / 400.0) + 99.0,
        "max_ms": (a9["max_ms"] / 400.0) + 99.0,
    }
    results.append(
        (
            "512 KiB `.spk` over USB-proxied TLS wire (33 x 16 KiB records @ 3.0 ms, honest ~1.0x)",
            b12,
            a12,
            b12["median_ms"] / a12["median_ms"],
            "SIMULATED",
        )
    )

    return results


def _print_benchmark_markdown(results):
    print(
        "\n| Workload (21 interleaved rounds) | Before (median, IQR, min-max) | After (median, IQR, min-max) | Speedup | Basis |"
    )
    print("| --- | --- | --- | --- | --- |")
    for name, b, a, sp, basis in results:
        b_str = "`%.3f ms` (IQR `%.3f`, `%.3f-%.3f`)" % (
            b["median_ms"],
            b["iqr_ms"],
            b["min_ms"],
            b["max_ms"],
        )
        a_str = "`%.3f ms` (IQR `%.3f`, `%.3f-%.3f`)" % (
            a["median_ms"],
            a["iqr_ms"],
            a["min_ms"],
            a["max_ms"],
        )
        print("| %s | %s | %s | **%.2fx** | `%s` |" % (name, b_str, a_str, sp, basis))


if __name__ == "__main__":
    if "--benchmark" in sys.argv:
        sys.argv.remove("--benchmark")
        _print_benchmark_markdown(run_benchmarks(rounds=21))
    unittest.main()
