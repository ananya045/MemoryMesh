import { useCallback, useState } from "react";
import { Link } from "react-router-dom";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api } from "../api/client";
import { useAsync } from "../lib/hooks";
import { relativeTime } from "../lib/format";
import {
  DecisionPill,
  EmptyState,
  ErrorBanner,
  LoadingRow,
  SectionCard,
  Stat,
  StatusPill,
} from "../components/ui";
import { IconAlert, IconPlus, IconRefresh } from "../components/icons";

const DECISION_COLORS: Record<string, string> = {
  REPLACE: "#8b5cf6",
  MODIFY: "#0ea5e9",
  COEXIST: "#14b8a6",
  REJECT: "#f43f5e",
  PENDING_REVIEW: "#f59e0b",
  unknown: "#94a3b8",
};

const STATUS_COLORS: Record<string, string> = {
  active: "#10b981",
  historical: "#0ea5e9",
  superseded: "#6366f1",
  pending_review: "#f59e0b",
  rejected: "#f43f5e",
  deleted: "#94a3b8",
};

function tooltipStyle() {
  return {
    contentStyle: {
      background: "var(--c-surface)",
      border: "1px solid var(--c-line)",
      borderRadius: 8,
      fontSize: 12,
      color: "var(--c-ink)",
    },
    labelStyle: { color: "var(--c-muted)" },
    itemStyle: { color: "var(--c-ink)" },
  };
}

export default function Overview() {
  const [nonce, setNonce] = useState(0);
  const reload = useCallback(() => setNonce((n) => n + 1), []);

  const analytics = useAsync(() => api.analytics(), [nonce]);
  const conflicts = useAsync(() => api.listConflicts({ status: "open", page_size: 6 }), [nonce]);
  const memories = useAsync(
    () => api.listMemories({ include_historical: false, page_size: 6 }),
    [nonce],
  );
  const health = useAsync(() => api.health(), [nonce]);

  if (analytics.loading && !analytics.data) return <LoadingRow text="Loading analytics…" />;
  if (analytics.error) return <ErrorBanner message={analytics.error} onRetry={reload} />;

  const a = analytics.data!;
  const statusData = Object.entries(a.by_status ?? {}).map(([name, value]) => ({
    name,
    value,
  }));
  const decisionData = Object.entries(a.by_decision ?? {}).map(([name, value]) => ({
    name,
    value,
  }));
  const categoryData = Object.entries(a.by_category ?? {})
    .map(([name, value]) => ({ name, value }))
    .sort((x, y) => y.value - x.value)
    .slice(0, 8);
  const timelineData = (a.timeline ?? []).map((t) => ({
    date: t.date?.slice(5) ?? "",
    count: t.count,
  }));

  const openConflicts = conflicts.data?.items ?? [];
  const recent = memories.data?.items ?? [];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
          <span className="rounded border border-line bg-surface px-2 py-1">
            vector: <span className="font-mono text-ink">{a.vector_backend ?? "—"}</span>
          </span>
          <span className="rounded border border-line bg-surface px-2 py-1">
            graph: <span className="font-mono text-ink">{a.graph_backend ?? "—"}</span>
          </span>
          <span className="rounded border border-line bg-surface px-2 py-1">
            llm: <span className="font-mono text-ink">{a.llm_provider ?? "—"}</span>
          </span>
          <span className="rounded border border-line bg-surface px-2 py-1">
            embeddings: <span className="font-mono text-ink">{a.embedding_provider ?? "—"}</span>
          </span>
        </div>
        <button className="btn-ghost text-xs" onClick={reload}>
          <IconRefresh size={13} /> Refresh
        </button>
      </div>

      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <Stat label="Total memories" value={a.total_memories} hint={`${a.entities} entities`} />
        <Stat label="Active" value={a.active_memories} tone="good" />
        <Stat label="Historical" value={a.historical_memories} hint={`${a.revisions} revisions`} />
        <Stat label="Conflicts detected" value={a.total_conflicts} />
        <Stat
          label="Pending review"
          value={a.open_conflicts}
          tone={a.open_conflicts > 0 ? "warn" : "default"}
          hint={
            a.open_conflicts > 0 ? (
              <Link to="/conflicts" className="text-accent hover:underline">
                Review now
              </Link>
            ) : (
              "queue clear"
            )
          }
        />
        <Stat label="Rejected claims" value={a.rejected_claims} tone="bad" />
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <SectionCard
          title="Memory status"
          subtitle="Distribution across the memory lifecycle"
          className="lg:col-span-1"
        >
          {statusData.length === 0 ? (
            <EmptyState title="No memories yet" hint="Add a memory to populate the dashboard." />
          ) : (
            <div className="h-56">
              <ResponsiveContainer width="100%" height="100%">
                <PieChart>
                  <Pie
                    data={statusData}
                    dataKey="value"
                    nameKey="name"
                    innerRadius={48}
                    outerRadius={78}
                    paddingAngle={2}
                    stroke="var(--c-surface)"
                    strokeWidth={2}
                  >
                    {statusData.map((s) => (
                      <Cell key={s.name} fill={STATUS_COLORS[s.name] ?? "#94a3b8"} />
                    ))}
                  </Pie>
                  <Tooltip {...tooltipStyle()} />
                  <Legend
                    verticalAlign="bottom"
                    iconType="circle"
                    iconSize={8}
                    wrapperStyle={{ fontSize: 11, color: "var(--c-muted)" }}
                  />
                </PieChart>
              </ResponsiveContainer>
            </div>
          )}
        </SectionCard>

        <SectionCard
          title="Resolution decisions"
          subtitle="How conflicts were decided"
          className="lg:col-span-2"
        >
          {decisionData.length === 0 ? (
            <EmptyState
              title="No conflicts recorded"
              hint="Decisions appear once competing memories are submitted."
            />
          ) : (
            <div className="h-56">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={decisionData} margin={{ top: 6, right: 8, left: -18, bottom: 0 }}>
                  <CartesianGrid stroke="var(--c-line)" vertical={false} />
                  <XAxis
                    dataKey="name"
                    tick={{ fontSize: 11, fill: "var(--c-muted)" }}
                    stroke="var(--c-line-strong)"
                  />
                  <YAxis
                    allowDecimals={false}
                    tick={{ fontSize: 11, fill: "var(--c-muted)" }}
                    stroke="var(--c-line-strong)"
                  />
                  <Tooltip {...tooltipStyle()} cursor={{ fill: "var(--c-raised)" }} />
                  <Bar dataKey="value" radius={[4, 4, 0, 0]}>
                    {decisionData.map((d) => (
                      <Cell key={d.name} fill={DECISION_COLORS[d.name] ?? "#64748b"} />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </SectionCard>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <SectionCard
          title="Ingestion volume"
          subtitle="Memories recorded per day"
          className="lg:col-span-2"
        >
          {timelineData.length === 0 ? (
            <EmptyState title="Nothing recorded yet" />
          ) : (
            <div className="h-52">
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={timelineData} margin={{ top: 6, right: 8, left: -18, bottom: 0 }}>
                  <defs>
                    <linearGradient id="vol" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0%" stopColor="var(--c-accent)" stopOpacity={0.35} />
                      <stop offset="100%" stopColor="var(--c-accent)" stopOpacity={0.02} />
                    </linearGradient>
                  </defs>
                  <CartesianGrid stroke="var(--c-line)" vertical={false} />
                  <XAxis
                    dataKey="date"
                    tick={{ fontSize: 11, fill: "var(--c-muted)" }}
                    stroke="var(--c-line-strong)"
                  />
                  <YAxis
                    allowDecimals={false}
                    tick={{ fontSize: 11, fill: "var(--c-muted)" }}
                    stroke="var(--c-line-strong)"
                  />
                  <Tooltip {...tooltipStyle()} />
                  <Area
                    type="monotone"
                    dataKey="count"
                    stroke="var(--c-accent)"
                    strokeWidth={1.8}
                    fill="url(#vol)"
                  />
                </AreaChart>
              </ResponsiveContainer>
            </div>
          )}
        </SectionCard>

        <SectionCard title="Categories" subtitle="Active memories by category">
          {categoryData.length === 0 ? (
            <EmptyState title="No active memories" />
          ) : (
            <ul className="space-y-2.5">
              {categoryData.map((c) => {
                const max = categoryData[0].value || 1;
                return (
                  <li key={c.name}>
                    <div className="flex items-baseline justify-between text-xs">
                      <span className="truncate capitalize text-ink">{c.name}</span>
                      <span className="font-mono text-muted">{c.value}</span>
                    </div>
                    <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-line">
                      <div
                        className="h-full rounded-full bg-accent"
                        style={{ width: `${(c.value / max) * 100}%` }}
                      />
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </SectionCard>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <SectionCard
          title="Needs a decision"
          subtitle="Open conflicts waiting for a human"
          actions={
            <Link to="/conflicts" className="btn-quiet text-xs">
              Open Conflict Center
            </Link>
          }
          bodyClassName="p-0"
        >
          {conflicts.loading ? (
            <LoadingRow />
          ) : openConflicts.length === 0 ? (
            <EmptyState
              title="Nothing pending"
              hint="Every detected conflict has been resolved."
            />
          ) : (
            <ul className="divide-y divide-line">
              {openConflicts.map((c) => (
                <li key={c.id} className="px-4 py-3">
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="truncate text-sm font-medium">{c.entity}</span>
                        <span className="text-xs text-faint">· {c.attribute}</span>
                      </div>
                      <div className="mt-1.5 space-y-1 text-xs">
                        <p className="text-muted">
                          <span className="text-faint">existing </span>
                          <span className="text-ink">{c.existing_value || "—"}</span>
                          <span className="ml-1.5 font-mono text-faint">
                            ({Math.round(c.existing_reliability * 100)}%)
                          </span>
                        </p>
                        <p className="text-muted">
                          <span className="text-faint">new      </span>
                          <span className="text-ink">{c.new_value || "—"}</span>
                          <span className="ml-1.5 font-mono text-faint">
                            ({Math.round(c.new_reliability * 100)}%)
                          </span>
                        </p>
                      </div>
                      <p className="mt-1.5 line-clamp-2 text-xs text-muted">{c.explanation}</p>
                    </div>
                    <div className="flex shrink-0 flex-col items-end gap-1.5">
                      <StatusPill status={c.review_status} />
                      <span className="text-2xs text-faint">{relativeTime(c.created_at)}</span>
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </SectionCard>

        <SectionCard
          title="Recently recorded"
          subtitle="Newest active memories"
          actions={
            <Link to="/add" className="btn-primary text-xs">
              <IconPlus size={13} /> Add memory
            </Link>
          }
          bodyClassName="p-0"
        >
          {memories.loading ? (
            <LoadingRow />
          ) : recent.length === 0 ? (
            <EmptyState
              title="No memories stored"
              hint="Submit a statement such as “Server A uses Python 3.10”."
              action={
                <Link to="/add" className="btn-primary text-sm">
                  <IconPlus size={14} /> Add your first memory
                </Link>
              }
            />
          ) : (
            <ul className="divide-y divide-line">
              {recent.map((m) => (
                <li key={m.id} className="px-4 py-3">
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-medium">{m.entity}</span>
                        <span className="text-xs text-faint">{m.attribute}</span>
                        <StatusPill status={m.status} />
                        <DecisionPill decision={m.last_decision} />
                      </div>
                      <p className="mt-1 truncate text-sm text-muted">{m.value}</p>
                      <p className="mt-1 text-2xs text-faint">
                        {m.source_name} · {m.source_type} · recorded{" "}
                        {relativeTime(m.recorded_at)}
                      </p>
                    </div>
                    <Link
                      to={`/memories?focus=${encodeURIComponent(m.id)}`}
                      className="shrink-0 text-2xs text-accent hover:underline"
                    >
                      Inspect
                    </Link>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </SectionCard>
      </div>

      {health.error && (
        <div className="flex items-center gap-2 rounded-md border border-amber-300/60 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200">
          <IconAlert size={14} /> {health.error}
        </div>
      )}
    </div>
  );
}
