"""Run folders and JSON output, shared by the encoder and LLM baselines (no torch)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path


def new_run_dir(output_dir: Path, task: str) -> Path:
    run_dir = Path(output_dir) / task / datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=False)
    return run_dir


def recorded_path(path) -> str:
    """``path`` as a run records it: relative to the working directory when inside it, so
    that runs started from the repository root name their files from there."""
    path = Path(path)
    try:
        return str(path.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(path)


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
