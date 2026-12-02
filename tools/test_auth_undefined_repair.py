#!/usr/bin/env python3
"""Offline checks for undefined-auth repair (shim + linux-web-server).

Covers the real bug: early WebAuth init produced same-origin URLs like
/undefinedtoken/create-guest. The shim repairs fetch URLs/bodies at the
transport boundary; the Linux web server 302-redirects malformed undefined
auth navigations to https://auth.ankama.com with safe defaults.

Limits documented by design (not fully asserted here): shim body repair only
inspects string and URLSearchParams init bodies; Request bodies are not read;
FormData/Blob/stream bodies are not inspected.
"""
from __future__ import annotations

import http.client
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHIM = ROOT / "client/www/js/cordova-standalone-shim.js"
SERVER = ROOT / "tools/linux-web-server.js"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def http_get(port: int, path: str, timeout: float = 5.0):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    conn.request("GET", path)
    resp = conn.getresponse()
    body = resp.read()
    headers = dict(resp.getheaders())
    conn.close()
    return resp.status, headers, body


def assert_true(cond: bool, msg: str):
    if not cond:
        raise AssertionError(msg)


def test_shim_contains_repair():
    src = SHIM.read_text(encoding="utf-8")
    for needle in [
        "function repairAuthUrl(value)",
        "function repairAuthBody(body)",
        "window.__dfRepairAuthUrl = repairAuthUrl",
        "undefined(token\\/|login\\/|register-direct\\/)",
        "new Request(repairedUrl, input)",
        "URLSearchParams",
        "FormData/Blob/ArrayBuffer/ReadableStream bodies are not",
    ]:
        assert_true(needle in src, f"shim missing: {needle}")
    assert_true("indexOf('undefined') === -1) return value;" in src, "shim should guard on undefined")
    print("PASS shim contains repair functions/guards")


def test_node_check():
    r = subprocess.run(["node", "--check", str(SERVER)], cwd=ROOT, capture_output=True, text=True)
    assert_true(r.returncode == 0, f"node --check failed: {r.stderr}\n{r.stdout}")
    print("PASS node --check tools/linux-web-server.js")


def test_shim_repair_node():
    # Exercise repairAuthUrl in Node with minimal window mock.
    harness = r"""
const vm = require('vm');
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
const sandbox = {
  console: {log(){}, error(){}, warn(){}},
  setTimeout(fn){ try{fn();}catch(e){} return 0; },
  setInterval(){ return 0; },
  clearInterval(){},
  URL, URLSearchParams, TextEncoder, btoa: s=>Buffer.from(s,'binary').toString('base64'),
  window: {},
  document: { readyState:'complete', addEventListener(){}, createEvent(){ return {initEvent(){}}; }, dispatchEvent(){}, body:null, documentElement:null, createElement(){ return {}; } },
  navigator: {},
  Navigator: { prototype: {} },
};
sandbox.window = sandbox;
sandbox.window.window = sandbox.window;
sandbox.window.Config = { webAuth: { clientId: 18, browserLink: 'https://dt-proxy-production-login.ankama-games.com/authorized', referer: 'https://www.dofus-touch.com/' } };
sandbox.window.chrome = { webview: { postMessage(){}, addEventListener(){} } };
sandbox.window.localStorage = { getItem(){ return null; }, setItem(){}, removeItem(){} };
sandbox.window.crypto = { subtle: { digest: async()=>new ArrayBuffer(32) } };
vm.createContext(sandbox);
vm.runInContext(src, sandbox);
const repair = sandbox.window.__dfRepairAuthUrl;
function assert(c,m){ if(!c){ console.error('FAIL',m); process.exit(2); } }
const u1 = repair('/undefinedtoken/create-guest?client_id=undefined&redirect_uri=x');
assert(u1.startsWith('https://auth.ankama.com/token/create-guest'), 'token path: '+u1);
assert(u1.includes('client_id=18'), 'client_id filled: '+u1);
assert(!u1.includes('undefined'), 'no undefined: '+u1);
const u2 = repair('http://127.0.0.1:8765/undefinedlogin/?client_id=undefined');
assert(u2.startsWith('https://auth.ankama.com/login/'), 'login: '+u2);
const u3 = repair('https://auth.ankama.com/token/create-guest?client_id=18');
assert(u3 === 'https://auth.ankama.com/token/create-guest?client_id=18', 'normal untouched: '+u3);
const u4 = repair('/something/undefinedevil/token/foo');
assert(u4 === '/something/undefinedevil/token/foo', 'arbitrary undefined not rewritten: '+u4);
console.log('OK');
"""
    os.makedirs("/tmp/opencode", exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".js", dir="/tmp/opencode", delete=False) as f:
        f.write(harness)
        harness_path = f.name
    try:
        r = subprocess.run(["node", harness_path, str(SHIM)], cwd=ROOT, capture_output=True, text=True, timeout=20)
        assert_true(r.returncode == 0, f"shim node harness failed: rc={r.returncode}\nstdout={r.stdout}\nstderr={r.stderr}")
        assert_true("OK" in r.stdout, f"shim node harness missing OK: {r.stdout}\n{r.stderr}")
        print("PASS shim repairAuthUrl behavior in node harness")
    finally:
        try:
            os.unlink(harness_path)
        except OSError:
            pass


def test_server_redirects():
    port = free_port()
    env = os.environ.copy()
    env["DOFUS_WEB_PORT"] = str(port)
    os.makedirs("/tmp/opencode", exist_ok=True)
    log = Path(tempfile.mkdtemp(prefix="auth-repair-", dir="/tmp/opencode")) / "server.log"
    with log.open("w") as lf:
        proc = subprocess.Popen(["node", str(SERVER)], cwd=ROOT, env=env, stdout=lf, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 10
            up = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"server exited early: {log.read_text()[-2000:]}")
                try:
                    status, _, _ = http_get(port, "/__oauth_poll")
                    if status == 200:
                        up = True
                        break
                except Exception:
                    pass
                time.sleep(0.1)
            assert_true(up, f"server did not start: {log.read_text()[-2000:]}")

            status, headers, _ = http_get(port, "/undefinedlogin/?client_id=undefined&redirect_uri=undefined&origin_tracker=undefined")
            loc = headers.get("Location") or headers.get("location") or ""
            assert_true(status == 302, f"undefinedlogin expected 302 got {status}")
            assert_true(loc.startswith("https://auth.ankama.com/login/?"), f"bad location: {loc}")
            assert_true("client_id=18" in loc, f"missing client_id default: {loc}")
            assert_true("redirect_uri=https%3A%2F%2Fdt-proxy-production-login.ankama-games.com%2Fauthorized" in loc, f"missing redirect_uri default: {loc}")
            assert_true("origin_tracker=https%3A%2F%2Fwww.dofus-touch.com%2F" in loc, f"missing origin_tracker default: {loc}")
            assert_true("undefined" not in loc, f"undefined leaked into redirect: {loc}")
            print("PASS redirect undefinedlogin with safe defaults")

            status, headers, _ = http_get(port, "/undefinedregister-direct/?client_id=undefined&redirect_uri=undefined")
            loc = headers.get("Location") or headers.get("location") or ""
            assert_true(status == 302, f"undefinedregister-direct expected 302 got {status}")
            assert_true(loc.startswith("https://auth.ankama.com/register-direct/?"), f"bad location: {loc}")
            assert_true("client_id=18" in loc, f"missing client_id default: {loc}")
            assert_true("undefined" not in loc, f"undefined leaked: {loc}")
            print("PASS redirect undefinedregister-direct with safe defaults")

            status, headers, _ = http_get(port, "/undefinedtoken/create-guest?client_id=undefined")
            loc = headers.get("Location") or headers.get("location") or ""
            assert_true(status == 302, f"undefinedtoken expected 302 got {status}")
            assert_true(loc.startswith("https://auth.ankama.com/token/create-guest"), f"bad location: {loc}")
            assert_true("client_id=18" in loc, f"missing client_id default: {loc}")
            assert_true("undefined" not in loc, f"undefined leaked: {loc}")
            print("PASS redirect undefinedtoken/create-guest with safe defaults")

            status, headers, _ = http_get(port, "/undefinedevil/phish")
            assert_true(status != 302, f"arbitrary undefined path should not redirect, got 302 {headers}")
            print("PASS no redirect for arbitrary /undefinedevil path")

            status, headers, _ = http_get(port, "/login/normal")
            assert_true(status != 302, f"normal path should not redirect, got 302 {headers}")
            print("PASS no redirect for normal path")

            status, headers, _ = http_get(port, "/@evil.com")
            assert_true(status != 302, f"weird path should not redirect, got 302 {headers}")
            print("PASS no redirect for unrelated path")

            status, headers, body = http_get(port, "/__capture/inject.js?instance=test&generation=g&clientVersion=1.0.0&pageFrom=0")
            assert_true(status == 200, f"capture inject expected 200 got {status}: {body[:200]!r}")
            ct = (headers.get("Content-Type") or headers.get("content-type") or "").lower()
            assert_true("javascript" in ct, f"bad content-type: {ct}")
            text = body.decode("utf-8", errors="replace")
            assert_true(len(text) > 100, "inject.js too small")
            assert_true("test" in text or "1.0.0" in text or "pageFrom" in text.lower() or "collector" in text.lower(), "inject output missing expected content")
            print("PASS renderInject path serves /__capture/inject.js")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def main() -> int:
    tests = [
        test_shim_contains_repair,
        test_node_check,
        test_shim_repair_node,
        test_server_redirects,
    ]
    failed = 0
    for t in tests:
        try:
            t()
        except Exception as e:
            failed += 1
            print(f"FAIL {t.__name__}: {e}")
    if failed:
        print(f"\n{failed} test(s) failed")
        return 1
    print(f"\nAll {len(tests)} checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
