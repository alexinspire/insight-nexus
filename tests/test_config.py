import pytest

from router.config import load_connection


def test_missing_base_url_raises(monkeypatch):
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="LLM_BASE_URL is not set"):
        load_connection()


def test_strips_trailing_crlf(monkeypatch):
    # the exact bug that cost you a record run
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:8080/v1\r\n")
    monkeypatch.setenv("LLM_API_KEY", "no-key\r\n")
    c = load_connection()
    assert c.base_url == "http://127.0.0.1:8080/v1"
    assert c.api_key == "no-key"


def test_api_key_defaults(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:8080/v1")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    assert load_connection().api_key == "no-key"
