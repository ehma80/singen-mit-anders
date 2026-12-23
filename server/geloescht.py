"""Liedtexte, die Martin im Musiktrainer gelöscht hat (Lehrerverwaltung → Meine Musik-Bibliothek → Löschen → Liedtexte).
Der Musiktrainer kann nicht auf diese Seite schreiben. Er merkt sich Gelöschtes verschlüsselt in „Unsere Lieder“ auf dem
Webspace (sync.php, Code schul_lieder, Feld „geloescht“: ["ctext:<id>", …]) und zeigt es sofort nirgends mehr an.
Hier werden die Texte dann auch aus texte.json.bin und texttitles.json genommen: bei jedem Bau (ci_build.py) und jede Nacht
(.github/workflows/liedtexte.yml). Noten, Aufnahmen und die Dateien in noten/ bleiben unberührt.
Aufruf: CHOR_PASSWORT=… geloescht.py <site_dir>"""
import base64, json, os, re, sys, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import chorcrypt as cc
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SYNC_URL = os.environ.get('SCHUL_URL', 'https://grammarbox.de/musiktrainer/sync.php?code=schul_lieder')
ID = re.compile(r'^ctext:([A-Za-z0-9_.-]{1,60})$')
MERK = 'geloescht.json'  # letzter bekannter Stand, falls der Webspace beim nächsten Bau nicht antwortet


def _open(paket, key):
    """paket.enc im Format des Musiktrainers: base64('MTENC1' + iv(12) + AES-GCM), Schlüssel = Seiten-Schlüssel."""
    b = base64.b64decode(paket['enc'])
    if b[:6] != b'MTENC1':
        raise ValueError('unbekanntes Format')
    return json.loads(AESGCM(key).decrypt(b[6:18], b[18:], None))


def ids(site, key):
    """IDs der gelöschten Liedtexte. Ohne Verbindung gilt der letzte bekannte Stand."""
    p = os.path.join(site, MERK)
    try:
        req = urllib.request.Request(SYNC_URL, headers={'User-Agent': 'singen-mit-anders-build', 'Cache-Control': 'no-cache'})
        with urllib.request.urlopen(req, timeout=30) as r:
            paket = json.load(r).get('paket') or {}
        d = _open(paket, key) if paket.get('enc') else {}
        out = sorted({m.group(1) for m in (ID.match(str(x)) for x in d.get('geloescht') or []) if m})
    except Exception as e:
        print('Löschliste nicht abrufbar, letzter Stand gilt:', e)
        return set(json.load(open(p))) if os.path.exists(p) else set()
    if out or os.path.exists(p):
        json.dump(out, open(p, 'w'))
    return set(out)


def main(site):
    pw = os.environ['CHOR_PASSWORT']
    key, salt = cc.site_key(site, pw)
    tp = os.path.join(site, 'texte.json.bin')
    weg = ids(site, key)
    if not weg or not os.path.exists(tp):
        print('Nichts zu löschen.'); return
    texts = json.loads(cc.decrypt_with_password(open(tp, 'rb').read(), pw))
    rest = [t for t in texts if t['id'] not in weg]
    if len(rest) == len(texts):
        print('Nichts zu löschen.'); return
    open(tp, 'wb').write(cc.encrypt(json.dumps(rest, ensure_ascii=False).encode('utf-8'), key, salt))
    json.dump([dict(id=t['id'], titel=t['titel']) for t in rest], open(os.path.join(site, 'texttitles.json'), 'w'), ensure_ascii=False)
    print('Gelöschte Liedtexte entfernt:', len(texts) - len(rest))


if __name__ == '__main__':
    main(sys.argv[1])
