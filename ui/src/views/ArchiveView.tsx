import { useEffect, useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { Archive, CalendarDays, MessagesSquare, Pin, PinOff, Search } from "lucide-react";
import { api } from "../lib/api";
import { formatBytes, formatDate, formatDateTime, plural, relativeTime, truncate } from "../lib/format";
import { useLocalStore } from "../store/local";
import { useSystemStore } from "../store/system";
import { useUiStore } from "../store/ui";
import type { ArchivedMessage } from "../lib/types";
import { TopBar } from "../components/TopBar";
import { EmptyState, Spinner, TextInput } from "../components/ui";

export function ArchiveView() {
  const navigate = useNavigate();
  const { id } = useParams();
  const sessions = useSystemStore((state) => state.sessions);
  const loading = useSystemStore((state) => state.sessionsLoading);
  const refreshSessions = useSystemStore((state) => state.refreshSessions);
  const pinned = useLocalStore((state) => state.pinned);
  const pin = useLocalStore((state) => state.pin);
  const unpin = useLocalStore((state) => state.unpin);
  const toast = useUiStore((state) => state.toast);

  const [query, setQuery] = useState("");
  const [messages, setMessages] = useState<ArchivedMessage[]>([]);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    refreshSessions();
  }, [refreshSessions]);

  useEffect(() => {
    if (!id) {
      setMessages([]);
      return;
    }
    let cancelled = false;
    setLoadingMessages(true);
    setError("");
    api
      .session(id)
      .then((result) => {
        if (!cancelled) setMessages(result.messages);
      })
      .catch((cause) => {
        if (!cancelled) setError((cause as Error).message);
      })
      .finally(() => {
        if (!cancelled) setLoadingMessages(false);
      });
    return () => {
      cancelled = true;
    };
  }, [id]);

  const filtered = useMemo(() => {
    const value = query.trim().toLowerCase();
    if (!value) return sessions;
    return sessions.filter(
      (session) =>
        session.preview.toLowerCase().includes(value) || session.date.includes(value),
    );
  }, [sessions, query]);

  const selected = sessions.find((session) => session.id === id);

  const togglePin = (sessionId: string, label: string, hint: string) => {
    const isPinned = pinned.some((item) => item.kind === "session" && item.targetId === sessionId);
    if (isPinned) {
      unpin("session", sessionId);
      toast("Сессия откреплена", "info");
    } else {
      pin({ kind: "session", targetId: sessionId, label, hint });
      toast("Сессия закреплена", "success");
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      <TopBar
        title="Архив"
        subtitle="Реальные файлы диалогов из dialogues/*.jsonl"
        actions={
          <span className="chip hidden md:inline-flex">
            <Archive size={12} />
            {sessions.length} {plural(sessions.length, "сессия", "сессии", "сессий")}
          </span>
        }
      />

      <div className="flex min-h-0 flex-1">
        <div className="flex w-[340px] shrink-0 flex-col border-r border-line">
          <div className="relative p-3">
            <Search size={14} className="pointer-events-none absolute left-6 top-1/2 -translate-y-1/2 text-faint" />
            <TextInput
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Поиск по дате или тексту"
              className="pl-9"
            />
          </div>

          <div className="min-h-0 flex-1 overflow-auto px-2 pb-3">
            {loading && (
              <div className="flex items-center gap-2 px-3 py-4 text-xs text-faint">
                <Spinner /> Загружаю сессии…
              </div>
            )}
            {filtered.map((session) => {
              const active = session.id === id;
              const isPinned = pinned.some(
                (item) => item.kind === "session" && item.targetId === session.id,
              );
              return (
                <button
                  key={session.id}
                  type="button"
                  onClick={() => navigate(`/archive/${session.id}`)}
                  className={`mb-1 flex w-full flex-col gap-1 rounded-xl border px-3 py-2.5 text-left transition ${
                    active
                      ? "border-strong bg-raised/70"
                      : "border-transparent hover:border-line hover:bg-soft/50"
                  }`}
                >
                  <span className="flex items-center gap-2">
                    <CalendarDays size={13} className="shrink-0 text-faint" />
                    <span className="text-xs font-medium text-ink">{formatDate(session.date)}</span>
                    {isPinned && <Pin size={11} className="ml-auto text-accent" />}
                  </span>
                  <span className="line-clamp-2 text-[11px] leading-snug text-dim">
                    {session.preview || "Без текстовых реплик"}
                  </span>
                  <span className="flex items-center gap-2 text-[10px] text-faint">
                    <span className="flex items-center gap-1">
                      <MessagesSquare size={10} />
                      {session.messages}
                    </span>
                    <span>{formatBytes(session.size)}</span>
                    <span className="ml-auto">{relativeTime(session.last_time || session.date)}</span>
                  </span>
                </button>
              );
            })}
            {!loading && filtered.length === 0 && (
              <p className="px-3 py-6 text-center text-xs leading-relaxed text-faint">
                {sessions.length === 0
                  ? "Сессий пока нет — они появятся после первого диалога."
                  : "Ничего не найдено."}
              </p>
            )}
          </div>
        </div>

        <div className="min-w-0 flex-1 overflow-auto">
          {!id ? (
            <EmptyState
              icon={<Archive size={22} />}
              title="Выбери сессию"
              hint="Слева — все сохранённые диалоги. Открывается фактический файл, без копий и выдуманных сообщений."
            />
          ) : loadingMessages ? (
            <div className="flex h-full items-center justify-center gap-3 text-sm text-dim">
              <Spinner /> Читаю файл сессии…
            </div>
          ) : error ? (
            <EmptyState
              icon={<Archive size={22} />}
              title="Не удалось открыть сессию"
              hint={error}
            />
          ) : (
            <div className="mx-auto max-w-3xl px-5 py-6">
              <div className="mb-4 flex flex-wrap items-center gap-3">
                <div>
                  <h2 className="text-lg font-semibold text-ink">{formatDate(selected?.date || id)}</h2>
                  <p className="text-xs text-faint">
                    {selected ? `${selected.messages} реплик · ${formatBytes(selected.size)}` : id}
                    {selected?.last_time ? ` · последняя ${formatDateTime(selected.last_time)}` : ""}
                  </p>
                </div>
                <button
                  type="button"
                  className="chip ml-auto hoverable px-3 py-1.5"
                  onClick={() =>
                    togglePin(
                      id,
                      `Сессия ${formatDate(selected?.date || id)}`,
                      truncate(selected?.preview || "", 80),
                    )
                  }
                >
                  {pinned.some((item) => item.kind === "session" && item.targetId === id) ? (
                    <>
                      <PinOff size={12} /> Открепить
                    </>
                  ) : (
                    <>
                      <Pin size={12} /> Закрепить
                    </>
                  )}
                </button>
              </div>

              <div className="space-y-3">
                {messages.map((message, index) => (
                  <div
                    key={`${message.role}-${index}`}
                    className={`flex ${message.role === "user" ? "justify-end" : "justify-start"}`}
                  >
                    <div
                      className={`max-w-[80%] rounded-2xl border px-4 py-2.5 ${
                        message.role === "user"
                          ? "rounded-br-md border-strong bg-accentSoft"
                          : "rounded-bl-md border-line bg-raised/40"
                      }`}
                    >
                      <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-ink">
                        {message.text}
                      </p>
                      {message.ts && (
                        <p className="mt-1 font-mono text-[9px] text-faint">{message.ts}</p>
                      )}
                    </div>
                  </div>
                ))}
                {messages.length === 0 && (
                  <p className="py-10 text-center text-sm text-faint">В этой сессии нет реплик.</p>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
