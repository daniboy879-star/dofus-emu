"""Focused tests for the secret audit.

Everything here is offline: the remote engine is exercised through a fake
``pygitguardian`` module so the policy-break and API-error paths are provable
without credentials or network access.

    python -m unittest tools.test_security_audit -v
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tools import security_audit as audit  # noqa: E402


def _fake_token(prefix: str, length: int = 36) -> str:
    return prefix + ("A" * length)


def _fake_secret() -> str:
    # Built at runtime so this test file is not itself a scanner finding.
    return "super" + "secret" + "value" + "123"


class RedactionTests(unittest.TestCase):
    def test_redact_never_contains_secret_material(self):
        secret = "Zq7xK"
        out = audit._redact(secret)
        self.assertEqual(out, audit.REDACTED)
        self.assertNotIn(secret, out)
        self.assertNotIn("Zq7x", out)
        self.assertNotIn("(5 chars)", out)


class LocalRuleTests(unittest.TestCase):
    def _scan(self, text: str, name: str = "sample.txt"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / name
            target.write_text(text, encoding="utf-8")
            return audit.scan_paths(only=target, root=root)[0]

    def test_private_key_block_is_detected(self):
        # Constructed so this test file does not contain a key-shaped header.
        text = "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIE..."
        rows = self._scan(text)
        self.assertTrue(any(r["rule"] == "private-key-block" for r in rows), rows)

    def test_github_pat_is_detected(self):
        rows = self._scan("token = " + _fake_token("github_pat_", 24))
        self.assertTrue(any(r["rule"] == "github-token" for r in rows), rows)

    def test_json_credential_is_detected(self):
        rows = self._scan('{"password": "%s"}' % _fake_secret())
        self.assertTrue(any(r["rule"] == "credential-assignment" for r in rows), rows)

    def test_yaml_and_env_credentials_are_detected(self):
        for text in ("password: %s\n" % _fake_secret(),
                     "PASSWORD=%s\n" % _fake_secret(),
                     "client_secret: %s\n" % _fake_secret()):
            rows = self._scan(text)
            self.assertTrue(
                any(r["rule"] == "credential-assignment" for r in rows), text)

    def test_placeholders_and_interpolation_are_ignored(self):
        for text in ('password = "${DB_PASSWORD}"\n',
                     'password = os.environ["DB_PASSWORD"]\n',
                     'password = "changeme"\n',
                     'password = "[redacted]"\n'):
            self.assertEqual(self._scan(text), [], text)

    def test_findings_never_serialize_the_secret(self):
        secret = _fake_secret()
        rows = self._scan('{"password": "%s"}' % secret)
        self.assertTrue(rows)
        self.assertNotIn(secret, json.dumps(rows))


class _Detail:
    def __init__(self, status_code=None, detail="error"):
        self.status_code = status_code
        self.detail = detail


class _Break:
    def __init__(self, match):
        self.break_type = "Generic High Entropy Secret"
        self.validity = "valid"
        self.matches = [types.SimpleNamespace(line_start=7, match=match)]


class _ScanResult:
    def __init__(self, breaks=None):
        self.policy_breaks = breaks or []


class _MultiScanResult:
    def __init__(self, results):
        self.scan_results = results


class _FakeClient:
    mode = "findings"
    last_batch = None

    def __init__(self, api_key=None):
        pass

    def multi_content_scan(self, documents, all_secrets=True):
        _FakeClient.last_batch = documents
        if _FakeClient.mode == "detail":
            return _Detail(status_code=401, detail="Invalid API key")
        if _FakeClient.mode == "transport":
            raise RuntimeError("connection reset")
        return _MultiScanResult([
            _ScanResult([_Break(_fake_token("ghp_"))]) for _ in documents
        ])


def _install_fake_client(mode: str):
    _FakeClient.mode = mode
    package = types.ModuleType("pygitguardian")
    package.GGClient = _FakeClient
    models = types.ModuleType("pygitguardian.models")
    models.Detail = _Detail
    models.ScanResult = _ScanResult
    models.MultiScanResult = _MultiScanResult
    package.models = models
    sys.modules["pygitguardian"] = package
    sys.modules["pygitguardian.models"] = models


class RemoteTests(unittest.TestCase):
    def setUp(self):
        self._saved = {k: sys.modules.get(k) for k in
                       ("pygitguardian", "pygitguardian.models")}
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "a.py").write_text("clean = True\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()
        for key, value in self._saved.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value

    def test_remote_reads_policy_breaks(self):
        _install_fake_client("findings")
        findings, sent = audit.scan_remote(root=self.root, api_key="k")
        self.assertEqual(sent, 1)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["match"], audit.REDACTED)

    def test_remote_detail_is_setup_error(self):
        _install_fake_client("detail")
        with self.assertRaises(RuntimeError) as ctx:
            audit.scan_remote(root=self.root, api_key="k")
        self.assertIn("401", str(ctx.exception))

    def test_remote_transport_is_setup_error(self):
        _install_fake_client("transport")
        with self.assertRaises(RuntimeError):
            audit.scan_remote(root=self.root, api_key="k")

    def test_remote_size_limit_is_explicit(self):
        _install_fake_client("findings")
        big = self.root / "big.txt"
        big.write_text("a" * (1024 * 1024 + 8), encoding="utf-8")
        with self.assertRaises(RuntimeError) as ctx:
            audit.scan_remote(root=self.root, api_key="k")
        self.assertIn("1 MiB", str(ctx.exception))

    def test_remote_batches_in_twenty(self):
        _install_fake_client("findings")
        for i in range(25):
            (self.root / ("f%02d.py" % i)).write_text("x = %d\n" % i, encoding="utf-8")
        findings, sent = audit.scan_remote(root=self.root, api_key="k")
        self.assertEqual(sent, 26)
        self.assertEqual(len(_FakeClient.last_batch), 6)
        self.assertEqual(len(findings), 26)


class CliTests(unittest.TestCase):
    def test_json_report_stdout_is_one_document(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clean = root / "clean.py"
            clean.write_text("x = 1\n", encoding="utf-8")
            report = root / "report.json"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = audit.main(["--local", "--json", "--report", str(report),
                                   "--path", str(clean)])
            self.assertEqual(code, 0)
            parsed = json.loads(out.getvalue())
            self.assertEqual(parsed["engine"], "local")
            self.assertEqual(json.loads(report.read_text(encoding="utf-8")), parsed)

    def test_missing_report_directory_is_setup_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clean = root / "clean.py"
            clean.write_text("x = 1\n", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = audit.main(["--local", "--json",
                                   "--report", str(root / "missing" / "r.json"),
                                   "--path", str(clean)])
            self.assertEqual(code, 2)

    def test_forced_remote_without_key_is_setup_error(self):
        saved = {k: os.environ.pop(k, None)
                 for k in ("GITGUARDIAN_API_KEY", "GG_API_KEY")}
        try:
            code = audit.main(["--remote", "--json"])
        finally:
            for key, value in saved.items():
                if value is not None:
                    os.environ[key] = value
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
