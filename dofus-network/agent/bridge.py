"""Where the client bridge actually is.

The bridge binds a port at startup and publishes it to `bridge_port.txt`. Hardcoding
8893 on this side was a real outage: something on the machine held 8893, the bridge
fell back (or failed), and every directive went to a port nobody was serving. The
symptom was "the app is running but the AI does nothing" — the loop took one step,
every call failed, and it exited looking like it had finished.

So: ask the bridge where it is, fall back to the documented default only when there is
no answer. One resolver, used by every caller, because three copies of a default port
is three chances to disagree.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

from generated.contracts import validate_bridge_health

logger = logging.getLogger(__name__)

DEFAULT_PORT = int(os.environ.get("DOFUS_BRIDGE_PORT", "8893"))

# Direct opener for loopback calls. urllib.request.urlopen honours HTTP_PROXY from
# the environment; a globally-set proxy (e.g. VPN client) would route 127.0.0.1
# through it, adding a hop and a failure point. Loopback must never be proxied.
_NO_PROXY = urllib.request.ProxyHandler({})
_LOCAL_OPENER = urllib.request.build_opener(_NO_PROXY)
_ENV_OPENER = urllib.request.build_opener()

SECRET_FILENAME = "local_secret"


def local_opener() -> urllib.request.OpenerDirector:
    """An opener that ignores HTTP_PROXY/HTTPS_PROXY. Use it for 127.0.0.1."""
    return _LOCAL_OPENER


def opener_for(url: str) -> urllib.request.OpenerDirector:
    """Direct opener for a loopback URL, the environment's opener otherwise."""
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        host = ""
    return _LOCAL_OPENER if host in ("127.0.0.1", "localhost", "::1", "0.0.0.0") else _ENV_OPENER


def app_data_root() -> Path:
    """Per-user data directory, resolved the same way on every platform.

    Matches .NET LocalApplicationData: %LOCALAPPDATA% on Windows, $XDG_DATA_HOME
    (or ~/.local/share) on Linux. `DOFUS_APP_DATA_ROOT` overrides both sides.
    """
    explicit = os.environ.get("DOFUS_APP_DATA_ROOT", "").strip()
    if explicit:
        return Path(explicit)
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / "DofusFarm"
    if os.name == "nt":
        return Path.home() / "AppData" / "Local" / "DofusFarm"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "DofusFarm"


def state_dir() -> Path:
    return app_data_root()


def _secret_path() -> Path:
    return state_dir() / SECRET_FILENAME


def ensure_local_secret() -> str:
    """Return this run's secret, creating the per-user file if absent.

    `DOFUS_RUN_TOKEN` wins when set (exported by run_brain.py/net/orchestrator.py).
    Otherwise the file is authoritative; first process creates it atomically.
    Name is for authorisation only — not `DOFUS_SESSION_TOKEN` (provenance token).
    """
    env = os.environ.get("DOFUS_RUN_TOKEN", "").strip()
    if env:
        return env
    path = _secret_path()
    try:
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    except OSError as exc:
        logger.debug("[bridge] secret read failed: %s", exc)
    candidate = secrets.token_hex(32)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(fd, candidate.encode("ascii"))
        finally:
            os.close(fd)
        return candidate
    except FileExistsError:
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    except OSError:
        return ""


def local_secret() -> str:
    """Secret every loopback caller must present, or "" when unavailable.

    Read on every call (no cache): the host may create the file after a service
    has started.
    """
    return ensure_local_secret()


def local_headers() -> dict:
    """Authorization header for a loopback call, or {} when no secret exists."""
    secret = local_secret()
    return {"Authorization": "Bearer " + secret} if secret else {}


def bridge_port() -> int:
    """Port the bridge published, or the default if unknown."""
    try:
        port = int((state_dir() / "bridge_port.txt").read_text(encoding="utf-8").strip())
        return port if 0 < port < 65536 else DEFAULT_PORT
    except (OSError, ValueError):
        return DEFAULT_PORT


def directive_url(host: str = "127.0.0.1") -> str:
    return "http://%s:%d/directive" % (host, bridge_port())


def base_url(host: str = "127.0.0.1") -> str:
    return "http://%s:%d/" % (host, bridge_port())


def reachable(host: str = "127.0.0.1", timeout: float = 1.5) -> bool:
    """Is anything answering at the bridge's advertised port?

    TCP connect is insufficient: a force-killed host can leave a socket the kernel
    still accepts on. Demand an HTTP response.
    """
    try:
        request = urllib.request.Request(base_url(host), headers=local_headers())
        local_opener().open(request, timeout=timeout)
        return True
    except urllib.error.HTTPError:
        return True
    except Exception:  # noqa: BLE001 - timeout/refused/reset all mean "not there"
        return False


def client_count(host: str = "127.0.0.1", timeout: float = 2.0) -> Optional[int]:
    """Number of client windows the host has open, or None if unknown.

    `GET /agent/health` costs no game packet. A directive is not an alternative:
    with no window the bridge answers "no client instance is running" without
    reaching a page.
    """
    url = "http://%s:%d/agent/health" % (host, bridge_port())
    request = urllib.request.Request(url, headers=local_headers())
    try:
        with local_opener().open(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001 - any failure means "unknown", never "zero"
        return None
    if not isinstance(payload, dict) or validate_bridge_health(payload) or payload.get("status") != "ok":
        return None
    count = payload.get("instances")
    return count if isinstance(count, int) and count >= 0 else None
