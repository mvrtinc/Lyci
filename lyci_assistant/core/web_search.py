# ============================================================
# Веб-поиск без API-ключей: Bing, DuckDuckGo, Seznam + чтение страниц
# ============================================================
"""Поиск в интернете для Люси.

Почему свой модуль, а не duckduckgo_search/bs4:
- нужны только заголовок, ссылка и сниппет — это парсится стандартным
  `html.parser` без новых зависимостей;
- сеть должна идти мимо системного SOCKS-прокси (см. proxy_guard), как
  и остальные запросы Люси;
- кэш и ограничение частоты проще держать здесь, чем снаружи.

Бэкенды перебираются по порядку, пока не вернут результаты:
1. Bing HTML (`bing.com/search`) — основной; без «прогрева» cookie он
   отдаёт заглушку с трендовыми запросами, поэтому сессия прогревается
   главной страницей, а выдача проверяется на релевантность;
2. DuckDuckGo HTML (`duckduckgo.com/html/`) — без ключа и JS;
3. DuckDuckGo Lite (`lite.duckduckgo.com/lite/`) — если первый ответил 202;
4. Seznam (`search.seznam.cz`) — независимый движок, если DDG весь
   под анти-ботом.
Поисковики могут ответить 202/429 (анти-бот), поэтому перебор
эндпоинтов — часть нормальной работы, а не костыль.

Два инструмента для модели:
- `search(query)` — ссылки и сниппеты (быстро, 1 запрос);
- `fetch_page(url)` — текст страницы по ссылке из результатов (если
  сниппетов мало для ответа).

Безопасность `fetch_page`: только http/https, только публичные IP
(никаких 127.0.0.1/192.168.*/169.254.*), ограничение размера ответа.
Это защита от SSRF: модель может попросить прочитать `http://127.0.0.1:...`
и вытянуть локальные данные.
"""
from __future__ import annotations

import base64
import html
import http.cookiejar
import ipaddress
import logging
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser


logger = logging.getLogger("lucy.web")

# Поисковики отдают 202/403/429 при подозрении на бота — это не «пустой поиск»
_BLOCKED_STATUSES = frozenset({202, 403, 429, 500, 502, 503, 504})
_MAX_HTML_BYTES = 2_000_000
_MAX_PAGE_CHARS = 4000
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)
_HEADERS = {
    "User-Agent": _USER_AGENT,
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}
# Важно: именно duckduckgo.com/html, а не html.duckduckgo.com —
# второй хост отдаёт 202 (анти-бот) гораздо чаще.
_DDG_HTML = "https://duckduckgo.com/html/"
_DDG_LITE = "https://lite.duckduckgo.com/lite/"
# Bing без cookie-сессии отдаёт «трендовую» заглушку вместо выдачи,
# поэтому перед поиском прогреваем сессию главной страницей.
_BING = "https://www.bing.com/search"
_BING_HOME = "https://www.bing.com/"
# Независимый от DuckDuckGo запасной движок (чешский, но с мировым индексом).
_SEZNAM = "https://search.seznam.cz/"

# Python на Windows не всегда видит корневые сертификаты, а certifi
# (зависимость requests) приносит актуальный набор — берём его, если есть.
try:
    import certifi

    _SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except Exception:  # noqa: BLE001 — без certifi остаётся системный набор
    _SSL_CONTEXT = ssl.create_default_context()


def _clean_text(value: str) -> str:
    """Убрать HTML-теги, раскрыть сущности и схлопнуть пробелы."""
    text = re.sub(r"<[^>]+>", " ", html.unescape(value or ""))
    return re.sub(r"\s+", " ", text).strip()


class _ResultParser(HTMLParser):
    """Вытащить результаты из HTML-выдачи DuckDuckGo (обычной и lite)."""

    _TITLE_CLASSES = {"result__a", "result-link"}
    _SNIPPET_CLASSES = {"result__snippet", "result-snippet"}
    _SNIPPET_TAGS = {"a", "div", "td", "span"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None
        self._capture: str | None = None
        self._buffer: list[str] = []

    # -- HTMLParser --------------------------------------------------------

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        classes = set(attributes.get("class", "").split())
        if tag == "a" and classes & self._TITLE_CLASSES:
            self._finish()
            self._current = {"title": "", "url": attributes.get("href", ""), "snippet": ""}
            self._begin("title")
        elif self._current is not None and classes & self._SNIPPET_CLASSES:
            self._begin("snippet")

    def handle_data(self, data: str) -> None:
        if self._capture:
            self._buffer.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._capture == "title" and tag == "a":
            self._commit("title")
        elif self._capture == "snippet" and tag in self._SNIPPET_TAGS:
            self._commit("snippet")

    def close(self) -> None:
        super().close()
        self._finish()

    # -- внутреннее --------------------------------------------------------

    def _begin(self, field: str) -> None:
        self._capture = field
        self._buffer = []

    def _commit(self, field: str) -> None:
        if self._current is not None:
            self._current[field] = _clean_text("".join(self._buffer))
        self._capture = None
        self._buffer = []

    def _finish(self) -> None:
        if self._current is not None:
            if self._capture:
                self._commit(self._capture)
            if self._current["title"] and self._current["url"]:
                self.results.append(self._current)
        self._current = None
        self._capture = None
        self._buffer = []


class _PageTextParser(HTMLParser):
    """Текст страницы без script/style/навигации."""

    _SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "head"}
    _BLOCK_TAGS = {
        "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
        "section", "article", "header", "footer", "blockquote", "pre",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
        elif tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
        elif tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self._parts.append(data)

    def text(self) -> str:
        raw = "".join(self._parts)
        lines = [_clean_text(line) for line in raw.splitlines()]
        return "\n".join(line for line in lines if line)


def _unwrap_ddg_url(href: str) -> str:
    """`//duckduckgo.com/l/?uddg=<url>` → настоящий адрес результата."""
    href = (href or "").strip()
    if href.startswith("//"):
        href = "https:" + href
    parsed = urllib.parse.urlsplit(href)
    if parsed.path.startswith("/l/") or parsed.path.startswith("/y.js"):
        target = urllib.parse.parse_qs(parsed.query).get("uddg", [""])[0]
        href = target or ""
    return href


def _dedupe(results: list[dict[str, str]], limit: int) -> list[dict[str, str]]:
    """Оставить только http(s)-ссылки, без дублей, не больше limit."""
    unique: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in results:
        url = (item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        key = url.split("#", 1)[0]
        if key in seen:
            continue
        seen.add(key)
        unique.append({
            "title": _clean_text(item.get("title", "")),
            "url": url,
            "snippet": _clean_text(item.get("snippet", "")),
        })
        if len(unique) >= limit:
            break
    return unique


_SEZNAM_RESULT = re.compile(
    r'<h3[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>\s*</h3>',
    re.DOTALL,
)


def _parse_seznam(html_text: str, limit: int) -> list[dict[str, str]]:
    """Разобрать выдачу Seznam: заголовки в `<h3><a href=...>`.

    Классы в разметке Seznam обфусцированы и меняются, поэтому
    опираемся только на стабильную структуру заголовка результата.
    Сниппет — текст между текущим и следующим заголовком.
    """
    if not html_text:
        return []
    matches = list(_SEZNAM_RESULT.finditer(html_text))
    results: list[dict[str, str]] = []
    for index, match in enumerate(matches):
        end = (
            matches[index + 1].start()
            if index + 1 < len(matches)
            else min(len(html_text), match.end() + 1500)
        )
        results.append({
            "title": match.group(2),
            "url": html.unescape(match.group(1)),
            "snippet": html_text[match.end():end][:800],
        })
    return _dedupe(results, limit)


def _unwrap_bing_url(href: str) -> str:
    """Bing прячет ссылки в `bing.com/ck/a?...&u=a1<base64url>` — раскодировать."""
    href = html.unescape((href or "").strip())
    parsed = urllib.parse.urlsplit(href)
    if not parsed.hostname or not parsed.hostname.endswith("bing.com"):
        return href
    if not parsed.path.startswith("/ck/a"):
        return href
    encoded = urllib.parse.parse_qs(parsed.query).get("u", [""])[0]
    if not encoded.startswith("a1"):
        return href
    payload = encoded[2:]
    payload += "=" * (-len(payload) % 4)
    try:
        target = base64.urlsafe_b64decode(payload).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 — битая ссылка лучше, чем падение
        return ""
    return target if target.startswith(("http://", "https://")) else ""


def _looks_relevant(results: list[dict[str, str]], query: str) -> bool:
    """Проверка, что выдача вообще про запрос (защита от «трендовой» заглушки Bing).

    Сравниваем первые 4 буквы слов запроса с заголовками и сниппетами:
    этого хватает, чтобы отсечь случайный мусор, и не мешает словоформам.
    """
    tokens = [token for token in re.split(r"\W+", query.lower()) if len(token) >= 3]
    if not tokens:
        return True
    haystack = " ".join(
        f"{item.get('title', '')} {item.get('snippet', '')}" for item in results
    ).lower()
    matched = sum(1 for token in tokens if token[:4] in haystack)
    required = 2 if len(tokens) >= 2 else 1
    return matched >= required


def _parse_bing_html(html_text: str, limit: int) -> list[dict[str, str]]:
    """Разобрать обычную HTML-выдачу Bing (`<li class="b_algo">`)."""
    if not html_text:
        return []
    results: list[dict[str, str]] = []
    for block in re.findall(r'<li class="b_algo".*?</li>', html_text, re.DOTALL):
        heading = re.search(r"<h2[^>]*>(.*?)</h2>", block, re.DOTALL)
        link = re.search(r'<h2[^>]*>.*?<a[^>]*href="([^"]+)"', block, re.DOTALL)
        paragraph = re.search(r"<p[^>]*>(.*?)</p>", block, re.DOTALL)
        if not heading or not link:
            continue
        results.append({
            "title": heading.group(1),
            "url": _unwrap_bing_url(link.group(1)),
            "snippet": paragraph.group(1) if paragraph else "",
        })
    return _dedupe(results, limit)


def _parse_ddg_html(html_text: str, limit: int) -> list[dict[str, str]]:
    """Разобрать HTML-выдачу DuckDuckGo (обычную или lite)."""
    if not html_text:
        return []
    parser = _ResultParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:  # noqa: BLE001 — битая разметка = пустая выдача
        logger.warning("Поиск: не удалось разобрать HTML выдачи", exc_info=True)
        return []
    for item in parser.results:
        item["url"] = _unwrap_ddg_url(item["url"])
    return _dedupe(parser.results, limit)


def _is_public_host(hostname: str) -> bool:
    """Хост ведёт на публичный IP (не localhost/домашняя сеть/link-local)."""
    host = (hostname or "").strip().strip("[]").lower()
    if not host or host == "localhost" or host.endswith((".local", ".internal")):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        address = info[4][0].split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return False
        if (
            ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_reserved or ip.is_multicast or ip.is_unspecified
        ):
            return False
    return True


def _validate_url(url: str) -> str:
    """Проверить URL для чтения страницы. Возвращает нормализованный URL."""
    parsed = urllib.parse.urlsplit((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError("поддерживаются только ссылки http/https")
    if not parsed.hostname:
        raise ValueError("в ссылке нет адреса сайта")
    if parsed.username or parsed.password:
        raise ValueError("ссылки с логином/паролем не открываю")
    if not _is_public_host(parsed.hostname):
        raise ValueError("ссылка ведёт на локальный или служебный адрес")

    # urllib требует ASCII: кириллические домены → punycode, путь → %-escape.
    try:
        host = parsed.hostname.encode("idna").decode("ascii")
    except UnicodeError as error:
        raise ValueError("в адресе сайта недопустимые символы") from error
    if ":" in host:  # IPv6
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    path = urllib.parse.quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = urllib.parse.quote(parsed.query, safe="=&?/:;+,%@!$'()*-._~")
    return urllib.parse.urlunsplit((parsed.scheme, netloc, path, query, ""))


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Не дать редиректу увести запрос на localhost/внутренний адрес."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        _validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _SearchBlocked(RuntimeError):
    """Поисковик ответил анти-ботом (202/403/429) или 5xx — временно не трогаем его."""


def _ddg_region(query: str) -> str:
    """Регион выдачи DuckDuckGo под язык запроса."""
    return "ru-ru" if re.search(r"[А-Яа-яЁё]", query) else "us-en"


class WebSearch:
    """Поиск и чтение страниц. Методы синхронные: инструменты зовут их в потоке."""

    def __init__(
        self,
        *,
        timeout: float = 12.0,
        max_results: int = 5,
        cache_ttl: float = 600.0,
        min_interval: float = 1.5,
        cooldown: float = 120.0,
    ) -> None:
        self.timeout = max(3.0, float(timeout))
        self.max_results = max(1, min(8, int(max_results)))
        self.cache_ttl = max(0.0, float(cache_ttl))
        self.min_interval = max(0.0, float(min_interval))
        self.cooldown = max(0.0, float(cooldown))
        self._cache: dict[str, tuple[float, dict]] = {}
        self._cooldown: dict[str, float] = {}
        self._lock = threading.Lock()
        self._last_request = 0.0
        # Последняя удачная выдача: «открой её» на следующем ходу должно
        # найти ссылку, даже если модель её не повторила.
        self._last: dict | None = None
        self._cookies = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _SafeRedirectHandler,
            urllib.request.HTTPSHandler(context=_SSL_CONTEXT),
            urllib.request.HTTPCookieProcessor(self._cookies),
        )
        self._bing_ready = False

    # -- публичный API -----------------------------------------------------

    def search(self, query: str, *, max_results: int | None = None) -> dict:
        """Найти в интернете. Всегда возвращает dict, не бросает наружу."""
        query = _clean_text(query)[:300]
        if not query:
            return self._fail(query, "пустой поисковый запрос")
        limit = self.max_results if max_results is None else max(1, min(8, int(max_results)))

        cached = self._cache_get(query, limit)
        if cached is not None:
            self._remember(query, cached.get("results") or [])
            return cached

        results: list[dict[str, str]] = []
        backends = (
            (
                "bing",
                f"{_BING}?{urllib.parse.urlencode({'q': query, 'form': 'QBLH'})}",
                _parse_bing_html,
            ),
            (
                "duckduckgo",
                f"{_DDG_HTML}?"
                + urllib.parse.urlencode({"q": query, "kl": _ddg_region(query)}),
                _parse_ddg_html,
            ),
            (
                "duckduckgo-lite",
                f"{_DDG_LITE}?{urllib.parse.urlencode({'q': query})}",
                _parse_ddg_html,
            ),
            (
                "seznam",
                f"{_SEZNAM}?{urllib.parse.urlencode({'q': query})}",
                _parse_seznam,
            ),
        )
        attempted = 0
        blocked = 0
        for name, url, parser in backends:
            if self._cooldown.get(name, 0.0) > time.monotonic():
                continue  # недавно получили 202/429 — не тратим время
            attempted += 1
            if name == "bing":
                self._warm_bing()
            try:
                payload = self._http_get(url, detect_block=True)
            except _SearchBlocked as error:
                blocked += 1
                if self.cooldown > 0:
                    self._cooldown[name] = time.monotonic() + self.cooldown
                logger.warning("Поиск: %s ограничил запросы (%s)", name, error)
                continue
            except Exception as error:  # noqa: BLE001 — пробуем следующий бэкенд
                logger.warning("Поиск: %s недоступен (%s)", name, error)
                continue
            results = parser(payload, limit)
            if results and name == "bing" and not _looks_relevant(results, query):
                logger.warning("Поиск: Bing вернул нерелевантную выдачу — пропускаем")
                results = []
            if results:
                logger.info("Поиск: сработал бэкенд %s", name)
                break

        if not results:
            if attempted == 0:
                return self._fail(query, "Поиск временно недоступен. Попробуй через пару минут.")
            if blocked == attempted:
                return self._fail(query, "Поисковики временно ограничили запросы. Попробуй позже.")
            logger.info("Поиск: по запросу %r ничего не найдено", query)
            return {
                "ok": True,
                "query": query,
                "results": [],
                "message": "Ничего не найдено. Попробуй переформулировать запрос.",
            }

        logger.info("Поиск: %r — %d результатов", query, len(results))
        result = {
            "ok": True,
            "query": query,
            "results": results,
            "message": f"Найдено результатов: {len(results)}. Дай ссылки в ответе.",
        }
        self._remember(query, results)
        self._cache_put(query, limit, result)
        return result

    # -- память последней выдачи ------------------------------------------

    def _remember(self, query: str, results: list[dict[str, str]]) -> None:
        """Запомнить ссылки: следующий ход «открой её» берёт URL отсюда."""
        items = [
            dict(item) for item in (results or [])
            if isinstance(item, dict)
            and str(item.get("url", "")).startswith(("http://", "https://"))
        ]
        if not items:
            return
        self._last = {
            "query": query,
            "results": items[: self.max_results],
            "at": time.monotonic(),
        }

    def last_search(self, *, max_age: float = 3600.0) -> dict | None:
        """Копия последней удачной выдачи (не старше max_age секунд)."""
        last = self._last
        if not isinstance(last, dict):
            return None
        if max_age > 0 and time.monotonic() - float(last.get("at", 0.0)) > max_age:
            return None
        return {
            "query": str(last.get("query", "")),
            "results": [dict(item) for item in last.get("results") or []],
        }

    def fetch_page(self, url: str, *, max_chars: int = _MAX_PAGE_CHARS) -> dict:
        """Прочитать текст страницы (только публичные http/https-адреса)."""
        try:
            safe_url = _validate_url(url)
        except ValueError as error:
            return {"ok": False, "url": url, "message": str(error)}

        try:
            body, charset, content_type = self._http_get_bytes(safe_url)
        except Exception as error:  # noqa: BLE001 — инструмент не должен падать
            logger.warning("Страница %s не открылась: %s", safe_url, error)
            return {"ok": False, "url": safe_url, "message": f"Не удалось открыть страницу: {error}"}

        if content_type and not (
            content_type.startswith("text/") or "html" in content_type or "xml" in content_type
        ):
            return {
                "ok": False,
                "url": safe_url,
                "message": f"Это не текстовая страница ({content_type}).",
            }

        try:
            markup = body.decode(charset or "utf-8", errors="replace")
        except LookupError:
            markup = body.decode("utf-8", errors="replace")

        parser = _PageTextParser()
        try:
            parser.feed(markup)
            parser.close()
        except Exception:  # noqa: BLE001 — битая разметка не должна ронять ответ
            logger.warning("Страница %s: ошибка разбора HTML", safe_url, exc_info=True)
        text = parser.text()
        title = ""
        match = re.search(r"<title[^>]*>(.*?)</title>", markup, re.IGNORECASE | re.DOTALL)
        if match:
            title = _clean_text(match.group(1))

        limit = max(500, min(20000, int(max_chars)))
        if not text.strip():
            return {
                "ok": False,
                "url": safe_url,
                "title": title,
                "message": "На странице нет читаемого текста (возможно, нужен JavaScript).",
            }
        truncated = len(text) > limit
        return {
            "ok": True,
            "url": safe_url,
            "title": title,
            "text": text[:limit],
            "truncated": truncated,
            "message": (
                f"Текст страницы ({len(text[:limit])} символов)"
                + (", сокращён" if truncated else "")
            ),
        }

    # -- сеть --------------------------------------------------------------

    def _warm_bing(self) -> None:
        """Получить cookie Bing: без сессии поиск отдаёт «трендовую» заглушку."""
        if self._bing_ready:
            return
        try:
            request = urllib.request.Request(_BING_HOME, headers=_HEADERS)
            with self._opener.open(request, timeout=self.timeout) as response:
                response.read(8192)
            self._bing_ready = True
        except Exception as error:  # noqa: BLE001 — поищем и без cookie
            logger.warning("Поиск: не удалось прогреть сессию Bing (%s)", error)

    def _wait_turn(self) -> None:
        """Не долбить поисковики чаще, чем раз в min_interval секунд."""
        with self._lock:
            now = time.monotonic()
            delay = self._last_request + self.min_interval - now
            if delay > 0:
                time.sleep(delay)
            self._last_request = time.monotonic()

    def _http_get(
        self, url: str, *, headers: dict[str, str] | None = None, detect_block: bool = False,
    ) -> str:
        body, charset, _content_type = self._http_get_bytes(
            url, headers=headers, detect_block=detect_block,
        )
        return body.decode(charset or "utf-8", errors="replace")

    def _http_get_bytes(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        detect_block: bool = False,
    ) -> tuple[bytes, str | None, str]:
        """GET с ретраем. detect_block — считать 202/429 анти-ботом (для поиска)."""
        self._wait_turn()
        request = urllib.request.Request(url, headers=headers or _HEADERS)
        last_error: Exception | None = None
        for attempt in range(1, 3):
            try:
                with self._opener.open(request, timeout=self.timeout) as response:
                    status = getattr(response, "status", 200)
                    if detect_block and status in _BLOCKED_STATUSES:
                        raise _SearchBlocked(f"HTTP {status} (анти-бот)")
                    body = response.read(_MAX_HTML_BYTES + 1)
                    charset = response.headers.get_content_charset()
                    content_type = (response.headers.get("Content-Type") or "").lower()
                if len(body) > _MAX_HTML_BYTES:
                    body = body[:_MAX_HTML_BYTES]
                return body, charset, content_type
            except Exception as error:  # noqa: BLE001 — ретрай только для сети
                last_error = error
                if isinstance(error, _SearchBlocked):
                    raise
                # urllib бросает HTTPError на 403/429/5xx ещё до чтения
                # статуса — для поиска это тот же анти-бот, не ретраим.
                if (
                    detect_block
                    and isinstance(error, urllib.error.HTTPError)
                    and error.code in _BLOCKED_STATUSES
                ):
                    raise _SearchBlocked(f"HTTP {error.code} (анти-бот)") from error
                retryable = isinstance(
                    error, (urllib.error.URLError, TimeoutError, OSError),
                )
                if attempt == 1 and retryable:
                    logger.warning("Запрос %s не удался (%s), повтор", url, error)
                    time.sleep(0.8)
                    continue
                raise RuntimeError(f"сеть недоступна: {error}") from error
        raise RuntimeError(f"сеть недоступна: {last_error}") from last_error

    # -- разбор и кэш ------------------------------------------------------

    def _cache_get(self, query: str, limit: int) -> dict | None:
        if self.cache_ttl <= 0:
            return None
        key = f"{query.lower()}|{limit}"
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            expires, result = entry
            if expires < time.monotonic():
                self._cache.pop(key, None)
                return None
            return result

    def _cache_put(self, query: str, limit: int, result: dict) -> None:
        if self.cache_ttl <= 0:
            return
        key = f"{query.lower()}|{limit}"
        with self._lock:
            if len(self._cache) > 128:  # не растём бесконечно
                self._cache.clear()
            self._cache[key] = (time.monotonic() + self.cache_ttl, result)

    @staticmethod
    def _fail(query: str, message: str) -> dict:
        return {"ok": False, "query": query, "results": [], "message": message}
