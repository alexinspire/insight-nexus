"""The only module that reads the environment.

Nothing sensitive lives in source: the server address is whatever
LLM_BASE_URL says at runtime, and CI never sets it.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Connection:
    base_url: str
    api_key: str


def load_connection() -> Connection:
    base_url = (os.environ.get("LLM_BASE_URL") or "").strip()
    if not base_url:
        raise RuntimeError(
            "LLM_BASE_URL is not set.\n"
            "  Locally:  cp .env.example .env, fill it in, then:\n"
            "              set -a && source .env && set +a\n"
            "  In CI:    this should never be reached — replay mode never builds a client.\n"
        )
    return Connection(
        base_url=base_url,
        api_key=(os.environ.get("LLM_API_KEY") or "no-key").strip(),
    )

