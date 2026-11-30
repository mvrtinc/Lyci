import { useEffect } from "react";
import { Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { api } from "./lib/api";
import { getStartupNotice, openCharacterWindow } from "./lib/character";
import { useRealtime } from "./hooks/useRealtime";
import { useChatStore } from "./store/chat";
import { useSystemStore } from "./store/system";
import { useUiStore } from "./store/ui";
import { Sidebar } from "./components/Sidebar";
import { ChainPanel } from "./components/ChainPanel";
import { SettingsModal } from "./components/SettingsModal";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { Toasts } from "./components/Toasts";
import { ChatView } from "./views/ChatView";
import { ArchiveView } from "./views/ArchiveView";
import { SkillsView } from "./views/SkillsView";
import { ProjectsView } from "./views/ProjectsView";
import { NotesView } from "./views/NotesView";
import { PinnedView } from "./views/PinnedView";

export default function App() {
  useRealtime();
  const navigate = useNavigate();

  const theme = useUiStore((state) => state.theme);
  const compact = useUiStore((state) => state.compact);
  const motion = useUiStore((state) => state.motion);
  const chainOpen = useUiStore((state) => state.chainOpen);
  const openSettings = useUiStore((state) => state.openSettings);
  const toast = useUiStore((state) => state.toast);

  const clearChat = useChatStore((state) => state.clear);
  const refreshHealth = useSystemStore((state) => state.refreshHealth);
  const refreshSessions = useSystemStore((state) => state.refreshSessions);
  const refreshProfile = useSystemStore((state) => state.refreshProfile);

  useEffect(() => {
    const root = document.documentElement;
    root.dataset.theme = theme;
    root.dataset.compact = String(compact);
    root.dataset.motion = motion ? "on" : "off";
  }, [theme, compact, motion]);

  useEffect(() => {
    refreshHealth();
    refreshSessions();
    refreshProfile();

    const healthTimer = window.setInterval(refreshHealth, 15000);
    const sessionsTimer = window.setInterval(refreshSessions, 30000);
    return () => {
      window.clearInterval(healthTimer);
      window.clearInterval(sessionsTimer);
    };
  }, [refreshHealth, refreshSessions, refreshProfile]);

  useEffect(() => {
    const open = () => {
      openCharacterWindow().catch((error) => toast((error as Error).message, "error"));
    };
    window.addEventListener("lyci:open-character", open);
    return () => window.removeEventListener("lyci:open-character", open);
  }, [toast]);

  // Стартовые предупреждения оболочки (занятый хоткей и т.п.).
  useEffect(() => {
    let alive = true;
    getStartupNotice()
      .then((message) => {
        if (alive && message) toast(message, "error");
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [toast]);

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      const typing =
        target?.tagName === "INPUT" ||
        target?.tagName === "TEXTAREA" ||
        target?.isContentEditable;

      if (event.ctrlKey && event.key.toLowerCase() === "n") {
        event.preventDefault();
        api
          .newDialogue()
          .then(() => {
            clearChat();
            navigate("/chat");
            refreshSessions();
            toast("Начата новая сессия", "success");
          })
          .catch((error) => toast((error as Error).message, "error"));
        return;
      }
      if (event.ctrlKey && event.key === ",") {
        event.preventDefault();
        openSettings();
        return;
      }
      if (event.key === "Escape") {
        if (useUiStore.getState().confirm) return;
        if (!typing) useUiStore.getState().closeSettings();
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [clearChat, navigate, openSettings, refreshSessions, toast]);

  return (
    <div className="flex h-full min-h-0 w-full overflow-hidden">
      <Sidebar />
      <div className="flex min-w-0 flex-1">
        <main className="min-w-0 flex-1">
          <Routes>
            <Route path="/" element={<Navigate to="/chat" replace />} />
            <Route path="/chat" element={<ChatView />} />
            <Route path="/archive" element={<ArchiveView />} />
            <Route path="/archive/:id" element={<ArchiveView />} />
            <Route path="/skills" element={<SkillsView />} />
            <Route path="/projects" element={<ProjectsView />} />
            <Route path="/notes" element={<NotesView />} />
            <Route path="/pinned" element={<PinnedView />} />
            <Route path="*" element={<Navigate to="/chat" replace />} />
          </Routes>
        </main>
        {chainOpen && <ChainPanel />}
      </div>

      <SettingsModal />
      <ConfirmDialog />
      <Toasts />
    </div>
  );
}
