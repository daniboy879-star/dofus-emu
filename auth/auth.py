#!/usr/bin/env python3
"""Dofus Touch auth helper.

- Reuses auth/token.json when valid.
- Refreshes with refresh_token when expired (no human).
- For first login / missing refresh, prints the authorization URL, waits for a
  deeplink code on tools/linux-web-server.py /__oauth_poll or a pasted URL, then exchanges it.

This does not bypass Ankama WAF/CAPTCHA/2FA. If the browser flow requires a human,
that human interaction is the unblocker; the script handles everything after code capture.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import os
import secrets
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import requests

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
TOKEN_FILE = ROOT / "auth" / "token.json"
STATE_FILE = ROOT / "auth" / "pending_auth.json"
UA = "Mozilla/5.0 (Linux; Android 10; SM-A515F Build/QP1A.190711.020) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/112.0.5615.137 Mobile Safari/537.36"

ANKAMA_TOKEN_URL = os.environ.get("ANKAMA_TOKEN_URL", "https://auth.ankama.com/token")
DOFUS_ORIGIN_URL = os.environ.get("DOFUS_ORIGIN_URL", "https://www.dofus-touch.com")
ANKAMA_LOGIN_URL = os.environ.get("ANKAMA_LOGIN_URL", "https://auth.ankama.com/login")
DOFUS_REDIRECT_URI = os.environ.get("DOFUS_REDIRECT_URI", "dofustouch://authorized")
DOFUS_OAUTH_POLL_URL = os.environ.get("DOFUS_OAUTH_POLL_URL",
                                      "http://127.0.0.1:8765/__oauth_poll")


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def load_token() -> dict | None:
    if not TOKEN_FILE.exists():
        return None
    try:
        return json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        # Log corrupted or unreadable token file, but don't crash
        logger.debug(f"Failed to load token from {TOKEN_FILE}: {e}")
        # Attempt to remove corrupted token file so retry can succeed
        try:
            TOKEN_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        return None


def token_valid(tok: dict, skew: int = 60) -> bool:
    exp = tok.get("expires_at_epoch")
    return bool(tok.get("access_token")) and (exp is None or time.time() < float(exp) - skew)


def refresh(tok: dict) -> dict:
    rt = tok.get("refresh_token")
    if not rt:
        raise RuntimeError("no refresh_token")
    form = {"grant_type": "refresh_token", "client_id": tok.get("client_id", "18"), "refresh_token": rt}
    headers = {"Content-Type": "application/x-www-form-urlencoded", "User-Agent": UA,
               "Origin": DOFUS_ORIGIN_URL, "Referer": DOFUS_ORIGIN_URL + "/",
               "X-Requested-With": "com.ankama.dofustouch"}
    r = requests.post(ANKAMA_TOKEN_URL, data=form, headers=headers, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"refresh HTTP {r.status_code}: {r.text[:300]}")
    data = r.json()
    now = time.time()
    tok.update({
        "token_type": data.get("token_type", tok.get("token_type")),
        "access_token": data.get("access_token"),
        "refresh_token": data.get("refresh_token", rt),
        "expires_in": data.get("expires_in"),
        "expires_at_epoch": (now + float(data["expires_in"])) if data.get("expires_in") is not None else tok.get("expires_at_epoch"),
        "refreshed_at_epoch": now,
    })
    TOKEN_FILE.write_text(json.dumps(tok, indent=2) + "\n", encoding="utf-8")
    return tok


def exchange(code: str, verifier: str, redirect_uri: str) -> dict:
    form = {"grant_type": "authorization_code", "client_id": "18", "code": code,
            "code_verifier": verifier, "redirect_uri": redirect_uri}
    headers = {"Content-Type": "application/x-www-form-urlencoded", "User-Agent": UA,
               "Origin": DOFUS_ORIGIN_URL, "Referer": DOFUS_ORIGIN_URL + "/",
               "X-Requested-With": "com.ankama.dofustouch"}
    r = requests.post(ANKAMA_TOKEN_URL, data=form, headers=headers, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"exchange HTTP {r.status_code}: {r.text[:500]}")
    data = r.json()
    now = time.time()
    out = {
        "token_type": data.get("token_type"), "access_token": data.get("access_token"),
        "refresh_token": data.get("refresh_token"), "expires_in": data.get("expires_in"),
        "expires_at_epoch": (now + float(data["expires_in"])) if data.get("expires_in") is not None else None,
        "account_id": data.get("account_id"), "account_login": data.get("account_login"),
        "nickname": data.get("nickname"), "saved_at_epoch": now, "redirect_uri": redirect_uri, "client_id": "18",
    }
    TOKEN_FILE.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return out


def poll_local_code(timeout_s: int) -> str | None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(DOFUS_OAUTH_POLL_URL, timeout=2) as r:
                obj = json.loads(r.read().decode("utf-8"))
            url = obj.get("url")
            if url:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                code = (q.get("code") or [None])[0]
                if code:
                    return code
        except (urllib.error.URLError, json.JSONDecodeError, OSError) as e:
            # Log polling error but continue waiting for the deeplink callback
            logger.debug(f"OAuth poll error: {e}")
            # Wait and retry - deeplink may arrive shortly
        time.sleep(1)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--redirect-uri", default=DOFUS_REDIRECT_URI)
    ap.add_argument("--code", help="authorization code or full deeplink URL; skips browser wait")
    ap.add_argument("--wait", type=int, default=300, help="seconds to wait for local deeplink callback")
    ap.add_argument("--print-url", action="store_true", help="print auth URL and exit (for human/browser handoff)")
    args = ap.parse_args()

    tok = load_token()
    if tok and token_valid(tok):
        print(str(TOKEN_FILE))
        return 0
    if tok and tok.get("refresh_token"):
        try:
            refresh(tok)
            print(str(TOKEN_FILE))
            return 0
        except Exception as e:
            print(f"refresh failed: {e}", file=sys.stderr)

    verifier, challenge = pkce()
    state = {"verifier": verifier, "challenge": challenge, "redirect_uri": args.redirect_uri, "created": time.time()}
    STATE_FILE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")

    auth_url = ANKAMA_LOGIN_URL + "?" + urllib.parse.urlencode({
        "client_id": "18",
        "redirect_uri": args.redirect_uri,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "response_type": "code",
        "origin_tracker": DOFUS_ORIGIN_URL + "/",
    })
    print(auth_url)
    if args.print_url:
        return 0

    code = None
    if args.code:
        arg = args.code
        if "code=" in arg:
            code = urllib.parse.parse_qs(urllib.parse.urlparse(arg).query).get("code", [None])[0]
        else:
            code = arg
    else:
        code = poll_local_code(args.wait)
    if not code:
        raise SystemExit("no authorization code captured; complete login in browser and rerun with --code <deeplink-or-code>")
    exchange(code, verifier, args.redirect_uri)
    print(str(TOKEN_FILE))
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(main())
