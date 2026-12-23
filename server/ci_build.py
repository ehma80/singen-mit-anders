"""GitHub Actions: sing every piece in noten/ that is new or changed, remove deleted ones, rebuild the page.
With CHOR_PASSWORT set, uploads are expected as *.enc (encrypted in the app's Chorleitung area) and every
generated file is stored encrypted (*.bin), so the public repository reveals neither notes nor recordings.
Usage: ci_build.py <noten_dir> <site_dir> <upload_url>"""
import sys, os, re, json, hashlib, shutil, tempfile, tarfile, io
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_library as bl
import chorcrypt as cc
import texte as tx
import geloescht

noten, site, upload_url = sys.argv[1], sys.argv[2], (sys.argv[3] if len(sys.argv) > 3 else '')
PW = os.environ.get('CHOR_PASSWORT', '')
os.makedirs(os.path.join(site, 'songs'), exist_ok=True)
key = salt = None
priv = None
if PW:
    key, salt = cc.site_key(site, PW)
    priv = cc.site_keypair(site, key, salt)  # public-key drop box (pubkey.pem) for *.pkenc files
libp = os.path.join(site, 'library.json')
if PW and os.path.exists(libp + '.bin'):
    open(libp, 'wb').write(cc.decrypt_with_password(open(libp + '.bin', 'rb').read(), PW))
lib = json.load(open(libp)) if os.path.exists(libp) else []
have = {x['id']: x for x in lib}
wanted = {}
AUDIO = {'.mp3': 'audio/mpeg', '.m4a': 'audio/mp4', '.aac': 'audio/aac', '.wav': 'audio/wav'}
aufn = {}  # Aufnahmen zum Anhören (noten/<Lied>.mp3.enc/.pkenc) → site/aufnahmen/<id>.bin, verschlüsselt wie alles andere
extra_texts = []  # fertige Liedtexte für den Texttrainer (noten/*.liedtext.json.pkenc oder .enc)
tmp = tempfile.mkdtemp()
for f in sorted(os.listdir(noten)):
    fl = f.lower()
    src = os.path.join(noten, f)
    if '.liedtext.json' in fl:
        tid = re.sub(r'[^a-z0-9]+', '-', f[:fl.index('.liedtext.json')].lower()).strip('-') or 'lied'
        try:
            raw = open(src, 'rb').read()
            if fl.endswith('.pkenc'):
                raw = cc.pk_decrypt(raw, priv) if priv else None
            elif fl.endswith('.enc'):
                raw = cc.decrypt_with_password(raw, PW) if PW else None
            if raw is None:
                print('Übersprungen (kein CHOR_PASSWORT gesetzt):', f); continue
            extra_texts.append(tx.valid_extra(json.loads(raw.decode('utf-8')), 'text-' + tid)); print('Liedtext:', f)
        except Exception as e:
            print('FEHLER: Liedtext nicht lesbar', f, e)
        continue
    inner = fl[:-4] if fl.endswith('.enc') else fl[:-6] if fl.endswith('.pkenc') else fl
    ext = os.path.splitext(inner)[1]
    if ext in AUDIO:
        if not PW:
            print('Übersprungen (Aufnahmen nur mit CHOR_PASSWORT):', f); continue
        base = os.path.splitext(f[:len(inner)])[0]
        aid = re.sub(r'[^a-z0-9]+', '-', base.lower()).strip('-') or 'aufnahme'
        aufn[aid] = (base, AUDIO[ext], src, fl)
        continue
    if fl.endswith('.enc'):
        if not PW:
            print('Übersprungen (kein CHOR_PASSWORT gesetzt):', f); continue
        name = f[:-4]
        try:
            plain = cc.decrypt_with_password(open(src, 'rb').read(), PW)
        except Exception:
            print('FEHLER: falsches Passwort für', f); continue
        src_plain = os.path.join(tmp, name); open(src_plain, 'wb').write(plain)
    elif fl.endswith('.pkenc'):  # encrypted to the site's public key: a sheet-music file or a finished song bundle (.tar)
        if not priv:
            print('Übersprungen (kein CHOR_PASSWORT gesetzt):', f); continue
        name = f[:-6]
        try:
            plain = cc.pk_decrypt(open(src, 'rb').read(), priv)
        except Exception:
            print('FEHLER: nicht lesbar', f); continue
        src_plain = os.path.join(tmp, name); open(src_plain, 'wb').write(plain)
    elif fl.endswith(('.pdf', '.xml', '.musicxml', '.mxl')):
        name, src_plain = f, src
    else:
        continue
    base = name[:-4] if name.lower().endswith('.tar') else os.path.splitext(name)[0]
    sid = re.sub(r'[^a-z0-9]+', '-', base.lower()).strip('-') or 'stueck'
    h = hashlib.sha1(open(src_plain, 'rb').read()).hexdigest()[:12]  # of the content, so re-encrypting the same piece changes nothing
    wanted[sid] = (name, h, src_plain)
# im Musiktrainer gelöschte Lieder nicht wieder einsingen; ihr Liedtext bleibt, bis er selbst gelöscht wird
weg = geloescht.ids(site, key) if PW else set()
alte_texte = []
if any(x.startswith('chor:') for x in weg):
    wanted = {k: v for k, v in wanted.items() if 'chor:' + k not in weg}
    ap = os.path.join(site, 'aufnahmen.json')
    al = {x['id']: x for x in (json.load(open(ap)) if os.path.exists(ap) else [])}
    aufn = {k: v for k, v in aufn.items() if not geloescht.aufnahme_weg(k, al.get(k), weg)}
    tb = os.path.join(site, 'texte.json.bin')
    if os.path.exists(tb):
        alte_texte = [t for t in json.loads(cc.decrypt_with_password(open(tb, 'rb').read(), PW)) if 'chor:' + t['id'] in weg]
failed = []
for sid, (name, h, src_plain) in wanted.items():
    done = os.path.exists(os.path.join(site, 'songs', sid, 'song.json' + ('.bin' if PW else '')))
    if sid in have and have[sid].get('source') == h and done:
        print('unverändert:', name); continue
    print('singe ein:', name, flush=True)
    shutil.rmtree(os.path.join(site, 'songs', sid), ignore_errors=True)
    try:
        if src_plain.lower().endswith('.tar'):  # finished song (already sung): just unpack and register
            d = os.path.join(site, 'songs', sid); os.makedirs(d)
            with tarfile.open(src_plain) as t:
                for m in t.getmembers():
                    n = m.name[2:] if m.name.startswith('./') else m.name
                    if m.isfile() and '/' not in n and not n.startswith('.'):
                        open(os.path.join(d, n), 'wb').write(t.extractfile(m).read())
            sc = json.load(open(os.path.join(d, 'song.json')))['score']
            lib = json.load(open(libp)) if os.path.exists(libp) else []
            lib = [x for x in lib if x['id'] != sid] + [dict(id=sid, title=sc['title'], voices=[v['name'] for v in sc['voices']], measures=sc['measures'], source=h)]
            json.dump(lib, open(libp, 'w'), ensure_ascii=False, indent=1)
        else:
            bl.add_song(site, src_plain, sid, source=h)
        if PW:
            cc.encrypt_tree(os.path.join(site, 'songs', sid), key, salt)
    except Exception as e:
        print('FEHLER bei', name, ':', e); failed.append(name)
lib = json.load(open(libp)) if os.path.exists(libp) else []
for x in list(lib):
    if x['id'] not in wanted:
        print('entfernt:', x['id']); shutil.rmtree(os.path.join(site, 'songs', x['id']), ignore_errors=True); lib.remove(x)
json.dump(lib, open(libp, 'w'), ensure_ascii=False, indent=1)
# Öffentliche Titelliste (nur Titel und Stimmen, keine Noten/Aufnahmen) für die Startseite des Singtrainers
json.dump([dict(id=x['id'], title=x['title'], voices=x.get('voices', [])) for x in lib], open(os.path.join(site, 'titles.json'), 'w'), ensure_ascii=False)
# Liedtexte für den Texttrainer des Musiktrainers: aus jedem Stück pro Stimme + fertige Liedtexte
texts = []
for x in lib:
    sp = os.path.join(site, 'songs', x['id'], 'song.json')
    try:
        if os.path.exists(sp + '.bin') and PW:
            j = json.loads(cc.decrypt_with_password(open(sp + '.bin', 'rb').read(), PW))
        elif os.path.exists(sp):
            j = json.load(open(sp))
        else:
            continue
        t = tx.from_score(x['id'], j['score'])
        if t:
            texts.append(t)
    except Exception as e:
        print('Liedtext von', x['id'], 'nicht erstellt:', e)
texts += extra_texts
texts = [t for t in alte_texte + texts if 'ctext:' + t['id'] not in weg]  # im Musiktrainer gelöschte Liedtexte nicht wieder aufnehmen
tp = os.path.join(site, 'texte.json')
for old in (tp, tp + '.bin'):
    if os.path.exists(old):
        os.unlink(old)
if PW:
    open(tp + '.bin', 'wb').write(cc.encrypt(json.dumps(texts, ensure_ascii=False).encode('utf-8'), key, salt))
else:
    json.dump(texts, open(tp, 'w'), ensure_ascii=False)
# öffentliche Titelliste der Liedtexte (nur Titel, kein Text) für die Startseite des Musiktrainers
json.dump([dict(id=t['id'], titel=t['titel']) for t in texts], open(os.path.join(site, 'texttitles.json'), 'w'), ensure_ascii=False)
print('Liedtexte für den Texttrainer:', ', '.join(t['titel'] for t in texts) or '–')
# Aufnahmen: nur neu verschlüsseln, wenn sich die Datei geändert hat
ad = os.path.join(site, 'aufnahmen'); os.makedirs(ad, exist_ok=True)
ajp = os.path.join(site, 'aufnahmen.json')
alt = {x['id']: x for x in (json.load(open(ajp)) if os.path.exists(ajp) else [])}
alist = []
normt = lambda t: re.sub(r'[^a-z0-9äöüß]+', '', str(t).lower())
def song_score(sid):
    sp = os.path.join(site, 'songs', sid, 'song.json')
    try:
        if os.path.exists(sp + '.bin') and PW:
            return json.loads(cc.decrypt_with_password(open(sp + '.bin', 'rb').read(), PW))['score']
        if os.path.exists(sp):
            return json.load(open(sp))['score']
    except Exception as e:
        print('Noten für den Abgleich nicht lesbar:', sid, e)
    return None
for aid, (base, typ, src, fl) in sorted(aufn.items()):
    h = hashlib.sha1(open(src, 'rb').read()).hexdigest()[:12]
    out = os.path.join(ad, aid + '.bin')
    raw = None
    if not (alt.get(aid, {}).get('src') == h and os.path.exists(out)):
        try:
            raw = open(src, 'rb').read()
            raw = cc.pk_decrypt(raw, priv) if fl.endswith('.pkenc') else cc.decrypt_with_password(raw, PW)
            open(out, 'wb').write(cc.encrypt(raw, key, salt)); print('Aufnahme:', base)
        except Exception as e:
            print('FEHLER: Aufnahme nicht lesbar', base, e); continue
    entry = dict(id=aid, titel=base.replace('_', ' '), type=typ, src=h)
    # Gleiches Lied mit Noten? Dann automatisch Takt für Takt abgleichen (für mitlaufende Noten)
    song = next((x for x in lib if x['id'] == aid or normt(x['title']) == normt(base)), None)
    if song:
        key_sync = 'v2:' + h + ':' + str(song.get('source', ''))
        old = alt.get(aid, {})
        if old.get('sync_key') == key_sync and old.get('takte'):
            entry.update(lied=song['id'], takte=old['takte'], sync_key=key_sync)
        else:
            sc = song_score(song['id'])
            if sc:
                try:
                    import aufsync
                    if raw is None:
                        raw = cc.decrypt_with_password(open(out, 'rb').read(), PW)
                    tf = os.path.join(tmp, aid + os.path.splitext(fl.replace('.pkenc', '').replace('.enc', ''))[1])
                    open(tf, 'wb').write(raw)
                    pts, info = aufsync.sync(aufsync.load_audio(tf), sc, sc['tempo'], bool(sc.get('swing')), sc['measures'], sc.get('beats', 4))
                    entry.update(lied=song['id'], takte=[p[1] for p in pts], sync_key=key_sync)
                    print('Abgleich mit den Noten:', base, info)
                except Exception as e:
                    print('Abgleich nicht möglich:', base, e)
    alist.append(entry)
for f in os.listdir(ad):
    if f[:-4] not in aufn:
        os.unlink(os.path.join(ad, f)); print('Aufnahme entfernt:', f)
# öffentliche Liste (nur Namen, keine Töne) – der Musiktrainer zeigt damit „Aufnahme anhören“
json.dump(alist, open(ajp, 'w'), ensure_ascii=False)
if PW:
    open(libp + '.bin', 'wb').write(cc.encrypt(open(libp, 'rb').read(), key, salt))
    os.unlink(libp)
if not os.path.exists(os.path.join(site, 'count', '1.mp3')):  # spoken count-in words (not secret, stay unencrypted)
    import make_counts
    make_counts.make(site)
bl.write_page(site, upload_url, encrypted=bool(PW))
open(os.path.join(site, '.nojekyll'), 'w').close()
if failed:
    print('Nicht lesbar:', ', '.join(failed))
