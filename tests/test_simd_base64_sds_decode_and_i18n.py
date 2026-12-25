from __future__ import annotations

import base64
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = REPO_ROOT / "ui" / "index.html"
MACOS_JSC = Path(
    "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"
)


class _DomTreeParser(HTMLParser):
    VOID_TAGS = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root: dict = {"tag": "document", "id": "", "classes": [], "text": "", "children": []}
        self._stack: list[dict] = [self.root]
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style"):
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        classes = [c for c in attr_map.get("class", "").split() if c]
        node = {
            "tag": t,
            "id": attr_map.get("id", ""),
            "classes": classes,
            "text": "",
            "children": [],
        }
        self._stack[-1]["children"].append(node)
        if t not in self.VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style") or self._skip_depth:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        classes = [c for c in attr_map.get("class", "").split() if c]
        node = {
            "tag": t,
            "id": attr_map.get("id", ""),
            "classes": classes,
            "text": "",
            "children": [],
        }
        self._stack[-1]["children"].append(node)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style"):
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx]["tag"] == t:
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._stack:
            self._stack[-1]["text"] += data


def extract_script_and_dom() -> tuple[str, dict]:
    html = INDEX_HTML.read_text(encoding="utf-8")
    start = html.index("<script>") + len("<script>")
    end = html.rindex("</script>")
    script = html[start:end]
    parser = _DomTreeParser()
    parser.feed(html)
    return script, parser.root


def extract_js_function(script: str, fn_name: str) -> str:
    marker = f"function {fn_name}("
    pos = script.find(marker)
    if pos < 0:
        marker = f"async function {fn_name}("
        pos = script.index(marker)
    brace_start = script.index("{", pos)
    depth = 0
    in_str: str | None = None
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
    raise ValueError(f"Unclosed function {fn_name}")


def extract_js_const_object(script: str, const_name: str) -> str:
    marker = f"const {const_name} = {{"
    pos = script.index(marker)
    brace_start = script.index("{", pos)
    depth = 0
    in_str: str | None = None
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
                end = idx + 1
                if end < len(script) and script[end] == ";":
                    end += 1
                return script[pos:end]
    raise ValueError(f"Unclosed const {const_name}")


JS_DOM_HELPER = r"""
function buildMockDom(treeJson) {
  let nextUid = 1;
  const counts = { getElementById: 0, querySelector: 0, querySelectorAll: 0 };

  function makeClassList(initial) {
    const set = new Set(initial || []);
    return {
      add(c) { set.add(c); },
      remove(c) { set.delete(c); },
      contains(c) { return set.has(c); },
      toggle(c, force) {
        const on = force === undefined ? !set.has(c) : Boolean(force);
        if (on) set.add(c); else set.delete(c);
        return on;
      },
      toArray() { return Array.from(set).sort(); },
    };
  }

  function setConnectedRecursive(node, connected) {
    node.isConnected = connected;
    for (let i = 0; i < node.children.length; i++) {
      setConnectedRecursive(node.children[i], connected);
    }
  }

  function createNode(spec, parent) {
    const node = {
      _uid: nextUid++,
      tagName: (spec.tag || 'div').toUpperCase(),
      tag: (spec.tag || 'div').toLowerCase(),
      id: spec.id || '',
      classList: makeClassList(spec.classes || []),
      _text: spec.text || '',
      _html: spec.text || '',
      parentNode: parent || null,
      isConnected: parent ? parent.isConnected : true,
      children: [],
      appendChild(child) {
        if (child.parentNode) child.parentNode.removeChild(child);
        child.parentNode = this;
        this.children.push(child);
        setConnectedRecursive(child, this.isConnected);
        return child;
      },
      removeChild(child) {
        const idx = this.children.indexOf(child);
        if (idx >= 0) {
          this.children.splice(idx, 1);
          child.parentNode = null;
          setConnectedRecursive(child, false);
        }
        return child;
      },
      replaceChild(newChild, oldChild) {
        const idx = this.children.indexOf(oldChild);
        if (idx < 0) throw new Error('oldChild not found');
        if (newChild.parentNode) newChild.parentNode.removeChild(newChild);
        this.children[idx] = newChild;
        newChild.parentNode = this;
        setConnectedRecursive(newChild, this.isConnected);
        oldChild.parentNode = null;
        setConnectedRecursive(oldChild, false);
        return oldChild;
      },
    };
    Object.defineProperty(node, 'textContent', {
      get() { return this._text; },
      set(v) {
        const s = String(v);
        this._text = s;
        this._html = s;
        for (let i = 0; i < this.children.length; i++) {
          this.children[i].parentNode = null;
          setConnectedRecursive(this.children[i], false);
        }
        this.children = [];
      },
    });
    Object.defineProperty(node, 'innerHTML', {
      get() { return this._html; },
      set(v) {
        const s = String(v);
        this._html = s;
        this._text = s;
        for (let i = 0; i < this.children.length; i++) {
          this.children[i].parentNode = null;
          setConnectedRecursive(this.children[i], false);
        }
        this.children = [];
      },
    });
    const kids = spec.children || [];
    for (let i = 0; i < kids.length; i++) {
      node.children.push(createNode(kids[i], node));
    }
    return node;
  }

  const root = createNode(treeJson, null);
  root.isConnected = true;
  setConnectedRecursive(root, true);

  function matchesSimple(el, part) {
    if (!el || el.tag === 'document') return false;
    let s = part;
    let lastChild = false;
    if (s.endsWith(':last-child')) {
      lastChild = true;
      s = s.slice(0, -':last-child'.length);
    }
    let notClass = null;
    const notMatch = s.match(/:not\(\.([A-Za-z0-9_-]+)\)/);
    if (notMatch) {
      notClass = notMatch[1];
      s = s.replace(notMatch[0], '');
    }
    if (lastChild) {
      const p = el.parentNode;
      if (!p || p.children[p.children.length - 1] !== el) return false;
    }
    if (notClass && el.classList.contains(notClass)) return false;
    if (s.startsWith('#')) {
      return el.id === s.slice(1);
    }
    let tagPart = '';
    const classes = [];
    const tokens = s.split('.');
    tagPart = tokens[0];
    for (let i = 1; i < tokens.length; i++) {
      if (tokens[i]) classes.push(tokens[i]);
    }
    if (tagPart && el.tag !== tagPart.toLowerCase()) return false;
    for (let i = 0; i < classes.length; i++) {
      if (!el.classList.contains(classes[i])) return false;
    }
    return true;
  }

  function matchesSelectorChain(el, parts) {
    if (!matchesSimple(el, parts[parts.length - 1])) return false;
    let cur = el.parentNode;
    for (let idx = parts.length - 2; idx >= 0; idx--) {
      while (cur && cur.tag !== 'document' && !matchesSimple(cur, parts[idx])) {
        cur = cur.parentNode;
      }
      if (!cur || cur.tag === 'document') return false;
      cur = cur.parentNode;
    }
    return true;
  }

  function walk(node, cb) {
    for (let i = 0; i < node.children.length; i++) {
      const c = node.children[i];
      if (cb(c) === true) return true;
      if (walk(c, cb) === true) return true;
    }
    return false;
  }

  const doc = {
    _root: root,
    _counts: counts,
    _createElement(tag, id, classes, text) {
      const n = createNode({ tag, id: id || '', classes: classes || [], text: text || '', children: [] }, null);
      n.isConnected = false;
      return n;
    },
    _resetCounts() {
      counts.getElementById = 0;
      counts.querySelector = 0;
      counts.querySelectorAll = 0;
    },
    _snapshot() {
      const snap = [];
      walk(root, (el) => {
        snap.push({
          tag: el.tag,
          id: el.id,
          classes: el.classList.toArray(),
          text: el._text,
          html: el._html,
        });
        return false;
      });
      return JSON.stringify(snap);
    },
    getElementById(id) {
      counts.getElementById++;
      let found = null;
      walk(root, (el) => {
        if (el.id === id) { found = el; return true; }
        return false;
      });
      return found;
    },
    querySelector(sel) {
      counts.querySelector++;
      const parts = sel.trim().split(/\s+/);
      let found = null;
      walk(root, (el) => {
        if (matchesSelectorChain(el, parts)) { found = el; return true; }
        return false;
      });
      return found;
    },
    querySelectorAll(sel) {
      counts.querySelectorAll++;
      const parts = sel.trim().split(/\s+/);
      const out = [];
      walk(root, (el) => {
        if (matchesSelectorChain(el, parts)) out.push(el);
        return false;
      });
      return out;
    },
  };
  return doc;
}
"""

BASELINE_JS = r"""
const SDS_BLOCK = 32;
const SDS_SPF = 31;
const SDS_MAX = 0x7300;

function baselineBytesToB64(u8) {
  let s = '';
  for (let i = 0; i < u8.length; i += 4096) {
    s += String.fromCharCode(...u8.subarray(i, i + 4096));
  }
  return btoa(s);
}

function baselineDecodeSonySds(u8) {
  const frames = Math.floor(u8.length / SDS_BLOCK);
  const out = new Float32Array(frames * SDS_SPF);
  let prev = 0, idx = 0;
  for (let f = 0; f < frames; f++) {
    const off = f * SDS_BLOCK;
    const mode = (u8[off] >> 4) & 0x0f, sh = u8[off] & 0x0f;
    for (let j = 1; j < SDS_BLOCK; j++) {
      const raw = u8[off + j], q = raw >= 128 ? raw - 256 : raw;
      const pred = mode === 0 ? 0 : Math.trunc((prev * 15) / 16);
      const rec = Math.max(-32768, Math.min(32767, pred + (q << sh)));
      out[idx++] = rec / 32768.0;
      prev = rec;
    }
  }
  return out;
}

function baselineSetLang(l) {
  lang = l;
  const t = I18N[l];
  document.getElementById('langEn').classList.toggle('active', l === 'en');
  document.getElementById('langVi').classList.toggle('active', l === 'vi');
  document.getElementById('navColor').textContent = t.navColor;
  document.getElementById('navSound').textContent = t.navSound;
  document.getElementById('navMod').textContent = t.navMod;
  document.querySelector('#tabMod .card-title').textContent = t.deployTitle;
  document.querySelector('#tabMod .card-sub').textContent = t.deploySub;
  document.querySelector('#tabMod .label-sm').textContent = t.modeLabel;
  document.getElementById('mRam').textContent = t.mRam;
  document.getElementById('mAuto').textContent = t.mAuto;
  document.getElementById('modeHint').textContent = installMode === 'ram' ? t.hintRam : t.hintAuto;
  document.getElementById('btnInstall').textContent = t.btnInstall;
  document.querySelector('.ready-note').textContent = t.readyNote;
  document.querySelectorAll('#tabMod .card-title')[1].textContent = t.featTitle;
  const lis = document.querySelectorAll('.feat-list li span:last-child');
  t.feats.forEach((html, i) => { if (lis[i]) lis[i].innerHTML = html; });
  document.querySelector('.restore-bar h3').textContent = t.restTitle;
  document.querySelector('.restore-bar p').innerHTML = t.restSub;
  document.getElementById('btnRestore').textContent = t.btnRestore;
  document.getElementById('guideTitle').textContent = t.guideTitle;
  document.getElementById('guideSub').textContent = t.guideSub;
  document.getElementById('guideUsbTitle').textContent = t.guideUsbTitle;
  document.getElementById('guideUsbText').innerHTML = t.guideUsbText;
  document.getElementById('guideOgTitle').textContent = t.guideOgTitle;
  document.getElementById('guideOgText').innerHTML = t.guideOgText;
  document.getElementById('guideResetTitle').textContent = t.guideResetTitle;
  document.getElementById('guideResetText').innerHTML = t.guideResetText;
  document.querySelector('#tabColor .lut-lib h2').textContent = t.lutTitle;
  document.querySelector('#tabColor .drop-btn strong').textContent = t.dropStrong;
  document.querySelector('#tabColor .drop-btn span').innerHTML = t.dropSpan;
  document.querySelector('#tabColor .btn-push').textContent = t.btnPush;
  document.querySelector('#tabColor .btn-pack:not(.btn-packs56)').innerHTML = t.btnPack;
  document.getElementById('btnInstall56Packs').textContent = t.btnPacks56;
  document.getElementById('btnLoadPhoto').textContent = t.btnPhoto;
  document.getElementById('btnResetChart').textContent = t.btnChart;
  document.querySelector('.tag-l').textContent = t.tagOrig;
  const sls = document.querySelectorAll('#tabColor .sl-grp label span');
  if (sls[0]) sls[0].textContent = t.lblStr;
  if (sls[1]) sls[1].textContent = t.lblSplit;
  document.getElementById('lutStatus').textContent = t.lutStatus;
  document.getElementById('sndLibTitle').textContent = t.sndLibTitle;
  document.getElementById('sndDropStrong').textContent = t.sndDropStrong;
  document.getElementById('sndDropSpan').textContent = t.sndDropSpan;
  document.getElementById('sndOutLabel').textContent = t.sndOutLabel;
  document.getElementById('btnPushSnd').textContent = t.btnPushSnd;
  document.getElementById('btnSaveSnd').innerHTML = t.btnSaveSnd;
  document.getElementById('sndPrevTitle').textContent = t.sndPrevTitle;
  document.getElementById('btnPlayOrig').textContent = t.btnPlayOrig;
  document.getElementById('btnPlayCam').textContent = t.btnPlayCam;
  document.getElementById('lblSndStart').textContent = t.lblSndStart;
  document.getElementById('lblSndDur').textContent = t.lblSndDur;
  document.getElementById('lblSndGain').textContent = t.lblSndGain;
  document.getElementById('lblSndFade').textContent = t.lblSndFade;
  document.getElementById('sndStatus').textContent = t.sndStatus;
  const rl = document.getElementById('logReadyLine');
  if (rl) rl.textContent = t.logReady;
  document.getElementById('usbSub').textContent = lastUsb.connected ? t.usbConn(lastUsb.mode) : t.usbWait;
}
"""


def _build_js_bundle(extra_body: str) -> str:
    script, dom_tree = extract_script_and_dom()
    i18n_src = extract_js_const_object(script, "I18N")
    set_lang_src = extract_js_function(script, "setLang")
    bytes_to_b64_src = extract_js_function(script, "bytesToB64")
    encode_sds_src = extract_js_function(script, "encodeSonySds")
    decode_sds_src = extract_js_function(script, "decodeSonySds")
    dom_json = json.dumps(dom_tree, ensure_ascii=False)
    return "\n".join(
        [
            "const __OUT = (typeof console !== 'undefined' && console.log) ? (s) => console.log(s) : (s) => print(s);",
            "const __NOW = (typeof performance !== 'undefined' && performance.now) ? () => performance.now() : () => Date.now();",
            "let installMode = 'ram';",
            "let lang = 'en';",
            "let lastUsb = { connected: false, mode: '' };",
            "let document = null;",
            f"const __DOM_TREE = {dom_json};",
            JS_DOM_HELPER,
            BASELINE_JS,
            i18n_src,
            set_lang_src,
            bytes_to_b64_src,
            encode_sds_src,
            decode_sds_src,
            extra_body,
        ]
    )


def _run_js_engine(engine_bin: str, js_source: str, is_jsc: bool = False) -> dict:
    if is_jsc:
        # Pass via -e so zero temp files are needed.
        proc = subprocess.run(
            [engine_bin, "-e", js_source],
            capture_output=True,
            text=True,
            check=False,
        )
    else:
        proc = subprocess.run(
            [engine_bin, "-e", js_source],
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
        raise AssertionError(f"No output from {engine_bin}")
    return json.loads(lines[-1])


VERIFICATION_JS_BODY = r"""
(function runVerification() {
  function assert(cond, msg) {
    if (!cond) throw new Error('Assertion failed: ' + msg);
  }

  function float32BitsEqual(a, b) {
    if (!(a instanceof Float32Array) || !(b instanceof Float32Array)) return false;
    if (a.length !== b.length) return false;
    if (typeof Buffer !== 'undefined' && typeof Buffer.compare === 'function') {
      const ba = Buffer.from(a.buffer, a.byteOffset, a.byteLength);
      const bb = Buffer.from(b.buffer, b.byteOffset, b.byteLength);
      if (Buffer.compare(ba, bb) !== 0) return false;
    }
    const ua = new Uint32Array(a.buffer, a.byteOffset, a.length);
    const ub = new Uint32Array(b.buffer, b.byteOffset, b.length);
    for (let i = 0; i < ua.length; i++) {
      if (ua[i] !== ub[i]) return false;
    }
    return true;
  }

  // ---------------- 1. bytesToB64 verification ----------------
  const hasNativeToBase64 = typeof Uint8Array.prototype.toBase64 === 'function';
  const origToBase64 = Uint8Array.prototype.toBase64;

  function callFallbackBytesToB64(u8) {
    Uint8Array.prototype.toBase64 = undefined;
    try {
      return bytesToB64(u8);
    } finally {
      if (hasNativeToBase64) {
        Uint8Array.prototype.toBase64 = origToBase64;
      } else {
        delete Uint8Array.prototype.toBase64;
      }
    }
  }

  // Every single byte 0x00..0xFF + Windows-1252 0x80..0x9F trap at all 3 mod-3 alignments.
  const all256 = new Uint8Array(256);
  for (let i = 0; i < 256; i++) all256[i] = i;
  const win1252Trap = new Uint8Array(96);
  for (let i = 0; i < 32; i++) {
    win1252Trap[i * 3] = 0x80 + i;
    win1252Trap[i * 3 + 1] = 0x80 + ((i + 7) & 31);
    win1252Trap[i * 3 + 2] = 0x80 + ((i + 19) & 31);
  }
  for (let pad = 0; pad < 3; pad++) {
    const sub = win1252Trap.subarray(pad, 96 - pad);
    const exp = baselineBytesToB64(sub);
    assert(bytesToB64(sub) === exp, 'win1252 native pad=' + pad);
    assert(callFallbackBytesToB64(sub) === exp, 'win1252 fallback pad=' + pad);
  }

  // Deterministic PRNG covering all byte values 0x00..0xFF across sizes 0..131072.
  const master = new Uint8Array(131072 + 37);
  let seed = 0x9e3779b9;
  for (let i = 0; i < master.length; i++) {
    if (i < 512) {
      master[i] = i & 0xff;
    } else {
      seed = (Math.imul(seed ^ (seed >>> 15), 0x85ebca6b) + 0xc2b2ae35) >>> 0;
      master[i] = (seed >>> 24) & 0xff;
    }
  }

  const sizes = [];
  for (let s = 0; s <= 65; s++) sizes.push(s);
  const boundaries = [
    127, 128, 129, 255, 256, 257, 511, 512, 513,
    1023, 1024, 1025, 4095, 4096, 4097,
    8190, 8191, 8192, 8193, 8194,
    16383, 16384, 16385, 29440,
    32767, 32768, 32769, 65535, 65536, 65537,
    100000, 131071, 131072
  ];
  for (let i = 0; i < boundaries.length; i++) sizes.push(boundaries[i]);

  const roundTripSamples = {};
  for (let idx = 0; idx < sizes.length; idx++) {
    const sz = sizes[idx];
    const off = (idx * 7) % 31;
    const view = master.subarray(off, off + sz);
    const copied = new Uint8Array(view);
    const ref = baselineBytesToB64(copied);
    const gotNativeView = bytesToB64(view);
    const gotNativeCopy = bytesToB64(copied);
    const gotFallbackView = callFallbackBytesToB64(view);
    assert(gotNativeView === ref, 'bytesToB64 native view mismatch at size=' + sz);
    assert(gotNativeCopy === ref, 'bytesToB64 native copy mismatch at size=' + sz);
    assert(gotFallbackView === ref, 'bytesToB64 fallback view mismatch at size=' + sz);
  }
  roundTripSamples.all256Native = bytesToB64(all256);
  roundTripSamples.all256Fallback = callFallbackBytesToB64(all256);
  roundTripSamples.win1252Native = bytesToB64(win1252Trap);
  roundTripSamples.win1252Fallback = callFallbackBytesToB64(win1252Trap);
  roundTripSamples.emptyNative = bytesToB64(new Uint8Array(0));
  roundTripSamples.chunkBoundary8193 = bytesToB64(master.subarray(0, 8193));
  roundTripSamples.max131072Len = bytesToB64(master.subarray(0, 131072)).length;

  // ---------------- 2. decodeSonySds verification ----------------
  // 2a. Empty & partial frames
  for (const len of [0, 1, 15, 31, 33, 63, 65]) {
    const sub = master.subarray(0, len);
    assert(float32BitsEqual(decodeSonySds(sub), baselineDecodeSonySds(sub)), 'partial len=' + len);
  }

  // 2b. All 256 (mode, sh) headers 0x00..0xFF across varied payloads & prev transitions
  const allHeadersBuf = new Uint8Array(256 * SDS_BLOCK * 3);
  let ptr = 0;
  for (let hdr = 0; hdr < 256; hdr++) {
    // Frame A: drive prev to positive/negative extremes, clipping, and small values (-1, 0, +1)
    allHeadersBuf[ptr] = hdr;
    for (let j = 1; j < SDS_BLOCK; j++) {
      allHeadersBuf[ptr + j] = ((hdr * 131 + j * 47) & 0xff);
    }
    ptr += SDS_BLOCK;
    // Frame B: same header with alternating 0x80 (-128), 0x7f (+127), 0xff (-1), 0x00 (0), 0x01 (+1)
    allHeadersBuf[ptr] = hdr;
    const pat = [0x80, 0x7f, 0xff, 0x00, 0x01, 0xfe, 0x02, 0x81];
    for (let j = 1; j < SDS_BLOCK; j++) {
      allHeadersBuf[ptr + j] = pat[(hdr + j) % pat.length];
    }
    ptr += SDS_BLOCK;
    // Frame C: all-zero frame immediately after non-zero prev!
    ptr += SDS_BLOCK;
  }
  assert(
    float32BitsEqual(decodeSonySds(allHeadersBuf), baselineDecodeSonySds(allHeadersBuf)),
    'all 256 headers decode parity'
  );

  // 2c. Explicit prev = -1 .. -16 negative-zero trap check (Math.trunc((-1*15)/16) === -0)
  const negZeroTrap = new Uint8Array(4 * SDS_BLOCK);
  // Frame 0: mode=0, sh=0, end at rec = -1
  negZeroTrap[0] = 0x00;
  negZeroTrap[31] = 0xff; // q = -1 -> prev becomes -1
  // Frame 1: mode=1, sh=0, all q = 0 -> pred = Math.trunc(-15/16) = -0, rec = 0
  negZeroTrap[SDS_BLOCK] = 0x10;
  // Frame 2: all zeros (prev is now 0 -> fast-skip path)
  // Frame 3: mode=0, sh=0, only very last byte j=31 is non-zero (0x01)
  negZeroTrap[3 * SDS_BLOCK + 31] = 0x01;
  assert(
    float32BitsEqual(decodeSonySds(negZeroTrap), baselineDecodeSonySds(negZeroTrap)),
    'negZeroTrap & last-byte-nonzero parity'
  );

  // 2d. Every single byte position j=1..31 individually non-zero when prev === 0 & hdr === 0
  for (let pos = 1; pos < SDS_BLOCK; pos++) {
    const single = new Uint8Array(2 * SDS_BLOCK);
    single[pos] = 0x7f;
    single[SDS_BLOCK + pos] = 0x80;
    assert(
      float32BitsEqual(decodeSonySds(single), baselineDecodeSonySds(single)),
      'single non-zero byte at pos=' + pos
    );
  }

  // 2e. Prev extremes [-32768, 32767]: drive to -32768 and +32767, then sweep headers
  const extremeFrames = new Uint8Array(64 * SDS_BLOCK);
  for (let f = 0; f < 64; f++) {
    const o = f * SDS_BLOCK;
    if (f % 4 === 0) {
      extremeFrames[o] = 0x18; // mode=1, sh=8
      extremeFrames.fill(0x80, o + 1, o + SDS_BLOCK); // clamp to -32768
    } else if (f % 4 === 1) {
      extremeFrames[o] = 0x10 | (f & 0x0f);
      for (let j = 1; j < SDS_BLOCK; j++) extremeFrames[o + j] = (j * 29 + f) & 0xff;
    } else if (f % 4 === 2) {
      extremeFrames[o] = 0x18;
      extremeFrames.fill(0x7f, o + 1, o + SDS_BLOCK); // clamp to +32767
    } else {
      extremeFrames[o] = (f & 1) ? 0x10 : 0x00; // decay vs zero reset
    }
  }
  assert(
    float32BitsEqual(decodeSonySds(extremeFrames), baselineDecodeSonySds(extremeFrames)),
    'prev extremes parity'
  );

  // 2f. Realistic shutter click round-trip through encodeSonySds + unaligned subarray
  const clickSamples = new Float32Array(7200); // 300 ms @ 24 kHz
  for (let i = 0; i < 1800; i++) {
    const env = Math.exp(-i / 220);
    clickSamples[400 + i] = env * (Math.sin(i * 0.73) * 0.7 + Math.cos(i * 1.91) * 0.3);
  }
  const encodedSds = encodeSonySds(clickSamples);
  const unaligned = new Uint8Array(encodedSds.length + 3);
  unaligned.set(encodedSds, 3);
  const unalignedView = unaligned.subarray(3, 3 + encodedSds.length);
  assert(
    float32BitsEqual(decodeSonySds(unalignedView), baselineDecodeSonySds(encodedSds)),
    'realistic shutter click unaligned subarray parity'
  );

  // ---------------- 3. setLang DOM parity & 0-query caching ----------------
  const docOpt = buildMockDom(__DOM_TREE);
  const docRef = buildMockDom(__DOM_TREE);

  function runBothSetLang(l, mode, usb) {
    installMode = mode;
    lastUsb = usb;
    document = docOpt;
    setLang(l);
    const snapOpt = docOpt._snapshot();

    installMode = mode;
    lastUsb = usb;
    document = docRef;
    baselineSetLang(l);
    const snapRef = docRef._snapshot();
    assert(snapOpt === snapRef, 'DOM parity mismatch for lang=' + l + ' mode=' + mode + ' usb=' + JSON.stringify(usb));
  }

  setLang._i18nEls = null;
  docOpt._resetCounts();
  runBothSetLang('en', 'ram', { connected: false, mode: '' });
  const firstCallCounts = Object.assign({}, docOpt._counts);
  assert(firstCallCounts.getElementById > 0, 'first call must initialize cache');

  // Subsequent toggles across installMode and lastUsb transitions must perform 0 DOM queries!
  docOpt._resetCounts();
  const transitions = [
    ['vi', 'ram', { connected: false, mode: '' }],
    ['en', 'autoboot', { connected: false, mode: '' }],
    ['vi', 'autoboot', { connected: true, mode: 'Mass Storage' }],
    ['en', 'autoboot', { connected: true, mode: 'Mass Storage' }],
    ['vi', 'ram', { connected: true, mode: 'MTP' }],
    ['en', 'ram', { connected: false, mode: '' }],
    ['en', 'autoboot', { connected: true, mode: 'Live View USB' }],
    ['vi', 'autoboot', { connected: false, mode: '' }],
  ];
  for (let i = 0; i < transitions.length; i++) {
    const [l, m, u] = transitions[i];
    runBothSetLang(l, m, u);
  }
  const cachedCounts = Object.assign({}, docOpt._counts);
  assert(
    cachedCounts.getElementById === 0 &&
      cachedCounts.querySelector === 0 &&
      cachedCounts.querySelectorAll === 0,
    'expected 0 DOM queries after first setLang, got ' + JSON.stringify(cachedCounts)
  );

  // Verify #logReadyLine replacement case:
  function replaceReadyLine(doc) {
    const box = doc.getElementById('logBox');
    const oldLine = doc.getElementById('logReadyLine');
    const newLine = doc._createElement('div', 'logReadyLine', [], 'placeholder');
    box.replaceChild(newLine, oldLine);
    return { oldLine, newLine };
  }
  const repOpt = replaceReadyLine(docOpt);
  replaceReadyLine(docRef);
  assert(repOpt.oldLine.isConnected === false, 'old logReadyLine must be disconnected');
  assert(repOpt.newLine.isConnected === true, 'new logReadyLine must be connected');

  const oldTextBefore = repOpt.oldLine.textContent;
  docOpt._resetCounts();
  runBothSetLang('en', 'ram', { connected: true, mode: 'Mass Storage' });
  const replaceCallCounts = Object.assign({}, docOpt._counts);
  assert(
    replaceCallCounts.getElementById === 1 &&
      replaceCallCounts.querySelector === 0 &&
      replaceCallCounts.querySelectorAll === 0,
    'expected exactly 1 getElementById re-query on replaced #logReadyLine, got ' + JSON.stringify(replaceCallCounts)
  );
  assert(repOpt.oldLine.textContent === oldTextBefore, 'detached old #logReadyLine must not be mutated');
  assert(repOpt.newLine.textContent === I18N.en.logReady, 'replacement #logReadyLine must be updated');

  // After replacement is cached, next toggle must be back to 0 DOM queries!
  docOpt._resetCounts();
  runBothSetLang('vi', 'autoboot', { connected: false, mode: '' });
  assert(
    docOpt._counts.getElementById === 0 &&
      docOpt._counts.querySelector === 0 &&
      docOpt._counts.querySelectorAll === 0,
    'expected 0 DOM queries after replacement #logReadyLine cached'
  );

  // Verify #logReadyLine complete removal and later re-insertion:
  for (const d of [docOpt, docRef]) {
    const box = d.getElementById('logBox');
    const cur = d.getElementById('logReadyLine');
    box.removeChild(cur);
  }
  runBothSetLang('en', 'ram', { connected: false, mode: '' });
  for (const d of [docOpt, docRef]) {
    const box = d.getElementById('logBox');
    box.appendChild(d._createElement('div', 'logReadyLine', [], ''));
  }
  runBothSetLang('vi', 'ram', { connected: true, mode: 'Mass Storage' });
  docOpt._resetCounts();
  runBothSetLang('en', 'autoboot', { connected: false, mode: '' });
  assert(docOpt._counts.getElementById === 0, 'expected 0 queries after re-inserted #logReadyLine cached');

  __OUT(JSON.stringify({
    ok: true,
    hasNativeToBase64,
    firstCallCounts,
    cachedCounts,
    replaceCallCounts,
    roundTripSamples,
  }));
})();
"""


def _build_benchmark_js_body(rounds: int = 15, scale: int = 1) -> str:
    return f"""
(function runBenchmarks() {{
  const ROUNDS = {rounds};
  const SCALE = {scale};
  const hasNativeToBase64 = typeof Uint8Array.prototype.toBase64 === 'function';
  const origToBase64 = Uint8Array.prototype.toBase64;

  // Datasets
  // 1. 29,440 B (SDS_MAX ~1188 ms shutter BIN) arbitrary binary including 0x80..0x9F
  const sdsMaxBytes = new Uint8Array(SDS_MAX);
  for (let i = 0; i < sdsMaxBytes.length; i++) sdsMaxBytes[i] = (i * 73 + 0x80) & 0xff;
  // 2. Tiny 32 B single-block buffer (honest ~1.0x / low-overhead boundary)
  const tiny32Bytes = sdsMaxBytes.subarray(0, 32);

  // 3. Realistic shutter click SDS (920 frames = 29,440 B: ~20% active transient + ~80% silence/tail)
  const realisticSds = new Uint8Array(920 * SDS_BLOCK);
  for (let f = 20; f < 200; f++) {{
    const o = f * SDS_BLOCK;
    realisticSds[o] = 0x14; // mode=1, sh=4
    for (let j = 1; j < SDS_BLOCK; j++) {{
      realisticSds[o + j] = ((f * 17 + j * 31) & 0x3f) - 32;
    }}
  }}
  realisticSds[200 * SDS_BLOCK] = 0x00; // clean reset to prev=0 for silent tail

  // 4. 100% silent padded SDS (920 frames = 29,440 B all-zero)
  const silentSds = new Uint8Array(920 * SDS_BLOCK);

  // 5. Bad-condition / dense full-scale noisy clipping SDS (920 frames = 29,440 B, zero silent frames, heavy clamping)
  const noisyClipSds = new Uint8Array(920 * SDS_BLOCK);
  for (let f = 0; f < 920; f++) {{
    const o = f * SDS_BLOCK;
    noisyClipSds[o] = 0x18; // mode=1, sh=8 (triggers clamp branches heavily)
    for (let j = 1; j < SDS_BLOCK; j++) {{
      noisyClipSds[o + j] = ((f + j) & 1) ? 0x7f : 0x80;
    }}
  }}

  // 6. Bad-condition / zero-payload with mode=1 after loud frame (prev decays slowly, cannot fast-skip while prev !== 0)
  const decayNoSkipSds = new Uint8Array(920 * SDS_BLOCK);
  decayNoSkipSds[0] = 0x18;
  decayNoSkipSds.fill(0x7f, 1, SDS_BLOCK);
  for (let f = 1; f < 920; f++) {{
    decayNoSkipSds[f * SDS_BLOCK] = 0x10; // mode=1, sh=0 -> cannot fast-skip until prev decays to 0, and hdr !== 0
  }}

  // 7. Single-frame 32 B noisy SDS & empty 0 B buffer (honest boundary cases)
  const singleFrameSds = noisyClipSds.subarray(0, 32);
  const emptyBytes = new Uint8Array(0);

  // 8. DOM tree for setLang
  const benchDoc = buildMockDom(__DOM_TREE);
  document = benchDoc;
  setLang._i18nEls = null;
  setLang('en');

  let sink = 0;

  function interleave(iters, fnBase, fnOpt) {{
    // Warmup
    for (let w = 0; w < Math.max(8, (iters >> 2)); w++) {{
      sink ^= fnBase();
      sink ^= fnOpt();
    }}
    const baseMs = [];
    const optMs = [];
    for (let r = 0; r < ROUNDS; r++) {{
      if ((r & 1) === 0) {{
        const t0 = __NOW();
        for (let i = 0; i < iters; i++) sink ^= fnBase();
        const t1 = __NOW();
        const t2 = __NOW();
        for (let i = 0; i < iters; i++) sink ^= fnOpt();
        const t3 = __NOW();
        baseMs.push((t1 - t0) / iters);
        optMs.push((t3 - t2) / iters);
      }} else {{
        const t0 = __NOW();
        for (let i = 0; i < iters; i++) sink ^= fnOpt();
        const t1 = __NOW();
        const t2 = __NOW();
        for (let i = 0; i < iters; i++) sink ^= fnBase();
        const t3 = __NOW();
        optMs.push((t1 - t0) / iters);
        baseMs.push((t3 - t2) / iters);
      }}
    }}
    return {{ rounds: ROUNDS, iters, baseMs, optMs }};
  }}

  const results = {{}};

  if (hasNativeToBase64) {{
    results.b64_29k_native = interleave(40 * SCALE,
      () => baselineBytesToB64(sdsMaxBytes).length,
      () => bytesToB64(sdsMaxBytes).length
    );
  }}

  results.b64_29k_fallback = (function() {{
    Uint8Array.prototype.toBase64 = undefined;
    try {{
      return interleave(40 * SCALE,
        () => baselineBytesToB64(sdsMaxBytes).length,
        () => bytesToB64(sdsMaxBytes).length
      );
    }} finally {{
      if (hasNativeToBase64) Uint8Array.prototype.toBase64 = origToBase64;
      else delete Uint8Array.prototype.toBase64;
    }}
  }})();

  results.b64_32b_fallback_honest = (function() {{
    Uint8Array.prototype.toBase64 = undefined;
    try {{
      return interleave(400 * SCALE,
        () => baselineBytesToB64(tiny32Bytes).length,
        () => bytesToB64(tiny32Bytes).length
      );
    }} finally {{
      if (hasNativeToBase64) Uint8Array.prototype.toBase64 = origToBase64;
      else delete Uint8Array.prototype.toBase64;
    }}
  }})();

  results.sds_silent_29k = interleave(80 * SCALE,
    () => (baselineDecodeSonySds(silentSds)[0] * 1000) | 0,
    () => (decodeSonySds(silentSds)[0] * 1000) | 0
  );

  results.sds_realistic_shutter_29k = interleave(80 * SCALE,
    () => (baselineDecodeSonySds(realisticSds)[1200] * 1000) | 0,
    () => (decodeSonySds(realisticSds)[1200] * 1000) | 0
  );

  results.sds_noisy_clip_worst_29k = interleave(80 * SCALE,
    () => (baselineDecodeSonySds(noisyClipSds)[999] * 1000) | 0,
    () => (decodeSonySds(noisyClipSds)[999] * 1000) | 0
  );

  results.sds_decay_noskip_bad_29k = interleave(80 * SCALE,
    () => (baselineDecodeSonySds(decayNoSkipSds)[31] * 1000) | 0,
    () => (decodeSonySds(decayNoSkipSds)[31] * 1000) | 0
  );

  results.sds_1frame_32b_honest = interleave(600 * SCALE,
    () => (baselineDecodeSonySds(singleFrameSds)[15] * 1000) | 0,
    () => (decodeSonySds(singleFrameSds)[15] * 1000) | 0
  );

  results.sds_empty_0b_honest = interleave(800 * SCALE,
    () => baselineDecodeSonySds(emptyBytes).length,
    () => decodeSonySds(emptyBytes).length
  );

  results.setLang_toggle = interleave(120 * SCALE,
    () => {{ baselineSetLang('vi'); baselineSetLang('en'); return lang.length; }},
    () => {{ setLang('vi'); setLang('en'); return lang.length; }}
  );

  results.setLang_cold_first_call_honest = interleave(80 * SCALE,
    () => {{ baselineSetLang('vi'); return lang.length; }},
    () => {{ setLang._i18nEls = null; setLang('vi'); return lang.length; }}
  );

  __OUT(JSON.stringify({{ ok: true, sink, results }}));
}})();
"""


def _summarize_samples_us(samples_ms: list[float]) -> dict[str, float]:
    us = sorted(v * 1000.0 for v in samples_ms)
    n = len(us)
    mid = n // 2
    median = us[mid] if (n % 2 == 1) else 0.5 * (us[mid - 1] + us[mid])
    q1 = us[n // 4]
    q3 = us[(3 * n) // 4]
    return {
        "median_us": median,
        "iqr_us": q3 - q1,
        "min_us": us[0],
        "max_us": us[-1],
    }


class TestSimdBase64SdsDecodeAndI18n(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.node_bin = shutil.which("node")
        if not cls.node_bin:
            raise RuntimeError("node runtime is required for JS verification")
        cls.has_jsc = MACOS_JSC.is_file() and os.access(MACOS_JSC, os.X_OK)

    def test_static_no_textdecoder_latin1_trap(self) -> None:
        script, _ = extract_script_and_dom()
        fn_src = extract_js_function(script, "bytesToB64")
        lowered = fn_src.lower()
        self.assertNotIn("textdecoder", lowered)
        self.assertNotIn("latin1", lowered)
        self.assertNotIn("windows-1252", lowered)
        self.assertNotIn("iso-8859-1", lowered)
        self.assertIn("toBase64", fn_src)
        self.assertIn("String.fromCharCode.apply", fn_src)

    def _assert_engine_verification(self, res: dict) -> None:
        self.assertTrue(res["ok"])
        self.assertEqual(
            res["cachedCounts"],
            {"getElementById": 0, "querySelector": 0, "querySelectorAll": 0},
        )
        self.assertEqual(
            res["replaceCallCounts"],
            {"getElementById": 1, "querySelector": 0, "querySelectorAll": 0},
        )
        samples = res["roundTripSamples"]
        expected_all256 = bytes(range(256))
        self.assertEqual(base64.b64decode(samples["all256Native"]), expected_all256)
        self.assertEqual(base64.b64decode(samples["all256Fallback"]), expected_all256)
        expected_win1252 = bytes(
            v
            for i in range(32)
            for v in (
                0x80 + i,
                0x80 + ((i + 7) & 31),
                0x80 + ((i + 19) & 31),
            )
        )
        self.assertEqual(base64.b64decode(samples["win1252Native"]), expected_win1252)
        self.assertEqual(base64.b64decode(samples["win1252Fallback"]), expected_win1252)
        self.assertEqual(samples["emptyNative"], "")
        self.assertEqual(len(base64.b64decode(samples["chunkBoundary8193"])), 8193)
        self.assertEqual(samples["max131072Len"], ((131072 + 2) // 3) * 4)

    def test_node_v8_parity_and_roundtrip(self) -> None:
        js = _build_js_bundle(VERIFICATION_JS_BODY)
        res = _run_js_engine(self.node_bin, js, is_jsc=False)
        self._assert_engine_verification(res)

    def test_webkit_jsc_parity_and_roundtrip(self) -> None:
        if not self.has_jsc:
            self.skipTest("macOS WebKit jsc binary not present on this platform")
        js = _build_js_bundle(VERIFICATION_JS_BODY)
        res = _run_js_engine(str(MACOS_JSC), js, is_jsc=True)
        self._assert_engine_verification(res)

    def test_15_round_interleaved_benchmarks(self) -> None:
        js = _build_js_bundle(_build_benchmark_js_body(rounds=15, scale=1))
        engines = [("node", self.node_bin, False)]
        if self.has_jsc:
            engines.append(("jsc", str(MACOS_JSC), True))
        required_cases = {
            "b64_29k_fallback",
            "b64_32b_fallback_honest",
            "sds_silent_29k",
            "sds_realistic_shutter_29k",
            "sds_noisy_clip_worst_29k",
            "sds_decay_noskip_bad_29k",
            "sds_1frame_32b_honest",
            "setLang_toggle",
            "setLang_cold_first_call_honest",
        }
        for name, binary, is_jsc in engines:
            with self.subTest(engine=name):
                res = _run_js_engine(binary, js, is_jsc=is_jsc)
                self.assertTrue(res["ok"])
                bench = res["results"]
                self.assertTrue(required_cases.issubset(set(bench.keys())))
                for case_name, entry in bench.items():
                    self.assertEqual(entry["rounds"], 15, msg=case_name)
                    self.assertEqual(len(entry["baseMs"]), 15, msg=case_name)
                    self.assertEqual(len(entry["optMs"]), 15, msg=case_name)
                    stats_b = _summarize_samples_us(entry["baseMs"])
                    stats_o = _summarize_samples_us(entry["optMs"])
                    self.assertGreaterEqual(stats_b["median_us"], 0.0)
                    self.assertGreaterEqual(stats_o["median_us"], 0.0)


def run_benchmark_cli(rounds: int = 19, scale: int = 3) -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        raise RuntimeError("node not found")
    js = _build_js_bundle(_build_benchmark_js_body(rounds=rounds, scale=scale))
    engines: list[tuple[str, str, bool]] = [("Node V8", node_bin, False)]
    if MACOS_JSC.is_file() and os.access(MACOS_JSC, os.X_OK):
        engines.append(("WebKit JSC", str(MACOS_JSC), True))

    for label, binary, is_jsc in engines:
        out = _run_js_engine(binary, js, is_jsc=is_jsc)
        print(f"\n### {label} ({rounds} interleaved rounds)")
        print("| Workload | Baseline median (IQR; min..max) | Optimized median (IQR; min..max) | Speedup |")
        print("|---|---:|---:|---:|")
        for case_name, entry in out["results"].items():
            b = _summarize_samples_us(entry["baseMs"])
            o = _summarize_samples_us(entry["optMs"])
            speedup = (b["median_us"] / o["median_us"]) if o["median_us"] > 0 else float("inf")
            b_str = f"{b['median_us']:.2f} us (IQR {b['iqr_us']:.2f}; {b['min_us']:.2f}..{b['max_us']:.2f})"
            o_str = f"{o['median_us']:.2f} us (IQR {o['iqr_us']:.2f}; {o['min_us']:.2f}..{o['max_us']:.2f})"
            print(f"| `{case_name}` | {b_str} | {o_str} | **{speedup:.2f}x** |")


if __name__ == "__main__":
    if "--bench" in sys.argv:
        sys.argv = [a for a in sys.argv if a != "--bench"]
        run_benchmark_cli()
    else:
        unittest.main()
