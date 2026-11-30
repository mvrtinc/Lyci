# ============================================================
# Конвейер ответа: STT → generate_reply → TTS
# ============================================================
"""Асинхронный путь ответа без блокировки GUI и без «догоняющих» реплик.

Каждая новая фраза увеличивает `ContextManager.epoch`. Ответ, собранный
для старого epoch, отбрасывается: после barge-in Люси не продолжит
озвучивать то, что пользователь уже перебил.

Генерация ответа синхронная (`LLMClient.ask` / OODA), поэтому выполняется
в `asyncio.to_thread`; event loop остаётся свободным для звука и barge-in.
"""

from __future__ import annotations

import asyncio
import logging
from core.requests import (
    RequestBusy, RequestCancelled, check_cancelled, current_request, request_context,
)

from .context_manager import ContextManager

logger = logging.getLogger("lucy.pipeline")


class ReplyPipeline:
    """Связывает распознанную фразу с ответом и озвучкой."""

    def __init__(
        self,
        ctx: ContextManager,
        assistant,
        *,
        on_text=None,
        on_status=None,
        on_error=None,
        on_exit=None,
    ) -> None:
        self.ctx = ctx
        self.assistant = assistant
        self.on_text = on_text or (lambda text: None)
        self.on_status = on_status or (lambda text: None)
        self.on_error = on_error or (lambda text: None)
        self.on_exit = on_exit or (lambda: None)
        self._task: asyncio.Task | None = None
        self._commit_tasks: set[asyncio.Task] = set()
        self._blocking_tasks: set[asyncio.Task] = set()
        self._request = None

    # -- вход -------------------------------------------------------------
    async def handle_utterance(self, pcm) -> None:
        """Распознать фразу и запустить ответ, отменив предыдущий."""
        try:
            text = await asyncio.to_thread(
                self.assistant.stt.transcribe_pcm, pcm,
            )
        except Exception as error:  # noqa: BLE001 — микрофон не роняет сервис
            logger.exception("STT упал")
            self.on_error(f"Распознавание не удалось: {error}")
            return
        text = (text or "").strip()
        if not text:
            return

        logger.info("Пользователь: %s", text)
        if text.lower() in self.assistant.config.exit_commands:
            logger.info("Голосовая команда выхода: %s", text)
            self.on_exit()
            return

        epoch = self.ctx.bump_epoch()
        previous = self._task
        self.cancel()
        self._task = asyncio.create_task(self._reply_after(previous, text, epoch))

    async def _reply_after(self, previous, text: str, epoch: int) -> None:
        if previous is not None and getattr(self.assistant, "requests", None) is not None:
            await asyncio.gather(asyncio.shield(previous), return_exceptions=True)
        if epoch == self.ctx.epoch:
            await self._reply(text, epoch)

    @property
    def busy(self) -> bool:
        """Идёт ли обработка реплики пользователя (генерация или озвучка)."""
        return self._task is not None and not self._task.done()

    def cancel(self) -> None:
        """Отменить текущий ответ (например, при barge-in)."""
        if self._request is not None:
            self.assistant.requests.cancel(self._request.request_id)
        elif self._task is not None and not self._task.done():
            self._task.cancel()

    async def wait_closed(self) -> None:
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)

    async def _blocking(self, function, *args, **kwargs):
        task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
        self._blocking_tasks.add(task)
        try:
            return await asyncio.shield(task)
        finally:
            if task.done():
                self._blocking_tasks.discard(task)

    # -- ответ ------------------------------------------------------------
    async def _reply(self, text: str, epoch: int) -> None:
        runtime = getattr(self.assistant, "requests", None)
        if runtime is None:
            await self._reply_body(text, epoch)
            return
        try:
            request = runtime.begin(source="realtime")
        except RequestBusy:
            # Another input path owns the assistant. Never turn rejection into
            # an assistant answer or change that request's status.
            return
        self._request = request
        state, reply = "completed", ""
        with request_context(request), request.on_cancel(self.assistant.tts.stop):
            try:
                request.check()
                reply = await self._reply_body(text, epoch) or ""
                if epoch != self.ctx.epoch:
                    runtime.cancel(request.request_id)
                request.check()
            except (RequestCancelled, asyncio.CancelledError):
                runtime.cancel(request.request_id)
                state = "cancelled"
            except Exception as error:
                state = "failed"
                self.on_error(str(error))
            finally:
                # asyncio cancellation cannot kill a to_thread worker. Keep
                # ownership until generation and memory writes have drained.
                pending = self._blocking_tasks | self._commit_tasks
                if pending:
                    await asyncio.shield(asyncio.gather(*pending, return_exceptions=True))
                await asyncio.to_thread(request.drain)
                self._blocking_tasks.clear()
                runtime.finish(request, state, reply=reply)
                self._request = None

    async def _reply_body(self, text: str, epoch: int) -> str | None:
        check_cancelled()
        user_callback = getattr(self.assistant, "on_user_message", None)
        if callable(user_callback):
            user_callback(text)
        self.on_status("Думаю...")
        try:
            handled = await self._blocking(
                self.assistant._try_handle_rating_command, text,
            )
            if handled:
                self.on_status("Готов")
                return

            try:
                await self._blocking(self.assistant._finalize_pending_with_default)
            except Exception:  # noqa: BLE001 — оценка не критична
                logger.debug("Не удалось финализировать прошлую оценку")

            screen_context = self.ctx.prompt_block()
            check_cancelled()
            answer = await self._blocking(
                self.assistant.generate_reply,
                text,
                screen_context=screen_context,
            )
        except (asyncio.CancelledError, RequestCancelled):
            raise
        except Exception as error:  # noqa: BLE001
            if current_request() is not None:
                raise
            logger.exception("Генерация ответа упала")
            message = self.assistant._error_reply(error)
            self.on_error(str(error))
            self.on_text(message)
            self.on_status("Готов")
            return

        check_cancelled()
        if epoch != self.ctx.epoch or not answer:
            logger.info("stale reply dropped epoch=%s", epoch)
            if epoch == self.ctx.epoch:  # пустой ответ при актуальном epoch
                self.on_status("Готов")
            return

        self.on_text(answer)
        # Побочные эффекты (факты, память, диалог) — в фоне, чтобы не
        # задерживать первый звук ответа.
        self._spawn_commit(text, answer)

        self.ctx.set_speaking(True)
        self.on_status("Говорю...")
        try:
            self.assistant.tts.reset()
            await self.assistant.tts.speak_async(
                answer,
                on_volume=self.assistant.process_speech_volume,
                should_continue=lambda: epoch == self.ctx.epoch and (
                    current_request() is None or not current_request().cancelled.is_set()),
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001
            logger.error("TTS недоступен: %s", error)
            self.on_error(f"Озвучка недоступна: {error}")
        finally:
            # Отменённый ответ не должен сбрасывать состояние уже нового:
            # speaking/status принадлежат последнему epoch.
            if epoch == self.ctx.epoch:
                self.ctx.set_speaking(False)
                self.on_status("Готов")
        check_cancelled()
        return answer

    async def say(self, text: str) -> None:
        """Озвучить готовый текст (приветствие, служебная фраза)."""
        if not (text or "").strip():
            return
        runtime = getattr(self.assistant, "requests", None)
        if runtime is None:
            await self._say_body(text)
            return
        try:
            request = runtime.begin(source="announcement")
        except RequestBusy:
            return
        state = "completed"
        with request_context(request), request.on_cancel(self.assistant.tts.stop):
            try:
                request.check()
                await self._say_body(text)
                request.check()
            except (RequestCancelled, asyncio.CancelledError):
                runtime.cancel(request.request_id)
                state = "cancelled"
            except Exception as error:
                state = "failed"
                self.on_error(str(error))
            finally:
                runtime.finish(request, state)

    async def _say_body(self, text: str) -> None:
        epoch = self.ctx.epoch
        self.ctx.set_speaking(True)
        self.on_text(text)
        self.on_status("Говорю...")
        try:
            self.assistant.tts.reset()
            await self.assistant.tts.speak_async(
                text,
                on_volume=self.assistant.process_speech_volume,
                should_continue=lambda: epoch == self.ctx.epoch,
            )
        except Exception:  # noqa: BLE001 — приветствие не критично
            if current_request() is not None:
                raise
            logger.exception("Не удалось озвучить служебную фразу")
        finally:
            if epoch == self.ctx.epoch:
                self.ctx.set_speaking(False)
                self.on_status("Готов")

    def _spawn_commit(self, user_text: str, answer: str) -> None:
        async def commit() -> None:
            try:
                await asyncio.to_thread(
                    self.assistant._commit_turn, user_text, answer,
                )
            except RequestCancelled:
                pass
            except Exception:  # noqa: BLE001 — память не должна ронять ответ
                logger.exception("Не удалось сохранить ход диалога")

        task = asyncio.create_task(commit())
        self._commit_tasks.add(task)
        task.add_done_callback(self._commit_tasks.discard)
