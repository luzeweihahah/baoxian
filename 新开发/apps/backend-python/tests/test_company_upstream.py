import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

import httpx


class CompanyUpstreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_preserves_versions_and_isolates_a_failed_source(self):
        required = ('TEST_DATABASE_URL', 'TEST_CRAWL_DATABASE_URL', 'TEST_REDIS_URL', 'MINIO_PORT')
        if any(not os.environ.get(key) for key in required):
            self.skipTest('requires explicitly configured isolated MySQL, Redis and MinIO')

        from baoxian_api.companies import MySQLCompanyService
        from baoxian_api.company_upstream import CompanyUpstream, SourceObservation
        from baoxian_api.documents import DocumentService
        from baoxian_api.company_materials import CompanyMaterials, CompanyMaterialsQuery
        from baoxian_api.dividend.history_store import MySQLDividendHistory
        from baoxian_api.products import MySQLProductService
        from baoxian_api.queue import BullMQTaskQueue
        from baoxian_api.storage import MinioStorage
        from baoxian_api.tasks import MySQLTaskService
        from baoxian_api.worker_runtime import create_runtime

        product_url, crawl_url, redis_url, minio_port = (os.environ[key] for key in required)
        name = f'up15-{uuid4().hex}'
        companies = MySQLCompanyService(product_url)
        company_id = companies.create({'name': name})['id']
        queue = BullMQTaskQueue(redis_url, name)
        self.addAsyncCleanup(queue.close)
        self.addAsyncCleanup(queue.queue.obliterate, {'force': True})
        storage = MinioStorage('127.0.0.1', int(minio_port), False,
                               os.environ['MINIO_ACCESS_KEY'], os.environ['MINIO_SECRET_KEY'], name)
        tasks = MySQLTaskService(crawl_url, queue=queue, product_database_url=product_url)
        upstream = CompanyUpstream(product_url, tasks, storage)
        products = MySQLProductService(product_url, crawl_url)
        documents = DocumentService(product_url, crawl_url, storage)
        materials = CompanyMaterials(companies, products, documents, tasks, MySQLDividendHistory(product_url),
                                     upstream=upstream)

        def observation(day, count, body):
            return SourceObservation(category='securities_quarterly_report', source='exchange', source_scope='issuer',
                                     report_period='2026-Q1', fetched_at=f'2026-04-{day:02}T00:00:00+08:00',
                                     source_url='https://example.test/filing.pdf', unit='CNY',
                                     facts={'net_profit': count}, content_type='application/pdf', body=body)

        original, corrected = observation(10, 7, b'first'), observation(12, 8, b'corrected')
        failed = SourceObservation(category='legal_entity', source='registry', source_scope='licences',
                                   fetched_at='2026-04-12T00:00:00Z', source_url='https://example.test/registry',
                                   unit='licence', failure='source temporarily unavailable')
        runtime = await create_runtime(
            {'DATABASE_URL': product_url, 'CRAWL_DATABASE_URL': crawl_url, 'REDIS_URL': redis_url,
             'CRAWL_QUEUE_NAME': name, 'ASSOCIATION_SOURCE': 'fixture'},
            storage=storage, enable_refresh=False, enable_recovery=False,
        )
        self.addAsyncCleanup(runtime.close)

        async def wait(task_id):
            async with asyncio.timeout(20):
                while await queue.get_job_state(f'crawl-{task_id}') not in {'completed', 'failed'}:
                    await asyncio.sleep(.05)
            return await asyncio.to_thread(tasks.get, task_id)

        # A chronologically older retained document can arrive after its correction.
        revision = await upstream.submit(company_id, [corrected, failed])
        replay = await upstream.submit(company_id, [failed, corrected])
        self.assertEqual(replay['id'], revision['id'])
        finished = await wait(revision['id'])
        self.assertEqual(finished['status'], 'partial_failed')
        self.assertEqual({unit['state'] for unit in finished['units']}, {'completed', 'failed'})
        await wait((await upstream.submit(company_id, [original]))['id'])

        result = await materials.read(company_id, CompanyMaterialsQuery(view='dossier', report_period='2026-Q1'))
        first, current = sorted(result['upstream_versions'], key=lambda item: item['fetched_at'])
        self.assertEqual(first['fetched_at'], '2026-04-09T16:00:00Z')
        self.assertEqual((first['current'], current['current'], current['previous_id']), (False, True, first['id']))
        self.assertEqual(current['facts'], {'net_profit': 8})
        self.assertEqual((await materials.read_upstream_original(company_id, first['id']))['body'], b'first')

        receipt = await materials.read(company_id, CompanyMaterialsQuery(receipt_id=revision['id']))
        self.assertEqual(receipt['receipt']['status'], 'partial_failed')
        self.assertEqual(receipt['receipt']['failures'][0]['source'], 'registry')
        self.assertTrue(receipt['receipt']['sources'][0]['original_url'].endswith(f"/{current['id']}"))
        self.assertTrue(any(scope['status'] == 'failed' and scope['source'] == 'registry'
                            for scope in receipt['coverage']['scopes']))

        from baoxian_api.company_upstream_cli import solvency_observations
        from test_company_disclosure_analytics import report

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / 'a').mkdir()
        (root / 's').mkdir()
        captured = report('2026-Q2', 'corrected', company_id=company_id)
        captured['capturedAt'] = '2026-04-09T16:32:00Z'
        body = b'%PDF retained solvency source'
        captured['original'].update(sha256=sha256(body).hexdigest(), sizeBytes=len(body))
        (root / captured['original']['path']).write_bytes(body)
        (root / captured['resultPath']).write_text(json.dumps(captured), encoding='utf-8')
        imported = await upstream.submit(company_id, solvency_observations(root, company_id))
        await wait(imported['id'])
        migrated = await materials.read(company_id, CompanyMaterialsQuery(view='dossier', report_period='2026-Q2'))
        saved, = migrated['quarters'][0]['reports']
        self.assertEqual(saved['capturedAt'], captured['capturedAt'])
        self.assertEqual(saved['facts']['netProfit'][0]['unit'], '人民币万元')
        self.assertIn('/upstream-originals/', saved['original']['original_url'])
        self.assertEqual(len([cite for cite in migrated['citations'] if cite['category'] == 'solvency']), 1)

    async def test_live_dividend_request_has_durable_receipt_and_retries_only_the_failed_selection(self):
        required = ('TEST_DATABASE_URL', 'TEST_CRAWL_DATABASE_URL', 'TEST_REDIS_URL', 'MINIO_PORT')
        if any(not os.environ.get(key) for key in required):
            self.skipTest('requires explicitly configured isolated MySQL, Redis and MinIO')

        from baoxian_api.company_material_acquisition import CompanyMaterialAcquisition
        from baoxian_api.company_upstream import CompanyUpstream
        from baoxian_api.dividend.history_store import MySQLDividendHistory
        from baoxian_api.queue import BullMQTaskQueue
        from baoxian_api.storage import MinioStorage
        from baoxian_api.tasks import MySQLTaskService
        from baoxian_api.worker_runtime import create_runtime
        from test_chinalife_disclosures import COMPANY, DIVIDEND, PRODUCT, ROOT, SERVICE

        product_url, crawl_url, redis_url, minio_port = (os.environ[key] for key in required)
        marker = f'up15-dividend-{uuid4().hex}'
        history = MySQLDividendHistory(product_url)
        company = next((item for item in history.list() if item['name'] == COMPANY), None)
        company = company or history.create({'name': COMPANY, 'officialSiteUrl': ROOT})
        queue = BullMQTaskQueue(redis_url, marker)
        self.addAsyncCleanup(queue.close)
        self.addAsyncCleanup(queue.queue.obliterate, {'force': True})
        tasks = MySQLTaskService(crawl_url, queue=queue, product_database_url=product_url)
        storage = MinioStorage('127.0.0.1', int(minio_port), False,
                               os.environ['MINIO_ACCESS_KEY'], os.environ['MINIO_SECRET_KEY'], marker)
        upstream = CompanyUpstream(product_url, tasks, storage)
        acquisition = CompanyMaterialAcquisition(history, None, tasks, None)
        searched = []

        def respond(request):
            if str(request.url) == DIVIDEND:
                return httpx.Response(200, text='<iframe class="tl-iframe" src="/public/bonus"></iframe>')
            if request.url.path == '/public/bonus':
                return httpx.Response(200, text=(f'<div class="bonus-public-page" data-service-url="{SERVICE}" '
                    'data-public-api-key="fixture" data-active-table-token="fixture-context"></div>'))
            action = request.url.params['action']
            if action == 'products':
                return httpx.Response(200, json={'products': [{'insuranceCode': 'UP15', 'insuranceName': PRODUCT}]})
            if action == 'years':
                return httpx.Response(200, json={'years': [2024, 2025]})
            year = int(request.url.params['year'])
            searched.append(year)
            if year == 2024:
                return httpx.Response(503)
            return httpx.Response(200, json={'insuranceCode': 'UP15', 'year': year, 'insuranceName': PRODUCT,
                                             'rate': '114%', 'applicable': True})

        async def wait(task_id):
            async with asyncio.timeout(45):
                while await queue.get_job_state(f'crawl-{task_id}') not in {'completed', 'failed'}:
                    await asyncio.sleep(.05)
            return await acquisition.read(task_id, company_id=company['id'])

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            runtime = await create_runtime(
                {'DATABASE_URL': product_url, 'CRAWL_DATABASE_URL': crawl_url, 'REDIS_URL': redis_url,
                 'CRAWL_QUEUE_NAME': marker, 'ASSOCIATION_SOURCE': 'fixture'},
                storage=storage, client=client, enable_refresh=False, enable_recovery=False,
            )
            try:
                selections = [('UP15', 2025), ('UP15', 2024)]
                task = await upstream.submit_dividend(company['id'], request_id=marker, selections=selections)
                replay = await upstream.submit_dividend(company['id'], request_id=marker, selections=reversed(selections))
                self.assertEqual(replay['id'], task['id'])
                receipt = await wait(task['id'])
                self.assertEqual(receipt['status'], 'partial_failed')
                self.assertEqual(receipt['failures'][0]['reportYear'], 2024)
                self.assertEqual(len(receipt['sources']), 3)
                snapshot, = history.read(company['id'], name='chinalife-rates:UP15:2025')
                self.assertEqual(snapshot['rows'][0]['rates']['dividend']['percent'], '114')
                self.assertEqual(snapshot['capturedAt'], snapshot['source']['fetchedAt'])
                retry = await tasks.retry_failed(task['id'])
                self.assertEqual((await wait(retry['id']))['status'], 'failed')
                self.assertEqual(searched, [2024, 2025, 2024])
            finally:
                await runtime.close()
