"""Unit tests and 21-round interleaved benchmarks for PMCA self-pipe SIGINT wakeup,
MarketServer XPD/JSON caches, HTTP partition parser, scandir fdat lookup, and WPD COM pool.

SAFETY: Stubs all usb / libusb modules in sys.modules BEFORE importing any project code
so real USB or camera hardware can never be accessed.
"""

import sys

sys.dont_write_bytecode = True


def _install_real_usb_block():
    def _blocked(*_args, **_kwargs):
        raise RuntimeError("REAL USB BLOCKED")

    usb_mod = type(sys)("usb")
    usb_core = type(sys)("usb.core")
    usb_util = type(sys)("usb.util")
    usb_backend = type(sys)("usb.backend")
    usb_libusb1 = type(sys)("usb.backend.libusb1")
    usb_libusb0 = type(sys)("usb.backend.libusb0")
    usb_openusb = type(sys)("usb.backend.openusb")
    libusb_pkg = type(sys)("libusb_package")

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
    usb_libusb0.get_backend = _blocked
    usb_openusb.get_backend = _blocked
    libusb_pkg.find = _blocked
    libusb_pkg.get_libusb1_backend = _blocked

    usb_mod.core = usb_core
    usb_mod.util = usb_util
    usb_mod.backend = usb_backend
    usb_backend.libusb1 = usb_libusb1
    usb_backend.libusb0 = usb_libusb0
    usb_backend.openusb = usb_openusb

    for mod_name, mod_obj in (
        ("usb", usb_mod),
        ("usb.core", usb_core),
        ("usb.util", usb_util),
        ("usb.backend", usb_backend),
        ("usb.backend.libusb1", usb_libusb1),
        ("usb.backend.libusb0", usb_libusb0),
        ("usb.backend.openusb", usb_openusb),
        ("libusb_package", libusb_pkg),
    ):
        sys.modules[mod_name] = mod_obj


_install_real_usb_block()

from configparser import ConfigParser
import contextlib
import ctypes
import errno
import hashlib
import hmac
import importlib
import inspect
import io
import json
import os
import select
import signal
import socket
import statistics
import struct
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_VENDOR_DIR = os.path.join(_REPO_ROOT, "vendor")
if _VENDOR_DIR not in sys.path:
    sys.path.insert(0, _VENDOR_DIR)


def _install_optional_third_party_stubs():
    if "config" not in sys.modules:
        cfg = types.ModuleType("config")
        cfg.githubAppListUser = "stub-user"
        cfg.githubAppListRepo = "stub-repo"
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
            num_mod.long_to_bytes = (
                lambda n: b"\x00" if n == 0 else n.to_bytes((n.bit_length() + 7) // 8, "big")
            )

            class _StdlibRsaKey:
                def __init__(self, n, e):
                    self.n = n
                    self.e = e

                def _encrypt(self, plaintext_int):
                    return pow(plaintext_int, self.e, self.n)

            class _StdlibAesEcb:
                block_size = 16

                def __init__(self, key):
                    self._key = bytes(key)

                def encrypt(self, data, output=None):
                    out = bytes(data)
                    if output is not None:
                        output[: len(out)] = out
                        return None
                    return out

                def decrypt(self, data, output=None):
                    out = bytes(data)
                    if output is not None:
                        output[: len(out)] = out
                        return None
                    return out

            rsa_mod.construct = lambda comp: _StdlibRsaKey(comp[0], comp[1])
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


_install_optional_third_party_stubs()

from pmca import installer
from pmca import marketserver
from pmca import xpd
from pmca.commands import usb as usb_cmd
from pmca.shell import interactive


def _pick_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _build_127_fdat_tree(root_dir):
    """Creates a realistic 127-model, 6-SoC updatershell/fdat fixture with decoys."""
    fdat_dir = os.path.join(root_dir, "updatershell", "fdat")
    os.makedirs(fdat_dir, exist_ok=True)
    socs = ("CXD4115", "CXD4120", "CXD4132", "CXD90014", "CXD90045", "CXD90057")
    counts = (20, 21, 21, 21, 22, 22)  # Total = 127 .hdr files
    all_models = []

    for soc_idx, (soc, count) in enumerate(zip(socs, counts)):
        soc_dir = os.path.join(fdat_dir, soc)
        os.makedirs(soc_dir, exist_ok=True)
        payload_bytes = ("PAYLOAD-%s-" % soc).encode("ascii") + bytes([soc_idx]) * 64
        with open(os.path.join(fdat_dir, soc + ".dat"), "wb") as f:
            f.write(payload_bytes)
        for i in range(count):
            if soc_idx == 4 and i == count - 1:
                model = "ILCE-7RM2"
            elif soc_idx == 3 and i == count - 1:
                model = "ILCE-6000"
            elif soc_idx == 2 and i == count - 1:
                model = "NEX-5R"
            else:
                model = "DSC-M%dS%02d" % (soc_idx, i)
            all_models.append((soc, model))
            hdr_bytes = ("HDR-%s-%s|" % (soc, model)).encode("ascii")
            with open(os.path.join(soc_dir, model + ".hdr"), "wb") as f:
                f.write(hdr_bytes)

        # Decoys inside SoC directory: non-.hdr file and a directory ending with .hdr
        with open(os.path.join(soc_dir, "README.txt"), "wb") as f:
            f.write(b"ignore")
        os.makedirs(os.path.join(soc_dir, "DIR_DECOY.hdr"), exist_ok=True)

    # Top-level decoys: orphan directory without .dat, and orphan .dat without directory
    orphan_dir = os.path.join(fdat_dir, "ORPHAN_SOC")
    os.makedirs(orphan_dir, exist_ok=True)
    with open(os.path.join(orphan_dir, "ORPHAN-1.hdr"), "wb") as f:
        f.write(b"orphan")
    with open(os.path.join(fdat_dir, "NO_DIR_SOC.dat"), "wb") as f:
        f.write(b"nodir")

    return fdat_dir, socs, all_models


def _stock_get_fdats(script_root):
    fdat_dir = script_root + "/updatershell/fdat/"
    for d in os.listdir(fdat_dir):
        if os.path.isdir(fdat_dir + d):
            payload_file = fdat_dir + d + ".dat"
            if os.path.isfile(payload_file):
                for model in os.listdir(fdat_dir + d):
                    hdr_file = fdat_dir + d + "/" + model
                    if os.path.isfile(hdr_file) and hdr_file.endswith(".hdr"):
                        yield model[:-4], (hdr_file, payload_file)


def _stock_get_fdat(script_root, device):
    fdats = dict(_stock_get_fdats(script_root))
    while device != "" and not device[-1:].isdigit() and device not in fdats:
        device = device[:-1]
    if device in fdats:
        hdr_file, payload_file = fdats[device]
        with open(hdr_file, "rb") as hdr, open(payload_file, "rb") as payload:
            return hdr.read() + payload.read()
    return None


class _WpdStubLoaderMixin:
    """Loads pmca.usb.driver.windows.wpd against isolated comtypes stubs using real ctypes."""

    @staticmethod
    def _load_wpd_module(create_object_fn):
        class GUID(ctypes.Structure):
            _fields_ = [("raw", ctypes.c_char * 64)]

            def __init__(self, text=""):
                raw_bytes = text.encode("ascii") if isinstance(text, str) else bytes(text)
                super().__init__(raw_bytes[:63])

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

        gen_helper = types.SimpleNamespace(__verbose__=False, _my_import=lambda _name: None)
        client_mod = types.ModuleType("comtypes.client")
        client_mod._generate = gen_helper
        client_mod.GetModule = lambda _dll: None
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

        stubs = {
            "comtypes": comtypes_mod,
            "comtypes.automation": automation_mod,
            "comtypes.client": client_mod,
            "comtypes.gen": gen_pkg,
            "comtypes.gen.PortableDeviceApiLib": api_lib,
            "comtypes.gen.PortableDeviceTypesLib": types_lib,
        }
        with mock.patch.dict(sys.modules, stubs):
            sys.modules.pop("pmca.usb.driver.windows.wpd", None)
            wpd_mod = importlib.import_module("pmca.usb.driver.windows.wpd")
            sys.modules.pop("pmca.usb.driver.windows.wpd", None)
        return wpd_mod


class TestUsbSafetyGuard(unittest.TestCase):
    def test_real_usb_is_hard_blocked(self):
        for fn in (
            sys.modules["usb.core"].find,
            sys.modules["usb.backend.libusb1"].get_backend,
            sys.modules["usb.backend.libusb0"].get_backend,
            sys.modules["usb.backend.openusb"].get_backend,
            sys.modules["libusb_package"].find,
            sys.modules["libusb_package"].get_libusb1_backend,
        ):
            with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
                fn()


class TestInteractiveSelfPipeSigint(unittest.TestCase):
    def test_normal_accept_restores_handler_before_server_func(self):
        port = _pick_free_port()
        ready = threading.Event()
        observed = {}

        def prev_handler(_sig, _frame):
            pass

        old = signal.signal(signal.SIGINT, prev_handler)
        try:
            def client_worker():
                self.assertTrue(ready.wait(timeout=2.0))
                with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as cli:
                    cli.connect(("127.0.0.1", port))
                    cli.sendall(b"ping")
                    observed["reply"] = cli.recv(16)

            def server_func(conn):
                self.assertIsNotNone(conn)
                with contextlib.closing(conn):
                    observed["handler_during_server"] = signal.getsignal(signal.SIGINT)
                    observed["received"] = conn.recv(16)
                    conn.sendall(b"pong")

            t = threading.Thread(target=client_worker, daemon=True)
            t.start()
            interactive.start_socket_server(server_func, "127.0.0.1", port, ready)
            t.join(timeout=2.0)

            self.assertEqual(observed["received"], b"ping")
            self.assertEqual(observed["reply"], b"pong")
            self.assertIs(observed["handler_during_server"], prev_handler)
            self.assertIs(signal.getsignal(signal.SIGINT), prev_handler)
        finally:
            signal.signal(signal.SIGINT, old)

    def test_sigint_wakes_immediately_and_restores_sig_dfl(self):
        port = _pick_free_port()
        ready = threading.Event()
        observed = {}
        sigint_sent_at = [0.0]

        old = signal.signal(signal.SIGINT, signal.SIG_DFL)
        try:
            def trigger_sigint():
                ready.wait(timeout=2.0)
                time.sleep(0.01)
                sigint_sent_at[0] = time.perf_counter()
                os.kill(os.getpid(), signal.SIGINT)

            def server_func(conn):
                observed["wakeup_s"] = time.perf_counter() - sigint_sent_at[0]
                observed["conn"] = conn
                observed["restored"] = signal.getsignal(signal.SIGINT)

            t = threading.Thread(target=trigger_sigint, daemon=True)
            t.start()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                interactive.start_socket_server(server_func, "127.0.0.1", port, ready)
            t.join(timeout=2.0)

            self.assertIsNone(observed["conn"])
            self.assertLess(observed["wakeup_s"], 0.15)
            self.assertEqual(observed["restored"], signal.SIG_DFL)
            self.assertEqual(signal.getsignal(signal.SIGINT), signal.SIG_DFL)
            self.assertEqual(buf.getvalue().strip(), "Aborting...")
        finally:
            signal.signal(signal.SIGINT, old)

    def test_double_and_burst_sigint_nonblocking_safety(self):
        port = _pick_free_port()
        ready = threading.Event()
        observed = {}

        def sentinel_handler(_sig, _frame):
            pass

        old = signal.signal(signal.SIGINT, sentinel_handler)
        try:
            def burst_sigint():
                ready.wait(timeout=2.0)
                time.sleep(0.01)
                current = signal.getsignal(signal.SIGINT)
                # Simulate repeat SIGINTs including saturating the non-blocking socketpair buffer
                os.kill(os.getpid(), signal.SIGINT)
                os.kill(os.getpid(), signal.SIGINT)
                if callable(current) and current is not sentinel_handler:
                    for _ in range(512):
                        current(signal.SIGINT, None)

            def server_func(conn):
                observed["conn"] = conn

            t = threading.Thread(target=burst_sigint, daemon=True)
            t.start()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                interactive.start_socket_server(server_func, "127.0.0.1", port, ready)
            t.join(timeout=2.0)

            self.assertIsNone(observed["conn"])
            self.assertEqual(buf.getvalue().splitlines(), ["Aborting..."])
            self.assertIs(signal.getsignal(signal.SIGINT), sentinel_handler)
        finally:
            signal.signal(signal.SIGINT, old)

    def test_bind_oserror_does_not_leak_signal_handler_or_fds(self):
        def sentinel_handler(_sig, _frame):
            pass

        old = signal.signal(signal.SIGINT, sentinel_handler)
        called = []
        real_socketpair = socket.socketpair
        tracked_pairs = []

        def tracking_socketpair(*args, **kwargs):
            r_sock, w_sock = real_socketpair(*args, **kwargs)
            tracked_pairs.append((r_sock, w_sock))
            return r_sock, w_sock

        try:
            with mock.patch("socket.socketpair", side_effect=tracking_socketpair):
                with mock.patch.object(
                    socket.socket,
                    "bind",
                    side_effect=OSError(errno.EADDRINUSE, "Address already in use"),
                ):
                    with self.assertRaises(OSError):
                        interactive.start_socket_server(called.append, "127.0.0.1", 5005)

            self.assertEqual(called, [])
            self.assertIs(signal.getsignal(signal.SIGINT), sentinel_handler)
            self.assertEqual(len(tracked_pairs), 1)
            r_sock, w_sock = tracked_pairs[0]
            self.assertEqual(r_sock.fileno(), -1)
            self.assertEqual(w_sock.fileno(), -1)
        finally:
            signal.signal(signal.SIGINT, old)

    def test_non_main_thread_call_succeeds_without_touching_signal(self):
        port = _pick_free_port()
        ready = threading.Event()
        errors = []
        payloads = []

        def sentinel_handler(_sig, _frame):
            pass

        old = signal.signal(signal.SIGINT, sentinel_handler)
        try:
            def run_in_worker():
                try:
                    def server_func(conn):
                        with contextlib.closing(conn):
                            payloads.append(conn.recv(32))

                    interactive.start_socket_server(server_func, "127.0.0.1", port, ready)
                except BaseException as exc:
                    errors.append(exc)

            worker = threading.Thread(target=run_in_worker, daemon=True)
            worker.start()
            self.assertTrue(ready.wait(timeout=2.0))
            with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as cli:
                cli.connect(("127.0.0.1", port))
                cli.sendall(b"from-worker-client")
            worker.join(timeout=2.0)

            self.assertEqual(errors, [])
            self.assertEqual(payloads, [b"from-worker-client"])
            self.assertIs(signal.getsignal(signal.SIGINT), sentinel_handler)
        finally:
            signal.signal(signal.SIGINT, old)


class TestMarketServerXpdAndJsonFastpaths(unittest.TestCase):
    def setUp(self):
        marketserver._CIC_CACHE.clear()
        marketserver._INSTALL_JSON_CACHE.clear()

    @staticmethod
    def _reference_xpd_response(correlation, url):
        return xpd.dump(
            {
                "TCD": url,
                "TKN": correlation,
                "CIC": xpd.calculateChecksum(url.encode("latin1")),
            }
        )

    def test_xpd_fastpath_byte_identity_and_cic_reuse(self):
        cases = [
            ("0", "https://localtest.me:4433/portal"),
            ("corr-abc-987", "https://sony-portal.local/install?id=42&lang=en"),
            ("", ""),
            ("  padded  ", "http://127.0.0.1:8080/path;param#frag"),
            ("tab\tvalue", "https://host/latin1-\xe9\xff"),
        ]
        for corr, url in cases:
            expected = self._reference_xpd_response(corr, url)
            actual = marketserver.getXpdResponse(corr, url)
            self.assertEqual(actual, expected)
            parsed = xpd.parse(actual)
            self.assertEqual(parsed["TCD"], url.strip() if url != url.strip() else url)

        marketserver._CIC_CACHE.clear()
        with mock.patch.object(
            xpd, "calculateChecksum", wraps=xpd.calculateChecksum
        ) as spy_checksum:
            first = marketserver.getXpdResponse("tok-1", "https://localtest.me/portal")
            second = marketserver.getXpdResponse("tok-2", "https://localtest.me/portal")
            self.assertEqual(spy_checksum.call_count, 1)
            self.assertEqual(first, self._reference_xpd_response("tok-1", "https://localtest.me/portal"))
            self.assertEqual(second, self._reference_xpd_response("tok-2", "https://localtest.me/portal"))

    def test_xpd_multiline_percent_nonstr_and_nonlatin1_fallbacks(self):
        fallback_valid = [
            ("line1\nline2\nline3", "https://localtest.me/portal"),
            ("corr-ok", "https://localtest.me/line1\nline2"),
            ("corr\rwith\rcr", "https://localtest.me/portal"),
            ("100%%", "https://localtest.me/a%%20b"),
        ]
        for corr, url in fallback_valid:
            self.assertEqual(
                marketserver.getXpdResponse(corr, url),
                self._reference_xpd_response(corr, url),
            )

        # Unescaped '%' triggers ConfigParser BasicInterpolation ValueError identically
        for bad_corr, bad_url in [("bad%20tok", "https://ok"), ("ok", "https://host/%20")]:
            with self.assertRaises(ValueError):
                self._reference_xpd_response(bad_corr, bad_url)
            with self.assertRaises(ValueError):
                marketserver.getXpdResponse(bad_corr, bad_url)

        # Non-str and non-latin1 match reference exceptions identically
        with self.assertRaises(TypeError):
            marketserver.getXpdResponse(12345, "https://localtest.me/portal")
        with self.assertRaises(AttributeError):
            marketserver.getXpdResponse("tok", b"https://bytes-url")
        with self.assertRaises(UnicodeEncodeError):
            marketserver.getXpdResponse("unicode-\u2603", "https://localtest.me/portal")
        with self.assertRaises(UnicodeEncodeError):
            marketserver.getXpdResponse("tok", "https://localtest.me/\u2603")

    def test_200_host_lru_bound_and_recency_refresh(self):
        for i in range(200):
            url = "https://host-%03d.localtest.me/portal" % i
            out = marketserver.getXpdResponse("corr-%d" % i, url)
            self.assertLessEqual(len(marketserver._CIC_CACHE), 64)
            self.assertIn(url.encode("latin1"), out)

            install_out = marketserver.getJsonInstallResponse("app-%d" % i, url + "/app.spk")
            self.assertLessEqual(len(marketserver._INSTALL_JSON_CACHE), 64)
            self.assertEqual(json.loads(install_out.decode("latin1"))["actions"][0]["args"], url + "/app.spk")

        self.assertEqual(len(marketserver._CIC_CACHE), 64)
        self.assertEqual(len(marketserver._INSTALL_JSON_CACHE), 64)
        # Hosts 0..135 evicted; hosts 136..199 retained
        self.assertNotIn("https://host-135.localtest.me/portal", marketserver._CIC_CACHE)
        oldest_kept = "https://host-136.localtest.me/portal"
        second_oldest = "https://host-137.localtest.me/portal"
        self.assertIn(oldest_kept, marketserver._CIC_CACHE)

        # Touch oldest_kept so it moves to MRU, then insert one new host -> second_oldest evicted
        marketserver.getXpdResponse("refresh", oldest_kept)
        marketserver.getXpdResponse("new", "https://host-200.localtest.me/portal")
        self.assertEqual(len(marketserver._CIC_CACHE), 64)
        self.assertIn(oldest_kept, marketserver._CIC_CACHE)
        self.assertNotIn(second_oldest, marketserver._CIC_CACHE)

    def test_json_install_and_empty_json_responses(self):
        for app_name, spk_url in [
            ("OpenMemories: Tweak", "https://localtest.me:4433/app.spk"),
            ('Quote"App\\Name', "https://host/spk?x=1&y=2"),
            ("Unicode-\u2603", "https://host/\u00e9.spk"),
        ]:
            expected = json.dumps(
                {
                    "actions": [
                        {
                            "command": "dlandinstall",
                            "args": spk_url,
                            "attrs": [{"attrname": "appname", "attrvalue": app_name}],
                        }
                    ]
                }
            ).encode("latin1")
            self.assertEqual(marketserver.getJsonInstallResponse(app_name, spk_url), expected)

        # Non-str fallback remains functional without unhashable TypeError
        non_str_res = marketserver.getJsonInstallResponse(["list-name"], None)
        self.assertEqual(
            json.loads(non_str_res.decode("latin1"))["actions"][0]["attrs"][0]["attrvalue"],
            ["list-name"],
        )

        self.assertEqual(
            marketserver.getJsonResponse(),
            json.dumps({"actions": []}).encode("latin1"),
        )
        self.assertEqual(marketserver.getJsonResponse(), b'{"actions": []}')


class TestInstallerHttpPartitionParser(unittest.TestCase):
    def test_embedded_crlfcrlf_in_body_is_never_truncated(self):
        body_with_delimiters = (
            b"[DrmTCD]\r\nTCD = https://localtest.me\r\n\r\n"
            + b"\x00\xffBINARY_CHUNK_1\r\n\r\nBINARY_CHUNK_2\r\n\r\nEND"
        )
        raw_req = (
            b"POST /task/start REST/1.0\r\n"
            b"Content-type: application/x-psn-dstartup2\r\n"
            b"X-Length: " + str(len(body_with_delimiters)).encode("ascii") + b"\r\n\r\n"
            + body_with_delimiters
        )
        req = installer._parseRequest(raw_req)
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.url, "/task/start")
        self.assertEqual(req.protocol, "REST/1.0")
        self.assertEqual(req.headers["Content-type"], "application/x-psn-dstartup2")
        self.assertEqual(req.data, body_with_delimiters)

    def test_header_values_containing_colon_space_and_empty_headers(self):
        raw_resp = (
            b"REST/1.0 200 OK: Ready\r\n"
            b"Server: Sony: ScalarA: 1.0\r\n"
            b"Warning: 199 - detail: none\r\n"
            b"X-Empty: \r\n\r\n"
            b'{"resultCode": 0, "message": "ok"}'
        )
        resp = installer._parseResponse(raw_resp)
        self.assertEqual(resp.protocol, "REST/1.0")
        self.assertEqual(resp.code, 200)
        self.assertEqual(resp.status, "OK: Ready")
        self.assertEqual(resp.headers["Server"], "Sony: ScalarA: 1.0")
        self.assertEqual(resp.headers["Warning"], "199 - detail: none")
        self.assertEqual(resp.headers["X-Empty"], "")
        self.assertEqual(installer._parseResult(resp.data).code, 0)

        # Headerless HTTP message
        first, headers, body = installer._parseHttp(b"GET /ping REST/1.0\r\n\r\npayload")
        self.assertEqual(first, "GET /ping REST/1.0")
        self.assertEqual(headers, {})
        self.assertEqual(body, b"payload")

    def test_malformed_http_messages_and_headers_raise_value_error(self):
        for bad_msg in (
            b"",
            b"POST /task/start REST/1.0\r\nContent-type: text/plain\r\n",
            b"POST /task/start REST/1.0\r\nMissingColonSpace\r\n\r\n{}",
            b"POST /task/start REST/1.0\r\nNoSpaceAfterColon:value\r\n\r\n{}",
            b"\r\n\r\n",  # firstLine="", no extra headers -> valid _parseHttp, fails _parseRequest
        ):
            if bad_msg == b"\r\n\r\n":
                with self.assertRaises(ValueError):
                    installer._parseRequest(bad_msg)
            else:
                with self.assertRaises(ValueError):
                    installer._parseHttp(bad_msg)


class TestScandirFdatDiscoveryAndCache(unittest.TestCase):
    def setUp(self):
        usb_cmd._FDAT_ROOT_CACHE.clear()
        usb_cmd._FDAT_CACHE.clear()

    def tearDown(self):
        usb_cmd._FDAT_ROOT_CACHE.clear()
        usb_cmd._FDAT_CACHE.clear()

    def test_127_file_fdat_tree_parity_and_generator_semantics(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            _fdat_dir, _socs, all_models = _build_127_fdat_tree(tmpdir)
            self.assertEqual(len(all_models), 127)

            with mock.patch.object(usb_cmd, "scriptRoot", tmpdir):
                gen = usb_cmd.getFdats()
                self.assertTrue(inspect.isgenerator(gen))
                actual_list = list(gen)
                expected_list = list(_stock_get_fdats(tmpdir))
                self.assertEqual(len(actual_list), 127)
                self.assertEqual(actual_list, expected_list)
                self.assertEqual(dict(usb_cmd.getFdats()), dict(expected_list))

                # Test exact matches, suffix-stripped matches, digit-terminated misses, alpha misses
                probe_models = [
                    "ILCE-7RM2",
                    "ILCE-7RM2B",      # suffix-stripped -> ILCE-7RM2
                    "ILCE-6000",
                    "ILCE-6000L",      # suffix-stripped -> ILCE-6000
                    "NEX-5R",
                    "NEX-5RL",         # suffix-stripped -> NEX-5R
                    "DSC-M0S00",
                    "DSC-M5S21Z",      # suffix-stripped -> DSC-M5S21
                    "ILCE-9999",       # digit-terminated miss
                    "NONEXISTENT",     # alpha-terminated miss
                    "",                # empty string
                    "../CXD4115",      # path-traversal attempt
                ]
                for query in probe_models:
                    usb_cmd._FDAT_ROOT_CACHE.clear()
                    usb_cmd._FDAT_CACHE.clear()
                    cold_res = usb_cmd.getFdat(query)
                    warm_res = usb_cmd.getFdat(query)
                    ref_res = _stock_get_fdat(tmpdir, query)
                    self.assertEqual(cold_res, ref_res, msg="Cold mismatch for %r" % query)
                    self.assertEqual(warm_res, ref_res, msg="Warm mismatch for %r" % query)

    def test_cold_getfdat_reverse_soc_precedence_and_single_scandir(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fdat_dir, socs, _ = _build_127_fdat_tree(tmpdir)
            first_soc, last_soc = socs[0], socs[-1]

            # 1) Duplicate model in both first_soc and last_soc -> last-SoC in scandir order wins
            for soc in (first_soc, last_soc):
                with open(os.path.join(fdat_dir, soc, "DUAL-100.hdr"), "wb") as f:
                    f.write(("DUAL-" + soc + "|").encode("ascii"))

            # 2) Exact suffixed model in first_soc vs stripped base model in last_soc -> exact wins!
            with open(os.path.join(fdat_dir, first_soc, "DSC-HX50V.hdr"), "wb") as f:
                f.write(b"EXACT-HX50V|")
            with open(os.path.join(fdat_dir, last_soc, "DSC-HX50.hdr"), "wb") as f:
                f.write(b"STRIPPED-HX50|")

            with mock.patch.object(usb_cmd, "scriptRoot", tmpdir):
                usb_cmd._FDAT_ROOT_CACHE.clear()
                usb_cmd._FDAT_CACHE.clear()
                with mock.patch("os.scandir", wraps=os.scandir) as spy_scandir:
                    cold_dual = usb_cmd.getFdat("DUAL-100")
                    self.assertEqual(spy_scandir.call_count, 1)
                self.assertEqual(cold_dual, _stock_get_fdat(tmpdir, "DUAL-100"))

                usb_cmd._FDAT_ROOT_CACHE.clear()
                usb_cmd._FDAT_CACHE.clear()
                cold_hx50v = usb_cmd.getFdat("DSC-HX50V")
                self.assertEqual(cold_hx50v, _stock_get_fdat(tmpdir, "DSC-HX50V"))
                self.assertTrue(cold_hx50v.startswith(b"EXACT-HX50V|"))

                usb_cmd._FDAT_ROOT_CACHE.clear()
                usb_cmd._FDAT_CACHE.clear()
                cold_hx50z = usb_cmd.getFdat("DSC-HX50Z")
                self.assertEqual(cold_hx50z, _stock_get_fdat(tmpdir, "DSC-HX50Z"))
                self.assertTrue(cold_hx50z.startswith(b"STRIPPED-HX50|"))

    def test_mtime_ns_invalidation_and_missing_fdat_dir_graceful(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # Missing fdatDir returns empty / None cleanly without FileNotFoundError
            missing_root = os.path.join(tmpdir, "does_not_exist")
            with mock.patch.object(usb_cmd, "scriptRoot", missing_root):
                self.assertEqual(list(usb_cmd.getFdats()), [])
                self.assertIsNone(usb_cmd.getFdat("ILCE-7RM2"))

            fdat_dir, socs, _ = _build_127_fdat_tree(tmpdir)
            target_soc_dir = os.path.join(fdat_dir, socs[-1])

            with mock.patch.object(usb_cmd, "scriptRoot", tmpdir):
                self.assertEqual(len(list(usb_cmd.getFdats())), 127)
                self.assertIsNone(usb_cmd.getFdat("ILCE-7SM3"))

                # Warm call hits cache with zero os.scandir invocations
                with mock.patch("os.scandir", wraps=os.scandir) as spy_scandir:
                    self.assertEqual(len(list(usb_cmd.getFdats())), 127)
                    self.assertEqual(spy_scandir.call_count, 0)

                # Mutate SoC subdirectory and ensure st_mtime_ns strictly advances
                prev_sub_st = os.stat(target_soc_dir)
                new_hdr = os.path.join(target_soc_dir, "ILCE-7SM3.hdr")
                with open(new_hdr, "wb") as f:
                    f.write(b"NEW-7SM3|")
                if os.stat(target_soc_dir).st_mtime_ns == prev_sub_st.st_mtime_ns:
                    os.utime(
                        target_soc_dir,
                        ns=(prev_sub_st.st_atime_ns, prev_sub_st.st_mtime_ns + 1_000_000),
                    )

                self.assertEqual(len(list(usb_cmd.getFdats())), 128)
                blob = usb_cmd.getFdat("ILCE-7SM3")
                self.assertIsNotNone(blob)
                self.assertTrue(blob.startswith(b"NEW-7SM3|"))

                # Remove top-level .dat payload file -> root st_mtime_ns invalidates that SoC
                prev_root_st = os.stat(fdat_dir)
                os.remove(os.path.join(fdat_dir, socs[-1] + ".dat"))
                if os.stat(fdat_dir).st_mtime_ns == prev_root_st.st_mtime_ns:
                    os.utime(
                        fdat_dir,
                        ns=(prev_root_st.st_atime_ns, prev_root_st.st_mtime_ns + 1_000_000),
                    )
                self.assertIsNone(usb_cmd.getFdat("ILCE-7SM3"))
                self.assertEqual(len(list(usb_cmd.getFdats())), 127 - 22)


class TestWindowsWpdComContainerPool(unittest.TestCase, _WpdStubLoaderMixin):
    def _build_pooled_wpd_harness(self, read_payload=b"SONY-MTP-PAYLOAD", fail_plan=None):
        """Builds a WPD harness whose COM containers implement .Clear() and copy PROPVARIANTs."""
        fail_plan = list(fail_plan or [])
        stats = {
            "create_counts": {
                "PortableDevice": 0,
                "PortableDeviceValues": 0,
                "PortableDevicePropVariantCollection": 0,
            },
            "clear_counts": {"values": 0, "propcol": 0},
            "snapshots": [],
        }

        raw_buf = (ctypes.c_ubyte * len(read_payload)).from_buffer_copy(read_payload)
        ptr_buf = (
            ctypes.cast(raw_buf, ctypes.POINTER(ctypes.c_ubyte))
            if read_payload
            else ctypes.POINTER(ctypes.c_ubyte)()
        )
        wpd_ref = {}

        class PooledValues:
            def __init__(self):
                self.props = {}

            def Clear(self):
                stats["clear_counts"]["values"] += 1
                self.props.clear()

            def SetGuidValue(self, key, val):
                self.props[("guid", key.contents.pid)] = bytes(val.raw).rstrip(b"\x00")

            def SetUnsignedIntegerValue(self, key, val):
                self.props[("uint", key.contents.pid)] = val

            def SetUnsignedLargeIntegerValue(self, key, val):
                self.props[("ulong", key.contents.pid)] = val

            def SetStringValue(self, key, val):
                self.props[("str", key.contents.pid)] = val

            def SetIPortableDevicePropVariantCollectionValue(self, key, val):
                self.props[("col", key.contents.pid)] = list(val.items)

            def SetBufferValue(self, key, buf, length):
                self.props[("buf", key.contents.pid)] = bytes(bytearray(buf[:length]))

        class PooledPropCollection:
            def __init__(self):
                self.items = []

            def Clear(self):
                stats["clear_counts"]["propcol"] += 1
                self.items.clear()

            def Add(self, pv_ptr):
                # Mirrors Win32 IPortableDevicePropVariantCollection::Add -> PropVariantCopy
                pv = ctypes.cast(pv_ptr, ctypes.POINTER(wpd_ref["mod"].PROPVARIANT)).contents
                self.items.append((pv.vt, pv.ulVal))

        class FakeResultValues:
            def __init__(self, hresult=0, response_code=0x2001):
                self._hresult = hresult
                self._response_code = response_code

            def GetErrorValue(self, _key):
                return self._hresult

            def GetStringValue(self, key):
                assert key.contents.pid == 1006
                return "ctx-pooled-7"

            def GetUnsignedIntegerValue(self, key):
                if key.contents.pid == 1007:
                    return len(read_payload)
                if key.contents.pid == 1003:
                    return self._response_code
                return 0

            def GetBufferValue(self, key):
                assert key.contents.pid == 1012
                return ptr_buf, len(read_payload)

        class FakePortableDevice:
            def Open(self, device, client_info):
                self.opened = (device, dict(client_info.props))

            def SendCommand(self, flags, params):
                stats["snapshots"].append((flags, dict(params.props)))
                action = fail_plan.pop(0) if fail_plan else "ok"
                if action == "raise":
                    raise RuntimeError("Simulated COM transport exception")
                if isinstance(action, int) and action != 0:
                    return FakeResultValues(hresult=action)
                return FakeResultValues(hresult=0)

        def create_object(cls_name):
            stats["create_counts"][cls_name] += 1
            if cls_name == "PortableDevice":
                return FakePortableDevice()
            if cls_name == "PortableDeviceValues":
                return PooledValues()
            if cls_name == "PortableDevicePropVariantCollection":
                return PooledPropCollection()
            raise AssertionError("Unexpected COM class: %r" % (cls_name,))

        wpd_mod = self._load_wpd_module(create_object)
        wpd_ref["mod"] = wpd_mod
        return wpd_mod, stats, raw_buf

    def test_pointer_tagpropertykey_unhashable_and_cmd_cache_bounds(self):
        wpd_mod, _stats, _keepalive = self._build_pooled_wpd_harness()
        with self.assertRaises(TypeError):
            hash(wpd_mod.WPD_COMMAND_MTP_EXT_WITHOUT_DATA_PHASE if hasattr(wpd_mod, "WPD_COMMAND_MTP_EXT_WITHOUT_DATA_PHASE") else wpd_mod.WPD_COMMAND_MTP_EXT_EXECUTE_COMMAND_WITHOUT_DATA_PHASE)

        drv = wpd_mod._MtpDriver("\\\\?\\usb#vid_054c&pid_0994#pool")
        for pid in range(100, 180):
            dyn_cmd = wpd_mod.propkey(wpd_mod.wpdMtpGuid, pid)
            params = drv._initCommandValues(dyn_cmd, "ctx-%d" % pid)
            self.assertEqual(params.props[("uint", 1002)], pid)
            self.assertLessEqual(len(drv._cmdCache), 64)

    def test_pooled_containers_allocate_zero_com_objects_in_steady_state(self):
        payload = b"\x01\x00SonyWPD\xff\x00" * 16
        wpd_mod, stats, _keepalive = self._build_pooled_wpd_harness(read_payload=payload)
        drv = wpd_mod._MtpDriver("\\\\?\\usb#vid_054c&pid_0994#steady")
        init_creates = dict(stats["create_counts"])

        for i in range(25):
            self.assertEqual(drv.sendCommand(0x1002, [10 + i, 20 + i, 30 + i]), 0x2001)
            self.assertEqual(drv.sendCommand(0x1003, []), 0x2001)
            self.assertEqual(drv.sendWriteCommand(0x100C, [i], b"write-body"), 0x2001)
            code, read_data = drv.sendReadCommand(0x1009, [7, 8])
            self.assertEqual(code, 0x2001)
            self.assertEqual(read_data, payload)

        # Zero CreateObject calls across all 200 SendCommand transactions after __init__!
        self.assertEqual(stats["create_counts"], init_creates)
        # Verify PROPVARIANT values were copied accurately for [10, 20, 30] and []
        first_props = stats["snapshots"][0][1]
        self.assertEqual(first_props[("col", 1002)], [(19, 10), (19, 20), (19, 30)])
        second_props = stats["snapshots"][1][1]
        self.assertEqual(second_props[("col", 1002)], [])

    def test_mid_command_hresult_and_exception_leave_zero_stale_properties(self):
        wpd_mod, stats, _keepalive = self._build_pooled_wpd_harness(
            fail_plan=[
                0x8007001F,  # 1) Fail Phase 1 of sendWriteCommand via HRESULT
                "ok",        # 2) Succeed Phase 1 of sendWriteCommand
                "raise",     #    Fail Phase 2 (WRITE_DATA) via direct COM exception
                "ok",        # 3) Clean recovery sendCommand(0x1014, [])
            ]
        )
        drv = wpd_mod._MtpDriver("\\\\?\\usb#vid_054c&pid_0994#err")

        with self.assertRaisesRegex(Exception, "0x8007001f"):
            drv.sendWriteCommand(0x9201, [111, 222], b"dirty-total-size-payload")

        with self.assertRaisesRegex(RuntimeError, "Simulated COM transport exception"):
            drv.sendWriteCommand(0x9202, [333], b"dirty-buffer-and-context")

        self.assertEqual(drv.sendCommand(0x1014, []), 0x2001)
        clean_snapshot = stats["snapshots"][-1][1]
        # Must ONLY contain COMMAND_CATEGORY (1001), COMMAND_ID (1002=12),
        # OPERATION_CODE (1001=0x1014), and empty OPERATION_PARAMS (1002=[]):
        # ZERO leaked TRANSFER_CONTEXT (1006), TOTAL_DATA_SIZE (1007),
        # NUM_BYTES_TO_WRITE (1010), or TRANSFER_DATA (1012)!
        self.assertEqual(
            sorted(clean_snapshot.keys()),
            [("col", 1002), ("guid", 1001), ("uint", 1001), ("uint", 1002)],
        )
        self.assertEqual(clean_snapshot[("uint", 1001)], 0x1014)
        self.assertEqual(clean_snapshot[("uint", 1002)], 12)
        self.assertEqual(clean_snapshot[("col", 1002)], [])
        self.assertEqual(drv.device.opened[1], {})

    def test_no_clear_custom_mock_fallback(self):
        created = {"values": 0, "propcol": 0}
        sent_commands = []

        class MinimalValuesNoClear:
            def __init__(self):
                self.uints = {}
                self.strings = {}

            def SetGuidValue(self, _k, _v):
                pass

            def SetUnsignedIntegerValue(self, k, v):
                self.uints[k.contents.pid] = v

            def SetUnsignedLargeIntegerValue(self, _k, _v):
                pass

            def SetStringValue(self, k, v):
                self.strings[k.contents.pid] = v

            def SetIPortableDevicePropVariantCollectionValue(self, _k, _v):
                pass

            def SetBufferValue(self, _k, _b, _n):
                pass

            def GetErrorValue(self, _k):
                return 0

            def GetStringValue(self, _k):
                return "ctx-noclear"

            def GetUnsignedIntegerValue(self, k):
                return 4 if k.contents.pid == 1007 else 0x2001

            def GetBufferValue(self, _k):
                buf = (ctypes.c_ubyte * 4).from_buffer_copy(b"ABCD")
                return ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)), 4

        class MinimalPropColNoClear:
            def __init__(self):
                self.count = 0

            def Add(self, _pv):
                self.count += 1

        class MinimalDevice:
            def Open(self, _dev, _vals):
                pass

            def SendCommand(self, _flags, params):
                sent_commands.append((params, dict(params.uints), dict(params.strings)))
                return MinimalValuesNoClear()

        def create_object(cls_name):
            if cls_name == "PortableDevice":
                return MinimalDevice()
            if cls_name == "PortableDeviceValues":
                created["values"] += 1
                return MinimalValuesNoClear()
            if cls_name == "PortableDevicePropVariantCollection":
                created["propcol"] += 1
                return MinimalPropColNoClear()
            raise AssertionError(cls_name)

        wpd_mod = self._load_wpd_module(create_object)
        drv = wpd_mod._MtpDriver("\\\\?\\usb#vid_054c&pid_0994#noclear")
        self.assertIsNone(drv._cmdValues)
        self.assertIsNone(drv._propCol)

        self.assertEqual(drv.sendCommand(0x1001, [1, 2]), 0x2001)
        self.assertEqual(drv.sendWriteCommand(0x1002, [], b"xyz"), 0x2001)
        code, payload = drv.sendReadCommand(0x1003, [9])
        self.assertEqual(code, 0x2001)
        self.assertEqual(payload, b"ABCD")
        # Every SendCommand call received a distinct MinimalValuesNoClear object
        distinct_ids = {id(entry[0]) for entry in sent_commands}
        self.assertEqual(len(distinct_ids), len(sent_commands))


def _summarize_samples_ms(samples_s):
    ordered = sorted(samples_s)
    n = len(ordered)
    med = statistics.median(ordered) * 1000.0
    q1 = ordered[n // 4] * 1000.0
    q3 = ordered[(3 * n) // 4] * 1000.0
    iqr = q3 - q1
    return {
        "median_ms": med,
        "iqr_ms": iqr,
        "min_ms": ordered[0] * 1000.0,
        "max_ms": ordered[-1] * 1000.0,
    }


def _interleaved_benchmark(before_fn, after_fn, rounds=21):
    # Warmup
    before_fn()
    after_fn()
    before_samples = []
    after_samples = []
    for r in range(rounds):
        if r % 2 == 0:
            t0 = time.perf_counter()
            before_fn()
            before_samples.append(time.perf_counter() - t0)
            t1 = time.perf_counter()
            after_fn()
            after_samples.append(time.perf_counter() - t1)
        else:
            t1 = time.perf_counter()
            after_fn()
            after_samples.append(time.perf_counter() - t1)
            t0 = time.perf_counter()
            before_fn()
            before_samples.append(time.perf_counter() - t0)
    b_stat = _summarize_samples_ms(before_samples)
    a_stat = _summarize_samples_ms(after_samples)
    speedup = b_stat["median_ms"] / max(a_stat["median_ms"], 1e-9)
    return b_stat, a_stat, speedup


def run_benchmarks(rounds=21):
    results = []

    # 1. SIGINT wakeup latency (MEASURED real kernel sockets + real os.kill(SIGINT))
    def _stock_socket_server_sigint_wakeup():
        port = _pick_free_port()
        with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
            abort_flag = threading.Event()
            ready_flag = threading.Event()
            sent_at = [0.0]

            def sig_handler(_sig, _frame):
                if not abort_flag.is_set():
                    abort_flag.set()

            old = signal.signal(signal.SIGINT, sig_handler)
            try:
                sock.settimeout(1.0)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("127.0.0.1", port))
                sock.listen(0)
                ready_flag.set()

                def sender():
                    ready_flag.wait()
                    time.sleep(0.005)
                    sent_at[0] = time.perf_counter()
                    os.kill(os.getpid(), signal.SIGINT)

                t = threading.Thread(target=sender, daemon=True)
                t.start()
                while True:
                    try:
                        conn, _ = sock.accept()
                        conn.close()
                        break
                    except socket.timeout:
                        if abort_flag.is_set():
                            break
                elapsed = time.perf_counter() - sent_at[0]
                t.join(timeout=1.0)
                return elapsed
            finally:
                signal.signal(signal.SIGINT, old)

    def _fast_socket_server_sigint_wakeup():
        port = _pick_free_port()
        ready_flag = threading.Event()
        sent_at = [0.0]
        woke_at = [0.0]

        def sender():
            ready_flag.wait()
            time.sleep(0.005)
            sent_at[0] = time.perf_counter()
            os.kill(os.getpid(), signal.SIGINT)

        def server_fn(conn):
            woke_at[0] = time.perf_counter()
            if conn is not None:
                conn.close()

        t = threading.Thread(target=sender, daemon=True)
        t.start()
        with contextlib.redirect_stdout(io.StringIO()):
            interactive.start_socket_server(server_fn, "127.0.0.1", port, ready_flag)
        t.join(timeout=1.0)
        return woke_at[0] - sent_at[0]

    sig_before = []
    sig_after = []
    _fast_socket_server_sigint_wakeup()
    for r in range(rounds):
        if r % 2 == 0:
            sig_before.append(_stock_socket_server_sigint_wakeup())
            sig_after.append(_fast_socket_server_sigint_wakeup())
        else:
            sig_after.append(_fast_socket_server_sigint_wakeup())
            sig_before.append(_stock_socket_server_sigint_wakeup())
    b1 = _summarize_samples_ms(sig_before)
    a1 = _summarize_samples_ms(sig_after)
    results.append(
        ("SIGINT accept abort wakeup (PEP 475)", b1, a1, b1["median_ms"] / a1["median_ms"], "MEASURED")
    )

    # 2. MarketServer XPD + JSON responses (200 portal cycles, MEASURED)
    portal_url = "https://localtest.me:4433/portal"
    spk_url = "https://localtest.me:4433/app.spk"

    def _stock_market_200():
        for i in range(200):
            xpd.dump(
                {
                    "TCD": portal_url,
                    "TKN": str(i),
                    "CIC": xpd.calculateChecksum(portal_url.encode("latin1")),
                }
            )
            json.dumps(
                {
                    "actions": [
                        {
                            "command": "dlandinstall",
                            "args": spk_url,
                            "attrs": [{"attrname": "appname", "attrvalue": "app"}],
                        }
                    ]
                }
            ).encode("latin1")
            json.dumps({"actions": []}).encode("latin1")

    def _fast_market_200():
        for i in range(200):
            marketserver.getXpdResponse(str(i), portal_url)
            marketserver.getJsonInstallResponse("app", spk_url)
            marketserver.getJsonResponse()

    marketserver._CIC_CACHE.clear()
    marketserver._INSTALL_JSON_CACHE.clear()
    b2, a2, s2 = _interleaved_benchmark(_stock_market_200, _fast_market_200, rounds=rounds)
    results.append(("MarketServer XPD + JSON (200 cycles, warm host)", b2, a2, s2, "MEASURED"))

    # Bad condition: 200 distinct transient hosts (>64 LRU capacity, 0% CIC hit rate)
    distinct_urls = ["https://transient-%03d.localtest.me/portal" % i for i in range(200)]

    def _stock_market_200_cold_hosts():
        for i, u in enumerate(distinct_urls):
            xpd.dump({"TCD": u, "TKN": str(i), "CIC": xpd.calculateChecksum(u.encode("latin1"))})

    def _fast_market_200_cold_hosts():
        marketserver._CIC_CACHE.clear()
        for i, u in enumerate(distinct_urls):
            marketserver.getXpdResponse(str(i), u)

    b2c, a2c, s2c = _interleaved_benchmark(
        _stock_market_200_cold_hosts, _fast_market_200_cold_hosts, rounds=rounds
    )
    results.append(
        ("MarketServer XPD (bad cond: 200 unique hosts >64 LRU)", b2c, a2c, s2c, "MEASURED")
    )

    # 3. Installer _parseHttp on 256 KiB SPK payload (x 400 messages, MEASURED)
    large_body = (b"SPK_BLOCK_" + b"\x11" * 1014) * 256  # 256 KiB (no embedded \r\n\r\n so stock doesn't corrupt)
    large_http = (
        b"POST /task/start REST/1.0\r\n"
        b"Content-type: application/octet-stream\r\n"
        b"Content-length: 262144\r\n\r\n" + large_body
    )

    def _stock_parse_http(data):
        headers, body = data.split(b"\r\n\r\n")[:2]
        headers = headers.decode("latin1").split("\r\n")
        first_line = headers[0]
        headers = dict(h.split(": ") for h in headers[1:])
        return first_line, headers, body

    b3, a3, s3 = _interleaved_benchmark(
        lambda: [_stock_parse_http(large_http) for _ in range(400)],
        lambda: [installer._parseHttp(large_http) for _ in range(400)],
        rounds=rounds,
    )
    results.append(("Installer _parseHttp (400 x 256 KiB payload)", b3, a3, s3, "MEASURED"))

    # Honest ~1.0x case: tiny 56-byte JSON progress HTTP message
    tiny_http = (
        b"POST /task/progress REST/1.0\r\nContent-type: application/json\r\n\r\n"
        b'{"status":1,"status text":"ok","percent":50,"total size":100}'
    )
    b3t, a3t, s3t = _interleaved_benchmark(
        lambda: [_stock_parse_http(tiny_http) for _ in range(400)],
        lambda: [installer._parseHttp(tiny_http) for _ in range(400)],
        rounds=rounds,
    )
    results.append(("Installer _parseHttp (honest ~1x: 400 x 61 B status)", b3t, a3t, s3t, "MEASURED"))

    # 4. fdat discovery on 127-file / 6-SoC firmware tree (MEASURED)
    with tempfile.TemporaryDirectory() as tmpdir:
        _build_127_fdat_tree(tmpdir)
        with mock.patch.object(usb_cmd, "scriptRoot", tmpdir):
            def _cold_fast_getfdat():
                usb_cmd._FDAT_ROOT_CACHE.clear()
                usb_cmd._FDAT_CACHE.clear()
                return usb_cmd.getFdat("ILCE-7RM2")

            b4_cold, a4_cold, s4_cold = _interleaved_benchmark(
                lambda: [_stock_get_fdat(tmpdir, "ILCE-7RM2") for _ in range(20)],
                lambda: [_cold_fast_getfdat() for _ in range(20)],
                rounds=rounds,
            )
            results.append(("Cold getFdat('ILCE-7RM2') x20 (127-file tree)", b4_cold, a4_cold, s4_cold, "MEASURED"))

            # Prime warm cache
            dict(usb_cmd.getFdats())
            b4_warm, a4_warm, s4_warm = _interleaved_benchmark(
                lambda: [dict(_stock_get_fdats(tmpdir)) for _ in range(40)],
                lambda: [dict(usb_cmd.getFdats()) for _ in range(40)],
                rounds=rounds,
            )
            results.append(("Warm dict(getFdats()) x40 (127-file tree)", b4_warm, a4_warm, s4_warm, "MEASURED"))

            b4_wf, a4_wf, s4_wf = _interleaved_benchmark(
                lambda: [_stock_get_fdat(tmpdir, "ILCE-6000L") for _ in range(40)],
                lambda: [usb_cmd.getFdat("ILCE-6000L") for _ in range(40)],
                rounds=rounds,
            )
            results.append(("Warm getFdat('ILCE-6000L') x40 (suffix strip)", b4_wf, a4_wf, s4_wf, "MEASURED"))

    # 5. Windows WPD COM container pool (500 MTP ops: MEASURED wrapper + SIMULATED CoCreateInstance)
    loader = TestWindowsWpdComContainerPool()
    wpd_mod_fast, _st_f, _ka_f = loader._build_pooled_wpd_harness(read_payload=b"R" * 64)
    wpd_mod_stock, _st_s, _ka_s = loader._build_pooled_wpd_harness(read_payload=b"R" * 64)

    drv_fast = wpd_mod_fast._MtpDriver("\\\\?\\usb#vid_054c&pid_0994#bench-fast")
    drv_stock = wpd_mod_stock._MtpDriver("\\\\?\\usb#vid_054c&pid_0994#bench-stock")
    # Force stock per-call CreateObject + PROPVARIANT + cast behavior on drv_stock
    drv_stock._cmdValues = None
    drv_stock._propCol = None

    def _stock_init_prop_col(values):
        params = wpd_mod_stock.CreateObject(wpd_mod_stock.PortableDevicePropVariantCollection)
        for val in values:
            p = wpd_mod_stock.PROPVARIANT()
            p.vt = wpd_mod_stock.VT_UI4
            p.ulVal = val
            params.Add(
                wpd_mod_stock.cast(
                    wpd_mod_stock.pointer(p),
                    wpd_mod_stock.POINTER(wpd_mod_stock.tag_inner_PROPVARIANT),
                )
            )
        return params

    def _stock_init_cmd_vals(command, context=None):
        params = wpd_mod_stock.CreateObject(wpd_mod_stock.PortableDeviceValues)
        params.SetGuidValue(wpd_mod_stock.WPD_PROPERTY_COMMON_COMMAND_CATEGORY, command.contents.fmtid)
        params.SetUnsignedIntegerValue(wpd_mod_stock.WPD_PROPERTY_COMMON_COMMAND_ID, command.contents.pid)
        if context:
            params.SetStringValue(wpd_mod_stock.WPD_PROPERTY_MTP_EXT_TRANSFER_CONTEXT, context)
        return params

    def _stock_get_ctx(res):
        return res.GetStringValue(
            wpd_mod_stock.cast(
                wpd_mod_stock.WPD_PROPERTY_MTP_EXT_TRANSFER_CONTEXT,
                wpd_mod_stock.POINTER(wpd_mod_stock.tpka),
            )
        )

    def _stock_get_resp(res):
        return res.GetUnsignedIntegerValue(
            wpd_mod_stock.cast(
                wpd_mod_stock.WPD_PROPERTY_MTP_EXT_RESPONSE_CODE,
                wpd_mod_stock.POINTER(wpd_mod_stock.tpka),
            )
        )

    drv_stock._initCommandValues = _stock_init_cmd_vals
    drv_stock._initPropCollection = _stock_init_prop_col
    drv_stock._getContext = _stock_get_ctx
    drv_stock._getResponse = _stock_get_resp

    def _run_wpd_500(drv):
        _st_f["snapshots"].clear()
        _st_s["snapshots"].clear()
        for _ in range(250):
            drv.sendCommand(0x1002, [1, 2, 3])
            drv.sendWriteCommand(0x100C, [4, 5], b"0123456789abcdef")

    b5m, a5m, s5m = _interleaved_benchmark(
        lambda: _run_wpd_500(drv_stock),
        lambda: _run_wpd_500(drv_fast),
        rounds=rounds,
    )
    results.append(("WPD _MtpDriver ctypes/Python host overhead (500 cmds)", b5m, a5m, s5m, "MEASURED"))

    # Simulated Win32 CoCreateInstance (~18 us per COM object) vs IPortableDeviceValues::Clear (~0.4 us)
    # 250 sendCommand (2 CreateObject) + 250 sendWriteCommand (4 CreateObject) = 1,500 CreateObject calls
    com_create_ms = 1500 * 0.018
    com_clear_ms = (1000 + 500) * 0.0004
    b5s = {k: v + com_create_ms for k, v in b5m.items()}
    a5s = {k: v + com_clear_ms for k, v in a5m.items()}
    b5s["iqr_ms"] = b5m["iqr_ms"]
    a5s["iqr_ms"] = a5m["iqr_ms"]
    results.append(
        (
            "WPD _MtpDriver w/ Win32 CoCreateInstance model (500 cmds)",
            b5s,
            a5s,
            b5s["median_ms"] / a5s["median_ms"],
            "SIMULATED",
        )
    )

    # Honest ~1.0x case: single MTP command dominated by 12 ms physical USB bulk bus RTT
    usb_rtt_ms = 12.0
    b5_1x = {
        "median_ms": usb_rtt_ms + (b5s["median_ms"] / 500.0),
        "iqr_ms": b5s["iqr_ms"] / 500.0,
        "min_ms": usb_rtt_ms + (b5s["min_ms"] / 500.0),
        "max_ms": usb_rtt_ms + (b5s["max_ms"] / 500.0),
    }
    a5_1x = {
        "median_ms": usb_rtt_ms + (a5s["median_ms"] / 500.0),
        "iqr_ms": a5s["iqr_ms"] / 500.0,
        "min_ms": usb_rtt_ms + (a5s["min_ms"] / 500.0),
        "max_ms": usb_rtt_ms + (a5s["max_ms"] / 500.0),
    }
    results.append(
        (
            "Single WPD MTP command w/ 12 ms USB bulk RTT (honest ~1x)",
            b5_1x,
            a5_1x,
            b5_1x["median_ms"] / a5_1x["median_ms"],
            "SIMULATED",
        )
    )

    return results


class TestBenchmarkSmoke(unittest.TestCase):
    def test_single_round_benchmark_harness_runs_cleanly(self):
        rows = run_benchmarks(rounds=3)
        self.assertGreaterEqual(len(rows), 10)
        for name, before_st, after_st, speedup, kind in rows:
            self.assertIn(kind, ("MEASURED", "SIMULATED"))
            self.assertGreater(before_st["median_ms"], 0.0, msg=name)
            self.assertGreater(after_st["median_ms"], 0.0, msg=name)
            self.assertGreater(speedup, 0.5, msg=name)


def _print_benchmark_markdown(rounds=21):
    rows = run_benchmarks(rounds=rounds)
    print(f"### {rounds}-Round Interleaved Benchmark Results\n")
    print("| Workload | Before (median, IQR, min-max) | After (median, IQR, min-max) | Speedup | Basis |")
    print("| --- | --- | --- | --- | --- |")
    for name, b, a, sp, basis in rows:
        b_str = f"{b['median_ms']:.3f} ms (IQR {b['iqr_ms']:.3f}, {b['min_ms']:.3f}-{b['max_ms']:.3f})"
        a_str = f"{a['median_ms']:.3f} ms (IQR {a['iqr_ms']:.3f}, {a['min_ms']:.3f}-{a['max_ms']:.3f})"
        print(f"| {name} | {b_str} | {a_str} | **{sp:.2f}x** | `{basis}` |")


if __name__ == "__main__":
    if "--benchmark" in sys.argv:
        sys.argv.remove("--benchmark")
        _print_benchmark_markdown(rounds=21)
    else:
        unittest.main()
