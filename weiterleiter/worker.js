/* Weiterleiter für den Musiktrainer (Cloudflare Worker, Gratis-Tarif)
   Nimmt Noten von Lehrkräften an und legt sie in GitHub ab: ehma80/singen-mit-anders → lehrkraefte/eingang/<kürzel>/
   Die Noten sind bereits im Browser der Lehrkraft verschlüsselt. Der Weiterleiter speichert selbst nichts.

   Einstellungen im Cloudflare-Dashboard (Worker → Settings → Variables and Secrets):
     LK_GEHEIMNIS  (Secret)  – dein Lehrkräfte-Geheimwort; damit erzeugst du in der App die Lehrkraft-Codes
     GITHUB_TOKEN  (Secret)  – GitHub-Schlüssel (fine-grained), nur für ehma80/singen-mit-anders, Contents: Read and write
     LK_GESPERRT   (Text, optional) – Kürzel, die nichts mehr hochladen dürfen, durch Komma getrennt
*/
const REPO = 'ehma80/singen-mit-anders', BRANCH = 'main', DIR = 'lehrkraefte/eingang';
const ORIGINS = ['https://musik.grammarbox.de', 'https://singtrainer.grammarbox.de', 'https://ehma80.github.io', 'https://lieder.grammarbox.de'];
const MAX_B64 = 14 * 1024 * 1024;          // ca. 10 MB Datei
const B32 = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';

async function signatur(secret, kuerzel) {
  const k = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const b = new Uint8Array(await crypto.subtle.sign('HMAC', k, new TextEncoder().encode('lk:' + kuerzel)));
  let s = ''; for (let i = 0; i < 8; i++) s += B32[b[i] & 31]; return s;
}
function zerlege(code) {
  const m = String(code || '').trim().toLowerCase().replace(/\s+/g, '').match(/^([a-z0-9]{2,16})-([a-z0-9]{8})$/);
  return m ? { kuerzel: m[1], sig: m[2].toUpperCase() } : null;
}
async function pruefe(env, code) {
  const c = zerlege(code);
  if (!c || !env.LK_GEHEIMNIS) return null;
  const gesperrt = String(env.LK_GESPERRT || '').toLowerCase().split(/[\s,;]+/).filter(Boolean);
  if (gesperrt.includes(c.kuerzel)) return null;
  const soll = await signatur(env.LK_GEHEIMNIS, c.kuerzel);
  let diff = 0; for (let i = 0; i < 8; i++) diff |= soll.charCodeAt(i) ^ c.sig.charCodeAt(i);
  return diff === 0 ? c.kuerzel : null;
}
function gh(env, path, opt = {}) {
  return fetch('https://api.github.com/repos/' + REPO + '/contents/' + path, { ...opt, headers: {
    'Authorization': 'Bearer ' + env.GITHUB_TOKEN, 'Accept': 'application/vnd.github+json', 'User-Agent': 'musiktrainer-weiterleiter',
    'X-GitHub-Api-Version': '2022-11-28', ...(opt.body ? { 'Content-Type': 'application/json' } : {}) } });
}
function antwort(obj, status, origin) {
  return new Response(JSON.stringify(obj), { status, headers: { 'Content-Type': 'application/json; charset=utf-8', ...cors(origin) } });
}
function cors(origin) {
  const ok = ORIGINS.includes(origin) || /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/.test(origin || '');
  return ok ? { 'Access-Control-Allow-Origin': origin, 'Access-Control-Allow-Methods': 'POST, OPTIONS', 'Access-Control-Allow-Headers': 'Content-Type', 'Vary': 'Origin' } : {};
}

export default {
  async fetch(req, env) {
    const origin = req.headers.get('Origin') || '';
    if (req.method === 'OPTIONS') return new Response(null, { status: 204, headers: cors(origin) });
    if (req.method === 'GET') return new Response('Musiktrainer-Weiterleiter läuft.', { headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
    if (req.method !== 'POST') return antwort({ fehler: 'Nicht erlaubt.' }, 405, origin);
    if (!env.GITHUB_TOKEN || !env.LK_GEHEIMNIS) return antwort({ fehler: 'Der Weiterleiter ist noch nicht fertig eingerichtet.' }, 500, origin);
    const was = new URL(req.url).pathname.replace(/^\/+|\/+$/g, '');
    let body;
    try { body = await req.json(); } catch (e) { return antwort({ fehler: 'Ungültige Anfrage.' }, 400, origin); }
    const kuerzel = await pruefe(env, body.code);
    if (!kuerzel) return antwort({ fehler: 'Dieser Lehrkraft-Code stimmt nicht.' }, 403, origin);

    if (was === 'pruefen') return antwort({ ok: true, kuerzel }, 200, origin);

    if (was === 'hochladen') {
      const daten = String(body.daten || '');
      if (!daten.startsWith('Q0hPUlBLMQ')) return antwort({ fehler: 'Die Datei ist nicht richtig verschlüsselt.' }, 400, origin);
      if (daten.length > MAX_B64) return antwort({ fehler: 'Die Datei ist zu groß (höchstens 10 MB).' }, 413, origin);
      const z = new Date().toISOString().replace(/\D/g, '').slice(0, 14);
      const id = z + '-' + Math.random().toString(36).slice(2, 6);
      const r = await gh(env, `${DIR}/${kuerzel}/${id}.lkenc`, { method: 'PUT', body: JSON.stringify({
        message: `Noten von ${kuerzel}`, content: daten, branch: BRANCH,
        committer: { name: 'musiktrainer-weiterleiter', email: 'musiktrainer-weiterleiter@users.noreply.github.com' } }) });
      if (!r.ok) return antwort({ fehler: 'GitHub hat die Datei nicht angenommen (' + r.status + ').' }, 502, origin);
      return antwort({ ok: true, id }, 200, origin);
    }

    if (was === 'liste') {
      const r = await gh(env, `${DIR}/${kuerzel}?ref=${BRANCH}`);
      if (r.status === 404) return antwort({ ok: true, ids: [] }, 200, origin);
      if (!r.ok) return antwort({ fehler: 'GitHub antwortet nicht (' + r.status + ').' }, 502, origin);
      const list = await r.json();
      return antwort({ ok: true, ids: list.filter(f => f.name.endsWith('.lkenc')).map(f => f.name.slice(0, -6)) }, 200, origin);
    }

    if (was === 'loeschen') {
      const id = String(body.id || '');
      if (!/^\d{14}-[a-z0-9]{1,8}$/.test(id)) return antwort({ fehler: 'Unbekanntes Stück.' }, 400, origin);
      const path = `${DIR}/${kuerzel}/${id}.lkenc`;
      const r = await gh(env, `${path}?ref=${BRANCH}`);
      if (r.status === 404) return antwort({ ok: true }, 200, origin);
      if (!r.ok) return antwort({ fehler: 'GitHub antwortet nicht (' + r.status + ').' }, 502, origin);
      const { sha } = await r.json();
      const d = await gh(env, path, { method: 'DELETE', body: JSON.stringify({ message: `Noten von ${kuerzel} entfernt`, sha, branch: BRANCH,
        committer: { name: 'musiktrainer-weiterleiter', email: 'musiktrainer-weiterleiter@users.noreply.github.com' } }) });
      if (!d.ok) return antwort({ fehler: 'Löschen hat nicht geklappt (' + d.status + ').' }, 502, origin);
      return antwort({ ok: true }, 200, origin);
    }
    return antwort({ fehler: 'Unbekannte Aktion.' }, 404, origin);
  }
};
