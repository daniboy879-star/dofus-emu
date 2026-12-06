"""Exchange small, reviewed learning summaries with the official DofusFarm project."""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from itertools import chain
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

from agent.bridge import app_data_root
from agent.community_model import (
    BUNDLED_MODEL, MAX_BYTES, build_report, decode_json, load_model, read_json, train_model,
    validate_model,
)
from agent.persistent_memory import _file_lock

NETWORK = Path(__file__).resolve().parents[1]
REPORTS = NETWORK.parent / "community" / "contributions"
OFFICIAL_MODEL = "https://raw.githubusercontent.com/saoxdxd2/dofus-emu/main/dofus-network/data/community-model.json"
SUBMISSION = "https://github.com/saoxdxd2/dofus-emu/new/main"
logger = logging.getLogger(__name__)


def atomic_json(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=path.name + ".",
        suffix=".tmp", delete=False,
    ) as stream:
        name = Path(stream.name)
        try:
            json.dump(document, stream, sort_keys=True, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            name.unlink(missing_ok=True)
            raise
    try:
        os.replace(name, path)
    finally:
        name.unlink(missing_ok=True)


class _OfficialSource(urllib.request.HTTPRedirectHandler):
    """Read only the configured HTTPS object, even if the server redirects."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def download_model() -> dict:
    request = urllib.request.Request(OFFICIAL_MODEL, headers={"Accept": "application/json"})
    with urllib.request.build_opener(_OfficialSource()).open(request, timeout=5) as resp:
        return validate_model(decode_json(resp.read(MAX_BYTES + 1)))


def refresh(root: Path, *, automatic: bool = False) -> dict:
    folder = root / "community"
    folder.mkdir(parents=True, exist_ok=True)
    cache = folder / "community-model.json"
    checked = folder / "last-check"
    # Serialize the check and replace across desktop and CLI processes. Failed
    # automatic checks are rate-limited too; the explicit refresh always retries.
    with _file_lock(cache):
        current = load_model(root)
        now = time.time()
        if automatic and checked.exists() and 0 <= now - checked.stat().st_mtime < 86400:
            return current
        checked.touch()
        remote = download_model()
        if remote["generation"] < current["generation"]:
            return current
        if remote["generation"] == current["generation"]:
            if remote != current:
                raise ValueError("The published model changed without a new generation")
        else:
            atomic_json(cache, remote)
        return remote


def start_model_check() -> None:
    """Only called by desktop launchers; local tests and imports stay offline."""
    if os.environ.get("DOFUS_COMMUNITY_OFFLINE") == "1":
        return

    def check():
        try:
            refresh(app_data_root(), automatic=True)
        except (OSError, ValueError, RecursionError) as exc:
            logger.info("Shared model check unavailable, using the installed model: %s", exc)

    threading.Thread(target=check, name="community-model-check", daemon=True).start()


def export_report(root: Path, destination: Path, open_submission: bool) -> Path:
    report = build_report(root)
    path = destination / (report["contributor"] + "-r" + str(report["revision"]) + ".json")
    atomic_json(path, report)
    print(f"Local contribution saved to {path}")
    print(f"{len(report['rows'])} recovery categories. You can send this file privately to Sao.")
    if open_submission:
        query = urllib.parse.urlencode({
            "filename": "community/contributions/" + path.name,
            "value": json.dumps(report, sort_keys=True, separators=(",", ":")),
        })
        if not webbrowser.open(SUBMISSION + "?" + query):
            print("The browser could not open. The local file is ready to share.")
    return path


def train(root: Path, reports: Path, destination: Path, generation: int) -> dict:
    if not reports.is_dir():
        raise ValueError(f"Contribution folder does not exist: {reports}")
    def reviewed():
        for path in reports.glob("*.json"):
            if path.is_symlink():
                raise ValueError("Contribution files must be regular files")
            yield read_json(path)
    # Running on the maintainer's PC includes his own observations. build_report
    # reads only locally observed counts, never the published prior.
    owner = [build_report(root)] if (root / "posteriors.json").is_file() else []
    inputs = chain(reviewed(), owner)
    first = next(inputs, None)
    if first is None:
        raise ValueError("No reports found. Select a contribution folder or collect local observations first.")
    model = train_model(chain([first], inputs), generation)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with _file_lock(destination):
        if destination.exists():
            previous = validate_model(read_json(destination))
            if previous["generation"] > generation or (
                previous["generation"] == generation and previous != model
            ):
                raise ValueError("Use a new generation when publishing changed results")
        atomic_json(destination, model)
    return model


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("status", help="show the shared model available to this client")
    actions.add_parser("refresh", help="download the reviewed model from Sao's repository")
    share = actions.add_parser("export", help="write a contribution locally")
    share.add_argument("--output-dir", type=Path, required=True)
    share.add_argument("--open-submission", action="store_true",
                       help="send this summary to a GitHub draft page; publishing attributes it to your GitHub account")
    trainer = actions.add_parser("train", help="fit the next shared model locally from reviewed reports")
    trainer.add_argument("--reports", type=Path, default=REPORTS)
    trainer.add_argument("--output", type=Path, default=BUNDLED_MODEL)
    trainer.add_argument("--generation", type=int, required=True)
    args = parser.parse_args(argv)
    root = app_data_root()
    try:
        if args.action == "export":
            export_report(root, args.output_dir, args.open_submission)
            return 0
        if args.action == "train":
            model = train(root, args.reports, args.output, args.generation)
            print(f"Trained locally and saved to {args.output}")
        elif args.action == "refresh":
            model = refresh(root)
        else:
            model = load_model(root)
        print(f"Shared model generation {model['generation']} ({len(model['rows'])} recovery categories).")
        return 0
    except (OSError, ValueError, RecursionError) as exc:
        print(f"Community learning: {exc}", file=sys.stderr)
        if args.action == "refresh":
            print("The previously installed model is still available.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
