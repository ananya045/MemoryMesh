import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import type { Memory, Revision } from "../api/types";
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
import { IconFilter, IconRefresh, IconSearch, IconX } from "../components/icons";
import { useAsync, useDebounced } from "../lib/hooks";
import { fmtDate, relativeTime, truncate } from "../lib/format";

const CATEGORIES = [
  "infrastructure",
  "configuration",
  "project",
  "preference",
  "fact",
  "relationship",
  "event",
  "other",
];

const STATUSES = ["active", "historical", "superseded", "pending_review", "rejected"];

export function DetailPanel({
  id,
  onClose,
  onNavigate,
}: {
  id: string;
  onClose: () => void;
  onNavigate: (id: string) => void;
}) {
  const memory = useAsync(() => api.memory(id), [id]);
  const history = useAsync(() => api.memoryHistory(id), [id]);

  return (
    <aside className="fixed inset-y-0 right-0 z-40 flex w-full max-w-xl flex-col border-l border-line bg-surface shadow-pop">
      <header className="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h2 className="truncate text-sm font-semibold">
              {memory.data?.entity ?? "Memory"}
            </h2>
            {memory.data && <StatusPill status={memory.data.status} />}
            {memory.data && <DecisionPill decision={memory.data.last_decision} />}
          </div>
          <p className="mt-0.5 truncate font-mono text-2xs text-faint">{id}</p>
        </div>
        <button className="btn-quiet px-2 py-1" onClick={onClose} aria-label="Close">
          <IconX size={15} />
        </button>
      </header>

      <div className="flex-1 space-y-4 overflow-y-auto p-4">
        {memory.loading ? (
          <LoadingRow />
        ) : memory.error ? (
          <ErrorBanner message={memory.error} onRetry={memory.reload} />
        ) : !memory.data ? null : (
          <MemoryBody memory={memory.data} onNavigate={onNavigate} />
        )}

        <SectionCard title="Revision history" subtitle="Every change is preserved" bodyClassName="p-0">
          {history.loading ? (
            <LoadingRow />
          ) : (history.data?.revisions.length ?? 0) === 0 ? (
            <EmptyState title="No revisions" hint="This memory has never been modified." />
          ) : (
            <ol className="divide-y divide-line">
              {(history.data?.revisions ?? []).map((r: Revision) => (
                <li key={`${r.revision}-${r.created_at}`} className="px-4 py-3">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="chip border-line bg-raised font-mono text-muted">
                        r{r.revision}
                      </span>
                      <span className="text-xs font-medium capitalize">{r.action}</span>
                      <DecisionPill decision={r.decision} />
                    </div>
                    <span className="text-2xs text-faint">{fmtDate(r.created_at)}</span>
                  </div>
                  {r.explanation && (
                    <p className="mt-1.5 text-xs text-muted">{r.explanation}</p>
                  )}
                  {r.actor && <p className="mt-1 text-2xs text-faint">by {r.actor}</p>}
                </li>
              ))}
            </ol>
          )}
        </SectionCard>
      </div>
    </aside>
  );
}

function MemoryBody({ memory, onNavigate }: { memory: Memory; onNavigate: (id: string) => void }) {
  return (
    <>
      <div className="card p-4">
        <div className="label">Value</div>
        <p className="mt-1 whitespace-pre-wrap break-words text-base font-medium">
          {memory.value}
        </p>
        {memory.context && (
          <p className="mt-1.5 text-xs text-muted">
            context: <span className="text-ink">{memory.context}</span>
          </p>
        )}
        {memory.text && memory.text !== memory.value && (
          <p className="mt-2 border-t border-line pt-2 text-xs italic text-muted">
            “{memory.text}”
          </p>
        )}
      </div>

      <div className="grid grid-cols-2 gap-3">
        <Info label="Entity" value={memory.entity} />
        <Info label="Attribute" value={memory.attribute} />
        <Info label="Category" value={memory.category} />
        <Info label="Revision" value={`r${memory.revision}`} />
        <Info
          label="Verification"
          value={
            <Tag
              className={
                memory.verification_status === "verified"
                  ? "border-emerald-300/70 bg-emerald-50 text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300"
                  : undefined
              }
            >
              {memory.verification_status}
            </Tag>
          }
        />
        <Info
          label="Statement type"
          value={
            memory.is_transition
              ? "transition"
              : memory.is_correction
                ? "correction"
                : "statement"
          }
        />
      </div>

      <div className="card p-4">
        <div className="label">Provenance</div>
        <dl className="mt-2 space-y-1.5 text-xs">
          <Row k="Source" v={memory.source_name} />
          <Row k="Type" v={memory.source_type} />
          <Row k="Reliability" v={<Meter value={memory.source_reliability} />} />
          <Row k="Confidence" v={<Meter value={memory.confidence} />} />
          {memory.source_url && (
            <Row
              k="URL"
              v={
                <a
                  className="text-accent hover:underline"
                  href={memory.source_url}
                  target="_blank"
                  rel="noreferrer"
                >
                  {truncate(memory.source_url, 60)}
                </a>
              }
            />
          )}
          {memory.evidence && <Row k="Evidence" v={memory.evidence} />}
        </dl>
      </div>

      <div className="card p-4">
        <div className="label">Bitemporal</div>
        <dl className="mt-2 space-y-1.5 text-xs">
          <Row k="Valid from" v={fmtDate(memory.valid_from)} />
          <Row k="Valid until" v={memory.valid_until ? fmtDate(memory.valid_until) : "open (current)"} />
          <Row k="Recorded at" v={`${fmtDate(memory.recorded_at)} · ${relativeTime(memory.recorded_at)}`} />
          <Row k="Updated at" v={fmtDate(memory.updated_at)} />
        </dl>
      </div>

      {memory.last_explanation && (
        <div className="card p-4">
          <div className="label">Last decision</div>
          <p className="mt-1.5 text-xs leading-relaxed text-muted">{memory.last_explanation}</p>
        </div>
      )}

      <div className="flex flex-wrap gap-2">
        {memory.superseded_by_id && (
          <button className="btn-ghost text-xs" onClick={() => onNavigate(memory.superseded_by_id!)}>
            Superseded by →
          </button>
        )}
        {memory.supersedes_id && (
          <button className="btn-ghost text-xs" onClick={() => onNavigate(memory.supersedes_id!)}>
            ← Supersedes
          </button>
        )}
        {memory.derived_from_id && (
          <button className="btn-ghost text-xs" onClick={() => onNavigate(memory.derived_from_id!)}>
            ← Derived from
          </button>
        )}
      </div>
    </>
  );
}

function Info({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="card px-3 py-2.5">
      <div className="label">{label}</div>
      <div className="mt-1 truncate text-sm">{value}</div>
    </div>
  );
}

function Row({ k, v }: { k: string; v: ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-3">
      <dt className="shrink-0 text-faint">{k}</dt>
      <dd className="min-w-0 break-words text-right text-ink">{v}</dd>
    </div>
  );
}

export default function MemoryExplorer() {
  const [params, setParams] = useSearchParams();
  const [focus, setFocus] = useState<string | null>(params.get("focus"));

  const [entity, setEntity] = useState(params.get("entity") ?? "");
  const [attribute, setAttribute] = useState(params.get("attribute") ?? "");
  const [category, setCategory] = useState(params.get("category") ?? "");
  const [status, setStatus] = useState(params.get("status") ?? "");
  const [context, setContext] = useState(params.get("context") ?? "");
  const [term, setTerm] = useState(params.get("search") ?? "");
  const [includeHistorical, setIncludeHistorical] = useState(
    params.get("include_historical") !== "false",
  );
  const [page, setPage] = useState(1);
  const [showFilters, setShowFilters] = useState(true);

  const search = useDebounced(term, 350);
  useEffect(() => setPage(1), [search, entity, attribute, category, status, context, includeHistorical]);

  useEffect(() => {
    const next: Record<string, string> = {};
    if (entity) next.entity = entity;
    if (attribute) next.attribute = attribute;
    if (category) next.category = category;
    if (status) next.status = status;
    if (context) next.context = context;
    if (search) next.search = search;
    next.include_historical = String(includeHistorical);
    setParams(next, { replace: true });
  }, [entity, attribute, category, status, context, search, includeHistorical, setParams]);

  const entities = useAsync(() => api.entities(), []);

  const query = useMemo(
    () => ({
      entity: entity || undefined,
      attribute: attribute || undefined,
      category: category || undefined,
      status: status || undefined,
      context: context || undefined,
      search: search || undefined,
      include_historical: includeHistorical,
      page,
      page_size: 25,
    }),
    [entity, attribute, category, status, context, search, includeHistorical, page],
  );

  const list = useAsync(() => api.listMemories(query), [JSON.stringify(query)]);
  const reload = useCallback(() => list.reload(), [list]);

  const activeFilterCount = [entity, attribute, category, status, context].filter(Boolean).length;

  return (
    <div className="space-y-4">
      <SectionCard
        title="Search"
        actions={
          <>
            <button
              className="btn-quiet text-xs"
              onClick={() => setShowFilters((s) => !s)}
            >
              <IconFilter size={13} />
              Filters{activeFilterCount ? ` (${activeFilterCount})` : ""}
            </button>
            <button className="btn-ghost text-xs" onClick={reload}>
              <IconRefresh size={13} /> Refresh
            </button>
          </>
        }
        bodyClassName={showFilters ? "p-4" : "hidden"}
      >
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-6">
          <Field label="Free text" className="xl:col-span-2">
            <div className="relative">
              <IconSearch
                size={14}
                className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-faint"
              />
              <input
                className="field pl-8"
                placeholder="postgres, deadline, Redis 7…"
                value={term}
                onChange={(e) => setTerm(e.target.value)}
              />
            </div>
          </Field>

          <Field label="Entity">
            <input
              className="field"
              list="entity-options"
              placeholder="Server A"
              value={entity}
              onChange={(e) => setEntity(e.target.value)}
            />
            <datalist id="entity-options">
              {(entities.data?.entities ?? []).map((e) => (
                <option key={e} value={e} />
              ))}
            </datalist>
          </Field>

          <Field label="Attribute">
            <input
              className="field"
              placeholder="python version"
              value={attribute}
              onChange={(e) => setAttribute(e.target.value)}
            />
          </Field>

          <Field label="Category">
            <select className="field" value={category} onChange={(e) => setCategory(e.target.value)}>
              <option value="">All</option>
              {CATEGORIES.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </Field>

          <Field label="Status">
            <select className="field" value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="">All</option>
              {STATUSES.map((s) => (
                <option key={s} value={s}>
                  {s.replace("_", " ")}
                </option>
              ))}
            </select>
          </Field>

          <Field label="Context">
            <input
              className="field"
              placeholder="production"
              value={context}
              onChange={(e) => setContext(e.target.value)}
            />
          </Field>

          <label className="flex items-center gap-2 self-end pb-2 text-xs text-muted xl:col-span-2">
            <input
              type="checkbox"
              className="h-3.5 w-3.5 accent-[var(--c-accent)]"
              checked={includeHistorical}
              onChange={(e) => setIncludeHistorical(e.target.checked)}
            />
            Include historical / superseded memories
          </label>

          <div className="flex items-end gap-2 xl:col-span-3">
            <button
              className="btn-ghost text-xs"
              onClick={() => {
                setEntity("");
                setAttribute("");
                setCategory("");
                setStatus("");
                setContext("");
                setTerm("");
                setIncludeHistorical(true);
              }}
            >
              Clear filters
            </button>
          </div>
        </div>
      </SectionCard>

      <SectionCard
        title="Memories"
        subtitle={
          list.data
            ? `${list.data.total} matching ${list.data.total === 1 ? "memory" : "memories"}`
            : undefined
        }
        bodyClassName="p-0"
      >
        {list.loading ? (
          <LoadingRow text="Querying memories…" />
        ) : list.error ? (
          <div className="p-4">
            <ErrorBanner message={list.error} onRetry={reload} />
          </div>
        ) : list.data!.items.length === 0 ? (
          <EmptyState
            title="No memories match these filters"
            hint="Loosen the filters, or submit a new statement from Add Memory."
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[880px] border-collapse">
              <thead className="border-b border-line bg-raised">
                <tr>
                  <th className="th">Entity / attribute</th>
                  <th className="th">Value</th>
                  <th className="th">Context</th>
                  <th className="th">Status</th>
                  <th className="th">Decision</th>
                  <th className="th">Source</th>
                  <th className="th">Validity</th>
                  <th className="th">Recorded</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {list.data!.items.map((m) => (
                  <tr
                    key={m.id}
                    className="row-link"
                    onClick={() => {
                      setFocus(m.id);
                      setParams({ ...Object.fromEntries(params), focus: m.id }, { replace: true });
                    }}
                  >
                    <td className="td">
                      <div className="font-medium">{m.entity}</div>
                      <div className="text-2xs text-faint">{m.attribute}</div>
                    </td>
                    <td className="td max-w-[280px]">
                      <div className="truncate" title={m.value}>
                        {m.value}
                      </div>
                      <div className="mt-0.5 flex items-center gap-1.5">
                        <Meter value={m.confidence} />
                        {m.revision > 1 && (
                          <span className="font-mono text-2xs text-faint">r{m.revision}</span>
                        )}
                      </div>
                    </td>
                    <td className="td text-xs text-muted">{m.context ?? "—"}</td>
                    <td className="td">
                      <StatusPill status={m.status} />
                    </td>
                    <td className="td">
                      <DecisionPill decision={m.last_decision} />
                    </td>
                    <td className="td">
                      <div className="text-xs">{m.source_name}</div>
                      <Meter value={m.source_reliability} className="mt-1" />
                    </td>
                    <td className="td text-2xs text-muted">
                      <div>{fmtDate(m.valid_from, false)}</div>
                      <div className="text-faint">
                        {m.valid_until ? `→ ${fmtDate(m.valid_until, false)}` : "→ current"}
                      </div>
                    </td>
                    <td className="td whitespace-nowrap text-2xs text-muted">
                      {relativeTime(m.recorded_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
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

      {focus && (
        <DetailPanel
          id={focus}
          onClose={() => {
            setFocus(null);
            const next = Object.fromEntries(params);
            delete next.focus;
            setParams(next, { replace: true });
          }}
          onNavigate={setFocus}
        />
      )}

      {list.loading && (
        <div className="pointer-events-none fixed bottom-4 right-4 flex items-center gap-2 rounded-full border border-line bg-surface px-3 py-1.5 text-2xs text-muted shadow-card">
          <Spinner className="h-3 w-3" /> fetching
        </div>
      )}
    </div>
  );
}

