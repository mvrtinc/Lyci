from types import SimpleNamespace
from unittest.mock import Mock

from core.assistant import LucyAssistant


def assistant(mode='unified', answer='Ответ из PostgreSQL'):
    obj = LucyAssistant.__new__(LucyAssistant)
    obj.config = SimpleNamespace(scenarios_enabled=False)
    obj.proactive = SimpleNamespace(enabled=True, assistant_obj=SimpleNamespace(cfg=SimpleNamespace(memory_read_mode=mode)), remember=Mock())
    obj.memory = SimpleNamespace(available=True, query_context=Mock(return_value='old graph'))
    obj.rag = SimpleNamespace(build_context=Mock(return_value='legacy context'))
    obj.llm = SimpleNamespace(ask=Mock(return_value='Ответ fallback'), append_exchange=Mock())
    obj._recent_dialogue_context = Mock(return_value='recent')
    obj._ask_via_ooda = Mock(return_value=answer)
    return obj


def test_canonical_reads_do_not_decay_old_graph_or_run_old_rag():
    obj = assistant()
    assert obj.generate_reply('Расскажи о памяти') == 'Ответ из PostgreSQL'
    obj.memory.query_context.assert_not_called()
    obj.rag.build_context.assert_not_called()


def test_fallback_builds_old_context_once_only_when_needed():
    obj = assistant(answer=None)
    assert obj.generate_reply('Расскажи о памяти') == 'Ответ fallback'
    obj.memory.query_context.assert_called_once()
    obj.rag.build_context.assert_called_once()
    obj.llm.ask.assert_called_once_with('Расскажи о памяти', context='legacy context')


def test_legacy_rollback_preserves_former_read_path():
    obj = assistant(mode='legacy')
    assert obj.generate_reply('Расскажи о памяти') == 'Ответ из PostgreSQL'
    obj.memory.query_context.assert_called_once()
    obj._ask_via_ooda.assert_called_once_with('Расскажи о памяти', 'legacy context', screen_context='')
