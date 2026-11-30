from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import os
import sys


def _memory_dir() -> Path:
    override = os.getenv("LYCI_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve() / "memory_system"
    if getattr(sys, "frozen", False):
        local = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData/Local")
        return local / "Lyci/profile/memory_system"
    return Path(__file__).parent


@dataclass
class MemoryConfig:
    base_dir: Path = field(default_factory=_memory_dir)

    # --- Embedding ---
    embedding_model: str = "all-MiniLM-L6-v2"
    embedding_device: str = "cpu"
    embedding_dim: int = 384

    # --- Graph ---
    graph_persist_file: str = "graph.json"
    wiki_persist_file: str = "wiki.json"
    timeline_persist_file: str = "timeline.jsonl"
    cache_persist_file: str = "cache.json"

    # --- Anti-looping ---
    cooldown_window: int = 3
    cooldown_penalty: float = 0.1
    decay_factor: float = 0.99
    min_frequency: float = 0.1
    diversity_noise: float = 0.1

    # --- Builder ---
    max_context_nodes: int = 12
    semantic_top_k: int = 3
    search_top_k: int = 10
    depth: int = 1

    # --- Deduplication ---
    dedup_threshold: float = 0.85

    # --- Cache ---
    cache_max_size: int = 128
    cache_ttl_seconds: int = 600

    # --- Wiki ---
    wiki_confidence_threshold: float = 0.9

    @property
    def graph_path(self) -> Path:
        return self.base_dir / "data" / self.graph_persist_file

    @property
    def wiki_path(self) -> Path:
        return self.base_dir / "data" / self.wiki_persist_file

    @property
    def timeline_path(self) -> Path:
        return self.base_dir / "data" / self.timeline_persist_file

    @property
    def cache_path(self) -> Path:
        return self.base_dir / "data" / self.cache_persist_file


DEFAULT_CONFIG = MemoryConfig()
