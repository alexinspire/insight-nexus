"""Card evals. Replay only — a test run must never touch a live model."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from router.classify import classify

CARDS_PATH = Path(__file__).resolve().parent.parent / "router" / "cards.jsonl"
CARDS = [json.loads(l) for l in CARDS_PATH.read_text().splitlines() if l.strip()]

_MODE = os.environ.get("LLM_MODE")

# §3.6: never let CI go green by silently skipping the evals.
if os.environ.get("CI") and _MODE != "replay":
    raise RuntimeError(
        "CI is set but LLM_MODE != 'replay'. Refusing to run card evals against a "
        "live model, and refusing to silently skip them. Add to the workflow step:\n"
        "  env:\n    LLM_MODE: replay"
    )

pytestmark = pytest.mark.skipif(
    _MODE != "replay",
    reason="card evals require LLM_MODE=replay; they must never hit the network",
)


@pytest.mark.parametrize("card", CARDS, ids=lambda c: c["id"])
def test_card(card):
    got = classify(card["history"], card["message"])
    assert got == card["expected"], (
        f"{card['id']}: expected={card['expected']!r} got={got!r}\n"
        f"message={card['message']!r}"
    )
