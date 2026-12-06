"""Desktop entry point for the community CLI, including isolated Windows Python."""
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from agent.community import main

    raise SystemExit(main())
