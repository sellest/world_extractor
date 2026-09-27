"""Asking for an excluded folder by name outranks exclude_dirs.

The account notes live in a folder the canon pass excludes (journals/,
see config.yaml), so without this the dashboard can't run the account pass
at all — the notes are dropped in discovery, before --only is applied.
"""
from pathlib import Path

from extraction_pipeline.config import Settings
from extraction_pipeline.discovery import _named_by_globs, discover


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    for rel in ("chapters/one.md", "journals/session-1.md", ".obsidian/workspace.md"):
        p = vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x" * 500, encoding="utf-8")
    return vault


def _settings(vault: Path, out: Path) -> Settings:
    return Settings(
        vault_path=vault, output_path=out, exclude_dirs=[".obsidian", "journals"],
        model="m", prompts_dir=Path("prompts"),
    )


def _paths(notes) -> set[str]:
    return {n.note_path for n in notes}


def test_excluded_folders_are_skipped_by_default(tmp_path):
    vault = _vault(tmp_path)
    notes = discover(_settings(vault, tmp_path / "out"))
    assert _paths(notes) == {"chapters/one.md"}


def test_naming_an_excluded_folder_admits_it(tmp_path):
    vault = _vault(tmp_path)
    notes = discover(_settings(vault, tmp_path / "out"), only_glob=["journals/*"])
    assert "journals/session-1.md" in _paths(notes)


def test_a_wildcard_does_not_re_admit_everything_excluded(tmp_path):
    # "*" means "every folder I'm allowed to see", not "ignore the config".
    vault = _vault(tmp_path)
    notes = discover(_settings(vault, tmp_path / "out"), only_glob=["*"])
    assert _paths(notes) == {"chapters/one.md"}


def test_the_runs_own_output_folder_stays_excluded_even_when_named(tmp_path):
    # Naming it can't be allowed to re-ingest the run's own generated files.
    vault = _vault(tmp_path)
    out = vault / "Context"
    (out / "process").mkdir(parents=True)
    (out / "RUN_SUMMARY.md").write_text("y" * 500, encoding="utf-8")

    notes = discover(_settings(vault, out), only_glob=["Context/*"])

    assert not any(n.note_path.startswith("Context/") for n in notes)


def test_named_by_globs_takes_literal_first_segments_only():
    assert _named_by_globs(["journals/*", "chapters/deep/*"]) == {"journals", "chapters"}
    assert _named_by_globs("Journals/*") == {"journals"}  # matched case-insensitively
    assert _named_by_globs(["*", "chap*/x", "[abc]/y"]) == set()
    assert _named_by_globs(None) == set()
