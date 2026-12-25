"""Unit tests and 21-round interleaved benchmarks for PMCA packages.xml, MTP DeviceInfo, and XPD parsing.

SAFETY: Hard-blocks all real USB / libusb modules in sys.modules BEFORE adding vendor/
to sys.path or importing any project modules, guaranteeing zero hardware access.
"""

import binascii
import configparser
import gc
import hashlib
import hmac
import io
import os
import statistics
import struct
import sys
import time
import types
import unittest
from xml.dom import minidom
from xml.etree import ElementTree as ET
from xml.parsers import expat


def _block_real_usb(*_args, **_kwargs):
    raise RuntimeError("REAL USB BLOCKED")


def _install_usb_blockers():
    usb_mod = types.ModuleType("usb")
    usb_core = types.ModuleType("usb.core")
    usb_util = types.ModuleType("usb.util")
    usb_backend = types.ModuleType("usb.backend")
    usb_libusb1 = types.ModuleType("usb.backend.libusb1")
    usb_libusb0 = types.ModuleType("usb.backend.libusb0")
    usb_openusb = types.ModuleType("usb.backend.openusb")
    libusb_pkg = types.ModuleType("libusb_package")

    class FakeUSBError(OSError):
        pass

    usb_core.USBError = FakeUSBError
    usb_core.find = _block_real_usb
    usb_util.dispose_resources = _block_real_usb
    usb_util.endpoint_direction = _block_real_usb
    usb_util.endpoint_type = _block_real_usb
    usb_libusb1.get_backend = _block_real_usb
    usb_libusb0.get_backend = _block_real_usb
    usb_openusb.get_backend = _block_real_usb
    libusb_pkg.get_libusb1_backend = _block_real_usb
    libusb_pkg.find = _block_real_usb

    usb_mod.core = usb_core
    usb_mod.util = usb_util
    usb_mod.backend = usb_backend
    usb_backend.libusb1 = usb_libusb1
    usb_backend.libusb0 = usb_libusb0
    usb_backend.openusb = usb_openusb

    sys.modules.update(
        {
            "usb": usb_mod,
            "usb.core": usb_core,
            "usb.util": usb_util,
            "usb.backend": usb_backend,
            "usb.backend.libusb1": usb_libusb1,
            "usb.backend.libusb0": usb_libusb0,
            "usb.backend.openusb": usb_openusb,
            "libusb_package": libusb_pkg,
        }
    )


def _install_optional_pure_stdlib_stubs():
    """Provide stdlib-backed stubs when optional third-party packages are absent."""
    try:
        import Cryptodome.Hash.HMAC  # noqa: F401
        import Cryptodome.Hash.SHA256  # noqa: F401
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


_install_usb_blockers()
_install_optional_pure_stdlib_stubs()

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR_DIR = os.path.join(REPO_ROOT, "vendor")
for _p in (VENDOR_DIR, REPO_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from pmca import xpd  # noqa: E402
from pmca.platform.android import AndroidInterface  # noqa: E402
from pmca.usb import MtpDevice, MtpDeviceInfo  # noqa: E402
from pmca.util import parse8, parse16le, parse32le  # noqa: E402


# ---------------------------------------------------------------------------
# Stock reference implementations (verbatim logic from base b3fcd71)
# ---------------------------------------------------------------------------


def _stock_patch_xml(xml_data, package_name, cert_key):
    xml = minidom.parseString(xml_data)

    package_elements_by_name = {}
    cert_keys_by_index = {}
    defined_cert_indexes_by_name = {}
    dependant_cert_elements_by_index = {}
    for package_element in xml.getElementsByTagName("package"):
        name = package_element.getAttribute("name")
        package_elements_by_name[name] = package_element
        for cert_element in package_element.getElementsByTagName("sigs")[0].getElementsByTagName("cert"):
            index = int(cert_element.getAttribute("index"))
            if cert_element.hasAttribute("key"):
                cert_keys_by_index[index] = cert_element.getAttribute("key")
                defined_cert_indexes_by_name.setdefault(name, []).append(index)
            else:
                dependant_cert_elements_by_index.setdefault(index, []).append(cert_element)

    if package_name in package_elements_by_name:
        package_element = package_elements_by_name[package_name]
        package_element.setAttribute("version", "0")

        sigs = xml.createElement("sigs")
        sigs.setAttribute("count", "1")
        cert = xml.createElement("cert")
        cert.setAttribute("index", str(max(cert_keys_by_index.keys()) + 1))
        cert.setAttribute("key", binascii.hexlify(cert_key).decode("ascii"))
        sigs.appendChild(cert)
        package_element.replaceChild(sigs, package_element.getElementsByTagName("sigs")[0])

        for idx in defined_cert_indexes_by_name.get(package_name, []):
            for elem in dependant_cert_elements_by_index.get(idx, [])[:1]:
                elem.setAttribute("key", cert_keys_by_index[idx])

        return xml.toxml("utf-8")
    return None


def _stock_parse_string(data, offset):
    length = parse8(data[offset : offset + 1])
    offset += 1
    end = offset + 2 * length
    return end, data[offset:end].decode("utf16")[:-1]


def _stock_parse_int_array(data, offset):
    length = parse32le(data[offset : offset + 4])
    offset += 4
    end = offset + 2 * length
    return end, [parse16le(data[o : o + 2]) for o in range(offset, end, 2)]


def _stock_parse_device_info(data):
    offset = 8
    offset, vendor_extension = _stock_parse_string(data, offset)
    offset += 2

    offset, operations_supported = _stock_parse_int_array(data, offset)
    offset, _events_supported = _stock_parse_int_array(data, offset)
    offset, _device_properties_supported = _stock_parse_int_array(data, offset)
    offset, _capture_formats = _stock_parse_int_array(data, offset)
    offset, _image_formats = _stock_parse_int_array(data, offset)

    offset, manufacturer = _stock_parse_string(data, offset)
    offset, model = _stock_parse_string(data, offset)
    offset, _version = _stock_parse_string(data, offset)
    offset, serial = _stock_parse_string(data, offset)

    return MtpDeviceInfo(manufacturer, model, serial, set(operations_supported), vendor_extension)


def _stock_xpd_parse(data):
    config = configparser.ConfigParser()
    config.optionxform = str
    config.read_file(io.StringIO(data.decode("latin1")))
    return dict(config.items(xpd.constants.sectionName))


# ---------------------------------------------------------------------------
# Canonical DOM and fixture builders
# ---------------------------------------------------------------------------


def _canonicalize_minidom_node(node):
    if node.nodeType == node.ELEMENT_NODE:
        attrs = tuple(sorted(node.attributes.items()))
        children = []
        text_buf = []
        for child in node.childNodes:
            if child.nodeType in (child.TEXT_NODE, child.CDATA_SECTION_NODE):
                text_buf.append(child.data)
            elif child.nodeType == child.ELEMENT_NODE:
                stripped = "".join(text_buf).strip()
                if stripped:
                    children.append(("TEXT", stripped))
                text_buf = []
                children.append(_canonicalize_minidom_node(child))
        stripped = "".join(text_buf).strip()
        if stripped:
            children.append(("TEXT", stripped))
        return ("EL", node.tagName, attrs, tuple(children))
    raise AssertionError("Unexpected nodeType: %r" % (node.nodeType,))


def _canonical_dom(xml_bytes):
    assert isinstance(xml_bytes, bytes), f"Expected bytes output, got {type(xml_bytes)}"
    doc = minidom.parseString(xml_bytes)
    ET.fromstring(xml_bytes)
    return _canonicalize_minidom_node(doc.documentElement)


def _build_120_packages_xml(include_false_positive_item=False):
    lines = [
        "<?xml version='1.0' encoding='utf-8' standalone='yes' ?>",
        "<packages>",
        '  <permissions>',
        '    <item name="android.permission.CAMERA" package="android" protection="1" />',
        '    <item name="com.sony.scalar.permission.AVINDEX" package="android" />',
    ]
    if include_false_positive_item:
        lines.append(
            '    <item name="com.sony.scalar.app.absenttarget" package="android" protection="2" />'
        )
    lines.append("  </permissions>")
    lines.append('  <shared-user name="android.uid.system" userId="1000">')
    lines.append('    <sigs count="1">')
    lines.append('      <cert index="999" key="' + ("ee" * 64) + '" />')
    lines.append("    </sigs>")
    lines.append("  </shared-user>")

    for i in range(120):
        pkg_name = f"com.sony.scalar.app.pkg{i:03d}"
        cert_idx = i // 4
        define_key = (i % 4) == 0
        lines.append(
            f'  <package name="{pkg_name}" codePath="/data/app/app-{i}.apk" '
            f'nativeLibraryPath="/data/data/{pkg_name}/lib" flags="1" '
            f'ft="142b8d72800" it="142b8d72800" ut="142b8d72800" '
            f'version="{100 + i}" userId="{10000 + i}">'
        )
        lines.append('    <sigs count="1">')
        if define_key:
            hex_key = hashlib.sha256(f"cert-{cert_idx}".encode("ascii")).hexdigest() * 4
            lines.append(f'      <cert index="{cert_idx}" key="{hex_key}" />')
        else:
            lines.append(f'      <cert index="{cert_idx}" />')
        lines.append("    </sigs>")
        lines.append("    <perms>")
        for p in range(14):
            lines.append(
                f'      <item name="android.permission.PERM_{p:02d}" granted="true" flags="0" />'
            )
        lines.append("    </perms>")
        lines.append("  </package>")

    lines.append("</packages>")
    return "\n".join(lines).encode("utf-8")


def _encode_mtp_str(text, trailing_nul=True):
    if text is None:
        return b"\x00"
    if trailing_nul:
        raw = (text + "\x00").encode("utf-16-le")
    else:
        raw = text.encode("utf-16-le")
    count = len(raw) // 2
    return struct.pack("B", count) + raw


def _encode_mtp_u16_array(values):
    return struct.pack("<I%dH" % len(values), len(values), *values)


def _build_ilce7c_device_info():
    # 501 total uint16 codes across the 5 PTP arrays: 130 + 60 + 300 + 3 + 8 = 501
    ops = [0x1001 + i for i in range(90)] + [0x9201 + i for i in range(40)]
    events = [0x4001 + i for i in range(40)] + [0xC201 + i for i in range(20)]
    props = [0x5001 + i for i in range(120)] + [0xD201 + i for i in range(180)]
    cap_fmts = [0x3801, 0xB101, 0xB301]
    img_fmts = [0x3001, 0x3800, 0x3801, 0x3804, 0x3807, 0x380D, 0xB101, 0xB301]
    assert len(ops) + len(events) + len(props) + len(cap_fmts) + len(img_fmts) == 501
    return (
        struct.pack("<HHI", 100, 0x00000006, 100)
        + _encode_mtp_str("sony.net/SEN_PRXY_MSG:1.0;sony.net/RC_EXT:1.0")
        + struct.pack("<H", 0x0000)
        + _encode_mtp_u16_array(ops)
        + _encode_mtp_u16_array(events)
        + _encode_mtp_u16_array(props)
        + _encode_mtp_u16_array(cap_fmts)
        + _encode_mtp_u16_array(img_fmts)
        + _encode_mtp_str("Sony Corporation")
        + _encode_mtp_str("ILCE-7C")
        + _encode_mtp_str("2.00")
        + _encode_mtp_str("3012345")
    )


class _DummyMtpDriver:
    def reset(self):
        pass

    def sendCommand(self, code, args):
        return MtpDevice.PTP_RC_OK

    def sendReadCommand(self, code, args):
        return MtpDevice.PTP_RC_OK, _build_ilce7c_device_info()


# ---------------------------------------------------------------------------
# Unit tests
# ---------------------------------------------------------------------------


class UsbSafetyBlockerTests(unittest.TestCase):
    def test_real_usb_modules_are_hard_blocked(self):
        expected = (
            "usb",
            "usb.core",
            "usb.util",
            "usb.backend",
            "usb.backend.libusb1",
            "usb.backend.libusb0",
            "usb.backend.openusb",
            "libusb_package",
        )
        for mod_name in expected:
            self.assertIn(mod_name, sys.modules)
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.core"].find()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.backend.libusb1"].get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.backend.libusb0"].get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.backend.openusb"].get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["libusb_package"].get_libusb1_backend()


class AndroidPackagesXmlPatchTests(unittest.TestCase):
    def setUp(self):
        self.android = AndroidInterface(backend=None)
        self.new_cert = b"\x30\x82\x01\x22\xde\xad\xbe\xef\xca\xfe\xba\xbe" * 4

    def _assert_matches_stock_dom(self, raw_xml, pkg_name, cert_bytes=None):
        cert = self.new_cert if cert_bytes is None else cert_bytes
        expected = _stock_patch_xml(raw_xml, pkg_name, cert)
        actual = self.android.patchXml(raw_xml, pkg_name, cert)
        if expected is None:
            self.assertIsNone(actual)
        else:
            self.assertIsNotNone(actual)
            self.assertEqual(_canonical_dom(actual), _canonical_dom(expected))
        return actual

    def test_120_pkg_absent_fast_reject_and_substring_false_positive_in_item(self):
        xml_120 = _build_120_packages_xml(include_false_positive_item=False)
        self.assertIsNone(self._assert_matches_stock_dom(xml_120, "com.sony.scalar.app.nonexistent"))

        # Substring present inside <permissions><item name="com.sony.scalar.app.absenttarget" .../>
        # and inside a comment, but NOT as any <package name="...">.
        xml_fp = _build_120_packages_xml(include_false_positive_item=True) + (
            b"\n<!-- com.sony.scalar.app.absenttarget -->"
        )
        self.assertIn(b"com.sony.scalar.app.absenttarget", xml_fp)
        self.assertIsNone(self._assert_matches_stock_dom(xml_fp, "com.sony.scalar.app.absenttarget"))

    def test_120_pkg_canonical_dom_equality_across_positions_and_shared_user_ignored(self):
        xml_120 = _build_120_packages_xml()
        # Test first (cert definer), middle (dependent), and last package.
        # Note: <shared-user> has cert index="999" outside <package>, which stock minidom ignores
        # (max index inside <package> is 29, so new index must be 30, not 1000).
        for idx in (0, 1, 60, 61, 116, 119):
            pkg = f"com.sony.scalar.app.pkg{idx:03d}"
            patched = self._assert_matches_stock_dom(xml_120, pkg)
            self.assertIn(b'index="30"', patched)

    def test_shared_cert_migration_first_dependent_only_before_and_after_target(self):
        # Dependent for cert 10 appears BEFORE target; dependents for cert 20 appear AFTER target.
        raw = b"""<?xml version="1.0" encoding="utf-8"?>
<packages>
  <package name="com.dep.before1" version="3">
    <sigs count="1"><cert index="10" /></sigs>
  </package>
  <package name="com.dep.before2" version="4">
    <sigs count="1"><cert index="10"/></sigs>
  </package>
  <package name="com.target.app" version="9">
    <sigs count="2">
      <cert index="10" key="aaaa1111"/>
      <cert index="20" key="bbbb2222"/>
    </sigs>
  </package>
  <package name="com.dep.after1" version="2">
    <sigs count="1"><cert index="20" /></sigs>
  </package>
  <package name="com.dep.after2" version="5">
    <sigs count="1"><cert index="20" /></sigs>
  </package>
  <package name="com.empty.sigs" version="1">
    <sigs count="0"/>
  </package>
</packages>"""
        self._assert_matches_stock_dom(raw, "com.target.app")

    def test_single_quoted_missing_version_utf8_bom_and_quote_aware_gt_in_label(self):
        # Includes UTF-8 BOM, label="a>b", nested version="99" inside single-quoted attribute,
        # single-quoted version='7', and dependent <cert note="c>d" index="1" />.
        cases = [
            b'\xef\xbb\xbf<?xml version="1.0" encoding="utf-8"?>'
            b'<packages>'
            b'<package name="com.sony.gt" label="a>b" desc=\'fake version="99" x/>y\' version=\'7\'>'
            b'<sigs count="1"><cert index="1" key="deadbeef"/></sigs>'
            b'</package>'
            b'<package name="com.sony.dep" label=\'p>q\' version="2">'
            b'<sigs count="1"><cert note="c>d" index="1" /></sigs>'
            b'</package>'
            b'</packages>',
            # Missing version attribute with label="a>b" and trailing space before >
            b'<packages>'
            b'<package name="com.sony.noversion" label="a>b" >'
            b'<sigs count="1"><cert index="4" key="cafebabe"/></sigs>'
            b'</package>'
            b'</packages>',
        ]
        self._assert_matches_stock_dom(cases[0], "com.sony.gt")
        self._assert_matches_stock_dom(cases[1], "com.sony.noversion")

    def test_xml_entities_in_package_name_and_migrated_cert_key(self):
        # Character entity &#x61; makes literal UTF-8 "com.sony.app" absent from raw bytes,
        # and cert key contains &, ", <, > entities that must be re-escaped on migration.
        raw = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b"<packages>"
            b'<package name="com.sony.&#x61;pp" version="8">'
            b'<sigs count="1"><cert index="2" key="k&amp;1&quot;2&lt;3&gt;4"/></sigs>'
            b"</package>"
            b'<package name="com.sony.peer" version="1">'
            b'<sigs count="1"><cert index="2"/></sigs>'
            b"</package>"
            b"</packages>"
        )
        self.assertNotIn(b"com.sony.app", raw)
        self._assert_matches_stock_dom(raw, "com.sony.app")

    def test_utf16_and_iso8859_1_encoding_fallbacks(self):
        xml_text = (
            '<?xml version="1.0" encoding="{decl}"?>'
            "<packages>"
            '<package name="com.sony.utf16" label="α7C" version="11">'
            '<sigs count="1"><cert index="0" key="0123456789abcdef"/></sigs>'
            "</package>"
            '<package name="com.sony.peer" version="2">'
            '<sigs count="1"><cert index="0"/></sigs>'
            "</package>"
            "</packages>"
        )
        for py_enc, decl in (("utf-16", "utf-16"), ("utf-16-le", "UTF-16LE"), ("utf-16-be", "UTF-16BE")):
            encoded = xml_text.format(decl=decl).encode(py_enc)
            self._assert_matches_stock_dom(encoded, "com.sony.utf16")
            self._assert_matches_stock_dom(encoded, "com.sony.absent")

        latin_xml = (
            '<?xml version="1.0" encoding="ISO-8859-1"?>'
            '<packages><package name="com.sony.latin" label="Caf\xe9" version="3">'
            '<sigs count="1"><cert index="0" key="aabbccdd"/></sigs>'
            "</package></packages>"
        ).encode("iso-8859-1")
        self._assert_matches_stock_dom(latin_xml, "com.sony.latin")
        self._assert_matches_stock_dom(latin_xml, "com.sony.absent")

    def test_doctype_and_duplicate_package_fallbacks(self):
        doctype_xml = b"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE packages [
  <!ENTITY targetpkg "com.sony.doctype">
  <!ENTITY sharedkey "feedface1234">
]>
<packages>
  <package name="&targetpkg;" version="6">
    <sigs count="1"><cert index="0" key="&sharedkey;"/></sigs>
  </package>
  <package name="com.sony.dep" version="1">
    <sigs count="1"><cert index="0"/></sigs>
  </package>
</packages>"""
        self._assert_matches_stock_dom(doctype_xml, "com.sony.doctype")
        self._assert_matches_stock_dom(doctype_xml, "com.sony.absent")

        dup_xml = b"""<?xml version="1.0" encoding="utf-8"?>
<packages>
  <package name="com.sony.dup" version="2">
    <sigs count="1"><cert index="1" key="1111aaaa"/></sigs>
  </package>
  <package name="com.sony.dep" version="1">
    <sigs count="2"><cert index="1"/><cert index="2"/></sigs>
  </package>
  <package name="com.sony.dup" version="5">
    <sigs count="1"><cert index="2" key="2222bbbb"/></sigs>
  </package>
</packages>"""
        self._assert_matches_stock_dom(dup_xml, "com.sony.dup")
        self._assert_matches_stock_dom(dup_xml, "com.sony.dep")

    def test_malformed_xml_expaterror_and_missing_sigs_indexerror(self):
        malformed_cases = [
            b"",
            b"<packages><package name='com.sony.app'><sigs></packages>",
            b"<packages><package name='com.absent' broken=1></package></packages>",
            "<?xml version='1.0' encoding='utf-16'?><packages><unclosed>".encode("utf-16"),
            b"<!DOCTYPE packages><packages><unclosed>",
        ]
        for bad in malformed_cases:
            for pkg in ("com.sony.app", "com.absent"):
                with self.assertRaises(expat.ExpatError):
                    _stock_patch_xml(bad, pkg, self.new_cert)
                with self.assertRaises(expat.ExpatError):
                    self.android.patchXml(bad, pkg, self.new_cert)

        missing_sigs_cases = [
            b'<packages><package name="com.sony.nosigs" version="1"><perms/></package></packages>',
            b'<packages><package name="com.sony.ok" version="1"><sigs count="1"><cert index="0" key="aa"/></sigs></package>'
            b'<package name="com.sony.nosigs" version="2"/></packages>',
        ]
        with self.assertRaises(IndexError):
            _stock_patch_xml(missing_sigs_cases[0], "com.sony.nosigs", self.new_cert)
        with self.assertRaises(IndexError):
            self.android.patchXml(missing_sigs_cases[0], "com.sony.nosigs", self.new_cert)
        with self.assertRaises(IndexError):
            self.android.patchXml(missing_sigs_cases[0], "com.sony.absent", self.new_cert)
        with self.assertRaises(IndexError):
            _stock_patch_xml(missing_sigs_cases[1], "com.sony.ok", self.new_cert)
        with self.assertRaises(IndexError):
            self.android.patchXml(missing_sigs_cases[1], "com.sony.ok", self.new_cert)


class MtpParseDeviceInfoTests(unittest.TestCase):
    def setUp(self):
        self.dev = MtpDevice(_DummyMtpDriver())

    def test_501_code_sony_ilce7c_device_info_parity(self):
        dataset = _build_ilce7c_device_info()
        expected = _stock_parse_device_info(dataset)
        actual = self.dev._parseDeviceInfo(dataset)
        self.assertEqual(actual, expected)
        self.assertEqual(actual.manufacturer, "Sony Corporation")
        self.assertEqual(actual.model, "ILCE-7C")
        self.assertEqual(actual.serialNumber, "3012345")
        self.assertEqual(len(actual.operationsSupported), 130)
        # Also verify bytearray input and full getDeviceInfo() round-trip
        self.assertEqual(self.dev._parseDeviceInfo(bytearray(dataset)), expected)
        self.assertEqual(self.dev.getDeviceInfo(), expected)

    def test_zero_code_minimal_and_nul_only_strings(self):
        minimal = (
            b"\x00" * 8
            + b"\x00"  # vendorExtension len=0
            + b"\x00\x00"  # functional mode
            + struct.pack("<5I", 0, 0, 0, 0, 0)  # 5 empty uint16 arrays
            + b"\x00\x00\x00\x00"  # 4 len=0 strings
        )
        self.assertEqual(self.dev._parseDeviceInfo(minimal), _stock_parse_device_info(minimal))
        self.assertEqual(
            self.dev._parseDeviceInfo(minimal),
            MtpDeviceInfo("", "", "", set(), ""),
        )

        # NUL-only strings (\x01\x00\x00) and non-NUL-terminated 1-char/multi-char strings + Unicode
        nul_and_unicode = (
            b"\x00" * 8
            + b"\x01\x00\x00"
            + b"\x00\x00"
            + _encode_mtp_u16_array([0x1001, 0x9280])
            + struct.pack("<4I", 0, 0, 0, 0)
            + b"\x01\x00\x00"  # manufacturer = ""
            + _encode_mtp_str("α7C 📷")  # BMP + non-BMP surrogate pair
            + b"\x01\x00\x00"  # version = ""
            + _encode_mtp_str("SN-99X", trailing_nul=False)  # non-NUL last code unit
        )
        self.assertEqual(
            self.dev._parseDeviceInfo(nul_and_unicode),
            _stock_parse_device_info(nul_and_unicode),
        )

    def test_exhaustive_truncated_buffers_and_corrupt_counts(self):
        # Compact but non-empty dataset with codes in all 5 arrays and chars in all 5 strings;
        # test EVERY single truncation prefix [0 .. len(packet) - 1] for exact parity!
        packet = (
            struct.pack("<HHI", 100, 6, 100)
            + _encode_mtp_str("sony.ext")
            + b"\x00\x00"
            + _encode_mtp_u16_array([0x1001, 0x1002, 0x9280])
            + _encode_mtp_u16_array([0x4001, 0x4002])
            + _encode_mtp_u16_array([0x5001, 0x5002, 0x5003])
            + _encode_mtp_u16_array([0x3801])
            + _encode_mtp_u16_array([0x3001, 0x3801])
            + _encode_mtp_str("Sony")
            + _encode_mtp_str("ILCE-7C")
            + _encode_mtp_str("2.00")
            + _encode_mtp_str("3012345")
        )
        for cut in range(len(packet)):
            truncated = packet[:cut]
            stock_exc = None
            stock_val = None
            try:
                stock_val = _stock_parse_device_info(truncated)
            except Exception as exc:
                stock_exc = type(exc)

            if stock_exc is not None:
                with self.assertRaises(stock_exc, msg=f"cut={cut} len={len(packet)}"):
                    self.dev._parseDeviceInfo(truncated)
            else:
                self.assertEqual(self.dev._parseDeviceInfo(truncated), stock_val, msg=f"cut={cut}")

        # Corrupt 0xFFFFFFFF count in operationsSupported and in skipped eventsSupported
        bad_ops = b"\x00" * 8 + b"\x00" + b"\x00\x00" + struct.pack("<I", 0xFFFFFFFF)
        bad_ev = (
            b"\x00" * 8
            + b"\x00"
            + b"\x00\x00"
            + struct.pack("<IH", 1, 0x1001)
            + struct.pack("<I", 0xFFFFFFFF)
        )
        for bad in (bad_ops, bad_ev):
            with self.assertRaises(struct.error):
                self.dev._parseDeviceInfo(bad)


class XpdFlatParserTests(unittest.TestCase):
    def _assert_xpd_parity(self, payload):
        stock_exc = None
        stock_res = None
        try:
            stock_res = _stock_xpd_parse(payload)
        except Exception as exc:
            stock_exc = exc

        if stock_exc is not None:
            with self.assertRaises(type(stock_exc)):
                xpd.parse(payload)
            # Also verify exact subclass equality (e.g. MissingSectionHeaderError vs ParsingError)
            try:
                xpd.parse(payload)
            except Exception as actual_exc:
                self.assertIs(type(actual_exc), type(stock_exc))
        else:
            actual_res = xpd.parse(payload)
            self.assertEqual(actual_res, stock_res)
            self.assertEqual(list(actual_res.keys()), list(stock_res.keys()))

    def test_6_field_and_3_field_drmtcd_and_inline_semicolon_hash(self):
        market_6_lf = (
            b"[DrmTCD]\n"
            b"FNAME=SmartRemote.spk\n"
            b"OUS=https://portal.sony.local:8443/dl/SmartRemote.spk?id=42;v=2#bin\n"
            b"EID=0011223344\n"
            b"TYPE=app\n"
            b"VERSION=0410\n"
            b"CIC=8f4e2a1b9c0d7e6f5a4b3c2d1e0f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c4d3e2f\n"
        )
        market_6_crlf = market_6_lf.replace(b"\n", b"\r\n")
        portal_3 = xpd.dump(
            {
                "TCD": "http://127.0.0.1:8080/portal;param=1#frag",
                "TKN": "corr-987654",
                "CIC": "a" * 64,
            }
        )
        comments_and_padding = (
            b"# Top comment\n"
            b"; Second comment\n\n"
            b"[DrmTCD]   \n"
            b"; Comment inside section\n"
            b"# Another comment\n"
            b"TCD =   https://host/path;semi#hash   \n"
            b"EMPTY =\n"
            b"LATIN1 = Caf\xe9-\xff\n\n"
        )
        for sample in (market_6_lf, market_6_crlf, portal_3, comments_and_padding):
            self._assert_xpd_parity(sample)

    def test_indented_comments_continuations_default_interpolation_and_colons(self):
        cases = [
            # Indented comments
            b"[DrmTCD]\n  # indented hash comment\n  ; indented semi comment\nFNAME = app.spk\n",
            # Indented multiline continuation
            b"[DrmTCD]\nNOTES = first line\n  second line\n\tthird line\nFNAME = app.spk\n",
            # [DEFAULT] section + %(BASE)s interpolation + %% escaped percent
            b"[DEFAULT]\nBASE = https://cdn.sony.local/apps\n[DrmTCD]\nOUS = %(BASE)s/app.spk?ok=100%%\nFNAME = app.spk\n",
            # Colon delimiter and colon-before-equals
            b"[DrmTCD]\nFNAME: app.spk\nOUS: https://example.com/a.spk\nMIX:1=2\n",
            # Multiple sections ([DrmTCD] + [Extra])
            b"[DrmTCD]\nTCD = https://local/p\n[Extra]\nFOO = bar\n",
            # Control / latin1 line-like chars inside value (\r, \x85, \x0b, \x0c)
            b"[DrmTCD]\nK1 = a\rb=2\nK2 = c\x85d=3\nK3 = e\x0bf\x0cg\n",
        ]
        for sample in cases:
            self._assert_xpd_parity(sample)

    def test_duplicate_keys_sections_missing_headers_and_exception_parity(self):
        error_cases = [
            b"",  # NoSectionError
            b"# comment only\n",  # NoSectionError
            b"[WrongSection]\nA=1\n",  # NoSectionError
            b"FNAME=app.spk\n",  # MissingSectionHeaderError
            b"rem not a py3 comment\n[DrmTCD]\nA=1\n",  # MissingSectionHeaderError
            b"[DrmTCD]\nFNAME=a.spk\nFNAME=b.spk\n",  # DuplicateOptionError
            b"[DrmTCD]\nA=1\n[DrmTCD]\nB=2\n",  # DuplicateSectionError
            b"[DrmTCD]\n=empty_key\n",  # ParsingError
            b"[DrmTCD]\nno_delimiter_here\n",  # ParsingError
            b"[DrmTCD]\nBAD_INTERP = https://host/%20path\n",  # InterpolationSyntaxError
        ]
        for bad in error_cases:
            self._assert_xpd_parity(bad)

        with self.assertRaises(AttributeError):
            xpd.parse(None)


# ---------------------------------------------------------------------------
# 21-round interleaved benchmarks
# ---------------------------------------------------------------------------


def _percentile(sorted_vals, pct):
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * pct
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _run_interleaved(fn_before, fn_after, rounds=21):
    # Warmup
    fn_before()
    fn_after()

    before_ms = []
    after_ms = []
    was_gc = gc.isenabled()
    gc.disable()
    try:
        for r in range(rounds):
            if r % 2 == 0:
                t0 = time.perf_counter_ns()
                fn_before()
                t1 = time.perf_counter_ns()
                fn_after()
                t2 = time.perf_counter_ns()
                before_ms.append((t1 - t0) / 1e6)
                after_ms.append((t2 - t1) / 1e6)
            else:
                t0 = time.perf_counter_ns()
                fn_after()
                t1 = time.perf_counter_ns()
                fn_before()
                t2 = time.perf_counter_ns()
                after_ms.append((t1 - t0) / 1e6)
                before_ms.append((t2 - t1) / 1e6)
    finally:
        if was_gc:
            gc.enable()

    b_sorted = sorted(before_ms)
    a_sorted = sorted(after_ms)
    b_med = statistics.median(b_sorted)
    a_med = statistics.median(a_sorted)
    b_iqr = _percentile(b_sorted, 0.75) - _percentile(b_sorted, 0.25)
    a_iqr = _percentile(a_sorted, 0.75) - _percentile(a_sorted, 0.25)
    return {
        "before_med": b_med,
        "before_iqr": b_iqr,
        "before_min": b_sorted[0],
        "before_max": b_sorted[-1],
        "after_med": a_med,
        "after_iqr": a_iqr,
        "after_min": a_sorted[0],
        "after_max": a_sorted[-1],
        "speedup": b_med / a_med if a_med > 0 else float("inf"),
    }


def run_benchmarks(rounds=21):
    android = AndroidInterface(backend=None)
    cert = b"\x30\x82\x01\x22\xde\xad\xbe\xef" * 6
    xml_120 = _build_120_packages_xml(include_false_positive_item=False)
    xml_120_fp = _build_120_packages_xml(include_false_positive_item=True)
    xml_120_utf16 = xml_120.decode("utf-8").replace("encoding='utf-8'", "encoding='utf-16'").encode("utf-16")

    dev = MtpDevice(_DummyMtpDriver())
    mtp_501 = _build_ilce7c_device_info()
    mtp_minimal = (
        b"\x00" * 8
        + b"\x00\x00\x00"
        + struct.pack("<5I", 0, 0, 0, 0, 0)
        + b"\x00\x00\x00\x00"
    )

    xpd_6 = (
        b"[DrmTCD]\r\n"
        b"FNAME=SmartRemote.spk\r\n"
        b"OUS=https://portal.sony.local:8443/dl/SmartRemote.spk?id=42;v=2#bin\r\n"
        b"EID=0011223344\r\n"
        b"TYPE=app\r\n"
        b"VERSION=0410\r\n"
        b"CIC=" + (b"a1b2c3d4" * 8) + b"\r\n"
    )
    xpd_3 = xpd.dump({"TCD": "https://localtest.me:4433/portal", "TKN": "corr-42", "CIC": "f" * 64})
    xpd_interp = (
        b"[DEFAULT]\nBASE = https://cdn.sony.local/apps\n"
        b"[DrmTCD]\nOUS = %(BASE)s/SmartRemote.spk\nFNAME = SmartRemote.spk\n"
    )

    workloads = [
        (
            "patchXml 120-pkg absent (C-pyexpat fast-reject, x10)",
            lambda: [_stock_patch_xml(xml_120, "com.sony.scalar.app.missing", cert) for _ in range(10)],
            lambda: [android.patchXml(xml_120, "com.sony.scalar.app.missing", cert) for _ in range(10)],
            "MEASURED",
        ),
        (
            "patchXml 120-pkg hit + shared cert migration (x10)",
            lambda: [_stock_patch_xml(xml_120, "com.sony.scalar.app.pkg060", cert) for _ in range(10)],
            lambda: [android.patchXml(xml_120, "com.sony.scalar.app.pkg060", cert) for _ in range(10)],
            "MEASURED",
        ),
        (
            "patchXml bad cond: substring false positive in <item> (x10)",
            lambda: [_stock_patch_xml(xml_120_fp, "com.sony.scalar.app.absenttarget", cert) for _ in range(10)],
            lambda: [android.patchXml(xml_120_fp, "com.sony.scalar.app.absenttarget", cert) for _ in range(10)],
            "MEASURED",
        ),
        (
            "patchXml bad cond: 120-pkg UTF-16 ET fallback (x10)",
            lambda: [_stock_patch_xml(xml_120_utf16, "com.sony.scalar.app.pkg060", cert) for _ in range(10)],
            lambda: [android.patchXml(xml_120_utf16, "com.sony.scalar.app.pkg060", cert) for _ in range(10)],
            "MEASURED",
        ),
        (
            "MTP _parseDeviceInfo 501-code Sony ILCE-7C (x500)",
            lambda: [_stock_parse_device_info(mtp_501) for _ in range(500)],
            lambda: [dev._parseDeviceInfo(mtp_501) for _ in range(500)],
            "MEASURED",
        ),
        (
            "MTP _parseDeviceInfo bad cond: 0-code minimal packet (x500)",
            lambda: [_stock_parse_device_info(mtp_minimal) for _ in range(500)],
            lambda: [dev._parseDeviceInfo(mtp_minimal) for _ in range(500)],
            "MEASURED",
        ),
        (
            "xpd.parse 6-field [DrmTCD] Market XPD (x1000)",
            lambda: [_stock_xpd_parse(xpd_6) for _ in range(1000)],
            lambda: [xpd.parse(xpd_6) for _ in range(1000)],
            "MEASURED",
        ),
        (
            "xpd.parse 3-field [DrmTCD] Portal XPD (x1000)",
            lambda: [_stock_xpd_parse(xpd_3) for _ in range(1000)],
            lambda: [xpd.parse(xpd_3) for _ in range(1000)],
            "MEASURED",
        ),
        (
            "xpd.parse honest ~1.0x: [DEFAULT] + %(BASE)s fallback (x1000)",
            lambda: [_stock_xpd_parse(xpd_interp) for _ in range(1000)],
            lambda: [xpd.parse(xpd_interp) for _ in range(1000)],
            "MEASURED",
        ),
    ]

    print(f"| Workload ({rounds} interleaved rounds) | Before (median, IQR, min–max) | After (median, IQR, min–max) | Speedup | Basis |")
    print("| --- | --- | --- | --- | --- |")
    results = {}
    for label, fn_b, fn_a, basis in workloads:
        stats = _run_interleaved(fn_b, fn_a, rounds=rounds)
        results[label] = stats
        print(
            f"| {label} | "
            f"`{stats['before_med']:.3f} ms` (IQR `{stats['before_iqr']:.3f}`, `{stats['before_min']:.3f}–{stats['before_max']:.3f}`) | "
            f"`{stats['after_med']:.3f} ms` (IQR `{stats['after_iqr']:.3f}`, `{stats['after_min']:.3f}–{stats['after_max']:.3f}`) | "
            f"**{stats['speedup']:.2f}x** | `{basis}` |"
        )

    # Analytical SIMULATED end-to-end USB / NAND camera I/O honest ~1.0x rows
    patch_1 = results["patchXml 120-pkg hit + shared cert migration (x10)"]
    nand_io_ms = 180.0  # mount + read + write /data/system/packages.xml over camera USB shell
    b_nand = nand_io_ms + patch_1["before_med"] / 10.0
    a_nand = nand_io_ms + patch_1["after_med"] / 10.0
    b_nand_min = nand_io_ms + patch_1["before_min"] / 10.0
    b_nand_max = nand_io_ms + patch_1["before_max"] / 10.0
    a_nand_min = nand_io_ms + patch_1["after_min"] / 10.0
    a_nand_max = nand_io_ms + patch_1["after_max"] / 10.0
    print(
        f"| Single `installApk` `packages.xml` cycle w/ 180 ms camera NAND USB I/O (honest ~1.0x) | "
        f"`{b_nand:.3f} ms` (IQR `{patch_1['before_iqr']/10.0:.3f}`, `{b_nand_min:.3f}–{b_nand_max:.3f}`) | "
        f"`{a_nand:.3f} ms` (IQR `{patch_1['after_iqr']/10.0:.3f}`, `{a_nand_min:.3f}–{a_nand_max:.3f}`) | "
        f"**{b_nand / a_nand:.2f}x** | `SIMULATED` |"
    )

    mtp_1 = results["MTP _parseDeviceInfo 501-code Sony ILCE-7C (x500)"]
    usb_rtt_ms = 10.0  # single PTP GetDeviceInfo USB bulk control+data+response RTT
    b_mtp = usb_rtt_ms + mtp_1["before_med"] / 500.0
    a_mtp = usb_rtt_ms + mtp_1["after_med"] / 500.0
    b_mtp_min = usb_rtt_ms + mtp_1["before_min"] / 500.0
    b_mtp_max = usb_rtt_ms + mtp_1["before_max"] / 500.0
    a_mtp_min = usb_rtt_ms + mtp_1["after_min"] / 500.0
    a_mtp_max = usb_rtt_ms + mtp_1["after_max"] / 500.0
    print(
        f"| Single MTP `getDeviceInfo()` w/ 10 ms USB bulk RTT (honest ~1.0x) | "
        f"`{b_mtp:.3f} ms` (IQR `{mtp_1['before_iqr']/500.0:.4f}`, `{b_mtp_min:.3f}–{b_mtp_max:.3f}`) | "
        f"`{a_mtp:.3f} ms` (IQR `{mtp_1['after_iqr']/500.0:.4f}`, `{a_mtp_min:.3f}–{a_mtp_max:.3f}`) | "
        f"**{b_mtp / a_mtp:.2f}x** | `SIMULATED` |"
    )


if __name__ == "__main__":
    if "--benchmark" in sys.argv:
        run_benchmarks(rounds=21)
    else:
        unittest.main()
