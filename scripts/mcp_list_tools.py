#!/usr/bin/env python3
"""Diagnostic: connect to the n8n MCP endpoint and list available tools."""
import asyncio
import os
import sys

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client


async def _run():
    token = os.environ.get("N8N_MCP_TOKEN", "").strip()
    if not token:
        sys.exit("Missing N8N_MCP_TOKEN. Export it first.")
    url = os.environ.get("N8N_MCP_URL", "http://localhost:5678/mcp-server/http").strip()

    http_client = create_mcp_http_client(
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx2.Timeout(30.0),
    )
    try:
        print(f"Connecting to {url} ...")
        async with streamable_http_client(url, http_client=http_client) as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as session:
                info = await session.initialize()
                srv = getattr(info, "serverInfo", None)
                if srv is not None:
                    name = getattr(srv, "name", "?")
                    ver = getattr(srv, "version", "")
                    print(f"Connected. Server: {name} {ver}".strip())
                result = await session.list_tools()
                tools = result.tools
                print(f"\n{len(tools)} tools available:\n")
                for t in tools:
                    first = (t.description or "").strip().splitlines()
                    print(f"  - {t.name}")
                    if first:
                        print(f"      {first[0]}")
    finally:
        await http_client.aclose()


if __name__ == "__main__":
    asyncio.run(_run())
