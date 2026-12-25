#!/usr/bin/env python3
"""
Build CineA7C_v3.mod (SMOD v2 Freestanding Thumb) for Sony ILCE-7C FW 2.03.
Output: build/CineA7C_v3.mod

Full builds need arm-none-eabi-gcc (PATH or ARM_GCC_BIN) and a reference checkout holding
fw202_src/mlv2/{mod_v2.ld,pack_smod.py}, given by --ref-repo or ABAYCINE_REF_REPO.
--compile-only compiles every source without linking or packing; clang is enough for that.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RELOC_LAYOUT = HERE / "include" / "reference_layout_ilce7c.txt"

OUT_DIR = HERE / "build"
WORK_DIR = OUT_DIR / "_work"


def find_toolchain(compile_only: bool = False, ref_repo: Path | None = None) -> tuple[list[str], str | None, str | None]:
    """Return (compiler command, ld, readelf). ld/readelf are None for the clang fallback."""
    exe = ".exe" if os.name == "nt" else ""
    gcc = f"arm-none-eabi-gcc{exe}"
    candidates: list[Path] = []
    tc_env = os.environ.get("ARM_GCC_BIN", "").strip()
    if tc_env:
        candidates.append(Path(tc_env))
    if ref_repo:
        candidates.append(ref_repo / "toolchain")
    which_gcc = shutil.which("arm-none-eabi-gcc")
    if which_gcc:
        candidates.append(Path(which_gcc).resolve().parent)
    for c in candidates:
        found = c / gcc if (c / gcc).is_file() else next(c.rglob(gcc), None) if c.is_dir() else None
        if found:
            b = found.parent
            return [str(found)], str(b / f"arm-none-eabi-ld{exe}"), str(b / f"arm-none-eabi-readelf{exe}")
    clang = shutil.which("clang") if compile_only else None
    if clang:
        # clang rejects GCC's optimize("O2") attribute as unknown, which -Werror would make fatal
        return [clang, "--target=armv7a-none-eabi", "-Wno-unknown-attributes",
                "-Wno-unused-command-line-argument"], None, shutil.which("llvm-readelf")
    hint = " or install clang" if compile_only else ""
    raise SystemExit(f"ERROR: arm-none-eabi-gcc not found. Put it on PATH, set ARM_GCC_BIN{hint}.")


def find_mlv2_dir(ref_repo: Path | None) -> Path:
    """Locate the external linker script and packer needed for a full .mod build."""
    mlv2_dir = ref_repo / "fw202_src" / "mlv2" if ref_repo else None
    missing = [n for n in ("mod_v2.ld", "pack_smod.py") if not mlv2_dir or not (mlv2_dir / n).is_file()]
    if missing:
        where = f"not found in {mlv2_dir}" if mlv2_dir else "are not part of this repository"
        raise SystemExit(
            f"ERROR: {' and '.join(missing)} {where}.\n"
            "Pass --ref-repo <path> or set ABAYCINE_REF_REPO to an a7c-fw202-open-plugin checkout "
            "containing fw202_src/mlv2/mod_v2.ld and fw202_src/mlv2/pack_smod.py,\n"
            "or use --compile-only to check that the sources compile."
        )
    return mlv2_dir


def run(cmd: list[str], cwd: Path | None = None) -> str:
    print("+", " ".join(cmd), flush=True)
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if r.stdout:
        print(r.stdout.strip())
    if r.returncode != 0:
        if r.stderr:
            print(r.stderr.strip(), file=sys.stderr)
        raise SystemExit(r.returncode)
    return r.stdout


def check_relocs(readelf: str, obj_rel: str) -> None:
    rel = run([readelf, "-rW", obj_rel], cwd=HERE)
    for bad in ("R_ARM_ABS32", "R_ARM_GOT", "R_ARM_TARGET1", "R_ARM_PLT32", "R_ARM_JUMP_SLOT", "R_ARM_GLOB_DAT"):
        if bad in rel:
            raise SystemExit(f"ERROR: {obj_rel} contains forbidden relocation {bad}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Build CineA7C_v3.mod for Sony ILCE-7C FW 2.03")
    ap.add_argument("--ref-repo", type=Path,
                    default=os.environ.get("ABAYCINE_REF_REPO") or os.environ.get("REF_REPO") or None,
                    help="checkout providing fw202_src/mlv2/{mod_v2.ld,pack_smod.py} (env ABAYCINE_REF_REPO)")
    ap.add_argument("--compile-only", action="store_true", help="compile all sources, skip link and pack")
    args = ap.parse_args(argv)
    ref_repo = args.ref_repo.expanduser().resolve() if args.ref_repo else None

    mlv2_dir = None if args.compile_only else find_mlv2_dir(ref_repo)
    cc, ld, readelf = find_toolchain(args.compile_only, ref_repo)
    if readelf is None:
        print("NOTE: no ARM readelf found, skipping the forbidden-relocation check")

    shutil.rmtree(OUT_DIR, ignore_errors=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)

    cflags = [
        "-mthumb", "-mcpu=cortex-a5", "-mfpu=vfpv3-d16", "-mfloat-abi=softfp",
        "-Os", "-ffreestanding", "-fno-builtin", "-nostdlib", "-nostartfiles",
        "-fno-stack-protector", "-fomit-frame-pointer",
        "-fpie", "-fvisibility=hidden",
        "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
        "-DA7C_FW_203=1",
        "-Iinclude",
    ]

    c_files = ["ui_cine.c", "cine_telemetry.c", "cine_falsecolor.c", "cine_ogtag.c", "cine_menu.c", "cine_lookpicker.c", "cine_double.c", "main.c"]
    objs: list[str] = []
    for cf in c_files:
        obj_rel = f"build/_work/{Path(cf).stem}.o"
        run([*cc, *cflags, "-c", f"src/{cf}", "-o", obj_rel], cwd=HERE)
        if readelf:
            check_relocs(readelf, obj_rel)
        objs.append(obj_rel)

    s_obj_rel = "build/_work/cine_trampoline.o"
    run([*cc, *cflags, "-c", "src/cine_trampoline.S", "-o", s_obj_rel], cwd=HERE)
    if readelf:
        check_relocs(readelf, s_obj_rel)
    objs.append(s_obj_rel)

    if args.compile_only:
        print(f"\nCOMPILE OK: {len(objs)} objects in {WORK_DIR}")
        return

    libgcc = run([*cc, "-mthumb", "-mcpu=cortex-a5", "-mfpu=vfpv3-d16", "-mfloat-abi=softfp", "-print-libgcc-file-name"], cwd=HERE).strip()
    elf_rel = "build/_work/cine_a7c_v3.elf"
    run([ld, "--build-id=none", "-T", str(mlv2_dir / "mod_v2.ld"), *objs, libgcc, "-o", elf_rel], cwd=HERE)

    out_mod = OUT_DIR / "CineA7C_v3.mod"
    run([
        sys.executable, str(mlv2_dir / "pack_smod.py"),
        "--elf", elf_rel,
        "--name", "CineA7C v3",
        "--on", "cine_life",
        "--off", "cine_life",
        "--auto-on",
        "--bss", "98304",
        "--data-symbol", "cine_lut56_pkts",
        "--data-symbol", "dbl_jpg_qt",
        "--data-symbol", "fc_pal_data",
        "--hook", "0x065a1894:2de9f04184b0044602af0846:cine_event_push_trampoline",
        "--reloc-layout", "include/reference_layout_ilce7c.txt",
        "--out", "build/CineA7C_v3.mod",
    ], cwd=HERE)

    digest = hashlib.sha256(out_mod.read_bytes()).hexdigest()[:16]
    print(f"\nBUILD OK: {out_mod} ({out_mod.stat().st_size} bytes, sha256={digest}...)")


if __name__ == "__main__":
    main()
