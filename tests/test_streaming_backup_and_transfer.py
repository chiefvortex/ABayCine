#!/usr/bin/env python3
"""Unit tests for streaming NAND backup, USB buffer reuse, and tar transfers.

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

from array import array  # noqa: E402
import contextlib  # noqa: E402
import hashlib  # noqa: E402
import io  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import struct  # noqa: E402
import subprocess  # noqa: E402
import tarfile  # noqa: E402
import tempfile  # noqa: E402
import tracemalloc  # noqa: E402
import unittest  # noqa: E402
from unittest import mock  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR_DIR = os.path.join(REPO_ROOT, 'vendor')
os.environ.setdefault('PMCA_ROOT', VENDOR_DIR)
if VENDOR_DIR not in sys.path:
    sys.path.insert(0, VENDOR_DIR)

import usb.core  # noqa: E402
import jiritsu_lib  # noqa: E402
import cam  # noqa: E402
from pmca.usb.driver.generic import GenericUsbDriver, GenericUsbException  # noqa: E402
from pmca.usb.driver.generic.libusb import UsbBackend  # noqa: E402
from pmca.usb.sony import SonySenserDevice  # noqa: E402


class _FakeEndpoint:
    def __init__(self, address, attributes=0x02):
        self.bEndpointAddress = address
        self.bmAttributes = attributes


class _FakeStreamingPyUsbDevice:
    """Simulates a Sony 0x0336 Senser bulk USB device on the wire without
    allocating the full NAND image in memory.
    """

    SENSER_MAX = 0x100000
    SENSER_MIN = 0x200

    def __init__(self, total_size, resp=1, fail_at_read=None):
        self.idVendor = 0x054C
        self.idProduct = 0x0336
        self.default_timeout = 5000
        self.total_size = total_size
        self.resp = resp
        self.fail_at_read = fail_at_read
        self._fail_triggered = False

        # Base 32 KB non-trivial pattern template; first 8 bytes get stamped
        # with the stream offset so every chunk across hundreds of MB is unique.
        base = bytearray((i * 73 + 19) & 0xFF for i in range(0x8000))
        self._template = base
        self._mv_template = memoryview(base)
        self._queue = []
        self._stream_pos = 0
        self._frame_rem = 0
        self._pfunc = 0
        self._seq = 1
        self._need_zlp = False
        self._need_header = False
        self.read_calls = 0

    def get_active_configuration(self):
        return {
            (0, 0): [
                _FakeEndpoint(0x81, 0x02),  # bulk IN (ep 0 -> 0x81)
                _FakeEndpoint(0x02, 0x02),  # bulk OUT
            ]
        }

    def is_kernel_driver_active(self, _iface):
        return False

    def write(self, _ep, data):
        hdr = bytes(data[:12])
        _size, pfunc, seq, _ver, _micon, _off, _resp = struct.unpack('<IHHBBBB', hdr)
        self._pfunc = pfunc
        self._seq = seq
        self._stream_pos = 0
        self._frame_rem = 0
        self._need_zlp = False
        self._need_header = True
        return len(data)

    def _fill_chunk(self, target_mv, offset, n):
        pos = 0
        while pos < n:
            step = min(0x8000, n - pos)
            target_mv[pos:pos + step] = self._mv_template[:step]
            if step >= 8:
                struct.pack_into('<Q', target_mv, pos, offset + pos)
            else:
                stamp = struct.pack('<Q', offset + pos)
                target_mv[pos:pos + step] = stamp[:step]
            pos += step

    def expected_md5_and_sample(self, collect_bytes=False):
        h = hashlib.md5()
        out = bytearray() if collect_bytes else None
        buf = bytearray(0x8000)
        mv = memoryview(buf)
        off = 0
        while off < self.total_size:
            step = min(0x8000, self.total_size - off)
            self._fill_chunk(mv[:step], off, step)
            h.update(mv[:step])
            if out is not None:
                out.extend(mv[:step])
            off += step
        mv.release()
        return h.hexdigest(), (bytes(out) if out is not None else b'')

    def read(self, _ep, buf, _timeout=None):
        self.read_calls += 1
        if (
            self.fail_at_read is not None
            and not self._fail_triggered
            and self.read_calls >= self.fail_at_read
        ):
            self._fail_triggered = True
            raise usb.core.USBError('Simulated mid-stream USB bulk drop')

        length = len(buf)
        mv = memoryview(buf)
        try:
            if self._need_zlp:
                self._need_zlp = False
                if self._frame_rem == 0 and self._stream_pos < self.total_size:
                    self._need_header = True
                return 0

            if self._need_header:
                self._need_header = False
                rem_total = self.total_size - self._stream_pos
                self._frame_rem = min(rem_total, self.SENSER_MAX)
                hdr = struct.pack(
                    '<IHHBBBB',
                    rem_total,
                    self._pfunc,
                    self._seq,
                    0,
                    0,
                    0,
                    self.resp,
                )
                mv[:12] = hdr
                return 12

            if self._frame_rem > 0:
                n = min(length, self._frame_rem, 0x8000)
                self._fill_chunk(mv[:n], self._stream_pos, n)
                self._stream_pos += n
                self._frame_rem -= n
                if (n & (self.SENSER_MIN - 1)) == 0:
                    self._need_zlp = True
                elif self._frame_rem == 0 and self._stream_pos < self.total_size:
                    self._need_header = True
                return n

            return 0
        finally:
            mv.release()


def _baseline_dmesg_lines(full_out, n=60, pattern=None):
    lines = full_out.rstrip('\n').split('\n')
    out_buf = io.StringIO()
    if pattern:
        lines = [l for l in lines if pattern.lower() in l.lower()]
        out_buf.write(f' "{pattern}" {len(lines)} \n')
    for line in lines[-n:]:
        out_buf.write(line + '\n')
    return out_buf.getvalue()


class TestUsbHardBlock(unittest.TestCase):
    def test_real_usb_is_hard_blocked(self):
        with self.assertRaisesRegex(RuntimeError, 'REAL USB BLOCKED'):
            usb.core.find(find_all=True)
        with self.assertRaisesRegex(RuntimeError, 'REAL USB BLOCKED'):
            usb.backend.libusb1.get_backend()
        with self.assertRaisesRegex(RuntimeError, 'REAL USB BLOCKED'):
            sys.modules['libusb_package'].find_library()
        with self.assertRaisesRegex(RuntimeError, 'REAL USB BLOCKED'):
            jiritsu_lib.find(0x0336)


class TestUsbBackendReadBufferReuse(unittest.TestCase):
    def test_buffer_reuse_and_int_return(self):
        seen_buffers = []

        class _Dev:
            default_timeout = 5000

            def read(self, ep, buf, timeout=None):
                seen_buffers.append((ep, buf, timeout))
                if len(buf) >= 5:
                    buf[:5] = array('B', b'hello')
                    return 5
                return 0

        backend = UsbBackend(_Dev())
        r1 = backend.read(0x81, 32768, timeout=1200)
        r2 = backend.read(0x81, 32768, timeout=1200)
        r_zlp = backend.read(0x81, 4, timeout=1200)

        self.assertEqual(r1, b'hello')
        self.assertEqual(r2, b'hello')
        self.assertEqual(r_zlp, b'')
        self.assertIsInstance(seen_buffers[0][1], array)
        self.assertIs(seen_buffers[0][1], seen_buffers[1][1])
        self.assertIsNot(seen_buffers[0][1], seen_buffers[2][1])

    def test_tobytes_and_bytes_return(self):
        class _ArrayReturningDev:
            default_timeout = 5000

            def read(self, _ep, _buf, _timeout=None):
                return array('B', b'array-payload')

        class _BytesReturningDev:
            default_timeout = 5000

            def read(self, _ep, _buf, _timeout=None):
                return b'bytes-payload'

        self.assertEqual(UsbBackend(_ArrayReturningDev()).read(0x81, 64), b'array-payload')
        self.assertEqual(UsbBackend(_BytesReturningDev()).read(0x81, 64), b'bytes-payload')

    def test_type_error_fallback_to_int_length(self):
        calls = []

        class _IntOnlyDev:
            default_timeout = 5000

            def read(self, ep, size_or_buf, timeout=None):
                calls.append(type(size_or_buf))
                if not isinstance(size_or_buf, int):
                    raise TypeError('mock expects integer length')
                return array('B', b'X' * size_or_buf)

        backend = UsbBackend(_IntOnlyDev())
        out = backend.read(0x81, 16, timeout=500)
        self.assertEqual(out, b'X' * 16)
        self.assertEqual(calls, [array, int])
        # Subsequent call goes directly to int path without repeating TypeError
        out2 = backend.read(0x81, 8, timeout=500)
        self.assertEqual(out2, b'X' * 8)
        self.assertEqual(calls, [array, int, int])

    def test_stateful_int_annotated_mock_and_magicmock_device(self):
        class _AnnotatedQueueDev:
            default_timeout = 5000

            def __init__(self):
                self._q = [b'FIRST_PACKET', b'SECOND']

            def read(self, ep: int, length: int, timeout=None):
                chunk = self._q.pop(0)
                if len(chunk) > length:
                    self._q.insert(0, chunk[length:])
                    chunk = chunk[:length]
                return array('B', chunk)

        be = UsbBackend(_AnnotatedQueueDev())
        self.assertEqual(be.read(0x81, 5), b'FIRST')
        self.assertEqual(be.read(0x81, 32), b'_PACKET')
        self.assertEqual(be.read(0x81, 32), b'SECOND')

        mm_dev = mock.MagicMock()
        mm_dev.read.return_value = 0
        self.assertEqual(UsbBackend(mm_dev).read(0x81, 64), b'')

    def test_usb_error_raises_generic_usb_exception(self):
        class _FailingDev:
            default_timeout = 5000

            def read(self, _ep, _buf, _timeout=None):
                raise usb.core.USBError('endpoint stalled')

        backend = UsbBackend(_FailingDev())
        with self.assertRaises(GenericUsbException):
            backend.read(0x81, 512)

    def test_buffer_cache_bounds_growth(self):
        class _ZeroDev:
            default_timeout = 5000

            def read(self, _ep, _buf, _timeout=None):
                return 0

        backend = UsbBackend(_ZeroDev())
        for length in range(1, 25):
            self.assertEqual(backend.read(0x81, length), b'')
        self.assertLessEqual(len(backend._read_bufs), 16)


class TestJiritsuStreamingAndRetry(unittest.TestCase):
    def test_pkt_backward_compat_without_odata_kwarg(self):
        class _LegacyCh:
            def sendSenserPacket(self, pfunc, data):
                return 1, struct.pack('<H', pfunc) + data

        j = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=_LegacyCh())
        resp, out = j.file_read('/version.txt')
        self.assertEqual(resp, 1)
        self.assertTrue(out.endswith(b'/version.txt\x00\x00\x00\x00'))

    def test_mem_dump_and_file_read_stream_to_bytesio_with_retry_reset(self):
        attempts = {'count': 0}

        class _FlakyCh:
            def sendSenserPacket(self, _pfunc, _data, oData=None):
                attempts['count'] += 1
                if attempts['count'] == 1:
                    oData.write(b'PARTIAL_PREFIX_SHOULD_VANISH')
                    raise GenericUsbException('transient bulk stall')
                oData.write(b'CLEAN_CHUNK_1_')
                oData.write(b'CLEAN_CHUNK_2')
                return 1, None

        j = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=_FlakyCh())
        bio = io.BytesIO()
        with mock.patch.object(jiritsu_lib.time, 'sleep'):
            resp, out = j.mem_dump(0x80000000, 0x1000, oData=bio)
        self.assertEqual(resp, 1)
        self.assertEqual(out, b'')
        self.assertEqual(bio.getvalue(), b'CLEAN_CHUNK_1_CLEAN_CHUNK_2')


class TestStreamingBackupAndGet(unittest.TestCase):
    def _make_jiritsu_over_fake_usb(self, fake_usb):
        backend = UsbBackend(fake_usb)
        driver = GenericUsbDriver(backend)
        senser = SonySenserDevice(driver)
        return jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=senser)

    def test_tracemalloc_peak_heap_under_256kb_on_146mb_nand_backup(self):
        # nflasha16 is 146,800,640 B (140 MiB, > 128 MB)
        part_name = 'nflasha16'
        part_size = cam.PARTS[part_name][0]
        self.assertGreater(part_size, 128 * 1024 * 1024)

        fake_usb = _FakeStreamingPyUsbDevice(total_size=part_size, resp=1)
        expected_md5, _ = fake_usb.expected_md5_and_sample(collect_bytes=False)
        j = self._make_jiritsu_over_fake_usb(fake_usb)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, f'{part_name}.bin')
            part_path = f'{out_path}.part'
            stdout = io.StringIO()

            with mock.patch.object(cam, 'BACKUP_DIR', tmpdir), \
                    mock.patch.object(cam, '_conn', j), \
                    contextlib.redirect_stdout(stdout):
                tracemalloc.start()
                try:
                    tracemalloc.reset_peak()
                    cam.cmd_backup([part_name])
                    _cur, peak_bytes = tracemalloc.get_traced_memory()
                finally:
                    tracemalloc.stop()

            self.assertLess(
                peak_bytes,
                256 * 1024,
                f'Expected peak heap < 256 KB, got {peak_bytes / 1024:.1f} KB',
            )
            self.assertFalse(os.path.exists(part_path))
            self.assertTrue(os.path.exists(out_path))
            self.assertEqual(os.path.getsize(out_path), part_size)

            disk_md5 = hashlib.md5()
            with open(out_path, 'rb') as fh:
                while True:
                    blk = fh.read(1024 * 1024)
                    if not blk:
                        break
                    disk_md5.update(blk)
            self.assertEqual(disk_md5.hexdigest(), expected_md5)
            self.assertIn(f'md5={expected_md5}', stdout.getvalue())

    def test_tracemalloc_peak_heap_under_256kb_on_524mb_nflasha11_backup(self):
        # nflasha11 is 524,288,000 B (500 MiB / 524.3 MB, largest partition in PARTS)
        part_name = 'nflasha11'
        part_size = cam.PARTS[part_name][0]
        self.assertEqual(part_size, 524_288_000)

        fake_usb = _FakeStreamingPyUsbDevice(total_size=part_size, resp=1)
        j = self._make_jiritsu_over_fake_usb(fake_usb)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, f'{part_name}.bin')
            stdout = io.StringIO()
            with mock.patch.object(cam, 'BACKUP_DIR', tmpdir), \
                    mock.patch.object(cam, '_conn', j), \
                    contextlib.redirect_stdout(stdout):
                tracemalloc.start()
                try:
                    tracemalloc.reset_peak()
                    cam.cmd_backup([part_name])
                    _cur, peak_bytes = tracemalloc.get_traced_memory()
                finally:
                    tracemalloc.stop()

            self.assertLess(
                peak_bytes,
                256 * 1024,
                f'Expected peak heap < 256 KB on 524.3 MB backup, got {peak_bytes / 1024:.1f} KB',
            )
            self.assertEqual(os.path.getsize(out_path), part_size)
            self.assertFalse(os.path.exists(f'{out_path}.part'))

    def test_cmd_backup_and_cmd_get_byte_and_md5_equivalence(self):
        for size in (2_500_123, 32768, 512, 1):
            fake_usb = _FakeStreamingPyUsbDevice(total_size=size, resp=1)
            expected_md5, expected_bytes = fake_usb.expected_md5_and_sample(collect_bytes=True)
            j = self._make_jiritsu_over_fake_usb(fake_usb)

            with tempfile.TemporaryDirectory() as tmpdir:
                local_get = os.path.join(tmpdir, 'pulled.bin')
                out = io.StringIO()
                with mock.patch.object(cam, '_conn', j), \
                        mock.patch.dict(cam.PARTS, {'nflashaB0': (size, 'test')}), \
                        mock.patch.object(cam, 'BACKUP_DIR', tmpdir), \
                        contextlib.redirect_stdout(out):
                    cam.cmd_backup(['nflashaB0'])
                    cam.cmd_get('/setting/Backup.bin', local_get)

                bak_path = os.path.join(tmpdir, 'nflashaB0.bin')
                with open(bak_path, 'rb') as f:
                    self.assertEqual(f.read(), expected_bytes)
                with open(local_get, 'rb') as f:
                    self.assertEqual(f.read(), expected_bytes)
                self.assertFalse(os.path.exists(f'{bak_path}.part'))
                self.assertFalse(os.path.exists(f'{local_get}.part'))
                self.assertEqual(out.getvalue().count(f'md5={expected_md5}'), 2)

    def test_cmd_get_empty_file_and_jiritsu_tmp_fallback(self):
        fake_usb = _FakeStreamingPyUsbDevice(total_size=0, resp=1)
        j = self._make_jiritsu_over_fake_usb(fake_usb)
        j.read_file = mock.Mock(return_value=(0, b'jiritsu-ram-payload'))
        j.file_read = mock.Mock(wraps=j.file_read)

        with tempfile.TemporaryDirectory() as tmpdir:
            empty_local = os.path.join(tmpdir, 'empty.log')
            jit_local = os.path.join(tmpdir, 'out.txt')
            with mock.patch.object(cam, '_conn', j), \
                    contextlib.redirect_stdout(io.StringIO()):
                cam.cmd_get('/log/empty.log', empty_local)
                cam.cmd_get('/tmp/jiritsu/out.txt', jit_local)

            with open(empty_local, 'rb') as f:
                self.assertEqual(f.read(), b'')
            with open(jit_local, 'rb') as f:
                self.assertEqual(f.read(), b'jiritsu-ram-payload')
            j.read_file.assert_called_once_with('/tmp/jiritsu/out.txt')
            # /tmp/jiritsu/out.txt must NOT go through 0xff01 file_read
            self.assertEqual(j.file_read.call_count, 1)
            self.assertEqual(j.file_read.call_args[0][0], '/log/empty.log')

    def test_midstream_usb_retry_resets_file_sink_without_duplicate_prefix(self):
        size = 512 * 1024 + 321
        # Fail after ~6 chunks (mid-way through first 512 KB transfer), then succeed
        fake_usb = _FakeStreamingPyUsbDevice(total_size=size, resp=1, fail_at_read=7)
        expected_md5, expected_bytes = fake_usb.expected_md5_and_sample(collect_bytes=True)
        j = self._make_jiritsu_over_fake_usb(fake_usb)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_buf = io.StringIO()
            with mock.patch.object(cam, 'BACKUP_DIR', tmpdir), \
                    mock.patch.object(cam, '_conn', j), \
                    mock.patch.object(jiritsu_lib.time, 'sleep'), \
                    contextlib.redirect_stdout(out_buf):
                cam.cmd_backup(['nflashaB0'])

            bak_path = os.path.join(tmpdir, 'nflashaB0.bin')
            with open(bak_path, 'rb') as f:
                actual = f.read()
            self.assertEqual(len(actual), size)
            self.assertEqual(actual, expected_bytes)
            self.assertIn(f'md5={expected_md5}', out_buf.getvalue())
            self.assertFalse(os.path.exists(f'{bak_path}.part'))

    def test_failed_backup_preserves_existing_bin_and_cleans_part(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            existing_path = os.path.join(tmpdir, 'nflasha4.bin')
            good_payload = b'GOOD_EXISTING_BACKUP_DO_NOT_CLOBBER'
            with open(existing_path, 'wb') as f:
                f.write(good_payload)

            # Case 1: resp != 1 (e.g. FW 2.03 0xff01 resp=128)
            fake_128 = _FakeStreamingPyUsbDevice(total_size=0, resp=128)
            j_128 = self._make_jiritsu_over_fake_usb(fake_128)
            with mock.patch.object(cam, 'BACKUP_DIR', tmpdir), \
                    mock.patch.object(cam, '_conn', j_128), \
                    contextlib.redirect_stdout(io.StringIO()):
                cam.cmd_backup(['nflasha4'])
            with open(existing_path, 'rb') as f:
                self.assertEqual(f.read(), good_payload)
            self.assertFalse(os.path.exists(f'{existing_path}.part'))

            # Case 2: resp == 1 but 0 bytes returned
            fake_zero = _FakeStreamingPyUsbDevice(total_size=0, resp=1)
            j_zero = self._make_jiritsu_over_fake_usb(fake_zero)
            with mock.patch.object(cam, 'BACKUP_DIR', tmpdir), \
                    mock.patch.object(cam, '_conn', j_zero), \
                    contextlib.redirect_stdout(io.StringIO()):
                cam.cmd_backup(['nflasha4'])
            with open(existing_path, 'rb') as f:
                self.assertEqual(f.read(), good_payload)
            self.assertFalse(os.path.exists(f'{existing_path}.part'))

            # Case 3: unrecoverable mid-stream exception after partial bytes written
            class _AlwaysDropCh:
                def sendSenserPacket(self, _pfunc, _data, oData=None):
                    oData.write(b'CORRUPT_PARTIAL_BYTES')
                    raise GenericUsbException('cable unplugged mid-dump')

            j_drop = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=_AlwaysDropCh())
            with mock.patch.object(cam, 'BACKUP_DIR', tmpdir), \
                    mock.patch.object(cam, '_conn', j_drop), \
                    mock.patch.object(jiritsu_lib.time, 'sleep'), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(GenericUsbException):
                    cam.cmd_backup(['nflasha4'])
            with open(existing_path, 'rb') as f:
                self.assertEqual(f.read(), good_payload)
            self.assertFalse(os.path.exists(f'{existing_path}.part'))

    def test_hashing_file_sink_handles_short_writes(self):
        chunks_out = bytearray()

        class _ShortWriter:
            def write(self, b):
                mv = memoryview(b)
                take = max(1, min(len(mv), 5))
                chunks_out.extend(mv[:take])
                mv.release()
                return take

            def flush(self):
                pass

            def seek(self, _pos):
                chunks_out.clear()

            def truncate(self, _sz):
                chunks_out.clear()

        sink = cam._HashingFileSink(_ShortWriter())
        payload = b'0123456789abcdefghijklmnopqrstuvwxyz'
        sink.write(payload)
        self.assertEqual(bytes(chunks_out), payload)
        self.assertEqual(sink.bytes_written, len(payload))
        self.assertEqual(sink.hexdigest(), hashlib.md5(payload).hexdigest())


class TestCmdDmesg(unittest.TestCase):
    SAMPLE_DMESG = '\n'.join(
        [
            f'[{i:5d}.125000] kernel line {i} '
            + (
                "usb 1-1: Product='Sony' $PATH [0-9]* --help ; echo ok"
                if i % 7 == 0
                else ('jiritsu: device not found' if i % 11 == 0 else 'mmc0: block ok')
            )
            for i in range(1, 121)
        ]
    ) + '\n'

    def _run_posix_dmesg_sh(self, cmd, hide_applets=()):
        """Executes cmd in real /bin/sh with a mocked dmesg function."""
        preamble = [
            'dmesg() { printf "%s" "$FAKE_DMESG"; }',
        ]
        for app in hide_applets:
            preamble.append(f'{app}() {{ echo "sh: {app}: not found" >&2; return 127; }}')
        full_script = '\n'.join(preamble) + '\n' + cmd
        proc = subprocess.run(
            ['/bin/sh', '-c', full_script],
            env={**os.environ, 'FAKE_DMESG': self.SAMPLE_DMESG},
            capture_output=True,
            text=True,
            timeout=10,
        )
        combined = (proc.stdout or '') + (proc.stderr or '')
        return proc.returncode, combined

    def test_dmesg_parity_without_pattern(self):
        for n in (60, 5, 1, 200, 0, -4):
            cmds = []

            def fake_sh(c, timeout=40):
                cmds.append(c)
                return self._run_posix_dmesg_sh(c)

            buf = io.StringIO()
            with mock.patch.object(cam, 'sh', side_effect=fake_sh), \
                    contextlib.redirect_stdout(buf):
                cam.cmd_dmesg(n=n, pattern=None)

            expected = _baseline_dmesg_lines(self.SAMPLE_DMESG, n=n, pattern=None)
            self.assertEqual(buf.getvalue(), expected, f'Mismatch for n={n}')
            if n > 0:
                self.assertEqual(cmds, [f'dmesg | tail -n {n}'])
            else:
                self.assertEqual(cmds, ['dmesg'])

    def test_dmesg_parity_with_patterns_and_shell_metacharacters(self):
        patterns = [
            'usb',
            'USB',
            "Product='Sony'",
            '$PATH',
            '[0-9]*',
            '--help',
            '; echo ok',
            '$(reboot)',
            '`id`',
            'device not found',
            'no_such_substring_anywhere',
            'line 1\nline 2',
        ]
        for pat in patterns:
            for n in (3, 50, 0):
                cmds = []

                def fake_sh(c, timeout=40):
                    cmds.append(c)
                    return self._run_posix_dmesg_sh(c)

                buf = io.StringIO()
                with mock.patch.object(cam, 'sh', side_effect=fake_sh), \
                        contextlib.redirect_stdout(buf):
                    cam.cmd_dmesg(n=n, pattern=pat)

                expected = _baseline_dmesg_lines(self.SAMPLE_DMESG, n=n, pattern=pat)
                self.assertEqual(buf.getvalue(), expected, f'Mismatch for pat={pat!r}, n={n}')
                if '\n' not in pat:
                    self.assertEqual(len(cmds), 1)
                    self.assertIn('grep -i -F --', cmds[0])

    def test_dmesg_fallback_when_tail_or_grep_absent(self):
        # Missing tail
        cmds_tail = []
        buf_tail = io.StringIO()
        with mock.patch.object(
            cam,
            'sh',
            side_effect=lambda c, timeout=40: (
                cmds_tail.append(c) or self._run_posix_dmesg_sh(c, hide_applets=('tail',))
            ),
        ), contextlib.redirect_stdout(buf_tail):
            cam.cmd_dmesg(n=10, pattern=None)
        self.assertEqual(buf_tail.getvalue(), _baseline_dmesg_lines(self.SAMPLE_DMESG, n=10))
        self.assertEqual(cmds_tail, ['dmesg | tail -n 10', 'dmesg'])

        # Missing grep
        cmds_grep = []
        buf_grep = io.StringIO()
        with mock.patch.object(
            cam,
            'sh',
            side_effect=lambda c, timeout=40: (
                cmds_grep.append(c) or self._run_posix_dmesg_sh(c, hide_applets=('grep',))
            ),
        ), contextlib.redirect_stdout(buf_grep):
            cam.cmd_dmesg(n=4, pattern='usb')
        self.assertEqual(
            buf_grep.getvalue(),
            _baseline_dmesg_lines(self.SAMPLE_DMESG, n=4, pattern='usb'),
        )
        self.assertEqual(len(cmds_grep), 2)
        self.assertEqual(cmds_grep[1], 'dmesg')


class TestCmdMount(unittest.TestCase):
    def test_vfat_and_ext2_detection_cleanup_and_two_sh_calls(self):
        vfat_head = b'\xeb\x3c\x90MSDOS5.0' + b'\x00' * (2048 - 11)
        ext2_head = bytearray(2048)
        ext2_head[1080:1082] = b'\x53\xef'

        for head_bytes, args, expected_fs, expected_opts, expected_mnt in [
            (vfat_head, ['nflasha1'], 'vfat', 'ro', '/tmp/mnt_nflasha1'),
            (bytes(ext2_head), ['/dev/nflasha15', '/tmp/usr_mnt', '--rw'], 'ext2', 'rw,sync', '/tmp/usr_mnt'),
        ]:
            sh_calls = []
            fake_j = mock.Mock()
            fake_j.read_file.return_value = (0, head_bytes)
            fake_j.delete_file.return_value = (0, b'')

            def fake_sh(cmd, timeout=40.0):
                sh_calls.append(cmd)
                return 0, 'file_a\nfile_b\n'

            out = io.StringIO()
            with mock.patch.object(cam, '_conn', fake_j), \
                    mock.patch.object(cam, 'sh', side_effect=fake_sh), \
                    contextlib.redirect_stdout(out):
                cam.cmd_mount(args)

            self.assertEqual(len(sh_calls), 2)
            self.assertIn('of=/tmp/jiritsu/_mhead.bin', sh_calls[0])
            self.assertNotIn('/log/camtool', sh_calls[0])
            self.assertEqual(
                sh_calls[1],
                f'mkdir -p {expected_mnt} && mount -t {expected_fs} -o {expected_opts} '
                f'/dev/{args[0].replace("/dev/", "")} {expected_mnt} && ls {expected_mnt}',
            )
            fake_j.delete_file.assert_called_once_with('/tmp/jiritsu/_mhead.bin')

    def test_mount_probe_failure_still_deletes_mhead_tmp(self):
        fake_j = mock.Mock()
        fake_j.read_file.return_value = (0x10000006, b'')
        fake_j.delete_file.return_value = (0, b'')

        with mock.patch.object(cam, '_conn', fake_j), \
                mock.patch.object(cam, 'sh', return_value=(1, '')), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                cam.cmd_mount(['nflasha1'])

        fake_j.delete_file.assert_called_once_with('/tmp/jiritsu/_mhead.bin')


class TestCmdPushAndPull(unittest.TestCase):
    def _make_cam_fs_harness(self, cam_root):
        """Simulates camera /bin/sh + read/write mapped onto cam_root."""
        sh_calls = []

        def _translate(path):
            rel = path.lstrip('/')
            return os.path.join(cam_root, rel)

        def fake_sh(cmd, timeout=120):
            sh_calls.append(cmd)
            # Rewrite absolute virtual paths (/log/camtool, /remote_*) into cam_root
            rewritten = cmd.replace('/log/camtool', _translate('/log/camtool'))
            rewritten = rewritten.replace('/remote_src', _translate('/remote_src'))
            rewritten = rewritten.replace('/remote_dst', _translate('/remote_dst'))
            rewritten = rewritten.replace('/missing_dir', _translate('/missing_dir'))
            proc = subprocess.run(
                ['/bin/sh', '-c', rewritten],
                capture_output=True,
                text=True,
                timeout=30,
            )
            return proc.returncode, (proc.stdout or '') + (proc.stderr or '')

        def fake_read(path):
            hp = _translate(path)
            if not os.path.isfile(hp):
                return 2, b''
            with open(hp, 'rb') as f:
                return 1, f.read()

        def fake_write(path, data):
            hp = _translate(path)
            if not os.path.isdir(os.path.dirname(hp)):
                return 2, b''
            with open(hp, 'wb') as f:
                f.write(data)
            return 1, b''

        return sh_calls, _translate, fake_sh, fake_read, fake_write

    def test_push_pull_roundtrip_zero_local_temp_tgz_and_remote_cleanup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cam_root = os.path.join(tmpdir, 'cam_fs')
            data_root = os.path.join(tmpdir, 'data_root')
            src_dir = os.path.join(tmpdir, 'local_src')
            pulled_dir = os.path.join(tmpdir, 'local_pulled')
            os.makedirs(cam_root)
            os.makedirs(data_root)
            os.makedirs(os.path.join(src_dir, 'nested', 'sub'))

            files = {
                'README.txt': b'ABayCine streaming tar transfer test\n' * 50,
                'nested/lut.bin': bytes((i * 37) & 0xFF for i in range(16384)),
                'nested/sub/empty.dat': b'',
            }
            for rel, content in files.items():
                with open(os.path.join(src_dir, rel), 'wb') as f:
                    f.write(content)

            sh_calls, translate, fake_sh, fake_read, fake_write = self._make_cam_fs_harness(cam_root)

            with mock.patch.object(cam, 'DATA_ROOT', data_root), \
                    mock.patch.object(cam, 'sh', side_effect=fake_sh), \
                    mock.patch.object(cam, 'read', side_effect=fake_read), \
                    mock.patch.object(cam, 'write', side_effect=fake_write), \
                    contextlib.redirect_stdout(io.StringIO()):
                # Stage dir does not exist initially -> push creates STAGE on fallback,
                # extracts to /remote_dst, and deletes /log/camtool/push.tgz.
                cam.cmd_push(src_dir, '/remote_dst')
                self.assertFalse(os.path.exists(os.path.join(data_root, '_push.tgz')))
                self.assertFalse(os.path.exists(translate('/log/camtool/push.tgz')))

                # Second push when STAGE already exists uses only 1 sh() call!
                sh_calls.clear()
                cam.cmd_push(src_dir, '/remote_dst')
                self.assertEqual(len(sh_calls), 1)
                self.assertFalse(os.path.exists(translate('/log/camtool/push.tgz')))

                # Pull back from /remote_dst into pulled_dir
                sh_calls.clear()
                cam.cmd_pull('/remote_dst', pulled_dir)
                self.assertEqual(len(sh_calls), 2)  # 1 tar sh() + 1 finally rm -f sh()
                self.assertFalse(os.path.exists(os.path.join(pulled_dir, '_pull.tgz')))
                self.assertFalse(os.path.exists(translate('/log/camtool/pull.tgz')))

            for rel, expected in files.items():
                remote_file = os.path.join(translate('/remote_dst'), rel)
                pulled_file = os.path.join(pulled_dir, rel)
                with open(remote_file, 'rb') as f:
                    self.assertEqual(f.read(), expected)
                with open(pulled_file, 'rb') as f:
                    self.assertEqual(f.read(), expected)

    def test_push_and_pull_cleanup_remote_tgz_on_tar_errors(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cam_root = os.path.join(tmpdir, 'cam_fs')
            data_root = os.path.join(tmpdir, 'data_root')
            src_dir = os.path.join(tmpdir, 'src')
            pulled_dir = os.path.join(tmpdir, 'pulled')
            os.makedirs(os.path.join(cam_root, 'log', 'camtool'))
            os.makedirs(data_root)
            os.makedirs(src_dir)
            with open(os.path.join(src_dir, 'a.txt'), 'wb') as f:
                f.write(b'hello')

            _sh_calls, translate, fake_sh, fake_read, fake_write = self._make_cam_fs_harness(cam_root)

            # 1. Corrupt bytes written as push.tgz so `tar xzf` fails on camera:
            #    rm -f {remote_tgz} must STILL clean up /log/camtool/push.tgz!
            def corrupting_write(path, _data):
                return fake_write(path, b'NOT_A_VALID_GZIP_TAR_ARCHIVE')

            out_push = io.StringIO()
            with mock.patch.object(cam, 'DATA_ROOT', data_root), \
                    mock.patch.object(cam, 'sh', side_effect=fake_sh), \
                    mock.patch.object(cam, 'write', side_effect=corrupting_write), \
                    contextlib.redirect_stdout(out_push):
                cam.cmd_push(src_dir, '/remote_dst')
            self.assertFalse(os.path.exists(translate('/log/camtool/push.tgz')))
            self.assertFalse(os.path.exists(os.path.join(data_root, '_push.tgz')))
            self.assertNotIn('RC=0', out_push.getvalue())

            # 2. Pull from missing remote dir (or leftover partial pull.tgz):
            #    finally block must remove /log/camtool/pull.tgz!
            leaked_pull = translate('/log/camtool/pull.tgz')
            with open(leaked_pull, 'wb') as f:
                f.write(b'PARTIAL_TAR')
            with mock.patch.object(cam, 'sh', side_effect=fake_sh), \
                    mock.patch.object(cam, 'read', side_effect=fake_read), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit):
                    cam.cmd_pull('/missing_dir', pulled_dir)
            self.assertFalse(os.path.exists(leaked_pull))
            self.assertFalse(os.path.exists(os.path.join(pulled_dir, '_pull.tgz')))

            # 3. Pull where remote tar succeeds, but downloaded bytes are corrupt:
            #    tarfile.ReadError raised, finally still removes /log/camtool/pull.tgz!
            remote_src = translate('/remote_src')
            os.makedirs(remote_src)
            with open(os.path.join(remote_src, 'ok.txt'), 'wb') as f:
                f.write(b'valid')
            with mock.patch.object(cam, 'sh', side_effect=fake_sh), \
                    mock.patch.object(cam, 'read', return_value=(1, b'CORRUPT_GZIP')), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(tarfile.ReadError):
                    cam.cmd_pull('/remote_src', pulled_dir)
            self.assertFalse(os.path.exists(leaked_pull))
            self.assertFalse(os.path.exists(os.path.join(pulled_dir, '_pull.tgz')))


if __name__ == '__main__':
    unittest.main()
