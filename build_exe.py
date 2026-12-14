#!/usr/bin/env python3
"""Build standalone ABayCine.exe using PyInstaller."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> None:
    exe_name = sys.argv[1] if len(sys.argv) > 1 else "ABayCine"
    ico = HERE / "ui" / "abaycine.ico"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--onefile",
        "--windowed",
        "--name", exe_name,
        *(["--icon", str(ico)] if ico.exists() else []),
        "--add-data", f"{HERE / 'ui'};ui",
        "--add-data", f"{HERE / 'payload'};payload",
        "--add-data", f"{HERE / 'vendor'};vendor",
        "--collect-all", "libusb_package",
        "--collect-submodules", "Crypto",
        "--collect-submodules", "Cryptodome",
        "--hidden-import", "usb.core",
        "--hidden-import", "usb.util",
        "--hidden-import", "usb.backend.libusb1",
        "--hidden-import", "usb.backend.libusb0",
        "--hidden-import", "libusb_package",
        str(HERE / "app.py"),
    ]
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=HERE, check=True)
    print(f"\nBUILD OK: {HERE / 'dist' / (exe_name + '.exe')}")


if __name__ == "__main__":
    main()
