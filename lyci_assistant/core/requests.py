"""Shared request ownership and cooperative cancellation across threads/loops.

A cancellation is terminal only after the worker has actually returned. Blocking
SDK calls and already running OS operations are allowed to drain; new work is
stopped at explicit checkpoints.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
import logging
import sqlite3
import threading
import time
from typing import Callable, Iterator
from uuid import uuid4

from core.request_journal import RequestJournal
from core.security import ActionTrace, ActionUncertain, trace_scope

logger = logging.getLogger("lucy.requests")


class RequestBusy(Exception):
    pass


class RequestAlreadySeen(Exception):
    pass


class RequestCancelled(Exception):
    pass


@dataclass
class Request:
    request_id: str
    turn_id: int
    source: str
    state: str = "running"
    started: float = field(default_factory=time.monotonic)
    duration_ms: int | None = None
    cancel_reason: str | None = None
    cancelled: threading.Event = field(default_factory=threading.Event, repr=False)
    _hooks: list[Callable[[], None]] = field(default_factory=list, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _futures: list = field(default_factory=list, repr=False)
    _cancel: Callable | None = field(default=None, repr=False)
    journal: RequestJournal | None = field(default=None, repr=False)

    def check(self) -> None:
        if self.cancelled.is_set():
            raise RequestCancelled()

    def cancel(self, reason: str = "user") -> None:
        if self._cancel is not None:
            self._cancel(reason)

    def track(self, future) -> None:
        with self._lock:
            self._futures.append(future)

    def drain(self) -> None:
        with self._lock:
            futures = list(self._futures)
        for future in futures:
            try:
                future.result()
            except Exception:
                # Background jobs report their own failures; their completion
                # still belongs to this request's lifetime.
                pass

    def payload(self) -> dict:
        return {"request_id": self.request_id, "correlation_id": self.request_id,
                "turn_id": self.turn_id, "source": self.source, "state": self.state,
                "duration_ms": self.duration_ms, "cancel_reason": self.cancel_reason}

    @contextmanager
    def on_cancel(self, callback: Callable[[], None]) -> Iterator[None]:
        with self._lock:
            already_cancelled = self.cancelled.is_set()
            if not already_cancelled:
                self._hooks.append(callback)
        if already_cancelled:
            callback()
        try:
            yield
        finally:
            with self._lock:
                if callback in self._hooks:
                    self._hooks.remove(callback)


_current: ContextVar[Request | None] = ContextVar("lyci_request", default=None)


def current_request() -> Request | None:
    return _current.get()


def check_cancelled() -> None:
    request = current_request()
    if request is not None:
        request.check()


_action_scope: ContextVar[dict | None] = ContextVar('local_action_scope', default=None)


@contextmanager
def action_context(action: str, *, journal=None):
    """One durable action scope, including nested desktop tool wrappers."""
    request = current_request()
    check_cancelled()
    nested = _action_scope.get()
    if nested is not None:
        yield nested
        return
    journal = request.journal if request is not None else journal

    def persist(function, *args):
        try:
            return function(*args)
        except Exception:
            if request is not None:
                request.cancelled.set()
                request.cancel_reason = 'journal_error'
                raise RequestCancelled() from None
            raise ActionUncertain('Не удалось сохранить состояние действия') from None

    with trace_scope(action=True) as trace:
        identifier = persist(journal.start_action, trace.correlation_id, action, trace.action_id) if journal is not None else None
        outcome = {'state': 'completed'}
        token = _action_scope.set(outcome)
        try:
            yield outcome
        except BaseException:
            if journal is not None:
                persist(journal.finish_action, trace.correlation_id, identifier, 'unknown')
                if request is not None:
                    request.cancelled.set()
                    request.cancel_reason = request.cancel_reason or 'action_unknown'
            raise
        else:
            if journal is not None:
                persist(journal.finish_action, trace.correlation_id, identifier, outcome['state'])
        finally:
            _action_scope.reset(token)


def recorded_action(action: str):
    """Wrap synchronous desktop/file operations without persisting arguments."""
    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            with action_context(action) as outcome:
                result = function(*args, **kwargs)
                if isinstance(result, dict) and result.get('ok') is False:
                    outcome['state'] = 'failed'
                return result
        return wrapped
    return decorate


@contextmanager
def request_context(request: Request) -> Iterator[None]:
    token = _current.set(request)
    try:
        with trace_scope(ActionTrace(request.request_id, request_id=request.request_id)):
            yield
    finally:
        _current.reset(token)


class RequestRuntime:
    def __init__(self, gate: threading.Lock | None = None, *, journal: RequestJournal | None = None) -> None:
        self._gate = gate if gate is not None else threading.Lock()
        self._lock = threading.Lock()
        self._active: Request | None = None
        self._history: OrderedDict[str, Request] = OrderedDict()
        self.journal = journal
        self._counter = journal.counter() if journal is not None else 0
        self.observer: Callable[[str, dict], None] | None = None

    def _emit(self, kind: str, request: Request, **extra) -> None:
        if self.observer is not None:
            try:
                self.observer(kind, {**request.payload(), **extra})
            except Exception:
                logger.warning("Не удалось опубликовать состояние запроса")

    def begin(self, *, request_id: str | None = None, source: str = "chat") -> Request:
        if not self._gate.acquire(blocking=False):
            raise RequestBusy()
        try:
            with self._lock:
                identifier = request_id or str(uuid4())
                if identifier in self._history or (self.journal is not None and self.journal.snapshot(identifier) is not None):
                    raise RequestAlreadySeen()
                self._counter += 1
                request = Request(identifier, self._counter, source)
                request.journal = self.journal
                request._cancel = lambda reason="user": self.cancel(identifier, reason=reason)
                if self.journal is not None:
                    try:
                        self.journal.record('turn.started', request.payload(), insert=True)
                    except sqlite3.IntegrityError:
                        raise RequestAlreadySeen() from None
                self._active = request
                self._history[identifier] = request
                while len(self._history) > 100:
                    self._history.popitem(last=False)
                self._emit("turn.started", request)
                return request
        except BaseException:
            self._gate.release()
            raise

    def snapshot(self, request_id: str | None = None) -> dict | None:
        with self._lock:
            request = self._history.get(request_id) if request_id else self._active
            if request is not None:
                return request.payload()
            if request_id and self.journal is not None:
                return self.journal.snapshot(request_id)
            return None

    def owns(self, request: Request | None) -> bool:
        with self._lock:
            return request is not None and self._active is request

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """Protect short maintenance operations without creating a chat turn."""
        if not self._gate.acquire(blocking=False):
            raise RequestBusy()
        try:
            yield
        finally:
            self._gate.release()

    def cancel(self, request_id: str, *, remember_unknown: bool = False, reason: str = "user") -> dict | None:
        hooks: list[Callable[[], None]] = []
        journal_error = None
        with self._lock:
            request = self._history.get(request_id)
            if request is None:
                if self.journal is not None:
                    previous = self.journal.snapshot(request_id)
                    if previous is not None:
                        return previous
                if not remember_unknown:
                    return None
                # Stop may reach the server before its original POST. Remember
                # that intent so a delayed request cannot start afterwards.
                request = Request(request_id, 0, "chat", state="cancelled", duration_ms=0, cancel_reason=reason)
                request.cancelled.set()
                if self.journal is not None:
                    self.journal.record('turn.cancelled', request.payload(), insert=True)
                self._history[request_id] = request
                while len(self._history) > 100:
                    oldest = next(iter(self._history))
                    if self._history[oldest] is self._active:
                        self._history.move_to_end(oldest)
                    else:
                        self._history.popitem(last=False)
                self._emit("turn.cancelled", request, reply="")
                return request.payload()
            if self._active is request and request.state == "running":
                with request._lock:
                    request.cancelled.set()
                    hooks = list(request._hooks)
                request.state = "cancelling"
                request.cancel_reason = reason
                if self.journal is not None:
                    try:
                        self.journal.record('turn.cancelling', request.payload())
                    except Exception as error:
                        journal_error = error
                self._emit("turn.cancelling", request)
            # Complete stop hooks before allowing a new request to acquire TTS.
            for callback in hooks:
                try:
                    callback()
                except Exception:
                    logger.warning("Не удалось вызвать обработчик отмены запроса")
            if journal_error is not None:
                raise journal_error
            return request.payload()

    def finish(self, request: Request, state: str, *, reply: str = "") -> dict:
        with self._lock:
            if self._active is not request:
                raise RuntimeError("Завершение запроса, не владеющего исполнителем")
            final_state = "cancelled" if request.cancelled.is_set() else state
            duration = round((time.monotonic() - request.started) * 1000)
            if self.journal is not None:
                self.journal.record('turn.' + final_state, {**request.payload(), 'state': final_state, 'duration_ms': duration})
            request.state = final_state
            request.duration_ms = duration
            payload = {**request.payload(), "reply": reply if request.state == "completed" else ""}
            self._emit(f"turn.{request.state}", request, reply=payload["reply"])
            self._active = None
            self._gate.release()
            return payload

    def execute(self, request: Request, function: Callable, *args, **kwargs):
        with request_context(request):
            try:
                request.check()
                result = function(*args, **kwargs)
                request.check()
            except RequestCancelled:
                request.drain()
                self.finish(request, "cancelled")
                raise
            except BaseException as error:
                request.drain()
                payload = self.finish(request, "failed")
                if payload["state"] == "cancelled" and isinstance(error, Exception):
                    raise RequestCancelled() from None
                raise
            else:
                request.drain()
                payload = self.finish(request, "completed", reply=result if isinstance(result, str) else "")
                if payload["state"] == "cancelled":
                    raise RequestCancelled()
                return result
