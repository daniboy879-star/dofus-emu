#!/usr/bin/env python3
"""Best-effort ticket replay / game server connection probe.

Takes --session recon/session.json (or --ticket/--access/--host/--port).
Parses and validates required fields (address,port,ticket,_access), redacts in
output, and attempts a Primus/websocket connection if websocket-client is
available. Dofus Touch uses Primus; this is best-effort.

Exit codes:
  0 - validation/connect attempt completed (see output for result)
  1 - usage/validation/file error
  2 - missing dependency for connection attempt
"""
import argparse
import json
import socket
import ssl
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUIRED = ("address", "port", "ticket", "_access")


def redact(value, keep=6):
    if value is None:
        return None
    s = str(value)
    if not s:
        return s
    if len(s) <= keep:
        return f"[REDACTED](len={len(s)})"
    return s[:keep] + f"...(len={len(s)})"


def redact_session(obj):
    out = {}
    for k, v in (obj or {}).items():
        lk = k.lower()
        if lk in {"ticket", "_access", "access", "token", "apikey", "api_key", "authorization"}:
            out[k] = redact(v)
        elif "ticket" in lk or "token" in lk or "secret" in lk or "password" in lk:
            out[k] = redact(v)
        else:
            out[k] = v
    return out


def load_session(path):
    p = Path(path)
    if not p.is_absolute():
        p = (ROOT / p).resolve()
    if not p.exists():
        raise FileNotFoundError(f"session file not found: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("session JSON must be an object")
    return p, data


def validate_session(data):
    missing = [k for k in REQUIRED if k not in data or data[k] in (None, "")]
    if missing:
        raise ValueError(f"missing required fields: {missing}")
    port = data["port"]
    try:
        port = int(port)
    except Exception as e:
        raise ValueError(f"port must be integer: {port!r}") from e
    if not (1 <= port <= 65535):
        raise ValueError(f"port out of range: {port}")
    data = dict(data)
    data["port"] = port
    for k in ("address", "ticket", "_access"):
        if not isinstance(data[k], str) or not data[k].strip():
            raise ValueError(f"{k} must be a non-empty string")
        data[k] = data[k].strip()
    return data


def try_tcp_tls(address, port, timeout=8.0):
    """Best-effort TCP/TLS handshake; returns evidence dict."""
    ev = {"target": f"{address}:{port}", "tcp_ok": False, "tls_ok": False}
    t0 = time.time()
    try:
        with socket.create_connection((address, port), timeout=timeout) as sock:
            ev["tcp_ok"] = True
            ev["tcp_peer"] = str(sock.getpeername())
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            try:
                with ctx.wrap_socket(sock, server_hostname=address) as ssock:
                    ev["tls_ok"] = True
                    ev["tls_version"] = ssock.version()
                    ev["tls_cipher"] = ssock.cipher()[0] if ssock.cipher() else None
            except Exception as e:
                ev["tls_error"] = f"{type(e).__name__}: {e}"
    except Exception as e:
        ev["tcp_error"] = f"{type(e).__name__}: {e}"
    ev["dt_s"] = round(time.time() - t0, 3)
    return ev


def try_websocket(access, ticket, timeout=10.0):
    """Attempt Primus websocket connection. Best-effort."""
    try:
        import websocket  # websocket-client
    except Exception as e:
        return {
            "attempted": False,
            "missing_dep": "websocket-client",
            "import_error": f"{type(e).__name__}: {e}",
            "install_hint": "pip install websocket-client",
        }

    # Primus websocket transport is commonly exposed at /primus/websocket.
    # Try a small set of candidate URLs derived from _access.
    base = access.rstrip("/")
    candidates = [
        base + "/primus/websocket",
        base + "/primus?transport=websocket",
        base.replace("https://", "wss://").replace("http://", "ws://") + "/primus/websocket",
    ]
    # dedupe preserving order
    seen = set()
    urls = []
    for u in candidates:
        if u not in seen:
            seen.add(u)
            urls.append(u)

    evidence = {
        "attempted": True,
        "lib": f"websocket-client/{getattr(websocket, '__version__', 'unknown')}",
        "candidates": [redact(u, keep=60) for u in urls],
        "results": [],
    }

    for url in urls:
        r = {"url": redact(url, keep=60)}
        t0 = time.time()
        try:
            ws = websocket.create_connection(
                url,
                timeout=timeout,
                header=[
                    "User-Agent: Mozilla/5.0 (Linux; Android 10; SM-A515F) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/112.0.5615.137 Mobile Safari/537.36",
                    "Origin: https://proxyconnection.touch.dofus.com",
                ],
                sslopt={"cert_reqs": ssl.CERT_NONE, "check_hostname": False},
            )
            r["connected"] = True
            try:
                ws.settimeout(min(timeout, 5.0))
                first = ws.recv()
                if isinstance(first, bytes):
                    r["first_frame"] = {"type": "binary", "len": len(first), "head_hex": first[:32].hex()}
                else:
                    r["first_frame"] = {"type": "text", "len": len(first), "head": first[:200]}
            except websocket.WebSocketTimeoutException:
                r["first_frame"] = {"type": "timeout"}
            except Exception as e:
                r["first_frame_error"] = f"{type(e).__name__}: {e}"
            try:
                ws.close()
                r["close"] = "client_closed"
            except Exception as e:
                r["close_error"] = f"{type(e).__name__}: {e}"
        except Exception as e:
            r["connected"] = False
            r["error"] = f"{type(e).__name__}: {e}"
            # websocket-client often exposes close status in exception or .status_code
            status = getattr(e, "status_code", None)
            if status is not None:
                r["status_code"] = status
        r["dt_s"] = round(time.time() - t0, 3)
        evidence["results"].append(r)
        if r.get("connected"):
            break
    return evidence


def main():
    ap = argparse.ArgumentParser(description="Best-effort Dofus Touch ticket replay/connection probe")
    ap.add_argument("--session", default="recon/session.json", help="Path to session JSON (default: recon/session.json)")
    ap.add_argument("--ticket", help="Override ticket")
    ap.add_argument("--access", help="Override _access URL")
    ap.add_argument("--host", help="Override address/host")
    ap.add_argument("--port", type=int, help="Override port")
    ap.add_argument("--timeout", type=float, default=10.0, help="Connection timeout seconds")
    ap.add_argument("--no-connect", action="store_true", help="Validate/redact only, skip network connection")
    args = ap.parse_args()

    session_path = None
    data = {}
    if args.session:
        try:
            session_path, data = load_session(args.session)
        except FileNotFoundError as e:
            # if overrides provide all required fields, allow missing session file
            if not (args.ticket and args.access and args.host and args.port):
                print(json.dumps({"ok": False, "error": str(e), "hint": "provide --session or all of --ticket --access --host --port"}, indent=2))
                raise SystemExit(1)
            data = {}
        except Exception as e:
            print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}, indent=2))
            raise SystemExit(1)

    # apply overrides
    if args.host:
        data["address"] = args.host
    if args.port:
        data["port"] = args.port
    if args.ticket:
        data["ticket"] = args.ticket
    if args.access:
        data["_access"] = args.access

    try:
        data = validate_session(data)
    except Exception as e:
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}", "session_path": str(session_path) if session_path else None}, indent=2))
        raise SystemExit(1)

    report = {
        "ok": True,
        "session_path": str(session_path) if session_path else None,
        "session": redact_session(data),
        "validated_fields": list(REQUIRED),
    }
    print(json.dumps(report, indent=2))

    if args.no_connect:
        print(json.dumps({"connect": "skipped", "reason": "--no-connect"}, indent=2))
        return

    # Best-effort TCP/TLS to game address:port
    tcp_ev = try_tcp_tls(data["address"], data["port"], timeout=args.timeout)
    print(json.dumps({"tcp_tls_probe": tcp_ev}, indent=2))

    ws_ev = try_websocket(data["_access"], data["ticket"], timeout=args.timeout)
    print(json.dumps({"websocket_probe": ws_ev}, indent=2))

    if ws_ev.get("attempted") is False:
        print("MISSING DEP: websocket-client not available; TCP/TLS probe attempted. Install websocket-client for Primus/ws attempt.", file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
