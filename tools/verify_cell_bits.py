#!/usr/bin/env python3
"""Phase 1: Cell bitfield spot-check harness.

Ground truth for bit meanings must come from client constants (recon/cell_bits.json),
not from expectations derived from this same inference.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path


@dataclass(frozen=True)
class CellFlags:
    los: bool
    mov: bool
    non_walkable_during_fight: bool
    road: bool
    farm: bool
    visible: bool
    raw_l: int
    override_raw: int | None  # 'c' field: border/change-map mask; signed in JSON
    has_c: bool


def load_flags_source(path: str | Path) -> dict:
    src = json.loads(Path(path).read_text())
    required = {"source", "buildVersion", "constants"}
    missing = required - set(src.keys())
    if missing:
        raise ValueError(f"flags_source missing required fields: {sorted(missing)}")
    return src


def decode_cell(cell: dict, bit_map: dict[str, int], flags_source: dict | None = None) -> CellFlags:
    """Decode a map cell object {l: int, c?: int}.

    bit_map must be populated from client constants (recon/cell_bits.json), not inferred.
    """
    if flags_source is not None:
        load_flags_source_dict(flags_source)
    raw_l = int(cell.get("l", 0))
    c = cell.get("c")
    override_raw = int(c) if c is not None else None
    # defaults follow common Dofus semantics; caller should supply real client bits
    los_bit = bit_map.get("los", bit_map.get("line_of_sight", 2))
    mov_bit = bit_map.get("mov", bit_map.get("movement", 1))
    nwf_bit = bit_map.get("non_walkable_during_fight", 4)
    road_bit = bit_map.get("road", bit_map.get("road", 0))
    farm_bit = bit_map.get("farm", bit_map.get("farm_cell", 32))
    vis_bit = bit_map.get("visible", 64)
    return CellFlags(
        los=bool(raw_l & los_bit) if los_bit else False,
        mov=bool(raw_l & mov_bit) if mov_bit else False,
        non_walkable_during_fight=bool(raw_l & nwf_bit) if nwf_bit else False,
        road=bool(raw_l & road_bit) if road_bit else False,
        farm=bool(raw_l & farm_bit) if farm_bit else False,
        visible=bool(raw_l & vis_bit) if vis_bit else False,
        raw_l=raw_l,
        override_raw=override_raw,
        has_c=c is not None,
    )


def load_flags_source_dict(src: dict) -> None:
    required = {"source", "buildVersion", "constants"}
    missing = required - set(src.keys())
    if missing:
        raise ValueError(f"flags_source missing required fields: {sorted(missing)}")


def run_spot_checks(cells: list[dict], bit_map: dict[str, int], expected: dict[int, dict[str, object]],
                    flags_source: dict) -> None:
    load_flags_source_dict(flags_source)
    for cell_id, exp in expected.items():
        cell = cells[cell_id]
        decoded = decode_cell(cell, bit_map)
        for field_name, exp_val in exp.items():
            actual = getattr(decoded, field_name)
            assert actual == exp_val, (
                f"Cell {cell_id} {field_name}: got {actual}, expected {exp_val} "
                f"(raw_l={decoded.raw_l} c={decoded.override_raw} source={flags_source.get('source')})"
            )
