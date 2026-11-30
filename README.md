# Lyci

Настольный ассистент на Python/FastAPI, React и Tauri для Windows. Техническое описание находится в `docs`.

Готовый установщик Windows x64 и SHA-256: [GitHub Releases](https://github.com/mvrtinc/Lyci/releases/tag/v2.0.0).
Установите `Lyci_2.0.0_x64-setup.exe`. Личные ключи и профиль не включены;
настройте провайдера модели после установки. Миграция к версии 3.0 продолжается.
Контекст для разработки и следующих агентов — в [AGENTS.md](AGENTS.md).
Локальные образцы голоса в публичный установщик не входят. Для XTTS скачайте
модель и укажите собственный WAV-образец в настройках голоса.

## Запуск

Откройте `ЗАПУСК.bat`. Для запуска из исходников нужны Python 3.13 и зависимости из корневого `requirements.txt`.

```powershell
python -m pip install -r requirements.txt
npm --prefix ui ci
npm --prefix ui run build
python -X utf8 lyci_assistant/server.py
```

Backend выбирает свободный порт и сохраняет адрес в `%LOCALAPPDATA%\Lyci\runtime.json`. Оболочка проверяет ответ health и PID процесса. Повторное открытие EXE возвращает существующее окно.

## Профиль и модели

EXE сохраняет настройки, диалоги и память в `%LOCALAPPDATA%\Lyci\profile`. При первом запуске данные прежней версии рядом с backend копируются в профиль. Исходные файлы сохраняются. `LYCI_DATA_DIR` и `LYCI_RUNTIME_FILE` позволяют запускать изолированные проверки.

Настройки исходной версии остаются в `lyci_assistant/config.json`. API-ключи и DSN шифруются Windows DPAPI. Для PostgreSQL задайте `ASSISTANT_DATABASE_URL` или поле `assistant_database_url` в пользовательской конфигурации. Без PostgreSQL доступны обычный чат и голос. Для OODA нужен PostgreSQL с pgvector и схема `proactive_assistant/db/schema.sql`.

Модель XTTS хранится в `models/xtts_v2`. Полный portable включает её. Для небольшого установщика по умолчанию выбран Edge TTS. Существующий профиль сохраняет выбранный голос. При необходимости отдельной загрузки XTTS в установленной версии модель размещается в пользовательском профиле.

## Проверки

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q
ruff check .
npm --prefix ui test
npm --prefix ui run build
```

PostgreSQL integration tests запускаются при заданном `LYCI_TEST_DATABASE_URL`. Они создают временные схемы и удаляют только свои тестовые данные. Rust-проверки требуют Visual Studio Build Tools с C++ и Windows SDK.

```powershell
cargo test --manifest-path ui/src-tauri/Cargo.toml --lib
```

Проверка голоса в собранном backend с отдельным временным профилем:

```powershell
python scripts/verify_frozen_voice.py dist/Lyci/backend/lyci-server.exe --engine silero
python scripts/verify_frozen_voice.py dist/Lyci/backend/lyci-server.exe --engine xtts
```

По умолчанию используется тестовый аудиодрайвер. `--audible` включает обычное воспроизведение. Проверка локальных эмбеддингов без API, PostgreSQL и пользовательского профиля:

```powershell
.\dist\Lyci\backend\lyci-server.exe --check-embedding "$env:TEMP\lyci-embedding-check.json"
```

## Сборка

```powershell
.\build.bat
```

Сборка создаёт backend PyInstaller, собирает UI, копирует его в ресурсы HTTP-сервера, компилирует Tauri и создаёт установщик и полный portable.

- Полный portable с моделью находится в `dist/Lyci`. Запускайте `Lyci.exe`, сохраняя рядом `backend` и `voices`.
- Установщик находится в `ui/src-tauri/target/release/bundle/nsis`.
- Отдельные шаги доступны через `python build_exe.py --prepare`, `--pyinstaller`, `--tauri` и `--portable`.
- `python build_exe.py --stage-runtime` обновляет дополнительные динамические зависимости в уже собранном backend и ресурсах упаковки. Изменения кода требуют `--pyinstaller`.

Пользовательская память, диалоги, ключи и рабочий config.json в дистрибутив не копируются. Сгенерированные ресурсы для упаковки находятся в `ui/src-tauri/resources/runtime`.
