# ============================================================
# Сценарии: триггеры + действия + текстовая память
# ============================================================

from __future__ import annotations

import json
import logging
from core.requests import check_cancelled
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from core.system_tools import SystemController

logger = logging.getLogger("lucy.scenarios")

ACTION_TYPES = (
    "open_url",
    "launch_app",
    "open_path",
    "move_path",
    "copy_path",
    "delete_path",
    "say",
)


def normalize_text(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"\s+", " ", text).strip()
    return text


@dataclass
class ScenarioAction:
    type: str
    url: str = ""
    target: str = ""
    path: str = ""
    source: str = ""
    destination: str = ""
    text: str = ""

    @classmethod
    def from_dict(cls, data: dict) -> "ScenarioAction":
        return cls(
            type=str(data.get("type", "")).strip(),
            url=str(data.get("url", "")),
            target=str(data.get("target", "")),
            path=str(data.get("path", "")),
            source=str(data.get("source", "")),
            destination=str(data.get("destination", "")),
            text=str(data.get("text", "")),
        )

    def to_dict(self) -> dict:
        data = {"type": self.type}
        for key in ("url", "target", "path", "source", "destination", "text"):
            value = getattr(self, key)
            if value:
                data[key] = value
        return data


@dataclass
class Scenario:
    id: str
    name: str
    enabled: bool = True
    triggers: list[str] = field(default_factory=list)
    memory: str = ""
    actions: list[ScenarioAction] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict) -> "Scenario":
        actions = [
            ScenarioAction.from_dict(item)
            for item in (data.get("actions") or [])
            if isinstance(item, dict)
        ]
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:10]),
            name=str(data.get("name") or "Без имени"),
            enabled=bool(data.get("enabled", True)),
            triggers=[str(t).strip() for t in (data.get("triggers") or []) if str(t).strip()],
            memory=str(data.get("memory") or ""),
            actions=actions,
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "enabled": self.enabled,
            "triggers": list(self.triggers),
            "memory": self.memory,
            "actions": [action.to_dict() for action in self.actions],
        }


def default_scenarios() -> list[Scenario]:
    return [
        Scenario(
            id="youtube_demo",
            name="YouTube",
            enabled=True,
            triggers=["включи ютуб", "открой ютуб", "включи youtube", "открой youtube"],
            memory="Пользователь часто смотрит YouTube.",
            actions=[
                ScenarioAction(type="open_url", url="youtube"),
                ScenarioAction(type="say", text="Открыла YouTube, чумба."),
            ],
        )
    ]


class ScenarioEngine:
    """Загрузка/сохранение сценариев и выполнение по триггеру."""

    def __init__(self, path: Path, system: SystemController | None = None):
        self.path = path
        self.system = system
        self.scenarios: list[Scenario] = []
        self.reload()

    def reload(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.scenarios = default_scenarios()
            self.save()
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            items = data.get("scenarios", data if isinstance(data, list) else [])
            self.scenarios = [
                Scenario.from_dict(item) for item in items if isinstance(item, dict)
            ]
            if not self.scenarios:
                self.scenarios = default_scenarios()
                self.save()
        except (json.JSONDecodeError, OSError) as error:
            logger.warning("Не удалось загрузить сценарии: %s", error)
            self.scenarios = default_scenarios()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"scenarios": [s.to_dict() for s in self.scenarios]}
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def list_scenarios(self) -> list[Scenario]:
        return list(self.scenarios)

    def upsert(self, scenario: Scenario) -> None:
        for index, existing in enumerate(self.scenarios):
            if existing.id == scenario.id:
                self.scenarios[index] = scenario
                self.save()
                return
        self.scenarios.append(scenario)
        self.save()

    def delete(self, scenario_id: str) -> bool:
        before = len(self.scenarios)
        self.scenarios = [s for s in self.scenarios if s.id != scenario_id]
        if len(self.scenarios) == before:
            return False
        self.save()
        return True

    def memory_block(self) -> str:
        lines = []
        for scenario in self.scenarios:
            if not scenario.enabled:
                continue
            mem = scenario.memory.strip()
            if not mem:
                continue
            triggers = ", ".join(scenario.triggers) if scenario.triggers else "—"
            lines.append(f"- [{scenario.name}] триггеры: {triggers}\n  {mem}")
        return "\n".join(lines)

    def match(self, user_text: str) -> Scenario | None:
        normalized = normalize_text(user_text)
        if not normalized:
            return None
        for scenario in self.scenarios:
            if not scenario.enabled:
                continue
            for trigger in scenario.triggers:
                trig = normalize_text(trigger)
                if not trig:
                    continue
                if trig in normalized or normalized in trig:
                    return scenario
        return None

    def run_actions(self, scenario: Scenario) -> tuple[str, list[dict]]:
        """Выполнить actions. Возвращает (say_text, results)."""
        results: list[dict] = []
        say_parts: list[str] = []

        for action in scenario.actions:
            check_cancelled()
            result = self._run_one(action)
            results.append({"type": action.type, **result})
            if action.type == "say" and action.text.strip():
                say_parts.append(action.text.strip())
            elif result.get("ok") and result.get("message"):
                # если нет say — соберём краткий отчёт
                pass

        if say_parts:
            reply = " ".join(say_parts)
        else:
            ok_msgs = [r.get("message", "") for r in results if r.get("ok") and r.get("message")]
            reply = " ".join(ok_msgs) if ok_msgs else f"Сценарий «{scenario.name}» выполнен."

        failed = [r for r in results if not r.get("ok", True)]
        if failed and not say_parts:
            reply = failed[0].get("message") or reply

        logger.info("Сценарий «%s»: %s", scenario.name, reply)
        return reply, results

    def try_run(self, user_text: str) -> str | None:
        scenario = self.match(user_text)
        if not scenario:
            return None
        reply, _ = self.run_actions(scenario)
        return reply

    def _run_one(self, action: ScenarioAction) -> dict:
        if action.type == "say":
            return {"ok": True, "message": action.text.strip()}

        if self.system is None:
            return {"ok": False, "message": "Системный контроллер недоступен"}

        if action.type == "open_url":
            return self.system.open_url(action.url or action.target)
        if action.type == "launch_app":
            return self.system.launch_app(action.target or action.path)
        if action.type == "open_path":
            return self.system.open_path(action.path or action.target)
        if action.type == "move_path":
            return self.system.move_path(action.source, action.destination)
        if action.type == "copy_path":
            return self.system.copy_path(action.source, action.destination)
        if action.type == "delete_path":
            return self.system.delete_path(action.path or action.target)

        return {"ok": False, "message": f"Неизвестный тип действия: {action.type}"}
