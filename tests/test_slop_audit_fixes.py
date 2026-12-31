"""Regression tests for the High-severity fixes H-01..H-05 and H-11..H-14, and the follow-up fixes.

No test talks to a camera: the USB library is replaced by a stub and shell commands run in a tempdir.
Run with: python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import base64
import contextlib
import importlib
import importlib.util
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import types
import unittest
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / "firmware_src"
HOST = Path(__file__).resolve().parent / "firmware_host"
CLANG = "/usr/bin/clang" if Path("/usr/bin/clang").exists() else shutil.which("clang")
NODE = shutil.which("node")
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT), str(ROOT / "vendor")]

API_METHODS = {
    "check_usb", "install_mod", "restore_stock", "get_builtin_luts", "list_sd_drives", "browse_lut_files",
    "push_luts_to_sd", "install_56_packs_to_sd", "export_lut_bin", "push_sound_to_sd", "export_sound_bin",
}


def _load_app_modules():
    """Import app/cam/fw203_deployer against stub webview and jiritsu_lib modules."""
    jl = types.ModuleType("jiritsu_lib")
    jl.LAST_ERROR = "no camera"
    jl.connect = jl.connect_hardened = lambda *a, **k: None
    jl.reset_devices = lambda *a, **k: []
    with mock.patch.dict(sys.modules, {"jiritsu_lib": jl, "webview": types.ModuleType("webview")}):
        for name in ("cam", "camdata", "fw203_deployer", "app"):
            sys.modules.pop(name, None)
        mods = [importlib.import_module(n) for n in ("cam", "fw203_deployer", "app")]
    return (jl, *mods)


jl, cam, dep_mod, app_mod = _load_app_modules()
PRELOAD_LINE = "/setting/a7c_boot/a7c_preload.so"


class FakeConn:
    """In-memory Jiritsu connection. Loading libJit.so "runs" run.sh through on_launch."""

    def __init__(self, on_launch=lambda conn, pad: None):
        self.files = {"/tmp/jiritsu/tmmc.jit": b"x"}
        self.on_launch, self.launches, self.selected = on_launch, [], ""
        self.dead = False
        self.delete_status = None

    def select(self, path):
        self.selected = path

    def jiritsu(self, cmd, data=b"", retries=2):
        if self.dead:
            raise OSError("USB gone")
        if cmd == 15:
            self.select(data.strip(b"\0").decode())
        elif cmd == 16:
            blob = data[3:]
            self.files[self.selected] = blob
            if self.selected.endswith("libJit.so"):
                pad = len(blob) - os.path.getsize(cam.PAYLOAD)
                self.launches.append(pad)
                self.on_launch(self, pad)
        return 0, b""

    def read_file(self, path):
        if self.dead:
            raise OSError("USB gone")
        return (0, self.files[path]) if path in self.files else (0x10000006, b"")

    def write_file(self, path, data):
        self.select(path)
        return self.jiritsu(16, b"\0\xff\0" + data)

    def delete_file(self, path):
        if self.delete_status is not None:
            return self.delete_status, b""
        return (0, b"") if self.files.pop(path, None) is not None else (0x10000006, b"")

    def file_read(self, path):
        if self.dead:
            raise OSError("USB gone")
        return (1, dep_mod.FW203_VERSION.encode()) if path == "/version.txt" else (2, b"")

    def stop(self):
        pass


class Clock:
    """Virtual time so polling loops finish instantly."""

    def __init__(self):
        self.now = 1000.0
        self.events = []

    def time(self):
        return self.now

    monotonic = time

    def sleep(self, seconds):
        self.now += seconds
        due = [e for e in self.events if e[0] <= self.now]
        self.events = [e for e in self.events if e[0] > self.now]
        for _, fn in due:
            fn()

    def after(self, seconds, fn):
        self.events.append((self.now + seconds, fn))


class CamCase(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        for target in (cam, dep_mod):
            patcher = mock.patch.object(target, "time", self.clock)
            patcher.start()
            self.addCleanup(patcher.stop)
        for stream in (contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
            stream.__enter__()
            self.addCleanup(stream.__exit__, None, None, None)
        self.addCleanup(setattr, cam, "_conn", None)
        # cam/fw203_deployer import these lazily
        patcher = mock.patch.dict(sys.modules, {"jiritsu_lib": jl, "cam": cam})
        patcher.start()
        self.addCleanup(patcher.stop)

    def use_conn(self, conn):
        cam._conn = conn
        patcher = mock.patch.object(jl, "connect_hardened", lambda *a, **k: conn)
        patcher.start()
        self.addCleanup(patcher.stop)
        return conn


class H01ConnectionFailure(CamCase):
    def api(self):
        api = app_mod.Api()
        api._log = lambda msg: None
        return api

    def test_no_camera_returns_error_instead_of_exiting(self):
        for call in (lambda a: a.install_mod("ram"), lambda a: a.install_mod("autoboot"), lambda a: a.restore_stock()):
            res = call(self.api())
            self.assertIs(res["ok"], False)
            self.assertIn("no camera", res["message"])

    def test_camera_lost_mid_deploy_returns_error(self):
        for call in (lambda a: a.install_mod("ram"), lambda a: a.restore_stock()):
            conn = FakeConn()
            conn.on_launch = lambda c, pad: setattr(c, "dead", True)
            conns = [conn]
            with mock.patch.object(jl, "connect_hardened", lambda *a, **k: conns.pop() if conns else None):
                res = call(self.api())
            self.assertIs(res["ok"], False)
            self.assertTrue(res["message"])
            self.assertIsNone(cam._conn)

    def test_run_sh_does_not_retry_after_failed_reconnect(self):
        tr = dep_mod.CamTransport.__new__(dep_mod.CamTransport)
        tr._cam = mock.Mock()
        tr._cam.sh.side_effect = OSError("USB gone")
        tr._cam._reconnect.return_value = False
        with self.assertRaisesRegex(RuntimeError, "reconnect failed"):
            tr.run_sh("true")
        self.assertEqual(tr._cam.sh.call_count, 1)

    def test_system_exit_is_reported_and_connection_released(self):
        dep = mock.Mock()
        dep.restore_stock.side_effect = SystemExit("boom")
        with mock.patch.object(app_mod, "FW203Deployer", return_value=dep):
            self.assertEqual(self.api().restore_stock(), {"ok": False, "message": "boom"})
        dep.tr.reset_conn.assert_called_once_with()

    def test_keyboard_interrupt_propagates(self):
        dep = mock.Mock()
        dep.restore_stock.side_effect = KeyboardInterrupt
        with mock.patch.object(app_mod, "FW203Deployer", return_value=dep):
            with self.assertRaises(KeyboardInterrupt):
                self.api().restore_stock()
        dep.tr.reset_conn.assert_called_once_with()


class H05ShellLaunch(CamCase):
    OUT = "/tmp/jiritsu/out.txt"

    def test_slow_command_is_launched_once(self):
        def launch(conn, pad):
            conn.files[self.OUT] = b"__CAM_START__\n"
            self.clock.after(6.0, lambda: conn.files.update({self.OUT: b"__CAM_START__\nhello\n__CAM_DONE__3\n"}))

        conn = self.use_conn(FakeConn(launch))
        self.assertEqual(cam.sh("sleep 6; echo hello; exit 3"), (3, "hello\n"))
        self.assertEqual(conn.launches, [0])
        script = conn.files["/tmp/jiritsu/run.sh"].decode()
        self.assertEqual(script.splitlines()[:3], ["#!/bin/sh", "echo __CAM_START__", "sleep 6; echo hello; exit 3"])

    def test_unstarted_command_is_relaunched_with_padding(self):
        def launch(conn, pad):
            if pad == 8:
                conn.files[self.OUT] = b"__CAM_START__\r\nok\n__CAM_DONE__0\n"

        conn = self.use_conn(FakeConn(launch))
        self.assertEqual(cam.sh("echo ok"), (0, "ok\n"))
        self.assertEqual(conn.launches, [0, 4, 8])

    def test_never_started_times_out(self):
        conn = self.use_conn(FakeConn())
        self.assertEqual(cam.sh("true")[0], -2)
        self.assertEqual(conn.launches, [0, 4, 8])

    def test_unreadable_exit_code_is_a_failure(self):
        for tail in (b"", b"\n", b"x\n", b"-\n"):
            def launch(conn, pad, tail=tail):
                conn.files[self.OUT] = b"__CAM_START__\nok\n__CAM_DONE__" + tail
            self.use_conn(FakeConn(launch))
            self.assertEqual(cam.sh("true"), (-1, "ok\n"), tail)

    def test_stale_output_is_never_reported(self):
        conn = self.use_conn(FakeConn())
        conn.files[self.OUT] = b"__CAM_START__\nold\n__CAM_DONE__0\n"
        conn.delete_status = ("resp", 5)
        self.assertEqual(cam.sh("true")[0], -1)
        self.assertEqual(conn.launches, [])


BUSYBOX = r"""#!/bin/sh
applet=$1; shift
case $applet in
  md5sum) if command -v md5sum >/dev/null; then md5sum "$1"; else md5 -r "$1"; fi;;
  taskset) exit 0;;
  *) exec "$applet" "$@";;
esac
"""


class DeployerCase(CamCase):
    """Runs the deployer's real shell commands with camera paths redirected into a tempdir."""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "cam"
        self.bin = Path(tmp.name) / "bin"
        payload = Path(tmp.name) / "payload"
        for d in (self.root / "etc", self.root / "setting", self.root / "proc", self.bin, payload):
            d.mkdir(parents=True)
        (self.root / "version.txt").write_text(dep_mod.FW203_VERSION + "\n")
        (self.root / "proc" / "modules").write_text("zvc_fl4 1\ncine_venc 1\n")
        for name, body in (("busybox", BUSYBOX), ("mount", "#!/bin/sh\necho tmpfs on /tmp_bt\n")):
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        for src in (ROOT / "payload").iterdir():
            (payload / src.name).write_bytes(src.name.encode())
        self.preload = self.root / "etc" / "ld.so.preload"
        self.boot_dir = self.root / "setting" / "a7c_boot"
        self.cmds: list[str] = []
        self.overrides: list[tuple[str, object]] = []

        self.dep = dep_mod.FW203Deployer.__new__(dep_mod.FW203Deployer)
        self.dep.payload_dir, self.dep.log = payload, lambda msg: None
        self.dep.tr = dep_mod.CamTransport.__new__(dep_mod.CamTransport)
        self.dep.tr._cam = types.SimpleNamespace(sh=self.sh, read=self.read)

    def path(self, camera_path):
        return self.root / camera_path.lstrip("/")

    def read(self, camera_path):
        p = self.path(camera_path)
        return (1, p.read_bytes()) if p.is_file() else (2, b"")

    def sh(self, cmd):
        self.cmds.append(cmd)
        for needle, result in self.overrides:
            if needle in cmd:
                return result() if callable(result) else result
        local = re.sub(r"(?<![\w./])/(?=(etc|setting|tmp_bt|proc|version\.txt)\b)", f"{self.root}/", cmd)
        r = subprocess.run(["/bin/sh", "-c", local], capture_output=True, text=True,
                           env={"PATH": f"{self.bin}:{os.environ['PATH']}"})
        return r.returncode, r.stdout + r.stderr

    def assertUntouched(self):
        self.assertFalse(self.boot_dir.exists())
        self.assertFalse([c for c in self.cmds if re.search(r"\b(mkdir|chmod|rm|printf)\b", c)])


class InstallModeDispatch(unittest.TestCase):
    def install(self, mode):
        api = app_mod.Api()
        with mock.patch.object(app_mod, "FW203Deployer") as deployer:
            deployer.return_value.install_ram.return_value = "ram done"
            deployer.return_value.install_autoboot.return_value = "autoboot done"
            return api.install_mod(mode), deployer

    def test_unknown_mode_never_opens_the_camera(self):
        for mode in ("", None, "flash", "RAM"):
            with self.subTest(mode=mode):
                res, deployer = self.install(mode)
                self.assertFalse(res["ok"])
                self.assertIn("Invalid install mode", res["message"])
                deployer.assert_not_called()

    def test_each_mode_runs_only_its_installer(self):
        for mode, used, unused in (("ram", "install_ram", "install_autoboot"),
                                   ("autoboot", "install_autoboot", "install_ram")):
            with self.subTest(mode=mode):
                res, deployer = self.install(mode)
                self.assertEqual(res, {"ok": True, "message": f"{mode} done"})
                getattr(deployer.return_value, used).assert_called_once_with()
                getattr(deployer.return_value, unused).assert_not_called()

    def test_error_without_text_still_has_a_message(self):
        with mock.patch.object(app_mod, "FW203Deployer", side_effect=TimeoutError()):
            self.assertEqual(app_mod.Api().install_mod("ram"), {"ok": False, "message": "TimeoutError"})


class LutPackIntegrity(unittest.TestCase):
    def parse(self, data: bytes):
        import lut_studio
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "pack.bin"
            p.write_bytes(data)
            return lut_studio.parse_bin_file(str(p))

    def test_shipped_packs_load(self):
        packs = sorted((ROOT / "lut_packs_56").glob("*.BIN"))
        self.assertEqual(sum(len(self.parse(p.read_bytes())) for p in packs), 56)

    def test_damaged_packs_are_rejected(self):
        good = sorted((ROOT / "lut_packs_56").glob("*.BIN"))[0].read_bytes()
        flipped = good[:200] + bytes([good[200] ^ 1]) + good[201:]
        refreshed = flipped[:-4] + struct.pack("<I", zlib.crc32(flipped[:-4]))  # only the record CRC is wrong
        for name, data in (("file crc", flipped), ("record crc", refreshed),
                           ("truncated", good[:6000]), ("extra bytes", good + b"\0")):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "ZVLOOK01|CRC32"):
                self.parse(data)


@unittest.skipUnless(NODE, "node not available")
class UiBehaviour(unittest.TestCase):
    """Runs functions cut out of ui/index.html against a minimal fake DOM."""

    def run_js(self, names: tuple[str, ...], body: str):
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        funcs = [re.search(rf"^    (?:async )?function {n}\(.*?^    \}}$", html, re.S | re.M).group(0)
                 for n in names]
        setup = """
            const els = {}, logs = [];
            const el = () => ({ value: '', textContent: '', disabled: false, opts: [],
              classList: { toggle() {} }, appendChild(o) { this.opts.push(o); this.value ||= o.value; },
              set innerHTML(v) { this.opts = []; this.value = ''; } });
            const document = { getElementById: (id) => els[id] ||= el(), createElement: () => ({}) };
            const I18N = { en: { usbWait: 'WAIT', usbConn: (m) => 'OK ' + m, logStartRam: 'ram...',
              logStartAuto: 'auto...', logDone: 'RAM-DONE', logDoneAuto: 'AUTO-DONE', noSd: 'none' } };
            let lang = 'en', busy = false, installMode = 'ram', lastUsb;
            const addLog = (m) => logs.push(m), window = { pywebview: { api: {} } };
        """
        js = "\n".join([setup, *funcs, f"(async () => {{ {body} }})();"])
        r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_usb_driver_error_is_shown(self):
        out = self.run_js(("setBusy", "usbText", "pollUsb"), """
            const seen = [];
            for (const mode of ['USB Error: No backend', 'Disconnected']) {
              window.pywebview.api.check_usb = async () => ({ connected: false, mode });
              await pollUsb(); seen.push(els.usbSub.textContent);
            }
            console.log(JSON.stringify(seen));""")
        self.assertEqual(out, ["USB Error: No backend", "WAIT"])

    def test_done_message_matches_the_install_mode(self):
        out = self.run_js(("setBusy", "runInstall"), """
            window.pywebview.api.install_mod = async () => ({ ok: true });
            await runInstall(); installMode = 'autoboot'; await runInstall();
            console.log(JSON.stringify(logs));""")
        self.assertEqual(out, ["ram...", "RAM-DONE", "auto...", "AUTO-DONE"])

    def test_refresh_keeps_the_chosen_card(self):
        out = self.run_js(("refreshSD",), """
            let drives = [{ drive: 'E', label: 'E' }, { drive: 'F', label: 'F' }];
            window.pywebview.api.list_sd_drives = async () => drives;
            const seen = [];
            await refreshSD(); seen.push(els.sdSelect.value);
            els.sdSelect.value = 'F'; await refreshSD(); seen.push(els.sdSelect.value);
            drives = [drives[0]]; await refreshSD(); seen.push(els.sdSelect.value);
            console.log(JSON.stringify(seen));""")
        self.assertEqual(out, ["E", "F", "E"])


class H02Restore(DeployerCase):
    def installed(self, *other_lines):
        self.boot_dir.mkdir()
        (self.boot_dir / "a7c_preload.so").write_text("x")
        self.preload.write_text("\n".join([*other_lines, PRELOAD_LINE]) + "\n")

    def test_removes_hook_and_folder(self):
        self.installed()
        self.assertIn("100% factory stock", self.dep.restore_stock())
        self.assertFalse(self.preload.exists())
        self.assertFalse(self.boot_dir.exists())

    def test_already_stock_is_fine(self):
        self.assertIn("100% factory stock", self.dep.restore_stock())

    def test_keeps_third_party_lines(self):
        self.installed("/setting/other/hook.so")
        self.dep.restore_stock()
        self.assertEqual(self.preload.read_text(), "/setting/other/hook.so\n")
        self.assertEqual(self.preload.stat().st_mode & 0o777, 0o644)
        self.assertFalse(self.boot_dir.exists())

    def test_failed_removal_raises(self):
        for needle, result in (("rm -f /etc/ld.so.preload", (-2, "timeout")), ("rm -rf /setting/a7c_boot", (1, "ro"))):
            with self.subTest(needle):
                shutil.rmtree(self.boot_dir, ignore_errors=True)
                self.installed()
                self.overrides = [(needle, result)]
                with self.assertRaisesRegex(RuntimeError, "failed"):
                    self.dep.restore_stock()

    def test_post_check_catches_leftovers(self):
        for needle in ("rm -f /etc/ld.so.preload", "rm -rf /setting/a7c_boot"):
            with self.subTest(needle):
                shutil.rmtree(self.boot_dir, ignore_errors=True)
                self.installed()
                self.overrides = [(needle, (0, ""))]  # claims success, does nothing
                with self.assertRaisesRegex(RuntimeError, "Restore incomplete"):
                    self.dep.restore_stock()

    def test_hook_sharing_a_line_is_not_reported_as_removed(self):
        self.boot_dir.mkdir()
        self.preload.write_text(f"{PRELOAD_LINE} /setting/other/hook.so\n")
        with self.assertRaisesRegex(RuntimeError, "Restore incomplete"):
            self.dep.restore_stock()

    def test_unreadable_preload_fails_closed(self):
        for result in ((-2, "timeout"), (0, ""), (0, "garbage\n")):
            with self.subTest(result):
                self.overrides = [("echo PRESENT", result)]
                with self.assertRaises(RuntimeError):
                    self.dep.restore_stock()


class H03Autoboot(DeployerCase):
    def test_installs_and_reinstalls(self):
        for _ in range(2):
            self.assertIn("complete", self.dep.install_autoboot())
            self.assertEqual(self.preload.read_text(), PRELOAD_LINE + "\n")
            self.assertEqual((self.boot_dir / "a7c_bootd.elf").stat().st_mode & 0o777, 0o755)
            self.assertEqual((self.boot_dir / "sd/a7c_boot/mlv2_guard").read_bytes(), b"mlv2_guard_compact.elf")
        self.assertFalse(self.path("/tmp_bt").exists())

    def test_blocks_foreign_preload(self):
        self.preload.write_text(f"{PRELOAD_LINE}\n/setting/other/hook.so\n")
        with self.assertRaisesRegex(RuntimeError, "/setting/other/hook.so"):
            self.dep.install_autoboot()
        self.assertUntouched()

    def test_blocks_zvc_boot(self):
        self.path("/setting/zvc").mkdir()
        self.path("/setting/zvc/zvc-boot.sh").write_text("")
        with self.assertRaisesRegex(RuntimeError, "zvc-boot.sh"):
            self.dep.install_autoboot()
        self.assertUntouched()

    def test_read_errors_fail_closed(self):
        for needle in ("echo PRESENT", "zvc-boot.sh"):
            for result in ((-2, "timeout"), (0, "")):
                with self.subTest(needle=needle, result=result):
                    self.overrides = [(needle, result)]
                    with self.assertRaises(RuntimeError):
                        self.dep.install_autoboot()
                    self.assertUntouched()

    def test_failed_steps_raise(self):
        for needle in ("mkdir -p /setting", "chmod 755 /setting/a7c_boot/a7c_bootd.elf",
                       ">> /etc/ld.so.preload", "chmod 644 /etc/ld.so.preload && sync"):
            with self.subTest(needle):
                self.preload.unlink(missing_ok=True)
                self.overrides = [(needle, (-2, "timeout"))]
                with self.assertRaises(RuntimeError):
                    self.dep.install_autoboot()

    def test_corrupt_version_is_rejected(self):
        self.path("/version.txt").write_bytes(b"\xff" + dep_mod.FW203_VERSION.encode())
        with self.assertRaisesRegex(RuntimeError, "is supported"):
            self.dep.install_autoboot()
        self.assertUntouched()


class H04RamInstall(DeployerCase):
    def run_with(self, *checks):
        pending = list(checks)
        self.overrides = [
            ("mlv2_guard check", lambda: pending.pop(0) if len(pending) > 1 else pending[0]),
            ("mlv2_guard install", lambda: self.path("/tmp_bt/mlv2_install.rc").write_text("0\n") and (0, "")),
        ]
        return self.dep.install_ram()

    def launched(self):
        return [c for c in self.cmds if "mlv2_guard install" in c]

    def reload_file(self):
        return self.path("/tmp_bt/mlv2/reload")

    def test_stock_installs(self):
        self.assertIn("complete", self.run_with((0, "STATE hooks=stock\nMLV2_RESULT=0\n")))
        self.assertEqual(len(self.launched()), 1)
        self.assertFalse(self.reload_file().exists())

    def test_v2_hot_reloads(self):
        self.assertIn("complete", self.run_with((0, "STATE hooks=v2\nMLV2_RESULT=0\n")))
        self.assertEqual(self.launched(), [])
        self.assertEqual(self.reload_file().read_bytes(), b"CineA7C_v3.mod\n")

    def test_unknown_state_or_failed_check_fails_closed(self):
        for res in ((0, "STATE hooks=corrupt\nMLV2_RESULT=0\n"), (0, "MLV2_RESULT=0\n"),
                    (1, "STATE hooks=v2\nMLV2_RESULT=0\n"), (-2, "STATE hooks=stock\nMLV2_RESULT=0\n")):
            with self.subTest(res), self.assertRaisesRegex(RuntimeError, "mlv2_guard"):
                self.run_with(res)
            self.assertEqual(self.launched(), [])
            self.assertFalse(self.reload_file().exists())

    def test_check_is_retried_once(self):
        self.run_with((1, ""), (0, "STATE hooks=v2\nMLV2_RESULT=0\n"))
        self.assertTrue(self.reload_file().exists())

    def test_failed_launch_raises(self):
        self.overrides = [("mlv2_guard check", (0, "STATE hooks=stock\nMLV2_RESULT=0\n")),
                          ("mlv2_guard install", (-1, "upload failed"))]
        with self.assertRaisesRegex(RuntimeError, "Launching mlv2_guard install"):
            self.dep.install_ram()


# 48x40 baseline JPEGs of rgb(40 + 4x, 30 + 4y, 120), written by libjpeg via Pillow
JPEG_420 = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwS"
    "ExIQEw8QEBD/2wBDAQMDAwQDBAgEBAgQCwkLEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBD/wAAR"
    "CAAoADADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEG"
    "E1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWG"
    "h4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEB"
    "AQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYk"
    "NOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0"
    "tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD4+tNK6fLW1aaV0+Wti00rp8tbVppXT5a/"
    "TMRmHmPJ8021Ma00rp8tbVppXT5a2LTSuny1tWmldPlrwsRmHmfquT5ptqY1ppXT5a2rTSenyVsWmldPlratNK6fLXhYjMPM/VcnzTbU8xtN"
    "K6fLW1aaV0+Wti00rp8tbVppXT5aeIzDzP4NyfNdtTGtNK6fLW1aaV0+Wti00rp8tbVppXT5a8LEZh5n6rk+a7amNaaT0+Stq00rp8tbFppX"
    "T5a2rTSuny14WIzDzP1bJ8121PMbTSuny1tWmldPloorrxFafc/hfJ8RU01Nq00rp8tbNppPT5KKK8HEVp9z9VyfEVNNTZtNK6fLW1aaV0+W"
    "iivDxFefc/VsnxFTTU//2Q=="
)
JPEG_422 = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwS"
    "ExIQEw8QEBD/2wBDAQMDAwQDBAgEBAgQCwkLEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBD/wAAR"
    "CAAoADADASEAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEG"
    "E1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWG"
    "h4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEB"
    "AQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYk"
    "NOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0"
    "tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD4+tNK6fLW1aaV0+Wv1rEYg9LJ8VsbNppX"
    "T5a2rTSuny14WIxB+rZPitjZtNK6fLW1aaT0+SvCxGIP1XJ8VseY2mldPlratNK6fLXu4jEH8Y5PitjZtNK6fLW1aaV0+WvDxGIP1XJ8VsbN"
    "ppXT5a2rTSuny14WIxB+q5PitjzG00rp8tbVppXT5a93EYg/jHJ8VsbNppXT5a2rTSuny14WIxB+q5PitjZtNJ6fJW1aaV0+WvCxGIP1bJ8V"
    "seY2mldPlratNK6fLXvYjEH8YZPitjZtNK6fLW1aaV0+WvCxGIP1XJ8VsbNppXT5a2rTSuny14WIxB+q5PitjzG00rp8tbVppXT5a97EYg/j"
    "HJ8VsbVppXT5a2bTSenyV4WIxB+q5PitjZtNK6fLW1aaV0+WvCxGIP1bJ8Vsf//Z"
)


def _host_syscalls(src: str) -> str:
    """Route every inline `svc #0` wrapper in a firmware source to the harness."""
    def repl(m: re.Match[str]) -> str:
        head, name, params = m.group(1), m.group(2), m.group(3)
        args = [p.split()[-1].lstrip("*") for p in params.split(",")]
        rest = ", ".join(f"(long){a}" for a in args[1:]) or "0"
        return (f"long mock_sc(long, const long *, int);\n{head}{{ const long a_[] = {{ {rest} }}; "
                f"return mock_sc({args[0]}, a_, {len(args) - 1}); }}")
    return re.sub(r"^(static (?:inline )?long (\w+)\(([^)]*)\) )\{(?:(?!^\}).)*?svc #0(?:(?!^\}).)*^\}",
                  repl, src, flags=re.S | re.M)


def _adapt_firmware(dst: Path) -> None:
    """Copy the firmware sources with camera addresses and ARM-only code swapped for host mocks."""
    for path in [*(FW / "include").glob("*.h"), *(FW / "src").glob("*.c")]:
        src = path.read_text(encoding="utf-8")
        for ret, name, arg in (("void *", "mmap_anon", "uint32_t bytes"),
                               ("void ", "munmap_anon", "void *ptr, uint32_t bytes")):
            call = f"mock_{name}({', '.join(a.split()[-1].lstrip('*') for a in arg.split(','))})"
            src = re.sub(rf"^static {re.escape(ret)}zsd_{name}\(.*?^\}}",
                         f"{ret}mock_{name}({arg});\nstatic {ret}zsd_{name}({arg}) {{ {'return ' * ('*' in ret)}{call}; }}",
                         src, flags=re.S | re.M)
        src = _host_syscalls(src).replace('__attribute__((optimize("O2")))', "")
        if path.name == "a7c_fw203.h":
            src = re.sub(r"^#define (FN_\w+)( +)\(LIBOBJ_REF_BASE \+ 0x\w+\)", r"#define \1\2((uintptr_t)&mock_\1)",
                         src, flags=re.M)
            src = re.sub(r"^#define PLAYBACK_STATE_ADDR .*", "extern volatile uint32_t mock_playback_state;\n"
                         "#define PLAYBACK_STATE_ADDR (&mock_playback_state)", src, flags=re.M)
        elif path.name == "cine_ogtag.c":
            # /proc/self/maps holds 32-bit addresses on the camera; host pointers do not fit
            src = re.sub(r"\w+\((?:\"/libmpr\.so\", )?&lo, &hi\)", "mock_find_libmpr(&lo, &hi)", src)
            src = src.replace("(app->og_tkhd_tramp | 1u)", "(app->og_tkhd_tramp)")  # no Thumb bit on the host
            src = src.replace("(unsigned long)tramp_va", "(uint32_t)tramp_va")  # -errno range check
            src = "int mock_find_libmpr(uintptr_t *, uintptr_t *);\n" + src
        (dst / path.name).write_text(src, encoding="utf-8")

    protos = "".join((FW / "include" / h).read_text(encoding="utf-8") for h in ("ui_cine.h", "cine_state.h"))
    stubs = []
    for ret, name, params in re.findall(r"^(void|int|int32_t|uint32_t) +(\w+)\(([^;{]*)\);", protos, re.M):
        if not name.startswith("cine_ogtag_"):
            stubs.append(f"{ret} {name}({params}) {{ {'' if ret == 'void' else 'return 0;'} }}")
    stubs.append("uint32_t cine_orig_event_push(void *mgr, void *ev, int notify) { return 0; }")
    (dst / "stubs.h").write_text("\n".join(stubs) + "\n")
    # Same stubs as a separate, overridable object for harnesses that replace only some of them
    (dst / "stubs_weak.c").write_text('#include "cine_state.h"\n' + "".join(
        f"__attribute__((weak)) {s}\n" for s in stubs))


@unittest.skipUnless(CLANG, "clang not available")
class HostHarnessCase(unittest.TestCase):
    harness = ""
    extra_sources: tuple[str, ...] = ()

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.dir = Path(tmp.name)
        _adapt_firmware(cls.dir)
        cls.exe = cls.dir / "harness"
        # shift-base is off because the IDCT left-shifts negative values, which GCC and clang both define
        r = subprocess.run(
            [CLANG, "-std=gnu11", "-g", "-O1", "-w", "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
             "-fno-sanitize=shift-base",
             f"-I{cls.dir}", str(HOST / cls.harness), *(str(cls.dir / s) for s in cls.extra_sources),
             "-o", str(cls.exe)], capture_output=True, text=True)
        if r.returncode:
            raise AssertionError(r.stderr)

    def run_harness(self, *args) -> str:
        r = subprocess.run([str(self.exe), *map(str, args)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("runtime error", r.stderr)
        return r.stdout


class H11OpenGateHook(HostHarnessCase):
    harness = "life_harness.c"

    def test_hook_survives_off_on_cycles(self):
        # The harness decodes the written ldr.w: literal at hit+4 (4-byte aligned) or hit+6 (2-byte only)
        for offset in ("0x4ff8", "0x4ffa"):
            with self.subTest(offset):
                self.assertEqual(self.run_harness(offset), "OK\n")


class CameraMenu(HostHarnessCase):
    harness = "menu_harness.c"
    extra_sources = ("stubs_weak.c",)

    def test_label_guides_hud_and_reset(self):
        self.assertEqual(self.run_harness(), "OK\n")


class H12JpegHuffman(HostHarnessCase):
    harness = "jpeg_harness.c"

    def write(self, name: str, data: bytes) -> Path:
        p = self.dir / name
        p.write_bytes(data)
        return p

    def decode(self, data: bytes) -> tuple[int, bytes]:
        out = self.dir / "out.rgb"
        rc = int(re.match(r"rc=(-?\d+)", self.run_harness("decode", self.write("in.jpg", data), out)).group(1))
        return rc, out.read_bytes() if rc == 0 else b""

    def assertGradient(self, rgb: bytes, tolerance: int):
        self.assertEqual(len(rgb), 48 * 40 * 3)
        worst = max(abs(rgb[(y * 48 + x) * 3 + c] - want)
                    for y in range(40) for x in range(48) for c, want in enumerate((40 + 4 * x, 30 + 4 * y, 120)))
        self.assertLessEqual(worst, tolerance)

    @staticmethod
    def dht(jpeg: bytes) -> int:
        return jpeg.index(b"\xff\xc4") + 4  # offset of the first table's class/id byte

    def test_malformed_tables_are_rejected(self):
        at = self.dht(JPEG_420)

        def patched(offset, values):
            data = bytearray(JPEG_420)
            data[at + offset : at + offset + len(values)] = bytes(values)
            return bytes(data)

        cases = {
            "bits[1]=255": patched(1, [255]),
            "all counts 255": patched(1, [255] * 16),
            "oversubscribed": patched(1, [3]),
            "oversubscribed late": patched(1, [2, 1]),
            "bad class": patched(0, [0x20]),
            "bad index": patched(0, [0x04]),
            "short segment": JPEG_420[: at - 2] + b"\x00\x0a" + JPEG_420[at:],
            "symbols past segment": JPEG_420[: at - 2] + b"\x00\x14" + JPEG_420[at:],
            "file ends in counts": JPEG_420[: at + 9],
            "file ends in symbols": JPEG_420[: at + 20],
        }
        for name, data in cases.items():
            with self.subTest(name):
                self.assertLess(self.decode(data)[0], 0)
                self.assertRegex(self.run_harness("thumb", self.write("in.jpg", data)), r"^rc=-")

    def test_missing_table_is_a_decode_error(self):
        at = self.dht(JPEG_420)
        data = bytearray(JPEG_420)
        data[at] = 0x03  # DC table 0 now lands in slot 3, so slot 0 stays undefined
        self.assertLess(self.decode(bytes(data))[0], 0)

    def test_valid_jpegs_decode(self):
        for name, data in (("4:2:0", JPEG_420), ("4:2:2", JPEG_422)):
            with self.subTest(name):
                rc, rgb = self.decode(data)
                self.assertEqual(rc, 0)
                self.assertGradient(rgb, 14)
                self.assertRegex(self.run_harness("thumb", self.write("in.jpg", data)), r"^rc=0 ")

    def test_valid_jpegs_blend(self):
        # Averaging or lightening an image with itself must give the image back
        for name, data in (("420", JPEG_420), ("422", JPEG_422)):
            src, out = self.write("a.jpg", data), self.dir / "blend.jpg"
            for mode, dct in ((1, 0), (2, 0), (1, 1)):
                with self.subTest(name, mode=mode, dct=dct):
                    self.assertEqual(self.run_harness("blend", src, src, out, mode, dct), "rc=0\n")
                    rc, rgb = self.decode(out.read_bytes())
                    self.assertEqual(rc, 0)
                    self.assertGradient(rgb, 18)


class JpegRejects(HostHarnessCase):
    """Inputs the baseline decoder must refuse with a negative code, without crashing."""
    harness = "jpeg_harness.c"
    SOF = JPEG_420.index(b"\xff\xc0")
    SOS = JPEG_420.index(b"\xff\xda")

    def assertRefused(self, data: bytes):
        bad, good, out = self.dir / "bad.jpg", self.dir / "good.jpg", self.dir / "out.bin"
        bad.write_bytes(data)
        good.write_bytes(JPEG_420)
        self.assertRegex(self.run_harness("decode", bad, out), r"^rc=-")
        self.assertRegex(self.run_harness("thumb", bad), r"^rc=-")
        for first, second in ((bad, good), (good, bad)):
            for dct in (0, 1):
                if dct and first == good and data[:-2] != JPEG_420[:-2]:
                    continue  # the DCT harness only unwinds two opens or a mid-scan error
                self.assertRegex(self.run_harness("blend", first, second, out, 1, dct), r"^rc=-")

    def patched(self, at: int, *values: int) -> bytes:
        data = bytearray(JPEG_420)
        data[at : at + len(values)] = bytes(values)
        return bytes(data)

    def test_non_baseline_frames(self):
        for marker in (0xC1, 0xC2, 0xC3, 0xC9, 0xCA):
            with self.subTest(hex(marker)):
                self.assertRefused(self.patched(self.SOF + 1, marker))

    def test_scan_without_usable_frame_or_tables(self):
        sof_len = int.from_bytes(JPEG_420[self.SOF + 2 : self.SOF + 4], "big")
        selectors = self.SOS + 6  # table selector byte of the first scan component
        for name, data in (
            ("no SOF", JPEG_420[: self.SOF] + JPEG_420[self.SOF + 2 + sof_len :]),
            ("zero sampling", self.patched(self.SOF + 11, 0x00)),
            ("undefined table", self.patched(selectors, 0x33)),
            ("table id out of range", self.patched(selectors, 0x44)),
        ):
            with self.subTest(name):
                self.assertRefused(data)

    def test_truncated_scan_is_not_reported_as_success(self):
        for name, data in (("mid-scan", JPEG_420[:-60]), ("last bytes", JPEG_420[:-8])):
            with self.subTest(name):
                self.assertRefused(data)

    def test_data_after_eoi_is_ignored(self):
        bad, out = self.dir / "tail.jpg", self.dir / "out.bin"
        bad.write_bytes(JPEG_420 + bytes(4096))
        self.assertRegex(self.run_harness("decode", bad, out), r"^rc=0 ")
        self.assertEqual(self.run_harness("blend", bad, bad, out, 1, 1), "rc=0\n")


class LibFinder(HostHarnessCase):
    """Runs the shared /proc/self/maps scanner used by cine_ogtag.c and cine_telemetry.c."""
    harness = "maps_harness.c"
    MPR = "/usr/lib/libmpr.so"
    VU2 = "/usr/lib/viewUnified2.so"

    @staticmethod
    def line(lo: int, hi: int, prot: str, path: str) -> str:
        return f"{lo:08x}-{hi:08x} {prot} 00000000 1f:07 1234       {path}\n"

    def find(self, maps: str, suffix: str, chunk: int = 512) -> str:
        p = self.dir / "maps.txt"
        p.write_text(maps, encoding="ascii")
        return self.run_harness(p, suffix, chunk).strip()

    def callers(self) -> list[str]:
        src = "".join(p.read_text(encoding="utf-8") for p in sorted((FW / "src").glob("*.c")))
        return re.findall(r'cine_find_lib\("([^"]+)"', src)

    def test_both_callers_find_their_library(self):
        self.assertEqual(sorted(self.callers()), ["/libmpr.so", "/viewUnified2.so"])
        maps = (self.line(0x8000, 0x9000, "r-xp", "/usr/bin/im.elf")
                + "be800000-be821000 rw-p 00000000 00:00 0          [stack]\n"
                + "40000000-40001000 rw-p 00000000 00:00 0 \n"
                + self.line(0x41000000, 0x41080000, "r--p", self.MPR)
                + self.line(0x41080000, 0x410C0000, "r-xp", self.MPR)
                + self.line(0x410C0000, 0x410D0000, "rw-p", self.MPR)
                + self.line(0x42ABC000, 0x43000000, "r-xp", self.VU2))
        for chunk in (1, 7, 64, 512):
            with self.subTest(chunk=chunk):
                self.assertEqual(self.find(maps, "/libmpr.so", chunk), "1 41080000 410c0000")
                self.assertEqual(self.find(maps, "/viewUnified2.so", chunk), "1 42abc000 43000000")

    def test_lookalikes_are_ignored(self):
        cases = {
            "empty": "",
            "suffixed": self.line(0x41000000, 0x41080000, "r-xp", self.MPR + ".bak"),
            "deleted": self.line(0x41000000, 0x41080000, "r-xp", self.MPR + " (deleted)"),
            "prefixed": self.line(0x41000000, 0x41080000, "r-xp", "/usr/lib/my_libmpr.so"),
            "not executable": self.line(0x41000000, 0x41080000, "rw-p", self.MPR),
            "shared": self.line(0x41000000, 0x41080000, "r-xs", self.MPR),
            "empty range": self.line(0x41000000, 0x41000000, "r-xp", self.MPR),
            "bad address": "4100000g-41080000 r-xp 00000000 1f:07 1234 " + self.MPR + "\n",
            "64-bit address": "0000000041000000-0000000041080000 r-xp 00000000 1f:07 1 " + self.MPR + "\n",
            "path only": self.MPR + "\n",
            "overlong line": self.line(0x41000000, 0x41080000, "r-xp", "/x" * 200 + "/libmpr.so"),
        }
        good = self.line(0x50000000, 0x50010000, "r-xp", self.MPR)
        for name, maps in cases.items():
            with self.subTest(name):
                self.assertEqual(self.find(maps, "/libmpr.so"), "0")
                self.assertEqual(self.find(maps + good, "/libmpr.so"), "1 50000000 50010000")


def apply_lut_rgb(look: dict, rgb: tuple[float, float, float]) -> list[float]:
    """Python port of applyLutRgb in ui/index.html at full strength, in 0..1."""
    m, gam, out = look["matrix"], look["gamma"], []
    for row in range(3):
        v = sum(m[row * 3 + c] * rgb[c] for c in range(3)) / 1024
        pos = max(0.0, min(1.0, v)) * 95
        i0 = int(pos)
        f = pos - i0
        out.append((gam[i0] * (1 - f) + gam[min(95, i0 + 1)] * f) / 1023)
    return out


class H13CubeImport(unittest.TestCase):
    def parse(self, size, fn):
        import lut_studio
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.cube"
            ax = [i / (size - 1) for i in range(size)]
            rows = ["%.6f %.6f %.6f" % fn(r, g, b) for b in ax for g in ax for r in ax]
            p.write_text(f"LUT_3D_SIZE {size}\n" + "\n".join(rows) + "\n")
            look = lut_studio.parse_cube_file(str(p))
            lut_studio.pack_zvlook_bin([look])
        self.assertEqual(set(look), {"id", "name", "color", "source", "matrix", "chroma", "gamma", "has_grid", "grid"})
        return look

    def row_sums(self, look):
        return [sum(look["matrix"][i : i + 3]) for i in (0, 3, 6)]

    def test_half_exposure_is_applied_once(self):
        look = self.parse(9, lambda r, g, b: (r / 2, g / 2, b / 2))
        for i in range(9):
            self.assertAlmostEqual(look["matrix"][i], 1024 if i % 4 == 0 else 0, delta=3)
        self.assertAlmostEqual(look["gamma"][95], 512, delta=1)
        self.assertEqual(look["has_grid"], 0)
        for v in apply_lut_rgb(look, (0.5, 0.5, 0.5)):
            self.assertAlmostEqual(v, 0.25, delta=0.005)

    def test_sqrt_tone_is_applied_once(self):
        look = self.parse(17, lambda r, g, b: (r ** 0.5, g ** 0.5, b ** 0.5))
        for s in self.row_sums(look):
            self.assertAlmostEqual(s, 1024, delta=10)
        for v in apply_lut_rgb(look, (0.75, 0.75, 0.75)):
            self.assertAlmostEqual(v, 0.866, delta=0.01)

    def test_color_mix_stays_in_matrix(self):
        look = self.parse(9, lambda r, g, b: (0.8 * r + 0.2 * g, g, 0.1 * r + 0.9 * b))
        for got, want in zip(look["matrix"], (819, 205, 0, 0, 1024, 0, 102, 0, 922)):
            self.assertAlmostEqual(got, want, delta=6)

    def test_flat_and_inverted_curves_do_not_crash(self):
        for fn in (lambda r, g, b: (0.5, 0.5, 0.5), lambda r, g, b: (1 - r, 1 - g, 1 - b),
                   lambda r, g, b: tuple(min(1.0, max(0.0, 3 * v - 1)) for v in (r, g, b))):
            self.assertEqual(len(self.parse(5, fn)["grid"]), 405)


class H14Build(unittest.TestCase):
    def run_build(self, *args, **env):
        base = {k: v for k, v in os.environ.items() if k not in ("ABAYCINE_REF_REPO", "REF_REPO")}
        return subprocess.run([sys.executable, str(FW / "build.py"), *args],
                              capture_output=True, text=True, env={**base, **env})

    @unittest.skipUnless(CLANG, "clang not available")
    def test_compile_only(self):
        r = self.run_build("--compile-only")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("COMPILE OK: 9 objects", r.stdout)

    @unittest.skipUnless(CLANG, "clang not available")
    def test_kernel_module_compiles(self):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run(
                [CLANG, "--target=armv7a-none-eabi", "-mthumb", "-mcpu=cortex-a7", "-mfloat-abi=soft", "-Os",
                 "-ffreestanding", "-fno-builtin", "-nostdlib", "-fno-stack-protector", "-fno-pic",
                 "-fvisibility=hidden", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                 "-c", "-o", f"{d}/cine_venc.o", str(FW / "kernel" / "cine_venc.c")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_full_build_names_missing_prerequisites(self):
        for args, env in (((), {}), (("--ref-repo", "/nonexistent"), {}), ((), {"ABAYCINE_REF_REPO": "/nonexistent"})):
            r = self.run_build(*args, **env)
            self.assertEqual(r.returncode, 1)
            for word in ("--ref-repo", "ABAYCINE_REF_REPO", "mod_v2.ld", "pack_smod.py"):
                self.assertIn(word, r.stderr)

    def test_import_has_no_side_effects(self):
        spec = importlib.util.spec_from_file_location("fw_build", FW / "build.py")
        with mock.patch.dict(os.environ, {"PATH": ""}):
            spec.loader.exec_module(importlib.util.module_from_spec(spec))


class ExternalContracts(unittest.TestCase):
    def test_api_methods_match_ui(self):
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r"pywebview\.api\.(\w+)", html)), API_METHODS)
        for name in API_METHODS:
            self.assertTrue(callable(getattr(app_mod.Api, name, None)), name)

    @unittest.skipUnless(NODE, "node not available")
    def test_ui_script_parses(self):
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as d:
            js = Path(d) / "ui.js"
            js.write_text("\n".join(re.findall(r"<script>(.*?)</script>", html, re.S)), encoding="utf-8")
            r = subprocess.run([NODE, "--check", str(js)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    @unittest.skipUnless(all(importlib.util.find_spec(m) for m in ("usb", "Cryptodome", "libusb_package")),
                         "pyusb, libusb-package and pycryptodomex not installed")
    def test_vendor_modules_import(self):
        code = ("import sys; sys.path[:0] = [%r, %r]; import jiritsu_lib, cam, fw203_deployer, lut_studio; "
                "assert callable(jiritsu_lib.libusb_backend); "
                "assert all(callable(getattr(cam, n)) for n in ('C', 'sh', 'read', '_reconnect')); "
                "assert cam._conn is None" % (str(ROOT), str(ROOT / "vendor")))
        r = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, cwd="/",
                           env={**os.environ, "PMCA_ROOT": str(ROOT / "vendor")})
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
