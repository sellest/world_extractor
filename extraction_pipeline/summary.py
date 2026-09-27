"""R11 — end-of-run Markdown summary. The artifact actually read to decide
whether to trust a run."""
from __future__ import annotations

from pathlib import Path

from .runner import RunReport


def write_summary(report: RunReport, out_path: Path) -> None:
    units = report.units
    quarantined = [u for u in units if u.quarantined]
    cached = [u for u in units if u.skipped_cached]
    blocked = [u for u in units if u.blocked]
    processed = [u for u in units if not u.skipped_cached and not u.quarantined and not u.blocked]

    entity_counts: dict[str, int] = {}
    schema_checks: dict[str, list[int]] = {}
    for u in processed:
        entity_counts[u.schema] = entity_counts.get(u.schema, 0) + u.entity_count
        c, m = schema_checks.get(u.schema, [0, 0])
        schema_checks[u.schema] = [c + u.quote_checks, m + u.quote_matches]

    total_checks = sum(c for c, _ in schema_checks.values())
    total_matches = sum(m for _, m in schema_checks.values())
    overall_rate = (total_matches / total_checks) if total_checks else 1.0

    by_note: dict[str, list[int]] = {}
    for u in processed:
        c, m = by_note.get(u.note_path, [0, 0])
        by_note[u.note_path] = [c + u.quote_checks, m + u.quote_matches]
    worst = sorted(
        ((path, (1 - (m / c)) if c else 0.0) for path, (c, m) in by_note.items()),
        key=lambda x: x[1], reverse=True,
    )[:10]

    lines = [
        "# Extraction Run Summary",
        "",
        f"- Files touched: {len(report.files_processed)}",
        f"- Files skipped (too short): {report.files_skipped_short}",
        f"- Units cached (skipped): {len(cached)}",
        f"- Units quarantined: {len(quarantined)}",
        f"- Units blocked (relationships waiting on a characters pass): {len(blocked)}",
        f"- Total wall time: {report.finished_at - report.started_at:.1f}s",
        "",
        "## Entities extracted per schema",
        "",
    ]
    for schema, count in entity_counts.items():
        lines.append(f"- {schema}: {count}")

    lines += ["", f"## Quote-match rate: {overall_rate:.1%} overall", ""]
    for schema, (c, m) in schema_checks.items():
        rate = (m / c) if c else 1.0
        lines.append(f"- {schema}: {rate:.1%} ({m}/{c})")

    lines += ["", "## Worst 10 files by quote-mismatch rate", ""]
    for path, miss_rate in worst:
        lines.append(f"- {path}: {miss_rate:.1%} mismatched")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
