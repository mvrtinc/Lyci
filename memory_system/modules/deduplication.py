from __future__ import annotations

import logging
from typing import Any

import numpy as np

from ..core.embedding_manager import EmbeddingManager, cosine_similarity
from ..core.graph_store import KnowledgeGraph
from ..config import MemoryConfig, DEFAULT_CONFIG

logger = logging.getLogger("memory_system.dedup")


class DeduplicationEngine:
    """
    Склеивание семантически близких сущностей.
    Если cosine similarity > threshold — объединяет узлы (merge).
    Сохраняет историю слияний для отладки.
    """

    def __init__(
        self,
        graph: KnowledgeGraph,
        embedding_manager: EmbeddingManager,
        config: MemoryConfig = DEFAULT_CONFIG,
    ):
        self._graph = graph
        self._emb = embedding_manager
        self._threshold = config.dedup_threshold
        self._merge_history: list[dict[str, Any]] = []

    @property
    def merge_history(self) -> list[dict[str, Any]]:
        return list(self._merge_history)

    def check_and_merge(self, node_id: str) -> str | None:
        """
        Проверяет, есть ли в графе узел, семантически близкий к данному.
        Если да — склеивает и возвращает id оставшегося узла.
        Если нет — возвращает None.
        """
        node_data = self._graph.get_node(node_id)
        if not node_data:
            return None
        node_emb_list = node_data.get("embedding")
        if not node_emb_list:
            return None
        node_emb = np.array(node_emb_list, dtype=np.float32)

        best_sim = 0.0
        best_id: str | None = None
        for other_id, other_data in self._graph.get_all_nodes().items():
            if other_id == node_id:
                continue
            other_emb_list = other_data.get("embedding")
            if not other_emb_list:
                continue
            other_emb = np.array(other_emb_list, dtype=np.float32)
            sim = cosine_similarity(node_emb, other_emb)
            if sim > best_sim:
                best_sim = sim
                best_id = other_id

        if best_id and best_sim >= self._threshold:
            keep_id, remove_id = self._resolve_order(node_id, best_id)
            self._merge_history.append({
                "keep": keep_id,
                "remove": remove_id,
                "similarity": round(best_sim, 4),
                "keep_text": str((self._graph.get_node(keep_id) or {}).get("text", "")),
                "remove_text": str((self._graph.get_node(remove_id) or {}).get("text", "")),
            })
            self._graph.merge_nodes(keep_id, remove_id)
            logger.info(
                "DEDUP: склеены '%s' + '%s' (sim=%.4f)",
                (self._graph.get_node(keep_id) or {}).get("text", ""),
                node_data.get("text", ""),
                best_sim,
            )
            return keep_id
        return None

    def find_duplicates(self, threshold: float | None = None) -> list[dict[str, Any]]:
        threshold = threshold or self._threshold
        all_nodes = self._graph.get_all_nodes()
        node_ids = list(all_nodes.keys())
        duplicates: list[dict[str, Any]] = []

        embeddings: list[tuple[str, np.ndarray]] = []
        for nid in node_ids:
            emb_list = all_nodes[nid].get("embedding")
            if emb_list:
                embeddings.append((nid, np.array(emb_list, dtype=np.float32)))

        for i in range(len(embeddings)):
            for j in range(i + 1, len(embeddings)):
                sim = cosine_similarity(embeddings[i][1], embeddings[j][1])
                if sim >= threshold:
                    duplicates.append({
                        "node_a": embeddings[i][0],
                        "node_b": embeddings[j][0],
                        "similarity": round(sim, 4),
                        "text_a": str(all_nodes[embeddings[i][0]].get("text", "")),
                        "text_b": str(all_nodes[embeddings[j][0]].get("text", "")),
                    })
        return duplicates

    def _resolve_order(self, id_a: str, id_b: str) -> tuple[str, str]:
        a = self._graph.get_node(id_a) or {}
        b = self._graph.get_node(id_b) or {}
        if a.get("frequency", 0) >= b.get("frequency", 0):
            return id_a, id_b
        return id_b, id_a
