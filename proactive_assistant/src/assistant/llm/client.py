"""Асинхронный LLM-клиент поверх OpenAI-совместимого HTTP API.

Почему свой тонкий клиент, а не LangChain:
- нужен ровно один вызов `chat()` + один `embed()`;
- провайдер — любой OpenAI-совместимый endpoint (OpenAI, Anthropic-compat,
  ollama, LM Studio), переключается конфигом без правки кода;
- retry/логирование/metrics — под нашим контролем.

Замена на LangChain/LiteLLM = реализовать тот же интерфейс LLMClient.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import httpx

from ..config import LLMConfig
from ..logging_setup import metrics

log = logging.getLogger(__name__)

# Извлечение JSON из ответа LLM: модель может обернуть его в ```json ... ```
_JSON_RE = re.compile(r"\{.*\}|\[.*\]", re.DOTALL)


def extract_json(text: str) -> Any:
    """Достать валидный JSON из текстового ответа LLM.

    Терпимы к форматированию (code-fences, пояснения вокруг) — типичная
    причина падений агентов на проде.
    """
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = _JSON_RE.search(text)
    if match:
        return json.loads(match.group(0))
    raise ValueError(f"В ответе LLM не найден JSON: {text[:200]!r}")


# Признаки того, что 400/404 вызван именно response_format, а не другой причиной
_JSON_MODE_MARKERS = (
    "response_format",
    "json_object",
    "json mode",
    "json_schema",
    "response format",
)


def _mentions_json_mode(detail: str) -> bool:
    """Ошибка говорит о неподдержанном JSON-режиме, а не о чём-то другом?"""
    lowered = (detail or "").lower()
    return any(marker in lowered for marker in _JSON_MODE_MARKERS)


class LLMClient:
    """Клиент одной LLM-модели (chat + embeddings)."""

    def __init__(self, cfg: LLMConfig, *, client: httpx.AsyncClient | None = None) -> None:
        self.cfg = cfg
        self._client = client or httpx.AsyncClient(
            timeout=cfg.timeout_s,
            proxy=cfg.proxy or None,
            # trust_env=False: на Windows urllib/httpx иначе подхватывают
            # системный SOCKS-прокси из реестра (zapret/VPN), который httpx
            # не поддерживает. VPN здесь работает на уровне TUN, прокси не нужен.
            trust_env=False,
        )
        self._owns_client = client is None
        # None — ещё не знаем; False — endpoint отверг response_format
        self._json_mode_supported: bool | None = None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # -- internals ---------------------------------------------------------

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        """POST с ретраями только для временных сбоев (сеть / 429 / 5xx).

        4xx (кроме 429) не ретраим: это ошибка запроса, и вызывающий код
        должен решить, что делать (например, повторить без `response_format`).
        """
        url = f"{self.cfg.base_url.rstrip('/')}/{path}"
        # llama-server не требует ключа: пустой Bearer httpx отвергает как
        # «Illegal header value», поэтому шлём заголовок только при наличии ключа
        headers = {"Authorization": f"Bearer {self.cfg.api_key}"} if self.cfg.api_key else {}
        attempts = max(1, int(self.cfg.max_retries))
        last_exc: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                resp = await self._client.post(url, json=payload, headers=headers)
            except (httpx.HTTPError, httpx.TimeoutException) as exc:
                last_exc = exc
            else:
                if resp.status_code not in (429, 500, 502, 503, 504):
                    if resp.status_code >= 400:
                        metrics.incr("llm.client_errors")
                        raise httpx.HTTPStatusError(
                            f"HTTP {resp.status_code}: {resp.text[:300]}",
                            request=resp.request, response=resp,
                        )
                    try:
                        return resp.json()
                    except ValueError as exc:
                        raise RuntimeError(
                            f"LLM {self.cfg.model}: ответ не является JSON: "
                            f"{resp.text[:200]!r}"
                        ) from exc
                last_exc = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code}: {resp.text[:300]}",
                    request=resp.request, response=resp,
                )
            if attempt >= attempts:
                break  # последняя попытка: не спим зря, сразу отдаём сбой
            delay = min(2 ** attempt * 0.5, 15.0)  # 1s, 2s, 4s, ... capped 15s
            metrics.incr("llm.retries")
            log.warning(
                "LLM %s попытка %d/%d не удалась (%s), повтор через %.1fs",
                self.cfg.model, attempt, attempts, last_exc, delay,
            )
            await asyncio.sleep(delay)
        metrics.incr("llm.errors")
        raise RuntimeError(
            f"LLM {self.cfg.model} недоступна после {attempts} попыток"
        ) from last_exc

    def _log_usage(self, data: dict[str, Any]) -> None:
        """Учесть токены ответа: без этого стоимость облака не видна."""
        usage = data.get("usage") or {}
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("completion_tokens") or 0)
        if prompt:
            metrics.incr("llm.prompt_tokens", prompt)
        if completion:
            metrics.incr("llm.completion_tokens", completion)
        if prompt or completion:
            log.debug(
                "LLM usage model=%s prompt=%d completion=%d",
                self.cfg.model, prompt, completion,
            )

    # -- public API --------------------------------------------------------

    async def chat(
        self,
        system: str,
        user: str,
        *,
        temperature: float | None = None,
        response_json: bool = False,
        max_tokens: int | None = None,
    ) -> str:
        """Один чат-вызов. `response_json=True` включает json_mode (если endpoint поддерживает)."""
        payload: dict[str, Any] = {
            "model": self.cfg.model,
            "temperature": self.cfg.temperature if temperature is None else temperature,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if response_json:
            payload["response_format"] = {"type": "json_object"}
        if max_tokens:
            # Потолок генерации: локальная модель не «расползается»
            # и не тратит секунды на лишние токены.
            payload["max_tokens"] = max_tokens
        if self.cfg.reasoning_effort:
            # Gemini: thinking-токены = лишние секунды и деньги
            payload["reasoning_effort"] = self.cfg.reasoning_effort
        data = await self._post("chat/completions", payload)
        metrics.incr("llm.chat_calls")
        self._log_usage(data)
        return data["choices"][0]["message"]["content"]

    async def chat_json(self, system: str, user: str, **kw: Any) -> Any:
        """chat() + JSON. Если endpoint не знает response_format — повтор без него."""
        if self._json_mode_supported is False:
            text = await self.chat(system, user, response_json=False, **kw)
        else:
            try:
                text = await self.chat(system, user, response_json=True, **kw)
                self._json_mode_supported = True
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code if exc.response is not None else 0
                detail = self._error_text(exc)
                if status not in (400, 404, 415, 422) or not _mentions_json_mode(detail):
                    # 400 бывает и по другой причине (например, «User location
                    # is not supported» у Gemini без VPN) — повтор без
                    # response_format ничего не исправит и лишь тратит время.
                    raise
                metrics.incr("llm.json_mode_fallback")
                log.warning(
                    "LLM %s: response_format не поддержан (HTTP %s) — повтор без него",
                    self.cfg.model, status,
                )
                self._json_mode_supported = False
                text = await self.chat(system, user, response_json=False, **kw)
        return extract_json(text)

    @staticmethod
    def _error_text(exc: httpx.HTTPStatusError) -> str:
        try:
            return exc.response.text[:500]
        except Exception:  # noqa: BLE001 — тело ответа не критично
            return ""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Батчевый эмбеддинг. Один вызов = один embedding-запрос (batch_size в конфиге)."""
        if not texts:
            return []
        data = await self._post(
            "embeddings",
            {"model": self.cfg.model, "input": texts},
        )
        metrics.incr("llm.embed_calls", len(texts))
        self._log_usage(data)
        items = sorted(data["data"], key=lambda d: d["index"])
        return [item["embedding"] for item in items]

    async def embed_one(self, text: str) -> list[float]:
        return (await self.embed([text]))[0]
