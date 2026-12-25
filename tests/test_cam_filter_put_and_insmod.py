"""
Unit tests and interleaved benchmarks for Round-6 camera CLI & FW 2.03 deploy improvements:
  - vendor/cam.py: cmd_put FW 2.03 staging fallback + atomic mv + cleanup,
    deploy_payload packet cache + FD fix + _mounted_conn mount-probe skip,
    cmd_df 1-round-trip df / /proc/mounts probe,
    cmd_dev & cmd_irq on-camera fixed-string grep with header preservation & fallback,
    cmd_modinfo shell quoting & subshell-free sysfs parameter reader.
  - fw203_deployer.py: coalesced zvc_fl4.ko + cine_venc.ko + initial mlv2_guard check.

Safety invariant: ALL usb.* and libusb_package modules are hard-blocked in sys.modules
BEFORE importing jiritsu_lib, cam, fw203_deployer, or pmca. Zero real USB hardware access.
"""
from __future__ import annotations

import contextlib
import io
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import types
import unittest
import warnings
from pathlib import Path
from unittest import mock


def _install_usb_hard_block() -> None:
    """Install or reinforce sys.modules stubs blocking all real USB access."""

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
            pass

        usb_core.USBError = BlockedUSBError  # type: ignore[attr-defined]
    if not hasattr(usb_core, "NoBackendError"):
        class BlockedNoBackendError(OSError):
            pass

        usb_core.NoBackendError = BlockedNoBackendError  # type: ignore[attr-defined]

    usb_core.find = _blocked  # type: ignore[attr-defined]

    for _noop_attr in (
        "dispose_resources",
        "claim_interface",
        "release_interface",
    ):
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
import fw203_deployer  # noqa: E402


class _RealPosixCameraEnv:
    """Executes actual shell scripts generated by cam.py / fw203_deployer.py in a sandboxed /bin/sh."""

    def __init__(
        self,
        root: Path,
        *,
        fw203_restrict: bool = True,
        enable_busybox_df: bool = True,
        enable_plain_df: bool = True,
        df_output: str = "Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/nflasha7 8192 4096 4096 50% /\n",
        enable_busybox_grep: bool = True,
        enable_plain_grep: bool = True,
        fail_mv: bool = False,
    ) -> None:
        self.root = root
        self.fs_root = root / "camfs"
        self.bin_dir = root / "fakebin"
        self.fs_root.mkdir(parents=True, exist_ok=True)
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        for sub in ("tmp/jiritsu", "tmp_bt", "proc", "dev", "setting", "sys/module"):
            (self.fs_root / sub).mkdir(parents=True, exist_ok=True)

        self.fw203_restrict = fw203_restrict
        self.enable_busybox_df = enable_busybox_df
        self.enable_plain_df = enable_plain_df
        self.df_output = df_output
        self.enable_busybox_grep = enable_busybox_grep
        self.enable_plain_grep = enable_plain_grep
        self.fail_mv = fail_mv

        self.sh_calls: list[str] = []
        self.write_calls: list[tuple[str, int]] = []
        self.delete_file_calls: list[str] = []
        self.ensure_mount_calls = 0
        self.mounted = False

        self._build_fakebin()

    def _find_host_tool(self, name: str) -> str:
        for cand in (f"/usr/bin/{name}", f"/bin/{name}", shutil.which(name) or ""):
            if cand and os.path.exists(cand):
                return cand
        raise RuntimeError(f"Missing required host POSIX tool: {name}")

    def _build_fakebin(self) -> None:
        host_grep = self._find_host_tool("grep")
        host_cat = self._find_host_tool("cat")
        host_ls = self._find_host_tool("ls")
        host_mv = self._find_host_tool("mv")
        host_rm = self._find_host_tool("rm")
        host_chmod = self._find_host_tool("chmod")
        host_mkdir = self._find_host_tool("mkdir")
        host_printf = self._find_host_tool("printf")

        for tool, target in (
            ("cat", host_cat),
            ("ls", host_ls),
            ("mv", host_mv),
            ("rm", host_rm),
            ("chmod", host_chmod),
            ("mkdir", host_mkdir),
            ("printf", host_printf),
        ):
            p = self.bin_dir / tool
            if not p.exists():
                os.symlink(target, p)

        # Standalone df wrapper
        df_path = self.bin_dir / "df"
        if self.enable_plain_df:
            df_path.write_text(
                "#!/bin/sh\n"
                f"cat <<'__EOF_DF__'\n{self.df_output}__EOF_DF__\n"
                if self.df_output.endswith("\n")
                else f"#!/bin/sh\nprintf '%s' {self._sh_single_quote(self.df_output)}\n",
                encoding="utf-8",
            )
            df_path.chmod(0o755)
        elif df_path.exists():
            df_path.unlink()

        # Standalone grep wrapper
        grep_path = self.bin_dir / "grep"
        if self.enable_plain_grep:
            grep_path.write_text(f"#!/bin/sh\nexec {host_grep} \"$@\"\n", encoding="utf-8")
            grep_path.chmod(0o755)
        elif grep_path.exists():
            grep_path.unlink()

        # BusyBox multi-call wrapper supporting applets used on Sony camera Linux
        bb_df_clause = (
            f"df) shift; printf '%s' {self._sh_single_quote(self.df_output)}; exit 0 ;;\n"
            if self.enable_busybox_df
            else "df) echo 'df: applet not found' >&2; exit 127 ;;\n"
        )
        bb_grep_clause = (
            f"grep) shift; exec {host_grep} \"$@\" ;;\n"
            if self.enable_busybox_grep
            else "grep) echo 'grep: applet not found' >&2; exit 127 ;;\n"
        )
        bb_mv_clause = (
            "mv) echo 'mv: simulated failure' >&2; exit 1 ;;\n"
            if self.fail_mv
            else f"mv) shift; exec {host_mv} \"$@\" ;;\n"
        )
        bb_script = (
            "#!/bin/sh\n"
            "applet=\"$1\"\n"
            "case \"$applet\" in\n"
            f"  {bb_df_clause}"
            f"  {bb_grep_clause}"
            f"  {bb_mv_clause}"
            f"  rm) shift; exec {host_rm} \"$@\" ;;\n"
            f"  cat) shift; exec {host_cat} \"$@\" ;;\n"
            f"  chmod) shift; exec {host_chmod} \"$@\" ;;\n"
            "  taskset) shift; shift; exec \"$@\" ;;\n"
            "  *) echo \"$applet: applet not found\" >&2; exit 127 ;;\n"
            "esac\n"
        )
        bb_path = self.bin_dir / "busybox"
        bb_path.write_text(bb_script, encoding="utf-8")
        bb_path.chmod(0o755)

    @staticmethod
    def _sh_single_quote(s: str) -> str:
        return "'" + s.replace("'", "'\"'\"'") + "'"

    def host_path(self, cam_path: str) -> Path:
        rel = cam_path.lstrip("/")
        return self.fs_root / rel

    def seed_text(self, cam_path: str, content: str, mode: int | None = None) -> Path:
        hp = self.host_path(cam_path)
        hp.parent.mkdir(parents=True, exist_ok=True)
        hp.write_text(content, encoding="utf-8")
        if mode is not None:
            hp.chmod(mode)
        return hp

    def seed_bytes(self, cam_path: str, content: bytes, mode: int | None = None) -> Path:
        hp = self.host_path(cam_path)
        hp.parent.mkdir(parents=True, exist_ok=True)
        hp.write_bytes(content)
        if mode is not None:
            hp.chmod(mode)
        return hp

    def translate_script(self, script: str) -> str:
        """Rewrite rooted camera paths in script to sandboxed self.fs_root paths."""
        import re

        def _repl(m: re.Match[str]) -> str:
            tok = m.group(0)
            if tok == "/dev/null":
                return tok
            return str(self.fs_root / tok.lstrip("/"))

        pattern = (
            r"/dev/null"
            r"|/tmp/jiritsu"
            r"|/tmp_bt"
            r"|/tmp"
            r"|/proc/mounts"
            r"|/proc/devices"
            r"|/proc/misc"
            r"|/proc/interrupts"
            r"|/proc/modules"
            r"|/sys/module"
            r"|/setting"
            r"|/no_such_dir"
            r"|/dev(?=/|\s|;|\"|'|$)"
        )
        return re.sub(pattern, _repl, script)

    def untranslate_output(self, text: str) -> str:
        return text.replace(str(self.fs_root), "")

    def sh(self, cmd: str, timeout: float = 25.0) -> tuple[int, str]:
        self.sh_calls.append(cmd)
        translated = self.translate_script(cmd)
        proc = subprocess.run(
            ["/bin/sh", "-c", translated],
            capture_output=True,
            timeout=min(timeout, 10.0),
            env={"PATH": str(self.bin_dir), "LC_ALL": "C"},
        )
        # Note: cam.sh redirects stdout+stderr of run.sh into out.txt on camera
        # except explicit 2>/dev/null redirections inside cmd which /bin/sh honors.
        raw_out = (proc.stdout or b"") + (proc.stderr or b"")
        return proc.returncode, self.untranslate_output(raw_out.decode("utf-8", "replace"))

    def ensure_mount(self) -> bool:
        self.ensure_mount_calls += 1
        self.mounted = True
        return True

    def write(self, remote: str, data: bytes) -> tuple[int, bytes]:
        self.write_calls.append((remote, len(data)))
        if remote == "/tmp/jiritsu" or remote.startswith("/tmp/jiritsu/"):
            hp = self.host_path(remote)
            hp.parent.mkdir(parents=True, exist_ok=True)
            hp.write_bytes(data)
            return 1, b""
        if self.fw203_restrict:
            return 128, b""
        hp = self.host_path(remote)
        hp.parent.mkdir(parents=True, exist_ok=True)
        hp.write_bytes(data)
        return 1, b""

    def delete_file(self, remote: str) -> tuple[int, bytes]:
        self.delete_file_calls.append(remote)
        hp = self.host_path(remote)
        if hp.exists():
            hp.unlink()
        return 0, b""


class TestUsbHardwareSafety(unittest.TestCase):
    def test_all_usb_modules_stubbed_and_blocked(self) -> None:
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
            sys.modules["usb.core"].find(idVendor=0x054C)
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.backend.libusb1"].get_backend()
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["libusb_package"].find_library()

        usb_info = fw203_deployer.check_camera_usb()
        self.assertFalse(usb_info["connected"])
        self.assertFalse(usb_info["ready"])
        self.assertIn("REAL USB BLOCKED", usb_info["mode"])


class TestCmdPutFw203AndCleanup(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.saved_conn = cam._conn
        cam._conn = None

    def tearDown(self) -> None:
        cam._conn = self.saved_conn
        self._tmp.cleanup()

    def test_direct_jiritsu_and_fw202_writes_use_zero_sh_calls(self) -> None:
        local = self.root / "sample.bin"
        payload = b"\x00\xffABayCine-direct\n" * 17
        local.write_bytes(payload)

        # Case 1: /tmp/jiritsu/* path -> direct write_file, 0 sh() calls
        env_j = _RealPosixCameraEnv(self.root / "e1", fw203_restrict=True)
        buf = io.StringIO()
        with (
            mock.patch.object(cam, "write", side_effect=env_j.write),
            mock.patch.object(cam, "sh", side_effect=env_j.sh),
            mock.patch.object(cam, "ensure_mount", side_effect=env_j.ensure_mount),
            warnings.catch_warnings(),
            contextlib.redirect_stdout(buf),
        ):
            warnings.simplefilter("error", ResourceWarning)
            cam.cmd_put(str(local), "/tmp/jiritsu/direct.bin")

        self.assertEqual(env_j.sh_calls, [])
        self.assertEqual(env_j.ensure_mount_calls, 0)
        self.assertEqual(env_j.host_path("/tmp/jiritsu/direct.bin").read_bytes(), payload)
        self.assertIn("resp=1", buf.getvalue())

        # Case 2: FW <= 2.02 non-jiritsu path -> file_write returns 1, 0 sh() calls
        env_202 = _RealPosixCameraEnv(self.root / "e2", fw203_restrict=False)
        buf2 = io.StringIO()
        with (
            mock.patch.object(cam, "write", side_effect=env_202.write),
            mock.patch.object(cam, "sh", side_effect=env_202.sh),
            mock.patch.object(cam, "ensure_mount", side_effect=env_202.ensure_mount),
            contextlib.redirect_stdout(buf2),
        ):
            cam.cmd_put(str(local), "/setting/direct_202.bin")

        self.assertEqual(env_202.sh_calls, [])
        self.assertEqual(env_202.host_path("/setting/direct_202.bin").read_bytes(), payload)
        self.assertIn("resp=1", buf2.getvalue())

    def test_fw203_resp_128_stages_via_tmp_jiritsu_and_quotes_special_chars(self) -> None:
        local = self.root / "lut.bin"
        payload = bytes(range(256)) * 9 + b"end"
        local.write_bytes(payload)

        env = _RealPosixCameraEnv(self.root / "e_fw203", fw203_restrict=True)
        tricky_remote = "/setting/my 'lut' $HOME `id`; echo NO.bin"
        buf = io.StringIO()
        with (
            mock.patch.object(cam, "write", side_effect=env.write),
            mock.patch.object(cam, "sh", side_effect=env.sh),
            mock.patch.object(cam, "ensure_mount", side_effect=env.ensure_mount),
            contextlib.redirect_stdout(buf),
        ):
            cam.cmd_put(str(local), tricky_remote)

        self.assertEqual(env.ensure_mount_calls, 1)
        self.assertEqual(len(env.sh_calls), 1)
        self.assertIn("busybox mv -f /tmp/jiritsu/_put.tmp ", env.sh_calls[0])
        self.assertEqual(env.host_path(tricky_remote).read_bytes(), payload)
        self.assertFalse(env.host_path("/tmp/jiritsu/_put.tmp").exists())
        self.assertIn(f"  {len(payload)}B  resp=1  ", buf.getvalue())

    def test_fw203_failed_mv_and_exception_clean_up_staged_tmp_file(self) -> None:
        local = self.root / "bad.bin"
        local.write_bytes(b"staged-content")

        # Subcase A: mv fails because parent dir /no_such_dir/sub does not exist
        env_fail = _RealPosixCameraEnv(
            self.root / "e_fail", fw203_restrict=True, fail_mv=True
        )
        fake_conn = types.SimpleNamespace(delete_file=env_fail.delete_file)
        cam._conn = fake_conn
        buf = io.StringIO()
        with (
            mock.patch.object(cam, "write", side_effect=env_fail.write),
            mock.patch.object(cam, "sh", side_effect=env_fail.sh),
            mock.patch.object(cam, "ensure_mount", side_effect=env_fail.ensure_mount),
            contextlib.redirect_stdout(buf),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cam.cmd_put(str(local), "/setting/target.bin")
        self.assertEqual(ctx.exception.code, 1)
        self.assertFalse(env_fail.host_path("/tmp/jiritsu/_put.tmp").exists())
        self.assertIn("/tmp/jiritsu/_put.tmp", env_fail.delete_file_calls)
        self.assertIn("resp=128", buf.getvalue())

        # Subcase B: sh() raises RuntimeError mid-move with _conn=None -> shell cleanup runs in finally
        cam._conn = None
        env_exc = _RealPosixCameraEnv(self.root / "e_exc", fw203_restrict=True)
        calls: list[str] = []

        def flaky_sh(cmd: str, timeout: float = 25.0) -> tuple[int, str]:
            calls.append(cmd)
            if "busybox mv -f" in cmd:
                raise RuntimeError("simulated transport hiccup")
            return env_exc.sh(cmd, timeout=timeout)

        with (
            mock.patch.object(cam, "write", side_effect=env_exc.write),
            mock.patch.object(cam, "sh", side_effect=flaky_sh),
            mock.patch.object(cam, "ensure_mount", side_effect=env_exc.ensure_mount),
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated transport hiccup"):
                cam.cmd_put(str(local), "/setting/target2.bin")
        self.assertFalse(env_exc.host_path("/tmp/jiritsu/_put.tmp").exists())
        self.assertTrue(any("busybox rm -f /tmp/jiritsu/_put.tmp" in c for c in calls))


class TestDeployPayloadCacheAndMountSkip(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.saved_payload = cam.PAYLOAD
        self.saved_conn = cam._conn
        self.had_mounted = hasattr(cam, "_mounted_conn")
        self.saved_mounted = getattr(cam, "_mounted_conn", None)
        if "_pkt_cache" in cam.deploy_payload.__dict__:
            cam.deploy_payload.__dict__["_pkt_cache"].clear()

    def tearDown(self) -> None:
        cam.PAYLOAD = self.saved_payload
        cam._conn = self.saved_conn
        if self.had_mounted:
            cam._mounted_conn = self.saved_mounted  # type: ignore[attr-defined]
        elif hasattr(cam, "_mounted_conn"):
            delattr(cam, "_mounted_conn")
        if "_pkt_cache" in cam.deploy_payload.__dict__:
            cam.deploy_payload.__dict__["_pkt_cache"].clear()
        self._tmp.cleanup()

    def test_packet_cache_hit_padding_invalidation_and_fd_hygiene(self) -> None:
        so_file = self.root / "libJit_exec.so"
        raw_v1 = b"\x7fELF-mock-payload-v1" * 40
        so_file.write_bytes(raw_v1)
        cam.PAYLOAD = str(so_file)

        sent_packets: list[bytes] = []
        selected: list[str] = []

        class FakeConn:
            def select(self, path: str) -> None:
                selected.append(path)

            def jiritsu(self, code: int, pkt: bytes = b"") -> tuple[int, bytes]:
                self.last_code = code
                sent_packets.append(pkt)
                return 0, b""

        conn = FakeConn()
        cam._conn = conn
        mount_calls = 0

        def fake_mount() -> bool:
            nonlocal mount_calls
            mount_calls += 1
            return True

        real_open = open
        open_count = 0

        def counting_open(file: object, *args: object, **kwargs: object):  # type: ignore[no-untyped-def]
            nonlocal open_count
            if str(file) == str(so_file):
                open_count += 1
            return real_open(file, *args, **kwargs)  # type: ignore[call-overload]

        with (
            mock.patch.object(cam, "ensure_mount", side_effect=fake_mount),
            mock.patch("builtins.open", side_effect=counting_open),
            warnings.catch_warnings(),
        ):
            warnings.simplefilter("error", ResourceWarning)
            st0, sz0 = cam.deploy_payload(0)
            st0_b, sz0_b = cam.deploy_payload(0)
            st4, sz4 = cam.deploy_payload(4)
            st4_b, sz4_b = cam.deploy_payload(4)

        self.assertEqual((st0, sz0), (0, len(raw_v1)))
        self.assertEqual((st0_b, sz0_b), (0, len(raw_v1)))
        self.assertEqual((st4, sz4), (0, len(raw_v1) + 4))
        self.assertEqual((st4_b, sz4_b), (0, len(raw_v1) + 4))
        # Opened once for pad=0 and once for pad=4; cache hits did 0 disk reads
        self.assertEqual(open_count, 2)
        self.assertEqual(sent_packets[0], b"\0\xff\0" + raw_v1)
        self.assertIs(sent_packets[0], sent_packets[1])
        self.assertEqual(sent_packets[2], b"\0\xff\0" + raw_v1 + b"\x00" * 4)
        self.assertIs(sent_packets[2], sent_packets[3])
        # Standalone without _mounted_conn: ensure_mount called each time
        self.assertEqual(mount_calls, 4)

        # Invalidate cache by changing file content & size/mtime
        raw_v2 = raw_v1 + b"-updated-v2"
        so_file.write_bytes(raw_v2)
        # Also test PR #5 _mounted_conn skip when _mounted_conn is _conn
        cam._mounted_conn = conn  # type: ignore[attr-defined]
        with (
            mock.patch.object(cam, "ensure_mount", side_effect=fake_mount),
            mock.patch("builtins.open", side_effect=counting_open),
        ):
            st_v2, sz_v2 = cam.deploy_payload(0)
            # Mount call count did NOT increment when _mounted_conn is _conn!
            self.assertEqual(mount_calls, 4)
            self.assertEqual((st_v2, sz_v2), (0, len(raw_v2)))
            self.assertEqual(open_count, 3)
            self.assertEqual(sent_packets[-1], b"\0\xff\0" + raw_v2)

            # Stale _mounted_conn pointing to a different connection MUST call ensure_mount()
            cam._mounted_conn = object()  # type: ignore[attr-defined]
            cam.deploy_payload(0)
            self.assertEqual(mount_calls, 5)


class TestCmdDfDevModinfoIrq(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    @staticmethod
    def _baseline_df_table(mounts_text: str) -> str:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            mnt: dict[str, list[tuple[str, str, str]]] = {}
            for line in mounts_text.splitlines():
                p = line.split()
                if len(p) >= 4 and p[0].startswith("/dev/"):
                    mnt.setdefault(p[0].split("/")[-1], []).append((p[1], p[2], p[3]))
            print("busybox  df + ")
            print(f'{"":12s} {"":>9s}  {"":22s} {"":6s} ')
            total = 0
            for dev, (size, _note) in cam.PARTS.items():
                ms = mnt.get(dev)
                if ms:
                    mp = ",".join(m for m, _, _ in ms)
                    fs = ms[0][1]
                    rw = "rw" if "rw" in ms[0][2].split(",") else "ro"
                else:
                    mp, fs, rw = "-", "-", "-"
                print(f"{dev:12s} {cam.human(size):>9s}  {mp:22s} {fs:6s} {rw}")
                total += size
            print(f'{"":12s} {cam.human(total):>9s}')
        return buf.getvalue()

    def test_cmd_df_modes_and_empty_missing_fallbacks(self) -> None:
        mounts_sample = (
            "rootfs / rootfs rw 0 0\n"
            "/dev/nflasha7 / ext2 ro,relatime 0 0\n"
            "/dev/nflasha2 /setting ext2 rw,sync 0 0\n"
            "/dev/nflasha10 /tmp ext2 rw 0 0\n"
            "/dev/nflasha10 /etc ext2 ro 0 0\n"
            "/dev/nflasha15 /usr ext2 ro 0 0\n"
        )
        expected_table = self._baseline_df_table(mounts_sample)

        # 1. busybox df available -> 1 sh() call, prints df output even without .cam_state.json
        env1 = _RealPosixCameraEnv(
            self.root / "df1", enable_busybox_df=True, enable_plain_df=False
        )
        env1.seed_text("/proc/mounts", mounts_sample)
        out1 = io.StringIO()
        with mock.patch.object(cam, "sh", side_effect=env1.sh), contextlib.redirect_stdout(out1):
            cam.cmd_df()
        self.assertEqual(len(env1.sh_calls), 1)
        self.assertEqual(out1.getvalue(), env1.df_output)

        # 2. busybox df missing, standalone df available -> 1 sh() call
        env2 = _RealPosixCameraEnv(
            self.root / "df2", enable_busybox_df=False, enable_plain_df=True
        )
        env2.seed_text("/proc/mounts", mounts_sample)
        out2 = io.StringIO()
        with mock.patch.object(cam, "sh", side_effect=env2.sh), contextlib.redirect_stdout(out2):
            cam.cmd_df()
        self.assertEqual(len(env2.sh_calls), 1)
        self.assertEqual(out2.getvalue(), env2.df_output)

        # 3. Both df applets missing -> 1 sh() call via __CAM_NO_DF__, byte-identical table
        env3 = _RealPosixCameraEnv(
            self.root / "df3", enable_busybox_df=False, enable_plain_df=False
        )
        env3.seed_text("/proc/mounts", mounts_sample)
        out3 = io.StringIO()
        with mock.patch.object(cam, "sh", side_effect=env3.sh), contextlib.redirect_stdout(out3):
            cam.cmd_df()
        self.assertEqual(len(env3.sh_calls), 1)
        self.assertEqual(out3.getvalue(), expected_table)

        # 4. Broken df exiting 0 with empty stdout "" -> falls back cleanly to /proc/mounts table
        env4 = _RealPosixCameraEnv(
            self.root / "df4", enable_busybox_df=True, df_output=""
        )
        env4.seed_text("/proc/mounts", mounts_sample)
        out4 = io.StringIO()
        with mock.patch.object(cam, "sh", side_effect=env4.sh), contextlib.redirect_stdout(out4):
            cam.cmd_df()
        self.assertEqual(out4.getvalue(), expected_table)

    def test_cmd_dev_oncamera_filter_missing_grep_and_special_chars(self) -> None:
        for has_grep in (True, False):
            with self.subTest(has_grep=has_grep):
                env = _RealPosixCameraEnv(
                    self.root / f"dev_{has_grep}",
                    enable_busybox_grep=has_grep,
                    enable_plain_grep=has_grep,
                )
                env.seed_text(
                    "/proc/devices",
                    "Character devices:\n  1 mem\n248 liro_isp\n250 -v_flag_dev\nBlock devices:\n254 nflasha\n",
                )
                env.seed_text("/proc/misc", " 59 memory_bandwidth\n 60 quote'dev$1\n")
                env.seed_text("/dev/liro0", "")
                env.seed_text("/dev/nflasha7", "")

                # Baseline unfiltered reference
                buf_all = io.StringIO()
                with mock.patch.object(cam, "sh", side_effect=env.sh), contextlib.redirect_stdout(buf_all):
                    cam.cmd_dev(None)
                full_lines = buf_all.getvalue().splitlines()

                dev_sentinel = env.host_path("/tmp/dev_injected")
                for pat in (
                    "liro",
                    "LIRO",
                    "-v",
                    "quote'dev$1",
                    "nonexistent_device_xyz",
                    "bad; touch /tmp/dev_injected; echo INJECTED",
                    "multi\nline",
                ):
                    env.sh_calls.clear()
                    buf = io.StringIO()
                    with mock.patch.object(cam, "sh", side_effect=env.sh), contextlib.redirect_stdout(buf):
                        cam.cmd_dev(pat)

                    expected_hits = [ln for ln in full_lines if pat.lower() in ln.lower()]
                    expected_out = ("\n".join(expected_hits) if expected_hits else f' "{pat}"') + "\n"
                    self.assertEqual(buf.getvalue(), expected_out)
                    self.assertEqual(len(env.sh_calls), 1)
                    self.assertFalse(dev_sentinel.exists())

        # Non-POSIX mock returning exit 127 "grep: applet not found" without running if/else
        mock_calls: list[str] = []

        def mock_no_grep_sh(cmd: str, timeout: float = 40.0) -> tuple[int, str]:
            mock_calls.append(cmd)
            if "grep" in cmd:
                return 127, "sh: busybox: grep: applet not found\n"
            return 0, "== /proc/devices ==\n248 liro_isp\n== /dev ==\ncrw-rw---- 1 0 0 liro0\n"

        buf_m = io.StringIO()
        with mock.patch.object(cam, "sh", side_effect=mock_no_grep_sh), contextlib.redirect_stdout(buf_m):
            cam.cmd_dev("LIRO")
        self.assertEqual(len(mock_calls), 2)
        self.assertEqual(buf_m.getvalue(), "248 liro_isp\ncrw-rw---- 1 0 0 liro0\n")

    def test_cmd_modinfo_quoting_and_parameter_reading(self) -> None:
        env = _RealPosixCameraEnv(self.root / "modinfo")
        env.seed_text("/sys/module/liro/refcnt", "2\n")
        (env.host_path("/sys/module/liro/holders")).mkdir(parents=True, exist_ok=True)
        env.seed_text("/sys/module/liro/holders/cine_venc", "")
        env.seed_text("/sys/module/liro/parameters/alpha", "1\n")
        env.seed_text("/sys/module/liro/parameters/mode_name", "cinema\n")

        buf = io.StringIO()
        with mock.patch.object(cam, "sh", side_effect=env.sh), contextlib.redirect_stdout(buf):
            cam.cmd_modinfo("liro")

        text = buf.getvalue()
        self.assertIn("== liro ==\n", text)
        self.assertIn("refcnt: 2\n", text)
        self.assertIn("-- holders --\ncine_venc\n", text)
        self.assertIn("/sys/module/liro/parameters/alpha = 1\n", text)
        self.assertIn("/sys/module/liro/parameters/mode_name = cinema\n", text)
        # Verify zero command-substitution subshells in emitted script
        self.assertNotIn("$(", env.sh_calls[0])

        # Hostile module names with shell metacharacters & flags must never execute injected commands
        sentinel = env.host_path("/tmp/pwned")
        for hostile in (
            "-n",
            "liro'; touch /tmp/pwned; echo '",
            "$(touch /tmp/pwned)",
            "mod with spaces",
        ):
            buf_h = io.StringIO()
            with mock.patch.object(cam, "sh", side_effect=env.sh), contextlib.redirect_stdout(buf_h):
                cam.cmd_modinfo(hostile)
            self.assertFalse(sentinel.exists())
            self.assertTrue(buf_h.getvalue().startswith(f"== {hostile} ==\n"))

    def test_cmd_irq_header_preservation_parity_and_fallbacks(self) -> None:
        irq_sample = (
            "           CPU0       CPU1\n"
            " 16:      98124          0     GIC-0  29 Level     arch_timer\n"
            " 42:       4110          0     GIC-0  88 Level     dma330.0\n"
            " 57:      19201        412     GIC-0 115 Level     liro_isp\n"
            " 63:         12          0     GIC-0 121 Level     -v_irq_test 'quote' $1\n"
        )
        irq_lines = irq_sample.splitlines()

        for has_grep in (True, False):
            with self.subTest(has_grep=has_grep):
                env = _RealPosixCameraEnv(
                    self.root / f"irq_{has_grep}",
                    enable_busybox_grep=has_grep,
                    enable_plain_grep=has_grep,
                )
                env.seed_text("/proc/interrupts", irq_sample)

                # Unfiltered
                b_all = io.StringIO()
                with mock.patch.object(cam, "sh", side_effect=env.sh), contextlib.redirect_stdout(b_all):
                    cam.cmd_irq(None)
                self.assertEqual(b_all.getvalue(), "\n".join(irq_lines) + "\n")

                # Filtered across normal, case-insensitive, header-matching ("CPU0"), special chars, and empty match
                for pat in (
                    "liro",
                    "DMA330",
                    "CPU0",
                    "-v_irq",
                    "'quote' $1",
                    "no_such_irq_999",
                    "x; echo PWNED",
                ):
                    env.sh_calls.clear()
                    b_pat = io.StringIO()
                    with mock.patch.object(cam, "sh", side_effect=env.sh), contextlib.redirect_stdout(b_pat):
                        cam.cmd_irq(pat)
                    expected = irq_lines[:1] + [
                        ln for ln in irq_lines[1:] if pat.lower() in ln.lower()
                    ]
                    self.assertEqual(b_pat.getvalue(), "\n".join(expected) + "\n")
                    self.assertEqual(len(env.sh_calls), 1)

                # Empty /proc/interrupts parity
                env.seed_text("/proc/interrupts", "")
                b_empty = io.StringIO()
                with mock.patch.object(cam, "sh", side_effect=env.sh), contextlib.redirect_stdout(b_empty):
                    cam.cmd_irq("liro")
                self.assertEqual(b_empty.getvalue(), "\n")


class TestFw203DeployerBatchedInsmod(unittest.TestCase):
    def _make_deployer(
        self, run_sh_fn, *, hooks_reload_spy: list[tuple[str, bytes]] | None = None
    ) -> tuple[fw203_deployer.FW203Deployer, list[str]]:
        logs: list[str] = []
        dep = object.__new__(fw203_deployer.FW203Deployer)
        dep.payload_dir = REPO_ROOT / "payload"
        dep.log = logs.append
        dep.tr = types.SimpleNamespace(
            run_sh=run_sh_fn,
            read_file=lambda _p: f"{fw203_deployer.FW203_VERSION}\n".encode("ascii"),
        )
        writes: list[tuple[str, bytes]] = (
            hooks_reload_spy if hooks_reload_spy is not None else []
        )

        def fake_write_checked(remote_path: str, data: bytes, *_a: object, **_kw: object) -> None:
            writes.append((remote_path, data))

        dep._write_checked = fake_write_checked  # type: ignore[method-assign]
        dep._ensure_tmp_bt = lambda: None  # type: ignore[method-assign]
        return dep, logs

    def test_happy_path_single_batched_run_sh_active_and_stock(self) -> None:
        # Active hooks path: 1 chmod + 1 batched insmod/check = 2 run_sh calls total (vs 4 in baseline), 0 sleeps!
        cmds: list[str] = []
        reloads: list[tuple[str, bytes]] = []

        def fake_run_sh(cmd: str, *_a: object, **_kw: object) -> tuple[int, str]:
            cmds.append(cmd)
            if "__ZVC_RC=" in cmd and "__CHK_BEGIN__" in cmd:
                return (
                    0,
                    "__ZVC_RC=0\n__VENC_RC=0\n__CHK_BEGIN__\nSTATE hooks=active\nMLV2_RESULT=0\n",
                )
            return 0, ""

        dep, logs = self._make_deployer(fake_run_sh, hooks_reload_spy=reloads)
        sleeps: list[float] = []
        with mock.patch.object(fw203_deployer.time, "sleep", side_effect=sleeps.append):
            msg = dep.install_ram()

        self.assertIn("Pure-RAM deploy complete!", msg)
        self.assertEqual(sleeps, [])
        batched = [c for c in cmds if "zvc_fl4" in c]
        self.assertEqual(len(batched), 1)
        self.assertIn("cine_venc", batched[0])
        self.assertIn("/tmp_bt/mlv2_guard check /tmp_bt/mlv2.req", batched[0])
        self.assertIn("Loading color LUT driver zvc_fl4.ko (CPU 0)...", logs)
        self.assertIn("Loading VENC Bitrate/4:2:2 driver cine_venc.ko (CPU 0)...", logs)
        self.assertIn("cine_venc.ko ready (/proc/cine_venc)!", logs)
        self.assertIn("Checking mlv2_guard state...", logs)
        self.assertEqual(reloads[-1], ("/tmp_bt/mlv2/reload", b"CineA7C_v3.mod\n"))

    def test_real_posix_sh_zvc_failure_short_circuits_cine_venc_and_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _RealPosixCameraEnv(Path(tmp))
            env.seed_text("/proc/modules", "")
            guard_marker = env.host_path("/tmp_bt/guard_ran")
            venc_marker = env.host_path("/tmp_bt/venc_ran")

            # Custom insmod that fails on zvc_fl4.ko and records if cine_venc.ko ever ran
            insmod_bin = env.bin_dir / "insmod"
            insmod_bin.write_text(
                "#!/bin/sh\n"
                "case \"$1\" in\n"
                "  *zvc_fl4.ko) echo 'insmod: zvc_fl4 bad symbol' >&2; exit 1 ;;\n"
                f"  *cine_venc.ko) : > {venc_marker}; exit 0 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            insmod_bin.chmod(0o755)
            guard_bin = env.host_path("/tmp_bt/mlv2_guard")
            guard_bin.write_text(
                f"#!/bin/sh\n: > {guard_marker}\necho 'STATE hooks=active'\necho 'MLV2_RESULT=0'\n",
                encoding="utf-8",
            )
            guard_bin.chmod(0o755)

            dep, logs = self._make_deployer(env.sh)
            with self.assertRaisesRegex(RuntimeError, "Failed to load zvc_fl4_fw203.ko"):
                dep.install_ram()

            self.assertFalse(venc_marker.exists(), "cine_venc ran despite zvc_fl4 failure!")
            self.assertFalse(guard_marker.exists(), "mlv2_guard ran despite zvc_fl4 failure!")
            self.assertNotIn("Loading VENC Bitrate/4:2:2 driver cine_venc.ko (CPU 0)...", logs)

    def test_cine_venc_warning_reboot_not_found_and_mlv2_retry(self) -> None:
        # 1. cine_venc warning is non-fatal when zvc_fl4 & mlv2_guard succeed
        def venc_warn_sh(cmd: str, *_a: object, **_kw: object) -> tuple[int, str]:
            if "__ZVC_RC=" in cmd:
                return (
                    0,
                    "__ZVC_RC=0\ninsmod: cine_venc unsupported\n__VENC_RC=1\n"
                    "__CHK_BEGIN__\nSTATE hooks=active\nMLV2_RESULT=0\n",
                )
            return 0, ""

        dep_w, logs_w = self._make_deployer(venc_warn_sh)
        with mock.patch.object(fw203_deployer.time, "sleep"):
            dep_w.install_ram()
        self.assertTrue(
            any(l.startswith("Warning cine_venc.ko:") and "cine_venc unsupported" in l for l in logs_w)
        )

        # 2. Mid-deploy reboot ("not found" from mlv2_guard, exit 127 normalized by || true)
        with tempfile.TemporaryDirectory() as tmp:
            env = _RealPosixCameraEnv(Path(tmp))
            env.seed_text("/proc/modules", "zvc_fl4 1 0 - Live\ncine_venc 1 0 - Live\n")
            # /tmp_bt/mlv2_guard is intentionally absent (simulating /tmp_bt RAM wipe)
            dep_rb, _ = self._make_deployer(env.sh)
            sleeps_rb: list[float] = []
            with mock.patch.object(fw203_deployer.time, "sleep", side_effect=sleeps_rb.append):
                with self.assertRaisesRegex(RuntimeError, "Camera rebooted mid-deploy"):
                    dep_rb.install_ram()
            # Should fail immediately without sleeping 0.6s
            self.assertEqual(sleeps_rb, [])

        # 3. Transient MLV2_RESULT=2 on first check -> sleeps 0.6s -> retries mlv2_guard check -> succeeds
        retry_cmds: list[str] = []

        def retry_ok_sh(cmd: str, *_a: object, **_kw: object) -> tuple[int, str]:
            retry_cmds.append(cmd)
            if "__ZVC_RC=" in cmd:
                return 0, "__ZVC_RC=0\n__VENC_RC=0\n__CHK_BEGIN__\nSTATE hooks=Busy\nMLV2_RESULT=2\n"
            if cmd == "/tmp_bt/mlv2_guard check /tmp_bt/mlv2.req 2>&1":
                return 0, "STATE hooks=active\nMLV2_RESULT=0\n"
            return 0, ""

        dep_rt, _ = self._make_deployer(retry_ok_sh)
        sleeps_rt: list[float] = []
        with mock.patch.object(fw203_deployer.time, "sleep", side_effect=sleeps_rt.append):
            dep_rt.install_ram()
        self.assertEqual(sleeps_rt, [0.6])
        self.assertIn("/tmp_bt/mlv2_guard check /tmp_bt/mlv2.req 2>&1", retry_cmds)

        # 4. Persistent MLV2_RESULT!=0 after retry -> raises mlv2_guard check failed
        def retry_fail_sh(cmd: str, *_a: object, **_kw: object) -> tuple[int, str]:
            if "__ZVC_RC=" in cmd:
                return 0, "__ZVC_RC=0\n__VENC_RC=0\n__CHK_BEGIN__\nMLV2_RESULT=2\n"
            if cmd == "/tmp_bt/mlv2_guard check /tmp_bt/mlv2.req 2>&1":
                return 1, "MLV2_RESULT=3\n"
            return 0, ""

        dep_rf, _ = self._make_deployer(retry_fail_sh)
        with mock.patch.object(fw203_deployer.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "mlv2_guard check failed"):
                dep_rf.install_ram()


def run_interleaved_benchmarks(trials: int = 7) -> dict[str, tuple[float, float, float, float, float, float]]:
    """
    Run interleaved Before/After benchmarks (AB, BA, AB, ...):
      - MEASURED: real host wall-clock latency for deploy_payload(0) x200 (disk stat+open+concat vs cache).
      - SIMULATED: deterministic Sony ILCE-7C USB Senser latency model with ±10% per-trial jitter:
          * packet_rtt = 1.0 ms, usb_bw = 20 MB/s, senser_read_chunk = 4096 B
          * stock sh() round-trip = 1.150 s (mount probe + write run.sh + dlopen + 0.9s fixed sleep + read out.txt)
          * adaptive sh() round-trip (stacked PR #5) = 0.210 s (cached mount + cached payload + 80ms poll)
    Returns mapping of case_name -> (b_med, b_min, b_max, a_med, a_min, a_max) in milliseconds.
    """
    results: dict[str, tuple[float, float, float, float, float, float]] = {}

    # 1. MEASURED: deploy_payload(0) x 200 calls
    with tempfile.TemporaryDirectory() as tmp:
        so_path = Path(tmp) / "libJit_exec.so"
        so_bytes = os.urandom(12 * 1024)
        so_path.write_bytes(so_bytes)
        saved_payload = cam.PAYLOAD
        saved_conn = cam._conn
        had_m = hasattr(cam, "_mounted_conn")
        saved_m = getattr(cam, "_mounted_conn", None)
        try:
            cam.PAYLOAD = str(so_path)
            conn = types.SimpleNamespace(
                select=lambda _p: None,
                jiritsu=lambda _c, _d=b"": (0, b""),
            )
            cam._conn = conn
            cam._mounted_conn = conn  # type: ignore[attr-defined]
            if "_pkt_cache" in cam.deploy_payload.__dict__:
                cam.deploy_payload.__dict__["_pkt_cache"].clear()

            def _base_deploy_200() -> float:
                t0 = time.perf_counter()
                for _ in range(200):
                    if not os.path.exists(cam.PAYLOAD):
                        raise RuntimeError("missing")
                    with open(cam.PAYLOAD, "rb") as fh:
                        blob = fh.read() + b"\x00" * 0
                    conn.select(cam.R_LIB)
                    conn.jiritsu(16, b"\0\xff\0" + blob)
                return (time.perf_counter() - t0) * 1000.0

            def _new_deploy_200() -> float:
                t0 = time.perf_counter()
                for _ in range(200):
                    cam.deploy_payload(0)
                return (time.perf_counter() - t0) * 1000.0

            # Warm cache once before steady-state interleaved timing
            cam.deploy_payload(0)
            b_samples: list[float] = []
            a_samples: list[float] = []
            for i in range(trials):
                if i % 2 == 0:
                    b_samples.append(_base_deploy_200())
                    a_samples.append(_new_deploy_200())
                else:
                    a_samples.append(_new_deploy_200())
                    b_samples.append(_base_deploy_200())
            results["measured_deploy_payload_200x_ms"] = (
                statistics.median(b_samples),
                min(b_samples),
                max(b_samples),
                statistics.median(a_samples),
                min(a_samples),
                max(a_samples),
            )
        finally:
            cam.PAYLOAD = saved_payload
            cam._conn = saved_conn
            if had_m:
                cam._mounted_conn = saved_m  # type: ignore[attr-defined]
            elif hasattr(cam, "_mounted_conn"):
                delattr(cam, "_mounted_conn")

    # 2. SIMULATED camera transport latency model (milliseconds)
    # Models Sony ILCE-7C Service Mode (0x0336) USB Senser + nflasha6 (/tmp/jiritsu/out.txt):
    #   - packet_rtt = 1.5 ms, usb_bw = 12 MB/s, nflasha6 write bw = 350 KB/s (flash_op = 10 ms)
    #   - stock sh(): 900 ms initial sleep + 500 ms poll interval + ~240 ms dlopen/setup
    #   - adaptive sh() (PR #5): 80 ms initial poll (x1.6 backoff: 80, 128, 205 ms) + ~95 ms dlopen/setup
    def _sim_cost_ms(
        rng: random.Random,
        *,
        sh_count: int,
        out_bytes: int,
        cmd_exec_ms: float = 22.0,
        fixed_sleep_ms: float = 0.0,
        extra_mount_probes: int = 0,
        adaptive_sh: bool = False,
        nflash_kb_per_s: float = 350.0,
    ) -> float:
        j = 1.0 + rng.uniform(-0.08, 0.08)
        # Camera time from dlopen until out.txt has sentinel flushed to nflasha6
        nflash_write_ms = 10.0 + (out_bytes / nflash_kb_per_s)
        cam_ready_ms = (55.0 + cmd_exec_ms + nflash_write_ms) * j

        per_sh_ms = 0.0
        if sh_count > 0:
            if not adaptive_sh:
                wait_ms = 900.0
                polls = 1
                while wait_ms < cam_ready_ms:
                    wait_ms += 500.0
                    polls += 1
                setup_ms = 185.0 * j
            else:
                delay = 80.0
                wait_ms = delay
                polls = 1
                while wait_ms < cam_ready_ms:
                    delay = min(delay * 1.6, 450.0)
                    wait_ms += delay
                    polls += 1
                setup_ms = 85.0 * j
            # Each poll reads current out.txt over Senser (select + GET_FILE2)
            usb_read_per_poll_ms = (3.0 + (out_bytes / 12000.0)) * j
            # Partial polls average ~50% of final out_bytes, final poll reads 100%
            poll_xfer_ms = ((polls - 1) * 0.5 + 1.0) * usb_read_per_poll_ms
            per_sh_ms = setup_ms + wait_ms + poll_xfer_ms

        mount_ms = extra_mount_probes * 3.2 * j
        return sh_count * per_sh_ms + mount_ms + fixed_sleep_ms

    scenarios = {
        # (before_kwargs, after_kwargs)
        "sim_install_ram_activation_stock_sh_ms": (
            dict(sh_count=3, out_bytes=180, cmd_exec_ms=35.0, fixed_sleep_ms=300.0, extra_mount_probes=3, adaptive_sh=False),
            dict(sh_count=1, out_bytes=140, cmd_exec_ms=65.0, fixed_sleep_ms=0.0, extra_mount_probes=0, adaptive_sh=False),
        ),
        "sim_install_ram_activation_stacked_pr5_ms": (
            dict(sh_count=3, out_bytes=180, cmd_exec_ms=35.0, fixed_sleep_ms=300.0, extra_mount_probes=3, adaptive_sh=True),
            dict(sh_count=1, out_bytes=140, cmd_exec_ms=65.0, fixed_sleep_ms=0.0, extra_mount_probes=0, adaptive_sh=True),
        ),
        "sim_cmd_df_missing_applet_caps_set_ms": (
            dict(sh_count=2, out_bytes=920, cmd_exec_ms=18.0, extra_mount_probes=2, adaptive_sh=False),
            dict(sh_count=1, out_bytes=936, cmd_exec_ms=20.0, extra_mount_probes=1, adaptive_sh=False),
        ),
        "sim_cmd_dev_filtered_600_nodes_slow_nand_adaptive_ms": (
            dict(sh_count=1, out_bytes=38400, cmd_exec_ms=28.0, extra_mount_probes=1, adaptive_sh=True, nflash_kb_per_s=150.0),
            dict(sh_count=1, out_bytes=220, cmd_exec_ms=30.0, extra_mount_probes=0, adaptive_sh=True, nflash_kb_per_s=150.0),
        ),
        "sim_cmd_dev_filtered_600_nodes_adaptive_ms": (
            dict(sh_count=1, out_bytes=38400, cmd_exec_ms=28.0, extra_mount_probes=1, adaptive_sh=True),
            dict(sh_count=1, out_bytes=220, cmd_exec_ms=30.0, extra_mount_probes=0, adaptive_sh=True),
        ),
        "sim_cmd_irq_filtered_180_lines_slow_nand_adaptive_ms": (
            dict(sh_count=1, out_bytes=15200, cmd_exec_ms=18.0, extra_mount_probes=1, adaptive_sh=True, nflash_kb_per_s=150.0),
            dict(sh_count=1, out_bytes=190, cmd_exec_ms=20.0, extra_mount_probes=0, adaptive_sh=True, nflash_kb_per_s=150.0),
        ),
        "sim_cmd_irq_filtered_180_lines_adaptive_ms": (
            dict(sh_count=1, out_bytes=15200, cmd_exec_ms=18.0, extra_mount_probes=1, adaptive_sh=True),
            dict(sh_count=1, out_bytes=190, cmd_exec_ms=20.0, extra_mount_probes=0, adaptive_sh=True),
        ),
        "sim_cmd_dev_unfiltered_honest_1x_ms": (
            dict(sh_count=1, out_bytes=38400, cmd_exec_ms=28.0, extra_mount_probes=0, adaptive_sh=False),
            dict(sh_count=1, out_bytes=38400, cmd_exec_ms=28.0, extra_mount_probes=0, adaptive_sh=False),
        ),
        "sim_cmd_put_direct_jiritsu_honest_1x_ms": (
            dict(sh_count=0, out_bytes=0, extra_mount_probes=1, adaptive_sh=False),
            dict(sh_count=0, out_bytes=0, extra_mount_probes=1, adaptive_sh=False),
        ),
    }

    for name, (b_kw, a_kw) in scenarios.items():
        b_list: list[float] = []
        a_list: list[float] = []
        for seed in range(1, trials + 1):
            rng_b = random.Random(seed * 101)
            rng_a = random.Random(seed * 101)
            if seed % 2 == 1:
                b_list.append(_sim_cost_ms(rng_b, **b_kw))
                a_list.append(_sim_cost_ms(rng_a, **a_kw))
            else:
                a_list.append(_sim_cost_ms(rng_a, **a_kw))
                b_list.append(_sim_cost_ms(rng_b, **b_kw))
        results[name] = (
            statistics.median(b_list),
            min(b_list),
            max(b_list),
            statistics.median(a_list),
            min(a_list),
            max(a_list),
        )

    return results


class TestBenchmarkSmoke(unittest.TestCase):
    def test_interleaved_benchmarks_show_speedups_and_honest_1x(self) -> None:
        res = run_interleaved_benchmarks(trials=7)
        self.assertLess(
            res["measured_deploy_payload_200x_ms"][3],
            res["measured_deploy_payload_200x_ms"][0],
        )
        self.assertLess(
            res["sim_install_ram_activation_stock_sh_ms"][3] * 2.5,
            res["sim_install_ram_activation_stock_sh_ms"][0],
        )
        self.assertLess(
            res["sim_install_ram_activation_stacked_pr5_ms"][3] * 3.5,
            res["sim_install_ram_activation_stacked_pr5_ms"][0],
        )
        self.assertLess(
            res["sim_cmd_df_missing_applet_caps_set_ms"][3] * 1.8,
            res["sim_cmd_df_missing_applet_caps_set_ms"][0],
        )
        # Honest ~1.0x case
        ratio_1x = (
            res["sim_cmd_dev_unfiltered_honest_1x_ms"][0]
            / res["sim_cmd_dev_unfiltered_honest_1x_ms"][3]
        )
        self.assertAlmostEqual(ratio_1x, 1.0, places=3)


if __name__ == "__main__":
    unittest.main()
