"""Thin HTTP wrapper around the router's classify().

Two jobs: answer /healthz, and turn a POST into a classify() call under a
deadline and, when asked, under an idempotency key. The POST body is the
§3.4 RouteEnvelope; the routing input this seam derives from it is still the
old (history, message) pair, because router.classify is frozen.

The deadline is enforced HERE, at the seam. It cannot live inside classify():
_chat() is cassette-keyed on its kwargs (see evals/record.py), so adding any
parameter to it invalidates every recorded response.

The idempotency store is Postgres (service/idempotency.py), not the in-process
dict Appendix H.5 recorded — that dict was coherent only at one worker.
"""
from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from concurrent import futures
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException
from opentelemetry.propagate import extract
from pydantic import BaseModel, ConfigDict, Field

from router.classify import classify
from service import idempotency, tracing

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Flush and stop tracing on the way out.

    systemd stops the unit with SIGINT (KillSignal=SIGINT); uvicorn drains
    requests and then runs this hook. Without it the BatchSpanProcessor queue
    dies with the process and the tail batch is lost. A tracing failure must
    never turn a clean stop into a non-zero exit, so it is logged, not raised.
    """
    yield
    try:
        tracing.shutdown_tracing()
    except Exception:
        logger.exception("tracing shutdown failed; continuing")


app = FastAPI(title="triage-router-service", lifespan=lifespan)

# Spans are no-ops until a provider is installed; without this every span is
# discarded and OTEL_EXPORTER has no effect.
tracing.setup_tracing()

# Anchor: model latency measured at ~1.1s, so 5s is generous. Must stay well
# below the Call Router node timeout (30s) or n8n retries a request Python owns.
# The envelope carries its own required deadline_ms; this constant remains the
# documented ceiling workflows should pass.
DEFAULT_DEADLINE_MS = 5000

_executor = futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="classify")


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: str


class ToolResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    ok: bool
    result: dict[str, Any] = {}


class TraceContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    traceparent: str


class RouteEnvelope(BaseModel):
    """The full §3.4 request envelope.

    extra="forbid" is the point of this model, not decoration: its predecessor
    had no model_config, so pydantic's default extra="ignore" silently dropped
    any field a workflow sent. A caller could "add" tenant or step, get a 200,
    and prove nothing (build log P.5).
    """

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    tenant: str = Field(min_length=1)
    agent_id: Literal["triage"]
    step: int = Field(ge=1)
    messages: list[Message] = Field(min_length=1)
    tool_results: list[ToolResult] = []
    deadline_ms: int = Field(gt=0)
    trace: TraceContext | None = None


class RouteResponse(BaseModel):
    route: str
    latency_ms: int
    run_id: str | None = None
    cached: bool = False


def _classify_under_deadline(
    history: list[dict], message: str, *, run_id: str, budget_ms: int
) -> str:
    future = _executor.submit(classify, history, message)
    try:
        return future.result(timeout=budget_ms / 1000)
    except futures.TimeoutError:
        raise HTTPException(
            status_code=504,
            detail={
                "error": "deadline_exceeded",
                "deadline_ms": budget_ms,
                "run_id": run_id,
            },
        ) from None


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.post("/v1/route", response_model=RouteResponse)
def route(
    envelope: RouteEnvelope,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    # The header is optional; when present it must agree with the body, or the
    # cache would key one run's answer under another run's name.
    if idempotency_key is not None:
        expected = f"{envelope.run_id}:{envelope.step}"
        if idempotency_key != expected:
            raise HTTPException(
                status_code=400,
                detail="Idempotency-Key does not match envelope.run_id:step",
            )

    # classify() is frozen on (history, message): route on the last user turn,
    # and hand it everything else as history, in order.
    last = max(
        (i for i, m in enumerate(envelope.messages) if m.role == "user"),
        default=None,
    )
    if last is None:
        raise HTTPException(
            status_code=422,
            detail="envelope.messages must contain at least one user message",
        )
    message = envelope.messages[last].content
    history = [
        {"role": m.role, "content": m.content}
        for i, m in enumerate(envelope.messages)
        if i != last
    ]

    # deadline_ms is required and Field(gt=0), so the budget is always usable.
    budget_ms = envelope.deadline_ms

    def compute() -> dict:
        t0 = time.time()
        route_label = _classify_under_deadline(
            history, message, run_id=envelope.run_id, budget_ms=budget_ms
        )
        return {
            "route": route_label,
            "latency_ms": int((time.time() - t0) * 1000),
            "run_id": envelope.run_id,
        }

    span_attributes: dict[str, Any] = {
        "deadline_ms": budget_ms,
        "tenant": envelope.tenant,
        "agent_id": envelope.agent_id,
        "step": envelope.step,
        "tool_count": len(envelope.tool_results),
        "tool_names": [tr.tool for tr in envelope.tool_results],
    }
    if envelope.trace is not None:
        # extract() never raises: a malformed traceparent degrades to the
        # current context, i.e. this span starts a fresh root.
        span_attributes["parent_context"] = extract(
            {"traceparent": envelope.trace.traceparent}
        )

    with tracing.route_span(envelope.run_id, **span_attributes) as span:
        if idempotency_key:
            span.set_attribute("idempotency_key", idempotency_key)
            payload, cached = idempotency.get_or_create(idempotency_key, compute)
        else:
            payload = compute()
            cached = False

        span.set_attribute("route", payload["route"])
        span.set_attribute("latency_ms", payload["latency_ms"])
        span.set_attribute("cached", cached)
        return RouteResponse(**payload, cached=cached)
