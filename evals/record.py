"""Record/replay for model calls.

CI runs with LLM_MODE=replay and needs no model, no network, no env vars.
A cache miss in replay mode is a hard failure — never a silent live call.
"""
from __future__ import annotations

import hashlib
import json
import os
from functools import wraps
from pathlib import Path

CASSETTE_DIR = Path(__file__).parent / "cassettes"


def _mode() -> str:
    return os.environ.get("LLM_MODE", "live")      # live | record | replay


def _key(payload: dict) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def replay_llm(fn):
    @wraps(fn)
    def wrapper(*, messages, model, temperature, **kw):
        key = _key({"model": model, "temperature": temperature,
                    "messages": messages, **kw})
        path = CASSETTE_DIR / f"{key}.json"

        mode = _mode()

        if mode == "replay":
            if not path.exists():
                raise RuntimeError(
                    f"CACHE MISS in replay mode: {key}\n"
                    f"  Re-record locally:  LLM_MODE=record python router/eval.py\n"
                    f"  Request head: {json.dumps(messages, default=str)[:200]}"
                )
            return json.loads(path.read_text())["response"]

        response = fn(messages=messages, model=model, temperature=temperature, **kw)

        if mode == "record":
            CASSETTE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                "key": key,
                "model": model,
                "temperature": temperature,
                "messages": messages,
                "response": response,
            }, indent=2, default=str))

        return response

    return wrapper
