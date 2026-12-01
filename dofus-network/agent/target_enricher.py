"""Best-effort enrichment of targeting hints from local DBs.

The enricher is intentionally defensive: missing DBs, missing tables, or schema
mismatches should not break callers.

Example
-------
>>> enricher = TargetEnricher("quest.db")
>>> target = {"action": "quest.advance", "quest_id": 1}
>>> enricher.enrich(target)  # doctest: +SKIP
{'action': 'quest.advance', 'quest_id': 1}
"""
from __future__ import annotations

import json
import sqlite3
import sys
import warnings
from pathlib import Path
from typing import Any


def _as_path(value: Any) -> Path | None:
    if value is None:
        return None
    if isinstance(value, Path):
        return value
    if isinstance(value, str) and value.strip():
        return Path(value)
    return None


def _is_connection(value: Any) -> bool:
    return isinstance(value, sqlite3.Connection)


class TargetEnricher:
    """Fill target fields from quest/world/text DBs when available.

    Parameters may be sqlite3 connections or filesystem paths to SQLite DBs.
    Missing or invalid DBs are ignored.
    """

    DEFAULT_FLOORS: dict[str, float] = {
        "step_id": 0.9,
        "objective_id": 0.8,
        "expected_reply_ids": 0.7,
    }

    def __init__(
        self,
        quest_db: str | Path | sqlite3.Connection | None = None,
        world_db: str | Path | sqlite3.Connection | None = None,
        text_db: str | Path | sqlite3.Connection | None = None,
        report_mode: bool = False,
    ) -> None:
        self._quest_db = quest_db
        self._world_db = world_db
        self._text_db = text_db
        self._conns: dict[str, sqlite3.Connection | None] = {}
        self._opened: set[str] = set()
        self.report_mode = bool(report_mode)
        self.warnings: list[str] = []
        self.counts: dict[str, int] = {
            "targets_seen": 0,
            "targets_enriched": 0,
            "missing_db": 0,
            "missing_table": 0,
            "unresolved_step_id": 0,
            "unresolved_objective_id": 0,
            "unresolved_expected_reply_ids": 0,
        }

    def _get_conn(self, name: str, value: Any) -> sqlite3.Connection | None:
        if name in self._conns:
            return self._conns[name]
        conn: sqlite3.Connection | None = None
        if _is_connection(value):
            conn = value
        else:
            path = _as_path(value)
            if path is not None:
                try:
                    if path.exists() and path.is_file():
                        uri = path.resolve().as_uri() + "?mode=ro"
                        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
                        conn.row_factory = sqlite3.Row
                        self._opened.add(name)
                except Exception:
                    conn = None
        self._conns[name] = conn
        return conn

    @property
    def quest_conn(self) -> sqlite3.Connection | None:
        return self._get_conn("quest", self._quest_db)

    @property
    def world_conn(self) -> sqlite3.Connection | None:
        return self._get_conn("world", self._world_db)

    @property
    def text_conn(self) -> sqlite3.Connection | None:
        return self._get_conn("text", self._text_db)

    def close(self) -> None:
        for name in list(self._opened):
            conn = self._conns.get(name)
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        self._opened.clear()
        self._conns.clear()

    def __enter__(self) -> "TargetEnricher":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def dbs_present(self) -> bool:
        return any(
            conn is not None
            for conn in (self.quest_conn, self.world_conn, self.text_conn)
        )

    @staticmethod
    def report(field: str, resolved: int, total: int, floor: float) -> float:
        """Print a resolution rate and raise when below floor."""
        rate = (resolved / total) if total else 0.0
        line = f"enrich {field}: {resolved}/{total} = {rate:.3f}"
        print(line)
        if total and rate < floor:
            raise RuntimeError(
                f"enrich {field}: {resolved}/{total} = {rate:.3f} < floor {floor:.3f}"
            )
        return rate

    def _warn(self, msg: str) -> None:
        self.warnings.append(msg)
        warnings.warn(msg, RuntimeWarning, stacklevel=2)

    def _count_unresolved(self, target: dict[str, Any]) -> None:
        for field in ("step_id", "objective_id", "expected_reply_ids"):
            if self._needs_fill(target, field):
                key = f"unresolved_{field}"
                self.counts[key] = self.counts.get(key, 0) + 1
                if self.report_mode:
                    self._warn(f"enrich: unresolved {field} in report mode")

    # -- helpers ---------------------------------------------------------------

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
        try:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name = ?",
                (table,),
            ).fetchone()
            return row is not None
        except Exception:
            return False

    @staticmethod
    def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
        try:
            rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
            return {str(r[1]) for r in rows if len(r) > 1}
        except Exception:
            return set()

    @staticmethod
    def _coerce_int(value: Any) -> int | None:
        try:
            if value is None or value == "":
                return None
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _coerce_int_list(value: Any) -> list[int] | None:
        if value is None:
            return None
        if isinstance(value, list):
            out = []
            for item in value:
                iv = TargetEnricher._coerce_int(item)
                if iv is not None:
                    out.append(iv)
            return out
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            try:
                parsed = json.loads(text)
            except Exception:
                parsed = None
            if isinstance(parsed, list):
                return TargetEnricher._coerce_int_list(parsed)
            # comma/space separated
            parts = [p for p in text.replace(",", " ").split() if p]
            out = []
            for p in parts:
                iv = TargetEnricher._coerce_int(p)
                if iv is not None:
                    out.append(iv)
            return out or None
        return None

    @staticmethod
    def _needs_fill(target: dict[str, Any], key: str) -> bool:
        val = target.get(key)
        if val is None:
            return True
        if isinstance(val, (list, tuple, set, dict, str)) and len(val) == 0:
            return True
        return False

    @staticmethod
    def _set_if_missing(target: dict[str, Any], key: str, value: Any) -> bool:
        if value is None:
            return False
        if not TargetEnricher._needs_fill(target, key):
            return False
        target[key] = value
        return True

    def _query_one(self, conn: sqlite3.Connection, sql: str, params: tuple[Any, ...]) -> Any:
        try:
            return conn.execute(sql, params).fetchone()
        except Exception:
            return None

    def _query_all(self, conn: sqlite3.Connection, sql: str, params: tuple[Any, ...]) -> list[Any]:
        try:
            return list(conn.execute(sql, params).fetchall())
        except Exception:
            return []

    # -- reporting / validation ------------------------------------------------

    @staticmethod
    def _is_quest_advance_target(row: Any) -> tuple[bool, dict[str, Any] | None]:
        if not isinstance(row, dict):
            return False, None
        target = row
        action = row.get("action") or row.get("tool") or row.get("type") or row.get("name")
        if isinstance(row.get("target"), dict):
            target = row["target"]
            action = action or target.get("action") or target.get("tool") or target.get("type") or target.get("name")
        if action is not None and str(action) != "quest.advance":
            return False, None
        if not isinstance(target, dict):
            return False, None
        return True, target

    def _iter_quest_advance_targets(self, rows_or_targets: Any) -> list[dict[str, Any]]:
        if rows_or_targets is None:
            return []
        items = rows_or_targets if isinstance(rows_or_targets, list) else [rows_or_targets]
        out: list[dict[str, Any]] = []
        for row in items:
            ok, target = self._is_quest_advance_target(row)
            if ok and target is not None:
                out.append(target)
        return out

    def resolution_report(
        self,
        rows_or_targets: Any,
        floors: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """Compute resolution rates for quest.advance targets.

        Floors default to step_id=0.9, objective_id=0.8, expected_reply_ids=0.7.
        Raises RuntimeError when a field is below floor. Step_id capture failure
        is enforced when DBs are present.
        """
        floors = dict(self.DEFAULT_FLOORS if floors is None else floors)
        targets = self._iter_quest_advance_targets(rows_or_targets)
        fields = ("step_id", "objective_id", "expected_reply_ids")
        resolved: dict[str, int] = {f: 0 for f in fields}
        totals: dict[str, int] = {f: 0 for f in fields}
        for t in targets:
            for f in fields:
                totals[f] += 1
                if not self._needs_fill(t, f):
                    resolved[f] += 1

        rates: dict[str, float] = {}
        for f in fields:
            floor = float(floors.get(f, 0.0))
            effective_floor = floor
            if f == "step_id" and not self.dbs_present:
                effective_floor = 0.0
            rates[f] = self.report(f, resolved[f], totals[f], effective_floor)

        # Explicit capture-fail guard as specified.
        step_floor = float(floors.get("step_id", 0.9))
        step_total = totals["step_id"]
        step_rate = rates.get("step_id", 0.0)
        if self.dbs_present and step_total and step_rate < step_floor:
            raise RuntimeError(
                f"capture failed: quest.advance step_id resolution {step_rate:.3f} < {step_floor:.3f} while DBs present"
            )

        return {
            "total": len(targets),
            "resolved": resolved,
            "totals": totals,
            "rates": rates,
            "floors": floors,
            "dbs_present": self.dbs_present,
        }

    def validate_resolution(
        self,
        rows_or_targets: Any,
        floors: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """Alias for resolution_report."""
        return self.resolution_report(rows_or_targets, floors=floors)

    # -- enrichment ------------------------------------------------------------

    def enrich(self, target: dict[str, Any] | None) -> dict[str, Any] | None:
        """Fill step_id/expected_reply_ids/objective_id from quest DB when available.

        The target dict is mutated in place and also returned. Missing DBs/tables
        are ignored defensively, but in report mode they emit warnings/counts.
        """
        if not isinstance(target, dict):
            return target

        self.counts["targets_seen"] += 1
        conn = self.quest_conn
        if conn is None:
            self.counts["missing_db"] += 1
            if self.report_mode:
                self._warn("enrich: quest DB unavailable; target left unresolved")
                self._count_unresolved(target)
            return target

        try:
            self._enrich_from_quest_db(conn, target)
        except Exception as exc:
            # Defensive: enrichment must never break the caller.
            if self.report_mode:
                self._warn(f"enrich: failed defensively: {exc}")
                self._count_unresolved(target)
            return target

        if self.report_mode:
            self._count_unresolved(target)
        self.counts["targets_enriched"] += 1
        return target

    def _enrich_from_quest_db(self, conn: sqlite3.Connection, target: dict[str, Any]) -> None:
        # If objective_id is known, try to fill step_id/expected_reply_ids directly.
        objective_id = self._coerce_int(target.get("objective_id"))
        if objective_id is not None:
            self._fill_from_objective_id(conn, target, objective_id)

        # If still missing, try to resolve by quest_id + step_id/npc_id/map hints.
        if self._needs_fill(target, "objective_id") or self._needs_fill(target, "step_id") or self._needs_fill(target, "expected_reply_ids"):
            self._fill_from_quest_hints(conn, target)

        # Second pass if objective_id was discovered.
        objective_id2 = self._coerce_int(target.get("objective_id"))
        if objective_id2 is not None and objective_id2 != objective_id:
            self._fill_from_objective_id(conn, target, objective_id2)

    def _fill_from_objective_id(self, conn: sqlite3.Connection, target: dict[str, Any], objective_id: int) -> None:
        # Try common table names/schemas.
        candidates = [
            "quest_objectives",
            "quest_objective",
            "objectives",
            "QuestObjectives",
        ]
        found_table = False
        for table in candidates:
            if not self._table_exists(conn, table):
                continue
            found_table = True
            cols = self._columns(conn, table)
            if not cols:
                continue
            id_col = "objective_id" if "objective_id" in cols else ("id" if "id" in cols else None)
            if id_col is None:
                continue
            row = self._query_one(conn, f"SELECT * FROM {table} WHERE {id_col} = ?", (objective_id,))
            if row is None:
                continue
            self._fill_from_objective_row(target, row, cols)
            break
        if not found_table:
            self.counts["missing_table"] += 1
            if self.report_mode:
                self._warn("enrich: no quest objective table found")

        # Some schemas store replies in a separate table.
        if self._needs_fill(target, "expected_reply_ids"):
            self._fill_expected_replies(conn, target, objective_id)

    def _fill_from_objective_row(self, target: dict[str, Any], row: Any, cols: set[str]) -> None:
        rowd = {k: row[k] for k in row.keys()} if hasattr(row, "keys") else {}

        for key in ("step_id", "quest_step_id", "stepId"):
            if key in cols and self._needs_fill(target, "step_id"):
                self._set_if_missing(target, "step_id", self._coerce_int(rowd.get(key)))
        for key in ("objective_id", "id"):
            if key in cols and self._needs_fill(target, "objective_id"):
                self._set_if_missing(target, "objective_id", self._coerce_int(rowd.get(key)))

        # expected_reply_ids may be in columns or encoded in params/json.
        for key in ("expected_reply_ids", "expectedReplies", "reply_ids", "responses", "expected_reply_id"):
            if key in cols and self._needs_fill(target, "expected_reply_ids"):
                replies = self._coerce_int_list(rowd.get(key))
                if replies:
                    self._set_if_missing(target, "expected_reply_ids", replies)

        if self._needs_fill(target, "expected_reply_ids"):
            for key in ("params_json", "params", "parameters_json", "parameters", "data_json", "data"):
                if key not in cols:
                    continue
                params = rowd.get(key)
                replies = self._extract_replies_from_blob(params)
                if replies:
                    self._set_if_missing(target, "expected_reply_ids", replies)
                    break

    def _extract_replies_from_blob(self, blob: Any) -> list[int] | None:
        if blob is None:
            return None
        obj = blob
        if isinstance(blob, str):
            text = blob.strip()
            if not text:
                return None
            try:
                obj = json.loads(text)
            except Exception:
                return None
        if isinstance(obj, list):
            vals = self._coerce_int_list(obj)
            return vals or None
        if not isinstance(obj, dict):
            return None
        for key in (
            "expected_reply_ids", "expectedReplies", "reply_ids", "replyIds",
            "responses", "response_ids", "dialog_reply_ids",
        ):
            if key in obj:
                vals = self._coerce_int_list(obj.get(key))
                if vals:
                    return vals
        # Sometimes nested under dialog/answer fields.
        for key in ("dialog", "answer", "answers", "response"):
            nested = obj.get(key)
            if isinstance(nested, dict):
                vals = self._extract_replies_from_blob(nested)
                if vals:
                    return vals
            if isinstance(nested, list):
                ints = [v for v in (self._coerce_int(x) for x in nested) if v is not None]
                if ints:
                    return ints
        return None

    def _fill_expected_replies(self, conn: sqlite3.Connection, target: dict[str, Any], objective_id: int) -> None:
        tables = [
            "quest_objective_replies",
            "objective_replies",
            "quest_objective_dialog_replies",
            "dialog_replies",
        ]
        for table in tables:
            if not self._table_exists(conn, table):
                continue
            cols = self._columns(conn, table)
            if not cols:
                continue
            obj_col = None
            for c in ("objective_id", "quest_objective_id", "objectiveId"):
                if c in cols:
                    obj_col = c
                    break
            reply_col = None
            for c in ("reply_id", "expected_reply_id", "response_id", "dialog_reply_id", "id"):
                if c in cols:
                    reply_col = c
                    break
            if obj_col is None or reply_col is None:
                continue
            rows = self._query_all(
                conn,
                f"SELECT {reply_col} AS reply_id FROM {table} WHERE {obj_col} = ?",
                (objective_id,),
            )
            vals = []
            for r in rows:
                try:
                    rv = r["reply_id"]
                except Exception:
                    rv = r[0] if r else None
                iv = self._coerce_int(rv)
                if iv is not None:
                    vals.append(iv)
            if vals:
                self._set_if_missing(target, "expected_reply_ids", vals)
                return

    def _fill_from_quest_hints(self, conn: sqlite3.Connection, target: dict[str, Any]) -> None:
        quest_id = self._coerce_int(target.get("quest_id"))
        step_id = self._coerce_int(target.get("step_id"))
        npc_id = self._coerce_int(target.get("npc_id"))
        map_id = self._coerce_int(target.get("map_id"))

        if quest_id is None and step_id is None:
            return

        tables = ["quest_objectives", "quest_objective", "objectives", "QuestObjectives"]
        for table in tables:
            if not self._table_exists(conn, table):
                continue
            cols = self._columns(conn, table)
            if not cols:
                continue
            id_col = "objective_id" if "objective_id" in cols else ("id" if "id" in cols else None)
            if id_col is None:
                continue

            where = []
            params: list[Any] = []
            if quest_id is not None and "quest_id" in cols:
                where.append("quest_id = ?")
                params.append(quest_id)
            if step_id is not None:
                for c in ("step_id", "quest_step_id", "stepId"):
                    if c in cols:
                        where.append(f"{c} = ?")
                        params.append(step_id)
                        break
            if not where:
                continue
            # Optional narrowing hints.
            if npc_id is not None and "npc_id" in cols:
                where.append("npc_id = ?")
                params.append(npc_id)
            if map_id is not None and "map_id" in cols:
                where.append("map_id = ?")
                params.append(map_id)

            sql = f"SELECT * FROM {table} WHERE {' AND '.join(where)}"
            # If we have narrowing hints, try with them first; if no result, relax.
            rows = self._query_all(conn, sql, tuple(params))
            if not rows and (npc_id is not None or map_id is not None):
                # relax optional hints
                where2 = []
                params2 = []
                if quest_id is not None and "quest_id" in cols:
                    where2.append("quest_id = ?")
                    params2.append(quest_id)
                if step_id is not None:
                    for c in ("step_id", "quest_step_id", "stepId"):
                        if c in cols:
                            where2.append(f"{c} = ?")
                            params2.append(step_id)
                            break
                if where2:
                    rows = self._query_all(conn, f"SELECT * FROM {table} WHERE {' AND '.join(where2)}", tuple(params2))

            if not rows:
                continue

            # Pick best candidate: prefer row whose npc/map matches if present.
            chosen = None
            for row in rows:
                rowd = {k: row[k] for k in row.keys()} if hasattr(row, "keys") else {}
                score = 0
                if npc_id is not None and self._coerce_int(rowd.get("npc_id")) == npc_id:
                    score += 2
                if map_id is not None and self._coerce_int(rowd.get("map_id")) == map_id:
                    score += 1
                if chosen is None or score > chosen[0]:
                    chosen = (score, row, rowd, cols)
            if chosen is None:
                continue
            _, row, _rowd, row_cols = chosen
            self._fill_from_objective_row(target, row, row_cols)
            oid = self._coerce_int(target.get("objective_id"))
            if oid is not None:
                self._fill_expected_replies(conn, target, oid)
            return


# Module-level convenience alias.
report = TargetEnricher.report


if __name__ == "__main__":
    # Small smoke example: no DBs present, so enrichment is defensive.
    enricher = TargetEnricher(report_mode=True)
    sample = {"action": "quest.advance", "quest_id": 42, "npc_id": 7}
    enricher.enrich(sample)
    print("sample:", sample)
    print("warnings:", len(enricher.warnings))
    print("counts:", enricher.counts)
    try:
        enricher.resolution_report([sample], floors={"step_id": 0.0, "objective_id": 0.0, "expected_reply_ids": 0.0})
    except RuntimeError as exc:
        print("report-error:", exc)
