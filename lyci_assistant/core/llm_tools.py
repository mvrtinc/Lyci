# ============================================================
# Инструменты (function calling): файлы проекта + команды ПК
# ============================================================

import json
import logging
from core.requests import check_cancelled
import re
from typing import Any

from gigachat.models.chat import Function, FunctionParameters, FunctionParametersProperty

from core.file_tools import FileManager
from core.project_map import build_project_context, find_modules
from core.system_tools import SystemController
from core.web_search import WebSearch

logger = logging.getLogger("lucy.tools")

# Дополнение к системному промпту — стиль персонального ассистента
ASSISTANT_STYLE_ADDENDUM = """
Стиль ответов (важно):
- Ты персональный ассистент пользователя, не чат-бот из интернета.
- На задачи отвечай конкретно: что сделала, что получилось, что нужно от пользователя.
- Без воды, без шаблонов «Конечно!», «Отличный вопрос!», «Я с радостью помогу».
- Не выдумывай выполненные действия — если нужен инструмент, вызови его.
- Если не уверена — один короткий уточняющий вопрос, без лекций и списков «5 способов».
- После команды ПК или правки файла — 1–2 предложения итога, без лишних эмоций.
- Не используй эмодзи, смайлики и декоративные символы (😊, 🚀, 👍 и т.п.) — ни в тексте, ни в списках.
""".strip()

# Дополнение к системному промпту в режиме вайбкодинга
CODING_SYSTEM_ADDENDUM = """
Режим работы с кодом:
- Пользователь говорит ГОЛОСОМ. Никогда не проси указать путь к файлу или номер строки.
- Ты знаешь структуру своего проекта (карта ниже). Сама определи, какой файл менять.
- Пример: «добавь кеширование в память» → find_project_files("память кеш") → read_project_file("lyci_assistant/core/rag_system.py") → правки.
- Когда меняешь код, сначала прочитай файл (read_project_file), чтобы не сломать логику.
- Никогда не выдумывай содержимое файла и не пиши псевдокод вместо вызова инструмента.
- Для поиска файлов по смыслу — find_project_files.
- Для создания — create_project_file; перезаписи — rewrite_project_file; дописывания — append_to_project_file.
- Запись всегда требует подтверждения пользователя. Сначала объясни, что изменишь.
- Не пиши в ответе «append_to_project_file(...)» текстом — ВЫЗОВИ инструмент через function calling.
- Если пользователь спрашивает ИДЕИ или советы («что добавить», «как расширить функционал») без просьбы менять код — отвечай по карте проекта текстом, НЕ читай файлы.
- Не вызывай один и тот же инструмент с теми же аргументами повторно — используй уже полученный результат.
- Отчитывайся коротко и по делу, как коллега-разработчик, а не как учебник.
""".strip()

SYSTEM_COMMAND_ADDENDUM = """
Режим команд ПК:
- Пользователь просит открыть сайт, запустить программу, открыть папку, перенести/скопировать/удалить файл.
- Сразу вызывай инструменты: open_url, launch_app, open_path, list_dir, move_path, copy_path, delete_path.
- Для YouTube/ютуб/гугл и т.п. — open_url или launch_app с коротким именем (алиас).
- Не спрашивай подтверждения для обычных действий — выполняй.
- Удаление и перенос файлов всегда требуют подтверждения пользователя — контроллер сам запросит его.
- Системные программы (regedit, diskpart, cmd, powershell…) могут быть отклонены контроллером.
- После выполнения — одно короткое предложение: что сделала. Без лишних комментариев.
""".strip()

WEB_SYSTEM_ADDENDUM = """
Режим интернета:
- Если нужны свежие или точные данные (погода, курс, новости, цены, расписание, «кто/когда/где», проверка факта) — сначала вызови web_search.
- Не отвечай по памяти, если вопрос про текущее состояние мира: проверь в интернете.
- Если сниппетов мало или нужна деталь — вызови fetch_page по ссылке из результатов поиска.
- Используй только то, что вернул поиск: не выдумывай цифры, даты и цитаты.
- ВСЕГДА приводи ссылки из выдачи в ответе: «заголовок — URL». Даже если страницу уже открыла.
- Если просят «найди и открой/покажи/пришли статью, ссылку или страницу» — вызови web_search с open=true: Люси откроет лучшую ссылку в Chrome, а ты всё равно укажи её в ответе.
- Просьба «открой её/его/эту ссылку» после поиска — это open_url с точной ссылкой из блока «Ссылки последнего поиска». Не ищи заново.
- Если поиск ничего не дал — честно скажи об этом.
- Не вызывай web_search для болтовни, воспоминаний и вопросов о тебе самой.
""".strip()

MEMORY_SYSTEM_ADDENDUM = """
Правила памяти и диалога:
- Выше в истории сообщений — текущий разговор. В блоке «Контекст из памяти» — сохранённые факты и прошлые реплики.
- Блок «Твой текущий LLM-бэкенд» всегда важнее памяти про старый провайдер (GigaChat/Qwen).
- СНАЧАЛА отвечай, опираясь на историю диалога и контекст памяти. Не проси разрешения «посмотреть память» — она уже передана.
- Не выдумывай прошлые события: если в контексте нет информации — честно скажи, что не помнишь или не уверена.
- Инструменты файлов — только для изменения кода проекта, не для вспоминания разговоров.
""".strip()

_PATH_PARAM = FunctionParametersProperty(
    type="string",
    description=(
        "Относительный путь от корня lyci/, например lyci_assistant/core/rag_system.py. "
        "Можно короткое имя: rag_system.py, config.py"
    ),
)
_CONTENT_PARAM = FunctionParametersProperty(
    type="string",
    description="Содержимое файла (полный текст для create/rewrite или фрагмент для append)",
)
_QUERY_PARAM = FunctionParametersProperty(
    type="string",
    description="Смысл запроса на русском, например: память кеширование, озвучка скорость, настройки",
)

FIND_PROJECT_FILES = Function(
    name="find_project_files",
    description=(
        "Найти файлы проекта по смыслу голосовой команды. "
        "Вызывай ПЕРВЫМ, если пользователь не назвал путь. "
        "Примеры query: «память», «кеширование», «озвучка», «настройки», «главный цикл»."
    ),
    parameters=FunctionParameters(
        type="object",
        properties={"query": _QUERY_PARAM},
        required=["query"],
    ),
)

READ_PROJECT_FILE = Function(
    name="read_project_file",
    description=(
        "Прочитать текстовый файл проекта. "
        "Используй путь из find_project_files или карты проекта. "
        "Всегда вызывай перед изменением файла."
    ),
    parameters=FunctionParameters(
        type="object",
        properties={"path": _PATH_PARAM},
        required=["path"],
    ),
)

CREATE_PROJECT_FILE = Function(
    name="create_project_file",
    description=(
        "Создать новый файл. Только если файла ещё нет. "
        "Объясни пользователю. Требуется подтверждение."
    ),
    parameters=FunctionParameters(
        type="object",
        properties={"path": _PATH_PARAM, "content": _CONTENT_PARAM},
        required=["path", "content"],
    ),
)

REWRITE_PROJECT_FILE = Function(
    name="rewrite_project_file",
    description=(
        "Полностью перезаписать файл. Сначала прочитай. "
        "Объясни изменения. Требуется подтверждение."
    ),
    parameters=FunctionParameters(
        type="object",
        properties={"path": _PATH_PARAM, "content": _CONTENT_PARAM},
        required=["path", "content"],
    ),
)

APPEND_TO_PROJECT_FILE = Function(
    name="append_to_project_file",
    description=(
        "Дописать в конец файла. Сначала прочитай. "
        "Объясни, что добавишь. Требуется подтверждение."
    ),
    parameters=FunctionParameters(
        type="object",
        properties={"path": _PATH_PARAM, "content": _CONTENT_PARAM},
        required=["path", "content"],
    ),
)

PROJECT_FILE_FUNCTIONS: list[Function] = [
    FIND_PROJECT_FILES,
    READ_PROJECT_FILE,
    CREATE_PROJECT_FILE,
    REWRITE_PROJECT_FILE,
    APPEND_TO_PROJECT_FILE,
]

_URL_PARAM = FunctionParametersProperty(
    type="string",
    description="URL или алиас (youtube, ютуб, google…)",
)
_TARGET_PARAM = FunctionParametersProperty(
    type="string",
    description="Имя приложения, алиас или путь (chrome, discord, notepad, C:\\…)",
)
_FS_PATH_PARAM = FunctionParametersProperty(
    type="string",
    description="Путь к файлу или папке (поддерживает %USERPROFILE%, ~)",
)
_DEST_PARAM = FunctionParametersProperty(
    type="string",
    description="Путь назначения",
)

OPEN_URL = Function(
    name="open_url",
    description="Открыть сайт в браузере. Примеры: youtube, https://…",
    parameters=FunctionParameters(
        type="object",
        properties={"url": _URL_PARAM},
        required=["url"],
    ),
)

LAUNCH_APP = Function(
    name="launch_app",
    description="Запустить программу или открыть алиас (chrome, discord, spotify, calc…).",
    parameters=FunctionParameters(
        type="object",
        properties={"target": _TARGET_PARAM},
        required=["target"],
    ),
)

OPEN_PATH = Function(
    name="open_path",
    description="Открыть файл или папку в проводнике / ассоциированной программе.",
    parameters=FunctionParameters(
        type="object",
        properties={"path": _FS_PATH_PARAM},
        required=["path"],
    ),
)

LIST_DIR = Function(
    name="list_dir",
    description="Показать содержимое папки.",
    parameters=FunctionParameters(
        type="object",
        properties={"path": _FS_PATH_PARAM},
        required=["path"],
    ),
)

MOVE_PATH = Function(
    name="move_path",
    description="Перенести файл или папку.",
    parameters=FunctionParameters(
        type="object",
        properties={"source": _FS_PATH_PARAM, "destination": _DEST_PARAM},
        required=["source", "destination"],
    ),
)

COPY_PATH = Function(
    name="copy_path",
    description="Скопировать файл или папку.",
    parameters=FunctionParameters(
        type="object",
        properties={"source": _FS_PATH_PARAM, "destination": _DEST_PARAM},
        required=["source", "destination"],
    ),
)

DELETE_PATH = Function(
    name="delete_path",
    description="Удалить файл или папку.",
    parameters=FunctionParameters(
        type="object",
        properties={"path": _FS_PATH_PARAM},
        required=["path"],
    ),
)

SYSTEM_FUNCTIONS: list[Function] = [
    OPEN_URL,
    LAUNCH_APP,
    OPEN_PATH,
    LIST_DIR,
    MOVE_PATH,
    COPY_PATH,
    DELETE_PATH,
]

_WEB_QUERY_PARAM = FunctionParametersProperty(
    type="string",
    description=(
        "Поисковый запрос на русском или английском. Лучше короткий и конкретный: "
        "«погода Москва», «курс биткоина», «документация asyncio»"
    ),
)
_WEB_URL_PARAM = FunctionParametersProperty(
    type="string",
    description="Полная http(s)-ссылка из результатов web_search",
)
_OPEN_SEARCH_PARAM = FunctionParametersProperty(
    type="boolean",
    description=(
        "true — сразу открыть лучшую найденную ссылку в Chrome. "
        "Ставь для «найди и открой/покажи/пришли статью, страницу или ссылку»."
    ),
)

WEB_SEARCH = Function(
    name="web_search",
    description=(
        "Найти информацию в интернете (Bing/DuckDuckGo). "
        "Вызывай для свежих данных: погода, курсы, новости, цены, факты, расписания. "
        "Возвращает заголовки, ссылки и сниппеты."
    ),
    parameters=FunctionParameters(
        type="object",
        properties={
            "query": _WEB_QUERY_PARAM,
            "open": _OPEN_SEARCH_PARAM,
        },
        required=["query"],
    ),
)

FETCH_PAGE = Function(
    name="fetch_page",
    description=(
        "Прочитать текст веб-страницы по ссылке из web_search. "
        "Нужен, когда сниппетов недостаточно для точного ответа. "
        "Только публичные http(s)-адреса."
    ),
    parameters=FunctionParameters(
        type="object",
        properties={"url": _WEB_URL_PARAM},
        required=["url"],
    ),
)

WEB_FUNCTIONS: list[Function] = [WEB_SEARCH, FETCH_PAGE]

MAX_TOOL_ITERATIONS = 8
MAX_DUPLICATE_TOOL_CALLS = 1

CODING_AFFIRMATIVES: tuple[str, ...] = (
    "да",
    "давай",
    "делай",
    "приступай",
    "подтверждаю",
    "согласен",
    "согласна",
    "ок",
    "окей",
    "готово",
    "вноси",
    "применяй",
    "второе",
    "первое",
    "выбираю",
    "подтверди",
)

CODING_INTENT_WORDS: tuple[str, ...] = (
    "файл",
    "код",
    "вайбкод",
    "vibe",
    "создай",
    "измени",
    "перепиш",
    "допиш",
    "прочитай",
    "добавь",
    "улучш",
    "оптимиз",
    "ускор",
    "исправ",
    "внедр",
    "реализ",
    "напиши",
    "script",
    "python",
    ".py",
    "rag_system",
    "config.py",
)

CODING_CONTEXT_WORDS: tuple[str, ...] = (
    "себя",
    "свою",
    "свой",
    "свои",
    "проект",
    "модул",
    "озвуч",
    "голос",
    "настрой",
    "интерфейс",
    "аватар",
)

HOWTO_QUESTION_MARKERS: tuple[str, ...] = (
    "как я могу",
    "как можно",
    "как мне",
    "как ты",
    "как вы",
    "где настро",
    "где измен",
    "как настро",
    "как измен",
    "как помен",
    "как смен",
)

ADVISORY_INTENT_WORDS: tuple[str, ...] = (
    "предлож",
    "посоветуй",
    "идеи",
    "идею",
    "вариант",
    "что умеешь",
    "что можешь",
    "как можешь",
    "как ты можешь",
    "расшир",
    "функционал",
    "обсудим",
    "подумай",
    "как работает",
    "объясни",
    "расскажи как",
    "что такое",
    "возможност",
)

MEMORY_RECALL_WORDS: tuple[str, ...] = (
    "помнишь",
    "помню",
    "вспомни",
    "вспомнишь",
    "напомни",
    "недавно",
    "только что",
    "что мы",
    "что делали",
    "делали мы",
    "расскажи что",
    "раньше",
    "в прошлый раз",
    "сегодня мы",
    "до этого",
    "посмотреть кэш",
    "посмотреть кеш",
    "где кэш",
    "где кеш",
    "кэшированн",
    "кешированн",
)

CODING_ACTION_WORDS: tuple[str, ...] = (
    "добавь",
    "измени",
    "перепиш",
    "допиш",
    "создай",
    "исправ",
    "улучш",
    "оптимиз",
    "ускор",
    "внедр",
    "реализ",
    "примени",
    "внеси",
    "сделай",
    "напиши",
)

SYSTEM_COMMAND_WORDS: tuple[str, ...] = (
    "открой",
    "открыть",
    "включи",
    "включить",
    "запусти",
    "запустить",
    "выключи",
    "закрой",
    "удали",
    "удалить",
    "перенеси",
    "переместить",
    "скопируй",
    "скопировать",
    "покажи папку",
    "открой папку",
    "youtube",
    "ютуб",
    "ютюб",
    "браузер",
    "сайт",
    "discord",
    "дискорд",
    "telegram",
    "телеграм",
    "spotify",
    "хром",
    "chrome",
    "explorer",
    "проводник",
)

# Явная просьба «погугли» сильнее слов «объясни/что такое»: пользователь
# прямо просит проверить в сети, значит поиск важнее рассуждения по памяти.
EXPLICIT_WEB_WORDS: tuple[str, ...] = (
    "погугли",
    "загугли",
    "поищи в интернете",
    "поищи в сети",
    "поищи информацию",
    "поищи данные",
    "найди в интернете",
    "найди в сети",
    "найди информацию",
    "найди статью",
    "посмотри в интернете",
    "посмотри в сети",
    "проверь в интернете",
    "проверь в сети",
    "проверь по интернету",
    "узнай в интернете",
    "что пишут",
    "что говорят",
)

# После поиска открыть лучшую ссылку в Chrome — только когда просят
# «найди и покажи/пришли» или ищут статью/страницу/материал. Погода и
# курсы открытия браузера не требуют.
OPEN_AFTER_SEARCH_WORDS: tuple[str, ...] = (
    "открой",
    "открыть",
    "покажи",
    "показать",
    "вставь",
    "в браузер",
    "пришли",
    "скинь",
    "запусти",
)
SEARCH_TARGET_WORDS: tuple[str, ...] = (
    "стать",
    "ссылк",
    "страниц",
    "материал",
    "документац",
    "сайт",
    "видео",
    "ролик",
    "обзор",
    "туториал",
    "гайд",
    "инструкц",
)

# «Открой её/его/эту ссылку» без нового поиска — ссылка берётся из
# последней удачной выдачи (WebSearch.last_search).
OPEN_LAST_RE = re.compile(
    r"^\s*(?:открой|открыть|покажи|вставь)(?:\s+мне)?\s+"
    r"(?:е[её]|его|это|эту|этот|ссылку|ссылк[уи]|статью|страницу|"
    r"результат|первую|первый|лучшую|лучший)\b",
    re.I,
)

# Слова-триггеры веб-поиска. Без «поищи»/«найди» в одиночку: так Люси
# ищет файлы проекта, а не интернет.
WEB_SEARCH_WORDS: tuple[str, ...] = EXPLICIT_WEB_WORDS + (
    "актуальн",
    "свежие данные",
    "последние новости",
    "новости",
    "погода",
    "курс ",
    "сколько стоит",
    "кто такой",
    "кто такая",
    "кто президент",
    "когда был",
    "когда будет",
    "где находится",
    "расписание",
    "в интернете",
    "в сети",
)


class ToolExecutor:
    """Выполняет вызовы инструментов локально."""

    def __init__(
        self,
        file_manager: FileManager,
        system_controller: SystemController | None = None,
        web: WebSearch | None = None,
    ):
        self.file_manager = file_manager
        self.system = system_controller
        self.web = web

    def execute(self, name: str, arguments: dict[str, Any] | None) -> dict:
        check_cancelled()
        args = arguments or {}
        path = str(args.get("path", "")).strip()
        content = str(args.get("content", ""))
        query = str(args.get("query", "")).strip()

        logger.info("Инструмент: %s(%s)", name, path or query or args)

        if name in {"web_search", "fetch_page"}:
            if self.web is None:
                return {"ok": False, "message": "Веб-поиск отключён в настройках"}
            if name == "web_search":
                result = self.web.search(query)
                return self._maybe_open_search_result(result, args)
            return self.web.fetch_page(str(args.get("url", "")).strip())

        if name == "find_project_files":
            modules = find_modules(query)
            if not modules:
                return {
                    "ok": True,
                    "query": query,
                    "modules": [],
                    "hint": build_project_context(),
                    "message": "Модули не найдены — смотри hint с полной картой проекта.",
                }
            return {
                "ok": True,
                "query": query,
                "modules": modules,
                "message": f"Найдено модулей: {len(modules)}",
            }
        if name == "read_project_file":
            return self.file_manager.read_file(path)
        if name == "create_project_file":
            return self.file_manager.create_file(path, content)
        if name == "rewrite_project_file":
            return self.file_manager.write_file(path, content)
        if name == "append_to_project_file":
            return self.file_manager.append_to_file(path, content)

        if self.system is None and name in {
            "open_url",
            "launch_app",
            "open_path",
            "list_dir",
            "move_path",
            "copy_path",
            "delete_path",
        }:
            return {"ok": False, "message": "Системные команды отключены"}

        if name == "open_url":
            return self.system.open_url(str(args.get("url", "")))
        if name == "launch_app":
            return self.system.launch_app(str(args.get("target", "")))
        if name == "open_path":
            return self.system.open_path(path or str(args.get("path", "")))
        if name == "list_dir":
            return self.system.list_dir(path or str(args.get("path", "")))
        if name == "move_path":
            return self.system.move_path(
                str(args.get("source", "")),
                str(args.get("destination", "")),
            )
        if name == "copy_path":
            return self.system.copy_path(
                str(args.get("source", "")),
                str(args.get("destination", "")),
            )
        if name == "delete_path":
            return self.system.delete_path(path)

        return {"ok": False, "message": f"Неизвестный инструмент: {name}"}

    def _maybe_open_search_result(
        self, result: dict, args: dict[str, Any],
    ) -> dict:
        """Открыть лучшую ссылку в Chrome, если просили «найти и открыть».

        Ссылка остаётся в результате в любом случае: пользователь должен
        видеть, что именно открыто, даже если браузер не нашёлся.
        """
        if not isinstance(result, dict) or not result.get("ok"):
            return result
        items = result.get("results") or []
        query = str(args.get("query", "") or result.get("query", ""))
        wants_open = bool(args.get("open")) or wants_open_after_search(query)
        if not wants_open or not items:
            return result
        url = next(
            (
                str(item.get("url", "")).strip()
                for item in items
                if isinstance(item, dict)
                and str(item.get("url", "")).startswith(("http://", "https://"))
            ),
            "",
        )
        if not url:
            return result
        if self.system is None:
            result["open_hint"] = "Системные команды отключены — ссылку не открыть"
            return result
        try:
            opened = self.system.open_url(url)
        except Exception as error:  # noqa: BLE001 — поиск уже удался, не роняем его
            logger.warning("Не удалось открыть найденную ссылку: %s", error)
            return result
        result["opened"] = opened
        if isinstance(opened, dict) and opened.get("ok"):
            result["message"] = (
                f"Открыла в браузере: {url}. "
                "В ответе всё равно приведи эту ссылку."
            )
            logger.info("Открыла лучший результат поиска: %s", url)
        return result


def format_tool_result(result: dict) -> str:
    """Сериализация результата для ответа модели."""
    return json.dumps(result, ensure_ascii=False)


def tool_call_key(name: str, arguments: dict[str, Any]) -> str:
    return f"{name}:{json.dumps(arguments, sort_keys=True, ensure_ascii=False)}"


def detect_howto_intent(text: str) -> bool:
    lower = text.lower()
    return any(marker in lower for marker in HOWTO_QUESTION_MARKERS)


def detect_advisory_intent(text: str) -> bool:
    lower = text.lower()
    return any(word in lower for word in ADVISORY_INTENT_WORDS)


def detect_memory_recall_intent(text: str) -> bool:
    lower = text.lower()
    return any(word in lower for word in MEMORY_RECALL_WORDS)


def detect_system_command_intent(text: str) -> bool:
    lower = text.lower().replace("ё", "е")
    return any(word in lower for word in SYSTEM_COMMAND_WORDS)


def detect_web_search_intent(text: str) -> bool:
    """Нужен ли интернет: явная просьба или запрос свежих данных."""
    lower = text.lower().replace("ё", "е")
    return any(word in lower for word in WEB_SEARCH_WORDS)


def detect_explicit_web_intent(text: str) -> bool:
    """Пользователь прямо просит поискать в сети («погугли», «что пишут»)."""
    lower = text.lower().replace("ё", "е")
    return any(word in lower for word in EXPLICIT_WEB_WORDS)


def wants_open_after_search(text: str) -> bool:
    """Стоит ли открыть лучшую ссылку сразу после поиска.

    «Найди статью про X» и «найди и открой страницу» — да; «погода Москва»
    и «курс биткоина» — нет: там нужен ответ, а не браузер.
    """
    lower = (text or "").lower().replace("ё", "е")
    return any(word in lower for word in OPEN_AFTER_SEARCH_WORDS) or any(
        word in lower for word in SEARCH_TARGET_WORDS
    )


def detect_open_last_intent(text: str) -> bool:
    """Реплика просит открыть уже найденное («открой её», «покажи ссылку»)."""
    return bool(OPEN_LAST_RE.match((text or "").strip()))


def detect_coding_intent(text: str) -> bool:
    lower = text.lower()
    has_action = any(word in lower for word in CODING_ACTION_WORDS)

    if detect_memory_recall_intent(text) and not has_action:
        return False
    if detect_advisory_intent(text) and not has_action:
        return False
    if detect_howto_intent(text) and not any(
        word in lower for word in ("файл", "код", ".py", "вайбкод", "script", "python")
    ):
        return False
    if ("память" in lower or "памяти" in lower) and not has_action:
        return False
    if detect_system_command_intent(text) and not any(
        word in lower for word in (".py", "код", "вайбкод", "проект", "модул")
    ):
        return False

    if any(word in lower for word in CODING_INTENT_WORDS):
        return True
    if has_action and any(word in lower for word in CODING_CONTEXT_WORDS):
        return True
    return has_action


def detect_coding_affirmative(text: str) -> bool:
    lower = text.lower().strip()
    return any(word in lower for word in CODING_AFFIRMATIVES)


def functions_to_openai_tools(functions: list[Function]) -> list[dict]:
    """Конвертация gigachat Function → OpenAI tools."""
    tools: list[dict] = []
    for fn in functions:
        params = fn.parameters
        properties: dict[str, dict] = {}
        for key, prop in (params.properties or {}).items():
            prop_type = getattr(prop, "type_", None) or getattr(prop, "type", None) or "string"
            entry: dict = {"type": prop_type}
            description = getattr(prop, "description", None)
            if description:
                entry["description"] = description
            properties[key] = entry
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": fn.name,
                    "description": fn.description or "",
                    "parameters": {
                        "type": (
                            getattr(params, "type_", None)
                            or getattr(params, "type", None)
                            or "object"
                        ),
                        "properties": properties,
                        "required": list(params.required or []),
                    },
                },
            }
        )
    return tools


def to_openai_tools(functions: list[Function] | None = None) -> list[dict]:
    """Конвертация gigachat Function → OpenAI tools для Qwen."""
    return functions_to_openai_tools(
        functions if functions is not None else PROJECT_FILE_FUNCTIONS
    )
