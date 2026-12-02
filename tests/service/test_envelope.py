"""RouteEnvelope: the §3.4 request contract, enforced at the pydantic edge.

Two classes of bug these tests exist to stop:
  P.5 "silent decoration" — a model that accepts a field and quietly drops it.
  The old flat RouteRequest had no model_config, so pydantic's default
  extra="ignore" made a caller's tenant/step disappear while the request
  returned 200.
"""
from __future__ import annotations

from contextlib import contextmanager

import pytest
from fastapi import HTTPException
from opentelemetry import trace as otel_trace
from pydantic import ValidationError

from service import tracing
from service.main import RouteEnvelope, route

VALID_TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"


def _body(**overrides) -> dict:
    body: dict = {
        "run_id": "exec-1",
        "tenant": "acme",
        "agent_id": "triage",
        "step": 1,
        "messages": [{"role": "user", "content": "every weekday at 8 post a summary"}],
        "deadline_ms": 5000,
    }
    body.update(overrides)
    return body


def _envelope(**overrides) -> RouteEnvelope:
    return RouteEnvelope(**_body(**overrides))


def _record_classify(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    calls: list[tuple] = []

    def fake(history: list[dict], message: str) -> str:
        calls.append((history, message))
        return "schedule"

    monkeypatch.setattr("service.main.classify", fake)
    return calls


# ── model contract ─────────────────────────────────────────────────────


def test_valid_single_message_envelope_routes_on_that_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _record_classify(monkeypatch)

    resp = route(_envelope(), None)

    assert calls == [([], "every weekday at 8 post a summary")]
    assert resp.route == "schedule"
    assert resp.run_id == "exec-1"


def test_history_excludes_only_the_last_user_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _record_classify(monkeypatch)
    messages = [
        {"role": "user", "content": "idea 1: summarise my inbox"},
        {"role": "assistant", "content": "Daily, or once?"},
        {"role": "user", "content": "proceed with idea 2"},
    ]

    route(_envelope(messages=messages), None)

    assert calls == [
        (
            [
                {"role": "user", "content": "idea 1: summarise my inbox"},
                {"role": "assistant", "content": "Daily, or once?"},
            ],
            "proceed with idea 2",
        )
    ]


def test_a_trailing_assistant_turn_is_history_not_the_routing_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The derivation is "last user message", per the step-1 spec, so a reply
    the workflow already appended does not become the thing being routed."""
    calls = _record_classify(monkeypatch)

    route(
        _envelope(
            messages=[
                {"role": "user", "content": "every weekday at 8 post a summary"},
                {"role": "assistant", "content": "Got it."},
            ]
        ),
        None,
    )

    assert calls == [
        (
            [{"role": "assistant", "content": "Got it."}],
            "every weekday at 8 post a summary",
        )
    ]


def test_empty_messages_is_a_validation_error() -> None:
    with pytest.raises(ValidationError) as excinfo:
        _envelope(messages=[])

    assert excinfo.value.errors()[0]["loc"] == ("messages",)


def test_no_user_message_is_a_422(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_classify(monkeypatch)

    with pytest.raises(HTTPException) as excinfo:
        route(
            _envelope(
                messages=[
                    {"role": "assistant", "content": "Hi! What should I build?"},
                ]
            ),
            None,
        )

    assert excinfo.value.status_code == 422
    assert "user message" in excinfo.value.detail
    assert calls == []


@pytest.mark.parametrize(
    "field", ["run_id", "tenant", "agent_id", "step", "messages", "deadline_ms"]
)
def test_missing_required_field_is_named(field: str) -> None:
    body = _body()
    del body[field]

    with pytest.raises(ValidationError) as excinfo:
        RouteEnvelope(**body)

    assert excinfo.value.errors()[0]["loc"] == (field,)


def test_extra_field_is_rejected_by_name() -> None:
    """P.5: the envelope must not silently accept decoration."""
    with pytest.raises(ValidationError) as excinfo:
        RouteEnvelope(**_body(), foo="bar")

    assert excinfo.value.errors()[0]["loc"] == ("foo",)


@pytest.mark.parametrize(
    "override",
    [
        {"step": 0},
        {"deadline_ms": 0},
        {"tenant": ""},
        {"agent_id": "research"},
    ],
    ids=["step-zero", "deadline-zero", "empty-tenant", "unknown-agent"],
)
def test_out_of_contract_values_are_rejected(override: dict) -> None:
    with pytest.raises(ValidationError):
        _envelope(**override)


# ── traceparent plumbing ───────────────────────────────────────────────


class _FakeSpan:
    """Only the span methods route() calls."""

    def set_attribute(self, key: str, value: object) -> None:
        pass


def _record_spans(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    calls: list[tuple[str, dict]] = []

    @contextmanager
    def fake_route_span(run_id: str, **kwargs: object):
        calls.append((run_id, kwargs))
        yield _FakeSpan()

    monkeypatch.setattr(tracing, "route_span", fake_route_span)
    return calls


def test_absent_trace_does_not_pass_a_parent_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _record_spans(monkeypatch)
    monkeypatch.setattr("service.main.classify", lambda history, message: "unclear")

    route(_envelope(), None)

    assert len(calls) == 1
    _, kwargs = calls[0]
    assert "parent_context" not in kwargs


def test_present_trace_passes_a_parent_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _record_spans(monkeypatch)
    monkeypatch.setattr("service.main.classify", lambda history, message: "unclear")

    route(_envelope(trace={"traceparent": VALID_TRACEPARENT}), None)

    _, kwargs = calls[0]
    remote = otel_trace.get_current_span(kwargs["parent_context"]).get_span_context()
    assert remote.trace_id == int("4bf92f3577b34da6a3ce929d0e0e4736", 16)


def test_invalid_traceparent_degrades_instead_of_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No W3C regex here: extract() ignores a malformed header by contract, and
    this step must not add validation that the propagator does not do."""
    monkeypatch.setattr("service.main.classify", lambda history, message: "unclear")

    resp = route(_envelope(trace={"traceparent": "not-valid"}), None)

    assert resp.route == "unclear"


# ── Idempotency-Key cross-check ────────────────────────────────────────


def test_matching_idempotency_key_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _record_classify(monkeypatch)

    resp = route(_envelope(run_id="exec-7", step=1), "exec-7:1")

    assert resp.route == "schedule"
    assert resp.cached is False
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("header", "body", "reason"),
    [
        ("abc:2", {}, "step disagrees"),
        ("xyz:1", {"run_id": "abc"}, "run_id disagrees"),
    ],
    ids=["wrong-step", "wrong-run"],
)
def test_mismatched_idempotency_key_is_a_400(
    monkeypatch: pytest.MonkeyPatch, header: str, body: dict, reason: str
) -> None:
    calls = _record_classify(monkeypatch)

    with pytest.raises(HTTPException) as excinfo:
        route(_envelope(**body), header)

    assert excinfo.value.status_code == 400, reason
    assert "Idempotency-Key" in excinfo.value.detail
    assert calls == [], "a rejected key must not reach classify()"
