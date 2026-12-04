"""
Local control dashboard for the extraction pipeline: launch/stop runs,
queue up several folders to go unattended, watch live progress, browse
history. Wraps the exact same CLI command you'd type by hand — no
duplicated pipeline logic here. Also hosts the Setup tab (provider, API key
and model).

Run from the project root: python main.py
Or directly: python -m extraction_pipeline.control.app
"""
from __future__ import annotations

import asyncio
import json
import time
import webbrowser
from pathlib import Path
from typing import Awaitable, Callable

from nicegui import Client, run, ui
from nicegui import app as nicegui_app

from world_index import update as world_update
from world_index import worlds as world_registry
from world_index import query_dispatch as qd
from world_index import manage
from world_index import world_types
from extraction_pipeline import alias_merge as am
from extraction_pipeline import alias_review as ar
from extraction_pipeline import api_keys
from extraction_pipeline import combine_entities as ce
from extraction_pipeline import group_names as gn
from extraction_pipeline import layers
from extraction_pipeline import list_names as ln
from extraction_pipeline import merge as merge_mod
from extraction_pipeline import pdf_convert
from extraction_pipeline.config import ensure_local_config, load_settings
from extraction_pipeline.control import finish_note as fn
from extraction_pipeline.control import i18n
from extraction_pipeline.control import lifecycle
from extraction_pipeline.control import screens as sc
from extraction_pipeline.control import mcp_setup as mcps
from extraction_pipeline.control import model_setup as ms
from extraction_pipeline.control import readiness
from extraction_pipeline.control import prompt_store as pstore
from extraction_pipeline.control.queue_manager import QueueManager, REPO_ROOT
from extraction_pipeline.control.i18n import t
from extraction_pipeline.control import world_run as world_run_mod
from extraction_pipeline.providers import PROVIDERS, ProviderConfigError, list_models, make_client
from extraction_pipeline import entity_types

AR_NO_MERGE = "Don't merge (new entity)"
WORLD_HEADER = "World"


def _ui_schemas(p: world_registry.WorldPaths | None) -> list[str]:
    """The passes the dashboard runs for a world: its entity types."""
    registry = entity_types.for_output(p.out) if p else entity_types.defaults()
    return list(registry.schemas)


def _reference_fields(p: world_registry.WorldPaths) -> tuple[str, ...]:
    """The world's link fields: names in them need grouping too."""
    return entity_types.for_output(p.out).reference_fields()


UI_SCHEMAS = _ui_schemas(None)

README_TEXT = """
## Get started

1. Open **Settings**, choose **Claude** or **ChatGPT**, save an API key,
   and select your extraction model. API calls are billed to that provider.
   Keys are saved on this computer, outside the project folder.
2. Press **Create world**, give it a name, and choose your notes folder and
   output folder. The output defaults to a `Context` folder inside your notes.
   Press **Save world**. Use the header selector to switch between saved worlds;
   **Edit world** changes the selected world's name or folders.
3. Open **World**, choose the notes to include and what kind of notes they are,
   then press **Build world**. Leave the folder selection empty for all notes.
4. Once the database is ready, connect your desktop client through
   **System > MCP Setup**, or use **System > Query** to check the results.

## Status at the top

**Active model** shows the extraction model and whether it is available.
**Active World** shows the selected world:

- **Grey — none:** select a saved world or create one.
- **Yellow — world name:** the world is saved but has no extraction results yet.
- **Green — world name:** saved extraction results or a database are available.

Green indicates available world data; it does not mean every note is current
or that the database has been built. Hover over the badge for more detail.
The **World** tab uses **Build world** until a database exists, then **Update world**.
Actions with missing prerequisites stay disabled with a message explaining the next step.

## World: build and update

This is the default workflow for turning Markdown notes into a world your
assistant can explore. Facts keep the type of their source notes: **canon**
(what is true), **account** (what someone recorded or believes), or **reference**
(sourcebook material).

**Build world** and **Update world** run the same five stages:

1. **Extract notes** with your selected extraction model.
2. **Merge notes** to join each note's chunk results.
3. **Group names** automatically with Sol for OpenAI or Opus for Claude.
4. **Combine entities** using those name groups.
5. **Build database** to produce the `world.db` used by your desktop client.

Name grouping requires a Claude or OpenAI API key even when extraction uses
a local model. Existing groups are reused when they cover the extracted names
and their prompt version still matches. Regeneration saves the previous groups
in `name_groups.previous.json`. All generated data stays in the world's output
folder: `process/`, `process/merged/`, `process/name_groups.json`, `result/`, and `world.db`.

**Alias check is not included in Build world or Update world.** Automatic name
grouping resolves variants in the extracted notes. Comparing those names against
the existing database, with your approval of proposed matches, is a separate
optional operation under **Advanced > Build Database**.

The progress card shows the current stage, completed results, and last successful
update. Unchanged extraction work is cached when its model, prompts, and settings
match. The existing database stays available until its replacement is ready;
the previous copy is kept in `backup/`.

If a stage fails, **Resume build** or **Resume update** continues from saved
progress. Changed notes, prompts, or settings restart extraction, which still
reuses its cache. Running individual stages in Advanced invalidates a partial
checkpoint so a later world update starts from extraction.

**Stop** interrupts extraction. During later stages, **Stop after this step**
lets the current operation finish, then stops before the next stage. Finish or
clear the extraction queue in Advanced before starting a full world update.

## Advanced: individual stages and extraction queue

**Extraction** provides folder and schema filters, a dry run to estimate work,
PDF-to-Markdown conversion, and the extraction queue. For a PDF, convert it to
notes before extraction. **Add to queue** schedules extraction only; use
**Resume queue** to start a paused queue. This does not rebuild the database.

**Build Database** exposes Merge, automatic or manual name grouping, optional
Alias check, Combine, and Rebuild world.db. **Run all steps** starts at Merge,
using existing extraction output. Tick **Run alias check** to compare names with
an existing database and review proposed matches before continuing. It is skipped
on a first build because no database exists yet.

Without an API key, use **Build the hand-off** to copy the name-grouping prompt
into Claude or ChatGPT, then paste and validate its JSON response. Additional
result folders can be included through the advanced rebuild options; these are
saved with the world.

## System: models, queries, prompts, and connections

**Setup** selects your extraction provider (Claude or ChatGPT), model, API key,
and concurrency. Automatic name grouping uses the same provider's frontier model.
Changing the extraction model can re-extract notes; try a dry run on a small
folder in Advanced when estimating a new model's cost or speed.

**Query** checks the selected world's finished database. **Prompts** lets you
inspect and edit extraction instructions; their versions affect cache reuse.
Finish or stop an active world update before changing model settings, keys, or prompts.

**MCP Setup** installs the same local world server for **Claude Desktop** or
**ChatGPT desktop / Codex**. Choose your client, review its configuration preview,
press **Install / update**, and restart the client. With multiple saved worlds,
ask your assistant to select one at the start of the conversation (`select_world`).
The local installation option does not set up ChatGPT on the web.
"""

HOST, PORT = "127.0.0.1", 8801
DASHBOARD_URL = f"http://{HOST}:{PORT}"
# How long to let an already-open tab reconnect before deciding there
# isn't one. Local socket reconnects are near-instant; this is slack.
RECONNECT_GRACE_SECONDS = 3.0

DEFAULT_CONFIG = ensure_local_config()
STATE_DIR = Path(__file__).resolve().parent / "_state"

settings = load_settings(DEFAULT_CONFIG)
qm = QueueManager(STATE_DIR)
# "Update world" runs `world_index.cli update` as a child process — one at a
# time, from the World screen or the developer view.
world_run = world_run_mod.shared(STATE_DIR)
# The interface language, remembered between runs.
UI_STATE = STATE_DIR / "ui.json"
i18n.load(UI_STATE)


def _ui_state() -> dict:
    return json.loads(UI_STATE.read_text(encoding="utf-8")) if UI_STATE.is_file() else {}


def do_dark() -> None:
    """Light or dark theme, remembered next to the language."""
    dark.toggle()
    UI_STATE.parent.mkdir(parents=True, exist_ok=True)
    UI_STATE.write_bytes(json.dumps({**_ui_state(), "dark": dark.value}, ensure_ascii=False).encode("utf-8"))

# The name list + prompt built by step 2, held between building the
# hand-off and saving the model's answer back.
_ar_handoff: dict | None = None
# Archived-prompt labels the Prompts tab shows, mapped to their files.
_prompt_backups: dict[str, Path] = {}
# Set while the key picker is being repainted, so its on_change doesn't
# mistake "the list was rebuilt" for "the user chose another key".
_suspend_key_select = False
_all_running = False
_grouping_running = False
_world_running = False
_world_stop_requested = False
_world_stage = 0
_world_editing = False
_world_edit_snapshot: tuple | None = None
_last_model_ready: bool | None = None
_build_readiness_message: str | None = None
_button_readiness_hints: dict[int, str] = {}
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
    """Whether a run could start right now with the active model: a key
    exists. Validating it would be a network call every tick, and a bad key
    already stops a run with a clear message."""
    if not settings.model:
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

# Material 3 baseline colours; the page and the top bar take the M3 surface
# tones, light or dark.
ui.colors(primary="#6750A4", secondary="#625B71", accent="#7D5260",
          positive="#386A20", negative="#B3261E", warning="#8B5000", info="#0061A4")
ui.button.default_props("unelevated no-caps")
ui.card.default_props("flat bordered").default_classes("rounded-xl")
ui.add_css("""
:root { --wi-surface: #FEF7FF; --wi-on-surface: #1D1B20; --wi-bar: #F3EDF7; --wi-hover: rgba(103, 80, 164, 0.08) }
body.body--dark { --wi-surface: #141218; --wi-on-surface: #E6E0E9; --wi-bar: #211F26; --wi-hover: rgba(208, 188, 255, 0.08) }
body { background: var(--wi-surface) }
.q-tab-panels { background: transparent }
body.body--dark { --q-primary: #D0BCFF !important }
.body--dark .q-btn.bg-primary .q-btn__content { color: #381E72 }
.wi-toggle { box-shadow: inset 0 0 0 1px rgba(127, 127, 127, 0.45); border-radius: 999px }
.wi-toggle .q-btn.bg-transparent .q-btn__content { color: var(--wi-on-surface) }
.q-header.wi-bar { background: var(--wi-bar); color: inherit }
.wi-row:hover { background: var(--wi-hover) }
""")
dark = ui.dark_mode(_ui_state().get("dark", False))

with ui.header(elevated=False).classes("wi-bar justify-center py-1"):
    with ui.row().classes("w-full max-w-5xl items-center gap-1 px-4 flex-nowrap"):
        ui.icon("travel_explore", color="primary").classes("text-3xl")
        i18n.bind(ui.label(), "app.title").classes("text-xl font-medium")
        ui.space()
        i18n.bind(ui.button(icon="public", on_click=lambda: show_screen("worlds")).props("flat rounded"), "nav.worlds")
        nav_world_button = ui.button(icon="map", on_click=lambda: show_screen("world")).props("flat rounded")
        nav_world_button.set_visibility(False)
        i18n.bind(ui.button(icon="build", on_click=lambda: show_screen("dev")).props("flat rounded"), "nav.dev")
        language_select = ui.select(
            i18n.LANGUAGES, value=i18n.current(), on_change=lambda e: i18n.set_language(e.value, UI_STATE),
        ).props("dense borderless")
        with ui.button(on_click=lambda: do_dark(), color=None).props("flat round")                 .bind_icon_from(dark, "value", lambda on: "light_mode" if on else "dark_mode"):
            i18n.bind(ui.tooltip(), "nav.dark")
        with ui.button(icon="settings", on_click=lambda: settings_dialog.open(), color=None).props("flat round"):
            i18n.bind(ui.tooltip(), "nav.settings")
        with ui.button(icon="power_settings_new", on_click=lambda: do_quit(), color=None).props("flat round"):
            i18n.bind(ui.tooltip(), "nav.quit")

# Capped and centered — without this the dashboard just stretches to fill
# the browser window, which looks absurd on anything above ~1440p.
with ui.column().classes("w-full max-w-5xl mx-auto gap-4"):
    with ui.dialog() as quit_dialog, ui.card().classes("w-full max-w-lg"):
        quit_title = ui.label("").classes("text-lg font-semibold")
        quit_text = ui.label("").classes("text-sm")
        quit_buttons = ui.row().classes("w-full justify-end")

    with ui.dialog() as settings_dialog:
        with ui.card().classes("w-full max-w-3xl"):
            i18n.bind(ui.label(), "settings.title").classes("text-xl font-semibold")
            i18n.bind(ui.label(), "settings.hint").classes("text-sm")
            ui.label("Extraction and alias checks use this model. Name grouping uses Sol (OpenAI) or Opus (Claude).")
            current_model_label = ui.label("")

            # Claude and ChatGPT need a key and bill every call.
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

            with ui.column().classes("w-full gap-2"):
                api_key_status = ui.label("")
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
            ui.separator()
            connect_rows = ui.column().classes("w-full gap-1")
            with ui.row().classes("w-full justify-end"):
                i18n.bind(ui.button(on_click=lambda: settings_dialog.close()).props("flat"), "settings.close")
    # Read the apps' configs each time the dialog opens, from whichever button.
    settings_dialog.on_value_change(lambda e: render_connect_rows() if e.value else None)

    with ui.dialog() as create_dialog, ui.card().classes("w-full max-w-2xl"):
        i18n.bind(ui.label(), "worlds.create").classes("text-xl font-semibold")
        create_name_input = i18n.bind(ui.input(), "create.name", "label").classes("w-full")
        create_notes_input = i18n.bind(_path_input(""), "create.notes", "label")
        create_out_input = i18n.bind(_path_input(""), "create.out", "label")
        create_status_label = ui.label("").classes("text-sm text-negative")
        with ui.row().classes("w-full justify-end"):
            i18n.bind(ui.button(on_click=lambda: create_dialog.close()).props("flat"), "create.cancel")
            i18n.bind(ui.button(on_click=lambda: do_create_world()), "create.save")

    with ui.dialog() as edit_dialog, ui.card().classes("w-full max-w-2xl"):
        i18n.bind(ui.label(), "edit.title").classes("text-xl font-semibold")
        edit_notes_input = i18n.bind(_path_input(""), "create.notes", "label")
        edit_out_input = i18n.bind(_path_input(""), "create.out", "label")
        edit_move_checkbox = i18n.bind(ui.checkbox(value=True), "edit.move")
        i18n.bind(ui.label(), "edit.hint").classes("text-xs")
        edit_status_label = ui.label("").classes("text-sm text-negative")
        with ui.row().classes("w-full justify-end"):
            i18n.bind(ui.button(on_click=lambda: edit_dialog.close()).props("flat"), "create.cancel")
            i18n.bind(ui.button(on_click=lambda: do_edit_world()), "edit.save")

    with ui.tab_panels(value="worlds").classes("w-full") as screen_panels:
        # ---------------- Worlds screen ----------------
        with ui.tab_panel("worlds"):
            with ui.row().classes("w-full items-center"):
                i18n.bind(ui.label(), "worlds.title").classes("text-2xl")
                ui.space()
                i18n.bind(ui.button(icon="add", on_click=lambda: open_create_dialog()).props("rounded"),
                          "worlds.create")
            world_cards = ui.column().classes("w-full gap-2")

        # ---------------- World screen ----------------
        with ui.tab_panel("world"):
            with ui.column().classes("w-full items-center gap-2 py-12 opacity-60") as ws_none_label:
                ui.icon("map").classes("text-6xl")
                i18n.bind(ui.label(), "world.none").classes("text-base text-center")
            with ui.column().classes("w-full gap-4") as ws_body:
                with ui.card().classes("w-full"):
                    with ui.row().classes("w-full items-start"):
                        with ui.column().classes("gap-0 grow"):
                            ws_title = ui.label("").classes("text-2xl")
                            ws_info = ui.column().classes("gap-0 text-sm opacity-70")
                        with ui.column().classes("gap-2 items-stretch"):
                            i18n.bind(ui.button(icon="category", on_click=lambda: show_screen("entities"))
                                      .props("outline rounded"), "world.types_entities")
                            i18n.bind(ui.button(icon="folder", on_click=lambda: open_edit_dialog())
                                      .props("flat rounded"), "edit.open")
                with ui.card().classes("w-full"):
                    i18n.bind(ui.label(), "notes.title").classes("text-lg font-medium")
                    i18n.bind(ui.label(), "notes.hint").classes("text-sm opacity-70")
                    ws_tree = ui.column().classes("w-full gap-0 max-h-96 overflow-auto")
                    ws_tree_summary = ui.label("").classes("text-sm font-medium")
                    with ui.row().classes("items-center"):
                        ws_update_button = ui.button(icon="public", on_click=lambda: do_world_update(from_screen=True)) \
                            .props("rounded")
                        ws_estimate_button = i18n.bind(
                            ui.button(icon="calculate", on_click=lambda: do_world_estimate()).props("outline rounded"),
                            "world.estimate")
                        ws_stop_button = ui.button(on_click=lambda: do_world_stop()).props("flat rounded color=negative")
                    ws_estimate_label = ui.label("").classes("text-sm")
                    ws_ready_label = ui.label("").classes("text-sm")
                    ws_status_label = ui.label("")
                    ws_progress = ui.linear_progress(value=0, show_value=False).classes("w-full").props("rounded")
                    ws_summary_label = ui.label("").classes("text-sm whitespace-pre-line")

        # ---------------- Types and Entities screen ----------------
        with ui.tab_panel("entities"):
            with ui.row().classes("w-full items-center"):
                te_title = ui.label("").classes("text-xl font-semibold")
                ui.space()
                i18n.bind(ui.button(icon="arrow_back", on_click=lambda: show_screen("world")).props("flat"),
                          "te.back")
            with ui.tabs().classes("w-full") as te_tabs:
                te_types_tab = i18n.bind(ui.tab("types"), "te.types", "label")
                te_entities_tab = i18n.bind(ui.tab("entities"), "te.entities", "label")
            with ui.tab_panels(te_tabs, value="types").classes("w-full"):
                with ui.tab_panel("types"):
                    i18n.bind(ui.label(), "types.hint").classes("text-sm text-orange")
                    te_type_rows = ui.column().classes("w-full gap-1")
                    i18n.bind(ui.label(), "types.add_hint").classes("text-sm")
                with ui.tab_panel("entities"):
                    with ui.row().classes("w-full items-center"):
                        te_search = i18n.bind(ui.input(), "entities.search", "label").classes("grow") \
                            .on("keydown.enter", lambda: render_entities())
                        te_kind = i18n.bind(ui.select({}, value=None), "entities.kind", "label").classes("w-40")
                        i18n.bind(ui.button(icon="search", on_click=lambda: render_entities()), "entities.find")
                    with ui.row().classes("w-full items-start flex-nowrap gap-4"):
                        te_results = ui.column().classes("w-1/3 gap-0")
                        # The card is the CLI's Markdown; its headings sit below the screen's own.
                        te_card = ui.markdown("").classes("grow entity-card")
                        ui.add_css(".entity-card h1 { font-size: 1.4rem; line-height: 1.8rem; margin: 0.5rem 0 }"
                                   ".entity-card h2 { font-size: 1.1rem; line-height: 1.5rem; margin: 0.5rem 0 }")

        # ---------------- Developer mode: the pipeline step by step ----------------
        with ui.tab_panel("dev"):
            with ui.row().classes("w-full items-center gap-2"):
                model_badge = ui.badge("Active model: checking...").classes("text-sm")
                world_badge = ui.badge("Active World: none").classes("text-sm bg-grey-6 text-white")
                with world_badge:
                    world_badge_tooltip = ui.tooltip("Select a saved world or create one.")

            with ui.card().classes("w-full"):
                with ui.row().classes("w-full items-center gap-2"):
                    world_select = ui.select(
                        [], label="World", on_change=lambda: load_world(),
                    ).classes("grow min-w-40")
                    world_create_button = ui.button("Create world", icon="add", on_click=lambda: do_world_new()).props("flat")
                    world_edit_button = ui.button("Edit world", icon="edit", on_click=lambda: do_world_edit()).props("flat").disable()
                world_readiness_label = ui.label("Select a world or create one to continue.").classes("text-sm")

            with ui.dialog().props("persistent") as world_dialog:
                with ui.card().classes("w-full max-w-2xl"):
                    world_dialog_title = ui.label("Create world").classes("text-xl font-semibold")
                    world_fields = ui.column().classes("w-full")
                    def render_world_fields(name="", vault="", out=""):
                        world_fields.clear()
                        with world_fields:
                            world_name_input = ui.input("World name", value=name, on_change=lambda: _refresh_readiness()).classes("w-full")
                            vault_input = _path_input("Notes folder", value=vault, on_pick=lambda: on_vault_picked())
                            out_input = _path_input("Output folder", value=out, on_pick=lambda: refresh_paths())
                            vault_input.on_value_change(lambda: _refresh_readiness())
                            out_input.on_value_change(lambda: _refresh_readiness())
                            vault_input.on("blur", lambda: on_vault_picked())
                            out_input.on("blur", lambda: refresh_paths())
                        return world_name_input, vault_input, out_input
                    world_name_input, vault_input, out_input = render_world_fields()
                    world_form_status = ui.label("Give the world a name.").classes("text-sm")
                    ui.label("Saving under a different name creates another saved world.").classes("text-xs")
                    with ui.expansion("Output details").classes("w-full"):
                        paths_markdown = ui.markdown("")
                    with ui.row().classes("w-full justify-end"):
                        ui.button("Cancel", on_click=lambda: do_world_cancel()).props("flat")
                        world_save_button = ui.button("Save world", on_click=lambda: do_world_save()).disable()


            with ui.tabs().classes("w-full") as tabs:
                world_tab = ui.tab("World")
                advanced_tab = ui.tab("Advanced")
                system_tab = ui.tab("System")
                readme_tab = ui.tab("Help")

            with ui.tab_panels(tabs, value=world_tab).classes("w-full"):
                with ui.tab_panel(world_tab):
                    with ui.card().classes("w-full"):
                        world_action_heading = ui.label("Build your world").classes("text-lg font-semibold")
                        world_description = ui.label("Turn your notes into a world Claude and ChatGPT can explore.")
                        world_notes_label = ui.label("").classes("text-sm break-all")
                        world_folder_select = ui.select([], label="Notes to include", multiple=True).classes("w-full").props("use-chips")
                        ui.label("Leave empty to include all notes. Unchanged work is reused when extraction settings match.").classes("text-xs")
                        world_layer_select = ui.select(layers.select_options(extractable_only=True), label="These notes are", value=layers.CANON).classes("w-full")
                        world_model_label = ui.label("").classes("text-sm")
                        world_ready_label = ui.label("Select a world or create one to continue.").classes("text-sm")
                        with ui.row().classes("items-center"):
                            world_update_button = ui.button("Build world", icon="public", on_click=lambda: do_world_update()).disable()
                            world_stop_button = ui.button("Stop", on_click=lambda: do_world_stop()).props("flat").set_visibility(False)
                        ui.label("PDF conversion, extraction estimates, and individual stages are available in Advanced.").classes("text-xs")
                    with ui.card().classes("w-full"):
                        ui.label("World progress").classes("text-lg font-semibold")
                        world_status_label = ui.label("No update started.")
                        world_progress = ui.linear_progress(value=0).classes("w-full")
                        world_summary_label = ui.label("").classes("text-sm whitespace-pre-line")
                        world_last_update_label = ui.label("").classes("text-xs")

                with ui.tab_panel(advanced_tab):
                    with ui.tabs().classes("w-full") as advanced_tabs:
                        extraction_tab = ui.tab("Extraction")
                        build_tab = ui.tab("Build Database")
                    with ui.tab_panels(advanced_tabs, value=extraction_tab).classes("w-full"):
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
                                    _refresh_readiness()

                                def refresh_folder_options():
                                    """Re-scans whatever vault path is currently typed in — the
                                    folder list is only ever as current as the last time this ran."""
                                    folder_select.set_options(_vault_folders(_as_path(vault_input.value)), value=[])
                                    world_folder_select.set_options(_vault_folders(_as_path(vault_input.value)), value=[])
                                    refresh_extraction_target()

                                # Registered here rather than next to the fields: both
                                # handlers need refresh_folder_options, which needs the
                                # folder_select defined just above. Wrapped in lambdas
                                # because both are defined further down the module.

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

                                def refresh_source_type(update_readiness: bool = True) -> None:
                                    """Show the conversion step only for a PDF, and move the layer
                                    with it: a published sourcebook is almost never the GM's own
                                    notes, and a notes folder almost never reference material."""
                                    is_pdf = source_type.value == "pdf"
                                    pdf_card.set_visibility(is_pdf)
                                    if is_pdf and layer_select.value == layers.CANON:
                                        layer_select.set_value(layers.REFERENCE)
                                    elif not is_pdf and layer_select.value == layers.REFERENCE:
                                        layer_select.set_value(layers.CANON)
                                    if update_readiness:
                                        _refresh_readiness()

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
                                    _refresh_readiness()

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
                                    _refresh_readiness()
                                    ui.notify(f"converted {len(chapters)} chapter(s)")

                                async def do_dry_run():
                                    p = _extraction_paths()
                                    if p is None:
                                        return
                                    if not _pdf_ready():
                                        return
                                    globs = [f"{f}/*" for f in folder_select.value] or None
                                    schemas = schema_select.value or _ui_schemas(p)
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
                                    if _world_running:
                                        return
                                    p = _extraction_paths()
                                    if p is None:
                                        return
                                    if not _pdf_ready():
                                        return
                                    globs = [f"{f}/*" for f in folder_select.value] or ["*"]
                                    schemas = schema_select.value or _ui_schemas(p)
                                    world_update.invalidate(p)
                                    qm.add_job(str(p.vault), str(p.root), globs, schemas,
                                               dry_run_estimate=do_dry_run.last_estimate, layer=layer_select.value)
                                    do_dry_run.last_estimate = None
                                    dry_run_result.set_text("")
                                    folder_select.set_value([])
                                    schema_select.set_value([])
                                    await refresh()

                                with ui.row():
                                    dry_run_button = ui.button("Dry run", on_click=do_dry_run).disable()
                                    add_queue_button = ui.button("Add to queue", on_click=add_to_queue).disable()

                                # Notes are the default source, so the conversion step starts
                                # hidden rather than flashing on the first render.
                                refresh_source_type(update_readiness=False)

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
                                    if _world_running:
                                        return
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
                                    "Runs merge, name grouping, combine and rebuild in order. Name grouping uses "
                                    "Sol with an OpenAI key or Opus with a Claude key, billed to that key. Existing "
                                    "groups are reused when they cover all names. Without an API key, complete "
                                    "the manual hand-off in step 2 first. Enable the optional alias check to "
                                    "review matches against the existing database."
                                ).classes("text-sm")
                                fn_all_alias_check = ui.checkbox("Run alias check", value=False)
                                fn_all_status = ui.label("Select a world or create one to continue.")
                                fn_all_progress = ui.linear_progress(value=0).classes("w-full")
                                ui.label("Progress counts stages and work items, not estimated time.").classes("text-xs")
                                fn_all_button = ui.button("Run all steps", on_click=lambda: do_run_all()).disable()

                            with ui.card().classes("w-full"):
                                ui.label("1. Merge").classes("font-semibold")
                                ui.label(
                                    "Extraction writes one file per note per chunk. Merge folds those back "
                                    "into one file per note under process/merged/ — everything below reads "
                                    "that, so this always runs first."
                                ).classes("text-sm")
                                fn_merge_status = ui.label("")
                                fn_merge_button = ui.button("Run merge", on_click=lambda: do_merge()).disable()

                            with ui.card().classes("w-full"):
                                ui.label("2. Alias review").classes("font-semibold")
                                ui.label(
                                    "Decides which of the names in the merged notes are the same character or "
                                    "place (a full name, a nickname, a title). With an API key, Run all steps "
                                    "does this automatically using Sol (OpenAI) or Opus (Claude). You can also "
                                    "run it here. Without an API key, copy the hand-off into Claude or ChatGPT "
                                    "and paste the answer back. Previous groups are backed up when regenerated."
                                ).classes("text-sm")
                                ar_status_label = ui.label("")
                                ar_auto_button = ui.button("Group names automatically", on_click=lambda: do_auto_alias_review()).disable()
                                ar_manual_button = ui.button("Build the hand-off", on_click=lambda: do_alias_review()).disable()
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
                                fn_check_button = ui.button("Collect names & check", on_click=lambda: do_alias_check()).disable()
                            fn_alias_review_column = ui.column().classes("w-full gap-4")

                            with ui.card().classes("w-full"):
                                ui.label("4. Combine").classes("font-semibold")
                                ui.label(
                                    "Applies the name groups: every variant of one name becomes a single entity "
                                    "carrying all its facts, written to result/ as one file per schema."
                                ).classes("text-sm")
                                fn_combine_status = ui.label("")
                                fn_combine_button = ui.button("Run combine", on_click=lambda: do_combine()).disable()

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
                                fn_build_button = ui.button("Rebuild world.db", on_click=lambda: do_build_db()).disable()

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
                                    _ar_handoff = ar.build_handoff(root, settings.prompts_dir, _reference_fields(p))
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
                                            if _world_running:
                                                return
                                            world_update.invalidate(p)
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
                                ui.label("Model and API keys are in Settings, in the header.")
                                ui.button("Open Settings", icon="settings", on_click=lambda: settings_dialog.open())

                            def _render_current_model():
                                """The active model, which may not be the provider the radio
                                is currently showing — browsing isn't choosing."""
                                label = PROVIDERS.get(settings.provider, settings.provider)
                                current_model_label.set_text(f"Active: {label} · {settings.model}")

                            def _render_concurrency():
                                # The number is what's saved; the hint follows the radio,
                                # which is what you're looking at while deciding.
                                concurrency_input.set_value(settings.concurrency)
                                provider = provider_radio.value
                                default = ms.DEFAULT_CONCURRENCY[provider]
                                concurrency_hint.set_text(
                                    "API calls spend their time waiting, so several at once is what makes a "
                                    f"big scan take hours instead of days. {default} is a safe start; raise it "
                                    "until you start seeing rate-limit errors."
                                )

                            async def do_save_concurrency():
                                if _world_running:
                                    ui.notify("Finish or stop the world update before changing model settings, keys, or prompts.", type="warning")
                                    return
                                global settings
                                value = int(concurrency_input.value or 1)
                                await run.io_bound(ms.save_concurrency, DEFAULT_CONFIG, value)
                                settings = load_settings(DEFAULT_CONFIG)
                                ui.notify(f"Extracting {value} note(s) at once — takes effect on the next run")
                                _render_concurrency()

                            async def _apply_model_choice(model: str, provider: str):
                                if _world_running:
                                    ui.notify("Finish or stop the world update before changing model settings, keys, or prompts.", type="warning")
                                    return
                                global settings
                                previous_provider = settings.provider
                                await run.io_bound(ms.save_model_choice, DEFAULT_CONFIG, model, provider)
                                # Providers differ in what a sane concurrency is, so carry
                                # the new provider's default over rather than leaving the
                                # old number behind.
                                if provider != previous_provider:
                                    await run.io_bound(ms.save_concurrency, DEFAULT_CONFIG, ms.DEFAULT_CONCURRENCY[provider])
                                settings = load_settings(DEFAULT_CONFIG)
                                ui.notify(f"Now using {PROVIDERS[provider]} · {model} — takes effect on the next run")
                                _render_current_model()
                                _render_concurrency()

                            async def _render_provider_sections():
                                provider = provider_radio.value
                                _render_concurrency()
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
                                if _world_running:
                                    ui.notify("Finish or stop the world update before changing model settings, keys, or prompts.", type="warning")
                                    return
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
                                if _world_running:
                                    ui.notify("Finish or stop the world update before changing model settings, keys, or prompts.", type="warning")
                                    return
                                if _suspend_key_select or not api_key_select.value:
                                    return
                                await run.io_bound(api_keys.select_key, provider_radio.value, api_key_select.value)
                                ui.notify(f"Using key {api_key_select.value!r}")
                                await _render_provider_sections()

                            async def do_forget_key():
                                if _world_running:
                                    ui.notify("Finish or stop the world update before changing model settings, keys, or prompts.", type="warning")
                                    return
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
                                else:
                                    preferred = None
                                api_model_select.set_options(ids, value=preferred)

                            async def use_api_model():
                                if not api_model_select.value:
                                    ui.notify("Pick a model first", type="warning")
                                    return
                                await _apply_model_choice(api_model_select.value, provider_radio.value)

                        # ---------------- Query tab (thin wrapper over the world_index CLI) ----------------
                        with ui.tab_panel(query_tab):
                            with ui.card().classes("w-full"):
                                ui.label("Query").classes("text-lg font-semibold")
                                ui.label(
                                    "For checking what actually landed in the database after a rebuild — real "
                                    "questions are easier to ask in the Claude desktop app (see MCP Setup). "
                                    "The same 8 world_index CLI commands (who, facts, search, related, "
                                    "timeline, where, unexecuted, list), run straight against "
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
                                        {None: "(any)", "character": "character", "location": "location", "item": "item", "faction": "faction", "event": "event"},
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
                                    "entity": ui.input("Entity (optional filter)"),
                                    "entity_id": ui.number("Entity id (optional filter, instead of Entity)", value=None),
                                    "from_": ui.input("From (episode order)"),
                                    "to": ui.input("To (episode order)"),
                                    "quiet": ui.checkbox("Quiet (omit quote text)"),
                                    "positions": ui.checkbox("Show chunk:offset keys"),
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
                                q_readiness_label = ui.label("").classes("text-sm")
                                q_run_button = ui.button("Run", on_click=lambda: do_query()).disable()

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
                                if _world_running:
                                    ui.notify("Finish or stop the world update before changing model settings, keys, or prompts.", type="warning")
                                    return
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
                                if _world_running:
                                    ui.notify("Finish or stop the world update before changing model settings, keys, or prompts.", type="warning")
                                    return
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

                        # ---------------- MCP Setup tab (desktop integrations) ----------------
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
                                    "Registers the same local world_index MCP server with Claude Desktop or "
                                    "ChatGPT desktop / Codex, so world "
                                    "questions can be answered there in plain chat, no terminal — the same queries as "
                                    "the Query tab and the 'world' Claude Code skill. See world_index/MCP_README.md."
                                )
                                mcp_client_select = ui.select(
                                    mcps.CLIENTS, value="claude", label="Connect to",
                                    on_change=lambda: do_mcp_client_change(),
                                ).classes("w-full")
                                mcp_config_input = _path_input(
                                    "Client config file", value=str(mcps.default_config_path()),
                                    mode="save", filetypes=[("Config files", "*.json *.toml"), ("All files", "*.*")],
                                )
                                ui.label(
                                    "ChatGPT desktop uses the shared Codex config, so installing there also "
                                    "enables this server in Codex. ChatGPT on the web needs a separate "
                                    "plugin/tunnel connection and does not read this local file."
                                ).classes("text-sm")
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
                        ui.label("Help").classes("text-lg font-semibold")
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
    world_update.invalidate(p)
    return p


def _world_issue(p, model_ready):
    issue = readiness.action_readiness(p, selected=bool(world_select.value),
                                       editing=_world_editing, model_ready=model_ready)["extract"]
    if issue:
        return issue
    if _all_running or _grouping_running or qm.active or qm.queue:
        return "Finish or clear the work in Advanced before updating a world."
    provider = gn.grouping_provider(settings)
    if not provider or not api_keys.key_for(provider):
        return "Add a Claude or OpenAI API key in Settings for automatic name grouping."
    missing = [str(path) for path, _ in _extra_sources() if not path.is_dir()]
    if missing:
        return "An additional result folder is missing. Check Advanced > Build Database: " + ", ".join(missing)
    return None


def _refresh_world_workflow(p):
    record = world_update.load_state(p) if p else {}
    has_database = bool(p and p.db.is_file())
    resumable = record.get("status") in ("failed", "stopped", "running")
    action = "update" if has_database else "build"
    world_action_heading.set_text("Update your world" if has_database else "Build your world")
    world_description.set_text("Process your notes and refresh the existing world." if has_database else
                               "Turn your notes into a world Claude and ChatGPT can explore.")
    world_update_button.set_text(("Resume " + action) if resumable else (action.capitalize() + " world"))
    world_notes_label.set_text(f"Notes folder: {p.vault}" if p else "")
    provider = gn.grouping_provider(settings)
    grouping_model = gn.FRONTIER_GROUPING_MODELS.get(provider, "API key required")
    world_model_label.set_text(f"Extraction: {settings.model} | Name grouping: {grouping_model}")
    issue = _world_issue(p, _last_model_ready)
    world_ready_label.set_text("" if _world_running else issue or "Ready. API calls are billed to your selected providers.")
    world_update_button.enabled = issue is None and not _world_running
    world_folder_select.enabled = not _world_running
    world_layer_select.enabled = not _world_running
    fn_sources_input.enabled = not _world_running
    world_stop_button.set_visibility(_world_running)
    world_stop_button.enabled = not _world_stop_requested
    world_stop_button.set_text(t("world.stop") if _world_stage == 0 else t("world.stop_after_step"))
    world_last_update_label.set_text(f"Last completed: {record['last_completed']}" if record.get("last_completed") else "")
    if not _world_running:
        status_text = _idle_world_status(record)
        for label, bar, summary_label in ((world_status_label, world_progress, world_summary_label),
                                          (ws_status_label, ws_progress, ws_summary_label)):
            label.set_text(status_text)
            bar.set_value(1 if record.get("status") == "completed" else record.get("next_step", 0) / len(world_update.STEPS))
            summary_label.set_text(sc.summary_text(record.get("summary", {})))
    _refresh_world_controls(p, record, issue)


def do_world_stop():
    global _world_stop_requested
    if not _world_running:
        return
    _world_stop_requested = True
    # Extraction caches every finished unit, so stopping it at once loses
    # only the calls in flight; a later step finishes first.
    world_run.stop(_world_stage)
    for label in (world_status_label, ws_status_label):
        label.set_text(t("world.stopping"))
    for button in (world_stop_button, ws_stop_button):
        button.disable()


def _show_world_progress(view: dict) -> None:
    text, summary = sc.progress_text(view), sc.summary_text(view["summary"])
    for label, bar, summary_label in ((world_status_label, world_progress, world_summary_label),
                                      (ws_status_label, ws_progress, ws_summary_label)):
        label.set_text(text)
        bar.set_value(round(view["fraction"], 2))
        summary_label.set_text(summary)


async def do_world_update(from_screen: bool = False):
    """Runs `world update` — the same command an agent runs — and shows its
    progress from the files it writes."""
    global _world_running, _world_stop_requested, _world_stage
    if _world_running:
        return
    p = _paths(notify=False)
    issue = t("world.busy") if world_run.running else _world_issue(p, _last_model_ready)
    if issue:
        (ws_ready_label if from_screen else world_ready_label).set_text(issue)
        return
    # The World screen runs the world's remembered note choice; the developer
    # panel runs one scoped extraction, as `update --only --layer` does.
    folders = [] if from_screen else world_folder_select.value or []
    layer = None if from_screen else world_layer_select.value
    _world_running, _world_stop_requested, _world_stage = True, False, 0
    _refresh_readiness()
    try:
        world_run.start(world_select.value, DEFAULT_CONFIG, list(folders), layer, _ui_schemas(p))
        while world_run.running:
            view = world_run.progress(p)
            if view["running"]:
                _world_stage = view["step"]
                _show_world_progress(view)
                _refresh_readiness()
            await asyncio.sleep(0.3)
        code, message = world_run.finish()
        if code == 0:
            ui.notify(t("world.updated"))
        elif not _world_stop_requested:
            message = t("world.failed", error=message or f"exit {code}")
            for label in (world_status_label, ws_status_label):
                label.set_text(message)
            ui.notify(message, type="negative")
    finally:
        _world_running = False
        _refresh_readiness()
        render_world_screen()


async def do_merge():
    p = _fn_paths()
    if p is None:
        return
    schemas = fn_schema_select.value or _ui_schemas(p)
    fn_merge_status.set_text("merging...")
    written = await run.io_bound(merge_mod.merge_all, p.process, schemas)
    fn_merge_status.set_text(f"merged {len(written)} note/schema group(s) into {p.merged}")


async def do_auto_alias_review():
    global _grouping_running
    if _all_running or _grouping_running or _world_running:
        return
    p = _fn_paths()
    if p is None:
        return
    if not p.merged.is_dir():
        ar_status_label.set_text("Run step 1 (Merge) first.")
        return
    _grouping_running = True
    lifecycle.hold("grouping", True)
    try:
        provider = gn.grouping_provider(settings)
        model = gn.FRONTIER_GROUPING_MODELS.get(provider, "Sol or Opus")
        ar_status_label.set_text(f"Grouping names with {model}…")
        report = await run.io_bound(gn.ensure_frontier_groups, p.merged, p.name_groups, settings, _reference_fields(p))
        ar_status_label.set_text(_grouping_summary(report))
    except Exception as e:
        ar_status_label.set_text(f"Name grouping stopped: {e}")
        ui.notify(f"Name grouping stopped: {e}", type="negative")
    finally:
        _grouping_running = False
        lifecycle.hold("grouping", False)


def _grouping_summary(report: dict) -> str:
    action = "Reused" if report.get("reused") else "Saved"
    issues = sum(len(v) for v in report.get("issues", {}).values())
    return (f"{action} {len(report['groups'])} name group(s)"
            + (f" — {issues} issue(s) recorded in name_groups.json" if issues else ""))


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
    names = await run.io_bound(lambda: sorted(ln.collect_names(p.merged, _reference_fields(p))))
    if not names:
        fn_check_status.set_text("no names found under merged/ — nothing to check")
        fn_alias_review_column.clear()
        return

    client = _client_or_notify()
    if client is None:
        fn_check_status.set_text("stopped: the active model isn't usable — see Settings")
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
    if _world_running:
        return
    p = _paths()
    if p is None:
        return
    world_update.invalidate(p)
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
    lifecycle.hold("run_all", False)
    fn_all_button.enable()
    fn_all_alias_check.enable()
    _refresh_readiness()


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
    if _all_running or _grouping_running or _world_running:
        return
    p = _fn_paths()
    if p is None:
        return
    _all_running = True
    lifecycle.hold("run_all", True)
    _all_started = time.monotonic()
    check_aliases = bool(fn_all_alias_check.value)
    auto_group = gn.grouping_provider(settings) is not None
    check_stage = 3 if auto_group else 2
    _all_stages = 3 + int(auto_group) + int(check_aliases and p.db.is_file())
    fn_all_button.disable()
    fn_all_alias_check.disable()
    fn_all_progress.set_value(0)
    awaiting_review = False
    try:
        schemas = fn_schema_select.value or _ui_schemas(p)
        written = await _run_all_step(1, "Merge note groups", merge_mod.merge_all, p.process, schemas, report_progress=True)
        fn_merge_status.set_text(f"merged {len(written)} note/schema group(s) into {p.merged}")

        if auto_group:
            provider = gn.grouping_provider(settings)
            report = await _run_all_step(
                2, f"Group names ({gn.FRONTIER_GROUPING_MODELS[provider]})",
                gn.ensure_frontier_groups, p.merged, p.name_groups, settings, _reference_fields(p),
            )
            ar_status_label.set_text(_grouping_summary(report))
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

        names = await _run_all_step(check_stage, "Collect names", lambda: sorted(ln.collect_names(p.merged, _reference_fields(p))), complete_stage=False)
        if not names:
            fn_check_status.set_text("no names found under merged/ — nothing to check")
            await _finish_run_all(p)
            return
        client = _client_or_notify()
        if client is None:
            _all_status("Stopped: the active model isn't usable — see Settings")
            return
        results = await _run_all_step(check_stage, "Alias check (names)", am.check_names, names, p.db, settings, client, report_progress=True)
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


def _paths(notify: bool = True, *, allow_draft: bool = False) -> world_registry.WorldPaths | None:
    """The world's paths. Everything the pipeline needs hangs off the two
    fields at the top of the page; nothing else in the dashboard asks for
    a path."""
    if not allow_draft and (_world_editing or not world_select.value):
        if notify:
            ui.notify("Select a world or save your world changes to continue.", type="warning")
        return None
    vault, out = _as_path(vault_input.value), _as_path(out_input.value)
    if vault is None or out is None:
        if notify:
            ui.notify("Edit the world's notes and output folders to continue.", type="warning")
        return None
    return world_registry.WorldPaths(vault, out)


def _refresh_world_header():
    _refresh_readiness()


def _refresh_world_badge(p):
    name = world_select.value
    db = None
    if name and p is None:
        entry = world_registry.load_registry().get(name)
        if entry is not None:
            db = world_registry.entry_db(entry)
    text, color, detail = readiness.world_badge_state(name, p, db)
    world_badge.set_text(text)
    world_badge.classes(replace=f"text-sm {color}")
    world_badge_tooltip.set_text(detail)


def _refresh_readiness(model_ready: bool | None = None):
    global _last_model_ready, _build_readiness_message
    if model_ready is not None:
        _last_model_ready = model_ready
    vault, out = _as_path(vault_input.value), _as_path(out_input.value)
    form_issue = readiness.world_form_issue(world_name_input.value or "", vault, out)
    world_form_status.set_text(form_issue or "Ready to save. Your notes will not be modified.")
    world_save_button.enabled = _world_editing and form_issue is None
    world_edit_button.enabled = bool(world_select.value) and not _world_editing and not _all_running and not _grouping_running and not _world_running
    world_create_button.enabled = not _world_editing and not _all_running and not _grouping_running and not _world_running
    world_select.enabled = not _world_editing and not _all_running and not _grouping_running and not _world_running
    p = _paths(notify=False, allow_draft=True)
    reasons = readiness.action_readiness(
        p, selected=bool(world_select.value), editing=_world_editing,
        model_ready=_last_model_ready,
        pdf_ready=(source_type.value != "pdf" or bool(pdf_state["folder"] and pdf_state["pdf"] == pdf_input.value)),
    )
    world_issue = readiness.action_readiness(p, selected=bool(world_select.value), editing=_world_editing, model_ready=True)["extract"]
    world_readiness_label.set_text(world_issue or "")
    world_readiness_label.set_visibility(bool(world_issue))
    _refresh_world_badge(p)
    extraction_target_label.set_text(reasons["extract"] or f"Ready to extract into {p.process}")
    dry_run_button.enabled = reasons["extract"] is None and not _all_running and not _world_running
    add_queue_button.enabled = reasons["extract"] is None and not _all_running and not _world_running
    busy = _all_running or _grouping_running or _world_running
    for button, action in (
        (fn_all_button, "run_all"), (fn_merge_button, "merge"),
        (ar_auto_button, "group"), (ar_manual_button, "group"),
        (fn_combine_button, "combine"), (fn_build_button, "build"),
    ):
        button.enabled = reasons[action] is None and not busy
        hint = reasons[action] or ""
        if _button_readiness_hints.get(button.id) != hint:
            button.tooltip(hint)
            _button_readiness_hints[button.id] = hint
    grouping_provider = gn.grouping_provider(settings)
    grouping_key_ready = bool(grouping_provider and api_keys.key_for(grouping_provider))
    if reasons["group"] is None and not grouping_key_ready:
        ar_auto_button.disable()
        hint = "Select a frontier model and add its API key in Settings."
        if _button_readiness_hints.get(ar_auto_button.id) != hint:
            ar_auto_button.tooltip(hint)
            _button_readiness_hints[ar_auto_button.id] = hint
    if (reasons["run_all"] is None and grouping_provider and not grouping_key_ready
            and not p.name_groups.is_file()):
        reasons["run_all"] = "Add an API key in Settings before automatic name grouping."
        fn_all_button.disable()
        fn_all_button.tooltip(reasons["run_all"])
        _button_readiness_hints[fn_all_button.id] = reasons["run_all"]
    fn_check_button.enabled = not busy and reasons["combine"] is None and reasons["query"] is None
    fn_all_alias_check.enabled = not busy and reasons["query"] is None
    q_run_button.enabled = reasons["query"] is None
    q_readiness_label.set_text(reasons["query"] or "")
    issue = reasons["run_all"]
    if not busy:
        if issue:
            fn_all_status.set_text(issue)
        elif _build_readiness_message is not None:
            fn_all_status.set_text("Ready to build")
        _build_readiness_message = issue
    resume_button.enabled = not _world_running
    _refresh_world_workflow(p)


def refresh_paths():
    """Spells out where everything will be written, so the derived layout
    is visible rather than something you have to know."""
    _refresh_world_header()
    refresh_extraction_target()  # the output folder is half of where a job writes
    p = _paths(notify=False, allow_draft=True)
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
        out_input.update()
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
        _refresh_readiness()
        return
    entry = world_registry.load_registry().get(name)
    if entry is None:
        return
    world_name_input.value = name
    world_name_input.update()
    paths = world_registry.entry_paths(entry)
    if paths is None:
        # Registered before the registry stored folders — there's only a
        # database path to go on, so the two fields have to be set by hand.
        vault_input.value = out_input.value = ""
        vault_input.update()
        out_input.update()
        do_world_edit()
        ui.notify(
            f"{name!r} was saved before worlds recorded their folders — set both and save it again",
            type="warning",
        )
        return
    vault_input.value, out_input.value = str(paths.vault), str(paths.out)
    extras = (entry.get("sources") or []) if isinstance(entry, dict) else []
    fn_sources_input.value = "\n".join(f"{s['path']}={s.get('layer') or world_registry.CANON}" for s in extras)
    for field in (vault_input, out_input, fn_sources_input):
        field.update()
    refresh_paths()
    refresh_folder_options()


def _open_world_editor(title: str):
    global _world_editing, _world_edit_snapshot, world_name_input, vault_input, out_input
    if _all_running or _grouping_running or _world_running:
        ui.notify("Wait for the current build to finish before editing worlds.", type="warning")
        return False
    _world_edit_snapshot = (world_select.value, vault_input.value, out_input.value, world_name_input.value,
                           fn_sources_input.value, list(folder_select.value or []), pdf_state.copy())
    _world_editing = True
    # Recreate inputs so unmounted client text cannot survive a canceled edit.
    world_name_input, vault_input, out_input = render_world_fields(world_name_input.value, vault_input.value, out_input.value)
    world_dialog_title.set_text(title)
    world_dialog.open()
    return True


def do_world_edit():
    if world_select.value and _open_world_editor("Edit world"):
        refresh_paths()


def do_world_cancel():
    global _world_editing, _world_edit_snapshot
    snapshot = _world_edit_snapshot
    if snapshot:
        selected, vault, out, name, sources, folders, previous_pdf = snapshot
        world_select.set_value(selected)
        vault_input.value, out_input.value, world_name_input.value, fn_sources_input.value = vault, out, name, sources
        for field in (vault_input, out_input, world_name_input, fn_sources_input):
            field.update()
    _world_editing = False
    _world_edit_snapshot = None
    world_dialog.close()
    refresh_paths()
    refresh_folder_options()
    if snapshot:
        folder_select.set_value(folders)
        pdf_state.update(previous_pdf)
        _refresh_readiness()


def do_world_new():
    """A blank slate. Without this, starting a second world means
    clearing by hand every field the selected one filled in — and leaving
    one behind silently points the next run at the wrong folder."""
    if not _open_world_editor("Create world"):
        return
    world_select.set_value(None)
    for field in (vault_input, out_input, world_name_input, fn_sources_input):
        field.value = ""
        field.update()
    refresh_paths()
    refresh_folder_options()


async def do_world_save():
    global _world_editing, _world_edit_snapshot
    p = _paths(allow_draft=True)
    if p is None:
        return
    name = world_name_input.value.strip()
    issue = readiness.world_form_issue(name, p.vault, p.out)
    if issue:
        ui.notify(issue, type="warning")
        return
    sources = [{"path": str(d), "layer": layer} for d, layer in _extra_sources()]
    await run.io_bound(world_registry.add_world, name, p.vault, p.out, sources)
    await refresh_worlds()
    _world_editing = False
    _world_edit_snapshot = None
    world_select.set_value(name)
    world_dialog.close()
    refresh_paths()
    ui.notify(f"Saved world {name!r}")


async def do_world_remove(name: str | None = None):
    if _all_running or _grouping_running or _world_running:
        ui.notify("Finish or stop the current build before removing a world.", type="warning")
        return
    name = name or world_select.value
    if not name:
        ui.notify("Pick a saved world to forget", type="warning")
        return
    await run.io_bound(world_registry.remove_world, name)
    if world_select.value == name:
        world_select.set_value(None)
        for field in (vault_input, out_input, world_name_input, fn_sources_input):
            field.value = ""
            field.update()
        refresh_paths()
        refresh_folder_options()
    await refresh_worlds()
    ui.notify(f"Removed world {name!r}")


def _mcp_entry() -> dict:
    # No WORLD_DB: the server reads the registry and the conversation
    # picks a world from it, so baking one database path into the
    # desktop config would only ever be a stale fallback.
    return mcps.build_world_server_entry(None)


def _render_mcp_preview():
    entry = _mcp_entry()
    language, text = mcps.preview(entry, mcp_client_select.value)
    mcp_preview.set_content(f"```{language}\n{text}\n```")


async def do_mcp_client_change():
    mcp_config_input.set_value(str(mcps.default_config_path(mcp_client_select.value)))
    await do_mcp_check()


async def do_mcp_check():
    try:
        _render_mcp_preview()
        config_path = Path(mcp_config_input.value)
        entry = _mcp_entry()
        status = await run.io_bound(mcps.describe_status, config_path, entry, mcp_client_select.value)
    except Exception as e:
        mcp_status_label.set_text(f"Could not check MCP configuration: {e}")
        return
    bits = [f"config file {'found' if status['config_exists'] else 'not found (will be created)'}"]
    if status["other_servers"]:
        bits.append(f"other servers already configured, left alone: {', '.join(status['other_servers'])}")
    if status["world_present"]:
        bits.append("'world' is up to date" if status["up_to_date"] else "'world' is present but out of date")
    else:
        bits.append("'world' is not configured yet")
    mcp_status_label.set_text(" — ".join(bits))


async def do_mcp_install():
    client = mcp_client_select.value
    config_path = Path(mcp_config_input.value)
    entry = _mcp_entry()
    try:
        await run.io_bound(mcps.install, config_path, entry, client)
    except Exception as e:
        mcp_status_label.set_text(f"MCP installation stopped: {e}")
        ui.notify(f"MCP installation stopped: {e}", type="negative")
        return
    ui.notify(f"world MCP server installed — restart {mcps.CLIENTS[client]} to pick it up")
    await do_mcp_check()


async def refresh():
    qm.poll()

    # A blocking network call directly in a timer callback would freeze
    # the whole event loop — including the websocket keeping the page
    # connected — every single tick. io_bound runs it in a thread instead.
    ok = await run.io_bound(_model_ready)
    _refresh_readiness(ok)
    model_badge.set_text(f"Active model: {settings.model}" if ok else "Active model: Offline")
    model_badge.classes(replace="text-sm " + ("bg-green" if ok else "bg-red"))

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


# ---------------- Worlds and World screens ----------------

def show_screen(name: str) -> None:
    screen_panels.set_value(name)
    if name == "worlds":
        render_worlds()
    elif name == "world":
        render_world_screen()
    elif name == "entities":
        render_types()
        _render_entity_kinds()
        render_entities()


def open_world(name: str) -> None:
    world_select.set_value(name)  # the developer view follows the same world
    show_screen("world")


def render_worlds() -> None:
    world_cards.clear()
    registered = world_registry.load_registry()
    with world_cards:
        if not registered:
            _empty_state("travel_explore", t("worlds.empty"))
        for name in sorted(registered):
            overview = manage.world_overview(name)
            text, color = sc.world_chip(overview)
            with ui.card().classes("w-full cursor-pointer wi-row").on("click", lambda n=name: open_world(n)):
                with ui.row().classes("w-full items-center gap-4 flex-nowrap"):
                    ui.icon("public", color="primary").classes("text-4xl")
                    with ui.column().classes("gap-1 grow"):
                        with ui.row().classes("items-center gap-2"):
                            ui.label(name).classes("text-lg font-medium")
                            ui.chip(text, color=color, text_color="white").props("dense square")
                        with ui.row().classes("items-center gap-4 text-sm opacity-70"):
                            for icon, line in sc.overview_stats(overview):
                                with ui.row().classes("items-center gap-1"):
                                    ui.icon(icon)
                                    ui.label(line)
                    # The click reaches the card, which opens the world.
                    ui.button(t("worlds.open")).props("flat rounded icon-right=arrow_forward")


def _empty_state(icon: str, text: str) -> None:
    with ui.column().classes("w-full items-center gap-2 py-12 opacity-60"):
        ui.icon(icon).classes("text-6xl")
        ui.label(text).classes("text-base text-center")


def open_create_dialog() -> None:
    for field in (create_name_input, create_notes_input, create_out_input):
        field.set_value("")
    create_status_label.set_text("")
    create_dialog.open()


async def do_create_world():
    name, notes, out = create_name_input.value or "", _as_path(create_notes_input.value), _as_path(create_out_input.value)
    if notes is None or out is None:
        create_status_label.set_text(t("create.notes") + " / " + t("create.out") + "?")
        return
    try:
        await run.io_bound(manage.create_world, name, notes, out)
    except (ValueError, OSError) as e:
        create_status_label.set_text(str(e))
        return
    create_dialog.close()
    await refresh_worlds()
    ui.notify(t("create.done", name=name.strip()))
    open_world(name.strip())


def _idle_world_status(record: dict) -> str:
    status = record.get("status")
    if status == "completed":
        return t("world.updated")
    if status in ("failed", "stopped", "running"):
        return t("world.interrupted", stage=sc.stage_name(record.get("stage", "")),
                 error=record.get("error") or t("world.interrupted_no_error"))
    return t("world.idle")


def _refresh_world_controls(p, record: dict, issue: str | None) -> None:
    """The World screen's buttons, every tick: cheap, file reads only."""
    resumable = record.get("status") in ("failed", "stopped", "running")
    built = bool(p and p.db.is_file())
    ws_update_button.set_text(t("world.resume") if resumable else t("world.update") if built else t("world.build"))
    ws_update_button.enabled = issue is None and not _world_running
    ws_estimate_button.enabled = p is not None and not _world_running
    ws_ready_label.set_text("" if _world_running else issue or t("world.billed"))
    ws_stop_button.set_visibility(_world_running)
    ws_stop_button.enabled = not _world_stop_requested
    ws_stop_button.set_text(t("world.stop") if _world_stage == 0 else t("world.stop_after_step"))


def render_world_screen() -> None:
    """Everything the World screen shows about the selected world."""
    name = world_select.value
    entry = world_registry.load_registry().get(name) if name else None
    nav_world_button.set_visibility(entry is not None)
    nav_world_button.set_text(name or "")
    ws_none_label.set_visibility(entry is None)
    ws_body.set_visibility(entry is not None)
    if entry is None:
        return
    overview = manage.world_overview(name)
    ws_title.set_text(name)
    ws_info.clear()
    with ws_info:
        for line in ([t("world.notes", path=overview["notes"]), t("world.data", path=overview["data"])]
                     if overview["notes"] else []) + sc.overview_lines(overview):
            ui.label(line).classes("break-all")
        if overview.get("sources"):
            ui.label(t("world.sources", sources=", ".join(f"{path} ({layer})" for path, layer in overview["sources"]))) \
                .classes("break-all")
    render_notes_tree()
    ws_estimate_label.set_text("")
    _refresh_readiness()


# ---------------- The notes a world reads ----------------

_tree_open: set[str] = set()


def render_notes_tree() -> None:
    """The notes folder as a tree with ticks, counts and each folder's layer.
    Every change is saved with the world at once (manage.change_notes)."""
    ws_tree.clear()
    try:
        tree = manage.change_notes(world_select.value, settings.exclude_dirs)
    except (ValueError, OSError) as e:
        with ws_tree:
            ui.label(str(e)).classes("text-sm text-negative")
        ws_tree_summary.set_text("")
        return
    with ws_tree:
        if not tree["total"]:
            _empty_state("description", t("notes.empty"))
        else:
            ui.checkbox(t("notes.all"), value=_tick(tree), on_change=lambda e: do_tick("", bool(e.value))) \
                .props("dense")
            _tree_rows(tree, 0)
    ws_tree_summary.set_text(t("notes.summary", selected=tree["selected"], total=tree["total"]))


def _tick(node: dict) -> bool | None:
    """Ticked, unticked, or None (shown half-ticked) when only some are."""
    return None if 0 < node["selected"] < node["total"] else node["selected"] == node["total"]


def _tree_rows(node: dict, depth: int) -> None:
    for folder in node["folders"]:
        path = folder["path"]
        is_open = path in _tree_open
        with ui.row().classes("w-full items-center gap-1 flex-nowrap rounded-lg wi-row pr-2") \
                .style(f"padding-left: {depth * 20}px"):
            ui.button(icon="expand_more" if is_open else "chevron_right", on_click=lambda p=path: _toggle_open(p)) \
                .props("flat dense round size=sm")
            ui.checkbox(value=_tick(folder), on_change=lambda e, p=path: do_tick(p, bool(e.value))).props("dense")
            ui.icon("folder_open" if is_open else "folder", color="primary")
            ui.label(folder["name"]).classes("grow")
            ui.label(f"{folder['selected']} / {folder['total']}").classes("text-xs opacity-60")
            ui.toggle({layers.CANON: t("notes.canon"), layers.ACCOUNT: t("notes.account")},
                      value=folder["layer"] if folder["layer"] in (layers.CANON, layers.ACCOUNT) else None,
                      on_change=lambda e, p=path: do_folder_layer(p, e.value)).classes("wi-toggle") \
                .props("dense no-caps rounded unelevated size=sm toggle-color=primary color=transparent")
        if is_open:
            _tree_rows(folder, depth + 1)
    for note in node["notes"]:
        with ui.row().classes("w-full items-center flex-nowrap rounded-lg wi-row") \
                .style(f"padding-left: {depth * 20 + 32}px"):
            ui.checkbox(note["name"], value=note["selected"],
                        on_change=lambda e, p=note["path"]: do_tick(p, bool(e.value))).props("dense")


def _toggle_open(path: str) -> None:
    _tree_open.symmetric_difference_update({path})
    render_notes_tree()


def _change_notes(**changes) -> None:
    try:
        manage.change_notes(world_select.value, settings.exclude_dirs, **changes)
    except (ValueError, OSError) as e:
        ui.notify(str(e), type="negative", multi_line=True)
    ws_estimate_label.set_text("")
    render_notes_tree()


def do_tick(path: str, selected: bool) -> None:
    _change_notes(**{"include" if selected else "exclude": [path]})


def do_folder_layer(path: str, layer: str | None) -> None:
    if layer:
        _change_notes(layers=[(path, layer)])


async def do_world_estimate():
    p = _paths(notify=False)
    if p is None:
        return
    try:
        plan = await run.io_bound(world_update.estimate, world_select.value, settings,
                                  schemas=_ui_schemas(p))
    except (ValueError, OSError) as e:
        ws_estimate_label.set_text(str(e))
        return
    ws_estimate_label.set_text(sc.estimate_text(plan))


def open_edit_dialog() -> None:
    p = _paths(notify=False)
    if p is None:
        return
    edit_notes_input.set_value(str(p.vault))
    edit_out_input.set_value(str(p.out))
    edit_move_checkbox.set_value(True)
    edit_status_label.set_text("")
    edit_dialog.open()


async def do_edit_world():
    if _world_running:
        edit_status_label.set_text(t("types.busy"))
        return
    notes, out = _as_path(edit_notes_input.value), _as_path(edit_out_input.value)
    if notes is None or out is None:
        edit_status_label.set_text(t("edit.both"))
        return
    try:
        events = await run.io_bound(manage.edit_world, world_select.value, notes, out, edit_move_checkbox.value)
    except (ValueError, OSError) as e:
        edit_status_label.set_text(str(e))
        return
    edit_dialog.close()
    ui.notify(" ".join(t(f"edit.{e}") for e in events) or t("edit.nothing"),
              type="warning" if "left" in events else "positive", multi_line=True)
    load_world()  # the developer view reads the folders from the registry again
    render_world_screen()


# ---------------- Connecting the chat apps ----------------
# In Settings: one world server serves every world.


def _connect_state(client: str) -> tuple[str, str]:
    """(state, text): missing, outdated, ok, or error with what is wrong."""
    try:
        state = manage.connection_status(client)
    except ValueError as e:
        return "error", t("connect.error", error=e)
    return state, t(f"connect.{state}")


def render_connect_rows() -> None:
    connect_rows.clear()
    with connect_rows:
        for client, label in mcps.CLIENTS.items():
            state, text = _connect_state(client)
            with ui.row().classes("w-full items-center flex-nowrap gap-2"):
                ui.label(label).classes("font-medium w-56")
                ui.label(text).classes("text-sm grow")
                button = ui.button(t("connect.again" if state == "ok" else
                                     "connect.update" if state == "outdated" else "connect.add"),
                                   on_click=lambda c=client: do_connect(c))
                if state == "ok":
                    button.props("flat")
                button.set_enabled(state != "error")


async def do_connect(client: str = "claude"):
    try:
        await run.io_bound(manage.connect, client)
    except (ValueError, OSError) as e:
        ui.notify(t("world.connect_failed", error=e), type="negative", multi_line=True)
        return
    ui.notify(t("connect.done", app=mcps.CLIENTS[client]), multi_line=True)
    render_connect_rows()


# ---------------- Quitting ----------------


def do_quit() -> None:
    """Quits at once when nothing runs. A world update can be stopped (it
    resumes where it stopped) or left to finish without the dashboard;
    developer work running in this process would be cut short."""
    quit_buttons.clear()
    if world_run.running:
        quit_title.set_text(t("quit.update_title"))
        quit_text.set_text(t("quit.update_text"))
        with quit_buttons:
            ui.button(t("quit.cancel"), on_click=quit_dialog.close).props("flat")
            ui.button(t("quit.keep"), on_click=_quit_now).props("outline")
            ui.button(t("quit.stop"), on_click=lambda: (world_run.stop_now(), _quit_now()))
    elif lifecycle.busy():
        quit_title.set_text(t("quit.busy_title"))
        quit_text.set_text(t("quit.busy_text"))
        with quit_buttons:
            ui.button(t("quit.cancel"), on_click=quit_dialog.close).props("flat")
            ui.button(t("quit.anyway"), on_click=_quit_now).props("color=negative")
    else:
        _quit_now()
        return
    quit_dialog.open()


def _quit_now() -> None:
    quit_dialog.close()
    ui.notify(t("quit.closed"), timeout=0)
    ui.timer(0.5, nicegui_app.shutdown, once=True)  # let the notice reach the tab first


# ---------------- Types and Entities ----------------

def render_types() -> None:
    name = world_select.value
    te_title.set_text(t("te.title", name=name or ""))
    te_type_rows.clear()
    if not name or world_registry.entry_paths(world_registry.load_registry().get(name, "")) is None:
        return
    with te_type_rows:
        for row in world_types.list_types(name):
            with ui.row().classes("w-full items-center gap-2"):
                ui.switch(value=row["enabled"],
                          on_change=lambda e, n=row["name"], label=row["label"]: do_toggle_type(n, label, e.value)) \
                    .props("dense").set_enabled(not _world_running)
                with ui.column().classes("gap-0 grow"):
                    ui.label(sc.type_label(row)).classes("font-medium" + ("" if row["enabled"] else " text-grey"))
                    ui.label(sc.type_line(row)).classes("text-xs")
                if row["custom"]:
                    ui.button(t("types.remove"), icon="delete",
                              on_click=lambda n=row["name"], label=row["label"]: do_remove_type(n, label)) \
                        .props("flat dense").set_enabled(not _world_running)


def _types_change(action, *args) -> bool:
    """Runs one world_types change and repaints; False after saying why not."""
    if _world_running:
        ui.notify(t("types.busy"), type="warning")
        return False
    try:
        action(world_select.value, *args)
    except ValueError as e:
        ui.notify(str(e), type="negative", multi_line=True)
        render_types()
        return False
    render_types()
    return True


def do_toggle_type(type_name: str, label: str, enabled: bool) -> None:
    if _types_change(world_types.set_enabled, type_name, enabled):
        ui.notify(t("types.switched_on" if enabled else "types.switched_off", name=label))


def do_remove_type(type_name: str, label: str) -> None:
    if _types_change(world_types.remove_type, type_name):
        ui.notify(t("types.removed", name=label))


def _world_db() -> Path | None:
    p = _paths(notify=False)
    return p.db if p and p.db.is_file() else None


def _render_entity_kinds() -> None:
    db = _world_db()
    kinds = sc.entity_kinds(db) if db else []
    options = {None: t("entities.any_kind"), **{k: k for k in kinds}}
    te_kind.set_options(options, value=te_kind.value if te_kind.value in options else None)


def render_entities() -> None:
    te_results.clear()
    db = _world_db()
    with te_results:
        if db is None:
            ui.label(t("entities.not_built")).classes("text-sm italic")
            te_card.set_content("")
            return
        limit = 50
        rows = sc.find_entities(db, te_search.value or "", te_kind.value, limit=limit)
        if not rows:
            ui.label(t("entities.none")).classes("text-sm italic")
        for row in rows:
            ui.button(f"{row['canonical_name']} ({row['kind']}) · {t('entities.facts', count=row['fact_count'])}",
                      on_click=lambda i=row["id"]: te_card.set_content(sc.entity_card(db, i))) \
                .props("flat dense no-caps align=left").classes("w-full")
        if len(rows) >= limit:
            ui.label(t("entities.limit", count=limit)).classes("text-xs")


def _on_language_change() -> None:
    if screen_panels.value == "worlds":
        render_worlds()
    if screen_panels.value == "entities":
        render_types()
        _render_entity_kinds()
        render_entities()
    render_world_screen()


i18n.on_change(_on_language_change, owner=screen_panels)
world_select.on_value_change(lambda: render_world_screen())


ui.timer(2.0, refresh)  # immediate=True by default — fires once right away too
ui.timer(0.1, _render_provider_sections, once=True)  # show the active provider's section, load its models
ui.timer(0.1, do_mcp_check, once=True)  # one status check shortly after page load
ui.timer(0.1, refresh_worlds, once=True)  # one registry read shortly after page load
ui.timer(0.1, refresh_paths, once=True)  # show the derived layout (or the prompt for one)
ui.timer(0.1, lambda: show_screen("worlds"), once=True)


@nicegui_app.on_startup
async def _open_browser_unless_a_tab_is_already_watching():
    """ui.run(show=True) opens a tab on every start, so restarting the
    dashboard with the old tab still open leaves you with two — and the
    dead one looks identical to the live one. A tab left open from the
    previous run reconnects by itself within a second or two, so wait and
    only open one if nothing turned up."""
    await asyncio.sleep(RECONNECT_GRACE_SECONDS)
    if not _has_tab():
        webbrowser.open(DASHBOARD_URL)
    # Closing the last tab quits, unless something is still running.
    await lifecycle.watch(_has_tab, lambda: world_run.running, nicegui_app.shutdown)


def _has_tab() -> bool:
    return any(client.has_socket_connection for client in Client.instances.values())


ui.run(title="World Index", host=HOST, port=PORT, reload=False, show=False)
