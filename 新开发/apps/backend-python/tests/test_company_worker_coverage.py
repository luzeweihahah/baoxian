import asyncio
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

    def make_scoped_processor(self, result):
        scope = dict(self.scope, acquisition={'source': 'official_documents', 'categories': ['clause']})
        self.crawl_cursor.execute('UPDATE crawl_task SET scope=%s WHERE id=%s', (json.dumps(scope), self.task_id))
        processor = CompanyDocumentProcessor(test_crawl_url(), Mock(), self.ingestion, self.review)
        processor._discover_documents = AsyncMock(return_value=result)
        return processor

    async def test_scoped_abort_keeps_the_completed_unit(self):
        first, second = self.on_sale_id, self.stopped_id
        processor = self.make_scoped_processor({
            'candidates': [{'type': 'clause', 'productIds': [first]}, {'type': 'clause', 'productIds': [second]}],
            'searchedPages': [], 'searchedProductIds': [first, second],
        })
        processor.acquire_candidate = AsyncMock(side_effect=[
            {'status': 'stored', 'attributionStatus': 'confirmed', 'linkedProductIds': [first]},
            RuntimeError('second source exited unexpectedly'),
        ])
        with self.assertRaisesRegex(RuntimeError, 'second source'):
            await processor.process(self.task_id)
        task = self.tasks.get(self.task_id)
        self.assertEqual(task['status'], 'partial_failed')
        self.assertEqual({unit['unitKey']: unit['state'] for unit in task['units']}, {
            f'company:{self.company_id}:product:{first}': 'completed',
            f'company:{self.company_id}:product:{second}': 'failed',
        })

    async def test_scoped_attribution_pending_is_reported_as_incomplete(self):
        first, second = self.on_sale_id, self.stopped_id
        processor = self.make_scoped_processor({
            'candidates': [], 'searchedPages': [], 'searchedProductIds': [first, second],
            'unconfirmedOfficialIdentities': [
                {'productId': first, 'matchEvidence': {'reason': 'multiple_filing_matches'}},
                {'productId': second, 'matchEvidence': {'reason': 'multiple_filing_matches'}},
            ],
        })
        await processor.process(self.task_id)
        task = self.tasks.get(self.task_id)
        self.assertEqual(task['status'], 'partial_failed')
        self.assertTrue(all(unit['state'] == 'failed' and '归属待核' in unit['lastError'] for unit in task['units']))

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
        adapter.read_filing = AsyncMock(side_effect=read_filing)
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

    async def test_empty_rates_require_confirmed_official_identity_in_external_session(self):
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
            'baoxian_api.agent_runtime.upstream.run_external', side_effect=model,
        ):
            await run_upstream(
                '获取友邦产品资料', scope=ProductScope(company, (self.on_sale_id, self.stopped_id),
                                                  crawl_task_id=self.task_id),
                task_id='empty-rates', session_config={}, output_dir=Path(directory) / 'task',
                company_service=Mock(list=Mock(return_value=[company])),
                product_services=ProductServices(products, Mock(), adapter, processor, Mock()),
            )

    def _changed_catalog(self, *, malformed=False):
        adapter = self._catalog_with_empty_rates()
        if malformed:
            fetch = adapter.gateway.fetch_page.side_effect

            async def fetch_with_bad_cash_value(url, request):
                result = await fetch(url, request)
                if json.loads(request['body'])['status'] != '在售':
                    payload = json.loads(result['html'])
                    payload['product_publish']['records'][0]['cashValueTable'] = {'id': 'bad'}
                    result['html'] = json.dumps(payload)
                return result

            adapter.gateway.fetch_page.side_effect = fetch_with_bad_cash_value
        original = self.ingestion.download

        async def changed_terms(url, **kwargs):
            result = await original(url, **kwargs)
            if self.stopped_name in url:
                result['body'] = b'%PDF-changed-after-verification'
            return result

        self.ingestion.download = changed_terms
        processor = CompanyDocumentProcessor(test_crawl_url(), adapter, self.ingestion, self.review)
        return adapter, processor

    @staticmethod
    def _official_states(detail):
        return {item['type']: item['officialResult'] for item in detail['materials']}

    async def test_worker_retracts_only_gaps_dependent_on_changed_row(self):
        _, processor = self._changed_catalog(malformed=True)
        previous = {**self._clause(), 'productIds': [self.stopped_id], 'type': 'rate_table'}
        await self.ingestion.ingest_candidate(self.company_id, previous, product_id=self.stopped_id)
        await self.ingestion.ingest_candidate(
            self.company_id, {**previous, 'versionStatus': 'historical', 'downloadUrl': previous['downloadUrl'] + '?old'},
            product_id=self.stopped_id, downloaded={
                'ok': True, 'body': b'%PDF-historical', 'contentType': 'application/pdf',
            },
        )
        products = MySQLProductService(test_database_url(), test_crawl_url())
        before = products.get(self.stopped_id)
        await processor.process(self.task_id)

        after = products.get(self.stopped_id)
        states = self._official_states(after)
        self.assertEqual({kind: result['status'] for kind, result in states.items()}, {
            'clause': 'attribution_pending', 'rate_table': 'attribution_pending',
            'cash_value_table': 'search_failed', 'prospectus': 'attribution_pending',
        })
        self.assertEqual(states['rate_table'], states['clause'])
        self.assertEqual((len(before['sources']), len(before['history'])), (1, 1))
        self.assertEqual(before['sources'], after['sources'])
        self.assertEqual(before['history'], after['history'])
        self.assertEqual(next(item['status'] for item in after['materials'] if item['type'] == 'rate_table'),
                         'downloaded')
        self.assertEqual(self._official_states(products.get(self.on_sale_id))['rate_table']['reason'],
                         '协会与官网备案号不一致')
        evidence = self.tasks.get(self.task_id)['scope']['unconfirmedOfficialIdentities']
        changed, = [item for item in evidence if item['productId'] == self.stopped_id]
        self.assertEqual(changed['matchEvidence']['reason'], 'identity_changed')
        self.assertCountEqual(changed['types'], ['rate_table', 'prospectus'])

    async def _run_changed_hermes(self, adapter, processor, model, *, bind=True):
        from baoxian_api.agent_runtime.upstream import ProductScope, ProductServices, run_upstream

        products = MySQLProductService(test_database_url(), test_crawl_url())
        company = {**self.scope['company'], 'name': '友邦人寿保险有限公司'}
        with tempfile.TemporaryDirectory() as directory, patch(
            'baoxian_api.agent_runtime.upstream.run_external', side_effect=model,
        ):
            output = Path(directory) / 'task'
            result = await run_upstream(
                '获取友邦产品资料', scope=ProductScope(company, (self.on_sale_id, self.stopped_id),
                                                  crawl_task_id=self.task_id if bind else None),
                task_id='changed-catalog', session_config={}, output_dir=output,
                company_service=Mock(list=Mock(return_value=[company])),
                product_services=ProductServices(products, Mock(), adapter, processor, Mock()),
            )
            self.assertEqual(result['delivery'], json.loads((output / 'manifest.json').read_text(
                encoding='utf-8'))['delivery'])
            return result['delivery']

    async def test_external_retracts_published_gaps_without_acquiring_another_attachment(self):
        adapter, processor = self._changed_catalog(malformed=True)

        def model(goal, system, config, task_id, tools):
            handlers = {tool['schema']['name']: tool['handler'] for tool in tools}
            handlers['query_product_catalog']({'sales_status': '在售'})
            catalog = handlers['query_product_catalog']({'sales_status': '停售'})
            lookup = handlers['lookup_product_index']
            self._assert_empty_rates(lookup({})['products'])
            candidate, = catalog['candidates']
            outcome = handlers['acquire_product_document']({'candidate_id': candidate['candidateId']})
            self.assertEqual(outcome['reason'], 'identity_changed')
            self.assertEqual(outcome['reviewError']['message'], '复核写入中止')
            self.assertCountEqual(outcome['invalidatedCatalogGaps'][0]['types'], ['rate_table', 'prospectus'])
            handlers['query_product_catalog']({'sales_status': '停售'})
            return {'status': 'completed'}

        with patch.object(self.review, 'record_document_attribution', side_effect=RuntimeError('复核写入中止')):
            delivery = await self._run_changed_hermes(adapter, processor, model)
        pending, = delivery['pendingAttribution']
        self.assertEqual(pending['matchEvidence']['reason'], 'identity_changed')
        products = MySQLProductService(test_database_url(), test_crawl_url())
        states = self._official_states(products.get(self.stopped_id))
        self.assertEqual({kind: result['status'] for kind, result in states.items()}, {
            'clause': 'attribution_pending', 'rate_table': 'attribution_pending',
            'cash_value_table': 'search_failed', 'prospectus': 'attribution_pending',
        })

    async def test_worker_hash_failure_does_not_replace_newer_task_results(self):
        adapter, processor = self._changed_catalog()
        adapter.read_filing.side_effect = lambda url: {
            'status': 'homepage_only', 'homepage': {'sha256': hashlib.sha256(b'%PDF-example').hexdigest()},
            'normalized': ('友邦人寿[2026]年金保险013号' if self.stopped_name in url
                           else '友邦人寿[2026]年金保险011号'),
        }
        self.crawl_cursor.execute(
            "INSERT INTO crawl_task (type,status,scope,config) VALUES ('company_documents','running',%s,'{}')",
            (json.dumps(self.scope),),
        )
        newer_task_id = self.crawl_cursor.lastrowid
        downloading, release = asyncio.Event(), asyncio.Event()
        download = self.ingestion.download

        async def wait_for_newer_task(url, **kwargs):
            if self.stopped_name in url:
                downloading.set()
                await release.wait()
            return await download(url, **kwargs)

        self.ingestion.download = wait_for_newer_task
        running = asyncio.create_task(processor.process(self.task_id))
        try:
            await asyncio.wait_for(downloading.wait(), timeout=5)
            await self.ingestion.begin_product_integration(self.stopped_id, newer_task_id)
            await self.ingestion.mark_not_found(self.stopped_id, 'rate_table', newer_task_id)
            await self.ingestion.mark_search_failed(self.stopped_id, 'clause', newer_task_id, '新任务读取失败')
        finally:
            release.set()
            try:
                await running
            finally:
                self.crawl_cursor.execute('DELETE FROM crawl_task WHERE id=%s', (newer_task_id,))
        products = MySQLProductService(test_database_url(), test_crawl_url())
        detail = products.get(self.stopped_id)
        states = self._official_states(detail)
        self.assertEqual((detail['integrationStatus'], detail['integrationLastTaskId']), ('running', newer_task_id))
        self.assertEqual((states['rate_table']['status'], states['rate_table']['taskId']),
                         ('not_provided', newer_task_id))
        self.assertEqual(states['clause'], {'status': 'search_failed', 'reason': '新任务读取失败',
                                            'taskId': newer_task_id})
        other = self._official_states(products.get(self.on_sale_id))
        self.assertEqual((other['clause']['status'], other['rate_table']['status']), ('downloaded', 'not_provided'))

    async def test_external_retracts_its_own_gap_and_preserves_an_independent_absence(self):
        adapter, processor = self._changed_catalog()
        downloading, release = asyncio.Event(), asyncio.Event()
        download = self.ingestion.download

        async def wait_for_independent_search(url, **kwargs):
            if self.stopped_name in url:
                downloading.set()
                await release.wait()
            return await download(url, **kwargs)

        self.ingestion.download = wait_for_independent_search

        def model(goal, system, config, task_id, tools):
            handlers = {tool['schema']['name']: tool['handler'] for tool in tools}
            handlers['query_product_catalog']({'sales_status': '在售'})
            catalog = handlers['query_product_catalog']({'sales_status': '停售'})
            candidate, = catalog['candidates']
            self.assertEqual(handlers['acquire_product_document'](
                {'candidate_id': candidate['candidateId']})['reason'], 'identity_changed')
            return {'status': 'completed'}

        running = asyncio.create_task(self._run_changed_hermes(adapter, processor, model, bind=False))
        try:
            await asyncio.wait_for(downloading.wait(), timeout=5)
            await self.ingestion.mark_not_found(self.stopped_id, 'rate_table')
            await self.ingestion.mark_search_failed(self.stopped_id, 'cash_value_table', self.task_id, '独立任务失败')
        finally:
            release.set()
            await running
        products = MySQLProductService(test_database_url(), test_crawl_url())
        states = self._official_states(products.get(self.stopped_id))
        self.assertEqual(states['rate_table']['status'], 'not_provided')
        self.assertEqual(states['prospectus']['status'], 'attribution_pending')
        self.assertEqual(states['cash_value_table'], {'status': 'search_failed', 'reason': '独立任务失败',
                                                      'taskId': self.task_id})

    async def test_external_catalog_and_hash_recheck_preserve_an_existing_newer_result(self):
        adapter, processor = self._changed_catalog()
        self.crawl_cursor.execute(
            "INSERT INTO crawl_task (type,status,scope,config) VALUES ('company_documents','running',%s,'{}')",
            (json.dumps(self.scope),),
        )
        newer_task_id = self.crawl_cursor.lastrowid
        newer_result = {'status': 'search_failed', 'reason': '新任务读取失败', 'taskId': newer_task_id}
        await self.ingestion.mark_search_failed(self.stopped_id, 'rate_table', newer_task_id, newer_result['reason'])

        def model(goal, system, config, task_id, tools):
            handlers = {tool['schema']['name']: tool['handler'] for tool in tools}
            handlers['query_product_catalog']({'sales_status': '在售'})
            catalog = handlers['query_product_catalog']({'sales_status': '停售'})
            candidate, = catalog['candidates']

            def read_rates():
                detail = next(row for row in handlers['lookup_product_index']({})['products']
                              if row['id'] == self.stopped_id)
                return self._official_states(detail)['rate_table']

            self.assertEqual(read_rates(), newer_result)
            result = handlers['acquire_product_document']({'candidate_id': candidate['candidateId']})
            self.assertEqual(result['reason'], 'identity_changed')
            self.assertEqual(read_rates(), newer_result)
            return {'status': 'completed'}

        try:
            await self._run_changed_hermes(adapter, processor, model)
        finally:
            self.crawl_cursor.execute('DELETE FROM crawl_task WHERE id=%s', (newer_task_id,))

    def _newer_task(self):
        self.crawl_cursor.execute(
            "INSERT INTO crawl_task (type,status,scope,config) VALUES ('company_documents','running',%s,'{}')",
            (json.dumps(self.scope),),
        )
        task_id = self.crawl_cursor.lastrowid

        def remove():
            with self.tasks._connect() as connection, connection.cursor() as cursor:
                cursor.execute('DELETE FROM crawl_task WHERE id=%s', (task_id,))

        self.addCleanup(remove)
        return task_id

    async def test_old_worker_after_newer_claim_keeps_its_attachment_receipt(self):
        _, processor = self._changed_catalog(malformed=True)
        newer = self._newer_task()
        await self.ingestion.begin_product_integration(self.stopped_id, newer)
        await self.ingestion.mark_search_failed(self.stopped_id, 'cash_value_table', newer, '新任务结果')
        await processor.process(self.task_id)

        products = MySQLProductService(test_database_url(), test_crawl_url())
        detail = products.get(self.stopped_id)
        self.assertEqual((detail['integrationStatus'], detail['integrationLastTaskId']), ('running', newer))
        self.assertEqual(self._official_states(detail)['cash_value_table'], {
            'status': 'search_failed', 'reason': '新任务结果', 'taskId': newer,
        })
        receipt = self.tasks.get(self.task_id)
        self.assertEqual(receipt['status'], 'partial_failed')
        self.assertTrue(any(self.stopped_id in item['productIds'] for item in receipt['scope']['attachmentFailures']))

    async def test_old_bound_external_keeps_attachment_receipt_without_replacing_newer_type(self):
        adapter, processor = self._changed_catalog(malformed=True)
        newer = self._newer_task()
        await self.ingestion.mark_search_failed(self.stopped_id, 'cash_value_table', newer, '新任务结果')

        def model(goal, system, config, task_id, tools):
            handlers = {tool['schema']['name']: tool['handler'] for tool in tools}
            handlers['query_product_catalog']({'sales_status': '在售'})
            catalog = handlers['query_product_catalog']({'sales_status': '停售'})
            self.assertTrue(any(self.stopped_id in item['productIds'] for item in catalog['attachmentFailures']))
            candidate, = catalog['candidates']
            self.assertEqual(handlers['acquire_product_document'](
                {'candidate_id': candidate['candidateId']})['reason'], 'identity_changed')
            return {'status': 'completed'}

        await self._run_changed_hermes(adapter, processor, model)
        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.stopped_id)
        self.assertEqual(self._official_states(detail)['cash_value_table']['taskId'], newer)
        self.assertEqual(self._official_states(detail)['clause']['taskId'], self.task_id)

    async def test_old_download_still_retains_source_and_failure_receipt(self):
        newer = self._newer_task()
        await self.ingestion.mark_search_failed(self.on_sale_id, 'clause', newer, '新任务结果')
        success = await self.ingestion.ingest_candidate(
            self.company_id, self._clause(), product_id=self.on_sale_id, task_id=self.task_id,
        )
        detail = self._read_detail()
        self.assertEqual(self._official_states(detail)['clause']['taskId'], newer)
        self.assertEqual(detail['sources'][0]['documentId'], success['documentId'])
        self.assertEqual(detail['sources'][0]['id'], success['sourceId'])
        failure = await self.ingestion.ingest_candidate(
            self.company_id, self._clause(), product_id=self.on_sale_id, task_id=self.task_id,
            downloaded={'ok': False, 'reason': 'network', 'message': '旧任务下载失败'},
        )
        self.assertEqual(failure['status'], 'failed')
        self.crawl_cursor.execute('SELECT task_id FROM document_failure WHERE id=%s', (failure['failureId'],))
        self.assertEqual(self.crawl_cursor.fetchone()['task_id'], self.task_id)
        self.assertEqual(self._official_states(self._read_detail())['clause']['taskId'], newer)

    async def test_contending_status_writes_allow_newer_and_same_task_retry(self):
        older, newer = self.task_id, self._newer_task()
        await asyncio.gather(
            self.ingestion.mark_search_failed(self.on_sale_id, 'clause', newer, '新任务结果'),
            self.ingestion.mark_download_failed(self.on_sale_id, 'clause', older, '旧任务结果'),
        )
        await self.ingestion.mark_search_failed(self.on_sale_id, 'rate_table', older, '其他资料')
        await self.ingestion.mark_search_failed(self.stopped_id, 'clause', older, '其他产品')
        self.assertEqual(self._official_states(self._read_detail())['clause']['taskId'], newer)
        await self.ingestion.mark_download_failed(self.on_sale_id, 'clause', newer, '同任务重试')
        states = self._official_states(self._read_detail())
        self.assertEqual(states['clause'], {'status': 'download_failed', 'reason': '同任务重试', 'taskId': newer})
        self.assertEqual(states['rate_table']['taskId'], older)
        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.stopped_id)
        self.assertEqual(self._official_states(detail)['clause']['taskId'], older)
        await asyncio.gather(
            self.ingestion.begin_product_integration(self.stopped_id, older),
            self.ingestion.begin_product_integration(self.stopped_id, newer),
        )
        await self.ingestion.set_product_integration_status(self.stopped_id, 'failed', older, '旧任务失败')
        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.stopped_id)
        self.assertEqual((detail['integrationStatus'], detail['integrationLastTaskId']), ('running', newer))
        await self.ingestion.set_product_integration_status(self.stopped_id, 'failed', newer, '新任务失败')
        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.stopped_id)
        self.assertEqual((detail['integrationStatus'], detail['integrationLastTaskId']), ('failed', newer))

    async def test_worker_cancellation_keeps_completed_lookup_and_skips_later_types(self):
        adapter = Mock(discover_documents=AsyncMock(return_value={
            'candidates': [], 'searchedPages': ['https://example.test/list'], 'pageFailures': [],
        }))
        processor = CompanyDocumentProcessor(test_crawl_url(), adapter, self.ingestion, self.review)
        tasks = MySQLTaskService(test_crawl_url(), product_database_url=test_database_url())
        mark_not_found = self.ingestion.mark_not_found

        async def cancel_after_first_result(product_id, kind, task_id, **kwargs):
            await mark_not_found(product_id, kind, task_id, **kwargs)
            if kind == 'clause':
                cancelled = await asyncio.to_thread(tasks.cancel, task_id)
                self.assertEqual(cancelled['status'], 'cancelled')

        with patch.object(self.ingestion, 'mark_not_found', side_effect=cancel_after_first_result):
            await processor.process(self.task_id)

        detail = self._read_detail()
        states = self._official_states(detail)
        self.assertEqual(detail['integrationStatus'], 'not_started')
        self.assertEqual(states['clause']['taskId'], self.task_id)
        self.assertTrue(all(result['taskId'] is None for kind, result in states.items() if kind != 'clause'))

    async def test_bound_external_cancellation_after_catalog_validation_skips_attachment_result(self):
        adapter, processor = self._changed_catalog(malformed=True)
        tasks = MySQLTaskService(test_crawl_url(), product_database_url=test_database_url())
        mark_search_failed = self.ingestion.mark_search_failed

        async def cancel_before_attachment_result(product_id, kind, task_id, reason, **kwargs):
            if (product_id, kind) == (self.stopped_id, 'cash_value_table'):
                cancelled = await asyncio.to_thread(tasks.cancel, task_id)
                self.assertEqual(cancelled['status'], 'cancelled')
            await mark_search_failed(product_id, kind, task_id, reason, **kwargs)

        def model(goal, system, config, task_id, tools):
            handlers = {tool['schema']['name']: tool['handler'] for tool in tools}
            handlers['query_product_catalog']({'sales_status': '在售'})
            catalog = handlers['query_product_catalog']({'sales_status': '停售'})
            self.assertTrue(any(item['type'] == 'cash_value_table' for item in catalog.get('attachmentFailures', [])),
                            catalog)
            return {'status': 'completed'}

        with patch.object(self.ingestion, 'mark_search_failed', side_effect=cancel_before_attachment_result):
            await self._run_changed_hermes(adapter, processor, model)

        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.stopped_id)
        self.assertEqual(tasks.get(self.task_id)['status'], 'cancelled')
        self.assertIsNone(self._official_states(detail)['cash_value_table']['taskId'])

    async def test_bound_external_cancellation_before_hash_invalidation_keeps_published_gap(self):
        adapter, processor = self._changed_catalog()
        tasks = MySQLTaskService(test_crawl_url(), product_database_url=test_database_url())
        record_changed_row = processor._record_changed_row

        def cancel_before_invalidation(*args, **kwargs):
            self.assertEqual(tasks.cancel(self.task_id)['status'], 'cancelled')
            return record_changed_row(*args, **kwargs)

        def model(goal, system, config, task_id, tools):
            handlers = {tool['schema']['name']: tool['handler'] for tool in tools}
            handlers['query_product_catalog']({'sales_status': '在售'})
            catalog = handlers['query_product_catalog']({'sales_status': '停售'})
            candidate, = catalog['candidates']
            self.assertEqual(handlers['acquire_product_document']({'candidate_id': candidate['candidateId']}),
                             {'status': 'cancelled', 'reason': 'crawl_task_cancelled'})
            return {'status': 'completed'}

        with patch.object(processor, '_record_changed_row', side_effect=cancel_before_invalidation):
            await self._run_changed_hermes(adapter, processor, model)

        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.stopped_id)
        states = self._official_states(detail)
        self.assertEqual((states['rate_table']['status'], states['rate_table']['taskId']),
                         ('not_provided', self.task_id))
        self.assertIsNone(states['clause']['taskId'])

    async def test_acquisition_cancelled_after_retention_preserves_receipts_without_publishing(self):
        tasks = MySQLTaskService(test_crawl_url(), product_database_url=test_database_url())
        clause = self._clause()
        await self.ingestion.mark_search_failed(self.on_sale_id, 'clause', self.task_id, '先前目录结果')
        previous = self._official_states(self._read_detail())['clause']
        link = self.ingestion._link_existing

        def cancel_after_retention(*args, **kwargs):
            self.assertEqual(tasks.cancel(self.task_id)['status'], 'cancelled')
            return link(*args, **kwargs)

        with patch.object(self.ingestion, '_link_existing', side_effect=cancel_after_retention):
            success = await self.ingestion.ingest_candidate(
                self.company_id, clause, product_id=self.on_sale_id, task_id=self.task_id,
            )
        failure = await self.ingestion.ingest_candidate(
            self.company_id, {**clause, 'type': 'rate_table'}, product_id=self.on_sale_id, task_id=self.task_id,
            downloaded={'ok': False, 'reason': 'network', 'message': '已结束的下载失败'},
        )
        await self.ingestion.set_product_integration_status(self.on_sale_id, 'failed', self.task_id, '迟到的收尾')
        detail = self._read_detail()
        self.crawl_cursor.execute('SELECT task_id FROM document_failure WHERE id=%s', (failure['failureId'],))
        self.assertEqual(self.crawl_cursor.fetchone()['task_id'], self.task_id)
        self.assertEqual(detail['sources'][0]['id'], success['sourceId'])
        self.assertEqual(detail['integrationStatus'], 'not_started')
        states = self._official_states(detail)
        self.assertEqual(states['clause'], previous)
        self.assertIsNone(states['rate_table']['taskId'])

    async def test_operator_can_assign_retained_source_after_task_cancellation(self):
        tasks = MySQLTaskService(test_crawl_url(), product_database_url=test_database_url())
        review = MySQLReviewReporter(test_crawl_url(), test_database_url())
        candidate = {**self._clause(), 'productIds': []}
        receipt = await self.ingestion.ingest_candidate(self.company_id, candidate, task_id=self.task_id)
        item = review.record_document_attribution(self.task_id, candidate, receipt['documentId'], receipt['sourceId'])
        self.assertEqual(tasks.cancel(self.task_id)['status'], 'cancelled')

        review.resolve(item['id'], {'action': 'assign', 'productId': self.on_sale_id})

        detail = self._read_detail()
        self.assertEqual(detail['sources'][0]['id'], receipt['sourceId'])
        self.assertEqual(self._official_states(detail)['clause']['status'], 'downloaded')

    async def test_directory_exception_preserves_newer_result_without_newer_claim(self):
        newer = self._newer_task()
        await self.ingestion.mark_search_failed(self.on_sale_id, 'clause', newer, '新任务查证')
        adapter = Mock(discover_documents=AsyncMock(side_effect=RuntimeError('旧目录失败')))
        processor = CompanyDocumentProcessor(test_crawl_url(), adapter, self.ingestion, self.review)
        with self.assertRaisesRegex(RuntimeError, '旧目录失败'):
            await processor.process(self.task_id)
        detail = self._read_detail()
        self.assertEqual((detail['integrationStatus'], detail['integrationLastTaskId']), ('failed', self.task_id))
        states = self._official_states(detail)
        self.assertEqual(states['clause'], {'status': 'search_failed', 'reason': '新任务查证', 'taskId': newer})
        self.assertEqual(states['rate_table'], {
            'status': 'search_failed', 'reason': '旧目录失败', 'taskId': self.task_id,
        })
        self.assertTrue(all(unit['lastError'] == '旧目录失败' for unit in self.tasks.get(self.task_id)['units']))

    async def test_unbound_status_write_keeps_last_write_behavior(self):
        newer = self._newer_task()
        await self.ingestion.begin_product_integration(self.on_sale_id, newer)
        await self.ingestion.mark_search_failed(self.on_sale_id, 'rate_table', newer, '绑定任务结果')
        await self.ingestion.mark_not_found(self.on_sale_id, 'rate_table')
        detail = self._read_detail()
        self.assertEqual(self._official_states(detail)['rate_table'], {
            'status': 'not_found', 'reason': '官网查全未见，协会披露情况未知', 'taskId': None,
        })
        self.assertEqual((detail['integrationStatus'], detail['integrationLastTaskId']), ('running', newer))

    async def test_worker_keeps_invalidation_when_review_fails_and_a_retry_is_cancelled(self):
        _, processor = self._changed_catalog()
        record = self.review.record_document_attribution

        def interrupted_review(task_id, candidate, *args):
            if candidate['matchEvidence']['reason'] == 'identity_changed':
                raise RuntimeError('复核写入中止')
            return record(task_id, candidate, *args)

        with patch.object(self.review, 'record_document_attribution', side_effect=interrupted_review):
            with self.assertRaisesRegex(RuntimeError, '复核写入中止'):
                await processor.process(self.task_id)
        failed = self.tasks.get(self.task_id)
        self.assertEqual(failed['status'], 'failed')
        evidence, = failed['scope']['unconfirmedOfficialIdentities']
        self.assertEqual(evidence['matchEvidence']['reason'], 'identity_changed')

        self.tasks.queue = Mock(enqueue=AsyncMock())
        await self.tasks.retry(self.task_id)
        download = self.ingestion.download

        async def cancel_on_recheck(url, **kwargs):
            if self.stopped_name in url:
                await asyncio.to_thread(self.tasks.cancel, self.task_id)
            return await download(url, **kwargs)

        self.ingestion.download = cancel_on_recheck
        await processor.process(self.task_id)
        self.assertEqual(self.tasks.get(self.task_id)['status'], 'cancelled')
        self.assertEqual(self.tasks.get(self.task_id)['scope']['unconfirmedOfficialIdentities'], [evidence])
        products = MySQLProductService(test_database_url(), test_crawl_url())
        self.assertTrue(all(result['status'] == 'attribution_pending'
                            for result in self._official_states(products.get(self.stopped_id)).values()))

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
