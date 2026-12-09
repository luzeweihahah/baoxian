import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest
from pathlib import Path
from threading import Lock
from uuid import uuid4
from unittest.mock import AsyncMock, Mock

import httpx
from fastapi.testclient import TestClient

from baoxian_api.app import create_app
from baoxian_api.client_credentials import ClientCredentials
from baoxian_api.conversation_crawl import ConversationCrawlTasks, TenantCrawlAccess
from baoxian_api.identity import TenantPrincipal
from baoxian_api.queue import BullMQTaskQueue, OnDemandBullMQTaskQueue
from baoxian_api.tasks import MySQLTaskService
from baoxian_api.insurance_conversation import ConversationService, ConversationTools
from test_insurance_conversation import ControlledRunner, Products, lookup, read


class CrawlProducts(Products):
    def get(self, product_id):
        return {**super().get(product_id), 'companyId': 7 if product_id == 382 else 8}


class CrawlRunner(ControlledRunner):
    def __call__(self, message, instructions, conversation_id, turn_id, checkpoint, tools, **kwargs):
        handlers = {tool['schema']['name']: tool['handler'] for tool in tools}
        if message == '查询进度':
            result = handlers['get_crawl_task']({'task_id': 56})
        else:
            result = handlers['submit_company_document_task']({})
            assert result == handlers['submit_company_document_task']({'product_ids': [382, 382]})
            if message == '提交后回合失败':
                return {'status': 'failed'}
        return self.complete(conversation_id, checkpoint, message, json.dumps(result))


class ConversationCrawlTests(unittest.TestCase):
    def test_submit_and_check_through_conversation_and_preserve_task_on_failure(self):
        calls = []

        def task_api(request):
            self.assertEqual(request.headers['Authorization'], 'Bearer crawl-token')
            calls.append((request.method, request.url.path))
            if request.method == 'POST':
                self.assertEqual(json.loads(request.content), dict(type='company_documents', companyId=7,
                                                                  productIds=[382]))
                return httpx.Response(202, json=dict(id=56, type='company_documents', status='queued'))
            return httpx.Response(200, json=dict(id=56, type='company_documents', status='partial_failed',
                                                readCount=3, units=[dict(state='failed', unitKey='product:382',
                                                                        lastError='官网返回 502')]))

        with tempfile.TemporaryDirectory() as directory:
            client = ConversationCrawlTasks('http://127.0.0.1:3001', 'crawl-token', transport=httpx.MockTransport(task_api))
            runner = CrawlRunner()
            app = create_app(internal_api_token='chat-token', product_service=CrawlProducts(), illustration_reader=read,
                             illustration_lookup=lookup,
                             conversation_service=ConversationService(directory, runner, runner, crawl_tasks=client))
            with TestClient(app, headers={'Authorization': 'Bearer chat-token'}) as api:
                body = dict(request_id='submit', message='补抓资料', product_id=382)
                first = api.post('/api/insurance/chat', json=body).json()
                task, = first['crawl_tasks']
                self.assertEqual((task['task_id'], task['status']), (56, 'queued'))
                self.assertEqual(api.post('/api/insurance/chat', json=body).json(), first)
                lookup_body = dict(request_id='status', message='查询进度', conversation_id=first['conversation_id'])
                second = api.post('/api/insurance/chat', json=lookup_body).json()
                status = json.loads(second['answer'])
                self.assertEqual((status['status'], status['read_count'], status['unit_counts']),
                                 ('partial_failed', 3, {'failed': 1}))
                self.assertEqual(status['failed_units'][0]['reason'], '官网返回 502')
                failed = api.post('/api/insurance/chat', json={**body, 'request_id': 'failed',
                                                              'message': '提交后回合失败'})
                self.assertEqual(failed.status_code, 503)
                self.assertEqual(failed.json()['crawl_tasks'][0]['task_id'], 56)
        self.assertEqual(calls, [('POST', '/api/crawl-tasks'), ('GET', '/api/crawl-tasks/56'),
                                 ('POST', '/api/crawl-tasks')])

    def test_invalid_scope_and_uncertain_submission(self):
        crawl_tasks = Mock()
        tools = ConversationTools(CrawlProducts(), None, None, None, {}, crawl_tasks=crawl_tasks)
        handlers = {tool['schema']['name']: tool['handler'] for tool in tools.definitions()}
        submit = handlers['submit_company_document_task']
        self.assertEqual(submit({})['code'], 'invalid_products')
        self.assertEqual(submit({'product_ids': [True]})['code'], 'invalid_products')
        self.assertEqual(submit({'product_ids': []})['code'], 'invalid_products')
        self.assertEqual(submit({'product_ids': [382, 383]})['code'], 'invalid_company_scope')
        self.assertEqual(submit({'product_ids': [184]})['code'], 'product_not_found')
        self.assertEqual(handlers['get_crawl_task']({'task_id': '../'})['code'], 'invalid_task_id')
        crawl_tasks.submit.assert_not_called()
        crawl_tasks.get.assert_not_called()
        crawl_tasks.submit.return_value = {'code': 'submission_unconfirmed', 'error': '核对任务列表'}
        tools.select(382)
        uncertain = submit({})
        self.assertEqual(submit({'product_ids': [382]}), uncertain)
        self.assertEqual(tools.receipt()['crawl_tasks'], [uncertain])
        crawl_tasks.submit.assert_called_once_with(7, [382])

    def test_preserves_domain_error_and_does_not_retry_uncertain_post(self):
        transport = Mock(side_effect=[httpx.Response(400, json={'code': 'company_site_missing', 'message': '官网未配置'}),
                                      httpx.ReadTimeout('no confirmation')])
        client = ConversationCrawlTasks('http://127.0.0.1:3001', 'crawl-token', transport=httpx.MockTransport(transport))
        self.assertEqual(client.submit(7, [382])['code'], 'company_site_missing')
        self.assertEqual(client.submit(7, [382])['code'], 'submission_unconfirmed')
        self.assertEqual(transport.call_count, 2)


class TenantCrawlTests(unittest.TestCase):
    def test_authorized_tenant_uses_restricted_collection_endpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            credentials = ClientCredentials(Path(directory) / 'credentials.sqlite3')
            token = credentials.issue('a', 'owner', 'web')
            access = Mock()
            access.submit = AsyncMock(
                return_value={'task_id': 56, 'status': 'queued', 'product_ids': [382]})
            app = create_app(internal_api_token='admin', client_credentials=credentials, crawl_access=access)
            with TestClient(app, headers={'Authorization': f'Bearer {token}'}) as api:
                response = api.post('/api/insurance/crawl-tasks',
                                    json={'product_ids': [382], 'request_id': 'fixture-1'})
                self.assertEqual(response.status_code, 202, response.text)
                self.assertEqual(response.json()['task_id'], 56)
            principal, products, request = access.submit.await_args.args
            self.assertEqual((principal.tenant_id, principal.principal_id, principal.client_id),
                             ('a', 'owner', 'web'))
            self.assertEqual((products, request), ([382], 'fixture-1'))


class CrawlCompanies:
    def list(self):
        return [{'id': company_id, 'name': f'Fixture {company_id}', 'officialSiteUrl': 'https://fixture.invalid'}
                for company_id in (7, 8)]


class ScopedCrawlProducts(CrawlProducts):
    def list(self, *, company_id=None, **search):
        if company_id is None:
            return super().list(**search)
        return [self.get(value) for value in (382, 383) if self.get(value)['companyId'] == company_id]


def fixture_task_service(database, queue):
    if '/baoxian_mt06_' not in database:
        raise ValueError('must use a dedicated fixture database')
    settings = Mock()
    settings.get.return_value = dict(globalConcurrency=1, domainIntervalMs=100, requestTimeoutMs=100,
                                     retryAttempts=0, associationCrawlEnabled=False)
    return MySQLTaskService(database, settings=settings, queue=queue)


class SimulatedCrawlQueue:
    def __init__(self):
        self.jobs = set()
        self.lock = Lock()
        self.unavailable = False
        self.probe_unavailable = False

    async def enqueue_once(self, task_id):
        with self.lock:
            if self.unavailable:
                raise ConnectionError('fixture queue is unavailable')
            self.jobs.add(task_id)

    async def enqueue(self, task_id):
        await self.enqueue_once(task_id)

    async def contains_task(self, task_id):
        if self.probe_unavailable:
            raise ConnectionError('fixture queue cannot confirm task')
        return task_id in self.jobs


class UnconfirmedCrawlQueue(OnDemandBullMQTaskQueue):
    def __init__(self, redis_url, queue_name, *, write_first):
        super().__init__(redis_url, queue_name)
        self.write_first = write_first
        self.unconfirmed = True

    async def enqueue_once(self, task_id):
        if self.unconfirmed:
            if self.write_first:
                await super().enqueue_once(task_id)
            raise ConnectionError('fixture lost enqueue confirmation')
        await super().enqueue_once(task_id)

    async def contains_task(self, task_id):
        if self.unconfirmed:
            self.unconfirmed = False
            raise ConnectionError('fixture could not check the first enqueue')
        return await super().contains_task(task_id)

    async def jobs(self):
        queue = BullMQTaskQueue(self.redis_url, self.queue_name)
        try:
            return [(job.id, job.data) for job in await queue.queue.getJobs(['waiting'])]
        finally:
            await queue.close()


@unittest.skipUnless(os.environ.get('BAOXIAN_TEST_OWNED_CRAWL_DB') and os.environ.get('BAOXIAN_TEST_CRAWL_REDIS'),
                     'requires isolated MySQL and Redis for crawl recovery')
class ConversationCrawlRecoveryTests(unittest.TestCase):
    def test_tool_recovers_original_task_and_job_in_same_turn(self):
        database = os.environ['BAOXIAN_TEST_OWNED_CRAWL_DB']
        for write_first in (False, True):
            with self.subTest(write_first=write_first):
                queue = UnconfirmedCrawlQueue(os.environ['BAOXIAN_TEST_CRAWL_REDIS'], 'mt08r2-' + uuid4().hex,
                                             write_first=write_first)
                tasks = fixture_task_service(database, queue)
                access = TenantCrawlAccess(tasks, CrawlCompanies(), ScopedCrawlProducts(), {'a': {'web'}})
                client = access.for_turn(TenantPrincipal(tenant_id='a', principal_id='owner', client_id='web'), uuid4().hex)
                tools = ConversationTools(ScopedCrawlProducts(), None, None, None, {}, crawl_tasks=client)
                handlers = {tool['schema']['name']: tool['handler'] for tool in tools.definitions()}
                submit = handlers['submit_company_document_task']
                before = {task['id'] for task in tasks.list()}

                uncertain = submit({'product_ids': [382]})
                self.assertEqual(uncertain['code'], 'submission_unconfirmed')
                self.assertEqual(tools.receipt()['crawl_tasks'], [uncertain])
                task_id, = {task['id'] for task in tasks.list()} - before
                expected_jobs = [(f'crawl-{task_id}', {'taskId': task_id})]
                self.assertEqual(asyncio.run(queue.jobs()), expected_jobs if write_first else [])

                recovered = submit({'product_ids': [382, 382]})
                self.assertEqual(recovered.get('task_id'), task_id, recovered)
                self.assertEqual(tools.receipt()['crawl_tasks'], [recovered])
                self.assertEqual(submit({'product_ids': [382]}), recovered)
                self.assertEqual(handlers['get_crawl_task']({'task_id': task_id}), recovered)
                self.assertEqual({task['id'] for task in tasks.list()} - before, {task_id})
                self.assertEqual(asyncio.run(queue.jobs()), expected_jobs)


@unittest.skipUnless(os.environ.get('BAOXIAN_TEST_OWNED_CRAWL_DB'), 'requires an isolated MT06 crawl database')
class OwnedCrawlStorageTests(unittest.TestCase):
    def test_task_counts_recovery_and_private_receipts(self):
        database = os.environ['BAOXIAN_TEST_OWNED_CRAWL_DB']
        queue = SimulatedCrawlQueue()
        tasks = fixture_task_service(database, queue)
        companies, products = CrawlCompanies(), ScopedCrawlProducts()
        access = TenantCrawlAccess(tasks, companies, products, {'a': {'web'}, 'b': {'mcp'}})
        initial = len(tasks.list())
        with tempfile.TemporaryDirectory() as directory:
            credentials = ClientCredentials(Path(directory) / 'credentials.sqlite3')
            a = credentials.issue('a', 'owner', 'web')
            same_owner = credentials.issue('a', 'owner', 'mcp')
            same_tenant = credentials.issue('a', 'different-owner', 'other')
            b = credentials.issue('b', 'owner', 'mcp')
            app = create_app(internal_api_token='admin', client_credentials=credentials, crawl_access=access,
                             task_service=tasks, company_service=companies, product_service=products)

            def auth(token):
                return {'Authorization': f'Bearer {token}'}

            route = '/api/insurance/crawl-tasks'
            with TestClient(app) as client:
                body = {'product_ids': [382, 382], 'request_id': 'race-' + uuid4().hex}
                denied = client.post(route, headers=auth(same_owner), json=body)
                self.assertEqual((denied.status_code, denied.json()['code']), (403, 'crawl_write_forbidden'))
                self.assertEqual(len(tasks.list()), initial)
                self.assertEqual(client.post(route, headers=auth(a), json={**body, 'product_ids': [True]}).status_code, 400)
                spoofed = client.post(route, headers=auth(a), json={**body, 'tenant_id': 'b'})
                self.assertEqual(spoofed.status_code, 400)
                self.assertEqual(client.post(route, headers=auth(a),
                                             json={**body, 'product_ids': [382, 383]}).status_code, 400)

                with ThreadPoolExecutor(max_workers=4) as executor:
                    responses = list(executor.map(lambda _: client.post(route, headers=auth(a), json=body), range(4)))
                self.assertEqual([item.status_code for item in responses], [202] * 4)
                ids = {item.json()['task_id'] for item in responses}
                self.assertEqual(len(ids), 1)
                task_id, = ids
                self.assertEqual(len(tasks.list()), initial + 1)
                self.assertEqual(queue.jobs, {task_id})
                status_url = f'{route}/{task_id}'
                owned = client.get(status_url, headers=auth(same_owner))
                self.assertEqual((owned.status_code, owned.json()['product_ids']), (200, [382]))
                self.assertEqual(owned.json()['unit_counts'], {'pending': 1})
                missing = client.get(f'{route}/{task_id + 100000}', headers=auth(b))
                for token in (b, same_tenant):
                    response = client.get(status_url, headers=auth(token))
                    self.assertEqual((response.status_code, response.json()), (404, missing.json()))
                self.assertEqual(client.get(f'/api/crawl-tasks/{task_id}', headers=auth(b)).status_code, 403)
                conflict = client.post(route, headers=auth(a), json={**body, 'product_ids': [383]})
                self.assertEqual((conflict.status_code, conflict.json()['code']), (409, 'request_conflict'))

                queue.unavailable = True
                queue.probe_unavailable = True
                lost = {'product_ids': [382], 'request_id': 'uncertain-' + uuid4().hex}
                failure = client.post(route, headers=auth(a), json=lost)
                self.assertEqual((failure.status_code, failure.json()['code']), (503, 'submission_unconfirmed'))
                self.assertEqual(len(tasks.list()), initial + 2)
                queue.probe_unavailable = False
                unavailable = client.post(route, headers=auth(a), json=lost)
                self.assertEqual(unavailable.status_code, 503)
                self.assertEqual(len(tasks.list()), initial + 2)
                queue.unavailable = False
                retry = client.post(route, headers=auth(a), json=lost)
                retry_id = retry.json()['task_id']
                self.assertEqual((retry.status_code, retry.json()['status'], len(tasks.list()), queue.jobs),
                                 (202, 'queued', initial + 2, {task_id, retry_id}))
                other = client.post(route, headers=auth(b), json=body)
                self.assertEqual(other.status_code, 202)
                self.assertEqual(queue.jobs, {task_id, retry_id, other.json()['task_id']})
                self.assertEqual(len(tasks.list()), initial + 3)

                admin = client.get(f'/api/crawl-tasks/{task_id}', headers=auth('admin'))
                self.assertEqual((admin.status_code, admin.json()['scope']['products'][0]['id']), (200, 382))
                self.assertNotIn('_insuranceSubmission', admin.json()['scope'])
                public = client.post('/api/crawl-tasks', headers=auth('admin'), json={
                    'type': 'company_documents', 'companyId': 7, 'productIds': [382],
                })
                public_id = public.json()['id']
                self.assertEqual(client.get(f'{route}/{public_id}', headers=auth(a)).status_code, 404)
                self.assertEqual(len(tasks.list()), initial + 4)
