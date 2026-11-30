# -*- coding: utf-8 -*-
"""Веб-поиск Люси: разбор выдачи, SSRF-защита, кэш, интент и инструменты."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.llm_tools import (  # noqa: E402
    ToolExecutor,
    detect_explicit_web_intent,
    detect_open_last_intent,
    detect_web_search_intent,
    wants_open_after_search,
)
from core.web_search import (  # noqa: E402
    WebSearch,
    _looks_relevant,
    _parse_bing_html,
    _parse_ddg_html,
    _parse_seznam,
    _validate_url,
)

DDG_HTML = """
<html><body>
<div class="result">
  <h2 class="result__title">
    <a rel="nofollow" class="result__a"
       href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa&amp;rut=1">
      Example <b>One</b>
    </a>
  </h2>
  <a class="result__snippet" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa">
    First <b>snippet</b> text
  </a>
</div>
<div class="result">
  <a rel="nofollow" class="result__a"
     href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fb">
    Example Two
  </a>
  <a class="result__snippet" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fb">
    Second snippet
  </a>
</div>
</body></html>
"""

BING_HTML = """
<html><body><ol id="b_results">
<li class="b_algo">
  <h2><a href="https://www.bing.com/ck/a?!&amp;&amp;p=abc&amp;u=a1aHR0cHM6Ly9leGFtcGxlLmNvbS9wYWdl&amp;ntb=1">
    Example Page
  </a></h2>
  <p>Useful snippet about example.</p>
</li>
<li class="b_algo">
  <h2><a href="https://www.bing.com/ck/a?!&amp;&amp;p=def&amp;u=a1aHR0cHM6Ly9leGFtcGxlLm9yZy8&amp;ntb=1">
    Example Org
  </a></h2>
  <p>Another snippet.</p>
</li>
</ol></body></html>
"""

SEZNAM_HTML = """
<html><body>
<h3 class="Vb123"><a href="https://example.com/first" title="Přejít">First result</a></h3>
<div class="meta">example.com <span>snippet one</span></div>
<h3 class="Vb123"><a href="https://example.com/second" title="Přejít">Second result</a></h3>
<div class="meta">example.com <span>snippet two</span></div>
</body></html>
"""


def test_parse_ddg_html_unwraps_links_and_snippets() -> None:
    results = _parse_ddg_html(DDG_HTML, 5)

    assert [item["url"] for item in results] == [
        "https://example.com/a",
        "https://example.com/b",
    ]
    assert results[0]["title"] == "Example One"
    assert results[0]["snippet"] == "First snippet text"
    assert results[1]["snippet"] == "Second snippet"


def test_parse_ddg_html_deduplicates_links() -> None:
    html_text = DDG_HTML.replace("https%3A%2F%2Fexample.com%2Fb", "https%3A%2F%2Fexample.com%2Fa")
    results = _parse_ddg_html(html_text, 5)
    assert len(results) == 1


def test_parse_bing_html_decodes_redirect_links() -> None:
    results = _parse_bing_html(BING_HTML, 5)

    assert [item["url"] for item in results] == [
        "https://example.com/page",
        "https://example.org/",
    ]
    assert results[0]["title"] == "Example Page"
    assert "Useful snippet" in results[0]["snippet"]


def test_parse_seznam_takes_titles_and_snippets() -> None:
    results = _parse_seznam(SEZNAM_HTML, 5)

    assert [item["url"] for item in results] == [
        "https://example.com/first",
        "https://example.com/second",
    ]
    assert results[0]["title"] == "First result"
    assert "snippet one" in results[0]["snippet"]


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8080/health",
        "http://localhost/admin",
        "http://169.254.169.254/latest/meta-data/",
        "file:///C:/Windows/win.ini",
        "gopher://example.com/",
        "http://user:pass@example.com/",
    ],
)
def test_validate_url_blocks_unsafe_targets(url: str) -> None:
    with pytest.raises(ValueError):
        _validate_url(url)


def test_validate_url_encodes_cyrillic(monkeypatch) -> None:
    monkeypatch.setattr("core.web_search._is_public_host", lambda host: True)
    safe = _validate_url("https://ru.wikipedia.org/wiki/Канберра")
    assert safe.startswith("https://ru.wikipedia.org/wiki/")
    assert "%D0%9A" in safe
    assert "Канберра" not in safe


def test_looks_relevant_filters_trending_junk() -> None:
    junk = [{"title": "КВН — смотреть онлайн", "url": "https://example.com", "snippet": ""}]
    good = [{"title": "Emmanuel Macron — Wikipedia", "url": "https://example.com", "snippet": ""}]

    assert not _looks_relevant(junk, "Emmanuel Macron")
    assert _looks_relevant(good, "Emmanuel Macron")
    assert _looks_relevant(junk, "КВН")


def test_search_returns_cache_on_second_call() -> None:
    calls: list[str] = []
    ws = WebSearch(cache_ttl=60)
    ws._bing_ready = True
    ws._warm_bing = lambda: None  # type: ignore[method-assign]

    def fake_get(url: str, **kwargs) -> str:
        calls.append(url)
        return BING_HTML

    ws._http_get = fake_get  # type: ignore[method-assign]

    first = ws.search("example page", max_results=2)
    second = ws.search("example page", max_results=2)

    assert len(first["results"]) == 2
    assert first == second
    assert len(calls) == 1


def test_http_error_403_counts_as_antibot_for_search() -> None:
    # urllib бросает HTTPError до проверки статуса: для поиска 403 должен
    # включать кулдаун бэкенда, а не просто «недоступен»
    import urllib.error

    from core.web_search import _SearchBlocked

    ws = WebSearch()

    def fake_open(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", None, None)

    ws._opener.open = fake_open  # type: ignore[method-assign]

    with pytest.raises(_SearchBlocked):
        ws._http_get("https://example.com/search", detect_block=True)


def test_search_marks_blocked_backends_without_crashing() -> None:
    ws = WebSearch()
    ws._bing_ready = True
    ws._warm_bing = lambda: None  # type: ignore[method-assign]

    def fake_get(url: str, **kwargs):
        from core.web_search import _SearchBlocked

        raise _SearchBlocked("HTTP 202 (анти-бот)")

    ws._http_get = fake_get  # type: ignore[method-assign]
    result = ws.search("погода Москва")

    assert result["ok"] is False
    assert "ограничили" in result["message"]
    assert all(value > 0 for value in ws._cooldown.values())


def test_detect_web_search_intent() -> None:
    assert detect_web_search_intent("погугли погоду в Москве")
    assert detect_web_search_intent("какой сейчас курс биткоина")
    assert detect_web_search_intent("посмотри в интернете новости")
    assert not detect_web_search_intent("поищи файл rag_system.py")
    assert not detect_web_search_intent("открой youtube")
    assert not detect_web_search_intent("помнишь, что мы делали вчера")


def test_explicit_web_intent_wins_over_advisory_words() -> None:
    # «что такое» — слово режима советов, но при явном «погугли» поиск
    # важнее: пользователь просит проверить в сети, а не объяснить по памяти
    question = "Погугли, что такое asyncio, и дай ссылку"
    assert detect_explicit_web_intent(question)
    assert detect_web_search_intent(question)
    assert not detect_explicit_web_intent("что такое asyncio")
    assert not detect_explicit_web_intent("объясни, как работает asyncio")


class FakeWeb:
    def __init__(self) -> None:
        self.searches: list[str] = []
        self.pages: list[str] = []
        self.results: list[dict] = []

    def search(self, query: str, **kwargs) -> dict:
        self.searches.append(query)
        return {"ok": True, "query": query, "results": list(self.results)}

    def fetch_page(self, url: str) -> dict:
        self.pages.append(url)
        return {"ok": True, "url": url, "text": "text"}


class FakeSystem:
    def __init__(self) -> None:
        self.opened: list[str] = []

    def open_url(self, url: str) -> dict:
        self.opened.append(url)
        return {"ok": True, "url": url, "browser": "chrome"}


def test_tool_executor_dispatches_web_tools() -> None:
    web = FakeWeb()
    executor = ToolExecutor(file_manager=object(), web=web)  # type: ignore[arg-type]

    assert executor.execute("web_search", {"query": "погода"})["ok"] is True
    assert executor.execute("fetch_page", {"url": "https://example.com"})["ok"] is True
    assert web.searches == ["погода"]
    assert web.pages == ["https://example.com"]


def test_tool_executor_opens_article_after_search() -> None:
    web = FakeWeb()
    web.results = [{"title": "Статья", "url": "https://habr.com/a", "snippet": "x"}]
    system = FakeSystem()
    executor = ToolExecutor(
        file_manager=object(), system_controller=system, web=web,  # type: ignore[arg-type]
    )

    result = executor.execute(
        "web_search", {"query": "найди статью про векторную базу данных"},
    )

    assert system.opened == ["https://habr.com/a"]
    assert result["opened"]["ok"] is True
    assert "https://habr.com/a" in result["message"]


def test_tool_executor_does_not_open_weather() -> None:
    web = FakeWeb()
    web.results = [{"title": "Погода", "url": "https://weather.example", "snippet": "x"}]
    system = FakeSystem()
    executor = ToolExecutor(
        file_manager=object(), system_controller=system, web=web,  # type: ignore[arg-type]
    )

    executor.execute("web_search", {"query": "погода Москва"})

    assert system.opened == []


def test_tool_executor_honours_open_argument() -> None:
    web = FakeWeb()
    web.results = [{"title": "Сайт", "url": "https://example.com/page", "snippet": "x"}]
    system = FakeSystem()
    executor = ToolExecutor(
        file_manager=object(), system_controller=system, web=web,  # type: ignore[arg-type]
    )

    executor.execute("web_search", {"query": "курс биткоина", "open": True})

    assert system.opened == ["https://example.com/page"]


def test_tool_executor_reports_disabled_web() -> None:
    executor = ToolExecutor(file_manager=object())  # type: ignore[arg-type]
    result = executor.execute("web_search", {"query": "погода"})
    assert result["ok"] is False
    assert "отключ" in result["message"]


def test_web_search_remembers_last_results() -> None:
    ws = WebSearch(cache_ttl=60)
    ws._bing_ready = True
    ws._warm_bing = lambda: None  # type: ignore[method-assign]
    ws._http_get = lambda url, **kwargs: BING_HTML  # type: ignore[method-assign]

    ws.search("example page", max_results=2)
    last = ws.last_search()

    assert last is not None
    assert last["query"] == "example page"
    assert last["results"][0]["url"] == "https://example.com/page"


def test_last_search_expires() -> None:
    ws = WebSearch()
    ws._last = {
        "query": "старое",
        "results": [{"title": "x", "url": "https://example.com"}],
        "at": time.monotonic() - 7200,
    }
    assert ws.last_search() is None


def test_open_search_intents() -> None:
    assert wants_open_after_search("найди статью про векторную базу данных")
    assert wants_open_after_search("найди и открой страницу про asyncio")
    assert wants_open_after_search("покажи ссылку на документацию")
    assert not wants_open_after_search("какая погода в Москве")
    assert not wants_open_after_search("какой курс биткоина")

    assert detect_open_last_intent("Открой мне её")
    assert detect_open_last_intent("покажи ссылку")
    assert not detect_open_last_intent("открой youtube")
    assert not detect_open_last_intent("открой папку новости")
