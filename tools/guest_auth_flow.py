#!/usr/bin/env python3
"""Automate guest account creation and attempt to obtain a DOFUS Touch game ticket.

Polite, no brute force, no real credentials. Secrets are redacted in all output.

Flow:
  1. POST auth.ankama.com/token/create-guest (client_id=18)
  2. Capture full create-guest response (redacted) and inspect for credentials
  3. Try plausible Haapi guest/CreateApiKey/CreateToken variants
  4. Optionally probe dt-proxy login config (informational)

Exit 0 only when a game ticket/token is obtained; 2 otherwise.
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UA = "Mozilla/5.0 (Linux; Android 10; SM-A515F) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/112.0.5615.137 Mobile Safari/537.36"
HAAPI_ORIGIN = "https://haapi.ankama.com"
HAAPI_REFERER = "https://haapi.ankama.com/"
GUEST_URL = "https://auth.ankama.com/token/create-guest"
HAAPI_CREATE_GUEST = "https://haapi.ankama.com/json/Ankama/v5/Account/CreateGuest"
HAAPI_CREATE_API_KEY = "https://haapi.ankama.com/json/Ankama/v5/Api/CreateApiKey"
HAAPI_CREATE_TOKEN = "https://haapi.ankama.com/json/Ankama/v5/Account/CreateToken?game=18"
DTPROXY_CONFIG = "https://dt-proxy-production-login.ankama-games.com/config.json"

SECRET_KEY_EXACT = {
    "token", "access_token", "refresh_token", "apikey", "api_key", "key",
    "ticket", "password", "secret", "authorization", "cookie", "set-cookie",
}
SECRET_KEY_FRAGMENTS = ("token", "ticket", "secret", "password", "apikey", "key", "credential")


def redact_str(s, keep=6):
    if s is None:
        return None
    s = str(s)
    if not s:
        return s
    if len(s) <= keep:
        return f"[REDACTED](len={len(s)})"
    return s[:keep] + f"...(len={len(s)})"


def redact_obj(obj, keep=6):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            lk = str(k).lower()
            secret = lk in SECRET_KEY_EXACT or any(x in lk for x in SECRET_KEY_FRAGMENTS)
            if secret:
                if isinstance(v, (str, int, float)) or v is None:
                    out[k] = redact_str(v, keep=keep)
                else:
                    out[k] = redact_obj(v, keep=keep)
            else:
                out[k] = redact_obj(v, keep=keep)
        return out
    if isinstance(obj, list):
        return [redact_obj(x, keep=keep) for x in obj]
    if isinstance(obj, str) and len(obj) > 300:
        return obj[:300] + f"...(len={len(obj)})"
    return obj


def body_preview(raw_bytes, limit=500):
    try:
        text = raw_bytes.decode("utf-8", errors="replace")
    except Exception:
        text = repr(raw_bytes[:limit])
    try:
        obj = json.loads(text)
        text = json.dumps(redact_obj(obj), ensure_ascii=False)
    except Exception:
        # redact long opaque strings crudely
        if len(text) > limit:
            return text[:limit] + f"...(truncated,len={len(text)})"
        return text
    if len(text) > limit:
        return text[:limit] + f"...(truncated,len={len(text)})"
    return text


def is_cloudfront_block(raw_bytes):
    text = raw_bytes.decode("utf-8", errors="replace").lower()
    return "request could not be satisfied" in text or ("request blocked" in text and "403 error" in text)


def http_request(method, url, *, headers=None, data=None, timeout=30):
    h = {
        "User-Agent": UA,
        "Accept": "application/json",
    }
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, dict(r.headers), raw, round(time.time() - t0, 3)
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, dict(e.headers), raw, round(time.time() - t0, 3)
    except Exception as e:
        msg = f"{type(e).__name__}: {e}".encode("utf-8", errors="replace")
        return None, {}, msg, round(time.time() - t0, 3)


def parse_json(raw):
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        return None


def record(results, name, method, url, status, raw, dt, **extra):
    obj = parse_json(raw)
    entry = {
        "name": name,
        "method": method,
        "url": url,
        "status": status,
        "dt_s": dt,
        "cloudfront_block": is_cloudfront_block(raw),
        "body_preview": body_preview(raw),
        "body_keys": list(obj.keys()) if isinstance(obj, dict) else None,
    }
    entry.update(extra)
    results.append(entry)
    print(json.dumps(entry, ensure_ascii=False))
    return entry, obj


def create_guest(results, timeout):
    body = urllib.parse.urlencode({"client_id": "18"}).encode()
    status, _, raw, dt = http_request(
        "POST", GUEST_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded", "Origin": "https://www.dofus-touch.com", "Referer": "https://www.dofus-touch.com/"},
        data=body, timeout=timeout,
    )
    entry, obj = record(results, "create_guest", "POST", GUEST_URL, status, raw, dt)
    token = None
    login = None
    password = None
    if isinstance(obj, dict):
        entry["body_redacted"] = redact_obj(obj)
        for k in ("token", "access_token", "accessToken"):
            if obj.get(k):
                token = obj[k]
                break
        # inspect for guest credentials if Ankama ever returns them
        for k in ("login", "username", "account_login"):
            if obj.get(k):
                login = obj[k]
        for k in ("password", "pass", "pwd"):
            if obj.get(k):
                password = obj[k]
    entry["has_login"] = bool(login)
    entry["has_password"] = bool(password)
    return token, login, password, entry


def try_haapi_create_guest(results, guest_token, timeout):
    cases = [
        ("GET", f"{HAAPI_CREATE_GUEST}?game=18", {}, None),
        ("POST", f"{HAAPI_CREATE_GUEST}?game=18", {"Content-Type": "application/x-www-form-urlencoded", "Origin": HAAPI_ORIGIN, "Referer": HAAPI_REFERER}, urllib.parse.urlencode({"game": "18", "game_id": "18"}).encode()),
        ("GET", f"{HAAPI_CREATE_GUEST}?game=18", {"Authorization": f"Bearer {guest_token}", "Origin": HAAPI_ORIGIN, "Referer": HAAPI_REFERER}, None),
        ("POST", f"{HAAPI_CREATE_GUEST}?game=18", {"Authorization": f"Bearer {guest_token}", "Content-Type": "application/x-www-form-urlencoded", "Origin": HAAPI_ORIGIN, "Referer": HAAPI_REFERER}, urllib.parse.urlencode({"game": "18"}).encode()),
    ]
    found = []
    for i, (method, url, headers, data) in enumerate(cases):
        if "Authorization" in headers and not guest_token:
            continue
        status, _, raw, dt = http_request(method, url, headers=headers, data=data, timeout=timeout)
        entry, obj = record(results, f"haapi_Account_CreateGuest_{i}", method, url, status, raw, dt,
                            auth="bearer" if "Authorization" in headers else "nobearer")
        if isinstance(obj, dict):
            for k in ("login", "password", "token", "key", "apikey"):
                if obj.get(k):
                    found.append({"variant": entry["name"], "field": k})
    return found


def try_create_api_key(results, guest_token, login, password, timeout):
    attempts = []
    # Base variants similar to auth_matrix
    for body_mode in ("form", "json"):
        for auth_mode in ("nobearer", "bearer"):
            if auth_mode == "bearer" and not guest_token:
                continue
            for game_variant in ("game_id", "game", "both"):
                payload = {}
                if game_variant in ("game_id", "both"):
                    payload["game_id"] = "18"
                if game_variant in ("game", "both"):
                    payload["game"] = "18"
                if guest_token:
                    payload["token"] = guest_token
                attempts.append((f"cak_{body_mode}_{auth_mode}_{game_variant}", body_mode, auth_mode, payload))
    # targeted extras
    if guest_token:
        attempts.append(("cak_form_bearer_longlife", "form", "bearer", {"game_id": "18", "long_life_token": "true", "token": guest_token}))
        attempts.append(("cak_json_bearer_longlife", "json", "bearer", {"game_id": "18", "long_life_token": True, "token": guest_token}))
    # If create-guest ever returns credentials, try them (no guessing)
    if login and password:
        attempts.append(("cak_form_loginpass", "form", "nobearer", {"login": login, "password": password, "game_id": "18", "long_life_token": "false"}))

    apikey = None
    for name, body_mode, auth_mode, payload in attempts:
        headers = {"Origin": HAAPI_ORIGIN, "Referer": HAAPI_REFERER}
        if auth_mode == "bearer" and guest_token:
            headers["Authorization"] = f"Bearer {guest_token}"
        if body_mode == "form":
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            data = urllib.parse.urlencode(payload).encode()
        else:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload, ensure_ascii=False).encode()
        status, _, raw, dt = http_request("POST", HAAPI_CREATE_API_KEY, headers=headers, data=data, timeout=timeout)
        entry, obj = record(results, name, "POST", HAAPI_CREATE_API_KEY, status, raw, dt,
                            auth=auth_mode, body_mode=body_mode, payload_keys=list(payload.keys()))
        if isinstance(obj, dict):
            for k in ("key", "apikey", "apiKey", "api_key"):
                if obj.get(k):
                    apikey = obj[k]
                    entry["apikey_field"] = k
                    entry["apikey"] = redact_str(apikey)
                    return apikey, entry
    return None, None


def try_create_token(results, apikey, guest_token, timeout):
    attempts = []
    if apikey:
        attempts.append(("create_token_apikey", {"APIKEY": apikey, "Origin": HAAPI_ORIGIN, "Referer": HAAPI_REFERER}))
    if guest_token:
        attempts.append(("create_token_bearer", {"Authorization": f"Bearer {guest_token}", "Origin": HAAPI_ORIGIN, "Referer": HAAPI_REFERER}))
        attempts.append(("create_token_bearer_www", {"Authorization": f"Bearer {guest_token}", "Origin": "https://www.dofus-touch.com", "Referer": "https://www.dofus-touch.com/"}))
    if not attempts:
        attempts.append(("create_token_invalid", {"APIKEY": "invalid", "Origin": HAAPI_ORIGIN, "Referer": HAAPI_REFERER}))

    for name, headers in attempts:
        status, _, raw, dt = http_request("GET", HAAPI_CREATE_TOKEN, headers=headers, timeout=timeout)
        entry, obj = record(results, name, "GET", HAAPI_CREATE_TOKEN, status, raw, dt)
        if isinstance(obj, dict):
            for k in ("token", "access_token", "accessToken", "ticket"):
                if obj.get(k):
                    entry["token_field"] = k
                    entry["token_obtained"] = True
                    entry["token_redacted"] = redact_str(obj[k])
                    return obj[k], entry
    return None, None


def probe_dtproxy(results, timeout):
    status, _, raw, dt = http_request("GET", DTPROXY_CONFIG, headers={"Accept": "application/json"}, timeout=timeout)
    record(results, "dtproxy_login_config", "GET", DTPROXY_CONFIG, status, raw, dt)


def main():
    ap = argparse.ArgumentParser(description="Guest auth flow: create guest + try Haapi ticket paths")
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--skip-dtproxy", action="store_true")
    ap.add_argument("--skip-haapi-create-guest", action="store_true")
    ap.add_argument("--output", help="Write redacted JSON report to this path")
    args = ap.parse_args()

    results = []
    guest_token, login, password, guest_entry = create_guest(results, args.timeout)

    if not args.skip_haapi_create_guest:
        try_haapi_create_guest(results, guest_token, args.timeout)

    apikey, apikey_entry = try_create_api_key(results, guest_token, login, password, args.timeout)
    ticket, ticket_entry = try_create_token(results, apikey, guest_token, args.timeout)

    if not args.skip_dtproxy:
        probe_dtproxy(results, args.timeout)

    summary = {
        "guest_status": guest_entry.get("status"),
        "guest_body_keys": guest_entry.get("body_keys"),
        "guest_has_login": bool(login),
        "guest_has_password": bool(password),
        "requests": len(results),
        "apikey_obtained": bool(apikey),
        "ticket_obtained": bool(ticket),
        "cloudfront_blocks": sum(1 for r in results if r.get("cloudfront_block")),
        "statuses": [{"name": r["name"], "status": r["status"], "cloudfront_block": r.get("cloudfront_block")} for r in results],
    }
    report = {"summary": summary, "results": results}
    print(json.dumps({"summary": summary}, ensure_ascii=False))

    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(f"WROTE {out}", file=sys.stderr)

    if ticket:
        print("RESULT: ticket_obtained")
        raise SystemExit(0)
    print("RESULT: no_ticket")
    raise SystemExit(2)


if __name__ == "__main__":
    main()
