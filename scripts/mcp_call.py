#!/usr/bin/env python3
"""Call any n8n MCP tool.

Usage:
    .venv/bin/python scripts/mcp_call.py <tool_name> '<json-arguments>'

Reads N8N_MCP_TOKEN (required) and N8N_MCP_URL (optional).
Full output is saved under mcp_out/ ; a short preview is printed.
"""
import asyncio
import json
import os
import pathlib
import sys

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

OUT = pathlib.Path("mcp_out")


def _collect_text(result):
    chunks = []
    for item in (getattr(result, "content", None) or []):
        text = getattr(item, "text", None)
        chunks.append(text if text is not None else str(item))
    return "\n".join(chunks)


async def _run(tool, args):
    token = os.environ.get("N8N_MCP_TOKEN", "").strip()
    if not token:
        sys.exit("Missing N8N_MCP_TOKEN.")
    url = os.environ.get("N8N_MCP_URL", "http://localhost:5678/mcp-server/http").strip()

    http_client = create_mcp_http_client(
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx2.Timeout(120.0),
    )
    try:
        async with streamable_http_client(url, http_client=http_client) as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(tool, args)
                text = _collect_text(result)

                OUT.mkdir(exist_ok=True)
                (OUT / f"{tool}.txt").write_text(text, encoding="utf-8")
                sc = getattr(result, "structuredContent", None)
                if sc is not None:
                    (OUT / f"{tool}.json").write_text(
                        json.dumps(sc, indent=2, default=str), encoding="utf-8"
                    )

                print(f"tool: {tool}   isError: {getattr(result, 'isError', None)}")
                print(f"total chars: {len(text)}  (full output -> mcp_out/{tool}.txt)")
                print("--- preview (first 1200 chars) ---")
                print(text[:1200])
    finally:
        await http_client.aclose()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: mcp_call.py <tool> '<json-arguments>'")
    tool_name = sys.argv[1]
    tool_args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    asyncio.run(_run(tool_name, tool_args))
