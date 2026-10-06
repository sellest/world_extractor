"""
Local control dashboard for the extraction pipeline: launch/stop runs,
queue up several folders to go unattended, watch live progress, browse
history. Wraps the exact same CLI command you'd type by hand — no
duplicated pipeline logic here. Also hosts the Setup tab (GPU + Ollama
model detection/install).

Run: python -m extraction_pipeline.control.app
"""
from __future__ import annotations

import asyncio
import json
import time
import webbrowser
from pathlib import Path
from typing import Awaitable, Callable

import requests
from nicegui import Client, run, ui
from nicegui import app as nicegui_app

from world_index import worlds as world_registry
from world_index import query_dispatch as qd
from extraction_pipeline import alias_merge as am
from extraction_pipeline import alias_review as ar
from extraction_pipeline import api_keys
from extraction_pipeline import combine_entities as ce
from extraction_pipeline import layers
from extraction_pipeline import list_names as ln
from extraction_pipeline import merge as merge_mod
from extraction_pipeline import pdf_convert
from extraction_pipeline.config import load_settings
from extraction_pipeline.control import finish_note as fn
from extraction_pipeline.control import gpu
from extraction_pipeline.control import mcp_setup as mcps
from extraction_pipeline.control import model_setup as ms
from extraction_pipeline.control import prompt_store as pstore
from extraction_pipeline.control.queue_manager import QueueManager
from extraction_pipeline.providers import PROVIDERS, ProviderConfigError, list_models, make_client
from extraction_pipeline.schemas import ALL_SCHEMAS

AR_NO_MERGE = "Don't merge (new entity)"
WORLD_HEADER = "World"
UI_SCHEMAS = [schema for schema in ALL_SCHEMAS if schema != "threads"]

README_TEXT = """
**The World card at the top of the page** is the only place you pick
folders. A world is two paths: the vault your notes are in, and one
output folder everything generated goes into — `process/`, `result/`,
`name_groups.json` and `world.db` all live under it, and the card shows
you exactly where. Press **New**, set the two folders, give it a name and
**Save world** — after that you pick it from the dropdown instead of
typing paths, and the same list is what the Claude desktop app chooses
between.

Below that, **Extraction** and **Build Database** are the pipeline, run
left to right. Everything that isn't a step in it lives under **System**.

## The pipeline

**Extraction** — Turns your Obsidian vault notes into structured data
(characters, locations, events, threads, relationships) by reading them
through the model. Pick which vault folders to process, say whether they
are **canon** (what's true in the world) or an **account** (what someone
recorded or believes — a player journal, an in-world chronicle), run a
quick dry run to estimate how long it'll take, then queue it up and watch
progress. Each fact keeps the layer of the run that produced it, so you
can later ask for the truth alone, or see where the two disagree.

**Build Database** — Everything between "the notes are extracted" and "the
database is current", as five steps in the order they have to happen:

1. **Merge** — folds each note's per-chunk files back into one file per note.
2. **Alias review** — the same character often appears under several names
   (a nickname, a title, a shorter form). You copy the name list into Claude
   or ChatGPT and paste the answer back; this is a judgement call the local
   model isn't reliable at. Needed on a first build and whenever new names
   appear.
3. **Alias check** (optional) — for a world that already has a database:
   compares the new names against the ones already in it and asks you to
   confirm each suggested match, so a name you've written before doesn't
   become a second character. Nothing to do on a first build.
4. **Combine** — applies those groups, so each character ends up as one
   entity holding all its facts.
5. **Rebuild world.db** — writes the database the desktop app answers from,
   keeping the previous copy in backup/.

**Run all steps** does 1, 4 and 5 in one click. Tick **Run alias check**
to include step 3; step 2 is the hand-off you do yourself.

## System

**Setup** — Chooses the model everything else in this app uses. **Local
(Ollama)** runs on your own GPU for free: it checks your card, recommends a
model that fits, and installs it. **Claude**, **ChatGPT** or **GigaChat** run on the
provider's servers instead — no GPU needed, usually better results — but
need an API key and every call is billed to it. Keys are saved on this
computer, never in the project folder. Switching model re-extracts every
note on its next run, so try a dry run on a small folder first.

**Query** — Ask the finished world database questions directly — who
someone is, what happened in a given chapter, what's still unresolved —
the same way you'd ask from a command line. Mainly useful for checking a
rebuild landed what you expected; for actually playing with the world,
set up the desktop app below and ask it there.

**MCP Setup** — One-time setup that connects your worlds to the Claude
desktop app, so you can ask questions in a normal chat window instead of
using this dashboard or a terminal. It answers about every world you've
saved at the top of this page; with more than one, ask the desktop app to
pick one ("select_world") at the start of a conversation.

## Typical workflow

1. Do **System → Setup** once (or again whenever you change hardware or
   models).
2. Pick the world at the top — or set its two folders and save it.
3. Write or edit notes in your Obsidian vault as usual.
4. Run **Extraction** over the new or changed notes.
5. Run **Build Database** to fold them in — "Run all steps" covers it
   unless new names need grouping in step 2.
6. Ask your questions in the Claude desktop app — set up **System → MCP
   Setup** once and it can answer about any world you've saved.
   **System → Query** is here for spot-checking a rebuild.
"""

HOST, PORT = "127.0.0.1", 8801
DASHBOARD_URL = f"http://{HOST}:{PORT}"
# How long to let an already-open tab reconnect before deciding there
# isn't one. Local socket reconnects are near-instant; this is slack.
RECONNECT_GRACE_SECONDS = 3.0

DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
STATE_DIR = Path(__file__).resolve().parent / "_state"

settings = load_settings(DEFAULT_CONFIG)
qm = QueueManager(STATE_DIR)
installer = ms.Installer()
_gpu_info: dict | None = None
_install_was_active = False
# The name list + prompt built by step 2, held between building the
# hand-off and saving the model's answer back.
_ar_handoff: dict | None = None
# Archived-prompt labels the Prompts tab shows, mapped to their files.
_prompt_backups: dict[str, Path] = {}
# Set while the key picker is being repainted, so its on_change doesn't
# mistake "the list was rebuilt" for "the user chose another key".
_suspend_key_select = False
_all_running = False
_all_started = 0.0
_all_stages = 3


def _as_path(value: str | None) -> Path | None:
    """A path field's value, or None if it's blank. Path("") is Path("."),
    so without this an empty field silently means "the repo root"."""
    value = (value or "").strip()
    return Path(value) if value else None


def _vault_folders(vault_path: Path | None) -> dict[str, str]:
    """{folder name: label} for the vault's top-level folders. Excluded
    folders are listed too, marked — picking one by name overrides the
    exclusion (see discovery._named_by_globs), which is the only way to
    run a pass over the player journal, since its notes live in a folder
    the vault's own exclusions skip."""
    if vault_path is None or not vault_path.is_dir():
        return {}
    exclude = {d.lower() for d in settings.exclude_dirs}
    return {
        p.name: f"{p.name} (normally skipped)" if p.name.lower() in exclude else p.name
        for p in sorted(vault_path.iterdir(), key=lambda p: p.name)
        if p.is_dir() and not p.name.startswith(".")
    }


def _client_or_notify():
    """The active model's client, or None after telling the user why not.

    Building one can now fail — a frontier provider with no key — and every
    caller is a click handler, where an exception is swallowed server-side
    and the button just looks dead."""
    try:
        return make_client(settings)
    except ProviderConfigError as e:
        ui.notify(str(e), type="negative", multi_line=True)
        return None


def _model_ready() -> bool:
    """Whether a run could start right now with the active model. Local:
    Ollama answers and has that exact model installed. API: a key exists —
    validating it would be a network call every tick, and a bad key already
    stops a run with a clear message."""
    if not settings.model:
        return False
    if settings.provider == "ollama":
        try:
            return ms.find_installed(settings.ollama_base_url, settings.model) is not None
        except requests.RequestException:
            return False
    return api_keys.key_for(settings.provider) is not None


def _fraction(done: float, total: float) -> float:
    """A 0..1 progress value, rounded — NiceGUI prints the raw number on
    the bar, and 0.5384615384615384 is not a progress report."""
    return round(done / total, 2) if total else 0.0


def _format_duration(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}m{secs:02d}s"


def _render_rows(container, rows: list[tuple[str, str]]) -> None:
    """A label: value list, rebuilt in place — same clear-and-refill pattern
    the queue and history containers use, so a value that changes every tick
    doesn't need its own widget handle threaded through."""
    container.clear()
    with container:
        for label, value in rows:
            with ui.row().classes("items-baseline gap-2"):
                ui.label(f"{label}:").classes("text-sm text-weight-medium")
                ui.label(value).classes("text-sm")


def _history_label(entry: dict) -> str:
    outcome = "stopped by user" if entry["stopped_by_user"] else f"exit {entry['exit_code']}"
    fs = entry.get("final_status") or {}
    vault = entry.get("vault")  # absent in history written before per-job vault support
    vault_prefix = f"[{vault}] " if vault else ""
    base = f"{vault_prefix}{entry['out']} {entry['only_globs']} — {outcome}"
    if fs.get("quote_match_rate") is None:
        return base
    return (
        f"{base}, {fs.get('done', '?')}/{fs.get('total', '?')} units, "
        f"quarantined {fs.get('quarantined', '?')}, quote-match {fs['quote_match_rate']:.1%}"
    )


async def _render_alias_check_results(
    container: ui.column, results: list[dict], groups_path: Path,
    on_applied: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Renders one card per alias_merge.check_names() result — shared by
    step 3's alias check and "Run all steps"
    step. `on_applied`, when given, is awaited once merges are settled
    (even if none needed confirming), so a caller mid-sequence — like
    can continue on to the next stage."""
    container.clear()
    proposed_rows = []
    with container:
        with ui.column().classes("w-full gap-4").style("max-height: 600px; overflow-y: auto;"):
            for r in results:
                with ui.card().classes("w-full"):
                    if r["status"] == "already_known":
                        ui.label(f'"{r["name"]}" — already known as "{r["matched"]}", nothing to do.')
                    elif r["status"] == "no_candidates":
                        ui.label(f'"{r["name"]}" — no similar known name found; will be its own entity.')
                    elif r["status"] == "error":
                        ui.label(f'"{r["name"]}" — check failed: {r["error"]}').classes("text-red")
                    else:  # proposed
                        ui.label(f'"{r["name"]}"').classes("font-semibold")
                        for c in r["candidates"]:
                            ui.label(f'  {c["canonical_name"]} — known as: {", ".join(c["aliases"])}')
                        proposal = f'merge into "{r["matched"]}"' if r["matched"] else "no match"
                        ui.label(
                            f'Model proposal: {proposal} ({r["confidence"]} confidence) — {r["reasoning"]}'
                        ).classes("text-sm italic")
                        options = [AR_NO_MERGE] + [c["canonical_name"] for c in r["candidates"]]
                        select = ui.select(options, value=r["matched"] or AR_NO_MERGE, label="Decision")
                        proposed_rows.append({"name": r["name"], "select": select})

        if proposed_rows:
            async def apply_merges():
                applied = 0
                for row in proposed_rows:
                    if row["select"].value != AR_NO_MERGE:
                        am.apply_merge(groups_path, row["select"].value, row["name"])
                        applied += 1
                ui.notify(f"Applied {applied} merge(s) to {groups_path}")
                container.clear()
                if on_applied:
                    await on_applied()

            ui.button("Apply confirmed merges", on_click=apply_merges)
        elif on_applied:
            await on_applied()  # nothing needed confirmation — advance immediately


def _pick_path(initial: str, mode: str, filetypes: list[tuple[str, str]] | None = None) -> str:
    """Opens a native OS file/folder picker on the machine running this
    server process — safe because this dashboard only ever binds to
    127.0.0.1 (see ui.run() below), so the server and the browser viewing
    it are always the same machine. Blocks the calling thread; callers run
    it via run.io_bound()."""
    import tkinter as tk
    from tkinter import filedialog

    start = Path(initial) if initial else None
    if start and start.is_dir():
        initial_dir, initial_file = str(start), ""
    elif start and start.parent.is_dir():
        initial_dir, initial_file = str(start.parent), start.name
    else:
        initial_dir, initial_file = None, ""

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        if mode == "folder":
            return filedialog.askdirectory(initialdir=initial_dir)
        if mode == "save":
            return filedialog.asksaveasfilename(
                initialdir=initial_dir, initialfile=initial_file, filetypes=filetypes or [("All files", "*.*")],
            )
        return filedialog.askopenfilename(initialdir=initial_dir, filetypes=filetypes or [("All files", "*.*")])
    finally:
        root.destroy()


def _path_input(
    label: str, value: str = "", mode: str = "folder",
    filetypes: list[tuple[str, str]] | None = None,
    on_pick: Callable[[], None] | None = None,
) -> ui.input:
    """A ui.input plus a Browse button that opens a native OS picker for it."""
    with ui.row().classes("w-full items-center gap-2 flex-nowrap"):
        inp = ui.input(label, value=value).classes("grow")

        async def browse():
            chosen = await run.io_bound(_pick_path, inp.value, mode, filetypes)
            if chosen:
                inp.value = chosen
                if on_pick:
                    on_pick()

        ui.button(icon="folder_open", on_click=browse).props("flat dense round").tooltip("Browse")
    return inp


# ---------------- UI ----------------

# Capped and centered — without this the dashboard just stretches to fill
# the browser window, which looks absurd on anything above ~1440p.
with ui.column().classes("w-full max-w-5xl mx-auto gap-4"):
    ui.label("World Pipeline Control").classes("text-2xl font-bold")
    model_badge = ui.badge("Active model: checking...").classes("text-sm")

    # Two paths, picked once, for the whole dashboard. Every other path the
    # pipeline touches is derived from the output root (WorldPaths), so
    # there is nothing else to browse for and no two fields that can
    # disagree about where a world lives.
    with ui.card().classes("w-full"):
        # Open by default — it's the first thing to set — but foldable once
        # it is set, since it's then just a banner above every tab. Its
        # header carries the world name, so a folded card still says
        # which world the tabs below are acting on.
        with ui.expansion(WORLD_HEADER, value=True).classes("w-full") as world_expansion:
            ui.label(
                "Where the notes are, and where everything generated goes. Every tab below "
                "works from these two."
            )
            with ui.row().classes("w-full items-center gap-2 flex-nowrap"):
                world_select = ui.select(
                    [], label="Saved worlds", on_change=lambda: load_world(),
                ).classes("grow")
                ui.button("New", icon="add", on_click=lambda: do_world_new()) \
                    .props("flat dense").tooltip("Start a new world — clears the fields below")
                ui.button(icon="delete", on_click=lambda: do_world_remove()) \
                    .props("flat dense round").tooltip("Forget the selected world")

            vault_input = _path_input("Vault folder — the notes to read", on_pick=lambda: on_vault_picked())
            out_input = _path_input("Output folder — everything generated goes here", on_pick=lambda: refresh_paths())

            paths_markdown = ui.markdown("")

            with ui.row().classes("w-full items-end gap-2 flex-nowrap"):
                world_name_input = ui.input(
                    "World name", on_change=lambda: _refresh_world_header(),
                ).classes("grow")
                ui.button("Save world", on_click=lambda: do_world_save())
            ui.label(
                "A new name saves a new world; an existing one updates it. Saved worlds are "
                "also what the Claude desktop app can answer questions about."
            ).classes("text-sm")


    # The main row is the pipeline, in the order you run it. Everything
    # that isn't a step — model setup, querying the finished database,
    # wiring up the desktop app — lives under System.
    with ui.tabs().classes("w-full") as tabs:
        extraction_tab = ui.tab("Extraction")
        build_tab = ui.tab("Build Database")
        system_tab = ui.tab("System")
        readme_tab = ui.tab("Readme")

    with ui.tab_panels(tabs, value=extraction_tab).classes("w-full"):

        # ---------------- Extraction tab ----------------
        with ui.tab_panel(extraction_tab):
            with ui.card().classes("w-full"):
                ui.label("Add a job to the queue").classes("text-lg font-semibold")
                extraction_target_label = ui.label("")

                # A PDF is not a second kind of input to the extractor — it is
                # converted to notes first, and the extractor only ever reads
                # notes. That keeps chunking, heading paths, quote
                # verification and note_context working unchanged, and leaves
                # the converted text on disk where you can check what the
                # model actually read.
                source_type = ui.radio(
                    {"notes": "Notes folder (.md)", "pdf": "PDF sourcebook"},
                    value="notes", on_change=lambda: refresh_source_type(),
                ).props("inline")

                # Which PDF was last converted, and to where. Extraction is
                # blocked until this matches the PDF currently selected —
                # there is nothing for a run to read otherwise.
                pdf_state: dict[str, str | None] = {"pdf": None, "folder": None}

                with ui.card().classes("w-full bg-blue-50") as pdf_card:
                    ui.label("Step 1 — convert the PDF to notes").classes("font-semibold")
                    ui.label(
                        "Writes one note per chapter into a folder inside the vault above, "
                        "then extraction runs over those notes like any others."
                    ).classes("text-sm")
                    pdf_input = _path_input(
                        "PDF file", mode="file", filetypes=[("PDF", "*.pdf")],
                        on_pick=lambda: on_pdf_picked(),
                    )
                    pdf_title_input = ui.input("Book title — names the folder and tags every fact") \
                        .classes("w-full")
                    pdf_pages_row = ui.row().classes("w-full gap-2 flex-nowrap")
                    with pdf_pages_row:
                        pdf_first = ui.number("First page", value=1, format="%d").classes("grow")
                        pdf_last = ui.number("Last page (blank = to the end)", value=None,
                                             format="%d").classes("grow")
                        pdf_offset = ui.number("Page-number offset", value=0, format="%d") \
                            .classes("grow").tooltip(
                                "Added to the PDF page number to get the number printed in the "
                                "book, which differs when there is front matter")
                    pdf_status = ui.label("").classes("text-sm")
                    ui.button("Convert to Markdown", icon="picture_as_pdf",
                              on_click=lambda: do_pdf_convert())
                # use-chips: without it, a multi-select gives no visible feedback at all
                # when you click an option — the value updates but nothing on screen
                # shows what's selected.
                folder_select = ui.select(_vault_folders(_as_path(vault_input.value)), label="Vault folders (--only)", multiple=True) \
                    .classes("w-full").props("use-chips")
                # What this run is extracting. It lands on every fact these
                # notes produce, and this is the only place the distinction
                # is made — nothing downstream can tell canon from account
                # once the run is over.
                layer_select = ui.select(
                    layers.select_options(extractable_only=True),
                    label="These notes are", value=layers.CANON,
                ).classes("w-full")
                schema_select = ui.select(
                    UI_SCHEMAS, label="Schemas (default: all available)", multiple=True,
                ).classes("w-full").props("use-chips")
                dry_run_result = ui.label("")

                def refresh_extraction_target():
                    """Where the next queued job will write. Separate from
                    refresh_folder_options because editing the OUTPUT folder has
                    to update this line without re-scanning the vault — that
                    rescan clears whatever folders are currently selected."""
                    p = _paths(notify=False)
                    extraction_target_label.set_text(
                        f"Extracting into {p.process}" if p else
                        "Set the world's folders at the top of the page."
                    )

                def refresh_folder_options():
                    """Re-scans whatever vault path is currently typed in — the
                    folder list is only ever as current as the last time this ran."""
                    folder_select.set_options(_vault_folders(_as_path(vault_input.value)), value=[])
                    refresh_extraction_target()

                # Registered here rather than next to the fields: both
                # handlers need refresh_folder_options, which needs the
                # folder_select defined just above. Wrapped in lambdas
                # because both are defined further down the module.
                vault_input.on("blur", lambda: on_vault_picked())
                out_input.on("blur", lambda: refresh_paths())

                def _run_dry_run(vault: str, out: str, globs: list[str] | None, schemas: list[str] | None) -> dict:
                    from extraction_pipeline.runner import dry_run
                    s = load_settings(DEFAULT_CONFIG, vault_path=Path(vault), output_path=Path(out))
                    client = make_client(s)
                    return dry_run(s, client, schemas=schemas, only_glob=globs)

                def _extraction_paths() -> world_registry.WorldPaths | None:
                    p = _paths()
                    if p is None:
                        return None
                    if not p.vault.is_dir():
                        ui.notify(f"{p.vault} is not a folder", type="warning")
                        return None
                    return p

                def refresh_source_type() -> None:
                    """Show the conversion step only for a PDF, and move the layer
                    with it: a published sourcebook is almost never the GM's own
                    notes, and a notes folder almost never reference material."""
                    is_pdf = source_type.value == "pdf"
                    pdf_card.set_visibility(is_pdf)
                    if is_pdf and layer_select.value == layers.CANON:
                        layer_select.set_value(layers.REFERENCE)
                    elif not is_pdf and layer_select.value == layers.REFERENCE:
                        layer_select.set_value(layers.CANON)

                def _pdf_ready() -> bool:
                    """Whether the PDF currently selected has been converted.

                    The required step: a run reads notes, so until the book is
                    converted there is literally nothing for it to read. Checked
                    against the current path, not just "a conversion happened",
                    so switching books cannot silently extract the previous one.
                    """
                    if source_type.value != "pdf":
                        return True
                    if pdf_state["folder"] and pdf_state["pdf"] == pdf_input.value:
                        return True
                    ui.notify("Convert the PDF to notes first — step 1 above",
                              type="warning")
                    return False

                def on_pdf_picked() -> None:
                    """Picking a different PDF invalidates the previous conversion,
                    so the queue gate asks for it again rather than extracting the
                    book that happens to still be on disk."""
                    picked = _as_path(pdf_input.value)
                    if picked and not pdf_title_input.value.strip():
                        pdf_title_input.value = picked.stem
                    if pdf_state["pdf"] != pdf_input.value:
                        pdf_state.update(pdf=None, folder=None)
                        pdf_status.set_text("")

                async def do_pdf_convert() -> None:
                    vault = _as_path(vault_input.value)
                    if vault is None or not vault.is_dir():
                        ui.notify("Set a vault folder first — the notes go inside it",
                                  type="warning")
                        return
                    pdf = _as_path(pdf_input.value)
                    if pdf is None or not pdf.is_file():
                        ui.notify("Pick a PDF file", type="warning")
                        return
                    title = (pdf_title_input.value or pdf.stem).strip()
                    out_dir = vault / title
                    pdf_status.set_text(f"converting {pdf.name} — this takes a few seconds...")
                    try:
                        # Blocking and CPU-bound over a whole book; inline it and
                        # the dashboard's websocket drops while it runs.
                        chapters = await run.io_bound(
                            pdf_convert.convert, pdf, out_dir, book_title=title,
                            first_page=int(pdf_first.value or 1),
                            last_page=int(pdf_last.value) if pdf_last.value else None,
                            page_offset=int(pdf_offset.value or 0),
                        )
                    except Exception as e:  # a bad PDF should not take the page down
                        pdf_status.set_text(f"conversion failed: {e}")
                        ui.notify("conversion failed", type="negative")
                        return
                    characters = sum(len(c.markdown) for c in chapters)
                    pdf_state.update(pdf=pdf_input.value, folder=str(out_dir))
                    pdf_status.set_text(
                        f"{len(chapters)} note(s), {characters:,} characters → {out_dir}")
                    # The book is now an ordinary vault folder; select it so the
                    # run is scoped to it rather than the whole vault.
                    folder_select.set_options(_vault_folders(vault), value=[title])
                    ui.notify(f"converted {len(chapters)} chapter(s)")

                async def do_dry_run():
                    p = _extraction_paths()
                    if p is None:
                        return
                    if not _pdf_ready():
                        return
                    globs = [f"{f}/*" for f in folder_select.value] or None
                    schemas = schema_select.value or list(UI_SCHEMAS)
                    provider = PROVIDERS.get(settings.provider, settings.provider)
                    dry_run_result.set_text(f"running dry-run against {provider} ({settings.model})...")
                    # A real dry-run makes a few real, multi-second model calls — never
                    # run that inline on the event loop (it would freeze the whole
                    # dashboard, including the websocket keeping the page connected).
                    # On a paid API those sample calls are billed too.
                    try:
                        result = await run.io_bound(_run_dry_run, str(p.vault), str(p.root), globs, schemas)
                    except ProviderConfigError as e:
                        dry_run_result.set_text(f"can't dry-run: {e}")
                        return
                    dry_run_result.set_text(
                        f"{result['files']} files, {result['projected_calls']} calls, "
                        f"~{result['estimated_total_seconds'] / 60:.1f} min estimated"
                    )
                    do_dry_run.last_estimate = result

                do_dry_run.last_estimate = None

                async def add_to_queue():
                    p = _extraction_paths()
                    if p is None:
                        return
                    if not _pdf_ready():
                        return
                    globs = [f"{f}/*" for f in folder_select.value] or ["*"]
                    schemas = schema_select.value or list(UI_SCHEMAS)
                    qm.add_job(str(p.vault), str(p.root), globs, schemas,
                               dry_run_estimate=do_dry_run.last_estimate, layer=layer_select.value)
                    do_dry_run.last_estimate = None
                    dry_run_result.set_text("")
                    folder_select.set_value([])
                    schema_select.set_value([])
                    await refresh()

                with ui.row():
                    ui.button("Dry run", on_click=do_dry_run)
                    ui.button("Add to queue", on_click=add_to_queue)

                # Notes are the default source, so the conversion step starts
                # hidden rather than flashing on the first render.
                refresh_source_type()

            with ui.card().classes("w-full"):
                ui.label("Active run").classes("text-lg font-semibold")
                # One labelled row per fact rather than one long sentence: this
                # is the card you stare at for hours during a big scan, and the
                # numbers in it change at different rates.
                active_label = ui.label("idle")
                active_rows = ui.column().classes("gap-0")
                active_progress = ui.linear_progress(value=0).classes("w-full")
                async def on_stop():
                    qm.stop_active()
                    await refresh()

                async def on_resume():
                    qm.resume_queue()
                    await refresh()

                with ui.row():
                    stop_button = ui.button("Stop", on_click=on_stop)
                    resume_button = ui.button("Resume queue", on_click=on_resume)

            with ui.card().classes("w-full"):
                ui.label("Queue").classes("text-lg font-semibold")
                queue_container = ui.column().classes("w-full")

            # Collapsed: it grows without bound and is the one thing here
            # you read only when something looks wrong.
            with ui.card().classes("w-full"):
                with ui.expansion("History").classes("w-full"):
                    history_container = ui.column().classes("w-full")

        # ---------------- Build Database tab ----------------
        # Everything between "the notes have been extracted" and "the
        # database is current", in the order it has to happen. Alias review
        # used to be its own tab, which hid the fact that it only works on
        # merged output and has to happen before Combine.
        with ui.tab_panel(build_tab):
            with ui.card().classes("w-full"):
                ui.label("Build Database").classes("text-lg font-semibold")
                ui.label(
                    "Turns what Extraction produced into the world database: merge the "
                    "per-chunk files, settle which names mean the same thing, fold them "
                    "together, and rebuild world.db — all inside the world's output folder."
                )
                fn_schema_select = ui.select(
                    UI_SCHEMAS, label="Schemas to merge (default: all available)", multiple=True,
                ).classes("w-full").props("use-chips")

            with ui.card().classes("w-full"):
                ui.label("Run all steps").classes("font-semibold")
                ui.label(
                    "Runs merge, combine and rebuild in order. Enable the optional alias check "
                    "to check names against the existing database and review proposed matches. Step 2 is not included: "
                    "grouping names is a hand-off you do yourself, and it's only needed on a first "
                    "build or when new names have appeared."
                ).classes("text-sm")
                fn_all_alias_check = ui.checkbox("Run alias check", value=False)
                fn_all_status = ui.label("Ready")
                fn_all_progress = ui.linear_progress(value=0).classes("w-full")
                ui.label("Progress counts stages and work items, not estimated time.").classes("text-xs")
                fn_all_button = ui.button("Run all steps", on_click=lambda: do_run_all())

            with ui.card().classes("w-full"):
                ui.label("1. Merge").classes("font-semibold")
                ui.label(
                    "Extraction writes one file per note per chunk. Merge folds those back "
                    "into one file per note under process/merged/ — everything below reads "
                    "that, so this always runs first."
                ).classes("text-sm")
                fn_merge_status = ui.label("")
                ui.button("Run merge", on_click=lambda: do_merge())

            with ui.card().classes("w-full"):
                ui.label("2. Alias review").classes("font-semibold")
                ui.label(
                    "Decides which of the names in the merged notes are the same character or "
                    "place (a full name, a nickname, a title). The local model is not reliable "
                    "enough for this one judgement call, so you copy the list into Claude or "
                    "ChatGPT and paste the answer back; it's saved as name_groups.json, which "
                    "step 4 uses. Needed on a first build, and again whenever new names show up."
                ).classes("text-sm")
                ar_status_label = ui.label("")
                ui.button("Build the hand-off", on_click=lambda: do_alias_review())
            ar_handoff_column = ui.column().classes("w-full gap-4")

            with ui.card().classes("w-full"):
                ui.label("3. Alias check (optional)").classes("font-semibold")
                ui.label(
                    "For a world that already has a database: checks the names in the merged "
                    "notes against the ones already in it, so a name you've written before "
                    "doesn't become a second entity. It proposes matches and you confirm or "
                    "reject each one. Nothing to do on a first build — there's no database to "
                    "compare against yet."
                ).classes("text-sm")
                fn_check_status = ui.label("")
                ui.button("Collect names & check", on_click=lambda: do_alias_check())
            fn_alias_review_column = ui.column().classes("w-full gap-4")

            with ui.card().classes("w-full"):
                ui.label("4. Combine").classes("font-semibold")
                ui.label(
                    "Applies the name groups: every variant of one name becomes a single entity "
                    "carrying all its facts, written to result/ as one file per schema."
                ).classes("text-sm")
                fn_combine_status = ui.label("")
                ui.button("Run combine", on_click=lambda: do_combine())

            with ui.card().classes("w-full"):
                ui.label("5. Rebuild world.db").classes("font-semibold")
                ui.label(
                    "Rebuilds the database from scratch out of result/, keeping the previous copy "
                    "in backup/. This is the file the Claude desktop app answers from."
                ).classes("text-sm")
                with ui.expansion("Advanced — build from more than one result folder").classes("w-full"):
                    ui.label(
                        "Other result/ folders to fold into the same database: a body of notes "
                        "extracted elsewhere, or an earlier pass still living in its own folder. "
                        "One per line, as PATH or PATH=account — canon is the default. The same "
                        "name in two folders is one entity, with each fact keeping its own layer. "
                        "Saved with the world, so later rebuilds include them without asking."
                    ).classes("text-sm")
                    fn_sources_input = ui.textarea(
                        placeholder="D:\\...\\Player_Journal\\result=account",
                        on_change=lambda: refresh_paths(),
                    ).classes("w-full").props("autogrow")
                fn_build_status = ui.label("")
                ui.button("Rebuild world.db", on_click=lambda: do_build_db())

            def do_alias_review():
                """Step 2: build the copy-paste hand-off for a frontier model.

                A sync click handler: an exception here would be swallowed
                server-side and the button would look inert, so every failure
                has to become visible text instead."""
                global _ar_handoff
                ar_handoff_column.clear()
                p = _paths()
                if p is None:
                    ar_status_label.set_text("Set the world's two folders at the top of the page first.")
                    return
                groups_path = p.name_groups
                root = p.merged
                if not root.is_dir():
                    ar_status_label.set_text(f"{root} doesn't exist yet — run step 1 (Merge) first.")
                    return

                try:
                    _ar_handoff = ar.build_handoff(root, settings.prompts_dir)
                except Exception as e:
                    _ar_handoff = None
                    ar_status_label.set_text(f"Could not build the hand-off: {type(e).__name__}: {e}")
                    return

                if not _ar_handoff["names"]:
                    ar_status_label.set_text(
                        f"No names found under {root} — it has no merged output yet. Run step 1 (Merge) first."
                    )
                    return

                overwrite = "REPLACE" if groups_path.exists() else "be saved to"
                ar_status_label.set_text(
                    f"{len(_ar_handoff['names'])} distinct name(s) found under {root} — "
                    f"saving will {overwrite} {groups_path}"
                )

                with ar_handoff_column:
                    with ui.card().classes("w-full"):
                        ui.label("Copy this into a frontier model chat (Claude, ChatGPT):").classes("font-semibold")
                        ui.textarea(value=_ar_handoff["prompt"]).classes("w-full").props("readonly rows=14")

                    with ui.card().classes("w-full"):
                        ui.label("Paste the model's JSON response back here:").classes("font-semibold")
                        ar_paste_input = ui.textarea(label="Pasted JSON result").classes("w-full").props("rows=14")
                        ar_source_input = ui.input("Which model did you use? (recorded alongside the result)")
                        ar_result_label = ui.label("")

                        def ar_save():
                            try:
                                result = ar.parse_pasted_result(ar_paste_input.value)
                            except ValueError as e:
                                ar_result_label.set_text(f"Error: {e}")
                                ar_result_label.classes(replace="text-red")
                                return
                            target = groups_path
                            target.parent.mkdir(parents=True, exist_ok=True)
                            report = ar.save_name_groups(
                                target, _ar_handoff["names"], result, ar_source_input.value.strip() or "manual",
                            )
                            issues = report["issues"]
                            issue_bits = [f"{k}: {v}" for k, v in issues.items() if v]
                            msg = f"Saved {len(report['groups'])} group(s) to {target}."
                            if issue_bits:
                                msg += " Issues — " + "; ".join(issue_bits)
                            ar_result_label.set_text(msg)
                            ar_result_label.classes(replace="text-green" if not issue_bits else "text-orange")
                            ui.notify("name_groups.json saved")

                        ui.button("Validate & save", on_click=ar_save)

        # ---------------- System tab (setup, queries, desktop-app wiring) ----------------
        # Kept out of the main row: none of these are steps in the pipeline,
        # and mixing them in made the left-to-right order stop meaning anything.
        with ui.tab_panel(system_tab):
            with ui.tabs().classes("w-full") as system_tabs:
                setup_tab = ui.tab("Setup")
                prompts_tab = ui.tab("Prompts")
                query_tab = ui.tab("Query")
                mcp_setup_tab = ui.tab("MCP Setup")

            with ui.tab_panels(system_tabs, value=setup_tab).classes("w-full"):

                # ---------------- Setup tab ----------------
                with ui.tab_panel(setup_tab):
                    with ui.card().classes("w-full"):
                        ui.label("GPU").classes("text-lg font-semibold")
                        gpu_label = ui.label("scanning...")
                        ui.button("Rescan", on_click=lambda: rescan_gpu())

                    with ui.card().classes("w-full"):
                        ui.label("Model").classes("text-lg font-semibold")
                        ui.label("One model — the whole pipeline (extraction, alias review) uses whatever's active here.")
                        current_model_label = ui.label("")

                        # Local runs on your GPU for free; Claude and ChatGPT run on
                        # the provider's servers, need a key, and bill every call.
                        provider_radio = ui.radio(
                            PROVIDERS, value=settings.provider,
                            on_change=lambda: _render_provider_sections(),
                        ).props("inline")

                        # Belongs to the model, not to a run: how many notes are
                        # in flight at once is a property of what's answering.
                        with ui.row().classes("w-full items-center"):
                            concurrency_input = ui.number(
                                "Notes at once", value=settings.concurrency, min=1, max=32, precision=0,
                            ).classes("grow")
                            ui.button("Save", on_click=lambda: do_save_concurrency())
                        concurrency_hint = ui.label("").classes("text-sm")

                        with ui.column().classes("w-full gap-2") as local_section:
                            with ui.row().classes("items-center"):
                                recommend_label = ui.label("")
                                use_recommended_button = ui.button("Use this", on_click=lambda: use_recommended())
                                use_recommended_button.set_visibility(False)

                            ui.label("Pick a model from the list").classes("font-semibold")
                            with ui.row().classes("w-full items-center"):
                                pick_select = ui.select([], label="Installed models").classes("grow")
                                ui.button("Use this", on_click=lambda: use_picked())

                            with ui.row().classes("items-baseline"):
                                ui.label("Install model by tag").classes("font-semibold")
                                ui.link("browse tags", "https://ollama.com/library", new_tab=True).classes("text-sm")
                            with ui.row().classes("w-full items-center"):
                                model_input = ui.input("Model tag (e.g. qwen3:14b, llama3.1:8b)").classes("grow")
                                ui.button("Install", on_click=lambda: install_model())
                            install_progress = ui.linear_progress(value=0).classes("w-full")
                            install_status = ui.label("")

                        with ui.column().classes("w-full gap-2") as api_section:
                            api_key_status = ui.label("")
                            gigachat_hint = ui.label(
                                "GigaChat: paste the Authorization key from your project in "
                                "developers.sber.ru (Studio), not the Client Secret."
                            ).classes("text-sm")
                            # Only names are ever shown: the keys themselves stay
                            # write-only, so a screenshot or a screen share of this
                            # page can't leak one.
                            with ui.row().classes("w-full items-center flex-nowrap"):
                                api_key_select = ui.select(
                                    [], label="Key in use", on_change=lambda: do_select_key(),
                                ).classes("grow")
                                ui.button("Forget", on_click=lambda: do_forget_key()).props("flat") \
                                    .tooltip("Delete the selected key from this computer")
                            with ui.row().classes("w-full items-center flex-nowrap"):
                                api_key_name_input = ui.input(
                                    "Name for this key", placeholder="personal, work, ...",
                                ).classes("w-1/3")
                                api_key_input = ui.input(
                                    "Paste a new key", password=True, password_toggle_button=True,
                                ).classes("grow")
                                ui.button("Save key", on_click=lambda: do_save_key())
                            with ui.row().classes("w-full items-center flex-nowrap"):
                                api_model_select = ui.select([], label="Models this key can use").classes("grow")
                                ui.button("Refresh", on_click=lambda: do_load_models()).props("flat")
                                ui.button("Use this", on_click=lambda: use_api_model())
                            ui.label(
                                "Every call is billed to this key. Switching model also re-extracts every "
                                "note on its next run, since cached results are kept per model — try a dry "
                                "run on one small folder first."
                            ).classes("text-sm text-orange")

                    _recommended_model: str | None = None

                    async def rescan_gpu():
                        global _gpu_info
                        gpu_label.set_text("scanning...")
                        _gpu_info = await run.io_bound(gpu.detect_nvidia_gpu)
                        _render_gpu_and_model()

                    def _render_gpu_and_model():
                        global _recommended_model
                        if _gpu_info:
                            gpu_label.set_text(f"{_gpu_info['name']} — {_gpu_info['vram_gb']} GB VRAM")
                            rec = ms.recommend_model(_gpu_info["vram_gb"])
                            _recommended_model = rec["model"]
                            recommend_label.set_text(
                                f"Recommended for this GPU: {rec['model']} (~{rec['approx_size_gb']} GB, estimate) — {rec['note']}"
                            )
                            use_recommended_button.set_visibility(rec["model"] != settings.model)
                        else:
                            gpu_label.set_text("No NVIDIA GPU detected")
                            recommend_label.set_text("GPU-based recommendation unavailable — nvidia-smi not found.")
                            _recommended_model = None
                            use_recommended_button.set_visibility(False)
                        _refresh_installed_models()

                    def use_recommended():
                        if _recommended_model:
                            model_input.set_value(_recommended_model)

                    def _refresh_installed_models():
                        try:
                            installed = ms.list_installed_models(settings.ollama_base_url)
                        except requests.RequestException:
                            _render_current_model("Ollama unreachable")
                            pick_select.set_options([])
                            return
                        names = [m.get("name", "?") for m in installed]
                        current = next((m for m in installed if m.get("name") == settings.model), None)
                        if current:
                            _render_current_model(f"{current.get('size', 0) / 1e9:.1f} GB, installed")
                        else:
                            _render_current_model("not installed")
                        if not installed and _recommended_model:
                            # nothing's installed, so pre-filling the install field with
                            # the GPU's recommendation can't clobber a live choice
                            model_input.set_value(_recommended_model)
                        # this list IS whatever's actually present in Ollama, not a
                        # curated subset — the picker below just chooses among it
                        pick_select.set_options(names, value=settings.model if settings.model in names else None)

                    def _render_current_model(local_detail: str | None = None):
                        """The active model, which may not be the provider the radio
                        is currently showing — browsing isn't choosing."""
                        label = PROVIDERS.get(settings.provider, settings.provider)
                        detail = f" ({local_detail})" if local_detail and settings.provider == "ollama" else ""
                        current_model_label.set_text(f"Active: {label} · {settings.model}{detail}")

                    def _render_concurrency():
                        # The number is what's saved; the hint follows the radio,
                        # which is what you're looking at while deciding.
                        concurrency_input.set_value(settings.concurrency)
                        provider = provider_radio.value
                        default = ms.DEFAULT_CONCURRENCY[provider]
                        concurrency_hint.set_text(
                            "A local model answers one request at a time — more just queue on the GPU."
                            if provider == "ollama" else
                            "API calls spend their time waiting, so several at once is what makes a "
                            f"big scan take hours instead of days. {default} is a safe start; raise it "
                            "until you start seeing rate-limit errors."
                        )

                    async def do_save_concurrency():
                        global settings
                        value = int(concurrency_input.value or 1)
                        await run.io_bound(ms.save_concurrency, DEFAULT_CONFIG, value)
                        settings = load_settings(DEFAULT_CONFIG)
                        ui.notify(f"Extracting {value} note(s) at once — takes effect on the next run")
                        _render_concurrency()

                    async def _apply_model_choice(model: str, provider: str = "ollama"):
                        global settings
                        previous_provider = settings.provider
                        await run.io_bound(ms.save_model_choice, DEFAULT_CONFIG, model, provider)
                        # Switching between a local GPU and an API changes what a
                        # sane concurrency even is, so carry the new provider's
                        # default over rather than leaving the old number behind.
                        if provider != previous_provider:
                            await run.io_bound(ms.save_concurrency, DEFAULT_CONFIG, ms.DEFAULT_CONCURRENCY[provider])
                        settings = load_settings(DEFAULT_CONFIG)
                        ui.notify(f"Now using {PROVIDERS[provider]} · {model} — takes effect on the next run")
                        _render_current_model()
                        _render_concurrency()
                        if provider == "ollama":
                            _render_gpu_and_model()  # re-check status and whether this still differs from the recommendation

                    async def use_picked():
                        if pick_select.value:
                            await _apply_model_choice(pick_select.value, "ollama")

                    async def _render_provider_sections():
                        provider = provider_radio.value
                        local_section.set_visibility(provider == "ollama")
                        api_section.set_visibility(provider != "ollama")
                        gigachat_hint.set_visibility(provider == "gigachat")
                        _render_concurrency()
                        if provider == "ollama":
                            return
                        source = api_keys.key_source(provider)
                        env = api_keys.ENV_VARS[provider]
                        api_key_status.set_text({
                            "environment": f"Using {env} from the environment — it overrides every saved key.",
                            None: "No key yet — paste one below, give it a name, and press Save key.",
                        }.get(source, "Keys are saved on this computer, never in the project folder."))

                        names = await run.io_bound(api_keys.key_names, provider)
                        active = await run.io_bound(api_keys.active_name, provider)
                        # set_options fires on_change; suspending it keeps
                        # repainting the card from writing the store back.
                        global _suspend_key_select
                        _suspend_key_select = True
                        api_key_select.set_options(names, value=active)
                        _suspend_key_select = False
                        api_key_select.set_visibility(bool(names))

                        api_model_select.set_options([], value=None)
                        if source:
                            await do_load_models()

                    async def do_save_key():
                        key = api_key_input.value.strip()
                        name = api_key_name_input.value.strip()
                        if not key:
                            ui.notify("Paste a key first", type="warning")
                            return
                        if not name:
                            ui.notify("Give this key a name, so you can tell it from the others", type="warning")
                            return
                        await run.io_bound(api_keys.save_key, provider_radio.value, name, key)
                        api_key_input.value = ""
                        api_key_name_input.value = ""
                        ui.notify(f"Key {name!r} saved on this computer and selected")
                        await _render_provider_sections()

                    async def do_select_key():
                        if _suspend_key_select or not api_key_select.value:
                            return
                        await run.io_bound(api_keys.select_key, provider_radio.value, api_key_select.value)
                        ui.notify(f"Using key {api_key_select.value!r}")
                        await _render_provider_sections()

                    async def do_forget_key():
                        name = api_key_select.value
                        if not name:
                            ui.notify("No saved key to forget", type="warning")
                            return
                        await run.io_bound(api_keys.forget_key, provider_radio.value, name)
                        ui.notify(f"Key {name!r} removed")
                        await _render_provider_sections()

                    async def do_load_models():
                        provider = provider_radio.value
                        key = api_keys.key_for(provider)
                        if not key:
                            ui.notify("Save a key first", type="warning")
                            return
                        try:
                            ids = await run.io_bound(list_models, provider, key)
                        except ProviderConfigError as e:
                            api_key_status.set_text(str(e))
                            return
                        if settings.provider == provider and settings.model in ids:
                            preferred = settings.model
                        elif provider == "anthropic" and "claude-opus-5" in ids:
                            preferred = "claude-opus-5"
                        elif provider == "openai" and "gpt-6-luna" in ids:
                            preferred = "gpt-6-luna"
                        elif provider == "gigachat" and "GigaChat-2-Max" in ids:
                            preferred = "GigaChat-2-Max"
                        else:
                            preferred = None
                        api_model_select.set_options(ids, value=preferred)

                    async def use_api_model():
                        if not api_model_select.value:
                            ui.notify("Pick a model first", type="warning")
                            return
                        await _apply_model_choice(api_model_select.value, provider_radio.value)

                    async def install_model():
                        model = model_input.value.strip()
                        if not model:
                            return
                        if not installer.start(settings.ollama_base_url, model):
                            ui.notify("An install is already running", type="warning")

                # ---------------- Query tab (thin wrapper over the world_index CLI) ----------------
                with ui.tab_panel(query_tab):
                    with ui.card().classes("w-full"):
                        ui.label("Query").classes("text-lg font-semibold")
                        ui.label(
                            "For checking what actually landed in the database after a rebuild — real "
                            "questions are easier to ask in the Claude desktop app (see MCP Setup). "
                            "The same 9 world_index CLI commands (who, facts, search, related, "
                            "threads, timeline, where, unexecuted, list), run straight against "
                            "world.db. Use \"list\" to browse entities when you don't have an exact "
                            "name to search for; give Id instead of Name to resolve a specific "
                            "candidate from an earlier result."
                        )
                        q_command_select = ui.select(list(qd.COMMAND_FIELDS), label="Command", value="who").classes("w-full")

                        with ui.expansion("What does this command do?", icon="help").classes("w-full") as q_help:
                            q_help_markdown = ui.markdown("")

                        q_fields = {
                            "name": ui.input("Name"),
                            "id": ui.number("Id (skip Name, resolve directly)", value=None),
                            "text": ui.input("Search text"),
                            "kind": ui.select(
                                {None: "(any)", "character": "character", "location": "location", "event": "event", "thread": "thread"},
                                label="Kind", value=None,
                            ),
                            "layer": ui.select(
                                {None: "(any)", "plan": "plan", "canon": "canon",
                                 "account": "account", "reference": "reference"},
                                label="Layer", value=None,
                            ),
                            "limit": ui.number("Limit", value=20, format="%d"),
                            "offset": ui.number("Offset (skip this many — next page)", value=0, format="%d"),
                            "since": ui.input("Since (episode order)"),
                            "depth": ui.number("Depth", value=1, format="%d"),
                            "status": ui.input("Status"),
                            "stale_since": ui.input("Stale since (episode order)"),
                            "entity": ui.input("Entity (optional filter)"),
                            "entity_id": ui.number("Entity id (optional filter, instead of Entity)", value=None),
                            "from_": ui.input("From (episode order)"),
                            "to": ui.input("To (episode order)"),
                            "quiet": ui.checkbox("Quiet (omit quote text)"),
                            "positions": ui.checkbox("Show chunk:offset keys"),
                            "unverified": ui.checkbox("Include threads whose quote isn't in the note"),
                        }
                        q_json_checkbox = ui.checkbox("Raw JSON (matches --json)")

                        def _update_query_fields():
                            command = q_command_select.value
                            active = set(qd.COMMAND_FIELDS[command]["fields"])
                            for key, widget in q_fields.items():
                                widget.set_visibility(key in active)
                            help_info = qd.COMMAND_HELP[command]
                            q_help_markdown.set_content(f"{help_info['description']}\n\n**Example:** {help_info['example']}")

                        q_command_select.on_value_change(lambda: _update_query_fields())
                        _update_query_fields()

                        q_status_label = ui.label("")
                        ui.button("Run", on_click=lambda: do_query())

                    with ui.card().classes("w-full"):
                        q_output = ui.markdown("")

                # ---------------- Prompts tab (what the model is actually told) ----------------
                with ui.tab_panel(prompts_tab):
                    with ui.card().classes("w-full"):
                        ui.label("Prompts").classes("text-lg font-semibold")
                        ui.label(
                            "The instructions each extraction pass sends to the model, one file per "
                            "schema. Editing one changes what future runs extract — and the version "
                            "line decides whether they re-extract at all: a note is re-read only when "
                            "its cache key changes, and the prompt version is part of that key. Every "
                            "save archives the text it replaced, so nothing is edited away for good."
                        ).classes("text-sm")
                        with ui.row().classes("w-full items-center flex-nowrap"):
                            prompt_select = ui.select(
                                [], label="Prompt", on_change=lambda: load_prompt_text(),
                            ).classes("grow")
                            prompt_version_label = ui.label("").classes("text-sm")
                        prompt_editor = ui.textarea().classes("w-full").props("autogrow input-class=font-mono")
                        prompt_status = ui.label("").classes("text-sm")
                        with ui.row().classes("items-center"):
                            ui.button("Save", on_click=lambda: do_prompt_save())
                            ui.button("Bump version & save", on_click=lambda: do_prompt_save(bump=True)) \
                                .tooltip("Give it the next patch version, so the next run re-extracts with it")
                            ui.button("Reload", on_click=lambda: load_prompt_text()).props("flat") \
                                .tooltip("Throw away unsaved edits and re-read the file")

                    with ui.card().classes("w-full"):
                        ui.label("Earlier versions").classes("font-semibold")
                        ui.label(
                            "Every save and every restore archives the text it replaced. Restoring is "
                            "itself undoable for the same reason."
                        ).classes("text-sm")
                        with ui.row().classes("w-full items-center flex-nowrap"):
                            prompt_backup_select = ui.select([], label="Archived copy").classes("grow")
                            ui.button("Preview", on_click=lambda: do_prompt_preview()).props("flat")
                            ui.button("Restore", on_click=lambda: do_prompt_restore())
                        prompt_backup_status = ui.label("").classes("text-sm")

                    def _prompts_dir() -> Path:
                        return settings.prompts_dir

                    def refresh_prompt_list():
                        names = pstore.list_prompts(_prompts_dir())
                        prompt_select.set_options(names, value=prompt_select.value or (names[0] if names else None))
                        load_prompt_text()

                    def refresh_prompt_backups():
                        name = prompt_select.value
                        _prompt_backups.clear()
                        if not name:
                            prompt_backup_select.set_options([], value=None)
                            return
                        for entry in pstore.list_backups(_prompts_dir(), name):
                            label = f"{entry['saved_at']} — was version {entry['version']}"
                            _prompt_backups[label] = entry["path"]
                        prompt_backup_select.set_options(list(_prompt_backups), value=None)
                        prompt_backup_status.set_text(
                            f"{len(_prompt_backups)} archived copy(ies)" if _prompt_backups
                            else "No archived copies yet — the first save makes one."
                        )

                    def load_prompt_text():
                        name = prompt_select.value
                        if not name:
                            return
                        text = pstore.read_prompt(_prompts_dir(), name)
                        prompt_editor.value = text
                        prompt_version_label.set_text(f"version {pstore.prompt_version(text) or '?'}")
                        prompt_status.set_text(f"{_prompts_dir() / (name + '.md')}")
                        refresh_prompt_backups()

                    async def do_prompt_save(bump: bool = False):
                        name = prompt_select.value
                        if not name:
                            return
                        text = prompt_editor.value
                        if bump:
                            current = pstore.prompt_version(text)
                            if not current:
                                ui.notify("This prompt has no version: line to bump", type="warning")
                                return
                            text = pstore.set_version(text, pstore.bump_patch(current))
                        try:
                            report = await run.io_bound(pstore.save_prompt, _prompts_dir(), name, text)
                        except ValueError as e:
                            prompt_status.set_text(str(e))
                            ui.notify(str(e), type="negative")
                            return
                        prompt_editor.value = text
                        prompt_version_label.set_text(f"version {report['version']}")
                        if report["version_changed"]:
                            prompt_status.set_text(
                                f"Saved as version {report['version']} (was {report['previous_version']}). "
                                f"Every note will be re-extracted on the next run — that is the whole vault, "
                                f"and on a paid model it is billed again."
                            )
                        else:
                            prompt_status.set_text(
                                f"Saved, version still {report['version']}. Notes already extracted keep their "
                                f"current results — only notes that change will use this text. Use "
                                f"'Bump version & save' to re-extract everything with it."
                            )
                        ui.notify(f"{name}.md saved")
                        refresh_prompt_backups()

                    def do_prompt_preview():
                        path = _prompt_backups.get(prompt_backup_select.value)
                        if not path:
                            ui.notify("Pick an archived copy first", type="warning")
                            return
                        prompt_editor.value = Path(path).read_text(encoding="utf-8")
                        prompt_backup_status.set_text(
                            f"Showing {path.name} — it is NOT saved yet; press Restore to keep it, "
                            f"or Reload to go back to the current text."
                        )

                    async def do_prompt_restore():
                        name = prompt_select.value
                        path = _prompt_backups.get(prompt_backup_select.value)
                        if not (name and path):
                            ui.notify("Pick an archived copy first", type="warning")
                            return
                        report = await run.io_bound(pstore.restore_backup, _prompts_dir(), name, path)
                        load_prompt_text()
                        prompt_backup_status.set_text(
                            f"Restored {path.name} — now version {report['version']}."
                            + ("" if report["version_changed"] else
                               " The version is unchanged, so already-extracted notes keep their results.")
                        )
                        ui.notify(f"{name}.md restored")

                    ui.timer(0.1, refresh_prompt_list, once=True)

                # ---------------- MCP Setup tab (Claude desktop app integration) ----------------
                with ui.tab_panel(mcp_setup_tab):
                    with ui.card().classes("w-full"):
                        ui.label("Worlds").classes("text-lg font-semibold")
                        ui.label(
                            "Every world the MCP server can answer questions about — the ones saved at "
                            "the top of this page. With more than one, ask it to select_world(name) at "
                            f"the start of a conversation. Stored in {world_registry.registry_path()}."
                        )
                        worlds_column = ui.column().classes("w-full gap-2")

                    with ui.card().classes("w-full"):
                        ui.label("MCP Setup").classes("text-lg font-semibold")
                        ui.label(
                            "Registers the world_index MCP server with the Claude desktop app, so world "
                            "questions can be answered there in plain chat, no terminal — the same queries as "
                            "the Query tab and the 'world' Claude Code skill. See world_index/MCP_README.md."
                        )
                        mcp_config_input = _path_input(
                            "Claude desktop config file", value=str(mcps.default_config_path()),
                            mode="save", filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
                        )
                        ui.label(
                            "The server reads the world list above, so there's no database path to set "
                            "here — it picks whichever world the conversation selects."
                        ).classes("text-sm")

                        ui.label("This entry will be merged in (other servers already configured are left alone):").classes("font-semibold")
                        mcp_preview = ui.markdown("")
                        mcp_status_label = ui.label("")

                        with ui.row():
                            ui.button("Check status", on_click=lambda: do_mcp_check())
                            ui.button("Install / update", on_click=lambda: do_mcp_install())

        # ---------------- Readme tab ----------------
        with ui.tab_panel(readme_tab):
            with ui.card().classes("w-full"):
                ui.label("Readme").classes("text-lg font-semibold")
                ui.markdown(README_TEXT)


def _fn_paths() -> world_registry.WorldPaths | None:
    """The world's paths, once its process/ folder actually exists —
    every Build Database step works on extraction output."""
    p = _paths()
    if p is None:
        return None
    if not p.process.is_dir():
        ui.notify(f"{p.process} not found — run extraction first", type="warning")
        return None
    return p


async def do_merge():
    p = _fn_paths()
    if p is None:
        return
    schemas = fn_schema_select.value or list(UI_SCHEMAS)
    fn_merge_status.set_text("merging...")
    written = await run.io_bound(merge_mod.merge_all, p.process, schemas)
    fn_merge_status.set_text(f"merged {len(written)} note/schema group(s) into {p.merged}")


async def do_alias_check():
    p = _fn_paths()
    if p is None:
        return
    if not p.name_groups.is_file():
        ui.notify(f"{p.name_groups} not found — build it in step 2 (Alias review) first", type="warning")
        return
    if not p.db.is_file():
        ui.notify(
            f"{p.db} doesn't exist yet — on a first run there's nothing to check against, "
            f"skip to Combine", type="warning",
        )
        return
    if not p.merged.is_dir():
        ui.notify(f"{p.merged} not found — run merge first", type="warning")
        return

    fn_check_status.set_text("collecting names...")
    names = await run.io_bound(lambda: sorted(ln.collect_names(p.merged)))
    if not names:
        fn_check_status.set_text("no names found under merged/ — nothing to check")
        fn_alias_review_column.clear()
        return

    client = _client_or_notify()
    if client is None:
        fn_check_status.set_text("stopped: the active model isn't usable — see System → Setup")
        return
    fn_check_status.set_text(f"checking {len(names)} name(s)...")
    results = await run.io_bound(am.check_names, names, p.db, settings, client)
    fn_check_status.set_text(f"{len(results)} name(s) checked")

    async def _on_applied():
        fn_check_status.set_text(f"{len(results)} name(s) checked — alias review done, proceed to Combine")

    await _render_alias_check_results(fn_alias_review_column, results, p.name_groups, on_applied=_on_applied)


async def do_combine():
    p = _fn_paths()
    if p is None:
        return
    if not p.merged.is_dir():
        ui.notify(f"{p.merged} not found — run merge first", type="warning")
        return
    if not p.name_groups.is_file():
        ui.notify(f"{p.name_groups} not found — build it in step 2 (Alias review) first", type="warning")
        return
    fn_combine_status.set_text("combining...")
    written = await run.io_bound(ce.combine_all, p.merged, p.name_groups, p.result)
    fn_combine_status.set_text(f"wrote {len(written)} file(s) to {p.result}")


def _extra_sources() -> list[tuple[Path, str]]:
    """The Advanced list under step 4, as (folder, layer) pairs. One per
    line, `PATH` or `PATH=account`; a line that names no layer is canon."""
    sources = []
    for line in (fn_sources_input.value or "").splitlines():
        line = line.strip()
        if not line:
            continue
        path, _, layer = line.rpartition("=")
        if not path or layer not in (world_registry.CANON, world_registry.ACCOUNT):
            path, layer = line, world_registry.CANON
        sources.append((Path(path.strip()), layer))
    return sources


def _build_sources(p: world_registry.WorldPaths | None = None) -> tuple[list[tuple[Path, str]], str]:
    """(every result/ folder to build from, what's missing). The rebuild
    is from scratch, so a folder that isn't there is not merely skipped —
    everything it held disappears from the database."""
    p = p or _paths(notify=False)
    candidates = ([(p.result, world_registry.CANON)] if p else []) + _extra_sources()
    sources = [(d, layer) for d, layer in candidates if d.is_dir()]
    missing = ", ".join(f"{d} ({layer})" for d, layer in candidates if not d.is_dir())
    return sources, missing


async def do_build_db():
    p = _paths()
    if p is None:
        return
    sources, missing = _build_sources()
    if not sources:
        ui.notify(f"no result/ folder to build from — run Combine first ({missing})", type="warning")
        return
    if missing:
        ui.notify(f"building without: {missing} — none of it will be in the database", type="warning")
    db_path = p.db
    p.out.mkdir(parents=True, exist_ok=True)
    fn_build_status.set_text("rebuilding world.db...")
    result = await run.io_bound(fn.build_world_db, sources, db_path)
    if result.returncode == 0:
        fn_build_status.set_text(f"rebuilt {db_path}")
        ui.notify("world.db rebuilt")
    else:
        fn_build_status.set_text(f"build failed (exit {result.returncode}): {result.stderr[-2000:]}")
        ui.notify("world.db build failed", type="negative")


def _all_status(text: str) -> None:
    fn_all_status.set_text(f"{text} — elapsed {_format_duration(time.monotonic() - _all_started)}")


def _release_run_all() -> None:
    global _all_running
    _all_running = False
    fn_all_button.enable()
    fn_all_alias_check.enable()


async def _run_all_step(
    number: int, label: str, function, *args,
    report_progress: bool = False, complete_stage: bool = True,
):
    # Worker threads publish only data. The timer updates widgets on the UI loop.
    progress = (0, 0, "")

    def on_progress(done: int, total: int, item: str):
        nonlocal progress
        progress = (done, total, item)

    def refresh_progress():
        done, total, item = progress
        detail = f": {done}/{total} — {item}" if total else ""
        fn_all_progress.set_value(round((number - 1 + (done / total if total else 0)) / _all_stages, 3))
        _all_status(f"Stage {number}/{_all_stages} — {label}{detail}")

    refresh_progress()
    timer = ui.timer(0.1, refresh_progress)
    try:
        kwargs = {"on_progress": on_progress} if report_progress else {}
        result = await run.io_bound(function, *args, **kwargs)
        if complete_stage and getattr(result, "returncode", 0) == 0:
            fn_all_progress.set_value(round(number / _all_stages, 3))
        return result
    finally:
        timer.cancel()


async def do_run_all():
    """Same backend operations as the individual buttons, with alias check opt-in."""
    global _all_running, _all_started, _all_stages
    if _all_running:
        return
    p = _fn_paths()
    if p is None:
        return
    _all_running = True
    _all_started = time.monotonic()
    check_aliases = bool(fn_all_alias_check.value)
    _all_stages = 4 if check_aliases and p.db.is_file() else 3
    fn_all_button.disable()
    fn_all_alias_check.disable()
    fn_all_progress.set_value(0)
    awaiting_review = False
    try:
        schemas = fn_schema_select.value or list(UI_SCHEMAS)
        written = await _run_all_step(1, "Merge note groups", merge_mod.merge_all, p.process, schemas, report_progress=True)
        fn_merge_status.set_text(f"merged {len(written)} note/schema group(s) into {p.merged}")

        if not p.name_groups.is_file():
            _all_status(f"Stopped: {p.name_groups} not found — build it in step 2 (Alias review) first")
            return
        fn_alias_review_column.clear()
        if not check_aliases or not p.db.is_file():
            fn_check_status.set_text(
                "skipped — Run alias check is unchecked" if not check_aliases else
                f"skipped — {p.db} doesn't exist yet, nothing to check against on a first run"
            )
            await _finish_run_all(p)
            return

        names = await _run_all_step(2, "Collect names", lambda: sorted(ln.collect_names(p.merged)), complete_stage=False)
        if not names:
            fn_check_status.set_text("no names found under merged/ — nothing to check")
            await _finish_run_all(p)
            return
        client = _client_or_notify()
        if client is None:
            _all_status("Stopped: the active model isn't usable — see System → Setup")
            return
        results = await _run_all_step(2, "Alias check (names)", am.check_names, names, p.db, settings, client, report_progress=True)
        fn_check_status.set_text(f"{len(results)} name(s) checked")
        proposed = sum(r["status"] == "proposed" for r in results)
        awaiting_review = bool(proposed)
        if proposed:
            _all_status(f"Waiting for your decision on {proposed} alias proposal(s) below — apply confirmed merges to continue")

        async def _on_alias_settled():
            await _finish_run_all(p)

        await _render_alias_check_results(fn_alias_review_column, results, p.name_groups, on_applied=_on_alias_settled)
    except Exception as e:
        awaiting_review = False
        _all_status(f"Stopped: {e}")
        ui.notify(f"Build stopped: {e}", type="negative")
    finally:
        if not awaiting_review:
            _release_run_all()


async def _finish_run_all(p: world_registry.WorldPaths):
    try:
        written = await _run_all_step(_all_stages - 1, "Combine schemas", ce.combine_all, p.merged, p.name_groups, p.result, report_progress=True)
        fn_combine_status.set_text(f"wrote {len(written)} file(s) to {p.result}")

        sources, missing = _build_sources(p)
        if not sources:
            _all_status(f"Stopped: no result/ folder to build from ({missing})")
            return
        if missing:
            fn_build_status.set_text(f"building without: {missing} — none of it will be in the database")

        p.out.mkdir(parents=True, exist_ok=True)
        result = await _run_all_step(_all_stages, f"Rebuild world.db from {len(sources)} source folder(s)", fn.build_world_db, sources, p.db)
        if result.returncode == 0:
            fn_build_status.set_text(f"rebuilt {p.db}")
            _all_status("Done — world.db rebuilt" + (f"; excluded missing sources: {missing}" if missing else ""))
            ui.notify("world.db rebuilt")
        else:
            fn_build_status.set_text(f"build failed (exit {result.returncode}): {result.stderr[-2000:]}")
            _all_status("Stopped: world.db rebuild failed — see step 5 for details")
            ui.notify("world.db build failed", type="negative")
    except Exception as e:
        _all_status(f"Stopped: {e}")
        ui.notify(f"Build stopped: {e}", type="negative")
    finally:
        _release_run_all()


async def do_query():
    p = _paths()
    if p is None:
        return
    db_path = p.db
    if not db_path.is_file():
        ui.notify(f"{db_path} not found — build it first (step 5, Rebuild world.db)", type="warning")
        return
    command = q_command_select.value
    spec = qd.COMMAND_FIELDS[command]

    values = {}
    for key in spec["fields"]:
        widget = q_fields[key]
        if isinstance(widget, ui.checkbox):
            values[key] = widget.value
        elif isinstance(widget, ui.number):
            values[key] = int(widget.value) if widget.value is not None else None
        else:
            values[key] = widget.value
    for key in spec["required"]:
        if not values.get(key):
            ui.notify(f"{key} is required for {command}", type="warning")
            return

    as_json = q_json_checkbox.value
    q_status_label.set_text("running...")
    try:
        text = await run.io_bound(qd.run_query_command, db_path, command, values, as_json)
    except Exception as e:
        q_status_label.set_text(f"error: {e}")
        return
    q_status_label.set_text("")
    q_output.set_content(f"```json\n{text}\n```" if as_json else text)


def _paths(notify: bool = True) -> world_registry.WorldPaths | None:
    """The world's paths. Everything the pipeline needs hangs off the two
    fields at the top of the page; nothing else in the dashboard asks for
    a path."""
    vault, out = _as_path(vault_input.value), _as_path(out_input.value)
    if vault is None or out is None:
        if notify:
            ui.notify("Set the world's vault and output folder at the top of the page", type="warning")
        return None
    return world_registry.WorldPaths(vault, out)


def _refresh_world_header():
    """What the card says when it's folded shut — which world it is."""
    p = _paths(notify=False)
    if p is None:
        world_expansion.set_text(f"{WORLD_HEADER} — not set")
        return
    who = world_name_input.value.strip() or str(p.out)
    world_expansion.set_text(f"{WORLD_HEADER} — {who}")


def refresh_paths():
    """Spells out where everything will be written, so the derived layout
    is visible rather than something you have to know."""
    _refresh_world_header()
    refresh_extraction_target()  # the output folder is half of where a job writes
    p = _paths(notify=False)
    if p is None:
        paths_markdown.set_content("_Set both folders above to see where everything goes._")
        return
    lines = [str(p.out)]
    for tail, what in (
        ("process\\", "extraction output, then merged\\"),
        ("process\\name_groups.json", "name variants"),
        ("result\\", "combined entities"),
        ("world.db", "the database (+ backup\\)"),
    ):
        lines.append(f"  {tail:<26}{what}")
    for extra, layer in _extra_sources():
        lines.append(f"  + {str(extra):<24}extra {layer} results, folded in on rebuild")
    paths_markdown.set_content("```\n" + "\n".join(lines) + "\n```")


def on_vault_picked():
    """Every world here keeps its output in a Context folder inside the
    vault, so offer that rather than making it the fifteenth thing to
    browse for. Only fills a blank field — never overwrites a choice."""
    vault = _as_path(vault_input.value)
    if vault is not None and not out_input.value.strip():
        out_input.value = str(vault / "Context")
    refresh_paths()
    refresh_folder_options()


async def refresh_worlds():
    entries = await run.io_bound(world_registry.load_registry)
    world_select.set_options(sorted(entries))
    worlds_column.clear()
    with worlds_column:
        if not entries:
            ui.label("No worlds saved yet.").classes("text-sm italic")
        for name, entry in sorted(entries.items()):
            paths = world_registry.entry_paths(entry)
            desc = (
                f"{paths.vault} → {paths.out}" if paths
                else f"{world_registry.entry_db(entry)} (database only — open it above and save "
                     f"again to record its folders)"
            )
            with ui.row().classes("w-full items-center gap-2"):
                ui.label(f"{name} — {desc}").classes("grow")
                ui.button(icon="delete", on_click=lambda n=name: do_world_remove(n)).props("flat dense round")


def load_world():
    name = world_select.value
    if not name:
        return
    entry = world_registry.load_registry().get(name)
    if entry is None:
        return
    world_name_input.value = name
    paths = world_registry.entry_paths(entry)
    if paths is None:
        # Registered before the registry stored folders — there's only a
        # database path to go on, so the two fields have to be set by hand.
        ui.notify(
            f"{name!r} was saved before worlds recorded their folders — set both and save it again",
            type="warning",
        )
        return
    vault_input.value, out_input.value = str(paths.vault), str(paths.out)
    extras = (entry.get("sources") or []) if isinstance(entry, dict) else []
    fn_sources_input.value = "\n".join(f"{s['path']}={s.get('layer') or world_registry.CANON}" for s in extras)
    refresh_paths()
    refresh_folder_options()


def do_world_new():
    """A blank slate. Without this, starting a second world means
    clearing by hand every field the selected one filled in — and leaving
    one behind silently points the next run at the wrong folder."""
    world_select.set_value(None)
    for field in (vault_input, out_input, world_name_input, fn_sources_input):
        field.value = ""
    refresh_paths()
    refresh_folder_options()


async def do_world_save():
    p = _paths()
    if p is None:
        return
    name = world_name_input.value.strip()
    if not name:
        ui.notify("Give the world a name to save it under", type="warning")
        return
    sources = [{"path": str(d), "layer": layer} for d, layer in _extra_sources()]
    await run.io_bound(world_registry.add_world, name, p.vault, p.out, sources)
    await refresh_worlds()
    world_select.set_value(name)
    ui.notify(f"Saved world {name!r}")


async def do_world_remove(name: str | None = None):
    name = name or world_select.value
    if not name:
        ui.notify("Pick a saved world to forget", type="warning")
        return
    await run.io_bound(world_registry.remove_world, name)
    if world_select.value == name:
        world_select.set_value(None)
    await refresh_worlds()
    ui.notify(f"Removed world {name!r}")


def _mcp_entry() -> dict:
    # No WORLD_DB: the server reads the registry and the conversation
    # picks a world from it, so baking one database path into the
    # desktop config would only ever be a stale fallback.
    return mcps.build_world_server_entry(None)


def _render_mcp_preview():
    entry = _mcp_entry()
    mcp_preview.set_content(f"```json\n{json.dumps({'world': entry}, indent=2)}\n```")


async def do_mcp_check():
    _render_mcp_preview()
    config_path = Path(mcp_config_input.value)
    entry = _mcp_entry()
    status = await run.io_bound(mcps.describe_status, config_path, entry)
    bits = [f"config file {'found' if status['config_exists'] else 'not found (will be created)'}"]
    if status["other_servers"]:
        bits.append(f"other servers already configured, left alone: {', '.join(status['other_servers'])}")
    if status["world_present"]:
        bits.append("'world' is up to date" if status["up_to_date"] else "'world' is present but out of date")
    else:
        bits.append("'world' is not configured yet")
    mcp_status_label.set_text(" — ".join(bits))


async def do_mcp_install():
    config_path = Path(mcp_config_input.value)
    entry = _mcp_entry()
    await run.io_bound(mcps.install, config_path, entry)
    ui.notify("world MCP server installed — restart Claude Desktop to pick it up")
    await do_mcp_check()


async def refresh():
    qm.poll()

    # A blocking network call directly in a timer callback would freeze
    # the whole event loop — including the websocket keeping the page
    # connected — every single tick. io_bound runs it in a thread instead.
    ok = await run.io_bound(_model_ready)
    model_badge.set_text(f"Active model: {settings.model}" if ok else "Active model: Offline")
    model_badge.classes(replace="text-sm " + ("bg-green" if ok else "bg-red"))

    global _install_was_active
    st = installer.state
    if st["active"]:
        install_status.set_text(f"{st['model']}: {st['status']}")
        install_progress.set_value(_fraction(st["completed"], st["total"]))
    elif _install_was_active:
        # just finished — settle the progress bar and refresh installed status once
        if st["error"]:
            install_status.set_text(f"{st['model']}: failed — {st['error']}")
        else:
            install_status.set_text(f"{st['model']}: {st['status']}")
            install_progress.set_value(1)
            ui.notify(f"{st['model']} installed")
        _refresh_installed_models()
    _install_was_active = st["active"]

    progress = qm.get_active_progress()
    if progress:
        job = progress["job"]
        done, total = progress.get("done", 0), progress.get("total", 0)
        to_process = progress.get("to_process", total)
        relocated = progress.get("relocated", 0)
        relocated_bit = f", {relocated} relocated (moved notes, no re-run)" if relocated else ""
        active_label.set_text(f"{done}/{total} units")
        _render_rows(active_rows, [
            ("Reading", str(job["vault"])),
            ("Writing to", str(job["out"])),
            ("Notes", f"{job['only_globs']} · {(', '.join(job['schemas']) if job.get('schemas') else 'all schemas')}"),
            ("Cache status", f"{to_process} need real work, rest cached{relocated_bit}"),
            ("Run time", _format_duration(progress.get("elapsed_seconds", 0))),
            ("ETA", _format_duration(progress.get("eta_seconds", 0))),
            ("Quote match", f"{progress.get('quote_match_rate', 0):.1%}"),
        ])
        active_progress.set_value(_fraction(done, total))
    else:
        active_label.set_text("idle" + (" (queue paused)" if qm.paused else ""))
        _render_rows(active_rows, [])
        active_progress.set_value(0)
    stop_button.set_visibility(progress is not None)
    resume_button.set_visibility(qm.paused)

    queue_container.clear()
    with queue_container:
        if not qm.queue:
            ui.label("nothing queued")
        for job in qm.queue:
            with ui.row().classes("items-center"):
                est = f" (~{job.dry_run_estimate['estimated_total_seconds']/60:.0f} min)" if job.dry_run_estimate else ""
                ui.label(f"[{job.vault}] {job.out} {job.only_globs} {job.schemas or 'all schemas'}{est}")

                async def on_remove(j=job):
                    qm.remove_job(j.id)
                    await refresh()

                ui.button("Remove", on_click=on_remove).props("flat dense")

    history_container.clear()
    with history_container:
        entries = qm.get_history()
        if not entries:
            ui.label("no finished jobs yet")
        for entry in entries:
            ui.label(_history_label(entry))
            # A crash is the one history line you actually need to read, so the
            # log comes with it rather than being something to go and find.
            if entry.get("log_tail"):
                with ui.expansion("why it stopped").classes("w-full"):
                    ui.label(entry["log_path"]).classes("text-xs")
                    ui.code(entry["log_tail"]).classes("w-full text-xs")


ui.timer(2.0, refresh)  # immediate=True by default — fires once right away too
ui.timer(0.1, rescan_gpu, once=True)  # one GPU scan shortly after page load
ui.timer(0.1, _render_provider_sections, once=True)  # show the active provider's section, load its models
ui.timer(0.1, do_mcp_check, once=True)  # one status check shortly after page load
ui.timer(0.1, refresh_worlds, once=True)  # one registry read shortly after page load
ui.timer(0.1, refresh_paths, once=True)  # show the derived layout (or the prompt for one)


@nicegui_app.on_startup
async def _open_browser_unless_a_tab_is_already_watching():
    """ui.run(show=True) opens a tab on every start, so restarting the
    dashboard with the old tab still open leaves you with two — and the
    dead one looks identical to the live one. A tab left open from the
    previous run reconnects by itself within a second or two, so wait and
    only open one if nothing turned up."""
    await asyncio.sleep(RECONNECT_GRACE_SECONDS)
    if any(client.has_socket_connection for client in Client.instances.values()):
        return
    webbrowser.open(DASHBOARD_URL)


ui.run(title="World Pipeline Control", host=HOST, port=PORT, reload=False, show=False)
