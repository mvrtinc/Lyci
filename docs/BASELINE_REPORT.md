# Lyci 2.0 перед миграцией на 3.0

Дата проверки — 27 ноября 2026 года. Рабочая папка — `C:\Users\mvrtinc\Desktop\lyci alfa ver 2.0`.
Основание — план миграции версии 1.0 из `Lyci_3.0_Technical_Documentation.zip`, разделы 2 и 3.
Это первоначальный аудит и первый исправленный дефект. Полный этап 0 ещё требует проверок, перечисленных ниже.

## Состояние исходников и окружения

- Ветка `main`, HEAD `da9d4f203d1e2c0d4ce09acc7bd8d6860237e362`.
- Рабочая папка уже содержит незакоммиченные изменения backend, UI, аватара, конфигурации, launcher и файлов памяти, удаления старых аватаров и новые файлы сборки. HEAD сам по себе не воспроизводит проверенное состояние.
- Windows 10 Pro, версия `10.0.19045`, build `19045`.
- Python `3.13.14`, Node `v22.22.3`, Rust `1.100.0 (0ef1bc386 2026-11-09)`.
- Desktop использует Visual Studio 2022 Build Tools, MSVC x64, Tauri 2, React и Vite.

## Выполненные проверки

| Проверка | Команда или способ | Результат |
|---|---|---|
| Backend до правок | `python -m pytest lyci_assistant/tests memory_system/tests proactive_assistant/tests -q --tb=short` | 203 теста успешны, код выхода 0 |
| Backend после правки | `python -m pytest lyci_assistant/tests memory_system/tests proactive_assistant/tests -o addopts= -q --tb=short --junitxml=baseline-tests.xml` | 207 passed, 2 warnings, 7.28 s |
| Frontend | `npm --prefix ui run build` | TypeScript и Vite успешны, 1980 модулей, Vite 10.92 s |
| Работающий backend | GET `/api/health` по адресу из runtime.json, без вывода токена | `ok=true`, PostgreSQL подключён, proactive включён, realtime выключен |
| Desktop release | Предыдущая сборка в этом чате, `npm --prefix ui run tauri build` с окружением vcvars64 | Release EXE собран, запущены Lyci и lyci-server |
| Установщик | NSIS на предыдущей сборке | Ошибка `error mmapping file ... is out of range`, единый установщик не готов |

Предупреждения тестов — устаревающий `CallSpec2` в anyio и использование httpx в Starlette TestClient. Flaky-тесты этим прогоном не выявлены. Это не проверка повторяемости на большой серии запусков.
Проверка health относится к запущенному процессу версии 2.0. Она не подтверждает загрузку изменённого Python-файла в собранный EXE.

## Карта компонентов и жизненного цикла

`ЗАПУСК.bat` → Tauri либо `lyci_assistant/server.py` → `LucyAssistant` → `ApiService` → HTTP/WebSocket → UI.
`LucyAssistant` использует `MemoryBridge` для JSON-графа и собственный RAG. Через `ProactiveBridge` запросы передаются в OODA, PostgreSQL, scheduler и ToolRegistry.

- `server.py` выбирает порт из диапазона preferred..preferred+19, создаёт токен, пишет `%LOCALAPPDATA%/Lyci/runtime.json`. FastAPI lifespan привязывает EventHub к loop, запускает proactive и при shutdown закрывает сервис, локальную LLM и runtime-файл.
- `ApiService.run_turn` передаёт синхронный `process_text` в `asyncio.to_thread`. В `LucyAssistant` есть process lock и отдельный голосовой поток.
- `ProactiveBridge` владеет потоком `proactive-bridge` и asyncio loop. Между потоками используются `run_coroutine_threadsafe`, observer и EventHub.
- Scheduler запускает morning check, weekly digest, staleness scan и fact consolidation. В YAML заданы cron `0 9 * * *`, `0 18 * * 5`, интервалы 360 и 720 минут.
- EventHub доставляет события через `call_soon_threadsafe`, очередь подписчика ограничена 200 событиями. При переполнении удаляется старое событие.

## Хранилища и инструменты

| Источник | Текущее место или интерфейс | Что проверить до переключения |
|---|---|---|
| JSON/NetworkX память | `memory_system/data`, GraphMemory через MemoryBridge | Экспорт, сверка, восстановление |
| Диалоговая память | `DIALOGUES_DIR`, JSONL | Кодировки, временные поля, provenance |
| Legacy RAG и Chroma | `rag_system.py`, `CHROMA_DB_DIR`, переключатель `rag_use_chroma` | Фактически активный режим и качество retrieval |
| PostgreSQL/pgvector | `assistant.db.DbPool`, facts, documents, episodes, goals, actions_log, hitl_requests | Backup, экспорт, восстановление, реальные embeddings |
| UI данные | Zustand persist `lyci.local`, `lyci.ui`, позиция персонажа | Экспорт из активного WebView, импорт с обратной совместимостью |

В JSON-памяти присутствуют graph.json, wiki.json, timeline.jsonl, cache.json и nicknames.json. `MemoryBridge` запускает `MemorySystem(use_real_embeddings=False)`. Данные на новую схему ещё не переносились.

ToolRegistry уже существует. Builtin-инструменты включают search_documents, search_memory, add_goal, update_goal, list_goals, add_document, notify_user, log_note. ProactiveBridge регистрирует адаптеры системных и файловых инструментов. Политики реализованы в `assistant/security.py`, ToolRegistry, FileManager/SystemController и API confirm.
Полную сверку параметров, побочных эффектов и риска каждого инструмента нужно завершить перед унификацией approvals.

## Подтверждённые расхождения и дефекты

| Наблюдение | Фактический код | Статус |
|---|---|---|
| RAG context без redaction | `_respond_prompt` добавлял `obs.context[:1200]` | Исправлено на `redact(obs.context)[:1200]`, 4 регрессионных теста |
| Детали исключений уходят клиенту | API exception handler возвращал `str(error)`, logger писал traceback | HTTP 5xx, ошибки чата/модели/health и голосовые ошибки закрыты безопасным контрактом, добавлен redacted logging |
| В исходнике есть DSN с credentials по умолчанию | `_DEFAULT_DSN` в ProactiveBridge и setdefault окружения | Требуется настройка без встроенных credentials |
| AntiLooping не отслеживает границы запросов | `process_query()` содержит `pass` | Требуется политика cooldown и bounded retries |
| OODA approvals без TTL | resolve_hitl делал SELECT pending, затем отдельный UPDATE и исполнение | Добавлен PostgreSQL approval adapter с TTL, action hash и транзакцией FOR UPDATE |
| Файловые approvals отличаются от OODA | ApiService хранил события и результаты самостоятельно | Подключён общий модуль approvals со снимками действий, однократным потреблением и TTL |
| Потеря событий | EventHub удаляет старое событие при переполнении | Нужны snapshot/resync и sequence/cursor |
| Proxy environment меняется глобально | sanitize_proxy_env и without_proxy_env | Перевести конкурентные сетевые вызовы на настройки клиента |
| Замечание о `_pending_hitl` устарело | В актуальном OODA такого поля нет, используется БД | Планировать по реальному resolve_hitl |
| Путь Node с пробелами ломает build_exe.py | npm.CMD вставляется в cmd без кавычек | В предыдущей сборке обойдён прямым вызовом npm, скрипт требует исправления |

## Первый выполненный шаг стабилизации

RAG-контекст фильтруется существующей функцией `assistant.security.redact` до обрезки до 1200 символов и включения в промпт. Это сохраняет исходный Observation и порядок контекста. Тесты проверяют фактически переданный FakeLLM промпт для password, email, API key и password на границе лимита.
Правка использует существующую политику redaction. Расширение этой политики и аудит остальных путей формирования контекста остаются отдельной работой.
Откат этого изменения — вернуть одну строку `_respond_prompt` и удалить класс TestRagContextPrivacy. Миграций БД этот шаг не требует.

## Что осталось для этапа 0 и следующих изменений

1. Проверить запуск через `ЗАПУСК.bat`, Tauri dev, смену занятого порта и очистку runtime после shutdown на изолированном профиле.
2. Выполнить голосовые STT/TTS, barge-in и конкуренцию за микрофон. Юнит-тесты не подтверждают качество реального аудио.
3. Экспортировать все активные хранилища и WebView localStorage, сделать backup и проверить восстановление на копии. DB CRUD и recovery на реальном PostgreSQL ещё не проверены.
4. Проверить истечение и повторное принятие approvals, scheduler и действия с реальной БД. FakePool в тестах не заменяет эти проверки.
5. Проверить runtime ACL, auth, traversal, secrets, cloud filtering и все каналы ошибок. API-тесты покрывают часть auth/SPA, полного security acceptance пока нет.
6. Стабилизировать packaging NSIS и build_exe.py. Перед выпуском повторить installer и upgrade существующего профиля.
7. Продолжить этап 1 с безопасными API errors, redacted logs и Approval Manager. Переключение Unified Memory следует после завершения проверок данных и контрактов ядра.

Миграция на 3.0 начата. Критерии выхода этапов 0 и 1 пока полностью не выполнены.

## Продолжение стабилизации ядра

HTTP 5xx теперь возвращают фиксированное сообщение, `code` и `error_id`. Ожидаемые HTTP 4xx сохраняют прежний контракт. Подробности с error_id записываются в журнал после redaction. Аналогичный безопасный ответ используется для ошибок чата, проверки модели и загрузки списка моделей. Health скрывает технические ошибки БД и proactive. Голосовые ошибки проходят через безопасный callback.

Общая функция `assistant.security.redact` дополнена обработкой credentials в URL, структурированных secret/token/api_key полей и значений зарегистрированных ключей. ApiService регистрирует runtime-токен и секретные поля конфигурации при создании и обновлении настроек. Backend использует адаптер `core/security.py` к существующему пакету proactive. Это сохраняет одну политику фильтрации.

RedactingFormatter обрабатывает окончательный текст сообщения вместе с traceback и не изменяет общий LogRecord. Он подключён к файлу и консоли Lyci, standalone proactive и uvicorn.error, который повторно журналирует ASGI-исключения. Исключения в фоновых потоках также фильтруются перед кратким выводом в stderr. Redaction покрывает поддерживаемые шаблоны и зарегистрированные секреты. Проверка остальных каналов, включая произвольные результаты инструментов, ещё требуется.

Файловые подтверждения сохраняют прежние endpoint и срок 120 секунд. Добавлена проверка monotonic deadline во время ответа. Решение устанавливает событие внутри блокировки, повторное решение отвергается. Завершение и timeout очищают событие, deadline и результат. Неоднократное подтверждение больше не меняет уже принятое решение.

Полный прогон после этих изменений дал **218 passed, 2 warnings, 8.12 s**. После перевода голосового callback на безопасные ошибки отдельно проверены API и сервис — **19 passed, 2 warnings, 2.63 s**. Проверки включают HTTP 500/503, скрытие DSN/паролей/ключей, фильтрацию traceback, токен в HTTP/WS-ошибках, health, модель, однократное принятие, expiry и очистку после timeout.

Следующий объём — общий Approval Manager для файлов и OODA с action hash, TTL и атомарным принятием в PostgreSQL. Изменения схемы и переключение OODA ещё не выполнены. Этот шаг не пересобирал установленный EXE.

## Общий модуль подтверждений

Следующим изменением реализован `assistant/approvals.py`. FileManager/SystemController подключены через синхронный ApprovalManager, OODA через PostgresApprovalManager. Оба используют неизменяемый ActionSnapshot, общий SHA-256 и правила перехода состояний. Существующие endpoint и типы идентификаторов сохранены.

Snapshot сохраняет копию JSON-параметров, не связанную с изменяемым объектом вызывающего кода. Порядок ключей и числовые представления JSONB вроде 1 и 1.0 нормализуются для стабильного хэша. В файловом адаптере snapshot включает действие, target и preview из существующего callback. Проверка текущего содержимого файла или изменений файловой системы между подтверждением и операцией остаётся ответственностью инструмента.

Файловое подтверждение потребляется один раз при wait с совпадающим snapshot. Несовпадение параметров делает запрос недействительным. OODA принимает решение в транзакции PostgreSQL с блокировкой строки, проверяет user_id, pending, expires_at и action_hash, затем фиксирует статус до передачи сохранённого snapshot инструменту. Проверка времени использует clock_timestamp после получения блокировки. Повторное принятие и повторное исполнение через тот же approval блокируются после перезапуска менеджера и после ошибки инструмента.

Срок OODA по умолчанию установлен в 120 секунд, как у прежнего файлового confirm. Он настраивается через `approvals.ttl_seconds` в YAML. Файловый callback сохраняет срок 120 секунд.

Добавлена встроенная версионируемая миграция 1 в `assistant/migrations.py`. Она расширяет hitl_requests полями action_hash и expires_at. Журнал версий хранится в lyci_schema_migrations с checksum. Advisory lock сериализует одновременные старты. DDL и запись версии выполняются в одной транзакции. Изменение уже применённой миграции отклоняется. Незавершённые старые approvals без hash/expiry получают expired, историю записей миграция сохраняет. Начальная schema.sql также содержит новые поля.

Миграция выполняется перед запуском новых OODA и scheduler в create_assistant. При ошибке миграции пул закрывается, новый движок не запускается. В рабочей БД этот этап вручную не применялся. Изменение вступит в силу при запуске backend из обновлённых исходников. EXE пока содержит прежнюю версию.

UI показывает отказ для устаревшего approval, а WebSocket передаёт фактический статус. Ответ expired больше не отображается как подтверждённое действие.

Проверки на реальном PostgreSQL использовали исключительно схемы `lyci_approval_test_<uuid>`, которые fixture удаляет после каждого теста. Проверены 12 одновременных ответов с одним вызовом инструмента, expiry, изменение действия/параметров, JSON null вместо объекта, чужой user_id, окончательный отказ, перезапуск менеджера, ошибка инструмента, повторное применение миграции, одновременные миграции, checksum и откат DDL при ошибке.

Итоговая проверка всех трёх наборов тестов с подключённым PostgreSQL — **241 passed, 2 warnings, 11.29 s**. `npm --prefix ui run build` прошёл, Vite — **12.88 s**. `git diff --check` прошёл.

Approval со статусом approved означает, что разрешение принято. Если процесс остановится после commit и до вызова инструмента, действие автоматически не повторяется. Сохранение и восстановление выполнения относится к будущему Task Engine. Откат к старому OODA сохраняет добавленные столбцы, но старый код не обеспечивает новую проверку TTL/hash. Для сохранения этих гарантий следует использовать обновлённый backend.

Следующие незавершённые части этапа 1 — AntiLooping, единое состояние и отмена запросов, correlation_id/task_id в аудите, DSN из конфигурации, отказ от конкурентных изменений proxy env и восстановление пропущенных WebSocket событий.
