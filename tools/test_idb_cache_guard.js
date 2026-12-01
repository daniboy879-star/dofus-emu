/* Exercises the REAL compat-shim IndexedDB cache guard against the vendor race.
 *
 * The vendor's first-run static-data upgrade can call deleteDatabase while the
 * cache initialization transaction is still active. It nulls its current
 * database handle before the delete, so the transaction completion reads a null
 * objectStoreNames and the completion callback is later called twice.
 *
 * This sandbox proves the compatibility contract, not a reimplementation:
 *   node tools/test_idb_cache_guard.js
 */
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SHIM = path.resolve(__dirname, "../desktop/client/www/js/compat-shim.js");
const source = fs.readFileSync(SHIM, "utf8");

let passed = 0;
let failed = 0;
function check(name, ok, detail) {
  if (ok) {
    passed++;
    console.log("  [PASS] " + name);
  } else {
    failed++;
    console.error("  [FAIL] " + name + (detail ? " -- " + detail : ""));
  }
}

class FakeEventTarget {
  constructor() {
    this.listeners = Object.create(null);
  }
  addEventListener(type, fn) {
    if (typeof fn !== "function") return;
    if (!this.listeners[type]) this.listeners[type] = [];
    this.listeners[type].push(fn);
  }
  removeEventListener(type, fn) {
    const rows = this.listeners[type] || [];
    const at = rows.indexOf(fn);
    if (at >= 0) rows.splice(at, 1);
  }
  emit(type) {
    const event = { type: type, target: this, currentTarget: this };
    const rows = (this.listeners[type] || []).slice();
    for (const fn of rows) {
      try { fn.call(this, event); } catch (_) {}
    }
    const handler = this["on" + type];
    if (typeof handler === "function") {
      try { handler.call(this, event); } catch (_) {}
    }
  }
}

class FakeTransaction extends FakeEventTarget {
  constructor(db) {
    super();
    this.db = db;
    this.error = null;
    this.readyState = "active";
  }
}

class FakeDatabase {
  constructor(name) {
    this._name = name;
    this.transactions = [];
    this.closed = false;
  }
  get name() { return this._name; }
  transaction() {
    const tx = new FakeTransaction(this);
    this.transactions.push(tx);
    return tx;
  }
  close() {
    this.closed = true;
  }
}

class FakeFactory {
  constructor() {
    this.openCalls = [];
    this.deleteCalls = [];
  }
  open(name) {
    const req = new FakeEventTarget();
    req.result = new FakeDatabase(String(name));
    req.readyState = "pending";
    this.openCalls.push(req);
    return req;
  }
  deleteDatabase(name) {
    const req = new FakeEventTarget();
    req.result = undefined;
    req.error = null;
    req.readyState = "pending";
    this.deleteCalls.push({ name: String(name), request: req });
    return req;
  }
  databases() {
    return Promise.resolve([{ name: "enDataCache", version: 139 }]);
  }
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function main() {
  const posted = [];
  const noop = () => {};
  const element = {
    style: {}, appendChild: noop, removeChild: noop, addEventListener: noop,
    setAttribute: noop, querySelector: () => null, children: [], dataset: {}, src: ""
  };
  const factory = new FakeFactory();
  const responses = [];

  const win = {
    chrome: { webview: { postMessage: (message) => posted.push(message) } },
    location: { href: "https://dofus.local/standalone.html", origin: "https://dofus.local" },
    document: {
      createElement: () => element, body: element, head: element,
      addEventListener: noop, querySelector: () => null,
      getElementsById: () => [], getElementById: () => null
    },
    navigator: { userAgent: "Mozilla/5.0 (Linux; Android 10)", onLine: true },
    localStorage: { getItem: (key) => key === "client.main.staticdataversion" ? "1" : null,
                    setItem: noop, removeItem: noop },
    setTimeout: (fn, ms) => setTimeout(fn, ms),
    setInterval: () => 1,
    clearTimeout: (id) => clearTimeout(id),
    clearInterval: noop,
    console: { log: noop, warn: noop, error: noop },
    performance: { now: () => 0 },
    addEventListener: noop,
    removeEventListener: noop,
    fetch: (url) => {
      const response = {
        ok: true,
        status: 200,
        clone: () => ({
          json: () => Promise.resolve({
            assetsVersion: "3.3.11",
            staticDataVersion: "1.43.22",
            changedFiles: []
          })
        })
      };
      responses.push(url);
      return Promise.resolve(response);
    },
    XMLHttpRequest: function () { this.addEventListener = noop; },
    Image: function () { this.addEventListener = noop; },
    indexedDB: factory,
    IDBDatabase: FakeDatabase,
    IDBTransaction: FakeTransaction,
    URL, encodeURIComponent, decodeURIComponent, JSON, Math, Date, Object, Array,
    String, Number, Boolean, Promise, RegExp, Error, parseInt, parseFloat, escape
  };
  win.window = win;
  win.self = win;
  win.top = win;
  win.parent = win;
  win.globalThis = win;
  win.document.defaultView = win;
  win.document.documentElement = element;
  win.screen = { width: 1080, height: 2220 };
  win.HTMLElement = function () {};
  win.Event = function () {};
  win.CustomEvent = function () {};

  const sandbox = new Proxy(win, {
    has: () => true,
    get: (target, key) => (key in target ? target[key] : undefined)
  });
  vm.createContext(sandbox);
  vm.runInContext(source, sandbox, { filename: "compat-shim.js", timeout: 5000 });

  const guard = win.__compatShim && win.__compatShim.contracts["idb-cache-guard"];
  check("the cache guard binds before the vendor bundle", !!guard && guard.bound === 1,
        JSON.stringify(guard || null));

  // Open the cache database and let the guard's success listener observe it first.
  const openRequest = win.indexedDB.open("enDataCache");
  const db = openRequest.result;
  openRequest.emit("success");
  check("the opened cache database is tracked", db.name === "enDataCache",
        "name=" + db.name);

  // The version response is the vendor's signal that it will replace the cache.
  await win.fetch("https://dt-proxy-production-login.ankama-games.com/assetsVersions.json");
  await delay(0);

  check("a version replacement marks the database instead of clearing the vendor handle",
        db.name !== "enDataCache", "name=" + db.name);

  // Reproduce the vendor's handle lifetime around deleteDatabase.
  let vendorHandle = db;
  const tx = db.transaction("isCacheComplete", "readonly");
  const deferred = win.indexedDB.deleteDatabase("enDataCache");
  let successes = 0;
  let errors = 0;
  let blocked = 0;
  deferred.onsuccess = () => { successes++; };
  deferred.onerror = () => { errors++; };
  deferred.onblocked = () => { blocked++; };

  // This is the vendor comparison that used to null `h` before the delete.
  if (vendorHandle && vendorHandle.name === "enDataCache") vendorHandle = null;

  check("the native delete waits for the active cache transaction",
        factory.deleteCalls.length === 0, "delete calls=" + factory.deleteCalls.length);

  let handleAtCompletion = null;
  tx.oncomplete = () => { handleAtCompletion = vendorHandle; };
  tx.emit("complete");
  await delay(20);

  check("the transaction still sees a valid vendor handle",
        handleAtCompletion === db, "handle=" + String(handleAtCompletion));
  check("the delete starts only after the transaction completed",
        factory.deleteCalls.length === 1, "delete calls=" + factory.deleteCalls.length);
  check("the tracked connection is closed before replacement",
        db.closed === true);

  const nativeDelete = factory.deleteCalls[0];
  nativeDelete.request.emit("success");
  check("the replacement succeeds exactly once", successes === 1 && errors === 0,
        "successes=" + successes + " errors=" + errors);
  check("the vendor is not told that a safely deferred delete was blocked",
        blocked === 0, "blocked=" + blocked);

  // An unrelated database keeps the native API path and is not serialized.
  const beforeUnrelated = factory.deleteCalls.length;
  win.indexedDB.deleteDatabase("unrelatedData");
  check("unrelated database deletes remain native and immediate",
        factory.deleteCalls.length === beforeUnrelated + 1,
        "delete calls=" + factory.deleteCalls.length);

  console.log("\n" + passed + " passed, " + failed + " failed");
  console.log(failed ? "VERDICT: FAIL" : "VERDICT: PASS");
  process.exit(failed ? 1 : 0);
}

main().catch((error) => {
  console.error(error && error.stack ? error.stack : error);
  process.exit(1);
});
