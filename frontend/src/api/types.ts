export type MemoryStatus =
  | "active"
  | "historical"
  | "superseded"
  | "rejected"
  | "pending_review"
  | "deleted";

export type Decision =
  | "REPLACE"
  | "MODIFY"
  | "COEXIST"
  | "REJECT"
  | "PENDING_REVIEW";

export interface Memory {
  id: string;
  user_id: string;
  entity: string;
  entity_id: string;
  attribute: string;
  value: string;
  context?: string | null;
  category: string;
  status: MemoryStatus;
  verification_status: string;
  confidence: number;
  valid_from?: string | null;
  valid_until?: string | null;
  recorded_at: string;
  updated_at: string;
  source_name: string;
  source_type: string;
  source_url?: string | null;
  source_reliability: number;
  evidence?: string | null;
  revision: number;
  supersedes_id?: string | null;
  superseded_by_id?: string | null;
  derived_from_id?: string | null;
  text: string;
  is_transition: boolean;
  is_correction: boolean;
  last_decision?: string | null;
  last_explanation?: string | null;
}

export interface Page<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export interface ConflictSignal {
  conflict_type: string;
  severity: number;
  detail: string;
  deterministic: boolean;
}

export interface Conflict {
  id: string;
  user_id: string;
  new_memory_id?: string | null;
  existing_memory_id?: string | null;
  new_value: string;
  existing_value: string;
  entity: string;
  attribute: string;
  conflict_types: string[];
  signals: ConflictSignal[];
  similarity: number;
  explanation: string;
  decision?: Decision | null;
  decision_explanation?: string | null;
  new_reliability: number;
  existing_reliability: number;
  review_status: "open" | "approved" | "rejected" | "dismissed";
  created_at: string;
  resolved_at?: string | null;
  resolved_by?: string | null;
  existing_memory?: Memory | null;
}

export interface TimelineEvent {
  id: number;
  event_type: string;
  summary: string;
  memory_id?: string | null;
  entity?: string | null;
  attribute?: string | null;
  decision?: string | null;
  valid_from?: string | null;
  valid_until?: string | null;
  recorded_at: string;
  payload: Record<string, unknown>;
}

export interface RejectedClaim {
  id: string;
  entity: string;
  attribute: string;
  value: string;
  context?: string | null;
  reason: string;
  source_name: string;
  source_type: string;
  source_reliability: number;
  blocked_memory_id?: string | null;
  raw_text?: string | null;
  created_at: string;
}

export interface Revision {
  revision: number;
  action: string;
  decision?: string | null;
  explanation?: string | null;
  actor?: string | null;
  created_at: string;
  snapshot?: Record<string, unknown>;
}

export interface Analytics {
  total_memories: number;
  active_memories: number;
  historical_memories: number;
  pending_review: number;
  rejected_memories: number;
  total_conflicts: number;
  open_conflicts: number;
  rejected_claims: number;
  revisions: number;
  entities: number;
  verified_memories: number;
  avg_confidence: number;
  avg_source_reliability: number;
  by_status: Record<string, number>;
  by_category: Record<string, number>;
  by_source_type: Record<string, number>;
  by_decision: Record<string, number>;
  timeline: { date: string; count: number }[];
  vector_backend?: string;
  graph_backend?: string;
  llm_provider?: string;
  embedding_provider?: string;
}

export interface GraphNodeDto {
  id: string;
  label: string;
  type: string;
  properties: Record<string, unknown>;
}

export interface GraphEdgeDto {
  id: string;
  source: string;
  target: string;
  type: string;
  properties: Record<string, unknown>;
}

export interface GraphPayload {
  nodes: GraphNodeDto[];
  edges: GraphEdgeDto[];
}

export interface RetrievedMemory {
  memory: Memory;
  score: number;
  reason: string;
  temporal_state: string;
  duplicate_count: number;
}

export type AnswerStatus =
  | "confirmed"
  | "pending_verification"
  | "conflicting"
  | "historical"
  | "no_evidence";

export interface EvidenceGroup {
  entity: string;
  attribute: string;
  value: string;
  context?: string | null;
  status: MemoryStatus;
  temporal_state: string;
  last_decision?: string | null;
  score: number;
  sources: string[];
  best_reliability: number;
  record_count: number;
  duplicate_records: number;
  memory_ids: string[];
  primary_memory_id?: string | null;
}

export interface SearchResponse {
  query: string;
  as_of?: string | null;
  results: RetrievedMemory[];
  answer?: string | null;
  uncertainty?: string | null;
  used_llm: boolean;
  total_candidates: number;
  answer_status: AnswerStatus;
  answer_value?: string | null;
  answer_entity?: string | null;
  answer_attribute?: string | null;
  evidence: EvidenceGroup[];
  has_open_conflict: boolean;
  open_conflict_ids: string[];
}

export interface HealthResponse {
  status: string;
  version: string;
  environment: string;
  llm_provider: string;
  embedding_provider: string;
  checks: Record<string, { ok: boolean; detail?: string }>;
}

export interface Stage {
  node: string;
  at?: string;
  detail?: Record<string, unknown>;
}

export interface IngestionResult {
  request_id: string;
  idempotent_replay: boolean;
  decision: Decision;
  explanation: string;
  memory?: Memory | null;
  affected_memory_ids: string[];
  conflicts: Conflict[];
  extracted?: Record<string, unknown> | null;
  validation?: Record<string, unknown> | null;
  retrieval_summary: Record<string, unknown>;
  stages: Stage[];
  warnings: string[];
}

export interface SourceInput {
  source_name: string;
  source_type: string;
  source_url?: string | null;
  reliability: number;
  verified: boolean;
  evidence?: string | null;
}

export interface NewMemoryRequest {
  text?: string;
  entity?: string;
  attribute?: string;
  value?: string;
  context?: string;
  category?: string;
  confidence?: number;
  valid_from?: string;
  valid_until?: string;
  source?: SourceInput;
  user_id?: string;
  idempotency_key?: string;
}
