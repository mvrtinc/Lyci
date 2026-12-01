"""Verify multi-step task execution through the source/frozen HTTP backend.

Usage: python scripts/verify_three_layer_memory.py PATH_TO_BACKEND
LYCI_TEST_DATABASE_URL supplies the test server. All model calls stay on localhost;
the microphone, TTS, system tools and cloud fallback are disabled.
"""
from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
import urllib.request
from uuid import uuid4

import asyncpg
import yaml

ROOT = Path(__file__).resolve().parents[1]


async def verify(backend: Path, dsn: str):
    schema = 'lyci_task_http_' + uuid4().hex
    admin = await asyncpg.connect(dsn)
    process = None
    model = None
    prompts, summaries = [], []
    planner_calls = 0
    workspace = None
    page = '<!doctype html><html lang="ru"><head><title>Lyci</title><style>@keyframes fade{from{opacity:0}to{opacity:1}} @keyframes slide{from{transform:translateY(8px)}to{transform:translateY(0)}} section{animation:fade 1s,slide 1s}</style></head><body>' + ''.join('<section><h2>' + title + '</h2><p>' + ('Текущий диалог, эпизоды pgvector и важные факты SQL сохраняются раздельно. ' * 8) + '</p></section>' for title in ('Архитектура','Память','Инструменты','Ограничения')) + '</body></html>'
    vector = [1.] + [0.] * 383
    old_episode, fact, new_episode = 'MEMORY_PAST_EPISODE', 'MEMORY_DEEP_FACT', 'MEMORY_NEW_EPISODE'

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            nonlocal planner_calls
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if self.path.endswith('/embeddings'):
                inputs = body['input']
                inputs = inputs if isinstance(inputs, list) else [inputs]
                result = {'data': [{'index': i, 'embedding': vector} for i in range(len(inputs))]}
            else:
                system, user = body['messages'][0]['content'], body['messages'][-1]['content']
                if body.get('model') == 'host-check' or 'FACT_CHECK' in system:
                    content = []
                elif 'EPISODE_CHECK' in system:
                    summaries.append(user)
                    content = {'summary': new_episode, 'importance': .9, 'goal_ids': []}
                elif 'Проверь готовый результат' in system:
                    assert 'artifacts' in user
                    content = {'accepted': True, 'missing': []}
                else:
                    prompts.append(user)
                    planner_calls += 1
                    if planner_calls == 1:
                        content = {'status':'act','action_type':'create_dir','params':{'path':str(workspace/'site')}}
                    elif planner_calls == 2:
                        content = {'status':'act','action_type':'write_file','params':{'path':str(workspace/'site/index.html'),'content':page}}
                    elif planner_calls == 4:
                        content = {'status':'act','action_type':'search_files','params':{'query':'Дневник УП','root':str(workspace)}}
                    else:
                        content = {'status':'done','summary':'Поручение выполнено'}
                result = {'choices': [{'message': {'role': 'assistant', 'content': json.dumps(content, ensure_ascii=False)}}]}
            payload = json.dumps(result, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    try:
        await admin.execute(f'CREATE SCHEMA "{schema}"')
        await admin.execute(f'SET search_path TO "{schema}",public')
        sql = (ROOT / 'proactive_assistant/db/schema.sql').read_text(encoding='utf-8')
        sql = re.sub(r'^CREATE EXTENSION[^\n]*\n', '', sql, flags=re.M)
        sql = '\n'.join(line for line in sql.splitlines() if not line.startswith('\\')).replace(':vec_dim', '384')
        await admin.execute(sql)
        await admin.execute('INSERT INTO users(id) VALUES(1),(2)')
        await admin.execute("INSERT INTO memory_facts(user_id,fact,fact_norm,confidence,embedding) VALUES(1,$1,$1,.9,$2::vector),(2,'OTHER_USER_FACT','other',.9,$2::vector)", fact, json.dumps(vector))
        await admin.execute("INSERT INTO episodes(user_id,summary,embedding) VALUES(1,$1,$2::vector),(2,'OTHER_USER_EPISODE',$2::vector)", old_episode, json.dumps(vector))
        url = urlsplit(dsn)
        query = dict(parse_qsl(url.query))
        query['search_path'] = schema + ',public'
        isolated = urlunsplit((url.scheme, url.netloc, url.path, urlencode(query), url.fragment))
        model = ThreadingHTTPServer(('127.0.0.1', 0), Model)
        model.daemon_threads = True
        threading.Thread(target=model.serve_forever, daemon=True).start()
        endpoint = f'http://127.0.0.1:{model.server_port}/v1'
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with tempfile.TemporaryDirectory(prefix='lyci-task-http-', dir=ROOT/'build') as folder:
            profile = Path(folder)
            workspace = profile/'workspace'
            workspace.mkdir()
            (workspace/'Дневник УП.docx').touch()
            runtime_file = profile / 'runtime.json'
            settings = yaml.safe_load((ROOT / 'proactive_assistant/config/settings.yaml').read_text(encoding='utf-8'))
            provider = {'provider': 'openai', 'base_url': endpoint, 'api_key_env': '', 'model': 'memory-check', 'max_retries': 1}
            settings.update(database={'dsn': isolated}, llm={'main': provider, 'cheap': provider},
                            embedding={**provider, 'dimensions': 384}, scheduler={})
            # An existing profile without the new setting must get the tested default.
            settings['memory'].pop('read_mode', None)
            settings['prompts']['fact_extraction'] = 'FACT_CHECK'
            settings['prompts']['episode_summary'] = 'EPISODE_CHECK'
            (profile / 'proactive').mkdir()
            (profile / 'proactive/settings.yaml').write_text(yaml.safe_dump(settings, allow_unicode=True), encoding='utf-8')
            (profile / 'config.json').write_text(json.dumps({'assistant_database_url': isolated, 'llm_provider': 'qwen',
                'qwen_base_url': endpoint, 'qwen_api_key': 'local-test', 'model': 'host-check',
                'llama_autostart': False, 'fallback_enabled': False, 'realtime_enabled': False, 'tts_enabled': False,
                'file_tools_enabled': False, 'system_tools_enabled': True, 'web_tools_enabled': False,
                'scenarios_enabled': False}), encoding='utf-8')
            env = {k: v for k, v in os.environ.items() if k not in {'ASSISTANT_DATABASE_URL', 'LYCI_TOKEN',
                'QWEN_API_KEY', 'QWEN_BASE_URL', 'OPENAI_COMPAT_API_KEY', 'OPENAI_COMPAT_BASE_URL', 'GIGACHAT_API_KEY'}}
            env.update(LYCI_DATA_DIR=folder, LYCI_RUNTIME_FILE=str(runtime_file), LYCI_PORT='8893',
                       HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', SDL_AUDIODRIVER='dummy')
            with tempfile.TemporaryFile(mode='w+b') as console:
                runtime = {}

                def request(path, body=None):
                    req = urllib.request.Request(runtime['url'] + path,
                        data=None if body is None else json.dumps(body).encode(),
                        headers={'X-Lyci-Token': runtime['token'], 'Content-Type': 'application/json'})
                    with opener.open(req, timeout=60) as response:
                        return json.load(response)

                async def start():
                    nonlocal process, runtime
                    command = [sys.executable, str(backend)] if backend.suffix == '.py' else [str(backend)]
                    process = subprocess.Popen(command, cwd=backend.parent, env=env, stdin=subprocess.DEVNULL,
                                               stdout=console, stderr=subprocess.STDOUT)
                    deadline = time.monotonic() + 120
                    while time.monotonic() < deadline:
                        assert process.poll() is None, 'Backend exited before ready'
                        try:
                            runtime = json.loads(runtime_file.read_text(encoding='utf-8'))
                            health = await asyncio.to_thread(request, '/api/health')
                            if runtime['pid'] == process.pid and health['proactive']['enabled'] and health['database']['connected']:
                                return
                        except (OSError, ValueError):
                            pass
                        await asyncio.sleep(.25)
                    raise TimeoutError('Memory backend startup')

                async def stop():
                    assert (await asyncio.to_thread(request, '/api/shutdown', {}))['ok']
                    assert await asyncio.to_thread(process.wait, 45) == 0

                try:
                    await start()
                    identifier = str(uuid4())
                    goal = 'Создай подробный технический сайт с анимациями в папке ' + str(workspace/'site')
                    result = await asyncio.to_thread(request, '/api/chat/turn', {'text':goal,'request_id':identifier})
                    assert result['state'] == 'completed' and 'проверила' in result['reply'], result
                    assert (workspace/'site/index.html').read_text(encoding='utf-8') == page
                    rows = await admin.fetch('SELECT action_type,state,correlation_id FROM action_runs WHERE correlation_id=$1',identifier)
                    assert len(rows)>=5 and all(row['state']=='completed' for row in rows), rows
                    assert any(row['action_type']=='write_file' for row in rows)
                    assert any(row['action_type']=='verify_file' for row in rows)
                    continuation = await asyncio.to_thread(request,'/api/chat/turn',{'text':'продолжай','request_id':str(uuid4())})
                    assert 'незавершённого поручения нет' in continuation['reply'] and planner_calls==3
                    lookup = await asyncio.to_thread(request,'/api/chat/turn',{'text':'найди файл Дневник УП','request_id':str(uuid4())})
                    assert 'Проверенные папки' in lookup['reply'] and planner_calls==5
                    await stop()
                    await start()
                    assert planner_calls==5
                    await stop()
                except Exception:
                    console.flush()
                    console.seek(0)
                    diagnostic = Path(tempfile.gettempdir()) / ('lyci-memory-http-' + uuid4().hex + '.log')
                    diagnostic.write_bytes(console.read())
                    print('Private backend diagnostic:', diagnostic, flush=True)
                    raise
                finally:
                    if process is not None and process.poll() is None:
                        process.terminate()
                        await asyncio.to_thread(process.wait, 20)
        print('PASS: multi-step HTTP task, actual HTML write/readback/requirements review, correlated action audit, file search, no replay after completion or restart; no hardware/cloud calls')
    finally:
        if model is not None:
            model.shutdown()
            model.server_close()
        assert schema.startswith('lyci_task_http_')
        await admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await admin.close()


if __name__ == '__main__':
    asyncio.run(verify(Path(sys.argv[1]).resolve(strict=True), os.environ['LYCI_TEST_DATABASE_URL']))
