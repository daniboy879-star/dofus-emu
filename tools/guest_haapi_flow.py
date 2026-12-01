#!/usr/bin/env python3
"""Guest Haapi flow: create-guest -> OAuth PKCE authorize -> code exchange -> Haapi.

Polite, few requests, no brute force. All secrets/tokens redacted in output
and in the evidence file. If a ticket/token is obtained, success is reported
but secrets are NOT written to disk.

Flow (per client script.js):
  1) POST https://auth.ankama.com/token/create-guest body client_id=18
  2) Build OAuth authorize URL for login/ankama-guest with PKCE S256
  3) GET authorize URL, follow redirects, capture code= from redirect Location
  4) POST https://auth.ankama.com/token authorization_code exchange
  5) GET  https://haapi.ankama.com/json/Ankama/v5/Account/Account (APIKEY)
  6) POST https://haapi.ankama.com/json/Ankama/v5/Api/RefreshApiKey (apikey)
  7) GET  https://haapi.ankama.com/json/Ankama/v5/Account/CreateToken?game=18

Exit 0 only when a game ticket/token is obtained; 2 otherwise.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EVIDENCE = ROOT / "recon" / "guest_haapi_flow.md"
UA = (
    "Mozilla/5.0 (Linux; Android 10; SM-A515F) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/112.0.5615.137 Mobile Safari/537.36"
)
AUTH_BASE = "https://auth.ankama.com/"
HAAPI_BASE = "https://haapi.ankama.com/json/Ankama/v5"
CLIENT_ID = "18"
GAME_ID = "18"
# Browser redirect used by client web flow; dofustouch:// also valid.
DEFAULT_REDIRECT_URI = "https://dt-proxy-production-login.ankama-games.com/authorized"
ORIGIN_TRACKER = "https://www.dofus-touch.com/"

SECRET_KEY_EXACT = {
    "token",
    "access_token",
    "refresh_token",
    "apikey",
    "api_key",
    "key",
    "ticket",
    "password",
    "secret",
    "authorization",
    "cookie",
    "set-cookie",
    "code",
    "code_verifier",
    "guest_token",
}
SECRET_KEY_FRAGMENTS = (
    "token",
    "ticket",
    "secret",
    "password",
    "apikey",
    "key",
    "credential",
    "code_verifier",
    "refresh",
)


def redact_str(value: Any, keep: int = 6) -> Any:
    if value is None:
        return None
    s = str(value)
    if not s:
        return s
    if len(s) <= keep:
        return f"[REDACTED](len={len(s)})"
    return s[:keep] + f"...(len={len(s)})"


def redact_obj(obj: Any, keep: int = 6) -> Any:
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            lk = str(k).lower()
            secret = lk in SECRET_KEY_EXACT or any(f in lk for f in SECRET_KEY_FRAGMENTS)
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
    if isinstance(obj, str) and len(obj) > 400:
        return obj[:400] + f"...(len={len(obj)})"
    return obj


def redact_headers(headers: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in headers.items():
        lk = str(k).lower()
        if lk in {"set-cookie", "cookie", "authorization", "apikey", "api-key"}:
            out[k] = redact_str(v, keep=8)
        else:
            out[k] = v
    return out


def redact_url(url: str) -> str:
    try:
        p = urllib.parse.urlsplit(url)
        q = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        redacted = []
        for k, v in q:
            lk = k.lower()
            if lk in SECRET_KEY_EXACT or any(f in lk for f in SECRET_KEY_FRAGMENTS):
                redacted.append((k, str(redact_str(v))))
            else:
                redacted.append((k, v))
        return urllib.parse.urlunsplit(
            (p.scheme, p.netloc, p.path, urllib.parse.urlencode(redacted), p.fragment)
        )
    except Exception:
        return redact_str(url, keep=40)


def _scrub_waf_secrets(text: str) -> str:
    # Redact AWS WAF challenge blobs if present in HTML/text previews.
    text = re.sub(r'"key"\s*:\s*"[^"]+"', '"key":"[REDACTED]"', text)
    text = re.sub(r'"iv"\s*:\s*"[^"]+"', '"iv":"[REDACTED]"', text)
    text = re.sub(r'"context"\s*:\s*"[^"]+"', '"context":"[REDACTED]"', text)
    return text


def body_preview(raw: bytes, limit: int = 800) -> str:
    text = raw.decode("utf-8", errors="replace")
    try:
        obj = json.loads(text)
        text = json.dumps(redact_obj(obj), ensure_ascii=False)
    except Exception:
        text = _scrub_waf_secrets(text)
    text = _scrub_waf_secrets(text)
    if len(text) > limit:
        return text[:limit] + f"...(truncated,len={len(text)})"
    return text


def is_waf_challenge(raw: bytes, status: int | None, headers: dict[str, Any] | None = None) -> bool:
    h = {str(k).lower(): str(v).lower() for k, v in (headers or {}).items()}
    if "x-amzn-waf-action" in h:
        return True
    text = raw.decode("utf-8", errors="replace").lower()
    return "awswafcookiedomainlist" in text or "gokuprops" in text


def is_cloudfront_block(raw: bytes, status: int | None, headers: dict[str, Any] | None = None) -> bool:
    text = raw.decode("utf-8", errors="replace").lower()
    if is_waf_challenge(raw, status, headers):
        return True
    return status == 403 and (
        "request could not be satisfied" in text
        or "cloudfront" in text
        or "request blocked" in text
    )


def http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: float = 30.0,
) -> tuple[int | None, dict[str, Any], bytes, float]:
    h = {"User-Agent": UA, "Accept": "application/json"}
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


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def http_get_follow_redirects(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
    max_redirects: int = 10,
) -> dict[str, Any]:
    """Follow redirects manually, capturing Location chain and any code= param."""
    h = {"User-Agent": UA, "Accept": "text/html,application/json,*/*"}
    if headers:
        h.update(headers)
    opener = urllib.request.build_opener(NoRedirect())
    current = url
    chain: list[dict[str, Any]] = []
    code_found: str | None = None
    code_location: str | None = None

    for _ in range(max_redirects + 1):
        req = urllib.request.Request(current, headers=h, method="GET")
        t0 = time.time()
        try:
            with opener.open(req, timeout=timeout) as r:
                raw = r.read()
                status = r.status
                rh = dict(r.headers)
        except urllib.error.HTTPError as e:
            raw = e.read()
            status = e.code
            rh = dict(e.headers)
        except Exception as e:
            raw = f"{type(e).__name__}: {e}".encode("utf-8", errors="replace")
            status = None
            rh = {}

        dt = round(time.time() - t0, 3)
        location = rh.get("Location") or rh.get("location")
        entry = {
            "url": redact_url(current),
            "status": status,
            "dt_s": dt,
            "headers": redact_headers(rh),
            "body_preview": body_preview(raw),
            "cloudfront_block": is_cloudfront_block(raw, status, rh),
            "waf_challenge": is_waf_challenge(raw, status, rh),
        }
        if location:
            entry["location"] = redact_url(location)
            # Capture code from redirect location
            try:
                lp = urllib.parse.urlsplit(location)
                q = dict(urllib.parse.parse_qsl(lp.query, keep_blank_values=True))
                if q.get("code") and not code_found:
                    code_found = q["code"]
                    code_location = location
                    entry["has_code"] = True
            except Exception:
                pass
        chain.append(entry)

        if code_found:
            break
        if status in (301, 302, 303, 307, 308) and location:
            # Resolve relative redirects; stop on non-http(s)
            next_url = urllib.parse.urljoin(current, location)
            if not next_url.startswith(("http://", "https://")):
                entry["terminal_non_http_redirect"] = True
                break
            current = next_url
            continue
        break

    return {
        "chain": chain,
        "code_found": bool(code_found),
        "code": code_found,  # caller must not persist
        "code_location_redacted": redact_url(code_location) if code_location else None,
    }


def parse_json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        return None


def record(
    results: list[dict[str, Any]],
    name: str,
    method: str,
    url: str,
    status: int | None,
    headers: dict[str, Any],
    raw: bytes,
    dt: float,
    **extra: Any,
) -> tuple[dict[str, Any], Any]:
    obj = parse_json(raw)
    entry: dict[str, Any] = {
        "name": name,
        "method": method,
        "url": redact_url(url),
        "status": status,
        "dt_s": dt,
        "cloudfront_block": is_cloudfront_block(raw, status, headers),
        "waf_challenge": is_waf_challenge(raw, status, headers),
        "headers": redact_headers(headers),
        "body_preview": body_preview(raw),
        "body_keys": list(obj.keys()) if isinstance(obj, dict) else None,
    }
    entry.update(extra)
    results.append(entry)
    print(json.dumps({k: entry[k] for k in ("name", "status", "cloudfront_block", "body_keys")}, ensure_ascii=False))
    return entry, obj


# --- PKCE (matches client script.js) ---


def b64url_no_pad(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def generate_code_verifier() -> str:
    # Client: length floor(85*random+43), charset A-Za-z0-9-._~, then btoa+base64url normalize.
    # Any RFC7636-compliant verifier is acceptable; keep close in spirit.
    length = secrets.randbelow(86) + 43  # 43..128
    charset = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
    v = "".join(secrets.choice(charset) for _ in range(length))
    # Normalize like client: btoa then base64url-ish replacements
    v = base64.b64encode(v.encode("ascii")).decode("ascii")
    v = v.replace("+", "-").replace("/", "_").rstrip("=")
    return v


def code_challenge_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return b64url_no_pad(digest)


# --- Flow steps ---


def step_create_guest(results: list[dict[str, Any]], timeout: float) -> tuple[str | None, dict[str, Any]]:
    url = AUTH_BASE + "token/create-guest"
    body = urllib.parse.urlencode({"client_id": CLIENT_ID}).encode()
    status, headers, raw, dt = http_request(
        "POST",
        url,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": ORIGIN_TRACKER.rstrip("/"),
            "Referer": ORIGIN_TRACKER,
        },
        data=body,
        timeout=timeout,
    )
    entry, obj = record(results, "create_guest", "POST", url, status, headers, raw, dt)
    token = None
    if isinstance(obj, dict):
        for k in ("token", "access_token", "accessToken"):
            if obj.get(k):
                token = str(obj[k])
                break
        entry["body_redacted"] = redact_obj(obj)
    return token, entry


def step_authorize(
    results: list[dict[str, Any]],
    guest_token: str,
    redirect_uri: str,
    timeout: float,
) -> dict[str, Any]:
    verifier = generate_code_verifier()
    challenge = code_challenge_s256(verifier)
    params = {
        "client_id": CLIENT_ID,
        "code_challenge": challenge,
        "redirect_uri": redirect_uri,
        "origin_tracker": ORIGIN_TRACKER,
        "token": guest_token,
    }
    url = AUTH_BASE + "login/ankama-guest?" + urllib.parse.urlencode(params)
    auth = http_get_follow_redirects(url, timeout=timeout)
    # Store verifier only in-memory for exchange; never in results/evidence
    auth["verifier"] = verifier
    auth["challenge"] = challenge
    auth["authorize_url_redacted"] = redact_url(url)
    # Summarize chain into results without secrets
    waf = any(s.get("waf_challenge") for s in auth["chain"])
    summary_entry = {
        "name": "authorize_guest",
        "method": "GET",
        "url": redact_url(AUTH_BASE + "login/ankama-guest"),
        "status": auth["chain"][-1]["status"] if auth["chain"] else None,
        "cloudfront_block": any(s.get("cloudfront_block") for s in auth["chain"]),
        "waf_challenge": waf,
        "redirects": len([s for s in auth["chain"] if s.get("location")]),
        "code_found": auth["code_found"],
        "code_location_redacted": auth["code_location_redacted"],
        "chain": auth["chain"],
    }
    results.append(summary_entry)
    print(
        json.dumps(
            {
                "name": summary_entry["name"],
                "status": summary_entry["status"],
                "cloudfront_block": summary_entry["cloudfront_block"],
                "waf_challenge": waf,
                "code_found": summary_entry["code_found"],
                "redirects": summary_entry["redirects"],
            },
            ensure_ascii=False,
        )
    )
    return auth


def step_exchange_code(
    results: list[dict[str, Any]],
    code: str,
    verifier: str,
    redirect_uri: str,
    timeout: float,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    url = AUTH_BASE + "token"
    form = {
        "grant_type": "authorization_code",
        "client_id": CLIENT_ID,
        "code": code,
        "code_verifier": verifier,
        "redirect_uri": redirect_uri,
    }
    body = urllib.parse.urlencode(form).encode()
    status, headers, raw, dt = http_request(
        "POST",
        url,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=body,
        timeout=timeout,
    )
    entry, obj = record(results, "token_exchange", "POST", url, status, headers, raw, dt)
    tokens = None
    if isinstance(obj, dict):
        entry["body_redacted"] = redact_obj(obj)
        tokens = {
            "access_token": obj.get("access_token"),
            "refresh_token": obj.get("refresh_token"),
            "guest_credentials": obj.get("guest_credentials"),
        }
        entry["has_access_token"] = bool(tokens["access_token"])
        entry["has_refresh_token"] = bool(tokens["refresh_token"])
        entry["has_guest_credentials"] = bool(tokens["guest_credentials"])
    return tokens, entry


def step_account(results: list[dict[str, Any]], access_token: str, timeout: float) -> dict[str, Any]:
    url = HAAPI_BASE + "/Account/Account"
    status, headers, raw, dt = http_request(
        "GET",
        url,
        headers={"APIKEY": access_token, "Accept": "application/json"},
        timeout=timeout,
    )
    entry, obj = record(results, "haapi_account_account", "GET", url, status, headers, raw, dt)
    if isinstance(obj, dict):
        entry["body_redacted"] = redact_obj(obj)
    return entry


def step_refresh_apikey(
    results: list[dict[str, Any]],
    access_token: str,
    refresh_token: str,
    timeout: float,
) -> tuple[str | None, dict[str, Any]]:
    url = HAAPI_BASE + "/Api/RefreshApiKey"
    form = {
        "game_id": GAME_ID,
        "refresh_token": refresh_token,
        "long_life_token": "false",
    }
    body = urllib.parse.urlencode(form).encode()
    status, headers, raw, dt = http_request(
        "POST",
        url,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "apikey": access_token,  # as client postDirectly does
            "Accept": "application/json",
        },
        data=body,
        timeout=timeout,
    )
    entry, obj = record(results, "haapi_refresh_apikey", "POST", url, status, headers, raw, dt)
    new_key = None
    if isinstance(obj, dict):
        entry["body_redacted"] = redact_obj(obj)
        for k in ("key", "apikey", "apiKey", "api_key"):
            if obj.get(k):
                new_key = str(obj[k])
                entry["apikey_field"] = k
                break
        entry["has_key"] = bool(new_key)
    return new_key, entry


def step_create_token(
    results: list[dict[str, Any]],
    apikey: str,
    timeout: float,
) -> tuple[str | None, dict[str, Any]]:
    url = HAAPI_BASE + "/Account/CreateToken?game=" + GAME_ID
    status, headers, raw, dt = http_request(
        "GET",
        url,
        headers={"APIKEY": apikey, "Accept": "application/json"},
        timeout=timeout,
    )
    entry, obj = record(results, "haapi_create_token", "GET", url, status, headers, raw, dt)
    token = None
    if isinstance(obj, dict):
        entry["body_redacted"] = redact_obj(obj)
        for k in ("token", "access_token", "accessToken", "ticket", "gameToken"):
            if obj.get(k):
                token = str(obj[k])
                entry["token_field"] = k
                break
        entry["has_token"] = bool(token)
    return token, entry


# --- Evidence ---


def sanitize_for_evidence(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deep-redact and remove any raw secret fields that should never hit disk."""
    forbidden_keys = {
        "code",
        "verifier",
        "code_verifier",
        "access_token",
        "refresh_token",
        "apikey",
        "key",
        "token",
        "ticket",
        "guest_token",
        "raw_secret",
    }
    cleaned = json.loads(json.dumps(results, ensure_ascii=False, default=str))
    return _strip_forbidden(cleaned, forbidden_keys)


def _strip_forbidden(obj: Any, forbidden: set[str]) -> Any:
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            lk = str(k).lower()
            if lk in forbidden:
                # keep only presence/shape
                if isinstance(v, str):
                    out[k] = redact_str(v)
                elif isinstance(v, (int, float)) or v is None:
                    out[k] = redact_str(v)
                else:
                    out[k] = "[REDACTED]"
            else:
                out[k] = _strip_forbidden(v, forbidden)
        return out
    if isinstance(obj, list):
        return [_strip_forbidden(x, forbidden) for x in obj]
    return obj


def write_evidence(path: Path, summary: dict[str, Any], results: list[dict[str, Any]]) -> None:
    safe_results = sanitize_for_evidence(results)
    lines = [
        "# Guest Haapi Flow Evidence",
        "",
        "Polite probe. All secrets/tokens redacted. No secrets written to disk.",
        "",
        "## Summary",
        "```json",
        json.dumps(summary, ensure_ascii=False, indent=2),
        "```",
        "",
        "## Requests",
        "```json",
        json.dumps(safe_results, ensure_ascii=False, indent=2),
        "```",
        "",
        "## Notes",
        "- Flow: create-guest -> OAuth PKCE authorize (ankama-guest) -> token exchange -> Account/Account -> RefreshApiKey -> CreateToken.",
        "- WAF/CloudFront may block authorize or token endpoints; status/headers/body previews are captured redacted.",
        "- Any obtained token/ticket is reported only as presence/length in this file.",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Guest Haapi flow (create-guest -> OAuth PKCE -> Haapi).")
    ap.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout seconds")
    ap.add_argument(
        "--redirect-uri",
        default=DEFAULT_REDIRECT_URI,
        help="OAuth redirect_uri (browser or dofustouch://authorized)",
    )
    ap.add_argument("--output", default=str(DEFAULT_EVIDENCE), help="Redacted evidence markdown path")
    ap.add_argument("--no-write-evidence", action="store_true", help="Do not write evidence file")
    args = ap.parse_args()

    results: list[dict[str, Any]] = []
    secrets_in_memory: dict[str, Any] = {}

    # 1) create guest
    guest_token, guest_entry = step_create_guest(results, args.timeout)
    secrets_in_memory["guest_token"] = guest_token

    if not guest_token:
        summary = {
            "ok": False,
            "stage": "create_guest",
            "reason": "no_guest_token",
            "guest_status": guest_entry.get("status"),
            "cloudfront_block": guest_entry.get("cloudfront_block"),
            "requests": len(results),
        }
        if not args.no_write_evidence:
            write_evidence(Path(args.output), summary, results)
            print(f"WROTE {args.output}", file=sys.stderr)
        print(json.dumps(summary, ensure_ascii=False))
        return 2

    # 2) authorize (capture code)
    auth = step_authorize(results, guest_token, args.redirect_uri, args.timeout)
    code = auth.get("code")
    verifier = auth.get("verifier")
    # remove raw secrets from auth dict before any persistence
    auth.pop("code", None)
    auth.pop("verifier", None)

    if not code:
        summary = {
            "ok": False,
            "stage": "authorize",
            "reason": "no_code_captured",
            "authorize_status": auth["chain"][-1]["status"] if auth.get("chain") else None,
            "cloudfront_block": any(s.get("cloudfront_block") for s in auth.get("chain", [])),
            "redirects": len([s for s in auth.get("chain", []) if s.get("location")]),
            "requests": len(results),
        }
        if not args.no_write_evidence:
            write_evidence(Path(args.output), summary, results)
            print(f"WROTE {args.output}", file=sys.stderr)
        print(json.dumps(summary, ensure_ascii=False))
        return 2

    # 3) exchange code
    tokens, _ = step_exchange_code(results, code, verifier, args.redirect_uri, args.timeout)
    access_token = (tokens or {}).get("access_token")
    refresh_token = (tokens or {}).get("refresh_token")

    if not access_token:
        summary = {
            "ok": False,
            "stage": "token_exchange",
            "reason": "no_access_token",
            "requests": len(results),
        }
        if not args.no_write_evidence:
            write_evidence(Path(args.output), summary, results)
            print(f"WROTE {args.output}", file=sys.stderr)
        print(json.dumps(summary, ensure_ascii=False))
        return 2

    # 4) Account/Account
    step_account(results, access_token, args.timeout)

    # 5) RefreshApiKey
    refreshed_key = None
    if refresh_token:
        refreshed_key, _ = step_refresh_apikey(results, access_token, refresh_token, args.timeout)
    else:
        results.append(
            {
                "name": "haapi_refresh_apikey",
                "skipped": True,
                "reason": "no_refresh_token",
            }
        )
        print(json.dumps({"name": "haapi_refresh_apikey", "skipped": True}, ensure_ascii=False))

    # 6) CreateToken - prefer refreshed key if present, else access_token
    token_key = refreshed_key or access_token
    ticket, ticket_entry = step_create_token(results, token_key, args.timeout)

    ticket_obtained = bool(ticket)
    summary = {
        "ok": ticket_obtained,
        "stage": "create_token" if ticket_obtained else "create_token_failed",
        "requests": len(results),
        "guest_token_obtained": bool(guest_token),
        "code_captured": bool(code),
        "access_token_obtained": bool(access_token),
        "refresh_token_obtained": bool(refresh_token),
        "refreshed_apikey_obtained": bool(refreshed_key),
        "ticket_obtained": ticket_obtained,
        "cloudfront_blocks": sum(1 for r in results if r.get("cloudfront_block")),
        "waf_challenges": sum(1 for r in results if r.get("waf_challenge") or any(c.get("waf_challenge") for c in r.get("chain", []))),
        "statuses": [
            {
                "name": r.get("name"),
                "status": r.get("status"),
                "cloudfront_block": r.get("cloudfront_block"),
                "waf_challenge": r.get("waf_challenge", False) or any(c.get("waf_challenge") for c in r.get("chain", [])),
                "skipped": r.get("skipped", False),
            }
            for r in results
        ],
    }

    # Never write secrets. Evidence is sanitized; summary has no secrets.
    if not args.no_write_evidence:
        write_evidence(Path(args.output), summary, results)
        print(f"WROTE {args.output}", file=sys.stderr)

    # Console report: no secrets
    print(json.dumps(summary, ensure_ascii=False))
    if ticket_obtained:
        print("RESULT: ticket_obtained (secret not written to disk)", file=sys.stderr)
        return 0
    print("RESULT: no_ticket", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
