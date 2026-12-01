#!/usr/bin/env python3
"""Passive auth probe harness: cold-run CreateGuest->CreateApiKey->CreateToken twice.

No credentials, no brute force. Uses guest flow only. Records timing/TTL metadata,
redacts tokens/tickets.
"""
import argparse, json, time, urllib.request, urllib.parse, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "recon" / "auth_ok.md"
UA = "dofus-harvest/1 (+auth-probe)"


def post_form(url, data, headers=None):
    body = urllib.parse.urlencode(data).encode()
    h = {"User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=body, headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def get_json(url, headers=None):
    h = {"User-Agent": UA, "Accept": "application/json"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def redact(s, keep=6):
    if not s:
        return None
    s = str(s)
    return s[:keep] + f"...(len={len(s)})"


def run_once():
    res = {"t0": time.time()}
    # 1) create guest
    st, hdr, body = post_form("https://auth.ankama.com/token/create-guest", {"client_id": "18"})
    res["create_guest_status"] = st
    try:
        guest = json.loads(body)
    except Exception:
        guest = {}
    token = guest.get("token")
    res["guest_token"] = redact(token)

    # 2) CreateApiKey (Haapi) - needs login/token? guest flow varies; record result
    st2, hdr2, body2 = post_form(
        "https://haapi.ankama.com/json/Ankama/v5/Api/CreateApiKey",
        {"login": "guest", "password": "guest", "game_id": "18"},
        headers={"User-Agent": UA}
    )
    res["create_api_key_status"] = st2
    try:
        apikey_obj = json.loads(body2)
    except Exception:
        apikey_obj = {"raw": body2[:200].decode(errors="replace")}
    res["create_api_key_body_keys"] = list(apikey_obj.keys()) if isinstance(apikey_obj, dict) else None
    res["create_api_key_body"] = redact(json.dumps(apikey_obj, ensure_ascii=False), keep=200) if isinstance(apikey_obj, dict) else None
    apikey = apikey_obj.get("key") if isinstance(apikey_obj, dict) else None
    res["apikey"] = redact(apikey)

    # 3) CreateToken
    st3, hdr3, body3 = get_json(
        "https://haapi.ankama.com/json/Ankama/v5/Account/CreateToken?game=18",
        headers={"APIKEY": apikey or "invalid", "User-Agent": UA}
    )
    res["create_token_status"] = st3
    try:
        tok = json.loads(body3)
    except Exception:
        tok = {"raw": body3[:200].decode(errors="replace")}
    res["create_token_body_keys"] = list(tok.keys()) if isinstance(tok, dict) else None
    res["create_token_body"] = redact(json.dumps(tok, ensure_ascii=False), keep=200) if isinstance(tok, dict) else None
    ticket = tok.get("token") if isinstance(tok, dict) else None
    res["ticket"] = redact(ticket)
    res["dt"] = round(time.time() - res["t0"], 3)
    return res


def run_from_session(path: Path):
    """Skip auth chain; validate/connect using a captured session."""
    data = json.loads(path.read_text())
    required = ["address", "port", "ticket", "_access"]
    missing = [k for k in required if not data.get(k)]
    if missing:
        print(json.dumps({"ok": False, "error": "missing_fields", "missing": missing}))
        raise SystemExit(2)
    red = {k: (redact(data[k], keep=8) if k in ("ticket", "_access") else data[k]) for k in data}
    red["ok"] = True
    red["mode"] = "from_session"
    print(json.dumps(red, indent=2))
    # Best-effort WS connect if websocket-client is available
    try:
        import websocket  # type: ignore
    except Exception as e:
        print(json.dumps({"ws_connect": "skipped", "reason": f"missing_dep:{e.__class__.__name__}"}))
        return
    host = data["address"]
    port = int(data["port"])
    ticket = data["ticket"]
    url = f"wss://{host}:{port}/primus/?STICKER={urllib.parse.quote(ticket)}"
    try:
        ws = websocket.create_connection(url, timeout=15, header=[f"User-Agent: {UA}"])
        ws.send('4{"type":"ProtocolRequired","version":"1.0.4","client":"ios","clientVersion":"1.74.14"}')
        msg = ws.recv()
        ws.close()
        print(json.dumps({"ws_connect": "ok", "first_frame": redact(str(msg), keep=120)}))
    except Exception as e:
        print(json.dumps({"ws_connect": "error", "error": e.__class__.__name__, "detail": str(e)[:200]}))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cold", action="store_true")
    ap.add_argument("--from-session", help="Path to session json with address,port,ticket,_access")
    args = ap.parse_args()
    if args.from_session:
        run_from_session(Path(args.from_session))
        return

    r1 = run_once()
    print(json.dumps(r1, indent=2))
    if not args.cold:
        return
    time.sleep(2)
    r2 = run_once()
    print(json.dumps(r2, indent=2))
    guest_ok = (r1.get("create_guest_status") == 200 and r2.get("create_guest_status") == 200)
    ticket_ok = bool(r1.get("ticket")) and bool(r2.get("ticket"))
    report = f"""# auth probe

cold={args.cold}
ok_both_guest_200={guest_ok}
ticket_obtained={ticket_ok}

## run1
```json
{json.dumps(r1, indent=2)}
```

## run2
```json
{json.dumps(r2, indent=2)}
```

Notes: tickets/tokens redacted. This probe records observed status/body shape only.
"""
    OUT.parent.mkdir(parents=True, exist_ok=True)
    blocked = OUT.parent / "auth_blocked.md"
    if ticket_ok:
        OUT.write_text(report)
        if blocked.exists():
            blocked.unlink()
        print(f"wrote {OUT}")
        return
    blocked.write_text(report.replace("# auth probe", "# auth probe BLOCKED", 1))
    if OUT.exists():
        OUT.unlink()
        print(f"deleted stale {OUT}")
    print(f"wrote {blocked}")
    raise SystemExit(2)


if __name__ == "__main__":
    main()
