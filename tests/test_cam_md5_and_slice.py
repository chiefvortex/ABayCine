#!/usr/bin/env python3
"""Unit tests and benchmarks for streaming cmd_md5/cmd_log, tmpfs cmd_slice,
fast cmd_setting Backup.bin diffing, and single-round-trip cmd_sd.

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

    usb_libusb1.get_backend = _blocked
    usb_backend.libusb1 = usb_libusb1
    libusb_pkg.find_library = _blocked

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
import hashlib  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import statistics  # noqa: E402
import struct  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
import tracemalloc  # noqa: E402
import unittest  # noqa: E402
from unittest import mock  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR_DIR = os.path.join(REPO_ROOT, 'vendor')
os.environ.setdefault('PMCA_ROOT', VENDOR_DIR)
if VENDOR_DIR not in sys.path:
    sys.path.insert(0, VENDOR_DIR)

import usb.core  # noqa: E402
import libusb_package  # noqa: E402
import jiritsu_lib  # noqa: E402
import cam  # noqa: E402
from pmca.usb.driver.generic import GenericUsbException  # noqa: E402
from pmca.usb.sony import SonySenserDevice  # noqa: E402


class _StreamingSenserDriver:
    """Fake Senser USB driver (PID 0x0336) that generates multi-megabyte
    FileControl (0xff01) responses on the fly in 32 KB chunks without holding
    the full payload in RAM.
    """

    def __init__(self, file_specs, fail_once_at_chunk=None):
        """file_specs maps remote path -> (resp_code, total_size, pattern_block_32k)."""
        self.file_specs = file_specs
        self.fail_once_at_chunk = fail_once_at_chunk
        self._failed_once = False
        self._queue = []
        self._active = None
        self.writes = []

    def getId(self):
        return (0x054C, 0x0336)

    def reset(self):
        self._active = None

    def write(self, data, ep=0):
        self.writes.append(bytes(data))
        hdr = SonySenserDevice.SenserPacketHeader.unpack(data[:12])
        body = data[12:]
        if hdr.pFunc != 0xFF01:
            raise AssertionError(f'Unexpected pFunc: 0x{hdr.pFunc:04x}')
        cmd, fn_size = struct.unpack_from('<HH', body, 0)
        raw_fn = body[4:4 + fn_size]
        remote = raw_fn.rstrip(b'\0').decode('latin1')
        if cmd != 2:
            raise AssertionError(f'Unexpected FileControl cmd: {cmd}')
        resp, total_size, block32k = self.file_specs.get(remote, (128, 0, b''))
        self._active = {
            'seq': hdr.sequence,
            'resp': resp,
            'remaining': total_size if resp == 1 else 0,
            'block32k': block32k,
            'frame_rem': 0,
            'need_hdr': True,
            'need_zlp': False,
            'chunks_sent': 0,
        }

    def read(self, length, ep=0, timeout=None):
        st = self._active
        if st is None:
            raise AssertionError('Driver read without active request')

        if st['need_zlp']:
            st['need_zlp'] = False
            if st['remaining'] == 0:
                self._active = None
            elif st['frame_rem'] == 0:
                st['need_hdr'] = True
            return b''

        if st['need_hdr']:
            rem = st['remaining']
            pkt = SonySenserDevice.SenserPacketHeader.pack(
                size=rem,
                pFunc=0xFF01,
                sequence=st['seq'],
                version=0,
                miconType=0,
                offsetType=0,
                response=st['resp'],
            )
            st['frame_rem'] = min(rem, SonySenserDevice.SenserMaxSize)
            st['need_hdr'] = False
            if st['frame_rem'] == 0:
                self._active = None
            return pkt

        if (
            self.fail_once_at_chunk is not None
            and not self._failed_once
            and st['chunks_sent'] >= self.fail_once_at_chunk
        ):
            self._failed_once = True
            self._active = None
            raise GenericUsbException('Simulated transient USB bulk read error')

        take = min(length, st['frame_rem'], SonySenserDevice.SenserChunkSize)
        blk = st['block32k']
        if len(blk) >= take:
            out = blk[:take]
        else:
            reps = (take + len(blk) - 1) // len(blk)
            out = (blk * reps)[:take]

        st['frame_rem'] -= take
        st['remaining'] -= take
        st['chunks_sent'] += 1

        if (take & (SonySenserDevice.SenserMinSize - 1)) == 0:
            st['need_zlp'] = True
        else:
            if st['remaining'] == 0:
                self._active = None
            elif st['frame_rem'] == 0:
                st['need_hdr'] = True
        return out


def _stock_cmd_sd_reference(sh_fn):
    out_buf = io.StringIO()
    with contextlib.redirect_stdout(out_buf):
        code, out = sh_fn('cat /proc/partitions')
        lines = [l for l in out.split('\n') if 'mmc' in l]
        if not lines:
            print(' mmc ')
            return out_buf.getvalue()
        print('== mmc  ==')
        for l in lines:
            print('  ' + l.strip())
        code, out = sh_fn('cat /proc/mounts')
        mounted = [l for l in out.split('\n') if '/dev/mmc' in l]
        if mounted:
            print('\n==  ==')
            for l in mounted:
                print('  ' + l.split()[0] + ' -> ' + l.split()[1])
        else:
            print('\n cam.py mount mmca10p1 /tmp/sd ')
    return out_buf.getvalue()


def _stock_setting_diff_lines(x, y):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        if len(x) != len(y):
            print(f'Backup.bin({len(x)}B) vs .bak({len(y)}B): ')
        else:
            diffs = [i for i in range(len(x)) if x[i] != y[i]]
            print(f'Backup.bin vs .bak:  {len(x)}B {len(diffs)}B')
            if diffs:
                i = diffs[0]
                print(f'   @0x{i:x}  bin={x[i]:02x}  bak={y[i]:02x}')
                print(f'   0x{diffs[0]:x} .. 0x{diffs[-1]:x}')
    return buf.getvalue()


class TestUsbHardwareBlock(unittest.TestCase):
    def test_real_usb_is_hard_blocked(self):
        with self.assertRaisesRegex(RuntimeError, 'REAL USB BLOCKED'):
            usb.core.find()
        with self.assertRaisesRegex(RuntimeError, 'REAL USB BLOCKED'):
            libusb_package.find_library()


class TestCmdMd5StreamingAndCaps(unittest.TestCase):
    def test_64mb_streaming_md5_peak_heap_under_100kb(self):
        total_size = 64 * 1024 * 1024  # 67,108,864 B (nflasha23 size)
        block32k = bytes((i * 73 + 19) & 0xFF for i in range(32768))
        expected_h = hashlib.md5()
        for _ in range(total_size // len(block32k)):
            expected_h.update(block32k)
        expected_digest = expected_h.hexdigest()

        drv = _StreamingSenserDriver({'/dev/nflasha23': (1, total_size, block32k)})
        senser = SonySenserDevice(drv)
        conn = jiritsu_lib.Jiritsu(auth=None, ch=senser)

        with tempfile.TemporaryDirectory() as td:
            state_path = os.path.join(td, '.cam_state.json')
            with open(state_path, 'w', encoding='utf-8') as f:
                json.dump({'caps': {'md5sum': False}}, f)

            buf = io.StringIO()
            with (
                mock.patch.object(cam, 'STATE_FILE', state_path),
                mock.patch.object(cam, 'C', return_value=conn),
                mock.patch.object(cam, 'sh') as sh_mock,
                contextlib.redirect_stdout(buf),
            ):
                tracemalloc.start()
                try:
                    tracemalloc.reset_peak()
                    cam.cmd_md5('/dev/nflasha23')
                    _, stream_peak = tracemalloc.get_traced_memory()
                finally:
                    tracemalloc.stop()

        sh_mock.assert_not_called()
        self.assertEqual(
            buf.getvalue().strip(),
            f'{expected_digest}  /dev/nflasha23  ({total_size}B, )',
        )
        self.assertLess(
            stream_peak,
            100 * 1024,
            f'Expected <100 KB peak heap for 64 MB streaming cmd_md5, got {stream_peak} B',
        )

        # Also measure stock buffered read() + md5(d) on 64 MB to prove >650x difference
        drv_stock = _StreamingSenserDriver({'/dev/nflasha23': (1, total_size, block32k)})
        conn_stock = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv_stock))
        tracemalloc.start()
        try:
            tracemalloc.reset_peak()
            resp, blob = conn_stock.file_read('/dev/nflasha23')
            stock_digest = cam.md5(blob)
            _, stock_peak = tracemalloc.get_traced_memory()
            del blob
        finally:
            tracemalloc.stop()
        self.assertEqual(resp, 1)
        self.assertEqual(stock_digest, expected_digest)
        self.assertGreater(stock_peak, 64 * 1024 * 1024)

    def test_md5sum_missing_persists_caps_false_even_without_parent_dir(self):
        payload = b'Sony camera configuration payload\n' * 128
        expected_digest = hashlib.md5(payload).hexdigest()
        drv = _StreamingSenserDriver({'/setting/Backup.bin': (1, len(payload), payload)})
        conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))

        with tempfile.TemporaryDirectory() as td:
            nested_state = os.path.join(td, 'missing_parent', 'sub', '.cam_state.json')
            self.assertFalse(os.path.exists(os.path.dirname(nested_state)))
            sh_calls = []

            def fake_sh(cmd, timeout=25.0):
                sh_calls.append(cmd)
                return 127, 'sh: md5sum: not found\n'

            out1 = io.StringIO()
            out2 = io.StringIO()
            with (
                mock.patch.object(cam, 'STATE_FILE', nested_state),
                mock.patch.object(cam, 'C', return_value=conn),
                mock.patch.object(cam, 'sh', side_effect=fake_sh),
            ):
                with contextlib.redirect_stdout(out1):
                    cam.cmd_md5('/setting/Backup.bin')
                self.assertEqual(len(sh_calls), 1)
                self.assertTrue(os.path.isfile(nested_state))
                with open(nested_state, encoding='utf-8') as f:
                    saved = json.load(f)
                self.assertIs(saved['caps']['md5sum'], False)

                # Second invocation skips dead sh() call completely
                with contextlib.redirect_stdout(out2):
                    cam.cmd_md5('/setting/Backup.bin')
                self.assertEqual(len(sh_calls), 1)

            expected_line = f'{expected_digest}  /setting/Backup.bin  ({len(payload)}B, )'
            self.assertEqual(out1.getvalue().strip(), expected_line)
            self.assertEqual(out2.getvalue().strip(), expected_line)

    def test_md5sum_present_or_missing_target_does_not_disable_cap(self):
        with tempfile.TemporaryDirectory() as td:
            state_path = os.path.join(td, '.cam_state.json')
            buf = io.StringIO()
            with (
                mock.patch.object(cam, 'STATE_FILE', state_path),
                mock.patch.object(
                    cam,
                    'sh',
                    return_value=(0, '0123456789abcdef0123456789abcdef  /version.txt\n'),
                ) as sh_mock,
                mock.patch.object(cam, 'C') as c_mock,
                contextlib.redirect_stdout(buf),
            ):
                cam.cmd_md5('/version.txt')
            sh_mock.assert_called_once_with('md5sum /version.txt')
            c_mock.assert_not_called()
            self.assertEqual(
                buf.getvalue().strip(),
                '0123456789abcdef0123456789abcdef  /version.txt',
            )
            self.assertFalse(os.path.exists(state_path))

            # If md5sum exists on camera (exit 1, No such file), do not cache md5sum=False
            drv = _StreamingSenserDriver({'/missing.bin': (128, 0, b'')})
            conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))
            with (
                mock.patch.object(cam, 'STATE_FILE', state_path),
                mock.patch.object(
                    cam,
                    'sh',
                    return_value=(1, "md5sum: can't open '/missing.bin': No such file or directory\n"),
                ),
                mock.patch.object(cam, 'C', return_value=conn),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(SystemExit):
                    cam.cmd_md5('/missing.bin')
            self.assertFalse(os.path.exists(state_path))

    def test_md5_retry_resets_hash_and_fallbacks_work(self):
        block32k = bytes((i * 17 + 3) & 0xFF for i in range(32768))
        total_size = 256 * 1024  # 8 chunks of 32 KB
        expected_digest = hashlib.md5(block32k * 8).hexdigest()

        drv = _StreamingSenserDriver(
            {'/log/AccessLog.dat': (1, total_size, block32k)},
            fail_once_at_chunk=3,
        )
        conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))

        with tempfile.TemporaryDirectory() as td:
            state_path = os.path.join(td, '.cam_state.json')
            with open(state_path, 'w', encoding='utf-8') as f:
                json.dump({'caps': {'md5sum': False}}, f)

            buf = io.StringIO()
            with (
                mock.patch.object(cam, 'STATE_FILE', state_path),
                mock.patch.object(cam, 'C', return_value=conn),
                mock.patch.object(cam.time, 'sleep'),
                contextlib.redirect_stdout(buf),
            ):
                cam.cmd_md5('/log/AccessLog.dat')
            self.assertEqual(
                buf.getvalue().strip(),
                f'{expected_digest}  /log/AccessLog.dat  ({total_size}B, )',
            )

            # /tmp/jiritsu/* path uses read() (Jiritsu 0x40), not 0xff01
            jir_blob = b'tmmc jiritsu payload'
            no_ch_conn = types.SimpleNamespace(
                read_file=lambda p: (0, jir_blob),
                file_read=lambda p: (1, b'fallback_file_read'),
            )
            buf_jir = io.StringIO()
            buf_no_ch = io.StringIO()
            with (
                mock.patch.object(cam, 'STATE_FILE', state_path),
                mock.patch.object(cam, 'C', return_value=no_ch_conn),
            ):
                with contextlib.redirect_stdout(buf_jir):
                    cam.cmd_md5('/tmp/jiritsu/tmmc.jit')
                with contextlib.redirect_stdout(buf_no_ch):
                    cam.cmd_md5('/version.txt')
            self.assertEqual(
                buf_jir.getvalue().strip(),
                f'{hashlib.md5(jir_blob).hexdigest()}  /tmp/jiritsu/tmmc.jit  ({len(jir_blob)}B, )',
            )
            self.assertEqual(
                buf_no_ch.getvalue().strip(),
                f'{hashlib.md5(b"fallback_file_read").hexdigest()}  /version.txt  (18B, )',
            )

            # 2-arg-only sendSenserPacket mock rejecting oData keyword falls back cleanly
            class _TwoArgCh:
                def sendSenserPacket(self, pfunc, data):
                    return 1, b'two_arg_only_data'

            two_arg_conn = jiritsu_lib.Jiritsu(auth=None, ch=_TwoArgCh())
            buf_two = io.StringIO()
            with (
                mock.patch.object(cam, 'STATE_FILE', state_path),
                mock.patch.object(cam, 'C', return_value=two_arg_conn),
                contextlib.redirect_stdout(buf_two),
            ):
                cam.cmd_md5('/version.txt')
            self.assertEqual(
                buf_two.getvalue().strip(),
                f'{hashlib.md5(b"two_arg_only_data").hexdigest()}  /version.txt  (17B, )',
            )

    def test_md5_preserves_other_caps_and_supports_read_only_or_magicmock_patches(self):
        with tempfile.TemporaryDirectory() as td:
            state_path = os.path.join(td, '.cam_state.json')
            with open(state_path, 'w', encoding='utf-8') as f:
                json.dump({'caps': {'df': True}}, f)

            # Only cam.read and cam.sh are patched; cam.C is left unmocked (_conn is None)
            buf = io.StringIO()
            with (
                mock.patch.object(cam, '_conn', None),
                mock.patch.object(cam, 'STATE_FILE', state_path),
                mock.patch.object(cam, 'sh', return_value=(0, 'sh: md5sum: applet not found\n')),
                mock.patch.object(cam, 'read', return_value=(1, b'patched_read_only')),
                contextlib.redirect_stdout(buf),
            ):
                cam.cmd_md5('/setting/kemco.txt')

            with open(state_path, encoding='utf-8') as f:
                saved = json.load(f)
            self.assertEqual(saved['caps'], {'df': True, 'md5sum': False})
            self.assertEqual(
                buf.getvalue().strip(),
                f'{hashlib.md5(b"patched_read_only").hexdigest()}  /setting/kemco.txt  (17B, )',
            )

            # MagicMock C() with only file_read configured falls back cleanly
            mm_conn = mock.MagicMock()
            mm_conn.file_read.return_value = (1, b'magic_mock_payload')
            buf_mm = io.StringIO()
            with (
                mock.patch.object(cam, 'STATE_FILE', state_path),
                mock.patch.object(cam, 'C', return_value=mm_conn),
                contextlib.redirect_stdout(buf_mm),
            ):
                cam.cmd_md5('/setting/DmmConfig.bin')
            self.assertEqual(
                buf_mm.getvalue().strip(),
                f'{hashlib.md5(b"magic_mock_payload").hexdigest()}  /setting/DmmConfig.bin  (18B, )',
            )


class TestCmdLogStreaming(unittest.TestCase):
    def test_cmd_log_pull_streams_via_part_and_atomic_replace(self):
        blk_a = bytes((i * 29 + 11) & 0xFF for i in range(32768))
        blk_b = bytes((i * 43 + 5) & 0xFF for i in range(32768))
        size_a = 4 * 1024 * 1024  # 4 MB
        size_b = 1 * 1024 * 1024  # 1 MB
        drv = _StreamingSenserDriver(
            {
                '/log/AccessLog.dat': (1, size_a, blk_a),
                '/log/ThreadMonitor.bin': (1, size_b, blk_b),
            },
            fail_once_at_chunk=5,  # exercise mid-stream retry truncate/reset too!
        )
        conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))

        with tempfile.TemporaryDirectory() as td:
            replace_calls = []
            real_replace = os.replace

            def spy_replace(src, dst):
                self.assertTrue(src.endswith('.part'))
                self.assertTrue(os.path.isfile(src))
                replace_calls.append((os.path.basename(src), os.path.basename(dst)))
                return real_replace(src, dst)

            buf = io.StringIO()
            with (
                mock.patch.object(cam, 'EVIDENCE_DIR', td),
                mock.patch.object(cam, 'C', return_value=conn),
                mock.patch.object(cam, 'sh', return_value=(0, 'total 5120\n')),
                mock.patch.object(cam.time, 'sleep'),
                mock.patch.object(cam.os, 'replace', side_effect=spy_replace),
                contextlib.redirect_stdout(buf),
            ):
                tracemalloc.start()
                try:
                    tracemalloc.reset_peak()
                    cam.cmd_log(pull=True)
                    _, peak = tracemalloc.get_traced_memory()
                finally:
                    tracemalloc.stop()

            log_dir = os.path.join(td, 'log')
            self.assertEqual(
                replace_calls,
                [
                    ('AccessLog.dat.part', 'AccessLog.dat'),
                    ('ThreadMonitor.bin.part', 'ThreadMonitor.bin'),
                ],
            )
            self.assertFalse(os.path.exists(os.path.join(log_dir, 'AccessLog.dat.part')))
            self.assertFalse(os.path.exists(os.path.join(log_dir, 'ThreadMonitor.bin.part')))
            with open(os.path.join(log_dir, 'AccessLog.dat'), 'rb') as fa:
                data_a = fa.read()
            with open(os.path.join(log_dir, 'ThreadMonitor.bin'), 'rb') as fb:
                data_b = fb.read()
            self.assertEqual(len(data_a), size_a)
            self.assertEqual(len(data_b), size_b)
            self.assertEqual(hashlib.md5(data_a).hexdigest(), hashlib.md5(blk_a * 128).hexdigest())
            self.assertEqual(hashlib.md5(data_b).hexdigest(), hashlib.md5(blk_b * 32).hexdigest())
            self.assertLess(peak, 120 * 1024)
            out_lines = buf.getvalue().splitlines()
            self.assertIn(f'   /log/AccessLog.dat  {size_a}B', out_lines)
            self.assertIn(f'   /log/ThreadMonitor.bin  {size_b}B', out_lines)

    def test_cmd_log_pull_cleans_up_part_and_preserves_existing_on_failure(self):
        with tempfile.TemporaryDirectory() as td:
            log_dir = os.path.join(td, 'log')
            os.makedirs(log_dir, exist_ok=True)
            existing_path = os.path.join(log_dir, 'AccessLog.dat')
            with open(existing_path, 'wb') as f:
                f.write(b'PREVIOUS_GOOD_ACCESS_LOG')

            class _FailingMidStreamCh:
                def sendSenserPacket(self, pfunc, data, oData=None):
                    oData.write(b'PARTIAL_CORRUPT_CHUNK' * 200)
                    raise OSError('Fatal USB disconnect')

            fail_conn = types.SimpleNamespace(ch=_FailingMidStreamCh())
            with (
                mock.patch.object(cam, 'EVIDENCE_DIR', td),
                mock.patch.object(cam, 'C', return_value=fail_conn),
                mock.patch.object(cam, 'sh', return_value=(0, '')),
                mock.patch.object(cam.time, 'sleep'),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(OSError):
                    cam.cmd_log(pull=True)

            self.assertFalse(os.path.exists(os.path.join(log_dir, 'AccessLog.dat.part')))
            with open(existing_path, 'rb') as f:
                self.assertEqual(f.read(), b'PREVIOUS_GOOD_ACCESS_LOG')

            # Also verify non-1 status cleans .part and falls back cleanly on 2-arg mocks
            class _TwoArgCh:
                def sendSenserPacket(self, pfunc, data):
                    if b'AccessLog.dat' in data:
                        return 128, b''
                    return 1, b'THREAD_MONITOR_OK'

            two_conn = jiritsu_lib.Jiritsu(auth=None, ch=_TwoArgCh())
            buf = io.StringIO()
            with (
                mock.patch.object(cam, 'EVIDENCE_DIR', td),
                mock.patch.object(cam, 'C', return_value=two_conn),
                mock.patch.object(cam, 'sh', return_value=(0, '')),
                contextlib.redirect_stdout(buf),
            ):
                cam.cmd_log(pull=True)

            self.assertFalse(os.path.exists(os.path.join(log_dir, 'AccessLog.dat.part')))
            self.assertFalse(os.path.exists(os.path.join(log_dir, 'ThreadMonitor.bin.part')))
            with open(existing_path, 'rb') as f:
                self.assertEqual(f.read(), b'PREVIOUS_GOOD_ACCESS_LOG')
            with open(os.path.join(log_dir, 'ThreadMonitor.bin'), 'rb') as f:
                self.assertEqual(f.read(), b'THREAD_MONITOR_OK')
            self.assertIn('  /log/AccessLog.dat  resp=128', buf.getvalue())
            self.assertIn('   /log/ThreadMonitor.bin  17B', buf.getvalue())

            # Also verify read-only patch (cam.C unmocked, _conn is None) works atomically
            buf_ro = io.StringIO()
            with (
                mock.patch.object(cam, '_conn', None),
                mock.patch.object(cam, 'EVIDENCE_DIR', td),
                mock.patch.object(cam, 'sh', return_value=(0, '')),
                mock.patch.object(cam, 'read', return_value=(1, b'READ_ONLY_PATCH_OK')),
                contextlib.redirect_stdout(buf_ro),
            ):
                cam.cmd_log(pull=True)
            with open(existing_path, 'rb') as f:
                self.assertEqual(f.read(), b'READ_ONLY_PATCH_OK')


class TestCmdSlicePosixDd(unittest.TestCase):
    """End-to-end verification of cmd_slice against real POSIX /bin/sh + dd."""

    def _make_posix_rig(self, td, part_bytes, fail_read_resp=None):
        fs_root = os.path.join(td, 'camfs')
        dev_dir = os.path.join(fs_root, 'dev')
        tmp_jir = os.path.join(fs_root, 'tmp', 'jiritsu')
        log_dir = os.path.join(fs_root, 'log')
        os.makedirs(dev_dir, exist_ok=True)
        os.makedirs(tmp_jir, exist_ok=True)
        os.makedirs(log_dir, exist_ok=True)

        dev_file = os.path.join(dev_dir, 'nflasha4')
        with open(dev_file, 'wb') as f:
            f.write(part_bytes)

        sh_cmds = []
        deleted_jiritsu = []

        def translate_path(remote_path):
            rel = remote_path.lstrip('/')
            return os.path.join(fs_root, rel)

        def real_posix_sh(cmd, timeout=25.0):
            sh_cmds.append(cmd)
            mapped = (
                cmd.replace('/tmp/jiritsu', tmp_jir)
                .replace('/log/camtool', os.path.join(log_dir, 'camtool'))
                .replace('/dev/nflasha4', dev_file)
            )
            proc = subprocess.run(
                ['/bin/sh', '-c', mapped],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return proc.returncode, proc.stdout + proc.stderr

        def fake_read_file(remote_path):
            if fail_read_resp is not None:
                return fail_read_resp, b''
            local_p = translate_path(remote_path)
            if not os.path.isfile(local_p):
                return 0x10000006, b''
            with open(local_p, 'rb') as f:
                return 0, f.read()

        def fake_file_read(remote_path):
            if fail_read_resp is not None:
                return fail_read_resp, b''
            local_p = translate_path(remote_path)
            if not os.path.isfile(local_p):
                return 128, b''
            with open(local_p, 'rb') as f:
                return 1, f.read()

        def fake_delete_file(remote_path):
            deleted_jiritsu.append(remote_path)
            local_p = translate_path(remote_path)
            try:
                os.remove(local_p)
            except FileNotFoundError:
                pass
            return 0, b''

        conn = types.SimpleNamespace(
            read_file=fake_read_file,
            file_read=fake_file_read,
            delete_file=fake_delete_file,
        )
        return fs_root, sh_cmds, deleted_jiritsu, real_posix_sh, conn

    def test_aligned_unaligned_and_gt_4mb_fallback_with_real_sh_and_dd(self):
        # 5.5 MB deterministic image where every 4-byte word encodes its exact byte offset
        total_words = (11 * 512 * 1024) // 4  # 5.5 MB
        part_bytes = struct.pack(f'<{total_words}I', *range(total_words))

        with tempfile.TemporaryDirectory() as td:
            fs_root, sh_cmds, deleted_jiritsu, real_sh, conn = self._make_posix_rig(td, part_bytes)
            stage_host = os.path.join(fs_root, 'log', 'camtool')
            tmp_slice_host = os.path.join(fs_root, 'tmp', 'jiritsu', '_slice.bin')

            # 1) 64 KB-aligned slice <= 4 MB -> /tmp/jiritsu/_slice.bin, bs=65536, 1 sh() call, 0 NAND writes
            out_aligned = os.path.join(td, 'aligned.bin')
            buf1 = io.StringIO()
            with (
                mock.patch.object(cam, 'sh', side_effect=real_sh),
                mock.patch.object(cam, 'C', return_value=conn),
                contextlib.redirect_stdout(buf1),
            ):
                cam.cmd_slice('nflasha4', '0x20000', '0x30000', out_aligned)

            self.assertEqual(len(sh_cmds), 1)
            self.assertIn('of=/tmp/jiritsu/_slice.bin', sh_cmds[0])
            self.assertIn('bs=65536 skip=2 count=3', sh_cmds[0])
            self.assertFalse(os.path.exists(stage_host))
            self.assertFalse(os.path.exists(tmp_slice_host))
            self.assertEqual(deleted_jiritsu, ['/tmp/jiritsu/_slice.bin'])
            with open(out_aligned, 'rb') as f:
                got_aligned = f.read()
            expected_aligned = part_bytes[0x20000:0x20000 + 0x30000]
            self.assertEqual(got_aligned, expected_aligned)
            self.assertEqual(
                buf1.getvalue().strip(),
                f'/dev/nflasha4[0x20000:+{len(expected_aligned)}] -> {out_aligned}  md5={hashlib.md5(expected_aligned).hexdigest()}',
            )

            # 2) Unaligned offset & length <= 4 MB -> /tmp/jiritsu/_slice.bin, bs=512, 1 sh() call, exact sub-sector bytes
            sh_cmds.clear()
            deleted_jiritsu.clear()
            out_unaligned = os.path.join(td, 'unaligned.bin')
            with (
                mock.patch.object(cam, 'sh', side_effect=real_sh),
                mock.patch.object(cam, 'C', return_value=conn),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                cam.cmd_slice('/dev/nflasha4', '0x1ec13', '0x17ef', out_unaligned)

            self.assertEqual(len(sh_cmds), 1)
            self.assertIn('of=/tmp/jiritsu/_slice.bin', sh_cmds[0])
            self.assertIn('bs=512', sh_cmds[0])
            self.assertFalse(os.path.exists(stage_host))
            self.assertFalse(os.path.exists(tmp_slice_host))
            self.assertEqual(deleted_jiritsu, ['/tmp/jiritsu/_slice.bin'])
            with open(out_unaligned, 'rb') as f:
                self.assertEqual(f.read(), part_bytes[0x1EC13:0x1EC13 + 0x17EF])

            # 3) > 4 MB slice -> falls back to /log/camtool/slice.bin and deletes it in finally:
            sh_cmds.clear()
            deleted_jiritsu.clear()
            out_large = os.path.join(td, 'large_5mb.bin')
            len_5mb = 5 * 1024 * 1024
            with (
                mock.patch.object(cam, 'sh', side_effect=real_sh),
                mock.patch.object(cam, 'C', return_value=conn),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                cam.cmd_slice('nflasha4', 0x10000, len_5mb, out_large)

            self.assertEqual(len(sh_cmds), 2)  # 1 mkdir+dd + 1 rm -f cleanup
            self.assertIn('mkdir -p /log/camtool && dd if=/dev/nflasha4 of=/log/camtool/slice.bin bs=65536', sh_cmds[0])
            self.assertEqual(sh_cmds[1], 'rm -f /log/camtool/slice.bin')
            self.assertFalse(os.path.exists(os.path.join(stage_host, 'slice.bin')))
            self.assertEqual(deleted_jiritsu, [])
            with open(out_large, 'rb') as f:
                self.assertEqual(f.read(), part_bytes[0x10000:0x10000 + len_5mb])

            # 4) Exact 4 MB boundary stays in tmpfs, while 4 MB + unaligned lead spills to STAGE
            sh_cmds.clear()
            deleted_jiritsu.clear()
            out_4mb_exact = os.path.join(td, 'exact_4mb.bin')
            len_4mb = 4 * 1024 * 1024
            with (
                mock.patch.object(cam, 'sh', side_effect=real_sh),
                mock.patch.object(cam, 'C', return_value=conn),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                cam.cmd_slice('nflasha4', 0, len_4mb, out_4mb_exact)
            self.assertEqual(len(sh_cmds), 1)
            self.assertIn('of=/tmp/jiritsu/_slice.bin bs=65536 skip=0 count=64', sh_cmds[0])
            self.assertEqual(deleted_jiritsu, ['/tmp/jiritsu/_slice.bin'])
            with open(out_4mb_exact, 'rb') as f:
                self.assertEqual(f.read(), part_bytes[:len_4mb])

            sh_cmds.clear()
            deleted_jiritsu.clear()
            out_4mb_spill = os.path.join(td, 'spill_4mb.bin')
            with (
                mock.patch.object(cam, 'sh', side_effect=real_sh),
                mock.patch.object(cam, 'C', return_value=conn),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                cam.cmd_slice('nflasha4', 256, len_4mb, out_4mb_spill)
            self.assertEqual(len(sh_cmds), 2)
            self.assertIn('of=/log/camtool/slice.bin bs=512 skip=0 count=8193', sh_cmds[0])
            self.assertEqual(sh_cmds[1], 'rm -f /log/camtool/slice.bin')
            self.assertFalse(os.path.exists(os.path.join(stage_host, 'slice.bin')))
            with open(out_4mb_spill, 'rb') as f:
                self.assertEqual(f.read(), part_bytes[256:256 + len_4mb])

            # 5) Zero-length slice works cleanly and cleans up tmpfs file
            sh_cmds.clear()
            deleted_jiritsu.clear()
            out_zero = os.path.join(td, 'zero.bin')
            with (
                mock.patch.object(cam, 'sh', side_effect=real_sh),
                mock.patch.object(cam, 'C', return_value=conn),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                cam.cmd_slice('nflasha4', 123, 0, out_zero)
            self.assertEqual(len(sh_cmds), 1)
            self.assertEqual(deleted_jiritsu, ['/tmp/jiritsu/_slice.bin'])
            with open(out_zero, 'rb') as f:
                self.assertEqual(f.read(), b'')

    def test_cmd_slice_cleans_up_staged_file_on_read_failure(self):
        part_bytes = bytes(range(256)) * (20 * 1024)  # 5 MB
        with tempfile.TemporaryDirectory() as td:
            # Failure on <= 4 MB tmpfs slice
            fs_root, sh_cmds, deleted_jiritsu, real_sh, conn = self._make_posix_rig(
                td, part_bytes, fail_read_resp=128
            )
            tmp_slice_host = os.path.join(fs_root, 'tmp', 'jiritsu', '_slice.bin')
            stage_slice_host = os.path.join(fs_root, 'log', 'camtool', 'slice.bin')

            with (
                mock.patch.object(cam, 'sh', side_effect=real_sh),
                mock.patch.object(cam, 'C', return_value=conn),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(SystemExit):
                    cam.cmd_slice('nflasha4', 0, 4096, os.path.join(td, 'fail1.bin'))
            self.assertEqual(deleted_jiritsu, ['/tmp/jiritsu/_slice.bin'])
            self.assertFalse(os.path.exists(tmp_slice_host))

            # Failure on > 4 MB /log/camtool slice
            with (
                mock.patch.object(cam, 'sh', side_effect=real_sh),
                mock.patch.object(cam, 'C', return_value=conn),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(SystemExit):
                    cam.cmd_slice('nflasha4', 0, 4 * 1024 * 1024 + 4096, os.path.join(td, 'fail2.bin'))
            self.assertFalse(os.path.exists(stage_slice_host))


class TestCmdSettingFastDiff(unittest.TestCase):
    def _run_cmd_setting_backup(self, td, bin_bytes, bak_bytes):
        files = {
            '/setting/Backup.bin': (1, bin_bytes),
            '/setting/Backup.bak': (1, bak_bytes),
            '/setting/DmmConfig.bin': (1, b'dmm'),
            '/setting/kemco.txt': (1, b'kemco'),
            '/setting/ulogio.bin': (1, b'ulog'),
        }
        buf = io.StringIO()
        with (
            mock.patch.object(cam, 'EVIDENCE_DIR', td),
            mock.patch.object(cam.time, 'strftime', return_value='20261225_140000'),
            mock.patch.object(cam, 'read', side_effect=lambda p: files.get(p, (128, b''))),
            contextlib.redirect_stdout(buf),
        ):
            cam.cmd_setting(['--backup'])
        text = buf.getvalue()
        # Extract the trailing diff summary block after the blank line
        return text.split('\n\n', 1)[1]

    def test_500kb_diff_exact_output_parity_across_cases(self):
        size = 500 * 1024
        base = bytes((i * 37 + 13) & 0xFF for i in range(size))

        # 1. Identical 500 KB
        sparse = bytearray(base)
        for pos in (0x120, 0x121, 0x122, 0x1000, 0x3A5F0, 0x7CF01):
            sparse[pos] ^= 0xA5
        first_only = bytearray(base)
        first_only[0] ^= 0x01
        boundary_4k = bytearray(base)
        boundary_4k[4095] ^= 0x80
        boundary_4k[4096] ^= 0x01
        last_only = bytearray(base)
        last_only[-1] ^= 0xFF
        dense = bytes(b ^ 0x5A for b in base)
        shorter = base[:-16]

        cases = [
            ('identical', base, bytes(base)),
            ('sparse', base, bytes(sparse)),
            ('first_byte', base, bytes(first_only)),
            ('chunk_boundary_4095_4096', base, bytes(boundary_4k)),
            ('last_byte', base, bytes(last_only)),
            ('dense_all_bytes', base, dense),
            ('length_mismatch', base, shorter),
            ('empty', b'', b''),
        ]

        with tempfile.TemporaryDirectory() as td:
            for idx, (label, a, b) in enumerate(cases):
                sub_td = os.path.join(td, f'case_{idx}_{label}')
                got = self._run_cmd_setting_backup(sub_td, a, b)
                expected = _stock_setting_diff_lines(a, b)
                self.assertEqual(got, expected, f'Output mismatch on case {label}')

        # Non-backup mode runs ls -l /setting
        with (
            mock.patch.object(cam, 'sh', return_value=(0, 'Backup.bin\n')) as sh_mock,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cam.cmd_setting([])
        sh_mock.assert_called_once_with('ls -l /setting', timeout=40.0)


class TestCmdSdSingleRoundTrip(unittest.TestCase):
    def test_cmd_sd_output_parity_and_single_sh_call(self):
        part_with_mmc = (
            'major minor  #blocks  name\n'
            ' 179        0   31166976 mmca10\n'
            ' 179        1   31150592 mmca10p1\n'
        )
        part_without_mmc = (
            'major minor  #blocks  name\n'
            '  31        0       8128 nflasha1\n'
        )
        mounts_with_mmc = (
            '/dev/root / ext2 ro,relatime 0 0\n'
            '/dev/mmca10p1 /tmp/sd vfat rw,relatime 0 0\n'
        )
        mounts_without_mmc = '/dev/root / ext2 ro,relatime 0 0\n'

        for label, parts_txt, mounts_txt in [
            ('mounted', part_with_mmc, mounts_with_mmc),
            ('unmounted', part_with_mmc, mounts_without_mmc),
            ('no_mmc', part_without_mmc, mounts_without_mmc),
        ]:
            ref_calls = []

            def ref_sh(cmd, _p=parts_txt, _m=mounts_txt):
                ref_calls.append(cmd)
                if 'partitions' in cmd and 'mounts' not in cmd:
                    return 0, _p
                return 0, _m

            expected = _stock_cmd_sd_reference(ref_sh)

            new_calls = []

            def combined_sh(cmd, timeout=25.0, _p=parts_txt, _m=mounts_txt):
                new_calls.append(cmd)
                if '__CAM_MOUNTS__' in cmd:
                    return 0, f'{_p}__CAM_MOUNTS__\n{_m}'
                if 'partitions' in cmd:
                    return 0, _p
                return 0, _m

            buf = io.StringIO()
            with (
                mock.patch.object(cam, 'sh', side_effect=combined_sh),
                contextlib.redirect_stdout(buf),
            ):
                cam.cmd_sd()

            self.assertEqual(buf.getvalue(), expected, f'Output mismatch on {label}')
            self.assertEqual(len(new_calls), 1, f'Expected 1 sh() call on {label}, got {len(new_calls)}')
            if label != 'no_mmc':
                self.assertEqual(len(ref_calls), 2)


class TestBenchmarkSmoke(unittest.TestCase):
    def test_interleaved_benchmark_smoke(self):
        results = run_benchmarks(rounds=3, md5_size_mb=4)
        self.assertIn('md5_peak_branch_b', results)
        self.assertLess(results['md5_peak_branch_b'], 100 * 1024)
        self.assertGreater(results['setting_sparse_speedup'], 10.0)


def _fmt_stats(samples_ms):
    med = statistics.median(samples_ms)
    lo = min(samples_ms)
    hi = max(samples_ms)
    return med, f'{med:.3f} ms [{lo:.3f}–{hi:.3f}]'


def run_benchmarks(rounds=9, md5_size_mb=64):
    """Run 1:1 interleaved baseline vs branch benchmarks (MEASURED + SIMULATED)."""
    # 1) Peak heap & host time on streaming cmd_md5 (64 MB default)
    md5_bytes = md5_size_mb * 1024 * 1024
    blk32k = bytes((i * 73 + 19) & 0xFF for i in range(32768))

    def run_stock_md5_once():
        drv = _StreamingSenserDriver({'/dev/nflasha23': (1, md5_bytes, blk32k)})
        conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))
        resp, d = conn.file_read('/dev/nflasha23')
        assert resp == 1
        return cam.md5(d)

    def run_branch_md5_once(state_path):
        drv = _StreamingSenserDriver({'/dev/nflasha23': (1, md5_bytes, blk32k)})
        conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))
        with (
            mock.patch.object(cam, 'STATE_FILE', state_path),
            mock.patch.object(cam, 'C', return_value=conn),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cam.cmd_md5('/dev/nflasha23')

    with tempfile.TemporaryDirectory() as td:
        st_path = os.path.join(td, '.cam_state.json')
        with open(st_path, 'w', encoding='utf-8') as f:
            json.dump({'caps': {'md5sum': False}}, f)

        # Warmup
        run_stock_md5_once()
        run_branch_md5_once(st_path)

        tracemalloc.start()
        tracemalloc.reset_peak()
        run_stock_md5_once()
        _, stock_md5_peak = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        run_branch_md5_once(st_path)
        _, branch_md5_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        stock_md5_ms = []
        branch_md5_ms = []
        for r in range(min(rounds, 5)):
            if r % 2 == 0:
                t0 = time.perf_counter()
                run_stock_md5_once()
                stock_md5_ms.append((time.perf_counter() - t0) * 1000.0)
                t0 = time.perf_counter()
                run_branch_md5_once(st_path)
                branch_md5_ms.append((time.perf_counter() - t0) * 1000.0)
            else:
                t0 = time.perf_counter()
                run_branch_md5_once(st_path)
                branch_md5_ms.append((time.perf_counter() - t0) * 1000.0)
                t0 = time.perf_counter()
                run_stock_md5_once()
                stock_md5_ms.append((time.perf_counter() - t0) * 1000.0)

    # 2) cmd_setting 500 KB diff benchmarks (identical, sparse, dense)
    n500k = 500 * 1024
    set_a = bytes((i * 31 + 7) & 0xFF for i in range(n500k))
    set_same = bytes(set_a)
    set_sparse_ba = bytearray(set_a)
    for off in (0x120, 0x121, 0x122, 0x123, 0x18400, 0x7A110, 0x7A111):
        set_sparse_ba[off] ^= 0x55
    set_sparse = bytes(set_sparse_ba)
    set_dense = bytes(b ^ 0xFF for b in set_a)

    def stock_diff_kernel(x, y):
        diffs = [i for i in range(len(x)) if x[i] != y[i]]
        return len(diffs), (diffs[0] if diffs else -1), (diffs[-1] if diffs else -1)

    def branch_diff_kernel(x, y):
        if x == y:
            return 0, -1, -1
        n = len(x)
        mvx, mvy = memoryview(x), memoryview(y)
        diff_count, first_idx, last_end, last_xor = 0, -1, -1, 0
        for base in range(0, n, 4096):
            end = base + 4096 if base + 4096 < n else n
            if x[base:end] == y[base:end]:
                continue
            m = end - base
            xr = int.from_bytes(mvx[base:end], 'big') ^ int.from_bytes(mvy[base:end], 'big')
            if first_idx < 0:
                first_idx = base + m - ((xr.bit_length() + 7) >> 3)
            last_end, last_xor = end, xr
            diff_count += m - xr.to_bytes(m, 'big').count(0)
        last_idx = last_end - 1 - ((((last_xor & -last_xor).bit_length()) - 1) >> 3)
        return diff_count, first_idx, last_idx

    setting_stats = {}
    for label, y_buf in [('identical', set_same), ('sparse', set_sparse), ('dense', set_dense)]:
        assert stock_diff_kernel(set_a, y_buf) == branch_diff_kernel(set_a, y_buf)
        s_times, b_times = [], []
        for r in range(rounds):
            if r % 2 == 0:
                t0 = time.perf_counter()
                for _ in range(10):
                    stock_diff_kernel(set_a, y_buf)
                s_times.append((time.perf_counter() - t0) * 100.0)
                t0 = time.perf_counter()
                for _ in range(10):
                    branch_diff_kernel(set_a, y_buf)
                b_times.append((time.perf_counter() - t0) * 100.0)
            else:
                t0 = time.perf_counter()
                for _ in range(10):
                    branch_diff_kernel(set_a, y_buf)
                b_times.append((time.perf_counter() - t0) * 100.0)
                t0 = time.perf_counter()
                for _ in range(10):
                    stock_diff_kernel(set_a, y_buf)
                s_times.append((time.perf_counter() - t0) * 100.0)
        setting_stats[label] = (_fmt_stats(s_times), _fmt_stats(b_times))

    # 3) Real POSIX /bin/dd bs=512 vs bs=65536 on 4 MB aligned slice
    dd_512_ms, dd_64k_ms = [], []
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, 'part.bin')
        dst512 = os.path.join(td, 'out512.bin')
        dst64k = os.path.join(td, 'out64k.bin')
        with open(src, 'wb') as f:
            f.write(blk32k * 160)  # 5 MB
        # Warmup
        subprocess.run(['/bin/sh', '-c', f'dd if="{src}" of="{dst512}" bs=512 skip=0 count=8192 2>/dev/null'], check=True)
        subprocess.run(['/bin/sh', '-c', f'dd if="{src}" of="{dst64k}" bs=65536 skip=0 count=64 2>/dev/null'], check=True)
        for r in range(rounds):
            if r % 2 == 0:
                t0 = time.perf_counter()
                subprocess.run(['/bin/sh', '-c', f'dd if="{src}" of="{dst512}" bs=512 skip=0 count=8192 2>/dev/null'], check=True)
                dd_512_ms.append((time.perf_counter() - t0) * 1000.0)
                t0 = time.perf_counter()
                subprocess.run(['/bin/sh', '-c', f'dd if="{src}" of="{dst64k}" bs=65536 skip=0 count=64 2>/dev/null'], check=True)
                dd_64k_ms.append((time.perf_counter() - t0) * 1000.0)
            else:
                t0 = time.perf_counter()
                subprocess.run(['/bin/sh', '-c', f'dd if="{src}" of="{dst64k}" bs=65536 skip=0 count=64 2>/dev/null'], check=True)
                dd_64k_ms.append((time.perf_counter() - t0) * 1000.0)
                t0 = time.perf_counter()
                subprocess.run(['/bin/sh', '-c', f'dd if="{src}" of="{dst512}" bs=512 skip=0 count=8192 2>/dev/null'], check=True)
                dd_512_ms.append((time.perf_counter() - t0) * 1000.0)

    # 4) Streaming cmd_log --pull peak heap (32 MB AccessLog.dat + 16 MB ThreadMonitor.bin)
    log_a_bytes = (md5_size_mb // 2) * 1024 * 1024
    log_b_bytes = (md5_size_mb // 4) * 1024 * 1024
    with tempfile.TemporaryDirectory() as td:
        def run_stock_log_once(ev_dir):
            drv = _StreamingSenserDriver({
                '/log/AccessLog.dat': (1, log_a_bytes, blk32k),
                '/log/ThreadMonitor.bin': (1, log_b_bytes, blk32k),
            })
            conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))
            od = os.path.join(ev_dir, 'log')
            os.makedirs(od, exist_ok=True)
            for nm in ('AccessLog.dat', 'ThreadMonitor.bin'):
                resp, d = conn.file_read(f'/log/{nm}')
                assert resp == 1
                with open(os.path.join(od, nm), 'wb') as fh:
                    fh.write(d)

        def run_branch_log_once(ev_dir):
            drv = _StreamingSenserDriver({
                '/log/AccessLog.dat': (1, log_a_bytes, blk32k),
                '/log/ThreadMonitor.bin': (1, log_b_bytes, blk32k),
            })
            conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))
            with (
                mock.patch.object(cam, 'EVIDENCE_DIR', ev_dir),
                mock.patch.object(cam, 'C', return_value=conn),
                mock.patch.object(cam, 'sh', return_value=(0, '')),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                cam.cmd_log(pull=True)

        tracemalloc.start()
        tracemalloc.reset_peak()
        run_stock_log_once(os.path.join(td, 'stock'))
        _, stock_log_peak = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        run_branch_log_once(os.path.join(td, 'branch'))
        _, branch_log_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()

    # 5) Apples-to-apples small-file honest ~1.0x cases:
    #    (a) 64 B /version.txt cmd_md5 (caps['md5sum']=False already cached)
    #    (b) 4 KB cmd_log --pull (.part + os.replace vs direct write)
    small_stock_ms, small_branch_ms = [], []
    small_log_stock_ms, small_log_branch_ms = [], []
    with tempfile.TemporaryDirectory() as td:
        st_path = os.path.join(td, '.cam_state.json')
        with open(st_path, 'w', encoding='utf-8') as f:
            json.dump({'caps': {'md5sum': False}}, f)
        ver_bytes = b'2.03.00\n' * 8  # 64 B
        log4k = b'L' * 4096

        def stock_cmd_md5_small():
            caps = cam._load_state().get('caps') or {}
            if caps.get('md5sum', True):
                cam.sh('md5sum /version.txt')
            resp, d = cam.read('/version.txt')
            assert resp == 1
            print(f'{cam.md5(d)}  /version.txt  ({len(d)}B, )')

        def stock_cmd_log_small(outdir):
            cam._sh('ls -l /log')
            os.makedirs(outdir, exist_ok=True)
            for nm in ('AccessLog.dat', 'ThreadMonitor.bin'):
                resp, d = cam.read(f'/log/{nm}')
                if resp == 1:
                    with open(os.path.join(outdir, nm), 'wb') as fh:
                        fh.write(d)
                    print(f'   /log/{nm}  {len(d)}B')

        for r in range(rounds):
            with (
                mock.patch.object(cam, 'STATE_FILE', st_path),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                if r % 2 == 0:
                    t0 = time.perf_counter()
                    for _ in range(40):
                        drv = _StreamingSenserDriver({'/version.txt': (1, len(ver_bytes), ver_bytes)})
                        cam._conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))
                        stock_cmd_md5_small()
                    small_stock_ms.append((time.perf_counter() - t0) * 25.0)
                    t0 = time.perf_counter()
                    for _ in range(40):
                        drv = _StreamingSenserDriver({'/version.txt': (1, len(ver_bytes), ver_bytes)})
                        cam._conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))
                        cam.cmd_md5('/version.txt')
                    small_branch_ms.append((time.perf_counter() - t0) * 25.0)
                else:
                    t0 = time.perf_counter()
                    for _ in range(40):
                        drv = _StreamingSenserDriver({'/version.txt': (1, len(ver_bytes), ver_bytes)})
                        cam._conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))
                        cam.cmd_md5('/version.txt')
                    small_branch_ms.append((time.perf_counter() - t0) * 25.0)
                    t0 = time.perf_counter()
                    for _ in range(40):
                        drv = _StreamingSenserDriver({'/version.txt': (1, len(ver_bytes), ver_bytes)})
                        cam._conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))
                        stock_cmd_md5_small()
                    small_stock_ms.append((time.perf_counter() - t0) * 25.0)
            cam._conn = None

            ev_s = os.path.join(td, f'ev_s_{r}')
            ev_b = os.path.join(td, f'ev_b_{r}')
            with (
                mock.patch.object(cam, 'sh', return_value=(0, '')),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                if r % 2 == 0:
                    t0 = time.perf_counter()
                    for _ in range(20):
                        drv = _StreamingSenserDriver({
                            '/log/AccessLog.dat': (1, len(log4k), log4k),
                            '/log/ThreadMonitor.bin': (1, len(log4k), log4k),
                        })
                        cam._conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))
                        stock_cmd_log_small(os.path.join(ev_s, 'log'))
                    small_log_stock_ms.append((time.perf_counter() - t0) * 50.0)
                    t0 = time.perf_counter()
                    with mock.patch.object(cam, 'EVIDENCE_DIR', ev_b):
                        for _ in range(20):
                            drv = _StreamingSenserDriver({
                                '/log/AccessLog.dat': (1, len(log4k), log4k),
                                '/log/ThreadMonitor.bin': (1, len(log4k), log4k),
                            })
                            cam._conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))
                            cam.cmd_log(pull=True)
                    small_log_branch_ms.append((time.perf_counter() - t0) * 50.0)
                else:
                    t0 = time.perf_counter()
                    with mock.patch.object(cam, 'EVIDENCE_DIR', ev_b):
                        for _ in range(20):
                            drv = _StreamingSenserDriver({
                                '/log/AccessLog.dat': (1, len(log4k), log4k),
                                '/log/ThreadMonitor.bin': (1, len(log4k), log4k),
                            })
                            cam._conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))
                            cam.cmd_log(pull=True)
                    small_log_branch_ms.append((time.perf_counter() - t0) * 50.0)
                    t0 = time.perf_counter()
                    for _ in range(20):
                        drv = _StreamingSenserDriver({
                            '/log/AccessLog.dat': (1, len(log4k), log4k),
                            '/log/ThreadMonitor.bin': (1, len(log4k), log4k),
                        })
                        cam._conn = jiritsu_lib.Jiritsu(auth=None, ch=SonySenserDevice(drv))
                        stock_cmd_log_small(os.path.join(ev_s, 'log'))
                    small_log_stock_ms.append((time.perf_counter() - t0) * 50.0)
            cam._conn = None

    return {
        'md5_size_mb': md5_size_mb,
        'md5_peak_stock_b': stock_md5_peak,
        'md5_peak_branch_b': branch_md5_peak,
        'md5_time_stock': _fmt_stats(stock_md5_ms),
        'md5_time_branch': _fmt_stats(branch_md5_ms),
        'log_peak_stock_b': stock_log_peak,
        'log_peak_branch_b': branch_log_peak,
        'setting_identical': setting_stats['identical'],
        'setting_sparse': setting_stats['sparse'],
        'setting_dense': setting_stats['dense'],
        'setting_sparse_speedup': setting_stats['sparse'][0][0] / max(setting_stats['sparse'][1][0], 1e-9),
        'dd_512': _fmt_stats(dd_512_ms),
        'dd_64k': _fmt_stats(dd_64k_ms),
        'small_md5_stock': _fmt_stats(small_stock_ms),
        'small_md5_branch': _fmt_stats(small_branch_ms),
        'small_log_stock': _fmt_stats(small_log_stock_ms),
        'small_log_branch': _fmt_stats(small_log_branch_ms),
    }


if __name__ == '__main__':
    if '--bench' in sys.argv:
        sys.argv.remove('--bench')
        res = run_benchmarks(rounds=9, md5_size_mb=64)
        print(json.dumps(res, indent=2))
        sys.exit(0)
    unittest.main()
