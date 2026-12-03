import asyncio
from functools import partial
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest

import httpx
from fastapi.testclient import TestClient

from baoxian_api.agent_runtime.gateway_client import GatewayClient
from baoxian_api.app import create_app
from baoxian_api.client_credentials import ClientCredentials
from baoxian_api.insurance_conversation import ConversationService, TurnInput, TurnStream
from baoxian_api.insurance_gateway import GatewayConversationService
from test_insurance_conversation import ControlledRunner, Products, lookup, read


class GatewayConversationTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.requests = []
        self.runs = {}
        self.by_key = {}
        self.drop_ack = True
        self.stopped = Event()
        self.gateway = GatewayClient('http://127.0.0.1', 'test', transport=httpx.MockTransport(self.native))
        self.addCleanup(self.gateway.close)

    def native(self, request):
        path = request.url.path
        if request.method == 'POST' and path == '/api/sessions':
            return httpx.Response(201, json={'session': {'id': 'native-A'}})
        if path == '/v1/runs':
            key = request.headers['Idempotency-Key']
            payload = json.loads(request.content)
            self.requests.append((key, payload))
            run_id = self.by_key.setdefault(key, 'run-' + str(len(self.by_key)))
            self.runs.setdefault(run_id, dict(run_id=run_id, status='queued', session_id=payload['session_id']))
            if self.drop_ack and len(self.requests) == 1:
                raise httpx.ReadError('lost accepted response')
            return httpx.Response(202, json=self.runs[run_id])
        parts = path.split('/')
        if len(parts) == 5 and parts[-1] == 'events':
            return httpx.Response(200, stream=self.stream(parts[3]),
                                  headers={'Content-Type': 'text/event-stream'})
        if len(parts) == 5 and parts[-1] == 'stop':
            state = self.runs[parts[3]]
            state.update(status='cancelled')
            self.stopped.set()
            return httpx.Response(200, json=state)
        if len(parts) == 5 and parts[-1] == 'resolve-unknown':
            state = self.runs[parts[3]]
            assert json.loads(request.content) == {'admission_id': 'claim', 'execution_generation': 3}
            state.update(status='cancelled')
            return httpx.Response(200, json={})
        if len(parts) == 4 and parts[2] == 'runs':
            return httpx.Response(200, json=self.runs[parts[3]])
        raise AssertionError(request)

    def stream(self, run_id):
        stopped = self.stopped

        class ActiveEvents(httpx.SyncByteStream):
            def __iter__(self):
                event = json.dumps(dict(run_id=run_id, event='message.delta', delta='部分回复'))
                yield f'data: {event}\n\n'.encode()
                if not stopped.wait(3):
                    raise AssertionError('Disconnect did not forward native stop')

        return ActiveEvents()

    def client(self, service=None):
        if service is None:
            service = GatewayConversationService(self.path, self.gateway, wait_seconds=0)
        return TestClient(create_app(internal_api_token='test', product_service=Products(),
                                    illustration_reader=read, illustration_lookup=lookup,
                                    conversation_service=service),
                          headers={'Authorization': 'Bearer test'})

    def test_lost_ack_pending_replay_and_unknown_after_restart(self):
        payload = dict(request_id='测试', message='试算', product_id=382)
        with self.client() as first:
            pending = first.post('/api/insurance/chat', json=payload)
        self.assertEqual(pending.status_code, 202, pending.text)
        self.assertEqual(pending.json()['status'], 'running')
        with self.client() as reopened:
            history = reopened.get('/api/insurance/conversations/native-A')
            self.assertEqual(history.json()['turns'], [pending.json()])
            self.assertEqual(len(self.requests), 1)
            replay = reopened.post('/api/insurance/chat', json=payload)
            self.assertEqual(replay.status_code, 202, replay.text)
            self.assertEqual(replay.json(), pending.json())
            self.assertEqual(self.requests[0], self.requests[1])
            self.assertEqual(len(self.runs), 1)
            conflict = reopened.post('/api/insurance/chat', json={**payload, 'message': 'different'})
            self.assertEqual(conflict.status_code, 409, conflict.text)
            self.runs['run-0'].update(status='unknown', admission_id='claim', execution_generation=3)
            history = reopened.get('/api/insurance/conversations/native-A')
            self.assertEqual(history.json()['turns'][0]['status'], 'interrupted')
            self.assertIsNone(history.json()['product_id'])
            self.assertIsNone(history.json()['turns'][0]['result'])

    def test_existing_embedded_session_keeps_its_native_id_and_receipts(self):
        runner = ControlledRunner()
        embedded = ConversationService(self.path, runner, runner)
        with self.client(embedded) as legacy:
            first = legacy.post('/api/insurance/chat', json=dict(request_id='a', message='试算', product_id=382))
            self.assertEqual(first.status_code, 200, first.text)
        receipt = first.json()
        cid = receipt['conversation_id']
        gateway = GatewayConversationService(self.path, self.gateway, legacy=embedded, wait_seconds=0)
        with self.client(gateway) as switched:
            history = switched.get('/api/insurance/conversations/' + cid)
            self.assertEqual(history.json()['turns'], [receipt])
            follow = switched.post('/api/insurance/chat', json=dict(request_id='b', message='改成3000',
                                                                    conversation_id=cid))
            self.assertEqual(follow.status_code, 200, follow.text)
            self.assertEqual(follow.json()['conversation_id'], cid)
            self.assertEqual(follow.json()['result']['exit']['amount'], '1838.28')
        self.assertEqual(self.requests, [])

    def test_tenant_conversation_routes_reject_other_tenants_and_owners(self):
        self.drop_ack = False
        tenants = {tenant: GatewayConversationService(self.path / tenant, self.gateway, tenant_id=tenant,
                                                      runtime_id=tenant, wait_seconds=0)
                   for tenant in ('a', 'b')}
        credentials = ClientCredentials(self.path / 'credentials.sqlite3')
        app = create_app(internal_api_token='test', client_credentials=credentials,
                         tenant_conversations=lambda principal: tenants[principal.tenant_id].for_principal(principal))
        owner = credentials.issue('a', 'owner', 'web')
        other_tokens = (credentials.issue('b', 'owner', 'web'), credentials.issue('a', 'peer', 'peer-web'))
        with TestClient(app, headers={'Authorization': f'Bearer {owner}'}) as client:
            chat = '/api/insurance/chat'
            conversations = '/api/insurance/conversations'
            pending = client.post(chat, json={'request_id': 'first', 'message': '试算'})
            self.assertEqual(pending.status_code, 202, pending.text)
            receipt = pending.json()
            cid = receipt['conversation_id']
            conversation = f'{conversations}/{cid}'
            turn = f'{conversation}/turns/{receipt["turn_id"]}'
            for token in other_tokens:
                headers = {'Authorization': f'Bearer {token}'}
                self.assertEqual(client.get(conversations, headers=headers).json(), {'items': []})
                self.assertEqual(client.get(conversation, headers=headers).status_code, 404)
                self.assertEqual(client.get(f'{turn}/events', headers=headers).status_code, 404)
                self.assertEqual(client.post(f'{turn}/cancel', headers=headers).status_code, 404)
                payload = {'request_id': 'foreign', 'message': '续聊', 'conversation_id': cid}
                for accept in ('application/json', 'text/event-stream'):
                    response = client.post(chat, json=payload, headers={**headers, 'Accept': accept})
                    self.assertEqual(response.status_code, 404, response.text)
            self.assertEqual(len(self.requests), 1)
            self.assertFalse(self.stopped.is_set())
            self.assertEqual(client.get(conversation).status_code, 200)
            self.assertEqual(client.post(f'{turn}/cancel').json()['status'], 'interrupted')
            self.assertTrue(self.stopped.is_set())

    def test_stream_disconnect_stops_its_native_run(self):
        self.drop_ack = False
        service = GatewayConversationService(self.path, self.gateway, wait_seconds=0)
        submit = partial(service.submit, TurnInput(request_id='streaming', message='试算'), Products(), None, lookup)

        async def disconnect():
            stream = TurnStream(asyncio.get_running_loop())
            frames = stream.frames(submit)
            self.assertIn('部分回复', await anext(frames))
            await frames.aclose()
            self.assertTrue(await asyncio.to_thread(self.stopped.wait, 3))

        asyncio.run(disconnect())
        with self.client(service) as client:
            history = client.get('/api/insurance/conversations/native-A').json()
        self.assertEqual(history['turns'][0]['status'], 'interrupted')
