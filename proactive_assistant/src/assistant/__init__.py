"""Автономный ИИ-ассистент: OODA-оркестрация, память на PostgreSQL+pgvector."""
from .app import Assistant, create_assistant
from .config import AppConfig, load_config

__all__ = ["Assistant", "create_assistant", "AppConfig", "load_config"]
