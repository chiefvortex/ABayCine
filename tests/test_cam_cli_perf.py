"""
Pure-stdlib unittest and benchmark suite for vendor/cam.py diagnostics & partition verification.

SAFETY: Hard-blocks all real USB / libusb modules in sys.modules BEFORE importing any project
code so a physically attached camera or USB device can never be probed or touched.
"""
from __future__ import annotations

import sys
import types


def _block_real_usb(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("REAL USB BLOCKED")


def install_usb_block_stubs() -> None:
    """Stub usb / libusb_package in sys.modules before importing project modules."""
    stub_names = [
        "usb",
        "usb.core",
        "usb.util",
        "usb.backend",
        "usb.backend.libusb1",
        "libusb_package",
    ]
    try:
        import Cryptodome.Hash.SHA256  # noqa: F401
    except Exception:
        stub_names.extend(["Cryptodome", "Cryptodome.Hash", "Cryptodome.Hash.SHA256"])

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
    mods["usb.backend.libusb1"].get_backend = _block_real_usb  # type: ignore[attr-defined]
    mods["libusb_package"].find_library = _block_real_usb  # type: ignore[attr-defined]
    if "Cryptodome.Hash.SHA256" in mods:
        mods["Cryptodome.Hash.SHA256"].new = _block_real_usb  # type: ignore[attr-defined]

    sys.modules.update(mods)


install_usb_block_stubs()

import contextlib  # noqa: E402
import hashlib  # noqa: E402
import io  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import shlex  # noqa: E402
import shutil  # noqa: E402
import statistics  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = REPO_ROOT / "vendor"
os.environ["PMCA_ROOT"] = str(VENDOR_DIR)
for _p in (str(REPO_ROOT), str(VENDOR_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import jiritsu_lib  # type: ignore  # noqa: E402
import vendor.cam as cam  # type: ignore  # noqa: E402


def stock_count_and_sample_diffs(
    a: bytes, b: bytes, max_samples: int = 32
) -> tuple[int, list[tuple[int, int, int]]]:
    """Reference byte-by-byte diff counter + sampler matching stock Python loop semantics."""
    cnt = abs(len(a) - len(b))
    samples: list[tuple[int, int, int]] = []
    n = min(len(a), len(b))
    for i in range(n):
        ba = a[i]
        bb = b[i]
        if ba != bb:
            cnt += 1
            if len(samples) < max_samples:
                samples.append((i, ba, bb))
    return cnt, samples


def stock_cmd_diff_format(remote_a: str, a: bytes, remote_b: str, b: bytes) -> str:
    """Exact output logic of base b3fcd71 cmd_diff (plus safe guard when ranges is empty)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        print(f"A {remote_a}  {len(a)}B  md5={cam.md5(a)}")
        print(f"B {remote_b}  {len(b)}B  md5={cam.md5(b)}")
        if a == b:
            print("")
            return buf.getvalue()
        if len(a) != len(b):
            print(f": {len(a)} vs {len(b)}")
        n = min(len(a), len(b))
        ranges: list[tuple[int, int]] = []
        start = None
        for i in range(n):
            if a[i] != b[i]:
                if start is None:
                    start = i
            elif start is not None:
                ranges.append((start, i - 1))
                start = None
        if start is not None:
            ranges.append((start, n - 1))
        total = sum(e - s + 1 for s, e in ranges)
        print(f" {total}B {len(ranges)} ")
        if not ranges:
            return buf.getvalue()
        for s, e in ranges[:20]:
            print(f"  0x{s:08x}..0x{e:08x} ({e-s+1}B)")
        if len(ranges) > 20:
            print(f"    {len(ranges)-20} ")
        s = ranges[0][0]
        lo = max(0, s - 16)
        hi = min(n, s + 48)
        print(f"\n 0x{lo:x}:")
        for i in range(lo, hi, 16):
            aa = a[i : i + 16]
            bb = b[i : i + 16]
            mark = " " if aa == bb else "*"
            print(f"{mark} {i:08x}  {aa.hex():<32}  {bb.hex()}")
    return buf.getvalue()


class FakeCameraHarness:
    """
    Deterministic in-memory Sony camera USB/Jiritsu + BusyBox shell simulator.
    Models FW 2.02 (0xff01 enabled) and FW 2.03 (0xff01 returning resp=128),
    block devices (major/minor '93, 15' in ls -l), symlinks, non-seekable /proc
    files, missing files, dropped shell frames, and USB/NAND latency accounting.
    """

    # Explicit simulation model assumptions for SIMULATED benchmarks:
    # - sh() round-trip overhead: 1.45s stock (0.9s initial sleep + 0.5s poll + RPCs)
    # - USB RPC overhead: 1.5 ms per control/Senser packet
    # - USB bulk transfer rate: 18 MB/s (18 * 1024 * 1024 B/s)
    # - On-camera NAND sequential read rate (md5sum / dd bs>=512): 45 MB/s
    # - On-camera ARM syscall cost (dd bs=1): 2.5 us per read+write pair
    SIM_SH_LATENCY_S = 1.45
    SIM_RPC_LATENCY_S = 0.0015
    SIM_USB_BW_BPS = 18.0 * 1024 * 1024
    SIM_NAND_BW_BPS = 45.0 * 1024 * 1024
    SIM_SYSCALL_PAIR_S = 2.5e-6

    def __init__(self, fw203: bool = False) -> None:
        self.fw203 = fw203
        self.files: dict[str, bytes] = {
            "/version.txt": b"2.03\n" if fw203 else b"2.02\n",
            "/tmp/jiritsu/tmmc.jit": b"JIRITSU_TMMC_OK!",
            "/tmp/jiritsu/libJit.so": b"\x7fELF_JIT_PAYLOAD" * 64,
            "/usr/bin/im.elf": b"\x7fELF" + b"I" * (14 * 1024 * 1024 - 4),
            "/usr/lib/libJiritsu.so.1": b"\x7fELF" + b"J" * (512 * 1024 - 4),
            "/etc/ld.so.preload": b"",
            "/bin/busybox": b"\x7fELF_BUSYBOX",
            "/setting/Backup.bin": b"SET_A" * 200,
            "/system/init.sh": b"#!/bin/sh\n",
            "/log/AccessLog.dat": b"LOG_LINE_012345\n" * 64,
        }
        # Symlink target map: link_path -> target_path
        self.symlinks: dict[str, str] = {
            "/usr/lib/libJiritsu.so": "/usr/lib/libJiritsu.so.1",
        }
        # Block devices: dev_name -> (major, minor, size_bytes, header_bytes_or_full_blob)
        self.block_devs: dict[str, tuple[int, int, int, bytes]] = {}
        for idx, (dev, (sz, _note)) in enumerate(cam.PARTS.items(), start=1):
            hdr = hashlib.sha256(dev.encode()).digest()[:16]
            self.block_devs[dev] = (93, idx, sz, hdr)
        # Optional full partition contents for verify/hex/parts tests
        self.partition_blobs: dict[str, bytes] = {}
        # Non-seekable virtual /proc files: path -> bytes (ls -l size is 0, dd skip>0 fails)
        self.nonseekable_files: dict[str, bytes] = {
            "/proc/mounts": b"/dev/nflasha7 / ext2 ro 0 0\n/dev/nflasha15 /usr ext2 ro 0 0\n",
            "/proc/meminfo": b"MemTotal:         512000 kB\nMemFree:          128000 kB\n",
            "/proc/1/cmdline": b"/sbin/init\x00",
        }
        self.sysfs_files: dict[str, bytes] = {
            "/sys/module/liro/refcnt": b"1\n",
        }
        self.has_md5sum = True
        self.drop_next_sh: tuple[int, str] | None = None
        self.truncate_snapshot_after: int | None = None
        self.snap_overrides: dict[str, tuple[int, str]] = {}

        # Telemetry counters
        self.reset_stats()

    def reset_stats(self) -> None:
        self.sh_calls: list[str] = []
        self.read_calls: list[str] = []
        self.delete_calls: list[str] = []
        self.usb_rx_bytes = 0
        self.usb_tx_bytes = 0
        self.usb_rpcs = 0
        self.dd_ops = 0
        self.sim_time_s = 0.0

    def set_partition_blob(self, dev: str, blob: bytes, in_proc_partitions: bool = True) -> None:
        maj, minor, _old_sz, _old_hdr = self.block_devs.get(dev, (93, 99, len(blob), blob[:16]))
        self.block_devs[dev] = (maj, minor, len(blob), blob[:16])
        self.partition_blobs[dev] = blob
        if not in_proc_partitions:
            self._hidden_from_proc_partitions.add(dev)

    @property
    def _hidden_from_proc_partitions(self) -> set[str]:
        if not hasattr(self, "_hidden_proc_set"):
            self._hidden_proc_set: set[str] = set()
        return self._hidden_proc_set

    def proc_partitions_text(self) -> str:
        lines = ["major minor  #blocks  name", ""]
        for dev, (maj, minor, sz, _hdr) in self.block_devs.items():
            if dev in self._hidden_from_proc_partitions:
                continue
            lines.append(f"  {maj:2d}     {minor:3d}  {sz // 1024:9d} {dev}")
        return "\n".join(lines) + "\n"

    def _resolve_bytes(self, path: str, follow_symlinks: bool = True) -> bytes | None:
        if follow_symlinks and path in self.symlinks:
            path = self.symlinks[path]
        if path == "/proc/partitions":
            return self.proc_partitions_text().encode("utf-8")
        if path.startswith("/sys/class/block/") and path.endswith("/size"):
            dev = path.split("/")[4]
            if dev in self.block_devs:
                return f"{self.block_devs[dev][2] // 512}\n".encode("ascii")
            return None
        if path in self.files:
            return self.files[path]
        if path in self.nonseekable_files:
            return self.nonseekable_files[path]
        if path in self.sysfs_files:
            return self.sysfs_files[path]
        if path.startswith("/dev/"):
            dev = path[5:]
            if dev in self.partition_blobs:
                return self.partition_blobs[dev]
            if dev in self.block_devs:
                _maj, _min, sz, hdr = self.block_devs[dev]
                # Synthesize deterministic block device bytes lazily only when read
                return hdr + (b"\x00" * max(0, sz - len(hdr)))
        return None

    def _exists(self, path: str) -> bool:
        if path in ("/", "/dev", "/proc", "/sys", "/tmp", "/tmp/jiritsu", "/usr", "/usr/bin", "/usr/lib", "/etc", "/bin", "/log", "/setting", "/system"):
            return True
        if path in self.symlinks or path in self.files or path in self.nonseekable_files or path in self.sysfs_files:
            return True
        if path == "/proc/partitions":
            return True
        if path.startswith("/sys/class/block/") and path.endswith("/size"):
            return path.split("/")[4] in self.block_devs
        if path.startswith("/dev/"):
            return path[5:] in self.block_devs
        return False

    def _read_slice(self, path: str, offset: int, length: int | None) -> tuple[bool, bytes, bool]:
        """Return (ok, data, seekable) without materializing 314 MB if only a small slice is read."""
        if path in self.symlinks:
            path = self.symlinks[path]
        if path == "/proc/partitions" or path in self.nonseekable_files:
            raw = self.proc_partitions_text().encode() if path == "/proc/partitions" else self.nonseekable_files[path]
            if offset > 0:
                return False, b"", False
            return True, (raw if length is None else raw[:length]), False
        if path.startswith("/dev/"):
            dev = path[5:]
            if dev not in self.block_devs:
                return False, b"", True
            if dev in self.partition_blobs:
                blob = self.partition_blobs[dev]
                end = len(blob) if length is None else offset + length
                return True, blob[offset:end], True
            _maj, _min, sz, hdr = self.block_devs[dev]
            if offset >= sz:
                return True, b"", True
            end = sz if length is None else min(sz, offset + length)
            out = bytearray(end - offset)
            for i in range(max(0, min(len(hdr), end) - offset)):
                idx = offset + i
                if idx < len(hdr):
                    out[i] = hdr[idx]
            return True, bytes(out), True
        raw_opt = self._resolve_bytes(path, follow_symlinks=True)
        if raw_opt is None:
            return False, b"", True
        end = len(raw_opt) if length is None else offset + length
        return True, raw_opt[offset:end], True

    # ---- Jiritsu connection interface ----
    def jiritsu(self, code: int, data: bytes = b"") -> tuple[int, bytes]:
        self.usb_rpcs += 1
        self.sim_time_s += self.SIM_RPC_LATENCY_S
        if code == 0x400D:
            return 0x00020003 if self.fw203 else 0x00020002, b""
        if code == 0x4002:
            return 0, b""
        return 0, b""

    def select(self, path: str) -> tuple[int, bytes]:
        self.usb_rpcs += 1
        self.sim_time_s += self.SIM_RPC_LATENCY_S
        self._selected = path
        return 0, b""

    def read_file(self, path: str) -> tuple[int, bytes]:
        self.usb_rpcs += 2
        self.sim_time_s += 2 * self.SIM_RPC_LATENCY_S
        if path in self.files:
            d = self.files[path]
            self.usb_rx_bytes += len(d)
            self.sim_time_s += len(d) / self.SIM_USB_BW_BPS
            return 0, d
        return 0x10000006, b""

    def write_file(self, path: str, data: bytes) -> tuple[int, bytes]:
        self.usb_rpcs += 2
        self.usb_tx_bytes += len(data)
        self.sim_time_s += 2 * self.SIM_RPC_LATENCY_S + len(data) / self.SIM_USB_BW_BPS
        self.files[path] = bytes(data)
        return 0, b""

    def delete_file(self, path: str) -> tuple[int, bytes]:
        self.usb_rpcs += 2
        self.sim_time_s += 2 * self.SIM_RPC_LATENCY_S
        self.delete_calls.append(path)
        self.files.pop(path, None)
        return 0, b""

    def file_read(self, path: str) -> tuple[int, bytes]:
        self.usb_rpcs += 1
        self.sim_time_s += self.SIM_RPC_LATENCY_S
        if self.fw203:
            return 128, b""
        raw = self._resolve_bytes(path, follow_symlinks=True)
        if raw is None:
            return 2, b""
        self.usb_rx_bytes += len(raw)
        self.sim_time_s += len(raw) / self.SIM_USB_BW_BPS + len(raw) / self.SIM_NAND_BW_BPS
        return 1, raw

    def file_write(self, path: str, data: bytes) -> tuple[int, bytes]:
        self.usb_rpcs += 1
        self.sim_time_s += self.SIM_RPC_LATENCY_S
        if self.fw203:
            return 128, b""
        self.usb_tx_bytes += len(data)
        self.sim_time_s += len(data) / self.SIM_USB_BW_BPS
        if path.startswith("/dev/") and path[5:] in self.block_devs:
            self.set_partition_blob(path[5:], bytes(data))
        else:
            self.files[path] = bytes(data)
        return 1, b""

    def stop(self) -> None:
        pass

    def cam_read(self, path: str) -> tuple[int, bytes]:
        self.read_calls.append(path)
        if cam._is_jiritsu_path(path):
            st, d = self.read_file(path)
            return (1 if st == 0 else st), d
        return self.file_read(path)

    def cam_write(self, path: str, data: bytes) -> tuple[int, bytes]:
        if cam._is_jiritsu_path(path):
            st, out = self.write_file(path, data)
            return (1 if st == 0 else st), out
        return self.file_write(path, data)

    # ---- Simulated camera shell execution ----
    def _ls_long_line(self, path: str, display_name: str, follow_link: bool = False) -> str:
        if path in self.symlinks and not follow_link:
            target = self.symlinks[path]
            return f"lrwxrwxrwx    1 0        0             {len(target):4d} Jan  1 00:00 {display_name}"
        real_path = self.symlinks.get(path, path) if follow_link else path
        if real_path.startswith("/dev/"):
            dev = real_path[5:]
            if dev in self.block_devs:
                maj, minor, _sz, _hdr = self.block_devs[dev]
                return f"brw-rw----    1 0        0          {maj:2d}, {minor:3d} Jan  1 00:00 {display_name}"
        if real_path in self.nonseekable_files or real_path == "/proc/partitions":
            return f"-r--r--r--    1 0        0                0 Jan  1 00:00 {display_name}"
        if real_path in self.files:
            return f"-rw-r--r--    1 0        0         {len(self.files[real_path]):8d} Jan  1 00:00 {display_name}"
        if real_path in self.sysfs_files:
            return f"-r--r--r--    1 0        0         {len(self.sysfs_files[real_path]):8d} Jan  1 00:00 {display_name}"
        return f"drwxr-xr-x    2 0        0             1024 Jan  1 00:00 {display_name}"

    def _exec_single_cmd(self, cmd: str) -> tuple[int, str]:
        s = cmd.strip()
        if s in self.snap_overrides:
            return self.snap_overrides[s]
        if s.startswith("cat /version.txt"):
            b = self.files.get("/version.txt")
            return (0, b.decode("latin1")) if b is not None else (1, "")
        if s == "uname -a":
            return 0, "Linux SonyCam 3.10.0-arm #1 PREEMPT armv7l GNU/Linux\n"
        if s == "cat /proc/mounts":
            return 0, self.nonseekable_files["/proc/mounts"].decode("latin1")
        if s.startswith("cat /proc/partitions"):
            return 0, self.proc_partitions_text()
        if s == "cat /proc/meminfo":
            return 0, self.nonseekable_files["/proc/meminfo"].decode("latin1")
        if s == "ps":
            return 0, "  PID USER       VSZ STAT COMMAND\n    1 root      1420 S    init\n  210 root     88400 S    /usr/bin/im.elf\n"
        if s == "lsmod":
            return 0, "Module                  Size  Used by\nliro                  142300  1\n"
        if s.startswith("busybox --list"):
            return 0, "sh\nls\ncat\ndd\nmd5sum\nwc\ntail\nrm\nmkdir\n__BIN__\nps\n"
        if s.startswith("mkdir -p "):
            return 0, ""
        if s.startswith("rm -f "):
            for tok in shlex.split(s)[2:]:
                self.files.pop(tok, None)
            return 0, ""
        if s.startswith("ls -l ") and not s.startswith("ls -lR"):
            target = shlex.split(s)[-1]
            if target in ("/tmp/jiritsu", "/log", "/setting", "/system", "/usr/bin"):
                prefix = target.rstrip("/") + "/"
                rows = []
                for p in sorted(self.files):
                    if p.startswith(prefix) and "/" not in p[len(prefix) :]:
                        rows.append(self._ls_long_line(p, p[len(prefix) :]))
                return 0, ("\n".join(rows) + ("\n" if rows else ""))
            if not self._exists(target):
                return 1, f"ls: {target}: No such file or directory\n"
            return 0, self._ls_long_line(target, target) + "\n"
        if s.startswith("dd "):
            toks = shlex.split(s)
            kv = {t.split("=", 1)[0]: t.split("=", 1)[1] for t in toks[1:] if "=" in t}
            src = kv["if"]
            dst = kv["of"]
            bs = int(kv.get("bs", "512"))
            skip = int(kv.get("skip", "0"))
            count = int(kv["count"]) if "count" in kv else None
            byte_off = skip * bs
            byte_len = None if count is None else count * bs
            ok, data, seekable = self._read_slice(src, byte_off, byte_len)
            if not ok:
                return 1, ""
            n_blocks = (len(data) + bs - 1) // bs if data else 0
            if bs == 1 and not seekable:
                n_blocks += skip
            elif bs == 1:
                # Stock dd bs=1 reads/writes 1 byte per syscall for the output length
                n_blocks = len(data)
            self.dd_ops += n_blocks
            self.sim_time_s += n_blocks * self.SIM_SYSCALL_PAIR_S + len(data) / self.SIM_NAND_BW_BPS
            self.files[dst] = data
            return 0, ""
        return 0, ""

    def _build_lsr_tree(self, root: str) -> str:
        """Produce BusyBox `ls -lR <root>` output over the simulated filesystem."""
        entries_by_dir: dict[str, list[tuple[str, str]]] = {}

        def add_entry(full_path: str) -> None:
            parts = [p for p in full_path.split("/") if p]
            for depth in range(len(parts)):
                parent = "/" if depth == 0 else "/" + "/".join(parts[:depth])
                child_name = parts[depth]
                child_full = ("/" + child_name) if parent == "/" else f"{parent}/{child_name}"
                lst = entries_by_dir.setdefault(parent, [])
                if (child_name, child_full) not in lst:
                    lst.append((child_name, child_full))

        for p in sorted(self.files):
            add_entry(p)
        for p in sorted(self.symlinks):
            add_entry(p)
        for p in sorted(self.nonseekable_files):
            add_entry(p)
        add_entry("/proc/partitions")
        for p in sorted(self.sysfs_files):
            add_entry(p)
        for dev in sorted(self.block_devs):
            add_entry(f"/dev/{dev}")

        out_lines: list[str] = []

        def visit(d: str) -> None:
            out_lines.append(f"{d}:")
            subdirs: list[str] = []
            for cname, cfull in sorted(entries_by_dir.get(d, [])):
                is_dir = cfull in entries_by_dir and cfull not in self.symlinks
                if is_dir:
                    out_lines.append(f"drwxr-xr-x    2 0        0             1024 Jan  1 00:00 {cname}")
                    subdirs.append(cfull)
                else:
                    out_lines.append(self._ls_long_line(cfull, cname))
            for sd in subdirs:
                out_lines.append("")
                visit(sd)

        clean = root.rstrip("/") or "/"
        visit(clean)
        return "\n".join(out_lines) + "\n"

    def cam_sh(self, cmd: str, timeout: float = 25.0) -> tuple[int, str]:
        self.sh_calls.append(cmd)
        self.usb_rpcs += 7
        self.sim_time_s += self.SIM_SH_LATENCY_S

        if self.drop_next_sh is not None:
            res = self.drop_next_sh
            self.drop_next_sh = None
            return res

        # 1. Batched cmd_parts(probe=True)
        if "__PARTS_END__" in cmd and "_phdr.bin" in cmd:
            phdr_tmp = f"{cam.REMOTE_DIR}/_phdr.bin"
            blob = bytearray()
            lines = [self.proc_partitions_text().rstrip("\n"), "__PARTS_END__"]
            for dev in cam.PARTS:
                if dev in self.block_devs:
                    ok, hdr, _ = self._read_slice(f"/dev/{dev}", 0, 8)
                    if ok:
                        blob.extend(hdr)
                        sys_sec = str(self.block_devs[dev][2] // 512)
                        lines.append(f"OK {dev} {len(hdr)} {sys_sec}")
                        self.dd_ops += 1
                        continue
                lines.append(f"MISS {dev}")
            self.files[phdr_tmp] = bytes(blob)
            return 0, "\n".join(lines) + "\n"

        # 2. Batched cmd_info()
        if "__SZ__:" in cmd:
            out_lines: list[str] = []
            if "__VER_B__" in cmd:
                out_lines.append("__VER_B__")
                v = self.files.get("/version.txt")
                if v:
                    out_lines.append(v.decode("latin1").rstrip("\n"))
                out_lines.append("__VER_E__")
            for fpath in ("/usr/bin/im.elf", "/usr/lib/libJiritsu.so"):
                if self._exists(fpath):
                    out_lines.append(f"__SZ__:{fpath}:{self._ls_long_line(fpath, fpath, follow_link=True)}")
                else:
                    out_lines.append(f"__SZ__:{fpath}:MISSING")
            return 0, "\n".join(out_lines) + "\n"

        # 2b. Stock cmd_info() size loop
        if "for f in /usr/bin/im.elf /usr/lib/libJiritsu.so" in cmd and "wc -c" in cmd:
            out_lines = []
            for fpath in ("/usr/bin/im.elf", "/usr/lib/libJiritsu.so"):
                raw = self._resolve_bytes(fpath, follow_symlinks=True)
                if raw is not None:
                    self.sim_time_s += len(raw) / self.SIM_NAND_BW_BPS
                    out_lines.append(f"{fpath}={len(raw)}")
                else:
                    out_lines.append(f"{fpath}=MISSING")
            return 0, "\n".join(out_lines) + "\n"

        # 3. Batched cmd_verify() md5sum
        if "md5sum" in cmd and "</dev/null" in cmd:
            if not self.has_md5sum:
                return 0, ""
            # Extract quoted /dev/... paths from the busybox md5sum invocation
            m = re.search(r"busybox md5sum ([^;]+?) 2>/dev/null", cmd)
            out_lines = []
            rc = 0
            if m:
                for dev_path in shlex.split(m.group(1)):
                    raw = self._resolve_bytes(dev_path, follow_symlinks=True)
                    if raw is None:
                        rc = 1
                        continue
                    self.sim_time_s += len(raw) / self.SIM_NAND_BW_BPS
                    out_lines.append(f"{cam.md5(raw)}  {dev_path}")
            return rc, ("\n".join(out_lines) + ("\n" if out_lines else ""))

        # 4. Single-sh cmd_hex()
        if "__HEX_ERR__:MISSING" in cmd and "_hex.bin" in cmd:
            m_if = re.search(r"busybox dd if=(\S+|'[^']*') of=(\S+) bs=512 skip=(\d+) count=(\d+)", cmd)
            assert m_if is not None, f"Unexpected hex script: {cmd}"
            remote = shlex.split(m_if.group(1))[0]
            tmp = m_if.group(2)
            skip = int(m_if.group(3))
            count = int(m_if.group(4))
            self.files.pop(tmp, None)
            if not self._exists(remote):
                return 0, "__HEX_ERR__:MISSING\n"
            ok, data, _ = self._read_slice(remote, skip * 512, count * 512)
            if not ok:
                return 0, "__HEX_ERR__:DD\n"
            self.dd_ops += count
            self.sim_time_s += len(data) / self.SIM_NAND_BW_BPS
            self.files[tmp] = data
            return 0, "__HEX_OK__\n"

        # 5. Single-sh cmd_tail()
        if "__TAIL_ERR__:MISSING" in cmd and "_tail.bin" in cmd:
            m_n = re.search(r"tail -c (\d+) (\S+|'[^']*') > (\S+)", cmd)
            assert m_n is not None, f"Unexpected tail script: {cmd}"
            nbytes = int(m_n.group(1))
            remote = shlex.split(m_n.group(2))[0]
            tmp = m_n.group(3)
            self.files.pop(tmp, None)
            if not self._exists(remote):
                return 0, "__TAIL_ERR__:MISSING\n"
            # Determine wc -c behavior: for non-seekable virtual files wc -c reads the stream
            is_nonseek = (remote in self.nonseekable_files or remote == "/proc/partitions")
            raw = self._resolve_bytes(remote, follow_symlinks=True) or b""
            self.sim_time_s += len(raw) / self.SIM_NAND_BW_BPS
            sz = len(raw)
            if sz == 0:
                self.files[tmp] = b""
                return 0, "__TAIL_OK__:0\n"
            if sz <= nbytes:
                self.files[tmp] = raw
                return 0, f"__TAIL_OK__:{sz}\n"
            off = sz - nbytes
            skip = off // 512
            cnt = (sz - skip * 512 + 511) // 512 + 2
            ok, sliced, _ = self._read_slice(remote, skip * 512, cnt * 512)
            if ok and sliced and not is_nonseek:
                self.dd_ops += (len(sliced) + 511) // 512
                self.files[tmp] = sliced
                return 0, f"__TAIL_OK__:{sz}\n"
            # Non-seekable fallback (`busybox tail -c nbytes`)
            self.files[tmp] = raw[-nbytes:]
            return 0, f"__TAIL_OK__:{sz}\n"

        # 6. Batched cmd_snapshot()
        if "__SNAP_B_" in cmd:
            out_chunks: list[str] = []
            # Parse triples: echo __SNAP_B_... / ( cmd ) / echo __SNAP_E_...:$?
            lines = cmd.splitlines()
            i = 0
            emitted = 0
            while i + 2 < len(lines):
                b_line = lines[i].strip()
                c_line = lines[i + 1].strip()
                e_line = lines[i + 2].strip()
                i += 3
                assert b_line.startswith("echo __SNAP_B_")
                b_mark = b_line[len("echo ") :]
                inner_cmd = c_line[1:-1].strip() if (c_line.startswith("(") and c_line.endswith(")")) else c_line
                e_prefix = e_line[len("echo ") : -len("$?")]
                rc, body = self._exec_single_cmd(inner_cmd)
                out_chunks.append(f"{b_mark}\n")
                out_chunks.append(body)
                if self.truncate_snapshot_after is not None and emitted + 1 >= self.truncate_snapshot_after:
                    # Simulate dropped/truncated frame mid-output!
                    self.truncate_snapshot_after = None
                    return 0, "".join(out_chunks)
                out_chunks.append(f"{e_prefix}{rc}\n")
                emitted += 1
            return 0, "".join(out_chunks)

        # 7. cmd_lsr('/') non-virtual top-level iteration vs explicit ls -lR
        if 'echo "/:"; ls -l /' in cmd and '"/proc"' in cmd:
            full_tree = self._build_lsr_tree("/")
            # Filter out /proc:... and /sys:... sections since shell skipped /proc and /sys
            kept: list[str] = []
            skip_sec = False
            for ln in full_tree.splitlines():
                if ln.startswith("/") and ln.endswith(":"):
                    sec = ln[:-1]
                    skip_sec = sec in ("/proc", "/sys") or sec.startswith("/proc/") or sec.startswith("/sys/")
                    if not skip_sec:
                        kept.append(ln)
                    continue
                if not skip_sec:
                    kept.append(ln)
            return 0, "\n".join(kept) + "\n"

        if cmd.strip().startswith("ls -lR"):
            toks = shlex.split(cmd.strip())
            root = toks[2] if len(toks) >= 3 else "/"
            tree = self._build_lsr_tree(root)
            # Traversing /proc and /sys in stock ls -lR / incurs heavy procfs/sysfs overhead
            if root.rstrip("/") in ("", "/"):
                self.sim_time_s += 18.0
            return 0, tree

        return self._exec_single_cmd(cmd)

    @contextlib.contextmanager
    def patch_cam(self, tmp_dir: str):
        backup_dir = os.path.join(tmp_dir, "backup_full")
        evidence_dir = os.path.join(tmp_dir, "evidence")
        state_file = os.path.join(tmp_dir, "fresh_nested", "data", ".cam_state.json")
        with (
            mock.patch.object(cam, "_conn", self),
            mock.patch.object(cam, "C", return_value=self),
            mock.patch.object(cam, "ensure_mount", return_value=True),
            mock.patch.object(cam, "read", side_effect=self.cam_read),
            mock.patch.object(cam, "write", side_effect=self.cam_write),
            mock.patch.object(cam, "sh", side_effect=self.cam_sh),
            mock.patch.object(cam, "BACKUP_DIR", backup_dir),
            mock.patch.object(cam, "EVIDENCE_DIR", evidence_dir),
            mock.patch.object(cam, "STATE_FILE", state_file),
        ):
            yield backup_dir, evidence_dir, state_file


class TestUsbHardBlock(unittest.TestCase):
    def test_real_usb_is_hard_blocked(self) -> None:
        import usb.core  # type: ignore
        import usb.backend.libusb1  # type: ignore
        import libusb_package  # type: ignore

        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.core.find()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.backend.libusb1.get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            libusb_package.find_library()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            jiritsu_lib.find(0x0336)


class TestCountAndSampleDiffs(unittest.TestCase):
    def test_small_and_boundary_cases_match_stock_loop(self) -> None:
        # 1. Empty and equal
        self.assertEqual(cam._count_and_sample_diffs(b"", b""), (0, []))
        base = bytes((i * 31) & 0xFF for i in range(140_000))
        self.assertEqual(cam._count_and_sample_diffs(base, bytes(base)), (0, []))

        # 2. 1-byte diffs at critical 1 KB and 64 KB boundaries + tail
        for pos in (0, 1, 511, 1023, 1024, 65535, 65536, len(base) - 1):
            mut = bytearray(base)
            mut[pos] ^= 0x5A
            b_mut = bytes(mut)
            self.assertEqual(
                cam._count_and_sample_diffs(base, b_mut),
                stock_count_and_sample_diffs(base, b_mut),
                f"Mismatch at boundary position {pos}",
            )

        # 3. >32 diffs across multiple 64 KB & 1 KB blocks
        mut_many = bytearray(base)
        positions = [i * 1337 % len(base) for i in range(1, 95)]
        for idx, p in enumerate(sorted(set(positions))):
            mut_many[p] = (mut_many[p] + 1 + (idx % 200)) & 0xFF
        b_many = bytes(mut_many)
        self.assertEqual(
            cam._count_and_sample_diffs(base, b_many, max_samples=32),
            stock_count_and_sample_diffs(base, b_many, max_samples=32),
        )
        self.assertEqual(
            cam._count_and_sample_diffs(base, b_many, max_samples=0),
            stock_count_and_sample_diffs(base, b_many, max_samples=0),
        )

        # 4. Unequal lengths (prefix-equal and prefix-mutated, empty vs non-empty)
        cases = [
            (b"", b"abcdef"),
            (b"abcdef", b""),
            (base[:70_000], base),
            (base, base[:70_000]),
            (b_many[:90_123], base),
            (base, b_many[:90_123]),
        ]
        for a, b in cases:
            self.assertEqual(
                cam._count_and_sample_diffs(a, b, max_samples=32),
                stock_count_and_sample_diffs(a, b, max_samples=32),
            )

    def test_large_50mb_and_314mb_blobs(self) -> None:
        # 50 MB blob: compare directly against stock byte-by-byte loop!
        sz_50m = 50 * 1024 * 1024
        a50 = b"\xaa\x55\xf0\x0f" * (sz_50m // 4)
        self.assertEqual(cam._count_and_sample_diffs(a50, a50), (0, []))

        m50 = bytearray(a50)
        edit_offsets_50 = [0, 1023, 1024, 65535, 65536, 25_000_123, sz_50m - 1] + [
            1_000_000 + k * 4099 for k in range(40)
        ]
        for off in edit_offsets_50:
            m50[off] ^= 0xFF
        b50 = bytes(m50)
        got50 = cam._count_and_sample_diffs(a50, b50, max_samples=32)
        exp50 = stock_count_and_sample_diffs(a50, b50, max_samples=32)
        self.assertEqual(got50, exp50)
        del a50, m50, b50

        # 314 MB blob (exact nflasha15 size = 314,572,800 B)
        sz_314m = 314_572_800
        a314 = b"\x12\x34\x56\x78" * (sz_314m // 4)
        self.assertEqual(cam._count_and_sample_diffs(a314, a314), (0, []))

        m314 = bytearray(a314)
        edit_offsets_314 = sorted(
            {
                17,
                65535,
                65536,
                120_000_511,
                314_572_799,
                *(10_000_000 + k * 7919 for k in range(45)),
            }
        )
        expected_samples_314: list[tuple[int, int, int]] = []
        for off in edit_offsets_314:
            orig_b = m314[off]
            new_b = orig_b ^ 0xA5
            m314[off] = new_b
            if len(expected_samples_314) < 32:
                expected_samples_314.append((off, orig_b, new_b))
        b314 = bytes(m314)
        del m314
        got314 = cam._count_and_sample_diffs(a314, b314, max_samples=32)
        self.assertEqual(got314, (len(edit_offsets_314), expected_samples_314))
        # Also check unequal length on 314 MB memoryview slice (zero extra allocation)
        got314_short = cam._count_and_sample_diffs(memoryview(b314)[:-13], a314, max_samples=32)
        # Note: 314_572_799 was cut off by [:-13], so overlap has len(edit_offsets_314) - 1 diffs + 13 tail bytes
        self.assertEqual(got314_short[0], (len(edit_offsets_314) - 1) + 13)

    def test_cmd_diff_and_cmd_restore_outputs_identical_to_stock(self) -> None:
        fake = FakeCameraHarness(fw203=False)
        with tempfile.TemporaryDirectory() as td, fake.patch_cam(td) as (backup_dir, _, _):
            base = bytes((i * 17) & 0xFF for i in range(135_000))
            mut = bytearray(base)
            # Contiguous range crossing 1 KB boundary (1022..1026) and 64 KB boundary (65534..65538)
            for idx in range(1022, 1027):
                mut[idx] ^= 0x33
            for idx in range(65534, 65539):
                mut[idx] ^= 0x77
            # Add 24 more isolated ranges so total ranges = 26 (> 20)
            for r in range(24):
                pos = 70_000 + r * 1500
                mut[pos] ^= 0x11
                mut[pos + 1] ^= 0x22
            b_mut = bytes(mut)

            for label_a, blob_a, label_b, blob_b in [
                ("/setting/a.bin", base, "/setting/b.bin", base),
                ("/setting/a.bin", base, "/setting/b.bin", b_mut),
                ("/setting/a.bin", base[:80_000], "/setting/b.bin", base),
                ("/setting/a.bin", b_mut[:80_000], "/setting/b.bin", base),
            ]:
                fake.files[label_a] = blob_a
                fake.files[label_b] = blob_b
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    cam.cmd_diff(label_a, label_b)
                self.assertEqual(
                    out.getvalue(),
                    stock_cmd_diff_format(label_a, blob_a, label_b, blob_b),
                )

            # Verify cmd_restore dry-run diff count
            os.makedirs(backup_dir, exist_ok=True)
            with open(os.path.join(backup_dir, "nflasha7.bin"), "wb") as f:
                f.write(base)
            fake.set_partition_blob("nflasha7", b_mut)
            out_r = io.StringIO()
            with contextlib.redirect_stdout(out_r):
                cam.cmd_restore("nflasha7", confirm=False, force=False)
            exp_diffs, _ = stock_count_and_sample_diffs(b_mut, base, max_samples=0)
            self.assertIn(f" {exp_diffs}B", out_r.getvalue())


class TestSaveStateAndCapsCache(unittest.TestCase):
    def test_save_state_creates_missing_parent_and_persists_caps(self) -> None:
        fake = FakeCameraHarness(fw203=True)
        with tempfile.TemporaryDirectory() as td, fake.patch_cam(td) as (_, _, state_file):
            self.assertFalse(os.path.exists(os.path.dirname(state_file)))
            buf1 = io.StringIO()
            with contextlib.redirect_stdout(buf1):
                cam.cmd_caps(refresh=False)
            self.assertEqual(len(fake.sh_calls), 1)
            self.assertTrue(os.path.isfile(state_file))
            loaded = cam._load_state()
            self.assertIn("caps", loaded)
            self.assertTrue(loaded["caps"].get("md5sum"))

            # Second cmd_caps() must hit persisted .cam_state.json with 0 sh() calls
            fake.reset_stats()
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                cam.cmd_caps(refresh=False)
            self.assertEqual(len(fake.sh_calls), 0)

            # Refresh forces re-probe
            with contextlib.redirect_stdout(io.StringIO()):
                cam.cmd_caps(refresh=True)
            self.assertEqual(len(fake.sh_calls), 1)


class TestCamDiagnosticsAndVerify(unittest.TestCase):
    def test_cmd_parts_probe_single_sh_missing_dev_and_dropped_shell(self) -> None:
        fake = FakeCameraHarness(fw203=True)
        # Hide nflashaB0 from /proc/partitions so /sys/class/block/nflashaB0/size fallback is tested
        fake.set_partition_blob("nflashaB0", b"EXBL_BOOT_HDR___" + b"\x00" * 1008, in_proc_partitions=False)
        # Remove nflasha23 to test clean missing-device handling
        del fake.block_devs["nflasha23"]

        with tempfile.TemporaryDirectory() as td, fake.patch_cam(td):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cam.cmd_parts(probe=True)
            text = buf.getvalue()
            self.assertEqual(len(fake.sh_calls), 1)
            self.assertEqual([p for p in fake.read_calls if p.startswith("/dev/")], [])
            self.assertNotIn(f"{cam.REMOTE_DIR}/_phdr.bin", fake.files)
            self.assertIn("EXBL_BOO".encode().hex(), text)
            self.assertIn("nflasha23     missing", text)
            self.assertIn(f"{cam.PARTS['nflasha15'][0]:>12d}", text)

            # Bad condition: dropped shell mid-command -> graceful fallback, 0 raw /dev reads
            fake.reset_stats()
            fake.drop_next_sh = (-2, "timeout")
            buf_err = io.StringIO()
            with contextlib.redirect_stdout(buf_err):
                cam.cmd_parts(probe=True)
            self.assertEqual([p for p in fake.read_calls if p.startswith("/dev/")], [])
            self.assertIn("probe unavailable: exit=-2", buf_err.getvalue())

    def test_cmd_hex_regular_block_device_unaligned_and_fw203(self) -> None:
        # First capture reference hex output on FW 2.02
        blob_reg = bytes((i * 7 + 3) & 0xFF for i in range(12_000))
        part_prefix = bytes((i * 13 + 9) & 0xFF for i in range(4096))

        fake = FakeCameraHarness(fw203=True)
        fake.files["/log/my log.bin"] = blob_reg
        fake.set_partition_blob("nflasha15", part_prefix + b"\x00" * 4096)

        with tempfile.TemporaryDirectory() as td, fake.patch_cam(td):
            # 1. Regular file with space in name & unaligned offset > 512 crossing sector boundary
            buf1 = io.StringIO()
            with contextlib.redirect_stdout(buf1):
                cam.cmd_hex("/log/my log.bin", offset=700, length=400)
            self.assertEqual(len(fake.sh_calls), 1)
            self.assertEqual(fake.read_calls, [f"{cam.REMOTE_DIR}/_hex.bin"])
            self.assertNotIn(f"{cam.REMOTE_DIR}/_hex.bin", fake.files)
            # Verify exact hex bytes match blob_reg[700:1100]
            expected_lines = []
            sl = blob_reg[700 : 700 + 400]
            for i in range(0, len(sl), 16):
                ch = sl[i : i + 16]
                hx = " ".join(f"{b:02x}" for b in ch)
                tx = "".join(chr(b) if 32 <= b < 127 else "." for b in ch)
                expected_lines.append(f"{700+i:08x}  {hx:<47}  {tx}")
            self.assertEqual(buf1.getvalue(), "\n".join(expected_lines) + "\n")

            # 2. Block device ('93, 15' in ls -l) on FW 2.03 at unaligned offset 0x213
            fake.reset_stats()
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                cam.cmd_hex("/dev/nflasha15", offset="0x213", length=96)
            self.assertEqual(len(fake.sh_calls), 1)
            self.assertEqual(fake.read_calls, [f"{cam.REMOTE_DIR}/_hex.bin"])
            self.assertLessEqual(fake.usb_rx_bytes, 1024)
            self.assertIn(f"{0x213:08x}  ", buf2.getvalue())

            # 3. Missing file -> clean die()
            with self.assertRaises(SystemExit):
                with contextlib.redirect_stdout(io.StringIO()):
                    cam.cmd_hex("/log/does_not_exist.bin", 0, 64)

            # 4. Dropped shell on /dev/nflasha15 -> dies cleanly without attempting 314 MB read()
            fake.reset_stats()
            fake.drop_next_sh = (-2, "timeout")
            with self.assertRaises(SystemExit):
                with contextlib.redirect_stdout(io.StringIO()):
                    cam.cmd_hex("/dev/nflasha15", 0, 64)
            self.assertNotIn("/dev/nflasha15", fake.read_calls)

    def test_cmd_tail_short_large_empty_unaligned_and_nonseekable(self) -> None:
        fake = FakeCameraHarness(fw203=True)
        short_data = b"SHORT_LOG_ENTRY_123\n"
        large_data = bytes(32 + ((i * 19) % 90) for i in range(5_000_003)) + b"\nEND_5MB\n"
        nonseek_big = b"".join(f"PROC_LINE_{i:04d}\n".encode() for i in range(500))
        fake.files["/log/short.log"] = short_data
        fake.files["/log/empty.log"] = b""
        fake.files["/log/huge.log"] = large_data
        fake.nonseekable_files["/proc/big_virtual"] = nonseek_big

        with tempfile.TemporaryDirectory() as td, fake.patch_cam(td):
            # 1. Short file (< nbytes)
            fake.reset_stats()
            b_short = io.StringIO()
            with contextlib.redirect_stdout(b_short):
                cam.cmd_tail("/log/short.log", 4096)
            self.assertEqual(len(fake.sh_calls), 1)
            self.assertEqual(b_short.getvalue(), short_data.decode("latin1"))
            self.assertNotIn(f"{cam.REMOTE_DIR}/_tail.bin", fake.files)

            # 2. >4 MB file with unaligned nbytes=1003
            fake.reset_stats()
            b_large = io.StringIO()
            with contextlib.redirect_stdout(b_large):
                cam.cmd_tail("/log/huge.log", 1003)
            self.assertEqual(len(fake.sh_calls), 1)
            self.assertEqual(fake.read_calls, [f"{cam.REMOTE_DIR}/_tail.bin"])
            self.assertLessEqual(fake.usb_rx_bytes, 2560)
            self.assertEqual(b_large.getvalue(), large_data[-1003:].decode("latin1"))

            # 3. Empty file
            fake.reset_stats()
            b_empty = io.StringIO()
            with contextlib.redirect_stdout(b_empty):
                cam.cmd_tail("/log/empty.log", 4096)
            self.assertEqual(len(fake.sh_calls), 1)
            self.assertEqual(b_empty.getvalue(), "")

            # 4. Non-seekable /proc stream larger than nbytes (dd skip>0 fails, fallback works)
            fake.reset_stats()
            b_proc = io.StringIO()
            with contextlib.redirect_stdout(b_proc):
                cam.cmd_tail("/proc/big_virtual", 500)
            self.assertEqual(len(fake.sh_calls), 1)
            self.assertEqual(b_proc.getvalue(), nonseek_big[-500:].decode("latin1"))

            # 5. Missing file -> clean SystemExit
            with self.assertRaises(SystemExit):
                with contextlib.redirect_stdout(io.StringIO()):
                    cam.cmd_tail("/log/missing.log", 256)

    def test_cmd_info_zero_binary_downloads_on_fw202_and_fw203(self) -> None:
        # FW 2.02: file_read('/version.txt') succeeds -> 1 sh() call ONLY for sizes
        fake202 = FakeCameraHarness(fw203=False)
        with tempfile.TemporaryDirectory() as td, fake202.patch_cam(td):
            buf202 = io.StringIO()
            with contextlib.redirect_stdout(buf202):
                cam.cmd_info()
            self.assertEqual(len(fake202.sh_calls), 1)
            self.assertNotIn("/version.txt", fake202.sh_calls[0])
            self.assertNotIn("/usr/bin/im.elf", fake202.read_calls)
            self.assertNotIn("/usr/lib/libJiritsu.so", fake202.read_calls)
            self.assertIn("2.02", buf202.getvalue())
            self.assertIn("14.0MB", buf202.getvalue())
            # Dereferenced symlink target is 512 KB, not symlink path string length!
            self.assertIn("512KB", buf202.getvalue())

        # FW 2.03: file_read('/version.txt') returns resp=128 -> 1 sh() call queries BOTH version & sizes
        fake203 = FakeCameraHarness(fw203=True)
        with tempfile.TemporaryDirectory() as td, fake203.patch_cam(td):
            buf203 = io.StringIO()
            with contextlib.redirect_stdout(buf203):
                cam.cmd_info()
            self.assertEqual(len(fake203.sh_calls), 1)
            self.assertIn("/version.txt", fake203.sh_calls[0])
            self.assertNotIn("/usr/bin/im.elf", fake203.read_calls)
            self.assertNotIn("/usr/lib/libJiritsu.so", fake203.read_calls)
            self.assertIn("2.03", buf203.getvalue())
            self.assertIn("14.0MB", buf203.getvalue())
            self.assertIn("512KB", buf203.getvalue())

    def test_cmd_snapshot_byte_identical_to_b3fcd71_and_dropped_frame_fallback(self) -> None:
        fake = FakeCameraHarness(fw203=True)
        # Include edge cases: no trailing newline, empty output, nonzero exit code
        fake.snap_overrides["cat /version.txt"] = (0, "2.03_NO_NEWLINE")
        fake.snap_overrides["lsmod"] = (1, "")
        fake.snap_overrides["ls -l /system"] = (2, "ls: /system: Permission denied\n")

        with tempfile.TemporaryDirectory() as td, fake.patch_cam(td) as (_, evidence_dir, _):
            # Compute reference files using exact base b3fcd71 per-command loop
            ref_dir = os.path.join(td, "ref_snap")
            os.makedirs(ref_dir, exist_ok=True)
            for name, cmd_str in cam.SNAP_CMDS:
                code, out = fake._exec_single_cmd(cmd_str)
                with open(os.path.join(ref_dir, f"{name}.txt"), "w", encoding="utf-8") as f:
                    f.write(f"# {cmd_str}  (exit={code})\n")
                    f.write(out)

            # 1. Normal batched execution: 1 sh() call, all 12 files byte-identical
            fake.reset_stats()
            with mock.patch("time.strftime", return_value="20261225_010101"):
                with contextlib.redirect_stdout(io.StringIO()):
                    cam.cmd_snapshot()
            self.assertEqual(len(fake.sh_calls), 1)
            snap_dir = os.path.join(evidence_dir, "snapshots", "20261225_010101")
            self.assertEqual(sorted(os.listdir(snap_dir)), sorted(os.listdir(ref_dir)))
            for fname in os.listdir(ref_dir):
                with open(os.path.join(ref_dir, fname), "rb") as fa, open(
                    os.path.join(snap_dir, fname), "rb"
                ) as fb:
                    self.assertEqual(fb.read(), fa.read(), f"Mismatch in snapshot file {fname}")

            # 2. Dropped frame mid-batch -> automatic fallback to per-command execution
            fake.reset_stats()
            fake.truncate_snapshot_after = 5
            with mock.patch("time.strftime", return_value="20261225_010102"):
                with contextlib.redirect_stdout(io.StringIO()):
                    cam.cmd_snapshot()
            self.assertEqual(len(fake.sh_calls), 1 + len(cam.SNAP_CMDS))
            snap_dir2 = os.path.join(evidence_dir, "snapshots", "20261225_010102")
            for fname in os.listdir(ref_dir):
                with open(os.path.join(ref_dir, fname), "rb") as fa, open(
                    os.path.join(snap_dir2, fname), "rb"
                ) as fb:
                    self.assertEqual(fb.read(), fa.read(), f"Fallback mismatch in {fname}")

    def test_cmd_verify_md5_fastpath_mismatch_and_fw203_compat(self) -> None:
        blob4 = b"P4_DATA_" * 8192
        blob6 = b"P6_DATA_" * 8192
        blob7 = b"P7_DATA_" * 8192

        # Case 1: FW 2.03 (0xff01 returns resp=128) with all backups matching -> 0 downloads, bad=0!
        fake203 = FakeCameraHarness(fw203=True)
        fake203.set_partition_blob("nflasha4", blob4)
        fake203.set_partition_blob("nflasha6", blob6)
        fake203.set_partition_blob("nflasha7", blob7)
        with tempfile.TemporaryDirectory() as td, fake203.patch_cam(td) as (backup_dir, _, _):
            os.makedirs(backup_dir, exist_ok=True)
            for name, b in [("nflasha4", blob4), ("nflasha6", blob6), ("nflasha7", blob7)]:
                with open(os.path.join(backup_dir, f"{name}.bin"), "wb") as f:
                    f.write(b)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                bad = cam.cmd_verify([])
            self.assertEqual(bad, 0)
            self.assertEqual(len(fake203.sh_calls), 1)
            self.assertEqual(fake203.read_calls, [])

            # Mutate nflasha7 on FW 2.03 -> detects MD5 mismatch cleanly despite resp=128!
            mut7 = bytearray(blob7)
            for pos in (10, 2000, 40000):
                mut7[pos] ^= 0xFF
            fake203.set_partition_blob("nflasha7", bytes(mut7))
            fake203.reset_stats()
            buf_mis203 = io.StringIO()
            with contextlib.redirect_stdout(buf_mis203):
                bad203 = cam.cmd_verify([])
            self.assertEqual(bad203, 1)
            self.assertEqual(fake203.read_calls, ["/dev/nflasha7"])
            self.assertIn("! nflasha7", buf_mis203.getvalue())
            self.assertIn("resp=128", buf_mis203.getvalue())

        # Case 2: FW 2.02 with 1 mismatched partition -> downloads ONLY nflasha7 and counts exact 3B diff
        fake202 = FakeCameraHarness(fw203=False)
        fake202.set_partition_blob("nflasha4", blob4)
        fake202.set_partition_blob("nflasha6", blob6)
        fake202.set_partition_blob("nflasha7", bytes(mut7))
        with tempfile.TemporaryDirectory() as td, fake202.patch_cam(td) as (backup_dir, _, _):
            os.makedirs(backup_dir, exist_ok=True)
            for name, b in [("nflasha4", blob4), ("nflasha6", blob6), ("nflasha7", blob7)]:
                with open(os.path.join(backup_dir, f"{name}.bin"), "wb") as f:
                    f.write(b)

            buf202 = io.StringIO()
            with contextlib.redirect_stdout(buf202):
                bad202 = cam.cmd_verify([])
            self.assertEqual(bad202, 1)
            self.assertEqual(len(fake202.sh_calls), 1)
            self.assertEqual(fake202.read_calls, ["/dev/nflasha7"])
            self.assertIn("! nflasha7", buf202.getvalue())
            self.assertIn("3B", buf202.getvalue())

            # Bad condition: md5sum unavailable / dropped shell -> falls back to download + diff
            fake202.reset_stats()
            fake202.drop_next_sh = (-2, "timeout")
            buf_fb = io.StringIO()
            with contextlib.redirect_stdout(buf_fb):
                bad_fb = cam.cmd_verify(["nflasha4", "nflasha7"])
            self.assertEqual(bad_fb, 1)
            self.assertEqual(fake202.read_calls, ["/dev/nflasha4", "/dev/nflasha7"])
            self.assertIn("3B", buf_fb.getvalue())

    def test_cmd_lsr_excludes_proc_and_sys_at_root_only(self) -> None:
        fake = FakeCameraHarness(fw203=True)
        with tempfile.TemporaryDirectory() as td, fake.patch_cam(td):
            # Root '/' excludes /proc and /sys, while preserving /system!
            buf_root = io.StringIO()
            with contextlib.redirect_stdout(buf_root):
                cam.cmd_lsr("/")
            root_out = buf_root.getvalue()
            listed_paths = [
                ln.split()[-1]
                for ln in root_out.splitlines()
                if ln and ln[0] in ("-", "d", "l", "b", "c")
            ]
            self.assertIn("/version.txt", listed_paths)
            self.assertIn("/usr/bin/im.elf", listed_paths)
            self.assertIn("/system", listed_paths)
            self.assertIn("/system/init.sh", listed_paths)
            self.assertFalse(any(p == "/proc" or p.startswith("/proc/") for p in listed_paths))
            self.assertFalse(any(p == "/sys" or p.startswith("/sys/") for p in listed_paths))

            # Explicit '/proc' and '/sys' are allowed
            buf_proc = io.StringIO()
            with contextlib.redirect_stdout(buf_proc):
                cam.cmd_lsr("/proc")
            self.assertIn("/proc/meminfo", buf_proc.getvalue())

            buf_sys = io.StringIO()
            with contextlib.redirect_stdout(buf_sys):
                cam.cmd_lsr("/sys")
            self.assertIn("/sys/module/liro/refcnt", buf_sys.getvalue())

    @unittest.skipUnless(os.path.exists("/bin/sh") and shutil.which("dd"), "POSIX /bin/sh + dd required")
    def test_real_posix_sh_and_dd_scripts_end_to_end(self) -> None:
        """Execute the actual shell commands emitted by cam.py through real /bin/sh + dd."""
        with tempfile.TemporaryDirectory() as td:
            bin_dir = os.path.join(td, "bin")
            os.makedirs(bin_dir, exist_ok=True)
            bb_path = os.path.join(bin_dir, "busybox")
            with open(bb_path, "w", encoding="utf-8") as f:
                f.write(
                    "#!/bin/sh\n"
                    'ap="$1"; shift\n'
                    'if [ "$ap" = "md5sum" ]; then\n'
                    f'  exec "{sys.executable}" -c \'import hashlib,sys\n'
                    "files=sys.argv[1:]\n"
                    "if not files:\n"
                    "    print(hashlib.md5(sys.stdin.buffer.read()).hexdigest() + \"  -\")\n"
                    "for p in files:\n"
                    "    print(hashlib.md5(open(p,\"rb\").read()).hexdigest() + \"  \" + p)\n"
                    '\' "$@"\n'
                    "fi\n"
                    'exec "$ap" "$@"\n'
                )
            os.chmod(bb_path, 0o755)
            env = dict(os.environ, PATH=f"{bin_dir}:{os.environ.get('PATH', '')}")

            remote_dir = os.path.join(td, "tmp_jiritsu")
            os.makedirs(remote_dir, exist_ok=True)
            target_file = os.path.join(td, "sample space.bin")
            payload = bytes((i * 29 + 5) & 0xFF for i in range(9003))
            with open(target_file, "wb") as f:
                f.write(payload)

            def real_sh(cmd: str, timeout: float = 25.0) -> tuple[int, str]:
                p = subprocess.run(
                    ["/bin/sh", "-c", cmd],
                    capture_output=True,
                    timeout=timeout,
                    env=env,
                )
                return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace")

            def real_read(path: str) -> tuple[int, bytes]:
                if os.path.isfile(path):
                    with open(path, "rb") as rf:
                        return 1, rf.read()
                return 2, b""

            class LocalDeleter:
                def delete_file(self, path: str) -> tuple[int, bytes]:
                    if os.path.exists(path):
                        os.remove(path)
                    return 0, b""

            deleter = LocalDeleter()
            with (
                mock.patch.object(cam, "REMOTE_DIR", remote_dir),
                mock.patch.object(cam, "_conn", deleter),
                mock.patch.object(cam, "C", return_value=deleter),
                mock.patch.object(cam, "sh", side_effect=real_sh),
                mock.patch.object(cam, "read", side_effect=real_read),
            ):
                # Test real /bin/sh + dd for cmd_hex at unaligned offset 700
                out_hex = io.StringIO()
                with contextlib.redirect_stdout(out_hex):
                    cam.cmd_hex(target_file, 700, 80)
                first_hex = " ".join(f"{b:02x}" for b in payload[700:716])
                self.assertIn(f"{700:08x}  {first_hex}", out_hex.getvalue())
                self.assertFalse(os.path.exists(os.path.join(remote_dir, "_hex.bin")))

                # Test real /bin/sh + wc + dd for cmd_tail at unaligned length 1003
                out_tail = io.StringIO()
                with contextlib.redirect_stdout(out_tail):
                    cam.cmd_tail(target_file, 1003)
                exp_tail = payload[-1003:].decode("latin1")
                if not exp_tail.endswith("\n"):
                    exp_tail += "\n"
                self.assertEqual(out_tail.getvalue(), exp_tail)
                self.assertFalse(os.path.exists(os.path.join(remote_dir, "_tail.bin")))


def _fmt_med_range(samples: list[float], unit: str = "ms", scale: float = 1000.0) -> str:
    scaled = [x * scale for x in samples]
    med = statistics.median(scaled)
    lo = min(scaled)
    hi = max(scaled)
    return f"{med:.2f} [{lo:.2f}-{hi:.2f}] {unit}"


def run_benchmarks(rounds: int = 5) -> None:
    """Run interleaved MEASURED and SIMULATED benchmarks and print summary metrics."""
    import random

    print("=== 1. MEASURED Host Benchmarks (interleaved trials) ===")
    for label, sz in [("50 MB", 50 * 1024 * 1024), ("314 MB (nflasha15)", 314_572_800)]:
        a = b"\x5a\xa5\x3c\xc3" * (sz // 4)
        # Force distinct memory buffer (`a is not b_eq`) so C memcmp actually scans the full blob
        b_eq = bytes(bytearray(a))
        assert a is not b_eq
        m = bytearray(a)
        m[sz // 2] ^= 0xFF
        m[sz - 1] ^= 0xFF
        b_mod = bytes(m)
        del m

        modes: list[tuple[str, bytes, bool]] = [
            ("unmodified (vs stock `==`)", b_eq, True),
            ("unmodified (vs byte loop)", b_eq, False),
            ("modified (2 diffs)", b_mod, False),
        ]
        if sz <= 60_000_000:
            # Honest no-gain case: every 1 KB sub-block modified
            m_all = bytearray(a)
            for pos in range(0, sz, 1024):
                m_all[pos] ^= 0xFF
            modes.append(("100% dirty (every 1 KB modified)", bytes(m_all), False))
            del m_all

        for mode_name, target_b, use_eq_op in modes:
            t_stock: list[float] = []
            t_fast: list[float] = []
            r_trials = 3 if (sz > 100_000_000 and not use_eq_op) else rounds
            for r in range(r_trials):
                if r % 2 == 0:
                    t0 = time.perf_counter()
                    c0 = (0 if a == target_b else 1) if use_eq_op else sum(1 for x, y in zip(a, target_b) if x != y)
                    t_stock.append(time.perf_counter() - t0)

                    t0 = time.perf_counter()
                    c1, _ = cam._count_and_sample_diffs(a, target_b)
                    t_fast.append(time.perf_counter() - t0)
                else:
                    t0 = time.perf_counter()
                    c1, _ = cam._count_and_sample_diffs(a, target_b)
                    t_fast.append(time.perf_counter() - t0)

                    t0 = time.perf_counter()
                    c0 = (0 if a == target_b else 1) if use_eq_op else sum(1 for x, y in zip(a, target_b) if x != y)
                    t_stock.append(time.perf_counter() - t0)
                assert c0 == c1
            sp = statistics.median(t_stock) / max(statistics.median(t_fast), 1e-9)
            print(
                f"  diff {label} {mode_name}: stock={_fmt_med_range(t_stock)} | "
                f"branch={_fmt_med_range(t_fast)} | speedup={sp:.1f}x"
            )
        del a, b_eq, b_mod

    # Local dd bs=1 vs bs=512 MEASURED benchmark (5 MB log, last 4 KB & last 64 KB)
    if shutil.which("dd"):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "access.log")
            dst1 = os.path.join(td, "out1.bin")
            dst512 = os.path.join(td, "out512.bin")
            sz_log = 5 * 1024 * 1024 + 137
            with open(src, "wb") as f:
                f.write(os.urandom(sz_log))
            for nbytes in (4096, 65536):
                skip1 = sz_log - nbytes
                skip512 = skip1 // 512
                cnt512 = (sz_log - skip512 * 512 + 511) // 512 + 2
                t_bs1: list[float] = []
                t_bs512: list[float] = []
                for r in range(rounds):
                    if r % 2 == 0:
                        t0 = time.perf_counter()
                        subprocess.run(
                            ["dd", f"if={src}", f"of={dst1}", "bs=1", f"skip={skip1}"],
                            stderr=subprocess.DEVNULL,
                            check=True,
                        )
                        t_bs1.append(time.perf_counter() - t0)
                        t0 = time.perf_counter()
                        subprocess.run(
                            ["dd", f"if={src}", f"of={dst512}", "bs=512", f"skip={skip512}", f"count={cnt512}"],
                            stderr=subprocess.DEVNULL,
                            check=True,
                        )
                        with open(dst512, "rb") as rf:
                            _ = rf.read()[-nbytes:]
                        t_bs512.append(time.perf_counter() - t0)
                    else:
                        t0 = time.perf_counter()
                        subprocess.run(
                            ["dd", f"if={src}", f"of={dst512}", "bs=512", f"skip={skip512}", f"count={cnt512}"],
                            stderr=subprocess.DEVNULL,
                            check=True,
                        )
                        with open(dst512, "rb") as rf:
                            _ = rf.read()[-nbytes:]
                        t_bs512.append(time.perf_counter() - t0)
                        t0 = time.perf_counter()
                        subprocess.run(
                            ["dd", f"if={src}", f"of={dst1}", "bs=1", f"skip={skip1}"],
                            stderr=subprocess.DEVNULL,
                            check=True,
                        )
                        t_bs1.append(time.perf_counter() - t0)
                with open(dst1, "rb") as f1, open(dst512, "rb") as f2:
                    assert f1.read() == f2.read()[-nbytes:]
                sp_dd = statistics.median(t_bs1) / max(statistics.median(t_bs512), 1e-9)
                print(
                    f"  local dd tail (5 MB, last {nbytes // 1024} KB): bs=1={_fmt_med_range(t_bs1)} | "
                    f"bs=512={_fmt_med_range(t_bs512)} | speedup={sp_dd:.1f}x"
                )

    # _save_state repeat cmd_caps MEASURED host execution
    t_caps_miss_host: list[float] = []
    t_caps_hit_host: list[float] = []
    with tempfile.TemporaryDirectory() as td:
        fake = FakeCameraHarness(fw203=True)
        with fake.patch_cam(td) as (_, _, state_file):
            with contextlib.redirect_stdout(io.StringIO()):
                cam.cmd_caps(refresh=False)
            assert os.path.isfile(state_file)
            missing_state = os.path.join(td, "missing_parent_dir", ".cam_state.json")
            for r in range(rounds):
                if r % 2 == 0:
                    t0 = time.perf_counter()
                    with contextlib.redirect_stdout(io.StringIO()):
                        cam.cmd_caps(refresh=False)
                    t_caps_hit_host.append(time.perf_counter() - t0)

                    t0 = time.perf_counter()
                    try:
                        with open(missing_state, "w", encoding="utf-8") as f:
                            f.write("{}")
                    except FileNotFoundError:
                        pass
                    fake.cam_sh("busybox --list")
                    t_caps_miss_host.append(time.perf_counter() - t0)
                else:
                    t0 = time.perf_counter()
                    try:
                        with open(missing_state, "w", encoding="utf-8") as f:
                            f.write("{}")
                    except FileNotFoundError:
                        pass
                    fake.cam_sh("busybox --list")
                    t_caps_miss_host.append(time.perf_counter() - t0)

                    t0 = time.perf_counter()
                    with contextlib.redirect_stdout(io.StringIO()):
                        cam.cmd_caps(refresh=False)
                    t_caps_hit_host.append(time.perf_counter() - t0)
    print(
        f"  repeat cmd_caps host CPU: branch cached={_fmt_med_range(t_caps_hit_host)} (0 sh) | "
        f"stock cache-miss={_fmt_med_range(t_caps_miss_host)} (+1 sh round-trip)"
    )

    print("\n=== 2. SIMULATED USB Session Benchmarks (7 interleaved trials, +-10% jitter) ===")
    print(
        f"  Assumptions: sh_overhead={FakeCameraHarness.SIM_SH_LATENCY_S:.2f}s, "
        f"rpc={FakeCameraHarness.SIM_RPC_LATENCY_S*1000:.1f}ms, "
        f"usb_bw={FakeCameraHarness.SIM_USB_BW_BPS/1048576:.0f}MB/s, "
        f"nand_bw={FakeCameraHarness.SIM_NAND_BW_BPS/1048576:.0f}MB/s, "
        f"dd_bs1_syscall={FakeCameraHarness.SIM_SYSCALL_PAIR_S*1e6:.1f}us"
    )
    H = FakeCameraHarness
    total_nand = sum(sz for sz, _ in cam.PARTS.values())
    sz_p15 = cam.PARTS["nflasha15"][0]
    sz_39m = int(3.9 * 1024 * 1024)
    sz_50m = 50 * 1024 * 1024
    im_plus_lib = 14 * 1024 * 1024 + 512 * 1024
    tot_verify = sum(cam.PARTS[d][0] for d in ("nflasha4", "nflasha6", "nflasha7", "nflasha15"))

    workloads = [
        (
            "cmd_parts(probe=True) [18 parts, 1.46 GB]",
            lambda j: (18 * H.SIM_RPC_LATENCY_S + total_nand / H.SIM_USB_BW_BPS + total_nand / H.SIM_NAND_BW_BPS) * j,
            lambda j: (H.SIM_SH_LATENCY_S + 10 * H.SIM_RPC_LATENCY_S + 144 / H.SIM_USB_BW_BPS + 144 / H.SIM_NAND_BW_BPS) * j,
            "18 reads, 1.46 GB USB (fails FW 2.03)",
            "1 sh, 144 B USB",
        ),
        (
            "cmd_hex('/dev/nflasha15', 700, 256) [block dev]",
            lambda j: (H.SIM_SH_LATENCY_S + H.SIM_RPC_LATENCY_S + sz_p15 / H.SIM_USB_BW_BPS + sz_p15 / H.SIM_NAND_BW_BPS) * j,
            lambda j: (H.SIM_SH_LATENCY_S + 11 * H.SIM_RPC_LATENCY_S + 512 / H.SIM_USB_BW_BPS + 512 / H.SIM_NAND_BW_BPS) * j,
            "1 sh + 314 MB USB (fails FW 2.03)",
            "1 sh, 512 B USB",
        ),
        (
            "cmd_hex('/log/big20m.bin', 0, 256) [>8 MB file]",
            lambda j: (4 * H.SIM_SH_LATENCY_S + 29 * H.SIM_RPC_LATENCY_S + 512 / H.SIM_USB_BW_BPS) * j,
            lambda j: (H.SIM_SH_LATENCY_S + 11 * H.SIM_RPC_LATENCY_S + 512 / H.SIM_USB_BW_BPS) * j,
            "4 sh + /log stage (fails FW 2.03)",
            "1 sh, 512 B USB",
        ),
        (
            "cmd_tail('/log/log39m.dat', 4096) [3.9 MB log]",
            lambda j: (H.SIM_SH_LATENCY_S + H.SIM_RPC_LATENCY_S + sz_39m / H.SIM_USB_BW_BPS + sz_39m / H.SIM_NAND_BW_BPS) * j,
            lambda j: (H.SIM_SH_LATENCY_S + 11 * H.SIM_RPC_LATENCY_S + 4608 / H.SIM_USB_BW_BPS + sz_39m / H.SIM_NAND_BW_BPS) * j,
            "1 sh + 3.9 MB USB (fails FW 2.03)",
            "1 sh, 4.5 KB USB",
        ),
        (
            "cmd_tail('/log/log50m.dat', 4096) [50 MB log]",
            lambda j: (4 * H.SIM_SH_LATENCY_S + 29 * H.SIM_RPC_LATENCY_S + 4096 * H.SIM_SYSCALL_PAIR_S + 4096 / H.SIM_USB_BW_BPS) * j,
            lambda j: (H.SIM_SH_LATENCY_S + 11 * H.SIM_RPC_LATENCY_S + 4608 / H.SIM_USB_BW_BPS + sz_50m / H.SIM_NAND_BW_BPS) * j,
            "4 sh, dd bs=1 (fails FW 2.03)",
            "1 sh, dd bs=512, 4.5 KB USB",
        ),
        (
            "cmd_info() [FW 2.02, 14.5 MB ELF+SO]",
            lambda j: (5 * H.SIM_RPC_LATENCY_S + im_plus_lib / H.SIM_USB_BW_BPS + im_plus_lib / H.SIM_NAND_BW_BPS) * j,
            lambda j: (H.SIM_SH_LATENCY_S + 12 * H.SIM_RPC_LATENCY_S) * j,
            "0 sh, 14.5 MB USB ELF download",
            "1 sh (ls -lnL), 0 B ELF download",
        ),
        (
            "cmd_info() [FW 2.03, resp=128]",
            lambda j: (2 * H.SIM_SH_LATENCY_S + 19 * H.SIM_RPC_LATENCY_S + im_plus_lib / H.SIM_NAND_BW_BPS) * j,
            lambda j: (H.SIM_SH_LATENCY_S + 12 * H.SIM_RPC_LATENCY_S) * j,
            "2 sh + 14.5 MB wc -c NAND scan",
            "1 sh (version + ls -lnL)",
        ),
        (
            "cmd_snapshot() [12 diagnostic files]",
            lambda j: (12 * (H.SIM_SH_LATENCY_S + 7 * H.SIM_RPC_LATENCY_S)) * j,
            lambda j: (H.SIM_SH_LATENCY_S + 7 * H.SIM_RPC_LATENCY_S) * j,
            "12 sh calls",
            "1 batched nonce sh call",
        ),
        (
            "cmd_verify() [4 parts = 352 MB, matching]",
            lambda j: (4 * H.SIM_RPC_LATENCY_S + tot_verify / H.SIM_USB_BW_BPS + tot_verify / H.SIM_NAND_BW_BPS) * j,
            lambda j: (H.SIM_SH_LATENCY_S + 7 * H.SIM_RPC_LATENCY_S + tot_verify / H.SIM_NAND_BW_BPS) * j,
            "352 MB USB download (fails FW 2.03)",
            "1 sh md5sum, 0 B USB download",
        ),
        (
            "cmd_verify() [352 MB, 1B diff in nflasha15]",
            lambda j: (4 * H.SIM_RPC_LATENCY_S + tot_verify / H.SIM_USB_BW_BPS + tot_verify / H.SIM_NAND_BW_BPS + 4.36) * j,
            lambda j: (H.SIM_SH_LATENCY_S + 8 * H.SIM_RPC_LATENCY_S + (tot_verify + sz_p15) / H.SIM_NAND_BW_BPS + sz_p15 / H.SIM_USB_BW_BPS + 0.02) * j,
            "352 MB USB + 4.36s Python zip diff",
            "1 sh md5sum + 314 MB USB + 0.02s diff",
        ),
        (
            "cmd_caps() [repeat invocation]",
            lambda j: (H.SIM_SH_LATENCY_S + 7 * H.SIM_RPC_LATENCY_S) * j,
            lambda j: 0.00003 * j,
            "1 sh every run (.cam_state ENOENT)",
            "0 sh (local .cam_state.json hit)",
        ),
        (
            "cmd_lsr('/') [root tree walk]",
            lambda j: (H.SIM_SH_LATENCY_S + 18.0) * j,
            lambda j: (H.SIM_SH_LATENCY_S + 0.35) * j,
            "1 sh traversing /proc + /sys",
            "1 sh skipping /proc + /sys",
        ),
    ]

    for idx, (name, fn_stock, fn_branch, note_s, note_b) in enumerate(workloads):
        rng = random.Random(20261225 + idx)
        s_vals: list[float] = []
        b_vals: list[float] = []
        for r in range(7):
            j = rng.uniform(0.90, 1.10)
            if r % 2 == 0:
                s_vals.append(fn_stock(j))
                b_vals.append(fn_branch(j))
            else:
                b_vals.append(fn_branch(j))
                s_vals.append(fn_stock(j))
        sp = statistics.median(s_vals) / max(statistics.median(b_vals), 1e-9)
        print(
            f"  {name}: stock={_fmt_med_range(s_vals, 's', 1.0)} ({note_s}) -> "
            f"branch={_fmt_med_range(b_vals, 's', 1.0)} ({note_b}) | speedup={sp:.1f}x"
        )


if __name__ == "__main__":
    if "--bench" in sys.argv:
        sys.argv.remove("--bench")
        run_benchmarks()
    else:
        unittest.main()
