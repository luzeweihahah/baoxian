"""Opt-in public API test using the pinned native Gateway and a loopback provider."""

from contextlib import closing, contextmanager
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest

from fastapi.testclient import TestClient

from baoxian_api.agent_runtime.gateway_client import GatewayClient, GatewayRefusal
from baoxian_api.app import create_app
from baoxian_api.insurance_gateway import GatewayConversationService
from test_insurance_conversation import Products, lookup, read
from test_illustration import KEY


_BACKEND = Path(__file__).resolve().parents[1]
_SPEC = spec_from_file_location('gateway_probe', _BACKEND.parents[1] / 'scripts/hermes-gateway-native-probe.py')
_PROBE = module_from_spec(_SPEC)
_SPEC.loader.exec_module(_PROBE)
_SOURCE = os.environ.get('BAOXIAN_TEST_HERMES_SOURCE')
_DEPS = os.environ.get('BAOXIAN_TEST_HERMES_DEPS')

_PLUGIN = """
import asyncio
import json
from pathlib import Path
import httpx
from baoxian_api.agent_runtime.insurance_plugin import InsurancePlugin
from baoxian_api.conversation_crawl import ConversationCrawlTasks
from baoxian_api.insurance_gateway import GatewayReceipts
from test_conversation_materials import MaterialDocuments, MaterialProducts
from test_insurance_conversation import lookup, read

def task_api(request):
    assert request.headers['Authorization'] == 'Bearer fixture-crawl'
    if request.method == 'POST' and request.url.path == '/api/crawl-tasks':
        assert json.loads(request.content) == dict(type='company_documents', companyId=7, productIds=[382])
        return httpx.Response(202, json=dict(id=56, type='company_documents', status='queued'))
    assert request.method == 'GET' and request.url.path == '/api/crawl-tasks/56'
    return httpx.Response(200, json=dict(id=56, type='company_documents', status='completed', readCount=4))

def register(ctx):
    home = Path(__file__).parents[2]
    tasks = ConversationCrawlTasks('http://127.0.0.1:3001', 'fixture-crawl', transport=httpx.MockTransport(task_api))
    InsurancePlugin(GatewayReceipts(home.parent), home, MaterialProducts(),
                    lambda product_id: asyncio.run(read(product_id)), lookup, crawl_tasks=tasks,
                    documents=MaterialDocuments()).register(ctx)
"""


class InsuranceModel(_PROBE.ModelRequest):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if 'model' not in body:
            self.send_error(404)
            return
        messages = body.get('messages', [])
        users = [str(m['content']) for m in messages if m['role'] == 'user']
        latest = users[-1] if users else ''
        marks = ('first', 'follow', 'hold-a', 'hold-b', 'hold-cancel', 'fail', 'queued', 'other', 'fresh',
                 'submit-documents', 'task-status', 'read-materials')
        mark = next((m for m in marks if 'fixture-' + m in latest), 'filler')
        if body['model'] == 'probe-summary':
            mark = 'summary'
        tools = [item['function']['name'] for item in body.get('tools', [])]
        with self.server.lock:
            self.server.calls.append(dict(mark=mark, tools=tools, users=users))
        result = {'role': 'assistant', 'content': 'answer-' + mark}
        finish = 'stop'
        if mark in {'first', 'follow', 'fail', 'fresh'} and messages[-1]['role'] != 'tool':
            args = {
                'first': dict(sex='male', payment_years=1, table_key=KEY, age=0, annual_premium='2000',
                              scenario='surrender', exit_year=0),
                'follow': dict(annual_premium='3000'),
                'fail': dict(annual_premium='9999'),
                'fresh': {},
            }[mark]
            args = dict(args, years=[0], metrics=['cash_value'], scenario='surrender')
            call = dict(id='call_repeated_across_runs', type='function',
                        function=dict(name='query_insurance_years', arguments=json.dumps(args)))
            result.update(content=None, tool_calls=[call])
            finish = 'tool_calls'
        elif mark in {'submit-documents', 'task-status'}:
            if messages[-1]['role'] != 'tool':
                name, args = ('submit_company_document_task', {}) if mark == 'submit-documents' else (
                    'get_crawl_task', {'task_id': 56})
                call = dict(id='call-' + mark, type='function', function=dict(name=name, arguments=json.dumps(args)))
                result.update(content=None, tool_calls=[call])
                finish = 'tool_calls'
            else:
                result['content'] = messages[-1]['content']
        elif mark == 'read-materials':
            previous = json.loads(messages[-1]['content']) if messages[-1]['role'] == 'tool' else None
            if previous and 'chunks' in previous:
                result['content'] = messages[-1]['content']
            else:
                name, args = ('diagnose_product_materials', {}) if previous is None else (
                    'read_product_document', dict(document_id=previous['historical_documents'][0]['document_id'],
                                                  page=1, section='1.2'))
                call = dict(id='call-' + name, type='function', function=dict(name=name, arguments=json.dumps(args)))
                result.update(content=None, tool_calls=[call])
                finish = 'tool_calls'
        elif mark == 'fail':
            self.send_error(400, 'controlled model failure after insurance tool')
            return
        if mark in self.server.release:
            self.server.release[mark].wait(20)
        reply = dict(id='chatcmpl-fixture', object='chat.completion', model=body['model'],
                     choices=[dict(index=0, finish_reason=finish, message=result)],
                     usage=dict(prompt_tokens=max(50, sum(len(str(m)) for m in messages) // 4),
                                completion_tokens=12))
        if body.get('stream'):
            if finish == 'tool_calls':
                call['index'] = 0
            reply.update(object='chat.completion.chunk', choices=[dict(index=0, finish_reason=finish, delta=result)])
            data = ('data: ' + json.dumps(reply) + '\n\ndata: [DONE]\n\n').encode()
        else:
            data = json.dumps(reply).encode()
        try:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream' if body.get('stream') else 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass


@unittest.skipUnless(_SOURCE and _DEPS, 'set BAOXIAN_TEST_HERMES_SOURCE and BAOXIAN_TEST_HERMES_DEPS')
class NativeInsuranceGatewayTest(unittest.TestCase):
    def setUp(self):
        self.source = Path(_SOURCE)
        for file, digest in _PROBE.PINNED_FILES.items():
            self.assertEqual(_PROBE.hashlib.sha256((self.source / file).read_bytes()).hexdigest(), digest)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.model = _PROBE.FixtureModel()
        self.model.RequestHandlerClass = InsuranceModel
        runner = threading.Thread(target=self.model.serve_forever, daemon=True)
        runner.start()
        self.addCleanup(self.model.server_close)
        self.addCleanup(runner.join, 3)
        self.addCleanup(self.model.shutdown)
        for release in self.model.release.values():
            self.addCleanup(release.set)
        self.probe = _PROBE.Probe(SimpleNamespace(source=self.source, deps=Path(_DEPS),
                                                run_dir=self.directory / 'hermes-home', in_place=False), self.model)
        self.addCleanup(self.probe.client.close)
        self.probe.env['BAOXIAN_TEST_INSURANCE_DEPS'] = os.environ.get('BAOXIAN_TEST_INSURANCE_DEPS', '')
        # The child remains isolated and may import only the test's explicit package roots.
        entry = _PROBE.GATEWAY_ENTRY
        self.addCleanup(setattr, _PROBE, 'GATEWAY_ENTRY', entry)
        _PROBE.GATEWAY_ENTRY = entry.replace(
            'sys.path[:0] = [source, dependencies]',
            f'import os; sys.path[:0] = [source, dependencies, {str(_BACKEND)!r}, {str(_BACKEND / "tests")!r}]'
            ' + [p for p in os.environ["BAOXIAN_TEST_INSURANCE_DEPS"].split(os.pathsep) if p]',
        )
        config = self.probe.home / 'config.yaml'
        config.write_text(config.read_text(encoding='utf-8').replace('[fixture_probe]', '[insurance_read]'),
                          encoding='utf-8')
        plugin = self.probe.home / 'plugins/fixture-probe/__init__.py'
        plugin.write_text(_PLUGIN, encoding='utf-8')
        self.native = GatewayClient(str(self.probe.client.base_url), self.probe.env['API_SERVER_KEY'], timeout=5)
        self.addCleanup(self.native.close)

    @contextmanager
    def api(self):
        app = create_app(internal_api_token='test', product_service=Products(), illustration_reader=read,
                         illustration_lookup=lookup, conversation_service=GatewayConversationService(
                             self.directory, self.native, wait_seconds=0.25))
        with TestClient(app, headers={'Authorization': 'Bearer test'}) as client:
            yield client

    def submit(self, api, request_id, message, cid=None, product_id=None):
        response = api.post('/api/insurance/chat', json=dict(request_id=request_id, message='fixture-' + message,
                                                            conversation_id=cid, product_id=product_id))
        self.assertIn(response.status_code, {200, 202, 503}, response.text)
        return response.json()

    def history(self, api, cid):
        response = api.get('/api/insurance/conversations/' + cid)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def finished(self, api, receipt):
        def settled():
            history = self.history(api, receipt['conversation_id'])
            row = next(turn for turn in history['turns'] if turn['request_id'] == receipt['request_id'])
            return row if row['status'] != 'running' else None
        return _PROBE.wait_for(settled, str(receipt), timeout=22)

    def run_id(self, receipt):
        with closing(sqlite3.connect(self.directory / 'conversations.sqlite3')) as db:
            return db.execute('SELECT run_id FROM gateway_runs WHERE turn_id=?', (receipt['turn_id'],)).fetchone()[0]

    def tool_calls(self, receipt):
        with closing(sqlite3.connect(self.directory / 'conversations.sqlite3')) as db:
            return json.loads(db.execute('SELECT tool_calls FROM gateway_runs WHERE turn_id=?',
                                         (receipt['turn_id'],)).fetchone()[0])

    def assert_completed(self, receipt):
        if receipt['status'] != 'completed':
            logs = self.probe.home / 'logs'
            errors = (logs / 'errors.log').read_text(encoding='utf-8', errors='replace')
            self.fail(f"{receipt}\n{self.native.run_status(self.run_id(receipt))}\n{errors[-5000:]}")

    def test_restart_compression_native_queue_and_without_cross_turn_state(self):
        with self.probe.gateway('first'), self.api() as api:
            first = self.finished(api, self.submit(api, 'a', 'first', product_id=382))
            self.assert_completed(first)
            self.assertEqual(first['result']['exit']['amount'], '1225.52', first)
            cid = first['conversation_id']
            hold = self.submit(api, 'hold', 'hold-a', cid)
            _PROBE.wait_for(lambda: self.model.observed('hold-a'), 'first conversation blocked')
            queued = self.submit(api, 'queued', 'queued', cid)
            other = self.submit(api, 'different', 'hold-b')
            _PROBE.wait_for(lambda: self.model.observed('hold-b'), 'independent conversation blocked')
            self.assertEqual(self.native.run_status(self.run_id(queued))['status'], 'queued')
            self.assertEqual(self.native.run_status(self.run_id(other))['status'], 'running')
            self.model.release['hold-a'].set()
            self.model.release['hold-b'].set()
            self.assertEqual(self.finished(api, hold)['status'], 'completed')
            self.assertEqual(self.finished(api, queued)['status'], 'completed')

        with self.probe.gateway('restart'), self.api() as api:
            replay = self.submit(api, 'a', 'first', product_id=382)
            self.assertEqual(replay, first)
            native_replay = self.native.start_run(cid, 'fixture-first', idempotency_key=first['turn_id'],
                                                  instructions='baoxian-insurance/v1:' + first['turn_id'])
            self.assertTrue(native_replay['replayed'])
            self.assertEqual(native_replay['run_id'], self.run_id(first))
            with self.assertRaises(GatewayRefusal) as refusal:
                self.native.start_run(cid, 'changed', idempotency_key=first['turn_id'])
            self.assertEqual(refusal.exception.status_code, 409)
            self.assertEqual(sum(row['mark'] == 'first' for row in self.model.calls), 2)
            conflict = api.post('/api/insurance/chat', json=dict(request_id='a', message='changed', product_id=382))
            self.assertEqual(conflict.status_code, 409)
            for index in range(10):
                filler = self.submit(api, f'fill-{index}', 'filler ' + 'coverage word ' * 265, cid)
                self.assertEqual(self.finished(api, filler)['status'], 'completed')
                if self.model.observed('summary'):
                    break
            self.assertTrue(self.model.observed('summary'), self.model.calls)
            follow = self.finished(api, self.submit(api, 'follow', 'follow', cid))
            self.assertEqual(follow['status'], 'completed', follow)
            self.assertEqual(follow['result']['exit']['amount'], '1838.28', follow)
            for field in ('document_id', 'formula_id', 'table_id', 'page'):
                self.assertEqual(first['evidence'][0][field], follow['evidence'][0][field])
            before_call, = self.tool_calls(first)
            after_call, = self.tool_calls(follow)
            self.assertEqual(before_call['tool_call_id'], 'call_repeated_across_runs')
            self.assertTrue(after_call['tool_call_id'].startswith('call_repeated_across_runs'))
            self.assertNotEqual(before_call['turn_id'], after_call['turn_id'])
            self.assertNotEqual(before_call['session_id'], after_call['session_id'])
            native_history = self.native.read_session_history(cid, include_compacted=True, order='oldest')
            archived = [row for row in native_history['data']
                        if row['role'] == 'tool'
                        and (row.get('tool_call_id') or '').startswith('call_repeated_across_runs')]
            self.assertTrue(any(row['tool_call_id'] == before_call['tool_call_id'] for row in archived), archived)
            self.assertTrue(any(row['tool_call_id'] == after_call['tool_call_id']
                                and json.loads(row['content'])['exit']['amount'] == '1838.3'
                                for row in archived), archived)
            public = self.history(api, cid)
            self.assertEqual(public['turns'][0]['message'], 'fixture-first')
            self.assertEqual(public['turns'][0]['answer'], 'answer-first')
            self.assertEqual(public['turns'][-1]['message'], 'fixture-follow')
            self.assertEqual(public['turns'][-1]['answer'], 'answer-follow')
            with closing(sqlite3.connect(self.directory / 'conversations.sqlite3')) as db:
                payload, receipt = db.execute(
                    'SELECT g.message, t.receipt FROM gateway_runs g JOIN turns t USING (conversation_id, request_id)'
                    ' WHERE g.turn_id=?', (first['turn_id'],)).fetchone()
            self.assertEqual(payload, '')
            self.assertEqual(json.loads(receipt)['message'], '')
            self.assertIsNone(json.loads(receipt)['answer'])
            self.assertEqual(public['turns'][0]['evidence'], first['evidence'])
            self.assertEqual(public['turns'][0]['result']['exit']['amount'], '1225.52')
            self.assertIn(cid, [r['conversation_id'] for r in api.get('/api/insurance/conversations').json()['items']])
            fresh = self.finished(api, self.submit(api, 'fresh', 'fresh'))
            self.assertIsNone(fresh['product_id'])
            self.assertIsNone(fresh['conditions']['annual_premium'])
            self.assertEqual(fresh['evidence'], [])
            streamed = api.post('/api/insurance/chat', headers={'Accept': 'text/event-stream'}, json={
                'request_id': 'stream', 'message': 'fixture-queued', 'conversation_id': cid,
            })
            self.assertIn('event: delta', streamed.text)
            self.assertIn('"status": 200', streamed.text)
            available = next(row['tools'] for row in self.model.calls if row['mark'] == 'first')
            self.assertCountEqual(available, ('search_insurance_products', 'select_insurance_product',
                                               'read_insurance_evidence', 'calculate_insurance_premium',
                                               'query_insurance_years', 'insurance_illustration',
                                               'submit_company_document_task', 'get_crawl_task',
                                               'diagnose_product_materials', 'read_product_document'))

    def test_native_tools_submit_and_read_a_background_task(self):
        with self.probe.gateway('crawl-tools'), self.api() as api:
            first = self.finished(api, self.submit(api, 'submit', 'submit-documents', product_id=382))
            self.assert_completed(first)
            task, = first['crawl_tasks']
            self.assertEqual((task['task_id'], task['status'], task['product_ids']), (56, 'queued', [382]))
            self.assertEqual(self.submit(api, 'submit', 'submit-documents', product_id=382), first)
            checked = self.finished(api, self.submit(api, 'status', 'task-status', first['conversation_id']))
            self.assert_completed(checked)
            status = json.loads(checked['answer'])
            self.assertEqual((status['task_id'], status['status'], status['read_count']), (56, 'completed', 4))

    def test_native_tools_diagnose_and_read_formal_document_with_citation(self):
        with self.probe.gateway('materials-tools'), self.api() as api:
            turn = self.finished(api, self.submit(api, 'materials', 'read-materials', product_id=382))
            self.assert_completed(turn)
            evidence, = turn['evidence']
            self.assertEqual((evidence['document_id'], evidence['version_status'], evidence['pages']),
                             (52, 'historical', [1]))
            result = json.loads(turn['answer'])
            self.assertEqual(result['section']['clause_number'], '1.2')
            self.assertIn('No payment for the excluded events.', result['chunks'][0]['raw_text'])
            self.assertEqual(self.history(api, turn['conversation_id'])['turns'][0]['evidence'], [evidence])

    def test_failed_cancelled_and_hard_kill_do_not_replace_published_conditions(self):
        with self.probe.gateway('first'), self.api() as api:
            first = self.finished(api, self.submit(api, 'a', 'first', product_id=382))
            self.assert_completed(first)
            cid = first['conversation_id']
            failed = self.finished(api, self.submit(api, 'fail', 'fail', cid))
            self.assertEqual(failed['status'], 'failed', failed)
            self.assertIsNone(failed['result'])
            cancelling = self.submit(api, 'cancel', 'hold-cancel', cid)
            _PROBE.wait_for(lambda: self.model.observed('hold-cancel'), 'held cancellation')
            self.native.stop_run(self.run_id(cancelling))
            self.model.release['hold-cancel'].set()
            cancelled = self.finished(api, cancelling)
            self.assertEqual(cancelled['status'], 'interrupted', cancelled)
            killed = self.submit(api, 'killed', 'hold-a', cid)
            _PROBE.wait_for(lambda: self.model.observed('hold-a'), 'held before forced exit')
            self.assertEqual(self.native.run_status(self.run_id(killed))['status'], 'running')
        self.model.release['hold-a'].set()

        with self.probe.gateway('restart'), self.api() as api:
            interrupted = self.finished(api, killed)
            self.assertEqual(interrupted['status'], 'interrupted', interrupted)
            state = self.history(api, cid)
            self.assertEqual(state['conditions']['annual_premium'], '2000')
            self.assertEqual(state['turns'][0], first)
            follow = self.finished(api, self.submit(api, 'resume', 'follow', cid))
            self.assertEqual(follow['status'], 'completed', follow)
            self.assertEqual(follow['result']['exit']['amount'], '1838.28')
