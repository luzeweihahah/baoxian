"""Restart coverage using the public HTTP surface and a pinned native Hermes store."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from threading import Barrier, Event, Thread
from unittest.mock import patch

import httpx
import uvicorn
from fastapi.testclient import TestClient

from baoxian_api.agent_runtime.conversation_host import HermesSessions, conversation_runner
from baoxian_api.app import create_app
from baoxian_api.illustration_chat import provider_config_from_env
from baoxian_api.insurance_conversation import ConversationService
from test_hermes_host import loopback_model
from test_insurance_conversation import KEY, Products, lookup, read


def _call(call_id, name, arguments):
    return 200, {'tool_calls': [{'id': call_id, 'type': 'function',
                                 'function': {'name': name, 'arguments': json.dumps(arguments)}}]}


@unittest.skipUnless(os.getenv('BAOXIAN_HERMES_SMOKE') == '1', 'requires pinned Hermes')
class InsuranceHermesTest(unittest.TestCase):
    def test_migrated_embedded_turns_keep_failure_dumps_in_each_tenant_home(self):
        # Hermes retains process-wide log and SQLite handles on Windows.
        with tempfile.TemporaryDirectory() as temporary:
            command, env = self.command(Path(temporary), 'MIGRATED', '', None)
            env['HERMES_HOME'] = str(Path(temporary) / 'shared-api-home')
            result = subprocess.run(command, env=env, capture_output=True, encoding='utf-8', timeout=150)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            print(result.stdout.strip())

    def verify_migrated_embedded_turns(self, root):
        from hermes_constants import get_hermes_home, set_hermes_home_override
        from baoxian_api.client_credentials import ClientCredentials
        from baoxian_api.insurance_conversation_migrate import migrate_local
        from baoxian_api.main import build_from_env

        def reply(body):
            if 'failure marker' in json.dumps(body.get('messages', [])[-1:]):
                return 400, {'error': {'message': 'controlled failure'}}
            return 200, {'content': 'synthetic answer'}

        with loopback_model(reply) as (port, requests):
            root = root.resolve()
            shared = root / 'shared-api-home'
            shared.mkdir()
            profiles, sessions, auth, original_turns = {}, {}, {}, {}
            credentials = ClientCredentials(root / 'clients.sqlite3')
            provider = root / 'provider.json'
            provider.write_text(json.dumps(dict(provider='custom', api_mode='chat_completions',
                base_url=f'http://127.0.0.1:{port}/v1', model='baoxian-loopback',
                api_key='loopback-fake-key', max_iterations=4, run_budget_seconds=20)))
            for index, tenant in enumerate(('a', 'b'), start=1):
                directory = root / tenant
                home = directory / 'hermes-home'
                home.mkdir(parents=True)
                (home / 'config.yaml').write_text(
                    "tools:\n  tool_search:\n    enabled: 'off'\nmodel:\n  context_length: 65536\n"
                    "auxiliary:\n  title_generation:\n    enabled: false\n", encoding='utf-8')
                (directory / 'provider.json').write_bytes(provider.read_bytes())
                original = self.request(directory, 'POST', '/api/insurance/chat',
                                        dict(request_id='initial', message=f'legacy history {tenant}'))
                self.assertEqual(original['code'], 200, original)
                cid = original['body']['conversation_id']
                sessions[tenant], original_turns[tenant] = cid, original['body']
                runtime = f'profile-{tenant}'
                profiles[tenant] = dict(directory=tenant, runtime_id=runtime,
                                        gateway_url=f'http://127.0.0.1:{index}', key_env='TEST_GATEWAY_KEY')
                token = credentials.issue(tenant, f'owner-{tenant}', 'web')
                auth[tenant] = {'Authorization': f'Bearer {token}'}
                args = dict(directory=directory, tenant=tenant, runtime=runtime, owner=f'owner-{tenant}')
                before = migrate_local(**args)
                applied = migrate_local(**args, backup=root / f'backup-{tenant}')
                self.assertEqual(before['native_ids'], [cid])
                self.assertEqual(applied['transcript'], before['transcript'])
            profile_file = root / 'profiles.json'
            profile_file.write_text(json.dumps(profiles))
            env = dict(INTERNAL_API_TOKEN='test', DATABASE_URL='mysql://test:test@127.0.0.1:1/test',
                       CRAWL_DATABASE_URL='mysql://test:test@127.0.0.1:1/test', REDIS_URL='redis://127.0.0.1:1',
                       INSURANCE_IDENTITY_DB=str(credentials.path), INSURANCE_HERMES_PROFILES=str(profile_file),
                       ILLUSTRATION_PROVIDER_CONFIG=str(provider), TEST_GATEWAY_KEY='synthetic-key')
            observed_homes = []

            def observe_home(load_config, home):
                run = conversation_runner(load_config, home)

                def observed(*args, **kwargs):
                    before = get_hermes_home()
                    try:
                        return run(*args, **kwargs)
                    finally:
                        observed_homes.append((before, get_hermes_home()))

                return observed

            with socket.socket() as listener:
                listener.bind(('127.0.0.1', 0))
                listener.listen()
                with patch('baoxian_api.agent_runtime.conversation_host.conversation_runner', observe_home):
                    app = build_from_env(env)
                server = uvicorn.Server(uvicorn.Config(app, log_level='critical', lifespan='off'))
                thread = Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
                thread.start()
                url = f'http://127.0.0.1:{listener.getsockname()[1]}'
                try:
                    with httpx.Client(base_url=url, trust_env=False, timeout=35) as client:
                        gate = Barrier(2, timeout=10)

                        def fail(tenant):
                            gate.wait()
                            return client.post('/api/insurance/chat', headers=auth[tenant],
                                               json=dict(request_id='bad', message=f'failure marker {tenant}',
                                                         conversation_id=sessions[tenant]))

                        with ThreadPoolExecutor(max_workers=2) as pool:
                            self.assertEqual([response.status_code for response in pool.map(fail, profiles)], [503, 503])
                        for tenant, cid in sessions.items():
                            response = client.post('/api/insurance/chat', headers=auth[tenant],
                                                   json=dict(request_id='retry', message=f'recovery {tenant}',
                                                             conversation_id=cid))
                            self.assertEqual(response.status_code, 200, response.text)
                            self.assertEqual(response.json()['conversation_id'], cid)
                            history = client.get(f'/api/insurance/conversations/{cid}',
                                                 headers=auth[tenant]).raise_for_status().json()
                            self.assertEqual(history['turns'][0], original_turns[tenant])
                            self.assertEqual([turn['status'] for turn in history['turns']],
                                             ['completed', 'failed', 'completed'])
                finally:
                    server.should_exit = True
                    thread.join(10)
                    self.assertFalse(thread.is_alive())
            self.assertEqual(observed_homes, [(shared, shared)] * 4)
            for tenant, cid in sessions.items():
                home = root / tenant / 'hermes-home'
                dumps = list(home.glob('sessions/request_dump_*.json'))
                relative = [str(path.relative_to(root)) for path in dumps]
                shared_dumps = [str(path.relative_to(root)) for path in shared.glob('sessions/request_dump_*.json')]
                self.assertEqual(len(dumps), 1, dict(tenant=tenant, dumps=relative, shared=shared_dumps))
                dump = json.loads(dumps[0].read_text(encoding='utf-8'))
                self.assertEqual(dump['session_id'], cid)
                messages = json.dumps(dump['request']['body']['messages'], ensure_ascii=False)
                other = 'b' if tenant == 'a' else 'a'
                self.assertIn(f'failure marker {tenant}', messages)
                self.assertIn(f'legacy history {tenant}', messages)
                self.assertNotIn(f'failure marker {other}', messages)
                self.assertNotIn(f'legacy history {other}', messages)
                recovery = next(body for _, _, body in requests if f'recovery {tenant}' in json.dumps(body))
                self.assertIn(f'legacy history {tenant}', json.dumps(recovery))
                self.assertNotIn('failure marker', json.dumps(recovery))
                print(json.dumps(dict(tenant=tenant, native_id=cid, failure_dump=relative[0])))
            self.assertEqual(list(shared.iterdir()), [])

            def broken_config():
                self.assertEqual(get_hermes_home(), root / 'a' / 'hermes-home')
                raise ValueError('controlled configuration exception')

            ambient = root / 'b' / 'hermes-home'
            with set_hermes_home_override(ambient):
                run = conversation_runner(broken_config, root / 'a' / 'hermes-home')
                with self.assertRaisesRegex(ValueError, 'controlled configuration exception'):
                    run('unused', '', sessions['a'], 'unused', 0, ())
                self.assertEqual(get_hermes_home(), ambient)
            self.assertEqual(get_hermes_home(), shared)

    def test_paired_tool_history_survives_restart_and_excludes_failed_turn(self):
        first_args = dict(sex='male', payment_years=1, age=0, annual_premium='2000',
                          scenario='surrender', exit_year=0, years=[0], metrics=['cash_value'])
        replies = [
            _call('calculate-first', 'query_insurance_years', first_args),
            (200, {'content': '1225.52 元，table-A'}),
            _call('failed-switch', 'select_insurance_product', {'product_id': 383}),
            (400, {'error': {'message': 'controlled failure'}}),
            _call('calculate-second', 'query_insurance_years', dict(annual_premium='3000', scenario='surrender',
                                                                  years=[0], metrics=['cash_value'])),
            (200, {'content': '1838.28 元，仍依据 table-A'}),
            (200, {'content': '无历史试算'}),
        ]
        with tempfile.TemporaryDirectory() as temporary, loopback_model(replies) as (port, requests):
            directory = Path(temporary)
            home = directory / 'hermes-home'
            home.mkdir()
            (home / 'config.yaml').write_text(
                "tools:\n  tool_search:\n    enabled: 'off'\nmodel:\n  context_length: 65536\n"
                "auxiliary:\n  title_generation:\n    enabled: false\n", encoding='utf-8')
            provider = directory / 'provider.json'
            provider.write_text(json.dumps(dict(provider='custom', api_mode='chat_completions',
                base_url=f'http://127.0.0.1:{port}/v1', model='baoxian-loopback',
                api_key='loopback-fake-key', max_iterations=4, run_budget_seconds=20)))
            first = self.request(directory, 'STREAM', '/api/insurance/chat',
                                 dict(request_id='one', message='试算并说明依据', product_id=382))
            self.assertEqual(first['code'], 200, first)
            self.assertEqual(first['body']['result']['exit']['amount'], '1225.52')
            self.assertIn('1225.52', first['deltas'])
            session = first['body']['conversation_id']
            failed = self.request(directory, 'POST', '/api/insurance/chat',
                                  dict(request_id='bad', message='失败回合，不应进入历史上下文', conversation_id=session))
            self.assertEqual(failed['code'], 503, failed)
            second = self.request(directory, 'POST', '/api/insurance/chat',
                                  dict(request_id='two', message='改为3000，刚才用的哪张表', conversation_id=session))
            self.assertEqual(second['code'], 200, second)
            self.assertEqual(second['body']['product_id'], 382)
            self.assertEqual(second['body']['result']['exit']['amount'], '1838.28')
            self.assertEqual(second['body']['result']['conditions']['table_key'], KEY)
            fresh = self.request(directory, 'POST', '/api/insurance/chat', dict(request_id='fresh', message='刚才用的哪张表'))
            self.assertEqual(fresh['code'], 200, fresh)
            history = self.request(directory, 'GET', f'/api/insurance/conversations/{session}')
            self.assertEqual([row['status'] for row in history['body']['turns']], ['completed', 'failed', 'completed'])
            self.assertEqual(len({first['pid'], failed['pid'], second['pid'], history['pid']}), 4)
            listed = self.request(directory, 'GET', '/api/insurance/conversations')
            self.assertEqual(listed['code'], 200, listed)
            self.assertIn(session, [row['conversation_id'] for row in listed['body']['items']])
        self.assertEqual(len(requests), 7)
        model_history = requests[4][2]['messages']
        index = next(i for i, row in enumerate(model_history) if row.get('tool_call_id') == 'calculate-first')
        self.assertEqual(model_history[index - 1]['tool_calls'][0]['id'], 'calculate-first')
        self.assertEqual(json.loads(model_history[index - 1]['tool_calls'][0]['function']['arguments']), first_args)
        tool_output = json.loads(model_history[index]['content'])
        self.assertEqual(tool_output['rows'], [{'year': 0, 'cash_value': '1225.5'}])
        self.assertEqual(tool_output['calculation']['cash_value']['basis'],
                         {'input': 'annual_premium', 'amount': '2000', 'table_unit_amount': '1000'})
        self.assertNotIn('failed-switch', json.dumps(model_history))
        self.assertNotIn('失败回合', json.dumps(model_history, ensure_ascii=False))
        self.assertFalse(any(row['role'] == 'tool' for row in requests[-1][2]['messages']))

    def test_process_exit_recovers_running_request_as_interrupted(self):
        payload = dict(request_id='killed', message='这一轮在执行时被中止')
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            command, env = self.command(directory, 'POST', '/api/insurance/chat', payload)
            env['BAOXIAN_TEST_WAIT_FOR_EXIT'] = '1'
            process = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                deadline = time.monotonic() + 15
                while not (directory / 'running').exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue((directory / 'running').exists(), '子进程未进入回合执行')
                running = self.request(directory, 'POST', '/api/insurance/chat', payload)
                self.assertEqual((running['code'], running['body']['status']), (202, 'running'))
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=10)
            session = running['body']['conversation_id']
            history = self.request(directory, 'GET', f'/api/insurance/conversations/{session}')
            self.assertEqual([turn['status'] for turn in history['body']['turns']], ['interrupted'])
            replay = self.request(directory, 'POST', '/api/insurance/chat', payload)
            self.assertEqual(replay['code'], 503)
            self.assertEqual(replay['body']['turn_id'], running['body']['turn_id'])

    @staticmethod
    def command(directory, method, route, data):
        backend = str(Path(__file__).resolve().parents[1])
        env = dict(os.environ, HERMES_HOME=str(directory / 'hermes-home'), HERMES_DISABLE_LAZY_INSTALLS='1')
        env['PYTHONPATH'] = os.pathsep.join(filter(None, (backend, env.get('PYTHONPATH'))))
        return [sys.executable, '-B', '-X', 'utf8', str(Path(__file__).resolve()),
                str(directory), method, route, json.dumps(data)], env

    def request(self, directory, method, route, data=None):
        command, env = self.command(directory, method, route, data)
        result = subprocess.run(command, env=env, capture_output=True, encoding='utf-8', timeout=40)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout.splitlines()[-1])


if __name__ == '__main__':
    directory, method, route, data = sys.argv[1:]
    root = Path(directory)
    if method == 'MIGRATED':
        InsuranceHermesTest().verify_migrated_embedded_turns(root)
        sys.exit(0)
    config = provider_config_from_env({'ILLUSTRATION_PROVIDER_CONFIG': str(root / 'provider.json')})

    def wait_for_exit(*_):
        (root / 'running').touch()
        Event().wait(30)
        raise TimeoutError('test process was not stopped')

    runner = wait_for_exit if os.getenv('BAOXIAN_TEST_WAIT_FOR_EXIT') == '1' else conversation_runner(config, root / 'hermes-home')
    service = ConversationService(root, runner, HermesSessions(root / 'hermes-home'))
    app = create_app(internal_api_token='test', product_service=Products(),
                     illustration_reader=read, illustration_lookup=lookup, conversation_service=service)
    client = TestClient(app, headers={'Authorization': 'Bearer test'})
    if method == 'STREAM':
        response = client.post(route, headers={'Accept': 'text/event-stream'}, json=json.loads(data))
        frames = [frame.splitlines() for frame in response.text.split('\n\n') if frame.startswith('event:')]
        result = json.loads(frames[-1][1].removeprefix('data: '))
        deltas = ''.join(json.loads(frame[1].removeprefix('data: '))['text']
                         for frame in frames if frame[0] == 'event: delta')
        print(json.dumps(dict(pid=os.getpid(), code=result['status'], body=result['body'], deltas=deltas)))
    else:
        response = client.request(method, route, json=json.loads(data))
        print(json.dumps(dict(pid=os.getpid(), code=response.status_code, body=response.json())))
