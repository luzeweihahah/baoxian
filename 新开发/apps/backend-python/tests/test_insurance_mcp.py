"""Exercise the public stdio entry point against the real, isolated HTTP API."""

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import os
import socket
import subprocess
import sys
import tempfile
from threading import Thread
import unittest

import httpx
import uvicorn
from baoxian_api.app import create_app
from baoxian_api.insurance_conversation import ConversationService
from test_insurance_conversation import ControlledRunner, Products, lookup, read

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
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.runner = ControlledRunner()
        app = create_app(internal_api_token='mcp-test-token', product_service=Products(),
                         illustration_reader=read, illustration_lookup=lookup,
                         conversation_service=ConversationService(directory, self.runner, self.runner))
        listener = self.enterContext(socket.socket())
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        self.url = f'http://127.0.0.1:{listener.getsockname()[1]}'
        server = uvicorn.Server(uvicorn.Config(app, log_level='critical', lifespan='off'))
        thread = Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
        thread.start()
        self.addCleanup(self.stop_http, server, thread)

    def stop_http(self, server, thread):
        server.should_exit = True
        thread.join(5)
        self.assertFalse(thread.is_alive())

    @asynccontextmanager
    async def connect(self, token='mcp-test-token'):
        params = StdioServerParameters(
            command=sys.executable, args=['-m', 'baoxian_api.insurance_mcp'],
            env=dict(os.environ, INSURANCE_MCP_BASE_URL=self.url, INTERNAL_API_TOKEN=token),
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
                'insurance_chat', 'list_insurance_conversations',
                'read_insurance_conversation', 'calculate_insurance_premium', 'query_insurance_years', 'insurance_illustration',
            })
            async with httpx.AsyncClient(headers={'Authorization': 'Bearer mcp-test-token'}) as web:
                response = await web.post(self.url + '/api/insurance/chat', json={
                    'request_id': 'web-first', 'message': '试算', 'product_id': 382,
                })
            self.assertEqual(response.status_code, 200, response.text)
            first = response.json()
            handle = {'conversation_id': first['conversation_id']}
            self.assertEqual(first['result']['exit']['amount'], '1225.52')
            conditions = dict(age=0, sex='male', payment_years=1, annual_premium='2000')
            quote = await self.call(client, 'calculate_insurance_premium', dict(product_id=382, conditions=conditions))
            self.assertEqual((quote['annual_premium'], quote['total_premium']), ('2000', '2000'))
            self.assertNotIn('rows', quote)
            query = dict(conditions, years=[0, 1], metrics=['cash_value'])
            points = await self.call(client, 'query_insurance_years', dict(product_id=382, query=query))
            self.assertEqual(points['rows'], [{'year': 0, 'cash_value': '1225.5'}, {'year': 1, 'cash_value': '1225.5'}])
            async with httpx.AsyncClient(headers={'Authorization': 'Bearer mcp-test-token'}) as web:
                direct = await web.post(self.url + '/api/products/382/illustration/years', json=query)
            self.assertEqual(direct.json(), points)
            full = await self.call(client, 'insurance_illustration', dict(product_id=382, conditions=conditions))
            self.assertEqual([row['policy_year'] for row in full['rows']], [1])
            self.assertEqual(full['display'], 'full')
            invalid = await client.call_tool('query_insurance_years', dict(product_id=382, query=conditions))
            self.assertTrue(invalid.isError)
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

    def test_configuration_rejects_non_loopback_and_missing_token(self):
        for url, token, expected in (
            ('http://192.0.2.1:3001', 'test-token', 'loopback'),
            (self.url, '', 'INTERNAL_API_TOKEN'),
        ):
            with self.subTest(url=url):
                result = subprocess.run(
                    [sys.executable, '-m', 'baoxian_api.insurance_mcp'],
                    env=dict(os.environ, INTERNAL_API_TOKEN=token, INSURANCE_MCP_BASE_URL=url),
                    input=b'', capture_output=True, timeout=5,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b'')
                self.assertIn(expected.encode(), result.stderr)
                self.assertNotIn(b'test-token', result.stderr)
