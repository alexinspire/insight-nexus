"""Router classifier: classify(history, message) -> exactly one of ROUTES.

Layout, top to bottom:
  1. eval contract   MODEL / TEMPERATURE / MAX_TOKENS
  2. label contract  ROUTES        — single source of truth
  3. the prompt      SYSTEM_PROMPT — generated from ROUTES, cannot drift
  4. plumbing        _client/_chat — the only place network I/O happens
  5. entrypoint      classify

Adding a route = one line in ROUTES. Nothing else needs editing.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Any, cast

from openai import OpenAI

from evals.record import replay_llm
from router.config import load_connection
from router.parse import parse_route

# ── 1. eval contract ──────────────────────────────────────────────────
# Changing any of these three invalidates every cassette. That is
# intentional: they are part of what a cassette records.
MODEL = "qwen3-coder"
TEMPERATURE = 0.0
MAX_TOKENS = 16          # one word back; bounds runaway generation

# ── 1b. client backstop ───────────────────────────────────────────────
# Deliberately NOT a _chat kwarg: that would enter the cassette key and
# invalidate all 15 recorded responses. Must exceed DEFAULT_DEADLINE_MS in
# service/main.py so the seam's 504 fires first. Its only job is to reap
# threads orphaned when a deadline times out.
CLIENT_TIMEOUT_S = 15.0

# ── 2. label contract ─────────────────────────────────────────────────
# label -> description. This dict is the only place a route string is
# spelled. Rename a key here and the prompt, the validator and the
# answer-key test all follow.
ROUTES: dict[str, str] = {
    "code":      "write, fix, or explain code",
    "workflow":  "build or change an n8n automation, with no timing in the request",
    "schedule":  "set something up that runs on a timer or repeats",
    "remind":    "a single one-off reminder at a specific time",
    "strategy": "the user wants a recommendation or decision",
    "research":  "the user wants a fact looked up on the web",
    "unclear":   "you cannot tell which one",
}

# ── 3. prompt, generated ──────────────────────────────────────────────
_ROUTE_TABLE = "\n".join(f"{name:<10} - {desc}" for name, desc in ROUTES.items())

SYSTEM_PROMPT = f"""You are a router. Read the chat and reply with EXACTLY ONE word from this list, and nothing else:

{_ROUTE_TABLE}

Rules:
- Decide from the WHOLE conversation, not just the last message.
  "proceed with idea 2" means nothing without the history.
- Choose by the PRIMARY thing the user wants to end up with.
  "an n8n flow with a code node" is a workflow, not code.
- If two routes seem possible, pick the deliverable.
- Timing wins over integration. If the request names a time or a repeat, choose schedule (repeats) or remind (once), even when the thing being run is itself an integration. "Every weekday at 8am, pull my calendar and post it to Slack" is schedule, not workflow. Choose workflow only when the user wants the automation built or changed and no timing is mentioned.
- If you still cannot tell, reply unclear.
Reply with the single word only. No punctuation, no explanation."""

# ── 4. plumbing ───────────────────────────────────────────────────────
@lru_cache(maxsize=1)
def _client() -> OpenAI:
    """Built lazily. In replay mode this is never called, so CI needs no env."""
    conn = load_connection()
    return OpenAI(base_url=conn.base_url, api_key=conn.api_key, timeout=CLIENT_TIMEOUT_S)


@replay_llm
def _chat(*, messages: list[dict], model: str, temperature: float, max_tokens: int) -> str:
    """The only function in the package that performs network I/O."""
    resp = _client().chat.completions.create(
        model=model,
        messages=cast(Any, messages), 
        temperature=temperature,
        max_tokens=max_tokens,
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )
    return resp.choices[0].message.content or ""


def build_messages(history: list[dict], message: str) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        *history,
        {"role": "user", "content": message},
    ]


# ── 5. entrypoint ─────────────────────────────────────────────────────
def classify(history: list[dict], message: str) -> str:
    """Return exactly one key of ROUTES. Never touches os.environ."""
    raw = _chat(
        messages=build_messages(history, message),
        model=MODEL,
        temperature=TEMPERATURE,
        max_tokens=MAX_TOKENS,
    )
    return parse_route(raw, ROUTES)
