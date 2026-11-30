import { create } from "zustand";

export type AvatarEmotion = "neutral" | "happy" | "angry" | "surprised";
export type AvatarClip = "idle" | "talk" | "think" | "laugh" | "wave";

interface AvatarState {
  emotion: AvatarEmotion;
  emotionAt: number;
  subtitle: string;
  subtitleAt: number;
  setEmotion: (emotion: AvatarEmotion) => void;
  say: (text: string) => void;
  clearSubtitle: () => void;
}

/// Общее состояние видео-модели. Заполняется из WebSocket в useRealtime,
/// читается окном персонажа и мини-аватаром в сайдбаре.
export const useAvatarStore = create<AvatarState>((set) => ({
  emotion: "neutral",
  emotionAt: 0,
  subtitle: "",
  subtitleAt: 0,
  setEmotion: (emotion) => set({ emotion, emotionAt: Date.now() }),
  say: (text) => {
    const clean = text.trim();
    if (!clean) return;
    set({ subtitle: clean, subtitleAt: Date.now() });
  },
  clearSubtitle: () => set({ subtitle: "", subtitleAt: 0 }),
}));
