"""
Alias Review — Path 1: no name_groups.json yet (first run, or a
deliberate fresh start). See group_names.py for the automated path this
mirrors: a whole-vault name list is too consequential to auto-group with
the local model, so this stays a human-curated hand-off to a frontier
model (see WORLD_INDEX design discussion). This module doesn't do any
grouping itself — it smooths the hand-off: collect the names, build a
self-contained prompt to paste into a frontier model chat, accept the
pasted-back JSON, run the same completeness check group_names.py uses,
and save.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from .cache import atomic_write_json
from .group_names import clean_groups, validate_groups
from .list_names import collect_names
from .prompt_loader import load_prompt
from .schemas.name_groups import NameGroupingResult


def build_handoff(root: Path, prompts_dir: Path) -> dict:
    """Everything needed to hand this off to a frontier model: the sorted
    name list and a self-contained prompt (with the JSON schema spelled
    out in the text, since there's no Ollama-style format constraint to
    lean on in a chat UI)."""
    names = sorted(collect_names(root))
    prompt_version, prompt_body = load_prompt(prompts_dir / "name_grouping.md")
    prompt = prompt_body.replace("{{names}}", "\n".join(f"- {n}" for n in names))
    schema_json = json.dumps(NameGroupingResult.model_json_schema(), ensure_ascii=False, indent=2)
    prompt += (
        "\n\nReturn a JSON object matching this JSON schema "
        f"(the object itself, not the schema):\n{schema_json}"
    )
    return {"names": names, "prompt": prompt, "prompt_version": prompt_version}


def _first_json_object(raw: str) -> str:
    """The first balanced {...} in the paste, ignoring anything around it.

    This is pasted by hand out of a chat window, so it routinely arrives
    wrapped: ```json fences, a "Here's the grouping:" preamble, a trailing
    remark — or the same object pasted twice, which json.loads reports as
    the distinctly unhelpful "Extra data: line 1 column N". Scanning for a
    balanced object (string-aware, so a brace or quote inside a name can't
    throw off the count) takes the first complete one and drops the rest.
    """
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    start = text.find("{")
    if start == -1:
        return text
    depth = 0
    in_string = False
    escaped = False
    for i, ch in enumerate(text[start:], start):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return text[start:]  # unbalanced — hand it over and let json.loads report it


def parse_pasted_result(raw: str) -> NameGroupingResult:
    """Raises ValueError with a human-readable message on bad JSON or a
    schema mismatch, for the GUI to show directly instead of a traceback."""
    try:
        data = json.loads(_first_json_object(raw))
    except json.JSONDecodeError as e:
        raise ValueError(f"not valid JSON: {e}") from e
    try:
        return NameGroupingResult.model_validate(data)
    except ValidationError as e:
        raise ValueError(f"doesn't match the expected shape: {e}") from e


def save_name_groups(out_path: Path, names: list[str], result: NameGroupingResult, source: str) -> dict:
    """Writes the same report shape group_names.py's automated path
    produces, so combine_entities.py can't tell the difference. `source`
    identifies which frontier model produced this (free text, e.g.
    "Claude" or "ChatGPT 5") in place of the local model tag."""
    missing, invented, duplicated = validate_groups(names, result)
    groups = clean_groups(names, result, missing, invented)
    report = {
        "model": source,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "input_name_count": len(names),
        "groups": groups,
        "issues": {
            "missing_from_model_output": missing,
            "invented_by_model": invented,
            "duplicated_across_groups": duplicated,
        },
    }
    atomic_write_json(out_path, report)
    return report
