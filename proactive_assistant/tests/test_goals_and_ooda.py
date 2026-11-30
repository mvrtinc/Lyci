"""Тесты реестра целей и оркестратора (без реальной БД и LLM)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from assistant.goals.registry import GoalRegistry  # noqa: E402
from assistant.ooda.orchestrator import OODAOrchestrator, Observation  # noqa: E402
from assistant.tools.registry import ToolRegistry, ToolSpec  # noqa: E402
from conftest import FakeLLM, FakePool, make_cfg  # noqa: E402


def _goal_row(**over) -> dict:
    row = {
        "id": 1, "user_id": 1, "title": "Сделать релиз", "status": "pending",
        "priority": 2, "context": "", "blockers": [], "next_actions": ["написать тесты"],
        "metadata": {}, "last_touched": None,
    }
    row.update(over)
    return row


class TestGoalRegistry:
    @pytest.mark.asyncio
    async def test_create_sends_json_params(self):
        pool = FakePool()
        pool.rows["INSERT INTO goals"] = _goal_row()
        reg = GoalRegistry(pool)
        g = await reg.create(1, "Сделать релиз", priority=2, next_actions=["тесты"])
        assert g.id == 1
        query, args = pool.queries[0]
        assert "INSERT INTO goals" in query
        assert '"тесты"' in args[4]  # next_actions как JSON

    @pytest.mark.asyncio
    async def test_invalid_status_rejected(self):
        reg = GoalRegistry(FakePool())
        with pytest.raises(ValueError, match="статус"):
            await reg.update(1, 1, status="finished")

    @pytest.mark.asyncio
    async def test_unknown_field_rejected(self):
        reg = GoalRegistry(FakePool())
        with pytest.raises(ValueError, match="Недопустимые поля"):
            await reg.update(1, 1, owner="x")

    @pytest.mark.asyncio
    async def test_update_touches_last_touched(self):
        pool = FakePool()
        pool.rows["UPDATE goals"] = _goal_row(status="in_progress")
        reg = GoalRegistry(pool)
        g = await reg.update(1, 1, status="in_progress")
        query, _ = pool.queries[0]
        assert "last_touched = now()" in query
        assert g.status == "in_progress"

    @pytest.mark.asyncio
    async def test_stale_uses_days_interval(self):
        pool = FakePool()
        pool.rows["SELECT * FROM goals"] = [_goal_row()]
        reg = GoalRegistry(pool)
        stale = await reg.stale(1, days=3)
        assert len(stale) == 1
        query, args = pool.queries[0]
        assert "days" in query and args[1] == "3"

    @pytest.mark.asyncio
    async def test_summary_for_prompt(self):
        pool = FakePool()
        pool.rows["SELECT * FROM goals"] = [
            _goal_row(id=7, title="Открыть PR", status="in_progress", blockers=["ждём CI"])
        ]
        reg = GoalRegistry(pool)
        text = await reg.summary_for_prompt(1)
        assert "#7" in text and "Открыть PR" in text and "ждём CI" in text


def _make_orchestrator(*, llm_json, cfg_overrides=None, pool=None) -> OODAOrchestrator:
    cfg = make_cfg(**(cfg_overrides or {}))
    pool = pool or FakePool()
    llm = FakeLLM(chat_json=llm_json)
    tools = ToolRegistry(pool)
    orch = OODAOrchestrator(
        cfg, llm, llm, pool,
        documents=None, facts=None, episodes=None, goals=GoalRegistry(pool),
        tools=tools, notify=None,
    )
    orch._test_llm = llm  # доступ к счётчику вызовов из тестов
    return orch


class TestOrchestratorModes:
    @pytest.mark.asyncio
    async def test_silent_mode_runs_tool(self):
        orch = _make_orchestrator(llm_json={
            "understanding": "пользователь хочет запомнить цель",
            "proposal": "создать цель",
            "mode": "silent", "action_type": "log_note",
            "params": {"text": "запомнил"}, "user_message": "", "rationale": "мелочь",
        })

        async def fake_fn(p):
            return {"note": p.get("text")}
        orch.tools.register(ToolSpec(
            name="log_note", description="заметка", fn=fake_fn,
        ))
        # _gather_context потребует llm/facts/documents — подменяем
        async def fake_ctx(obs, st):
            return {"facts": [], "documents": [], "goals": "(нет)", "dialog": ""}
        orch._gather_context = fake_ctx  # type: ignore[method-assign]

        res = await orch.handle(Observation(user_id=1, text="запомни это"))
        assert res.mode == "silent"
        assert res.action_result.get("ok") is True
        # Пустой reply у реплики пользователя = второй вызов llm.ask:
        # оркестратор обязан дать короткое подтверждение сам
        assert res.reply == "Готово."

    @pytest.mark.asyncio
    async def test_single_llm_call_per_reply(self):
        """Один вызов LLM на реплику (было два: orientation + decision)."""
        orch = _make_orchestrator(llm_json={
            "understanding": "пользователь здороваётся",
            "relevant_goal_ids": [],
            "mode": "do_and_notify", "action_type": "answer",
            "params": {}, "user_message": "Привет! Как дела?", "rationale": "ответ",
        })

        async def fake_ctx(obs, st):
            return {"facts": [], "documents": [], "goals": "(нет)", "dialog": ""}
        orch._gather_context = fake_ctx  # type: ignore[method-assign]

        res = await orch.handle(Observation(user_id=1, text="привет"))
        assert res.reply == "Привет! Как дела?"
        assert res.understanding == "пользователь здороваётся"
        assert len(orch._test_llm.chat_calls) == 1

    @pytest.mark.asyncio
    async def test_ask_mode_enqueues_hitl(self):
        pool = FakePool()
        pool.rows["INSERT INTO hitl_requests"] = {"id": 42}
        pool.rows['INSERT INTO action_runs'] = {'action_id': 'test'}
        orch = _make_orchestrator(llm_json={
            "understanding": "нужно удалить документ",
            "mode": "ask", "action_type": "delete_document",
            "params": {"document_id": 5}, "user_message": "Удалить документ #5?",
            "rationale": "необратимо",
        }, pool=pool)

        async def fake_delete(p):
            return {"deleted": True}
        # инструмент должен быть зарегистрирован (как в проде), иначе
        # _respond счёл бы его выдуманным и понизил action до answer
        orch.tools.register(ToolSpec(
            name="delete_document", description="удалить документ", fn=fake_delete,
        ))

        async def fake_ctx(obs, st):
            return {"facts": [], "documents": [], "goals": "(нет)", "dialog": ""}
        orch._gather_context = fake_ctx  # type: ignore[method-assign]

        res = await orch.handle(Observation(user_id=1, text="удали старый документ"))
        assert res.mode == "ask"
        assert "удалить" in res.reply.lower() or "Удалить" in res.reply
        assert res.action_result["hitl_request_id"] == 42
        # HITL-заявка реально легла в очередь
        assert any("hitl_requests" in q[0] for q in pool.queries)

    @pytest.mark.asyncio
    async def test_defer_mode_when_llm_fails(self):
        orch = _make_orchestrator(llm_json=RuntimeError("LLM down"))

        async def fake_ctx(obs, st):
            return {"facts": [], "documents": [], "goals": "(нет)", "dialog": ""}
        orch._gather_context = fake_ctx  # type: ignore[method-assign]

        res = await orch.handle(Observation(user_id=1, text="привет"))
        assert res.mode == "defer"  # отказ LLM не роняет цикл

    @pytest.mark.asyncio
    async def test_irrelevant_facts_filtered_from_prompt(self):
        """Векторный поиск возвращает top-k даже мусор (similarity ~0.05):
        без порога посторонняя тема из факта уходила в промпт и в ответ."""
        from assistant.memory.short_term import ShortTermMemory

        orch = _make_orchestrator(llm_json={})

        class FakeFacts:
            async def search(self, embedding, user_id, *, limit=5):
                return [
                    {"fact": "мусорный факт", "confidence": 0.9, "similarity": 0.05},
                    {"fact": "факт по теме", "confidence": 0.9, "similarity": 0.55},
                ]

        class FakeDocs:
            async def hybrid_search(self, text, user_id, *, limit=4):
                return []

        orch.facts = FakeFacts()      # type: ignore[assignment]
        orch.documents = FakeDocs()   # type: ignore[assignment]

        ctx = await orch._gather_context(
            Observation(user_id=1, text="привет"), ShortTermMemory(12),
        )
        assert [f["fact"] for f in ctx["facts"]] == ["факт по теме"]


class TestGuardrails:
    @pytest.mark.asyncio
    async def test_proactive_budget_blocks(self):
        pool = FakePool()
        pool.rows["FROM actions_log"] = 3  # бюджет исчерпан
        orch = _make_orchestrator(llm_json={}, pool=pool)
        reason = await orch._apply_guardrails(
            Observation(user_id=1, text="x", is_proactive=True), "silent", "log_note"
        )
        assert "бюджет" in reason

    @pytest.mark.asyncio
    async def test_proactive_within_budget_passes(self):
        pool = FakePool()
        pool.rows["FROM actions_log"] = 1
        orch = _make_orchestrator(llm_json={}, pool=pool)
        reason = await orch._apply_guardrails(
            Observation(user_id=1, text="x", is_proactive=True), "silent", "log_note"
        )
        assert reason == ""

    @pytest.mark.asyncio
    async def test_l0_blocks_actions(self):
        orch = _make_orchestrator(llm_json={}, cfg_overrides={"autonomy_level": 0})
        reason = await orch._apply_guardrails(
            Observation(user_id=1, text="x"), "silent", "log_note"
        )
        assert "L0" in reason

    @pytest.mark.asyncio
    async def test_user_messages_not_budgeted(self):
        pool = FakePool()
        pool.rows["FROM actions_log"] = 99  # бюджет исчерпан
        orch = _make_orchestrator(llm_json={}, pool=pool)
        reason = await orch._apply_guardrails(
            Observation(user_id=1, text="x", is_proactive=False), "silent", "log_note"
        )
        assert reason == ""  # реплики пользователя не тратят бюджет
