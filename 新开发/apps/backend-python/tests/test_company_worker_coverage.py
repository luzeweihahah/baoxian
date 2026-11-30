import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from baoxian_api.aia_adapter import AiaAdapter
from baoxian_api.app import create_app
from baoxian_api.companies import MySQLCompanyService
from baoxian_api.company_worker import CompanyDocumentProcessor
from baoxian_api.document_ingestion import DocumentIngestionService
from baoxian_api.products import MySQLProductService
from baoxian_api.review_reporter import MySQLReviewReporter
from baoxian_api.tasks import MySQLTaskService
from test_company_api import test_database_url
from test_product_api import test_crawl_url


class MemoryStorage:
    async def put(self, key, body, content_type):
        return key


class CompanyWorkerCoverageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.product_connection = MySQLCompanyService(test_database_url())._connect()
        self.product_cursor = self.product_connection.cursor()
        self.crawl_connection = MySQLCompanyService(test_crawl_url())._connect()
        self.crawl_cursor = self.crawl_connection.cursor()
        self.marker = 'company-coverage-' + uuid4().hex
        self.product_cursor.execute('INSERT INTO company (name,official_site_url) VALUES (%s,%s)', (self.marker, 'https://www.aia.com.cn'))
        self.company_id = self.product_cursor.lastrowid
        self.product_cursor.execute("INSERT INTO product (company_id,name,normalized_name,identity_group,sales_status,status_fetched_at,source_url,category_code,category_name) VALUES (%s,%s,%s,'individual','on_sale',UTC_TIMESTAMP(),'https://www.aia.com.cn','test','测试')", (self.company_id, self.marker, self.marker))
        self.on_sale_id = self.product_cursor.lastrowid
        self.stopped_name = self.marker + '-停售组'
        self.product_cursor.execute("INSERT INTO product (company_id,name,normalized_name,identity_group,sales_status,sales_status_raw,status_fetched_at,source_url,category_code,category_name) VALUES (%s,%s,%s,'stopped','stopped','停售/停用',UTC_TIMESTAMP(),'https://www.aia.com.cn','test','测试')", (self.company_id, self.stopped_name, self.stopped_name))
        self.stopped_id = self.product_cursor.lastrowid
        self.scope = {
            'category': {'code': f'company:{self.company_id}', 'name': self.marker},
            'company': {'id': self.company_id, 'name': self.marker, 'officialSiteUrl': 'https://www.aia.com.cn'},
            'products': [
                {'id': self.on_sale_id, 'name': self.marker, 'salesStatus': 'on_sale'},
                {'id': self.stopped_id, 'name': self.stopped_name, 'salesStatus': 'stopped'},
            ],
        }
        self.crawl_cursor.execute("INSERT INTO crawl_task (type,status,scope,config) VALUES ('company_documents','queued',%s,%s)", (json.dumps(self.scope, ensure_ascii=False), json.dumps({'retryAttempts': 1})))
        self.task_id = self.crawl_cursor.lastrowid
        self.crawl_cursor.executemany("INSERT INTO crawl_task_unit (task_id,unit_key,page,state) VALUES (%s,%s,1,'pending')", [
            (self.task_id, f'company:{self.company_id}:product:{self.on_sale_id}'),
            (self.task_id, f'company:{self.company_id}:product:{self.stopped_id}'),
        ])
        async def download(url, **kwargs):
            return {'ok': True, 'body': b'%PDF-example', 'contentType': 'application/pdf', 'finalUrl': url}
        self.ingestion = DocumentIngestionService(test_database_url(), test_crawl_url(), MemoryStorage(), download)
        self.review = MySQLReviewReporter(test_crawl_url())
        self.tasks = MySQLTaskService(test_crawl_url())

    async def asyncTearDown(self):
        self.product_cursor.execute('DELETE FROM product_index_record WHERE product_id IN (%s,%s)',
                                    (self.on_sale_id, self.stopped_id))
        self.crawl_cursor.execute('DELETE FROM review_item WHERE task_id=%s', (self.task_id,))
        self.crawl_cursor.execute('DELETE FROM document_snapshot WHERE task_id=%s', (self.task_id,))
        self.crawl_cursor.execute(
            'DELETE FROM document_snapshot WHERE task_id IS NULL AND download_url LIKE %s',
            ('%' + self.marker + '%',),
        )
        self.crawl_cursor.execute('DELETE FROM document_failure WHERE task_id=%s', (self.task_id,))
        self.crawl_cursor.execute('DELETE FROM product_document_status WHERE product_id IN (%s,%s)', (self.on_sale_id, self.stopped_id))
        self.crawl_cursor.execute('DELETE FROM crawl_task_unit WHERE task_id=%s', (self.task_id,))
        self.crawl_cursor.execute('DELETE FROM crawl_task WHERE id=%s', (self.task_id,))
        self.product_cursor.execute('DELETE FROM document WHERE product_id IN (%s,%s) OR (product_id IS NULL AND download_url LIKE %s)', (self.on_sale_id, self.stopped_id, '%' + self.marker + '%'))
        self.product_cursor.execute('DELETE FROM product WHERE id IN (%s,%s)', (self.on_sale_id, self.stopped_id))
        self.product_cursor.execute('DELETE FROM company WHERE id=%s', (self.company_id,))
        self.crawl_cursor.close()
        self.crawl_connection.close()
        self.product_cursor.close()
        self.product_connection.close()

    async def test_unsearched_sales_status_is_not_marked_failed_or_not_found(self):
        class Adapter:
            async def discover_documents(self, company, products):
                return {
                    'candidates': [],
                    'searchedPages': ['https://cws.aia.com.cn/mypage/productpublish/list'],
                    'searchedProductIds': [products[0]['id']],
                    'notFoundProductIds': [],
                    'unsearchedProductIds': [products[1]['id']],
                    'pageFailures': [{
                        'url': 'https://cws.aia.com.cn/mypage/productpublish/list',
                        'message': '友邦在售目录读取失败',
                        'productIds': [products[0]['id']],
                    }],
                }

        await CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review).process(self.task_id)

        task = self.tasks.get(self.task_id)
        self.assertEqual(task['status'], 'partial_failed')
        self.assertEqual(task['scope']['unsearchedProducts'], [{'id': self.stopped_id, 'name': self.stopped_name, 'reason': '本轮未搜索该产品销售状态'}])
        units = {unit['unitKey']: unit['state'] for unit in task['units']}
        self.assertEqual(units[f'company:{self.company_id}:product:{self.on_sale_id}'], 'failed')
        self.assertEqual(units[f'company:{self.company_id}:product:{self.stopped_id}'], 'completed')
        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.stopped_id)
        self.assertEqual(detail['integrationStatus'], 'not_started')
        self.assertTrue(all(item['status'] == 'not_run' for item in detail['materials']))
        self.crawl_cursor.execute('SELECT COUNT(*) AS n FROM product_document_status WHERE product_id=%s', (self.stopped_id,))
        self.assertEqual(self.crawl_cursor.fetchone()['n'], 0)

    async def test_bad_attachment_is_a_typed_failure_with_preserved_field_evidence(self):
        raw = {'id': 'malformed'}

        async def fetch(url, request):
            rows = [{'productName': self.marker, 'productItem': f'/{self.marker}',
                     'ratesTable': raw, 'cashValueTable': ''}]
            if json.loads(request['body'])['status'] != '在售':
                rows = []
            return {'url': url, 'html': json.dumps({'success': True, 'product_publish': {
                'totalPage': 1, 'records': rows,
            }})}

        adapter = AiaAdapter(Mock(fetch_page=AsyncMock(side_effect=fetch)))
        await CompanyDocumentProcessor(test_crawl_url(), adapter, self.ingestion, self.review).process(self.task_id)
        task = self.tasks.get(self.task_id)
        failure, = task['scope']['attachmentFailures']
        self.assertEqual((failure['type'], failure['productIds'], failure['sourceRef']['field'], failure['raw']),
                         ('rate_table', [self.on_sale_id], 'ratesTable', raw))
        self.assertEqual(task['status'], 'partial_failed')
        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.on_sale_id)
        states = {item['type']: item['officialResult']['status'] for item in detail['materials']}
        self.assertEqual(states, {'clause': 'downloaded', 'rate_table': 'search_failed',
                                  'cash_value_table': 'not_found', 'prospectus': 'not_found'})

    def _read_detail(self):
        products = MySQLProductService(test_database_url(), test_crawl_url())
        with TestClient(create_app(internal_api_token='token', product_service=products)) as client:
            response = client.get(f'/api/products/{self.on_sale_id}', headers={'Authorization': 'Bearer token'})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def _catalog_with_empty_rates(self):
        confirmed_code = '友邦人寿[2026]年金保险013号'
        self.product_cursor.execute('UPDATE product SET name=%s,normalized_name=%s WHERE id=%s',
                                    (self.marker, self.marker, self.stopped_id))
        self.product_cursor.executemany(
            'INSERT INTO product_index_record (company_id,product_id,source_key,name,normalized_name,'
            'sales_status,status_fetched_at,source_url,category_code,category_name,detail_evidence) '
            'SELECT company_id,id,id,name,normalized_name,sales_status,status_fetched_at,source_url,'
            'category_code,category_name,%s FROM product WHERE id=%s',
            [(json.dumps({
                'filing': {'status': 'structured_only', 'normalized': code},
                'disclosures': {'rate_table': {'status': 'not_disclosed'}},
            }, ensure_ascii=False), product_id) for product_id, code in (
                (self.on_sale_id, '友邦人寿[2026]年金保险011号'), (self.stopped_id, confirmed_code),
            )],
        )

        async def fetch(url, request):
            on_sale = json.loads(request['body'])['status'] == '在售'
            path = self.marker if on_sale else self.stopped_name
            return {'url': url, 'html': json.dumps({'success': True, 'product_publish': {
                'totalPage': 1, 'records': [
                    {'productName': self.marker, 'productItem': f'/{path}.pdf', 'ratesTable': ''},
                ],
            }})}

        async def read_filing(url):
            return {'status': 'homepage_only',
                    'normalized': confirmed_code if self.stopped_name in url else '友邦人寿[2026]年金保险012号',
                    'homepage': {'sha256': hashlib.sha256(b'%PDF-example').hexdigest()}}

        adapter = AiaAdapter(Mock(fetch_page=AsyncMock(side_effect=fetch)))
        adapter._read_filing = AsyncMock(side_effect=read_filing)
        return adapter

    def _assert_empty_rates(self, products):
        rows = {product['id']: product for product in products}
        conflicted, confirmed = (
            next(material['officialResult'] for material in rows[product_id]['materials']
                 if material['type'] == 'rate_table')
            for product_id in (self.on_sale_id, self.stopped_id)
        )
        self.assertEqual(conflicted, {
            'status': 'attribution_pending', 'reason': '协会与官网备案号不一致', 'taskId': self.task_id,
        })
        self.assertEqual((confirmed['status'], confirmed['taskId']), ('not_provided', self.task_id))

    async def test_empty_rates_require_confirmed_official_identity_in_worker(self):
        adapter = self._catalog_with_empty_rates()
        await CompanyDocumentProcessor(test_crawl_url(), adapter, self.ingestion, self.review).process(self.task_id)
        products = MySQLProductService(test_database_url(), test_crawl_url())
        self._assert_empty_rates([self._read_detail(), products.get(self.stopped_id)])
        self.assertEqual(self._read_detail()['sources'], [])
        self.assertEqual(self._read_detail()['integrationStatus'], 'partial_failed')
        self.assertEqual(len(products.get(self.stopped_id)['sources']), 1)
        evidence, = self.tasks.get(self.task_id)['scope']['unconfirmedOfficialIdentities']
        self.assertEqual(evidence['productId'], self.on_sale_id)
        self.assertEqual(evidence['matchEvidence']['reason'], 'filing_conflict')

    async def test_empty_rates_require_confirmed_official_identity_in_hermes(self):
        from baoxian_api.agent_runtime.upstream import ProductScope, ProductServices, run_upstream

        adapter = self._catalog_with_empty_rates()
        processor = CompanyDocumentProcessor(test_crawl_url(), adapter, self.ingestion, self.review)
        products = MySQLProductService(test_database_url(), test_crawl_url())
        company = {**self.scope['company'], 'name': '友邦人寿保险有限公司'}

        def model(goal, system, config, task_id, tools):
            handlers = {tool['schema']['name']: tool['handler'] for tool in tools}
            first = handlers['query_product_catalog']({'sales_status': '在售'})
            second = handlers['query_product_catalog']({'sales_status': '停售'})
            self.assertEqual((first['status'], second['status']), ('complete', 'complete'), (first, second))
            self._assert_empty_rates(handlers['lookup_product_index']({})['products'])
            self.assertEqual([item['productId'] for item in second.get('unconfirmedOfficialIdentities', [])],
                             [self.on_sale_id], second)
            for receipt, expected in ((first, 'pending'), (second, 'linked')):
                candidate, = receipt['candidates']
                result = handlers['acquire_product_document']({'candidate_id': candidate['candidateId']})
                self.assertEqual(result['attributionStatus'], expected)
            self._assert_empty_rates(handlers['lookup_product_index']({})['products'])
            return {'status': 'completed'}

        with tempfile.TemporaryDirectory() as directory, patch(
            'baoxian_api.agent_runtime.upstream.run_hermes', side_effect=model,
        ):
            await run_upstream(
                '获取友邦产品资料', scope=ProductScope(company, (self.on_sale_id, self.stopped_id),
                                                  crawl_task_id=self.task_id),
                task_id='empty-rates', provider_config={}, output_dir=Path(directory) / 'task',
                company_service=Mock(list=Mock(return_value=[company])),
                product_services=ProductServices(products, Mock(), adapter, processor, Mock()),
            )

    def _move_product(self):
        self.product_cursor.execute('INSERT INTO company (name) VALUES (%s)', (self.marker + '-new',))
        new_owner = self.product_cursor.lastrowid
        self.product_cursor.execute('UPDATE product SET company_id=%s WHERE id=%s', (new_owner, self.on_sale_id))
        return new_owner

    def _restore_owner(self, new_owner):
        self.product_cursor.execute('UPDATE product SET company_id=%s WHERE id=%s', (self.company_id, self.on_sale_id))
        self.product_cursor.execute('DELETE FROM company WHERE id=%s', (new_owner,))

    async def test_directory_exception_preserves_transferred_product_and_fails_owned_product(self):
        sources = await self._store_previous_clause()
        previous = self._read_detail()
        reason = '目录抛错后产品已转出'
        new_owner = None

        async def discover(*args):
            nonlocal new_owner
            new_owner = self._move_product()
            raise RuntimeError(reason)

        processor = CompanyDocumentProcessor(test_crawl_url(), Mock(discover_documents=discover),
                                             self.ingestion, self.review)
        try:
            with self.assertRaisesRegex(RuntimeError, reason):
                await processor.process(self.task_id)
            detail = self._read_detail()
            self.assertEqual(detail['companyId'], new_owner)
            for field in ('materials', 'sources', 'integrationStatus', 'integrationLastTaskId'):
                self.assertEqual(detail[field], previous[field], field)
            self.assertEqual(detail['sources'], sources)
            owned = MySQLProductService(test_database_url(), test_crawl_url()).get(self.stopped_id)
            self.assertEqual(owned['integrationStatus'], 'failed')
            for material in owned['materials']:
                self.assertEqual(material['officialResult'], {
                    'status': 'search_failed', 'reason': reason, 'taskId': self.task_id,
                })
            task = self.tasks.get(self.task_id)
            self.assertEqual(task['status'], 'failed')
            self.assertTrue(all(unit['lastError'] == reason for unit in task['units']))
        finally:
            if new_owner is not None:
                self._restore_owner(new_owner)

    async def test_outer_exception_and_cancellation_cannot_overwrite_newer_product_state(self):
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                self.crawl_cursor.execute("UPDATE crawl_task SET status='queued' WHERE id=%s", (self.task_id,))
                self.crawl_cursor.execute('UPDATE crawl_task_unit SET last_error=NULL WHERE task_id=%s',
                                          (self.task_id,))
                self.crawl_cursor.execute("INSERT INTO crawl_task (type,status,scope,config) "
                                          "VALUES ('company_documents','running',%s,%s)",
                                          (json.dumps(self.scope), '{}'))
                newer_task_id = self.crawl_cursor.lastrowid
                new_owner = None
                adapter = Mock(discover_documents=AsyncMock(return_value={
                    'candidates': [self._clause()], 'searchedPages': [],
                }))
                processor = CompanyDocumentProcessor(test_crawl_url(), adapter, self.ingestion, self.review)
                reason = '归属处理异常'

                async def acquire(*args, **kwargs):
                    nonlocal new_owner
                    new_owner = self._move_product()
                    await self.ingestion.begin_product_integration(self.on_sale_id, newer_task_id)
                    await self.ingestion.mark_search_failed(self.on_sale_id, 'rate_table', newer_task_id, '新任务结果')
                    if cancelled:
                        self.tasks.cancel(self.task_id)
                    raise RuntimeError(reason)

                try:
                    with patch.object(processor, 'acquire_candidate', side_effect=acquire):
                        if cancelled:
                            await processor.process(self.task_id)
                        else:
                            with self.assertRaisesRegex(RuntimeError, reason):
                                await processor.process(self.task_id)
                    detail = self._read_detail()
                    self.assertEqual((detail['integrationStatus'], detail['integrationLastTaskId']),
                                     ('running', newer_task_id))
                    rates = next(item['officialResult'] for item in detail['materials'] if item['type'] == 'rate_table')
                    self.assertEqual(rates, {'status': 'search_failed', 'reason': '新任务结果', 'taskId': newer_task_id})
                    task = self.tasks.get(self.task_id)
                    self.assertEqual(task['status'], 'cancelled' if cancelled else 'failed')
                    self.assertTrue(all(unit['lastError'] == reason for unit in task['units']))
                finally:
                    if new_owner is not None:
                        self._restore_owner(new_owner)
                    self.crawl_cursor.execute('DELETE FROM crawl_task WHERE id=%s', (newer_task_id,))

    def _clause(self):
        return {
            'productIds': [self.on_sale_id], 'type': 'clause', 'title': self.marker,
            'downloadUrl': f'https://example.test/{self.marker}.pdf',
            'sourcePageUrl': 'https://example.test/list', 'snapshotHtml': '<html>官网原件</html>',
        }

    async def _store_previous_clause(self):
        await self.ingestion.ingest_candidate(self.company_id, self._clause(), product_id=self.on_sale_id)
        return self._read_detail()['sources']

    def _assert_latest_clause(self, status, reason, sources=None):
        detail = self._read_detail()
        clause = next(material for material in detail['materials'] if material['type'] == 'clause')
        self.assertEqual(clause['status'], 'downloaded')
        self.assertEqual(clause['officialResult'], {'status': status, 'reason': reason, 'taskId': self.task_id})
        if sources is not None:
            self.assertEqual(detail['sources'], sources)
        return detail['sources']

    async def test_latest_directory_failure_and_same_task_retry_preserve_current_source(self):
        sources = await self._store_previous_clause()
        failure = {'url': self._clause()['sourcePageUrl'], 'message': '目录读取超时',
                   'productIds': [self.on_sale_id]}
        adapter = Mock(discover_documents=AsyncMock(return_value={
            'candidates': [], 'searchedPages': [failure['url']], 'pageFailures': [failure],
        }))
        processor = CompanyDocumentProcessor(test_crawl_url(), adapter, self.ingestion, self.review)
        await processor.process(self.task_id)
        self._assert_latest_clause('search_failed', f"{failure['url']}: 目录读取超时", sources)

        self.tasks.queue = Mock(enqueue=AsyncMock())
        await self.tasks.retry(self.task_id)
        adapter.discover_documents.return_value['pageFailures'] = []
        await processor.process(self.task_id)
        self._assert_latest_clause('not_found', '官网查全未见，协会披露情况未知', sources)

    async def test_latest_unconfirmed_identity_preserves_current_source(self):
        sources = await self._store_previous_clause()
        candidate = {**self._clause(), 'matchStatus': 'ambiguous',
                     'matchEvidence': {'reason': 'filing_conflict'}}
        adapter = Mock(discover_documents=AsyncMock(return_value={
            'candidates': [candidate], 'searchedPages': [candidate['sourcePageUrl']], 'pageFailures': [],
        }))
        await CompanyDocumentProcessor(test_crawl_url(), adapter, self.ingestion, self.review).process(self.task_id)
        self._assert_latest_clause('attribution_pending', '协会与官网备案号不一致', sources)

    async def test_latest_download_failure_and_success_on_same_task(self):
        sources = await self._store_previous_clause()
        candidate = self._clause()
        adapter = Mock(discover_documents=AsyncMock(return_value={
            'candidates': [candidate], 'searchedPages': [candidate['sourcePageUrl']], 'pageFailures': [],
        }))
        download = self.ingestion.download
        self.ingestion.download = AsyncMock(return_value={'ok': False, 'reason': 'network', 'message': '连接失败'})
        processor = CompanyDocumentProcessor(test_crawl_url(), adapter, self.ingestion, self.review)
        await processor.process(self.task_id)
        self._assert_latest_clause('download_failed', 'network: 连接失败', sources)

        self.tasks.queue = Mock(enqueue=AsyncMock())
        await self.tasks.retry(self.task_id)
        self.ingestion.download = download
        await processor.process(self.task_id)
        refreshed = self._assert_latest_clause('downloaded', None)
        self.assertEqual(refreshed[0]['documentId'], sources[0]['documentId'])
        self.assertGreater(refreshed[0]['id'], sources[0]['id'])

    async def test_directory_failure_only_fails_products_in_that_status_group(self):
        class Adapter:
            async def discover_documents(self, company, products):
                return {
                    'candidates': [],
                    'searchedPages': ['https://cws.aia.com.cn/mypage/productpublish/list'],
                    'searchedSalesStatuses': ['在售'],
                    'searchedProductIds': [products[0]['id']],
                    'notFoundProductIds': [products[0]['id']],
                    'unsearchedProductIds': [],
                    'pageFailures': [{
                        'url': 'https://cws.aia.com.cn/mypage/productpublish/list',
                        'message': '友邦停售目录读取失败',
                        'productIds': [products[1]['id']],
                    }],
                }

        await CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review).process(self.task_id)

        task = self.tasks.get(self.task_id)
        self.assertEqual(task['status'], 'partial_failed')
        units = {unit['unitKey']: unit['state'] for unit in task['units']}
        self.assertEqual(units[f'company:{self.company_id}:product:{self.on_sale_id}'], 'completed')
        self.assertEqual(units[f'company:{self.company_id}:product:{self.stopped_id}'], 'failed')
        active = MySQLProductService(test_database_url(), test_crawl_url()).get(self.on_sale_id)
        stopped = MySQLProductService(test_database_url(), test_crawl_url()).get(self.stopped_id)
        self.assertEqual(active['integrationStatus'], 'not_found')
        self.assertEqual(stopped['integrationStatus'], 'partial_failed')

    async def test_ambiguous_document_is_kept_unassigned_and_added_to_review(self):
        candidate = {
            'productIds': [self.on_sale_id, self.stopped_id],
            'type': 'clause', 'title': self.marker + ' 条款',
            'downloadUrl': 'https://example.test/' + self.marker + '.pdf',
            'sourcePageUrl': 'https://example.test/list', 'snapshotHtml': '<html>同名候选</html>',
        }
        class Adapter:
            async def discover_documents(self, company, products):
                return {'candidates': [candidate], 'searchedPages': [candidate['sourcePageUrl']], 'pageFailures': []}

        await CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review).process(self.task_id)

        self.crawl_cursor.execute("SELECT payload FROM review_item WHERE task_id=%s AND type='document_attribution'", (self.task_id,))
        review = self.crawl_cursor.fetchone()
        self.assertIsNotNone(review)
        payload = json.loads(review['payload'])
        self.assertEqual(payload['candidate']['productIds'], [self.on_sale_id, self.stopped_id])
        self.product_cursor.execute('SELECT product_id FROM document WHERE download_url=%s', (candidate['downloadUrl'],))
        self.assertIsNone(self.product_cursor.fetchone()['product_id'])
