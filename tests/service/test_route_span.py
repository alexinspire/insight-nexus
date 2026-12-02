from __future__ import annotations

import time

import pytest
from fastapi import HTTPException
from opentelemetry.propagate import extract
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from service import idempotency, tracing
from service.main import RouteEnvelope, route

# A W3C example traceparent; its trace-id is the assertion anchor below.
VALID_TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
PARENT_TRACE_ID = int("4bf92f3577b34da6a3ce929d0e0e4736", 16)


def _envelope(**overrides) -> RouteEnvelope:
    body: dict = {
        "run_id": "exec-7",
        "tenant": "acme",
        "agent_id": "triage",
        "step": 1,
        "messages": [{"role": "user", "content": "every weekday at 8 post a summary"}],
        "deadline_ms": 5000,
    }
    body.update(overrides)
    return RouteEnvelope(**body)


def _tracer_of(mem: InMemorySpanExporter):
    return tracing.build_provider(span_exporter=mem).get_tracer(tracing.TRACER_NAME)


def _memory_tracer(monkeypatch: pytest.MonkeyPatch) -> InMemorySpanExporter:
    mem = InMemorySpanExporter()
    tracer = _tracer_of(mem)
    monkeypatch.setattr(tracing, "get_tracer", lambda: tracer)
    return mem


def test_route_span_carries_run_id_and_route(monkeypatch: pytest.MonkeyPatch) -> None:
    mem = _memory_tracer(monkeypatch)
    monkeypatch.setattr("service.main.classify", lambda history, message: "schedule")

    resp = route(_envelope(), None)

    assert resp.route == "schedule"
    assert resp.cached is False

    attrs = dict(mem.get_finished_spans()[0].attributes)
    assert attrs["run_id"] == "exec-7"
    assert attrs["route"] == "schedule"
    assert attrs["cached"] is False
    assert attrs["deadline_ms"] == 5000


def test_route_span_carries_envelope_dimensions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """tenant/agent_id/step/tool_* must land on the span, not just on the body."""
    mem = _memory_tracer(monkeypatch)
    monkeypatch.setattr("service.main.classify", lambda history, message: "workflow")

    resp = route(
        _envelope(
            tenant="acme-eu",
            step=3,
            tool_results=[
                {"tool": "postgres", "ok": True, "result": {"rows": 2}},
                {"tool": "telegram", "ok": False},
            ],
        ),
        None,
    )

    assert resp.route == "workflow"
    attrs = dict(mem.get_finished_spans()[0].attributes)
    assert attrs["tenant"] == "acme-eu"
    assert attrs["agent_id"] == "triage"
    assert attrs["step"] == 3
    assert attrs["tool_count"] == 2
    assert attrs["tool_names"] == ("postgres", "telegram")


def test_route_span_marks_cached_run(monkeypatch: pytest.MonkeyPatch) -> None:
    mem = _memory_tracer(monkeypatch)
    monkeypatch.setattr(
        idempotency,
        "get_or_create",
        lambda key, compute: (
            {"route": "code", "latency_ms": 3, "run_id": "exec-8"},
            True,
        ),
    )

    resp = route(_envelope(run_id="exec-8"), "exec-8:1")

    assert resp.cached is True
    attrs = dict(mem.get_finished_spans()[0].attributes)
    assert attrs["cached"] is True
    assert attrs["idempotency_key"] == "exec-8:1"
    assert attrs["run_id"] == "exec-8"


def test_route_span_records_deadline_as_error(monkeypatch: pytest.MonkeyPatch) -> None:
    mem = _memory_tracer(monkeypatch)

    def slow(history: list[dict], message: str) -> str:
        time.sleep(0.05)
        return "code"

    monkeypatch.setattr("service.main.classify", slow)

    with pytest.raises(HTTPException) as excinfo:
        route(_envelope(run_id="exec-9", deadline_ms=1), None)

    assert excinfo.value.status_code == 504

    span = mem.get_finished_spans()[0]
    assert span.status.status_code.name == "ERROR"
    assert span.attributes["run_id"] == "exec-9"


def test_route_span_inherits_parent_context_trace_id() -> None:
    mem = InMemorySpanExporter()
    parent_ctx = extract({"traceparent": VALID_TRACEPARENT})

    with tracing.route_span(
        "exec-9:1", tracer=_tracer_of(mem), parent_context=parent_ctx
    ) as span:
        assert span.get_span_context().trace_id == PARENT_TRACE_ID

    assert mem.get_finished_spans()[0].context.trace_id == PARENT_TRACE_ID


def test_route_span_without_parent_context_starts_a_root_trace() -> None:
    mem = InMemorySpanExporter()

    with tracing.route_span("exec-9:2", tracer=_tracer_of(mem)) as span:
        trace_id = span.get_span_context().trace_id
        parent = span.parent

    assert trace_id != 0
    assert trace_id != PARENT_TRACE_ID
    assert parent is None
