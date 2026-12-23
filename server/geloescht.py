"""Liedtexte und Lieder zum Mitsingen, die Martin im Musiktrainer gelöscht hat (Lehrerverwaltung → Meine Musik-Bibliothek → Löschen).
Der Musiktrainer kann nicht auf diese Seite schreiben. Er merkt sich Gelöschtes verschlüsselt in „Unsere Lieder“ auf dem
Webspace (sync.php, Code schul_lieder, Feld „geloescht“: ["ctext:<id>", "chor:<id>", …]) und zeigt es sofort nirgends mehr an.
ctext = Liedtext für den Texttrainer, chor = Noten, Stimmen und Aufnahme (der Liedtext bleibt dann, bis er selbst gelöscht wird).
Hier wird es dann auch aus den veröffentlichten Dateien genommen: bei jedem Bau (ci_build.py) und jede Nacht
(.github/workflows/liedtexte.yml). Die Dateien in noten/ bleiben unberührt.
Aufruf: CHOR_PASSWORT=… geloescht.py <site_dir>"""
import base64, json, os, re, shutil, sys, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import chorcrypt as cc
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SYNC_URL = os.environ.get('SCHUL_URL', 'https://grammarbox.de/musiktrainer/sync.php?code=schul_lieder')
ID = re.compile(r'^(?:chor|ctext):[A-Za-z0-9_.-]{1,60}$')
MERK = 'geloescht.json'  # letzter bekannter Stand, falls der Webspace beim nächsten Bau nicht antwortet


def _open(paket, key):
    """paket.enc im Format des Musiktrainers: base64('MTENC1' + iv(12) + AES-GCM), Schlüssel = Seiten-Schlüssel."""
    b = base64.b64decode(paket['enc'])
    if b[:6] != b'MTENC1':
        raise ValueError('unbekanntes Format')
    return json.loads(AESGCM(key).decrypt(b[6:18], b[18:], None))


def ids(site, key):
    """Gelöschtes als {"ctext:<id>", "chor:<id>"}. Ohne Verbindung gilt der letzte bekannte Stand."""
    p = os.path.join(site, MERK)
    try:
        req = urllib.request.Request(SYNC_URL, headers={'User-Agent': 'singen-mit-anders-build', 'Cache-Control': 'no-cache'})
        with urllib.request.urlopen(req, timeout=30) as r:
            paket = json.load(r).get('paket') or {}
        d = _open(paket, key) if paket.get('enc') else {}
        out = sorted({str(x) for x in d.get('geloescht') or [] if ID.match(str(x))})
    except Exception as e:
        print('Löschliste nicht abrufbar, letzter Stand gilt:', e)
        return {x if ':' in x else 'ctext:' + x for x in json.load(open(p))} if os.path.exists(p) else set()
    if out or os.path.exists(p):
        json.dump(out, open(p, 'w'))
    return set(out)


def aufnahme_weg(aid, eintrag, weg):
    """Gehört die Aufnahme zu einem gelöschten Lied? Gleicher Dateiname wie die Noten oder beim Abgleich zugeordnet."""
    return 'chor:' + aid in weg or 'chor:' + str((eintrag or {}).get('lied', '')) in weg


def main(site):
    pw = os.environ['CHOR_PASSWORT']
    key, salt = cc.site_key(site, pw)
    weg = ids(site, key)
    if not weg:
        print('Nichts zu löschen.'); return
    n = 0
    lesen = lambda p: json.loads(cc.decrypt_with_password(open(p, 'rb').read(), pw))
    def schreiben(p, d):
        open(p, 'wb').write(cc.encrypt(json.dumps(d, ensure_ascii=False).encode('utf-8'), key, salt))
    offen = lambda name, d: json.dump(d, open(os.path.join(site, name), 'w'), ensure_ascii=False)
    # Liedtexte
    p = os.path.join(site, 'texte.json.bin')
    if os.path.exists(p):
        alt = lesen(p); neu = [t for t in alt if 'ctext:' + t['id'] not in weg]
        if len(neu) != len(alt):
            schreiben(p, neu); offen('texttitles.json', [dict(id=t['id'], titel=t['titel']) for t in neu]); n += len(alt) - len(neu)
    # Lieder zum Mitsingen: Noten, eingesungene Stimmen und Aufnahme
    p = os.path.join(site, 'library.json.bin')
    if os.path.exists(p):
        alt = lesen(p); raus = [x['id'] for x in alt if 'chor:' + x['id'] in weg]
        if raus:
            neu = [x for x in alt if x['id'] not in raus]
            schreiben(p, neu); offen('titles.json', [dict(id=x['id'], title=x['title'], voices=x.get('voices', [])) for x in neu])
            for sid in raus:
                shutil.rmtree(os.path.join(site, 'songs', sid), ignore_errors=True)
            n += len(raus)
    p = os.path.join(site, 'aufnahmen.json')
    if os.path.exists(p):
        alt = json.load(open(p)); neu = [a for a in alt if not aufnahme_weg(a['id'], a, weg)]
        if len(neu) != len(alt):
            offen('aufnahmen.json', neu)
            for a in alt:
                f = os.path.join(site, 'aufnahmen', a['id'] + '.bin')
                if a not in neu and os.path.exists(f):
                    os.unlink(f)
    print('Gelöschtes entfernt:', n)


if __name__ == '__main__':
    main(sys.argv[1])
