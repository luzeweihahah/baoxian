import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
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

        inconsistent = observation(13, 10, b'inconsistent').model_copy(update={
            'facts': {'securities_filing': {'issues': [{'reason': 'summary_statement_mismatch',
                                                       'field': 'netProfit'}]}},
        })
        unrelated = observation(13, 12, b'unrelated').model_copy(update={'source_scope': 'another-scope'})
        mixed = await wait((await upstream.submit(company_id, [inconsistent, unrelated]))['id'])
        self.assertEqual(mixed['status'], 'partial_failed')
        view = await materials.read(company_id, CompanyMaterialsQuery(report_period='2026-Q1'))
        anomaly, = view['upstream_reviews']
        self.assertEqual(anomaly['kind'], 'fact_conflict')
        self.assertEqual(anomaly['status'], 'pending')
        self.assertEqual(anomaly['task_id'], mixed['id'])
        issuer_current, = [row for row in view['upstream_versions'] if row['current'] and row['source_scope'] == 'issuer']
        self.assertEqual(issuer_current['id'], current['id'])

        from baoxian_api.app import create_app
        from baoxian_api.insurance_conversation import ConversationTools
        from baoxian_api.insurance_mcp import build_server
        from baoxian_api.tasks import TaskNotControllableError

        conflict_receipt = await materials.read(company_id, CompanyMaterialsQuery(receipt_id=mixed['id']))
        self.assertEqual(conflict_receipt['receipt']['failures'][0]['review_id'], anomaly['id'])
        with self.assertRaises(TaskNotControllableError):
            await tasks.retry_failed(mixed['id'])
        same_bad = await wait((await upstream.submit(company_id, [inconsistent]))['id'])
        repeats = await materials.read(company_id, CompanyMaterialsQuery(receipt_id=same_bad['id']))
        self.assertEqual(repeats['upstream_reviews'][0]['id'], anomaly['id'])

        app = create_app(internal_api_token='up17-fixture', company_materials=materials)
        query = {'report_period': '2026-Q1'}
        args = {'company_id': company_id, 'query': query}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://up17.test',
                                     headers={'Authorization': 'Bearer up17-fixture'}) as api:
            http = await api.get(f'/api/insurance/companies/{company_id}/materials', params=query)
            self.assertEqual(http.status_code, 200, http.text)
            mcp = await build_server(api).call_tool('get_insurance_company_materials', args)
            self.assertEqual(mcp.structuredContent['upstream_reviews'], http.json()['upstream_reviews'])
            agent = ConversationTools(products, None, None, None, None, company_materials=materials)
            reply = await asyncio.to_thread(agent._company_materials, args)
            self.assertEqual(reply['upstream_reviews'], http.json()['upstream_reviews'])
            self.assertEqual(reply['coverage'], http.json()['coverage'])
            self.assertEqual(mcp.structuredContent['coverage'], http.json()['coverage'])

        identity = observation(13, 11, b'wrong owner').model_copy(update={
            'ownership': {'company_id': company_id + 1}, 'source_scope': 'other-issuer',
        })
        missing = observation(13, 11, b'fields missing').model_copy(update={
            'source_scope': 'missing-fields', 'facts': {'securities_filing': {'missing_fields': ['netProfit']}},
        })
        damaged = observation(13, 11, b'expected original').model_copy(update={'source_scope': 'damaged-original'})
        await storage.put('company-upstream/sha256/' + sha256(damaged.body).hexdigest(),
                          b'wrong bytes', 'application/pdf')
        rejected = await wait((await upstream.submit(company_id, [identity, missing, damaged]))['id'])
        self.assertEqual(rejected['status'], 'failed')
        reviews = await asyncio.to_thread(upstream.reviews.list, company_id)
        self.assertEqual({row['kind'] for row in reviews},
                         {'fact_conflict', 'identity_conflict', 'original_integrity', 'required_evidence'})

        await asyncio.to_thread(upstream.reviews.assign, company_id, anomaly['id'], 'reviewer', 'dispatcher')
        cleaned = observation(14, 9, b'reviewed correction')
        replay = (anomaly['id'], 'reviewer', 'Verified the statement period against the corrected original')
        replay_task = await wait((await upstream.submit(company_id, [cleaned], replay=replay))['id'])
        self.assertEqual(replay_task['status'], 'completed')
        self.assertEqual((await upstream.submit(company_id, [cleaned], replay=replay))['id'], replay_task['id'])
        reviews = await asyncio.to_thread(upstream.reviews.list, company_id)
        resolved = next(row for row in reviews if row['id'] == anomaly['id'])
        self.assertEqual(resolved['status'], 'resolved')
        self.assertEqual([event['action'] for event in resolved['history']], ['assign', 'replay', 'publish'])
        view = await materials.read(company_id, CompanyMaterialsQuery(report_period='2026-Q1'))
        self.assertFalse(any(scope.get('evidence', {}).get('review_id') == anomaly['id']
                             for scope in view['coverage']['scopes']))
        issuer_current, = [row for row in view['upstream_versions'] if row['current'] and row['source_scope'] == 'issuer']
        self.assertEqual(issuer_current['facts'], {'net_profit': 9})
        self.assertEqual((await materials.read_upstream_original(company_id, current['id']))['body'], b'corrected')

        from baoxian_api.company_upstream import _source_row

        profile_body = b'<html>controlled public register</html>'
        observed = dict(kind='legal_entity', locator='row 1', observedOn='2026-04-10', value={'name': name})
        profile = SourceObservation(
            category='legal_entity', source='nfra_legal_entities', source_scope='register',
            fetched_at='2026-04-10T00:00:00Z', source_url='https://www.nfra.gov.cn/fixture',
            unit='record', body=profile_body, content_type='text/html', facts={'profile_facts': [observed]},
            provenance={'profile_evidence': dict(kind='regulator', url='https://www.nfra.gov.cn/fixture',
                        capturedAt='2026-04-10T00:00:00Z', sha256=sha256(profile_body).hexdigest(),
                        contentType='text/html')},
        )
        row = _source_row(profile)
        await storage.put_if_absent('company-upstream/sha256/' + row['sha256'], profile_body, 'text/html')
        with patch.object(upstream, '_insert_version', side_effect=RuntimeError('version write failed')):
            with self.assertRaisesRegex(RuntimeError, 'version write failed'):
                await upstream._evaluate(company_id, mixed['id'], 'rollback-probe', row)
        with upstream._connect() as conn, conn.cursor() as cursor:
            cursor.execute('SELECT COUNT(*) AS total FROM company_profile_fact WHERE company_id=%s', (company_id,))
            self.assertEqual(cursor.fetchone()['total'], 0)
        self.assertEqual((await wait((await upstream.submit(company_id, [profile]))['id']))['status'], 'completed')
        with upstream._connect() as conn, conn.cursor() as cursor:
            cursor.execute('SELECT COUNT(*) AS total FROM company_profile_fact WHERE company_id=%s', (company_id,))
            self.assertEqual(cursor.fetchone()['total'], 1)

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
        code = marker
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
        response_mode = 'unavailable'

        def respond(request):
            if str(request.url) == DIVIDEND:
                return httpx.Response(200, text='<iframe class="tl-iframe" src="/public/bonus"></iframe>')
            if request.url.path == '/public/bonus':
                return httpx.Response(200, text=(f'<div class="bonus-public-page" data-service-url="{SERVICE}" '
                    'data-public-api-key="fixture" data-active-table-token="fixture-context"></div>'))
            action = request.url.params['action']
            if action == 'products':
                return httpx.Response(200, json={'products': [{'insuranceCode': code, 'insuranceName': PRODUCT}]})
            if action == 'years':
                return httpx.Response(200, json={'years': [2024, 2025]})
            year = int(request.url.params['year'])
            searched.append(year)
            if year == 2024 and response_mode == 'unavailable':
                return httpx.Response(503)
            issuer_code = 'another-product' if year == 2024 and response_mode == 'mismatched' else code
            return httpx.Response(200, json={'insuranceCode': issuer_code, 'year': year, 'insuranceName': PRODUCT,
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
                selections = [(code, 2025), (code, 2024)]
                task = await upstream.submit_dividend(company['id'], request_id=marker, selections=selections)
                replay = await upstream.submit_dividend(company['id'], request_id=marker, selections=reversed(selections))
                self.assertEqual(replay['id'], task['id'])
                receipt = await wait(task['id'])
                self.assertEqual(receipt['status'], 'partial_failed')
                self.assertEqual(receipt['failures'][0]['reportYear'], 2024)
                self.assertEqual(len(receipt['sources']), 3)
                snapshot, = history.read(company['id'], name=f'chinalife-rates:{code}:2025')
                self.assertEqual(snapshot['rows'][0]['rates']['dividend']['percent'], '114')
                self.assertEqual(snapshot['capturedAt'], snapshot['source']['fetchedAt'])
                retry = await tasks.retry_failed(task['id'])
                self.assertEqual((await wait(retry['id']))['status'], 'failed')
                self.assertEqual(searched, [2024, 2025, 2024])

                response_mode = 'mismatched'
                bad = await upstream.submit_dividend(company['id'], request_id=marker + '-mismatch',
                                                     selections=[(code, 2024)])
                failed = await wait(bad['id'])
                review_id = failed['failures'][0]['review_id']
                overlapping = await upstream.submit_dividend(company['id'], request_id=marker + '-overlap',
                                                             selections=[(code, 2024), (code, 2025)])
                shared = await wait(overlapping['id'])
                self.assertEqual(shared['failures'][0]['review_id'], review_id)
                await asyncio.to_thread(upstream.reviews.assign, company['id'], review_id, 'reviewer', 'dispatcher')
                self.assertEqual(history.read(company['id'], name=f'chinalife-rates:{code}:2024'), [])

                response_mode = 'corrected'
                decision = dict(operator='reviewer', note='The source corrected the option code', request_id=marker)
                replay = await upstream.replay_source(company['id'], review_id, **decision)
                self.assertEqual((await wait(replay['id']))['status'], 'completed')
                self.assertEqual((await upstream.replay_source(company['id'], review_id, **decision))['id'], replay['id'])
                self.assertEqual(searched, [2024, 2025, 2024, 2024, 2024, 2025, 2024])
                saved, = history.read(company['id'], name=f'chinalife-rates:{code}:2024')
                reviews = await asyncio.to_thread(upstream.reviews.list, company['id'])
                resolved = next(row for row in reviews if row['id'] == review_id)
                self.assertEqual(resolved['status'], 'resolved')
                self.assertEqual(resolved['history'][-1]['publication'], {'snapshot_ids': [saved['id']]})
            finally:
                await runtime.close()
