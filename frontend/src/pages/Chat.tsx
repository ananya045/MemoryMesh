import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { AnswerStatus, EvidenceGroup, RetrievedMemory, SearchResponse } from "../api/types";
import {
  DecisionPill,
  EmptyState,
  ErrorBanner,
  Meter,
  SectionCard,
  Spinner,
  StatusPill,
  Tag,
} from "../components/ui";
import {
  IconAlert,
  IconArrowRight,
  IconChat,
  IconCheck,
  IconClock,
  IconLayers,
  IconLink,
  IconSearch,
  IconSpark,
} from "../components/icons";
import { cn } from "../lib/cn";
import { fmtDate } from "../lib/format";

interface Turn {
  id: number;
  question: string;
  response?: SearchResponse;
  error?: string;
  pending?: boolean;
}

const SUGGESTIONS = [
  "What Python version does Server A use?",
  "What database does production use?",
  "What was the project deadline before it was corrected?",
  "Which memories are currently pending review?",
];

export default function Chat() {
  const [input, setInput] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [includeHistorical, setIncludeHistorical] = useState(false);
  const [asOf, setAsOf] = useState("");
  const nextId = useRef(1);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns]);

  const ask = async (question: string) => {
    const q = question.trim();
    if (!q) return;
    const id = nextId.current++;
    setTurns((t) => [...t, { id, question: q, pending: true }]);
    setInput("");
    try {
      const response = await api.search({
        query: q,
        include_historical: includeHistorical,
        as_of: asOf ? new Date(asOf).toISOString() : undefined,
        top_k: 8,
      });
      setTurns((t) => t.map((turn) => (turn.id === id ? { ...turn, response, pending: false } : turn)));
    } catch (e) {
      setTurns((t) =>
        t.map((turn) =>
          turn.id === id
            ? { ...turn, pending: false, error: e instanceof Error ? e.message : String(e) }
            : turn,
        ),
      );
    }
  };

  return (
    <div className="grid gap-4 xl:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
      <SectionCard
        title="Ask the memory"
        subtitle="Answers are grounded in retrieved memories, with sources and stated uncertainty"
        bodyClassName="p-0"
      >
        <div className="flex min-h-[52vh] flex-col">
          <div className="flex-1 space-y-4 overflow-y-auto p-4">
            {turns.length === 0 ? (
              <div className="flex h-full flex-col items-center justify-center gap-4 py-10">
                <div className="flex h-11 w-11 items-center justify-center rounded-full border border-line bg-raised text-accent">
                  <IconChat size={19} />
                </div>
                <div className="text-center">
                  <p className="text-sm font-medium">Ask about anything MemoryMesh knows</p>
                  <p className="mx-auto mt-1 max-w-sm text-xs text-muted">
                    Questions phrased with a date (“…on 2025-11-10”) are answered against
                    valid-time history rather than the current state.
                  </p>
                </div>
                <div className="flex flex-wrap justify-center gap-2">
                  {SUGGESTIONS.map((s) => (
                    <button
                      key={s}
                      onClick={() => void ask(s)}
                      className="chip border-line bg-raised px-2.5 py-1.5 text-xs text-muted hover:border-accent/50 hover:text-ink"
                    >
                      {s}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              turns.map((turn) => (
                <div key={turn.id} className="space-y-3">
                  <div className="flex justify-end">
                    <div className="max-w-[80%] rounded-lg rounded-br-sm bg-accent px-3.5 py-2 text-sm text-white dark:text-[#07211e]">
                      {turn.question}
                    </div>
                  </div>

                  {turn.pending ? (
                    <div className="flex items-center gap-2 text-xs text-muted">
                      <Spinner className="h-3.5 w-3.5" /> retrieving memories…
                    </div>
                  ) : turn.error ? (
                    <ErrorBanner message={turn.error} />
                  ) : turn.response ? (
                    <Answer turn={turn} />
                  ) : null}
                </div>
              ))
            )}
            <div ref={bottomRef} />
          </div>

          <form
            className="border-t border-line p-3"
            onSubmit={(e) => {
              e.preventDefault();
              void ask(input);
            }}
          >
            <div className="flex items-end gap-2">
              <div className="relative flex-1">
                <IconSearch
                  size={14}
                  className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-faint"
                />
                <input
                  className="field pl-8"
                  placeholder="What Python version does Server A use?"
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                />
              </div>
              <button className="btn-primary" disabled={!input.trim()}>
                Ask
              </button>
            </div>
            <div className="mt-2 flex flex-wrap items-center gap-3 text-2xs text-muted">
              <label className="flex items-center gap-1.5">
                <input
                  type="checkbox"
                  className="h-3.5 w-3.5 accent-[var(--c-accent)]"
                  checked={includeHistorical}
                  onChange={(e) => setIncludeHistorical(e.target.checked)}
                />
                include historical
              </label>
              <label className="flex items-center gap-1.5">
                as of
                <input
                  type="date"
                  className="field w-auto px-2 py-1 text-2xs"
                  value={asOf}
                  onChange={(e) => setAsOf(e.target.value)}
                />
              </label>
              {asOf && (
                <button type="button" className="text-accent hover:underline" onClick={() => setAsOf("")}>
                  clear date
                </button>
              )}
            </div>
          </form>
        </div>
      </SectionCard>

      <SectionCard
        title="How retrieval works"
        subtitle="Every answer is traceable to stored memories"
      >
        <ol className="space-y-3 text-xs text-muted">
          {[
            "The question is embedded and matched against the vector store.",
            "Related entities and relationships are pulled from the memory graph.",
            "Entity + attribute matching is combined with semantic similarity.",
            "Context, valid-time window and source reliability re-rank the candidates.",
            "Current facts and historical facts are separated before answering.",
          ].map((step, i) => (
            <li key={i} className="flex gap-2.5">
              <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-line bg-raised font-mono text-2xs text-muted">
                {i + 1}
              </span>
              <span className="leading-relaxed">{step}</span>
            </li>
          ))}
        </ol>
        <div className="mt-4 rounded-md border border-amber-300/50 bg-amber-50 px-3 py-2 text-2xs leading-relaxed text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200">
          LLM-reported confidence is recorded, never trusted as independent verification. When the
          system is unsure it says so instead of inventing an answer.
        </div>
      </SectionCard>
    </div>
  );
}

const STATUS_META: Record<
  AnswerStatus,
  { label: string; hint: string; className: string; Icon: typeof IconCheck }
> = {
  confirmed: {
    label: "Confirmed",
    hint: "Backed by an active memory with no competing claim",
    className:
      "border-emerald-300/70 bg-emerald-50 text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300",
    Icon: IconCheck,
  },
  pending_verification: {
    label: "Pending verification",
    hint: "Latest retrieved value, awaiting a human decision",
    className:
      "border-amber-300/70 bg-amber-50 text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200",
    Icon: IconClock,
  },
  conflicting: {
    label: "Conflicting",
    hint: "Active memories disagree on this fact",
    className:
      "border-rose-300/70 bg-rose-50 text-rose-800 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300",
    Icon: IconAlert,
  },
  historical: {
    label: "Historical",
    hint: "Answered from records that are no longer active",
    className:
      "border-sky-300/70 bg-sky-50 text-sky-800 dark:border-sky-500/30 dark:bg-sky-500/10 dark:text-sky-300",
    Icon: IconClock,
  },
  no_evidence: {
    label: "No evidence",
    hint: "Nothing stored answers this question",
    className: "border-line bg-raised text-muted",
    Icon: IconAlert,
  },
};

function Answer({ turn }: { turn: Turn }) {
  const r = turn.response!;
  const meta = STATUS_META[r.answer_status] ?? STATUS_META.no_evidence;
  const evidence = r.evidence ?? [];
  const grouped = evidence.reduce((n, g) => n + g.duplicate_records, 0);

  return (
    <div className="space-y-3">
      <div className="card p-4">
        <div className="flex flex-wrap items-center gap-2">
          <span className={cn("chip font-medium", meta.className)}>
            <meta.Icon size={11} /> {meta.label}
          </span>
          <span className="chip border-accent/40 bg-accent-soft text-accent-ink">
            <IconSpark size={11} /> {r.used_llm ? "llm composed" : "extractive"}
          </span>
          {r.as_of && <Tag className="font-mono">as of {fmtDate(r.as_of, false)}</Tag>}
          <Tag className="font-mono">
            {evidence.length} unique fact{evidence.length === 1 ? "" : "s"} ·{" "}
            {r.results.length} of {r.total_candidates} candidates
          </Tag>
        </div>

        {r.answer_value ? (
          <div className="mt-3">
            <p className="text-2xl font-semibold leading-tight text-ink">
              {r.answer_value}
            </p>
            <p className="mt-1 text-xs text-muted" title={meta.hint}>
              {r.answer_entity} · {r.answer_attribute} · {meta.hint.toLowerCase()}
            </p>
          </div>
        ) : null}

        {r.answer ? (
          <p className="mt-2.5 whitespace-pre-wrap text-sm leading-relaxed">{r.answer}</p>
        ) : (
          <p className="mt-2.5 text-sm text-muted">
            No memory in this workspace answers that question.
          </p>
        )}

        {r.uncertainty && (
          <div className="mt-3 rounded-md border border-amber-300/50 bg-amber-50 px-3 py-2 text-xs leading-relaxed text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200">
            <strong className="font-semibold">Uncertainty: </strong>
            {r.uncertainty}
          </div>
        )}

        {(r.has_open_conflict || grouped > 0) && (
          <div className="mt-3 flex flex-wrap items-center gap-2 text-2xs">
            {grouped > 0 && (
              <span className="inline-flex items-center gap-1 text-faint">
                <IconLayers size={11} /> {grouped} duplicate record
                {grouped === 1 ? "" : "s"} grouped
              </span>
            )}
            {r.has_open_conflict && (
              <Link
                to="/conflicts"
                className="inline-flex items-center gap-1 text-accent hover:underline"
              >
                <IconAlert size={11} /> open conflict on this fact
              </Link>
            )}
          </div>
        )}

        {evidence.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-2 border-t border-line pt-3 text-2xs">
            {evidence[0]?.primary_memory_id && (
              <Link
                to={`/memories?focus=${evidence[0].primary_memory_id}`}
                className="inline-flex items-center gap-1 text-accent hover:underline"
              >
                <IconClock size={11} /> View memory history
                <IconArrowRight size={10} />
              </Link>
            )}
            {r.open_conflict_ids.length > 0 && (
              <Link
                to="/conflicts"
                className="inline-flex items-center gap-1 text-accent hover:underline"
              >
                <IconAlert size={11} /> View related conflicts
                <IconArrowRight size={10} />
              </Link>
            )}
          </div>
        )}
      </div>

      {evidence.length === 0 ? (
        <EmptyState
          title="Nothing retrieved"
          hint="Try a broader question, or add the underlying memory first."
          action={
            <Link to="/add" className="btn-primary text-sm">
              Add memory
            </Link>
          }
        />
      ) : (
        <div className="card overflow-hidden">
          <div className="flex items-center justify-between gap-2 border-b border-line px-4 py-2.5">
            <div className="label">Supporting evidence</div>
            <span className="text-2xs text-faint">
              {evidence.length} unique fact{evidence.length === 1 ? "" : "s"}
              {grouped > 0 ? " · duplicates grouped" : ""}
            </span>
          </div>
          <ul className="divide-y divide-line">
            {evidence.map((g: EvidenceGroup) => (
              <li
                key={`${g.entity}|${g.attribute}|${g.value}|${g.context ?? ""}`}
                className="px-4 py-3"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-medium">{g.entity}</span>
                  <span className="text-2xs text-faint">{g.attribute}</span>
                  <StatusPill status={g.status} />
                  <Tag
                    className={
                      g.temporal_state === "current"
                        ? "border-emerald-300/70 bg-emerald-50 text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300"
                        : "border-sky-300/70 bg-sky-50 text-sky-800 dark:border-sky-500/30 dark:bg-sky-500/10 dark:text-sky-300"
                    }
                  >
                    {g.temporal_state}
                  </Tag>
                  <DecisionPill decision={g.last_decision} />
                  <span className="ml-auto font-mono text-2xs text-faint">
                    {g.score.toFixed(3)}
                  </span>
                </div>
                <p className="mt-1.5 break-words text-sm text-ink">{g.value}</p>
                {g.context && (
                  <p className="mt-0.5 text-2xs text-muted">context: {g.context}</p>
                )}
                <div className="mt-2 flex flex-wrap items-center gap-2.5 text-2xs text-faint">
                  <span className="inline-flex items-center gap-1">
                    <IconLink size={10} />
                    {g.sources.length > 0 ? g.sources.join(", ") : "unknown source"}
                  </span>
                  <Meter
                    value={g.best_reliability}
                    label={`rel ${Math.round(g.best_reliability * 100)}%`}
                  />
                  <span>
                    {g.record_count} record{g.record_count === 1 ? "" : "s"}
                    {g.duplicate_records > 0
                      ? ` (${g.duplicate_records} duplicate${g.duplicate_records === 1 ? "" : "s"} grouped)`
                      : ""}
                  </span>
                  {g.primary_memory_id && (
                    <Link
                      to={`/memories?focus=${g.primary_memory_id}`}
                      className="text-accent hover:underline"
                    >
                      inspect
                    </Link>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      {(r.results.length ?? 0) > evidence.length && (
        <details className="card overflow-hidden">
          <summary className="cursor-pointer px-4 py-2.5 text-2xs text-muted hover:text-ink">
            Show raw retrieval trace ({r.results.length} records)
          </summary>
          <ul className="divide-y divide-line">
            {r.results.map((hit: RetrievedMemory) => (
              <li key={hit.memory.id} className="px-4 py-2.5">
                <div className="flex flex-wrap items-center gap-2 text-2xs">
                  <span className="font-medium text-muted">{hit.memory.entity}</span>
                  <span className="text-faint">{hit.memory.attribute}</span>
                  <StatusPill status={hit.memory.status} />
                  <Tag>{hit.temporal_state}</Tag>
                  {hit.duplicate_count > 1 && (
                    <Tag className="font-mono">×{hit.duplicate_count}</Tag>
                  )}
                  <span className="ml-auto font-mono text-faint">
                    {hit.score.toFixed(3)}
                  </span>
                </div>
                <p className="mt-1 break-words text-xs text-muted">{hit.reason}</p>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
