from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any

from ..core.graph_store import KnowledgeGraph
from ..core.embedding_manager import EmbeddingManager
from ..modules.anti_looping import AntiLoopingEngine
from ..modules.nickname_manager import NicknameManager
from ..storage.cache import LRUCache
from ..config import MemoryConfig, DEFAULT_CONFIG

logger = logging.getLogger("memory_system.builder")


class ContextBuilder:
    """
    Собирает контекст памяти для LLM из графа знаний.

    Алгоритм:
      1. Проверяет кэш (key = hash запроса)
      2. Ищет прямые совпадения по тексту + прозвищам
      3. Ищет семантически близкие узлы (+1 самое близкое)
      4. Извлекает плавающий подграф (depth=1)
      5. Ранжирует через AntiLoopingEngine
      6. Формирует контекстную строку
    """

    def __init__(
        self,
        graph: KnowledgeGraph,
        embedding_manager: EmbeddingManager,
        anti_loop: AntiLoopingEngine,
        nicknames: NicknameManager,
        cache: LRUCache,
        config: MemoryConfig = DEFAULT_CONFIG,
    ):
        self._graph = graph
        self._emb = embedding_manager
        self._anti_loop = anti_loop
        self._nicknames = nicknames
        self._cache = cache
        self._config = config

    def build(self, user_input: str) -> str:
        start = time.perf_counter()

        cache_key = hashlib.md5(user_input.strip().lower().encode()).hexdigest()
        cached = self._cache.get(cache_key)
        candidate_ids = None
        if cached is not None:
            try:
                ids = json.loads(cached)
                if isinstance(ids, list) and all(isinstance(nid, str) for nid in ids):
                    candidate_ids = set(ids)
            except json.JSONDecodeError:
                pass  # Кэш версии 2.0 содержал готовую строку контекста.
        if candidate_ids is None:
            candidate_ids = set()
            resolved_id = self._nicknames.resolve(user_input)
            if resolved_id:
                candidate_ids.add(resolved_id)
            for nid, _ in self._graph.keyword_search(user_input, top_k=self._config.search_top_k):
                candidate_ids.add(nid)
            for nid, sim, _ in self._graph.semantic_search(user_input, top_k=self._config.semantic_top_k):
                if sim > 0.3:
                    candidate_ids.add(nid)
            self._cache.put(cache_key, json.dumps(sorted(candidate_ids)))

        subgraph_nodes: dict[str, dict[str, Any]] = {}
        for nid in candidate_ids:
            neighbors = self._graph.get_neighbors(nid, depth=self._config.depth)
            subgraph_nodes.update(neighbors)
            node_data = self._graph.get_node(nid)
            if node_data:
                subgraph_nodes[nid] = node_data

        if not subgraph_nodes:
            elapsed = time.perf_counter() - start
            logger.debug("Builder: нет кандидатов (%.3fs)", elapsed)
            return ""

        candidates = []
        for nid, data in subgraph_nodes.items():
            entry = {"id": nid, **data}
            candidates.append(entry)

        ranked = self._anti_loop.rank_nodes(candidates)
        top_nodes = ranked[: self._config.max_context_nodes]

        for node in top_nodes:
            self._anti_loop.mark_used(node["id"])

        context = self._format_context(top_nodes, user_input)

        elapsed = time.perf_counter() - start
        logger.debug("Builder: assembled context (%.3fs, %d nodes)", elapsed, len(top_nodes))

        return context

    def _format_context(self, nodes: list[dict[str, Any]], query: str) -> str:
        if not nodes:
            return ""
        lines = ["[Память агента — релевантные воспоминания:]"]
        for node in nodes:
            text = str(node.get("text", ""))
            node_type = str(node.get("node_type", ""))
            freq = node.get("frequency", 1.0)
            tag = f"[{node_type}]" if node_type else ""
            lines.append(f"- {tag} {text} (freq={freq:.1f})")
        return "\n".join(lines)
