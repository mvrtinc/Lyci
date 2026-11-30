import { PanelRightClose, PanelRightOpen, Settings2, Sparkles, UserRound } from "lucide-react";
import type { ReactNode } from "react";
import { openCharacterWindow } from "../lib/character";
import { useChatStore } from "../store/chat";
import { useUiStore } from "../store/ui";
import { Button, StatusDot } from "./ui";

export function TopBar({
  title,
  subtitle,
  actions,
}: {
  title: string;
  subtitle?: string;
  actions?: ReactNode;
}) {
  const connection = useChatStore((state) => state.connection);
  const chainOpen = useUiStore((state) => state.chainOpen);
  const setChainOpen = useUiStore((state) => state.setChainOpen);
  const openSettings = useUiStore((state) => state.openSettings);
  const toast = useUiStore((state) => state.toast);

  const openCharacter = async () => {
    try {
      await openCharacterWindow();
    } catch (error) {
      toast((error as Error).message, "error");
    }
  };

  return (
    <header className="flex shrink-0 items-center gap-4 border-b border-line px-5 py-3.5">
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <h1 className="truncate text-[17px] font-semibold tracking-tight text-ink">{title}</h1>
          <span className="chip">
            <StatusDot tone={connection === "online" ? "success" : connection === "connecting" ? "warn" : "danger"} />
            {connection === "online" ? "online" : connection === "connecting" ? "подключение" : "offline"}
          </span>
        </div>
        {subtitle && <p className="mt-0.5 truncate text-xs text-faint">{subtitle}</p>}
      </div>

      <div className="flex items-center gap-2">
        {actions}
        <Button variant="subtle" size="sm" onClick={openCharacter} title="Открыть окно персонажа">
          <UserRound size={14} />
          <span className="hidden xl:inline">Персонаж</span>
        </Button>
        <button
          type="button"
          className={`icon-btn ${chainOpen ? "text-accent" : ""}`}
          onClick={() => setChainOpen(!chainOpen)}
          title={chainOpen ? "Скрыть цепочку" : "Показать цепочку действий"}
        >
          {chainOpen ? <PanelRightClose size={16} /> : <PanelRightOpen size={16} />}
        </button>
        <button
          type="button"
          className="icon-btn"
          onClick={() => openSettings()}
          title="Настройки"
        >
          <Settings2 size={16} />
        </button>
      </div>
    </header>
  );
}

export function BrandMark() {
  return (
    <span className="flex items-center gap-1.5 text-[11px] uppercase tracking-[0.18em] text-faint">
      <Sparkles size={11} className="text-accent" />
      Lyci
    </span>
  );
}
