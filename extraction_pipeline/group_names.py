"""
Name grouping: clusters entity names (see list_names.py) that were
extracted independently across chunks/notes and likely refer to the same
real-world character or location — the problem behind cases like
"Каладвен" vs "Каладвен д'Аранетт" ending up as separate entities in
merge.py's exact-match output.

Deliberately NOT part of the main per-note runner: there's no source text
to verify a quote against here, no chunking, no per-note caching — it's
one model call over a flat list of names. In place of quote verification,
the quality gate is completeness: every input name must come back
accounted for exactly once, and any name the model invents is dropped
rather than trusted.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .cache import atomic_write_json
from .config import default_config_path, load_settings
from .list_names import collect_names
from . import api_keys
from .providers import ProviderConfigError, make_client
from .prompt_loader import load_prompt
from .retry import call_with_retry
from .runner import _model_options
from .schemas.name_groups import NameGroupingResult


FRONTIER_GROUPING_MODELS = {"openai": "gpt-6-sol", "anthropic": "claude-opus-5"}


def grouping_provider(settings) -> str | None:
    """Use the extraction provider, or an available API key for local users."""
    if settings.provider in FRONTIER_GROUPING_MODELS:
        return settings.provider
    return next((p for p in ("anthropic", "openai") if api_keys.key_for(p)), None)


def ensure_frontier_groups(root: Path, out: Path, settings) -> dict:
    """Reuse complete groups; otherwise group with Sol/Opus and save atomically.

    Never replace a previous result until the API call and validation succeed.
    Keep the previous report alongside the replacement for review/recovery.
    """
    provider = grouping_provider(settings)
    if provider is None:
        raise ProviderConfigError("Add a Claude or OpenAI API key in System → Setup, or use the manual hand-off.")
    names = sorted(collect_names(root))
    version, _ = load_prompt(settings.prompts_dir / "name_grouping.md")
    previous = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else None
    if previous is not None:
        claimed = [n for g in previous["groups"] for n in g["names"]]
        if (set(names) == set(claimed) and len(claimed) == len(set(claimed))
                and previous.get("prompt_version", version) == version):
            return {**previous, "reused": True}

    # Each name may need its own JSON group, plus room for model reasoning.
    # These API limits belong to the grouping model, not Ollama's num_ctx.
    output_budget = max(24000, math.ceil(sum(len(n) for n in names) / settings.chars_per_token_estimate * 2)
                        + 20 * len(names) + 8192)
    if output_budget > 128000:
        raise ValueError("The name list is too large for one grouping response; use the manual hand-off.")
    grouping_settings = settings.model_copy(update={
        "provider": provider, "model": FRONTIER_GROUPING_MODELS[provider],
        "num_ctx": 1000000, "num_predict": output_budget,
    })
    if names:
        client = make_client(grouping_settings, timeout=1800.0)
        report = group_names(names, grouping_settings, client)
    else:
        report = {
            "model": grouping_settings.model, "prompt_version": version,
            "input_name_count": 0, "groups": [],
            "issues": {"missing_from_model_output": [], "invented_by_model": [], "duplicated_across_groups": []},
        }
    report["provider"] = provider
    if previous is not None:
        atomic_write_json(out.with_name(f"{out.stem}.previous.json"), previous)
    atomic_write_json(out, report)
    return {**report, "reused": False}


def validate_groups(names: list[str], result: NameGroupingResult) -> tuple[list[str], list[str], list[str]]:
    """Returns (missing, invented, duplicated). `missing` = input names the
    model dropped; `invented` = output names that weren't in the input at
    all; `duplicated` = input names the model placed in more than one
    group, despite the prompt saying not to."""
    input_set = set(names)
    output_names = [n for group in result.groups for n in group.names]
    missing = [n for n in names if n not in output_names]
    invented = sorted({n for n in output_names if n not in input_set})
    counts = Counter(output_names)
    duplicated = sorted(n for n, count in counts.items() if count > 1 and n in input_set)
    return missing, invented, duplicated


def clean_groups(names: list[str], result: NameGroupingResult, missing: list[str], invented: list[str]) -> list[dict]:
    """Drops invented names, keeps only a name's first claimed group on a
    duplicate placement, and appends any name the model dropped as its own
    singleton group. Shared by the automated path here and the manual
    frontier-model hand-off in alias_review.py, so a pasted-back result is
    cleaned up identically to an Ollama-generated one."""
    groups = []
    claimed: set[str] = set()  # first group to claim a name wins; later claims are dropped, not kept
    for group in result.groups:
        kept = []
        for name in group.names:
            if name in invented or name in claimed:
                continue
            claimed.add(name)
            kept.append(name)
        if kept:
            groups.append({"names": kept, "confidence": group.confidence})
    for name in missing:  # never silently drop a name the model omitted
        groups.append({"names": [name], "confidence": "high", "note": "ungrouped: model omitted this name"})
    return groups


def group_names(names: list[str], settings, client) -> dict:
    prompt_version, prompt_body = load_prompt(settings.prompts_dir / "name_grouping.md")
    prompt = prompt_body.replace("{{names}}", "\n".join(f"- {n}" for n in names))

    # The model has to echo back every input name across its groups —
    # a truncated output here isn't a retryable fluke, it's a hard cap
    # that'll fail identically every time. Catch it before spending a
    # long call on it, not after.
    estimated_prompt_tokens = len(prompt) / settings.chars_per_token_estimate
    if estimated_prompt_tokens + settings.num_predict > settings.num_ctx:
        raise ValueError(
            f"prompt (~{estimated_prompt_tokens:.0f} tokens) + num_predict ({settings.num_predict}) "
            f"would exceed num_ctx ({settings.num_ctx}) for {len(names)} names — output would be "
            "truncated mid-JSON. Raise num_ctx or num_predict, or shrink the name list."
        )

    call = call_with_retry(
        client=client,
        model=settings.model,
        base_prompt=prompt,
        format_schema=NameGroupingResult.model_json_schema(),
        result_model=NameGroupingResult,
        options=_model_options(settings),
        keep_alive=settings.keep_alive,
    )
    if call.result is None:
        raise RuntimeError(f"name grouping failed after retries; raw response: {call.raw_response}")

    missing, invented, duplicated = validate_groups(names, call.result)
    groups = clean_groups(names, call.result, missing, invented)

    return {
        "model": settings.model,
        "prompt_version": prompt_version,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "input_name_count": len(names),
        "groups": groups,
        "issues": {
            "missing_from_model_output": missing,
            "invented_by_model": invented,
            "duplicated_across_groups": duplicated,
        },
    }


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # names are often non-ASCII; Windows consoles default to a codepage that can't print them
    parser = argparse.ArgumentParser(description="Group entity names likely referring to the same character/location.")
    parser.add_argument("--config", type=Path, default=default_config_path())
    parser.add_argument("--root", type=Path, required=True, help="directory to scan for *.json output files (see list_names.py)")
    parser.add_argument("--out", type=Path, required=True, help="path to write the grouping report to")
    parser.add_argument("--model", help="override the model in config.yaml")
    args = parser.parse_args()

    overrides = {}
    if args.model:
        overrides["model"] = args.model
    # config.yaml's num_predict (8192) is sized for a single note's worth of
    # extracted entities — this call has to echo back EVERY input name
    # across all its groups, which for a whole-vault-sized name list badly
    # overruns that cap and truncates the JSON mid-output. Room to raise it
    # is checked against num_ctx right below, since num_ctx has to cover
    # this (large) prompt plus the output together.
    overrides["num_predict"] = 24000
    settings = load_settings(args.config, **overrides)

    names = sorted(collect_names(args.root))
    # A single call over a whole corpus's worth of names is a much bigger
    # ask than the per-chunk extraction calls RealOllamaClient's default
    # 300s timeout was tuned for (those have topped out around 115s) — 136
    # names alone timed out at 300s, so give this one much more room.
    client = make_client(settings, timeout=1800.0)
    report = group_names(names, settings, client)
    atomic_write_json(args.out, report)

    print(f"{len(names)} input names -> {len(report['groups'])} groups written to {args.out}")
    issues = report["issues"]
    if any(issues.values()):
        print(f"issues: {issues}")


if __name__ == "__main__":
    main()
