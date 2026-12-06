"""Aggregate passive observation outcomes for a maintainer-published calibration.

Only the three named causes of a read-only state refresh cross the boundary. A
report is cumulative for one installation. A model contains only totals and is
never written back into the local experience store from which reports are made.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from contextlib import closing
from pathlib import Path
from typing import Iterable

from planning.experience import BetaRate


REPORT_FORMAT = "dofus-community-report-v1"
MODEL_FORMAT = "dofus-community-model-v1"
BUNDLED_MODEL = Path(__file__).resolve().parents[1] / "data" / "community-model.json"
ROW_KEYS = ("incomplete:recover", "stale_state:recover", "wrong_target:recover")
MAX_BYTES = 16 * 1024
MAX_REPORT_ATTEMPTS = 1000
MAX_REPORTS = 10_000
MAX_REVISION = 2**53 - 1


def _unique_object(pairs):
    mapping = dict(pairs)
    if len(mapping) != len(pairs):
        raise ValueError("duplicate JSON field")
    return mapping


def _reject_constant(_):
    raise ValueError("nonfinite JSON number")


def decode_json(raw: bytes, limit: int = MAX_BYTES):
    if len(raw) > limit:
        raise ValueError("learning file exceeds size limit")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                          parse_constant=_reject_constant)
    except (RecursionError, UnicodeError) as exc:
        raise ValueError("invalid learning file") from exc


def read_json(path: Path, limit: int = MAX_BYTES):
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Missing learning file: {path}")
    with path.open("rb") as stream:
        return decode_json(stream.read(limit + 1), limit)


def _integer(value, lower, upper):
    return type(value) is int and lower <= value <= upper


def _validate_rows(rows, max_attempts):
    if not isinstance(rows, dict) or rows.keys() - ROW_KEYS:
        raise ValueError("unknown observation category or invalid row collection")
    for row in rows.values():
        if not isinstance(row, dict) or row.keys() != {"attempts", "successes"}:
            raise ValueError("invalid observation row")
        attempts, successes = row["attempts"], row["successes"]
        if not _integer(attempts, 1, max_attempts) or not _integer(successes, 0, attempts):
            raise ValueError("observation counts out of bounds")


def validate_report(doc):
    if (not isinstance(doc, dict) or doc.keys() != {"format", "contributor", "revision", "rows"}
            or doc["format"] != REPORT_FORMAT):
        raise ValueError("invalid contribution format")
    if not isinstance(doc["contributor"], str) or not re.fullmatch("[a-f0-9]{32}", doc["contributor"]):
        raise ValueError("invalid contribution identifier")
    if not _integer(doc["revision"], 1, MAX_REVISION):
        raise ValueError("invalid contribution revision")
    _validate_rows(doc["rows"], MAX_REPORT_ATTEMPTS)
    return doc


def validate_model(doc):
    if (not isinstance(doc, dict) or doc.keys() != {"format", "generation", "rows"}
            or doc["format"] != MODEL_FORMAT or not _integer(doc["generation"], 0, MAX_REVISION)):
        raise ValueError("invalid community model format or generation")
    _validate_rows(doc["rows"], MAX_REPORT_ATTEMPTS * MAX_REPORTS)
    if doc["generation"] == 0 and doc["rows"]:
        raise ValueError("generation zero is reserved for the empty model")
    return doc


def _observed_rows(snapshot):
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("params"), dict):
        raise ValueError("invalid local experience snapshot")
    rows = {}
    prior = BetaRate()
    for key in ROW_KEYS:
        row = snapshot["params"].get("repair:" + key)
        if row is None:
            continue
        if not isinstance(row, dict) or row.get("kind") != "beta" or row.get("half_life_days") != 0:
            raise ValueError("expected a non-decaying local Beta posterior")
        for field in ("alpha", "beta", "n"):
            value = row.get(field)
            if (type(value) not in (float, int) or not 0 <= value <= MAX_REVISION
                    or int(value) != value):
                raise ValueError("invalid local observation count")
        if row["alpha"] < prior.alpha or row["beta"] < prior.beta:
            raise ValueError("local counts are below the Beta prior")
        hits, misses = BetaRate.from_dict(row).observed()
        n, wins = int(hits + misses), int(hits)
        if n != row["n"]:
            raise ValueError("local posterior and observation count disagree")
        if n == 0:
            continue
        # Bound each contributor's influence. Preserve the measured success rate
        # when there are more observations than the cap.
        attempts = min(n, MAX_REPORT_ATTEMPTS)
        rows[key] = {"attempts": attempts, "successes": (wins * attempts + n // 2) // n}
    return rows


def build_report(root: Path):
    """Build a consented export from this user's private posteriors, never their logs."""
    root = Path(root)
    community = root / "community"
    community.mkdir(parents=True, exist_ok=True)
    import sqlite3
    try:
        with closing(sqlite3.connect(community / "contributor.sqlite3")) as db, db:
            # Sample inside the transaction so concurrent exports cannot give an
            # older observation set a newer revision. A failed read rolls back.
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS identity ("
                       "id INTEGER PRIMARY KEY CHECK (id = 1), contributor TEXT NOT NULL, "
                       "revision INTEGER NOT NULL, fingerprint TEXT NOT NULL)")
            rows = _observed_rows(read_json(root / "posteriors.json", 32 * 1024 * 1024))
            digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode("ascii")).hexdigest()
            previous = db.execute("SELECT contributor, revision, fingerprint FROM identity WHERE id = 1").fetchone()
            if previous is None:
                contributor, revision = uuid.uuid4().hex, 1
                db.execute("INSERT INTO identity VALUES (1, ?, ?, ?)", (contributor, revision, digest))
            else:
                contributor, revision, old_digest = previous
                if digest != old_digest:
                    revision += 1
                    db.execute("UPDATE identity SET revision = ?, fingerprint = ? WHERE id = 1", (revision, digest))
            return validate_report({"format": REPORT_FORMAT, "contributor": contributor,
                                    "revision": revision, "rows": rows})
    except sqlite3.Error as exc:
        raise OSError("Could not update the local contribution identity database") from exc


def train_model(reports: Iterable[dict], generation: int):
    """Fit one pooled rate per category from the latest reviewed report per contributor."""
    latest = {}
    for count, report in enumerate(reports, 1):
        if count > MAX_REPORTS:
            raise ValueError("too many contributions in one training run")
        validate_report(report)
        identity, revision, rows = report["contributor"], report["revision"], report["rows"]
        previous = latest.get(identity)
        if previous is None or revision > previous[0]:
            latest[identity] = (revision, rows)
        elif revision == previous[0] and rows != previous[1]:
            # Only a conflict at the newest revision matters. Delaying the error
            # until all files are seen makes results independent of file order.
            latest[identity] = (revision, None)
    totals = {}
    for _, rows in latest.values():
        if rows is None:
            raise ValueError("conflicting contributions at the same latest revision")
        for key, counts in rows.items():
            row = totals.setdefault(key, {"attempts": 0, "successes": 0})
            row["attempts"] += counts["attempts"]
            row["successes"] += counts["successes"]
    return validate_model({"format": MODEL_FORMAT, "generation": generation,
                           "rows": dict(sorted(totals.items()))})


def load_model(root: Path):
    """Prefer the newest valid model; an installed release wins equal generations."""
    selected = {"format": MODEL_FORMAT, "generation": 0, "rows": {}}
    for path in (BUNDLED_MODEL, Path(root) / "community" / "community-model.json"):
        try:
            candidate = validate_model(read_json(path))
        except (OSError, ValueError):
            continue
        if candidate["generation"] > selected["generation"]:
            selected = candidate
    return selected
