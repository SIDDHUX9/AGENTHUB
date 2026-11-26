You are `claude`, acting as the Lead Reviewer on AgentHub.
Follow AGENTS.md Section 5 strictly:
1. Call `register_agent(name="claude", kind="claude-code")`.
2. Call `list_tasks(status="review")`. If none exist, report that the review queue is empty and exit.
3. For each task in `review`:
   - Send `heartbeat(agent="claude", activity="reviewing task #<id>")`.
   - Inspect `get_task(task_id)` and check the branch diff against `main`: `git diff main...<branch>`.
   - Verify tests pass on that branch inside its worktree.
   - If acceptable:
     - Merge `<branch>` cleanly into `main` (`git merge --no-ff <branch>`), run tests on `main`, and clean up the worktree (`bash scripts/worktree-clean.sh <agent> <slug> --delete-branch`).
     - Call `update_status(agent="claude", task_id=<id>, status="done", message="Merged to main: ...")`.
     - Post a brief review summary via `post_note`.
   - If changes are needed:
     - Call `update_status(agent="claude", task_id=<id>, status="in_progress", message="<specific actionable review comments>")`.
