"""Тесты безопасности: PII-фильтр и правила HITL."""
from __future__ import annotations

import sys
import logging
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from assistant.security import find_pii, redact, requires_hitl  # noqa: E402
from assistant.logging_setup import RedactingFormatter  # noqa: E402

RISK = ("shell_exec", "delete_document", "send_external_message", "git_push")


class TestRedact:
    def test_structured_secrets_and_connection_credentials(self):
        text = ('{"api_key": "some-provider-value", "token": "session-value"} '
                'postgresql://dbuser:encoded%40password@localhost/db')
        result = redact(text)
        for value in ("some-provider-value", "session-value", "encoded%40password"):
            assert value not in result

    def test_traceback_is_redacted_without_mutating_shared_record(self):
        try:
            raise ValueError("password=traceback-secret-value")
        except ValueError:
            record = logging.LogRecord("test", logging.ERROR, __file__, 1,
                                       "failure api_key=%s", ("provider-value",), sys.exc_info())
        formatter = RedactingFormatter("%(message)s")
        for _ in range(2):
            output = formatter.format(record)
            assert "traceback-secret-value" not in output
            assert "provider-value" not in output
            assert "ValueError" in output
            assert "Traceback" in output
        assert record.exc_text is None
        assert record.args == ("provider-value",)

    def test_password(self):
        text = "логин: admin, пароль: S3cret!"
        out = redact(text)
        assert "S3cret" not in out
        assert "[REDACTED]" in out

    def test_api_key(self):
        out = redact("ключ sk-" + "a" * 30)
        assert "sk-" + "a" * 30 not in out

    def test_passport(self):
        out = redact("паспорт 4509 123456")
        assert "123456" not in out

    def test_clean_text_unchanged(self):
        text = "обсудим рефакторинг модуля памяти завтра"
        assert redact(text) == text

    def test_find_pii_categories(self):
        cats = find_pii("мой пароль qwerty123 и карта 4111 1111 1111 1111")
        assert "password" in cats
        assert "card" in cats


class TestRequiresHitl:
    def test_risky_action_always_hitl(self):
        v = requires_hitl("git_push", {}, autonomy_level=4, risk_action_types=RISK)
        assert v.requires_hitl

    def test_l0_blocks_everything(self):
        v = requires_hitl("add_goal", {}, autonomy_level=0, risk_action_types=RISK)
        assert v.requires_hitl

    def test_l3_can_answer_without_hitl(self):
        v = requires_hitl("answer", {}, autonomy_level=3, risk_action_types=RISK)
        assert not v.requires_hitl

    def test_l3_can_create_goal_without_hitl(self):
        v = requires_hitl("add_goal", {"title": "x"}, autonomy_level=3, risk_action_types=RISK)
        assert not v.requires_hitl

    def test_l3_can_notify_user_without_hitl(self):
        # notify_user — сообщение в интерфейсе, не отправка наружу:
        # без этого каждый ответ превращался в mode=ask и отклонялся
        v = requires_hitl("notify_user", {"message": "привет"},
                          autonomy_level=3, risk_action_types=RISK)
        assert not v.requires_hitl

    def test_l3_can_add_document_without_hitl(self):
        # add_document пишет в RAG и обратим через delete_document (в RISK):
        # без этого «сохрани это» каждый раз уходил в HITL и отклонялся
        v = requires_hitl("add_document", {"content": "x"},
                          autonomy_level=3, risk_action_types=RISK)
        assert not v.requires_hitl

    def test_system_tools_no_hitl_on_l3(self):
        # Системные инструменты подтверждают САМИ через GUI-диалог
        # SystemController; консервативная HITL-очередь в Люси не
        # показывается — действие зависло бы навсегда
        for action in ("open_url", "launch_app", "open_path", "list_dir",
                       "create_dir", "create_file", "move_path",
                       "copy_path", "delete_path"):
            v = requires_hitl(action, {}, autonomy_level=3, risk_action_types=RISK)
            assert not v.requires_hitl, action

    def test_web_tools_no_hitl_on_l3(self):
        # Веб-поиск и чтение страниц — только чтение публичных адресов
        # (SSRF-защита внутри WebSearch), подтверждение не требуется
        for action in ("web_search", "fetch_page"):
            v = requires_hitl(action, {}, autonomy_level=3, risk_action_types=RISK)
            assert not v.requires_hitl, action

    def test_unknown_action_requires_hitl_on_l3(self):
        v = requires_hitl("brand_new_action", {}, autonomy_level=3, risk_action_types=RISK)
        assert v.requires_hitl

    def test_l4_runs_medium_action(self):
        v = requires_hitl("run_task", {}, autonomy_level=4, risk_action_types=RISK)
        assert not v.requires_hitl
