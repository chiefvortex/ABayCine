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
import sys
import time
from pathlib import Path
from typing import Callable

FW203_VERSION = "39119_08.2026013101"
SONY_VID = 0x054C
PID_MSC = 0x0D29
PID_SERVICE = 0x0336


def resource_dir() -> Path:
    sd = sys.__dict__
    if "frozen" in sd and sd["frozen"]:
        meipass = sd.get("_MEIPASS")
        if meipass is not None:
            cache = getattr(resource_dir, "_cache", None)
            if cache is not None and cache[0] and cache[1] == meipass:
                return cache[2]
            path = Path(meipass)
            resource_dir._cache = (True, meipass, path)  # type: ignore[attr-defined]
            return path
    cache = getattr(resource_dir, "_cache", None)
    if cache is not None and not cache[0] and cache[1] == __file__:
        return cache[2]
    path = Path(__file__).resolve().parent
    resource_dir._cache = (False, __file__, path)  # type: ignore[attr-defined]
    return path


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


class CamTransport:
    """Thin wrapper over bundled fw203_vendor/cam.py."""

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

    def run_sh(self, cmd: str) -> tuple[int, str]:
        try:
            res = self._cam.sh(cmd)
        except Exception:
            self._cam._reconnect()
            res = self._cam.sh(cmd)
        if isinstance(res, tuple):
            return (int(res[0]), str(res[1] or ""))
        return (0, str(res or ""))

    def write_file(self, remote_path: str, data: bytes) -> None:
        b64 = base64.b64encode(data).decode("ascii")
        self.run_sh(f"busybox rm -f {remote_path}")
        for i in range(0, len(b64), 4096):
            chunk = b64[i : i + 4096]
            self.run_sh(f"printf '%s' '{chunk}' | busybox base64 -d >> {remote_path}")

    def read_file(self, remote_path: str) -> bytes:
        res = self._cam.read(remote_path)
        data = res[1] if isinstance(res, tuple) else res
        if data:
            return data if isinstance(data, bytes) else str(data).encode("latin1")
        _, out = self.run_sh(f"cat {remote_path}")
        return out.encode("latin1")


class FW203Deployer:
    def __init__(self, log_fn: Callable[[str], None] | None = None) -> None:
        self.payload_dir = resource_dir() / "payload"
        self.log = log_fn or (lambda _msg: None)
        self.tr = CamTransport()

    def verify_fw203(self) -> str:
        ver = self.tr.read_file("/version.txt").decode("ascii", errors="ignore").strip()
        if ver != FW203_VERSION:
            raise RuntimeError(
                f"Only Sony a7C FW 2.03 ({FW203_VERSION}) is supported. Detected: {ver or 'Unknown'}"
            )
        return ver

    def _write_checked(self, remote_path: str, data: bytes) -> None:
        expected = hashlib.md5(data).hexdigest()
        self.tr.write_file(remote_path, data)
        rc, out = self.tr.run_sh(f"busybox md5sum {remote_path}")
        actual = out.strip().split()[0] if out.strip() else ""
        if rc != 0 or actual != expected:
            raise RuntimeError(f"MD5 mismatch at {remote_path}: {actual} != {expected}")

    def _ensure_tmp_bt(self) -> None:
        self.tr.run_sh("mkdir -p /tmp_bt /tmp_bt/mlv2 /tmp_bt/mods")
        _, out = self.tr.run_sh("mount | grep /tmp_bt || true")
        if "/tmp_bt" not in out:
            self.tr.run_sh("mount -t tmpfs -o size=32M tmpfs /tmp_bt")
            self.tr.run_sh("mkdir -p /tmp_bt/mlv2 /tmp_bt/mods")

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
            self._write_checked(remote_path, data)

        self.tr.run_sh("busybox chmod 700 /tmp_bt/mlv2_guard")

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
            self.tr.run_sh(
                "busybox rm -f /tmp_bt/mlv2_install.rc /tmp_bt/mlv2_install.log; "
                "(exec </dev/null >/dev/null 2>&1 3>&- 4>&- 5>&- 6>&- 7>&- 8>&- 9>&-; "
                "sleep 1; /tmp_bt/mlv2_guard install /tmp_bt/mlv2.req > /tmp_bt/mlv2_install.log 2>&1; "
                "echo $? > /tmp_bt/mlv2_install.rc) &"
            )
            deadline = time.monotonic() + 90.0
            rc_text = ""
            while time.monotonic() < deadline:
                time.sleep(3.0)
                _, out = self.tr.run_sh("cat /tmp_bt/mlv2_install.rc 2>/dev/null || true")
                if out.strip().isdigit():
                    rc_text = out.strip()
                    break
            if rc_text != "0":
                _, log_out = self.tr.run_sh("cat /tmp_bt/mlv2_install.log 2>/dev/null || true")
                raise RuntimeError(f"mlv2_guard install failed (rc={rc_text or 'timeout'}): {log_out}")
        else:
            self.log("mlv2 already active, hot-reloading CineA7C_v3.mod...")
            self._write_checked("/tmp_bt/mlv2/reload", b"CineA7C_v3.mod\n")

        return "Pure-RAM deploy complete! Unplug USB cable to use immediately."

    def install_autoboot(self) -> str:
        self.log("Verifying Sony a7C FW 2.03...")
        self.verify_fw203()
        self._ensure_tmp_bt()
        self.tr.run_sh("busybox rm -f /tmp_bt/mods/MenuA7C2.mod")

        self.tr.run_sh(
            "mkdir -p /setting/a7c_boot /setting/a7c_boot/sd/a7c_boot /setting/a7c_boot/sd/mods"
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
            self._write_checked(remote_path, data)
            self.tr.run_sh(f"chmod {mode} {remote_path}")

        self.log("Writing /etc/ld.so.preload and syncing...")
        self.tr.run_sh("printf '/setting/a7c_boot/a7c_preload.so\\n' > /etc/ld.so.preload")
        self.tr.run_sh("chmod 644 /etc/ld.so.preload && sync")
        return "Auto-Boot install complete! Power off and pull battery for 5s to reboot cleanly."

    def restore_stock(self) -> str:
        self.log("Verifying Sony a7C FW 2.03...")
        self.verify_fw203()
        self.log("Removing /etc/ld.so.preload and /setting/a7c_boot...")
        self.tr.run_sh("rm -f /etc/ld.so.preload && rm -rf /setting/a7c_boot && sync")
        return "Restored 100% factory stock! Power off and pull battery for 5s."
