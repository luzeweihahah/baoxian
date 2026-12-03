import json
import tempfile
import unittest
from unittest.mock import Mock

import httpx
from fastapi.testclient import TestClient

from baoxian_api.app import create_app
from baoxian_api.conversation_crawl import ConversationCrawlTasks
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
