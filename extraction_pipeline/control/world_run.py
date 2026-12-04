"""
The dashboard's side of `world update`: launch it as a child process, read
its progress, stop it. NiceGUI builds the page again for every browser tab,
so every tab gets the same instance from shared(): one update at a time.

The command is the one an agent runs (world_index/manage.py); the dashboard
only follows the files it writes — the world's process/update_state.json for
the step, and a status file for extraction's unit count.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from world_index import update as world_update
from world_index import worlds

from .queue_manager import REPO_ROOT


_shared: dict[Path, "WorldRun"] = {}


def shared(state_dir: Path) -> "WorldRun":
    return _shared.setdefault(Path(state_dir), WorldRun(state_dir))


class WorldRun:
    def __init__(self, state_dir: Path):
        self.status_path = state_dir / "world_update_status.json"
        self.stop_path = state_dir / "world_update.stop"
        self.log_path = state_dir / "world_update.log"
        self.process: subprocess.Popen | None = None
        self.name: str | None = None

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def command(self, name: str, config: Path, folders: list[str], layer: str | None,
                schemas: list[str]) -> list[str]:
        """No folders and no layer: the world's remembered note choice."""
        cmd = [sys.executable, "-m", "world_index.cli", "update", "--world", name,
               "--config", str(config), "--status-file", str(self.status_path), "--stop-file", str(self.stop_path)]
        if layer:
            cmd += ["--layer", layer]
        for folder in folders:
            cmd += ["--only", folder]
        for schema in schemas:
            cmd += ["--schema", schema]
        return cmd

    def start(self, name: str, config: Path, folders: list[str], layer: str | None, schemas: list[str]) -> None:
        if self.running:
            raise RuntimeError("an update is already running")
        self.status_path.parent.mkdir(parents=True, exist_ok=True)
        for path in (self.status_path, self.stop_path):
            path.unlink(missing_ok=True)
        self.name = name
        with open(self.log_path, "w", encoding="utf-8") as log:
            self.process = subprocess.Popen(self.command(name, config, folders, layer, schemas),
                                            cwd=REPO_ROOT, stdout=log, stderr=subprocess.STDOUT)

    def progress(self, paths: worlds.WorldPaths) -> dict:
        """{running, step, stage, fraction, done, total, summary} of the
        world's running (or last) update."""
        state = world_update.load_state(paths)
        steps = len(world_update.STEPS)
        step = state.get("step", 0) if state.get("status") == "running" else state.get("next_step", 0)
        view = {"running": state.get("status") == "running", "step": step, "stage": state.get("stage", ""),
                "fraction": 1.0 if state.get("status") == "completed" else min(step, steps) / steps,
                "done": None, "total": None, "summary": state.get("summary", {})}
        if state.get("status") == "running" and step == 0 and self.status_path.is_file():
            try:
                units = json.loads(self.status_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                units = {}
            view["done"], view["total"] = units.get("done", 0), units.get("total", 0)
            if view["total"]:
                view["fraction"] = round(view["done"] / view["total"], 2) / steps
        return view

    def stop(self, step: int) -> None:
        """Extraction ends at once — every finished unit is cached. A later
        step finishes first: the stop file is read between steps."""
        if not self.running:
            return
        if step == 0:
            self.process.terminate()
        else:
            self.stop_path.parent.mkdir(parents=True, exist_ok=True)
            self.stop_path.write_bytes(b"")

    def stop_now(self) -> None:
        """stop() at the step the update is on, whichever tab started it."""
        if not self.running:
            return
        try:
            paths, _ = world_update.world_paths(self.name)
            step = self.progress(paths)["step"]
        except ValueError:  # the world was removed meanwhile: just end it
            step = 0
        self.stop(step)

    def finish(self) -> tuple[int, str]:
        """(exit code, last line of output) once the process has ended."""
        code = self.process.returncode if self.process else 0
        lines = self.log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines() \
            if self.log_path.is_file() else []
        self.process = None
        self.stop_path.unlink(missing_ok=True)
        return code, (lines[-1].removeprefix("error: ") if lines else "")
