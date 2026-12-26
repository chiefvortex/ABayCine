"""
Pure-stdlib unittest and 21-round interleaved benchmark suite for:
  1. fw203_deployer.CamTransport.__init__ fail-fast USB preflight & SystemExit guard.
  2. builtin_18_looks._LazyBuiltinLooks compact binary encoding & lazy materialization.

Safety invariant: ALL usb.* and libusb_package modules are hard-blocked in sys.modules
(usb.core.find raising RuntimeError("REAL USB BLOCKED")) BEFORE importing any project module.
"""
from __future__ import annotations

import sys
import types


def _blocked_usb_find(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("REAL USB BLOCKED")


def _install_usb_and_ui_stubs() -> None:
    """Stub all usb/libusb modules in sys.modules before importing project modules."""
    usb_names = (
        "usb",
        "usb.core",
        "usb.util",
        "usb.backend",
        "usb.backend.libusb1",
        "usb.backend.libusb0",
        "usb.backend.openusb",
        "libusb_package",
    )
    for name in usb_names:
        mod = sys.modules.get(name)
        if mod is None:
            mod = types.ModuleType(name)
            sys.modules[name] = mod

    usb_error_cls = type("USBError", (OSError,), {})
    no_backend_cls = type("NoBackendError", (OSError,), {})

    usb_core = sys.modules["usb.core"]
    usb_core.find = _blocked_usb_find  # type: ignore[attr-defined]
    usb_core.USBError = usb_error_cls  # type: ignore[attr-defined]
    usb_core.NoBackendError = no_backend_cls  # type: ignore[attr-defined]

    usb_util = sys.modules["usb.util"]
    if not hasattr(usb_util, "dispose_resources"):
        usb_util.dispose_resources = lambda *_a, **_kw: None  # type: ignore[attr-defined]

    for bname in ("usb.backend.libusb1", "usb.backend.libusb0", "usb.backend.openusb"):
        sys.modules[bname].get_backend = _blocked_usb_find  # type: ignore[attr-defined]

    libusb_pkg = sys.modules["libusb_package"]
    libusb_pkg.find = _blocked_usb_find  # type: ignore[attr-defined]
    libusb_pkg.find_library = _blocked_usb_find  # type: ignore[attr-defined]
    libusb_pkg.get_libusb1_backend = _blocked_usb_find  # type: ignore[attr-defined]

    usb_pkg = sys.modules["usb"]
    usb_pkg.core = usb_core  # type: ignore[attr-defined]
    usb_pkg.util = usb_util  # type: ignore[attr-defined]
    usb_pkg.backend = sys.modules["usb.backend"]  # type: ignore[attr-defined]
    sys.modules["usb.backend"].libusb1 = sys.modules["usb.backend.libusb1"]  # type: ignore[attr-defined]
    sys.modules["usb.backend"].libusb0 = sys.modules["usb.backend.libusb0"]  # type: ignore[attr-defined]
    sys.modules["usb.backend"].openusb = sys.modules["usb.backend.openusb"]  # type: ignore[attr-defined]

    try:
        import Cryptodome.Hash.SHA256  # noqa: F401
    except Exception:
        for cname in ("Cryptodome", "Cryptodome.Hash", "Cryptodome.Hash.SHA256"):
            sys.modules[cname] = types.ModuleType(cname)
        sys.modules["Cryptodome"].Hash = sys.modules["Cryptodome.Hash"]  # type: ignore[attr-defined]
        sys.modules["Cryptodome.Hash"].SHA256 = sys.modules["Cryptodome.Hash.SHA256"]  # type: ignore[attr-defined]
        sys.modules["Cryptodome.Hash.SHA256"].new = _blocked_usb_find  # type: ignore[attr-defined]

    if "webview" not in sys.modules:
        wv = types.ModuleType("webview")
        wv.OPEN_DIALOG = 10  # type: ignore[attr-defined]
        wv.SAVE_DIALOG = 20  # type: ignore[attr-defined]
        wv.Window = object  # type: ignore[attr-defined]
        wv.create_window = lambda *_a, **_kw: None  # type: ignore[attr-defined]
        wv.start = lambda *_a, **_kw: None  # type: ignore[attr-defined]
        sys.modules["webview"] = wv


_install_usb_and_ui_stubs()

import ast  # noqa: E402
import contextlib  # noqa: E402
import copy  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import marshal  # noqa: E402
import os  # noqa: E402
import pickle  # noqa: E402
import statistics  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any, Callable  # noqa: E402
from unittest import mock  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
VENDOR_DIR = REPO_ROOT / "vendor"
os.environ["PMCA_ROOT"] = str(VENDOR_DIR)
for _entry in (str(REPO_ROOT), str(VENDOR_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import app  # noqa: E402
import builtin_18_looks  # noqa: E402
import cam  # noqa: E402
import fw203_deployer  # noqa: E402
import jiritsu_lib  # noqa: E402
import lut_studio  # noqa: E402


def _load_stock_b3fcd71_source() -> bytes:
    return subprocess.check_output(
        ["git", "show", "b3fcd71:builtin_18_looks.py"],
        cwd=str(REPO_ROOT),
    )


def _load_stock_b3fcd71_looks() -> list[dict[str, Any]]:
    ns: dict[str, Any] = {}
    exec(compile(_load_stock_b3fcd71_source(), "b3fcd71:builtin_18_looks.py", "exec"), ns)
    return ns["BUILTIN_18_LOOKS"]


class _SimClock:
    """Deterministic virtual clock modeling USB bus scan vs connect_hardened polling."""

    def __init__(self, scan_latency_s: float = 0.00025, connect_latency_s: float = 0.012) -> None:
        self.t = 0.0
        self.scan_latency_s = scan_latency_s
        self.connect_latency_s = connect_latency_s
        self.usb_scans = 0
        self.sleeps = 0

    def now(self) -> float:
        return self.t

    def sleep(self, dt: float) -> None:
        self.sleeps += 1
        self.t += max(0.0, float(dt))

    def bus_find(self, devices: list[int], **_kw: object) -> list[Any]:
        self.usb_scans += 1
        self.t += self.scan_latency_s
        want_pid = _kw.get("idProduct")
        out = []
        for pid in devices:
            if want_pid is None or want_pid == pid:
                dev = types.SimpleNamespace(idVendor=0x054C, idProduct=pid)
                out.append(dev)
        return out


class TestCamTransportUsbPreflight(unittest.TestCase):
    def setUp(self) -> None:
        cam._conn = None
        if hasattr(cam, "_mounted_conn"):
            cam._mounted_conn = None

    def tearDown(self) -> None:
        cam._conn = None
        if hasattr(cam, "_mounted_conn"):
            cam._mounted_conn = None

    def test_real_usb_blocked_propagates_never_swallowed(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            fw203_deployer.CamTransport()

        # Custom error from scan_sony must also propagate directly.
        with mock.patch.object(
            jiritsu_lib, "scan_sony", side_effect=OSError("libusb backend fault")
        ), mock.patch.object(jiritsu_lib, "connect_hardened") as mock_ch:
            with self.assertRaisesRegex(OSError, "libusb backend fault"):
                fw203_deployer.CamTransport()
            mock_ch.assert_not_called()

    def test_disconnected_camera_fails_fast_single_scan_zero_connect_hardened(self) -> None:
        find_calls = 0

        def _empty_bus(**_kw: object) -> list[Any]:
            nonlocal find_calls
            find_calls += 1
            return []

        with mock.patch.object(jiritsu_lib.usb.core, "find", side_effect=_empty_bus), \
             mock.patch.object(jiritsu_lib, "libusb_backend", return_value="STUB_BACKEND"), \
             mock.patch.object(jiritsu_lib, "connect_hardened") as mock_ch:
            with self.assertRaises(RuntimeError) as ctx:
                fw203_deployer.CamTransport()
            self.assertEqual(
                str(ctx.exception),
                "Sony a7C not detected on USB (0x0D29 / 0x0336)",
            )
            self.assertEqual(find_calls, 1)
            mock_ch.assert_not_called()

        # Verify app.Api surfaces the clean RuntimeError message instead of hanging or exiting.
        with mock.patch.object(jiritsu_lib, "scan_sony", return_value=[]):
            api = app.Api()
            res_ram = api.install_mod("ram")
            res_rst = api.restore_stock()
            self.assertFalse(res_ram["ok"])
            self.assertIn("0x0D29 / 0x0336", res_ram["message"])
            self.assertFalse(res_rst["ok"])
            self.assertIn("0x0D29 / 0x0336", res_rst["message"])

    def test_wrong_usb_mode_pids_raise_mode_hint_immediately(self) -> None:
        for wrong_pids in ([0x0D96], [0x0994], [0x0D96, 0x0994]):
            expected_hint = jiritsu_lib.mode_hint(wrong_pids)
            self.assertTrue(expected_hint)
            with mock.patch.object(jiritsu_lib, "scan_sony", return_value=wrong_pids), \
                 mock.patch.object(jiritsu_lib, "connect_hardened") as mock_ch:
                with self.assertRaises(RuntimeError) as ctx:
                    fw203_deployer.CamTransport()
                self.assertEqual(str(ctx.exception), expected_hint)
                mock_ch.assert_not_called()

    def test_connected_msc_or_service_pid_passes_through_to_cam_c(self) -> None:
        for pids in ([0x0D29], [0x0336], [0x0994, 0x0D29], [0x0D96, 0x0336]):
            cam._conn = None
            fake_conn = types.SimpleNamespace(stop=lambda: None)
            with mock.patch.object(jiritsu_lib, "scan_sony", return_value=pids), \
                 mock.patch.object(jiritsu_lib, "connect_hardened", return_value=fake_conn) as mock_ch, \
                 mock.patch("atexit.register"), \
                 contextlib.redirect_stderr(io.StringIO()):
                tr = fw203_deployer.CamTransport()
                self.assertIs(tr._cam._conn, fake_conn)
                mock_ch.assert_called_once()
                tr.reset_conn()

    def test_fallback_when_scan_sony_missing_supports_0arg_and_1arg_present(self) -> None:
        # 1. 0-arg present() as on stock b3fcd71 when scan_sony is absent
        with mock.patch.object(jiritsu_lib, "scan_sony", None):
            with mock.patch.object(jiritsu_lib, "present", lambda: []), \
                 mock.patch.object(jiritsu_lib, "connect_hardened") as mock_ch:
                with self.assertRaisesRegex(RuntimeError, "Sony a7C not detected on USB"):
                    fw203_deployer.CamTransport()
                mock_ch.assert_not_called()

            fake_conn = types.SimpleNamespace(stop=lambda: None)
            with mock.patch.object(jiritsu_lib, "present", lambda: [0x0336]), \
                 mock.patch.object(jiritsu_lib, "connect_hardened", return_value=fake_conn) as mock_ch, \
                 mock.patch("atexit.register"), \
                 contextlib.redirect_stderr(io.StringIO()):
                tr = fw203_deployer.CamTransport()
                self.assertIs(tr._cam._conn, fake_conn)
                mock_ch.assert_called_once()
                tr.reset_conn()

        # 2. 1-arg present(pid) signature fallback
        with mock.patch.object(jiritsu_lib, "scan_sony", None):
            with mock.patch.object(jiritsu_lib, "present", lambda _pid: False), \
                 mock.patch.object(jiritsu_lib, "connect_hardened") as mock_ch:
                with self.assertRaisesRegex(RuntimeError, "Sony a7C not detected on USB"):
                    fw203_deployer.CamTransport()
                mock_ch.assert_not_called()

            fake_conn2 = types.SimpleNamespace(stop=lambda: None)
            with mock.patch.object(jiritsu_lib, "present", lambda pid: pid == 0x0D29), \
                 mock.patch.object(jiritsu_lib, "connect_hardened", return_value=fake_conn2) as mock_ch, \
                 mock.patch("atexit.register"), \
                 contextlib.redirect_stderr(io.StringIO()):
                tr2 = fw203_deployer.CamTransport()
                self.assertIs(tr2._cam._conn, fake_conn2)
                mock_ch.assert_called_once()
                tr2.reset_conn()

            def _raising_present(_pid: int) -> bool:
                raise RuntimeError("REAL USB BLOCKED")

            with mock.patch.object(jiritsu_lib, "present", _raising_present):
                with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
                    fw203_deployer.CamTransport()

        # 3. Both scan_sony=[] and mocked present(0x0D29)=True -> passes through;
        #    and mocked present=[] alone without mocking scan_sony -> fails fast cleanly.
        fake_conn3 = types.SimpleNamespace(stop=lambda: None)
        with mock.patch.object(jiritsu_lib, "scan_sony", return_value=[]), \
             mock.patch.object(jiritsu_lib, "present", lambda pid: pid == 0x0D29), \
             mock.patch.object(jiritsu_lib, "connect_hardened", return_value=fake_conn3) as mock_ch, \
             mock.patch("atexit.register"), \
             contextlib.redirect_stderr(io.StringIO()):
            tr3 = fw203_deployer.CamTransport()
            self.assertIs(tr3._cam._conn, fake_conn3)
            mock_ch.assert_called_once()
            tr3.reset_conn()

        with mock.patch.object(jiritsu_lib, "present", lambda: []), \
             mock.patch.object(jiritsu_lib, "connect_hardened") as mock_ch:
            with self.assertRaisesRegex(RuntimeError, "Sony a7C not detected on USB"):
                fw203_deployer.CamTransport()
            mock_ch.assert_not_called()

    def test_monkeypatched_cam_c_and_preset_conn_preserved(self) -> None:
        calls = 0

        def _custom_c() -> str:
            nonlocal calls
            calls += 1
            return "ok"

        with mock.patch.object(cam, "C", _custom_c):
            tr = fw203_deployer.CamTransport()
            self.assertEqual(calls, 1)
            self.assertIs(tr._cam, cam)

        # Also verify pre-set _conn preserved if reset_conn keeps _conn populated
        preset_obj = types.SimpleNamespace(stop=lambda: None)
        with mock.patch.object(
            fw203_deployer.CamTransport,
            "reset_conn",
            side_effect=lambda: setattr(cam, "_conn", preset_obj),
        ):
            tr2 = fw203_deployer.CamTransport()
            self.assertIs(tr2._cam._conn, preset_obj)
        cam._conn = None

    def test_cam_die_system_exit_converted_to_runtime_error(self) -> None:
        with mock.patch.object(jiritsu_lib, "scan_sony", return_value=[0x0D29]), \
             mock.patch.object(jiritsu_lib, "connect_hardened", return_value=None), \
             contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError) as ctx:
                fw203_deployer.CamTransport()
            self.assertEqual(str(ctx.exception), "Camera connection failed (1)")
            self.assertIsInstance(ctx.exception.__cause__, SystemExit)

        # Verify app.Api catches converted RuntimeError rather than dying on SystemExit
        with mock.patch.object(jiritsu_lib, "scan_sony", return_value=[0x0D29]), \
             mock.patch.object(jiritsu_lib, "connect_hardened", return_value=None), \
             contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(io.StringIO()):
            res = app.Api().install_mod("ram")
            self.assertFalse(res["ok"])
            self.assertEqual(res["message"], "Camera connection failed (1)")


class TestLazyBuiltin18Looks(unittest.TestCase):
    stock: list[dict[str, Any]] = []

    @classmethod
    def setUpClass(cls) -> None:
        cls.stock = _load_stock_b3fcd71_looks()

    def test_lazy_o1_metadata_and_single_materialization(self) -> None:
        ns: dict[str, Any] = {}
        src = (REPO_ROOT / "builtin_18_looks.py").read_bytes()
        tree = ast.parse(src)
        node_count = sum(1 for _ in ast.walk(tree))
        self.assertLess(node_count, 1500)

        exec(compile(src, "builtin_18_looks.py", "exec"), ns)
        looks = ns["BUILTIN_18_LOOKS"]

        self.assertIsInstance(looks, list)
        self.assertFalse(looks._ready)
        self.assertEqual(len(looks), 18)
        self.assertFalse(looks._ready)
        self.assertTrue(bool(looks))
        self.assertFalse(looks._ready)

        decode_calls = 0
        orig_decode = ns["_decode_looks"]

        def _counted_decode() -> list[dict[str, Any]]:
            nonlocal decode_calls
            decode_calls += 1
            return orig_decode()

        ns["_decode_looks"] = _counted_decode
        self.assertEqual(len(looks), 18)
        self.assertEqual(decode_calls, 0)

        first = looks[0]
        self.assertEqual(first["id"], "zv_standard_st")
        self.assertTrue(looks._ready)
        self.assertEqual(decode_calls, 1)

        for _ in range(25):
            _ = list(looks)
            _ = looks[-1]
            _ = len(looks)
        self.assertEqual(decode_calls, 1)

    def test_100_percent_value_type_key_order_and_pack_parity_against_b3fcd71(self) -> None:
        fresh = builtin_18_looks._LazyBuiltinLooks()
        self.assertEqual(self.stock, fresh)
        fresh2 = builtin_18_looks._LazyBuiltinLooks()
        self.assertEqual(fresh2, self.stock)

        expected_keys = (
            "id",
            "name",
            "color",
            "source",
            "has_grid",
            "matrix",
            "chroma",
            "gamma",
            "grid",
        )
        for idx, (got, exp) in enumerate(zip(fresh, self.stock)):
            self.assertIs(type(got), dict, f"look {idx}")
            self.assertEqual(tuple(got.keys()), expected_keys, f"look {idx}")
            for k in expected_keys:
                self.assertIs(type(got[k]), type(exp[k]), f"look {idx} key {k}")
                self.assertEqual(got[k], exp[k], f"look {idx} key {k}")
            for list_key in ("matrix", "chroma", "gamma", "grid"):
                self.assertTrue(all(type(v) is int for v in got[list_key]))

        # Bit-identical CRC32-verified ZVLOOK01 binary pack & get_builtin_presets()
        self.assertEqual(
            lut_studio.pack_zvlook_bin(builtin_18_looks._LazyBuiltinLooks()),
            lut_studio.pack_zvlook_bin(self.stock),
        )
        self.assertEqual(lut_studio.get_builtin_presets(), self.stock)

    def test_big_endian_byteswap_and_struct_fallback_parity(self) -> None:
        # Simulate big-endian host by pre-swapping decoded arrays when sys.byteorder != 'little'
        import array as _arr
        import binascii as _ba

        gm_swapped = _arr.array("H")
        gm_swapped.frombytes(_ba.a2b_base64(builtin_18_looks._GM))
        gm_swapped.byteswap()
        gr_swapped = _arr.array("I")
        gr_swapped.frombytes(_ba.a2b_base64(builtin_18_looks._GR))
        gr_swapped.byteswap()

        with mock.patch.object(
            builtin_18_looks, "_GM", _ba.b2a_base64(gm_swapped.tobytes()).strip()
        ), mock.patch.object(
            builtin_18_looks, "_GR", _ba.b2a_base64(gr_swapped.tobytes()).strip()
        ), mock.patch.object(sys, "byteorder", "big"):
            self.assertEqual(builtin_18_looks._decode_looks(), self.stock)

        # Also exercise the struct.unpack fallback when array itemsize differs from 2 / 4.
        class _ExoticArray:
            def __init__(self, _tc: str) -> None:
                self.itemsize = 8

        with mock.patch("array.array", _ExoticArray):
            self.assertEqual(builtin_18_looks._decode_looks(), self.stock)

    def test_mutation_isolation_across_shared_grids_zero_grids_and_instances(self) -> None:
        looks = builtin_18_looks._LazyBuiltinLooks()
        seen_list_ids: set[int] = set()
        seen_dict_ids: set[int] = set()
        for lk in looks:
            self.assertNotIn(id(lk), seen_dict_ids)
            seen_dict_ids.add(id(lk))
            for key in ("matrix", "chroma", "gamma", "grid"):
                lst_id = id(lk[key])
                self.assertNotIn(lst_id, seen_list_ids, f"aliased {key} list detected")
                seen_list_ids.add(lst_id)
        self.assertEqual(len(seen_dict_ids), 18)
        self.assertEqual(len(seen_list_ids), 72)

        # Looks 0, 1, 2 share unique grid 0 in _GR; looks 0 and 2 also share identical gamma values.
        looks[0]["grid"][3] = -999999
        looks[0]["grid"].append(42)
        looks[0]["gamma"][0] = 77777
        looks[0]["matrix"][0] = -88888
        looks[0]["chroma"][0] = 66666

        for idx in range(1, 18):
            self.assertEqual(looks[idx], self.stock[idx], f"look {idx} mutated via look 0!")

        # Looks 3..7 all have zero grids (gi = -1); mutating look 3 must not touch looks 4..7.
        looks[3]["grid"][0] = 123456
        looks[3]["grid"].pop()
        for idx in (4, 5, 6, 7):
            self.assertEqual(looks[idx]["grid"], [0] * 405)
            self.assertEqual(looks[idx], self.stock[idx])

        # Fresh _LazyBuiltinLooks instance must remain pristine.
        pristine = builtin_18_looks._LazyBuiltinLooks()
        self.assertEqual(pristine, self.stock)

    def test_every_list_method_and_protocol_materializes_lazily(self) -> None:
        ref = self.stock
        extra = copy.deepcopy(ref[0])
        extra["id"] = "extra_look"

        def fresh_pair() -> tuple[builtin_18_looks._LazyBuiltinLooks, list[dict[str, Any]]]:
            z = builtin_18_looks._LazyBuiltinLooks()
            self.assertFalse(z._ready)
            return z, copy.deepcopy(ref)

        # getitem & slice
        z, s = fresh_pair()
        self.assertEqual(z[5], s[5])
        self.assertTrue(z._ready)

        z, s = fresh_pair()
        self.assertEqual(z[2:11:3], s[2:11:3])
        self.assertTrue(z._ready)

        # setitem & slice assignment
        z, s = fresh_pair()
        z[4] = copy.deepcopy(extra)
        s[4] = copy.deepcopy(extra)
        self.assertEqual(z, s)

        z, s = fresh_pair()
        z[1:3] = [copy.deepcopy(extra)]
        s[1:3] = [copy.deepcopy(extra)]
        self.assertEqual(len(z), 17)
        self.assertEqual(z, s)

        # delitem
        z, s = fresh_pair()
        del z[2]
        del s[2]
        self.assertEqual(len(z), 17)
        self.assertEqual(z, s)

        # iter & reversed
        z, s = fresh_pair()
        self.assertEqual([x["id"] for x in z], [x["id"] for x in s])

        z, s = fresh_pair()
        self.assertEqual([x["id"] for x in reversed(z)], [x["id"] for x in reversed(s)])

        # contains, index, count
        z, s = fresh_pair()
        self.assertIn(s[9], z)
        self.assertNotIn({"id": "missing"}, z)

        z, s = fresh_pair()
        self.assertEqual(z.index(s[12]), 12)

        z, s = fresh_pair()
        self.assertEqual(z.count(s[7]), 1)

        # eq / ne (both directions)
        z, s = fresh_pair()
        self.assertTrue(z == s)
        z, s = fresh_pair()
        self.assertTrue(s == z)
        z, s = fresh_pair()
        self.assertFalse(z != s)
        z, s = fresh_pair()
        self.assertTrue(z != [])
        z, s = fresh_pair()
        self.assertTrue([] != z)

        # ordering comparisons on scalar-replaced lists
        z, _ = fresh_pair()
        z[:] = [1, 2, 3]
        self.assertTrue(z < [1, 2, 4])
        self.assertTrue(z <= [1, 2, 3])
        self.assertTrue(z > [1, 2, 0])
        self.assertTrue(z >= [1, 2, 3])

        # add, radd, iadd, mul, rmul, imul
        z, s = fresh_pair()
        self.assertEqual(z + [extra], s + [extra])
        z, s = fresh_pair()
        self.assertEqual([extra] + z, [extra] + s)
        z, s = fresh_pair()
        z += [copy.deepcopy(extra)]
        s += [copy.deepcopy(extra)]
        self.assertEqual(len(z), 19)
        self.assertEqual(z, s)

        z, s = fresh_pair()
        self.assertEqual(len(z * 2), 36)
        self.assertEqual(z * 2, s * 2)
        z, s = fresh_pair()
        self.assertEqual(2 * z, 2 * s)
        z, s = fresh_pair()
        z *= 2
        s *= 2
        self.assertEqual(len(z), 36)
        self.assertEqual(z, s)

        # copy, copy.copy, copy.deepcopy
        z, s = fresh_pair()
        c1 = z.copy()
        self.assertIs(type(c1), list)
        self.assertEqual(c1, s)

        z, s = fresh_pair()
        c2 = copy.copy(z)
        self.assertIs(type(c2), list)
        self.assertEqual(c2, s)

        z, s = fresh_pair()
        c3 = copy.deepcopy(z)
        self.assertEqual(c3, s)
        c3[0]["grid"][0] = -123
        self.assertEqual(z[0]["grid"][0], s[0]["grid"][0])

        # pop, append, extend, insert, remove, clear, reverse, sort
        z, s = fresh_pair()
        self.assertEqual(z.pop(), s.pop())
        self.assertEqual(len(z), 17)
        self.assertEqual(z, s)

        z, s = fresh_pair()
        z.append(copy.deepcopy(extra))
        s.append(copy.deepcopy(extra))
        self.assertEqual(len(z), 19)
        self.assertEqual(z, s)

        z, s = fresh_pair()
        z.extend([copy.deepcopy(extra)])
        s.extend([copy.deepcopy(extra)])
        self.assertEqual(z, s)

        z, s = fresh_pair()
        z.insert(6, copy.deepcopy(extra))
        s.insert(6, copy.deepcopy(extra))
        self.assertEqual(z, s)

        z, s = fresh_pair()
        target = copy.deepcopy(s[10])
        z.remove(target)
        s.remove(target)
        self.assertEqual(len(z), 17)
        self.assertEqual(z, s)

        z, _ = fresh_pair()
        z.clear()
        self.assertEqual(len(z), 0)
        self.assertFalse(bool(z))
        self.assertEqual(list(z), [])

        z, s = fresh_pair()
        z.reverse()
        s.reverse()
        self.assertEqual(z, s)

        z, s = fresh_pair()
        z.sort(key=lambda item: item["id"])
        s.sort(key=lambda item: item["id"])
        self.assertEqual(z, s)

        # repr, str, pickle/reduce, json
        z, s = fresh_pair()
        self.assertEqual(repr(z), repr(s))
        z, s = fresh_pair()
        self.assertEqual(str(z), str(s))
        z, s = fresh_pair()
        unpickled = pickle.loads(pickle.dumps(z))
        self.assertIs(type(unpickled), list)
        self.assertEqual(unpickled, s)
        z, s = fresh_pair()
        self.assertEqual(json.dumps(z), json.dumps(s))

    def test_bad_condition_thrash_and_benchmark_smoke(self) -> None:
        # 1. Rapid USB preflight failure storm (disconnected, wrong PID, mid-handshake die)
        for step in range(90):
            mode = step % 3
            if mode == 0:
                with mock.patch.object(jiritsu_lib, "scan_sony", return_value=[]):
                    with self.assertRaisesRegex(RuntimeError, "0x0D29 / 0x0336"):
                        fw203_deployer.CamTransport()
            elif mode == 1:
                with mock.patch.object(jiritsu_lib, "scan_sony", return_value=[0x0D96]):
                    with self.assertRaisesRegex(RuntimeError, "0x0D96"):
                        fw203_deployer.CamTransport()
            else:
                with mock.patch.object(jiritsu_lib, "scan_sony", return_value=[0x0D29]), \
                     mock.patch.object(jiritsu_lib, "connect_hardened", return_value=None), \
                     contextlib.redirect_stdout(io.StringIO()), \
                     contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaisesRegex(RuntimeError, "Camera connection failed"):
                        fw203_deployer.CamTransport()
            self.assertIsNone(cam._conn)

        # 2. Repeated lazy materialize + destructive mutation + ZVLOOK01 pack thrash
        expected_pack = lut_studio.pack_zvlook_bin(self.stock)
        for step in range(40):
            inst = builtin_18_looks._LazyBuiltinLooks()
            self.assertEqual(lut_studio.pack_zvlook_bin(inst), expected_pack)
            inst[step % 18]["grid"][0] ^= 0x1234
            inst[step % 18]["gamma"][5] = (step * 17) & 0x3FF
            inst.pop()
        self.assertEqual(
            lut_studio.pack_zvlook_bin(builtin_18_looks._LazyBuiltinLooks()),
            expected_pack,
        )

        # 3. Smoke-run interleaved benchmark harness
        rounds = 21 if os.environ.get("ABAYCINE_RUN_BENCH") == "1" else 5
        report = run_interleaved_benchmarks(rounds=rounds, inner_cold=8, inner_warm=120)
        self.assertIn("MEASURED", report)
        self.assertIn("SIMULATED", report)


def _simulate_stock_cam_transport_init(clock: _SimClock, bus_pids: list[int]) -> str:
    """Stock b3fcd71 CamTransport.__init__ -> cam.C() -> jiritsu_lib.connect_hardened(4, 60)."""
    for _attempt in range(1, 5):
        present = [
            pid
            for pid in (0x0D29, 0x0336)
            if clock.bus_find(bus_pids, idProduct=pid)
        ]
        if not present:
            others = [
                d.idProduct
                for d in clock.bus_find(bus_pids)
                if d.idProduct not in (0x0D29, 0x0336)
            ]
            if others:
                return "SystemExit(1)"
            t0 = clock.now()
            found = False
            while clock.now() - t0 < 15.0:
                if clock.bus_find(bus_pids, idProduct=0x0D29):
                    found = True
                    break
                clock.sleep(0.5)
            if not found:
                continue
        clock.t += clock.connect_latency_s
        return "connected"
    return "SystemExit(1)"


def _simulate_new_cam_transport_init(clock: _SimClock, bus_pids: list[int]) -> str:
    """New CamTransport.__init__ with fail-fast scan_sony() preflight & SystemExit conversion."""
    with mock.patch.object(
        jiritsu_lib.usb.core,
        "find",
        side_effect=lambda **kw: clock.bus_find(bus_pids, **kw),
    ), mock.patch.object(
        jiritsu_lib,
        "libusb_backend",
        return_value="STUB_BACKEND",
    ), mock.patch.object(
        jiritsu_lib,
        "connect_hardened",
        side_effect=lambda **_kw: (
            clock.bus_find(bus_pids, idProduct=0x0D29),
            clock.bus_find(bus_pids, idProduct=0x0336),
            setattr(clock, "t", clock.t + clock.connect_latency_s),
            types.SimpleNamespace(stop=lambda: None),
        )[-1],
    ), mock.patch("atexit.register"), contextlib.redirect_stderr(io.StringIO()):
        cam._conn = None
        try:
            tr = fw203_deployer.CamTransport()
            tr.reset_conn()
            return "connected"
        except RuntimeError as exc:
            return f"RuntimeError({exc})"


def run_interleaved_benchmarks(
    rounds: int = 21,
    inner_cold: int = 20,
    inner_warm: int = 300,
) -> str:
    """Run 21-round interleaved AB/BA MEASURED and SIMULATED benchmarks."""
    stock_src = _load_stock_b3fcd71_source()
    new_src = (REPO_ROOT / "builtin_18_looks.py").read_bytes()
    stock_pyc = marshal.dumps(compile(stock_src, "stock_builtin_18_looks.py", "exec"))
    new_pyc = marshal.dumps(compile(new_src, "new_builtin_18_looks.py", "exec"))

    def measure_pair(
        fn_base: Callable[[], None],
        fn_new: Callable[[], None],
        iters: int,
    ) -> tuple[list[float], list[float]]:
        base_ms: list[float] = []
        new_ms: list[float] = []
        fn_base()
        fn_new()
        for r in range(rounds):
            if r % 2 == 0:
                t0 = time.perf_counter()
                for _ in range(iters):
                    fn_base()
                base_ms.append((time.perf_counter() - t0) * 1000.0 / iters)
                t1 = time.perf_counter()
                for _ in range(iters):
                    fn_new()
                new_ms.append((time.perf_counter() - t1) * 1000.0 / iters)
            else:
                t1 = time.perf_counter()
                for _ in range(iters):
                    fn_new()
                new_ms.append((time.perf_counter() - t1) * 1000.0 / iters)
                t0 = time.perf_counter()
                for _ in range(iters):
                    fn_base()
                base_ms.append((time.perf_counter() - t0) * 1000.0 / iters)
        return base_ms, new_ms

    cold_b, cold_n = measure_pair(
        lambda: exec(compile(stock_src, "stock.py", "exec"), {}),
        lambda: exec(compile(new_src, "new.py", "exec"), {}),
        inner_cold,
    )

    def _stock_cold_mat() -> None:
        ns: dict[str, Any] = {}
        exec(compile(stock_src, "stock.py", "exec"), ns)
        _ = ns["BUILTIN_18_LOOKS"][0]["grid"][0]

    def _new_cold_mat() -> None:
        ns: dict[str, Any] = {}
        exec(compile(new_src, "new.py", "exec"), ns)
        _ = ns["BUILTIN_18_LOOKS"][0]["grid"][0]

    cold_mat_b, cold_mat_n = measure_pair(_stock_cold_mat, _new_cold_mat, inner_cold)

    warm_b, warm_n = measure_pair(
        lambda: exec(marshal.loads(stock_pyc), {}),
        lambda: exec(marshal.loads(new_pyc), {}),
        inner_warm,
    )

    def _stock_warm_mat() -> None:
        ns: dict[str, Any] = {}
        exec(marshal.loads(stock_pyc), ns)
        _ = ns["BUILTIN_18_LOOKS"][0]["grid"][0]

    def _new_warm_mat() -> None:
        ns: dict[str, Any] = {}
        exec(marshal.loads(new_pyc), ns)
        _ = ns["BUILTIN_18_LOOKS"][0]["grid"][0]

    warm_mat_b, warm_mat_n = measure_pair(_stock_warm_mat, _new_warm_mat, inner_warm)

    lines = [
        f"=== {rounds}-Round Interleaved MEASURED Benchmarks (builtin_18_looks.py) ===",
        f"Source size: {len(stock_src):,} B -> {len(new_src):,} B | "
        f".pyc marshal: {len(stock_pyc):,} B -> {len(new_pyc):,} B | "
        f"AST nodes: {sum(1 for _ in ast.walk(ast.parse(stock_src))):,} -> "
        f"{sum(1 for _ in ast.walk(ast.parse(new_src))):,}",
    ]
    for label, bm, nm in (
        ("Cold -B import (unmaterialized)", cold_b, cold_n),
        ("Cold -B import + materialize 18 looks", cold_mat_b, cold_mat_n),
        ("Warm .pyc import (unmaterialized)", warm_b, warm_n),
        ("Warm .pyc import + materialize (honest)", warm_mat_b, warm_mat_n),
    ):
        b_med = statistics.median(bm)
        n_med = statistics.median(nm)
        ratio = b_med / n_med if n_med > 0 else 0.0
        lines.append(
            f"  [MEASURED] {label:40s}: {b_med:8.4f} ms -> {n_med:8.4f} ms ({ratio:6.2f}x)"
        )

    lines.append(
        f"\n=== {rounds}-Round Interleaved SIMULATED Benchmarks (CamTransport.__init__) ==="
    )
    lines.append(
        "Explicit latency model: libusb bus scan = 0.25 ms/call, "
        "wait_for poll sleep = 500 ms (15 s/attempt x 4 attempts), "
        "Senser handshake = 12.00 ms"
    )
    for label, pids, scan_ms in (
        ("Camera disconnected (bus=[])", [], 0.00025),
        ("Camera disconnected slow hub (1.5 ms/scan)", [], 0.00150),
        ("Wrong USB mode MTP/PTP (bus=[0x0D96])", [0x0D96], 0.00025),
        ("Connected MSC 0x0D29 pass-through (honest)", [0x0D29], 0.00025),
    ):
        sim_b: list[float] = []
        sim_n: list[float] = []
        scans_b = 0
        scans_n = 0
        out_b = ""
        out_n = ""
        for r in range(rounds):
            if r % 2 == 0:
                cb = _SimClock(scan_latency_s=scan_ms)
                out_b = _simulate_stock_cam_transport_init(cb, pids)
                sim_b.append(cb.now() * 1000.0)
                scans_b = cb.usb_scans
                cn = _SimClock(scan_latency_s=scan_ms)
                out_n = _simulate_new_cam_transport_init(cn, pids)
                sim_n.append(cn.now() * 1000.0)
                scans_n = cn.usb_scans
            else:
                cn = _SimClock(scan_latency_s=scan_ms)
                out_n = _simulate_new_cam_transport_init(cn, pids)
                sim_n.append(cn.now() * 1000.0)
                scans_n = cn.usb_scans
                cb = _SimClock(scan_latency_s=scan_ms)
                out_b = _simulate_stock_cam_transport_init(cb, pids)
                sim_b.append(cb.now() * 1000.0)
                scans_b = cb.usb_scans
        b_med = statistics.median(sim_b)
        n_med = statistics.median(sim_n)
        ratio = b_med / n_med if n_med > 0 else 0.0
        lines.append(
            f"  [SIMULATED] {label:42s}: {b_med:10.3f} ms ({scans_b:3d} scans, {out_b}) -> "
            f"{n_med:6.3f} ms ({scans_n:2d} scans, {out_n}) [{ratio:9.2f}x]"
        )

    return "\n".join(lines)


if __name__ == "__main__":
    if "--bench" in sys.argv:
        print(run_interleaved_benchmarks(rounds=21, inner_cold=25, inner_warm=400))
    else:
        unittest.main(verbosity=2)
