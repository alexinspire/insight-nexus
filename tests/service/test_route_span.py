from __future__ import annotations

import time

import pytest
from fastapi import HTTPException
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from service import idempotency, tracing
from service.main import RouteRequest, route


def _memory_tracer(monkeypatch: pytest.MonkeyPatch) -> InMemorySpanExporter:
    mem = InMemorySpanExporter()
    tracer = tracing.build_provider(span_exporter=mem).get_tracer(tracing.TRACER_NAME)
    monkeypatch.setattr(tracing, "get_tracer", lambda: tracer)
    return mem


def test_route_span_carries_run_id_and_route(monkeypatch: pytest.MonkeyPatch) -> None:
    mem = _memory_tracer(monkeypatch)
    monkeypatch.setattr("service.main.classify", lambda history, message: "schedule")

    resp = route(
        RouteRequest(message="every weekday at 8 post a summary", run_id="exec-7"),
        None,
    )

    assert resp.route == "schedule"
    assert resp.cached is False

    attrs = dict(mem.get_finished_spans()[0].attributes)
    assert attrs["run_id"] == "exec-7"
    assert attrs["route"] == "schedule"
    assert attrs["cached"] is False
    assert attrs["deadline_ms"] == 5000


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

    resp = route(RouteRequest(message="fix my loop", run_id="exec-8"), "exec-8:1")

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
        route(RouteRequest(message="slow one", run_id="exec-9", deadline_ms=1), None)

    assert excinfo.value.status_code == 504

    span = mem.get_finished_spans()[0]
    assert span.status.status_code.name == "ERROR"
    assert span.attributes["run_id"] == "exec-9"


def test_route_span_without_run_id_has_no_attribute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A request with no run_id is uncorrelated, and that must be visible as an
    absent attribute rather than a fabricated one."""
    mem = _memory_tracer(monkeypatch)
    monkeypatch.setattr("service.main.classify", lambda history, message: "unclear")

    route(RouteRequest(message="hello"), None)

    assert "run_id" not in dict(mem.get_finished_spans()[0].attributes)
