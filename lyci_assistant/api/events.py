"""Шина событий для WebSocket.

Колбэки Люси приходят из произвольных потоков (голосовой цикл, asyncio-поток
проактивного движка, TTS). Складывать их в asyncio.Queue напрямую нельзя —
поэтому `publish()` переключается в поток event loop через
`call_soon_threadsafe`, а подписчики получают уже обычные asyncio-очереди.
"""
from __future__ import annotations

import asyncio
from collections import deque
from copy import deepcopy
from datetime import datetime
import time
from typing import Any, AsyncIterator
from uuid import uuid4
from core.requests import current_request
from assistant.action_trace import current_trace


class EventHub:
    """Раздача событий всем подключённым WebSocket-клиентам."""

    def __init__(self, *, history_size: int = 2000, queue_size: int = 200) -> None:
        if history_size < 1 or queue_size < 1:
            raise ValueError("Размер журнала и очереди должен быть положительным")
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.session_id = uuid4().hex
        self._seq = 0
        self._journal: deque[dict[str, Any]] = deque(maxlen=history_size)
        self._queue_size = queue_size
        self._state: dict[str, Any] = {
            "messages": [], "busy": False, "status": "Готова", "voice": "idle",
            "confirms": {}, "emotion": "neutral",
            "active_request": None,
        }

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def publish(self, kind: str, data: dict[str, Any] | None = None) -> None:
        """Опубликовать событие из любого потока."""
        payload = deepcopy(data or {})
        request = current_request()
        if request is not None:
            payload.setdefault("request_id", request.request_id)
        if payload.get("request_id"):
            payload.setdefault("correlation_id", payload["request_id"])
        trace = current_trace()
        if trace is not None:
            # An approved continuation keeps its original correlation even when
            # the user's 'yes' belongs to a later chat request.
            payload.update({key: value for key, value in trace.payload().items() if key in ('correlation_id','action_id')})
        event = {
            "type": kind,
            "ts": datetime.now().isoformat(timespec="milliseconds"),
            "data": payload,
        }
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._fanout, event)
        except RuntimeError:
            # Loop уже остановлен — событие просто теряется при выходе.
            pass

    def _fanout(self, event: dict[str, Any]) -> None:
        self._seq += 1
        event.update(seq=self._seq, session_id=self.session_id)
        self._journal.append(event)
        self._apply(event)
        for queue in tuple(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # Never hide data loss behind a newer event. The client must
                # replace its state from a snapshot before continuing.
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(self._resync())
                self._subscribers.discard(queue)

    def _resync(self) -> dict[str, Any]:
        return {"type": "resync.required", "data": {"session_id": self.session_id}}

    def seed_history(self, messages: list[dict[str, Any]]) -> None:
        """Restore durable dialogue history before publishing startup events."""
        if self._seq:
            raise RuntimeError("История восстанавливается до начала потока событий")
        self._state["messages"] = deepcopy(messages[-120:])

    def snapshot(self) -> dict[str, Any]:
        """Called on the API loop: state and cursor are captured without await."""
        state = deepcopy(self._state)
        state["confirms"] = [value for value in state["confirms"].values()
                             if value.get("expires_at", 0) > time.time()]
        return {"session_id": self.session_id, "cursor": self._seq, **state}

    def _apply(self, event: dict[str, Any]) -> None:
        kind, data = event["type"], event["data"]
        state = self._state
        active = state["active_request"]
        request_id = data.get("request_id")
        if active and kind in ("chat.status", "voice.state") and request_id != active.get("request_id"):
            return
        roles = {"chat.user": "user", "chat.assistant": "assistant",
                 "proactive.message": "assistant", "realtime.text": "assistant"}
        if kind in roles and data.get("text"):
            if (roles[kind] == "assistant" and active and active.get("state") == "cancelling"
                    and request_id == active.get("request_id")):
                return
            source = {"proactive.message": "proactive", "realtime.text": "realtime"}.get(kind, "chat")
            state["messages"].append({"role": roles[kind], "text": data["text"],
                                      "ts": event["ts"], "source": source,
                                      "request_id": data.get("request_id")})
            state["messages"] = state["messages"][-120:]
        elif kind == "turn.started":
            state["busy"] = True
            state["status"] = "Слушаю..." if data.get("source") == "voice" else "Думаю..."
            state["active_request"] = deepcopy(data) if data.get("request_id") else None
        elif kind == "turn.cancelling":
            if (state["active_request"] or {}).get("request_id") == data.get("request_id"):
                state.update(active_request=deepcopy(data), busy=True, status="Отменяю…", voice="idle")
        elif kind in ("turn.cancelled", "turn.failed"):
            if (state["active_request"] or {}).get("request_id") == data.get("request_id"):
                state.update(active_request=None, busy=False, voice="idle",
                             status="Отменено" if kind == "turn.cancelled" else "Ошибка")
        elif kind == "turn.completed":
            if state["active_request"] and state["active_request"].get("request_id") != data.get("request_id"):
                return
            state["active_request"] = None
            state.update(busy=False, status="Готова")
            reply = data.get("reply")
            last = state["messages"][-1] if state["messages"] else {}
            if reply and (last.get("role") != "assistant" or last.get("text") != reply):
                state["messages"].append({"role": "assistant", "text": reply, "ts": event["ts"]})
                state["messages"] = state["messages"][-120:]
        elif kind == "chat.error":
            if not state["active_request"]:
                state.update(busy=False, status="Ошибка")
        elif kind == "chat.status":
            if (state["active_request"] or {}).get("state") == "cancelling":
                return
            status = data.get("text", "")
            state["status"] = status
            if status in ("Готов", "Готова"):
                state["voice"] = "idle"
                if not state["active_request"]:
                    state["busy"] = False
            elif status in ("Говорю...", "Думаю..."):
                state["voice"] = "speaking" if status == "Говорю..." else "thinking"
        elif kind == "voice.state":
            state["voice"] = data.get("state", "idle")
        elif kind == "chat.cleared":
            state.update(messages=[], busy=False, status="Готова", voice="idle")
        elif kind == "avatar.emotion":
            state["emotion"] = data.get("emotion", "neutral")
        elif kind == "confirm.request":
            state["confirms"][data["id"]] = deepcopy(data)
        elif kind == "confirm.resolved":
            state["confirms"].pop(data["id"], None)

    async def subscribe(self, *, after: int | None = None,
                        session_id: str | None = None) -> AsyncIterator[dict[str, Any]]:
        """Подписка на события (async generator для WebSocket)."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._queue_size)
        if after is not None:
            earliest = self._journal[0]["seq"] if self._journal else self._seq + 1
            if session_id != self.session_id or after < earliest - 1 or after > self._seq:
                yield self._resync()
                return
        replay = [event for event in self._journal if after is not None and event["seq"] > after]
        # Capture replay and register atomically on this loop, before yielding.
        self._subscribers.add(queue)
        try:
            for event in replay:
                yield event
            while True:
                event = await queue.get()
                yield event
                if event["type"] == "resync.required":
                    return
        finally:
            self._subscribers.discard(queue)

    @property
    def subscribers(self) -> int:
        return len(self._subscribers)
