/* Passive capture hook. Injected with Page.addScriptToEvaluateOnNewDocument.
   Replacements are performed by capture/run.py before injection. */
(function () {
  'use strict';
  var INSTANCE = "__INSTANCE__";
  var GENERATION = "__GENERATION__";
  var CLIENT_VERSION = "__CLIENT_VERSION__";
  var COLLECTOR = "__COLLECTOR__";
  var pageSeq = __PAGE_FROM__;
  var queue = Promise.resolve();
  var dropped = 0;

  function post(direction, data, socketUrl, message) {
    var payload;
    var kind = 'text';
    if (typeof data === 'string') {
      payload = data;
    } else if (data instanceof ArrayBuffer) {
      kind = 'binary';
      var bytes = new Uint8Array(data);
      var s = '';
      for (var i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
      payload = btoa(s);
    } else if (ArrayBuffer.isView(data)) {
      kind = 'binary';
      var v = new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
      var t = '';
      for (var j = 0; j < v.length; j++) t += String.fromCharCode(v[j]);
      payload = btoa(t);
    } else {
      // Blob is not readable synchronously; never stall the game for capture.
      dropped++;
      return;
    }
    pageSeq++;
    var mySeq = pageSeq;
    var body = {
      instance: INSTANCE,
      generation: GENERATION,
      pageSeq: mySeq,
      direction: direction,
      kind: kind,
      encoding: kind === 'binary' ? 'base64' : 'utf8',
      payload: payload,
      socket: socketUrl || null,
      message: message || null,
      ts: new Date().toISOString(),
      tsMs: Date.now(),
      client_version: CLIENT_VERSION
    };
    queue = queue.then(function () {
      return fetch(COLLECTOR + '/frame', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      }).then(function (r) {
        if (!r.ok) throw new Error('collector ' + r.status);
        return r.json();
      }).catch(function () {
        // Retry once; after that count the loss instead of breaking the client.
        return fetch(COLLECTOR + '/frame', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body)
        }).catch(function () { dropped++; });
      });
    });
  }

  var NativeWebSocket = window.WebSocket;
  if (typeof NativeWebSocket !== 'function') return;

  var protoSend = NativeWebSocket.prototype.send;
  var protoClose = NativeWebSocket.prototype.close;

  function tag(socket) {
    try { return socket && socket.url ? String(socket.url) : null; } catch (e) { return null; }
  }

  // Who closed the socket is the difference between `end_reason=client_close`
  // and `server_close`. A close() call while the socket is still OPEN is the
  // client initiating; a redundant close() during teardown is not. Recorded on
  // the instance and read back by the close listener below.
  NativeWebSocket.prototype.close = function () {
    try {
      if (this.readyState === 1) this.__captureClientClose = true;
    } catch (e) {}
    return protoClose.apply(this, arguments);
  };

  // Outbound: wrap the prototype once. Any client that calls send() on a real
  // WebSocket goes through this boundary before TLS framing.
  NativeWebSocket.prototype.send = function (data) {
    var meta = pending;
    pending = null;
    try { post('client', data, tag(this), meta); } catch (e) { dropped++; }
    return protoSend.apply(this, arguments);
  };

  // Inbound: wrap the constructor so our listener is registered before the
  // client registers its own onmessage/addEventListener handlers.
  function HookedWebSocket(url, protocols) {
    var ws = arguments.length === 0 ? new NativeWebSocket() :
      (protocols === undefined ? new NativeWebSocket(url) : new NativeWebSocket(url, protocols));
    try {
      ws.addEventListener('message', function (e) {
        try { post('server', e.data, tag(ws), null); } catch (err) { dropped++; }
      });
      ws.addEventListener('close', function (e) {
        try {
          fetch(COLLECTOR + '/frame', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              instance: INSTANCE, generation: GENERATION, direction: 'server',
              kind: 'text', encoding: 'utf8', payload: '',
              socket: tag(ws), message: { type: 'socket_close', code: e.code, reason: String(e.reason || ''),
                                           client_close: !!ws.__captureClientClose },
              ts: new Date().toISOString(), tsMs: Date.now(), client_version: CLIENT_VERSION
            })
          }).catch(function () {});
        } catch (err) {}
      });
    } catch (e) { dropped++; }
    return ws;
  }
  HookedWebSocket.prototype = NativeWebSocket.prototype;
  Object.defineProperties(HookedWebSocket, {
    CONNECTING: { value: NativeWebSocket.CONNECTING },
    OPEN: { value: NativeWebSocket.OPEN },
    CLOSING: { value: NativeWebSocket.CLOSING },
    CLOSED: { value: NativeWebSocket.CLOSED }
  });
  window.WebSocket = HookedWebSocket;

  // Decoded-level mirror: annotate the next wire frame with the message name
  // the client used. This is best-effort metadata, not a second capture path.
  var pending = null;
  function installConnection(cm) {
    if (!cm || cm.__captureHooked) return;
    cm.__captureHooked = true;
    ['sendMessage', 'send'].forEach(function (fn) {
      if (typeof cm[fn] !== 'function') return;
      var orig = cm[fn];
      cm[fn] = function () {
        try {
          var m = arguments[0];
          if (m && typeof m === 'object') {
            pending = { name: m.messageName || m.name || m.constructor && m.constructor.name || null,
                        id: m.messageId === undefined ? null : m.messageId };
          }
        } catch (e) {}
        return orig.apply(this, arguments);
      };
    });
    if (cm.eventHandlers && typeof cm.eventHandlers === 'object') {
      // Do not alter dispatch; only record which handler fired.
      var handlers = cm.eventHandlers;
      Object.keys(handlers).forEach(function (k) {});
    }
  }
  Object.defineProperty(window, 'connectionManager', {
    configurable: true,
    get: function () { return this.__captureConnectionManager; },
    set: function (v) { this.__captureConnectionManager = v; try { installConnection(v); } catch (e) {} }
  });

  window.__captureStatus = function () {
    return { instance: INSTANCE, generation: GENERATION, pageSeq: pageSeq, dropped: dropped,
             client_version: CLIENT_VERSION, collector: COLLECTOR };
  };
  console.log('[capture] hook installed ' + JSON.stringify(window.__captureStatus()));
})();
