"""Integrity/overwrite tests for preparation, separate from model quality tests."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from tools.prepare_gate_fixtures import _install, _installed_bytes, prepare


class ArtifactPreparationTests(unittest.TestCase):
    def item(self, data):
        return {"path": "data/fixture.txt", "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data)}

    def test_transition_fixture_pins_match_the_tracked_splits(self):
        root = Path(__file__).resolve().parent.parent
        manifest = json.loads((root / "tools/gate-artifacts.json").read_text(encoding="utf-8"))
        items = {item["path"]: item for item in manifest["artifacts"]}
        for corpus in ("transitions_v2", "transitions_temporal"):
            for split in ("train", "val", "test"):
                path = f"dofus-network/data/{corpus}/{split}.jsonl"
                with self.subTest(path=path):
                    item = items[path]
                    # The index retains the pointer even after LFS hydrates the working copy.
                    pointer = subprocess.check_output(["git", "show", f":{path}"], cwd=root)
                    self.assertEqual(pointer.decode("ascii").splitlines(), [
                        "version https://git-lfs.github.com/spec/v1",
                        f"oid sha256:{item['sha256']}",
                        f"size {item['size']}",
                    ])

    def test_wrong_bytes_fail_before_any_runtime_file_is_created(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
                _install(root, self.item(b"verified source"), b"different source")
            self.assertFalse((root / "data/fixture.txt").exists())

    def test_only_the_matching_lfs_pointer_can_be_replaced(self):
        data = b"recorded source data\n"
        item = self.item(data)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / item["path"]
            target.parent.mkdir()
            pointer = ("version https://git-lfs.github.com/spec/v1\n"
                       "oid sha256:%s\nsize %d\n" % (item["sha256"], item["size"]))
            target.write_text(pointer, encoding="utf-8", newline="")
            _install(root, item, data)
            self.assertEqual(target.read_bytes(), data)
            _install(root, item, data)
            target.write_bytes(b"operator's runtime data")
            with self.assertRaises(FileExistsError):
                _install(root, item, data)
            self.assertEqual(target.read_bytes(), b"operator's runtime data")

    def test_original_crlf_provenance_restores_only_line_endings(self):
        source = b'{"row":1}\n{"row":2}\n'
        expected = source.replace(b"\n", b"\r\n")
        item = dict(self.item(source), transform="lf-to-crlf",
                    installed_size=len(expected),
                    installed_sha256=hashlib.sha256(expected).hexdigest())
        actual = _installed_bytes(item, source)
        self.assertEqual(actual, expected)
        self.assertEqual(actual.splitlines(), source.splitlines())
        for unsupported in (expected, b"\xef\xbb\xbf" + source):
            changed = dict(item, **self.item(unsupported))
            with self.assertRaisesRegex(ValueError, "LF-only, BOM-free"):
                _installed_bytes(changed, unsupported)

    def test_a_wrong_final_hash_does_not_repin_the_corpus(self):
        source = b'{"row":1}\n'
        item = dict(self.item(source), transform="lf-to-crlf",
                    installed_size=len(source) + 1, installed_sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
            _installed_bytes(item, source)

    def test_map_symlink_cannot_write_outside_checkout(self):
        map_path = "dofus-network/tests/fixtures/maps/100139008.json"
        payload = (Path(__file__).resolve().parent.parent / map_path).read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "checkout"
            outside = Path(directory) / "outside"
            outside.mkdir()
            source = root / map_path
            source.parent.mkdir(parents=True)
            source.write_bytes(payload)
            data = root / "dofus-network/data"
            data.mkdir()
            try:
                (data / "maps").symlink_to(outside, target_is_directory=True)
            except OSError as exc:
                self.skipTest("directory symlinks are not available: %s" % exc)
            with self.assertRaisesRegex(ValueError, "map path escapes"):
                prepare(root)
            self.assertFalse((outside / "100139008.json").exists())


if __name__ == "__main__":
    unittest.main()
