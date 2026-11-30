from __future__ import annotations

import inspect

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from service import tracing


def _tracer(mem: InMemorySpanExporter):
    return tracing.build_provider(span_exporter=mem).get_tracer(tracing.TRACER_NAME)


def test_run_id_attribute_lands_on_span() -> None:
    mem = InMemorySpanExporter()
    tracer = _tracer(mem)

    token = tracing.set_run_id("exec-1:1")
    try:
        with tracer.start_as_current_span(
            "route", attributes=tracing.span_attributes()
        ):
            pass
    finally:
        tracing.reset_run_id(token)

    spans = mem.get_finished_spans()
    assert [s.name for s in spans] == ["route"]
    assert dict(spans[0].attributes) == {"run_id": "exec-1:1"}


def test_no_run_id_means_no_attribute() -> None:
    mem = InMemorySpanExporter()
    with _tracer(mem).start_as_current_span(
        "healthz", attributes=tracing.span_attributes()
    ):
        pass
    assert dict(mem.get_finished_spans()[0].attributes) == {}


def test_unknown_exporter_fails_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_EXPORTER", "datadog")
    with pytest.raises(ValueError, match="OTEL_EXPORTER must be one of"):
        tracing._processor_from_env()


def test_chat_takes_no_trace_kwargs() -> None:
    """Cassettes are keyed on sha256(model, temperature, messages, **kw).
    A trace kwarg on _chat invalidates all 15 recordings (H.2)."""
    from router.classify import _chat

    params = set(inspect.signature(_chat).parameters)
    leaked = params & {"run_id", "trace", "traceparent", "otel", "span"}
    assert not leaked, f"trace plumbing leaked into _chat signature: {leaked}"

def test_route_span_carries_run_id() -> None:
    mem = InMemorySpanExporter()

    with tracing.route_span("exec-9:1", tracer=_tracer(mem)) as span:
        span.set_attribute("route", "schedule")

    finished = mem.get_finished_spans()
    assert [s.name for s in finished] == ["route"]
    attrs = dict(finished[0].attributes)
    assert attrs["run_id"] == "exec-9:1"
    assert attrs["route"] == "schedule"


def test_route_span_resets_contextvar_after_success() -> None:
    mem = InMemorySpanExporter()
    with tracing.route_span("exec-9:2", tracer=_tracer(mem)):
        assert tracing.run_id_var.get() == "exec-9:2"
    assert tracing.run_id_var.get() == ""


def test_route_span_resets_contextvar_on_error() -> None:
    mem = InMemorySpanExporter()
    with pytest.raises(RuntimeError, match="boom"), tracing.route_span(
        "exec-9:3", tracer=_tracer(mem)
    ):
        raise RuntimeError("boom")
    assert tracing.run_id_var.get() == ""


def test_route_span_marks_span_error_on_exception() -> None:
    mem = InMemorySpanExporter()
    with pytest.raises(RuntimeError, match="boom"), tracing.route_span(
        "exec-9:4", tracer=_tracer(mem)
    ):
        raise RuntimeError("boom")

    span = mem.get_finished_spans()[0]
    assert span.status.status_code.name == "ERROR"
    assert [e.name for e in span.events] == ["exception"]