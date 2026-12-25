"""
Pure-stdlib unittest suite for Sony Senser zero-copy transport, terminal framing,
Backup.bin checksum/tweak patching, and fast Jiritsu USB connect.

SAFETY: Hard-blocks all real USB / libusb modules in sys.modules BEFORE importing
any project module, so a physically attached Sony camera can never be accessed.
"""
from __future__ import annotations

import sys
import types

sys.dont_write_bytecode = True


def _block_real_usb(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("REAL USB BLOCKED")


def install_usb_block_stubs() -> None:
    """Stub usb.*, libusb_package (and Cryptodome if absent) before project imports."""
    stub_names = [
        "usb",
        "usb.core",
        "usb.util",
        "usb.backend",
        "usb.backend.libusb1",
        "libusb_package",
    ]
    need_crypto_stub = False
    try:
        from Cryptodome.Hash import SHA256 as _sha  # noqa: F401
    except Exception:
        try:
            from Crypto.Hash import SHA256 as _sha2  # noqa: F401
        except Exception:
            need_crypto_stub = True
            stub_names.extend(["Cryptodome", "Cryptodome.Hash", "Cryptodome.Hash.SHA256"])

    # pmca.platform.__init__ imports pmca.apk (axmlparserpy + asn1crypto); stub if absent
    # so pure-stdlib Python can import pmca.platform.backend.senser and pmca.platform.tweaks.
    try:
        import axmlparserpy.axmlprinter  # noqa: F401
    except Exception:
        stub_names.extend(["axmlparserpy", "axmlparserpy.axmlprinter"])
    try:
        import asn1crypto.cms  # noqa: F401
    except Exception:
        stub_names.extend(["asn1crypto", "asn1crypto.cms"])

    mods: dict[str, types.ModuleType] = {}
    for name in stub_names:
        mods[name] = types.ModuleType(name)

    for name in stub_names:
        if "." in name:
            parent_name, child_name = name.rsplit(".", 1)
            parent_mod = mods.get(parent_name) or sys.modules.get(parent_name)
            if parent_mod is not None:
                setattr(parent_mod, child_name, mods[name])

    usb_error_cls = type("USBError", (IOError,), {})
    mods["usb.core"].find = _block_real_usb  # type: ignore[attr-defined]
    mods["usb.core"].USBError = usb_error_cls  # type: ignore[attr-defined]
    mods["usb.util"].dispose_resources = _block_real_usb  # type: ignore[attr-defined]
    mods["usb.util"].CTRL_OUT = 0x00  # type: ignore[attr-defined]
    mods["usb.util"].CTRL_IN = 0x80  # type: ignore[attr-defined]
    mods["usb.util"].CTRL_TYPE_CLASS = 0x20  # type: ignore[attr-defined]
    mods["usb.util"].CTRL_TYPE_VENDOR = 0x40  # type: ignore[attr-defined]
    mods["usb.util"].CTRL_RECIPIENT_INTERFACE = 0x01  # type: ignore[attr-defined]
    mods["usb.util"].CTRL_RECIPIENT_OTHER = 0x03  # type: ignore[attr-defined]
    mods["usb.backend.libusb1"].get_backend = _block_real_usb  # type: ignore[attr-defined]
    mods["libusb_package"].find_library = _block_real_usb  # type: ignore[attr-defined]

    if "axmlparserpy.axmlprinter" in mods:
        mods["axmlparserpy.axmlprinter"].AXMLPrinter = object  # type: ignore[attr-defined]
    if "asn1crypto.cms" in mods:
        mods["asn1crypto.cms"].ContentInfo = object  # type: ignore[attr-defined]

    if need_crypto_stub:
        import hashlib

        mods["Cryptodome.Hash.SHA256"].new = (  # type: ignore[attr-defined]
            lambda data=b"": hashlib.sha256(data)
        )

    sys.modules.update(mods)


install_usb_block_stubs()

import array  # noqa: E402
import io  # noqa: E402
import os  # noqa: E402
import socket  # noqa: E402
import struct  # noqa: E402
import subprocess  # noqa: E402
import threading  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = REPO_ROOT / "vendor"
os.environ["PMCA_ROOT"] = str(VENDOR_DIR)
for _p in (str(REPO_ROOT), str(VENDOR_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import usb.backend.libusb1  # type: ignore  # noqa: E402
import usb.core  # type: ignore  # noqa: E402
import usb.util  # type: ignore  # noqa: E402

import jiritsu_lib  # type: ignore  # noqa: E402
from pmca.backup import (  # type: ignore  # noqa: E402
    BackupFile,
    BackupHeader,
    PropertyTableEntryV4,
    SubsystemTableEntry,
)
from pmca.platform.backend.senser import SenserPlatformBackend  # type: ignore  # noqa: E402
from pmca.platform.tweaks import TweakInterface  # type: ignore  # noqa: E402
from pmca.usb.driver.generic import GenericUsbException  # type: ignore  # noqa: E402
from pmca.usb.driver.generic.libusb import UsbBackend  # type: ignore  # noqa: E402
from pmca.usb.sony import (  # type: ignore  # noqa: E402
    SonyExtCmdCamera,
    SonySenserAuthDevice,
    SonySenserDevice,
)

BASE_COMMIT = "b3fcd71"
_BASE_MODULE_CACHE: dict[str, types.ModuleType] = {}


def load_base_module(rel_path: str, mod_name: str, pkg_name: str) -> types.ModuleType:
    """Compile and exec a file directly from git base commit b3fcd71 for wire-equivalence checks."""
    key = f"{BASE_COMMIT}:{rel_path}"
    if key in _BASE_MODULE_CACHE:
        return _BASE_MODULE_CACHE[key]
    src = subprocess.check_output(
        ["git", "show", f"{BASE_COMMIT}:{rel_path}"],
        cwd=str(REPO_ROOT),
    ).decode("utf-8-sig")
    mod = types.ModuleType(mod_name)
    mod.__file__ = str(REPO_ROOT / rel_path)
    mod.__package__ = pkg_name
    exec(compile(src, f"{BASE_COMMIT}:{rel_path}", "exec"), mod.__dict__)
    _BASE_MODULE_CACHE[key] = mod
    return mod


class RecordingSenserDriver:
    """Deterministic fake Senser driver recording every read/write call on the wire."""

    def __init__(
        self,
        pid: int = 0x0336,
        read_chunks: list[bytes] | None = None,
        packet_size: int | None = None,
        stream: bytes | None = None,
    ) -> None:
        self.pid = pid
        self.writes: list[tuple[int, bytes]] = []
        self.reads: list[tuple[int, int, int | None]] = []
        self._chunks = list(read_chunks or [])
        self._packet_size = packet_size
        self._stream = memoryview(stream) if stream is not None else None
        self._stream_pos = 0

    def reset(self) -> None:
        pass

    def getId(self) -> tuple[int, int]:
        return (0x054C, self.pid)

    def write(self, data: bytes, ep: int = 0) -> None:
        self.writes.append((ep, bytes(data)))

    def read(self, length: int, ep: int = 0, timeout: int | None = None) -> bytes:
        self.reads.append((ep, length, timeout))
        if self._chunks:
            return self._chunks.pop(0)
        if self._stream is not None:
            take = length
            if self._packet_size is not None:
                take = min(take, self._packet_size)
            end = min(self._stream_pos + take, len(self._stream))
            out = bytes(self._stream[self._stream_pos:end])
            self._stream_pos = end
            return out
        return b""


def make_senser_reply_chunks(
    seq: int,
    payload: bytes,
    response: int = 1,
    pid: int = 0x0336,
    read_pkt_size: int = 512,
) -> list[bytes]:
    """Build exact camera-to-host USB bulk IN packets matching SonySenserDevice framing."""
    hdr_struct = SonySenserDevice.SenserPacketHeader
    max_frame = SonySenserDevice.SenserMaxSize
    chunk_size = SonySenserDevice.SenserChunkSize
    min_size = 0 if pid == 0x0336 else SonySenserDevice.SenserMinSize

    chunks: list[bytes] = []
    mv = memoryview(payload)
    total = len(mv)
    offset = 0
    while True:
        rem = total - offset
        frame = bytes(mv[offset:offset + max_frame])
        hdr = hdr_struct.pack(
            size=rem,
            pFunc=0xFF01,
            sequence=seq,
            version=0,
            miconType=0,
            offsetType=0,
            response=response,
        )
        initial_extra = max(min_size - hdr_struct.size, 0)
        chunks.append(hdr + frame[:initial_extra])
        done = initial_extra
        data_len = len(frame)
        cur_chunk_len = chunk_size - min_size
        while done < data_len:
            l = min(data_len - done, cur_chunk_len)
            sub = frame[done:done + l]
            for pos in range(0, len(sub), read_pkt_size):
                chunks.append(sub[pos:pos + read_pkt_size])
            done += l
            if not (l & (SonySenserDevice.SenserMinSize - 1)):
                chunks.append(b"")  # 512-byte boundary ZLP packet
            cur_chunk_len = chunk_size
        offset += max_frame
        if rem <= max_frame:
            break
    mv.release()
    return chunks


def build_synthetic_backup_bin(
    region: bytes = b"MODEL_CE3",
    readonly_rec_limit: bool = True,
) -> bytes:
    """Build a valid Sony BK4 Backup.bin containing all TweakInterface properties."""
    props_by_sub: dict[int, dict[int, tuple[int, bytes]]] = {
        0x003C: {
            0x0373: (1 if readonly_rec_limit else 0, b"\x00"),
            0x0374: (1 if readonly_rec_limit else 0, b"\x1d"),
            0x0375: (1 if readonly_rec_limit else 0, b"\x32"),
            0x04B6: (0, struct.pack("<H", 300)),
        },
        0x0107: {
            0x0148: (0, b"\x00"),
        },
        0x010D: {
            0x008F + i: (0, b"\x01" if i % 2 == 0 else b"\x02")
            for i in range(35)
        },
        0x0164: {
            0x0001: (1, b"\x00"),
        },
    }
    num_subsystems = max(props_by_sub) + 1
    sub_entries: list[bytes] = []
    prop_entries: list[tuple[int, int, bytes]] = []  # (attr, size, val)

    for sub_id in range(num_subsystems):
        if sub_id not in props_by_sub:
            sub_entries.append(SubsystemTableEntry.pack(numProperties=0, ptr=0))
            continue
        sub_map = props_by_sub[sub_id]
        sub_num = max(sub_map) + 1
        sub_ptr = len(prop_entries)
        sub_entries.append(SubsystemTableEntry.pack(numProperties=sub_num, ptr=sub_ptr))
        for p_idx in range(sub_num):
            if p_idx in sub_map:
                attr, val = sub_map[p_idx]
                prop_entries.append((attr, len(val), val))
            else:
                prop_entries.append((0, -1, b""))

    tables_end = (
        BackupHeader.size
        + num_subsystems * SubsystemTableEntry.size
        + len(prop_entries) * PropertyTableEntryV4.size
    )
    data_offset = (tables_end + 0xFF) & ~0xFF

    data_area = bytearray()
    packed_prop_table = bytearray()
    for attr, size, val in prop_entries:
        if size < 0:
            packed_prop_table.extend(PropertyTableEntryV4.pack(attr=0, ptr=0xFFFFFFFF))
        else:
            file_off = data_offset + len(data_area)
            data_area.extend(val)
            ptr = ((size & 0xFF) << 24) | (file_off & 0xFFFFFF)
            packed_prop_table.extend(PropertyTableEntryV4.pack(attr=attr, ptr=ptr))

    # Pad data_area to a non-trivial size with varied high bytes
    while len(data_area) < 256:
        data_area.append((len(data_area) * 73 + 0xA5) & 0xFF)

    hdr_placeholder = BackupHeader.pack(
        magic=0x12345678,
        cookie=0xCAFEBABE,
        writeComp=1,
        revision=b"BK4\x00",
        numSubsystems=num_subsystems,
        numProperties=len(prop_entries),
        dataOffset=data_offset,
        dataSize=len(data_area),
        checksum=0,
        id1=0,
        version=b"2.03".ljust(0x20, b"\x00"),
        region=region.ljust(0x20, b"\x00"),
    )

    body_after_hdr = b"".join(sub_entries) + bytes(packed_prop_table)
    pad = b"\x00" * (data_offset - BackupHeader.size - len(body_after_hdr))
    raw = bytearray(hdr_placeholder + body_after_hdr + pad + bytes(data_area))
    checksum = sum(raw[:0x20]) + sum(raw[0x24:])
    raw[0x20:0x24] = struct.pack("<I", checksum)
    return bytes(raw)


class FakeEndpoint:
    def __init__(self, addr: int, attrs: int = 2) -> None:
        self.bEndpointAddress = addr
        self.bmAttributes = attrs


class FakePyUsbServiceDevice:
    """In-memory PyUSB device implementing descriptors, Senser auth, and Jiritsu health."""

    def __init__(self, pid: int = 0x0336, descriptor_len: int = 18, ctrl_exc: Exception | None = None) -> None:
        self.idVendor = 0x054C
        self.idProduct = pid
        self.default_timeout: int | None = None
        self._descriptor_len = descriptor_len
        self._ctrl_exc = ctrl_exc
        self._rx_queue: list[bytes] = []
        self.ctrl_calls: list[tuple[object, ...]] = []
        self.timeouts_seen_at_write: list[int | None] = []

    def is_kernel_driver_active(self, _interface: int) -> bool:
        return False

    def get_active_configuration(self) -> dict[tuple[int, int], list[FakeEndpoint]]:
        return {
            (0, 0): [
                FakeEndpoint(0x81, 2),
                FakeEndpoint(0x02, 2),
                FakeEndpoint(0x83, 2),
                FakeEndpoint(0x04, 2),
            ]
        }

    def ctrl_transfer(self, bmReqType: int, bReq: int, wVal: int, wIdx: int, data_or_len: object = b"", timeout: int | None = None) -> array.array:
        self.ctrl_calls.append((bmReqType, bReq, wVal, wIdx, data_or_len, timeout))
        if bmReqType == 0x80 and bReq == 0x06:
            if self._ctrl_exc is not None:
                raise self._ctrl_exc
            return array.array("B", b"\x12\x01" + b"\x00" * max(0, self._descriptor_len - 2))
        return array.array("B", b"")

    def write(self, ep: int, data: bytes) -> int:
        self.timeouts_seen_at_write.append(self.default_timeout)
        raw = bytes(data)
        auth_pkt = SonySenserAuthDevice.AuthPacket
        senser_hdr = SonySenserDevice.SenserPacketHeader
        if len(raw) == auth_pkt.size:
            pkt = auth_pkt.unpack(raw)
            cmd = (~pkt.cmd) & 0xFFFF
            if cmd == 1:
                self._rx_queue.append(
                    auth_pkt.pack(cmd=(~2) & 0xFFFF, salt=0, data=b"ABCD".ljust(0x200, b"\x00"))
                )
            elif cmd == 3:
                self._rx_queue.append(
                    auth_pkt.pack(cmd=(~4) & 0xFFFF, salt=0, data=b"\x00" * 0x200)
                )
            elif cmd == 5:
                self._rx_queue.append(
                    auth_pkt.pack(cmd=(~6) & 0xFFFF, salt=0, data=b"\x01".ljust(0x200, b"\x00"))
                )
        elif len(raw) >= senser_hdr.size:
            hdr = senser_hdr.unpack(raw)
            # Reply OK status=0 (4-byte uint32 0) for Jiritsu 0x40 health query
            payload = struct.pack("<I", 0)
            resp_hdr = senser_hdr.pack(
                size=len(payload),
                pFunc=hdr.pFunc,
                sequence=hdr.sequence,
                version=0,
                miconType=0,
                offsetType=0,
                response=0,
            )
            self._rx_queue.append(resp_hdr)
            self._rx_queue.append(payload)
        return len(raw)

    def read(self, ep: int, length: int, timeout: int | None = None) -> array.array:
        if not self._rx_queue:
            raise usb.core.USBError("Queue empty")
        chunk = self._rx_queue.pop(0)
        if len(chunk) > length:
            self._rx_queue.insert(0, chunk[length:])
            chunk = chunk[:length]
        return array.array("B", chunk)


class TestUsbSafetyBlock(unittest.TestCase):
    def test_real_usb_is_hard_blocked(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.core.find(find_all=True)
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.backend.libusb1.get_backend()


class TestSonySenserWireEquivalence(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.base_sony = load_base_module(
            "vendor/pmca/usb/sony.py", "pmca.usb._base_sony", "pmca.usb"
        )

    def _run_send_pair(self, payload: bytes | bytearray, pid: int = 0x0336, reply_payload: bytes = b"OK") -> tuple[RecordingSenserDriver, RecordingSenserDriver, tuple[int, bytes], tuple[int, bytes]]:
        chunks_base = make_senser_reply_chunks(1, reply_payload, response=1, pid=pid)
        chunks_new = make_senser_reply_chunks(1, reply_payload, response=1, pid=pid)

        drv_base = RecordingSenserDriver(pid=pid, read_chunks=chunks_base)
        drv_new = RecordingSenserDriver(pid=pid, read_chunks=chunks_new)

        dev_base = self.base_sony.SonySenserDevice(drv_base)
        dev_new = SonySenserDevice(drv_new)

        res_base = dev_base.sendSenserPacket(0xFF01, bytes(payload))
        res_new = dev_new.sendSenserPacket(0xFF01, payload)
        self.assertEqual(dev_base._sequence, dev_new._sequence)
        return drv_base, drv_new, res_base, res_new

    def test_sendSenserPacket_multiframe_over_2mb(self) -> None:
        # 2 * 1 MiB + 37,913 bytes => 3 Senser frames with remaining size headers
        payload = (b"0123456789abcdef" * 133442)[: 2 * 0x100000 + 37913]
        reply = (b"fedcba9876543210" * 4500)[: 0x10500]  # multi-chunk + ZLP boundary
        drv_base, drv_new, res_base, res_new = self._run_send_pair(payload, pid=0x0336, reply_payload=reply)
        self.assertEqual(res_base, res_new)
        self.assertEqual(len(drv_new.writes), 3)
        self.assertEqual(drv_base.writes, drv_new.writes)
        self.assertEqual(drv_base.reads, drv_new.reads)

        # Verify Sony Senser multi-frame wire invariant: header.size == remaining payload bytes
        hdr_s = SonySenserDevice.SenserPacketHeader
        expected_remaining = [len(payload), len(payload) - 0x100000, len(payload) - 2 * 0x100000]
        for idx, (_, raw_pkt) in enumerate(drv_new.writes):
            hdr = hdr_s.unpack(raw_pkt)
            self.assertEqual(hdr.size, expected_remaining[idx])
            self.assertEqual(hdr.sequence, 1)

        # Multi-frame (>1 MiB) incoming response + oData streaming equivalence
        big_reply = (b"response-chunk-data!" * 55000)[: 0x100000 + 4096]
        out_b = io.BytesIO()
        out_n = io.BytesIO()
        drv_rb = RecordingSenserDriver(
            pid=0x0336,
            read_chunks=make_senser_reply_chunks(1, big_reply, response=1, pid=0x0336, read_pkt_size=4096),
        )
        drv_rn = RecordingSenserDriver(
            pid=0x0336,
            read_chunks=make_senser_reply_chunks(1, big_reply, response=1, pid=0x0336, read_pkt_size=4096),
        )
        res_rb = self.base_sony.SonySenserDevice(drv_rb).sendSenserPacket(0xFF03, b"req", oData=out_b)
        res_rn = SonySenserDevice(drv_rn).sendSenserPacket(0xFF03, b"req", oData=out_n)
        self.assertEqual(res_rb, (1, None))
        self.assertEqual(res_rb, res_rn)
        self.assertEqual(out_b.getvalue(), big_reply)
        self.assertEqual(out_b.getvalue(), out_n.getvalue())
        self.assertEqual(drv_rb.writes, drv_rn.writes)
        self.assertEqual(drv_rb.reads, drv_rn.reads)

    def test_sendSenserPacket_exact_1mb_and_2mb_boundaries(self) -> None:
        for n_frames in (1, 2):
            payload = bytes([(i * 31) & 0xFF for i in range(4096)]) * (256 * n_frames)
            self.assertEqual(len(payload), n_frames * 0x100000)
            drv_base, drv_new, res_base, res_new = self._run_send_pair(payload, pid=0x02A9, reply_payload=b"R" * 1024)
            self.assertEqual(res_base, res_new)
            self.assertEqual(len(drv_new.writes), n_frames)
            self.assertEqual(drv_base.writes, drv_new.writes)
            self.assertEqual(drv_base.reads, drv_new.reads)

    def test_sendSenserPacket_empty_payload_sends_header_instead_of_skipping(self) -> None:
        # Base b3fcd71 skipped the write loop on b'' and hung waiting to read a reply.
        drv_base = RecordingSenserDriver(
            pid=0x0336,
            read_chunks=make_senser_reply_chunks(1, b"PONG", response=0, pid=0x0336),
        )
        dev_base = self.base_sony.SonySenserDevice(drv_base)
        dev_base.sendSenserPacket(0x0040, b"")
        self.assertEqual(drv_base.writes, [])

        # Branch sends one 12-byte SenserPacketHeader with size=0.
        drv_new = RecordingSenserDriver(
            pid=0x0336,
            read_chunks=make_senser_reply_chunks(1, b"PONG", response=0, pid=0x0336),
        )
        dev_new = SonySenserDevice(drv_new)
        resp, out = dev_new.sendSenserPacket(0x0040, b"")
        self.assertEqual((resp, out), (0, b"PONG"))
        self.assertEqual(len(drv_new.writes), 1)
        ep, pkt = drv_new.writes[0]
        self.assertEqual(ep, 0)
        self.assertEqual(len(pkt), SonySenserDevice.SenserPacketHeader.size)
        hdr = SonySenserDevice.SenserPacketHeader.unpack(pkt)
        self.assertEqual(hdr.size, 0)
        self.assertEqual(hdr.pFunc, 0x0040)
        self.assertEqual(hdr.sequence, 1)
        self.assertEqual(dev_new._sequence, 2)

    def test_readAll_packet_sizes_exact_partial_and_empty_error(self) -> None:
        sample = bytes([(i * 17 + 3) & 0xFF for i in range(0x8000 + 333)])

        # 64 B packets, 512 B packets, and exact single-shot read
        for pkt_size in (64, 512, len(sample)):
            drv_b = RecordingSenserDriver(packet_size=pkt_size, stream=sample)
            drv_n = RecordingSenserDriver(packet_size=pkt_size, stream=sample)
            out_b = self.base_sony.SonySenserDevice(drv_b)._readAll(len(sample))
            out_n = SonySenserDevice(drv_n)._readAll(len(sample))
            self.assertEqual(out_n, sample)
            self.assertEqual(out_b, out_n)
            self.assertEqual(drv_b.reads, drv_n.reads)

        # Irregular partial USB chunks
        irregular = [sample[0:1], sample[1:19], sample[19:83], sample[83:595], sample[595:1000]]
        drv_b = RecordingSenserDriver(read_chunks=list(irregular))
        drv_n = RecordingSenserDriver(read_chunks=list(irregular))
        self.assertEqual(
            self.base_sony.SonySenserDevice(drv_b)._readAll(1000),
            SonySenserDevice(drv_n)._readAll(1000),
        )

        # Zero-length _readAll(0)
        drv_zero = RecordingSenserDriver()
        self.assertEqual(SonySenserDevice(drv_zero)._readAll(0), b"")
        self.assertEqual(drv_zero.reads, [])

        # Dropped connection / ZLP empty read b'' must raise GenericUsbException immediately
        drv_drop = RecordingSenserDriver(read_chunks=[b"abc", b""])
        with self.assertRaises(GenericUsbException):
            SonySenserDevice(drv_drop)._readAll(10)
        self.assertEqual(len(drv_drop.reads), 2)

        # Defensive oversized read guard (pos + len(chunk) > n)
        drv_over = RecordingSenserDriver(read_chunks=[b"0123456789ABCDEF"])
        with self.assertRaises(GenericUsbException):
            SonySenserDevice(drv_over)._readAll(8)

    def test_writeTerminal_wire_equivalence(self) -> None:
        cases = [
            b"",
            b"x",
            b"A" * 63,
            b"B" * 64,
            bytes(range(128)) + b"tail-bytes",
            bytes([(i * 13) & 0xFF for i in range(4115)]),
        ]
        for payload in cases:
            drv_b = RecordingSenserDriver()
            drv_n = RecordingSenserDriver()
            self.base_sony.SonySenserDevice(drv_b).writeTerminal(payload)
            SonySenserDevice(drv_n).writeTerminal(payload)
            self.assertEqual(drv_b.writes, drv_n.writes)
            self.assertTrue(all(ep == 1 and 0 < len(chunk) <= 0x40 for ep, chunk in drv_n.writes))
            self.assertEqual(b"".join(chunk for _, chunk in drv_n.writes), payload)

    def test_getUsageLog_wire_equivalence(self) -> None:
        class FakeExtCmdDev:
            def __init__(self, chunks: list[bytes]) -> None:
                self._chunks = list(chunks)
                self.calls: list[tuple[int, int, int]] = []

            def sendSonyExtCommand(self, cmd_group: int, data: bytes, buf_size: int) -> bytes:
                hdr = SonyExtCmdCamera.ExtCmdHeader.unpack(data)
                self.calls.append((cmd_group, hdr.cmd, buf_size))
                if (cmd_group, hdr.cmd) == SonyExtCmdCamera.SONY_CMD_KikiLogSender_InitKikiLog:
                    body = b""
                else:
                    rem = len(self._chunks) - 1
                    chunk = self._chunks.pop(0)
                    seq = len(self.calls) - 1
                    body = (
                        SonyExtCmdCamera.DataTransferHeader.pack(
                            sequence=seq, remaining=rem, dataSize=len(chunk)
                        )
                        + chunk
                        + b"\xEE" * 29  # trailing buffer padding beyond header.dataSize
                    )
                resp_hdr = SonyExtCmdCamera.ExtCmdHeader.pack(
                    dataSize=len(body), cmd=hdr.cmd, direction=1
                )
                return (resp_hdr + body).ljust(buf_size, b"\x00")

        chunks = [f"log-entry-{i:03d}\n".encode("ascii") * (i + 1) for i in range(12)]
        dev_b = FakeExtCmdDev(chunks)
        dev_n = FakeExtCmdDev(chunks)
        out_b = self.base_sony.SonyExtCmdCamera(dev_b).getUsageLog()
        out_n = SonyExtCmdCamera(dev_n).getUsageLog()
        self.assertEqual(out_n, b"".join(chunks))
        self.assertEqual(out_b, out_n)
        self.assertEqual(dev_b.calls, dev_n.calls)


class TestBackupChecksumAndTweaks(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.base_backup = load_base_module(
            "vendor/pmca/backup/__init__.py", "pmca.backup._base_init", "pmca.backup"
        )
        cls.base_tweaks = load_base_module(
            "vendor/pmca/platform/tweaks.py", "pmca.platform._base_tweaks", "pmca.platform"
        )

    def test_calcChecksum_exact_integer_equivalence(self) -> None:
        raw = bytearray(build_synthetic_backup_bin())
        bf_b = self.base_backup.BackupFile(io.BytesIO(raw))
        bf_n = BackupFile(io.BytesIO(raw))
        self.assertEqual(bf_b._calcChecksum(), bf_n._calcChecksum())

        # Mutate payload + checksum slot [0x20:0x24] with non-zero bytes (0xFF, 0x80, 0x01, 0x7F)
        mutated = bytearray(raw)
        mutated[0x20:0x24] = b"\xff\x80\x01\x7f"
        mutated[-10:] = b"\xff" * 10
        bf_b.file = io.BytesIO(mutated)
        bf_n.file = io.BytesIO(mutated)
        cs_b = bf_b._calcChecksum()
        cs_n = bf_n._calcChecksum()
        self.assertIs(type(cs_n), int)
        self.assertEqual(cs_b, cs_n)

        # Edge lengths around 0x20..0x24 when _calcChecksum is called directly
        for edge_len in (0, 0x1F, 0x20, 0x22, 0x24, 0x25, 4096):
            buf = bytes([(i * 97 + 0x7F) & 0xFF for i in range(edge_len)])
            bf_b.file = io.BytesIO(buf)
            bf_b.size = edge_len
            bf_n.file = io.BytesIO(buf)
            bf_n.size = edge_len
            self.assertEqual(bf_b._calcChecksum(), bf_n._calcChecksum())

    def test_tweak_interface_apply_reuses_backup_patch_without_second_download(self) -> None:
        class FakeBackupBackend:
            def __init__(self, initial: bytes) -> None:
                self.data = initial
                self.get_calls = 0
                self.set_calls = 0

            def getBackupData(self) -> bytes:
                self.get_calls += 1
                return self.data

            def setBackupData(self, new_data: bytes) -> None:
                self.set_calls += 1
                self.data = bytes(new_data)

        init_bin = build_synthetic_backup_bin(readonly_rec_limit=True)
        be_base = FakeBackupBackend(init_bin)
        be_new = FakeBackupBackend(init_bin)

        ti_base = self.base_tweaks.TweakInterface(be_base)
        ti_new = TweakInterface(be_new)
        self.assertEqual(be_base.get_calls, 1)
        self.assertEqual(be_new.get_calls, 1)

        for ti in (ti_base, ti_new):
            ti.setEnabled("recLimit", True)
            ti.setEnabled("palNtscSelector", True)
            ti.setEnabled("language", True)

        gets_before_apply_new = be_new.get_calls
        ti_base.apply()
        ti_new.apply()

        # Byte-for-byte identical patched Backup.bin (including protection id1=1 and checksum)
        self.assertEqual(be_base.data, be_new.data)
        self.assertEqual(BackupFile(io.BytesIO(be_new.data)).getId1(), 1)
        # Branch eliminates the redundant pre-apply Backup.bin download (-1 getBackupData call)
        self.assertEqual(gets_before_apply_new, 1)
        self.assertEqual(be_new.get_calls, be_base.get_calls - 1)
        self.assertEqual(be_new.set_calls, be_base.set_calls)


class TestSenserTerminalTransfer(unittest.TestCase):
    def test_4kb_burst_drained_before_idle_read_and_empty_read_skips_sendall(self) -> None:
        drv = RecordingSenserDriver()
        senser_dev = SonySenserDevice(drv)

        read_calls = 0
        camera_outputs = [b"", b"cam-ready\n", b""]

        def fake_read_terminal() -> bytes:
            nonlocal read_calls
            idx = read_calls
            read_calls += 1
            return camera_outputs[idx] if idx < len(camera_outputs) else b""

        senser_dev.readTerminal = fake_read_terminal  # type: ignore[method-assign]
        camera_wrapper = types.SimpleNamespace(dev=senser_dev)
        backend = SenserPlatformBackend(camera_wrapper)

        srv_raw, cli = socket.socketpair()
        recv_sizes: list[int] = []
        sendall_payloads: list[bytes] = []
        writes_at_first_read: list[int] = []

        orig_read_terminal = senser_dev.readTerminal

        def tracking_read_terminal() -> bytes:
            if not writes_at_first_read:
                writes_at_first_read.append(sum(len(c) for _, c in drv.writes))
            return orig_read_terminal()

        senser_dev.readTerminal = tracking_read_terminal  # type: ignore[method-assign]

        class SpyConn:
            def __init__(self, sock: socket.socket) -> None:
                self._sock = sock

            def fileno(self) -> int:
                return self._sock.fileno()

            def recv(self, bufsize: int) -> bytes:
                recv_sizes.append(bufsize)
                return self._sock.recv(bufsize)

            def sendall(self, data: bytes) -> None:
                sendall_payloads.append(bytes(data))
                self._sock.sendall(data)

            def close(self) -> None:
                self._sock.close()

        burst = bytes([(i * 29 + 7) & 0xFF for i in range(4096)])
        cli.sendall(burst)

        t = threading.Thread(target=backend.transferSenserTerminal, args=(SpyConn(srv_raw),))
        t.start()

        # Receive the single non-empty camera output, then close write half
        echoed = cli.recv(64)
        cli.shutdown(socket.SHUT_WR)
        t.join(timeout=2.0)
        cli.close()
        self.assertFalse(t.is_alive())

        # Verified: 4096-byte recv buffer used, entire 4 KB burst framed into 64x64 B EP1 writes
        # BEFORE readTerminal() was called, and empty b'' reads NEVER triggered sendall(b'').
        self.assertTrue(all(sz == 4096 for sz in recv_sizes))
        self.assertEqual(writes_at_first_read, [4096])
        self.assertEqual(len(drv.writes), 64)
        self.assertEqual(b"".join(chunk for _, chunk in drv.writes), burst)
        self.assertEqual(sendall_payloads, [b"cam-ready\n"])
        self.assertEqual(echoed, b"cam-ready\n")

        # None conn is a safe no-op
        backend.transferSenserTerminal(None)


class TestLibusbTimeoutAndJiritsuFastConnect(unittest.TestCase):
    def setUp(self) -> None:
        jiritsu_lib._BACKEND = None

    def tearDown(self) -> None:
        jiritsu_lib._BACKEND = None

    def test_usb_backend_preserves_custom_timeout_and_defaults_unset_to_5000(self) -> None:
        base_libusb = load_base_module(
            "vendor/pmca/usb/driver/generic/libusb.py",
            "pmca.usb.driver.generic._base_libusb",
            "pmca.usb.driver.generic",
        )
        with mock.patch.object(usb.util, "dispose_resources", lambda _d: None):
            dev_custom = FakePyUsbServiceDevice()
            dev_custom.default_timeout = 15000
            be = UsbBackend(dev_custom)
            self.assertEqual(be.dev.default_timeout, 15000)

            # Base b3fcd71 clobbered 15000 back to 5000
            dev_clobbered = FakePyUsbServiceDevice()
            dev_clobbered.default_timeout = 15000
            be_old = base_libusb.UsbBackend(dev_clobbered)
            self.assertEqual(be_old.dev.default_timeout, 5000)

            # Unset / None / 0 still get the 5000 ms default
            for initial in (None, 0):
                d = FakePyUsbServiceDevice()
                d.default_timeout = initial
                self.assertEqual(UsbBackend(d).dev.default_timeout, 5000)

            class NoTimeoutAttrDev:
                pass

            d_no_attr = NoTimeoutAttrDev()
            self.assertEqual(UsbBackend(d_no_attr).dev.default_timeout, 5000)
            del be, be_old, d_no_attr

    def test_libusb_backend_lazy_cache_and_none_handling(self) -> None:
        sentinel_backend = object()
        returns = [None, sentinel_backend, object()]
        calls = 0

        def fake_get_backend(**_kw: object) -> object:
            nonlocal calls
            calls += 1
            return returns.pop(0)

        with mock.patch.object(usb.backend.libusb1, "get_backend", fake_get_backend):
            self.assertIsNone(jiritsu_lib.libusb_backend())
            self.assertEqual(calls, 1)
            self.assertIs(jiritsu_lib.libusb_backend(), sentinel_backend)
            self.assertEqual(calls, 2)
            # Cached on subsequent calls
            self.assertIs(jiritsu_lib.libusb_backend(), sentinel_backend)
            self.assertIs(jiritsu_lib.libusb_backend(), sentinel_backend)
            self.assertEqual(calls, 2)

    def test_present_scans_usb_in_single_pass(self) -> None:
        find_calls: list[dict[str, object]] = []
        fake_be = object()

        def fake_find(**kwargs: object) -> list[object]:
            find_calls.append(kwargs)
            return [
                FakePyUsbServiceDevice(pid=jiritsu_lib.SVC_PID),
                FakePyUsbServiceDevice(pid=0x0994),
                FakePyUsbServiceDevice(pid=jiritsu_lib.MSC_PID),
            ]

        with mock.patch.object(usb.backend.libusb1, "get_backend", return_value=fake_be), \
             mock.patch.object(usb.core, "find", fake_find):
            pids = jiritsu_lib.present()

        self.assertEqual(pids, [jiritsu_lib.MSC_PID, jiritsu_lib.SVC_PID])
        self.assertEqual(len(find_calls), 1)
        self.assertEqual(find_calls[0]["idVendor"], 0x054C)
        self.assertTrue(find_calls[0]["find_all"])
        self.assertIs(find_calls[0]["backend"], fake_be)

    def test_probe_usb_state_disposes_handle_and_ignores_dispose_errors(self) -> None:
        disposed: list[object] = []

        err_no_drv = usb.core.USBError("not supported")
        err_no_drv.errno = -12  # type: ignore[attr-defined]

        cases = [
            (FakePyUsbServiceDevice(descriptor_len=18), "ok", False),
            (FakePyUsbServiceDevice(descriptor_len=8), "hung", False),
            (FakePyUsbServiceDevice(ctrl_exc=NotImplementedError()), "no_driver", False),
            (FakePyUsbServiceDevice(ctrl_exc=err_no_drv), "no_driver", True),
        ]
        for dev, expected_state, raise_on_dispose in cases:
            def fake_dispose(d: object, should_raise: bool = raise_on_dispose) -> None:
                disposed.append(d)
                if should_raise:
                    raise RuntimeError("dispose failed")

            with mock.patch.object(usb.backend.libusb1, "get_backend", return_value=object()), \
                 mock.patch.object(usb.core, "find", return_value=[dev]), \
                 mock.patch.object(usb.util, "dispose_resources", fake_dispose):
                state = jiritsu_lib.probe_usb_state(jiritsu_lib.SVC_PID)
            self.assertEqual(state, expected_state)
            self.assertIs(disposed[-1], dev)

    def test_wait_for_50ms_polling_single_int_and_multi_pid_collections(self) -> None:
        fake_now = [0.0]
        sleeps: list[float] = []
        svc_dev = FakePyUsbServiceDevice(pid=jiritsu_lib.SVC_PID)

        def fake_time() -> float:
            return fake_now[0]

        def fake_sleep(dt: float) -> None:
            sleeps.append(dt)
            fake_now[0] += dt

        def fake_find(**kwargs: object) -> list[object]:
            if fake_now[0] < 0.12:
                return []
            req_pid = kwargs.get("idProduct")
            if req_pid is None or req_pid == jiritsu_lib.SVC_PID:
                return [svc_dev]
            return []

        for target in (
            jiritsu_lib.SVC_PID,
            (jiritsu_lib.SVC_PID, jiritsu_lib.MSC_PID),
            {jiritsu_lib.MSC_PID, jiritsu_lib.SVC_PID},
        ):
            fake_now[0] = 0.0
            sleeps.clear()
            with mock.patch.object(usb.backend.libusb1, "get_backend", return_value=object()), \
                 mock.patch.object(usb.core, "find", fake_find), \
                 mock.patch.object(jiritsu_lib.time, "time", fake_time), \
                 mock.patch.object(jiritsu_lib.time, "sleep", fake_sleep):
                found = jiritsu_lib.wait_for(target, 5.0)
            self.assertIs(found, svc_dev)
            self.assertEqual(sleeps, [0.05, 0.05, 0.05])
            self.assertAlmostEqual(fake_now[0], 0.15, places=6)

    def test_connect_hardened_wakes_immediately_when_0x0336_appears_and_keeps_15s_timeout(self) -> None:
        base_jl = load_base_module(
            "vendor/jiritsu_lib.py", "_base_jiritsu_lib", ""
        )

        def run_scenario(jl_mod: types.ModuleType, attempts: int = 2, appear_at: float = 0.12) -> tuple[bool, float, FakePyUsbServiceDevice]:
            fake_now = [0.0]
            svc_dev = FakePyUsbServiceDevice(pid=0x0336)

            def fake_time() -> float:
                return fake_now[0]

            def fake_sleep(dt: float) -> None:
                fake_now[0] += dt

            def fake_find(**kwargs: object) -> list[object]:
                if fake_now[0] < appear_at:
                    return []
                req_pid = kwargs.get("idProduct")
                if req_pid is None or req_pid == 0x0336:
                    return [svc_dev]
                return []

            if hasattr(jl_mod, "_BACKEND"):
                jl_mod._BACKEND = None

            with mock.patch.dict(os.environ, {"CAM_USB_TIMEOUT": "15000"}), \
                 mock.patch.object(usb.backend.libusb1, "get_backend", return_value=object()), \
                 mock.patch.object(usb.core, "find", fake_find), \
                 mock.patch.object(usb.util, "dispose_resources", lambda _d: None), \
                 mock.patch.object(jl_mod.time, "time", fake_time), \
                 mock.patch.object(jl_mod.time, "sleep", fake_sleep):
                conn = jl_mod.connect_hardened(attempts=attempts, timeout=30, verbose=False, verify=True)
                ok = conn is not None
                del conn
            return ok, fake_now[0], svc_dev

        ok_base_2, elapsed_base, _ = run_scenario(base_jl, attempts=2, appear_at=0.12)
        ok_base_1, elapsed_base_1, _ = run_scenario(base_jl, attempts=1, appear_at=0.12)
        ok_new_1, elapsed_new, svc_new = run_scenario(jiritsu_lib, attempts=1, appear_at=0.12)

        self.assertTrue(ok_base_2)
        self.assertFalse(ok_base_1)  # Base failed outright on 1 attempt despite 0x0336 appearing at 120 ms
        self.assertAlmostEqual(elapsed_base_1, 15.0, places=6)
        self.assertGreaterEqual(elapsed_base, 15.0)
        # Branch woke on the 3rd 50ms poll (150 ms) on attempt 1 and preserved CAM_USB_TIMEOUT=15000!
        self.assertTrue(ok_new_1)
        self.assertAlmostEqual(elapsed_new, 0.15, places=6)
        self.assertEqual(svc_new.default_timeout, 15000)
        self.assertTrue(all(t == 15000 for t in svc_new.timeouts_seen_at_write))


if __name__ == "__main__":
    unittest.main()
