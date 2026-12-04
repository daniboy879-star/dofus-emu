"""Make dead stdout/stderr harmless so diagnostic output never kills a loop."""

import sys

_TAIL_LINES = 40
_MARKER = "_dofus_console_guard"


class GuardedStream:
    """Text stream that never raises on write/flush and keeps a tail of swallowed output."""

    def __init__(self, real, name="stdout"):
        self._real = real
        self._name = name
        self._tail = []
        self.broken = False
        self.swallowed = 0

    def write(self, text):
        if text is None:
            return 0
        try:
            text = str(text)
        except Exception:  # noqa: BLE001
            text = "<unprintable>"
        if not self.broken:
            try:
                written = self._real.write(text)
                self._remember(text)
                return len(text) if written is None else written
            except (OSError, ValueError):
                self.broken = True
        self.swallowed += 1
        self._remember(text)
        return len(text)

    def flush(self):
        if self.broken:
            return
        try:
            self._real.flush()
        except (OSError, ValueError):
            self.broken = True

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def isatty(self):
        return False

    def fileno(self):
        if self.broken:
            raise OSError("console guard: %s is broken" % self._name)
        return self._real.fileno()

    def readable(self):
        return False

    def writable(self):
        return True

    def seekable(self):
        return False

    @property
    def closed(self):
        return False

    @property
    def encoding(self):
        return getattr(self._real, "encoding", "utf-8") or "utf-8"

    @property
    def errors(self):
        return getattr(self._real, "errors", "replace") or "replace"

    def reconfigure(self, **kwargs):
        target = getattr(self._real, "reconfigure", None)
        if target is None:
            return
        try:
            target(**kwargs)
        except (OSError, ValueError):
            self.broken = True

    def close(self):
        self.flush()

    def _remember(self, text):
        if not text:
            return
        for line in str(text).splitlines():
            if not line.strip():
                continue
            self._tail.append(line[:400])
        overflow = len(self._tail) - _TAIL_LINES
        if overflow > 0:
            del self._tail[:overflow]

    def tail(self, count=12):
        return [] if count <= 0 else list(self._tail[-count:])

    def status(self):
        return {"name": self._name, "broken": bool(self.broken), "swallowed": self.swallowed, "tail": self.tail()}


def install(streams=("stdout", "stderr")) -> list:
    """Wrap named std streams. Idempotent; returns installed guards."""
    installed = []
    for name in streams:
        current = getattr(sys, name, None)
        if isinstance(current, GuardedStream):
            installed.append(current)
            continue
        if current is None:
            guard = GuardedStream(_NullWriter(), name)
            guard.broken = True
        else:
            guard = GuardedStream(current, name)
        setattr(sys, name, guard)
        setattr(sys, _MARKER, True)
        installed.append(guard)
    return installed


def status() -> dict:
    """Guard status for /brain/health. Empty when not installed."""
    out = {}
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if isinstance(stream, GuardedStream):
            out[name] = stream.status()
    return out


class _NullWriter:
    """Stand-in for a process started with no console."""

    encoding = "utf-8"
    errors = "replace"

    def write(self, text):
        return len(text or "")

    def flush(self):
        return None

    def fileno(self):
        raise OSError("console guard: no console")
