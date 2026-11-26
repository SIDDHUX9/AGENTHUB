# AgentHub

A local multi-agent engineering platform where **Claude Code** (`claude`), **OpenCode + NVIDIA Nemotron** (`nemotron`), and **Antigravity** (`antigravity`) share one rule set (`AGENTS.md`), one SQLite-backed task board and knowledge base (`hub/`), one live Kanban dashboard (`http://127.0.0.1:8765/`), and isolated git worktrees.

## Architecture

One local Python process (`127.0.0.1:8765`) serves everything:
- **MCP Streamable HTTP**: `http://127.0.0.1:8765/mcp` (13 coordination tools via `FastMCP`)
- **REST + SSE API**: `http://127.0.0.1:8765/api/...` (`/api/state`, `/api/stream`, `/api/tasks`, `/api/tasks/{id}`, `/api/notes`, `/api/health`)
- **Live Dashboard**: `http://127.0.0.1:8765/` (dark-theme vanilla HTML/CSS/JS Kanban + Agent cards + Activity feed + FTS5 Knowledge search)

## Install

Requirements: Python 3.11+, [`uv`](https://docs.astral.sh/uv/), Git (with Git Bash on Windows), and optionally `claude` (Claude Code) and `opencode` (OpenCode CLI).

```bash
git clone <your-repo-url> agenthub
cd agenthub
uv sync --no-install-project --extra dev
cp .env.example .env
```

Edit `.env` (never commit it) and set your NVIDIA NIM credentials:
```env
NVIDIA_BASE_URL=https://integrate.api.nvidia.com/v1
NVIDIA_API_KEY=nvapi-...
NEMOTRON_MODEL=nvidia/llama-3.1-nemotron-70b-instruct
```

## Start the Hub

Using Git Bash / macOS / Linux:
```bash
./start.sh
```
Or directly on Windows PowerShell:
```powershell
.venv\Scripts\python.exe -m hub.server
```
Then open `http://127.0.0.1:8765/` in your browser.

## Agent Configuration

### 1. Claude Code (`claude`)
- Rules: [CLAUDE.md](CLAUDE.md) imports `@AGENTS.md`.
- MCP: [.mcp.json](.mcp.json) registers `agenthub` at `http://127.0.0.1:8765/mcp`.
- First-time approval: start `claude` once in the repo and approve the project `.mcp.json` server (or verify with `claude mcp list`).

### 2. OpenCode + NVIDIA Nemotron (`nemotron`)
- Config: [opencode.json](opencode.json) sets `instructions: ["AGENTS.md"]`, registers `agenthub` as a `"remote"` MCP server, and defines the `nvidia` provider via `@ai-sdk/openai-compatible` reading `NVIDIA_API_KEY` from `{env:NVIDIA_API_KEY}`.
- Verify with the Hub running: `opencode mcp list` (should show `✓ agenthub connected`).
- **Note on `opencode.json` placeholders**: OpenCode v2.3.2 expands `{env:NVIDIA_API_KEY}` in `options.apiKey` at runtime, while `options.baseURL` and the `models` key expect literal strings in `opencode.json`. Update `opencode.json` if you use a different OpenAI-compatible base URL or Nemotron model ID.

### 3. Antigravity (`antigravity`)
- Rules: Antigravity automatically discovers [AGENTS.md](AGENTS.md) at the repository root.
- MCP config file: `~/.gemini/config/mcp_config.json` (on Windows: `C:\Users\<user>\.gemini\config\mcp_config.json`):
  ```json
  {
    "mcpServers": {
      "agenthub": {
        "url": "http://127.0.0.1:8765/mcp"
      }
    }
  }
  ```
- **UI steps (if editing/verifying via Antigravity UI)**:
  1. Open **Additional Options (`...`) > MCP Servers** (or **Skills & Customizations > MCP Servers** in the left sidebar).
  2. Click **Manage MCP Servers** / **View raw config (`mcp_config.json`)**.
  3. Confirm `"agenthub"` points to `"http://127.0.0.1:8765/mcp"` and click **Refresh** while `./start.sh` is running.
- Startup prompt: paste [scripts/agent-prompts/antigravity.md](scripts/agent-prompts/antigravity.md) into a new Antigravity chat in this workspace.

## Orchestrator CLI

Run via `.venv\Scripts\python.exe -m orchestrator.cli` (or `uv run --no-sync python -m orchestrator.cli`):

- `plan "<goal>"` — calls `claude -p` headlessly to decompose a goal into up to 8 tasks in the Hub.
- `run nemotron` — loops through unclaimed `todo` tasks suited to `nemotron`, creating a git worktree per task and invoking `opencode run`.
- `run claude` — loops through unclaimed `todo` tasks using `claude -p` in an isolated worktree.
- `run claude --review` — inspects tasks in `review` status, checks `git diff main...<branch>`, merges or sends feedback.
- `status` — prints the live agent and task tables.
- `stop` / `resume` — creates or clears `.agenthub/STOP` (checked before every iteration and while child processes run).

Logs are written per agent under `logs/`.

## How to Add a 4th Agent

1. **Document the role** in [AGENTS.md](AGENTS.md) under *Section 1: Team and Roles* (e.g., `codex` or `gemini-cli`).
2. **Add a startup prompt** in `scripts/agent-prompts/<new-agent>.md` instructing it to call `register_agent("<new-agent>", "<kind>")`, read `AGENTS.md`, claim tasks, and use `scripts/worktree.sh <new-agent> <slug>`.
3. **Wire its MCP client** to `http://127.0.0.1:8765/mcp` (Streamable HTTP) and point its instruction loader at `AGENTS.md`.
4. **Update dashboard/CLI selectors (optional)**: add `<option value="<new-agent>">` in [hub/static/index.html](hub/static/index.html) and [hub/static/app.js](hub/static/app.js), and add a runner branch in [orchestrator/cli.py](orchestrator/cli.py) if you want automated looping.

## Running Tests

```bash
.venv\Scripts\python.exe -m pytest -v
```

## Troubleshooting

- **Dashboard shows "Reconnecting…"**: ensure `./start.sh` is running on `http://127.0.0.1:8765/`. Check `GET http://127.0.0.1:8765/api/health`.
- **`claude mcp list` shows "Pending approval"**: run `claude` once interactively in the project folder and accept the `.mcp.json` prompt, or run `claude -p ... --mcp-config .mcp.json`.
- **Agent marked `offline`**: agents automatically transition to `offline` after 5 minutes (`AGENTHUB_OFFLINE_SECONDS=300`) without a `heartbeat` call. Any fresh `heartbeat` or `register_agent` revives them.
- **Worktree already exists**: clean up merged or stale worktrees with `bash scripts/worktree-clean.sh --merged` or `bash scripts/worktree-clean.sh <agent> <slug> --delete-branch`.
- **Kill switch stuck**: if the orchestrator exits immediately, check for `.agenthub/STOP` and run `python -m orchestrator.cli resume`.
