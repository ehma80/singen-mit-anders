"""Original-Aufnahme ↔ Noten: findet zu jedem Takt die Stelle in der Aufnahme (ohne Zusatz-Pakete, nur numpy).
1. Tonhöhen-Spektrum (Halbtöne) der Aufnahme und ein Spektrum aus den Noten (mit Obertönen)
2. Grobsuche: Tempo-Faktor und Startversatz, bei dem beide am besten zusammenpassen
3. Feinabgleich (DTW) in einem schmalen Band um diese Gerade, geglättet
Ergebnis: Liste [Schlag, Sekunde] je Taktanfang (plus Ende)."""
import numpy as np

SR = 22050
HOP = 1024
NFFT = 4096
LO, HI = 36, 96  # MIDI-Bereich


def _pitch_spec(x):
    win = np.hanning(NFFT).astype(np.float32)
    n = 1 + max(0, len(x) - NFFT) // HOP
    fr = np.lib.stride_tricks.as_strided(x, shape=(n, NFFT), strides=(x.strides[0] * HOP, x.strides[0]))
    S = np.abs(np.fft.rfft(fr * win, axis=1)).astype(np.float32)  # [T, F]
    f = np.fft.rfftfreq(NFFT, 1 / SR)
    midi = 69 + 12 * np.log2(np.maximum(f, 1e-3) / 440)
    P = np.zeros((n, HI - LO), np.float32)
    for k in range(HI - LO):
        sel = np.abs(midi - (LO + k)) < 0.5
        if sel.any():
            P[:, k] = S[:, sel].max(1)
    P = np.log1p(100 * P / (P.max() + 1e-9))
    P -= P.mean(1, keepdims=True) * 0.5  # Rauschen/Beatbox dämpfen
    return np.maximum(P, 0)


def _score_spec(score, n_frames, tmap):
    P = np.zeros((n_frames, HI - LO), np.float32)
    fps = SR / HOP
    for v in score['voices']:
        for nt in v['notes']:
            a = int(tmap(nt['t']) / 1000 * fps); b = int(tmap(nt['t'] + nt['d']) / 1000 * fps)
            for h, w in ((1, 1.0), (2, 0.5), (3, 0.3), (4, 0.2)):
                k = int(round(nt['midi'] + 12 * np.log2(h))) - LO
                if 0 <= k < HI - LO and a < n_frames:
                    P[a:min(b, n_frames), k] += w
    return P


def _norm(M):
    return M / (np.linalg.norm(M, axis=1, keepdims=True) + 1e-6)


def _band_dtw(R, S, center, band):
    """DTW im Band um center (Aufnahmeframe je Notenframe). Schritte: gleich schnell, Aufnahme steht, Noten stehen."""
    T = len(R); rows = len(S); W = 2 * band + 1
    D = np.zeros((rows, W), np.float64); back = np.zeros((rows, W), np.int8)
    BIG = 1e12
    for i in range(rows):
        cols = center[i] + np.arange(-band, band + 1)
        valid = (cols >= 0) & (cols < T)
        c = np.where(valid, 1 - (R[np.clip(cols, 0, T - 1)] @ S[i]), 1.0)
        if i == 0:
            D[0] = c; continue
        sh = center[i] - center[i - 1]
        prev = D[i - 1]
        def take(d):
            k = np.arange(W) + sh - d
            return np.where((k >= 0) & (k < W), prev[np.clip(k, 0, W - 1)], BIG)
        cand = np.stack([take(0) + 0.15, take(1), take(2) + 0.15])
        arg = cand.argmin(0); row = cand.min(0) + c
        for j in range(1, W):
            if row[j - 1] + c[j] + 0.15 < row[j]:
                row[j] = row[j - 1] + c[j] + 0.15; arg[j] = 3
        D[i] = row; back[i] = arg
    j = int(np.argmin(D[-1])); path = np.zeros(rows)
    for i in range(rows - 1, -1, -1):
        while back[i, j] == 3 and j > 0:
            j -= 1
        path[i] = center[i] - band + j
        if i:
            j = int(np.clip(j + (center[i] - center[i - 1]) - back[i, j], 0, W - 1))
    return path


def _pool(M, G):
    n = len(M) // G
    return _norm(M[:n * G].reshape(n, G, -1).mean(1))


def sync(audio, score, tempo, swing, measures, beats_per_bar=4, _fix=False):
    """audio: mono float32 bei 22050 Hz. Liefert (liste [[schlag, sekunde], ...], info)."""
    import synth
    tmap = synth.time_map(tempo, swing)
    R = _norm(_pitch_spec(audio.astype(np.float32)))
    total_b = measures * beats_per_bar
    ns = int(tmap(total_b) / 1000 * SR / HOP) + 2
    S = _norm(_score_spec(score, ns, tmap) + 1e-3)
    fps = SR / HOP
    T = len(R)
    # 1. Grobsuche: Aufnahmezeit = versatz + Notenzeit / faktor
    best = (-1, 1.0, 0.0)
    # Tempo-Faktor 0,5–2 (Chöre singen oft deutlich langsamer/schneller als notiert), zweiter Durchgang fein um das gefundene Tempo
    facs = np.arange(0.92, 1.0801, 0.01) if _fix else 0.5 * 1.015 ** np.arange(0, int(np.log(4) / np.log(1.015)) + 1)
    for fac in facs:
        idx = np.arange(ns) / fac
        L = int(idx[-1]) + 1
        Sw = np.zeros((L, S.shape[1]), np.float32)
        Sw[np.minimum(idx.astype(int), L - 1)] = S
        n = 1 << int(np.ceil(np.log2(T + L)))
        cc = np.fft.irfft((np.fft.rfft(R, n, axis=0) * np.conj(np.fft.rfft(Sw, n, axis=0))).sum(1), n)
        lags = np.r_[np.arange(0, T), np.arange(-L + 1, 0)]
        vals = np.r_[cc[:T], cc[n - L + 1:]]
        ok = np.abs(lags) < 30 * fps
        i = np.argmax(np.where(ok, vals, -1e9))
        if vals[i] / ns > best[0]:
            best = (vals[i] / ns, fac, lags[i] / fps)
    _, fac, off = best
    if not _fix and abs(fac - 1) > 0.05:
        res, info = sync(audio, score, tempo * fac, swing, measures, beats_per_bar, _fix=True)
        info['faktor'] = round(float(fac) * info.get('faktor', 1), 3)
        return res, info
    lin = off * fps + np.arange(ns) / fac
    # 2. grober DTW (~0,23-s-Raster) im Band ±15 s um die Gerade – fängt Temposchwankungen auf
    G = 5
    Rc, Sc = _pool(R, G), _pool(S, G)
    cc_center = np.round(lin[::G][:len(Sc)] / G).astype(int)
    pc = _band_dtw(Rc, Sc, cc_center, int(15 * fps / G))
    coarse = np.interp(np.arange(ns), np.arange(len(pc)) * G + G / 2, pc * G + G / 2)
    # 3. feiner DTW ±1,5 s um den groben Weg
    path = _band_dtw(R, S, np.round(coarse).astype(int), int(1.5 * fps))
    k = int(1.5 * fps) | 1
    pad = np.pad(path, k // 2, mode='edge')
    sm = np.array([np.median(pad[i:i + k]) for i in range(ns)])
    # Ausreißer (v. a. am Anfang/Ende): gegen langsamen Verlauf (8-s-Median der Abweichung) prüfen
    inside = (lin >= 2 * fps) & (lin < T - 2 * fps)  # Notenstellen, die sicher in der Aufnahme liegen
    d = np.where(inside, sm - lin, np.nan); kb = int(8 * fps) | 1; step = max(1, int(fps / 2))
    xs = np.arange(0, ns, step); padd = np.pad(d, kb // 2, mode='edge')
    sv = np.array([np.nanmedian(padd[i:i + kb]) if np.isfinite(padd[i:i + kb]).any() else np.nan for i in xs])
    okv = np.isfinite(sv)
    slow = np.interp(np.arange(ns), xs[okv], sv[okv]) if okv.any() else np.zeros(ns)
    ref = lin + slow
    sm = np.where((np.abs(sm - ref) > 1.0 * fps) | ~inside, ref, sm)
    sm = np.maximum.accumulate(sm)
    out = []
    for m in range(measures + 1):
        b = m * beats_per_bar
        i = min(ns - 1, int(tmap(b) / 1000 * fps))
        out.append([b, round(float(max(0.0, sm[i] / fps)), 3)])
    dev = float(np.median(np.abs(sm - lin)) / fps)
    return out, dict(faktor=round(float(fac), 3), versatz=round(float(off), 2), abweichung=round(dev, 2), guete=round(float(best[0]), 3))


def load_audio(path):
    """MP3/WAV → mono 22050 Hz (ffmpeg ist auf den GitHub-Rechnern vorhanden)."""
    import subprocess
    raw = subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', path, '-ac', '1', '-ar', str(SR), '-f', 'f32le', '-'],
                         check=True, capture_output=True).stdout
    return np.frombuffer(raw, np.float32).copy()
