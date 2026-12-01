import asyncio
from pathlib import Path
import tempfile

import pytest

from assistant.task_execution import TaskExecutor, task_request
from assistant.tools.registry import ToolRegistry, ToolSpec
from core.system_tools import SystemController
from conftest import FakePool, make_cfg as original_cfg


def make_cfg(**kwargs):
    kwargs.setdefault('task_review_enabled', False)
    return original_cfg(**kwargs)


class Planner:
    def __init__(self, decisions):
        self.decisions = iter(decisions)
        self.prompts = []

    async def chat_json(self, system, user, **kwargs):
        self.prompts.append(user)
        return next(self.decisions)


def act(name, **params):
    return {'status': 'act', 'action_type': name, 'params': params}


@pytest.fixture
def workspace():
    base = Path.cwd() / 'build'
    base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='lyci-task-test-', dir=base) as folder:
        yield Path(folder)


def toolset(workspace):
    controller = SystemController(workspace / 'aliases.json', confirm_callback=lambda *args: False)
    registry = ToolRegistry(FakePool())
    for name, fn in [('create_dir', controller.create_dir), ('write_file', controller.write_file),
                     ('read_file', controller.read_file), ('verify_file', controller.verify_file)]:
        async def call(params, fn=fn):
            return await asyncio.to_thread(fn, **{k: v for k, v in params.items() if k != 'user_id'})
        registry.register(ToolSpec(name=name, description=name, fn=call))

    async def run(name, params):
        return await registry.run(user_id=1, action_type=name, params=params,
            autonomy_level=3, risk_action_types=(), mode='do_and_notify')
    return registry, run


@pytest.mark.asyncio
async def test_folder_is_not_completion_and_file_is_written_and_checked(workspace):
    tools, run = toolset(workspace)
    path = workspace / 'site/index.html'
    page = '<html><head><title>Lyci</title></head><body><main>Сайт Lyci</main></body></html>'
    llm = Planner([act('create_dir', path=str(path.parent)), {'status': 'done'},
        act('write_file', path=str(path), content=page), {'status': 'done', 'summary': 'Готово'}])
    result = await TaskExecutor(make_cfg(), llm, tools, user_id=1).execute('Создай сайт', '', run)
    assert result.status == 'done' and path.read_text(encoding='utf-8') == page
    assert 'completion_check' in str(result.steps)
    assert any(step['action'] == 'verify_file' and step['ok'] for step in result.steps)
    assert str(path) in result.reply and 'Визуальная проверка' in result.reply


@pytest.mark.asyncio
async def test_placeholder_cannot_be_reported_as_completed(workspace):
    tools, run = toolset(workspace)
    path = workspace / 'index.html'
    llm = Planner([act('write_file', path=str(path), content='<h1>Потом доделаю</h1>'), {'status': 'done'}, {'status': 'blocked', 'summary': 'Не удалось дополнить сайт'}])
    result = await TaskExecutor(make_cfg(), llm, tools, user_id=1).execute('Создай подробный сайт с анимациями', '', run)
    assert result.status == 'blocked' and 'не завершено' in result.reply
    assert any(step['action'] == 'verify_file' and not step['ok'] for step in result.steps)


@pytest.mark.asyncio
async def test_repeated_action_is_not_run_twice(workspace):
    tools, run = toolset(workspace)
    step = act('create_dir', path=str(workspace / 'folder'))
    result = await TaskExecutor(make_cfg(), Planner([step, step]), tools, user_id=1).execute('Создай папку', '', run)
    assert result.status == 'blocked' and len(result.steps) == 1


@pytest.mark.asyncio
async def test_cancel_after_model_call_prevents_tool(workspace):
    tools, run = toolset(workspace)
    cancel = False

    class Cancelled(Exception):
        pass

    def guard():
        if cancel:
            raise Cancelled()

    class Model:
        async def chat_json(self, *args, **kwargs):
            nonlocal cancel
            cancel = True
            return act('create_dir', path=str(workspace / 'never'))

    with pytest.raises(Cancelled):
        await TaskExecutor(make_cfg(), Model(), tools, user_id=1, guard=guard).execute('Создай папку', '', run)
    assert not (workspace / 'never').exists()


@pytest.mark.asyncio
async def test_unknown_action_stops_and_step_limit_is_honest(workspace):
    tools, run = toolset(workspace)
    result = await TaskExecutor(make_cfg(), Planner([act('invented')]), tools, user_id=1).execute('Создай сайт', '', run)
    assert result.status == 'blocked'
    result = await TaskExecutor(make_cfg(task_max_steps=1), Planner([act('create_dir', path=str(workspace / 'folder'))]), tools, user_id=1).execute('Создай сайт', '', run)
    assert result.status == 'limit' and 'не завершено' in result.reply


@pytest.mark.asyncio
async def test_hitl_stops_loop_without_executing_or_repeating_action(workspace):
    tools, _ = toolset(workspace)
    calls = []

    async def approval(name, params):
        calls.append(name)
        return {'requires_hitl': True, 'ok': False, 'reason': 'approve'}

    result = await TaskExecutor(make_cfg(), Planner([act('write_file', path='file', content='new')]), tools, user_id=1).execute('Создай файл', '', approval)
    assert result.status == 'approval' and calls == ['write_file']


@pytest.mark.parametrize('text,previous,expected', [('создай сайт с анимациями', '', True), ('приступай', 'создай сайт', True),
    ('этот сайт должен иметь подробную информацию', 'создай сайт', True), ('Как открыть папку?', '', False),
    ('расскажи подробнее', '', False), ('напиши стих', '', False), ('открой ChatGPT', '', True), ('когда умер Пушкин', '', True)])
def test_real_dialogue_intents(text, previous, expected):
    assert task_request(text, previous) is expected


@pytest.mark.asyncio
async def test_requirements_review_sees_disk_content_and_can_reject(workspace):
    tools, run = toolset(workspace)
    path = workspace / 'note.txt'
    llm = Planner([act('write_file', path=str(path), content='one item'), {'status': 'done'},
        {'accepted': False, 'missing': ['Нет второго пункта']}, {'status': 'blocked', 'summary': 'Не исправлено'}])
    result = await TaskExecutor(make_cfg(task_review_enabled=True), llm, tools, user_id=1).execute('Создай файл с двумя пунктами', '', run)
    assert result.status == 'blocked'
    assert 'one item' in llm.prompts[2]
    assert any(step['action'] == 'requirements_review' and not step['ok'] for step in result.steps)


@pytest.mark.asyncio
async def test_file_tampering_after_write_is_not_reported_as_success(workspace):
    tools, run = toolset(workspace)
    path = workspace / 'note.txt'
    class Model(Planner):
        async def chat_json(self, *args, **kwargs):
            if self.prompts:
                path.write_text('external change', encoding='utf-8')
            return await super().chat_json(*args, **kwargs)
    llm = Model([act('write_file', path=str(path), content='original'), {'status': 'done'}, {'status': 'blocked'}])
    result = await TaskExecutor(make_cfg(), llm, tools, user_id=1).execute('Создай файл', '', run)
    assert result.status == 'blocked' and path.read_text(encoding='utf-8') == 'external change'


@pytest.mark.asyncio
async def test_listing_is_not_opening_and_empty_search_is_not_a_source(workspace):
    tools, _ = toolset(workspace)
    tools.register(ToolSpec('find_apps', 'find', {}, None))
    tools.register(ToolSpec('web_search', 'search', {}, None))
    async def run(name, params):
        return {'ok': True, 'result': {'ok': True, 'items': [], 'results': []}}
    for goal, action in [('Открой ChatGPT', 'find_apps'), ('Когда умер поэт?', 'web_search')]:
        llm = Planner([act(action, query='test'), {'status': 'done'}, {'status': 'blocked'}])
        result = await TaskExecutor(make_cfg(), llm, tools, user_id=1).execute(goal, '', run)
        assert result.status == 'blocked'
