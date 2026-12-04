"""
R2 — input discovery: walk the vault, split frontmatter, resolve layer,
hash contents, skip too-short files (with logging).
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .config import Settings

logger = logging.getLogger("discovery")


@dataclass
class NoteFile:
    note_path: str  # vault-relative, forward slashes
    abs_path: Path
    raw_text: str
    frontmatter: dict[str, Any]
    body: str
    layer: str
    sha256: str


def _is_excluded(rel_parts: tuple[str, ...], exclude_dirs_lower: set[str], output_abs: Path, abs_path: Path) -> bool:
    if any(part.lower() in exclude_dirs_lower for part in rel_parts[:-1]):
        return True
    try:
        abs_path.relative_to(output_abs)
        return True
    except ValueError:
        return False


def _named_by_globs(only_glob: str | list[str] | None) -> set[str]:
    """Top-level folder names a --only glob asks for by name, lowercased.

    Asking for a folder explicitly overrides exclude_dirs for it: the
    account notes live in a folder the canon pass excludes (journals/,
    see config.yaml), and naming it is an unambiguous request for exactly
    that content. Only literal names count — a wildcard in the first
    segment ("*", "chap*/") isn't naming anything in particular and must
    not quietly re-admit everything the config excludes.
    """
    if not only_glob:
        return set()
    globs = [only_glob] if isinstance(only_glob, str) else only_glob
    names = set()
    for glob in globs:
        head = glob.replace("\\", "/").split("/", 1)[0]
        if head and not any(ch in head for ch in "*?["):
            names.add(head.lower())
    return names


def _split_frontmatter(raw: str, note_path: str) -> tuple[dict[str, Any], str]:
    if not raw.startswith("---"):
        return {}, raw
    lines = raw.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, raw
    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        logger.warning("malformed frontmatter (no closing '---') in %s — treating whole file as body", note_path)
        return {}, raw
    fm_text = "".join(lines[1:end_idx])
    body = "".join(lines[end_idx + 1:])
    try:
        fm = yaml.safe_load(fm_text) or {}
        if not isinstance(fm, dict):
            raise ValueError("frontmatter is not a mapping")
    except Exception as e:
        logger.warning("malformed frontmatter YAML in %s (%s) — treating whole file as body", note_path, e)
        return {}, raw
    return fm, body


def discover(settings: Settings, only_glob: str | list[str] | None = None) -> list[NoteFile]:
    """`only_glob` isn't the note filter here — the runner still does that.
    It's consulted only so a folder asked for by name outranks
    exclude_dirs; the run's own output folder stays excluded regardless."""
    vault = settings.vault_path.resolve()
    if not vault.is_dir():
        raise FileNotFoundError(f"Notes folder does not exist: {vault}")
    output_abs = settings.output_path.resolve()
    exclude_lower = {d.lower() for d in settings.exclude_dirs} - _named_by_globs(only_glob)

    notes: list[NoteFile] = []
    skipped_short = 0

    for path in sorted(vault.rglob("*.md")):
        rel = path.relative_to(vault)
        rel_parts = rel.parts
        resolved = path.resolve()
        if not resolved.is_relative_to(vault) or _is_excluded(rel_parts, exclude_lower, output_abs, resolved):
            continue

        note_path = rel.as_posix()
        raw = path.read_text(encoding="utf-8", errors="replace")
        if len(raw) < settings.min_note_chars:
            skipped_short += 1
            logger.info("skip (too short, %d chars): %s", len(raw), note_path)
            continue

        frontmatter, body = _split_frontmatter(raw, note_path)
        sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()

        notes.append(NoteFile(
            note_path=note_path,
            abs_path=path,
            raw_text=raw,
            frontmatter=frontmatter,
            body=body,
            layer=settings.layer,
            sha256=sha,
        ))

    logger.info(
        "discovered %d notes as layer=%s (%d skipped as too short)",
        len(notes), settings.layer, skipped_short,
    )
    return notes
