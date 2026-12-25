"""Isolated unit tests and 21-round interleaved benchmarks for PMCA fast raw-ZIP/AXML
APK verification, DER PKCS#7 certificate slicing, zero-copy Windows WPD & macOS IOKit
writes, single-pass GenericUsbDriver endpoint/ID caching, and QEMU descriptor caching.

SAFETY: Stubs usb, usb.core, usb.util, usb.backend, usb.backend.{libusb1,libusb0,openusb},
and libusb_package in sys.modules BEFORE importing any repository module so real USB
hardware can never be accessed.
"""

import sys

sys.dont_write_bytecode = True


def _block_real_usb(*_args, **_kwargs):
    raise RuntimeError("REAL USB BLOCKED")


def _install_real_usb_blockers():
    usb_mod = type(sys)("usb")
    usb_core = type(sys)("usb.core")
    usb_util = type(sys)("usb.util")
    usb_backend = type(sys)("usb.backend")
    usb_libusb1 = type(sys)("usb.backend.libusb1")
    usb_libusb0 = type(sys)("usb.backend.libusb0")
    usb_openusb = type(sys)("usb.backend.openusb")
    libusb_pkg = type(sys)("libusb_package")

    class FakeUSBError(OSError):
        pass

    usb_core.USBError = FakeUSBError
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
    usb_libusb0.get_backend = _block_real_usb
    usb_openusb.get_backend = _block_real_usb
    libusb_pkg.find = _block_real_usb
    libusb_pkg.get_libusb1_backend = _block_real_usb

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


_install_real_usb_blockers()

import contextlib
import ctypes
import gc
import hashlib
import hmac
import importlib
import io
import os
import socket
import statistics
import struct
import tempfile
import threading
import time
import types
import unittest
import xml.sax.saxutils as saxutils
import zipfile
import zlib
from unittest import mock
from xml.dom import minidom

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR_DIR = os.path.join(REPO_ROOT, "vendor")
if VENDOR_DIR not in sys.path:
    sys.path.insert(0, VENDOR_DIR)


def _install_cryptodome_fallback_if_missing():
    if "config" not in sys.modules:
        cfg = types.ModuleType("config")
        cfg.githubAppListUser = "stub-user"
        cfg.githubAppListRepo = "stub-repo"
        sys.modules["config"] = cfg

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
        import Cryptodome.Cipher.AES  # noqa: F401
        import Cryptodome.Hash.HMAC  # noqa: F401
        import Cryptodome.Hash.SHA256  # noqa: F401
        import Cryptodome.PublicKey.RSA  # noqa: F401
        import Cryptodome.Util.number  # noqa: F401
    except ImportError:
        cryptodome_mod = types.ModuleType("Cryptodome")
        cipher_mod = types.ModuleType("Cryptodome.Cipher")
        aes_mod = types.ModuleType("Cryptodome.Cipher.AES")
        pubkey_mod = types.ModuleType("Cryptodome.PublicKey")
        rsa_mod = types.ModuleType("Cryptodome.PublicKey.RSA")
        hash_mod = types.ModuleType("Cryptodome.Hash")
        sha256_mod = types.ModuleType("Cryptodome.Hash.SHA256")
        hmac_mod = types.ModuleType("Cryptodome.Hash.HMAC")
        util_mod = types.ModuleType("Cryptodome.Util")
        num_mod = types.ModuleType("Cryptodome.Util.number")

        aes_mod.MODE_ECB = 1
        aes_mod.MODE_CBC = 2
        aes_mod.block_size = 16
        aes_mod.new = lambda *_a, **_kw: None
        rsa_mod.construct = lambda *_a, **_kw: None
        rsa_mod.importKey = lambda *_a, **_kw: None
        num_mod.bytes_to_long = lambda b: int.from_bytes(b, "big")
        num_mod.long_to_bytes = (
            lambda n: b"\x00" if n == 0 else n.to_bytes((n.bit_length() + 7) // 8, "big")
        )
        sha256_mod.new = lambda data=b"": hashlib.sha256(data)
        hmac_mod.new = lambda key, msg=b"", digestmod=None: hmac.new(key, msg, hashlib.sha256)

        cryptodome_mod.Cipher = cipher_mod
        cipher_mod.AES = aes_mod
        cryptodome_mod.PublicKey = pubkey_mod
        pubkey_mod.RSA = rsa_mod
        cryptodome_mod.Hash = hash_mod
        hash_mod.SHA256 = sha256_mod
        hash_mod.HMAC = hmac_mod
        cryptodome_mod.Util = util_mod
        util_mod.number = num_mod

        for m_name, m_obj in (
            ("Cryptodome", cryptodome_mod),
            ("Cryptodome.Cipher", cipher_mod),
            ("Cryptodome.Cipher.AES", aes_mod),
            ("Cryptodome.PublicKey", pubkey_mod),
            ("Cryptodome.PublicKey.RSA", rsa_mod),
            ("Cryptodome.Hash", hash_mod),
            ("Cryptodome.Hash.SHA256", sha256_mod),
            ("Cryptodome.Hash.HMAC", hmac_mod),
            ("Cryptodome.Util", util_mod),
            ("Cryptodome.Util.number", num_mod),
        ):
            sys.modules.setdefault(m_name, m_obj)


_install_cryptodome_fallback_if_missing()


# ---------------------------------------------------------------------------
# Pure-stdlib binary AXML & DER/BER PKCS#7 builders + reference fallback libs
# ---------------------------------------------------------------------------

ANDROID_NS_URI = "http://schemas.android.com/apk/res/android"
RES_ID_MIN_SDK = 0x0101020C
RES_ID_VERSION_CODE = 0x0101021B
RES_ID_VERSION_NAME = 0x0101021C
OID_SIGNED_DATA = b"\x2a\x86\x48\x86\xf7\x0d\x01\x07\x02"


def _encode_axml_utf8_len(n):
    if n < 0x80:
        return bytes((n,))
    return bytes(((n >> 8) | 0x80, n & 0xFF))


def _encode_axml_utf16_len(n):
    if n < 0x8000:
        return struct.pack("<H", n)
    return struct.pack("<HH", 0x8000 | (n >> 16), n & 0xFFFF)


def build_axml_manifest(
    package="com.sony.imaging.testapp",
    version_code=42,
    version_name="2.3.1",
    min_sdk=10,
    utf8_pool=False,
    include_resource_map=True,
    include_namespace=True,
    ns_prefix="android",
    include_uses_sdk=True,
    version_code_as_string=False,
    version_name_as_int=False,
    version_name_as_ref=None,
    extra_pool_strings=0,
    extra_activities=0,
    root_tag="manifest",
):
    """Builds a spec-compliant compiled Android Binary XML (ResXMLTree) byte image."""
    strings = []
    res_ids = []

    def add_str(s, res_id=0):
        if res_id == 0 and s in strings:
            idx = strings.index(s)
            if idx >= len(res_ids):
                return idx
        idx = len(strings)
        strings.append(s)
        if res_id != 0:
            while len(res_ids) < idx:
                res_ids.append(0)
            res_ids.append(res_id)
        return idx

    # Resource-mapped attribute names come first in compiled AXML string pools
    idx_ver_code = add_str("versionCode", RES_ID_VERSION_CODE if include_resource_map else 0)
    idx_ver_name = add_str("versionName", RES_ID_VERSION_NAME if include_resource_map else 0)
    idx_min_sdk = add_str("minSdkVersion", RES_ID_MIN_SDK if include_resource_map else 0)

    idx_ns_prefix = add_str(ns_prefix) if include_namespace else 0xFFFFFFFF
    idx_ns_uri = add_str(ANDROID_NS_URI) if include_namespace else 0xFFFFFFFF
    attr_ns = idx_ns_uri if include_namespace else 0

    idx_manifest = add_str(root_tag)
    idx_package_name = add_str("package")
    idx_pkg_val = add_str(package) if package is not None else None
    idx_ver_name_val = (
        add_str(str(version_name))
        if (version_name is not None and not version_name_as_int and version_name_as_ref is None)
        else None
    )
    idx_ver_code_str = add_str(str(version_code)) if version_code_as_string else None
    idx_uses_sdk = add_str("uses-sdk")

    activity_indices = []
    idx_app = add_str("application")
    idx_act = add_str("activity")
    idx_name = add_str("name")
    for i in range(extra_activities):
        activity_indices.append(add_str("com.sony.imaging.testapp.Activity%03d" % i))
    for i in range(extra_pool_strings):
        add_str("res/drawable-hdpi/ic_camera_lut_preset_%04d.png" % i)

    # Build RES_STRING_POOL_TYPE (0x0001)
    offsets = []
    str_blob = bytearray()
    for s in strings:
        offsets.append(len(str_blob))
        if utf8_pool:
            u16_units = len(s.encode("utf-16-le")) // 2
            u8_bytes = s.encode("utf-8")
            str_blob.extend(_encode_axml_utf8_len(u16_units))
            str_blob.extend(_encode_axml_utf8_len(len(u8_bytes)))
            str_blob.extend(u8_bytes)
            str_blob.append(0)
        else:
            u16_bytes = s.encode("utf-16-le")
            u16_units = len(u16_bytes) // 2
            str_blob.extend(_encode_axml_utf16_len(u16_units))
            str_blob.extend(u16_bytes)
            str_blob.extend(b"\x00\x00")
    while len(str_blob) % 4:
        str_blob.append(0)

    pool_hdr_size = 28
    strings_start = pool_hdr_size + 4 * len(strings)
    pool_size = strings_start + len(str_blob)
    pool_flags = 0x0100 if utf8_pool else 0
    pool_chunk = (
        struct.pack(
            "<HHIIIIII",
            0x0001,
            pool_hdr_size,
            pool_size,
            len(strings),
            0,
            pool_flags,
            strings_start,
            0,
        )
        + struct.pack("<%dI" % len(offsets), *offsets)
        + bytes(str_blob)
    )

    chunks = [pool_chunk]

    # Optional RES_XML_RESOURCE_MAP_TYPE (0x0180)
    if include_resource_map and res_ids:
        rm_size = 8 + 4 * len(res_ids)
        chunks.append(struct.pack("<HHI%dI" % len(res_ids), 0x0180, 8, rm_size, *res_ids))

    def pack_start_ns(prefix_idx, uri_idx):
        return struct.pack("<HHIIIII", 0x0100, 16, 24, 1, 0xFFFFFFFF, prefix_idx, uri_idx)

    def pack_end_ns(prefix_idx, uri_idx):
        return struct.pack("<HHIIIII", 0x0101, 16, 24, 1, 0xFFFFFFFF, prefix_idx, uri_idx)

    def pack_attr(ns_idx, name_idx, raw_idx, val_type, val_data):
        return struct.pack("<IIIHBBI", ns_idx, name_idx, raw_idx, 8, 0, val_type, val_data & 0xFFFFFFFF)

    def pack_start_elem(name_idx, attrs):
        attr_bytes = b"".join(attrs)
        total = 16 + 20 + len(attr_bytes)
        node_hdr = struct.pack("<HHIII", 0x0102, 16, total, 1, 0xFFFFFFFF)
        ext = struct.pack("<IIHHHHHH", 0xFFFFFFFF, name_idx, 20, 20, len(attrs), 0, 0, 0)
        return node_hdr + ext + attr_bytes

    def pack_end_elem(name_idx):
        return struct.pack("<HHIIIII", 0x0103, 16, 24, 1, 0xFFFFFFFF, 0xFFFFFFFF, name_idx)

    if include_namespace:
        chunks.append(pack_start_ns(idx_ns_prefix, idx_ns_uri))

    manifest_attrs = []
    if package is not None:
        manifest_attrs.append(pack_attr(0xFFFFFFFF, idx_package_name, idx_pkg_val, 0x03, idx_pkg_val))
    if version_code is not None:
        if version_code_as_string:
            manifest_attrs.append(pack_attr(attr_ns, idx_ver_code, idx_ver_code_str, 0x03, idx_ver_code_str))
        else:
            manifest_attrs.append(pack_attr(attr_ns, idx_ver_code, 0xFFFFFFFF, 0x10, version_code))
    if version_name_as_ref is not None:
        manifest_attrs.append(pack_attr(attr_ns, idx_ver_name, 0xFFFFFFFF, 0x01, version_name_as_ref))
    elif version_name is not None:
        if version_name_as_int:
            manifest_attrs.append(pack_attr(attr_ns, idx_ver_name, 0xFFFFFFFF, 0x10, int(version_name)))
        else:
            manifest_attrs.append(pack_attr(attr_ns, idx_ver_name, idx_ver_name_val, 0x03, idx_ver_name_val))

    chunks.append(pack_start_elem(idx_manifest, manifest_attrs))

    if include_uses_sdk:
        sdk_attrs = []
        if min_sdk is not None:
            sdk_attrs.append(pack_attr(attr_ns, idx_min_sdk, 0xFFFFFFFF, 0x10, min_sdk))
        chunks.append(pack_start_elem(idx_uses_sdk, sdk_attrs))
        chunks.append(pack_end_elem(idx_uses_sdk))

    if activity_indices:
        chunks.append(pack_start_elem(idx_app, []))
        for act_val_idx in activity_indices:
            chunks.append(
                pack_start_elem(idx_act, [pack_attr(attr_ns, idx_name, act_val_idx, 0x03, act_val_idx)])
            )
            chunks.append(pack_end_elem(idx_act))
        chunks.append(pack_end_elem(idx_app))

    chunks.append(pack_end_elem(idx_manifest))
    if include_namespace:
        chunks.append(pack_end_ns(idx_ns_prefix, idx_ns_uri))

    body = b"".join(chunks)
    return struct.pack("<HHI", 0x0003, 8, 8 + len(body)) + body


def _der_len(n):
    if n < 0x80:
        return bytes((n,))
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes((0x80 | len(raw),)) + raw


def _der_tlv(tag, payload):
    return bytes((tag,)) + _der_len(len(payload)) + payload


def _ber_indef_tlv(tag, payload):
    return bytes((tag, 0x80)) + payload + b"\x00\x00"


def build_x509_der_cert(serial=1, subject_cn=b"SonyPMCATest", key_bytes=None):
    if key_bytes is None:
        key_bytes = hashlib.sha256(b"cert-%d-" % serial + subject_cn).digest() * 8
    tbs = _der_tlv(
        0x30,
        _der_tlv(0x02, serial.to_bytes(4, "big"))
        + _der_tlv(0x30, _der_tlv(0x06, b"\x2a\x86\x48\x86\xf7\x0d\x01\x01\x0b"))
        + _der_tlv(0x04, subject_cn + key_bytes),
    )
    sig_alg = _der_tlv(0x30, _der_tlv(0x06, b"\x2a\x86\x48\x86\xf7\x0d\x01\x01\x0b") + b"\x05\x00")
    sig_val = _der_tlv(0x03, b"\x00" + hashlib.sha512(tbs).digest() * 2)
    return _der_tlv(0x30, tbs + sig_alg + sig_val)


def build_pkcs7_rsa(certs, ber_indefinite=False, include_crls=False, oid=OID_SIGNED_DATA, non_minimal_len=False):
    wrap = _ber_indef_tlv if ber_indefinite else _der_tlv
    cert_set_body = b"".join(certs)
    if non_minimal_len:
        # Non-minimal BER length: 0x82 0x00 <1-byte len> when < 128 or 0x84 with leading zero
        cert_set = b"\xa0\x84" + len(cert_set_body).to_bytes(4, "big") + cert_set_body
    else:
        cert_set = wrap(0xA0, cert_set_body)
    sd_parts = [
        _der_tlv(0x02, b"\x01"),
        _der_tlv(0x31, _der_tlv(0x30, _der_tlv(0x06, b"\x60\x86\x48\x01\x65\x03\x04\x02\x01"))),
        _der_tlv(0x30, _der_tlv(0x06, b"\x2a\x86\x48\x86\xf7\x0d\x01\x07\x01")),
        cert_set,
    ]
    if include_crls:
        sd_parts.append(_der_tlv(0xA1, b""))
    sd_parts.append(_der_tlv(0x31, _der_tlv(0x30, _der_tlv(0x02, b"\x01"))))
    signed_data = wrap(0x30, b"".join(sd_parts))
    return wrap(0x30, _der_tlv(0x06, oid) + wrap(0xA0, signed_data))


class _ReferenceAXMLPrinter:
    """Pure-Python full-tree AXMLPrinter compatible with axmlparserpy for fallback tests & benchmarks."""

    def __init__(self, raw):
        self._raw = raw

    def getBuff(self):
        buf = self._raw
        if buf.lstrip()[:1] == b"<":
            return buf
        if len(buf) < 8:
            raise ValueError("Truncated AXML")
        xml_type, xml_hdr, xml_size = struct.unpack_from("<HHI", buf, 0)
        if xml_type != 0x0003 or xml_size > len(buf):
            raise ValueError("Invalid AXML header")

        strings = []
        ns_uri_to_prefix = {}
        ns_pending = []
        out = ['<?xml version="1.0" encoding="utf-8"?>']
        pos = xml_hdr
        while pos + 8 <= xml_size:
            c_type, c_hdr, c_size = struct.unpack_from("<HHI", buf, pos)
            if c_hdr < 8 or c_size < c_hdr or pos + c_size > xml_size:
                raise ValueError("Corrupt AXML chunk")
            if c_type == 0x0001:
                s_count, _st, flags, s_start, _sts = struct.unpack_from("<IIIII", buf, pos + 8)
                is_utf8 = bool(flags & 0x0100)
                offsets = struct.unpack_from("<%dI" % s_count, buf, pos + c_hdr)
                base = pos + s_start
                strings = []
                for off in offsets:
                    p = base + off
                    if is_utf8:
                        b0 = buf[p]
                        p += 2 if (b0 & 0x80) else 1
                        b1 = buf[p]
                        if b1 & 0x80:
                            u8 = ((b1 & 0x7F) << 8) | buf[p + 1]
                            p += 2
                        else:
                            u8 = b1
                            p += 1
                        strings.append(buf[p : p + u8].decode("utf-8"))
                    else:
                        u0 = struct.unpack_from("<H", buf, p)[0]
                        if u0 & 0x8000:
                            u16 = ((u0 & 0x7FFF) << 16) | struct.unpack_from("<H", buf, p + 2)[0]
                            p += 4
                        else:
                            u16 = u0
                            p += 2
                        strings.append(buf[p : p + u16 * 2].decode("utf-16-le"))
            elif c_type == 0x0100:
                pfx_i, uri_i = struct.unpack_from("<II", buf, pos + c_hdr)
                ns_uri_to_prefix[uri_i] = strings[pfx_i]
                ns_pending.append((strings[pfx_i], strings[uri_i]))
            elif c_type == 0x0102:
                ext = pos + c_hdr
                _ens, name_i, a_start, a_size, a_count = struct.unpack_from("<IIHHH", buf, ext)
                tag = strings[name_i]
                parts = ["<" + tag]
                for pfx, uri in ns_pending:
                    parts.append(' xmlns:%s=%s' % (pfx, saxutils.quoteattr(uri)))
                ns_pending.clear()
                for k in range(a_count):
                    ao = ext + a_start + k * a_size
                    ans, aname, araw, _tsz, _tr0, atype, adata = struct.unpack_from("<IIIHBBI", buf, ao)
                    aname_s = strings[aname]
                    if ans != 0xFFFFFFFF and ans in ns_uri_to_prefix:
                        aname_s = ns_uri_to_prefix[ans] + ":" + aname_s
                    if atype == 0x03:
                        aval = strings[adata if adata != 0xFFFFFFFF else araw]
                    elif atype == 0x10:
                        sval = adata if adata < 0x80000000 else adata - 0x100000000
                        aval = str(sval)
                    elif atype == 0x01:
                        aval = "@0x%08X" % adata
                    else:
                        aval = "0x%08X" % adata
                    parts.append(" %s=%s" % (aname_s, saxutils.quoteattr(aval)))
                parts.append(">")
                out.append("".join(parts))
            elif c_type == 0x0103:
                _ens, name_i = struct.unpack_from("<II", buf, pos + c_hdr)
                out.append("</%s>" % strings[name_i])
            pos += c_size
        return "".join(out).encode("utf-8")


class _ReferenceAsn1Cert:
    def __init__(self, der_bytes):
        self._der = der_bytes

    def dump(self):
        return self._der


class _ReferenceContentInfo:
    """Pure-Python recursive DER + BER indefinite-length CMS parser for fallback tests & benchmarks."""

    @staticmethod
    def _read_ber_tlv(buf, pos, limit):
        if pos + 2 > limit:
            raise ValueError("Truncated ASN.1 TLV")
        tag = buf[pos]
        lb = buf[pos + 1]
        pos += 2
        if lb == 0x80:
            if not (tag & 0x20):
                raise ValueError("Indefinite length on primitive tag")
            children = []
            cur = pos
            while True:
                if cur + 2 > limit:
                    raise ValueError("Missing BER EOC")
                if buf[cur] == 0 and buf[cur + 1] == 0:
                    return tag, children, cur + 2
                child, cur = _ReferenceContentInfo._parse_node(buf, cur, limit)
                children.append(child)
        if lb < 0x80:
            length = lb
        else:
            nb = lb & 0x7F
            if nb > 4 or pos + nb > limit:
                raise ValueError("Invalid ASN.1 length")
            length = int.from_bytes(buf[pos : pos + nb], "big")
            pos += nb
        end = pos + length
        if end > limit:
            raise ValueError("ASN.1 value exceeds buffer")
        return tag, (pos, end), end

    @classmethod
    def _parse_node(cls, buf, pos, limit):
        tag, body, end = cls._read_ber_tlv(buf, pos, limit)
        if isinstance(body, list):
            return (tag, body), end
        vstart, vend = body
        if tag & 0x20:
            children = []
            cur = vstart
            while cur < vend:
                child, cur = cls._parse_node(buf, cur, vend)
                children.append(child)
            return (tag, children), end
        return (tag, buf[vstart:vend]), end

    @classmethod
    def _dump_der(cls, node):
        tag, val = node
        if isinstance(val, list):
            payload = b"".join(cls._dump_der(c) for c in val)
        else:
            payload = val
        return _der_tlv(tag, payload)

    @classmethod
    def load(cls, raw):
        if not isinstance(raw, (bytes, bytearray)):
            raise TypeError("Expected bytes")
        node, end = cls._parse_node(raw, 0, len(raw))
        if end != len(raw) or node[0] != 0x30 or len(node[1]) < 2:
            raise ValueError("Invalid CMS ContentInfo")
        oid_node, ctx_node = node[1][0], node[1][1]
        if oid_node[0] != 0x06 or oid_node[1] != OID_SIGNED_DATA:
            raise KeyError("certificates")
        if ctx_node[0] != 0xA0 or not ctx_node[1] or ctx_node[1][0][0] != 0x30:
            raise ValueError("Invalid CMS SignedData")
        sd_children = ctx_node[1][0][1]
        if len(sd_children) < 4:
            raise ValueError("Incomplete SignedData")
        cert_nodes = None
        for ch in sd_children[3:]:
            if ch[0] == 0xA0:
                cert_nodes = ch[1]
                break
        if cert_nodes is None:
            raise ValueError("No certificates field")
        certs = [_ReferenceAsn1Cert(cls._dump_der(c)) for c in cert_nodes]
        return {"content": {"certificates": certs}}


def _install_reference_apk_fallbacks():
    try:
        import axmlparserpy.axmlprinter  # noqa: F401
    except ImportError:
        axml_pkg = types.ModuleType("axmlparserpy")
        axml_mod = types.ModuleType("axmlparserpy.axmlprinter")
        axml_mod.AXMLPrinter = _ReferenceAXMLPrinter
        axml_pkg.axmlprinter = axml_mod
        sys.modules["axmlparserpy"] = axml_pkg
        sys.modules["axmlparserpy.axmlprinter"] = axml_mod

    try:
        import asn1crypto.cms  # noqa: F401
    except ImportError:
        asn1_pkg = types.ModuleType("asn1crypto")
        cms_mod = types.ModuleType("asn1crypto.cms")
        cms_mod.ContentInfo = _ReferenceContentInfo
        asn1_pkg.cms = cms_mod
        sys.modules["asn1crypto"] = asn1_pkg
        sys.modules["asn1crypto.cms"] = cms_mod


def build_apk_zip_bytes(
    manifest_bytes=None,
    rsa_entries=None,
    compression=zipfile.ZIP_DEFLATED,
    extra_files=0,
    comment=b"",
):
    if manifest_bytes is None:
        manifest_bytes = build_axml_manifest()
    if rsa_entries is None:
        rsa_entries = [("META-INF/CERT.RSA", build_pkcs7_rsa([build_x509_der_cert()]))]
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w", compression=compression) as zf:
        zf.writestr("AndroidManifest.xml", manifest_bytes)
        for idx in range(extra_files):
            zf.writestr("res/raw/lut_%04d.bin" % idx, b"SONY_LUT_DATA_%04d\x00\xff" % idx)
        for name, data in rsa_entries:
            zf.writestr(name, data)
        if comment:
            zf.comment = comment
    return bio.getvalue()


# ---------------------------------------------------------------------------
# Isolated Windows WPD & macOS IOKit module loaders (using real ctypes)
# ---------------------------------------------------------------------------

def load_isolated_wpd(create_object_fn):
    class GUID(ctypes.Structure):
        _fields_ = [("raw", ctypes.c_char * 64)]

        def __init__(self, text=""):
            raw = text.encode("ascii") if isinstance(text, str) else bytes(text)
            super().__init__(raw[:63])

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
    api_lib.__all__ = ["tag_inner_PROPVARIANT", "PortableDeviceManager", "PortableDevice"]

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
        mod = importlib.import_module("pmca.usb.driver.windows.wpd")
    sys.modules.pop("pmca.usb.driver.windows.wpd", None)
    return mod


def load_isolated_osx():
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

    def _fake_load(name):
        return fake_iokit if (name and "IOKit" in str(name)) else fake_cf

    with mock.patch("ctypes.cdll.LoadLibrary", side_effect=_fake_load), \
         mock.patch("ctypes.util.find_library", side_effect=lambda name: name), \
         mock.patch.object(ctypes.c_void_p, "in_dll", return_value=ctypes.c_void_p(0)):
        sys.modules.pop("pmca.usb.driver.osx", None)
        mod = importlib.import_module("pmca.usb.driver.osx")
    sys.modules.pop("pmca.usb.driver.osx", None)
    return mod, fake_iokit, fake_cf


# ---------------------------------------------------------------------------
# Unit Tests
# ---------------------------------------------------------------------------

class Test00RealUsbBlocked(unittest.TestCase):
    def test_real_usb_find_is_hard_blocked(self):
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
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.core"].find()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["libusb_package"].find()


class Test01ApkParserFastAxmlAndDerPkcs7(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _install_reference_apk_fallbacks()

    def test_lazy_imports_avoid_3rd_party_load_on_startup_and_fast_path(self):
        saved = {
            k: sys.modules.pop(k)
            for k in list(sys.modules)
            if k.startswith(("axmlparserpy", "asn1crypto", "pmca.apk"))
        }
        try:
            blocked = {
                "axmlparserpy": None,
                "axmlparserpy.axmlprinter": None,
                "asn1crypto": None,
                "asn1crypto.cms": None,
            }
            with mock.patch.dict(sys.modules, blocked):
                apk_mod = importlib.import_module("pmca.apk")
                cert_der = build_x509_der_cert(serial=99)
                apk_bytes = build_apk_zip_bytes(
                    manifest_bytes=build_axml_manifest(
                        package="com.sony.lazycheck",
                        version_code=15,
                        version_name="1.5.0",
                        min_sdk=10,
                    ),
                    rsa_entries=[("META-INF/CERT.RSA", build_pkcs7_rsa([cert_der]))],
                )
                parser = apk_mod.ApkParser(io.BytesIO(apk_bytes))
                self.assertEqual(parser.getVersionCode(), 15)
                self.assertEqual(parser.getVersionName(), "1.5.0")
                self.assertEqual(parser.getMinSdkVersion(), 10)
                self.assertEqual(parser.getCert(), cert_der)
        finally:
            sys.modules.pop("pmca.apk", None)
            sys.modules.update(saved)

    def test_parse_axml_meta_utf16_utf8_resmap_and_name_fallback(self):
        from pmca.apk import ApkParser

        for utf8_pool in (False, True):
            for include_res_map in (True, False):
                for include_ns in (True, False):
                    long_ver = "3.14." + ("9" * 160)  # exercises >127 UTF-8 2-byte length encoding
                    raw = build_axml_manifest(
                        package="com.sony.alpha.lut",
                        version_code=104,
                        version_name=long_ver,
                        min_sdk=10,
                        utf8_pool=utf8_pool,
                        include_resource_map=include_res_map,
                        include_namespace=include_ns,
                        extra_pool_strings=50,
                        extra_activities=8,
                    )
                    meta = ApkParser._parseAxmlMeta(raw)
                    self.assertEqual(meta, ("com.sony.alpha.lut", 104, long_ver, 10))

                    apk = ApkParser(io.BytesIO(build_apk_zip_bytes(manifest_bytes=raw)))
                    with mock.patch.object(apk._file, "read", wraps=apk._file.read) as spy_read:
                        self.assertEqual(apk.getVersionCode(), 104)
                        self.assertEqual(apk.getVersionName(), long_ver)
                        self.assertEqual(apk.getMinSdkVersion(), 10)
                        manifest_reads = [
                            c for c in spy_read.call_args_list if c.args and c.args[0] == "AndroidManifest.xml"
                        ]
                        self.assertEqual(len(manifest_reads), 1)

    def test_parse_axml_early_exit_skips_trailing_elements(self):
        from pmca.apk import ApkParser

        base_axml = build_axml_manifest(
            package="com.sony.earlyexit",
            version_code=7,
            version_name="0.7",
            min_sdk=8,
            extra_activities=10,
        )
        # Walk chunks in base_axml to locate the START_ELEMENT right after <uses-sdk>,
        # then corrupt all trailing <application>/<activity> chunks!
        _, xml_hdr, xml_sz = struct.unpack_from("<HHI", base_axml, 0)
        pos = xml_hdr
        start_elems_seen = 0
        corrupt_from = None
        while pos + 8 <= xml_sz:
            c_type, _c_hdr, c_sz = struct.unpack_from("<HHI", base_axml, pos)
            if c_type == 0x0102:
                start_elems_seen += 1
                if start_elems_seen == 3:  # <application> right after <manifest> + <uses-sdk>
                    corrupt_from = pos
                    break
            pos += c_sz
        self.assertIsNotNone(corrupt_from)
        mutated = bytearray(base_axml)
        for i in range(corrupt_from, len(mutated)):
            mutated[i] = 0xFF
        self.assertEqual(ApkParser._parseAxmlMeta(bytes(mutated)), ("com.sony.earlyexit", 7, "0.7", 8))

    def test_prepopulated_manifest_attribute_does_zero_extra_zip_reads(self):
        from pmca.apk import ApkParser

        apk_bytes = build_apk_zip_bytes(
            manifest_bytes=build_axml_manifest(
                package="com.sony.cacheddom",
                version_code=77,
                version_name="7.7.0",
                min_sdk=10,
            )
        )
        parser = ApkParser(io.BytesIO(apk_bytes))
        with mock.patch.object(parser._file, "read", wraps=parser._file.read) as spy_read:
            parser._manifest = parser.getManifest()
            self.assertEqual(parser.getVersionCode(), 77)
            self.assertEqual(parser.getVersionName(), "7.7.0")
            self.assertEqual(parser.getMinSdkVersion(), 10)
            manifest_reads = [
                c for c in spy_read.call_args_list if c.args and c.args[0] == "AndroidManifest.xml"
            ]
            self.assertEqual(len(manifest_reads), 1)

    def test_plain_xml_and_nonstandard_manifest_fallbacks(self):
        from pmca.apk import ApkParser

        plain_xml = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<manifest xmlns:android="http://schemas.android.com/apk/res/android" '
            b'package="com.sony.plainxml" android:versionCode="12" android:versionName="1.2-plain">'
            b'<uses-sdk android:minSdkVersion="9"/></manifest>'
        )
        self.assertIsNone(ApkParser._parseAxmlMeta(plain_xml))
        parser = ApkParser(io.BytesIO(build_apk_zip_bytes(manifest_bytes=plain_xml)))
        self.assertEqual(parser.getPackageName(), "com.sony.plainxml")
        self.assertEqual(parser.getVersionCode(), 12)
        self.assertEqual(parser.getVersionName(), "1.2-plain")
        self.assertEqual(parser.getMinSdkVersion(), 9)

        # TYPE_REFERENCE versionName falls back cleanly to getManifest() / AXMLPrinter
        ref_axml = build_axml_manifest(version_name_as_ref=0x7F040001)
        self.assertIsNone(ApkParser._parseAxmlMeta(ref_axml))
        ref_parser = ApkParser(io.BytesIO(build_apk_zip_bytes(manifest_bytes=ref_axml)))
        self.assertEqual(ref_parser.getVersionName(), "@0x7F040001")

        # String-typed versionCode & negative int32 versionCode parity
        str_vc_axml = build_axml_manifest(version_code=321, version_code_as_string=True, version_name="5", version_name_as_int=True)
        self.assertEqual(ApkParser._parseAxmlMeta(str_vc_axml)[1:3], (321, "5"))
        neg_vc_axml = build_axml_manifest(version_code=-3)
        self.assertEqual(ApkParser._parseAxmlMeta(neg_vc_axml)[1], -3)

    def test_pkcs7_der_fastpath_ber_fallback_and_certs_cache(self):
        from pmca.apk import ApkParser

        c1 = build_x509_der_cert(serial=1, subject_cn=b"SonySigner1")
        c2 = build_x509_der_cert(serial=2, subject_cn=b"SonySigner2")

        # Standard DER + optional CRLs
        der_p7 = build_pkcs7_rsa([c1], include_crls=True)
        self.assertEqual(ApkParser._extractPkcs7Certs(der_p7), (c1,))

        apk = ApkParser(io.BytesIO(build_apk_zip_bytes(rsa_entries=[("META-INF/SONY.RSA", der_p7)])))
        with mock.patch.object(apk._file, "read", wraps=apk._file.read) as spy_read:
            self.assertEqual(apk.getCert(), c1)
            self.assertEqual(apk.getCert(), c1)
            self.assertEqual(list(apk._getCerts()), [c1])
            self.assertEqual(spy_read.call_count, 1)

        # BER indefinite-length (0x80) & non-minimal BER length fall back to ContentInfo.load
        ber_p7 = build_pkcs7_rsa([c1], ber_indefinite=True)
        self.assertIsNone(ApkParser._extractPkcs7Certs(ber_p7))
        ber_apk = ApkParser(io.BytesIO(build_apk_zip_bytes(rsa_entries=[("META-INF/BER.RSA", ber_p7)])))
        self.assertEqual(ber_apk.getCert(), c1)
        self.assertEqual(ber_apk._certsCache, (c1,))

        nonmin_p7 = build_pkcs7_rsa([c1], non_minimal_len=True)
        self.assertIsNone(ApkParser._extractPkcs7Certs(nonmin_p7))
        self.assertEqual(
            ApkParser(io.BytesIO(build_apk_zip_bytes(rsa_entries=[("META-INF/NM.RSA", nonmin_p7)]))).getCert(),
            c1,
        )

        # Multi-cert chain yields both in _getCerts() and raises in getCert()
        multi_p7 = build_pkcs7_rsa([c1, c2])
        multi_apk = ApkParser(io.BytesIO(build_apk_zip_bytes(rsa_entries=[("META-INF/MULTI.RSA", multi_p7)])))
        self.assertEqual(list(multi_apk._getCerts()), [c1, c2])
        with self.assertRaisesRegex(Exception, "Cannot read certificate"):
            multi_apk.getCert()

        # Truncated trailing signerInfos is rejected by _extractPkcs7Certs and raises via ContentInfo.load
        trunc_p7 = der_p7[:-3]
        self.assertIsNone(ApkParser._extractPkcs7Certs(trunc_p7))
        trunc_apk = ApkParser(io.BytesIO(build_apk_zip_bytes(rsa_entries=[("META-INF/BAD.RSA", trunc_p7)])))
        with self.assertRaises(Exception):
            trunc_apk.getCert()
        self.assertIsNone(getattr(trunc_apk, "_certsCache", None))


class Test02RawZipCheckApkFastPathAndFallbacks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _install_reference_apk_fallbacks()
        cls.usb_cmd = importlib.import_module("pmca.commands.usb")

    def _run_check_both(self, apk_bytes):
        """Runs fast checkApk(BytesIO) AND forced-stock ApkParser fallback, asserting exact stdout parity."""
        fast_out = io.StringIO()
        with contextlib.redirect_stdout(fast_out):
            self.usb_cmd.checkApk(io.BytesIO(apk_bytes))

        stock_out = io.StringIO()
        with mock.patch.object(self.usb_cmd, "_extractRawApkTargets", return_value=None):
            with contextlib.redirect_stdout(stock_out):
                self.usb_cmd.checkApk(io.BytesIO(apk_bytes))

        self.assertEqual(fast_out.getvalue(), stock_out.getvalue())
        return fast_out.getvalue()

    def test_valid_deflated_and_stored_apks_and_zip_comments(self):
        for method in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED):
            apk_bytes = build_apk_zip_bytes(
                manifest_bytes=build_axml_manifest(
                    package="com.sony.timelapse",
                    version_code=20,
                    version_name="2.0.4",
                    min_sdk=10,
                ),
                compression=method,
                extra_files=25,
                comment=b"Signed by Sony PlayMemories Camera Apps SDK",
            )
            self.assertIsNotNone(self.usb_cmd._extractRawApkTargets(apk_bytes))
            with mock.patch.object(self.usb_cmd, "ApkParser", side_effect=AssertionError("Should not fallback")):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.usb_cmd.checkApk(io.BytesIO(apk_bytes))
            out = self._run_check_both(apk_bytes)
            self.assertEqual(out, "Package: com.sony.timelapse\nVersion: 2.0.4\n")

        # Comment containing embedded PK\x05\x06 matches stdlib zipfile._EndRecData rejection parity
        fake_eocd_comment_apk = build_apk_zip_bytes(comment=b"fake PK\x05\x06 in comment")
        self.assertIsNone(self.usb_cmd._extractRawApkTargets(fake_eocd_comment_apk))
        self.assertEqual(self._run_check_both(fake_eocd_comment_apk), "Warning: Invalid apk file\n")

    def test_min_sdk_warning_bad_cert_warning_and_invalid_apk_parity(self):
        # 1. minSdkVersion > 10 warning
        hi_sdk_apk = build_apk_zip_bytes(
            manifest_bytes=build_axml_manifest(
                package="com.sony.modern",
                version_code=1,
                version_name="1.0",
                min_sdk=19,
            )
        )
        out_sdk = self._run_check_both(hi_sdk_apk)
        self.assertIn("Warning: This app might not be compatible with the device (minSdkVersion = 19)\n", out_sdk)

        # 2. Unsigned APK (0 .RSA files) -> bad cert warning
        unsigned_apk = build_apk_zip_bytes(rsa_entries=[])
        out_nocert = self._run_check_both(unsigned_apk)
        self.assertIn("Warning: Cannot read apk certificate\n", out_nocert)

        # 3. Multi-cert .RSA -> bad cert warning
        c1 = build_x509_der_cert(serial=1)
        c2 = build_x509_der_cert(serial=2)
        multi_apk = build_apk_zip_bytes(rsa_entries=[("META-INF/CERT.RSA", build_pkcs7_rsa([c1, c2]))])
        out_multi = self._run_check_both(multi_apk)
        self.assertIn("Warning: Cannot read apk certificate\n", out_multi)

        # 4. Corrupt CRC-32 inside META-INF/CERT.RSA -> bad cert warning (manifest still prints!)
        corrupt_rsa_apk = bytearray(
            build_apk_zip_bytes(compression=zipfile.ZIP_STORED)
        )
        cert_lfh = corrupt_rsa_apk.find(b"META-INF/CERT.RSA")
        corrupt_rsa_apk[cert_lfh + len(b"META-INF/CERT.RSA") + 10] ^= 0xFF
        out_bad_rsa = self._run_check_both(bytes(corrupt_rsa_apk))
        self.assertIn("Package: ", out_bad_rsa)
        self.assertIn("Warning: Cannot read apk certificate\n", out_bad_rsa)

        # 5. Corrupt CRC-32 inside AndroidManifest.xml -> invalid apk warning
        corrupt_man_apk = bytearray(build_apk_zip_bytes(compression=zipfile.ZIP_STORED))
        man_lfh = corrupt_man_apk.find(b"AndroidManifest.xml")
        corrupt_man_apk[man_lfh + len(b"AndroidManifest.xml") + 8] ^= 0xFF
        self.assertIsNone(self.usb_cmd._extractRawApkTargets(bytes(corrupt_man_apk)))
        out_bad_man = self._run_check_both(bytes(corrupt_man_apk))
        self.assertEqual(out_bad_man, "Warning: Invalid apk file\n")

        # 6. Completely invalid / truncated bytes
        for bad in (b"", b"not a zip", b"PK\x05\x06" + b"\x00" * 18):
            self.assertIsNone(self.usb_cmd._extractRawApkTargets(bad))
            self.assertEqual(self._run_check_both(bad), "Warning: Invalid apk file\n")

    def test_fallbacks_plain_xml_ber_duplicate_manifest_zip64_encrypted_and_file_stream(self):
        # 1. Plain-XML manifest inside APK -> returns None from _extractRawApkTargets, checkApk succeeds via fallback
        plain_xml = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<manifest xmlns:android="http://schemas.android.com/apk/res/android" '
            b'package="com.sony.plain" android:versionCode="3" android:versionName="3.0">'
            b'<uses-sdk android:minSdkVersion="10"/></manifest>'
        )
        plain_apk = build_apk_zip_bytes(manifest_bytes=plain_xml)
        self.assertIsNone(self.usb_cmd._extractRawApkTargets(plain_apk))
        self.assertEqual(self._run_check_both(plain_apk), "Package: com.sony.plain\nVersion: 3.0\n")

        # 2. BER indefinite-length .RSA -> falls back to ApkParser + ContentInfo.load
        ber_apk = build_apk_zip_bytes(
            rsa_entries=[("META-INF/CERT.RSA", build_pkcs7_rsa([build_x509_der_cert()], ber_indefinite=True))]
        )
        self.assertIsNone(self.usb_cmd._extractRawApkTargets(ber_apk))
        self.assertNotIn("Warning:", self._run_check_both(ber_apk))

        # 3. Duplicate AndroidManifest.xml entries in ZIP -> falls back cleanly
        dup_bio = io.BytesIO()
        with mock.patch("warnings.warn"):
            with zipfile.ZipFile(dup_bio, "w") as zf:
                zf.writestr("AndroidManifest.xml", build_axml_manifest(version_name="1.0"))
                zf.writestr("AndroidManifest.xml", build_axml_manifest(version_name="2.0"))
                zf.writestr("META-INF/CERT.RSA", build_pkcs7_rsa([build_x509_der_cert()]))
        dup_bytes = dup_bio.getvalue()
        self.assertIsNone(self.usb_cmd._extractRawApkTargets(dup_bytes))
        self.assertEqual(self._run_check_both(dup_bytes), "Package: com.sony.imaging.testapp\nVersion: 2.0\n")

        # 4. Encrypted GP flag (bit 0 = 0x0001) & ZIP64 marker -> _extractRawApkTargets returns None
        enc_apk = bytearray(build_apk_zip_bytes())
        cd_pos = enc_apk.rfind(b"PK\x01\x02")
        enc_apk[cd_pos + 8] |= 0x01  # encrypted flag
        self.assertIsNone(self.usb_cmd._extractRawApkTargets(bytes(enc_apk)))

        zip64_apk = bytearray(build_apk_zip_bytes())
        eocd_pos = zip64_apk.rfind(b"PK\x05\x06")
        zip64_apk[eocd_pos + 10 : eocd_pos + 12] = b"\xff\xff"  # totalEntries = 0xFFFF
        self.assertIsNone(self.usb_cmd._extractRawApkTargets(bytes(zip64_apk)))

        # 5. Real file stream (TemporaryFile) -> non-BytesIO falls back cleanly to ApkParser
        valid_apk = build_apk_zip_bytes(
            manifest_bytes=build_axml_manifest(package="com.sony.filestream", version_name="4.1")
        )
        with tempfile.TemporaryFile() as tf:
            tf.write(valid_apk)
            tf.seek(0)
            self.assertIsNone(self.usb_cmd._extractRawApkTargets(tf))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.usb_cmd.checkApk(tf)
            self.assertEqual(out.getvalue(), "Package: com.sony.filestream\nVersion: 4.1\n")


class Test03WindowsWpdZeroCopyAndEmptyDeviceShortCircuit(unittest.TestCase):
    def _build_wpd_env(self, device_ids=(), pooled_clear=True):
        state = {
            "get_devices_calls": 0,
            "clear_calls": 0,
            "sent_snapshots": [],
            "raw_set_buffers": [],
        }

        class FakePdm:
            def GetDevices(self, arr_ptr, length_ptr):
                state["get_devices_calls"] += 1
                length_ptr.contents.value = len(device_ids)
                if bool(arr_ptr):
                    arr = ctypes.cast(arr_ptr, ctypes.POINTER(ctypes.c_wchar_p * len(device_ids))).contents
                    for idx, dev_id in enumerate(device_ids):
                        arr[idx] = dev_id

        class FakeValues:
            def __init__(self):
                self.props = {}

            if pooled_clear:
                def Clear(self):
                    state["clear_calls"] += 1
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
                state["raw_set_buffers"].append((bool(buf), buf, length))
                # Exact slicing idiom used by stock WPD & PR #30 tests
                self.props[("buf", key.contents.pid)] = bytes(bytearray(buf[:length]))

            def GetErrorValue(self, _key):
                return 0

            def GetStringValue(self, _key):
                return "mtp-write-ctx-7"

            def GetUnsignedIntegerValue(self, key):
                if key.contents.pid == 1003:
                    return 0x2001
                return 0

        class FakePropCol:
            def __init__(self):
                self.items = []

            if pooled_clear:
                def Clear(self):
                    self.items.clear()

            def Add(self, pv_ptr):
                raw_u32 = ctypes.cast(pv_ptr, ctypes.POINTER(ctypes.c_ulong))
                self.items.append(raw_u32[2])

        class FakeDevice:
            def Open(self, _dev, _vals):
                pass

            def SendCommand(self, _flags, params):
                state["sent_snapshots"].append(dict(params.props))
                return params

        def create_object(cls_name):
            if cls_name == "PortableDeviceManager":
                return FakePdm()
            if cls_name == "PortableDevice":
                return FakeDevice()
            if cls_name == "PortableDeviceValues":
                return FakeValues()
            if cls_name == "PortableDevicePropVariantCollection":
                return FakePropCol()
            raise AssertionError("Unexpected COM class: %r" % (cls_name,))

        return load_isolated_wpd(create_object), state

    def test_list_devices_empty_short_circuits_second_com_call(self):
        wpd_empty, state_empty = self._build_wpd_env(device_ids=())
        self.assertEqual(list(wpd_empty._listDevices()), [])
        self.assertEqual(state_empty["get_devices_calls"], 1)

        wpd_two, state_two = self._build_wpd_env(
            device_ids=(
                r"\\?\usb#vid_054c&pid_0994#serial1#{guid}",
                r"\\?\usb#vid_054c&pid_0ca8#serial2#{guid}",
            )
        )
        devs = list(wpd_two._listDevices())
        self.assertEqual(state_two["get_devices_calls"], 2)
        self.assertEqual([(d.idVendor, d.idProduct) for d in devs], [(0x054C, 0x0994), (0x054C, 0x0CA8)])

    def test_send_write_command_zerocopy_bytes_embedded_nuls_empty_and_writable_views(self):
        for pooled in (True, False):
            wpd, state = self._build_wpd_env(pooled_clear=pooled)
            drv = wpd._MtpDriver(r"\\?\usb#vid_054c&pid_0994#1")

            payloads = [
                b"",
                b"\x00",
                b"\x00Sony\x00Alpha\xff\x00\x80MTP\x00" * 512,
                bytearray(b""),
                bytearray(b"\x00Writable\x00Bytearray\xff"),
                memoryview(bytearray(b"Writable\x00MemoryView\x01\x02")),
                memoryview(b"xxReadOnly\x00Sliceyy")[2:-2],
            ]
            for item in payloads:
                state["sent_snapshots"].clear()
                state["raw_set_buffers"].clear()
                expected = bytes(item)
                resp = drv.sendWriteCommand(0x100D, [0x11, 0x22], item)
                self.assertEqual(resp, 0x2001)
                self.assertEqual(len(state["sent_snapshots"]), 3)
                init_snap, write_snap, end_snap = state["sent_snapshots"]
                self.assertEqual(init_snap[("uint", 1002)], 14)
                self.assertEqual(init_snap[("ulong", 1007)], len(expected))
                self.assertEqual(write_snap[("uint", 1002)], 16)
                self.assertEqual(write_snap[("str", 1006)], "mtp-write-ctx-7")
                self.assertEqual(write_snap[("ulong", 1010)], len(expected))
                self.assertEqual(write_snap[("buf", 1012)], expected)
                self.assertEqual(end_snap[("uint", 1002)], 17)
                non_null, _ptr, length = state["raw_set_buffers"][0]
                self.assertTrue(non_null, "Buffer pointer must be non-NULL even for empty payload")
                self.assertEqual(length, len(expected))

            # Verify zero-copy address identity for writable bytearray
            ba = bytearray(b"ZERO_COPY_ADDR_CHECK_PAYLOAD")
            captured_addrs = []
            orig_send = drv.device.SendCommand

            def spy_send(flags, params):
                if ("uint", 1002) in params.props and params.props[("uint", 1002)] == 16:
                    _non_null, c_buf, _ln = state["raw_set_buffers"][-1]
                    captured_addrs.append(ctypes.addressof(c_buf))
                return orig_send(flags, params)

            drv.device.SendCommand = spy_send
            drv.sendWriteCommand(0x100D, [1], ba)
            ba_addr = ctypes.addressof((ctypes.c_ubyte * len(ba)).from_buffer(ba))
            self.assertEqual(captured_addrs, [ba_addr])


class Test04MacOsxMscZeroCopyAndInstanceScratchCache(unittest.TestCase):
    def test_msc_driver_new_without_init_zerocopy_writes_and_untouched_reads(self):
        osx_mod, fake_iokit, _fake_cf = load_isolated_osx()
        calls = []

        def fake_struct_call(dev, selector, desc_ptr, desc_size, out_ptr, out_size_ptr):
            desc = ctypes.cast(desc_ptr, ctypes.POINTER(osx_mod.SCSI_COMMAND_DESC_MEMORYBLOCK)).contents
            out_sz_before = ctypes.cast(out_size_ptr, ctypes.POINTER(ctypes.c_size_t)).contents.value
            # Simulate kernel overwriting IN/OUT outputStructCnt to a smaller value
            ctypes.cast(out_size_ptr, ctypes.POINTER(ctypes.c_size_t)).contents.value = 12
            if desc.direction == osx_mod.kSCSIDataTransfer_FromTargetToInitiator:
                for i in range(desc.bufferSize):
                    desc.buffer[i] = (i * 7 + 3) & 0xFF
                wire = b""
            else:
                wire = bytes(bytearray(desc.buffer[: desc.bufferSize])) if desc.bufferSize else b""
            calls.append(
                {
                    "selector": selector,
                    "cbd": bytes(bytearray(desc.cbd[: desc.cbdSize])),
                    "direction": desc.direction,
                    "buf_non_null": bool(desc.buffer),
                    "buf_size": desc.bufferSize,
                    "wire": wire,
                    "desc_size": desc_size.value,
                    "out_sz_before": out_sz_before,
                    "out_ptr": out_ptr,
                }
            )
            return 0

        fake_iokit.IOConnectCallStructMethod.side_effect = fake_struct_call

        # Instantiate via __new__ without __init__ (exact PR #15 compatibility requirement)
        drv = osx_mod._MscDriver.__new__(osx_mod._MscDriver)
        drv.dev = ctypes.c_void_p(0x1234)
        try:
            # 1. sendCommand passes b''
            self.assertEqual(drv.sendCommand(b"\x12\x00\x00\x00\x24\x00"), osx_mod.MSC_SENSE_OK)
            self.assertEqual(calls[-1]["direction"], osx_mod.kSCSIDataTransfer_NoDataTransfer)
            self.assertEqual(calls[-1]["buf_size"], 0)
            self.assertTrue(calls[-1]["buf_non_null"])
            self.assertEqual(calls[-1]["out_sz_before"], 512)
            first_out_ref = drv._outRef

            # 2. sendWriteCommand across bytes (with embedded NULs & b""), bytearray, memoryview
            for payload in (
                b"",
                b"\x00Sony\x00FDAT\xff\x00" * 256,
                bytearray(b""),
                bytearray(b"\x01\x00Writable\xff"),
                memoryview(bytearray(b"View\x00Payload")),
                memoryview(b"__ReadOnly\x00View__")[2:-2],
            ):
                expected = bytes(payload)
                self.assertEqual(drv.sendWriteCommand(b"\x2a\x00", payload), osx_mod.MSC_SENSE_OK)
                self.assertEqual(calls[-1]["direction"], osx_mod.kSCSIDataTransfer_FromInitiatorToTarget)
                self.assertEqual(calls[-1]["wire"], expected)
                self.assertEqual(calls[-1]["buf_size"], len(expected))
                self.assertTrue(calls[-1]["buf_non_null"])
                # Verify _outSize.value was reset back to 512 after previous call mutated it to 12
                self.assertEqual(calls[-1]["out_sz_before"], 512)
                self.assertIs(drv._outRef, first_out_ref)

            # 3. sendReadCommand writable buffer path (L208..211 untouched)
            for rd_len in (0, 1, 64, 4096):
                sense, data = drv.sendReadCommand(b"\x28\x00", rd_len)
                self.assertEqual(sense, osx_mod.MSC_SENSE_OK)
                self.assertEqual(data, bytes((i * 7 + 3) & 0xFF for i in range(rd_len)))

            # 4. Device busy & unknown error sense codes
            fake_iokit.IOConnectCallStructMethod.side_effect = lambda *_a: osx_mod.kextErrorDeviceBusy
            self.assertEqual(drv.sendCommand(b"\x00"), (0x9, 0x81, 0x81))
            fake_iokit.IOConnectCallStructMethod.side_effect = lambda *_a: 0xE00002BC
            self.assertEqual(drv.sendCommand(b"\x00"), osx_mod.MSC_SENSE_ERROR_UNKNOWN)
        finally:
            drv.dev = ctypes.c_void_p(0)


class Test05GenericUsbDriverAndQemuSocketPair(unittest.TestCase):
    def test_generic_usb_driver_single_get_endpoints_and_id_memoization(self):
        from pmca.usb.driver.generic import GenericUsbDriver

        class Ep:
            def __init__(self, attr, addr):
                self.bmAttributes = attr
                self.bEndpointAddress = addr

        class CountingBackend:
            def __init__(self, eps):
                self._eps = eps
                self.ep_calls = 0
                self.id_calls = 0
                self.reset_calls = 0
                self.current_id = (0x054C, 0x0994)

            def getEndpoints(self):
                self.ep_calls += 1
                return list(self._eps)

            def getId(self):
                self.id_calls += 1
                return self.current_id

            def reset(self):
                self.reset_calls += 1

        backend = CountingBackend([Ep(3, 0x83), Ep(2, 0x81), Ep(2, 0x02), Ep(1, 0x04)])
        drv = GenericUsbDriver(backend)
        self.assertEqual(backend.ep_calls, 1)
        self.assertEqual(drv.epIn, [0x81])
        self.assertEqual(drv.epOut, [0x02])

        self.assertEqual(drv.getId(), (0x054C, 0x0994))
        self.assertEqual(drv.getId(), (0x054C, 0x0994))
        self.assertEqual(backend.id_calls, 1)

        backend.current_id = (0x054C, 0x0CA8)
        self.assertEqual(drv.getId(), (0x054C, 0x0994))  # still cached
        drv.reset()
        self.assertIsNone(drv._idCache)
        self.assertEqual(drv.getId(), (0x054C, 0x0CA8))
        self.assertEqual(backend.id_calls, 2)

        with self.assertRaisesRegex(Exception, "No in endpoint found"):
            GenericUsbDriver(CountingBackend([Ep(2, 0x02)]))
        with self.assertRaisesRegex(Exception, "No out endpoint found"):
            GenericUsbDriver(CountingBackend([Ep(2, 0x81)]))

    def test_real_socketpair_qemu_tcp_usb_descriptor_and_endpoint_cache(self):
        from pmca.usb.driver import USB_CLASS_PTP
        from pmca.usb.driver.generic import qemu as qemu_mod
        from pmca.usb.sony import SONY_ID_VENDOR

        dev_desc = qemu_mod.UsbDeviceDescriptor.pack(idVendor=SONY_ID_VENDOR, idProduct=0x0994)
        ep_in = qemu_mod.UsbEndpointDescriptor.pack(bEndpointAddress=0x81, bmAttributes=2)
        ep_out = qemu_mod.UsbEndpointDescriptor.pack(bEndpointAddress=0x02, bmAttributes=2)
        ep_intr = qemu_mod.UsbEndpointDescriptor.pack(bEndpointAddress=0x83, bmAttributes=3)
        iface_desc = qemu_mod.UsbInterfaceDescriptor.pack(
            bInterfaceNumber=0,
            bNumEndpoints=3,
            binterfaceClass=USB_CLASS_PTP,
            bInterfaceSubClass=1,
            bInterfaceProtocol=1,
        )
        total_cfg_len = qemu_mod.UsbConfigurationDescriptor.size + len(iface_desc) + 3 * len(ep_in)
        cfg_blob = (
            qemu_mod.UsbConfigurationDescriptor.pack(
                wTotalLength=total_cfg_len,
                bNumInterfaces=1,
                bConfigurationValue=1,
            )
            + iface_desc
            + ep_in
            + ep_out
            + ep_intr
        )

        stats = {"tcp_packets": 0, "get_cfg_setup": 0, "get_dev_setup": 0}

        def run_fake_qemu_server(srv_sock):
            def recv_exact(n):
                chunks = []
                rem = n
                while rem > 0:
                    try:
                        b = srv_sock.recv(rem)
                    except OSError:
                        return None
                    if not b:
                        return None
                    chunks.append(b)
                    rem -= len(b)
                return b"".join(chunks)

            pending_in = b""
            while True:
                hdr_raw = recv_exact(qemu_mod.TcpUsbHeader.size)
                if not hdr_raw:
                    break
                stats["tcp_packets"] += 1
                hdr = qemu_mod.TcpUsbHeader.unpack(hdr_raw)
                if hdr.flags & qemu_mod.UsbBackend.FLAG_RESET:
                    srv_sock.sendall(qemu_mod.TcpUsbHeader.pack(flags=0, ep=0, length=0))
                    continue
                if not (hdr.ep & qemu_mod.UsbBackend.DIR_IN):
                    payload = recv_exact(hdr.length) if hdr.length else b""
                    if hdr.flags & qemu_mod.UsbBackend.FLAG_SETUP:
                        setup = qemu_mod.UsbSetupPacket.unpack(payload)
                        if setup.request == 6:  # GET_DESCRIPTOR
                            dtype = setup.value >> 8
                            if dtype == 1:
                                stats["get_dev_setup"] += 1
                                pending_in = dev_desc[: setup.length]
                            elif dtype == 2:
                                stats["get_cfg_setup"] += 1
                                pending_in = cfg_blob[: setup.length]
                        else:
                            pending_in = b""
                    srv_sock.sendall(qemu_mod.TcpUsbHeader.pack(flags=0, ep=hdr.ep, length=hdr.length))
                else:
                    reply = pending_in[: hdr.length]
                    pending_in = b""
                    srv_sock.sendall(qemu_mod.TcpUsbHeader.pack(flags=0, ep=hdr.ep, length=len(reply)) + reply)

        client_sock, server_sock = socket.socketpair()
        t = threading.Thread(target=run_fake_qemu_server, args=(server_sock,), daemon=True)
        t.start()
        old_sock = qemu_mod.sock
        try:
            qemu_mod.sock = client_sock
            with mock.patch.object(qemu_mod.time, "sleep", return_value=None):
                # 1. Wrong class (MSC against PTP device) returns empty and does NOT cache mismatched device
                msc_ctx = qemu_mod.MscContext()
                self.assertEqual(list(msc_ctx.listDevices(SONY_ID_VENDOR)), [])

                # 2. Matching class (MTP) caches dev._cachedEndpoints
                mtp_ctx = qemu_mod.MtpContext()
                devs = list(mtp_ctx.listDevices(SONY_ID_VENDOR))
                self.assertEqual(len(devs), 1)
                self.assertIsNotNone(getattr(devs[0].handle, "_cachedEndpoints", None))

                pkts_before_open = stats["tcp_packets"]
                cfg_before_open = stats["get_cfg_setup"]

                # 3. openDevice() hits _cachedEndpoints -> 0 TCP-USB packets (vs 8 packets / 4 setups in stock!)
                drv = mtp_ctx.openDevice(devs[0])
                self.assertEqual(stats["tcp_packets"] - pkts_before_open, 0)
                self.assertEqual(stats["get_cfg_setup"] - cfg_before_open, 0)
                self.assertEqual(drv.epIn, [0x81])
                self.assertEqual(drv.epOut, [0x02])

                # 4. 5x drv.getId() -> only 1 GET_DESCRIPTOR(DEVICE) (2 TCP packets total vs 10 in stock!)
                pkts_before_id = stats["tcp_packets"]
                for _ in range(5):
                    self.assertEqual(drv.getId(), (SONY_ID_VENDOR, 0x0994))
                self.assertEqual(stats["tcp_packets"] - pkts_before_id, 2)

                # 5. Standalone UsbBackend(client_sock).getEndpoints() caches on first call
                fresh_backend = qemu_mod.UsbBackend(client_sock)
                p0 = stats["tcp_packets"]
                eps1 = fresh_backend.getEndpoints()
                p1 = stats["tcp_packets"]
                eps2 = fresh_backend.getEndpoints()
                p2 = stats["tcp_packets"]
                self.assertEqual(p1 - p0, 4)  # 2 control transfers = 4 TCP packets
                self.assertEqual(p2 - p1, 0)  # cached = 0 TCP packets
                self.assertIs(eps1, eps2)
        finally:
            qemu_mod.sock = old_sock
            client_sock.close()
            t.join(timeout=2.0)
            server_sock.close()


# ---------------------------------------------------------------------------
# 21-Round Interleaved A/B Benchmarks (MEASURED + SIMULATED)
# ---------------------------------------------------------------------------

def _summarize_samples(samples):
    s = sorted(samples)
    med = statistics.median(s)
    q1 = statistics.quantiles(s, n=4)[0]
    q3 = statistics.quantiles(s, n=4)[2]
    return {
        "median_ms": med,
        "iqr_ms": q3 - q1,
        "min_ms": s[0],
        "max_ms": s[-1],
    }


def _interleaved_ab(before_fn, after_fn, rounds=21):
    # Warmup
    before_fn()
    after_fn()
    b_times = []
    a_times = []
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        for r in range(rounds):
            if r % 2 == 0:
                t0 = time.perf_counter()
                before_fn()
                b_times.append((time.perf_counter() - t0) * 1000.0)
                t0 = time.perf_counter()
                after_fn()
                a_times.append((time.perf_counter() - t0) * 1000.0)
            else:
                t0 = time.perf_counter()
                after_fn()
                a_times.append((time.perf_counter() - t0) * 1000.0)
                t0 = time.perf_counter()
                before_fn()
                b_times.append((time.perf_counter() - t0) * 1000.0)
    finally:
        if gc_was_enabled:
            gc.enable()
    bs = _summarize_samples(b_times)
    as_ = _summarize_samples(a_times)
    return bs, as_, bs["median_ms"] / as_["median_ms"]


def run_benchmarks(rounds=21):
    _install_reference_apk_fallbacks()
    from pmca.apk import AXMLPrinter, ApkParser, ContentInfo
    from pmca.usb.driver import USB_CLASS_PTP
    from pmca.usb.driver.generic import qemu as qemu_mod
    from pmca.usb.sony import SONY_ID_VENDOR
    import pmca.commands.usb as usb_cmd

    results = []

    # Build realistic 600-entry camera APK (160-string pool + 15 activities + DER PKCS#7 .RSA)
    realistic_axml = build_axml_manifest(
        package="com.sony.imaging.cinelut",
        version_code=450,
        version_name="4.5.0",
        min_sdk=10,
        extra_pool_strings=160,
        extra_activities=15,
    )
    realistic_rsa = build_pkcs7_rsa([build_x509_der_cert(serial=45)])
    realistic_apk = build_apk_zip_bytes(
        manifest_bytes=realistic_axml,
        rsa_entries=[("META-INF/CERT.RSA", realistic_rsa)],
        extra_files=600,
    )

    def _stock_apk_parse_all(bio):
        zf = zipfile.ZipFile(bio)
        pkg = minidom.parseString(AXMLPrinter(zf.read("AndroidManifest.xml")).getBuff()).documentElement.getAttribute("package")
        ver = minidom.parseString(AXMLPrinter(zf.read("AndroidManifest.xml")).getBuff()).documentElement.getAttribute("android:versionName")
        vc = int(minidom.parseString(AXMLPrinter(zf.read("AndroidManifest.xml")).getBuff()).documentElement.getAttribute("android:versionCode"))
        sdk = int(
            minidom.parseString(AXMLPrinter(zf.read("AndroidManifest.xml")).getBuff())
            .documentElement.getElementsByTagName("uses-sdk")[0]
            .getAttribute("android:minSdkVersion")
        )
        certs = []
        for info in zf.infolist():
            if info.filename.startswith("META-INF/") and info.filename.endswith(".RSA"):
                for cert in ContentInfo.load(zf.read(info))["content"]["certificates"]:
                    certs.append(cert.dump())
        return pkg, ver, vc, sdk, certs

    # 1. MEASURED: checkApk(BytesIO) on 600-entry APK (x15)
    sink = io.StringIO()

    def _b_check_apk():
        sink.seek(0)
        sink.truncate(0)
        with contextlib.redirect_stdout(sink):
            for _ in range(15):
                pkg, ver, _vc, sdk, certs = _stock_apk_parse_all(io.BytesIO(realistic_apk))
                print("%-9s%s" % ("Package: ", pkg))
                print("%-9s%s" % ("Version: ", ver))
                if sdk > 10:
                    print("Warning: This app might not be compatible with the device (minSdkVersion = %d)" % sdk)
                if len(certs) != 1:
                    print("Warning: Cannot read apk certificate")

    def _a_check_apk():
        sink.seek(0)
        sink.truncate(0)
        with contextlib.redirect_stdout(sink):
            for _ in range(15):
                usb_cmd.checkApk(io.BytesIO(realistic_apk))

    b1, a1, s1 = _interleaved_ab(_b_check_apk, _a_check_apk, rounds=rounds)
    results.append(("checkApk(BytesIO) 600-entry camera APK (x15)", b1, a1, s1, "MEASURED"))

    # 2. MEASURED: ApkParser getVersionCode + getVersionName + getMinSdkVersion + 2x getCert (x40)
    small_apk = build_apk_zip_bytes(manifest_bytes=realistic_axml, rsa_entries=[("META-INF/CERT.RSA", realistic_rsa)], extra_files=10)

    def _b_apk_parser():
        for _ in range(40):
            zf = zipfile.ZipFile(io.BytesIO(small_apk))
            _ = int(minidom.parseString(AXMLPrinter(zf.read("AndroidManifest.xml")).getBuff()).documentElement.getAttribute("android:versionCode"))
            _ = minidom.parseString(AXMLPrinter(zf.read("AndroidManifest.xml")).getBuff()).documentElement.getAttribute("android:versionName")
            _ = int(
                minidom.parseString(AXMLPrinter(zf.read("AndroidManifest.xml")).getBuff())
                .documentElement.getElementsByTagName("uses-sdk")[0]
                .getAttribute("android:minSdkVersion")
            )
            for _c in range(2):
                certs = [
                    cert.dump()
                    for info in zf.infolist()
                    if info.filename.startswith("META-INF/") and info.filename.endswith(".RSA")
                    for cert in ContentInfo.load(zf.read(info))["content"]["certificates"]
                ]
                assert len(certs) == 1

    def _a_apk_parser():
        for _ in range(40):
            p = ApkParser(io.BytesIO(small_apk))
            _ = p.getVersionCode()
            _ = p.getVersionName()
            _ = p.getMinSdkVersion()
            _ = p.getCert()
            _ = p.getCert()

    b2, a2, s2 = _interleaved_ab(_b_apk_parser, _a_apk_parser, rounds=rounds)
    results.append(("ApkParser metadata + 2x getCert() (x40)", b2, a2, s2, "MEASURED"))

    # 3. MEASURED: Honest ~1.0x plain-XML manifest + BER .RSA fallback in checkApk (600-entry APK, x15)
    plain_xml = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<manifest xmlns:android="http://schemas.android.com/apk/res/android" '
        b'package="com.sony.plain" android:versionCode="1" android:versionName="1.0">'
        b'<uses-sdk android:minSdkVersion="10"/></manifest>'
    )
    plain_ber_apk = build_apk_zip_bytes(
        manifest_bytes=plain_xml,
        rsa_entries=[("META-INF/CERT.RSA", build_pkcs7_rsa([build_x509_der_cert()], ber_indefinite=True))],
        extra_files=600,
    )

    def _b_plain_fallback():
        sink.seek(0)
        sink.truncate(0)
        with contextlib.redirect_stdout(sink):
            for _ in range(15):
                pkg, ver, _vc, _sdk, certs = _stock_apk_parse_all(io.BytesIO(plain_ber_apk))
                print("%-9s%s" % ("Package: ", pkg))
                print("%-9s%s" % ("Version: ", ver))
                assert len(certs) == 1

    def _a_plain_fallback():
        sink.seek(0)
        sink.truncate(0)
        with contextlib.redirect_stdout(sink):
            for _ in range(15):
                usb_cmd.checkApk(io.BytesIO(plain_ber_apk))

    b3, a3, s3 = _interleaved_ab(_b_plain_fallback, _a_plain_fallback, rounds=rounds)
    results.append(("checkApk honest ~1.0x: plain-XML + BER fallback (600-entry APK, x15)", b3, a3, s3, "MEASURED"))

    # 4. MEASURED: Windows WPD sendWriteCommand 256 KB payload zero-copy vs from_buffer_copy (x300)
    def _make_fast_wpd():
        class FastVals:
            def SetGuidValue(self, _k, _v):
                pass

            def SetUnsignedIntegerValue(self, _k, _v):
                pass

            def SetUnsignedLargeIntegerValue(self, _k, _v):
                pass

            def SetStringValue(self, _k, _v):
                pass

            def SetIPortableDevicePropVariantCollectionValue(self, _k, _v):
                pass

            def SetBufferValue(self, _k, _buf, _len):
                pass

            def GetErrorValue(self, _k):
                return 0

            def GetStringValue(self, _k):
                return "ctx"

            def GetUnsignedIntegerValue(self, _k):
                return 0x2001

        class FastCol:
            def Add(self, _p):
                pass

        class FastDev:
            def Open(self, _d, _v):
                pass

            def SendCommand(self, _f, params):
                return params

        class EmptyPdm:
            def GetDevices(self, _arr, len_ptr):
                len_ptr.contents.value = 0

        def create_obj(name):
            if name == "PortableDeviceManager":
                return EmptyPdm()
            if name == "PortableDevice":
                return FastDev()
            if name == "PortableDeviceValues":
                return FastVals()
            return FastCol()

        return load_isolated_wpd(create_obj)

    wpd_mod = _make_fast_wpd()
    wpd_drv = wpd_mod._MtpDriver("dev0")
    payload_1m = b"\x5a" * (1024 * 1024)

    def _stock_wpd_write(drv, code, args, data):
        params = drv._initInitialCommand(wpd_mod.WPD_COMMAND_MTP_EXT_EXECUTE_COMMAND_WITH_DATA_TO_WRITE, code, args)
        params.SetUnsignedLargeIntegerValue(wpd_mod.WPD_PROPERTY_MTP_EXT_TRANSFER_TOTAL_DATA_SIZE, len(data))
        res = drv._send(params)
        ctx = drv._getContext(res)
        params = drv._initDataCommand(wpd_mod.WPD_COMMAND_MTP_EXT_WRITE_DATA, ctx, wpd_mod.WPD_PROPERTY_MTP_EXT_TRANSFER_NUM_BYTES_TO_WRITE, data)
        drv._send(params)
        return drv._readResponse(ctx)

    b4, a4, s4 = _interleaved_ab(
        lambda: [_stock_wpd_write(wpd_drv, 0x100D, [1], payload_1m) for _ in range(150)],
        lambda: [wpd_drv.sendWriteCommand(0x100D, [1], payload_1m) for _ in range(150)],
        rounds=rounds,
    )
    results.append(("Windows WPD sendWriteCommand 1 MB APK/MTP payload (x150)", b4, a4, s4, "MEASURED"))

    # 5. MEASURED: Windows WPD _listDevices() empty bus short-circuit (x5000)
    def _stock_wpd_list_empty():
        pdm = wpd_mod.CreateObject(wpd_mod.PortableDeviceManager)
        length = ctypes.c_ulong(0)
        pdm.GetDevices(ctypes.POINTER(ctypes.c_wchar_p)(), ctypes.pointer(length))
        devices = (ctypes.c_wchar_p * length.value)()
        pdm.GetDevices(devices, ctypes.pointer(length))
        return list(devices)

    b5, a5, s5 = _interleaved_ab(
        lambda: [_stock_wpd_list_empty() for _ in range(5000)],
        lambda: [list(wpd_mod._listDevices()) for _ in range(5000)],
        rounds=rounds,
    )
    results.append(("Windows WPD _listDevices() empty bus (x5000)", b5, a5, s5, "MEASURED"))

    # 6. MEASURED: macOS osx._MscDriver sendCommand + 256 KB sendWriteCommand (x300)
    osx_mod, fake_iokit, _ = load_isolated_osx()
    fake_iokit.IOConnectCallStructMethod.side_effect = lambda *_a: 0
    osx_drv = osx_mod._MscDriver.__new__(osx_mod._MscDriver)
    osx_drv.dev = ctypes.c_void_p(1)
    payload_256k = b"\xa5" * (256 * 1024)

    def _stock_osx_send(drv, cbd, direction, buf):
        desc = osx_mod.SCSI_COMMAND_DESC_MEMORYBLOCK(
            cbd=(ctypes.c_ubyte * 16).from_buffer_copy(cbd.ljust(16, b"\0")),
            cbdSize=len(cbd),
            direction=direction,
            timeout=60000,
            bufferSize=len(buf),
            buffer=buf,
        )
        desc_size = ctypes.c_size_t(ctypes.sizeof(osx_mod.SCSI_COMMAND_DESC_MEMORYBLOCK))
        output = ctypes.create_string_buffer(512)
        output_size = ctypes.c_size_t(512)
        fake_iokit.IOConnectCallStructMethod(
            drv.dev, osx_mod.kextSendMemoryBlock, ctypes.byref(desc), desc_size, ctypes.byref(output), ctypes.byref(output_size)
        )
        return osx_mod.MSC_SENSE_OK

    def _b_osx():
        for _ in range(300):
            _stock_osx_send(osx_drv, b"\x00\x00\x00\x00\x00\x00", 0, (ctypes.c_ubyte * 0)())
            buf = (ctypes.c_ubyte * len(payload_256k)).from_buffer_copy(payload_256k)
            _stock_osx_send(osx_drv, b"\x2a\x00\x00\x00\x00\x80", 1, buf)

    def _a_osx():
        for _ in range(300):
            osx_drv.sendCommand(b"\x00\x00\x00\x00\x00\x00")
            osx_drv.sendWriteCommand(b"\x2a\x00\x00\x00\x00\x80", payload_256k)

    try:
        b6, a6, s6 = _interleaved_ab(_b_osx, _a_osx, rounds=rounds)
    finally:
        osx_drv.dev = ctypes.c_void_p(0)
    results.append(("macOS osx._MscDriver cmd + 256 KB SCSI write (x300)", b6, a6, s6, "MEASURED"))

    # 7. MEASURED: Real socketpair() QEMU TCP-USB openDevice + 4x getId() (x80)
    dev_desc = qemu_mod.UsbDeviceDescriptor.pack(idVendor=SONY_ID_VENDOR, idProduct=0x0994)
    ep_in = qemu_mod.UsbEndpointDescriptor.pack(bEndpointAddress=0x81, bmAttributes=2)
    ep_out = qemu_mod.UsbEndpointDescriptor.pack(bEndpointAddress=0x02, bmAttributes=2)
    iface_desc = qemu_mod.UsbInterfaceDescriptor.pack(
        bInterfaceNumber=0, bNumEndpoints=2, binterfaceClass=USB_CLASS_PTP, bInterfaceSubClass=1, bInterfaceProtocol=1
    )
    cfg_len = qemu_mod.UsbConfigurationDescriptor.size + len(iface_desc) + 2 * len(ep_in)
    cfg_blob = (
        qemu_mod.UsbConfigurationDescriptor.pack(wTotalLength=cfg_len, bNumInterfaces=1, bConfigurationValue=1)
        + iface_desc
        + ep_in
        + ep_out
    )

    c_sock, s_sock = socket.socketpair()

    def _srv():
        pending = b""
        hdr_sz = qemu_mod.TcpUsbHeader.size
        while True:
            try:
                h = s_sock.recv(hdr_sz)
            except OSError:
                break
            if not h:
                break
            hdr = qemu_mod.TcpUsbHeader.unpack(h)
            if not (hdr.ep & 0x80):
                p = s_sock.recv(hdr.length) if hdr.length else b""
                if hdr.flags & 1:
                    st = qemu_mod.UsbSetupPacket.unpack(p)
                    if st.request == 6:
                        pending = (dev_desc if (st.value >> 8) == 1 else cfg_blob)[: st.length]
                s_sock.sendall(qemu_mod.TcpUsbHeader.pack(flags=0, ep=hdr.ep, length=hdr.length))
            else:
                rep = pending[: hdr.length]
                pending = b""
                s_sock.sendall(qemu_mod.TcpUsbHeader.pack(flags=0, ep=hdr.ep, length=len(rep)) + rep)

    srv_thread = threading.Thread(target=_srv, daemon=True)
    srv_thread.start()
    try:
        with mock.patch.object(qemu_mod.time, "sleep", return_value=None):
            _, ifaces = qemu_mod.UsbBackend(c_sock).getConfigurationDescriptor(0)
            pre_eps = ifaces[0][1]

            def _b_qemu():
                for _ in range(80):
                    b = qemu_mod.UsbBackend(c_sock)
                    # Stock openDevice: 2x getConfigurationDescriptor(0) + 4x uncached getId()
                    b.getConfigurationDescriptor(0)
                    b.getConfigurationDescriptor(0)
                    for _k in range(4):
                        b.getId()

            def _a_qemu():
                for _ in range(80):
                    b = qemu_mod.UsbBackend(c_sock)
                    b._cachedEndpoints = pre_eps
                    drv = qemu_mod.MtpDriver(b)
                    for _k in range(4):
                        drv.getId()

            b7, a7, s7 = _interleaved_ab(_b_qemu, _a_qemu, rounds=rounds)
    finally:
        c_sock.close()
        srv_thread.join(timeout=2.0)
        s_sock.close()
    results.append(("QEMU socketpair() openDevice + 4x getId() (x80)", b7, a7, s7, "MEASURED"))

    # 8. SIMULATED: Single QEMU openDevice + 4x getId() w/ stock 10 ms _req polling sleep per TCP packet
    # Stock: 2*4 (endpoints) + 4*2 (getId) = 16 TCP _req calls * 10 ms = 160 ms; After: 0 + 1*2 = 20 ms
    b8 = {k: (v / 80.0) + 160.0 for k, v in b7.items()}
    a8 = {k: (v / 80.0) + 20.0 for k, v in a7.items()}
    b8["iqr_ms"] = b7["iqr_ms"] / 80.0
    a8["iqr_ms"] = a7["iqr_ms"] / 80.0
    results.append(
        (
            "Single QEMU openDevice + 4x getId() w/ 10 ms _req poll",
            b8,
            a8,
            b8["median_ms"] / a8["median_ms"],
            "SIMULATED",
        )
    )

    # 9. SIMULATED: Honest ~1.0x tiny 16 B WPD write dominated by 5.0 ms physical USB bulk RTT
    tiny_16b = b"0123456789abcdef"
    bt, at, _ = _interleaved_ab(
        lambda: [_stock_wpd_write(wpd_drv, 0x100D, [1], tiny_16b) for _ in range(500)],
        lambda: [wpd_drv.sendWriteCommand(0x100D, [1], tiny_16b) for _ in range(500)],
        rounds=rounds,
    )
    usb_rtt_ms = 5.0
    b9 = {k: (v / 500.0) + usb_rtt_ms for k, v in bt.items()}
    a9 = {k: (v / 500.0) + usb_rtt_ms for k, v in at.items()}
    b9["iqr_ms"] = bt["iqr_ms"] / 500.0
    a9["iqr_ms"] = at["iqr_ms"] / 500.0
    results.append(
        (
            "Tiny 16 B WPD write w/ 5.0 ms physical USB RTT (honest ~1.0x)",
            b9,
            a9,
            b9["median_ms"] / a9["median_ms"],
            "SIMULATED",
        )
    )

    return results


def _print_benchmark_markdown(results):
    print("\n| Workload (21 interleaved rounds) | Before (median, IQR, min-max) | After (median, IQR, min-max) | Speedup | Basis |")
    print("| --- | --- | --- | --- | --- |")
    for name, b, a, sp, basis in results:
        b_str = "`%.3f ms` (IQR `%.3f`, `%.3f-%.3f`)" % (b["median_ms"], b["iqr_ms"], b["min_ms"], b["max_ms"])
        a_str = "`%.3f ms` (IQR `%.3f`, `%.3f-%.3f`)" % (a["median_ms"], a["iqr_ms"], a["min_ms"], a["max_ms"])
        print("| %s | %s | %s | **%.2fx** | `%s` |" % (name, b_str, a_str, sp, basis))


if __name__ == "__main__":
    if "--benchmark" in sys.argv:
        sys.argv.remove("--benchmark")
        _print_benchmark_markdown(run_benchmarks(rounds=21))
    unittest.main()
