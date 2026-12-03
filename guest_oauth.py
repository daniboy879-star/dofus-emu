#!/usr/bin/env python3
"""Complete guest OAuth flow to get an access token for Dofus login."""
import asyncio
import base64
import hashlib
import json
import secrets
import sys
import time
import urllib.request
import urllib.parse
import websockets

ANKAMA_TOKEN_URL = "https://auth.ankama.com/token"
ANKAMA_LOGIN_URL = "https://auth.ankama.com/login"
DOFUS_ORIGIN = "https://www.dofus-touch.com"
CLIENT_ID = "18"
UA = "Mozilla/5.0 (Linux; Android 10; SM-A515F Build/QP1A.190711.020) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/112.0.5615.137 Mobile Safari/537.36"

PAGE_CDP_URL = sys.argv[1] if len(sys.argv) > 1 else None


def http_post(url, data, headers=None):
    body = urllib.parse.urlencode(data).encode()
    h = {"Content-Type": "application/x-www-form-urlencoded",
         "User-Agent": UA,
         "Origin": DOFUS_ORIGIN,
         "Referer": DOFUS_ORIGIN + "/",
         "X-Requested-With": "com.ankama.dofustouch"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=body, headers=h, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, r.read().decode()


def http_get(url, headers=None):
    h = {"User-Agent": UA,
         "Origin": DOFUS_ORIGIN,
         "Referer": DOFUS_ORIGIN + "/"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, r.read().decode()


def pkce():
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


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

    def navigate(self, url):
        return self.send("Page.navigate", {"url": url})


async def extract(resp):
    try:
        r = resp.get("result", {})
        if "result" in r:
            return r["result"].get("value")
        return r.get("value")
    except Exception:
        return None


async def main():
    # Step 1: Create guest token
    print("[1/5] Creating guest token...")
    status, body = http_post(ANKAMA_TOKEN_URL + "/create-guest", {"client_id": CLIENT_ID})
    print(f"    Status: {status}")
    if status != 200:
        print(f"    FAILED: {body[:200]}")
        return 1
    data = json.loads(body)
    guest_token = data.get("token")
    print(f"    Guest token: {guest_token[:30]}...")

    # Step 2: PKCE
    print("[2/5] Generating PKCE...")
    verifier, challenge = pkce()

    # Step 3: Build authorize URL
    redirect_uri = "dofustouch://authorized"
    auth_url = ANKAMA_LOGIN_URL + "/ankama-guest?" + urllib.parse.urlencode({
        "client_id": CLIENT_ID,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "redirect_uri": redirect_uri,
        "origin_tracker": DOFUS_ORIGIN + "/",
        "token": guest_token,
    })
    print(f"[3/5] Authorize URL:")
    print(f"    {auth_url}")

    # Step 4: Navigate browser to authorize URL via CDP
    if not PAGE_CDP_URL:
        print("\n[4/5] No CDP URL provided. Open this URL manually:")
        print(f"    {auth_url}")
        print("\nThen run: python3 guest_oauth.py <CDP_URL> --code <code> --verifier <verifier>")
        return 0

    print(f"\n[4/5] Navigating browser to authorize URL via CDP...")
    async with CDP(PAGE_CDP_URL) as cdp:
        await cdp.send("Network.enable")
        await cdp.send("Page.enable")
        await cdp.send("Runtime.enable")

        # Wait for page load
        for attempt in range(30):
            resp = await cdp.eval("document.readyState", return_by_value=True)
            state = await extract(resp)
            if state == "complete":
                break
            await asyncio.sleep(1)

        # Navigate to authorize URL
        await cdp.navigate(auth_url)
        print("    Navigated, waiting for redirect...")

        # Poll for OAuth code via __oauth_poll
        code = None
        for _ in range(60):
            await asyncio.sleep(1)
            try:
                status, body = http_get("http://127.0.0.1:8765/__oauth_poll")
                poll_data = json.loads(body)
                url = poll_data.get("url")
                if url and "code=" in url:
                    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                    code = q.get("code", [None])[0]
                    if code:
                        print(f"    Captured code: {code[:30]}...")
                        break
            except Exception:
                pass

        if not code:
            print("    No code captured via poll. Try manual flow.")
            print(f"    Run: python3 guest_oauth.py {PAGE_CDP_URL} --code <code> --verifier {verifier}")
            return 0

    # Step 5: Exchange code for access token
    print("[5/5] Exchanging code for access token...")
    status, body = http_post(ANKAMA_TOKEN_URL, {
        "grant_type": "authorization_code",
        "client_id": CLIENT_ID,
        "code": code,
        "code_verifier": verifier,
        "redirect_uri": redirect_uri,
    })
    print(f"    Status: {status}")
    if status == 200:
        token_data = json.loads(body)
        access_token = token_data.get("access_token")
        refresh_token = token_data.get("refresh_token")
        print(f"    Access token: {access_token[:40] if access_token else 'NONE'}...")
        print(f"    Refresh token: {refresh_token[:40] if refresh_token else 'NONE'}...")
        # Save
        with open("auth/guest_token.json", "w") as f:
            json.dump(token_data, f, indent=2)
        print("    Saved to auth/guest_token.json")
        print(f"\n    Use this access_token as the 'token' in dofus.setCredentials()")
        return 0
    else:
        print(f"    FAILED: {body[:500]}")
        return 1


if __name__ == "__main__":
    if "--code" in sys.argv:
        # Manual code exchange mode
        code_idx = sys.argv.index("--code")
        verifier_idx = sys.argv.index("--verifier") if "--verifier" in sys.argv else -1
        code = sys.argv[code_idx + 1]
        verifier = sys.argv[verifier_idx + 1] if verifier_idx > 0 else ""
        redirect_uri = "dofustouch://authorized"
        print("Exchanging code for access token...")
        status, body = http_post(ANKAMA_TOKEN_URL, {
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
        })
        print(f"Status: {status}")
        if status == 200:
            token_data = json.loads(body)
            with open("auth/guest_token.json", "w") as f:
                json.dump(token_data, f, indent=2)
            print(f"Access token: {token_data.get('access_token', '')[:40]}...")
            print("Saved to auth/guest_token.json")
        else:
            print(f"FAILED: {body[:500]}")
    else:
        asyncio.run(main())
