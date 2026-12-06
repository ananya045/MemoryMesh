import { useMemo, useState } from "react";
import { api } from "../api/client";
import {
  DecisionPill,
  EmptyState,
  ErrorBanner,
  Field,
  LoadingRow,
  Meter,
  SectionCard,
  StatusPill,
  Tag,
} from "../components/ui";
import { IconRefresh } from "../components/icons";
import { useAsync } from "../lib/hooks";
import { cn } from "../lib/cn";
import { fmtDate, relativeTime } from "../lib/format";

const EVENT_TONE: Record<string, string> = {
  created: "bg-emerald-500",
  ingested: "bg-emerald-500",
  superseded: "bg-violet-500",
  modified: "bg-sky-500",
  coexisted: "bg-teal-500",
  rejected: "bg-rose-500",
  conflict_rejected: "bg-rose-500",
  conflict_detected: "bg-amber-500",
  review_active: "bg-emerald-500",
  review_rejected: "bg-rose-500",
  review_pending_review: "bg-amber-500",
  review_historical: "bg-violet-500",
};

const GROUPS = [
  { value: "all", label: "All events" },
  { value: "created", label: "Created" },
  { value: "superseded", label: "Superseded" },
  { value: "modified", label: "Modified" },
  { value: "conflict", label: "Conflicts" },
  { value: "review", label: "Reviews" },
];

export default function Timeline() {
  const [entity, setEntity] = useState("");
  const [group, setGroup] = useState("all");
  const [limit, setLimit] = useState(150);
  const [nonce, setNonce] = useState(0);

  const events = useAsync(
    () => api.timeline({ entity: entity || undefined, limit }),
    [entity, limit, nonce],
  );
  const entities = useAsync(() => api.entities(), []);
  const rejected = useAsync(() => api.rejected(50), [nonce]);

  const filtered = useMemo(() => {
    const all = events.data?.events ?? [];
    if (group === "all") return all;
    if (group === "conflict") return all.filter((e) => e.event_type.startsWith("conflict"));
    if (group === "review") return all.filter((e) => e.event_type.startsWith("review"));
    return all.filter((e) => e.event_type === group || e.event_type.includes(group));
  }, [events.data, group]);

  const days = useMemo(() => {
    const map = new Map<string, typeof filtered>();
    for (const e of filtered) {
      const key = (e.recorded_at ?? "").slice(0, 10);
      const bucket = map.get(key) ?? [];
      bucket.push(e);
      map.set(key, bucket);
    }
    return [...map.entries()];
  }, [filtered]);

  return (
    <div className="grid gap-4 xl:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
      <div className="space-y-4">
        <SectionCard
          title="Change stream"
          subtitle="Transaction time (when the system learned it) vs. valid time (when it was true)"
          actions={
            <button className="btn-ghost text-xs" onClick={() => setNonce((n) => n + 1)}>
              <IconRefresh size={13} /> Refresh
            </button>
          }
        >
          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="Entity">
              <input
                className="field"
                list="timeline-entities"
                placeholder="All entities"
                value={entity}
                onChange={(e) => setEntity(e.target.value)}
              />
              <datalist id="timeline-entities">
                {(entities.data?.entities ?? []).map((e) => (
                  <option key={e} value={e} />
                ))}
              </datalist>
            </Field>
            <Field label="Event type">
              <select className="field" value={group} onChange={(e) => setGroup(e.target.value)}>
                {GROUPS.map((g) => (
                  <option key={g.value} value={g.value}>
                    {g.label}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Depth">
              <select className="field" value={limit} onChange={(e) => setLimit(Number(e.target.value))}>
                {[50, 100, 150, 300, 500].map((v) => (
                  <option key={v} value={v}>
                    last {v}
                  </option>
                ))}
              </select>
            </Field>
          </div>
        </SectionCard>

        <SectionCard bodyClassName="p-0">
          {events.loading ? (
            <LoadingRow text="Loading timeline…" />
          ) : events.error ? (
            <div className="p-4">
              <ErrorBanner message={events.error} onRetry={events.reload} />
            </div>
          ) : days.length === 0 ? (
            <EmptyState
              title="No events recorded"
              hint="Every ingestion, supersession and human decision lands here."
            />
          ) : (
            <div className="divide-y divide-line">
              {days.map(([day, items]) => (
                <div key={day}>
                  <div className="sticky top-[104px] z-10 flex items-center justify-between bg-raised px-4 py-1.5">
                    <span className="text-2xs font-semibold uppercase tracking-wide text-muted">
                      {fmtDate(day, false)}
                    </span>
                    <span className="text-2xs text-faint">
                      {items.length} {items.length === 1 ? "event" : "events"}
                    </span>
                  </div>
                  <ol className="relative pl-8 pr-4">
                    <span className="absolute bottom-2 left-[22px] top-2 w-px bg-line" />
                    {items.map((e) => (
                      <li key={e.id} className="relative py-3">
                        <span
                          className={cn(
                            "absolute -left-[22px] top-[18px] h-2.5 w-2.5 rounded-full ring-4 ring-surface",
                            EVENT_TONE[e.event_type] ?? "bg-slate-400",
                          )}
                        />
                        <div className="flex flex-wrap items-center gap-2">
                          <Tag className="capitalize">{e.event_type.replace(/_/g, " ")}</Tag>
                          {e.entity && <span className="text-xs font-medium">{e.entity}</span>}
                          {e.attribute && (
                            <span className="text-2xs text-faint">{e.attribute}</span>
                          )}
                          <DecisionPill decision={e.decision} />
                          <span className="ml-auto text-2xs text-faint">
                            {relativeTime(e.recorded_at)}
                          </span>
                        </div>
                        <p className="mt-1.5 text-sm leading-relaxed text-muted">{e.summary}</p>
                        {(e.valid_from || e.valid_until) && (
                          <div className="mt-1.5 flex flex-wrap items-center gap-2 text-2xs text-faint">
                            <span className="chip border-line bg-raised">
                              valid {fmtDate(e.valid_from, false)} →{" "}
                              {e.valid_until ? fmtDate(e.valid_until, false) : "current"}
                            </span>
                            <span className="chip border-line bg-raised">
                              learned {fmtDate(e.recorded_at, false)}
                            </span>
                          </div>
                        )}
                      </li>
                    ))}
                  </ol>
                </div>
              ))}
            </div>
          )}
        </SectionCard>
      </div>

      <SectionCard
        title="Rejected claims audit"
        subtitle="REJECT never deletes — unsupported claims are kept here"
        bodyClassName="p-0"
      >
        {rejected.loading ? (
          <LoadingRow />
        ) : (rejected.data?.rejected_claims.length ?? 0) === 0 ? (
          <EmptyState title="Nothing rejected yet" />
        ) : (
          <ul className="divide-y divide-line">
            {(rejected.data?.rejected_claims ?? []).map((r) => (
              <li key={r.id} className="px-4 py-3">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-medium">{r.entity}</span>
                  <span className="text-2xs text-faint">{r.attribute}</span>
                  <StatusPill status="rejected" />
                  <span className="ml-auto text-2xs text-faint">{relativeTime(r.created_at)}</span>
                </div>
                <p className="mt-1 break-words text-sm text-ink">{r.value}</p>
                <p className="mt-1 text-xs text-muted">{r.reason}</p>
                <div className="mt-2 flex flex-wrap items-center gap-2 text-2xs text-faint">
                  <span>
                    {r.source_name} · {r.source_type}
                  </span>
                  <Meter value={r.source_reliability} />
                  {r.blocked_memory_id && (
                    <span className="font-mono">blocked {r.blocked_memory_id}</span>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </SectionCard>
    </div>
  );
}
