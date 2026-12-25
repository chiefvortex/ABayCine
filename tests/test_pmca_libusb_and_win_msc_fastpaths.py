"""Isolated unit tests and 21-round interleaved benchmarks for PMCA libusb backend &
interface descriptor memoization, zero-unboxing bulk writes, zero-copy Windows MSC
SCSI pass-through writes, and precompiled/pre-filtered Windows USB device enumeration.

SAFETY: Stubs usb, usb.core, usb.util, usb.backend, usb.backend.{libusb1,libusb0,openusb},
and libusb_package in sys.modules BEFORE importing any repository module so real USB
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

    class FakeUSBError(OSError):
        pass

    if not hasattr(usb_core, "USBError"):
        usb_core.USBError = FakeUSBError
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


_install_real_usb_blockers()

import array  # noqa: E402
import ctypes  # noqa: E402
import ctypes.util  # noqa: E402
import gc  # noqa: E402
import importlib  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import statistics  # noqa: E402
import time  # noqa: E402
import types  # noqa: E402
import unittest  # noqa: E402
import weakref  # noqa: E402
from unittest import mock  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR_DIR = os.path.join(REPO_ROOT, "vendor")
if VENDOR_DIR not in sys.path:
    sys.path.insert(0, VENDOR_DIR)

import pmca.usb.driver.generic.libusb as libusb_mod  # noqa: E402
import pmca.usb.driver.windows as win_init_mod  # noqa: E402
from pmca.usb.driver import (  # noqa: E402
    MSC_SENSE_ERROR_UNKNOWN,
    MSC_SENSE_OK,
    USB_CLASS_MSC,
    USB_CLASS_PTP,
    USB_CLASS_VENDOR_SPECIFIC,
    UsbDeviceHandle,
)
from pmca.usb.driver.generic import (  # noqa: E402
    GenericUsbDriver,
    GenericUsbException,
    MscBbbDriver,
    MscCbiDriver,
    MtpDriver,
)


def _pyusb_stock_as_array(data=None):
    """Exact pure-Python reproduction of PyUSB 1.2 usb._interop.as_array."""
    if data is None:
        return array.array("B")
    if isinstance(data, array.array):
        return data
    try:
        a = array.array("B")
        a.frombytes(bytes(data, "utf-8"))
        return a
    except TypeError:
        return array.array("B", data)


class _FakeEndpoint:
    def __init__(self, address, attributes=0x02, device=None):
        self.bEndpointAddress = address
        self.bmAttributes = attributes
        if device is not None:
            self.device = device


class _FakeInterface:
    def __init__(
        self,
        iface_class=USB_CLASS_MSC,
        protocol=0x50,
        iface_num=0,
        alt_setting=0,
        endpoints=None,
        device=None,
    ):
        self.bInterfaceClass = iface_class
        self.bInterfaceProtocol = protocol
        self.bInterfaceNumber = iface_num
        self.bAlternateSetting = alt_setting
        if device is not None:
            self.device = device
        self._endpoints = (
            list(endpoints)
            if endpoints is not None
            else [
                _FakeEndpoint(0x81, 0x02, device=device),
                _FakeEndpoint(0x02, 0x02, device=device),
            ]
        )

    def __iter__(self):
        return iter(self._endpoints)


class _FakeConfiguration:
    def __init__(self, interfaces, owner):
        self._interfaces = list(interfaces)
        self._by_key = {
            (i.bInterfaceNumber, i.bAlternateSetting): i for i in self._interfaces
        }
        self._owner = owner

    def __iter__(self):
        self._owner.config_iter_calls += 1
        return iter(self._interfaces)

    def __getitem__(self, key):
        self._owner.config_getitem_calls += 1
        if isinstance(key, tuple):
            return self._by_key[key]
        return self._interfaces[key]


class _FakeSingleOrMultiConfigDevice:
    def __init__(
        self,
        vid=0x054C,
        pid=0x0994,
        num_configs=1,
        iface_class=USB_CLASS_MSC,
        protocol=0x50,
        backref_device=True,
    ):
        self.idVendor = vid
        self.idProduct = pid
        self.bNumConfigurations = num_configs
        self.default_timeout = 5000
        self.dev_getitem_calls = 0
        self.dev_iter_calls = 0
        self.config_getitem_calls = 0
        self.config_iter_calls = 0
        self.active_config_calls = 0
        self.active_config_index = 0

        self._configs = []
        for c_idx in range(num_configs):
            ep_in = 0x81 + (c_idx * 2)
            ep_out = 0x02 + (c_idx * 2)
            owner_ref = self if backref_device else None
            iface = _FakeInterface(
                iface_class=iface_class,
                protocol=protocol,
                iface_num=0,
                alt_setting=0,
                endpoints=[
                    _FakeEndpoint(ep_in, 0x02, device=owner_ref),
                    _FakeEndpoint(ep_out, 0x02, device=owner_ref),
                ],
                device=owner_ref,
            )
            self._configs.append(_FakeConfiguration([iface], self))

    def __getitem__(self, idx):
        self.dev_getitem_calls += 1
        return self._configs[idx]

    def __iter__(self):
        self.dev_iter_calls += 1
        return iter(self._configs)

    def get_active_configuration(self):
        self.active_config_calls += 1
        return self._configs[self.active_config_index]


def _make_usb_core_typed_device(write_sink=None, raise_usb_error=False):
    """Creates a fake device class whose type(...).__module__ == 'usb.core'."""

    class FakeRealPyUsbDevice:
        __module__ = "usb.core"

        def __init__(self):
            self.idVendor = 0x054C
            self.idProduct = 0x0336
            self.default_timeout = 5000
            self.bNumConfigurations = 1
            self.received = []
            iface = _FakeInterface(
                iface_class=USB_CLASS_VENDOR_SPECIFIC,
                protocol=0,
                device=self,
            )
            self._cfg = _FakeConfiguration([iface], self)
            self.dev_getitem_calls = 0
            self.config_getitem_calls = 0
            self.config_iter_calls = 0

        def __getitem__(self, idx):
            self.dev_getitem_calls += 1
            if idx != 0:
                raise IndexError(idx)
            return self._cfg

        def write(self, ep, data, timeout=None):
            if raise_usb_error:
                raise libusb_mod.usb.core.USBError("simulated bulk write stall")
            arr = _pyusb_stock_as_array(data)
            self.received.append((ep, type(data), arr.tobytes()))
            if write_sink is not None:
                write_sink(ep, data, arr)
            return len(arr)

    return FakeRealPyUsbDevice()


class _WindowsDriverIsolationMixin:
    """Loads pmca.usb.driver.windows.{msc,driverless,setupapi} under pure-Python stubs."""

    def _load_windows_modules(self, win32_state=None, device_class_fn=None):
        class GUID(ctypes.Structure):
            _fields_ = [("raw", ctypes.c_char * 64)]

            def __init__(self, text=""):
                super().__init__(text.encode("ascii")[:63])

        comtypes_mod = types.ModuleType("comtypes")
        comtypes_mod.GUID = GUID

        state = win32_state or {}
        win32_mod = types.ModuleType("win32file")
        win32_mod.DRIVE_REMOVABLE = 2
        win32_mod.FILE_SHARE_READ = 1
        win32_mod.FILE_SHARE_WRITE = 2
        win32_mod.GENERIC_READ = 0x80000000
        win32_mod.GENERIC_WRITE = 0x40000000
        win32_mod.OPEN_EXISTING = 3
        win32_mod.GetLogicalDrives = state.get("GetLogicalDrives", lambda: 0)
        win32_mod.GetDriveType = state.get("GetDriveType", lambda _p: 0)
        win32_mod.CreateFile = state.get("CreateFile", lambda *_a: 1)
        win32_mod.DeviceIoControl = state.get("DeviceIoControl", lambda *_a: b"\x00" * 128)
        win32_mod.CloseHandle = state.get("CloseHandle", lambda _h: None)

        class _FakeDllFunc:
            def __call__(self, *_a, **_kw):
                return 0

        class _FakeDll:
            def __getattr__(self, _name):
                return _FakeDllFunc()

        class _FakeWinDll:
            setupapi = _FakeDll()
            CfgMgr32 = _FakeDll()

        saved = {}
        target_names = (
            "pmca.usb.driver.windows.setupapi",
            "pmca.usb.driver.windows.msc",
            "pmca.usb.driver.windows.driverless",
        )
        for name in target_names:
            if name in sys.modules:
                saved[name] = sys.modules.pop(name)

        try:
            with mock.patch.object(ctypes, "windll", _FakeWinDll(), create=True):
                with mock.patch.dict(
                    sys.modules,
                    {"comtypes": comtypes_mod, "win32file": win32_mod},
                ):
                    setupapi_mod = importlib.import_module(
                        "pmca.usb.driver.windows.setupapi"
                    )
                    if device_class_fn is not None:
                        setupapi_mod.listDeviceClass = device_class_fn
                    msc_mod = importlib.import_module("pmca.usb.driver.windows.msc")
                    driverless_mod = importlib.import_module(
                        "pmca.usb.driver.windows.driverless"
                    )
                    if device_class_fn is not None:
                        driverless_mod.listDeviceClass = device_class_fn
        finally:
            for name in target_names:
                sys.modules.pop(name, None)
            sys.modules.update(saved)

        return msc_mod, driverless_mod


class Test00UsbHardwareBlocked(unittest.TestCase):
    def test_all_usb_modules_are_hard_blocked(self):
        _install_real_usb_blockers()
        import libusb_package
        import usb.backend.libusb0
        import usb.backend.libusb1
        import usb.backend.openusb
        import usb.core

        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.core.find(find_all=True)
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.backend.libusb1.get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.backend.libusb0.get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.backend.openusb.get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            libusb_package.find_library("usb-1.0")


class Test01LibusbBackendResolutionAndMemoization(unittest.TestCase):
    def setUp(self):
        self._orig_cache = libusb_mod._BACKEND_CACHE
        libusb_mod._BACKEND_CACHE = (None, None)

    def tearDown(self):
        libusb_mod._BACKEND_CACHE = self._orig_cache

    def test_libusb1_memoized_and_invalidated_on_find_library_change(self):
        calls = {"libusb1": [], "openusb": 0}
        backend_a = object()
        backend_b = object()

        def fake_find_lib_a(name):
            return "/mock/a/" + name

        def fake_find_lib_b(name):
            return "/mock/b/" + name

        def fake_libusb1_get_backend(find_library=None):
            active = find_library or ctypes.util.find_library
            calls["libusb1"].append(active)
            return backend_a if active is fake_find_lib_a else backend_b

        def fail_openusb(*_a, **_kw):
            calls["openusb"] += 1
            raise AssertionError("openusb must never be probed")

        with mock.patch.object(ctypes.util, "find_library", fake_find_lib_a), \
             mock.patch.object(sys.modules["usb.backend.libusb1"], "get_backend", fake_libusb1_get_backend), \
             mock.patch.object(sys.modules["usb.backend.openusb"], "get_backend", fail_openusb):
            self.assertIs(libusb_mod._resolveBackend(), backend_a)
            self.assertIs(libusb_mod._resolveBackend(), backend_a)
            self.assertEqual(len(calls["libusb1"]), 1)
            self.assertEqual(calls["openusb"], 0)

        # Swapping ctypes.util.find_library invalidates _BACKEND_CACHE
        with mock.patch.object(ctypes.util, "find_library", fake_find_lib_b), \
             mock.patch.object(sys.modules["usb.backend.libusb1"], "get_backend", fake_libusb1_get_backend), \
             mock.patch.object(sys.modules["usb.backend.openusb"], "get_backend", fail_openusb):
            self.assertIs(libusb_mod._resolveBackend(), backend_b)
            self.assertIs(libusb_mod._resolveBackend(), backend_b)
            self.assertEqual(len(calls["libusb1"]), 2)
            self.assertEqual(calls["openusb"], 0)

    def test_libusb_package_and_libusb0_fallbacks_and_never_cache_none(self):
        pkg_backend = object()
        libusb0_backend = object()
        seen_finders = []

        def fake_find_lib(_name):
            return None

        def pkg_find_lib(name):
            return "/wheel/libusb_package/" + name

        def fake_libusb1_get_backend(find_library=None):
            seen_finders.append(find_library)
            if find_library is pkg_find_lib:
                return pkg_backend
            return None

        def fail_openusb(*_a, **_kw):
            raise AssertionError("openusb must never be probed")

        # 1. Fallback to libusb_package.find_library when default libusb1 returns None
        with mock.patch.object(ctypes.util, "find_library", fake_find_lib), \
             mock.patch.object(sys.modules["usb.backend.libusb1"], "get_backend", fake_libusb1_get_backend, create=True), \
             mock.patch.object(sys.modules["libusb_package"], "find_library", pkg_find_lib, create=True), \
             mock.patch.object(sys.modules["usb.backend.openusb"], "get_backend", fail_openusb, create=True):
            self.assertIs(libusb_mod._resolveBackend(), pkg_backend)
            self.assertEqual(seen_finders, [None, pkg_find_lib])
            # Memoized on second call
            self.assertIs(libusb_mod._resolveBackend(), pkg_backend)
            self.assertEqual(len(seen_finders), 2)

        # 2. Fallback to libusb0 when both libusb1 and libusb_package return None
        libusb_mod._BACKEND_CACHE = (None, None)
        libusb0_calls = []
        with mock.patch.object(ctypes.util, "find_library", fake_find_lib), \
             mock.patch.object(sys.modules["usb.backend.libusb1"], "get_backend", lambda find_library=None: None, create=True), \
             mock.patch.object(sys.modules["libusb_package"], "find_library", pkg_find_lib, create=True), \
             mock.patch.object(sys.modules["usb.backend.libusb0"], "get_backend", lambda: (libusb0_calls.append(1) or libusb0_backend), create=True), \
             mock.patch.object(sys.modules["usb.backend.openusb"], "get_backend", fail_openusb, create=True):
            self.assertIs(libusb_mod._resolveBackend(), libusb0_backend)
            self.assertIs(libusb_mod._resolveBackend(), libusb0_backend)
            self.assertEqual(len(libusb0_calls), 1)

        # 3. Never cache None (and clear stale entry on find_library change to None)
        def fake_find_lib_none(_name):
            return None

        attempts = []
        with mock.patch.object(ctypes.util, "find_library", fake_find_lib_none), \
             mock.patch.object(sys.modules["usb.backend.libusb1"], "get_backend", lambda find_library=None: (attempts.append("u1") and None), create=True), \
             mock.patch.object(sys.modules["libusb_package"], "find_library", None, create=True), \
             mock.patch.object(sys.modules["usb.backend.libusb0"], "get_backend", lambda: (attempts.append("u0") and None), create=True), \
             mock.patch.object(sys.modules["usb.backend.openusb"], "get_backend", fail_openusb, create=True):
            self.assertIsNone(libusb_mod._resolveBackend())
            self.assertEqual(libusb_mod._BACKEND_CACHE, (None, None))
            self.assertIsNone(libusb_mod._resolveBackend())
            self.assertEqual(attempts, ["u1", "u0", "u1", "u0"])

    def test_list_devices_passes_backend_only_for_real_usb_core_find(self):
        dev = _FakeSingleOrMultiConfigDevice(vid=0x054C, pid=0x0994, iface_class=USB_CLASS_MSC)
        resolved_backend = object()
        seen_kwargs = []

        # Case A: test stub find (__module__ != 'usb.core') -> _resolveBackend NOT called, no backend kwarg
        def stub_find(**kwargs):
            seen_kwargs.append(kwargs)
            return [dev]

        with mock.patch.object(libusb_mod.usb.core, "find", stub_find):
            handles = list(libusb_mod._listDevices(0x054C, USB_CLASS_MSC))
        self.assertEqual(len(handles), 1)
        self.assertEqual(seen_kwargs, [{"find_all": True, "idVendor": 0x054C}])

        # Case B: usb.core.find (__module__ == 'usb.core') -> passes memoized backend=...
        seen_kwargs.clear()

        def real_sig_find(**kwargs):
            seen_kwargs.append(kwargs)
            return [dev]

        real_sig_find.__module__ = "usb.core"
        with mock.patch.object(ctypes.util, "find_library", lambda _n: "/mock/libusb"), \
             mock.patch.object(sys.modules["usb.backend.libusb1"], "get_backend", lambda find_library=None: resolved_backend, create=True), \
             mock.patch.object(libusb_mod.usb.core, "find", real_sig_find):
            handles = list(libusb_mod._listDevices(0x054C, USB_CLASS_MSC))
        self.assertEqual(len(handles), 1)
        self.assertEqual(
            seen_kwargs,
            [{"find_all": True, "idVendor": 0x054C, "backend": resolved_backend}],
        )


class Test02LibusbInterfaceCacheAndMultiConfigFallback(unittest.TestCase):
    def setUp(self):
        libusb_mod._PRIMARY_IFACE_CACHE.clear()

    def tearDown(self):
        libusb_mod._PRIMARY_IFACE_CACHE.clear()

    def test_single_config_passive_cache_across_list_open_and_endpoints(self):
        dev = _FakeSingleOrMultiConfigDevice(
            vid=0x054C,
            pid=0x0994,
            num_configs=1,
            iface_class=USB_CLASS_MSC,
            protocol=0x50,
            backref_device=True,
        )
        with mock.patch.object(libusb_mod.usb.core, "find", lambda **_kw: [dev]):
            ctx = libusb_mod.MscContext()
            found = list(ctx.listDevices(0x054C))
            self.assertEqual(len(found), 1)
            drv = ctx.openDevice(found[0])
            self.assertIsInstance(drv, MscBbbDriver)
            self.assertEqual(drv.epIn, [0x81])
            self.assertEqual(drv.epOut, [0x02])

        # Passive dev[0][(0, 0)] queried ONCE total; get_active_configuration NEVER called
        self.assertEqual(dev.dev_getitem_calls, 1)
        self.assertEqual(dev.config_getitem_calls, 1)
        self.assertEqual(dev.dev_iter_calls, 0)
        self.assertEqual(dev.active_config_calls, 0)

        # CBI protocols (0 and 1) and invalid protocol error check
        for proto in (0, 1):
            cbi_dev = _FakeSingleOrMultiConfigDevice(protocol=proto)
            drv_cbi = libusb_mod.MscContext().openDevice(
                UsbDeviceHandle(cbi_dev, 0x054C, 0x0994)
            )
            self.assertIsInstance(drv_cbi, MscCbiDriver)
            self.assertEqual(cbi_dev.active_config_calls, 0)

        bad_dev = _FakeSingleOrMultiConfigDevice(protocol=0x99)
        with self.assertRaisesRegex(Exception, "Invalid protocol"):
            libusb_mod.MscContext().openDevice(UsbDeviceHandle(bad_dev, 0x054C, 0x0994))

    def test_weak_key_dictionary_does_not_leak_devices_with_interface_backref(self):
        dev = _FakeSingleOrMultiConfigDevice(num_configs=1, backref_device=True)
        dev_ref = weakref.ref(dev)
        eps = list(libusb_mod.UsbBackend(dev).getEndpoints())
        self.assertEqual([e.bEndpointAddress for e in eps], [0x81, 0x02])
        self.assertIn(dev, libusb_mod._PRIMARY_IFACE_CACHE)
        del eps
        del dev
        gc.collect()
        self.assertIsNone(dev_ref())
        self.assertEqual(len(libusb_mod._PRIMARY_IFACE_CACHE), 0)

    def test_slotted_device_without_weakref_and_multi_config_fallback(self):
        class SlottedDeviceNoWeakref:
            __slots__ = ("idVendor", "idProduct", "bNumConfigurations", "default_timeout", "_cfg", "active_calls")

            def __init__(self):
                self.idVendor = 0x054C
                self.idProduct = 0x0994
                self.bNumConfigurations = 1
                self.default_timeout = 5000
                self.active_calls = 0
                iface = _FakeInterface(iface_class=USB_CLASS_PTP, protocol=0)
                self._cfg = {(0, 0): iface}

            def __getitem__(self, idx):
                if idx != 0:
                    raise IndexError(idx)
                return self._cfg

            def get_active_configuration(self):
                self.active_calls += 1
                return self._cfg

        slotted = SlottedDeviceNoWeakref()
        mtp_drv = MtpDriver(libusb_mod.UsbBackend(slotted))
        self.assertEqual(mtp_drv.epIn, [0x81])
        self.assertEqual(mtp_drv.epOut, [0x02])
        self.assertEqual(slotted.active_calls, 0)

        # Multi-configuration device (bNumConfigurations == 2) MUST fall back to get_active_configuration()
        multi = _FakeSingleOrMultiConfigDevice(
            num_configs=2, iface_class=USB_CLASS_VENDOR_SPECIFIC
        )
        multi.active_config_index = 1
        be = libusb_mod.UsbBackend(multi)
        gen_drv = GenericUsbDriver(be)
        self.assertEqual(gen_drv.epIn, [0x83])
        self.assertEqual(gen_drv.epOut, [0x04])
        self.assertGreaterEqual(multi.active_config_calls, 1)
        self.assertNotIn(multi, libusb_mod._PRIMARY_IFACE_CACHE)


class Test03LibusbZeroUnboxingWrite(unittest.TestCase):
    def test_usb_core_device_marshals_via_array_frombytes_with_exact_parity(self):
        dev = _make_usb_core_typed_device()
        be = libusb_mod.UsbBackend(dev)

        raw_bytes = b"\x00Sony\x00Senser\xffPayload\x00" * 64
        raw_ba = bytearray(b"Mutable\x00Chunk\xfe" * 32)
        mv_ro = memoryview(raw_bytes)[5:317]
        mv_rw = memoryview(raw_ba)[3:199]
        mv_strided = memoryview(raw_bytes)[1:500:3]

        for payload, expected in (
            (b"", b""),
            (raw_bytes, raw_bytes),
            (raw_ba, bytes(raw_ba)),
            (mv_ro, mv_ro.tobytes()),
            (mv_rw, mv_rw.tobytes()),
            (mv_strided, mv_strided.tobytes()),
        ):
            be.write(0x02, payload)
            ep, seen_type, wire_bytes = dev.received[-1]
            self.assertEqual(ep, 0x02)
            self.assertIs(seen_type, array.array)
            self.assertEqual(wire_bytes, expected)

        # Typed non-byte memoryview falls through untouched to PyUSB as_array semantics
        typed_arr = array.array("H", [1, 2, 3, 255])
        be.write(0x02, memoryview(typed_arr))
        _, _, wire_typed = dev.received[-1]
        self.assertEqual(wire_typed, bytes([1, 2, 3, 255]))

    def test_mock_device_receives_original_payload_unchanged_and_translates_usb_error(self):
        seen = []

        class PlainMockDevice:
            default_timeout = 5000

            def write(self, ep, data):
                seen.append((ep, data))

        mock_dev = PlainMockDevice()
        be = libusb_mod.UsbBackend(mock_dev)
        mv = memoryview(b"zero-copy-mock-slice")[5:14]
        be.write(0x02, mv)
        self.assertEqual(len(seen), 1)
        self.assertIs(seen[0][1], mv)

        err_dev = _make_usb_core_typed_device(raise_usb_error=True)
        err_be = libusb_mod.UsbBackend(err_dev)
        with self.assertRaises(GenericUsbException):
            err_be.write(0x02, b"boom")


class Test04WindowsMscZeroCopyAndTypeCacheStability(
    unittest.TestCase, _WindowsDriverIsolationMixin
):
    def _make_msc_env(self, scsi_status=0, sense_bytes=b"\x00" * 32, read_fill=b"READ_OK"):
        captured = []

        def device_io_control(handle, code, in_buf, out_size):
            self.assertEqual(code, 0x4D014)
            # Force GC and scratch allocations BEFORE inspecting DataBuffer to detect any UAF
            gc.collect()
            _scratch = [b"\xaa" * 256 for _ in range(16)]
            self.assertEqual(len(_scratch), 16)

            xfer_len = in_buf.sptd.DataTransferLength
            ptr_val = in_buf.sptd.DataBuffer
            cdb_bytes = bytes(in_buf.sptd.Cdb)
            cdb_len = in_buf.sptd.CdbLength
            direction = in_buf.sptd.DataIn

            if direction == 0:  # SCSI_IOCTL_DATA_OUT
                wire = ctypes.string_at(ptr_val, xfer_len) if xfer_len else b""
                captured.append(
                    {
                        "direction": direction,
                        "len": xfer_len,
                        "ptr": ptr_val,
                        "wire": wire,
                        "cdb": cdb_bytes,
                        "cdb_len": cdb_len,
                    }
                )
            elif direction == 1 and xfer_len:  # SCSI_IOCTL_DATA_IN
                chunk = (read_fill * ((xfer_len // len(read_fill)) + 1))[:xfer_len]
                ctypes.memmove(ptr_val, chunk, xfer_len)
                captured.append({"direction": direction, "len": xfer_len, "ptr": ptr_val})
            else:
                captured.append(
                    {
                        "direction": direction,
                        "len": xfer_len,
                        "ptr": ptr_val,
                        "cdb": cdb_bytes,
                        "cdb_len": cdb_len,
                    }
                )

            raw_out = bytearray(bytes(in_buf))
            # ScsiStatus is at offset 2 (after ushort Length)
            raw_out[2] = scsi_status
            sense_off = in_buf.sptd.SenseInfoOffset
            raw_out[sense_off : sense_off + len(sense_bytes)] = sense_bytes[:32]
            return bytes(raw_out)

        msc_mod, _ = self._load_windows_modules(
            win32_state={"DeviceIoControl": device_io_control}
        )
        return msc_mod, captured

    def test_zero_copy_writes_across_all_buffer_shapes_and_embedded_nuls(self):
        msc_mod, captured = self._make_msc_env()
        self.assertEqual(ctypes.sizeof(msc_mod._CDB16), 16)
        self.assertEqual(ctypes.sizeof(msc_mod._UBYTE1), 1)
        drv = msc_mod._MscDriver("E:")

        # 1. bytes with leading, interior, trailing NULs + zero-copy pointer check
        b_nul = b"\x00\x00Sony\x00Firmware\xff\x00\x01\x00"
        expected_b_ptr = ctypes.cast(ctypes.c_char_p(b_nul), ctypes.c_void_p).value
        self.assertEqual(drv.sendWriteCommand(b"\x2a\x00\x00\x00\x00\x16", b_nul), MSC_SENSE_OK)
        self.assertEqual(captured[-1]["wire"], b_nul)
        self.assertEqual(captured[-1]["ptr"], expected_b_ptr)
        self.assertEqual(captured[-1]["cdb"], b"\x2a\x00\x00\x00\x00\x16" + b"\x00" * 10)
        self.assertEqual(captured[-1]["cdb_len"], 6)

        # 2. Empty 0 B writes (bytes, bytearray, readonly mv, writable sliced mv) -> None / NULL
        ba_tmp = bytearray(b"abcdefgh")
        for empty in (b"", bytearray(), memoryview(b""), memoryview(ba_tmp)[4:4]):
            self.assertEqual(drv.sendWriteCommand(b"\x2a\x00", empty), MSC_SENSE_OK)
            self.assertEqual(captured[-1]["len"], 0)
            self.assertIsNone(captured[-1]["ptr"])
            self.assertEqual(captured[-1]["wire"], b"")

        # 3. Writable bytearray & sliced writable memoryview -> zero-copy pointer + unlocked after call
        ba_payload = bytearray(b"HEADER__" + b"\x00\x55\xaa\xff" * 64 + b"__TAIL")
        base_ba_addr = ctypes.addressof(ctypes.c_char.from_buffer(ba_payload))
        self.assertEqual(drv.sendWriteCommand(bytearray(b"\x2a\x01"), ba_payload), MSC_SENSE_OK)
        self.assertEqual(captured[-1]["ptr"], base_ba_addr)
        self.assertEqual(captured[-1]["wire"], bytes(ba_payload))

        mv_slice = memoryview(ba_payload)[8:-6]
        self.assertEqual(
            drv.sendWriteCommand(memoryview(b"\x2a\x02\x03\x04" + b"\x00" * 12), mv_slice),
            MSC_SENSE_OK,
        )
        self.assertEqual(captured[-1]["ptr"], base_ba_addr + 8)
        self.assertEqual(captured[-1]["wire"], b"\x00\x55\xaa\xff" * 64)
        mv_slice.release()
        # Resizing bytearray immediately after write proves no lingering buffer export
        ba_payload.append(0x7E)

        # 4. Readonly memoryview slice
        ro_src = b"PREFIX" + (b"\xde\xad\x00\xbe\xef" * 97) + b"SUFFIX"
        mv_ro = memoryview(ro_src)[6:-6]
        self.assertEqual(drv.sendWriteCommand(b"\x2a\x00", mv_ro), MSC_SENSE_OK)
        self.assertEqual(captured[-1]["wire"], mv_ro.tobytes())

        # 5. Non-contiguous strided memoryview
        stride_src = bytearray(range(256))
        mv_stride = memoryview(stride_src)[3:240:5]
        self.assertFalse(mv_stride.contiguous)
        self.assertEqual(drv.sendWriteCommand(b"\x2a\x00", mv_stride), MSC_SENSE_OK)
        self.assertEqual(captured[-1]["wire"], mv_stride.tobytes())

        # 6. sendCommand and sendReadCommand parity
        self.assertEqual(drv.sendCommand(b"\x00\x00\x00\x00\x00\x00"), MSC_SENSE_OK)
        self.assertIsNone(captured[-1]["ptr"])
        status, rd = drv.sendReadCommand(b"\x12\x00\x00\x00\x10\x00", 16)
        self.assertEqual(status, MSC_SENSE_OK)
        self.assertEqual(len(rd), 16)

    def test_ctypes_array_type_cache_stability_and_sense_errors(self):
        msc_mod, _ = self._make_msc_env()
        drv = msc_mod._MscDriver("E:")
        array_base = msc_mod._CDB16.__bases__[0]

        before_subclasses = len(array_base.__subclasses__())
        for length in range(19001, 19121):
            drv.sendWriteCommand(b"\x2a\x00", b"x" * length)
            drv.sendWriteCommand(b"\x2a\x00", bytearray(length))
            drv.sendWriteCommand(b"\x2a\x00", memoryview(b"y" * (length + 4))[2:-2])
        after_subclasses = len(array_base.__subclasses__())
        self.assertEqual(after_subclasses, before_subclasses)

        # Non-zero ScsiStatus with sense key vs empty sense raising Mass storage error
        sense_buf = bytearray(32)
        sense_buf[2] = 0x05  # ILLEGAL REQUEST
        sense_buf[12] = 0x20
        sense_buf[13] = 0x00
        msc_err, _ = self._make_msc_env(scsi_status=2, sense_bytes=bytes(sense_buf))
        self.assertEqual(
            msc_err._MscDriver("E:").sendWriteCommand(b"\x2a", b"abc"),
            (0x05, 0x20, 0x00),
        )

        msc_bad, _ = self._make_msc_env(scsi_status=2, sense_bytes=b"\x00" * 32)
        with self.assertRaisesRegex(Exception, "Mass storage error"):
            msc_bad._MscDriver("E:").sendWriteCommand(b"\x2a", bytearray(b"abc"))


class Test05WindowsParseDeviceIdAndDriverlessFilter(
    unittest.TestCase, _WindowsDriverIsolationMixin
):
    def test_parse_device_id_regex_parity(self):
        legacy_re = re.compile(
            "(#|\\\\)vid_([a-f0-9]{4})&pid_([a-f0-9]{4})(&|#|\\\\)", re.IGNORECASE
        )

        def legacy_parse(dev_id):
            m = legacy_re.search(dev_id)
            return [int(m.group(i), 16) if m else None for i in (2, 3)]

        samples = [
            "\\\\?\\usb#vid_054c&pid_0994#12345678#{a5dcbf10-6530-11d2-901f-00c04fb951ed}",
            "USB\\VID_054C&PID_0336&REV_0100",
            "USB\\VID_054C&PID_0779\\SN998877",
            "USB\\Vid_046d&Pid_c52b&MI_00\\7&112233",
            "USB\\ROOT_HUB30\\4&1a2b3c&0&0",
            "PCI\\VEN_8086&DEV_9D2F\\3&11583659&0&A0",
            "FOO_vid_054c&pid_0994&bar",
            "USB\\VID_054C&PID_0994",
            "",
        ]
        for s in samples:
            self.assertEqual(win_init_mod.parseDeviceId(s), legacy_parse(s), msg=s)

    def test_driverless_zero_arg_and_vendor_prefilter_parity(self):
        usb_tree = [
            (1, ("USB\\ROOT_HUB30\\4&1111&0&0", [])),
            (2, ("USB\\VID_046D&PID_C52B\\LogitechReceiver", [])),
            (3, ("USB\\VID_8087&PID_0029\\IntelBluetooth", [])),
            (4, ("USB\\VID_054C&PID_0336&REV_0100", [])),
            (5, ("FOO_vid_054c&pid_9999_spoof_no_delimiter", [])),
            (6, ("USB\\OTHER#tag_vid_054c&x\\VID_045E&PID_07A5\\1", [])),
            (7, ("\\\\?\\usb#vid_054c&pid_0994#SN42#{guid}", [])),
        ]
        _, driverless_mod = self._load_windows_modules(
            device_class_fn=lambda **_kw: usb_tree
        )

        # 0-arg _listDevices() yields every entry in order (including unparseable -> None, None)
        all_devs = list(driverless_mod._listDevices())
        self.assertEqual(len(all_devs), len(usb_tree))
        self.assertEqual(all_devs[0], UsbDeviceHandle(None, None, None))
        self.assertEqual(all_devs[1], UsbDeviceHandle(None, 0x046D, 0xC52B))
        self.assertEqual(all_devs[3], UsbDeviceHandle(None, 0x054C, 0x0336))
        self.assertEqual(all_devs[6], UsbDeviceHandle(None, 0x054C, 0x0994))

        # Vendor-filtered listDevices(0x054C) skips non-matching paths BEFORE parseDeviceId
        # and still rejects spoofed substring paths where idVendor != 0x054C
        parsed_paths = []
        orig_parse = driverless_mod.parseDeviceId

        def spy_parse(path):
            parsed_paths.append(path)
            return orig_parse(path)

        with mock.patch.object(driverless_mod, "parseDeviceId", spy_parse):
            ctx = driverless_mod.VendorSpecificContext()
            sony_devs = list(ctx.listDevices(0x054C))

        self.assertEqual(
            sony_devs,
            [
                UsbDeviceHandle(None, 0x054C, 0x0336),
                UsbDeviceHandle(None, 0x054C, 0x0994),
            ],
        )
        # Non-Sony devices (root hub, Logitech, Intel BT) were pre-filtered before regex!
        self.assertEqual(len(parsed_paths), 4)
        self.assertIsInstance(
            ctx.openDevice(sony_devs[0]), driverless_mod.UnimplementedUsbDriver
        )


class Test06BenchmarkSmoke(unittest.TestCase):
    def test_benchmark_harness_runs_cleanly(self):
        results = run_benchmarks(rounds=3)
        self.assertEqual(len(results), 9)
        for name, b, a, sp, basis in results:
            self.assertIn(basis, ("MEASURED", "SIMULATED"), msg=name)
            self.assertGreater(b["median_ms"], 0.0, msg=name)
            self.assertGreater(a["median_ms"], 0.0, msg=name)
            self.assertGreater(sp, 0.0, msg=name)


def _summarize_samples(samples_ms):
    ordered = sorted(samples_ms)
    n = len(ordered)
    q1 = ordered[n // 4]
    q3 = ordered[(3 * n) // 4]
    return {
        "median_ms": statistics.median(ordered),
        "iqr_ms": q3 - q1,
        "min_ms": ordered[0],
        "max_ms": ordered[-1],
    }


def _interleaved_ab(before_fn, after_fn, rounds=21):
    # Warmup
    before_fn()
    after_fn()
    b_samples = []
    a_samples = []
    for r in range(rounds):
        if r % 2 == 0:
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
    b_stat = _summarize_samples(b_samples)
    a_stat = _summarize_samples(a_samples)
    return b_stat, a_stat, b_stat["median_ms"] / a_stat["median_ms"]


def run_benchmarks(rounds=21):
    results = []

    # 1. MEASURED: UsbBackend.write 1 MB memoryview slice (x8)
    payload_1m = bytes((i * 37 + 11) & 0xFF for i in range(1024 * 1024 + 64))
    mv_1m = memoryview(payload_1m)[32 : 32 + 1024 * 1024]

    class BenchPyUsbDevice:
        __module__ = "usb.core"
        default_timeout = 5000

        def write(self, _ep, data):
            return len(_pyusb_stock_as_array(data))

    bench_dev = BenchPyUsbDevice()
    bench_be = libusb_mod.UsbBackend(bench_dev)

    def _stock_usb_backend_write(be, ep, data):
        try:
            be.dev.write(ep, data)
        except sys.modules["usb.core"].USBError:
            raise GenericUsbException()

    def _before_usb_write_mv():
        for _ in range(8):
            _stock_usb_backend_write(bench_be, 0x02, mv_1m)

    def _after_usb_write_mv():
        for _ in range(8):
            bench_be.write(0x02, mv_1m)

    b1, a1, s1 = _interleaved_ab(_before_usb_write_mv, _after_usb_write_mv, rounds=rounds)
    results.append(
        ("`UsbBackend.write` 1 MB `memoryview` slice (x8)", b1, a1, s1, "MEASURED")
    )

    # 2. MEASURED: libusb _listDevices + MscContext.openDevice (12 bus devices, x200)
    bus_devs = [
        _FakeSingleOrMultiConfigDevice(
            vid=(0x054C if idx == 11 else 0x046D),
            pid=0x0994,
            num_configs=1,
            iface_class=(USB_CLASS_MSC if idx == 11 else USB_CLASS_VENDOR_SPECIFIC),
            protocol=0x50,
        )
        for idx in range(12)
    ]
    fake_backend = object()

    def _stock_pyusb_find_probe():
        # Stock usb.core.find(backend=None) probes libusb1 -> openusb -> libusb0 via find_library
        for name in ("usb-1.0", "openusb", "usb"):
            re.search(r"lib" + re.escape(name), "libusb-1.0.dylib")

    def _before_libusb_poll_open():
        for _ in range(200):
            _stock_pyusb_find_probe()
            matched = []
            for d in bus_devs:
                iface = next((i for c in d for i in c), None)
                if iface and iface.bInterfaceClass == USB_CLASS_MSC:
                    matched.append(UsbDeviceHandle(d, d.idVendor, d.idProduct))
            h = matched[0]
            iface = next((i for c in h.handle for i in c), None)
            _ = iface.bInterfaceProtocol
            _ = list(h.handle.get_active_configuration()[(0, 0)])
            _ = list(h.handle.get_active_configuration()[(0, 0)])

    def _find_with_backend(find_all=False, idVendor=None, backend=None):
        if backend is None:
            _stock_pyusb_find_probe()
        return bus_devs

    _find_with_backend.__module__ = "usb.core"
    libusb_mod._BACKEND_CACHE = (None, None)
    libusb_mod._PRIMARY_IFACE_CACHE.clear()
    msc_ctx = libusb_mod.MscContext()

    with mock.patch.object(ctypes.util, "find_library", lambda _n: "/mock/libusb-1.0.dylib"), \
         mock.patch.object(sys.modules["usb.backend.libusb1"], "get_backend", lambda find_library=None: fake_backend, create=True), \
         mock.patch.object(libusb_mod.usb.core, "find", _find_with_backend):

        def _after_libusb_poll_open():
            for _ in range(200):
                found = list(msc_ctx.listDevices(0x054C))
                _ = msc_ctx.openDevice(found[0])

        b2, a2, s2 = _interleaved_ab(
            _before_libusb_poll_open, _after_libusb_poll_open, rounds=rounds
        )
    results.append(
        (
            "`libusb` 12-device poll + `MscContext.openDevice` (x200)",
            b2,
            a2,
            s2,
            "MEASURED",
        )
    )

    # 3. MEASURED: Windows MSC sendWriteCommand 2 MB payload (bytes + memoryview, x60 each)
    helper = _WindowsDriverIsolationMixin()
    ok_sptd_bytes = None

    def _fast_ioctl(_h, _code, in_buf, _sz):
        return ok_sptd_bytes if ok_sptd_bytes is not None else bytes(in_buf)

    msc_mod, driverless_mod = helper._load_windows_modules(
        win32_state={"DeviceIoControl": _fast_ioctl}
    )
    ok_sptd_bytes = bytes(msc_mod.SCSI_PASS_THROUGH_DIRECT_WITH_BUFFER())
    msc_drv = msc_mod._MscDriver("E:")
    payload_2m = b"\x5a" * (2 * 1024 * 1024)
    ba_2m = bytearray(payload_2m)
    mv_2m = memoryview(ba_2m)
    cdb10 = b"\x2a\x00\x00\x00\x00\x00\x00\x10\x00\x00"

    def _stock_msc_write(cmd, data):
        buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        sptd = msc_mod.SCSI_PASS_THROUGH_DIRECT_WITH_BUFFER(
            sptd=msc_mod.SCSI_PASS_THROUGH_DIRECT(
                Length=ctypes.sizeof(msc_mod.SCSI_PASS_THROUGH_DIRECT),
                DataIn=msc_mod.SCSI_IOCTL_DATA_OUT,
                DataTransferLength=ctypes.sizeof(buf) if buf else 0,
                DataBuffer=ctypes.cast(buf, ctypes.c_void_p),
                CdbLength=len(cmd),
                Cdb=(ctypes.c_ubyte * 16).from_buffer_copy(cmd.ljust(16, b"\0")),
                TimeOutValue=5,
                SenseInfoLength=msc_mod.SCSI_PASS_THROUGH_DIRECT_WITH_BUFFER.ucSenseBuf.size,
                SenseInfoOffset=msc_mod.SCSI_PASS_THROUGH_DIRECT_WITH_BUFFER.ucSenseBuf.offset,
            )
        )
        _ = _fast_ioctl(1, 0x4D014, sptd, ctypes.sizeof(sptd))

    def _before_win_msc():
        for _ in range(40):
            _stock_msc_write(cdb10, payload_2m)
            _stock_msc_write(cdb10, mv_2m)

    def _after_win_msc():
        for _ in range(40):
            msc_drv.sendWriteCommand(cdb10, payload_2m)
            msc_drv.sendWriteCommand(cdb10, mv_2m)

    b3, a3, s3 = _interleaved_ab(_before_win_msc, _after_win_msc, rounds=rounds)
    results.append(
        (
            "Windows MSC `sendWriteCommand` 2 MB `bytes` + `memoryview` (x80)",
            b3,
            a3,
            s3,
            "MEASURED",
        )
    )

    # 4. MEASURED: Windows driverless listDevices(0x054c) across 40-device USB tree (x1000)
    win_tree_40 = [
        (
            i,
            (
                "USB\\VID_%04X&PID_%04X\\DEV_%d"
                % (0x054C if i == 39 else (0x046D + (i % 7)), 0x0994, i),
                [],
            ),
        )
        for i in range(40)
    ]
    driverless_mod.listDeviceClass = lambda **_kw: win_tree_40
    dl_ctx = driverless_mod.VendorSpecificContext()

    def _legacy_parse_id(dev_id):
        m = re.search(
            "(#|\\\\)vid_([a-f0-9]{4})&pid_([a-f0-9]{4})(&|#|\\\\)",
            dev_id,
            re.IGNORECASE,
        )
        return [int(m.group(i), 16) if m else None for i in [2, 3]]

    def _before_driverless():
        for _ in range(1000):
            out = [
                UsbDeviceHandle(None, vid, pid)
                for _d, (path, _) in win_tree_40
                for vid, pid in (_legacy_parse_id(path),)
                if vid == 0x054C
            ]
            assert len(out) == 1

    def _after_driverless():
        for _ in range(1000):
            out = list(dl_ctx.listDevices(0x054C))
            assert len(out) == 1

    b4, a4, s4 = _interleaved_ab(_before_driverless, _after_driverless, rounds=rounds)
    results.append(
        (
            "Windows `driverless.listDevices(0x054c)` 40-device tree (x1000)",
            b4,
            a4,
            s4,
            "MEASURED",
        )
    )

    # 5. MEASURED: UsbBackend.write 31 B MSC CBW bytes packet eliminating PyUSB as_array TypeError (x5000)
    pkt_31b = b"USBC" + b"\x00" * 27
    b5, a5, s5 = _interleaved_ab(
        lambda: [_stock_usb_backend_write(bench_be, 0x02, pkt_31b) for _ in range(5000)],
        lambda: [bench_be.write(0x02, pkt_31b) for _ in range(5000)],
        rounds=rounds,
    )
    results.append(
        (
            "`UsbBackend.write` 31 B `bytes` CBW packet (x5000)",
            b5,
            a5,
            s5,
            "MEASURED",
        )
    )

    # 6. MEASURED: Honest ~1.0x multi-config (bNumConfigurations=2) GenericUsbDriver fallback (x500)
    multi_dev = _FakeSingleOrMultiConfigDevice(
        num_configs=2, iface_class=USB_CLASS_VENDOR_SPECIFIC
    )

    class StockMultiBackend:
        def __init__(self, d):
            self.dev = d
            self.dev.default_timeout = 5000

        def __del__(self):
            libusb_mod.usb.util.dispose_resources(self.dev)

        def getEndpoints(self):
            return self.dev.get_active_configuration()[(0, 0)]

    stock_multi_be = StockMultiBackend(multi_dev)
    fast_multi_be = libusb_mod.UsbBackend(multi_dev)
    b6m, a6m, s6m = _interleaved_ab(
        lambda: [GenericUsbDriver(stock_multi_be) for _ in range(500)],
        lambda: [GenericUsbDriver(fast_multi_be) for _ in range(500)],
        rounds=rounds,
    )
    results.append(
        (
            "Multi-config (`bNumConfigurations=2`) `GenericUsbDriver` init (x500, honest ~1.0x)",
            b6m,
            a6m,
            s6m,
            "MEASURED",
        )
    )

    # 7. SIMULATED: Single camera openDevice + GenericUsbDriver avoiding 2x EP0 GET_CONFIGURATION (2.5 ms RTT each)
    ep0_rtt_ms = 5.0  # 2x get_active_configuration() EP0 control transfers @ 2.5 ms
    b6 = {k: (v / 200.0) + ep0_rtt_ms for k, v in b2.items()}
    a6 = {k: (v / 200.0) for k, v in a2.items()}
    b6["iqr_ms"] = b2["iqr_ms"] / 200.0
    a6["iqr_ms"] = a2["iqr_ms"] / 200.0
    results.append(
        (
            "Single `openDevice` avoiding 2x EP0 `GET_CONFIGURATION` (2.5 ms RTT)",
            b6,
            a6,
            b6["median_ms"] / a6["median_ms"],
            "SIMULATED",
        )
    )

    # 8. SIMULATED: 1 MB memoryview bulk write over 35 MB/s USB 2.0 High-Speed wire (28.571 ms wire)
    wire_1m_ms = (1.0 / 35.0) * 1000.0
    b8 = {k: (v / 8.0) + wire_1m_ms for k, v in b1.items()}
    a8 = {k: (v / 8.0) + wire_1m_ms for k, v in a1.items()}
    b8["iqr_ms"] = b1["iqr_ms"] / 8.0
    a8["iqr_ms"] = a1["iqr_ms"] / 8.0
    results.append(
        (
            "1 MB `memoryview` bulk write over 35 MB/s USB 2.0 wire",
            b8,
            a8,
            b8["median_ms"] / a8["median_ms"],
            "SIMULATED",
        )
    )

    # 9. SIMULATED: Honest ~1.0x 2 MB Windows MSC write over physical USB 2.0 High-Speed wire (35 MB/s = 57.143 ms)
    wire_2m_ms = (2.0 / 35.0) * 1000.0
    b7 = {k: (v / 80.0) + wire_2m_ms for k, v in b3.items()}
    a7 = {k: (v / 80.0) + wire_2m_ms for k, v in a3.items()}
    b7["iqr_ms"] = b3["iqr_ms"] / 80.0
    a7["iqr_ms"] = a3["iqr_ms"] / 80.0
    results.append(
        (
            "2 MB Windows MSC write over 35 MB/s USB 2.0 wire (honest ~1.0x)",
            b7,
            a7,
            b7["median_ms"] / a7["median_ms"],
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
