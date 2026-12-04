"""Fast JSON via orjson when available, stdlib fallback otherwise."""

from __future__ import annotations

import codecs
import json
import logging
import sys
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger(__name__)

try:
    import orjson as _orjson
except ImportError:  # pragma: no cover
    _orjson = None

_OPTIONS = _orjson.OPT_NON_STR_KEYS if _orjson else 0


def dumps_bytes(value: Any) -> bytes:
    if _orjson is not None:
        try:
            return _orjson.dumps(value, option=_OPTIONS)
        except TypeError as exc:
            logger.debug("[jsonio] orjson dump failed: %s", exc)
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def dumps(value: Any) -> str:
    return dumps_bytes(value).decode("utf-8")


def loads(data: Any) -> Any:
    if _orjson is not None:
        return _orjson.loads(data)
    if isinstance(data, (bytes, bytearray, memoryview)):
        data = bytes(data).decode("utf-8")
    return json.loads(data)


def iter_rows(path: Any) -> Iterator[dict]:
    """Yield every JSON object in a line-delimited log; tolerates glued lines and torn tails."""
    path = Path(path)
    if not path.is_file():
        return
    dec = json.JSONDecoder()
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            text = line.strip()
            if not text.startswith("{"):
                continue
            i = 0
            while i < len(text):
                try:
                    row, i = dec.raw_decode(text, i)
                except ValueError:
                    break
                if isinstance(row, dict):
                    yield row
                while i < len(text) and text[i] in " \t":
                    i += 1


def iter_array(path: Any, chunk_bytes: int = 1 << 20) -> Iterator[Any]:
    """Yield objects from a top-level JSON array file, streaming in blocks."""
    path = Path(path)
    if not path.is_file():
        return
    dec = json.JSONDecoder()
    tdec = codecs.getincrementaldecoder("utf-8")("replace")
    buf, pos, eof, started = "", 0, False, False
    with path.open("rb") as fh:
        def fill() -> bool:
            nonlocal buf, eof
            if eof:
                return False
            raw = fh.read(chunk_bytes)
            if not raw:
                eof = True
                buf += tdec.decode(b"", True)
                return False
            buf += tdec.decode(raw)
            return True

        while True:
            while True:
                if pos >= len(buf):
                    if not fill():
                        return
                    continue
                c = buf[pos]
                if c in " \t\r\n":
                    pos += 1
                    continue
                if not started:
                    if c != "[":
                        return
                    started, pos = True, pos + 1
                    continue
                if c == ",":
                    pos += 1
                    continue
                if c == "]":
                    return
                break
            if pos >= len(buf) or buf[pos] != "{":
                return
            try:
                row, pos = dec.raw_decode(buf, pos)
            except ValueError:
                if not fill():
                    return
                continue
            yield row
            if len(buf) - pos < 4096 or pos > 4 * chunk_bytes:
                buf, pos = buf[pos:], 0


def utf8_console() -> None:
    """Force stdout/stderr to UTF-8 (Windows console safety)."""
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            try:
                s.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass
