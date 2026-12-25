#!/usr/bin/env python3
"""Unit tests and differential fuzz suite for standalone jiritsu_lib discovery,
cmd_rm, cmd_doctor, adaptive cmd_wait/cmd_reset, tmpfs cmd_run, and fast
byte-prechecked / prefix-suffix-trimmed cmd_snapdiff.

Real USB / camera hardware access is unconditionally blocked in sys.modules
before importing any project modules.
"""
import sys
import types


def _install_usb_block():
    class BlockedUSBError(OSError):
        pass

    def _blocked(*_args, **_kwargs):
        raise RuntimeError('REAL USB BLOCKED')

    def _get_or_make_stub(name):
        existing = sys.modules.get(name)
        if existing is not None and getattr(existing, '__file__', None) is None:
            return existing
        mod = types.ModuleType(name)
        sys.modules[name] = mod
        return mod

    usb_mod = _get_or_make_stub('usb')
    usb_core = _get_or_make_stub('usb.core')
    usb_util = _get_or_make_stub('usb.util')
    usb_backend = _get_or_make_stub('usb.backend')
    usb_libusb1 = _get_or_make_stub('usb.backend.libusb1')
    libusb_pkg = _get_or_make_stub('libusb_package')

    if not hasattr(usb_core, 'USBError'):
        usb_core.USBError = BlockedUSBError
    usb_core.find = _blocked

    if not hasattr(usb_util, 'dispose_resources'):
        usb_util.dispose_resources = lambda *_a, **_kw: None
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
    usb_util.endpoint_direction = lambda addr: addr & 0x80
    usb_util.endpoint_type = lambda bm: bm & 0x03

    if not hasattr(usb_libusb1, 'get_backend'):
        usb_libusb1.get_backend = lambda *_a, **_kw: None
    usb_backend.libusb1 = usb_libusb1
    if not hasattr(libusb_pkg, 'find_library'):
        libusb_pkg.find_library = lambda *_a, **_kw: None

    usb_mod.core = usb_core
    usb_mod.util = usb_util
    usb_mod.backend = usb_backend

    try:
        import Cryptodome.Hash.SHA256  # noqa: F401
    except ImportError:
        import hashlib as _hl

        cryptodome_mod = types.ModuleType('Cryptodome')
        cryptodome_hash = types.ModuleType('Cryptodome.Hash')
        sha256_mod = types.ModuleType('Cryptodome.Hash.SHA256')
        sha256_mod.new = lambda data=b'': _hl.sha256(data)
        cryptodome_hash.SHA256 = sha256_mod
        cryptodome_mod.Hash = cryptodome_hash
        sys.modules.setdefault('Cryptodome', cryptodome_mod)
        sys.modules.setdefault('Cryptodome.Hash', cryptodome_hash)
        sys.modules.setdefault('Cryptodome.Hash.SHA256', sha256_mod)


_install_usb_block()

import contextlib  # noqa: E402
import difflib  # noqa: E402
import io  # noqa: E402
import os  # noqa: E402
import random  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402
from unittest import mock  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR_DIR = os.path.join(REPO_ROOT, 'vendor')
if VENDOR_DIR not in sys.path:
    sys.path.insert(0, VENDOR_DIR)

import jiritsu_lib  # noqa: E402
import cam  # noqa: E402


def _stock_snapdiff_output(base, a=None, b=None):
    """Reference implementation matching stock vendor/cam.py cmd_snapdiff."""
    dirs = sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)))
    if not a:
        a, b = dirs[-2], dirs[-1]
    b = b or dirs[-1]
    pa, pb = os.path.join(base, a), os.path.join(base, b)
    names = sorted(set(os.listdir(pa)) | set(os.listdir(pb)))
    buf = io.StringIO()
    changed = 0
    for n in names:
        fa, fb = os.path.join(pa, n), os.path.join(pb, n)
        if os.path.exists(fa):
            with open(fa, encoding='utf-8', errors='replace') as _fa:
                ta = _fa.read().splitlines()
        else:
            ta = []
        if os.path.exists(fb):
            with open(fb, encoding='utf-8', errors='replace') as _fb:
                tb = _fb.read().splitlines()
        else:
            tb = []
        if ta == tb:
            continue
        changed += 1
        buf.write(f'\n=== {n} ===\n')
        diff = list(difflib.unified_diff(ta, tb, fromfile=a, tofile=b, lineterm='', n=2))
        for line in diff[:80]:
            buf.write(line + '\n')
        if len(diff) > 80:
            buf.write(f'  {len(diff)-80} \n')
    buf.write(f'\n{changed}/{len(names)}   ({a} -> {b})\n')
    return buf.getvalue()


class TestUsbHardwareBlocked(unittest.TestCase):
    def test_real_usb_calls_remain_blocked(self):
        with self.assertRaises(RuntimeError) as ctx:
            sys.modules['usb.core'].find()
        self.assertIn('REAL USB BLOCKED', str(ctx.exception))

        for mod_name in (
            'usb',
            'usb.core',
            'usb.util',
            'usb.backend',
            'usb.backend.libusb1',
            'libusb_package',
        ):
            self.assertIsNone(getattr(sys.modules[mod_name], '__file__', None))


class TestJiritsuLibStandaloneDiscovery(unittest.TestCase):
    def test_here_is_in_cands_before_legacy_fallbacks(self):
        self.assertIn(jiritsu_lib._HERE, jiritsu_lib._CANDS)
        idx_here = jiritsu_lib._CANDS.index(jiritsu_lib._HERE)
        idx_legacy = jiritsu_lib._CANDS.index(
            os.path.join(jiritsu_lib._HERE, 'vendor')
        )
        self.assertLess(idx_here, idx_legacy)

    def test_standalone_cam_and_jiritsu_import_without_pmca_root(self):
        env = dict(os.environ)
        env.pop('PMCA_ROOT', None)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        code = (
            "import sys, types\n"
            "def _blk(*a, **k): raise RuntimeError('REAL USB BLOCKED')\n"
            "for n in ('usb','usb.core','usb.util','usb.backend','usb.backend.libusb1','libusb_package'):\n"
            "    sys.modules[n] = types.ModuleType(n)\n"
            "sys.modules['usb.core'].USBError = OSError\n"
            "sys.modules['usb.core'].find = _blk\n"
            "sys.modules['usb.util'].dispose_resources = lambda *a, **k: None\n"
            "for k, v in {'CTRL_OUT':0,'CTRL_IN':0x80,'CTRL_TYPE_STANDARD':0,'CTRL_TYPE_CLASS':0x20,"
            "'CTRL_TYPE_VENDOR':0x40,'CTRL_RECIPIENT_DEVICE':0,'CTRL_RECIPIENT_INTERFACE':1,"
            "'CTRL_RECIPIENT_ENDPOINT':2,'CTRL_RECIPIENT_OTHER':3,'ENDPOINT_IN':0x80,"
            "'ENDPOINT_OUT':0,'ENDPOINT_TYPE_BULK':2}.items(): setattr(sys.modules['usb.util'], k, v)\n"
            "sys.modules['usb.util'].endpoint_direction = lambda a: a & 0x80\n"
            "sys.modules['usb.util'].endpoint_type = lambda b: b & 3\n"
            "sys.modules['usb.backend.libusb1'].get_backend = _blk\n"
            "sys.modules['usb.backend'].libusb1 = sys.modules['usb.backend.libusb1']\n"
            "sys.modules['libusb_package'].find_library = _blk\n"
            "sys.modules['usb'].core = sys.modules['usb.core']\n"
            "sys.modules['usb'].util = sys.modules['usb.util']\n"
            "sys.modules['usb'].backend = sys.modules['usb.backend']\n"
            "try:\n"
            "    import Cryptodome.Hash.SHA256\n"
            "except ImportError:\n"
            "    import hashlib\n"
            "    c, h, s = types.ModuleType('Cryptodome'), types.ModuleType('Cryptodome.Hash'), types.ModuleType('Cryptodome.Hash.SHA256')\n"
            "    s.new = lambda d=b'': hashlib.sha256(d); h.SHA256 = s; c.Hash = h\n"
            "    sys.modules.update({'Cryptodome':c,'Cryptodome.Hash':h,'Cryptodome.Hash.SHA256':s})\n"
            f"sys.path.insert(0, {VENDOR_DIR!r})\n"
            "import cam as _cam\n"
            "sys.argv = ['cam.py', '--help']\n"
            "assert _cam.main() == 0\n"
        )
        proc = subprocess.run(
            [sys.executable, '-B', '-c', code],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn('cam.py', proc.stdout)


class TestCmdRm(unittest.TestCase):
    def test_jiritsu_path_uses_delete_file(self):
        conn = mock.Mock()
        conn.delete_file.return_value = (0, b'')
        out = io.StringIO()
        with mock.patch.object(cam, 'C', return_value=conn), \
                mock.patch.object(cam, 'sh') as sh_mock, \
                contextlib.redirect_stdout(out):
            cam.cmd_rm('/tmp/jiritsu/probe.bin')
        conn.delete_file.assert_called_once_with('/tmp/jiritsu/probe.bin')
        conn.file_delete.assert_not_called()
        sh_mock.assert_not_called()
        self.assertIn('status=0x00000000', out.getvalue())

    def test_regular_path_uses_file_delete(self):
        conn = mock.Mock()
        conn.file_delete.return_value = (1, b'')
        out = io.StringIO()
        with mock.patch.object(cam, 'C', return_value=conn), \
                mock.patch.object(cam, 'sh') as sh_mock, \
                contextlib.redirect_stdout(out):
            cam.cmd_rm('/log/camtool/old.bin')
        conn.file_delete.assert_called_once_with('/log/camtool/old.bin')
        conn.delete_file.assert_not_called()
        sh_mock.assert_not_called()
        self.assertIn('status=0x00000000', out.getvalue())

    def test_regular_path_non_128_error_reports_resp_without_shell(self):
        conn = mock.Mock()
        conn.file_delete.return_value = (2, b'')
        out = io.StringIO()
        with mock.patch.object(cam, 'C', return_value=conn), \
                mock.patch.object(cam, 'sh') as sh_mock, \
                contextlib.redirect_stdout(out):
            cam.cmd_rm('/log/camtool/missing.bin')
        sh_mock.assert_not_called()
        self.assertIn("status=('resp', 2)", out.getvalue())

    def test_fw203_resp_128_falls_back_to_quoted_busybox_rm(self):
        conn = mock.Mock()
        conn.file_delete.return_value = (128, b'')
        tricky_path = "/log/camtool/my file's;echo pwn"
        out = io.StringIO()
        with mock.patch.object(cam, 'C', return_value=conn), \
                mock.patch.object(cam, 'sh', return_value=(0, '')) as sh_mock, \
                contextlib.redirect_stdout(out):
            cam.cmd_rm(tricky_path)
        conn.file_delete.assert_called_once_with(tricky_path)
        sh_mock.assert_called_once()
        cmd_sent = sh_mock.call_args[0][0]
        self.assertTrue(cmd_sent.startswith('busybox rm -f '))
        self.assertNotIn(';echo pwn', cmd_sent.replace("'\"'\"'", '').split("'")[0])
        self.assertIn('status=0x00000000', out.getvalue())

    def test_fw203_resp_128_nonzero_shell_exit_formats_cleanly(self):
        conn = mock.Mock()
        conn.file_delete.return_value = (128, b'')
        out = io.StringIO()
        with mock.patch.object(cam, 'C', return_value=conn), \
                mock.patch.object(cam, 'sh', return_value=(-2, 'timeout')), \
                contextlib.redirect_stdout(out):
            cam.cmd_rm('/log/camtool/stuck.bin')
        self.assertIn("status=('exit', -2)", out.getvalue())


class TestCmdDoctorFreshBootMount(unittest.TestCase):
    def test_cmd_doctor_mounts_tmp_jiritsu_before_tmmc_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            bdir = os.path.join(tmp, 'backups')
            os.makedirs(bdir)
            for part in ('nflasha7', 'nflasha15', 'nflasha6', 'nflasha4'):
                with open(os.path.join(bdir, f'{part}.bin'), 'wb') as f:
                    f.write(b'ok')
            payload_path = os.path.join(tmp, 'libJit_exec.so')
            with open(payload_path, 'wb') as f:
                f.write(b'\x7fELF')

            state = {'mounted': False, 'events': []}

            class FakeJiritsu:
                def jiritsu(self, code, data=b'', retries=2):
                    state['events'].append(('jiritsu', code))
                    if code == 0x400d:
                        return 0, b''
                    if code == 0x4002:
                        state['mounted'] = True
                        return 0, b''
                    return 0, b''

                def read_file(self, path):
                    state['events'].append(('read_file', path, state['mounted']))
                    if not state['mounted']:
                        return 0x10000005, b''
                    if path == '/tmp/jiritsu/tmmc.jit':
                        return 0, b'TMMC'
                    return 0x10000006, b''

                def write_file(self, path, data):
                    state['events'].append(('write_file', path, state['mounted']))
                    if not state['mounted']:
                        return 0x10000005, b''
                    return 0, b''

                def delete_file(self, path):
                    state['events'].append(('delete_file', path))
                    return 0, b''

                def file_read(self, path):
                    if path == '/version.txt':
                        return 1, b'2.02\n'
                    return 0, b''

            fake_j = FakeJiritsu()
            out = io.StringIO()
            with mock.patch.object(cam, 'C', return_value=fake_j), \
                    mock.patch.object(cam, 'BACKUP_DIR', bdir), \
                    mock.patch.object(cam, 'PAYLOAD', payload_path), \
                    mock.patch('time.sleep'), \
                    contextlib.redirect_stdout(out):
                rc = cam.cmd_doctor()

            self.assertEqual(rc, 0, msg=out.getvalue())
            self.assertTrue(state['mounted'])
            self.assertIn('tmmc.jit   4B', out.getvalue())
            mount_idx = next(
                i for i, ev in enumerate(state['events']) if ev == ('jiritsu', 0x4002)
            )
            # After mount, cmd_doctor's own tmmc.jit read sees mounted=True
            post_reads = [
                ev for ev in state['events'][mount_idx + 1:]
                if ev[0] == 'read_file' and ev[1] == '/tmp/jiritsu/tmmc.jit'
            ]
            self.assertTrue(all(ev[2] is True for ev in post_reads))


class FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, dt):
        self.sleeps.append(dt)
        self.now += dt


class TestCmdWaitAndCmdReset(unittest.TestCase):
    def test_cmd_wait_fast_wakeup_at_60ms_and_svc_pid_priority(self):
        clk = FakeClock()
        probe_pids = []

        def fake_present():
            if clk.now - 1000.0 < 0.060:
                return []
            return [jiritsu_lib.MSC_PID, jiritsu_lib.SVC_PID]

        def fake_probe(pid=None):
            probe_pids.append(pid)
            return 'ok'

        out = io.StringIO()
        with mock.patch.object(jiritsu_lib, 'present', side_effect=fake_present), \
                mock.patch.object(jiritsu_lib, 'probe_usb_state', side_effect=fake_probe), \
                mock.patch.object(jiritsu_lib, 'mode_hint', return_value=''), \
                mock.patch.object(cam.time, 'time', side_effect=clk.time), \
                mock.patch.object(cam.time, 'sleep', side_effect=clk.sleep), \
                contextlib.redirect_stdout(out):
            rc = cam.cmd_wait(timeout=10)

        self.assertEqual(rc, 0)
        # 0.05s + 0.075s = 0.125s wakeup (vs 1.0s stock)
        self.assertEqual(len(clk.sleeps), 2)
        self.assertAlmostEqual(clk.sleeps[0], 0.05, places=6)
        self.assertAlmostEqual(clk.sleeps[1], 0.075, places=6)
        self.assertAlmostEqual(clk.now - 1000.0, 0.125, places=6)
        # Probe skipped while absent, and prioritized SVC_PID over MSC_PID when present
        self.assertEqual(probe_pids, [jiritsu_lib.SVC_PID])

    def test_cmd_wait_backoff_caps_at_250ms_and_respects_timeout(self):
        clk = FakeClock()
        out = io.StringIO()
        with mock.patch.object(jiritsu_lib, 'present', return_value=[]), \
                mock.patch.object(jiritsu_lib, 'probe_usb_state') as probe_mock, \
                mock.patch.object(jiritsu_lib, 'mode_hint', return_value=''), \
                mock.patch.object(cam.time, 'time', side_effect=clk.time), \
                mock.patch.object(cam.time, 'sleep', side_effect=clk.sleep), \
                contextlib.redirect_stdout(out):
            rc = cam.cmd_wait(timeout=1.0)

        self.assertEqual(rc, 1)
        probe_mock.assert_not_called()
        expected = [0.05, 0.075, 0.1125, 0.16875, 0.25, 0.25, 0.09375]
        self.assertEqual(len(clk.sleeps), len(expected))
        for got, exp in zip(clk.sleeps, expected):
            self.assertAlmostEqual(got, exp, places=6)
        self.assertAlmostEqual(sum(clk.sleeps), 1.0, places=6)

    def test_cmd_reset_fast_wakeup_at_60ms(self):
        clk = FakeClock()
        probe_calls = []

        reset_done_at = [None]

        def fake_present():
            # Absent right after reset until 60 ms, then MSC_PID + SVC_PID
            if reset_done_at[0] is not None and (clk.now - reset_done_at[0]) < 0.060:
                return []
            return [jiritsu_lib.MSC_PID, jiritsu_lib.SVC_PID]

        def fake_reset(verbose=False):
            clk.now += 2.5
            reset_done_at[0] = clk.now
            return [jiritsu_lib.SVC_PID]

        def fake_probe(pid=None):
            probe_calls.append(pid)
            if reset_done_at[0] is None:
                return 'hung'
            return 'ok'

        out = io.StringIO()
        with mock.patch.object(jiritsu_lib, 'present', side_effect=fake_present), \
                mock.patch.object(jiritsu_lib, 'probe_usb_state', side_effect=fake_probe), \
                mock.patch.object(jiritsu_lib, 'reset_devices', side_effect=fake_reset), \
                mock.patch.object(cam, '_pnp_restart') as pnp_mock, \
                mock.patch.object(cam.time, 'time', side_effect=clk.time), \
                mock.patch.object(cam.time, 'sleep', side_effect=clk.sleep), \
                contextlib.redirect_stdout(out):
            cam.cmd_reset()

        pnp_mock.assert_not_called()
        self.assertEqual(len(clk.sleeps), 2)
        self.assertAlmostEqual(sum(clk.sleeps), 0.125, places=6)
        self.assertTrue(all(p == jiritsu_lib.SVC_PID for p in probe_calls))

    def test_cmd_reset_preserves_full_1s_budget_before_declaring_hung(self):
        clk = FakeClock()
        out = io.StringIO()
        with mock.patch.object(jiritsu_lib, 'present', return_value=[jiritsu_lib.MSC_PID]), \
                mock.patch.object(jiritsu_lib, 'probe_usb_state', return_value='hung') as probe_mock, \
                mock.patch.object(jiritsu_lib, 'reset_devices', return_value=[jiritsu_lib.MSC_PID]), \
                mock.patch.object(cam, '_pnp_restart', return_value=False) as pnp_mock, \
                mock.patch.object(cam.time, 'time', side_effect=clk.time), \
                mock.patch.object(cam.time, 'sleep', side_effect=clk.sleep), \
                contextlib.redirect_stdout(out):
            cam.cmd_reset()

        pnp_mock.assert_called_once()
        self.assertAlmostEqual(sum(clk.sleeps), 1.0, places=6)
        self.assertTrue(
            all(call.args == (jiritsu_lib.MSC_PID,) for call in probe_mock.call_args_list)
        )

    def test_cmd_reset_catches_recovery_at_950ms_without_pnp_restart(self):
        clk = FakeClock()

        def fake_probe(pid=None):
            return 'ok' if (clk.now - 1000.0) >= 0.95 else 'hung'

        out = io.StringIO()
        with mock.patch.object(jiritsu_lib, 'present', return_value=[jiritsu_lib.SVC_PID]), \
                mock.patch.object(jiritsu_lib, 'probe_usb_state', side_effect=fake_probe), \
                mock.patch.object(jiritsu_lib, 'reset_devices', return_value=[jiritsu_lib.SVC_PID]), \
                mock.patch.object(cam, '_pnp_restart') as pnp_mock, \
                mock.patch.object(cam.time, 'time', side_effect=clk.time), \
                mock.patch.object(cam.time, 'sleep', side_effect=clk.sleep), \
                contextlib.redirect_stdout(out):
            cam.cmd_reset()

        pnp_mock.assert_not_called()
        self.assertAlmostEqual(sum(clk.sleeps), 1.0, places=6)
        self.assertIn('=ok', out.getvalue())

    def test_zero_arg_probe_usb_state_mock_compatibility(self):
        clk = FakeClock()
        out = io.StringIO()
        with mock.patch.object(jiritsu_lib, 'present', return_value=[jiritsu_lib.SVC_PID]), \
                mock.patch.object(jiritsu_lib, 'probe_usb_state', side_effect=lambda: 'ok'), \
                mock.patch.object(jiritsu_lib, 'mode_hint', return_value=''), \
                mock.patch.object(cam.time, 'time', side_effect=clk.time), \
                mock.patch.object(cam.time, 'sleep', side_effect=clk.sleep), \
                contextlib.redirect_stdout(out):
            rc = cam.cmd_wait(timeout=5)
        self.assertEqual(rc, 0)
        self.assertEqual(clk.sleeps, [])


class TestCmdRunTmpfsAndLargeFallback(unittest.TestCase):
    def test_small_and_exact_4mib_stage_in_tmpfs_with_single_sh_and_quoting(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_path = os.path.join(tmp, 'probe_arm')
            blob = b'\x7fELF' + b'A' * (4 * 1024 * 1024 - 4)
            with open(bin_path, 'wb') as f:
                f.write(blob)

            writes = []
            sh_calls = []

            def fake_write(remote, data):
                writes.append((remote, len(data)))
                return 1, b''

            def fake_sh(cmd, timeout=25.0):
                sh_calls.append((cmd, timeout))
                return 0, 'ok_out\n'

            out = io.StringIO()
            with mock.patch.object(cam, 'write', side_effect=fake_write), \
                    mock.patch.object(cam, 'sh', side_effect=fake_sh), \
                    contextlib.redirect_stdout(out):
                cam.cmd_run(bin_path, ['--msg', "hello world; echo $HOME 'x'"])

            self.assertEqual(writes, [('/tmp/jiritsu/_tool', 4 * 1024 * 1024)])
            self.assertEqual(len(sh_calls), 1)
            cmd_str, timeout = sh_calls[0]
            self.assertEqual(timeout, 60)
            self.assertIn('busybox chmod +x /tmp/jiritsu/_tool', cmd_str)
            self.assertIn('busybox rm -f /tmp/jiritsu/_tool', cmd_str)
            self.assertIn('_rc=$?', cmd_str)
            self.assertIn('exit $_rc', cmd_str)
            self.assertIn("'hello world; echo $HOME '\"'\"'x'\"'\"''", cmd_str)
            self.assertEqual(out.getvalue(), 'ok_out\n[exit=0]\n')

    def test_cmd_run_works_on_fw203_where_0xff01_returns_128(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_path = os.path.join(tmp, 'tool_fw203')
            with open(bin_path, 'wb') as f:
                f.write(b'\x7fELFsmall')

            class FW203Conn:
                def __init__(self):
                    self.jiritsu_writes = []

                def write_file(self, path, data):
                    self.jiritsu_writes.append((path, data))
                    return 0, b''

                def file_write(self, path, data):
                    # FW 2.03 disables pFunc 0xff01 FileControl
                    return 128, b''

            conn = FW203Conn()
            out = io.StringIO()
            with mock.patch.object(cam, 'C', return_value=conn), \
                    mock.patch.object(cam, 'sh', return_value=(0, 'fw203-ok\n')) as sh_mock, \
                    contextlib.redirect_stdout(out):
                cam.cmd_run(bin_path, [])

            self.assertEqual(conn.jiritsu_writes, [('/tmp/jiritsu/_tool', b'\x7fELFsmall')])
            self.assertEqual(sh_mock.call_count, 1)
            self.assertIn('[exit=0]', out.getvalue())

    def test_cmd_run_end_to_end_real_posix_sh_preserves_nonzero_rc_and_cleans_up(self):
        """Execute the exact script generated by cam.sh() under real /bin/sh to verify
        that nonzero exit codes reach SENTINEL and the staged binary is removed."""
        if not os.path.exists('/bin/sh'):
            self.skipTest('/bin/sh unavailable')

        with tempfile.TemporaryDirectory() as tmp:
            remote_dir = os.path.join(tmp, 'jiritsu')
            os.makedirs(remote_dir)
            local_bin = os.path.join(tmp, 'my_tool.sh')
            with open(local_bin, 'wb') as f:
                f.write(b'#!/bin/sh\necho "ARG1=$1"\nexit 37\n')

            bin_dir = os.path.join(tmp, 'fakebin')
            os.makedirs(bin_dir)
            bb_wrapper = os.path.join(bin_dir, 'busybox')
            with open(bb_wrapper, 'w', encoding='utf-8') as f:
                f.write('#!/bin/sh\napplet="$1"; shift; exec "$applet" "$@"\n')
            os.chmod(bb_wrapper, 0o755)

            def fake_write(path, data):
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, 'wb') as wf:
                    wf.write(data)
                return 1, b''

            def real_framed_sh(cmd, timeout=25.0):
                # Exact run.sh framing used by vendor/cam.py sh()
                script = '#!/bin/sh\n' + cmd + f'\necho {cam.SENTINEL}$?\n'
                env = dict(os.environ)
                env['PATH'] = bin_dir + os.pathsep + env.get('PATH', '/bin:/usr/bin')
                proc = subprocess.run(
                    ['/bin/sh', '-c', script],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                d = proc.stdout
                self.assertIn(cam.SENTINEL, d, msg=f'SENTINEL missing! stdout={d!r} stderr={proc.stderr!r}')
                idx = d.rfind(cam.SENTINEL)
                body = d[:idx]
                code = int(d[idx + len(cam.SENTINEL):].strip().split('\n')[0])
                return code, body

            out = io.StringIO()
            with mock.patch.object(cam, 'REMOTE_DIR', remote_dir), \
                    mock.patch.object(cam, 'write', side_effect=fake_write), \
                    mock.patch.object(cam, 'sh', side_effect=real_framed_sh), \
                    contextlib.redirect_stdout(out):
                cam.cmd_run(local_bin, ['space & quote'])

            staged = os.path.join(remote_dir, '_tool')
            self.assertFalse(os.path.exists(staged), 'Staged _tool must be deleted on nonzero exit')
            self.assertEqual(out.getvalue(), 'ARG1=space & quote\n[exit=37]\n')

    def test_large_over_4mib_falls_back_to_stage_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_path = os.path.join(tmp, 'big_arm')
            blob = b'\x7fELF' + b'B' * (4 * 1024 * 1024 - 3)  # 4 MiB + 1 B
            with open(bin_path, 'wb') as f:
                f.write(blob)

            events = []

            def fake_write(remote, data):
                events.append(('write', remote, len(data)))
                return 1, b''

            def fake_sh(cmd, timeout=25.0):
                events.append(('sh', cmd, timeout))
                if cmd.startswith('mkdir -p '):
                    return 0, ''
                return 9, 'big_done\n'

            out = io.StringIO()
            with mock.patch.object(cam, 'write', side_effect=fake_write), \
                    mock.patch.object(cam, 'sh', side_effect=fake_sh), \
                    contextlib.redirect_stdout(out):
                cam.cmd_run(bin_path, ['--check'])

            self.assertEqual(events[0], ('sh', 'mkdir -p /log/camtool', 25.0))
            self.assertEqual(events[1], ('write', '/log/camtool/tool', 4 * 1024 * 1024 + 1))
            self.assertEqual(len(events), 3)
            run_cmd = events[2][1]
            self.assertIn('busybox chmod +x /log/camtool/tool', run_cmd)
            self.assertIn('busybox rm -f /log/camtool/tool', run_cmd)
            self.assertIn('[exit=9]', out.getvalue())

    def test_cmd_run_unmounted_fresh_boot_calls_ensure_mount_and_retries_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_path = os.path.join(tmp, 'cold_boot_arm')
            with open(bin_path, 'wb') as f:
                f.write(b'\x7fELFcold')

            state = {'mounted': False, 'write_attempts': 0}

            def fake_write(remote, data):
                state['write_attempts'] += 1
                if not state['mounted']:
                    return 0x10000005, b''
                return 1, b''

            def fake_ensure_mount():
                state['mounted'] = True
                return True

            out = io.StringIO()
            with mock.patch.object(cam, '_conn', object()), \
                    mock.patch.object(cam, 'write', side_effect=fake_write), \
                    mock.patch.object(cam, 'ensure_mount', side_effect=fake_ensure_mount), \
                    mock.patch.object(cam, 'sh', return_value=(0, 'cold-ok\n')), \
                    contextlib.redirect_stdout(out):
                cam.cmd_run(bin_path, [])

            self.assertTrue(state['mounted'])
            self.assertEqual(state['write_attempts'], 2)
            self.assertIn('[exit=0]', out.getvalue())


class TestCmdSnapdiffAndDifferentialFuzz(unittest.TestCase):
    def test_identical_files_skip_utf8_decode_and_handle_truncation(self):
        with tempfile.TemporaryDirectory() as tmp:
            snaps = os.path.join(tmp, 'snapshots')
            pa = os.path.join(snaps, '20260101_000001')
            pb = os.path.join(snaps, '20260101_000002')
            os.makedirs(pa)
            os.makedirs(pb)

            # 11 identical files with non-UTF8 bytes + 1 large file (>80 diff lines)
            for idx in range(11):
                payload = f'header {idx}\n'.encode() + b'\xff\xfe' + (b'same line\n' * 200)
                for d in (pa, pb):
                    with open(os.path.join(d, f'same_{idx:02d}.txt'), 'wb') as f:
                        f.write(payload)

            # Missing on B vs 0-byte on A -> both [] -> unchanged!
            with open(os.path.join(pa, 'empty_only_a.txt'), 'wb') as f:
                f.write(b'')

            # Changed file with >80 diff lines to verify diff[:80] truncation parity
            lines_a = [f'ctx_{i}' for i in range(500)]
            lines_b = list(lines_a)
            for i in range(100, 210):
                lines_b[i] = f'mod_{i}'
            with open(os.path.join(pa, 'dmesg.txt'), 'w', encoding='utf-8') as f:
                f.write('\n'.join(lines_a) + '\n')
            with open(os.path.join(pb, 'dmesg.txt'), 'w', encoding='utf-8') as f:
                f.write('\n'.join(lines_b) + '\n')

            expected = _stock_snapdiff_output(snaps)
            out = io.StringIO()
            with mock.patch.object(cam, 'EVIDENCE_DIR', tmp), \
                    contextlib.redirect_stdout(out):
                cam.cmd_snapdiff()

            self.assertEqual(out.getvalue(), expected)
            self.assertIn('1/13 ', out.getvalue())

    def test_differential_fuzz_240_cases_against_stock_unified_diff(self):
        rng = random.Random(20261225)
        with tempfile.TemporaryDirectory() as tmp:
            snaps = os.path.join(tmp, 'snapshots')
            pa = os.path.join(snaps, 'snap_a')
            pb = os.path.join(snaps, 'snap_b')
            os.makedirs(pa)
            os.makedirs(pb)

            # Generate 240 diverse & adversarial file pairs in one snapshot pair
            for case_id in range(240):
                fname = f'case_{case_id:03d}.txt'
                fa = os.path.join(pa, fname)
                fb = os.path.join(pb, fname)
                kind = case_id % 12

                if kind == 0:
                    # Both empty or one missing + one empty
                    if case_id % 24 == 0:
                        open(fa, 'wb').close()
                    else:
                        open(fa, 'wb').close()
                        open(fb, 'wb').close()
                    continue
                elif kind == 1:
                    # Pure insert from empty (0-length hunk at offset 0: @@ -0,0 +1,k @@)
                    raw_a = None if (case_id // 12) % 2 == 0 else b''
                    raw_b = '\n'.join(f'ins_{i}' for i in range(rng.randint(1, 12))).encode()
                elif kind == 2:
                    # Pure delete to empty (@@ -1,k +0,0 @@)
                    raw_a = '\n'.join(f'del_{i}' for i in range(rng.randint(1, 12))).encode()
                    raw_b = None if (case_id // 12) % 2 == 0 else b''
                elif kind == 3:
                    # Insert/delete right at line 0 with long unchanged suffix
                    suf = [f'S_{case_id}_{i}' for i in range(rng.randint(1, 80))]
                    la = list(suf)
                    lb = [f'HEAD_{i}' for i in range(rng.randint(1, 4))] + list(suf)
                    if (case_id // 12) % 2:
                        la, lb = lb, la
                    raw_a = '\n'.join(la).encode()
                    raw_b = '\n'.join(lb).encode()
                elif kind == 4:
                    # Insert/delete right at EOF with long unchanged prefix
                    pre = [f'P_{case_id}_{i}' for i in range(rng.randint(1, 80))]
                    la = list(pre)
                    lb = list(pre) + [f'TAIL_{i}' for i in range(rng.randint(1, 4))]
                    if (case_id // 12) % 2:
                        la, lb = lb, la
                    raw_a = '\n'.join(la).encode()
                    raw_b = '\n'.join(lb).encode()
                elif kind == 5:
                    # Single-hunk & multi-hunk log edits inside 300-line file
                    base = [f'[{i*0.05:8.3f}] kernel: msg {i}' for i in range(300)]
                    la = list(base)
                    lb = list(base)
                    for _ in range(rng.randint(1, 4)):
                        idx = rng.randint(0, len(lb))
                        op = rng.choice(('ins', 'del', 'rep'))
                        if op == 'ins':
                            lb[idx:idx] = [f'ADD_{rng.randint(0, 9999)}']
                        elif op == 'del' and lb:
                            del lb[idx % len(lb)]
                        elif op == 'rep' and lb:
                            lb[idx % len(lb)] = f'REP_{rng.randint(0, 9999)}'
                    raw_a = ('\n'.join(la) + '\n').encode()
                    raw_b = ('\n'.join(lb) + '\n').encode()
                elif kind == 6:
                    # Adversarial small alphabet (Tim Peters prefix/suffix tie-breaker)
                    alpha = ['A', 'B', 'C', '']
                    la = [rng.choice(alpha) for _ in range(rng.randint(0, 35))]
                    lb = [rng.choice(alpha) for _ in range(rng.randint(0, 35))]
                    raw_a = '\n'.join(la).encode()
                    raw_b = '\n'.join(lb).encode()
                elif kind == 7:
                    # >= 200 lines stressing SequenceMatcher autojunk popular thresholds
                    p_blk = [rng.choice(('POP1', 'POP2', f'U{i}')) for i in range(140)]
                    s_blk = [rng.choice(('POP3', 'POP4', f'V{i}')) for i in range(140)]
                    ma = [rng.choice(('X', 'Y', 'POP1')) for _ in range(rng.randint(1, 12))]
                    mb = [rng.choice(('X', 'Z', 'POP3')) for _ in range(rng.randint(1, 12))]
                    raw_a = '\n'.join(p_blk + ma + s_blk).encode()
                    raw_b = '\n'.join(p_blk + mb + s_blk).encode()
                elif kind == 8:
                    # Non-UTF8 bytes + mixed CRLF / LF endings
                    chunks = [b'alpha\n', b'beta\r\n', b'\x80bad\n', b'\xff\xfe\r', b'omega']
                    raw_a = b''.join(rng.choice(chunks) for _ in range(rng.randint(1, 20)))
                    raw_b = b''.join(rng.choice(chunks) for _ in range(rng.randint(1, 20)))
                elif kind == 9:
                    # Different raw byte lengths that decode to identical splitlines()!
                    body = f'line1_{case_id}\r\nline2_{case_id}\r\n'
                    raw_a = body.encode()
                    raw_b = body.replace('\r\n', '\n').rstrip('\n').encode()
                elif kind == 10:
                    # Content literally containing unified-diff hunk header syntax!
                    pre = [f'ctx_pre_{i}' for i in range(15)]
                    suf = [f'ctx_suf_{i}' for i in range(15)]
                    la = pre + ['@@ -1,4 +1,4 @@', 'before_val'] + suf
                    lb = pre + ['@@ -1,4 +1,4 @@', 'after_val'] + suf
                    raw_a = '\n'.join(la).encode()
                    raw_b = '\n'.join(lb).encode()
                else:
                    # 1-line files (tests @@ -1 +1 @@ single-line range format without comma)
                    raw_a = f'only_a_{case_id}'.encode()
                    raw_b = f'only_b_{case_id}'.encode()

                if raw_a is not None:
                    with open(fa, 'wb') as f:
                        f.write(raw_a)
                if raw_b is not None:
                    with open(fb, 'wb') as f:
                        f.write(raw_b)

            expected = _stock_snapdiff_output(snaps, 'snap_a', 'snap_b')
            out = io.StringIO()
            with mock.patch.object(cam, 'EVIDENCE_DIR', tmp), \
                    contextlib.redirect_stdout(out):
                cam.cmd_snapdiff('snap_a', 'snap_b')

            self.assertEqual(out.getvalue(), expected)


if __name__ == '__main__':
    unittest.main()
