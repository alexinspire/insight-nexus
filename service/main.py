"""Thin HTTP wrapper around the router's classify().

Two jobs: answer /healthz, and turn a POST into a classify() call under a
deadline and, when asked, under an idempotency key.

The deadline is enforced HERE, at the seam. It cannot live inside classify():
_chat() is cassette-keyed on its kwargs (see evals/record.py), so adding any
parameter to it invalidates every recorded response.
"""
from __future__ import annotations

import threading
import time
from concurrent import futures

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from router.classify import classify

app = FastAPI(title="triage-router-service")

# Anchor: model latency measured at ~1.1s, so 5s is generous. Must stay well
# below the Call Router node timeout (30s) or n8n retries a request Python owns.
DEFAULT_DEADLINE_MS = 5000

IDEMPOTENCY_TTL_S = 24 * 60 * 60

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


# ── idempotency store ─────────────────────────────────────────────────
# In-process, ~24h. Deliberate dev-scale choice: one uvicorn worker means a
# dict is coherent. A restart forgets keys, which is acceptable because n8n's
# retry window is seconds. Move to Postgres when workers > 1.
_cache: dict[str, tuple[float, RouteResponse]] = {}
_cache_lock = threading.Lock()
_key_locks: dict[str, threading.Lock] = {}
_key_locks_guard = threading.Lock()


def _key_lock(key: str) -> threading.Lock:
    """One lock per key: identical keys serialise, different keys never do."""
    with _key_locks_guard:
        lock = _key_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _key_locks[key] = lock
        return lock


def _cache_get(key: str) -> RouteResponse | None:
    now = time.monotonic()
    with _cache_lock:
        entry = _cache.get(key)
        if entry is None:
            return None
        expires_at, response = entry
        if expires_at <= now:
            del _cache[key]
            return None
        return response


def _cache_put(key: str, response: RouteResponse) -> None:
    with _cache_lock:
        _cache[key] = (time.monotonic() + IDEMPOTENCY_TTL_S, response)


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

    if not idempotency_key:
        t0 = time.time()
        r = _classify_under_deadline(req, budget_ms)
        return RouteResponse(
            route=r,
            latency_ms=int((time.time() - t0) * 1000),
            run_id=req.run_id,
        )

    with _key_lock(idempotency_key):
        hit = _cache_get(idempotency_key)
        if hit is not None:
            return hit.model_copy(update={"cached": True})

        t0 = time.time()
        r = _classify_under_deadline(req, budget_ms)
        response = RouteResponse(
            route=r,
            latency_ms=int((time.time() - t0) * 1000),
            run_id=req.run_id,
        )
        _cache_put(idempotency_key, response)
        return response
