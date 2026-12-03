#!/usr/bin/env python3
"""Check window.Config and attempt connection via CDP."""
import asyncio
import json
import websockets

PAGE_WS_URL = "ws://127.0.0.1:9222/devtools/page/54BBA4BD1E6ED62C626315F0DE354907"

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

        # Check window.Config
        resp = await cdp.eval("JSON.stringify(window.Config)", return_by_value=True)
        config = await extract(resp)
        print("=== window.Config ===")
        print(config[:3000] if config else "None")

        # Try calling dofus.login to trigger connection
        # First check if we can call setCredentials with a guest account
        print("\n=== Attempting guest login via CDP ===")
        
        # Use first guest account
        guest_login = "[GUEST]fc49c6588f3cecc1255"
        guest_pass = "4o7nArsA2D4I"
        
        js = f"""
        (() => {{
            window.dofus.setCredentials("{guest_login}", "{guest_pass}", null);
            console.log("Credentials set");
            return "set";
        }})()
        """
        resp = await cdp.eval(js, return_by_value=True)
        print("setCredentials:", await extract(resp))

        # Now try login
        js2 = """
        (() => {
            return new Promise((resolve) => {
                window.dofus.login(function(err) {
                    if (err) resolve("LOGIN_ERROR: " + err.message);
                    else resolve("LOGIN_SUCCESS");
                });
                setTimeout(() => resolve("LOGIN_TIMEOUT"), 10000);
            });
        })()
        """
        resp = await cdp.eval(js2, return_by_value=True, await_promise=True)
        login_result = await extract(resp)
        print("login result:", login_result)

        # Wait and collect WS events
        await asyncio.sleep(5)
        
        ws_events = (cdp.events("Network.webSocketCreated") +
                     cdp.events("Network.webSocketFrameSent") +
                     cdp.events("Network.webSocketFrameReceived") +
                     cdp.events("Network.webSocketFrameError"))
        print(f"\n=== WEBSOCKET EVENTS: {len(ws_events)} ===")
        for e in ws_events[:30]:
            print(json.dumps(e, indent=2)[:1000])
            print("---")

        # HTTP requests
        req_events = cdp.events("Network.requestWillBeSent")
        print(f"\n=== HTTP REQUESTS: {len(req_events)} ===")
        for e in req_events[:30]:
            params = e.get("params", {})
            req = params.get("request", {})
            print(f"  {req.get('method')} {req.get('url')}")

if __name__ == "__main__":
    asyncio.run(main())
