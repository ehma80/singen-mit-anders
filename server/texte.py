"""Liedtexte für den Texttrainer des Musiktrainers (musik.grammarbox.de).
Aus jedem eingesungenen Stück (song.json → score) wird pro Stimme der Text gebaut: Silben zu Wörtern, Zeilen nach
Satzzeichen, Abschnitte an längeren Pausen. Abschnitte, die mehrfach vorkommen, heißen „Refrain“.
Dazu kommen fertige Liedtexte aus noten/*.liedtext.json.pkenc (z. B. Stücke, die nicht eingesungen werden).
Ergebnis texte.json: [{id, titel, stimmen: [{name, text}]}] – auf der Seite verschlüsselt (texte.json.bin)."""
import re

GAP = 4.0  # Schläge ohne Text → neuer Abschnitt
VOC = re.compile(r"^(oh+|uh+|ah+|aw|ooh+|hooh+|dood|doo+|dum|bam|ba|da|la|na|wou|wo+|yeah|hey|mm+|hm+|sch+)[.,!?]*$", re.I)
_vocable = lambda w: bool(VOC.match(w))
FIX = {"schnenk'": "schenk'"}  # Druckfehler in Vorlagen


def _words(notes):
    """Silben → Liste von (Startschlag, Wort). Melisma-Noten ohne Text werden übersprungen."""
    out, cur, t0, last_end = [], '', None, None
    for n in notes:
        ly = (n.get('lyric') or '').strip()
        if not ly:
            continue
        ly = ly.replace('_', '').strip('-–')
        if not ly:
            continue
        if cur == '':
            t0 = n['t']
        cur += ly
        if not n.get('hyph'):
            out.append((t0, n['t'] + n.get('d', 1), FIX.get(cur, cur))); cur = ''
    if cur:
        out.append((t0, t0 + 1, cur))
    return out


def _lines(ws):
    """ws: [(start, end, wort)] eines Abschnitts → Zeilen: an Pausen (ab einem halben Schlag), Satzzeichen oder spätestens nach 12 Wörtern."""
    lines, cur = [], []
    for i, (t, end, w) in enumerate(ws):
        cur.append(w)
        nxt = ws[i + 1] if i + 1 < len(ws) else None
        gap = nxt[0] - end if nxt else 0
        if not nxt:
            break
        switch = all(_vocable(x) for x in cur) != _vocable(nxt[2])  # „uh oh“ nicht vor den Text kleben
        if switch and (gap >= 0.25 or all(_vocable(x) for x in cur)) \
                or (re.search(r"[.!?:;]['’\"”]?$", w) and len(cur) >= 2) or (re.search(r",['’\"”]?$", w) and len(cur) >= 4) \
                or (gap >= 0.5 and len(cur) >= (8 if all(_vocable(x) for x in cur) else 3)) or len(cur) >= 12:
            lines.append(cur); cur = []
    if cur:
        if lines and len(cur) <= 2 and not all(_vocable(x) for x in cur) and not all(_vocable(x) for x in lines[-1]):
            lines[-1] += cur
        else:
            lines.append(cur)
    return [' '.join(l) for l in lines]


def voice_text(notes, beats=4):
    words = _words(sorted(notes, key=lambda n: n['t']))
    if not words:
        return ''
    secs, cur, prev_end = [], [], None
    for t, end, w in words:
        if prev_end is not None and t - prev_end >= GAP * beats / 4 and cur:
            secs.append(cur); cur = []
        cur.append((t, end, w)); prev_end = end
    if cur:
        secs.append(cur)
    # ganz kurze Abschnitte („oh“) an den vorigen hängen
    for i in range(len(secs) - 1, 0, -1):
        if len(secs[i]) < 3:
            secs[i - 1] += secs.pop(i)
    # Abschnitte nur aus „oh“, „dood“ … sind kein Text zum Lernen
    secs = [s for s in secs if not all(_vocable(w) for _, _, w in s)]
    if not secs:
        return ''
    norm = lambda ws: re.sub(r'[^a-zäöüß0-9 ]', '', ' '.join(w for _, _, w in ws).lower())
    counts = {}
    for s in secs:
        counts[norm(s)] = counts.get(norm(s), 0) + 1
    out, n = [], 0
    for s in secs:
        if counts[norm(s)] > 1:
            name = 'Refrain'
        else:
            n += 1; name = f'Teil {n}'
        out.append(f'[{name}]\n' + '\n'.join(_lines(s)))
    return '\n\n'.join(out)


def from_score(sid, sc):
    stimmen = []
    for v in sc.get('voices', []):
        t = voice_text(v.get('notes', []), sc.get('beats', 4))
        if t:
            stimmen.append(dict(name=v.get('name') or f'Stimme {len(stimmen) + 1}', text=t))
    return dict(id=sid, titel=sc.get('title') or sid, stimmen=stimmen) if stimmen else None


def valid_extra(j, sid):
    """Fertiger Liedtext (z. B. aus dem Texttrainer-Editor): {titel, stimmen: [{name, text}]}."""
    if not isinstance(j, dict) or not isinstance(j.get('stimmen'), list):
        raise ValueError('kein Liedtext')
    st = [dict(name=str(s.get('name') or 'Stimme')[:40], text=str(s['text'])[:12000]) for s in j['stimmen'] if isinstance(s, dict) and str(s.get('text', '')).strip()]
    if not st:
        raise ValueError('leer')
    return dict(id=sid, titel=str(j.get('titel') or sid)[:60], stimmen=st)
