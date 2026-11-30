import { invoke, isTauri } from "@tauri-apps/api/core";

export const CHARACTER_LABEL = "character";
const POSITION_KEY = "lyci.character.position";

interface WindowPosition {
  x: number;
  y: number;
}

function readPosition(): WindowPosition | null {
  try {
    const raw = localStorage.getItem(POSITION_KEY);
    if (!raw) return null;
    const data = JSON.parse(raw) as Partial<WindowPosition>;
    if (typeof data.x === "number" && typeof data.y === "number") {
      return { x: data.x, y: data.y };
    }
  } catch {
    /* повреждённое значение — откроем по центру */
  }
  return null;
}

function savePosition(position: WindowPosition): void {
  try {
    localStorage.setItem(POSITION_KEY, JSON.stringify(position));
  } catch {
    /* приватный режим — позиция просто не запомнится */
  }
}

/** Открыть окно персонажа: отдельное окно Tauri либо вкладка браузера в dev. */
export async function openCharacterWindow(): Promise<"tauri" | "browser"> {
  const url = `${location.origin}${location.pathname}#/character`;

  if (!isTauri()) {
    window.open(url, "lyci-character", "width=440,height=780,menubar=no,toolbar=no");
    return "browser";
  }

  const { WebviewWindow } = await import("@tauri-apps/api/webviewWindow");
  const existing = await WebviewWindow.getByLabel(CHARACTER_LABEL);
  if (existing) {
    await existing.show().catch(() => undefined);
    await existing.unminimize().catch(() => undefined);
    await existing.setFocus().catch(() => undefined);
    return "tauri";
  }

  const position = readPosition();
  const character = new WebviewWindow(CHARACTER_LABEL, {
    url,
    title: "Lyci — Персонаж",
    width: 440,
    height: 780,
    minWidth: 360,
    minHeight: 620,
    x: position?.x,
    y: position?.y,
    center: !position,
    resizable: true,
    decorations: true,
    alwaysOnTop: true,
    skipTaskbar: false,
  });

  void character
    .onMoved(({ payload }) => {
      savePosition({ x: payload.x, y: payload.y });
    })
    .catch(() => undefined);
  character.once("tauri://error", (event) => {
    console.error("Не удалось открыть окно персонажа", event.payload);
  });

  return "tauri";
}

/** Сквозной режим: клики проходят мимо окна персонажа. */
export async function setClickThrough(enabled: boolean): Promise<boolean> {
  if (!isTauri()) return false;
  try {
    await invoke("set_click_through", { enabled });
    return true;
  } catch (error) {
    console.error("Сквозной режим недоступен", error);
    return false;
  }
}

/** Текущее состояние сквозного режима (окно применяет его при открытии). */
export async function getClickThrough(): Promise<boolean> {
  if (!isTauri()) return false;
  try {
    return Boolean(await invoke<boolean>("get_click_through"));
  } catch {
    return false;
  }
}

/** Стартовое предупреждение оболочки (например, занятый Ctrl+Alt+L). */
export async function getStartupNotice(): Promise<string | null> {
  if (!isTauri()) return null;
  try {
    return (await invoke<string | null>("get_startup_notice")) ?? null;
  } catch {
    return null;
  }
}

export async function listenClickThrough(
  handler: (enabled: boolean) => void,
): Promise<() => void> {
  if (!isTauri()) return () => undefined;
  const { listen } = await import("@tauri-apps/api/event");
  return listen<boolean>("lyci:click-through", (event) => handler(Boolean(event.payload)));
}
