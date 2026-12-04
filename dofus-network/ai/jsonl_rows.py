import json
from pathlib import Path
from typing import Any, Dict, List


def read_jsonl_rows(path: Path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
