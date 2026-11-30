export type ThemeId =
  | "aurora"
  | "obsidian"
  | "daylight"
  | "terminal"
  | "sakura"
  | "graphite";

export interface ChatMessage {
  request_id?: string;
  id: string;
  role: "user" | "assistant" | "system";
  text: string;
  ts?: string;
  source?: "chat" | "proactive" | "realtime";
  rating?: number | null;
}

export interface RequestState {
  request_id: string;
  state: "submitting" | "running" | "cancelling" | "completed" | "cancelled" | "failed" | "interrupted";
  source?: string;
  turn_id?: number;
  duration_ms?: number | null;
  cancel_reason?: string | null;
  recovery_reason?: string | null;
  actions?: { action_id: string; action: string; state: "running" | "completed" | "failed" | "unknown" }[];
  reply?: string;
}

export type ChainStatus = "running" | "ok" | "error" | "info";

export interface ChainStep {
  id: string;
  title: string;
  detail?: string;
  ts: string;
  status: ChainStatus;
  kind: string;
}

export interface HealthPayload {
  ok: boolean;
  version: string;
  assistant: string;
  uptime_s: number;
  llm: {
    provider: string;
    label: string;
    model: string;
    temperature: number;
    key_set: boolean;
    fallback: boolean;
  };
  database: { connected: boolean; error: string };
  proactive: { enabled: boolean; error: string };
  realtime: { enabled: boolean; running: boolean };
  voice: { tts: string; tts_enabled: boolean; stt: string };
  web: { enabled: boolean };
  ws_clients: number;
}

export interface ModelSettingsData {
  llm_provider: string;
  provider_label: string;
  model: string;
  qwen_base_url: string;
  qwen_api_key_set: boolean;
  api_key_set: boolean;
  opencode_cli_path: string;
  temperature: number;
  max_tokens: number;
  timeout: number;
  verify_ssl: boolean;
  fallback_enabled: boolean;
  llama_autostart: boolean;
  llama_server_dir: string;
  llama_model_path: string;
  llama_port: number;
  system_prompt: string;
}

export interface VoiceData {
  tts_engine: string;
  tts_enabled: boolean;
  edge_tts_voice: string;
  edge_tts_rate: string;
  tts_volume: number;
  tts_silero_speed: number;
  silero_speaker: string;
  xtts_reference_wav: string;
  stt_language: string;
  stt_listen_timeout: number;
  stt_phrase_limit: number;
}

export interface SearchData {
  web_tools_enabled: boolean;
  chain: string[];
}

export interface GeneralData {
  file_tools_enabled: boolean;
  system_tools_enabled: boolean;
  scenarios_enabled: boolean;
  realtime_enabled: boolean;
  realtime_vision_enabled: boolean;
  realtime_ocr_enabled: boolean;
  realtime_vlm_enabled: boolean;
  realtime_audio_device: string;
}

export interface Catalog {
  providers: Record<string, string>;
  models: Record<string, string[]>;
  tts_engines: Record<string, string>;
  tts_voices: Record<string, string>;
  silero_speakers: Record<string, string>;
  stt_engines: Record<string, string>;
}

export interface SettingsPayload {
  model: ModelSettingsData;
  voice: VoiceData;
  search: SearchData;
  general: GeneralData;
  catalog: Catalog;
}

export interface SessionInfo {
  id: string;
  date: string;
  messages: number;
  preview: string;
  last_time: string;
  size: number;
}

export interface ArchivedMessage {
  role: "user" | "assistant";
  text: string;
  ts?: string;
}

export interface Fact {
  id: number | string;
  subject: string;
  fact: string;
  confidence: number;
  source: string;
  times_seen: number;
  first_seen_at?: string;
  last_seen_at?: string;
  scope: "postgres" | "legacy_user" | "legacy_lucy";
  index?: number;
  similarity?: number;
}

export interface ProfilePayload {
  user: {
    id: number;
    name: string;
    locale: string;
    autonomy_level: number;
    timezone: string;
    created_at: string;
  } | null;
  counts: { facts: number; goals: number; episodes: number };
  legacy_facts: { scope: string; index: number; fact: string }[];
  assistant_name: string;
}

export interface MemoryStats {
  [key: string]: unknown;
}

export interface WikiFact {
  [key: string]: unknown;
}

export interface TimelineEntry {
  [key: string]: unknown;
}

export interface ScenarioActionData {
  type: string;
  url?: string;
  target?: string;
  path?: string;
  source?: string;
  destination?: string;
  text?: string;
}

export interface Scenario {
  id: string;
  name: string;
  enabled: boolean;
  triggers: string[];
  memory: string;
  actions: ScenarioActionData[];
}

export interface ToolInfo {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
  risk: boolean;
}

export interface SearchResultItem {
  title: string;
  url: string;
  snippet: string;
}

export interface SearchResult {
  ok: boolean;
  query: string;
  results: SearchResultItem[];
  message?: string;
}

export interface AutomationJob {
  id: string;
  name: string;
  next_run: string | null;
  trigger: string;
}

export interface ActionLogItem {
  action_id?: string | null;
  correlation_id?: string | null;
  execution_state?: string | null;
  id: number;
  goal_id: number | null;
  mode: string;
  action_type: string;
  params: Record<string, unknown>;
  result: Record<string, unknown>;
  status: string;
  error: string | null;
  is_proactive: boolean;
  created_at: string;
}

export interface HitlItem {
  action_id?: string | null;
  correlation_id?: string | null;
  id: number;
  action_type: string;
  params: Record<string, unknown>;
  reason: string;
  status: string;
  created_at: string;
  resolved_at: string | null;
}

export interface ActionTracePayload {
  action: { action_type: string; state: string; correlation_id: string;
    events: { kind: string; created_at: string; approval_id?: number | null }[] } | null;
  local: { actions: { state: string }[]; approvals: { approval_id: string; state: string }[];
    events: { kind: string; created_at: string }[] };
}

export interface AutonomyPayload {
  level: number;
  daily_budget: number;
  staleness_days: number;
  risk_action_types: string[];
}

export interface LocalNote {
  id: string;
  title: string;
  body: string;
  createdAt: string;
  updatedAt: string;
}

export interface LocalProject {
  id: string;
  name: string;
  description: string;
  color: string;
  createdAt: string;
  updatedAt: string;
}

export interface PinnedItem {
  id: string;
  kind: "note" | "project" | "session" | "message";
  targetId: string;
  label: string;
  hint?: string;
  createdAt: string;
}

export interface ConfirmRequest {
  expires_at?: number;
  id: string;
  action: string;
  target: string;
  preview: string;
}
