#!/usr/bin/env python3
"""Derive per-character playtime from decoded play_<instance>.jsonl.

Sources (observed in this repo's protocol notes / common Dofus Touch messages):
- world:   GameContextCreateMessage, CurrentMapMessage, MapComplementaryInformationsDataMessage
- fight:   GameFightJoinMessage, GameFightShowFighterMessage, GameFightEndMessage
- presence:FriendsListMessage, FriendAddedMessage, GuildMemberOnlineStatusMessage (best-effort)
- disconnect/session close: socket_close pseudo-frame, NetworkDataContainerMessage absence is NOT used

Rules (from mission):
- one row per observed session segment
- merge segments with gap < 120s into one
- never infer playtime from absence of frames alone; close on explicit leave/disconnect or 15-min silence, and tag which
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SILENCE_S = 15 * 60
MERGE_GAP_S = 120


def parse_ts(ts: str | None, ts_ms: int | None) -> datetime | None:
    if ts:
        try:
            # normalize trailing Z
            if ts.endswith("Z"):
                ts = ts[:-1] + "+00:00"
            return datetime.fromisoformat(ts).astimezone(timezone.utc)
        except Exception:
            pass
    if ts_ms is not None:
        try:
            return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
        except Exception:
            pass
    return None


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if dt else None


def dig(obj: Any, *paths: str):
    for p in paths:
        cur = obj
        ok = True
        for part in p.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                ok = False
                break
        if ok and cur is not None:
            return cur
    return None


def character_rows(msg: str, payload: Any) -> list[dict]:
    rows = []
    if not isinstance(payload, dict):
        return rows
    # Character list / selection / identification
    if msg in {"CharactersListMessage", "CharactersListWithModificationsMessage"}:
        chars = payload.get("characters") or []
        for c in chars if isinstance(chars, list) else []:
            if isinstance(c, dict):
                cid = dig(c, "id", "characterId")
                name = dig(c, "name")
                if cid is not None:
                    rows.append({"character_id": cid, "name": name, "source": "presence"})
    if msg in {"CharacterSelectedSuccessMessage", "CharacterSelectionMessage", "IdentificationSuccessMessage", "IdentificationSuccessWithLoginTokenMessage"}:
        cid = dig(payload, "infos.id", "infos.characterId", "id", "characterId")
        name = dig(payload, "infos.name", "name", "login")
        if cid is not None:
            rows.append({"character_id": cid, "name": name, "source": "world"})
    # Fight join / fighter shown
    if msg in {"GameFightJoinMessage", "GameFightShowFighterMessage", "GameFightSynchronizeMessage"}:
        fighters = payload.get("fighters") or payload.get("informations") or []
        if isinstance(fighters, dict):
            fighters = [fighters]
        for fgt in fighters if isinstance(fighters, list) else []:
            if not isinstance(fgt, dict):
                continue
            ctx = fgt.get("contextualId", fgt.get("id"))
            name = dig(fgt, "name", "disposition.name")
            # contextualId may encode character; keep it as observed id.
            if ctx is not None and name is not None:
                rows.append({"character_id": ctx, "name": name, "source": "fight"})
    # Friend/contact presence
    if msg in {"FriendsListMessage", "FriendAddedMessage", "FriendUpdateMessage", "AcquaintanceAddedMessage"}:
        friends = payload.get("friends") or payload.get("friendAdded") or payload.get("friend") or []
        if isinstance(friends, dict):
            friends = [friends]
        for fr in friends if isinstance(friends, list) else []:
            if not isinstance(fr, dict):
                continue
            cid = dig(fr, "accountId", "playerId", "id")
            name = dig(fr, "playerName", "name", "accountName")
            if cid is not None and name is not None:
                rows.append({"character_id": cid, "name": name, "source": "friendlist"})
    return rows


def zone_from(msg: str, payload: Any) -> Any:
    if not isinstance(payload, dict):
        return None
    if msg in {"CurrentMapMessage", "MapComplementaryInformationsDataMessage", "MapInformationsRequestMessage"}:
        return dig(payload, "mapId", "map.id")
    if msg in {"GameContextCreateMessage"}:
        return dig(payload, "context", "mapId")
    return None


class Session:
    def __init__(self, character_id: Any, name: str | None, start: datetime, zone_id: Any, source: str):
        self.character_id = character_id
        self.name = name
        self.start = start
        self.last = start
        self.zone_id = zone_id
        self.source = source
        self.close_reason = None
        self.end: datetime | None = None

    def touch(self, dt: datetime, zone_id: Any, source: str) -> None:
        self.last = dt
        if zone_id is not None:
            self.zone_id = zone_id
        if source:
            self.source = source

    def close(self, dt: datetime, reason: str) -> dict:
        self.end = dt
        self.close_reason = reason
        dur = int((self.end - self.start).total_seconds())
        if dur < 0:
            dur = 0
        return {
            "character_id": self.character_id,
            "name": self.name,
            "session_start": iso(self.start),
            "session_end": iso(self.end),
            "duration_s": dur,
            "zone_id": self.zone_id,
            "source": self.source,
            "close_reason": reason,
        }


def merge_segments(rows: list[dict]) -> list[dict]:
    if not rows:
        return rows
    rows = sorted(rows, key=lambda r: (str(r.get("character_id")), r.get("session_start") or ""))
    merged = []
    for r in rows:
        if not merged:
            merged.append(dict(r))
            continue
        prev = merged[-1]
        same = str(prev.get("character_id")) == str(r.get("character_id"))
        prev_end = parse_ts(prev.get("session_end"), None)
        cur_start = parse_ts(r.get("session_start"), None)
        if same and prev_end and cur_start:
            gap = (cur_start - prev_end).total_seconds()
            if gap < MERGE_GAP_S:
                prev["session_end"] = r.get("session_end")
                end_dt = parse_ts(prev["session_end"], None)
                start_dt = parse_ts(prev["session_start"], None)
                if end_dt is not None and start_dt is not None:
                    prev["duration_s"] = int((end_dt - start_dt).total_seconds())
                prev["zone_id"] = r.get("zone_id", prev.get("zone_id"))
                prev["close_reason"] = r.get("close_reason", prev.get("close_reason"))
                prev["merged"] = True
                continue
        merged.append(dict(r))
    return merged


def derive(instance: str) -> Path:
    play_path = ROOT / f"play_{instance}.jsonl"
    out_path = ROOT / "playtime.jsonl"
    sessions: dict[str, Session] = {}
    closed: list[dict] = []

    def close_all(dt: datetime, reason: str):
        for k, s in list(sessions.items()):
            closed.append(s.close(dt, reason))
            del sessions[k]

    last_dt: datetime | None = None
    if play_path.exists():
        with play_path.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec.get("_header"):
                    continue
                dt = parse_ts(rec.get("ts"), rec.get("ts_ms"))
                if dt is None:
                    continue
                # 15-min silence closes open segments (tagged)
                if last_dt and (dt - last_dt).total_seconds() > SILENCE_S:
                    for k, s in list(sessions.items()):
                        end = last_dt
                        closed.append(s.close(end, "silence_15m"))
                        del sessions[k]
                last_dt = dt

                msg = rec.get("message") or ""
                payload = rec.get("payload")
                zone_id = zone_from(msg, payload)

                # explicit disconnect/leave signals
                if msg in {"GameContextRemoveElementMessage", "GameContextDestroyMessage", "CharacterDeletionErrorMessage"}:
                    # not a global disconnect; ignore for now unless tied to character
                    pass
                if msg == "socket_close" or rec.get("message") == "socket_close":
                    close_all(dt, "disconnect")
                    continue

                for row in character_rows(msg, payload):
                    key = str(row["character_id"])
                    src = row.get("source", "world")
                    if key not in sessions:
                        sessions[key] = Session(row["character_id"], row.get("name"), dt, zone_id, src)
                    else:
                        s = sessions[key]
                        if row.get("name") and not s.name:
                            s.name = row["name"]
                        s.touch(dt, zone_id, src)

                # any observed activity touches all known sessions for that instance
                for s in sessions.values():
                    if (dt - s.last).total_seconds() <= SILENCE_S:
                        s.touch(dt, zone_id, s.source)

    # close remaining as open-ended? no - mission says close on explicit leave/disconnect/15-min silence.
    # If still open at EOF without explicit close, emit with session_end=null and reason="open".
    for s in sessions.values():
        dur = int((s.last - s.start).total_seconds())
        closed.append({
            "character_id": s.character_id,
            "name": s.name,
            "session_start": iso(s.start),
            "session_end": None,
            "duration_s": max(0, dur),
            "zone_id": s.zone_id,
            "source": s.source,
            "close_reason": "open",
        })

    closed = merge_segments(closed)
    header = {"_header": True, "schema": "playtime-v1", "instance": instance, "source_play": str(play_path)}
    with out_path.open("w", encoding="utf-8") as f:
        f.write(json.dumps(header, ensure_ascii=False) + "\n")
        for r in closed:
            f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
    return out_path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", required=True)
    args = ap.parse_args()
    out = derive(args.instance)
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
