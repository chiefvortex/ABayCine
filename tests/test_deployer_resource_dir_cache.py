"""
Isolated pure-stdlib unittest and 21-round interleaved MEASURED benchmark suite
for fw203_deployer.resource_dir() lazy realpath / _MEIPASS caching.
"""
from __future__ import annotations

import gc
import importlib.util
import inspect
import os
import statistics
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from typing import Any, Callable


def _install_usb_and_ui_stubs() -> None:
    """Hard-block real USB / libusb and stub webview before importing project code."""
    def _blocked_usb_find(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("REAL USB BLOCKED")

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
        mod = types.ModuleType(mod_name)
        if mod_name == "usb.core":
            mod.find = _blocked_usb_find  # type: ignore[attr-defined]
        elif mod_name == "libusb_package":
            mod.find = _blocked_usb_find  # type: ignore[attr-defined]
            mod.get_libusb1_backend = lambda *a, **kw: None  # type: ignore[attr-defined]
        sys.modules[mod_name] = mod

    usb_pkg = sys.modules["usb"]
    usb_pkg.core = sys.modules["usb.core"]  # type: ignore[attr-defined]
    usb_pkg.util = sys.modules["usb.util"]  # type: ignore[attr-defined]
    usb_pkg.backend = sys.modules["usb.backend"]  # type: ignore[attr-defined]
    backend_pkg = sys.modules["usb.backend"]
    backend_pkg.libusb1 = sys.modules["usb.backend.libusb1"]  # type: ignore[attr-defined]
    backend_pkg.libusb0 = sys.modules["usb.backend.libusb0"]  # type: ignore[attr-defined]
    backend_pkg.openusb = sys.modules["usb.backend.openusb"]  # type: ignore[attr-defined]

    if "webview" not in sys.modules:
        wv = types.ModuleType("webview")
        wv.OPEN_DIALOG = 10  # type: ignore[attr-defined]
        wv.SAVE_DIALOG = 20  # type: ignore[attr-defined]
        wv.Window = object  # type: ignore[attr-defined]
        wv.create_window = lambda *a, **kw: None  # type: ignore[attr-defined]
        wv.start = lambda *a, **kw: None  # type: ignore[attr-defined]
        sys.modules["webview"] = wv


_install_usb_and_ui_stubs()

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app  # noqa: E402
import fw203_deployer  # noqa: E402


def _ref_resource_dir(mod: Any = fw203_deployer) -> Path:
    """Verbatim stock-main (b3fcd71) reference implementation of resource_dir()."""
    mod_sys = mod.sys
    if getattr(mod_sys, "frozen", False) and hasattr(mod_sys, "_MEIPASS"):
        return Path(mod_sys._MEIPASS)
    return Path(mod.__file__).resolve().parent


class _SysAndFileGuard:
    """Context manager restoring sys.frozen, sys._MEIPASS, __file__, and _cache."""

    def __init__(self, mod: Any = fw203_deployer) -> None:
        self._mod = mod
        self._had_frozen = "frozen" in sys.__dict__
        self._old_frozen = sys.__dict__.get("frozen")
        self._had_meipass = "_MEIPASS" in sys.__dict__
        self._old_meipass = sys.__dict__.get("_MEIPASS")
        self._old_file = mod.__file__
        self._had_cache = "_cache" in mod.resource_dir.__dict__
        self._old_cache = mod.resource_dir.__dict__.get("_cache")

    def __enter__(self) -> _SysAndFileGuard:
        if "frozen" in sys.__dict__:
            delattr(sys, "frozen")
        if "_MEIPASS" in sys.__dict__:
            delattr(sys, "_MEIPASS")
        if "_cache" in self._mod.resource_dir.__dict__:
            delattr(self._mod.resource_dir, "_cache")
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._had_frozen:
            setattr(sys, "frozen", self._old_frozen)
        elif "frozen" in sys.__dict__:
            delattr(sys, "frozen")

        if self._had_meipass:
            setattr(sys, "_MEIPASS", self._old_meipass)
        elif "_MEIPASS" in sys.__dict__:
            delattr(sys, "_MEIPASS")

        self._mod.__file__ = self._old_file
        if self._had_cache:
            self._mod.resource_dir._cache = self._old_cache
        elif "_cache" in self._mod.resource_dir.__dict__:
            delattr(self._mod.resource_dir, "_cache")


class TestDeployerResourceDirCache(unittest.TestCase):
    def test_real_usb_hard_blocked(self) -> None:
        expected_mods = (
            "usb",
            "usb.core",
            "usb.util",
            "usb.backend",
            "usb.backend.libusb1",
            "usb.backend.libusb0",
            "usb.backend.openusb",
            "libusb_package",
        )
        for name in expected_mods:
            self.assertIn(name, sys.modules)
            self.assertIsInstance(sys.modules[name], types.ModuleType)

        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.core"].find(idVendor=0x054C)

        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["libusb_package"].find(idVendor=0x054C)

        status = fw203_deployer.check_camera_usb()
        self.assertFalse(status["connected"])
        self.assertFalse(status["ready"])
        self.assertEqual(status["pid"], "")
        self.assertIn("REAL USB BLOCKED", status["mode"])

    def test_signature_and_payload_untouched(self) -> None:
        sig = inspect.signature(fw203_deployer.resource_dir)
        self.assertEqual(len(sig.parameters), 0)

        head_chk = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        if head_chk.returncode == 0:
            proc = subprocess.run(
                ["git", "status", "--porcelain", "--", "payload"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(proc.stdout.strip(), "", "payload/* must remain untouched")

    def test_zero_import_time_resolve_calls_and_lazy_cache_init(self) -> None:
        deployer_path = REPO_ROOT / "fw203_deployer.py"
        orig_resolve = Path.resolve
        orig_realpath = os.path.realpath
        resolve_calls = 0
        realpath_calls = 0

        def _counting_resolve(self_path: Path, *args: Any, **kwargs: Any) -> Path:
            nonlocal resolve_calls
            resolve_calls += 1
            return orig_resolve(self_path, *args, **kwargs)

        def _counting_realpath(p: Any, *args: Any, **kwargs: Any) -> Any:
            nonlocal realpath_calls
            realpath_calls += 1
            return orig_realpath(p, *args, **kwargs)

        spec = importlib.util.spec_from_file_location(
            "_fresh_fw203_deployer_import_check", str(deployer_path)
        )
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        fresh_mod = importlib.util.module_from_spec(spec)

        Path.resolve = _counting_resolve  # type: ignore[method-assign]
        os.path.realpath = _counting_realpath  # type: ignore[assignment]
        try:
            with _SysAndFileGuard(fw203_deployer):
                spec.loader.exec_module(fresh_mod)
                self.assertEqual(resolve_calls, 0, "import must execute 0 Path.resolve() calls")
                self.assertEqual(realpath_calls, 0, "import must execute 0 os.path.realpath() calls")
                self.assertNotIn("_cache", fresh_mod.resource_dir.__dict__)

                first = fresh_mod.resource_dir()
                self.assertEqual(resolve_calls, 1)
                self.assertIn("_cache", fresh_mod.resource_dir.__dict__)

                for _ in range(50):
                    again = fresh_mod.resource_dir()
                    self.assertIs(again, first)
                self.assertEqual(resolve_calls, 1, "warm calls must execute 0 Path.resolve() calls")
                self.assertEqual(first, orig_resolve(Path(fresh_mod.__file__)).parent)
        finally:
            Path.resolve = orig_resolve  # type: ignore[method-assign]
            os.path.realpath = orig_realpath  # type: ignore[assignment]
            sys.modules.pop("_fresh_fw203_deployer_import_check", None)

    def test_normal_mode_equivalence_and_falsy_frozen_values(self) -> None:
        with _SysAndFileGuard(fw203_deployer):
            expected = _ref_resource_dir(fw203_deployer)
            got = fw203_deployer.resource_dir()
            self.assertEqual(got, expected)
            self.assertIs(type(got), type(expected))
            self.assertTrue((got / "payload").is_dir())
            self.assertTrue((got / "vendor").is_dir())
            self.assertTrue((got / "lut_packs_56").is_dir())
            self.assertTrue((got / "ui" / "index.html").is_file())

            for falsy in (False, 0, "", None):
                setattr(sys, "frozen", falsy)
                self.assertEqual(fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer))

    def test_symlinked_file_and_deep_symlink_chain_equivalence(self) -> None:
        orig_resolve = Path.resolve
        resolve_calls = 0

        def _counting_resolve(self_path: Path, *args: Any, **kwargs: Any) -> Path:
            nonlocal resolve_calls
            resolve_calls += 1
            return orig_resolve(self_path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as td, _SysAndFileGuard(fw203_deployer):
            td_path = Path(td)
            real_bundle = td_path / "physical_bundle" / "Contents" / "Resources"
            real_bundle.mkdir(parents=True)
            real_script = real_bundle / "fw203_deployer.py"
            real_script.write_text("# test stub\n", encoding="utf-8")
            canonical_bundle = orig_resolve(real_bundle)

            # 1) Direct symlinked script file
            file_link_dir = td_path / "launcher_bin"
            file_link_dir.mkdir()
            file_link = file_link_dir / "fw203_deployer.py"
            file_link.symlink_to(real_script)

            # 2) Symlinked parent directory
            dir_link = td_path / "current_release"
            dir_link.symlink_to(real_bundle)

            # 3) 8-hop nested symlink chain
            cur = real_bundle
            for hop in range(8):
                nxt = td_path / f"symlink_hop_{hop}"
                nxt.symlink_to(cur)
                cur = nxt
            deep_chain_script = cur / "fw203_deployer.py"

            for candidate in (file_link, dir_link / "fw203_deployer.py", deep_chain_script):
                fw203_deployer.__file__ = str(candidate)
                expected = _ref_resource_dir(fw203_deployer)
                self.assertEqual(expected, canonical_bundle)

                Path.resolve = _counting_resolve  # type: ignore[method-assign]
                try:
                    resolve_calls = 0
                    first = fw203_deployer.resource_dir()
                    self.assertEqual(first, expected)
                    self.assertEqual(resolve_calls, 1)

                    for _ in range(25):
                        self.assertIs(fw203_deployer.resource_dir(), first)
                    self.assertEqual(resolve_calls, 1)
                finally:
                    Path.resolve = orig_resolve  # type: ignore[method-assign]

    def test_frozen_meipass_mode_equivalence_and_zero_resolve(self) -> None:
        orig_resolve = Path.resolve

        def _forbidden_resolve(*_args: Any, **_kwargs: Any) -> Path:
            raise AssertionError("Path.resolve() must never run in frozen _MEIPASS mode")

        with tempfile.TemporaryDirectory() as td, _SysAndFileGuard(fw203_deployer):
            td_path = Path(td)
            real_mei = td_path / "_MEI_real"
            real_mei.mkdir()
            sym_mei = td_path / "_MEI_symlink"
            sym_mei.symlink_to(real_mei)

            cases: list[tuple[Any, Any]] = [
                (True, str(real_mei)),
                (True, str(sym_mei)),  # Base Path(sys._MEIPASS) does NOT resolve symlinks
                (True, Path(real_mei)),
                (1, "relative/_MEI_dir"),
                ("macosx_app", ""),
            ]
            for frozen_val, meipass_val in cases:
                setattr(sys, "frozen", frozen_val)
                setattr(sys, "_MEIPASS", meipass_val)
                expected = _ref_resource_dir(fw203_deployer)

                Path.resolve = _forbidden_resolve  # type: ignore[method-assign]
                try:
                    first = fw203_deployer.resource_dir()
                    self.assertEqual(first, expected)
                    self.assertIs(type(first), type(expected))
                    for _ in range(20):
                        self.assertIs(fw203_deployer.resource_dir(), first)
                finally:
                    Path.resolve = orig_resolve  # type: ignore[method-assign]

    def test_frozen_without_meipass_and_stale_meipass_parity(self) -> None:
        with tempfile.TemporaryDirectory() as td, _SysAndFileGuard(fw203_deployer):
            td_path = Path(td)
            dir_a = td_path / "dir_a"
            dir_b = td_path / "dir_b"
            dir_a.mkdir()
            dir_b.mkdir()
            file_a = dir_a / "fw203_deployer.py"
            file_b = dir_b / "fw203_deployer.py"
            file_a.write_text("# a\n", encoding="utf-8")
            file_b.write_text("# b\n", encoding="utf-8")

            # Frozen=True without _MEIPASS must fall through to Path(__file__).resolve().parent
            setattr(sys, "frozen", True)
            self.assertFalse(hasattr(sys, "_MEIPASS"))
            fw203_deployer.__file__ = str(file_a)
            self.assertEqual(
                fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer)
            )

            # Mutating __file__ while still frozen-without-_MEIPASS must invalidate & re-resolve
            fw203_deployer.__file__ = str(file_b)
            self.assertEqual(
                fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer)
            )

            # Non-frozen with stale _MEIPASS left on sys must ignore _MEIPASS
            setattr(sys, "frozen", False)
            setattr(sys, "_MEIPASS", str(td_path / "stale_meipass"))
            self.assertEqual(
                fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer)
            )
            delattr(sys, "frozen")
            self.assertEqual(
                fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer)
            )

    def test_cross_branch_key_collision_guard(self) -> None:
        with _SysAndFileGuard(fw203_deployer):
            same_key = fw203_deployer.__file__
            # Warm normal mode with __file__ == same_key -> parent directory
            normal_res = fw203_deployer.resource_dir()
            self.assertEqual(normal_res, _ref_resource_dir(fw203_deployer))

            # Switch to frozen mode with _MEIPASS == exact same string as __file__
            setattr(sys, "frozen", True)
            setattr(sys, "_MEIPASS", same_key)
            frozen_res = fw203_deployer.resource_dir()
            self.assertEqual(frozen_res, _ref_resource_dir(fw203_deployer))
            self.assertEqual(frozen_res, Path(same_key))
            self.assertNotEqual(frozen_res, normal_res)

            # Flip back to normal mode -> must immediately return parent directory again
            delattr(sys, "frozen")
            back_res = fw203_deployer.resource_dir()
            self.assertEqual(back_res, normal_res)
            self.assertEqual(back_res, _ref_resource_dir(fw203_deployer))

    def test_dynamic_monkeypatch_transitions_and_manual_cache_clear(self) -> None:
        with tempfile.TemporaryDirectory() as td, _SysAndFileGuard(fw203_deployer):
            td_path = Path(td)
            alt_dir_1 = td_path / "alt_1"
            alt_dir_2 = td_path / "alt_2"
            mei_dir_1 = td_path / "_MEI_one"
            mei_dir_2 = td_path / "_MEI_two"
            for d in (alt_dir_1, alt_dir_2, mei_dir_1, mei_dir_2):
                d.mkdir(parents=True)
            alt_file_1 = alt_dir_1 / "fw203_deployer.py"
            alt_file_2 = alt_dir_2 / "fw203_deployer.py"
            alt_file_1.write_text("# 1\n", encoding="utf-8")
            alt_file_2.write_text("# 2\n", encoding="utf-8")
            orig_file = fw203_deployer.__file__

            # 1. normal
            self.assertEqual(fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer))

            # 2. -> frozen (_MEIPASS = mei_dir_1)
            setattr(sys, "frozen", True)
            setattr(sys, "_MEIPASS", str(mei_dir_1))
            self.assertEqual(fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer))
            self.assertEqual(fw203_deployer.resource_dir(), Path(str(mei_dir_1)))

            # 3. -> moved _MEIPASS (_MEIPASS = mei_dir_2)
            setattr(sys, "_MEIPASS", str(mei_dir_2))
            self.assertEqual(fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer))
            self.assertEqual(fw203_deployer.resource_dir(), Path(str(mei_dir_2)))

            # 4. -> changed __file__ while frozen (still returns mei_dir_2) then unfrozen
            fw203_deployer.__file__ = str(alt_file_1)
            self.assertEqual(fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer))
            setattr(sys, "frozen", False)
            self.assertEqual(fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer))
            self.assertEqual(fw203_deployer.resource_dir(), alt_dir_1.resolve())

            # 5. -> changed __file__ again in non-frozen mode
            fw203_deployer.__file__ = str(alt_file_2)
            self.assertEqual(fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer))
            self.assertEqual(fw203_deployer.resource_dir(), alt_dir_2.resolve())

            # 6. -> frozen without _MEIPASS
            setattr(sys, "frozen", True)
            delattr(sys, "_MEIPASS")
            self.assertEqual(fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer))

            # 7. -> normal (restored original __file__, deleted frozen)
            delattr(sys, "frozen")
            fw203_deployer.__file__ = orig_file
            self.assertEqual(fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer))

            # 8. Manual cache clears (None and delattr) recover seamlessly
            fw203_deployer.resource_dir._cache = None  # type: ignore[attr-defined]
            self.assertEqual(fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer))
            delattr(fw203_deployer.resource_dir, "_cache")
            self.assertEqual(fw203_deployer.resource_dir(), _ref_resource_dir(fw203_deployer))

    def test_downstream_callers_integration(self) -> None:
        with tempfile.TemporaryDirectory() as td, _SysAndFileGuard(fw203_deployer):
            td_path = Path(td)
            sd_root = td_path / "SD_CARD"
            sd_root.mkdir()

            # app.Api.install_56_packs_to_sd uses resource_dir() / "lut_packs_56"
            api = app.Api()
            res = api.install_56_packs_to_sd(str(sd_root))
            self.assertTrue(res["ok"], msg=str(res))
            self.assertEqual(res["count"], 4)
            self.assertTrue((sd_root / "ZVC").is_dir())

            # Fake frozen bundle verifying FW203Deployer & CamTransport follow _MEIPASS
            fake_mei = td_path / "frozen_bundle"
            (fake_mei / "vendor").mkdir(parents=True)
            (fake_mei / "payload").mkdir(parents=True)

            fake_cam = types.ModuleType("cam")
            connect_calls = 0

            def _fake_connect() -> None:
                nonlocal connect_calls
                connect_calls += 1

            fake_cam.C = _fake_connect  # type: ignore[attr-defined]
            fake_cam._conn = None  # type: ignore[attr-defined]

            old_cam = sys.modules.get("cam")
            old_pmca_root = os.environ.get("PMCA_ROOT")
            sys.modules["cam"] = fake_cam
            try:
                setattr(sys, "frozen", True)
                setattr(sys, "_MEIPASS", str(fake_mei))
                deployer = fw203_deployer.FW203Deployer()
                self.assertEqual(deployer.payload_dir, fake_mei / "payload")
                self.assertEqual(os.environ.get("PMCA_ROOT"), str(fake_mei / "vendor"))
                self.assertEqual(connect_calls, 1)
            finally:
                if old_cam is None:
                    sys.modules.pop("cam", None)
                else:
                    sys.modules["cam"] = old_cam
                if old_pmca_root is None:
                    os.environ.pop("PMCA_ROOT", None)
                else:
                    os.environ["PMCA_ROOT"] = old_pmca_root

    def test_benchmark_harness_smoke(self) -> None:
        print_full = os.environ.get("ABAYCINE_PRINT_BENCH", "") == "1"
        rounds = 21 if print_full else 5
        iters = 3000 if print_full else 400
        results = run_interleaved_benchmarks(rounds=rounds, iterations=iters)
        self.assertGreaterEqual(len(results), 6)
        by_id = {row["id"]: row for row in results}
        self.assertGreater(by_id["normal_repo"]["speedup"], 10.0)
        self.assertGreater(by_id["normal_symlink"]["speedup"], 20.0)
        self.assertGreater(by_id["frozen_meipass"]["speedup"], 3.0)
        self.assertGreater(by_id["cold_first_call"]["speedup"], 0.65)
        self.assertLess(by_id["cold_first_call"]["speedup"], 1.50)
        if print_full:
            print("\n" + format_benchmark_markdown(results, rounds=rounds))


def _stats_ns(samples_ns: list[float]) -> dict[str, float]:
    med = statistics.median(samples_ns)
    if len(samples_ns) >= 4:
        q = statistics.quantiles(samples_ns, n=4)
        iqr = q[2] - q[0]
    else:
        iqr = max(samples_ns) - min(samples_ns)
    return {
        "median_ns": med,
        "iqr_ns": iqr,
        "min_ns": min(samples_ns),
        "max_ns": max(samples_ns),
    }


def _measure_interleaved(
    base_step: Callable[[int], None],
    opt_step: Callable[[int], None],
    *,
    rounds: int,
    iterations: int,
    warmup: int = 64,
) -> tuple[dict[str, float], dict[str, float]]:
    for i in range(warmup):
        base_step(i)
        opt_step(i)

    base_samples: list[float] = []
    opt_samples: list[float] = []

    for r in range(rounds):
        gc.collect()
        gc_was_enabled = gc.isenabled()
        gc.disable()
        try:
            if r % 2 == 0:
                t0 = time.perf_counter_ns()
                for i in range(iterations):
                    base_step(i)
                t1 = time.perf_counter_ns()
                for i in range(iterations):
                    opt_step(i)
                t2 = time.perf_counter_ns()
                base_samples.append((t1 - t0) / iterations)
                opt_samples.append((t2 - t1) / iterations)
            else:
                t0 = time.perf_counter_ns()
                for i in range(iterations):
                    opt_step(i)
                t1 = time.perf_counter_ns()
                for i in range(iterations):
                    base_step(i)
                t2 = time.perf_counter_ns()
                opt_samples.append((t1 - t0) / iterations)
                base_samples.append((t2 - t1) / iterations)
        finally:
            if gc_was_enabled:
                gc.enable()

    return _stats_ns(base_samples), _stats_ns(opt_samples)


def run_interleaved_benchmarks(
    rounds: int = 21, iterations: int = 3000
) -> list[dict[str, Any]]:
    """Run 21-round alternating interleaved MEASURED benchmarks across all regimes."""
    results: list[dict[str, Any]] = []
    opt_fn = fw203_deployer.resource_dir

    with tempfile.TemporaryDirectory() as td, _SysAndFileGuard(fw203_deployer):
        td_path = Path(td)
        real_bundle = td_path / "app_bundle" / "Contents" / "Resources"
        real_bundle.mkdir(parents=True)
        (real_bundle / "fw203_deployer.py").write_text("# bench\n", encoding="utf-8")

        # 2-hop symlinked launcher path (typical venv / Homebrew / macOS launcher layout)
        hop_a = td_path / "venv_site_link"
        hop_a.symlink_to(real_bundle)
        hop_b = td_path / "active_launcher"
        hop_b.symlink_to(hop_a)
        symlink_2hop_file = str(hop_b / "fw203_deployer.py")

        # 8-hop deep symlink chain for bad-condition stress
        cur = real_bundle
        deep_chain_files: list[str] = []
        for idx in range(8):
            nxt = td_path / f"deep_hop_{idx}"
            nxt.symlink_to(cur)
            cur = nxt
            deep_chain_files.append(str(cur / "fw203_deployer.py"))
        deep_8hop_file = deep_chain_files[-1]

        alt_bundle = td_path / "alt_bundle" / "Contents" / "Resources"
        alt_bundle.mkdir(parents=True)
        (alt_bundle / "fw203_deployer.py").write_text("# bench2\n", encoding="utf-8")
        cur2 = alt_bundle
        for idx in range(8):
            nxt2 = td_path / f"deep_alt_hop_{idx}"
            nxt2.symlink_to(cur2)
            cur2 = nxt2
        deep_8hop_alt_file = str(cur2 / "fw203_deployer.py")

        repo_file = fw203_deployer.__file__

        # 1) Normal mode (symlinked 2-hop launcher __file__)
        fw203_deployer.__file__ = symlink_2hop_file
        if "_cache" in opt_fn.__dict__:
            delattr(opt_fn, "_cache")
        b_st, o_st = _measure_interleaved(
            lambda _i: _ref_resource_dir(fw203_deployer),
            lambda _i: opt_fn(),
            rounds=rounds,
            iterations=iterations,
        )
        results.append(
            {
                "id": "normal_symlink",
                "label": "Normal non-frozen mode (2-hop symlinked launcher `__file__`)",
                "before": b_st,
                "after": o_st,
                "speedup": b_st["median_ns"] / o_st["median_ns"],
            }
        )

        # 2) Normal mode (direct repo worktree __file__)
        fw203_deployer.__file__ = repo_file
        if "_cache" in opt_fn.__dict__:
            delattr(opt_fn, "_cache")
        b_st, o_st = _measure_interleaved(
            lambda _i: _ref_resource_dir(fw203_deployer),
            lambda _i: opt_fn(),
            rounds=rounds,
            iterations=iterations,
        )
        results.append(
            {
                "id": "normal_repo",
                "label": "Normal non-frozen mode (direct worktree `__file__`)",
                "before": b_st,
                "after": o_st,
                "speedup": b_st["median_ns"] / o_st["median_ns"],
            }
        )

        # 3) Deep 8-hop symlink chain steady-state
        fw203_deployer.__file__ = deep_8hop_file
        if "_cache" in opt_fn.__dict__:
            delattr(opt_fn, "_cache")
        b_st, o_st = _measure_interleaved(
            lambda _i: _ref_resource_dir(fw203_deployer),
            lambda _i: opt_fn(),
            rounds=rounds,
            iterations=max(400, iterations // 3),
        )
        results.append(
            {
                "id": "deep_symlink_steady",
                "label": "Deep 8-hop symlink chain `__file__` (steady-state)",
                "before": b_st,
                "after": o_st,
                "speedup": b_st["median_ns"] / o_st["median_ns"],
            }
        )

        # 4) Frozen PyInstaller _MEIPASS mode
        setattr(sys, "frozen", True)
        setattr(sys, "_MEIPASS", str(real_bundle))
        if "_cache" in opt_fn.__dict__:
            delattr(opt_fn, "_cache")
        b_st, o_st = _measure_interleaved(
            lambda _i: _ref_resource_dir(fw203_deployer),
            lambda _i: opt_fn(),
            rounds=rounds,
            iterations=iterations,
        )
        results.append(
            {
                "id": "frozen_meipass",
                "label": "Frozen PyInstaller `_MEIPASS` mode (`sys.frozen=True`)",
                "before": b_st,
                "after": o_st,
                "speedup": b_st["median_ns"] / o_st["median_ns"],
            }
        )

        # 5) [Bad cond] Deep 8-hop symlink chain + repeated invalidation every 4 calls (25% miss)
        delattr(sys, "frozen")
        delattr(sys, "_MEIPASS")
        pair_8hop = (deep_8hop_file, deep_8hop_alt_file)

        def _bad_cond_base(i: int) -> None:
            fw203_deployer.__file__ = pair_8hop[(i >> 2) & 1]
            _ref_resource_dir(fw203_deployer)

        def _bad_cond_opt(i: int) -> None:
            fw203_deployer.__file__ = pair_8hop[(i >> 2) & 1]
            opt_fn()

        b_st, o_st = _measure_interleaved(
            _bad_cond_base,
            _bad_cond_opt,
            rounds=rounds,
            iterations=max(400, iterations // 3),
        )
        results.append(
            {
                "id": "bad_cond_periodic_invalidation",
                "label": "**[Bad cond]** Deep 8-hop symlink chain + `__file__` invalidation every 4 calls",
                "before": b_st,
                "after": o_st,
                "speedup": b_st["median_ns"] / o_st["median_ns"],
            }
        )

        # 6) [Bad cond — worst-case thrash] 100% every-call __file__ mutation across 8-hop chains
        def _thrash_base(i: int) -> None:
            fw203_deployer.__file__ = pair_8hop[i & 1]
            _ref_resource_dir(fw203_deployer)

        def _thrash_opt(i: int) -> None:
            fw203_deployer.__file__ = pair_8hop[i & 1]
            opt_fn()

        b_st, o_st = _measure_interleaved(
            _thrash_base,
            _thrash_opt,
            rounds=rounds,
            iterations=max(400, iterations // 4),
        )
        results.append(
            {
                "id": "bad_cond_100pct_thrash",
                "label": "**[Bad cond]** 100% every-call `__file__` thrash across 8-hop symlink chains",
                "before": b_st,
                "after": o_st,
                "speedup": b_st["median_ns"] / o_st["median_ns"],
            }
        )

        # 7) [Honest ~1.0x] Cold first call (uncached _cache cleared before every call)
        fw203_deployer.__file__ = repo_file
        opt_dict = opt_fn.__dict__

        def _cold_base(_i: int) -> None:
            opt_dict.pop("_cache", None)
            _ref_resource_dir(fw203_deployer)

        def _cold_opt(_i: int) -> None:
            opt_dict.pop("_cache", None)
            opt_fn()

        b_st, o_st = _measure_interleaved(
            _cold_base,
            _cold_opt,
            rounds=rounds,
            iterations=max(400, iterations // 3),
        )
        results.append(
            {
                "id": "cold_first_call",
                "label": "**[Honest ~1.0x]** Cold first call (`_cache` absent before call)",
                "before": b_st,
                "after": o_st,
                "speedup": b_st["median_ns"] / o_st["median_ns"],
            }
        )

    return results


def _fmt_us(st: dict[str, float]) -> str:
    med_us = st["median_ns"] / 1000.0
    iqr_us = st["iqr_ns"] / 1000.0
    min_us = st["min_ns"] / 1000.0
    max_us = st["max_ns"] / 1000.0
    return f"`{med_us:.3f} us` (IQR `{iqr_us:.3f}`, `[{min_us:.3f} - {max_us:.3f}]`)"


def format_benchmark_markdown(results: list[dict[str, Any]], rounds: int = 21) -> str:
    lines = [
        f"### `MEASURED` Benchmarks (Python {sys.version.split()[0]}, {rounds} Alternating Interleaved Rounds)",
        "",
        "| Workload | Before Median (IQR, `[min - max]`) | After Median (IQR, `[min - max]`) | Speedup |",
        "| :--- | :---: | :---: | :---: |",
    ]
    for row in results:
        lines.append(
            f"| {row['label']} | {_fmt_us(row['before'])} | {_fmt_us(row['after'])} | **{row['speedup']:.2f}x** |"
        )
    return "\n".join(lines)


if __name__ == "__main__":
    if "--bench" in sys.argv or "--benchmark" in sys.argv:
        bench_rows = run_interleaved_benchmarks(rounds=21, iterations=3000)
        print(format_benchmark_markdown(bench_rows, rounds=21))
    else:
        unittest.main(verbosity=2)
