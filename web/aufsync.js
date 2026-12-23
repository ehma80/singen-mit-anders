/* Chor-Seite „Singen mit anders“: Original-Aufnahme ↔ Noten Takt für Takt abgleichen.
   AUFSYNC.abgleich(audio, score) → { teile: [{ m, t, ok }], ende, sicher, info }
     audio: Float32Array, mono, 22050 Hz (AUFSYNC.decode(arrayBuffer) liefert das aus MP3/WAV)
     score: { beats, measures, voices: [{ notes: [{ t, d, midi, tie }] }] } – t/d in Schlägen
     teile: gesungene Takte in der Reihenfolge der Aufnahme: m = Takt der Noten (ab 0), t = Beginn in Sekunden,
            ok = an dieser Stelle passen Töne und Aufnahme hörbar zusammen. Wiederholungen und Strophen stehen mehrfach drin.
     sicher: false, wenn die Noten nicht glaubwürdig zur Aufnahme passen (dann keine Markierung zeigen)
   Verfahren: Tonhöhen und Einsätze der Aufnahme je 23 ms; gesucht wird die Folge ganzer Takte, die am besten dazu passt.
   Ein Takt läuft gleichmäßig, das Tempo darf sich von Takt zu Takt ändern, Sprünge (Wiederholung, ausgelassener Takt) kosten extra.
   Als Web Worker geladen beantwortet die Datei { id, audio, score } mit { id, erg } oder { id, fehler }. */
(function () {
'use strict';
const SR = 22050, HOP = 512, NFFT = 4096, LO = 36, NB = 60, SEK = HOP / SR;
const VERSATZ = 0.025; // so viel zu spät meldet das Verfahren Einsätze (gemessen an künstlichen Aufnahmen mit bekannten Taktzeiten)
const SPRUNG = 60, TEMPO = 900, EINSATZ = 0.35;

function fftPlan(n) {
  const cos = new Float64Array(n / 2), sin = new Float64Array(n / 2), rev = new Uint16Array(n);
  for (let k = 0; k < n / 2; k++) { cos[k] = Math.cos(-2 * Math.PI * k / n); sin[k] = Math.sin(-2 * Math.PI * k / n); }
  for (let i = 1, j = 0; i < n; i++) { let bit = n >> 1; for (; j & bit; bit >>= 1) j ^= bit; j ^= bit; rev[i] = j; }
  return (re, im) => {
    for (let i = 1; i < n; i++) { const j = rev[i]; if (i < j) { let t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; } }
    for (let len = 2; len <= n; len <<= 1) {
      const h = len >> 1, st = n / len;
      for (let i = 0; i < n; i += len) for (let k = 0; k < h; k++) {
        const a = i + k, b = a + h, c = cos[k * st], s = sin[k * st], xr = re[b] * c - im[b] * s, xi = re[b] * s + im[b] * c;
        re[b] = re[a] - xr; im[b] = im[a] - xi; re[a] += xr; im[a] += xi;
      }
    }
  };
}

// Aufnahme → P: Halbton-Spektrum (MIDI 36–95) je Raster-Zeitpunkt, normiert; on: Stärke der Einsätze
function merkmale(x) {
  const n = Math.floor(x.length / HOP), fft = fftPlan(NFFT), win = new Float32Array(NFFT), bin = new Int16Array(NFFT / 2 + 1).fill(-1);
  for (let i = 0; i < NFFT; i++) win[i] = 0.5 - 0.5 * Math.cos(2 * Math.PI * i / (NFFT - 1));
  for (let k = 1; k <= NFFT / 2; k++) { const m = Math.round(69 + 12 * Math.log2(k * SR / NFFT / 440)) - LO; if (m >= 0 && m < NB) bin[k] = m; }
  const P = new Float32Array(n * NB), re = new Float64Array(NFFT), im = new Float64Array(NFFT); let mx = 0;
  // jeder zweite Zeitpunkt wird gerechnet, zwei Fenster je FFT (Real- und Imaginärteil), Fenster mittig um den Zeitpunkt
  for (let f = 0; f < n; f += 4) {
    const a0 = f * HOP - NFFT / 2, b0 = a0 + 2 * HOP;
    for (let i = 0; i < NFFT; i++) { re[i] = (x[a0 + i] || 0) * win[i]; im[i] = (x[b0 + i] || 0) * win[i]; }
    fft(re, im);
    for (let k = 1; k <= NFFT / 2; k++) {
      const m = bin[k]; if (m < 0) continue;
      const a = re[k], b = im[k], c = re[NFFT - k], d = im[NFFT - k], v1 = 0.5 * Math.hypot(a + c, b - d), v2 = 0.5 * Math.hypot(b + d, c - a);
      const o1 = f * NB + m, o2 = (f + 2) * NB + m;
      if (v1 > P[o1]) P[o1] = v1; if (f + 2 < n && v2 > P[o2]) P[o2] = v2;
    }
  }
  for (let i = 0; i < P.length; i++) if (P[i] > mx) mx = P[i];
  for (let f = 0; f < n; f += 2) {
    const o = f * NB; let mean = 0, s = 0;
    for (let k = 0; k < NB; k++) { P[o + k] = Math.log1p(100 * P[o + k] / (mx + 1e-9)); mean += P[o + k] / NB; }
    for (let k = 0; k < NB; k++) { const v = Math.max(0, P[o + k] - 0.5 * mean); P[o + k] = v; s += v * v; }
    s = Math.sqrt(s) + 1e-6; for (let k = 0; k < NB; k++) P[o + k] /= s;
  }
  // Einsätze: Anstieg der Energie (hohe Anteile betont)
  const le = new Float32Array(n), on = new Float32Array(n); let mean = 0, sd = 0;
  for (let f = 0; f < n; f++) { let e = 0; const a = Math.max(1, f * HOP - HOP / 2), b = Math.min(x.length, a + HOP); for (let i = a; i < b; i++) { const d = x[i] - x[i - 1]; e += d * d; } le[f] = Math.log(1 + 1e4 * e / HOP); }
  for (let f = 2; f < n; f++) { on[f] = Math.max(0, le[f] - Math.min(le[f - 1], le[f - 2])); mean += on[f] / n; }
  for (let f = 0; f < n; f++) sd += (on[f] - mean) ** 2 / n;
  sd = Math.sqrt(sd) + 1e-6; for (let f = 0; f < n; f++) on[f] = Math.min(3, (on[f] - mean) / sd);
  return { P, on, n };
}

// Noten → Halbton-Spektrum S und Zahl der Einsätze O je Sechzehntel
function notenBild(score, reihenfolge) {
  const M = score.measures, Q = Math.round((score.beats || 4) * 4), U = M * Q, S = new Float32Array(U * NB), O = new Float32Array(U), leer = new Uint8Array(U).fill(1);
  const ort = new Int32Array(M); (reihenfolge || Array.from({ length: M }, (_, i) => i)).forEach((alt, neu) => { ort[alt] = neu; });
  const wo = q => ort[Math.floor(q / Q)] * Q + q % Q;
  for (const v of score.voices) v.notes.forEach((no, i) => {
    const a = Math.max(0, Math.round(no.t * 4)), b = Math.min(U, Math.max(a + 1, Math.round((no.t + no.d) * 4))), vor = v.notes[i - 1];
    if (a >= U) return;
    if (!(vor && vor.tie && vor.midi === no.midi)) O[wo(a)]++;
    for (const [h, w] of [[1, 1], [2, 0.5], [3, 0.3], [4, 0.2]]) { // Oberton-Anteile
      const k = Math.round(no.midi + 12 * Math.log2(h)) - LO;
      if (k >= 0 && k < NB) for (let q = a; q < b; q++) { const u = wo(q); S[u * NB + k] += w; leer[u] = 0; }
    }
  });
  let mean = 0;
  for (let u = 0; u < U; u++) { let s = 0; for (let k = 0; k < NB; k++) s += S[u * NB + k] ** 2; s = Math.sqrt(s) + 1e-6; for (let k = 0; k < NB; k++) S[u * NB + k] /= s; O[u] = Math.sqrt(O[u]); mean += O[u] / U; }
  for (let u = 0; u < U; u++) O[u] -= mean;
  return { M, Q, U, S, O, leer };
}

// Wie gut passt Takt m, wenn er zur Rasterzeit t beginnt und p Rasterschritte dauert? (Summe über die Sechzehntel, 0 = Zufall)
function bewertung(F, N) {
  const { M, Q, U, S, O, leer } = N, n = F.n, nt = Math.floor(n / 2), sim = new Float32Array(U * nt);
  for (let t = 0; t < nt; t++) { // nur was diesen Takt von den anderen unterscheidet, zählt: Mittel je Zeitpunkt abziehen
    const o = t * 2 * NB; let mean = 0, c = 0;
    for (let u = 0; u < U; u++) { if (leer[u]) continue; let s = 0; const w = u * NB; for (let k = 0; k < NB; k++) s += F.P[o + k] * S[w + k]; sim[u * nt + t] = s; mean += s; c++; }
    mean /= Math.max(1, c); for (let u = 0; u < U; u++) if (!leer[u]) sim[u * nt + t] -= mean;
  }
  let v = 0, c = 0; for (let i = 0; i < sim.length; i += 7) { v += sim[i] * sim[i]; c++; }
  const sd = Math.sqrt(v / Math.max(1, c)) + 1e-9; for (let i = 0; i < sim.length; i++) sim[i] /= sd;
  return (m, t, p) => {
    let s = 0; const dq = p / Q;
    for (let q = 0; q < Q; q++) {
      const u = m * Q + q, x = t + q * dq, j = Math.round((x + dq * 0.5) / 2), f = Math.round(x);
      if (j < nt) s += sim[u * nt + j]; if (f < n) s += EINSATZ * O[u] * F.on[f];
    }
    return s;
  };
}

// Beste Taktfolge: Zustand = (Zeit im Raster dt, Takt, Taktdauer); erlaubt(m, t) grenzt den feinen Durchgang ein
function besterWeg(n, M, wert, dt, dauern, erlaubt) {
  const T = Math.floor(n / dt) + 1, K = dauern.length, W = T * M * K, mitte = dauern.slice().sort((a, b) => a - b)[K >> 1];
  const V = new Float32Array(W).fill(-1e9), R = new Float32Array(W), vor = new Int32Array(W).fill(-1);
  const endeWert = new Float32Array(T).fill(-1e9), endeVon = new Int32Array(T).fill(-1), strafe = new Float32Array(K * K);
  for (let a = 0; a < K; a++) for (let b = 0; b < K; b++) { const r = Math.abs(Math.log(dauern[a] / dauern[b])); strafe[a * K + b] = Math.min(TEMPO * r * r, TEMPO * 0.012 + 30 * r); }
  let best = -1e9, bi = -1;
  for (let t = 0; t < T; t++) for (let m = 0; m < M; m++) {
    if (erlaubt && !erlaubt(m, t * dt)) continue;
    for (let k = 0; k < K; k++) {
      const i = (t * M + m) * K + k, te = t * dt + dauern[k], anfang = m === 0 ? 0 : -SPRUNG / 2 - m * 1.5;
      if (V[i] < anfang) { V[i] = anfang; vor[i] = -1; }
      if (endeWert[t] - SPRUNG > V[i]) { V[i] = endeWert[t] - SPRUNG; vor[i] = endeVon[t]; }
      if (te > n + dauern[k] / 2) continue;
      const r = R[i] = wert(m, t * dt, dauern[k]), g = V[i] + r * dauern[k] / mitte, t2 = Math.round(te / dt), e = g - (M - 1 - m) * 1.5;
      if (e > best) { best = e; bi = i; }
      if (t2 >= T) continue;
      if (g > endeWert[t2]) { endeWert[t2] = g; endeVon[t2] = i; }
      if (m + 1 < M) for (let b = 0; b < K; b++) { const j = (t2 * M + m + 1) * K + b, w = g - strafe[k * K + b]; if (w > V[j]) { V[j] = w; vor[j] = i; } }
    }
  }
  const weg = []; for (let i = bi; i >= 0; i = vor[i]) { const k = i % K, q = (i - k) / K; weg.push({ m: q % M, t: Math.floor(q / M) * dt, p: dauern[k], r: R[i] }); }
  return { weg: weg.reverse(), wert: best };
}
const mittel = a => a.reduce((x, y) => x + y, 0) / Math.max(1, a.length);
const median = a => a.slice().sort((x, y) => x - y)[a.length >> 1];

function abgleich(audio, score) {
  const F = merkmale(audio), N = notenBild(score), { M, Q } = N, n = F.n, B = score.beats || 4, wert = bewertung(F, N);
  // 1. grob: Tempo 45–200, Raster 0,19 s
  const alle = []; for (let p = B * 60 / 200 / SEK; p <= B * 60 / 45 / SEK; p *= 1.04) alle.push(p);
  const grob = besterWeg(n, M, wert, 8, alle);
  if (!grob.weg.length) return { teile: [], ende: 0, sicher: false, info: {} };
  // Gegenprobe: dieselben Takte in falscher Reihenfolge. Passen die (fast) genauso gut, sagt der Abgleich nichts aus.
  const falsch = Array.from({ length: M }, (_, i) => i).sort((a, b) => (a * 7919 % 101) - (b * 7919 % 101) || a - b);
  const probe = besterWeg(n, M, bewertung(F, notenBild(score, falsch)), 8, alle).wert;
  // 2. fein: Raster 46 ms, nur in der Nähe des groben Wegs; einzelne lange Takte (Fermate, Ritardando) erlaubt
  const pm = median(grob.weg.map(x => x.p)), dauern = []; for (let e = -14; e <= 14; e++) dauern.push(pm * Math.pow(1.012, e)); [1.3, 1.45, 1.6, 1.8, 2].forEach(f => dauern.push(pm * f));
  const nahe = Array.from({ length: M }, () => []); grob.weg.forEach(x => { for (let q = -1; q <= 1; q++) if (nahe[x.m + q]) nahe[x.m + q].push(x.t + q * x.p); });
  const { weg } = besterWeg(n, M, wert, 2, dauern, (m, t) => nahe[m].some(c => Math.abs(c - t) < pm * 0.3));
  // Abschnitte zwischen Sprüngen: der längste trägt; andere zählen nur, wenn sie ähnlich gut passen und das Tempo bleibt
  const stuecke = []; weg.forEach((x, i) => { if (!i || x.m !== weg[i - 1].m + 1) stuecke.push([]); stuecke[stuecke.length - 1].push(x); });
  const haupt = stuecke.reduce((a, b) => b.length > a.length ? b : a), gut = mittel(haupt.map(x => x.r)), hp = median(haupt.map(x => x.p));
  stuecke.forEach(s => { s.gilt = s === haupt || (mittel(s.map(x => x.r)) > gut * 0.6 && Math.abs(Math.log(median(s.map(x => x.p)) / hp)) < 0.1); });
  while (!stuecke[stuecke.length - 1].gilt) stuecke.pop();
  while (!stuecke[0].gilt) stuecke.shift();
  const teile = [].concat(...stuecke.map(s => s.map((x, i) => ({ m: x.m, t: x.t * SEK, p: x.p * SEK, ok: s.gilt && mittel(s.slice(Math.max(0, i - 2), i + 3).map(y => y.r)) / Q >= 0.2 }))));
  // Takte vor dem ersten und nach dem letzten erkannten im gleichen Tempo ergänzen, solange die Aufnahme läuft (nicht als sicher markiert)
  const dauer = audio.length / SR;
  while (teile[0].m > 0 && teile[0].t - teile[0].p > -teile[0].p / 2) teile.unshift({ m: teile[0].m - 1, t: Math.max(0, teile[0].t - teile[0].p), p: teile[0].p, ok: false });
  for (let l = teile[teile.length - 1]; l.m + 1 < M && l.t + l.p < dauer - l.p / 2; l = teile[teile.length - 1]) teile.push({ m: l.m + 1, t: l.t + l.p, p: l.p, ok: false });
  const l = teile[teile.length - 1], rund = v => Math.round(Math.max(0, v - VERSATZ) * 1000) / 1000;
  const info = { bpm: Math.round(B * 600 / (pm * SEK)) / 10, wert: Math.round(grob.wert), probe: Math.round(probe), spruenge: stuecke.length - 1, takte: weg.length };
  // glaubwürdig: deutlich besser als die Gegenprobe, und der größte Teil von Aufnahme und Noten passt hörbar zusammen
  const okZeit = teile.reduce((s, x) => s + (x.ok ? x.p : 0), 0) / dauer, okTakte = new Set(teile.filter(x => x.ok).map(x => x.m)).size / M;
  Object.assign(info, { okZeit: Math.round(okZeit * 100) / 100, okTakte: Math.round(okTakte * 100) / 100 });
  const sicher = grob.wert > 1.6 * Math.max(1, probe) && okZeit > 0.6 && okTakte > 0.6;
  return { teile: teile.map(x => ({ m: x.m, t: rund(x.t), ok: x.ok })), ende: Math.min(dauer, rund(l.t + l.p)), sicher, info };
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

const API = { abgleich, decode, SR };
if (typeof module !== 'undefined') module.exports = API;
else if (typeof window !== 'undefined') window.AUFSYNC = API;
else self.onmessage = e => { const { id, audio, score } = e.data; try { self.postMessage({ id, erg: abgleich(audio, score) }); } catch (err) { self.postMessage({ id, fehler: String(err && err.message || err) }); } };
})();
