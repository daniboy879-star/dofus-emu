/* Client compatibility shim -- the app-compat layer for Ankama's twice-weekly builds.
 *
 * WHY THIS EXISTS. Our patches used to be string replacements inside the vendor bundle
 * (tools/patch-engine.js). Every re-minify moves identifiers and reorders chunks, so a
 * replacement either missed silently or half-applied, and a half-applied loader is a black
 * screen -- 2026-11-04, build 3.3.11, where our own map-resilience patch called
 * window.dofus.disconnect("ASSET_MISSING") and killed the session the vendor loader would have
 * survived. Windows solved this class decades ago and never by editing the vendor binary: it
 * hooks at a named API boundary (shims), resolves implementations through a contract name rather
 * than an address (API sets), and if nothing matches the app just runs (fail open). This file is
 * that layer for the web client.
 *
 * THE RULES THIS LAYER IS HELD TO
 *  1. Bind to names, never to bytes. Property names survive minification because the code reads
 *     them by name (`dofus.disconnect`, `Config.MAP_PATH`); local variables do not. Every hook
 *     declares the names it needs and resolves them at runtime.
 *  2. Fail open. Unresolved contract -> that hook is skipped and counted. An unhooked client is
 *     degraded; a half-patched client is blank. Never be the blank one.
 *  3. Prove it fired. A hook is "bound" at install and "fired" when it intercepts something real.
 *     `bound=N fired=0` over a session means the hook is decorative, which is a finding, not a
 *     success. The old patch pipeline could not say this at all -- it reported only that the
 *     replacement text had been written.
 *  4. Nothing here may throw into the game. Every entry point is wrapped; a shim that breaks the
 *     client is worse than the bug it fixes.
 *
 * Loaded BEFORE build/script.js so the facade trap and the network observer are in place when the
 * vendor bundle runs. Reads its per-build policy from the table between the AUTO markers, which
 * tools/compat_probe.js generates and rewrites -- hand-editing that block is how the old pipeline
 * got its anchors in the first place.
 */
(function () {
  "use strict";

  if (window.__compatShim) return;
  var shim = {
    version: 1,
    contracts: {},        // id -> {bound, fired, skipped, note}
    build: null,
    mode: "unresolved",   // hooked | pristine | unresolved
    errors: []
  };
  window.__compatShim = shim;

  function report(text) {
    try {
      console.warn("[compat] " + text);
      if (window.chrome && window.chrome.webview && window.chrome.webview.postMessage) {
        window.chrome.webview.postMessage('{"type":"COMPAT_DIAG","text":"'
          + String(text).replace(/["\\]/g, "'") + '"}');
      }
    } catch (e) { /* reporting must never be the reason the client breaks */ }
  }

  function notifyHostUpdateRequest(reason) {
    try {
      report("Ankama update requested (reason=" + reason + ")");
      var capabilities = window.__DOFUS_HOST_CAPABILITIES;
      if ((!capabilities || capabilities.clientUpdate !== false)
          && window.chrome && window.chrome.webview && window.chrome.webview.postMessage) {
        window.chrome.webview.postMessage(JSON.stringify({
          type: "ANKAMA_UPDATE_REQUEST",
          reason: String(reason || "INCOMPATIBLE_BUILD_VERSION")
        }));
      } else if (typeof fetch === "function") {
        fetch("/__autoupdate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ reason: String(reason || "INCOMPATIBLE_BUILD_VERSION") })
        }).then(function (r) { return r.json(); }).then(function (data) {
          if (data && data.updated && window.location && typeof window.location.reload === "function") {
            window.location.reload();
          }
        }).catch(function () {});
      }
    } catch (e) {
      report("could not notify host of update request: " + e);
    }
  }

  // ---------------------------------------------------------------- per-build table

  /* BEGIN AUTO-RESOLVED TABLE -- rewritten by tools/compat_probe.js, do not hand-edit */
  var TABLE = {
    "builds": {
    "3.3.11_1h-,mO*yuB0Adnu4P-_1Fa9c2gqbLXKo": {
    "mode": "hooked",
    "verifiedAt": "2026-11-04T11:11:18",
    "bundleChars": 5362738,
    "bundleBytes": 5397933,
    "resolved": [
    "disconnect-guard",
    "map-observer"
    ],
    "unresolved": []
    }
    },
    "defaultMode": "pristine"
    };
  /* END AUTO-RESOLVED TABLE */

  // The build stamp is not told to us -- it appears in the asset URLs the client itself requests,
  // which the relay shim already sees. Reading it from a live URL keeps this working when Ankama
  // pushes a version we have never met.
  function buildFromUrl(url) {
    var m = /\/assets\/([0-9]+\.[0-9]+\.[0-9]+_[^\/]+)\//.exec(String(url || ""));
    return m ? m[1] : null;
  }

  // ---------------------------------------------------------------- contract registry

  // Each contract: names it requires, how to install once resolved, and a probe that can fail.
  // `required` is matched against the live object graph, not the bundle text -- the text check is
  // tools/compat_probe.js's job before the build is ever shipped.
  var CONTRACTS = [
    {
      id: "disconnect-guard",
      // Why: our own failure paths (and any future patch) name reasons the vendor never emits.
      // Tearing the session down for a self-inflicted reason is what turned a recoverable map
      // problem into a black screen on 3.3.11. The guard counts them and lets the client live.
      required: ["dofus.disconnect"],
      install: function (api) {
        var original = api.dofus.disconnect;
        if (typeof original !== "function") return false;
        // Bounded veto. `ASSET_MISSING` is the vendor's own vocabulary as well as our patch's, so
        // refusing it forever could park the client on a half-loaded world instead of failing
        // cleanly. Twice per session: enough to survive a self-inflicted hiccup, short enough that
        // a genuinely missing asset still disconnects the way the vendor intends.
        var VETO_BUDGET = 2;
        api.dofus.disconnect = function (reason) {
          var why = String(reason || "");
          var slot = shim.contracts["disconnect-guard"];
          slot.fired++;
          if (/^(ASSET_MISSING|LOADING_MAP_ERROR)/.test(why) && slot.vetoed < VETO_BUDGET) {
            slot.vetoed++;
            slot.selfKills++;
            report("refusing disconnect reason=" + why.slice(0, 60) + " veto=" + slot.vetoed
              + "/" + VETO_BUDGET + " -- the vendor loader survives this map; killing the session does not");
            return undefined;
          }
          if (/^(ASSET_MISSING|LOADING_MAP_ERROR)/.test(why)) {
            slot.budgetOut++;
            report("disconnect " + why.slice(0, 40) + " passed through: veto budget spent");
          }
          return original.apply(this, arguments);
        };
        return true;
      }
    },
    {
      id: "map-observer",
      // Why: "asset missing" used to be a verdict taken from inside the vendor loader. Observed at
      // the network seam it is a fact with a status code, a latency and a URL -- and the retry
      // policy can be changed without touching the bundle at all.
      required: ["XMLHttpRequest"],
      install: function () {
        if (!window.XMLHttpRequest || !window.XMLHttpRequest.prototype
            || typeof window.XMLHttpRequest.prototype.open !== "function") return false;
        var open = window.XMLHttpRequest.prototype.open;
        window.XMLHttpRequest.prototype.open = function (method, url) {
          var key = String(url || "");
          if (/\/(gfx\/)?maps\/[0-9-]+\.json/.test(key)) {
            shim.contracts["map-observer"].seen++;
            shim.lastMap = key.slice(-48);
            report("mapXHR open url=" + key.slice(0, 150));
            var xhr = this;
            var stamp = buildFromUrl(key);
            if (stamp && !TABLE.builds[stamp] && shim.build !== stamp) {
              shim.build = stamp;
              report("unlisted build " + stamp + " -> mode=" + TABLE.defaultMode
                + "; regenerating the table with tools/compat_probe.js --write");
            }
            xhr.addEventListener("loadend", function () {
              var ok = xhr.status >= 200 && xhr.status < 400;
              var obs = shim.contracts["map-observer"];
              if (ok) obs.ok++; else obs.failed++;
              // One success is worth reporting too, with the URL the answer actually came from:
              // it is the only way to tell "the relay served this" from "the host interceptor served
              // this" without guessing, and the two have different bugs.
              if (ok && obs.ok === 1) {
                var w = "";
                try { w = String(xhr.responseURL || ""); } catch (e2) { w = "<unreadable>"; }
                report("first map ok HTTP " + xhr.status + " cameFrom=" + w.slice(-80)
                  + " len=" + (xhr.responseText || "").length);
              }
              if (!ok) {
                // The fields the host cannot see from its own log: `responseURL` is EMPTY when
                // Chromium blocks a cross-origin response (CORS, mixed content, a failed preflight)
                // and non-empty when the answer arrived and carried a status. And the HOST of the
                // request is printed in full, because the tail alone cannot tell which of the three
                // responders (this shim, the host interceptor, the real CDN) was asked -- a request
                // that reaches none of them and still returns 0 is a different bug from one the
                // relay answered wrongly. Measured 2026-11-04: the map JSON appeared in neither the
                // relay's log nor the interceptor's, with responseURL empty.
                var where = "";
                try { where = String(xhr.responseURL || ""); } catch (e) { where = "<blocked>"; }
                report("map fetch HTTP " + xhr.status + " asked=" + key.slice(0, 96)
                  + " tail=" + key.slice(-30)
                  + " type=" + xhr.responseType
                  + " finalUrl=" + (where ? where.slice(-72) : "<empty: response discarded>")
                  + " len=" + (xhr.responseText || "").length);
              }
            });
          }
          return open.apply(this, arguments);
        };
        return true;
      }
    },
    {
      id: "idb-cache-guard",
      // Why: the first-run static-data upgrade can delete `enDataCache` while the
      // initialization transaction is still completing. The vendor nulls its current
      // database handle before `deleteDatabase`, then the old transaction completes and
      // dereferences that null handle. The result is two fatal errors: a null
      // `objectStoreNames` read and a callback that is invoked twice. This contract
      // stays at the named IndexedDB API boundary: it observes the version change,
      // marks the cache databases involved, and defers the actual delete until their
      // transactions have completed. Vendor bytes are never edited.
      required: ["indexedDB.open", "indexedDB.deleteDatabase", "fetch"],
      install: function () {
        if (window.__dfIdbCacheGuardInstalled) return true;
        var idb = window.indexedDB;
        if (!idb || typeof idb.open !== "function"
            || typeof idb.deleteDatabase !== "function") return false;

        var slot = state("idb-cache-guard");
        var nativeOpen = idb.open;
        var nativeDelete = idb.deleteDatabase;
        var dbStates = [];
        var pendingDeletes = Object.create(null);
        var versionKey = "client.main.staticdataversion";
        var nameMarker = "::df-delete-pending";

        function findDbState(db) {
          for (var i = 0; i < dbStates.length; i++) {
            if (dbStates[i].db === db) return dbStates[i];
          }
          return null;
        }

        function findDbStates(name) {
          var out = [];
          for (var i = 0; i < dbStates.length; i++) {
            if (dbStates[i].name === name) out.push(dbStates[i]);
          }
          return out;
        }

        function pendingKey(name) { return "n:" + String(name); }

        function cacheName(name) { return /DataCache$/.test(String(name || "")); }

        function restoreName(dbState) {
          if (!dbState || !dbState.patched) return;
          if (dbState.nameMode === "instance") {
            try {
              if (dbState.ownNameDescriptor) {
                Object.defineProperty(dbState.db, "name", dbState.ownNameDescriptor);
              } else {
                try { delete dbState.db.name; } catch (eDelete) {}
              }
            } catch (eRestore) {}
          }
          dbState.patched = false;
        }

        function patchName(dbState) {
          if (!dbState || dbState.patched) return false;
          var marker = dbState.name + nameMarker;
          try {
            dbState.ownNameDescriptor = Object.getOwnPropertyDescriptor(dbState.db, "name");
            Object.defineProperty(dbState.db, "name", {
              configurable: true,
              enumerable: dbState.ownNameDescriptor
                ? dbState.ownNameDescriptor.enumerable : true,
              get: function () { return marker; }
            });
            dbState.patched = true;
            dbState.nameMode = "instance";
            return true;
          } catch (eOwn) {
            // Some WebView builds expose a non-configurable database name. Fall back
            // to a delegating prototype getter; it still returns the real name for
            // every database except the one explicitly marked for replacement.
            try {
              var proto = Object.getPrototypeOf(dbState.db);
              var desc = proto && Object.getOwnPropertyDescriptor(proto, "name");
              if (!desc || typeof desc.get !== "function") return false;
              if (!proto.__dfIdbNameGuardInstalled) {
                Object.defineProperty(proto, "name", {
                  configurable: true,
                  enumerable: desc.enumerable,
                  get: function () {
                    var marked = findDbState(this);
                    return marked && marked.patched ? marked.marker : desc.get.call(this);
                  }
                });
                proto.__dfIdbNameGuardInstalled = true;
              }
              dbState.marker = marker;
              dbState.patched = true;
              dbState.nameMode = "prototype";
              return true;
            } catch (eProto) {
              return false;
            }
          }
        }

        function trackDb(db) {
          var name = "";
          try { name = String(db.name || ""); } catch (eName) { name = ""; }
          var dbState = {
            db: db, name: name, marker: name + nameMarker,
            transactions: [], deletePending: false, deleteStarted: false,
            patched: false, nameMode: ""
          };
          dbStates.push(dbState);
          if (cacheName(name) && pendingDeletes[pendingKey(name)]) {
            patchName(dbState);
          }
          return dbState;
        }

        function transactionDone(dbState, tx) {
          var at = dbState.transactions.indexOf(tx);
          if (at >= 0) dbState.transactions.splice(at, 1);
          if (slot.transactions > 0) slot.transactions--;
          if (dbState.deletePending && dbState.transactions.length === 0) {
            // Let the vendor's own `oncomplete` handler run while its database handle
            // is still valid. Closing in the same event turn would turn a successful
            // read into InvalidStateError.
            setTimeout(function () { beginDelete(dbState); }, 0);
          }
        }

        function trackTransaction(dbState, tx) {
          dbState.transactions.push(tx);
          slot.transactions++;
          var done = false;
          var finish = function () {
            if (done) return;
            done = true;
            transactionDone(dbState, tx);
          };
          try {
            tx.addEventListener("complete", finish, false);
            tx.addEventListener("abort", finish, false);
          } catch (eTx) {}
        }

        function deferredRequest() {
          var req = {
            readyState: "pending", result: undefined, error: null,
            source: null, transaction: null,
            onsuccess: null, onerror: null, onblocked: null
          };
          var listeners = {};
          req.addEventListener = function (type, fn) {
            if (typeof fn !== "function") return;
            if (!listeners[type]) listeners[type] = [];
            listeners[type].push(fn);
          };
          req.removeEventListener = function (type, fn) {
            var rows = listeners[type] || [];
            var at = rows.indexOf(fn);
            if (at >= 0) rows.splice(at, 1);
          };
          req.dispatch = function (type) {
            var event = { type: type, target: req, currentTarget: req };
            var handler = req["on" + type];
            if (typeof handler === "function") {
              try { handler.call(req, event); } catch (eHandler) {}
            }
            var rows = (listeners[type] || []).slice();
            for (var i = 0; i < rows.length; i++) {
              try { rows[i].call(req, event); } catch (eListener) {}
            }
          };
          return req;
        }

        function beginDelete(dbState) {
          if (!dbState || dbState.deleteStarted) return;
          dbState.deleteStarted = true;
          var matching = findDbStates(dbState.name);
          for (var i = 0; i < matching.length; i++) {
            try { matching[i].db.close(); } catch (eClose) {}
          }

          var nativeRequest = null;
          try {
            nativeRequest = nativeDelete.call(idb, dbState.name);
          } catch (eDelete) {
            if (dbState.request) {
              dbState.request.readyState = "done";
              dbState.request.error = eDelete;
              dbState.request.dispatch("error");
            }
            return;
          }
          try {
            nativeRequest.addEventListener("success", function () {
              slot.deletes++;
              delete pendingDeletes[pendingKey(dbState.name)];
              for (var j = 0; j < matching.length; j++) restoreName(matching[j]);
              if (dbState.request) {
                dbState.request.readyState = "done";
                dbState.request.result = nativeRequest.result;
                dbState.request.dispatch("success");
              }
            }, false);
            nativeRequest.addEventListener("error", function () {
              slot.deleteErrors++;
              if (dbState.request) {
                dbState.request.readyState = "done";
                dbState.request.error = nativeRequest.error;
                dbState.request.dispatch("error");
              }
            }, false);
            nativeRequest.addEventListener("blocked", function () {
              // `blocked` is not the vendor's error callback. Forwarding it makes the
              // upgrade fail while the deferred delete is still able to succeed, and
              // is the second half of the double-callback crash.
              slot.blocked++;
              report("IndexedDB cache delete is still blocked after the tracked transactions drained");
            }, false);
          } catch (eNative) {
            if (dbState.request) {
              dbState.request.readyState = "done";
              dbState.request.error = eNative;
              dbState.request.dispatch("error");
            }
          }
        }

        function armForVersion(current) {
          var stored = null;
          try {
            stored = window.localStorage && window.localStorage.getItem(versionKey);
          } catch (eStored) {}
          if (stored == null || stored === "") stored = "1";
          stored = String(stored).replace(/^"|"$/g, "");
          current = current == null ? "" : String(current);
          if (!current || current === stored) return Promise.resolve(false);

          var names = [];
          var listPromise = null;
          if (typeof idb.databases === "function") {
            try {
              listPromise = Promise.resolve(idb.databases()).then(function (rows) {
                if (rows && rows.length) {
                  for (var i = 0; i < rows.length; i++) {
                    var rowName = rows[i] && rows[i].name;
                    if (cacheName(rowName)) names.push(String(rowName));
                  }
                }
              }, function () {});
            } catch (eList) { listPromise = null; }
          }
          if (!listPromise) listPromise = Promise.resolve();
          return listPromise.then(function () {
            if (!names.length) {
              for (var i = 0; i < dbStates.length; i++) {
                if (cacheName(dbStates[i].name)) names.push(dbStates[i].name);
              }
            }
            var unique = [];
            for (var n = 0; n < names.length; n++) {
              if (unique.indexOf(names[n]) < 0) unique.push(names[n]);
            }
            for (var u = 0; u < unique.length; u++) {
              pendingDeletes[pendingKey(unique[u])] = true;
              var matches = findDbStates(unique[u]);
              for (var m = 0; m < matches.length; m++) {
                if (!patchName(matches[m])) {
                  slot.skipped++;
                  report("could not mark IndexedDB cache database " + unique[u]
                    + " for deferred replacement");
                }
              }
            }
            slot.armed++;
            report("static-data cache replacement armed for " + unique.length
              + " database(s); active transactions=" + slot.transactions);
            return unique.length > 0;
          });
        }

        // Track the database before the vendor's own `onsuccess` handler receives it.
        // Event listeners registered first run first, so the guard is armed before the
        // vendor can start the transaction that races the later delete.
        idb.open = function () {
          var request = nativeOpen.apply(this, arguments);
          try {
            request.addEventListener("success", function (event) {
              var db = event && event.target && event.target.result;
              if (db) trackDb(db);
            }, false);
          } catch (eOpen) {}
          return request;
        };

        var dbProto = window.IDBDatabase && window.IDBDatabase.prototype;
        if (dbProto && typeof dbProto.transaction === "function") {
          var nativeTransaction = dbProto.transaction;
          dbProto.transaction = function () {
            var tx = nativeTransaction.apply(this, arguments);
            var dbState = findDbState(this);
            if (dbState) trackTransaction(dbState, tx);
            return tx;
          };
        }

        idb.deleteDatabase = function (name) {
          name = String(name || "");
          if (!pendingDeletes[pendingKey(name)]) {
            return nativeDelete.apply(this, arguments);
          }
          var matches = findDbStates(name);
          if (!matches.length) return nativeDelete.apply(this, arguments);

          var dbState = matches[matches.length - 1];
          var req = deferredRequest();
          dbState.request = req;
          dbState.deletePending = true;
          slot.deferred++;
          if (dbState.transactions.length === 0) beginDelete(dbState);
          return req;
        };

        var nativeFetch = window.fetch;
        if (typeof nativeFetch === "function") {
          window.fetch = function (input, init) {
            var url = "";
            try { url = typeof input === "string" ? input : (input && input.url) || ""; }
            catch (eUrl) {}
            var promise = nativeFetch.apply(this, arguments);
            if (!/assetsVersions\.json/i.test(url) || !promise || typeof promise.then !== "function") {
              return promise;
            }
            return promise.then(function (response) {
              if (!response || response.ok === false || typeof response.clone !== "function") {
                return response;
              }
              var bodyPromise = null;
              try { bodyPromise = response.clone().json(); } catch (eJson) { bodyPromise = null; }
              if (!bodyPromise || typeof bodyPromise.then !== "function") return response;
              return bodyPromise.then(function (body) {
                var armPromise = null;
                try {
                  armPromise = armForVersion(body && body.staticDataVersion);
                } catch (eArm) { armPromise = Promise.resolve(false); }
                return Promise.resolve(armPromise).then(function () { return response; });
              }, function () { return response; });
            });
          };
        }

        window.__dfIdbCacheGuardInstalled = true;
        return true;
      }
    },
    {
      id: "update-guard",
      // Why: when Ankama publishes a CDN update, login attempts fail with
      // INCOMPATIBLE_BUILD_VERSION or bad version messages. The vendor loader in mobile
      // expects AppLoader to swap the bundle and reload; on desktop, this intercepts
      // the failure and instructs the C# host to fetch the new CDN bundle in place.
      required: ["dofus.login"],
      install: function (api) {
        var origLogin = api.dofus.login;
        if (typeof origLogin !== "function") return false;
        api.dofus.login = function (cb) {
          var wrappedCb = function (err, res) {
            if (err) {
              var r = String(err.reason || err._messageType || "");
              if (r === "INCOMPATIBLE_BUILD_VERSION" || r === "INCOMPATIBLE_APP_VERSION"
                  || r === "IdentificationFailedForBadVersionMessage" || /INCOMPATIBLE/i.test(r)) {
                shim.contracts["update-guard"].fired++;
                notifyHostUpdateRequest(r);
              }
            }
            if (typeof cb === "function") return cb.apply(this, arguments);
          };
          return origLogin.call(this, wrappedCb);
        };
        return true;
      }
    }
  ];

  function state(id) {
    if (!shim.contracts[id]) {
      shim.contracts[id] = { bound: 0, fired: 0, skipped: 0, seen: 0, ok: 0, failed: 0,
                             selfKills: 0, vetoed: 0, budgetOut: 0 };
    }
    return shim.contracts[id];
  }
  CONTRACTS.forEach(function (c) { state(c.id); });

  function resolve(names) {
    var found = {};
    for (var i = 0; i < names.length; i++) {
      var parts = names[i].split(".");
      var here = window;
      for (var j = 0; j < parts.length && here; j++) here = here[parts[j]];
      if (!here) return null;
      found[names[i]] = here;
    }
    return found;
  }

  function installAll(api) {
    var hooked = 0;
    CONTRACTS.forEach(function (c) {
      var slot = state(c.id);
      try {
        if (c.install(api || resolve(c.required))) {
          slot.bound = 1;
          hooked++;
        } else {
          slot.skipped = 1;
          report("contract " + c.id + " not installed: target shape changed");
        }
      } catch (e) {
        slot.skipped = 1;
        shim.errors.push(c.id + ": " + e);
        report("contract " + c.id + " threw during install (" + e + ") -- skipped, client continues");
      }
    });
    shim.mode = hooked ? "hooked" : "pristine";
    report("mode=" + shim.mode + " build=" + (shim.build || "unknown")
      + " contracts=" + JSON.stringify(shim.contracts));
    return hooked;
  }

  // The facade is created by the bundle (`window.dofus = i(34)`). Trapping the assignment is the
  // loader-resolution trick: we bind the moment the object exists, before any caller touches it,
  // which a post-hoc setTimeout cannot promise. Same technique the relay already uses for Config.
  var realDofus = window.dofus, trapped = false;
  function onFacade(value) {
    if (trapped || !value) return;
    trapped = true;
    installAll({ dofus: value, XMLHttpRequest: window.XMLHttpRequest });
  }
  try {
    Object.defineProperty(window, "dofus", {
      configurable: true,
      enumerable: true,
      get: function () { return realDofus; },
      set: function (value) { realDofus = value; try { onFacade(value); } catch (e) { shim.errors.push("trap:" + e); } }
    });
  } catch (e) {
    // A browser or an earlier script that owns the property differently: fall back to polling. The
    // fallback is worse (a window where the game runs unhooked) and it says so.
    shim.errors.push("trap-unavailable:" + e);
    report("facade trap unavailable (" + e + ") -- falling back to polling");
    var tries = 0;
    var timer = setInterval(function () {
      if (window.dofus) { clearInterval(timer); installAll(resolve(CONTRACTS[0].required) || {}); }
      else if (++tries > 600) { clearInterval(timer); shim.mode = "pristine"; report("facade never appeared; running pristine"); }
    }, 50);
  }

  // Contracts that need no facade install immediately (the network seam). Installed now so no
  // request is missed while the bundle is still loading.
  state("disconnect-guard");
  try {
    var net = CONTRACTS[1];
    if (!state("map-observer").bound) {
      if (net.install()) state("map-observer").bound = 1;
    }
  } catch (e) {
    shim.errors.push("map-observer:" + e);
    report("map observer skipped (" + e + ")");
  }
  // The IndexedDB lifecycle guard must be installed before the vendor bundle opens
  // its first cache database. It has no facade dependency, so bind it immediately.
  state("idb-cache-guard");
  try {
    var cacheGuard = null;
    for (var ci = 0; ci < CONTRACTS.length; ci++) {
      if (CONTRACTS[ci].id === "idb-cache-guard") { cacheGuard = CONTRACTS[ci]; break; }
    }
    if (cacheGuard && cacheGuard.install()) state("idb-cache-guard").bound = 1;
  } catch (e) {
    shim.errors.push("idb-cache-guard:" + e);
    report("IndexedDB cache guard skipped (" + e + ")");
  }
  if (!shim.build) {
    // The stamp is only knowable once a URL passes; the page itself carries it in the asset query.
    var tag = document.querySelector && document.querySelector("script[src*='script.js']");
    var v = tag && /[?&]v=([^&]+)/.exec(tag.src);
    shim.pageStamp = v ? v[1] : null;
  }

  // Provide desktop bridge for Ankama's AppLoader seam.
  // In official mobile clients, AppLoader downloads updates from manifest.json.
  // On desktop, the C# host manages the download and patching of the bundle.
  if (!window.loader) {
    window.loader = {
      _id: "source",
      manifest: { files: {} },
      check: function () {
        notifyHostUpdateRequest("LOADER_CHECK");
        return Promise.resolve(true);
      },
      download: function () {
        return Promise.resolve();
      },
      update: function () {
        notifyHostUpdateRequest("LOADER_UPDATE");
        return true;
      },
      reset: function () {
        try {
          localStorage.removeItem("source_manifest");
          localStorage.removeItem("source_last_update_files");
        } catch (e) {}
      }
    };
  }

  function hookGui(gui) {
    if (!gui || gui.__dfUpdateHooked) return;
    gui.__dfUpdateHooked = true;
    var origConfirm = gui.openConfirmPopup;
    if (typeof origConfirm === "function") {
      gui.openConfirmPopup = function (opts) {
        if (opts && opts.message && /incompatible|version|mise . jour/i.test(String(opts.message))) {
          report("openConfirmPopup detected for update: " + String(opts.message).slice(0, 80));
          notifyHostUpdateRequest("CONFIRM_POPUP");
          var origCb = opts.cb;
          opts.cb = function (confirmed) {
            if (confirmed) {
              report("User confirmed update; requesting host auto-update");
              notifyHostUpdateRequest("USER_CONFIRMED");
            }
            if (typeof origCb === "function") return origCb.apply(this, arguments);
          };
        }
        return origConfirm.apply(this, arguments);
      };
    }
  }

  var realGui = window.gui;
  try {
    Object.defineProperty(window, "gui", {
      configurable: true,
      enumerable: true,
      get: function () { return realGui; },
      set: function (val) {
        realGui = val;
        try { hookGui(val); } catch (e) {}
      }
    });
  } catch (e) {
    var gTimer = setInterval(function () {
      if (window.gui) { hookGui(window.gui); clearInterval(gTimer); }
    }, 200);
  }

  if (window.chrome && window.chrome.webview && window.chrome.webview.addEventListener) {
    window.chrome.webview.addEventListener("message", function (evt) {
      try {
        var data = typeof evt.data === "string" ? JSON.parse(evt.data) : evt.data;
        if (data && data.type === "UPDATE_IN_PROGRESS") {
          report("Host is downloading and patching update from CDN...");
        } else if (data && data.type === "UPDATE_COMPLETE") {
          report("Update complete (build=" + data.build + "). Reloading...");
        }
      } catch (e) {}
    });
  }

  // ------------------------------------------------------------------ boot canary
  //
  // The updater's real question about a patched bundle is not "did the rules apply" -- 23/23 of
  // them applied to build 3.3.11 and the client still black-screened -- but "did the game come
  // up". Only this file sees both halves: it counts every disconnect the client tries to use on
  // itself, and it counts the map fetches that mean a world actually arrived.
  //
  // Silence is allowed and is the safe answer. No verdict leaves `boot-pending.json` in place, and
  // the next update reports the build as unjudged. A wrong "false" would blacklist a good rule set
  // for ever; a wrong "true" is precisely the lie this whole mechanism replaces.
  var canarySent = false;
  function sendCanary(ok, reason) {
    if (canarySent) return;
    var stamp = window.__DOFUS_BOOT_STAMP;
    if (!stamp) return;      // an untracked bundle has no judgement waiting on an answer
    canarySent = true;
    shim.canary = { ok: ok, reason: reason, stamp: stamp };
    try {
      if (window.chrome && window.chrome.webview && window.chrome.webview.postMessage) {
        window.chrome.webview.postMessage('{"type":"BOOT_CANARY","ok":' + (ok ? "true" : "false")
          + ',"stamp":"' + String(stamp).replace(/["\\]/g, "") + '"'
          + ',"reason":"' + String(reason || "").replace(/["\\]/g, "'").slice(0, 120) + '"}');
      }
    } catch (e) { /* a canary must never become the reason the client stops */ }
    report("boot canary ok=" + ok + " reason=" + (reason || ""));
  }

  // A teardown our own failure paths asked for, after the veto budget ran out: the session died
  // and the screen went black. That is the 3.3.11 signature, observed rather than remembered.
  function killsSeen() {
    var n = 0;
    for (var id in shim.contracts) {
      if (!shim.contracts.hasOwnProperty(id)) continue;
      n += (shim.contracts[id].budgetOut || 0);
    }
    return n;
  }

  // The facade alone is not a booted game -- it is assigned long before anything renders. A map
  // that came back 200 is the first thing that proves the client is actually in a world.
  function worldArrived() {
    var m = shim.contracts["map-observer"];
    return !!(m && m.ok > 0);
  }

  var canaryTries = 0;
  var canaryTimer = setInterval(function () {
    canaryTries++;
    if (canarySent) { clearInterval(canaryTimer); return; }
    if (killsSeen() > 0) {
      sendCanary(false, "self-inflicted disconnect survived the veto budget");
      clearInterval(canaryTimer);
      return;
    }
    if (window.dofus && worldArrived()) {
      sendCanary(true, "facade up and a map arrived");
      clearInterval(canaryTimer);
      return;
    }
    // 45 x 2 s. Past that, on a slow or half-loaded client, this is not evidence about the patch
    // set, so nothing is claimed and the interval is dropped.
    if (canaryTries > 45) {
      clearInterval(canaryTimer);
      report("boot canary: no verdict after 90 s, leaving the build unjudged");
    }
  }, 2000);

  // Read-only surface for the agent and the watchdog: `window.__compatShim`.
  shim.summary = function () {
    return { mode: shim.mode, build: shim.build, pageStamp: shim.pageStamp,
             canary: shim.canary || null,
             contracts: shim.contracts, errors: shim.errors };
  };
})();
