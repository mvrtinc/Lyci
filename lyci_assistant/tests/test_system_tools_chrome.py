# -*- coding: utf-8 -*-
"""Открытие ссылок: Chrome в приоритете, браузер по умолчанию — запасной."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import system_tools  # noqa: E402
from core.system_tools import SystemController  # noqa: E402


def _controller(tmp_path: Path) -> SystemController:
    return SystemController(tmp_path / "aliases.json")


def test_open_url_prefers_chrome(tmp_path, monkeypatch) -> None:
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"stub")
    launched: list[list[str]] = []
    monkeypatch.setattr(system_tools, "find_chrome", lambda: chrome)
    monkeypatch.setattr(
        system_tools.subprocess, "Popen",
        lambda args, **kwargs: launched.append(list(args)),
    )

    result = _controller(tmp_path).open_url("https://example.com/article")

    assert result["ok"] is True
    assert result["browser"] == "chrome"
    assert launched == [[str(chrome), "https://example.com/article"]]
    assert "Chrome" in result["message"]


def test_open_url_falls_back_to_default_browser(tmp_path, monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(system_tools, "find_chrome", lambda: None)
    monkeypatch.setattr(
        system_tools.webbrowser, "open", lambda url: opened.append(url) or True,
    )

    result = _controller(tmp_path).open_url("https://example.com")

    assert result["ok"] is True
    assert result["browser"] == "default"
    assert opened == ["https://example.com"]


def test_open_url_alias_still_works(tmp_path, monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(system_tools, "find_chrome", lambda: None)
    monkeypatch.setattr(
        system_tools.webbrowser, "open", lambda url: opened.append(url) or True,
    )

    result = _controller(tmp_path).open_url("youtube")

    assert result["url"] == "https://www.youtube.com"
    assert opened == ["https://www.youtube.com"]
