"""
Tests for pywebview IPC look-handle caching (app.py) and deferred #tabColor LUT list DOM rendering (ui/index.html).
"""
from __future__ import annotations

import sys
import types

sys.dont_write_bytecode = True


def _install_usb_and_webview_stubs() -> None:
    def _blocked_usb(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("REAL USB BLOCKED")

    usb_mod = types.ModuleType("usb")
    usb_core = types.ModuleType("usb.core")
    usb_util = types.ModuleType("usb.util")
    usb_backend = types.ModuleType("usb.backend")
    usb_libusb1 = types.ModuleType("usb.backend.libusb1")
    libusb_pkg = types.ModuleType("libusb_package")

    usb_core.find = _blocked_usb  # type: ignore[attr-defined]
    usb_core.USBError = RuntimeError  # type: ignore[attr-defined]
    usb_libusb1.get_backend = _blocked_usb  # type: ignore[attr-defined]
    libusb_pkg.find = _blocked_usb  # type: ignore[attr-defined]
    libusb_pkg.get_libusb1_backend = _blocked_usb  # type: ignore[attr-defined]

    usb_mod.core = usb_core  # type: ignore[attr-defined]
    usb_mod.util = usb_util  # type: ignore[attr-defined]
    usb_mod.backend = usb_backend  # type: ignore[attr-defined]
    usb_backend.libusb1 = usb_libusb1  # type: ignore[attr-defined]

    sys.modules["usb"] = usb_mod
    sys.modules["usb.core"] = usb_core
    sys.modules["usb.util"] = usb_util
    sys.modules["usb.backend"] = usb_backend
    sys.modules["usb.backend.libusb1"] = usb_libusb1
    sys.modules["libusb_package"] = libusb_pkg

    if "webview" not in sys.modules:
        wv = types.ModuleType("webview")
        wv.OPEN_DIALOG = 10  # type: ignore[attr-defined]
        wv.SAVE_DIALOG = 20  # type: ignore[attr-defined]
        wv.Window = object  # type: ignore[attr-defined]
        wv.create_window = lambda *_a, **_kw: None  # type: ignore[attr-defined]
        wv.start = lambda *_a, **_kw: None  # type: ignore[attr-defined]
        sys.modules["webview"] = wv


_install_usb_and_webview_stubs()

import copy
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app
import lut_studio


class _FakeWindow:
    def __init__(self, save_target: str | list[str] | None = None) -> None:
        self.save_target = save_target
        self.calls: list[tuple[object, dict]] = []

    def create_file_dialog(self, mode: object, **kwargs: object) -> object:
        self.calls.append((mode, kwargs))
        return self.save_target

    def evaluate_js(self, _code: str) -> None:
        return None


class TestLookStoreIpc(unittest.TestCase):
    def test_usb_is_hard_blocked(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.core"].find()
        st = app.Api().check_usb()
        self.assertFalse(st["connected"])
        self.assertIn("REAL USB BLOCKED", st["mode"])

    def test_lazy_init_and_stripped_builtin_payload(self) -> None:
        api = app.Api()
        self.assertIn("_window", api.__dict__)
        for k in ("_look_store", "_rec_store", "_look_uid_seq"):
            self.assertNotIn(k, api.__dict__)

        previews = api.get_builtin_luts()
        full = lut_studio.get_builtin_presets()
        self.assertEqual(len(previews), 18)
        self.assertEqual(len(full), 18)
        self.assertIn("_look_store", api.__dict__)
        self.assertIn("_rec_store", api.__dict__)
        self.assertEqual(api.__dict__["_look_uid_seq"], 18)

        expected_keys = {"uid", "id", "name", "color", "matrix", "gamma"}
        uids = [p["uid"] for p in previews]
        self.assertEqual(uids, list(range(1, 19)))

        for prev, orig in zip(previews, full):
            self.assertEqual(set(prev.keys()), expected_keys)
            self.assertNotIn("grid", prev)
            self.assertNotIn("chroma", prev)
            self.assertNotIn("has_grid", prev)
            self.assertEqual(prev["id"], orig["id"])
            self.assertEqual(prev["name"], orig["name"])
            self.assertEqual(prev["color"], orig["color"])
            self.assertEqual(prev["matrix"], orig["matrix"])
            self.assertEqual(prev["gamma"], orig["gamma"])

        # Defensive copy check: mutating returned preview must not mutate internal store.
        previews[0]["name"] = "Mutated Local Copy"
        previews[0]["matrix"][0] = -1234
        previews[0]["gamma"][0] = 999
        stored_0 = api.__dict__["_look_store"][previews[0]["uid"]]
        self.assertEqual(stored_0["name"], full[0]["name"])
        self.assertEqual(stored_0["matrix"], full[0]["matrix"])
        self.assertEqual(stored_0["gamma"], full[0]["gamma"])

        # IPC payload reduction check.
        full_json = json.dumps(full)
        stripped_json = json.dumps(api.get_builtin_luts())
        handles_json = json.dumps([{"uid": u} for u in uids])
        self.assertLess(len(stripped_json), len(full_json) // 4)
        self.assertLess(len(handles_json), 300)

    def test_builtin_byte_parity_and_record_cache_reuse(self) -> None:
        api = app.Api()
        previews = api.get_builtin_luts()
        full = lut_studio.get_builtin_presets()
        expected_all = lut_studio.pack_zvlook_bin(full)

        handles = [{"uid": p["uid"]} for p in previews]
        self.assertEqual(api._pack_looks(handles), expected_all)
        self.assertEqual(len(api.__dict__["_rec_store"]), 18)

        # Warm fast-path calls must not invoke lut_studio.pack_zvlook_bin at all.
        with mock.patch.object(lut_studio, "pack_zvlook_bin", wraps=lut_studio.pack_zvlook_bin) as spy:
            self.assertEqual(api._pack_looks(handles), expected_all)
            self.assertEqual(api._pack_looks(previews), expected_all)
            self.assertEqual(spy.call_count, 0)

        # Legacy full dicts without uid delegate cleanly.
        self.assertEqual(api._pack_looks(full), expected_all)

        # Single-look parity across all 18 presets (covers both has_grid=1 and has_grid=0) + reversed order.
        for prev, orig in zip(previews, full):
            exp_one = lut_studio.pack_zvlook_bin([orig])
            self.assertEqual(api._pack_looks([{"uid": prev["uid"]}]), exp_one)
            self.assertEqual(api._pack_looks([prev]), exp_one)

        rev_handles = list(reversed(handles))
        rev_full = list(reversed(full))
        expected_rev = lut_studio.pack_zvlook_bin(rev_full)
        with mock.patch.object(lut_studio, "pack_zvlook_bin", wraps=lut_studio.pack_zvlook_bin) as spy:
            self.assertEqual(api._pack_looks(rev_handles), expected_rev)
            self.assertEqual(spy.call_count, 0)

    def test_real_lut_packs_56_3d_byte_identity(self) -> None:
        pack_dir = REPO_ROOT / "lut_packs_56"
        pack_files = sorted(pack_dir.glob("*.BIN"))
        self.assertEqual(len(pack_files), 4)

        api = app.Api()
        total_looks = 0
        with tempfile.TemporaryDirectory() as tmpdir:
            for pfile in pack_files:
                disk_raw = pfile.read_bytes()
                parsed = lut_studio.parse_bin_file(str(pfile))
                total_looks += len(parsed)
                expected = lut_studio.pack_zvlook_bin(parsed)
                self.assertEqual(disk_raw, expected)

                previews = api._register_looks(parsed)
                handles = [{"uid": p["uid"]} for p in previews]

                self.assertEqual(api._pack_looks(handles), disk_raw)
                self.assertEqual(api._pack_looks(previews), disk_raw)

                sd_res = api.push_luts_to_sd(handles, tmpdir, pfile.stem)
                self.assertTrue(sd_res["ok"])
                self.assertEqual(sd_res["bytes"], len(disk_raw))
                self.assertEqual(sd_res["count"], len(parsed))
                self.assertEqual(Path(sd_res["path"]).read_bytes(), disk_raw)

                exp_target = Path(tmpdir) / f"exported_{pfile.name}"
                api.set_window(_FakeWindow(str(exp_target)))  # type: ignore[arg-type]
                exp_res = api.export_lut_bin(handles)
                self.assertTrue(exp_res["ok"])
                self.assertEqual(exp_res["bytes"], len(disk_raw))
                self.assertEqual(exp_target.read_bytes(), disk_raw)

        self.assertEqual(total_looks, 56)

    def test_duplicate_ids_and_empty_or_non_ascii_ids_byte_parity(self) -> None:
        api = app.Api()
        portra = copy.deepcopy(lut_studio.BUILTIN_PRESETS[0])
        portra["gamma"] = lut_studio._make_s_curve(*portra["curve_params"])
        portra["chroma"] = [-12, -18, 6, -10, 118, 132, 140, 110]
        portra["has_grid"] = 1
        portra["grid"] = [(i * 7919) & 0x007F7F7F for i in range(405)]

        gold = copy.deepcopy(lut_studio.BUILTIN_PRESETS[1])
        gold["gamma"] = lut_studio._make_s_curve(*gold["curve_params"])
        gold["chroma"] = [4, -8, 12, -4, 124, 128, 136, 120]
        gold["has_grid"] = 1
        gold["grid"] = [((i + 17) * 6151) & 0x007F7F7F for i in range(405)]

        p_portra_a, p_portra_b, p_gold = api._register_looks([portra, copy.deepcopy(portra), gold])

        # Same uid repeated + distinct uid with duplicate "kodak_portra_400" id.
        dup_handles = [
            {"uid": p_portra_a["uid"]},
            {"uid": p_portra_a["uid"]},
            {"uid": p_portra_b["uid"]},
            {"uid": p_gold["uid"]},
        ]
        dup_full = [portra, portra, portra, gold]
        packed_dup = api._pack_looks(dup_handles)
        self.assertEqual(packed_dup, lut_studio.pack_zvlook_bin(dup_full))

        with tempfile.TemporaryDirectory() as tmpdir:
            bin_path = Path(tmpdir) / "DUP.BIN"
            bin_path.write_bytes(packed_dup)
            reparsed = lut_studio.parse_bin_file(str(bin_path))
            self.assertEqual(
                [r["id"] for r in reparsed],
                ["kodak_portra_400", "kodak_portra_400_1", "kodak_portra_400_2", "kodak_gold_200"],
            )

        # Long IDs colliding after 28-byte ASCII truncation, plus empty/non-ASCII IDs at idx > 0.
        prefix28 = "a" * 28
        long_a = dict(portra, id=prefix28 + "_first")
        long_b = dict(gold, id=prefix28 + "_second")
        no_id = dict(portra, id="")
        non_ascii_id = dict(gold, id="màu_đẹp"[1:2] * 0 + "日本語")  # pure non-ASCII -> empty ASCII
        reg_edge = api._register_looks([long_a, long_b, no_id, non_ascii_id])
        edge_handles = [{"uid": r["uid"]} for r in reg_edge]
        self.assertEqual(
            api._pack_looks(edge_handles),
            lut_studio.pack_zvlook_bin([long_a, long_b, no_id, non_ascii_id]),
        )

    def test_mutated_preview_dicts_and_mixed_inputs_byte_parity(self) -> None:
        api = app.Api()
        full = lut_studio.get_builtin_presets()
        previews = api.get_builtin_luts()
        # Warm _rec_store first to ensure mutations never return stale cached bytes or poison _rec_store.
        baseline = api._pack_looks([{"uid": p["uid"]} for p in previews])
        self.assertEqual(baseline, lut_studio.pack_zvlook_bin(full))

        # 1. Mutate name
        m_name_prev = copy.deepcopy(previews[0])
        m_name_full = copy.deepcopy(full[0])
        m_name_prev["name"] = "Portra Warm Edit"
        m_name_full["name"] = "Portra Warm Edit"
        self.assertEqual(api._pack_looks([m_name_prev]), lut_studio.pack_zvlook_bin([m_name_full]))

        # 2. Mutate matrix in place
        m_mat_prev = copy.deepcopy(previews[1])
        m_mat_full = copy.deepcopy(full[1])
        m_mat_prev["matrix"][0] = 910
        m_mat_prev["matrix"][4] = 1120
        m_mat_full["matrix"][0] = 910
        m_mat_full["matrix"][4] = 1120
        self.assertEqual(api._pack_looks([m_mat_prev]), lut_studio.pack_zvlook_bin([m_mat_full]))

        # 3. Mutate gamma in place
        m_gam_prev = copy.deepcopy(previews[2])
        m_gam_full = copy.deepcopy(full[2])
        m_gam_prev["gamma"][12] = 777
        m_gam_prev["gamma"][80] = 990
        m_gam_full["gamma"][12] = 777
        m_gam_full["gamma"][80] = 990
        self.assertEqual(api._pack_looks([m_gam_prev]), lut_studio.pack_zvlook_bin([m_gam_full]))

        # 4. Mutate/add chroma on stripped preview dict
        m_chr_prev = copy.deepcopy(previews[3])
        m_chr_full = copy.deepcopy(full[3])
        new_chroma = [15, -22, 9, -14, 130, 118, 142, 105]
        m_chr_prev["chroma"] = list(new_chroma)
        m_chr_full["chroma"] = list(new_chroma)
        self.assertEqual(api._pack_looks([m_chr_prev]), lut_studio.pack_zvlook_bin([m_chr_full]))

        # 5. Mutate/add grid (and has_grid) on stripped preview dict
        m_grd_prev = copy.deepcopy(previews[4])
        m_grd_full = copy.deepcopy(full[4])
        new_grid = [((i * 104729) & 0x007F7F7F) for i in range(405)]
        m_grd_prev["has_grid"] = 1
        m_grd_prev["grid"] = list(new_grid)
        m_grd_full["has_grid"] = 1
        m_grd_full["grid"] = list(new_grid)
        self.assertEqual(api._pack_looks([m_grd_prev]), lut_studio.pack_zvlook_bin([m_grd_full]))

        # 6. Mixed pack: {uid} handle + unmodified preview + mutated preview + legacy full dict
        legacy_custom = copy.deepcopy(full[10])
        legacy_custom["id"] = "legacy_cube_look"
        legacy_custom["name"] = "Legacy Cube Look"
        mixed_in = [
            {"uid": previews[5]["uid"]},
            previews[6],
            m_mat_prev,
            m_grd_prev,
            legacy_custom,
        ]
        mixed_exp = [full[5], full[6], m_mat_full, m_grd_full, legacy_custom]
        self.assertEqual(api._pack_looks(mixed_in), lut_studio.pack_zvlook_bin(mixed_exp))

        # Original cached store and _rec_store remain completely uncorrupted.
        self.assertEqual(api._pack_looks([{"uid": p["uid"]} for p in previews]), baseline)

    def test_tuple_sequences_empty_over_18_and_eviction_fail_closed(self) -> None:
        api = app.Api()
        base = lut_studio.get_builtin_presets()

        # Tuple sequence normalization in _register_looks hits fast path cleanly.
        tup_look = {
            "id": "tuple_look",
            "name": "Tuple Look",
            "color": "#abcdef",
            "matrix": tuple(base[0]["matrix"]),
            "chroma": tuple(base[0]["chroma"]),
            "gamma": tuple(base[0]["gamma"]),
            "has_grid": 1,
            "grid": tuple(base[0]["grid"]),
        }
        tup_prev = api._register_looks([tup_look])
        expected_tup = lut_studio.pack_zvlook_bin([tup_look])
        self.assertEqual(api._pack_looks(tup_prev), expected_tup)
        with mock.patch.object(lut_studio, "pack_zvlook_bin", wraps=lut_studio.pack_zvlook_bin) as spy:
            self.assertEqual(api._pack_looks(tup_prev), expected_tup)
            self.assertEqual(spy.call_count, 0)

        # Empty list raises ValueError (and API methods return {"ok": False}).
        with self.assertRaises(ValueError):
            api._pack_looks([])
        with tempfile.TemporaryDirectory() as tmpdir:
            res_empty = api.push_luts_to_sd([], tmpdir)
            self.assertFalse(res_empty["ok"])

        # > 18 items slices to ZVC_MAX_SLOTS (18) byte-identically.
        pack_dir = REPO_ROOT / "lut_packs_56"
        fuji_18 = lut_studio.parse_bin_file(str(pack_dir / "2_FUJI_FILM_3D.BIN"))
        sony_12 = lut_studio.parse_bin_file(str(pack_dir / "1_SONY_CL_3D.BIN"))
        full_24 = fuji_18 + sony_12[:6]
        prev_24 = api._register_looks(full_24)
        handles_24 = [{"uid": p["uid"]} for p in prev_24]
        self.assertEqual(api._pack_looks(handles_24), lut_studio.pack_zvlook_bin(full_24))

        # Unknown / unhashable uid fails closed with ValueError.
        for bad in ({"uid": 999999}, {"uid": -5}, {"uid": None}, {"uid": ["bad"]}):
            with self.assertRaises(ValueError):
                api._pack_looks([bad])

        # Bounded <= 512 cache eviction + fail-closed on evicted uid/preview.
        api_evict = app.Api()
        first_batch = api_evict.get_builtin_luts()
        # Warm _rec_store for first batch so we also verify _rec_store eviction.
        api_evict._pack_looks([{"uid": p["uid"]} for p in first_batch])
        self.assertEqual(len(api_evict.__dict__["_rec_store"]), 18)

        extra_looks = []
        for i in range(520):
            lk = copy.deepcopy(base[i % len(base)])
            lk["id"] = f"synthetic_{i:04d}"
            lk["name"] = f"Synthetic {i:04d}"
            extra_looks.append(lk)
        extra_prevs = api_evict._register_looks(extra_looks)

        look_store = api_evict.__dict__["_look_store"]
        rec_store = api_evict.__dict__["_rec_store"]
        self.assertEqual(len(look_store), 512)
        self.assertLessEqual(len(rec_store), 512)
        self.assertTrue(set(rec_store.keys()).issubset(set(look_store.keys())))

        # All 18 initial UIDs (1..18) plus first 8 synthetic UIDs (19..26) were evicted (18 + 520 - 512 = 26).
        for p in first_batch:
            self.assertNotIn(p["uid"], look_store)
            self.assertNotIn(p["uid"], rec_store)
            with self.assertRaises(ValueError):
                api_evict._pack_looks([{"uid": p["uid"]}])
            with self.assertRaises(ValueError):
                api_evict._pack_looks([p])  # stripped preview without grid must also fail closed!

        # Surviving tail UIDs pack byte-identically.
        tail_prevs = extra_prevs[-18:]
        tail_full = extra_looks[-18:]
        self.assertEqual(
            api_evict._pack_looks([{"uid": p["uid"]} for p in tail_prevs]),
            lut_studio.pack_zvlook_bin(tail_full),
        )

        # Fail-closed API surface: push_luts_to_sd / export_lut_bin error & cancel handling.
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_res = api_evict.push_luts_to_sd([first_batch[0]], tmpdir, "EVICTED.BIN")
            self.assertFalse(bad_res["ok"])
            self.assertFalse((Path(tmpdir) / "ZVC" / "EVICTED.BIN").exists())
            no_drive = api_evict.push_luts_to_sd([{"uid": tail_prevs[0]["uid"]}], "")
            self.assertFalse(no_drive["ok"])

        no_win_api = app.Api()
        self.assertEqual(no_win_api.export_lut_bin([{"uid": 1}]), {"ok": False, "error": "Window not ready"})
        api_evict.set_window(_FakeWindow(None))  # type: ignore[arg-type]
        cancel_res = api_evict.export_lut_bin([{"uid": tail_prevs[0]["uid"]}])
        self.assertEqual(cancel_res, {"ok": True, "cancelled": True})
        bad_exp = api_evict.export_lut_bin([{"uid": first_batch[0]["uid"]}])
        self.assertFalse(bad_exp["ok"])

    def test_ui_lazy_lut_list_dom_and_compact_export_payload(self) -> None:
        node = shutil.which("node")
        self.assertIsNotNone(node, "node runtime is required to verify ui/index.html JS behavior")

        api = app.Api()
        sample_builtins = api.get_builtin_luts()
        legacy_imported = lut_studio.get_builtin_presets()[0]
        legacy_imported["id"] = "imported_cube_1"
        legacy_imported["name"] = "Imported Cube 1"

        js_harness = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const htmlPath = process.argv[1];
const builtins = JSON.parse(process.argv[2]);
const legacyLook = JSON.parse(process.argv[3]);

const html = fs.readFileSync(htmlPath, 'utf8');
const scriptMatch = html.match(/<script>([\s\S]*?)<\/script>/);
assert(scriptMatch, 'Expected <script> block in ui/index.html');

// Verify initial HTML active classes: #tabMod active, #tabColor & #tabSound inactive.
assert(/id="tabMod"\s+class="tab-pane active"/.test(html), '#tabMod should start active');
assert(/id="tabColor"\s+class="tab-pane"/.test(html), '#tabColor should start inactive');

let lutListWriteCount = 0;
let callOrder = [];
let exportedPayloads = [];
let pushedPayloads = [];

function makeClassList(initial) {
  const set = new Set(initial || []);
  return {
    add: (c) => set.add(c),
    remove: (c) => set.delete(c),
    contains: (c) => set.has(c),
    toggle: (c, force) => {
      const on = force === undefined ? !set.has(c) : Boolean(force);
      if (on) set.add(c); else set.delete(c);
      return on;
    },
  };
}

class ImageDataStub {
  constructor(a, b, c) {
    if (typeof a === 'number') {
      this.width = a;
      this.height = b;
      this.data = new Uint8ClampedArray(a * b * 4);
    } else {
      this.data = a;
      this.width = b;
      this.height = c !== undefined ? c : (a.length / (4 * b));
    }
  }
}

function makeCanvasCtx() {
  return {
    fillStyle: '', strokeStyle: '', lineWidth: 1,
    createLinearGradient: () => ({ addColorStop: () => {} }),
    createRadialGradient: () => ({ addColorStop: () => {} }),
    fillRect: () => {}, strokeRect: () => {}, clearRect: () => {},
    beginPath: () => {}, moveTo: () => {}, lineTo: () => {},
    quadraticCurveTo: () => {}, arc: () => {}, closePath: () => {},
    fill: () => {}, stroke: () => {}, drawImage: () => {},
    createImageData: (w, h) => new ImageDataStub(w, h),
    getImageData: (_x, _y, w, h) => new ImageDataStub(w, h),
    putImageData: () => {},
  };
}

const elements = new Map();
function makeEl(id, initialClasses = []) {
  let _innerHTML = '';
  const isCanvas = id === 'created_canvas' || id === 'lutCanvas' || id === 'sndCanvas';
  const el = {
    id,
    value: id === 'slStr' ? '100' : (id === 'slSplit' ? '50' : (id === 'sdSelect' ? '/tmp/fake_sd' : '')),
    checked: true,
    disabled: false,
    width: isCanvas ? 520 : 64,
    height: isCanvas ? 235 : 32,
    style: {},
    children: [],
    classList: makeClassList(initialClasses),
    get childElementCount() { return this.children.length; },
    get firstElementChild() { return this.children[0] || null; },
    get innerHTML() { return _innerHTML; },
    set innerHTML(v) {
      _innerHTML = String(v);
      if (id === 'lutList') {
        lutListWriteCount++;
        callOrder.push('renderLutList:write');
      }
      if (v === '') this.children = [];
    },
    textContent: '',
    appendChild(child) {
      if (child && child._isFrag) {
        for (const c of child.children) this.appendChild(c);
        child.children = [];
        return child;
      }
      if (id === 'lutList') lutListWriteCount++;
      this.children.push(child);
      return child;
    },
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) this.children.splice(idx, 1);
      return child;
    },
    getContext: () => makeCanvasCtx(),
    querySelector: () => makeEl('sub'),
    querySelectorAll: () => [makeEl('s0'), makeEl('s1'), makeEl('s2'), makeEl('s3')],
  };
  return el;
}

function getEl(id) {
  if (!elements.has(id)) {
    const initCls = (id === 'tabMod' || id === 'navMod' || id === 'langEn' || id === 'mRam') ? ['active'] : [];
    elements.set(id, makeEl(id, initCls));
  }
  return elements.get(id);
}

const documentStub = {
  hidden: false,
  getElementById: (id) => getEl(id),
  querySelector: (sel) => {
    if (sel === '#tabColor .lut-lib h2') return makeEl('q1');
    return makeEl(sel);
  },
  querySelectorAll: () => [makeEl('qa0'), makeEl('qa1'), makeEl('qa2'), makeEl('qa3')],
  createElement: (tag) => makeEl('created_' + tag),
  createDocumentFragment: () => ({
    _isFrag: true,
    children: [],
    appendChild(c) { this.children.push(c); return c; },
  }),
  addEventListener: () => {},
};

const apiStub = {
  get_builtin_luts: async () => JSON.parse(JSON.stringify(builtins)),
  check_usb: async () => ({ connected: false, mode: 'Disconnected' }),
  list_sd_drives: async () => ([{ drive: '/tmp/fake_sd', label: 'Fake SD' }]),
  browse_lut_files: async () => ({ ok: true, looks: [JSON.parse(JSON.stringify(legacyLook))] }),
  export_lut_bin: async (payload) => {
    exportedPayloads.push(payload);
    return { ok: true, path: '/tmp/ABAYCINE.BIN', bytes: 38832 };
  },
  push_luts_to_sd: async (payload, drive, name) => {
    pushedPayloads.push({ payload, drive, name });
    return { ok: true, path: drive + '/ZVC/' + name, bytes: 38832, count: payload.length };
  },
};

const rafStub = (cb) => { cb(Date.now()); return 1; };
const perfStub = { now: () => Date.now() };
const urlStub = { createObjectURL: () => 'blob:fake', revokeObjectURL: () => {} };

const windowStub = {
  pywebview: { api: apiStub },
  addEventListener: () => {},
  requestAnimationFrame: rafStub,
  cancelAnimationFrame: () => {},
  performance: perfStub,
  ImageData: ImageDataStub,
  URL: urlStub,
  Uint8ClampedArray, Uint8Array, Int16Array, Uint32Array, Int32Array, Float32Array, Float64Array, ArrayBuffer,
};

const sandbox = {
  window: windowStub,
  document: documentStub,
  console,
  setInterval: () => 1,
  clearInterval: () => {},
  setTimeout: () => 1,
  clearTimeout: () => {},
  requestAnimationFrame: rafStub,
  cancelAnimationFrame: () => {},
  performance: perfStub,
  ImageData: ImageDataStub,
  URL: urlStub,
  Math, Number, String, Boolean, Array, Object, Date, JSON,
  Uint8ClampedArray, Uint8Array, Int16Array, Uint32Array, Int32Array, Float32Array, Float64Array, ArrayBuffer,
};

vm.createContext(sandbox);
vm.runInContext(scriptMatch[1], sandbox);

// Wrap renderPreview to record ordering relative to renderLutList inside switchTab('color').
const origRenderPreview = sandbox.renderPreview;
sandbox.renderPreview = function() {
  callOrder.push('renderPreview');
  return origRenderPreview.apply(this, arguments);
};

(async () => {
  // 1. Startup on default #tabMod: hidden #tabColor must perform ZERO #lutList DOM writes!
  await sandbox.initApp();
  assert.strictEqual(getEl('tabColor').classList.contains('active'), false);
  assert.strictEqual(lutListWriteCount, 0, 'Hidden #tabColor must skip #lutList DOM writes at startup');
  assert.strictEqual(getEl('lutList').children.length, 0);

  // 2. Switching to #tabSound keeps #tabColor hidden -> still ZERO #lutList DOM writes.
  sandbox.switchTab('sound');
  sandbox.renderLutList();
  assert.strictEqual(lutListWriteCount, 0, 'Hidden #tabColor on sound tab must still skip #lutList DOM writes');

  // 3. Switching to #tabColor activates #tabColor and runs renderLutList() BEFORE renderPreview().
  callOrder = [];
  sandbox.switchTab('color');
  assert.strictEqual(getEl('tabColor').classList.contains('active'), true);
  assert.strictEqual(getEl('lutList').children.length, 18, 'Expected 18 LUT rows once #tabColor is active');
  const firstWriteIdx = callOrder.indexOf('renderLutList:write');
  const firstPreviewIdx = callOrder.indexOf('renderPreview');
  assert(firstWriteIdx >= 0 && firstPreviewIdx > firstWriteIdx, 'switchTab("color") must call renderLutList() before renderPreview()');

  // 4. exportBin() sends compact { uid } handles for cached built-ins.
  await sandbox.exportBin();
  assert.strictEqual(exportedPayloads.length, 1);
  assert.strictEqual(exportedPayloads[0].length, 18);
  for (let i = 0; i < 18; i++) {
    assert.deepStrictEqual(Object.keys(exportedPayloads[0][i]), ['uid']);
    assert.strictEqual(exportedPayloads[0][i].uid, builtins[i].uid);
  }

  // 5. Importing a legacy full look without uid preserves full object while keeping { uid } handles for cached slots.
  await sandbox.importLuts();
  assert.strictEqual(getEl('lutList').children.length, 18);
  await sandbox.exportBin();
  assert.strictEqual(exportedPayloads.length, 2);
  const mixed = exportedPayloads[1];
  assert.strictEqual(mixed.length, 18);
  for (let i = 0; i < 17; i++) {
    assert.deepStrictEqual(Object.keys(mixed[i]), ['uid']);
  }
  assert.strictEqual(mixed[17].uid, undefined);
  assert.strictEqual(mixed[17].id, 'imported_cube_1');
  assert.strictEqual(mixed[17].grid.length, 405);

  // 6. pushToSD() works seamlessly with stripped preview dicts + imported legacy look.
  getEl('sdSelect').value = '/tmp/fake_sd';
  await sandbox.pushToSD();
  assert.strictEqual(pushedPayloads.length, 1);
  assert.strictEqual(pushedPayloads[0].payload.length, 18);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [
                node,
                "-e",
                js_harness,
                str(REPO_ROOT / "ui" / "index.html"),
                json.dumps(sample_builtins),
                json.dumps(legacy_imported),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"Node UI check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")


if __name__ == "__main__":
    unittest.main()
