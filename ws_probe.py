#!/usr/bin/env python3
"""Direct WebSocket probe to the Dofus login server."""
import asyncio
import json
import websockets

WS_URL = "wss://dt-proxy-production-login.ankama-games.com/primus"

async def probe():
    try:
        async with websockets.connect(WS_URL) as ws:
            print(f"Connected to {WS_URL}", flush=True)
            
            # Send Primus "connecting" message (Spark format: JSON with call/data)
            connecting = json.dumps({
                "call": "connecting",
                "data": {
                    "language": "en",
                    "server": "login",
                    "client": "android",
                    "appVersion": "3.4.6",
                    "buildVersion": "1.75.0"
                }
            })
            print(f"SEND: {connecting}", flush=True)
            await ws.send(connecting)
            
            # Wait for responses
            try:
                while True:
                    msg = await asyncio.wait_for(ws.recv(), timeout=5)
                    print(f"RECV: {msg[:500]}", flush=True)
                    # Try to parse and respond if it's HelloConnectMessage
                    try:
                        data = json.loads(msg)
                        if data.get("_messageType") == "HelloConnectMessage":
                            salt = data.get("salt")
                            key = data.get("key")
                            print(f"*** HelloConnect: salt={salt}, key={key} ***", flush=True)
                            # Send login
                            login_msg = json.dumps({
                                "call": "sendMessage",
                                "data": {
                                    "type": "login",
                                    "data": {
                                        "username": "[GUEST]fc49c6588f3cecc1255",
                                        "token": "4o7nArsA2D4I",
                                        "forcedAccount": None,
                                        "salt": salt,
                                        "key": key
                                    }
                                }
                            })
                            print(f"SEND login: {login_msg[:200]}", flush=True)
                            await ws.send(login_msg)
                    except json.JSONDecodeError:
                        print(f"RECV (non-JSON): {msg[:100]}", flush=True)
            except asyncio.TimeoutError:
                print("Timeout waiting for response", flush=True)
    except Exception as e:
        print(f"Connection error: {e}", flush=True)

if __name__ == "__main__":
    asyncio.run(probe())
