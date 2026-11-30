import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { ConfirmRequest, ThemeId } from "../lib/types";

export type SettingsTab =
  | "appearance"
  | "memory"
  | "general"
  | "model"
  | "voice"
  | "search"
  | "automation";

export interface Toast {
  id: string;
  text: string;
  tone: "info" | "success" | "error";
}

interface UiState {
  theme: ThemeId;
  compact: boolean;
  motion: boolean;
  sidebarCollapsed: boolean;
  chainOpen: boolean;
  settingsOpen: boolean;
  settingsTab: SettingsTab;
  toasts: Toast[];
  confirm: ConfirmRequest | null;
  confirmQueue: ConfirmRequest[];

  setTheme: (theme: ThemeId) => void;
  setCompact: (value: boolean) => void;
  setMotion: (value: boolean) => void;
  toggleSidebar: () => void;
  setChainOpen: (value: boolean) => void;
  openSettings: (tab?: SettingsTab) => void;
  closeSettings: () => void;
  setSettingsTab: (tab: SettingsTab) => void;
  toast: (text: string, tone?: Toast["tone"]) => void;
  dismissToast: (id: string) => void;
  setConfirm: (request: ConfirmRequest | null) => void;
  replaceConfirms: (requests: ConfirmRequest[]) => void;
  dismissConfirm: (id: string) => void;
}

let toastCounter = 0;

export const useUiStore = create<UiState>()(
  persist(
    (set, get) => ({
      theme: "aurora",
      compact: false,
      motion: true,
      sidebarCollapsed: false,
      chainOpen: true,
      settingsOpen: false,
      settingsTab: "appearance",
      toasts: [],
      confirm: null,
      confirmQueue: [],

      setTheme: (theme) => set({ theme }),
      setCompact: (compact) => set({ compact }),
      setMotion: (motion) => set({ motion }),
      toggleSidebar: () => set({ sidebarCollapsed: !get().sidebarCollapsed }),
      setChainOpen: (chainOpen) => set({ chainOpen }),
      openSettings: (tab) =>
        set({ settingsOpen: true, settingsTab: tab ?? get().settingsTab }),
      closeSettings: () => set({ settingsOpen: false }),
      setSettingsTab: (settingsTab) => set({ settingsTab }),
      toast: (text, tone = "info") => {
        const id = `toast-${++toastCounter}-${Date.now()}`;
        set({ toasts: [...get().toasts.slice(-3), { id, text, tone }] });
        window.setTimeout(() => {
          set({ toasts: get().toasts.filter((item) => item.id !== id) });
        }, 4800);
      },
      dismissToast: (id) => set({ toasts: get().toasts.filter((item) => item.id !== id) }),
      replaceConfirms: (requests) => {
        const confirmQueue = requests.filter((item) =>
          item.expires_at === undefined || item.expires_at * 1000 > Date.now());
        set({ confirmQueue, confirm: confirmQueue[0] || null });
      },
      dismissConfirm: (id) => get().replaceConfirms(get().confirmQueue.filter((item) => item.id !== id)),
      setConfirm: (request) => {
        if (!request) {
          if (get().confirm) get().dismissConfirm(get().confirm!.id);
          return;
        }
        get().replaceConfirms([...get().confirmQueue.filter((item) => item.id !== request.id), request]);
      },
    }),
    {
      name: "lyci.ui",
      partialize: (state) => ({
        theme: state.theme,
        compact: state.compact,
        motion: state.motion,
        sidebarCollapsed: state.sidebarCollapsed,
        chainOpen: state.chainOpen,
      }),
    },
  ),
);
