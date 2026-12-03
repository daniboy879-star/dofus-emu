#!/usr/bin/env python3
"""Probe appVersion/buildVersion via CDP monkey-patching."""
import asyncio
import json
import sys
import websockets

PAGE_WS_URL = sys.argv[1] if len(sys.argv) > 1 else None
APP_VERSION = sys.argv[2] if len(sys.argv) > 2 else "3.4.6"
BUILD_VERSION = sys.argv[3] if len(sys.argv) > 3 else "1.75.0"

if not PAGE_WS_URL:
    print("Usage: cdp_version_probe.py <CDP_PAGE_URL> <appVersion> <buildVersion>")
    sys.exit(1)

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

        # Monkey-patch versions
        js = """
        (() => {
            window.buildVersion = "%s";
            if (window.appInfo) window.appInfo.version = "%s";
            if (window.appInfo) window.appInfo.build = "%s";
            return "patched";
        })()
        """ % (BUILD_VERSION, APP_VERSION, APP_VERSION)
        resp = await cdp.eval(js, return_by_value=True)
        print(f"Patch result: {await extract(resp)}")

        # Clear previous WS events
        cdp.clear_events()

        # Trigger login
        guest_login = "[GUEST]fc49c6588f3cecc1255"
        guest_pass = "4o7nArsA2D4I"
        js2 = f"""
        (() => {{
            window.dofus.setCredentials("{guest_login}", "{guest_pass}", null);
            return new Promise((resolve) => {{
                window.dofus.login(function(err) {{
                    if (err) resolve("LOGIN_ERROR: " + String(err));
                    else resolve("LOGIN_SUCCESS");
                }});
                setTimeout(() => resolve("LOGIN_TIMEOUT"), 8000);
            }});
        }})()
        """
        resp = await cdp.eval(js2, return_by_value=True, await_promise=True)
        login_result = await extract(resp)
        print(f"Login result: {login_result}")

        # Wait for WS events
        await asyncio.sleep(3)

        # Collect WS frames
        ws_events = (cdp.events("Network.webSocketFrameSent") +
                     cdp.events("Network.webSocketFrameReceived"))
        print(f"\nWS events: {len(ws_events)}")
        for e in ws_events:
            params = e.get("params", {})
            response = params.get("response", {})
            payload = response.get("payloadData", "")
            direction = "->" if "Sent" in e.get("method", "") else "<-"
            try:
                parsed = json.loads(payload)
                if isinstance(parsed, dict):
                    mt = parsed.get("_messageType") or parsed.get("call", "?")
                    print(f"  {direction} {mt}: {json.dumps(parsed)[:200]}")
                else:
                    print(f"  {direction} {payload[:100]}")
            except json.JSONDecodeError:
                print(f"  {direction} (non-JSON): {payload[:100]}")

if __name__ == "__main__":
    asyncio.run(main())
