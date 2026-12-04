"""
Model clients behind one interface (ModelClient): `generate()` takes a
prompt and a JSON schema and returns the model's raw JSON text. Everything
above that - structure validation, retries, quarantine - is shared, so the
pipeline doesn't know or care which provider answered.

Two outcomes the rest of the pipeline does have to know about, expressed as
exceptions:

- CallRejected: the call completed but its output is unusable and asking
  again won't change that - a safety refusal, or a response cut off at the
  token limit. Retrying either spends money to get the same answer, so the
  unit is quarantined immediately (see retry.py).
- ProviderConfigError: no key, a wrong key, or a model the account can't
  use. Every remaining call would fail identically, so the run stops with a
  message saying what to fix.
"""
from __future__ import annotations

from typing import Protocol

from . import api_keys

# Output ceiling for one extraction call. Thinking counts against it on
# Claude, so it is sized well above what a chunk's JSON needs; group_names
# asks for more because it echoes back every name in the world.
API_MAX_TOKENS = 16000

# Claude models that get server-side refusal fallback: on a safety decline
# the API re-runs the request on a fallback model inside the same call. The
# parameter is rejected on models that don't support it, so it's opt-in per
# model rather than sent on every request.
REFUSAL_FALLBACK_MODELS = {"claude-opus-5", "claude-fable-5-1"}
REFUSAL_FALLBACK_BETA = "server-side-fallback-2026-07-01"

PROVIDERS = {"anthropic": "Claude", "openai": "ChatGPT"}


class ModelClient(Protocol):
    def generate(self, model: str, prompt: str, format_schema: dict, max_tokens: int) -> str:
        """Return the model's raw text response (expected to be JSON)."""
        ...

class CallRejected(Exception):
    """Completed, but the output can't be used and a retry won't help."""


class ProviderConfigError(Exception):
    """Configuration the user has to fix; every further call would fail too."""


class ProviderUnavailable(ProviderConfigError):
    """The provider is reachable-in-principle but not answering right now:
    a connection failure, a timeout, or a 5xx. Unlike a bad key this may
    clear on its own, so retry.py backs off and tries again — but if it
    doesn't clear, it ends the run with a message rather than quarantining
    a thousand units against an outage. Subclasses ProviderConfigError so
    the CLI's existing handler reports it as one line, not a traceback."""


# Words the providers use when the account is out of money rather than
# going too fast. Both arrive as HTTP 429, and the difference decides
# whether waiting could ever help.
_OUT_OF_CREDIT = ("insufficient_quota", "credit_balance", "credits remaining", "billing", "quota")


def _rate_limit_error(provider: str, error: Exception) -> ProviderConfigError:
    """A 429 the SDK already retried through. Either way the run stops:
    the alternative is every remaining unit failing the same way, one
    traceback at a time."""
    text = str(error).lower()
    if any(word in text for word in _OUT_OF_CREDIT):
        return ProviderConfigError(
            f"{provider}: the account is out of credit — top it up, or switch provider in the dashboard "
            f"(System > Setup)"
        )
    return ProviderConfigError(
        f"{provider} rate-limited this run and kept doing so after the SDK's own retries — wait, or lower "
        f"`concurrency` in config.yaml. Nothing already extracted is lost; re-running skips it."
    )


class AnthropicClient:
    def __init__(self, api_key: str, timeout: float = 900.0, sdk_client=None):
        if sdk_client is None:
            import anthropic
            sdk_client = anthropic.Anthropic(api_key=api_key, timeout=timeout)
        self._client = sdk_client

    def generate(self, model: str, prompt: str, format_schema: dict, max_tokens: int) -> str:
        import anthropic

        request = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
            # Structured outputs constrain the response to the schema. No
            # temperature or seed: current Claude models reject sampling
            # parameters with a 400.
            "output_config": {"format": {"type": "json_schema", "schema": format_schema}},
        }
        try:
            if model in REFUSAL_FALLBACK_MODELS:
                response = self._client.beta.messages.create(
                    **request, betas=[REFUSAL_FALLBACK_BETA], fallbacks="default",
                )
            else:
                response = self._client.messages.create(**request)
        except anthropic.RateLimitError as e:
            raise _rate_limit_error("Claude", e) from e
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
            raise ProviderConfigError(f"Claude rejected the API key: {e}") from e
        except anthropic.NotFoundError as e:
            raise ProviderConfigError(f"Claude has no model {model!r} for this key: {e}") from e
        except (anthropic.APIConnectionError, anthropic.APITimeoutError, anthropic.InternalServerError) as e:
            raise ProviderUnavailable(f"Claude is not responding: {e}") from e

        if response.stop_reason == "refusal":
            raise CallRejected("Claude declined this content")
        if response.stop_reason == "max_tokens":
            raise CallRejected(f"response cut off at {request['max_tokens']} tokens")
        # Thinking blocks can precede the answer; the JSON is the text block.
        text = next((block.text for block in response.content if block.type == "text"), None)
        if text is None:
            raise CallRejected("Claude returned no text")
        return text


class OpenAIClient:
    def __init__(self, api_key: str, timeout: float = 900.0, sdk_client=None):
        if sdk_client is None:
            import openai
            sdk_client = openai.OpenAI(api_key=api_key, timeout=timeout)
        self._client = sdk_client

    def generate(self, model: str, prompt: str, format_schema: dict, max_tokens: int) -> str:
        import openai

        try:
            response = self._client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
                max_completion_tokens=max_tokens,
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": format_schema.get("title") or "result",
                        "schema": format_schema,
                        # Strict mode demands every property be required, and
                        # ours have genuinely optional fields. Non-strict still
                        # steers the output, and retry.py validates it anyway.
                        "strict": False,
                    },
                },
            )
        except openai.RateLimitError as e:
            raise _rate_limit_error("OpenAI", e) from e
        except (openai.AuthenticationError, openai.PermissionDeniedError) as e:
            raise ProviderConfigError(f"OpenAI rejected the API key: {e}") from e
        except openai.NotFoundError as e:
            raise ProviderConfigError(f"OpenAI has no model {model!r} for this key: {e}") from e
        except (openai.APIConnectionError, openai.APITimeoutError, openai.InternalServerError) as e:
            raise ProviderUnavailable(f"OpenAI is not responding: {e}") from e

        choice = response.choices[0]
        if getattr(choice.message, "refusal", None):
            raise CallRejected(f"OpenAI declined this content: {choice.message.refusal}")
        if choice.finish_reason == "length":
            raise CallRejected(f"response cut off at {max_tokens} tokens")
        if not choice.message.content:
            raise CallRejected("OpenAI returned no text")
        return choice.message.content


_API_CLIENTS = {"anthropic": AnthropicClient, "openai": OpenAIClient}


def make_client(settings, timeout: float = 900.0):
    """The client for whichever provider the settings name."""
    if settings.provider not in _API_CLIENTS:
        raise ProviderConfigError(
            f"unknown provider {settings.provider!r}; use one of {sorted(PROVIDERS)}"
        )
    key = api_keys.key_for(settings.provider)
    if not key:
        raise ProviderConfigError(
            f"no API key for {PROVIDERS[settings.provider]} - add one in the dashboard "
            f"(System > Setup) or set {api_keys.ENV_VARS[settings.provider]}"
        )
    return _API_CLIENTS[settings.provider](key, timeout=timeout)


# Non-chat model families an OpenAI account also lists. None of them can
# answer a structured-output chat request, so offering them would only fail
# later, mid-run.
_OPENAI_NON_CHAT = ("embedding", "whisper", "tts", "dall-e", "moderation", "transcribe",
                    "audio", "realtime", "image", "search", "davinci", "babbage")


def list_models(provider: str, api_key: str) -> list[str]:
    """Model ids the key can use, for the dashboard's picker. Asked of the
    provider rather than hard-coded, so new models show up without an
    update."""
    try:
        if provider == "anthropic":
            import anthropic
            return [m.id for m in anthropic.Anthropic(api_key=api_key).models.list()]
        if provider == "openai":
            import openai
            ids = [m.id for m in openai.OpenAI(api_key=api_key).models.list()]
            return sorted(i for i in ids if not any(tag in i for tag in _OPENAI_NON_CHAT))
    except Exception as e:  # shown to the user as text; the type doesn't help them
        raise ProviderConfigError(f"couldn't list models: {e}") from e
    raise ProviderConfigError(f"no model list for provider {provider!r}")


class FakeClient:
    """Test double. `responses` is consumed in order; a callable entry is
    invoked with (model, prompt, format_schema, max_tokens) instead of being
    returned verbatim, so a test can vary behaviour per call (e.g. fail
    twice then succeed)."""

    def __init__(self, responses: list):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def generate(self, model: str, prompt: str, format_schema: dict, max_tokens: int) -> str:
        self.calls.append({"model": model, "prompt": prompt, "format_schema": format_schema, "max_tokens": max_tokens})
        if not self._responses:
            raise AssertionError("FakeClient ran out of canned responses")
        item = self._responses.pop(0)
        return item(model, prompt, format_schema, max_tokens) if callable(item) else item
