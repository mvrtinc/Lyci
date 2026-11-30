# ============================================================
# LLM-клиент: GigaChat или Qwen + function calling (файлы)
# ============================================================

import json
import logging
from core.requests import check_cancelled
from collections.abc import Callable

from gigachat import GigaChat
from gigachat.models import Chat, Messages, MessagesRole

from config import AppConfig, DEFAULT_MODELS, SYSTEM_PROMPT, build_llm_identity_block
from core.dialogue_memory import format_dialogue_context
from core.file_tools import FileManager, default_confirmation
from core.llm_tools import (
    ASSISTANT_STYLE_ADDENDUM,
    CODING_SYSTEM_ADDENDUM,
    MAX_DUPLICATE_TOOL_CALLS,
    MAX_TOOL_ITERATIONS,
    MEMORY_SYSTEM_ADDENDUM,
    OPEN_URL,
    PROJECT_FILE_FUNCTIONS,
    SYSTEM_COMMAND_ADDENDUM,
    SYSTEM_FUNCTIONS,
    WEB_FUNCTIONS,
    WEB_SYSTEM_ADDENDUM,
    ToolExecutor,
    detect_advisory_intent,
    detect_coding_affirmative,
    detect_coding_intent,
    detect_memory_recall_intent,
    detect_open_last_intent,
    detect_system_command_intent,
    detect_explicit_web_intent,
    detect_web_search_intent,
    format_tool_result,
    tool_call_key,
)
from core.project_map import build_project_context
from core.opencode_cli_provider import OpenCodeCLIProvider
from core.qwen_provider import QwenProvider, is_content_inspection_error
from core.system_tools import SystemController
from core.web_search import WebSearch

logger = logging.getLogger("lucy.llm")

ConfirmationCallback = Callable[[str, str, str], bool]

FACT_EXTRACTION_PROMPT = """
Из диалога извлеки только новые факты о пользователе (имя, возраст, интересы, работа).
Если фактов нет — ответь пустой строкой.
Каждый факт с новой строки, без нумерации.
Диалог:
Пользователь: {user_text}
Люси: {assistant_text}
""".strip()


class LLMClient:
    """Чат, RAG-контекст, function calling, извлечение фактов."""

    def __init__(
        self,
        config: AppConfig,
        file_manager: FileManager | None = None,
        on_confirm: ConfirmationCallback | None = None,
    ):
        self.config = config
        self._gigachat: GigaChat | None = None
        self._qwen = QwenProvider(config)
        self._opencode_cli = OpenCodeCLIProvider(config)
        self.chat_history: list[Messages] = []

        if file_manager is not None:
            self.file_manager = file_manager
        else:
            self.file_manager = FileManager(
                config.project_root,
                confirm_callback=on_confirm or default_confirmation,
            )
        self.system_controller = SystemController(
            config.system_aliases_path,
            confirm_callback=on_confirm or default_confirmation,
        )
        # Веб-поиск без API-ключей (Bing/DuckDuckGo). Один экземпляр на
        # клиента: внутри кэш, cookie-сессия и троттлинг запросов.
        self.web_search = WebSearch() if config.web_tools_enabled else None
        self.tool_executor = ToolExecutor(
            self.file_manager,
            system_controller=self.system_controller if config.system_tools_enabled else None,
            web=self.web_search,
        )
        self._coding_session = False
        self._system_session = False
        self._web_session = False
        self._scenario_memory_block = ""

    @property
    def vision_provider(self):
        """OpenAI-совместимый провайдер для описания изображений (или None).

        Нужен realtime-режиму для опционального VLM. Обычные ответы идут
        через `ask`, поэтому прямой доступ к провайдеру не влияет на них.
        """
        return self._qwen

    @property
    def _use_qwen(self) -> bool:
        return self.config.llm_provider.strip().lower() in ("qwen", "openai_compat")

    @property
    def _use_opencode_cli(self) -> bool:
        return self.config.llm_provider.strip().lower() == "opencode_cli"

    def set_confirmation_callback(self, callback: ConfirmationCallback) -> None:
        """Сменить колбэк подтверждения (например, из GUI)."""
        self.file_manager.confirm_callback = callback
        self.system_controller.confirm_callback = callback

    def set_scenario_memory(self, block: str) -> None:
        """Текстовая память сценариев для system prompt."""
        self._scenario_memory_block = (block or "").strip()

    def update_web_tools(self) -> None:
        """Применить флаг web_tools_enabled без перезапуска приложения."""
        if self.config.web_tools_enabled:
            if self.web_search is None:
                self.web_search = WebSearch()
        else:
            self.web_search = None
        self.tool_executor.web = self.web_search

    def _get_gigachat(self) -> GigaChat:
        if not self.config.api_key.strip():
            raise ValueError("Укажите ключ GigaChat в config.json или GIGACHAT_API_KEY")
        if self._gigachat is None:
            self._gigachat = GigaChat(
                credentials=self.config.api_key.strip(),
                verify_ssl_certs=self.config.verify_ssl,
                model=self.config.model,
                timeout=self.config.timeout,
            )
        return self._gigachat

    def reset_client(self) -> None:
        self._gigachat = None
        self._qwen.reset()
        self._opencode_cli.reset()

    def fetch_models(self) -> list[str]:
        if self._use_opencode_cli:
            return self._opencode_cli.fetch_models()
        if self._use_qwen:
            return self._qwen.fetch_models()
        try:
            response = self._get_gigachat().get_models()
            models = [item.id_ for item in response.data if item.id_]
            return models or list(DEFAULT_MODELS)
        except Exception as error:
            logger.warning("Не удалось загрузить модели GigaChat: %s", error)
            return list(DEFAULT_MODELS)

    def clear_history(self) -> None:
        self.chat_history.clear()

    def restore_history(self, exchanges: list[tuple[str, str]]) -> None:
        """Восстановить историю чата из сохранённых диалогов."""
        self.chat_history.clear()
        for user_text, assistant_text in exchanges:
            self.append_exchange(user_text, assistant_text)

    def append_exchange(self, user_text: str, assistant_text: str) -> None:
        """Добавить пару реплик, полученную не через ask (например, из OODA-цикла).

        Без этого история выпадала бы из контекста: OODA отвечает своим
        движком, но диалог должен оставаться единым для LLM и RAG.
        """
        if user_text:
            self.chat_history.append(Messages(role=MessagesRole.USER, content=user_text))
        if assistant_text:
            self.chat_history.append(
                Messages(role=MessagesRole.ASSISTANT, content=assistant_text)
            )

    def format_recent_history(self, limit: int = 8) -> str:
        """Последние пары реплик из истории чата для RAG-контекста."""
        pairs: list[tuple[str, str]] = []
        history = self.chat_history
        index = 0
        while index < len(history) - 1:
            user_msg = history[index]
            assistant_msg = history[index + 1]
            if user_msg.role == MessagesRole.USER and assistant_msg.role == MessagesRole.ASSISTANT:
                pairs.append((user_msg.content or "", assistant_msg.content or ""))
                index += 2
            else:
                index += 1

        return format_dialogue_context(pairs[-limit:])

    def _build_system_prompt(self, context: str = "", question: str = "") -> str:
        parts = [self.config.system_prompt.strip() or SYSTEM_PROMPT]
        parts.append(build_llm_identity_block(self.config))
        parts.append(ASSISTANT_STYLE_ADDENDUM)
        parts.append(MEMORY_SYSTEM_ADDENDUM)
        if self._scenario_memory_block:
            parts.append(f"\nСценарии пользователя:\n{self._scenario_memory_block}")
        if self.config.system_tools_enabled:
            parts.append(SYSTEM_COMMAND_ADDENDUM)
        if self.config.file_tools_enabled:
            parts.append(CODING_SYSTEM_ADDENDUM)
            parts.append(build_project_context())
        if self.config.web_tools_enabled and (
            self._web_session or detect_web_search_intent(question)
        ):
            parts.append(WEB_SYSTEM_ADDENDUM)
        last_search = self._last_search_hint()
        if last_search:
            parts.append(last_search)
        if context.strip():
            parts.append(f"\nКонтекст из памяти:\n{context.strip()}")
        return "\n".join(parts)

    def _last_search_hint(self, limit: int = 3) -> str:
        """Ссылки последнего поиска: чтобы «открой её» не начиналось заново.

        Без этого локальная модель на следующем ходу не знает URL: окно
        диалога короткое, а ответ мог быть перефразирован без ссылки.
        """
        if self.web_search is None:
            return ""
        getter = getattr(self.web_search, "last_search", None)
        if not callable(getter):
            return ""
        try:
            last = getter()
        except Exception:  # noqa: BLE001 — подсказка не должна ронять ответ
            return ""
        if not isinstance(last, dict):
            return ""
        items = [item for item in (last.get("results") or []) if isinstance(item, dict)]
        if not items:
            return ""
        query = str(last.get("query", ""))[:120]
        head = "Ссылки последнего поиска в интернете"
        if query:
            head += f" по запросу «{query}»"
        lines = [
            f"- {str(item.get('title', ''))[:120]} — {item.get('url', '')}"
            for item in items[:limit]
            if str(item.get("url", "")).startswith(("http://", "https://"))
        ]
        if not lines:
            return ""
        return (
            head
            + " (если просят «открой её/его/покажи» — вызови open_url "
            "с этой ссылкой, не ищи заново):\n"
            + "\n".join(lines)
        )

    def _active_functions(self, question: str) -> list:
        """Какие tools отдать модели в этом ходе."""
        functions = []
        want_system = self.config.system_tools_enabled and (
            detect_system_command_intent(question) or self._system_session
        )
        want_coding = self.config.file_tools_enabled and (
            detect_coding_intent(question)
            or (self._coding_session and detect_coding_affirmative(question))
        )
        want_web = self.config.web_tools_enabled and (
            detect_web_search_intent(question) or self._web_session
        )
        if want_system:
            functions.extend(SYSTEM_FUNCTIONS)
        if want_coding:
            functions.extend(PROJECT_FILE_FUNCTIONS)
        if want_web:
            functions.extend(WEB_FUNCTIONS)
            # open_url нужен в том же ходе: «найди и открой» → web_search,
            # затем открыть лучшую ссылку. В системной сессии он уже есть.
            if self.config.system_tools_enabled and all(
                fn.name != OPEN_URL.name for fn in functions
            ):
                functions.append(OPEN_URL)
        if not functions:
            if self.config.system_tools_enabled and detect_system_command_intent(question):
                functions.extend(SYSTEM_FUNCTIONS)
            elif self.config.file_tools_enabled:
                functions.extend(PROJECT_FILE_FUNCTIONS)
        return functions

    def _build_messages(self, question: str, context: str = "") -> list[Messages]:
        messages = [
            Messages(
                role=MessagesRole.SYSTEM,
                content=self._build_system_prompt(context, question),
            )
        ]
        messages.extend(self.chat_history)
        messages.append(Messages(role=MessagesRole.USER, content=question))
        return messages

    def _build_openai_messages(self, question: str, context: str = "") -> list[dict]:
        messages: list[dict] = [
            {"role": "system", "content": self._build_system_prompt(context, question)},
        ]
        for item in self.chat_history:
            if item.role == MessagesRole.USER:
                messages.append({"role": "user", "content": item.content or ""})
            elif item.role == MessagesRole.ASSISTANT:
                messages.append({"role": "assistant", "content": item.content or ""})
        messages.append({"role": "user", "content": question})
        return messages

    def _build_minimal_openai_messages(self, question: str) -> list[dict]:
        """Короткий промпт без RAG, карты проекта и истории — для обхода фильтра Qwen."""
        system = "\n".join(
            [
                self.config.system_prompt.strip() or SYSTEM_PROMPT,
                build_llm_identity_block(self.config),
                "Отвечай кратко и по делу, как персональный ассистент.",
            ]
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": question},
        ]

    def _qwen_complete_safe(self, messages: list[dict], question: str, **kwargs) -> str:
        try:
            return self._qwen.complete(messages, **kwargs)
        except Exception as error:
            if is_content_inspection_error(error):
                logger.warning("Qwen: фильтр контента — повтор без памяти и истории")
                return self._qwen.complete(
                    self._build_minimal_openai_messages(question),
                    **kwargs,
                )
            raise

    def _should_use_tools(self, question: str) -> bool:
        # OpenCode CLI — только текст: function calling не поддерживается
        if self._use_opencode_cli:
            return False
        if not (
            self.config.file_tools_enabled
            or self.config.system_tools_enabled
            or self.config.web_tools_enabled
        ):
            return False

        if detect_memory_recall_intent(question):
            self._coding_session = False
            self._system_session = False
            self._web_session = False
            return False

        # Явное «погугли, что такое X» важнее слов «объясни/что такое»:
        # иначе просьба проверить в сети игнорировалась бы.
        if self.config.web_tools_enabled and detect_explicit_web_intent(question):
            self._web_session = True
            self._coding_session = False
            self._system_session = False
            return True

        if detect_advisory_intent(question):
            self._coding_session = False
            self._system_session = False
            self._web_session = False
            return False

        if self.config.system_tools_enabled and detect_system_command_intent(question):
            self._system_session = True
            self._coding_session = False
            self._web_session = False
            return True

        if self.config.file_tools_enabled and detect_coding_intent(question):
            self._coding_session = True
            self._system_session = False
            self._web_session = False
            return True

        if self.config.web_tools_enabled and detect_web_search_intent(question):
            self._web_session = True
            self._coding_session = False
            self._system_session = False
            return True

        if self._coding_session and detect_coding_affirmative(question):
            return True

        if self._coding_session and len(question.split()) > 6 and not detect_coding_intent(question):
            self._coding_session = False

        if self._system_session and len(question.split()) > 8 and not detect_system_command_intent(question):
            self._system_session = False

        if self._web_session and len(question.split()) > 8 and not detect_web_search_intent(question):
            self._web_session = False

        return False

    def _execute_function_call(self, function_name: str, arguments: dict | None) -> dict:
        check_cancelled()
        result = self.tool_executor.execute(function_name, arguments)
        check_cancelled()
        return result

    def _finalize_gigachat_tool_session(
        self, client: GigaChat, messages: list[Messages]
    ) -> str:
        check_cancelled()
        messages.append(
            Messages(
                role=MessagesRole.SYSTEM,
                content=(
                    "Хватит вызывать инструменты. Дай пользователю понятный текстовый ответ "
                    "на основе уже полученных данных."
                ),
            )
        )
        chat = Chat(
            model=self.config.model,
            messages=messages,
            temperature=self.config.temperature,
            max_tokens=self.config.max_tokens,
        )
        response = client.chat(chat)
        return (response.choices[0].message.content or "").strip()

    def _finalize_qwen_tool_session(self, messages: list[dict]) -> str:
        check_cancelled()
        messages.append(
            {
                "role": "system",
                "content": (
                    "Хватит вызывать инструменты. Дай пользователю понятный текстовый ответ "
                    "на основе уже полученных данных."
                ),
            }
        )
        return self._qwen.complete(messages)

    def _ask_gigachat_with_tools(self, question: str, context: str = "") -> str:
        client = self._get_gigachat()
        messages = self._build_messages(question, context)
        final_answer = ""
        seen_calls: dict[str, int] = {}
        cached_results: dict[str, dict] = {}
        active_functions = self._active_functions(question) or PROJECT_FILE_FUNCTIONS

        for _ in range(MAX_TOOL_ITERATIONS):
            check_cancelled()
            chat = Chat(
                model=self.config.model,
                messages=messages,
                temperature=self.config.temperature,
                max_tokens=self.config.max_tokens,
                functions=active_functions,
                function_call="auto",
            )
            try:
                response = client.chat(chat)
            except Exception as error:
                check_cancelled()
                logger.error("Ошибка GigaChat (tools): %s", error)
                raise

            choice = response.choices[0]
            message = choice.message
            messages.append(message)

            if choice.finish_reason == "function_call" and message.function_call:
                fn_name = message.function_call.name
                fn_args = message.function_call.arguments or {}
                if isinstance(fn_args, str):
                    try:
                        fn_args = json.loads(fn_args)
                    except json.JSONDecodeError:
                        fn_args = {}

                call_key = tool_call_key(fn_name, fn_args)
                seen_calls[call_key] = seen_calls.get(call_key, 0) + 1

                if seen_calls[call_key] > MAX_DUPLICATE_TOOL_CALLS:
                    logger.warning(
                        "Повторный вызов %s — принудительный текстовый ответ", call_key
                    )
                    final_answer = self._finalize_gigachat_tool_session(client, messages)
                    break

                if call_key in cached_results:
                    result = {
                        **cached_results[call_key],
                        "cached": True,
                        "message": (
                            "Этот вызов уже выполнен. Используй полученные данные "
                            "и ответь пользователю текстом."
                        ),
                    }
                else:
                    result = self._execute_function_call(fn_name, fn_args)
                    cached_results[call_key] = result

                messages.append(
                    Messages(
                        role=MessagesRole.FUNCTION,
                        name=fn_name,
                        content=format_tool_result(result),
                    )
                )
                logger.info(
                    "Инструмент %s: %s",
                    fn_name,
                    result.get("message", result.get("ok")),
                )
                continue

            final_answer = (message.content or "").strip()
            break
        else:
            logger.warning("Лимит итераций инструментов — принудительный текстовый ответ")
            final_answer = self._finalize_gigachat_tool_session(client, messages)
            if not final_answer:
                final_answer = "Слишком много шагов с файлами. Уточни задачу попроще."

        return final_answer

    def _ask_qwen_with_tools(self, question: str, context: str = "") -> str:
        messages = self._build_openai_messages(question, context)
        active = self._active_functions(question) or PROJECT_FILE_FUNCTIONS
        return self._qwen.complete_with_tools(
            messages,
            execute_tool=self._execute_function_call,
            finalize_without_tools=self._finalize_qwen_tool_session,
            functions=active,
        )

    def _ask_with_tools(self, question: str, context: str = "") -> str:
        if self._use_qwen:
            final_answer = self._ask_qwen_with_tools(question, context)
        else:
            final_answer = self._ask_gigachat_with_tools(question, context)

        self.chat_history.append(Messages(role=MessagesRole.USER, content=question))
        self.chat_history.append(Messages(role=MessagesRole.ASSISTANT, content=final_answer))
        if detect_system_command_intent(question):
            self._system_session = True
        elif detect_web_search_intent(question):
            self._web_session = True
        else:
            self._coding_session = True
        return final_answer

    def _open_last_search_if_asked(self, question: str) -> str | None:
        """Открыть ссылку из последнего поиска по просьбе «открой её».

        `None` — обычный путь (просьбы нет, ссылки нет или открыть не вышло).
        """
        if self.web_search is None or not detect_open_last_intent(question):
            return None
        getter = getattr(self.web_search, "last_search", None)
        if not callable(getter):
            return None
        try:
            last = getter()
        except Exception:  # noqa: BLE001 — деградируем в обычный путь
            return None
        items = [
            item for item in ((last or {}).get("results") or [])
            if isinstance(item, dict)
            and str(item.get("url", "")).startswith(("http://", "https://"))
        ]
        if not items:
            return None
        url = str(items[0]["url"])
        result = self._execute_function_call("open_url", {"url": url})
        if not isinstance(result, dict) or result.get("ok") is False:
            return None
        title = str(items[0].get("title", "")).strip()
        answer = f"Открыла: {title}\n{url}" if title else f"Открыла: {url}"
        logger.info("Открыла ссылку из последнего поиска: %s", url)
        self.chat_history.append(Messages(role=MessagesRole.USER, content=question))
        self.chat_history.append(Messages(role=MessagesRole.ASSISTANT, content=answer))
        return answer

    def ask(self, question: str, context: str = "", *, force_tools: bool = False) -> str:
        """Отправить вопрос с опциональным RAG-контекстом и инструментами."""
        check_cancelled()
        # «Открой её» после поиска: ссылка уже известна — не тратим ход
        # модели на угадывание URL и не теряем тему.
        opened = self._open_last_search_if_asked(question)
        if opened is not None:
            return opened
        if self._use_opencode_cli:
            provider_name = "opencode_cli"
        elif self._use_qwen:
            provider_name = "qwen"
        else:
            provider_name = "gigachat"
        logger.info("LLM запрос: %s / %s", provider_name, self.config.model)

        if force_tools or self._should_use_tools(question):
            return self._ask_with_tools(question, context)

        try:
            if self._use_opencode_cli:
                answer = self._opencode_cli.complete(
                    self._build_openai_messages(question, context)
                )
            elif self._use_qwen:
                answer = self._qwen_complete_safe(
                    self._build_openai_messages(question, context),
                    question,
                )
            else:
                client = self._get_gigachat()
                chat = Chat(
                    model=self.config.model,
                    messages=self._build_messages(question, context),
                    temperature=self.config.temperature,
                    max_tokens=self.config.max_tokens,
                )
                response = client.chat(chat)
                answer = (response.choices[0].message.content or "").strip()
        except Exception as error:
            check_cancelled()
            provider = (
                "OpenCode CLI"
                if self._use_opencode_cli
                else ("Qwen" if self._use_qwen else "GigaChat")
            )
            logger.error("Ошибка %s: %s", provider, error)
            raise

        self.chat_history.append(Messages(role=MessagesRole.USER, content=question))
        self.chat_history.append(Messages(role=MessagesRole.ASSISTANT, content=answer))
        return answer

    def extract_facts(self, user_text: str, assistant_text: str) -> list[str]:
        """Извлечь факты о пользователе из реплики диалога."""
        # OpenCode CLI: каждый вызов — холодный старт, извлечение фактов
        # удвоило бы задержку озвучки. Память диалога работает через jsonl.
        if self._use_opencode_cli:
            return []
        prompt = FACT_EXTRACTION_PROMPT.format(
            user_text=user_text,
            assistant_text=assistant_text,
        )
        try:
            if self._use_qwen:
                raw = self._qwen_complete_safe(
                    [{"role": "user", "content": prompt}],
                    prompt,
                    temperature=0.2,
                )
            else:
                client = self._get_gigachat()
                chat = Chat(
                    model=self.config.model,
                    messages=[Messages(role=MessagesRole.USER, content=prompt)],
                    temperature=0.2,
                    max_tokens=256,
                )
                response = client.chat(chat)
                raw = (response.choices[0].message.content or "").strip()
        except Exception as error:
            logger.warning("Не удалось извлечь факты: %s", error)
            return []

        from core.fact_validation import is_valid_user_fact

        facts = [line.strip("-• ").strip() for line in raw.splitlines() if line.strip()]
        return [fact for fact in facts if is_valid_user_fact(fact)]
