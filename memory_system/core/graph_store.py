from __future__ import annotations
from ..storage.json_file import write_json

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import networkx as nx
import numpy as np

from .embedding_manager import EmbeddingManager, cosine_similarity

logger = logging.getLogger("memory_system.graph")

DEFAULT_EDGE_WEIGHT = 1.0


class KnowledgeGraph:
    """Граф знаний на NetworkX с интегрированными эмбеддингами узлов."""

    def __init__(self, embedding_manager: EmbeddingManager, persist_path: Path | str | None = None):
        self._graph = nx.DiGraph()
        self._emb = embedding_manager
        self._persist_path = Path(persist_path) if persist_path else None
        if self._persist_path and self._persist_path.exists():
            self._load()

    # ------------------------------------------------------------------
    # Узлы
    # ------------------------------------------------------------------

    def add_node(
        self,
        node_id: str,
        text: str,
        node_type: str = "entity",
        **extra: Any,
    ) -> str:
        now = datetime.now(timezone.utc).isoformat()
        if self._graph.has_node(node_id):
            self._graph.nodes[node_id]["frequency"] = (
                self._graph.nodes[node_id].get("frequency", 0) + 1
            )
            self._graph.nodes[node_id]["last_used"] = now
            if text:
                self._graph.nodes[node_id]["text"] = text
            self._update_embedding(node_id, text)
        else:
            emb = self._emb.get_embedding(text)
            self._graph.add_node(
                node_id,
                text=text,
                node_type=node_type,
                frequency=1,
                last_used=now,
                created_at=now,
                cooldown_until=None,
                embedding=emb.tolist(),
                **extra,
            )
        self._save()
        return node_id

    def get_or_create_node(self, text: str, node_type: str = "entity", **extra: Any) -> str:
        existing = self.find_node_by_text(text)
        if existing:
            self.add_node(existing, text, node_type, **extra)
            return existing
        node_id = f"n_{uuid.uuid4().hex[:12]}"
        self.add_node(node_id, text, node_type, **extra)
        return node_id

    def find_node_by_text(self, text: str) -> str | None:
        text_lower = text.lower().strip()
        for nid, data in self._graph.nodes(data=True):
            node_text = str(data.get("text", "")).lower().strip()
            if node_text == text_lower or text_lower in node_text or node_text in text_lower:
                return nid
        return None

    def get_node(self, node_id: str) -> dict[str, Any] | None:
        if self._graph.has_node(node_id):
            return dict(self._graph.nodes[node_id])
        return None

    def get_all_nodes(self) -> dict[str, dict[str, Any]]:
        return {nid: dict(attrs) for nid, attrs in self._graph.nodes(data=True)}

    def _update_embedding(self, node_id: str, text: str) -> None:
        emb = self._emb.get_embedding(text)
        self._graph.nodes[node_id]["embedding"] = emb.tolist()

    # ------------------------------------------------------------------
    # Рёбра
    # ------------------------------------------------------------------

    def add_edge(
        self,
        from_id: str,
        to_id: str,
        relation: str = "related_to",
        weight: float = DEFAULT_EDGE_WEIGHT,
    ) -> None:
        if not self._graph.has_node(from_id) or not self._graph.has_node(to_id):
            return
        if self._graph.has_edge(from_id, to_id):
            self._graph[from_id][to_id]["weight"] = (
                self._graph[from_id][to_id].get("weight", DEFAULT_EDGE_WEIGHT) + weight
            )
        else:
            self._graph.add_edge(from_id, to_id, relation=relation, weight=weight)
        self._save()

    def get_neighbors(self, node_id: str, depth: int = 1) -> dict[str, dict[str, Any]]:
        if not self._graph.has_node(node_id):
            return {}
        visited: dict[str, dict[str, Any]] = {}
        frontier = [node_id]
        for _ in range(depth):
            next_frontier: list[str] = []
            for current in frontier:
                for neighbor in self._graph.successors(current):
                    if neighbor not in visited and neighbor != node_id:
                        visited[neighbor] = dict(self._graph.nodes[neighbor])
                        next_frontier.append(neighbor)
                for neighbor in self._graph.predecessors(current):
                    if neighbor not in visited and neighbor != node_id:
                        visited[neighbor] = dict(self._graph.nodes[neighbor])
                        next_frontier.append(neighbor)
            frontier = next_frontier
        return visited

    def get_subgraph(self, node_ids: list[str], depth: int = 1) -> nx.DiGraph:
        nodes_to_include: set[str] = set()
        for nid in node_ids:
            if self._graph.has_node(nid):
                nodes_to_include.add(nid)
                neighbors = self.get_neighbors(nid, depth=depth)
                nodes_to_include.update(neighbors.keys())
        if not nodes_to_include:
            return nx.DiGraph()
        return nx.subgraph(self._graph, nodes_to_include).copy()

    # ------------------------------------------------------------------
    # Семантический поиск по эмбеддингам
    # ------------------------------------------------------------------

    def semantic_search(self, query: str, top_k: int = 5) -> list[tuple[str, float, dict[str, Any]]]:
        query_emb = self._emb.get_embedding(query)
        results: list[tuple[str, float, dict[str, Any]]] = []
        for nid, data in self._graph.nodes(data=True):
            node_emb_list = data.get("embedding")
            if not node_emb_list:
                continue
            node_emb = np.array(node_emb_list, dtype=np.float32)
            sim = cosine_similarity(query_emb, node_emb)
            results.append((nid, sim, dict(data)))
        results.sort(key=lambda x: x[1], reverse=True)
        return results[:top_k]

    def keyword_search(self, query: str, top_k: int = 10) -> list[tuple[str, dict[str, Any]]]:
        query_words = set(query.lower().split())
        scored: list[tuple[float, str, dict[str, Any]]] = []
        for nid, data in self._graph.nodes(data=True):
            node_words = set(str(data.get("text", "")).lower().split())
            overlap = len(query_words & node_words)
            if overlap > 0:
                scored.append((overlap, nid, dict(data)))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [(nid, data) for _, nid, data in scored[:top_k]]

    # ------------------------------------------------------------------
    # Кулдаун и decay
    # ------------------------------------------------------------------

    def set_cooldown(self, node_id: str, until: datetime) -> None:
        if self._graph.has_node(node_id):
            self._graph.nodes[node_id]["cooldown_until"] = until.isoformat()
            self._save()

    def is_on_cooldown(self, node_id: str) -> bool:
        data = self._graph.nodes.get(node_id)
        if not data:
            return False
        cd = data.get("cooldown_until")
        if not cd:
            return False
        try:
            return datetime.now(timezone.utc) < datetime.fromisoformat(cd)
        except (ValueError, TypeError):
            return False

    def apply_decay(self, decay_factor: float = 0.99, min_freq: float = 0.1) -> None:
        for _, data in self._graph.nodes(data=True):
            cur = data.get("frequency", 1.0)
            if isinstance(cur, (int, float)):
                data["frequency"] = max(min_freq, cur * decay_factor)
        self._save()

    def mark_used(self, node_id: str) -> None:
        if not self._graph.has_node(node_id):
            return
        data = self._graph.nodes[node_id]
        data["frequency"] = data.get("frequency", 1.0) + 1
        data["last_used"] = datetime.now(timezone.utc).isoformat()
        self._save()

    # ------------------------------------------------------------------
    # Слияние узлов (для deduplication)
    # ------------------------------------------------------------------

    def merge_nodes(self, keep_id: str, remove_id: str) -> None:
        if not self._graph.has_node(keep_id) or not self._graph.has_node(remove_id):
            return
        keep_data = self._graph.nodes[keep_id]
        remove_data = self._graph.nodes[remove_id]
        keep_data["frequency"] = keep_data.get("frequency", 1) + remove_data.get("frequency", 1)
        for _, _, edge_data in list(self._graph.in_edges(remove_id, data=True)):
            if not self._graph.has_edge(_, keep_id):
                self._graph.add_edge(_, keep_id, **edge_data)
        for _, _, edge_data in list(self._graph.out_edges(remove_id, data=True)):
            if not self._graph.has_edge(keep_id, _):
                self._graph.add_edge(keep_id, _, **edge_data)
        self._graph.remove_node(remove_id)
        self._save()

    def remove_node(self, node_id: str) -> None:
        if self._graph.has_node(node_id):
            self._graph.remove_node(node_id)
            self._save()

    # ------------------------------------------------------------------
    # Статистика
    # ------------------------------------------------------------------

    @property
    def node_count(self) -> int:
        return self._graph.number_of_nodes()

    @property
    def edge_count(self) -> int:
        return self._graph.number_of_edges()

    def stats(self) -> dict[str, Any]:
        return {
            "nodes": self.node_count,
            "edges": self.edge_count,
            "types": self._count_types(),
        }

    def _count_types(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for _, d in self._graph.nodes(data=True):
            t = str(d.get("node_type", "unknown"))
            counts[t] = counts.get(t, 0) + 1
        return counts

    # ------------------------------------------------------------------
    # Сериализация
    # ------------------------------------------------------------------

    def save(self) -> None:
        self._save()

    def _save(self) -> None:
        if not self._persist_path:
            return
        self._persist_path.parent.mkdir(parents=True, exist_ok=True)
        data = nx.node_link_data(self._graph)
        write_json(self._persist_path, data)

    def _load(self) -> None:
        if not self._persist_path or not self._persist_path.exists():
            return
        try:
            with open(self._persist_path, encoding="utf-8") as f:
                data = json.load(f)
            self._graph = nx.node_link_graph(data, directed=True)
            logger.info("Граф загружен: %d узлов, %d рёбер", self.node_count, self.edge_count)
        except (json.JSONDecodeError, OSError, nx.NetworkXError) as e:
            logger.warning("Ошибка загрузки графа: %s", e)
            self._graph = nx.DiGraph()

    def clear(self) -> None:
        self._graph.clear()
        self._save()
