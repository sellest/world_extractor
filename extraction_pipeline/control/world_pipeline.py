"""Saved checkpoints for the dashboard's complete world workflow."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

from extraction_pipeline.cache import atomic_write_json


class PipelineStopped(Exception):
    pass


def source_signature(vault: Path, folders: list[str], options: dict) -> str:
    """Changed notes or options invalidate a partially completed extraction."""
    files = []
    for path in sorted(vault.rglob("*.md")):
        relative = path.relative_to(vault)
        if folders and not any(relative.is_relative_to(Path(folder)) for folder in folders):
            continue
        stat = path.stat()
        files.append((relative.as_posix(), stat.st_size, stat.st_mtime_ns))
    payload = json.dumps([files, options], sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


class WorldPipeline:
    def __init__(self, state_path: Path):
        self.state_path = state_path
        self.records = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}

    def get(self, key: str) -> dict:
        return self.records.get(key, {})

    def _save(self):
        atomic_write_json(self.state_path, self.records)

    def invalidate(self, key: str):
        """Advanced operations can change files a saved checkpoint depends on."""
        record = self.get(key)
        if record.get("status") in ("running", "failed", "stopped"):
            self.records[key] = {"status": "idle", "next_step": 0, "summary": {},
                                 "last_completed": record.get("last_completed")}
            self._save()

    async def execute(self, key: str, signature: str, steps: list, *, on_stage, stopped):
        previous = self.get(key)
        if previous.get("signature") == signature and previous.get("status") != "completed":
            record = previous
        else:
            record = {"signature": signature, "next_step": 0, "summary": {},
                      "last_completed": previous.get("last_completed")}
        self.records[key] = record
        try:
            for index in range(record["next_step"], len(steps)):
                if stopped():
                    raise PipelineStopped("Stopped. Resume when you're ready.")
                label, function = steps[index]
                record.update(status="running", stage=label, error=None)
                self._save()
                on_stage(index, len(steps), label, record["summary"])
                summary = await function()
                record["summary"][label] = summary
                record["next_step"] = index + 1
                self._save()
            record.update(status="completed", error=None,
                          last_completed=datetime.now().isoformat(timespec="seconds"))
            self._save()
            return record
        except Exception as error:
            record.update(status="stopped" if isinstance(error, PipelineStopped) else "failed", error=str(error))
            self._save()
            raise
