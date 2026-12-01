"""Noten von Lehrkräften für den Musiktrainer (musik.grammarbox.de).

Lehrkräfte laden im Musiktrainer eine PDF (aus Sibelius/Finale) oder MusicXML hoch. Die App verschlüsselt die Datei
mit dem öffentlichen Schlüssel dieser Seite (pubkey.pem) und ein kleiner Weiterleiter legt sie unter
lehrkraefte/eingang/<kürzel>/<id>.lkenc ab. Dieses Skript (GitHub Action) liest jede Datei, macht aus jeder Stimme
eine Melodie im Textformat des Musiktrainers (wie bei „Eigene Melodien“) und veröffentlicht pro Klasse eine Liste
unter lk/<ordner>/list.bin – verschlüsselt mit dem Klassencode. Ohne Klassencode kann niemand die Noten lesen.

Usage: lk_build.py <eingang_dir> <site_dir> <out_dir>
  site_dir: Kopie des Branches „site“ (für Schlüssel und den bisherigen Stand)
  out_dir:  hierhin kommt der neue Ordner lk/ (wird anschließend in den Branch „site“ kopiert)
Umgebung: CHOR_PASSWORT (öffnet den privaten Schlüssel der Seite)
"""
import sys, os, re, json, base64, hashlib, tempfile, shutil, collections
from fractions import Fraction as F
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

LK_SALT = b'musiktrainer-lk'
LK_ITER = 150000
LK_MAGIC = b'LK1'
MAX_NOTES = 280          # die App nimmt höchstens 300 Noten pro Melodie
CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


# ---------------- Klassencode → Schlüssel und Ordner (gleiches Verfahren wie im Browser) ----------------
def norm_code(code):
    return re.sub(r'[^A-Z0-9]', '', (code or '').upper())


def class_keys(code):
    dk = hashlib.pbkdf2_hmac('sha256', norm_code(code).encode(), LK_SALT, LK_ITER, 40)
    return dk[:32], dk[32:40].hex()


def lk_encrypt(data, key):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    iv = os.urandom(12)
    return LK_MAGIC + iv + AESGCM(key).encrypt(iv, data, None)


# ---------------- Noten → Textformat des Musiktrainers ----------------
PC_SHARP = ['c', 'cis', 'd', 'dis', 'e', 'f', 'fis', 'g', 'gis', 'a', 'ais', 'h']
PC_FLAT = ['c', 'des', 'd', 'es', 'e', 'f', 'ges', 'g', 'as', 'a', 'b', 'h']
DURS = [(F(4), '1'), (F(3), '2.'), (F(2), '2'), (F(3, 2), '4.'), (F(1), '4'), (F(3, 4), '8.'), (F(1, 2), '8'), (F(1, 4), '16')]
Q = F(1, 4)  # feinstes Raster: Sechzehntel


def note_name(midi, fifths):
    pc, octave = midi % 12, midi // 12 - 1          # midi 60 = c' (Oktave 4)
    n = (PC_FLAT if fifths < 0 else PC_SHARP)[pc]
    if fifths >= 5 and pc == 5: n = 'eis'; octave = octave       # Fis-Dur: f → eis (gleiche Oktave)
    if fifths <= -6 and pc == 11: n = 'ces'; octave += 1          # Ges-Dur: h → ces (eine Oktave höher notiert)
    if octave >= 4:
        return n + "'" * (octave - 3)
    if octave == 3:
        return n
    return n[0].upper() + n[1:] + ',' * (2 - octave)


def split_dur(d):
    """Dauer (Vielfaches einer Sechzehntel) in schreibbare Notenwerte zerlegen."""
    out = []
    while d > 0:
        for v, s in DURS:
            if v <= d:
                out.append(s); d -= v; break
        else:
            break
    return out


def quant(x):
    return F(round(F(x) / Q)) * Q


def voice_to_text(notes, beats, fifths, start_bar=0, bar_len=None):
    """notes: [{t, d, midi, tie}] mit t in Vierteln ab Taktanfang von start_bar. Liefert Text mit Taktstrichen."""
    B = F(beats).limit_denominator(16)
    events = []          # (start, end, midi, tie)
    approx = False
    for n in sorted(notes, key=lambda n: n['t']):
        s, e = quant(n['t']), quant(F(n['t']) + F(n['d']))
        if s != F(n['t']).limit_denominator(48) or e != (F(n['t']) + F(n['d'])).limit_denominator(48):
            approx = True
        if e <= s:
            e = s + Q
        if events and s < events[-1][1]:                 # Überlappung (Akkord/zweite Stimme): ersten Ton behalten
            if s == events[-1][0]:
                continue
            events[-1] = (events[-1][0], s, events[-1][2], False)
        events.append((s, e, n['midi'], bool(n.get('tie'))))
    if not events:
        return None, False
    first_bar = int(events[0][0] // B)
    toks, pos = [], first_bar * B
    if B != 4:
        ts = {F(3): '3/4', F(2): '2/4', F(3, 2): '3/8', F(5, 2): '5/8', F(5): '5/4', F(6): '6/4', F(1): '1/4'}.get(B)
        if not ts:
            raise ValueError('Diese Taktart wird noch nicht unterstützt.')
        toks.append(ts)

    def emit(kind, start, end, midi=None, tie_out=False):
        """Ton oder Pause von start bis end, an Taktstrichen geteilt."""
        nonlocal pos
        cur = start
        while cur < end:
            bar_end = (cur // B + 1) * B
            seg_end = min(end, bar_end)
            parts = split_dur(seg_end - cur)
            for i, p in enumerate(parts):
                if kind == 'r':
                    toks.append('r' + p)
                else:
                    toks.append(note_name(midi, fifths) + p)
                    if seg_end < end or i < len(parts) - 1 or tie_out:
                        toks.append('~')
            cur = seg_end
            if cur == bar_end:
                toks.append('|')
        pos = end

    for i, (s, e, m, tie) in enumerate(events):
        if s > pos:
            emit('r', pos, s)
        nxt = events[i + 1] if i + 1 < len(events) else None
        emit('n', s, e, m, tie_out=bool(tie and nxt and nxt[0] == e and nxt[2] == m))
    # letzten Takt mit Pause auffüllen
    rest = (-pos) % B
    if rest:
        emit('r', pos, pos + rest)
    while toks and toks[-1] in ('|', '~'):
        toks.pop()
    return ' '.join(toks), approx


def bars_of(text):
    return [b.strip() for b in text.split('|') if b.strip()]


def count_notes(bar_text):
    """Wie die App zählt: jeder Ton, jede Pause und jedes gebundene Teilstück."""
    return len([t for t in bar_text.split() if re.match(r'^[a-hA-Hr]', t)])


def split_long(text):
    """Zu lange Melodien in Teile zu ganzen Takten zerlegen (die App nimmt höchstens 300 Noten)."""
    head = ''
    m = re.match(r'^(\d+/\d+)\s+(.*)$', text)
    if m:
        head, text = m.group(1) + ' ', m.group(2)
    bars = bars_of(text)
    parts, cur, n = [], [], 0
    for b in bars:
        c = count_notes(b)
        if cur and n + c > MAX_NOTES:
            parts.append(cur); cur, n = [], 0
        cur.append(b); n += c
    if cur:
        parts.append(cur)
    out = []
    for p in parts:
        while p and p[-1].endswith('~'):
            p[-1] = p[-1][:-1].strip()
        # führende Haltebögen (Fortsetzung aus dem vorigen Teil) entfernen
        p[0] = re.sub(r'^~\s*', '', p[0])
        out.append(head + ' | '.join(p))
    return out


def drop_leading_rest_bars(text):
    head = ''
    m = re.match(r'^(\d+/\d+)\s+(.*)$', text)
    if m:
        head, text = m.group(1) + ' ', m.group(2)
    bars = bars_of(text)
    while len(bars) > 1 and all(t.startswith('r') for t in bars[0].split()):
        bars.pop(0)
    return head + ' | '.join(bars)


# ---------------- Einlesen ----------------
def load_pdf(path):
    import score as scoremod, vecomr
    sc = scoremod.from_pdf(path)
    lens = [l for l in getattr(vecomr, 'LAST_MLEN', []) if l]
    beats = collections.Counter(lens).most_common(1)[0][0] if lens else 4
    voices = []
    for vi, v in enumerate(sc['voices']):
        notes = []
        for n in v['notes']:
            pos = F(n['t']).limit_denominator(48) - 4 * (n['m'] - 1)   # vecomr zählt jeden Takt mit 4 Vierteln
            notes.append(dict(t=F(beats) * (n['m'] - 1) + pos, d=F(n['d']).limit_denominator(48), midi=n['midi'], tie=n['tie']))
        key = vecomr.LAST_KEYS.get(vi, sc.get('key', 0)) if hasattr(vecomr, 'LAST_KEYS') else sc.get('key', 0)
        voices.append(dict(name=v['name'], notes=notes, fifths=key or 0))
    return dict(title=sc.get('title') or '', beats=beats, voices=voices, report=sc.get('report', []))


def load_musicxml(path):
    import music21
    sc = music21.converter.parse(path)
    title = sc.metadata.title if sc.metadata and sc.metadata.title else ''
    ts = sc.recurse().getElementsByClass('TimeSignature')
    beats = F(ts[0].barDuration.quarterLength).limit_denominator(16) if ts else F(4)
    ks = sc.recurse().getElementsByClass('KeySignature')
    fifths = ks[0].sharps if ks else 0
    # Auftakt: erster Takt kürzer als ein voller Takt → alles so verschieben, dass Takt 2 auf einem Taktstrich beginnt
    shift = F(0)
    try:
        m1 = sc.parts[0].getElementsByClass('Measure')[0]
        dur = F(m1.duration.quarterLength).limit_denominator(48)
        if 0 < dur < beats:
            shift = beats - dur
    except Exception:
        pass
    voices = []
    for part in sc.parts:
        subs = list(part.voicesToParts().parts) if part.hasVoices() else [part]
        for si, sp in enumerate(subs):
            notes = []
            for n in sp.flatten().notes:
                p = max(n.pitches, key=lambda p: p.midi) if n.isChord else n.pitch
                if n.quarterLength == 0:
                    continue   # Vorschlagsnoten
                notes.append(dict(t=F(n.getOffsetInHierarchy(sc)).limit_denominator(48) + shift, d=F(n.quarterLength).limit_denominator(48),
                                  midi=int(round(p.ps)), tie=bool(n.tie and n.tie.type in ('start', 'continue'))))
            name = part.partName or f'Stimme {len(voices) + 1}'
            if len(subs) > 1:
                name += f' {si + 1}'
            if notes:
                voices.append(dict(name=name, notes=notes, fifths=fifths))
    return dict(title=title, beats=beats, voices=voices, report=[])


def unzip_mxl(path, tmp):
    import zipfile
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        root = None
        if 'META-INF/container.xml' in names:
            m = re.search(rb'full-path="([^"]+)"', z.read('META-INF/container.xml'))
            root = m.group(1).decode() if m else None
        if not root:
            root = next(n for n in names if not n.startswith('META-INF') and n.lower().endswith(('.xml', '.musicxml')))
        out = os.path.join(tmp, 'score.musicxml')
        open(out, 'wb').write(z.read(root))
        return out


def convert(env, tmp):
    """Umschlag der Lehrkraft → Liste von Melodien (oder Fehlermeldung)."""
    fname = env.get('datei') or 'noten.pdf'
    ext = os.path.splitext(fname.lower())[1]
    data = base64.b64decode(env['daten'])
    src = os.path.join(tmp, 'upload' + ext)
    open(src, 'wb').write(data)
    if ext == '.pdf':
        try:
            sc = load_pdf(src)
        except Exception as e:
            print('   vecomr:', e)
            sc = None
        if not sc or sum(len(v['notes']) for v in sc['voices']) < 4:
            raise ValueError('Diese PDF konnte nicht gelesen werden. Im Moment gehen nur PDFs, die direkt aus Sibelius oder Finale '
                             'gespeichert wurden (keine Scans oder Fotos). Tipp: Im Notenprogramm als MusicXML exportieren und diese Datei hochladen.')
    elif ext in ('.xml', '.musicxml', '.mxl'):
        try:
            sc = load_musicxml(unzip_mxl(src, tmp) if ext == '.mxl' else src)
        except Exception as e:
            print('   music21:', e)
            raise ValueError('Diese MusicXML-Datei konnte nicht gelesen werden.')
    else:
        raise ValueError('Dieser Dateityp wird nicht unterstützt. Bitte PDF oder MusicXML hochladen.')
    title = (env.get('titel') or '').strip() or sc['title'] or os.path.splitext(fname)[0]
    wanted = env.get('stimmen')  # None = alle, sonst Liste von Stimmen-Nummern (ab 0)
    out, warn, approx_voices = [], [], []
    for vi, v in enumerate(sc['voices']):
        if wanted and vi not in wanted:
            continue
        text, approx = voice_to_text(v['notes'], sc['beats'], v.get('fifths', 0))
        if not text:
            continue
        if approx:
            approx_voices.append(v['name'])
        text = drop_leading_rest_bars(text)
        parts = split_long(text) if count_notes(text) > MAX_NOTES else [text]
        multi = len([x for x in sc['voices'] if x['notes']]) > 1
        for pi, ptext in enumerate(parts):
            t = title + (f' – {v["name"]}' if multi else '') + (f' (Teil {pi + 1})' if len(parts) > 1 else '')
            out.append(dict(stimme=v['name'], teil=pi + 1, t=t[:60], s=ptext))
    if not out:
        raise ValueError('In dieser Datei wurden keine Noten gefunden.')
    if approx_voices:
        warn.append('Triolen oder sehr kurze Noten wurden angenähert (' + ', '.join(approx_voices) + ').')
    return title, out, warn + [r for r in sc.get('report', [])][:5]


# ---------------- Hauptprogramm ----------------
def main(eingang, site, out):
    import chorcrypt as cc
    PW = os.environ.get('CHOR_PASSWORT', '')
    if not PW:
        sys.exit('CHOR_PASSWORT fehlt.')
    if not os.path.exists(os.path.join(site, 'privkey.bin')):
        sys.exit('Im Branch „site“ fehlt privkey.bin – bitte zuerst „Stücke einsingen“ einmal laufen lassen.')
    key, salt = cc.site_key(site, PW)
    priv = cc.site_keypair(site, key, salt)
    state_p = os.path.join(site, 'lk', 'state.bin')
    state = {}
    if os.path.exists(state_p):
        try:
            state = json.loads(cc.decrypt_with_password(open(state_p, 'rb').read(), PW))
        except Exception as e:
            print('Alter Stand nicht lesbar, baue neu:', e)
    new_state, classes = {}, collections.defaultdict(list)
    tmp = tempfile.mkdtemp()
    files = []
    if os.path.isdir(eingang):
        for k in sorted(os.listdir(eingang)):
            d = os.path.join(eingang, k)
            if os.path.isdir(d) and re.fullmatch(r'[a-z0-9]{2,16}', k):
                files += [(k, f, os.path.join(d, f)) for f in sorted(os.listdir(d)) if f.endswith('.lkenc')]
    for k, f, p in files:
        fid = f[:-6]
        blob = open(p, 'rb').read()
        h = hashlib.sha1(blob).hexdigest()[:16]
        uid = f'{k}/{fid}'
        if uid in state and state[uid].get('h') == h:
            entry = state[uid]
            print('unverändert:', uid)
        else:
            print('lese:', uid, flush=True)
            entry = dict(h=h, lehrkraft=k, stueck=fid)
            try:
                env = json.loads(cc.pk_decrypt(blob, priv))
                entry.update(klasse=norm_code(env.get('klasse')), bereiche=[b for b in env.get('bereiche', []) if b in ('sing', 'blas', 'allg')] or ['sing', 'blas', 'allg'],
                             modul=env.get('modul') if env.get('modul') in ('noten', 'auswendig') else 'noten',
                             datei=(env.get('datei') or '')[:80], zeit=env.get('zeit') or fid[:12])
                d = tempfile.mkdtemp(dir=tmp)
                try:
                    title, mels, warn = convert(env, d)
                    entry.update(titel=title[:60], melodien=mels, hinweise=warn)
                except ValueError as e:
                    entry.update(titel=(env.get('titel') or env.get('datei') or 'Stück')[:60], fehler=str(e))
                except Exception as e:
                    print('   FEHLER:', repr(e))
                    entry.update(titel=(env.get('titel') or env.get('datei') or 'Stück')[:60], fehler='Beim Lesen der Noten ist ein Fehler aufgetreten.')
            except Exception as e:
                print('   nicht entschlüsselbar:', e)
                entry.update(fehler='Die Datei konnte nicht geöffnet werden.')
        new_state[uid] = entry
        if len(norm_code(entry.get('klasse'))) >= 6:
            classes[entry['klasse']].append(entry)
    # Ausgabe
    lk = os.path.join(out, 'lk')
    shutil.rmtree(lk, ignore_errors=True)
    os.makedirs(lk)
    for code, entries in classes.items():
        ckey, cdir = class_keys(code)
        items = []
        for e in sorted(entries, key=lambda e: e.get('zeit', '')):
            base = dict(stueck=e['stueck'], lehrkraft=e['lehrkraft'], titel=e.get('titel', ''), bereiche=e.get('bereiche', []),
                        modul=e.get('modul', 'noten'), zeit=e.get('zeit', ''), datei=e.get('datei', ''))
            if e.get('fehler'):
                items.append(dict(base, fehler=e['fehler']))
            else:
                items.append(dict(base, hinweise=e.get('hinweise', []), melodien=[
                    dict(id=f'lk_{e["lehrkraft"]}_{e["stueck"]}_{i}', t=m['t'], s=m['s'], stimme=m['stimme']) for i, m in enumerate(e['melodien'])]))
        os.makedirs(os.path.join(lk, cdir))
        payload = json.dumps(dict(v=1, stuecke=items), ensure_ascii=False).encode()
        open(os.path.join(lk, cdir, 'list.bin'), 'wb').write(lk_encrypt(payload, ckey))
        print(f'Klasse {code[:2]}…: {len(items)} Stück(e)')
    open(state_p.replace(site, out, 1), 'wb').write(cc.encrypt(json.dumps(new_state, ensure_ascii=False).encode(), key, salt))
    shutil.rmtree(tmp, ignore_errors=True)
    print(f'{len(files)} Datei(en), {len(classes)} Klasse(n).')


if __name__ == '__main__':
    main(*sys.argv[1:4])
