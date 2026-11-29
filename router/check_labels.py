# check_labels.py — validate the answer key against the allowed list
import json
from classify import ROUTES

for line in open("cards.jsonl"):
    c = json.loads(line)
    ok = c["expected"] in ROUTES
    print(c["id"], repr(c["expected"]), "OK" if ok else "<< NOT IN ROUTES")
