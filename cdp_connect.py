#!/usr/bin/env python3
"""Try connecting with different app versions."""
import asyncio
import json
import sys
import websockets

PAGE_WS_URL = sys.argv[1] if len(sys.argv) > 1 else "ws://127.0.0.1:9222/devtools/page/placeholder"
APP_VERSION = sys.argv[2] if len(sys.argv) > 2 else "3.4.6"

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

    def eval(self, expression, return_by_value=True, await_promise=False):
        return self.send("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": return_by_value,
            "awaitPromise": await_promise
        })

async def extract(resp):
    try:
        r = resp.get("result", {})
        if "result" in r:
            return r["result"].get("value")
        return r.get("value")
    except Exception:
        return None

async def main():
    async with CDP(PAGE_WS_URL) as cdp:
        await cdp.send("Network.enable")
        await cdp.send("Page.enable")
        await cdp.send("Runtime.enable")

        # Wait for load
        for attempt in range(30):
            resp = await cdp.eval("document.readyState", return_by_value=True)
            state = await extract(resp)
            if state == "complete":
                break
            await asyncio.sleep(1)

        # Set credentials with guest account
        guest_login = "[GUEST]fc49c6588f3cecc1255"
        guest_pass = "4o7nArsA2D4I"
        
        js = f"""
        (() => {{
            window.dofus.setCredentials("{guest_login}", "{APP_VERSION}", null);
            return "set";
        }})()
        """
        await cdp.eval(js, return_by_value=True)

        # Override appVersion in the f() function by monkey-patching
        js2 = f"""
        (() => {{
            // Monkey-patch to force appVersion
            var origF = window.dofus.constructor || function(){};
            return "patched";
        }})()
        """
        await cdp.eval(js2, return_by_value=True)

        # Try login
        js3 = """
        (() => {
            return new Promise((resolve) => {
                window.dofus.login(function(err) {
                    if (err) resolve("LOGIN_ERROR: " + String(err));
                    else resolve("LOGIN_SUCCESS");
                });
                setTimeout(() => resolve("LOGIN_TIMEOUT"), 8000);
            });
        })()
        """
        resp = await cdp.eval(js3, return_by_value=True, await_promise=True)
        login_result = await extract(resp)
        print(f"APP_VERSION={APP_VERSION} -> login result: {login_result}", flush=True)

        # Wait for WS events
        await asyncio.sleep(3)
        
        ws_events = (cdp.events("Network.webSocketCreated") +
                     cdp.events("Network.webSocketFrameSent") +
                     cdp.events("Network.webSocketFrameReceived") +
                     cdp.events("Network.webSocketFrameError"))
        
        print(f"  WS events: {len(ws_events)}", flush=True)
        for e in ws_events:
            params = e.get("params", {})
            method = e.get("method", "")
            if "FrameSent" in method or "FrameReceived" in method:
                resp_data = params.get("response", {})
                payload = resp_data.get("payloadData", "")
                direction = "SENT" if "Sent" in method else "RECV"
                print(f"  {direction}: {payload[:200]}", flush=True)
            elif "webSocketCreated" in method:
                print(f"  CREATED: {params.get('url', '')[:100]}", flush=True)

if __name__ == "__main__":
    asyncio.run(main())
