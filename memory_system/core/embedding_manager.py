from __future__ import annotations

import hashlib
import logging
from abc import ABC, abstractmethod

import numpy as np

logger = logging.getLogger("memory_system.embedding")


class IEmbeddingProvider(ABC):
    """Интерфейс провайдера эмбеддингов — позволяет заменить модель."""

    @abstractmethod
    def encode(self, texts: list[str]) -> np.ndarray:
        """Возвращает матрицу эмбеддингов (N x dim)."""
        ...

    @abstractmethod
    def encode_single(self, text: str) -> np.ndarray:
        """Эмбеддинг одного текста (dim,)."""
        ...

    @property
    @abstractmethod
    def dim(self) -> int:
        ...


class SentenceTransformerProvider(IEmbeddingProvider):
    """Провайдер на базе sentence-transformers."""

    def __init__(self, model_name: str = "all-MiniLM-L6-v2", device: str = "cpu"):
        from sentence_transformers import SentenceTransformer
        self._model = SentenceTransformer(model_name, device=device)
        self._dim = self._model.get_sentence_embedding_dimension()
        logger.info("SentenceTransformer загружен: %s (dim=%d)", model_name, self._dim)

    def encode(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self._dim), dtype=np.float32)
        return self._model.encode(texts, convert_to_numpy=True, show_progress_bar=False)

    def encode_single(self, text: str) -> np.ndarray:
        return self.encode([text])[0]

    @property
    def dim(self) -> int:
        return self._dim


class FakeEmbeddingProvider(IEmbeddingProvider):
    """Заглушка для тестов — не требуетsentence-transformers. Простой хэш-эмбеддинг."""

    def __init__(self, dim: int = 384):
        self._dim = dim

    def encode(self, texts: list[str]) -> np.ndarray:
        return np.array([self._hash_text(t) for t in texts], dtype=np.float32)

    def encode_single(self, text: str) -> np.ndarray:
        return self._hash_text(text)

    def _hash_text(self, text: str) -> np.ndarray:
        h = hashlib.sha512(text.lower().strip().encode()).digest()
        raw = np.frombuffer(h, dtype=np.uint8).astype(np.float32)
        repeats = (self._dim // len(raw)) + 1
        vec = np.tile(raw, repeats)[: self._dim]
        norm = np.linalg.norm(vec)
        return vec / norm if norm > 0 else vec

    @property
    def dim(self) -> int:
        return self._dim


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    norm_a = np.linalg.norm(a)
    norm_b = np.linalg.norm(b)
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return float(np.dot(a, b) / (norm_a * norm_b))


def cosine_similarity_matrix(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """a: (N, dim), b: (M, dim) -> (N, M) матрица косинусных сходств."""
    a_norm = a / (np.linalg.norm(a, axis=1, keepdims=True) + 1e-10)
    b_norm = b / (np.linalg.norm(b, axis=1, keepdims=True) + 1e-10)
    return a_norm @ b_norm.T


class EmbeddingManager:
    """Кэширующий менеджер эмбеддингов."""

    def __init__(self, provider: IEmbeddingProvider):
        self._provider = provider
        self._cache: dict[str, np.ndarray] = {}

    @property
    def provider(self) -> IEmbeddingProvider:
        return self._provider

    def get_embedding(self, text: str) -> np.ndarray:
        key = text.lower().strip()
        if key in self._cache:
            return self._cache[key]
        emb = self._provider.encode_single(text)
        self._cache[key] = emb
        return emb

    def get_embeddings(self, texts: list[str]) -> np.ndarray:
        result = []
        uncached_indices: list[int] = []
        uncached_texts: list[str] = []
        for i, t in enumerate(texts):
            key = t.lower().strip()
            if key in self._cache:
                result.append(self._cache[key])
            else:
                uncached_indices.append(i)
                uncached_texts.append(t)
                result.append(None)
        if uncached_texts:
            new_embs = self._provider.encode(uncached_texts)
            for idx, emb in zip(uncached_indices, new_embs):
                key = texts[idx].lower().strip()
                self._cache[key] = emb
                result[idx] = emb
        return np.array(result, dtype=np.float32)

    def clear_cache(self) -> None:
        self._cache.clear()

    @property
    def cache_size(self) -> int:
        return len(self._cache)
