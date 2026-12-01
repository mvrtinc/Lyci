import json
from pathlib import Path
import tempfile
from unittest.mock import Mock

import pytest

from core.system_tools import SystemController
from core.task_files import search_files


@pytest.fixture
def workspace():
    base = Path.cwd() / 'build'
    base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='lyci-file-test-', dir=base) as folder:
        yield Path(folder)


def test_new_file_readback_and_confirmed_edit_preserve_backup(workspace):
    controller = SystemController(workspace / 'aliases.json', confirm_callback=lambda *args: True)
    path = workspace / 'сайт/index.html'
    first = controller.write_file(str(path), '<html>Первый текст</html>')
    assert first['ok'] and first['sha256'] == controller.read_file(str(path))['sha256']
    updated = controller.write_file(str(path), '<html>Новый текст</html>', first['sha256'])
    assert updated['ok']
    assert Path(updated['backup']).read_text(encoding='utf-8') == '<html>Первый текст</html>'
    assert path.read_text(encoding='utf-8') == '<html>Новый текст</html>'


def test_stale_hash_and_denied_edit_do_not_change_file(workspace):
    prompt = Mock(return_value=False)
    controller = SystemController(workspace / 'aliases.json', confirm_callback=prompt)
    path = workspace / 'note.txt'
    path.write_text('original', encoding='utf-8')
    assert not controller.write_file(str(path), 'replacement', 'wrong')['ok']
    assert not prompt.called
    original = controller.read_file(str(path))
    assert controller.write_file(str(path), 'replacement', original['sha256'])['denied']
    assert path.read_text(encoding='utf-8') == 'original'
    assert not list(workspace.glob('*.bak'))


def test_verifier_rejects_placeholder_and_missing_local_asset(workspace):
    controller = SystemController(workspace / 'aliases.json')
    path = workspace / 'index.html'
    path.write_text('<html><head><title>Test</title></head><body><img src="missing.png"></body></html>', encoding='utf-8')
    result = controller.verify_file(str(path), detailed=True, animated=True)
    assert not result['ok'] and len(result['errors']) == 3


def test_search_reports_unicode_matches_scope_and_truncation(workspace):
    folder = workspace / 'Документы'
    folder.mkdir()
    path = folder / 'Дневник УП.04 (2026-2027) ТЕСТОВЫЙ_ФИНАЛ.docx'
    path.touch()
    found = search_files('Дневник УП.04 ТЕСТОВЫЙ_ФИНАЛ', [workspace])
    assert found['items'] == [str(path)]
    assert found['complete'] and found['searched_roots'] == [str(workspace)]
    assert not search_files('Дневник', [workspace], max_entries=1)['complete']


def test_sensitive_file_is_not_passed_to_model(workspace):
    controller = SystemController(workspace / 'aliases.json')
    path = workspace / 'secret.txt'
    path.write_text('password = example-sensitive-value', encoding='utf-8')
    result = controller.read_file(str(path))
    assert not result['ok'] and 'content' not in result


def test_store_app_is_found_and_launch_requested_without_browser(workspace, monkeypatch):
    controller = SystemController(workspace / 'aliases.json')
    monkeypatch.setattr('core.system_tools.shutil.which', lambda name: None)
    monkeypatch.setattr('core.system_tools.subprocess.run', lambda *a, **k: Mock(stdout=json.dumps([{'Name': 'ChatGPT', 'AppID': 'OpenAI.ChatGPT!App'}])))
    opened = []

    def start(target):
        if target == 'ChatGPT':
            raise OSError('not a file association')
        opened.append(target)

    monkeypatch.setattr('core.system_tools.os.startfile', start, raising=False)
    assert controller.launch_app('ChatGPT')['ok']
    assert opened == ['shell:AppsFolder\\OpenAI.ChatGPT!App']


def test_ambiguous_apps_are_not_launched(workspace, monkeypatch):
    controller = SystemController(workspace / 'aliases.json')
    monkeypatch.setattr('core.system_tools.shutil.which', lambda name: None)
    monkeypatch.setattr(controller, 'find_apps', lambda name: {'ok': True, 'items': [{'name': 'Editor A'}, {'name': 'Editor B'}]})
    monkeypatch.setattr('core.system_tools.os.startfile', Mock(side_effect=OSError('not found')), raising=False)
    result = controller.launch_app('Editor')
    assert not result['ok'] and len(result['candidates']) == 2
