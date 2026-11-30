import { ChevronRight } from "lucide-react";
import { useCharacterClip } from "../hooks/useCharacterClip";
import { openCharacterWindow } from "../lib/character";
import { useUiStore } from "../store/ui";
import { CharacterStage } from "./CharacterStage";

const LABELS: Record<string, string> = {
  idle: "рядом",
  talk: "говорит",
  think: "думает",
  laugh: "смеётся",
  wave: "машет",
};

/** Мини-аватар в сайдбаре: та же видео-модель, клик открывает окно персонажа. */
export function CharacterAvatar({ collapsed = false }: { collapsed?: boolean }) {
  const clip = useCharacterClip();
  const toast = useUiStore((state) => state.toast);

  const open = () => {
    openCharacterWindow().catch((error) => toast((error as Error).message, "error"));
  };

  return (
    <button
      type="button"
      onClick={open}
      title="Открыть окно персонажа"
      className={`group flex w-full items-center gap-3 rounded-2xl border border-line bg-raised/45 p-2 text-left transition hover:border-strong hover:bg-raised/70 ${
        collapsed ? "justify-center px-0" : ""
      }`}
    >
      <span
        className={`relative shrink-0 overflow-hidden rounded-xl border border-strong bg-[var(--bg-deep)] ${
          collapsed ? "h-[58px] w-[42px]" : "h-[92px] w-[62px]"
        }`}
      >
        <span
          aria-hidden
          className="absolute inset-0"
          style={{
            background:
              "radial-gradient(circle at 50% 18%, var(--accent-soft), transparent 62%), radial-gradient(circle at 50% 100%, var(--glow), transparent 70%)",
          }}
        />
        <CharacterStage clip={clip} className="relative h-full w-full" />
        {clip === "talk" && (
          <span className="absolute bottom-1 left-1/2 flex -translate-x-1/2 gap-0.5">
            <span className="h-1 w-1 animate-pulse rounded-full bg-accent" />
            <span className="h-1 w-1 animate-pulse rounded-full bg-accent [animation-delay:120ms]" />
            <span className="h-1 w-1 animate-pulse rounded-full bg-accent [animation-delay:240ms]" />
          </span>
        )}
      </span>

      {!collapsed && (
        <>
          <span className="min-w-0 flex-1">
            <span className="block text-[11px] font-semibold uppercase tracking-[0.16em] text-faint">
              Персонаж
            </span>
            <span className="mt-0.5 block truncate text-sm font-medium text-ink">Люси</span>
            <span className="mt-0.5 block text-[10px] text-dim">{LABELS[clip] ?? "рядом"}</span>
          </span>
          <ChevronRight
            size={14}
            className="shrink-0 text-faint transition group-hover:translate-x-0.5 group-hover:text-accent"
          />
        </>
      )}
    </button>
  );
}
