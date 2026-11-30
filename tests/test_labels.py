import json
from pathlib import Path

from router.classify import ROUTES

CARDS_PATH = Path(__file__).resolve().parent.parent / "router" / "cards.jsonl"
CARDS = [json.loads(l) for l in CARDS_PATH.read_text().splitlines() if l.strip()]


def test_every_card_label_is_a_route():
    bad = [(c["id"], c["expected"]) for c in CARDS if c["expected"] not in ROUTES]
    assert not bad, f"labels not in ROUTES: {bad}"


def test_every_history_entry_is_a_message():
    bad = []
    for c in CARDS:
        for i, m in enumerate(c["history"]):
            if not isinstance(m, dict) or "role" not in m or m["role"] != "assistant" and not m.get("content"):
                bad.append((c["id"], i, str(m)[:40]))
    assert not bad, f"malformed history: {bad}"


def test_card_ids_unique():
    ids = [c["id"] for c in CARDS]
    assert len(ids) == len(set(ids))
