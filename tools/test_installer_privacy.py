"""Exercise the release privacy checks on synthetic installer payloads."""
from io import BytesIO
from pathlib import Path
import unittest
from zipfile import ZipFile

from tools import check_installer_privacy as privacy
from tools import payload_audit


def package(extra=None):
    contents = {name: b"binary-fixture" for name in privacy.PROJECT_BINARIES}
    contents.update({name: b"" for name in payload_audit.EMPTY_CONFIG})
    contents.update(extra or {})
    blob = BytesIO()
    with ZipFile(blob, "w") as archive:
        for name, data in contents.items():
            archive.writestr(name, data)
    return blob.getvalue()


class InstallerPrivacyTests(unittest.TestCase):
    def test_packaged_reference_data_remains_allowed(self):
        blob = package({"dofus-network/data/cache/items.json": b"{}"})
        self.assertEqual({}, privacy.audit(blob))

    def test_original_cpu_preview_assets_can_ship(self):
        root = Path(__file__).resolve().parents[1]
        names = payload_audit.CPU_ASSETS
        blob = package({name: (root / name).read_bytes() for name in names})
        base, count, offset, size = payload_audit.find_zip(blob)
        rows = payload_audit.central_directory(blob, base, offset, size, count)
        self.assertEqual([], payload_audit.preview_asset_problems(blob, base, rows))
        verdict = payload_audit.gate(rows, len(blob))
        self.assertFalse(verdict["forbidden"])
        self.assertTrue(set(names).isdisjoint(verdict["missing_required"]))

    def test_release_audit_catches_missing_metadata_and_model_placeholder(self):
        blob = package({payload_audit.CPU_GRAPH: b"version https://git-lfs.github.com/spec/v1\n",
                        payload_audit.CPU_METADATA + ".old": b"{}"})
        base, count, offset, size = payload_audit.find_zip(blob)
        rows = payload_audit.central_directory(blob, base, offset, size, count)
        verdict = payload_audit.gate(rows, len(blob), preview_problems=payload_audit.preview_asset_problems(
            blob, base, rows))
        self.assertIn(payload_audit.CPU_METADATA, verdict["missing_required"])
        self.assertEqual([payload_audit.CPU_GRAPH], verdict["invalid_preview_assets"])

    def test_release_audit_rejects_a_changed_hidden_graph(self):
        root = Path(__file__).resolve().parents[1]
        name = "dofus-network/models/tool_policy_hidden.onnx"
        data = bytearray((root / name).read_bytes())
        data[-1] ^= 1
        blob = package({name: bytes(data)})
        base, count, offset, size = payload_audit.find_zip(blob)
        rows = payload_audit.central_directory(blob, base, offset, size, count)
        self.assertEqual(payload_audit.preview_asset_problems(blob, base, rows), [name])

    def test_operator_files_cannot_escape_through_another_package_path(self):
        paths = [
            "assets/.env", "scripts/bin/.env.local", "runtimes/accounts.txt",
            "dofus-network/data/learned_memory.json", "dofus-network/data/kb/posteriors.json",
            "dofus-network/data/knowledge/learned_facts.jsonl", "logs/session.log.1",
            "dofus-network/data/problem_rows.jsonl", "dofus-network/models/problem_net.json",
            "client/TRAJECTORIES/sample.jsonl", "release/community/contributions/report.json",
        ]
        blob = package({p: b"fixture" for p in paths})
        findings = privacy.audit(blob)
        for path in paths:
            with self.subTest(path=path):
                self.assertIn("private-runtime-data", findings.get(path, []))
        base, count, offset, size = payload_audit.find_zip(blob)
        rows = payload_audit.central_directory(blob, base, offset, size, count)
        self.assertEqual(len(paths), payload_audit.gate(rows, len(blob))["forbidden"]["private-runtime-entries"])

    def test_even_comments_in_local_configuration_are_private(self):
        blob = package({name: b"# fixture comment" for name in payload_audit.EMPTY_CONFIG})
        findings = privacy.audit(blob)
        for name in payload_audit.EMPTY_CONFIG:
            self.assertIn("nonempty-private-config", findings[name])


if __name__ == "__main__":
    unittest.main()
