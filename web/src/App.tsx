import { useCallback, useEffect, useState } from "react";
import { TerminalPane } from "./TerminalPane";

interface Project {
  id: string;
  name: string;
  root_path: string;
  is_git: boolean;
}

interface AdapterInfo {
  name: string;
  display_name: string;
  available: boolean;
}

interface Session {
  id: string;
  project_id: string;
  adapter_type: string;
  isolation_mode: string;
  workdir: string;
  branch_name: string | null;
  status: string;
}

interface Approval {
  id: string;
  project_id: string;
  session_id: string | null;
  action_type: string;
  payload: Record<string, unknown>;
  status: string;
}

interface TaskItem {
  id: string;
  project_id: string;
  title: string;
  description: string;
  topology: string;
  isolation_mode: string;
  status: string;
  assigned_agent_id: string | null;
  critique_round: number;
  max_rounds: number;
  depends_on: string[];
}

interface BusMessage {
  id: string;
  project_id: string;
  task_id: string | null;
  from_agent: string;
  to_agent: string | null;
  kind: string;
  body: string;
  created_at: string;
}

interface LedgerSummary {
  totals: {
    turns: number;
    duration_ms: number;
    est_input_tokens: number;
    est_output_tokens: number;
    saved_tokens: number;
  };
  by_agent: Array<{
    agent_id: string;
    turns: number;
    est_input_tokens: number;
    est_output_tokens: number;
    saved_tokens: number;
  }>;
  retoken: {
    installed: boolean;
    mode: string;
  };
  adapters_quota: Array<{
    adapter: string;
    available: boolean;
    on_cooldown: boolean;
    cooldown_until: string | null;
  }>;
}

interface PortfolioEntry {
  project: Project;
  active_sessions: number;
  task_counts: Record<string, number>;
  usage: { turns: number; est_input_tokens: number; saved_tokens: number };
  memory_count: number;
}

interface MemoryEntry {
  id: string;
  scope: string;
  kind: string;
  title: string;
  body_compressed: string;
  created_at: string;
}

interface SkillEntry {
  id: string;
  slug: string;
  title: string;
  body_compressed: string;
  verified_count: number;
}

const KANBAN_COLUMNS = [
  "backlog",
  "ready",
  "in_progress",
  "critique",
  "waiting_approval",
  "done",
] as const;

function resolveToken(): string {
  const hash = window.location.hash;
  if (hash.includes("token=")) {
    const params = new URLSearchParams(hash.slice(1));
    const t = params.get("token");
    if (t) {
      sessionStorage.setItem("closecode_token", t);
      window.history.replaceState(null, "", window.location.pathname);
      return t;
    }
  }
  return sessionStorage.getItem("closecode_token") ?? "";
}

export function App() {
  const [token, setToken] = useState<string>(() => resolveToken());
  const [view, setView] = useState<"terminals" | "kanban" | "bus" | "ledger" | "portfolio" | "memory">("terminals");
  const [projects, setProjects] = useState<Project[]>([]);
  const [adapters, setAdapters] = useState<AdapterInfo[]>([]);
  const [sessions, setSessions] = useState<Session[]>([]);
  const [tasks, setTasks] = useState<TaskItem[]>([]);
  const [messages, setMessages] = useState<BusMessage[]>([]);
  const [ledger, setLedger] = useState<LedgerSummary | null>(null);
  const [portfolio, setPortfolio] = useState<PortfolioEntry[]>([]);
  const [memories, setMemories] = useState<MemoryEntry[]>([]);
  const [skills, setSkills] = useState<SkillEntry[]>([]);
  const [memQuery, setMemQuery] = useState<string>("");
  const [memTitle, setMemTitle] = useState<string>("");
  const [memBody, setMemBody] = useState<string>("");
  const [memScope, setMemScope] = useState<"project" | "global">("project");
  const [checkpointStatus, setCheckpointStatus] = useState<string>("");
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [selectedProjectId, setSelectedProjectId] = useState<string>("");
  const [newProjPath, setNewProjPath] = useState<string>("");
  const [newProjName, setNewProjName] = useState<string>("");
  const [spawnAdapter, setSpawnAdapter] = useState<string>("claude");
  const [spawnIsolation, setSpawnIsolation] = useState<string>("worktree");
  const [autoFallback, setAutoFallback] = useState<boolean>(true);
  const [optInput, setOptInput] = useState<string>("");
  const [optOutput, setOptOutput] = useState<string>("");
  const [taskTitle, setTaskTitle] = useState<string>("");
  const [taskTopo, setTaskTopo] = useState<string>("critique");
  const [taskDependsOn, setTaskDependsOn] = useState<string>("");
  const [busTo, setBusTo] = useState<string>("");
  const [busBody, setBusBody] = useState<string>("");
  const [heartbeatPreview, setHeartbeatPreview] = useState<string>("");
  const [diffText, setDiffText] = useState<string>("");
  const [errorMsg, setErrorMsg] = useState<string>("");

  const api = useCallback(
    async <T,>(path: string, init?: RequestInit): Promise<T> => {
      const resp = await fetch(path, {
        ...init,
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
          ...(init?.headers ?? {}),
        },
      });
      if (!resp.ok) {
        const body = await resp.text();
        throw new Error(body || `HTTP ${resp.status}`);
      }
      return (await resp.json()) as T;
    },
    [token]
  );

  const refresh = useCallback(async () => {
    if (!token) return;
    try {
      const projQ = selectedProjectId ? `?project_id=${encodeURIComponent(selectedProjectId)}` : "";
      const memQ = memQuery.trim() ? `?query=${encodeURIComponent(memQuery.trim())}` : "";
      const [p, a, s, ap, t, m, l, pf, mems, skls] = await Promise.all([
        api<Project[]>("/api/projects"),
        api<AdapterInfo[]>("/api/adapters"),
        api<Session[]>("/api/sessions"),
        api<Approval[]>("/api/approvals?status_filter=pending"),
        api<TaskItem[]>(`/api/tasks${projQ}`),
        api<BusMessage[]>(`/api/messages${projQ}`),
        api<LedgerSummary>(`/api/ledger/summary${projQ}`),
        api<PortfolioEntry[]>("/api/portfolio"),
        api<MemoryEntry[]>(`/api/memory${memQ}`),
        api<SkillEntry[]>(`/api/skills${memQ}`),
      ]);
      setProjects(p);
      setAdapters(a);
      setSessions(s);
      setApprovals(ap);
      setTasks(t);
      setMessages(m);
      setLedger(l);
      setPortfolio(pf);
      setMemories(mems);
      setSkills(skls);
      if (p.length > 0 && !selectedProjectId) {
        setSelectedProjectId(p[0].id);
      }
      setErrorMsg("");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    }
  }, [api, selectedProjectId, token]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!token) return;
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${window.location.host}/ws/events?token=${encodeURIComponent(token)}`);
    ws.onmessage = () => {
      void refresh();
    };
    return () => ws.close();
  }, [refresh, token]);

  async function handleAddProject() {
    if (!newProjPath.trim()) return;
    try {
      const created = await api<Project>("/api/projects", {
        method: "POST",
        body: JSON.stringify({
          name: newProjName.trim() || newProjPath.trim().split(/[\\/]/).pop() || "project",
          root_path: newProjPath.trim(),
          goals: [],
        }),
      });
      setNewProjPath("");
      setNewProjName("");
      setSelectedProjectId(created.id);
      await refresh();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleSpawn() {
    if (!selectedProjectId) return;
    try {
      await api("/api/sessions", {
        method: "POST",
        body: JSON.stringify({
          project_id: selectedProjectId,
          adapter: spawnAdapter,
          isolation_mode: spawnIsolation,
          auto_fallback: autoFallback,
        }),
      });
      await refresh();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleStop(sessionId: string) {
    await api(`/api/sessions/${sessionId}/stop`, {
      method: "POST",
      body: JSON.stringify({ cleanup_worktree: false }),
    });
    await refresh();
  }

  async function handleDiff(sessionId: string) {
    const res = await api<{ status: string; diff: string }>(`/api/sessions/${sessionId}/diff`);
    setDiffText(`${res.status || "(clean)"}\n\n${res.diff || ""}`);
  }

  async function handleDecide(approval: Approval, decision: "approved" | "denied") {
    await api(`/api/approvals/${approval.id}/decide`, {
      method: "POST",
      body: JSON.stringify({
        decision,
        send_pty_confirm: approval.action_type === "cli_prompt",
      }),
    });
    await refresh();
  }

  async function handleCreateTask() {
    if (!selectedProjectId || !taskTitle.trim()) return;
    await api("/api/tasks", {
      method: "POST",
      body: JSON.stringify({
        project_id: selectedProjectId,
        title: taskTitle.trim(),
        topology: taskTopo,
        depends_on: taskDependsOn ? [taskDependsOn] : [],
      }),
    });
    setTaskTitle("");
    setTaskDependsOn("");
    await refresh();
  }

  async function handleClaim(taskId: string) {
    await api(`/api/tasks/${taskId}/claim`, {
      method: "POST",
      body: JSON.stringify({ agent_id: spawnAdapter }),
    });
    await refresh();
  }

  async function handleRequestCritique(task: TaskItem) {
    const reviewer = task.assigned_agent_id === "claude" ? "codex" : "claude";
    await api(`/api/tasks/${task.id}/request-critique`, {
      method: "POST",
      body: JSON.stringify({
        from_agent: task.assigned_agent_id || spawnAdapter,
        reviewer_role: reviewer,
        summary: `Review requested for ${task.title}`,
      }),
    });
    await refresh();
  }

  async function handleCritiqueVerdict(task: TaskItem, verdict: "approve" | "request_changes") {
    await api(`/api/tasks/${task.id}/critique`, {
      method: "POST",
      body: JSON.stringify({
        reviewer_agent: spawnAdapter,
        verdict,
        comments: verdict === "approve" ? "Verified in Web ERP" : "Needs fixes before merge",
      }),
    });
    await refresh();
  }

  async function handleHeartbeat(taskId?: string) {
    if (!selectedProjectId) return;
    const activeForProj = sessions.find((s) => s.project_id === selectedProjectId && s.status !== "stopped");
    const res = await api<{ brief: string; injected: boolean }>("/api/heartbeats/trigger", {
      method: "POST",
      body: JSON.stringify({
        project_id: selectedProjectId,
        agent_role: spawnAdapter,
        task_id: taskId ?? null,
        session_id: activeForProj?.id ?? null,
      }),
    });
    setHeartbeatPreview(`[injected=${res.injected}]\n${res.brief}`);
  }

  async function handlePostBus() {
    if (!selectedProjectId || !busBody.trim()) return;
    await api("/api/messages", {
      method: "POST",
      body: JSON.stringify({
        project_id: selectedProjectId,
        from_agent: "human",
        to_agent: busTo.trim().replace(/^@/, "") || null,
        body: busBody.trim(),
        kind: "note",
      }),
    });
    setBusBody("");
    await refresh();
  }

  async function handleToggleCooldown(adapterName: string, currentlyCooling: boolean) {
    if (currentlyCooling) {
      await api("/api/quota/clear", { method: "POST", body: JSON.stringify({ adapter_type: adapterName }) });
    } else {
      await api("/api/quota/cooldown", { method: "POST", body: JSON.stringify({ adapter_type: adapterName, seconds: 300 }) });
    }
    await refresh();
  }

  async function handleCompressTest(kind: "prompt" | "log") {
    if (!optInput.trim()) return;
    const res = await api<{ compressed: string; saved_tokens: number }>("/api/optimizer/compress", {
      method: "POST",
      body: JSON.stringify({ text: optInput, kind }),
    });
    setOptOutput(`[saved ~${res.saved_tokens} tokens]\n${res.compressed}`);
  }

  async function handleSaveMemory() {
    if (!memTitle.trim() || !memBody.trim()) return;
    await api("/api/memory", {
      method: "POST",
      body: JSON.stringify({
        title: memTitle.trim(),
        body: memBody.trim(),
        scope: memScope,
        project_id: memScope === "project" ? selectedProjectId : null,
      }),
    });
    setMemTitle("");
    setMemBody("");
    await refresh();
  }

  async function handleDistillTask(taskId: string) {
    await api(`/api/tasks/${taskId}/distill`, { method: "POST", body: JSON.stringify({}) });
    await refresh();
  }

  async function handleSaveCheckpoint() {
    const res = await api<{ saved_at: string }>("/api/checkpoints/save", { method: "POST", body: JSON.stringify({}) });
    setCheckpointStatus(`Saved checkpoint at ${res.saved_at}`);
  }

  if (!token) {
    return (
      <div style={{ padding: 32, maxWidth: 460, margin: "80px auto" }}>
        <h2>CloseCode Local Auth</h2>
        <p style={{ color: "var(--muted)" }}>Paste the session token printed by `closecode web` or `runtime.json`.</p>
        <input
          style={{ width: "100%", marginBottom: 12 }}
          placeholder="Session bearer token"
          onChange={(e) => {
            sessionStorage.setItem("closecode_token", e.target.value);
            setToken(e.target.value);
          }}
        />
      </div>
    );
  }

  const activeSessions = sessions.filter((s) => s.status !== "stopped");

  return (
    <div className="layout">
      <header className="topbar">
        <div className="brand">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <rect x="3" y="3" width="8" height="8" rx="1.5" />
            <rect x="13" y="3" width="8" height="8" rx="1.5" />
            <rect x="3" y="13" width="8" height="8" rx="1.5" />
            <path d="M13 17h8M17 13v8" />
          </svg>
          <span>CloseCode ERP</span>
          <span className="badge">127.0.0.1 Local-Only</span>
        </div>

        <div className="tabs">
          <button className={`tab-btn ${view === "terminals" ? "active" : ""}`} onClick={() => setView("terminals")}>
            Terminals ({activeSessions.length})
          </button>
          <button className={`tab-btn ${view === "kanban" ? "active" : ""}`} onClick={() => setView("kanban")}>
            Kanban & DAG ({tasks.length})
          </button>
          <button className={`tab-btn ${view === "bus" ? "active" : ""}`} onClick={() => setView("bus")}>
            Critique Bus ({messages.length})
          </button>
          <button className={`tab-btn ${view === "ledger" ? "active" : ""}`} onClick={() => setView("ledger")}>
            Token Ledger ({ledger?.totals.saved_tokens ?? 0} saved)
          </button>
          <button className={`tab-btn ${view === "portfolio" ? "active" : ""}`} onClick={() => setView("portfolio")}>
            Portfolio ({portfolio.length})
          </button>
          <button className={`tab-btn ${view === "memory" ? "active" : ""}`} onClick={() => setView("memory")}>
            Memory & Skills ({memories.length + skills.length})
          </button>
        </div>

        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <span style={{ fontSize: 12, color: "var(--muted)" }}>
            Approvals: {approvals.length}
          </span>
          <button className="ghost" onClick={() => void refresh()}>Refresh</button>
        </div>
      </header>

      <aside className="sidebar">
        <div>
          <div className="section-hdr">Projects</div>
          <div className="card-list">
            {projects.map((p) => (
              <button
                key={p.id}
                className={`item-btn ${p.id === selectedProjectId ? "active" : ""}`}
                onClick={() => setSelectedProjectId(p.id)}
              >
                <div style={{ fontWeight: 600 }}>{p.name}</div>
                <div style={{ fontSize: 11, color: "var(--muted)" }}>{p.is_git ? "git" : "folder"} · {p.root_path}</div>
              </button>
            ))}
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 8 }}>
            <input placeholder="Local folder path" value={newProjPath} onChange={(e) => setNewProjPath(e.target.value)} />
            <input placeholder="Name (optional)" value={newProjName} onChange={(e) => setNewProjName(e.target.value)} />
            <button className="ghost" onClick={() => void handleAddProject()}>+ Add Project</button>
          </div>
        </div>

        <div>
          <div className="section-hdr">Detected CLI Adapters</div>
          <div className="card-list">
            {adapters.map((a) => (
              <div key={a.name} className="item-btn" style={{ cursor: "default" }}>
                <span className={`status-dot ${a.available ? "status-working" : "status-errored"}`} />
                <strong>{a.name}</strong> · {a.available ? "ready" : "missing"}
              </div>
            ))}
          </div>
        </div>

        {approvals.length > 0 && (
          <div>
            <div className="section-hdr">Pending Approvals</div>
            <div className="card-list">
              {approvals.map((ap) => (
                <div key={ap.id} className="item-btn" style={{ cursor: "default" }}>
                  <div style={{ fontWeight: 600 }}>{ap.action_type}</div>
                  <div style={{ fontSize: 11, color: "var(--muted)", margin: "4px 0" }}>
                    {JSON.stringify(ap.payload)}
                  </div>
                  <div style={{ display: "flex", gap: 6 }}>
                    <button className="primary" onClick={() => void handleDecide(ap, "approved")}>Approve</button>
                    <button className="danger" onClick={() => void handleDecide(ap, "denied")}>Deny</button>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </aside>

      <main className="main">
        {view === "terminals" && (
          <>
            <div className="toolbar">
              <select value={spawnAdapter} onChange={(e) => setSpawnAdapter(e.target.value)}>
                {adapters.map((a) => (
                  <option key={a.name} value={a.name}>
                    {a.name} ({a.available ? "ready" : "missing"})
                  </option>
                ))}
              </select>
              <select value={spawnIsolation} onChange={(e) => setSpawnIsolation(e.target.value)}>
                <option value="worktree">worktree (isolated branch)</option>
                <option value="shared">shared (same folder)</option>
              </select>
              <button className="primary" onClick={() => void handleSpawn()} disabled={!selectedProjectId}>
                Launch Agent Session
              </button>
              <label style={{ display: "flex", alignItems: "center", gap: 4, fontSize: 12, color: "var(--muted)" }}>
                <input type="checkbox" checked={autoFallback} onChange={(e) => setAutoFallback(e.target.checked)} />
                Auto-Fallback
              </label>
              <button className="ghost" onClick={() => void handleHeartbeat()} disabled={!selectedProjectId}>
                Send Heartbeat
              </button>
              {errorMsg && <span style={{ color: "#fca5a5", fontSize: 12 }}>{errorMsg}</span>}
            </div>

            <div className="terminals-grid">
              {activeSessions.map((sess) => {
                const projName = projects.find((p) => p.id === sess.project_id)?.name ?? sess.project_id;
                return (
                  <div key={sess.id} className="term-card">
                    <div className="term-hdr">
                      <div>
                        <span className={`status-dot status-${sess.status}`} />
                        <strong>{sess.adapter_type}</strong> · {projName} · {sess.isolation_mode}
                        {sess.branch_name ? ` (${sess.branch_name})` : ""}
                      </div>
                      <div style={{ display: "flex", gap: 6 }}>
                        <button className="ghost" onClick={() => void handleDiff(sess.id)}>Diff</button>
                        <button className="danger" onClick={() => void handleStop(sess.id)}>Stop</button>
                      </div>
                    </div>
                    <TerminalPane sessionId={sess.id} token={token} />
                  </div>
                );
              })}
              {activeSessions.length === 0 && (
                <div className="term-card" style={{ justifyContent: "center", alignItems: "center", color: "var(--muted)" }}>
                  Select or add a project, pick an adapter (`claude`, `codex`, `agy`), and click Launch Agent Session.
                </div>
              )}
            </div>

            {diffText && <div className="diff-box">{diffText}</div>}
          </>
        )}

        {view === "kanban" && (
          <>
            <div className="toolbar">
              <input
                style={{ flex: 1, minWidth: 220 }}
                placeholder="New task title..."
                value={taskTitle}
                onChange={(e) => setTaskTitle(e.target.value)}
              />
              <select value={taskTopo} onChange={(e) => setTaskTopo(e.target.value)}>
                <option value="critique">critique (peer loop)</option>
                <option value="solo">solo</option>
                <option value="parallel">parallel</option>
                <option value="lead">lead</option>
              </select>
              <select value={taskDependsOn} onChange={(e) => setTaskDependsOn(e.target.value)}>
                <option value="">No dependency</option>
                {tasks.map((t) => (
                  <option key={t.id} value={t.id}>After: {t.title}</option>
                ))}
              </select>
              <button className="primary" onClick={() => void handleCreateTask()} disabled={!selectedProjectId}>
                Add Task
              </button>
            </div>

            <div className="kanban-board">
              {KANBAN_COLUMNS.map((col) => {
                const colTasks = tasks.filter((t) => t.status === col);
                return (
                  <div key={col} className="kanban-col">
                    <div className="kanban-col-hdr">
                      <span>{col}</span>
                      <span>{colTasks.length}</span>
                    </div>
                    {colTasks.map((t) => (
                      <div key={t.id} className="task-card">
                        <div style={{ fontWeight: 600 }}>{t.title}</div>
                        <div style={{ color: "var(--muted)", fontSize: 11 }}>
                          {t.topology} · owner: {t.assigned_agent_id ?? "-"} · round {t.critique_round}/{t.max_rounds}
                        </div>
                        {t.depends_on.length > 0 && (
                          <div style={{ color: "var(--muted)", fontSize: 11 }}>deps: {t.depends_on.length}</div>
                        )}
                        <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                          {t.status === "ready" && (
                            <button className="ghost" onClick={() => void handleClaim(t.id)}>Claim ({spawnAdapter})</button>
                          )}
                          {t.status === "in_progress" && (
                            <button className="ghost" onClick={() => void handleRequestCritique(t)}>Req Critique</button>
                          )}
                          {t.status === "critique" && (
                            <>
                              <button className="primary" onClick={() => void handleCritiqueVerdict(t, "approve")}>Approve</button>
                              <button className="danger" onClick={() => void handleCritiqueVerdict(t, "request_changes")}>Fix</button>
                            </>
                          )}
                          {t.status === "done" && (
                            <button className="ghost" onClick={() => void handleDistillTask(t.id)}>Distill Skill</button>
                          )}
                          <button className="ghost" onClick={() => void handleHeartbeat(t.id)}>Wake</button>
                        </div>
                      </div>
                    ))}
                  </div>
                );
              })}
            </div>

            {heartbeatPreview && <div className="diff-box">{heartbeatPreview}</div>}
          </>
        )}

        {view === "bus" && (
          <>
            <div className="bus-feed">
              {messages.map((m) => (
                <div key={m.id} className="bus-msg">
                  <div style={{ fontSize: 11, color: "var(--muted)" }}>
                    [{m.kind}] <strong>{m.from_agent}</strong>
                    {m.to_agent ? ` -> @${m.to_agent}` : ""} · {m.created_at}
                  </div>
                  <div style={{ marginTop: 4 }}>{m.body}</div>
                </div>
              ))}
              {messages.length === 0 && (
                <div style={{ color: "var(--muted)" }}>No messages yet on this project's critique bus.</div>
              )}
            </div>
            <div className="toolbar">
              <input
                style={{ width: 160 }}
                placeholder="@to role (optional)"
                value={busTo}
                onChange={(e) => setBusTo(e.target.value)}
              />
              <input
                style={{ flex: 1 }}
                placeholder="Post critique, handoff note, or @mention..."
                value={busBody}
                onChange={(e) => setBusBody(e.target.value)}
              />
              <button className="primary" onClick={() => void handlePostBus()} disabled={!selectedProjectId}>
                Post Message
              </button>
            </div>
          </>
        )}

        {view === "ledger" && (
          <>
            <div className="kpi-grid">
              <div className="kpi-card">
                <div className="kpi-label">Total Turns</div>
                <div className="kpi-value">{ledger?.totals.turns ?? 0}</div>
              </div>
              <div className="kpi-card">
                <div className="kpi-label">Est. Input Tokens</div>
                <div className="kpi-value">{ledger?.totals.est_input_tokens ?? 0}</div>
              </div>
              <div className="kpi-card">
                <div className="kpi-label">Tokens Saved</div>
                <div className="kpi-value" style={{ color: "var(--good)" }}>{ledger?.totals.saved_tokens ?? 0}</div>
              </div>
              <div className="kpi-card">
                <div className="kpi-label">Optimizer Mode</div>
                <div className="kpi-value" style={{ fontSize: 15 }}>{ledger?.retoken.mode ?? "builtin_compactor"}</div>
              </div>
            </div>

            <div className="section-hdr" style={{ marginTop: 6 }}>CLI Quota & Fallback Status</div>
            <div className="kpi-grid">
              {(ledger?.adapters_quota ?? []).map((q) => (
                <div key={q.adapter} className="kpi-card">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <strong>{q.adapter}</strong>
                    <span className="badge">{q.on_cooldown ? "COOLDOWN" : q.available ? "READY" : "MISSING"}</span>
                  </div>
                  <div style={{ fontSize: 11, color: "var(--muted)", margin: "6px 0" }}>
                    {q.cooldown_until ? `until ${q.cooldown_until}` : "available for routing"}
                  </div>
                  <button className="ghost" onClick={() => void handleToggleCooldown(q.adapter, q.on_cooldown)}>
                    {q.on_cooldown ? "Clear Cooldown" : "Simulate Cooldown"}
                  </button>
                </div>
              ))}
            </div>

            <div className="section-hdr" style={{ marginTop: 6 }}>Caveman / ReToken Compactor Preview</div>
            <div className="toolbar">
              <input
                style={{ flex: 1 }}
                placeholder="Paste prompt or verbose build log to preview compression..."
                value={optInput}
                onChange={(e) => setOptInput(e.target.value)}
              />
              <button className="primary" onClick={() => void handleCompressTest("prompt")}>Compress Prompt</button>
              <button className="ghost" onClick={() => void handleCompressTest("log")}>Compact Log</button>
            </div>
            {optOutput && <div className="diff-box">{optOutput}</div>}
          </>
        )}

        {view === "portfolio" && (
          <>
            <div className="toolbar">
              <button className="primary" onClick={() => void handleSaveCheckpoint()}>Save Crash Checkpoint</button>
              {checkpointStatus && <span style={{ fontSize: 12, color: "var(--good)" }}>{checkpointStatus}</span>}
            </div>
            <div className="kpi-grid">
              {portfolio.map((entry) => (
                <div key={entry.project.id} className="kpi-card">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <strong>{entry.project.name}</strong>
                    <span className="badge">{entry.active_sessions} active</span>
                  </div>
                  <div style={{ fontSize: 11, color: "var(--muted)", margin: "6px 0" }}>
                    {entry.project.root_path}
                  </div>
                  <div style={{ fontSize: 12 }}>
                    Tasks: {JSON.stringify(entry.task_counts)}
                  </div>
                  <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 4 }}>
                    Turns: {entry.usage.turns} · Saved: {entry.usage.saved_tokens} · Memories: {entry.memory_count}
                  </div>
                </div>
              ))}
            </div>
          </>
        )}

        {view === "memory" && (
          <>
            <div className="toolbar">
              <input
                style={{ flex: 1 }}
                placeholder="Search FTS5 memory and distilled skills..."
                value={memQuery}
                onChange={(e) => setMemQuery(e.target.value)}
              />
              <button className="primary" onClick={() => void refresh()}>Search</button>
            </div>
            <div className="toolbar">
              <select value={memScope} onChange={(e) => setMemScope(e.target.value as "project" | "global")}>
                <option value="project">project</option>
                <option value="global">global</option>
              </select>
              <input style={{ width: 200 }} placeholder="Memory title..." value={memTitle} onChange={(e) => setMemTitle(e.target.value)} />
              <input style={{ flex: 1 }} placeholder="Decision, root cause, or convention..." value={memBody} onChange={(e) => setMemBody(e.target.value)} />
              <button className="ghost" onClick={() => void handleSaveMemory()}>Save Memory</button>
            </div>
            <div className="bus-feed">
              {skills.map((s) => (
                <div key={s.id} className="bus-msg">
                  <div style={{ fontSize: 11, color: "var(--accent)" }}>[SKILL v{s.verified_count}] {s.title} ({s.slug}.md)</div>
                  <div style={{ marginTop: 4 }}>{s.body_compressed}</div>
                </div>
              ))}
              {memories.map((m) => (
                <div key={m.id} className="bus-msg">
                  <div style={{ fontSize: 11, color: "var(--muted)" }}>[{m.scope}/{m.kind}] <strong>{m.title}</strong> · {m.created_at}</div>
                  <div style={{ marginTop: 4 }}>{m.body_compressed}</div>
                </div>
              ))}
            </div>
          </>
        )}
      </main>
    </div>
  );
}
