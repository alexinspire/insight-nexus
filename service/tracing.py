"""OpenTelemetry wiring.

The single place that knows the SDK exists. `run_id` travels as a ContextVar,
never as a function parameter: `evals/record.py` hashes `**kw` into the cassette
key, so any new kwarg on `router.classify._chat` invalidates all 15 cassettes
(Appendix H.2).
"""

from __future__ import annotations

import functools
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as pkg_version
from typing import Any

from opentelemetry import trace
from opentelemetry.context import Context, attach, detach
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
    SpanProcessor,
)

TRACER_NAME = "insight-nexus"
_VALID_EXPORTERS = ("none", "console", "postgres", "otlp")

run_id_var: ContextVar[str] = ContextVar("run_id", default="")


def set_run_id(value: str) -> Token[str]:
    return run_id_var.set(value)


def reset_run_id(token: Token[str]) -> None:
    run_id_var.reset(token)


def span_attributes() -> dict[str, Any]:
    """Attributes every span in this service must carry."""
    rid = run_id_var.get()
    return {"run_id": rid} if rid else {}


def _resource() -> Resource:
    try:
        svc_version = pkg_version("insight-nexus")
    except PackageNotFoundError:
        svc_version = "unknown"
    return Resource.create(
        {"service.name": TRACER_NAME, "service.version": svc_version}
    )


def build_provider(span_exporter: SpanExporter | None = None) -> TracerProvider:
    """A provider with exactly the exporter you hand it. Tests use this."""
    provider = TracerProvider(resource=_resource())
    if span_exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(span_exporter))
    return provider


def _processor_from_env() -> SpanProcessor | None:
    name = os.environ.get("OTEL_EXPORTER", "none").strip().lower()
    if name == "none":
        return None
    if name == "console":
        return SimpleSpanProcessor(ConsoleSpanExporter())
    if name == "postgres":
        from service.spans import make_exporter

        return BatchSpanProcessor(make_exporter())
    if name == "otlp":
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )
        except ModuleNotFoundError as exc:
            raise RuntimeError(
                "OTEL_EXPORTER=otlp needs opentelemetry-exporter-otlp-proto-http; "
                "add it to pyproject.toml and constraints.txt first"
            ) from exc
        return BatchSpanProcessor(OTLPSpanExporter())
    raise ValueError(f"OTEL_EXPORTER must be one of {_VALID_EXPORTERS}, got {name!r}")


_provider: TracerProvider | None = None


@functools.lru_cache(maxsize=1)
def setup_tracing() -> trace.Tracer:
    """Install the global provider once, keeping it reachable for shutdown.

    Default exporter is 'none' so CI stays silent; spans are still created.
    """
    global _provider
    provider = TracerProvider(resource=_resource())
    processor = _processor_from_env()
    if processor is not None:
        provider.add_span_processor(processor)
    _provider = provider
    trace.set_tracer_provider(provider)
    return trace.get_tracer(TRACER_NAME)


def get_provider() -> TracerProvider | None:
    """The provider setup_tracing() installed, or None before setup.

    trace.get_tracer_provider() is not a substitute: before setup it returns a
    proxy, not None, so a shutdown hook could not tell the two apart.
    """
    return _provider


def shutdown_tracing() -> None:
    """Flush the BatchSpanProcessor's tail batch, then stop the provider.

    uvicorn drains in-flight requests on SIGINT, but that drain does not touch
    the exporter's queue: without this, up to one batching window of spans is
    dropped at stop. shutdown() runs even when force_flush() raises, so the
    exporter's connections are still released; the exception is left to the
    caller (service.main's lifespan logs and swallows it).
    """
    provider = _provider
    if provider is None:
        return
    try:
        provider.force_flush()
    finally:
        provider.shutdown()


def get_tracer() -> trace.Tracer:
    """Indirection so tests can swap in an in-memory provider."""
    return trace.get_tracer(TRACER_NAME)


@contextmanager
def route_span(
    run_id: str,
    *,
    tracer: trace.Tracer | None = None,
    parent_context: Context | None = None,
    **attributes: Any,
) -> Iterator[trace.Span]:
    """One span per call, tagged with run_id.

    The ContextVar is reset in a finally so a raised exception cannot leave a
    stale run_id to mislabel every later span in this process.

    parent_context, when given, is attached for the span's lifetime so
    start_as_current_span inherits that traceparent instead of starting a root.
    When None the behaviour is unchanged: a fresh root span.
    """
    t = tracer if tracer is not None else get_tracer()
    token = set_run_id(run_id)
    parent_token = attach(parent_context) if parent_context is not None else None
    try:
        with t.start_as_current_span("route", attributes=span_attributes()) as span:
            for key, value in attributes.items():
                span.set_attribute(key, value)
            yield span
    finally:
        if parent_token is not None:
            detach(parent_token)
        reset_run_id(token)

