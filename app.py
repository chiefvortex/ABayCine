"""
ABayCine v4.4.1 — Standalone Desktop App for Sony ILCE-7C FW 2.03
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from pathlib import Path
from typing import Iterable
import webview
from fw203_deployer import FW203Deployer, check_camera_usb, resource_dir
import lut_studio


def import_lut_paths(paths: Iterable[str | Path], max_slots: int = lut_studio.ZVC_MAX_SLOTS) -> dict:
    """Validate selected .cube/.bin paths in order and parse only trailing files needed for max_slots."""
    try:
        path_list = [str(p) for p in (paths or ())]
        if not path_list:
            return {"ok": True, "looks": [], "total_count": 0}

        if len(path_list) == 1:
            fpath = path_list[0]
            low = fpath.lower()
            if low.endswith(".cube"):
                loaded = [lut_studio.parse_cube_file(fpath)]
            elif low.endswith(".bin"):
                lut_studio.validate_lut_file_quick(fpath)
                loaded = lut_studio.parse_bin_file(fpath)
            else:
                loaded = []
            total_count = len(loaded)
            surviving = loaded[-max_slots:] if max_slots > 0 else []
            return {"ok": True, "looks": surviving, "total_count": total_count}

        entries: list[tuple[str, str, int]] = []
        total_count = 0
        for fpath in path_list:
            low = fpath.lower()
            if low.endswith(".cube"):
                cnt = lut_studio.validate_lut_file_quick(fpath)
                entries.append((fpath, "cube", cnt))
                total_count += cnt
            elif low.endswith(".bin"):
                cnt = lut_studio.validate_lut_file_quick(fpath)
                entries.append((fpath, "bin", cnt))
                total_count += cnt

        if max_slots <= 0 or not entries:
            return {"ok": True, "looks": [], "total_count": total_count}

        need = max_slots
        start_idx = len(entries)
        for idx in range(len(entries) - 1, -1, -1):
            if need <= 0:
                break
            start_idx = idx
            need -= entries[idx][2]

        loaded = []
        for fpath, kind, _ in entries[start_idx:]:
            if kind == "cube":
                loaded.append(lut_studio.parse_cube_file(fpath))
            else:
                loaded.extend(lut_studio.parse_bin_file(fpath))

        return {
            "ok": True,
            "looks": loaded[-max_slots:],
            "total_count": total_count,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


class Api:
    _LOG_COALESCE_SEC = 0.016
    _LOG_BATCH_MAX = 64

    def __init__(self) -> None:
        self._window: webview.Window | None = None
        self._log_lock = threading.Lock()
        self._log_buf: list[str] = []
        self._log_timer: threading.Timer | None = None
        self._last_log_flush: float = 0.0

    def set_window(self, win: webview.Window) -> None:
        self._window = win

    @staticmethod
    def _emit_logs(win: webview.Window, batch: list[str]) -> None:
        if len(batch) == 1:
            win.evaluate_js(f"addLog({json.dumps(batch[0])})")
        elif batch:
            payload = json.dumps(batch)
            win.evaluate_js(
                f"(window.addLogs ? window.addLogs({payload}) : {payload}.forEach(m => addLog(m)))"
            )

    def _flush_logs(self) -> None:
        with self._log_lock:
            timer = self._log_timer
            self._log_timer = None
            if timer is not None:
                timer.cancel()
            if not self._log_buf:
                return
            batch = self._log_buf[:]
            self._log_buf.clear()
            self._last_log_flush = time.monotonic()
        win = self._window
        if win is not None:
            self._emit_logs(win, batch)

    def _log(self, msg: str) -> None:
        win = self._window
        if win is None:
            return
        batch: list[str] | None = None
        with self._log_lock:
            now = time.monotonic()
            self._log_buf.append(str(msg))
            elapsed = now - self._last_log_flush
            if (elapsed >= self._LOG_COALESCE_SEC and self._log_timer is None) or (
                len(self._log_buf) >= self._LOG_BATCH_MAX
            ):
                timer = self._log_timer
                self._log_timer = None
                if timer is not None:
                    timer.cancel()
                batch = self._log_buf[:]
                self._log_buf.clear()
                self._last_log_flush = now
            elif self._log_timer is None:
                delay = max(0.001, self._LOG_COALESCE_SEC - elapsed)
                timer = threading.Timer(delay, self._flush_logs)
                timer.daemon = True
                self._log_timer = timer
                timer.start()
        if batch:
            self._emit_logs(win, batch)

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
            self._flush_logs()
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
            self._flush_logs()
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
                return {"ok": True, "looks": [], "total_count": 0}
            return import_lut_paths(res)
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
            staged: list[tuple[str, bytes]] = []
            for src in pack_files:
                data = src.read_bytes()
                if data[:8] != lut_studio.ZVC_HDR_MAGIC:
                    return {"ok": False, "error": f"Invalid ZVLOOK01 pack: {src.name}"}
                staged.append((src.name, data))
            zvc_dir = drive_path / "ZVC"
            zvc_dir.mkdir(parents=True, exist_ok=True)
            copied = []
            total_bytes = 0
            for name, data in staged:
                dst = zvc_dir / name
                dst.write_bytes(data)
                size = len(data)
                total_bytes += size
                copied.append({"name": name, "bytes": size, "path": str(dst)})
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
        name = re.sub(r"[^A-Za-z0-9_.-]+", "_", Path(filename or "01_shutter.bin").name).strip("_")
        if not name:
            name = "01_shutter.bin"
        if not name.lower().endswith(".bin"):
            name += ".bin"
        return name

    def push_sound_to_sd(self, b64_data: str, drive: str, filename: str = "01_shutter.bin") -> dict:
        try:
            if not drive:
                return {"ok": False, "error": "No SD drive selected."}
            raw = base64.b64decode(b64_data)
            if not raw or len(raw) > 0x7300:
                return {"ok": False, "error": f"Invalid SDS size ({len(raw)} B, max 29440 B)."}
            snd_dir = Path(drive) / "SOUNDS"
            snd_dir.mkdir(parents=True, exist_ok=True)
            out_path = snd_dir / self._clean_sound_name(filename)
            out_path.write_bytes(raw)
            return {"ok": True, "path": str(out_path), "bytes": len(raw)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def export_sound_bin(self, b64_data: str, filename: str = "01_shutter.bin") -> dict:
        if not self._window:
            return {"ok": False, "error": "Window not ready"}
        try:
            raw = base64.b64decode(b64_data)
            fname = self._clean_sound_name(filename)
            out = self._window.create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename=fname,
                file_types=("Sony SDS Sound (*.bin)",),
            )
            if not out:
                return {"ok": True, "cancelled": True}
            out_path = Path(out[0] if isinstance(out, (list, tuple)) else out)
            out_path.write_bytes(raw)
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
