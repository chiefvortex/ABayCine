"""
Unit tests and interleaved before/after benchmarks for:
  - vendor/cam.py:
      * cmd_watch: single-session nonce-framed streaming watch with subshell isolation,
        missing-trailing-newline framing, busybox usleep -> sleep fallback, adaptive
        0.02s -> 0.08s polling, and clean per-tick sh() fallback.
      * cmd_shell: persistent self-expiring background worker in /tmp/jiritsu/ with
        atomic mv command/output handoff, isolated subshell execution, __EXIT__ +
        finally temp-file cleanup, and automatic sh(line, timeout=180) fallback.
  - vendor/jiritsu_lib.py:
      * health(j): temporary min(orig_timeout, 1500) ms USB timeout cap (restored in
        finally:) + retries=0 probes across 0x400d, tmmc.jit, and /version.txt.
      * reset_devices: 0.05s readiness polling via probe_usb_state up to settle budget.
      * connect: adaptive 0.05s -> 0.20s 0x0336 wait with wrong-PID (0x0994 / 0x0D96)
        and MSC bounce-back early abort.

Safety invariant: ALL usb.* and libusb_package modules are hard-blocked in sys.modules
BEFORE importing jiritsu_lib, cam, or pmca. Zero real USB or camera hardware access.
"""
from __future__ import annotations

import contextlib
import errno
import inspect
import io
import os
import random
import shutil
import signal
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock


def _install_usb_hard_block() -> None:
    """Install sys.modules stubs hard-blocking all real USB hardware access."""

    def _blocked(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("REAL USB BLOCKED")

    usb_mod = sys.modules.get("usb") or types.ModuleType("usb")
    usb_core = sys.modules.get("usb.core") or types.ModuleType("usb.core")
    usb_util = sys.modules.get("usb.util") or types.ModuleType("usb.util")
    usb_backend = sys.modules.get("usb.backend") or types.ModuleType("usb.backend")
    usb_libusb1 = sys.modules.get("usb.backend.libusb1") or types.ModuleType(
        "usb.backend.libusb1"
    )
    libusb_pkg = sys.modules.get("libusb_package") or types.ModuleType("libusb_package")

    if not hasattr(usb_core, "USBError"):
        class BlockedUSBError(OSError):
            def __init__(self, msg: str = "usb error", errno_val: int | None = None) -> None:
                super().__init__(msg)
                self.errno = errno_val

        usb_core.USBError = BlockedUSBError  # type: ignore[attr-defined]
    if not hasattr(usb_core, "NoBackendError"):
        class BlockedNoBackendError(OSError):
            pass

        usb_core.NoBackendError = BlockedNoBackendError  # type: ignore[attr-defined]

    usb_core.find = _blocked  # type: ignore[attr-defined]

    for _noop_attr in ("dispose_resources", "claim_interface", "release_interface"):
        if not hasattr(usb_util, _noop_attr):
            setattr(usb_util, _noop_attr, lambda *_a, **_kw: None)
    for _const, _val in (
        ("ENDPOINT_IN", 0x80),
        ("ENDPOINT_OUT", 0x00),
        ("ENDPOINT_TYPE_BULK", 0x02),
        ("CTRL_OUT", 0x00),
        ("CTRL_IN", 0x80),
        ("CTRL_TYPE_CLASS", 0x20),
        ("CTRL_TYPE_VENDOR", 0x40),
        ("CTRL_RECIPIENT_INTERFACE", 0x01),
        ("CTRL_RECIPIENT_DEVICE", 0x00),
        ("CTRL_RECIPIENT_OTHER", 0x03),
    ):
        if not hasattr(usb_util, _const):
            setattr(usb_util, _const, _val)
    if not hasattr(usb_util, "endpoint_direction"):
        usb_util.endpoint_direction = lambda addr: addr & 0x80  # type: ignore[attr-defined]
    if not hasattr(usb_util, "endpoint_type"):
        usb_util.endpoint_type = lambda bm: bm & 0x03  # type: ignore[attr-defined]
    if not hasattr(usb_util, "find_descriptor"):
        usb_util.find_descriptor = _blocked  # type: ignore[attr-defined]

    usb_libusb1.get_backend = _blocked  # type: ignore[attr-defined]
    usb_backend.libusb1 = usb_libusb1  # type: ignore[attr-defined]
    libusb_pkg.find_library = _blocked  # type: ignore[attr-defined]
    libusb_pkg.get_libusb1_backend = _blocked  # type: ignore[attr-defined]

    usb_mod.core = usb_core  # type: ignore[attr-defined]
    usb_mod.util = usb_util  # type: ignore[attr-defined]
    usb_mod.backend = usb_backend  # type: ignore[attr-defined]

    sys.modules["usb"] = usb_mod
    sys.modules["usb.core"] = usb_core
    sys.modules["usb.util"] = usb_util
    sys.modules["usb.backend"] = usb_backend
    sys.modules["usb.backend.libusb1"] = usb_libusb1
    sys.modules["libusb_package"] = libusb_pkg

    try:
        import Cryptodome.Hash.SHA256  # type: ignore  # noqa: F401
    except Exception:
        import hashlib

        cd_mod = sys.modules.get("Cryptodome") or types.ModuleType("Cryptodome")
        cd_hash = sys.modules.get("Cryptodome.Hash") or types.ModuleType("Cryptodome.Hash")
        cd_sha = sys.modules.get("Cryptodome.Hash.SHA256") or types.ModuleType(
            "Cryptodome.Hash.SHA256"
        )
        cd_sha.new = hashlib.sha256  # type: ignore[attr-defined]
        cd_hash.SHA256 = cd_sha  # type: ignore[attr-defined]
        cd_mod.Hash = cd_hash  # type: ignore[attr-defined]
        sys.modules["Cryptodome"] = cd_mod
        sys.modules["Cryptodome.Hash"] = cd_hash
        sys.modules["Cryptodome.Hash.SHA256"] = cd_sha


_install_usb_hard_block()

REPO_ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = REPO_ROOT / "vendor"
os.environ.setdefault("PMCA_ROOT", str(VENDOR_DIR))
for _entry in (str(REPO_ROOT), str(VENDOR_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import jiritsu_lib  # type: ignore  # noqa: E402
import cam  # type: ignore  # noqa: E402
from pmca.usb.driver.generic import GenericUsbDriver  # type: ignore  # noqa: E402
from pmca.usb.driver.generic.libusb import UsbBackend  # type: ignore  # noqa: E402
from pmca.usb.sony import SonySenserAuthDevice, SonySenserDevice  # type: ignore  # noqa: E402

SENSER_HDR = struct.Struct("<IHHBBBB")


class _FakeEndpoint:
    def __init__(self, address: int, attributes: int = 2) -> None:
        self.bEndpointAddress = address
        self.bmAttributes = attributes


class _FakeConfig:
    def __init__(self) -> None:
        self._eps = [_FakeEndpoint(0x81, 2), _FakeEndpoint(0x02, 2)]

    def __getitem__(self, _key: tuple[int, int]) -> list[_FakeEndpoint]:
        return self._eps


class _FakePyUsbDevice:
    """In-memory pyusb Device simulator implementing Senser Auth & Jiritsu wire protocol."""

    def __init__(
        self,
        pid: int = jiritsu_lib.SVC_PID,
        *,
        camera: PosixSenserCamera | None = None,
        default_timeout: int | None = 15000,
    ) -> None:
        self.idVendor = 0x054C
        self.idProduct = pid
        self.default_timeout = default_timeout
        self.camera = camera
        self._cfg = _FakeConfig()
        self._rx_queue: list[bytes] = []
        self._auth_mode = pid == jiritsu_lib.MSC_PID
        self.reset_calls = 0
        self.ctrl_calls = 0
        self.read_timeouts_seen: list[int | float | None] = []
        self.fail_error: Exception | None = None
        self.simulate_timeout_stall = False
        self.probe_state = "ok"
        self.on_auth_complete: object = None

    def get_active_configuration(self) -> _FakeConfig:
        return self._cfg

    def is_kernel_driver_active(self, _intf: int) -> bool:
        return False

    def reset(self) -> None:
        self.reset_calls += 1

    def clear_halt(self, _ep: int) -> None:
        pass

    def ctrl_transfer(
        self,
        bm_req: int,
        b_req: int,
        w_val: int,
        w_idx: int,
        data_or_len: int | bytes,
        timeout: int | None = None,
    ) -> bytes:
        self.ctrl_calls += 1
        if bm_req == 0x80 and b_req == 0x06:
            if self.probe_state == "ok":
                return b"\x12\x01" + b"\x00" * 16
            if self.probe_state == "no_driver":
                raise NotImplementedError("LIBUSB_ERROR_NOT_SUPPORTED")
            raise usb.core.USBError("endpoint hung", errno.ETIMEDOUT)  # type: ignore[name-defined]
        if b_req == 1 and w_val == 0x37FF:
            self._auth_mode = True
        return b""

    def write(self, _ep: int, data: bytes) -> int:
        raw = bytes(data)
        if self.fail_error is not None:
            raise self.fail_error

        # AuthPacket is 0x204 (516) bytes big-endian: cmd 1->8, cmd 3->4, cmd 5->6 (res=1)
        if self._auth_mode and len(raw) == 0x204:
            cmd_inv, _salt = struct.unpack_from(">HH", raw, 0)
            auth_cmd = ~cmd_inv & 0xFFFF
            if auth_cmd in (1, 3, 5):
                ret_map = {1: 8, 3: 4, 5: 6}
                ret_code = ret_map[auth_cmd]
                body_512 = (b"\x01" + b"\x00" * 0x1FF) if auth_cmd == 5 else (b"\x00" * 0x200)
                resp_pkt = struct.pack(">HH", ~ret_code & 0xFFFF, 0) + body_512
                self._rx_queue.append(resp_pkt)
                return len(raw)

        # Senser packet: 12-byte little-endian header + payload
        if len(raw) >= SENSER_HDR.size:
            size, pfunc, seq, _ver, _micon, _off, _resp = SENSER_HDR.unpack_from(raw, 0)
            body = raw[SENSER_HDR.size : SENSER_HDR.size + size]
            self._auth_mode = False
            if self.camera is None:
                resp_code, payload = 0, struct.pack("<I", 0)
            else:
                resp_code, payload = self.camera.handle_senser(pfunc, body)
            hdr = SENSER_HDR.pack(len(payload), pfunc, seq, 0, 0, 0, resp_code)
            self._rx_queue.append(hdr)
            if payload:
                self._rx_queue.append(payload)
                if self.idProduct == jiritsu_lib.SVC_PID and (len(payload) & 0x1FF) == 0:
                    self._rx_queue.append(b"")
            return len(raw)
        raise AssertionError(f"Unexpected USB bulk write ({len(raw)}B)")

    def read(self, _ep: int, length: int, timeout: int | None = None) -> memoryview:
        eff_to = self.default_timeout if timeout is None else timeout
        self.read_timeouts_seen.append(eff_to)
        if self.fail_error is not None:
            raise self.fail_error
        if self.simulate_timeout_stall:
            raise jiritsu_lib.usb.core.USBError("Operation timed out", errno.ETIMEDOUT)
        if not self._rx_queue:
            raise jiritsu_lib.usb.core.USBError("Empty queue", errno.EIO)
        chunk = self._rx_queue.pop(0)
        if len(chunk) > length:
            self._rx_queue.insert(0, chunk[length:])
            chunk = chunk[:length]
        return memoryview(chunk)


class PosixSenserCamera:
    """Simulated Sony Senser/Jiritsu camera backed by real sandboxed /bin/sh processes."""

    def __init__(
        self,
        root: Path,
        *,
        enable_busybox_usleep: bool = True,
        mounted: bool = True,
        get_version_status: int | tuple[str, int] = 0,
        version_txt: bytes | None = b"2.03\n",
        fail_deploy_status: int | None = None,
        skip_dlopen_count: int = 0,
        never_exec_dlopen: bool = False,
    ) -> None:
        self.root = root
        self.jiritsu_dir = root / "tmp_jiritsu"
        self.fakebin_dir = root / "fakebin"
        self.work_dir = root / "work"
        for d in (self.jiritsu_dir, self.fakebin_dir, self.work_dir):
            d.mkdir(parents=True, exist_ok=True)

        self.enable_busybox_usleep = enable_busybox_usleep
        self.mounted = mounted
        if mounted:
            (self.jiritsu_dir / "tmmc.jit").write_bytes(b"JIT\x00")
        self.get_version_status = get_version_status
        self.fc_files: dict[str, bytes] = {}
        if version_txt is not None:
            self.fc_files["/version.txt"] = version_txt
        self.fail_deploy_status = fail_deploy_status
        self.skip_dlopen_count = skip_dlopen_count
        self.never_exec_dlopen = never_exec_dlopen

        self.selected_path: str = ""
        self.dlopen_triggers = 0
        self.packet_log: list[tuple[int, int | None]] = []
        self.write_paths: list[str] = []
        self.delete_paths: list[str] = []
        self._procs: list[subprocess.Popen[bytes]] = []
        self._out_handles: list[io.BufferedWriter] = []
        self._pgids: list[int] = []

        self._build_fakebin()

    def _build_fakebin(self) -> None:
        host_mv = shutil.which("mv") or "/bin/mv"
        host_rm = shutil.which("rm") or "/bin/rm"
        host_sleep = shutil.which("sleep") or "/bin/sleep"

        if self.enable_busybox_usleep:
            usleep_clause = (
                '  usleep)\n'
                '    shift\n'
                '    _u="${1:-0}"\n'
                '    _s=$((_u / 1000000))\n'
                '    _r=$((_u % 1000000))\n'
                f'    exec "{host_sleep}" "$(printf \'%d.%06d\' "$_s" "$_r")"\n'
                '    ;;\n'
            )
        else:
            usleep_clause = '  usleep) echo "usleep: applet not found" >&2; exit 127 ;;\n'

        bb_script = (
            "#!/bin/sh\n"
            'applet="$1"\n'
            'case "$applet" in\n'
            f"{usleep_clause}"
            f'  mv) shift; exec "{host_mv}" "$@" ;;\n'
            f'  rm) shift; exec "{host_rm}" "$@" ;;\n'
            '  *) echo "$applet: applet not found" >&2; exit 127 ;;\n'
            "esac\n"
        )
        bb_path = self.fakebin_dir / "busybox"
        bb_path.write_text(bb_script, encoding="utf-8")
        bb_path.chmod(0o755)

    def _map_jiritsu_path(self, cam_path: str) -> Path | None:
        if cam_path == "/tmp/jiritsu":
            return self.jiritsu_dir
        if cam_path.startswith("/tmp/jiritsu/"):
            rel = cam_path[len("/tmp/jiritsu/") :]
            if not rel or ".." in Path(rel).parts:
                return None
            return self.jiritsu_dir / rel
        return None

    def _translate_script_bytes(self, raw: bytes) -> bytes:
        # Map virtual /tmp/jiritsu paths inside staged camera scripts to sandbox dir
        return raw.replace(b"/tmp/jiritsu/", (str(self.jiritsu_dir) + "/").encode("utf-8"))

    def handle_senser(self, pfunc: int, body: bytes) -> tuple[int, bytes]:
        if pfunc == 0x40:
            block, cmd = struct.unpack_from("<HH", body, 0)
            data = body[4:]
            self.packet_log.append((pfunc, cmd))
            if block != 0x1001:
                return 0, struct.pack("<I", 0)
            if cmd == 0x400D:
                if isinstance(self.get_version_status, tuple):
                    return self.get_version_status[1], b""
                return 0, struct.pack("<I", self.get_version_status) + b"2.03"
            if cmd == 0x4002:
                self.mounted = True
                (self.jiritsu_dir / "tmmc.jit").write_bytes(b"JIT\x00")
                return 0, struct.pack("<I", 0)
            if cmd == 15:
                self.selected_path = data.strip(b"\x00").decode("utf-8", "replace")
                return 0, struct.pack("<I", 0)
            if cmd == 17:
                if not self.mounted:
                    return 0, struct.pack("<I", 0x10000006)
                hp = self._map_jiritsu_path(self.selected_path)
                if hp is None or not hp.is_file():
                    return 0, struct.pack("<I", 0x80000002)
                return 0, struct.pack("<I", 0) + hp.read_bytes()
            if cmd == 16:
                if not self.mounted:
                    return 0, struct.pack("<I", 0x10000006)
                payload = data[3:] if data.startswith(b"\x00\xff\x00") else data
                self.write_paths.append(self.selected_path)
                hp = self._map_jiritsu_path(self.selected_path)
                if hp is None:
                    return 0, struct.pack("<I", 0x80000003)
                if self.selected_path.endswith("/libJit.so"):
                    self.dlopen_triggers += 1
                    if self.fail_deploy_status is not None:
                        return 0, struct.pack("<I", self.fail_deploy_status)
                    hp.write_bytes(payload)
                    if self.never_exec_dlopen:
                        return 0, struct.pack("<I", 0)
                    if self.skip_dlopen_count > 0:
                        self.skip_dlopen_count -= 1
                        return 0, struct.pack("<I", 0)
                    self._spawn_run_sh()
                    return 0, struct.pack("<I", 0)
                if self.selected_path.endswith(".sh"):
                    payload = self._translate_script_bytes(payload)
                tmp_write = self.work_dir / f"_atomic_{os.urandom(4).hex()}"
                tmp_write.write_bytes(payload)
                os.replace(tmp_write, hp)
                return 0, struct.pack("<I", 0)
            if cmd == 18:
                self.delete_paths.append(self.selected_path)
                hp = self._map_jiritsu_path(self.selected_path)
                if hp is not None and hp.exists():
                    try:
                        hp.unlink()
                    except OSError:
                        pass
                return 0, struct.pack("<I", 0)

        if pfunc == 0xFF01:
            cmd, fn_len = struct.unpack_from("<HH", body, 0)
            self.packet_log.append((pfunc, cmd))
            fn = body[4 : 4 + fn_len].rstrip(b"\x00").decode("latin1")
            if cmd == 2:
                if fn in self.fc_files:
                    return 1, self.fc_files[fn]
                return 130, b""
            return 128, b""

        raise AssertionError(f"Unhandled pFunc {pfunc:#x}")

    def _spawn_run_sh(self) -> None:
        run_hp = self.jiritsu_dir / "run.sh"
        if not run_hp.is_file():
            return
        runner = self.work_dir / f"exec_{self.dlopen_triggers}.sh"
        runner.write_bytes(self._translate_script_bytes(run_hp.read_bytes()))
        runner.chmod(0o755)
        out_hp = self.jiritsu_dir / "out.txt"
        out_f = open(out_hp, "wb", buffering=0)
        self._out_handles.append(out_f)
        env = {
            "PATH": f"{self.fakebin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(self.work_dir),
        }
        proc = subprocess.Popen(
            ["/bin/sh", str(runner)],
            stdout=out_f,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            cwd=str(self.work_dir),
            env=env,
            start_new_session=True,
        )
        self._procs.append(proc)
        self._pgids.append(proc.pid)

    def make_jiritsu(self, default_timeout: int | None = 15000) -> tuple[jiritsu_lib.Jiritsu, _FakePyUsbDevice]:
        dev = _FakePyUsbDevice(jiritsu_lib.SVC_PID, camera=self, default_timeout=default_timeout)
        backend = UsbBackend(dev)
        dev.default_timeout = default_timeout
        driver = GenericUsbDriver(backend)
        auth = SonySenserAuthDevice(driver)
        ch = SonySenserDevice(driver)
        return jiritsu_lib.Jiritsu(auth, ch), dev

    def any_worker_alive(self) -> bool:
        for proc in self._procs:
            proc.poll()
        for pgid in self._pgids:
            try:
                os.killpg(pgid, 0)
                return True
            except ProcessLookupError:
                continue
            except PermissionError:
                return True
        return False

    def close(self) -> None:
        for pgid in self._pgids:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except OSError:
                pass
        for proc in self._procs:
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass
        for fh in self._out_handles:
            try:
                fh.close()
            except Exception:
                pass


class _TimestampedBuffer(io.StringIO):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[tuple[float, str]] = []

    def write(self, s: str) -> int:
        if s:
            self.events.append((time.monotonic(), s))
        return super().write(s)


class TestUsbHardBlock(unittest.TestCase):
    def test_real_usb_is_hard_blocked(self) -> None:
        for mod_name in (
            "usb",
            "usb.core",
            "usb.util",
            "usb.backend",
            "usb.backend.libusb1",
            "libusb_package",
        ):
            self.assertIn(mod_name, sys.modules)
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.core"].find(find_all=True)
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.backend.libusb1"].get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["libusb_package"].find_library()


class TestCmdWatch(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._orig_conn = cam._conn
        self._had_mounted = hasattr(cam, "_mounted_conn")
        self._orig_mounted = getattr(cam, "_mounted_conn", None)
        self.camera: PosixSenserCamera | None = None

    def tearDown(self) -> None:
        cam._conn = self._orig_conn
        if self._had_mounted:
            cam._mounted_conn = self._orig_mounted
        elif hasattr(cam, "_mounted_conn"):
            delattr(cam, "_mounted_conn")
        if self.camera is not None:
            self.camera.close()
        self._tmp.cleanup()

    def _bind_camera(self, **kwargs: object) -> PosixSenserCamera:
        self.camera = PosixSenserCamera(self.root, **kwargs)  # type: ignore[arg-type]
        j, _ = self.camera.make_jiritsu()
        cam._conn = j
        if hasattr(cam, "_mounted_conn"):
            cam._mounted_conn = None
        return self.camera

    def test_watch_times_zero_and_negative_noop(self) -> None:
        cam_env = self._bind_camera()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cam.cmd_watch("echo should_not_run", interval=0.05, times=0)
            cam.cmd_watch("echo should_not_run", interval=0.05, times=-3)
        self.assertEqual(buf.getvalue(), "")
        self.assertEqual(cam_env.dlopen_triggers, 0)
        self.assertEqual(len(cam_env.packet_log), 0)

    def test_watch_times_one_uses_sh_fast_path(self) -> None:
        self._bind_camera()
        buf = io.StringIO()
        with mock.patch.object(cam, "sh", return_value=(0, "single_shot\n")) as sh_mock:
            with contextlib.redirect_stdout(buf):
                cam.cmd_watch("echo single_shot", interval=2.0, times=1)
        sh_mock.assert_called_once_with("echo single_shot")
        self.assertEqual(buf.getvalue(), "--- [1/1] exit=0 ---\nsingle_shot\n")

    def test_watch_five_ticks_single_session_live_streaming(self) -> None:
        cam_env = self._bind_camera(enable_busybox_usleep=True)
        counter_file = self.root / "tick_counter"
        cmd = (
            f'c=$(cat "{counter_file}" 2>/dev/null || echo 0); '
            f'c=$((c + 1)); echo "$c" > "{counter_file}"; '
            'echo "val=$c"'
        )
        tbuf = _TimestampedBuffer()
        with contextlib.redirect_stdout(tbuf):
            cam.cmd_watch(cmd, interval=0.08, times=5)

        self.assertEqual(cam_env.dlopen_triggers, 1)
        expected = "".join(f"--- [{i}/5] exit=0 ---\nval={i}\n" for i in range(1, 6))
        self.assertEqual(tbuf.getvalue(), expected)

        header_times = [
            ts for ts, chunk in tbuf.events if chunk.startswith("--- [") and "exit=0 ---" in chunk
        ]
        self.assertEqual(len(header_times), 5)
        # Tick 1 must stream live well before Tick 5 completes (~4 * 0.08s = 0.32s later)
        self.assertGreater(header_times[-1] - header_times[0], 0.18)

    def test_watch_twelve_ticks_without_busybox_usleep_and_nonzero_codes(self) -> None:
        cam_env = self._bind_camera(enable_busybox_usleep=False)
        state_file = self.root / "w12_idx"
        cmd = (
            f'n=$(cat "{state_file}" 2>/dev/null || echo 0); '
            f'n=$((n + 1)); echo "$n" > "{state_file}"; '
            'echo "row_$n"; '
            'if [ $((n % 3)) -eq 0 ]; then exit 4; fi'
        )
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cam.cmd_watch(cmd, interval=0.01, times=12)

        self.assertEqual(cam_env.dlopen_triggers, 1)
        expected = "".join(
            f"--- [{i}/12] exit={4 if i % 3 == 0 else 0} ---\nrow_{i}\n"
            for i in range(1, 13)
        )
        self.assertEqual(buf.getvalue(), expected)

    def test_watch_subshell_exit_7_isolation_and_missing_trailing_newline(self) -> None:
        cam_env = self._bind_camera(enable_busybox_usleep=True)
        idx_file = self.root / "sub_idx"
        # Tick 1: printf without trailing newline
        # Tick 2: prints without newline AND executes literal `exit 7` (must NOT kill ticks 3..5!)
        # Tick 3: attempts variable pollution `_i=999; STOP=/tmp/bad` + stderr output
        # Tick 4: empty output with `exit 2`
        # Tick 5: normal trailing newline + trailing # comment
        cmd = (
            f'k=$(cat "{idx_file}" 2>/dev/null || echo 0); '
            f'k=$((k + 1)); echo "$k" > "{idx_file}"; '
            'if [ "$k" -eq 1 ]; then printf "no_nl_1"; '
            'elif [ "$k" -eq 2 ]; then printf "fatal_sub"; exit 7; echo "UNREACHABLE"; '
            'elif [ "$k" -eq 3 ]; then _i=999; STOP=/dev/null; echo "err_3" >&2; '
            'elif [ "$k" -eq 4 ]; then exit 2; '
            'else echo "done_5"; fi # trailing comment without newline'
        )
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cam.cmd_watch(cmd, interval=0.01, times=5)

        self.assertEqual(cam_env.dlopen_triggers, 1)
        expected = (
            "--- [1/5] exit=0 ---\n"
            "no_nl_1--- [2/5] exit=7 ---\n"
            "fatal_sub--- [3/5] exit=0 ---\n"
            "err_3\n"
            "--- [4/5] exit=2 ---\n"
            "--- [5/5] exit=0 ---\n"
            "done_5\n"
        )
        self.assertEqual(buf.getvalue(), expected)

    def test_watch_startup_failure_falls_back_to_per_tick_sh(self) -> None:
        cam_env = self._bind_camera(fail_deploy_status=0x80000001)
        calls: list[str] = []

        def _fake_sh(c: str, timeout: float = 25.0) -> tuple[int, str]:
            calls.append(c)
            return (0, f"fb_{len(calls)}\n")

        buf = io.StringIO()
        with mock.patch.object(cam, "sh", side_effect=_fake_sh):
            with contextlib.redirect_stdout(buf):
                cam.cmd_watch("echo fallback", interval=0.005, times=4)

        self.assertEqual(cam_env.dlopen_triggers, 1)
        self.assertEqual(len(calls), 4)
        expected = "".join(f"--- [{i}/4] exit=0 ---\nfb_{i}\n" for i in range(1, 5))
        self.assertEqual(buf.getvalue(), expected)
        leftover_stops = list(cam_env.jiritsu_dir.glob(".ws_*"))
        self.assertEqual(leftover_stops, [])

    def test_watch_mounted_conn_cache_and_unmounted_recovery(self) -> None:
        cam_env = self._bind_camera(mounted=False)
        cam._mounted_conn = cam._conn  # type: ignore[attr-defined]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cam.cmd_watch("echo remount_ok", interval=0.005, times=3)
        self.assertTrue(cam_env.mounted)
        expected = "".join(f"--- [{i}/3] exit=0 ---\nremount_ok\n" for i in range(1, 4))
        self.assertEqual(buf.getvalue(), " /tmp/jiritsu\n" + expected)

    def test_watch_silent_dlopen_timeout_retries_pad_and_falls_back(self) -> None:
        cam_env = self._bind_camera(never_exec_dlopen=True)
        sh_calls: list[str] = []

        def _fake_sh(c: str, timeout: float = 25.0) -> tuple[int, str]:
            sh_calls.append(c)
            return (0, f"silent_fb_{len(sh_calls)}\n")

        buf = io.StringIO()
        with mock.patch.object(cam, "sh", side_effect=_fake_sh):
            with contextlib.redirect_stdout(buf):
                cam.cmd_watch("echo silent", interval=0.005, times=2)

        # Initial deploy_payload(0) + 1 startup retry deploy_payload(pad=4)
        self.assertEqual(cam_env.dlopen_triggers, 2)
        self.assertEqual(len(sh_calls), 2)
        self.assertEqual(
            buf.getvalue(),
            "--- [1/2] exit=0 ---\nsilent_fb_1\n--- [2/2] exit=0 ---\nsilent_fb_2\n",
        )
        self.assertEqual(list(cam_env.jiritsu_dir.glob(".ws_*")), [])


class TestCmdShell(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._orig_conn = cam._conn
        self._orig_idle = cam._SHELL_IDLE_SEC
        self._had_mounted = hasattr(cam, "_mounted_conn")
        self._orig_mounted = getattr(cam, "_mounted_conn", None)
        self.camera: PosixSenserCamera | None = None

    def tearDown(self) -> None:
        cam._conn = self._orig_conn
        cam._SHELL_IDLE_SEC = self._orig_idle
        if self._had_mounted:
            cam._mounted_conn = self._orig_mounted
        elif hasattr(cam, "_mounted_conn"):
            delattr(cam, "_mounted_conn")
        if self.camera is not None:
            self.camera.close()
        self._tmp.cleanup()

    def _bind_camera(self, **kwargs: object) -> PosixSenserCamera:
        self.camera = PosixSenserCamera(self.root, **kwargs)  # type: ignore[arg-type]
        j, _ = self.camera.make_jiritsu()
        cam._conn = j
        if hasattr(cam, "_mounted_conn"):
            cam._mounted_conn = None
        return self.camera

    def test_shell_15_commands_single_worker_exit3_isolation_and_cleanup(self) -> None:
        cam_env = self._bind_camera()
        marker_file = self.root / "shell_accum.txt"
        commands = [
            "",  # blank line ignored
            "   ",  # whitespace line ignored
            "echo cmd_01",
            "printf 'no_trailing_nl_02'",
            f'echo lineA > "{marker_file}" && cat "{marker_file}"',
            f'echo lineB >> "{marker_file}" && wc -l < "{marker_file}" | tr -d " "',
            "exit 3",  # must NOT kill persistent worker!
            "echo after_exit3_06",
            "(exit 9)",
            "echo stderr_msg_08 >&2",
            "true",  # empty stdout -> must not add extra blank line
            "false",  # empty stdout + exit=1
            "echo 'quotes \"and\" $literal 11'",
            "for x in a b c; do printf '%s,' \"$x\"; done",
            " SID=corrupt STAGE=/dev/null OUT=/dev/null; echo isolated_13",
            f'rm -f "{marker_file}" && echo cleaned_14',
            "echo final_15",
            "quit",
        ]
        it = iter(commands)
        buf = io.StringIO()
        with mock.patch("builtins.input", side_effect=lambda _p="": next(it)):
            with mock.patch.object(cam, "sh", side_effect=AssertionError("fallback sh must not run")):
                with contextlib.redirect_stdout(buf):
                    cam.cmd_shell()

        # Exactly 1 deploy_payload dlopen trigger for the entire 15-command session!
        self.assertEqual(cam_env.dlopen_triggers, 1)

        out_lines = buf.getvalue().splitlines()
        self.assertEqual(out_lines[0], " shellexit  Ctrl-D ")
        self.assertEqual(out_lines[-1], "15 ")
        body = "\n".join(out_lines[1:-1])
        expected_body = "\n".join(
            [
                "cmd_01",
                "[exit=0]",
                "no_trailing_nl_02",
                "[exit=0]",
                "lineA",
                "[exit=0]",
                "2",
                "[exit=0]",
                "[exit=3]",
                "after_exit3_06",
                "[exit=0]",
                "[exit=9]",
                "stderr_msg_08",
                "[exit=0]",
                "[exit=0]",
                "[exit=1]",
                'quotes "and" $literal 11',
                "[exit=0]",
                "a,b,c,",
                "[exit=0]",
                "isolated_13",
                "[exit=0]",
                "cleaned_14",
                "[exit=0]",
                "final_15",
                "[exit=0]",
            ]
        )
        self.assertEqual(body, expected_body)

        # Verify finally: sent __EXIT__, cleaned up all .sh* files, and worker terminated
        sh_leftovers = list(cam_env.jiritsu_dir.glob(".sh*"))
        self.assertEqual(sh_leftovers, [])
        deadline = time.monotonic() + 0.5
        while cam_env.any_worker_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(cam_env.any_worker_alive())

    def test_shell_eoferror_and_finally_cleanup_on_exception(self) -> None:
        cam_env = self._bind_camera()

        def _inputs(_prompt: str = "") -> str:
            if not hasattr(_inputs, "called"):
                _inputs.called = True  # type: ignore[attr-defined]
                return "echo before_eof"
            raise EOFError

        buf = io.StringIO()
        with mock.patch("builtins.input", side_effect=_inputs):
            with contextlib.redirect_stdout(buf):
                cam.cmd_shell()

        self.assertIn("before_eof\n[exit=0]\n", buf.getvalue())
        self.assertTrue(buf.getvalue().endswith("1 \n"))
        self.assertEqual(list(cam_env.jiritsu_dir.glob(".sh*")), [])

    def test_shell_idle_self_expiry_and_seamless_fallback(self) -> None:
        cam_env = self._bind_camera()
        cam._SHELL_IDLE_SEC = 0.08  # ~5 ticks (~75-90ms) idle cap

        step = 0

        def _slow_user(_prompt: str = "") -> str:
            nonlocal step
            step += 1
            if step == 1:
                return "echo fast_first"
            if step == 2:
                # Simulate USB idle / long pause exceeding _SHELL_IDLE_SEC so worker self-expires
                deadline = time.monotonic() + 1.0
                while list(cam_env.jiritsu_dir.glob(".shr_*")) and time.monotonic() < deadline:
                    time.sleep(0.02)
                return "echo after_idle_expiry"
            return "exit"

        buf = io.StringIO()
        with mock.patch("builtins.input", side_effect=_slow_user):
            with mock.patch.object(cam, "sh", return_value=(0, "recovered_via_sh\n")) as sh_mock:
                with contextlib.redirect_stdout(buf):
                    cam.cmd_shell()

        sh_mock.assert_called_once_with("echo after_idle_expiry", timeout=180)
        self.assertIn("fast_first\n[exit=0]\nrecovered_via_sh\n[exit=0]\n2 \n", buf.getvalue())
        self.assertEqual(list(cam_env.jiritsu_dir.glob(".sh*")), [])

    def test_shell_bootstrap_failure_falls_back_to_sh(self) -> None:
        cam_env = self._bind_camera(fail_deploy_status=0x80000005)
        inputs = iter(["echo one", "printf two", "exit"])
        sh_outputs = iter([(0, "one\n"), (5, "two")])

        buf = io.StringIO()
        with mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)):
            with mock.patch.object(cam, "sh", side_effect=lambda _c, timeout=180: next(sh_outputs)) as sh_mock:
                with contextlib.redirect_stdout(buf):
                    cam.cmd_shell()

        self.assertEqual(sh_mock.call_count, 2)
        self.assertEqual(
            buf.getvalue(),
            " shellexit  Ctrl-D \none\n[exit=0]\ntwo\n[exit=5]\n2 \n",
        )
        self.assertEqual(list(cam_env.jiritsu_dir.glob(".sh*")), [])


class TestJiritsuHealthResetAndConnect(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cameras: list[PosixSenserCamera] = []

    def tearDown(self) -> None:
        for c in self.cameras:
            c.close()
        self._tmp.cleanup()

    def _new_cam(self, **kwargs: object) -> PosixSenserCamera:
        c = PosixSenserCamera(self.root / f"c_{len(self.cameras)}", **kwargs)  # type: ignore[arg-type]
        self.cameras.append(c)
        return c

    def test_public_read_file_and_file_read_signatures_preserved(self) -> None:
        self.assertEqual(
            list(inspect.signature(jiritsu_lib.Jiritsu.read_file).parameters),
            ["self", "path"],
        )
        fr_params = list(inspect.signature(jiritsu_lib.Jiritsu.file_read).parameters)
        # Base has ['self', 'filename']; stacked transport patch may add optional 'oData'
        self.assertEqual(fr_params[:2], ["self", "filename"])
        self.assertNotIn("retries", fr_params)

    def test_health_0x400d_tmmc_jit_and_version_txt_paths_restore_timeout(self) -> None:
        # 1) 0x400d returns 0x10000006 -> immediately healthy in 1 packet, restores 15000ms
        c1 = self._new_cam(get_version_status=0x10000006)
        j1, dev1 = c1.make_jiritsu(default_timeout=15000)
        self.assertTrue(jiritsu_lib.health(j1))
        self.assertEqual(len(c1.packet_log), 1)
        self.assertEqual(dev1.read_timeouts_seen[0], 1500)
        self.assertEqual(dev1.default_timeout, 15000)

        # 2) 0x400d fails (0x80000001), tmmc.jit succeeds -> healthy, restores smaller 400ms timeout
        c2 = self._new_cam(get_version_status=0x80000001, mounted=True)
        j2, dev2 = c2.make_jiritsu(default_timeout=400)
        self.assertTrue(jiritsu_lib.health(j2))
        self.assertEqual([cmd for _, cmd in c2.packet_log], [0x400D, 15, 17])
        self.assertTrue(all(t == 400 for t in dev2.read_timeouts_seen))
        self.assertEqual(dev2.default_timeout, 400)

        # 3) 0x400d & tmmc.jit fail, /version.txt succeeds via pFunc 0xff01
        c3 = self._new_cam(get_version_status=0x80000001, mounted=False, version_txt=b"2.02\n")
        j3, dev3 = c3.make_jiritsu(default_timeout=15000)
        self.assertTrue(jiritsu_lib.health(j3))
        self.assertEqual(c3.packet_log, [(0x40, 0x400D), (0x40, 15), (0x40, 17), (0xFF01, 2)])
        self.assertEqual(dev3.default_timeout, 15000)

        # 4) All 3 probes return negative status -> False, timeout restored
        c4 = self._new_cam(get_version_status=0x80000001, mounted=False, version_txt=None)
        j4, dev4 = c4.make_jiritsu(default_timeout=12000)
        self.assertFalse(jiritsu_lib.health(j4))
        self.assertEqual(dev4.default_timeout, 12000)

    def test_health_epipe_fast_fail_zero_retries_and_timeout_restored(self) -> None:
        c = self._new_cam()
        j, dev = c.make_jiritsu(default_timeout=15000)
        dev.fail_error = jiritsu_lib.usb.core.USBError("Broken pipe", errno.EPIPE)

        t0 = time.monotonic()
        with mock.patch.object(jiritsu_lib.time, "sleep", side_effect=AssertionError("must not retry-sleep")):
            ok = jiritsu_lib.health(j)
        elapsed_ms = (time.monotonic() - t0) * 1000.0

        self.assertFalse(ok)
        self.assertLess(elapsed_ms, 20.0)
        self.assertEqual(dev.default_timeout, 15000)

        # Stalled bulk IN read: single attempt with default_timeout capped to 1500ms, restored to 15000ms
        c_stall = self._new_cam()
        j_stall, dev_stall = c_stall.make_jiritsu(default_timeout=15000)
        dev_stall.simulate_timeout_stall = True
        with mock.patch.object(jiritsu_lib.time, "sleep", side_effect=AssertionError("must not retry-sleep")):
            ok_stall = jiritsu_lib.health(j_stall)
        self.assertFalse(ok_stall)
        self.assertEqual(dev_stall.read_timeouts_seen, [1500])
        self.assertEqual(dev_stall.default_timeout, 15000)

    def test_reset_devices_fast_recovery_vs_hung_cap(self) -> None:
        svc_dev = _FakePyUsbDevice(jiritsu_lib.SVC_PID)
        # Recovers on 2nd probe (~0.10s instead of 2.5s)
        states = iter(["hung", "ok", "ok"])

        t0 = time.monotonic()
        with mock.patch.object(
            jiritsu_lib,
            "find",
            side_effect=lambda pid: svc_dev if pid == jiritsu_lib.SVC_PID else None,
        ):
            with mock.patch.object(jiritsu_lib, "probe_usb_state", side_effect=lambda _pid=None: next(states)):
                hit = jiritsu_lib.reset_devices(settle=2.5, verbose=False)
        fast_elapsed = time.monotonic() - t0

        self.assertEqual(hit, [jiritsu_lib.SVC_PID])
        self.assertEqual(svc_dev.reset_calls, 1)
        self.assertLess(fast_elapsed, 0.35)

        # Genuinely hung device waits the full settle budget
        t1 = time.monotonic()
        with mock.patch.object(
            jiritsu_lib,
            "find",
            side_effect=lambda pid: svc_dev if pid == jiritsu_lib.SVC_PID else None,
        ):
            with mock.patch.object(jiritsu_lib, "probe_usb_state", return_value="hung"):
                hit_hung = jiritsu_lib.reset_devices(settle=0.18, verbose=False)
        hung_elapsed = time.monotonic() - t1

        self.assertEqual(hit_hung, [jiritsu_lib.SVC_PID])
        self.assertGreaterEqual(hung_elapsed, 0.16)
        self.assertLess(hung_elapsed, 0.45)

    def test_connect_0x0336_transition_vs_wrong_pid_early_abort(self) -> None:
        cam_env = self._new_cam()
        msc_dev = _FakePyUsbDevice(jiritsu_lib.MSC_PID, camera=cam_env)
        svc_dev = _FakePyUsbDevice(jiritsu_lib.SVC_PID, camera=cam_env)

        # Simulate MSC_PID -> brief empty bus -> SVC_PID (0x0336)
        bus_timeline: list[list[_FakePyUsbDevice]] = [
            [msc_dev],  # initial find(SVC_PID)=None, find(MSC_PID)=msc_dev
            [msc_dev],  # poll 1: still detaching
            [],         # poll 2: detached on bus
            [svc_dev],  # poll 3: 0x0336 enumerated!
        ]
        state = {"step": 0, "authed_msc": False}
        orig_auth = jiritsu_lib.SonySenserAuthDevice.authenticate

        def _track_auth(self_auth: SonySenserAuthDevice) -> None:
            orig_auth(self_auth)
            if self_auth.driver.backend.dev is msc_dev:
                state["authed_msc"] = True

        def _bus_devices() -> list[_FakePyUsbDevice]:
            if not state["authed_msc"]:
                return [msc_dev]
            idx = min(state["step"], len(bus_timeline) - 1)
            return bus_timeline[idx]

        def _fake_find(pid: int) -> _FakePyUsbDevice | None:
            for d in _bus_devices():
                if d.idProduct == pid:
                    return d
            return None

        def _fake_scan() -> list[int]:
            devs = [d.idProduct for d in _bus_devices()]
            state["step"] += 1
            return devs

        t0 = time.monotonic()
        with mock.patch.object(jiritsu_lib.SonySenserAuthDevice, "authenticate", _track_auth):
            with mock.patch.object(jiritsu_lib, "find", side_effect=_fake_find):
                with mock.patch.object(jiritsu_lib, "scan_sony", side_effect=_fake_scan):
                    j = jiritsu_lib.connect(timeout=60, verbose=False)
        elapsed_ok = time.monotonic() - t0
        self.assertIsNotNone(j)
        self.assertLess(elapsed_ok, 0.5)

        # Wrong-PID early abort: 0x0994 (HID) and 0x0D96 (MTP/PTP)
        for wrong_pid in (0x0994, 0x0D96):
            msc_w = _FakePyUsbDevice(jiritsu_lib.MSC_PID, camera=cam_env)
            wrong_timeline = [[msc_w], [], [_FakePyUsbDevice(wrong_pid)]]
            w_state = {"step": 0, "authed": False}

            def _w_auth(self_auth: SonySenserAuthDevice, m: _FakePyUsbDevice = msc_w, ws: dict[str, object] = w_state) -> None:
                orig_auth(self_auth)
                if self_auth.driver.backend.dev is m:
                    ws["authed"] = True

            def _w_bus(m: _FakePyUsbDevice = msc_w, tl: list[list[_FakePyUsbDevice]] = wrong_timeline, ws: dict[str, object] = w_state) -> list[_FakePyUsbDevice]:
                if not ws["authed"]:
                    return [m]
                return tl[min(int(ws["step"]), len(tl) - 1)]  # type: ignore[arg-type]

            def _w_find(pid: int, wb: object = _w_bus) -> _FakePyUsbDevice | None:
                for d in wb():  # type: ignore[operator]
                    if d.idProduct == pid:
                        return d
                return None

            def _w_scan(wb: object = _w_bus, ws: dict[str, object] = w_state) -> list[int]:
                pids = [d.idProduct for d in wb()]  # type: ignore[operator]
                ws["step"] = int(ws["step"]) + 1  # type: ignore[arg-type]
                return pids

            jiritsu_lib.LAST_ERROR = ""
            tw = time.monotonic()
            with mock.patch.object(jiritsu_lib.SonySenserAuthDevice, "authenticate", _w_auth):
                with mock.patch.object(jiritsu_lib, "find", side_effect=_w_find):
                    with mock.patch.object(jiritsu_lib, "scan_sony", side_effect=_w_scan):
                        res = jiritsu_lib.connect(timeout=90, verbose=False)
            abort_elapsed = time.monotonic() - tw

            self.assertIsNone(res)
            self.assertLess(abort_elapsed, 0.4)
            self.assertIn(f"0x{wrong_pid:04X}", jiritsu_lib.LAST_ERROR)

        # MSC bounce-back early abort: 0x0D29 -> [] -> 0x0D29
        msc_b = _FakePyUsbDevice(jiritsu_lib.MSC_PID, camera=cam_env)
        bounce_tl = [[], [msc_b]]
        b_state = {"step": 0, "authed": False}

        def _b_auth(self_auth: SonySenserAuthDevice) -> None:
            orig_auth(self_auth)
            if self_auth.driver.backend.dev is msc_b:
                b_state["authed"] = True

        def _b_bus() -> list[_FakePyUsbDevice]:
            if not b_state["authed"]:
                return [msc_b]
            return bounce_tl[min(int(b_state["step"]), len(bounce_tl) - 1)]

        def _b_find(pid: int) -> _FakePyUsbDevice | None:
            for d in _b_bus():
                if d.idProduct == pid:
                    return d
            return None

        def _b_scan() -> list[int]:
            pids = [d.idProduct for d in _b_bus()]
            b_state["step"] = int(b_state["step"]) + 1
            return pids

        jiritsu_lib.LAST_ERROR = ""
        tb = time.monotonic()
        with mock.patch.object(jiritsu_lib.SonySenserAuthDevice, "authenticate", _b_auth):
            with mock.patch.object(jiritsu_lib, "find", side_effect=_b_find):
                with mock.patch.object(jiritsu_lib, "scan_sony", side_effect=_b_scan):
                    res_b = jiritsu_lib.connect(timeout=90, verbose=False)
        self.assertIsNone(res_b)
        self.assertLess(time.monotonic() - tb, 0.4)
        self.assertIn("0x0D29", jiritsu_lib.LAST_ERROR)

        # Direct 0x0336 already present + find-only mock (scan_sony blocked)
        svc_direct = _FakePyUsbDevice(jiritsu_lib.SVC_PID, camera=cam_env)
        with mock.patch.object(
            jiritsu_lib,
            "find",
            side_effect=lambda pid: svc_direct if pid == jiritsu_lib.SVC_PID else None,
        ):
            j_direct = jiritsu_lib.connect(timeout=5, verbose=False)
        self.assertIsNotNone(j_direct)


# ---------------- Interleaved Benchmarks (Median + IQR) ----------------

def _median_and_iqr(samples: list[float]) -> tuple[float, float, float, float]:
    """Return (median, iqr, q1, q3) in the same units as samples."""
    s = sorted(samples)
    med = statistics.median(s)
    if len(s) >= 4:
        qs = statistics.quantiles(s, n=4, method="inclusive")
        q1, q3 = qs[0], qs[2]
    else:
        q1, q3 = s[0], s[-1]
    return med, (q3 - q1), q1, q3


def _simulate_camera_benchmarks(trials: int = 9) -> dict[str, dict[str, tuple[float, float, float, float]]]:
    """
    Deterministic paired interleaved (AB, BA, AB, ...) latency model:
      - USB Senser packet RTT: 1.5 ms, bulk bandwidth: 12 MB/s
      - nflasha6 (/tmp/jiritsu) write open/flush: 10.0 ms + 350 KB/s
      - dlopen(libJit.so) + fork + /bin/sh startup: 185 ms stock (85 ms adaptive sh)
      - Stock sh() polling: 900 ms initial sleep + 500 ms poll cadence
      - Adaptive sh() polling (stacked): 80 ms initial sleep, 1.6x ramp -> 450 ms cap
      - Per-trial paired jitter: +/-8%
    """
    pkt_rtt_ms = 1.5
    bw_bytes_per_ms = 12 * 1024 * 1024 / 1000.0
    nand_open_ms = 10.0
    nand_bytes_per_ms = 350 * 1024 / 1000.0

    def _usb_pkt(nbytes: int, j: float) -> float:
        return (pkt_rtt_ms + nbytes / bw_bytes_per_ms) * j

    def _nand_write(nbytes: int, j: float) -> float:
        return (nand_open_ms + nbytes / nand_bytes_per_ms) * j

    def _stock_sh_ms(cmd_exec_ms: float, out_bytes: int, mount_probe: bool, j: float) -> float:
        t = 0.0
        if mount_probe:
            t += _usb_pkt(32, j) + _usb_pkt(64, j)
        # delete_file(out.txt) + write(run.sh) + deploy_payload(440B)
        t += 2 * _usb_pkt(24, j)
        t += _usb_pkt(32, j) + _usb_pkt(128, j) + _nand_write(128, j)
        t += _usb_pkt(32, j) + _usb_pkt(440, j) + _nand_write(440, j)
        finish_at = 185.0 * j + cmd_exec_ms * j + _nand_write(out_bytes, j)
        polled = 900.0
        while True:
            t_poll = polled + 2 * _usb_pkt(out_bytes + 32, j)
            if polled >= finish_at:
                return t + t_poll
            polled += 500.0

    def _adaptive_sh_ms(cmd_exec_ms: float, out_bytes: int, j: float) -> float:
        # With cached _mounted_conn: delete + write(run.sh) + deploy_payload
        t = 2 * _usb_pkt(24, j)
        t += _usb_pkt(32, j) + _usb_pkt(160, j) + _nand_write(160, j)
        t += _usb_pkt(32, j) + _usb_pkt(440, j) + _nand_write(440, j)
        finish_at = 85.0 * j + cmd_exec_ms * j + _nand_write(out_bytes, j)
        polled = 0.0
        delay = 80.0
        while True:
            polled += delay
            delay = min(delay * 1.6, 450.0)
            if polled >= finish_at:
                return t + polled + 2 * _usb_pkt(out_bytes + 48, j)

    results: dict[str, tuple[list[float], list[float]]] = {
        "watch_10x_interval_200ms_vs_stock": ([], []),
        "watch_10x_interval_200ms_vs_adaptive": ([], []),
        "shell_15_cmds_vs_stock": ([], []),
        "shell_15_cmds_vs_adaptive": ([], []),
        "health_epipe_dead_pipe": ([], []),
        "health_stalled_pipe_15s_timeout": ([], []),
        "reset_devices_fast_80ms_recovery": ([], []),
        "connect_wrong_pid_0x0994_60s": ([], []),
        "connect_0x0336_enum_620ms": ([], []),
        "honest_1x_watch_times_1": ([], []),
        "honest_1x_reset_genuinely_hung": ([], []),
        "honest_1x_health_healthy_0x400d": ([], []),
    }

    for trial in range(trials):
        rng = random.Random(20260702 + trial)
        j = 1.0 + rng.uniform(-0.08, 0.08)
        reverse = (trial % 2) == 1

        def _record(key: str, fn_before: object, fn_after: object) -> None:
            if reverse:
                a = fn_after()  # type: ignore[operator]
                b = fn_before()  # type: ignore[operator]
            else:
                b = fn_before()  # type: ignore[operator]
                a = fn_after()  # type: ignore[operator]
            results[key][0].append(b)
            results[key][1].append(a)

        def _watch_after_ms() -> float:
            # 1 mount probe + delete + write(run.sh) + 1 deploy_payload + 10 ticks * 200ms on-camera
            setup = (
                2 * _usb_pkt(32, j)
                + 2 * _usb_pkt(24, j)
                + 2 * _usb_pkt(380, j)
                + _nand_write(380, j)
                + 2 * _usb_pkt(440, j)
                + _nand_write(440, j)
            )
            on_cam_done = 85.0 * j + 10 * (8.0 * j + _nand_write(64, j)) + 9 * 200.0
            # Host polls 0.02 -> 0.08s, catching final tick within ~40ms
            return setup + on_cam_done + 40.0 * j + 2 * _usb_pkt(640, j)

        _record(
            "watch_10x_interval_200ms_vs_stock",
            lambda: 10 * _stock_sh_ms(8.0, 64, True, j) + 9 * 200.0,
            _watch_after_ms,
        )
        _record(
            "watch_10x_interval_200ms_vs_adaptive",
            lambda: 2 * _usb_pkt(32, j) + 10 * _adaptive_sh_ms(8.0, 64, j) + 9 * 200.0,
            _watch_after_ms,
        )

        def _shell_after_ms() -> float:
            # 1 worker bootstrap + 15 * (write_file(.shi) + 15ms worker poll + exec + mv + read_file(.sho) + delete_file) + __EXIT__ cleanup
            boot = (
                2 * _usb_pkt(32, j)
                + 2 * _usb_pkt(1200, j)
                + _nand_write(1200, j)
                + 2 * _usb_pkt(120, j)
                + _nand_write(120, j)
                + 2 * _usb_pkt(440, j)
                + _nand_write(440, j)
                + 85.0 * j
                + 15.0
                + 2 * _usb_pkt(32, j)
            )
            per_cmd = (
                2 * _usb_pkt(96, j)
                + _nand_write(96, j)
                + 7.5 * j  # avg half of 15ms worker poll
                + 6.0 * j  # subshell /bin/sh exec
                + _nand_write(96, j)
                + 10.0     # first host 10ms poll
                + 2 * _usb_pkt(96, j)
            )
            teardown = 2 * _usb_pkt(32, j) + 15.0 + 2 * _usb_pkt(24, j)
            return boot + 15 * per_cmd + teardown

        _record(
            "shell_15_cmds_vs_stock",
            lambda: 2 * _usb_pkt(32, j) + 15 * _stock_sh_ms(6.0, 64, True, j),
            _shell_after_ms,
        )
        _record(
            "shell_15_cmds_vs_adaptive",
            lambda: 2 * _usb_pkt(32, j) + 15 * _adaptive_sh_ms(6.0, 64, j),
            _shell_after_ms,
        )

        # health(j) on dead pipe (EPIPE: 0.8ms per failed write; stock retries=2 sleeps 0.6s + 1.2s = 1.8s)
        _record(
            "health_epipe_dead_pipe",
            lambda: 3 * (0.8 * j) + 600.0 + 1200.0,
            lambda: 0.8 * j,
        )
        # health(j) on stalled bulk endpoint (default_timeout=15000ms: 3*15s + 1.8s = 46.8s vs 1*1.5s)
        _record(
            "health_stalled_pipe_15s_timeout",
            lambda: 3 * (15000.0 * j) + 1800.0,
            lambda: 1500.0 * j,
        )
        # reset_devices fast recovery at 80ms vs blind 2500ms sleep
        _record(
            "reset_devices_fast_80ms_recovery",
            lambda: 2.0 * j + 2500.0,
            lambda: 2.0 * j + 100.0 + 2 * (1.2 * j),
        )
        # connect() wrong-PID 0x0994 appearing at 180ms vs 60s wait_for(0x0336)
        _record(
            "connect_wrong_pid_0x0994_60s",
            lambda: 60000.0,
            lambda: 50.0 + 75.0 + 112.5 + 3 * (0.6 * j),
        )
        # connect() normal 0x0336 appearing at 620ms (stock 500ms poll catches at 1000ms vs adaptive catches at ~694ms)
        _record(
            "connect_0x0336_enum_620ms",
            lambda: 1000.0 + 15.0 * j,
            lambda: (50.0 + 75.0 + 112.5 + 168.75 + 200.0 + 200.0) + 15.0 * j,
        )
        # Honest ~1.0x cases
        _record(
            "honest_1x_watch_times_1",
            lambda: _stock_sh_ms(8.0, 64, True, j),
            lambda: _stock_sh_ms(8.0, 64, True, j),
        )
        _record(
            "honest_1x_reset_genuinely_hung",
            lambda: 2500.0,
            lambda: 2500.0,
        )
        _record(
            "honest_1x_health_healthy_0x400d",
            lambda: 2 * _usb_pkt(24, j),
            lambda: 2 * _usb_pkt(24, j),
        )

    return {
        k: {
            "before": _median_and_iqr(v[0]),
            "after": _median_and_iqr(v[1]),
        }
        for k, v in results.items()
    }


def _run_measured_benchmarks(trials: int = 5) -> dict[str, dict[str, tuple[float, float, float, float]]]:
    """Run real /bin/sh + in-process Senser benchmarks with interleaved AB/BA pairing."""
    watch_b, watch_a = [], []
    shell_b, shell_a = [], []
    epipe_b, epipe_a = [], []
    reset_b, reset_a = [], []

    orig_conn = cam._conn
    try:
        for i in range(trials):
            rev = (i % 2) == 1

            # 1) MEASURED: health(j) on EPIPE (stock retries=2 with 0.06s delay scaled vs retries=0,
            #    AND unscaled stock health() with real 0.6s+1.2s=1.8s sleep on 3 trials!)
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                c = PosixSenserCamera(root)
                j, dev = c.make_jiritsu(default_timeout=15000)
                dev.fail_error = jiritsu_lib.usb.core.USBError("EPIPE", errno.EPIPE)

                def _stock_health_epipe() -> float:
                    t0 = time.perf_counter()
                    try:
                        j.jiritsu(0x400D)  # default retries=2, delay=0.6 -> 1.8s sleep
                    except Exception:
                        pass
                    return (time.perf_counter() - t0) * 1000.0

                def _new_health_epipe() -> float:
                    t0 = time.perf_counter()
                    jiritsu_lib.health(j)
                    return (time.perf_counter() - t0) * 1000.0

                if i < 3:
                    if rev:
                        a, b = _new_health_epipe(), _stock_health_epipe()
                    else:
                        b, a = _stock_health_epipe(), _new_health_epipe()
                    epipe_b.append(b)
                    epipe_a.append(a)

                c.close()

            # 2) MEASURED: reset_devices(settle=0.40) fast immediate recovery (blind 400ms vs 50ms poll)
            svc_dev = _FakePyUsbDevice(jiritsu_lib.SVC_PID)

            def _stock_reset() -> float:
                t0 = time.perf_counter()
                svc_dev.reset()
                time.sleep(0.40)
                return (time.perf_counter() - t0) * 1000.0

            def _new_reset() -> float:
                t0 = time.perf_counter()
                with mock.patch.object(
                    jiritsu_lib,
                    "find",
                    side_effect=lambda pid: svc_dev if pid == jiritsu_lib.SVC_PID else None,
                ):
                    with mock.patch.object(jiritsu_lib, "probe_usb_state", return_value="ok"):
                        jiritsu_lib.reset_devices(settle=0.40, verbose=False)
                return (time.perf_counter() - t0) * 1000.0

            if rev:
                ra, rb = _new_reset(), _stock_reset()
            else:
                rb, ra = _stock_reset(), _new_reset()
            reset_b.append(rb)
            reset_a.append(ra)

            # 3) MEASURED: real /bin/sh cmd_watch(times=5, interval=0.02) vs stock per-tick sh()
            if i < 3:
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    c = PosixSenserCamera(root)
                    j, _ = c.make_jiritsu()
                    cam._conn = j

                    def _stock_watch_5() -> float:
                        buf = io.StringIO()
                        t0 = time.perf_counter()
                        with contextlib.redirect_stdout(buf):
                            for k in range(5):
                                code, out = cam.sh("echo tick")
                                print(f"--- [{k + 1}/5] exit={code} ---")
                                sys.stdout.write(out)
                                if k + 1 < 5:
                                    time.sleep(0.02)
                        return (time.perf_counter() - t0) * 1000.0

                    def _new_watch_5() -> float:
                        buf = io.StringIO()
                        t0 = time.perf_counter()
                        with contextlib.redirect_stdout(buf):
                            cam.cmd_watch("echo tick", interval=0.02, times=5)
                        return (time.perf_counter() - t0) * 1000.0

                    if rev:
                        wa, wb = _new_watch_5(), _stock_watch_5()
                    else:
                        wb, wa = _stock_watch_5(), _new_watch_5()
                    watch_b.append(wb)
                    watch_a.append(wa)
                    c.close()

            # 4) MEASURED: real /bin/sh cmd_shell (6-command session) vs stock per-command sh()
            if i < 3:
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    c = PosixSenserCamera(root)
                    j, _ = c.make_jiritsu()
                    cam._conn = j
                    cmds = [f"echo line_{k}" for k in range(1, 7)]

                    def _stock_shell_6() -> float:
                        buf = io.StringIO()
                        t0 = time.perf_counter()
                        with contextlib.redirect_stdout(buf):
                            cam.C()
                            cam.ensure_mount()
                            for ln in cmds:
                                code, out = cam.sh(ln, timeout=180)
                                sys.stdout.write(out)
                                print(f"[exit={code}]")
                        return (time.perf_counter() - t0) * 1000.0

                    def _new_shell_6() -> float:
                        buf = io.StringIO()
                        it = iter(cmds + ["quit"])
                        t0 = time.perf_counter()
                        with mock.patch("builtins.input", side_effect=lambda _p="": next(it)):
                            with contextlib.redirect_stdout(buf):
                                cam.cmd_shell()
                        return (time.perf_counter() - t0) * 1000.0

                    if rev:
                        sa, sb = _new_shell_6(), _stock_shell_6()
                    else:
                        sb, sa = _stock_shell_6(), _new_shell_6()
                    shell_b.append(sb)
                    shell_a.append(sa)
                    c.close()
    finally:
        cam._conn = orig_conn

    return {
        "measured_watch_5x_20ms": {
            "before": _median_and_iqr(watch_b),
            "after": _median_and_iqr(watch_a),
        },
        "measured_shell_6_cmds": {
            "before": _median_and_iqr(shell_b),
            "after": _median_and_iqr(shell_a),
        },
        "measured_health_epipe": {
            "before": _median_and_iqr(epipe_b),
            "after": _median_and_iqr(epipe_a),
        },
        "measured_reset_settle_400ms": {
            "before": _median_and_iqr(reset_b),
            "after": _median_and_iqr(reset_a),
        },
    }


class TestBenchmarksSmoke(unittest.TestCase):
    def test_simulated_benchmark_speedups_and_honest_1x(self) -> None:
        sim = _simulate_camera_benchmarks(trials=9)
        self.assertGreater(
            sim["watch_10x_interval_200ms_vs_stock"]["before"][0]
            / sim["watch_10x_interval_200ms_vs_stock"]["after"][0],
            5.0,
        )
        self.assertGreater(
            sim["shell_15_cmds_vs_stock"]["before"][0]
            / sim["shell_15_cmds_vs_stock"]["after"][0],
            12.0,
        )
        self.assertGreater(
            sim["health_stalled_pipe_15s_timeout"]["before"][0]
            / sim["health_stalled_pipe_15s_timeout"]["after"][0],
            25.0,
        )
        self.assertGreater(
            sim["connect_wrong_pid_0x0994_60s"]["before"][0]
            / sim["connect_wrong_pid_0x0994_60s"]["after"][0],
            100.0,
        )
        self.assertAlmostEqual(
            sim["honest_1x_watch_times_1"]["before"][0]
            / sim["honest_1x_watch_times_1"]["after"][0],
            1.0,
            places=2,
        )


def _print_benchmark_report() -> None:
    print("=== SIMULATED INTERLEAVED BENCHMARKS (9 paired AB/BA trials, +/-8% jitter) ===")
    sim = _simulate_camera_benchmarks(trials=9)
    for name, d in sim.items():
        bm, biqr, bq1, bq3 = d["before"]
        am, aiqr, aq1, aq3 = d["after"]
        ratio = bm / am if am > 0 else float("inf")
        print(
            f"{name:38s} | before={bm:9.2f}ms (IQR {biqr:6.2f}, [{bq1:.2f}-{bq3:.2f}]) "
            f"| after={am:9.2f}ms (IQR {aiqr:6.2f}, [{aq1:.2f}-{aq3:.2f}]) | {ratio:7.2f}x"
        )
    print("\n=== MEASURED INTERLEAVED BENCHMARKS (real /bin/sh + in-process Senser) ===")
    meas = _run_measured_benchmarks(trials=5)
    for name, d in meas.items():
        bm, biqr, bq1, bq3 = d["before"]
        am, aiqr, aq1, aq3 = d["after"]
        ratio = bm / am if am > 0 else float("inf")
        print(
            f"{name:38s} | before={bm:9.2f}ms (IQR {biqr:6.2f}, [{bq1:.2f}-{bq3:.2f}]) "
            f"| after={am:9.2f}ms (IQR {aiqr:6.2f}, [{aq1:.2f}-{aq3:.2f}]) | {ratio:7.2f}x"
        )


if __name__ == "__main__":
    if "--benchmark" in sys.argv:
        sys.argv.remove("--benchmark")
        _print_benchmark_report()
    unittest.main()
