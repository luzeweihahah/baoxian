"""Exercise the public stdio entry point against the real, isolated HTTP API."""

import asyncio
from contextlib import asynccontextmanager, closing
from datetime import timedelta
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
import uvicorn
from baoxian_api.app import create_app
from baoxian_api.client_credentials import ClientCredentials
from baoxian_api.insurance_conversation import ConversationService, ConversationTools
from test_conversation_materials import MaterialDocuments, MaterialProducts
from test_insurance_conversation import ControlledRunner, RATE, lookup, read

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ModuleNotFoundError as exc:
    if exc.name != 'mcp':
        raise
    ClientSession = None


@unittest.skipIf(ClientSession is None, 'install the optional mcp extra')
class InsuranceMcpTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.credentials = ClientCredentials(self.directory / 'clients.sqlite3')
        self.token = self.credentials.issue('A', 'person-a', 'workbuddy')
        self.products = MaterialProducts()
        self.documents = MaterialDocuments()
        self.runner = ControlledRunner()
        self.conversations = ConversationService(self.directory, self.runner, self.runner)
        self.url = self.start_http(self.conversations)

    @staticmethod
    def snapshot(product_id):
        formulas = asyncio.run(read(product_id))
        return dict(formulas=formulas, rates=[RATE], gaps=[])

    def start_http(self, conversations):
        async def reader(product_id):
            return await asyncio.to_thread(self.snapshot, product_id)

        app = create_app(internal_api_token='mcp-test-token', product_service=self.products,
                         document_service=self.documents, client_credentials=self.credentials,
                         illustration_reader=reader, illustration_lookup=lookup,
                         conversation_service=conversations)
        listener = self.enterContext(socket.socket())
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level='critical', lifespan='off'))
        thread = Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
        thread.start()
        self.addCleanup(self.stop_http, server, thread)
        return f'http://127.0.0.1:{listener.getsockname()[1]}'

    def stop_http(self, server, thread):
        server.should_exit = True
        thread.join(5)
        self.assertFalse(thread.is_alive())

    @asynccontextmanager
    async def connect(self, token=None, *, assistant=True):
        args = ['-m', 'baoxian_api.insurance_mcp']
        environment = dict(os.environ, INSURANCE_MCP_BASE_URL=self.url,
                           INSURANCE_MCP_CLIENT_TOKEN=self.token if token is None else token,
                           INTERNAL_API_TOKEN='mcp-test-token')
        if assistant:
            args.append('--assistant')
            environment.update(INSURANCE_ASSISTANT_MCP_BASE_URL=self.url,
                               INTERNAL_API_TOKEN='mcp-test-token' if token is None else token)
        params = StdioServerParameters(
            command=sys.executable, args=args, env=environment,
        )
        with tempfile.TemporaryFile(mode='w+', encoding='utf-8', errors='replace') as errlog:
            try:
                async with stdio_client(params, errlog=errlog) as (reader, writer):
                    async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=10)) as client:
                        await client.initialize()
                        yield client
            except BaseException:
                errlog.seek(0)
                diagnostics = errlog.read().strip()
                if diagnostics:
                    print(diagnostics, file=sys.stderr)
                raise

    async def call(self, client, name, arguments, *, error=False):
        reply = await client.call_tool(name, arguments)
        self.assertEqual(reply.isError, error, reply.content)
        self.assertIsNotNone(reply.structuredContent, reply.content)
        return reply.structuredContent

    async def test_http_to_stdio_and_new_process_resume(self):
        async with self.connect() as client:
            discovered = await client.list_tools()
            self.assertEqual({tool.name for tool in discovered.tools}, {
                'insurance_chat', 'list_insurance_conversations', 'read_insurance_conversation',
            })
            async with httpx.AsyncClient(headers={'Authorization': 'Bearer mcp-test-token'}) as web:
                response = await web.post(self.url + '/api/insurance/chat', json={
                    'request_id': 'web-first', 'message': '试算', 'product_id': 382,
                })
            self.assertEqual(response.status_code, 200, response.text)
            first = response.json()
            handle = {'conversation_id': first['conversation_id']}
            self.assertEqual(first['result']['exit']['amount'], '1225.52')
            self.assertEqual((await self.call(client, 'read_insurance_conversation', handle))['turns'], [first])
            follow_up = dict(handle, request_id='mcp-follow-up', message='改成3000')
            second = await self.call(client, 'insurance_chat', follow_up)
            self.assertEqual(second['result']['exit']['amount'], '1838.28')
            self.assertEqual(second['conversation_id'], first['conversation_id'])

        async with self.connect() as client:
            self.assertEqual(await self.call(client, 'insurance_chat', follow_up), second)
            self.assertEqual(len(self.runner.calls), 2)
            third = await self.call(client, 'insurance_chat', dict(handle, request_id='new-process', message='改成1岁'))
            self.assertIsNone(third['result']['exit']['amount'])
            self.assertIn('投保年龄超出现价模型已验证范围', third['gaps'])
            listed = await self.call(client, 'list_insurance_conversations', {'limit': 1, 'offset': 0})
            self.assertEqual(listed['items'][0]['conversation_id'], first['conversation_id'])

        async with httpx.AsyncClient(headers={'Authorization': 'Bearer mcp-test-token'}) as web:
            response = await web.get(self.url + '/api/insurance/conversations/' + first['conversation_id'])
        self.assertEqual(response.json()['turns'], [first, second, third])

    async def test_default_business_stdio_without_gateway(self):
        before = self.conversations.path.read_bytes()
        await self.check_business_reads()
        self.assertTrue(self.conversations.path.read_bytes() == before)
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.runner.transcripts, {})

    async def check_business_reads(self):
        async with self.connect(assistant=False) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            self.assertEqual(set(tools), {
                'get_insurance_identity', 'search_insurance_products', 'get_insurance_product',
                'diagnose_product_materials', 'read_product_document', 'calculate_insurance_premium',
                'query_insurance_years', 'insurance_illustration',
            })
            self.assertTrue(all(tool.outputSchema and tool.outputSchema['type'] == 'object' for tool in tools.values()))
            self.assertTrue(all(tool.annotations.readOnlyHint for tool in tools.values()))
            identity = await self.call(client, 'get_insurance_identity', {})
            self.assertEqual((identity['tenant_id'], identity['principal_id'], identity['client_id']),
                             ('A', 'person-a', 'workbuddy'))
            search = await self.call(client, 'search_insurance_products', {'query': '同名', 'limit': 1})
            self.assertEqual([item['product_id'] for item in search['items']], [382])
            with patch.object(self.products, 'list', return_value=[]) as search_products:
                filtered = await self.call(client, 'search_insurance_products', {
                    'query': '同名', 'limit': 2, 'offset': 4, 'company_id': 7, 'status': 'on_sale',
                })
                self.assertEqual(filtered, {'items': []})
                search_products.assert_called_once_with(q='同名', limit=2, offset=4, company_id=7, status='on_sale')
            product = await self.call(client, 'get_insurance_product', {'product_id': 382})
            self.assertEqual((product['product_id'], product['filing_number']), (382, '382'))
            materials = await self.call(client, 'diagnose_product_materials', {'product_id': 382})
            self.assertEqual(materials['historical_documents'][0]['document_id'], 52)
            request = dict(document_id=52, page=1, section='1.2')
            document = await self.call(client, 'read_product_document', dict(product_id=382, request=request))
            self.assertEqual(document['source_sha256'], self.documents.digest)
            self.assertIn('No payment for the excluded events.', document['chunks'][0]['raw_text'])
            outside = await self.call(client, 'read_product_document', dict(product_id=383, request=request), error=True)
            self.assertEqual(outside['code'], 'document_outside_product')
            for output in (identity, search, product, materials, document):
                self.assertNotIn('answer', output)

    async def test_business_calculation_matches_http_and_hermes_projection(self):
        await self.check_business_calculations()

    async def check_business_calculations(self):
        conditions = dict(age=0, sex='male', payment_years=1, annual_premium='2000')
        query = dict(conditions, years=[0, 1], metrics=['cash_value'])
        cases = (
            ('calculate_insurance_premium', 'premium', 'conditions', conditions),
            ('query_insurance_years', 'years', 'query', query),
            ('insurance_illustration', 'full', 'conditions', conditions),
            ('query_insurance_years', 'years', 'query', dict(query, age=1)),
        )
        async with self.connect(assistant=False) as client, httpx.AsyncClient(
            base_url=self.url, headers={'Authorization': f'Bearer {self.token}'},
        ) as api:
            outputs = []
            for name, suffix, argument, data in cases:
                with self.subTest(name=name, age=data['age']):
                    result = await self.call(client, name, {'product_id': 382, argument: data})
                    direct = await api.post('/api/products/382/illustration/' + suffix, json=data)
                    self.assertEqual(direct.status_code, 200, direct.text)
                    handlers = {item['schema']['name']: item['handler'] for item in ConversationTools(
                        self.products, self.snapshot, lookup, 382, {},
                    ).definitions()}
                    self.assertEqual(result, direct.json())
                    self.assertEqual(result, await asyncio.to_thread(handlers[name], data))
                    self.assertNotIn('answer', result)
                    outputs.append(result)
            premium, years, full, missing = outputs
            self.assertEqual((premium['annual_premium'], premium['total_premium']), ('2000', '2000'))
            self.assertEqual(premium['rate_conversion']['derived_amount'], '5000')
            self.assertEqual(years['rows'], [{'year': 0, 'cash_value': '1225.5'}, {'year': 1, 'cash_value': '1225.5'}])
            self.assertEqual([row['policy_year'] for row in full['rows']], [1])
            self.assertEqual([row['cash_value'] for row in missing['rows']], [None, None])
            invalid = await client.call_tool('query_insurance_years', dict(product_id=382, query=conditions))
            self.assertTrue(invalid.isError)

    @unittest.skipUnless(os.environ.get('BAOXIAN_TEST_HERMES_SOURCE') and os.environ.get('BAOXIAN_TEST_HERMES_DEPS'),
                         'set BAOXIAN_TEST_HERMES_SOURCE and BAOXIAN_TEST_HERMES_DEPS')
    async def test_business_tools_after_stopping_the_native_gateway(self):
        from baoxian_api.agent_runtime.gateway_client import GatewayClient
        from baoxian_api.insurance_gateway import GatewayConversationService
        from test_insurance_gateway_native import _DEPS, _PROBE, _SOURCE

        source = Path(_SOURCE)
        for file, digest in _PROBE.PINNED_FILES.items():
            self.assertEqual(_PROBE.hashlib.sha256((source / file).read_bytes()).hexdigest(), digest)
        model = self.enterContext(_PROBE.FixtureModel())
        model_thread = Thread(target=model.serve_forever, daemon=True)
        model_thread.start()
        self.addCleanup(model_thread.join, 3)
        self.addCleanup(model.shutdown)
        home = self.directory / 'test-hermes'
        probe = _PROBE.Probe(SimpleNamespace(source=source, deps=Path(_DEPS), run_dir=home,
                                             in_place=False), model)
        self.addCleanup(probe.client.close)

        def start_and_stop_gateway():
            executable = os.environ.get('BAOXIAN_TEST_HERMES_PYTHON', sys.executable)
            with patch.object(_PROBE, 'sys', SimpleNamespace(executable=executable)), probe.gateway('mt03'):
                return probe.session()

        session_id = await asyncio.to_thread(start_and_stop_gateway)
        self.assertTrue(session_id)
        with self.assertRaises(httpx.RequestError):
            await asyncio.to_thread(probe.client.get, '/health', timeout=0.5)
        native = GatewayClient(str(probe.client.base_url), probe.env['API_SERVER_KEY'], timeout=1)
        self.addCleanup(native.close)
        conversations = GatewayConversationService(self.directory / 'gateway-conversations', native)
        self.url = self.start_http(conversations)
        app_before = conversations.path.read_bytes()

        def native_counts():
            with closing(sqlite3.connect((home / 'state.db').as_uri() + '?mode=ro', uri=True)) as db:
                return tuple(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                             for table in ('sessions', 'messages'))

        before = native_counts()
        self.assertGreaterEqual(before[0], 1)
        model_calls = len(model.calls)
        await self.check_business_reads()
        await self.check_business_calculations()
        self.assertEqual(native_counts(), before)
        self.assertEqual(len(model.calls), model_calls)
        self.assertTrue(conversations.path.read_bytes() == app_before)

    async def test_business_credentials_and_identity_overrides(self):
        for tenant, principal, client_id, token in (
            ('A', 'person-a', 'web', self.credentials.issue('A', 'person-a', 'web')),
            ('B', 'person-b', 'workbuddy', self.credentials.issue('B', 'person-b', 'workbuddy')),
        ):
            async with self.connect(token, assistant=False) as client:
                result = await self.call(client, 'get_insurance_identity', {})
                self.assertEqual((result['tenant_id'], result['principal_id'], result['client_id']),
                                 (tenant, principal, client_id))
        async with self.connect('bxclient_' + '0' * 64, assistant=False) as client:
            unauthorized = await self.call(client, 'get_insurance_product', {'product_id': 382}, error=True)
            self.assertEqual(unauthorized['code'], 'unauthorized')
        with patch('baoxian_api.client_credentials.time.time', return_value=100):
            expired = self.credentials.issue('A', 'person-a', 'expired', expires_in=60)
        async with self.connect(expired, assistant=False) as client:
            identity = await self.call(client, 'get_insurance_identity', {}, error=True)
            self.assertEqual(identity['code'], 'unauthorized')
        async with httpx.AsyncClient(base_url=self.url, headers={'Authorization': f'Bearer {self.token}'}) as api:
            spoofed = await api.get('/api/insurance/products', params={'query': '同名', 'tenant_id': 'B'})
            self.assertEqual(spoofed.status_code, 403)
            self.assertEqual((await api.get('/api/products')).status_code, 403)
            self.assertEqual((await api.get('/api/insurance/conversations')).status_code, 403)
        async with self.connect(assistant=False) as client:
            forbidden = await self.call(client, 'get_insurance_identity', {'tenant_id': 'B'}, error=True)
            self.assertEqual(forbidden['code'], 'validation_error')
            rotated = self.credentials.rotate('A', 'workbuddy')
            replaced = await self.call(client, 'get_insurance_identity', {}, error=True)
            self.assertEqual(replaced['code'], 'unauthorized')
        async with self.connect(rotated, assistant=False) as client:
            own = await self.call(client, 'get_insurance_identity', {})
            self.assertEqual((own['tenant_id'], own['principal_id'], own['client_id']), ('A', 'person-a', 'workbuddy'))
            self.credentials.revoke('A', 'workbuddy')
            revoked = await self.call(client, 'get_insurance_identity', {}, error=True)
            self.assertEqual(revoked['code'], 'unauthorized')

    async def test_http_errors_keep_codes_and_failed_turn_receipts(self):
        async with self.connect(token='wrong') as client:
            unauthorized = await self.call(client, 'list_insurance_conversations', {}, error=True)
            self.assertEqual(unauthorized['code'], 'unauthorized')

        async with self.connect() as client:
            missing = await self.call(client, 'read_insurance_conversation', {'conversation_id': 'unknown'}, error=True)
            self.assertEqual(missing['code'], 'conversation_not_found')
            invalid = await client.call_tool('insurance_chat', {'message': '试算'})
            self.assertTrue(invalid.isError)

            args = {'request_id': 'first', 'message': '试算', 'product_id': 382}
            first = await self.call(client, 'insurance_chat', args)
            conflict = await self.call(client, 'insurance_chat', dict(args, message='改成3000'), error=True)
            self.assertEqual(conflict['code'], 'request_conflict')
            failed_args = dict(conversation_id=first['conversation_id'], request_id='failure', message='timeout')
            failed = await self.call(client, 'insurance_chat', failed_args, error=True)
            self.assertEqual((failed['status'], failed['error']['code']), ('failed', 'turn_failed'))
            self.assertNotIn('private provider error', str(failed))
            self.assertEqual(await self.call(client, 'insurance_chat', failed_args, error=True), failed)
            self.assertEqual(len(self.runner.calls), 2)

    async def test_running_replay_and_busy_keep_one_history_entry(self):
        async with self.connect() as client:
            first = await self.call(client, 'insurance_chat', {
                'request_id': 'first', 'message': '试算', 'product_id': 382,
            })
            args = dict(conversation_id=first['conversation_id'], request_id='blocked', message='block')
            pending = asyncio.create_task(self.call(client, 'insurance_chat', args))
            try:
                self.assertTrue(await asyncio.to_thread(self.runner.started.wait, 4))
                running = await self.call(client, 'insurance_chat', args)
                self.assertEqual(running['status'], 'running')
                conversation_id = running['conversation_id']
                busy = await self.call(client, 'insurance_chat', {
                    'request_id': 'other', 'message': '改成3000', 'conversation_id': conversation_id,
                }, error=True)
                self.assertEqual(busy['code'], 'conversation_busy')
            finally:
                self.runner.finish.set()
                completed = await pending
            self.assertEqual(completed['turn_id'], running['turn_id'])
            history = await self.call(client, 'read_insurance_conversation', {
                'conversation_id': completed['conversation_id'],
            })
            self.assertEqual(history['turns'], [first, completed])
            self.assertEqual(len(self.runner.calls), 2)

    def test_configuration_requires_own_token_and_loopback_origin(self):
        for assistant, url, client_token, assistant_token, expected in (
            (False, 'http://192.0.2.1:3001', self.token, 'mcp-test-token', 'loopback'),
            (False, self.url, '', 'mcp-test-token', 'INSURANCE_MCP_CLIENT_TOKEN'),
            (False, self.url, 'mcp-test-token', '', 'INSURANCE_MCP_CLIENT_TOKEN'),
            (True, '', self.token, 'mcp-test-token', 'INSURANCE_ASSISTANT_MCP_BASE_URL'),
            (True, 'http://192.0.2.1:3001', self.token, 'mcp-test-token', 'loopback'),
            (True, self.url, self.token, self.token, 'INTERNAL_API_TOKEN'),
        ):
            with self.subTest(assistant=assistant, url=url, expected=expected):
                args = [sys.executable, '-m', 'baoxian_api.insurance_mcp']
                if assistant:
                    args.append('--assistant')
                result = subprocess.run(
                    args, env=dict(os.environ, INTERNAL_API_TOKEN=assistant_token,
                                   INSURANCE_MCP_CLIENT_TOKEN=client_token,
                                   INSURANCE_MCP_BASE_URL=self.url if assistant else url,
                                   INSURANCE_ASSISTANT_MCP_BASE_URL=url),
                    input=b'', capture_output=True, timeout=5,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b'')
                self.assertIn(expected.encode(), result.stderr)
                self.assertNotIn(b'mcp-test-token', result.stderr)
                self.assertFalse(self.token.encode() in result.stderr)
