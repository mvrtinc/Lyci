# Lyci 2.0 — полное техническое описание программы

**Версия документа:** 1.0 · **Дата:** 26.11.2026 · **Версия продукта:** 2.0.0 (`com.lyci.desktop`)
**Аудитория:** разработчик, архитектор, технический владелец проекта. Документ описывает не «как нажать кнопку», а **как устроена программа изнутри**, почему выбраны именно такие решения, где проходят границы между подсистемами и какие существуют ограничения.

---

## Оглавление

1. [Что такое Lyci и главные принципы](#1-что-такое-lyci-и-главные-принципы)
2. [Технический стек и карта репозитория](#2-технический-стек-и-карта-репозитория)
3. [Высокоуровневая архитектура](#3-высокоуровневая-архитектура)
4. [Запуск: от двойного клика до готового окна](#4-запуск-от-двойного-клика-до-готового-окна)
5. [Конфигурация и секреты](#5-конфигурация-и-секреты)
6. [Жизненный цикл одного запроса](#6-жизненный-цикл-одного-запроса)
7. [Слой LLM: провайдеры, fallback, function calling](#7-слой-llm-провайдеры-fallback-function-calling)
8. [OODA-цикл и проактивный движок](#8-ooda-цикл-и-проактивный-движок)
9. [Память и RAG: три независимых хранилища](#9-память-и-rag-три-независимых-хранилища)
10. [Инструменты, HITL, аудит и безопасность](#10-инструменты-hitl-аудит-и-безопасность)
11. [Речь: TTS, STT и realtime-контур](#11-речь-tts-stt-и-realtime-контур)
12. [Фронтенд: React, Zustand, WebSocket](#12-фронтенд-react-zustand-websocket)
13. [Окно персонажа: видео-аватар](#13-окно-персонажа-видео-аватар)
14. [Desktop-оболочка Tauri](#14-desktop-оболочка-tauri)
15. [Файлы данных и то, что не попадает в git](#15-файлы-данных-и-то-что-не-попадает-в-git)
16. [Сборка, тесты и разработка](#16-сборка-тесты-и-разработка)
17. [Последние Changes: исправления 1–6 и чистка](#17-последние-changes-исправления-16-и-чистка)
18. [Известные нюансы и ограничения](#18-известные-нюансы-и-ограничения)
19. [Как расширять программу](#19-как-расширять-программу)
20. [Глоссарий и справочные таблицы](#20-глоссарий-и-справочные-таблицы)

---

## 1. Что такое Lyci и главные принципы

Lyci — локальный голосовой ИИ-ассистент с собственным «лицом»: видео-аватаром в отдельном окне, диалоговым интерфейсом, долговременной памятью и проактивным поведением. Программа состоит из **трёх уровнях**:

1. **Desktop-оболочка (Tauri 2, Rust)** — тонкий слой: запускает бэкенд, держит окна, трей, глобальный хоткей, сквозной режим. Никакой бизнес-логики.
2. **Бэкенд (Python, FastAPI, uvicorn)** — единая точка истины: диалог, LLM, память, инструменты, речь, автоматизация, WebSocket-шина и раздача web-UI.
3. **Внешние локальные сервисы** — `llama-server` (локальная LLM на Vulkan/CPU), PostgreSQL/pgvector (проактивная память), Windows DPAPI (шифрование секретов), браузер/системные приложения (инструменты).

Ключевые архитектурные принципы:

- **Локальность.** Основной диалог и память не требуют облака: локальная модель `qwen2.5-3b` через llama.cpp, fallback на облачные провайдеры только при необходимости.
- **Единый бэкенд.** Web-интерфейс, окно персонажа и реальный голосовой контур обращаются к одному и тому же процессу `server.py` по HTTP + WebSocket. Состояние не рассинхронизируется: WebSocket доставляет события всем подписчикам.
- **Тонкий клиент.** React не содержит бизнес-логики: он отображает события и отправляет команды. Даже эмоции аватара приходят с бэкенда (`avatar.emotion`).
- **Безопасность по умолчанию.** Токен на каждый запуск, сравнение через `hmac.compare_digest`, секреты шифруются DPAPI, пользовательские данные не попадают в git, опасные действия требуют подтверждения (HITL).
- **Отказоустойчивость через деградацию.** Нет PostgreSQL → OODA отключается, диалог продолжается на обычном LLM. Нет llama → переход на OpenCode CLI. Нет XTTS → Edge/Silero. Нет VLM → только OCR.

---

## 2. Технический стек и карта репозитория

| Слой | Технологии |
|---|---|
| Desktop | Tauri 2.12, Rust, `tauri-plugin-tray-icon`, `tauri-plugin-global-shortcut`, WRY/WebView2, NSIS |
| Frontend | React 18/19, TypeScript, Vite 6.4.6, Tailwind CSS, Framer Motion, Zustand (persist), React Router (HashRouter), Lucide |
| Backend | Python 3.13, FastAPI, uvicorn, Pydantic, asyncio + потоки, httpx/openai |
| LLM | локальный llama.cpp (`llama-server.exe`), OpenCode CLI, GigaChat, OpenAI-совместимый провайдер (Qwen/Gemini) |
| Память | JSON/NetworkX (`memory_system`), legacy JSON или ChromaDB (RAG Люси), PostgreSQL + pgvector + FTS (проактивный движок) |
| Речь | `edge-tts`, Silero TTS, Coqui XTTS-v2, `pygame` (вывод звука), `SpeechRecognition` + Google Web Speech, `sounddevice` + Silero VAD, `mss`/winocr/RapidOCR (зрение) |
| Сборка | PyInstaller 6.21 (`--onedir`, sidecar `lyci-server`), npm, cargo, NSIS |

### Карта каталогов

```
lyci alfa ver 2.0/
├─ ЗАПУСК.bat                  # основной пользовательский запуск
├─ build.bat                   # сборка Desktop-приложения
├─ requirements.txt            # Python-зависимости (единый источник)
├─ xtts_engine.py              # локальный XTTS-v2: загрузка модели, синтез, патч torchcodec
├─ xtts_download.py            # скачивание модели с Hugging Face
├─ install_xtts.py/.bat        # мастер установки голоса
├─ models/                     # веса XTTS (~1,99 ГБ; в git не попадают)
├─ voices/                     # reference.wav для клона голоса
├─ lyci_assistant/             # ЯДРО: бэкенд, ядро ассистента, инструменты, realtime
│  ├─ server.py                # точка входа FastAPI + uvicorn
│  ├─ config.py                # AppConfig (69 полей), загрузка/сохранение, DPAPI
│  ├─ config.json              # рабочий конфиг (в git не попадает)
│  ├─ api/                     # app.py (маршруты), service.py (бизнес-обвязка), events.py, schemas.py
│  ├─ core/                    # assistant.py, llm_client.py, memory_bridge.py, proactive_bridge.py,
│  │                           # rag_system.py, tts_engine.py, stt_engine.py, file_tools.py,
│  │                           # system_tools.py, web_search.py, scenarios.py, llama_server.py …
│  ├─ realtime/                # service.py, audio_manager.py, vision_manager.py, pipeline.py
│  ├─ gui/animations.py        # липсинк, idle-анимации, emotion_from_text
│  ├─ databases/, chroma_db/   # пользовательские данные
│  ├─ dialogues/               # история диалогов *.jsonl
│  ├─ logs/                    # вращающийся лог lucy.log
│  └─ tests/                   # 203 теста (pytest)
├─ memory_system/              # граф знаний, wiki, таймлайн, кэш (JSON)
├─ proactive_assistant/        # OODA-движок, PostgreSQL/pgvector, планировщик, tools, промпты
│  ├─ src/assistant/           # app.py, config.py, ooda/, tools/, memory/, rag/, scheduler/, llm/
│  ├─ db/schema.sql            # схема БД (pgvector, FTS, HNSW, GIN)
│  └─ config/settings.yaml     # промпты, режимы, автономия, крон-задачи
└─ ui/                         # frontend + desktop shell
   ├─ src/                     # App.tsx, views/, components/, hooks/, store/, lib/
   ├─ public/character/        # 5 прозрачных VP9 webm + poster.png
   ├─ scripts/                 # build_character_assets.py (конвейер ассетов)
   ├─ dist/                    # собранный фронтенд (раздаётся бэкендом)
   └─ src-tauri/               # Rust-оболочка, tauri.conf.json, ресурсы sidecar
```

---

## 3. Высокоуровневая архитектура

```mermaid
flowchart TB
  subgraph Desktop["Tauri 2 (Rust)"]
    T[Трей + Ctrl+Alt+L] --> W[WebviewWindow main / character]
    W --> R[resolve_url: runtime.json → порт]
    R --> S[spawn backend / подключиться к существующему]
  end

  subgraph Frontend["React (HashRouter)"]
    UI[ChatView / Settings / Archive / Skills …]
    CH[CharacterApp: видео-аватар]
    ST[Zustand stores: chat, ui, system, avatar, local]
    WS[useRealtime: WebSocket /ws]
    API[lib/api.ts: HTTP /api/*]
  end

  subgraph Backend["Python: server.py"]
    APP[FastAPI app.py: маршруты + токен]
    SVC[ApiService: оркестрация, lock'и, to_thread]
    ASS[ LucyAssistant: ядро диалога]
    EVT[EventHub: потокобезопасная шина 200 событий]
    OODA[OODAOrchestrator: observe→orient→decide→act]
    LLML[LLMClient: GigaChat/Qwen/OpenCode + tools]
    MEM[MemoryBridge + RAG + Chroma]
    TTS[TTSEngine + XTTS/Silero/Edge]
    STT[STTEngine + Google Speech]
    RT[RealtimeService: AudioManager + VisionManager]
  end

  subgraph External["Локальные зависимости"]
    LLAMA[llama-server.exe + gguf 2 ГБ]
    PG[(PostgreSQL 15 + pgvector)]
    SYS[Windows: DPAPI, mic, экран, Chrome]
  end

  S --> APP
  UI --> API --> APP
  UI --> WS --> EVT
  CH --> WS
  APP --> SVC --> ASS
  SVC --> EVT
  ASS --> OODA --> PG
  ASS --> LLML --> LLAMA
  ASS --> MEM
  ASS --> TTS --> SYS
  ASS --> STT --> SYS
  RT --> EVT
  TTS --> CH
```

**Важный момент:** бэкенд сам раздаёт собранный интерфейс (`ui/dist`), встраивая токен в `index.html`. Поэтому «программа» — это один процесс Python + тонкая оболочка, а не отдельный web-сервер и отдельный фронтенд.

---

## 4. Запуск: от двойного клика до готового окна

### 4.1. Три режима запуска

| Режим | Команда | Что происходит |
|---|---|---|
| Пользовательский | `ЗАПУСК.bat` | поднимает `pg-assistant` (если нужно) → если есть `lyci-desktop.exe`, стартует его → иначе запускает `python lyci_assistant\server.py` и открывает браузер |
| Разработка | `npm run tauri dev` | Vite `:1420` + Tauri в debug; Rust предпочитает живой Vite, если он поднят (HMR) |
| Дистрибутив | `Lyci_2.0.0_x64-setup.exe` → `Lyci.exe` | Tauri ищет sidecar в `resources/backend/lyci-server.exe`, затем `backend/lyci_assistant/server.py`, затем локальный исходный проект |

### 4.2. Стартап бэкенда (`lyci_assistant/server.py:149-220`)

1. **Разбор аргументов** `build_parser()` (`server.py:140-146`): `--port` (по умолчанию `LYCI_PORT` или `8765`), `--host` (`127.0.0.1`), `--dev`.
2. **Очистка прокси** `sanitize_proxy_env()` (`core/proxy_guard.py:19-47`): удаляются переменные SOCKS, выставляется `NO_PROXY=*`. Причина: на Windows системный SOCKS из реестра ломает `httpx`/`urllib`.
3. **Конфиг** `load_config()` (`config.py:531-550`): `config.json` → legacy-конфиг родителя → env-переопределения → расшифровка DPAPI.
4. **Логирование** `setup_logging()` (`core/logger.py:54-79`): `RotatingFileHandler` 2 МБ × 5, перехват `sys.excepthook` и `threading.excepthook`, запись необработанных исключений в `lucy.uncaught`.
5. **Локальная LLM** `_bootstrap_llama()` (`server.py:89-112`):
   - если `llm_provider == "openai_compat"` и URL локальный → `LLAMAServer.ensure_started()`; при успехе URL переписывается на `http://127.0.0.1:<port>/v1`; при неудаче — принудительный переход на `opencode_cli`;
   - если `llama_autostart`, но провайдер другой — сервер поднимается в фоне и служит fallback.
   - `LLAMAServer` ищет `llama-server.exe` (сначала `vulkan/`, затем корень) и `.gguf` в кандидатах: `config.llama_server_dir`, `LLAMA_HOME`, `~/llama.cpp`, `C:\llama.cpp` (`core/llama_server.py:49-81`). Команда: `-c 16384 -np 2 -t 8 -b 2048 --alias …`, health `/health`, таймаут 120 с.
6. **Объекты ядра** (`server.py:159-166`): `EventHub()` → `LucyAssistant(config)` (создаёт `FileManager`, `LLMClient`, RAG, `MemoryBridge`, `TTSEngine`, `STTEngine`, `ScenarioEngine`, `ProactiveBridge`, восстанавливает 8 последних реплик из `dialogues/*.jsonl`) → токен `secrets.token_urlsafe(32)` → `ApiService` → `bind_callbacks()`.
7. **Свободный порт** `_free_port()` (`server.py:59-68`): первая свободная из 20 портов, начиная с желаемого (8765–8784). **Отсюда проистекает вся сложность прокси и `ЗАПУСК.bat`** — хардкод 8765 не работает после перезапуска.
8. **Lifespan** (`server.py:172-202`):
   - `events.bind_loop()` — до этого публикации молча теряются;
   - `_write_runtime_file()` — атомарная запись `%LOCALAPPDATA%\Lyci\runtime.json` (`.tmp` → `replace`, best-effort chmod);
   - `events.publish("server.ready")`;
   - `_start_proactive()` — демон-поток `proactive-start`, старт OODA-bridge и (если включён) realtime-контура;
   - на выходе: `service.shutdown()` → `local_server.stop()` → удаление `runtime.json`.
9. **uvicorn** (`server.py:206-217`): `log_config=None`, `access_log=False`, `log_level="warning"`, `server.run()`.

### 4.3. Что лежит в `runtime.json`

```json
{
  "pid": 8284,
  "host": "127.0.0.1",
  "port": 8765,
  "url": "http://127.0.0.1:8765",
  "ws": "ws://127.0.0.1:8765/ws",
  "token": "<32 байта base64>",
  "version": "2.0",
  "dev_mode": false,
  "started_at": 1794949075.8
}
```

Этот же файл читают: Tauri (`lib.rs:39-77`), Vite-прокси (`vite.config.ts:15-24`) и `ЗАПУСК.bat`. Токен отсюда бэкенд вставляет в `<head>` раздаваемого `index.html` как `window.__LYCI_TOKEN__` (`api/app.py:375-398`), откуда его берёт `lib/api.ts`.

### 4.4. Разрешение URL оболочкой (`ui/src-tauri/src/lib.rs:194-225`)

`LYCI_UI_URL` → в debug живой Vite на `:1420` → 1 с ожидания уже запущенного бэкенда → `start_backend()` + ожидание до **75 с** → `data:URL` с сообщением об ошибке, если не помогло.Backend с флагом Windows `CREATE_NO_WINDOW = 0x08000000` (`lib.rs:149-154`) — консоль не мешает экрану.

**Нюанс:** в `ЗАПУСК.bat` порт перечитывается из `runtime.json` **на каждой итерации** цикла health-check (цикл до 60 попыток), иначе старый порт из прошлого запуска давал `ECONNREFUSED`.

---

## 5. Конфигурация и секреты

### 5.1. `AppConfig` (`lyci_assistant/config.py:356-440`)

Датакласс на 69 полей, сгруппированных по смыслу:

| Группа | Примеры полей | Значение по умолчанию |
|---|---|---|
| LLM | `llm_provider`, `model`, `qwen_base_url`, `timeout`, `max_tokens`, `temperature` | `edge` TTS, GigaChat/Qwen в зависимости от конфига |
| TTS | `tts_engine`, `edge_tts_voice`, `edge_tts_rate`, `xtts_reference_wav`, `tts_volume` | `edge`, `ru-RU-SvetlanaNeural`, `+30%` |
| STT | `stt_listen_timeout`, `stt_phrase_limit`, `stt_continue_timeout` | 8 с / 45 с / 2.5 с |
| Память/RAG | `rag_use_chroma`, `chroma_db_dir`, `rag_top_k`, `rag_experience_min_rating` | `False`, 3, 4 |
| Проактивность | `autonomy_level`, `daily_budget`, `scenarios_enabled` | 3 / 3 / True |
| Realtime | `realtime_enabled`, `realtime_vlm_enabled`, `realtime_barge_in_ms`, `realtime_end_silence_ms` | False / False / 96 / 600 |
| Пути | `base_dir`, `project_root`, `log_file`, `llama_server_dir`, `llama_model_path` | Relative to BASE_DIR |

`BASE_DIR` в обычном режиме — каталог `lyci_assistant/`, в **frozen** (PyInstaller) — каталог `sys.executable` (`config.py:13-16`). Это критично для сборки: `databases/`, `chroma_db/`, `logs/`, `dialogues/`, `config.json` создаются **рядом с исполняемым файлом**, а не в исходниках.

### 5.2. Загрузка (`config.py:480-550`)

1. `_load_json_config(CONFIG_PATH)` → `{}` если файла нет.
2. `_merge_legacy_config()` — подхват старых ключей из родительского `config.json` (только если newValue отсутствует).
3. env имеет приоритет: `GIGACHAT_API_KEY`, `QWEN_API_KEY`, `QWEN_BASE_URL`, `OPENAI_COMPAT_API_KEY`, `OPENAI_COMPAT_BASE_URL`.
4. `AppConfig.from_dict()` (`config.py:458-477`).convert'ит пути в `Path`, кортежи, расшифровывает секреты.
5. Если `system_prompt` пуст — подставляется встроенный `SYSTEM_PROMPT`.

### 5.3. DPAPI (`config.py:257-353`)

`SECRET_FIELDS = ("api_key", "qwen_api_key")`. `save()` шифрует через `crypt32.CryptProtectData` с `CRYPTPROTECT_UI_FORBIDDEN`, кодирует base64 и добавляет префикс `dpapi:`; `from_dict()` расшифровывает. На не-Windows шифрование превращается в пустую строку. Ключ привязан к учётной записи Windows: перенос `config.json` на другой профиль даёт пустой ключ **без ошибки**.

**API никогда не отдаёт ключи**: `settings_payload()` (`api/service.py:769-831`) возвращает только булевы флаги `api_key_set` / `qwen_api_key_set`. Через UI можно заменить `qwen_api_key`, но **не** `api_key` GigaChat — его можно задать только в `config.json` или через env.

### 5.4. Другие конфигурации

- `proactive_assistant/config/settings.yaml` — промпты OODA, уровень автономии, дневной бюджет, risk-список, крон-расписание, пороги памяти. Изменяется через `/api/automation/autonomy` с созданием `.yaml.bak`.
- `proactive_bridge.py:31` — DSN PostgreSQL по умолчанию: `postgresql://assistant:assistant@127.0.0.1:5432/assistant`.
- UI-настройки (тема, compact, motion, заметки, проекты, закреплённое) — в `localStorage` (`lyci.ui`, `lyci.local`) и **не** попадают в память ассистента.

---

## 6. Жизненный цикл одного запроса

### 6.1. Текстовый запрос из чата

```mermaid
sequenceDiagram
  participant U as Пользователь
  participant UI as ChatView / api.ts
  participant API as FastAPI app.py
  participant SVC as ApiService
  participant ASS as LucyAssistant
  participant MEM as Memory + RAG
  participant OODA as OODAOrchestrator
  participant LLM as LLMClient / llama
  participant WS as EventHub → /ws
  participant TTS as TTSEngine

  U->>UI: Enter (текст)
  UI->>API: POST /api/chat/turn + X-Lyci-Token
  API->>SVC: require_token → run_turn()
  SVC->>WS: turn.started
  SVC->>ASS: asyncio.to_thread(process_text)
  ASS->>ASS: _process_lock (неблокирующий), tts.stop(), "Думаю..."
  ASS->>ASS: scenarios.try_run() — быстрый сценарий?
  alt сценарий сработал
    ASS-->>ASS: готовый ответ
  else обычный путь
    ASS->>MEM: memory.query_context() + rag.build_context()
    MEM-->>ASS: факты, опыт, недавний диалог
    ASS->>OODA: _ask_via_ooda(text, context)
    OODA-->>ASS: ответ или None
    alt OODA недоступен
      ASS->>LLM: llm.ask(text, context) + proactive.remember()
    else ответ есть
      ASS->>LLM: append_exchange() ( история OODA )
    end
  end
  ASS->>WS: chat.status / chat.user / chat.assistant / avatar.emotion
  ASS->>ASS: _commit_turn(): извлечь факты → memory.ingest → jsonl → pending experience
  ASS->>TTS: speak(answer, on_volume=lip_sync)
  TTS->>UI: event voice.state / громкость → подсказки аватара
  SVC-->>API: {reply, turn_id, duration_ms}
  API-->>UI: JSON
  UI->>WS: события уже пришли (дубли подавляются по pendingUserText)
```

Ключевые детали:

- `process_text()` (`core/assistant.py:404-440`) держит **неблокирующий** `_process_lock`: если пользователь успел отправить ещё запрос, он получает «Подожди секунду…», а не очередь.
- `generate_reply()` (`assistant.py:442-480`) — «чистая» функция генерации без lock, TTS и записи: её же вызывает realtime-контур.
- `_commit_turn()` (`assistant.py:482-490`) — единственное место, где ответ «закрепляется»: `rag.extract_and_save_facts` → `memory.ingest` → `_save_dialogue` (файл `dialogues/YYYY-MM-DD.jsonl`) → `_set_pending_exchange` (позже оценка 4+ превращает пару в «опыт»).
- `ApiService.run_turn()` (`service.py:477-494`) выносит блокирующий `process_text` в `asyncio.to_thread`, поэтому event loop FastAPI не блокируется на 10–60 секунд генерации.
- WebSocket-события приходят **до** HTTP-ответа, поэтому UI не зависит от ordering: `addServerUser()` дедуплицирует по `pendingUserText`, `ensureAssistant()` переиспользует «думающее» сообщение.

### 6.2. Голосовой запрос (кнопка микрофона)

`POST /api/mic/listen` (`api/app.py:146-148`) → `ApiService.listen_once()` (`service.py:511-520`):

1. `nonblocking _voice_lock` — если микрофон уже занят, **409** «Микрофон уже слушает».
2. `voice.state = "listening"` → UI показывает состояние.
3. `assistant.listen_once()` в отдельном потоке → `STTEngine.listen()` (`core/stt_engine.py:90-129`): калибровка фона 0.8 с, `sr.Microphone`, `recognize_google(audio, language="ru-RU")` внутри `without_proxy_env()`, `timeout=stt_listen_timeout`, `phrase_time_limit=45`, вторая фраза-продолжение при паузе менее `stt_continue_timeout`.
4. Применение `apply_stt_corrections` (`core/stt_corrections.py:7-56`): «квн/квен/q в n» → Qwen, «гига чат» → GigaChat, «раг» → RAG, «втубер» → VTuber.
5. Exit-команды («выход», «стоп», «пока», «хватит») и команды оценки обрабатываются **до** генерации, затем обычный `process_text`.
6. В `finally` — `voice.state = "idle"` и снятие lock.

**Важно:** «YouTube» в голосовом пути — не STT-движок, а алиас в `core/system_tools.py:20-37` (`youtube/ютуб/ютюб → https://www.youtube.com`), открывается Chrome-first. Простая фраза «открой youtube» НЕ запускает веб-поиск.

### 6.3. Оценка и обучение

- `/api/chat/rate` (`1..5`) → `assistant.rate_last_response()`. Оценка ≥ `RATING_DEFAULT=3` (фактически порог «опыта» 4) превращает последнюю пару в `add_experience` с текстом вопроса и тегами — этот опыт потом подмешивается в RAG-контекст (`rag_experience_min_rating=4`).
- `/api/chat/new` очищает историю LLM и публикует `chat.cleared`.
- Извлечение фактов (`LLMClient.extract_facts`, `llm_client.py:636-670`) пропускается для OpenCode CLI и фильтруется `is_valid_user_fact()` (`core/fact_validation.py:81-98`) от мусора («факты отсутствуют», «строка ответа», киберпанк-артефактов старых версий).

---

## 7. Слой LLM: провайдеры, fallback, function calling

### 7.1. Выбор провайдера (`core/llm_client.py:584-634`)

| Условие | Провайдер | Особенности |
|---|---|---|
| `llm_provider == "opencode_cli"` | `OpenCodeCLIProvider` (`core/opencode_cli_provider.py`) | `opencode run --format json --model …`, timeout ≥300 с, жёстко отключённые инструменты, парсер JSON-событий, человекочитаемая ошибка «исчерпан дневной лимит» |
| `qwen` / `openai_compat` | `QwenProvider` (`core/qwen_provider.py`) | `openai.OpenAI(base_url, timeout, max_retries=1)`, function calling, fallback на локальную llama |
| иначе | GigaChat SDK | ключ из `config.api_key`, `verify_ssl_certs`, function calling через GigaChat `Function` |

**Fallback на локальную llama** (`qwen_provider.py:69-98`) работает только если `fallback_enabled`, провайдер `openai_compat` и основной URL **не** локальный. Транзиентные ошибки: `APIConnectionError`, `APITimeoutError`, `RateLimitError`, HTTP 429/500/502/503/504. Резервный клиент: `http://127.0.0.1:<llama_port>/v1`, timeout ≥60 с, `max_retries=0`.

> **Критичная защита** (`qwen_provider.py:177-183`): если инструмент уже был выполнен (`tool_state["used"]`), fallback **не применяется** — иначе повтор запроса мог бы повторить удаление файла или отправку письма.

Фильтр контента Qwen (`is_content_inspection_error`, `qwen_provider.py:30-32`) вызывает `LLMClient._qwen_complete_safe()` (`llm_client.py:332-342`): повтор с минимальным промптом **без** RAG и истории.

### 7.2. Function calling

`core/llm_tools.py` технические константы: `MAX_TOOL_ITERATIONS = 8`, `MAX_DUPLICATE_TOOL_CALLS = 1` (`llm_tools.py:321-322`). Набор инструментов выбирается по intent-детекторам (`_should_use_tools()`, `llm_client.py:344-405`) с отдельными сессиями для кода/системы/веба. Цикл вызовов: `_ask_gigachat_with_tools()` (`llm_client.py:443-524`) или `QwenProvider.complete_with_tools()` (`qwen_provider.py:151-294`). Сообщения с tool_calls сохраняются вместе с `extra_content.thought_signature` для Gemini (`qwen_provider.py:232-238`).

Три набора инструментов:

1. **Файлы проекта** — `find_project_files`, `read_project_file`, `create_project_file`, `rewrite_project_file`, `append_to_project_file`.
2. **Система** — `open_url`, `launch_app`, `open_path`, `list_dir`, `move_path`, `copy_path`, `delete_path`.
3. **Веб** — `web_search(query, open?)`, `fetch_page(url)`.

(`create_dir`/`create_file` есть в `SystemController`, но не выведены в схему function calling — доступны через OODA-bridge.)

### 7.3. Отдельный LLM OODA-движка

`proactive_assistant/config/settings.yaml`: `llm_main` и `llm_cheap` — Gemini через OpenAI-совместимый endpoint, fallback — локальный `qwen2.5-3b` на `127.0.0.1:8080/v1`. Ключи читаются **только из env** (`api_key_env`). `FailoverChat` (`assistant/llm/failover.py:39-115`): `trip_after=2`, `cooldown_s=60`, transient 429/503 не «залипают». Промпты используют стабильный префикс (для prefix-cache llama.cpp): вставляются autonomy level, модель, список инструментов в конец.

---

## 8. OODA-цикл и проактивный движок

### 8.1. Мост в бэкенд (`lyci_assistant/core/proactive_bridge.py`)

`ProactiveBridge` поднимает **свой asyncio-loop в daemon-потоке `proactive-bridge`** (`_run`, `proactive_bridge.py:322-360`) — это нужно, потому что FastAPI и OODA живут в разных event loop'ах. Вызовы из бэкенда идут через `run_coroutine_threadsafe` с таймаутами: старт 60 с, `handle` 180 с, `resolve_hitl` 60 с, смена автономии 20 с, остановка 15 с.

При старте:

- `sys.path += <repo>/proactive_assistant/src` (динамический импорт `assistant.*`);
- `ASSISTANT_DATABASE_URL` по умолчанию указывает на локальный PostgreSQL;
- `create_assistant(cfg, notifier=self._notify, start_scheduler=True)`;
- `_inject_persona()` (`proactive_bridge.py:469-487`) дописывает системный промпт Люси в промпты `respond`, `decision`, `orientation` — чтобы проактивный ассистент «говорил голосом Люси»;
- `_register_system_tools()` (`proactive_bridge.py:371-467`) регистрирует 9 десктопных инструментов (`open_url`, `launch_app`, `open_path`, `list_dir`, `create_dir`, `create_file`, `move_path`, `copy_path`, `delete_path`) и 2 веб-инструмента (`web_search`, `fetch_page`) — все обёрнуты в `asyncio.to_thread`, потому что GUI-подтверждение может ждать до 120 с.

Если движок не стартовал (нет БД/зависимостей) → `enabled=False`, Люси молча работает через обычный `LLMClient` + RAG.

### 8.2. Сам цикл (`proactive_assistant/src/assistant/ooda/orchestrator.py`)

**Observation** — `Observation(user_id, text, source, is_proactive, trigger, context, screen_context)` (`orchestrator.py:54-65`), создаётся фасадом `Assistant.handle()` (`app.py:102-117`).

**Observe.** `ShortTermMemory.add("user", redact(text))`, затем `_gather_context()` (`orchestrator.py:230-284`):

1. `main_llm.embed_one(text)` → `facts.search` (pgvector, `similarity >= 0.19`);
2. `documents.hybrid_search` — один SQL с CTE `vec` (HNSW, `<=>`) + `fts` (`plainto_tsquery('russian')`, `ts_rank_cd`) + RRF `Σ 1/(60+rank)`;
3. `goals.summary_for_prompt` (активные цели);
4. `dialog` — краткосрочная память, ≤1500 символов;
5. при пустом окне — 2 эпизода изPostgreSQL;
6. `_last_search_block` — результаты последнего веб-поиска (для «открой её»);
7. для анти-цикла — недавние ответы ассистента.

**Orient + Decide.** Один вызов `_respond()` (`orchestrator.py:430-538`) с промптом `cfg.prompt("respond")` возвращает JSON:

```json
{
  "user_message": "…",
  "mode": "silent | do_and_notify | ask | defer",
  "action_type": "search_documents | add_goal | delete_path | …",
  "params": { "…": "…" },
  "understanding": "…",
  "relevant_goal_ids": [],
  "rationale": "…"
}
```

`_chat_json()` (`orchestrator.py:393-429`) делает до 2 попыток при кривом JSON. Пост-валидация: `_normalize_respond()` (`852`), неизвестный инструмент → `answer` (`481-486`), `ask + answer` → `do_and_notify` (`489-490`), вопрос-инструкция (`_is_howto_question`) → объяснение без действия (`493-508`), `_params_grounded` отбрасывает выдуманные пути (`509-516`), `_salvage_reply` — дешёвый аварийный ответ (`525-554`). Последней строкой промпта всегда стоит «ПОСЛЕДНЯЯ РЕПЛИКА ПОЛЬЗОВАТЕЛЯ» (`621-627`) — защита от подмены инструкции контекстом.

**Guardrails** `_apply_guardrails()` (`orchestrator.py:631-650`): дневной бюджет проактивности считается по `actions_log.is_proactive`, уровень L0 запрещает любые действия, L1 разрешает только `answer`/`log_note`. Риск-политика `security.requires_hitl()` (`assistant/security.py:58-103`) проверяет `risk_action_types` из `settings.yaml` (`shell_exec`, `delete_document`, `send_external_message`, `git_push`).

**Act.** `tools.run()` (`orchestrator.py:165-190`) принудительно подставляет `params["user_id"]`, рекурсивно `redact`-ит параметры, пишет `actions_log` статусы `started / succeeded / failed / rejected`, вызывает observer (→ WS `tool.started/finished`). Если требуется HITL → `_hitl_reply()` (`712-734`) создаёт заявку в `hitl_requests` и честно говорит «нужно подтверждение», а не обещает выполненное действие. После реального результата `_final_reply()` (`736-836`) делает **второй короткий вызов LLM** (compose_max_tokens=200) и формирует итоговый ответ.

**Память в фоне.** `_spawn_memory_jobs()` (`orchestrator.py:693-709`) через `asyncio.create_task` запускает `facts.extract_from_dialog` + `episodes.summarize_and_store`, не задерживая ответ пользователю.

### 8.3. Проактивные триггеры (`assistant/scheduler/proactive.py:57-207`)

`AsyncIOScheduler(timezone="Europe/Moscow")`, четыре задачи:

| Триггер | Расписание | Действие |
|---|---|---|
| `morning_check` | `0 9 * * *` | утренний обзор |
| `weekly_digest` | `0 18 * * 5` | недельный дайджест |
| `staleness_scan` | каждые 360 мин | поиск «забытых» целей (`last_touched`) |
| `fact_consolidation` | каждые 720 мин | консолидация фактов |

Каждый триггер создаёт `Observation(is_proactive=True, source="scheduler")` и проходит **общие** guardrails. `fire_trigger()` (`200-207`) доступен через `POST /api/automation/fire/{trigger}` (whitelist: `morning_check`, `weekly_digest`, `staleness_scan`).

### 8.4. Два независимых HITL-механизма

1. **Файловый confirm** (синхронный, 120 с): `FileManager` → `ApiService.confirm()` (`service.py:401-433`) публикует `confirm.request` и ждёт `threading.Event`; UI показывает `ConfirmDialog` и вызывает `POST /api/confirm/{id}`. Если GUI без консоли — автоматический отказ.
2. **OODA HITL-очередь** (асинхронная): `hitl_requests` вPostgreSQL, WS-событие `hitl.request`, панель в `AutomationSettings.tsx`, `POST /api/automation/hitl/{id}`. Подтверждение повторно запускает действие с `autonomy_level=4` и пустым risk-списком (`orchestrator.py:681-689`).

Кроме того, в чате есть третья форма: «да/нет» разбирается `_hitl_verdict()` (`assistant.py:36-54`) и применяется к единственному `_pending_hitl`.

---

## 9. Память и RAG: три независимых хранилища

```mermaid
flowchart LR
  A[LucyAssistant] --> B[MemoryBridge → memory_system]
  A --> C[SimpleMemoryRAG / ChromaRAG]
  A --> D[ProactiveBridge → PostgreSQL/pgvector]
  B --> B1[graph.json / wiki.json / timeline.jsonl / cache.json / nicknames.json]
  C --> C1[databases/*/facts.json + experiences.json]
  C --> C2[chroma_db/ — отключено по умолчанию]
  D --> D1[users / documents / memory_facts / episodes / goals / actions_log / hitl_requests]
  B -.->|extra_context| C
  C -.->|obs.context| D
```

### 9.1. `memory_system` — граф знаний и wiki

`MemorySystem` (`memory_system/main.py:26-127`) собирает 9 компонентов. Данные — **только JSON** в `memory_system/data/`:

- `graph.json` — `networkx.DiGraph` в формате `node_link_data`. Узел: `text`, `node_type`, `frequency`, `last_used`, `created_at`, `cooldown_until`, `embedding` (384 float), id `n_<12 hex>`; рёбра несут `relation` и `weight` (повторное `add_edge` увеличивает вес).
- `wiki.json` — массив `{id, text, confidence, source}`.
- `timeline.jsonl` — `{user, assistant, timestamp}` (UTC ISO).
- `cache.json` — `{md5(запрос): [context, epoch]}`, TTL 600 с, максимум 128 записей.
- `nicknames.json` — `{alias: node_id}`.

`use_real_embeddings=False` (прод-значение, `memory_bridge.py:26`) означает `FakeEmbeddingProvider`: SHA-512 → 64 байт → `np.tile` до 384 → L2-нормализация. **Это не семантика**, а детерминированный хэш: «семантический» поиск фактически сводится к keyword-совпадению с косинусом хэшей. `query()` (`main.py:75-79`): `anti_loop.process_query()` (сейчас `pass`) → `graph.apply_decay()` → `ContextBuilder.build()`: nickname → keyword top-10 → semantic top-3 (`sim > 0.3`) → соседи глубины 1 → ранг с anti-loop → топ-12 → строка `[Память агента — релевантные воспоминания:]\n- [type] text (freq=…)`.

`ingest()` (`main.py:81-111`): timeline → сущности в граф с рёбрами `related_to` → дедуп (`cos ≥ 0.85` → `merge_nodes`) → `co_mentioned` между сущностями → факты в wiki. Каждая мутация графа перезаписывает **весь** `graph.json` (с 384-векторами) — узкое место производительности.

### 9.2. RAG Люси (`lyci_assistant/core/rag_system.py`)

`create_rag()` (`rag_system.py:575-587`) выбирает:

- `SimpleMemoryRAG` (`rag_system.py:167-354`) при `rag_use_chroma=False` (текущее значение): поиск по пересечению слов + бонус `0.1·rating` за опыт; при нулевом совпадении всё равно отдаёт первые `top_k` фактов.
- `ChromaRAG` (`357-572`): `PersistentClient(config.chroma_db_dir)`, три коллекции `lucy_memory`, `user_memory`, `lucy_experience`, эмбеддинги `ONNXMiniLM_L6_V2`.

`assemble_rag_context()` (`rag_system.py:124-164`) собирает блоки: недавний диалог → `extra_context` из `memory_system` → «О Люси:» → «О пользователе:» → похожий/недавний опыт. Фильтры мусора — `core/fact_validation.py:74-113` (`normalize_fact`: lower, ё→е, пунктуация→пробелы; `is_valid_user_fact`: длина ≥4, exact/prefix-стоп-листы, маркеры ассистента).

Инъекция в промпт: `LLMClient._build_system_prompt()` (`llm_client.py:202-223`) добавляет `"\nКонтекст из памяти:\n" + context`, плюс `MEMORY_SYSTEM_ADDENDUM` (`llm_tools.py:72-79`) и блок идентичности `build_llm_identity_block()` (`config.py:136-144`), который имеет приоритет над устаревшими фактами о модели.

### 9.3. Проактивная память (PostgreSQL + pgvector)

Схема `proactive_assistant/db/schema.sql`:

| Таблица | Назначение |
|---|---|
| `users` | `autonomy_level`, `daily_proactive_budget` |
| `documents` | текст + `content_tsv` (GENERATED), HNSW по `vector_cosine_ops`, GIN по FTS |
| `memory_facts` | `fact_norm` UNIQUE `(user_id, fact_norm)`, `confidence`, `times_seen`, `superseded_by`, trgm-GIN |
| `episodes` | краткие пересказы диалогов |
| `goals` | цели с `last_touched` (для `staleness_scan`) |
| `actions_log` | JSONB params/result, `status`, `is_proactive` — аудит и счётчик бюджета |
| `hitl_requests` | заявки на подтверждение |

**Нюанс схемы:** `VECTOR(:vec_dim)` по умолчанию 1536, тогда как локальная модель эмбеддингов даёт 384 измерения — при разворачивании нужно `psql -v vec_dim=384`. `LocalEmbedding` (`assistant/llm/local_embedding.py:24-148`) лениво грузит `paraphrase-multilingual-MiniLM-L12-v2` с нормализацией, предпочитает локальный HF-кэш (`snapshot_download(local_files_only=True)`), таймауты HF 10/30 с. `FactStore.search()` (`memory/facts.py:252-268`): `1 - (embedding <=> $1::vector)`, фильтры `user_id`, `confidence ≥ 0.4`, `superseded_by IS NULL`.

### 9.4. Связка трёх систем

- `MemoryBridge` (`core/memory_bridge.py:18-90`) — синхронный no-op при любом исключении; подключён в `assistant.py:94`, используется при генерации и фиксации хода; UI читает `stats()`, `wiki_facts()`, `timeline()` через `/api/memory/*`.
- `ProactiveBridge` — асинхронный мост; `ApiService` подменяет его `notifier` на свой `on_proactive` и ставит `tool_observer` (`service.py:346-354`), после чего действия OODA видны в WebSocket.
- `obs.context` из RAG Люси подставляется в OODA-промпт **только при пустом окне диалога** (`orchestrator.py:613-620`) — так старая память не перебивает живую реплику.

---

## 10. Инструменты, HITL, аудит и безопасность

### 10.1. Файлы (`core/file_tools.py`)

`FileManager` работает **только внутри `project_root`**: `_resolve_safe_path()` (`file_tools.py:85-110`) блокирует `..`, `.git`, `node_modules`, `venv`, `__pycache__`, `.cursor`, `.idea`, `chroma_db`. Чтение ограничено 1 МБ, перезаписи создают `.bak`, каждая запись требует подтверждения через колбэк (в API — `confirm.request`, ожидание до 120 с). `_protected_rewrite_blocked()` (`39-51`) запрещает короткую (<100 строк) перезапись `server.py` и `assistant.py` — защита от «самоубийственного» рефакторинга через function calling.

### 10.2. Система (`core/system_tools.py`)

`SystemController`: алиасы из `databases/system_aliases.json` (25 предустановленных), Chrome-first для URL (`find_chrome`), `os.startfile` / `shutil.which` для приложений, **без `shell=True`**. Заблокированы dangerous EXE (`regedit`, `diskpart`, `powershell`, `cmd`, `taskkill`, …) и системные каталоги (`system_tools.py:39-79`). Необратимые действия требуют подтверждения.

### 10.3. Веб (`core/web_search.py`)

Цепочка провайдеров: **Bing → DDG HTML → DDG Lite → Seznam**. Прогрев cookie главной страницей Bing, проверка релевантности, кэш 600 с, cooldown 120 с, минимальный интервал 1.5 с, timeout 12 с, до 8 результатов, память последней выдачи для «открой её». `fetch_page` (`web_search.py:331-384`): только `http/https`, только публичные IP, без логина/пароля в URL, защита от редиректа на localhost.

### 10.4. `redact` и аудит (`assistant/security.py`, `assistant/tools/registry.py`)

`redact()` (`security.py:17-45`) вычищает пароли, ключи, номера карт, паспорта, СНИЛС, ИНН, email, bearer-токены. Применяется к пользовательскому тексту **и** к параметрам инструментов (`ToolRegistry.run`, `tools/registry.py:184-194`). `actions_log` пишет статусы `started/succeeded/failed/rejected` с JSONB-параметрами и результатом — это и аудит, и счётчик дневного бюджета проактивности.

**Ограничение:** `obs.context` из RAG Люси подставляется в промпт без `redact` (`orchestrator.py:619-620`), а часть результатов инструментов попадает в `_final_reply` с обрезкой до 900 символов — стоит помнить при работе с чувствительными данными.

### 10.5. HTTP-безопасность (`api/app.py`)

- Токен: `secrets.token_urlsafe(32)` (`server.py:161`), HTTP — `X-Lyci-Token` (`require_token`, `app.py:93-101`), WebSocket — `?token=` или тот же заголовок (`ws_authorized`, `103-110`); сравнение `hmac.compare_digest` (`60-68`); отказ WS → close **4401**.
- Публичен только `/api/health`; всё остальное требует токен. Даже локальный curl без Origin не обходит проверку.
- `DEV_ORIGINS` (`app.py:48-57`): `localhost/127.0.0.1:1420` и `:5173`, и только при `dev_mode` (`LYCI_DEV=1`).
- `docs_url=None, redoc_url=None` (`app.py:77-80`) — автоматическая документация не опубликована.
- Статика: `path.resolve()` и проверка `parents` (`app.py:392-398`), SPA-fallback на `index.html`; HashRouter в UI выбран именно поэтому.
- Кастомный exception handler (`app.py:400-403`) возвращает `str(error)` клиенту — удобно для отладки, но может раскрывать детали.

### 10.6. Proxy guard

`sanitize_proxy_env()` (`core/proxy_guard.py:19-47`) вызывается при старте сервера; `without_proxy_env()` (`50-71`) временно чистит переменные прокси на время вызова Google STT, веб-поиска и запросов Qwen; XTTS-загрузка использует отдельный `disable_proxy()` (`xtts_download.py:23-30`). Реализация меняет окружение **процесса глобально** на время вызова — при параллельных запросах это не потокобезопасно.

---

## 11. Речь: TTS, STT и realtime-контур

### 11.1. TTS (`lyci_assistant/core/tts_engine.py`)

| Движок | Как работает | Плюсы/минусы |
|---|---|---|
| `edge` (по умолчанию в коде) | `edge_tts.Communicate(text, voice, rate)` → mp3 | Быстро, но требует сети; голос вне whitelist `{Svetlana, Dmitry, Dariya}` молча заменяется на Silero |
| `silero` | `torch.hub.load(... "silero_tts", speaker="v4_ru")` на CPU | Локальный,Medium качество |
| `xtts` (в рабочем `config.json`) | Coqui XTTS-v2, клон по `voices/reference.wav`,.cuda если есть | Лучшее качество, 1–5 мин загрузки в память, 15–60 с синтеза на CPU |

Конвейер `speak_async()` (`tts_engine.py:296-357`):

1. `clean_for_speech()` (`core/text_cleanup.py:48-55`) — удаление эмодзи/markdown, схлопывание пробелов.
2. `split_for_tts()` (`tts_engine.py:39-57`) — разбиение по предложениям с буфером 100 символов (**45 для XTTS**, иначе синтез слишком долгий).
3. `should_continue()` проверяется перед синтезом и перед проигрыванием каждого чанка (barge-in).
4. **Prefetch** следующего чанка через `asyncio.create_task` — перекрытие синтеза и проигрывания.
5. Подготовка аудио (`tts_engine.py:165-181`): `librosa.load` → `effects.trim(top_db=...)` → `time_stretch` → `clip(audio*volume)` → временный WAV.
6. Липсинк (`254-264`): RMS-окна 40 мс, `min(1, rms*12)`; `pygame.mixer.music` + daemon-поток отдаёт громкость в `on_volume` каждые 40 мс (`266-294`).
7. Временные файлы удаляются в `finally`; **постоянного кэша нет**, только модель в памяти и файлы на диске.

### 11.2. XTTS (`xtts_engine.py`, `xtts_download.py`, `install_xtts.py`)

- `BASE_DIR` = каталог `sys.executable` в frozen-сборке, иначе каталог файла; `LOCAL_MODEL_DIR = BASE_DIR/models/xtts_v2` (`xtts_engine.py:23-28`). Модель = `model.pth` + `config.json` (~1,87 ГБ; полная папка ~1,99 ГБ).
- `_patch_xtts_audio_loading()` (`35-58`) подменяет `TTS.tts.models.xtts.load_audio` на `soundfile.read` + `torchaudio.functional.resample` — обход сломанного `libtorchcodec` на Windows.
- `process_reference_audio()` (`99-178`): WAV через `soundfile`, остальное через ffmpeg (`-ac 1 -ar 22050 -t 30`), минимум 3 с, максимум 30 с, CPU-совместимый результат в `voices/reference.wav`.
- `synthesize_to_file()` (`265-292`) под `_lock`, вызывает `model.tts_to_file(..., speaker_wav=reference, speaker="lyci_cloned_voice", language=...)`.
- Установка: `install_xtts.bat` → `install_xtts.py` → `xtts_download.snapshot_download("coqui/XTTS-v2")` с временным отключением прокси. Ошибки подсказывают отключить VPN/прокси.
- В актуальном React UI нет кнопок «загрузить образец/в память» (только текстовое поле в `SettingsModal.tsx:800-812`), поэтому срабатывает **lazy-load** при первом синтезе.

### 11.3. Realtime-контур (`lyci_assistant/realtime/`)

Включается через `PUT /api/settings/general` (`ApiService._toggle_realtime`, `service.py:874-907`) без перезапуска, либо при старте сервера (`server.py:124-135`), либо `python -m realtime.main`.

`RealtimeService` (`realtime/service.py:40-251`) — отдельный поток `realtime-loop` со своим event loop и `ContextManager` (RLock, `epoch`, история экранов, `speaking/paused/idle`, `prompt_block` ≤700 символов, срок кадра 30 с). Задачи `audio` и `vision` запускаются через `asyncio.gather` и перезапускаются супервизором с backoff 1→30 с.

**Аудио** (`realtime/audio_manager.py`): `sounddevice.InputStream` 16 кГц/mono/float32, блок 512 сэмплов = 32 мс; колбэк только кладёт кадр в `queue.Queue(maxsize=64)` с drop. `vad-worker`: Silero VAD (onnx, порог 0.55) + RMS ≥ `realtime_barge_in_min_rms`, fallback по энергии. **Barge-in**: 3 кадра подряд (96 мс) → из VAD-потока `ctx.bump_epoch()`, `tts.stop()`, замер латентности; `echo_guard_ms=150` после начала речи Люси. Фраза дописывается: pre-roll 300 мс, конец по тишине 600 мс или лимиту 20 с, минимум 200 мс.

**Зрение** (`realtime/vision_manager.py`): Win32 `GetForegroundWindow/GetWindowRect` + `mss`, dHash 16×16 с порогом 24 бита; OCR — Windows.Media.Ocr через `winocr` с приоритетом русского, fallback RapidOCR (onnxruntime, 4 потока, обрезка 1500 символов); VLM — `GeminiDescriber` (base64 JPEG 1024², quality 70, не чаще 10 с, обрезка 300 символов), по умолчанию выключено. Медленный OCR >5 с → интервал 20 с.

**Конвейер** (`realtime/pipeline.py:47-150`): STT в `to_thread` → `on_user_message` → exit-команда → `bump_epoch()` → `generate_reply(text, screen_context=ctx.prompt_block())` → отброс устаревшего epoch → `on_text` → фоновый `_commit_turn` → `tts.speak_async(..., should_continue=lambda: epoch == ctx.epoch)`. Proactive-сообщения идут через отдельный `proactive_speaker` и не перебивают диалог (захват `_process_lock` неблокирующий).

---

## 12. Фронтенд: React, Zustand, WebSocket

### 12.1. Маршрутизация

`HashRouter` (`ui/src/main.tsx:11-15`) — принципиальный выбор: бэкенд раздаёт один `index.html` на любом пути и не имеет SPA-fallback-правил. Два верхнеуровневых маршрута: `/character` → `CharacterApp`, `*` → `App`. Внутри `App` (`App.tsx:123-133`): `/chat`, `/archive`, `/archive/:id`, `/skills`, `/projects`, `/notes`, `/pinned`.

| View | Что делает |
|---|---|
| `ChatView` | диалог; `api.turn()`, Enter/Shift+Enter, автоскролл, микрофон, стоп, оценка (лайк=5/дизлайк=2), копирование, озвучка |
| `ArchiveView` | реальные сессии из `dialogues/*.jsonl` (`api.sessions/session`), поиск, закрепление |
| `SkillsView` | сценарии (`scenarios.json`) + реестр инструментов OODA (`api.tools()`), редактор сценариев, пометка рискованных действий |
| `ProjectsView`, `NotesView`, `PinnedView` | локальные данные в `localStorage`, не попадают в RAG |

### 12.2. Zustand-сторы

| Store | Состояние | Особенности |
|---|---|---|
| `useUiStore` (`store/ui.ts`) | `theme`, `compact`, `motion`, `sidebarCollapsed`, `chainOpen`, `settingsOpen`, `toasts`, `confirm` | persist только `theme, compact, motion, sidebarCollapsed, chainOpen`; тост автоудаляется через 4800 мс, максимум 4 одновременно |
| `useChatStore` (`store/chat.ts`) | `messages`, `chain`, `busy`, `statusText`, `voiceState`, `connection`, `wsClients`, `pendingUserText` | дедуп эхо-сообщений, цепочка ограничена 120 шагами, история грузится только если пусто и обрезается до 60 |
| `useSystemStore` (`store/system.ts`) | `health`, `sessions`, `profile` | обёртки над API, `ApiError` → `.message` |
| `useAvatarStore` (`store/avatar.ts`) | `emotion`, `emotionAt`, `subtitle`, `subtitleAt` | заполняется из WS, читается окном персонажа и мини-аватаром |
| `useLocalStore` (`store/local.ts`) | `notes`, `projects`, `pinned` | persist `lyci.local`; удаление чинит связанные закрепления |

### 12.3. API-клиент и WebSocket

`lib/api.ts`: `ApiError { status }`, `runtimeToken()` из `window.__LYCI_TOKEN__`, `headers()` добавляет `X-Lyci-Token`, `request()` вытаскивает `detail` из ошибки, `204` → `undefined`. Объект `api` содержит ~35 методов (чат, сессии, настройки, память, поиск, автоматизация, инструменты, сценарии, HITL) — полный список в разделе 20.

`wsUrl()` (`api.ts:164-169`): `ws|wss://${location.host}/ws?token=...` — для WebSocket токен идёт **в query**, для HTTP — в заголовке.

`useRealtime()` (`hooks/useRealtime.ts:27-271`) — один хук на всё приложение (используется и в `App`, и в `CharacterApp`): `connecting → online/offline`, реконнект с задержкой `min(800+attempts*700, 6000)` мс. Обрабатывает события (таблица ниже).

### 12.4. Таблица WebSocket-событий

| Событие | Источник | Обработка UI |
|---|---|---|
| `hello` | `app.py:350` | подтверждение соединения |
| `chat.status`, `chat.user`, `chat.assistant`, `chat.error` | `service.py:356-369` | статус, сообщения, ошибки; `avatar.say` на ассистенте |
| `turn.started`, `turn.completed` | `service.py:481,493` | индикатор хода, длительность |
| `voice.state` | `service.py:500,515,520` | состояние микрофона/озвучки |
| `tool.started`, `tool.finished` | `service.py:377-397` | шаги цепочки (`compactParams`, обрезка JSON до 320 симв.) |
| `confirm.request/resolved` | `service.py:411-432` | модальный `ConfirmDialog` |
| `hitl.request`, `hitl.resolved` | `service.py:377-397,1046` | тост + шаг цепочки; очередь в `AutomationSettings` |
| `avatar.emotion` | `service.py:362-366` | 4 эмоции → клип аватара (`thinking` игнорируется) |
| `proactive.message`, `realtime.text` | `service.py:371,374` | сообщение с бейджем proactive/realtime |
| `proactive.state`, `realtime.state` | `server.py:188` | статус движков |
| `memory.changed`, `settings.changed` | `service.py:719,838` | `CustomEvent("lyci:memory"/"lyci:settings")` |
| `search.result`, `automation.fired` | `service.py:971,1030` | результаты поиска, срабатывание триггера |

`EventHub` (`api/events.py:18-68`) потокобезопасно переключает публикации через `call_soon_threadsafe`, у каждого подписчика очередь на 200 событий с **вытеснением самых старых** — медленный клиент не тормозит бэкенд, но может потерять события.

### 12.5. UI/UX-детали

- **6 тем** (`lib/themes.ts:10-47`): aurora, obsidian, daylight, terminal, sakura, graphite; CSS-переменные в `index.css`, `[data-motion="off"]` обнуляет анимации, `[data-compact="true"]` уменьшает отступы.
- **Markdown** (`MessageText.tsx`): блоки кода, `**bold**`, inline code, ссылки, голые URL, списки; `rel="noreferrer noopener"`.
- **ui-kit** (`components/ui.tsx`): Button, Toggle, Field, TextInput, TextArea, Select, Slider, StatusDot, Spinner, EmptyState, Modal.
- **ChainPanel** показывает только реальные WS-события, а не выдуманную симуляцию.
- В настройках есть 7 вкладок: appearance, memory, general, model, voice, search, automation.

---

## 13. Окно персонажа: видео-аватар

### 13.1. Откуда взялась модель

Старый 3D/Live2D-аватар полностью удалён. Теперь персонаж — пять **прозрачных VP9+alpha** клипов в `ui/public/character/`: `idle.webm`, `talk.webm`, `think.webm`, `laugh.webm`, `wave.webm` + `poster.png`. Конвейер `ui/scripts/build_character_assets.py`:

1. распаковка экспорта ComfyUI (`vtuber/*.mp4`);
2. `_matte()` (`60-106`): floodFill от краёв с `FLOOD_TOLERANCE=8`, эрозия, blur, подавление шума, деконтаминация цвета;
3. `_blend`/`_seamless_loop` (`109-133`): `_LOOPING_STATES = {idle, talk, think}`, сшивка на 12 кадрах;
4. `_encode()` (`154-187`): ffmpeg `libvpx-vp9`, pix_fmt `yuva420p`, `-crf 32`, 24 fps, `-metadata alpha_mode=1`;
5. `_poster()` (`190-196`): кадр `f0000.png` из `idle` → `poster.png`.

Клипы закоммичены в git (≈3 МБ) — это осознанное исключение из правила «бинарники не коммитим».

### 13.2. Как управляется аватар

`useCharacterClip()` (`hooks/useCharacterClip.ts:13-42`) выбирает клип по приоритету:

1. `laugh` — одноразовый, 5250 мс, если `emotion === "happy"`;
2. `talk` — если `voiceState === "speaking"`;
3. `think` — если `thinking` / `listening` / `busy` / статус содержит «Думаю» или «Инструмент»;
4. `idle` — иначе.

`CharacterStage.tsx` (`25`) держит **слои** с crossfade 500 мс (`transition-opacity duration-500`), старый слой удаляется через 700 мс. Атрибуты `<video>`: `poster="character/poster.png"`, `autoPlay`, `muted`, `playsInline`, `preload="auto"`, `loop={LOOPING.includes(layer.clip)}` где `LOOPING = ["idle","talk","think"]` — `laugh`/`wave` играют ровно один раз.

**Субтитры** (`useCharacterSubtitle.ts:45-66`): облачко с `ttl = 15000` мс (15 секунд), при этом учитывается уже прошедшее время: `remaining = ttl - (Date.now() - subtitleAt)`. В UI — до 4 строк (`line-clamp-4`) с `AnimatePresence`.

**Эмоции.** `emotion_from_text()` (`lyci_assistant/gui/animations.py:121-153`) ищет в нижнем регистре: `happy` (хах, лол, смешно, круто, супер, молодец, обожаю…), `angry` (чёрт, бесит, достало, ненавижу, раздраж…), `surprised` (ого, вау, wow, невероят, офигеть…), иначе `neutral`. `thinking` эмитится напрямую перед генерацией (`assistant.py:417-418`). Бэкенд публикует `avatar.emotion` в WS (`service.py:362-366`), UI принимает только 4 значения.

### 13.3. Окно и сквозной режим

`openCharacterWindow()` (`lib/character.ts:34-78`): URL `${origin}${pathname}#/character`; в Tauri — динамический импорт `WebviewWindow`, создание окна `440×780` (min `360×620`), `alwaysOnTop: true`, `decorations: true`, `title: "Lyci — Персонаж"`, позиция сохраняется в `localStorage["lyci.character.position"]`. Если окно уже есть — `show/unminimize/setFocus`.

`CharacterApp` (`views/CharacterApp.tsx:16`) при монтировании 5250 мс форсирует `wave`, подписывается на `lyci:click-through`, подхватывает сохранённый флаг через `getClickThrough()`. Кнопки: «Слушать» (`api.listen()`), «сквозной режим» (только в Tauri), «Стоп».

Сквозной режим реализован в Rust: `set_ignore_cursor_events(enabled)` + `emit_to("character", "lyci:click-through", enabled)` + `CheckMenuItem.set_checked()` в трее. Если окно закрыто — флаг запоминается в `AtomicBool`, окно открывается через `window.eval("dispatchEvent(new CustomEvent('lyci:open-character'))")`, а страница применяет флаг при монтировании. **Включение из трея или по Ctrl+Alt+L работает даже при закрытом окне.**

Мини-аватар в сайдбаре (`components/CharacterAvatar.tsx`) использует тот же хук и клип, размер 62×92 (42×58 при свёрнутом сайдбаре), при `talk` показывает три пульсирующие точки, клик открывает окно.

---

## 14. Desktop-оболочка Tauri

### 14.1. Что делает Rust (`ui/src-tauri/src/lib.rs`)

| Функция | Строки | Назначение |
|---|---|---|
| `runtime_file`, `read_runtime`, `backend_port`, `port_open` | 39-77 | чтение `runtime.json`, дефолт 8765, TCP-проба 320 мс |
| `backend_command` | 91-141 | поиск sidecar → `backend/lyci_assistant/server.py` → локальный проект (`LYCI_PROJECT_ROOT`, рядом с exe, родитель, `CARGO_MANIFEST_DIR`) |
| `start_backend` / `stop_backend` | 143-174 | spawn с `CREATE_NO_WINDOW`, kill+wait на выходе |
| `resolve_url` | 194-225 | Vite → живой backend → spawn + 75 с ожидания → data:URL с ошибкой |
| `build_tray` | 290-343 | пункты «Открыть Lyci», «Окно персонажа», «Сквозной режим (Ctrl+Alt+L)» (чек-меню), «Выход»; левый клик → `show_main` |
| `set_click_through_window` / `toggle_click_through` | 256-272 | флаг + галочка + WM-окно; если окна нет — открыть |
| `get_click_through`, `get_startup_notice` | 279-288 | Tauri-команды для JS; `STARTUP_NOTICE.take()` — один раз |
| `run()` | 345-425 | registration `Ctrl+Alt+L`, создание `main` 1360×880 (min 1100×720), `CloseRequested → prevent + hide`, повторный `show` через 300 мс, `RunEvent::Exit → stop_backend` |

**Почему `CloseRequested` → hide:** трей-приложение должно оставаться в памяти. Повторный `show` через 300 мс — обход проблемы Windows, где первый `show()` из .bat перехватывается как `SW_HIDE`.

**Почему чек-меню:** `set_checked()` есть только у `CheckMenuItem`, поэтому «Сквозной режим» сделан чек-пунктом; состояние галочки синхронизируется с `AtomicBool`.

**Стартовое предупреждение:** если `Ctrl+Alt+L` занят другим приложением, registration падает, но Lyci запускается; текст кладётся в `STARTUP_NOTICE`, JS забирает его через `getStartupNotice()` и показывает тост в `App.tsx`.

### 14.2. Конфигурация сборки (`tauri.conf.json`)

- `productName: "Lyci"`, `version: "2.0.0"`, `identifier: "com.lyci.desktop"`;
- `frontendDist: "../dist"`, `devUrl: "http://localhost:1420"`;
- `beforeDevCommand: "npm run dev"`, `beforeBuildCommand: "npm run build"`;
- `app.windows: []` — окна создаются вручную;
- `bundle.targets: ["nsis"]`, иконки 32/128/256/ico;
- `resources: {"resources/backend/": "backend/"}` — sidecar кладётся в `backend/` рядом с exe;
- `csp: null` (локальный WebView, безопасность обеспечивается токеном).

`capabilities/default.json` даёт `core:window:allow-set-ignore-cursor-events`, `allow-set-always-on-top`, `allow-create-webview-window`, remote URLs `127.0.0.1:*` и `localhost:*`. `main.rs` в release использует `windows_subsystem = "windows"` (без консоли).

---

## 15. Файлы данных и то, что не попадает в git

| Каталог/файл | Что хранит | В git? |
|---|---|---|
| `lyci_assistant/config.json` | рабочие настройки, DPAPI-шифрованные ключи | ❌ |
| `lyci_assistant/secrets/` | дополнительные секреты | ❌ |
| `lyci_assistant/dialogues/*.jsonl` | история диалогов | ❌ |
| `lyci_assistant/logs/lucy.log` | вращающийся лог | ❌ |
| `lyci_assistant/databases/`, `chroma_db/` |legacy-факты, опыт, сценарии, алиасы, Chroma | ❌ (часть файлов отслеживалась исторически — трогать осторожно) |
| `memory_system/data/wiki.json`, `graph.json`, `timeline.jsonl`, `cache.json`, `nicknames.json` | граф и wiki | пользовательские данные — не коммитить |
| `voices/reference.wav` | образец голоса | ❌ |
| `models/` | веса XTTS (~1,99 ГБ) | ❌ |
| `ui/public/character/*.webm`, `poster.png` | видео-аватар | ✅ (осознанно) |
| `ui/dist/` | собранный фронтенд | ❌ (генерируется) |
| `ui/src-tauri/resources/backend/*` | sidecar, модели | ❌ (кроме README) |

---

## 16. Сборка, тесты и разработка

### 16.1. Полезные команды

```powershell
# Тесты backend (203 теста)
python -X utf8 -m pytest -q

# Сборка frontend
cd ui; npm run build                      # tsc -b && vite build → ui/dist

# Dev-режим
npm run tauri dev                         # Vite :1420 + Tauri debug

# Сборка инсталлятора
.\build.bat                               # npm install → npm run build → npm run tauri build
# результат: ui/src-tauri/target/release/lyci-desktop.exe
#           ui/src-tauri/target/release/bundle/nsis/Lyci_2.0.0_x64-setup.exe

# Sidecar PyInstaller (onedir)
pyinstaller --noconfirm --clean --onedir --name lyci-server lyci_assistant/server.py
Copy-Item -Recurse -Force dist/lyci-server/* ui/src-tauri/resources/backend/
```

`build.bat` ищет `vcvars64.bat` (Build Tools 2022, fallback через `vswhere.exe -version "[17.0,18.0)"`) и выставляет `CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER` из `where link` — без этого MSVC-линковщик не находится.

### 16.2. Динамический прокси Vite (`ui/vite.config.ts`)

Vite 6.4.6 **не поддерживает** `router` в `server.proxy`, а бэкенд меняет порт при перезапуске. Поэтому написан собственный плагин `lyciBackendProxy()`:

- `runtime()` (`15-24`) читает `LYCI_RUNTIME_FILE` или `%LOCALAPPDATA%\Lyci\runtime.json` **на каждый запрос**; fallback `$LYCI_PORT` / 8765;
- `apiProxy()` (`49-84`) — middleware `node:http` для `/api*`: копирует заголовки, кроме hop-by-hop, добавляет `x-lyci-token`, при ошибке отдаёт 502 с текстом «Backend недоступен (127.0.0.1:<port>)…»;
- `attachWsProxy()` (`90-114`) — сырой `server.on("upgrade")` для `/ws`: `net.connect(port)`, вручную собирает запрос из `req.rawHeaders`, выкидывает клиентский `x-lyci-token` и подставляет серверный, затем `pipe` в обе стороны;
- подключён и к `configureServer`, и к `configurePreviewServer`.

**Изолированный тест** подтвердил: HTTP и WS переключаются с 8791 на 8792 без перезапуска Vite, токен `SECRET123` доходит до бэкенда (4/4 проверки OK).

### 16.3. Текущее состояние проверок

| Проверка | Результат |
|---|---|
| `python -X utf8 -m pytest -q` | **203 passed**, 2 warnings (StarletteDeprecationWarning) |
| `npm run build` | успешно, 1980 модулей, `assets/index-*.js` ≈449 КБ |
| `cargo check --manifest-path ui/src-tauri/Cargo.toml` | без ошибок |
| изолированный тест прокси | HTTP+WS, 2 порта, токен — OK |

---

## 17. Последние Changes: исправления 1–6 и чистка

### 17.1. Исправления

| № | Проблема | Решение |
|---|---|---|
| 1 | Vite/`.bat` читали порт один раз → `ECONNREFUSED` после перезапуска backend | собственный HTTP+WS-прокси с чтением `runtime.json` на каждый запрос; `ЗАПУСК.bat` с `EnableDelayedExpansion` и `!PORT!` в цикле |
| 2 | Сквозной режим из трея не работал при закрытом окне; галочка не отображалась | `AtomicBool` + `CheckMenuItem` + `sync_tray_check()` + открытие окна через `lyci:open-character`; `CharacterApp` применяет флаг при монтировании |
| 3 | До загрузки первого кадра аватар был чёрным | `poster="character/poster.png"` |
| 4 | `laugh`/`wave` крутились бесконечно | `LOOPING = ["idle","talk","think"]`, `loop={LOOPING.includes(clip)}` |
| 5 | Занятый `Ctrl+Alt+L` валил запуск / молча игнорировался | `STARTUP_NOTICE` + команда `get_startup_notice()` + тост в `App.tsx` |
| 6 | `emotion_from_text` срабатывал на слово «что» почти в каждой реплике | расширен лексикон (happy/angry/surprised), убран общий триггер |

### 17.2. Чистка мусора (по согласованию с пользователем)

| Удалённое | Объём | Почему |
|---|---|---|
| `dist/`, `build/` | 2,35 ГБ | старый PyInstaller-сборка от 20.07.2026 и её рабочая папка; текущий запуск — Tauri + `server.py` |
| `lyci_assistant/assets/live2d_model/` | 6,8 МБ | ассеты удалённых `live2d_widget.py` / `vtuber_window.py`; заменены видео-аватаром |
| поля `live2d_*` в `config.py` и `config.json` | — | мёртвые ключи, их никто не читал |
| `calculator.py`, `calculator.html` | — | скетчи из первого коммита; реальный инструмент — `lyci_assistant/scripts/calculator.py` |
| `Новый текстовый документ.txt` | 420 байт | устаревшая инструкция перехода с v1.0 |
| `.pytest_cache` ×3, `__pycache__` ×17 | 1,6 МБ | регенерируемые кэши |

**Оставлено намеренно:** `lyci_assistant/requirements.txt` (на него ссылаются подсказки в `realtime/audio_manager.py` и `vision_manager.py`), `models/`, `voices/`, `xtts_*`, `install_xtts.*`, пользовательские данные.

---

## 18. Известные нюансы и ограничения

### Производительность

1. `graph.apply_decay()` и каждая мутация графа перезаписывают весь `graph.json` с 384-векторами; `LRUCache.put()` тоже пишет файл. При росте графа это узкое место.
2. Поиск в графе — полный перебор в Python, дедуп O(N) на сущность и O(N²) в `find_duplicates()`.
3. Прод использует **хэш-эмбеддинги** (`use_real_embeddings=False`), поэтому «семантический» поиск в `memory_system` — условный. Модель Chroma (`ONNXMiniLM_L6_V2`) не совпадает с прописанной `RAG_EMBEDDING_MODEL`.
4. Ключ кэша `ContextBuilder` — только `md5(query)`: новые факты не инвалидируют закэшированный контекст в течение 600 с.
5. XTTS на CPU: загрузка 1–5 мин, синтез 15–60 с → чанки урезаны до 45 символов; реальное время ответа с озвучкой может быть большим.
6. Два вызова LLM на действие OODA (`_respond` + `_final_reply`), `handle` ждёт до 180 с.
7. `without_proxy_env()` меняет окружение процесса глобально — не потокобезопасно при параллельных вызовах.

### Корректность и состояние

8. `AntiLooping.process_query()` — `pass`; `_recent_node_ids` не привязан к запросам, `is_on_cooldown` не участвует в ранжировании; `cooldown_penalty=0.1` — умножение на 0,1, а не «−10%».
9. `ingest()` обновляет локальный `nid` после `merge_nodes`, но не `node_ids[]` → рёбра `co_mentioned` могут ссылаться на удалённый узел.
10. `WikiStore.confidence_threshold` из конфига не применяется; `TimelineStore.search()` фильтрует `>0` **после** среза `top_k`.
11. `_free_port()` хардкодит текст «8765–8784» в ошибке даже при другом `--port`.
12. Докстринг `llama_server.py:9-11` обещает «сервер НЕ останавливается», но lifespan вызывает `stop()` — при `llama_autostart` он всё же гасится.
13. `ApiService.confirm()` висит до 120 с, если UI не ответил; GUI-дескриптор без консоли автоматически отклоняет.
14. Один `_pending_hitl` без TTL: любое «да/нет» после заявки трактуется как решение; статус `expired` есть в схеме, но код его не выставляет.
15. `confirm` и `hitl` — разные механизмы с разными ID; не путать.
16. `getStartupNotice()` одноразовый (`take()`) — если UI не готов, предупреждение потеряется.
17. `apply_autonomy()` обновляет cfg только у assistant/orchestrator/scheduler; `FactStore/EpisodeStore/DocumentStore` живут со старым cfg. `users.autonomy_level` по умолчанию 2 при `AppConfig.autonomy_level=3`, пользователь id=1 может отсутствовать → `UPDATE` молча не сработает.
18. `ProactiveBridge.enabled` после `stop()` остаётся `True` — health API может врать.
19. При смене `proactive.web` уже зарегистрированные замыкания инструментов ссылаются на старый объект — нужно перезапустить движок.
20. Realtime и кнопка микрофона могут конкурировать за устройство: `_voice_lock` защищает только `/api/mic/listen`. Эхо динамиков вызывает ложный barge-in — рекомендуются наушники (`echo_guard_ms=150`).
21. Старые ответы realtime отбрасываются по `epoch`, но асинхронный `_commit_turn` — нет.
22. EventHub теряет события медленному клиенту (очередь 200, drop-oldest).
23. `docs_url=None`, но кастомный exception handler возвращает `str(error)` клиенту — детали ошибок видны в UI.
24. В API нельзя изменить `api_key` GigaChat (только `qwen_api_key`).
25. `APScheduler` отсутствует в окружении — при запуске проактивного движка это может проявиться как деградация; обычный режим диалога работает без него.
26. Сквозной режим не сохраняется в `localStorage` (в отличие от позиции окна) — только в `AtomicBool` на время работы процесса.
27. Заметки/проекты/закреплённое живут только в `localStorage` и не попадают в память ассистента.

### Безопасность

28. Токен лежит в открытом виде в `%LOCALAPPDATA%\Lyci\runtime.json`; `chmod 600` — best-effort на Windows.
29. DPAPI привязан к учётной записи Windows: перенос `config.json` на другой профиль даёт пустой ключ без ошибки.
30. `redact` не применяется к `obs.context` из RAG Люси;legacy-факты фильтруются только списком мусора, а не PII-регексами. Паттерны ИНН/карт слишком широки и могут вычищать обычные длинные числа.
31. Hardcoded DSN с паролем `assistant` (`proactive_bridge.py:31`).
32. dev-режим разрешает обход токена для localhost-origin (`LYCI_DEV=1`).

---

## 19. Как расширять программу

| Задача | Где менять | Конкретные шаги |
|---|---|---|
| Добавить HTTP-эндпоинт | `api/app.py` + `api/service.py` + `ui/src/lib/api.ts` + `api/schemas.py` | зарегистрировать маршрут с `Depends(require_token)`, написать метод сервиса (блокирующее — в `to_thread`), добавить клиентский метод и тип |
| Добавить WS-событие | `api/service.py` (`events.publish`) + `hooks/useRealtime.ts` | издать событие с payload, обработать в `handle()`, при необходимости добавить поле в стор |
| Добавить инструмент LLM | `core/llm_tools.py` + `core/system_tools.py` (или `web_search.py`) | описать JSON-схему, зарегистрировать в `ToolRegistry`, добавить intent в `_should_use_tools()`, решить вопрос HITL-риска |
| Добавить инструмент OODA | `core/proactive_bridge.py::_register_system_tools` | `ToolSpec` + `asyncio.to_thread`, observer уже подключён |
| Добавить сценарий | `databases/scenarios/scenarios.json` или UI `SkillsView` | `triggers`, `memory`, `actions`; проверить `ACTION_TYPES` в `SkillsView.tsx` |
| Добавить эмоцию/клип | `gui/animations.py` → `store/avatar.ts` → `hooks/useCharacterClip.ts` → `CharacterStage.tsx` | пополнить лексикон, тип `AvatarEmotion`, приоритет клипа, `SOURCES`/`LOOPING`, пересобрать ассеты через `build_character_assets.py` |
| Добавить поле конфига | `config.py` (`AppConfig`) → `config.json` → `SettingsModal.tsx` → `api/schemas.py`/`service.py` | не забудьте `save()`/`from_dict()` для Path-полей и DPAPI для секретов |
| Пересобрать дистрибутив | `build.bat` | проверьте sidecar в `resources/backend/`, затем `npm run tauri build` → NSIS |

**Правило:** бизнес-логику меняем в Python, оболочку и UI — в Rust/TS. Не переносить бизнес-логику в Tauri и не duplicate её в React.

---

## 20. Глоссарий и справочные таблицы

### 20.1. Глоссарий

| Термин | Значение |
|---|---|
| **OODA** | Observe–Orient–Decide–Act, цикл принятия решения проактивного движка |
| **HITL** | Human-In-The-Loop: пользователь подтверждает рискованное действие |
| **RAG** | Retrieval-Augmented Generation: подмешивание релевантных фактов в промпт |
| **pgvector** | расширение PostgreSQL для векторного поиска (`<=>`, HNSW) |
| **FTS / RRF** | полнотекстовый поиск и Reciprocal Rank Fusion для гибридного поиска |
| **DPAPI** | Windows Data Protection API — шифрование секретов по учётной записи |
| **Barge-in** | перебивание озвучки пользователем во время realtime-диалога |
| **Epoch** | номер «поколения» диалога; старые ответы отбрасываются |
| **Sidecar** | отдельный исполняемый файл бэкенда, упакованный вместе с Tauri-приложением |
| **runtime.json** | рантайм-файл с портом, токеном и URL бэкенда |
| **VP9+alpha** | видеокодек с альфа-каналом — прозрачный видео-аватар |
| **Function calling** |Structured вызов инструментов моделью через JSON-схемы |

### 20.2. Полный список HTTP-эндпоинтов

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/api/health` | статус, uptime, ошибки БД (без токена) |
| GET | `/api/runtime` | assist/version/dev_mode/ws_path |
| POST | `/api/chat/turn` | текстовый ход диалога |
| GET | `/api/chat/history` | последние реплики из jsonl |
| POST | `/api/chat/new` | очистить диалог |
| POST | `/api/chat/rate` | оценка ответа 1–5 |
| POST | `/api/mic/listen` | один цикл слушания микрофона (409 если занят) |
| GET | `/api/sessions`, `/api/sessions/{id}` | список и содержимое сессий |
| GET/PUT | `/api/settings`, `/api/settings/{model,voice,search,general}` | настройки |
| GET | `/api/models`, POST `/api/models/test` | каталог моделей и проверка лаатентности |
| POST | `/api/voice/test`, `/api/voice/stop` | проверка и остановка озвучки |
| GET/POST/PATCH/DELETE | `/api/memory/facts[/…]` | факты (PostgreSQL + legacy JSON) |
| GET | `/api/memory/{categories,sources,profile,wiki,timeline,episodes}` | агрегаты памяти |
| GET/POST/PUT/DELETE | `/api/memory/legacy/…` | устаревшие JSON-файлы фактов |
| GET/POST | `/api/search/{status,query,history}` | веб-поиск |
| GET/PUT | `/api/automation/{jobs,autonomy}` | задания и уровень автономии |
| POST | `/api/automation/fire/{trigger}` | ручной запуск триггера |
| GET | `/api/automation/{actions,hitl}` | аудит и очередь HITL |
| POST | `/api/automation/hitl/{id}` | решить заявку HITL |
| GET | `/api/tools` | реестр инструментов с флагом `risk` |
| GET/POST/DELETE | `/api/scenarios[/…]` | сценарии |
| POST | `/api/confirm/{id}` | подтвердить файловую операцию |
| WS | `/ws` | шина событий (токен в `?token=`) |
| GET | `/`, `/{path:path}`, `/assets` | раздача SPA, инъекция токена |

### 20.3. Методы `lib/api.ts`

`health`, `history`, `turn`, `newDialogue`, `rate`, `listen`, `stopSpeech`, `sessions`, `session`, `settings`, `saveModel`, `saveVoice`, `saveSearch`, `saveGeneral`, `models`, `testModel`, `testVoice`, `facts`, `searchFacts`, `addFact`, `updateFact`, `deleteFact`, `categories`, `sources`, `profile`, `wiki`, `timeline`, `episodes`, `legacyFacts`, `addLegacyFact`, `updateLegacyFact`, `deleteLegacyFact`, `searchStatus`, `search`, `searchHistory`, `jobs`, `autonomy`, `setAutonomy`, `fire`, `actions`, `hitl`, `resolveHitl`, `tools`, `scenarios`, `saveScenario`, `deleteScenario`, `confirm`, `wsUrl`.

### 20.4. Ключевые файлы «первого эшелона»

| Файл | Зачем открывать в первую очередь |
|---|---|
| `lyci_assistant/server.py` | точка входа, startup, lifespan, порт/токен |
| `lyci_assistant/api/app.py` | все маршруты и аутентификация |
| `lyci_assistant/api/service.py` | оркестрация запросов и WS-события |
| `lyci_assistant/core/assistant.py` | ядро диалога: `process_text`, `generate_reply`, `_commit_turn` |
| `lyci_assistant/config.py` | все настройки и DPAPI |
| `proactive_assistant/src/assistant/ooda/orchestrator.py` | OODA-цикл |
| `proactive_assistant/config/settings.yaml` | промпты, автономия, крон |
| `ui/src-tauri/src/lib.rs` | оболочка: окна, трей, хоткей, backend spawn |
| `ui/src/lib/api.ts`, `ui/src/hooks/useRealtime.ts` | клиент HTTP и WS |
| `ui/src/views/CharacterApp.tsx`, `ui/src/hooks/useCharacterClip.ts` | аватар |

---

### Заключение

Lyci 2.0 — это не «чат с моделью», а полноценный локальный агент: **FastAPI-ядро** управляет диалогом, памятью, инструментами и речью, **OODA-движок** добавляет проактивность с аудитом и подтверждениями, **Tauri-оболочка** даёт нативный опыт с треем и плавающим аватаром, а **React** остаётся только отображать поток событий. Главные риски — в связях между подсистемами (разные event loop'ы, разные хранилища памяти, динамический порт бэкенда) и в Windows-специфике (DPAPI, аудио, `llama-server`, `torchcodec`). Документ выше фиксирует эти связи и должен использоваться как карта при любом изменении архитектуры.
