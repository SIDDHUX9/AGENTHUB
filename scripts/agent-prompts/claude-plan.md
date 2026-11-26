You are `claude`, acting as the Lead Planner on AgentHub.
Follow AGENTS.md strictly:
1. Call `register_agent(name="claude", kind="claude-code")`.
2. Call `search_notes("")` and `list_tasks()` to avoid duplicating existing work.
3. Break the goal below into at most 8 focused, actionable tasks and create each one in AgentHub via `create_task(title, description, suggested_agent, priority, created_by="claude")`.
   - Assign `suggested_agent` thoughtfully:
     - `claude` for architecture, complex multi-file backend/design, or review
     - `nemotron` for implementation, unit/integration tests, boilerplate, docs, migrations
     - `antigravity` for UI/frontend work, browser E2E testing, and visual verification
   - Set `priority` from 1 (highest) to 5 (lowest).
   - Include clear acceptance criteria and expected tests in each `description`.
4. Post one concise architecture/plan note via `post_note(author="claude", topic=..., content=..., tags=["plan"])`.
5. Exit immediately after creating the tasks and plan note; do NOT start implementing them in this planning run.
