from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from psycopg_pool import ConnectionPool

from service import spans, tracing


@pytest.fixture()
def span_pool() -> Iterator[ConnectionPool]:
    dsn = os.environ.get("POSTGRES_DSN", "").strip()
    if not dsn:
        pytest.fail("POSTGRES_DSN is required for span store tests")
    pool = ConnectionPool(dsn, min_size=1, max_size=2, open=True)
    pool.wait()
    spans.ensure_schema(pool)
    yield pool
    pool.close()


def _emit(pool: ConnectionPool, run_id: str, name: str = "unit") -> None:
    exporter = spans.PostgresSpanExporter(pool)
    provider = tracing.build_provider(span_exporter=exporter)
    tracer = provider.get_tracer("test")
    token = tracing.set_run_id(run_id)
    try:
        with tracer.start_as_current_span(
            name, attributes=tracing.span_attributes()
        ) as span:
            span.set_attribute("deadline_ms", 5000)
    finally:
        tracing.reset_run_id(token)


def test_export_promotes_run_id_to_a_column(span_pool: ConnectionPool) -> None:
    _emit(span_pool, "span-test:a")
    with span_pool.connection() as conn:
        row = conn.execute(
            "SELECT name, status, run_id, trace_id, span_id FROM public.spans"
            " WHERE run_id = %s",
            ("span-test:a",),
        ).fetchone()
    assert row is not None
    name, status, run_id, trace_id, span_id = row
    assert name == "unit"
    assert status == "UNSET"
    assert run_id == "span-test:a"
    assert len(trace_id) == 32
    assert len(span_id) == 16


def test_attributes_land_in_jsonb(span_pool: ConnectionPool) -> None:
    _emit(span_pool, "span-test:b")
    with span_pool.connection() as conn:
        attrs = conn.execute(
            "SELECT attributes FROM public.spans WHERE run_id = %s",
            ("span-test:b",),
        ).fetchone()[0]
    assert attrs["run_id"] == "span-test:b"
    assert attrs["deadline_ms"] == 5000


def test_export_failure_returns_failure_and_does_not_raise() -> None:
    mem = InMemorySpanExporter()
    provider = tracing.build_provider(span_exporter=mem)
    with provider.get_tracer("test").start_as_current_span("unit"):
        pass
    finished = mem.get_finished_spans()[0]

    class BoomPool:
        def connection(self) -> Any:
            raise RuntimeError("db down")

    exporter = spans.PostgresSpanExporter(BoomPool())  # type: ignore[arg-type]
    assert exporter.export([finished]) == SpanExportResult.FAILURE


def test_ensure_schema_is_idempotent(span_pool: ConnectionPool) -> None:
    spans.ensure_schema(span_pool)
    spans.ensure_schema(span_pool)