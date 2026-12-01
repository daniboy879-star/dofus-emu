/* Test for in-app Ankama CDN autoupdate detection and bridge in compat-shim.js
 *
 * Verifies that:
 * 1. window.loader desktop bridge exists and resolves check/download/update without error.
 * 2. When login fails with INCOMPATIBLE_BUILD_VERSION or INCOMPATIBLE_APP_VERSION,
 *    update-guard intercepts it and posts ANKAMA_UPDATE_REQUEST to the host.
 * 3. When openConfirmPopup is shown for an incompatible version, confirming triggers
 *    an ANKAMA_UPDATE_REQUEST.
 *
 * Run: node tools/test_cdn_autoupdate.js
 */
const fs = require("fs");
const vm = require("vm");
const path = require("path");

const SHIM = path.resolve(__dirname, "../desktop/client/www/js/compat-shim.js");
const src = fs.readFileSync(SHIM, "utf8");

let pass = 0, fail = 0;
function check(name, ok, detail) {
  if (ok) { pass++; console.log("  [PASS] " + name); }
  else { fail++; console.error("  [FAIL] " + name + (detail ? " -- " + detail : "")); }
}

function makeEnv() {
  const posted = [];
  const noop = () => {};
  const element = { style: {}, appendChild: noop, addEventListener: noop, setAttribute: noop,
                    removeChild: noop, querySelector: () => null, children: [], dataset: {}, src: "" };
  function Xhr() { this.addEventListener = noop; this.setRequestHeader = noop; this.send = noop; }
  Xhr.prototype = { open: noop, setRequestHeader: noop, send: noop, addEventListener: noop };

  const win = {
    chrome: { webview: { postMessage: (m) => posted.push(m) } },
    location: { href: "https://dofus.local/standalone.html", origin: "https://dofus.local", reload: noop },
    document: { createElement: () => element, body: element, head: element, addEventListener: noop,
                querySelector: () => null, getElementsById: () => [], getElementById: () => null },
    navigator: { userAgent: "Mozilla/5.0 (Linux; Android 10; SM-A515F)", onLine: true },
    localStorage: { getItem: () => null, setItem: noop, removeItem: noop },
    setTimeout: (fn) => setTimeout(fn, 0),
    setInterval: () => 1,
    clearTimeout: noop,
    clearInterval: noop,
    console: { log: noop, warn: noop, error: noop },
    performance: { now: () => 0 },
    addEventListener: noop, removeEventListener: noop, fetch: () => Promise.resolve({}),
    XMLHttpRequest: Xhr,
    Image: function () { this.addEventListener = noop; },
    URL, encodeURIComponent, decodeURIComponent, JSON, Math, Date, Object, Array, String, Number,
    Promise, RegExp, Error, Boolean, parseInt, parseFloat, escape
  };
  win.window = win; win.self = win; win.top = win; win.parent = win; win.globalThis = win;
  win.document.defaultView = win; win.document.documentElement = element;
  win.screen = { width: 1080, height: 2220 };
  win.HTMLElement = function () {}; win.Event = function () {}; win.CustomEvent = function () {};

  const sandbox = new Proxy(win, { has: () => true, get: (t, k) => (k in t ? t[k] : undefined) });
  vm.createContext(sandbox);
  vm.runInContext(src, sandbox);

  return { win, posted };
}

console.log("Running in-app CDN auto-update detection tests...");

// Test 1: window.loader exists and provides AppLoader seam
{
  const { win, posted } = makeEnv();
  check("window.loader bridge is initialized", !!win.loader && typeof win.loader.check === "function");
  win.loader.update();
  const updateReq = posted.find(p => p.includes("ANKAMA_UPDATE_REQUEST") && p.includes("LOADER_UPDATE"));
  check("window.loader.update() triggers ANKAMA_UPDATE_REQUEST", !!updateReq);
}

// Test 2: dofus.login error interception
{
  const { win, posted } = makeEnv();
  let loginCalled = false;
  const mockDofus = {
    disconnect: function () {},
    login: function (cb) {
      loginCalled = true;
      cb({ reason: "INCOMPATIBLE_BUILD_VERSION" });
    }
  };
  win.dofus = mockDofus;

  let callbackResult = null;
  win.dofus.login(function (err) {
    callbackResult = err;
  });

  check("dofus.login was executed", loginCalled);
  check("callback received error", callbackResult && callbackResult.reason === "INCOMPATIBLE_BUILD_VERSION");
  const loginUpdateReq = posted.find(p => p.includes("ANKAMA_UPDATE_REQUEST") && p.includes("INCOMPATIBLE_BUILD_VERSION"));
  check("login failure posted ANKAMA_UPDATE_REQUEST to host", !!loginUpdateReq);
}

// Test 3: openConfirmPopup update interception
{
  const { win, posted } = makeEnv();
  let userConfirmed = false;
  win.gui = {
    openConfirmPopup: function (opts) {
      if (opts && opts.cb) {
        opts.cb(true);
      }
    }
  };

  win.gui.openConfirmPopup({
    title: "Access Denied",
    message: "A new version of DOFUS Touch is available. The application will restart to update.",
    cb: function (ok) {
      userConfirmed = ok;
    }
  });

  check("confirm popup callback executed", userConfirmed);
  const popupReq = posted.find(p => p.includes("ANKAMA_UPDATE_REQUEST") && p.includes("CONFIRM_POPUP"));
  check("openConfirmPopup posted update notification to host", !!popupReq);
}

console.log(`\nResults: ${pass} passed, ${fail} failed`);
if (fail > 0) process.exit(1);
