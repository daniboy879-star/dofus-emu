#!/usr/bin/env python3
"""Probe different appVersion values against the live login server."""
import asyncio
import json
import websockets

WS_URL = "wss://dt-proxy-production-login.ankama-games.com/primus"

async def probe(app_version, build_version="1.75.0"):
    try:
        async with websockets.connect(WS_URL) as ws:
            connecting = json.dumps({
                "call": "connecting",
                "data": {
                    "language": "en",
                    "server": "login",
                    "client": "android",
                    "appVersion": app_version,
                    "buildVersion": build_version
                }
            })
            await ws.send(connecting)
            try:
                while True:
                    msg = await asyncio.wait_for(ws.recv(), timeout=5)
                    if isinstance(msg, str) and not msg.startswith("{"):
                        if msg == "primus::server::close":
                            return "CLOSED (no message)"
                        continue
                    try:
                        data = json.loads(msg)
                        if data.get("_messageType") == "ConnectionFailedMessage":
                            return f"REJECTED: {data.get('reason')}"
                        if data.get("_messageType") == "HelloConnectMessage":
                            return f"ACCEPTED: salt={data.get('salt')}, key={data.get('key')}"
                        if data.get("_messageType") == "ProtocolRequired":
                            return f"PROTOCOL_REQUIRED: required={data.get('requiredVersion')}, current={data.get('currentVersion')}"
                    except json.JSONDecodeError:
                        continue
            except asyncio.TimeoutError:
                return "TIMEOUT (no response)"
    except Exception as e:
        return f"ERROR: {e}"

async def main():
    versions_to_try = [
        None, "", "3.4.6", "3.4.7", "3.5.0", "4.0.0", "1.75.0", "2.0.0",
        "3.4.6_MmzKkqgEV7vpv-rhNn-q7j0c_Zf287cr",
    ]
    for av in versions_to_try:
        result = await probe(av)
        print(f"appVersion={av!r} buildVersion=1.75.0 -> {result}")
        await asyncio.sleep(0.5)

if __name__ == "__main__":
    asyncio.run(main())
