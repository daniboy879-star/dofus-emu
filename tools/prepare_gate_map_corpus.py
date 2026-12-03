"""Restore the pinned real map corpus used by the broad offline regression.

The small combat fixture is insufficient for the navigation corpus replay. This
prepares the complete historical map tree, without committing the runtime cache
or replacing it with generated geometry. Network access requires --fetch; a
complete --cache checkout can supply the same verified bytes offline.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

try:
    from .prepare_gate_fixtures import ROOT, REPOSITORY, _git
except ImportError:  # Direct execution from tools/, including the main preparer.
    from prepare_gate_fixtures import ROOT, REPOSITORY, _git


DIRECTORY = "dofus-network/data/maps"
DIGEST_FORMAT = "sorted UTF-8 path + NUL + decimal size + NUL + bytes + NUL"


def _name(value: str) -> str:
    # The pinned tree contains regular map JSONs and one index, with no subtrees.
    # Reject paths rather than normalizing an unsafe or ambiguous spelling.
    if not re.fullmatch(r"(?:[0-9]+|_index)\.json", value):
        raise ValueError("invalid map corpus path: %r" % value)
    return value


def corpus_identity(files: dict[str, bytes]) -> dict:
    """Canonical content digest plus the exact flat Git tree identity."""
    digest = hashlib.sha256()
    tree = bytearray()
    total = 0
    for name in sorted(files, key=lambda value: value.encode("utf-8")):
        encoded = _name(name).encode("utf-8")
        data = files[name]
        size = str(len(data)).encode("ascii")
        digest.update(encoded + b"\0" + size + b"\0")
        digest.update(data)
        digest.update(b"\0")
        oid = hashlib.sha1(b"blob " + size + b"\0" + data).digest()
        tree.extend(b"100644 " + encoded + b"\0" + oid)
        total += len(data)
    tree_oid = hashlib.sha1(b"tree " + str(len(tree)).encode("ascii") + b"\0" + tree).hexdigest()
    return {"count": len(files), "bytes": total, "sha256": digest.hexdigest(), "tree": tree_oid}


def _manifest(root: Path) -> dict:
    item = json.loads((root / "tools/gate-map-corpus.json").read_text(encoding="utf-8"))
    if (item.get("version") != 1 or item.get("repository") != REPOSITORY
            or item.get("directory") != DIRECTORY or item.get("digest_format") != DIGEST_FORMAT
            or not re.fullmatch(r"[0-9a-f]{40}", item.get("commit", ""))
            or not re.fullmatch(r"[0-9a-f]{40}", item.get("tree", ""))
            or not re.fullmatch(r"[0-9a-f]{64}", item.get("sha256", ""))
            or not isinstance(item.get("count"), int) or item["count"] <= 0
            or not isinstance(item.get("bytes"), int) or item["bytes"] <= 0):
        raise ValueError("invalid map corpus manifest")
    return item


def _directory(root: Path) -> Path:
    target = root
    for part in DIRECTORY.split("/"):
        target = target / part
        if target.is_symlink():
            raise ValueError("map corpus directory cannot be a symlink: %s" % target)
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("map corpus directory escapes the checkout")
    return target


def _cache_files(cache: Path) -> dict[str, bytes]:
    directory = _directory(cache)
    files = {}
    for path in directory.iterdir():
        name = _name(path.name)
        if path.is_symlink() or not path.is_file():
            raise ValueError("map corpus cache must contain regular files: %s" % path)
        files[name] = path.read_bytes()
    return files


def _tree_entries(raw: bytes) -> list[tuple[str, str]]:
    entries = []
    names = set()
    for row in raw.rstrip(b"\0").split(b"\0"):
        header, name_bytes = row.split(b"\t", 1)
        mode, kind, oid = header.decode("ascii").split()
        name = _name(name_bytes.decode("utf-8"))
        if mode != "100644" or kind != "blob" or not re.fullmatch(r"[0-9a-f]{40}", oid):
            raise ValueError("map corpus tree has a non-regular entry: %s" % name)
        if name in names:
            raise ValueError("duplicate map corpus path: %s" % name)
        names.add(name)
        entries.append((name, oid))
    return sorted(entries)


def _batch_files(raw: bytes, entries: list[tuple[str, str]]) -> dict[str, bytes]:
    files = {}
    offset = 0
    for name, expected_oid in entries:
        end = raw.find(b"\n", offset)
        if end < 0:
            raise ValueError("incomplete git map corpus batch")
        header = raw[offset:end].decode("ascii").split()
        if len(header) != 3 or header[:2] != [expected_oid, "blob"]:
            raise ValueError("unexpected git map corpus object: %s" % name)
        size = int(header[2])
        start = end + 1
        data = raw[start:start + size]
        if size < 0 or len(data) != size or raw[start + size:start + size + 1] != b"\n":
            raise ValueError("truncated git map corpus object: %s" % name)
        actual_oid = hashlib.sha1(b"blob " + str(size).encode("ascii") + b"\0" + data).hexdigest()
        if actual_oid != expected_oid:
            raise ValueError("git map corpus object hash mismatch: %s" % name)
        files[name] = data
        offset = start + size + 1
    if offset != len(raw):
        raise ValueError("unexpected trailing git map corpus data")
    return files


def _git_files(root: Path, manifest: dict, *, fetch: bool) -> dict[str, bytes]:
    remote = ["-c", "remote.gate-fixtures.url=" + REPOSITORY,
              "-c", "remote.gate-fixtures.promisor=true",
              "-c", "remote.gate-fixtures.partialclonefilter=blob:none"]
    if fetch:
        print("Fetching pinned map tree %s" % manifest["commit"], flush=True)
        _git(root, *remote, "fetch", "--filter=blob:none", "--no-tags", "--depth=1",
             "gate-fixtures", manifest["commit"])
    tree = _git(root, "rev-parse", "--verify", manifest["commit"] + ":" + DIRECTORY).decode().strip()
    if tree != manifest["tree"]:
        raise ValueError("pinned map corpus Git tree mismatch")
    entries = _tree_entries(_git(root, "ls-tree", "-z", tree))
    if len(entries) != manifest["count"]:
        raise ValueError("pinned map corpus entry count mismatch")
    request = "".join(oid + "\n" for _, oid in entries).encode("ascii")
    checked = _git(root, "cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)",
                   input_data=request).decode("ascii").splitlines()
    if len(checked) != len(entries):
        raise ValueError("incomplete git map corpus inventory")
    missing = []
    for (_, oid), line in zip(entries, checked):
        fields = line.split()
        if fields == [oid, "missing"]:
            missing.append(oid)
        elif len(fields) != 3 or fields[:2] != [oid, "blob"]:
            raise ValueError("invalid git map corpus inventory entry: %s" % line)
    if missing:
        if not fetch:
            raise FileNotFoundError("%d pinned map blobs are unavailable; use --map-corpus --fetch "
                                    "or a complete --cache" % len(missing))
        # Explicitly fetch all known missing blobs together. Reading them one at
        # a time in a partial clone would otherwise trigger thousands of fetches.
        print("Fetching %d pinned map blobs" % len(missing), flush=True)
        _git(root, *remote, "fetch", "--no-tags", "--stdin", "gate-fixtures",
             input_data="".join(oid + "\n" for oid in sorted(set(missing))).encode("ascii"))
    return _batch_files(_git(root, "cat-file", "--batch", input_data=request), entries)


def _install_files(root: Path, files: dict[str, bytes]) -> None:
    directory = _directory(root)
    # Preflight every destination before writing any file. A conflict must not
    # partly hydrate an operator's existing runtime cache.
    pending = []
    for name, data in sorted(files.items()):
        target = directory / _name(name)
        if target.is_symlink():
            raise ValueError("map corpus target cannot be a symlink: %s" % target)
        if target.exists():
            if not target.is_file() or target.read_bytes() != data:
                raise FileExistsError("refusing to overwrite different runtime map data: %s" % target)
        else:
            pending.append((target, data))
    directory.mkdir(parents=True, exist_ok=True)
    for target, data in pending:
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
        try:
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


def prepare_map_corpus(root: Path = ROOT, *, fetch: bool = False, cache: Path | None = None) -> None:
    manifest = _manifest(root)
    files = _cache_files(cache) if cache is not None else _git_files(root, manifest, fetch=fetch)
    actual = corpus_identity(files)
    for key in ("count", "bytes", "sha256", "tree"):
        if actual[key] != manifest[key]:
            raise ValueError("map corpus %s mismatch: expected %s, found %s"
                             % (key, manifest[key], actual[key]))
    _install_files(root, files)
    print("Verified full map corpus: %d files, %d bytes, SHA256 %s"
          % (actual["count"], actual["bytes"], actual["sha256"]), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch", action="store_true", help="fetch only the pinned map tree and missing blobs")
    parser.add_argument("--cache", type=Path, help="complete local cache rooted above dofus-network/data/maps")
    args = parser.parse_args()
    prepare_map_corpus(fetch=args.fetch, cache=args.cache)
