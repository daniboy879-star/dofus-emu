// Minimal local-only Dofus Touch 1.75 testbed server — M0 (+ M3 policy) scaffold.
// Binds 127.0.0.1 ONLY. No traffic leaves the machine. NOT wire-compatible yet:
// see README / gate status. M1/M2 login+map are not implemented here.
import http from 'node:http';
import { Store } from './store.mjs';
import { identity, BUILD } from './identity.mjs';
import { setPolicy, currentPolicy, POLICIES } from './policy.mjs';

const HOST = '127.0.0.1';
const PORT = Number(process.env.PORT || 8787);
const STORE_FILE = process.env.STORE_FILE || new URL('../data/emulator.sqlite', import.meta.url).pathname;
const startedAt = new Date().toISOString();

const store = new Store(STORE_FILE);

function send(res, code, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' });
  res.end(body);
}

async function readBody(req) {
  const chunks = [];
  for await (const c of req) chunks.push(c);
  if (!chunks.length) return {};
  try { return JSON.parse(Buffer.concat(chunks).toString('utf8')); } catch { return {}; }
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, `http://${HOST}:${PORT}`);
  const path = url.pathname;

  try {
    // --- M0: verifiable local identity ---
    if (req.method === 'GET' && path === '/__identity') {
      return send(res, 200, identity({ storeFile: STORE_FILE, startedAt }));
    }
    if (req.method === 'GET' && (path === '/__policy' || path === '/__identity/policy')) {
      return send(res, 200, { policy: currentPolicy(), policies: POLICIES });
    }
    if (req.method === 'POST' && path === '/__policy') {
      const body = await readBody(req);
      return send(res, 200, { policy: setPolicy(String(body.policy || '').toUpperCase()) });
    }
    // reload-truth / persistence inspection
    if (req.method === 'GET' && path === '/__dump') {
      return send(res, 200, { at: Date.now(), entities: store.dump() });
    }

    // --- M3 smoke surface: exercise commit() over HTTP (local test only) ---
    if (req.method === 'POST' && path === '/__commit') {
      const body = await readBody(req);
      const entity = body.entity;            // [kind,id]
      const delta = body.delta ?? 1;
      const msgid = body.msgid ?? null;
      const policy = body.policy ?? currentPolicy();
      const out = await store.commit(
        entity,
        async (cur) => {
          const base = (cur && typeof cur.value === 'number') ? cur.value : 0;
          if (body.holdMs) await new Promise((r) => setTimeout(r, body.holdMs));
          return { value: base + delta, history: ((cur && cur.history) || []).concat([msgid || 'n']) };
        },
        policy,
        msgid,
      );
      return send(res, 200, { policy, result: out });
    }

    // --- M0: minimal local HAAPI stub (accept-anything; loopback only) ---
    if (req.method === 'GET' && path === '/config.json') {
      return send(res, 200, { haapi: { id: 18, hostname: '127.0.0.1', base: `http://${HOST}:${PORT}/json` }, webAuth: { clientId: 18 } });
    }
    if (req.method === 'GET' && path === '/json/Ankama/v5/Account/Account') {
      return send(res, 200, { accountId: 1, login: 'local', nickname: 'local' });
    }
    if (req.method === 'POST' && path === '/json/Ankama/v5/Api/CreateApiKey') {
      return send(res, 200, { key: 'local-api-key', account_id: 1, refresh_token: 'local-refresh' });
    }
    if (req.method === 'POST' && (path === '/json/Ankama/v5/Api/CreateToken' || path === '/json/Ankama/v5/Account/CreateToken')) {
      return send(res, 200, { token: 'local-ticket' });
    }
    if (req.method === 'GET' && path === '/json/Ankama/v5/Shield/SecurityCode') {
      return send(res, 200, { required: false });
    }
    if (req.method === 'POST' && (path === '/json/Ankama/v5/Shield/ValidateCode' || path === '/json/Ankama/v5/Shield/ValidateOtp')) {
      return send(res, 200, { ok: true });
    }

    // --- health ---
    if (req.method === 'GET' && path === '/__health') return send(res, 200, { ok: true, build: BUILD });

    return send(res, 404, { error: 'not found', path });
  } catch (e) {
    return send(res, 500, { error: String(e && e.message || e) });
  }
});

// Hard guard: never bind a non-loopback interface.
server.listen(PORT, HOST, () => {
  console.log(JSON.stringify({ listening: `http://${HOST}:${PORT}`, identity: identity({ storeFile: STORE_FILE, startedAt }) }));
});
