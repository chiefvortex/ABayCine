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
                f"Chỉ hỗ trợ Sony A7C FW 2.03 ({FW203_VERSION}). Máy đang chạy: {ver or 'Unknown'}"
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
        self.log("Kiểm tra phiên bản FW 2.03...")
        self.verify_fw203()
        self._ensure_tmp_bt()

        files = [
            ("core.bin", "/tmp_bt/mlv2/core.bin"),
            ("mlv2.req", "/tmp_bt/mlv2.req"),
            ("mlv2_guard_compact.elf", "/tmp_bt/mlv2_guard"),
            ("zvc_fl4_fw203.ko", "/tmp_bt/zvc_fl4.ko"),
            ("cine_venc_fw203.ko", "/tmp_bt/cine_venc.ko"),
            ("MenuTouchFull.mod", "/tmp_bt/mods/MenuTouchFull.mod"),
            ("MenuA7C2.mod", "/tmp_bt/mods/MenuA7C2.mod"),
            ("CineA7C_v3.mod", "/tmp_bt/mods/CineA7C_v3.mod"),
        ]
        for local_name, remote_path in files:
            self.log(f"Đang nạp {local_name} -> {remote_path}...")
            data = (self.payload_dir / local_name).read_bytes()
            self._write_checked(remote_path, data)

        self.tr.run_sh("busybox chmod 700 /tmp_bt/mlv2_guard")

        self.log("Nạp driver màu zvc_fl4.ko (CPU 0)...")
        ins_rc, ins_out = self.tr.run_sh(
            "(grep -q '^zvc_fl4 ' /proc/modules || busybox taskset 0x1 insmod /tmp_bt/zvc_fl4.ko) 2>&1; echo RC=$?"
        )
        if ins_rc != 0 or "RC=0" not in ins_out:
            raise RuntimeError(f"Không nạp được zvc_fl4_fw203.ko: {ins_out}")

        self.log("Nạp driver VENC Bitrate/4:2:2 cine_venc.ko (CPU 0)...")
        v_rc, v_out = self.tr.run_sh(
            "(grep -q '^cine_venc ' /proc/modules || busybox taskset 0x1 insmod /tmp_bt/cine_venc.ko) 2>&1; echo RC=$?"
        )
        if v_rc != 0 or "RC=0" not in v_out:
            self.log(f"Cảnh báo cine_venc.ko: {v_out.strip()}")
        else:
            self.log("cine_venc.ko sẵn sàng (/proc/cine_venc)!")

        self.log("Kiểm tra trạng thái mlv2_guard...")
        _, chk_out = self.tr.run_sh("/tmp_bt/mlv2_guard check /tmp_bt/mlv2.req 2>&1")
        if "MLV2_RESULT=0" not in chk_out:
            raise RuntimeError(f"mlv2_guard check lỗi: {chk_out}")

        if "STATE hooks=stock" in chk_out:
            self.log("Đang tiêm mlv2 vào im.elf (install)...")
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
                raise RuntimeError(f"mlv2_guard install lỗi (rc={rc_text or 'timeout'}): {log_out}")
        else:
            self.log("mlv2 đã chạy sẵn, đang hot-reload CineA7C_v3.mod...")
            self._write_checked("/tmp_bt/mlv2/reload", b"CineA7C_v3.mod\n")

        return "Đã nạp CineA7C v3 lên RAM thành công! Rút cáp để test ngay (rút pin sẽ về zin)."

    def install_autoboot(self) -> str:
        self.log("Kiểm tra phiên bản FW 2.03...")
        self.verify_fw203()
        self._ensure_tmp_bt()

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
            ("MenuTouchFull.mod", "/setting/a7c_boot/sd/mods/MenuTouchFull.mod", "644"),
            ("MenuA7C2.mod", "/setting/a7c_boot/sd/mods/MenuA7C2.mod", "644"),
            ("CineA7C_v3.mod", "/setting/a7c_boot/sd/mods/CineA7C_v3.mod", "644"),
        ]
        for local_name, remote_path, mode in files:
            self.log(f"Đang ghi {local_name} -> {remote_path}...")
            data = (self.payload_dir / local_name).read_bytes()
            self._write_checked(remote_path, data)
            self.tr.run_sh(f"chmod {mode} {remote_path}")

        self.log("Ghi /etc/ld.so.preload và sync...")
        self.tr.run_sh("printf '/setting/a7c_boot/a7c_preload.so\\n' > /etc/ld.so.preload")
        self.tr.run_sh("chmod 644 /etc/ld.so.preload && sync")
        return "Cài Auto-Boot CineA7C v3 (FW 2.03) thành công! Hãy tháo pin lắp lại để khởi động sạch."

    def restore_stock(self) -> str:
        self.log("Kiểm tra phiên bản FW 2.03...")
        self.verify_fw203()
        self.log("Đang gỡ bỏ /etc/ld.so.preload và /setting/a7c_boot...")
        self.tr.run_sh("rm -f /etc/ld.so.preload && rm -rf /setting/a7c_boot && sync")
        return "Đã đưa máy ảnh Sony A7C FW 2.03 về zin 100%! Hãy tháo pin lắp lại."
