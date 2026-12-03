#!/usr/bin/env python3
"""Get a guest access token from Ankama auth servers."""
import asyncio
import base64
import hashlib
import json
import secrets
import urllib.request
import urllib.parse

ANKAMA_TOKEN_URL = "https://auth.ankama.com/token"
ANKAMA_LOGIN_URL = "https://auth.ankama.com/login"
DOFUS_ORIGIN = "https://www.dofus-touch.com"
CLIENT_ID = "18"
UA = "Mozilla/5.0 (Linux; Android 10; SM-A515F Build/QP1A.190711.020) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/112.0.5615.137 Mobile Safari/537.36"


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


def main():
    # Step 1: Create guest token
    print("[1/4] Creating guest token...")
    status, body = http_post(ANKAMA_TOKEN_URL + "/create-guest", {"client_id": CLIENT_ID})
    print(f"    Status: {status}, Body: {body[:200]}")
    if status != 200:
        print("    FAILED to create guest token")
        return 1
    data = json.loads(body)
    guest_token = data.get("token")
    if not guest_token:
        print("    No token in response")
        return 1
    print(f"    Guest token: {guest_token[:20]}...")

    # Step 2: PKCE + authorize URL
    print("[2/4] Building authorize URL...")
    verifier, challenge = pkce()
    redirect_uri = "dofustouch://authorized"
    auth_url = ANKAMA_LOGIN_URL + "/ankama-guest?" + urllib.parse.urlencode({
        "client_id": CLIENT_ID,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "redirect_uri": redirect_uri,
        "origin_tracker": DOFUS_ORIGIN + "/",
        "token": guest_token,
    })
    print(f"    Authorize URL: {auth_url[:200]}...")

    # Step 3: We need the OAuth code from the deeplink callback
    # For now, print the URL so a human can complete it in a browser
    print("\n[3/4] HUMAN INTERACTION REQUIRED")
    print(f"    Open this URL in a browser:")
    print(f"    {auth_url}")
    print()
    print("    After authorization, capture the dofustouch://authorized?code=... URL")
    print("    Then run: python3 guest_token.py --code <code> --verifier <verifier>")
    print()

    # Check if code and verifier provided
    import sys
    if "--code" in sys.argv:
        code_idx = sys.argv.index("--code")
        verifier_idx = sys.argv.index("--verifier") if "--verifier" in sys.argv else -1
        code = sys.argv[code_idx + 1]
        verifier = sys.argv[verifier_idx + 1] if verifier_idx > 0 else verifier

        # Step 4: Exchange code for access token
        print("[4/4] Exchanging code for access token...")
        status, body = http_post(ANKAMA_TOKEN_URL, {
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
        })
        print(f"    Status: {status}, Body: {body[:500]}")
        if status == 200:
            token_data = json.loads(body)
            print(f"    Access token: {token_data.get('access_token', '')[:40]}...")
            print(f"    Refresh token: {token_data.get('refresh_token', '')[:40]}...")
            # Save token
            with open("auth/guest_token.json", "w") as f:
                json.dump(token_data, f, indent=2)
            print("    Saved to auth/guest_token.json")
        return 0

    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
