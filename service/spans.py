"""Postgres span exporter.

Spans land in public.spans so they can be joined to run_ledger and
run_failures on run_id. run_id is promoted out of the attributes jsonb into
its own indexed column: the query an agent needs is a where-clause, not a
jsonb path.

Export must never break a request. OTel's BatchSpanProcessor runs this on a
background thread and swallows exceptions, so a database outage degrades
tracing, not service.
"""
from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

logger = logging.getLogger(__name__)

_DDL = """
CREATE TABLE IF NOT EXISTS public.spans (
    span_id            text PRIMARY KEY,
    trace_id           text NOT NULL,
    parent_span_id     text,
    name               text NOT NULL,
    kind               text NOT NULL,
    start_time         timestamptz NOT NULL,
    end_time           timestamptz NOT NULL,
    duration_ms        integer NOT NULL,
    status             text NOT NULL,
    status_description text,
    run_id             text,
    attributes         jsonb NOT NULL,
    events             jsonb NOT NULL,
    resource           jsonb NOT NULL,
    created_at         timestamptz NOT NULL DEFAULT now()
)
"""

_INDEXES = (
    "CREATE INDEX IF NOT EXISTS spans_run_id_idx ON public.spans (run_id)",
    "CREATE INDEX IF NOT EXISTS spans_trace_id_idx ON public.spans (trace_id)",
    "CREATE INDEX IF NOT EXISTS spans_created_at_idx ON public.spans (created_at)",
)

_INSERT = (
    "INSERT INTO public.spans ("
    "span_id, trace_id, parent_span_id, name, kind, start_time, end_time, "
    "duration_ms, status, status_description, run_id, attributes, events, resource"
    ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (span_id) DO NOTHING"
)


def _ts(nanos: int) -> datetime:
    return datetime.fromtimestamp(nanos / 1e9, tz=UTC)


def _events(span: ReadableSpan) -> list[dict[str, Any]]:
    return [
        {
            "name": event.name,
            "timestamp": _ts(event.timestamp).isoformat(),
            "attributes": dict(event.attributes or {}),
        }
        for event in span.events or ()
    ]


def _row(span: ReadableSpan) -> tuple[Any, ...]:
    ctx = span.context
    if ctx is None:
        raise ValueError(f"span {span.name!r} has no context")
    attrs = dict(span.attributes or {})
    return (
        format(ctx.span_id, "016x"),
        format(ctx.trace_id, "032x"),
        format(span.parent.span_id, "016x") if span.parent is not None else None,
        span.name,
        span.kind.name,
        _ts(span.start_time),
        _ts(span.end_time),
        (span.end_time - span.start_time) // 1_000_000,
        span.status.status_code.name,
        span.status.description,
        attrs.get("run_id"),
        Jsonb(attrs),
        Jsonb(_events(span)),
        Jsonb(dict(span.resource.attributes)),
    )


def ensure_schema(pool: ConnectionPool) -> None:
    """Stopgap until this repo has migrations. Idempotent by construction."""
    with pool.connection() as conn:
        conn.execute(_DDL)
        for statement in _INDEXES:
            conn.execute(statement)


class PostgresSpanExporter(SpanExporter):
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        if not spans:
            return SpanExportResult.SUCCESS
        try:
            rows = [_row(span) for span in spans]
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.executemany(_INSERT, rows)
        except Exception:
            logger.exception("span export failed; %d span(s) dropped", len(spans))
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        self._pool.close()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True


def get_pool() -> ConnectionPool:
    dsn = os.environ.get("POSTGRES_DSN", "").strip()
    if not dsn:
        raise RuntimeError("POSTGRES_DSN is required when OTEL_EXPORTER=postgres")
    pool = ConnectionPool(dsn, min_size=1, max_size=2, open=True, name="spans")
    pool.wait()
    return pool


def make_exporter() -> PostgresSpanExporter:
    pool = get_pool()
    ensure_schema(pool)
    return PostgresSpanExporter(pool)
