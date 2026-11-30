from __future__ import annotations

import logging
from typing import Any

from .config import MemoryConfig, DEFAULT_CONFIG
from .core.embedding_manager import (
    EmbeddingManager,
    FakeEmbeddingProvider,
    IEmbeddingProvider,
    SentenceTransformerProvider,
)
from .core.graph_store import KnowledgeGraph
from .modules.anti_looping import AntiLoopingEngine
from .modules.builder import ContextBuilder
from .modules.deduplication import DeduplicationEngine
from .modules.nickname_manager import NicknameManager
from .storage.cache import LRUCache
from .storage.timeline import TimelineStore
from .storage.wiki import WikiStore

logger = logging.getLogger("memory_system")


class MemorySystem:
    """
    Главный оркестратор системы памяти.
    Связывает все 6 модулей в единый pipeline.

    Использование:
        ms = MemorySystem()
        context = ms.query("Расскажи про Python")
        ms.ingest("Пользователь", "Я люблю Python")
    """

    def __init__(
        self,
        config: MemoryConfig | None = None,
        use_real_embeddings: bool = False,
    ):
        self.config = config or DEFAULT_CONFIG
        data_dir = self.config.base_dir / "data"
        data_dir.mkdir(parents=True, exist_ok=True)

        if use_real_embeddings:
            provider: IEmbeddingProvider = SentenceTransformerProvider(
                self.config.embedding_model,
                self.config.embedding_device,
            )
        else:
            provider = FakeEmbeddingProvider(dim=self.config.embedding_dim)

        self.embeddings = EmbeddingManager(provider)
        self.graph = KnowledgeGraph(self.embeddings, self.config.graph_path)
        self.anti_loop = AntiLoopingEngine(self.config)
        self.nicknames = NicknameManager(data_dir / "nicknames.json")
        self.cache = LRUCache(
            self.config.cache_max_size,
            self.config.cache_ttl_seconds,
            self.config.cache_path,
        )
        self.dedup = DeduplicationEngine(self.graph, self.embeddings, self.config)
        self.timeline = TimelineStore(self.config.timeline_path)
        self.wiki = WikiStore(self.config.wiki_path)
        self.builder = ContextBuilder(
            self.graph,
            self.embeddings,
            self.anti_loop,
            self.nicknames,
            self.cache,
            self.config,
        )

    def query(self, user_input: str) -> str:
        self.anti_loop.process_query()
        self.graph.apply_decay(self.config.decay_factor, self.config.min_frequency)
        context = self.builder.build(user_input)
        return context

    def ingest(
        self,
        user_text: str,
        assistant_text: str,
        entities: list[dict[str, Any]] | None = None,
        facts: list[str] | None = None,
    ) -> None:
        self.timeline.add(user_text, assistant_text)

        if entities:
            self.cache.clear()
            node_ids: list[str] = []
            for ent in entities:
                text = ent.get("text", "")
                node_type = ent.get("type", "entity")
                nid = self.graph.get_or_create_node(text, node_type)
                for rel_text in ent.get("related_to", []):
                    rel_id = self.graph.get_or_create_node(rel_text, "entity")
                    self.graph.add_edge(nid, rel_id, "related_to")
                dedup_result = self.dedup.check_and_merge(nid)
                if dedup_result and dedup_result != nid:
                    nid = dedup_result
                node_ids.append(nid)

            for i in range(len(node_ids)):
                for j in range(i + 1, len(node_ids)):
                    self.graph.add_edge(node_ids[i], node_ids[j], "co_mentioned")

        if facts:
            for fact in facts:
                if fact.strip():
                    self.wiki.add_fact(fact, source="dialogue")

    def add_nickname(self, nickname: str, entity_text: str) -> None:
        nid = self.graph.get_or_create_node(entity_text, "entity")
        self.nicknames.add_nickname(nickname, nid)
        self.cache.clear()

    def stats(self) -> dict[str, Any]:
        return {
            "graph": self.graph.stats(),
            "timeline": self.timeline.count,
            "wiki": self.wiki.count,
            "cache_hit_rate": round(self.cache.hit_rate, 3),
            "cache_size": self.cache.size,
            "embeddings_cached": self.embeddings.cache_size,
            "merge_history": len(self.dedup.merge_history),
            "nickname_count": len(self.nicknames.get_all_aliases()),
        }
