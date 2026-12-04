"""
Updating a world: the whole pipeline in one call, without the dashboard.

Five steps — extract notes, merge each note's chunks, group name variants,
combine entities, build world.db. `world update` runs them from the command
line, and the dashboard's "Update world" button runs that same command, so an
agent and a person get exactly the same result.

A run can stop part-way (an error, a stop request, a closed window) and the
next run resumes at the first unfinished step, as long as the notes and the
options are unchanged. Extraction resumes on its own anyway: every finished
unit is cached. The checkpoint lives with the world, in
process/update_state.json, so the CLI and the dashboard share it.

Which notes are read, and as which layer, comes from the world's remembered
selection (notes_selection.py): one extraction run per layer, and notes left
out of the selection leave the build. `folders` and `layer` instead run one
scoped extraction, as before, keeping what other runs extracted.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Callable

from extraction_pipeline import combine_entities, entity_types, merge
from extraction_pipeline import group_names
from extraction_pipeline.cache import atomic_write_json
from extraction_pipeline.manifest import retain_notes
from extraction_pipeline.config import Settings
from extraction_pipeline.layers import CANON
from extraction_pipeline.providers import make_client
from extraction_pipeline.runner import plan, run

from . import notes_selection, worlds
from .build import build_to

STATE_NAME = "update_state.json"
STEPS = ("Extract notes", "Merge notes", "Group names", "Combine entities", "Build database")


class UpdateStopped(Exception):
    pass


def state_path(paths: worlds.WorldPaths) -> Path:
    return paths.process / STATE_NAME


def load_state(paths: worlds.WorldPaths) -> dict:
    path = state_path(paths)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def invalidate(paths: worlds.WorldPaths) -> None:
    """Running a single step by hand can change files a saved checkpoint
    depends on, so the next update starts over (keeping when the last one
    finished)."""
    state = load_state(paths)
    if state.get("status") in ("running", "failed", "stopped"):
        atomic_write_json(state_path(paths), {"status": "idle", "next_step": 0, "summary": {},
                                              "last_completed": state.get("last_completed")})


def source_signature(vault: Path, folders: list[str], options: dict) -> str:
    """Changed notes or options invalidate a partially completed update."""
    files = []
    for path in sorted(vault.rglob("*.md")):
        relative = path.relative_to(vault)
        if folders and not any(relative.is_relative_to(Path(folder)) for folder in folders):
            continue
        stat = path.stat()
        files.append((relative.as_posix(), stat.st_size, stat.st_mtime_ns))
    payload = json.dumps([files, options], sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def world_paths(name: str) -> tuple[worlds.WorldPaths, list[tuple[Path, str]]]:
    """A registered world's folders and the result/ folders it builds from."""
    entry = worlds.load_registry().get(name)
    if entry is None:
        raise ValueError(f"unknown world {name!r}; registered: {', '.join(sorted(worlds.load_registry())) or 'none'}")
    paths = worlds.entry_paths(entry)
    if paths is None:
        raise ValueError(f"world {name!r} has only a database path; give it a notes folder and an output "
                         "folder first (world create)")
    return paths, worlds.entry_sources(entry)


def _settings(base: Settings, paths: worlds.WorldPaths, layer: str) -> Settings:
    return base.model_copy(update={"vault_path": paths.vault, "output_path": paths.out, "layer": layer})


def _globs(folders: list[str]) -> list[str]:
    return [f"{folder.rstrip('/')}/*" for folder in folders] or ["*"]


def literal_glob(note: str) -> str:
    """A glob matching exactly this note, whatever characters its name has."""
    return "".join(f"[{ch}]" if ch in "*?[" else ch for ch in note)


def _runs(base: Settings, paths: worlds.WorldPaths, folders: list[str] | None,
          layer: str | None) -> list[tuple[Settings, list[str]]] | None:
    """(settings, notes) per extraction run. None for a scoped run (folders
    or layer given); otherwise one run per layer of the remembered selection,
    with exclude_dirs lifted because the selection already decided."""
    if folders or layer:
        return None
    selection, notes = notes_selection.current(paths, base.exclude_dirs)
    groups = notes_selection.by_layer(selection, notes, base.exclude_dirs)
    if not groups:
        raise ValueError("no notes are selected for this world; choose some first (world notes --include)")
    open_settings = _settings(base, paths, CANON).model_copy(update={"exclude_dirs": []})
    return [(open_settings.model_copy(update={"layer": group}), group_notes) for group, group_notes in groups.items()]


def estimate(name: str, base: Settings, *, folders: list[str] | None = None, layer: str | None = None,
             schemas: list[str] | None = None) -> dict:
    """What `update` would extract, without calling any model."""
    paths, _ = world_paths(name)
    runs = _runs(base, paths, folders, layer)
    if runs is None:
        return plan(_settings(base, paths, layer or CANON), schemas, _globs(folders or []))
    total: dict = {}
    for settings, notes in runs:
        for key, value in plan(settings, schemas, [literal_glob(n) for n in notes]).items():
            total[key] = total.get(key, 0) + value if isinstance(value, int) else value
    return total


def update(
    name: str, base: Settings, *, folders: list[str] | None = None, layer: str | None = None,
    schemas: list[str] | None = None, status_path: Path | None = None, stop_path: Path | None = None,
    on_step: Callable[[int, str], None] | None = None, client=None,
) -> dict:
    """Runs every step still to do and returns the saved state.

    `status_path` receives the extraction's live progress (the same file
    `extraction_pipeline.cli --status-file` writes). A file at `stop_path`
    asks the run to stop before its next step. `client` replaces the
    configured model client, for tests."""
    paths, sources = world_paths(name)
    folders = list(folders or [])
    runs = _runs(base, paths, folders, layer)
    settings = _settings(base, paths, layer or CANON)
    registry = entity_types.for_output(paths.out)
    schemas = list(schemas or registry.schemas)
    prompts = {p.name: p.read_text(encoding="utf-8") for p in settings.prompts_dir.glob("*.md")}
    signature = source_signature(paths.vault, folders, {
        "settings": settings.model_dump(mode="json"), "folders": folders, "layer": layer, "schemas": schemas,
        "runs": [(s.layer, notes) for s, notes in runs or []],
        "prompts": prompts, "sources": [(str(p), l) for p, l in sources],
    })

    def extract() -> str:
        units = []
        for run_settings, globs in ([(s, [literal_glob(n) for n in notes]) for s, notes in runs] if runs is not None
                                    else [(settings, _globs(folders))]):
            units += run(run_settings, client or make_client(run_settings), schemas=schemas, only_glob=globs,
                         status_path=status_path).units
        dropped = 0
        if runs is not None:
            dropped = retain_notes(paths.process, {n for _, notes in runs for n in notes})
        reused = sum(1 for u in units if u.skipped_cached)
        quarantined = sum(1 for u in units if u.quarantined)
        text = f"{len(units) - reused} units extracted, {reused} reused"
        return (text + (f", {quarantined} quarantined" if quarantined else "")
                + (f", {dropped} notes left out" if dropped else ""))

    def merge_step() -> str:
        return f"{len(merge.merge_all(paths.process, schemas))} note/type groups"

    def group() -> str:
        report = group_names.ensure_frontier_groups(paths.merged, paths.name_groups, settings,
                                                    registry.reference_fields())
        action = "reused" if report.get("reused") else "saved"
        return f"{action} {len(report['groups'])} name groups"

    def combine() -> str:
        return f"{len(combine_entities.combine_all(paths.merged, paths.name_groups, paths.result))} files"

    def build() -> str:
        missing = [str(p) for p, _ in sources if not p.is_dir()]
        if missing:
            raise RuntimeError("missing result folders: " + ", ".join(missing))
        report = build_to(sources, paths.db)
        orphaned = sum(1 for c in report["corrections"] if c["status"] == "orphaned")
        return (f"{report['row_counts']['entities']} entities, {report['row_counts']['facts']} facts"
                + (f"; {orphaned} corrections no longer match" if orphaned else ""))

    functions = (extract, merge_step, group, combine, build)
    previous = load_state(paths)
    if previous.get("signature") == signature and previous.get("status") != "completed":
        state = previous
    else:
        state = {"signature": signature, "next_step": 0, "summary": {},
                 "last_completed": previous.get("last_completed")}

    def save() -> None:
        atomic_write_json(state_path(paths), state)

    try:
        for index in range(state["next_step"], len(STEPS)):
            if stop_path is not None and stop_path.exists():
                raise UpdateStopped("stopped; run update again to continue")
            state.update(status="running", step=index, stage=STEPS[index], error=None)
            save()
            if on_step:
                on_step(index, STEPS[index])
            state["summary"][STEPS[index]] = functions[index]()
            state["next_step"] = index + 1
            save()
        state.update(status="completed", error=None, last_completed=datetime.now().isoformat(timespec="seconds"))
        save()
        return state
    except BaseException as error:
        state.update(status="stopped" if isinstance(error, (UpdateStopped, KeyboardInterrupt)) else "failed",
                     error=str(error))
        save()
        raise
