import { useState } from "react";
import {
  api,
  describeApiBase,
  getApiBase,
  getUserId,
  resetApiBase,
  setApiBase,
  setUserId,
} from "../api/client";
import { ErrorBanner, Field, SectionCard, Spinner, Tag } from "../components/ui";
import { IconCheck, IconLink, IconRefresh, IconX } from "../components/icons";
import { useAsync } from "../lib/hooks";
import { cn } from "../lib/cn";

export default function Settings() {
  const [base, setBase] = useState(getApiBase());
  const [user, setUser] = useState(getUserId());
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reconciling, setReconciling] = useState(false);
  const [reconcileResult, setReconcileResult] = useState<string | null>(null);
  const [healthNonce, setHealthNonce] = useState(0);

  const health = useAsync(() => api.health(), [base, user, healthNonce]);

  const save = () => {
    setSaving(true);
    setError(null);
    setApiBase(base);
    setUserId(user);
    setBase(getApiBase());
    setSaving(false);
    setSaved(true);
    setHealthNonce((n) => n + 1);
    setTimeout(() => setSaved(false), 1500);
  };

  const useSameOrigin = () => {
    resetApiBase();
    setBase("");
    setSaved(true);
    setHealthNonce((n) => n + 1);
    setTimeout(() => setSaved(false), 1500);
  };

  const reconcile = async () => {
    setReconciling(true);
    setError(null);
    setReconcileResult(null);
    try {
      const res = await api.reconcile();
      setReconcileResult(JSON.stringify(res));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setReconciling(false);
    }
  };

  return (
    <div className="grid max-w-4xl gap-4 lg:grid-cols-2">
      <SectionCard title="Backend connection" subtitle="Where the dashboard reads and writes">
        <div className="space-y-4">
          <Field
            label="API base URL"
            hint="Leave empty to call this same origin — in development Vite proxies /api to the FastAPI backend, which avoids CORS. Set an explicit URL (e.g. http://127.0.0.1:8000) when the dashboard is served from elsewhere."
          >
            <input
              className="field font-mono text-xs"
              value={base}
              onChange={(e) => setBase(e.target.value)}
              placeholder="(empty = same origin, proxied)"
            />
          </Field>
          <Field
            label="Workspace (X-User-Id)"
            hint="Memories are isolated per user id. Switch to see a different workspace."
          >
            <input className="field" value={user} onChange={(e) => setUser(e.target.value)} />
          </Field>
          <div className="flex flex-wrap items-center gap-3">
            <button className="btn-primary" onClick={save} disabled={saving}>
              {saving ? <Spinner className="h-3.5 w-3.5" /> : <IconCheck size={14} />}
              Save
            </button>
            {base !== "" && (
              <button className="btn-ghost text-xs" onClick={useSameOrigin}>
                Use same origin (proxied)
              </button>
            )}
            {saved && (
              <span className="flex items-center gap-1 text-xs text-emerald-600 dark:text-emerald-400">
                <IconCheck size={12} /> saved
              </span>
            )}
            <a
              className="btn-ghost text-xs"
              href={`${getApiBase()}/docs`}
              target="_blank"
              rel="noreferrer"
            >
              <IconLink size={13} /> API docs
            </a>
          </div>
          <p className="text-2xs text-faint">Currently targeting: {describeApiBase()}</p>
          {error && <ErrorBanner message={error} />}
        </div>
      </SectionCard>

      <SectionCard
        title="Service health"
        subtitle="GET /api/health"
        actions={
          <button className="btn-ghost text-xs" onClick={health.reload}>
            <IconRefresh size={13} /> Check
          </button>
        }
      >
        {health.loading ? (
          <div className="flex items-center gap-2 py-6 text-sm text-muted">
            <Spinner /> contacting {base}…
          </div>
        ) : health.error ? (
          <div className="space-y-3">
            <ErrorBanner message={health.error} onRetry={health.reload} />
            <ol className="space-y-1.5 text-xs text-muted">
              <li>
                1. Start the backend:{" "}
                <code className="rounded bg-raised px-1.5 py-0.5 font-mono text-2xs">
                  cd backend && myenv\Scripts\activate && uvicorn app.main:app --port 8000
                </code>
              </li>
              <li>
                2. Confirm CORS allows this origin (backend <code className="font-mono text-2xs">MM_CORS_ORIGINS</code>
                ).
              </li>
              <li>3. Re-check above.</li>
            </ol>
          </div>
        ) : (
          <div className="space-y-3">
            <div className="flex items-center gap-2">
              <span
                className={cn(
                  "h-2 w-2 rounded-full",
                  health.data!.status === "ok" ? "bg-emerald-500" : "bg-amber-500",
                )}
              />
              <span className="text-sm font-medium capitalize">{health.data!.status}</span>
              <Tag className="font-mono">v{health.data!.version}</Tag>
              <Tag>{health.data!.environment}</Tag>
            </div>
            <ul className="divide-y divide-line rounded-md border border-line">
              {Object.entries(health.data!.checks).map(([name, check]) => (
                <li key={name} className="flex items-start gap-2.5 px-3 py-2">
                  <span
                    className={cn(
                      "mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full",
                      check.ok
                        ? "bg-emerald-100 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300"
                        : "bg-rose-100 text-rose-700 dark:bg-rose-500/15 dark:text-rose-300",
                    )}
                  >
                    {check.ok ? <IconCheck size={10} /> : <IconX size={10} />}
                  </span>
                  <div className="min-w-0">
                    <div className="text-xs font-medium capitalize">{name.replace(/_/g, " ")}</div>
                    {check.detail && (
                      <div className="break-words font-mono text-2xs text-muted">
                        {check.detail}
                      </div>
                    )}
                  </div>
                </li>
              ))}
            </ul>
            <div className="grid grid-cols-2 gap-2 text-2xs">
              <Info k="llm provider" v={health.data!.llm_provider} />
              <Info k="embeddings" v={health.data!.embedding_provider} />
            </div>
          </div>
        )}
      </SectionCard>

      <SectionCard
        title="Maintenance"
        subtitle="Repair secondary indexes after a partial failure"
      >
        <p className="text-xs leading-relaxed text-muted">
          MemoryMesh keeps three stores in sync: the metadata database, the vector index and the
          memory graph. If a process died mid-write, reconciliation re-embeds memories missing from
          the vector store and prunes graph edges that point at deleted memories.
        </p>
        <div className="mt-3 flex items-center gap-3">
          <button className="btn-ghost text-sm" onClick={reconcile} disabled={reconciling}>
            {reconciling ? <Spinner className="h-3.5 w-3.5" /> : <IconRefresh size={13} />}
            Run reconciliation
          </button>
          {reconcileResult && (
            <code className="rounded bg-raised px-2 py-1 font-mono text-2xs text-muted">
              {reconcileResult}
            </code>
          )}
        </div>
      </SectionCard>

      <SectionCard title="About this console" subtitle="React + Vite + TypeScript + Tailwind">
        <ul className="space-y-2 text-xs text-muted">
          <li>
            Every number, chart and list on this dashboard comes from the backend APIs — nothing is
            hardcoded or simulated.
          </li>
          <li>
            Endpoints used: <code className="font-mono text-2xs">/api/memories</code>,{" "}
            <code className="font-mono text-2xs">/api/memories/search</code>,{" "}
            <code className="font-mono text-2xs">/api/conflicts</code>,{" "}
            <code className="font-mono text-2xs">/api/graph</code>,{" "}
            <code className="font-mono text-2xs">/api/analytics</code>,{" "}
            <code className="font-mono text-2xs">/api/health</code>.
          </li>
          <li>
            Requests carry <code className="font-mono text-2xs">X-User-Id</code> so each workspace
            only ever sees its own memories.
          </li>
        </ul>
      </SectionCard>
    </div>
  );
}

function Info({ k, v }: { k: string; v: string }) {
  return (
    <div className="rounded-md border border-line bg-raised px-2.5 py-1.5">
      <div className="label">{k}</div>
      <div className="mt-0.5 truncate font-mono text-ink">{v}</div>
    </div>
  );
}
