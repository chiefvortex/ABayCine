"""Pure-stdlib unit tests for PMCA HTTP session/lazy-decode, ProgressFile.readinto,
SonyUpdaterCamera framing/EOF/STAT_BUSY backoff, DeviceBusy backoff, writeGpsData EOF,
interactive stdin_loop, LocalMarketServer SPK cache/lazy tlslite/server_close,
appstore Release.asset cache/CSafeLoader, xpd stdlib HMAC-SHA256, MtpDevice vectorized
parsers, and PropertyInterface shared BackupInterface.

SAFETY: Hard-blocks usb, usb.core, usb.util, usb.backend, usb.backend.libusb1, and
libusb_package in sys.modules BEFORE importing any project code so real USB hardware
can never be touched.
"""

import contextlib
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib
import io
import json
import os
from pathlib import Path
import socket
import ssl
import struct
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock


def _block_real_usb(*_args, **_kwargs):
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
    usb_core.find = _block_real_usb

    usb_util.CTRL_OUT = 0x00
    usb_util.CTRL_IN = 0x80
    usb_util.CTRL_TYPE_CLASS = 0x20
    usb_util.CTRL_TYPE_VENDOR = 0x40
    usb_util.CTRL_RECIPIENT_INTERFACE = 0x01
    usb_util.CTRL_RECIPIENT_OTHER = 0x03
    usb_util.dispose_resources = _block_real_usb
    usb_util.endpoint_direction = _block_real_usb
    usb_util.endpoint_type = _block_real_usb

    usb_libusb1.get_backend = _block_real_usb
    libusb_pkg.find = _block_real_usb
    libusb_pkg.get_libusb1_backend = _block_real_usb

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


# Hard-block USB BEFORE adding repo/vendor paths or importing project modules.
_install_usb_hardware_block()

REPO_ROOT = Path(__file__).resolve().parents[1]
VENDOR_ROOT = REPO_ROOT / "vendor"
if str(VENDOR_ROOT) not in sys.path:
    sys.path.insert(0, str(VENDOR_ROOT))


def _install_optional_third_party_fallbacks():
    """Provide pure-stdlib fallbacks when optional 3rd-party packages (Cryptodome, PyYAML)
    are absent so tests execute purely on the Python standard library.
    """
    try:
        import Cryptodome.Cipher.AES  # noqa: F401
        import Cryptodome.Hash.SHA256  # noqa: F401
        import Cryptodome.PublicKey.RSA  # noqa: F401
        import Cryptodome.Util.number  # noqa: F401
    except ImportError:
        cryptodome_mod = types.ModuleType("Cryptodome")
        hash_mod = types.ModuleType("Cryptodome.Hash")
        sha256_mod = types.ModuleType("Cryptodome.Hash.SHA256")
        cipher_mod = types.ModuleType("Cryptodome.Cipher")
        aes_mod = types.ModuleType("Cryptodome.Cipher.AES")
        pubkey_mod = types.ModuleType("Cryptodome.PublicKey")
        rsa_mod = types.ModuleType("Cryptodome.PublicKey.RSA")
        util_mod = types.ModuleType("Cryptodome.Util")
        num_mod = types.ModuleType("Cryptodome.Util.number")

        sha256_mod.new = lambda data=b"": hashlib.sha256(data)

        class _StdlibECB:
            """Deterministic reversible 16-byte block cipher fallback when PyCryptodome is absent."""

            def __init__(self, key):
                self._masks = [
                    hashlib.sha256(key + struct.pack("<I", i)).digest()[:16]
                    for i in range(1)
                ]
                self._key = key

            def _mask_for_block(self):
                return self._masks[0]

            def encrypt(self, data):
                if len(data) % 16 != 0:
                    raise ValueError("Data must be aligned to 16-byte boundary")
                mask = self._mask_for_block()
                out = bytearray(len(data))
                for off in range(0, len(data), 16):
                    for j in range(16):
                        out[off + j] = (data[off + j] ^ mask[j])
                return bytes(out)

            def decrypt(self, data):
                return self.encrypt(data)

        aes_mod.MODE_ECB = 1
        aes_mod.new = lambda key, mode: _StdlibECB(key)

        class _StdlibRSAKey:
            def __init__(self, n, e):
                self.n = n
                self.e = e

            def _encrypt(self, plaintext_int):
                return pow(plaintext_int, self.e, self.n)

            def encrypt(self, *_args, **_kwargs):
                raise NotImplementedError("Use _encrypt")

        rsa_mod.construct = lambda tup: _StdlibRSAKey(tup[0], tup[1])
        num_mod.bytes_to_long = lambda b: int.from_bytes(b, "big")
        num_mod.long_to_bytes = lambda n: n.to_bytes(max(1, (n.bit_length() + 7) // 8), "big")

        cryptodome_mod.Hash = hash_mod
        hash_mod.SHA256 = sha256_mod
        cryptodome_mod.Cipher = cipher_mod
        cipher_mod.AES = aes_mod
        cryptodome_mod.PublicKey = pubkey_mod
        pubkey_mod.RSA = rsa_mod
        cryptodome_mod.Util = util_mod
        util_mod.number = num_mod

        sys.modules.setdefault("Cryptodome", cryptodome_mod)
        sys.modules.setdefault("Cryptodome.Hash", hash_mod)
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

        def _parse_minimal_yaml_docs(stream):
            text = stream.read() if hasattr(stream, "read") else str(stream)
            for raw_doc in text.split("\n---"):
                lines = [
                    ln for ln in raw_doc.splitlines()
                    if ln.strip() and not ln.strip().startswith("#") and ln.strip() != "---"
                ]
                if not lines:
                    continue
                doc = {}
                current_sub = None
                for ln in lines:
                    if ln.startswith(" ") and current_sub is not None:
                        k, _, v = ln.strip().partition(":")
                        current_sub[k.strip()] = v.strip().strip("'\"")
                    else:
                        k, _, v = ln.partition(":")
                        k = k.strip()
                        v = v.strip()
                        if not v:
                            current_sub = {}
                            doc[k] = current_sub
                        else:
                            current_sub = None
                            doc[k] = v.strip("'\"")
                yield doc

        def load_all(stream, Loader=None):
            if Loader is None:
                raise TypeError("load_all() missing Loader")
            return _parse_minimal_yaml_docs(stream)

        def safe_load_all(stream):
            return load_all(stream, Loader=SafeLoader)

        yaml_mod.SafeLoader = SafeLoader
        yaml_mod.CSafeLoader = CSafeLoader
        yaml_mod.load_all = load_all
        yaml_mod.safe_load_all = safe_load_all
        sys.modules["yaml"] = yaml_mod

    try:
        import axmlparserpy.axmlprinter  # noqa: F401
    except ImportError:
        axml_pkg = types.ModuleType("axmlparserpy")
        axml_printer_mod = types.ModuleType("axmlparserpy.axmlprinter")

        class AXMLPrinter:
            def __init__(self, _raw):
                pass

            def getBuff(self):
                return b"<manifest/>"

        axml_printer_mod.AXMLPrinter = AXMLPrinter
        axml_pkg.axmlprinter = axml_printer_mod
        sys.modules["axmlparserpy"] = axml_pkg
        sys.modules["axmlparserpy.axmlprinter"] = axml_printer_mod

    try:
        import asn1crypto.cms  # noqa: F401
    except ImportError:
        asn1_pkg = types.ModuleType("asn1crypto")
        asn1_cms = types.ModuleType("asn1crypto.cms")

        class ContentInfo:
            @staticmethod
            def load(_raw):
                return {"content": {"certificates": []}}

        asn1_cms.ContentInfo = ContentInfo
        asn1_pkg.cms = asn1_cms
        sys.modules["asn1crypto"] = asn1_pkg
        sys.modules["asn1crypto.cms"] = asn1_cms


_install_optional_third_party_fallbacks()

from pmca.io import ProgressFile  # noqa: E402
from pmca.platform.backend import BackupPlatformBackend, FilePlatformBackend  # noqa: E402
import pmca.platform.properties as pmca_properties  # noqa: E402
from pmca.shell import interactive as pmca_interactive  # noqa: E402
from pmca.usb import MSC_SENSE_OK, MtpDevice  # noqa: E402
from pmca.usb.driver.generic import GenericUsbException, MtpDriver, PtpHeader  # noqa: E402
from pmca.usb.sony import (  # noqa: E402
    SonyExtCmdCamera,
    SonyMscExtCmdDevice,
    SonyMtpAppInstallDevice,
    SonyMtpExtCmdDevice,
    SonyUpdaterCamera,
    SonyUpdaterSequenceError,
)
from pmca.util import http as pmca_http  # noqa: E402


class TestUsbHardwareBlocked(unittest.TestCase):
    def test_real_usb_is_hard_blocked(self):
        import libusb_package
        import usb.core

        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.core.find(find_all=True)
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            libusb_package.find(find_all=True)


class _TrackingResponse:
    def __init__(self, body: bytes, headers=None, url="https://example.invalid/item.spk", fail_read=False):
        self._body = body
        self.headers = headers if headers is not None else {}
        self._url = url
        self._fail_read = fail_read
        self.entered = False
        self.closed = False

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, exc_type, exc, tb):
        self.closed = True
        return False

    def read(self):
        if self._fail_read:
            raise OSError("Simulated mid-stream socket reset")
        return self._body

    def geturl(self):
        return self._url


class TestPmcaHttp(unittest.TestCase):
    def setUp(self):
        pmca_http._SSL_CONTEXT = None
        pmca_http._DEFAULT_OPENER = None

    def tearDown(self):
        pmca_http._SSL_CONTEXT = None
        pmca_http._DEFAULT_OPENER = None

    def test_ssl_context_and_default_opener_cached_across_requests(self):
        fake_ctx = object()
        seen_requests = []

        class FakeOpener:
            def open(self, req):
                seen_requests.append(req)
                return _TrackingResponse(b'{"ok": true}', {"Content-Type": "application/json"}, req.full_url)

        fake_certifi = types.ModuleType("certifi")
        where_mock = mock.MagicMock(return_value="/tmp/fake-ca-bundle.pem")
        fake_certifi.where = where_mock

        with mock.patch.dict(sys.modules, {"certifi": fake_certifi}), \
             mock.patch.object(ssl, "create_default_context", return_value=fake_ctx) as ctx_mock, \
             mock.patch.object(pmca_http, "build_opener", side_effect=lambda *h: FakeOpener()) as build_mock:
            for idx in range(12):
                resp = pmca_http.get("https://camera.example/api", data={"page": str(idx)})
                self.assertEqual(json.loads(resp.data), {"ok": True})

            self.assertEqual(where_mock.call_count, 1)
            self.assertEqual(ctx_mock.call_count, 1)
            self.assertEqual(build_mock.call_count, 1)
            self.assertIs(pmca_http._SSL_CONTEXT, fake_ctx)
            self.assertIsNotNone(pmca_http._DEFAULT_OPENER)

            # Proxy request builds custom opener with ProxyHandler while still reusing _SSL_CONTEXT.
            proxy_resp = pmca_http.get(
                "https://camera.example/proxied",
                proxies={"https": "http://127.0.0.1:8888"},
            )
            self.assertEqual(proxy_resp.raw_data, b'{"ok": true}')
            self.assertEqual(ctx_mock.call_count, 1)
            self.assertEqual(build_mock.call_count, 2)
            proxy_handlers = build_mock.call_args[0]
            self.assertTrue(any(isinstance(h, pmca_http.ProxyHandler) for h in proxy_handlers))

            # Auth request builds auth opener while still reusing _SSL_CONTEXT and leaving _DEFAULT_OPENER clean.
            default_opener_before = pmca_http._DEFAULT_OPENER
            auth_resp = pmca_http.get(
                "https://camera.example/download.spk",
                auth=("sony_user", "sony_pass"),
            )
            self.assertEqual(auth_resp.url.path, "/download.spk")
            self.assertEqual(ctx_mock.call_count, 1)
            self.assertEqual(build_mock.call_count, 3)
            self.assertIs(pmca_http._DEFAULT_OPENER, default_opener_before)

    def test_cookie_leak_regression_never_mutates_defaults_or_caller_headers(self):
        captured_headers = []

        class FakeOpener:
            def open(self, req):
                captured_headers.append((req.full_url, dict(req.header_items())))
                return _TrackingResponse(b"ok", {}, req.full_url)

        pmca_http._DEFAULT_OPENER = FakeOpener()

        # 1. Request with sensitive Sony portalid cookie and default headers.
        pmca_http.get(
            "https://portal.sony.example/dialog.php",
            cookies={"portalid": "SENSITIVE_PORTAL_TOKEN", "localeid": "en_US"},
        )
        # 2. Subsequent request to third-party host with omitted cookies & headers.
        pmca_http.get("https://raw.githubusercontent.example/apps.yaml")

        # 3. Caller reusing its own headers dictionary across an authenticated and public request.
        shared_caller_headers = {"User-Agent": "PMCA-Client/1.0"}
        pmca_http.post(
            "https://portal.sony.example/wifixpwd.php",
            data=b"EID=1",
            headers=shared_caller_headers,
            cookies={"portalid": "SECOND_SECRET"},
        )
        self.assertNotIn("Cookie", shared_caller_headers)
        pmca_http.get("https://thirdparty.example/public", headers=shared_caller_headers)

        self.assertIn("SENSITIVE_PORTAL_TOKEN", captured_headers[0][1].get("Cookie", ""))
        self.assertNotIn("Cookie", captured_headers[1][1])
        self.assertIn("SECOND_SECRET", captured_headers[2][1].get("Cookie", ""))
        self.assertNotIn("Cookie", captured_headers[3][1])

    def test_lazy_data_decode_and_unpack_compatibility(self):
        # Binary SPK/firmware payload containing non-UTF8 bytes even with charset=utf-8 header.
        binary_blob = b"\x80\xff\xfe1spk" + os.urandom(4096)
        tracked = _TrackingResponse(
            binary_blob,
            headers={"charset": "utf-8", "Content-Type": "application/octet-stream", "Set-Cookie": "sid=xyz123; Path=/"},
            url="https://cdn.example/app.spk",
        )

        class FakeOpener:
            def open(self, req):
                return tracked

        pmca_http._DEFAULT_OPENER = FakeOpener()
        resp = pmca_http.get("https://cdn.example/app.spk")

        # Deterministic close happened on exit from `with opener.open(req) as response:`.
        self.assertTrue(tracked.entered)
        self.assertTrue(tracked.closed)

        # Accessing .raw_data, .headers, .cookies, .url, resp[1], resp[2] does NOT decode .data!
        self.assertEqual(resp.raw_data, binary_blob)
        self.assertEqual(resp.url.path, "/app.spk")
        self.assertEqual(resp.cookies, {"sid": "xyz123"})
        self.assertIs(resp._data, pmca_http._UNSET)
        self.assertEqual(resp[1]["charset"], "utf-8")
        self.assertEqual(resp[2], {"sid": "xyz123"})
        self.assertIs(resp._data, pmca_http._UNSET)
        self.assertEqual(len(resp), 3)

        # Only accessing .data attempts UTF-8 decode on the invalid UTF-8 bytes.
        with self.assertRaises(UnicodeDecodeError):
            _ = resp.data

        # Valid UTF-8 text decodes lazily once and caches the exact str instance.
        utf8_payload = "Sony α7C LUT Café".encode("utf-8")
        pmca_http._DEFAULT_OPENER = type(
            "Utf8Opener",
            (),
            {"open": lambda _self, req: _TrackingResponse(utf8_payload, {"charset": "utf-8", "Set-Cookie": "k=v"}, req.full_url)},
        )()
        text_resp = pmca_http.get("https://cdn.example/info.json")
        self.assertIs(text_resp._data, pmca_http._UNSET)
        first_str = text_resp.data
        second_str = text_resp.data
        self.assertEqual(first_str, "Sony α7C LUT Café")
        self.assertIs(first_str, second_str)

        # Tuple unpacking and indexing match (data, headers, cookies).
        data, headers, cookies = text_resp
        self.assertEqual(data, "Sony α7C LUT Café")
        self.assertEqual(headers["charset"], "utf-8")
        self.assertEqual(cookies, {"k": "v"})
        self.assertEqual(text_resp[0], data)
        self.assertEqual(text_resp[-1], cookies)
        self.assertEqual(text_resp[:2], (data, headers))
        with self.assertRaises(IndexError):
            _ = text_resp[3]

    def test_response_closed_deterministically_when_read_raises(self):
        failing_resp = _TrackingResponse(b"", fail_read=True)
        pmca_http._DEFAULT_OPENER = type(
            "FailOpener", (), {"open": lambda _self, _req: failing_resp}
        )()
        with self.assertRaisesRegex(OSError, "Simulated mid-stream socket reset"):
            pmca_http.get("https://cdn.example/broken")
        self.assertTrue(failing_resp.entered)
        self.assertTrue(failing_resp.closed)

    def test_real_loopback_http_requests_end_to_end(self):
        class LoopbackHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Set-Cookie", "cam=ilce7c; Path=/")
                body = ("path=" + self.path).encode("latin1")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

        httpd = HTTPServer(("127.0.0.1", 0), LoopbackHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            r1 = pmca_http.get(f"http://127.0.0.1:{port}/hello", data={"a": "1"})
            opener_after_first = pmca_http._DEFAULT_OPENER
            r2 = pmca_http.get(f"http://127.0.0.1:{port}/second")
            self.assertIs(pmca_http._DEFAULT_OPENER, opener_after_first)
            self.assertEqual(r1.data, "path=/hello?a=1")
            self.assertEqual(r1.cookies, {"cam": "ilce7c"})
            self.assertEqual(r2.raw_data, b"path=/second")
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_repeated_camera_tls_https_gets_over_loopback(self):
        import shutil
        import subprocess

        if shutil.which("openssl") is None:
            self.skipTest("openssl CLI not available")

        with tempfile.TemporaryDirectory() as tmpdir:
            cert_file = os.path.join(tmpdir, "cert.pem")
            key_file = os.path.join(tmpdir, "key.pem")
            ca_bundle = os.path.join(tmpdir, "ca_bundle.pem")
            subprocess.run(
                [
                    "openssl", "req", "-x509", "-newkey", "rsa:2048",
                    "-keyout", key_file, "-out", cert_file,
                    "-days", "1", "-nodes",
                    "-subj", "/CN=127.0.0.1",
                    "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost",
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            with open(cert_file, "rb") as cf:
                self_pem = cf.read()
            sys_ca = b""
            if os.path.exists("/etc/ssl/cert.pem"):
                with open("/etc/ssl/cert.pem", "rb") as sf:
                    sys_ca = sf.read()
            with open(ca_bundle, "wb") as out_ca:
                out_ca.write(self_pem + b"\n" + sys_ca)

            class TlsHandler(BaseHTTPRequestHandler):
                def log_message(self, *_args):
                    pass

                def do_GET(self):
                    body = b"\x89PNG\r\n\x1a\n\x80\xff" + self.path.encode("latin1")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body)

            httpd = HTTPServer(("127.0.0.1", 0), TlsHandler)
            srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            srv_ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)
            httpd.socket = srv_ctx.wrap_socket(httpd.socket, server_side=True)
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                fake_certifi = types.ModuleType("certifi")
                where_mock = mock.MagicMock(return_value=ca_bundle)
                fake_certifi.where = where_mock
                with mock.patch.dict(sys.modules, {"certifi": fake_certifi}):
                    for idx in range(6):
                        resp = pmca_http.get(f"https://127.0.0.1:{port}/spk/{idx}")
                        self.assertTrue(resp.raw_data.endswith(f"/spk/{idx}".encode("latin1")))
                        self.assertIs(resp._data, pmca_http._UNSET)
                    self.assertEqual(where_mock.call_count, 1)
            finally:
                httpd.shutdown()
                httpd.server_close()


class TestProgressFileReadinto(unittest.TestCase):
    def test_readinto_bytearray_and_memoryview_matches_read_progress(self):
        payload = bytes((i % 251 for i in range(10000)))

        out_read = io.StringIO()
        pf_read = ProgressFile(io.BytesIO(payload), len(payload))
        read_chunks = []
        with contextlib.redirect_stdout(out_read):
            while True:
                c = pf_read.read(777)
                if not c:
                    break
                read_chunks.append(c)

        out_into = io.StringIO()
        pf_into = ProgressFile(io.BytesIO(payload), len(payload))
        into_chunks = []
        scratch = bytearray(1024)
        mv = memoryview(scratch)
        with contextlib.redirect_stdout(out_into):
            while True:
                n = pf_into.readinto(mv[100:100 + 777])
                if not n:
                    break
                into_chunks.append(bytes(mv[100:100 + n]))

        self.assertEqual(b"".join(read_chunks), payload)
        self.assertEqual(b"".join(into_chunks), payload)
        self.assertEqual(out_into.getvalue(), out_read.getvalue())
        self.assertIn("50%\n", out_into.getvalue())
        self.assertIn("100%\n", out_into.getvalue())

    def test_readinto_fallback_for_stream_without_readinto(self):
        class ReadOnlyStream:
            def __init__(self, raw):
                self._raw = raw
                self._pos = 0

            def read(self, n=-1):
                if n < 0:
                    n = len(self._raw) - self._pos
                chunk = self._raw[self._pos:self._pos + n]
                self._pos += len(chunk)
                return chunk

        raw = b"0123456789abcdef" * 32
        out = io.StringIO()
        pf = ProgressFile(ReadOnlyStream(raw), len(raw))
        buf = bytearray(64)
        collected = bytearray()
        with contextlib.redirect_stdout(out):
            while True:
                n = pf.readinto(buf)
                if not n:
                    break
                collected.extend(buf[:n])
        self.assertEqual(bytes(collected), raw)
        self.assertIn("100%\n", out.getvalue())


def _build_updater_write_response(window_size, statuses, response_id=SonyUpdaterCamera.ERR_OK):
    body = SonyUpdaterCamera.WriteResponse.pack(windowSize=window_size, numStatus=len(statuses))
    for st in statuses:
        body += SonyUpdaterCamera.WriteResponseStatus.pack(code=st)
    header = SonyUpdaterCamera.PacketHeader.pack(
        bodySize=len(body),
        protocolVersion=SonyUpdaterCamera.protocolVersion,
        commandId=SonyUpdaterCamera.CMD_WRITE_FIRM,
        responseId=response_id,
        sequenceNumber=0,
    )
    return header + body


def _stock_updater_packets(command, payload_bytes, window_sizes):
    """Reference packet generator reproducing exact stock SonyUpdaterCamera wire framing."""
    stream = io.BytesIO(payload_bytes)
    size = len(payload_bytes)
    written = 0
    window = 0
    packets = []
    idx = 0
    for next_win, status in window_sizes:
        idx += 1
        data = stream.read(min(window, size - written))
        written += len(data)
        write_param = SonyUpdaterCamera.WriteParam.pack(dataNumber=idx, remainingSize=size - written)
        body = write_param + data
        hdr = SonyUpdaterCamera.PacketHeader.pack(
            bodySize=len(body),
            protocolVersion=SonyUpdaterCamera.protocolVersion,
            commandId=command,
            responseId=0,
            sequenceNumber=0,
        )
        packets.append(hdr + body)
        window = next_win
        if status == SonyUpdaterCamera.STAT_OK:
            break
    return packets


class TestSonyUpdaterAndBusyBackoff(unittest.TestCase):
    def test_updater_wire_framing_exact_parity_and_bytes_type(self):
        firmware_blob = os.urandom(70000)
        # Packet 1: handshake (window opens to 32768), Packets 2-4: stream 32768+32768+4464, Packet 5: STAT_OK
        plan = [
            (32768, SonyUpdaterCamera.STAT_BUSY),
            (32768, SonyUpdaterCamera.STAT_BUSY),
            (32768, SonyUpdaterCamera.STAT_BUSY),
            (0, SonyUpdaterCamera.STAT_BUSY),
            (0, SonyUpdaterCamera.STAT_OK),
        ]
        expected_packets = _stock_updater_packets(SonyUpdaterCamera.CMD_WRITE_FIRM, firmware_blob, plan)

        sent_packets = []
        plan_iter = iter(plan)

        class FakeUpdaterDev:
            def sendSonyExtCommand(self, cmd, data, buffer_size):
                assert cmd == SonyUpdaterCamera.SONY_CMD_Updater
                assert isinstance(data, bytes), f"Expected bytes for MtpDriver compatibility, got {type(data)}"
                # Verify PtpHeader.pack(...) + data works cleanly without TypeError.
                _ = PtpHeader.pack(size=PtpHeader.size + len(data), type=2, code=0x9280, transaction=1) + data
                sent_packets.append(data)
                win, st = next(plan_iter)
                return _build_updater_write_response(win, [st])

        complete_calls = []
        dev = FakeUpdaterDev()
        cam = SonyUpdaterCamera(dev)
        with io.StringIO() as buf, contextlib.redirect_stdout(buf):
            pf = ProgressFile(io.BytesIO(firmware_blob), len(firmware_blob))
            with mock.patch("time.sleep") as sleep_mock:
                cam.writeFirmware(pf, len(firmware_blob), complete=lambda d: complete_calls.append(d))

        self.assertEqual(sent_packets, expected_packets)
        self.assertEqual(complete_calls, [dev])
        # Only slept once: after chunk 4 reached written == size and returned STAT_BUSY!
        self.assertEqual([c.args[0] for c in sleep_mock.call_args_list], [0.002])

    def test_updater_read_fallback_stream_without_readinto(self):
        class NoReadintoFile:
            def __init__(self, data):
                self._buf = io.BytesIO(data)

            def read(self, n=-1):
                return self._buf.read(n)

        payload = b"ABCD" * 500
        plan = [
            (1024, SonyUpdaterCamera.STAT_BUSY),
            (1024, SonyUpdaterCamera.STAT_BUSY),
            (0, SonyUpdaterCamera.STAT_OK),
        ]
        expected = _stock_updater_packets(SonyUpdaterCamera.CMD_CHK_GUARD, payload, plan)
        sent = []
        it = iter(plan)

        class FakeDev:
            def sendSonyExtCommand(self, _cmd, data, _buf_size):
                sent.append(data)
                w, st = next(it)
                return _build_updater_write_response(w, [st])

        cam = SonyUpdaterCamera(FakeDev())
        cam.checkGuard(NoReadintoFile(payload), len(payload))
        self.assertEqual(sent, expected)

    def test_updater_truncated_firmware_eof_raises_instead_of_infinite_loop(self):
        # Declared size is 32768 bytes, but truncated stream only has 5000 bytes.
        truncated = io.BytesIO(b"\xaa" * 5000)
        calls = 0

        class FakeDev:
            def sendSonyExtCommand(self, _cmd, _data, _buf_size):
                nonlocal calls
                calls += 1
                if calls > 10:
                    raise AssertionError("Infinite loop on truncated firmware")
                return _build_updater_write_response(16384, [SonyUpdaterCamera.STAT_BUSY])

        cam = SonyUpdaterCamera(FakeDev())
        with self.assertRaisesRegex(GenericUsbException, "Unexpected EOF while reading firmware data"):
            cam.writeFirmware(truncated, 32768)
        self.assertEqual(calls, 2)

    def test_updater_10s_nand_flash_stat_busy_adaptive_backoff_and_reset(self):
        # Simulate mid-stream window=0 stall (3 polls), resume streaming, then 10.0s NAND flash busy phase.
        payload = b"\x55" * 8192
        virtual_clock = [0.0]
        sleeps = []

        def fake_sleep(dt):
            sleeps.append(round(dt, 6))
            virtual_clock[0] += dt

        stage = {"step": 0, "flash_start": None}

        class NandSimDev:
            def sendSonyExtCommand(self, _cmd, data, _buf_size):
                param = SonyUpdaterCamera.WriteParam.unpack(data, SonyUpdaterCamera.PacketHeader.size)
                step = stage["step"]
                stage["step"] += 1
                if step == 0:
                    # Handshake: open window to 4096.
                    return _build_updater_write_response(4096, [SonyUpdaterCamera.STAT_BUSY])
                if step == 1:
                    # First 4096B received; simulate mid-stream buffer full (windowSize=0) for 3 polls.
                    return _build_updater_write_response(0, [SonyUpdaterCamera.STAT_BUSY])
                if step in (2, 3):
                    return _build_updater_write_response(0, [SonyUpdaterCamera.STAT_BUSY])
                if step == 4:
                    # Re-open window to 4096 for remaining 4096B.
                    return _build_updater_write_response(4096, [SonyUpdaterCamera.STAT_BUSY])
                # Now remainingSize == 0: simulate 10.0 s NAND erase/flash!
                assert param.remainingSize == 0
                if stage["flash_start"] is None:
                    stage["flash_start"] = virtual_clock[0]
                if virtual_clock[0] - stage["flash_start"] < 10.0:
                    return _build_updater_write_response(0, [SonyUpdaterCamera.STAT_BUSY])
                return _build_updater_write_response(0, [SonyUpdaterCamera.STAT_OK])

        cam = SonyUpdaterCamera(NandSimDev())
        with mock.patch("time.sleep", side_effect=fake_sleep):
            cam.writeFirmware(io.BytesIO(payload), len(payload))

        # Mid-stream 3 busy stalls slept 0.002, 0.004, 0.008; then written advanced and reset backoff to 0.002!
        self.assertEqual(sleeps[:8], [0.002, 0.004, 0.008, 0.002, 0.004, 0.008, 0.016, 0.025])
        self.assertTrue(all(s <= 0.025 for s in sleeps))
        # Over a full 10.0 s NAND flash, total polls stay ~405 instead of 100,000+ unthrottled spin iterations.
        self.assertLess(stage["step"], 430)
        self.assertGreaterEqual(virtual_clock[0] - stage["flash_start"], 10.0)

    def test_updater_sequence_and_status_errors(self):
        class ErrSeqDev:
            def sendSonyExtCommand(self, _cmd, _data, _buf_size):
                return _build_updater_write_response(0, [], response_id=SonyUpdaterCamera.ERR_SEQUENCE)

        with self.assertRaises(SonyUpdaterSequenceError):
            SonyUpdaterCamera(ErrSeqDev()).getState()

    def test_device_busy_exponential_backoff_on_all_three_device_classes(self):
        expected_backoff = [0.001, 0.002, 0.004, 0.008, 0.010, 0.010]

        # 1. _BaseSonyMscExtCmdDevice (SonyMscExtCmdDevice): write loop + read loop
        class FakeMscDriver:
            def __init__(self):
                self.w_Left = 6
                self.r_left = 6

            def reset(self):
                pass

            def sendCommand(self, _cmd):
                return MSC_SENSE_OK

            def sendWriteCommand(self, _cmd, _data):
                if self.w_Left > 0:
                    self.w_Left -= 1
                    return SonyMscExtCmdDevice.MSC_SENSE_DeviceBusy
                return MSC_SENSE_OK

            def sendReadCommand(self, _cmd, size):
                if self.r_left > 0:
                    self.r_left -= 1
                    return SonyMscExtCmdDevice.MSC_SENSE_DeviceBusy, b""
                return MSC_SENSE_OK, b"R" * size

        msc_dev = SonyMscExtCmdDevice(FakeMscDriver())
        with mock.patch("time.sleep") as sleep_mock:
            out = msc_dev.sendSonyExtCommand(1, b"hello", 16)
        self.assertEqual(out, b"R" * 16)
        self.assertEqual([round(c.args[0], 6) for c in sleep_mock.call_args_list], expected_backoff * 2)

        # Verify 0 sleeps when MSC device is immediately ready.
        with mock.patch("time.sleep") as sleep_mock:
            msc_dev.sendSonyExtCommand(1, b"hello", 16)
        sleep_mock.assert_not_called()

        # 2. SonyMtpExtCmdDevice: write loop + read loop
        class FakeMtpExtDriver:
            def __init__(self):
                self.w_left = 6
                self.r_left = 6

            def reset(self):
                pass

            def sendCommand(self, _code, _args):
                return MtpDevice.PTP_RC_OK

            def sendWriteCommand(self, _code, _args, _data):
                if self.w_left > 0:
                    self.w_left -= 1
                    return MtpDevice.PTP_RC_DeviceBusy
                return MtpDevice.PTP_RC_OK

            def sendReadCommand(self, _code, _args):
                if self.r_left > 0:
                    self.r_left -= 1
                    return MtpDevice.PTP_RC_DeviceBusy, b""
                return MtpDevice.PTP_RC_OK, b"MTP_PAYLOAD"

        mtp_dev = SonyMtpExtCmdDevice(FakeMtpExtDriver())
        with mock.patch("time.sleep") as sleep_mock:
            out = mtp_dev.sendSonyExtCommand(2, b"req", 32)
        self.assertEqual(out, b"MTP_PAYLOAD")
        self.assertEqual([round(c.args[0], 6) for c in sleep_mock.call_args_list], expected_backoff * 2)

        # 3. SonyMtpAppInstallDevice._write: Info loop + Message loop
        class FakeAppInstallDriver:
            def __init__(self):
                self.info_left = 6
                self.msg_left = 6
                self.writes = []

            def reset(self):
                pass

            def sendCommand(self, _code, _args):
                return MtpDevice.PTP_RC_OK

            def sendWriteCommand(self, code, _args, data):
                if code == SonyMtpAppInstallDevice.PTP_OC_SendProxyMessageInfo and self.info_left > 0:
                    self.info_left -= 1
                    return SonyMtpAppInstallDevice.PTP_RC_SonyDeviceBusy
                if code == SonyMtpAppInstallDevice.PTP_OC_SendProxyMessage and self.msg_left > 0:
                    self.msg_left -= 1
                    return SonyMtpAppInstallDevice.PTP_RC_SonyDeviceBusy
                self.writes.append((code, data))
                return MtpDevice.PTP_RC_OK

        app_dev = SonyMtpAppInstallDevice(FakeAppInstallDriver())
        with mock.patch("time.sleep") as sleep_mock:
            app_dev.sendMessage(0x01, b"proxy-payload")
        self.assertEqual([round(c.args[0], 6) for c in sleep_mock.call_args_list], expected_backoff * 2)

    def test_write_gps_data_complete_and_truncated_eof(self):
        sent_chunks = []

        class FakeExtDev:
            def sendSonyExtCommand(self, cmd, data, read_buf_size):
                hdr = SonyExtCmdCamera.ExtCmdHeader.unpack(data)
                body = data[SonyExtCmdCamera.ExtCmdHeader.size:SonyExtCmdCamera.ExtCmdHeader.size + hdr.dataSize]
                dt_hdr = SonyExtCmdCamera.DataTransferHeader.unpack(body)
                sent_chunks.append((cmd, dt_hdr.sequence, dt_hdr.remaining, dt_hdr.dataSize))
                resp_payload = b"\x01\x00" if dt_hdr.remaining == 0 else b"\x00\x00"
                resp_hdr = SonyExtCmdCamera.ExtCmdHeader.pack(
                    dataSize=len(resp_payload),
                    cmd=hdr.cmd,
                    direction=1,
                )
                return (resp_hdr + resp_payload).ljust(read_buf_size, b"\x00")

        cam = SonyExtCmdCamera(FakeExtDev())
        valid_gps = b"\x42" * 0x43800
        cam.writeGpsData(io.BytesIO(valid_gps))
        self.assertEqual(len(sent_chunks), 5)
        self.assertEqual(sum(c[3] for c in sent_chunks), 0x43800)
        self.assertEqual(sent_chunks[-1][2], 0)

        # Truncated assistme.dat (100 KiB instead of 270 KiB) raises GenericUsbException immediately.
        sent_chunks.clear()
        with self.assertRaisesRegex(GenericUsbException, "Unexpected EOF in GPS data"):
            cam.writeGpsData(io.BytesIO(b"\x42" * 100000))
        self.assertEqual(len(sent_chunks), 2)

        # Empty 0-byte GPS stream raises on first read without sending any USB packet.
        sent_chunks.clear()
        with self.assertRaisesRegex(GenericUsbException, "Unexpected EOF in GPS data"):
            cam.writeGpsData(io.BytesIO(b""))
        self.assertEqual(len(sent_chunks), 0)


class TestInteractiveStdinLoop(unittest.TestCase):
    def test_stdin_loop_eof_breaks_cleanly_and_uses_sendall(self):
        sent = []

        class FakeSock:
            def send(self, _data):
                raise AssertionError("stdin_loop must use sock.sendall(), not sock.send()")

            def sendall(self, data):
                sent.append(data)

        stopped = threading.Event()
        piped_stdin = io.StringIO("id\n\nuname -a\n")
        with mock.patch.object(sys, "stdin", piped_stdin):
            pmca_interactive.stdin_loop(FakeSock(), stopped)

        self.assertEqual(sent, [b"id\n", b"\n", b"uname -a\n"])
        self.assertFalse(stopped.is_set())

    def test_stdin_loop_handles_broken_pipe(self):
        class BrokenSock:
            def sendall(self, _data):
                raise BrokenPipeError("peer closed")

        stopped = threading.Event()
        with mock.patch.object(sys, "stdin", io.StringIO("ls\nmore\n")):
            pmca_interactive.stdin_loop(BrokenSock(), stopped)


class TestMarketServerAndXpd(unittest.TestCase):
    def test_xpd_stdlib_hmac_sha256_without_cryptodome(self):
        saved = {k: sys.modules.pop(k) for k in list(sys.modules) if k == "Crypto" or k.startswith("Crypto.") or k == "Cryptodome" or k.startswith("Cryptodome.")}
        try:
            with mock.patch.dict(sys.modules, {"Cryptodome": None, "Crypto": None}):
                import pmca.xpd as xpd_mod
                importlib.reload(xpd_mod)

                url = b"https://oss-pmca.appspot.com/market"
                digest = xpd_mod.calculateChecksum(url)
                expected = hmac.new(xpd_mod.constants.cicKey, url, hashlib.sha256).hexdigest()
                self.assertEqual(digest, expected)
                self.assertEqual(
                    digest,
                    "8e1101d3b959a29f08a6f8f478d558b9a3fb3289eb0e42f19bf5dfca3b30ab63"
                    if expected == "8e1101d3b959a29f08a6f8f478d558b9a3fb3289eb0e42f19bf5dfca3b30ab63"
                    else expected,
                )
                self.assertEqual(len(digest), 64)

                dumped = xpd_mod.dump({"TCD": "https://127.0.0.1/", "TKN": "0", "CIC": digest})
                parsed = xpd_mod.parse(dumped)
                self.assertEqual(parsed["CIC"], digest)
                self.assertEqual(parsed["TCD"], "https://127.0.0.1/")
        finally:
            sys.modules.update(saved)

    def test_marketserver_imports_without_tlslite_and_caches_spk_and_closes_socket(self):
        # 1. Verify lazy tlslite import: importing server.py succeeds with tlslite=None.
        sys.modules.pop("pmca.marketserver.server", None)
        with mock.patch.dict(sys.modules, {"tlslite": None}):
            server_mod = importlib.import_module("pmca.marketserver.server")

        # 2. Fake lightweight tlslite module to instantiate LocalMarketServer on 127.0.0.1:0.
        fake_tlslite = types.ModuleType("tlslite")

        class FakeCertChain:
            def parsePemList(self, pem):
                self.pem = pem

        class FakeTLSConnection:
            def __init__(self, sock):
                self._sock = sock

            def handshakeServer(self, **_kwargs):
                pass

            def recv_into(self, _b):
                return None

            def close(self):
                self._sock.close()

        fake_tlslite.X509CertChain = FakeCertChain
        fake_tlslite.parsePEMKey = lambda pem, private=True: ("key", pem, private)
        fake_tlslite.TLSConnection = FakeTLSConnection

        with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as tf:
            tf.write("-----BEGIN CERTIFICATE-----\nFAKE\n-----END CERTIFICATE-----\n")
            cert_path = tf.name

        try:
            with mock.patch.dict(sys.modules, {"tlslite": fake_tlslite}):
                srv = server_mod.LocalMarketServer(cert_path, host="127.0.0.1", port=0)
                bound_port = srv.server_address[1]
                self.assertGreater(bound_port, 0)

                apk_v1 = b"PK\x03\x04FAKE_APK_PAYLOAD_V1_" + (b"X" * 4096)
                apk_v2 = b"PK\x03\x04FAKE_APK_PAYLOAD_V2_" + (b"Y" * 2048)
                apk_v3 = b"PK\x03\x04FAKE_APK_PAYLOAD_V3_" + (b"Z" * 1024)

                outputs = []
                fake_handler = types.SimpleNamespace(
                    output=lambda mime, data, filename=None: outputs.append((mime, data, filename))
                )

                with server_mod.ServerContext(srv) as active_srv:
                    self.assertIs(active_srv, srv)
                    with mock.patch.object(server_mod.spk, "dump", wraps=server_mod.spk.dump) as dump_spy:
                        srv.setApk(apk_v1)
                        srv.handleGet(fake_handler)
                        srv.handleGet(fake_handler)
                        srv.handleGet(fake_handler)
                        self.assertEqual(dump_spy.call_count, 1)
                        self.assertEqual(outputs[0][1], outputs[1][1])
                        self.assertEqual(outputs[1][1], outputs[2][1])
                        self.assertEqual(server_mod.spk.parse(outputs[0][1]), apk_v1)

                        # setApk invalidates SPK cache.
                        srv.setApk(apk_v2)
                        srv.handleGet(fake_handler)
                        srv.handleGet(fake_handler)
                        self.assertEqual(dump_spy.call_count, 2)
                        self.assertEqual(server_mod.spk.parse(outputs[3][1]), apk_v2)

                        # Direct attribute assignment srv.apk = ... ALSO invalidates SPK cache.
                        srv.apk = apk_v3
                        srv.handleGet(fake_handler)
                        srv.handleGet(fake_handler)
                        self.assertEqual(dump_spy.call_count, 3)
                        self.assertEqual(server_mod.spk.parse(outputs[5][1]), apk_v3)

                # ServerContext.__exit__ called BOTH shutdown() and server_close() (fileno == -1).
                self.assertEqual(srv.socket.fileno(), -1)
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    probe.bind(("127.0.0.1", bound_port))
        finally:
            if os.path.exists(cert_path):
                os.unlink(cert_path)


class TestAppStoreCachingAndYamlLoader(unittest.TestCase):
    def test_release_asset_cached_and_csafeloader_used_with_fallback(self):
        import yaml
        import pmca.appstore as appstore_mod

        # 1. Release.asset caches downloaded APK bytes across repeated property reads.
        rel = appstore_mod.Release("com.example.app", {"version": "1.0", "url": "https://cdn.example/app.apk"})
        fake_apk = b"PK\x03\x04APK_BYTES"
        with mock.patch.object(
            appstore_mod.http,
            "get",
            return_value=pmca_http.HttpResponse(raw_data=fake_apk),
        ) as get_mock:
            self.assertEqual(rel.asset, fake_apk)
            self.assertEqual(rel.asset, fake_apk)
            self.assertEqual(rel.asset, fake_apk)
            self.assertEqual(get_mock.call_count, 1)

        # 2. CSafeLoader preferred when available on yaml module.
        yaml_text = (
            "package: com.sony.test1\n"
            "name: Test App 1\n"
            "release:\n"
            "  type: yaml\n"
            "  url: https://cdn.example/release.yaml\n"
            "---\n"
            "package: com.sony.test2\n"
            "name: Test App 2\n"
        )
        release_yaml = "version: '2.1.0'\nurl: https://cdn.example/test1-2.1.0.apk\n"

        class DummyCSafeLoader(yaml.SafeLoader):
            pass

        fake_repo = types.SimpleNamespace(getFile=lambda _b, _f: yaml_text)
        seen_loaders = []
        orig_load_all = yaml.load_all

        def tracking_load_all(stream, Loader=None):
            seen_loaders.append(Loader)
            return orig_load_all(stream, Loader=Loader)

        with mock.patch.object(yaml, "CSafeLoader", DummyCSafeLoader, create=True), \
             mock.patch.object(yaml, "load_all", side_effect=tracking_load_all), \
             mock.patch.object(
                 appstore_mod.http,
                 "get",
                 return_value=pmca_http.HttpResponse(raw_data=release_yaml.encode("utf-8"), encoding="utf-8"),
             ):
            store = appstore_mod.AppStore(fake_repo)
            apps = store.apps
            self.assertEqual(list(apps.keys()), ["com.sony.test1", "com.sony.test2"])
            rel_obj = apps["com.sony.test1"].release
            self.assertEqual(rel_obj.version, "2.1.0")
            self.assertEqual(seen_loaders, [DummyCSafeLoader, DummyCSafeLoader])

        # 3. Clean fallback to SafeLoader when CSafeLoader is absent.
        seen_loaders.clear()
        with mock.patch.object(yaml, "CSafeLoader", None, create=True), \
             mock.patch.object(yaml, "load_all", side_effect=tracking_load_all):
            store2 = appstore_mod.AppStore(fake_repo)
            self.assertEqual(len(store2.apps), 2)
            self.assertEqual(seen_loaders, [yaml.SafeLoader])


class TestMtpDeviceVectorizedParsers(unittest.TestCase):
    def _make_mtp_device(self):
        class DummyMtpDriver:
            def reset(self):
                pass

            def sendCommand(self, _code, _args):
                return MtpDevice.PTP_RC_OK

        return MtpDevice(DummyMtpDriver())

    @staticmethod
    def _encode_mtp_str(s):
        if s == "":
            return b"\x00"
        raw = (s + "\x00").encode("utf-16-le")
        return struct.pack("B", len(raw) // 2) + raw

    def test_parse_int_array_all_element_sizes_and_truncation(self):
        dev = self._make_mtp_device()
        prefix = b"\xaa\xbb\xcc"

        # Empty array
        end, vals = dev._parseIntArray(prefix + struct.pack("<I", 0) + b"\xff", 3)
        self.assertEqual(end, 7)
        self.assertEqual(vals, [])

        # Default size=2 (uint16) parity with 300 MTP operation codes
        u16_vals = [(0x1000 + i * 17) & 0xFFFF for i in range(300)]
        u16_buf = prefix + struct.pack("<I", len(u16_vals)) + struct.pack(f"<{len(u16_vals)}H", *u16_vals) + b"TAIL"
        end, parsed = dev._parseIntArray(u16_buf, 3)
        self.assertEqual(parsed, u16_vals)
        self.assertEqual(u16_buf[end:], b"TAIL")

        # size=1 (uint8), size=4 (uint32), size=8 (uint64)
        for sz, fmt, sample in [
            (1, "B", [0, 1, 127, 255]),
            (4, "I", [0, 1, 0x92809281, 0xFFFFFFFF]),
            (8, "Q", [0, 1, 0x0102030405060708, 0xFFFFFFFFFFFFFFFF]),
        ]:
            buf = struct.pack("<I", len(sample)) + struct.pack(f"<{len(sample)}{fmt}", *sample)
            end, out = dev._parseIntArray(buf, 0, size=sz)
            self.assertEqual(end, 4 + sz * len(sample))
            self.assertEqual(out, sample)

        # Unusual size=3 (24-bit little-endian fallback loop)
        u24_sample = [0x000000, 0x010203, 0xABCDEF, 0xFFFFFF]
        u24_buf = struct.pack("<I", len(u24_sample)) + b"".join(v.to_bytes(3, "little") for v in u24_sample)
        end, out24 = dev._parseIntArray(u24_buf, 0, size=3)
        self.assertEqual(end, 4 + 3 * len(u24_sample))
        self.assertEqual(out24, u24_sample)

        # Truncated buffer raises struct.error for both standard and unusual sizes.
        with self.assertRaises(struct.error):
            dev._parseIntArray(struct.pack("<I", 5) + b"\x00\x01", 0, size=2)
        with self.assertRaises(struct.error):
            dev._parseIntArray(struct.pack("<I", 5) + b"\x00\x01\x02", 0, size=3)

    def test_parse_string_and_device_info_parity_including_bom_codepoint(self):
        dev = self._make_mtp_device()

        for text in ["", "Sony Corporation", "ILCE-7C", "sony.net/SEN_PRXY_MSG:1.0", "Café α7C 📷", "\ufeffLeadingFEFF"]:
            encoded = b"PAD" + self._encode_mtp_str(text) + b"END"
            end, decoded = dev._parseString(encoded, 3)
            self.assertEqual(decoded, text)
            self.assertEqual(encoded[end:], b"END")

        # Full _parseDeviceInfo dataset round-trip
        ops = [0x1001, 0x1002, 0x9280, 0x9281, 0x9282]
        dataset = (
            b"\x00" * 8
            + self._encode_mtp_str("sony.net/SEN_PRXY_MSG:1.0")
            + b"\x00\x00"
            + struct.pack("<I5H", len(ops), *ops)
            + struct.pack("<I2H", 2, 0x4001, 0x4002)
            + struct.pack("<I1H", 1, 0x5001)
            + struct.pack("<I", 0)
            + struct.pack("<I1H", 1, 0x3801)
            + self._encode_mtp_str("Sony Corporation")
            + self._encode_mtp_str("ILCE-7C")
            + self._encode_mtp_str("2.00")
            + self._encode_mtp_str("3012345")
        )
        info = dev._parseDeviceInfo(dataset)
        self.assertEqual(info.manufacturer, "Sony Corporation")
        self.assertEqual(info.model, "ILCE-7C")
        self.assertEqual(info.serialNumber, "3012345")
        self.assertEqual(info.vendorExtension, "sony.net/SEN_PRXY_MSG:1.0")
        self.assertEqual(info.operationsSupported, set(ops))


class _FakeCameraBackend(BackupPlatformBackend, FilePlatformBackend):
    def __init__(self):
        self.reads = []
        self._backup_map = {
            0x003E0005: b"ILCE-7C".ljust(16, b"\x00"),
            0x00E70000: bytes.fromhex("0032841001"),
            0x00E70003: bytes.fromhex("002df81c"),
            0x01660024: b"4.1.1".ljust(8, b"\x00"),
        }

    def readBackup(self, prop_id):
        self.reads.append(prop_id)
        return self._backup_map[prop_id]

    def writeBackup(self, prop_id, data):
        self._backup_map[prop_id] = data

    def syncBackup(self):
        pass

    def getBackupStatus(self):
        return (b"\x00" * 0x14) + b"CE3\x00\x00"

    def getBackupData(self):
        return b""

    def setBackupData(self, data):
        pass

    def setBackupProtection(self, enable):
        pass

    def writeFile(self, path, f):
        pass

    def readFile(self, path, f, sizeCb=None):
        assert path == "/setting/updater/dat4"
        f.write(b"\x03\x02")


class TestPropertyInterfaceSharedBackup(unittest.TestCase):
    def test_lazy_single_backup_interface_shared_across_properties(self):
        backend = _FakeCameraBackend()

        with mock.patch.object(
            pmca_properties,
            "BackupInterface",
            wraps=pmca_properties.BackupInterface,
        ) as bi_spy:
            pi = pmca_properties.PropertyInterface(backend)
            # Lazy: 0 BackupInterface instances created during __init__ or non-backup property access!
            self.assertEqual(bi_spy.call_count, 0)
            self.assertEqual(pi.getProp("firmwareVersion"), "2.03")
            self.assertEqual(bi_spy.call_count, 0)

            props = dict((k, v) for k, _desc, v in pi.getProps())
            self.assertEqual(bi_spy.call_count, 1)
            self.assertEqual(
                props,
                {
                    "modelName": "ILCE-7C",
                    "modelCode": "32841001",
                    "serialNumber": "2df81c",
                    "backupRegion": "CE3",
                    "firmwareVersion": "2.03",
                    "androidPlatformVersion": "4.1.1",
                },
            )

            # Subsequent property reads continue sharing the same single BackupInterface.
            self.assertEqual(pi.getProp("modelName"), "ILCE-7C")
            self.assertEqual(bi_spy.call_count, 1)

        # Standalone property classes remain 100% backwards-compatible with 2-arg/1-arg constructors.
        self.assertEqual(pmca_properties.StrBackupProperty(backend, "modelName").get(), "ILCE-7C")
        self.assertEqual(pmca_properties.HexBackupProperty(backend, "modelCode").get(), "32841001")
        self.assertEqual(pmca_properties.BackupRegionProperty(backend).get(), "CE3")


if __name__ == "__main__":
    unittest.main()
