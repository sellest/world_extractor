from pathlib import Path

import pytest

from extraction_pipeline.control import prompt_store as ps

PROMPT = '---\nversion: "1.6.0"\n---\n\nExtract every named character.\n'


@pytest.fixture
def prompts(tmp_path: Path) -> Path:
    (tmp_path / "characters.md").write_text(PROMPT, encoding="utf-8")
    (tmp_path / "events.md").write_text(PROMPT, encoding="utf-8")
    return tmp_path


def test_list_and_read(prompts: Path):
    assert ps.list_prompts(prompts) == ["characters", "events"]
    assert ps.read_prompt(prompts, "characters") == PROMPT


def test_version_is_read_from_the_frontmatter():
    assert ps.prompt_version(PROMPT) == "1.6.0"
    assert ps.prompt_version("no frontmatter here") is None


@pytest.mark.parametrize("version,expected", [("1.6.0", "1.6.1"), ("2", "3"), ("1.6.0-rc", "1.6.0-rc.1")])
def test_bump_patch(version, expected):
    assert ps.bump_patch(version) == expected


def test_saving_archives_what_was_there_before(prompts: Path):
    ps.save_prompt(prompts, "characters", PROMPT.replace("1.6.0", "1.7.0"))

    assert ps.read_prompt(prompts, "characters").count("1.7.0") == 1
    backups = ps.list_backups(prompts, "characters")
    assert len(backups) == 1
    assert backups[0]["version"] == "1.6.0"  # the copy holds the OLD text
    assert backups[0]["path"].read_text(encoding="utf-8") == PROMPT


def test_a_save_reports_whether_the_version_moved(prompts: Path):
    # The cache key carries the version, so a silent edit leaves every
    # already-extracted note on text that no longer exists.
    same = ps.save_prompt(prompts, "characters", PROMPT + "\nOne more rule.\n")
    assert same["version_changed"] is False
    assert same["previous_version"] == "1.6.0"

    moved = ps.save_prompt(prompts, "characters", PROMPT.replace("1.6.0", "1.7.0"))
    assert moved["version_changed"] is True
    assert (moved["previous_version"], moved["version"]) == ("1.6.0", "1.7.0")


def test_a_prompt_without_a_version_is_refused(prompts: Path):
    with pytest.raises(ValueError, match="version"):
        ps.save_prompt(prompts, "characters", "Extract every named character.\n")
    assert ps.read_prompt(prompts, "characters") == PROMPT  # untouched


def test_backups_are_listed_newest_first(prompts: Path):
    for version in ("1.7.0", "1.8.0", "1.9.0"):
        ps.save_prompt(prompts, "characters", PROMPT.replace("1.6.0", version))

    versions = [b["version"] for b in ps.list_backups(prompts, "characters")]
    assert versions == ["1.8.0", "1.7.0", "1.6.0"]  # each save archives the text it replaced


def test_saves_within_one_millisecond_still_list_newest_first(prompts: Path, monkeypatch):
    from datetime import datetime

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 1, 12, 0, 0, 123000)

    monkeypatch.setattr(ps, "datetime", Frozen)
    for version in ("1.7.0", "1.8.0", "1.9.0"):
        ps.save_prompt(prompts, "characters", PROMPT.replace("1.6.0", version))

    versions = [b["version"] for b in ps.list_backups(prompts, "characters")]
    assert versions == ["1.8.0", "1.7.0", "1.6.0"]


def test_restoring_a_backup_brings_the_old_text_back_and_is_itself_undoable(prompts: Path):
    ps.save_prompt(prompts, "characters", PROMPT.replace("1.6.0", "2.0.0").replace("every named character", "nothing"))
    oldest = ps.list_backups(prompts, "characters")[-1]["path"]

    ps.restore_backup(prompts, "characters", oldest)

    assert ps.read_prompt(prompts, "characters") == PROMPT
    # the text that was just replaced is still recoverable in its turn
    assert "2.0.0" in [b["version"] for b in ps.list_backups(prompts, "characters")]


def test_archives_live_beside_the_prompts_not_among_them(prompts: Path):
    ps.save_prompt(prompts, "characters", PROMPT.replace("1.6.0", "1.7.0"))
    assert ps.list_prompts(prompts) == ["characters", "events"]  # archive isn't a prompt
    assert (prompts / ps.BACKUP_DIRNAME / "characters").is_dir()
