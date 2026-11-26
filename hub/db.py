"""SQLite persistence layer for AgentHub with WAL mode, FTS5 search, and atomic task claiming."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

VALID_AGENT_STATUSES = {"idle", "working", "blocked", "offline"}
VALID_TASK_STATUSES = {"todo", "in_progress", "review", "blocked", "done"}

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS agents (
    name TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'idle'
        CHECK (status IN ('idle', 'working', 'blocked', 'offline')),
    current_task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    activity TEXT NOT NULL DEFAULT '',
    last_heartbeat TEXT NOT NULL,
    registered_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'todo'
        CHECK (status IN ('todo', 'in_progress', 'review', 'blocked', 'done')),
    assignee TEXT,
    suggested_agent TEXT,
    priority INTEGER NOT NULL DEFAULT 3,
    branch TEXT NOT NULL DEFAULT '',
    parent_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    created_by TEXT NOT NULL DEFAULT 'human',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    agent TEXT NOT NULL,
    event_type TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    ts TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    content TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
    topic,
    content,
    tags,
    content='notes',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
    INSERT INTO notes_fts(rowid, topic, content, tags)
    VALUES (new.id, new.topic, new.content, new.tags);
END;

CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
    INSERT INTO notes_fts(notes_fts, rowid, topic, content, tags)
    VALUES ('delete', old.id, old.topic, old.content, old.tags);
END;

CREATE TRIGGER IF NOT EXISTS notes_au AFTER UPDATE ON notes BEGIN
    INSERT INTO notes_fts(notes_fts, rowid, topic, content, tags)
    VALUES ('delete', old.id, old.topic, old.content, old.tags);
    INSERT INTO notes_fts(rowid, topic, content, tags)
    VALUES (new.id, new.topic, new.content, new.tags);
END;

CREATE TABLE IF NOT EXISTS locks (
    path TEXT PRIMARY KEY,
    agent TEXT NOT NULL,
    task_id INTEGER REFERENCES tasks(id) ON DELETE CASCADE,
    acquired_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status_priority ON tasks(status, priority, id);
CREATE INDEX IF NOT EXISTS idx_task_events_task_id ON task_events(task_id, id);
CREATE INDEX IF NOT EXISTS idx_task_events_ts ON task_events(ts DESC);
"""


def utc_now() -> datetime:
    """Return the current UTC datetime."""
    return datetime.now(timezone.utc)


def iso_now(now: datetime | None = None) -> str:
    """Format a UTC datetime as an ISO-8601 string."""
    dt = now or utc_now()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def parse_iso(ts: str) -> datetime:
    """Parse an ISO-8601 timestamp into an aware UTC datetime."""
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _slugify(text: str, max_len: int = 36) -> str:
    """Create a short lowercase hyphenated slug for branch naming."""
    out = []
    prev_dash = False
    for ch in text.lower():
        if ch.isalnum():
            out.append(ch)
            prev_dash = False
        elif not prev_dash:
            out.append("-")
            prev_dash = True
    slug = "".join(out).strip("-")
    return (slug[:max_len].strip("-")) or "task"


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    """Convert a sqlite3.Row to a plain dictionary."""
    if row is None:
        return None
    return dict(row)


class HubDB:
    """Thread-safe SQLite storage and coordination operations for AgentHub."""

    def __init__(
        self,
        db_path: str | Path = "hub/agenthub.db",
        offline_after_seconds: int = 300,
        on_change: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.offline_after_seconds = offline_after_seconds
        self._on_change = on_change
        self._lock = threading.RLock()
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            isolation_level=None,  # explicit transaction control
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn

    def set_change_listener(
        self, callback: Callable[[str, dict[str, Any]], None] | None
    ) -> None:
        """Set or replace the callback invoked after state mutations."""
        self._on_change = callback

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self._on_change is not None:
            try:
                self._on_change(event_type, payload)
            except Exception:
                pass

    def init_schema(self) -> None:
        """Initialize database tables, FTS5 index, and WAL mode."""
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(SCHEMA_SQL)
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # Agents & heartbeats
    # ------------------------------------------------------------------

    def register_agent(self, name: str, kind: str) -> dict[str, Any]:
        """Register or re-register an agent and mark it idle."""
        name = name.strip()
        kind = kind.strip()
        if not name:
            raise ValueError("Agent name must not be empty.")
        if not kind:
            raise ValueError("Agent kind must not be empty.")

        now = iso_now()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT * FROM agents WHERE name = ?", (name,)
                ).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO agents (name, kind, status, current_task_id, activity, last_heartbeat, registered_at)
                        VALUES (?, ?, 'idle', NULL, 'registered', ?, ?)
                        """,
                        (name, kind, now, now),
                    )
                else:
                    new_status = (
                        "working" if existing["current_task_id"] is not None else "idle"
                    )
                    conn.execute(
                        """
                        UPDATE agents
                        SET kind = ?, status = ?, last_heartbeat = ?,
                            activity = CASE WHEN activity = '' THEN 're-registered' ELSE activity END
                        WHERE name = ?
                        """,
                        (kind, new_status, now, name),
                    )
                conn.execute("COMMIT")
                row = conn.execute(
                    "SELECT * FROM agents WHERE name = ?", (name,)
                ).fetchone()
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        agent = dict(row)
        self._emit("agent_registered", agent)
        return agent

    def heartbeat(self, agent: str, activity: str) -> dict[str, Any]:
        """Update an agent's heartbeat timestamp and current activity text."""
        agent = agent.strip()
        activity = activity.strip()
        now = iso_now()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT * FROM agents WHERE name = ?", (agent,)
                ).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO agents (name, kind, status, current_task_id, activity, last_heartbeat, registered_at)
                        VALUES (?, 'unknown', 'idle', NULL, ?, ?, ?)
                        """,
                        (agent, activity, now, now),
                    )
                else:
                    status = existing["status"]
                    if status == "offline":
                        status = (
                            "working"
                            if existing["current_task_id"] is not None
                            else "idle"
                        )
                    conn.execute(
                        """
                        UPDATE agents
                        SET activity = ?, last_heartbeat = ?, status = ?
                        WHERE name = ?
                        """,
                        (activity, now, status, agent),
                    )
                conn.execute("COMMIT")
                row = conn.execute(
                    "SELECT * FROM agents WHERE name = ?", (agent,)
                ).fetchone()
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        result = dict(row)
        self._emit("agent_heartbeat", result)
        return result

    def list_agents(self, sweep_offline: bool = True) -> list[dict[str, Any]]:
        """List all registered agents, optionally marking stale agents offline first."""
        if sweep_offline:
            self.sweep_offline_agents()
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT a.*, t.title AS current_task_title
                    FROM agents a
                    LEFT JOIN tasks t ON a.current_task_id = t.id
                    ORDER BY a.name ASC
                    """
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def sweep_offline_agents(self, now: datetime | None = None) -> list[str]:
        """Mark agents offline if their last_heartbeat exceeds offline_after_seconds."""
        ref_now = now or utc_now()
        cutoff = ref_now - timedelta(seconds=self.offline_after_seconds)
        marked: list[str] = []

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                rows = conn.execute(
                    "SELECT name, last_heartbeat, status FROM agents WHERE status != 'offline'"
                ).fetchall()
                for row in rows:
                    if parse_iso(row["last_heartbeat"]) <= cutoff:
                        conn.execute(
                            "UPDATE agents SET status = 'offline' WHERE name = ?",
                            (row["name"],),
                        )
                        marked.append(row["name"])
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        if marked:
            self._emit("agents_offline", {"agents": marked})
        return marked

    # ------------------------------------------------------------------
    # Tasks & audit trail
    # ------------------------------------------------------------------

    def create_task(
        self,
        title: str,
        description: str = "",
        suggested_agent: str | None = None,
        priority: int = 3,
        parent_id: int | None = None,
        created_by: str = "human",
    ) -> dict[str, Any]:
        """Create a new task in 'todo' status and log a creation event."""
        title = title.strip()
        if not title:
            raise ValueError("Task title must not be empty.")
        if priority < 1 or priority > 5:
            raise ValueError("Priority must be between 1 (highest) and 5 (lowest).")
        if suggested_agent is not None:
            suggested_agent = suggested_agent.strip() or None

        now = iso_now()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                if parent_id is not None:
                    parent = conn.execute(
                        "SELECT id FROM tasks WHERE id = ?", (parent_id,)
                    ).fetchone()
                    if parent is None:
                        raise ValueError(f"Parent task #{parent_id} does not exist.")
                    sub_count = conn.execute(
                        "SELECT COUNT(*) AS cnt FROM tasks WHERE parent_id = ?",
                        (parent_id,),
                    ).fetchone()["cnt"]
                    if sub_count >= 5:
                        raise ValueError(
                            f"Parent task #{parent_id} already has the maximum of 5 subtasks."
                        )

                cur = conn.execute(
                    """
                    INSERT INTO tasks (
                        title, description, status, assignee, suggested_agent,
                        priority, branch, parent_id, created_by, created_at, updated_at
                    )
                    VALUES (?, ?, 'todo', NULL, ?, ?, '', ?, ?, ?, ?)
                    """,
                    (
                        title,
                        description.strip(),
                        suggested_agent,
                        priority,
                        parent_id,
                        created_by.strip() or "human",
                        now,
                        now,
                    ),
                )
                task_id = cur.lastrowid
                conn.execute(
                    """
                    INSERT INTO task_events (task_id, agent, event_type, message, ts)
                    VALUES (?, ?, 'created', ?, ?)
                    """,
                    (
                        task_id,
                        created_by.strip() or "human",
                        f"Task created (priority {priority}, suggested: {suggested_agent or 'any'})",
                        now,
                    ),
                )
                conn.execute("COMMIT")
                row = conn.execute(
                    "SELECT * FROM tasks WHERE id = ?", (task_id,)
                ).fetchone()
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        task = dict(row)
        self._emit("task_created", task)
        return task

    def list_tasks(
        self, status: str | None = None, assignee: str | None = None
    ) -> list[dict[str, Any]]:
        """List tasks ordered by priority (ascending) then id, with optional filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            if status not in VALID_TASK_STATUSES:
                raise ValueError(f"Invalid status '{status}'.")
            clauses.append("status = ?")
            params.append(status)
        if assignee is not None:
            clauses.append("assignee = ?")
            params.append(assignee)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM tasks {where} ORDER BY priority ASC, id ASC"
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(sql, params).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def get_task(self, task_id: int) -> dict[str, Any]:
        """Return a task along with its full event history and related notes."""
        with self._lock:
            conn = self._connect()
            try:
                task_row = conn.execute(
                    "SELECT * FROM tasks WHERE id = ?", (task_id,)
                ).fetchone()
                if task_row is None:
                    raise KeyError(f"Task #{task_id} not found.")
                events = conn.execute(
                    "SELECT * FROM task_events WHERE task_id = ? ORDER BY id ASC",
                    (task_id,),
                ).fetchall()
                locks = conn.execute(
                    "SELECT * FROM locks WHERE task_id = ? ORDER BY acquired_at ASC",
                    (task_id,),
                ).fetchall()
                task = dict(task_row)
                task["events"] = [dict(e) for e in events]
                task["locks"] = [dict(lk) for lk in locks]
                return task
            finally:
                conn.close()

    def claim_task(self, agent: str, task_id: int) -> dict[str, Any]:
        """Atomically claim an unclaimed task for an agent and transition it to in_progress."""
        agent = agent.strip()
        if not agent:
            raise ValueError("Agent name must not be empty.")
        now = iso_now()

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT * FROM tasks WHERE id = ?", (task_id,)
                ).fetchone()
                if existing is None:
                    raise KeyError(f"Task #{task_id} not found.")

                if existing["assignee"] is not None and existing["assignee"] != "":
                    raise ValueError(
                        f"Task #{task_id} is already claimed by '{existing['assignee']}' (status: {existing['status']})."
                    )
                if existing["status"] != "todo":
                    raise ValueError(
                        f"Task #{task_id} cannot be claimed because its status is '{existing['status']}' (expected 'todo')."
                    )

                branch = existing["branch"] or f"agent/{agent}/{task_id}-{_slugify(existing['title'])}"
                cur = conn.execute(
                    """
                    UPDATE tasks
                    SET assignee = ?, status = 'in_progress', branch = ?, updated_at = ?
                    WHERE id = ? AND status = 'todo' AND (assignee IS NULL OR assignee = '')
                    """,
                    (agent, branch, now, task_id),
                )
                if cur.rowcount != 1:
                    raise ValueError(
                        f"Task #{task_id} was claimed concurrently by another agent."
                    )

                # Ensure agent record exists and reflects current work
                agent_row = conn.execute(
                    "SELECT * FROM agents WHERE name = ?", (agent,)
                ).fetchone()
                if agent_row is None:
                    conn.execute(
                        """
                        INSERT INTO agents (name, kind, status, current_task_id, activity, last_heartbeat, registered_at)
                        VALUES (?, 'unknown', 'working', ?, ?, ?, ?)
                        """,
                        (agent, task_id, f"Claimed task #{task_id}: {existing['title']}", now, now),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE agents
                        SET status = 'working', current_task_id = ?,
                            activity = ?, last_heartbeat = ?
                        WHERE name = ?
                        """,
                        (task_id, f"Claimed task #{task_id}: {existing['title']}", now, agent),
                    )

                conn.execute(
                    """
                    INSERT INTO task_events (task_id, agent, event_type, message, ts)
                    VALUES (?, ?, 'claimed', ?, ?)
                    """,
                    (task_id, agent, f"Claimed by {agent} on branch {branch}", now),
                )
                conn.execute("COMMIT")
                row = conn.execute(
                    "SELECT * FROM tasks WHERE id = ?", (task_id,)
                ).fetchone()
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        task = dict(row)
        self._emit("task_claimed", task)
        return task

    def update_status(
        self, agent: str, task_id: int, status: str, message: str = ""
    ) -> dict[str, Any]:
        """Transition a task's status, record an audit event, and update agent state."""
        agent = agent.strip()
        status = status.strip()
        message = message.strip()
        if status not in VALID_TASK_STATUSES:
            raise ValueError(
                f"Invalid status '{status}'. Must be one of {sorted(VALID_TASK_STATUSES)}."
            )

        now = iso_now()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT * FROM tasks WHERE id = ?", (task_id,)
                ).fetchone()
                if existing is None:
                    raise KeyError(f"Task #{task_id} not found.")

                old_status = existing["status"]
                conn.execute(
                    """
                    UPDATE tasks
                    SET status = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (status, now, task_id),
                )

                # Update assignee's agent state if applicable
                target_agent = existing["assignee"] or agent
                if status in ("review", "done"):
                    conn.execute(
                        """
                        UPDATE agents
                        SET status = 'idle',
                            current_task_id = CASE WHEN current_task_id = ? THEN NULL ELSE current_task_id END,
                            activity = ?,
                            last_heartbeat = CASE WHEN name = ? THEN ? ELSE last_heartbeat END
                        WHERE name = ?
                        """,
                        (task_id, f"Task #{task_id} -> {status}", agent, now, target_agent),
                    )
                    # Release locks held on this task once it leaves active development
                    conn.execute("DELETE FROM locks WHERE task_id = ?", (task_id,))
                elif status == "blocked":
                    conn.execute(
                        """
                        UPDATE agents
                        SET status = 'blocked',
                            activity = ?,
                            last_heartbeat = CASE WHEN name = ? THEN ? ELSE last_heartbeat END
                        WHERE name = ?
                        """,
                        (message or f"Blocked on task #{task_id}", agent, now, target_agent),
                    )
                elif status == "in_progress":
                    conn.execute(
                        """
                        UPDATE agents
                        SET status = 'working',
                            current_task_id = ?,
                            activity = ?,
                            last_heartbeat = CASE WHEN name = ? THEN ? ELSE last_heartbeat END
                        WHERE name = ?
                        """,
                        (task_id, message or f"Working on task #{task_id}", agent, now, target_agent),
                    )

                event_msg = (
                    f"{old_status} -> {status}: {message}"
                    if message
                    else f"{old_status} -> {status}"
                )
                conn.execute(
                    """
                    INSERT INTO task_events (task_id, agent, event_type, message, ts)
                    VALUES (?, ?, 'status_changed', ?, ?)
                    """,
                    (task_id, agent, event_msg, now),
                )
                conn.execute("COMMIT")
                row = conn.execute(
                    "SELECT * FROM tasks WHERE id = ?", (task_id,)
                ).fetchone()
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        task = dict(row)
        self._emit("task_updated", task)
        return task

    def patch_task(
        self,
        task_id: int,
        *,
        assignee: str | None = ...,  # type: ignore[assignment]
        suggested_agent: str | None = ...,  # type: ignore[assignment]
        priority: int | None = None,
        status: str | None = None,
        title: str | None = None,
        description: str | None = None,
        actor: str = "human",
    ) -> dict[str, Any]:
        """Update task fields from the dashboard REST API (reassign, reprioritize, move status)."""
        now = iso_now()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT * FROM tasks WHERE id = ?", (task_id,)
                ).fetchone()
                if existing is None:
                    raise KeyError(f"Task #{task_id} not found.")

                updates: list[str] = []
                params: list[Any] = []
                changes: list[str] = []

                if assignee is not ...:
                    clean_assignee = assignee.strip() if isinstance(assignee, str) else None
                    if clean_assignee == "":
                        clean_assignee = None
                    updates.append("assignee = ?")
                    params.append(clean_assignee)
                    changes.append(f"assignee={clean_assignee or 'unassigned'}")

                if suggested_agent is not ...:
                    clean_suggested = (
                        suggested_agent.strip()
                        if isinstance(suggested_agent, str)
                        else None
                    )
                    if clean_suggested == "":
                        clean_suggested = None
                    updates.append("suggested_agent = ?")
                    params.append(clean_suggested)
                    changes.append(f"suggested_agent={clean_suggested or 'any'}")

                if priority is not None:
                    if priority < 1 or priority > 5:
                        raise ValueError("Priority must be between 1 and 5.")
                    updates.append("priority = ?")
                    params.append(priority)
                    changes.append(f"priority={priority}")

                if status is not None:
                    if status not in VALID_TASK_STATUSES:
                        raise ValueError(f"Invalid status '{status}'.")
                    updates.append("status = ?")
                    params.append(status)
                    changes.append(f"status={existing['status']}->{status}")

                if title is not None:
                    clean_title = title.strip()
                    if not clean_title:
                        raise ValueError("Task title must not be empty.")
                    updates.append("title = ?")
                    params.append(clean_title)
                    changes.append("title updated")

                if description is not None:
                    updates.append("description = ?")
                    params.append(description.strip())
                    changes.append("description updated")

                if updates:
                    updates.append("updated_at = ?")
                    params.append(now)
                    params.append(task_id)
                    conn.execute(
                        f"UPDATE tasks SET {', '.join(updates)} WHERE id = ?",
                        params,
                    )
                    conn.execute(
                        """
                        INSERT INTO task_events (task_id, agent, event_type, message, ts)
                        VALUES (?, ?, 'patched', ?, ?)
                        """,
                        (task_id, actor, ", ".join(changes), now),
                    )
                conn.execute("COMMIT")
                row = conn.execute(
                    "SELECT * FROM tasks WHERE id = ?", (task_id,)
                ).fetchone()
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        task = dict(row)
        self._emit("task_patched", task)
        return task

    # ------------------------------------------------------------------
    # Knowledge base (notes + FTS5)
    # ------------------------------------------------------------------

    def post_note(
        self,
        author: str,
        topic: str,
        content: str,
        tags: str | list[str] | None = None,
    ) -> dict[str, Any]:
        """Post a durable note to the shared knowledge base."""
        author = author.strip() or "unknown"
        topic = topic.strip()
        content = content.strip()
        if not topic:
            raise ValueError("Note topic must not be empty.")
        if not content:
            raise ValueError("Note content must not be empty.")

        if isinstance(tags, list):
            tags_str = ", ".join(str(t).strip() for t in tags if str(t).strip())
        elif tags is None:
            tags_str = ""
        else:
            tags_str = str(tags).strip()

        now = iso_now()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    """
                    INSERT INTO notes (topic, content, tags, author, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (topic, content, tags_str, author, now),
                )
                note_id = cur.lastrowid
                conn.execute("COMMIT")
                row = conn.execute(
                    "SELECT * FROM notes WHERE id = ?", (note_id,)
                ).fetchone()
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        note = dict(row)
        self._emit("note_posted", note)
        return note

    def search_notes(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Full-text search notes using FTS5 (with LIKE fallback for special syntax)."""
        q = query.strip()
        limit = max(1, min(limit, 100))
        with self._lock:
            conn = self._connect()
            try:
                if not q:
                    rows = conn.execute(
                        "SELECT * FROM notes ORDER BY id DESC LIMIT ?", (limit,)
                    ).fetchall()
                    return [dict(r) for r in rows]

                # Sanitize plain text tokens for safe FTS5 prefix/term matching
                tokens = [
                    "".join(ch for ch in tok if ch.isalnum() or ch in ("_", "-"))
                    for tok in q.split()
                ]
                tokens = [t for t in tokens if t]
                if tokens:
                    fts_query = " OR ".join(f'"{t}"*' for t in tokens)
                    try:
                        rows = conn.execute(
                            """
                            SELECT n.*, bm25(notes_fts) AS rank
                            FROM notes_fts
                            JOIN notes n ON notes_fts.rowid = n.id
                            WHERE notes_fts MATCH ?
                            ORDER BY rank ASC, n.id DESC
                            LIMIT ?
                            """,
                            (fts_query, limit),
                        ).fetchall()
                        if rows:
                            return [dict(r) for r in rows]
                    except sqlite3.OperationalError:
                        pass

                like_pat = f"%{q}%"
                rows = conn.execute(
                    """
                    SELECT * FROM notes
                    WHERE topic LIKE ? OR content LIKE ? OR tags LIKE ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (like_pat, like_pat, like_pat, limit),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # Advisory file locks & awareness
    # ------------------------------------------------------------------

    def acquire_lock(self, agent: str, path: str, task_id: int) -> dict[str, Any]:
        """Acquire an advisory lock on a file path, warning if another agent holds it."""
        agent = agent.strip()
        norm_path = path.strip().replace("\\", "/")
        if not norm_path:
            raise ValueError("Lock path must not be empty.")
        now = iso_now()

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT * FROM locks WHERE path = ?", (norm_path,)
                ).fetchone()
                if existing is not None and existing["agent"] != agent:
                    conn.execute("COMMIT")
                    return {
                        "acquired": False,
                        "conflict": True,
                        "warning": (
                            f"Advisory lock conflict: '{norm_path}' is currently locked by "
                            f"'{existing['agent']}' (task #{existing['task_id']})."
                        ),
                        "lock": dict(existing),
                    }

                conn.execute(
                    """
                    INSERT INTO locks (path, agent, task_id, acquired_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(path) DO UPDATE SET
                        agent = excluded.agent,
                        task_id = excluded.task_id,
                        acquired_at = excluded.acquired_at
                    """,
                    (norm_path, agent, task_id, now),
                )
                conn.execute("COMMIT")
                row = conn.execute(
                    "SELECT * FROM locks WHERE path = ?", (norm_path,)
                ).fetchone()
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        lock = dict(row)
        self._emit("lock_acquired", lock)
        return {"acquired": True, "conflict": False, "warning": None, "lock": lock}

    def release_lock(self, agent: str, path: str) -> dict[str, Any]:
        """Release an advisory file lock held by the specified agent."""
        agent = agent.strip()
        norm_path = path.strip().replace("\\", "/")
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT * FROM locks WHERE path = ?", (norm_path,)
                ).fetchone()
                if existing is None:
                    conn.execute("COMMIT")
                    return {"released": False, "reason": f"No lock found for '{norm_path}'."}
                if existing["agent"] != agent:
                    conn.execute("COMMIT")
                    return {
                        "released": False,
                        "reason": f"Lock on '{norm_path}' is owned by '{existing['agent']}', not '{agent}'.",
                    }
                conn.execute("DELETE FROM locks WHERE path = ?", (norm_path,))
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

        self._emit("lock_released", {"path": norm_path, "agent": agent})
        return {"released": True, "path": norm_path, "agent": agent}

    def who_is_working_on(self, path_or_topic: str) -> dict[str, Any]:
        """Find agents, active tasks, and locks matching a file path or topic keyword."""
        needle = path_or_topic.strip().replace("\\", "/")
        like_pat = f"%{needle}%"
        with self._lock:
            conn = self._connect()
            try:
                locks = conn.execute(
                    "SELECT * FROM locks WHERE path LIKE ? ORDER BY acquired_at DESC",
                    (like_pat,),
                ).fetchall()
                tasks = conn.execute(
                    """
                    SELECT * FROM tasks
                    WHERE status IN ('in_progress', 'review', 'blocked')
                      AND (title LIKE ? OR description LIKE ? OR branch LIKE ?)
                    ORDER BY priority ASC, id ASC
                    """,
                    (like_pat, like_pat, like_pat),
                ).fetchall()
                agents = conn.execute(
                    """
                    SELECT * FROM agents
                    WHERE status = 'working'
                      AND (activity LIKE ? OR name IN (
                          SELECT agent FROM locks WHERE path LIKE ?
                      ))
                    ORDER BY name ASC
                    """,
                    (like_pat, like_pat),
                ).fetchall()
                return {
                    "query": path_or_topic,
                    "locks": [dict(r) for r in locks],
                    "tasks": [dict(r) for r in tasks],
                    "agents": [dict(r) for r in agents],
                }
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # Dashboard snapshot
    # ------------------------------------------------------------------

    def get_state(
        self, event_limit: int = 50, note_limit: int = 30
    ) -> dict[str, Any]:
        """Return full Hub state for the dashboard (agents, tasks, events, notes, locks)."""
        self.sweep_offline_agents()
        with self._lock:
            conn = self._connect()
            try:
                agents = conn.execute(
                    """
                    SELECT a.*, t.title AS current_task_title
                    FROM agents a
                    LEFT JOIN tasks t ON a.current_task_id = t.id
                    ORDER BY a.name ASC
                    """
                ).fetchall()
                tasks = conn.execute(
                    "SELECT * FROM tasks ORDER BY priority ASC, id ASC"
                ).fetchall()
                events = conn.execute(
                    """
                    SELECT e.*, t.title AS task_title
                    FROM task_events e
                    LEFT JOIN tasks t ON e.task_id = t.id
                    ORDER BY e.id DESC
                    LIMIT ?
                    """,
                    (event_limit,),
                ).fetchall()
                notes = conn.execute(
                    "SELECT * FROM notes ORDER BY id DESC LIMIT ?", (note_limit,)
                ).fetchall()
                locks = conn.execute(
                    "SELECT * FROM locks ORDER BY acquired_at DESC"
                ).fetchall()
                return {
                    "server_time": iso_now(),
                    "agents": [dict(r) for r in agents],
                    "tasks": [dict(r) for r in tasks],
                    "events": [dict(r) for r in events],
                    "notes": [dict(r) for r in notes],
                    "locks": [dict(r) for r in locks],
                }
            finally:
                conn.close()
