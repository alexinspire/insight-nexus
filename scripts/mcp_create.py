#!/usr/bin/env python3
"""Create a workflow in n8n from a validated .ts file via MCP.

Usage:
    .venv/bin/python scripts/mcp_create.py <file.workflow.ts> "<version name>"
"""
import asyncio
import json
import os
import pathlib
import sys

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client


async def run(path, version_name):
    token = os.environ["N8N_MCP_TOKEN"].strip()
    url = os.environ.get("N8N_MCP_URL", "http://localhost:5678/mcp-server/http").strip()
    code = pathlib.Path(path).read_text(encoding="utf-8")

    args = {"code": code}
    if version_name:
        args["versionName"] = version_name

    hc = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"}, timeout=httpx2.Timeout(120.0))
    try:
        async with streamable_http_client(url, http_client=hc) as streams:  # noqa: SIM117
            async with ClientSession(streams[0], streams[1]) as s:
                await s.initialize()
                res = await s.call_tool("create_workflow_from_code", args)
                print("isError:", getattr(res, "isError", None))
                sc = getattr(res, "structuredContent", None)
                if sc is not None:
                    print("structuredContent:")
                    print(json.dumps(sc, indent=2))
                else:
                    print("--- content ---")
                    for item in (getattr(res, "content", None) or []):
                        print(getattr(item, "text", item))
    finally:
        await hc.aclose()

if __name__ == "__main__":
    asyncio.run(run(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else ""))
