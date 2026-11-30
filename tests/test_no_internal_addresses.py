"""Fail if any tracked source file contains an internal address or a token.

This is the real masking strategy — not file layout. It catches the next one,
including one written by an agent.
"""
import re
from pathlib import Path

PATTERNS = {
    "cgnat/tailscale": r"\b100\.(?:6[4-9]|[7-9]\d|1[0-1]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b",
    "private-10":      r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b",
    "private-192":     r"\b192\.168\.\d{1,3}\.\d{1,3}\b",
    "private-172":     r"\b172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b",
    "tailnet-name":    r"[\w-]+\.ts\.net",
    "github-token":    r"ghp_[A-Za-z0-9]{20,}",
    "openai-key":      r"sk-[A-Za-z0-9]{20,}",
}

SCAN = {".py", ".jsonl", ".yaml", ".yml", ".toml", ".md", ".cfg", ".ini"}
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache",
             ".mypy_cache", ".ruff_cache", "cassettes"}


def test_no_internal_addresses_or_tokens():
    root = Path(__file__).resolve().parent.parent
    hits = []
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in SCAN:
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        for n, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
            for name, pat in PATTERNS.items():
                if re.search(pat, line):
                    hits.append(f"{path.relative_to(root)}:{n} [{name}] {line.strip()[:70]}")
    assert not hits, "internal address or secret in source:\n" + "\n".join(hits)
