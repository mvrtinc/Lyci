import { Mic, MousePointerClick, Sparkles, VolumeX } from "lucide-react";
import { AnimatePresence, motion } from "framer-motion";
import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { isTauri } from "@tauri-apps/api/core";
import { getClickThrough, listenClickThrough, setClickThrough } from "../lib/character";
import { useCharacterClip, useCharacterSubtitle } from "../hooks/useCharacterClip";
import { useChatStore } from "../store/chat";
import { CharacterStage } from "../components/CharacterStage";
import { useRealtime } from "../hooks/useRealtime";
import { StatusDot } from "../components/ui";

const WAVE_MS = 5250;

/** Окно персонажа: отдельная страница `#/character` в Tauri-окне. */
export function CharacterApp() {
  useRealtime();

  const clip = useCharacterClip();
  const subtitle = useCharacterSubtitle();
  const voiceState = useChatStore((state) => state.voiceState);
  const connection = useChatStore((state) => state.connection);

  const [waveDone, setWaveDone] = useState(false);
  const [through, setThrough] = useState(false);
  const [micBusy, setMicBusy] = useState(false);
  const [notice, setNotice] = useState("");

  useEffect(() => {
    const timer = window.setTimeout(() => setWaveDone(true), WAVE_MS);
    return () => window.clearTimeout(timer);
  }, []);

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(""), 3800);
    return () => window.clearTimeout(timer);
  }, [notice]);

  useEffect(() => {
    let stop: (() => void) | undefined;
    void listenClickThrough((enabled) => setThrough(enabled))
      .then((fn) => {
        stop = fn;
      })
      .catch(() => undefined);
    return () => stop?.();
  }, []);

  // Сквозной режим могли включить из трея или с Ctrl+Alt+L, пока окна не было:
  // оболочка запомнила состояние, а страница применяет его при открытии.
  useEffect(() => {
    if (!isTauri()) return;
    void getClickThrough()
      .then((enabled) => (enabled ? setClickThrough(true) : undefined))
      .catch(() => undefined);
  }, []);

  const activeClip = waveDone ? clip : "wave";

  const status =
    connection !== "online"
      ? "нет связи"
      : voiceState === "speaking"
        ? "говорит"
        : voiceState === "thinking" || voiceState === "listening"
          ? "думает"
          : "рядом";

  const toggleThrough = async () => {
    const next = !through;
    const ok = await setClickThrough(next);
    if (ok) {
      setThrough(next);
      setNotice(next ? "Сквозной режим включён · Ctrl+Alt+L" : "Сквозной режим выключен");
    }
  };

  const listen = async () => {
    if (micBusy) return;
    setMicBusy(true);
    setNotice("Слушаю...");
    try {
      await api.listen();
      setNotice("Готово");
    } catch (error) {
      setNotice((error as Error).message);
    } finally {
      setMicBusy(false);
    }
  };

  return (
    <div className="relative flex h-full min-h-0 flex-col overflow-hidden bg-[var(--bg)] text-ink">
      <div aria-hidden className="pointer-events-none absolute inset-0">
        <div
          className="absolute inset-0"
          style={{ background: "radial-gradient(120% 70% at 50% 0%, var(--grad-1), transparent 62%)" }}
        />
        <div
          className="absolute inset-x-0 bottom-0 h-3/4"
          style={{ background: "radial-gradient(75% 55% at 50% 100%, var(--glow), transparent 72%)" }}
        />
        <div
          className="absolute inset-0 opacity-[0.07]"
          style={{
            backgroundImage:
              "linear-gradient(var(--line) 1px, transparent 1px), linear-gradient(90deg, var(--line) 1px, transparent 1px)",
            backgroundSize: "34px 34px",
          }}
        />
      </div>

      <header className="relative z-10 flex items-center gap-2 px-4 pt-4">
        <Sparkles size={14} className="text-accent" />
        <span className="text-[11px] font-semibold uppercase tracking-[0.22em] text-faint">Lyci</span>
        <span className="chip ml-auto">
          <StatusDot tone={connection === "online" ? "success" : "danger"} />
          {status}
        </span>
      </header>

      <div className="relative z-20 min-h-[84px] px-4 pt-3">
        <AnimatePresence>
          {subtitle && (
            <motion.div
              initial={{ opacity: 0, y: -8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -6 }}
              transition={{ duration: 0.2 }}
              className="glass relative rounded-2xl px-3.5 py-2.5 text-[13px] leading-relaxed text-ink shadow-glow"
            >
              <p className="line-clamp-4 whitespace-pre-wrap">{subtitle}</p>
              <span className="absolute -bottom-1.5 left-8 h-3 w-3 rotate-45 border-b border-r border-line bg-[var(--panel-solid)]" />
            </motion.div>
          )}
        </AnimatePresence>
      </div>

      <div className="relative z-10 min-h-0 flex-1 px-3 pb-2">
        <div className="relative h-full w-full">
          <div
            aria-hidden
            className="absolute inset-x-10 bottom-4 top-8 rounded-[50%] opacity-70 blur-2xl"
            style={{ background: "radial-gradient(circle at 50% 60%, var(--accent-soft), transparent 65%)" }}
          />
          <CharacterStage clip={activeClip} className="relative h-full w-full" />
        </div>
      </div>

      <div className="relative z-20 flex items-center justify-center gap-2 px-4 pb-2">
        <AnimatePresence>
          {notice && (
            <motion.span
              initial={{ opacity: 0, y: 4 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0 }}
              className="chip"
            >
              {notice}
            </motion.span>
          )}
        </AnimatePresence>
      </div>

      <footer className="glass relative z-20 flex items-center justify-center gap-2 rounded-none border-b-0 border-x-0 px-4 py-3">
        <button
          type="button"
          onClick={listen}
          disabled={micBusy}
          className={`flex h-11 items-center gap-2 rounded-2xl border border-strong px-4 text-sm font-medium transition ${
            micBusy ? "bg-accentSoft text-accent" : "bg-raised/70 text-ink hover:shadow-glow"
          }`}
          title="Слушать микрофон"
        >
          <Mic size={17} className={micBusy ? "animate-pulse text-accent" : "text-accent"} />
          {micBusy ? "Слушаю..." : "Слушать"}
        </button>
        {isTauri() && (
          <button
            type="button"
            onClick={toggleThrough}
            className={`icon-btn h-11 w-11 ${through ? "text-accent" : ""}`}
            title="Сквозной режим (Ctrl+Alt+L)"
          >
            <MousePointerClick size={17} />
          </button>
        )}
        <button
          type="button"
          onClick={() => void api.stopSpeech().catch(() => undefined)}
          className="icon-btn h-11 w-11"
          title="Остановить речь"
        >
          <VolumeX size={17} />
        </button>
      </footer>

      {through && (
        <div className="pointer-events-none absolute inset-x-0 bottom-24 z-30 flex justify-center">
          <span className="chip border-strong bg-panel px-3 py-2 text-[12px] text-accent shadow-glow">
            Сквозной режим · Ctrl+Alt+L
          </span>
        </div>
      )}
    </div>
  );
}
