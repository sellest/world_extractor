"""Frontier-model clients, with the SDK replaced by a recording fake.

No network and no key: every test drives AnthropicClient / OpenAIClient
through an injected sdk_client, and asserts on the request the pipeline
would have sent and on how each kind of response is handled.
"""
import json
from types import SimpleNamespace

import anthropic
import httpx
import httpx2
import openai
import pytest

from extraction_pipeline import api_keys
from extraction_pipeline.config import Settings
from extraction_pipeline.providers import (
    API_MAX_TOKENS, GIGACHAT_CA_BUNDLE, AnthropicClient, CallRejected, GigaChatClient, OpenAIClient,
    ProviderConfigError, ProviderUnavailable, make_client,
)
from extraction_pipeline.retry import call_with_retry
from extraction_pipeline.schemas.alias_match import AliasMatchResult

SCHEMA = {"type": "object", "properties": {"x": {"type": "string"}},
          "required": ["x"], "additionalProperties": False, "title": "Thing"}
OLLAMA_OPTIONS = {"temperature": 0.0, "seed": 42, "num_ctx": 32768, "num_predict": 8192, "repeat_penalty": 1.1}


def _http_error(cls, status: int):
    response = httpx2.Response(status, request=httpx2.Request("POST", "https://api.example"))
    return cls("nope", response=response, body=None)


# ---------------- Claude ----------------

class _FakeMessages:
    def __init__(self, owner):
        self._owner = owner

    def create(self, **kwargs):
        self._owner.calls.append(kwargs)
        if self._owner.raises:
            raise self._owner.raises
        return self._owner.response


class FakeAnthropic:
    def __init__(self, response=None, raises=None):
        self.response, self.raises, self.calls = response, raises, []
        self.messages = _FakeMessages(self)
        self.beta = SimpleNamespace(messages=_FakeMessages(self))


def _claude_reply(text='{"x": "ok"}', stop_reason="end_turn", thinking=True):
    blocks = [SimpleNamespace(type="thinking", thinking="")] if thinking else []
    blocks.append(SimpleNamespace(type="text", text=text))
    return SimpleNamespace(stop_reason=stop_reason, content=blocks)


def test_claude_returns_the_text_block_after_any_thinking():
    fake = FakeAnthropic(_claude_reply('{"x": "ok"}'))
    out = AnthropicClient("k", sdk_client=fake).generate("claude-sonnet-5", "p", SCHEMA, OLLAMA_OPTIONS, "30m")
    assert out == '{"x": "ok"}'


def test_claude_request_uses_structured_output_and_no_sampling_params():
    # Current Claude models reject temperature/top_p with a 400, and our
    # config carries Ollama's sampling options on every call.
    fake = FakeAnthropic(_claude_reply())
    AnthropicClient("k", sdk_client=fake).generate("claude-sonnet-5", "p", SCHEMA, OLLAMA_OPTIONS, "30m")
    sent = fake.calls[0]
    assert sent["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}}
    for dropped in ("temperature", "seed", "num_ctx", "repeat_penalty", "top_p", "options"):
        assert dropped not in sent


def test_claude_token_ceiling_never_drops_below_the_api_floor():
    # Thinking spends from max_tokens, so Ollama's 8192 would truncate.
    fake = FakeAnthropic(_claude_reply())
    AnthropicClient("k", sdk_client=fake).generate("claude-sonnet-5", "p", SCHEMA, OLLAMA_OPTIONS, "30m")
    assert fake.calls[0]["max_tokens"] == API_MAX_TOKENS


def test_claude_honours_a_larger_requested_ceiling():
    fake = FakeAnthropic(_claude_reply())
    AnthropicClient("k", sdk_client=fake).generate("claude-sonnet-5", "p", SCHEMA, {"num_predict": 24000}, "30m")
    assert fake.calls[0]["max_tokens"] == 24000


def test_refusal_fallback_is_sent_only_for_models_that_support_it():
    fake = FakeAnthropic(_claude_reply())
    client = AnthropicClient("k", sdk_client=fake)

    client.generate("claude-opus-5", "p", SCHEMA, {}, "30m")
    client.generate("claude-sonnet-5", "p", SCHEMA, {}, "30m")

    assert fake.calls[0]["fallbacks"] == "default"
    assert fake.calls[0]["betas"] == ["server-side-fallback-2026-07-01"]
    assert "fallbacks" not in fake.calls[1] and "betas" not in fake.calls[1]


@pytest.mark.parametrize("stop_reason, reason", [("refusal", "declined"), ("max_tokens", "cut off")])
def test_an_unusable_claude_response_is_rejected_not_returned(stop_reason, reason):
    fake = FakeAnthropic(_claude_reply(stop_reason=stop_reason))
    with pytest.raises(CallRejected, match=reason):
        AnthropicClient("k", sdk_client=fake).generate("claude-sonnet-5", "p", SCHEMA, {}, "30m")


@pytest.mark.parametrize("error_cls, status", [
    (anthropic.AuthenticationError, 401), (anthropic.PermissionDeniedError, 403), (anthropic.NotFoundError, 404),
])
def test_a_bad_claude_key_or_model_is_a_configuration_error(error_cls, status):
    fake = FakeAnthropic(raises=_http_error(error_cls, status))
    with pytest.raises(ProviderConfigError):
        AnthropicClient("k", sdk_client=fake).generate("claude-sonnet-5", "p", SCHEMA, {}, "30m")


# ---------------- OpenAI ----------------

class FakeOpenAI:
    def __init__(self, response=None, raises=None):
        self.response, self.raises, self.calls = response, raises, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self.raises:
            raise self.raises
        return self.response


def _openai_reply(content='{"x": "ok"}', finish_reason="stop", refusal=None):
    message = SimpleNamespace(content=content, refusal=refusal)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish_reason)])


def test_openai_returns_the_message_content():
    fake = FakeOpenAI(_openai_reply('{"x": "ok"}'))
    assert OpenAIClient("k", sdk_client=fake).generate("gpt-x", "p", SCHEMA, OLLAMA_OPTIONS, "30m") == '{"x": "ok"}'


def test_openai_request_uses_non_strict_json_schema():
    # Strict mode requires every property to be required; ours have
    # optional fields, so strict would reject the schema outright.
    fake = FakeOpenAI(_openai_reply())
    OpenAIClient("k", sdk_client=fake).generate("gpt-x", "p", SCHEMA, OLLAMA_OPTIONS, "30m")
    fmt = fake.calls[0]["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["schema"] == SCHEMA
    assert fmt["json_schema"]["strict"] is False
    assert fake.calls[0]["max_completion_tokens"] == API_MAX_TOKENS
    assert "temperature" not in fake.calls[0]


def test_openai_refusal_and_truncation_are_rejected():
    with pytest.raises(CallRejected, match="declined"):
        OpenAIClient("k", sdk_client=FakeOpenAI(_openai_reply(content=None, refusal="no"))).generate(
            "gpt-x", "p", SCHEMA, {}, "30m")
    with pytest.raises(CallRejected, match="cut off"):
        OpenAIClient("k", sdk_client=FakeOpenAI(_openai_reply(finish_reason="length"))).generate(
            "gpt-x", "p", SCHEMA, {}, "30m")


def test_a_bad_openai_key_is_a_configuration_error():
    fake = FakeOpenAI(raises=_http_error(openai.AuthenticationError, 401))
    with pytest.raises(ProviderConfigError):
        OpenAIClient("k", sdk_client=fake).generate("gpt-x", "p", SCHEMA, {}, "30m")


# ---------------- GigaChat ----------------

class FakeGigaChat:
    def __init__(self, response=None, raises=None):
        self.response, self.raises, self.calls = response, raises, []

    def chat(self, payload):
        self.calls.append(payload)
        if self.raises:
            raise self.raises
        return self.response


def _giga_reply(content='{"x": "ok"}', finish_reason="stop"):
    message = SimpleNamespace(content=content)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish_reason)])


def _giga_error(cls, status: int, url: str = "https://api.giga.chat/v1/chat/completions"):
    return cls(url, status, b"", httpx.Headers())


def test_gigachat_request_is_one_the_sdk_accepts():
    from gigachat.models import Chat
    fake = FakeGigaChat(_giga_reply())
    out = GigaChatClient("k", sdk_client=fake).generate("GigaChat-2-Max", "p", SCHEMA, OLLAMA_OPTIONS, "30m")
    assert out == '{"x": "ok"}'
    sent = fake.calls[0]
    assert sent["response_format"] == {"type": "json_schema", "schema": SCHEMA, "strict": False}
    assert "temperature" not in sent and sent["max_tokens"] == API_MAX_TOKENS
    Chat.model_validate(sent)  # the SDK's own request model


@pytest.mark.parametrize("finish_reason, reason", [("blacklist", "declined"), ("length", "cut off")])
def test_an_unusable_gigachat_response_is_rejected(finish_reason, reason):
    fake = FakeGigaChat(_giga_reply(finish_reason=finish_reason))
    with pytest.raises(CallRejected, match=reason):
        GigaChatClient("k", sdk_client=fake).generate("GigaChat-2", "p", SCHEMA, {}, "30m")


@pytest.mark.parametrize("status", [401, 402, 403, 404])
def test_gigachat_key_quota_or_model_problems_stop_the_run(status):
    from gigachat import exceptions as gx
    cls = {401: gx.AuthenticationError, 402: gx.ResponseError, 403: gx.ForbiddenError, 404: gx.NotFoundError}[status]
    fake = FakeGigaChat(raises=_giga_error(cls, status))
    with pytest.raises(ProviderConfigError):
        GigaChatClient("k", sdk_client=fake).generate("GigaChat-2", "p", SCHEMA, {}, "30m")


def test_a_malformed_gigachat_key_stops_the_run():
    # Observed live: Sber's OAuth server answers a garbled key with a 400.
    from gigachat import exceptions as gx
    error = _giga_error(gx.BadRequestError, 400, url="https://ngw.devices.sberbank.ru:9443/api/v2/oauth")
    with pytest.raises(ProviderConfigError, match="sign in"):
        GigaChatClient("k", sdk_client=FakeGigaChat(raises=error)).generate("GigaChat-2", "p", SCHEMA, {}, "30m")


def test_the_bundled_russian_ca_loads():
    import ssl
    ctx = ssl.create_default_context(cafile=str(GIGACHAT_CA_BUNDLE))
    assert any("Russian Trusted" in str(c.get("subject")) for c in ctx.get_ca_certs())


# ---------------- retry: a rejected call is not paid for three times ----------------

class _Rejecting:
    def __init__(self):
        self.calls = 0

    def generate(self, *args, **kwargs):
        self.calls += 1
        raise CallRejected("declined")


def test_a_rejected_call_is_quarantined_without_retrying():
    client = _Rejecting()
    result = call_with_retry(client, "m", "p", AliasMatchResult.model_json_schema(), AliasMatchResult, {}, "30m")
    assert client.calls == 1
    assert result.quarantined and result.result is None
    assert "declined" in result.raw_response


# ---------------- make_client ----------------

def _settings(provider: str, model: str = "m") -> Settings:
    return Settings(vault_path=".", output_path=".", provider=provider, model=model)


@pytest.fixture
def no_keys(monkeypatch, tmp_path):
    monkeypatch.setenv("WORLD_API_KEYS", str(tmp_path / "keys.json"))
    for env in api_keys.ENV_VARS.values():
        monkeypatch.delenv(env, raising=False)


def test_make_client_routes_by_provider(no_keys, monkeypatch):
    from extraction_pipeline.ollama_client import RealOllamaClient
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oa")
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "giga")
    assert isinstance(make_client(_settings("ollama")), RealOllamaClient)
    assert isinstance(make_client(_settings("anthropic")), AnthropicClient)
    assert isinstance(make_client(_settings("openai")), OpenAIClient)
    assert isinstance(make_client(_settings("gigachat")), GigaChatClient)


def test_make_client_without_a_key_says_where_to_add_one(no_keys):
    with pytest.raises(ProviderConfigError, match="ANTHROPIC_API_KEY"):
        make_client(_settings("anthropic"))


def test_make_client_rejects_an_unknown_provider(no_keys):
    with pytest.raises(ProviderConfigError, match="unknown provider"):
        make_client(_settings("gemini"))


# ---------------- api_keys ----------------

def test_a_saved_key_is_used_when_no_env_var_is_set(no_keys):
    api_keys.save_key("anthropic", "personal", "  sk-saved  ")
    assert api_keys.key_for("anthropic") == "sk-saved"
    assert api_keys.key_source("anthropic") == "personal"


def test_several_keys_live_side_by_side_and_one_is_active(no_keys):
    api_keys.save_key("anthropic", "personal", "sk-personal")
    api_keys.save_key("anthropic", "work", "sk-work")

    assert api_keys.key_names("anthropic") == ["personal", "work"]
    # saving selects what you just pasted
    assert api_keys.key_for("anthropic") == "sk-work"

    api_keys.select_key("anthropic", "personal")
    assert api_keys.key_for("anthropic") == "sk-personal"
    assert api_keys.active_name("anthropic") == "personal"


def test_saving_the_same_name_twice_replaces_that_key(no_keys):
    api_keys.save_key("openai", "mine", "sk-old")
    api_keys.save_key("openai", "mine", "sk-new")
    assert api_keys.key_names("openai") == ["mine"]
    assert api_keys.key_for("openai") == "sk-new"


def test_each_provider_keeps_its_own_keys(no_keys):
    api_keys.save_key("anthropic", "personal", "sk-ant")
    api_keys.save_key("gigachat", "personal", "giga")
    assert api_keys.key_for("anthropic") == "sk-ant"
    assert api_keys.key_for("gigachat") == "giga"


def test_an_env_var_outranks_every_saved_key(no_keys, monkeypatch):
    api_keys.save_key("anthropic", "personal", "sk-saved")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    assert api_keys.key_for("anthropic") == "sk-env"
    assert api_keys.key_source("anthropic") == "environment"


def test_forgetting_the_active_key_falls_back_to_another(no_keys):
    api_keys.save_key("anthropic", "personal", "sk-personal")
    api_keys.save_key("anthropic", "work", "sk-work")  # active

    api_keys.forget_key("anthropic", "work")

    assert api_keys.key_names("anthropic") == ["personal"]
    assert api_keys.key_for("anthropic") == "sk-personal"


def test_forgetting_a_key_leaves_the_other_providers(no_keys):
    api_keys.save_key("anthropic", "a", "ka")
    api_keys.save_key("openai", "o", "ko")
    api_keys.forget_key("anthropic")
    assert api_keys.key_for("anthropic") is None
    assert api_keys.key_for("openai") == "ko"


def test_a_key_saved_before_names_existed_is_still_usable(no_keys, tmp_path):
    # File written by the previous version: one bare key per provider.
    (tmp_path / "keys.json").write_text(json.dumps({"anthropic": "sk-old"}), encoding="utf-8")

    assert api_keys.key_for("anthropic") == "sk-old"
    assert api_keys.key_names("anthropic") == [api_keys.LEGACY_NAME]

    api_keys.save_key("anthropic", "new", "sk-new")  # rewrites it in the new shape
    assert sorted(api_keys.key_names("anthropic")) == ["new", "saved"]
    assert api_keys.key_for("anthropic") == "sk-new"


def test_keys_are_not_written_anywhere_near_the_repo(no_keys, tmp_path):
    api_keys.save_key("openai", "mine", "o")
    assert json.loads((tmp_path / "keys.json").read_text(encoding="utf-8")) == {
        "openai": {"keys": {"mine": "o"}, "active": "mine"}
    }
    assert api_keys.DEFAULT_KEYS_PATH.parent.name == ".world_index"


# ---------------- a 429 must not end the run in a traceback ----------------

def _rate_limit(cls, message: str):
    response = httpx2.Response(429, request=httpx2.Request("POST", "https://api.example"))
    return cls(message, response=response, body=None)


def test_an_exhausted_account_says_so_instead_of_crashing():
    # Observed live: OpenAI answers 429 "You have no credits remaining"
    # for an account with no balance. Every later call fails identically,
    # so the run has to stop with a sentence, not a stack trace.
    error = _rate_limit(openai.RateLimitError, "You have no credits remaining. insufficient_quota")
    with pytest.raises(ProviderConfigError, match="out of credit"):
        OpenAIClient("k", sdk_client=FakeOpenAI(raises=error)).generate("gpt-x", "p", SCHEMA, {}, "30m")


def test_being_rate_limited_stops_the_run_and_says_what_to_change():
    error = _rate_limit(anthropic.RateLimitError, "rate_limit_error: too many requests")
    with pytest.raises(ProviderConfigError, match="concurrency"):
        AnthropicClient("k", sdk_client=FakeAnthropic(raises=error)).generate("claude-sonnet-5", "p", SCHEMA, {}, "30m")


def test_a_stopped_run_loses_nothing_already_extracted():
    # The message promises this; the cache is what keeps the promise.
    error = _rate_limit(openai.RateLimitError, "rate limit exceeded")
    with pytest.raises(ProviderConfigError, match="re-running skips it"):
        OpenAIClient("k", sdk_client=FakeOpenAI(raises=error)).generate("gpt-x", "p", SCHEMA, {}, "30m")


# ---------------- a provider that has gone dark ----------------

def _server_error(cls):
    """A 5xx / transport failure, built the way each SDK builds its own."""
    if cls in (anthropic.APIConnectionError, openai.APIConnectionError):
        return cls(request=httpx2.Request("POST", "https://api.example"))
    if cls in (anthropic.APITimeoutError, openai.APITimeoutError):
        return cls(request=httpx2.Request("POST", "https://api.example"))
    return _http_error(cls, 503)


@pytest.mark.parametrize("error_cls", [
    openai.APIConnectionError, openai.APITimeoutError, openai.InternalServerError,
])
def test_an_unreachable_openai_is_unavailable_not_misconfigured(error_cls):
    fake = FakeOpenAI(raises=_server_error(error_cls))
    with pytest.raises(ProviderUnavailable):
        OpenAIClient("k", sdk_client=fake).generate("gpt-x", "p", SCHEMA, OLLAMA_OPTIONS, "30m")


@pytest.mark.parametrize("error_cls", [
    anthropic.APIConnectionError, anthropic.APITimeoutError, anthropic.InternalServerError,
])
def test_an_unreachable_claude_is_unavailable_not_misconfigured(error_cls):
    fake = FakeAnthropic(raises=_server_error(error_cls))
    with pytest.raises(ProviderUnavailable):
        AnthropicClient("k", sdk_client=fake).generate("claude-sonnet-5", "p", SCHEMA, {}, "30m")


class _FlakyClient:
    """Unavailable for the first `outages` calls, then answers."""

    _REPLY = ('{"matches_existing": false, "matched_canonical_name": null, '
              '"confidence": "low", "reasoning": "n/a"}')

    def __init__(self, outages: int, reply=_REPLY):
        self.outages, self.reply, self.calls = outages, reply, 0

    def generate(self, *args, **kwargs):
        self.calls += 1
        if self.calls <= self.outages:
            raise ProviderUnavailable("503 Service Unavailable")
        return self.reply


def test_a_brief_outage_is_ridden_out_and_the_run_continues():
    client = _FlakyClient(outages=3)
    slept = []
    result = call_with_retry(
        client, "gpt-x", "p", SCHEMA, AliasMatchResult, OLLAMA_OPTIONS, "30m",
        sleep_fn=slept.append,
    )
    assert result.result is not None
    assert client.calls == 4
    assert slept == [2.0, 4.0, 8.0]  # backs off rather than hammering


def test_an_outage_that_never_clears_stops_the_run_instead_of_quarantining():
    # A thousand units quarantined against a dead provider is worse than
    # stopping: the units are lost work, and the cache makes resuming free.
    client = _FlakyClient(outages=99)
    with pytest.raises(ProviderUnavailable):
        call_with_retry(
            client, "gpt-x", "p", SCHEMA, AliasMatchResult, OLLAMA_OPTIONS, "30m",
            sleep_fn=lambda _: None,
        )
    assert client.calls == 5  # unavailable_attempts, then it gives up


def test_provider_unavailable_reaches_the_clis_one_line_handler():
    # The CLI catches ProviderConfigError to print "error: ..." and exit 2;
    # an outage has to travel that path rather than as a traceback.
    assert issubclass(ProviderUnavailable, ProviderConfigError)
