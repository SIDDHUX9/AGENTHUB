"""Standalone MCP client smoke-check script against a running AgentHub server."""

from __future__ import annotations

import json
import sys

import anyio
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def run_check(url: str) -> None:
    async with streamablehttp_client(url) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print(f"Connected to {url}. Tools ({len(tools.tools)}):", [t.name for t in tools.tools])

            await session.call_tool("register_agent", {"name": "smoke-client", "kind": "script"})
            await session.call_tool("heartbeat", {"agent": "smoke-client", "activity": "verifying MCP endpoint"})
            agents = await session.call_tool("list_agents", {})
            print("Agents:", json.loads(agents.content[0].text))


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765/mcp"
    anyio.run(run_check, target)
