"""Build the optional native line_points extension for THIS interpreter.

The Python reference in combat.battle_solver is complete on its own, so a
missing compiler is not an error: this script prints why it skipped and exits
0. That keeps compile.sh / compile.bat working on a stock Windows machine with
no MSVC Build Tools installed.

    python tools/build_native.py

The output is named with sysconfig's EXT_SUFFIX, so two interpreters on the
same machine cannot silently share an incompatible .so / .pyd.
"""

import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "combat" / "_line_points_native.c"
NAME = "_line_points_native"
SUFFIX = sysconfig.get_config_var("EXT_SUFFIX") or (".pyd" if os.name == "nt" else ".so")
OUTPUT = ROOT / "combat" / (NAME + SUFFIX)


def run(command):
    """Compile, showing the compiler's output only if it fails."""
    try:
        proc = subprocess.run(command, cwd=str(ROOT), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True,
                              errors="replace", timeout=180)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print("[native] compiler could not run: %s" % exc)
        return False
    if proc.returncode == 0:
        return True
    print("[native] compiler failed (exit %d):" % proc.returncode)
    print("\n".join(proc.stdout.splitlines()[-12:]))
    return False


def build_posix():
    include = sysconfig.get_paths().get("include", "")
    if not include or not Path(include).is_dir():
        print("[native] Python headers not found at %s -- install python3-dev"
              % (include or "<none>"))
        return False
    candidates = [os.environ.get("CC"), "cc", "gcc", "clang"]
    for compiler in candidates:
        if not compiler or not shutil.which(compiler):
            continue
        print("[native] building with %s" % compiler)
        return run([compiler, "-O3", "-shared", "-fPIC",
                    "-I" + include, str(SRC), "-o", str(OUTPUT), "-lm"])
    print("[native] no C compiler found (tried cc, gcc, clang)")
    return False


def build_windows():
    include = sysconfig.get_paths().get("include", "")
    cl = shutil.which("cl") or os.environ.get("CL")
    if not cl or not include or not Path(include).is_dir():
        print("[native] MSVC cl.exe or Python headers are unavailable -- "
              "the Python fallback will be used")
        return False
    command = [cl, "/nologo", "/LD", "/O2", "/I" + include,
               str(SRC), "/Fe:" + str(OUTPUT)]
    libdir = sysconfig.get_config_var("LIBDIR") or ""
    pylib = "python%d%d.lib" % sys.version_info[:2]
    if libdir and (Path(libdir) / pylib).is_file():
        command += ["/link", "/LIBPATH:" + libdir, str(Path(libdir) / pylib)]
    print("[native] building with MSVC")
    return run(command)


def main():
    if not SRC.is_file():
        print("[native] source %s is missing" % SRC)
        return 0                      # optional component: never break a build
    ok = build_windows() if os.name == "nt" else build_posix()
    if not ok:
        print("[native] skipped; combat.battle_solver uses its Python reference")
        return 0
    if not OUTPUT.is_file() or OUTPUT.stat().st_size == 0:
        print("[native] compiler reported success but produced no module")
        return 0
    print("[native] built %s (%d bytes)" % (OUTPUT.name, OUTPUT.stat().st_size))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
