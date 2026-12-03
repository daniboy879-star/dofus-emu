#!/usr/bin/env python3
"""CDP client for Dofus Touch: capture WS frames, evaluate JS, fingerprint."""
import asyncio
import json
import sys
import websockets

PAGE_WS_URL = "ws://127.0.0.1:9222/devtools/page/F5925B71FE89F295FA54AE37748C2013"

class CDP:
    def __init__(self, url):
        self.url = url
        self._next_id = 1
        self._pending = {}
        self._events = []
        self._ws = None

    async def __aenter__(self):
        self._ws = await websockets.connect(self.url)
        asyncio.create_task(self._reader())
        return self

    async def __aexit__(self, *a):
        await self._ws.close()

    async def _reader(self):
        try:
            async for msg in self._ws:
                obj = json.loads(msg)
                if "id" in obj and obj["id"] in self._pending:
                    fut = self._pending.pop(obj["id"])
                    fut.set_result(obj)
                else:
                    self._events.append(obj)
        except websockets.exceptions.ConnectionClosed:
            pass

    async def send(self, method, params=None, timeout=15):
        msg = {"id": self._next_id, "method": method}
        if params:
            msg["params"] = params
        self._next_id += 1
        fut = asyncio.get_event_loop().create_future()
        self._pending[msg["id"]] = fut
        await self._ws.send(json.dumps(msg))
        return await asyncio.wait_for(fut, timeout=timeout)

    def events(self, method_filter=None):
        if method_filter:
            return [e for e in self._events if e.get("method") == method_filter]
        return list(self._events)

    def clear_events(self):
        self._events.clear()

    def eval(self, expression, return_by_value=True, await_promise=False):
        return self.send("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": return_by_value,
            "awaitPromise": await_promise
        })

async def extract_result(resp):
    """Extract the actual value from a CDP evaluate response."""
    try:
        result = resp.get("result", {})
        if "result" in result:
            return result["result"].get("value")
        return result.get("value")
    except Exception:
        return None

async def main():
    async with CDP(PAGE_WS_URL) as cdp:
        await cdp.send("Network.enable")
        await cdp.send("Page.enable")
        await cdp.send("Runtime.enable")

        # Wait for load
        for attempt in range(60):
            resp = await cdp.eval("document.readyState", return_by_value=True)
            state = await extract_result(resp)
            print(f"[attempt {attempt}] readyState: {state}", flush=True)
            if state == "complete":
                break
            await asyncio.sleep(1)

        if attempt >= 59:
            print("PAGE NEVER LOADED", flush=True)
            return

        print("\n=== PAGE LOADED ===", flush=True)

        # Window globals
        js_globals = """
        (() => {
            const out = {};
            const keys = Object.keys(window);
            for (const k of keys) {
                const lk = k.toLowerCase();
                if (/ws|sock|game|dofus|ankama|protocol|message|network|connection|primus|hello/i.test(lk)) {
                    try { out[k] = typeof window[k]; } catch(e) { out[k] = 'ERR'; }
                }
            }
            out.location = window.location.href;
            out.userAgent = navigator.userAgent;
            out.buildVersion = window.buildVersion;
            out.appInfo = JSON.stringify(window.appInfo);
            out.scripts = Array.from(document.querySelectorAll('script[src]')).map(s => s.src);
            return out;
        })()
        """
        resp = await cdp.eval(js_globals, return_by_value=True)
        globals_out = await extract_result(resp)
        print("\n=== WINDOW GLOBALS ===", flush=True)
        print(json.dumps(globals_out, indent=2), flush=True)

        # WebSocket constructor
        js_ws = """
        (() => {
            const out = {};
            out.WebSocket = typeof WebSocket;
            out.MozWebSocket = typeof MozWebSocket;
            out.Primus = typeof Primus;
            for (const k of Object.keys(window)) {
                if (/primus|sockjs|engine|socket/i.test(k.toLowerCase())) {
                    out[k] = typeof window[k];
                }
            }
            return out;
        })()
        """
        resp2 = await cdp.eval(js_ws, return_by_value=True)
        ws_out = await extract_result(resp2)
        print("\n=== WS CONSTRUCTORS ===", flush=True)
        print(json.dumps(ws_out, indent=2), flush=True)

        # dofus object
        js_dofus = """
        (() => {
            const out = {};
            if (window.dofus) {
                out.methods = Object.getOwnPropertyNames(Object.getPrototypeOf(window.dofus));
                out.ownKeys = Object.keys(window.dofus);
                out.sessionId = window.dofus.sessionId;
            }
            if (window.connectionManager) {
                out.cmMethods = Object.getOwnPropertyNames(Object.getPrototypeOf(window.connectionManager));
            }
            if (window.gui) {
                out.guiConnected = window.gui.isConnected;
                out.guiMethods = Object.getOwnPropertyNames(Object.getPrototypeOf(window.gui)).slice(0, 30);
            }
            return out;
        })()
        """
        resp3 = await cdp.eval(js_dofus, return_by_value=True)
        dofus_out = await extract_result(resp3)
        print("\n=== DOFUS OBJECT ===", flush=True)
        print(json.dumps(dofus_out, indent=2), flush=True)

        # Collect WS events
        ws_events = (cdp.events("Network.webSocketCreated") +
                     cdp.events("Network.webSocketFrameSent") +
                     cdp.events("Network.webSocketFrameReceived") +
                     cdp.events("Network.webSocketFrameError"))
        print(f"\n=== WEBSOCKET EVENTS: {len(ws_events)} ===", flush=True)
        for e in ws_events[:20]:
            print(json.dumps(e, indent=2)[:800], flush=True)
            print("---", flush=True)

        # Also check request URLs
        req_events = cdp.events("Network.requestWillBeSent")
        print(f"\n=== HTTP REQUESTS: {len(req_events)} ===", flush=True)
        for e in req_events[:20]:
            params = e.get("params", {})
            req = params.get("request", {})
            print(f"  {req.get('method')} {req.get('url')}", flush=True)

if __name__ == "__main__":
    asyncio.run(main())
