"""Адаптер общей политики безопасности proactive для backend Lyci."""
from pathlib import Path
import sys

# Тот же путь пакета, который используется ProactiveBridge при запуске.
_PA_SRC = Path(__file__).resolve().parents[2] / "proactive_assistant" / "src"
if str(_PA_SRC) not in sys.path:
    sys.path.insert(0, str(_PA_SRC))

from assistant.security import redact, register_secret  # noqa: E402, F401
from assistant.logging_setup import RedactingFormatter  # noqa: E402, F401
from assistant.approvals import ActionSnapshot, ApprovalManager  # noqa: E402, F401
from assistant.action_trace import ActionTrace, ActionUncertain, trace_scope  # noqa: E402, F401
