"""
Reading, editing and restoring the extraction prompts.

A prompt's `version:` (YAML frontmatter) is part of the extraction cache
key, so editing a prompt is not a cosmetic change: a run only re-extracts
notes whose cache key changed. Editing the text WITHOUT bumping the
version therefore leaves every already-extracted note alone, produced by
text that no longer exists. That is the trap this module exists to make
visible — every save reports whether the version moved, and every
previous text is archived so nothing is ever edited away for good.

UI-free so it's testable without a NiceGUI event loop.
"""
from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path

VERSION_RE = re.compile(r"^version:\s*\"?([\w.\-]+)\"?\s*$", re.MULTILINE)

# Archived copies live beside the prompts, one folder per prompt. Inside
# the repo on purpose: a prompt and its history belong to the tool, not to
# any one world's output.
BACKUP_DIRNAME = ".versions"


def list_prompts(prompts_dir: Path) -> list[str]:
    return sorted(p.stem for p in prompts_dir.glob("*.md"))


def read_prompt(prompts_dir: Path, name: str) -> str:
    return (prompts_dir / f"{name}.md").read_text(encoding="utf-8")


def prompt_version(text: str) -> str | None:
    """The version from the frontmatter, or None if there isn't one."""
    match = VERSION_RE.search(text)
    return match.group(1) if match else None


def bump_patch(version: str) -> str:
    """The next patch version: 1.6.0 -> 1.6.1. A version that isn't
    dotted numbers gets a ".1" suffix rather than being second-guessed."""
    parts = version.split(".")
    if not parts or not parts[-1].isdigit():
        return f"{version}.1"
    parts[-1] = str(int(parts[-1]) + 1)
    return ".".join(parts)


def set_version(text: str, version: str) -> str:
    replacement = f'version: "{version}"'
    if VERSION_RE.search(text):
        return VERSION_RE.sub(replacement, text, count=1)
    raise ValueError("prompt has no `version:` line to set")


def backup_dir(prompts_dir: Path, name: str) -> Path:
    return prompts_dir / BACKUP_DIRNAME / name


def list_backups(prompts_dir: Path, name: str) -> list[dict]:
    """Archived copies, newest first: {path, version, saved_at}."""
    folder = backup_dir(prompts_dir, name)
    if not folder.is_dir():
        return []
    entries = []
    for path in folder.glob("*.md"):
        stamp, _, version = path.stem.partition("_")
        entries.append({"path": path, "version": version or "?", "saved_at": stamp})
    return sorted(entries, key=lambda e: e["saved_at"], reverse=True)


def archive(prompts_dir: Path, name: str) -> Path | None:
    """Copies the prompt as it stands into the archive. Returns the copy's
    path, or None when there is no prompt yet to archive."""
    source = prompts_dir / f"{name}.md"
    if not source.is_file():
        return None
    version = prompt_version(source.read_text(encoding="utf-8")) or "unversioned"
    folder = backup_dir(prompts_dir, name)
    folder.mkdir(parents=True, exist_ok=True)
    # Milliseconds, not seconds: two saves in the same second are normal
    # while editing, and a colliding name would overwrite the older copy —
    # the one thing an archive must never do.
    # Saves within one millisecond happen too (scripts, fast machines): a
    # counter keeps their stamps distinct and still sorting oldest to newest.
    base = stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    n = 0
    while any(folder.glob(f"{stamp}_*.md")):
        n += 1
        stamp = f"{base}-{n:03d}"
    dest = folder / f"{stamp}_{version}.md"
    shutil.copy2(source, dest)
    return dest


def save_prompt(prompts_dir: Path, name: str, text: str) -> dict:
    """Archives the current text, then writes `text` in its place.

    Returns {version, previous_version, version_changed, backup}. A save
    that leaves the version alone is allowed — fixing a typo in a comment
    shouldn't force hours of re-extraction — but `version_changed` says so
    plainly, because the notes already extracted keep their old results."""
    version = prompt_version(text)
    if not version:
        raise ValueError("a prompt needs a `version:` line in its frontmatter")
    path = prompts_dir / f"{name}.md"
    previous = prompt_version(path.read_text(encoding="utf-8")) if path.is_file() else None
    backup = archive(prompts_dir, name)
    path.write_text(text, encoding="utf-8", newline="")
    return {
        "version": version,
        "previous_version": previous,
        "version_changed": previous != version,
        "backup": backup,
    }


def restore_backup(prompts_dir: Path, name: str, backup_path: Path) -> dict:
    """Puts an archived copy back. The text being replaced is archived
    first, so restoring is itself undoable."""
    text = Path(backup_path).read_text(encoding="utf-8")
    return save_prompt(prompts_dir, name, text)
