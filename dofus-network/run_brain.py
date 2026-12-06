"""Entry point for the desktop's loopback observation service and local CPU model.

Use ``--preview FILE`` for ranked predictions or ``--replay FILE`` to evaluate
a saved snapshot batch locally. The Windows embedded interpreter needs this
script to put its package directory on ``sys.path`` before loading the agent.
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

# Before ANY import that prints: the host starts this process with a redirected
# stdout and then may exit while the daemon keeps running. After that the pipe is
# closed and every write raises OSError(EINVAL), which used to abort a start
# inside `_base_policy`'s startup print. Measured 2026-11-13 -- see
# agent/console_guard.py for the traceback and the symptom it produced.
from agent.console_guard import install as _install_console_guard  # noqa: E402

_install_console_guard()

# A local preview reads the saved snapshot and exits before initializing any
# service, session token, recorder, or game integration.
if __name__ == "__main__" and sys.argv[1:2] == ["--audit"]:
    from agent.policy_replay import main as audit_main
    raise SystemExit(audit_main(sys.argv[2:]))

if __name__ == "__main__" and any(opt in sys.argv[1:] for opt in ("--preview", "--preview-example")):
    from agent.local_policy import main as preview_main
    raise SystemExit(preview_main(sys.argv[1:]))
if __name__ == "__main__" and "--replay" in sys.argv[1:]:
    from agent.brain_daemon import replay_main
    raise SystemExit(replay_main(sys.argv[1:]))

# Mint this session's run token before anything is spawned, so every child inherits it and the
# network pipeline can tell this run's helpers from a leftover that outlived its parent
# (net/orchestrator.py; the 2026-11-04 incident was a 50-minute-old brain answering :8891).
# Optional on purpose: the Kaggle toolkit mirrors this file into a directory without `net/`, and a
# missing pipeline must degrade to "no token", not to a brain that cannot start at all.
try:
    from net.orchestrator import run_token as _run_token  # noqa: E402
    RUN_TOKEN = _run_token()
except Exception as _exc:                                  # noqa: BLE001 - pipeline absent
    RUN_TOKEN = ""
    print("[run_brain] no net.orchestrator, running without a session token: %s" % _exc)

from agent.serve import main  # noqa: E402

if __name__ == "__main__":
    from agent.community import start_model_check

    if not any(flag in sys.argv[1:] for flag in ("-h", "--help", "--observations-only")):
        start_model_check()
    argv = list(sys.argv[1:])
    if "--brain" not in argv:
        argv.append("--brain")
    raise SystemExit(main(argv))
