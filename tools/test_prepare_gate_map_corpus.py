"""Integrity and safe installation checks for the complete real map corpus."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import prepare_gate_map_corpus as corpus


class MapCorpusPreparationTests(unittest.TestCase):
    files = {"2.json": b'{"id":2}\n', "1.json": b'{"id":1}\n'}

    def manifest(self):
        return dict(version=1, repository=corpus.REPOSITORY, commit="1" * 40,
                    directory=corpus.DIRECTORY, digest_format=corpus.DIGEST_FORMAT,
                    **corpus.corpus_identity(self.files))

    def setup_cache(self, root, cache):
        (root / "tools").mkdir(parents=True)
        (root / "tools/gate-map-corpus.json").write_text(json.dumps(self.manifest()), encoding="utf-8")
        directory = cache / corpus.DIRECTORY
        directory.mkdir(parents=True)
        for name, data in self.files.items():
            (directory / name).write_bytes(data)
        return directory

    def test_digest_is_canonical_and_includes_path_size_and_exact_bytes(self):
        identity = corpus.corpus_identity(self.files)
        expected = b'1.json\0' + b'9\0{"id":1}\n\0' + b'2.json\0' + b'9\0{"id":2}\n\0'
        self.assertEqual(identity["sha256"], hashlib.sha256(expected).hexdigest())
        self.assertEqual(identity, corpus.corpus_identity(dict(reversed(list(self.files.items())))))
        for changed in ({"3.json": self.files["1.json"], "2.json": self.files["2.json"]},
                        dict(self.files, **{"1.json": b'{"id":3}\n'})):
            self.assertNotEqual(identity["sha256"], corpus.corpus_identity(changed)["sha256"])
            self.assertNotEqual(identity["tree"], corpus.corpus_identity(changed)["tree"])

    def test_unsafe_paths_and_nonregular_git_entries_are_rejected(self):
        for name in ("../1.json", "/1.json", "folder/1.json", "folder\\1.json", "1.json\0", ".git"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "invalid map corpus path"):
                corpus.corpus_identity({name: b"data"})
        with self.assertRaisesRegex(ValueError, "non-regular"):
            corpus._tree_entries(b"120000 blob " + b"a" * 40 + b"\t1.json\0")
        row = b"100644 blob " + b"a" * 40 + b"\t1.json\0"
        with self.assertRaisesRegex(ValueError, "duplicate"):
            corpus._tree_entries(row + row)

    def test_offline_cache_is_verified_and_installation_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cache = Path(temp) / "checkout", Path(temp) / "cache"
            self.setup_cache(root, cache)
            with patch.object(corpus, "_git", side_effect=AssertionError("offline cache used Git")):
                corpus.prepare_map_corpus(root, cache=cache)
                corpus.prepare_map_corpus(root, cache=cache)
            self.assertEqual(corpus._cache_files(root), self.files)

    def test_incomplete_or_modified_corpus_installs_nothing(self):
        for modification in ("missing", "changed"):
            with self.subTest(modification=modification), tempfile.TemporaryDirectory() as temp:
                root, cache = Path(temp) / "checkout", Path(temp) / "cache"
                directory = self.setup_cache(root, cache)
                if modification == "missing":
                    (directory / "2.json").unlink()
                else:
                    (directory / "2.json").write_bytes(b'{"id":9}\n')
                with self.assertRaisesRegex(ValueError, "map corpus .* mismatch"):
                    corpus.prepare_map_corpus(root, cache=cache)
                self.assertFalse((root / corpus.DIRECTORY).exists())

    def test_tree_hash_is_checked_independently_of_content_digest(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cache = Path(temp) / "checkout", Path(temp) / "cache"
            self.setup_cache(root, cache)
            manifest = dict(self.manifest(), tree="0" * 40)
            (root / "tools/gate-map-corpus.json").write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "tree mismatch"):
                corpus.prepare_map_corpus(root, cache=cache)
            self.assertFalse((root / corpus.DIRECTORY).exists())

    def test_existing_runtime_conflict_is_found_before_any_file_is_installed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            directory = root / corpus.DIRECTORY
            directory.mkdir(parents=True)
            (directory / "2.json").write_bytes(b"operator data")
            with self.assertRaises(FileExistsError):
                corpus._install_files(root, self.files)
            self.assertFalse((directory / "1.json").exists())
            self.assertEqual((directory / "2.json").read_bytes(), b"operator data")

    def test_symlink_directories_and_files_are_not_followed(self):
        for kind in ("directory", "file", "cache"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temp:
                root, outside = Path(temp) / "checkout", Path(temp) / "outside"
                directory = root / corpus.DIRECTORY
                outside.mkdir()
                try:
                    if kind == "directory":
                        directory.parent.mkdir(parents=True)
                        directory.symlink_to(outside, target_is_directory=True)
                    else:
                        directory.mkdir(parents=True)
                        (outside / "1.json").write_bytes(self.files["1.json"])
                        (directory / "1.json").symlink_to(outside / "1.json")
                except OSError as exc:
                    self.skipTest("symlinks unavailable: %s" % exc)
                with self.assertRaisesRegex(ValueError, "symlink|regular files"):
                    if kind == "cache":
                        corpus._cache_files(root)
                    else:
                        corpus._install_files(root, self.files)
                self.assertFalse((outside / "2.json").exists())

    def test_missing_git_blobs_are_fetched_in_one_batch(self):
        manifest = self.manifest()
        entries = [(name, hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest())
                   for name, data in sorted(self.files.items())]
        tree = b"".join(b"100644 blob " + oid.encode() + b"\t" + name.encode() + b"\0"
                        for name, oid in entries)
        batch = b"".join((oid + " blob " + str(len(self.files[name])) + "\n").encode()
                         + self.files[name] + b"\n" for name, oid in entries)
        def git(_root, *args, **kwargs):
            if "fetch" in args:
                return b""
            if "rev-parse" in args:
                return (manifest["tree"] + "\n").encode()
            if "ls-tree" in args:
                return tree
            if "--batch" in args:
                return batch
            return "".join(oid + " missing\n" for _, oid in entries).encode()
        with patch.object(corpus, "_git", side_effect=git) as mocked:
            self.assertEqual(corpus._git_files(Path("."), manifest, fetch=True), self.files)
        fetched = [call for call in mocked.call_args_list if "--stdin" in call.args]
        self.assertEqual(len(fetched), 1)
        self.assertEqual(set(fetched[0].kwargs["input_data"].decode().splitlines()), {oid for _, oid in entries})
        with patch.object(corpus, "_git", side_effect=git) as mocked:
            with self.assertRaisesRegex(FileNotFoundError, "2 pinned map blobs"):
                corpus._git_files(Path("."), manifest, fetch=False)
        self.assertFalse(any("fetch" in call.args for call in mocked.call_args_list))
        with self.assertRaisesRegex(ValueError, "truncated"):
            corpus._batch_files(batch[:-1], entries)


if __name__ == "__main__":
    unittest.main()
