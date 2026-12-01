#!/usr/bin/env python3
"""Stress the rendered client layout across window sizes.

The desktop client draws a mobile page in a resizable window, and the host
re-scales the whole UI on every resize (`WebView2ClientForm.ApplyAutoZoom`).
That makes "the spacing" a live property: a size where the zoom stops tracking,
a label clips its box, a widget runs past the viewport edge, or two stacked
siblings overlap is a layout defect the login screen only shows at that size.

This drives a running client through a size matrix, measures the box model with
the page-side `debug.layout` tool, and checks the invariants a broken layout
violates first. A rapid-fire phase then hammers the resize path without waiting
between frames, because a zoom handler that only works when it has time to
settle is a bug that shows up exactly when the operator drags a window edge.

Usage:

    python tools/stress_layout_spacing.py
    python tools/stress_layout_spacing.py --sizes 1280x720,800x600,360x240
    python tools/stress_layout_spacing.py --rapid 60 --json out.json
    python tools/stress_layout_spacing.py --recheck out.json

Requires a running DofusFarm host with exactly one client window open (except
for --recheck, which re-scores a stored report without a client).
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as w
import json
import random
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import bridge  # noqa: E402

# The client's own design target (ApplyAutoZoom): the mobile layout is authored
# at 1280x720 and scaled by min(w/1280, h/720), floored at 0.30 and capped at 1.0.
TARGET_W = 1280.0
TARGET_H = 720.0
MIN_ZOOM = 0.30
MAX_ZOOM = 1.00

DEFAULT_SIZES = [
    (360, 240), (360, 640), (480, 800), (640, 360), (640, 480), (720, 1280),
    (800, 600), (1024, 600), (1024, 768), (1280, 720), (1366, 768),
    (1600, 900), (1920, 1080), (2560, 1440), (3440, 1440), (480, 2560),
    (1200, 320), (900, 1600),
]

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010

user32 = ctypes.windll.user32
EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)

LOG_PATH = ROOT.parent / "DofusFarm.log"


# ---------------------------------------------------------------------------
# Bridge
# ---------------------------------------------------------------------------

def directive(tool: str, args: Dict[str, Any],
              target: Optional[str] = None) -> Dict[str, Any]:
    import urllib.request
    payload: Dict[str, Any] = {
        "id": uuid.uuid4().hex,
        "tool": tool,
        "args": args,
        "source": "layout_stress",
    }
    if target:
        payload["target_instance"] = target
    request = urllib.request.Request(
        bridge.directive_url(),
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={**bridge.local_headers(), "Content-Type": "application/json"},
    )
    with bridge.local_opener().open(request, timeout=90) as response:
        return json.loads(response.read().decode("utf-8"))


def layout(target: Optional[str] = None) -> Dict[str, Any]:
    envelope = directive("debug.layout", {}, target)
    result = envelope.get("result") or {}
    if not result.get("ok"):
        raise RuntimeError(result.get("error") or envelope.get("error") or "layout failed")
    data = result.get("data")
    if not isinstance(data, dict) or "viewport" not in data:
        raise RuntimeError("debug.layout returned no viewport: %r" % (data,))
    return data


# ---------------------------------------------------------------------------
# Win32
# ---------------------------------------------------------------------------

def dofusfarm_pids() -> set:
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq DofusFarm.exe", "/FO", "CSV", "/NH"],
        capture_output=True, text=True,
    )
    pids = set()
    for line in out.stdout.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 2 and parts[1].isdigit():
            pids.add(int(parts[1]))
    return pids


def client_size(hwnd: int) -> Tuple[int, int]:
    rect = w.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    return rect.right - rect.left, rect.bottom - rect.top


def window_size(hwnd: int) -> Tuple[int, int, int, int]:
    rect = w.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def webview_windows() -> List[Dict[str, Any]]:
    pids = dofusfarm_pids()
    found: List[Dict[str, Any]] = []

    def callback(hwnd, _lparam):
        pid = w.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in pids or not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 2)
        user32.GetWindowTextW(hwnd, buf, length + 2)
        title = buf.value
        if not title.startswith("[WebView2]"):
            return True
        cw, ch = client_size(hwnd)
        left, top, ww, wh = window_size(hwnd)
        found.append({
            "hwnd": hwnd,
            "title": title,
            "client": (cw, ch),
            "window": (left, top, ww, wh),
            "maximized": bool(user32.IsZoomed(hwnd)),
        })
        return True

    user32.EnumWindows(EnumWindowsProc(callback), 0)
    found.sort(key=lambda item: item["title"])
    return found


def resize_client(hwnd: int, cw: int, ch: int) -> None:
    """Resize the window so its *client* area becomes cw x ch."""
    if user32.IsZoomed(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    _, _, ww, wh = window_size(hwnd)
    cur_cw, cur_ch = client_size(hwnd)
    dx, dy = ww - cur_cw, wh - cur_ch
    user32.SetWindowPos(hwnd, None, 0, 0, cw + dx, ch + dy,
                        SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE)


# ---------------------------------------------------------------------------
# Measurement
# ---------------------------------------------------------------------------

def predicted_zoom(cw: int, ch: int) -> float:
    return max(MIN_ZOOM, min(MAX_ZOOM, min(cw / TARGET_W, ch / TARGET_H)))


def physical_size(data: Dict[str, Any]) -> Tuple[float, float, float]:
    """The page's viewport in device pixels.

    `innerWidth` is CSS pixels, and the host's ZoomFactor divides the window's
    device pixels by exactly that zoom, so `innerWidth * devicePixelRatio` is
    the size the WebView2 control was actually given. Comparing CSS pixels to
    the Win32 client rect makes every zoomed size look like a stuck resize.
    """
    viewport = data.get("viewport") or {}
    dpr = viewport.get("dpr") or 1.0
    return ((viewport.get("w") or 0) * dpr,
            (viewport.get("h") or 0) * dpr, dpr)


def settle(cw: int, ch: int, target: Optional[str],
           deadline_s: float = 3.0, expected_zoom: Optional[float] = None,
           scale: float = 1.0) -> Dict[str, Any]:
    """Wait until the page has settled on the new client size and zoom.

    A resize does three things in sequence: the window changes size, the host
    sets a new ZoomFactor (asynchronous to the renderer), and a delayed resize
    pass runs 150 ms later. Sampling between any two of those measures a
    half-applied layout, so the signature must stay identical for longer than
    the host's own 150 ms follow-up.
    """
    end = time.monotonic() + deadline_s
    stable_since: Optional[float] = None
    signature = None
    last: Optional[Dict[str, Any]] = None

    while time.monotonic() < end:
        try:
            data = layout(target)
        except RuntimeError:
            # A screen transition can hold the page's renderer for a moment;
            # that is not a layout verdict, so keep waiting for the deadline.
            stable_since = None
            signature = None
            time.sleep(0.05)
            continue
        last = data
        viewport = data.get("viewport") or {}
        pw, ph, dpr = physical_size(data)
        size_ok = abs(pw - cw) <= 3 and abs(ph - ch) <= 3
        zoom_ok = (expected_zoom is None
                   or abs(dpr - expected_zoom * scale) <= 0.03)
        sig = (viewport.get("w"), viewport.get("h"), dpr)
        if size_ok and zoom_ok:
            if sig != signature:
                signature = sig
                stable_since = time.monotonic()
            elif time.monotonic() - stable_since >= 0.25:
                return data
        else:
            signature = None
            stable_since = None
        time.sleep(0.05)

    if last is not None:
        return last
    try:
        return layout(target)
    except RuntimeError as exc:
        return {"error": str(exc),
                "viewport": {"w": 0, "h": 0, "dpr": 0, "clientW": 0,
                             "clientH": 0, "scrollW": 0, "scrollH": 0},
                "counts": {"clipped": 0, "edge": 0, "overlaps": 0, "zero": 0},
                "gaps": None, "screen": None}


def evaluate(row: Dict[str, Any], scale: float) -> List[str]:
    """Return the hard failures for one measurement."""
    failures: List[str] = []
    viewport = row["layout"]["viewport"]
    counts = row["layout"]["counts"]
    gaps = row["layout"].get("gaps") or {}
    cw, ch = row["client"]
    zoom = predicted_zoom(cw, ch)
    dpr = viewport.get("dpr") or 0.0
    measured = (dpr / scale) if scale else zoom

    if abs(measured - zoom) > 0.03:
        failures.append("zoom %.3f != %.3f" % (measured, zoom))
    if abs((viewport.get("w") or 0) - cw / zoom) > 4:
        failures.append("viewport %s != %dx%d"
                        % (viewport.get("w"), round(cw / zoom), round(ch / zoom)))
    if abs((viewport.get("h") or 0) - ch / zoom) > 4:
        failures.append("viewport-h %s != %d"
                        % (viewport.get("h"), round(ch / zoom)))
    if counts.get("clipped"):
        failures.append("text clipped=%d" % counts["clipped"])
    if counts.get("edge"):
        failures.append("edge=%d" % counts["edge"])
    if counts.get("overlaps"):
        failures.append("overlaps=%d" % counts["overlaps"])
    if counts.get("zero"):
        failures.append("zero-size=%d" % counts["zero"])
    if gaps and gaps.get("min", 0) < -1.5:
        failures.append("gap min=%.1f" % gaps["min"])
    return failures


def warnings(row: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    viewport = row["layout"]["viewport"]
    if (viewport.get("scrollW") or 0) > (viewport.get("clientW") or 0) + 1:
        out.append("doc scrollW %s > %s" % (viewport.get("scrollW"),
                                            viewport.get("clientW")))
    if (viewport.get("scrollH") or 0) > (viewport.get("clientH") or 0) + 1:
        out.append("doc scrollH %s > %s" % (viewport.get("scrollH"),
                                            viewport.get("clientH")))
    screen = row["layout"].get("screen")
    if screen:
        rect = screen.get("r") or [0, 0, 0, 0]
        # A full-screen element is resized by the page's own JS, so sampling a
        # few frames after the host's zoom can still catch the previous size.
        # The per-element edge check below is the real overflow verdict; this
        # only names a screen that has not caught up yet.
        if rect[2] > (viewport.get("w") or 0) + 2:
            out.append("screen w %s > viewport %s (async full-screen resize)"
                       % (rect[2], viewport.get("w")))
        if rect[3] > (viewport.get("h") or 0) + 2:
            out.append("screen h %s > viewport %s (async full-screen resize)"
                       % (rect[3], viewport.get("h")))
        if rect[0] < -2 or rect[1] < -2:
            out.append("screen at (%s,%s)" % (rect[0], rect[1]))
    return out


def autozoom_errors() -> int:
    try:
        return LOG_PATH.read_text(encoding="utf-8", errors="replace").count(
            "AutoZoom error")
    except OSError:
        return -1


def parse_sizes(text: str) -> List[Tuple[int, int]]:
    sizes = []
    for part in text.split(","):
        part = part.strip().lower().replace(" ", "")
        if not part:
            continue
        cw, _, ch = part.partition("x")
        sizes.append((int(cw), int(ch)))
    return sizes


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sizes", default=None,
                        help="comma-separated WxH client sizes (default: matrix)")
    parser.add_argument("--rapid", type=int, default=30,
                        help="rapid-fire resizes before the final settle (0 disables)")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--json", type=Path, default=None)
    parser.add_argument("--recheck", type=Path, default=None,
                        help="re-score a stored report with the current invariants "
                             "(no live client needed)")
    parser.add_argument("--settle", type=float, default=3.0,
                        help="seconds allowed for a resize to reach the page")
    args = parser.parse_args(argv)

    if args.recheck:
        report = json.loads(args.recheck.read_text(encoding="utf-8"))
        scale = (report.get("calibration") or {}).get("scale") or 1.0
        rows = report.get("rows") or []
        failed = 0
        print("%-10s %-13s %-5s %-5s %-5s %-6s %-7s %s"
              % ("client", "viewport", "clip", "edge", "ovl", "zero", "minGap",
                 "verdict"))
        for row in rows:
            problems = evaluate(row, scale)
            warns = warnings(row)
            if problems:
                failed += 1
            viewport = (row.get("layout") or {}).get("viewport") or {}
            counts = (row.get("layout") or {}).get("counts") or {}
            gaps = (row.get("layout") or {}).get("gaps") or {}
            client = row.get("client") or [0, 0]
            print("%-10s %-13s %-5s %-5s %-5s %-6s %-7s %s"
                  % ("%dx%d" % (client[0], client[1]),
                     "%sx%s" % (viewport.get("w"), viewport.get("h")),
                     counts.get("clipped"), counts.get("edge"),
                     counts.get("overlaps"), counts.get("zero"),
                     gaps.get("min", "-"),
                     "PASS" if not problems else "FAIL: " + "; ".join(problems)))
            for warn in warns:
                print("%-10s warn: %s" % ("", warn))
        rapid = report.get("rapid")
        if rapid:
            problems = evaluate({"client": rapid.get("client"),
                                 "layout": rapid.get("layout")}, scale)
            if problems:
                failed += 1
            print("[recheck] rapid-fire: %s"
                  % ("PASS" if not problems else "FAIL: " + "; ".join(problems)))
        print("[recheck] %d/%d rows failed -> %s"
              % (failed, len(rows), "PASS" if failed == 0 else "FAIL"))
        return 0 if failed == 0 else 1

    if not bridge.reachable():
        print("[layout] the bridge is not reachable; start DofusFarm first",
              file=sys.stderr)
        return 2
    count = bridge.client_count()
    if count != 1:
        print("[layout] need exactly one open client window (found %r). "
              "A sweep that cannot name its surface proves nothing." % (count,),
              file=sys.stderr)
        return 2

    windows = webview_windows()
    if len(windows) != 1:
        print("[layout] expected one [WebView2] window, found %d" % len(windows),
              file=sys.stderr)
        return 2
    win = windows[0]
    hwnd = win["hwnd"]
    original = win["window"]
    print("[layout] target: %s hwnd=%s client=%dx%d"
          % (win["title"], hwnd, win["client"][0], win["client"][1]))

    try:
        probe = layout()
    except RuntimeError as exc:
        print("[layout] debug.layout is not available in the page: %s\n"
              "[layout] restart the host so it re-injects scripts/mobile-disguise.js"
              % exc, file=sys.stderr)
        return 2
    print("[layout] surface: %s" % ((probe.get("screen") or {}).get("c"),))

    sizes = parse_sizes(args.sizes) if args.sizes else list(DEFAULT_SIZES)
    # Calibrate the device scale factor at the size with the largest predicted
    # zoom: there dpr = deviceScale, so every other zoom reads as dpr / scale.
    ref = max(sizes, key=lambda s: predicted_zoom(*s))
    resize_client(hwnd, *ref)
    ref_cw, ref_ch = client_size(hwnd)
    ref_zoom = predicted_zoom(ref_cw, ref_ch)
    ref_layout = settle(ref_cw, ref_ch, None, args.settle,
                        expected_zoom=ref_zoom)
    ref_dpr = (ref_layout.get("viewport") or {}).get("dpr") or 1.0
    scale = ref_dpr / ref_zoom
    print("[layout] calibration: %dx%d dpr=%.3f zoom=%.2f -> scale=%.3f"
          % (ref_cw, ref_ch, ref_dpr, ref_zoom, scale))

    errors_before = autozoom_errors()
    rows: List[Dict[str, Any]] = []
    failed = 0
    seen: set = set()

    print("\n%-10s %-12s %-13s %-5s %-5s %-5s %-6s %-7s %s"
          % ("client", "zoom p/m", "viewport", "clip", "edge", "ovl", "zero",
             "minGap", "verdict"))
    for cw, ch in sizes:
        resize_client(hwnd, cw, ch)
        # Windows clamps a window to the work area, so the client size that
        # arrived can be smaller than the one requested; settle on the real one
        # instead of waiting out the deadline for a size that never comes.
        got_cw, got_ch = client_size(hwnd)
        if (got_cw, got_ch) in seen:
            # 1600x900, 1920x1080 and 3440x1440 are all the same window on a
            # 1366x768 display. Measuring it again would pad the table with
            # duplicates and make the count look better than the coverage.
            print("%-10s clamped to %dx%d (already measured)"
                  % ("%dx%d" % (cw, ch), got_cw, got_ch))
            continue
        seen.add((got_cw, got_ch))
        data = settle(got_cw, got_ch, None, args.settle,
                      expected_zoom=predicted_zoom(got_cw, got_ch), scale=scale)
        row = {"client": [got_cw, got_ch], "layout": data}
        problems = evaluate(row, scale)
        warns = warnings(row)
        rows.append({"size": [cw, ch], "client": [got_cw, got_ch],
                     "layout": data, "failures": problems, "warnings": warns})
        if problems:
            failed += 1
        zoom = predicted_zoom(got_cw, got_ch)
        measured = ((data.get("viewport") or {}).get("dpr") or 0) / scale
        viewport = data.get("viewport") or {}
        gaps = data.get("gaps") or {}
        counts = data.get("counts") or {}
        print("%-10s %.2f/%.2f    %-13s %-5s %-5s %-5s %-6s %-7s %s"
              % ("%dx%d" % (got_cw, got_ch), zoom, measured,
                 "%sx%s" % (viewport.get("w"), viewport.get("h")),
                 counts.get("clipped"), counts.get("edge"),
                 counts.get("overlaps"), counts.get("zero"),
                 gaps.get("min", "-"),
                 "PASS" if not problems else "FAIL: " + "; ".join(problems)))
        for warn in warns:
            print("%-10s warn: %s" % ("", warn))

    rapid = None
    if args.rapid > 0:
        rng = random.Random(args.seed)
        pool = [(rng.randint(360, 1900), rng.randint(240, 1200))
                for _ in range(args.rapid)]
        print("\n[layout] rapid-fire: %d resizes without settling" % len(pool))
        for cw, ch in pool:
            resize_client(hwnd, cw, ch)
        time.sleep(0.2)
        resize_client(hwnd, 1280, 720)
        got_cw, got_ch = client_size(hwnd)
        data = settle(got_cw, got_ch, None, args.settle,
                      expected_zoom=predicted_zoom(got_cw, got_ch), scale=scale)
        row = {"client": [got_cw, got_ch], "layout": data}
        problems = evaluate(row, scale)
        rapid = {"sizes": pool, "client": [got_cw, got_ch],
                 "layout": data, "failures": problems,
                 "warnings": warnings(row)}
        if problems:
            failed += 1
        print("[layout] rapid-fire settle: %s"
              % ("PASS" if not problems else "FAIL: " + "; ".join(problems)))

    errors_after = autozoom_errors()
    new_errors = (errors_after - errors_before
                  if errors_before >= 0 and errors_after >= 0 else None)
    if new_errors:
        failed += 1

    report = {
        "at": time.time(),
        "window": win["title"],
        "calibration": {"size": list(ref), "dpr": ref_dpr, "zoom": ref_zoom,
                        "scale": scale},
        "rows": rows,
        "rapid": rapid,
        "autozoom_errors": {"before": errors_before, "after": errors_after,
                            "new": new_errors},
        "verdict": "PASS" if failed == 0 else "FAIL",
    }
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("\n[layout] report: %s" % args.json)

    # Leave the window as it was found.
    left, top, ww, wh = original
    user32.SetWindowPos(hwnd, None, left, top, ww, wh,
                        SWP_NOZORDER | SWP_NOACTIVATE)

    print("\n[layout] %d/%d sizes failed, new AutoZoom errors: %s -> %s"
          % (failed, len(rows), new_errors, report["verdict"]))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
