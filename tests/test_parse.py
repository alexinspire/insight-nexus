# tests/test_parse.py
import pytest

from router.parse import parse_route

ALLOWED = ("code", "workflow", "unclear")


@pytest.mark.parametrize("raw,expected", [
    ("code", "code"),
    ("  code  ", "code"),
    ("code.", "code"),
    ("CODE", "code"),
    ("route: code", "code"),
])
def test_accepts(raw, expected):
    assert parse_route(raw, ALLOWED) == expected


@pytest.mark.parametrize("raw", ["", None, "banana", "strategic"])
def test_rejects_loudly(raw, capsys):
    assert parse_route(raw, ALLOWED) == "unclear"
    assert "REJECTED" in capsys.readouterr().err
