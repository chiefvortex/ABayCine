"""
ABayCine — Sony ILCE-7C FW 2.03 (39119_08.2026013101) Deployer
Supports:
  1. RAM Preview (0 bytes written to Flash)
  2. Auto-Boot Install (with zvc_fl4_fw203.ko + CineA7C_v3.mod)
  3. 100% Stock Restore
"""
from __future__ import annotations

import base64
import hashlib
import os
import shlex
import sys
import time
from pathlib import Path
from typing import Callable

FW203_VERSION = "39119_08.2026013101"
SONY_VID = 0x054C
PID_MSC = 0x0D29
PID_SERVICE = 0x0336


def resource_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent


def check_camera_usb() -> dict:
    """Detect Sony ILCE-7C over USB (Mass Storage 0x0D29 or Service Mode 0x0336)."""
    try:
        import usb.core
        dev = usb.core.find(idVendor=SONY_VID, idProduct=PID_MSC)
        if dev is not None:
            return {
                "connected": True,
                "pid": "0x0D29",
                "mode": "Mass Storage",
                "ready": True,
            }
        dev = usb.core.find(idVendor=SONY_VID, idProduct=PID_SERVICE)
        if dev is not None:
            return {
                "connected": True,
                "pid": "0x0336",
                "mode": "Service Mode",
                "ready": True,
            }
        return {"connected": False, "pid": "", "mode": "Disconnected", "ready": False}
    except Exception as exc:
        return {"connected": False, "pid": "", "mode": f"USB Error: {exc}", "ready": False}


STAGE_BYTES = 4096
MAX_BATCH_PARTS = 16
B64_CHUNK_CHARS = 4096
_BAD_MODE_CHARS = frozenset("\x00\r\n\t ;&|<>`$()\"'\\")


class _UsbDisconnectedError(RuntimeError):
    """Raised when the USB session is dead and reconnect failed."""


def _validate_target(remote_path: str, mode: str | None) -> None:
    if (
        not remote_path
        or not remote_path.startswith("/")
        or any(c in remote_path for c in ("\x00", "\r", "\n"))
    ):
        raise ValueError(f"Invalid remote_path: {remote_path!r}")
    if mode is not None and (not mode or any(c in _BAD_MODE_CHARS for c in mode)):
        raise ValueError(f"Invalid file mode: {mode!r}")


def _extract_md5(out: str, remote_path: str) -> str:
    for line in out.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2:
            path_part = parts[1][1:] if parts[1].startswith("*") else parts[1]
            if path_part == remote_path:
                return parts[0]
    return ""


class CamTransport:
    """Thin wrapper over bundled fw203_vendor/cam.py."""

    STAGE_BYTES = STAGE_BYTES
    MAX_BATCH_PARTS = MAX_BATCH_PARTS

    def __init__(self) -> None:
        vendor_dir = resource_dir() / "vendor"
        os.environ["PMCA_ROOT"] = str(vendor_dir)
        if str(vendor_dir) not in sys.path:
            sys.path.insert(0, str(vendor_dir))
        import cam  # type: ignore
        self._cam = cam
        self.reset_conn()
        self._cam.C()

    def reset_conn(self) -> None:
        """Release any stale cached USB handle so replugging works without restarting the app."""
        try:
            old = getattr(self._cam, "_conn", None)
            if old is not None:
                try:
                    old.stop()
                except Exception:
                    pass
        except Exception:
            pass
        try:
            self._cam._conn = None
        except Exception:
            pass
        try:
            if hasattr(self._cam, "_mounted_conn"):
                self._cam._mounted_conn = None
        except Exception:
            pass

    def run_sh(self, cmd: str, timeout: float = 25.0) -> tuple[int, str]:
        try:
            if getattr(self._cam, "_conn", None) is None:
                if not self._cam._reconnect():
                    raise _UsbDisconnectedError("USB reconnect failed before running camera shell command")
            res = self._cam.sh(cmd, timeout=timeout)
        except _UsbDisconnectedError:
            raise
        except Exception:
            if not self._cam._reconnect():
                raise _UsbDisconnectedError("USB reconnect failed while running camera shell command")
            res = self._cam.sh(cmd, timeout=timeout)
        if isinstance(res, tuple):
            return (int(res[0]), str(res[1] or ""))
        return (0, str(res or ""))

    def _write_stage_part(self, part_path: str, chunk: bytes) -> None:
        try:
            if not self._cam.ensure_mount():
                raise RuntimeError("Failed to mount /tmp/jiritsu before staging")
            was_cached = getattr(self._cam, "_mounted_conn", None) is getattr(
                self._cam, "_conn", None
            )
            st, _ = self._cam.write(part_path, chunk)
            if st != 1 and was_cached:
                self._cam._mounted_conn = None
                if self._cam.ensure_mount():
                    st, _ = self._cam.write(part_path, chunk)
        except _UsbDisconnectedError:
            raise
        except Exception:
            if not self._cam._reconnect():
                raise _UsbDisconnectedError(f"USB reconnect failed while staging {part_path}")
            if not self._cam.ensure_mount():
                raise RuntimeError("Failed to mount /tmp/jiritsu after reconnect")
            st, _ = self._cam.write(part_path, chunk)
        if st != 1:
            st_fmt = f"0x{st:08x}" if isinstance(st, int) else str(st)
            raise RuntimeError(f"Jiritsu stage write failed at {part_path} (status={st_fmt})")

    def _cleanup_staged_parts(self, staged_parts: list[str]) -> None:
        conn = getattr(self._cam, "_conn", None)
        if conn is None:
            return
        for part_path in staged_parts:
            try:
                conn.delete_file(part_path)
            except Exception:
                pass

    def _write_file_base64_fallback(
        self, remote_path: str, data: bytes, mode: str | None = None
    ) -> tuple[int, str]:
        _validate_target(remote_path, mode)
        tmp_path = f"{remote_path}.abtmp"
        q_dst = shlex.quote(remote_path)
        q_tmp = shlex.quote(tmp_path)

        rc, out = self.run_sh(f"busybox rm -f /tmp/jiritsu/_abp_* {q_tmp} && : > {q_tmp}")
        if rc != 0:
            return rc, out

        b64 = base64.b64encode(data).decode("ascii")
        for offset in range(0, len(b64), B64_CHUNK_CHARS):
            chunk = b64[offset : offset + B64_CHUNK_CHARS]
            rc, out = self.run_sh(
                f"printf '%s' '{chunk}' | busybox base64 -d >> {q_tmp}",
                timeout=30.0,
            )
            if rc != 0:
                if rc != -3 and getattr(self._cam, "_conn", None) is not None:
                    try:
                        self.run_sh(f"busybox rm -f /tmp/jiritsu/_abp_* {q_tmp}")
                    except Exception:
                        pass
                return rc, out

        fin_steps: list[str] = []
        if mode is not None:
            fin_steps.append(f"busybox chmod {shlex.quote(mode)} {q_tmp}")
        fin_steps.append(f"busybox mv -f {q_tmp} {q_dst}")
        fin_steps.append(f"busybox md5sum {q_dst}")
        fin_chain = " && ".join(fin_steps)
        fin_cmd = f"{fin_chain}; st=$?; busybox rm -f /tmp/jiritsu/_abp_* {q_tmp}; (exit $st)"
        return self.run_sh(fin_cmd, timeout=45.0)

    def _stage_and_install_raw_batches(
        self, remote_path: str, data: bytes, mode: str | None = None
    ) -> tuple[int, str]:
        tmp_path = f"{remote_path}.abtmp"
        q_dst = shlex.quote(remote_path)
        q_tmp = shlex.quote(tmp_path)

        if not data:
            chunks = [b""]
        else:
            chunks = [
                data[offset : offset + self.STAGE_BYTES]
                for offset in range(0, len(data), self.STAGE_BYTES)
            ]
        batches = [
            chunks[i : i + self.MAX_BATCH_PARTS]
            for i in range(0, len(chunks), self.MAX_BATCH_PARTS)
        ]
        total_batches = len(batches)
        last_rc, last_out = 0, ""

        for batch_idx, batch_chunks in enumerate(batches):
            staged_parts: list[str] = []
            try:
                for local_idx, chunk in enumerate(batch_chunks):
                    part_path = f"/tmp/jiritsu/_abp_{local_idx:03d}"
                    self._write_stage_part(part_path, chunk)
                    staged_parts.append(part_path)
            except Exception:
                self._cleanup_staged_parts(staged_parts)
                raise

            first_part = shlex.quote(staged_parts[0])
            parts_arg = " ".join(shlex.quote(p) for p in staged_parts)
            is_last = batch_idx == total_batches - 1

            if total_batches == 1:
                steps = [f"busybox cat {parts_arg} > {q_tmp}"]
                if mode is not None:
                    steps.append(f"busybox chmod {shlex.quote(mode)} {q_tmp}")
                steps.append(f"busybox mv -f {q_tmp} {q_dst}")
                steps.append(f"busybox md5sum {q_dst}")
                work = " && ".join(steps)
                cmd = (
                    f"(busybox test -e {first_part} && ({work}) || "
                    f"(busybox test ! -e {first_part} && busybox test ! -e {q_tmp} && busybox md5sum {q_dst})); "
                    f"st=$?; busybox rm -f /tmp/jiritsu/_abp_* {q_tmp}; (exit $st)"
                )
            elif not is_last:
                init_prefix = f": > {q_tmp} && " if batch_idx == 0 else ""
                cmd = (
                    f"(busybox test -e {first_part} && ({init_prefix}busybox cat {parts_arg} >> {q_tmp}) || "
                    f"(busybox test ! -e {first_part} && busybox test -f {q_tmp})); "
                    f"st=$?; busybox rm -f /tmp/jiritsu/_abp_*; "
                    f"(busybox test $st -eq 0 || busybox rm -f {q_tmp}); (exit $st)"
                )
            else:
                steps = [f"busybox cat {parts_arg} >> {q_tmp}"]
                if mode is not None:
                    steps.append(f"busybox chmod {shlex.quote(mode)} {q_tmp}")
                steps.append(f"busybox mv -f {q_tmp} {q_dst}")
                steps.append(f"busybox md5sum {q_dst}")
                work = " && ".join(steps)
                cmd = (
                    f"(busybox test -e {first_part} && ({work}) || "
                    f"(busybox test ! -e {first_part} && busybox test ! -e {q_tmp} && busybox md5sum {q_dst})); "
                    f"st=$?; busybox rm -f /tmp/jiritsu/_abp_* {q_tmp}; (exit $st)"
                )

            last_rc, last_out = self.run_sh(cmd, timeout=45.0)
            if last_rc != 0:
                return last_rc, last_out

        return last_rc, last_out

    def stage_and_install_file(
        self, remote_path: str, data: bytes, mode: str | None = None
    ) -> tuple[int, str]:
        _validate_target(remote_path, mode)
        try:
            rc, out = self._stage_and_install_raw_batches(remote_path, data, mode=mode)
            if rc == 0:
                return rc, out
            if rc == -3 or getattr(self._cam, "_conn", None) is None:
                return rc, out
        except _UsbDisconnectedError:
            raise
        except Exception:
            if getattr(self._cam, "_conn", None) is None:
                raise
        return self._write_file_base64_fallback(remote_path, data, mode=mode)

    def write_file(self, remote_path: str, data: bytes) -> None:
        expected = hashlib.md5(data).hexdigest()
        rc, out = self.stage_and_install_file(remote_path, data)
        actual = _extract_md5(out, remote_path)
        if rc != 0 or actual != expected:
            raise RuntimeError(f"MD5 mismatch at {remote_path}: {actual} != {expected}")

    def read_file(self, remote_path: str) -> bytes:
        try:
            res = self._cam.read(remote_path)
        except Exception:
            if not self._cam._reconnect():
                raise _UsbDisconnectedError(f"USB reconnect failed while reading {remote_path}")
            res = self._cam.read(remote_path)
        if isinstance(res, tuple):
            resp, data = res
            if resp == 1 and data is not None:
                return data if isinstance(data, bytes) else str(data).encode("latin1")
        elif res:
            return res if isinstance(res, bytes) else str(res).encode("latin1")
        rc, out = self.run_sh(f"busybox cat {shlex.quote(remote_path)}")
        if rc != 0:
            return b""
        return out.encode("latin1", errors="replace")


class FW203Deployer:
    def __init__(self, log_fn: Callable[[str], None] | None = None) -> None:
        self.payload_dir = resource_dir() / "payload"
        self.log = log_fn or (lambda _msg: None)
        self.tr = CamTransport()

    def _run_checked(self, cmd: str, desc: str, timeout: float = 25.0) -> str:
        rc, out = self.tr.run_sh(cmd, timeout=timeout)
        if rc != 0:
            raise RuntimeError(f"{desc} failed (rc={rc}): {out.strip()}")
        return out

    def verify_fw203(self) -> str:
        ver = self.tr.read_file("/version.txt").decode("ascii", errors="ignore").strip()
        if ver != FW203_VERSION:
            raise RuntimeError(
                f"Only Sony a7C FW 2.03 ({FW203_VERSION}) is supported. Detected: {ver or 'Unknown'}"
            )
        return ver

    def _write_checked(self, remote_path: str, data: bytes, mode: str | None = None) -> None:
        expected = hashlib.md5(data).hexdigest()
        rc, out = self.tr.stage_and_install_file(remote_path, data, mode=mode)
        actual = _extract_md5(out, remote_path)
        if rc != 0 or actual != expected:
            raise RuntimeError(f"MD5 mismatch at {remote_path}: {actual} != {expected}")

    def _ensure_tmp_bt(self) -> None:
        self._run_checked("mkdir -p /tmp_bt /tmp_bt/mlv2 /tmp_bt/mods", "mkdir /tmp_bt")
        out = self._run_checked("mount | grep /tmp_bt || true", "check /tmp_bt mount")
        if "/tmp_bt" not in out:
            self._run_checked("mount -t tmpfs -o size=32M tmpfs /tmp_bt", "mount /tmp_bt")
            self._run_checked("mkdir -p /tmp_bt/mlv2 /tmp_bt/mods", "mkdir /tmp_bt subdirs")

    def install_ram(self) -> str:
        self.log("Verifying Sony a7C FW 2.03...")
        self.verify_fw203()
        self._ensure_tmp_bt()

        files = [
            ("core.bin", "/tmp_bt/mlv2/core.bin"),
            ("mlv2.req", "/tmp_bt/mlv2.req"),
            ("mlv2_guard_compact.elf", "/tmp_bt/mlv2_guard"),
            ("zvc_fl4_fw203.ko", "/tmp_bt/zvc_fl4.ko"),
            ("cine_venc_fw203.ko", "/tmp_bt/cine_venc.ko"),
            ("MenuA7C2.mod", "/tmp_bt/mods/MenuA7C2.mod"),
            ("MenuTouchFull.mod", "/tmp_bt/mods/MenuTouchFull.mod"),
            ("ScreenCal.mod", "/tmp_bt/mods/ScreenCal.mod"),
            ("SoftSkinMenu.mod", "/tmp_bt/mods/SoftSkinMenu.mod"),
            ("ShutterSound.mod", "/tmp_bt/mods/ShutterSound.mod"),
            ("AspectCrop.mod", "/tmp_bt/mods/AspectCrop.mod"),
            ("CineA7C_v3.mod", "/tmp_bt/mods/CineA7C_v3.mod"),
        ]
        for local_name, remote_path in files:
            self.log(f"Uploading {local_name} -> {remote_path}...")
            data = (self.payload_dir / local_name).read_bytes()
            mode = "700" if remote_path == "/tmp_bt/mlv2_guard" else None
            self._write_checked(remote_path, data, mode=mode)

        self.log("Loading color LUT driver zvc_fl4.ko (CPU 0)...")
        ins_rc, ins_out = self.tr.run_sh(
            "(grep -q '^zvc_fl4 ' /proc/modules || busybox taskset 0x1 insmod /tmp_bt/zvc_fl4.ko) 2>&1; echo RC=$?"
        )
        if ins_rc != 0 or "RC=0" not in ins_out:
            raise RuntimeError(f"Failed to load zvc_fl4_fw203.ko: {ins_out}")

        self.log("Loading VENC Bitrate/4:2:2 driver cine_venc.ko (CPU 0)...")
        v_rc, v_out = self.tr.run_sh(
            "(grep -q '^cine_venc ' /proc/modules || busybox taskset 0x1 insmod /tmp_bt/cine_venc.ko) 2>&1; echo RC=$?"
        )
        if v_rc != 0 or "RC=0" not in v_out:
            self.log(f"Warning cine_venc.ko: {v_out.strip()}")
        else:
            self.log("cine_venc.ko ready (/proc/cine_venc)!")

        self.log("Checking mlv2_guard state...")
        time.sleep(0.3)
        _, chk_out = self.tr.run_sh("/tmp_bt/mlv2_guard check /tmp_bt/mlv2.req 2>&1")
        if "not found" in chk_out.lower():
            raise RuntimeError(
                "Camera rebooted mid-deploy (/tmp_bt RAM wiped). "
                "Unplug USB -> Power ON to Live View 3s -> Plug USB -> Click Deploy again!"
            )
        if "MLV2_RESULT=0" not in chk_out:
            time.sleep(0.6)
            _, chk_out = self.tr.run_sh("/tmp_bt/mlv2_guard check /tmp_bt/mlv2.req 2>&1")
        if "MLV2_RESULT=0" not in chk_out:
            raise RuntimeError(f"mlv2_guard check failed: {chk_out}")

        if "STATE hooks=stock" in chk_out:
            self.log("Injecting mlv2 into im.elf (install)...")
            time.sleep(0.5)
            self._run_checked(
                "busybox rm -f /tmp_bt/mlv2_install.rc /tmp_bt/mlv2_install.log; "
                "(exec </dev/null >/dev/null 2>&1 3>&- 4>&- 5>&- 6>&- 7>&- 8>&- 9>&-; "
                "sleep 1; /tmp_bt/mlv2_guard install /tmp_bt/mlv2.req > /tmp_bt/mlv2_install.log 2>&1; "
                "echo $? > /tmp_bt/mlv2_install.rc) &",
                "launch mlv2_guard install",
            )
            deadline = time.monotonic() + 90.0
            rc_text = ""
            while time.monotonic() < deadline:
                time.sleep(3.0)
                rc_poll, out = self.tr.run_sh("busybox cat /tmp_bt/mlv2_install.rc 2>/dev/null || true")
                if rc_poll == 0 and out.strip().isdigit():
                    rc_text = out.strip()
                    break
            if rc_text != "0":
                _, log_out = self.tr.run_sh("busybox cat /tmp_bt/mlv2_install.log 2>/dev/null || true")
                raise RuntimeError(f"mlv2_guard install failed (rc={rc_text or 'timeout'}): {log_out}")
        else:
            self.log("mlv2 already active, hot-reloading CineA7C_v3.mod...")
            self._write_checked("/tmp_bt/mlv2/reload", b"CineA7C_v3.mod\n")

        return "Pure-RAM deploy complete! Unplug USB cable to use immediately."

    def install_autoboot(self) -> str:
        self.log("Verifying Sony a7C FW 2.03...")
        self.verify_fw203()
        self._ensure_tmp_bt()
        self._run_checked("busybox rm -f /tmp_bt/mods/MenuA7C2.mod", "clean /tmp_bt MenuA7C2.mod")

        self._run_checked(
            "mkdir -p /setting/a7c_boot /setting/a7c_boot/sd/a7c_boot /setting/a7c_boot/sd/mods",
            "mkdir /setting/a7c_boot",
        )
        files = [
            ("a7c_preload.so", "/setting/a7c_boot/a7c_preload.so", "644"),
            ("a7c_bootd.elf", "/setting/a7c_boot/a7c_bootd.elf", "755"),
            ("core.bin", "/setting/a7c_boot/sd/a7c_boot/core.bin", "644"),
            ("mlv2.req", "/setting/a7c_boot/sd/a7c_boot/mlv2.req", "644"),
            ("mlv2_guard_compact.elf", "/setting/a7c_boot/sd/a7c_boot/mlv2_guard", "755"),
            ("zvc_fl4_fw203.ko", "/setting/a7c_boot/sd/a7c_boot/zvc_fl4.ko", "644"),
            ("cine_venc_fw203.ko", "/setting/a7c_boot/sd/a7c_boot/cine_venc.ko", "644"),
            ("MenuA7C2.mod", "/setting/a7c_boot/sd/mods/MenuA7C2.mod", "644"),
            ("MenuTouchFull.mod", "/setting/a7c_boot/sd/mods/MenuTouchFull.mod", "644"),
            ("ScreenCal.mod", "/setting/a7c_boot/sd/mods/ScreenCal.mod", "644"),
            ("SoftSkinMenu.mod", "/setting/a7c_boot/sd/mods/SoftSkinMenu.mod", "644"),
            ("ShutterSound.mod", "/setting/a7c_boot/sd/mods/ShutterSound.mod", "644"),
            ("AspectCrop.mod", "/setting/a7c_boot/sd/mods/AspectCrop.mod", "644"),
            ("CineA7C_v3.mod", "/setting/a7c_boot/sd/mods/CineA7C_v3.mod", "644"),
        ]
        for local_name, remote_path, mode in files:
            self.log(f"Writing {local_name} -> {remote_path}...")
            data = (self.payload_dir / local_name).read_bytes()
            self._write_checked(remote_path, data, mode=mode)

        self.log("Writing /etc/ld.so.preload and syncing...")
        self._run_checked(
            "printf '/setting/a7c_boot/a7c_preload.so\\n' > /etc/ld.so.preload.abtmp && "
            "busybox chmod 644 /etc/ld.so.preload.abtmp && "
            "busybox mv -f /etc/ld.so.preload.abtmp /etc/ld.so.preload && sync; "
            "st=$?; busybox rm -f /etc/ld.so.preload.abtmp; (exit $st)",
            "write /etc/ld.so.preload",
        )
        return "Auto-Boot install complete! Power off and pull battery for 5s to reboot cleanly."

    def restore_stock(self) -> str:
        self.log("Verifying Sony a7C FW 2.03...")
        self.verify_fw203()
        self.log("Removing /etc/ld.so.preload and /setting/a7c_boot...")
        self._run_checked(
            "busybox rm -f /etc/ld.so.preload && busybox rm -rf /setting/a7c_boot && sync",
            "restore stock",
        )
        return "Restored 100% factory stock! Power off and pull battery for 5s."
