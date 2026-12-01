#!/usr/bin/env python3
"""Isolate guest/Haapi auth paths by trying request variants.

Uses guest token from auth.ankama.com/token/create-guest. Captures full
create-guest response (redacted), tries Haapi Account/CreateGuest,
Api/CreateApiKey, and Account/CreateToken variants. Logs bodies with secrets
redacted. Prints redacted bodies (<=400 chars).

Polite: fixed small matrix, no brute force, no credentials.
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
CREATE_GUEST_HAAPI_URL = "https://haapi.ankama.com/json/Ankama/v5/Account/CreateGuest?game=18"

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
        pass
    if len(text) > limit:
        return text[:limit] + f"...(truncated,len={len(text)})"
    return text


def is_cloudfront_block(raw_bytes):
    text = raw_bytes.decode("utf-8", errors="replace").lower()
    return "request blocked" in text and "cloudfront" in text or "request could not be satisfied" in text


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


def get_guest_token(timeout=30):
    body = urllib.parse.urlencode({"client_id": "18"}).encode()
    status, hdrs, raw, dt = request(
        "POST",
        GUEST_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded", "Origin": "https://www.dofus-touch.com", "Referer": "https://www.dofus-touch.com/"},
        data=body,
        timeout=timeout,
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
        "body_redacted": redact_obj(obj) if isinstance(obj, dict) else None,
        "token_field": token_field,
        "token": redact_str(token),
    }
    if token_field and token_field not in ("token",):
        print(f"NOTE: guest token field name differs: {token_field!r}; keys={keys}", file=sys.stderr)
    if keys is not None and token_field is None:
        print(f"NOTE: no token field found in guest response; keys={keys}", file=sys.stderr)
    return token, result


def try_haapi_create_guest(guest_token, timeout=30):
    variants = []
    cases = [
        ("GET", CREATE_GUEST_HAAPI_URL, None, None),
        ("POST", CREATE_GUEST_HAAPI_URL, {"Content-Type": "application/x-www-form-urlencoded"}, urllib.parse.urlencode({"game": "18", "game_id": "18"}).encode()),
        ("GET", CREATE_GUEST_HAAPI_URL, {"Authorization": f"Bearer {guest_token}"} if guest_token else None, None),
        ("POST", CREATE_GUEST_HAAPI_URL, {"Content-Type": "application/x-www-form-urlencoded", **({"Authorization": f"Bearer {guest_token}"} if guest_token else {})}, urllib.parse.urlencode({"game": "18"}).encode()),
    ]
    for method, url, headers, data in cases:
        status, hdrs, raw, dt = request(method, url, headers=headers, data=data, timeout=timeout)
        entry = {
            "probe": "haapi_account_create_guest",
            "method": method,
            "auth": "bearer" if (headers and "Authorization" in headers) else "nobearer",
            "has_body": bool(data),
            "status": status,
            "dt_s": dt,
            "cloudfront_block": is_cloudfront_block(raw),
            "body_preview": body_preview(raw, limit=400),
        }
        variants.append(entry)
        print(json.dumps(entry, ensure_ascii=False))
    return variants


def build_payload(guest_token, game_variant, extra=None):
    payload = {}
    if game_variant == "game_id":
        payload["game_id"] = "18"
    elif game_variant == "game":
        payload["game"] = "18"
    elif game_variant == "both":
        payload["game_id"] = "18"
        payload["game"] = "18"
    elif game_variant == "none":
        pass
    else:
        raise ValueError(game_variant)
    if guest_token:
        payload["token"] = guest_token
    if extra:
        payload.update(extra)
    return payload


def try_create_api_key(guest_token, timeout=30):
    variants = []
    # Small polite matrix: original 12 + a few targeted bearer/long_life_token cases
    cases = []
    for body_mode in ("form", "json"):
        for auth_mode in ("nobearer", "bearer"):
            for game_variant in ("game_id", "game", "both"):
                cases.append((body_mode, auth_mode, game_variant, {}))
    # targeted additions
    cases.append(("form", "bearer", "game_id", {"long_life_token": "true"}))
    cases.append(("json", "bearer", "game_id", {"long_life_token": True}))

    for body_mode, auth_mode, game_variant, extra in cases:
        payload = build_payload(guest_token, game_variant, extra=extra)
        headers = {}
        if auth_mode == "bearer" and guest_token:
            headers["Authorization"] = f"Bearer {guest_token}"

        if body_mode == "form":
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            data = urllib.parse.urlencode(payload).encode()
        else:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload, ensure_ascii=False).encode()

        status, hdrs, raw, dt = request("POST", CREATE_API_KEY_URL, headers=headers, data=data, timeout=timeout)
        preview = body_preview(raw, limit=400)
        obj = None
        try:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
        except Exception:
            obj = None
        keys = list(obj.keys()) if isinstance(obj, dict) else None

        apikey = None
        apikey_field = None
        if isinstance(obj, dict):
            for k in ("key", "apikey", "apiKey", "api_key"):
                if obj.get(k):
                    apikey = obj[k]
                    apikey_field = k
                    break

        variant = {
            "variant": {"body": body_mode, "auth": auth_mode, "game": game_variant, "extra": list(extra.keys())},
            "status": status,
            "dt_s": dt,
            "cloudfront_block": is_cloudfront_block(raw),
            "body_keys": keys,
            "body_preview": preview,
            "apikey_field": apikey_field,
            "apikey": redact_str(apikey),
        }
        if isinstance(obj, dict):
            alt_token_keys = [k for k in obj.keys() if "token" in k.lower() or "access" in k.lower()]
            if alt_token_keys:
                variant["token_like_keys"] = alt_token_keys
        variants.append(variant)
        print(json.dumps(variant, ensure_ascii=False))
        if status == 200 and apikey:
            return variants, apikey, variant
    return variants, None, None


def try_create_token(apikey=None, guest_token=None, timeout=30):
    # Try APIKEY header (classic) and bearer variants if guest_token provided.
    attempts = []
    if apikey:
        attempts.append(("apikey", {"APIKEY": apikey, "User-Agent": UA, "Accept": "application/json", "Origin": ORIGIN, "Referer": REFERER}))
    if guest_token:
        attempts.append(("bearer", {"Authorization": f"Bearer {guest_token}", "User-Agent": UA, "Accept": "application/json", "Origin": ORIGIN, "Referer": REFERER}))
        attempts.append(("bearer_www_origin", {"Authorization": f"Bearer {guest_token}", "User-Agent": UA, "Accept": "application/json", "Origin": "https://www.dofus-touch.com", "Referer": "https://www.dofus-touch.com/"}))
    if not attempts:
        attempts.append(("invalid_apikey", {"APIKEY": "invalid", "User-Agent": UA, "Accept": "application/json", "Origin": ORIGIN, "Referer": REFERER}))

    result = None
    for name, headers in attempts:
        status, hdrs, raw, dt = request("GET", CREATE_TOKEN_URL, headers=headers, timeout=timeout)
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
            "variant": name,
            "status": status,
            "dt_s": dt,
            "cloudfront_block": is_cloudfront_block(raw),
            "body_keys": keys,
            "body_preview": preview,
            "token_field": token_field,
            "token": redact_str(token),
        }
        if token_field and token_field not in ("token",):
            print(f"NOTE: CreateToken field name differs: {token_field!r}; keys={keys}", file=sys.stderr)
        print(json.dumps({"create_token": result}, ensure_ascii=False))
        if token:
            return result
    return result


def main():
    ap = argparse.ArgumentParser(description="Try guest/Haapi auth variants to isolate 422/blockers")
    ap.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout seconds")
    ap.add_argument("--no-create-token", action="store_true", help="Do not call CreateToken even on 200")
    ap.add_argument("--skip-haapi-create-guest", action="store_true", help="Skip Account/CreateGuest probes")
    args = ap.parse_args()

    guest_token, guest_info = get_guest_token(timeout=args.timeout)
    print(json.dumps({"guest": guest_info}, ensure_ascii=False))
    if not guest_token:
        print("No guest token obtained; continuing with nobearer variants only.", file=sys.stderr)

    haapi_guest_variants = []
    if not args.skip_haapi_create_guest:
        haapi_guest_variants = try_haapi_create_guest(guest_token, timeout=args.timeout)

    variants, apikey, success_variant = try_create_api_key(guest_token, timeout=args.timeout)

    summary = {
        "guest_status": guest_info.get("status"),
        "guest_token_field": guest_info.get("token_field"),
        "guest_token": guest_info.get("token"),
        "guest_body_keys": guest_info.get("body_keys"),
        "haapi_create_guest_variants": len(haapi_guest_variants),
        "variants_tried": len(variants),
        "statuses": [v["status"] for v in variants],
        "cloudfront_blocks": sum(1 for v in variants if v.get("cloudfront_block")),
        "success_variant": success_variant["variant"] if success_variant else None,
    }

    token_result = None
    if not args.no_create_token:
        token_result = try_create_token(apikey=apikey, guest_token=guest_token, timeout=args.timeout)
        summary["create_token_status"] = token_result.get("status") if token_result else None
        summary["create_token_obtained"] = bool(token_result and token_result.get("token"))

    print(json.dumps({"summary": summary}, ensure_ascii=False))

    success = bool(apikey) and (args.no_create_token or bool(token_result and token_result.get("token")))
    if success:
        print("RESULT: success")
        raise SystemExit(0)
    print("RESULT: no success")
    raise SystemExit(2)


if __name__ == "__main__":
    main()
