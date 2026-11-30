"""Execution identity shared by host threads, OODA and approval continuations."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from uuid import uuid4


@dataclass(frozen=True)
class ActionTrace:
    correlation_id: str
    action_id: str | None = None
    request_id: str | None = None
    is_proactive: bool = False

    def payload(self) -> dict:
        return {key: value for key, value in vars(self).items() if value is not None}


_trace: ContextVar[ActionTrace | None] = ContextVar("action_trace", default=None)


def current_trace() -> ActionTrace | None:
    return _trace.get()


@contextmanager
def trace_scope(trace: ActionTrace | None = None, *, action: bool = False):
    trace = trace or current_trace() or ActionTrace(str(uuid4()))
    if action and trace.action_id is None:
        trace = replace(trace, action_id=str(uuid4()))
    token = _trace.set(trace)
    try:
        yield trace
    finally:
        _trace.reset(token)


class ActionUncertain(RuntimeError):
    """A side effect may have happened. No fallback or automatic replay."""
