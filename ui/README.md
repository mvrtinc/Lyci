# Lyci Desktop 2.0

Desktop-интерфейс Lyci: React + TypeScript + Tailwind + Tauri 2.
Оболочка не содержит бизнес-логики — только отображение и команды.
Единственный владелец логики — Python-backend (`lyci_assistant/server.py`).

## Как это связано

```
Tauri / браузер
   │  HTTP  /api/*   (команды, чтение состояния)
   │  WS    /ws      (события: статусы, инструменты, поиск, HITL, проактив)
   ▼
FastAPI (lyci_assistant/api)  ──►  ApiService  ──►  существующий backend
   │                                              (OODA, RAG, память, TTS/STT)
   └── production: раздаёт ui/dist и вшивает runtime-токен
```

- Один рантайм: backend запускается через `lyci_assistant/server.py`; старые
  окна `main.py`/`settings_gui.py` удалены, второй экземпляр не поднимается.
- HTTP-команды идемпотентны, долгие операции сообщают результат событиями WS.
- Токен лежит в `%LOCALAPPDATA%\Lyci\runtime.json` (порт + токен). UI получает
  его из `window.__LYCI_TOKEN__`, который вшивает FastAPI при раздаче
  production-сборки. В dev его добавляет Vite-прокси заголовком.
- Ключи API наружу не отдаются: только флаг `*_set`.

## Разработка

```powershell
# 1. backend с API (dev-origin localhost:1420 разрешён)
python lyci_assistant/server.py --dev --port 8765

# 2. UI
cd ui
npm install
npm run dev          # http://localhost:1420
npm test             # регрессия восстановления профиля после запуска
```

Vite проксирует `/api` и `/ws` на `127.0.0.1:<port из runtime.json>`.

## Сборка

```powershell
cd ui
npm run build        # tsc -b && vite build -> ui/dist
```

После сборки достаточно открыть `http://127.0.0.1:8765/` — FastAPI отдаст SPA,
вшив токен в `index.html`.

## Tauri

На этой машине установлены Rust (rustup, toolchain MSVC) и Visual Studio
Build Tools 2022 с workload «Разработка классических приложений на C++»
(MSVC + Windows SDK). Повторная установка не нужна.

```powershell
cd ui
npm run tauri dev
npm run tauri build
```

**Цельная сборка дистрибутива** (sidecar PyInstaller + ресурсы + NSIS) —
из корня проекта, без ручных шагов:

```powershell
python -X utf8 build_exe.py   # backend, Tauri, NSIS и полный portable
```

- Готовое приложение: `ui\src-tauri\target\release\lyci-desktop.exe`.
- Инсталлятор: `ui\src-tauri\target\release\bundle\nsis\Lyci_2.0.0_x64-setup.exe`.
- Portable с моделью XTTS: `dist\Lyci\Lyci.exe` вместе с `backend` и `voices`.
- Установщик использует Edge TTS по умолчанию и не включает тяжёлую модель XTTS.
- Записываемый профиль EXE находится в `%LOCALAPPDATA%\Lyci\profile`.
- Запуск без консоли — двойной клик по `ЗАПУСК.bat` в корне проекта
  (он же запускает backend, если тот ещё не работает).
- Оболочка ждёт `runtime.json`, при необходимости поднимает backend
  (`resources/backend/lyci-server.exe`, затем `lyci_assistant/server.py`)
  и открывает окно на локальный адрес backend-а.
- Закрытие окна прячет приложение в трей; выход — через меню трея.
- Если нужен свой адрес UI: переменная `LYCI_UI_URL`
  (например, `http://localhost:1420/`).
- Раскладка ресурсов и что кладётся в дистрибутив:
  `src-tauri/resources/backend/README.md`.

## Окно персонажа

Персонаж — это видео-модель (5 прозрачных VP9 WebM в `ui/public/character`),
а не 3D-рендер и не PySide6-окно. Отдельное Tauri-окно `character` открывается
кнопкой «Персонаж», мини-аватаром в сайдбаре или из меню трея. В браузере
вместо Tauri-окна открывается вкладка `#/character`.

- состояния: `idle` — обычное, `think` — «Думаю...», `talk` — речь TTS,
  `laugh` — весёлый ответ (один цикл), `wave` — при открытии окна;
- субтитры-облачко показывают последнюю реплику 15 секунд;
- кнопка «Слушать» вызывает `POST /api/mic/listen`;
- `Ctrl+Alt+L` (и пункт трея) включает сквозной режим — клики проходят мимо окна;
- эмоции приходят событием WS `avatar.emotion`; логика эмоции остаётся в
  `lyci_assistant/gui/animations.py`, UI только выбирает клип;
- мини-аватар в сайдбаре показывает те же `idle/talk/think/laugh`.

Пересобрать клипы из экспорта ComfyUI (нужны `opencv-python`, `numpy`, `ffmpeg`):

```powershell
python ui/scripts/build_character_assets.py --source "C:\path\comfy-export.zip"
```

Скрипт вырезает однотонный фон по кадрам, сшивает зацикленные клипы без рывка
и кодирует VP9 + alpha. Подробности — `ui/public/character/README.md`.

## Структура

```
ui/src/
  components/   Sidebar, TopBar, ChainPanel, SettingsModal, CharacterStage, ui-kit
  views/        Чат, Архив, Skills, Проекты, Заметки, Закреплённые, CharacterApp
  settings/     Память (факты/wiki/таймлайн), Автоматизация (автономия/HITL)
  hooks/        useRealtime — подписка на WS-события, useCharacterClip — клипы
  store/        Zustand: ui (темы), chat, system, local, avatar
  lib/          api-клиент, типы, форматирование, темы, character (окно Tauri)
```

## Что важно не сломать

- **Заметки, проекты, закреплённые** — локальное состояние интерфейса
  (`localStorage`), не `documents` RAG и не `goals`.
- **Архив** — реальные `dialogues/*.jsonl`, без копий и выдуманных сессий.
- **Цепочка действий** — только фактические события backend-а.
- **Автономия** меняется через API и сохраняется в `settings.yaml` +
  `users.autonomy_level`.
- **Темы** (Аврора, Обсидиан, Дневной, Терминал, Сакура, Графит) меняют всё
  приложение и сохраняются.
- **Язык интерфейса** — русский.

## Горячие клавиши

| Клавиши | Действие |
| --- | --- |
| `Enter` | отправить сообщение |
| `Shift+Enter` | новая строка |
| `Ctrl+N` | новая сессия |
| `Ctrl+,` | настройки |
| `Ctrl+Alt+L` | сквозной режим окна персонажа (глобально) |
| `Esc` | закрыть модальное окно |
