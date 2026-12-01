"""Inspectable text artifacts, bounded file discovery and verified writes."""
from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import time
from uuid import uuid4

from core.requests import check_cancelled, current_request
from core.security import redact


class TextFiles:
    def __init__(self, controller):
        self.controller = controller
        self.created = {}

    def path(self, raw):
        path = self.controller._resolve_user_path(str(raw)).resolve()
        if self.controller._path_is_protected(path) or path.name.lower().startswith('.env') or path.name.lower() in {'credentials', 'credentials.json', 'config.json'}:
            raise ValueError('Этот путь недоступен для текстовой задачи')
        if any(part.lower() in {'.git', 'node_modules', '.venv', 'venv', '.ssh', '.aws', '.azure', '.codex', 'appdata'} for part in path.parts):
            raise ValueError('Служебный каталог недоступен для записи/чтения задачи')
        return path

    def read(self, raw):
        check_cancelled()
        path = self.path(raw)
        if path.stat().st_size > 120_000:
            raise ValueError('Файл больше лимита чтения 120 КБ')
        content = path.read_bytes()
        decoded = content.decode('utf-8-sig')
        if redact(decoded) != decoded:
            raise ValueError('Файл содержит чувствительные данные; передача в модель и правка этим инструментом запрещены')
        return {'ok': True, 'path': str(path), 'content': decoded,
                'sha256': hashlib.sha256(content).hexdigest(), 'bytes': len(content)}

    def write(self, raw, content, expected_sha256=''):
        check_cancelled()
        path = self.path(raw)
        encoded = str(content).encode('utf-8')
        if not encoded or len(encoded) > 120_000:
            raise ValueError('Нужно непустое содержимое до 120 КБ')
        request = current_request()
        owner = request.request_id if request else None
        original = path.read_bytes() if path.exists() else None
        backup = None
        if original is not None:
            actual = hashlib.sha256(original).hexdigest()
            if expected_sha256 != actual:
                return {'ok': False, 'message': 'Перед изменением прочитай файл: нужна актуальная sha256. Файл не изменён.'}
            if owner is None or self.created.get(path) != owner:
                allowed = self.controller.confirm_callback
                if allowed is None or not allowed('изменить файл', str(path), str(content)[:2000]):
                    check_cancelled()
                    return {'ok': False, 'denied': True, 'message': 'Изменение файла не подтверждено. Файл сохранён.'}
            check_cancelled()
            if path.read_bytes() != original:
                return {'ok': False, 'message': 'Файл изменился после чтения; перечитай его. Записи не было.'}
            backup = path.with_name(path.name + '.lyci-' + uuid4().hex + '.bak')
            with backup.open('xb') as stream:
                stream.write(original)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name('.' + path.name + '.' + uuid4().hex + '.tmp')
        try:
            if original is None:
                with path.open('xb') as stream:
                    stream.write(encoded)
                if owner:
                    if len(self.created) >= 256:
                        self.created.pop(next(iter(self.created)))
                    self.created[path] = owner
            else:
                with temporary.open('xb') as stream:
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
                check_cancelled()
                if path.read_bytes() != original:
                    return {'ok': False, 'message': 'Файл изменился во время подготовки. Записи не было.'}
                os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()
        saved = path.read_bytes()
        if saved != encoded:
            raise OSError('Прочитанное с диска содержимое не совпало с записанным')
        return {'ok': True, 'path': str(path), 'bytes': len(saved),
                'sha256': hashlib.sha256(saved).hexdigest(), 'backup': str(backup) if backup else None}

    def verify(self, raw, *, detailed=False, animated=False):
        data = self.read(raw)
        text = data.pop('content')
        errors = []
        if Path(raw).suffix.lower() in {'.html', '.htm'}:
            parser = _HTML()
            parser.feed(text)
            if not {'html', 'head', 'title', 'body'} <= set(parser.tags) or '</html>' not in text.lower():
                errors.append('Нет законченной структуры HTML с заголовком и body')
            if detailed and (parser.tags.count('section') < 4 or len(' '.join(parser.text)) < 1600):
                errors.append('Для подробного сайта нужны минимум 4 содержательных раздела и 1600 символов текста')
            if animated and len(set(re.findall(r'@keyframes\s+([\w-]+)', text))) < 2:
                errors.append('Не найдены хотя бы две CSS-анимации @keyframes')
            for link in parser.links:
                if not link or link.startswith(('#', 'data:', 'http:', 'https:', '//', 'mailto:', 'javascript:')):
                    continue
                target = Path(raw).resolve().parent / link.split('#')[0].split('?')[0]
                if not target.is_file():
                    errors.append('Не найден локальный ресурс: ' + link)
        data.update(ok=not errors, errors=errors, checks=['read_back', 'sha256', 'html_structure' if Path(raw).suffix.lower() in {'.html', '.htm'} else 'utf8'])
        return data


class _HTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags, self.text, self.links = [], [], []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if tag in {'script', 'style'}:
            self.hidden += 1
        self.links.extend(value for key, value in attrs if key in {'src', 'href'} and value)

    def handle_endtag(self, tag):
        if tag in {'script', 'style'}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data.strip())


def search_files(query, roots, *, max_entries=30_000, timeout=8):
    """Report scope and incompleteness instead of claiming a whole-PC search."""
    terms = re.findall(r'[\w]+', str(query).casefold().replace('ё', 'е'))
    if not terms:
        return {'ok': False, 'message': 'Укажи часть имени файла'}
    results, skipped, searched = [], [], []
    count, deadline, complete = 0, time.monotonic() + timeout, True
    for root in roots:
        root = Path(root).resolve()
        if not root.is_dir():
            continue
        searched.append(str(root))
        def error(exc):
            skipped.append(str(exc.filename))
        for folder, dirs, files in os.walk(root, onerror=error, followlinks=False):
            check_cancelled()
            dirs[:] = [d for d in dirs if d.lower() not in {'.git', 'node_modules', '.venv', 'venv', 'appdata', '_internal'}
                       and not (Path(folder) / d).is_symlink() and not (Path(folder) / d).is_junction()]
            for name in files:
                count += 1
                normalized = name.casefold().replace('ё', 'е')
                if all(term in normalized for term in terms):
                    results.append(str(Path(folder) / name))
                if count >= max_entries or len(results) >= 30 or time.monotonic() >= deadline:
                    complete = False
                    break
            if not complete or time.monotonic() >= deadline:
                complete = False
                break
        if not complete:
            break
    return {'ok': True, 'items': results, 'searched_roots': searched, 'complete': complete and not skipped,
            'skipped': skipped[:10], 'examined': count,
            'message': f'Найдено: {len(results)}. Поиск ограничен перечисленными папками.'}
