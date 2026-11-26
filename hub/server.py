"""AgentHub unified server: FastMCP (Streamable HTTP at /mcp), FastAPI REST/SSE (/api/...), and Dashboard (/)."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field

from hub.db import HubDB, iso_now

STATIC_DIR = Path(__file__).resolve().parent / "static"


class EventBroadcaster:
    """Thread-safe fan-out broadcaster for Server-Sent Events (SSE) subscribers."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subscribers: set[asyncio.Queue[str]] = set()

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Bind the running asyncio event loop so sync DB callbacks can enqueue events."""
        self._loop = loop

    def subscribe(self) -> asyncio.Queue[str]:
        """Register a new SSE subscriber queue."""
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=256)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[str]) -> None:
        """Remove an SSE subscriber queue."""
        self._subscribers.discard(q)

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        """Serialize and broadcast a state-change event to all active SSE clients."""
        if not self._subscribers or self._loop is None or self._loop.is_closed():
            return
        message = json.dumps({"type": event_type, "ts": iso_now(), "data": payload})

        def _enqueue() -> None:
            dead: list[asyncio.Queue[str]] = []
            for q in list(self._subscribers):
                try:
                    if q.full():
                        q.get_nowait()
                    q.put_nowait(message)
                except Exception:
                    dead.append(q)
            for q in dead:
                self._subscribers.discard(q)

        try:
            running = asyncio.get_running_loop()
            if running is self._loop:
                _enqueue()
                return
        except RuntimeError:
            pass
        self._loop.call_soon_threadsafe(_enqueue)


class CreateTaskRequest(BaseModel):
    title: str = Field(..., min_length=1)
    description: str = ""
    suggested_agent: str | None = None
    priority: int = Field(default=3, ge=1, le=5)
    parent_id: int | None = None
    created_by: str = "human"


class PatchTaskRequest(BaseModel):
    assignee: str | None = None
    suggested_agent: str | None = None
    priority: int | None = Field(default=None, ge=1, le=5)
    status: str | None = None
    title: str | None = None
    description: str | None = None
    actor: str = "human"


class CreateNoteRequest(BaseModel):
    author: str = "human"
    topic: str = Field(..., min_length=1)
    content: str = Field(..., min_length=1)
    tags: str | list[str] | None = None


def create_mcp_server(db: HubDB, host: str = "127.0.0.1", port: int = 8765) -> FastMCP:
    """Create and configure the FastMCP server exposing all AgentHub coordination tools."""
    mcp = FastMCP(
        name="AgentHub",
        instructions=(
            "AgentHub coordination server. Follow AGENTS.md: register_agent on startup, "
            "list_tasks(status='todo') and search_notes before starting, claim_task before "
            "editing code, send heartbeats regularly, acquire_lock on shared files, and "
            "update_status + post_note on handoff."
        ),
        host=host,
        port=port,
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[
                f"127.0.0.1:{port}",
                f"localhost:{port}",
                "127.0.0.1",
                "localhost",
                "127.0.0.1:*",
                "localhost:*",
            ],
            allowed_origins=[
                f"http://127.0.0.1:{port}",
                f"http://localhost:{port}",
                "http://127.0.0.1:*",
                "http://localhost:*",
            ],
        ),
    )

    @mcp.tool()
    def register_agent(name: str, kind: str) -> dict[str, Any]:
        """Register yourself with AgentHub on startup.

        Args:
            name: Unique agent identifier (e.g. 'claude', 'nemotron', 'antigravity').
            kind: Client/runtime kind (e.g. 'claude-code', 'opencode', 'antigravity').
        """
        return db.register_agent(name=name, kind=kind)

    @mcp.tool()
    def heartbeat(agent: str, activity: str) -> dict[str, Any]:
        """Report a live heartbeat and concise one-line activity status.

        Call this at every major step and at least every few minutes so the dashboard
        shows what you are working on and does not mark you offline (5-minute timeout).

        Args:
            agent: Your registered agent name.
            activity: Concise one-line description of what you are doing right now.
        """
        return db.heartbeat(agent=agent, activity=activity)

    @mcp.tool()
    def list_tasks(
        status: str | None = None, assignee: str | None = None
    ) -> list[dict[str, Any]]:
        """List tasks from the shared Kanban board, ordered by priority then ID.

        Args:
            status: Optional filter ('todo', 'in_progress', 'review', 'blocked', 'done').
            assignee: Optional filter by assigned agent name.
        """
        return db.list_tasks(status=status, assignee=assignee)

    @mcp.tool()
    def get_task(task_id: int) -> dict[str, Any]:
        """Fetch full details for a task, including its audit trail events and active locks.

        Args:
            task_id: Numeric ID of the task.
        """
        return db.get_task(task_id=task_id)

    @mcp.tool()
    def create_task(
        title: str,
        description: str = "",
        suggested_agent: str | None = None,
        priority: int = 3,
        parent_id: int | None = None,
        created_by: str = "agent",
    ) -> dict[str, Any]:
        """Create a new task on the shared board in 'todo' status.

        Args:
            title: Short imperative summary of the task.
            description: Detailed acceptance criteria, files involved, and verification steps.
            suggested_agent: Optional preferred agent ('claude', 'nemotron', 'antigravity').
            priority: 1 (highest) to 5 (lowest). Defaults to 3.
            parent_id: Optional parent task ID (capped at 5 subtasks per parent).
            created_by: Name of the agent or human creating the task.
        """
        return db.create_task(
            title=title,
            description=description,
            suggested_agent=suggested_agent,
            priority=priority,
            parent_id=parent_id,
            created_by=created_by,
        )

    @mcp.tool()
    def claim_task(agent: str, task_id: int) -> dict[str, Any]:
        """Atomically claim an unclaimed 'todo' task before editing any code.

        Fails clearly if the task is already claimed or not in 'todo' status.
        Automatically assigns a git branch 'agent/<agent>/<id>-<slug>' and moves
        the task to 'in_progress'.

        Args:
            agent: Your registered agent name.
            task_id: ID of the task to claim.
        """
        return db.claim_task(agent=agent, task_id=task_id)

    @mcp.tool()
    def update_status(
        agent: str, task_id: int, status: str, message: str = ""
    ) -> dict[str, Any]:
        """Transition a task's status and append an audit event.

        Args:
            agent: Your agent name.
            task_id: ID of the task.
            status: Target status ('todo', 'in_progress', 'review', 'blocked', 'done').
            message: Summary of progress, review feedback, merge note, or blocker reason.
        """
        return db.update_status(
            agent=agent, task_id=task_id, status=status, message=message
        )

    @mcp.tool()
    def post_note(
        author: str,
        topic: str,
        content: str,
        tags: str | list[str] | None = None,
    ) -> dict[str, Any]:
        """Record durable knowledge or a handoff summary in the shared knowledge base.

        Args:
            author: Your agent name.
            topic: Short searchable topic heading.
            content: Durable facts, decisions, files changed, commands, or gotchas.
            tags: Optional comma-separated string or list of tags.
        """
        return db.post_note(author=author, topic=topic, content=content, tags=tags)

    @mcp.tool()
    def search_notes(query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Full-text search the shared knowledge base before investigating or asking.

        Args:
            query: Search keywords (FTS5 full-text query).
            limit: Maximum number of notes to return (default 10).
        """
        return db.search_notes(query=query, limit=limit)

    @mcp.tool()
    def list_agents() -> list[dict[str, Any]]:
        """List all registered agents, their statuses, current tasks, and last heartbeats."""
        return db.list_agents()

    @mcp.tool()
    def acquire_lock(agent: str, path: str, task_id: int) -> dict[str, Any]:
        """Acquire an advisory lock on a repository file path before editing it.

        Warns (without crashing) if another agent already holds the lock.

        Args:
            agent: Your agent name.
            path: Repository-relative file path (e.g. 'hub/server.py').
            task_id: Task ID you are modifying this file for.
        """
        return db.acquire_lock(agent=agent, path=path, task_id=task_id)

    @mcp.tool()
    def release_lock(agent: str, path: str) -> dict[str, Any]:
        """Release an advisory file lock you previously acquired.

        Args:
            agent: Your agent name.
            path: Repository-relative file path to unlock.
        """
        return db.release_lock(agent=agent, path=path)

    @mcp.tool()
    def who_is_working_on(path_or_topic: str) -> dict[str, Any]:
        """Check which agents, tasks, or advisory locks match a file path or topic.

        Args:
            path_or_topic: File path fragment or topic keyword to inspect.
        """
        return db.who_is_working_on(path_or_topic=path_or_topic)

    return mcp


def create_app(
    db_path: str | Path | None = None,
    offline_after_seconds: int | None = None,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> FastAPI:
    """Build the unified FastAPI application with mounted MCP Streamable HTTP and SSE."""
    resolved_db = db_path or os.getenv("AGENTHUB_DB", "hub/agenthub.db")
    resolved_offline = (
        offline_after_seconds
        if offline_after_seconds is not None
        else int(os.getenv("AGENTHUB_OFFLINE_SECONDS", "300"))
    )

    broadcaster = EventBroadcaster()
    db = HubDB(
        db_path=resolved_db,
        offline_after_seconds=resolved_offline,
        on_change=broadcaster.publish,
    )
    mcp = create_mcp_server(db=db, host=host, port=port)
    mcp_starlette_app = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        broadcaster.attach_loop(asyncio.get_running_loop())

        async def _offline_sweeper() -> None:
            while True:
                await asyncio.sleep(30)
                try:
                    db.sweep_offline_agents()
                except Exception:
                    pass

        sweeper_task = asyncio.create_task(_offline_sweeper())
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            sweeper_task.cancel()
            try:
                await sweeper_task
            except asyncio.CancelledError:
                pass

    app = FastAPI(title="AgentHub", version="0.1.0", lifespan=lifespan)
    app.state.db = db
    app.state.broadcaster = broadcaster
    app.state.mcp = mcp

    # ------------------------------------------------------------------
    # REST + SSE API
    # ------------------------------------------------------------------

    @app.get("/api/health")
    def api_health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/state")
    def api_state() -> dict[str, Any]:
        return db.get_state()

    @app.get("/api/stream")
    async def api_stream(request: Request) -> StreamingResponse:
        queue = broadcaster.subscribe()

        async def event_generator():
            try:
                initial = json.dumps(
                    {"type": "snapshot", "ts": iso_now(), "data": db.get_state()}
                )
                yield f"event: snapshot\ndata: {initial}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        payload = await asyncio.wait_for(queue.get(), timeout=20.0)
                        yield f"event: update\ndata: {payload}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                broadcaster.unsubscribe(queue)

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/tasks", status_code=201)
    def api_create_task(body: CreateTaskRequest) -> dict[str, Any]:
        try:
            return db.create_task(
                title=body.title,
                description=body.description,
                suggested_agent=body.suggested_agent,
                priority=body.priority,
                parent_id=body.parent_id,
                created_by=body.created_by,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/tasks/{task_id}")
    def api_get_task(task_id: int) -> dict[str, Any]:
        try:
            task = db.get_task(task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        related_notes = db.search_notes(task["title"], limit=10)
        task["related_notes"] = related_notes
        return task

    @app.patch("/api/tasks/{task_id}")
    def api_patch_task(task_id: int, body: PatchTaskRequest) -> dict[str, Any]:
        fields = body.model_dump(exclude_unset=True)
        try:
            return db.patch_task(
                task_id,
                assignee=fields["assignee"] if "assignee" in fields else ...,
                suggested_agent=(
                    fields["suggested_agent"] if "suggested_agent" in fields else ...
                ),
                priority=fields.get("priority"),
                status=fields.get("status"),
                title=fields.get("title"),
                description=fields.get("description"),
                actor=fields.get("actor", "human"),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/notes")
    def api_search_notes(
        q: str = Query(default=""), limit: int = Query(default=20, ge=1, le=100)
    ) -> list[dict[str, Any]]:
        return db.search_notes(query=q, limit=limit)

    @app.post("/api/notes", status_code=201)
    def api_post_note(body: CreateNoteRequest) -> dict[str, Any]:
        try:
            return db.post_note(
                author=body.author,
                topic=body.topic,
                content=body.content,
                tags=body.tags,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Mount the exact Streamable HTTP /mcp route directly (no trailing-slash redirect)
    for route in mcp_starlette_app.routes:
        app.router.routes.append(route)

    # Static dashboard assets and root index
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_model=None)
    def serve_dashboard():
        index_file = STATIC_DIR / "index.html"
        if index_file.exists():
            return FileResponse(index_file)
        return HTMLResponse(
            "<h1>AgentHub</h1><p>Dashboard assets not built yet. "
            "API available at <a href='/api/state'>/api/state</a>.</p>"
        )

    return app


def main() -> None:
    """Run the AgentHub server bound strictly to 127.0.0.1."""
    load_dotenv()
    host = os.getenv("AGENTHUB_HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(
            f"Refusing to bind to non-localhost host '{host}'. AgentHub must bind to 127.0.0.1."
        )
    port = int(os.getenv("AGENTHUB_PORT", "8765"))
    app = create_app(host=host, port=port)
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
