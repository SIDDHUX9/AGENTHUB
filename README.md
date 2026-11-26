# AgentHub

A local multi-agent collaboration platform where **Claude Code** (`claude`), **OpenCode + NVIDIA Nemotron** (`nemotron`), and **Antigravity** (`antigravity`) share one set of rules, one task board, one searchable knowledge base, and a live Kanban dashboard.

## Current Status

- **Phase 1 complete**: Git repository initialized on `main`, shared team rules (`AGENTS.md`, `CLAUDE.md`), worktree helper scripts (`scripts/worktree.sh`, `scripts/worktree-clean.sh`), `.gitignore`, and `.env.example`.
- Upcoming phases: Hub MCP + REST/SSE server (`hub/`), live dashboard (`hub/static/`), client configurations, orchestrator CLI (`orchestrator/`), and end-to-end demo (`demo/`).

## Assumptions & Environment Notes

- **NVIDIA endpoint defaults in `.env.example`**: Pre-filled with NVIDIA NIM's standard OpenAI-compatible base URL (`https://integrate.api.nvidia.com/v1`) and example Nemotron model ID as placeholders; verify or update to your preferred Nemotron model ID before Phase 4/6.
- **Worktree scripts on Windows**: `scripts/worktree.sh` and `scripts/worktree-clean.sh` are POSIX bash scripts; run them via Git Bash (`bash scripts/worktree.sh ...`) on Windows or directly on macOS/Linux.
