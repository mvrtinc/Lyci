"""Idle WebSocket connections must release subscribers and allow server shutdown."""
import asyncio
from types import SimpleNamespace

import pytest

from api.app import create_app
from api.events import EventHub


class Socket:
    query_params = {"token": "test-token"}
    headers = {}

    def __init__(self, fail_send=False):
        self.receiving = asyncio.Event()
        self.disconnected = asyncio.Event()
        self.delivered = asyncio.Event()
        self.messages = []
        self.fail_send = fail_send
        self.receiver_finished = False

    async def accept(self):
        pass

    async def send_json(self, event):
        if self.messages and self.fail_send:
            raise ConnectionError("socket closed")
        self.messages.append(event)
        if len(self.messages) > 1:
            self.delivered.set()

    async def receive(self):
        self.receiving.set()
        try:
            await self.disconnected.wait()
            return {"type": "websocket.disconnect", "code": 1000}
        finally:
            self.receiver_finished = True


def connection(socket):
    events = EventHub()
    events.bind_loop(asyncio.get_running_loop())
    app = create_app(SimpleNamespace(token="test-token", dev_mode=False, events=events))
    endpoint = next(route.endpoint for route in app.routes if route.path == "/ws")
    return events, asyncio.create_task(endpoint(socket))


@pytest.mark.asyncio
async def test_idle_disconnect_releases_subscription_without_another_event():
    socket = Socket()
    events, task = connection(socket)
    try:
        await asyncio.wait_for(socket.receiving.wait(), timeout=1)
        assert events.subscribers == 1
        assert socket.messages[0]["type"] == "hello"
        events.publish("test.event", {"value": 1})
        await asyncio.wait_for(socket.delivered.wait(), timeout=1)
        assert socket.messages[1]["data"] == {"value": 1}
        socket.disconnected.set()
        await asyncio.wait_for(task, timeout=1)
        assert events.subscribers == 0
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_send_failure_cancels_receiver_and_releases_subscription():
    socket = Socket(fail_send=True)
    events, task = connection(socket)
    try:
        await asyncio.wait_for(socket.receiving.wait(), timeout=1)
        events.publish("test.event")
        await asyncio.wait_for(task, timeout=1)
        assert events.subscribers == 0
        assert socket.receiver_finished
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancelled_asgi_request_still_releases_subscription_and_receiver():
    socket = Socket()
    events, task = connection(socket)
    await asyncio.wait_for(socket.receiving.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events.subscribers == 0
    assert socket.receiver_finished
