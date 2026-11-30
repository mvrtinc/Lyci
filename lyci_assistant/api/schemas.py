"""Pydantic-схемы запросов API. Ответы описаны обычными dict.

Схемы отражают только то, что реально умеет существующий backend:
никаких «настроек на будущее», которые ни на что не влияют.
"""
from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


# --- Чат -------------------------------------------------------------------

class TurnRequest(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    request_id: UUID | None = None


class RatingRequest(BaseModel):
    rating: int = Field(ge=1, le=5)


class ListenRequest(BaseModel):
    request_id: UUID | None = None


class VoiceTestRequest(BaseModel):
    text: str = Field(default="Привет! Это тест голоса Lyci.", max_length=500)


# --- Модель ----------------------------------------------------------------

class ModelSettings(BaseModel):
    llm_provider: str | None = None
    model: str | None = None
    qwen_base_url: str | None = None
    qwen_api_key: str | None = None
    opencode_cli_path: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=64, le=32768)
    timeout: int | None = Field(default=None, ge=5, le=300)
    verify_ssl: bool | None = None
    fallback_enabled: bool | None = None
    llama_autostart: bool | None = None
    llama_server_dir: str | None = None
    llama_model_path: str | None = None
    llama_port: int | None = Field(default=None, ge=1, le=65535)
    system_prompt: str | None = None


# --- Голос -----------------------------------------------------------------

class VoiceSettings(BaseModel):
    tts_engine: str | None = None
    tts_enabled: bool | None = None
    edge_tts_voice: str | None = None
    edge_tts_rate: str | None = None
    tts_volume: float | None = Field(default=None, ge=0.0, le=1.5)
    tts_silero_speed: float | None = Field(default=None, ge=0.5, le=2.0)
    silero_speaker: str | None = None
    xtts_reference_wav: str | None = None
    stt_language: str | None = None
    stt_listen_timeout: int | None = Field(default=None, ge=2, le=60)
    stt_phrase_limit: int | None = Field(default=None, ge=5, le=120)


# --- Веб-поиск -------------------------------------------------------------

class SearchSettings(BaseModel):
    web_tools_enabled: bool | None = None


class SearchQuery(BaseModel):
    query: str = Field(min_length=1, max_length=300)
    max_results: int = Field(default=5, ge=1, le=8)


# --- Общие / приватность ---------------------------------------------------

class GeneralSettings(BaseModel):
    file_tools_enabled: bool | None = None
    system_tools_enabled: bool | None = None
    scenarios_enabled: bool | None = None
    realtime_enabled: bool | None = None
    realtime_vision_enabled: bool | None = None
    realtime_ocr_enabled: bool | None = None
    realtime_vlm_enabled: bool | None = None
    realtime_audio_device: str | None = None


# --- Автоматизация ---------------------------------------------------------

class AutonomySettings(BaseModel):
    level: int = Field(ge=0, le=4)
    daily_budget: int = Field(ge=0, le=50)


class HitlDecision(BaseModel):
    approved: bool


# --- Память ----------------------------------------------------------------

MemoryScope = Literal["user", "lucy"]


class FactCreate(BaseModel):
    fact: str = Field(min_length=1, max_length=2000)
    subject: str = Field(default="user", max_length=80)
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)


class FactUpdate(BaseModel):
    fact: str | None = Field(default=None, min_length=1, max_length=2000)
    subject: str | None = Field(default=None, max_length=80)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class LegacyFactCreate(BaseModel):
    scope: MemoryScope
    fact: str = Field(min_length=1, max_length=2000)


class LegacyFactUpdate(BaseModel):
    fact: str = Field(min_length=1, max_length=2000)


# --- Сценарии (skills) -----------------------------------------------------

class ScenarioActionPayload(BaseModel):
    type: str
    url: str | None = None
    app: str | None = None
    path: str | None = None
    text: str | None = None
    say: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)

    model_config = {"extra": "allow"}


class ScenarioPayload(BaseModel):
    id: str | None = None
    name: str
    enabled: bool = True
    triggers: list[str] = Field(default_factory=list)
    memory: str = ""
    actions: list[dict[str, Any]] = Field(default_factory=list)
