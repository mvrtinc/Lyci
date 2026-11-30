# Ресурсы backend

Сборка использует `ui/src-tauri/resources/runtime`. Этот каталог целиком отображается в `backend` рядом с приложением. Старый `resources/backend` больше не включается в дистрибутив.

Сгенерированный комплект содержит `lyci-server.exe`, `_internal`, нейтральный config.json, `config/settings.yaml` и собранный веб-интерфейс `ui`.

Пользовательские ключи, базы, сценарии и диалоги не копируются. Записываемые данные EXE находятся в `%LOCALAPPDATA%\Lyci\profile`. Старый профиль переносится с сохранением исходных файлов.

`python -X utf8 build_exe.py` собирает backend, UI и Tauri, создаёт NSIS и полный portable. Установщик использует Edge TTS и не включает веса XTTS. В `dist/Lyci` находятся полный portable с локальной моделью, каталог `backend` и `voices`.

Подробные команды находятся в корневом README.md.
