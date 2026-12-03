# Linux client validation — 2026-12-03

These results cover the Linux host and controlled page fixtures. They do not
establish a successful live game session. Assess the full regression gate and
the final integrated branch using the CI run for the commit under review.

## Verified native CI checkpoint

[Linux client run 47188433324](https://github.com/daniboy879-star/dofus-emu/actions/runs/47188433324)
completed successfully on 3 December 2026 for commit
`daca30efb53021c56a03427c97e714d80dff3c1c`. The job used Ubuntu 26.04,
.NET 10, GTK, WebKitGTK, Xvfb and Openbox.

| Check | Observed result |
| --- | --- |
| Compatibility script parsing | Both shipped copies parsed successfully |
| Startup process deadline | Concurrent stdout/stderr capture passed; a child keeping its pipes open was terminated within the deadline |
| Linux bootstrap, input and map resilience | All 23 Node execution tests passed |
| Managed host routing and UI work | Targeted focus/scripts, per-instance relay configuration, GUI timer and worker-to-owner-thread dispatch passed |
| Native window behavior | Two GTK windows shared one owner thread; real activation events and an X11 mouse drag reached the shipped input adapter and vendor input module |
| Native lifecycle | Closing the first window preserved the second; pending evaluations completed on close; reopening and shutdown passed |
| Linux publication | The actual desktop project published as a self-contained `linux-x64` application |

The native mouse trace recorded one start, one end and valid increasing drag
coordinates. XTest input passed through X11, GTK and WebKit; a synthetic DOM
event did not replace that native input path. The fixture served local HTML and
the production input modules without contacting accounts, the game or its CDN.

The integrated branch adds command-line validation after this checkpoint:
`--headless --launch` and `--no-window --launch` now return exit code 2 before
starting services. The managed test invokes the actual entrypoint and checks
that rejection. The final branch's CI run must verify this later change; the
checkpoint above is evidence for the earlier code, not for that additional test.

## Reproducing focused checks

From the repository root:

```bash
node --test tools/test_linux_client_boot.js tools/test_linux_input.js tools/test_map_loading_resilience.js
node tools/test_page_assets.js
node tools/apply-map-resilience.js --check
dotnet run --project desktop/tests/StartupProcessTests/StartupProcessTests.csproj -c Release
dotnet run --project desktop/tests/LinuxHostTests/LinuxHostTests.csproj -c Release
```

For the native two-window test, follow
[Linux host checks](../../desktop/tests/LinuxHostTests/README.md) and run with
`--native` under X11 with a window manager. The required CI commands and native
packages are in [linux-client.yml](../../.github/workflows/linux-client.yml).

The local integrated-tree Node run passed the same 23 tests on 3 December 2026.
The tests exercise actual HTTP bootstrap responses, per-instance relay settings,
update fallback, vendor mouse/touch handling, map-loader timeouts, late and
duplicate callbacks, malformed map data and superseding transitions. Both client
bundles carry the exact map-resilience rules exercised by those tests.

## Runtime changes

Linux pages receive their validated relay port before the CDN shim runs. An
explicit invalid or disabled instance port does not inherit another instance's
relay. The shim can initialize when configuration is supplied later. The
compatibility shim parses again, and Linux uses the existing local update
endpoint when native update handling is unavailable.

Mouse-only Linux pages retain the vendor mouse path. On WebKit touch surfaces,
the adapter translates primary mouse gestures to balanced touch events while
preserving genuine touch and suppressing duplicate compatibility mouse events.
The existing Windows host input path is preserved.

Quick Focus and the running-instance status control activate the selected
native window. Targeted and broadcast script calls reach the corresponding
windows. One GTK owner thread handles native creation, activation, evaluation
and closure. The launcher GUI dispatches queued work on its own UI thread.

Ordinary `dofus-rig --launch <instance>` uses the same configured launch path as
the GUI. Headless mode is bridge-and-server only: omit `--launch` when using
`--headless` or `--no-window`. Combining them produces an explicit error instead
of opening an unconfigured client. If the GUI fails during a requested launch,
the host exits with an error rather than bypassing its normal relay and account
configuration.

## Remaining live acceptance

- Verify normal clicks, drag/cancel, focus switching and map transitions in the
  installed host with an actual game session and AI initially off.
- Verify the real failed CDN URL and its response through the per-instance Go
  relay. The in-process proxy fallback does not provide the CDN asset endpoint;
  stylesheet background URLs still use their direct URLs.
- Verify physical touchscreen input and the intended Wayland compositor if
  either is used. The native smoke test establishes the X11 path.
- Verify full Windows install, upgrade and uninstall using actual release
  payloads. The Windows publication check uses a small installer ZIP fixture.

Record the operating system, session type, launch command, client revision and
one failing request or event trace if a symptom remains. Missing offline combat
map fixtures are a separate test-input issue and do not diagnose a live CDN
failure. The source page stamp is `2026-12-03a`; no live-session success on that
stamp is claimed here.
