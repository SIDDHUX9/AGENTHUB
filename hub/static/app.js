/* AgentHub Dashboard — Vanilla JS + SSE live board */

const COLUMNS = [
  { key: "todo", label: "Todo" },
  { key: "in_progress", label: "In Progress" },
  { key: "review", label: "Review" },
  { key: "blocked", label: "Blocked" },
  { key: "done", label: "Done" },
];

const state = {
  agents: [],
  tasks: [],
  events: [],
  notes: [],
  locks: [],
  selectedTaskId: null,
  noteQuery: "",
};

const els = {
  sseIndicator: document.getElementById("sse-indicator"),
  sseLabel: document.getElementById("sse-label"),
  taskSummary: document.getElementById("task-summary"),
  agentsRow: document.getElementById("agents-row"),
  kanbanBoard: document.getElementById("kanban-board"),
  activityFeed: document.getElementById("activity-feed"),
  knowledgeList: document.getElementById("knowledge-list"),
  noteSearch: document.getElementById("note-search"),
  newTaskBtn: document.getElementById("new-task-btn"),
  newTaskModal: document.getElementById("new-task-modal"),
  closeModalBtn: document.getElementById("close-modal-btn"),
  cancelModalBtn: document.getElementById("cancel-modal-btn"),
  newTaskForm: document.getElementById("new-task-form"),
  taskTitleInput: document.getElementById("task-title-input"),
  taskDescInput: document.getElementById("task-desc-input"),
  taskAgentInput: document.getElementById("task-agent-input"),
  taskPriorityInput: document.getElementById("task-priority-input"),
  drawerBackdrop: document.getElementById("drawer-backdrop"),
  closeDrawerBtn: document.getElementById("close-drawer-btn"),
  drawerTaskId: document.getElementById("drawer-task-id"),
  drawerTitle: document.getElementById("drawer-title"),
  drawerBody: document.getElementById("drawer-body"),
  toast: document.getElementById("toast"),
};

function escapeHtml(value) {
  const div = document.createElement("div");
  div.textContent = value == null ? "" : String(value);
  return div.innerHTML;
}

function relativeTime(isoStr) {
  if (!isoStr) return "never";
  const ts = Date.parse(isoStr);
  if (Number.isNaN(ts)) return isoStr;
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 60) return `${diffSec}s ago`;
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  return `${hrs}h ago`;
}

function showToast(msg) {
  els.toast.textContent = msg;
  els.toast.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => els.toast.classList.add("hidden"), 2800);
}

function setConnectionState(mode, label) {
  els.sseIndicator.className = `conn-pill conn-${mode}`;
  els.sseLabel.textContent = label;
}

function renderAgents() {
  if (!state.agents.length) {
    els.agentsRow.innerHTML =
      '<div class="empty-state">No agents registered yet. Waiting for claude, nemotron, or antigravity…</div>';
    return;
  }

  els.agentsRow.innerHTML = state.agents
    .map((agent) => {
      const dotClass = `dot-${agent.status || "idle"}`;
      const taskTitle = agent.current_task_title
        ? `#${agent.current_task_id}: ${escapeHtml(agent.current_task_title)}`
        : "No active task";
      return `
        <div class="agent-card" data-agent-drop="${escapeHtml(agent.name)}">
          <div class="agent-top">
            <div class="agent-identity">
              <span class="status-dot ${dotClass}" title="${escapeHtml(agent.status)}"></span>
              <span>${escapeHtml(agent.name)}</span>
            </div>
            <span class="agent-kind">${escapeHtml(agent.kind)}</span>
          </div>
          <div class="agent-task" title="${taskTitle}">${taskTitle}</div>
          <div class="agent-activity" title="${escapeHtml(agent.activity || "")}">
            ${escapeHtml(agent.activity || "Idle")}
          </div>
          <div class="agent-meta">
            <span>Status: ${escapeHtml(agent.status)}</span>
            <span class="last-seen" data-ts="${escapeHtml(agent.last_heartbeat)}">
              last seen ${relativeTime(agent.last_heartbeat)}
            </span>
          </div>
        </div>
      `;
    })
    .join("");

  // Enable drag-and-drop onto agent cards for reassignment
  els.agentsRow.querySelectorAll("[data-agent-drop]").forEach((card) => {
    card.addEventListener("dragover", (e) => {
      e.preventDefault();
      card.classList.add("drag-over");
    });
    card.addEventListener("dragleave", () => card.classList.remove("drag-over"));
    card.addEventListener("drop", async (e) => {
      e.preventDefault();
      card.classList.remove("drag-over");
      const taskId = Number(e.dataTransfer.getData("text/plain"));
      const agentName = card.getAttribute("data-agent-drop");
      if (!taskId || !agentName) return;
      await patchTask(taskId, { assignee: agentName });
      showToast(`Assigned #${taskId} to ${agentName}`);
    });
  });
}

function renderBoard() {
  els.taskSummary.textContent = `${state.tasks.length} task${state.tasks.length === 1 ? "" : "s"}`;

  els.kanbanBoard.innerHTML = COLUMNS.map((col) => {
    const colTasks = state.tasks.filter((t) => t.status === col.key);
    const cardsHtml = colTasks.length
      ? colTasks
          .map((t) => {
            const pClass = `p${Math.min(5, Math.max(1, Number(t.priority) || 3))}`;
            const assigneeBadge = t.assignee
              ? `<span class="badge badge-assignee">@${escapeHtml(t.assignee)}</span>`
              : "";
            const suggestedBadge = t.suggested_agent
              ? `<span class="badge badge-suggested">for ${escapeHtml(t.suggested_agent)}</span>`
              : "";
            const branchBadge = t.branch
              ? `<span class="badge badge-branch" title="${escapeHtml(t.branch)}">${escapeHtml(t.branch)}</span>`
              : "";
            return `
              <article class="task-card" draggable="true" data-task-id="${t.id}">
                <div class="task-card-top">
                  <span class="mono-id">#${t.id}</span>
                  <span class="priority-badge ${pClass}">P${t.priority}</span>
                </div>
                <p class="task-title">${escapeHtml(t.title)}</p>
                <div class="task-badges">
                  ${assigneeBadge}
                  ${suggestedBadge}
                  ${branchBadge}
                </div>
              </article>
            `;
          })
          .join("")
      : '<div class="empty-state">No tasks</div>';

    return `
      <div class="kanban-col" data-col-status="${col.key}">
        <div class="col-header">
          <span class="col-title">${col.label}</span>
          <span class="col-count">${colTasks.length}</span>
        </div>
        <div class="col-cards">${cardsHtml}</div>
      </div>
    `;
  }).join("");

  els.kanbanBoard.querySelectorAll(".task-card").forEach((card) => {
    const taskId = Number(card.getAttribute("data-task-id"));
    card.addEventListener("dragstart", (e) => {
      card.classList.add("dragging");
      e.dataTransfer.setData("text/plain", String(taskId));
    });
    card.addEventListener("dragend", () => card.classList.remove("dragging"));
    card.addEventListener("click", () => openTaskDrawer(taskId));
  });

  els.kanbanBoard.querySelectorAll(".kanban-col").forEach((colEl) => {
    colEl.addEventListener("dragover", (e) => {
      e.preventDefault();
      colEl.classList.add("drag-over");
    });
    colEl.addEventListener("dragleave", () => colEl.classList.remove("drag-over"));
    colEl.addEventListener("drop", async (e) => {
      e.preventDefault();
      colEl.classList.remove("drag-over");
      const taskId = Number(e.dataTransfer.getData("text/plain"));
      const nextStatus = colEl.getAttribute("data-col-status");
      if (!taskId || !nextStatus) return;
      const current = state.tasks.find((t) => t.id === taskId);
      if (current && current.status === nextStatus) return;
      await patchTask(taskId, { status: nextStatus });
      showToast(`Moved #${taskId} → ${nextStatus}`);
    });
  });
}

function renderActivityFeed() {
  if (!state.events.length) {
    els.activityFeed.innerHTML = '<div class="empty-state">No activity events yet.</div>';
    return;
  }

  els.activityFeed.innerHTML = state.events
    .map((ev) => {
      const taskLabel = ev.task_title ? `#${ev.task_id} · ${escapeHtml(ev.task_title)}` : `#${ev.task_id}`;
      return `
        <div class="feed-item">
          <div class="feed-top">
            <span class="feed-agent">${escapeHtml(ev.agent)} · ${escapeHtml(ev.event_type)}</span>
            <span class="last-seen" data-ts="${escapeHtml(ev.ts)}">${relativeTime(ev.ts)}</span>
          </div>
          <div class="feed-msg">${escapeHtml(ev.message)}</div>
          <div class="feed-task">${taskLabel}</div>
        </div>
      `;
    })
    .join("");
}

function renderNotes(notes) {
  if (!notes.length) {
    els.knowledgeList.innerHTML = '<div class="empty-state">No matching notes found.</div>';
    return;
  }

  els.knowledgeList.innerHTML = notes
    .map((n) => `
      <div class="note-item">
        <div class="note-top">
          <span class="note-author">${escapeHtml(n.author)}</span>
          <span class="last-seen" data-ts="${escapeHtml(n.created_at)}">${relativeTime(n.created_at)}</span>
        </div>
        <div class="note-topic">${escapeHtml(n.topic)}</div>
        <div class="note-content">${escapeHtml(n.content)}</div>
        ${n.tags ? `<div class="note-tags"># ${escapeHtml(n.tags)}</div>` : ""}
      </div>
    `)
    .join("");
}

function renderAll() {
  renderAgents();
  renderBoard();
  renderActivityFeed();
  if (!state.noteQuery) {
    renderNotes(state.notes);
  }
}

async function fetchState() {
  const resp = await fetch("/api/state");
  if (!resp.ok) throw new Error("Failed to fetch state");
  const data = await resp.json();
  state.agents = data.agents || [];
  state.tasks = data.tasks || [];
  state.events = data.events || [];
  state.notes = data.notes || [];
  state.locks = data.locks || [];
  renderAll();
  if (state.noteQuery) {
    await searchNotes(state.noteQuery);
  }
  if (state.selectedTaskId !== null) {
    await loadTaskDrawer(state.selectedTaskId, false);
  }
}

async function searchNotes(query) {
  state.noteQuery = query.trim();
  const url = `/api/notes?q=${encodeURIComponent(state.noteQuery)}&limit=30`;
  const resp = await fetch(url);
  if (!resp.ok) return;
  const rows = await resp.json();
  renderNotes(rows);
}

async function patchTask(taskId, patch) {
  const resp = await fetch(`/api/tasks/${taskId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: "Update failed" }));
    showToast(err.detail || "Failed to update task");
    return;
  }
  await fetchState();
}

async function openTaskDrawer(taskId) {
  state.selectedTaskId = taskId;
  els.drawerBackdrop.classList.remove("hidden");
  await loadTaskDrawer(taskId, true);
}

async function loadTaskDrawer(taskId, showLoading) {
  if (showLoading) {
    els.drawerBody.innerHTML = '<div class="empty-state">Loading task details…</div>';
  }
  const resp = await fetch(`/api/tasks/${taskId}`);
  if (!resp.ok) {
    els.drawerBody.innerHTML = '<div class="empty-state">Task not found.</div>';
    return;
  }
  const task = await resp.json();
  els.drawerTaskId.textContent = `#${task.id} · ${task.status}`;
  els.drawerTitle.textContent = task.title;

  const eventsHtml = (task.events || [])
    .slice()
    .reverse()
    .map(
      (ev) => `
      <div class="feed-item">
        <div class="feed-top">
          <span class="feed-agent">${escapeHtml(ev.agent)} · ${escapeHtml(ev.event_type)}</span>
          <span>${relativeTime(ev.ts)}</span>
        </div>
        <div class="feed-msg">${escapeHtml(ev.message)}</div>
      </div>
    `
    )
    .join("");

  const notesHtml = (task.related_notes || []).length
    ? task.related_notes
        .map(
          (n) => `
        <div class="note-item">
          <div class="note-top">
            <span class="note-author">${escapeHtml(n.author)}</span>
            <span>${relativeTime(n.created_at)}</span>
          </div>
          <div class="note-topic">${escapeHtml(n.topic)}</div>
          <div class="note-content">${escapeHtml(n.content)}</div>
        </div>
      `
        )
        .join("")
    : '<div class="empty-state">No related notes yet.</div>';

  els.drawerBody.innerHTML = `
    <div class="drawer-section">
      <h4>Controls</h4>
      <div class="field-row">
        <label class="field">
          <span>Assignee</span>
          <select id="drawer-assignee" class="input">
            <option value="">Unassigned</option>
            <option value="claude" ${task.assignee === "claude" ? "selected" : ""}>claude</option>
            <option value="nemotron" ${task.assignee === "nemotron" ? "selected" : ""}>nemotron</option>
            <option value="antigravity" ${task.assignee === "antigravity" ? "selected" : ""}>antigravity</option>
          </select>
        </label>
        <label class="field">
          <span>Priority</span>
          <select id="drawer-priority" class="input">
            ${[1, 2, 3, 4, 5]
              .map(
                (p) =>
                  `<option value="${p}" ${Number(task.priority) === p ? "selected" : ""}>P${p}</option>`
              )
              .join("")}
          </select>
        </label>
      </div>
      <div style="margin-top:8px;font-size:12px;color:var(--text-muted);">
        Suggested: <strong>${escapeHtml(task.suggested_agent || "any")}</strong>
        ${task.branch ? ` · Branch: <code>${escapeHtml(task.branch)}</code>` : ""}
      </div>
    </div>

    <div class="drawer-section">
      <h4>Description</h4>
      <div class="drawer-desc">${escapeHtml(task.description || "No description provided.")}</div>
    </div>

    <div class="drawer-section">
      <h4>Event History</h4>
      <div class="feed-list">${eventsHtml || '<div class="empty-state">No events.</div>'}</div>
    </div>

    <div class="drawer-section">
      <h4>Related Notes</h4>
      <div class="notes-list">${notesHtml}</div>
    </div>
  `;

  document.getElementById("drawer-assignee").addEventListener("change", (e) => {
    patchTask(task.id, { assignee: e.target.value });
  });
  document.getElementById("drawer-priority").addEventListener("change", (e) => {
    patchTask(task.id, { priority: Number(e.target.value) });
  });
}

function connectSSE() {
  setConnectionState("connecting", "Connecting…");
  const es = new EventSource("/api/stream");

  es.addEventListener("snapshot", (ev) => {
    setConnectionState("live", "Live");
    const msg = JSON.parse(ev.data);
    if (msg.data) {
      state.agents = msg.data.agents || [];
      state.tasks = msg.data.tasks || [];
      state.events = msg.data.events || [];
      state.notes = msg.data.notes || [];
      state.locks = msg.data.locks || [];
      renderAll();
    }
  });

  es.addEventListener("update", async () => {
    setConnectionState("live", "Live");
    try {
      await fetchState();
    } catch {
      // ignore transient error
    }
  });

  es.onerror = () => {
    setConnectionState("offline", "Reconnecting…");
  };
}

// Sidebar tabs
document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.remove("active");
      b.setAttribute("aria-selected", "false");
    });
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    btn.setAttribute("aria-selected", "true");
    const target = btn.getAttribute("data-tab");
    document.getElementById(`tab-${target}`).classList.add("active");
  });
});

// Modal handlers
function openModal() {
  els.newTaskModal.classList.remove("hidden");
  els.taskTitleInput.focus();
}

function closeModal() {
  els.newTaskModal.classList.add("hidden");
  els.newTaskForm.reset();
}

els.newTaskBtn.addEventListener("click", openModal);
els.closeModalBtn.addEventListener("click", closeModal);
els.cancelModalBtn.addEventListener("click", closeModal);
els.newTaskModal.addEventListener("click", (e) => {
  if (e.target === els.newTaskModal) closeModal();
});

els.newTaskForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = {
    title: els.taskTitleInput.value.trim(),
    description: els.taskDescInput.value.trim(),
    suggested_agent: els.taskAgentInput.value || null,
    priority: Number(els.taskPriorityInput.value) || 3,
    created_by: "human",
  };
  if (!payload.title) return;
  const resp = await fetch("/api/tasks", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!resp.ok) {
    showToast("Failed to create task");
    return;
  }
  closeModal();
  showToast(`Created task: ${payload.title}`);
  await fetchState();
});

// Drawer close
function closeDrawer() {
  state.selectedTaskId = null;
  els.drawerBackdrop.classList.add("hidden");
}
els.closeDrawerBtn.addEventListener("click", closeDrawer);
els.drawerBackdrop.addEventListener("click", (e) => {
  if (e.target === els.drawerBackdrop) closeDrawer();
});

// Knowledge search
let searchTimer = null;
els.noteSearch.addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => searchNotes(els.noteSearch.value), 180);
});

// Live 1s relative-time ticker
setInterval(() => {
  document.querySelectorAll(".last-seen[data-ts]").forEach((el) => {
    const ts = el.getAttribute("data-ts");
    const prefix = el.closest(".agent-meta") ? "last seen " : "";
    el.textContent = prefix + relativeTime(ts);
  });
}, 1000);

// Boot
connectSSE();
