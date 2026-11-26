"""Unit and integration tests for AgentHub HubDB and REST API."""

from __future__ import annotations

import threading
from datetime import timedelta
from pathlib import Path

import pytest

from hub.db import HubDB, utc_now


@pytest.fixture()
def db(tmp_path: Path) -> HubDB:
    return HubDB(db_path=tmp_path / "test_agenthub.db", offline_after_seconds=300)


def test_claim_race_only_one_wins(db: HubDB) -> None:
    db.register_agent("claude", "claude-code")
    db.register_agent("nemotron", "opencode")
    task = db.create_task("Implement /health", "Add health endpoint", created_by="claude")

    barrier = threading.Barrier(2)
    results: dict[str, tuple[bool, object]] = {}

    def attempt(agent_name: str) -> None:
        barrier.wait()
        try:
            claimed = db.claim_task(agent_name, task["id"])
            results[agent_name] = (True, claimed)
        except Exception as exc:
            results[agent_name] = (False, str(exc))

    t1 = threading.Thread(target=attempt, args=("claude",))
    t2 = threading.Thread(target=attempt, args=("nemotron",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    winners = [name for name, (ok, _) in results.items() if ok]
    losers = [name for name, (ok, _) in results.items() if not ok]
    assert len(winners) == 1
    assert len(losers) == 1
    assert "claimed" in str(results[losers[0]][1]).lower()

    detail = db.get_task(task["id"])
    assert detail["assignee"] == winners[0]
    assert detail["status"] == "in_progress"
    assert any(ev["event_type"] == "claimed" for ev in detail["events"])


def test_status_transitions_and_subtask_cap(db: HubDB) -> None:
    db.register_agent("nemotron", "opencode")
    parent = db.create_task("Parent goal", "Root", created_by="claude")

    for i in range(5):
        db.create_task(f"Subtask {i+1}", "desc", parent_id=parent["id"], created_by="claude")
    with pytest.raises(ValueError, match="maximum of 5 subtasks"):
        db.create_task("Subtask 6", "desc", parent_id=parent["id"], created_by="claude")

    claimed = db.claim_task("nemotron", parent["id"])
    assert claimed["status"] == "in_progress"
    assert claimed["branch"].startswith("agent/nemotron/")

    blocked = db.update_status("nemotron", parent["id"], "blocked", "waiting on API key")
    assert blocked["status"] == "blocked"
    agents = {a["name"]: a for a in db.list_agents(sweep_offline=False)}
    assert agents["nemotron"]["status"] == "blocked"

    resumed = db.update_status("nemotron", parent["id"], "in_progress", "resuming work")
    assert resumed["status"] == "in_progress"

    in_review = db.update_status("nemotron", parent["id"], "review", "tests pass, ready for review")
    assert in_review["status"] == "review"
    agents = {a["name"]: a for a in db.list_agents(sweep_offline=False)}
    assert agents["nemotron"]["status"] == "idle"
    assert agents["nemotron"]["current_task_id"] is None

    done = db.update_status("claude", parent["id"], "done", "merged to main")
    assert done["status"] == "done"

    with pytest.raises(ValueError, match="Invalid status"):
        db.update_status("claude", parent["id"], "unknown_state", "nope")


def test_fts_notes_search(db: HubDB) -> None:
    db.post_note(
        author="claude",
        topic="SQLite WAL configuration",
        content="Enable PRAGMA journal_mode=WAL and busy_timeout=5000 for concurrent writers.",
        tags=["sqlite", "architecture"],
    )
    db.post_note(
        author="antigravity",
        topic="Dashboard SSE reconnect",
        content="Use EventSource with exponential backoff on network disconnect.",
        tags="frontend, sse",
    )

    wal_hits = db.search_notes("WAL busy_timeout")
    assert len(wal_hits) == 1
    assert wal_hits[0]["author"] == "claude"

    tag_hits = db.search_notes("frontend")
    assert len(tag_hits) == 1
    assert tag_hits[0]["topic"] == "Dashboard SSE reconnect"

    special_hits = db.search_notes("journal_mode=WAL")
    assert len(special_hits) >= 1


def test_offline_timeout_and_recovery(db: HubDB) -> None:
    db.register_agent("antigravity", "ide")
    db.heartbeat("antigravity", "inspecting dashboard")

    # 4 minutes later -> still online
    t_4m = utc_now() + timedelta(minutes=4)
    marked = db.sweep_offline_agents(now=t_4m)
    assert marked == []

    # 6 minutes later -> marked offline
    t_6m = utc_now() + timedelta(minutes=6)
    marked = db.sweep_offline_agents(now=t_6m)
    assert marked == ["antigravity"]
    agents = {a["name"]: a for a in db.list_agents(sweep_offline=False)}
    assert agents["antigravity"]["status"] == "offline"

    # Fresh heartbeat revives agent
    db.heartbeat("antigravity", "back online")
    agents = {a["name"]: a for a in db.list_agents(sweep_offline=False)}
    assert agents["antigravity"]["status"] == "idle"


def test_advisory_locks_and_awareness(db: HubDB) -> None:
    task = db.create_task("Edit hub/server.py", "Add endpoint", created_by="claude")
    db.claim_task("claude", task["id"])

    ok = db.acquire_lock("claude", "hub/server.py", task["id"])
    assert ok["acquired"] is True
    assert ok["conflict"] is False

    conflict = db.acquire_lock("nemotron", "hub/server.py", task["id"])
    assert conflict["acquired"] is False
    assert conflict["conflict"] is True
    assert "claude" in conflict["warning"]

    who = db.who_is_working_on("hub/server.py")
    assert len(who["locks"]) == 1
    assert who["locks"][0]["agent"] == "claude"

    rel = db.release_lock("claude", "hub/server.py")
    assert rel["released"] is True
    ok2 = db.acquire_lock("nemotron", "hub/server.py", task["id"])
    assert ok2["acquired"] is True
