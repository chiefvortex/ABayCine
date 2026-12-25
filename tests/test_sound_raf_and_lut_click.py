"""
Pure-stdlib unittest + Node vm tests for:
1. O(1) #lutList click active-row update, createElement XSS safety, and removeLut.
2. Shutter Sound Studio rAF slider coalescing, flushSoundRebuild race safety,
   AudioBuffer preview caching, and active AudioBufferSourceNode stop.
3. app.py ShutterSound.mod SDS contract validation, unplugged SD drive guard,
   atomic sibling-.tmp writes with error cleanup, and _clean_sound_name hardening.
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

import base64
import json
import os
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
    def __init__(self, save_target: str | list[str] | tuple[str, ...] | None = None) -> None:
        self.save_target = save_target
        self.calls: list[tuple[object, dict[str, object]]] = []

    def create_file_dialog(self, mode: object, **kwargs: object) -> object:
        self.calls.append((mode, kwargs))
        return self.save_target

    def evaluate_js(self, _code: str) -> None:
        return None


def _b64_bytes(size: int, fill: int = 0x5A) -> str:
    return base64.b64encode(bytes([fill]) * size).decode("ascii")


class TestSoundRafAndLutClick(unittest.TestCase):
    def test_usb_is_hard_blocked(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
            sys.modules["usb.core"].find()
        st = app.Api().check_usb()
        self.assertFalse(st["connected"])
        self.assertIn("REAL USB BLOCKED", st["mode"])

    def test_clean_sound_name_edge_cases(self) -> None:
        api = app.Api()
        self.assertEqual(api._clean_sound_name("01_shutter.bin"), "01_shutter.bin")
        self.assertEqual(api._clean_sound_name("02_LEICA_M6.BIN"), "02_LEICA_M6.BIN")
        self.assertEqual(api._clean_sound_name("leica_click"), "leica_click.bin")
        self.assertEqual(api._clean_sound_name("my_click..."), "my_click.bin")
        self.assertEqual(api._clean_sound_name("01_click..bin"), "01_click.bin")

        for degenerate in ("", "...", ".", "..", "___", "._._.", ".bin", "....bin", "___.bin", "..._.BIN"):
            cleaned = api._clean_sound_name(degenerate)
            self.assertEqual(cleaned, "01_shutter.bin", msg=f"Failed fallback for {degenerate!r}")

        self.assertEqual(api._clean_sound_name("bin"), "bin.bin")
        self.assertEqual(api._clean_sound_name("../../etc/passwd"), "passwd.bin")
        self.assertEqual(api._clean_sound_name(r"C:\fakepath\..\03_nikon.bin"), "03_nikon.bin")

        xss_cleaned = api._clean_sound_name('<img src=x onerror=alert(1)>.bin')
        self.assertNotIn("<", xss_cleaned)
        self.assertNotIn(">", xss_cleaned)
        self.assertTrue(xss_cleaned.lower().endswith(".bin"))

    def test_sds_validation_contract_push_and_export(self) -> None:
        api = app.Api()
        with tempfile.TemporaryDirectory() as td:
            sd_dir = Path(td) / "sd"
            sd_dir.mkdir()
            export_dir = Path(td) / "exports"
            export_dir.mkdir()

            # Valid Sony ShutterSound.mod SDS sizes: 0 < n <= 0x7300, n % 32 == 0, n % 512 != 0
            for valid_sz in (32, 64, 480, 544, 7744, 29440):
                b64 = _b64_bytes(valid_sz, fill=valid_sz & 0xFF)
                res_push = api.push_sound_to_sd(b64, str(sd_dir), f"snd_{valid_sz}.bin")
                self.assertTrue(res_push["ok"], msg=f"Expected {valid_sz} B to pass push: {res_push}")
                self.assertEqual(res_push["bytes"], valid_sz)
                self.assertEqual(Path(res_push["path"]).read_bytes(), bytes([valid_sz & 0xFF]) * valid_sz)

                out_file = export_dir / f"exp_{valid_sz}.bin"
                win = _FakeWindow(str(out_file))
                api.set_window(win)  # type: ignore[arg-type]
                res_exp = api.export_sound_bin(b64, f"exp_{valid_sz}.bin")
                self.assertTrue(res_exp["ok"], msg=f"Expected {valid_sz} B to pass export: {res_exp}")
                self.assertEqual(res_exp["bytes"], valid_sz)
                self.assertEqual(out_file.read_bytes(), bytes([valid_sz & 0xFF]) * valid_sz)

            # Invalid payloads: empty, malformed base64, > 0x7300, non-32-aligned, exact 512-byte multiples
            invalid_payloads: list[tuple[str, object]] = [
                ("empty_0B", ""),
                ("bad_b64_chars", "not!valid!base64$$$"),
                ("bad_b64_pad", "abc"),
                ("non_string", None),
                ("unaligned_1B", _b64_bytes(1)),
                ("unaligned_31B", _b64_bytes(31)),
                ("unaligned_33B", _b64_bytes(33)),
                ("unaligned_29439B", _b64_bytes(29439)),
                ("sector_512B", _b64_bytes(512)),
                ("sector_1024B", _b64_bytes(1024)),
                ("sector_29184B", _b64_bytes(29184)),
                ("oversize_29472B", _b64_bytes(0x7300 + 32)),
                ("oversize_32800B", _b64_bytes(32800)),
            ]
            for label, bad_b64 in invalid_payloads:
                res_p = api.push_sound_to_sd(bad_b64, str(sd_dir), f"bad_{label}.bin")  # type: ignore[arg-type]
                self.assertFalse(res_p["ok"], msg=f"push_sound_to_sd must reject {label}")
                self.assertFalse((sd_dir / "SOUNDS" / f"bad_{label}.bin").exists())

                win_bad = _FakeWindow(str(export_dir / f"bad_{label}.bin"))
                api.set_window(win_bad)  # type: ignore[arg-type]
                res_e = api.export_sound_bin(bad_b64, f"bad_{label}.bin")  # type: ignore[arg-type]
                self.assertFalse(res_e["ok"], msg=f"export_sound_bin must reject {label}")
                self.assertEqual(len(win_bad.calls), 0, msg=f"Save dialog must not open for invalid {label}")
                self.assertFalse((export_dir / f"bad_{label}.bin").exists())

    def test_push_sound_unplugged_drive_creates_no_phantom_dir(self) -> None:
        api = app.Api()
        valid_b64 = _b64_bytes(544)

        self.assertEqual(
            api.push_sound_to_sd(valid_b64, "", "01_shutter.bin"),
            {"ok": False, "error": "No SD drive selected."},
        )

        with tempfile.TemporaryDirectory() as td:
            unplugged = Path(td) / "unplugged_volume"
            res = api.push_sound_to_sd(valid_b64, str(unplugged), "01_shutter.bin")
            self.assertFalse(res["ok"])
            self.assertIn("not found", res["error"].lower())
            self.assertFalse(unplugged.exists(), "Unplugged SD path must never create phantom folders")

            not_a_dir = Path(td) / "regular_file.img"
            not_a_dir.write_bytes(b"x")
            res_file = api.push_sound_to_sd(valid_b64, str(not_a_dir), "01_shutter.bin")
            self.assertFalse(res_file["ok"])
            self.assertIn("not found", res_file["error"].lower())

    def test_atomic_write_and_temp_cleanup_on_failure(self) -> None:
        api = app.Api()
        self.assertEqual(
            api.export_sound_bin(_b64_bytes(544), "01_shutter.bin"),
            {"ok": False, "error": "Window not ready"},
        )

        with tempfile.TemporaryDirectory() as td:
            sd_dir = Path(td) / "sd"
            sd_dir.mkdir()
            exp_dir = Path(td) / "exp"
            exp_dir.mkdir()

            # Cancelled save dialog returns clean cancelled response
            api.set_window(_FakeWindow(None))  # type: ignore[arg-type]
            self.assertEqual(api.export_sound_bin(_b64_bytes(544), "..."), {"ok": True, "cancelled": True})

            # Tuple/list return from pywebview SAVE_DIALOG with cleaned filename
            win_list = _FakeWindow([str(exp_dir / "01_shutter.bin")])
            api.set_window(win_list)  # type: ignore[arg-type]
            res_ok = api.export_sound_bin(_b64_bytes(544, fill=0x11), "...")
            self.assertTrue(res_ok["ok"])
            self.assertEqual(win_list.calls[0][1]["save_filename"], "01_shutter.bin")

            # Seed existing valid destination files on both SD and export folder
            orig_sd_bytes = bytes([0xAA]) * 544
            res_seed = api.push_sound_to_sd(base64.b64encode(orig_sd_bytes).decode("ascii"), str(sd_dir), "01_shutter.bin")
            self.assertTrue(res_seed["ok"])
            sd_target = Path(res_seed["path"])
            exp_target = exp_dir / "01_shutter.bin"
            self.assertEqual(sd_target.read_bytes(), orig_sd_bytes)
            self.assertEqual(list((sd_dir / "SOUNDS").glob("*.tmp")), [])
            self.assertEqual(list(exp_dir.glob("*.tmp")), [])

            # Simulate mid-swap os.replace failure: existing file must stay intact and .tmp must be unlinked
            new_b64 = _b64_bytes(608, fill=0xBB)
            with mock.patch("os.replace", side_effect=OSError("Simulated SD removal during rename")):
                fail_sd = api.push_sound_to_sd(new_b64, str(sd_dir), "01_shutter.bin")
                self.assertFalse(fail_sd["ok"])
                fail_exp = api.export_sound_bin(new_b64, "01_shutter.bin")
                self.assertFalse(fail_exp["ok"])

            self.assertEqual(sd_target.read_bytes(), orig_sd_bytes, "Existing SD .bin must remain uncorrupted")
            self.assertEqual(exp_target.read_bytes(), bytes([0x11]) * 544, "Existing exported .bin must remain uncorrupted")
            self.assertEqual([p.name for p in (sd_dir / "SOUNDS").iterdir()], ["01_shutter.bin"])
            self.assertEqual([p.name for p in exp_dir.iterdir()], ["01_shutter.bin"])

    def test_ui_lut_click_xss_and_sound_raf_cache_in_node_vm(self) -> None:
        node = shutil.which("node")
        self.assertIsNotNone(node, "node runtime is required for ui/index.html vm verification")

        presets = lut_studio.get_builtin_presets()
        # Strip large 3D grid payload for quick test invocation while keeping color/name/matrix/gamma
        compact_presets = [
            {
                "id": p["id"],
                "name": p["name"],
                "color": p["color"],
                "matrix": p["matrix"],
                "gamma": p["gamma"],
            }
            for p in presets
        ]

        js_harness = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const htmlPath = process.argv[1];
const builtinPresets = JSON.parse(process.argv[2]);
const html = fs.readFileSync(htmlPath, 'utf8');
const scriptMatch = html.match(/<script>([\s\S]*?)<\/script>/);
assert(scriptMatch, 'Expected <script> block in ui/index.html');

let lutListInnerHtmlClears = 0;
let lutListAppendCalls = 0;
let createElementCalls = 0;
let rowInnerHtmlSets = 0;
let rowClassNameWrites = 0;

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

// Intentionally omit .classList on created row elements to prove PR #18 stub compatibility!
function makeCreatedEl(tag) {
  let _innerHTML = '';
  let _className = '';
  const isCanvas = tag === 'canvas';
  return {
    tagName: tag.toUpperCase(),
    value: '',
    title: '',
    type: '',
    disabled: false,
    width: isCanvas ? 520 : 0,
    height: isCanvas ? 235 : 0,
    style: {},
    children: [],
    get childElementCount() { return this.children.length; },
    get firstElementChild() { return this.children[0] || null; },
    get className() { return _className; },
    set className(v) {
      _className = String(v);
      if (_className.startsWith('lut-item')) rowClassNameWrites++;
    },
    get innerHTML() { return _innerHTML; },
    set innerHTML(v) {
      rowInnerHtmlSets++;
      _innerHTML = String(v);
      if (v === '') this.children = [];
    },
    textContent: '',
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    getContext: () => makeCanvasCtx(),
  };
}

const elements = new Map();
function makeNamedEl(id, initialClasses = []) {
  let _innerHTML = '';
  const defaults = {
    slStr: '100',
    slSplit: '50',
    sdSelect: '/tmp/fake_sd',
    sdSelectSound: '/tmp/fake_sd',
    sndOutName: '01_shutter.bin',
    slSndStart: '0',
    slSndDur: '300',
    slSndGain: '-1',
    slSndFade: '5',
  };
  const isCanvas = id === 'lutCanvas' || id === 'sndCanvas';
  return {
    id,
    value: Object.prototype.hasOwnProperty.call(defaults, id) ? defaults[id] : '',
    checked: true,
    disabled: false,
    width: id === 'sndCanvas' ? 540 : (isCanvas ? 520 : 64),
    height: id === 'sndCanvas' ? 155 : (isCanvas ? 235 : 32),
    style: {},
    children: [],
    className: initialClasses.join(' '),
    classList: makeClassList(initialClasses),
    get childElementCount() { return this.children.length; },
    get firstElementChild() { return this.children[0] || null; },
    get innerHTML() { return _innerHTML; },
    set innerHTML(v) {
      _innerHTML = String(v);
      if (id === 'lutList') lutListInnerHtmlClears++;
      if (v === '') this.children = [];
    },
    textContent: '',
    appendChild(child) {
      if (child && child._isFrag) {
        for (const c of child.children) this.appendChild(c);
        child.children = [];
        return child;
      }
      if (id === 'lutList') lutListAppendCalls++;
      this.children.push(child);
      return child;
    },
    removeChild(child) {
      const i = this.children.indexOf(child);
      if (i >= 0) this.children.splice(i, 1);
      return child;
    },
    getContext: () => makeCanvasCtx(),
    querySelector: () => makeNamedEl('sub'),
    querySelectorAll: () => [makeNamedEl('s0'), makeNamedEl('s1'), makeNamedEl('s2'), makeNamedEl('s3')],
  };
}

function getEl(id) {
  if (!elements.has(id)) {
    const initCls = (id === 'tabMod' || id === 'navMod' || id === 'langEn' || id === 'mRam') ? ['active'] : [];
    elements.set(id, makeNamedEl(id, initCls));
  }
  return elements.get(id);
}

// Controlled rAF queue for deterministic frame testing
let nextRafId = 1;
const rafCallbacks = new Map();
const cancelledRafIds = [];
function queueRaf(cb) {
  const id = nextRafId++;
  rafCallbacks.set(id, cb);
  return id;
}
function cancelRaf(id) {
  cancelledRafIds.push(id);
  rafCallbacks.delete(id);
}
function stepAnimationFrame() {
  const entries = Array.from(rafCallbacks.entries());
  rafCallbacks.clear();
  for (const [, cb] of entries) cb(Date.now());
  return entries.length;
}

// Controlled WebAudio + OfflineAudioContext mocks
let offlineConstructCount = 0;
let holdOfflineRender = false;
let pendingOfflineResolvers = [];

class FakeAudioBuffer {
  constructor(channels, length, sampleRate) {
    this.numberOfChannels = channels;
    this.length = length;
    this.sampleRate = sampleRate;
    this._ch0 = new Float32Array(length);
    this.copyCalls = 0;
  }
  copyToChannel(src, ch) {
    assert.strictEqual(ch, 0);
    this.copyCalls++;
    this._ch0.set(src.subarray(0, this.length));
  }
  getChannelData(ch) {
    assert.strictEqual(ch, 0);
    return this._ch0;
  }
}

class FakeOfflineAudioContext {
  constructor(channels, length, sampleRate) {
    offlineConstructCount++;
    this.channels = channels;
    this.length = length;
    this.sampleRate = sampleRate;
    this.destination = {};
    this._srcBuf = null;
  }
  createBuffer(ch, len, rate) {
    return new FakeAudioBuffer(ch, len, rate);
  }
  createBufferSource() {
    const self = this;
    return {
      buffer: null,
      connect() { self._srcBuf = this.buffer; },
      start() {},
    };
  }
  startRendering() {
    const out = new FakeAudioBuffer(1, this.length, this.sampleRate);
    if (this._srcBuf) {
      const inData = this._srcBuf.getChannelData(0);
      const outData = out.getChannelData(0);
      for (let i = 0; i < outData.length; i++) {
        const srcIdx = Math.min(inData.length - 1, Math.floor((i * inData.length) / outData.length));
        outData[i] = inData[srcIdx] || 0;
      }
    }
    if (holdOfflineRender) {
      return new Promise((resolve) => {
        pendingOfflineResolvers.push(() => resolve(out));
      });
    }
    return Promise.resolve(out);
  }
}

let audioCtxCreateBufferCalls = 0;
let audioCtxCreateSourceCalls = 0;
let createdSources = [];
let throwOnStop = false;

class FakeAudioContext {
  constructor() {
    this.state = 'running';
    this.destination = { kind: 'destination' };
  }
  resume() { this.state = 'running'; return Promise.resolve(); }
  createBuffer(ch, len, rate) {
    audioCtxCreateBufferCalls++;
    return new FakeAudioBuffer(ch, len, rate);
  }
  createBufferSource() {
    audioCtxCreateSourceCalls++;
    const src = {
      buffer: null,
      connectedTo: null,
      started: false,
      stopped: false,
      disconnected: false,
      onended: null,
      connect(dest) { this.connectedTo = dest; },
      start() { this.started = true; },
      stop() {
        this.stopped = true;
        if (throwOnStop) throw new Error('InvalidStateError');
      },
      disconnect() { this.disconnected = true; },
    };
    createdSources.push(src);
    return src;
  }
}

const pushedSounds = [];
const exportedSounds = [];
const apiStub = {
  get_builtin_luts: async () => JSON.parse(JSON.stringify(builtinPresets)),
  check_usb: async () => ({ connected: false, mode: 'Disconnected' }),
  list_sd_drives: async () => ([{ drive: '/tmp/fake_sd', label: 'Fake SD' }]),
  push_sound_to_sd: async (b64, drive, fname) => {
    const raw = Buffer.from(b64, 'base64');
    pushedSounds.push({ len: raw.length, drive, fname, raw: Uint8Array.from(raw) });
    return { ok: true, path: `${drive}/SOUNDS/${fname}`, bytes: raw.length };
  },
  export_sound_bin: async (b64, fname) => {
    const raw = Buffer.from(b64, 'base64');
    exportedSounds.push({ len: raw.length, fname, raw: Uint8Array.from(raw) });
    return { ok: true, path: `/tmp/${fname}`, bytes: raw.length };
  },
};

const documentStub = {
  hidden: false,
  getElementById: (id) => getEl(id),
  querySelector: (sel) => makeNamedEl('q_' + sel),
  querySelectorAll: () => [makeNamedEl('qa0'), makeNamedEl('qa1'), makeNamedEl('qa2'), makeNamedEl('qa3')],
  createElement: (tag) => { createElementCalls++; return makeCreatedEl(tag); },
  createDocumentFragment: () => ({
    _isFrag: true,
    children: [],
    appendChild(c) { this.children.push(c); return c; },
  }),
  addEventListener: () => {},
};

const windowStub = {
  pywebview: { api: apiStub },
  addEventListener: () => {},
  requestAnimationFrame: queueRaf,
  cancelAnimationFrame: cancelRaf,
  AudioContext: FakeAudioContext,
  OfflineAudioContext: FakeOfflineAudioContext,
  ImageData: ImageDataStub,
  URL: { createObjectURL: () => 'blob:fake', revokeObjectURL: () => {} },
  performance: { now: () => Date.now() },
};

const sandbox = {
  window: windowStub,
  document: documentStub,
  console,
  setInterval: () => 1,
  clearInterval: () => {},
  setTimeout: () => 1,
  clearTimeout: () => {},
  requestAnimationFrame: queueRaf,
  cancelAnimationFrame: cancelRaf,
  AudioContext: FakeAudioContext,
  OfflineAudioContext: FakeOfflineAudioContext,
  ImageData: ImageDataStub,
  btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
  atob: (b) => Buffer.from(b, 'base64').toString('binary'),
  Math, Number, String, Boolean, Array, Object, Date, JSON, Promise, RegExp, Error,
  Uint8ClampedArray, Uint8Array, Int16Array, Uint32Array, Int32Array, Float32Array, Float64Array, ArrayBuffer,
};

vm.createContext(sandbox);
vm.runInContext(scriptMatch[1], sandbox);

let previewCalls = 0;
const origRenderPreview = sandbox.renderPreview;
sandbox.renderPreview = function() {
  previewCalls++;
  return origRenderPreview.apply(this, arguments);
};

let decodeSdsCalls = 0;
const origDecodeSonySds = sandbox.decodeSonySds;
sandbox.decodeSonySds = function(u8) {
  decodeSdsCalls++;
  return origDecodeSonySds(u8);
};

let rebuildCalls = 0;
const origRebuildSoundBin = sandbox.rebuildSoundBin;
sandbox.rebuildSoundBin = function() {
  rebuildCalls++;
  return origRebuildSoundBin.apply(this, arguments);
};

(async () => {
  // ---------------- 1. LUT List XSS Safety, O(1) Click & removeLut ----------------
  await sandbox.initApp();
  sandbox.switchTab('color');

  // Inject malicious .CUBE TITLE and malicious color styles into looks
  vm.runInContext(`
    looks[0].name = '<img src=x onerror="globalThis.__xss=1"> Portra & "400"';
    looks[0].color = '"><img src=x onerror="globalThis.__xss=1">';
    looks[1].color = 'url(https://evil.invalid/beacon)';
    looks[2].color = '#2dd4bf';
  `, sandbox);

  rowInnerHtmlSets = 0;
  sandbox.renderLutList();
  const lutList = getEl('lutList');
  assert.strictEqual(lutList.children.length, 18, 'Expected 18 LUT row elements');
  assert.strictEqual(rowInnerHtmlSets, 0, 'renderLutList must NEVER assign row.innerHTML');
  assert.strictEqual(sandbox.__xss, undefined, 'XSS payload must never execute');

  const row0 = lutList.children[0];
  const left0 = row0.children[0];
  const dot0 = left0.children[0];
  const name0 = left0.children[1];
  const del0 = row0.children[1];
  assert.strictEqual(name0.textContent, '01. <img src=x onerror="globalThis.__xss=1"> Portra & "400"');
  assert.strictEqual(name0.children.length, 0, 'Malicious look name must remain pure textContent');
  assert.strictEqual(dot0.style.background, '#f5a623', 'Attribute-breakout color must fall back to #f5a623');
  assert.strictEqual(lutList.children[1].children[0].children[0].style.background, '#f5a623', 'CSS url() color must fall back to #f5a623');
  assert.strictEqual(lutList.children[2].children[0].children[0].style.background, '#2dd4bf', 'Valid hex color must be preserved');

  // Verify 50 look clicks perform ZERO #lutList rebuilds/createElement/appendChild and O(1) className updates
  const clearsBefore = lutListInnerHtmlClears;
  const appendsBefore = lutListAppendCalls;
  const createsBefore = createElementCalls;
  previewCalls = 0;
  rowClassNameWrites = 0;

  for (let c = 0; c < 50; c++) {
    const targetIdx = (c * 7 + 3) % 18;
    lutList.children[targetIdx].onclick();
    assert.strictEqual(vm.runInContext('selectedIdx', sandbox), targetIdx);
    let activeCount = 0;
    for (let i = 0; i < 18; i++) {
      const cls = lutList.children[i].className;
      if (i === targetIdx) {
        assert.strictEqual(cls, 'lut-item active');
        activeCount++;
      } else {
        assert.strictEqual(cls, 'lut-item');
      }
    }
    assert.strictEqual(activeCount, 1);
  }
  assert.strictEqual(lutListInnerHtmlClears, clearsBefore, 'Clicking LUT rows must perform 0 lutList.innerHTML clears');
  assert.strictEqual(lutListAppendCalls, appendsBefore, 'Clicking LUT rows must perform 0 lutList.appendChild calls');
  assert.strictEqual(createElementCalls, createsBefore, 'Clicking LUT rows must perform 0 document.createElement calls');
  assert.strictEqual(previewCalls, 50, 'Each LUT click must invoke renderPreview() once');
  assert(rowClassNameWrites <= 100, `Expected <= 2 className writes per click, got ${rowClassNameWrites}`);

  // Clicking already-active row writes 0 className changes
  const activeIdx = vm.runInContext('selectedIdx', sandbox);
  const clsWritesBeforeSame = rowClassNameWrites;
  lutList.children[activeIdx].onclick();
  assert.strictEqual(rowClassNameWrites, clsWritesBeforeSame, 'Re-clicking active row should do 0 className writes');

  // Verify delete button onclick calls removeLut with stopPropagation and updates list
  let stopPropCalled = 0;
  const fakeEv = { stopPropagation() { stopPropCalled++; } };
  lutList.children[17].onclick();
  assert.strictEqual(vm.runInContext('selectedIdx', sandbox), 17);
  lutList.children[17].children[1].onclick(fakeEv);
  assert.strictEqual(stopPropCalled, 1, 'Delete button must call ev.stopPropagation()');
  assert.strictEqual(lutList.children.length, 17);
  assert.strictEqual(vm.runInContext('selectedIdx', sandbox), 16);
  assert.strictEqual(lutList.children[16].className, 'lut-item active');

  // ---------------- 2. Sound Studio rAF Coalescing & flushSoundRebuild ----------------
  // Seed a 1.0s 48 kHz sine/transient clip into snd.mono
  vm.runInContext(`
    snd.rate = 48000;
    snd.mono = new Float32Array(48000);
    for (let i = 0; i < 48000; i++) {
      snd.mono[i] = Math.sin(i * 0.19) * Math.exp(-i / 18000);
    }
  `, sandbox);
  await sandbox.rebuildSoundBin();
  const initialBin = vm.runInContext('snd.bin', sandbox);
  assert(initialBin && initialBin.length > 0);

  // 240-event slider drag within a single display frame -> 1 rAF, 0 immediate rebuilds, 1 rebuild on frame
  rebuildCalls = 0;
  offlineConstructCount = 0;
  rafCallbacks.clear();
  for (let i = 1; i <= 240; i++) {
    getEl('slSndStart').value = String(i % 80);
    getEl('slSndDur').value = String(100 + (i % 200));
    getEl('slSndGain').value = String(-6 + (i % 12) * 0.5);
    getEl('slSndFade').value = String(i % 40);
    sandbox.onSoundParam();
  }
  // Labels must reflect event #240 synchronously before rAF fires:
  // i=240 -> start=0, dur=140, gain=-6.0, fade=0
  assert.strictEqual(getEl('valSndStart').textContent, '0 ms');
  assert.strictEqual(getEl('valSndDur').textContent, '140 ms');
  assert.strictEqual(getEl('valSndGain').textContent, '-6.0 dB');
  assert.strictEqual(getEl('valSndFade').textContent, '0 ms');
  assert.strictEqual(rafCallbacks.size, 1, '240 oninput events in one frame must queue at most 1 rAF');
  assert.strictEqual(rebuildCalls, 0, 'No rebuildSoundBin() should run synchronously during drag storm');

  stepAnimationFrame();
  await sandbox.flushSoundRebuild();
  assert.strictEqual(rebuildCalls, 1, '240-event frame storm must coalesce to exactly 1 rebuildSoundBin()');
  const bin140Len = vm.runInContext('snd.bin.length', sandbox);

  // Mid-drag race #1: drag slider to dur=360ms, call pushSoundToSD() BEFORE rAF fires!
  rebuildCalls = 0;
  cancelledRafIds.length = 0;
  getEl('slSndDur').value = '360';
  sandbox.onSoundParam();
  assert.strictEqual(rafCallbacks.size, 1);
  assert.strictEqual(vm.runInContext('snd.bin.length', sandbox), bin140Len, 'snd.bin is still 140ms prior to flush');

  await sandbox.pushSoundToSD();
  assert.strictEqual(cancelledRafIds.length, 1, 'flushSoundRebuild must cancel queued rAF');
  assert.strictEqual(rafCallbacks.size, 0);
  assert.strictEqual(rebuildCalls, 1);
  assert.strictEqual(pushedSounds.length, 1);
  const bin360Len = vm.runInContext('snd.bin.length', sandbox);
  assert(bin360Len > bin140Len, `Expected 360ms SDS (${bin360Len}) > 140ms SDS (${bin140Len})`);
  assert.strictEqual(pushedSounds[0].len, bin360Len, 'pushSoundToSD must push freshly flushed 360ms SDS, never stale 140ms');
  // Stepping next frame does 0 duplicate rebuilds
  stepAnimationFrame();
  await sandbox.flushSoundRebuild();
  assert.strictEqual(rebuildCalls, 1);

  // Mid-drag race #2: drag slider to dur=220ms, call exportSoundBin() BEFORE rAF fires!
  getEl('slSndDur').value = '220';
  sandbox.onSoundParam();
  await sandbox.exportSoundBin();
  const bin220Len = vm.runInContext('snd.bin.length', sandbox);
  assert(bin220Len < bin360Len && bin220Len > bin140Len);
  assert.strictEqual(exportedSounds.length, 1);
  assert.strictEqual(exportedSounds[0].len, bin220Len, 'exportSoundBin must export freshly flushed 220ms SDS');

  // Mid-drag race #3: drag slider to dur=90ms, call playSoundCam() BEFORE rAF fires!
  getEl('slSndDur').value = '90';
  sandbox.onSoundParam();
  await sandbox.playSoundCam();
  const bin90Len = vm.runInContext('snd.bin.length', sandbox);
  assert(bin90Len < bin140Len);
  const lastPlayedSrc = createdSources[createdSources.length - 1];
  const expectedSamples90 = Math.floor(bin90Len / 32) * 31;
  assert.strictEqual(lastPlayedSrc.buffer.length, expectedSamples90, 'playSoundCam must play freshly flushed 90ms SDS');

  // Mid-OfflineAudioContext render race #4: slow render in flight while user drags again + pushes to SD!
  holdOfflineRender = true;
  pendingOfflineResolvers = [];
  getEl('slSndDur').value = '420';
  sandbox.onSoundParam();
  stepAnimationFrame(); // starts slow 420ms render
  assert.strictEqual(pendingOfflineResolvers.length, 1);

  // While 420ms render is stuck awaiting startRendering(), user drags to 60ms and clicks pushSoundToSD()
  getEl('slSndDur').value = '60';
  sandbox.onSoundParam();
  let pushDone = false;
  const pushPromise = sandbox.pushSoundToSD().then(() => { pushDone = true; });
  await Promise.resolve();
  assert.strictEqual(pushDone, false, 'pushSoundToSD must wait for in-flight + queued rebuilds');

  // Release first OfflineAudioContext render (420ms) -> loop immediately starts 60ms render
  holdOfflineRender = false;
  const finishFirst = pendingOfflineResolvers.shift();
  finishFirst();
  await pushPromise;
  assert.strictEqual(pushDone, true);
  const bin60Len = vm.runInContext('snd.bin.length', sandbox);
  assert(bin60Len < bin90Len, `Expected 60ms SDS (${bin60Len}) < 90ms SDS (${bin90Len})`);
  assert.strictEqual(pushedSounds[1].len, bin60Len, 'pushSoundToSD mid-render must push latest 60ms SDS, never 420ms');

  // Fallback when requestAnimationFrame is absent
  const savedRaf = sandbox.requestAnimationFrame;
  sandbox.requestAnimationFrame = undefined;
  windowStub.requestAnimationFrame = undefined;
  getEl('slSndDur').value = '180';
  sandbox.onSoundParam();
  await sandbox.flushSoundRebuild();
  const bin180Len = vm.runInContext('snd.bin.length', sandbox);
  assert(bin180Len > bin90Len && bin180Len < bin220Len);
  sandbox.requestAnimationFrame = savedRaf;
  windowStub.requestAnimationFrame = savedRaf;

  // ---------------- 3. AudioBuffer Cache & Active Source Stop ----------------
  decodeSdsCalls = 0;
  audioCtxCreateBufferCalls = 0;
  audioCtxCreateSourceCalls = 0;
  createdSources = [];
  vm.runInContext('snd._camBufCache = null; snd._activeSrc = null;', sandbox);

  // 50 repeat preview clicks on unchanged snd.bin -> 1 decode/createBuffer/copyToChannel, 50 sources, 49 stops!
  for (let k = 0; k < 50; k++) {
    await sandbox.playSoundCam();
  }
  assert.strictEqual(decodeSdsCalls, 1, '50 repeat playSoundCam() clicks must decodeSonySds only once');
  assert.strictEqual(audioCtxCreateBufferCalls, 1, '50 repeat playSoundCam() clicks must createBuffer only once');
  assert.strictEqual(createdSources[0].buffer.copyCalls, 1, 'copyToChannel must run only once');
  assert.strictEqual(audioCtxCreateSourceCalls, 50, 'Each preview click must create a one-shot AudioBufferSourceNode');
  for (let k = 0; k < 49; k++) {
    assert.strictEqual(createdSources[k].stopped, true, `Source ${k} must be stopped by click ${k + 1}`);
  }
  assert.strictEqual(createdSources[49].stopped, false, 'Latest active source must remain playing');

  // playSoundOrig() stops active playSoundCam() source, and throwing .stop() is caught safely
  throwOnStop = true;
  sandbox.playSoundOrig();
  throwOnStop = false;
  assert.strictEqual(createdSources[49].stopped, true, 'playSoundOrig must stop active playSoundCam source');
  assert.strictEqual(createdSources[50].started, true, 'playSoundOrig must start even if previous .stop() threw');

  // Natural onended clears snd._activeSrc
  createdSources[50].onended();
  assert.strictEqual(vm.runInContext('snd._activeSrc', sandbox), null);

  // Cache invalidates when snd.bin changes OR AudioContext changes
  getEl('slSndDur').value = '240';
  sandbox.onSoundParam();
  await sandbox.playSoundCam();
  assert.strictEqual(decodeSdsCalls, 2, 'New snd.bin after slider change must invalidate _camBufCache');
  assert.strictEqual(audioCtxCreateBufferCalls, 3); // +1 from playSoundOrig + 1 from invalidated playSoundCam

  vm.runInContext('snd.ctx = null;', sandbox);
  await sandbox.playSoundCam();
  assert.strictEqual(decodeSdsCalls, 3, 'New AudioContext instance must invalidate _camBufCache');

  // Guard tiny (<32 B) corrupted snd.bin without throwing
  vm.runInContext('snd.bin = new Uint8Array(16);', sandbox);
  await sandbox.playSoundCam();
  assert.strictEqual(decodeSdsCalls, 3, 'Corrupted <32 B snd.bin must bail before decodeSonySds');

  // Synchronous requestAnimationFrame stub (PR #18 harness style) & rAF id=0 must never wedge _rafQueued
  let syncRafCalls = 0;
  const syncRaf = (cb) => { syncRafCalls++; cb(Date.now()); return 0; };
  sandbox.requestAnimationFrame = syncRaf;
  windowStub.requestAnimationFrame = syncRaf;
  getEl('slSndDur').value = '150';
  sandbox.onSoundParam();
  await sandbox.flushSoundRebuild();
  getEl('slSndDur').value = '170';
  sandbox.onSoundParam();
  await sandbox.flushSoundRebuild();
  assert.strictEqual(syncRafCalls, 2, 'Synchronous rAF returning id=0 must never wedge subsequent drags');

  // Byte-for-byte SDS parity between coalesced drag+flush and direct rebuildSoundBin()
  const coalesced170 = Uint8Array.from(vm.runInContext('snd.bin', sandbox));
  await origRebuildSoundBin();
  const direct170 = Uint8Array.from(vm.runInContext('snd.bin', sandbox));
  assert.strictEqual(Buffer.compare(Buffer.from(coalesced170), Buffer.from(direct170)), 0, 'Coalesced SDS bytes must be 100% identical to direct rebuildSoundBin()');

  // removeLut guard when looks.length === 1 must call stopPropagation and preserve last remaining look
  vm.runInContext('looks = looks.slice(0, 1); selectedIdx = 0;', sandbox);
  sandbox.renderLutList();
  assert.strictEqual(lutList.children.length, 1);
  let lastStopProp = 0;
  lutList.children[0].children[1].onclick({ stopPropagation() { lastStopProp++; } });
  assert.strictEqual(lastStopProp, 1);
  assert.strictEqual(vm.runInContext('looks.length', sandbox), 1);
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
                json.dumps(compact_presets),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            msg=f"Node UI verification failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
