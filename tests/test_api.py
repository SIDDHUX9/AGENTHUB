"""Integration tests for AgentHub REST API, SSE stream, and MCP Streamable HTTP endpoint."""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import anyio
import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from hub.server import create_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture()
def live_server(tmp_path: Path):
    port = _free_port()
    app = create_app(
        db_path=tmp_path / "live_test.db",
        offline_after_seconds=300,
        host="127.0.0.1",
        port=port,
    )
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 10.0
    while time.time() < deadline:
        try:
            r = httpx.get(f"{base_url}/api/health", timeout=0.5)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.05)
    else:
        raise RuntimeError("Live test server failed to start in time.")

    yield base_url
    server.should_exit = True
    thread.join(timeout=5.0)


def test_rest_and_sse_live(live_server: str) -> None:
    # Create a task via REST
    r = httpx.post(
        f"{live_server}/api/tasks",
        json={
            "title": "Build dashboard UI",
            "description": "Dark theme Kanban board",
            "suggested_agent": "antigravity",
            "priority": 2,
        },
        timeout=5.0,
    )
    assert r.status_code == 201
    created = r.json()
    task_id = created["id"]
    assert created["status"] == "todo"

    # Patch task via REST
    p = httpx.patch(
        f"{live_server}/api/tasks/{task_id}",
        json={"priority": 1, "assignee": "antigravity"},
        timeout=5.0,
    )
    assert p.status_code == 200
    assert p.json()["priority"] == 1
    assert p.json()["assignee"] == "antigravity"

    # Verify /api/state reflects it
    state = httpx.get(f"{live_server}/api/state", timeout=5.0).json()
    assert any(t["id"] == task_id for t in state["tasks"])

    # Verify SSE emits initial snapshot and live update when a new task is created
    received_events: list[str] = []

    def read_sse() -> None:
        with httpx.stream("GET", f"{live_server}/api/stream", timeout=5.0) as resp:
            assert resp.status_code == 200
            for line in resp.iter_lines():
                if line.startswith("event:"):
                    received_events.append(line)
                    if len(received_events) >= 2:
                        break

    sse_thread = threading.Thread(target=read_sse, daemon=True)
    sse_thread.start()
    time.sleep(0.2)
    httpx.post(
        f"{live_server}/api/tasks",
        json={"title": "SSE trigger task", "priority": 3},
        timeout=5.0,
    )
    sse_thread.join(timeout=5.0)
    assert "event: snapshot" in received_events
    assert "event: update" in received_events


def test_mcp_streamable_http_tools(live_server: str) -> None:
    async def run_mcp_client() -> None:
        async with streamablehttp_client(f"{live_server}/mcp") as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools_resp = await session.list_tools()
                tool_names = {t.name for t in tools_resp.tools}
                expected = {
                    "register_agent",
                    "heartbeat",
                    "list_tasks",
                    "get_task",
                    "create_task",
                    "claim_task",
                    "update_status",
                    "post_note",
                    "search_notes",
                    "list_agents",
                    "acquire_lock",
                    "release_lock",
                    "who_is_working_on",
                }
                assert expected.issubset(tool_names)

                reg = await session.call_tool(
                    "register_agent", {"name": "claude", "kind": "claude-code"}
                )
                assert not reg.isError

                created = await session.call_tool(
                    "create_task",
                    {
                        "title": "MCP integration test task",
                        "description": "Created over streamable HTTP",
                        "suggested_agent": "nemotron",
                        "priority": 1,
                        "created_by": "claude",
                    },
                )
                task_data = json.loads(created.content[0].text)
                task_id = task_data["id"]

                claimed = await session.call_tool(
                    "claim_task", {"agent": "claude", "task_id": task_id}
                )
                claimed_data = json.loads(claimed.content[0].text)
                assert claimed_data["assignee"] == "claude"
                assert claimed_data["status"] == "in_progress"

                await session.call_tool(
                    "post_note",
                    {
                        "author": "claude",
                        "topic": "MCP transport verified",
                        "content": "Streamable HTTP works at /mcp.",
                        "tags": ["mcp", "smoke"],
                    },
                )
                notes_res = await session.call_tool(
                    "search_notes", {"query": "Streamable HTTP"}
                )
                notes_data = json.loads(notes_res.content[0].text)
                assert len(notes_data) >= 1

                await session.call_tool(
                    "update_status",
                    {
                        "agent": "claude",
                        "task_id": task_id,
                        "status": "review",
                        "message": "Ready for review",
                    },
                )

    anyio.run(run_mcp_client)
