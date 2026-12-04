"""Prerequisite messages shared by the dashboard's action controls."""
from pathlib import Path

from world_index.worlds import WorldPaths


def world_badge_state(name: str | None, paths: WorldPaths | None, db: Path | None = None) -> tuple[str, str, str]:
    if not name:
        return "Active World: none", "bg-grey-6 text-white", "Select a saved world or create one."
    database = db or (paths.db if paths else None)
    # Any entity type's folder counts, the world's own types included;
    # merged/ and _quarantine/ hold no usable extraction output.
    extracted = bool(database and database.is_file()) or bool(
        paths and paths.process.is_dir() and any(
            next(folder.rglob("*.chunk-*.json"), None) is not None
            for folder in paths.process.iterdir()
            if folder.is_dir() and folder.name != "merged" and not folder.name.startswith("_"))
    )
    if extracted:
        detail = "Database available." if database and database.is_file() else "Extraction results available. Build the database to query this world."
        return f"Active World: {name}", "bg-green text-white", detail
    return f"Active World: {name}", "bg-yellow-7 text-black", "No extraction results yet. Build this world from the World tab."


def world_form_issue(name: str, vault: Path | None, out: Path | None) -> str | None:
    if not name.strip():
        return "Give the world a name."
    if vault is None or not vault.is_dir():
        return "Choose an existing notes folder."
    if out is None:
        return "Choose an output folder."
    if out.exists() and not out.is_dir():
        return "The output path must be a folder, not a file."
    return None


def action_readiness(
    paths: WorldPaths | None, *, selected: bool, model_ready: bool | None,
    editing: bool = False, pdf_ready: bool = True,
) -> dict[str, str | None]:
    actions = ("extract", "merge", "group", "combine", "build", "run_all", "query")
    issue = None
    if editing:
        issue = "Save or cancel your world changes to continue."
    elif not selected or paths is None:
        issue = "Select a world or create one to continue."
    elif not paths.vault.is_dir():
        issue = "The notes folder is missing. Edit this world's folders to continue."
    elif paths.out.exists() and not paths.out.is_dir():
        issue = "The output path is a file. Edit this world's folders to continue."
    if issue:
        return dict.fromkeys(actions, issue)
    assert paths is not None
    extraction_issue = (
        "Checking model availability…" if model_ready is None else
        "Set up an available model in System → Setup." if not model_ready else
        "Convert the selected PDF to notes first." if not pdf_ready else None
    )
    return {
        "extract": extraction_issue,
        "merge": None if paths.process.is_dir() else "Run extraction before building the database.",
        "run_all": None if paths.process.is_dir() else "Run extraction before building the database.",
        "group": None if paths.merged.is_dir() else "Run Merge before grouping names.",
        "combine": ("Run Merge before combining entities." if not paths.merged.is_dir() else
                    "Group names before combining entities." if not paths.name_groups.is_file() else None),
        "build": None if paths.result.is_dir() else "Run Combine before rebuilding the database.",
        "query": None if paths.db.is_file() else "Build the database before running a query.",
    }
