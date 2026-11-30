"""Thin HTTP wrapper around the router's classify().

Two jobs: answer /healthz, and turn a POST into a classify() call under a
deadline and, when asked, under an idempotency key.

The deadline is enforced HERE, at the seam. It cannot live inside classify():
_chat() is cassette-keyed on its kwargs (see evals/record.py), so adding any
parameter to it invalidates every recorded response.

The idempotency store is Postgres (service/idempotency.py), not the in-process
dict Appendix H.5 recorded — that dict was coherent only at one worker.
"""
from __future__ import annotations

import time
from concurrent import futures

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from router.classify import classify
from service import idempotency, tracing

app = FastAPI(title="triage-router-service")

# Spans are no-ops until a provider is installed; without this every span is
# discarded and OTEL_EXPORTER has no effect.
tracing.setup_tracing()

# Anchor: model latency measured at ~1.1s, so 5s is generous. Must stay well
# below the Call Router node timeout (30s) or n8n retries a request Python owns.
DEFAULT_DEADLINE_MS = 5000

_executor = futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="classify")


class RouteRequest(BaseModel):
    message: str
    history: list[dict] = []
    run_id: str | None = None
    deadline_ms: int | None = None


class RouteResponse(BaseModel):
    route: str
    latency_ms: int
    run_id: str | None = None
    cached: bool = False


def _classify_under_deadline(req: RouteRequest, budget_ms: int) -> str:
    future = _executor.submit(classify, req.history, req.message)
    try:
        return future.result(timeout=budget_ms / 1000)
    except futures.TimeoutError:
        raise HTTPException(
            status_code=504,
            detail={
                "error": "deadline_exceeded",
                "deadline_ms": budget_ms,
                "run_id": req.run_id,
            },
        ) from None


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.post("/v1/route", response_model=RouteResponse)
def route(
    req: RouteRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    budget_ms = DEFAULT_DEADLINE_MS if req.deadline_ms is None else req.deadline_ms
    if budget_ms <= 0:
        raise HTTPException(status_code=400, detail={"error": "deadline_ms must be > 0"})

    def compute() -> dict:
        t0 = time.time()
        route_label = _classify_under_deadline(req, budget_ms)
        return {
            "route": route_label,
            "latency_ms": int((time.time() - t0) * 1000),
            "run_id": req.run_id,
        }

    with tracing.route_span(req.run_id or "", deadline_ms=budget_ms) as span:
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
