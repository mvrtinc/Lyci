import type { ChatMessage, ConfirmRequest, RequestState } from "./types";

export interface StreamEvent {
  type: string;
  session_id?: string;
  seq?: number;
  ts?: string;
  data?: Record<string, unknown>;
}

export interface StateSnapshot {
  session_id: string;
  cursor: number;
  messages: Omit<ChatMessage, "id">[];
  busy: boolean;
  status: string;
  voice: "idle" | "listening" | "speaking" | "thinking";
  emotion: string;
  confirms: ConfirmRequest[];
  active_request?: RequestState | null;
  // Client enrichment from a read-only lookup while reconciling a restart.
  recovered_request?: RequestState | null;
}

interface Options {
  snapshot: (signal: AbortSignal) => Promise<StateSnapshot>;
  open: (session: string, after: number) => WebSocket;
  restore: (state: StateSnapshot) => void;
  event: (event: StreamEvent) => void;
  connection: (status: "connecting" | "online" | "offline") => void;
}

// Only the event stream is retried. HTTP commands must never be replayed here.
export function startEventStream(options: Options) {
  let stopped = false;
  let socket: WebSocket | null = null;
  let retry: ReturnType<typeof setTimeout> | undefined;
  let controller: AbortController | null = null;
  let session = "";
  let cursor = 0;
  let needsSnapshot = true;
  let attempts = 0;
  let generation = 0;

  const schedule = () => {
    if (stopped || retry !== undefined) return;
    options.connection("offline");
    retry = setTimeout(() => {
      retry = undefined;
      void connect();
    }, Math.min(800 + ++attempts * 700, 6000));
  };

  const resync = (current: WebSocket) => {
    if (stopped || socket !== current) return;
    socket = null;
    needsSnapshot = true;
    current.close();
    schedule();
  };

  const connect = async () => {
    if (stopped) return;
    const ticket = ++generation;
    try {
      if (needsSnapshot) {
        controller = new AbortController();
        const state = await options.snapshot(controller.signal);
        if (stopped || ticket !== generation) return;
        if (!state.session_id || !Number.isSafeInteger(state.cursor) || state.cursor < 0) {
          throw new Error("Invalid event snapshot");
        }
        options.restore(state);
        session = state.session_id;
        cursor = state.cursor;
        needsSnapshot = false;
        controller = null;
      }
      if (stopped) return;
      const current = options.open(session, cursor);
      socket = current;
      current.onmessage = (message) => {
        if (stopped || socket !== current) return;
        try {
          const event = JSON.parse(message.data as string) as StreamEvent;
          if (event.type === "resync.required") return resync(current);
          if (event.type === "hello") {
            if (event.data?.session_id !== session) return resync(current);
            attempts = 0;
            options.connection("online");
            options.event(event);
            return;
          }
          if (event.session_id !== session || !Number.isSafeInteger(event.seq)) return resync(current);
          const seq = event.seq as number;
          if (seq <= cursor) return;
          if (seq !== cursor + 1) return resync(current);
          options.event(event);
          cursor = seq;
        } catch {
          resync(current);
        }
      };
      current.onerror = () => {
        if (!stopped && socket === current) current.close();
      };
      current.onclose = (event) => {
        if (stopped || socket !== current) return;
        socket = null;
        if (event.code === 4401) needsSnapshot = true;
        schedule();
      };
    } catch {
      if (ticket === generation) schedule();
    }
  };

  options.connection("connecting");
  void connect();
  const stop = () => {
    stopped = true;
    if (retry !== undefined) clearTimeout(retry);
    controller?.abort();
    const current = socket;
    socket = null;
    current?.close();
  };
  return Object.assign(stop, { resync: () => {
    if (stopped) return;
    generation++;
    controller?.abort();
    controller = null;
    needsSnapshot = true;
    const current = socket;
    socket = null;
    current?.close();
    schedule();
  } });
}
