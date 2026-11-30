import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowUp,
  BellRing,
  Copy,
  MessageSquare,
  Mic,
  Sparkles,
  Square,
  Star,
  ThumbsDown,
  ThumbsUp,
  Volume2,
} from "lucide-react";
import { api, ApiError } from "../lib/api";
import { formatClock, plural } from "../lib/format";
import { useChatStore } from "../store/chat";
import { useSystemStore } from "../store/system";
import { useUiStore } from "../store/ui";
import type { ChatMessage } from "../lib/types";
import { MessageText } from "../components/MessageText";
import { TopBar } from "../components/TopBar";
import { Button, Spinner } from "../components/ui";

const SUGGESTIONS = [
  "Что ты умеешь?",
  "Что помнишь обо мне?",
  "Найди в интернете курс доллара",
];

export function ChatView() {
  const messages = useChatStore((state) => state.messages);
  const busy = useChatStore((state) => state.busy);
  const voiceState = useChatStore((state) => state.voiceState);
  const addOutgoingUser = useChatStore((state) => state.addOutgoingUser);
  const activeRequest = useChatStore((state) => state.activeRequest);
  const rateMessage = useChatStore((state) => state.rateMessage);
  const toast = useUiStore((state) => state.toast);
  const refreshSessions = useSystemStore((state) => state.refreshSessions);
  const refreshProfile = useSystemStore((state) => state.refreshProfile);

  const [draft, setDraft] = useState("");
  const [listening, setListening] = useState(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  const lastAssistantId = useMemo(() => {
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      if (messages[index].role === "assistant") return messages[index].id;
    }
    return null;
  }, [messages]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages.length, busy]);

  useEffect(() => {
    const area = textareaRef.current;
    if (!area) return;
    area.style.height = "auto";
    area.style.height = `${Math.min(area.scrollHeight, 160)}px`;
  }, [draft]);

  const send = async (text?: string) => {
    const value = (text ?? draft).trim();
    if (!value || busy) return;
    setDraft("");
    const requestId = crypto.randomUUID();
    addOutgoingUser(value, requestId);
    try {
      const result = await api.turn(value, requestId);
      useChatStore.getState().applyRequest(result);
      refreshSessions();
      refreshProfile();
    } catch (error) {
      if (useChatStore.getState().cancelledRequests.includes(requestId)) return;
      if (error instanceof ApiError && error.status === 409) {
        useChatStore.getState().rejectOutgoing(requestId);
        setDraft((current) => current || value);
      }
      // Reconcile ownership after a lost response or a rejected request.
      window.dispatchEvent(new CustomEvent("lyci:resync"));
      toast((error as Error).message, "error");
    }
  };

  const listen = async () => {
    if (listening) return;
    setListening(true);
    const requestId = crypto.randomUUID();
    useChatStore.getState().applyRequest({ request_id: requestId, state: "submitting", source: "voice" });
    try {
      const result = await api.listen(requestId);
      useChatStore.getState().applyRequest(result);
      refreshSessions();
      refreshProfile();
    } catch (error) {
      if (useChatStore.getState().cancelledRequests.includes(requestId)) return;
      window.dispatchEvent(new CustomEvent("lyci:resync"));
      toast((error as Error).message, "error");
    } finally {
      setListening(false);
    }
  };

  const stop = async () => {
    try {
      const request = useChatStore.getState().activeRequest;
      if (request) {
        const result = await api.cancelTurn(request.request_id);
        useChatStore.getState().applyRequest(result);
      } else {
        await api.stopSpeech();
      }
    } catch (error) {
      toast((error as Error).message, "error");
    }
  };

  const rate = async (message: ChatMessage, value: number) => {
    try {
      await api.rate(value);
      rateMessage(message.id, value);
      toast("Оценка сохранена", "success");
    } catch (error) {
      toast((error as Error).message, "error");
    }
  };

  const speak = async (message: ChatMessage) => {
    try {
      await api.testVoice(message.text);
      toast("Озвучиваю", "info");
    } catch (error) {
      toast((error as Error).message, "error");
    }
  };

  const copy = async (message: ChatMessage) => {
    try {
      await navigator.clipboard.writeText(message.text);
      toast("Скопировано", "success");
    } catch {
      toast("Буфер обмена недоступен", "error");
    }
  };

  const micActive = voiceState === "listening" || listening;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <TopBar
        title="Lyci"
        actions={
          <span className="chip hidden lg:inline-flex">
            <Sparkles size={12} className="text-accent" />
            {messages.length} {plural(messages.length, "реплика", "реплики", "реплик")} в сессии
          </span>
        }
      />

      <div ref={scrollRef} className="min-h-0 flex-1 overflow-auto">
        <div className="mx-auto flex w-full max-w-4xl flex-col gap-4 px-5 py-6">
          {messages.length === 0 ? (
            <EmptyChat onPrompt={send} />
          ) : (
            messages.map((message) => (
              <MessageRow
                key={message.id}
                message={message}
                isLastAssistant={message.id === lastAssistantId}
                onRate={rate}
                onSpeak={speak}
                onCopy={copy}
              />
            ))
          )}

          {busy && <ThinkingRow />}
          <div ref={bottomRef} />
        </div>
      </div>

      <div className="shrink-0 border-t border-line bg-panel/40 px-5 py-3">
        <div className="mx-auto w-full max-w-4xl">
          <div className="glass flex items-end gap-2 rounded-3xl border-line p-2">
            <button
              type="button"
              className={`icon-btn mb-0.5 h-9 w-9 shrink-0 ${micActive ? "text-accent pulse-ring" : ""}`}
              onClick={listen}
              disabled={micActive || busy}
              title="Слушать микрофон"
            >
              <Mic size={16} />
            </button>

            <textarea
              ref={textareaRef}
              value={draft}
              rows={1}
              placeholder="Напиши Lyci…"
              className="max-h-[160px] min-h-[38px] flex-1 resize-none bg-transparent px-1 py-2 text-sm outline-none placeholder:text-faint"
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  void send();
                }
              }}
            />

            {busy || voiceState === "speaking" ? (
              <Button
                variant="danger"
                size="sm"
                className="mb-0.5 h-9 shrink-0"
                onClick={stop}
                disabled={activeRequest?.state === "cancelling"}
                title={activeRequest ? "Отменить текущий запрос" : "Остановить озвучку"}
              >
                <Square size={14} />
                {activeRequest?.state === "cancelling" ? "Отменяю…" : "Стоп"}
              </Button>
            ) : (
              <Button
                variant="primary"
                size="sm"
                className="mb-0.5 h-9 shrink-0"
                onClick={() => void send()}
                disabled={!draft.trim() || busy}
                title="Отправить (Enter)"
              >
                {busy ? <Spinner className="h-4 w-4" /> : <ArrowUp size={16} />}
              </Button>
            )}
          </div>

          <div className="mt-1.5 flex items-center justify-between px-2 text-[10px] text-faint">
            <span>
              Enter — отправить · Shift+Enter — новая строка
              {voiceState === "listening" && " · микрофон слушает"}
            </span>
            <span className="flex items-center gap-2">
              {busy ? "Lyci работает…" : "Lyci готова"}
              {voiceState === "speaking" && <Volume2 size={11} className="text-accent" />}
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}

function EmptyChat({ onPrompt }: { onPrompt: (text: string) => void }) {
  return (
    <div className="flex min-h-[52vh] flex-col items-center justify-center py-10 text-center animate-in">
      <div className="relative mb-5 flex h-20 w-20 items-center justify-center">
        <span
          className="absolute inset-0 rounded-full opacity-50 blur-2xl"
          style={{ background: "radial-gradient(circle, var(--accent), transparent 68%)" }}
        />
        <span className="glass relative flex h-20 w-20 items-center justify-center rounded-full border-strong">
          <Sparkles size={30} className="text-accent" />
        </span>
      </div>
      <h2 className="text-xl font-semibold tracking-tight text-ink">Привет, я Lyci</h2>
      <p className="mt-2 max-w-md text-sm leading-relaxed text-dim">
        Один backend отвечает за диалог, память, инструменты и проактивность.
        Задай вопрос текстом или включи микрофон — цепочка действий появится справа.
      </p>
      <div className="mt-6 flex flex-wrap justify-center gap-2">
        {SUGGESTIONS.map((suggestion) => (
          <button
            key={suggestion}
            type="button"
            onClick={() => onPrompt(suggestion)}
            className="chip hoverable px-3 py-1.5 text-[11px]"
          >
            <MessageSquare size={12} />
            {suggestion}
          </button>
        ))}
      </div>
    </div>
  );
}

function MessageRow({
  message,
  isLastAssistant,
  onRate,
  onSpeak,
  onCopy,
}: {
  message: ChatMessage;
  isLastAssistant: boolean;
  onRate: (message: ChatMessage, value: number) => void;
  onSpeak: (message: ChatMessage) => void;
  onCopy: (message: ChatMessage) => void;
}) {
  if (message.role === "user") {
    return (
      <div className="chat-message flex justify-end py-1 animate-in">
        <div className="max-w-[78%] rounded-2xl rounded-br-md border border-strong bg-accentSoft px-4 py-2.5">
          <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-ink">{message.text}</p>
          <p className="mt-1 text-right font-mono text-[9px] text-faint">{formatClock(message.ts)}</p>
        </div>
      </div>
    );
  }

  const proactive = message.source === "proactive";
  const realtime = message.source === "realtime";

  return (
    <div className="chat-message group flex gap-3 py-1 animate-in">
      <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl border border-strong bg-raised/70">
        {proactive ? <BellRing size={14} className="text-warn" /> : <Sparkles size={14} className="text-accent" />}
      </div>
      <div className="min-w-0 flex-1">
        <div className="mb-1 flex flex-wrap items-center gap-2">
          <span className="text-[12px] font-semibold text-ink">Lyci</span>
          {proactive && <span className="chip px-2 py-0 text-[10px]">проактивно</span>}
          {realtime && <span className="chip px-2 py-0 text-[10px]">realtime</span>}
          <span className="font-mono text-[9px] text-faint">{formatClock(message.ts)}</span>
          <div className="ml-auto flex items-center gap-1 opacity-0 transition group-hover:opacity-100">
            <button type="button" className="icon-btn h-7 w-7" onClick={() => onCopy(message)} title="Скопировать">
              <Copy size={12} />
            </button>
            <button type="button" className="icon-btn h-7 w-7" onClick={() => onSpeak(message)} title="Озвучить">
              <Volume2 size={12} />
            </button>
          </div>
        </div>

        <div className="rounded-2xl rounded-tl-md border border-line bg-raised/35 px-4 py-3">
          <MessageText text={message.text} />
        </div>

        {isLastAssistant && (
          <div className="mt-1.5 flex items-center gap-1.5">
            <button
              type="button"
              className={`chip px-2 py-1 hoverable ${message.rating === 5 ? "border-strong text-success" : ""}`}
              onClick={() => onRate(message, 5)}
              title="Хороший ответ"
            >
              <ThumbsUp size={11} />
            </button>
            <button
              type="button"
              className={`chip px-2 py-1 hoverable ${message.rating === 2 ? "border-strong text-danger" : ""}`}
              onClick={() => onRate(message, 2)}
              title="Плохой ответ"
            >
              <ThumbsDown size={11} />
            </button>
            {message.rating ? (
              <span className="flex items-center gap-1 text-[10px] text-faint">
                <Star size={10} /> оценено
              </span>
            ) : (
              <span className="text-[10px] text-faint">оцени ответ</span>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function ThinkingRow() {
  return (
    <div className="flex items-center gap-3 py-2 animate-in">
      <div className="flex h-8 w-8 items-center justify-center rounded-xl border border-strong bg-raised/70">
        <Sparkles size={14} className="text-accent" />
      </div>
      <div className="flex items-center gap-2 rounded-2xl border border-line bg-raised/35 px-4 py-3">
        <span className="dot-thinking h-1.5 w-1.5 rounded-full bg-accent" />
        <span className="dot-thinking h-1.5 w-1.5 rounded-full bg-accent" style={{ animationDelay: "0.15s" }} />
        <span className="dot-thinking h-1.5 w-1.5 rounded-full bg-accent" style={{ animationDelay: "0.3s" }} />
        <span className="ml-1 text-xs text-dim">Lyci обрабатывает запрос</span>
      </div>
    </div>
  );
}

