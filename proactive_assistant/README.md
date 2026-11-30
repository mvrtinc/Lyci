# Автономный ИИ-ассистент (OODA + PostgreSQL/pgvector)

Проактивный цифровой сотрудник: долговременная память на PostgreSQL+pgvector,
реестр целей, гибридный RAG-поиск, OODA-оркестратор с четырьмя режимами
действий и уровнями автономии L0–L4 (рабочий диапазон L2–L3).

## Архитектура

```
I/O (CLI / GUI / Telegram)
        │
        ▼
OODA-оркестратор (src/assistant/ooda/orchestrator.py)
  Observation → Orientation(дешёвая LLM) → Decision(основная LLM)
  → Guardrails (бюджет 3/день · автономия L0–L4 · HITL) → Action(tools)
        │
        ├─ Память: short-term окно · episodes (выжимки) · memory_facts (факты)
        ├─ Goals: pending/in_progress/blocked/done + staleness-скан
        ├─ RAG: вектор <=> + ts_rank, RRF-фьюжн, JSONB-фильтры — один запрос
        └─ Планировщик (APScheduler): cron + события + staleness
```

## Интеграция с «Люси» (голосовой ассистент)

Модуль внедрён в `lyci_assistant/` как часть ассистента, а не отдельный
проект. Точка врезки — `lyci_assistant/core/proactive_bridge.py`:

```
речь/текст → LucyAssistant.process_text → OODA-цикл (этот модуль)
                                          ├─ Orientation: память PG + RAG-контекст Люси
                                          ├─ Decision: 4 режима, guardrails, HITL
                                          └─ Action: инструменты + аудит actions_log
                                          → ответ Люси (подпись + голос + 👍/👎 + jsonl)
```

- **Мост потоков**: у Люси нет глобального asyncio (чистый Qt event loop),
  поэтому `ProactiveBridge` поднимает свой event loop в daemon-потоке
  (паттерн `tts_engine.speak`) и ходит туда через `run_coroutine_threadsafe`.
- **Речь пользователя** идёт в `Assistant.handle(..., context=...)` — RAG-контекст
  Люси (факты, опыт, недавний диалог) передаётся в фазу Orientation и не теряется.
- **Проактивность** выходит через колбэк `notifier` → подпись на экране,
  уведомление в трее (`window.tray_notify`) и озвучка (уступает активному
  диалогу: не перебивает обработку запроса).
- **Деградация**: нет PostgreSQL/зависимостей — мост остаётся выключенным
  (`enabled == False`) и Люси отвечает обычным путём `llm.ask + RAG`.
- **Жизненный цикл**: старт в `LucyAssistant.start()`, остановка в `stop()`
  и `app.aboutToQuit` (закрытие пула, планировщика и фоновых задач памяти).

Запуск: тот же `ЗАПУСК.bat` — он поднимает службу `pg-assistant`
(если есть права; без неё Люси просто работает без проактивности).

## Структура

```
proactive_assistant/
├── run.bat                   # Windows: поднять БД + запустить CLI
├── config/settings.yaml      # ВСЕ промпты и параметры (без секретов)
├── db/schema.sql             # PostgreSQL 15 + pgvector: 7 таблиц, HNSW
├── src/assistant/
│   ├── app.py                # сборка (composition root) — точка замены компонентов
│   ├── main.py               # CLI REPL
│   ├── config.py             # YAML + env-секреты
│   ├── security.py           # PII-фильтр + HITL-правила
│   ├── llm/base.py           # протоколы ChatLLM/EmbeddingClient + маршрутизатор
│   ├── llm/client.py         # async OpenAI-совместимый клиент, retry, JSON
│   ├── llm/opencode_cli.py   # LLM через локальный opencode-cli (без ключей)
│   ├── llm/local_embedding.py# эмбеддинги sentence-transformers (CPU)
│   ├── memory/               # факты (extract→dedup→consolidate), эпизоды, окно
│   ├── rag/hybrid.py         # гибридный поиск (RRF) + документы
│   ├── goals/registry.py     # реестр целей
│   ├── ooda/orchestrator.py  # главный цикл + guardrails
│   ├── scheduler/proactive.py# cron/события/staleness + EventBus
│   └── tools/                # реестр инструментов + встроенные
└── tests/                    # 51 тест, без внешних сервисов
```

## Быстрый старт

### 0. Локальный запуск без API-ключей (этот компьютер)

Если ключей OpenAI/Anthropic нет — всё работает бесплатно и офлайн:

- **LLM** — локальный `opencode-cli` (бесплатные модели `opencode/*`).
  Путь ищется сам (десктопный OpenCode) или задаётся в `OPENCODE_CLI_PATH`.
  Инструменты LLM недоступны (function calling) — их вызывает наш
  оркестратор, поэтому ассистент остаётся изолированным (deny-all прав).
- **Эмбеддинги** — локальная `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`
  (384 измерения, CPU, русский). Первый запуск скачивает модель ~470 МБ.
  Дальше модель грузится из кэша HF (`snapshot_download(local_files_only=True)`)
  без обращений в сеть — в фоне, поэтому движок стартует за ~3 с, а не ждёт
  torch. Если сеть недоступна, модель качается с таймаутами
  `HF_HUB_ETAG_TIMEOUT=10` / `HF_HUB_DOWNLOAD_TIMEOUT=30`.
- **pgvector** — готовый бинарник (сборка MSVC на этой машине невозможна):
  разложить `vector.dll` в `<PostgreSQL>/lib/`, а `vector--*.sql` + `vector.control`
  в `<PostgreSQL>/share/extension/`.

Схему под размер локальной модели применять с параметром:

```powershell
$env:PGPASSWORD = "assistant"
& "C:\Program Files\PostgreSQL\18\bin\psql.exe" -h 127.0.0.1 -U assistant -d assistant `
  -v vec_dim=384 -v ON_ERROR_STOP=1 -f db\schema.sql
```

Если `sentence-transformers` падает на импорте `torchcodec` (нет FFmpeg DLL) —
положить DLL из shared-сборки FFmpeg рядом с пакетом `torchcodec/` (или в PATH).

Проверка: `python -m pytest` (51 тест) → затем `python src/assistant/main.py`.

### 1. PostgreSQL + pgvector (Docker)

```bash
docker run -d --name assistant-pg -p 5432:5432 \
  -e POSTGRES_USER=assistant -e POSTGRES_PASSWORD=assistant -e POSTGRES_DB=assistant \
  pgvector/pgvector:pg15
```

### 2. Схема

```bash
docker exec -i assistant-pg psql -U assistant -d assistant < db/schema.sql
```

### 3. Переменные окружения

```bash
cp .env.example .env       # заполнить DSN и OPENAI_API_KEY
# PowerShell:
$env:ASSISTANT_DATABASE_URL = "postgresql://assistant:assistant@localhost:5432/assistant"
$env:OPENAI_API_KEY = "sk-..."
```

### 4. Зависимости и запуск

```bash
python -m pip install -r requirements.txt
cd proactive_assistant
python -m pytest              # тесты
python src/assistant/main.py  # CLI
```

**Windows (без ручных команд):** двойной клик по `proactive_assistant\run.bat` —
батник сам поднимет службу `pg-assistant`, задаст `ASSISTANT_DATABASE_URL`
и `PYTHONPATH` (пути абсолютные, запускать можно из любой папки) и откроет CLI.
Запускать батник лучше от администратора (для `net start` службы PostgreSQL).
В батнике намеренно только ASCII: cmd читает `.bat` в OEM-кодировке и
ломается на кириллице в UTF-8.

Команды CLI: `/goals` `/morning` `/digest` `/stale` `/hitl <id> yes|no`
`/event <имя> <json>` `/exit`.

### 5. Первый пользователь

```sql
INSERT INTO users (name, autonomy_level) VALUES ('Владелец', 3) RETURNING id;
```
`user_id=1` используется по умолчанию в CLI.

## Настройка

| Что | Где | Как менять |
|---|---|---|
| Промпты | `config/settings.yaml → prompts` | правка YAML, код не трогаем |
| Модели | `config/settings.yaml → llm.main / llm.cheap` | `provider: opencode_cli` (бесплатно, без ключей) или любой OpenAI-совместимый endpoint (`provider: openai`) |
| Embedding | `embedding.model/dimensions` | `provider: local` (sentence-transformers) или `openai`; при смене размера поправить `psql -v vec_dim=N` |
| Автономия | `autonomy.level` (L0–L4) | 3 = черновики с подтверждением |
| Бюджет | `autonomy.daily_proactive_budget` | по умолчанию 3/день |
| Рискованные действия | `autonomy.risk_action_types` | всегда требуют HITL |
| Cron триггеры | `scheduler.*` | crontab-строки |

## Безопасность (реализовано)

- **PII-фильтр** (`security.redact`): пароли, API-ключи, паспорта, карты,
  SNILS, email вычищаются до записи в память/логи/промпты, двойная проверка
  после LLM-извлечения фактов.
- **HITL**: рискованные типы действий → очередь `hitl_requests`, исполняются
  только после явного «да» пользователя (`/hitl <id> yes`).
- **Бюджет проактивности**: не более 3 проактивных действий в день
  (считается по `actions_log.is_proactive`).
- **Аудит**: каждое действие пишется в `actions_log` (status, params, result).
- **Изоляция**: агент работает только через инструменты реестра; для
  git-действий используйте ветку/контейнер и ограничьте `risk_action_types`.

## Проактивность: триггеры

| Триггер | Источник | Что делает |
|---|---|---|
| `morning_check` | cron 09:00 | сводка открытых целей + предложение шага |
| `weekly_digest` | cron пт 18:00 | итоги недели |
| `staleness_scan` | interval 6 ч | цель простаивает > 3 дней → напоминание |
| `fact_consolidation` | interval 12 ч | дедупликация/склейка фактов, доэмбеддинг |
| `git.commit`, `task.status_changed` | EventBus | событие → обновление целей |

Каждое проактивное действие проходит ОБЩИЕ guardrails (бюджет/автономия/HITL).

## Масштабирование и замена компонентов

- **Другая LLM**: реализовать интерфейс `LLMClient` (chat/chat_json/embed) —
  менять файлы, кроме `llm/client.py`, не нужно.
- **LangGraph вместо своего OODA**: заменить `ooda/orchestrator.py`,
  контракт `handle(Observation) -> OODAResult` стабилен.
- **Celery Beat вместо APScheduler**: заменить `scheduler/proactive.py`.
- **Prometheus**: заменить класс `Metrics` в `logging_setup.py`.
- **Кластеризация**: EventBus → Redis/NATS, планировщик с leader-локом.

## Метрики

Счётчики `metrics.*` печатаются по завершении CLI: `llm.retries`,
`memory.facts_new/deduped/consolidated`, `rag.searches`, `tools.*`,
`ooda.mode.*`, `ooda.blocked`, `events.*`.
