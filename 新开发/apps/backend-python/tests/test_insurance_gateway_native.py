"""Opt-in public API test using the pinned native Gateway and a loopback provider."""

import asyncio
from contextlib import closing, contextmanager
from decimal import Decimal
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
import re
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from baoxian_api.agent_runtime.gateway_client import GatewayClient, GatewayRefusal
from baoxian_api.app import create_app
from baoxian_api.client_credentials import ClientCredentials
from baoxian_api.insurance_gateway import GatewayConversationService
from baoxian_api.quote_cases import QuoteCases
from test_benefits import DEATH_ASSUMPTIONS, DEATH_FACTS, DEATH_GROUP, PRODUCT, death_fixture
from test_conversation_materials import MaterialProducts
from test_insurance_conversation import ControlledRunner, Products, lookup, read
from test_illustration import KEY


_BACKEND = Path(__file__).resolve().parents[1]
_SPEC = spec_from_file_location('gateway_probe', _BACKEND.parents[1] / 'scripts/hermes-gateway-native-probe.py')
_PROBE = module_from_spec(_SPEC)
_SPEC.loader.exec_module(_PROBE)
_SOURCE = os.environ.get('BAOXIAN_TEST_HERMES_SOURCE')
_DEPS = os.environ.get('BAOXIAN_TEST_HERMES_DEPS')


class BenefitProducts(MaterialProducts):
    def get(self, product_id):
        if product_id == PRODUCT:
            return {'id': PRODUCT, 'name': '受控身故给付样本'}
        return super().get(product_id)


async def read_with_benefits(product_id):
    return death_fixture()[0] if product_id == PRODUCT else await read(product_id)


def benefit_app(directory, gateway, **options):
    return create_app(internal_api_token='test', product_service=BenefitProducts(),
                      illustration_reader=read_with_benefits, illustration_lookup=lookup,
                      conversation_service=GatewayConversationService(directory, gateway, wait_seconds=8), **options)


def prepare_benefit_profile(probe):
    probe.env['BAOXIAN_TEST_BENEFIT_FIXTURE'] = '1'
    config = probe.home / 'config.yaml'
    settings = config.read_text(encoding='utf-8')
    config.write_text(settings.replace('threshold_tokens: 8500', 'threshold_tokens: 48000'), encoding='utf-8')


class TenantConversationHttpTest(unittest.TestCase):
    def test_tenant_credentials_route_each_operation(self):
        with tempfile.TemporaryDirectory() as directory:
            class Service:
                def list(self, limit, offset):
                    return {'items': ['owned']}

            identities = ClientCredentials(Path(directory) / 'identities.sqlite3')
            token = identities.issue('a', 'alice', 'web')
            with TestClient(create_app(internal_api_token='test', client_credentials=identities,
                                       tenant_conversations=lambda principal: Service()
                                       if principal.tenant_id == 'a' else None),
                            headers={'Authorization': 'Bearer ' + token}) as api:
                response = api.get('/api/insurance/conversations')
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), {'items': ['owned']})

    def test_migration_dry_run_and_apply_preserve_native_ids_and_messages(self):
        from baoxian_api.insurance_conversation import ConversationService, TurnInput
        from baoxian_api.insurance_conversation_migrate import migrate_local
        from baoxian_api.identity import TenantPrincipal

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / 'profile'
            home = profile / 'hermes-home'
            home.mkdir(parents=True)
            native = home / 'state.db'
            runner = ControlledRunner()

            def run(message, instructions, session_id, turn_id, checkpoint, tools):
                return runner.complete(session_id, checkpoint, message, 'embedded answer')

            store = ConversationService(profile, run, runner)
            request = TurnInput(request_id='original-request', message='before cutover')
            original = json.loads(store.submit(request, Products(), None, lookup).body)
            cid = original['conversation_id']
            with closing(sqlite3.connect(native)) as db, db:
                db.executescript("""
                    CREATE TABLE sessions (id TEXT PRIMARY KEY);
                    CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, content TEXT);
                """)
                db.execute('INSERT INTO sessions VALUES (?)', (cid,))
                db.execute("INSERT INTO messages VALUES (1, ?, 'before cutover')", (cid,))
            backup = root / 'backup'
            original_native = native.read_bytes()
            args = dict(directory=profile, tenant='a', runtime='a-profile', owner='alice')
            self.assertEqual(migrate_local(**args)['native_ids'], [cid])
            self.assertFalse(backup.exists())
            with closing(store._connect()) as db:
                self.assertIsNotNone(store._public_conversation(db, cid))
            applied = migrate_local(**args, backup=backup)
            self.assertEqual(applied['native_ids'], [cid])
            self.assertEqual(migrate_local(**args, backup=backup)['status'], 'already_migrated')
            self.assertEqual(native.read_bytes(), original_native)
            with closing(store._connect()) as db:
                self.assertIsNone(store._public_conversation(db, cid))
                self.assertEqual(tuple(db.execute("""
                    SELECT c.owner, b.tenant_id, b.runtime_id FROM conversations c
                    JOIN conversation_bindings b ON c.id=b.conversation_id
                """).fetchone()), ('alice', 'a', 'a-profile'))
            with closing(sqlite3.connect(backup / 'state.db')) as db:
                self.assertEqual(db.execute('SELECT * FROM messages').fetchall(),
                                 [(1, cid, 'before cutover')])

            legacy = ConversationService(profile, run, runner, profile=('a', 'a-profile'))
            service = GatewayConversationService(profile, None, legacy=legacy, tenant_id='a', runtime_id='a-profile')
            scoped = service.for_principal(TenantPrincipal(tenant_id='a', principal_id='alice', client_id='web'))
            self.assertEqual(scoped.history(cid)['turns'], [original])
            self.assertEqual(json.loads(scoped.submit(request, Products(), None, lookup).body), original)
            follow = TurnInput(request_id='follow', message='after cutover', conversation_id=cid)
            resumed = json.loads(scoped.submit(follow, Products(), None, lookup).body)
            self.assertEqual(resumed['conversation_id'], cid)
            self.assertEqual(scoped.history(cid)['turns'], [original, resumed])
            other = service.for_principal(TenantPrincipal(tenant_id='a', principal_id='other', client_id='web'))
            self.assertEqual(other.history(cid).status_code, 404)

    def test_profile_configuration_rejects_shared_state_or_ports(self):
        from baoxian_api.insurance_profiles import load_profiles

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'profiles.json'
            a = dict(directory='a', runtime_id='profile-a', gateway_url='http://127.0.0.1:8642', key_env='KEY_A')
            b = dict(directory='b', runtime_id='profile-b', gateway_url='http://127.0.0.1:8643', key_env='KEY_B')
            path.write_text(json.dumps(dict(a=a, b=b)), encoding='utf-8')
            self.assertEqual(load_profiles(path)['a'].home, path.parent / 'a' / 'hermes-home')
            for overlap in (dict(directory='a'), dict(directory='a/b'), dict(gateway_url='http://127.0.0.1:8642')):
                path.write_text(json.dumps(dict(a=a, b={**b, **overlap})), encoding='utf-8')
                with self.assertRaises(ValueError):
                    load_profiles(path)

_PLUGIN = """
import asyncio
import json
import os
from pathlib import Path
from unittest.mock import patch
import httpx
from baoxian_api.agent_runtime.insurance_plugin import InsurancePlugin
from baoxian_api.client_credentials import ClientCredentials
from baoxian_api.conversation_crawl import ConversationCrawlTasks, TenantCrawlAccess
from baoxian_api.insurance_gateway import GatewayReceipts
from test_conversation_crawl import (
    CrawlCompanies, ScopedCrawlProducts, SimulatedCrawlQueue, UnconfirmedCrawlQueue, fixture_task_service,
)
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
    products, reader = MaterialProducts(), read
    if os.environ.get('BAOXIAN_TEST_BENEFIT_FIXTURE') == '1':
        from test_insurance_gateway_native import BenefitProducts, death_fixture, read_with_benefits

        patch('baoxian_api.benefits._registry', return_value=death_fixture()[1]).start()
        products, reader = BenefitProducts(), read_with_benefits
    home = Path(__file__).parents[2]
    tenant = os.environ.get('BAOXIAN_GATEWAY_TENANT')
    tasks = ConversationCrawlTasks('http://127.0.0.1:3001', 'fixture-crawl', transport=httpx.MockTransport(task_api))
    store = GatewayReceipts(home.parent, tenant_id=tenant, runtime_id=os.environ.get('BAOXIAN_GATEWAY_RUNTIME'))
    access = None
    if tenant and 'BAOXIAN_TEST_OWNED_CRAWL_DB' in os.environ:
        db = os.environ['BAOXIAN_TEST_OWNED_CRAWL_DB']
        queue = SimulatedCrawlQueue()
        if 'BAOXIAN_TEST_CRAWL_QUEUE_NAME' in os.environ:
            queue = UnconfirmedCrawlQueue(os.environ['BAOXIAN_TEST_CRAWL_REDIS'],
                                         os.environ['BAOXIAN_TEST_CRAWL_QUEUE_NAME'], write_first=True)
        credentials = ClientCredentials(Path(os.environ['BAOXIAN_TEST_CRAWL_IDENTITY_DB']))
        access = TenantCrawlAccess(fixture_task_service(db, queue), CrawlCompanies(), ScopedCrawlProducts(),
                                   {'a': {'web', 'revoked'}}, credentials=credentials)
    InsurancePlugin(store, home, products,
                    lambda product_id: asyncio.run(reader(product_id)), lookup,
                    crawl_tasks=tasks if not tenant else None,
                    documents=MaterialDocuments(), crawl_access=access).register(ctx)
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
        question = latest.partition('\n')[0]
        marks = ('first', 'follow', 'hold-a', 'hold-b', 'hold-cancel', 'fail', 'queued', 'other', 'fresh',
                 'submit-documents', 'retry-documents', 'revoked-documents', 'task-status', 'read-materials')
        mark = next((m for m in marks if 'fixture-' + m in latest), 'filler')
        if body['model'] == 'probe-summary':
            mark = 'summary'
        elif '合同' in question and '给付' in question:
            mark = 'benefit'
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
        elif mark in {'submit-documents', 'retry-documents', 'revoked-documents', 'task-status'}:
            if messages[-1]['role'] != 'tool':
                if mark == 'task-status':
                    requested = re.search(r'fixture-task-status (\d+)', latest)
                    name, args = 'get_crawl_task', {'task_id': int(requested[1]) if requested else 56}
                else:
                    name, args = 'submit_company_document_task', {}
                call = dict(id='call-' + mark, type='function', function=dict(name=name, arguments=json.dumps(args)))
                result.update(content=None, tool_calls=[call])
                finish = 'tool_calls'
            elif (mark == 'retry-documents' and messages[-1].get('tool_call_id') == 'call-retry-documents'
                  and json.loads(messages[-1]['content']).get('code') == 'submission_unconfirmed'):
                call = dict(id='call-retry-confirm', type='function', function=dict(
                    name='submit_company_document_task', arguments=json.dumps({'product_ids': [382, 382]})))
                result.update(content=None, tool_calls=[call])
                finish = 'tool_calls'
            else:
                result['content'] = messages[-1]['content']
        elif mark == 'benefit':
            last = messages[-1]
            try:
                previous = json.loads(last['content']) if last['role'] == 'tool' else None
            except (TypeError, ValueError):
                self.send_error(400, 'Expected a structured benefit tool receipt')
                return
            if previous is not None and 'mode' in previous:
                settlement = previous['groups'][0]['settlement']
                assumptions = '、'.join(rule['description'] for rule in settlement['used_assumptions'].values())
                missing = '、'.join(settlement['missing_inputs'])
                amount = settlement['amount']
                result['content'] = ('已按合同给付工具核算。' + (f'结算金额 {amount} 元。' if amount is not None else '')
                                     + (f'采用假设和待核事项：{assumptions}。' if assumptions else '')
                                     + (f'待核事实：{missing}。' if missing else ''))
            else:
                if previous is None:
                    name, args = 'get_insurance_benefit_requirements', {'group_keys': [DEATH_GROUP]}
                else:
                    group, = previous['groups']
                    fact_text = next((message.split('已知事实：', 1)[1].lstrip()
                                      for message in reversed(users) if '已知事实：' in message), None)
                    if fact_text is None:
                        self.send_error(400, 'Expected explicit fixture facts in native history')
                        return
                    facts = json.JSONDecoder().raw_decode(fact_text)[0]
                    if '投保人故意行为导致' in question:
                        facts['applicant_intent_caused_event'] = True
                    name, args = 'calculate_insurance_benefits', dict(group_keys=[group['group_key']], facts=facts)
                    if '不使用假设' in question:
                        args['mode'] = 'strict'
                call = dict(id='call-' + name, type='function', function=dict(name=name, arguments=json.dumps(args)))
                result.update(content=None, tool_calls=[call])
                finish = 'tool_calls'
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
        self.directory = Path(tmp.name) / 'profile-a'
        self.model = _PROBE.FixtureModel()
        self.model.RequestHandlerClass = InsuranceModel
        runner = threading.Thread(target=self.model.serve_forever, daemon=True)
        runner.start()
        self.addCleanup(self.model.server_close)
        self.addCleanup(runner.join, 3)
        self.addCleanup(self.model.shutdown)
        for release in self.model.release.values():
            self.addCleanup(release.set)
        # The child remains isolated and may import only the test's explicit package roots.
        entry = _PROBE.GATEWAY_ENTRY
        self.addCleanup(setattr, _PROBE, 'GATEWAY_ENTRY', entry)
        _PROBE.GATEWAY_ENTRY = entry.replace(
            'sys.path[:0] = [source, dependencies]',
            f'import os; sys.path[:0] = [source, dependencies, {str(_BACKEND)!r}, {str(_BACKEND / "tests")!r}]'
            ' + [p for p in os.environ["BAOXIAN_TEST_INSURANCE_DEPS"].split(os.pathsep) if p]',
        )
        self.probe, self.native = self.make_profile(self.directory)

    def make_profile(self, directory):
        probe = _PROBE.Probe(SimpleNamespace(source=self.source, deps=Path(_DEPS),
                                             run_dir=directory / 'hermes-home', in_place=False), self.model)
        self.addCleanup(probe.client.close)
        probe.env['BAOXIAN_TEST_INSURANCE_DEPS'] = os.environ.get('BAOXIAN_TEST_INSURANCE_DEPS', '')
        config = probe.home / 'config.yaml'
        config.write_text(config.read_text(encoding='utf-8').replace('[fixture_probe]', '[insurance_read]'),
                          encoding='utf-8')
        plugin = probe.home / 'plugins/fixture-probe/__init__.py'
        plugin.write_text(_PLUGIN, encoding='utf-8')
        gateway = GatewayClient(str(probe.client.base_url), probe.env['API_SERVER_KEY'], timeout=5)
        self.addCleanup(gateway.close)
        return probe, gateway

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

    def test_tenant_profiles_isolate_runs_and_resume_migrated_case_history(self):
        from baoxian_api.insurance_conversation_migrate import migrate_local

        with self.probe.gateway('before-migration'), self.api() as api:
            original = self.finished(api, self.submit(api, 'legacy', 'first', product_id=382))
            self.assert_completed(original)
            cid = original['conversation_id']
            saved_history = self.history(api, cid)
        migration = dict(directory=self.directory, tenant='a', runtime='profile-a', owner='alice')
        before = migrate_local(**migration)
        backup = self.directory.parent / 'backup'
        profile_b = self.directory.parent / 'profile-b'
        applied = migrate_local(**migration, backup=backup)
        self.assertEqual(before['transcript'], applied['transcript'])
        self.assertEqual(applied['native_ids'], [cid])
        self.assertEqual(migrate_local(**migration, backup=backup)['status'], 'already_migrated')

        other_probe, other_gateway = self.make_profile(profile_b)
        for probe, tenant in ((self.probe, 'a'), (other_probe, 'b')):
            probe.env.update(BAOXIAN_GATEWAY_TENANT=tenant, BAOXIAN_GATEWAY_RUNTIME=f'profile-{tenant}')
        credentials = ClientCredentials(self.directory / 'test-clients.sqlite3')
        tokens = {
            'web': credentials.issue('a', 'alice', 'web'),
            'buddy': credentials.issue('a', 'alice', 'workbuddy'),
            'peer': credentials.issue('a', 'another-owner', 'peer'),
            'other': credentials.issue('b', 'alice', 'web'),
        }

        def auth(client):
            return {'Authorization': 'Bearer ' + tokens[client]}

        def scoped_app():
            cases = QuoteCases(self.directory / 'test-cases.sqlite3')
            services = {
                tenant: GatewayConversationService(directory, gateway, wait_seconds=0.25, cases=cases,
                    tenant_id=tenant, runtime_id=f'profile-{tenant}')
                for tenant, directory, gateway in (('a', self.directory, self.native),
                                                    ('b', profile_b, other_gateway))
            }
            return create_app(internal_api_token='test', client_credentials=credentials, quote_cases=cases,
                              product_service=Products(), illustration_reader=read, illustration_lookup=lookup,
                              tenant_conversations=lambda principal: services[principal.tenant_id].for_principal(principal))

        with self.probe.gateway('after-migration'), other_probe.gateway('tenant-b'), TestClient(
                scoped_app(), headers=auth('web')) as api:
            self.assertEqual(self.history(api, cid), saved_history)
            created = api.post('/api/insurance/cases', headers=auth('buddy'),
                               json=dict(request_id='create-case', product_id=382, conditions=original['conditions']))
            self.assertEqual(created.status_code, 200, created.text)
            case_id = created.json()['case_id']
            updated = api.put(f'/api/insurance/cases/{case_id}', headers=auth('buddy'),
                              json=dict(request_id='update-case', expected_revision=1, product_id=382,
                                        conditions=original['conditions']))
            self.assertEqual(updated.json()['revision'], 2, updated.text)
            denied = api.post('/api/insurance/chat', headers=auth('other'),
                              json=dict(request_id='foreign-case', message='fixture-fresh', case_id=case_id))
            self.assertEqual(denied.status_code, 404, denied.text)
            picked = api.post('/api/insurance/chat', json=dict(request_id='pick', message='fixture-fresh',
                                                              conversation_id=cid, case_id=case_id))
            selected = self.finished(api, picked.json())
            self.assert_completed(selected)
            self.assertEqual((selected['case_id'], selected['revision']), (case_id, 2))
            self.assertEqual(selected['result']['exit']['amount'], '1225.52')

            held = self.submit(api, 'cancel', 'hold-cancel', cid)
            _PROBE.wait_for(lambda: self.model.observed('hold-cancel'), 'tenant A run started')
            turn_path = f'/api/insurance/conversations/{cid}/turns/{held["turn_id"]}'
            for client in ('other', 'peer'):
                headers = auth(client)
                self.assertEqual(api.get(f'/api/insurance/conversations/{cid}', headers=headers).status_code, 404)
                self.assertEqual(api.get('/api/insurance/conversations', headers=headers).json(), {'items': []})
                self.assertEqual(api.get(turn_path + '/events', headers=headers).status_code, 404)
                self.assertEqual(api.post(turn_path + '/cancel', headers=headers).status_code, 404)
                for accept in ('application/json', 'text/event-stream'):
                    forbidden = api.post('/api/insurance/chat', headers={**headers, 'Accept': accept},
                                         json=dict(request_id='bad', message='must stay private', conversation_id=cid))
                    self.assertEqual(forbidden.status_code, 404, forbidden.text)
            run_id = self.run_id(held)
            self.assertEqual(self.native.run_status(run_id)['status'], 'running')
            self.assertIn(api.post(turn_path + '/cancel', headers=auth('buddy')).status_code, (200, 202))
            self.model.release['hold-cancel'].set()
            self.assertEqual(self.finished(api, held)['status'], 'interrupted')
            stream_path = f'/api/insurance/conversations/{cid}/turns/{selected["turn_id"]}/events'
            stream = api.get(stream_path, headers=auth('buddy'))
            self.assertEqual(stream.status_code, 200, stream.text)
            self.assertIn(self.run_id(selected), stream.text)
            second = api.post('/api/insurance/chat', headers=auth('other'),
                              json=dict(request_id='pick', message='fixture-other'))
            self.assertIn(second.status_code, (200, 202), second.text)
            other_id = second.json()['conversation_id']
            self.assertNotEqual(cid, other_id)
            self.assertEqual({row['id'] for row in other_gateway.list_sessions()['data']}, {other_id})

        with self.probe.gateway('tenant-a-restart'), TestClient(scoped_app(), headers=auth('buddy')) as api:
            for index in range(10):
                filler = self.submit(api, f'tenant-filler-{index}', 'filler ' + 'coverage word ' * 265, cid)
                self.assert_completed(self.finished(api, filler))
                if self.model.observed('summary'):
                    break
            self.assertTrue(self.model.observed('summary'))
            follow = self.finished(api, self.submit(api, 'tenant-follow', 'fresh', cid))
            self.assert_completed(follow)
            self.assertEqual((follow['case_id'], follow['revision']), (case_id, 2))
            history = self.history(api, cid)
            self.assertEqual(history['turns'][0], original)
            self.assertEqual(history['turns'][-1], follow)
            self.assertNotIn(other_id, {row['id'] for row in self.native.list_sessions()['data']})
            print(json.dumps(dict(native_id_a=cid, native_id_b=other_id, cancelled_run=run_id,
                                  migration=before['transcript'], case_revision=follow['revision'],
                                  statuses=[original['status'], 'interrupted', follow['status']])))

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
                                               'get_insurance_benefit_requirements', 'calculate_insurance_benefits',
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

    @unittest.skipUnless(os.environ.get('BAOXIAN_TEST_OWNED_CRAWL_DB'), 'requires an isolated MT06 crawl database')
    def test_native_crawl_uses_admitted_tenant_client_and_private_receipt(self):
        import asyncio
        from uuid import uuid4

        from test_conversation_crawl import SimulatedCrawlQueue, UnconfirmedCrawlQueue, fixture_task_service

        database = os.environ['BAOXIAN_TEST_OWNED_CRAWL_DB']
        redis = os.environ.get('BAOXIAN_TEST_CRAWL_REDIS')
        queue = UnconfirmedCrawlQueue(redis, 'mt08r2-' + uuid4().hex, write_first=True) if redis else SimulatedCrawlQueue()
        tasks = fixture_task_service(database, queue)
        initial_ids = {task['id'] for task in tasks.list()}
        initial = len(initial_ids)
        submit_marker = 'retry-documents' if redis else 'submit-documents'
        if redis:
            self.probe.env.update(BAOXIAN_TEST_CRAWL_REDIS=redis, BAOXIAN_TEST_CRAWL_QUEUE_NAME=queue.queue_name)
        other_dir = self.directory.parent / 'profile-b'
        other_probe, other_gateway = self.make_profile(other_dir)
        for probe, tenant in ((self.probe, 'a'), (other_probe, 'b')):
            probe.env.update(BAOXIAN_GATEWAY_TENANT=tenant, BAOXIAN_GATEWAY_RUNTIME=f'profile-{tenant}',
                             BAOXIAN_TEST_OWNED_CRAWL_DB=database)
        services = {
            tenant: GatewayConversationService(directory, gateway, wait_seconds=0.25,
                                                tenant_id=tenant, runtime_id=f'profile-{tenant}')
            for tenant, directory, gateway in (('a', self.directory, self.native),
                                                ('b', other_dir, other_gateway))
        }
        credentials = ClientCredentials(self.directory / 'crawl-clients.sqlite3')
        for probe in (self.probe, other_probe):
            probe.env['BAOXIAN_TEST_CRAWL_IDENTITY_DB'] = str(credentials.path)
        tokens = {
            'writer': credentials.issue('a', 'owner', 'web'),
            'revoked': credentials.issue('a', 'owner', 'revoked'),
            'reader': credentials.issue('a', 'owner', 'mcp'),
            'foreign': credentials.issue('b', 'owner', 'web'),
        }
        app = create_app(internal_api_token='test', product_service=Products(), illustration_reader=read,
                         illustration_lookup=lookup, client_credentials=credentials,
                         tenant_conversations=lambda principal: services[principal.tenant_id].for_principal(principal))

        def api_for(name):
            return TestClient(app, headers={'Authorization': 'Bearer ' + tokens[name]})

        with self.probe.gateway('tenant-crawl'), api_for('writer') as writer, api_for('reader') as reader:
            denied = self.finished(reader, self.submit(reader, 'deny', 'submit-documents', product_id=382))
            self.assertEqual(json.loads(denied['answer'])['code'], 'crawl_write_forbidden')
            self.assertEqual(len(tasks.list()), initial)
            first = self.finished(writer, self.submit(writer, 'submit', submit_marker, product_id=382))
            self.assert_completed(first)
            task, = first['crawl_tasks']
            task_id = task['task_id']
            self.assertEqual((task['status'], task['product_ids']), ('queued', [382]))
            self.assertEqual(json.loads(first['answer'])['task_id'], task_id)
            self.assertEqual(self.submit(writer, 'submit', submit_marker, product_id=382), first)
            self.assertEqual(self.history(writer, first['conversation_id'])['turns'][0]['crawl_tasks'], [task])
            self.assertEqual({task['id'] for task in tasks.list()} - initial_ids, {task_id})
            if redis:
                self.assertEqual(asyncio.run(queue.jobs()), [(f'crawl-{task_id}', {'taskId': task_id})])
            held = threading.Event()
            self.model.release['revoked-documents'] = held
            self.addCleanup(held.set)
            try:
                with api_for('revoked') as revoking:
                    pending = self.submit(revoking, 'revoke', 'revoked-documents', product_id=382)
                    _PROBE.wait_for(lambda: self.model.observed('revoked-documents'), 'admitted revoked client')
                    credentials.revoke('a', 'revoked')
            finally:
                held.set()
            revoked = self.finished(writer, pending)
            self.assertEqual(json.loads(revoked['answer'])['code'], 'crawl_write_forbidden')
            self.assertEqual(len(tasks.list()), initial + 1)

        marker = f'task-status {task_id}'
        with self.probe.gateway('tenant-crawl-restart'), other_probe.gateway('tenant-b-crawl'), \
                api_for('reader') as reader, api_for('foreign') as foreign:
            checked = self.finished(reader, self.submit(reader, 'check', marker, first['conversation_id']))
            self.assertEqual(json.loads(checked['answer']).get('task_id'), task_id, checked['answer'])
            blocked = self.finished(foreign, self.submit(foreign, 'check', marker))
            self.assertEqual(json.loads(blocked['answer'])['code'], 'task_not_found')
            self.assertEqual(foreign.get('/api/insurance/conversations/' + first['conversation_id']).status_code, 404)
            self.assertEqual(len(tasks.list()), initial + 1)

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

    def test_native_benefit_turns_resume_and_match_business_mcp(self):
        from baoxian_api.insurance_mcp import build_server

        prepare_benefit_profile(self.probe)
        credentials = ClientCredentials(self.directory / 'benefits-identity.sqlite3')
        token = credentials.issue('tenant', 'subject', 'business-mcp')
        app = benefit_app(self.directory, self.native, client_credentials=credentials)

        async def mcp_request(name, **arguments):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test',
                                         headers={'Authorization': f'Bearer {token}'}) as http:
                response = await build_server(http).call_tool(name, arguments)
                self.assertFalse(response.isError, response)
                return response.structuredContent

        scenarios = [
            ('normal', '请做合同给付演示。已知事实：' + json.dumps(DEATH_FACTS), {}, 'covered_death', '12400'),
            ('exclusion', '沿用事实重算合同给付，确认是投保人故意行为导致。',
             {'facts': dict(DEATH_FACTS, applicant_intent_caused_event=True)}, 'excluded_death_applicant_intent', '10200'),
            ('real', '请按真实合同核算合同给付，沿用首轮事实并说明实际假设及待核事项。', {}, 'covered_death', '12400'),
            ('strict', '请只按已核事实核算合同给付，不使用假设。', {'mode': 'strict'}, 'covered_death', None),
        ]
        with self.probe.gateway('benefit-tools'), patch('baoxian_api.benefits._registry', return_value=death_fixture()[1]):
            with TestClient(app, headers={'Authorization': 'Bearer test'}) as api:
                cid = None
                turns = []
                for key, message, overrides, branch, amount in scenarios:
                    with self.subTest(key=key):
                        turn = self.finished(api, self.submit(api, key, message, cid, PRODUCT if cid is None else None))
                        self.assert_completed(turn)
                        cid = turn['conversation_id']
                        actual = turn['benefit_result']
                        request = {'group_keys': [DEATH_GROUP], 'facts': DEATH_FACTS, **overrides}
                        expected = asyncio.run(mcp_request(
                            'calculate_insurance_benefits', product_id=PRODUCT, request=request))
                        self.assertEqual(actual, expected)
                        settlement = actual['groups'][0]['settlement']
                        self.assertEqual(settlement['branch_id'], branch)
                        if amount is None:
                            self.assertIsNone(settlement['amount'])
                            self.assertEqual(settlement['status'], 'missing_input')
                            self.assertIn('contract_in_force', settlement['missing_inputs'])
                            self.assertFalse(settlement['used_assumptions'])
                        else:
                            self.assertEqual(Decimal(settlement['amount']), Decimal(amount))
                        if key in {'normal', 'real'}:
                            self.assertEqual(set(settlement['used_assumptions']), set(DEATH_ASSUMPTIONS))
                            self.assertIn('采用假设和待核事项', turn['answer'])
                        self.assertEqual({call['name'] for call in self.tool_calls(turn)}, {
                            'get_insurance_benefit_requirements', 'calculate_insurance_benefits',
                        })
                        native = self.native.read_session_history(cid, order='oldest')['data']
                        tool_message = next(msg for msg in reversed(native) if msg['role'] == 'tool'
                                            and msg['tool_call_id'] == 'call-get_insurance_benefit_requirements')
                        schema = asyncio.run(mcp_request(
                            'get_insurance_benefit_requirements', product_id=PRODUCT, group_keys=[DEATH_GROUP]))
                        self.assertEqual(json.loads(tool_message['content']), schema)
                        self.assertIsNone(turn['result'])
                        turns.append(actual)
                self.assertEqual([turn['benefit_result'] for turn in self.history(api, cid)['turns']], turns)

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
