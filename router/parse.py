"""Turn the model's raw text into a route label — noisily.

Appendix D.5: a rejection you cannot see is a rejection you will debug
for an hour. Both the tolerated-extra-text path and the rejection path
print to stderr.
"""
from __future__ import annotations

import sys
from collections.abc import Iterable

FALLBACK = "unclear"   # must exist in ROUTES


def parse_route(raw: str | None, allowed: Iterable[str]) -> str:
    allowed = tuple(allowed)
    cleaned = (raw or "").strip().strip(".,!?\"'`").lower()

    if cleaned in allowed:
        return cleaned

    # tolerate one stray leading token, e.g. "route: code"
    parts = cleaned.split()
    if parts and parts[-1] in allowed:
        print(f"[parse_route] tolerated extra text: {raw!r} -> {parts[-1]!r}", file=sys.stderr)
        return parts[-1]

    # loud rejection — never a silent fallback
    print(
        f"[parse_route] REJECTED {raw!r}; not in {list(allowed)}. Returning {FALLBACK!r}.",
        file=sys.stderr,
    )
    return FALLBACK
