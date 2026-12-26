#!/usr/bin/env python3
"""Isolated unit tests, differential parity checks, and 21-round interleaved
MEASURED benchmarks for vendor/cam.py cmd_snapdiff(a=None, b=None):
  - Direct-pair fast path (dirs = ()) skipping snapshots/ enumeration when both
    a and b are truthy.
  - Single-pass os.scandir(base) O(N) top-2 lexicographical directory tracking
    using entry.is_dir() (following valid directory symlinks and ignoring broken
    symlinks / symlink loops / non-directory entries identically to os.path.isdir).

Safety invariant: all pyusb / libusb modules are hard-blocked in sys.modules
BEFORE importing any repository module so real USB hardware can never be touched.
"""
import hashlib
import sys
import types


USB_BLOCKED_MODULES = (
    "usb",
    "usb.core",
    "usb.util",
    "usb.backend",
    "usb.backend.libusb1",
    "usb.backend.libusb0",
    "usb.backend.openusb",
    "libusb_package",
)


def _install_usb_hard_block():
    """Hard-block all pyusb and libusb modules in sys.modules before project imports."""

    def _blocked(*_args, **_kwargs):
        raise RuntimeError("REAL USB BLOCKED")

    def _make_stub(name):
        existing = sys.modules.get(name)
        if existing is not None and getattr(existing, "__file__", None) is None:
            return existing
        mod = types.ModuleType(name)
        mod.__file__ = None
        sys.modules[name] = mod
        return mod

    usb_mod = _make_stub("usb")
    usb_core = _make_stub("usb.core")
    usb_util = _make_stub("usb.util")
    usb_backend = _make_stub("usb.backend")
    usb_libusb1 = _make_stub("usb.backend.libusb1")
    usb_libusb0 = _make_stub("usb.backend.libusb0")
    usb_openusb = _make_stub("usb.backend.openusb")
    libusb_pkg = _make_stub("libusb_package")

    if not hasattr(usb_core, "USBError"):
        class BlockedUSBError(OSError):
            def __init__(self, strerror="USBError", error_code=None, errno=None):
                super().__init__(errno, strerror)
                self.errno = errno
                self.backend_error_code = error_code

        usb_core.USBError = BlockedUSBError
    if not hasattr(usb_core, "NoBackendError"):
        class BlockedNoBackendError(OSError):
            pass

        usb_core.NoBackendError = BlockedNoBackendError

    usb_core.find = _blocked

    for _noop in ("dispose_resources", "claim_interface", "release_interface"):
        if not hasattr(usb_util, _noop):
            setattr(usb_util, _noop, lambda *_a, **_kw: None)
    for _const, _val in (
        ("ENDPOINT_IN", 0x80),
        ("ENDPOINT_OUT", 0x00),
        ("ENDPOINT_TYPE_BULK", 0x02),
        ("CTRL_OUT", 0x00),
        ("CTRL_IN", 0x80),
        ("CTRL_TYPE_STANDARD", 0x00),
        ("CTRL_TYPE_CLASS", 0x20),
        ("CTRL_TYPE_VENDOR", 0x40),
        ("CTRL_RECIPIENT_DEVICE", 0x00),
        ("CTRL_RECIPIENT_INTERFACE", 0x01),
        ("CTRL_RECIPIENT_ENDPOINT", 0x02),
        ("CTRL_RECIPIENT_OTHER", 0x03),
    ):
        setattr(usb_util, _const, _val)
    usb_util.endpoint_direction = lambda addr: addr & 0x80
    usb_util.endpoint_type = lambda bm: bm & 0x03
    usb_util.find_descriptor = _blocked

    usb_libusb1.get_backend = _blocked
    usb_libusb0.get_backend = _blocked
    usb_openusb.get_backend = _blocked
    libusb_pkg.find_library = _blocked
    libusb_pkg.get_libusb1_backend = _blocked

    usb_backend.libusb1 = usb_libusb1
    usb_backend.libusb0 = usb_libusb0
    usb_backend.openusb = usb_openusb
    usb_mod.core = usb_core
    usb_mod.util = usb_util
    usb_mod.backend = usb_backend

    try:
        import Cryptodome.Hash.SHA256  # noqa: F401
    except Exception:
        try:
            import Crypto.Hash.SHA256  # noqa: F401
        except Exception:
            cd_mod = _make_stub("Cryptodome")
            cd_hash = _make_stub("Cryptodome.Hash")
            cd_sha = _make_stub("Cryptodome.Hash.SHA256")
            cd_sha.new = lambda data=b"": hashlib.sha256(data)
            cd_hash.SHA256 = cd_sha
            cd_mod.Hash = cd_hash


_install_usb_hard_block()

import ast  # noqa: E402
import contextlib  # noqa: E402
import difflib  # noqa: E402
import errno  # noqa: E402
import io  # noqa: E402
import os  # noqa: E402
import random  # noqa: E402
import statistics  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
import warnings  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = REPO_ROOT / "vendor"
os.environ.setdefault("PMCA_ROOT", str(VENDOR_DIR))
for _p in (str(REPO_ROOT), str(VENDOR_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cam  # noqa: E402
import jiritsu_lib  # noqa: E402


SNAP_FILE_NAMES = (
    "version.txt",
    "uname.txt",
    "mounts.txt",
    "partitions.txt",
    "meminfo.txt",
    "ps.txt",
    "ls_tmp_jiritsu.txt",
    "ls_log.txt",
    "ls_setting.txt",
    "ls_system.txt",
    "ls_usr_bin.txt",
    "modules.txt",
)


def _baseline_resolve_pair(base, a=None, b=None):
    """Exact stock b3fcd71 vendor/cam.py L1487-1494 directory resolution."""
    if not os.path.isdir(base):
        print(":  cam.py snapshot")
        raise SystemExit(1)
    dirs = sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)))
    if not a:
        if len(dirs) < 2:
            print(": ")
            raise SystemExit(1)
        a, b = dirs[-2], dirs[-1]
    b = b or dirs[-1]
    return a, b


def _optimized_resolve_pair(base, a=None, b=None):
    """Exact optimized vendor/cam.py directory resolution block."""
    if not os.path.isdir(base):
        print(":  cam.py snapshot")
        raise SystemExit(1)
    if a and b:
        dirs = ()
    else:
        top1 = top2 = None
        with os.scandir(base) as it:
            for entry in it:
                name = entry.name
                if top2 is not None and name <= top2:
                    continue
                try:
                    if not entry.is_dir():
                        continue
                except OSError:
                    continue
                if top1 is None or name >= top1:
                    top2 = top1
                    top1 = name
                else:
                    top2 = name
        dirs = [] if top1 is None else ([top1] if top2 is None else [top2, top1])
    if not a:
        if len(dirs) < 2:
            print(": ")
            raise SystemExit(1)
        a, b = dirs[-2], dirs[-1]
    b = b or dirs[-1]
    return a, b


def _baseline_cmd_snapdiff(evidence_dir, a=None, b=None):
    """Exact stock b3fcd71 vendor/cam.py cmd_snapdiff(a=None, b=None)."""
    base = os.path.join(evidence_dir, "snapshots")
    if not os.path.isdir(base):
        print(":  cam.py snapshot")
        raise SystemExit(1)
    dirs = sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)))
    if not a:
        if len(dirs) < 2:
            print(": ")
            raise SystemExit(1)
        a, b = dirs[-2], dirs[-1]
    b = b or dirs[-1]
    pa, pb = os.path.join(base, a), os.path.join(base, b)
    names = sorted(set(os.listdir(pa)) | set(os.listdir(pb)))
    changed = 0
    for n in names:
        fa, fb = os.path.join(pa, n), os.path.join(pb, n)
        if os.path.exists(fa):
            with open(fa, encoding="utf-8", errors="replace") as f:
                ta = f.read().splitlines()
        else:
            ta = []
        if os.path.exists(fb):
            with open(fb, encoding="utf-8", errors="replace") as f:
                tb = f.read().splitlines()
        else:
            tb = []
        if ta == tb:
            continue
        changed += 1
        print(f"\n=== {n} ===")
        diff = list(
            difflib.unified_diff(ta, tb, fromfile=a, tofile=b, lineterm="", n=2)
        )
        for line in diff[:80]:
            print(line)
        if len(diff) > 80:
            print(f"  {len(diff)-80} ")
    print(f"\n{changed}/{len(names)}   ({a} -> {b})")


def _capture_call(fn, *args, **kwargs):
    """Capture stdout and any raised BaseException for exact parity assertions."""
    buf = io.StringIO()
    err = None
    with contextlib.redirect_stdout(buf):
        try:
            fn(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001
            err = (type(exc), exc.args)
    return buf.getvalue(), err


def _populate_snapshot_dir(snap_dir, variant=0, files=None):
    """Populate a snapshot directory with realistic SNAP_CMDS outputs."""
    os.makedirs(snap_dir, exist_ok=True)
    if files is not None:
        for fname, content in files.items():
            target = os.path.join(snap_dir, fname)
            if isinstance(content, bytes):
                with open(target, "wb") as f:
                    f.write(content)
            else:
                with open(target, "w", encoding="utf-8") as f:
                    f.write(content)
        return
    for idx, fname in enumerate(SNAP_FILE_NAMES):
        val = variant if idx in (4, 5) else 0
        body = (
            f"# probe {fname} (exit=0)\n"
            f"header_line_0={idx}\n"
            f"metric_value={val}\n"
            f"steady_footer=ok\n"
        )
        with open(os.path.join(snap_dir, fname), "w", encoding="utf-8") as f:
            f.write(body)


def _stats_summary(samples_ms):
    """Compute median, IQR (Q3 - Q1), min, and max in milliseconds."""
    ordered = sorted(samples_ms)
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


def _interleaved_benchmark(baseline_fn, candidate_fn, rounds=21, warmup=2):
    """Run alternating A/B vs B/A interleaved wall-clock benchmark rounds."""
    for _ in range(warmup):
        out_base = baseline_fn()
        out_cand = candidate_fn()
        if out_base != out_cand:
            raise AssertionError("Benchmark parity mismatch during warmup")

    base_ms = []
    cand_ms = []
    for r in range(rounds):
        if r % 2 == 0:
            t0 = time.perf_counter()
            b_res = baseline_fn()
            t1 = time.perf_counter()
            c_res = candidate_fn()
            t2 = time.perf_counter()
            base_ms.append((t1 - t0) * 1000.0)
            cand_ms.append((t2 - t1) * 1000.0)
        else:
            t0 = time.perf_counter()
            c_res = candidate_fn()
            t1 = time.perf_counter()
            b_res = baseline_fn()
            t2 = time.perf_counter()
            cand_ms.append((t1 - t0) * 1000.0)
            base_ms.append((t2 - t1) * 1000.0)
        if b_res != c_res:
            raise AssertionError(f"Benchmark parity mismatch at round {r}")

    b_stat = _stats_summary(base_ms)
    c_stat = _stats_summary(cand_ms)
    speedup = (
        b_stat["median_ms"] / c_stat["median_ms"]
        if c_stat["median_ms"] > 0
        else float("inf")
    )
    return {
        "rounds": rounds,
        "baseline": b_stat,
        "candidate": c_stat,
        "speedup": speedup,
    }


def run_measured_benchmarks(rounds=21):
    """Execute all 5 MEASURED interleaved benchmarks across realistic archives."""
    results = {}

    with tempfile.TemporaryDirectory() as td:
        # Archive 1: 1,500 snapshots (populated endpoints + representative pair)
        ev_1500 = os.path.join(td, "ev_1500")
        snaps_1500 = os.path.join(ev_1500, "snapshots")
        os.makedirs(snaps_1500)
        names_1500 = [f"202604{(i // 100) + 1:02d}_{i:06d}" for i in range(1500)]
        for sname in names_1500:
            os.mkdir(os.path.join(snaps_1500, sname))
        mid_a, mid_b = names_1500[400], names_1500[1100]
        last_a, last_b = names_1500[-2], names_1500[-1]
        _populate_snapshot_dir(os.path.join(snaps_1500, mid_a), variant=1)
        _populate_snapshot_dir(os.path.join(snaps_1500, mid_b), variant=2)
        _populate_snapshot_dir(os.path.join(snaps_1500, last_a), variant=10)
        _populate_snapshot_dir(os.path.join(snaps_1500, last_b), variant=11)

        # 1. Direct-pair directory resolution (a, b) on 1,500 snapshots
        results["dir_resolve_direct_pair_1500"] = _interleaved_benchmark(
            lambda: _baseline_resolve_pair(snaps_1500, mid_a, mid_b),
            lambda: _optimized_resolve_pair(snaps_1500, mid_a, mid_b),
            rounds=rounds,
        )

        # 2. End-to-end cmd_snapdiff(a, b) on 1,500 and 2,000 archived snapshots
        def _bench_e2e_pair(ev, arg_a=None, arg_b=None):
            def _run_base():
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    _baseline_cmd_snapdiff(ev, arg_a, arg_b)
                return buf.getvalue()

            def _run_cand():
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), warnings.catch_warnings():
                    warnings.simplefilter("ignore", ResourceWarning)
                    cam.cmd_snapdiff(arg_a, arg_b)
                return buf.getvalue()

            with mock.patch.object(cam, "EVIDENCE_DIR", ev):
                return _interleaved_benchmark(_run_base, _run_cand, rounds=rounds)

        results["e2e_direct_pair_1500"] = _bench_e2e_pair(ev_1500, mid_a, mid_b)

        # 2b. End-to-end cmd_snapdiff(a, b) on 2,000 archived snapshots (focused 4-file probe capture)
        ev_2000 = os.path.join(td, "ev_2000")
        snaps_2000 = os.path.join(ev_2000, "snapshots")
        os.makedirs(snaps_2000)
        names_2000 = [f"202604{(i // 100) + 1:02d}_{i:06d}" for i in range(2000)]
        for sname in names_2000:
            os.mkdir(os.path.join(snaps_2000, sname))
        p2k_a, p2k_b = names_2000[300], names_2000[1800]
        probe_files_a = {
            "version.txt": "# cat /version.txt (exit=0)\n2.03\n",
            "mounts.txt": "# cat /proc/mounts (exit=0)\n/dev/root / ext2 ro 0 0\n",
            "ls_tmp_jiritsu.txt": "# ls -l /tmp/jiritsu (exit=0)\ntotal 12\n",
            "modules.txt": "# lsmod (exit=0)\ncine_lut 16384 0\n",
        }
        probe_files_b = dict(probe_files_a)
        probe_files_b["modules.txt"] = "# lsmod (exit=0)\ncine_lut 16384 1\n"
        _populate_snapshot_dir(os.path.join(snaps_2000, p2k_a), files=probe_files_a)
        _populate_snapshot_dir(os.path.join(snaps_2000, p2k_b), files=probe_files_b)
        results["e2e_direct_pair_2000_probe"] = _bench_e2e_pair(ev_2000, p2k_a, p2k_b)

        # 3a. Latest-2 directory resolution scan (None, None) on 1,500 snapshots
        results["dir_resolve_latest2_1500"] = _interleaved_benchmark(
            lambda: _baseline_resolve_pair(snaps_1500, None, None),
            lambda: _optimized_resolve_pair(snaps_1500, None, None),
            rounds=rounds,
        )

        # 3b. End-to-end cmd_snapdiff() latest-2 on 1,500 snapshots
        results["e2e_latest2_1500"] = _bench_e2e_pair(ev_1500, None, None)

        # 4. Bad-condition stress: 2,000 snapshot dirs + 400 regular files +
        #    300 broken symlinks (both below and above valid timestamps) + 25 valid dir symlinks
        ev_stress = os.path.join(td, "ev_stress")
        snaps_stress = os.path.join(ev_stress, "snapshots")
        ext_targets = os.path.join(td, "ext_targets")
        os.makedirs(snaps_stress)
        os.makedirs(ext_targets)
        stress_names = [f"202605{(i // 100) + 1:02d}_{i:06d}" for i in range(2000)]
        for sname in stress_names:
            os.mkdir(os.path.join(snaps_stress, sname))
        for i in range(400):
            prefix = "0000_note" if i % 2 == 0 else "zzzz_manifest"
            with open(os.path.join(snaps_stress, f"{prefix}_{i:04d}.log"), "w", encoding="utf-8") as f:
                f.write("note\n")
        for i in range(300):
            prefix = "1999_broken" if i < 250 else "9999_broken"
            os.symlink(
                os.path.join(td, f"missing_target_{i}"),
                os.path.join(snaps_stress, f"{prefix}_{i:04d}"),
            )
        for i in range(25):
            tdir = os.path.join(ext_targets, f"linked_snap_{i:03d}")
            os.mkdir(tdir)
            os.symlink(tdir, os.path.join(snaps_stress, f"20260101_{i:06d}"))

        stress_mid_a, stress_mid_b = stress_names[250], stress_names[1750]
        _populate_snapshot_dir(os.path.join(snaps_stress, stress_mid_a), variant=3)
        _populate_snapshot_dir(os.path.join(snaps_stress, stress_mid_b), variant=4)
        _populate_snapshot_dir(os.path.join(snaps_stress, stress_names[-2]), variant=20)
        _populate_snapshot_dir(os.path.join(snaps_stress, stress_names[-1]), variant=21)

        results["stress_e2e_direct_pair_2725"] = _bench_e2e_pair(
            ev_stress, stress_mid_a, stress_mid_b
        )
        results["stress_e2e_latest2_2725"] = _bench_e2e_pair(ev_stress, None, None)

        # 5. Honest ~1.0x case: N=2 snapshot dirs with 12 large (~64 KiB) changed files
        ev_honest = os.path.join(td, "ev_honest")
        snaps_honest = os.path.join(ev_honest, "snapshots")
        os.makedirs(snaps_honest)
        files_a = {}
        files_b = {}
        base_lines = [f"0x{ln:04x}: register_dump_line_{ln:04d} = 0xdeadbeef" for ln in range(1450)]
        for fidx, fname in enumerate(SNAP_FILE_NAMES):
            la = list(base_lines)
            lb = list(base_lines)
            lb[100 + fidx * 10] = f"0x{100 + fidx * 10:04x}: register_dump_CHANGED_{fidx} = 0xcafebabe"
            lb[900 + fidx * 5] = f"0x{900 + fidx * 5:04x}: register_dump_CHANGED2_{fidx} = 0x12345678"
            files_a[fname] = "\n".join(la) + "\n"
            files_b[fname] = "\n".join(lb) + "\n"
        _populate_snapshot_dir(os.path.join(snaps_honest, "20260601_100000"), files=files_a)
        _populate_snapshot_dir(os.path.join(snaps_honest, "20260601_100500"), files=files_b)

        results["honest_1x_n2_large_changed"] = _bench_e2e_pair(ev_honest, None, None)

    return results


class TestCamSnapdiffScandirTop2(unittest.TestCase):
    """Parity, safety, symlink/error edge cases, and interleaved benchmark checks."""

    def setUp(self):
        self._warn_ctx = warnings.catch_warnings()
        self._warn_ctx.__enter__()
        warnings.simplefilter("ignore", ResourceWarning)

    def tearDown(self):
        self._warn_ctx.__exit__(None, None, None)

    def _assert_snapdiff_parity(self, evidence_dir, a=None, b=None):
        base_out, base_err = _capture_call(_baseline_cmd_snapdiff, evidence_dir, a, b)
        with mock.patch.object(cam, "EVIDENCE_DIR", evidence_dir):
            cand_out, cand_err = _capture_call(cam.cmd_snapdiff, a, b)
        self.assertEqual(base_err, cand_err, f"Exception mismatch for a={a!r}, b={b!r}")
        self.assertEqual(base_out, cand_out, f"Stdout mismatch for a={a!r}, b={b!r}")
        return cand_out, cand_err

    def test_real_usb_hard_blocked(self):
        for mod_name in USB_BLOCKED_MODULES:
            self.assertIn(mod_name, sys.modules)
            self.assertIsNone(getattr(sys.modules[mod_name], "__file__", None))
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.core"].find()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.util"].find_descriptor()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.backend.libusb1"].get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.backend.libusb0"].get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.backend.openusb"].get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["libusb_package"].find_library()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            jiritsu_lib.find(0x0336)

    def test_missing_or_file_snapshots_base_dir(self):
        with tempfile.TemporaryDirectory() as td:
            # Missing snapshots/ directory
            for args in ((None, None), ("20260401_000000", None), ("20260401_000000", "20260402_000000")):
                out, err = self._assert_snapdiff_parity(td, *args)
                self.assertEqual(err, (SystemExit, (1,)))
                self.assertIn("cam.py snapshot", out)

            # snapshots path exists as a regular file instead of a directory
            with open(os.path.join(td, "snapshots"), "w", encoding="utf-8") as f:
                f.write("not a dir\n")
            for args in ((None, None), ("20260401_000000", None), ("20260401_000000", "20260402_000000")):
                out, err = self._assert_snapdiff_parity(td, *args)
                self.assertEqual(err, (SystemExit, (1,)))

    def test_zero_and_one_snapshot_directories_and_index_error_edge_case(self):
        with tempfile.TemporaryDirectory() as td:
            snaps = os.path.join(td, "snapshots")
            os.makedirs(snaps)

            # 0 directories (empty snapshots/)
            out, err = self._assert_snapdiff_parity(td, None, None)
            self.assertEqual(err, (SystemExit, (1,)))
            self.assertEqual(out, ": \n")

            # Edge case: a is given, b is falsy, dirs is empty -> IndexError identically to base
            _, err_a_none = self._assert_snapdiff_parity(td, "20260401_000000", None)
            self.assertIsNotNone(err_a_none)
            self.assertIs(err_a_none[0], IndexError)

            _, err_a_empty = self._assert_snapdiff_parity(td, "20260401_000000", "")
            self.assertIsNotNone(err_a_empty)
            self.assertIs(err_a_empty[0], IndexError)

            # a is falsy, b is given, dirs is empty -> die('')
            out_none_b, err_none_b = self._assert_snapdiff_parity(td, None, "20260401_000000")
            self.assertEqual(err_none_b, (SystemExit, (1,)))
            self.assertEqual(out_none_b, ": \n")

            # Add non-directory files and broken symlinks (still 0 valid directories!)
            with open(os.path.join(snaps, "99999999_999999.txt"), "w", encoding="utf-8") as f:
                f.write("stray\n")
            os.symlink(os.path.join(td, "missing_dir"), os.path.join(snaps, "99999999_broken"))
            out0, err0 = self._assert_snapdiff_parity(td, None, None)
            self.assertEqual(err0, (SystemExit, (1,)))
            _, err0_idx = self._assert_snapdiff_parity(td, "20260401_000000", None)
            self.assertIs(err0_idx[0], IndexError)

            # 1 valid snapshot directory
            only_dir = "20260401_120000"
            _populate_snapshot_dir(os.path.join(snaps, only_dir), variant=1)
            out1, err1 = self._assert_snapdiff_parity(td, None, None)
            self.assertEqual(err1, (SystemExit, (1,)))
            self.assertEqual(out1, ": \n")

            # With 1 valid snapshot directory, (a, None) resolves b = dirs[-1] = only_dir
            out_self, err_self = self._assert_snapdiff_parity(td, only_dir, None)
            self.assertIsNone(err_self)
            self.assertIn(f"0/{len(SNAP_FILE_NAMES)}   ({only_dir} -> {only_dir})", out_self)

    def test_two_snapshots_diff_formatting_truncation_and_cli_main(self):
        with tempfile.TemporaryDirectory() as td:
            snaps = os.path.join(td, "snapshots")
            s1, s2 = "20260410_080000", "20260410_083000"
            long_a = "\n".join(f"line_{i:03d}=before_{i}" for i in range(120)) + "\n"
            long_b = "\n".join(f"line_{i:03d}=after_{i}" for i in range(120)) + "\n"
            _populate_snapshot_dir(
                os.path.join(snaps, s1),
                files={
                    "same.txt": "alpha\nbeta\n",
                    "only_a.txt": "removed_line\n",
                    "trunc.txt": long_a,
                    "bad_utf8.txt": b"prefix\xff\xfesuffix_a\n",
                },
            )
            _populate_snapshot_dir(
                os.path.join(snaps, s2),
                files={
                    "same.txt": "alpha\nbeta\n",
                    "only_b.txt": "added_line\n",
                    "trunc.txt": long_b,
                    "bad_utf8.txt": b"prefix\xff\xfesuffix_b\n",
                },
            )

            for call_args in ((None, None), (s1, None), (s1, s2), (s2, s1), (None, s1)):
                out, err = self._assert_snapdiff_parity(td, *call_args)
                self.assertIsNone(err)
                if call_args in ((None, None), (s1, None), (s1, s2)):
                    self.assertIn(f"4/5   ({s1} -> {s2})", out)

            # Verify CLI main() dispatch parity across 0, 1, and 2 positional args
            for argv in (
                ["cam.py", "snapdiff"],
                ["cam.py", "snapdiff", s1],
                ["cam.py", "snapdiff", s1, s2],
            ):
                base_out, base_err = _capture_call(
                    _baseline_cmd_snapdiff,
                    td,
                    argv[2] if len(argv) > 2 else None,
                    argv[3] if len(argv) > 3 else None,
                )
                with mock.patch.object(cam, "EVIDENCE_DIR", td), mock.patch.object(sys, "argv", argv):
                    cli_buf = io.StringIO()
                    with contextlib.redirect_stdout(cli_buf):
                        rc = cam.main()
                self.assertIsNone(base_err)
                self.assertEqual(rc, 0)
                self.assertEqual(base_out, cli_buf.getvalue())

    def test_symlinks_broken_symlinks_loops_and_nondir_files(self):
        with tempfile.TemporaryDirectory() as td:
            snaps = os.path.join(td, "snapshots")
            external = os.path.join(td, "external")
            os.makedirs(snaps)
            os.makedirs(external)

            # Regular directories
            _populate_snapshot_dir(os.path.join(snaps, "20260401_100000"), variant=1)
            _populate_snapshot_dir(os.path.join(snaps, "20260402_100000"), variant=2)

            # Valid symlink to an external directory that sorts as top1
            ext_top = os.path.join(external, "real_top_snapshot")
            _populate_snapshot_dir(ext_top, variant=3)
            os.symlink(ext_top, os.path.join(snaps, "20260405_100000"))

            # Chained valid directory symlink sorting as top2
            ext_second = os.path.join(external, "real_second_snapshot")
            _populate_snapshot_dir(ext_second, variant=4)
            hop_link = os.path.join(external, "hop_link")
            os.symlink(ext_second, hop_link)
            os.symlink(hop_link, os.path.join(snaps, "20260404_100000"))

            # Non-directory regular files sorting above, between, and below valid dirs
            for fname in ("00000000_header.txt", "20260404_500000", "99999999_999999"):
                with open(os.path.join(snaps, fname), "w", encoding="utf-8") as f:
                    f.write("not a snapshot directory\n")

            # Valid symlink pointing to a REGULAR FILE (must return False like os.path.isdir)
            ext_file = os.path.join(external, "target_file.txt")
            with open(ext_file, "w", encoding="utf-8") as f:
                f.write("regular file target\n")
            os.symlink(ext_file, os.path.join(snaps, "99999998_file_symlink"))

            # Broken symlinks sorting above top1, between top2 and top1, and below top2
            for bname in ("00000001_broken", "20260404_999999_broken", "99999999_broken_top"):
                os.symlink(os.path.join(td, "does_not_exist", bname), os.path.join(snaps, bname))

            # Mutual symlink loop (raises OSError(ELOOP) inside DirEntry.is_dir()) sorting above top1
            loop_a = os.path.join(snaps, "99999997_loop_a")
            loop_b = os.path.join(snaps, "99999997_loop_b")
            os.symlink(loop_b, loop_a)
            os.symlink(loop_a, loop_b)

            out_latest, err_latest = self._assert_snapdiff_parity(td, None, None)
            self.assertIsNone(err_latest)
            self.assertIn("(20260404_100000 -> 20260405_100000)", out_latest)

            out_from_first, err_from_first = self._assert_snapdiff_parity(td, "20260401_100000", None)
            self.assertIsNone(err_from_first)
            self.assertIn("(20260401_100000 -> 20260405_100000)", out_from_first)

    def test_dir_entry_is_dir_oserror_handled_like_os_path_isdir(self):
        with tempfile.TemporaryDirectory() as td:
            snaps = os.path.join(td, "snapshots")
            _populate_snapshot_dir(os.path.join(snaps, "20260401_000000"), variant=1)
            _populate_snapshot_dir(os.path.join(snaps, "20260402_000000"), variant=2)

            class FakeBadEntry:
                name = "99999999_perm_err"

                def is_dir(self, follow_symlinks=True):
                    _ = follow_symlinks
                    raise PermissionError(errno.EACCES, "Permission denied")

            real_scandir = os.scandir

            @contextlib.contextmanager
            def _wrapped_scandir(path):
                with real_scandir(path) as it:
                    if os.path.normpath(path) == os.path.normpath(snaps):
                        entries = [FakeBadEntry()] + list(it)
                        yield iter(entries)
                    else:
                        yield it

            with mock.patch.object(cam, "EVIDENCE_DIR", td), mock.patch("os.scandir", side_effect=_wrapped_scandir):
                out, err = _capture_call(cam.cmd_snapdiff, None, None)
            self.assertIsNone(err)
            self.assertIn("(20260401_000000 -> 20260402_000000)", out)

    def test_1500_snapshots_parity_and_base_enumeration_skip(self):
        with tempfile.TemporaryDirectory() as td:
            snaps = os.path.join(td, "snapshots")
            os.makedirs(snaps)
            # Create in shuffled order so directory creation order != lexicographical order
            rng = random.Random(20261226)
            names = [f"202604{(i // 100) + 1:02d}_{i:06d}" for i in range(1500)]
            shuffled = list(names)
            rng.shuffle(shuffled)
            for sname in shuffled:
                os.mkdir(os.path.join(snaps, sname))

            pick_a, pick_b = names[123], names[987]
            _populate_snapshot_dir(os.path.join(snaps, pick_a), variant=5)
            _populate_snapshot_dir(os.path.join(snaps, pick_b), variant=6)
            _populate_snapshot_dir(os.path.join(snaps, names[-2]), variant=7)
            _populate_snapshot_dir(os.path.join(snaps, names[-1]), variant=8)

            # Parity across (a, b), (a, None), and (None, None)
            self._assert_snapdiff_parity(td, pick_a, pick_b)
            self._assert_snapdiff_parity(td, pick_a, None)
            self._assert_snapdiff_parity(td, None, None)

            # Verify (a, b) NEVER enumerates snapshots/ base directory via scandir or listdir
            norm_base = os.path.normpath(snaps)
            real_scandir = os.scandir
            real_listdir = os.listdir
            base_scandir_calls = []
            base_listdir_calls = []

            def _spy_scandir(path):
                if os.path.normpath(path) == norm_base:
                    base_scandir_calls.append(path)
                return real_scandir(path)

            def _spy_listdir(path):
                if os.path.normpath(path) == norm_base:
                    base_listdir_calls.append(path)
                return real_listdir(path)

            with mock.patch.object(cam, "EVIDENCE_DIR", td), mock.patch(
                "os.scandir", side_effect=_spy_scandir
            ), mock.patch("os.listdir", side_effect=_spy_listdir):
                _capture_call(cam.cmd_snapdiff, pick_a, pick_b)
                self.assertEqual(len(base_scandir_calls), 0)
                self.assertEqual(len(base_listdir_calls), 0)

                _capture_call(cam.cmd_snapdiff, pick_a, None)
                self.assertEqual(len(base_scandir_calls), 1)
                self.assertEqual(len(base_listdir_calls), 0)

                _capture_call(cam.cmd_snapdiff, None, None)
                self.assertEqual(len(base_scandir_calls), 2)
                self.assertEqual(len(base_listdir_calls), 0)

    def test_differential_fuzz_archives(self):
        rng = random.Random(100812)
        for trial in range(30):
            with tempfile.TemporaryDirectory() as td:
                snaps = os.path.join(td, "snapshots")
                ext = os.path.join(td, "ext")
                os.makedirs(snaps)
                os.makedirs(ext)

                n_dirs = rng.choice([0, 1, 2, 3, 7, 20])
                valid_names = []
                for i in range(n_dirs):
                    dname = f"snap_{rng.randint(0, 9999):04d}_{i:02d}"
                    valid_names.append(dname)
                    files = {
                        "a.txt": f"trial={trial}\nv={rng.randint(0, 3)}\n",
                        "b.txt": f"const=1\nv={rng.randint(0, 2)}\n",
                    }
                    if rng.random() < 0.35:
                        real_d = os.path.join(ext, f"ext_{i}")
                        _populate_snapshot_dir(real_d, files=files)
                        os.symlink(real_d, os.path.join(snaps, dname))
                    else:
                        _populate_snapshot_dir(os.path.join(snaps, dname), files=files)

                # Sprinkle non-dir files and broken symlinks across the full key space
                for j in range(rng.randint(0, 8)):
                    fname = f"snap_{rng.randint(0, 9999):04d}_file_{j}"
                    with open(os.path.join(snaps, fname), "w", encoding="utf-8") as f:
                        f.write("regular\n")
                for j in range(rng.randint(0, 8)):
                    bname = f"snap_{rng.randint(0, 9999):04d}_broken_{j}"
                    os.symlink(os.path.join(td, "missing", bname), os.path.join(snaps, bname))

                self._assert_snapdiff_parity(td, None, None)
                if valid_names:
                    pick = rng.choice(valid_names)
                    self._assert_snapdiff_parity(td, pick, None)
                    self._assert_snapdiff_parity(td, pick, rng.choice(valid_names))
                    self._assert_snapdiff_parity(td, None, pick)
                else:
                    self._assert_snapdiff_parity(td, "nonexistent", None)

    def test_ast_and_interleaved_21_round_benchmarks(self):
        cam_src = (VENDOR_DIR / "cam.py").read_text(encoding="utf-8")
        tree = ast.parse(cam_src, filename="vendor/cam.py")
        snapdiff_nodes = [
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "cmd_snapdiff"
        ]
        self.assertEqual(len(snapdiff_nodes), 1)
        fn_src = ast.get_source_segment(cam_src, snapdiff_nodes[0]) or ""
        self.assertIn("os.scandir(base)", fn_src)
        self.assertIn("b = b or dirs[-1]", fn_src)

        bench = run_measured_benchmarks(rounds=21)
        self.assertEqual(bench["dir_resolve_direct_pair_1500"]["rounds"], 21)
        self.assertGreater(bench["dir_resolve_direct_pair_1500"]["speedup"], 50.0)
        self.assertGreater(bench["e2e_direct_pair_1500"]["speedup"], 3.0)
        self.assertGreater(bench["dir_resolve_latest2_1500"]["speedup"], 1.5)
        self.assertGreater(bench["stress_e2e_latest2_2725"]["speedup"], 1.5)
        self.assertGreater(bench["honest_1x_n2_large_changed"]["speedup"], 0.7)
        self.assertLess(bench["honest_1x_n2_large_changed"]["speedup"], 1.4)


def _format_bench_table(results):
    labels = [
        (
            "dir_resolve_direct_pair_1500",
            "Dir resolution `cmd_snapdiff(a, b)` on `1,500` archived snapshots",
        ),
        (
            "e2e_direct_pair_1500",
            "End-to-end `cmd_snapdiff(a, b)` on `1,500` archived snapshots (`12` `SNAP_CMDS` files)",
        ),
        (
            "e2e_direct_pair_2000_probe",
            "End-to-end `cmd_snapdiff(a, b)` on `2,000` archived snapshots (`4`-file probe capture)",
        ),
        (
            "dir_resolve_latest2_1500",
            "Latest-2 dir resolution `(None, None)` on `1,500` archived snapshots",
        ),
        (
            "e2e_latest2_1500",
            "End-to-end `cmd_snapdiff()` latest-2 on `1,500` archived snapshots (`12` `SNAP_CMDS` files)",
        ),
        (
            "stress_e2e_direct_pair_2725",
            "**Bad-condition stress**: end-to-end `cmd_snapdiff(a, b)` (`2,000` dirs + `400` files + `300` broken symlinks + `25` valid dir symlinks)",
        ),
        (
            "stress_e2e_latest2_2725",
            "**Bad-condition stress**: end-to-end `cmd_snapdiff()` latest-2 (`2,000` dirs + `400` files + `300` broken symlinks + `25` valid dir symlinks)",
        ),
        (
            "honest_1x_n2_large_changed",
            "**Honest `~1.0x`**: end-to-end `cmd_snapdiff()` on `N=2` snapshots with `12` large (`~64 KiB`) changed files",
        ),
    ]
    lines = [
        "| Workload (`21` Interleaved A/B Rounds) | Mode | Baseline (`b3fcd71`) Median (IQR, Min–Max) | After This PR Median (IQR, Min–Max) | Speedup |",
        "| --- | --- | --- | --- | --- |",
    ]
    for key, desc in labels:
        row = results[key]
        b = row["baseline"]
        c = row["candidate"]
        b_str = f"`{b['median_ms']:.4f} ms` (IQR `{b['iqr_ms']:.4f}`, `{b['min_ms']:.4f}–{b['max_ms']:.4f}`)"
        c_str = f"`{c['median_ms']:.4f} ms` (IQR `{c['iqr_ms']:.4f}`, `{c['min_ms']:.4f}–{c['max_ms']:.4f}`)"
        lines.append(f"| {desc} | `MEASURED` | {b_str} | {c_str} | **`{row['speedup']:.2f}x`** |")
    return "\n".join(lines)


if __name__ == "__main__":
    if "--bench" in sys.argv:
        sys.argv = [arg for arg in sys.argv if arg != "--bench"]
        print(_format_bench_table(run_measured_benchmarks(rounds=21)))
    else:
        unittest.main()
