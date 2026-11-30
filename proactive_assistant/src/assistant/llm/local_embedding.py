"""Локальные эмбеддинги через sentence-transformers (CPU, без API-ключей).

Модель по умолчанию — paraphrase-multilingual-MiniLM-L12-v2 (384 измерения,
хорошо работает с русским). Смена модели = правка `embedding.model` и
`embedding.dimensions` в settings.yaml + VECTOR(dim) в схеме БД.

Вычисления блокирующие (torch) — выполняются в отдельном потоке,
чтобы не тормозить event loop.
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

from ..config import LLMConfig
from ..logging_setup import metrics

log = logging.getLogger(__name__)


class LocalEmbedding:
    """Эмбеддинги на локальной модели (ленивая загрузка при первом вызове)."""

    def __init__(self, cfg: LLMConfig) -> None:
        self.cfg = cfg
        self._model: Any = None
        self._lock = asyncio.Lock()

    async def _get_model(self) -> Any:
        if self._model is None:
            async with self._lock:
                if self._model is None:
                    log.info("Загружаю локальную модель эмбеддингов: %s", self.cfg.model)
                    # Импорт torch — тоже в потоке: он занимает 10–15 с и,
                    # оказавшись в event loop, задерживал старт проактива.
                    self._model = await asyncio.to_thread(self._load_model)
                    log.info("Модель загружена")
        return self._model

    def _cached_snapshot(self, model: str) -> str | None:
        """Путь в кэше HF для repo-id; None, если модели там нет."""
        try:
            from huggingface_hub import snapshot_download

            return snapshot_download(model, local_files_only=True)
        except Exception:  # noqa: BLE001 — кэша нет: будет загрузка из сети
            return None

    def _local_snapshot(self) -> str | None:
        """Путь к скачанной модели в кэше HF (без единого сетевого запроса).

        Передавать `SentenceTransformer` готовый путь, а не repo-id, важно:
        новые версии sentence-transformers даже с `local_files_only=True`
        дёргают HF за конфигом processor. При медленной сети это десятки
        секунд, из-за чего проактивный движок не успевал стартовать.
        """
        model = str(self.cfg.model or "").strip()
        if not model:
            return None
        if Path(model).exists():  # модель уже указана локальным путём
            return model
        path = self._cached_snapshot(model)
        if path is None and "/" not in model:
            # Старые конфиги писали короткое имя без организации: в кэше
            # модель лежит под sentence-transformers/<имя>.
            path = self._cached_snapshot(f"sentence-transformers/{model}")
        return path

    def _load_model(self, factory: Any | None = None) -> Any:
        """Загрузить модель: сначала из локального кэша, иначе — скачать.

        Выполняется в отдельном потоке, поэтому импорт sentence-transformers
        и torch не блокирует event loop (иначе проактив не успевал стартовать).

        Сеть нужна только при самом первом запуске, когда модели ещё нет
        в кэше. Для загрузки из сети ставим короткие таймауты: старт Люси
        не должен зависать на недоступном Hugging Face.
        """
        if factory is None:
            from sentence_transformers import SentenceTransformer

            factory = SentenceTransformer
        # device='cpu' — предсказуемо на любой машине
        local_path = self._local_snapshot()
        if local_path is not None:
            try:
                return factory(local_path, device="cpu", local_files_only=True)
            except Exception as error:  # noqa: BLE001 — неполный кэш: пробуем сеть
                if "interpreter shutdown" in str(error):
                    # Процесс завершается: качать модель из сети уже незачем
                    # (иначе выход Люси ждал бы сетевые таймауты).
                    raise
                log.warning(
                    "Локальная копия модели эмбеддингов повреждена — "
                    "перекачиваю из Hugging Face",
                    exc_info=True,
                )
        else:
            log.warning(
                "Модель эмбеддингов не найдена в кэше — загружаю из Hugging Face"
            )
        # Ограничиваем сетевые ожидания: недоступный HF не должен съедать
        # минуты на старте. Значения не перетирают явную настройку пользователя.
        os.environ.setdefault("HF_HUB_ETAG_TIMEOUT", "10")
        os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "30")
        return factory(self.cfg.model, device="cpu")

    def _encode_sync(self, model: Any, texts: list[str]) -> list[list[float]]:
        vectors = model.encode(
            texts,
            normalize_embeddings=True,  # косинусное сходство работает «из коробки»
            show_progress_bar=False,
        )
        return [v.tolist() for v in vectors]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        # Батчами по batch_size из конфига (не перегружаем память CPU)
        model = await self._get_model()
        results: list[list[float]] = []
        size = max(1, self.cfg.batch_size)
        for i in range(0, len(texts), size):
            batch = texts[i:i + size]
            vectors = await asyncio.to_thread(self._encode_sync, model, batch)
            results.extend(vectors)
        metrics.incr("llm.embed_calls", len(texts))
        return results

    async def embed_one(self, text: str) -> list[float]:
        return (await self.embed([text]))[0]

    async def warmup(self) -> None:
        """Загрузить модель заранее: первый ответ не должен ждать ~20 с.

        Ошибку не пробрасываем — без эмбеддингов OODA деградирует, но
        Люси обязана запуститься и отвечать обычным путём.
        """
        try:
            await self._get_model()
        except Exception:  # noqa: BLE001 — старт важнее прогрева
            log.exception("Не удалось прогреть модель эмбеддингов")

    async def aclose(self) -> None:
        self._model = None  # освободить память
