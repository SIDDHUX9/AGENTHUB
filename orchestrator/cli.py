"""AgentHub orchestrator CLI: plan, run (nemotron / claude), status, stop/resume."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

DEFAULT_HUB_URL = os.getenv("AGENTHUB_URL", "http://127.0.0.1:8765")
DEFAULT_STOP_FILE = Path(".agenthub/STOP")
DEFAULT_LOG_DIR = Path("logs")
PROMPTS_DIR = Path("scripts/agent-prompts")


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slugify(text: str, max_len: int = 32) -> str:
    out: list[str] = []
    prev_dash = False
    for ch in text.lower():
        if ch.isalnum():
            out.append(ch)
            prev_dash = False
        elif not prev_dash:
            out.append("-")
            prev_dash = True
    return "".join(out).strip("-")[:max_len].strip("-") or "task"


def _find_bash() -> str:
    """Locate a bash executable (Git Bash on Windows, bash on POSIX)."""
    if os.name != "nt":
        return shutil.which("bash") or "/bin/bash"
    candidates = [
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files (x86)\Git\bin\bash.exe",
    ]
    for cand in candidates:
        if Path(cand).exists():
            return cand
    found = shutil.which("bash")
    if found:
        return found
    raise FileNotFoundError("Could not locate bash executable (install Git for Windows).")


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _read_prompt(filename: str) -> str:
    path = _repo_root() / PROMPTS_DIR / filename
    if not path.exists():
        raise FileNotFoundError(f"Prompt file missing: {path}")
    return path.read_text(encoding="utf-8").strip()


def _log_line(log_path: Path, text: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(f"[{_utc_stamp()}] {text}\n")


def _stop_requested(stop_file: Path) -> bool:
    return stop_file.exists()


def _fetch_state(hub_url: str) -> dict[str, Any]:
    resp = httpx.get(f"{hub_url.rstrip('/')}/api/state", timeout=5.0)
    resp.raise_for_status()
    return resp.json()


def select_next_task(
    tasks: list[dict[str, Any]],
    agent: str,
    *,
    review_mode: bool = False,
) -> dict[str, Any] | None:
    """Pick the highest-priority task for the given agent (or review queue)."""
    if review_mode:
        review_tasks = [t for t in tasks if t.get("status") == "review"]
        review_tasks.sort(key=lambda t: (int(t.get("priority", 3)), int(t["id"])))
        return review_tasks[0] if review_tasks else None

    unclaimed = [
        t
        for t in tasks
        if t.get("status") == "todo" and not (t.get("assignee") or "").strip()
    ]
    if not unclaimed:
        return None

    def rank(t: dict[str, Any]) -> tuple[int, int, int]:
        suggested = (t.get("suggested_agent") or "").strip()
        if suggested == agent:
            bucket = 0
        elif not suggested:
            bucket = 1
        else:
            bucket = 2
        return (bucket, int(t.get("priority", 3)), int(t["id"]))

    unclaimed.sort(key=rank)
    return unclaimed[0]


def ensure_worktree(agent: str, slug: str, repo_root: Path | None = None) -> Path:
    """Create (or reuse) an isolated worktree via scripts/worktree.sh."""
    root = repo_root or _repo_root()
    bash_exe = _find_bash()
    proc = subprocess.run(
        [bash_exe, "scripts/worktree.sh", agent, slug],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=True,
    )
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if not lines:
        raise RuntimeError("worktree.sh did not print a worktree path.")
    raw_path = lines[-1]
    # Convert MSYS /c/Users/... paths on Windows to C:\Users\...
    if os.name == "nt" and raw_path.startswith("/") and len(raw_path) > 2 and raw_path[2] == "/":
        drive = raw_path[1].upper()
        raw_path = f"{drive}:{raw_path[2:]}"
    return Path(raw_path)


def _run_with_safety(
    cmd: list[str],
    *,
    cwd: Path,
    timeout: int,
    stop_file: Path,
    log_path: Path,
    dry_run: bool = False,
) -> int:
    """Run a subprocess with timeout, kill-switch polling, and per-agent logging."""
    _log_line(log_path, f"CMD ({cwd}): {' '.join(cmd)}")
    if dry_run:
        _log_line(log_path, "DRY-RUN: skipping process execution.")
        print(f"[dry-run] cwd={cwd} cmd={' '.join(cmd)}")
        return 0

    with log_path.open("a", encoding="utf-8") as log_fh:
        log_fh.write(f"--- BEGIN OUTPUT ({_utc_stamp()}) ---\n")
        log_fh.flush()
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            text=True,
        )
        start = time.monotonic()
        while True:
            ret = proc.poll()
            if ret is not None:
                log_fh.write(f"--- END OUTPUT rc={ret} ({_utc_stamp()}) ---\n")
                return ret
            if _stop_requested(stop_file):
                _log_line(log_path, f"KILL SWITCH {stop_file} detected; terminating PID {proc.pid}.")
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return 130
            if time.monotonic() - start > timeout:
                _log_line(log_path, f"TIMEOUT after {timeout}s; terminating PID {proc.pid}.")
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return 124
            time.sleep(1.0)


def cmd_plan(args: argparse.Namespace) -> int:
    """Break a high-level goal into <=8 Hub tasks using headless Claude Code."""
    stop_file = Path(args.stop_file)
    if _stop_requested(stop_file):
        print(f"Kill switch active ({stop_file}). Aborting.", file=sys.stderr)
        return 1

    root = _repo_root()
    planner_template = _read_prompt("claude-plan.md")
    full_prompt = f"{planner_template}\n\nGoal:\n{args.goal.strip()}\n"
    log_path = root / DEFAULT_LOG_DIR / "claude-plan.log"

    cmd = [
        "claude",
        "-p",
        full_prompt,
        "--mcp-config",
        str(root / ".mcp.json"),
        "--permission-mode",
        "acceptEdits",
    ]
    print(f"Running planner for goal: {args.goal}")
    rc = _run_with_safety(
        cmd,
        cwd=root,
        timeout=args.timeout,
        stop_file=stop_file,
        log_path=log_path,
        dry_run=args.dry_run,
    )
    print(f"Planner finished with exit code {rc}. Log: {log_path}")
    return rc


def cmd_run(args: argparse.Namespace) -> int:
    """Run a worker loop for 'nemotron' or 'claude' (with optional --review mode)."""
    agent = args.agent
    root = _repo_root()
    stop_file = Path(args.stop_file)
    log_path = root / DEFAULT_LOG_DIR / f"{agent}.log"

    if agent == "claude" and args.review:
        base_prompt = _read_prompt("claude-review.md")
    elif agent == "claude":
        base_prompt = _read_prompt("claude.md")
    elif agent == "nemotron":
        base_prompt = _read_prompt("nemotron.md")
    else:
        print(f"Unsupported automated agent '{agent}'. Use 'claude' or 'nemotron'.", file=sys.stderr)
        return 2

    iterations = 0
    while iterations < args.max_iterations:
        if _stop_requested(stop_file):
            msg = f"Kill switch detected at {stop_file}; stopping {agent} loop."
            _log_line(log_path, msg)
            print(msg)
            return 0

        try:
            state = _fetch_state(args.hub_url)
        except Exception as exc:
            msg = f"Cannot reach Hub at {args.hub_url}: {exc}"
            _log_line(log_path, msg)
            print(msg, file=sys.stderr)
            return 1

        task = select_next_task(
            state.get("tasks", []),
            agent,
            review_mode=(agent == "claude" and args.review),
        )
        if task is None:
            mode_label = "review" if (agent == "claude" and args.review) else "todo"
            msg = f"No suitable '{mode_label}' tasks found for {agent}. Exiting loop."
            _log_line(log_path, msg)
            print(msg)
            return 0

        iterations += 1
        task_id = int(task["id"])
        slug = f"{task_id}-{_slugify(task['title'])}"

        if agent == "claude" and args.review:
            work_cwd = root
            task_prompt = (
                f"{base_prompt}\n\n"
                f"Focus on review task #{task_id}: {task['title']}\n"
                f"Branch: {task.get('branch') or '(check task details)'}\n"
            )
            cmd = [
                "claude",
                "-p",
                task_prompt,
                "--mcp-config",
                str(root / ".mcp.json"),
                "--permission-mode",
                "acceptEdits",
            ]
        else:
            work_cwd = ensure_worktree(agent, slug, repo_root=root)
            task_prompt = (
                f"{base_prompt}\n\n"
                f"Target task #{task_id}: {task['title']}\n"
                f"Description: {task.get('description', '')}\n"
                f"Your current working directory is already your isolated worktree: {work_cwd}\n"
            )
            if agent == "nemotron":
                cmd = ["opencode", "run", "--auto", task_prompt]
            else:
                cmd = [
                    "claude",
                    "-p",
                    task_prompt,
                    "--mcp-config",
                    str(root / ".mcp.json"),
                    "--permission-mode",
                    "acceptEdits",
                ]

        print(f"[{iterations}/{args.max_iterations}] {agent} -> task #{task_id}: {task['title']}")
        rc = _run_with_safety(
            cmd,
            cwd=work_cwd,
            timeout=args.timeout,
            stop_file=stop_file,
            log_path=log_path,
            dry_run=args.dry_run,
        )
        if rc != 0:
            print(f"Iteration {iterations} exited with code {rc}. See {log_path}")
            if rc in (124, 130):
                return rc
        if args.dry_run:
            # In dry-run the Hub task isn't actually mutated, so stop after 1 preview iteration
            break
        if args.once:
            break

    return 0


def cmd_status(args: argparse.Namespace) -> int:
    """Print registered agents and tasks in readable terminal tables."""
    try:
        state = _fetch_state(args.hub_url)
    except Exception as exc:
        print(f"Failed to query Hub at {args.hub_url}: {exc}", file=sys.stderr)
        return 1

    agents = state.get("agents", [])
    tasks = state.get("tasks", [])

    print("=== AGENTS ===")
    if not agents:
        print("  (none registered)")
    else:
        print(f"  {'NAME':<14} {'KIND':<14} {'STATUS':<10} {'TASK':<8} ACTIVITY")
        for a in agents:
            task_col = f"#{a['current_task_id']}" if a.get("current_task_id") else "-"
            print(
                f"  {a['name']:<14} {a['kind']:<14} {a['status']:<10} {task_col:<8} {a.get('activity', '')}"
            )

    print("\n=== TASKS ===")
    if not tasks:
        print("  (no tasks)")
    else:
        print(f"  {'ID':<5} {'PRI':<4} {'STATUS':<12} {'ASSIGNEE':<13} {'SUGGESTED':<13} TITLE")
        for t in tasks:
            print(
                f"  #{t['id']:<4} P{t['priority']:<3} {t['status']:<12} "
                f"{(t.get('assignee') or '-'):<13} {(t.get('suggested_agent') or '-'):<13} {t['title']}"
            )
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    """Create the kill-switch file (.agenthub/STOP)."""
    stop_file = Path(args.stop_file)
    stop_file.parent.mkdir(parents=True, exist_ok=True)
    stop_file.write_text(f"Stopped at {_utc_stamp()}\n", encoding="utf-8")
    print(f"Kill switch activated: {stop_file}")
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    """Remove the kill-switch file (.agenthub/STOP)."""
    stop_file = Path(args.stop_file)
    if stop_file.exists():
        stop_file.unlink()
        print(f"Kill switch cleared: {stop_file}")
    else:
        print(f"No kill switch active at {stop_file}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agenthub",
        description="AgentHub multi-agent orchestrator CLI",
    )
    parser.add_argument(
        "--hub-url",
        default=DEFAULT_HUB_URL,
        help=f"AgentHub server base URL (default: {DEFAULT_HUB_URL})",
    )
    parser.add_argument(
        "--stop-file",
        default=str(DEFAULT_STOP_FILE),
        help=f"Kill switch file path (default: {DEFAULT_STOP_FILE})",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", help="Decompose a goal into <=8 Hub tasks via claude -p")
    p_plan.add_argument("goal", help="Goal description")
    p_plan.add_argument("--timeout", type=int, default=300, help="Timeout in seconds")
    p_plan.add_argument("--dry-run", action="store_true", help="Print command without executing")
    p_plan.set_defaults(func=cmd_plan)

    p_run = sub.add_parser("run", help="Run worker loop for nemotron or claude")
    p_run.add_argument("agent", choices=["nemotron", "claude"], help="Agent to run")
    p_run.add_argument("--review", action="store_true", help="Claude review mode for 'review' tasks")
    p_run.add_argument("--max-iterations", type=int, default=10, help="Max tasks to process")
    p_run.add_argument("--timeout", type=int, default=600, help="Per-task timeout in seconds")
    p_run.add_argument("--once", action="store_true", help="Stop after one task")
    p_run.add_argument("--dry-run", action="store_true", help="Preview next task/worktree without executing")
    p_run.set_defaults(func=cmd_run)

    p_status = sub.add_parser("status", help="Show agents and tasks table")
    p_status.set_defaults(func=cmd_status)

    p_stop = sub.add_parser("stop", help="Activate .agenthub/STOP kill switch")
    p_stop.set_defaults(func=cmd_stop)

    p_resume = sub.add_parser("resume", help="Clear .agenthub/STOP kill switch")
    p_resume.set_defaults(func=cmd_resume)

    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
