"""
Text for the Worlds and World screens, kept apart from the widgets so it can
be tested without a browser. Every string comes from i18n.t().
"""
from __future__ import annotations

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
        lines.append(t("worlds.last_update", when=o["last_completed"]))
    if o["last_status"] in ("failed", "stopped", "running"):
        lines.append(t("worlds.interrupted"))
    if o["orphaned"]:
        lines.append(t("worlds.orphaned", count=len(o["orphaned"])))
    return lines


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
