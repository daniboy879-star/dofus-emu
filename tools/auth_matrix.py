#!/usr/bin/env python3
"""Isolate CreateApiKey 422 by trying request variants against Haapi.

Uses guest token from auth.ankama.com/token/create-guest. Tries variants:
  - body: form vs json
  - auth: bearer vs nobearer (Authorization: Bearer <guest_token>)
  - game field: game_id vs game vs both

Logs bodies, redacts secrets. Prints redacted bodies (<=400 chars).
If access_token field name differs, prints keys.
If CreateApiKey returns 200, tries CreateToken.

Exit 0 on any successful CreateApiKey+CreateToken path, 2 otherwise.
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
ORIGIN = "https://haapi.ankama.com"
REFERER = "https://haapi.ankama.com/"
GUEST_URL = "https://auth.ankama.com/token/create-guest"
CREATE_API_KEY_URL = "https://haapi.ankama.com/json/Ankama/v5/Api/CreateApiKey"
CREATE_TOKEN_URL = "https://haapi.ankama.com/json/Ankama/v5/Account/CreateToken?game=18"

SECRET_KEYS = {
    "token", "access_token", "refresh_token", "apikey", "api_key", "key",
    "ticket", "password", "secret", "authorization", "cookie", "set-cookie",
}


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
            if lk in SECRET_KEYS or any(x in lk for x in ("token", "ticket", "secret", "password", "apikey", "key")):
                if isinstance(v, (str, int, float)) or v is None:
                    out[k] = redact_str(v, keep=keep)
                else:
                    out[k] = redact_obj(v, keep=keep)
            else:
                out[k] = redact_obj(v, keep=keep)
        return out
    if isinstance(obj, list):
        return [redact_obj(x, keep=keep) for x in obj]
    if isinstance(obj, str) and len(obj) > 200:
        # avoid giant blobs; keep it bounded
        return obj[:200] + f"...(len={len(obj)})"
    return obj


def body_preview(raw_bytes, limit=400):
    try:
        text = raw_bytes.decode("utf-8", errors="replace")
    except Exception:
        text = repr(raw_bytes[:limit])
    try:
        obj = json.loads(text)
        text = json.dumps(redact_obj(obj), ensure_ascii=False)
    except Exception:
        # not json - still redact obvious token-like long strings crudely by truncation
        pass
    if len(text) > limit:
        return text[:limit] + f"...(truncated,len={len(text)})"
    return text


def request(method, url, *, headers=None, data=None, timeout=30):
    h = {
        "User-Agent": UA,
        "Accept": "application/json",
        "Origin": ORIGIN,
        "Referer": REFERER,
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


def get_guest_token():
    body = urllib.parse.urlencode({"client_id": "18"}).encode()
    status, hdrs, raw, dt = request(
        "POST",
        GUEST_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=body,
    )
    preview = body_preview(raw)
    obj = None
    try:
        obj = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        obj = None

    keys = list(obj.keys()) if isinstance(obj, dict) else None
    token = None
    token_field = None
    if isinstance(obj, dict):
        for k in ("token", "access_token", "accessToken"):
            if obj.get(k):
                token = obj[k]
                token_field = k
                break
        if token is None:
            # heuristic: any key containing token
            for k, v in obj.items():
                if "token" in k.lower() and isinstance(v, str) and v:
                    token = v
                    token_field = k
                    break

    result = {
        "status": status,
        "dt_s": dt,
        "body_preview": preview,
        "body_keys": keys,
        "token_field": token_field,
        "token": redact_str(token),
    }
    if token_field and token_field not in ("token",):
        print(f"NOTE: guest token field name differs: {token_field!r}; keys={keys}", file=sys.stderr)
    if keys is not None and token_field is None:
        print(f"NOTE: no token field found in guest response; keys={keys}", file=sys.stderr)
    return token, result


def build_payload(guest_token, game_variant):
    # base payloads; we include reasonable identity fields while varying game field.
    # guest flow may not accept login/password - we still try a benign shape and
    # also include token-ish fields where plausible.
    payload = {}
    if game_variant == "game_id":
        payload["game_id"] = "18"
    elif game_variant == "game":
        payload["game"] = "18"
    elif game_variant == "both":
        payload["game_id"] = "18"
        payload["game"] = "18"
    else:
        raise ValueError(game_variant)
    # include guest token in common field names; harmless if ignored
    if guest_token:
        payload["token"] = guest_token
    return payload


def try_create_api_key(guest_token):
    variants = []
    bodies = ("form", "json")
    auths = ("nobearer", "bearer")
    games = ("game_id", "game", "both")

    for body_mode in bodies:
        for auth_mode in auths:
            for game_variant in games:
                payload = build_payload(guest_token, game_variant)
                headers = {}
                if auth_mode == "bearer" and guest_token:
                    headers["Authorization"] = f"Bearer {guest_token}"

                if body_mode == "form":
                    headers["Content-Type"] = "application/x-www-form-urlencoded"
                    data = urllib.parse.urlencode(payload).encode()
                else:
                    headers["Content-Type"] = "application/json"
                    data = json.dumps(payload, ensure_ascii=False).encode()

                status, hdrs, raw, dt = request("POST", CREATE_API_KEY_URL, headers=headers, data=data)
                preview = body_preview(raw, limit=400)
                obj = None
                try:
                    obj = json.loads(raw.decode("utf-8", errors="replace"))
                except Exception:
                    obj = None
                keys = list(obj.keys()) if isinstance(obj, dict) else None

                # extract potential apikey
                apikey = None
                apikey_field = None
                if isinstance(obj, dict):
                    for k in ("key", "apikey", "apiKey", "api_key"):
                        if obj.get(k):
                            apikey = obj[k]
                            apikey_field = k
                            break

                variant = {
                    "variant": {"body": body_mode, "auth": auth_mode, "game": game_variant},
                    "status": status,
                    "dt_s": dt,
                    "body_keys": keys,
                    "body_preview": preview,
                    "apikey_field": apikey_field,
                    "apikey": redact_str(apikey),
                }
                # If access_token/token field name differs in response, print keys
                if isinstance(obj, dict):
                    alt_token_keys = [k for k in obj.keys() if "token" in k.lower() or "access" in k.lower()]
                    if alt_token_keys:
                        variant["token_like_keys"] = alt_token_keys
                variants.append(variant)
                print(json.dumps(variant, ensure_ascii=False))
                if status == 200 and apikey:
                    return variants, apikey, variant
    return variants, None, None


def try_create_token(apikey):
    status, hdrs, raw, dt = request(
        "GET",
        CREATE_TOKEN_URL,
        headers={"APIKEY": apikey, "User-Agent": UA, "Accept": "application/json", "Origin": ORIGIN, "Referer": REFERER},
    )
    preview = body_preview(raw, limit=400)
    obj = None
    try:
        obj = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        obj = None
    keys = list(obj.keys()) if isinstance(obj, dict) else None
    token = None
    token_field = None
    if isinstance(obj, dict):
        for k in ("token", "access_token", "accessToken", "ticket"):
            if obj.get(k):
                token = obj[k]
                token_field = k
                break
    result = {
        "status": status,
        "dt_s": dt,
        "body_keys": keys,
        "body_preview": preview,
        "token_field": token_field,
        "token": redact_str(token),
    }
    if token_field and token_field not in ("token",):
        print(f"NOTE: CreateToken field name differs: {token_field!r}; keys={keys}", file=sys.stderr)
    print(json.dumps({"create_token": result}, ensure_ascii=False))
    return result


def main():
    ap = argparse.ArgumentParser(description="Try CreateApiKey variants to isolate 422")
    ap.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout seconds")
    ap.add_argument("--no-create-token", action="store_true", help="Do not call CreateToken even on 200")
    args = ap.parse_args()

    # 1) guest token
    guest_token, guest_info = get_guest_token()
    print(json.dumps({"guest": guest_info}, ensure_ascii=False))
    if not guest_token:
        print("No guest token obtained; cannot continue matrix with bearer variants meaningfully.", file=sys.stderr)
        # Continue anyway - nobearer variants still run

    # 2) matrix
    variants, apikey, success_variant = try_create_api_key(guest_token)

    summary = {
        "guest_status": guest_info.get("status"),
        "guest_token_field": guest_info.get("token_field"),
        "guest_token": guest_info.get("token"),
        "variants_tried": len(variants),
        "statuses": [v["status"] for v in variants],
        "success_variant": success_variant["variant"] if success_variant else None,
    }

    token_result = None
    if apikey and not args.no_create_token:
        token_result = try_create_token(apikey)
        summary["create_token_status"] = token_result.get("status")
        summary["create_token_obtained"] = bool(token_result.get("token"))

    print(json.dumps({"summary": summary}, ensure_ascii=False))

    # Success means we got through CreateApiKey and (if attempted) got a token/ticket
    success = bool(apikey) and (args.no_create_token or bool(token_result and token_result.get("token")))
    if success:
        print("RESULT: success")
        raise SystemExit(0)
    print("RESULT: no success")
    raise SystemExit(2)


if __name__ == "__main__":
    main()
