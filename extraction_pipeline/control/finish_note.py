"""
Build Database — orchestration glue for the tab that picks up after
extraction: merge -> alias review -> alias check -> combine -> rebuild
world.db. UI-free so it's testable without a NiceGUI event loop.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Callable

from .queue_manager import REPO_ROOT


def build_world_db(
    sources: list[tuple[Path, str]],
    db_path: Path,
    run_fn: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> subprocess.CompletedProcess:
    """Rebuilds world.db from scratch from every (result/ folder, layer)
    pair given. world.db is fully disposable and rebuilt every time — a
    folder left out is simply absent from the new database, so callers
    pass every source that's still current.

    `run_fn` is injectable so tests capture argv without spawning python
    (same pattern as QueueManager's launch_fn)."""
    if not sources:
        raise ValueError("at least one result/ folder is required")
    cmd = [sys.executable, "-m", "world_index.build"]
    for result_dir, layer in sources:
        cmd += ["--result", f"{result_dir}={layer}"]
    cmd += ["--out", str(db_path)]
    return run_fn(cmd, cwd=REPO_ROOT, capture_output=True, text=True)
