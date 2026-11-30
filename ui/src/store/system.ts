import { create } from "zustand";
import { api, ApiError } from "../lib/api";
import type { HealthPayload, ProfilePayload, SessionInfo } from "../lib/types";

interface SystemState {
  health: HealthPayload | null;
  healthError: string;
  sessions: SessionInfo[];
  sessionsLoading: boolean;
  profile: ProfilePayload | null;
  profileError: string;

  refreshHealth: () => Promise<void>;
  refreshSessions: () => Promise<void>;
  refreshProfile: () => Promise<void>;
}

const message = (error: unknown) =>
  error instanceof ApiError ? error.message : (error as Error)?.message || "неизвестная ошибка";

export const useSystemStore = create<SystemState>((set, get) => ({
  health: null,
  healthError: "",
  sessions: [],
  sessionsLoading: false,
  profile: null,
  profileError: "",

  refreshHealth: async () => {
    try {
      const health = await api.health();
      set({ health, healthError: "" });
      if (health.database.connected && (!get().profile || get().profileError)) {
        await get().refreshProfile();
      }
    } catch (error) {
      set({ healthError: message(error) });
    }
  },

  refreshSessions: async () => {
    set({ sessionsLoading: true });
    try {
      const result = await api.sessions();
      set({ sessions: result.items, sessionsLoading: false });
    } catch {
      set({ sessionsLoading: false });
    }
  },

  refreshProfile: async () => {
    try {
      const profile = await api.profile();
      set({ profile, profileError: "" });
    } catch (error) {
      set({ profileError: message(error) });
    }
  },
}));
