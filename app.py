"""
ABayCine v4.4.1 — Standalone Desktop App for Sony ILCE-7C FW 2.03
"""
from __future__ import annotations

import base64
import json
import re
import shutil
from pathlib import Path
import webview
from fw203_deployer import FW203Deployer, check_camera_usb, resource_dir
import lut_studio


class Api:
    def __init__(self) -> None:
        self._window: webview.Window | None = None

    def set_window(self, win: webview.Window) -> None:
        self._window = win

    def _log(self, msg: str) -> None:
        if self._window:
            self._window.evaluate_js(f"addLog({json.dumps(str(msg))})")

    def check_usb(self) -> dict:
        return check_camera_usb()

    def install_mod(self, mode: str) -> dict:
        dep = None
        try:
            dep = FW203Deployer(log_fn=self._log)
            if mode == "ram":
                msg = dep.install_ram()
            else:
                msg = dep.install_autoboot()
            return {"ok": True, "message": msg}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        finally:
            if dep is not None:
                dep.tr.reset_conn()

    def restore_stock(self) -> dict:
        dep = None
        try:
            dep = FW203Deployer(log_fn=self._log)
            msg = dep.restore_stock()
            return {"ok": True, "message": msg}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        finally:
            if dep is not None:
                dep.tr.reset_conn()

    # --- Color & LUTs Studio API ---
    def get_builtin_luts(self) -> list:
        return lut_studio.get_builtin_presets()

    def list_sd_drives(self) -> list:
        return lut_studio.list_sd_drives()

    def browse_lut_files(self) -> dict:
        if not self._window:
            return {"ok": False, "error": "Window not ready"}
        try:
            res = self._window.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=True,
                file_types=("LUT Files (*.cube;*.bin)", "All files (*.*)"),
            )
            if not res:
                return {"ok": True, "looks": []}
            loaded = []
            for fpath in res:
                low = str(fpath).lower()
                if low.endswith(".cube"):
                    loaded.append(lut_studio.parse_cube_file(fpath))
                elif low.endswith(".bin"):
                    loaded.extend(lut_studio.parse_bin_file(fpath))
            return {"ok": True, "looks": loaded}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def push_luts_to_sd(self, looks: list, drive: str, pack_name: str = "ABAYCINE.BIN") -> dict:
        try:
            if not drive:
                return {"ok": False, "error": "Chưa chọn ổ thẻ nhớ SD!"}
            raw = lut_studio.pack_zvlook_bin(looks)
            zvc_dir = Path(drive) / "ZVC"
            zvc_dir.mkdir(parents=True, exist_ok=True)
            fname = Path(pack_name).name
            if not fname.upper().endswith(".BIN"):
                fname += ".BIN"
            out_path = zvc_dir / fname
            out_path.write_bytes(raw)
            return {
                "ok": True,
                "path": str(out_path),
                "bytes": len(raw),
                "count": min(len(looks), lut_studio.ZVC_MAX_SLOTS),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def install_56_packs_to_sd(self, sd_root: str) -> dict:
        """Copy all 4 pre-built 56-film-sim ZVLOOK01 packs into <sd_root>/ZVC/."""
        try:
            if not sd_root:
                return {"ok": False, "error": "Chưa chọn ổ thẻ nhớ SD! / No SD drive selected."}
            drive_path = Path(sd_root)
            if not drive_path.exists():
                return {"ok": False, "error": f"SD drive not found: {sd_root}"}
            pack_dir = resource_dir() / "lut_packs_56"
            if not pack_dir.is_dir():
                pack_dir = Path(__file__).resolve().parent / "lut_packs_56"
            if not pack_dir.is_dir():
                return {"ok": False, "error": f"Bundled pack folder missing: {pack_dir}"}
            pack_files = sorted(pack_dir.glob("*.BIN")) or sorted(pack_dir.glob("*.bin"))
            if not pack_files:
                return {"ok": False, "error": f"No .BIN packs found in {pack_dir}"}
            zvc_dir = drive_path / "ZVC"
            zvc_dir.mkdir(parents=True, exist_ok=True)
            copied = []
            total_bytes = 0
            for src in pack_files:
                with src.open("rb") as fh:
                    if fh.read(8) != lut_studio.ZVC_HDR_MAGIC:
                        return {"ok": False, "error": f"Invalid ZVLOOK01 pack: {src.name}"}
                dst = zvc_dir / src.name
                shutil.copy2(src, dst)
                size = dst.stat().st_size
                total_bytes += size
                copied.append({"name": src.name, "bytes": size, "path": str(dst)})
            return {
                "ok": True,
                "path": str(zvc_dir),
                "count": len(copied),
                "bytes": total_bytes,
                "files": copied,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def export_lut_bin(self, looks: list) -> dict:
        if not self._window:
            return {"ok": False, "error": "Window not ready"}
        try:
            raw = lut_studio.pack_zvlook_bin(looks)
            out = self._window.create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename="ABAYCINE.BIN",
                file_types=("ZVLOOK01 Pack (*.bin)",),
            )
            if not out:
                return {"ok": True, "cancelled": True}
            out_path = Path(out[0] if isinstance(out, (list, tuple)) else out)
            out_path.write_bytes(raw)
            return {"ok": True, "path": str(out_path), "bytes": len(raw)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # --- Shutter Sound Studio API (Sony SDS ADPCM -> SD:/SOUNDS/*.bin) ---
    def _clean_sound_name(self, filename: str) -> str:
        raw_name = Path(str(filename or "").replace("\\", "/")).name
        name = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_name).strip("._")
        if raw_name.strip().lower().endswith(".bin") and name.lower() == "bin":
            name = ""
        elif name.lower().endswith(".bin"):
            stem = name[:-4].strip("._")
            name = (stem + name[-4:]) if stem else ""
        if not name:
            name = "01_shutter.bin"
        elif not name.lower().endswith(".bin"):
            name += ".bin"
        return name

    @staticmethod
    def _decode_and_validate_sds(b64_data: str) -> bytes:
        if not isinstance(b64_data, (str, bytes)):
            raise ValueError("Invalid base64 SDS payload: expected string.")
        try:
            raw = base64.b64decode(b64_data, validate=True)
        except Exception as exc:
            raise ValueError(f"Invalid base64 SDS payload: {exc}") from exc
        n = len(raw)
        if n <= 0 or n > 0x7300:
            raise ValueError(f"Invalid SDS size ({n} B, max 29440 B).")
        if n % 32 != 0:
            raise ValueError(f"Invalid SDS alignment ({n} B; must be a multiple of 32 B).")
        if n % 512 == 0:
            raise ValueError(f"Invalid SDS sector size ({n} B; exact 512 B multiples are rejected by ShutterSound.mod).")
        return raw

    @staticmethod
    def _atomic_write_bytes(out_path: Path, data: bytes) -> None:
        import errno
        import os

        tmp_path = out_path.parent / f".{out_path.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
        replaced = False
        try:
            with tmp_path.open("wb") as fh:
                fh.write(data)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError as exc:
                    if exc.errno != errno.EINVAL:
                        raise
            os.replace(tmp_path, out_path)
            replaced = True
        finally:
            if not replaced:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def push_sound_to_sd(self, b64_data: str, drive: str, filename: str = "01_shutter.bin") -> dict:
        try:
            if not drive:
                return {"ok": False, "error": "No SD drive selected."}
            raw = self._decode_and_validate_sds(b64_data)
            drive_path = Path(drive)
            if not drive_path.exists() or not drive_path.is_dir():
                return {"ok": False, "error": f"SD drive not found: {drive}"}
            snd_dir = drive_path / "SOUNDS"
            snd_dir.mkdir(parents=True, exist_ok=True)
            out_path = snd_dir / self._clean_sound_name(filename)
            self._atomic_write_bytes(out_path, raw)
            return {"ok": True, "path": str(out_path), "bytes": len(raw)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def export_sound_bin(self, b64_data: str, filename: str = "01_shutter.bin") -> dict:
        win = self._window
        if not win:
            return {"ok": False, "error": "Window not ready"}
        try:
            raw = self._decode_and_validate_sds(b64_data)
            out = win.create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename=self._clean_sound_name(filename),
                file_types=("Sony SDS Sound (*.bin)",),
            )
            if not out:
                return {"ok": True, "cancelled": True}
            target = out[0] if isinstance(out, (list, tuple)) else out
            out_path = Path(target)
            self._atomic_write_bytes(out_path, raw)
            return {"ok": True, "path": str(out_path), "bytes": len(raw)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def main() -> None:
    api = Api()
    ui_path = resource_dir() / "ui" / "index.html"
    win = webview.create_window(
        "ABayCine v4.4.1 — Sony α7C Cinema Suite",
        url=ui_path.as_uri(),
        js_api=api,
        width=960,
        height=740,
        resizable=True,
        background_color="#0b0e14",
    )
    api.set_window(win)
    webview.start()


if __name__ == "__main__":
    main()
