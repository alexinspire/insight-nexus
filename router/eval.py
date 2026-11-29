import json
from classify import classify, ROUTES                       # reuse the recipe above

cards = [json.loads(line) for line in open("cards.jsonl")]   # read the 10 flashcards

bad = [c for c in cards if c["expected"] not in ROUTES]
if bad:
    print("BAD LABELS (not valid routes):", [(c["id"], c["expected"]) for c in bad])
    raise SystemExit(1)

right = 0
for card in cards:
    got = classify(card["history"], card["message"])         # ask the router
    ok = (got == card["expected"])                           # does it match the back?
    right += ok
    print(f"{card['id']}: expected={card['expected']:9s} got={got:9s} {'PASS' if ok else 'FAIL'}")

print(f"\nscore: {right}/{len(cards)}")
