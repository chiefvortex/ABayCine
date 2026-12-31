#!/usr/bin/env python3
"""Build standalone ABayCine.exe using PyInstaller with all USB/Crypto DLLs bundled."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> None:
    exe_name = sys.argv[1] if len(sys.argv) > 1 else "ABayCine"
    ico = (HERE / "ui" / "abaycine.ico").as_posix()
    if not Path(ico).exists():
        raise SystemExit(f"Icon not found: {ico}")
    if (HERE / "vendor" / "data").exists():
        raise SystemExit("vendor/data holds camera flash dumps; move it out before building a release")

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--onefile",
        "--windowed",
        f"--name={exe_name}",
        f"--icon={ico}",
        f"--add-data={(HERE / 'ui').as_posix()};ui",
        f"--add-data={(HERE / 'payload').as_posix()};payload",
        f"--add-data={(HERE / 'lut_packs_56').as_posix()};lut_packs_56",
        f"--add-data={(HERE / 'vendor').as_posix()};vendor",
        "--collect-all=libusb_package",
        "--collect-submodules=Crypto",
        "--collect-submodules=Cryptodome",
        "--hidden-import=usb.core",
        "--hidden-import=usb.util",
        "--hidden-import=usb.backend.libusb1",
        "--hidden-import=usb.backend.libusb0",
        str(HERE / "app.py"),
    ]
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=HERE, check=True)
    print(f"\nBUILD OK: {HERE / 'dist' / (exe_name + '.exe')}")


if __name__ == "__main__":
    main()
