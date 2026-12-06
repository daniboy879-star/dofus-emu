"""Offline release bookkeeping tests for the Python updater launched by the Linux desktop."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from tools import sync_client_build as sync


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        stack = self.addCleanup
        area = tempfile.TemporaryDirectory()
        stack(area.cleanup)
        self.root = Path(area.name)
        self.www = self.root / "client/www"
        self.mirror = self.root / "desktop/client/www"
        for name, value in {
            "ROOT": self.root, "CLIENT_WWW": self.www, "BUILD_DIR": self.www / "build",
            "STAMP_PATH": self.www / "build_stamp.json", "ARCHIVES_DIR": self.root / "client/archives",
            "BEAUTIFIED": self.root / "client/beautified/script.js", "RECON_CELL_BITS": self.root / "recon/cell_bits.json",
            "GITIGNORE": self.root / ".gitignore"
        }.items():
            p = patch.object(sync, name, value)
            p.start()
            stack(p.stop)
        self.script = b'window.buildVersion="1.2.3";\n'
        self.prepared = self.script + b'// locally prepared presentation\n'
        self.css = b'body{color:blue}'
        self.manifest = {"files": {
            "build/script.js": {"filename": "build/script.js", "version": "js1"},
            "build/styles-native.css": {"filename": "build/styles-native.css", "version": "css1"},
            "build/decor.svg": {"filename": "build/decor.svg", "version": "new-decor"},
        }}
        self.assets = {"assetsVersion": "1", "staticDataVersion": "2", "changedFiles": []}
        for index, root in enumerate((self.www, self.mirror)):
            (root / "build").mkdir(parents=True)
            (root / "build/script.js").write_bytes(self.prepared)
            (root / "build/styles-native.css").write_bytes(self.css)
            (root / "build/decor.svg").write_bytes(b'<svg/>')
            self.write_json(root / "manifest.json", self.manifest)
            self.write_json(root / "assetsVersions.json", self.assets)
            self.write_json(root / "build_stamp.json", sync.build_remote_stamp(self.manifest, self.assets, self.script))
            self.write_json(root / "client_version.json", {
                "build/script.js": "js1", "build/styles-native.css": "css1",
                "build/decor.svg": f"installed-{index}"})
        self.before = self.files()

    @staticmethod
    def write_json(path, body):
        path.write_text(json.dumps(body), encoding="utf-8")

    def files(self):
        return {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def update_css(self):
        self.css = b'body{color:green}'
        self.manifest["files"]["build/styles-native.css"]["version"] = "css2"

    def run_updater(self, check=False, diagnostics=None, latest_manifest=None):
        with contextlib.ExitStack() as saved:
            saved.enter_context(patch.object(sync, "fetch_remote", return_value=(
                self.manifest, self.assets, {"script.js": self.script, "styles-native.css": self.css}, self.script)))
            def metadata(url):
                if url.endswith("/manifest.json"):
                    return self.manifest if latest_manifest is None else latest_manifest
                if url.endswith("/assetsVersions.json"):
                    return self.assets
                raise AssertionError("Unexpected metadata URL")
            saved.enter_context(patch.object(sync, "fetch_json", side_effect=metadata))
            saved.enter_context(patch.object(sync, "run_extract_cell_flags", side_effect=diagnostics))
            saved.enter_context(patch.object(sync.sys, "argv", ["sync_client_build.py"] + (["--check-only"] if check else [])))
            saved.enter_context(contextlib.redirect_stdout(io.StringIO()))
            saved.enter_context(contextlib.redirect_stderr(io.StringIO()))
            return sync.main()

    def test_css_only_preserves_local_script_assets_and_unrelated_receipts(self):
        self.update_css()
        self.assertEqual(self.run_updater(check=True), 2)
        self.assertEqual(self.files(), self.before)
        self.assertEqual(self.run_updater(), 0)
        for index, root in enumerate((self.www, self.mirror)):
            self.assertEqual((root / "build/script.js").read_bytes(), self.prepared)
            self.assertEqual((root / "build/styles-native.css").read_bytes(), self.css)
            self.assertEqual((root / "build/decor.svg").read_bytes(), b'<svg/>')
            receipt = json.loads((root / "client_version.json").read_text())
            self.assertEqual(receipt, {"build/script.js": "js1", "build/styles-native.css": "css2",
                                       "build/decor.svg": f"installed-{index}"})
        self.assertEqual(self.run_updater(check=True), 0)

    def test_missing_and_stale_mirror_with_current_primary(self):
        import shutil
        shutil.rmtree(self.mirror)
        self.mirror.mkdir()
        self.assertEqual(self.run_updater(check=True), 2)
        self.assertEqual(list(self.mirror.iterdir()), [])
        self.assertEqual(self.run_updater(), 0)
        self.assertEqual((self.mirror / "build/script.js").read_bytes(), self.prepared)
        self.assertEqual((self.mirror / "build/styles-native.css").read_bytes(), self.css)
        self.assertNotIn("build/decor.svg", json.loads((self.mirror / "client_version.json").read_text()))
        (self.mirror / "build/styles-native.css").unlink()
        receipt = self.mirror / "client_version.json"
        self.write_json(receipt, {"build/script.js": "old"})
        self.assertEqual(self.run_updater(check=True), 2)
        self.assertEqual(self.run_updater(), 0)
        self.assertEqual(self.run_updater(check=True), 0)

    def test_single_copy_installation_has_no_optional_mirror_created(self):
        import shutil
        shutil.rmtree(self.root / "desktop")
        self.assertEqual(self.run_updater(check=True), 0)
        self.update_css()
        self.assertEqual(self.run_updater(check=True), 2)
        self.assertEqual(self.run_updater(), 0)
        self.assertFalse((self.root / "desktop").exists())
        self.assertEqual((self.www / "build/styles-native.css").read_bytes(), self.css)
        self.assertEqual(self.run_updater(check=True), 0)

    def test_feed_rollover_cannot_install_or_archive_mixed_bodies(self):
        import copy
        self.update_css()
        latest = copy.deepcopy(self.manifest)
        latest["files"]["build/styles-native.css"]["version"] = "css3"
        self.assertEqual(self.run_updater(latest_manifest=latest), 1)
        self.assertEqual(self.files(), self.before)
        self.assertFalse(sync.ARCHIVES_DIR.exists())
        self.assertEqual(self.run_updater(), 0)

    def test_distinct_css_releases_keep_equivalent_legacy_archive(self):
        legacy = sync.ARCHIVES_DIR / ("1.2.3_" + sync.sha256_bytes(self.script)[:8])
        legacy.mkdir(parents=True)
        for name, data in (("script.js",self.script), ("styles-native.css",self.css)):
            (legacy / name).write_bytes(data)
        self.write_json(legacy / "manifest.json", self.manifest)
        self.write_json(legacy / "assetsVersions.json", self.assets)
        (self.www / "manifest.json").unlink()
        self.assertEqual(self.run_updater(), 0)
        self.assertEqual(list(sync.ARCHIVES_DIR.iterdir()), [legacy])
        self.update_css()
        self.assertEqual(self.run_updater(), 0)
        entries = list(sync.ARCHIVES_DIR.iterdir())
        self.assertIn(legacy, entries)
        self.assertEqual(len(entries), 2)
        self.assertEqual((legacy / "styles-native.css").read_bytes(), b'body{color:blue}')
        new = next(d for d in entries if d != legacy)
        self.assertEqual((new / "styles-native.css").read_bytes(), self.css)

    def test_failed_mirror_commit_rolls_back_then_retries(self):
        self.update_css()
        original_replace = os.replace
        failed = False
        def replace(src, dst):
            nonlocal failed
            if not failed and Path(dst) == self.mirror / "client_version.json":
                failed = True
                raise OSError("synthetic unavailable disk")
            return original_replace(src, dst)
        with patch.object(sync.os, "replace", side_effect=replace):
            self.assertEqual(self.run_updater(), 1)
        self.assertTrue(failed)
        for path, data in self.before.items():
            self.assertEqual((self.root / path).read_bytes(), data, str(path))
        self.assertEqual(self.run_updater(check=True), 2)
        self.assertEqual(self.run_updater(), 0)
        self.assertEqual(self.run_updater(check=True), 0)

    def test_diagnostic_failure_retries_and_a_real_drift_keeps_exit_code_three(self):
        self.script = b'window.buildVersion="2.0.0";\n'
        self.manifest["files"]["build/script.js"]["version"] = "js2"
        sync.BEAUTIFIED.parent.mkdir(parents=True)
        sync.BEAUTIFIED.write_bytes(b'previous formatted source')
        sync.RECON_CELL_BITS.parent.mkdir(parents=True)
        self.write_json(sync.RECON_CELL_BITS, {"constants": [1]})

        def changed():
            self.write_json(sync.RECON_CELL_BITS, {"constants": [2]})

        def failed():
            changed()
            raise sync.SyncError("synthetic diagnostic error")

        with patch.object(sync.shutil, "which", return_value=None):
            self.assertEqual(self.run_updater(diagnostics=failed), 1)
            self.assertEqual(sync.BEAUTIFIED.read_bytes(), b'previous formatted source')
            self.assertEqual(json.loads(sync.RECON_CELL_BITS.read_text()), {"constants": [1]})
            for path, data in self.before.items():
                self.assertEqual((self.root / path).read_bytes(), data)
            self.assertEqual(self.run_updater(diagnostics=changed), 3)
        self.assertEqual(self.run_updater(check=True), 0)
        for root in (self.www, self.mirror):
            self.assertEqual((root / "build/script.js").read_bytes(), self.script)
            self.assertEqual(json.loads((root / sync.RECEIPT).read_text())["build/script.js"], "js2")

    def test_abandoned_transaction_is_detected_read_only_and_recovers_prepared_script(self):
        roots = (self.www, self.mirror)
        transaction = sync.ReleaseTransaction(roots)
        for area in transaction.areas:
            area.mkdir()
            (area / "owner").write_text(sync.WORK_OWNER)
        script = self.www / "build/script.js"
        index = transaction.targets.index((script, transaction.areas[0]))
        (transaction.areas[0] / f"old-{index}").write_bytes(self.prepared)
        self.write_json(transaction.journal, {"version": 1, "copies": 2, "records": [[index, True]]})
        partial = self.script + b'// interrupted release\n'
        script.write_bytes(partial)
        abandoned_files = self.files()
        self.assertEqual(self.run_updater(check=True), 2)
        self.assertEqual(self.files(), abandoned_files)
        self.assertEqual(self.run_updater(), 0)
        self.assertEqual(self.files(), self.before)

    def test_live_lease_and_other_updater_work_are_preserved(self):
        self.update_css()
        lock = self.mirror / sync.LOCK
        lock.mkdir()
        owner = lock / f"{os.getpid()}-{uuid.uuid4()}"
        owner.touch()
        self.assertEqual(self.run_updater(), 1)
        self.assertTrue(owner.exists())
        self.assertFalse((self.www / sync.LOCK).exists())
        owner.unlink()
        lock.rmdir()
        for pending in (self.www / ".client-update-work", self.mirror / ".client-bundle-update/pending.json"):
            with self.subTest(pending=pending):
                pending.parent.mkdir(exist_ok=True)
                pending.write_bytes(b'foreign release work')
                self.assertEqual(self.run_updater(), 1)
                self.assertEqual(pending.read_bytes(), b'foreign release work')
                pending.unlink()
        lock.mkdir()
        (lock / f"12345-{uuid.uuid4()}").touch()
        with patch.object(sync, "pid_alive", return_value=False):
            self.assertEqual(self.run_updater(), 0)
        self.assertFalse(lock.exists())

    def test_archive_version_cannot_escape_and_css_bytes_affect_identity(self):
        original = self.script
        self.script = b'window.buildVersion="../outside";'
        self.assertEqual(self.run_updater(check=True), 1)
        self.assertEqual(self.run_updater(), 1)
        self.assertEqual(self.files(), self.before)
        self.script = original
        self.update_css()
        self.assertEqual(self.run_updater(), 0)
        previous = list(sync.ARCHIVES_DIR.iterdir())
        self.css = b'body{color:rgba(1,2,3,1)}'
        self.assertEqual(self.run_updater(check=True), 2)
        self.assertEqual(self.run_updater(), 0)
        self.assertEqual(len(list(sync.ARCHIVES_DIR.iterdir())), 2)
        self.assertEqual((previous[0] / "styles-native.css").read_bytes(), b'body{color:green}')

    def test_existing_raw_recovery_backup_advances_only_with_its_script(self):
        old_backup = self.script + b'// previous recovery source\n'
        backup = self.www / sync.SCRIPT_BACKUP
        backup.write_bytes(old_backup)
        self.update_css()
        self.assertEqual(self.run_updater(), 0)
        self.assertEqual(backup.read_bytes(), old_backup)

        self.script = b'window.buildVersion="2.0.0";\n'
        self.manifest["files"]["build/script.js"]["version"] = "js2"
        original = os.replace
        def fail_receipt(src, dst):
            if Path(dst) == self.mirror / sync.RECEIPT and Path(src).name.startswith("new-"):
                raise OSError("synthetic failure after the backup was replaced")
            return original(src, dst)

        with patch.object(sync.shutil, "which", return_value=None):
            with patch.object(sync.os, "replace", side_effect=fail_receipt):
                self.assertEqual(self.run_updater(), 1)
            self.assertEqual(backup.read_bytes(), old_backup)
            self.assertEqual((self.www / "build/script.js").read_bytes(), self.prepared)
            self.assertEqual(self.run_updater(), 0)
        self.assertEqual(backup.read_bytes(), self.script)
        self.assertEqual((self.www / "build/script.js").read_bytes(), self.script)
        self.assertFalse((self.mirror / sync.SCRIPT_BACKUP).exists())


if __name__ == "__main__":
    unittest.main()
