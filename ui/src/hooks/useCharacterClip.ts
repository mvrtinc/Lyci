import { useEffect, useRef, useState } from "react";
import type { AvatarClip } from "../store/avatar";
import { useAvatarStore } from "../store/avatar";
import { useChatStore } from "../store/chat";

/** Длительность клипов ≈ 5.17 с: смесь идёт один цикл и возвращается к базе. */
const ONESHOT_MS = 5250;

/**
 * Какой клип показывать сейчас. База — состояние голоса/статуса из чата,
 * поверх — одноразовые реакции (смех на весёлый ответ).
 */
export function useCharacterClip(): AvatarClip {
  const voiceState = useChatStore((state) => state.voiceState);
  const busy = useChatStore((state) => state.busy);
  const status = useChatStore((state) => state.statusText);
  const emotion = useAvatarStore((state) => state.emotion);
  const emotionAt = useAvatarStore((state) => state.emotionAt);

  const [oneShot, setOneShot] = useState<AvatarClip | null>(null);
  const handledAt = useRef(0);

  useEffect(() => {
    if (!emotionAt || emotionAt === handledAt.current) return;
    handledAt.current = emotionAt;
    if (emotion !== "happy") {
      setOneShot(null);
      return;
    }
    setOneShot("laugh");
    const timer = window.setTimeout(() => setOneShot(null), ONESHOT_MS);
    return () => window.clearTimeout(timer);
  }, [emotion, emotionAt]);

  if (oneShot) return oneShot;
  if (voiceState === "speaking") return "talk";
  if (voiceState === "thinking" || voiceState === "listening") return "think";
  if (busy) return "think";
  if (status.startsWith("Думаю")) return "think";
  if (status.startsWith("Инструмент")) return "think";
  return "idle";
}

/** Текст последней реплики с автоскрытием (облачко субтитров). */
export function useCharacterSubtitle(ttl = 15000): string {
  const subtitle = useAvatarStore((state) => state.subtitle);
  const subtitleAt = useAvatarStore((state) => state.subtitleAt);
  const [visible, setVisible] = useState("");

  useEffect(() => {
    if (!subtitle || !subtitleAt) {
      setVisible("");
      return;
    }
    setVisible(subtitle);
    const remaining = ttl - (Date.now() - subtitleAt);
    if (remaining <= 0) {
      setVisible("");
      return;
    }
    const timer = window.setTimeout(() => setVisible(""), remaining);
    return () => window.clearTimeout(timer);
  }, [subtitle, subtitleAt, ttl]);

  return visible;
}
