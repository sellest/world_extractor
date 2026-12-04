"""
R5 — caching and resumability. The output file for a (note, schema,
chunk) doubles as its own cache record: before calling the model we check
whether a valid result already exists for the current cache key.
"""
from __future__ import annotations

import datetime
import json
import os
import tempfile
import time
from pathlib import Path


def _json_default(obj):
    """YAML frontmatter can contain dates (`date: 2025-01-01` parses to a
    real date/datetime object) which json.dump can't serialize on its own.
    Stored verbatim (R2.3) means as an ISO string, not silently dropped."""
    if isinstance(obj, (datetime.date, datetime.datetime)):
        return obj.isoformat()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def compute_cache_key(note_sha256: str, schema_name: str, prompt_version: str, model: str,
                      chunk_index: int, chunk_budget_chars: int | None = None,
                      layer: str | None = None) -> str:
    """Everything that decides what a unit's answer should be.

    chunk_budget_chars is in here because chunk_index alone is not a
    location: halve the budget and "chunk 0" covers different text, so
    reusing the stored answer would mix facts from two different splits of
    the same note. Output written before the field existed keys as None and
    therefore never matches a real budget — it re-extracts, which is right,
    because there is no way to tell what it was cut at. The source layer
    also belongs in the key: identical text extracted as account must not
    reuse a canon envelope."""
    key = f"{note_sha256}:{schema_name}:{prompt_version}:{model}:{chunk_index}:{chunk_budget_chars}"
    return f"{key}:{layer}" if layer is not None else key


def output_path_for(output_root: Path, schema_name: str, note_path: str, chunk_index: int) -> Path:
    stem = note_path[:-3] if note_path.endswith(".md") else note_path
    return output_root / schema_name / f"{stem}.chunk-{chunk_index}.json"


def existing_cache_key(path: Path) -> str | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    try:
        return compute_cache_key(
            data["note_sha256"], data["schema"], data["prompt_version"], data["model"],
            data["chunk_index"], data.get("chunk_budget_chars"), data.get("layer"),
        )
    except KeyError:
        return None


def is_cached(path: Path, expected_key: str) -> bool:
    return existing_cache_key(path) == expected_key


def build_cache_index(output_root: Path, schema_name: str) -> dict[str, Path]:
    """Maps every existing output file under output_root/schema_name to
    its own cache key, so a note that was moved or renamed in the vault
    (same content, same note.sha256, different note_path) can be matched
    by content instead of triggering a re-run through the model. Built
    once per run, not per job — it requires reading every existing output
    file for the schema."""
    index: dict[str, Path] = {}
    schema_dir = output_root / schema_name
    if not schema_dir.is_dir():
        return index
    for path in schema_dir.rglob("*.json"):
        key = existing_cache_key(path)
        if key is not None:
            index.setdefault(key, path)
    return index


# Windows refuses os.replace onto a file another process has open, even for
# reading — Python opens without FILE_SHARE_DELETE — so a dashboard polling
# the status file, or a virus scanner touching a freshly written one, makes
# the rename fail with ERROR_ACCESS_DENIED. It clears in milliseconds.
_REPLACE_ATTEMPTS = 6


def _replace_with_retry(tmp_name: str, path: Path) -> None:
    delay = 0.05
    for attempt in range(1, _REPLACE_ATTEMPTS + 1):
        try:
            os.replace(tmp_name, path)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS:
                raise
            time.sleep(delay)
            delay *= 2


def atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False, default=_json_default)
        _replace_with_retry(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise
