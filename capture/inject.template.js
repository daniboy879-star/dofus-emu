// capture/inject.template.js — READ-ONLY raw-frame capture stub (UNVERIFIED).
//
// Referenced by tools/export_wire.py ("page hook ... no CA or pinning to fight")
// but ABSENT in this repo. Goal: copy raw frames BELOW Primus / Dofus parsing
// and ABOVE TLS, adding NO traffic. We wrap constructors read-only; we never
// call send/emit with new data, never alter arguments, never block.
//
// SAFETY: emulator/private targets only. No production. No arbitrary eval.
// STATUS: UNVERIFIED on this host. Primus event names / WS path are NOT
// confirmed against a real capture. Pair with capture/collector.js, reload the
// page on an emulator, then `python3 tools/export_wire.py`. See proto/framing.md.
//
// Two independent capture layers; use whichever the target exposes:
//   (1) native WebSocket under Primus  (wrap constructor; copy onmessage + send)
//   (2) Primus-level incoming/outgoing events IF present (incoming::data / outgoing::data)
(function () {
  'use strict';
  if (window.__rawCaptureInstalled) return;
  window.__rawCaptureInstalled = true;

  var RAW = window.__rawFrameRing || (window.__rawFrameRing = []);   // {t,dir,bytes_b64,len,via}
  var MAX = 5000;

  function b64(u8) {
    try { var s = ''; for (var i = 0; i < u8.length; i++) s += String.fromCharCode(u8[i]); return btoa(s); }
    catch (e) { return null; }
  }
  function asBytes(data) {
    try {
      if (data == null) return null;
      if (typeof data === 'string') return new TextEncoder().encode(data);
      if (data instanceof ArrayBuffer) return new Uint8Array(data);
      if (ArrayBuffer.isView(data)) return new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
      if (data && data.arrayBuffer) return null; // Blob: async; skipped (read-only, no await)
      return new TextEncoder().encode(String(data));
    } catch (e) { return null; }
  }
  function push(dir, data, via) {
    try {
      var u8 = asBytes(data); if (!u8) return;
      RAW.push({ t: Date.now(), dir: dir, len: u8.length, bytes_b64: b64(u8), via: via });
      if (RAW.length > MAX) RAW.splice(0, RAW.length - MAX);
      if (window.__rawCollectorPost) { try { window.__rawCollectorPost(RAW[RAW.length - 1]); } catch (e) {} }
    } catch (e) {}
  }

  // --- (1) native WebSocket layer (must install before Primus constructs sockets) ---
  try {
    var NativeWS = window.WebSocket;
    if (NativeWS && !NativeWS.__rawWrapped) {
      var Wrapped = function (url, protocols) {
        // RUNTIME HOOK: dump the FINAL URL string before open. Settles `a()` +
        // https-vs-ws (`wss`/`ws`) + `_access` form + `primus.defaultUrl`. `a()`
        // can't be found statically in the minified bundle; one logged line settles it.
        try {
          (window.__rawWsUrls || (window.__rawWsUrls = [])).push({ t: Date.now(), url: String(url), secure: /^wss:/i.test(String(url)) });
          console.log('[rawcapture] WS final URL:', String(url));
        } catch (e) {}
        var ws = (protocols !== undefined) ? new NativeWS(url, protocols) : new NativeWS(url);
        try {
          ws.addEventListener('message', function (ev) { push('in', ev && ev.data, 'ws.onmessage'); });
        } catch (e) {}
        try {
          var origSend = ws.send.bind(ws);
          ws.send = function (data) { push('out', data, 'ws.send'); return origSend(data); };
        } catch (e) {}
        return ws;
      };
      Wrapped.prototype = NativeWS.prototype;
      for (var k in NativeWS) { try { Wrapped[k] = NativeWS[k]; } catch (e) {} }
      Wrapped.__rawWrapped = true;
      window.WebSocket = Wrapped;
    }
  } catch (e) {}

  // --- (2) Primus-level events IF the constructor/instance exposes them (unverified names) ---
  try {
    var P = window.Primus;
    if (P && P.prototype && !P.prototype.__rawWrapped) {
      var origEmit = P.prototype.emit;
      if (typeof origEmit === 'function') {
        P.prototype.emit = function (name) {
          try {
            if (name === 'incoming::data' || name === 'data') push('in', arguments[1], 'primus.' + name);
            if (name === 'outgoing::data') push('out', arguments[1], 'primus.' + name);
          } catch (e) {}
          return origEmit.apply(this, arguments);
        };
      }
      P.prototype.__rawWrapped = true;
    }
  } catch (e) {}

  // read-only export
  window.__rawFrameRing = RAW;
  window.__dumpRawFrames = function () { return RAW.slice(); };
  window.__rawWsUrls = window.__rawWsUrls || [];
  window.__dumpWsUrls = function () { return (window.__rawWsUrls || []).slice(); };
})();
