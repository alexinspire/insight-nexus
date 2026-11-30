"""Accuracy gate. Exit 1 if the router regresses; exit 2 if the answer key is broken.

D.5: check the scoreboard before blaming the player, so the label guard runs first
and returns a distinct exit code.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from router.classify import ROUTES, classify

DEFAULT_CARDS = Path(__file__).resolve().parent.parent / "router" / "cards.jsonl"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min", type=float, default=1.0,
                    help="minimum accuracy 0..1. Use 1.0 while the set is small.")
    ap.add_argument("--cards", type=Path, default=DEFAULT_CARDS)
    args = ap.parse_args()

    cards = [json.loads(l) for l in args.cards.read_text().splitlines() if l.strip()]
    if not cards:
        print(json.dumps({"error": "no_cards"}))
        return 2

    bad = [(c["id"], c["expected"]) for c in cards if c["expected"] not in ROUTES]
    if bad:
        print(json.dumps({"error": "invalid_label", "cards": bad}))
        return 2

    misses = []
    for c in cards:
        got = classify(c["history"], c["message"])
        if got != c["expected"]:
            misses.append({"id": c["id"], "expected": c["expected"], "got": got})

    acc = (len(cards) - len(misses)) / len(cards)
    print(json.dumps({
        "accuracy": round(acc, 4),
        "passed": len(cards) - len(misses),
        "total": len(cards),
        "threshold": args.min,
        "misses": misses,
    }))
    return 0 if acc >= args.min else 1


if __name__ == "__main__":
    sys.exit(main())
