import type {
  ActionLogItem,
  AutomationJob,
  AutonomyPayload,
  Fact,
  HealthPayload,
  HitlItem,
  ProfilePayload,
  Scenario,
  SearchResult,
  SessionInfo,
  SettingsPayload,
  ToolInfo,
  RequestState,
} from "./types";
import type { StateSnapshot } from "./eventStream";

declare global {
  interface Window {
    __LYCI_TOKEN__?: string;
  }
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export const runtimeToken = (): string => {
  if (typeof window === "undefined") return "";
  return window.__LYCI_TOKEN__ || "";
};

function headers(json: boolean): Record<string, string> {
  const result: Record<string, string> = { Accept: "application/json" };
  if (json) result["Content-Type"] = "application/json";
  const token = runtimeToken();
  if (token) result["X-Lyci-Token"] = token;
  return result;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, { ...init, headers: { ...headers(true), ...(init.headers || {}) } });
  } catch (error) {
    throw new ApiError(0, `Backend недоступен: ${(error as Error).message}`);
  }
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      if (typeof body?.detail === "string") detail = body.detail;
      else if (body?.detail) detail = JSON.stringify(body.detail);
    } catch {
      /* тело не JSON — оставляем статус */
    }
    throw new ApiError(response.status, detail);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

const get = <T>(path: string) => request<T>(path);
const post = <T>(path: string, body?: unknown) =>
  request<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
const put = <T>(path: string, body: unknown) =>
  request<T>(path, { method: "PUT", body: JSON.stringify(body) });
const patch = <T>(path: string, body: unknown) =>
  request<T>(path, { method: "PATCH", body: JSON.stringify(body) });
const del = <T>(path: string) => request<T>(path, { method: "DELETE" });

export const api = {
  health: () => get<HealthPayload>("/api/health"),
  state: async (signal: AbortSignal): Promise<StateSnapshot> => {
    const init = { signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]), cache: "no-store" as const };
    try {
      return await request<StateSnapshot>("/api/state", init);
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 401) throw error;
      // A restarted backend has a new token. Read its same-origin bootstrap
      // without navigating away or losing the user's draft. Never execute HTML.
      const response = await fetch("/", init);
      if (!response.ok) throw error;
      const match = (await response.text()).match(/window\.__LYCI_TOKEN__=("(?:[^"\\]|\\.)*");/);
      if (!match) throw error;
      const token: unknown = JSON.parse(match[1]);
      if (typeof token !== "string" || !token) throw error;
      window.__LYCI_TOKEN__ = token;
      return request<StateSnapshot>("/api/state", init);
    }
  },

  // чат
  history: (limit = 50) => get<{ items: { role: string; text: string }[] }>(`/api/chat/history?limit=${limit}`),
  turn: (text: string, request_id: string) =>
    post<RequestState & { reply: string }>("/api/chat/turn", { text, request_id }),
  cancelTurn: (id: string) => post<RequestState>(`/api/chat/requests/${encodeURIComponent(id)}/cancel`),
  requestState: (id: string, signal?: AbortSignal) => request<RequestState>(
    `/api/chat/requests/${encodeURIComponent(id)}`, {
      signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(10000)]) : AbortSignal.timeout(10000),
      cache: "no-store",
    }),
  newDialogue: () => post<{ ok: boolean }>("/api/chat/new"),
  rate: (rating: number) => post<{ ok: boolean }>("/api/chat/rate", { rating }),
  listen: (request_id = crypto.randomUUID()) => post<RequestState & { ok: boolean }>("/api/mic/listen", { request_id }),
  stopSpeech: () => post<{ ok: boolean }>("/api/voice/stop"),

  // сессии
  sessions: () => get<{ items: SessionInfo[] }>("/api/sessions"),
  session: (id: string) =>
    get<{ id: string; date: string; messages: { role: "user" | "assistant"; text: string; ts?: string }[] }>(
      `/api/sessions/${encodeURIComponent(id)}`,
    ),

  // настройки
  settings: () => get<SettingsPayload>("/api/settings"),
  saveModel: (body: Record<string, unknown>) => put<SettingsPayload["model"]>("/api/settings/model", body),
  saveVoice: (body: Record<string, unknown>) => put<SettingsPayload["voice"]>("/api/settings/voice", body),
  saveSearch: (body: Record<string, unknown>) => put<SettingsPayload["search"]>("/api/settings/search", body),
  saveGeneral: (body: Record<string, unknown>) => put<SettingsPayload["general"]>("/api/settings/general", body),
  models: () => get<{ models: string[]; source: string; error?: string }>("/api/models"),
  testModel: () => post<{ ok: boolean; latency_ms?: number; models?: number; error?: string }>("/api/models/test"),
  testVoice: (text: string) => post<{ ok: boolean }>("/api/voice/test", { text }),

  // память
  facts: (params: { query?: string; subject?: string; scope?: string; limit?: number; offset?: number }) => {
    const search = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== "") search.set(key, String(value));
    });
    return get<{ items: Fact[]; total: number }>(`/api/memory/facts?${search.toString()}`);
  },
  searchFacts: (query: string) =>
    get<{ items: Fact[]; mode: string }>(`/api/memory/search?query=${encodeURIComponent(query)}`),
  addFact: (body: { fact: string; subject: string; confidence: number }) =>
    post<{ item: Fact }>("/api/memory/facts", body),
  updateFact: (id: number, body: { fact?: string; subject?: string; confidence?: number }) =>
    patch<{ item: Fact }>(`/api/memory/facts/${id}`, body),
  deleteFact: (id: number) => del<{ ok: boolean }>(`/api/memory/facts/${id}`),
  categories: () => get<{ items: { subject: string; count: number }[] }>("/api/memory/categories"),
  sources: () => get<Record<string, unknown>>("/api/memory/sources"),
  profile: () => get<ProfilePayload>("/api/memory/profile"),
  wiki: (query = "") => get<{ items: Record<string, unknown>[] }>(`/api/memory/wiki?query=${encodeURIComponent(query)}`),
  timeline: (limit = 40) => get<{ items: Record<string, unknown>[] }>(`/api/memory/timeline?limit=${limit}`),
  episodes: (limit = 30) => get<{ items: Record<string, unknown>[] }>(`/api/memory/episodes?limit=${limit}`),
  legacyFacts: (scope: "user" | "lucy") => get<{ items: Fact[] }>(`/api/memory/legacy/${scope}`),
  addLegacyFact: (scope: "user" | "lucy", fact: string) =>
    post<{ ok: boolean; count: number }>("/api/memory/legacy", { scope, fact }),
  updateLegacyFact: (scope: "user" | "lucy", index: number, fact: string) =>
    put<{ ok: boolean }>(`/api/memory/legacy/${scope}/${index}`, { fact }),
  deleteLegacyFact: (scope: "user" | "lucy", index: number) =>
    del<{ ok: boolean; count: number }>(`/api/memory/legacy/${scope}/${index}`),

  // веб-поиск
  searchStatus: () =>
    get<{ enabled: boolean; provider: string; chain: string[]; last: { query: string; results: unknown[] } | null }>(
      "/api/search/status",
    ),
  search: (query: string, maxResults = 5) =>
    post<SearchResult>("/api/search/query", { query, max_results: maxResults }),
  searchHistory: () =>
    get<{ items: { id: number; query: string; status: string; created_at: string; results: number }[] }>(
      "/api/search/history",
    ),

  // автоматизация
  jobs: () => get<{ items: AutomationJob[] }>("/api/automation/jobs"),
  autonomy: () => get<AutonomyPayload>("/api/automation/autonomy"),
  setAutonomy: (level: number, daily_budget: number) =>
    put<AutonomyPayload>("/api/automation/autonomy", { level, daily_budget }),
  fire: (trigger: string) => post<{ ok: boolean }>(`/api/automation/fire/${trigger}`),
  actions: (limit = 50, offset = 0) =>
    get<{ items: ActionLogItem[] }>(`/api/automation/actions?limit=${limit}&offset=${offset}`),
  hitl: (status = "") => get<{ items: HitlItem[] }>(`/api/automation/hitl?status=${encodeURIComponent(status)}`),
  actionTrace: (id: string) => get<import("./types").ActionTracePayload>(`/api/automation/actions/${encodeURIComponent(id)}/trace`),
  resolveHitl: (id: number, approved: boolean) =>
    post<Record<string, unknown>>(`/api/automation/hitl/${id}`, { approved }),

  // инструменты и сценарии
  tools: () => get<{ items: ToolInfo[] }>("/api/tools"),
  scenarios: () => get<{ items: Scenario[] }>("/api/scenarios"),
  saveScenario: (body: Scenario) => post<Scenario>("/api/scenarios", body),
  deleteScenario: (id: string) => del<{ ok: boolean }>(`/api/scenarios/${encodeURIComponent(id)}`),

  confirm: (id: string, approved: boolean) => post<{ ok: boolean }>(`/api/confirm/${id}`, { approved }),
};

export function wsUrl(session: string, after: number): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const token = runtimeToken();
  const query = new URLSearchParams({ session_id: session, after: String(after) });
  if (token) query.set("token", token);
  return `${scheme}://${location.host}/ws?${query}`;
}
