# Linux host checks

Run the managed checks without a display:

```sh
dotnet run --project desktop/tests/LinuxHostTests/LinuxHostTests.csproj -c Release
```

These exercise the production launch URL builder, backend focus/script routing,
and UI queue using the real Majorsilence headless backend. The timer must deliver
work on its owner thread, including a drain requested by a worker.
They also call the actual Linux entrypoint with unsupported headless instance
launches and incomplete `--launch` arguments. Those requests must return an
actionable error before dependency checks, servers or windows start.

Run the native GTK/WebKit smoke test inside an X11 session with a window manager:

```sh
dotnet run --project desktop/tests/LinuxHostTests/LinuxHostTests.csproj -c Release -- --native
```

For CI, start Xvfb and Openbox before running the second command. Runtime packages
include `libgtk-3-0`, `libwebkit2gtk-4.1-0`, `libnotify4`, `xvfb`, `xauth`, `openbox`, and `xdotool`
(some distributions use the `t64` suffix for GTK). A display without a window
manager is insufficient to verify native focus events.

The native test runs a small Majorsilence/Avalonia test form and serves a local
HTML fixture with an eval/reply bridge for the GTK clients. It checks the actual
launcher GUI timer and GTK loop together, without constructing `MainForm`.
It loads no game client, account, CDN, model or external asset. It checks that
two windows are created on one GTK thread, the second stays ready, real focus
events follow activation, an X11 mouse drag reaches the shipped Linux input
adapter and actual vendor input module with balanced events and valid coordinates,
the second continues evaluating after the first
closes, pending evaluations finish on close, a new window opens after both
close, and the host shuts down within its deadline. This X11 test does not
establish a particular Wayland compositor's activation behavior.
