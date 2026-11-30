"""Unit tests for the model-call wiring.

Bypasses the record/replay wrapper so it can assert on the request that would
be sent. Cassettes are keyed on (model, temperature, messages, max_tokens);
they do NOT cover extra_body, so without this file a change to that flag is
invisible to CI.
"""
from types import SimpleNamespace

from router.classify import MAX_TOKENS, MODEL, TEMPERATURE, _chat, _client


def _stub_client(monkeypatch, *, content="code", seen=None):
    class StubCompletions:
        def create(self, **kwargs):
            if seen is not None:
                seen.update(kwargs)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
            )

    client = SimpleNamespace(chat=SimpleNamespace(completions=StubCompletions()))
    monkeypatch.setattr("router.classify._client", lambda: client)
    return client


def test_chat_sends_the_expected_request(monkeypatch):
    seen: dict = {}
    _stub_client(monkeypatch, seen=seen)

    raw_fn = _chat.__wrapped__          # skip the record/replay wrapper
    out = raw_fn(
        messages=[{"role": "user", "content": "hi"}],
        model=MODEL,
        temperature=TEMPERATURE,
        max_tokens=MAX_TOKENS,
    )

    assert out == "code"
    assert seen["model"] == MODEL
    assert seen["temperature"] == TEMPERATURE
    assert seen["max_tokens"] == MAX_TOKENS
    # the assertion cassettes cannot make:
    assert seen["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}


def test_chat_tolerates_null_content(monkeypatch):
    _stub_client(monkeypatch, content=None)

    out = _chat.__wrapped__(
        messages=[{"role": "user", "content": "hi"}],
        model=MODEL,
        temperature=TEMPERATURE,
        max_tokens=MAX_TOKENS,
    )
    assert out == ""


def test_client_built_from_env(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:8080/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")

    _client.cache_clear()               # it's @lru_cache'd
    try:
        client = _client()
        assert str(client.base_url).rstrip("/") == "http://127.0.0.1:8080/v1"
    finally:
        _client.cache_clear()
