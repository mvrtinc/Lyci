import type { ThemeId } from "./types";

export interface ThemeMeta {
  id: ThemeId;
  name: string;
  hint: string;
  swatches: [string, string, string, string];
}

export const THEMES: ThemeMeta[] = [
  {
    id: "aurora",
    name: "Аврора",
    hint: "Бирюзовое стекло на глубоком хвойном фоне",
    swatches: ["#071719", "#10282B", "#55E5D0", "#E5F1EF"],
  },
  {
    id: "obsidian",
    name: "Обсидиан",
    hint: "Чёрное стекло с холодным циановым акцентом",
    swatches: ["#07080B", "#171A20", "#6FE3D2", "#EEF2F5"],
  },
  {
    id: "daylight",
    name: "Дневной",
    hint: "Светлая тема с нефритовым акцентом",
    swatches: ["#EEF4F4", "#FFFFFF", "#0F9B8A", "#0B2A29"],
  },
  {
    id: "terminal",
    name: "Терминал",
    hint: "Моноширинный интерфейс и зелёный люминофор",
    swatches: ["#030805", "#0A1C12", "#38FF7A", "#CCFFD8"],
  },
  {
    id: "sakura",
    name: "Сакура",
    hint: "Тёмная слива и розовый шёлк",
    swatches: ["#140D13", "#2B1927", "#FF9EC4", "#FBE9F1"],
  },
  {
    id: "graphite",
    name: "Графит",
    hint: "Нейтральный графит с тёплым янтарём",
    swatches: ["#101214", "#23282D", "#F0B45C", "#ECEFF1"],
  },
];
