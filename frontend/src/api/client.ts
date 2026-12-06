import type {
  Analytics,
  Conflict,
  GraphPayload,
  HealthResponse,
  IngestionResult,
  Memory,
  NewMemoryRequest,
  Page,
  RejectedClaim,
  Revision,
  SearchResponse,
  TimelineEvent,
} from "./types";

const STORAGE_KEY = "memorymesh.api_base";
const USER_KEY = "memorymesh.user";

/**
 * Empty string means "same origin" — in development Vite proxies /api to the
 * backend, which avoids CORS entirely. Set VITE_API_BASE (or override in
 * Settings) to point the dashboard at a backend on another host/port.
 */
export function getApiBase(): string {
  const saved = localStorage.getItem(STORAGE_KEY);
  const fromEnv = import.meta.env.VITE_API_BASE as string | undefined;
  const base = saved ?? fromEnv ?? "";
  return base.replace(/\/+$/, "");
}

export function setApiBase(base: string) {
  localStorage.setItem(STORAGE_KEY, base.trim().replace(/\/+$/, ""));
}

export function resetApiBase() {
  localStorage.removeItem(STORAGE_KEY);
}

/** Human-readable target for display purposes. */
export function describeApiBase(): string {
  const base = getApiBase();
  return base || `${window.location.origin} (proxied to backend)`;
}

export function getUserId(): string {
  return localStorage.getItem(USER_KEY) ?? "demo";
}

export function setUserId(id: string) {
  localStorage.setItem(USER_KEY, id.trim() || "demo");
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  headers.set("X-User-Id", getUserId());
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  let res: Response;
  try {
    res = await fetch(`${getApiBase()}${path}`, { ...init, headers });
  } catch {
    throw new ApiError(
      0,
      `Cannot reach the MemoryMesh API at ${describeApiBase()}. Start the backend (uvicorn app.main:app --port 8000) or change the address in Settings.`,
    );
  }

  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (typeof body?.detail === "string") detail = body.detail;
      else if (body?.detail) detail = JSON.stringify(body.detail);
    } catch {
      /* keep the status text */
    }
    throw new ApiError(res.status, detail);
  }

  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

type Params = Record<string, string | number | boolean | undefined | null>;

const qs = (params: Params) => {
  const sp = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
  });
  const s = sp.toString();
  return s ? `?${s}` : "";
};

export const api = {
  health: () => request<HealthResponse>("/api/health"),
  analytics: () => request<Analytics>("/api/analytics"),

  listMemories: (params: Params) => request<Page<Memory>>(`/api/memories${qs(params)}`),
  memory: (id: string) => request<Memory>(`/api/memories/${encodeURIComponent(id)}`),
  memoryHistory: (id: string) =>
    request<{ memory_id: string; revisions: Revision[] }>(
      `/api/memories/${encodeURIComponent(id)}/history`,
    ),
  entities: () => request<{ entities: string[] }>("/api/memories/entities"),
  timeline: (params: Params) =>
    request<{ events: TimelineEvent[] }>(`/api/memories/timeline${qs(params)}`),
  rejected: (limit = 100) =>
    request<{ rejected_claims: RejectedClaim[] }>(`/api/memories/rejected${qs({ limit })}`),

  createMemory: (body: NewMemoryRequest) =>
    request<IngestionResult>("/api/memories", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  search: (body: {
    query: string;
    entity?: string;
    attribute?: string;
    context?: string;
    as_of?: string;
    include_historical?: boolean;
    top_k?: number;
  }) =>
    request<SearchResponse>("/api/memories/search", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  listConflicts: (params: Params) => request<Page<Conflict>>(`/api/conflicts${qs(params)}`),
  conflict: (id: string) => request<Conflict>(`/api/conflicts/${encodeURIComponent(id)}`),
  resolveConflict: (id: string, body: { decision: string; resolved_by?: string; note?: string }) =>
    request<Record<string, unknown>>(`/api/conflicts/${encodeURIComponent(id)}/resolve`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  graph: (params: Params) => request<GraphPayload>(`/api/graph${qs(params)}`),
  reconcile: () => request<Record<string, unknown>>("/api/reconcile", { method: "POST" }),
};
