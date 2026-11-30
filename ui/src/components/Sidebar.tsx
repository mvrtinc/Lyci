import {
  Archive,
  MessageSquarePlus,
  NotebookPen,
  Pin,
  Settings2,
  Sparkles,
  Wand2,
  PanelLeftClose,
  PanelLeftOpen,
  FolderKanban,
} from "lucide-react";
import { motion } from "framer-motion";
import { NavLink, useNavigate } from "react-router-dom";
import { api } from "../lib/api";
import { initials, plural, relativeTime, truncate } from "../lib/format";
import { useChatStore } from "../store/chat";
import { useLocalStore } from "../store/local";
import { useSystemStore } from "../store/system";
import { useUiStore } from "../store/ui";
import { CharacterAvatar } from "./CharacterAvatar";
import { StatusDot } from "./ui";

const navItems = [
  { to: "/archive", label: "Архив", icon: Archive, key: "archive" },
  { to: "/skills", label: "Skills", icon: Wand2, key: "skills" },
  { to: "/projects", label: "Проекты", icon: FolderKanban, key: "projects" },
  { to: "/notes", label: "Заметки", icon: NotebookPen, key: "notes" },
  { to: "/pinned", label: "Закреплённые", icon: Pin, key: "pinned" },
] as const;

export function Sidebar() {
  const navigate = useNavigate();
  const collapsed = useUiStore((state) => state.sidebarCollapsed);
  const toggleSidebar = useUiStore((state) => state.toggleSidebar);
  const openSettings = useUiStore((state) => state.openSettings);
  const toast = useUiStore((state) => state.toast);

  const health = useSystemStore((state) => state.health);
  const healthError = useSystemStore((state) => state.healthError);
  const sessions = useSystemStore((state) => state.sessions);
  const profile = useSystemStore((state) => state.profile);
  const refreshSessions = useSystemStore((state) => state.refreshSessions);

  const clearChat = useChatStore((state) => state.clear);
  const connection = useChatStore((state) => state.connection);
  const busy = useChatStore((state) => state.busy);

  const notes = useLocalStore((state) => state.notes);
  const pinned = useLocalStore((state) => state.pinned);

  const counts: Record<string, number> = {
    archive: sessions.length,
    notes: notes.length,
    pinned: pinned.length,
  };

  const newSession = async () => {
    try {
      await api.newDialogue();
      clearChat();
      toast("Начата новая сессия", "success");
      navigate("/chat");
      refreshSessions();
    } catch (error) {
      toast((error as Error).message, "error");
    }
  };

  const displayName = profile?.user?.name || "Пользователь";
  const dbOk = Boolean(health?.database.connected);
  const proactiveOk = Boolean(health?.proactive.enabled);
  const llmOk = Boolean(health?.llm.key_set);

  return (
    <motion.aside
      className="glass z-20 flex h-full shrink-0 flex-col overflow-hidden rounded-none border-y-0 border-l-0"
      animate={{ width: collapsed ? 78 : 272 }}
      transition={{ duration: 0.18, ease: "easeOut" }}
    >
      <div className={`flex items-center gap-3 px-4 pt-5 ${collapsed ? "justify-center" : ""}`}>
        <div className="relative flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl border border-strong bg-raised/70">
          <span
            className="absolute inset-1 rounded-xl opacity-70 blur-[7px]"
            style={{ background: "radial-gradient(circle at 35% 30%, var(--accent), transparent 70%)" }}
          />
          <Sparkles size={18} className="relative text-accent" />
        </div>
        {!collapsed && (
          <div className="min-w-0">
            <p className="text-[15px] font-semibold tracking-[0.14em] text-ink">LYCI</p>
            <p className="text-[10px] uppercase tracking-[0.22em] text-faint">desktop 2.0</p>
          </div>
        )}
        <button
          type="button"
          className={`icon-btn ml-auto ${collapsed ? "hidden" : ""}`}
          onClick={toggleSidebar}
          title="Свернуть панель"
        >
          <PanelLeftClose size={15} />
        </button>
      </div>

      {collapsed && (
        <button
          type="button"
          className="icon-btn mx-auto mt-3"
          onClick={toggleSidebar}
          title="Развернуть панель"
        >
          <PanelLeftOpen size={15} />
        </button>
      )}

      <div className="px-3 pt-5">
        <button
          type="button"
          onClick={newSession}
          className={`group flex w-full items-center gap-2 rounded-2xl border border-strong bg-accentSoft px-3 py-2.5 text-sm font-medium text-ink transition hover:shadow-glow ${
            collapsed ? "justify-center px-0" : ""
          }`}
          title="Новая сессия"
        >
          <MessageSquarePlus size={17} className="text-accent" />
          {!collapsed && <span>Новая сессия</span>}
          {!collapsed && (
            <span className="ml-auto rounded-md border border-line px-1.5 py-0.5 font-mono text-[10px] text-faint">
              Ctrl N
            </span>
          )}
        </button>
      </div>

      <div className="px-3 pt-4">
        <CharacterAvatar collapsed={collapsed} />
      </div>

      <nav className="mt-5 flex flex-col gap-1 px-2.5">
        {navItems.map((item) => (
          <NavLink
            key={item.to}
            to={item.to}
            title={item.label}
            className={({ isActive }) =>
              `group flex items-center gap-3 rounded-xl px-2.5 py-2 text-sm transition ${
                isActive
                  ? "border border-strong bg-raised/70 text-ink"
                  : "border border-transparent text-dim hover:bg-soft/60 hover:text-ink"
              } ${collapsed ? "justify-center px-0" : ""}`
            }
          >
            <item.icon size={17} className="shrink-0" />
            {!collapsed && <span className="truncate">{item.label}</span>}
            {!collapsed && counts[item.key] !== undefined && counts[item.key] > 0 && (
              <span className="ml-auto rounded-md border border-line px-1.5 py-0.5 font-mono text-[10px] text-faint">
                {counts[item.key]}
              </span>
            )}
          </NavLink>
        ))}
      </nav>

      {!collapsed && (
        <div className="mt-6 min-h-0 flex-1 px-3">
          <div className="mb-2 flex items-center justify-between px-1">
            <span className="section-title">Активные сессии</span>
            {busy && <span className="text-[10px] text-accent">работает</span>}
          </div>
          <button
            type="button"
            onClick={() => navigate("/chat")}
            className="mb-1 flex w-full items-center gap-2 rounded-xl border border-strong bg-raised/60 px-2.5 py-2 text-left"
          >
            <span className="relative flex h-2 w-2 shrink-0">
              <span className="absolute inline-flex h-full w-full rounded-full bg-accent opacity-60 pulse-ring" />
              <span className="relative inline-flex h-2 w-2 rounded-full bg-accent" />
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-xs font-medium text-ink">Текущий диалог</span>
              <span className="block truncate text-[10px] text-faint">
                {connection === "online" ? "подключено" : "нет связи с backend"}
              </span>
            </span>
          </button>
          <div className="max-h-[30vh] space-y-0.5 overflow-auto pr-0.5">
            {sessions.slice(0, 6).map((session) => (
              <button
                key={session.id}
                type="button"
                onClick={() => navigate(`/archive/${session.id}`)}
                className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition hover:bg-soft/60"
              >
                <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-line font-mono text-[9px] text-faint">
                  {session.date.slice(5).replace("-", ".")}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[11px] text-dim">
                    {session.preview || "Без реплик"}
                  </span>
                  <span className="block text-[9px] uppercase tracking-wider text-faint">
                    {session.messages} {plural(session.messages, "реплика", "реплики", "реплик")} ·{" "}
                    {relativeTime(session.last_time || session.date)}
                  </span>
                </span>
              </button>
            ))}
            {sessions.length === 0 && (
              <p className="px-2 py-2 text-[11px] leading-relaxed text-faint">
                Архив пуст — сессии появятся после первого диалога.
              </p>
            )}
          </div>
        </div>
      )}

      <div className={`mt-auto border-t border-line p-3 ${collapsed ? "px-2" : ""}`}>
        {!collapsed && (
          <div className="mb-2 rounded-2xl border border-line bg-raised/45 p-2.5">
            <div className="mb-2 flex items-center justify-between">
              <span className="section-title">Система</span>
              <span className="font-mono text-[10px] text-faint">
                {health ? `v${health.version}` : "—"}
              </span>
            </div>
            <div className="grid grid-cols-2 gap-x-3 gap-y-1.5 text-[11px]">
              <StatusLine label="LLM" ok={llmOk} />
              <StatusLine label="Postgres" ok={dbOk} />
              <StatusLine label="Проактив" ok={proactiveOk} />
              <StatusLine label="WebSocket" ok={connection === "online"} />
            </div>
            {(healthError || health?.database.error) && (
              <p className="mt-2 line-clamp-2 text-[10px] leading-snug text-danger">
                {healthError || health?.database.error}
              </p>
            )}
          </div>
        )}

        <div className={`flex items-center gap-2.5 rounded-2xl border border-line bg-raised/40 p-2 ${collapsed ? "justify-center" : ""}`}>
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-strong bg-accentSoft text-xs font-semibold text-accent">
            {initials(displayName)}
          </div>
          {!collapsed && (
            <div className="min-w-0 flex-1">
              <p className="truncate text-xs font-medium text-ink">{truncate(displayName, 20)}</p>
              <p className="truncate text-[10px] text-faint">
                {profile?.counts
                  ? `${profile.counts.facts} фактов · ${profile.counts.goals} целей`
                  : profileErrorText(profile)}
              </p>
            </div>
          )}
          <button
            type="button"
            className="icon-btn shrink-0"
            onClick={() => openSettings()}
            title="Настройки"
          >
            <Settings2 size={16} />
          </button>
        </div>

      </div>
    </motion.aside>
  );
}

function StatusLine({ label, ok }: { label: string; ok: boolean }) {
  return (
    <span className="flex items-center gap-1.5 text-dim">
      <StatusDot tone={ok ? "success" : "danger"} />
      <span className="truncate">{label}</span>
    </span>
  );
}

function profileErrorText(profile: { user: unknown } | null): string {
  return profile ? "память подключена" : "профиль недоступен";
}
