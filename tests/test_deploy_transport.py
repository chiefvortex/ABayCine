"""
Pure-stdlib unittest suite for Sony ILCE-7C FW 2.03 staged deploy transport & adaptive shell polling.

SAFETY: Hard-blocks all real USB / libusb access in sys.modules BEFORE importing any project module,
so a physically connected camera can never be probed or touched.
"""
from __future__ import annotations

import sys
import types


def _block_real_usb(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("REAL USB BLOCKED")


def install_usb_block_stubs() -> None:
    """Inject hard-blocking usb/libusb stubs into sys.modules before project imports."""
    stub_names = [
        "usb",
        "usb.core",
        "usb.util",
        "usb.backend",
        "usb.backend.libusb1",
        "libusb_package",
    ]
    # Stub Cryptodome only if absent so pmca.usb.sony imports cleanly on pure stdlib Python.
    try:
        import Cryptodome.Hash.SHA256  # noqa: F401
    except Exception:
        stub_names.extend(["Cryptodome", "Cryptodome.Hash", "Cryptodome.Hash.SHA256"])

    mods: dict[str, types.ModuleType] = {}
    for name in stub_names:
        mod = types.ModuleType(name)
        mods[name] = mod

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

import base64  # noqa: E402
import contextlib  # noqa: E402
import fnmatch  # noqa: E402
import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import io  # noqa: E402
import os  # noqa: E402
import random  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402
import struct  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = REPO_ROOT / "vendor"
os.environ["PMCA_ROOT"] = str(VENDOR_DIR)
for _p in (str(REPO_ROOT), str(VENDOR_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import jiritsu_lib  # type: ignore  # noqa: E402
import cam  # type: ignore  # noqa: E402
import fw203_deployer  # noqa: E402
from pmca.usb.driver.generic import GenericUsbException  # type: ignore  # noqa: E402
from pmca.usb.sony import SonySenserDevice  # type: ignore  # noqa: E402

SENSER_HDR = SonySenserDevice.SenserPacketHeader
_REAL_SLEEP = time.sleep
_REAL_TIME = time.time
_REAL_MONOTONIC = time.monotonic

# Assumed simulation latency profiles (seconds / bytes-per-second).
PROFILES: dict[str, dict[str, float]] = {
    "fast": dict(
        lat=0.00025,
        bw=30e6,
        exec_base=0.03,
        cmd=0.005,
        cpu=20e6,
        flash_op=0.003,
        flash_bw=5e6,
        guard=2.0,
        reconn=4.0,
    ),
    "nominal": dict(
        lat=0.001,
        bw=20e6,
        exec_base=0.10,
        cmd=0.015,
        cpu=8e6,
        flash_op=0.010,
        flash_bw=1e6,
        guard=4.0,
        reconn=6.0,
    ),
    "slow": dict(
        lat=0.005,
        bw=2e6,
        exec_base=0.40,
        cmd=0.060,
        cpu=2e6,
        flash_op=0.040,
        flash_bw=2e5,
        guard=8.0,
        reconn=12.0,
    ),
}
FLASH_PREFIXES = ("/tmp/jiritsu/", "/setting/", "/etc/")
_VALID_CHMOD_RE = re.compile(r"^(?:[0-7]{3,4}|[ugoa]*[+-=][rwxXst]+)$")


class SimClock:
    def __init__(self) -> None:
        self.t = 1000.0
        self.slept = 0.0

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        if dt > 0:
            self.t += dt

    def user_sleep(self, dt: float) -> None:
        if dt > 0:
            self.slept += dt
            self.t += dt


class _SubshellExit(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def _tokenize_posix(line: str) -> list[tuple[str, bool]]:
    """Tokenize a shell line into (value, was_quoted) pairs, splitting on POSIX control chars."""
    tokens: list[tuple[str, bool]] = []
    n = len(line)
    i = 0
    operators = ("&&", "||", ">>", ">&", ";", "&", "|", "(", ")", "<", ">")
    while i < n:
        if line[i].isspace():
            i += 1
            continue
        matched_op = None
        for op in operators:
            if line.startswith(op, i):
                # Keep fd digits attached before > / >> / >& handled by parser as previous token
                matched_op = op
                break
        if matched_op is not None:
            tokens.append((matched_op, False))
            i += len(matched_op)
            continue

        buf: list[str] = []
        quoted = False
        while i < n and not line[i].isspace():
            if any(line.startswith(op, i) for op in operators):
                break
            ch = line[i]
            if ch == "'":
                quoted = True
                i += 1
                while i < n and line[i] != "'":
                    buf.append(line[i])
                    i += 1
                if i >= n:
                    raise ValueError("Unterminated single quote")
                i += 1
            elif ch == '"':
                quoted = True
                i += 1
                while i < n and line[i] != '"':
                    if line[i] == "\\" and i + 1 < n and line[i + 1] in ('"', "\\", "$", "`"):
                        buf.append(line[i + 1])
                        i += 2
                    else:
                        buf.append(line[i])
                        i += 1
                if i >= n:
                    raise ValueError("Unterminated double quote")
                i += 1
            elif ch == "\\" and i + 1 < n:
                quoted = True
                buf.append(line[i + 1])
                i += 2
            else:
                buf.append(ch)
                i += 1
        tokens.append(("".join(buf), quoted))
    return tokens


class SimShell:
    """Deterministic POSIX /bin/sh + BusyBox subset modeling Sony ILCE-7C FW 2.03."""

    def __init__(self, camera: "SimulatedCamera") -> None:
        self.cam = camera
        self.rc = 0
        self.t = 0.0
        self.env: dict[str, str] = {}
        self.tokens: list[tuple[str, bool]] = []
        self.pos = 0

    def run_script(self, script_body: str, emit_fn) -> None:
        for line in script_body.split("\n"):
            if not line.strip():
                continue
            try:
                out = self.run_line(line)
            except _SubshellExit as exc:
                self.rc = exc.code
                return
            except ValueError:
                return
            emit_fn(out, self.t)

    def run_line(self, line: str) -> bytes:
        if "mlv2_guard install" in line:
            c = self.cam
            end_t = c.clock.now() + self.t + 1.0 + c.jittered(c.profile["guard"])
            c.fs.pop("/tmp_bt/mlv2_install.rc", None)
            c.fs.pop("/tmp_bt/mlv2_install.log", None)

            def _finish_guard() -> None:
                c.hooks = "active"
                c.fs["/tmp_bt/mlv2_install.log"] = b"ok\n"
                c.fs["/tmp_bt/mlv2_install.rc"] = b"0\n"

            c.pending.append((end_t, _finish_guard))
            self.t += c.jittered(c.profile["cmd"])
            self.rc = 0
            return b""

        self.tokens = _tokenize_posix(line)
        self.pos = 0
        out = self._parse_list(b"")
        if self.pos != len(self.tokens):
            raise AssertionError(f"Unparsed tokens {self.tokens[self.pos:]} in {line!r}")
        return out

    def _peek(self) -> str | None:
        if self.pos >= len(self.tokens):
            return None
        tok, is_q = self.tokens[self.pos]
        if is_q:
            return None
        return tok if tok in (";", "&", "&&", "||", "|", "(", ")", ">", ">>", ">&", "<") else None

    def _parse_list(self, inp: bytes, skip: bool = False) -> bytes:
        out = self._parse_and_or(inp, skip)
        while self._peek() in (";", "&"):
            self.pos += 1
            if self.pos >= len(self.tokens) or self._peek() == ")":
                break
            out += self._parse_and_or(inp, skip)
        return out

    def _parse_and_or(self, inp: bytes, skip: bool) -> bytes:
        out = self._parse_pipe(inp, skip)
        while self._peek() in ("&&", "||"):
            op = self._peek()
            self.pos += 1
            should_skip = skip or (self.rc != 0 if op == "&&" else self.rc == 0)
            out += self._parse_pipe(inp, should_skip)
        return out

    def _parse_pipe(self, inp: bytes, skip: bool) -> bytes:
        out = self._parse_cmd(inp, skip)
        while self._peek() == "|":
            self.pos += 1
            out = self._parse_cmd(out, skip)
        return out

    def _expand_word(self, val: str, quoted: bool) -> list[str]:
        val = val.replace("$?", str(self.rc))
        val = re.sub(
            r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)",
            lambda m: self.env.get(m.group(1) or m.group(2) or "", ""),
            val,
        )
        if not quoted and any(ch in val for ch in ("*", "?", "[")):
            candidates = sorted(set(self.cam.fs.keys()) | set(self.cam.dirs))
            matches = [p for p in candidates if fnmatch.fnmatchcase(p, val)]
            if matches:
                return matches
        return [val]

    def _parse_cmd(self, inp: bytes, skip: bool) -> bytes:
        raw_args: list[tuple[str, bool]] = []
        sub_out: bytes | None = None
        is_subshell = False
        redir: tuple[str, str] | None = None

        if self._peek() == "(":
            is_subshell = True
            self.pos += 1
            saved_env = dict(self.env)
            try:
                sub_out = self._parse_list(inp, skip)
            except _SubshellExit as exc:
                self.rc = exc.code
                sub_out = b""
                while self.pos < len(self.tokens) and self._peek() != ")":
                    if self._peek() == "(":
                        depth = 1
                        self.pos += 1
                        while self.pos < len(self.tokens) and depth > 0:
                            if self._peek() == "(":
                                depth += 1
                            elif self._peek() == ")":
                                depth -= 1
                            self.pos += 1
                    else:
                        self.pos += 1
            finally:
                self.env = saved_env
            if self._peek() != ")":
                raise AssertionError("Expected closing ')'")
            self.pos += 1

        while self.pos < len(self.tokens) and self._peek() not in (";", "&", "&&", "||", "|", ")"):
            op = self._peek()
            if op in (">", ">>", ">&", "<"):
                self.pos += 1
                fd = "1"
                if raw_args and not raw_args[-1][1] and raw_args[-1][0].isdigit():
                    fd = raw_args.pop()[0]
                tgt_val, tgt_q = self.tokens[self.pos]
                self.pos += 1
                if not skip:
                    expanded_tgt = self._expand_word(tgt_val, tgt_q)[0]
                    if op in (">", ">>") and fd == "1":
                        redir = (op, expanded_tgt)
            else:
                raw_args.append(self.tokens[self.pos])
                self.pos += 1

        if skip:
            return b""

        if is_subshell:
            out = sub_out or b""
        else:
            args: list[str] = []
            for val, quoted in raw_args:
                args.extend(self._expand_word(val, quoted))
            if not args:
                return b""
            # Handle VAR=value assignment without command
            if (
                len(args) == 1
                and "=" in args[0]
                and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", args[0])
            ):
                k, v = args[0].split("=", 1)
                self.env[k] = v
                self.rc = 0
                return b""
            out = self._exec_builtin_or_applet(args, inp)

        if redir is not None:
            op, target_path = redir
            if target_path == "/dev/null":
                return b""
            parent = target_path.rsplit("/", 1)[0] or "/"
            if parent not in self.cam.dirs:
                self.rc = 1
                return b""
            prev = self.cam.fs.get(target_path, b"") if op == ">>" else b""
            self.cam.fs[target_path] = prev + out
            self.t += self.cam.jittered(self.cam.flash_cost(target_path, len(out)))
            return b""
        return out

    def _exec_builtin_or_applet(self, args: list[str], inp: bytes) -> bytes:
        c = self.cam
        fs = c.fs
        via_busybox = args[0] == "busybox"
        if via_busybox:
            args = args[1:]
        name = args[0]

        if (
            c.strict_busybox_only
            and not via_busybox
            and name in ("cat", "chmod", "mv", "rm", "md5sum")
        ):
            self.rc = 127
            return f"sh: {name}: not found\n".encode("utf-8")

        if name == "exit":
            code = int(args[1]) if len(args) > 1 else self.rc
            raise _SubshellExit(code)

        if name == "exec":
            self.rc = 0
            return b""

        if name not in ("echo", "printf", "true", "false", ":"):
            self.t += c.jittered(c.profile["cmd"])
        self.rc = 0

        def add_cpu(nbytes: int) -> None:
            self.t += c.jittered(nbytes / c.profile["cpu"])

        pos_args = [x for x in args[1:] if not x.startswith("-")]

        if name in ("true", ":"):
            return b""
        if name == "false":
            self.rc = 1
            return b""
        if name in ("test", "["):
            expr = list(args[1:])
            if name == "[" and expr and expr[-1] == "]":
                expr = expr[:-1]
            neg = False
            while expr and expr[0] == "!":
                neg = not neg
                expr = expr[1:]
            ok = False
            if len(expr) == 1:
                ok = bool(expr[0])
            elif len(expr) == 2:
                op, val = expr
                if op == "-e":
                    ok = val in fs or val in c.dirs
                elif op == "-f":
                    ok = val in fs
                elif op == "-d":
                    ok = val in c.dirs
                elif op == "-s":
                    ok = len(fs.get(val, b"")) > 0
                elif op == "-n":
                    ok = len(val) > 0
                elif op == "-z":
                    ok = len(val) == 0
                else:
                    raise NotImplementedError(f"Unsupported test unary op: {expr!r}")
            elif len(expr) == 3:
                lhs, op, rhs = expr
                if op == "=":
                    ok = lhs == rhs
                elif op == "!=":
                    ok = lhs != rhs
                elif op == "-eq":
                    ok = int(lhs) == int(rhs)
                elif op == "-ne":
                    ok = int(lhs) != int(rhs)
                else:
                    raise NotImplementedError(f"Unsupported test binary op: {expr!r}")
            else:
                raise NotImplementedError(f"Unsupported test expression: {expr!r}")
            if neg:
                ok = not ok
            self.rc = 0 if ok else 1
            return b""
        if name == "echo":
            return (" ".join(args[1:]) + "\n").encode("utf-8")
        if name == "printf":
            if len(args) >= 3 and args[1] == "%s":
                return args[2].encode("utf-8")
            fmt = args[1] if len(args) > 1 else ""
            return fmt.encode("utf-8").decode("unicode_escape").encode("latin1")
        if name == "base64":
            add_cpu(len(inp))
            return base64.b64decode(inp)
        if name == "rm":
            force = any(f in args[1:] for f in ("-f", "-rf", "-fr"))
            recursive = any(f in args[1:] for f in ("-rf", "-fr", "-r"))
            for p in pos_args:
                targets = [
                    q for q in list(fs.keys()) if q == p or (recursive and q.startswith(p + "/"))
                ]
                if not targets and not force:
                    self.rc = 1
                for q in targets:
                    fs.pop(q, None)
                    c.mode.pop(q, None)
                    self.t += c.flash_cost(q, 0)
            return b""
        if name == "mkdir":
            for p in pos_args:
                cur = p
                while cur:
                    c.dirs.add(cur)
                    cur = cur.rsplit("/", 1)[0]
                c.dirs.add("/")
            return b""
        if name == "mount":
            if len(args) > 1:
                c.mounts.add(args[-1])
                return b""
            return "".join(f"none {m} tmpfs rw 0 0\n" for m in sorted(c.mounts)).encode("utf-8")
        if name == "grep":
            src = fs.get(pos_args[1], b"") if len(pos_args) > 1 else inp
            hits = [
                ln
                for ln in src.decode("utf-8", "replace").splitlines()
                if re.search(pos_args[0], ln)
            ]
            self.rc = 0 if hits else 1
            return b"" if "-q" in args else "".join(ln + "\n" for ln in hits).encode("utf-8")
        if name == "cat":
            out_buf = bytearray()
            for p in pos_args:
                if p in fs:
                    out_buf.extend(fs[p])
                else:
                    self.rc = 1
            add_cpu(len(out_buf))
            return bytes(out_buf)
        if name == "md5sum":
            lines: list[str] = []
            for p in pos_args:
                if p in fs:
                    add_cpu(len(fs[p]))
                    digest = (
                        "0" * 32
                        if c.corrupt_md5_output
                        else hashlib.md5(fs[p]).hexdigest()
                    )
                    lines.append(f"{digest}  {p}\n")
                else:
                    self.rc = 1
            return "".join(lines).encode("utf-8")
        if name == "chmod":
            if len(pos_args) < 2 or not _VALID_CHMOD_RE.match(pos_args[0]) or c.fail_chmod:
                self.rc = 1
                return b"chmod: failed\n"
            mode_str = pos_args[0]
            for p in pos_args[1:]:
                if p not in fs:
                    self.rc = 1
                else:
                    c.mode[p] = mode_str
                    self.t += c.flash_cost(p, 0)
            return b""
        if name == "mv":
            if len(pos_args) < 2 or c.fail_mv:
                self.rc = 1
                return b"mv: failed\n"
            src, dst = pos_args[0], pos_args[1]
            dst_parent = dst.rsplit("/", 1)[0] or "/"
            if src not in fs or dst_parent not in c.dirs:
                self.rc = 1
                return b"mv: cannot rename\n"
            data = fs.pop(src)
            fs[dst] = data
            if src in c.mode:
                c.mode[dst] = c.mode.pop(src)
            else:
                c.mode.pop(dst, None)
            same_flash_root = src.split("/", 2)[:2] == dst.split("/", 2)[:2]
            self.t += c.flash_cost(dst, 0 if same_flash_root else len(data))
            return b""
        if name == "sync":
            return b""
        if name == "taskset":
            return self._exec_builtin_or_applet(args[2:], inp)
        if name == "insmod":
            ko_path = pos_args[0]
            mod_name = ko_path.rsplit("/", 1)[1][:-3]
            if ko_path not in fs:
                self.rc = 1
                return b"insmod: not found\n"
            fs["/proc/modules"] += f"{mod_name} 1 0 - Live\n".encode("utf-8")
            return b""
        if name == "/tmp_bt/mlv2_guard":
            if name not in fs:
                self.rc = 127
                return b"sh: mlv2_guard: not found\n"
            self.t += 0.05
            return f"STATE hooks={c.hooks}\nMLV2_RESULT=0\n".encode("utf-8")
        raise NotImplementedError(f"Unsupported simulated command: {args!r}")


class SimulatedCamera:
    def __init__(
        self,
        clock: SimClock,
        prof: str = "nominal",
        tmmc: str = "present",
        mounted: bool = True,
        fc_paths: tuple[str, ...] | str = ("/version.txt",),
        jitter: float = 0.0,
        seed: int = 0,
        faults: list[dict] | None = None,
        hooks: str = "stock",
        size_limit: int | None = None,
        exec_base_override: float | None = None,
        cmd_override: float | None = None,
        delete_out_mode: str = "ok",
        append_out_on_exec: bool = False,
        stream_out_partials: bool = False,
        skip_first_dlopen: bool = False,
        truncate_out_on_skipped_dlopen: bool = False,
        fail_chmod: bool = False,
        fail_mv: bool = False,
        strict_busybox_only: bool = False,
        reject_binary_abp: bool = False,
        corrupt_md5_output: bool = False,
        fail_mount_cmd: bool = False,
        firmware_version: str = "39119_08.2026013101",
    ) -> None:
        self.clock = clock
        self.profile = dict(PROFILES[prof])
        if exec_base_override is not None:
            self.profile["exec_base"] = exec_base_override
        if cmd_override is not None:
            self.profile["cmd"] = cmd_override
        self.rng = random.Random(seed)
        self.jitter = jitter
        self.fs: dict[str, bytes] = {
            "/version.txt": f"{firmware_version}\n".encode("ascii"),
            "/proc/modules": b"",
        }
        self.mode: dict[str, str] = {}
        self.dirs: set[str] = {"/", "/tmp", "/tmp/jiritsu", "/etc", "/setting"}
        self.tmmc = tmmc
        self.jiritsu_mounted = mounted
        if tmmc == "present" and mounted:
            self.fs["/tmp/jiritsu/tmmc.jit"] = b"J" * 4096
        self.fc_paths = fc_paths
        self.mounts: set[str] = {"/tmp/jiritsu"} if mounted else set()
        self.pending: list[tuple[float, object]] = []
        self.selected_path: str | None = None
        self.hooks = hooks
        self.faults = [dict(f) for f in (faults or [])]
        self.dead = False
        self.size_limit = size_limit
        self.delete_out_mode = delete_out_mode  # "ok" | "error" | "noop"
        self.append_out_on_exec = append_out_on_exec
        self.stream_out_partials = stream_out_partials
        self.skip_first_dlopen = skip_first_dlopen
        self.truncate_out_on_skipped_dlopen = truncate_out_on_skipped_dlopen
        self._dlopen_skipped = False
        self.fail_chmod = fail_chmod
        self.fail_mv = fail_mv
        self.strict_busybox_only = strict_busybox_only
        self.reject_binary_abp = reject_binary_abp
        self.corrupt_md5_output = corrupt_md5_output
        self.fail_mount_cmd = fail_mount_cmd
        self._partial_out_stage: dict[str, int] = {}
        self.libjit_write_sizes: list[int] = []
        self.stats: dict[str, int] = dict(
            packets=0,
            transfers=0,
            out_bytes=0,
            in_bytes=0,
            shell=0,
            flash_bytes=0,
            flash_ops=0,
            poll=0,
            reconnects=0,
            big_jir=0,
            mount_probes=0,
            mount_cmds=0,
            tmmc_reads=0,
            run_sh_writes=0,
            max_abp_files=0,
            max_abp_bytes=0,
            abp_rejects=0,
        )
        self.scripts: list[str] = []

    def jittered(self, val: float) -> float:
        if not self.jitter:
            return val
        return val * (1.0 + self.rng.uniform(-self.jitter, self.jitter))

    def tick(self) -> None:
        now = self.clock.now()
        due = [ev for ev in self.pending if ev[0] <= now]
        if due:
            self.pending = [ev for ev in self.pending if ev[0] > now]
            for _, fn in sorted(due, key=lambda ev: ev[0]):
                fn()  # type: ignore[operator]

    def flash_cost(self, path: str, nbytes: int) -> float:
        if path.startswith(FLASH_PREFIXES):
            self.stats["flash_ops"] += 1
            self.stats["flash_bytes"] += nbytes
            return self.profile["flash_op"] + nbytes / self.profile["flash_bw"]
        return 0.0

    def pop_fault(self, kind: str, size: int = 0) -> dict | None:
        for f in self.faults:
            if (
                f["kind"] == kind
                and not f.get("done")
                and self.stats["packets"] >= f["at"]
                and size >= f.get("min", 0)
            ):
                f["done"] = True
                return f
        return None

    def _slice_partial_out(self, raw: bytes) -> bytes:
        """Simulate partial flush of out.txt across consecutive polls."""
        if not self.stream_out_partials or not raw:
            return raw
        text = raw.decode("utf-8", "replace")
        m = re.search(r"__CAM_B_[0-9a-f]+__", text)
        if not m:
            return raw
        key = m.group(0)
        stage = self._partial_out_stage.get(key, 0)
        e_match = re.search(r"__CAM_E_[0-9a-f]+__:", text)
        if e_match is None:
            return raw
        e_pos = e_match.start()
        e_end = e_match.end()
        # Walk through 4 partial-write boundaries before revealing the trailing newline:
        # 0: begin_mark without newline, 1: up to done_mark, 2: done_mark without code,
        # 3: done_mark + code without trailing newline, >=4: complete raw bytes.
        self._partial_out_stage[key] = stage + 1
        if stage == 0:
            return text[: m.end()].encode("utf-8")
        if stage == 1:
            return text[:e_pos].encode("utf-8")
        if stage == 2:
            return text[:e_end].encode("utf-8")
        if stage == 3:
            return text.rstrip("\n").encode("utf-8")
        return raw

    def handle_packet(self, pfunc: int, body: bytes) -> tuple[int, bytes, float]:
        if pfunc == 0x40:
            magic, cmd = struct.unpack_from("<HH", body)
            arg = body[4:]
            assert magic == 0x1001
            ok = struct.pack("<I", 0)
            if cmd == 0x400D:
                return 0, ok, 0.0
            if cmd == 0x4002:
                self.stats["mount_cmds"] += 1
                if self.fail_mount_cmd:
                    return 0, struct.pack("<I", 0x10000005), 0.05
                self.jiritsu_mounted = True
                self.mounts.add("/tmp/jiritsu")
                if self.tmmc == "present":
                    self.fs["/tmp/jiritsu/tmmc.jit"] = b"J" * 4096
                return 0, ok, 0.05
            if cmd == 15:
                self.selected_path = arg[1:-1].decode("utf-8")
                return 0, ok, 0.0
            if cmd == 17:
                sel = self.selected_path or ""
                if sel == "/tmp/jiritsu/tmmc.jit":
                    self.stats["tmmc_reads"] += 1
                if not self.jiritsu_mounted:
                    return 0, struct.pack("<I", 0x10000005), 0.0
                if sel == "/tmp/jiritsu/out.txt":
                    self.stats["poll"] += 1
                    if sel in self.fs:
                        return 0, ok + self._slice_partial_out(self.fs[sel]), 0.0
                if sel in self.fs:
                    return 0, ok + self.fs[sel], 0.0
                return 0, struct.pack("<I", 0x10000006), 0.0
            if cmd == 18:
                sel = self.selected_path or ""
                if not self.jiritsu_mounted:
                    return 0, struct.pack("<I", 0x10000005), 0.0
                if sel == "/tmp/jiritsu/out.txt":
                    if self.delete_out_mode == "error":
                        return 0, struct.pack("<I", 0x10000001), 0.0
                    if self.delete_out_mode == "noop":
                        return 0, ok, 0.0
                self.fs.pop(sel, None)
                self.mode.pop(sel, None)
                return 0, ok, self.profile["flash_op"]
            if cmd == 16:
                sel = self.selected_path or ""
                if sel == "/tmp/jiritsu/run.sh":
                    self.stats["run_sh_writes"] += 1
                if not self.jiritsu_mounted:
                    return 0, struct.pack("<I", 0x10000005), 0.0
                data = arg[3:]
                assert sel.startswith("/tmp/jiritsu/")
                if sel == "/tmp/jiritsu/.mnt_probe":
                    self.stats["mount_probes"] += 1
                if (
                    self.reject_binary_abp
                    and sel.startswith("/tmp/jiritsu/_abp_")
                    and any(b >= 0x80 or b == 0x00 for b in data)
                ):
                    self.stats["abp_rejects"] += 1
                    return 0, struct.pack("<I", 0x10000001), 0.0
                self.stats["big_jir"] = max(self.stats["big_jir"], len(data))
                if self.size_limit is not None and len(data) > self.size_limit:
                    return 0, struct.pack("<I", 0x10000001), 0.0
                if self.pop_fault("partial", len(data)) is not None:
                    data = data[: len(data) // 2]
                self.fs[sel] = bytes(data)
                if sel.startswith("/tmp/jiritsu/_abp_"):
                    abp_entries = [
                        v for k, v in self.fs.items() if k.startswith("/tmp/jiritsu/_abp_")
                    ]
                    self.stats["max_abp_files"] = max(
                        self.stats["max_abp_files"], len(abp_entries)
                    )
                    self.stats["max_abp_bytes"] = max(
                        self.stats["max_abp_bytes"], sum(len(v) for v in abp_entries)
                    )
                cost = self.flash_cost(sel, len(data))
                if sel.endswith("/libJit.so"):
                    self.libjit_write_sizes.append(len(data))
                    if self.skip_first_dlopen and not self._dlopen_skipped:
                        self._dlopen_skipped = True
                        if self.truncate_out_on_skipped_dlopen:
                            self.fs["/tmp/jiritsu/out.txt"] = b""
                    else:
                        self._execute_run_sh()
                return 0, ok, cost

        if pfunc == 0xFF01:
            cmd, fn_len = struct.unpack_from("<HH", body)
            fn = body[4 : 4 + fn_len].rstrip(b"\0").decode("latin1")
            data = body[4 + fn_len :]
            if self.fc_paths != "all" and fn not in self.fc_paths:
                return 128, b"", 0.0
            if cmd == 2:
                return (1, self.fs[fn], 0.0) if fn in self.fs else (130, b"", 0.0)
            if cmd == 1:
                self.fs[fn] = bytes(data)
                return 1, b"", self.flash_cost(fn, len(data))

        raise AssertionError(f"Unexpected Senser packet pFunc={pfunc:#x}")

    def _execute_run_sh(self) -> None:
        script = self.fs["/tmp/jiritsu/run.sh"].decode("utf-8")
        self.stats["shell"] += 1
        self.scripts.append(script)
        t0 = self.clock.now()
        shell = SimShell(self)
        out_path = "/tmp/jiritsu/out.txt"
        if not self.append_out_on_exec:
            self.pending.append(
                (
                    t0 + self.jittered(self.profile["exec_base"]) * 0.5,
                    lambda: self.fs.__setitem__(out_path, b""),
                )
            )
        shell.t = self.jittered(self.profile["exec_base"])
        lines = script.split("\n", 1)[1] if "\n" in script else ""

        def _emit(chunk: bytes, rel_t: float) -> None:
            self.pending.append(
                (
                    t0 + rel_t,
                    lambda: self.fs.__setitem__(out_path, self.fs.get(out_path, b"") + chunk),
                )
            )

        shell.run_script(lines, _emit)


class SimUsbDriver:
    def __init__(self, camera: SimulatedCamera) -> None:
        self.cam = camera
        self.queue: list[bytes] = []
        self.timed_out = False

    def reset(self) -> None:
        pass

    def getId(self) -> tuple[int, int]:
        return 0x054C, 0x0336

    def _transfer(self, nbytes: int) -> None:
        self.cam.stats["transfers"] += 1
        self.cam.clock.advance(
            self.cam.jittered(self.cam.profile["lat"] + nbytes / self.cam.profile["bw"])
        )
        self.cam.tick()
        if self.cam.dead:
            raise GenericUsbException("USB link dead")

    def write(self, data: bytes, ep: int = 0) -> None:
        c = self.cam
        self._transfer(len(data))
        c.stats["packets"] += 1
        c.stats["out_bytes"] += len(data)
        self.queue = []
        if c.pop_fault("dead") is not None:
            c.dead = True
            raise GenericUsbException("USB disconnect")
        if c.pop_fault("lost_req") is not None:
            c.clock.advance(5.0)
            raise GenericUsbException("USB request timeout")

        hdr = SENSER_HDR.unpack(data[: SENSER_HDR.size])
        assert hdr.size == len(data) - SENSER_HDR.size
        body = data[SENSER_HDR.size :]
        is_trigger = (
            hdr.pFunc == 0x40
            and body[2:4] == b"\x10\x00"
            and (c.selected_path or "").endswith("libJit.so")
        )
        resp, out, cost = c.handle_packet(hdr.pFunc, body)
        c.clock.advance(c.jittered(cost))
        c.tick()
        self.queue = [
            SENSER_HDR.pack(
                size=len(out),
                pFunc=hdr.pFunc,
                sequence=hdr.sequence,
                version=0,
                miconType=0,
                offsetType=0,
                response=resp,
            )
        ]
        if out:
            self.queue.append(out)
        if is_trigger and c.pop_fault("lost_resp") is not None:
            self.queue = []
            c.clock.advance(5.0)
            self.timed_out = True

    def read(self, length: int, ep: int = 0, timeout: int | None = None) -> bytes:
        self._transfer(0)
        if self.timed_out:
            self.timed_out = False
            raise GenericUsbException("USB response timeout")
        if not self.queue:
            return b""
        head = self.queue[0]
        chunk, rest = head[:length], head[length:]
        if rest:
            self.queue[0] = rest
        else:
            self.queue.pop(0)
        self.cam.stats["in_bytes"] += len(chunk)
        self.cam.clock.advance(len(chunk) / self.cam.profile["bw"])
        return chunk


class _DummyAuth:
    def stop(self) -> None:
        pass


@contextlib.contextmanager
def simulated_session(
    cam_mod=cam,
    reconnect_ok: bool = True,
    initial_fs: dict[str, bytes] | None = None,
    **cam_kwargs,
):
    clock = SimClock()
    camera = SimulatedCamera(clock, **cam_kwargs)
    if initial_fs:
        camera.fs.update(initial_fs)

    saved = (time.sleep, time.time, time.monotonic, jiritsu_lib.connect_hardened)
    time.sleep = clock.user_sleep
    time.time = clock.now
    time.monotonic = clock.now
    first = [True]

    def _connect_hardened(**_kw):
        if not first[0]:
            if not reconnect_ok:
                return None
            camera.stats["reconnects"] += 1
            clock.advance(camera.jittered(camera.profile["reconn"]))
        first[0] = False
        camera.dead = False
        return jiritsu_lib.Jiritsu(_DummyAuth(), SonySenserDevice(SimUsbDriver(camera)))

    jiritsu_lib.connect_hardened = _connect_hardened
    cam_mod._conn = None
    if hasattr(cam_mod, "_mounted_conn"):
        cam_mod._mounted_conn = None
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            yield clock, camera
    finally:
        time.sleep, time.time, time.monotonic, jiritsu_lib.connect_hardened = saved
        cam_mod._conn = None
        if hasattr(cam_mod, "_mounted_conn"):
            cam_mod._mounted_conn = None


def _visible_fs(camera: SimulatedCamera) -> dict[str, bytes]:
    return {k: v for k, v in camera.fs.items() if not k.startswith("/tmp/jiritsu/")}


def _leftover_temp_files(camera: SimulatedCamera) -> list[str]:
    allowed_jiritsu = {"tmmc.jit", "run.sh", "libJit.so", "out.txt"}
    bad: list[str] = []
    for path in camera.fs:
        if path.endswith(".abtmp"):
            bad.append(path)
        elif path.startswith("/tmp/jiritsu/"):
            base = path.rsplit("/", 1)[1]
            if base not in allowed_jiritsu:
                bad.append(path)
    for path in camera.mode:
        if path.endswith(".abtmp") or path.startswith("/tmp/jiritsu/_abp_"):
            bad.append(f"mode:{path}")
    return sorted(bad)


def load_baseline_modules(tmpdir: str, base_rev: str = "b3fcd71"):
    """Load real base commit b3fcd71 vendor/cam.py and fw203_deployer.py from git."""
    base_cam_src = subprocess.check_output(
        ["git", "show", f"{base_rev}:vendor/cam.py"], cwd=str(REPO_ROOT)
    )
    base_dep_src = subprocess.check_output(
        ["git", "show", f"{base_rev}:fw203_deployer.py"], cwd=str(REPO_ROOT)
    )
    root = Path(tmpdir)
    vendor = root / "vendor"
    vendor.mkdir(parents=True, exist_ok=True)
    # Symlink payload & vendor runtime assets read-only so resource_dir() resolves payloads.
    os.symlink(REPO_ROOT / "payload", root / "payload")
    os.symlink(VENDOR_DIR / "payload", vendor / "payload")
    os.symlink(VENDOR_DIR / "pmca", vendor / "pmca")
    os.symlink(VENDOR_DIR / "camdata.py", vendor / "camdata.py")

    cam_path = vendor / "cam.py"
    dep_path = root / "fw203_deployer.py"
    cam_path.write_bytes(base_cam_src)
    dep_path.write_bytes(base_dep_src)

    cam_spec = importlib.util.spec_from_file_location("_baseline_cam", cam_path)
    assert cam_spec and cam_spec.loader
    base_cam = importlib.util.module_from_spec(cam_spec)
    cam_spec.loader.exec_module(base_cam)

    dep_spec = importlib.util.spec_from_file_location("_baseline_fw203_deployer", dep_path)
    assert dep_spec and dep_spec.loader
    base_dep = importlib.util.module_from_spec(dep_spec)
    # Ensure baseline fw203_deployer binds to baseline cam module during CamTransport.__init__
    orig_cam = sys.modules.get("cam")
    sys.modules["cam"] = base_cam
    try:
        dep_spec.loader.exec_module(base_dep)
    finally:
        if orig_cam is not None:
            sys.modules["cam"] = orig_cam

    orig_init = base_dep.CamTransport.__init__

    def _bound_init(self) -> None:
        orig_mod = sys.modules.get("cam")
        sys.modules["cam"] = base_cam
        try:
            orig_init(self)
        finally:
            if orig_mod is not None:
                sys.modules["cam"] = orig_mod

    base_dep.CamTransport.__init__ = _bound_init  # type: ignore[method-assign]
    return base_cam, base_dep


class DeployTransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.base_cam, cls.base_dep = load_baseline_modules(cls._tmp.name)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_real_usb_is_hard_blocked(self) -> None:
        import usb.core  # type: ignore

        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            usb.core.find(idVendor=0x054C)

        status = fw203_deployer.check_camera_usb()
        self.assertFalse(status["connected"])
        self.assertFalse(status["ready"])
        self.assertIn("REAL USB BLOCKED", status["mode"])

    def test_equivalence_against_baseline_b3fcd71(self) -> None:
        for op, kw in (
            ("install_ram", dict(hooks="stock")),
            ("install_ram", dict(hooks="active")),
            ("install_autoboot", {}),
        ):
            with self.subTest(op=op, kw=kw):
                with simulated_session(cam_mod=self.base_cam, **kw) as (_, base_c):
                    base_msg = getattr(self.base_dep.FW203Deployer(), op)()
                with simulated_session(cam_mod=cam, **kw) as (_, new_c):
                    new_msg = getattr(fw203_deployer.FW203Deployer(), op)()

                self.assertEqual(new_msg, base_msg)
                self.assertEqual(_visible_fs(new_c), _visible_fs(base_c))
                self.assertEqual(new_c.mode, base_c.mode)
                self.assertEqual(_leftover_temp_files(new_c), [])
                self.assertLessEqual(new_c.stats["big_jir"], 4096)

        # Also verify restore_stock equivalence after install_autoboot
        with simulated_session(cam_mod=self.base_cam) as (_, base_c):
            self.base_dep.FW203Deployer().install_autoboot()
            base_restore_msg = self.base_dep.FW203Deployer().restore_stock()
        with simulated_session(cam_mod=cam) as (_, new_c):
            fw203_deployer.FW203Deployer().install_autoboot()
            new_restore_msg = fw203_deployer.FW203Deployer().restore_stock()

        self.assertEqual(new_restore_msg, base_restore_msg)
        self.assertEqual(_visible_fs(new_c), _visible_fs(base_c))
        self.assertNotIn("/etc/ld.so.preload", new_c.fs)
        self.assertFalse(any(p.startswith("/setting/a7c_boot") for p in new_c.fs))
        self.assertEqual(_leftover_temp_files(new_c), [])

    def test_fast_nominal_slow_profiles(self) -> None:
        payload_dir = REPO_ROOT / "payload"
        expected_cine = (payload_dir / "CineA7C_v3.mod").read_bytes()
        for prof in ("fast", "nominal", "slow"):
            with self.subTest(profile=prof):
                with simulated_session(prof=prof, jitter=0.1, seed=42) as (clk_ram, c_ram):
                    t0 = clk_ram.now()
                    fw203_deployer.FW203Deployer().install_ram()
                    ram_elapsed = clk_ram.now() - t0
                self.assertEqual(c_ram.fs["/tmp_bt/mods/CineA7C_v3.mod"], expected_cine)
                self.assertEqual(c_ram.mode.get("/tmp_bt/mlv2_guard"), "700")
                self.assertEqual(_leftover_temp_files(c_ram), [])
                self.assertGreater(ram_elapsed, 0.0)

                with simulated_session(prof=prof, jitter=0.1, seed=42) as (clk_ab, c_ab):
                    t0 = clk_ab.now()
                    fw203_deployer.FW203Deployer().install_autoboot()
                    ab_elapsed = clk_ab.now() - t0
                self.assertEqual(
                    c_ab.fs["/setting/a7c_boot/sd/mods/CineA7C_v3.mod"], expected_cine
                )
                self.assertEqual(
                    c_ab.fs["/etc/ld.so.preload"], b"/setting/a7c_boot/a7c_preload.so\n"
                )
                self.assertEqual(c_ab.mode.get("/etc/ld.so.preload"), "644")
                self.assertEqual(c_ab.mode.get("/setting/a7c_boot/a7c_bootd.elf"), "755")
                self.assertEqual(_leftover_temp_files(c_ab), [])
                self.assertLessEqual(c_ab.stats["big_jir"], 4096)
                self.assertGreater(ab_elapsed, 0.0)

    def test_empty_file_direct_write_file_and_failure_cleanup(self) -> None:
        with simulated_session(mounted=False) as (_, c):
            dep = fw203_deployer.FW203Deployer()
            dep._ensure_tmp_bt()

            # Direct CamTransport.write_file on unmounted start + binary edge bytes + >4KB size
            blob = bytes(range(256)) * 37 + b"'single-quoted'\n\x00tail"
            dep.tr.write_file("/tmp_bt/direct_raw.bin", blob)
            self.assertEqual(c.fs["/tmp_bt/direct_raw.bin"], blob)

            dep.tr.write_file("/tmp_bt/direct_text.txt", b"hello camera\nline 2\n")
            self.assertEqual(dep.tr.read_file("/tmp_bt/direct_text.txt"), b"hello camera\nline 2\n")

            # Empty file b"" via both CamTransport.write_file and FW203Deployer._write_checked
            dep.tr.write_file("/tmp_bt/empty_direct.bin", b"")
            dep._write_checked("/tmp_bt/empty_checked.bin", b"", mode="600")
            self.assertEqual(c.fs["/tmp_bt/empty_direct.bin"], b"")
            self.assertEqual(c.fs["/tmp_bt/empty_checked.bin"], b"")
            self.assertEqual(c.mode.get("/tmp_bt/empty_checked.bin"), "600")

            # Path containing spaces (verifies shlex.quote + md5sum line extraction)
            dep._write_checked("/tmp_bt/file with spaces.bin", b"spaced-payload", mode="644")
            self.assertEqual(c.fs["/tmp_bt/file with spaces.bin"], b"spaced-payload")
            self.assertEqual(c.mode.get("/tmp_bt/file with spaces.bin"), "644")

            # Invalid path / mode rejected before touching USB
            with self.assertRaises(ValueError):
                dep.tr.stage_and_install_file("relative/path.bin", b"x")
            with self.assertRaises(ValueError):
                dep.tr.stage_and_install_file("/tmp_bt/bad\npath", b"x")
            with self.assertRaises(ValueError):
                dep.tr.stage_and_install_file("/tmp_bt/ok", b"x", mode="755;reboot")

            # Missing destination parent directory -> cat redirect fails, cleans up _abp_*
            with self.assertRaises(RuntimeError):
                dep._write_checked("/missing_parent_dir/out.bin", b"1234" * 1500, mode="644")
            self.assertNotIn("/missing_parent_dir/out.bin", c.fs)
            self.assertEqual(_leftover_temp_files(c), [])

            # chmod failure -> fails cleanly, preserves existing target, cleans up temp files
            c.fs["/tmp_bt/existing.bin"] = b"original-bytes"
            c.mode["/tmp_bt/existing.bin"] = "644"
            c.fail_chmod = True
            try:
                with self.assertRaises(RuntimeError):
                    dep._write_checked("/tmp_bt/existing.bin", b"replacement", mode="755")
            finally:
                c.fail_chmod = False
            self.assertEqual(c.fs["/tmp_bt/existing.bin"], b"original-bytes")
            self.assertEqual(c.mode["/tmp_bt/existing.bin"], "644")
            self.assertEqual(_leftover_temp_files(c), [])

            # mv failure -> fails cleanly, preserves existing target, cleans up temp files
            c.fail_mv = True
            try:
                with self.assertRaises(RuntimeError):
                    dep._write_checked("/tmp_bt/existing.bin", b"replacement2", mode="755")
            finally:
                c.fail_mv = False
            self.assertEqual(c.fs["/tmp_bt/existing.bin"], b"original-bytes")
            self.assertEqual(_leftover_temp_files(c), [])

    def test_sluggish_camera_no_double_launch_and_dlopen_retry(self) -> None:
        # Reference single-launch shell count on nominal camera
        with simulated_session(prof="nominal") as (_, c_ref):
            fw203_deployer.FW203Deployer().install_autoboot()
        ref_fs = _visible_fs(c_ref)
        ref_shells = c_ref.stats["shell"]

        # Sluggish startup: exec_base = 4.5s (> 3.0s retry threshold): zero corruption even if retried
        with simulated_session(prof="slow", exec_base_override=4.5) as (_, c_slug):
            fw203_deployer.FW203Deployer().install_autoboot()
        self.assertEqual(_visible_fs(c_slug), ref_fs)
        self.assertEqual(c_slug.mode, c_ref.mode)
        self.assertEqual(_leftover_temp_files(c_slug), [])

        # Long-running command body after begin_mark: cmd = 1.2s (multi-step script > 3.0s)
        # started=True on begin_mark prevents any second launch!
        with simulated_session(prof="slow", cmd_override=1.2) as (_, c_long):
            fw203_deployer.FW203Deployer().install_autoboot()
        self.assertEqual(_visible_fs(c_long), ref_fs)
        self.assertEqual(c_long.stats["shell"], ref_shells)
        self.assertEqual(_leftover_temp_files(c_long), [])

        # Genuine dlopen cache miss on first deploy_payload(0): retries with pad=4 after 3.0s
        with simulated_session(prof="nominal", skip_first_dlopen=True) as (_, c_skip):
            rc, out = fw203_deployer.CamTransport().run_sh("echo recovered_ok")
        self.assertEqual(rc, 0)
        self.assertEqual(out, "recovered_ok\n")
        self.assertEqual(c_skip.stats["shell"], 1)

    def test_dlopen_retry_when_out_txt_is_empty_zero_bytes(self) -> None:
        # Case 1: out.txt already exists as 0 bytes (delete_file no-op) and attempt 0 dlopen fails to fire
        with simulated_session(
            prof="nominal",
            skip_first_dlopen=True,
            delete_out_mode="noop",
            initial_fs={"/tmp/jiritsu/out.txt": b""},
        ) as (_, c1):
            rc, out = fw203_deployer.CamTransport().run_sh("echo zero_byte_out_recovered")
        self.assertEqual(rc, 0)
        self.assertEqual(out, "zero_byte_out_recovered\n")
        self.assertEqual(c1.stats["shell"], 1)
        self.assertEqual(len(c1.libjit_write_sizes), 2)
        self.assertEqual(c1.libjit_write_sizes[1] - c1.libjit_write_sizes[0], 4)

        # Case 2: delete_file(out.txt) succeeded, but out.txt is created/truncated as b"" while /bin/sh failed to start
        with simulated_session(
            prof="nominal",
            skip_first_dlopen=True,
            truncate_out_on_skipped_dlopen=True,
        ) as (_, c2):
            rc2, out2 = fw203_deployer.CamTransport().run_sh("echo truncated_out_recovered")
        self.assertEqual(rc2, 0)
        self.assertEqual(out2, "truncated_out_recovered\n")
        self.assertEqual(c2.stats["shell"], 1)
        self.assertEqual(len(c2.libjit_write_sizes), 2)
        self.assertEqual(c2.libjit_write_sizes[1] - c2.libjit_write_sizes[0], 4)

    def test_run_sh_write_failure_resets_cached_mount_and_retries_once(self) -> None:
        # Warm connection so _mounted_conn is cached, then unmount /tmp/jiritsu behind cam.py's back
        with simulated_session(prof="nominal") as (_, c):
            tr = fw203_deployer.CamTransport()
            rc1, out1 = tr.run_sh("echo warm")
            self.assertEqual(rc1, 0)
            self.assertEqual(out1, "warm\n")
            self.assertIs(cam._mounted_conn, cam._conn)

            # Simulate unexpected /tmp/jiritsu unmount while _mounted_conn remains cached
            c.jiritsu_mounted = False
            c.mounts.discard("/tmp/jiritsu")
            c.fs.pop("/tmp/jiritsu/tmmc.jit", None)
            writes_before = c.stats["run_sh_writes"]
            mounts_before = c.stats["mount_cmds"]

            rc2, out2 = tr.run_sh("echo remounted_ok")
            self.assertEqual(rc2, 0)
            self.assertEqual(out2, "remounted_ok\n")
            # 1 failed write + 1 ensure_mount(0x4002) + 1 retried write
            self.assertEqual(c.stats["mount_cmds"] - mounts_before, 1)
            self.assertEqual(c.stats["run_sh_writes"] - writes_before, 2)
            self.assertIs(cam._mounted_conn, cam._conn)

            # If remount itself fails, write(R_RUN, ...) retries only once and fails cleanly
            c.jiritsu_mounted = False
            c.mounts.discard("/tmp/jiritsu")
            c.fs.pop("/tmp/jiritsu/tmmc.jit", None)
            c.fail_mount_cmd = True
            writes_before_fail = c.stats["run_sh_writes"]
            rc3, _ = tr.run_sh("echo must_fail")
            self.assertEqual(rc3, -1)
            self.assertEqual(c.stats["run_sh_writes"] - writes_before_fail, 2)
            self.assertIsNone(cam._mounted_conn)

    def test_multi_batch_176kb_bounds_jiritsu_occupancy(self) -> None:
        with simulated_session(prof="nominal") as (_, c):
            fw203_deployer.FW203Deployer().install_autoboot()
        # CineA7C_v3.mod is 176,044 B (43 parts -> 16 + 16 + 11 across 3 batches)
        self.assertEqual(c.stats["max_abp_files"], 16)
        self.assertLessEqual(c.stats["max_abp_bytes"], 16 * 4096)
        self.assertEqual(_leftover_temp_files(c), [])

        # Also test direct 210 KB multi-batch payload (53 parts -> 4 batches)
        big_blob = os.urandom(210 * 1024 + 333)
        with simulated_session(prof="nominal") as (_, c_big):
            dep = fw203_deployer.FW203Deployer()
            dep._ensure_tmp_bt()
            dep._write_checked("/tmp_bt/big_payload.bin", big_blob, mode="755")
        self.assertEqual(c_big.fs["/tmp_bt/big_payload.bin"], big_blob)
        self.assertEqual(c_big.mode.get("/tmp_bt/big_payload.bin"), "755")
        self.assertEqual(c_big.stats["max_abp_files"], 16)
        self.assertLessEqual(c_big.stats["max_abp_bytes"], 16 * 4096)
        self.assertEqual(_leftover_temp_files(c_big), [])

    def test_strict_busybox_only_shell(self) -> None:
        with simulated_session(prof="nominal") as (_, c_ref):
            fw203_deployer.FW203Deployer().install_autoboot()
        ref_ab_fs = _visible_fs(c_ref)
        ref_ab_modes = dict(c_ref.mode)

        # Bare cat, chmod, mv, rm, md5sum return exit 127 ("not found")
        with simulated_session(prof="nominal", strict_busybox_only=True) as (_, c_strict_ab):
            tr = fw203_deployer.CamTransport()
            for bare_cmd in (
                "cat /version.txt",
                "chmod 644 /version.txt",
                "mv /version.txt /version.txt",
                "rm -f /nonexistent",
                "md5sum /version.txt",
            ):
                rc_bare, _ = tr.run_sh(bare_cmd)
                self.assertEqual(rc_bare, 127, f"Bare command was not rejected: {bare_cmd}")

            fw203_deployer.FW203Deployer().install_autoboot()
            self.assertEqual(_visible_fs(c_strict_ab), ref_ab_fs)
            self.assertEqual(c_strict_ab.mode, ref_ab_modes)
            self.assertEqual(_leftover_temp_files(c_strict_ab), [])

            fw203_deployer.FW203Deployer().restore_stock()
            self.assertNotIn("/etc/ld.so.preload", c_strict_ab.fs)
            self.assertFalse(any(p.startswith("/setting/a7c_boot") for p in c_strict_ab.fs))

        with simulated_session(prof="nominal", strict_busybox_only=True) as (_, c_strict_ram):
            fw203_deployer.FW203Deployer().install_ram()
            self.assertEqual(_leftover_temp_files(c_strict_ram), [])

    def test_binary_staging_failure_base64_fallback_and_fail_closed(self) -> None:
        with simulated_session(prof="nominal") as (_, c_ref):
            fw203_deployer.FW203Deployer().install_autoboot()
        ref_fs = _visible_fs(c_ref)
        ref_modes = dict(c_ref.mode)

        # Camera rejects binary _abp_* chunks -> automatic Base64 fallback produces byte-identical files & modes
        with simulated_session(
            prof="nominal",
            reject_binary_abp=True,
            strict_busybox_only=True,
        ) as (_, c_fb):
            fw203_deployer.FW203Deployer().install_autoboot()
        self.assertGreater(c_fb.stats["abp_rejects"], 0)
        self.assertEqual(_visible_fs(c_fb), ref_fs)
        self.assertEqual(c_fb.mode, ref_modes)
        self.assertEqual(_leftover_temp_files(c_fb), [])

        # Fail-closed check 1: MD5 mismatch during Base64 fallback MUST raise RuntimeError & leave preload unset
        with simulated_session(
            prof="nominal",
            reject_binary_abp=True,
            corrupt_md5_output=True,
        ) as (_, c_bad_md5):
            with self.assertRaisesRegex(RuntimeError, "MD5 mismatch"):
                fw203_deployer.FW203Deployer().install_autoboot()
        self.assertNotIn("/etc/ld.so.preload", c_bad_md5.fs)
        self.assertEqual(_leftover_temp_files(c_bad_md5), [])

        # Fail-closed check 2: Dead USB connection during raw staging MUST fail closed immediately without Base64 spam
        with simulated_session(
            prof="nominal",
            reconnect_ok=False,
            faults=[dict(kind="dead", at=18, min=0)],
        ) as (_, c_dead):
            with self.assertRaises(RuntimeError):
                fw203_deployer.FW203Deployer().install_autoboot()
        self.assertNotIn("/etc/ld.so.preload", c_dead.fs)

    def test_jiritsu_write_size_cap_5000(self) -> None:
        with simulated_session(prof="nominal", size_limit=5000) as (_, c_ab):
            fw203_deployer.FW203Deployer().install_autoboot()
        self.assertLessEqual(c_ab.stats["big_jir"], 4096)
        self.assertEqual(_leftover_temp_files(c_ab), [])

        with simulated_session(prof="nominal", size_limit=5000) as (_, c_ram):
            fw203_deployer.FW203Deployer().install_ram()
        self.assertLessEqual(c_ram.stats["big_jir"], 4096)
        self.assertEqual(_leftover_temp_files(c_ram), [])

        # Verify below-4KB cap fails loudly with /etc/ld.so.preload untouched & parts cleaned
        with simulated_session(prof="nominal", size_limit=2048) as (_, c_small):
            with self.assertRaises(RuntimeError):
                fw203_deployer.FW203Deployer().install_autoboot()
        self.assertNotIn("/etc/ld.so.preload", c_small.fs)
        self.assertEqual(_leftover_temp_files(c_small), [])

    def test_tmmc_absent_and_mount_cache(self) -> None:
        for op in ("install_ram", "install_autoboot"):
            with self.subTest(op=op):
                with simulated_session(prof="nominal", tmmc="absent") as (_, c):
                    dep = fw203_deployer.FW203Deployer()
                    getattr(dep, op)()
                    # Mount probe ran ONLY ONCE for the entire deploy session!
                    self.assertEqual(c.stats["mount_probes"], 1)
                    self.assertEqual(c.stats["tmmc_reads"], 1)
                    self.assertEqual(_leftover_temp_files(c), [])

                    # Resetting connection clears _mounted_conn and forces fresh verification
                    dep.tr.reset_conn()
                    rc, out = dep.tr.run_sh("echo after_reset")
                    self.assertEqual(rc, 0)
                    self.assertEqual(out, "after_reset\n")
                    self.assertEqual(c.stats["mount_probes"], 2)

    def test_stale_out_txt_and_partial_truncated_out_txt(self) -> None:
        with simulated_session(prof="nominal") as (_, c_clean):
            fw203_deployer.FW203Deployer().install_autoboot()
        clean_fs = _visible_fs(c_clean)

        # Stale out.txt (pre-seeded with legacy __CAM_DONE__0 and old nonce) + delete_file error/noop + append
        stale_seed = {
            "/tmp/jiritsu/out.txt": (
                b"stale_data\n__CAM_DONE__0\n"
                b"__CAM_B_deadbeef0000__\nwrong\n__CAM_E_deadbeef0000__:0\n"
            )
        }
        for del_mode in ("error", "noop"):
            with self.subTest(delete_out_mode=del_mode):
                with simulated_session(
                    prof="nominal",
                    delete_out_mode=del_mode,
                    append_out_on_exec=True,
                    initial_fs=stale_seed,
                ) as (_, c_stale):
                    fw203_deployer.FW203Deployer().install_autoboot()
                self.assertEqual(_visible_fs(c_stale), clean_fs)

        # Partial / truncated out.txt missing newline after multi-digit exit code (127) and body
        with simulated_session(prof="nominal", stream_out_partials=True) as (_, c_stream):
            tr = fw203_deployer.CamTransport()
            rc_err, out_err = tr.run_sh("/tmp_bt/mlv2_guard check /tmp_bt/mlv2.req")
            self.assertEqual(rc_err, 127)
            self.assertIn("not found", out_err)

            rc_no_nl, out_no_nl = tr.run_sh("printf '%s' 'exact_no_newline'")
            self.assertEqual(rc_no_nl, 0)
            self.assertEqual(out_no_nl, "exact_no_newline")

        with simulated_session(prof="nominal", stream_out_partials=True) as (_, c_stream_ab):
            fw203_deployer.FW203Deployer().install_autoboot()
        self.assertEqual(_visible_fs(c_stream_ab), clean_fs)

    def test_fault_injection_zero_silent_corruption(self) -> None:
        for op in ("install_autoboot", "install_ram"):
            with simulated_session(prof="nominal") as (_, clean_cam):
                getattr(fw203_deployer.FW203Deployer(), op)()
            clean_fs = _visible_fs(clean_cam)
            clean_modes = dict(clean_cam.mode)
            total_pkts = clean_cam.stats["packets"]

            for kind in ("dead", "lost_req", "lost_resp", "partial"):
                with self.subTest(op=op, fault=kind):
                    outcomes = {"ok": 0, "abort": 0}
                    for slot in range(16):
                        at_pkt = int(total_pkts * (slot + 0.5) / 16)
                        fault_spec = [
                            dict(
                                kind=kind,
                                at=at_pkt,
                                min=2000 if kind == "partial" else 0,
                            )
                        ]
                        with simulated_session(prof="nominal", faults=fault_spec) as (_, c):
                            err: Exception | None = None
                            try:
                                getattr(fw203_deployer.FW203Deployer(), op)()
                            except Exception as exc:
                                err = exc

                        if err is None:
                            outcomes["ok"] += 1
                            # ZERO silent corruptions allowed!
                            self.assertEqual(
                                _visible_fs(c),
                                clean_fs,
                                f"Silent filesystem corruption on {op} fault={kind} slot={slot}",
                            )
                            self.assertEqual(
                                c.mode,
                                clean_modes,
                                f"Silent mode corruption on {op} fault={kind} slot={slot}",
                            )
                            self.assertEqual(_leftover_temp_files(c), [])
                        else:
                            outcomes["abort"] += 1
                            if op == "install_autoboot":
                                self.assertNotIn(
                                    "/etc/ld.so.preload",
                                    c.fs,
                                    f"/etc/ld.so.preload armed on failed {op} fault={kind} slot={slot}",
                                )

                    if kind == "partial":
                        # Every injected partial-chunk truncation must be caught by MD5 check
                        self.assertGreater(outcomes["abort"], 0)
                    else:
                        # Single transient transport faults with working reconnect should recover
                        self.assertGreater(outcomes["ok"], 0)

        # Permanent mid-deploy USB cable pull (reconnect_ok=False): must raise RuntimeError (not SystemExit)
        # and leave /etc/ld.so.preload untouched.
        with simulated_session(
            prof="nominal",
            reconnect_ok=False,
            faults=[dict(kind="dead", at=25, min=0)],
        ) as (_, c_perm):
            with self.assertRaises(RuntimeError):
                fw203_deployer.FW203Deployer().install_autoboot()
        self.assertNotIn("/etc/ld.so.preload", c_perm.fs)

    def test_wrong_firmware_version_rejected(self) -> None:
        with simulated_session(firmware_version="39119_08.2025010101"):
            with self.assertRaisesRegex(RuntimeError, "Only Sony a7C FW 2.03"):
                fw203_deployer.FW203Deployer().install_ram()


def run_interleaved_benchmarks(seeds: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7), jitter: float = 0.10) -> str:
    """Run interleaved SIMULATED benchmarks comparing git b3fcd71 vs current branch."""
    import statistics

    lines = [
        "SIMULATED Interleaved Benchmark (b3fcd71 baseline vs 10wh/staged-camera-deploy)",
        f"Seeds: {seeds} (jitter=±{int(jitter * 100)}%) — Real USB HARD-BLOCKED",
        "Assumed profile latencies:",
        "  fast:    lat=0.25ms, bw=30MB/s, exec_base=30ms,  cmd=5ms,  flash_op=3ms,  flash_bw=5MB/s,   guard=2s",
        "  nominal: lat=1.00ms, bw=20MB/s, exec_base=100ms, cmd=15ms, flash_op=10ms, flash_bw=1MB/s,   guard=4s",
        "  slow:    lat=5.00ms, bw=2MB/s,  exec_base=400ms, cmd=60ms, flash_op=40ms, flash_bw=200KB/s, guard=8s",
        "",
    ]

    with tempfile.TemporaryDirectory() as tmp:
        base_cam, base_dep = load_baseline_modules(tmp)
        for op in ("install_ram", "install_autoboot", "restore_stock"):
            lines.append(f"=== {op} (SIMULATED) ===")
            for prof in ("fast", "nominal", "slow"):
                base_times: list[float] = []
                new_times: list[float] = []
                base_pkts: list[int] = []
                new_pkts: list[int] = []
                base_shells: list[int] = []
                new_shells: list[int] = []
                base_flash_kb: list[float] = []
                new_flash_kb: list[float] = []

                init_fs = (
                    {"/etc/ld.so.preload": b"/setting/a7c_boot/a7c_preload.so\n", "/setting/a7c_boot/a7c_preload.so": b"x"}
                    if op == "restore_stock"
                    else None
                )

                for idx, seed in enumerate(seeds):
                    def _run_base(s: int = seed) -> None:
                        with simulated_session(
                            cam_mod=base_cam,
                            prof=prof,
                            jitter=jitter,
                            seed=s,
                            initial_fs=init_fs,
                        ) as (clk, c):
                            t0 = clk.now()
                            getattr(base_dep.FW203Deployer(), op)()
                            base_times.append(clk.now() - t0)
                            base_pkts.append(c.stats["packets"])
                            base_shells.append(c.stats["shell"])
                            base_flash_kb.append(c.stats["flash_bytes"] / 1000.0)

                    def _run_new(s: int = seed) -> None:
                        with simulated_session(
                            cam_mod=cam,
                            prof=prof,
                            jitter=jitter,
                            seed=s,
                            initial_fs=init_fs,
                        ) as (clk, c):
                            t0 = clk.now()
                            getattr(fw203_deployer.FW203Deployer(), op)()
                            new_times.append(clk.now() - t0)
                            new_pkts.append(c.stats["packets"])
                            new_shells.append(c.stats["shell"])
                            new_flash_kb.append(c.stats["flash_bytes"] / 1000.0)

                    # Interleave order across seeds (AB, BA, AB, ...)
                    if idx % 2 == 0:
                        _run_base()
                        _run_new()
                    else:
                        _run_new()
                        _run_base()

                b_med = statistics.median(base_times)
                n_med = statistics.median(new_times)
                speedup = b_med / n_med if n_med > 0 else 0.0
                lines.append(
                    f"  {prof:7s} | base: {b_med:6.2f}s [{min(base_times):6.2f}–{max(base_times):6.2f}s] "
                    f"(shells={int(statistics.median(base_shells))}, pkts={int(statistics.median(base_pkts))}, "
                    f"flash={statistics.median(base_flash_kb):.0f}KB) "
                    f"-> branch: {n_med:6.2f}s [{min(new_times):6.2f}–{max(new_times):6.2f}s] "
                    f"(shells={int(statistics.median(new_shells))}, pkts={int(statistics.median(new_pkts))}, "
                    f"flash={statistics.median(new_flash_kb):.0f}KB) "
                    f"| {speedup:.2f}x"
                )
            lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    if "--benchmark" in sys.argv:
        print(run_interleaved_benchmarks())
    else:
        unittest.main()
