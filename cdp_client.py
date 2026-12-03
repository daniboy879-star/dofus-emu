#!/usr/bin/env python3
"""Robust CDP client: send command, match response by id, collect events."""
import asyncio
import json
import websockets

CDP_URL = "ws://127.0.0.1:9222/devtools/page/F5925B71FE89F295FA54AE37748C2013"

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

async def main():
    async with CDP(CDP_URL) as cdp:
        # Enable domains
        await cdp.send("Network.enable")
        await cdp.send("Page.enable")
        await cdp.send("Runtime.enable")

        # Wait for page to load — check document.readyState
        for attempt in range(30):
            res = await cdp.send("Runtime.evaluate", {
                "expression": "document.readyState",
                "returnByValue": True
            })
            state = res.get("result", {}).get("value")
            print(f"[attempt {attempt}] readyState: {state}")
            if state == "complete":
                break
            await asyncio.sleep(1)

        # Fingerprint: window globals related to protocol/WS/game
        js_globals = """
        (() => {
            const out = {};
            const keys = Object.keys(window);
            for (const k of keys) {
                const lk = k.toLowerCase();
                if (/ws|sock|game|dofus|ankama|protocol|message|network|connection|primus|hello/i.test(lk)) {
                    try { out[k] = typeof window[k]; } catch(e) { out[k] = 'ERR:' + e.message; }
                }
            }
            out.location = window.location.href;
            out.userAgent = navigator.userAgent;
            out.readyState = document.readyState;
            out.scripts = Array.from(document.querySelectorAll('script[src]')).map(s => s.src);
            return out;
        })()
        """
        res = await cdp.send("Runtime.evaluate", {
            "expression": js_globals,
            "returnByValue": True,
            "awaitPromise": True
        })
        result = res.get("result", {}).get("value", {})
        print("\n=== WINDOW GLOBALS ===")
        print(json.dumps(result, indent=2))

        # Check WebSocket constructor
        js_ws = """
        (() => {
            const out = {};
            out.WebSocket = typeof WebSocket;
            out.MozWebSocket = typeof MozWebSocket;
            for (const k of Object.keys(window)) {
                if (/primus|sockjs|engine|socket/i.test(k.toLowerCase())) {
                    out[k] = typeof window[k];
                }
            }
            return out;
        })()
        """
        res2 = await cdp.send("Runtime.evaluate", {
            "expression": js_ws,
            "returnByValue": True
        })
        print("\n=== WS CONSTRUCTORS ===")
        print(json.dumps(res2.get("result", {}).get("value", {}), indent=2))

        # Collect any WebSocket-related network events
        ws_events = cdp.events("Network.webSocketCreated") + cdp.events("Network.webSocketFrameSent") + cdp.events("Network.webSocketFrameReceived")
        print(f"\n=== WEBSOCKET EVENTS SO FAR: {len(ws_events)} ===")
        for e in ws_events[:10]:
            print(json.dumps(e, indent=2)[:500])

if __name__ == "__main__":
    asyncio.run(main())
