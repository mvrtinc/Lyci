# ============================================================
# Qwen / OpenAI-совместимый API (Gemini, DashScope, llama.cpp)
# ============================================================

import json
import logging
from core.requests import check_cancelled
import uuid
import httpx

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    OpenAI,
    RateLimitError,
)

from config import AppConfig, DEFAULT_OPENAI_COMPAT_MODELS, DEFAULT_QWEN_MODELS
from core.llm_tools import (
    MAX_DUPLICATE_TOOL_CALLS,
    MAX_TOOL_ITERATIONS,
    format_tool_result,
    to_openai_tools,
    tool_call_key,
)

logger = logging.getLogger("lucy.qwen")


def is_content_inspection_error(error: Exception) -> bool:
    text = str(error).lower()
    return "data_inspection_failed" in text or "inappropriate content" in text


class QwenProvider:
    """Клиент OpenAI-совместимого Chat Completions API.

    Основная модель может быть в облаке (Gemini), резервная — локальная
    llama на `127.0.0.1:<llama_port>`. Резерв включается только при
    временных сбоях облака: нет сети, таймаут, 429/5xx. Ошибки запроса
    (400/401/404) не маскируются локальной моделью — это ошибки конфигурации.
    """

    def __init__(self, config: AppConfig):
        self.config = config
        self._client: OpenAI | None = None
        self._fallback: OpenAI | None = None

    def reset(self) -> None:
        for client in (self._client, self._fallback):
            close = getattr(client, "close", None)
            if close:
                close()
        self._client = None
        self._fallback = None

    def get_client(self) -> OpenAI:
        if not self.config.qwen_api_key.strip():
            raise ValueError(
                "Укажите API-ключ LLM в настройках или переменной окружения"
            )
        if self._client is None:
            self._client = OpenAI(
                http_client=httpx.Client(trust_env=False),
                api_key=self.config.qwen_api_key.strip(),
                base_url=self.config.qwen_base_url.strip(),
                timeout=float(self.config.timeout),
                max_retries=1,   # один повтор: голосовой ответ не должен ждать минуту
            )
        return self._client

    # -- локальный резерв -------------------------------------------------

    def _fallback_available(self) -> bool:
        """Резерв включён и основной endpoint не локальный (иначе смысла нет)."""
        if not bool(getattr(self.config, "fallback_enabled", False)):
            return False
        if self.config.llm_provider.strip().lower() != "openai_compat":
            return False
        base = (self.config.qwen_base_url or "").strip().lower()
        return not base.startswith(("http://127.0.0.1", "http://localhost"))

    def get_fallback_client(self) -> OpenAI:
        """Клиент локальной llama; ключ ей не нужен, но SDK требует непустой."""
        if self._fallback is None:
            port = int(getattr(self.config, "llama_port", 8080) or 8080)
            self._fallback = OpenAI(
                http_client=httpx.Client(trust_env=False),
                api_key="local",
                base_url=f"http://127.0.0.1:{port}/v1",
                timeout=max(60.0, float(self.config.timeout)),
                max_retries=0,   # локальный сервер либо отвечает, либо его нет
            )
        return self._fallback

    @staticmethod
    def _can_fallback(error: Exception) -> bool:
        """Сбой облака, при котором имеет смысл локальный резерв."""
        if isinstance(error, (APIConnectionError, APITimeoutError, RateLimitError)):
            return True
        if not isinstance(error, APIStatusError):
            return False
        if error.status_code in (429, 500, 502, 503, 504):
            return True
        return error.status_code == 400 and "location is not supported" in str(error).lower()

    def _complete_with(
        self,
        client: OpenAI,
        messages: list[dict],
        temperature: float | None,
    ) -> str:
        response = client.chat.completions.create(
            model=self.config.model,
            messages=messages,
            temperature=temperature if temperature is not None else self.config.temperature,
            max_tokens=self.config.max_tokens,
        )
        return (response.choices[0].message.content or "").strip()

    # -- публичный API ----------------------------------------------------

    def fetch_models(self) -> list[str]:
        try:
            response = self.get_client().models.list()
            models = [item.id for item in response.data if item.id]
            provider = self.config.llm_provider.strip().lower()
            if provider == "openai_compat":
                return models or list(DEFAULT_OPENAI_COMPAT_MODELS)
            qwen_models = [name for name in models if "qwen" in name.lower()]
            return qwen_models or list(DEFAULT_QWEN_MODELS)
        except Exception as error:
            logger.warning("Не удалось загрузить модели: %s", error)
            if self.config.llm_provider.strip().lower() == "openai_compat":
                return list(DEFAULT_OPENAI_COMPAT_MODELS)
            return list(DEFAULT_QWEN_MODELS)

    def complete(self, messages: list[dict], *, temperature: float | None = None) -> str:
        check_cancelled()
        try:
            return self._complete_with(self.get_client(), messages, temperature)
        except Exception as error:
            check_cancelled()
            if not (self._fallback_available() and self._can_fallback(error)):
                raise
            logger.warning(
                "Облачная LLM недоступна (%s) — отвечаю локальной llama", error,
            )
            try:
                return self._complete_with(
                    self.get_fallback_client(), messages, temperature,
                )
            except Exception as fallback_error:
                logger.error("Локальная llama тоже недоступна: %s", fallback_error)
                raise error from fallback_error

    def complete_with_tools(
        self,
        messages: list[dict],
        *,
        execute_tool,
        finalize_without_tools,
        functions=None,
    ) -> str:
        # Копия на каждый попытку: цикл инструментов дописывает сообщения,
        # и повтор с середины диалога сломал бы историю (tool без tool_call).
        base_messages = list(messages)
        tool_state = {"used": False}

        def tracked_execute(name: str, args: dict) -> dict:
            check_cancelled()
            tool_state["used"] = True
            return execute_tool(name, args)

        try:
            return self._complete_with_tools_impl(
                self.get_client(), list(base_messages),
                tracked_execute, finalize_without_tools, functions,
            )
        except Exception as error:
            check_cancelled()
            if not (self._fallback_available() and self._can_fallback(error)):
                raise
            if tool_state["used"]:
                # Инструмент уже сработал (мог удалить файл) — повторять
                # тот же сценарий на другой модели небезопасно.
                logger.warning(
                    "Сбой LLM после выполнения инструмента — резерв не используем",
                )
                raise
            logger.warning(
                "Облачная LLM с инструментами недоступна (%s) — локальная llama", error,
            )
            try:
                return self._complete_with_tools_impl(
                    self.get_fallback_client(), list(base_messages),
                    tracked_execute, finalize_without_tools, functions,
                )
            except Exception as fallback_error:
                logger.error("Локальная llama тоже недоступна: %s", fallback_error)
                raise error from fallback_error

    def _complete_with_tools_impl(
        self,
        client: OpenAI,
        messages: list[dict],
        execute_tool,
        finalize_without_tools,
        functions=None,
    ) -> str:
        openai_tools = to_openai_tools(functions)
        seen_calls: dict[str, int] = {}
        cached_results: dict[str, dict] = {}
        final_answer = ""

        for _ in range(MAX_TOOL_ITERATIONS):
            check_cancelled()
            response = client.chat.completions.create(
                model=self.config.model,
                messages=messages,
                tools=openai_tools,
                tool_choice="auto",
                temperature=self.config.temperature,
                max_tokens=self.config.max_tokens,
            )
            message = response.choices[0].message
            assistant_entry: dict = {"role": "assistant", "content": message.content or ""}
            if message.tool_calls:
                assistant_entry["tool_calls"] = []
                for call in message.tool_calls:
                    entry = {
                        "id": call.id,
                        "type": call.type,
                        "function": {
                            "name": call.function.name,
                            "arguments": call.function.arguments,
                        },
                    }
                    # Gemini кладёт в tool call thought_signature; без возврата
                    # этого поля второй круг с результатом инструмента падает
                    # с 400 «Function call is missing a thought_signature».
                    extra = getattr(call, "extra_content", None)
                    if extra:
                        entry["extra_content"] = extra
                    assistant_entry["tool_calls"].append(entry)
            messages.append(assistant_entry)

            if not message.tool_calls:
                final_answer = (message.content or "").strip()
                break

            force_finalize = False
            for call in message.tool_calls:
                fn_name = call.function.name
                try:
                    fn_args = json.loads(call.function.arguments or "{}")
                except json.JSONDecodeError:
                    fn_args = {}

                call_key = tool_call_key(fn_name, fn_args)
                seen_calls[call_key] = seen_calls.get(call_key, 0) + 1
                if seen_calls[call_key] > MAX_DUPLICATE_TOOL_CALLS:
                    logger.warning("Qwen: повтор %s — принудительный ответ", call_key)
                    force_finalize = True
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
                    result = execute_tool(fn_name, fn_args)
                    cached_results[call_key] = result

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id or str(uuid.uuid4()),
                        "content": format_tool_result(result),
                    }
                )
                logger.info(
                    "Инструмент %s: %s",
                    fn_name,
                    result.get("message", result.get("ok")),
                )

            if force_finalize:
                final_answer = finalize_without_tools(messages)
                break
        else:
            logger.warning("Qwen: лимит итераций инструментов")
            final_answer = finalize_without_tools(messages)

        if not final_answer:
            final_answer = "Слишком много шагов с файлами. Уточни задачу попроще."
        return final_answer
