// The guest login was refused with the client's own popup
// `en[?ui.popup.accessDenied]` ("the Dofus access has been revoked"). The guard
// recorded it as a cooldown, the autopilot pressed three times, and then waited
// forever because the ban matcher only knew ban phrases — not the access-denied
// family. A denied account cannot be fixed by waiting, so it must read as a ban
// and the run must stop with "reset this slot for a fresh guest".
//
// This executes the real matcher from scripts/mobile-disguise.js against fake
// page text. "Server busy" must stay a cooldown: it is the one message where
// waiting and retrying is correct.

const fs = require('fs');
const path = require('path');

let pass = 0, fail = 0;
function check(name, ok, detail) {
    if (ok) { console.log('  [PASS] ' + name); pass++; }
    else { console.error('  [FAIL] ' + name + (detail ? ': ' + detail : '')); fail++; }
}

const pagePath = path.join(__dirname, '..', 'scripts', 'mobile-disguise.js');
const page = fs.readFileSync(pagePath, 'utf8');

function block(marker) {
    const at = page.indexOf(marker);
    if (at < 0) return null;
    const open = page.indexOf('{', at);
    let depth = 0;
    for (let i = open; i < page.length; i++) {
        if (page[i] === '{') depth++;
        else if (page[i] === '}') {
            depth--;
            if (depth === 0) return page.slice(at, i + 1);
        }
    }
    return null;
}

const atVar = page.match(/(?:var|let|const) _agentLoginBanAt\s*=\s*[^;]+;/);
const textVar = page.match(/(?:var|let|const) _agentLoginBanText\s*=\s*[^;]+;/);
const fn = block('const _agentLoginBan = function() {');
check('the ban matcher is present', !!fn && !!atVar && !!textVar);

// The verdict is persisted because the host reloads the page on LOGIN_ERROR:
// window.__dfLastAuth and the popup both disappear, and the next snapshot used to
// report banned:false while the server had already refused for good. The latch is
// extracted with the matcher so these checks run the real code.
const LATCH_START = "const _LOGIN_BAN_STORE = 'dofus.agent.loginBan.v1';";
const LATCH_END = '} catch (eExposeBan) {}';
function sliceInclusive(startMarker, endMarker) {
    const a = page.indexOf(startMarker);
    if (a < 0) return null;
    const b = page.indexOf(endMarker, a);
    if (b < 0) return null;
    return page.slice(a, b + endMarker.length);
}
const latch = sliceInclusive(LATCH_START, LATCH_END);
check('the persistent ban latch is present', !!latch);

const BAN_KEY = 'dofus.agent.loginBan.v1';
const GUEST_KEY = 'dofus.1';

let make = null;
if (fn && atVar && textVar && latch) {
    const code = [atVar[0], textVar[0], latch, fn].join('\n')
        + '\nreturn { ban: _agentLoginBan, note: _noteLoginBan, clear: _clearLoginBan };';
    make = function (text, cooldown, storage, guest) {
        const store = storage || {};
        const ls = {
            getItem: function (k) {
                return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null;
            },
            setItem: function (k, v) { store[k] = String(v); },
            removeItem: function (k) { delete store[k]; }
        };
        if (guest) {
            ls.setItem(GUEST_KEY, JSON.stringify({ 'all#guestAccount': guest }));
        }
        const win = { localStorage: ls };
        const api = new Function('document', '_loginCooldown', 'window', code)(
            {body: {innerText: text}}, function () { return cooldown || null; }, win);
        api.storage = store;
        api.window = win;
        return api;
    };
}

function run(text, cooldown, storage, guest) {
    try { return make(text, cooldown, storage, guest); }
    catch (e) { return {error: String(e)}; }
}

function verdict(text, cooldown, storage, guest) {
    const api = run(text, cooldown, storage, guest);
    if (api.error) return api;
    try { return api.ban(); } catch (e) { return {error: String(e)}; }
}

if (make) {
    const denied = verdict('en[?ui.popup.accessDenied]');
    check('the access-denied popup reads as a ban, not a wait',
          denied.banned === true, denied);
    const revoked = verdict('Your Dofus access has been revoked. Contact support.');
    check('the revoked-access wording reads as a ban', revoked.banned === true, revoked);
    const banned = verdict('Your account has been permanently banned. Sorry!');
    check('an explicit ban still reads as a ban', banned.banned === true, banned);
    const french = verdict('Votre compte a été banni définitivement.');
    check('the French ban wording still reads as a ban', french.banned === true, french);
    const busy = verdict('Server busy. Please try again later.');
    check('server busy stays a cooldown, never a ban', busy.banned !== true, busy);
    const normal = verdict('Choose your character.');
    check('an ordinary screen is not a ban', normal.banned !== true, normal);
    const empty = verdict('');
    check('an empty page is not a ban', empty.banned !== true, empty);
    check('the reported text carries the matched phrase',
          typeof denied.text === 'string' && /accessdenied/i.test(denied.text), denied.text);
    // The popup is gone after a reload, but the cooldown it armed persists with
    // its reason. That record is the same denial and must stop the loop too.
    const persisted = verdict('Choose your character.',
        {reason: 'en[?ui.popup.accessDenied]', remaining_s: 200});
    check('a persisted access-denied cooldown reads as a ban after a reload',
          persisted.banned === true, persisted);
    const persistedBusy = verdict('Choose your character.',
        {reason: 'server busy', remaining_s: 200});
    check('a persisted busy cooldown is still only a cooldown',
          persistedBusy.banned !== true, persistedBusy);

    // --- persistence across the LOGIN_ERROR reload ---
    const guestA = {login: '[GUEST]alpha', password: 'secret-alpha'};
    const storeA = {};
    const first = run('', null, storeA, guestA);
    first.window.__dfLastAuth = {status: 401, reason: 'BAN', host: 'haapi.ankama.com'};
    const authBan = first.ban();
    check('an auth 401 BAN for a guest is reported', authBan.banned === true, authBan);
    const rawBan = storeA[BAN_KEY];
    check('the auth ban is persisted for that guest',
          !!rawBan && rawBan.indexOf('[GUEST]alpha') >= 0, rawBan);
    check('the persisted record never contains the guest password',
          !!rawBan && rawBan.indexOf('secret-alpha') === -1, rawBan);

    // A new page instance, same storage, no popup and no __dfLastAuth: this is
    // exactly the state after the host reloads on LOGIN_ERROR.
    const reloaded = verdict('', null, storeA, guestA);
    check('the ban survives a reload with no popup and no auth response',
          reloaded.banned === true && reloaded.via === 'stored', reloaded);

    // The reload that follows LOGIN_ERROR briefly removes the guest account.
    // Keeping the record through that window is what stops the next press.
    const noGuest = verdict('', null, storeA, null);
    check('the ban survives the window where the guest is temporarily absent',
          noGuest.banned === true, noGuest);

    // A different guest means the slot was re-armed with a new identity; the old
    // verdict is not evidence about the new one.
    const guestB = verdict('', null, storeA, {login: '[GUEST]beta'});
    check('a different guest is not reported as banned',
          guestB.banned !== true, guestB);
    check('a different guest removes the stale record',
          storeA[BAN_KEY] === undefined, storeA[BAN_KEY]);

    // Entering the world proves the guest works: the record must not outlive it.
    const storeC = {};
    const entry = run('', null, storeC, guestA);
    entry.note({banned: true, reason: 'BAN', via: 'auth_response'});
    check('the record exists before a successful entry', !!storeC[BAN_KEY]);
    entry.clear();
    check('a successful world entry clears the record',
          storeC[BAN_KEY] === undefined && entry.ban().banned !== true);

    const busyStore = {};
    verdict('Server busy. Please try again later.', null, busyStore, guestA);
    check('server busy creates no ban record', busyStore[BAN_KEY] === undefined);

    const freshStore = {};
    const fresh = verdict('', null, freshStore, null);
    check('a fresh profile has no ban', fresh.banned !== true, fresh);

    // The popup path and the auth path are the same verdict to the caller.
    const domBan = verdict('Your account has been permanently banned.');
    check('the popup and the auth response agree on the verdict',
          domBan.banned === true && authBan.banned === true);
}

const autoPath = path.join(__dirname, '..', 'dofus-network', 'agent', 'autopilot.py');
const auto = fs.readFileSync(autoPath, 'utf8');
check('the autopilot stops on a denied login instead of pressing',
      /reports a permanent ban/.test(auto) && /reset this slot for a fresh guest/.test(auto));

console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
