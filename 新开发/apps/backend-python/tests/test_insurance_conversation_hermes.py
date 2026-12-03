"""Restart coverage using the public HTTP surface and a pinned native Hermes store."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event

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
