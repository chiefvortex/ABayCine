from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = REPO_ROOT / "ui" / "index.html"
MACOS_JSC = Path(
    "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"
)
WEBKIT_FRAMEWORK = Path("/System/Library/Frameworks/WebKit.framework")


STOCK_DRAW_BASE_SCENE_JS = """
function drawBaseSceneStock(ctx, w, h) {
  // Sky gradient + sun glow
  const sky = ctx.createLinearGradient(0, 0, 0, h * 0.62);
  sky.addColorStop(0, '#1f64a8');
  sky.addColorStop(0.55, '#68a6d8');
  sky.addColorStop(1, '#f3d9a4');
  ctx.fillStyle = sky;
  ctx.fillRect(0, 0, w, h * 0.62);

  const sun = ctx.createRadialGradient(w * 0.78, h * 0.36, 4, w * 0.78, h * 0.36, 95);
  sun.addColorStop(0, '#fff9db');
  sun.addColorStop(0.35, 'rgba(255,232,163,0.65)');
  sun.addColorStop(1, 'rgba(255,232,163,0)');
  ctx.fillStyle = sun;
  ctx.fillRect(0, 0, w, h * 0.65);

  // Green hills
  const grass = ctx.createLinearGradient(0, h * 0.52, 0, h);
  grass.addColorStop(0, '#3a6b35');
  grass.addColorStop(1, '#182b18');
  ctx.fillStyle = grass;
  ctx.beginPath();
  ctx.moveTo(0, h * 0.56);
  ctx.quadraticCurveTo(w * 0.25, h * 0.45, w * 0.52, h * 0.56);
  ctx.quadraticCurveTo(w * 0.78, h * 0.64, w, h * 0.52);
  ctx.lineTo(w, h);
  ctx.lineTo(0, h);
  ctx.closePath();
  ctx.fill();

  // 3 Skin-tone spheres
  const skins = [
    [w * 0.23, h * 0.45, '#fde4cf', '#c48f70', '#5c3b28'],
    [w * 0.38, h * 0.45, '#e8b68e', '#9c6644', '#402517'],
    [w * 0.53, h * 0.45, '#9d6847', '#5a3622', '#1d100a'],
  ];
  for (const [cx, cy, c0, c1, c2] of skins) {
    const g = ctx.createRadialGradient(cx - 10, cy - 10, 4, cx, cy, 30);
    g.addColorStop(0, c0);
    g.addColorStop(0.65, c1);
    g.addColorStop(1, c2);
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.arc(cx, cy, 29, 0, Math.PI * 2);
    ctx.fill();
  }

  // 18-patch ColorChecker strip
  const patches = [
    '#735244','#c29682','#627a9d','#576c43','#8580b1','#67bdaa',
    '#d67e2c','#505ba6','#c15a63','#5e3c6c','#9dbc40','#e0a32e',
    '#383d96','#469449','#af363c','#e7c71f','#bb5695','#0885a1'
  ];
  const pw = (w - 32) / patches.length;
  patches.forEach((col, i) => {
    ctx.fillStyle = col;
    ctx.fillRect(16 + i * pw + 1, h - 46, pw - 2, 22);
  });
  // Grayscale ramp
  const gr = ctx.createLinearGradient(16, 0, w - 16, 0);
  gr.addColorStop(0, '#0a0a0a');
  gr.addColorStop(1, '#f5f5f5');
  ctx.fillStyle = gr;
  ctx.fillRect(16, h - 18, w - 32, 10);
}

function __stockApplyLutRgb(r, g, b, lk, str) {
  const m = lk.matrix;
  const gam = lk.gamma;
  const nr = r / 255, ng = g / 255, nb = b / 255;
  let mr = (m[0] * nr + m[1] * ng + m[2] * nb) / 1024;
  let mg = (m[3] * nr + m[4] * ng + m[5] * nb) / 1024;
  let mb = (m[6] * nr + m[7] * ng + m[8] * nb) / 1024;
  const mapG = (v) => {
    const c = Math.max(0, Math.min(1, v));
    const pos = c * 95;
    const i0 = Math.floor(pos), i1 = Math.min(95, i0 + 1);
    const f = pos - i0;
    return ((gam[i0] * (1 - f) + gam[i1] * f) / 1023) * 255;
  };
  const or = mapG(mr), og = mapG(mg), ob = mapG(mb);
  return [
    Math.max(0, Math.min(255, Math.round(r * (1 - str) + or * str))),
    Math.max(0, Math.min(255, Math.round(g * (1 - str) + og * str))),
    Math.max(0, Math.min(255, Math.round(b * (1 - str) + ob * str))),
  ];
}

function __renderPreviewStock() {
  if (!looks.length) return;
  const lk = looks[selectedIdx];
  const str = Number(document.getElementById('slStr').value) / 100;
  const splitOn = document.getElementById('chkSplit').checked;
  const splitRatio = splitOn ? Number(document.getElementById('slSplit').value) / 100 : 0;

  document.getElementById('valStr').textContent = Math.round(str * 100) + '%';
  document.getElementById('valSplit').textContent = Math.round(Number(document.getElementById('slSplit').value)) + '%';
  document.getElementById('prevTitle').textContent = `Live LUT Preview — ${lk.name}`;
  document.getElementById('tagRight').textContent = `${lk.name} (${Math.round(str * 100)}%)`;

  const cv = document.getElementById('lutCanvas');
  const ctx = cv.getContext('2d');
  const w = cv.width, h = cv.height;
  if (customPhotoImg) {
    ctx.fillStyle = '#0a0d13';
    ctx.fillRect(0, 0, w, h);
    const scale = Math.max(w / customPhotoImg.width, h / customPhotoImg.height);
    const dw = customPhotoImg.width * scale;
    const dh = customPhotoImg.height * scale;
    ctx.drawImage(customPhotoImg, (w - dw) / 2, (h - dh) / 2, dw, dh);
  } else {
    drawBaseSceneStock(ctx, w, h);
  }

  const splitX = Math.round(w * splitRatio);
  const img = ctx.getImageData(0, 0, w, h);
  const d = img.data;
  for (let y = 0; y < h; y++) {
    for (let x = splitX; x < w; x++) {
      const i = (y * w + x) * 4;
      const [r, g, b] = __stockApplyLutRgb(d[i], d[i + 1], d[i + 2], lk, str);
      d[i] = r; d[i + 1] = g; d[i + 2] = b;
    }
  }
  ctx.putImageData(img, 0, 0);

  if (splitOn) {
    ctx.strokeStyle = 'rgba(255,255,255,0.85)';
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(splitX, 0);
    ctx.lineTo(splitX, h);
    ctx.stroke();
  }
}
"""


SOFTWARE_CANVAS_HARNESS_JS = r"""
const __OUT = (typeof console !== 'undefined' && console.log)
  ? (s) => console.log(s)
  : (s) => print(s);
const __NOW = (typeof performance !== 'undefined' && performance.now)
  ? () => performance.now()
  : () => Date.now();

if (typeof globalThis.ImageData === 'undefined') {
  globalThis.ImageData = class ImageData {
    constructor(a, b, c) {
      if (typeof a === 'number') {
        this.width = a | 0;
        this.height = b | 0;
        this.data = new Uint8ClampedArray(this.width * this.height * 4);
      } else {
        this.data = a;
        this.width = b | 0;
        this.height = c !== undefined ? (c | 0) : ((a.length / (4 * this.width)) | 0);
      }
    }
  };
}

function __makeDomStub(extra) {
  const el = {
    value: '0',
    checked: false,
    disabled: false,
    textContent: '',
    _innerHTML: '',
    style: {},
    classList: {
      _set: {},
      contains(c) { return !!this._set[c]; },
      add(c) { this._set[c] = true; },
      remove(c) { delete this._set[c]; },
      toggle(c, f) {
        const on = f === undefined ? !this._set[c] : !!f;
        if (on) this._set[c] = true; else delete this._set[c];
        return on;
      },
    },
    get innerHTML() { return this._innerHTML; },
    set innerHTML(v) { this._innerHTML = String(v); },
    get childElementCount() { return this._innerHTML ? 1 : 0; },
  };
  if (extra) Object.assign(el, extra);
  return el;
}

function __resetPreviewCaches() {
  if (typeof lutPreviewCache !== 'undefined' && lutPreviewCache) {
    lutPreviewCache.offCanvas = null;
    lutPreviewCache.offCtx = null;
    lutPreviewCache.photoImg = null;
    lutPreviewCache.photoSrc = '';
    lutPreviewCache.photoW = 0;
    lutPreviewCache.photoH = 0;
    lutPreviewCache.w = 0;
    lutPreviewCache.h = 0;
    lutPreviewCache.baseImgData = null;
    lutPreviewCache.baseRgba = null;
    lutPreviewCache.base32 = null;
    lutPreviewCache.fullBaseVer = -1;
    lutPreviewCache.lk = null;
    lutPreviewCache.matrixKey = '';
    lutPreviewCache.gammaKey = '';
    lutPreviewCache.gradedFullVer = -1;
    lutPreviewCache.gradedStr = -1;
    lutPreviewCache.gradedImgData = null;
    lutPreviewCache.gradedRgba = null;
    lutPreviewCache.graded32 = null;
    lutPreviewCache.compImgData = null;
    lutPreviewCache.comp32 = null;
    lutPreviewCache.compBaseVer = -1;
    lutPreviewCache.compGradedVer = -1;
    lutPreviewCache.compSplitX = -1;
    lutPreviewCache.domLk = null;
    lutPreviewCache.domMatrixKey = '';
    lutPreviewCache.domGammaKey = '';
  }
  if (typeof basePixels !== 'undefined') {
    basePixels = null;
  }
  if (typeof basePixelsSrc !== 'undefined') {
    basePixelsSrc = null;
  }
}

function __parseColor(str) {
  if (typeof str !== 'string') return [0, 0, 0, 255];
  const s = str.trim();
  if (s[0] === '#') {
    if (s.length === 7) {
      return [
        parseInt(s.slice(1, 3), 16),
        parseInt(s.slice(3, 5), 16),
        parseInt(s.slice(5, 7), 16),
        255,
      ];
    }
    if (s.length === 4) {
      return [
        parseInt(s[1] + s[1], 16),
        parseInt(s[2] + s[2], 16),
        parseInt(s[3] + s[3], 16),
        255,
      ];
    }
  }
  const m = s.match(/^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)$/i);
  if (m) {
    const a = m[4] === undefined ? 1 : Math.max(0, Math.min(1, parseFloat(m[4])));
    return [
      Math.max(0, Math.min(255, Math.round(parseFloat(m[1])))),
      Math.max(0, Math.min(255, Math.round(parseFloat(m[2])))),
      Math.max(0, Math.min(255, Math.round(parseFloat(m[3])))),
      Math.round(a * 255),
    ];
  }
  return [0, 0, 0, 255];
}

class __SwGradient {
  constructor(kind, coords, statsHook) {
    this.kind = kind;
    this.coords = coords;
    this.stops = [];
    this._statsHook = statsHook;
  }
  addColorStop(offset, color) {
    if (this._statsHook) this._statsHook('addColorStop');
    this.stops.push({ offset: Number(offset), rgba: __parseColor(color) });
    this.stops.sort((a, b) => a.offset - b.offset);
  }
  sampleAt(t, out) {
    const stops = this.stops;
    const n = stops.length;
    if (n === 0) {
      out[0] = 0; out[1] = 0; out[2] = 0; out[3] = 0;
      return;
    }
    if (t <= stops[0].offset || n === 1) {
      const c = stops[0].rgba;
      out[0] = c[0]; out[1] = c[1]; out[2] = c[2]; out[3] = c[3];
      return;
    }
    if (t >= stops[n - 1].offset) {
      const c = stops[n - 1].rgba;
      out[0] = c[0]; out[1] = c[1]; out[2] = c[2]; out[3] = c[3];
      return;
    }
    for (let i = 0; i < n - 1; i++) {
      const s0 = stops[i], s1 = stops[i + 1];
      if (t >= s0.offset && t <= s1.offset) {
        const span = s1.offset - s0.offset;
        const f = span > 0 ? (t - s0.offset) / span : 0;
        const inv = 1 - f;
        out[0] = (s0.rgba[0] * inv + s1.rgba[0] * f + 0.5) | 0;
        out[1] = (s0.rgba[1] * inv + s1.rgba[1] * f + 0.5) | 0;
        out[2] = (s0.rgba[2] * inv + s1.rgba[2] * f + 0.5) | 0;
        out[3] = (s0.rgba[3] * inv + s1.rgba[3] * f + 0.5) | 0;
        return;
      }
    }
  }
  sampleXY(px, py, out) {
    if (this.kind === 'linear') {
      const [x0, y0, x1, y1] = this.coords;
      const dx = x1 - x0, dy = y1 - y0;
      const denom = dx * dx + dy * dy;
      const t = denom > 0 ? ((px - x0) * dx + (py - y0) * dy) / denom : 0;
      this.sampleAt(t < 0 ? 0 : t > 1 ? 1 : t, out);
      return;
    }
    const [x0, y0, r0, x1, y1, r1] = this.coords;
    const dx = x1 - x0, dy = y1 - y0, dr = r1 - r0;
    const fx = px - x0, fy = py - y0;
    const a = dx * dx + dy * dy - dr * dr;
    const b = -2 * (fx * dx + fy * dy + r0 * dr);
    const c = fx * fx + fy * fy - r0 * r0;
    let t = 1;
    if (Math.abs(a) < 1e-9) {
      t = Math.abs(b) > 1e-9 ? -c / b : 0;
    } else {
      const disc = b * b - 4 * a * c;
      if (disc < 0) {
        out[0] = 0; out[1] = 0; out[2] = 0; out[3] = 0;
        return;
      }
      const sq = Math.sqrt(disc);
      const t1 = (-b + sq) / (2 * a);
      const t2 = (-b - sq) / (2 * a);
      if (r0 + t1 * dr >= 0 && r0 + t2 * dr >= 0) {
        t = Math.max(t1, t2);
      } else if (r0 + t1 * dr >= 0) {
        t = t1;
      } else {
        t = t2;
      }
    }
    this.sampleAt(t < 0 ? 0 : t > 1 ? 1 : t, out);
  }
}

function __blendPixel(buf, idx, r, g, b, a) {
  if (a <= 0) return;
  if (a >= 255) {
    buf[idx] = r;
    buf[idx + 1] = g;
    buf[idx + 2] = b;
    buf[idx + 3] = 255;
    return;
  }
  const da = buf[idx + 3];
  if (da === 0) {
    buf[idx] = r;
    buf[idx + 1] = g;
    buf[idx + 2] = b;
    buf[idx + 3] = a;
    return;
  }
  const sa = a / 255;
  const inv = 1 - sa;
  const outA = sa + (da / 255) * inv;
  buf[idx] = Math.min(255, Math.round((r * sa + buf[idx] * (da / 255) * inv) / outA));
  buf[idx + 1] = Math.min(255, Math.round((g * sa + buf[idx + 1] * (da / 255) * inv) / outA));
  buf[idx + 2] = Math.min(255, Math.round((b * sa + buf[idx + 2] * (da / 255) * inv) / outA));
  buf[idx + 3] = Math.min(255, Math.round(outA * 255));
}

function __freshCounts() {
  return {
    createLinearGradient: 0,
    createRadialGradient: 0,
    addColorStop: 0,
    beginPath: 0,
    moveTo: 0,
    quadraticCurveTo: 0,
    lineTo: 0,
    closePath: 0,
    arc: 0,
    fill: 0,
    fillRect: 0,
    clearRect: 0,
    stroke: 0,
    drawImage: 0,
    getImageData: 0,
    putImageData: 0,
  };
}

class __SwContext2D {
  constructor(canvas, registry) {
    this.canvas = canvas;
    this._registry = registry;
    this.fillStyle = '#000000';
    this.strokeStyle = '#000000';
    this.lineWidth = 1;
    this._path = [];
    this._circle = null;
    this._tmpRgba = [0, 0, 0, 255];
    this.counts = __freshCounts();
  }
  _bump(op) {
    this.counts[op] = (this.counts[op] || 0) + 1;
    if (this._registry) {
      this._registry.total[op] = (this._registry.total[op] || 0) + 1;
    }
  }
  resetCounts() {
    this.counts = __freshCounts();
  }
  createLinearGradient(x0, y0, x1, y1) {
    this._bump('createLinearGradient');
    return new __SwGradient('linear', [x0, y0, x1, y1], (op) => this._bump(op));
  }
  createRadialGradient(x0, y0, r0, x1, y1, r1) {
    this._bump('createRadialGradient');
    return new __SwGradient('radial', [x0, y0, r0, x1, y1, r1], (op) => this._bump(op));
  }
  beginPath() {
    this._bump('beginPath');
    this._path = [];
    this._circle = null;
  }
  moveTo(x, y) {
    this._bump('moveTo');
    this._path.push([x, y]);
  }
  lineTo(x, y) {
    this._bump('lineTo');
    this._path.push([x, y]);
  }
  quadraticCurveTo(cpx, cpy, x, y) {
    this._bump('quadraticCurveTo');
    const last = this._path.length ? this._path[this._path.length - 1] : [0, 0];
    const x0 = last[0], y0 = last[1];
    const steps = 24;
    for (let s = 1; s <= steps; s++) {
      const t = s / steps;
      const omt = 1 - t;
      this._path.push([
        omt * omt * x0 + 2 * omt * t * cpx + t * t * x,
        omt * omt * y0 + 2 * omt * t * cpy + t * t * y,
      ]);
    }
  }
  closePath() {
    this._bump('closePath');
    if (this._path.length > 1) {
      this._path.push([this._path[0][0], this._path[0][1]]);
    }
  }
  arc(cx, cy, r, a0, a1) {
    this._bump('arc');
    if (Math.abs(a1 - a0) >= Math.PI * 1.999 && this._path.length === 0) {
      this._circle = [cx, cy, r];
      return;
    }
    const steps = 36;
    for (let s = 0; s <= steps; s++) {
      const a = a0 + ((a1 - a0) * s) / steps;
      this._path.push([cx + Math.cos(a) * r, cy + Math.sin(a) * r]);
    }
  }
  _fillPixel(px, py, solid) {
    const w = this.canvas.width;
    const idx = (py * w + px) * 4;
    if (solid) {
      __blendPixel(this.canvas._buf, idx, solid[0], solid[1], solid[2], solid[3]);
    } else {
      const out = this._tmpRgba;
      this.fillStyle.sampleXY(px + 0.5, py + 0.5, out);
      __blendPixel(this.canvas._buf, idx, out[0], out[1], out[2], out[3]);
    }
  }
  clearRect(x, y, rw, rh) {
    this._bump('clearRect');
    const cw = this.canvas.width, ch = this.canvas.height;
    if (cw <= 0 || ch <= 0 || rw <= 0 || rh <= 0) return;
    const x0 = Math.max(0, Math.floor(x));
    const y0 = Math.max(0, Math.floor(y));
    const x1 = Math.min(cw, Math.ceil(x + rw));
    const y1 = Math.min(ch, Math.ceil(y + rh));
    const buf = this.canvas._buf;
    if (x0 === 0 && y0 === 0 && x1 === cw && y1 === ch) {
      buf.fill(0);
      return;
    }
    for (let py = y0; py < y1; py++) {
      buf.fill(0, (py * cw + x0) * 4, (py * cw + x1) * 4);
    }
  }
  fillRect(x, y, rw, rh) {
    this._bump('fillRect');
    const cw = this.canvas.width, ch = this.canvas.height;
    if (cw <= 0 || ch <= 0 || rw <= 0 || rh <= 0) return;
    const x0 = Math.max(0, Math.floor(x));
    const y0 = Math.max(0, Math.floor(y));
    const x1 = Math.min(cw, Math.ceil(x + rw));
    const y1 = Math.min(ch, Math.ceil(y + rh));
    const isGrad = this.fillStyle && typeof this.fillStyle === 'object' && this.fillStyle.sampleXY;
    const solid = isGrad ? null : __parseColor(this.fillStyle);
    if (solid && solid[3] === 255 && x0 === 0 && x1 === cw && y0 === 0 && y1 === ch) {
      const buf = this.canvas._buf;
      for (let i = 0; i < buf.length; i += 4) {
        buf[i] = solid[0];
        buf[i + 1] = solid[1];
        buf[i + 2] = solid[2];
        buf[i + 3] = 255;
      }
      return;
    }
    for (let py = y0; py < y1; py++) {
      for (let px = x0; px < x1; px++) {
        this._fillPixel(px, py, solid);
      }
    }
  }
  fill() {
    this._bump('fill');
    const cw = this.canvas.width, ch = this.canvas.height;
    if (cw <= 0 || ch <= 0) return;
    const isGrad = this.fillStyle && typeof this.fillStyle === 'object' && this.fillStyle.sampleXY;
    const solid = isGrad ? null : __parseColor(this.fillStyle);
    if (this._circle) {
      const [cx, cy, r] = this._circle;
      const r2 = r * r;
      const x0 = Math.max(0, Math.floor(cx - r));
      const x1 = Math.min(cw, Math.ceil(cx + r));
      const y0 = Math.max(0, Math.floor(cy - r));
      const y1 = Math.min(ch, Math.ceil(cy + r));
      for (let py = y0; py < y1; py++) {
        const dy = py + 0.5 - cy;
        const dy2 = dy * dy;
        for (let px = x0; px < x1; px++) {
          const dx = px + 0.5 - cx;
          if (dx * dx + dy2 <= r2) {
            this._fillPixel(px, py, solid);
          }
        }
      }
      return;
    }
    const pts = this._path;
    const n = pts.length;
    if (n < 3) return;
    let minY = ch, maxY = 0;
    for (let i = 0; i < n; i++) {
      if (pts[i][1] < minY) minY = pts[i][1];
      if (pts[i][1] > maxY) maxY = pts[i][1];
    }
    const y0 = Math.max(0, Math.floor(minY));
    const y1 = Math.min(ch, Math.ceil(maxY));
    const xs = [];
    for (let py = y0; py < y1; py++) {
      const sy = py + 0.5;
      xs.length = 0;
      for (let i = 0, j = n - 1; i < n; j = i++) {
        const xi = pts[i][0], yi = pts[i][1];
        const xj = pts[j][0], yj = pts[j][1];
        if ((yi > sy) !== (yj > sy)) {
          xs.push(xi + ((sy - yi) * (xj - xi)) / (yj - yi));
        }
      }
      xs.sort((a, b) => a - b);
      for (let k = 0; k + 1 < xs.length; k += 2) {
        const xStart = Math.max(0, Math.floor(xs[k] + 0.5));
        const xEnd = Math.min(cw, Math.floor(xs[k + 1] + 0.5));
        for (let px = xStart; px < xEnd; px++) {
          this._fillPixel(px, py, solid);
        }
      }
    }
  }
  stroke() {
    this._bump('stroke');
    if (this._path.length < 2) return;
    const cw = this.canvas.width, ch = this.canvas.height;
    const col = __parseColor(this.strokeStyle);
    const x = Math.round(this._path[0][0]);
    const half = Math.max(1, Math.round(this.lineWidth / 2));
    for (let py = 0; py < ch; py++) {
      for (let px = Math.max(0, x - half); px < Math.min(cw, x + half); px++) {
        __blendPixel(this.canvas._buf, (py * cw + px) * 4, col[0], col[1], col[2], col[3]);
      }
    }
  }
  drawImage(src, dx, dy, dw, dh) {
    this._bump('drawImage');
    const cw = this.canvas.width, ch = this.canvas.height;
    const sw = src.width | 0, sh = src.height | 0;
    if (sw <= 0 || sh <= 0) {
      throw new Error('InvalidStateError: zero-sized drawImage source');
    }
    if (cw <= 0 || ch <= 0) return;
    const sbuf = src._buf;
    const dbuf = this.canvas._buf;
    if (arguments.length === 3 && dx === 0 && dy === 0 && sw === cw && sh === ch) {
      dbuf.set(sbuf);
      return;
    }
    const outW = dw === undefined ? sw : dw;
    const outH = dh === undefined ? sh : dh;
    if (outW <= 0 || outH <= 0) return;
    const x0 = Math.max(0, Math.round(dx));
    const y0 = Math.max(0, Math.round(dy));
    const x1 = Math.min(cw, Math.round(dx + outW));
    const y1 = Math.min(ch, Math.round(dy + outH));
    for (let py = y0; py < y1; py++) {
      const sy = Math.min(sh - 1, Math.max(0, Math.floor(((py - dy) * sh) / outH)));
      for (let px = x0; px < x1; px++) {
        const sx = Math.min(sw - 1, Math.max(0, Math.floor(((px - dx) * sw) / outW)));
        const si = (sy * sw + sx) * 4;
        const di = (py * cw + px) * 4;
        __blendPixel(dbuf, di, sbuf[si], sbuf[si + 1], sbuf[si + 2], sbuf[si + 3]);
      }
    }
  }
  getImageData(x, y, w, h) {
    this._bump('getImageData');
    const copy = new Uint8ClampedArray(w * h * 4);
    if (x === 0 && y === 0 && w === this.canvas.width && h === this.canvas.height) {
      copy.set(this.canvas._buf);
      return new globalThis.ImageData(copy, w, h);
    }
    const cw = this.canvas.width;
    for (let row = 0; row < h; row++) {
      const srcOff = ((y + row) * cw + x) * 4;
      copy.set(this.canvas._buf.subarray(srcOff, srcOff + w * 4), row * w * 4);
    }
    return new globalThis.ImageData(copy, w, h);
  }
  putImageData(img, x, y) {
    this._bump('putImageData');
    if (x === 0 && y === 0 && img.width === this.canvas.width && img.height === this.canvas.height) {
      this.canvas._buf.set(img.data);
    }
  }
}

class __SwCanvas {
  constructor(w, h, doc, registry) {
    this._w = w | 0;
    this._h = h | 0;
    this._buf = new Uint8ClampedArray(Math.max(0, this._w * this._h * 4));
    this.ownerDocument = doc || null;
    this._registry = registry || null;
    this._ctx = null;
  }
  get width() { return this._w; }
  set width(v) {
    const nw = Math.max(0, v | 0);
    this._w = nw;
    this._buf = new Uint8ClampedArray(Math.max(0, this._w * this._h * 4));
  }
  get height() { return this._h; }
  set height(v) {
    const nh = Math.max(0, v | 0);
    this._h = nh;
    this._buf = new Uint8ClampedArray(Math.max(0, this._w * this._h * 4));
  }
  getContext(kind) {
    if (kind !== '2d') return null;
    if (!this._ctx) {
      this._ctx = new __SwContext2D(this, this._registry);
    }
    return this._ctx;
  }
}

function __createRegistry() {
  const reg = {
    createdCanvases: [],
    total: __freshCounts(),
    resetTotal() {
      this.total = __freshCounts();
      for (const cv of this.createdCanvases) {
        if (cv._ctx) cv._ctx.resetCounts();
      }
    },
  };
  return reg;
}

function __fnv1aHex(u8) {
  let h = 0x811c9dc5;
  for (let i = 0; i < u8.length; i++) {
    h ^= u8[i];
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return ('00000000' + (h >>> 0).toString(16)).slice(-8);
}

function __diffBytes(a, b) {
  if (a.length !== b.length) return Math.max(a.length, b.length);
  let diff = 0;
  for (let i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) diff++;
  }
  return diff;
}
"""


WEBKIT_OBJC_RUNNER_SRC = r"""
#import <Foundation/Foundation.h>
#import <AppKit/AppKit.h>
#import <WebKit/WebKit.h>

int main(int argc, const char * argv[]) {
    @autoreleasepool {
        if (argc < 3) {
            fprintf(stderr, "Usage: wk_runner <html_file> <js_expr>\n");
            return 2;
        }
        NSString *htmlPath = [NSString stringWithUTF8String:argv[1]];
        NSString *jsExpr = [NSString stringWithUTF8String:argv[2]];
        NSError *readErr = nil;
        NSString *html = [NSString stringWithContentsOfFile:htmlPath
                                                   encoding:NSUTF8StringEncoding
                                                      error:&readErr];
        if (!html) {
            fprintf(stderr, "Read failed: %s\n", [[readErr localizedDescription] UTF8String]);
            return 2;
        }

        [NSApplication sharedApplication];
        WKWebViewConfiguration *cfg = [[WKWebViewConfiguration alloc] init];
        WKWebView *wv = [[WKWebView alloc] initWithFrame:NSMakeRect(0, 0, 520, 235)
                                           configuration:cfg];
        [wv loadHTMLString:html baseURL:nil];

        __block BOOL ready = NO;
        NSDate *loadDeadline = [NSDate dateWithTimeIntervalSinceNow:8.0];
        while (!ready && [[NSDate date] compare:loadDeadline] == NSOrderedAscending) {
            [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                     beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
            if (!wv.isLoading) {
                __block BOOL pending = YES;
                [wv evaluateJavaScript:@"document.readyState === 'complete' && window.__WK_READY === true"
                     completionHandler:^(id res, NSError *err) {
                    if (!err && [res boolValue]) ready = YES;
                    pending = NO;
                }];
                while (pending) {
                    [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                             beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
                }
            }
        }
        if (!ready) {
            fprintf(stderr, "WKWebView load timeout\n");
            return 3;
        }

        __block NSString *jsonOut = nil;
        __block NSString *errOut = nil;
        __block BOOL evalPending = YES;
        [wv evaluateJavaScript:jsExpr completionHandler:^(id res, NSError *err) {
            if (err) {
                errOut = [err localizedDescription];
            } else if ([res isKindOfClass:[NSString class]]) {
                jsonOut = (NSString *)res;
            } else if (res != nil) {
                jsonOut = [NSString stringWithFormat:@"%@", res];
            } else {
                jsonOut = @"null";
            }
            evalPending = NO;
        }];
        NSDate *evalDeadline = [NSDate dateWithTimeIntervalSinceNow:30.0];
        while (evalPending && [[NSDate date] compare:evalDeadline] == NSOrderedAscending) {
            [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                     beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.002]];
        }
        if (evalPending) {
            fprintf(stderr, "WKWebView eval timeout\n");
            return 4;
        }
        if (errOut) {
            fprintf(stderr, "WKWebView JS error: %s\n", [errOut UTF8String]);
            return 5;
        }
        printf("%s\n", [jsonOut UTF8String]);
        return 0;
    }
}
"""


def extract_script() -> str:
    html = INDEX_HTML.read_text(encoding="utf-8")
    m = re.search(r"<script>([\s\S]*?)</script>", html)
    if not m:
        raise AssertionError("Missing <script> block in ui/index.html")
    return m.group(1)


def extract_js_function(script: str, fn_name: str) -> str:
    marker = f"function {fn_name}("
    pos = script.find(marker)
    if pos < 0:
        marker = f"async function {fn_name}("
        pos = script.find(marker)
    if pos < 0:
        raise ValueError(f"Function {fn_name} not found")
    brace_start = script.index("{", pos)
    depth = 0
    in_str: str | None = None
    in_line_comment = False
    in_block_comment = False
    escaped = False
    for idx in range(brace_start, len(script)):
        ch = script[idx]
        nxt = script[idx + 1] if idx + 1 < len(script) else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
            continue
        if in_str is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch == "/" and nxt == "/":
            in_line_comment = True
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return script[pos : idx + 1]
    raise ValueError(f"Unclosed function {fn_name}")


def extract_lut_preview_span(script: str) -> str:
    start = -1
    for marker in (
        "function applyLutRgb(",
        "function applyLutPixels(",
        "function drawBaseScene(",
    ):
        pos = script.find(marker)
        if pos >= 0:
            start = pos
            break
    if start < 0:
        raise ValueError("LUT preview start marker not found in ui/index.html")
    rp_src = extract_js_function(script, "renderPreview")
    rp_pos = script.find("function renderPreview(", start)
    if rp_pos < 0:
        rp_pos = script.index("async function renderPreview(", start)
    return script[start : rp_pos + len(rp_src)]


def build_js_bundle(body_js: str) -> str:
    script = extract_script()
    lut_preview_span = extract_lut_preview_span(script)
    return "\n".join(
        [
            SOFTWARE_CANVAS_HARNESS_JS,
            STOCK_DRAW_BASE_SCENE_JS,
            lut_preview_span,
            body_js,
        ]
    )


def run_js_engine(engine_bin: str, js_source: str) -> dict:
    with tempfile.TemporaryDirectory(prefix="abaycine_base_scene_") as td:
        script_path = Path(td) / "harness.js"
        script_path.write_text(js_source, encoding="utf-8")
        proc = subprocess.run(
            [engine_bin, str(script_path)],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        if not lines:
            raise AssertionError(f"Empty output from {engine_bin}: stderr={proc.stderr}")
        return json.loads(lines[-1])


def compile_webkit_runner(tmp_dir: str) -> str | None:
    if sys.platform != "darwin" or not WEBKIT_FRAMEWORK.exists():
        return None
    clang = shutil.which("clang")
    if not clang:
        return None
    src_path = Path(tmp_dir) / "wk_runner.m"
    bin_path = Path(tmp_dir) / "wk_runner"
    src_path.write_text(WEBKIT_OBJC_RUNNER_SRC, encoding="utf-8")
    proc = subprocess.run(
        [
            clang,
            "-O2",
            "-fobjc-arc",
            "-framework",
            "Foundation",
            "-framework",
            "AppKit",
            "-framework",
            "WebKit",
            str(src_path),
            "-o",
            str(bin_path),
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if proc.returncode != 0:
        return None
    probe_html = Path(tmp_dir) / "probe.html"
    probe_html.write_text(
        "<!doctype html><html><body><script>window.__WK_READY=true;</script></body></html>",
        encoding="utf-8",
    )
    probe = subprocess.run(
        [str(bin_path), str(probe_html), "JSON.stringify({ok:true})"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if probe.returncode != 0:
        return None
    return str(bin_path)


def _compute_stats(samples_us: list[float]) -> dict[str, float]:
    ordered = sorted(samples_us)
    n = len(ordered)
    mid = n // 2
    median = ordered[mid] if n % 2 == 1 else 0.5 * (ordered[mid - 1] + ordered[mid])
    q1 = ordered[n // 4]
    q3 = ordered[(3 * n) // 4]
    return {
        "median": median,
        "iqr": q3 - q1,
        "min": ordered[0],
        "max": ordered[-1],
    }


VERIFICATION_BODY_JS = r"""
(function() {
  const reg = __createRegistry();
  const doc = {
    createElement(tag) {
      if (String(tag).toLowerCase() === 'canvas') {
        const cv = new __SwCanvas(300, 150, doc, reg);
        reg.createdCanvases.push(cv);
        return cv;
      }
      return __makeDomStub();
    }
  };
  globalThis.document = doc;

  // 1. 0-byte RGBA parity across 520x235x4 = 488,800 bytes (stock vs cold vs warm + dirty target)
  const cvStock = new __SwCanvas(520, 235, doc, null);
  const ctxStock = cvStock.getContext('2d');
  drawBaseSceneStock(ctxStock, 520, 235);
  const stockData = ctxStock.getImageData(0, 0, 520, 235).data;

  drawBaseScene._cv = null;
  drawBaseScene._w = 0;
  drawBaseScene._h = 0;

  const cvCold = new __SwCanvas(520, 235, doc, reg);
  const ctxCold = cvCold.getContext('2d');
  reg.resetTotal();
  ctxCold.resetCounts();
  drawBaseScene(ctxCold, 520, 235);
  const coldData = ctxCold.getImageData(0, 0, 520, 235).data;
  // Exclude the verification getImageData read above from cold call counts
  ctxCold.counts.getImageData -= 1;
  reg.total.getImageData -= 1;

  const offCv = drawBaseScene._cv;
  const offCtx = offCv ? offCv.getContext('2d') : null;
  const coldCounts = {
    target: Object.assign({}, ctxCold.counts),
    offscreen: offCtx ? Object.assign({}, offCtx.counts) : null,
    total: Object.assign({}, reg.total),
    createdCanvasCount: reg.createdCanvases.length,
  };

  // Pre-dirty the warm canvas with bright magenta to prove full 100% opaque overwrite
  const cvWarm = new __SwCanvas(520, 235, doc, reg);
  const ctxWarm = cvWarm.getContext('2d');
  ctxWarm.fillStyle = '#ff00ff';
  ctxWarm.fillRect(0, 0, 520, 235);

  reg.resetTotal();
  ctxWarm.resetCounts();
  if (offCtx) offCtx.resetCounts();
  drawBaseScene(ctxWarm, 520, 235);
  const warmCounts = {
    target: Object.assign({}, ctxWarm.counts),
    offscreen: offCtx ? Object.assign({}, offCtx.counts) : null,
    total: Object.assign({}, reg.total),
    createdCanvasCount: reg.createdCanvases.length,
  };
  const warmData = ctxWarm.getImageData(0, 0, 520, 235).data;

  // Verify non-trivial scene anatomy: distinct colors in sky, sun, hill, 3 spheres, 18 patches, grayscale
  let minAlpha = 255;
  for (let i = 3; i < stockData.length; i += 4) {
    if (stockData[i] < minAlpha) minAlpha = stockData[i];
  }
  const pxAt = (buf, x, y) => {
    const o = (y * 520 + x) * 4;
    return [buf[o], buf[o + 1], buf[o + 2], buf[o + 3]];
  };

  // 2. Automatic cache rebuild when (w, h) changes, reusing the cached offscreen <canvas>
  const dims = [[640, 360], [320, 180], [520, 235]];
  const resizeChecks = [];
  for (const [rw, rh] of dims) {
    const refCv = new __SwCanvas(rw, rh, doc, null);
    drawBaseSceneStock(refCv.getContext('2d'), rw, rh);
    const refBuf = refCv.getContext('2d').getImageData(0, 0, rw, rh).data;

    const dstCv = new __SwCanvas(rw, rh, doc, reg);
    drawBaseScene(dstCv.getContext('2d'), rw, rh);
    const coldResizeBuf = dstCv.getContext('2d').getImageData(0, 0, rw, rh).data;

    const dstWarmCv = new __SwCanvas(rw, rh, doc, reg);
    drawBaseScene(dstWarmCv.getContext('2d'), rw, rh);
    const warmResizeBuf = dstWarmCv.getContext('2d').getImageData(0, 0, rw, rh).data;

    resizeChecks.push({
      w: rw,
      h: rh,
      bytes: refBuf.length,
      diffCold: __diffBytes(refBuf, coldResizeBuf),
      diffWarm: __diffBytes(refBuf, warmResizeBuf),
      cachedW: drawBaseScene._w,
      cachedH: drawBaseScene._h,
      sameOffscreenNode: drawBaseScene._cv === offCv,
      createdCanvasCount: reg.createdCanvases.length,
    });
  }

  // 3. Fallback safety: OffscreenCanvas worker path, no-document path, fractional (w, h), and (0, 0)
  const fnRefBefore = drawBaseScene;
  delete globalThis.document;
  drawBaseScene._cv = null;
  let offscreenConstructed = 0;
  globalThis.OffscreenCanvas = class extends __SwCanvas {
    constructor(w, h) {
      super(w, h, null, null);
      offscreenConstructed++;
    }
  };
  const workerCv = new __SwCanvas(520, 235, null, null);
  drawBaseScene(workerCv.getContext('2d'), 520, 235);
  const workerColdDiff = __diffBytes(
    stockData,
    workerCv.getContext('2d').getImageData(0, 0, 520, 235).data
  );
  const workerWarmCv = new __SwCanvas(520, 235, null, null);
  drawBaseScene(workerWarmCv.getContext('2d'), 520, 235);
  const workerWarmDiff = __diffBytes(
    stockData,
    workerWarmCv.getContext('2d').getImageData(0, 0, 520, 235).data
  );
  delete globalThis.OffscreenCanvas;

  drawBaseScene._cv = null;
  const fallbackCv = new __SwCanvas(520, 235, null, null);
  drawBaseScene(fallbackCv.getContext('2d'), 520, 235);
  const fallbackDiff = __diffBytes(
    stockData,
    fallbackCv.getContext('2d').getImageData(0, 0, 520, 235).data
  );
  const fallbackCachedCv = drawBaseScene._cv || null;

  globalThis.document = doc;
  drawBaseScene._cv = null;
  const fracStockCv = new __SwCanvas(525, 235, doc, null);
  drawBaseSceneStock(fracStockCv.getContext('2d'), 520.5, 235);
  const fracOptCv = new __SwCanvas(525, 235, doc, null);
  drawBaseScene(fracOptCv.getContext('2d'), 520.5, 235);
  const fractionalDiff = __diffBytes(
    fracStockCv.getContext('2d').getImageData(0, 0, 525, 235).data,
    fracOptCv.getContext('2d').getImageData(0, 0, 525, 235).data
  );
  const fractionalSkippedCache = drawBaseScene._cv === null;

  const zeroCv = new __SwCanvas(0, 0, doc, null);
  let zeroThrew = false;
  try {
    drawBaseScene(zeroCv.getContext('2d'), 0, 0);
  } catch (e) {
    zeroThrew = true;
  }
  const fnIdentityStable = fnRefBefore === drawBaseScene;

  // 4. End-to-end renderPreview() parity (both built-in chart and customPhotoImg)
  const gamma = [];
  for (let i = 0; i < 96; i++) gamma.push(Math.round(Math.pow(i / 95, 0.9) * 1023));
  globalThis.looks = [{
    name: 'CineTeal',
    matrix: [1100, -50, -26, -30, 1054, 0, -20, -60, 1104],
    gamma,
  }];
  globalThis.selectedIdx = 0;
  globalThis.customPhotoImg = null;

  function makePreviewDom(targetCanvas) {
    const els = {
      slStr: __makeDomStub({ value: '85', checked: false }),
      chkSplit: __makeDomStub({ value: '', checked: true }),
      slSplit: __makeDomStub({ value: '45', checked: false }),
      valStr: __makeDomStub(),
      valSplit: __makeDomStub(),
      prevTitle: __makeDomStub(),
      tagRight: __makeDomStub(),
      lutCanvas: targetCanvas,
      curveSvg: __makeDomStub(),
      matGrid: __makeDomStub(),
    };
    return {
      createElement: doc.createElement,
      getElementById(id) {
        if (!els[id]) els[id] = __makeDomStub();
        return els[id];
      },
      _els: els,
    };
  }

  // Stock renderPreview (true b3fcd71 main baseline)
  const prevStockCv = new __SwCanvas(520, 235, null, null);
  globalThis.document = makePreviewDom(prevStockCv);
  __renderPreviewStock();
  const prevStockBytes = prevStockCv.getContext('2d').getImageData(0, 0, 520, 235).data;

  // Cached renderPreview (cold + warm drawBaseScene + warm preview cache)
  drawBaseScene._cv = null;
  const prevOptCv = new __SwCanvas(520, 235, null, null);
  globalThis.document = makePreviewDom(prevOptCv);
  __resetPreviewCaches();
  renderPreview();
  const prevColdDiff = __diffBytes(
    prevStockBytes,
    prevOptCv.getContext('2d').getImageData(0, 0, 520, 235).data
  );
  __resetPreviewCaches();
  renderPreview();
  const prevWarmFromSceneCacheDiff = __diffBytes(
    prevStockBytes,
    prevOptCv.getContext('2d').getImageData(0, 0, 520, 235).data
  );
  renderPreview();
  const prevWarmDiff = prevWarmFromSceneCacheDiff + __diffBytes(
    prevStockBytes,
    prevOptCv.getContext('2d').getImageData(0, 0, 520, 235).data
  );

  __OUT(JSON.stringify({
    byteLength: stockData.length,
    stockHash: __fnv1aHex(stockData),
    coldHash: __fnv1aHex(coldData),
    warmHash: __fnv1aHex(warmData),
    diffStockVsCold: __diffBytes(stockData, coldData),
    diffStockVsWarm: __diffBytes(stockData, warmData),
    diffColdVsWarm: __diffBytes(coldData, warmData),
    minAlpha,
    sampleSky: pxAt(stockData, 100, 20),
    sampleSun: pxAt(stockData, Math.round(520 * 0.78), Math.round(235 * 0.36)),
    sampleHill: pxAt(stockData, 260, 175),
    sampleSphere1: pxAt(stockData, Math.round(520 * 0.23), Math.round(235 * 0.45)),
    samplePatch0: pxAt(stockData, 24, 235 - 35),
    sampleGrayRight: pxAt(stockData, 520 - 20, 235 - 13),
    coldCounts,
    warmCounts,
    resizeChecks,
    offscreenConstructed,
    workerColdDiff,
    workerWarmDiff,
    fallbackDiff,
    fallbackCachedIsNull: fallbackCachedCv === null,
    fractionalDiff,
    fractionalSkippedCache,
    fnIdentityStable,
    zeroThrew,
    prevColdDiff,
    prevWarmDiff,
  }));
})();
"""


BENCHMARK_BODY_JS = r"""
(function() {
  const ROUNDS = __BENCH_ROUNDS__;
  const ITERS_SCENE = __BENCH_ITERS_SCENE__;
  const ITERS_PREVIEW = __BENCH_ITERS_PREVIEW__;

  function drawBaseSceneNoL1359Probe(ctx, w, h) {
    if (drawBaseSceneNoL1359Probe._cv && drawBaseSceneNoL1359Probe._w === w && drawBaseSceneNoL1359Probe._h === h) {
      ctx.drawImage(drawBaseSceneNoL1359Probe._cv, 0, 0);
      return;
    }
    const oc = drawBaseSceneNoL1359Probe._cv || document.createElement('canvas');
    oc.width = w;
    oc.height = h;
    const octx = oc.getContext('2d');
    drawBaseSceneStock(octx, w, h);
    drawBaseSceneNoL1359Probe._cv = oc;
    drawBaseSceneNoL1359Probe._w = w;
    drawBaseSceneNoL1359Probe._h = h;
    ctx.drawImage(oc, 0, 0);
  }

  const gamma = [];
  for (let i = 0; i < 96; i++) gamma.push(Math.round(Math.pow(i / 95, 0.92) * 1023));
  globalThis.looks = [{
    name: 'Kodak2383',
    matrix: [1080, -40, -16, -24, 1048, 0, -12, -44, 1080],
    gamma,
  }];
  globalThis.selectedIdx = 0;
  globalThis.customPhotoImg = null;

  const photoCv = new __SwCanvas(640, 360, null, null);
  for (let i = 0; i < photoCv._buf.length; i += 4) {
    photoCv._buf[i] = (i * 17) & 255;
    photoCv._buf[i + 1] = (i * 31) & 255;
    photoCv._buf[i + 2] = (i * 47) & 255;
    photoCv._buf[i + 3] = 255;
  }

  const dstCv = new __SwCanvas(520, 235, null, null);
  const dstCtx = dstCv.getContext('2d');
  const dstCv521 = new __SwCanvas(521, 235, null, null);
  const dstCtx521 = dstCv521.getContext('2d');

  const els = {
    slStr: __makeDomStub({ value: '80', checked: false }),
    chkSplit: __makeDomStub({ value: '', checked: true }),
    slSplit: __makeDomStub({ value: '50', checked: false }),
    valStr: __makeDomStub(),
    valSplit: __makeDomStub(),
    prevTitle: __makeDomStub(),
    tagRight: __makeDomStub(),
    lutCanvas: dstCv,
    curveSvg: __makeDomStub(),
    matGrid: __makeDomStub(),
  };
  globalThis.document = {
    createElement(tag) {
      if (String(tag).toLowerCase() === 'canvas') return new __SwCanvas(300, 150, globalThis.document, null);
      return __makeDomStub();
    },
    getElementById(id) {
      if (!els[id]) els[id] = __makeDomStub();
      return els[id];
    },
  };

  const savedOptDraw = drawBaseScene;

  // Warm up JIT for all paths
  drawBaseScene._cv = null;
  drawBaseSceneNoL1359Probe._cv = null;
  for (let i = 0; i < 4; i++) {
    drawBaseSceneStock(dstCtx, 520, 235);
    savedOptDraw(dstCtx, 520, 235);
    drawBaseSceneNoL1359Probe(dstCtx, 520, 235);
    renderPreview();
  }

  function measureInterleaved(iters, baseFn, optFn) {
    const baseSamples = [];
    const optSamples = [];
    for (let r = 0; r < ROUNDS; r++) {
      if ((r & 1) === 0) {
        const t0 = __NOW();
        for (let i = 0; i < iters; i++) baseFn(i);
        const t1 = __NOW();
        const t2 = __NOW();
        for (let i = 0; i < iters; i++) optFn(i);
        const t3 = __NOW();
        baseSamples.push(((t1 - t0) * 1000) / iters);
        optSamples.push(((t3 - t2) * 1000) / iters);
      } else {
        const t0 = __NOW();
        for (let i = 0; i < iters; i++) optFn(i);
        const t1 = __NOW();
        const t2 = __NOW();
        for (let i = 0; i < iters; i++) baseFn(i);
        const t3 = __NOW();
        optSamples.push(((t1 - t0) * 1000) / iters);
        baseSamples.push(((t3 - t2) * 1000) / iters);
      }
    }
    return { base: baseSamples, opt: optSamples };
  }

  const results = {};

  // 1. Warm drawBaseScene(ctx, 520, 235) (shipped L1358-1360 untouched)
  savedOptDraw._cv = null;
  savedOptDraw(dstCtx, 520, 235);
  results.warm_scene_520x235 = measureInterleaved(
    ITERS_SCENE,
    () => drawBaseSceneStock(dstCtx, 520, 235),
    () => savedOptDraw(dstCtx, 520, 235)
  );

  // 2. Comparison probe: warm drawBaseScene without L1359-1360 stub gradient
  drawBaseSceneNoL1359Probe._cv = null;
  drawBaseSceneNoL1359Probe(dstCtx, 520, 235);
  results.warm_scene_no_L1359_probe = measureInterleaved(
    ITERS_SCENE,
    () => drawBaseSceneStock(dstCtx, 520, 235),
    () => drawBaseSceneNoL1359Probe(dstCtx, 520, 235)
  );

  // 3. Full renderPreview() with built-in ColorChecker & skin-tone scene (50% A/B split)
  savedOptDraw._cv = null;
  savedOptDraw(dstCtx, 520, 235);
  globalThis.customPhotoImg = null;
  results.renderPreview_builtin_520x235 = measureInterleaved(
    ITERS_PREVIEW,
    () => { __resetPreviewCaches(); drawBaseScene = drawBaseSceneStock; renderPreview(); },
    () => { __resetPreviewCaches(); drawBaseScene = savedOptDraw; renderPreview(); }
  );
  drawBaseScene = savedOptDraw;

  // 4. Bad-condition #1: forced cold miss (_cv = null before every single call)
  results.bad_forced_cold_miss = measureInterleaved(
    Math.max(2, ITERS_PREVIEW),
    () => drawBaseSceneStock(dstCtx, 520, 235),
    () => { savedOptDraw._cv = null; savedOptDraw(dstCtx, 520, 235); }
  );

  // 5. Bad-condition #2: alternating (520, 235) <-> (521, 235) resize storm (100% miss + resize)
  savedOptDraw._cv = null;
  savedOptDraw(dstCtx, 520, 235);
  results.bad_alternating_resize = measureInterleaved(
    Math.max(2, ITERS_PREVIEW),
    (i) => ((i & 1) === 0 ? drawBaseSceneStock(dstCtx, 520, 235) : drawBaseSceneStock(dstCtx521, 521, 235)),
    (i) => ((i & 1) === 0 ? savedOptDraw(dstCtx, 520, 235) : savedOptDraw(dstCtx521, 521, 235))
  );

  // 6. Honest ~1.0x case: renderPreview() when customPhotoImg is active (drawBaseScene bypassed)
  globalThis.customPhotoImg = photoCv;
  results.honest_customPhotoImg = measureInterleaved(
    ITERS_PREVIEW,
    () => { __resetPreviewCaches(); drawBaseScene = drawBaseSceneStock; renderPreview(); },
    () => { __resetPreviewCaches(); drawBaseScene = savedOptDraw; renderPreview(); }
  );
  globalThis.customPhotoImg = null;
  __resetPreviewCaches();
  drawBaseScene = savedOptDraw;

  __OUT(JSON.stringify(results));
})();
"""


def build_webkit_html(lut_preview_span_js: str) -> str:
    return f"""<!doctype html>
<html>
<body>
  <canvas id="cStock" width="520" height="235"></canvas>
  <canvas id="cCold" width="520" height="235"></canvas>
  <canvas id="cWarm" width="520" height="235"></canvas>
  <canvas id="lutCanvas" width="520" height="235"></canvas>
  <input id="slStr" value="85" />
  <input id="chkSplit" type="checkbox" checked />
  <input id="slSplit" value="50" />
  <b id="valStr"></b>
  <b id="valSplit"></b>
  <div id="prevTitle"></div>
  <div id="tagRight"></div>
  <svg id="curveSvg"></svg>
  <div id="matGrid"></div>
  <script>
  {STOCK_DRAW_BASE_SCENE_JS}
  {lut_preview_span_js}

  function __resetPreviewCaches() {{
    if (typeof lutPreviewCache !== 'undefined' && lutPreviewCache) {{
      lutPreviewCache.offCanvas = null;
      lutPreviewCache.offCtx = null;
      lutPreviewCache.photoImg = null;
      lutPreviewCache.photoSrc = '';
      lutPreviewCache.photoW = 0;
      lutPreviewCache.photoH = 0;
      lutPreviewCache.w = 0;
      lutPreviewCache.h = 0;
      lutPreviewCache.baseImgData = null;
      lutPreviewCache.baseRgba = null;
      lutPreviewCache.base32 = null;
      lutPreviewCache.fullBaseVer = -1;
      lutPreviewCache.lk = null;
      lutPreviewCache.matrixKey = '';
      lutPreviewCache.gammaKey = '';
      lutPreviewCache.gradedFullVer = -1;
      lutPreviewCache.gradedStr = -1;
      lutPreviewCache.gradedImgData = null;
      lutPreviewCache.gradedRgba = null;
      lutPreviewCache.graded32 = null;
      lutPreviewCache.compImgData = null;
      lutPreviewCache.comp32 = null;
      lutPreviewCache.compBaseVer = -1;
      lutPreviewCache.compGradedVer = -1;
      lutPreviewCache.compSplitX = -1;
      lutPreviewCache.domLk = null;
      lutPreviewCache.domMatrixKey = '';
      lutPreviewCache.domGammaKey = '';
    }}
    if (typeof basePixels !== 'undefined') {{
      basePixels = null;
    }}
    if (typeof basePixelsSrc !== 'undefined') {{
      basePixelsSrc = null;
    }}
  }}

  function drawBaseSceneNoL1359Probe(ctx, w, h) {{
    if (drawBaseSceneNoL1359Probe._cv && drawBaseSceneNoL1359Probe._w === w && drawBaseSceneNoL1359Probe._h === h) {{
      ctx.drawImage(drawBaseSceneNoL1359Probe._cv, 0, 0);
      return;
    }}
    const oc = drawBaseSceneNoL1359Probe._cv || document.createElement('canvas');
    oc.width = w;
    oc.height = h;
    const octx = oc.getContext('2d');
    drawBaseSceneStock(octx, w, h);
    drawBaseSceneNoL1359Probe._cv = oc;
    drawBaseSceneNoL1359Probe._w = w;
    drawBaseSceneNoL1359Probe._h = h;
    ctx.drawImage(oc, 0, 0);
  }}

  function __diffArr(a, b) {{
    if (a.length !== b.length) return Math.max(a.length, b.length);
    let d = 0;
    for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) d++;
    return d;
  }}

  function __fnv1a(u8) {{
    let h = 0x811c9dc5;
    for (let i = 0; i < u8.length; i++) {{
      h ^= u8[i];
      h = Math.imul(h, 0x01000193) >>> 0;
    }}
    return ('00000000' + (h >>> 0).toString(16)).slice(-8);
  }}

  const __gamma = [];
  for (let i = 0; i < 96; i++) __gamma.push(Math.round(Math.pow(i / 95, 0.92) * 1023));
  var looks = [{{
    name: 'Kodak2383',
    matrix: [1080, -40, -16, -24, 1048, 0, -12, -44, 1080],
    gamma: __gamma,
  }}];
  var selectedIdx = 0;
  var customPhotoImg = null;
  const __photoCanvas = document.createElement('canvas');
  __photoCanvas.width = 640;
  __photoCanvas.height = 360;
  (function() {{
    const pctx = __photoCanvas.getContext('2d');
    const g = pctx.createLinearGradient(0, 0, 640, 360);
    g.addColorStop(0, '#234567');
    g.addColorStop(1, '#dcba98');
    pctx.fillStyle = g;
    pctx.fillRect(0, 0, 640, 360);
  }})();

  window.runWebKitVerify = function() {{
    const xStock = document.getElementById('cStock').getContext('2d');
    const xCold = document.getElementById('cCold').getContext('2d');
    const xWarm = document.getElementById('cWarm').getContext('2d');

    drawBaseSceneStock(xStock, 520, 235);
    const dStock = xStock.getImageData(0, 0, 520, 235).data;

    drawBaseScene._cv = null;
    drawBaseScene(xCold, 520, 235);
    const dCold = xCold.getImageData(0, 0, 520, 235).data;
    const firstCv = drawBaseScene._cv;

    xWarm.fillStyle = '#ff00ff';
    xWarm.fillRect(0, 0, 520, 235);
    drawBaseScene(xWarm, 520, 235);
    const dWarm = xWarm.getImageData(0, 0, 520, 235).data;

    let minAlpha = 255;
    for (let i = 3; i < dStock.length; i += 4) if (dStock[i] < minAlpha) minAlpha = dStock[i];

    const resizeDiffs = [];
    for (const [rw, rh] of [[640, 360], [320, 180], [520, 235]]) {{
      const r1 = document.createElement('canvas'); r1.width = rw; r1.height = rh;
      const r2 = document.createElement('canvas'); r2.width = rw; r2.height = rh;
      const r3 = document.createElement('canvas'); r3.width = rw; r3.height = rh;
      drawBaseSceneStock(r1.getContext('2d'), rw, rh);
      drawBaseScene(r2.getContext('2d'), rw, rh);
      drawBaseScene(r3.getContext('2d'), rw, rh);
      const b1 = r1.getContext('2d').getImageData(0, 0, rw, rh).data;
      const b2 = r2.getContext('2d').getImageData(0, 0, rw, rh).data;
      const b3 = r3.getContext('2d').getImageData(0, 0, rw, rh).data;
      resizeDiffs.push({{
        w: rw,
        h: rh,
        bytes: b1.length,
        diffCold: __diffArr(b1, b2),
        diffWarm: __diffArr(b1, b3),
        sameOffscreenNode: drawBaseScene._cv === firstCv,
      }});
    }}

    // End-to-end renderPreview() check in real WebKit <canvas> against true stock main baseline
    customPhotoImg = null;
    __renderPreviewStock();
    const lutCtx = document.getElementById('lutCanvas').getContext('2d');
    const prevStock = lutCtx.getImageData(0, 0, 520, 235).data;

    drawBaseScene._cv = null;
    __resetPreviewCaches();
    renderPreview();
    const prevCold = lutCtx.getImageData(0, 0, 520, 235).data;
    __resetPreviewCaches();
    renderPreview();
    const prevWarmScene = lutCtx.getImageData(0, 0, 520, 235).data;
    renderPreview();
    const prevWarm = lutCtx.getImageData(0, 0, 520, 235).data;

    return JSON.stringify({{
      byteLength: dStock.length,
      stockHash: __fnv1a(dStock),
      coldHash: __fnv1a(dCold),
      warmHash: __fnv1a(dWarm),
      diffStockVsCold: __diffArr(dStock, dCold),
      diffStockVsWarm: __diffArr(dStock, dWarm),
      diffColdVsWarm: __diffArr(dCold, dWarm),
      minAlpha,
      resizeDiffs,
      prevColdDiff: __diffArr(prevStock, prevCold),
      prevWarmDiff: __diffArr(prevStock, prevWarmScene) + __diffArr(prevStock, prevWarm),
    }});
  }};

  const __savedOpt = drawBaseScene;
  const __altCv = document.createElement('canvas');
  __altCv.width = 521;
  __altCv.height = 235;
  const __altCtx = __altCv.getContext('2d');
  const __cgCv = document.createElement('canvas');
  __cgCv.width = 520;
  __cgCv.height = 235;
  const __cgCtx = __cgCv.getContext('2d', {{ willReadFrequently: true }});

  window.runWebKitBenchStep = function(workload, variant, iters) {{
    const cv = document.getElementById('lutCanvas');
    const ctx = cv.getContext('2d');
    if (workload === 'cg_warm_scene_520x235') {{
      if (variant === 'base') {{
        for (let i = 0; i < iters; i++) {{
          drawBaseSceneStock(__cgCtx, 520, 235);
          __cgCtx.getImageData(0, 0, 1, 1);
        }}
      }} else {{
        if (!__savedOpt._cv || __savedOpt._w !== 520 || __savedOpt._h !== 235) __savedOpt(__cgCtx, 520, 235);
        for (let i = 0; i < iters; i++) {{
          __savedOpt(__cgCtx, 520, 235);
          __cgCtx.getImageData(0, 0, 1, 1);
        }}
      }}
      return 'ok';
    }}
    if (workload === 'cg_warm_no_L1359_probe') {{
      if (variant === 'base') {{
        for (let i = 0; i < iters; i++) {{
          drawBaseSceneStock(__cgCtx, 520, 235);
          __cgCtx.getImageData(0, 0, 1, 1);
        }}
      }} else {{
        if (!drawBaseSceneNoL1359Probe._cv) drawBaseSceneNoL1359Probe(__cgCtx, 520, 235);
        for (let i = 0; i < iters; i++) {{
          drawBaseSceneNoL1359Probe(__cgCtx, 520, 235);
          __cgCtx.getImageData(0, 0, 1, 1);
        }}
      }}
      return 'ok';
    }}
    if (workload === 'cg_scene_plus_readback_488k') {{
      if (variant === 'base') {{
        for (let i = 0; i < iters; i++) {{
          drawBaseSceneStock(__cgCtx, 520, 235);
          __cgCtx.getImageData(0, 0, 520, 235);
        }}
      }} else {{
        if (!__savedOpt._cv || __savedOpt._w !== 520 || __savedOpt._h !== 235) __savedOpt(__cgCtx, 520, 235);
        for (let i = 0; i < iters; i++) {{
          __savedOpt(__cgCtx, 520, 235);
          __cgCtx.getImageData(0, 0, 520, 235);
        }}
      }}
      return 'ok';
    }}
    if (workload === 'gpu_warm_scene_batch_520x235') {{
      if (variant === 'base') {{
        for (let i = 0; i < iters; i++) drawBaseSceneStock(ctx, 520, 235);
        ctx.getImageData(0, 0, 1, 1);
      }} else {{
        if (!__savedOpt._cv || __savedOpt._w !== 520 || __savedOpt._h !== 235) __savedOpt(ctx, 520, 235);
        for (let i = 0; i < iters; i++) __savedOpt(ctx, 520, 235);
        ctx.getImageData(0, 0, 1, 1);
      }}
      return 'ok';
    }}
    if (workload === 'gpu_scene_plus_readback_488k') {{
      if (variant === 'base') {{
        for (let i = 0; i < iters; i++) {{
          drawBaseSceneStock(ctx, 520, 235);
          ctx.getImageData(0, 0, 520, 235);
        }}
      }} else {{
        if (!__savedOpt._cv || __savedOpt._w !== 520 || __savedOpt._h !== 235) __savedOpt(ctx, 520, 235);
        for (let i = 0; i < iters; i++) {{
          __savedOpt(ctx, 520, 235);
          ctx.getImageData(0, 0, 520, 235);
        }}
      }}
      return 'ok';
    }}
    if (workload === 'renderPreview_builtin_520x235') {{
      customPhotoImg = null;
      drawBaseScene = (variant === 'base') ? drawBaseSceneStock : __savedOpt;
      if (variant === 'opt' && (!__savedOpt._cv || __savedOpt._w !== 520 || __savedOpt._h !== 235)) {{
        __savedOpt(ctx, 520, 235);
      }}
      for (let i = 0; i < iters; i++) {{
        __resetPreviewCaches();
        renderPreview();
      }}
      drawBaseScene = __savedOpt;
      return 'ok';
    }}
    if (workload === 'bad_forced_cold_miss') {{
      if (variant === 'base') {{
        for (let i = 0; i < iters; i++) {{
          drawBaseSceneStock(ctx, 520, 235);
          ctx.getImageData(0, 0, 1, 1);
        }}
      }} else {{
        for (let i = 0; i < iters; i++) {{
          __savedOpt._cv = null;
          __savedOpt(ctx, 520, 235);
          ctx.getImageData(0, 0, 1, 1);
        }}
      }}
      return 'ok';
    }}
    if (workload === 'bad_alternating_resize') {{
      if (variant === 'base') {{
        for (let i = 0; i < iters; i++) {{
          if ((i & 1) === 0) {{ drawBaseSceneStock(ctx, 520, 235); ctx.getImageData(0, 0, 1, 1); }}
          else {{ drawBaseSceneStock(__altCtx, 521, 235); __altCtx.getImageData(0, 0, 1, 1); }}
        }}
      }} else {{
        for (let i = 0; i < iters; i++) {{
          if ((i & 1) === 0) {{ __savedOpt(ctx, 520, 235); ctx.getImageData(0, 0, 1, 1); }}
          else {{ __savedOpt(__altCtx, 521, 235); __altCtx.getImageData(0, 0, 1, 1); }}
        }}
      }}
      return 'ok';
    }}
    if (workload === 'honest_customPhotoImg') {{
      customPhotoImg = __photoCanvas;
      drawBaseScene = (variant === 'base') ? drawBaseSceneStock : __savedOpt;
      for (let i = 0; i < iters; i++) {{
        __resetPreviewCaches();
        renderPreview();
      }}
      customPhotoImg = null;
      __resetPreviewCaches();
      drawBaseScene = __savedOpt;
      return 'ok';
    }}
    throw new Error('Unknown workload ' + workload);
  }};

  window.__WK_READY = true;
  </script>
</body>
</html>
"""


WEBKIT_BENCH_OBJC_SRC = r"""
#import <Foundation/Foundation.h>
#import <AppKit/AppKit.h>
#import <WebKit/WebKit.h>
#include <mach/mach_time.h>

static double nowUs(void) {
    static mach_timebase_info_data_t info = {0, 0};
    if (info.denom == 0) mach_timebase_info(&info);
    uint64_t t = mach_absolute_time();
    return ((double)t * (double)info.numer / (double)info.denom) / 1000.0;
}

static NSString *evalSync(WKWebView *wv, NSString *js) {
    __block NSString *out = nil;
    __block BOOL pending = YES;
    [wv evaluateJavaScript:js completionHandler:^(id res, NSError *err) {
        if (err) {
            fprintf(stderr, "JS err: %s\n", [[err localizedDescription] UTF8String]);
        } else if (res) {
            out = [NSString stringWithFormat:@"%@", res];
        }
        pending = NO;
    }];
    while (pending) {
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.0004]];
    }
    return out;
}

int main(int argc, const char * argv[]) {
    @autoreleasepool {
        if (argc < 3) return 2;
        NSString *htmlPath = [NSString stringWithUTF8String:argv[1]];
        int rounds = atoi(argv[2]);
        NSString *html = [NSString stringWithContentsOfFile:htmlPath
                                                   encoding:NSUTF8StringEncoding
                                                      error:nil];
        if (!html) return 2;

        [NSApplication sharedApplication];
        WKWebView *wv = [[WKWebView alloc] initWithFrame:NSMakeRect(0, 0, 520, 235)
                                           configuration:[[WKWebViewConfiguration alloc] init]];
        [wv loadHTMLString:html baseURL:nil];

        NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:8.0];
        BOOL ready = NO;
        while (!ready && [[NSDate date] compare:deadline] == NSOrderedAscending) {
            [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                     beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
            if (!wv.isLoading) {
                NSString *r = evalSync(wv, @"window.__WK_READY === true ? '1' : '0'");
                if ([r isEqualToString:@"1"]) ready = YES;
            }
        }
        if (!ready) return 3;

        NSArray<NSArray *> *specs = @[
            @[@"cg_warm_scene_520x235", @120],
            @[@"cg_warm_no_L1359_probe", @120],
            @[@"cg_scene_plus_readback_488k", @80],
            @[@"gpu_warm_scene_batch_520x235", @250],
            @[@"gpu_scene_plus_readback_488k", @60],
            @[@"renderPreview_builtin_520x235", @20],
            @[@"bad_forced_cold_miss", @40],
            @[@"bad_alternating_resize", @40],
            @[@"honest_customPhotoImg", @20],
        ];

        for (NSArray *sp in specs) {
            NSString *name = sp[0];
            evalSync(wv, [NSString stringWithFormat:@"window.runWebKitBenchStep('%@', 'base', 3)", name]);
            evalSync(wv, [NSString stringWithFormat:@"window.runWebKitBenchStep('%@', 'opt', 3)", name]);
        }

        NSMutableDictionary *all = [NSMutableDictionary dictionary];
        for (NSArray *sp in specs) {
            NSString *name = sp[0];
            int iters = [sp[1] intValue];
            NSMutableArray *baseArr = [NSMutableArray arrayWithCapacity:rounds];
            NSMutableArray *optArr = [NSMutableArray arrayWithCapacity:rounds];
            NSString *jsBase = [NSString stringWithFormat:@"window.runWebKitBenchStep('%@', 'base', %d)", name, iters];
            NSString *jsOpt = [NSString stringWithFormat:@"window.runWebKitBenchStep('%@', 'opt', %d)", name, iters];

            for (int r = 0; r < rounds; r++) {
                if ((r & 1) == 0) {
                    double t0 = nowUs();
                    evalSync(wv, jsBase);
                    double t1 = nowUs();
                    double t2 = nowUs();
                    evalSync(wv, jsOpt);
                    double t3 = nowUs();
                    [baseArr addObject:@((t1 - t0) / iters)];
                    [optArr addObject:@((t3 - t2) / iters)];
                } else {
                    double t0 = nowUs();
                    evalSync(wv, jsOpt);
                    double t1 = nowUs();
                    double t2 = nowUs();
                    evalSync(wv, jsBase);
                    double t3 = nowUs();
                    [optArr addObject:@((t1 - t0) / iters)];
                    [baseArr addObject:@((t3 - t2) / iters)];
                }
            }
            all[name] = @{@"base": baseArr, @"opt": optArr};
        }

        NSData *json = [NSJSONSerialization dataWithJSONObject:all options:0 error:nil];
        printf("%s\n", [[[NSString alloc] initWithData:json encoding:NSUTF8StringEncoding] UTF8String]);
        return 0;
    }
}
"""


class BaseSceneOffscreenCacheTests(unittest.TestCase):
    node_bin: str | None = None
    jsc_bin: str | None = None
    wk_tmpdir: tempfile.TemporaryDirectory[str] | None = None
    wk_bin: str | None = None

    @classmethod
    def setUpClass(cls) -> None:
        cls.node_bin = shutil.which("node")
        cls.jsc_bin = (
            str(MACOS_JSC)
            if MACOS_JSC.is_file() and os.access(MACOS_JSC, os.X_OK)
            else shutil.which("jsc")
        )
        cls.wk_tmpdir = tempfile.TemporaryDirectory(prefix="abaycine_wk_")
        cls.wk_bin = compile_webkit_runner(cls.wk_tmpdir.name)

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.wk_tmpdir is not None:
            cls.wk_tmpdir.cleanup()
            cls.wk_tmpdir = None

    def test_static_cache_contract_and_untouched_boundary_lines(self) -> None:
        script = extract_script()
        fn_src = extract_js_function(script, "drawBaseScene")
        lines = fn_src.splitlines()
        self.assertEqual(lines[0].strip(), "function drawBaseScene(ctx, w, h) {")
        self.assertEqual(lines[1].strip(), "// Sky gradient + sun glow")
        self.assertEqual(
            lines[2].strip(),
            "const sky = ctx.createLinearGradient(0, 0, 0, h * 0.62);",
        )
        self.assertEqual(lines[3].strip(), "sky.addColorStop(0, '#1f64a8');")
        self.assertEqual(lines[-5].strip(), "gr.addColorStop(0, '#0a0a0a');")
        self.assertEqual(lines[-4].strip(), "gr.addColorStop(1, '#f5f5f5');")
        self.assertEqual(lines[-3].strip(), "ctx.fillStyle = gr;")
        self.assertEqual(lines[-2].strip(), "ctx.fillRect(16, h - 18, w - 32, 10);")
        self.assertEqual(lines[-1].strip(), "}")
        self.assertIn("drawBaseScene._cv", fn_src)
        self.assertIn("drawBaseScene._w", fn_src)
        self.assertIn("drawBaseScene._h", fn_src)
        self.assertIn("ctx.drawImage(drawBaseScene._cv, 0, 0);", fn_src)

    def _assert_software_verification(self, data: dict) -> None:
        # 520 * 235 * 4 = 488,800 RGBA bytes with 0-byte diff
        self.assertEqual(data["byteLength"], 520 * 235 * 4)
        self.assertEqual(data["byteLength"], 488800)
        self.assertEqual(data["diffStockVsCold"], 0)
        self.assertEqual(data["diffStockVsWarm"], 0)
        self.assertEqual(data["diffColdVsWarm"], 0)
        self.assertEqual(data["stockHash"], data["coldHash"])
        self.assertEqual(data["stockHash"], data["warmHash"])
        self.assertEqual(data["minAlpha"], 255)

        # Scene anatomy sanity (sky blue, bright sun, green hill, skin sphere, ColorChecker patch, light gray)
        self.assertGreater(data["sampleSky"][2], data["sampleSky"][0])
        self.assertGreater(data["sampleSun"][0], 240)
        self.assertGreater(data["sampleHill"][1], data["sampleHill"][0])
        self.assertEqual(data["samplePatch0"][:3], [0x73, 0x52, 0x44])
        self.assertGreater(data["sampleGrayRight"][0], 235)

        # Exact cold call operation counts (identical to stock + 1 drawImage blit)
        cold_total = data["coldCounts"]["total"]
        self.assertEqual(cold_total["createLinearGradient"], 3)
        self.assertEqual(cold_total["createRadialGradient"], 4)
        self.assertEqual(cold_total["addColorStop"], 19)
        self.assertEqual(cold_total["beginPath"], 4)
        self.assertEqual(cold_total["moveTo"], 1)
        self.assertEqual(cold_total["quadraticCurveTo"], 2)
        self.assertEqual(cold_total["lineTo"], 2)
        self.assertEqual(cold_total["closePath"], 1)
        self.assertEqual(cold_total["arc"], 3)
        self.assertEqual(cold_total["fill"], 4)
        self.assertEqual(cold_total["fillRect"], 21)
        self.assertEqual(cold_total["drawImage"], 1)
        self.assertEqual(data["coldCounts"]["createdCanvasCount"], 1)

        # Warm call operation counts: 0 offscreen ops, 0 hill/arc/patch/radial ops on target, 1 drawImage
        warm_off = data["warmCounts"]["offscreen"]
        self.assertIsNotNone(warm_off)
        for op in (
            "addColorStop",
            "createLinearGradient",
            "createRadialGradient",
            "beginPath",
            "moveTo",
            "quadraticCurveTo",
            "lineTo",
            "closePath",
            "arc",
            "fill",
            "fillRect",
        ):
            self.assertEqual(warm_off[op], 0, f"Expected 0 offscreen {op} on warm call")

        warm_target = data["warmCounts"]["target"]
        for op in (
            "createRadialGradient",
            "beginPath",
            "moveTo",
            "quadraticCurveTo",
            "lineTo",
            "closePath",
            "arc",
            "fill",
            "fillRect",
        ):
            self.assertEqual(warm_target[op], 0, f"Expected 0 target {op} on warm call")
        self.assertEqual(warm_target["drawImage"], 1)
        # Only untouched L1359-1360 stub runs before L1361 warm short-circuit
        self.assertEqual(warm_target["createLinearGradient"], 1)
        self.assertEqual(warm_target["addColorStop"], 1)
        self.assertEqual(data["warmCounts"]["createdCanvasCount"], 1)

        # Automatic cache rebuild on (w, h) resize without allocating extra <canvas> nodes
        self.assertEqual(len(data["resizeChecks"]), 3)
        for rc in data["resizeChecks"]:
            self.assertEqual(rc["bytes"], rc["w"] * rc["h"] * 4)
            self.assertEqual(rc["diffCold"], 0)
            self.assertEqual(rc["diffWarm"], 0)
            self.assertEqual(rc["cachedW"], rc["w"])
            self.assertEqual(rc["cachedH"], rc["h"])
            self.assertTrue(rc["sameOffscreenNode"])
            self.assertEqual(rc["createdCanvasCount"], 1)

        # Fallback & end-to-end renderPreview() checks
        self.assertEqual(data["offscreenConstructed"], 1)
        self.assertEqual(data["workerColdDiff"], 0)
        self.assertEqual(data["workerWarmDiff"], 0)
        self.assertEqual(data["fallbackDiff"], 0)
        self.assertTrue(data["fallbackCachedIsNull"])
        self.assertEqual(data["fractionalDiff"], 0)
        self.assertTrue(data["fractionalSkippedCache"])
        self.assertTrue(data["fnIdentityStable"])
        self.assertFalse(data["zeroThrew"])
        self.assertEqual(data["prevColdDiff"], 0)
        self.assertEqual(data["prevWarmDiff"], 0)

    def test_node_v8_rgba_parity_cache_rebuild_and_op_counts(self) -> None:
        if not self.node_bin:
            self.skipTest("node runtime unavailable")
        res = run_js_engine(self.node_bin, build_js_bundle(VERIFICATION_BODY_JS))
        self._assert_software_verification(res)

    def test_webkit_jsc_rgba_parity_cache_rebuild_and_op_counts(self) -> None:
        if not self.jsc_bin:
            self.skipTest("macOS WebKit jsc unavailable")
        res = run_js_engine(self.jsc_bin, build_js_bundle(VERIFICATION_BODY_JS))
        self._assert_software_verification(res)

    def test_native_macos_webkit_coregraphics_canvas_parity(self) -> None:
        if not self.wk_bin or self.wk_tmpdir is None:
            self.skipTest("Native macOS WKWebView / CoreGraphics unavailable in headless env")
        script = extract_script()
        html = build_webkit_html(extract_lut_preview_span(script))
        html_path = Path(self.wk_tmpdir.name) / "verify.html"
        html_path.write_text(html, encoding="utf-8")
        proc = subprocess.run(
            [self.wk_bin, str(html_path), "window.runWebKitVerify()"],
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(data["byteLength"], 488800)
        self.assertEqual(data["diffStockVsCold"], 0)
        self.assertEqual(data["diffStockVsWarm"], 0)
        self.assertEqual(data["diffColdVsWarm"], 0)
        self.assertEqual(data["stockHash"], data["coldHash"])
        self.assertEqual(data["stockHash"], data["warmHash"])
        self.assertEqual(data["minAlpha"], 255)
        for rc in data["resizeDiffs"]:
            self.assertEqual(rc["bytes"], rc["w"] * rc["h"] * 4)
            self.assertEqual(rc["diffCold"], 0)
            self.assertEqual(rc["diffWarm"], 0)
            self.assertTrue(rc["sameOffscreenNode"])
        self.assertEqual(data["prevColdDiff"], 0)
        self.assertEqual(data["prevWarmDiff"], 0)

    def test_interleaved_15_round_benchmark_smoke(self) -> None:
        if not self.node_bin:
            self.skipTest("node runtime unavailable")
        bench_js = (
            BENCHMARK_BODY_JS.replace("__BENCH_ROUNDS__", "15")
            .replace("__BENCH_ITERS_SCENE__", "6")
            .replace("__BENCH_ITERS_PREVIEW__", "4")
        )
        raw = run_js_engine(self.node_bin, build_js_bundle(bench_js))
        for key in (
            "warm_scene_520x235",
            "warm_scene_no_L1359_probe",
            "renderPreview_builtin_520x235",
            "bad_forced_cold_miss",
            "bad_alternating_resize",
            "honest_customPhotoImg",
        ):
            self.assertIn(key, raw)
            self.assertEqual(len(raw[key]["base"]), 15)
            self.assertEqual(len(raw[key]["opt"]), 15)
        warm_base = _compute_stats(raw["warm_scene_520x235"]["base"])["median"]
        warm_opt = _compute_stats(raw["warm_scene_520x235"]["opt"])["median"]
        self.assertGreater(warm_base / max(warm_opt, 1e-9), 5.0)


def run_full_benchmarks(rounds: int = 19) -> None:
    bench_js = (
        BENCHMARK_BODY_JS.replace("__BENCH_ROUNDS__", str(rounds))
        .replace("__BENCH_ITERS_SCENE__", "24")
        .replace("__BENCH_ITERS_PREVIEW__", "12")
    )
    bundle = build_js_bundle(bench_js)

    engines: list[tuple[str, str]] = []
    node_bin = shutil.which("node")
    if node_bin:
        ver = subprocess.check_output([node_bin, "-v"], text=True).strip()
        engines.append((f"Node V8 ({ver})", node_bin))
    if MACOS_JSC.is_file() and os.access(MACOS_JSC, os.X_OK):
        engines.append(("macOS WebKit JavaScriptCore (jsc)", str(MACOS_JSC)))

    for label, bin_path in engines:
        raw = run_js_engine(bin_path, bundle)
        print(f"\n### {label} — {rounds} Interleaved Rounds")
        print(
            "| Workload | Baseline median (IQR; min..max) | Optimized median (IQR; min..max) | Speedup |"
        )
        print("|---|---:|---:|---:|")
        for name, pair in raw.items():
            bs = _compute_stats(pair["base"])
            os_ = _compute_stats(pair["opt"])
            sp = bs["median"] / os_["median"] if os_["median"] > 0 else 0.0
            print(
                f"| `{name}` | "
                f"{bs['median']:.2f} us (IQR {bs['iqr']:.2f}; {bs['min']:.2f}..{bs['max']:.2f}) | "
                f"{os_['median']:.2f} us (IQR {os_['iqr']:.2f}; {os_['min']:.2f}..{os_['max']:.2f}) | "
                f"**{sp:.2f}x** |"
            )

    if sys.platform == "darwin" and WEBKIT_FRAMEWORK.exists() and shutil.which("clang"):
        with tempfile.TemporaryDirectory(prefix="abaycine_wk_bench_") as td:
            src_path = Path(td) / "wk_bench.m"
            bin_path = Path(td) / "wk_bench"
            src_path.write_text(WEBKIT_BENCH_OBJC_SRC, encoding="utf-8")
            comp = subprocess.run(
                [
                    "clang",
                    "-O2",
                    "-fobjc-arc",
                    "-framework",
                    "Foundation",
                    "-framework",
                    "AppKit",
                    "-framework",
                    "WebKit",
                    str(src_path),
                    "-o",
                    str(bin_path),
                ],
                capture_output=True,
                text=True,
                timeout=20,
            )
            if comp.returncode == 0:
                script = extract_script()
                html_path = Path(td) / "bench.html"
                html_path.write_text(
                    build_webkit_html(extract_lut_preview_span(script)),
                    encoding="utf-8",
                )
                run = subprocess.run(
                    [str(bin_path), str(html_path), str(rounds)],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                if run.returncode == 0 and run.stdout.strip():
                    wk_raw = json.loads(run.stdout.strip().splitlines()[-1])
                    print(
                        f"\n### Native macOS WebKit / CoreGraphics (`WKWebView` `<canvas>`) — {rounds} Interleaved Rounds"
                    )
                    print(
                        "| Workload | Baseline median (IQR; min..max) | Optimized median (IQR; min..max) | Speedup |"
                    )
                    print("|---|---:|---:|---:|")
                    order = [
                        "cg_warm_scene_520x235",
                        "cg_warm_no_L1359_probe",
                        "cg_scene_plus_readback_488k",
                        "gpu_warm_scene_batch_520x235",
                        "gpu_scene_plus_readback_488k",
                        "renderPreview_builtin_520x235",
                        "bad_forced_cold_miss",
                        "bad_alternating_resize",
                        "honest_customPhotoImg",
                    ]
                    for name in order:
                        pair = wk_raw[name]
                        bs = _compute_stats(pair["base"])
                        os_ = _compute_stats(pair["opt"])
                        sp = bs["median"] / os_["median"] if os_["median"] > 0 else 0.0
                        print(
                            f"| `{name}` | "
                            f"{bs['median']:.2f} us (IQR {bs['iqr']:.2f}; {bs['min']:.2f}..{bs['max']:.2f}) | "
                            f"{os_['median']:.2f} us (IQR {os_['iqr']:.2f}; {os_['min']:.2f}..{os_['max']:.2f}) | "
                            f"**{sp:.2f}x** |"
                        )


if __name__ == "__main__":
    if "--bench" in sys.argv:
        run_full_benchmarks(19)
    else:
        unittest.main()
