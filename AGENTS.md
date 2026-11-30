# Lyci: инструкции для продолжения работы

## Контекст и приоритеты

- Общение с владельцем проекта — на русском. Выполнять согласованные действия без повторных запросов разрешения на обычные правки и проверки.
- Актуальная миграция описана в `docs/MIGRATION_PROGRESS.md`, контракт запросов — в `docs/REQUEST_LIFECYCLE_REPORT.md`, исходный план — в `docs/MIGRATION_PLAN_REFERENCE.txt`.
- Реализованы восстановление WebSocket, снимок состояния, кооперативная отмена, долговечные запросы и связанный аудит фоновых действий/разрешений. См. `docs/DURABLE_REQUEST_JOURNAL.md` и `docs/UNIFIED_ACTION_AUDIT.md`. Следующий блок — Unified Memory через адаптеры, проверяемый экспорт/восстановление и теневое чтение; затем реестр моделей и маршрутизация, Task Engine. Не заменять эти подсистемы одновременно.
- Персонаж отложен по просьбе пользователя. См. `docs/DESKTOP_CHARACTER_BACKLOG.md`: сохранить нынешнюю модель, активное поведение, рабочий стол под программами, в будущем ходьба, края окон и выглядывание. Не начинать эту работу без отдельного запроса.

## Архитектура

- `lyci_assistant/server.py`: оконный Python backend, FastAPI и жизненный цикл.
- `lyci_assistant/api/`: маршруты, сервис, защищённые ошибки, события и снимок.
- `lyci_assistant/core/requests.py`: единственный владелец исполнения, состояния и отмена. Не освобождать владение, пока блокирующий поток/принадлежащие запросу фоновые задания ещё работают.
- `lyci_assistant/realtime/`: отдельный asyncio-loop, STT/генерация/TTS, barge-in.
- `proactive_assistant/src/assistant/`: PostgreSQL/OODA/инструменты и подтверждения.
- Планировщик запускать после установки lifecycle hooks и внутри работающего loop моста; наличие asyncio-loop в потоке само по себе недостаточно. Регрессия: `test_scheduler_starts_on_running_bridge_loop_after_hooks_are_installed`.
- Перед общей отменой фоновых asyncio-задач моста дождаться `tools.drain()`: отмена самого shielded to_thread Task не останавливает его ОС-поток. Регрессия: `test_bridge_shutdown_drains_native_tool_before_cancelling_loop_tasks`.
- `ui/`: React/Zustand; `ui/src-tauri/`: оболочка Windows. Продакшен-интерфейс отдаёт backend из `backend/ui`.

## Данные и безопасность

- Никогда не публиковать config.json пользователя, .env, ключи, DSN, DPAPI-строки, память, диалоги, логи, профили и дампы БД. Следить также за уже отслеживаемыми Git файлами.
- `voices/` содержит локальные аудиообразцы. Не публиковать их в исходниках или бинарных релизах. `build_exe.py --prepare` очищает только их сборочную копию; оригиналы сохраняет. Перед публичной упаковкой выполнять prepare и verify_public_voices().
- Профиль EXE: `%LOCALAPPDATA%/Lyci/profile`; runtime: `%LOCALAPPDATA%/Lyci/runtime.json`. Проверки запускаются с отдельными `LYCI_DATA_DIR` и `LYCI_RUNTIME_FILE`.
- Сохранять выбранный пользователем движок и голос. Не включать микрофон и реальные облачные запросы ради smoke-тестов.
- Отмена не откатывает выполненные операции. Не повторять POST/инструменты автоматически при потере ответа, переключении модели или неизвестном результате после перезапуска.
- Журнал доставки WebSocket находится в памяти процесса. Запросы и локальные подтверждения сохраняются в SQLite v2; действия/решения OODA — в PostgreSQL action_runs/action_events (миграция 2), со сквозными correlation_id/action_id. Незавершённые запросы — interrupted, действия — unknown; не повторять. Принятые разрешения не восстанавливать как новую команду. Это ещё не Task Engine и не дедупликация внешних событий.
- До миграций создавать резервную копию и проверять восстановление. Интеграционные тесты PostgreSQL используют только свои временные схемы.

## Проверки и сборка

- Python 3.13; `python -m pytest -q`; для PostgreSQL нужен `LYCI_TEST_DATABASE_URL`. Не печатать DSN или credentials при настройке окружения.
- `npm --prefix ui test`, `npm --prefix ui run build`, Ruff, `git diff --check`. Последний полный прогон: 322 Python-тестов и 17 тестов интерфейса. Локальный Ruff доступен в `build/check-tools/bin/ruff.exe`.
- `python build_exe.py --stage-ui --pyinstaller`; сборка backend может занимать много минут. Не менять код во время упаковки и не публиковать непроверенную сборку.
- Полный конвейер: `python build_exe.py`. Сборка Tauri требует MSVC/Windows SDK; пользоваться `msvc_environment()` из build_exe.py.
- Backend: `dist/lyci-server`; ресурсы установщика: `ui/src-tauri/resources/runtime`; portable: `dist/Lyci`; NSIS: `ui/src-tauri/target/release/bundle/nsis`.
- Сохранять упаковку `silero_vad.data`, моделей ONNX, OmegaConf/ANTLR, TorchCodec/FFmpeg и исходников TTS/inflect. Оконный EXE должен иметь пригодные stdout/stderr; иначе Transformers может падать на isatty().
- Smoke-тесты: `scripts/verify_request_cancellation.py`, `scripts/verify_event_recovery.py`, `scripts/verify_frozen_voice.py` (SDL dummy, также `--cancel`). EXE поддерживает `--check-vad RESULT_JSON` и `--check-embedding RESULT_JSON`.
- В проверочном локальном HTTP-сервере модели использовать провайдер qwen с заданным base URL: openai_compat на localhost запускает bootstrap llama.cpp.

## Git и публикация

- Публичный репозиторий: https://github.com/mvrtinc/Lyci ; релиз v2.0.0.
- Долговечный журнал развивается в ветке `codex/durable-request-journal`, черновик PR: https://github.com/mvrtinc/Lyci/pull/1 . Эти изменения ещё не включены в main и публичный установщик v2.0.0. Для продолжения этой работы брать указанную ветку, а не начинать заново от main.
- Публичная история создана чистым снимком текущего кода. Старая локальная история исходной рабочей папки с ней не связана. Не отправлять старую историю и не делать force push. Для дальнейшей публикации брать свежий клон публичного репозитория и переносить проверенные изменения.
- При первой публикации отдельный клон для отправки находился в `build/github-source-20261130`; это временная локальная папка, не часть исходников.

- Не коммитить чужие несвязанные изменения без просмотра. Не делать reset/clean и не удалять пользовательские модели/данные.
- Ветки для новой работы: `codex/...`. Релизные бинарники размещать в GitHub Releases, а не в Git-истории.
- Перед публичной публикацией проверять секреты и состав снимка. Старую локальную историю не отправлять без отдельного аудита.
- Текущая версия приложения 2.0.0; миграция к 3.0 не завершена. Не маркировать весь проект как готовую Lyci 3.0.
