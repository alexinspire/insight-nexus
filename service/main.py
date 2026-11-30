"""Thin HTTP wrapper around the router's classify().

Just two jobs: answer /healthz, and turn a POST into a classify() call.
"""
import time

from fastapi import FastAPI
from pydantic import BaseModel

from router.classify import classify

app = FastAPI(title="triage-router-service")


class RouteRequest(BaseModel):
    message: str
    history: list[dict] = []
    run_id: str | None = None


class RouteResponse(BaseModel):
    route: str
    latency_ms: int
    run_id: str | None = None


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.post("/v1/route", response_model=RouteResponse)
def route(req: RouteRequest):
    t0 = time.time()
    r = classify(req.history, req.message)
    return RouteResponse(
        route=r,
        latency_ms=int((time.time() - t0) * 1000),
        run_id=req.run_id,
    )
