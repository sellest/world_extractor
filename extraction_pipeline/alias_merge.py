"""
Alias Review — Path 2: name_groups.json already exists. For a name not
yet covered by any known alias, shortlists similarly-spelled known names
with a cheap local pre-filter (no embeddings, no network — see
WORLD_INDEX design discussion), then asks the one configured model to
judge whether it's really an alias of one of them.

The model's answer is always a proposal. Nothing is written to
name_groups.json until the user confirms it — world.db is the read
source here (via load_known_entities: complete, includes build-time
singleton fallbacks name_groups.json never sees), but name_groups.json
stays the only durable write target, since world.db is fully
disposable and rebuilt from scratch on every run.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable

from world_index.build import normalize_name

from .cache import atomic_write_json
from .ollama_client import OllamaClient
from .prompt_loader import load_prompt
from .retry import call_with_retry
from .runner import _model_options
from .schemas.alias_match import AliasMatchResult


@dataclass
class KnownEntity:
    canonical_name: str
    aliases: list[str]


def load_known_entities(db_path: Path) -> list[KnownEntity]:
    """Every entity's canonical name + full alias set, straight from
    world.db."""
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT e.id, e.canonical_name, a.alias FROM entities e "
            "JOIN aliases a ON a.entity_id = e.id ORDER BY e.id"
        ).fetchall()
    finally:
        conn.close()
    by_id: dict[int, KnownEntity] = {}
    for entity_id, canonical, alias in rows:
        if entity_id not in by_id:
            by_id[entity_id] = KnownEntity(canonical_name=canonical, aliases=[])
        by_id[entity_id].aliases.append(alias)
    return list(by_id.values())


def already_known(new_name: str, known: list[KnownEntity]) -> KnownEntity | None:
    """An exact match (same normalization world.db itself uses) means
    this isn't a new name at all — no shortlist or model call needed."""
    key = normalize_name(new_name)
    return next((e for e in known if any(normalize_name(a) == key for a in e.aliases)), None)


def shortlist(new_name: str, known: list[KnownEntity], limit: int = 5, min_ratio: float = 0.5) -> list[KnownEntity]:
    """Cheap character-overlap similarity against every alias a known
    entity has, keeping its best-scoring alias as its rank. Only narrows
    what the model call below has to consider — the model, and then the
    user, make the real decision."""
    scored = [
        (max(SequenceMatcher(None, new_name.lower(), a.lower()).ratio() for a in entity.aliases), entity)
        for entity in known
    ]
    scored = [(score, e) for score, e in scored if score >= min_ratio]
    scored.sort(key=lambda t: t[0], reverse=True)
    return [e for _, e in scored[:limit]]


def _format_candidates(candidates: list[KnownEntity]) -> str:
    lines = []
    for c in candidates:
        others = [a for a in c.aliases if a != c.canonical_name]
        extra = f" (also known as: {', '.join(others)})" if others else ""
        lines.append(f"- {c.canonical_name}{extra}")
    return "\n".join(lines)


def propose_match(
    new_name: str, candidates: list[KnownEntity], settings, client: OllamaClient, prompts_dir: Path | None = None,
) -> AliasMatchResult:
    """One model call proposing whether `new_name` is an alias of one of
    `candidates`. Raises RuntimeError if the call fails after retries, or
    if the model claims a match to a name that wasn't actually among the
    candidates it was given — never trusted silently."""
    _, prompt_body = load_prompt((prompts_dir or settings.prompts_dir) / "alias_match.md")
    prompt = prompt_body.replace("{{new_name}}", new_name).replace("{{candidates}}", _format_candidates(candidates))

    call = call_with_retry(
        client=client,
        model=settings.model,
        base_prompt=prompt,
        format_schema=AliasMatchResult.model_json_schema(),
        result_model=AliasMatchResult,
        options=_model_options(settings),
        keep_alive=settings.keep_alive,
    )
    if call.result is None:
        raise RuntimeError(f"alias match failed after retries; raw response: {call.raw_response}")

    result = call.result
    if result.matches_existing:
        valid = {c.canonical_name for c in candidates}
        if result.matched_canonical_name not in valid:
            raise RuntimeError(
                f"model claimed a match to {result.matched_canonical_name!r}, which wasn't one of the candidates"
            )
    return result


def check_names(
    names: list[str], db_path: Path, settings, client: OllamaClient, prompts_dir: Path | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> list[dict]:
    """Runs the full Path 2 check for a batch of candidate new names:
    already-known short-circuit, similarity shortlist, and — when there's
    a shortlist — one model call proposing a match. Returns plain dicts
    for the GUI to render as a review screen; nothing here writes
    anything, that's apply_merge's job, only after the user confirms."""
    known = load_known_entities(db_path)
    results = []
    names = [name.strip() for name in names if name.strip()]
    for index, name in enumerate(names):
        if on_progress:
            on_progress(index, len(names), name)
        existing = already_known(name, known)
        if existing:
            results.append({"name": name, "status": "already_known", "matched": existing.canonical_name})
            continue
        candidates = shortlist(name, known)
        if not candidates:
            results.append({"name": name, "status": "no_candidates"})
            continue
        try:
            proposal = propose_match(name, candidates, settings, client, prompts_dir)
        except RuntimeError as e:
            results.append({
                "name": name, "status": "error", "error": str(e),
                "candidates": [{"canonical_name": c.canonical_name, "aliases": c.aliases} for c in candidates],
            })
            continue
        results.append({
            "name": name, "status": "proposed",
            "candidates": [{"canonical_name": c.canonical_name, "aliases": c.aliases} for c in candidates],
            "matched": proposal.matched_canonical_name if proposal.matches_existing else None,
            "confidence": proposal.confidence, "reasoning": proposal.reasoning,
        })
    if on_progress:
        on_progress(len(names), len(names), "complete")
    return results


def apply_merge(groups_path: Path, matched_canonical_name: str, new_name: str) -> dict:
    """User-confirmed merge: adds `new_name` to whichever existing group
    contains `matched_canonical_name`, or creates a new group for the two
    of them if that name has no group yet — the case where world.db
    knows the entity but name_groups.json never saw it (combine_entities.py
    treats any name outside name_groups.json as its own singleton, so it's
    never been written here before)."""
    report = json.loads(groups_path.read_text(encoding="utf-8"))
    groups = report["groups"]
    target = next((g for g in groups if matched_canonical_name in g["names"]), None)
    if target is None:
        target = {"names": [matched_canonical_name], "confidence": "high"}
        groups.append(target)
    if new_name not in target["names"]:
        target["names"].append(new_name)
    atomic_write_json(groups_path, report)
    return report
