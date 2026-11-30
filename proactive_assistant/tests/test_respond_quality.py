"""Тесты качества ответа OODA: анти-эхо/анти-цикл, честность, результат действия.

Жалобы 06.11.2026: «зацикливается», «не выполняет команды», «ответ до
действия врёт». Каждый тест ловит конкретный паттерн из реального диалога.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from assistant.memory.short_term import ShortTermMemory  # noqa: E402
from assistant.ooda.orchestrator import (  # noqa: E402
    OODAOrchestrator,
    Observation,
    _hitl_prompt,
    _is_howto_question,
    _is_valid_respond,
    _normalize_respond,
    _params_grounded,
)
from assistant.tools.registry import ToolRegistry, ToolSpec  # noqa: E402
from conftest import FakeLLM, FakePool, make_cfg  # noqa: E402
from assistant.goals.registry import GoalRegistry  # noqa: E402


def _decision(**over) -> dict:
    base = {
        "understanding": "пользователь здоровается",
        "mode": "do_and_notify", "action_type": "answer",
        "params": {}, "user_message": "Привет! Как дела?", "rationale": "ответ",
        "relevant_goal_ids": [],
    }
    base.update(over)
    return base


def _make_orchestrator(*, llm_json, cfg_overrides=None, pool=None, chat=""):
    cfg = make_cfg(**(cfg_overrides or {}))
    pool = pool or FakePool()
    llm = FakeLLM(chat_json=llm_json, chat=chat)
    orch = OODAOrchestrator(
        cfg, llm, llm, pool,
        documents=None, facts=None, episodes=None, goals=GoalRegistry(pool),
        tools=ToolRegistry(pool), notify=None,
    )
    orch._test_llm = llm
    return orch


async def _fake_ctx(obs, st):
    return {"facts": [], "documents": [], "goals": "(нет)",
            "dialog": st.as_text(max_chars=1500), "episodes": "",
            "assistant_recent": [
                m["content"] for m in st.as_messages() if m.get("role") == "assistant"
            ]}


class TestAntiEcho:
    """Паттерны из диалога: эхо реплики, зацикливание, утечка понимания."""

    def test_echo_of_user_rejected(self):
        # «Открой мне Youtube» → ответ-эхо «Открой мне Youtube»
        obs = Observation(user_id=1, text="Открой мне Youtube")
        res = _decision(mode="silent", action_type="answer",
                        user_message="Открой мне Youtube")
        assert not _is_valid_respond(res, obs, [])

    def test_echo_ignores_punctuation_and_case(self):
        # «Как меня зовут» → «Как меня зовут?» — тоже эхо
        obs = Observation(user_id=1, text="Как меня зовут")
        res = _decision(user_message="Как меня зовут?")
        assert not _is_valid_respond(res, obs, [])

    def test_partial_mirror_rejected(self):
        # «Привет! Как дела?» → «Как дела?»: все слова ответа есть в запросе
        obs = Observation(user_id=1, text="Привет! Как дела?")
        res = _decision(user_message="Как дела?")
        assert not _is_valid_respond(res, obs, [])

    def test_reply_with_own_words_accepted(self):
        obs = Observation(user_id=1, text="Привет! Как дела?")
        res = _decision(user_message="Привет! Дела отлично, спасибо!")
        assert _is_valid_respond(res, obs, [])

    def test_loop_on_previous_reply_rejected(self):
        # «Попробуйте перезагрузить компьютер» повторялось 6 раз подряд
        obs = Observation(user_id=1, text="а почему я не вижу папку")
        res = _decision(user_message="Попробуйте перезагрузить компьютер.")
        assert not _is_valid_respond(
            res, obs, ["Попробуйте перезагрузить компьютер."],
        )

    def test_understanding_leak_rejected(self):
        # «Пользователь хочет, чтобы ты запомнила…» утекало в ответ
        obs = Observation(user_id=1, text="запомни это")
        res = _decision(user_message="Пользователь хочет, чтобы ты запомнила это")
        assert not _is_valid_respond(res, obs, [])

    def test_normal_reply_accepted(self):
        obs = Observation(user_id=1, text="привет")
        res = _decision(user_message="Привет! Как дела?")
        assert _is_valid_respond(res, obs, ["Раньше я отвечала иначе."])

    def test_background_event_skips_text_checks(self):
        obs = Observation(user_id=1, text="x", source="scheduler")
        assert _is_valid_respond(_decision(user_message=""), obs, [])

    def test_empty_reply_only_for_silent_action(self):
        obs = Observation(user_id=1, text="привет")
        assert _is_valid_respond(
            _decision(mode="silent", action_type="log_note", user_message=""), obs,
        )
        assert not _is_valid_respond(_decision(user_message=""), obs, [])


class TestModeNormalization:
    def test_mode_answer_becomes_do_and_notify(self):
        # 3B-модель путает mode с action_type: «mode": "answer» раньше
        # роняла ответ в повтор (+20–40 с), 06.11 — шесть лишних вызовов
        raw = {"mode": "answer", "user_message": "Здравствуй!"}
        _normalize_respond(raw)
        assert raw["mode"] == "do_and_notify"
        assert raw["action_type"] == "answer"

    @pytest.mark.asyncio
    async def test_no_retry_for_mode_answer(self):
        orch = _make_orchestrator(llm_json=_decision(
            mode="answer", user_message="Здравствуй! Чем помочь?",
        ))
        orch._gather_context = _fake_ctx  # type: ignore[method-assign]

        res = await orch.handle(Observation(user_id=1, text="привет"))
        assert res.reply == "Здравствуй! Чем помочь?"
        # одна попытка: кривизна исправлена до валидации, повтор не нужен
        json_calls = [c for c in orch._test_llm.chat_calls]
        assert len(json_calls) == 1

    @pytest.mark.asyncio
    async def test_salvage_reply_after_two_invalid_attempts(self):
        """Эхо дважды → дешёвый запасной ответ вместо ухода в llm.ask."""
        echo = _decision(mode="silent", action_type="answer",
                         user_message="Открой мне Youtube")
        orch = _make_orchestrator(llm_json=echo, chat="Открываю YouTube.")
        orch._gather_context = _fake_ctx  # type: ignore[method-assign]

        res = await orch.handle(Observation(user_id=1, text="Открой мне Youtube"))
        assert res.reply == "Открываю YouTube."
        assert res.mode == "do_and_notify"
        # две попытки chat_json + запасной chat
        assert len(orch._test_llm.chat_calls) == 3


class TestHowToQuestion:
    """Вопрос-инструкция не должен выполняться как команда (09.11)."""

    def test_howto_detected(self):
        assert _is_howto_question("Как открыть папку?")
        assert _is_howto_question("где находится корзина?")
        assert _is_howto_question("почему не работает звук")

    def test_command_not_howto(self):
        assert not _is_howto_question("Открой мне Youtube")
        assert not _is_howto_question("Создай папку новости")
        assert not _is_howto_question("Как дела?")

    @pytest.mark.asyncio
    async def test_howto_does_not_open_invented_folder(self):
        """«Как открыть папку?» → ответ, папку не открываем (выдуман путь)."""
        orch = _make_orchestrator(llm_json=_decision(
            mode="do_and_notify", action_type="open_path",
            params={"path": r"C:\Users\mvrtinc\Desktop\заметки"},
            user_message="Открываю папку.",
        ), chat="Откройте проводник и выберите папку.")
        called = []

        async def fake_open(p):
            called.append(p)
            return {"ok": True, "message": "открыла"}
        orch.tools.register(ToolSpec(name="open_path", description="открыть", fn=fake_open))
        orch._gather_context = _fake_ctx  # type: ignore[method-assign]

        res = await orch.handle(Observation(user_id=1, text="Как открыть папку?"))
        assert not called, "вопрос-инструкция выполнил действие"
        assert res.action_type == "answer"


class TestUngroundedAction:
    """Путь действия должен быть в реплике (иначе — выдумка модели)."""

    def test_path_in_message_ok(self):
        assert _params_grounded("open_path", {"path": r"C:\Users\me\Desktop\заметки"},
                                "Открой папку заметки")

    def test_invented_path_rejected(self):
        assert not _params_grounded("open_path", {"path": r"C:\Users\me\Desktop\заметки"},
                                    "Открой папку")

    def test_non_path_actions_not_limited(self):
        assert _params_grounded("create_dir", {"path": r"C:\Users\me\Desktop\новости"},
                                "создай папку")


class TestActionTurnDraft:
    """Черновик-эхо на ходу с действием не должен убивать действие (08.11)."""

    def test_echo_draft_with_action_accepted(self):
        # Модель дважды копировала запрос в user_message — guard отвергал,
        # и YouTube так и не открывался. Черновик всё равно заменяет
        # _final_reply после исполнения, поэтому эхо здесь не критично.
        obs = Observation(user_id=1, text="Открой мне Youtube")
        res = _decision(mode="do_and_notify", action_type="open_url",
                        params={"url": "https://www.youtube.com"},
                        user_message="Открой мне Youtube")
        assert _is_valid_respond(res, obs, [])

    def test_echo_draft_in_ask_mode_accepted(self):
        # В mode=ask черновик тоже не используется: ответ — детерминированный
        # HITL-вопрос из _hitl_reply
        obs = Observation(user_id=1, text="удали документ 5")
        res = _decision(mode="ask", action_type="delete_document",
                        user_message="Удаляю документ!")
        assert _is_valid_respond(res, obs, [])

    @pytest.mark.asyncio
    async def test_action_runs_on_first_attempt_despite_echo_draft(self):
        """Эхо-черновик + известный инструмент → действие выполняется сразу."""
        orch = _make_orchestrator(llm_json=_decision(
            mode="do_and_notify", action_type="open_url",
            params={"url": "https://www.youtube.com"},
            user_message="Открой мне Youtube",
        ), chat="Открыла YouTube.")
        called = []

        async def fake_open(p):
            called.append(p)
            return {"ok": True, "message": "YouTube открыт"}
        orch.tools.register(ToolSpec(
            name="open_url", description="открыть сайт", fn=fake_open,
        ))
        orch._gather_context = _fake_ctx  # type: ignore[method-assign]

        res = await orch.handle(Observation(user_id=1, text="Открой мне Youtube"))
        assert called, "действие не выполнилось"
        assert res.action_type == "open_url"
        # одна попытка решения + короткий compose; без повторов и salvage
        assert len(orch._test_llm.chat_calls) == 2
        assert res.reply == "Открыла YouTube."

    @pytest.mark.asyncio
    async def test_unknown_action_with_echo_falls_back_to_salvage(self):
        """Выдуманный инструмент не должен пройти валидацию как действие."""
        orch = _make_orchestrator(llm_json=_decision(
            mode="do_and_notify", action_type="open_youtube",
            user_message="Открой мне Youtube",
        ), chat="Открываю YouTube.")
        orch._gather_context = _fake_ctx  # type: ignore[method-assign]

        res = await orch.handle(Observation(user_id=1, text="Открой мне Youtube"))
        assert res.action_type == "answer"      # неизвестный инструмент → ответ
        assert res.reply == "Открываю YouTube."  # запасной ответ, не эхо

    @pytest.mark.asyncio
    async def test_final_reply_drops_echo_draft_from_prompt(self):
        """Эхо-черновик не должен подсказывать compose (иначе зеркало)."""
        orch = _make_orchestrator(llm_json={}, chat="Открыла YouTube.")
        obs = Observation(user_id=1, text="Открой мне Youtube")

        reply = await orch._final_reply(
            obs, "open_url",
            {"ok": True, "result": {"ok": True, "message": "YouTube открыт"}},
            draft="Открой мне Youtube",
        )
        assert reply == "Открыла YouTube."
        _, prompt = orch._test_llm.chat_calls[-1]
        assert "Черновик ответа" not in prompt       # эхо убрано
        assert "YouTube открыт" in prompt            # реальный результат есть


class TestActionResultInReply:
    @pytest.mark.asyncio
    async def test_search_result_reaches_user(self):
        """«Вспомни факт» → ответ должен содержать НАЙДЕННЫЙ факт, а не выдумку."""
        orch = _make_orchestrator(llm_json=_decision(
            mode="do_and_notify", action_type="search_memory",
            params={"query": "факт обо мне", "user_id": 1},
            user_message="Ищу в памяти…",
        ), chat="Нашла: ты любишь путешествовать.")
        async def fake_search(p):
            return [{"fact": "Любит путешествовать", "confidence": 0.9}]
        orch.tools.register(ToolSpec(
            name="search_memory", description="поиск", fn=fake_search,
        ))
        orch._gather_context = _fake_ctx  # type: ignore[method-assign]

        res = await orch.handle(Observation(user_id=1, text="вспомни факт обо мне"))
        assert res.reply == "Нашла: ты любишь путешествовать."
        # два вызова: решение + короткая сборка ответа с результатом
        assert len(orch._test_llm.chat_calls) == 2

    @pytest.mark.asyncio
    async def test_failed_action_not_claimed_done(self):
        """Отклонённое/упавшее действие не должно подаваться как успех."""
        orch = _make_orchestrator(llm_json=_decision(
            mode="do_and_notify", action_type="create_dir",
            params={"path": "новости"}, user_message="Создаю папку!",
        ), chat="")  # второй вызов упал → фолбэк без LLM

        async def boom(p):
            raise RuntimeError("нет доступа")
        orch.tools.register(ToolSpec(
            name="create_dir", description="создать папку", fn=boom,
        ))
        orch._gather_context = _fake_ctx  # type: ignore[method-assign]

        res = await orch.handle(Observation(user_id=1, text="создай папку новости"))
        assert res.reply.startswith("Не получилось")
        assert "Создаю папку" not in res.reply

    @pytest.mark.asyncio
    async def test_silent_background_action_stays_silent(self):
        """Фоновое silent-действие не шлёт уведомление (reply пустой)."""
        orch = _make_orchestrator(llm_json=_decision(
            mode="silent", action_type="log_note",
            params={"text": "x"}, user_message="",
        ))
        async def fake_note(p):
            return {"note": "x"}
        orch.tools.register(ToolSpec(
            name="log_note", description="заметка", fn=fake_note,
        ))
        orch._gather_context = _fake_ctx  # type: ignore[method-assign]

        res = await orch.handle(Observation(
            user_id=1, text="фон", source="event", is_proactive=True,
        ))
        assert res.reply == ""
        assert res.action_result.get("ok") is True


class TestHitlHonesty:
    @pytest.mark.asyncio
    async def test_risky_action_asks_instead_of_promise(self):
        """Черновик «Удаляю!» не должен обещать действие под HITL."""
        pool = FakePool()
        pool.rows["INSERT INTO hitl_requests"] = {"id": 7}
        pool.rows['INSERT INTO action_runs'] = {'action_id': 'test'}
        orch = _make_orchestrator(llm_json=_decision(
            mode="do_and_notify", action_type="delete_document",
            params={"document_id": 5}, user_message="Удаляю документ!",
        ), pool=pool, cfg_overrides={"risk_action_types": ("delete_document",)})
        async def fake_delete(p):
            return {"deleted": True}
        orch.tools.register(ToolSpec(
            name="delete_document", description="удалить", fn=fake_delete,
        ))
        orch._gather_context = _fake_ctx  # type: ignore[method-assign]

        res = await orch.handle(Observation(user_id=1, text="удали документ 5"))
        assert res.mode == "ask"
        assert "Удаляю" not in res.reply          # без ложного обещания
        assert "разрешения" in res.reply          # честный вопрос
        assert res.action_result["hitl_request_id"] == 7

    def test_hitl_prompt_is_human_readable(self):
        assert "удалить документ" in _hitl_prompt("delete_document")
        assert "да" in _hitl_prompt("delete_document")


class TestContextForMemory:
    class _FakeFacts:
        async def search(self, embedding, user_id, *, limit=5):
            return []

    class _FakeDocs:
        async def hybrid_search(self, text, user_id, *, limit=4):
            return []

    class _FakeEpisodes:
        async def recent(self, user_id, *, limit=10):
            return [{"summary": "Обсуждали память и имя пользователя"}]

    @pytest.mark.asyncio
    async def test_episodes_loaded_when_window_empty(self):
        """После перезапуска окно пустое: «о чём говорили» берёт эпизоды."""
        orch = _make_orchestrator(llm_json={})
        orch.facts = self._FakeFacts()        # type: ignore[assignment]
        orch.documents = self._FakeDocs()     # type: ignore[assignment]
        orch.episodes = self._FakeEpisodes()  # type: ignore[assignment]

        ctx = await orch._gather_context(
            Observation(user_id=1, text="о чём мы говорили"), ShortTermMemory(12),
        )
        assert "память и имя" in ctx["episodes"]

    @pytest.mark.asyncio
    async def test_assistant_recent_feeds_anti_loop(self):
        """Ответы, запомненные через remember(), видны анти-цикл-защите."""
        orch = _make_orchestrator(llm_json={})
        orch.facts = self._FakeFacts()        # type: ignore[assignment]
        orch.documents = self._FakeDocs()     # type: ignore[assignment]
        orch.remember(1, "assistant", "Попробуйте перезагрузить компьютер.")

        ctx = await orch._gather_context(
            Observation(user_id=1, text="а как открыть папку"),
            orch._short_term[1],  # окно, в которое легла remember()
        )
        assert ctx["assistant_recent"] == ["Попробуйте перезагрузить компьютер."]


class TestWebSearchLinks:
    """Жалоба 11.11: «нашла статью, но не открыла и забыла, что искала»."""

    SEARCH_RESULT = {
        "ok": True,
        "result": {
            "ok": True,
            "query": "векторная база данных",
            "results": [
                {
                    "title": "Векторные базы данных — Хабр",
                    "url": "https://habr.com/ru/articles/123/",
                    "snippet": "Обзор векторных СУБД",
                },
                {
                    "title": "Что такое векторная БД",
                    "url": "https://example.com/vector-db",
                    "snippet": "Простое объяснение",
                },
            ],
        },
    }

    @pytest.mark.asyncio
    async def test_final_reply_fallback_keeps_links(self):
        orch = _make_orchestrator(llm_json={}, chat="")
        reply = await orch._final_reply(
            Observation(user_id=1, text="найди статью про векторную базу данных"),
            "web_search", self.SEARCH_RESULT, draft="Сейчас найду.",
        )
        assert "https://habr.com/ru/articles/123/" in reply
        assert "example.com/vector-db" in reply

    @pytest.mark.asyncio
    async def test_final_reply_appends_links_model_forgot(self):
        orch = _make_orchestrator(llm_json={}, chat="Нашла хорошую статью про векторные БД.")
        reply = await orch._final_reply(
            Observation(user_id=1, text="найди статью про векторную базу данных"),
            "web_search", self.SEARCH_RESULT, draft="",
        )
        assert reply.startswith("Нашла хорошую статью")
        assert "https://habr.com/ru/articles/123/" in reply
        # ссылки попали в промпт compose, а не только в пост-обработку
        _, prompt = orch._test_llm.chat_calls[-1]
        assert "habr.com" in prompt

    @pytest.mark.asyncio
    async def test_respond_opens_saved_link_on_followup(self):
        """«Открой мне её» → open_url с сохранённой ссылкой, без нового поиска."""
        opened: list[str] = []

        async def fake_open(p):
            opened.append(p["url"])
            return {"ok": True, "url": p["url"]}

        orch = _make_orchestrator(llm_json=_decision(user_message="Сейчас открою."))
        orch.tools.register(ToolSpec(name="open_url", description="открыть", fn=fake_open))
        orch._remember_search(1, "векторная база данных", self.SEARCH_RESULT)

        ctx = {
            "facts": [], "documents": [], "goals": "(нет)",
            "dialog": "Люси: Нашла статью — https://habr.com/ru/articles/123/",
            "episodes": "", "assistant_recent": [],
            "last_search": orch._last_search_block(1),
        }
        decision = await orch._respond(
            Observation(user_id=1, text="Открой мне её"), ctx,
        )
        assert decision["action_type"] == "open_url"
        assert decision["params"]["url"] == "https://habr.com/ru/articles/123/"

    @pytest.mark.asyncio
    async def test_auto_open_for_article_request(self):
        opened: list[str] = []

        async def fake_open(p):
            opened.append(p["url"])
            return {"ok": True, "url": p["url"], "browser": "chrome"}

        orch = _make_orchestrator(llm_json={})
        orch.tools.register(ToolSpec(name="open_url", description="открыть", fn=fake_open))
        action_result = {
            "ok": True,
            "result": {
                "ok": True,
                "results": [{"title": "Статья", "url": "https://habr.com/a"}],
            },
        }
        await orch._auto_open_best_result(
            Observation(user_id=1, text="найди и открой статью про векторные БД"),
            action_result,
        )
        assert opened == ["https://habr.com/a"]
        assert action_result["result"]["opened"]["ok"] is True
        assert action_result["result"]["opened_url"] == "https://habr.com/a"

    @pytest.mark.asyncio
    async def test_auto_open_skipped_for_weather(self):
        opened: list[str] = []

        async def fake_open(p):
            opened.append(p["url"])
            return {"ok": True}

        orch = _make_orchestrator(llm_json={})
        orch.tools.register(ToolSpec(name="open_url", description="открыть", fn=fake_open))
        action_result = {
            "ok": True,
            "result": {"ok": True, "results": [{"title": "Погода", "url": "https://x"}]},
        }
        await orch._auto_open_best_result(
            Observation(user_id=1, text="какая погода в Москве"), action_result,
        )
        assert opened == []

    def test_last_search_block_mentions_query_and_url(self):
        orch = _make_orchestrator(llm_json={})
        orch._remember_search(1, "векторная база данных", self.SEARCH_RESULT)
        block = orch._last_search_block(1)
        assert "векторная база данных" in block
        assert "https://habr.com/ru/articles/123/" in block


class TestRagContextPrivacy:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("context,secret", [
        ("Проект Lyci. password=private-value", "private-value"),
        ("Контакт user@example.com", "user@example.com"),
        ("Ключ sk-abcdefghijklmnopqrstuvwxyz", "sk-abcdefghijklmnopqrstuvwxyz"),
        ("x" * 1180 + " password=" + "private-value" * 5, "private-value"),
    ])
    async def test_restored_context_is_redacted_before_llm(self, context, secret):
        orch = _make_orchestrator(llm_json=_decision())
        obs = Observation(user_id=1, text="привет", context=context)
        ctx = {
            "facts": [], "documents": [], "goals": "(нет)",
            "dialog": "", "episodes": "", "assistant_recent": [],
        }

        await orch._respond(obs, ctx)

        assert orch._test_llm.chat_calls
        prompt = orch._test_llm.chat_calls[0][1]
        assert secret not in prompt
        assert "[REDACTED]" in prompt
        assert "История из памяти приложения" in prompt
        assert obs.context == context


class TestScreenContext:
    """Realtime: живой фон рабочего стола — всегда в промпте, но не тема."""

    def test_screen_context_present_even_with_dialog(self):
        orch = _make_orchestrator(llm_json={})
        obs = Observation(
            user_id=1,
            text="что это у меня на экране?",
            screen_context="Chrome — «Векторные базы данных», текст: векторные СУБД",
        )
        ctx = {
            "facts": [], "documents": [], "goals": "(нет)",
            "dialog": "Пользователь: привет\nЛюси: привет",
            "episodes": "", "assistant_recent": [],
        }

        prompt = orch._respond_prompt(obs, ctx)

        assert "Векторные базы данных" in prompt
        assert "векторные СУБД" in prompt
        # Фон идёт до последней реплики: модель внимает концу сильнее
        assert prompt.index("контекст рабочего стола") < prompt.index(
            "ПОСЛЕДНЯЯ РЕПЛИКА"
        )

    def test_empty_screen_context_not_added(self):
        orch = _make_orchestrator(llm_json={})
        obs = Observation(user_id=1, text="привет")
        ctx = {
            "facts": [], "documents": [], "goals": "(нет)",
            "dialog": "", "episodes": "", "assistant_recent": [],
        }

        prompt = orch._respond_prompt(obs, ctx)

        assert "контекст рабочего стола" not in prompt
