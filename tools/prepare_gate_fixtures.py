"""Install pinned real-data fixtures needed by the offline gate.

Run this explicitly on a clean checkout before the gate. Runtime data stays
ignored; a fixture is never silently substituted into a different installed
dataset. The default installs the small tracked map; --artifacts also installs
the hash-checked model/corpus manifest. --fetch explicitly permits selective
downloads of those pinned inputs. --map-corpus also restores the pinned real
terrain corpus used by the broad navigation checks. Missing inputs are errors.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parent.parent
MAP_SHA256 = "c7488cc91894c686ee3490b3e51e25777a843a6e54071449ad27ad73e3f77104"
REPOSITORY = "https://github.com/saoxdxd2/dofus-emu.git"


def _verified(data: bytes, sha256: str, size: int, label: str) -> bytes:
    if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError("artifact size/SHA256 mismatch: %s" % label)
    return data


def _installed_bytes(item: dict, data: bytes) -> bytes:
    _verified(data, item["sha256"], item["size"], item["path"])
    if item.get("transform") == "lf-to-crlf":
        # The original provenance was pinned on Windows before Git LFS. Restore
        # its exact bytes; never change a row, re-pin metrics, or normalize hashes
        # in production code to make a mismatched model pass.
        if b"\r" in data or data.startswith(b"\xef\xbb\xbf"):
            raise ValueError("expected an LF-only, BOM-free source: %s" % item["path"])
        data = data.replace(b"\n", b"\r\n")
        _verified(data, item["installed_sha256"], item["installed_size"], item["path"])
    elif item.get("transform"):
        raise ValueError("unknown artifact transform: %s" % item["transform"])
    return data


def _install(root: Path, item: dict, data: bytes) -> None:
    installed = _installed_bytes(item, data)
    target = root / item["path"]
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("artifact path escapes the checkout: %s" % item["path"])
    if target.exists():
        current = target.read_bytes()
        if current == installed:
            return
        pointer = ("version https://git-lfs.github.com/spec/v1\n"
                   "oid sha256:%s\nsize %d\n" % (item["sha256"], item["size"])).encode("ascii")
        if current != data and current.replace(b"\r\n", b"\n") != pointer:
            raise FileExistsError("refusing to overwrite different runtime data: %s" % target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(installed)
    try:
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _git(root: Path, *args: str, lazy: bool = False, timeout: int = 300,
         input_data: bytes | None = None, smudge: bool = False) -> bytes:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0",
               GIT_LFS_SKIP_SMUDGE="0" if smudge else "1",
               GIT_NO_LAZY_FETCH="0" if lazy else "1")
    try:
        result = subprocess.run(["git", *args], cwd=root, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                input=input_data, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("git artifact preparation exceeded %d seconds: %s"
                           % (timeout, " ".join(args))) from exc
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace").strip())
    return result.stdout


def prepare_artifacts(root: Path = ROOT, *, fetch: bool = False,
                      cache: Path | None = None) -> None:
    manifest = json.loads((root / "tools/gate-artifacts.json").read_text(encoding="utf-8"))
    if manifest.get("version") != 1 or manifest.get("repository") != REPOSITORY:
        raise ValueError("unsupported gate artifact manifest")
    items = manifest["artifacts"]
    for item in items:
        path = Path(item["path"])
        if path.is_absolute() or ".." in path.parts or "\\" in item["path"]:
            raise ValueError("invalid artifact path: %s" % path)
        if (not re.fullmatch(r"[0-9a-f]{40}", item["commit"])
                or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
                or item["size"] <= 0 or item["source"] not in ("git", "lfs")):
            raise ValueError("invalid artifact identity: %s" % path)
    remote_args = ["-c", "remote.gate-fixtures.url=" + REPOSITORY,
                   "-c", "remote.gate-fixtures.promisor=true",
                   "-c", "remote.gate-fixtures.partialclonefilter=blob:none"]
    if fetch:
        for commit in sorted({item["commit"] for item in items}):
            # Fetch trees first, then only the named blobs as they are read below.
            # A full historical checkout would download the removed runtime cache.
            print("Fetching pinned artifact commit %s" % commit, flush=True)
            _git(root, *remote_args, "fetch", "--filter=blob:none", "--no-tags", "--depth=1",
                 "gate-fixtures", commit)
    common = Path(_git(root, "rev-parse", "--git-common-dir").decode("utf-8").strip())
    if not common.is_absolute():
        common = root / common
    for item in items:
        cached = cache / item["path"] if cache is not None else None
        if cached is not None and cached.is_file():
            data = cached.read_bytes()
        elif item["source"] == "git":
            data = _git(root, *remote_args, "show", item["commit"] + ":" + item["path"], lazy=fetch)
        else:
            digest = item["sha256"]
            object_path = common / "lfs/objects" / digest[:2] / digest[2:4] / digest
            if not object_path.is_file() and fetch:
                # Hydrate the exact pinned pointer instead of asking LFS to scan
                # every historical tree (and lazily fetch unrelated cache trees).
                pointer = _git(root, *remote_args, "show",
                               item["commit"] + ":" + item["path"], lazy=True)
                expected = ("version https://git-lfs.github.com/spec/v1\n"
                            "oid sha256:%s\nsize %d\n" % (digest, item["size"])).encode("ascii")
                if pointer.replace(b"\r\n", b"\n") != expected:
                    raise ValueError("pinned LFS pointer does not match manifest: %s" % item["path"])
                print("Fetching pinned LFS artifact %s" % item["path"], flush=True)
                data = _git(root, "-c", "lfs.url=" + REPOSITORY + "/info/lfs",
                            "-c", "lfs.dialtimeout=10", "-c", "lfs.tlstimeout=10",
                            "-c", "lfs.activitytimeout=25", "lfs", "smudge", item["path"],
                            input_data=pointer, smudge=True)
                _install(root, item, data)
                print("Verified %s (%d bytes, %s)" % (item["path"], item["size"], digest[:12]),
                      flush=True)
                continue
            if not object_path.is_file():
                raise FileNotFoundError(
                    "required LFS artifact unavailable: %s (%s); run with --artifacts --fetch"
                    % (item["path"], digest))
            data = object_path.read_bytes()
        _install(root, item, data)
        print("Verified %s (%d bytes, %s)" % (item["path"], item["size"], item["sha256"][:12]),
              flush=True)


def prepare(root: Path = ROOT) -> None:
    source = root / "dofus-network/tests/fixtures/maps/100139008.json"
    target = root / "dofus-network/data/maps/100139008.json"
    payload = source.read_bytes()
    if hashlib.sha256(payload).hexdigest() != MAP_SHA256:
        raise ValueError("the pinned gate map fixture has changed")
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("gate map path escapes the checkout: %s" % target)
    if target.exists() and target.read_bytes() != payload:
        raise FileExistsError(
            "refusing to replace existing runtime map data: %s; run the gate in a clean checkout" % target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        shutil.copyfile(source, target)
    print("Prepared verified gate map 100139008 (%d bytes)" % len(payload), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", action="store_true", help="install the required pinned gate inputs")
    parser.add_argument("--map-corpus", action="store_true", help="install the complete pinned real map corpus for navigation regression")
    parser.add_argument("--fetch", action="store_true", help="fetch only pinned Git/LFS objects from the public source repository")
    parser.add_argument("--cache", type=Path, help="use a local artifact cache (all bytes are still hash checked)")
    args = parser.parse_args()
    if args.fetch and not (args.artifacts or args.map_corpus):
        parser.error("--fetch requires --artifacts or --map-corpus")
    prepare()
    if args.artifacts:
        prepare_artifacts(fetch=args.fetch, cache=args.cache)
    if args.map_corpus:
        if __package__:
            from .prepare_gate_map_corpus import prepare_map_corpus
        else:
            from prepare_gate_map_corpus import prepare_map_corpus
        prepare_map_corpus(fetch=args.fetch, cache=args.cache)
