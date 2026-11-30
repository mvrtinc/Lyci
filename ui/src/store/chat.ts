import { create } from "zustand";
import type { ChainStatus, ChainStep, ChatMessage, RequestState } from "../lib/types";
import type { StateSnapshot } from "../lib/eventStream";

type Connection = "connecting" | "online" | "offline";
type VoiceState = "idle" | "listening" | "speaking" | "thinking";

let counter = 0;
const nextId = (prefix: string) =>
  `${prefix}-${++counter}-${Math.random().toString(36).slice(2, 7)}`;

const now = () => new Date().toISOString();

interface ChatState {
  messages: ChatMessage[];
  chain: ChainStep[];
  busy: boolean;
  statusText: string;
  voiceState: VoiceState;
  connection: Connection;
  wsClients: number;
  pendingUserText: string | null;
  lastAssistantAt: number | null;
  activeRequest: RequestState | null;
  cancelledRequests: string[];
  finishedRequests: string[];

  setConnection: (connection: Connection) => void;
  setBusy: (busy: boolean) => void;
  setStatus: (text: string) => void;
  setVoiceState: (state: VoiceState) => void;
  setWsClients: (clients: number) => void;

  addOutgoingUser: (text: string, requestId?: string) => void;
  addServerUser: (text: string, requestId?: string) => void;
  applyRequest: (request: RequestState) => void;
  rejectOutgoing: (requestId: string) => void;
  addAssistant: (text: string, source?: ChatMessage["source"], ts?: string) => ChatMessage;
  ensureAssistant: (text: string) => void;
  loadHistory: (items: { role: string; text: string }[]) => void;
  restore: (snapshot: StateSnapshot) => void;
  rateMessage: (id: string, rating: number) => void;

  addChain: (step: Omit<ChainStep, "id" | "ts">) => string;
  resolveChain: (kind: string, status: ChainStatus, detail?: string) => void;
  clear: () => void;
}

export const useChatStore = create<ChatState>((set, get) => ({
  messages: [],
  chain: [],
  busy: false,
  statusText: "Готова",
  voiceState: "idle",
  connection: "connecting",
  wsClients: 0,
  pendingUserText: null,
  lastAssistantAt: null,
  activeRequest: null,
  cancelledRequests: [],
  finishedRequests: [],

  setConnection: (connection) => set({ connection }),
  setBusy: (busy) => set({ busy }),
  setStatus: (statusText) =>
    set((state) => {
      if (!statusText) return { statusText };
      const chain = [...state.chain];
      const last = chain[chain.length - 1];
      if (last && last.kind === "status" && last.status === "running") {
        chain[chain.length - 1] = { ...last, title: statusText };
      } else {
        chain.push({
          id: nextId("status"),
          kind: "status",
          title: statusText,
          ts: now(),
          status: "running",
        });
      }
      return { statusText, chain: chain.slice(-120) };
    }),
  setVoiceState: (voiceState) => set({ voiceState }),
  setWsClients: (wsClients) => set({ wsClients }),

  addOutgoingUser: (text, requestId) => {
    const message: ChatMessage = { id: nextId("u"), role: "user", text, ts: now(), source: "chat",
      request_id: requestId };
    set((state) => ({
      messages: [...state.messages, message],
      pendingUserText: text,
      busy: true,
      activeRequest: requestId ? { request_id: requestId, state: "submitting", source: "chat" } : null,
    }));
  },

  addServerUser: (text, requestId) => {
    const state = get();
    const pending = [...state.messages].reverse().find((item) => item.role === "user" && item.text === state.pendingUserText);
    if (state.pendingUserText === text && (!requestId || pending?.request_id === requestId)) {
      set({ pendingUserText: null });
      return;
    }
    const last = state.messages[state.messages.length - 1];
    if (last?.role === "user" && last.text === text) return;
    set({
      messages: [...state.messages, {
        id: nextId("u"), role: "user", text, ts: now(), source: "chat", request_id: requestId,
      }],
    });
  },

  addAssistant: (text, source = "chat", ts) => {
    const message: ChatMessage = {
      id: nextId("a"),
      role: "assistant",
      text,
      ts: ts || now(),
      source,
    };
    set((state) => ({
      messages: [...state.messages, message],
      lastAssistantAt: Date.now(),
    }));
    return message;
  },

  ensureAssistant: (text) => {
    if (!text) return;
    const messages = get().messages;
    const last = messages[messages.length - 1];
    if (last?.role === "assistant" && last.text === text) return;
    get().addAssistant(text);
  },

  loadHistory: (items) => {
    if (get().messages.length > 0) return;
    const messages: ChatMessage[] = items
      .filter((item) => item.text && (item.role === "user" || item.role === "assistant"))
      .slice(-60)
      .map((item) => ({
        id: nextId(item.role === "user" ? "u" : "a"),
        role: item.role as "user" | "assistant",
        text: item.text,
        source: "chat" as const,
      }));
    set({ messages });
  },

  rateMessage: (id, rating) =>
    set((state) => ({
      messages: state.messages.map((message) =>
        message.id === id ? { ...message, rating } : message,
      ),
    })),

  restore: (snapshot) => {
    const state = get();
    const messages = snapshot.messages.map((item) => ({ ...item, id: nextId(item.role) }));
    // Keep an unacknowledged optimistic message visible, without resending it.
    const pending = state.pendingUserText;
    const lastUser = [...messages].reverse().find((item) => item.role === "user");
    const localId = [...state.messages].reverse().find((item) =>
      item.role === "user" && item.text === pending)?.request_id || null;
    const acknowledged = pending !== null && (localId
      ? messages.some((item) => item.request_id === localId)
      : lastUser?.text === pending);
    if (pending && !acknowledged) {
      messages.push({ id: nextId("u"), role: "user", text: pending, source: "chat", ts: now(),
        request_id: localId || undefined });
    }
    set({ messages, chain: [], busy: snapshot.busy, statusText: snapshot.status,
      voiceState: snapshot.voice, pendingUserText: acknowledged ? null : pending,
      lastAssistantAt: null, activeRequest: snapshot.active_request || null });
    if (snapshot.active_request?.state === "cancelling") get().applyRequest(snapshot.active_request);
  },

  applyRequest: (request) => {
    const state = get();
    if (state.finishedRequests.includes(request.request_id)) return;
    if (request.state === "cancelling" || request.state === "cancelled") {
      set({ cancelledRequests: [...new Set([...state.cancelledRequests, request.request_id])].slice(-100) });
    }
    const active = request.state === "running" || request.state === "submitting" || request.state === "cancelling";
    if (active) {
      if (request.state === "cancelling" && state.activeRequest &&
          state.activeRequest.request_id !== request.request_id) return;
      if (state.cancelledRequests.includes(request.request_id) && request.state !== "cancelling") return;
      set({ activeRequest: request, busy: true,
        statusText: request.state === "cancelling" ? "Отменяю…" : "Думаю...",
        ...(request.state === "cancelling" ? { voiceState: "idle" as const } : {}) });
      return;
    }
    set({ finishedRequests: [...state.finishedRequests, request.request_id].slice(-100) });
    if (state.activeRequest && state.activeRequest.request_id !== request.request_id) return;
    if (request.state === "completed" && !get().cancelledRequests.includes(request.request_id) && request.reply) {
      get().ensureAssistant(request.reply);
    }
    set({ activeRequest: null, busy: false, pendingUserText: null, voiceState: "idle",
      statusText: request.state === "cancelled"
        ? request.cancel_reason === "timeout" ? "Превышено время ожидания"
          : request.cancel_reason === "action_unknown" ? "Результат действия неизвестен. Проверьте его перед повтором."
          : request.cancel_reason === "journal_error" ? "Не удалось сохранить состояние. Проверьте результат действия."
          : "Отменено"
        : request.state === "interrupted" ? "Запрос прерван перезапуском. Результат действий нужно проверить."
        : request.state === "failed" ? "Ошибка" : "Готова" });
  },

  rejectOutgoing: (requestId) => {
    const state = get();
    set({ messages: state.messages.filter((item) => item.request_id !== requestId) });
    if (state.activeRequest?.request_id === requestId) {
      set({ activeRequest: null, busy: false, pendingUserText: null });
    }
  },

  addChain: (step) => {
    const id = nextId("step");
    set((state) => ({
      chain: [...state.chain, { ...step, id, ts: now() }].slice(-120),
    }));
    return id;
  },

  resolveChain: (kind, status, detail) =>
    set((state) => {
      const chain = [...state.chain];
      for (let index = chain.length - 1; index >= 0; index -= 1) {
        if (chain[index].kind === kind && chain[index].status === "running") {
          chain[index] = {
            ...chain[index],
            status,
            detail: detail ?? chain[index].detail,
          };
          return { chain };
        }
      }
      chain.push({
        id: nextId("step"),
        kind,
        title: kind,
        detail,
        ts: now(),
        status,
      });
      return { chain: chain.slice(-120) };
    }),

  clear: () =>
    set({
      messages: [],
      chain: [],
      busy: false,
      statusText: "Готова",
      voiceState: "idle",
      pendingUserText: null,
      lastAssistantAt: null,
      activeRequest: null,
    }),
}));
