/* Musiktrainer/Chor-Seite: Original-Aufnahme ↔ Noten Takt für Takt abgleichen (JS-Fassung von singen-mit-anders/server/aufsync.py).
   AUFSYNC.sync(audio, score) → { takte: [Sekunde je Taktanfang … Ende], info }
     audio: Float32Array, mono, 22050 Hz (AUFSYNC.decode(arrayBuffer) liefert das aus MP3/WAV)
     score: { tempo, swing, measures, beats, voices: [{ notes: [{ t, d, midi }] }] } – t/d in Schlägen
   Tempo-Faktor und Startversatz sucht die Funktion selbst, dann DTW grob (±15 s) und fein (±1,5 s).
   AUFSYNC.loadChorScore(id, keyRaw, base) lädt score eines Liedes der Chor-Seite (songs/<id>/song.json.bin, CHOR1, AES-GCM). */
(function () {
'use strict';
const SR = 22050, HOP = 1024, NFFT = 4096, LO = 36, HI = 96, NB = HI - LO, FPS = SR / HOP;

// ---------- FFT (radix 2, in place) ----------
function fft(re, im) {
  const n = re.length;
  for (let i = 1, j = 0; i < n; i++) {
    let bit = n >> 1; for (; j & bit; bit >>= 1) j ^= bit; j ^= bit;
    if (i < j) { let t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; }
  }
  for (let len = 2; len <= n; len <<= 1) {
    const ang = -2 * Math.PI / len, wr = Math.cos(ang), wi = Math.sin(ang), h = len >> 1;
    for (let i = 0; i < n; i += len) {
      let cr = 1, ci = 0;
      for (let k = 0; k < h; k++) {
        const a = i + k, b = a + h, xr = re[b] * cr - im[b] * ci, xi = re[b] * ci + im[b] * cr;
        re[b] = re[a] - xr; im[b] = im[a] - xi; re[a] += xr; im[a] += xi;
        const t = cr * wr - ci * wi; ci = cr * wi + ci * wr; cr = t;
      }
    }
  }
}

// Tonhöhen-Spektrum: Halbtöne MIDI 36–95, je Frame normiert → Array von Float32Array(NB)
function pitchSpec(x) {
  const n = 1 + Math.max(0, Math.floor((x.length - NFFT) / HOP)), win = new Float32Array(NFFT);
  for (let i = 0; i < NFFT; i++) win[i] = 0.5 - 0.5 * Math.cos(2 * Math.PI * i / (NFFT - 1));
  const binOf = new Int16Array(NFFT / 2 + 1).fill(-1);
  for (let k = 1; k <= NFFT / 2; k++) { const m = Math.round(69 + 12 * Math.log2(k * SR / NFFT / 440)) - LO; if (m >= 0 && m < NB) binOf[k] = m; }
  const P = []; let mx = 0;
  const re = new Float64Array(NFFT), im = new Float64Array(NFFT);
  for (let f = 0; f < n; f++) {
    const o = f * HOP;
    for (let i = 0; i < NFFT; i++) { re[i] = (x[o + i] || 0) * win[i]; im[i] = 0; }
    fft(re, im);
    const row = new Float32Array(NB);
    for (let k = 1; k <= NFFT / 2; k++) { const m = binOf[k]; if (m >= 0) { const a = Math.hypot(re[k], im[k]); if (a > row[m]) row[m] = a; } }
    for (let m = 0; m < NB; m++) if (row[m] > mx) mx = row[m];
    P.push(row);
  }
  for (const row of P) {
    let mean = 0;
    for (let m = 0; m < NB; m++) { row[m] = Math.log1p(100 * row[m] / (mx + 1e-9)); mean += row[m]; }
    mean /= NB;
    for (let m = 0; m < NB; m++) row[m] = Math.max(0, row[m] - 0.5 * mean);
  }
  return P.map(norm);
}
function norm(r) { let s = 0; for (let i = 0; i < r.length; i++) s += r[i] * r[i]; s = Math.sqrt(s) + 1e-6; const o = new Float32Array(r.length); for (let i = 0; i < r.length; i++) o[i] = r[i] / s; return o; }
const dot = (a, b) => { let s = 0; for (let i = 0; i < a.length; i++) s += a[i] * b[i]; return s; };

// gleiche Zeitrechnung wie die Chor-Seite (synth.time_map): Swing verschiebt die zweite Sechzehntel
function timeMap(tempo, swing) {
  const spb = 60 / tempo;
  return b => { if (swing) { const fr = (b * 4) % 2; if (Math.abs(fr - 1) < 1e-6) b += 1 / 12; } return b * spb; };
}
function scoreSpec(score, ns, tmap) {
  const P = Array.from({ length: ns }, () => new Float32Array(NB));
  for (const v of score.voices) for (const n of v.notes) {
    const a = Math.floor(tmap(n.t) * FPS), b = Math.floor(tmap(n.t + n.d) * FPS);
    for (const [h, w] of [[1, 1], [2, 0.5], [3, 0.3], [4, 0.2]]) {
      const k = Math.round(n.midi + 12 * Math.log2(h)) - LO;
      if (k >= 0 && k < NB) for (let i = Math.max(0, a); i < Math.min(b, ns); i++) P[i][k] += w;
    }
  }
  return P.map(r => { const o = new Float32Array(NB); for (let i = 0; i < NB; i++) o[i] = r[i] + 1e-3; return norm(o); });
}

// DTW im Band um center[i]; Schritte: gleich schnell, Aufnahme steht (+0,15), Aufnahme springt (+0,15), Noten stehen (+0,15)
function bandDtw(R, S, center, band) {
  const T = R.length, rows = S.length, W = 2 * band + 1, BIG = 1e12;
  let prev = new Float64Array(W), row = new Float64Array(W);
  const back = new Int8Array(rows * W), c = new Float64Array(W);
  for (let i = 0; i < rows; i++) {
    for (let j = 0; j < W; j++) { const col = center[i] - band + j; c[j] = col >= 0 && col < T ? 1 - dot(R[col], S[i]) : 1; }
    if (i === 0) { row.set(c); } else {
      const sh = center[i] - center[i - 1];
      for (let j = 0; j < W; j++) {
        let best = BIG, arg = 1;
        for (let d = 0; d < 3; d++) { const k = j + sh - d; if (k >= 0 && k < W) { const v = prev[k] + (d === 1 ? 0 : 0.15); if (v < best) { best = v; arg = d; } } }
        row[j] = best + c[j]; back[i * W + j] = arg;
      }
      for (let j = 1; j < W; j++) if (row[j - 1] + c[j] + 0.15 < row[j]) { row[j] = row[j - 1] + c[j] + 0.15; back[i * W + j] = 3; }
    }
    const t = prev; prev = row; row = t;
  }
  let j = 0; for (let k = 1; k < W; k++) if (prev[k] < prev[j]) j = k;
  const path = new Float64Array(rows);
  for (let i = rows - 1; i >= 0; i--) {
    while (back[i * W + j] === 3 && j > 0) j--;
    path[i] = center[i] - band + j;
    if (i) j = Math.max(0, Math.min(W - 1, j + (center[i] - center[i - 1]) - back[i * W + j]));
  }
  return path;
}
function pool(M, G) {
  const n = Math.floor(M.length / G), out = [];
  for (let i = 0; i < n; i++) { const r = new Float32Array(NB); for (let g = 0; g < G; g++) { const s = M[i * G + g]; for (let k = 0; k < NB; k++) r[k] += s[k]; } out.push(norm(r)); }
  return out;
}
const median = a => { const s = Array.from(a).sort((x, y) => x - y); return s[s.length >> 1]; };
function interp(x, xs, ys) { // xs aufsteigend
  if (x <= xs[0]) return ys[0]; if (x >= xs[xs.length - 1]) return ys[ys.length - 1];
  let lo = 0, hi = xs.length - 1; while (hi - lo > 1) { const m = (lo + hi) >> 1; if (xs[m] <= x) lo = m; else hi = m; }
  return ys[lo] + (ys[hi] - ys[lo]) * (x - xs[lo]) / (xs[hi] - xs[lo]);
}

function sync(audio, score) {
  const tempo = score.tempo, swing = !!score.swing, measures = score.measures, bpb = score.beats || 4;
  const tmap = timeMap(tempo, swing);
  const R = pitchSpec(audio), T = R.length;
  const ns = Math.floor(tmap(measures * bpb) * FPS) + 2;
  const S = scoreSpec(score, ns, tmap);
  // 1. Grobsuche: Aufnahmeframe = versatz + Notenframe / faktor (Kreuzkorrelation per FFT, je Halbton)
  let best = [-1, 1, 0];
  const Rt = Array.from({ length: NB }, (_, k) => R.map(r => r[k]));
  // Tempo-Faktor 0,5–2 (Chöre singen oft deutlich langsamer oder schneller als notiert); frei: Versatz über die ganze Aufnahme
  const facs = []; if (score._fix) for (let f = 0.92; f <= 1.0801; f += 0.01) facs.push(f); else for (let f = 0.5; f <= 2.0001; f *= 1.015) facs.push(f); // Aufnahme halb so schnell bis doppelt so schnell wie die Noten
  for (const fac of facs) {
    const L = Math.floor((ns - 1) / fac) + 1, n = 1 << Math.ceil(Math.log2(T + L));
    const acc = new Float64Array(n);
    const ar = new Float64Array(n), ai = new Float64Array(n), br = new Float64Array(n), bi = new Float64Array(n);
    for (let k = 0; k < NB; k++) {
      ar.fill(0); ai.fill(0); br.fill(0); bi.fill(0);
      for (let t = 0; t < T; t++) ar[t] = Rt[k][t];
      for (let i = 0; i < ns; i++) br[Math.min(L - 1, Math.floor(i / fac))] = S[i][k];
      fft(ar, ai); fft(br, bi);
      for (let q = 0; q < n; q++) { const xr = ar[q] * br[q] + ai[q] * bi[q], xi = ai[q] * br[q] - ar[q] * bi[q]; ar[q] = xr; ai[q] = -xi; }
      fft(ar, ai); // inverse über Konjugation (Realteil / n)
      for (let q = 0; q < n; q++) acc[q] += ar[q] / n;
    }
    const lim = score.frei ? T + L : 30 * FPS;
    for (let lag = -L + 1; lag < T; lag++) {
      if (Math.abs(lag) >= lim) continue;
      const v = acc[lag >= 0 ? lag : n + lag] / ns;
      if (v > best[0]) best = [v, fac, lag / FPS];
    }
  }
  const [guete, fac, off] = best;
  // weicht das Tempo deutlich ab: Noten auf das Aufnahmetempo umrechnen und fein abgleichen (die Fenster sind in Sekunden gedacht)
  if (!score._fix && Math.abs(fac - 1) > 0.05) {
    const r = sync(audio, Object.assign({}, score, { tempo: tempo * fac, _fix: true }));
    r.info.faktor = Math.round(fac * r.info.faktor * 1000) / 1000; return r;
  }
  const lin = Float64Array.from({ length: ns }, (_, i) => off * FPS + i / fac);
  // 2. grober DTW im Band ±15 s
  const G = 5, Rc = pool(R, G), Sc = pool(S, G);
  const cc = Array.from({ length: Sc.length }, (_, i) => Math.round(lin[i * G] / G));
  const pc = bandDtw(Rc, Sc, cc, Math.floor(15 * FPS / G));
  const xs = Array.from(pc, (_, i) => i * G + G / 2), ys = Array.from(pc, v => v * G + G / 2);
  const coarse = Array.from({ length: ns }, (_, i) => Math.round(interp(i, xs, ys)));
  // 3. feiner DTW ±1,5 s
  const path = bandDtw(R, S, coarse, Math.floor(1.5 * FPS));
  const k = Math.floor(1.5 * FPS) | 1, h = k >> 1;
  let sm = Float64Array.from({ length: ns }, (_, i) => median(path.slice(Math.max(0, i - h), Math.min(ns, i + h + 1))));
  // Ausreißer gegen langsamen Verlauf (8-s-Median der Abweichung, nur sicher innerhalb der Aufnahme)
  const inside = i => lin[i] >= 2 * FPS && lin[i] < T - 2 * FPS;
  const kb = Math.floor(8 * FPS) | 1, hb = kb >> 1, step = Math.max(1, Math.floor(FPS / 2)), sx = [], sv = [];
  for (let i = 0; i < ns; i += step) {
    const vals = []; for (let q = Math.max(0, i - hb); q < Math.min(ns, i + hb + 1); q++) if (inside(q)) vals.push(sm[q] - lin[q]);
    if (vals.length) { sx.push(i); sv.push(median(vals)); }
  }
  let mono = 0;
  for (let i = 0; i < ns; i++) {
    const ref = lin[i] + (sx.length ? interp(i, sx, sv) : 0);
    let v = (Math.abs(sm[i] - ref) > FPS || !inside(i)) ? ref : sm[i];
    if (v < mono) v = mono; mono = v; sm[i] = v;
  }
  const takte = [];
  for (let m = 0; m <= measures; m++) { const i = Math.min(ns - 1, Math.floor(tmap(m * bpb) * FPS)); takte.push(Math.round(Math.max(0, sm[i] / FPS) * 1000) / 1000); }
  return { takte, info: { faktor: Math.round(fac * 1000) / 1000, versatz: Math.round(off * 100) / 100, guete: Math.round(guete * 1000) / 1000 } };
}

// MP3/WAV → mono 22050 Hz (OfflineAudioContext resampelt)
async function decode(buf) {
  const AC = window.AudioContext || window.webkitAudioContext, ac = new AC();
  const ab = await new Promise((ok, no) => { const p = ac.decodeAudioData(buf.slice(0), ok, no); if (p && p.then) p.then(ok, no); });
  try { ac.close(); } catch (e) {}
  const len = Math.ceil(ab.duration * SR), off = new (window.OfflineAudioContext || window.webkitOfflineAudioContext)(1, len, SR);
  const src = off.createBufferSource(); src.buffer = ab; src.connect(off.destination); src.start();
  const r = await off.startRendering();
  return r.getChannelData(0);
}

// Noten eines Liedes der Chor-Seite laden: songs/<id>/song.json.bin (Format CHOR1: 'CHOR1' + salt(16) + iv(12) + AES-GCM)
async function loadChorScore(id, keyRaw, base) {
  base = String(base || '').replace(/\/?$/, '/');
  const r = await fetch(base + 'songs/' + encodeURIComponent(id) + '/song.json.bin', { cache: 'no-cache' });
  if (!r.ok) throw new Error('Noten nicht gefunden');
  const u = new Uint8Array(await r.arrayBuffer());
  if (String.fromCharCode.apply(null, u.slice(0, 5)) !== 'CHOR1') throw new Error('Datei unbekannt');
  const k = keyRaw instanceof CryptoKey ? keyRaw : await crypto.subtle.importKey('raw', keyRaw, 'AES-GCM', false, ['decrypt']);
  const j = JSON.parse(new TextDecoder().decode(await crypto.subtle.decrypt({ name: 'AES-GCM', iv: u.slice(21, 33) }, k, u.slice(33))));
  return j.score;
}

const API = { sync, decode, loadChorScore, SR };
if (typeof window !== 'undefined') window.AUFSYNC = API;
if (typeof module !== 'undefined') module.exports = API;
})();
