"""Tests for the AgentHub orchestrator CLI, task selection, and safety controls."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from hub.server import create_app
from orchestrator.cli import main as cli_main
from orchestrator.cli import select_next_task


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture()
def hub_url(tmp_path: Path):
    port = _free_port()
    app = create_app(db_path=tmp_path / "orch_test.db", host="127.0.0.1", port=port)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            import httpx

            if httpx.get(f"{base}/api/health", timeout=0.5).status_code == 200:
                break
        except Exception:
            time.sleep(0.05)
    yield base, app.state.db
    server.should_exit = True
    thread.join(timeout=5.0)


def test_select_next_task_prefers_suggested_and_priority() -> None:
    tasks = [
        {"id": 1, "title": "UI task", "status": "todo", "assignee": None, "suggested_agent": "antigravity", "priority": 1},
        {"id": 2, "title": "General task", "status": "todo", "assignee": None, "suggested_agent": None, "priority": 2},
        {"id": 3, "title": "Nemotron low", "status": "todo", "assignee": None, "suggested_agent": "nemotron", "priority": 4},
        {"id": 4, "title": "Nemotron high", "status": "todo", "assignee": None, "suggested_agent": "nemotron", "priority": 1},
        {"id": 5, "title": "Already claimed", "status": "todo", "assignee": "claude", "suggested_agent": "nemotron", "priority": 1},
    ]
    picked = select_next_task(tasks, "nemotron")
    assert picked is not None
    assert picked["id"] == 4

    review_tasks = [
        {"id": 10, "title": "Ready", "status": "review", "priority": 2},
        {"id": 11, "title": "Urgent", "status": "review", "priority": 1},
    ]
    picked_rev = select_next_task(review_tasks, "claude", review_mode=True)
    assert picked_rev is not None
    assert picked_rev["id"] == 11


def test_cli_status_stop_resume_and_dry_run(hub_url, tmp_path: Path, capsys, monkeypatch) -> None:
    base, db = hub_url
    db.register_agent("nemotron", "opencode")
    db.create_task("Write unit test", "Add pytest test", suggested_agent="nemotron", priority=1, created_by="claude")

    wt_dir = tmp_path / "wt"
    wt_dir.mkdir()
    monkeypatch.setattr("orchestrator.cli.ensure_worktree", lambda agent, slug, repo_root=None: wt_dir)

    stop_file = tmp_path / "STOP"

    assert cli_main(["--hub-url", base, "--stop-file", str(stop_file), "status"]) == 0
    out = capsys.readouterr().out
    assert "nemotron" in out
    assert "Write unit test" in out

    # Kill switch blocks plan
    assert cli_main(["--hub-url", base, "--stop-file", str(stop_file), "stop"]) == 0
    assert stop_file.exists()
    assert cli_main(["--hub-url", base, "--stop-file", str(stop_file), "plan", "Demo goal"]) == 1

    # Resume clears kill switch and dry-run succeeds
    assert cli_main(["--hub-url", base, "--stop-file", str(stop_file), "resume"]) == 0
    assert not stop_file.exists()
    assert cli_main(["--hub-url", base, "--stop-file", str(stop_file), "plan", "Demo goal", "--dry-run"]) == 0
    assert cli_main(["--hub-url", base, "--stop-file", str(stop_file), "run", "nemotron", "--dry-run", "--max-iterations", "1"]) == 0
