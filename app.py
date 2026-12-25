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
    def _look_caches(self) -> tuple[dict, dict]:
        d = self.__dict__
        d.setdefault("_look_uid_seq", 0)
        return d.setdefault("_look_store", {}), d.setdefault("_rec_store", {})

    def _register_looks(self, full_looks: list) -> list[dict]:
        look_store, rec_store = self._look_caches()
        seq = self.__dict__["_look_uid_seq"]
        out: list[dict] = []
        for lk in full_looks:
            if not isinstance(lk, dict):
                raise TypeError("Look entry must be a dict")
            seq += 1
            uid = seq
            snap = {k: (list(v) if isinstance(v, list) else v) for k, v in lk.items() if k != "uid"}
            for k in ("matrix", "chroma", "gamma", "grid"):
                if snap.get(k) is not None and not isinstance(snap[k], list):
                    snap[k] = list(snap[k])
            look_store[uid] = snap
            while len(look_store) > 512:
                old_uid = next(iter(look_store))
                del look_store[old_uid]
                rec_store.pop(old_uid, None)
            mat = snap.get("matrix")
            gam = snap.get("gamma")
            out.append({
                "uid": uid,
                "id": snap.get("id"),
                "name": snap.get("name"),
                "color": snap.get("color"),
                "matrix": list(mat) if mat is not None else None,
                "gamma": list(gam) if gam is not None else None,
            })
        self.__dict__["_look_uid_seq"] = seq
        return out

    def _pack_looks(self, looks: list) -> bytes:
        if not looks:
            return lut_studio.pack_zvlook_bin(looks)
        import struct
        import zlib

        look_store, rec_store = self._look_caches()
        items = looks[: lut_studio.ZVC_MAX_SLOTS]
        resolved: list = []
        uid_slots: list[tuple[object, dict]] = []
        seen_ids: set[bytes] = set()
        fast_ok = True

        for item in items:
            if not isinstance(item, dict) or "uid" not in item:
                fast_ok = False
                resolved.append(item)
                continue
            uid = item["uid"]
            try:
                stored = look_store.get(uid)
            except TypeError as exc:
                raise ValueError(f"Invalid look uid: {uid!r}") from exc
            if stored is None:
                raise ValueError(f"Unknown or evicted look uid: {uid!r}")
            mutated = False
            if len(item) > 1:
                for k, v in item.items():
                    if k != "uid" and (stored.get(k) != v or (k not in stored and v is not None)):
                        mutated = True
                        break
            if mutated:
                fast_ok = False
                merged = dict(stored)
                for k, v in item.items():
                    if k != "uid":
                        merged[k] = v
                resolved.append(merged)
                continue
            resolved.append(stored)
            if fast_ok:
                sid = stored.get("id")
                raw_id = sid.encode("ascii", errors="ignore")[:28] if isinstance(sid, str) and sid else b""
                if not raw_id or raw_id in seen_ids:
                    fast_ok = False
                else:
                    seen_ids.add(raw_id)
                    uid_slots.append((uid, stored))

        if not fast_ok:
            return lut_studio.pack_zvlook_bin(resolved)

        rec_len = lut_studio.ZVC_REC_BYTES
        recs: list[bytes] = []
        for uid, stored in uid_slots:
            rec = rec_store.get(uid)
            if rec is None:
                rec = lut_studio.pack_zvlook_bin([stored])[20 : 20 + rec_len]
                rec_store[uid] = rec
            recs.append(rec)
        hdr = lut_studio.ZVC_HDR_MAGIC + struct.pack("<III", 1, len(recs), rec_len)
        body = hdr + b"".join(recs)
        return body + struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF)

    def get_builtin_luts(self) -> list:
        return self._register_looks(lut_studio.get_builtin_presets())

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
            raw = self._pack_looks(looks)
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
            raw = self._pack_looks(looks)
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
