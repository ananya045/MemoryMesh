import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { IngestionResult, SourceInput } from "../api/types";
import {
  DecisionPill,
  ErrorBanner,
  Field,
  Meter,
  SectionCard,
  Spinner,
  StatusPill,
  Tag,
} from "../components/ui";
import { IconArrowRight, IconCheck, IconPlus, IconSpark } from "../components/icons";
import { cn } from "../lib/cn";
import { fromDateTimeLocal, toDateTimeLocal } from "../lib/format";

const SOURCE_TYPES = [
  "user",
  "documentation",
  "ticket",
  "monitoring",
  "api",
  "llm",
  "unknown",
];

const CATEGORIES = [
  "fact",
  "infrastructure",
  "configuration",
  "project",
  "preference",
  "relationship",
  "event",
  "other",
];

const PIPELINE = [
  "extract_memory",
  "validate_memory",
  "retrieve_related_memories",
  "detect_conflicts",
  "evaluate_temporal_validity",
  "evaluate_provenance",
  "resolve_conflict",
  "update_memory_graph",
  "persist_memory",
  "index_memory",
];

const EXAMPLES: { label: string; text: string; source: Partial<SourceInput> }[] = [
  {
    label: "Replacement",
    text: "Server A migrated to Python 3.12",
    source: { source_name: "Deploy log", source_type: "monitoring", reliability: 0.9, verified: true },
  },
  {
    label: "Coexistence",
    text: "Development uses MySQL",
    source: { source_name: "Dev lead", source_type: "user", reliability: 0.7 },
  },
  {
    label: "Correction",
    text: "The corrected deadline of Project Atlas is December 15",
    source: { source_name: "PMO", source_type: "ticket", reliability: 0.8 },
  },
  {
    label: "Low-credibility claim",
    text: "Server A uses Python 4.0",
    source: { source_name: "unknown", source_type: "unknown", reliability: 0.1 },
  },
  {
    label: "Equal-credibility clash",
    text: "Billing Service uses Java 21",
    source: { source_name: "Team B", source_type: "ticket", reliability: 0.72 },
  },
  {
    label: "Late-arriving fact",
    text: "Cache Cluster migrated to Redis 7 last month",
    source: { source_name: "Change ticket", source_type: "ticket", reliability: 0.85 },
  },
];

interface FormState {
  text: string;
  entity: string;
  attribute: string;
  value: string;
  context: string;
  category: string;
  confidence: number;
  validFrom: string;
  validUntil: string;
  sourceName: string;
  sourceType: string;
  sourceUrl: string;
  reliability: number;
  verified: boolean;
  evidence: string;
  advanced: boolean;
}

const initialForm: FormState = {
  text: "",
  entity: "",
  attribute: "",
  value: "",
  context: "",
  category: "fact",
  confidence: 0.7,
  validFrom: "",
  validUntil: "",
  sourceName: "console",
  sourceType: "user",
  sourceUrl: "",
  reliability: 0.7,
  verified: false,
  evidence: "",
  advanced: false,
};

export default function AddMemory() {
  const [form, setForm] = useState<FormState>(initialForm);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<IngestionResult | null>(null);

  const set = <K extends keyof FormState>(key: K, value: FormState[K]) =>
    setForm((f) => ({ ...f, [key]: value }));

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const source: SourceInput = {
        source_name: form.sourceName.trim() || "console",
        source_type: form.sourceType,
        source_url: form.sourceUrl.trim() || null,
        reliability: form.reliability,
        verified: form.verified,
        evidence: form.evidence.trim() || null,
      };
      const res = await api.createMemory({
        text: form.text.trim() || undefined,
        entity: form.entity.trim() || undefined,
        attribute: form.attribute.trim() || undefined,
        value: form.value.trim() || undefined,
        context: form.context.trim() || undefined,
        category: form.advanced ? form.category : undefined,
        confidence: form.advanced ? form.confidence : undefined,
        valid_from: form.advanced ? fromDateTimeLocal(form.validFrom) : undefined,
        valid_until: form.advanced ? fromDateTimeLocal(form.validUntil) : undefined,
        source,
      });
      setResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const stageNodes = new Set((result?.stages ?? []).map((s) => s.node));

  return (
    <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
      <div className="space-y-4">
        <SectionCard
          title="Submit a statement"
          subtitle="Free-form text is structured by the extraction engine before anything is stored"
        >
          <form className="space-y-4" onSubmit={submit}>
            <Field label="Statement" hint="e.g. “Server A migrated to Python 3.12”.">
              <textarea
                className="field min-h-[88px] resize-y"
                placeholder="What is true now?"
                value={form.text}
                onChange={(e) => set("text", e.target.value)}
              />
            </Field>

            <div className="flex flex-wrap items-center gap-2">
              <span className="label">Try a scenario</span>
              {EXAMPLES.map((ex) => (
                <button
                  key={ex.label}
                  type="button"
                  className="chip border-line bg-raised px-2 py-1 text-2xs text-muted hover:border-accent/50 hover:text-ink"
                  onClick={() =>
                    setForm((f) => ({
                      ...f,
                      text: ex.text,
                      sourceName: ex.source.source_name ?? f.sourceName,
                      sourceType: ex.source.source_type ?? f.sourceType,
                      reliability: ex.source.reliability ?? f.reliability,
                      verified: ex.source.verified ?? f.verified,
                    }))
                  }
                >
                  {ex.label}
                </button>
              ))}
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Source name">
                <input
                  className="field"
                  value={form.sourceName}
                  onChange={(e) => set("sourceName", e.target.value)}
                  placeholder="Infra wiki"
                />
              </Field>
              <Field label="Source type">
                <select
                  className="field"
                  value={form.sourceType}
                  onChange={(e) => set("sourceType", e.target.value)}
                >
                  {SOURCE_TYPES.map((t) => (
                    <option key={t} value={t}>
                      {t}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label={`Source reliability · ${Math.round(form.reliability * 100)}%`}>
                <input
                  type="range"
                  min={0}
                  max={1}
                  step={0.05}
                  className="w-full accent-[var(--c-accent)]"
                  value={form.reliability}
                  onChange={(e) => set("reliability", Number(e.target.value))}
                />
              </Field>
              <label className="flex items-center gap-2 self-end pb-2 text-xs text-muted">
                <input
                  type="checkbox"
                  className="h-3.5 w-3.5 accent-[var(--c-accent)]"
                  checked={form.verified}
                  onChange={(e) => set("verified", e.target.checked)}
                />
                Independently verified
              </label>
            </div>

            <Field label="Evidence" hint="Quote, ticket id or document reference.">
              <input
                className="field"
                value={form.evidence}
                onChange={(e) => set("evidence", e.target.value)}
                placeholder="deploy #8841"
              />
            </Field>

            <button
              type="button"
              className="text-2xs text-accent hover:underline"
              onClick={() => set("advanced", !form.advanced)}
            >
              {form.advanced ? "Hide" : "Show"} structured overrides
            </button>

            {form.advanced && (
              <div className="grid gap-3 rounded-md border border-dashed border-line p-3 sm:grid-cols-2">
                <p className="text-2xs text-faint sm:col-span-2">
                  Overrides bypass extraction for these fields — useful for deterministic demos.
                  Leave blank to let the engine infer them.
                </p>
                <Field label="Entity">
                  <input
                    className="field"
                    value={form.entity}
                    onChange={(e) => set("entity", e.target.value)}
                    placeholder="Server A"
                  />
                </Field>
                <Field label="Attribute">
                  <input
                    className="field"
                    value={form.attribute}
                    onChange={(e) => set("attribute", e.target.value)}
                    placeholder="python version"
                  />
                </Field>
                <Field label="Value" className="sm:col-span-2">
                  <input
                    className="field"
                    value={form.value}
                    onChange={(e) => set("value", e.target.value)}
                    placeholder="3.12"
                  />
                </Field>
                <Field label="Context">
                  <input
                    className="field"
                    value={form.context}
                    onChange={(e) => set("context", e.target.value)}
                    placeholder="production"
                  />
                </Field>
                <Field label="Category">
                  <select
                    className="field"
                    value={form.category}
                    onChange={(e) => set("category", e.target.value)}
                  >
                    {CATEGORIES.map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label={`Confidence · ${Math.round(form.confidence * 100)}%`} className="sm:col-span-2">
                  <input
                    type="range"
                    min={0}
                    max={1}
                    step={0.05}
                    className="w-full accent-[var(--c-accent)]"
                    value={form.confidence}
                    onChange={(e) => set("confidence", Number(e.target.value))}
                  />
                </Field>
                <Field label="Valid from">
                  <input
                    type="datetime-local"
                    className="field"
                    value={form.validFrom}
                    onChange={(e) => set("validFrom", e.target.value)}
                  />
                </Field>
                <Field label="Valid until">
                  <input
                    type="datetime-local"
                    className="field"
                    value={form.validUntil}
                    onChange={(e) => set("validUntil", e.target.value)}
                  />
                </Field>
                <button
                  type="button"
                  className="text-2xs text-accent hover:underline sm:col-span-2"
                  onClick={() => set("validFrom", toDateTimeLocal(new Date()))}
                >
                  set valid from = now
                </button>
              </div>
            )}

            {error && <ErrorBanner message={error} />}

            <div className="flex items-center gap-3">
              <button className="btn-primary" disabled={busy}>
                {busy ? <Spinner className="h-3.5 w-3.5" /> : <IconPlus size={14} />}
                {busy ? "Running workflow…" : "Store memory"}
              </button>
              <button
                type="button"
                className="btn-quiet text-xs"
                onClick={() => {
                  setForm(initialForm);
                  setResult(null);
                  setError(null);
                }}
              >
                Reset
              </button>
            </div>
          </form>
        </SectionCard>

        <SectionCard title="LangGraph pipeline" subtitle="Nodes executed for this ingestion">
          <ol className="grid gap-1.5 sm:grid-cols-2">
            {PIPELINE.map((node, i) => {
              const ran = stageNodes.has(node);
              return (
                <li
                  key={node}
                  className={cn(
                    "flex items-center gap-2 rounded-md border px-2.5 py-1.5 font-mono text-2xs transition",
                    ran
                      ? "border-accent/40 bg-accent-soft text-accent-ink"
                      : "border-line bg-raised text-faint",
                  )}
                >
                  <span className="w-4 shrink-0 text-right opacity-60">{i + 1}</span>
                  {ran ? <IconCheck size={11} /> : <span className="h-2 w-2 rounded-full bg-current opacity-30" />}
                  {node}
                </li>
              );
            })}
          </ol>
        </SectionCard>
      </div>

      <SectionCard
        title="Decision & audit trail"
        subtitle="What the resolver decided, and why"
        actions={
          result ? (
            <span className="font-mono text-2xs text-faint">{result.request_id}</span>
          ) : undefined
        }
      >
        {busy && !result ? (
          <div className="flex items-center gap-2 py-10 text-sm text-muted">
            <Spinner /> running extraction, retrieval, conflict detection and resolution…
          </div>
        ) : !result ? (
          <div className="space-y-3 py-6 text-sm text-muted">
            <p>Submit a statement to see the full decision record.</p>
            <ul className="space-y-2 text-xs">
              {[
                "The decision (REPLACE / MODIFY / COEXIST / REJECT / PENDING_REVIEW) with its explanation.",
                "The structured claim the extraction engine produced.",
                "Which related memories were retrieved and compared.",
                "Every conflict signal that was detected.",
                "The memory that was created, and any memories that became historical.",
              ].map((t) => (
                <li key={t} className="flex gap-2">
                  <IconArrowRight size={12} className="mt-0.5 shrink-0 text-faint" />
                  {t}
                </li>
              ))}
            </ul>
          </div>
        ) : (
          <div className="space-y-4">
            <div className="card p-4">
              <div className="flex flex-wrap items-center gap-2">
                <DecisionPill decision={result.decision} />
                <StatusPill status={result.memory?.status ?? "unknown"} />
                {result.idempotent_replay && <Tag>idempotent replay</Tag>}
                {result.memory && (
                  <Link
                    to={`/memories?focus=${encodeURIComponent(result.memory.id)}`}
                    className="ml-auto text-2xs text-accent hover:underline"
                  >
                    Inspect memory
                  </Link>
                )}
              </div>
              <p className="mt-2.5 text-sm leading-relaxed">{result.explanation}</p>
            </div>

            {result.memory && (
              <div className="card p-4">
                <div className="label">Stored memory</div>
                <p className="mt-1.5 text-base font-medium">
                  {result.memory.entity}
                  <span className="mx-1.5 text-faint">·</span>
                  {result.memory.attribute}
                  <span className="mx-1.5 text-faint">=</span>
                  <span className="text-accent">{result.memory.value}</span>
                </p>
                {result.memory.context && (
                  <p className="mt-1 text-xs text-muted">context: {result.memory.context}</p>
                )}
                <div className="mt-3 flex flex-wrap items-center gap-3 text-2xs text-faint">
                  <Meter value={result.memory.confidence} label={`conf ${Math.round(result.memory.confidence * 100)}%`} />
                  <Meter
                    value={result.memory.source_reliability}
                    label={`rel ${Math.round(result.memory.source_reliability * 100)}%`}
                  />
                  <span>
                    {result.memory.source_name} · {result.memory.source_type}
                  </span>
                  <span className="font-mono">{result.memory.id}</span>
                </div>
              </div>
            )}

            {result.extracted && (
              <div className="card overflow-hidden">
                <div className="flex items-center gap-2 border-b border-line px-4 py-2.5">
                  <div className="label">
                    <IconSpark size={11} className="mr-1 inline" />
                    Extracted claim
                  </div>
                </div>
                <dl className="divide-y divide-line">
                  {Object.entries(result.extracted).map(([k, v]) => (
                    <div key={k} className="flex items-start justify-between gap-3 px-4 py-1.5">
                      <dt className="shrink-0 font-mono text-2xs text-faint">{k}</dt>
                      <dd className="min-w-0 break-words text-right text-xs">
                        {formatValue(v)}
                      </dd>
                    </div>
                  ))}
                </dl>
              </div>
            )}

            {result.conflicts.length > 0 && (
              <div className="card overflow-hidden">
                <div className="border-b border-line px-4 py-2.5">
                  <div className="label">Conflicts detected ({result.conflicts.length})</div>
                </div>
                <ul className="divide-y divide-line">
                  {result.conflicts.map((c) => (
                    <li key={c.id} className="px-4 py-3">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-xs font-medium">{c.entity}</span>
                        <span className="text-2xs text-faint">{c.attribute}</span>
                        <DecisionPill decision={c.decision} />
                        <StatusPill status={c.review_status} />
                      </div>
                      <p className="mt-1 text-xs text-muted">{c.explanation}</p>
                      <div className="mt-1.5 flex flex-wrap gap-1">
                        {c.conflict_types.map((t) => (
                          <Tag key={t}>{t.replace(/_/g, " ")}</Tag>
                        ))}
                        <Tag className="font-mono">sim {c.similarity.toFixed(2)}</Tag>
                      </div>
                    </li>
                  ))}
                </ul>
                {result.conflicts.some((c) => c.review_status === "open") && (
                  <div className="border-t border-line px-4 py-3">
                    <Link to="/conflicts" className="btn-primary text-sm">
                      Review in Conflict Center <IconArrowRight size={13} />
                    </Link>
                  </div>
                )}
              </div>
            )}

            {result.affected_memory_ids.length > 0 && (
              <div className="card p-4">
                <div className="label">Affected memories</div>
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {result.affected_memory_ids.map((id) => (
                    <Link
                      key={id}
                      to={`/memories?focus=${encodeURIComponent(id)}`}
                      className="chip border-line bg-raised font-mono text-muted hover:border-accent/50 hover:text-ink"
                    >
                      {id}
                    </Link>
                  ))}
                </div>
              </div>
            )}

            {result.warnings.length > 0 && (
              <div className="rounded-md border border-amber-300/50 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200">
                <ul className="list-disc space-y-1 pl-4">
                  {result.warnings.map((w, i) => (
                    <li key={i}>{w}</li>
                  ))}
                </ul>
              </div>
            )}

            {result.stages.length > 0 && (
              <div className="card overflow-hidden">
                <div className="border-b border-line px-4 py-2.5">
                  <div className="label">Stage log ({result.stages.length})</div>
                </div>
                <ol className="divide-y divide-line">
                  {result.stages.map((s, i) => (
                    <li key={i} className="px-4 py-2">
                      <div className="flex items-center gap-2">
                        <span className="w-4 font-mono text-2xs text-faint">{i + 1}</span>
                        <span className="font-mono text-xs">{s.node}</span>
                        {s.at && (
                          <span className="ml-auto font-mono text-2xs text-faint">
                            {s.at.slice(11, 23)}
                          </span>
                        )}
                      </div>
                      {s.detail && Object.keys(s.detail).length > 0 && (
                        <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-all pl-6 font-mono text-2xs text-muted">
                          {JSON.stringify(s.detail, null, 1)}
                        </pre>
                      )}
                    </li>
                  ))}
                </ol>
              </div>
            )}
          </div>
        )}
      </SectionCard>
    </div>
  );
}

function formatValue(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "boolean") return v ? "yes" : "no";
  if (typeof v === "number") return String(v);
  if (typeof v === "string") return v || "—";
  if (Array.isArray(v)) return v.length ? v.join(", ") : "—";
  try {
    return JSON.stringify(v);
  } catch {
    return String(v);
  }
}
