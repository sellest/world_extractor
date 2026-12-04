"""
What the Worlds, World and Types & Entities screens show, kept apart from
the widgets so it can be tested without a browser. Interface strings come
from i18n.t(); entity cards are the CLI's own Markdown.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from world_index import query, render
from world_index.manage import CHARS_PER_TOKEN
from world_index.update import STEPS

from .i18n import t


def overview_lines(o: dict) -> list[str]:
    """A world card's lines, from manage.world_overview()."""
    if o["notes"] is None:
        return [t("worlds.no_notes")]
    lines = [t("worlds.not_built") if not o["built"] else t("worlds.outdated") if o.get("db_error")
             else t("worlds.built", entities=o["entities"], facts=o["facts"])]
    if o["last_completed"]:
        lines.append(t("worlds.last_update", when=o["last_completed"].replace("T", " ")[:16]))
    if o["last_status"] in ("failed", "stopped", "running"):
        lines.append(t("worlds.interrupted"))
    if o["orphaned"]:
        lines.append(t("worlds.orphaned", count=len(o["orphaned"])))
    return lines


def world_chip(o: dict) -> tuple[str, str]:
    """A world card's status chip: its text and Quasar colour."""
    if o["notes"] is None:
        return t("worlds.chip_db_only"), "grey-7"
    if o["last_status"] in ("failed", "stopped", "running"):
        return t("worlds.chip_unfinished"), "warning"
    if not o["built"]:
        return t("worlds.not_built"), "grey-7"
    if o.get("db_error"):
        return t("worlds.chip_outdated"), "warning"
    return t("worlds.chip_ready"), "positive"


def overview_stats(o: dict) -> list[tuple[str, str]]:
    """A world card's figures, each with its Material icon."""
    stats = []
    if o["notes"] is not None and o["built"] and not o.get("db_error"):
        stats.append(("category", t("worlds.built", entities=o["entities"], facts=o["facts"])))
    if o.get("last_completed"):
        stats.append(("schedule", t("worlds.last_update", when=o["last_completed"].replace("T", " ")[:16])))
    if o.get("orphaned"):
        stats.append(("link_off", t("worlds.orphaned", count=len(o["orphaned"]))))
    return stats


def stage_name(stage: str) -> str:
    return t(f"step.{stage}") if stage else ""


def progress_text(view: dict) -> str:
    """The running update's step, from WorldRun.progress()."""
    text = t("world.step", step=view["step"] + 1, steps=len(STEPS), stage=stage_name(view["stage"]))
    if view["total"]:
        text += " — " + t("world.units", done=view["done"], total=view["total"])
    return text


def summary_text(summary: dict) -> str:
    return "\n".join(f"{stage_name(stage)}: {value}" for stage, value in summary.items())


def estimate_text(plan: dict) -> str:
    tokens = round((plan["characters"] + plan["prompt_characters"]) / CHARS_PER_TOKEN)
    return t("world.estimate_result", to_extract=plan["to_extract"], units=plan["units"], notes=plan["notes"],
             tokens=f"{tokens:,}".replace(",", " "), model=plan["model"])


# ---------------- Types and Entities screen ----------------

def type_label(row: dict) -> str:
    """A default type's name in the interface language; a world's own type
    keeps the name it was given."""
    key = f"type.{row['name']}"
    return row["label"] if row["custom"] or t(key) == key else t(key)


def type_line(row: dict) -> str:
    """A type's second line, from world_types.list_types()."""
    parts = [t("types.named") if row["named"] else t("types.occurrence")]
    if row["fields"]:
        parts.append(t("types.fields", fields=", ".join(row["fields"])))
    if row["custom"]:
        parts.append(t("types.custom"))
    return " · ".join(parts)


def _open(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{Path(db).as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def entity_kinds(db: Path) -> list[str]:
    conn = _open(db)
    try:
        return [k for (k,) in conn.execute("SELECT DISTINCT kind FROM entities ORDER BY kind")]
    finally:
        conn.close()


def find_entities(db: Path, text: str, kind: str | None = None, limit: int = 50) -> list[dict]:
    """Entities whose name or alias contains a word of `text`, or every
    entity (of `kind`) when `text` is empty: {id, canonical_name, kind,
    fact_count}."""
    conn = _open(db)
    try:
        if text.strip():
            return query.search_names(conn, text.split(), kind=kind, limit=limit)
        return query.list_entities(conn, kind=kind, limit=limit)["results"]
    finally:
        conn.close()


def entity_card(db: Path, entity_id: int, facts: int = 50) -> str:
    """An entity's card and its facts, as Markdown — the same text the CLI's
    `who` and `facts` print."""
    conn = _open(db)
    try:
        who = query.who(conn, id=entity_id)
        name = who["entity"]["canonical_name"] if who.get("entity") else str(entity_id)
        return render.render_who(who, name) + "\n\n" + render.render_facts(
            query.facts_for(conn, id=entity_id, limit=facts), name)
    finally:
        conn.close()
