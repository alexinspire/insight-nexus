"""Run every card in cards.jsonl and print expected/got."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from router.classify import classify

CARDS_PATH = Path(__file__).with_name("cards.jsonl")


def main() -> int:
    cards = [json.loads(line) for line in CARDS_PATH.read_text().splitlines() if line.strip()]
    passed = 0
    for card in cards:
        got = classify(card["history"], card["message"])
        ok = got == card["expected"]
        passed += ok
        mark = "ok  " if ok else "FAIL"
        print(f"{mark} {card['id']:<6} expected={card['expected']:<10} got={got}")
    print(f"\n{passed}/{len(cards)} passed")
    return 0 if passed == len(cards) else 1


if __name__ == "__main__":
    sys.exit(main())
