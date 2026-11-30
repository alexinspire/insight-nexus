#!/usr/bin/env python3
"""Fail if a locked node schema drifted from the live instance.

  python scripts/validate_nodes.py

Exit 0 clean · 1 drift · 2 lock missing or MCP unreachable.

This is a pre/post n8n-upgrade gate, NOT a CI gate: it needs the MCP token and
a network path to n8n. Do not add it to scripts/check.sh.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_nodes

LOCK = Path("workflows/nodes.lock")


async def main() -> int:
    if not LOCK.exists():
        print(f"missing {LOCK}; run scripts/fetch_nodes.py first", file=sys.stderr)
        return 2
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    try:
        got = await fetch_nodes.collect(sorted(lock))
    except Exception as exc:  # noqa: BLE001
        print(f"MCP unreachable: {exc}", file=sys.stderr)
        return 2

    bad = 0
    for nid in sorted(lock):
        want = lock[nid]
        defs, _ = got[nid]
        sha = hashlib.sha256(defs.encode()).hexdigest()
        cur = fetch_nodes.node_version(defs)
        if sha == want["sha256"]:
            print(f"ok     {nid}  v{cur}")
        else:
            bad += 1
            print(
                f"DRIFT  {nid}: v{want['version']} -> v{cur}  "
                f"({want['chars']} -> {len(defs)} chars). "
                f"Re-run fetch_nodes.py, then update workflows/NODES.md."
            )
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
