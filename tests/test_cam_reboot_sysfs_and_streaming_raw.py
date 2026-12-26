#!/usr/bin/env python3
"""Unit tests and 21-round interleaved benchmarks for vendor/cam.py:
- Streaming oData sinks (_ProtoHeadSink, _ProtoFileSink) in cmd_raw / cmd_cmd
- Detached ACK-first cmd_reboot without _reconnect() stalls
- Direct Senser FileControl fast path in cmd_sysfs read mode

Real USB access is unconditionally blocked in sys.modules before importing
any project modules.
"""
import sys
import types


def _install_usb_block():
    class BlockedUSBError(OSError):
        pass

    def _blocked(*_args, **_kwargs):
        raise RuntimeError('REAL USB BLOCKED')

    def _stub(name):
        existing = sys.modules.get(name)
        if existing is not None and getattr(existing, '__file__', None) is None:
            return existing
        mod = types.ModuleType(name)
        sys.modules[name] = mod
        return mod

    usb_mod = _stub('usb')
    usb_core = _stub('usb.core')
    usb_util = _stub('usb.util')
    usb_backend = _stub('usb.backend')
    usb_libusb1 = _stub('usb.backend.libusb1')
    usb_libusb0 = _stub('usb.backend.libusb0')
    usb_openusb = _stub('usb.backend.openusb')
    libusb_pkg = _stub('libusb_package')

    usb_core.USBError = BlockedUSBError
    usb_core.NoBackendError = BlockedUSBError
    usb_core.find = _blocked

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
    usb_libusb0.get_backend = _blocked
    usb_openusb.get_backend = _blocked
    usb_backend.libusb1 = usb_libusb1
    usb_backend.libusb0 = usb_libusb0
    usb_backend.openusb = usb_openusb
    libusb_pkg.find_library = _blocked

    usb_mod.core = usb_core
    usb_mod.util = usb_util
    usb_mod.backend = usb_backend

    try:
        import Cryptodome.Hash.SHA256  # noqa: F401
    except ImportError:
        import hashlib as _hl

        c_mod = types.ModuleType('Cryptodome')
        c_hash = types.ModuleType('Cryptodome.Hash')
        c_sha = types.ModuleType('Cryptodome.Hash.SHA256')
        c_sha.new = lambda data=b'': _hl.sha256(data)
        c_hash.SHA256 = c_sha
        c_mod.Hash = c_hash
        sys.modules.setdefault('Cryptodome', c_mod)
        sys.modules.setdefault('Cryptodome.Hash', c_hash)
        sys.modules.setdefault('Cryptodome.Hash.SHA256', c_sha)


_install_usb_block()

import contextlib  # noqa: E402
import gc  # noqa: E402
import io  # noqa: E402
import os  # noqa: E402
import random  # noqa: E402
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
import usb.backend.libusb1  # noqa: E402
import usb.backend.libusb0  # noqa: E402
import usb.backend.openusb  # noqa: E402
import libusb_package  # noqa: E402
import jiritsu_lib  # noqa: E402
import cam  # noqa: E402
from pmca.usb.sony import SonySenserDevice  # noqa: E402


class _FakeSenserUsbDriver:
    """Fake USB driver feeding multi-packet/chunked Senser responses (0x0336)."""

    def __init__(self, payload_blob, resp=0, fail_attempts=0, fail_after_chunks=1):
        self._blob = bytes(payload_blob)
        self._resp = resp
        self._fail_attempts = fail_attempts
        self._fail_after_chunks = fail_after_chunks
        self.attempts = 0
        self.writes = []
        self._rx = []
        self._last_seq = 1

    def reset(self):
        pass

    def getId(self):
        return (0x054C, 0x0336)

    def _prepare_rx(self, pfunc, seq):
        self.attempts += 1
        should_fail = self.attempts <= self._fail_attempts
        raw = self._blob
        total = len(raw)
        queue = []
        offset = 0
        chunk_idx = 0
        max_pkt = SonySenserDevice.SenserMaxSize
        while True:
            rem = total - offset
            hdr = SonySenserDevice.SenserPacketHeader.pack(
                size=rem,
                pFunc=pfunc,
                sequence=seq,
                version=0,
                miconType=0,
                offsetType=0,
                response=self._resp,
            )
            queue.append(hdr)
            pkt_len = min(rem, max_pkt)
            done = 0
            while done < pkt_len:
                step = min(pkt_len - done, SonySenserDevice.SenserChunkSize)
                part = raw[offset + done:offset + done + step]
                if should_fail and chunk_idx >= self._fail_after_chunks:
                    queue.append(OSError('simulated mid-stream USB drop'))
                    self._rx = queue
                    return
                queue.append(part)
                done += step
                chunk_idx += 1
                if not (step & (SonySenserDevice.SenserMinSize - 1)):
                    queue.append(b'\x00' * SonySenserDevice.SenserMinSize)
            offset += pkt_len
            if rem <= max_pkt:
                break
        if should_fail:
            queue[-1] = OSError('simulated USB drop')
        self._rx = queue

    def write(self, data, ep=0):
        self.writes.append(bytes(data))
        pfunc = struct.unpack_from('<H', data, 4)[0]
        seq = struct.unpack_from('<H', data, 6)[0]
        self._last_seq = seq
        self._prepare_rx(pfunc, seq)

    def read(self, length, ep=0, timeout=None):
        if not self._rx:
            self._prepare_rx(0x40, self._last_seq)
        item = self._rx.pop(0)
        if isinstance(item, BaseException):
            self._rx = []
            raise item
        return item[:length]


class _ChunkStreamingCh:
    """Fake Senser channel streaming chunks directly to oData without holding full blob."""

    def __init__(self, chunk, count, resp=0, tail=b'', fail_attempts=0, fail_at_idx=1):
        self.chunk = chunk
        self.count = count
        self.resp = resp
        self.tail = tail
        self.fail_attempts = fail_attempts
        self.fail_at_idx = fail_at_idx
        self.calls = []
        self.attempts = 0

    def sendSenserPacket(self, pfunc, data, oData=None):
        self.attempts += 1
        self.calls.append((pfunc, bytes(data), oData is not None))
        failing = self.attempts <= self.fail_attempts
        if oData is None:
            buf = io.BytesIO()
            for idx in range(self.count):
                if failing and idx >= self.fail_at_idx:
                    raise OSError('simulated USB drop')
                buf.write(self.chunk)
            if self.tail:
                buf.write(self.tail)
            return self.resp, buf.getvalue()

        for idx in range(self.count):
            if failing and idx >= self.fail_at_idx:
                oData.write(b'\xde\xad\xbe\xef' * 20)
                raise OSError('simulated USB drop after partial write')
            oData.write(self.chunk)
        if self.tail:
            oData.write(self.tail)
        return self.resp, None


class _LegacyNoODataCh:
    """Stub channel whose sendSenserPacket does NOT accept oData=."""

    def __init__(self, payload=b'\x11\x22\x33', resp=1):
        self.payload = payload
        self.resp = resp
        self.calls = []

    def sendSenserPacket(self, pfunc, data):
        self.calls.append((pfunc, bytes(data)))
        return self.resp, self.payload


class _TypeErrorODataCh:
    """Stub channel accepting **kwargs that raises TypeError when oData is passed."""

    def __init__(self, payload=b'\xaa\xbb\xcc\xdd', resp=0):
        self.payload = payload
        self.resp = resp
        self.calls = []

    def sendSenserPacket(self, pfunc, data, **kwargs):
        self.calls.append((pfunc, bytes(data), dict(kwargs)))
        if 'oData' in kwargs:
            raise TypeError("unexpected keyword argument 'oData'")
        return self.resp, self.payload


class _PR12StackedConn:
    """Connection implementing PR #12's Jiritsu.pkt(..., oData=None) signature."""

    def __init__(self, ch):
        self.ch = ch
        self.pkt_calls = []

    def pkt(self, pfunc, data, retries=2, delay=0.6, oData=None):
        last = None
        for i in range(retries + 1):
            if i > 0 and oData is not None:
                oData.reset()
            try:
                if oData is None:
                    return self.ch.sendSenserPacket(pfunc, data)
                resp, out = self.ch.sendSenserPacket(pfunc, data, oData=oData)
                return resp, (b'' if out is None else out)
            except Exception as exc:
                last = exc
                if i < retries:
                    time.sleep(delay * (i + 1))
        raise last


def _baseline_raw(conn, evidence_dir, pfunc, hexdata, save=False, full=False):
    pfunc_i = cam._int(pfunc)
    data = cam._parse_hex(hexdata)
    resp, out = conn.pkt(pfunc_i, data)
    print(f'pFunc=0x{pfunc_i:04x}  {len(data)}B')
    print(f'  resp={resp}')
    cam._show_hex('out', out, full)
    with mock.patch.object(cam, 'EVIDENCE_DIR', evidence_dir):
        cam._proto_dump(f'raw_{pfunc_i:04x}', data, resp, out, save)


def _baseline_cmd(conn, evidence_dir, block, code, hexdata='', save=False, full=False):
    b_i, c_i = cam._int(block), cam._int(code)
    data = cam._parse_hex(hexdata)
    payload = struct.pack('<HH', b_i, c_i) + data
    resp, out = conn.pkt(0x40, payload)
    print(f'AdjustControl block=0x{b_i:04x} code=0x{c_i:04x} data={len(data)}B')
    print(f'  resp={resp}')
    cam._show_hex('out', out, full)
    with mock.patch.object(cam, 'EVIDENCE_DIR', evidence_dir):
        cam._proto_dump(f'ac_{b_i:04x}_{c_i:04x}', payload, resp, out, save)


class TestUsbHardBlock(unittest.TestCase):
    def test_all_real_usb_entry_points_blocked(self):
        for fn in (
            usb.core.find,
            usb.backend.libusb1.get_backend,
            usb.backend.libusb0.get_backend,
            usb.backend.openusb.get_backend,
            libusb_package.find_library,
        ):
            with self.assertRaisesRegex(RuntimeError, 'REAL USB BLOCKED'):
                fn()


class TestStreamingRawAndCmd(unittest.TestCase):
    def test_stdout_and_dump_parity_across_boundary_sizes(self):
        sizes = [0, 1, 15, 63, 64, 65, 128, 4096, 70000, 1100000]
        rng = random.Random(1337)
        for sz in sizes:
            blob = (b'\x3c\xa5\x99\x01' * (sz // 4 + 1))[:sz] if sz > 100000 else bytes(
                rng.getrandbits(8) for _ in range(sz)
            )
            for resp in (0, 1, 9, 128):
                for save in (False, True):
                    with tempfile.TemporaryDirectory() as td_a, \
                            tempfile.TemporaryDirectory() as td_b:
                        drv_a = _FakeSenserUsbDriver(blob, resp=resp)
                        conn_a = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=SonySenserDevice(drv_a))
                        buf_a = io.StringIO()
                        with mock.patch.object(cam.time, 'strftime', return_value='20261226_120000'), \
                                contextlib.redirect_stdout(buf_a):
                            _baseline_raw(conn_a, td_a, '0xff03', '0000 1000', save=save, full=False)

                        drv_b = _FakeSenserUsbDriver(blob, resp=resp)
                        conn_b = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=SonySenserDevice(drv_b))
                        buf_b = io.StringIO()
                        with mock.patch.object(cam, '_conn', conn_b), \
                                mock.patch.object(cam, 'EVIDENCE_DIR', td_b), \
                                mock.patch.object(cam.time, 'strftime', return_value='20261226_120000'), \
                                contextlib.redirect_stdout(buf_b):
                            cam.cmd_raw('0xff03', '0000 1000', save=save, full=False)

                        out_a = buf_a.getvalue().replace(td_a, '<EVID>')
                        out_b = buf_b.getvalue().replace(td_b, '<EVID>')
                        self.assertEqual(out_b, out_a, f'mismatch at sz={sz} resp={resp} save={save}')

                        if save:
                            p_a = os.path.join(td_a, 'proto', '20261226_120000_raw_ff03.bin')
                            p_b = os.path.join(td_b, 'proto', '20261226_120000_raw_ff03.bin')
                            with open(p_a, 'rb') as fa, open(p_b, 'rb') as fb:
                                self.assertEqual(fb.read(), fa.read())
                            leftovers = [
                                f for f in os.listdir(os.path.join(td_b, 'proto'))
                                if f.endswith('.part')
                            ]
                            self.assertEqual(leftovers, [])

    def test_cmd_cmd_streaming_and_multi_digit_negative_resp(self):
        chunk = bytes(range(256)) * 64  # 16 KiB
        for resp in (0, 5, 12, 128, -1):
            with tempfile.TemporaryDirectory() as td_a, \
                    tempfile.TemporaryDirectory() as td_b:
                ch_a = _ChunkStreamingCh(chunk, count=5, resp=resp, tail=b'TAIL!')
                conn_a = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch_a)
                buf_a = io.StringIO()
                with mock.patch.object(cam.time, 'strftime', return_value='20261226_120101'), \
                        contextlib.redirect_stdout(buf_a):
                    _baseline_cmd(conn_a, td_a, '0x603', '0x01', 'aabbcc', save=True, full=False)

                ch_b = _ChunkStreamingCh(chunk, count=5, resp=resp, tail=b'TAIL!')
                conn_b = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch_b)
                buf_b = io.StringIO()
                with mock.patch.object(cam, '_conn', conn_b), \
                        mock.patch.object(cam, 'EVIDENCE_DIR', td_b), \
                        mock.patch.object(cam.time, 'strftime', return_value='20261226_120101'), \
                        contextlib.redirect_stdout(buf_b):
                    cam.cmd_cmd('0x603', '0x01', 'aabbcc', save=True, full=False)

                self.assertTrue(ch_b.calls[0][2], 'expected streaming oData=sink call')
                self.assertEqual(
                    buf_b.getvalue().replace(td_b, '<E>'),
                    buf_a.getvalue().replace(td_a, '<E>'),
                )
                p_a = os.path.join(td_a, 'proto', '20261226_120101_ac_0603_0001.bin')
                p_b = os.path.join(td_b, 'proto', '20261226_120101_ac_0603_0001.bin')
                with open(p_a, 'rb') as fa, open(p_b, 'rb') as fb:
                    self.assertEqual(fb.read(), fa.read())
                self.assertEqual(os.listdir(os.path.join(td_b, 'proto')),
                                 ['20261226_120101_ac_0603_0001.bin'])

    def test_usb_retry_resets_head_and_file_sinks(self):
        good_chunk = b'\x42' * 40 + b'\x99' * 40  # 80 B per chunk
        for stacked in (False, True):
            for save in (False, True):
                for resp in (1, 128):
                    with tempfile.TemporaryDirectory() as td:
                        ch = _ChunkStreamingCh(
                            good_chunk, count=3, resp=resp, fail_attempts=2, fail_at_idx=1,
                        )
                        conn = (
                            _PR12StackedConn(ch)
                            if stacked
                            else jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch)
                        )
                        buf = io.StringIO()
                        with mock.patch.object(cam, '_conn', conn), \
                                mock.patch.object(cam, 'EVIDENCE_DIR', td), \
                                mock.patch.object(cam.time, 'sleep'), \
                                mock.patch.object(cam.time, 'strftime', return_value='20261226_120202'), \
                                contextlib.redirect_stdout(buf):
                            cam.cmd_raw('0x40', '01020304', save=save, full=False)

                        self.assertEqual(ch.attempts, 3)
                        expected_body = good_chunk * 3
                        self.assertIn(
                            f'  out({len(expected_body)}B)={expected_body[:64].hex()} \n',
                            buf.getvalue(),
                        )
                        if save:
                            p = os.path.join(td, 'proto', '20261226_120202_raw_0040.bin')
                            with open(p, 'rb') as fh:
                                saved = fh.read()
                            want = (
                                b'REQ \x01\x02\x03\x04\nRESP '
                                + str(resp).encode()
                                + b'\nDATA '
                                + expected_body
                            )
                            self.assertEqual(saved, want)
                            self.assertEqual(
                                [f for f in os.listdir(os.path.join(td, 'proto')) if '.part' in f],
                                [],
                            )

    def test_part_cleanup_on_failure_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as td:
            proto_dir = os.path.join(td, 'proto')
            os.makedirs(proto_dir, exist_ok=True)
            existing = os.path.join(proto_dir, '20261226_120303_raw_0040.bin')
            with open(existing, 'wb') as fh:
                fh.write(b'PREVIOUS_GOOD_CAPTURE')

            ch = _ChunkStreamingCh(b'X' * 1024, count=4, resp=0, fail_attempts=5, fail_at_idx=1)
            conn = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch)
            buf = io.StringIO()
            with mock.patch.object(cam, '_conn', conn), \
                    mock.patch.object(cam, 'EVIDENCE_DIR', td), \
                    mock.patch.object(cam.time, 'sleep'), \
                    mock.patch.object(cam.time, 'strftime', return_value='20261226_120303'), \
                    contextlib.redirect_stdout(buf):
                with self.assertRaises(OSError):
                    cam.cmd_raw('0x40', 'deadbeef', save=True, full=False)

            self.assertEqual(buf.getvalue(), '')
            self.assertEqual(os.listdir(proto_dir), ['20261226_120303_raw_0040.bin'])
            with open(existing, 'rb') as fh:
                self.assertEqual(fh.read(), b'PREVIOUS_GOOD_CAPTURE')

    def test_fallbacks_full_legacy_typeerror_and_monkeypatched_pkt(self):
        # 1. full=True prints entire payload (> 64 B) without trailing space
        big = bytes(range(100))
        ch_full = _ChunkStreamingCh(big, count=1, resp=0)
        conn_full = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch_full)
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(cam, '_conn', conn_full), \
                mock.patch.object(cam, 'EVIDENCE_DIR', td), \
                mock.patch.object(cam.time, 'strftime', return_value='20261226_120404'), \
                contextlib.redirect_stdout(buf):
            cam.cmd_raw('0x40', '01', save=True, full=True)
        self.assertFalse(ch_full.calls[0][2], 'full=True must not stream oData')
        self.assertIn(f'  out(100B)={big.hex()}\n', buf.getvalue())

        # 2. Legacy stub without oData parameter
        ch_leg = _LegacyNoODataCh(payload=b'\xde\xad' * 40, resp=1)
        conn_leg = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch_leg)
        buf_leg = io.StringIO()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(cam, '_conn', conn_leg), \
                mock.patch.object(cam, 'EVIDENCE_DIR', td), \
                contextlib.redirect_stdout(buf_leg):
            cam.cmd_cmd('0x603', '0x2', '', save=True, full=False)
            self.assertEqual(len(ch_leg.calls), 1)
            self.assertEqual(
                [f for f in os.listdir(os.path.join(td, 'proto')) if '.part' in f],
                [],
            )

        # 3. **kwargs stub raising TypeError when oData= is passed
        ch_te = _TypeErrorODataCh(payload=b'\xca\xfe' * 50, resp=2)
        conn_te = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch_te)
        buf_te = io.StringIO()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(cam, '_conn', conn_te), \
                mock.patch.object(cam, 'EVIDENCE_DIR', td), \
                mock.patch.object(cam.time, 'strftime', return_value='20261226_120505'), \
                contextlib.redirect_stdout(buf_te):
            cam.cmd_raw('0x40', 'abcd', save=True, full=False)
            p = os.path.join(td, 'proto', '20261226_120505_raw_0040.bin')
            with open(p, 'rb') as fh:
                self.assertEqual(
                    fh.read(),
                    b'REQ \xab\xcd\nRESP 2\nDATA ' + b'\xca\xfe' * 50,
                )
            self.assertEqual(
                [f for f in os.listdir(os.path.join(td, 'proto')) if '.part' in f],
                [],
            )

        # 4. Monkeypatched conn.pkt on instance AND on Jiritsu class
        ch_mp = _ChunkStreamingCh(b'Z' * 80, count=1, resp=0)
        conn_mp = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch_mp)
        conn_mp.pkt = mock.MagicMock(return_value=(7, b'\x01\x02\x03'))
        buf_mp = io.StringIO()
        with mock.patch.object(cam, '_conn', conn_mp), contextlib.redirect_stdout(buf_mp):
            cam.cmd_raw('0x40', 'ff', save=False, full=False)
        conn_mp.pkt.assert_called_once_with(0x40, b'\xff')
        self.assertEqual(ch_mp.calls, [])
        self.assertIn('  resp=7\n  out(3B)=010203\n', buf_mp.getvalue())

        spy_log = []

        def spy_pkt(self_j, pf, d):
            spy_log.append((pf, d))
            return 3, b'\x99\x88'

        conn_cls = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch_mp)
        buf_cls = io.StringIO()
        with mock.patch.object(cam, '_conn', conn_cls), \
                mock.patch.object(jiritsu_lib.Jiritsu, 'pkt', spy_pkt), \
                contextlib.redirect_stdout(buf_cls):
            cam.cmd_cmd('0x1001', '0x400d', '', save=False, full=False)
        self.assertEqual(spy_log, [(0x40, struct.pack('<HH', 0x1001, 0x400D))])
        self.assertIn('  resp=3\n  out(2B)=9988\n', buf_cls.getvalue())

    def test_streaming_peak_memory_stays_bounded(self):
        # 16 MiB streamed in 512 x 32 KiB chunks -> peak Python allocation << 256 KiB
        chunk = b'\x5a' * 32768
        ch = _ChunkStreamingCh(chunk, count=512, resp=1)
        conn = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch)
        with tempfile.TemporaryDirectory() as td:
            gc.collect()
            tracemalloc.start()
            try:
                buf = io.StringIO()
                with mock.patch.object(cam, '_conn', conn), \
                        mock.patch.object(cam, 'EVIDENCE_DIR', td), \
                        contextlib.redirect_stdout(buf):
                    cam.cmd_raw('0xff03', '0000000000000001', save=True, full=False)
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            self.assertLess(peak, 256 * 1024, f'expected bounded RAM, got {peak}B')
            self.assertIn('  out(16777216B)=', buf.getvalue())

    def test_partial_file_sink_writes_and_short_write_error(self):
        class _PartialFH:
            def __init__(self, step=5, stall_at=None):
                self.buf = bytearray()
                self.step = step
                self.stall_at = stall_at

            def write(self, b):
                if self.stall_at is not None and len(self.buf) >= self.stall_at:
                    return 0
                raw = bytes(b)
                take = min(len(raw), self.step)
                self.buf.extend(raw[:take])
                return take

            def flush(self):
                pass

            def seek(self, pos):
                del self.buf[pos:]

            def truncate(self, pos):
                del self.buf[pos:]

        fh = _PartialFH(step=7)
        fh.buf.extend(b'HDR!')
        sink = cam._ProtoFileSink(fh, 4)
        payload = bytes(range(90))
        self.assertEqual(sink.write(b''), 0)
        self.assertEqual(sink.write(payload[:30]), 30)
        self.assertEqual(sink.write(payload[30:]), 60)
        self.assertEqual(sink.nbytes, 90)
        self.assertEqual(bytes(sink.head), payload[:64])
        self.assertEqual(bytes(fh.buf), b'HDR!' + payload)
        sink.reset()
        self.assertEqual(sink.nbytes, 0)
        self.assertEqual(bytes(sink.head), b'')
        self.assertEqual(bytes(fh.buf), b'HDR!')

        bad_fh = _PartialFH(step=4, stall_at=8)
        bad_sink = cam._ProtoFileSink(bad_fh, 0)
        with self.assertRaisesRegex(OSError, 'short write'):
            bad_sink.write(b'0123456789abcdef')

    def test_cli_main_dispatch_raw_cmd_reboot_and_sysfs(self):
        ch = _ChunkStreamingCh(b'\xaa\xbb\xcc', count=1, resp=0)
        conn = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch)
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(cam, '_conn', conn), \
                mock.patch.object(cam, 'EVIDENCE_DIR', td), \
                mock.patch.object(sys, 'argv', ['cam.py', 'raw', '0x40', '', '--save']), \
                contextlib.redirect_stdout(io.StringIO()) as out_raw:
            self.assertEqual(cam.main(), 0)
        self.assertIn('pFunc=0x0040  0B', out_raw.getvalue())

        with mock.patch.object(cam, 'read', return_value=(1, b'42')), \
                mock.patch.object(cam, '_sh') as m_sh, \
                mock.patch.object(sys, 'argv', ['cam.py', 'sysfs', '/sys/power/state']), \
                contextlib.redirect_stdout(io.StringIO()) as out_sys:
            self.assertEqual(cam.main(), 0)
        m_sh.assert_not_called()
        self.assertEqual(out_sys.getvalue(), '42\n')

    def test_enospc_mid_stream_and_returning_bytes_with_odata(self):
        # Disk full (ENOSPC) mid-stream cleans up .part
        class _DiskFullAfterOneChunkCh:
            def sendSenserPacket(self, _pf, _data, oData=None):
                oData.write(b'A' * 128)
                raise OSError(28, 'No space left on device')

        conn_full_err = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=_DiskFullAfterOneChunkCh())
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(cam, '_conn', conn_full_err), \
                    mock.patch.object(cam, 'EVIDENCE_DIR', td), \
                    mock.patch.object(cam.time, 'sleep'), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(OSError):
                    cam.cmd_cmd('0x603', '0x1', '', save=True, full=False)
            self.assertEqual(os.listdir(os.path.join(td, 'proto')), [])

        # Channel accepting oData= that returns bytes directly instead of writing to oData
        class _ReturnBytesODataCh:
            def sendSenserPacket(self, _pf, _data, oData=None):
                return 0, b'\x10\x20\x30\x40'

        conn_ret = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=_ReturnBytesODataCh())
        buf = io.StringIO()
        with mock.patch.object(cam, '_conn', conn_ret), contextlib.redirect_stdout(buf):
            cam.cmd_raw('0x40', '01', save=False, full=False)
        self.assertIn('  out(4B)=10203040\n', buf.getvalue())


class TestDetachedAckReboot(unittest.TestCase):
    def test_confirm_false_prints_guard_without_usb(self):
        buf = io.StringIO()
        with mock.patch.object(cam, 'C') as m_c, \
                mock.patch.object(cam, 'sh') as m_sh, \
                contextlib.redirect_stdout(buf):
            cam.cmd_reboot('poweroff', confirm=False)
        m_c.assert_not_called()
        m_sh.assert_not_called()
        self.assertIn('sync; poweroff --confirm', buf.getvalue())

    def test_monkeypatched_sh_delegates_compatibly(self):
        buf = io.StringIO()
        with mock.patch.object(cam, 'sh', return_value=(0, '')) as m_sh, \
                contextlib.redirect_stdout(buf):
            cam.cmd_reboot('poweroff', confirm=True)
        m_sh.assert_called_once_with('sync; poweroff', timeout=10)

        def failing_sh(_cmd, timeout=25):
            raise OSError('usb gone')

        with mock.patch.object(cam, 'sh', side_effect=failing_sh), \
                contextlib.redirect_stdout(io.StringIO()):
            cam.cmd_reboot('reboot', confirm=True)

    def test_ack_first_fast_return_zero_reconnect_and_release(self):
        fake_conn = mock.Mock()
        written = {}

        def fake_write(path, data):
            written[path] = data
            return 1, b''

        reads = [(0x10000006, b''), (1, b'__CAM_RB_ACK__\n')]
        clock = [100.0]

        def fake_sleep(dt):
            clock[0] += dt

        buf = io.StringIO()
        with mock.patch.object(cam, '_conn', fake_conn), \
                mock.patch.object(cam, 'ensure_mount', return_value=True) as m_mnt, \
                mock.patch.object(cam, 'write', side_effect=fake_write), \
                mock.patch.object(cam, 'deploy_payload', return_value=(0, 4096)) as m_dep, \
                mock.patch.object(cam, 'read', side_effect=reads) as m_rd, \
                mock.patch.object(cam, '_reconnect') as m_rec, \
                mock.patch.object(cam, '_release', wraps=cam._release) as m_rel, \
                mock.patch.object(cam.time, 'time', side_effect=lambda: clock[0]), \
                mock.patch.object(cam.time, 'sleep', side_effect=fake_sleep), \
                contextlib.redirect_stdout(buf):
            cam.cmd_reboot('reboot', confirm=True)
            self.assertIsNone(cam._conn)

        m_mnt.assert_called_once()
        fake_conn.delete_file.assert_called_once_with(cam.R_OUT)
        fake_conn.stop.assert_called_once()
        m_dep.assert_called_once_with(0)
        self.assertEqual(m_rd.call_count, 2)
        m_rec.assert_not_called()
        m_rel.assert_called_once()
        self.assertAlmostEqual(clock[0] - 100.0, 0.050, places=6)

        script = written[cam.R_RUN].decode('utf-8')
        self.assertIn('echo __CAM_RB_ACK__ > /tmp/jiritsu/out.txt\n', script)
        self.assertIn(
            '(exec </dev/null >/dev/null 2>&1; '
            'busybox usleep 150000 2>/dev/null || usleep 150000 2>/dev/null || sleep 1; '
            'sync; reboot) &\n',
            script,
        )
        # Verify valid POSIX /bin/sh syntax
        chk = subprocess.run(['/bin/sh', '-n'], input=written[cam.R_RUN], capture_output=True)
        self.assertEqual(chk.returncode, 0, chk.stderr.decode())

    def test_single_pad4_retry_at_750ms_and_1500ms_cap_without_reconnect(self):
        # Case A: ACK arrives right after pad=4 retry at 0.75s
        fake_conn = mock.Mock()
        clock = [0.0]
        dep_pads = []

        def fake_deploy(pad=0):
            dep_pads.append(pad)
            return 0, 4096 + pad

        def fake_read(_path):
            if len(dep_pads) >= 2:
                return 1, b'__CAM_RB_ACK__\n'
            return 0x10000006, b''

        with mock.patch.object(cam, '_conn', fake_conn), \
                mock.patch.object(cam, 'ensure_mount', return_value=True), \
                mock.patch.object(cam, 'write', return_value=(1, b'')), \
                mock.patch.object(cam, 'deploy_payload', side_effect=fake_deploy), \
                mock.patch.object(cam, 'read', side_effect=fake_read), \
                mock.patch.object(cam, '_reconnect') as m_rec, \
                mock.patch.object(cam.time, 'time', side_effect=lambda: clock[0]), \
                mock.patch.object(cam.time, 'sleep', side_effect=lambda dt: clock.__setitem__(0, clock[0] + dt)), \
                contextlib.redirect_stdout(io.StringIO()):
            cam.cmd_reboot('poweroff', confirm=True)

        self.assertEqual(dep_pads, [0, 4])
        m_rec.assert_not_called()
        self.assertIsNone(cam._conn)
        self.assertLess(clock[0], 0.85)

        # Case B: No ACK up to 1.5s -> exits at 1.5s with single pad=4 retry and zero _reconnect()
        fake_conn2 = mock.Mock()
        clock2 = [0.0]
        dep_pads2 = []
        with mock.patch.object(cam, '_conn', fake_conn2), \
                mock.patch.object(cam, 'ensure_mount', return_value=True), \
                mock.patch.object(cam, 'write', return_value=(1, b'')), \
                mock.patch.object(cam, 'deploy_payload', side_effect=lambda pad=0: (dep_pads2.append(pad) or (0, 100))), \
                mock.patch.object(cam, 'read', return_value=(0x10000006, b'')), \
                mock.patch.object(cam, '_reconnect') as m_rec2, \
                mock.patch.object(cam.time, 'time', side_effect=lambda: clock2[0]), \
                mock.patch.object(cam.time, 'sleep', side_effect=lambda dt: clock2.__setitem__(0, clock2[0] + dt)), \
                contextlib.redirect_stdout(io.StringIO()):
            cam.cmd_reboot('reboot', confirm=True)

        self.assertEqual(dep_pads2, [0, 4])
        m_rec2.assert_not_called()
        self.assertIsNone(cam._conn)
        self.assertAlmostEqual(clock2[0], 1.5, delta=0.05)

    def test_post_dispatch_usb_disconnect_releases_immediately(self):
        fake_conn = mock.Mock()
        with mock.patch.object(cam, '_conn', fake_conn), \
                mock.patch.object(cam, 'ensure_mount', return_value=True), \
                mock.patch.object(cam, 'write', return_value=(1, b'')), \
                mock.patch.object(cam, 'deploy_payload', return_value=(0, 4096)), \
                mock.patch.object(cam, 'read', side_effect=OSError('USB device disconnected')), \
                mock.patch.object(cam, '_reconnect') as m_rec, \
                mock.patch.object(cam.time, 'sleep'), \
                contextlib.redirect_stdout(io.StringIO()):
            cam.cmd_reboot('reboot', confirm=True)

        m_rec.assert_not_called()
        fake_conn.stop.assert_called_once()
        self.assertIsNone(cam._conn)

    def test_action_shell_quoting_and_blank_rejection(self):
        fake_conn = mock.Mock()
        captured = {}
        with mock.patch.object(cam, '_conn', fake_conn), \
                mock.patch.object(cam, 'ensure_mount', return_value=True), \
                mock.patch.object(cam, 'write', side_effect=lambda p, d: (captured.setdefault(p, d), (1, b''))[1]), \
                mock.patch.object(cam, 'deploy_payload', return_value=(0, 100)), \
                mock.patch.object(cam, 'read', return_value=(1, b'__CAM_RB_ACK__\n')), \
                mock.patch.object(cam.time, 'sleep'), \
                contextlib.redirect_stdout(io.StringIO()):
            cam.cmd_reboot('reboot; touch /tmp/pwned', confirm=True)

        script = captured[cam.R_RUN].decode('utf-8')
        self.assertIn("sync; 'reboot; touch /tmp/pwned') &", script)
        chk = subprocess.run(['/bin/sh', '-n'], input=captured[cam.R_RUN], capture_output=True)
        self.assertEqual(chk.returncode, 0)

        with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()):
            cam.cmd_reboot('   ', confirm=True)

    def test_pre_dispatch_failures_preserve_live_connection(self):
        # 1. write(R_RUN) fails (even after stale _mounted_conn retry) -> _conn NOT released
        fake_conn = mock.Mock()
        with mock.patch.object(cam, '_conn', fake_conn), \
                mock.patch.dict(cam.__dict__, {'_mounted_conn': fake_conn}), \
                mock.patch.object(cam, 'ensure_mount', return_value=True) as m_mnt, \
                mock.patch.object(cam, 'write', return_value=(0x10000006, b'')) as m_wr, \
                mock.patch.object(cam, 'deploy_payload') as m_dep, \
                contextlib.redirect_stdout(io.StringIO()):
            cam.cmd_reboot('reboot', confirm=True)
            self.assertIs(cam._conn, fake_conn)
        self.assertEqual(m_mnt.call_count, 2)
        self.assertEqual(m_wr.call_count, 2)
        m_dep.assert_not_called()
        fake_conn.stop.assert_not_called()

        # 2. deploy_payload(0) returns non-zero status -> _conn NOT released
        with mock.patch.object(cam, '_conn', fake_conn), \
                mock.patch.object(cam, 'ensure_mount', return_value=True), \
                mock.patch.object(cam, 'write', return_value=(1, b'')), \
                mock.patch.object(cam, 'deploy_payload', return_value=(0x10000006, 4096)), \
                mock.patch.object(cam, 'read') as m_rd, \
                contextlib.redirect_stdout(io.StringIO()):
            cam.cmd_reboot('reboot', confirm=True)
            self.assertIs(cam._conn, fake_conn)
        m_rd.assert_not_called()
        fake_conn.stop.assert_not_called()

        # 3. deploy_payload(0) raises USB disconnect OSError -> _release() IS called, zero _reconnect()
        with mock.patch.object(cam, '_conn', fake_conn), \
                mock.patch.object(cam, 'ensure_mount', return_value=True), \
                mock.patch.object(cam, 'write', return_value=(1, b'')), \
                mock.patch.object(cam, 'deploy_payload', side_effect=OSError('USB drop during dlopen')), \
                mock.patch.object(cam, '_reconnect') as m_rec, \
                contextlib.redirect_stdout(io.StringIO()):
            cam.cmd_reboot('reboot', confirm=True)
            self.assertIsNone(cam._conn)
        m_rec.assert_not_called()
        fake_conn.stop.assert_called_once()


class TestDirectSenserSysfs(unittest.TestCase):
    def test_direct_senser_hit_with_and_without_trailing_newline(self):
        for raw_bytes, expected in [
            (b'0\n', '0\n'),
            (b'powersave', 'powersave\n'),
            (b'line1\nline2', 'line1\nline2\n'),
            (b'bad\xffutf8\n', 'bad\ufffdutf8\n'),
        ]:
            buf = io.StringIO()
            with mock.patch.object(cam, 'read', return_value=(1, raw_bytes)) as m_rd, \
                    mock.patch.object(cam, '_sh') as m_sh, \
                    contextlib.redirect_stdout(buf):
                cam.cmd_sysfs('/sys/power/image_drop')
            m_rd.assert_called_once_with('/sys/power/image_drop')
            m_sh.assert_not_called()
            self.assertEqual(buf.getvalue(), expected)

    def test_fw203_resp128_empty_and_missing_fall_back_to_cat(self):
        # 1. FW 2.03 FileControl disabled (resp == 128)
        with mock.patch.object(cam, 'read', return_value=(128, b'')) as m_rd, \
                mock.patch.object(cam, '_sh', return_value=(0, '1\n')) as m_sh:
            cam.cmd_sysfs('/sys/power/image_drop')
        m_rd.assert_called_once_with('/sys/power/image_drop')
        m_sh.assert_called_once_with('cat /sys/power/image_drop')

        # 2. Empty virtual file (resp == 1, d == b'')
        with mock.patch.object(cam, 'read', return_value=(1, b'')), \
                mock.patch.object(cam, '_sh', return_value=(0, 'virtual_val\n')) as m_sh2:
            cam.cmd_sysfs('/sys/kernel/debug/empty_stat')
        m_sh2.assert_called_once_with('cat /sys/kernel/debug/empty_stat')

        # 3. Missing path / special chars / read OSError -> quoted cat fallback
        with mock.patch.object(cam, 'read', return_value=(2, b'')), \
                mock.patch.object(cam, '_sh', return_value=(1, "cat: can't open\n")) as m_sh3:
            cam.cmd_sysfs('/sys/bus/usb/devices/1-1;id')
        m_sh3.assert_called_once_with("cat '/sys/bus/usb/devices/1-1;id'")

        with mock.patch.object(cam, 'read', side_effect=OSError('transient 0xff01 err')), \
                mock.patch.object(cam, '_sh', return_value=(0, 'ok\n')) as m_sh_err:
            cam.cmd_sysfs('/sys/power/state')
        m_sh_err.assert_called_once_with('cat /sys/power/state')

        # 4. Write preview and confirmed write untouched
        buf = io.StringIO()
        with mock.patch.object(cam, '_sh') as m_sh4, contextlib.redirect_stdout(buf):
            cam.cmd_sysfs('/sys/power/image_drop', '0', confirm=False)
        m_sh4.assert_not_called()
        self.assertIn('--confirm', buf.getvalue())

        with mock.patch.object(cam, '_sh') as m_sh5:
            cam.cmd_sysfs('/sys/power/image_drop', '0', confirm=True)
        m_sh5.assert_called_once_with('echo 0 > /sys/power/image_drop && cat /sys/power/image_drop')


class TestRepoHygiene(unittest.TestCase):
    def test_zero_payload_diff_and_zero_bytecode_artifacts(self):
        res = subprocess.run(
            ['git', 'diff', 'b3fcd71', '--', 'payload', 'vendor/payload'],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            self.assertEqual(res.stdout, '')
        for root, dirs, files in os.walk(REPO_ROOT):
            if '.git' in dirs:
                dirs.remove('.git')
            self.assertNotIn('__pycache__', dirs, f'unexpected __pycache__ under {root}')
            for fn in files:
                self.assertFalse(fn.endswith('.pyc'), f'unexpected .pyc file {root}/{fn}')

    def test_standalone_u3_line_budgets_when_unstacked(self):
        test_dir = os.path.join(REPO_ROOT, 'tests')
        test_files = [f for f in os.listdir(test_dir) if f.startswith('test_') and f.endswith('.py')]
        if test_files != ['test_cam_reboot_sysfs_and_streaming_raw.py']:
            return
        res = subprocess.run(
            ['git', 'diff', '-U3', 'b3fcd71', '--', 'vendor/cam.py'],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if res.returncode != 0 or not res.stdout:
            return
        import re

        spans = []
        for line in res.stdout.splitlines():
            m = re.match(r'^@@ -(\d+)(?:,(\d+))? \+', line)
            if m:
                start = int(m.group(1))
                cnt = int(m.group(2)) if m.group(2) is not None else 1
                end = start + max(cnt, 1) - 1
                spans.append((start, end))
        allowed = [(1140, 1185), (1318, 1328), (1445, 1453)]
        for s, e in spans:
            self.assertTrue(
                any(lo <= s and e <= hi for lo, hi in allowed),
                f'-U3 hunk ({s}..{e}) outside allowed budgets {allowed}',
            )


def _stats(samples):
    s = sorted(samples)
    n = len(s)
    med = s[n // 2]
    q1 = s[n // 4]
    q3 = s[(3 * n) // 4]
    return med, q3 - q1, s[0], s[-1]


def run_benchmarks(rounds=21):
    print(f'Running {rounds}-round interleaved A/B benchmarks (real USB hard-blocked)...\n')

    # --- 1. MEASURED: 64 MiB cmd_raw (save=False, full=False) ---
    chunk_32k = b'\x5a' * 32768
    n_chunks_64m = 2048  # 64 MiB
    base_raw_ms, opt_raw_ms = [], []
    base_raw_ram, opt_raw_ram = [], []

    for r in range(rounds):
        order = ('A', 'B') if r % 2 == 0 else ('B', 'A')
        for arm in order:
            ch = _ChunkStreamingCh(chunk_32k, count=n_chunks_64m, resp=1)
            conn = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch)
            gc.collect()
            tracemalloc.start()
            t0 = time.perf_counter()
            if arm == 'A':
                with contextlib.redirect_stdout(io.StringIO()):
                    _baseline_raw(conn, '/tmp', '0xff03', '0000000004000000', save=False, full=False)
                dt = (time.perf_counter() - t0) * 1000.0
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                base_raw_ms.append(dt)
                base_raw_ram.append(peak)
            else:
                with mock.patch.object(cam, '_conn', conn), contextlib.redirect_stdout(io.StringIO()):
                    cam.cmd_raw('0xff03', '0000000004000000', save=False, full=False)
                dt = (time.perf_counter() - t0) * 1000.0
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                opt_raw_ms.append(dt)
                opt_raw_ram.append(peak)

    # --- 2. MEASURED: 64 MiB cmd_raw (save=True, full=False) ---
    base_save_ms, opt_save_ms = [], []
    base_save_ram, opt_save_ram = [], []
    with tempfile.TemporaryDirectory() as td_bench:
        for r in range(rounds):
            order = ('A', 'B') if r % 2 == 0 else ('B', 'A')
            for arm in order:
                sub = os.path.join(td_bench, f'{arm}_{r}')
                ch = _ChunkStreamingCh(chunk_32k, count=n_chunks_64m, resp=1)
                conn = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch)
                gc.collect()
                tracemalloc.start()
                t0 = time.perf_counter()
                if arm == 'A':
                    with mock.patch.object(cam.time, 'strftime', return_value='20261226_130000'), \
                            contextlib.redirect_stdout(io.StringIO()):
                        _baseline_raw(conn, sub, '0xff03', '0000000004000000', save=True, full=False)
                    dt = (time.perf_counter() - t0) * 1000.0
                    _, peak = tracemalloc.get_traced_memory()
                    tracemalloc.stop()
                    base_save_ms.append(dt)
                    base_save_ram.append(peak)
                else:
                    with mock.patch.object(cam, '_conn', conn), \
                            mock.patch.object(cam, 'EVIDENCE_DIR', sub), \
                            mock.patch.object(cam.time, 'strftime', return_value='20261226_130000'), \
                            contextlib.redirect_stdout(io.StringIO()):
                        cam.cmd_raw('0xff03', '0000000004000000', save=True, full=False)
                    dt = (time.perf_counter() - t0) * 1000.0
                    _, peak = tracemalloc.get_traced_memory()
                    tracemalloc.stop()
                    opt_save_ms.append(dt)
                    opt_save_ram.append(peak)
                for fn in os.listdir(os.path.join(sub, 'proto')):
                    os.remove(os.path.join(sub, 'proto', fn))

        # --- 3. MEASURED Stress: 16 MiB cmd_cmd save=True with mid-stream USB drop + resp=128 ---
        base_stress_ms, opt_stress_ms = [], []
        base_stress_ram, opt_stress_ram = [], []
        for r in range(rounds):
            order = ('A', 'B') if r % 2 == 0 else ('B', 'A')
            for arm in order:
                sub = os.path.join(td_bench, f'st_{arm}_{r}')
                ch = _ChunkStreamingCh(
                    chunk_32k, count=512, resp=128, fail_attempts=1, fail_at_idx=256,
                )
                conn = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch)
                gc.collect()
                tracemalloc.start()
                t0 = time.perf_counter()
                with mock.patch.object(cam.time, 'sleep'), \
                        mock.patch.object(cam.time, 'strftime', return_value='20261226_130100'), \
                        contextlib.redirect_stdout(io.StringIO()):
                    if arm == 'A':
                        _baseline_cmd(conn, sub, '0x603', '0x1', '', save=True, full=False)
                    else:
                        with mock.patch.object(cam, '_conn', conn), \
                                mock.patch.object(cam, 'EVIDENCE_DIR', sub):
                            cam.cmd_cmd('0x603', '0x1', '', save=True, full=False)
                dt = (time.perf_counter() - t0) * 1000.0
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                if arm == 'A':
                    base_stress_ms.append(dt)
                    base_stress_ram.append(peak)
                else:
                    opt_stress_ms.append(dt)
                    opt_stress_ram.append(peak)
                for fn in os.listdir(os.path.join(sub, 'proto')):
                    os.remove(os.path.join(sub, 'proto', fn))

    # --- 4. MEASURED Honest ~1.0x: 1 MiB cmd_raw with full=True ---
    base_full_ms, opt_full_ms = [], []
    for r in range(rounds):
        order = ('A', 'B') if r % 2 == 0 else ('B', 'A')
        for arm in order:
            ch = _ChunkStreamingCh(chunk_32k, count=32, resp=1)
            conn = jiritsu_lib.Jiritsu(auth=mock.Mock(), ch=ch)
            t0 = time.perf_counter()
            with contextlib.redirect_stdout(io.StringIO()):
                if arm == 'A':
                    _baseline_raw(conn, '/tmp', '0xff03', '01', save=False, full=True)
                else:
                    with mock.patch.object(cam, '_conn', conn):
                        cam.cmd_raw('0xff03', '01', save=False, full=True)
            dt = (time.perf_counter() - t0) * 1000.0
            (base_full_ms if arm == 'A' else opt_full_ms).append(dt)

    # --- 5. SIMULATED (virtual clock): cmd_reboot & cmd_sysfs ---
    # Explicit Camera + USB Latency Model:
    # - Senser packet round-trip (read/write/delete): 1.8 ms +/- 0.25 ms
    # - deploy_payload (write libJit.so + dlopen + fork sh): 22.0 ms +/- 2.5 ms
    # - ACK written to /tmp/jiritsu/out.txt: +4.0 ms +/- 0.8 ms after deploy
    # - Background usleep 150ms + sync + reboot drops USB at +185 ms +/- 8 ms after deploy
    # - _reconnect(attempts=3, timeout=45) during reboot/poweroff: 3 * 15000 ms + 500 ms = 45500 ms
    def sim_reboot_round(seed, arm, cache_miss_first=False, silent_timeout=False):
        rng = random.Random(seed)
        pkt_ms = lambda: 0.0018 + rng.uniform(-0.00025, 0.00025)
        dep_ms = lambda: 0.022 + rng.uniform(-0.0025, 0.0025)
        clk = [0.0]
        t_ack = [None]
        t_drop = [None]
        attempts = [0]

        def advance(s):
            clk[0] += s

        def sim_ensure_mount():
            advance(pkt_ms())
            return True

        def sim_write(path, _data):
            advance(pkt_ms())
            return 1, b''

        def sim_deploy(pad=0):
            attempts[0] += 1
            advance(dep_ms())
            if not (cache_miss_first and attempts[0] == 1 and pad == 0):
                if arm == 'A':
                    if not silent_timeout:
                        # Baseline sync; reboot drops USB at ~35 ms without writing __CAM_DONE__
                        t_drop[0] = clk[0] + 0.035 + rng.uniform(-0.004, 0.004)
                else:
                    t_ack[0] = clk[0] + 0.004 + rng.uniform(-0.0008, 0.0008)
                    t_drop[0] = clk[0] + 0.185 + rng.uniform(-0.008, 0.008)
            return 0, 4096 + pad

        def sim_read(path):
            advance(pkt_ms())
            if t_drop[0] is not None and clk[0] >= t_drop[0]:
                raise OSError('USB disconnected during reboot')
            if t_ack[0] is not None and clk[0] >= t_ack[0]:
                return 1, b'__CAM_RB_ACK__\n'
            return 0x10000006, b''

        def sim_reconnect(attempts=3, timeout=45):
            # 3 attempts * wait_for(MSC_PID, 15s) while camera reboots/powers off
            advance(attempts * 15.0 + 0.5)
            return False

        fake_conn = mock.Mock()
        fake_conn.delete_file.side_effect = lambda _p: advance(pkt_ms())

        with mock.patch.object(cam, '_conn', fake_conn), \
                mock.patch.object(cam, 'ensure_mount', side_effect=sim_ensure_mount), \
                mock.patch.object(cam, 'write', side_effect=sim_write), \
                mock.patch.object(cam, 'deploy_payload', side_effect=sim_deploy), \
                mock.patch.object(cam, 'read', side_effect=sim_read), \
                mock.patch.object(cam, '_reconnect', side_effect=sim_reconnect), \
                mock.patch.object(cam.time, 'time', side_effect=lambda: clk[0]), \
                mock.patch.object(cam.time, 'sleep', side_effect=advance), \
                contextlib.redirect_stdout(io.StringIO()):
            if arm == 'A':
                try:
                    cam.sh('sync; reboot', timeout=10)
                except Exception:
                    pass
            else:
                cam.cmd_reboot('reboot', confirm=True)
        return clk[0] * 1000.0

    rb_base_ms, rb_opt_ms = [], []
    rb_to_base_ms, rb_to_opt_ms = [], []
    rb_stress_base_ms, rb_stress_opt_ms = [], []
    for r in range(rounds):
        order = ('A', 'B') if r % 2 == 0 else ('B', 'A')
        for arm in order:
            val = sim_reboot_round(5000 + r, arm, cache_miss_first=False)
            (rb_base_ms if arm == 'A' else rb_opt_ms).append(val)
        for arm in order:
            val = sim_reboot_round(5500 + r, arm, silent_timeout=True)
            (rb_to_base_ms if arm == 'A' else rb_to_opt_ms).append(val)
        for arm in order:
            val = sim_reboot_round(6000 + r, arm, cache_miss_first=True)
            (rb_stress_base_ms if arm == 'A' else rb_stress_opt_ms).append(val)

    def sim_sysfs_round(seed, arm, fw203=False):
        rng = random.Random(seed)
        pkt_ms = lambda: 0.0018 + rng.uniform(-0.0002, 0.0002)
        dep_ms = lambda: 0.022 + rng.uniform(-0.002, 0.002)
        clk = [0.0]

        def advance(s):
            clk[0] += s

        def sim_read(path):
            advance(pkt_ms())
            if path == cam.R_OUT:
                return 1, f'0\n{cam.SENTINEL}0\n'.encode()
            if fw203:
                return 128, b''
            return 1, b'0\n'

        fake_conn = mock.Mock()
        fake_conn.delete_file.side_effect = lambda _p: advance(pkt_ms())
        with mock.patch.object(cam, '_conn', fake_conn), \
                mock.patch.object(cam, 'ensure_mount', side_effect=lambda: (advance(pkt_ms()) or True)), \
                mock.patch.object(cam, 'write', side_effect=lambda _p, _d: (advance(pkt_ms()) or (1, b''))), \
                mock.patch.object(cam, 'deploy_payload', side_effect=lambda pad=0: (advance(dep_ms()) or (0, 4096))), \
                mock.patch.object(cam, 'read', side_effect=sim_read), \
                mock.patch.object(cam.time, 'time', side_effect=lambda: clk[0]), \
                mock.patch.object(cam.time, 'sleep', side_effect=advance), \
                contextlib.redirect_stdout(io.StringIO()):
            if arm == 'A':
                cam._sh('cat /sys/power/image_drop')
            else:
                cam.cmd_sysfs('/sys/power/image_drop')
        return clk[0] * 1000.0

    sys_base_ms, sys_opt_ms = [], []
    sys203_base_ms, sys203_opt_ms = [], []
    for r in range(rounds):
        order = ('A', 'B') if r % 2 == 0 else ('B', 'A')
        for arm in order:
            val = sim_sysfs_round(7000 + r, arm, fw203=False)
            (sys_base_ms if arm == 'A' else sys_opt_ms).append(val)
        for arm in order:
            val = sim_sysfs_round(8000 + r, arm, fw203=True)
            (sys203_base_ms if arm == 'A' else sys203_opt_ms).append(val)

    rows = [
        ('MEASURED: 64 MiB cmd_raw(save=False) host time (ms)', base_raw_ms, opt_raw_ms, 'ms'),
        ('MEASURED: 64 MiB cmd_raw(save=False) peak RAM (B)', base_raw_ram, opt_raw_ram, 'B'),
        ('MEASURED: 64 MiB cmd_raw(save=True) host time (ms)', base_save_ms, opt_save_ms, 'ms'),
        ('MEASURED: 64 MiB cmd_raw(save=True) peak RAM (B)', base_save_ram, opt_save_ram, 'B'),
        ('MEASURED stress: 16 MiB cmd_cmd(save=True, drop+resp=128) RAM (B)', base_stress_ram, opt_stress_ram, 'B'),
        ('MEASURED stress: 16 MiB cmd_cmd(save=True, drop+resp=128) time (ms)', base_stress_ms, opt_stress_ms, 'ms'),
        ('MEASURED honest ~1.0x: 1 MiB cmd_raw(full=True) time (ms)', base_full_ms, opt_full_ms, 'ms'),
        ('SIMULATED: cmd_reboot(confirm=True) vs USB-drop _reconnect (ms)', rb_base_ms, rb_opt_ms, 'ms'),
        ('SIMULATED: cmd_reboot(confirm=True) vs 10s silent timeout (ms)', rb_to_base_ms, rb_to_opt_ms, 'ms'),
        ('SIMULATED stress: cmd_reboot(dlopen cache miss -> pad=4) (ms)', rb_stress_base_ms, rb_stress_opt_ms, 'ms'),
        ('SIMULATED: cmd_sysfs(read) FW 2.00/2.02 wall time (ms)', sys_base_ms, sys_opt_ms, 'ms'),
        ('SIMULATED honest ~1.0x: cmd_sysfs(read) FW 2.03 resp=128 (ms)', sys203_base_ms, sys203_opt_ms, 'ms'),
    ]
    for label, b_arr, o_arr, unit in rows:
        bm, biqr, bmin, bmax = _stats(b_arr)
        om, oiqr, omin, omax = _stats(o_arr)
        ratio = bm / om if om else float('inf')
        if unit == 'B':
            print(
                f'{label}\n'
                f'  Baseline: {bm:,.0f} B (IQR {biqr:,.0f}, {bmin:,.0f}..{bmax:,.0f})\n'
                f'  After PR: {om:,.0f} B (IQR {oiqr:,.0f}, {omin:,.0f}..{omax:,.0f})  -> {ratio:,.1f}x reduction'
            )
        else:
            print(
                f'{label}\n'
                f'  Baseline: {bm:.3f} ms (IQR {biqr:.3f}, {bmin:.3f}..{bmax:.3f})\n'
                f'  After PR: {om:.3f} ms (IQR {oiqr:.3f}, {omin:.3f}..{omax:.3f})  -> {ratio:.2f}x'
            )


if __name__ == '__main__':
    if '--bench' in sys.argv:
        run_benchmarks(21)
    else:
        unittest.main()
