#!/usr/bin/env python3
"""CDP fingerprint client for Dofus Touch page."""
import asyncio
import json
import sys
import websockets

CDP_URL = "ws://127.0.0.1:9222/devtools/page/F5925B71FE89F295FA54AE37748C2013"

results = {}

async def send(ws, method, params=None):
    msg = {"id": 1, "method": method}
    if params:
        msg["params"] = params
    await ws.send(json.dumps(msg))
    resp = await asyncio.wait_for(ws.recv(), timeout=10)
    return json.loads(resp)

async def main():
    async with websockets.connect(CDP_URL) as ws:
        # Enable domains
        await send(ws, "Network.enable")
        await send(ws, "Page.enable")
        await send(ws, "Runtime.enable")

        # List loaded scripts via ResourceTree
        tree = await send(ws, "Page.getResourceTree")
        results["resource_tree"] = tree

        # Evaluate JS to find protocol objects
        js = """
        (() => {
            const out = {};
            // Look for protocol/message-related globals
            for (const k of Object.keys(window)) {
                if (/ws|sock|game|dofus|ankama|protocol|message|network|connection/i.test(k)) {
                    out[k] = typeof window[k];
                }
            }
            // Look for HelloConnect or message class references in scripts
            const scripts = Array.from(document.querySelectorAll('script[src]')).map(s => s.src);
            out.scripts = scripts;
            out.location = window.location.href;
            out.userAgent = navigator.userAgent;
            return out;
        })()
        """
        eval_res = await send(ws, "Runtime.evaluate", {"expression": js, "returnByValue": True})
        results["js_globals"] = eval_res

        # Check for WebSocket-related constructor
        js2 = """
        (() => {
            const out = {};
            out.WebSocket = typeof WebSocket;
            out.MozWebSocket = typeof MozWebSocket;
            // Try to find Primus or SockJS or similar
            for (const k of Object.keys(window)) {
                const v = String(window[k]);
                if (/primus|sockjs|engine|socket/i.test(k.toLowerCase())) {
                    out[k] = typeof window[k];
                }
            }
            return out;
        })()
        """
        eval_res2 = await send(ws, "Runtime.evaluate", {"expression": js2, "returnByValue": True})
        results["ws_constructors"] = eval_res2

    print(json.dumps(results, indent=2))

if __name__ == "__main__":
    asyncio.run(main())
