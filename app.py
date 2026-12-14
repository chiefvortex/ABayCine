"""
ABayCine v3.0 — Standalone Desktop App for Sony ILCE-7C FW 2.03
"""
from __future__ import annotations

import json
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


def main() -> None:
    api = Api()
    ui_path = resource_dir() / "ui" / "index.html"
    win = webview.create_window(
        "ABayCine v3.0 — Sony α7C Cinema Suite",
        url=ui_path.as_uri(),
        js_api=api,
        width=960,
        height=640,
        resizable=False,
        background_color="#0b0e14",
    )
    api.set_window(win)
    webview.start()


if __name__ == "__main__":
    main()
