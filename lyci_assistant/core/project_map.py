# ============================================================
# Карта проекта «Люси» — какие файлы за что отвечают
# ============================================================

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProjectFile:
    path: str
    role: str


@dataclass(frozen=True)
class ProjectModule:
    id: str
    title: str
    aliases: tuple[str, ...]
    files: tuple[ProjectFile, ...]


# Главные модули ассистента (пути относительно PROJECT_ROOT = lyci/)
PROJECT_MODULES: tuple[ProjectModule, ...] = (
    ProjectModule(
        id="memory",
        title="Память и RAG",
        aliases=(
            "память",
            "памяти",
            "памятью",
            "rag",
            "запоминание",
            "факты",
            "опыт",
            "самообучение",
            "контекст",
            "база знаний",
            "chroma",
            "кеш",
            "кэш",
            "кеширование",
            "кэширование",
        ),
        files=(
            ProjectFile(
                "lyci_assistant/core/rag_system.py",
                "логика RAG: поиск контекста, факты, опыт, самообучение",
            ),
            ProjectFile(
                "lyci_assistant/databases/lucy_memory/facts.json",
                "факты о личности Люси",
            ),
            ProjectFile(
                "lyci_assistant/databases/user_memory/facts.json",
                "факты о пользователе",
            ),
            ProjectFile(
                "lyci_assistant/databases/lucy_experience/experiences.json",
                "опыт прошлых ответов (рейтинги)",
            ),
            ProjectFile("memory_system/main.py", "граф знаний, wiki, timeline"),
            ProjectFile("lyci_assistant/core/memory_bridge.py", "мост к memory_system"),
            ProjectFile("lyci_assistant/core/fact_validation.py", "фильтр мусорных фактов"),
        ),
    ),
    ProjectModule(
        id="llm",
        title="Мозг / LLM",
        aliases=(
            "мозг",
            "llm",
            "gigachat",
            "qwen",
            "модель",
            "нейросеть",
            "промпт",
            "ответы",
            "инструменты",
            "function calling",
            "вайбкодинг",
        ),
        files=(
            ProjectFile("lyci_assistant/core/llm_client.py", "LLM (GigaChat/Qwen), function calling"),
            ProjectFile("lyci_assistant/core/qwen_provider.py", "клиент Qwen (DashScope)"),
            ProjectFile("lyci_assistant/core/llm_tools.py", "описание инструментов для модели"),
            ProjectFile("lyci_assistant/core/system_tools.py", "команды ПК: URL, приложения, файлы"),
            ProjectFile("lyci_assistant/core/scenarios.py", "сценарии: триггеры и действия"),
            ProjectFile("lyci_assistant/config.py", "системный промпт, настройки API"),
            ProjectFile("lyci_assistant/config.json", "сохранённые настройки пользователя"),
        ),
    ),
    ProjectModule(
        id="orchestrator",
        title="Главный цикл",
        aliases=(
            "цикл",
            "оркестратор",
            "ассистент",
            "логика",
            "обработка запросов",
        ),
        files=(
            ProjectFile("lyci_assistant/core/assistant.py", "STT → RAG → LLM → TTS, голосовой цикл"),
            ProjectFile("lyci_assistant/server.py", "запуск backend и HTTP/WebSocket API"),
        ),
    ),
    ProjectModule(
        id="tts",
        title="Озвучка",
        aliases=(
            "голос",
            "озвучка",
            "tts",
            "речь",
            "синтез",
            "edge",
            "silero",
            "xtts",
        ),
        files=(
            ProjectFile("lyci_assistant/core/tts_engine.py", "Edge-TTS / Silero / XTTS, воспроизведение"),
        ),
    ),
    ProjectModule(
        id="stt",
        title="Слух / микрофон",
        aliases=("слух", "stt", "микрофон", "распознавание", "speech"),
        files=(
            ProjectFile("lyci_assistant/core/stt_engine.py", "распознавание речи Google STT"),
        ),
    ),
    ProjectModule(
        id="gui",
        title="Интерфейс",
        aliases=("gui", "окно", "интерфейс", "аватар", "настройки", "чат", "desktop"),
        files=(
            ProjectFile("ui/src/App.tsx", "Desktop UI: маршруты, темы, горячие клавиши"),
            ProjectFile("ui/src/views/CharacterApp.tsx", "окно персонажа: видео-модель, субтитры, микрофон"),
            ProjectFile("ui/src/components/CharacterStage.tsx", "видео-сцена с прозрачными клипами"),
            ProjectFile("ui/src-tauri/src/lib.rs", "оболочка Tauri: окно, трей, запуск backend-а"),
        ),
    ),
    ProjectModule(
        id="files",
        title="Работа с файлами",
        aliases=("файлы", "запись", "чтение", "бэкап", "вайбкод"),
        files=(
            ProjectFile("lyci_assistant/core/file_tools.py", "безопасное чтение/запись файлов"),
            ProjectFile("lyci_assistant/core/project_map.py", "карта проекта (этот файл)"),
        ),
    ),
)

# Короткие алиасы путей (модель часто пишет просто server.py)
PATH_ALIASES: dict[str, str] = {
    "server.py": "lyci_assistant/server.py",
    "config.py": "lyci_assistant/config.py",
    "assistant.py": "lyci_assistant/core/assistant.py",
    "rag_system.py": "lyci_assistant/core/rag_system.py",
    "llm_client.py": "lyci_assistant/core/llm_client.py",
    "tts_engine.py": "lyci_assistant/core/tts_engine.py",
    "stt_engine.py": "lyci_assistant/core/stt_engine.py",
    "file_tools.py": "lyci_assistant/core/file_tools.py",
    "system_tools.py": "lyci_assistant/core/system_tools.py",
    "scenarios.py": "lyci_assistant/core/scenarios.py",
    "App.tsx": "ui/src/App.tsx",
}


def resolve_path_alias(filepath: str) -> str:
    """Подставляет полный путь, если передано короткое имя файла."""
    clean = filepath.strip().replace("\\", "/")
    if clean in PATH_ALIASES:
        return PATH_ALIASES[clean]
    name = Path(clean).name
    if name in PATH_ALIASES and "/" not in clean and "\\" not in clean:
        return PATH_ALIASES[name]
    return clean


def find_modules(query: str, limit: int = 5) -> list[dict]:
    """Поиск модулей по ключевым словам из голосовой команды."""
    words = [w.strip().lower() for w in query.replace(",", " ").split() if len(w.strip()) > 2]
    if not words:
        words = [query.lower().strip()]

    scored: list[tuple[int, ProjectModule]] = []
    for module in PROJECT_MODULES:
        score = 0
        haystack = " ".join([module.id, module.title, *module.aliases]).lower()
        for word in words:
            if word in haystack:
                score += 3
            for alias in module.aliases:
                if word in alias or alias in word:
                    score += 2
        for pf in module.files:
            if any(word in pf.path.lower() or word in pf.role.lower() for word in words):
                score += 1
        if score > 0:
            scored.append((score, module))

    scored.sort(key=lambda item: item[0], reverse=True)
    results = []
    for _, module in scored[:limit]:
        results.append(
            {
                "module": module.id,
                "title": module.title,
                "files": [{"path": f.path, "role": f.role} for f in module.files],
            }
        )
    return results


def build_project_context() -> str:
    """Текстовая карта для системного промпта."""
    lines = [
        "Карта своих файлов (корень проекта — папка lyci/):",
        "Пользователь говорит голосом — НЕ проси указывать путь к файлу.",
        "Сама определи нужный модуль и файл по смыслу запроса.",
        "",
    ]
    for module in PROJECT_MODULES:
        lines.append(f"• {module.title} ({module.id}): {', '.join(module.aliases[:6])}")
        for pf in module.files:
            lines.append(f"  - {pf.path} — {pf.role}")
        lines.append("")
    lines.append(
        "Если не уверена в файле — вызови find_project_files(query) перед чтением."
    )
    return "\n".join(lines)
