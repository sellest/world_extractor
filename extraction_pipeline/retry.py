"""
R7 — retry and quarantine. Structure failures get up to three attempts,
with the validation error appended to the prompt on the second and third
tries. Quote-verification failures are never retried — validation.py
handles those as a separate, non-retried pass, since they're a signal
about the model, not a transient error.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from pydantic import BaseModel

from .ollama_client import OllamaClient
from .providers import CallRejected, ProviderUnavailable
from .validation import StructureError, validate_structure

logger = logging.getLogger("retry")


@dataclass
class CallResult:
    result: BaseModel | None
    raw_response: str | None
    retries: int
    quarantined: bool


def call_with_retry(
    client: OllamaClient,
    model: str,
    base_prompt: str,
    format_schema: dict,
    result_model: type[BaseModel],
    options: dict,
    keep_alive: str,
    max_attempts: int = 3,
    unavailable_attempts: int = 5,
    sleep_fn=time.sleep,
) -> CallResult:
    prompt = base_prompt
    last_raw = None
    for attempt in range(1, max_attempts + 1):
        try:
            raw = _generate_through_outage(
                client, model, prompt, format_schema, options, keep_alive,
                unavailable_attempts, sleep_fn,
            )
        except CallRejected as e:
            # A refusal or a truncated response comes back the same on every
            # attempt, and on a paid API each attempt costs money — so this
            # quarantines at once, carrying the reason in place of a raw
            # response, rather than retrying.
            logger.warning("call rejected, not retrying: %s", e)
            return CallResult(result=None, raw_response=f"[rejected] {e}", retries=attempt - 1, quarantined=True)
        last_raw = raw
        try:
            parsed = validate_structure(raw, result_model)
            return CallResult(result=parsed, raw_response=raw, retries=attempt - 1, quarantined=False)
        except StructureError as e:
            logger.warning("structure validation failed (attempt %d/%d): %s", attempt, max_attempts, e)
            if attempt < max_attempts:
                prompt = (
                    f"{base_prompt}\n\nYour previous response was invalid: {e}\n"
                    "Return ONLY valid JSON matching the required schema."
                )
    return CallResult(result=None, raw_response=last_raw, retries=max_attempts - 1, quarantined=True)


def _generate_through_outage(
    client: OllamaClient,
    model: str,
    prompt: str,
    format_schema: dict,
    options: dict,
    keep_alive: str,
    attempts: int,
    sleep_fn,
) -> str:
    """Rides out a provider that has gone briefly dark — a dropped
    connection, a timeout, a 502 — instead of letting it end a run that
    may have hours left to go.

    Backs off 2s, 4s, 8s... between tries. If it still hasn't cleared, the
    ProviderUnavailable propagates: an outage that outlasts this is not
    something to quarantine a thousand units against, and everything
    already extracted is cached, so stopping costs only the wait."""
    delay = 2.0
    for attempt in range(1, attempts + 1):
        try:
            return client.generate(model, prompt, format_schema, options, keep_alive)
        except ProviderUnavailable as e:
            if attempt == attempts:
                logger.error("provider still unavailable after %d attempts: %s", attempts, e)
                raise
            logger.warning(
                "provider unavailable (attempt %d/%d), retrying in %.0fs: %s",
                attempt, attempts, delay, e,
            )
            sleep_fn(delay)
            delay *= 2
    raise AssertionError("unreachable")  # the loop either returns or raises
