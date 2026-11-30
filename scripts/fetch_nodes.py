#!/usr/bin/env python3
"""Fetch tier-2 node schemas + write workflows/nodes.lock.

  python scripts/fetch_nodes.py                    # the 8 core nodes
  python scripts/fetch_nodes.py n8n-nodes-base.wait # any node ids
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import (  # fork: underscore (F.3)
    create_mcp_http_client,
    streamable_http_client,
)

DEFAULT_NODES = [
    "n8n-nodes-base.manualTrigger",
    "n8n-nodes-base.webhook",
    "n8n-nodes-base.scheduleTrigger",
    "n8n-nodes-base.httpRequest",
    "n8n-nodes-base.set",
    "n8n-nodes-base.switch",
    "n8n-nodes-base.postgres",
    "n8n-nodes-base.errorTrigger",
]
OUT_DIR = Path("mcp_out/nodes")
LOCK = Path("workflows/nodes.lock")


def _safe(node_id: str) -> str:
    return node_id.replace("/", "_")


def _structured(res):
    sc = getattr(res, "structuredContent", None)
    if sc is None:
        sc = getattr(res, "structured_content", None)
    return sc


def _text(res) -> str:
    return "\n".join(
        p for p in (getattr(i, "text", "") for i in (getattr(res, "content", None) or [])) if p
    )


def _failed(res) -> bool:
    return getattr(res, "isError", None) is True  # None == success on this fork


def node_version(defs: str) -> str:
    m = re.search(r"version:\s*([\d.]+)", defs)
    return m.group(1) if m else "?"


async def _fetch_one(session: ClientSession, node_id: str) -> tuple[str, dict]:
    res = await session.call_tool("get_node_types", {"nodeIds": [{"nodeId": node_id}]})
    if _failed(res):
        short = node_id.rsplit(".", 1)[-1]
        found = await session.call_tool("search_nodes", {"queries": [short]})
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        hint = OUT_DIR / f"{_safe(node_id)}.search.txt"
        hint.write_text(_text(found), encoding="utf-8")
        raise RuntimeError(
            f"get_node_types rejected {node_id}. search_nodes output -> {hint}. "
            f"Copy the resource/operation/mode discriminator and re-run."
        )
    sc = _structured(res)
    if isinstance(sc, dict) and "definitions" in sc:
        return sc["definitions"], sc
    text = _text(res)
    if not text.strip():
        raise RuntimeError(f"empty schema for {node_id}")
    return text, {"definitions": text}


async def collect(node_ids: list[str]) -> dict[str, tuple[str, dict]]:
    token = os.environ.get("N8N_MCP_TOKEN", "").strip()
    url = os.environ.get("N8N_MCP_URL", "http://localhost:5678/mcp-server/http").strip()
    if not token:
        raise RuntimeError("N8N_MCP_TOKEN is not set")
    hc = create_mcp_http_client(
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx2.Timeout(120.0),
    )
    out: dict[str, tuple[str, dict]] = {}
    try:
        async with streamable_http_client(url, http_client=hc) as streams:  # noqa: SIM117
            async with ClientSession(streams[0], streams[1]) as s:
                await s.initialize()
                for nid in node_ids:
                    out[nid] = await _fetch_one(s, nid)
    finally:
        await hc.aclose()
    return out


def merge_lock(entries: dict[str, dict]) -> None:
    existing = {}
    if LOCK.exists():
        existing = json.loads(LOCK.read_text(encoding="utf-8"))
    existing.update(entries)
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    LOCK.write_text(
        json.dumps(dict(sorted(existing.items())), indent=2) + "\n", encoding="utf-8"
    )


async def main(node_ids: list[str]) -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    got = await collect(node_ids)
    entries = {}
    for nid, (defs, payload) in got.items():
        path = OUT_DIR / f"{_safe(nid)}.txt"
        path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        sha = hashlib.sha256(defs.encode()).hexdigest()
        entries[nid] = {
            "version": node_version(defs),
            "chars": len(defs),
            "sha256": sha,
        }
        print(f"{nid:40s} v{entries[nid]['version']:<5} {len(defs):6d}  {sha[:12]}")
    merge_lock(entries)
    print(f"\nlock: {LOCK}  ({len(entries)} entries updated)")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:] or DEFAULT_NODES)))
