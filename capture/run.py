#!/usr/bin/env python3
"""Start the passive Dofus Touch capture rig and keep it alive.

Everything is resumable: the collector appends to wire/<instance>/*, the page
sequence is read back from capture/state/<instance>.json, and each browser
restart gets a new generation id. No human input is needed after a kill -9.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CAPTURE = ROOT / "capture"


def client_version() -> dict:
    bundle = ROOT / "client" / "www" / "build" / "script.js"
    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    return {
        "appVersion": "3.14.3",
        "buildVersion": "1.74.8",
        "versionCode": "3014003",
        "bundle_sha256": digest,
        "bundle_bytes": bundle.stat().st_size,
        "version_id": digest[:12],
    }


def read_state(instance: str) -> dict:
    p = CAPTURE / "state" / (instance + ".json")
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {"seq": 0, "pageSeq": 0, "frames": 0, "generation": None}


def healthy(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", default="default")
    ap.add_argument("--web-port", type=int, default=8765)
    ap.add_argument("--collector-port", type=int, default=8766)
    ap.add_argument("--cdp-port", type=int, default=9223)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--duration", type=int, default=0, help="seconds; 0 = forever")
    args = ap.parse_args()

    import shutil
    for cmd in ["node", sys.executable]:
        if shutil.which(cmd) is None and not Path(cmd).exists():
            print(f"[run] missing required command: {cmd}", file=sys.stderr)
            return 1
    if not args.no_browser:
        chrome = os.environ.get("DOFUS_CHROME")
        if chrome:
            if not Path(chrome).exists() and shutil.which(chrome) is None:
                print(f"[run] DOFUS_CHROME not found: {chrome}", file=sys.stderr)
                return 1
        else:
            found = any(shutil.which(c) for c in ["chromium", "chromium-browser", "google-chrome-stable", "google-chrome"])
            if not found:
                print("[run] no Chromium/Chrome found; set DOFUS_CHROME or install chromium, or use --no-browser", file=sys.stderr)
                return 1
    version = client_version()
    (CAPTURE / "version.json").write_text(json.dumps(version, indent=2) + "\n")
    env = os.environ.copy()
    env.update({
        "DOFUS_INSTANCE": args.instance,
        "DOFUS_CLIENT_VERSION": version["version_id"],
        "DOFUS_WEB_PORT": str(args.web_port),
        "DOFUS_CAPTURE_PORT": str(args.collector_port),
        "DOFUS_CAPTURE_URL": f"http://127.0.0.1:{args.collector_port}",
        "DOFUS_CDP_PORT": str(args.cdp_port),
    })

    children: list[subprocess.Popen] = []
    stopping = False

    def stop_children():
        for c in children:
            if c.poll() is None:
                c.terminate()
        for c in children:
            try:
                c.wait(timeout=5)
            except subprocess.TimeoutExpired:
                c.kill()

    def on_signal(_signum, _frame):
        nonlocal stopping
        stopping = True
        stop_children()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    def wait_healthy(url: str, timeout_s: float = 15.0) -> bool:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if healthy(url):
                return True
            time.sleep(0.2)
        return False

    collector_url = f"http://127.0.0.1:{args.collector_port}/__health"
    if not healthy(collector_url):
        env["DOFUS_GENERATION"] = "collector-boot"
        children.append(subprocess.Popen(["node", str(CAPTURE / "collector.js")], cwd=ROOT, env=env))
        if not wait_healthy(collector_url):
            print(f"[run] collector failed to become healthy: {collector_url}", file=sys.stderr)
            stop_children()
            return 1

    web_url = f"http://127.0.0.1:{args.web_port}/standalone.html"
    if not healthy(web_url):
        env["DOFUS_GENERATION"] = "web-boot"
        children.append(subprocess.Popen(
            ["node", str(ROOT / "tools" / "linux-web-server.js")], cwd=ROOT, env=env))
        if not wait_healthy(web_url):
            print(f"[run] web server failed to become healthy: {web_url}", file=sys.stderr)
            stop_children()
            return 1

    children.append(subprocess.Popen(
        [sys.executable, str(CAPTURE / "decode_loop.py"), "--instance", args.instance],
        cwd=ROOT, env=env))

    deadline = time.time() + args.duration if args.duration else None
    generation = 0
    while not stopping:
        if deadline and time.time() >= deadline:
            break
        if args.no_browser:
            time.sleep(1)
            continue
        state = read_state(args.instance)
        env["DOFUS_GENERATION"] = f"g{generation}-{int(time.time())}"
        env["DOFUS_PAGE_FROM"] = str(state.get("pageSeq", 0))
        env["DOFUS_PROFILE"] = str(CAPTURE / "profile" / args.instance)
        from urllib.parse import urlencode
        params = urlencode({
            "capture": "1",
            "appVersion": version["appVersion"],
            "buildVersion": version["buildVersion"],
            "versionCode": version["versionCode"],
            "instance": args.instance,
            "generation": env["DOFUS_GENERATION"],
            "clientVersion": version["version_id"],
            "pageFrom": env["DOFUS_PAGE_FROM"],
        })
        env["DOFUS_PAGE_URL"] = f"http://127.0.0.1:{args.web_port}/standalone.html?{params}"
        proc = subprocess.Popen(["node", str(CAPTURE / "driver.js")], cwd=ROOT, env=env)
        children.append(proc)
        try:
            proc.wait(timeout=max(1, int(deadline - time.time())) if deadline else None)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait()
        children.remove(proc)
        generation += 1
        if not stopping:
            print(f"[run] browser exited, restarting as generation {generation}", flush=True)
            time.sleep(2)

    stop_children()
    return 0


if __name__ == "__main__":
    sys.exit(main())
