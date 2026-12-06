import { useState } from "react";
import { api } from "../api/client";
import type { Conflict, Decision } from "../api/types";
import {
  DecisionPill,
  EmptyState,
  ErrorBanner,
  Field,
  LoadingRow,
  Meter,
  Pagination,
  SectionCard,
  Spinner,
  StatusPill,
  Tag,
} from "../components/ui";
import { IconAlert, IconCheck, IconRefresh, IconX } from "../components/icons";
import { useAsync } from "../lib/hooks";
import { cn } from "../lib/cn";
import { fmtDate, relativeTime } from "../lib/format";

const FILTERS = [
  { value: "", label: "All" },
  { value: "open", label: "Open" },
  { value: "approved", label: "Approved" },
  { value: "rejected", label: "Rejected" },
];

const ACTIONS: { decision: Decision; label: string; tone: "primary" | "ghost" | "danger" }[] = [
  { decision: "REPLACE", label: "Replace with new", tone: "primary" },
  { decision: "MODIFY", label: "Correct existing", tone: "ghost" },
  { decision: "COEXIST", label: "Keep both", tone: "ghost" },
  { decision: "REJECT", label: "Reject new claim", tone: "danger" },
];

export default function ConflictCenter() {
  const [status, setStatus] = useState("open");
  const [page, setPage] = useState(1);
  const [nonce, setNonce] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const list = useAsync(
    () => api.listConflicts({ status: status || undefined, page, page_size: 12 }),
    [status, page, nonce],
  );
  const detail = useAsync(
    () => (selectedId ? api.conflict(selectedId) : Promise.resolve(null)),
    [selectedId, nonce],
  );

  const refresh = () => setNonce((n) => n + 1);
  const items = list.data?.items ?? [];

  return (
    <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)]">
      <SectionCard
        title="Detected conflicts"
        subtitle={list.data ? `${list.data.total} total` : undefined}
        actions={
          <button className="btn-ghost text-xs" onClick={refresh}>
            <IconRefresh size={13} /> Refresh
          </button>
        }
        bodyClassName="p-0"
      >
        <div className="flex gap-1 border-b border-line px-3 py-2">
          {FILTERS.map((f) => (
            <button
              key={f.value}
              onClick={() => {
                setStatus(f.value);
                setPage(1);
              }}
              className={cn(
                "rounded-md px-2.5 py-1 text-xs transition",
                status === f.value
                  ? "bg-accent-soft font-medium text-accent-ink"
                  : "text-muted hover:bg-raised hover:text-ink",
              )}
            >
              {f.label}
            </button>
          ))}
        </div>

        {list.loading ? (
          <LoadingRow text="Loading conflicts…" />
        ) : list.error ? (
          <div className="p-4">
            <ErrorBanner message={list.error} onRetry={refresh} />
          </div>
        ) : items.length === 0 ? (
          <EmptyState
            title={status === "open" ? "No conflicts waiting" : "No conflicts here"}
            hint="Submit competing statements from Add Memory to see conflict detection in action."
          />
        ) : (
          <ul className="divide-y divide-line">
            {items.map((c) => (
              <li
                key={c.id}
                onClick={() => setSelectedId(c.id)}
                className={cn(
                  "row-link px-4 py-3",
                  selectedId === c.id && "bg-accent-soft/60",
                )}
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-medium">{c.entity}</span>
                      <span className="text-xs text-faint">{c.attribute}</span>
                      <StatusPill status={c.review_status} />
                      <DecisionPill decision={c.decision} />
                    </div>
                    <div className="mt-1.5 grid gap-1 text-xs">
                      <p className="flex items-start gap-2">
                        <span className="chip shrink-0 border-line bg-raised text-faint">old</span>
                        <span className="text-muted">{c.existing_value || "—"}</span>
                      </p>
                      <p className="flex items-start gap-2">
                        <span className="chip shrink-0 border-accent/40 bg-accent-soft text-accent-ink">
                          new
                        </span>
                        <span className="text-ink">{c.new_value || "—"}</span>
                      </p>
                    </div>
                    <div className="mt-2 flex flex-wrap gap-1">
                      {c.conflict_types.slice(0, 3).map((t) => (
                        <Tag key={t}>{t.replace(/_/g, " ")}</Tag>
                      ))}
                      {c.similarity > 0 && (
                        <Tag className="font-mono">sim {c.similarity.toFixed(2)}</Tag>
                      )}
                    </div>
                  </div>
                  <span className="shrink-0 whitespace-nowrap text-2xs text-faint">
                    {relativeTime(c.created_at)}
                  </span>
                </div>
              </li>
            ))}
          </ul>
        )}

        {list.data && (
          <Pagination
            page={list.data.page}
            pageSize={list.data.page_size}
            total={list.data.total}
            onChange={setPage}
          />
        )}
      </SectionCard>

      <SectionCard
        title="Conflict detail"
        subtitle="Compare claims, weigh sources, then decide"
        bodyClassName={selectedId ? "p-4" : "p-0"}
      >
        {!selectedId ? (
          <EmptyState title="Select a conflict" hint="Pick a conflict on the left to review it." />
        ) : detail.loading ? (
          <LoadingRow />
        ) : detail.error ? (
          <ErrorBanner message={detail.error} onRetry={detail.reload} />
        ) : !detail.data ? null : (
          <ConflictDetail conflict={detail.data} onDecided={refresh} />
        )}
      </SectionCard>
    </div>
  );
}

function ConflictDetail({
  conflict,
  onDecided,
}: {
  conflict: Conflict;
  onDecided: () => void;
}) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<Decision | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  const decide = async (decision: Decision) => {
    setBusy(decision);
    setError(null);
    try {
      const res = await api.resolveConflict(conflict.id, {
        decision,
        resolved_by: "reviewer",
        note: note.trim() || undefined,
      });
      const explanation =
        typeof res.explanation === "string" ? res.explanation : `Recorded ${decision}.`;
      setDone(`${decision} — ${explanation}`);
      onDecided();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const open = conflict.review_status === "open";

  return (
    <div className="space-y-4">
      <div>
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold">{conflict.entity}</h3>
          <span className="text-xs text-faint">{conflict.attribute}</span>
          <StatusPill status={conflict.review_status} />
          <DecisionPill decision={conflict.decision} />
        </div>
        <p className="mt-1 text-2xs text-faint">
          {conflict.id} · detected {fmtDate(conflict.created_at)}
          {conflict.resolved_at ? ` · resolved ${fmtDate(conflict.resolved_at)}` : ""}
          {conflict.resolved_by ? ` by ${conflict.resolved_by}` : ""}
        </p>
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <ClaimCard
          tone="old"
          title="Existing memory"
          value={conflict.existing_value}
          reliability={conflict.existing_reliability}
          memory={conflict.existing_memory}
        />
        <ClaimCard
          tone="new"
          title="New claim"
          value={conflict.new_value}
          reliability={conflict.new_reliability}
        />
      </div>

      <div className="card p-4">
        <div className="label">Why this is a conflict</div>
        <p className="mt-1.5 text-sm leading-relaxed text-muted">{conflict.explanation || "—"}</p>
        {conflict.decision_explanation && (
          <>
            <div className="label mt-3">Resolution rationale</div>
            <p className="mt-1.5 text-sm leading-relaxed text-muted">
              {conflict.decision_explanation}
            </p>
          </>
        )}
      </div>

      {conflict.signals.length > 0 && (
        <div className="card overflow-hidden">
          <div className="border-b border-line px-4 py-2.5">
            <div className="label">Signals</div>
          </div>
          <ul className="divide-y divide-line">
            {conflict.signals.map((s, i) => (
              <li key={i} className="flex items-start gap-3 px-4 py-2.5">
                <Tag
                  className={
                    s.severity >= 0.7
                      ? "border-rose-300/70 bg-rose-50 text-rose-800 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
                      : undefined
                  }
                >
                  {s.conflict_type.replace(/_/g, " ")}
                </Tag>
                <p className="min-w-0 flex-1 text-xs text-muted">{s.detail}</p>
                <div className="shrink-0">
                  <Meter value={s.severity} />
                </div>
                <span className="shrink-0 text-2xs text-faint">
                  {s.deterministic ? "rule" : "llm"}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {done && (
        <div className="flex items-start gap-2 rounded-md border border-emerald-300/60 bg-emerald-50 px-3 py-2 text-xs text-emerald-900 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-200">
          <IconCheck size={14} className="mt-0.5 shrink-0" />
          <span>{done}</span>
        </div>
      )}

      {open ? (
        <div className="card space-y-3 p-4">
          <Field label="Reviewer note" hint="Recorded with the decision for audit.">
            <textarea
              className="field min-h-[64px] resize-y"
              placeholder="Why is this the right call?"
              value={note}
              onChange={(e) => setNote(e.target.value)}
            />
          </Field>
          {error && <ErrorBanner message={error} />}
          <div className="flex flex-wrap gap-2">
            {ACTIONS.map((a) => (
              <button
                key={a.decision}
                disabled={busy !== null}
                onClick={() => decide(a.decision)}
                className={cn(
                  a.tone === "primary"
                    ? "btn-primary text-sm"
                    : a.tone === "danger"
                      ? "btn border-rose-300/70 bg-rose-50 text-rose-800 hover:bg-rose-100 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200 dark:hover:bg-rose-500/20"
                      : "btn-ghost text-sm",
                )}
              >
                {busy === a.decision ? (
                  <Spinner className="h-3.5 w-3.5" />
                ) : a.tone === "danger" ? (
                  <IconX size={14} />
                ) : a.tone === "primary" ? (
                  <IconCheck size={14} />
                ) : null}
                {a.label}
              </button>
            ))}
          </div>
          <p className="flex items-start gap-1.5 text-2xs text-faint">
            <IconAlert size={12} className="mt-0.5 shrink-0" />
            Historical records are never deleted. REPLACE marks the previous memory historical;
            REJECT keeps the claim in the audit record only.
          </p>
        </div>
      ) : (
        <div className="rounded-md border border-line bg-raised px-3 py-2.5 text-xs text-muted">
          This conflict was resolved as <strong className="text-ink">{conflict.review_status}</strong>
          {conflict.resolved_by ? ` by ${conflict.resolved_by}` : ""}.
        </div>
      )}
    </div>
  );
}

function ClaimCard({
  tone,
  title,
  value,
  reliability,
  memory,
}: {
  tone: "old" | "new";
  title: string;
  value: string;
  reliability: number;
  memory?: Conflict["existing_memory"];
}) {
  return (
    <div
      className={cn(
        "card p-4",
        tone === "new" && "border-accent/40 bg-accent-soft/40",
      )}
    >
      <div className="flex items-center justify-between">
        <div className="label">{title}</div>
        {memory && <StatusPill status={memory.status} />}
      </div>
      <p className="mt-1.5 break-words text-sm font-medium">{value || "—"}</p>
      <div className="mt-2.5 space-y-1 text-2xs text-muted">
        <div className="flex items-center justify-between gap-2">
          <span className="text-faint">reliability</span>
          <Meter value={reliability} />
        </div>
        {memory && (
          <>
            <div className="flex items-center justify-between gap-2">
              <span className="text-faint">source</span>
              <span className="truncate text-ink">
                {memory.source_name} · {memory.source_type}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-faint">verification</span>
              <span className="text-ink">{memory.verification_status}</span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-faint">recorded</span>
              <span className="text-ink">{relativeTime(memory.recorded_at)}</span>
            </div>
            {memory.evidence && (
              <p className="pt-1 italic text-faint">“{memory.evidence}”</p>
            )}
          </>
        )}
      </div>
    </div>
  );
}
