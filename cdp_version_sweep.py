#!/usr/bin/env python3
"""Sweep appVersion/buildVersion values via CDP on a single page."""
import asyncio
import json
import sys
import websockets

PAGE_WS_URL = sys.argv[1] if len(sys.argv) > 1 else None
if not PAGE_WS_URL:
    print("Usage: cdp_version_sweep.py <CDP_PAGE_URL>")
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

async def try_login(cdp, app_version, build_version, guest_login, guest_pass):
    """Patch versions and try login, return the result and any ConnectionFailed reason."""
    # Patch versions
    js = """
    (() => {
        window.buildVersion = "%s";
        if (window.appInfo) window.appInfo.version = "%s";
        if (window.appInfo) window.appInfo.build = "%s";
        return "patched";
    })()
    """ % (build_version, app_version, app_version)
    await cdp.eval(js, return_by_value=True)

    # Clear WS events
    cdp.clear_events()

    # Trigger login
    js2 = """
    (() => {
        window.dofus.setCredentials("%s", "%s", null);
        return new Promise((resolve) => {
            window.dofus.login(function(err) {
                if (err) resolve("LOGIN_ERROR");
                else resolve("LOGIN_SUCCESS");
            });
            setTimeout(() => resolve("LOGIN_TIMEOUT"), 6000);
        });
    })()
    """ % (guest_login, guest_pass)
    resp = await cdp.eval(js2, return_by_value=True, await_promise=True)
    login_result = await extract(resp)

    # Wait for WS events
    await asyncio.sleep(2)

    # Check for ConnectionFailedMessage
    ws_events = (cdp.events("Network.webSocketFrameSent") +
                 cdp.events("Network.webSocketFrameReceived"))
    reason = None
    accepted = False
    for e in ws_events:
        params = e.get("params", {})
        response = params.get("response", {})
        payload = response.get("payloadData", "")
        try:
            parsed = json.loads(payload)
            if isinstance(parsed, dict):
                if parsed.get("_messageType") == "ConnectionFailedMessage":
                    reason = parsed.get("reason")
                if parsed.get("_messageType") == "HelloConnectMessage":
                    accepted = True
        except json.JSONDecodeError:
            pass

    return login_result, reason, accepted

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

        guest_login = "[GUEST]fc49c6588f3cecc1255"
        guest_pass = "4o7nArsA2D4I"

        # Build version sweep: try buildVersion from 1.74.x to 1.76.x
        build_versions = [
            "1.74.0", "1.74.14", "1.75.0", "1.75.1", "1.76.0", "1.76.1",
            "2.0.0", "3.0.0", "9999.0.0"
        ]
        app_versions = [
            None, "", "3.4.6", "3.4.7", "3.5.0", "4.0.0", "9999.0.0"
        ]

        print(f"{'appVersion':<20} {'buildVersion':<15} {'login':<15} {'reason'}")
        print("-" * 70)

        for bv in build_versions:
            for av in app_versions:
                av_str = str(av) if av is not None else "(null)"
                try:
                    login_result, reason, accepted = await try_login(
                        cdp, av_str, bv, guest_login, guest_pass
                    )
                    if accepted:
                        status = "ACCEPTED"
                    elif login_result == "LOGIN_SUCCESS":
                        status = "SUCCESS"
                    else:
                        status = "FAILED"
                    reason_str = reason if reason else "-"
                    print(f"{av_str:<20} {bv:<15} {status:<15} {reason_str}")
                except Exception as e:
                    print(f"{av_str:<20} {bv:<15} {'ERROR':<15} {e}")
                await asyncio.sleep(0.5)

if __name__ == "__main__":
    asyncio.run(main())
