"""R10 — command-line interface."""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .config import default_config_path, load_settings
from .layers import EXTRACTABLE_LAYERS, describe
from .providers import PROVIDERS, ProviderConfigError, make_client
from .runner import dry_run, run
from .summary import write_summary

DEFAULT_CONFIG = default_config_path()


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract structured records from Markdown notes with Claude or OpenAI.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--vault", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--schema", action="append",
                        help="an entity type (or relationships) to extract; repeatable; default: every "
                             "type in the world's entity_types.yaml")
    parser.add_argument("--only", action="append", help="repeatable; glob against vault-relative note path, OR'd together")
    parser.add_argument("--sample", type=int)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--layer", choices=EXTRACTABLE_LAYERS,
                        help="what these notes are — "
                             + "; ".join(describe(name) for name in EXTRACTABLE_LAYERS))
    parser.add_argument("--provider", choices=sorted(PROVIDERS), help="where --model runs; default: config.yaml")
    parser.add_argument("--model")
    parser.add_argument("--concurrency", type=int)
    parser.add_argument("--max-chunk-chars", type=int, dest="max_chunk_chars",
                        help="cap one chunk's content; smaller chunks yield markedly more facts "
                             "per character on long prose (default: 2500)")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--status-file", type=Path, help="write live JSON progress here as the run proceeds (for control/app.py)")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    overrides = {}
    if args.vault:
        overrides["vault_path"] = args.vault
    if args.out:
        overrides["output_path"] = args.out
    if args.layer:
        overrides["layer"] = args.layer
    if args.provider:
        overrides["provider"] = args.provider
    if args.model:
        overrides["model"] = args.model
    if args.concurrency:
        overrides["concurrency"] = args.concurrency
    if args.max_chunk_chars:
        overrides["max_chunk_chars"] = args.max_chunk_chars
    settings = load_settings(args.config, **overrides)

    try:
        client = make_client(settings)
    except ProviderConfigError as e:
        # A missing or rejected key: say what to fix, not a traceback.
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    schemas = args.schema or None

    # A key that stops working mid-run (no credit, rate limited) raises
    # the same way a missing one does — and ends the run either way, so
    # it gets the same one-line report rather than a traceback. Whatever
    # was extracted before it is cached and skipped on the next attempt.
    try:
        if args.dry_run:
            result = dry_run(settings, client, schemas, only_glob=args.only)
            print(f"files: {result['files']}")
            print(f"chunks: {result['chunks']}")
            print(f"projected calls: {result['projected_calls']}")
            print(f"sample call times (s): {[f'{t:.2f}' for t in result['sample_call_seconds']]}")
            print(f"estimated total runtime: {result['estimated_total_seconds'] / 60:.1f} min")
            return

        report = run(
            settings, client, schemas=schemas, only_glob=args.only,
            sample=args.sample, limit=args.limit, force=args.force,
            concurrency=args.concurrency, status_path=args.status_file,
        )
    except (ProviderConfigError, ValueError) as e:
        # ValueError: an unknown --schema or a malformed entity_types.yaml.
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    summary_path = settings.output_path / "result" / "RUN_SUMMARY.md"
    write_summary(report, summary_path)
    print(f"\nsummary written to {summary_path}")


if __name__ == "__main__":
    main()
