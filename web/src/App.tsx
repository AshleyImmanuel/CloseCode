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
  const [projects, setProjects] = useState<Project[]>([]);
  const [adapters, setAdapters] = useState<AdapterInfo[]>([]);
  const [sessions, setSessions] = useState<Session[]>([]);
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [selectedProjectId, setSelectedProjectId] = useState<string>("");
  const [newProjPath, setNewProjPath] = useState<string>("");
  const [newProjName, setNewProjName] = useState<string>("");
  const [spawnAdapter, setSpawnAdapter] = useState<string>("claude");
  const [spawnIsolation, setSpawnIsolation] = useState<string>("worktree");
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
      const [p, a, s, ap] = await Promise.all([
        api<Project[]>("/api/projects"),
        api<AdapterInfo[]>("/api/adapters"),
        api<Session[]>("/api/sessions"),
        api<Approval[]>("/api/approvals?status_filter=pending"),
      ]);
      setProjects(p);
      setAdapters(a);
      setSessions(s);
      setApprovals(ap);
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
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <span style={{ fontSize: 12, color: "var(--muted)" }}>
            Active: {activeSessions.length} | Pending Approvals: {approvals.length}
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
      </main>
    </div>
  );
}
