# tests/test_prompt.py
from router.classify import _ROUTE_TABLE, ROUTES, SYSTEM_PROMPT, build_messages


def test_every_route_is_advertised():
    for name in ROUTES:
        assert name in SYSTEM_PROMPT, f"{name!r} missing from SYSTEM_PROMPT"


def test_route_table_has_one_line_per_route():
    assert len(_ROUTE_TABLE.splitlines()) == len(ROUTES)


def test_build_messages_shape():
    msgs = build_messages([{"role": "user", "content": "hi"}], "and now?")
    assert msgs[0] == {"role": "system", "content": SYSTEM_PROMPT}
    assert msgs[-1] == {"role": "user", "content": "and now?"}
    assert len(msgs) == 3
