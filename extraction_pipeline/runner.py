"""
Orchestrates R2-R9: discover -> chunk -> cache-check -> call -> validate ->
write, per schema. Concurrency defaults to 1 (R4.5).
"""
from __future__ import annotations

import fnmatch
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .cache import atomic_write_json, build_cache_index, compute_cache_key, is_cached, output_path_for
from .chunking import chunk_note
from .config import Settings
from .discovery import NoteFile, discover
from .manifest import update_manifest
from .providers import ModelClient
from .retry import call_with_retry
from . import entity_types
from .schemas.envelope import ExtractionEnvelope, RejectedItem, Stats
from .validation import REFERENCE_MAX_QUOTE_CHARS, sanity_flags, verify_quotes

logger = logging.getLogger("runner")


def _process_root(settings: Settings) -> Path:
    """Everything this module writes is a system/intermediate artifact
    (raw per-chunk output doubling as the R5 cache, plus quarantine
    records) — it lives under process/, not directly in output_path,
    which is reserved for the final, human-facing result/ (see
    merge.py / combine_entities.py)."""
    return settings.output_path / "process"


@dataclass
class UnitStats:
    note_path: str
    schema: str
    chunk_index: int
    quote_checks: int = 0
    quote_matches: int = 0
    rejected_count: int = 0
    entity_count: int = 0
    quarantined: bool = False
    skipped_cached: bool = False
    blocked: bool = False  # relationships pass waiting on a characters pass that hasn't run yet


@dataclass
class RunReport:
    units: list[UnitStats] = field(default_factory=list)
    files_processed: set = field(default_factory=set)
    files_skipped_short: int = 0
    started_at: float = 0.0
    finished_at: float = 0.0


def _load_character_names(settings: Settings, note: NoteFile, chunk_index: int) -> list[str] | None:
    """Character names extracted by the `characters` pass for this exact
    (note, chunk) — the input the `relationships` pass is built around.
    Returns None if that pass hasn't produced output here yet (not "zero
    characters", which is a valid list of length 0)."""
    path = output_path_for(_process_root(settings), "characters", note.note_path, chunk_index)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return [e["name"] for e in data.get("entities", []) if e.get("name")]


def _build_prompt(
    note: NoteFile, schema_name: str, chunk_index: int, chunk_text: str, prompt_body: str, settings: Settings,
) -> tuple[str, str]:
    """Returns (prompt, status). status is "ok" (call the model with this
    prompt), "blocked" (the relationships pass is waiting on a characters
    pass that hasn't run for this chunk yet — skip, don't fail, it'll
    resolve on a later run), or "empty" (fewer than two characters means
    no relationship is even possible — write an empty result, no call
    needed)."""
    if schema_name == "relationships":
        names = _load_character_names(settings, note, chunk_index)
        if names is None:
            return "", "blocked"
        if len(names) < 2:
            return "", "empty"
        character_list = "\n".join(f"- {n}" for n in names)
        prompt_body = prompt_body.replace("{{characters}}", character_list)

    # Note content first, instructions last: keeps the (often large) note
    # text as a shared PREFIX across the schema calls for the same note
    # (already processed back-to-back, see _build_jobs), so the provider's
    # prompt-prefix caching can reuse that prefill instead of redoing it
    # per schema. Also plays to models' recency bias for instructions.
    return f"Note content:\n\n{chunk_text}\n\n---\n\n{prompt_body}", "ok"


def _write_empty_envelope(
    note: NoteFile, schema_name: str, chunk_index: int, chunk_total: int, prompt_version: str, settings: Settings, flag: str,
) -> None:
    out_path = output_path_for(_process_root(settings), schema_name, note.note_path, chunk_index)
    envelope = ExtractionEnvelope(
        note_path=note.note_path,
        note_sha256=note.sha256,
        layer=note.layer,
        frontmatter=note.frontmatter,
        schema=schema_name,
        prompt_version=prompt_version,
        model=settings.model,
        extracted_at=datetime.now(timezone.utc).isoformat(),
        chunk_index=chunk_index,
        chunk_total=chunk_total,
        chunk_budget_chars=settings.chunk_budget_chars,
        entities=[],
        rejected=[],
        flags=[flag],
        stats=Stats(entity_count=0, quote_checks=0, quote_matches=0, quote_match_rate=1.0, retries=0, duration_ms=0),
    )
    atomic_write_json(out_path, envelope.model_dump(by_alias=True))


def _job_is_cached(note: NoteFile, schema_name: str, chunk_index: int, prompt_version: str, settings: Settings) -> bool:
    """Whether this (note, schema, chunk) unit's output is already up to
    date — the same check _process_unit makes before ever touching the
    model, exposed separately so run() can cheaply pre-scan the whole job
    list up front (file reads only, no model calls) and report an ETA
    based on what actually still needs real work, instead of blending in
    near-instant cache hits."""
    out_path = output_path_for(_process_root(settings), schema_name, note.note_path, chunk_index)
    expected_key = compute_cache_key(note.sha256, schema_name, prompt_version, settings.model,
                                     chunk_index, settings.chunk_budget_chars, settings.layer)
    return is_cached(out_path, expected_key)


def _relocate_if_moved(
    note: NoteFile, schema_name: str, chunk_index: int, prompt_version: str, settings: Settings,
    cache_index: dict[str, Path],
) -> bool:
    """A note that was moved or renamed in the vault has unchanged content
    (same note.sha256) but its output is no longer where output_path_for
    expects it — it looks uncached even though re-running the model would
    just reproduce what's already sitting under the old path. If
    cache_index (built from the schema's existing output files) has an
    entry under this exact cache key elsewhere, copy it into place with
    note_path patched instead. The source file is left alone (not moved)
    since it may still be relevant to another note with identical content,
    or is otherwise genuine cleanup for the existing prune script, not
    this one. Caller must have already confirmed the job isn't cached at
    its current path. Returns True if a relocation happened."""
    out_path = output_path_for(_process_root(settings), schema_name, note.note_path, chunk_index)
    expected_key = compute_cache_key(note.sha256, schema_name, prompt_version, settings.model,
                                     chunk_index, settings.chunk_budget_chars, settings.layer)
    source = cache_index.get(expected_key)
    if source is None or source == out_path:
        return False
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    data["note_path"] = note.note_path
    atomic_write_json(out_path, data)
    logger.info(
        "relocated cached output for %s (%s, chunk %d) from %s",
        note.note_path, schema_name, chunk_index, source,
    )
    return True


def _process_unit(
    note: NoteFile,
    schema_name: str,
    chunk_index: int,
    chunk_text: str,
    chunk_total: int,
    preamble_chars: int,
    prompt_version: str,
    prompt_body: str,
    settings: Settings,
    client: ModelClient,
    force: bool,
    result_model,
) -> UnitStats:
    out_path = output_path_for(_process_root(settings), schema_name, note.note_path, chunk_index)

    stats = UnitStats(note_path=note.note_path, schema=schema_name, chunk_index=chunk_index)

    if not force and _job_is_cached(note, schema_name, chunk_index, prompt_version, settings):
        stats.skipped_cached = True
        return stats

    prompt, status = _build_prompt(note, schema_name, chunk_index, chunk_text, prompt_body, settings)
    if status == "blocked":
        stats.blocked = True
        logger.warning(
            "relationships blocked on missing characters pass: %s chunk %d (run --schema characters first)",
            note.note_path, chunk_index,
        )
        return stats
    if status == "empty":
        _write_empty_envelope(note, schema_name, chunk_index, chunk_total, prompt_version, settings, "no_characters")
        return stats

    format_schema = result_model.model_json_schema()

    start = time.monotonic()
    call = call_with_retry(
        client=client,
        model=settings.model,
        base_prompt=prompt,
        format_schema=format_schema,
        result_model=result_model,
    )
    duration_ms = int((time.monotonic() - start) * 1000)

    if call.result is None:
        stats.quarantined = True
        quarantine_path = output_path_for(_process_root(settings) / "_quarantine", schema_name, note.note_path, chunk_index)
        atomic_write_json(
            quarantine_path,
            {"note_path": note.note_path, "prompt": prompt, "raw_response": call.raw_response},
        )
        logger.error(
            "quarantined %s / %s / chunk %d after %d attempts",
            note.note_path, schema_name, chunk_index, call.retries + 1,
        )
        return stats

    raw_entities = call.result.model_dump(by_alias=True)["entities"]  # by_alias: relationships' "from" field
    kept, rejected, checks, matches = verify_quotes(
        raw_entities, chunk_text, keep_unverified=True, preamble_chars=preamble_chars,
        # Only the reference layer is capped: it is a published book converted
        # for private use, where a fact should be a fact and not a passage.
        max_quote_chars=REFERENCE_MAX_QUOTE_CHARS if note.layer == "reference" else None,
    )
    flags = sanity_flags(kept, len(chunk_text))

    stats.quote_checks = checks
    stats.quote_matches = matches
    stats.rejected_count = len(rejected)
    stats.entity_count = len(kept)

    envelope = ExtractionEnvelope(
        note_path=note.note_path,
        note_sha256=note.sha256,
        layer=note.layer,
        frontmatter=note.frontmatter,
        schema=schema_name,
        prompt_version=prompt_version,
        model=settings.model,
        extracted_at=datetime.now(timezone.utc).isoformat(),
        chunk_index=chunk_index,
        chunk_total=chunk_total,
        chunk_budget_chars=settings.chunk_budget_chars,
        entities=kept,
        rejected=[RejectedItem(**r) for r in rejected],
        flags=flags,
        stats=Stats(
            entity_count=len(kept),
            quote_checks=checks,
            quote_matches=matches,
            quote_match_rate=(matches / checks) if checks else 1.0,
            retries=call.retries,
            duration_ms=duration_ms,
        ),
    )
    atomic_write_json(out_path, envelope.model_dump(by_alias=True))
    return stats


def _ordered_schemas(schemas: list[str]) -> list[str]:
    """"relationships" must run after "characters" for the same note
    (see _build_prompt) — enforced here regardless of the order the
    caller passed schemas in, since note-major processing (_build_jobs)
    relies on it within a single run."""
    return sorted(schemas, key=lambda s: s == "relationships")


def _passes(settings: Settings, schemas: list[str] | None) -> tuple[list[str], dict, dict]:
    """The passes to run, in order, with each one's prompt and result model.
    By default every pass the world's entity types define; a name that isn't
    one of them is a mistake to report before any call is made."""
    registry = entity_types.for_output(settings.output_path)
    unknown = sorted(set(schemas or []) - set(registry.schemas))
    if unknown:
        raise ValueError(f"unknown entity type(s) {', '.join(unknown)}; this world has "
                         f"{', '.join(registry.schemas)}")
    schemas = _ordered_schemas(schemas or registry.schemas)
    prompts = {s: registry.prompt(s, settings.prompts_dir) for s in schemas}
    models = {s: registry.result_model(s) for s in schemas}
    return schemas, prompts, models


def _build_jobs(notes: list[NoteFile], schemas: list[str], prompts: dict, settings: Settings) -> list[tuple]:
    jobs = []
    for note in notes:
        chunks = chunk_note(Path(note.note_path).stem, note.frontmatter, note.body, settings.chunk_budget_chars)
        for schema_name in schemas:
            prompt_version, prompt_body = prompts[schema_name]
            for chunk in chunks:
                jobs.append((note, schema_name, chunk, prompt_version, prompt_body))
    return jobs


def plan(settings: Settings, schemas: list[str] | None = None,
         only_glob: str | list[str] | None = None) -> dict:
    """What a run would send to the model, from file reads only: no call is
    made, so this is free. `characters` counts the note text of the units
    still to extract (each also carries its prompt). A note that only moved
    counts as work here, though run() will copy its old output instead."""
    schemas, prompts, _ = _passes(settings, schemas)
    notes = discover(settings, only_glob)
    if only_glob:
        globs = [only_glob] if isinstance(only_glob, str) else only_glob
        notes = [n for n in notes if any(fnmatch.fnmatch(n.note_path, g) for g in globs)]
    jobs = _build_jobs(notes, schemas, prompts, settings)
    pending = [(chunk, prompt_body) for note, schema_name, chunk, prompt_version, prompt_body in jobs
               if not _job_is_cached(note, schema_name, chunk.chunk_index, prompt_version, settings)]
    return {
        "notes": len(notes), "units": len(jobs), "to_extract": len(pending),
        "characters": sum(len(chunk.text) for chunk, _ in pending),
        "prompt_characters": sum(len(prompt_body) for _, prompt_body in pending),
        "model": settings.model, "provider": settings.provider,
    }


def run(
    settings: Settings,
    client: ModelClient,
    schemas: list[str] | None = None,
    only_glob: str | list[str] | None = None,
    sample: int | None = None,
    limit: int | None = None,
    force: bool = False,
    concurrency: int | None = None,
    status_path: Path | None = None,
) -> RunReport:
    schemas, prompts, models = _passes(settings, schemas)
    discovered = discover(settings, only_glob)
    notes = discovered

    if only_glob:
        globs = [only_glob] if isinstance(only_glob, str) else only_glob
        notes = [n for n in notes if any(fnmatch.fnmatch(n.note_path, g) for g in globs)]
    cap = sample or limit
    if cap:
        notes = notes[:cap]

    report = RunReport(started_at=time.monotonic())
    workers = concurrency or settings.concurrency
    jobs = _build_jobs(notes, schemas, prompts, settings)
    update_manifest(settings, discovered, jobs, schemas)
    total = len(jobs)
    done = 0

    # Cache-scan pass first: file reads only, no model calls. Along the way,
    # reconcile notes that were moved/renamed since their last run — same
    # content (note.sha256), output sitting under the old path — by copying
    # that output into place (note_path patched) instead of treating it as
    # needing a real call. The ETA reported below then reflects only what
    # actually still needs a real call, not blended with cache hits nor
    # inflated by moves that don't need the model at all.
    relocated = 0
    if force:
        to_process = total
    else:
        cache_indexes: dict[str, dict[str, Path]] = {}
        to_process = 0
        for note, schema_name, chunk, prompt_version, _ in jobs:
            if _job_is_cached(note, schema_name, chunk.chunk_index, prompt_version, settings):
                continue
            if schema_name not in cache_indexes:
                cache_indexes[schema_name] = build_cache_index(_process_root(settings), schema_name)
            if _relocate_if_moved(note, schema_name, chunk.chunk_index, prompt_version, settings, cache_indexes[schema_name]):
                relocated += 1
            else:
                to_process += 1
    if relocated:
        print(f"relocated {relocated} cached output(s) whose note moved since the last run")

    if status_path:
        _write_status(status_path, report, done, total, "running", to_process, relocated)

    def run_job(job):
        note, schema_name, chunk, prompt_version, prompt_body = job
        return _process_unit(
            note, schema_name, chunk.chunk_index, chunk.text, chunk.chunk_total,
            chunk.preamble_chars, prompt_version, prompt_body, settings, client, force, models[schema_name],
        )

    if workers <= 1:
        for job in jobs:
            stats = run_job(job)
            report.units.append(stats)
            report.files_processed.add(stats.note_path)
            done += 1
            _print_progress(report, done, total, to_process)
            if status_path:
                _write_status(status_path, report, done, total, "running", to_process, relocated)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for stats in pool.map(run_job, jobs):
                report.units.append(stats)
                report.files_processed.add(stats.note_path)
                done += 1
                _print_progress(report, done, total, to_process)
                if status_path:
                    _write_status(status_path, report, done, total, "running", to_process, relocated)

    report.finished_at = time.monotonic()
    if total:
        print()
    if status_path:
        _write_status(status_path, report, done, total, "completed", to_process, relocated)
    return report


def _eta_seconds(report: RunReport, elapsed: float, to_process: int) -> float:
    """Projects remaining time from the pace of real (non-cached) units
    only — a cache hit takes milliseconds and would otherwise drag the
    average down to something that wildly overstates the time left once
    the run reaches a stretch of already-processed notes (or, early on,
    wildly understates it if the first few units happen to be real work —
    see the cache-scan pass in run())."""
    done_real = sum(1 for u in report.units if not u.skipped_cached)
    avg_per_real_unit = elapsed / done_real if done_real else 0.0
    remaining_real = max(to_process - done_real, 0)
    return avg_per_real_unit * remaining_real


def _write_status(
    status_path: Path, report: RunReport, done: int, total: int, state: str, to_process: int, relocated: int = 0,
) -> None:
    """A machine-readable counterpart to _print_progress, for anything
    watching this run from outside the process (see control/app.py).

    Never fatal. This file is a courtesy to whoever is watching; the run's
    real output is already on disk. Losing a progress tick must not end
    hours of extraction, so a write that still fails after the retries in
    atomic_write_json is logged and skipped."""
    checks = sum(u.quote_checks for u in report.units)
    matches = sum(u.quote_matches for u in report.units)
    elapsed = time.monotonic() - report.started_at
    try:
        atomic_write_json(status_path, {
            "state": state,
            "done": done,
            "total": total,
            "to_process": to_process,
            "relocated": relocated,
            "elapsed_seconds": elapsed,
            "eta_seconds": _eta_seconds(report, elapsed, to_process),
            "quote_match_rate": (matches / checks) if checks else 1.0,
            "quarantined": sum(1 for u in report.units if u.quarantined),
            "files_processed": len(report.files_processed),
        })
    except OSError as e:
        logger.warning("could not write status to %s (%s) — continuing", status_path, e)


def _format_duration(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}m{secs:02d}s"


def _print_progress(report: RunReport, done: int, total: int, to_process: int, bar_width: int = 24) -> None:
    checks = sum(u.quote_checks for u in report.units)
    matches = sum(u.quote_matches for u in report.units)
    rate = (matches / checks) if checks else 1.0

    filled = int(bar_width * done / total) if total else bar_width
    bar = "#" * filled + "-" * (bar_width - filled)

    elapsed = time.monotonic() - report.started_at
    eta = _eta_seconds(report, elapsed, to_process)

    print(
        f"\r[{bar}] {done}/{total} elapsed {_format_duration(elapsed)} "
        f"ETA {_format_duration(eta)} quote-match rate: {rate:.1%}",
        end="", flush=True,
    )


def dry_run(
    settings: Settings, client: ModelClient, schemas: list[str] | None = None,
    only_glob: str | list[str] | None = None, sample_calls: int = 3,
) -> dict:
    """R10 — no extraction is written; reports counts and an estimated
    total runtime derived from timing a few real sample calls.

    Note: on a vault with no prior `characters` output, `relationships`
    jobs will look "blocked" here and are skipped for timing purposes —
    in a real run they resolve immediately since `characters` for the
    same note runs first (note-major order). projected_calls still
    counts them, since a real run will actually make those calls.
    """
    schemas, prompts, models = _passes(settings, schemas)
    notes = discover(settings, only_glob)
    if only_glob:
        globs = [only_glob] if isinstance(only_glob, str) else only_glob
        notes = [n for n in notes if any(fnmatch.fnmatch(n.note_path, g) for g in globs)]
    jobs = _build_jobs(notes, schemas, prompts, settings)

    total_chunks = len({(j[0].note_path, j[2].chunk_index) for j in jobs})
    projected_calls = len(jobs)

    timings: list[float] = []
    for note, schema_name, chunk, prompt_version, prompt_body in jobs:
        if len(timings) >= sample_calls:
            break
        prompt, status = _build_prompt(note, schema_name, chunk.chunk_index, chunk.text, prompt_body, settings)
        if status != "ok":
            continue
        result_model = models[schema_name]
        start = time.monotonic()
        call_with_retry(
            client, settings.model, prompt, result_model.model_json_schema(), result_model,
        )
        timings.append(time.monotonic() - start)

    avg = sum(timings) / len(timings) if timings else 0.0
    estimated_seconds = avg * projected_calls / max(settings.concurrency, 1)

    return {
        "files": len(notes),
        "chunks": total_chunks,
        "projected_calls": projected_calls,
        "sample_call_seconds": timings,
        "avg_call_seconds": avg,
        "estimated_total_seconds": estimated_seconds,
    }
