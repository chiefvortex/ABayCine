#!/usr/bin/env python3
"""
Build CineA7C_v3.mod (SMOD v2 Freestanding Thumb) for Sony ILCE-7C FW 2.03.
Output: G:\BUILD LẠI A7C CINE PROJ\build\CineA7C_v3.mod
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REF_REPO = Path(r"C:\Users\lethi\.gemini\antigravity\scratch\a7c-fw202-open-plugin")
MLV2_DIR = REF_REPO / "fw202_src" / "mlv2"
RELOC_LAYOUT = HERE / "include" / "reference_layout_ilce7c.txt"

OUT_DIR = HERE / "build"
WORK_DIR = OUT_DIR / "_work"


def _resolve_tool(bin_dir: Path, stem: str) -> str | None:
    exts = (".exe", "") if os.name == "nt" else ("", ".exe")
    for ext in exts:
        cand = bin_dir / f"{stem}{ext}"
        if cand.is_file():
            return str(cand)
    return None


def _toolchain_from_dir(bin_dir: Path) -> tuple[str, str, str] | None:
    cc = _resolve_tool(bin_dir, "arm-none-eabi-gcc")
    ld = _resolve_tool(bin_dir, "arm-none-eabi-ld")
    if not cc or not ld:
        return None
    readelf = _resolve_tool(bin_dir, "arm-none-eabi-readelf") or shutil.which("arm-none-eabi-readelf") or ""
    return (cc, ld, readelf)


def find_toolchain(required: bool = True) -> tuple[str, str, str]:
    tc_env = os.environ.get("ARM_GCC_BIN", "").strip()
    candidates: list[Path] = []
    if tc_env:
        env_path = Path(tc_env)
        candidates.append(env_path.parent if env_path.is_file() else env_path)
    candidates.extend([
        REF_REPO / "toolchain" / "xpack-arm-none-eabi-gcc-15.2.1-1.1" / "bin",
        Path(r"C:\Projects\a7c-legacy-src\toolchain"),
    ])
    exts = (".exe", "") if os.name == "nt" else ("", ".exe")
    for c in candidates:
        found = _toolchain_from_dir(c)
        if found:
            return found
        if c.is_dir():
            for ext in exts:
                for match in c.rglob(f"arm-none-eabi-gcc{ext}"):
                    if match.is_file():
                        sub = _toolchain_from_dir(match.parent)
                        if sub:
                            return sub
    which_gcc = shutil.which("arm-none-eabi-gcc")
    if which_gcc:
        b = Path(which_gcc).resolve().parent
        ld = _resolve_tool(b, "arm-none-eabi-ld") or shutil.which("arm-none-eabi-ld")
        readelf = _resolve_tool(b, "arm-none-eabi-readelf") or shutil.which("arm-none-eabi-readelf") or ""
        if ld:
            return (str(Path(which_gcc).resolve()), str(Path(ld).resolve()), str(Path(readelf).resolve()) if readelf else "")
    if required:
        raise SystemExit("ERROR: arm-none-eabi-gcc not found. Set ARM_GCC_BIN.")
    return ("", "", "")


CC, LD, READELF = find_toolchain(required=False)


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


_FORBIDDEN_ARM_RELOCS: dict[int, str] = {
    2: "R_ARM_ABS32",
    5: "R_ARM_ABS32",
    20: "R_ARM_GLOB_DAT",
    21: "R_ARM_JUMP_SLOT",
    25: "R_ARM_GOT",
    26: "R_ARM_GOT",
    27: "R_ARM_PLT32",
    38: "R_ARM_TARGET1",
    95: "R_ARM_GOT",
    96: "R_ARM_GOT",
    97: "R_ARM_GOT",
    98: "R_ARM_GOT",
    99: "R_ARM_GOT",
    107: "R_ARM_GOT",
}


def _check_relocs_elf32(data: bytes, obj_rel: str) -> bool:
    if len(data) < 52 or data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
        return False
    e_machine = struct.unpack_from("<H", data, 18)[0]
    if e_machine != 40:  # EM_ARM
        return False
    e_shoff, _, _, _, _, e_shentsize, e_shnum, _ = struct.unpack_from("<IIHHHHHH", data, 32)
    if e_shoff == 0 or e_shentsize < 40:
        return e_shnum == 0
    if e_shnum == 0:
        if e_shoff + 40 > len(data):
            return False
        e_shnum = struct.unpack_from("<I", data, e_shoff + 20)[0]
    if e_shoff + e_shnum * e_shentsize > len(data):
        return False

    for idx in range(e_shnum):
        sh_off = e_shoff + idx * e_shentsize
        _, sh_type, _, _, sec_off, sec_size, _, _, _, sh_entsize = struct.unpack_from("<10I", data, sh_off)
        if sh_type not in (4, 9):  # SHT_RELA=4, SHT_REL=9
            continue
        entsz = sh_entsize or (12 if sh_type == 4 else 8)
        min_esz = 12 if sh_type == 4 else 8
        if entsz < min_esz or sec_off + sec_size > len(data) or (sec_size % entsz) != 0:
            return False
        for roff in range(sec_off, sec_off + sec_size, entsz):
            r_info = struct.unpack_from("<I", data, roff + 4)[0]
            bad = _FORBIDDEN_ARM_RELOCS.get(r_info & 0xFF)
            if bad is not None:
                raise SystemExit(f"ERROR: {obj_rel} contains forbidden relocation {bad}")
    return True


def check_relocs(obj_rel: str, readelf_bin: str | None = None) -> None:
    obj_path = Path(obj_rel)
    if not obj_path.is_absolute():
        obj_path = HERE / obj_path
    data = obj_path.read_bytes()
    if _check_relocs_elf32(data, obj_rel):
        return
    re_cmd = readelf_bin if readelf_bin is not None else READELF
    if not re_cmd:
        raise SystemExit(f"ERROR: {obj_rel} is not a valid 32-bit little-endian ARM ELF and readelf is unavailable")
    rel = run([re_cmd, "-rW", obj_rel], cwd=HERE)
    for bad in ("R_ARM_ABS32", "R_ARM_GOT", "R_ARM_TARGET1", "R_ARM_PLT32", "R_ARM_JUMP_SLOT", "R_ARM_GLOB_DAT"):
        if bad in rel:
            raise SystemExit(f"ERROR: {obj_rel} contains forbidden relocation {bad}")


def _compile_tu(cmd: list[str], cwd: Path) -> tuple[list[str], subprocess.CompletedProcess[str]]:
    return (cmd, subprocess.run(cmd, cwd=cwd, capture_output=True, text=True))


def main() -> None:
    cc, ld, readelf = (CC, LD, READELF) if (CC and LD) else find_toolchain(required=True)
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
        f"-I{MLV2_DIR}",
    ]

    c_files = ["ui_cine.c", "cine_telemetry.c", "cine_falsecolor.c", "cine_ogtag.c", "cine_menu.c", "cine_lookpicker.c", "cine_double.c", "main.c"]
    tu_specs = [(f"src/{cf}", f"build/_work/{Path(cf).stem}.o") for cf in c_files]
    tu_specs.append(("src/cine_trampoline.S", "build/_work/cine_trampoline.o"))
    objs = [obj_rel for _, obj_rel in tu_specs]

    max_workers = min(len(tu_specs), max(1, os.cpu_count() or 4))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [
            pool.submit(_compile_tu, [cc, *cflags, "-c", src_rel, "-o", obj_rel], HERE)
            for src_rel, obj_rel in tu_specs
        ]
        results = [fut.result() for fut in futs]

    for (_, obj_rel), (cmd, r) in zip(tu_specs, results):
        print("+", " ".join(cmd), flush=True)
        if r.stdout:
            print(r.stdout.strip())
        if r.returncode != 0:
            if r.stderr:
                print(r.stderr.strip(), file=sys.stderr)
            raise SystemExit(r.returncode)
        check_relocs(obj_rel, readelf_bin=readelf)

    libgcc = run([cc, "-mthumb", "-mcpu=cortex-a5", "-mfpu=vfpv3-d16", "-mfloat-abi=softfp", "-print-libgcc-file-name"], cwd=HERE).strip()
    elf_rel = "build/_work/cine_a7c_v3.elf"
    run([ld, "--build-id=none", "-T", str(MLV2_DIR / "mod_v2.ld"), *objs, libgcc, "-o", elf_rel], cwd=HERE)

    out_mod = OUT_DIR / "CineA7C_v3.mod"
    run([
        sys.executable, str(MLV2_DIR / "pack_smod.py"),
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
