# SPDX-License-Identifier: Apache-2.0
"""WebSocket server entrypoint for Physical-Engineering's Last Exam."""
from __future__ import annotations
from pathlib import Path
from typing import Any
import yaml, harness, taskbridge

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "submission.yaml"

def load_submission_config(path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    """Load and validate submission.yaml configuration."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected mapping in {path}, got {type(data).__name__}")
    return data

def healthcheck() -> dict[str, str]:
    """Return service readiness metadata."""
    cfg = load_submission_config()
    return {"status": "ok", "name": str(cfg.get("name", "")), "model_api": str(cfg.get("model_api", ""))}

if __name__ == "__main__":
    taskbridge.run(harness.solve)
