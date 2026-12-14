"""
ABayCine — Standalone Desktop App for Sony ILCE-7C FW 2.03
"""
from __future__ import annotations

import json
import webview
from fw203_deployer import FW203Deployer, check_camera_usb, resource_dir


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
        try:
            dep = FW203Deployer(log_fn=self._log)
            if mode == "ram":
                msg = dep.install_ram()
            else:
                msg = dep.install_autoboot()
            return {"ok": True, "message": msg}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def restore_stock(self) -> dict:
        try:
            dep = FW203Deployer(log_fn=self._log)
            msg = dep.restore_stock()
            return {"ok": True, "message": msg}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}


def main() -> None:
    api = Api()
    ui_path = resource_dir() / "ui" / "index.html"
    win = webview.create_window(
        "ABayCine — Sony α7C FW 2.03",
        url=ui_path.as_uri(),
        js_api=api,
        width=680,
        height=545,
        resizable=False,
        background_color="#0b0d11",
    )
    api.set_window(win)
    webview.start()


if __name__ == "__main__":
    main()
