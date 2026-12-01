"""Load and evaluate adversarial verification cases against repo artifacts.

The compiler is intentionally small: it reads declarative case descriptors from
`cases/`, resolves current artifacts if present, and runs basic checks that catch
common ML/data verification failures before they become training signals.
"""

from __future__ import annotations

import hashlib
import json
import pickle
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

try:
    import yaml  # type: ignore
except Exception:  # pragma: no cover - optional dependency at runtime
    yaml = None


REPO_ROOT = Path(__file__).resolve().parents[2]
CASES_DIR = Path(__file__).resolve().parent / "cases"


@dataclass
class VerificationCase:
    id: str
    name: str
    category: str
    severity: str
    description: str
    check: dict[str, Any]
    artifacts: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    source: str = ""

    @staticmethod
    def from_dict(data: dict[str, Any], source: str = "") -> "VerificationCase":
        required = ["id", "name", "category", "severity", "description", "check"]
        missing = [k for k in required if k not in data]
        if missing:
            raise ValueError(f"case {source or '<dict>'} missing required fields: {missing}")
        check = data.get("check") or {}
        if not isinstance(check, dict) or "kind" not in check:
            raise ValueError(f"case {data.get('id', source)} has invalid check: {check!r}")
        return VerificationCase(
            id=str(data["id"]),
            name=str(data["name"]),
            category=str(data["category"]),
            severity=str(data["severity"]),
            description=str(data["description"]),
            check=dict(check),
            artifacts=list(data.get("artifacts") or []),
            tags=list(data.get("tags") or []),
            source=source,
        )


@dataclass
class CaseResult:
    case_id: str
    name: str
    category: str
    severity: str
    status: str  # pass | fail | skip | error
    message: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "name": self.name,
            "category": self.category,
            "severity": self.severity,
            "status": self.status,
            "message": self.message,
            "evidence": self.evidence,
        }


def _load_structured_file(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
    elif path.suffix.lower() in {".yaml", ".yml"}:
        if yaml is None:
            raise RuntimeError(
                f"cannot load {path}: PyYAML is not installed; use JSON cases or install pyyaml"
            )
        data = yaml.safe_load(text)
    else:
        raise ValueError(f"unsupported case file format: {path}")
    if not isinstance(data, dict):
        raise ValueError(f"case file must contain an object: {path}")
    return data


def load_cases(cases_dir: Path | str = CASES_DIR) -> list[VerificationCase]:
    path = Path(cases_dir)
    if not path.exists():
        raise FileNotFoundError(f"cases directory not found: {path}")
    cases: list[VerificationCase] = []
    for file in sorted(path.iterdir()):
        if file.suffix.lower() not in {".json", ".yaml", ".yml"}:
            continue
        data = _load_structured_file(file)
        cases.append(VerificationCase.from_dict(data, source=str(file)))
    return cases


def _read_jsonl(path: Path, limit: int | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for i, line in enumerate(f):
            if limit is not None and i >= limit:
                break
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if isinstance(obj, dict):
                rows.append(obj)
    return rows


def _safe_pickle_load(path: Path) -> Any:
    with path.open("rb") as f:
        return pickle.load(f)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve(repo_root: Path, rel: str) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else repo_root / p


def _present_artifacts(repo_root: Path, case: VerificationCase) -> tuple[list[Path], list[str]]:
    present: list[Path] = []
    missing: list[str] = []
    for rel in case.artifacts:
        p = _resolve(repo_root, rel)
        if p.exists():
            present.append(p)
        else:
            missing.append(rel)
    return present, missing


def _artifact_rows(repo_root: Path, case: VerificationCase, limit: int | None = None) -> list[dict[str, Any]]:
    present, _ = _present_artifacts(repo_root, case)
    rows: list[dict[str, Any]] = []
    for p in present:
        if p.suffix.lower() == ".jsonl":
            rows.extend(_read_jsonl(p, limit=limit))
        elif p.suffix.lower() == ".json":
            obj = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(obj, list):
                rows.extend([r for r in obj if isinstance(r, dict)])
            elif isinstance(obj, dict):
                rows.append(obj)
    return rows


def _get_path(obj: Any, dotted: str) -> Any:
    cur = obj
    for part in dotted.split("."):
        if isinstance(cur, dict):
            if part not in cur:
                return None
            cur = cur[part]
        else:
            return None
    return cur


def _has_path(obj: Any, dotted: str) -> bool:
    cur = obj
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False
    return True


def _flatten_values(obj: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, dict):
                out.update(_flatten_values(v, key))
            else:
                out[key] = v
    return out


class VerificationCompiler:
    def __init__(self, repo_root: Path | str = REPO_ROOT, cases_dir: Path | str = CASES_DIR):
        self.repo_root = Path(repo_root)
        self.cases_dir = Path(cases_dir)
        self.cases = load_cases(self.cases_dir)
        self._checks: dict[str, Callable[[VerificationCase], CaseResult]] = {
            "artifact_exists": self._check_artifact_exists,
            "jsonl_field_absent": self._check_jsonl_field_absent,
            "jsonl_no_label_feature_overlap": self._check_jsonl_no_label_feature_overlap,
            "jsonl_no_entity_overlap": self._check_jsonl_no_entity_overlap,
            "jsonl_no_duplicate_ids": self._check_jsonl_no_duplicate_ids,
            "jsonl_class_imbalance": self._check_jsonl_class_imbalance,
            "jsonl_constant_predictor": self._check_jsonl_constant_predictor,
            "jsonl_provenance_consistent": self._check_jsonl_provenance_consistent,
            "jsonl_allowed_values": self._check_jsonl_allowed_values,
            "jsonl_required_fields": self._check_jsonl_required_fields,
            "file_hash_match": self._check_file_hash_match,
            "feature_schema_hash_match": self._check_feature_schema_hash_match,
            "pickle_loadable": self._check_pickle_loadable,
            "jsonl_no_content_hash_overlap": self._check_jsonl_no_content_hash_overlap,
            "jsonl_tool_outcome_shortcut": self._check_jsonl_tool_outcome_shortcut,
        }

    def run(self, case_ids: list[str] | None = None) -> list[CaseResult]:
        selected = self.cases
        if case_ids:
            wanted = set(case_ids)
            selected = [c for c in self.cases if c.id in wanted]
        return [self.run_case(c) for c in selected]

    def run_case(self, case: VerificationCase) -> CaseResult:
        kind = case.check.get("kind")
        handler = self._checks.get(str(kind))
        if handler is None:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "error",
                f"unknown check kind: {kind}", {"known_kinds": sorted(self._checks)},
            )
        try:
            return handler(case)
        except Exception as exc:  # pragma: no cover - defensive
            return CaseResult(
                case.id, case.name, case.category, case.severity, "error",
                f"check raised {type(exc).__name__}: {exc}",
            )

    def _skip_missing(self, case: VerificationCase) -> CaseResult | None:
        present, missing = _present_artifacts(self.repo_root, case)
        if case.artifacts and not present:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "skip",
                "required artifacts not present",
                {"missing": missing},
            )
        return None

    def _check_artifact_exists(self, case: VerificationCase) -> CaseResult:
        present, missing = _present_artifacts(self.repo_root, case)
        if missing:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "fail",
                "missing required artifacts", {"missing": missing, "present": [str(p) for p in present]},
            )
        return CaseResult(
            case.id, case.name, case.category, case.severity, "pass",
            "all required artifacts present", {"present": [str(p.relative_to(self.repo_root)) for p in present]},
        )

    def _check_jsonl_required_fields(self, case: VerificationCase) -> CaseResult:
        skipped = self._skip_missing(case)
        if skipped:
            return skipped
        rows = _artifact_rows(self.repo_root, case, limit=case.check.get("limit"))
        required = list(case.check.get("fields") or [])
        if not rows:
            return CaseResult(case.id, case.name, case.category, case.severity, "skip", "no rows loaded")
        missing_rows = []
        for i, row in enumerate(rows):
            for f in required:
                if not _has_path(row, f):
                    missing_rows.append({"row": i, "field": f})
                    if len(missing_rows) >= 20:
                        break
            if len(missing_rows) >= 20:
                break
        if missing_rows:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "fail",
                f"missing required fields in {len(missing_rows)} sampled row/field pairs",
                {"missing": missing_rows, "rows_checked": len(rows)},
            )
        return CaseResult(
            case.id, case.name, case.category, case.severity, "pass",
            "required fields present", {"rows_checked": len(rows), "fields": required},
        )

    def _check_jsonl_field_absent(self, case: VerificationCase) -> CaseResult:
        skipped = self._skip_missing(case)
        if skipped:
            return skipped
        rows = _artifact_rows(self.repo_root, case, limit=case.check.get("limit"))
        fields = list(case.check.get("fields") or [])
        if not rows:
            return CaseResult(case.id, case.name, case.category, case.severity, "skip", "no rows loaded")
        found = []
        for i, row in enumerate(rows):
            for f in fields:
                if _has_path(row, f):
                    found.append({"row": i, "field": f, "value_preview": str(_get_path(row, f))[:120]})
                    if len(found) >= 20:
                        break
            if len(found) >= 20:
                break
        if found:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "fail",
                f"forbidden/label-leaking fields present in {len(found)} sampled locations",
                {"found": found, "rows_checked": len(rows)},
            )
        return CaseResult(
            case.id, case.name, case.category, case.severity, "pass",
            "forbidden fields absent", {"rows_checked": len(rows), "fields": fields},
        )

    def _check_jsonl_no_label_feature_overlap(self, case: VerificationCase) -> CaseResult:
        skipped = self._skip_missing(case)
        if skipped:
            return skipped
        rows = _artifact_rows(self.repo_root, case, limit=case.check.get("limit"))
        label_field = str(case.check.get("label_field", "verdict"))
        feature_prefixes = list(case.check.get("feature_prefixes") or ["pre", "candidate.pre", "pre_vector"])
        ignore = set(case.check.get("ignore_fields") or [])
        if not rows:
            return CaseResult(case.id, case.name, case.category, case.severity, "skip", "no rows loaded")
        suspicious = []
        for i, row in enumerate(rows):
            label = _get_path(row, label_field)
            flat = _flatten_values(row)
            for k, v in flat.items():
                if k in ignore or not any(k == p or k.startswith(p + ".") for p in feature_prefixes):
                    continue
                if isinstance(v, str) and label is not None and v == label:
                    suspicious.append({"row": i, "field": k, "label": label})
                if k.endswith(label_field) and k not in {label_field}:
                    suspicious.append({"row": i, "field": k, "label": label})
                if len(suspicious) >= 20:
                    break
            if len(suspicious) >= 20:
                break
        if suspicious:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "fail",
                "potential label leakage via feature/label overlap",
                {"suspicious": suspicious, "rows_checked": len(rows)},
            )
        return CaseResult(
            case.id, case.name, case.category, case.severity, "pass",
            "no obvious label/feature overlap found",
            {"rows_checked": len(rows), "label_field": label_field},
        )

    def _check_jsonl_no_entity_overlap(self, case: VerificationCase) -> CaseResult:
        skipped = self._skip_missing(case)
        if skipped:
            return skipped
        present, missing = _present_artifacts(self.repo_root, case)
        if len(present) < 2:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "skip",
                "need at least two present artifacts for overlap check",
                {"present": [str(p) for p in present], "missing": missing},
            )
        entity_fields = list(case.check.get("entity_fields") or ["id"])
        limit = case.check.get("limit")
        left_rows = _read_jsonl(present[0], limit=limit)
        right_rows = _read_jsonl(present[1], limit=limit)
        def entity(row: dict[str, Any]) -> tuple[Any, ...] | None:
            vals = []
            for f in entity_fields:
                v = _get_path(row, f)
                if v is None:
                    return None
                vals.append(v if isinstance(v, (str, int, float, bool)) else json.dumps(v, sort_keys=True))
            return tuple(vals)
        left = {e for e in (entity(r) for r in left_rows) if e is not None}
        right = {e for e in (entity(r) for r in right_rows) if e is not None}
        overlap = sorted(list(left & right))[:20]
        if overlap:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "fail",
                f"entity overlap detected across split/artifacts ({len(left & right)} entities)",
                {"entity_fields": entity_fields, "overlap_sample": overlap,
                 "left": str(present[0].relative_to(self.repo_root)), "right": str(present[1].relative_to(self.repo_root))},
            )
        return CaseResult(
            case.id, case.name, case.category, case.severity, "pass",
            "no entity overlap detected",
            {"entity_fields": entity_fields, "left_rows": len(left_rows), "right_rows": len(right_rows)},
        )

    def _check_jsonl_no_duplicate_ids(self, case: VerificationCase) -> CaseResult:
        skipped = self._skip_missing(case)
        if skipped:
            return skipped
        rows = _artifact_rows(self.repo_root, case, limit=case.check.get("limit"))
        id_field = str(case.check.get("id_field", "id"))
        if not rows:
            return CaseResult(case.id, case.name, case.category, case.severity, "skip", "no rows loaded")
        seen: dict[str, int] = {}
        dups: list[dict[str, Any]] = []
        for i, row in enumerate(rows):
            val = _get_path(row, id_field)
            if val is None:
                continue
            key = str(val)
            if key in seen:
                dups.append({"id": key, "first_row": seen[key], "dup_row": i})
                if len(dups) >= 20:
                    break
            else:
                seen[key] = i
        if dups:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "fail",
                f"duplicate ids detected ({len(dups)} sampled)",
                {"id_field": id_field, "duplicates": dups, "rows_checked": len(rows)},
            )
        return CaseResult(
            case.id, case.name, case.category, case.severity, "pass",
            "no duplicate ids detected", {"id_field": id_field, "rows_checked": len(rows), "unique_ids": len(seen)},
        )

    def _check_jsonl_class_imbalance(self, case: VerificationCase) -> CaseResult:
        skipped = self._skip_missing(case)
        if skipped:
            return skipped
        rows = _artifact_rows(self.repo_root, case, limit=case.check.get("limit"))
        label_field = str(case.check.get("label_field", "verdict"))
        min_ratio = float(case.check.get("min_ratio", 0.01))
        if not rows:
            return CaseResult(case.id, case.name, case.category, case.severity, "skip", "no rows loaded")
        counts: dict[str, int] = {}
        for row in rows:
            label = _get_path(row, label_field)
            key = "<missing>" if label is None else str(label)
            counts[key] = counts.get(key, 0) + 1
        total = sum(counts.values()) or 1
        rare = {k: {"count": v, "ratio": v / total} for k, v in counts.items() if v / total < min_ratio}
        if rare:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "fail",
                "class imbalance trap: rare labels below threshold",
                {"label_field": label_field, "min_ratio": min_ratio, "counts": counts, "rare": rare, "rows_checked": len(rows)},
            )
        return CaseResult(
            case.id, case.name, case.category, case.severity, "pass",
            "label distribution above rarity threshold",
            {"label_field": label_field, "min_ratio": min_ratio, "counts": counts, "rows_checked": len(rows)},
        )

    def _check_jsonl_constant_predictor(self, case: VerificationCase) -> CaseResult:
        skipped = self._skip_missing(case)
        if skipped:
            return skipped
        rows = _artifact_rows(self.repo_root, case, limit=case.check.get("limit"))
        label_field = str(case.check.get("label_field", "verdict"))
        max_majority_ratio = float(case.check.get("max_majority_ratio", 0.95))
        if not rows:
            return CaseResult(case.id, case.name, case.category, case.severity, "skip", "no rows loaded")
        counts: dict[str, int] = {}
        for row in rows:
            label = _get_path(row, label_field)
            key = "<missing>" if label is None else str(label)
            counts[key] = counts.get(key, 0) + 1
        total = sum(counts.values()) or 1
        majority_label, majority_count = max(counts.items(), key=lambda kv: kv[1])
        ratio = majority_count / total
        if ratio > max_majority_ratio:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "fail",
                "constant-prior predictor trap: majority class dominates",
                {"label_field": label_field, "majority_label": majority_label, "majority_ratio": ratio,
                 "max_majority_ratio": max_majority_ratio, "counts": counts},
            )
        return CaseResult(
            case.id, case.name, case.category, case.severity, "pass",
            "majority-class ratio within bound",
            {"label_field": label_field, "majority_label": majority_label, "majority_ratio": ratio,
             "max_majority_ratio": max_majority_ratio, "counts": counts},
        )

    def _check_jsonl_provenance_consistent(self, case: VerificationCase) -> CaseResult:
        skipped = self._skip_missing(case)
        if skipped:
            return skipped
        rows = _artifact_rows(self.repo_root, case, limit=case.check.get("limit"))
        field_name = str(case.check.get("field", "provenance"))
        allowed = set(case.check.get("allowed") or [])
        expected = case.check.get("expected")
        if not rows:
            return CaseResult(case.id, case.name, case.category, case.severity, "skip", "no rows loaded")
        bad = []
        counts: dict[str, int] = {}
        for i, row in enumerate(rows):
            val = _get_path(row, field_name)
            key = "<missing>" if val is None else str(val)
            counts[key] = counts.get(key, 0) + 1
            if expected is not None and key != str(expected):
                bad.append({"row": i, "value": key})
            elif allowed and key not in allowed:
                bad.append({"row": i, "value": key})
            if len(bad) >= 20:
                break
        if bad:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "fail",
                "provenance/value inconsistency detected",
                {"field": field_name, "bad": bad, "counts": counts, "rows_checked": len(rows)},
            )
        return CaseResult(
            case.id, case.name, case.category, case.severity, "pass",
            "provenance/value field consistent",
            {"field": field_name, "counts": counts, "rows_checked": len(rows)},
        )

    def _check_jsonl_allowed_values(self, case: VerificationCase) -> CaseResult:
        skipped = self._skip_missing(case)
        if skipped:
            return skipped
        rows = _artifact_rows(self.repo_root, case, limit=case.check.get("limit"))
        field_name = str(case.check.get("field"))
        allowed = set(str(v) for v in (case.check.get("allowed") or []))
        if not rows:
            return CaseResult(case.id, case.name, case.category, case.severity, "skip", "no rows loaded")
        bad = []
        for i, row in enumerate(rows):
            val = _get_path(row, field_name)
            if val is None:
                bad.append({"row": i, "value": "<missing>"})
            elif str(val) not in allowed:
                bad.append({"row": i, "value": str(val)})
            if len(bad) >= 20:
                break
        if bad:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "fail",
                f"field {field_name} has values outside allowed set",
                {"field": field_name, "allowed": sorted(allowed), "bad": bad, "rows_checked": len(rows)},
            )
        return CaseResult(
            case.id, case.name, case.category, case.severity, "pass",
            f"field {field_name} values within allowed set",
            {"field": field_name, "allowed": sorted(allowed), "rows_checked": len(rows)},
        )

    def _check_file_hash_match(self, case: VerificationCase) -> CaseResult:
        skipped = self._skip_missing(case)
        if skipped:
            return skipped
        present, _ = _present_artifacts(self.repo_root, case)
        target = present[0]
        actual = _sha256_file(target)
        expected = case.check.get("sha256")
        if not expected:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "pass",
                "artifact present; hash recorded (no expected hash provided)",
                {"path": str(target.relative_to(self.repo_root)), "sha256": actual},
            )
        if str(expected).lower() != actual.lower():
            return CaseResult(
                case.id, case.name, case.category, case.severity, "fail",
                "artifact hash mismatch (stale or unexpected artifact)",
                {"path": str(target.relative_to(self.repo_root)), "expected": expected, "actual": actual},
            )
        return CaseResult(
            case.id, case.name, case.category, case.severity, "pass",
            "artifact hash matches expected value",
            {"path": str(target.relative_to(self.repo_root)), "sha256": actual},
        )

    def _check_feature_schema_hash_match(self, case: VerificationCase) -> CaseResult:
        schema_path = self.repo_root / str(case.check.get("schema_file", "dofus-network/agent/feature_schema.py"))
        artifact_rel = case.check.get("artifact_file")
        if not schema_path.exists():
            return CaseResult(case.id, case.name, case.category, case.severity, "skip", "schema file not present", {"schema_file": str(schema_path)})
        expected_hash = case.check.get("expected_hash")
        # compute current hash by importing logic-less: parse FEATURE_NAMES? safer to execute in subprocess-like? 
        # We'll compute from file content by evaluating FEATURE_NAMES constant if present.
        text = schema_path.read_text(encoding="utf-8")
        # lightweight extraction: look for FEATURE_NAMES = [ ... ]
        import ast
        mod = ast.parse(text)
        feature_names = None
        for node in mod.body:
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id == "FEATURE_NAMES":
                        feature_names = ast.literal_eval(node.value)
        if feature_names is None:
            return CaseResult(case.id, case.name, case.category, case.severity, "error", "FEATURE_NAMES not found in schema")
        actual = hashlib.sha256(json.dumps(feature_names, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
        evidence: dict[str, Any] = {"schema_file": str(schema_path.relative_to(self.repo_root)), "actual_hash": actual, "feature_count": len(feature_names)}
        if artifact_rel:
            ap = _resolve(self.repo_root, str(artifact_rel))
            evidence["artifact_file"] = str(artifact_rel)
            evidence["artifact_present"] = ap.exists()
            if ap.exists() and ap.suffix == ".pkl":
                try:
                    obj = _safe_pickle_load(ap)
                    if isinstance(obj, dict):
                        evidence["artifact_feature_order_hash"] = obj.get("feature_order_hash")
                        evidence["artifact_feature_count"] = len(obj.get("feature_names", [])) if obj.get("feature_names") else None
                except Exception as exc:
                    evidence["artifact_load_error"] = f"{type(exc).__name__}: {exc}"
        if expected_hash and str(expected_hash) != actual:
            return CaseResult(case.id, case.name, case.category, case.severity, "fail", "feature schema hash mismatch", {**evidence, "expected_hash": expected_hash})
        # if artifact has hash, compare
        art_hash = evidence.get("artifact_feature_order_hash")
        if art_hash and str(art_hash) != actual:
            return CaseResult(case.id, case.name, case.category, case.severity, "fail", "artifact feature hash differs from current schema hash", evidence)
        return CaseResult(case.id, case.name, case.category, case.severity, "pass", "feature schema hash is stable/consistent", evidence)

    def _check_pickle_loadable(self, case: VerificationCase) -> CaseResult:
        skipped = self._skip_missing(case)
        if skipped:
            return skipped
        present, _ = _present_artifacts(self.repo_root, case)
        target = present[0]
        # Pickled artifacts often reference repo-local modules; add common roots.
        extra_paths = [
            str(self.repo_root),
            str(self.repo_root / "dofus-network"),
            str(self.repo_root / "tools"),
        ]
        added: list[str] = []
        for p in extra_paths:
            if p not in sys.path:
                sys.path.insert(0, p)
                added.append(p)
        def _load():
            return _safe_pickle_load(target)

        try:
            obj = _load()
        except Exception as exc:
            # Retry once after clearing cached agent modules that may have been
            # imported from a conflicting location on sys.path.
            cleared = []
            for k in list(sys.modules.keys()):
                if k == "agent" or k.startswith("agent."):
                    mod = sys.modules.get(k)
                    mod_file = getattr(mod, "__file__", "") or ""
                    if str(self.repo_root / "dofus-network") not in mod_file:
                        cleared.append(k)
                        sys.modules.pop(k, None)
            try:
                obj = _load()
            except Exception as exc2:
                return CaseResult(
                    case.id, case.name, case.category, case.severity, "fail",
                    f"pickle load failed: {type(exc2).__name__}: {exc2}",
                    {"path": str(target.relative_to(self.repo_root)), "first_error": f"{type(exc).__name__}: {exc}", "cleared_modules": cleared[:30]},
                )
        finally:
            for p in added:
                try:
                    sys.path.remove(p)
                except ValueError:
                    pass
        info: dict[str, Any] = {"path": str(target.relative_to(self.repo_root)), "type": type(obj).__name__}
        if isinstance(obj, dict):
            info["keys"] = sorted(list(obj.keys()))[:50]
        return CaseResult(case.id, case.name, case.category, case.severity, "pass", "pickle artifact loadable", info)

    def _check_jsonl_no_content_hash_overlap(self, case: VerificationCase) -> CaseResult:
        # similar to entity overlap but hashes content excluding volatile fields
        skipped = self._skip_missing(case)
        if skipped:
            return skipped
        present, missing = _present_artifacts(self.repo_root, case)
        if len(present) < 2:
            return CaseResult(case.id, case.name, case.category, case.severity, "skip", "need at least two present artifacts", {"missing": missing})
        ignore = set(case.check.get("ignore_fields") or ["ts", "timestamp", "session", "session_id", "id"])
        limit = case.check.get("limit")
        def content_hash(row: dict[str, Any]) -> str:
            canon = {k: v for k, v in row.items() if k not in ignore}
            payload = json.dumps(canon, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            return hashlib.sha256(payload).hexdigest()
        left = {_ for _ in (content_hash(r) for r in _read_jsonl(present[0], limit=limit))}
        right = {_ for _ in (content_hash(r) for r in _read_jsonl(present[1], limit=limit))}
        overlap = list(left & right)[:20]
        if overlap:
            return CaseResult(
                case.id, case.name, case.category, case.severity, "fail",
                f"content-hash overlap across artifacts ({len(left & right)} sampled hashes)",
                {"overlap_sample": overlap, "left": str(present[0].relative_to(self.repo_root)), "right": str(present[1].relative_to(self.repo_root))},
            )
        return CaseResult(case.id, case.name, case.category, case.severity, "pass", "no content-hash overlap detected", {"left_rows": len(left), "right_rows": len(right)})

    def _check_jsonl_tool_outcome_shortcut(self, case: VerificationCase) -> CaseResult:
        skipped = self._skip_missing(case)
        if skipped:
            return skipped
        rows = _artifact_rows(self.repo_root, case, limit=case.check.get("limit"))
        tool_field = str(case.check.get("tool_field", "tool"))
        label_field = str(case.check.get("label_field", "verdict"))
        min_rows_per_tool = int(case.check.get("min_rows_per_tool", 20))
        purity_threshold = float(case.check.get("purity_threshold", 0.99))
        if not rows:
            return CaseResult(case.id, case.name, case.category, case.severity, "skip", "no rows loaded")
        by_tool: dict[str, dict[str, int]] = {}
        for row in rows:
            tool = _get_path(row, tool_field)
            label = _get_path(row, label_field)
            if tool is None or label is None:
                continue
            t = str(tool)
            l = str(label)
            by_tool.setdefault(t, {})[l] = by_tool.setdefault(t, {}).get(l, 0) + 1
        shortcuts = []
        for tool, counts in by_tool.items():
            total = sum(counts.values())
            if total < min_rows_per_tool:
                continue
            majority = max(counts.values())
            purity = majority / total
            if purity >= purity_threshold:
                shortcuts.append({"tool": tool, "total": total, "purity": purity, "counts": counts})
        if shortcuts:
            shortcuts.sort(key=lambda x: (-x["purity"], -x["total"]))
            return CaseResult(
                case.id, case.name, case.category, case.severity, "fail",
                f"tool->outcome shortcut detected for {len(shortcuts)} tools",
                {"shortcuts": shortcuts[:20], "rows_checked": len(rows), "purity_threshold": purity_threshold},
            )
        return CaseResult(
            case.id, case.name, case.category, case.severity, "pass",
            "no extreme tool->outcome shortcut detected",
            {"rows_checked": len(rows), "tools_checked": len(by_tool), "purity_threshold": purity_threshold},
        )
