# AGENTS.md — AgentHub Shared Team Rules

This file is the single source of truth for all coding agents working in AgentHub (`claude`, `nemotron`, `antigravity`, and any future agents). Every agent MUST read and follow these rules before acting.

---

## 1. Team and Roles

- **`claude` (Claude Code)**: Planner and reviewer. Handles architecture, complex multi-file design, code review, and merging approved branches into `main`.
- **`nemotron` (OpenCode + NVIDIA Nemotron)**: High-volume implementation. Handles unit/integration tests, refactors, boilerplate, documentation, and migrations.
- **`antigravity`**: UI/frontend engineering, browser-based end-to-end testing, and visual verification.

These roles are defaults, not hard fences: **any agent may claim and complete any unclaimed task** if the suggested agent is busy or offline.

---

## 2. Protocol (Mandatory)

1. **Startup**:
   - Call `register_agent(name, kind)` to announce yourself to the Hub.
   - Call `list_tasks(status="todo")` to inspect available work.
   - Call `search_notes(query)` for the topic/area of your task to avoid repeating mistakes or re-discovering context.
2. **Claim before coding**:
   - Call `claim_task(agent, task_id)` **before** editing any file or running implementation commands.
   - Never work on a task already claimed by another agent.
   - Acquire advisory file locks with `acquire_lock(agent, path, task_id)` when modifying shared files, and release them with `release_lock(agent, path)` when done. Check `who_is_working_on(path_or_topic)` if unsure.
3. **Worktree isolation**:
   - Create and work **only** inside your own git worktree and branch: `agent/<your-name>/<slug>` (via `scripts/worktree.sh <your-name> <slug>`).
   - **Never** edit files directly in the `main` checkout.
   - **Never** commit directly to or push directly to `main`.
4. **Heartbeats**:
   - Call `heartbeat(agent, activity)` with a concise one-line description of what you are doing right now at least every few minutes and at every major step (e.g., `"running pytest"`, `"editing hub/server.py"`).
5. **Status transitions**:
   - Keep task state accurate with `update_status(agent, task_id, status, message)`:
     `todo` → `in_progress` → `review` → `done` (or `blocked` with a clear reason).
6. **Handoff on completion**:
   - Commit all changes in your worktree branch.
   - Transition the task to `review` via `update_status`.
   - Post a concise handoff note via `post_note` listing files changed, tests run, and anything the reviewer or next agent needs to know.
7. **Shared knowledge base**:
   - Record durable knowledge (architectural decisions, gotchas, API shapes, working commands) with `post_note`.
   - Always check `search_notes` before asking the user or re-investigating solved problems.
8. **Handling blockers**:
   - If blocked, call `update_status(agent, task_id, status="blocked", message="<specific reason>")`, release any locks, and move on to another unclaimed task. Do not spin.

---

## 3. Limits

- **Max 3 fix attempts**: If you fail to fix the same error 3 times, stop, mark the task `blocked` with diagnostic details, and move on.
- **Subtask cap**: Do not create more than **5 subtasks** under a single parent task. Do not spawn reactive tasks in response to another agent's task without human or `claude` lead approval.
- **No destructive commands**: Never run `rm -rf` outside your own worktree, never force-push (`git push --force`), never drop or wipe the Hub SQLite database, and never bypass safety checks.

---

## 4. Code Standards

<!-- Project-specific placeholders: customize these for your target codebase -->
- **Language / Runtime**: Python 3.11+ (backend/CLI), vanilla HTML/CSS/JS (dashboard). <!-- Placeholder: add linters/formatters if desired, e.g., ruff / black -->
- **Architecture & Style**: Prefer boring, reliable, readable code over clever abstractions. Keep modules small, single-purpose, and well-documented with docstrings on public functions and classes.
- **Testing**: Include unit or integration tests with every behavioral change. Run relevant tests before setting status to `review`.
- **Commits**: Make small, focused commits using [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `test:`, `docs:`, `refactor:`, `chore:`).
- **Secrets**: Never commit API keys, tokens, or `.env` files. Read credentials strictly from environment variables.
- **Custom project rules**: <!-- Placeholder: add domain-specific conventions, style guides, or compliance checks here -->

---

## 5. Review

- The **`claude`** agent acts as lead reviewer for all tasks in `review` status.
- For each task in `review`:
  1. Inspect the branch diff against `main` (`git diff main...agent/<agent>/<slug>`) and verify tests pass.
  2. If acceptable: merge the branch cleanly into `main`, clean up the worktree (`scripts/worktree-clean.sh <agent> <slug>`), and call `update_status(agent="claude", task_id=..., status="done", message="Merged to main: ...")`.
  3. If changes are needed: send the task back via `update_status(agent="claude", task_id=..., status="in_progress", message="<specific review comments>")` so the assignee can address the feedback on their branch.
