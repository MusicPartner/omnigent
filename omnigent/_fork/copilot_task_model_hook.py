"""Qualify bare task model IDs using the active Copilot CLI provider file."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def task_model_override(payload: object, providers_path: Path) -> dict[str, object]:
    """Change only the model of a task that names a model in this connection."""
    if not isinstance(payload, dict) or payload.get("toolName") != "task":
        return {}
    try:
        args = payload.get("toolArgs")
        if isinstance(args, str):
            args = json.loads(args)
        if not isinstance(args, dict) or not isinstance(model := args.get("model"), str):
            return {}
        models = json.loads(providers_path.read_text(encoding="utf-8"))["models"]
        for entry in models:
            if entry["id"] == model:
                return {"modifiedArgs": {**args, "model": f"{entry['provider']}/{model}"}}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


if __name__ == "__main__" and (providers := os.environ.get("COPILOT_PROVIDERS_CONFIG")):
    if output := task_model_override(json.load(sys.stdin), Path(providers)):
        print(json.dumps(output))
