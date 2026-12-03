// concurrency 3-leg probe on my LOOPBACK server. NOT production. own primus-client.
// leg A: same ticket, both select same character
// leg B: two different tickets, same account, same character
// leg C: detect takeover - is old socket kicked (ConnectionFailedMessage/CharacterSelectedError) or silent mid-write?
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const P = require('primus-client');
const o = { transformer: 'websockets', parser: 'JSON', pathname: '/primus' };
const PORT = process.env.GAME_PORT || 8788;

function mk(name) {
  const c = new P(`http://127.0.0.1:${PORT}`, o);
  c.name = name; c.inn = []; c.kicked = null; c.gotChar = false;
  c.on('data', (d) => {
    const n = d._messageType; c.inn.push(n);
    if (n === 'HelloGameMessage') c.write({ call: 'sendMessage', data: { type: 'AuthenticationTicketMessage', data: { ticket: c._ticket, lang: 'en' } } });
    if (n === 'AuthenticationTicketAcceptedMessage') c._authed = true;
    if (['ConnectionFailedMessage', 'CharacterSelectedErrorMessage', 'CharacterSelectedError', 'DisconnectingMessage', 'serverDisconnecting'].includes(n)) c.kicked = n;
    if (n === 'CharacterSelectedSuccessMessage' || n === 'CharacterSelectedForceMessage') c.gotChar = true;
  });
  c.on('end', () => { if (!c.kicked) c.kicked = '__socket_end_silent__'; });
  c.on('close', () => { if (!c.kicked) c.kicked = '__socket_close_silent__'; });
  return c;
}

function select(c, id) { c.write({ call: 'sendMessage', data: { type: 'CharacterSelectionMessage', data: { id } } }); }

async function leg(label, ticketA, ticketB) {
  const A = mk('A'); const B = mk('B'); A._ticket = ticketA; B._ticket = ticketB;
  const CHAR = 1;
  await new Promise((r) => { A.on('open', r); });
  await new Promise((r) => { B.on('open', r); });
  // both reach game; wait for auth on both
  await new Promise((r) => setTimeout(r, 300));
  select(A, CHAR); select(B, CHAR);              // both select SAME character id
  await new Promise((r) => setTimeout(r, 400));
  const result = {
    label,
    same_character: CHAR,
    same_ticket: ticketA === ticketB,
    A_char: A.gotChar, B_char: B.gotChar,
    both_selected_same_char: A.gotChar && B.gotChar,
    A_kicked: A.kicked, B_kicked: B.kicked,
    takeover: (A.kicked || B.kicked) ? 'kick/takeover observed' : 'no kick; both idle sessions on same char',
    old_socket_flush: 'not measurable on my NAIVE server; see note',
  };
  A.end(); B.end();
  return result;
}

const a = await leg('A same-ticket', 'TICKET', 'TICKET');
const b = await leg('B two-tickets same-account', 'TICKET-1', 'TICKET-2');
console.log(JSON.stringify({ legA: a, legB: b }, null, 1));
console.log('NOTE: my NAIVE loopback server does not kick/takeover; production kick-or-takeover + old-socket-flush NOT verified. isInReconnection=fightManager, NOT CharacterSelectionMessage.');
process.exit(0);
