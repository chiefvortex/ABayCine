"""
Pure-stdlib unittest and 21-round interleaved benchmark suite for:
1. In-process C SHA-1 block compression + <32 B stdlib short-circuit + pure-Python
   Struct fallback for Sony Senser sha1 / sha1_faulty (vendor/pmca/usb/crypto.py).
2. C-level bytes.hex(':') MAC formatting in SonyExtCmdCamera.getMacAddress
   (vendor/pmca/usb/sony.py).

SAFETY: Hard-blocks all real USB / libusb modules in sys.modules BEFORE importing
any project module, guaranteeing zero physical USB device access.
"""

import sys
import types

sys.dont_write_bytecode = True


def _block_real_usb(*_args, **_kwargs):
    raise RuntimeError("REAL USB BLOCKED")


def install_usb_block_stubs():
    """Hard-block usb.* and libusb_package in sys.modules before project imports."""
    usb_module_names = [
        "usb",
        "usb.core",
        "usb.util",
        "usb.backend",
        "usb.backend.libusb1",
        "usb.backend.libusb0",
        "usb.backend.openusb",
        "libusb_package",
    ]
    extra_names = []
    need_crypto_stub = False
    try:
        from Cryptodome.Hash import SHA256 as _sha_a  # noqa: F401
    except Exception:
        try:
            from Crypto.Hash import SHA256 as _sha_b  # noqa: F401
        except Exception:
            need_crypto_stub = True
            extra_names.extend(["Cryptodome", "Cryptodome.Hash", "Cryptodome.Hash.SHA256"])

    all_names = usb_module_names + extra_names
    mods = {}
    for name in all_names:
        mods[name] = types.ModuleType(name)

    for name in all_names:
        if "." in name:
            parent_name, child_name = name.rsplit(".", 1)
            parent_mod = mods.get(parent_name) or sys.modules.get(parent_name)
            if parent_mod is not None:
                setattr(parent_mod, child_name, mods[name])

    usb_error_cls = type("USBError", (IOError,), {})
    mods["usb.core"].find = _block_real_usb
    mods["usb.core"].USBError = usb_error_cls
    mods["usb.util"].dispose_resources = _block_real_usb
    mods["usb.util"].claim_interface = _block_real_usb
    mods["usb.util"].release_interface = _block_real_usb
    mods["usb.util"].CTRL_OUT = 0x00
    mods["usb.util"].CTRL_IN = 0x80
    mods["usb.util"].CTRL_TYPE_CLASS = 0x20
    mods["usb.util"].CTRL_TYPE_VENDOR = 0x40
    mods["usb.util"].CTRL_RECIPIENT_INTERFACE = 0x01
    mods["usb.util"].CTRL_RECIPIENT_OTHER = 0x03
    mods["usb.backend.libusb1"].get_backend = _block_real_usb
    mods["usb.backend.libusb0"].get_backend = _block_real_usb
    mods["usb.backend.openusb"].get_backend = _block_real_usb
    mods["libusb_package"].find = _block_real_usb
    mods["libusb_package"].find_library = _block_real_usb
    mods["libusb_package"].get_libusb1_backend = _block_real_usb

    if need_crypto_stub:
        import hashlib

        mods["Cryptodome.Hash.SHA256"].new = lambda data=b"": hashlib.sha256(data)

    sys.modules.update(mods)


install_usb_block_stubs()

import ctypes  # noqa: E402
import hashlib  # noqa: E402
import os  # noqa: E402
import struct  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = REPO_ROOT / "vendor"
os.environ["PMCA_ROOT"] = str(VENDOR_DIR)
for _path_entry in (str(REPO_ROOT), str(VENDOR_DIR)):
    if _path_entry not in sys.path:
        sys.path.insert(0, _path_entry)

from pmca.usb import constants, crypto  # noqa: E402
from pmca.usb.sony import (  # noqa: E402
    SonyExtCmdCamera,
    SonySenserAuthDevice,
)
from pmca.util import dump8, parse8  # noqa: E402


# ---------------------------------------------------------------------------
# Reference baseline implementations (exact pre-optimization behavior)
# ---------------------------------------------------------------------------


def _ref_left_rotate(n, b):
    return ((n << b) | (n >> (32 - b))) & 0xFFFFFFFF


def _ref_sha1(message, length=-1):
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
    for blk_off in range(0, len(message), 64):
        w = [0] * 80
        for j in range(16):
            w[j] = struct.unpack(b">I", message[blk_off + j * 4 : blk_off + j * 4 + 4])[0]
        for j in range(16, 80):
            w[j] = _ref_left_rotate(w[j - 3] ^ w[j - 8] ^ w[j - 14] ^ w[j - 16], 1)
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
            a, b, c, d, e = (
                (_ref_left_rotate(a, 5) + f + e + k + w[r]) & 0xFFFFFFFF,
                a,
                _ref_left_rotate(b, 30),
                c,
                d,
            )
        h0 = (h0 + a) & 0xFFFFFFFF
        h1 = (h1 + b) & 0xFFFFFFFF
        h2 = (h2 + c) & 0xFFFFFFFF
        h3 = (h3 + d) & 0xFFFFFFFF
        h4 = (h4 + e) & 0xFFFFFFFF
    return struct.pack(b">5I", h0, h1, h2, h3, h4)


def _ref_sha1_faulty(message):
    raw = bytes(message)
    return _ref_sha1(raw, len(raw) & 0x1F)


def _ref_format_mac(addr):
    raw = bytes(addr)
    return ":".join("%02X" % parse8(raw[i : i + 1]) for i in range(len(raw)))


# ---------------------------------------------------------------------------
# Fake drivers for SonySenserAuthDevice and SonyExtCmdCamera
# ---------------------------------------------------------------------------


class _FakeSenserAuthDriver:
    """Deterministic fake USB driver for 3-round SonySenserAuthDevice.authenticate()."""

    def __init__(self, pid=0x0336, auth_ret=2, challenges=None, final_ret=6, final_status=1):
        self.pid = pid
        self.auth_ret = auth_ret
        self.final_ret = final_ret
        self.final_status = final_status
        if challenges is None:
            challenges = [
                bytes(((round_idx * 73 + i * 37 + 11) & 0xFF) for i in range(0x200))
                for round_idx in range(3)
            ]
        self.challenges = list(challenges)
        self._round = 0
        self._pending_reply = b""
        self.submitted_hashes = []

    def reset(self):
        pass

    def getId(self):
        return (0x054C, self.pid)

    def vendorRequestOut(self, *_args):
        pass

    def write(self, raw):
        pkt = SonySenserAuthDevice.AuthPacket.unpack(raw)
        cmd = (~pkt.cmd & 0xFFFF) - pkt.salt
        if cmd == 1:
            ch = self.challenges[self._round]
            reply_cmd = ~(self.auth_ret + 5) & 0xFFFF
            self._pending_reply = SonySenserAuthDevice.AuthPacket.pack(
                cmd=reply_cmd, salt=5, data=ch
            )
        elif cmd == 3:
            self.submitted_hashes.append((pkt.data[0], pkt.data[1:21], pkt.data[1:33]))
            self._round += 1
            reply_cmd = ~(4 + 3) & 0xFFFF
            self._pending_reply = SonySenserAuthDevice.AuthPacket.pack(
                cmd=reply_cmd, salt=3, data=b"\x00" * 0x200
            )
        elif cmd == 5:
            reply_cmd = ~(self.final_ret + 1) & 0xFFFF
            body = dump8(self.final_status) + (b"\x00" * (0x200 - 1))
            self._pending_reply = SonySenserAuthDevice.AuthPacket.pack(
                cmd=reply_cmd, salt=1, data=body
            )
        else:
            raise AssertionError("Unexpected auth command %d" % cmd)

    def read(self, size):
        assert size == SonySenserAuthDevice.AuthPacket.size
        return self._pending_reply


class _RawMacExtCamera(SonyExtCmdCamera):
    """Subclasses _sendCommand to return exact raw buffer types for getMacAddress tests."""

    def __init__(self, payload):
        super(_RawMacExtCamera, self).__init__(None)
        self._payload = payload

    def _sendCommand(self, cmd, data=b"", writeBufferSize=0x2000, readBufferSize=0x2000):
        assert cmd == self.SONY_CMD_ExtBackupCommunicator_GetDeviceNetInfo
        return self._payload


class _FakeExtCmdDevice:
    """Fake SonyExtCmdDevice wrapping a full ExtCmdHeader frame for getMacAddress."""

    def __init__(self, body_bytes):
        self.body_bytes = body_bytes
        self.calls = 0

    def sendSonyExtCommand(self, cmd_group, frame, read_buffer_size):
        self.calls += 1
        assert cmd_group == SonyExtCmdCamera.SONY_CMD_ExtBackupCommunicator_GetDeviceNetInfo[0]
        hdr = SonyExtCmdCamera.ExtCmdHeader.pack(
            dataSize=len(self.body_bytes),
            cmd=SonyExtCmdCamera.SONY_CMD_ExtBackupCommunicator_GetDeviceNetInfo[1],
            direction=1,
        )
        return (hdr + self.body_bytes).ljust(read_buffer_size, b"\x00")


# ---------------------------------------------------------------------------
# Unit Tests
# ---------------------------------------------------------------------------


class TestUsbHardwareHardBlocked(unittest.TestCase):
    def test_all_usb_and_libusb_entrypoints_blocked(self):
        import libusb_package
        import usb.backend.libusb0
        import usb.backend.libusb1
        import usb.backend.openusb
        import usb.core
        import usb.util

        for fn in (
            lambda: usb.core.find(find_all=True),
            usb.backend.libusb1.get_backend,
            usb.backend.libusb0.get_backend,
            usb.backend.openusb.get_backend,
            lambda: libusb_package.find(find_all=True),
            libusb_package.find_library,
            usb.util.dispose_resources,
        ):
            with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
                fn()


class TestSha1FaultyDifferentialAndFallbacks(unittest.TestCase):
    def test_c_compressor_selftest_active(self):
        self.assertEqual(crypto._SELFTEST_DIGEST, _ref_sha1_faulty(b"A" * 64))
        self.assertNotEqual(crypto._SELFTEST_DIGEST, hashlib.sha1(b"A" * 64).digest())
        if sys.platform in ("darwin", "linux"):
            self.assertTrue(crypto._USING_C_SHA1)

    def test_exhaustive_lengths_0_to_4096_c_and_forced_py_fallback(self):
        # Include NUL bytes (0x00), 0x80 padding-marker bytes, and 0xFF high bytes.
        pattern = bytearray(4096)
        for i in range(4096):
            if i % 29 == 0:
                pattern[i] = 0x00
            elif i % 31 == 0:
                pattern[i] = 0x80
            elif i % 37 == 0:
                pattern[i] = 0xFF
            else:
                pattern[i] = (i * 131 + 17) & 0xFF
        corpus = bytes(pattern)

        for n in range(0, 4097):
            msg = corpus[:n]
            expected = _ref_sha1_faulty(msg)
            self.assertEqual(crypto.sha1_faulty(msg), expected, "C/fast mismatch at len=%d" % n)
            if n < 32:
                self.assertEqual(expected, hashlib.sha1(msg).digest())
            else:
                padded = (
                    msg
                    + b"\x80"
                    + (b"\x00" * ((56 - (n + 1) % 64) % 64))
                    + struct.pack(">Q", (n & 0x1F) * 8)
                )
                self.assertEqual(
                    crypto._compress_py(padded),
                    expected,
                    "Pure-Python fallback mismatch at len=%d" % n,
                )

    def test_explicit_length_values_and_buffer_types(self):
        sample_lengths = [0, 1, 4, 31, 32, 55, 56, 63, 64, 65, 119, 120, 127, 128, 512, 1024]
        explicit_lengths = [
            -1,
            0,
            1,
            7,
            31,
            32,
            55,
            56,
            63,
            64,
            255,
            1024,
            0x12345678,
            (1 << 61) - 1,
        ]
        base = bytes(((i * 79 + 3) & 0xFF) for i in range(1100))

        for msg_len in sample_lengths:
            msg = base[:msg_len]
            for explicit_len in explicit_lengths:
                expected = _ref_sha1(msg, explicit_len)
                self.assertEqual(
                    crypto.sha1(msg, explicit_len),
                    expected,
                    "sha1 mismatch for msg_len=%d explicit_len=%d" % (msg_len, explicit_len),
                )
                with mock.patch.object(crypto, "_compress_blocks", crypto._compress_py):
                    self.assertEqual(
                        crypto.sha1(msg, explicit_len),
                        expected,
                        "py fallback sha1 mismatch for msg_len=%d explicit_len=%d"
                        % (msg_len, explicit_len),
                    )

        # Overflow parity with struct.pack('>Q', length * 8) when length * 8 >= 2**64.
        with self.assertRaises(struct.error):
            crypto.sha1(b"abc", 1 << 61)

        # bytearray and sliced memoryview parity without mutating caller bytearray.
        for size in (0, 4, 31, 32, 64, 1024):
            raw = base[5 : 5 + size]
            ba = bytearray(raw)
            ba_snapshot = bytes(ba)
            mv = memoryview(base)[5 : 5 + size]
            expected_faulty = _ref_sha1_faulty(raw)
            self.assertEqual(crypto.sha1_faulty(ba), expected_faulty)
            self.assertEqual(bytes(ba), ba_snapshot)
            self.assertEqual(crypto.sha1_faulty(mv), expected_faulty)

        # sha1() called directly with bytearray should also produce exact digest.
        self.assertEqual(crypto.sha1(bytearray(b"A" * 64), 0), _ref_sha1(b"A" * 64, 0))

    def test_short_circuit_under_32_bytes_uses_hashlib(self):
        with mock.patch.object(
            crypto,
            "_compress_blocks",
            side_effect=AssertionError("block compressor should not run for <32 B"),
        ):
            for n in range(32):
                payload = bytes(range(n))
                self.assertEqual(crypto.sha1_faulty(payload), hashlib.sha1(payload).digest())

    def test_forced_fallback_on_missing_or_corrupt_c_library(self):
        # 1. Loader raising OSError falls back cleanly to _compress_py.
        comp, using_c = crypto._select_compressor(
            candidates=[("nonexistent_sha1_lib.dylib", "SHA1_Init", "SHA1_Update", ctypes.c_size_t)],
            loader=mock.Mock(side_effect=OSError("missing library")),
        )
        self.assertFalse(using_c)
        self.assertIs(comp, crypto._compress_py)

        # 2. Missing symbols fall back cleanly to _compress_py.
        comp2, using_c2 = crypto._select_compressor(
            candidates=[("stub", "Missing_Init", "Missing_Update", ctypes.c_size_t)],
            loader=lambda _name: object(),
        )
        self.assertFalse(using_c2)
        self.assertIs(comp2, crypto._compress_py)

        # 3. Corrupt C library that writes wrong 160-bit state words is caught by self-test.
        class _CorruptFn:
            def __init__(self, fn):
                self._fn = fn
                self.argtypes = None
                self.restype = None

            def __call__(self, *args):
                return self._fn(*args)

        class _CorruptLib:
            def __init__(self):
                self.SHA1_Init = _CorruptFn(lambda _ctx: 1)

                def _bad_update(ctx, _data, _n):
                    ctx.raw = struct.pack("<5I", 1, 2, 3, 4, 5) + ctx.raw[20:]
                    return 1

                self.SHA1_Update = _CorruptFn(_bad_update)

        comp3, using_c3 = crypto._select_compressor(
            candidates=[("corrupt", "SHA1_Init", "SHA1_Update", ctypes.c_size_t)],
            loader=lambda _name: _CorruptLib(),
        )
        self.assertFalse(using_c3)
        self.assertIs(comp3, crypto._compress_py)

        # 4. Corrupt candidate followed by healthy candidate recovers healthy C compressor.
        if crypto._USING_C_SHA1:
            healthy_cands = crypto._default_c_candidates()
            real_cdll = ctypes.CDLL

            def _mixed_loader(name):
                if name == "corrupt_first":
                    return _CorruptLib()
                return real_cdll(name)

            comp4, using_c4 = crypto._select_compressor(
                candidates=[("corrupt_first", "SHA1_Init", "SHA1_Update", ctypes.c_size_t)]
                + healthy_cands,
                loader=_mixed_loader,
            )
            self.assertTrue(using_c4)
            self.assertEqual(comp4(crypto._SELFTEST_PADDED), crypto._SELFTEST_DIGEST)

        # 5. Runtime C failure return code (0) falls back to _compress_py dynamically.
        fail_init_comp = crypto._make_c_compressor(lambda _ctx: 0, lambda *_a: 1)
        self.assertEqual(fail_init_comp(crypto._SELFTEST_PADDED), crypto._SELFTEST_DIGEST)

        fail_upd_comp = crypto._make_c_compressor(lambda _ctx: 1, lambda *_a: 0)
        self.assertEqual(fail_upd_comp(crypto._SELFTEST_PADDED), crypto._SELFTEST_DIGEST)

    def test_concurrent_thread_safety(self):
        vectors = []
        for length in (0, 4, 31, 32, 63, 64, 128, 512, 1024, 2048):
            msg = bytes(((i * 97 + length) & 0xFF) for i in range(length))
            vectors.append((msg, _ref_sha1_faulty(msg)))

        errors = []

        def _worker(tid):
            try:
                for step in range(40):
                    msg, expected = vectors[(tid + step) % len(vectors)]
                    got = crypto.sha1_faulty(msg)
                    if got != expected:
                        errors.append((tid, len(msg), got, expected))
                        return
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(t,)) for t in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(errors, [])


class TestSonySenserAuthParity(unittest.TestCase):
    def test_authenticate_0x0336_1024b_sha1_faulty_parity(self):
        drv = _FakeSenserAuthDriver(pid=0x0336, auth_ret=2)
        dev = SonySenserAuthDevice(drv)
        dev.authenticate()

        self.assertEqual(len(drv.submitted_hashes), 3)
        for i in range(3):
            prefix_flag, sha1_digest, _raw32 = drv.submitted_hashes[i]
            self.assertEqual(prefix_flag, 1)
            expected_input = drv.challenges[i] + constants.senserKeysSha1[i]
            self.assertEqual(len(expected_input), 1024)
            self.assertEqual(sha1_digest, _ref_sha1_faulty(expected_input))

    def test_authenticate_0x0336_forced_py_fallback_parity(self):
        drv = _FakeSenserAuthDriver(pid=0x0336, auth_ret=2)
        dev = SonySenserAuthDevice(drv)
        with mock.patch.object(crypto, "_compress_blocks", crypto._compress_py):
            dev.authenticate()

        self.assertEqual(len(drv.submitted_hashes), 3)
        for i in range(3):
            expected_input = drv.challenges[i] + constants.senserKeysSha1[i]
            self.assertEqual(drv.submitted_hashes[i][1], _ref_sha1_faulty(expected_input))

    def test_authenticate_0x02a9_4b_sha1_short_circuit_parity(self):
        drv = _FakeSenserAuthDriver(pid=0x02A9, auth_ret=2)
        dev = SonySenserAuthDevice(drv)
        dev.authenticate()

        self.assertEqual(len(drv.submitted_hashes), 3)
        for i in range(3):
            prefix_flag, sha1_digest, _raw32 = drv.submitted_hashes[i]
            self.assertEqual(prefix_flag, 1)
            short_challenge = drv.challenges[i][:4]
            self.assertEqual(len(short_challenge), 4)
            self.assertEqual(sha1_digest, _ref_sha1_faulty(short_challenge))
            self.assertEqual(sha1_digest, hashlib.sha1(short_challenge).digest())

    def test_authenticate_sha256_and_error_paths(self):
        drv_256 = _FakeSenserAuthDriver(pid=0x0336, auth_ret=8)
        SonySenserAuthDevice(drv_256).authenticate()
        for i in range(3):
            expected_256 = hashlib.sha256(
                drv_256.challenges[i] + constants.senserKeysSha256[i]
            ).digest()
            self.assertEqual(drv_256.submitted_hashes[i][2], expected_256)

        bad_ret_drv = _FakeSenserAuthDriver(pid=0x0336, auth_ret=99)
        with self.assertRaisesRegex(Exception, "Invalid response: 99"):
            SonySenserAuthDevice(bad_ret_drv).authenticate()

        bad_status_drv = _FakeSenserAuthDriver(pid=0x0336, auth_ret=2, final_status=0)
        with self.assertRaisesRegex(Exception, "Senser error 0"):
            SonySenserAuthDevice(bad_status_drv).authenticate()


class TestGetMacAddressEdgeCases(unittest.TestCase):
    def test_get_mac_address_buffer_types_and_truncations(self):
        cases = [
            b"\x00\x00\x00\x1a\x80\xfe\x09\xbc\x99\x99",
            bytearray(b"\xff\xff\xaa\xbb\xcc\xdd\xee\xff\x11"),
            memoryview(b"\x12\x34\x01\x23\x45\x67\x89\xab\xcd\xef"),
            memoryview(bytearray(b"\x99\x88\x10\x20\x30\x40\x50\x60\x70"))[1:],
            b"",
            bytearray(),
            memoryview(b""),
            b"\x00\x00",
            b"\x00\x00\x0a",
            bytearray(b"\x00\x00\x0a\xbc\xde"),
            memoryview(b"\x00\x00\xde\xad\xbe\xef"),
        ]
        for payload in cases:
            cam = _RawMacExtCamera(payload)
            got = cam.getMacAddress()
            expected = _ref_format_mac(payload[2:8])
            self.assertEqual(got, expected)

        self.assertEqual(
            _RawMacExtCamera(b"\x00\x00\x00\x1a\x80\xfe\x09\xbc").getMacAddress(),
            "00:1A:80:FE:09:BC",
        )
        self.assertEqual(_RawMacExtCamera(b"").getMacAddress(), "")

    def test_get_mac_address_full_ext_cmd_frame_roundtrip(self):
        ext_dev = _FakeExtCmdDevice(b"\x01\x00\xd8\x3b\xbf\x12\x34\x56\x00\x00")
        cam = SonyExtCmdCamera(ext_dev)
        self.assertEqual(cam.getMacAddress(), "D8:3B:BF:12:34:56")
        self.assertEqual(ext_dev.calls, 1)

        empty_ext_dev = _FakeExtCmdDevice(b"")
        self.assertEqual(SonyExtCmdCamera(empty_ext_dev).getMacAddress(), "")


# ---------------------------------------------------------------------------
# Interleaved MEASURED & SIMULATED Benchmark Suite
# ---------------------------------------------------------------------------


def _percentile_sorted(sorted_vals, pct):
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * pct
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _summarize_ms(samples_ms):
    ordered = sorted(samples_ms)
    med = _percentile_sorted(ordered, 0.50)
    q1 = _percentile_sorted(ordered, 0.25)
    q3 = _percentile_sorted(ordered, 0.75)
    return {
        "median": med,
        "iqr": q3 - q1,
        "min": ordered[0],
        "max": ordered[-1],
    }


def _interleaved_ab(rounds, fn_before, fn_after):
    fn_before()
    fn_after()
    before_ms = []
    after_ms = []
    for r in range(rounds):
        if r % 2 == 0:
            t0 = time.perf_counter()
            b_extra = fn_before()
            t1 = time.perf_counter()
            t2 = time.perf_counter()
            a_extra = fn_after()
            t3 = time.perf_counter()
            before_ms.append(((t1 - t0) * 1000.0) + (b_extra or 0.0))
            after_ms.append(((t3 - t2) * 1000.0) + (a_extra or 0.0))
        else:
            t0 = time.perf_counter()
            a_extra = fn_after()
            t1 = time.perf_counter()
            t2 = time.perf_counter()
            b_extra = fn_before()
            t3 = time.perf_counter()
            after_ms.append(((t1 - t0) * 1000.0) + (a_extra or 0.0))
            before_ms.append(((t3 - t2) * 1000.0) + (b_extra or 0.0))
    return _summarize_ms(before_ms), _summarize_ms(after_ms)


def run_benchmarks(rounds=21):
    results = []

    # 1. MEASURED: SonySenserAuthDevice 0x0336 3-round 1,024 B auth hashes (x60 = 180 hashes)
    challenges = [
        bytes(((r * 53 + i * 19 + 7) & 0xFF) for i in range(0x200)) for r in range(3)
    ]
    auth_inputs_1024 = [challenges[i] + constants.senserKeysSha1[i] for i in range(3)]

    def _b1_before():
        for _ in range(60):
            for inp in auth_inputs_1024:
                _ref_sha1_faulty(inp)

    def _b1_after():
        for _ in range(60):
            for inp in auth_inputs_1024:
                crypto.sha1_faulty(inp)

    s_b, s_a = _interleaved_ab(rounds, _b1_before, _b1_after)
    results.append(
        (
            "Senser `0x0336` 3x 1,024 B `sha1_faulty` auth (x60)",
            s_b,
            s_a,
            "MEASURED",
        )
    )

    # 2. MEASURED: 4,096 B sha1_faulty payload burst (x60)
    payload_4k = bytes(((i * 113 + 29) & 0xFF) for i in range(4096))

    def _b2_before():
        for _ in range(60):
            _ref_sha1_faulty(payload_4k)

    def _b2_after():
        for _ in range(60):
            crypto.sha1_faulty(payload_4k)

    s_b, s_a = _interleaved_ab(rounds, _b2_before, _b2_after)
    results.append(
        (
            "`crypto.sha1_faulty` 4,096 B payload burst (x60)",
            s_b,
            s_a,
            "MEASURED",
        )
    )

    # 3. MEASURED (bad-condition stress: C library unavailable -> forced pure-Python Struct fallback)
    padded_1024 = [
        inp + b"\x80" + (b"\x00" * 55) + struct.pack(">Q", (len(inp) & 0x1F) * 8)
        for inp in auth_inputs_1024
    ]

    def _b3_before():
        for _ in range(40):
            for inp in auth_inputs_1024:
                _ref_sha1_faulty(inp)

    def _b3_after():
        for _ in range(40):
            for pad in padded_1024:
                crypto._compress_py(pad)

    s_b, s_a = _interleaved_ab(rounds, _b3_before, _b3_after)
    results.append(
        (
            "Forced pure-Python fallback 3x 1,024 B (x40, no-C stress)",
            s_b,
            s_a,
            "MEASURED",
        )
    )

    # 4. MEASURED: Legacy 0x02a9 3x 4 B (<32 B hashlib.sha1 short-circuit) (x200)
    short_inputs = [ch[:4] for ch in challenges]

    def _b4_before():
        for _ in range(200):
            for inp in short_inputs:
                _ref_sha1_faulty(inp)

    def _b4_after():
        for _ in range(200):
            for inp in short_inputs:
                crypto.sha1_faulty(inp)

    s_b, s_a = _interleaved_ab(rounds, _b4_before, _b4_after)
    results.append(
        (
            "Senser `0x02a9` 3x 4 B `<32 B` short-circuit (x200)",
            s_b,
            s_a,
            "MEASURED",
        )
    )

    # 5. MEASURED: SonyExtCmdCamera.getMacAddress 6-byte MAC formatting (x5000)
    raw_net_info = b"\x00\x00\x00\x1a\x80\xfe\x09\xbc\x00\x00"
    mac_cam = _RawMacExtCamera(raw_net_info)

    def _b5_before():
        for _ in range(5000):
            _ref_format_mac(raw_net_info[2:8])

    def _b5_after():
        for _ in range(5000):
            mac_cam.getMacAddress()

    s_b, s_a = _interleaved_ab(rounds, _b5_before, _b5_after)
    results.append(
        (
            "`SonyExtCmdCamera.getMacAddress` 6 B format (x5000)",
            s_b,
            s_a,
            "MEASURED",
        )
    )

    # 6. MEASURED (honest ~1.0x): SonySenserAuthDevice SHA-256 ret=8 path (x80 handshakes)
    def _b6_before():
        drv = _FakeSenserAuthDriver(pid=0x0336, auth_ret=8)
        dev = SonySenserAuthDevice(drv)
        for _ in range(80):
            drv._round = 0
            drv.submitted_hashes.clear()
            dev.authenticate()

    def _b6_after():
        drv = _FakeSenserAuthDriver(pid=0x0336, auth_ret=8)
        dev = SonySenserAuthDevice(drv)
        for _ in range(80):
            drv._round = 0
            drv.submitted_hashes.clear()
            dev.authenticate()

    s_b, s_a = _interleaved_ab(rounds, _b6_before, _b6_after)
    results.append(
        (
            "Senser `0x0336` SHA-256 (`ret=8`) auth path (x80, honest ~1.0x)",
            s_b,
            s_a,
            "MEASURED",
        )
    )

    # 7. SIMULATED: Single 0x0336 Senser auth handshake + 7x 0.25 ms USB 2.0 HS bulk RTT (1.75 ms wire)
    def _b7_before():
        for inp in auth_inputs_1024:
            _ref_sha1_faulty(inp)
        return 7 * 0.25

    def _b7_after():
        for inp in auth_inputs_1024:
            crypto.sha1_faulty(inp)
        return 7 * 0.25

    s_b, s_a = _interleaved_ab(rounds, _b7_before, _b7_after)
    results.append(
        (
            "Single `0x0336` Senser auth + 7x 0.25 ms USB HS bulk RTT",
            s_b,
            s_a,
            "SIMULATED",
        )
    )

    # 8. SIMULATED (bad-condition stress): 10 reconnect retries x 0x0336 auth over noisy 1.0 ms USB RTT (70 ms wire)
    def _b8_before():
        for _ in range(10):
            for inp in auth_inputs_1024:
                _ref_sha1_faulty(inp)
        return 10 * 7 * 1.0

    def _b8_after():
        for _ in range(10):
            for inp in auth_inputs_1024:
                crypto.sha1_faulty(inp)
        return 10 * 7 * 1.0

    s_b, s_a = _interleaved_ab(rounds, _b8_before, _b8_after)
    results.append(
        (
            "10x reconnect `0x0336` auth retries + 70x 1.0 ms noisy USB RTT",
            s_b,
            s_a,
            "SIMULATED",
        )
    )

    # 9. SIMULATED (honest ~1.0x): Single getMacAddress call over 2.0 ms USB ExtCmd write+read RTT
    def _b9_before():
        _ref_format_mac(raw_net_info[2:8])
        return 2.0

    def _b9_after():
        mac_cam.getMacAddress()
        return 2.0

    s_b, s_a = _interleaved_ab(rounds, _b9_before, _b9_after)
    results.append(
        (
            "Single `getMacAddress` over 2.0 ms USB ExtCmd RTT (honest ~1.0x)",
            s_b,
            s_a,
            "SIMULATED",
        )
    )

    return results


def format_benchmark_table(results, rounds=21):
    lines = [
        "| Workload (%d interleaved rounds) | Before (median, IQR, min-max) | After (median, IQR, min-max) | Speedup | Basis |"
        % rounds,
        "| --- | --- | --- | --- | --- |",
    ]
    for name, b, a, basis in results:
        speedup = (b["median"] / a["median"]) if a["median"] > 0 else 0.0
        b_cell = "`%.3f ms` (IQR `%.3f`, `%.3f-%.3f`)" % (
            b["median"],
            b["iqr"],
            b["min"],
            b["max"],
        )
        a_cell = "`%.3f ms` (IQR `%.3f`, `%.3f-%.3f`)" % (
            a["median"],
            a["iqr"],
            a["min"],
            a["max"],
        )
        lines.append("| %s | %s | %s | **%.2fx** | `%s` |" % (name, b_cell, a_cell, speedup, basis))
    return "\n".join(lines)


class TestInterleavedBenchmarksSmoke(unittest.TestCase):
    def test_interleaved_benchmarks_invariants(self):
        results = run_benchmarks(rounds=5)
        self.assertEqual(len(results), 9)
        bases = {r[3] for r in results}
        self.assertEqual(bases, {"MEASURED", "SIMULATED"})
        for name, b, a, _basis in results:
            self.assertGreater(b["median"], 0.0, name)
            self.assertGreater(a["median"], 0.0, name)
            self.assertGreaterEqual(b["iqr"], 0.0, name)
            self.assertGreaterEqual(a["iqr"], 0.0, name)
            self.assertLessEqual(b["min"], b["median"], name)
            self.assertLessEqual(b["median"], b["max"], name)
            self.assertLessEqual(a["min"], a["median"], name)
            self.assertLessEqual(a["median"], a["max"], name)


if __name__ == "__main__":
    if "--benchmark" in sys.argv:
        bench_results = run_benchmarks(rounds=21)
        print(format_benchmark_table(bench_results, rounds=21))
    else:
        unittest.main()
