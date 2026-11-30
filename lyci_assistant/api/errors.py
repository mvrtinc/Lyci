"""Безопасный контракт технических ошибок HTTP и WebSocket."""
import logging
import traceback
import uuid

from fastapi import HTTPException

from core.security import redact

logger = logging.getLogger("lucy.api.errors")
PUBLIC_ERROR = "Не удалось выполнить операцию. Подробности сохранены в журнале."


class BackendNotReady(HTTPException):
    """Ожидаемое состояние запуска; не является внутренней ошибкой API."""

    def __init__(self) -> None:
        super().__init__(503, "Память пока недоступна. Дождитесь запуска движка.",
                         headers={"Retry-After": "2"})


def report_error(error: Exception, code: str = "internal_error") -> dict[str, str]:
    error_id = uuid.uuid4().hex
    details = "".join(traceback.format_exception(error))
    logger.error("code=%s error_id=%s\n%s", code, error_id, redact(details))
    return {"detail": PUBLIC_ERROR, "code": code, "error_id": error_id}
