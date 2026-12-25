"""Pure-stdlib unit tests for PMCA UiRoot virtual-event queue wakeup, BackupFile
in-memory buffer & metadata/property caches, marketclient/marketCommand UTF-8
caching & parallel prefetch, GithubApi UTF-8 JSON cache, SonyMtpAppInstallDevice
empty-poll skip, and spk.encryptData zero-copy preallocated encryption.

SAFETY: Hard-blocks usb, usb.core, usb.util, usb.backend, usb.backend.libusb1,
and libusb_package in sys.modules BEFORE adding vendor/ to sys.path or importing
any project module so real USB or camera hardware can never be accessed.
"""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import queue
import struct
import sys
import threading
import time
import types
import unittest
from unittest import mock
from urllib.parse import urlparse


def _blocked_usb(*_args, **_kwargs):
    raise RuntimeError("REAL USB BLOCKED")


def _install_usb_hardware_block():
    usb_mod = types.ModuleType("usb")
    usb_core = types.ModuleType("usb.core")
    usb_util = types.ModuleType("usb.util")
    usb_backend = types.ModuleType("usb.backend")
    usb_libusb1 = types.ModuleType("usb.backend.libusb1")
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
    usb_util.dispose_resources = _blocked_usb
    usb_util.endpoint_direction = _blocked_usb
    usb_util.endpoint_type = _blocked_usb

    usb_libusb1.get_backend = _blocked_usb
    libusb_pkg.find = _blocked_usb
    libusb_pkg.get_libusb1_backend = _blocked_usb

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


# Hard-block USB BEFORE modifying sys.path or importing any project code.
_install_usb_hardware_block()


class _FastDeterministicAesEcb:
    """Pure-stdlib 16-byte reversible block cipher supporting PyCryptodome's
    optional `output=` buffer protocol for zero-copy in-place tests.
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
            raise TypeError("Only bytes supported by legacy cipher")
        mv = memoryview(plaintext)
        if mv.itemsize != 1 or mv.ndim != 1:
            mv = mv.cast("B")
        n = len(mv)
        if n % 16 != 0:
            mv.release()
            raise ValueError("Data must be padded to 16 byte boundary in ECB mode")
        if output is None:
            dst = bytearray(n)
            dst_mv = memoryview(dst)
        else:
            dst_mv = memoryview(output)
            if len(dst_mv) != n:
                dst_mv.release()
                mv.release()
                raise ValueError("Output buffer must match input length")
        k0, k1 = self._k0, self._k1
        mix = self._mix
        pack_into = struct.pack_into
        off = 0
        for left, right in struct.iter_unpack("<QQ", mv):
            left ^= mix(right, k0)
            right ^= mix(left, k1)
            pack_into("<QQ", dst_mv, off, left, right)
            off += 16
        mv.release()
        if output is None:
            dst_mv.release()
            return bytes(dst)
        dst_mv.release()
        return None

    def decrypt(self, ciphertext):
        mv = memoryview(ciphertext)
        if mv.itemsize != 1 or mv.ndim != 1:
            mv = mv.cast("B")
        n = len(mv)
        if n % 16 != 0:
            mv.release()
            raise ValueError("Data must be padded to 16 byte boundary in ECB mode")
        out = bytearray(n)
        k0, k1 = self._k0, self._k1
        mix = self._mix
        pack_into = struct.pack_into
        off = 0
        for left, right in struct.iter_unpack("<QQ", mv):
            right ^= mix(left, k1)
            left ^= mix(right, k0)
            pack_into("<QQ", out, off, left, right)
            off += 16
        mv.release()
        return bytes(out)


def _install_optional_stdlib_fallbacks():
    """Install lightweight stdlib fallbacks only when optional 3rd-party C
    packages (PyCryptodome, PyYAML, or _tkinter) are unavailable.
    """
    has_crypto = False
    for pkg in ("Cryptodome", "Crypto"):
        try:
            __import__(f"{pkg}.Cipher.AES")
            __import__(f"{pkg}.PublicKey.RSA")
            __import__(f"{pkg}.Util.number")
            __import__(f"{pkg}.Hash.SHA256")
            __import__(f"{pkg}.Hash.HMAC")
            has_crypto = True
            break
        except ImportError:
            continue

    if not has_crypto:
        import hmac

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
        aes_mod.new = lambda key, mode=1: _FastDeterministicAesEcb(key, allow_output=True)

        class _StdlibRsa:
            def __init__(self, n, e):
                self.n = n
                self.e = e

            def encrypt(self, _plaintext, _k):
                raise NotImplementedError("PyCryptodome style _encrypt")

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

    try:
        import yaml  # noqa: F401
    except ImportError:
        yaml_mod = types.ModuleType("yaml")

        class _StubSafeLoader:
            pass

        def _minimal_yaml_load_all(stream, Loader=None):
            text = stream.read() if hasattr(stream, "read") else str(stream)
            for block in text.split("\n---"):
                doc = {}
                for raw_line in block.splitlines():
                    line = raw_line.strip()
                    if not line or line.startswith("#") or ":" not in line:
                        continue
                    k, v = line.split(":", 1)
                    doc[k.strip()] = v.strip().strip("'\"")
                if doc:
                    yield doc

        yaml_mod.SafeLoader = _StubSafeLoader
        yaml_mod.load_all = _minimal_yaml_load_all
        yaml_mod.safe_load_all = lambda stream: _minimal_yaml_load_all(stream)
        yaml_mod.safe_load = lambda stream: next(_minimal_yaml_load_all(stream), {})
        yaml_mod.load = lambda stream, Loader=None: next(_minimal_yaml_load_all(stream), {})
        sys.modules["yaml"] = yaml_mod

    try:
        import tkinter  # noqa: F401
    except ImportError:
        tk_mod = types.ModuleType("tkinter")
        ttk_mod = types.ModuleType("tkinter.ttk")
        fd_mod = types.ModuleType("tkinter.filedialog")
        sd_mod = types.ModuleType("tkinter.simpledialog")

        class _StubTk:
            def __init__(self):
                self._StubTk__bindings = {}
                self._StubTk__events = queue.Queue()
                self._StubTk__destroyed = False
                self._StubTk__mapped = 1

            def winfo_ismapped(self):
                if self._StubTk__destroyed:
                    raise RuntimeError("application has been destroyed")
                return self._StubTk__mapped

            def bind(self, seq, func):
                self._StubTk__bindings[seq] = func

            def event_generate(self, seq, **_kwargs):
                if self._StubTk__destroyed:
                    raise RuntimeError("application has been destroyed")
                if self._StubTk__mapped:
                    self._StubTk__events.put(("event", seq))

            def after(self, _ms, func):
                if self._StubTk__destroyed:
                    raise RuntimeError("application has been destroyed")
                self._StubTk__events.put(("after", func))
                return "after#1"

            def update(self):
                while True:
                    try:
                        kind, payload = self._StubTk__events.get_nowait()
                    except queue.Empty:
                        break
                    if kind == "event":
                        cb = self._StubTk__bindings.get(payload)
                        if cb is not None:
                            cb(types.SimpleNamespace(type=payload))
                    elif kind == "after":
                        payload()

            def withdraw(self):
                self._StubTk__mapped = 0

            def destroy(self):
                self._StubTk__destroyed = True

        class _StubWidget:
            def __init__(self, master=None, **_kwargs):
                self.master = master

            def grid(self, **_kwargs):
                pass

            def config(self, **_kwargs):
                pass

            def set(self, *_args):
                pass

            def yview(self, *_args):
                pass

        class _StubGrid:
            @staticmethod
            def columnconfigure(*_args, **_kwargs):
                pass

            @staticmethod
            def rowconfigure(*_args, **_kwargs):
                pass

        tk_mod.Tk = _StubTk
        tk_mod.Frame = _StubWidget
        tk_mod.Scrollbar = _StubWidget
        tk_mod.Text = _StubWidget
        tk_mod.Grid = _StubGrid
        tk_mod.N = "n"
        tk_mod.S = "s"
        tk_mod.E = "e"
        tk_mod.W = "w"
        tk_mod.WORD = "word"
        ttk_mod.Frame = _StubWidget
        ttk_mod.Scrollbar = _StubWidget
        fd_mod.askopenfilename = lambda **_kw: ""
        sd_mod.Dialog = _StubWidget

        tk_mod.ttk = ttk_mod
        tk_mod.filedialog = fd_mod
        tk_mod.simpledialog = sd_mod
        sys.modules.update(
            {
                "tkinter": tk_mod,
                "tkinter.ttk": ttk_mod,
                "tkinter.filedialog": fd_mod,
                "tkinter.simpledialog": sd_mod,
            }
        )


_install_optional_stdlib_fallbacks()

REPO_ROOT = Path(__file__).resolve().parents[1]
VENDOR_ROOT = REPO_ROOT / "vendor"
if str(VENDOR_ROOT) not in sys.path:
    sys.path.insert(0, str(VENDOR_ROOT))

from pmca.appstore import github as pmca_github  # noqa: E402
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
from pmca.commands import market as pmca_market_cmd  # noqa: E402
from pmca import marketclient as pmca_marketclient  # noqa: E402
from pmca import spk as pmca_spk  # noqa: E402
from pmca.spk import constants as spk_constants  # noqa: E402
from pmca.spk import util as spk_util  # noqa: E402
from pmca import ui as pmca_ui  # noqa: E402
from pmca.usb.sony import (  # noqa: E402
    InitResponseMessage,
    SonyAppInstallCamera,
    SonyMtpAppInstallDevice,
)
from pmca.util import http as pmca_http  # noqa: E402


def _make_http_response(raw_bytes, headers=None, url="https://example.invalid/api"):
    """Construct a real pmca.util.http.HttpResponse compatible with BOTH base
    (4-field namedtuple) and PR #20 (slotted lazy-decode class).
    """
    hdrs = dict(headers) if headers else {}
    parsed = urlparse(url)
    encoding = hdrs.get("charset", "latin1")
    try:
        # PR #20 signature: HttpResponse(raw_data, headers=..., cookies=..., url=..., encoding=...)
        return pmca_http.HttpResponse(
            raw_data=raw_bytes,
            headers=hdrs,
            cookies={},
            url=parsed,
            encoding=encoding,
        )
    except TypeError:
        # Base b3fcd71 namedtuple signature: (url, data, raw_data, headers)
        return pmca_http.HttpResponse(
            parsed,
            raw_bytes.decode(encoding),
            raw_bytes,
            hdrs,
        )


def _build_backup_image(revision=4):
    """Build a valid Backup.bin image covering inline, empty, resettable,
    oversize (0xff), and variable-size (0x00) properties across 2 subsystems.
    """
    entry_cls = PropertyTableEntryV4 if revision >= 4 else PropertyTableEntryV2
    subsystems = [
        [
            (0x01, "inline", b"\x10\x20\x30\x40", 4, None),
            None,
            (0x04, "inline", b"SONY", 4, b"INIT"),
            (0x20, "oversize", bytes((i * 7) & 0xFF for i in range(280)), 280, bytes(280)),
        ],
        [
            (0x50, "variable", b"ILCE-7C", 16, b"DEFAULT\x00"[:7]),
            (0x80, "variable", b"overseas", 12, None),
        ],
    ]

    sub_entries = []
    prop_specs = []
    for sub in subsystems:
        sub_entries.append((len(sub), len(prop_specs)))
        prop_specs.extend(sub)

    sub_off = BackupHeader.size
    prop_off = sub_off + len(sub_entries) * SubsystemTableEntry.size
    data_off = (prop_off + len(prop_specs) * entry_cls.size + 15) & ~15

    data_blob = bytearray()
    prop_blobs = []
    for spec in prop_specs:
        if spec is None:
            prop_blobs.append(entry_cls.pack(attr=0, ptr=0xFFFFFFFF))
            continue
        attr, kind, payload, max_size, reset_data = spec
        cur_off = data_off + len(data_blob)
        if kind == "inline":
            tag = len(payload)
            data_blob.extend(payload)
        elif kind == "oversize":
            tag = 0xFF
            data_blob.extend(OversizeProperty.pack(size=len(payload)))
            data_blob.extend(payload)
        elif kind == "variable":
            tag = 0x00
            data_blob.extend(VariableSizeProperty.pack(size=len(payload), maxSize=max_size))
            data_blob.extend(payload.ljust(max_size, b"\x00"))
        else:
            raise ValueError(kind)
        if attr & 0x74:
            data_blob.extend(reset_data)
        prop_blobs.append(entry_cls.pack(attr=attr, ptr=(tag << 24) | cur_off))

    sub_bytes = b"".join(
        SubsystemTableEntry.pack(numProperties=n, ptr=p) for n, p in sub_entries
    )
    prop_bytes = b"".join(prop_blobs)
    pad = b"\x00" * (data_off - prop_off - len(prop_bytes))
    hdr = BackupHeader.pack(
        magic=0x11223344,
        cookie=1,
        writeComp=1,
        revision=f"BK{revision}\0".encode("latin1"),
        numSubsystems=len(sub_entries),
        numProperties=len(prop_specs),
        dataOffset=data_off,
        dataSize=len(data_blob),
        checksum=0,
        id1=1,
        version=b"2.03".ljust(0x20, b"\x00"),
        region=b"CE3".ljust(0x20, b"\x00"),
    )
    full = bytearray(hdr + sub_bytes + prop_bytes + pad + data_blob)
    chk = sum(full[:0x20]) + sum(full[0x24:])
    full[0x20:0x24] = struct.pack("<I", chk)
    return bytes(full)


class _HarnessUiRoot(pmca_ui.UiRoot):
    """Deterministic thread-safe Tk root harness exercising UiRoot's exact
    __init__, run, _scheduleQueue, and _processQueue implementation without
    opening OS windows.
    """

    def __init__(self, mapped=1, fail_event=False, fail_after=False):
        self._mapped = mapped
        self._fail_event = fail_event
        self._fail_after = fail_after
        self.bindings = {}
        self.generated_events = []
        self.after_calls = []
        self._pending_lock = threading.Lock()
        self._pending = []
        self._wakeup = threading.Event()
        with mock.patch.object(pmca_ui.Tk, "__init__", lambda _self: None):
            super().__init__()

    def winfo_ismapped(self):
        return self._mapped

    def bind(self, sequence, func):
        self.bindings[sequence] = func

    def event_generate(self, sequence, **kwargs):
        if self._fail_event:
            raise RuntimeError("TclError: widget uninitialized or destroyed")
        with self._pending_lock:
            self.generated_events.append((sequence, kwargs))
            if self._mapped:
                self._pending.append(("event", sequence))
        self._wakeup.set()

    def after(self, ms, func):
        if self._fail_after:
            raise RuntimeError("TclError: application has been destroyed")
        with self._pending_lock:
            self.after_calls.append((ms, func))
            self._pending.append(("after", func))
        self._wakeup.set()
        return f"after#{len(self.after_calls)}"

    def pump_once(self, timeout=0.5):
        if not self._wakeup.wait(timeout=timeout):
            return 0
        self._wakeup.clear()
        count = 0
        while True:
            with self._pending_lock:
                if not self._pending:
                    break
                kind, item = self._pending.pop(0)
            count += 1
            if kind == "event":
                cb = self.bindings[item]
                cb(types.SimpleNamespace(type=item))
            else:
                item()
        return count


class Test00UsbHardwareBlocked(unittest.TestCase):
    def test_all_usb_modules_stubbed_and_blocked(self):
        for mod_name in (
            "usb",
            "usb.core",
            "usb.util",
            "usb.backend",
            "usb.backend.libusb1",
            "libusb_package",
        ):
            self.assertIn(mod_name, sys.modules)
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.core"].find()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.backend.libusb1"].get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["libusb_package"].get_libusb1_backend()


class Test01UiRootEventQueueWakeup(unittest.TestCase):
    def test_no_idle_10hz_polling_and_single_coalesced_wakeup_fifo(self):
        ui = _HarnessUiRoot(mapped=1)
        self.assertIn("<<UiQueue>>", ui.bindings)
        # Zero perpetual 100 ms timers registered during __init__!
        self.assertEqual(ui.after_calls, [])
        self.assertEqual(ui.generated_events, [])

        executed = []
        for idx in range(25):
            ui.run(lambda i=idx: executed.append(i))

        # All 25 queued callbacks before drain coalesce into ONE <<UiQueue>> wakeup!
        self.assertEqual(len(ui.generated_events), 1)
        self.assertEqual(ui.generated_events[0], ("<<UiQueue>>", {"when": "tail"}))
        self.assertEqual(ui.after_calls, [])

        ui.pump_once()
        self.assertEqual(executed, list(range(25)))
        self.assertFalse(ui._queueScheduled)
        # After draining, zero recurring timers are scheduled!
        self.assertEqual(ui.after_calls, [])

    def test_cross_thread_concurrent_producers_and_reentrant_run(self):
        ui = _HarnessUiRoot(mapped=1)
        barrier = threading.Barrier(8)
        results = []

        def producer(tid):
            barrier.wait()
            for step in range(20):
                ui.run(lambda t=tid, s=step: results.append((t, s)))

        threads = [threading.Thread(target=producer, args=(t,)) for t in range(8)]
        for t in threads:
            t.start()

        deadline = time.monotonic() + 3.0
        while len(results) < 160 and time.monotonic() < deadline:
            ui.pump_once(timeout=0.05)

        for t in threads:
            t.join(timeout=1.0)
        ui.pump_once(timeout=0.05)

        self.assertEqual(len(results), 160)
        # Verify per-thread FIFO order is strictly preserved
        for tid in range(8):
            seq = [s for t, s in results if t == tid]
            self.assertEqual(seq, list(range(20)))
        # Coalesced far below 160 wakeups
        self.assertLess(len(ui.generated_events), 160)

        # Re-entrant ui.run() from inside a running callback executes cleanly
        chain = []
        ui.run(lambda: (chain.append("outer"), ui.run(lambda: chain.append("inner"))))
        ui.pump_once()
        self.assertEqual(chain, ["outer", "inner"])

    def test_fallbacks_for_event_error_unmapped_destroyed_and_callback_exception(self):
        # 1. event_generate raises -> falls back to after(10, _processQueue)
        ui_err = _HarnessUiRoot(mapped=1, fail_event=True)
        ran = []
        ui_err.run(lambda: ran.append("via_after_fallback"))
        ui_err.run(lambda: ran.append("second_coalesced"))
        self.assertEqual(len(ui_err.after_calls), 1)
        self.assertEqual(ui_err.after_calls[0][0], 10)
        ui_err.pump_once()
        self.assertEqual(ran, ["via_after_fallback", "second_coalesced"])

        # 2. Unmapped/withdrawn root (winfo_ismapped() == 0) uses one-shot after(10, ...)
        ui_unmapped = _HarnessUiRoot(mapped=0)
        unmapped_out = []
        ui_unmapped.run(lambda: unmapped_out.append("pre_map_ok"))
        self.assertEqual(len(ui_unmapped.after_calls), 1)
        self.assertEqual(ui_unmapped.after_calls[0][0], 10)
        ui_unmapped.pump_once()
        self.assertEqual(unmapped_out, ["pre_map_ok"])

        # 3. Destroyed widget (both event_generate and after raise) does not crash or wedge
        ui_dead = _HarnessUiRoot(mapped=1, fail_event=True, fail_after=True)
        ui_dead.run(lambda: None)
        self.assertFalse(ui_dead._queueScheduled)

        # 4. Callback raising exception propagates AND reschedules remaining items!
        ui_exc = _HarnessUiRoot(mapped=1)
        order = []

        def bad_cb():
            order.append("bad")
            raise ValueError("callback boom")

        ui_exc.run(bad_cb)
        ui_exc.run(lambda: order.append("survivor_1"))
        ui_exc.run(lambda: order.append("survivor_2"))

        with self.assertRaisesRegex(ValueError, "callback boom"):
            ui_exc.pump_once()
        # Remaining queued callbacks must have been rescheduled automatically!
        self.assertTrue(ui_exc._queueScheduled)
        ui_exc.pump_once()
        self.assertEqual(order, ["bad", "survivor_1", "survivor_2"])
        self.assertFalse(ui_exc._queueScheduled)

        # And future run() calls continue working after the exception
        ui_exc.run(lambda: order.append("after_recovery"))
        ui_exc.pump_once()
        self.assertEqual(order[-1], "after_recovery")

    def test_real_tkinter_withdrawn_background_task_wakeup_when_available(self):
        try:
            import _tkinter  # noqa: F401
        except ImportError:
            self.skipTest("_tkinter C extension unavailable in this Python interpreter")

        os.environ.setdefault("TK_SILENCE_DEPRECATION", "1")
        try:
            root = pmca_ui.UiRoot()
        except Exception as exc:
            self.skipTest(f"Tk display unavailable: {exc}")

        try:
            root.withdraw()
            results = []

            class SampleBgTask(pmca_ui.BackgroundTask):
                def doBefore(self):
                    results.append(("before", threading.current_thread().ident))
                    return 21

                def do(self, arg):
                    return arg * 2

                def doAfter(self, result):
                    results.append(("after", result, threading.current_thread().ident))
                    root.quit()

            main_tid = threading.current_thread().ident
            root.after(1500, root.quit)
            SampleBgTask(root).run()
            root.mainloop()

            self.assertEqual(results, [("before", main_tid), ("after", 42, main_tid)])
        finally:
            try:
                root.destroy()
            except Exception:
                pass


class Test02BackupFileBufferAndCaches(unittest.TestCase):
    @staticmethod
    def _ref_list_properties_from_raw(raw_bytes):
        """Reference b3fcd71 property parser operating directly on raw bytes."""
        stream = io.BytesIO(raw_bytes)
        hdr = BackupHeader.unpack(stream)
        rev = int(hdr.revision[2:3])
        entry_cls = PropertyTableEntryV4 if rev >= 4 else PropertyTableEntryV2
        sub_base = BackupHeader.size
        prop_base = sub_base + hdr.numSubsystems * SubsystemTableEntry.size
        out = []
        for i in range(hdr.numSubsystems):
            s = SubsystemTableEntry.unpack(stream, sub_base + i * SubsystemTableEntry.size)
            for j in range(s.numProperties):
                pid = (i << 16) | j
                pe = entry_cls.unpack(stream, prop_base + (s.ptr + j) * entry_cls.size)
                if pe.ptr == 0xFFFFFFFF:
                    continue
                sz = pe.ptr >> 24
                max_sz = sz
                off = pe.ptr & 0xFFFFFF
                if sz == 0xFF:
                    op = OversizeProperty.unpack(stream, off)
                    sz = max_sz = op.size
                    off += OversizeProperty.size
                elif sz == 0:
                    vp = VariableSizeProperty.unpack(stream, off)
                    sz, max_sz = vp.size, vp.maxSize
                    off += VariableSizeProperty.size
                stream.seek(off)
                data = stream.read(sz)
                rst = None
                if pe.attr & 0x74:
                    stream.seek(off + max_sz)
                    rst = stream.read(sz)
                out.append((pid, BackupProperty(pe.attr, data, rst)))
        return out

    def test_v2_and_v4_zero_file_io_reads_and_write_through_parity(self):
        for rev in (2, 4):
            raw = _build_backup_image(revision=rev)
            expected = self._ref_list_properties_from_raw(raw)
            stream = io.BytesIO(raw)
            bf = BackupFile(stream)

            # File cursor after __init__ stays at bf.size (b3fcd71 parity)
            self.assertEqual(stream.tell(), bf.size)

            # Repeated getProperty / _readSubsystemTable / _readPropertyTable perform 0 file reads/seeks
            with mock.patch.object(bf.file, "read", side_effect=AssertionError("unexpected file.read")), \
                 mock.patch.object(bf.file, "seek", side_effect=AssertionError("unexpected file.seek")):
                for _ in range(3):
                    got = [(pid, bf.getProperty(pid)) for pid, _ in expected]
                    self.assertEqual(got, expected)

            # Write-through setProperty updates both _buf and self.file
            bf.setProperty(0x00000000, b"\xAA\xBB\xCC\xDD")
            bf.setProperty(0x00010000, bytearray(b"ZV-E10\x00"))
            self.assertEqual(bf.getProperty(0x00000000).data, b"\xAA\xBB\xCC\xDD")
            self.assertEqual(bf.getProperty(0x00010000).data, b"ZV-E10\x00")
            # Reset data preserved
            self.assertEqual(bf.getProperty(0x00010000).resetData, b"DEFAULT")

            # Wrong data size raises without corrupting _buf or self.file
            with self.assertRaisesRegex(Exception, "Wrong data size"):
                bf.setProperty(0x00000000, b"\x00")
            self.assertEqual(bf.getProperty(0x00000000).data, b"\xAA\xBB\xCC\xDD")

            # Checksum update + re-open from underlying file confirms exact write-through
            bf.updateChecksum()
            reopened = BackupFile(io.BytesIO(bf.file.getvalue()))
            self.assertEqual(reopened.getProperty(0x00000000).data, b"\xAA\xBB\xCC\xDD")
            self.assertEqual(reopened.getProperty(0x00010000).data, b"ZV-E10\x00")
            self.assertEqual(list(bf.listProperties()), list(reopened.listProperties()))

    def test_property_attr_sync_direct_file_mutation_and_stream_replacement(self):
        for rev in (2, 4):
            raw = _build_backup_image(revision=rev)
            bf = BackupFile(io.BytesIO(raw))
            pid = 0x00000000
            self.assertEqual(bf.getProperty(pid).attr, 0x01)
            self.assertEqual(bf.getPropertyAttr(pid), 0x01)

            # 1. setPropertyAttr updates _buf, caches, and underlying file
            bf.setPropertyAttr(pid, 0x00)
            self.assertEqual(bf.getPropertyAttr(pid), 0x00)
            self.assertEqual(bf.getProperty(pid).attr, 0x00)

            # 2. Direct external mutation of attr byte in bf.file (bypassing setPropertyAttr)
            # is detected by getPropertyAttr() and synced back to _buf/_propCache!
            off = bf._getPropertyTableOffset(pid)
            ptr = bf._readPropertyTable(pid).ptr
            bf.file.seek(off)
            bf.file.write(bf.PropertyTableEntry.pack(attr=0x03, ptr=ptr))
            self.assertEqual(bf.getPropertyAttr(pid), 0x03)
            self.assertEqual(bf.getProperty(pid).attr, 0x03)

            # 3. Replacing bf.file with a truncated stream invalidates _buf and raises Invalid size
            bf.file = io.BytesIO(raw[: bf.size - 8])
            with self.assertRaisesRegex(Exception, "Invalid size"):
                list(bf.listProperties())


class Test03MarketClientAndParallelMarketCommand(unittest.TestCase):
    def setUp(self):
        pmca_marketclient.clearAppsCache()

    def tearDown(self):
        pmca_marketclient.clearAppsCache()

    def test_utf8_decoding_without_latin1_mojibake_and_apps_cache(self):
        devices_payload = {
            "mycamera": {
                "contents": (
                    '<div class="camera-manage-box" id="101">'
                    '<table><tr><td class = "w104 h20">ILCE-7C α</td></tr></table>'
                    '<span class="sirial-hint">Serial:3012345</span></div>'
                )
            }
        }
        apps_payload = {
            "contents": [
                {
                    "app_id": "app.timelapse",
                    "app_name": "Time-lapse\n\t  Café — α7C  映画",
                    "appimg_url": "https://example.invalid/tl.png",
                    "app_price": "Free",
                    "regist_date": "1700000000",
                },
                {
                    "app_id": "app.paid",
                    "app_name": "Paid    LUT\r\nStudio",
                    "appimg_url": "https://example.invalid/paid.png",
                    "app_price": "$4.99",
                    "regist_date": "1700000100",
                },
            ]
        }

        # Notice no charset header -> HttpResponse.data would decode as latin1 mojibake!
        dev_resp = _make_http_response(json.dumps(devices_payload, ensure_ascii=False).encode("utf-8"))
        apps_resp = _make_http_response(json.dumps(apps_payload, ensure_ascii=False).encode("utf-8"))

        with mock.patch.object(pmca_marketclient.http, "get", return_value=dev_resp) as m_dev:
            devs = pmca_marketclient.getDevices("portal-xyz")
            self.assertEqual(len(devs), 1)
            self.assertEqual(devs[0].name, "ILCE-7C α")
            self.assertEqual(devs[0].serial, "3012345")
            self.assertEqual(m_dev.call_count, 1)

        with mock.patch.object(pmca_marketclient.http, "get", return_value=apps_resp) as m_apps:
            apps1 = pmca_marketclient.getApps("ILCE-7C α")
            self.assertEqual(len(apps1), 2)
            self.assertEqual(apps1[0].name, "Time-lapse Café — α7C 映画")
            self.assertIsNone(apps1[0].price)
            self.assertEqual(apps1[1].name, "Paid LUT Studio")
            self.assertEqual(apps1[1].price, "$4.99")

            # Mutating caller's list does NOT corrupt session cache
            apps1.clear()
            apps2 = pmca_marketclient.getApps("ILCE-7C α")
            self.assertEqual(len(apps2), 2)
            self.assertEqual(m_apps.call_count, 1)

            # useCache=False bypasses cache read and performs a fresh HTTP GET
            apps3 = pmca_marketclient.getApps("ILCE-7C α", useCache=False)
            self.assertEqual(len(apps3), 2)
            self.assertEqual(m_apps.call_count, 2)

            # None and '' normalize to the same cache key
            pmca_marketclient.getApps(None)
            pmca_marketclient.getApps("")
            self.assertEqual(m_apps.call_count, 3)

    def test_market_command_deduplicates_and_prefetches_in_parallel_preserving_order(self):
        devices = [
            pmca_marketclient.MarketDevice("d1", "ILCE-7RM2", "S1001"),
            pmca_marketclient.MarketDevice("d2", "ILCE-7SM2", "S1002"),
            pmca_marketclient.MarketDevice("d3", "ILCE-6500", "S1003"),
            pmca_marketclient.MarketDevice("d4", "DSC-RX100M4", "S1004"),
            pmca_marketclient.MarketDevice("d5", "ILCE-7RM2", "S1005"),  # duplicate model!
        ]
        catalog = {
            "ILCE-7RM2": [
                pmca_marketclient.MarketApp("id.rm2.free", "Bracket Pro α", "", None, 1),
                pmca_marketclient.MarketApp("id.rm2.paid", "Paid App", "", "$9.99", 2),
            ],
            "ILCE-7SM2": [
                pmca_marketclient.MarketApp("id.sm2.free", "LowLight Café", "", None, 3),
            ],
            "ILCE-6500": [
                pmca_marketclient.MarketApp("id.6500.free", "Touchless Shutter", "", None, 4),
            ],
            "DSC-RX100M4": [
                pmca_marketclient.MarketApp("id.rx.free", "Sky HDR", "", None, 5),
            ],
        }

        call_lock = threading.Lock()
        fetched_models = []

        def slow_get_apps(name):
            with call_lock:
                fetched_models.append(name)
            time.sleep(0.06)
            return list(catalog[name])

        out = io.StringIO()
        with mock.patch.object(pmca_marketclient, "getDevices", return_value=devices), \
             mock.patch.object(pmca_marketclient, "getApps", side_effect=slow_get_apps), \
             mock.patch("builtins.input", return_value="0"), \
             contextlib.redirect_stdout(out):
            t0 = time.perf_counter()
            pmca_market_cmd.marketCommand("tok")
            elapsed = time.perf_counter() - t0

        # 5 devices -> only 4 unique model fetches, and parallel execution (<0.19s vs 0.30s sequential)
        self.assertEqual(len(fetched_models), 4)
        self.assertEqual(set(fetched_models), set(catalog.keys()))
        self.assertLess(elapsed, 0.22)

        expected_stdout = (
            "5 devices found\n\n"
            "ILCE-7RM2 (S1001)\n"
            " [ 1] Bracket Pro α\n\n"
            "ILCE-7SM2 (S1002)\n"
            " [ 2] LowLight Café\n\n"
            "ILCE-6500 (S1003)\n"
            " [ 3] Touchless Shutter\n\n"
            "DSC-RX100M4 (S1004)\n"
            " [ 4] Sky HDR\n\n"
            "ILCE-7RM2 (S1005)\n"
            " [ 5] Bracket Pro α\n\n"
        )
        self.assertEqual(out.getvalue(), expected_stdout)

    def test_market_command_per_device_error_preserves_sequential_order(self):
        devices = [
            pmca_marketclient.MarketDevice("d1", "MODEL-OK", "S1"),
            pmca_marketclient.MarketDevice("d2", "MODEL-FAIL-SLOW", "S2"),
            pmca_marketclient.MarketDevice("d3", "MODEL-FAIL-FAST", "S3"),
        ]

        def scripted_get_apps(name):
            if name == "MODEL-OK":
                time.sleep(0.04)
                return [pmca_marketclient.MarketApp("id.ok", "Working App", "", None, 1)]
            if name == "MODEL-FAIL-SLOW":
                time.sleep(0.03)
                raise RuntimeError("device 2 HTTP 502")
            if name == "MODEL-FAIL-FAST":
                time.sleep(0.005)
                raise ValueError("device 3 fast error")
            raise AssertionError(name)

        out = io.StringIO()
        with mock.patch.object(pmca_marketclient, "getDevices", return_value=devices), \
             mock.patch.object(pmca_marketclient, "getApps", side_effect=scripted_get_apps), \
             contextlib.redirect_stdout(out):
            with self.assertRaisesRegex(RuntimeError, "device 2 HTTP 502"):
                pmca_market_cmd.marketCommand("tok")

        # Device 1's output and Device 2's header must appear in exact order despite Device 3 failing earlier!
        self.assertEqual(
            out.getvalue(),
            "3 devices found\n\nMODEL-OK (S1)\n [ 1] Working App\n\nMODEL-FAIL-SLOW (S2)\n",
        )


class Test04GithubApiUtf8AndJsonCache(unittest.TestCase):
    def setUp(self):
        pmca_github.clearCache()

    def tearDown(self):
        pmca_github.clearCache()

    def test_utf8_release_json_and_cross_instance_cache_isolation(self):
        releases_obj = [
            {
                "name": "OpenMemories: Tweak — α7C Café Edition",
                "tag_name": "v1.2.0",
                "body": "Supports α7R II & ZV-E10 日本語",
                "assets": [],
            }
        ]
        raw_utf8 = json.dumps(releases_obj, ensure_ascii=False).encode("utf-8")
        resp = _make_http_response(raw_utf8, url="https://api.github.com/repos/u1/r1/releases")

        with mock.patch.object(pmca_github.http, "get", return_value=resp) as get_mock:
            # Two distinct GithubApi instances for same (apiBase, user, repo, endpoint) share cache
            api1 = pmca_github.GithubApi("u1", "r1")
            api2 = pmca_github.GithubApi("u1", "r1")
            r1 = api1.getReleases()
            self.assertEqual(r1[0]["name"], "OpenMemories: Tweak — α7C Café Edition")
            self.assertEqual(r1[0]["body"], "Supports α7R II & ZV-E10 日本語")

            # If PR #20 lazy HttpResponse is active, .data must remain untouched (_UNSET)
            if hasattr(resp, "_data"):
                self.assertIsNot(resp._data, raw_utf8.decode("latin1"))

            # Mutating returned object must NOT corrupt cached value
            r1[0]["name"] = "MUTATED"
            r2 = api2.getReleases()
            self.assertEqual(r2[0]["name"], "OpenMemories: Tweak — α7C Café Edition")
            self.assertEqual(get_mock.call_count, 1)

            # Different apiBase or repo does NOT collide
            api_custom = pmca_github.GithubApi("u1", "r1")
            api_custom.apiBase = "https://ghe.example.invalid/api/v3"
            api_custom.getReleases()
            self.assertEqual(get_mock.call_count, 2)

            # useCache=False forces fresh HTTP GET
            api1.getReleases(useCache=False)
            self.assertEqual(get_mock.call_count, 3)

            # getFile decodes UTF-8 apps.yaml cleanly without latin1 mojibake
            yaml_bytes = "name: Café α7C Tweak\nauthor: François\n".encode("utf-8")
            yaml_resp = _make_http_response(yaml_bytes)
        with mock.patch.object(pmca_github.http, "get", return_value=yaml_resp):
            self.assertEqual(api1.getFile("master", "apps.yaml"), "name: Café α7C Tweak\nauthor: François\n")


class Test05SonyMtpEmptyPollSkip(unittest.TestCase):
    def _make_install_device(self, scripted_reads):
        calls = []

        class FakeMtpDriver:
            def reset(self):
                pass

            def sendCommand(self, _code, _args):
                return SonyMtpAppInstallDevice.PTP_RC_OK

            def sendReadCommand(self, code, args):
                calls.append((code, list(args)))
                return scripted_reads.pop(0)

            def sendWriteCommand(self, code, args, data):
                calls.append((code, list(args), bytes(data)))
                return SonyMtpAppInstallDevice.PTP_RC_OK

        return SonyMtpAppInstallDevice(FakeMtpDriver()), calls

    def test_empty_poll_skips_get_proxy_message_while_nonempty_and_bad_magic_preserve_behavior(self):
        # 1. Empty poll (dataSize == 0): only 1 PTP read (GetProxyMessageInfo), 0 GetProxyMessage!
        empty_info = SonyMtpAppInstallDevice.InfoMsgHeader.pack(
            magic=SonyMtpAppInstallDevice.InfoMsgHeaderMagic,
            dataSize=0,
        )
        dev, calls = self._make_install_device(
            [(SonyMtpAppInstallDevice.PTP_RC_OK, empty_info)]
        )
        calls.clear()
        self.assertEqual(dev.receiveMessage(), (None, None))
        self.assertEqual(
            calls,
            [(SonyMtpAppInstallDevice.PTP_OC_GetProxyMessageInfo, [0])],
        )

        # 2. Non-empty poll (Common Hello message with trailing buffer padding): full parse works
        protos = SonyAppInstallCamera.ProtocolMsgHeader.pack(numProtocols=2) + b"".join(
            SonyAppInstallCamera.ProtocolMsgProto.pack(name=n, id=pid)
            for n, pid in [(b"TCPT", 0x01), (b"REST", 0x100)]
        )
        common_payload = (
            SonyAppInstallCamera.CommonMsgHeader.pack(
                version=SonyAppInstallCamera.CommonMsgVersion,
                type=SonyAppInstallCamera.SONY_MSG_Common_Hello,
                size=SonyAppInstallCamera.CommonMsgHeader.size + len(protos),
            )
            + protos
        )
        framed = (
            SonyMtpAppInstallDevice.MsgHeader.pack(type=SonyAppInstallCamera.SONY_MSG_Common)
            + common_payload
        )
        nonempty_info = SonyMtpAppInstallDevice.InfoMsgHeader.pack(
            magic=SonyMtpAppInstallDevice.InfoMsgHeaderMagic,
            dataSize=len(framed),
        )
        dev2, calls2 = self._make_install_device(
            [
                (SonyMtpAppInstallDevice.PTP_RC_OK, nonempty_info),
                (SonyMtpAppInstallDevice.PTP_RC_OK, framed + b"\xFF" * 32),
            ]
        )
        calls2.clear()
        cam = SonyAppInstallCamera(dev2)
        msg = cam.receive()
        self.assertIsInstance(msg, InitResponseMessage)
        self.assertEqual(msg.protocols, [(b"TCPT", 0x01), (b"REST", 0x100)])
        self.assertEqual(
            calls2,
            [
                (SonyMtpAppInstallDevice.PTP_OC_GetProxyMessageInfo, [0]),
                (SonyMtpAppInstallDevice.PTP_OC_GetProxyMessage, [0]),
            ],
        )

        # 3. Bad magic raises 'Wrong magic' without issuing GetProxyMessage
        bad_info = SonyMtpAppInstallDevice.InfoMsgHeader.pack(magic=0x1234, dataSize=0)
        dev3, calls3 = self._make_install_device(
            [(SonyMtpAppInstallDevice.PTP_RC_OK, bad_info)]
        )
        calls3.clear()
        with self.assertRaisesRegex(Exception, "Wrong magic"):
            dev3.receiveMessage()
        self.assertEqual(len(calls3), 1)


class Test06SpkEncryptDataExactParity(unittest.TestCase):
    @staticmethod
    def _ref_encrypt_data(aes_factory, key, data):
        raw = bytes(data)
        aes = aes_factory(key, pmca_spk.AES.MODE_ECB)
        return b"".join(
            aes.encrypt(spk_util.pad(c, spk_constants.paddingSize))
            for c in spk_util.chunk(raw, spk_constants.blockSize)
        )

    def test_exact_byte_parity_across_all_boundary_sizes_and_cipher_backends(self):
        key = b"0123456789abcdef"
        bs = spk_constants.blockSize
        sizes = [
            0,
            1,
            15,
            16,
            17,
            31,
            32,
            33,
            bs - 1,
            bs,
            bs + 1,
            bs + 15,
            bs + 16,
            bs + 17,
            2 * bs + 37,
        ]
        # Deterministic pseudo-random source buffer
        seed_block = hashlib.sha256(b"abaycine-10wh-spk").digest() * 64  # 2048 B
        master = (seed_block * ((2 * bs + 4096) // len(seed_block)))[: 2 * bs + 128]

        # Verify across Default AES (PyCryptodome or output= fastpath),
        # No-output= AES fallback, and legacy bytes-only AES fallback!
        cipher_modes = [
            ("default_aes", pmca_spk.AES.new),
            ("no_output_kw", lambda k, _m=1: _FastDeterministicAesEcb(k, allow_output=False)),
            (
                "legacy_bytes_only",
                lambda k, _m=1: _FastDeterministicAesEcb(k, allow_output=False, require_bytes=True),
            ),
        ]

        for mode_name, factory in cipher_modes:
            with mock.patch.object(pmca_spk.AES, "new", side_effect=factory):
                for sz in sizes:
                    payload = master[:sz]
                    expected = self._ref_encrypt_data(factory, key, payload)
                    actual = pmca_spk.encryptData(key, payload)
                    self.assertEqual(
                        actual,
                        expected,
                        f"encryptData mismatch under {mode_name} for size={sz}",
                    )
                    if mode_name == "default_aes":
                        self.assertEqual(pmca_spk.decryptData(key, actual), payload)

        # Also test bytearray, sliced memoryview (preserving caller's memoryview!), and dump/parse
        backing = bytearray(b"PREFIX__" + master[: bs + 33] + b"__SUFFIX")
        caller_mv = memoryview(backing)[8:-8]
        expected_mv = self._ref_encrypt_data(pmca_spk.AES.new, key, bytes(caller_mv))
        self.assertEqual(pmca_spk.encryptData(key, caller_mv), expected_mv)
        self.assertEqual(pmca_spk.encryptData(key, bytearray(caller_mv)), expected_mv)
        # Caller's memoryview must remain unreleased and valid
        self.assertEqual(len(caller_mv), bs + 33)
        caller_mv.release()

        # Full spk.dump / spk.parse round-trip including empty and multi-block payloads
        for sample in (b"", b"15-byte-payload", b"exact-16-bytes!!", b"17-byte-payload!!", master[: bs + 19]):
            spk_blob = pmca_spk.dump(sample)
            self.assertTrue(pmca_spk.isSpk(spk_blob))
            self.assertEqual(pmca_spk.parse(spk_blob), sample)

        # Verify 4 full aligned chunks pre-encrypt the 16-byte PKCS#7 trailer ONCE (1 + 4 = 5 calls)
        enc_lengths = []
        base_cipher = _FastDeterministicAesEcb(key, allow_output=True)

        class CountingCipher:
            def encrypt(self, plaintext, output=None):
                enc_lengths.append(len(plaintext))
                return base_cipher.encrypt(plaintext, output=output)

        with mock.patch.object(pmca_spk.AES, "new", return_value=CountingCipher()):
            four_mb = master[: 2 * bs] + master[: 2 * bs]
            res_4mb = pmca_spk.encryptData(key, four_mb)
        self.assertEqual(enc_lengths, [16, bs, bs, bs, bs])
        self.assertEqual(res_4mb, self._ref_encrypt_data(pmca_spk.AES.new, key, four_mb))

        # Verify non-pad-aligned blockSize fallback preserves exact parity
        with mock.patch.object(spk_constants, "blockSize", 24):
            unaligned_sample = master[:91]
            self.assertEqual(
                pmca_spk.encryptData(key, unaligned_sample),
                self._ref_encrypt_data(pmca_spk.AES.new, key, unaligned_sample),
            )


if __name__ == "__main__":
    unittest.main()
