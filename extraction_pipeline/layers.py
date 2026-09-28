"""
The layers a fact can carry, defined once.

Every surface that offers or validates a layer reads this dict: the extraction
CLI, the envelope schema, the dashboard's selectors, the world registry, the
query CLI and the MCP server.

It exists because adding `reference` meant editing six hardcoded lists across
three packages, and each one was found only when the previous had been
cleared — the CLI rejected the flag, then the envelope rejected the value
mid-run, then the database builder rejected the source. A list repeated in six
places is six chances to disagree.

`plan` is queryable but not extractable: the database has always accepted it
and nothing produces it, because marking a note as a plan is a decision made
when writing notes, not when reading them.
"""
from __future__ import annotations

from dataclasses import dataclass

CANON = "canon"
ACCOUNT = "account"
REFERENCE = "reference"
PLAN = "plan"


@dataclass(frozen=True)
class LayerSpec:
    label: str  # short name for a selector
    description: str  # what choosing it means
    extractable: bool  # whether an extraction run can produce it


LAYERS: dict[str, LayerSpec] = {
    CANON: LayerSpec(
        "Canon", "what's true in the world (e.g. GM notes)", extractable=True),
    ACCOUNT: LayerSpec(
        "Account", "what someone recorded or believes (e.g. a player journal)",
        extractable=True),
    REFERENCE: LayerSpec(
        "Reference",
        "a published sourcebook — true in the setting generally, not necessarily "
        "in this campaign",
        extractable=True),
    PLAN: LayerSpec(
        "Plan", "something intended but not yet played", extractable=False),
}

ALL_LAYERS: tuple[str, ...] = tuple(LAYERS)
EXTRACTABLE_LAYERS: tuple[str, ...] = tuple(
    name for name, spec in LAYERS.items() if spec.extractable)


def describe(name: str) -> str:
    """`Canon — what's true in the world (e.g. GM notes)`, for a selector."""
    spec = LAYERS[name]
    return f"{spec.label} — {spec.description}"


def select_options(*, extractable_only: bool = False,
                   include_any: bool = False) -> dict[str | None, str]:
    """{value: label} for a NiceGUI select, in declaration order."""
    names = EXTRACTABLE_LAYERS if extractable_only else ALL_LAYERS
    options: dict[str | None, str] = {None: "(any)"} if include_any else {}
    options.update({name: describe(name) for name in names})
    return options
