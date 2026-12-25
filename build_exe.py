#!/usr/bin/env python3
"""Build standalone ABayCine package (--onefile or --onedir) using PyInstaller."""
from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import Sequence

HERE = Path(__file__).resolve().parent
DEFAULT_EXE_NAME = "ABayCine"

DATA_DIRS: tuple[str, ...] = (
    "ui",
    "payload",
    "lut_packs_56",
    "vendor",
)

HIDDEN_IMPORTS: tuple[str, ...] = (
    "usb.core",
    "usb.util",
    "usb.backend.libusb1",
    "usb.backend.libusb0",
    "libusb_package",
)

EXCLUDED_MODULES: tuple[str, ...] = (
    "Crypto.SelfTest",
    "Cryptodome.SelfTest",
    "setuptools",
    "PyInstaller",
    "unittest",
    "doctest",
    "pydoc",
    "tkinter",
)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for building ABayCine with PyInstaller."""
    parser = argparse.ArgumentParser(
        description="Build standalone ABayCine executable or directory bundle."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--onefile",
        dest="onedir",
        action="store_false",
        help="Build a single-file executable (default).",
    )
    mode.add_argument(
        "--onedir",
        dest="onedir",
        action="store_true",
        help="Build a pre-extracted directory bundle (avoids per-launch _MEI unpack).",
    )
    parser.set_defaults(onedir=False)
    parser.add_argument(
        "exe_name",
        nargs="?",
        default=DEFAULT_EXE_NAME,
        help=f"Output executable/bundle name (default: {DEFAULT_EXE_NAME}).",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.exe_name or not args.exe_name.strip():
        parser.error("exe_name must be non-empty")
    return args


def _resolve_icon_arg(
    root: Path,
    *,
    platform: str,
    has_pillow: bool | None,
) -> str | None:
    """Validate ui/abaycine.ico and return a platform-compatible --icon flag (if supported)."""
    ico_path = root / "ui" / "abaycine.ico"
    if not ico_path.exists():
        raise SystemExit(f"Icon not found: {ico_path.as_posix()}")

    if platform == "darwin":
        icns_path = root / "ui" / "abaycine.icns"
        if icns_path.exists():
            return f"--icon={icns_path.as_posix()}"
        pillow_ok = (
            has_pillow
            if has_pillow is not None
            else (importlib.util.find_spec("PIL") is not None)
        )
        if not pillow_ok:
            return None

    return f"--icon={ico_path.as_posix()}"


def build_pyinstaller_cmd(
    exe_name: str = DEFAULT_EXE_NAME,
    *,
    onedir: bool = False,
    here: Path | None = None,
    python_exe: str | None = None,
    pathsep: str | None = None,
    platform: str | None = None,
    has_pillow: bool | None = None,
) -> list[str]:
    """Construct the PyInstaller command list without executing it."""
    root = (here if here is not None else HERE).resolve()
    py = python_exe if python_exe is not None else sys.executable
    sep = pathsep if pathsep is not None else os.pathsep
    plat = platform if platform is not None else sys.platform

    icon_arg = _resolve_icon_arg(root, platform=plat, has_pillow=has_pillow)
    mode_flag = "--onedir" if onedir else "--onefile"
    cmd = [
        py,
        "-m",
        "PyInstaller",
        "--noconfirm",
        mode_flag,
        "--windowed",
        f"--name={exe_name}",
    ]
    if icon_arg is not None:
        cmd.append(icon_arg)
    for data_dir in DATA_DIRS:
        cmd.append(f"--add-data={(root / data_dir).as_posix()}{sep}{data_dir}")
    for mod in HIDDEN_IMPORTS:
        cmd.append(f"--hidden-import={mod}")
    for mod in EXCLUDED_MODULES:
        cmd.append(f"--exclude-module={mod}")
    cmd.append(str(root / "app.py"))
    return cmd


def dist_output_path(
    exe_name: str = DEFAULT_EXE_NAME,
    *,
    onedir: bool = False,
    here: Path | None = None,
    os_name: str | None = None,
) -> Path:
    """Return expected built executable path under dist/."""
    root = (here if here is not None else HERE).resolve()
    effective_os = os_name if os_name is not None else os.name
    binary_name = f"{exe_name}.exe" if effective_os == "nt" else exe_name
    if onedir:
        return root / "dist" / exe_name / binary_name
    return root / "dist" / binary_name


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    cmd = build_pyinstaller_cmd(args.exe_name, onedir=args.onedir)
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=HERE, check=True)
    print(f"\nBUILD OK: {dist_output_path(args.exe_name, onedir=args.onedir)}")


if __name__ == "__main__":
    main()
