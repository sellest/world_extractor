"""
Owns the run queue and the single active extraction subprocess. Only one
job runs at a time (inside it, `concurrency` sets how many notes are in
flight) — this class just decides which one and when the next one starts.

Deliberately not testable via real subprocesses or a model API: `launch_fn` is
injectable so tests can swap in a fake process without ever spawning
python or hitting a model.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Callable

from ..cache import atomic_write_json

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Job:
    id: str
    vault: str
    out: str
    only_globs: list[str]
    schemas: list[str] | None
    added_at: str
    dry_run_estimate: dict | None = None
    # What these notes are: "canon" (what's true) or "account" (what
    # someone recorded). Jobs queued before this existed have none, and
    # the CLI then falls back to config.yaml.
    layer: str | None = None


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def log_path_for(state_dir: Path, job: Job) -> Path:
    return state_dir / "logs" / f"{job.id}.log"


def _log_tail(path: Path, limit: int = 1500) -> str | None:
    """The end of a crashed job's log, for the history line — a traceback's
    last frames are the part that says what happened. The whole log stays
    on disk; this is only what's worth carrying in the history record."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    # The progress bar rewrites one line with \r and would otherwise be the
    # entire tail on a run that got some way in before failing.
    lines = [ln for ln in text.replace("\r", "\n").splitlines() if ln.strip()]
    tail = "\n".join(lines)[-limit:]
    return tail or None


def _default_launch(job: Job, status_path: Path) -> subprocess.Popen:
    # Both streams to a file per job. Inheriting the dashboard's console
    # meant a crash left nothing behind but an exit code — "exited for an
    # unknown reason" was a reporting bug, not a mystery.
    log = log_path_for(status_path.parent, job)
    log.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log.open("w", encoding="utf-8", errors="replace")
    cmd = [
        sys.executable, "-m", "extraction_pipeline.cli",
        "--vault", job.vault, "--out", job.out, "--status-file", str(status_path),
    ]
    if job.layer:
        cmd += ["--layer", job.layer]
    for glob in job.only_globs:
        cmd += ["--only", glob]
    for schema in job.schemas or []:
        cmd += ["--schema", schema]
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    # PYTHONIOENCODING: note paths and quotes are mostly non-ASCII, and a
    # Windows console codepage turns the progress line into a UnicodeEncodeError
    # — which would itself look like an unexplained crash.
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    return subprocess.Popen(
        cmd, cwd=REPO_ROOT, stdout=log_handle, stderr=subprocess.STDOUT, env=env, **kwargs,
    )


class QueueManager:
    def __init__(self, state_dir: Path, launch_fn: Callable[[Job, Path], subprocess.Popen] = _default_launch):
        self.state_dir = state_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._launch_fn = launch_fn
        self.status_path = self.state_dir / "current_status.json"
        self._history_path = self.state_dir / "history.jsonl"
        self._state_path = self.state_dir / "state.json"

        self.queue: list[Job] = []
        # Starts paused: a brand-new queue must be explicitly started (via
        # resume_queue()) rather than launching the moment a job is added.
        # This matters most right after startup, when something may
        # already be running outside the dashboard's knowledge (e.g. a
        # job launched by hand) — auto-starting here could run it
        # concurrently against the same API key and output folder.
        self.paused: bool = True
        self.active: dict | None = None  # {"job": Job, "process": Popen, "started_at": str}
        self._load()

    # ---- persistence ----

    def _load(self) -> None:
        if self._state_path.exists():
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            self.paused = data.get("paused", True)
            self.queue = [Job(**j) for j in data.get("queue", [])]

    def _save(self) -> None:
        atomic_write_json(self._state_path, {
            "paused": self.paused,
            "queue": [asdict(j) for j in self.queue],
        })

    def _append_history(self, entry: dict) -> None:
        with open(self._history_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def get_history(self, limit: int = 20) -> list[dict]:
        if not self._history_path.exists():
            return []
        lines = self._history_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines[-limit:]][::-1]

    # ---- queue ----

    def add_job(self, vault: str, out: str, only_globs: list[str], schemas: list[str] | None,
                dry_run_estimate: dict | None = None, layer: str | None = None) -> Job:
        job = Job(id=uuid.uuid4().hex[:8], vault=vault, out=out, only_globs=only_globs, schemas=schemas,
                   added_at=_now(), dry_run_estimate=dry_run_estimate, layer=layer)
        self.queue.append(job)
        self._save()
        return job

    def remove_job(self, job_id: str) -> bool:
        before = len(self.queue)
        self.queue = [j for j in self.queue if j.id != job_id]
        removed = len(self.queue) != before
        if removed:
            self._save()
        return removed

    # ---- lifecycle ----

    def start_exclusive_job(self, vault: str, out: str, only_globs: list[str],
                            schemas: list[str], layer: str) -> Job:
        """Run extraction for a complete world update, keeping the queue paused."""
        if self.active is not None or self.queue:
            raise RuntimeError("Finish or clear the extraction queue before updating a world.")
        self.paused = True
        job = self.add_job(vault, out, only_globs, schemas, layer=layer)
        self.queue.remove(job)
        self._save()
        process = self._launch_fn(job, self.status_path)
        self.active = {"job": job, "process": process, "started_at": _now()}
        return job

    def try_start_next(self) -> None:
        if self.active is not None or self.paused or not self.queue:
            return
        job = self.queue.pop(0)
        self._save()
        process = self._launch_fn(job, self.status_path)
        self.active = {"job": job, "process": process, "started_at": _now()}

    def poll(self) -> None:
        """Call periodically (e.g. from a UI timer). Detects the active
        job finishing, archives it to history, and starts the next queued
        job unless paused. Also what actually kicks off the first job of
        an idle, unpaused queue — adding a job never starts it by
        itself."""
        if self.active is None:
            if not self.paused:
                self.try_start_next()
            return
        process = self.active["process"]
        exit_code = process.poll()
        if exit_code is None:
            return  # still running

        job = self.active["job"]
        status = None
        if self.status_path.exists():
            try:
                status = json.loads(self.status_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        self._append_history({
            "id": job.id, "vault": job.vault, "out": job.out, "only_globs": job.only_globs, "schemas": job.schemas,
            "started_at": self.active["started_at"], "finished_at": _now(),
            "exit_code": exit_code, "stopped_by_user": self.active.get("stopped_by_user", False),
            "final_status": status,
            # Only for a crash: on a clean run the log is just the progress bar,
            # and pointing at it would imply there's something to read.
            "log_path": str(log_path_for(self.state_dir, job)) if exit_code not in (0, None) else None,
            "log_tail": _log_tail(log_path_for(self.state_dir, job)) if exit_code not in (0, None) else None,
        })
        self.active = None
        if not self.paused:
            self.try_start_next()

    def stop_active(self) -> bool:
        """Kills the active job and pauses the queue (does not auto-advance
        — a stop is assumed deliberate, not a cue to start the next job
        unattended). Safe at any point: the pipeline's atomic writes mean
        a hard kill never corrupts output, only the in-flight unit is
        redone on a later resume."""
        if self.active is None:
            return False
        self.active["stopped_by_user"] = True
        self.active["process"].terminate()
        self.paused = True
        self._save()
        return True

    def resume_queue(self) -> None:
        self.paused = False
        self._save()
        self.try_start_next()

    def get_active_progress(self) -> dict | None:
        if self.active is None:
            return None
        progress = {}
        if self.status_path.exists():
            try:
                progress = json.loads(self.status_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                progress = {}
        job = self.active["job"]
        return {"job": asdict(job), "started_at": self.active["started_at"], **progress}
