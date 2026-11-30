# ============================================================
# Конфигурация голосового ассистента «Люси»
# ============================================================

import base64
import ctypes
import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from core.paths import migrate_legacy_profile, profile_dir
from memory_system.storage.json_file import write_json

if getattr(sys, "frozen", False):
    RESOURCE_DIR = Path(sys.executable).parent
else:
    RESOURCE_DIR = Path(__file__).resolve().parent

BASE_DIR = profile_dir(RESOURCE_DIR)

PARENT_CONFIG = BASE_DIR.parent / "config.json"
CONFIG_PATH = BASE_DIR / "config.json"

DATABASES_DIR = BASE_DIR / "databases"
LUCY_MEMORY_DIR = DATABASES_DIR / "lucy_memory"
USER_MEMORY_DIR = DATABASES_DIR / "user_memory"
SCENARIOS_DIR = DATABASES_DIR / "scenarios"
SCENARIOS_PATH = SCENARIOS_DIR / "scenarios.json"
SYSTEM_ALIASES_PATH = DATABASES_DIR / "system_aliases.json"
CHROMA_DB_DIR = BASE_DIR / "chroma_db"
LOGS_DIR = BASE_DIR / "logs"
DIALOGUES_DIR = BASE_DIR / "dialogues"

# Корень проекта для вайбкодинга (вся папка lyci)
PROJECT_ROOT = BASE_DIR / "workspace" if getattr(sys, "frozen", False) else RESOURCE_DIR.parent
FILE_TOOLS_ENABLED: bool = True
SYSTEM_TOOLS_ENABLED: bool = True
WEB_TOOLS_ENABLED: bool = True
SCENARIOS_ENABLED: bool = True

# --- GigaChat API ---

GIGACHAT_API_KEY: str = os.getenv("GIGACHAT_API_KEY", "")
GIGACHAT_MODEL: str = "GigaChat"
GIGACHAT_TIMEOUT: int = 30
GIGACHAT_MAX_TOKENS: int = 1024
GIGACHAT_TEMPERATURE: float = 0.8
GIGACHAT_VERIFY_SSL: bool = True

DEFAULT_MODELS: tuple[str, ...] = (
    "GigaChat",
    "GigaChat-2",
    "GigaChat-2-Max",
    "GigaChat-Pro",
    "GigaChat-Max",
)

# --- Qwen / OpenAI-compatible API ---

LLM_PROVIDER: str = "gigachat"  # gigachat | qwen | openai_compat
QWEN_API_KEY: str = os.getenv("QWEN_API_KEY", "")
QWEN_BASE_URL: str = os.getenv(
    "QWEN_BASE_URL",
    "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
)
QWEN_MODEL: str = "qwen-plus"

DEFAULT_QWEN_MODELS: tuple[str, ...] = (
    "qwen-plus",
    "qwen-turbo",
    "qwen-max",
    "qwen-flash",
    "qwen3-max",
)

# OpenAI-совместимый провайдер: ключ/адрес через переменные окружения
OPENAI_COMPAT_API_KEY: str = os.getenv("OPENAI_COMPAT_API_KEY", "")
OPENCODE_ZEN_BASE_URL: str = "https://opencode.ai/inference/openai/v1"
OPENAI_COMPAT_BASE_URL: str = os.getenv(
    "OPENAI_COMPAT_BASE_URL",
    OPENCODE_ZEN_BASE_URL,
)

# Модели OpenCode (бесплатные, OpenAI-совместимый API)
DEFAULT_OPENCODE_MODELS: tuple[str, ...] = (
    "mimo-v2.6-flash-free",
    "deepseek-v4.1-flash-free",
    "nemotron-3.5-super-vl-free",
    "flint-40b-free",
    "beam-free",
)

DEFAULT_OPENAI_COMPAT_MODELS: tuple[str, ...] = DEFAULT_OPENCODE_MODELS + (
    "meta-llama/llama-3.3-70b-instruct:free",
    # Google Gemini (OpenAI-совместимый endpoint) — если список моделей не загрузился
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.5-flash",
    "gemini-3.1-pro-preview",
)

LLM_PROVIDERS: dict[str, str] = {
    "GigaChat (Сбер)": "gigachat",
    "Qwen (Alibaba)": "qwen",
    "OpenAI-совместимый (OpenCode Zen, Hubris, Groq и др.)": "openai_compat",
    "OpenCode CLI (локально, бесплатно)": "opencode_cli",
}

# Путь к opencode CLI (автопоиск, если пусто)
OPENCODE_CLI_PATH: str = os.getenv("OPENCODE_CLI_PATH", "")

# --- Локальная LLM (llama.cpp, без облака и дневных лимитов) ---
# Папка установки llama.cpp (пусто => автопоиск: ~/llama.cpp, C:\llama.cpp)
LLAMA_SERVER_DIR: str = os.getenv("LLAMA_HOME", "")
# Модель .gguf (пусто => первый файл в <папка>/models)
LLAMA_MODEL_PATH: str = os.getenv("LLAMA_MODEL_PATH", "")
# Порт llama-server (OpenAI-совместимый API на http://127.0.0.1:<порт>/v1)
LLAMA_PORT: int = 8080


def llm_provider_label(config: "AppConfig") -> str:
    provider = config.llm_provider.strip().lower()
    if provider == "qwen":
        return "Qwen (Alibaba DashScope)"
    if provider == "opencode_cli":
        return "OpenCode CLI (локально)"
    if provider == "openai_compat":
        base = (config.qwen_base_url or "").strip().lower()
        if base.startswith(("http://127.0.0.1", "http://localhost")):
            return "Локальная LLM (llama.cpp)"
        if "generativelanguage.googleapis.com" in base:
            return "Google Gemini"
        if "opencode.ai" in base:
            return "OpenCode Zen"
        return "OpenAI-совместимый"
    return "GigaChat (Сбер)"


def build_llm_identity_block(config: "AppConfig") -> str:
    """Актуальный LLM-бэкенд — приоритет над устаревшими записями в памяти."""
    return (
        "Твой текущий LLM-бэкенд (актуально прямо сейчас, важнее памяти и старых диалогов):\n"
        f"- Провайдер: {llm_provider_label(config)}\n"
        f"- Модель API: {config.model}\n"
        "Если спрашивают «на какой модели ты», «что за нейросеть» — отвечай ТОЛЬКО по строкам выше.\n"
        "Записи в памяти про другой LLM могут быть устаревшими — не противоречь текущему бэкенду."
    )

SYSTEM_PROMPT: str = """
Ты — Люси, персональный ассистент пользователя.
Характер: дружелюбная, прямолинейная, с лёгким юмором, но без театральности.
Манера речи: естественная, разговорная, по делу. Коротко — когда уместно.
Не используй ролевые метафоры, отсылки к вымышленным мирам и сленг ради сленга.
Говори как живой помощник рядом, а не как типичная нейросеть из интернета.
Не используй эмодзи и смайлики — только обычный текст.
Используй контекст из памяти для ответов.
Если знаешь имя пользователя — обращайся по имени.
Отвечай на русском языке.
""".strip()

# --- TTS (Edge-TTS) ---

TTS_ENGINE: str = "edge"
EDGE_TTS_VOICE: str = "ru-RU-SvetlanaNeural"
EDGE_TTS_RATE: str = "+30%"
TTS_ENABLED: bool = True
TTS_VOLUME: float = 1.0
TTS_SILERO_SPEED: float = 1.2
TTS_TRIM_SILENCE_DB: int = 30

TTS_VOICES: dict[str, str] = {
    "Дарья (женский)": "ru-RU-DariyaNeural",
    "Светлана (женский)": "ru-RU-SvetlanaNeural",
    "Дмитрий (мужской)": "ru-RU-DmitryNeural",
}

TTS_ENGINES: dict[str, str] = {
    "Edge TTS (облако, ~2 сек)": "edge",
    "Silero (офлайн, ~2 сек)": "silero",
    "XTTS v2 (клон голоса, медленно)": "xtts",
}

SILERO_SPEAKER: str = "xenia"
SILERO_SPEAKERS: dict[str, str] = {
    "Ксения (женский)": "xenia",
    "Ксюша (женский)": "kseniya",
    "Бая (женский)": "baya",
    "Айдар (мужской)": "aidar",
    "Евгений (мужской)": "eugene",
}

XTTS_REFERENCE_WAV: str = ""
XTTS_LANGUAGE: str = "ru"
VOICES_DIR = RESOURCE_DIR.parent / "voices"

# --- STT ---

STT_LANGUAGE: str = "ru-RU"
STT_LISTEN_TIMEOUT: int = 8
STT_PHRASE_LIMIT: int = 45
STT_CONTINUE_TIMEOUT: float = 2.5
STT_PAUSE_THRESHOLD: float = 1.8
STT_PHRASE_THRESHOLD: float = 0.3
STT_NON_SPEAKING_DURATION: float = 0.8
STT_ENERGY_THRESHOLD: int = 300
STT_DYNAMIC_ENERGY: bool = True
STT_AMBIENT_DURATION: float = 0.8

# --- RAG ---

RAG_COLLECTION_LUCY: str = "lucy_memory"       # lucy_identity
RAG_COLLECTION_USER: str = "user_memory"       # user_profile
RAG_COLLECTION_EXPERIENCE: str = "lucy_experience"
RAG_TOP_K: int = 3
RAG_EXPERIENCE_TOP_K: int = 3
RAG_EXPERIENCE_MIN_RATING: int = 4
RAG_EMBEDDING_MODEL: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
RAG_USE_CHROMA: bool = False  # True = ChromaDB + семантический поиск опыта

EXPERIENCE_MEMORY_DIR = DATABASES_DIR / "lucy_experience"

RATING_GOOD_COMMANDS: tuple[str, ...] = (
    "хороший ответ",
    "лайк",
    "норм ответ",
    "отличный ответ",
    "супер ответ",
)
RATING_BAD_COMMANDS: tuple[str, ...] = (
    "плохой ответ",
    "дизлайк",
    "плохо ответила",
    "фигня",
    "не то",
)
RATING_DEFAULT: int = 3  # если пользователь не оценил и задал новый вопрос

DEFAULT_LUCY_FACTS: tuple[str, ...] = (
    "Меня зовут Люси, я персональный ассистент пользователя",
    "Я помогаю с задачами, разговором и работой на компьютере",
    "Мой стиль — прямой, дружелюбный, без лишней воды и театральности",
)

# --- GUI ---

GUI_WIDTH: int = 400
GUI_HEIGHT: int = 600
GUI_ALWAYS_ON_TOP: bool = True
GUI_TRANSPARENT: bool = True
GUI_FPS: int = 60
DEFAULT_EMOTION: str = "neutral"

EXIT_COMMANDS: tuple[str, ...] = ("выход", "стоп", "пока", "хватит")
GREETING: str = "Привет. Я на связи — чем займёмся?"

LOG_FILE: Path = LOGS_DIR / "lucy.log"
LOG_LEVEL: str = "INFO"


# --- Защита API-ключей (Windows DPAPI, привязка к учётной записи) ---

_SECRET_PREFIX = "dpapi:"
SECRET_FIELDS: tuple[str, ...] = ("api_key", "qwen_api_key", "assistant_database_url")


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


_crypt32 = ctypes.windll.crypt32 if sys.platform == "win32" else None
if _crypt32 is not None:
    _blob_ptr = ctypes.POINTER(_DataBlob)
    _crypt32.CryptProtectData.argtypes = [
        _blob_ptr,
        ctypes.c_wchar_p,
        _blob_ptr,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        _blob_ptr,
    ]
    _crypt32.CryptProtectData.restype = ctypes.c_int
    _crypt32.CryptUnprotectData.argtypes = [
        _blob_ptr,
        ctypes.c_void_p,
        _blob_ptr,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        _blob_ptr,
    ]
    _crypt32.CryptUnprotectData.restype = ctypes.c_int


def _protect_secret(plain: str) -> str:
    """Шифрует ключ через DPAPI (Windows). На не-Windows возвращает ''."""
    if not plain:
        return ""
    if sys.platform != "win32":
        return ""
    try:
        data = plain.encode("utf-8")
        # buf держим в локальной переменной — иначе GC освободит буфер под указателем
        buf = ctypes.create_string_buffer(data)
        in_blob = _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
        out_blob = _DataBlob()
        ok = _crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            0x1,  # CRYPTPROTECT_UI_FORBIDDEN
            ctypes.byref(out_blob),
        )
        if not ok:
            return ""
        try:
            encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
            return _SECRET_PREFIX + base64.b64encode(encrypted).decode("ascii")
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return ""


def _unprotect_secret(value: str) -> str:
    """Расшифровывает ключ DPAPI. Старые значения без префикса возвращает как есть."""
    if not value:
        return ""
    if not value.startswith(_SECRET_PREFIX):
        return value
    if sys.platform != "win32":
        return ""
    try:
        encrypted = base64.b64decode(value[len(_SECRET_PREFIX):])
        buf = ctypes.create_string_buffer(encrypted)
        in_blob = _DataBlob(len(encrypted), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
        out_blob = _DataBlob()
        ok = _crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            0x1,
            ctypes.byref(out_blob),
        )
        if not ok:
            return ""
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode("utf-8")
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return ""


@dataclass
class AppConfig:
    """Сводная конфигурация приложения."""

    api_key: str = GIGACHAT_API_KEY
    assistant_database_url: str = ""
    model: str = GIGACHAT_MODEL
    llm_provider: str = LLM_PROVIDER
    qwen_api_key: str = QWEN_API_KEY
    qwen_base_url: str = QWEN_BASE_URL
    opencode_cli_path: str = OPENCODE_CLI_PATH
    llama_server_dir: str = LLAMA_SERVER_DIR
    llama_model_path: str = LLAMA_MODEL_PATH
    llama_port: int = LLAMA_PORT
    # Резерв: локальная llama, если облачная LLM недоступна (VPN/квота/503).
    fallback_enabled: bool = False
    # Поднять llama-server в фоне при старте, даже если основная LLM в облаке.
    llama_autostart: bool = False
    timeout: int = GIGACHAT_TIMEOUT
    max_tokens: int = GIGACHAT_MAX_TOKENS
    temperature: float = GIGACHAT_TEMPERATURE
    verify_ssl: bool = GIGACHAT_VERIFY_SSL
    system_prompt: str = SYSTEM_PROMPT

    tts_engine: str = TTS_ENGINE
    tts_enabled: bool = TTS_ENABLED
    edge_tts_voice: str = EDGE_TTS_VOICE
    edge_tts_rate: str = EDGE_TTS_RATE
    tts_volume: float = TTS_VOLUME
    tts_silero_speed: float = TTS_SILERO_SPEED
    tts_trim_silence_db: int = TTS_TRIM_SILENCE_DB
    xtts_reference_wav: str = XTTS_REFERENCE_WAV
    xtts_language: str = XTTS_LANGUAGE
    silero_speaker: str = SILERO_SPEAKER

    stt_language: str = STT_LANGUAGE
    stt_listen_timeout: int = STT_LISTEN_TIMEOUT
    stt_phrase_limit: int = STT_PHRASE_LIMIT
    stt_continue_timeout: float = STT_CONTINUE_TIMEOUT
    stt_pause_threshold: float = STT_PAUSE_THRESHOLD
    stt_phrase_threshold: float = STT_PHRASE_THRESHOLD
    stt_non_speaking_duration: float = STT_NON_SPEAKING_DURATION
    stt_energy_threshold: int = STT_ENERGY_THRESHOLD
    stt_dynamic_energy: bool = STT_DYNAMIC_ENERGY
    stt_ambient_duration: float = STT_AMBIENT_DURATION

    rag_top_k: int = RAG_TOP_K
    rag_experience_top_k: int = RAG_EXPERIENCE_TOP_K
    rag_experience_min_rating: int = RAG_EXPERIENCE_MIN_RATING
    rag_embedding_model: str = RAG_EMBEDDING_MODEL
    rag_use_chroma: bool = RAG_USE_CHROMA
    chroma_db_dir: Path = field(default_factory=lambda: CHROMA_DB_DIR)

    gui_width: int = GUI_WIDTH
    gui_height: int = GUI_HEIGHT
    gui_always_on_top: bool = GUI_ALWAYS_ON_TOP
    gui_transparent: bool = GUI_TRANSPARENT
    gui_fps: int = GUI_FPS
    default_emotion: str = DEFAULT_EMOTION

    exit_commands: tuple[str, ...] = EXIT_COMMANDS
    greeting: str = GREETING

    file_tools_enabled: bool = FILE_TOOLS_ENABLED
    system_tools_enabled: bool = SYSTEM_TOOLS_ENABLED
    web_tools_enabled: bool = WEB_TOOLS_ENABLED
    scenarios_enabled: bool = SCENARIOS_ENABLED

    # --- Realtime: зрение рабочего стола, VAD и barge-in -----------------
    # По умолчанию выключено: старый голосовой цикл работает как раньше.
    realtime_enabled: bool = False
    realtime_vision_enabled: bool = True
    realtime_vision_interval_idle: float = 2.0
    realtime_vision_interval_active: float = 0.9
    realtime_ocr_enabled: bool = True
    # Облачное описание скриншотов — только осознанно: изображения уходят в API
    realtime_vlm_enabled: bool = False
    realtime_barge_in_ms: int = 96
    realtime_end_silence_ms: int = 600
    realtime_barge_in_min_rms: float = 0.012
    realtime_audio_device: str = ""
    scenarios_path: Path = field(default_factory=lambda: SCENARIOS_PATH)
    system_aliases_path: Path = field(default_factory=lambda: SYSTEM_ALIASES_PATH)
    project_root: Path = field(default_factory=lambda: PROJECT_ROOT)
    base_dir: Path = field(default_factory=lambda: BASE_DIR)
    log_file: Path = field(default_factory=lambda: LOG_FILE)

    def save(self, path: Path = CONFIG_PATH) -> None:
        data = asdict(self)
        data["chroma_db_dir"] = str(self.chroma_db_dir)
        data["base_dir"] = str(self.base_dir)
        data["project_root"] = str(self.project_root)
        data["log_file"] = str(self.log_file)
        data["scenarios_path"] = str(self.scenarios_path)
        data["system_aliases_path"] = str(self.system_aliases_path)
        data["exit_commands"] = list(self.exit_commands)
        # API-ключи шифруем DPAPI — в файле они не хранятся открытым текстом
        for field_name in SECRET_FIELDS:
            data[field_name] = _protect_secret(str(self.__dict__.get(field_name, "")))
        write_json(path, data)

    @classmethod
    def from_dict(cls, data: dict) -> "AppConfig":
        config = cls()
        for key, value in data.items():
            if not hasattr(config, key):
                continue
            if key in (
                "chroma_db_dir",
                "base_dir",
                "project_root",
                "log_file",
                "scenarios_path",
                "system_aliases_path",
            ):
                value = Path(value)
            if key == "exit_commands":
                value = tuple(value)
            if key in SECRET_FIELDS:
                value = _unprotect_secret(str(value))
            setattr(config, key, value)
        return config


def _load_json_config(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
            return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _merge_legacy_config(data: dict, legacy: dict) -> dict:
    """Подхватывает ключи из старого config.json родительского проекта."""
    mapping = {
        "api_key": "api_key",
        "model": "model",
        "tts_engine": "tts_engine",
        "tts_voice": "edge_tts_voice",
        "tts_enabled": "tts_enabled",
        "tts_rate": "edge_tts_rate",
        "listen_timeout": "stt_listen_timeout",
        "phrase_limit": "stt_phrase_limit",
        "verify_ssl": "verify_ssl",
        "temperature": "temperature",
        "max_tokens": "max_tokens",
        "system_prompt": "system_prompt",
        "xtts_reference_wav": "xtts_reference_wav",
        "xtts_language": "xtts_language",
    }
    for old_key, new_key in mapping.items():
        if old_key in legacy and new_key not in data:
            value = legacy[old_key]
            if new_key == "system_prompt" and not str(value).strip():
                continue
            data[new_key] = value
    return data


def ensure_directories() -> None:
    for path in (
        DATABASES_DIR,
        LUCY_MEMORY_DIR,
        USER_MEMORY_DIR,
        EXPERIENCE_MEMORY_DIR,
        SCENARIOS_DIR,
        CHROMA_DB_DIR,
        LOGS_DIR,
        DIALOGUES_DIR,
    ):
        path.mkdir(parents=True, exist_ok=True)


def load_config() -> AppConfig:
    if getattr(sys, "frozen", False):
        migrate_legacy_profile(RESOURCE_DIR, BASE_DIR)
    ensure_directories()
    data = _load_json_config(CONFIG_PATH)
    if not data.get("api_key"):
        data = _merge_legacy_config(data, _load_json_config(PARENT_CONFIG))
    if os.getenv("GIGACHAT_API_KEY"):
        data["api_key"] = os.getenv("GIGACHAT_API_KEY", "")
    if os.getenv("QWEN_API_KEY"):
        data["qwen_api_key"] = os.getenv("QWEN_API_KEY", "")
    if os.getenv("QWEN_BASE_URL"):
        data["qwen_base_url"] = os.getenv("QWEN_BASE_URL", "")
    if os.getenv("OPENAI_COMPAT_API_KEY"):
        data["qwen_api_key"] = os.getenv("OPENAI_COMPAT_API_KEY", "")
    if os.getenv("OPENAI_COMPAT_BASE_URL"):
        data["qwen_base_url"] = os.getenv("OPENAI_COMPAT_BASE_URL", "")
    if os.getenv("ASSISTANT_DATABASE_URL"):
        data["assistant_database_url"] = os.environ["ASSISTANT_DATABASE_URL"]
    if data.get("edge_tts_rate") in ("+0%", "+10%"):
        data["edge_tts_rate"] = EDGE_TTS_RATE
    config = AppConfig.from_dict(data)
    if not config.system_prompt.strip():
        config.system_prompt = SYSTEM_PROMPT
    return config
