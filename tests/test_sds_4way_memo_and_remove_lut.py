"""
Isolated unittest + Node V8 + WebKit JavaScriptCore (jsc) parity and benchmark suite for:
1. Causal prefix/reconvergence cache + zero-GC 4-way set-associative 16,384-slot frame memoization
   in encodeSonySds(floatSamples).
2. Surgical O(1)/tail-only DOM removal, PR-compatible _activeRow maintenance, inline onclick cleanup,
   and conditional renderPreview() elision in removeLut(ev, idx).
"""
from __future__ import annotations

import sys
import types

sys.dont_write_bytecode = True

USB_STUB_MODULES = (
    "usb",
    "usb.core",
    "usb.util",
    "usb.backend",
    "usb.backend.libusb1",
    "usb.backend.libusb0",
    "usb.backend.openusb",
    "libusb_package",
)


def _install_hardware_and_webview_stubs() -> None:
    def _blocked_usb(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("REAL USB BLOCKED")

    usb_mod = types.ModuleType("usb")
    usb_core = types.ModuleType("usb.core")
    usb_util = types.ModuleType("usb.util")
    usb_backend = types.ModuleType("usb.backend")
    usb_libusb1 = types.ModuleType("usb.backend.libusb1")
    usb_libusb0 = types.ModuleType("usb.backend.libusb0")
    usb_openusb = types.ModuleType("usb.backend.openusb")
    libusb_pkg = types.ModuleType("libusb_package")

    usb_core.find = _blocked_usb  # type: ignore[attr-defined]
    usb_core.USBError = RuntimeError  # type: ignore[attr-defined]
    usb_core.NoBackendError = RuntimeError  # type: ignore[attr-defined]
    usb_libusb1.get_backend = _blocked_usb  # type: ignore[attr-defined]
    usb_libusb0.get_backend = _blocked_usb  # type: ignore[attr-defined]
    usb_openusb.get_backend = _blocked_usb  # type: ignore[attr-defined]
    libusb_pkg.find = _blocked_usb  # type: ignore[attr-defined]
    libusb_pkg.get_libusb1_backend = _blocked_usb  # type: ignore[attr-defined]

    usb_mod.core = usb_core  # type: ignore[attr-defined]
    usb_mod.util = usb_util  # type: ignore[attr-defined]
    usb_mod.backend = usb_backend  # type: ignore[attr-defined]
    usb_backend.libusb1 = usb_libusb1  # type: ignore[attr-defined]
    usb_backend.libusb0 = usb_libusb0  # type: ignore[attr-defined]
    usb_backend.openusb = usb_openusb  # type: ignore[attr-defined]

    sys.modules["usb"] = usb_mod
    sys.modules["usb.core"] = usb_core
    sys.modules["usb.util"] = usb_util
    sys.modules["usb.backend"] = usb_backend
    sys.modules["usb.backend.libusb1"] = usb_libusb1
    sys.modules["usb.backend.libusb0"] = usb_libusb0
    sys.modules["usb.backend.openusb"] = usb_openusb
    sys.modules["libusb_package"] = libusb_pkg

    if "webview" not in sys.modules:
        wv = types.ModuleType("webview")
        wv.OPEN_DIALOG = 10  # type: ignore[attr-defined]
        wv.SAVE_DIALOG = 20  # type: ignore[attr-defined]
        wv.Window = object  # type: ignore[attr-defined]
        wv.create_window = lambda *_a, **_kw: None  # type: ignore[attr-defined]
        wv.start = lambda *_a, **_kw: None  # type: ignore[attr-defined]
        sys.modules["webview"] = wv


_install_hardware_and_webview_stubs()

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app
import lut_studio

INDEX_HTML = REPO_ROOT / "ui" / "index.html"
MACOS_JSC = Path(
    "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"
)
BASE_COMMIT = "b3fcd71"


STOCK_ENCODE_SONY_SDS_JS = r"""
function encodeSonySdsStock(floatSamples) {
  const nFrames = Math.ceil(floatSamples.length / SDS_SPF);
  const pcm = new Int16Array(nFrames * SDS_SPF);
  for (let i = 0; i < floatSamples.length; i++) {
    pcm[i] = Math.max(-32767, Math.min(32767, Math.round(floatSamples[i] * 32767)));
  }
  const extraPad = ((nFrames * SDS_BLOCK) % 512 === 0) ? 1 : 0;
  const out = new Uint8Array((nFrames + extraPad) * SDS_BLOCK);
  let prev = 0;
  const cand = new Uint8Array(SDS_BLOCK);
  const best = new Uint8Array(SDS_BLOCK);
  for (let f = 0; f < nFrames; f++) {
    const base = f * SDS_SPF;
    let zero = (prev === 0);
    if (zero) { for (let j = 0; j < SDS_SPF; j++) if (pcm[base + j] !== 0) { zero = false; break; } }
    if (zero) continue;
    let bestErr = Infinity, bestPrev = prev;
    for (let mode = 0; mode <= 1; mode++) {
      for (let sh = 0; sh <= 8; sh++) {
        let p = prev, err = 0;
        cand[0] = (mode << 4) | sh;
        const half = sh > 0 ? (1 << (sh - 1)) : 0;
        for (let j = 0; j < SDS_SPF; j++) {
          const target = pcm[base + j];
          const pred = mode === 0 ? 0 : Math.trunc((p * 15) / 16);
          const diff = target - pred;
          let q = sh === 0 ? diff : (diff >= 0 ? ((diff + half) >> sh) : -((-diff + half) >> sh));
          if (q < -128) q = -128; else if (q > 127) q = 127;
          let rec = pred + (q << sh);
          if (rec < -32768) rec = -32768; else if (rec > 32767) rec = 32767;
          const d = target - rec;
          err += d * d;
          cand[1 + j] = q & 0xff;
          p = rec;
        }
        if (err < bestErr) { bestErr = err; bestPrev = p; best.set(cand); }
      }
    }
    out.set(best, f * SDS_BLOCK);
    prev = bestPrev;
  }
  return out;
}
"""

STOCK_REMOVE_LUT_JS = r"""
function removeLutStock(ev, idx) {
  ev.stopPropagation();
  if (looks.length <= 1) return;
  looks.splice(idx, 1);
  if (selectedIdx >= looks.length) selectedIdx = looks.length - 1;
  renderLutList();
  renderPreview();
}
"""


def extract_script_text() -> str:
    html = INDEX_HTML.read_text(encoding="utf-8")
    start = html.index("<script>") + len("<script>")
    end = html.rindex("</script>")
    return html[start:end]


def extract_js_function(script: str, fn_name: str) -> str:
    marker = f"function {fn_name}("
    pos = script.find(marker)
    if pos < 0:
        marker = f"async function {fn_name}("
        pos = script.index(marker)
    brace_start = script.index("{", pos)
    depth = 0
    in_str = None
    escaped = False
    for idx in range(brace_start, len(script)):
        ch = script[idx]
        if in_str is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return script[pos : idx + 1]
    raise ValueError(f"Unclosed JS function: {fn_name}")


def _run_js_engine(engine_bin: str, js_source: str) -> dict:
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write(js_source)
        js_path = Path(tf.name)
    try:
        proc = subprocess.run(
            [engine_bin, str(js_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"JS engine {engine_bin} failed (rc={proc.returncode}):\n"
                f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        if not lines:
            raise AssertionError(f"JS engine {engine_bin} produced empty stdout")
        return json.loads(lines[-1])
    finally:
        js_path.unlink(missing_ok=True)


def build_sds_parity_js(script: str) -> str:
    encode_fn = extract_js_function(script, "encodeSonySds")
    decode_fn = extract_js_function(script, "decodeSonySds")
    return f"""
"use strict";
const outPrint = (typeof print === 'function' && typeof process === 'undefined')
  ? print
  : (s) => console.log(s);

const SDS_BLOCK = 32;
const SDS_SPF = 31;
const SDS_MAX = 0x7300;

{STOCK_ENCODE_SONY_SDS_JS}
{encode_fn}
{decode_fn}

function assert(cond, msg) {{
  if (!cond) throw new Error('Assertion failed: ' + msg);
}}

function assertBytesAndDecodeParity(samples, label) {{
  const ref = encodeSonySdsStock(samples);
  const got = encodeSonySds(samples);
  assert(got instanceof Uint8Array, label + ': expected Uint8Array');
  assert(got.length === ref.length, label + ': length mismatch ' + got.length + ' vs ' + ref.length);
  assert(got.length > 0 && (got.length % 32) === 0 && (got.length % 512) !== 0,
    label + ': Sony SDS DMA size invariant violated: ' + got.length);
  for (let i = 0; i < ref.length; i++) {{
    if (got[i] !== ref[i]) {{
      throw new Error(label + ': byte mismatch at ' + i + ' (frame ' + ((i / 32) | 0) + '): got ' + got[i] + ' vs ' + ref[i]);
    }}
  }}
  const decRef = decodeSonySds(ref);
  const decGot = decodeSonySds(got);
  assert(decGot.length === decRef.length, label + ': decoded length mismatch');
  for (let i = 0; i < decRef.length; i++) {{
    if (!Object.is(decGot[i], decRef[i])) {{
      throw new Error(label + ': decoded Object.is mismatch at ' + i + ': ' + decGot[i] + ' vs ' + decRef[i]);
    }}
  }}
  return got;
}}

// Deterministic xorshift32 PRNG
function makeRng(seed) {{
  let x = seed | 0;
  if (x === 0) x = 0x6d2b79f5;
  return () => {{
    x ^= x << 13;
    x ^= x >>> 17;
    x ^= x << 5;
    return (x >>> 0) / 4294967296;
  }};
}}

// Realistic 24 kHz mechanical shutter waveform (dual click + motor decay + room floor)
function buildShutterSource(totalSamples, seed) {{
  const rng = makeRng(seed);
  const src = new Float32Array(totalSamples);
  for (let i = 0; i < totalSamples; i++) {{
    const t = i / 24000;
    const curtain1 = Math.exp(-t * 95) * (0.72 * Math.sin(2 * Math.PI * 1850 * t) + 0.35 * Math.sin(2 * Math.PI * 4120 * t));
    const curtain2 = t > 0.042 ? Math.exp(-(t - 0.042) * 80) * (0.68 * Math.sin(2 * Math.PI * 1620 * (t - 0.042)) + 0.28 * (rng() * 2 - 1)) : 0;
    const tail = t < 0.22 ? Math.exp(-t * 18) * 0.08 * (rng() * 2 - 1) : 0;
    src[i] = curtain1 + curtain2 + tail;
  }}
  return src;
}}

function renderClip(mono24k, startMs, durMs, gainDb, fadeMs) {{
  const s0 = Math.min(mono24k.length - 1, Math.floor((startMs * 24000) / 1000));
  const cnt = Math.max(1, Math.min(mono24k.length - s0, Math.floor((durMs * 24000) / 1000)));
  const y = new Float32Array(mono24k.subarray(s0, s0 + cnt));
  let peak = 0;
  for (let i = 0; i < y.length; i++) {{
    const a = Math.abs(y[i]);
    if (a > peak) peak = a;
  }}
  const g = Math.pow(10, gainDb / 20) / (peak || 1);
  for (let i = 0; i < y.length; i++) y[i] *= g;
  const nf = Math.min(y.length, Math.max(0, Math.floor((24000 * fadeMs) / 1000)));
  for (let i = 0; i < nf; i++) y[y.length - nf + i] *= 1 - (i + 1) / nf;
  return y;
}}

// 1. Edge values: empty, NaN, +-0, -0.5/32767, -1.5/32767, +-Infinity, out-of-range, plain Array, Float64Array
encodeSonySds._cache = null;
encodeSonySds._memo = null;
assertBytesAndDecodeParity(new Float32Array(0), 'empty_float32');
assertBytesAndDecodeParity([], 'empty_array');

const weirdArr = [
  0, -0, NaN, undefined, Infinity, -Infinity, 1.0, -1.0, 2.75, -3.5,
  0.5 / 32767, -0.5 / 32767, 1.5 / 32767, -1.5 / 32767,
  32766.5 / 32767, -32766.5 / 32767, 32767.4 / 32767, -32767.6 / 32767,
];
while (weirdArr.length < 95) {{
  weirdArr.push((weirdArr.length % 7 === 0) ? NaN : Math.sin(weirdArr.length * 0.73));
}}
assertBytesAndDecodeParity(weirdArr, 'weird_plain_array');
assertBytesAndDecodeParity(Float64Array.from(weirdArr.map((v) => v === undefined ? NaN : v)), 'weird_float64');
assertBytesAndDecodeParity(Float32Array.from(weirdArr.map((v) => v === undefined ? NaN : v)), 'weird_float32');

// 2. Exact 512 B sector boundary extraPad transitions (nFrames = 0, 1, 15, 16, 17, 31, 32, 33, 47, 48, 49, 912, 920)
const monoSrc = buildShutterSource(36000, 0x12345678);
for (const nf of [0, 1, 15, 16, 17, 16, 15, 16, 31, 32, 33, 32, 31, 47, 48, 49, 48, 912, 920, 912]) {{
  const sampLen = nf === 0 ? 0 : (nf * SDS_SPF - (nf % 3 === 1 ? 7 : 0));
  const clip = monoSrc.subarray(0, sampLen);
  const res = assertBytesAndDecodeParity(clip, 'sector_boundary_nf_' + nf);
  const expectedPad = ((nf * 32) % 512 === 0) ? 1 : 0;
  assert(res.length === (nf + expectedPad) * 32, 'extraPad size mismatch for nf=' + nf);
}}

// 3. Interactive Duration / Fade / Gain / Start slider scrubs (forward + backward + revisiting)
for (const fadeMs of [0, 2, 5, 8, 12, 20, 35, 20, 8, 5, 0]) {{
  assertBytesAndDecodeParity(renderClip(monoSrc, 10, 480, -1.0, fadeMs), 'fade_scrub_' + fadeMs);
}}
for (const durMs of [120, 180, 240, 300, 420, 600, 1188, 600, 300, 213, 214, 300, 120]) {{
  assertBytesAndDecodeParity(renderClip(monoSrc, 10, durMs, -1.0, 5), 'dur_scrub_' + durMs);
}}
for (const gainDb of [-12.0, -6.0, -3.0, -1.0, 0.0, 3.0, 6.0, 0.0, -1.0, -6.0, -12.0]) {{
  assertBytesAndDecodeParity(renderClip(monoSrc, 10, 350, gainDb, 5), 'gain_scrub_' + gainDb);
}}
// Include both 31-sample-aligned shifts (testing _memo cross-index hits!) and non-aligned shifts
for (const startSamples of [0, 31, 62, 93, 15, 46, 77, 62, 31, 0, 124, 31]) {{
  const sub = monoSrc.subarray(startSamples, startSamples + 920 * SDS_SPF);
  assertBytesAndDecodeParity(sub, 'start_shift_' + startSamples);
}}

// 4. Mid-clip transient edit -> causal prefix f0 + index-aligned causal reconvergence
const baseClip = new Float32Array(renderClip(monoSrc, 0, 600, -1.0, 10));
assertBytesAndDecodeParity(baseClip, 'reconverge_base');
const editedClip = new Float32Array(baseClip);
// Modify frames 12..14, followed by 6 silent frames 15..20 in both so predictor reconverges cleanly
for (let i = 15 * SDS_SPF; i < 21 * SDS_SPF; i++) {{
  baseClip[i] = 0;
  editedClip[i] = 0;
}}
assertBytesAndDecodeParity(baseClip, 'reconverge_seeded_silence');
for (let i = 12 * SDS_SPF; i < 15 * SDS_SPF; i++) {{
  editedClip[i] = Math.sin(i * 0.91) * 0.85;
}}
// Wipe _memo so frames 21..end MUST exercise index-aligned _cache reconvergence (and re-verify parity)
encodeSonySds._memo = null;
assertBytesAndDecodeParity(editedClip, 'reconverge_after_mid_edit');

// 5. Returned Uint8Array .fill(0xee) AND input Float32Array .fill(0.77) mutation safety
const mutInput = new Float32Array(renderClip(monoSrc, 5, 320, -2.0, 6));
const cleanRef = encodeSonySdsStock(mutInput);
const out1 = encodeSonySds(mutInput);
out1.fill(0xee);
const savedCopy = new Float32Array(mutInput);
mutInput.fill(0.77);
// Repeat exact clip: hits _cache full-clip path -> must NOT contain 0xee or 0.77 artifacts!
const out2 = encodeSonySds(savedCopy);
assert(out2.length === cleanRef.length, 'mutation safety length');
for (let i = 0; i < cleanRef.length; i++) {{
  if (out2[i] !== cleanRef[i]) throw new Error('Returned buffer .fill(0xee) corrupted _cache at byte ' + i);
}}
// Also test partial prefix + _memo hit after mutating returned buffer
const out3Sub = new Float32Array(savedCopy);
out3Sub[out3Sub.length - 1] *= 0.5;
const out3 = assertBytesAndDecodeParity(out3Sub, 'mutation_safety_partial_prefix');
out3.fill(0xee);
// Shift by 1 frame (31 samples) so _cache misses and _memo hits -> must NOT contain 0xee!
const shiftedSaved = savedCopy.subarray(SDS_SPF);
assertBytesAndDecodeParity(shiftedSaved, 'mutation_safety_memo_hit');

// 6. 4-Way Set-Associative Collision, Eviction & Full 31-Sample Near-Collision Verification
function frameHashAndSet(prevIn, pcmFrame) {{
  let h = (prevIn + 0x9e3779b9) | 0;
  for (let j = 0; j < SDS_SPF; j++) {{
    const s = pcmFrame[j];
    h = (Math.imul(h ^ s, 0x85ebca6b) + 0xc2b2ae35) | 0;
  }}
  h ^= h >>> 16;
  h = Math.imul(h, 0x85ebca6b);
  h ^= h >>> 13;
  return {{ tag: h || 1, set: (h >>> 0) & 4095 }};
}}

// Find 6 distinct non-zero 31-sample frames with prevIn=0 that hash to the EXACT SAME 12-bit set (set === 137)
const targetSet = 137;
const collidingFrames = [];
const collidingFloats = [];
for (let candId = 1; collidingFrames.length < 6 && candId < 500000; candId++) {{
  const pcmF = new Int16Array(SDS_SPF);
  for (let j = 0; j < SDS_SPF; j++) {{
    pcmF[j] = (((Math.imul(candId, 2654435761 + j * 40503) >> 16) & 0x7fff) - 16384);
  }}
  // Force last samples to zero with mode-0 friendly shape? No, arbitrary Int16s work directly for single-frame calls (prevIn=0)!
  const info = frameHashAndSet(0, pcmF);
  if (info.set === targetSet) {{
    const fl = new Float32Array(SDS_SPF);
    for (let j = 0; j < SDS_SPF; j++) fl[j] = pcmF[j] / 32767;
    collidingFrames.push({{ pcmF, tag: info.tag }});
    collidingFloats.push(fl);
  }}
}}
assert(collidingFrames.length === 6, 'Expected 6 colliding frames for set ' + targetSet);

encodeSonySds._cache = null;
encodeSonySds._memo = null;
// Insert first 4 colliding frames (each as a 1-frame call so prevIn === 0)
for (let k = 0; k < 4; k++) {{
  encodeSonySds._cache = null;
  assertBytesAndDecodeParity(collidingFloats[k], '4way_insert_' + k);
}}
const memoObj = encodeSonySds._memo;
assert(memoObj && memoObj.tags.length === 16384 && memoObj.hand.length === 4096, 'Expected 16,384-slot 4-way _memo');
const s0 = targetSet << 2;
const storedTags4 = [memoObj.tags[s0], memoObj.tags[s0 + 1], memoObj.tags[s0 + 2], memoObj.tags[s0 + 3]];
for (let k = 0; k < 4; k++) {{
  assert(storedTags4.indexOf(collidingFrames[k].tag) >= 0, 'All 4 ways must coexist without eviction (missing way ' + k + ')');
}}
// Re-query all 4 colliding frames with _cache disabled -> all 4 must hit in _memo without changing storedTags4
for (let round = 0; round < 3; round++) {{
  for (let k = 0; k < 4; k++) {{
    encodeSonySds._cache = null;
    assertBytesAndDecodeParity(collidingFloats[k], '4way_coexist_hit_' + round + '_' + k);
  }}
}}
for (let w = 0; w < 4; w++) {{
  assert(memoObj.tags[s0 + w] === storedTags4[w], '4-way hit must not evict sibling way ' + w);
}}

// Insert 5th & 6th colliding frames -> Clock replacement evicts cleanly with 100% bit-exact output
for (let k = 0; k < 6; k++) {{
  encodeSonySds._cache = null;
  assertBytesAndDecodeParity(collidingFloats[k], '4way_evict_sweep_' + k);
}}

// Force a synthetic EXACT tag + set + prevIn + first-30-sample collision (differing ONLY in sample 30!)
// Tamper memo slot s0's tag to match frameB's tag while keeping frameA's first 30 samples and poisoned block 0xaa:
const nearA = new Int16Array(SDS_SPF);
for (let j = 0; j < SDS_SPF; j++) nearA[j] = (j * 733 - 9000);
const nearB = new Int16Array(nearA);
nearB[30] = nearA[30] ^ 0x1234; // differs ONLY at sample index 30!
const nearBInfo = frameHashAndSet(0, nearB);
const poisonedSlot = (nearBInfo.set << 2) | 0;
memoObj.tags[poisonedSlot] = nearBInfo.tag;
memoObj.prevIn[poisonedSlot] = 0;
memoObj.prevOut[poisonedSlot] = 12345;
for (let j = 0; j < SDS_SPF; j++) memoObj.keys[(poisonedSlot << 5) + j] = nearA[j];
for (let j = 0; j < 32; j++) memoObj.blocks[(poisonedSlot << 5) + j] = 0xaa;

const nearBFloats = new Float32Array(SDS_SPF);
for (let j = 0; j < SDS_SPF; j++) nearBFloats[j] = nearB[j] / 32767;
encodeSonySds._cache = null;
// Full 31-sample verification MUST reject poisonedSlot (because sample 30 differs!) and match stock byte-for-byte!
assertBytesAndDecodeParity(nearBFloats, 'synthetic_tag_and_30sample_collision_guard');

outPrint(JSON.stringify({{ ok: true, sets: 4096, slots: memoObj.tags.length }}));
"""


def build_remove_lut_parity_js() -> str:
    return r"""
"use strict";
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const htmlPath = process.argv[1];
const presets = JSON.parse(process.argv[2]);
const html = fs.readFileSync(htmlPath, 'utf8');
const scriptMatch = html.match(/<script>([\s\S]*?)<\/script>/);
assert(scriptMatch, 'Expected <script> block in ui/index.html');
const scriptSource = scriptMatch[1];

function createSandboxEnv(useStockRemoveLut) {
  const counters = {
    lutListInnerHtmlClears: 0,
    lutListAppendCalls: 0,
    lutListRemoveCalls: 0,
    createElementCalls: 0,
    rowClassNameWrites: 0,
    nameTextWrites: 0,
    delOnclickWrites: 0,
    delRemoveAttrCalls: 0,
    inlineOnclickFires: 0,
    renderLutListCalls: 0,
    renderPreviewCalls: 0,
  };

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

  function makeCanvas2d(canvasEl) {
    const ensureBuf = () => {
      const len = Math.max(1, canvasEl.width * canvasEl.height * 4);
      if (!canvasEl._rgba || canvasEl._rgba.length !== len) {
        canvasEl._rgba = new Uint8ClampedArray(len);
      }
      return canvasEl._rgba;
    };
    return {
      fillStyle: '#000',
      strokeStyle: '#000',
      lineWidth: 1,
      createLinearGradient: () => ({ addColorStop: () => {} }),
      createRadialGradient: () => ({ addColorStop: () => {} }),
      clearRect: () => { ensureBuf().fill(0); },
      fillRect: (x, y, w, h) => {
        const buf = ensureBuf();
        const cw = canvasEl.width, ch = canvasEl.height;
        const x0 = Math.max(0, Math.floor(x)), y0 = Math.max(0, Math.floor(y));
        const x1 = Math.min(cw, Math.ceil(x + w)), y1 = Math.min(ch, Math.ceil(y + h));
        let seed = 0x55;
        if (typeof canvasEl._ctx.fillStyle === 'string') {
          const s = canvasEl._ctx.fillStyle;
          for (let i = 0; i < s.length; i++) seed = ((seed * 33) ^ s.charCodeAt(i)) & 0xff;
        }
        for (let py = y0; py < y1; py++) {
          for (let px = x0; px < x1; px++) {
            const p = (py * cw + px) * 4;
            buf[p] = seed;
            buf[p + 1] = (seed * 7 + px) & 0xff;
            buf[p + 2] = (seed * 13 + py) & 0xff;
            buf[p + 3] = 255;
          }
        }
      },
      strokeRect: () => {},
      beginPath: () => {},
      moveTo: () => {},
      lineTo: () => {},
      quadraticCurveTo: () => {},
      arc: () => {},
      closePath: () => {},
      fill: function() {
        // Mirror drawBaseScene's lower-canvas hill polygon fill so full canvas is repainted deterministically
        this.fillRect(0, Math.floor(canvasEl.height * 0.5), canvasEl.width, canvasEl.height - Math.floor(canvasEl.height * 0.5));
      },
      stroke: () => {},
      drawImage: (srcCv) => {
        const dst = ensureBuf();
        if (srcCv && srcCv._rgba && srcCv._rgba.length === dst.length) {
          dst.set(srcCv._rgba);
        }
      },
      createImageData: (w, h) => new ImageDataStub(w, h),
      getImageData: (_x, _y, w, h) => {
        const src = ensureBuf();
        const out = new ImageDataStub(w, h);
        out.data.set(src.subarray(0, out.data.length));
        return out;
      },
      putImageData: (img) => {
        const dst = ensureBuf();
        dst.set(img.data.subarray(0, dst.length));
      },
    };
  }

  let sandboxRef = null;

  function makeElement(tag, id = '', initialClasses = []) {
    let _innerHTML = '';
    let _className = initialClasses.join(' ');
    let _textContent = '';
    let _onclick = null;
    const attrs = new Map();
    const isCanvas = tag.toLowerCase() === 'canvas' || id === 'lutCanvas' || id === 'sndCanvas';
    let _w = id === 'sndCanvas' ? 540 : (isCanvas ? 520 : 64);
    let _h = id === 'sndCanvas' ? 155 : (isCanvas ? 235 : 32);

    const el = {
      tagName: tag.toUpperCase(),
      id,
      value: id === 'slStr' ? '100' : (id === 'slSplit' ? '50' : ''),
      checked: true,
      disabled: false,
      title: '',
      type: '',
      style: {},
      children: [],
      classList: makeClassList(initialClasses),
      get width() { return _w; },
      set width(v) { _w = Number(v) || 0; this._rgba = null; },
      get height() { return _h; },
      set height(v) { _h = Number(v) || 0; this._rgba = null; },
      get childElementCount() { return this.children.length; },
      get firstElementChild() { return this.children[0] || null; },
      get className() { return _className; },
      set className(v) {
        _className = String(v);
        if (_className.startsWith('lut-item')) counters.rowClassNameWrites++;
      },
      get textContent() { return _textContent; },
      set textContent(v) {
        _textContent = String(v);
        if (_className === 'lut-name') counters.nameTextWrites++;
      },
      get onclick() { return _onclick; },
      set onclick(fn) {
        _onclick = fn;
        if (_className === 'lut-del') counters.delOnclickWrites++;
      },
      setAttribute(name, val) {
        const k = String(name).toLowerCase();
        attrs.set(k, String(val));
        if (k === 'onclick') {
          const code = String(val);
          // Mirror HTML spec: inline onclick attribute installs the element's onclick handler
          _onclick = (ev) => {
            counters.inlineOnclickFires++;
            const m = code.match(/removeLut\s*\(\s*event\s*,\s*(\d+)\s*\)/);
            if (m && sandboxRef) sandboxRef.removeLut(ev, Number(m[1]));
          };
        }
      },
      getAttribute(name) {
        const k = String(name).toLowerCase();
        return attrs.has(k) ? attrs.get(k) : null;
      },
      hasAttribute(name) {
        return attrs.has(String(name).toLowerCase());
      },
      removeAttribute(name) {
        const k = String(name).toLowerCase();
        if (this.className === 'lut-del' && k === 'onclick') counters.delRemoveAttrCalls++;
        if (attrs.has(k)) {
          attrs.delete(k);
          // Mirror real browser HTML Living Standard: removing 'onclick' content attribute
          // deactivates the event handler (wipes .onclick to null)!
          if (k === 'onclick') _onclick = null;
        }
      },
      // Simulate click just like a real browser element
      click(ev) {
        const e = ev || { stopPropagation() {} };
        if (typeof _onclick === 'function') _onclick(e);
      },
      get innerHTML() { return _innerHTML; },
      set innerHTML(v) {
        _innerHTML = String(v);
        if (id === 'lutList') counters.lutListInnerHtmlClears++;
        if (_innerHTML === '') {
          this.children = [];
          return;
        }
        // Parse main's renderLutList row.innerHTML template into real child nodes
        if (_className.startsWith('lut-item') && _innerHTML.includes('lut-name')) {
          const bgMatch = _innerHTML.match(/background:([^"]+)/);
          const nameMatch = _innerHTML.match(/<span class="lut-name">([\s\S]*?)<\/span>/);
          const delMatch = _innerHTML.match(/<button class="lut-del"[^>]*onclick="([^"]+)"/);
          const left = makeElement('div', '', ['lut-left']);
          const dot = makeElement('span', '', ['lut-dot']);
          dot.style.background = bgMatch ? bgMatch[1] : '#f5a623';
          const nameSpan = makeElement('span', '', ['lut-name']);
          nameSpan._setRawText(nameMatch ? nameMatch[1] : '');
          left.appendChild(dot);
          left.appendChild(nameSpan);
          const delBtn = makeElement('button', '', ['lut-del']);
          delBtn._setRawText('×');
          if (delMatch) delBtn.setAttribute('onclick', delMatch[1]);
          this.children = [left, delBtn];
        } else if (id === 'curveSvg' || id === 'matGrid') {
          this.children = [makeElement('div')];
        }
      },
      _setRawText(v) { _textContent = String(v); },
      appendChild(child) {
        if (child && child._isFrag) {
          for (const c of child.children) this.appendChild(c);
          child.children = [];
          return child;
        }
        if (id === 'lutList') counters.lutListAppendCalls++;
        this.children.push(child);
        return child;
      },
      removeChild(child) {
        if (id === 'lutList') counters.lutListRemoveCalls++;
        const idx = this.children.indexOf(child);
        if (idx < 0) throw new Error('NotFoundError: child not in parent');
        this.children.splice(idx, 1);
        return child;
      },
      getContext() {
        if (!this._ctx) this._ctx = makeCanvas2d(this);
        return this._ctx;
      },
      querySelector(sel) {
        if (sel === '.lut-name') return this.children[0] && this.children[0].children[1] || null;
        if (sel === '.lut-del') return this.children[1] || null;
        return makeElement('div', 'qs_' + sel);
      },
      querySelectorAll() {
        return [makeElement('span'), makeElement('span'), makeElement('span'), makeElement('span')];
      },
    };
    return el;
  }

  const elements = new Map();
  function getEl(id) {
    if (!elements.has(id)) {
      const initCls = (id === 'tabMod' || id === 'navMod' || id === 'langEn' || id === 'mRam') ? ['active'] : [];
      elements.set(id, makeElement('div', id, initCls));
    }
    return elements.get(id);
  }

  const apiStub = {
    get_builtin_luts: async () => JSON.parse(JSON.stringify(presets)),
    check_usb: async () => ({ connected: false, mode: 'Disconnected' }),
    list_sd_drives: async () => [],
  };

  const documentStub = {
    hidden: false,
    addEventListener: () => {},
    removeEventListener: () => {},
    getElementById: (id) => getEl(id),
    querySelector: (sel) => makeElement('div', 'doc_qs_' + sel),
    querySelectorAll: () => [makeElement('span'), makeElement('span'), makeElement('span'), makeElement('span')],
    createElement: (tag) => { counters.createElementCalls++; return makeElement(tag); },
    createDocumentFragment: () => ({
      _isFrag: true,
      children: [],
      appendChild(c) { this.children.push(c); return c; },
    }),
  };

  const windowStub = {
    pywebview: { api: apiStub },
    addEventListener: () => {},
    removeEventListener: () => {},
    requestAnimationFrame: (cb) => { cb(0); return 1; },
    cancelAnimationFrame: () => {},
    performance: { now: () => 0 },
    ImageData: ImageDataStub,
    URL: { createObjectURL: () => 'blob:mock', revokeObjectURL: () => {} },
  };

  const sandbox = {
    window: windowStub,
    document: documentStub,
    console,
    setInterval: () => 1,
    clearInterval: () => {},
    setTimeout: () => 1,
    clearTimeout: () => {},
    requestAnimationFrame: (cb) => { cb(0); return 1; },
    cancelAnimationFrame: () => {},
    performance: { now: () => 0 },
    ImageData: ImageDataStub,
    URL: windowStub.URL,
    btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
    atob: (s) => Buffer.from(s, 'base64').toString('binary'),
    Math, Number, String, Boolean, Array, Object, Date, JSON, Promise, RegExp, Error,
    Uint8ClampedArray, Uint8Array, Int16Array, Uint32Array, Int32Array, Float32Array, Float64Array, ArrayBuffer,
  };
  sandboxRef = sandbox;

  vm.createContext(sandbox);
  vm.runInContext(scriptSource, sandbox);
  if (useStockRemoveLut) {
    vm.runInContext(`
      removeLut = function removeLutStock(ev, idx) {
        ev.stopPropagation();
        if (looks.length <= 1) return;
        looks.splice(idx, 1);
        if (selectedIdx >= looks.length) selectedIdx = looks.length - 1;
        renderLutList();
        renderPreview();
      };
    `, sandbox);
  }

  const origRenderLutList = sandbox.renderLutList;
  sandbox.renderLutList = function() {
    counters.renderLutListCalls++;
    return origRenderLutList.apply(this, arguments);
  };

  const origRenderPreview = sandbox.renderPreview;
  sandbox.renderPreview = function() {
    counters.renderPreviewCalls++;
    return origRenderPreview.apply(this, arguments);
  };

  function snapshotState() {
    const lutList = getEl('lutList');
    const cv = getEl('lutCanvas');
    cv.getContext();
    return {
      selectedIdx: vm.runInContext('selectedIdx', sandbox),
      lookIds: vm.runInContext('looks.map(l => l.id)', sandbox),
      rows: lutList.children.map((r) => ({
        cls: r.className,
        name: r.children[0].children[1].textContent,
        hasInlineOnclick: r.children[1].hasAttribute('onclick'),
        hasFnOnclick: typeof r.children[1].onclick === 'function',
      })),
      activeRowMatches: lutList._activeRow === undefined
        ? null
        : lutList._activeRow === (lutList.children[vm.runInContext('selectedIdx', sandbox)] || null),
      curveHtml: getEl('curveSvg').innerHTML,
      matHtml: getEl('matGrid').innerHTML,
      rgba: cv._rgba ? Uint8Array.from(cv._rgba) : new Uint8Array(0),
    };
  }

  return { sandbox, getEl, counters, snapshotState };
}

function assertSnapshotsEqual(optSnap, refSnap, label, requireActiveRow = true) {
  assert.strictEqual(optSnap.selectedIdx, refSnap.selectedIdx, label + ': selectedIdx mismatch');
  assert.deepStrictEqual(optSnap.lookIds, refSnap.lookIds, label + ': looks order mismatch');
  assert.strictEqual(optSnap.rows.length, refSnap.rows.length, label + ': DOM row count mismatch');
  for (let i = 0; i < refSnap.rows.length; i++) {
    assert.strictEqual(optSnap.rows[i].cls, refSnap.rows[i].cls, `${label}: row[${i}].className`);
    assert.strictEqual(optSnap.rows[i].name, refSnap.rows[i].name, `${label}: row[${i}].name`);
    assert.strictEqual(optSnap.rows[i].hasFnOnclick, true, `${label}: row[${i}].del.onclick missing`);
  }
  if (requireActiveRow) {
    assert.strictEqual(optSnap.activeRowMatches, true, label + ': el._activeRow must equal el.children[selectedIdx]');
  } else {
    assert.notStrictEqual(optSnap.activeRowMatches, false, label + ': el._activeRow if present must match selectedIdx');
  }
  assert.strictEqual(optSnap.curveHtml, refSnap.curveHtml, label + ': curveSvg mismatch');
  assert.strictEqual(optSnap.matHtml, refSnap.matHtml, label + ': matGrid mismatch');
  assert.strictEqual(optSnap.rgba.length, refSnap.rgba.length, label + ': canvas RGBA length mismatch');
  for (let i = 0; i < refSnap.rgba.length; i++) {
    if (optSnap.rgba[i] !== refSnap.rgba[i]) {
      throw new Error(`${label}: canvas RGBA mismatch at byte ${i}: ${optSnap.rgba[i]} vs ${refSnap.rgba[i]}`);
    }
  }
}

(async () => {
  // --- A. Lazy / unrendered #tabColor fallback parity (PR #18 compatibility) ---
  const lazyEnv = createSandboxEnv(false);
  await lazyEnv.sandbox.initApp();
  // Explicitly force unrendered #lutList while #tabColor is hidden
  const lazyList = lazyEnv.getEl('lutList');
  lazyList.innerHTML = '';
  lazyEnv.counters.renderLutListCalls = 0;
  lazyEnv.counters.renderPreviewCalls = 0;
  let stopCount = 0;
  lazyEnv.sandbox.removeLut({ stopPropagation() { stopCount++; } }, 5);
  assert.strictEqual(stopCount, 1, 'ev.stopPropagation must fire when #lutList is unrendered');
  assert.strictEqual(lazyEnv.counters.renderLutListCalls, 1, 'Unrendered #lutList must fall back to renderLutList()');
  assert.strictEqual(lazyEnv.counters.renderPreviewCalls, 0, 'Pruning idx=5 > selectedIdx=0 while hidden must skip renderPreview()');
  lazyEnv.sandbox.switchTab('color');
  assert.strictEqual(lazyList.children.length, 17, 'Activating #tabColor must render all 17 remaining LUTs');

  // --- B. Step-by-step surgical DOM + preview parity vs stock across all 3 index regimes ---
  const opt = createSandboxEnv(false);
  const ref = createSandboxEnv(true);
  await opt.sandbox.initApp();
  await ref.sandbox.initApp();
  opt.sandbox.switchTab('color');
  ref.sandbox.switchTab('color');
  assertSnapshotsEqual(opt.snapshotState(), ref.snapshotState(), 'initial_18', false);

  // Select slot 4 via row click
  opt.getEl('lutList').children[4].onclick();
  ref.getEl('lutList').children[4].onclick();
  assertSnapshotsEqual(opt.snapshotState(), ref.snapshotState(), 'select_4', false);

  // Case 1: idx > selectedIdx (delete idx=10 while selectedIdx=4) -> ZERO renderPreview(), ZERO innerHTML clears, ZERO createElement!
  const c0 = { ...opt.counters };
  let sp1 = 0;
  // Click via delete button's .click() to exercise real browser onclick / inline attribute removal
  opt.getEl('lutList').children[10].children[1].click({ stopPropagation() { sp1++; } });
  ref.getEl('lutList').children[10].children[1].click({ stopPropagation() {} });
  assert.strictEqual(sp1, 1);
  assert.strictEqual(opt.counters.renderPreviewCalls - c0.renderPreviewCalls, 0,
    'idx > selectedIdx MUST skip renderPreview() completely');
  assert.strictEqual(opt.counters.renderLutListCalls - c0.renderLutListCalls, 0,
    'Surgical removeLut MUST NOT call renderLutList()');
  assert.strictEqual(opt.counters.lutListInnerHtmlClears - c0.lutListInnerHtmlClears, 0,
    'Surgical removeLut MUST NOT clear lutList.innerHTML');
  assert.strictEqual(opt.counters.createElementCalls - c0.createElementCalls, 0,
    'Surgical removeLut MUST NOT allocate DOM elements');
  assert.strictEqual(opt.counters.lutListRemoveCalls - c0.lutListRemoveCalls, 1,
    'Surgical removeLut MUST call removeChild exactly once');
  // Shifted tail rows 10..16 (7 rows) must have inline onclick attribute stripped and fresh onclick function working!
  for (let i = 10; i < 17; i++) {
    assert.strictEqual(opt.getEl('lutList').children[i].children[1].hasAttribute('onclick'), false,
      `Shifted row ${i} must strip stale inline onclick attribute`);
    assert.strictEqual(typeof opt.getEl('lutList').children[i].children[1].onclick, 'function',
      `Shifted row ${i} must retain live del.onclick handler after removeAttribute`);
  }
  assertSnapshotsEqual(opt.snapshotState(), ref.snapshotState(), 'after_idx_gt_selected');

  // Click a shifted row (row 12) and then delete another shifted row via its rebound delete button!
  opt.getEl('lutList').children[12].onclick();
  ref.getEl('lutList').children[12].onclick();
  assertSnapshotsEqual(opt.snapshotState(), ref.snapshotState(), 'click_shifted_row_12');

  // Case 2a: idx === selectedIdx in middle (delete idx=12 while selectedIdx=12) -> renderPreview() MUST run once!
  const c2a = { ...opt.counters };
  opt.getEl('lutList').children[12].children[1].click({ stopPropagation() {} });
  ref.getEl('lutList').children[12].children[1].click({ stopPropagation() {} });
  assert.strictEqual(opt.counters.renderPreviewCalls - c2a.renderPreviewCalls, 1,
    'idx === selectedIdx MUST invoke renderPreview() once');
  assert.strictEqual(opt.counters.createElementCalls - c2a.createElementCalls, 0);
  assertSnapshotsEqual(opt.snapshotState(), ref.snapshotState(), 'after_idx_eq_selected_mid');

  // Case 2b: idx === selectedIdx at LAST slot (select last=15, delete idx=15 -> clamps to 14)
  opt.getEl('lutList').children[15].onclick();
  ref.getEl('lutList').children[15].onclick();
  const c2b = { ...opt.counters };
  opt.getEl('lutList').children[15].children[1].click({ stopPropagation() {} });
  ref.getEl('lutList').children[15].children[1].click({ stopPropagation() {} });
  assert.strictEqual(opt.counters.renderPreviewCalls - c2b.renderPreviewCalls, 1,
    'Deleting selected last LUT MUST invoke renderPreview() once');
  assert.strictEqual(opt.counters.nameTextWrites - c2b.nameTextWrites, 0,
    'Deleting last LUT shifts 0 tail rows -> 0 .lut-name writes');
  assertSnapshotsEqual(opt.snapshotState(), ref.snapshotState(), 'after_idx_eq_selected_last');

  // Case 3a: idx < selectedIdx when selectedIdx === last (selectedIdx=14, delete idx=2 -> clamps selectedIdx=13, SAME look!)
  const c3a = { ...opt.counters };
  opt.getEl('lutList').children[2].children[1].click({ stopPropagation() {} });
  ref.getEl('lutList').children[2].children[1].click({ stopPropagation() {} });
  assert.strictEqual(opt.counters.renderPreviewCalls - c3a.renderPreviewCalls, 0,
    'Deleting idx < selectedIdx when selectedIdx was last preserves prevLook -> skips renderPreview()!');
  assertSnapshotsEqual(opt.snapshotState(), ref.snapshotState(), 'after_idx_lt_selected_last_preserved');

  // Case 3b: idx < selectedIdx in middle (select 6, delete idx=1 -> selectedIdx stays 6, new look shifts into 6 -> renderPreview() runs!)
  opt.getEl('lutList').children[6].onclick();
  ref.getEl('lutList').children[6].onclick();
  const c3b = { ...opt.counters };
  opt.getEl('lutList').children[1].children[1].click({ stopPropagation() {} });
  ref.getEl('lutList').children[1].children[1].click({ stopPropagation() {} });
  assert.strictEqual(opt.counters.renderPreviewCalls - c3b.renderPreviewCalls, 1,
    'Deleting idx < selectedIdx (non-last) shifts new look into selectedIdx -> renderPreview() runs once');
  assertSnapshotsEqual(opt.snapshotState(), ref.snapshotState(), 'after_idx_lt_selected_mid');

  // Drain all remaining LUTs down to 1 via mixed clicks & delete buttons, verifying parity at every step
  const stepTargets = [
    { select: 0, del: 11 },
    { select: 5, del: 5 },
    { select: 8, del: 0 },
    { select: 3, del: 7 },
    { select: 2, del: 2 },
    { select: 4, del: 1 },
    { select: 0, del: 5 },
    { select: 3, del: 4 },
    { select: 2, del: 0 },
    { select: 1, del: 2 },
    { select: 1, del: 1 },
    { select: 0, del: 1 },
  ];
  for (let s = 0; s < stepTargets.length; s++) {
    const { select, del } = stepTargets[s];
    opt.getEl('lutList').children[select].onclick();
    ref.getEl('lutList').children[select].onclick();
    opt.getEl('lutList').children[del].children[1].click({ stopPropagation() {} });
    ref.getEl('lutList').children[del].children[1].click({ stopPropagation() {} });
    assertSnapshotsEqual(opt.snapshotState(), ref.snapshotState(), `drain_step_${s}`);
  }

  assert.strictEqual(opt.getEl('lutList').children.length, 1, 'Expected 1 LUT remaining');
  // Guard when looks.length <= 1: must NOT remove last LUT
  let lastStop = 0;
  opt.getEl('lutList').children[0].children[1].click({ stopPropagation() { lastStop++; } });
  ref.getEl('lutList').children[0].children[1].click({ stopPropagation() {} });
  assert.strictEqual(lastStop, 1);
  assert.strictEqual(opt.getEl('lutList').children.length, 1);
  assertSnapshotsEqual(opt.snapshotState(), ref.snapshotState(), 'single_lut_guard');

  console.log(JSON.stringify({ ok: true }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""


def build_interleaved_bench_js(script: str, presets_json: str, rounds: int) -> str:
    encode_fn = extract_js_function(script, "encodeSonySds")
    remove_fn = extract_js_function(script, "removeLut")
    return f"""
"use strict";
const outPrint = (typeof print === 'function' && typeof process === 'undefined')
  ? print
  : (s) => console.log(s);
const nowMs = (typeof preciseTime === 'function')
  ? () => preciseTime() * 1000
  : () => performance.now();

const SDS_BLOCK = 32;
const SDS_SPF = 31;
const SDS_MAX = 0x7300;
const ROUNDS = {rounds};
const PRESETS = {presets_json};

{STOCK_ENCODE_SONY_SDS_JS}
{encode_fn}

function makeRng(seed) {{
  let x = seed | 0;
  if (x === 0) x = 0x6d2b79f5;
  return () => {{
    x ^= x << 13;
    x ^= x >>> 17;
    x ^= x << 5;
    return (x >>> 0) / 4294967296;
  }};
}}

function buildShutterSource(totalSamples, seed) {{
  const rng = makeRng(seed);
  const src = new Float32Array(totalSamples);
  for (let i = 0; i < totalSamples; i++) {{
    const t = i / 24000;
    const c1 = Math.exp(-t * 45) * (0.72 * Math.sin(2 * Math.PI * 1850 * t) + 0.35 * Math.sin(2 * Math.PI * 4120 * t));
    const c2 = t > 0.045 ? Math.exp(-(t - 0.045) * 38) * (0.68 * Math.sin(2 * Math.PI * 1620 * (t - 0.045)) + 0.25 * (rng() * 2 - 1)) : 0;
    const motor = t > 0.09 ? Math.exp(-(t - 0.09) * 2.4) * (0.22 * Math.sin(2 * Math.PI * 410 * t) + 0.09 * Math.sin(2 * Math.PI * 1230 * t)) : 0;
    const room = Math.exp(-t * 1.8) * 0.035 * (rng() * 2 - 1);
    src[i] = c1 + c2 + motor + room;
  }}
  return src;
}}

function renderClip(mono24k, startSamples, lenSamples, gainDb, fadeMs) {{
  const y = new Float32Array(mono24k.subarray(startSamples, startSamples + lenSamples));
  let peak = 0;
  for (let i = 0; i < y.length; i++) {{
    const a = Math.abs(y[i]);
    if (a > peak) peak = a;
  }}
  const g = Math.pow(10, gainDb / 20) / (peak || 1);
  for (let i = 0; i < y.length; i++) y[i] *= g;
  const nf = Math.min(y.length, Math.max(0, Math.floor((24000 * fadeMs) / 1000)));
  for (let i = 0; i < nf; i++) y[y.length - nf + i] *= 1 - (i + 1) / nf;
  return y;
}}

const mono = buildShutterSource(36000, 0x9e3779b9);
const FULL_LEN = 920 * SDS_SPF; // 28,520 samples (~1188 ms @ 24 kHz, max SDS clip)

// Prebuild realistic slider scrub sequences so benchmark measures pure encodeSonySds time
const fadeScrubClips = [1, 2, 4, 6, 8, 10, 12, 15, 18, 22, 26, 30, 22, 15, 8, 4].map(
  (fm) => renderClip(mono, 0, FULL_LEN, -1.0, fm)
);

const durScrubClips = [240, 280, 320, 360, 420, 500, 620, 780, 960, 1188, 780, 500, 360, 280].map(
  (dm) => renderClip(mono, 0, Math.min(FULL_LEN, Math.floor((dm * 24000) / 1000)), -1.0, 4)
);

// Start-offset frame-shifted + A/B gain scrub (exercises 4-way _memo across shifted frame indices & revisited gains)
const memoScrubClips = [];
for (const gDb of [-1.0, -2.5, -4.0, -2.5, -1.0]) {{
  const baseFull = renderClip(mono, 0, FULL_LEN + 8 * SDS_SPF, gDb, 0);
  for (const fShift of [0, 1, 2, 3, 2, 1]) {{
    memoScrubClips.push(baseFull.subarray(fShift * SDS_SPF, fShift * SDS_SPF + 480 * SDS_SPF));
  }}
}}

// Mid-clip localized edit reconvergence sequence (frames 12..14 edited, silent frame 15..16 reconverges for remaining 900+ frames)
const reconvBase = renderClip(mono, 0, FULL_LEN, -1.0, 8);
for (let i = 15 * SDS_SPF; i < 18 * SDS_SPF; i++) reconvBase[i] = 0;
const reconvClips = [reconvBase];
for (let step = 1; step <= 11; step++) {{
  const c = new Float32Array(reconvBase);
  for (let i = 12 * SDS_SPF; i < 15 * SDS_SPF; i++) {{
    c[i] = Math.sin(i * 0.37 + step * 0.6) * (0.4 + 0.04 * step);
  }}
  reconvClips.push(c);
}}

// Bad-condition: cold non-repeating white noise (unique random samples per round + cold _cache/_memo)
const coldNoiseBatches = [];
const noiseRng = makeRng(0xdeadbeef);
for (let r = 0; r < ROUNDS + 2; r++) {{
  const batch = [];
  for (let k = 0; k < 4; k++) {{
    const arr = new Float32Array(300 * SDS_SPF);
    for (let i = 0; i < arr.length; i++) arr[i] = noiseRng() * 2 - 1;
    batch.push(arr);
  }}
  coldNoiseBatches.push(batch);
}}

// Portable removeLut + stock 520x235 renderPreview benchmark harness (works identically in Node V8 and WebKit jsc)
function makeLutBenchHarness(useOptimizedRemove) {{
  let looks = [];
  let selectedIdx = 0;
  let customPhotoImg = null;
  let splitOn = true;
  const rgba = new Uint8ClampedArray(520 * 235 * 4);
  for (let i = 0; i < rgba.length; i += 4) {{
    rgba[i] = (i * 17) & 0xff;
    rgba[i + 1] = (i * 31 + 80) & 0xff;
    rgba[i + 2] = (i * 47 + 140) & 0xff;
    rgba[i + 3] = 255;
  }}

  const curveSvg = {{ innerHTML: '' }};
  const matGrid = {{ innerHTML: '' }};
  const slStr = {{ value: '100' }};
  const slSplit = {{ value: '50' }};
  const lutCanvas = {{
    width: 520,
    height: 235,
    getContext() {{
      return {{
        fillStyle: '', strokeStyle: '', lineWidth: 1,
        createLinearGradient: () => ({{ addColorStop: () => {{}} }}),
        createRadialGradient: () => ({{ addColorStop: () => {{}} }}),
        fillRect: () => {{}},
        beginPath: () => {{}}, moveTo: () => {{}}, lineTo: () => {{}},
        quadraticCurveTo: () => {{}}, arc: () => {{}}, closePath: () => {{}},
        fill: () => {{}}, stroke: () => {{}},
        getImageData: (_x, _y, w, h) => {{
          const copy = new Uint8ClampedArray(rgba);
          return {{ width: w, height: h, data: copy }};
        }},
        putImageData: () => {{}},
      }};
    }},
  }};

  function makeDomEl(tag) {{
    let _inner = '';
    return {{
      tagName: tag,
      className: '',
      textContent: '',
      title: '',
      style: {{}},
      onclick: null,
      _attrs: Object.create(null),
      children: [],
      removeAttribute(k) {{ delete this._attrs[k]; }},
      get innerHTML() {{ return _inner; }},
      set innerHTML(v) {{
        _inner = String(v);
        if (_inner === '') {{
          this.children = [];
          return;
        }}
        if (this.className.indexOf('lut-item') === 0) {{
          const left = makeDomEl('DIV');
          left.className = 'lut-left';
          const dot = makeDomEl('SPAN');
          dot.className = 'lut-dot';
          const nm = makeDomEl('SPAN');
          nm.className = 'lut-name';
          const m = _inner.match(/<span class="lut-name">([\s\S]*?)<\/span>/);
          nm.textContent = m ? m[1] : '';
          left.children.push(dot, nm);
          const del = makeDomEl('BUTTON');
          del.className = 'lut-del';
          del._attrs.onclick = '1';
          this.children = [left, del];
        }}
      }},
      appendChild(c) {{ this.children.push(c); return c; }},
      removeChild(c) {{
        const ix = this.children.indexOf(c);
        if (ix >= 0) this.children.splice(ix, 1);
        return c;
      }},
      querySelector(sel) {{
        if (sel === '.lut-name') return this.children[0] && this.children[0].children[1] || null;
        if (sel === '.lut-del') return this.children[1] || null;
        return null;
      }},
    }};
  }}

  const lutList = makeDomEl('DIV');
  const document = {{
    getElementById(id) {{
      if (id === 'lutList') return lutList;
      if (id === 'lutCanvas') return lutCanvas;
      if (id === 'curveSvg') return curveSvg;
      if (id === 'matGrid') return matGrid;
      if (id === 'slStr') return slStr;
      if (id === 'slSplit') return slSplit;
      return null;
    }},
    createElement(tag) {{ return makeDomEl(tag.toUpperCase()); }},
  }};

  function drawBaseScene(ctx, w, h) {{
    const sky = ctx.createLinearGradient(0, 0, 0, h * 0.62);
    sky.addColorStop(0, '#1f64a8'); sky.addColorStop(1, '#f3d9a4');
    ctx.fillStyle = sky; ctx.fillRect(0, 0, w, h * 0.62);
  }}

  function applyLutRgb(r, g, b, lk, str) {{
    const m = lk.matrix, gam = lk.gamma;
    const nr = r / 255, ng = g / 255, nb = b / 255;
    const mr = (m[0] * nr + m[1] * ng + m[2] * nb) / 1024;
    const mg = (m[3] * nr + m[4] * ng + m[5] * nb) / 1024;
    const mb = (m[6] * nr + m[7] * ng + m[8] * nb) / 1024;
    const mapG = (v) => {{
      const c = v < 0 ? 0 : (v > 1 ? 1 : v);
      const pos = c * 95, i0 = pos | 0, i1 = i0 < 95 ? i0 + 1 : 95, f = pos - i0;
      return ((gam[i0] * (1 - f) + gam[i1] * f) / 1023) * 255;
    }};
    const or = mapG(mr), og = mapG(mg), ob = mapG(mb);
    return [
      Math.max(0, Math.min(255, Math.round(r * (1 - str) + or * str))),
      Math.max(0, Math.min(255, Math.round(g * (1 - str) + og * str))),
      Math.max(0, Math.min(255, Math.round(b * (1 - str) + ob * str))),
    ];
  }}

  function renderPreview() {{
    if (!looks.length) return;
    const lk = looks[selectedIdx];
    const str = Number(document.getElementById('slStr').value) / 100;
    const splitRatio = splitOn ? (Number(document.getElementById('slSplit').value) / 100) : 0;
    const cv = document.getElementById('lutCanvas');
    const ctx = cv.getContext('2d');
    const w = cv.width, h = cv.height;
    drawBaseScene(ctx, w, h);
    const splitX = Math.round(w * splitRatio);
    const img = ctx.getImageData(0, 0, w, h);
    const d = img.data;
    for (let y = 0; y < h; y++) {{
      for (let x = splitX; x < w; x++) {{
        const i = (y * w + x) * 4;
        const rgb = applyLutRgb(d[i], d[i + 1], d[i + 2], lk, str);
        d[i] = rgb[0]; d[i + 1] = rgb[1]; d[i + 2] = rgb[2];
      }}
    }}
    ctx.putImageData(img, 0, 0);
    let gridHtml = '';
    for (let i = 1; i < 4; i++) {{
      gridHtml += `<line x1="${{i*60}}" y1="0" x2="${{i*60}}" y2="100" />`;
    }}
    const pts = lk.gamma.map((v, idx) => `${{((idx / 95) * 240).toFixed(1)}},${{(100 - (v / 1023) * 100).toFixed(1)}}`).join(' ');
    document.getElementById('curveSvg').innerHTML = gridHtml + `<polyline points="${{pts}}" />`;
    document.getElementById('matGrid').innerHTML = lk.matrix.map((v) => `<div class="mat-cell">${{(v / 1024).toFixed(3)}}</div>`).join('');
  }}

  function renderLutList() {{
    const el = document.getElementById('lutList');
    el.innerHTML = '';
    looks.forEach((lk, idx) => {{
      const row = document.createElement('div');
      row.className = 'lut-item' + (idx === selectedIdx ? ' active' : '');
      row.onclick = () => {{ selectedIdx = idx; renderLutList(); renderPreview(); }};
      const num = String(idx + 1).padStart(2, '0');
      row.innerHTML = `<div class="lut-left"><span class="lut-dot"></span><span class="lut-name">${{num}}. ${{lk.name}}</span></div><button class="lut-del" onclick="removeLut(event, ${{idx}})">×</button>`;
      el.appendChild(row);
    }});
  }}

  {remove_fn}
  {STOCK_REMOVE_LUT_JS}
  const activeRemove = useOptimizedRemove ? removeLut : removeLutStock;
  const ev = {{ stopPropagation() {{}} }};

  return {{
    reset() {{
      looks = PRESETS.map((p) => ({{ id: p.id, name: p.name, color: p.color, matrix: p.matrix, gamma: p.gamma }}));
      selectedIdx = 0;
      renderLutList();
    }},
    pruneUnselected12() {{
      for (let k = 0; k < 12; k++) {{
        activeRemove(ev, 2);
      }}
      return looks.length + lutList.children.length;
    }},
    deleteSelected4() {{
      for (let k = 0; k < 4; k++) {{
        activeRemove(ev, 0);
      }}
      return looks.length + lutList.children.length;
    }},
  }};
}}

const lutOpt = makeLutBenchHarness(true);
const lutRef = makeLutBenchHarness(false);

function stats(samples) {{
  const sorted = samples.slice().sort((a, b) => a - b);
  const n = sorted.length;
  const med = (n & 1) ? sorted[n >> 1] : 0.5 * (sorted[(n >> 1) - 1] + sorted[n >> 1]);
  const q1 = sorted[Math.floor((n - 1) * 0.25)];
  const q3 = sorted[Math.floor((n - 1) * 0.75)];
  return {{
    median_ms: med,
    iqr_ms: q3 - q1,
    min_ms: sorted[0],
    max_ms: sorted[n - 1],
  }};
}}

function resetSdsTables() {{
  encodeSonySds._cache = null;
  const m = encodeSonySds._memo;
  if (m) {{
    m.tags.fill(0);
    m.used.fill(0);
    m.hand.fill(0);
  }}
}}

function benchInterleaved(fnBase, fnOpt, prepBase, prepOpt) {{
  // Warmup x4 so both V8 TurboFan and WebKit JSC DFG/FTL tier up before timing
  for (let w = 0; w < 4; w++) {{
    if (prepBase) prepBase(w);
    fnBase(w);
    if (prepOpt) prepOpt(w);
    fnOpt(w);
  }}
  const baseTimes = [];
  const optTimes = [];
  let sink = 0;
  for (let r = 0; r < ROUNDS; r++) {{
    if ((r & 1) === 0) {{
      if (prepBase) prepBase(r);
      const t0 = nowMs();
      sink ^= fnBase(r);
      baseTimes.push(nowMs() - t0);

      if (prepOpt) prepOpt(r);
      const t1 = nowMs();
      sink ^= fnOpt(r);
      optTimes.push(nowMs() - t1);
    }} else {{
      if (prepOpt) prepOpt(r);
      const t1 = nowMs();
      sink ^= fnOpt(r);
      optTimes.push(nowMs() - t1);

      if (prepBase) prepBase(r);
      const t0 = nowMs();
      sink ^= fnBase(r);
      baseTimes.push(nowMs() - t0);
    }}
  }}
  const b = stats(baseTimes);
  const o = stats(optTimes);
  return {{
    sink,
    baseline: b,
    optimized: o,
    speedup: b.median_ms / Math.max(1e-9, o.median_ms),
  }};
}}

const results = {{}};

results.sds_fade_scrub_16 = benchInterleaved(
  () => {{
    let acc = 0;
    for (let i = 0; i < fadeScrubClips.length; i++) acc += encodeSonySdsStock(fadeScrubClips[i])[0];
    return acc;
  }},
  () => {{
    let acc = 0;
    for (let i = 0; i < fadeScrubClips.length; i++) acc += encodeSonySds(fadeScrubClips[i])[0];
    return acc;
  }},
  null,
  resetSdsTables
);

results.sds_dur_scrub_14 = benchInterleaved(
  () => {{
    let acc = 0;
    for (let i = 0; i < durScrubClips.length; i++) acc += encodeSonySdsStock(durScrubClips[i])[0];
    return acc;
  }},
  () => {{
    let acc = 0;
    for (let i = 0; i < durScrubClips.length; i++) acc += encodeSonySds(durScrubClips[i])[0];
    return acc;
  }},
  null,
  resetSdsTables
);

results.sds_start_gain_4way_memo_30 = benchInterleaved(
  () => {{
    let acc = 0;
    for (let i = 0; i < memoScrubClips.length; i++) acc += encodeSonySdsStock(memoScrubClips[i])[0];
    return acc;
  }},
  () => {{
    let acc = 0;
    for (let i = 0; i < memoScrubClips.length; i++) acc += encodeSonySds(memoScrubClips[i])[0];
    return acc;
  }},
  null,
  resetSdsTables
);

results.sds_mid_edit_reconverge_12 = benchInterleaved(
  () => {{
    let acc = 0;
    for (let i = 0; i < reconvClips.length; i++) acc += encodeSonySdsStock(reconvClips[i])[0];
    return acc;
  }},
  () => {{
    let acc = 0;
    for (let i = 0; i < reconvClips.length; i++) acc += encodeSonySds(reconvClips[i])[0];
    return acc;
  }},
  null,
  resetSdsTables
);

results.bad_cold_white_noise_4 = benchInterleaved(
  (r) => {{
    const batch = coldNoiseBatches[r % coldNoiseBatches.length];
    let acc = 0;
    for (let i = 0; i < batch.length; i++) acc += encodeSonySdsStock(batch[i])[0];
    return acc;
  }},
  (r) => {{
    const batch = coldNoiseBatches[r % coldNoiseBatches.length];
    let acc = 0;
    for (let i = 0; i < batch.length; i++) {{
      encodeSonySds._cache = null;
      if (encodeSonySds._memo) encodeSonySds._memo.tags.fill(0);
      acc += encodeSonySds(batch[i])[0];
    }}
    return acc;
  }},
  null,
  () => {{
    encodeSonySds._cache = null;
    if (encodeSonySds._memo) encodeSonySds._memo.tags.fill(0);
  }}
);

results.removeLut_prune_unselected_12 = benchInterleaved(
  () => lutRef.pruneUnselected12(),
  () => lutOpt.pruneUnselected12(),
  () => lutRef.reset(),
  () => lutOpt.reset()
);

results.honest_removeLut_selected_4 = benchInterleaved(
  () => lutRef.deleteSelected4(),
  () => lutOpt.deleteSelected4(),
  () => lutRef.reset(),
  () => lutOpt.reset()
);

outPrint(JSON.stringify({{ ok: true, rounds: ROUNDS, results }}));
"""


class TestSds4WayMemoAndRemoveLut(unittest.TestCase):
    def test_real_usb_hard_blocked_across_all_backends(self) -> None:
        for mod_name in USB_STUB_MODULES:
            self.assertIn(mod_name, sys.modules, f"Missing sys.modules stub for {mod_name}")
            self.assertIsNone(
                getattr(sys.modules[mod_name], "__file__", None),
                f"{mod_name} must be an in-memory stub, never a real pyusb file",
            )
        # Re-apply full 8-module callable stubs in case a sibling test module imported afterward
        # replaced a backend stub with a bare types.ModuleType.
        _install_hardware_and_webview_stubs()
        for fn in (
            sys.modules["usb.core"].find,
            sys.modules["usb.backend.libusb1"].get_backend,
            sys.modules["usb.backend.libusb0"].get_backend,
            sys.modules["usb.backend.openusb"].get_backend,
            sys.modules["libusb_package"].find,
            sys.modules["libusb_package"].get_libusb1_backend,
        ):
            with self.assertRaisesRegex(RuntimeError, "REAL USB BLOCKED"):
                fn()

        status = app.Api().check_usb()
        self.assertFalse(status["connected"])
        self.assertIn("REAL USB BLOCKED", status["mode"])

    def test_payload_untouched_and_zero_bytecode_artifacts(self) -> None:
        git_bin = shutil.which("git")
        if git_bin and (REPO_ROOT / ".git").exists():
            proc = subprocess.run(
                [git_bin, "diff", BASE_COMMIT, "--", "payload/"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                self.assertEqual(proc.stdout, "", "payload/ MUST remain 100% untouched")

            # Verify strict single-branch diff line budgets when running standalone (not stacked)
            is_stacked = (REPO_ROOT / "tests" / "test_base_scene_offscreen_cache.py").exists()
            if not is_stacked:
                u0 = subprocess.run(
                    [git_bin, "diff", "-U0", BASE_COMMIT, "--", "ui/index.html"],
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout
                for m in re.finditer(r"^@@ -(\d+)(?:,(\d+))? \+", u0, flags=re.MULTILINE):
                    start = int(m.group(1))
                    count = int(m.group(2)) if m.group(2) is not None else 1
                    if count == 0:
                        # Insertion after line `start`: must fall inside allowed regions
                        in_r1 = 1226 <= start <= 1234
                        in_r2 = 1509 <= start <= 1523
                        in_r3 = 1550 <= start <= 1551
                        self.assertTrue(
                            in_r1 or in_r2 or in_r3,
                            f"Insertion after base line {start} violates strict base line budget",
                        )
                    else:
                        end = start + count - 1
                        in_r1 = 1227 <= start and end <= 1234
                        in_r2 = 1510 <= start and end <= 1523
                        in_r3 = 1550 <= start and end <= 1551
                        self.assertTrue(
                            in_r1 or in_r2 or in_r3,
                            f"Modified base range {start}..{end} violates strict budget (L1524..1549 must stay untouched)",
                        )

        pyc_files = list(REPO_ROOT.rglob("*.pyc"))
        pycache_dirs = list(REPO_ROOT.rglob("__pycache__"))
        self.assertEqual(pyc_files, [], f"Unexpected .pyc files: {pyc_files}")
        self.assertEqual(pycache_dirs, [], f"Unexpected __pycache__ dirs: {pycache_dirs}")

    def test_encode_sony_sds_parity_in_node_v8_and_webkit_jsc(self) -> None:
        script = extract_script_text()
        js_code = build_sds_parity_js(script)

        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required")
        res_v8 = _run_js_engine(str(node_bin), js_code)
        self.assertTrue(res_v8["ok"])
        self.assertEqual(res_v8["slots"], 16384)

        if MACOS_JSC.is_file() and os.access(MACOS_JSC, os.X_OK):
            res_jsc = _run_js_engine(str(MACOS_JSC), js_code)
            self.assertTrue(res_jsc["ok"])
            self.assertEqual(res_jsc["slots"], 16384)

    def test_remove_lut_surgical_dom_and_preview_parity(self) -> None:
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required")
        presets = lut_studio.get_builtin_presets()
        stripped_presets = [
            {
                "uid": i + 1,
                "id": p["id"],
                "name": p["name"],
                "color": p["color"],
                "matrix": p["matrix"],
                "gamma": p["gamma"],
            }
            for i, p in enumerate(presets)
        ]
        proc = subprocess.run(
            [
                str(node_bin),
                "-e",
                build_remove_lut_parity_js(),
                str(INDEX_HTML),
                json.dumps(stripped_presets),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            msg=f"removeLut parity test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(payload["ok"])

    def test_interleaved_benchmarks_v8_and_webkit_jsc(self) -> None:
        rounds = int(os.environ.get("BENCH_ROUNDS", "5"))
        script = extract_script_text()
        presets = [
            {
                "id": p["id"],
                "name": p["name"],
                "color": p["color"],
                "matrix": p["matrix"],
                "gamma": p["gamma"],
            }
            for p in lut_studio.get_builtin_presets()
        ]
        bench_js = build_interleaved_bench_js(script, json.dumps(presets), rounds=rounds)

        engines: list[tuple[str, str]] = []
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required")
        engines.append(("node_v8", str(node_bin)))
        if MACOS_JSC.is_file() and os.access(MACOS_JSC, os.X_OK):
            engines.append(("webkit_jsc", str(MACOS_JSC)))

        for eng_name, eng_bin in engines:
            out = _run_js_engine(eng_bin, bench_js)
            self.assertTrue(out["ok"], f"{eng_name} bench failed")
            res = out["results"]
            self.assertGreater(
                res["sds_fade_scrub_16"]["speedup"],
                3.0,
                f"{eng_name}: expected >3x fade scrub speedup, got {res['sds_fade_scrub_16']}",
            )
            self.assertGreater(
                res["sds_start_gain_4way_memo_30"]["speedup"],
                2.5,
                f"{eng_name}: expected >2.5x 4-way memo speedup, got {res['sds_start_gain_4way_memo_30']}",
            )
            self.assertGreater(
                res["removeLut_prune_unselected_12"]["speedup"],
                5.0,
                f"{eng_name}: expected >5x unselected removeLut speedup, got {res['removeLut_prune_unselected_12']}",
            )
            if os.environ.get("PRINT_BENCH") == "1":
                print(f"\n=== {eng_name} ({rounds} interleaved rounds) ===")
                for k, v in res.items():
                    b = v["baseline"]
                    o = v["optimized"]
                    print(
                        f"| `{k}` | {b['median_ms']:.3f} ms (IQR {b['iqr_ms']:.3f}; {b['min_ms']:.3f}..{b['max_ms']:.3f}) "
                        f"| {o['median_ms']:.3f} ms (IQR {o['iqr_ms']:.3f}; {o['min_ms']:.3f}..{o['max_ms']:.3f}) "
                        f"| **{v['speedup']:.2f}x** |"
                    )


if __name__ == "__main__":
    unittest.main()
