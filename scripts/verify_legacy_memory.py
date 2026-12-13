"""Verify read-only legacy adapters through a real source/frozen HTTP backend.

Usage: python scripts/verify_legacy_memory.py PATH_TO_BACKEND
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


async def verify(backend: Path, dsn: str, *, use_archive=False):
    schema = 'lyci_legacy_http_' + uuid4().hex
    admin = await asyncpg.connect(dsn)
    process = None
    model = None
    prompts, summaries = [], []
    vector = [1.] + [0.] * 383
    old_episode, fact, new_episode = 'MEMORY_PAST_EPISODE', 'MEMORY_DEEP_FACT', 'MEMORY_NEW_EPISODE'

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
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
                else:
                    prompts.append(user)
                    content = {'mode': 'do_and_notify', 'action_type': 'answer', 'params': {},
                               'user_message': f'Контрольный ответ номер {len(prompts)}.',
                               'understanding': 'Проверка памяти', 'rationale': 'Ответить', 'goal_ids': []}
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
        with tempfile.TemporaryDirectory(prefix='lyci-three-layer-') as folder:
            profile = Path(folder)
            runtime_file = profile / 'runtime.json'
            settings = yaml.safe_load((ROOT / 'proactive_assistant/config/settings.yaml').read_text(encoding='utf-8'))
            provider = {'provider': 'openai', 'base_url': endpoint, 'api_key_env': '', 'model': 'memory-check', 'max_retries': 1}
            settings.update(database={'dsn': isolated}, llm={'main': provider, 'cheap': provider},
                            embedding={**provider, 'dimensions': 384}, scheduler={})
            # An existing profile without the new setting must get the tested default.
            settings['memory'].pop('read_mode', None)
            settings['prompts']['fact_extraction'] = 'FACT_CHECK'
            settings['prompts']['episode_summary'] = 'EPISODE_CHECK'
            (profile / 'memory_system/data').mkdir(parents=True)
            (profile / 'memory_system/data/wiki.json').write_text(json.dumps([{'id':'old-wiki','text':'Lyci LEGACY_WIKI_MARKER','confidence':.99,'source':'dialogue'}]),encoding='utf-8')
            graph={'directed':True,'multigraph':False,'graph':{},'nodes':[{'id':'g','text':'Lyci graph','frequency':10,'embedding':vector}],'edges':[]}
            graph_path=profile / 'memory_system/data/graph.json'
            graph_path.write_text(json.dumps(graph),encoding='utf-8')
            graph_before=graph_path.read_bytes()
            archive_before = None
            if use_archive:
                sys.path.insert(0, str(ROOT / 'proactive_assistant/src'))
                from assistant.memory.legacy import LegacyMemoryAdapter, export_legacy_snapshot
                from assistant.memory.archive import make_plan, import_plan
                exported = profile / 'seed-legacy.zip'
                export_legacy_snapshot(LegacyMemoryAdapter.from_profile(profile), 1, exported)
                archive_path = profile / 'memory_archive.sqlite3'
                import_plan(archive_path, make_plan([exported]), [exported])
                archive_before = archive_path.read_bytes()
                (profile / 'memory_system/data/wiki.json').write_text(json.dumps(
                    [{'id':'changed','text':'Lyci AFTER_ARCHIVE_ONLY_FILE'}]), encoding='utf-8')
            settings['memory']['legacy_read_mode']='shadow'
            (profile / 'proactive').mkdir()
            (profile / 'proactive/settings.yaml').write_text(yaml.safe_dump(settings, allow_unicode=True), encoding='utf-8')
            (profile / 'config.json').write_text(json.dumps({'assistant_database_url': isolated, 'llm_provider': 'qwen',
                'qwen_base_url': endpoint, 'qwen_api_key': 'local-test', 'model': 'host-check',
                'llama_autostart': False, 'fallback_enabled': False, 'realtime_enabled': False, 'tts_enabled': False,
                'file_tools_enabled': False, 'system_tools_enabled': False, 'web_tools_enabled': False,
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
                    result = await asyncio.to_thread(request, '/api/chat/turn', {'text': 'Расскажи о тестовом проекте Lyci.', 'request_id': str(uuid4())})
                    assert result['reply'] == 'Контрольный ответ номер 1.'
                    assert fact in prompts[0] and old_episode in prompts[0]
                    assert 'LEGACY_WIKI_MARKER' not in prompts[0]
                    assert graph_path.read_bytes()==graph_before
                    if use_archive:
                        assert archive_path.read_bytes() == archive_before
                        assert all('AFTER_ARCHIVE_ONLY_FILE' not in prompt for prompt in prompts)
                    assert 'user: Расскажи' in prompts[0]  # Dialogue is already active at retrieval.
                    assert 'OTHER_USER' not in prompts[0]
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline:
                        if await admin.fetchval('SELECT count(*) FROM episodes WHERE user_id=1 AND summary=$1', new_episode):
                            break
                        await asyncio.sleep(.1)
                    else:
                        raise AssertionError('Full exchange was not stored')
                    assert summaries and 'assistant: Контрольный ответ номер 1.' in summaries[0]
                    await stop()
                    settings['memory']['legacy_read_mode']='unified'
                    (profile / 'proactive/settings.yaml').write_text(yaml.safe_dump(settings,allow_unicode=True),encoding='utf-8')
                    await start()
                    result = await asyncio.to_thread(request, '/api/chat/turn', {'text': 'Расскажи о памяти Lyci', 'request_id': str(uuid4())})
                    assert result['reply'] == 'Контрольный ответ номер 2.', (result, len(prompts))
                    assert new_episode in prompts[1] and 'OTHER_USER' not in prompts[1]
                    assert 'LEGACY_WIKI_MARKER' in prompts[1]
                    assert 'непроверенные сведения' in prompts[1]
                    assert fact in prompts[1] and graph_path.read_bytes()==graph_before
                    if use_archive:
                        assert archive_path.read_bytes() == archive_before
                        assert 'AFTER_ARCHIVE_ONLY_FILE' not in prompts[1]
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
        if use_archive:
            print('PASS: imported SQLite archive selected over changed legacy files; archive bytes unchanged across reads/restart; isolated user')
        print('PASS: frozen/source legacy shadow excludes archive, unified includes labelled evidence beside PG facts, graph bytes unchanged across reads/restart, user isolation; no hardware/cloud calls')
    finally:
        if model is not None:
            model.shutdown()
            model.server_close()
        assert schema.startswith('lyci_legacy_http_')
        await admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await admin.close()


if __name__ == '__main__':
    asyncio.run(verify(Path(sys.argv[1]).resolve(strict=True), os.environ['LYCI_TEST_DATABASE_URL']))
