// server/src/m1.mjs — M1c handshake + M2 session/map on a REAL Primus server.
// LOOPBACK ONLY. No production. NOT yet verified against an UNMODIFIED Dofus
// Touch 1.75 client; verified against my own Primus test client. See status.
// No hardening; policy via server core (M3) untouched.
//
// Recorded 1.75 order (proto/contract.md + client/beautified):
//  L1 open->connecting; ProtocolRequired?; HelloConnect->login; ProtocolRequired?;
//     IdentificationSuccess(+WithLoginToken); (nickname); ServersList; ServerSelection;
//     SelectedServerData(_access) -> game; SelectedServerRefused
//  L2(game,_access/127.0.0.1) open->connecting; ProtocolRequired?; HelloGame->
//     AuthenticationTicket; AuthenticationTicketAccepted/Refused; CharactersList;
//     CharacterFirst/CharacterSelection; CharacterSelectedSuccess; CharacterSelectedForce?
//  BasicPing(client)->BasicPong{quiet} immediate. messageSequence batch.
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { Store } from './store.mjs';
import { identity } from './identity.mjs';
const require = createRequire(import.meta.url);
const Primus = require('primus');

const HOST = '127.0.0.1';
const LOGIN_PORT = Number(process.env.LOGIN_PORT || 8787);
const GAME_PORT = Number(process.env.GAME_PORT || 8788);
const STORE_FILE = process.env.STORE_FILE || 'server/data/emulator.sqlite';
const MSGIDS = JSON.parse(fs.readFileSync(path.resolve('msgids.json'), 'utf8'));

// inbound whitelist = names client accepts; outbound restricted to registry server names.
const SERVER_NAMES = new Set(Object.keys(MSGIDS.byName).filter((n) => MSGIDS.byName[n].direction === 'server').concat(['messageSequence']));
const store = new Store(STORE_FILE);
const startedAt = new Date().toISOString();
const policy = () => process.env.POLICY || 'NAIVE';

const notImplemented = new Set();
const dropped = new Set();

// === CONCURRENCY (step 1) ===
// Per-account active spark tracking. NAIVE policy: we do NOT kick first; a second
// concurrent connection on the same account is allowed. `ticket` (from
// AuthenticationTicketMessage) and `account` tracked; we log concurrency. We do
// NOT verify production behaviour. Same ticket OR two tickets both accepted here.
const accountSparks = new Map();   // account -> Set<spark>
const ticketUse = new Map();       // ticket -> count
function track(spark, account, ticket) {
  if (account) {
    let set = accountSparks.get(account); if (!set) { set = new Set(); accountSparks.set(account, set); }
    const before = set.size; set.add(spark);
    if (before >= 1) console.log(JSON.stringify({ event: 'concurrent_connection', account, prior: before, now: set.size, kicked_first: false, policy: policy() }));
  }
  if (ticket) { const n = (ticketUse.get(ticket) || 0) + 1; ticketUse.set(ticket, n); if (n > 1) console.log(JSON.stringify({ event: 'ticket_reuse', ticket: String(ticket).slice(0,8), uses: n })); }
  spark.on('end', () => { if (account) { const set = accountSparks.get(account); if (set) { set.delete(spark); } } });
}
// expose concurrency stats for probing
globalThis.__concurrency = { accountSparks, ticketUse };

function send(spark, name, data, via = '') {
  if (!SERVER_NAMES.has(name)) { dropped.add(name); console.log(JSON.stringify({ event: 'refuse_outbound_unknown', name, via })); return false; }
  spark.write({ _messageType: name, ...(data || {}) });
  return true;
}
function seq(spark, messages) { spark.write({ _messageType: 'messageSequence', sequence: messages }); }

const SALT = 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA';
const KEY = Array.from({ length: 32 }, () => 0);
const TICKET = 'local-ticket';
const CHAR = { _type: 'CharacterBaseInformations', id: 1, level: 1, name: 'Local', breed: 1, sex: false, entityLook: { _type: 'EntityLook', bonesId: 1, skins: [], indexedColors: [], scales: [], subentities: [] } };

function onPing(spark, payload) {
  // BasicPingMessage{quiet} client->server; reply BasicPongMessage{quiet} echoing `quiet`, immediately.
  const quiet = payload && payload.quiet;
  send(spark, 'BasicPongMessage', { quiet: !!quiet }, 'ping');
}

// ---- LOGIN connection ----
function wireLogin(primus, spark) {
  // `open` -> `connecting` is client->server; we accept. Then send exactly HelloConnect.
  // `ProtocolRequired` exists + is only LOGGED by the client; NOT required, and we do
  // NOT emit it (1.75 numeric version unknown; not inheriting Bolgrot 1594).
  send(spark, 'HelloConnectMessage', { salt: SALT, key: KEY }, 'login.hello');
  spark.on('data', (data) => {
    try {
      const call = data && data.call;
      if (call === 'sendMessage') {
        const type = data.data && data.data.type;
        const payload = data.data && data.data.data;
        if (type === 'BasicPingMessage') return onPing(spark, payload);
        if (type === 'ServerSelectionMessage') {
          // SelectedServerData -> SECOND listener on 127.0.0.1; never reuse one port.
          return send(spark, 'SelectedServerDataMessage', { serverId: 8787, address: HOST, port: GAME_PORT, canCreateNewCharacter: true, ticket: TICKET, _access: `ws://${HOST}:${GAME_PORT}/primus` }, 'serverselection');
        }
        if (!notImplemented.has(type)) notImplemented.add(type);
        console.log(JSON.stringify({ event: 'login_inbound_not_implemented', name: type }));
      } else if (call === 'login') {
        // `login` Primus-level {username,token,forcedAccount,salt,key}; NOT crypto. We accept anything (NAIVE).
        track(spark, String((data.data && data.data.username) || 'local'), null);
        send(spark, 'IdentificationSuccessMessage', { login: 'local', nickname: 'Local#0001', accountId: 1, communityId: 0, hasRights: false, secretQuestion: '', subscriptionEndDate: 0, wasAlreadyConnected: false, accountCreation: 0, hasConsoleRight: false }, 'login');
        send(spark, 'ServersListMessage', { servers: [{ _type: 'GameServerInformations', id: 8787, status: 3, completion: 0, isLocked: false, isNewPlayersAllowed: true, isSelectable: true }] }, 'login');
      } else if (call === 'connecting' || call === 'pingSession' || call === 'disconnecting') { /* ignore */ }
      else { if (!notImplemented.has(call)) notImplemented.add(call); }
    } catch (e) { console.log(JSON.stringify({ event: 'login_error', error: String(e) })); }
  });
}

// ---- GAME connection (second listener) ----
function wireGame(primus, spark) {
  // `ProtocolRequired` NOT emitted (only logged; 1.75 number unknown). `HelloGameMessage` drives auth.
  send(spark, 'HelloGameMessage', {}, 'game.hello');   // -> client sends AuthenticationTicketMessage
  spark.on('data', (data) => {
    try {
      const call = data && data.call;
      if (call === 'sendMessage') {
        const type = data.data && data.data.type;
        const payload = data.data && data.data.data;
        if (type === 'BasicPingMessage') return onPing(spark, payload);
        if (type === 'AuthenticationTicketMessage') {
          track(spark, String(spark._acct || 'local'), (payload && payload.ticket) || null);
          send(spark, 'AuthenticationTicketAcceptedMessage', {}, 'ticket');
          return send(spark, 'CharactersListMessage', { hasStartupActions: false, characters: [CHAR], characterSlots: 5 }, 'ticket');
        }
        if (type === 'CharacterFirstSelectionMessage' || type === 'CharacterSelectionMessage' || type === 'CharacterFirstSelection' ) {
          send(spark, 'CharacterSelectedSuccessMessage', { infos: CHAR }, 'select');
          send(spark, 'CharacterSelectedForceMessage', {}, 'select'); // present in client; harmless
          return m2(spark);
        }
        if (type === 'GameContextCreateRequestMessage') return send(spark, 'GameContextCreateMessage', { context: 1 }, 'm2');
        if (type === 'CharactersListRequestMessage') return send(spark, 'CharactersListMessage', { hasStartupActions: false, characters: [CHAR], characterSlots: 5 }, 'm2');
        if (type === 'CharacterSelectedForceReadyMessage') { /* client answered forced selection */ return; }
        if (!notImplemented.has(type)) notImplemented.add(type);
        console.log(JSON.stringify({ event: 'game_inbound_not_implemented', name: type }));
      } else if (call === 'connecting' || call === 'pingSession' || call === 'disconnecting') { /* ignore */ }
      else { if (!notImplemented.has(call)) notImplemented.add(call); }
    } catch (e) { console.log(JSON.stringify({ event: 'game_error', error: String(e) })); }
  });
}

// M2 — session & map
function m2(spark) {
  seq(spark, [
    { _messageType: 'GameContextCreateMessage', context: 1 },
    { _messageType: 'CurrentMapMessage', mapId: 1, mapKey: 'local' },
    { _messageType: 'MapComplementaryInformationsDataMessage', subAreaId: 0, mapId: 1, houses: [], actors: [], interactiveElements: [], statedElements: [], obstacles: [], fights: [], tacticalModeId: 0, instantiated: 0, parallel: false, heroRestrictions: {}, coloredCells: [] },
    { _messageType: 'CharacterStatsListMessage', stats: {} },
    { _messageType: 'InventoryContentMessage', objects: [], kamas: 0 },
    { _messageType: 'SpellListMessage', spellPrevisualization: false, spells: [] },
    { _messageType: 'ShortcutBarContentMessage', entityId: 1, entityType: 1, barType: 0, shortcuts: [] },
    { _messageType: 'KamasUpdateMessage', kamasTotal: 0, gameMode: 0 }, // field sourced (handler reads kamasTotal)
    { _messageType: 'BasicTimeMessage', timestamp: Math.floor(Date.now() / 1000), timezoneOffset: 0 },
    { _messageType: 'TrustStatusMessage', trusted: true },
    { _messageType: 'ServerSettingsMessage', lang: 'en', community: 0, gameType: 0 },
    { _messageType: 'ServerOptionalFeaturesMessage', features: [] },
  ]);
}

function listen(port, wire) {
  const httpServer = http.createServer((req, res) => { res.writeHead(404); res.end(); });
  const primus = new Primus(httpServer, { transformer: 'websockets', parser: 'JSON', pathname: '/primus' });
  // also serve primus client at /build/primus.js like the real client expects
  const lib = primus.library();
  httpServer.removeAllListeners('request');
  httpServer.on('request', (req, res) => {
    if ((req.url || '').endsWith('/build/primus.js') || (req.url || '').endsWith('/primus/primus.js')) { res.writeHead(200, { 'content-type': 'application/javascript' }); return res.end(lib); }
    res.writeHead(404); res.end();
  });
  primus.on('connection', (spark) => wire(primus, spark));
  httpServer.listen(port, HOST);
  return primus;
}

listen(LOGIN_PORT, wireLogin);
listen(GAME_PORT, wireGame);

// M0-style status
console.log(JSON.stringify({ listening: { login: `${HOST}:${LOGIN_PORT}`, game: `${HOST}:${GAME_PORT}` }, policy: policy(), identity: identity({ storeFile: STORE_FILE, startedAt }), serverNames: SERVER_NAMES.size }));
setInterval(() => { /* keep */ }, 1 << 30);
