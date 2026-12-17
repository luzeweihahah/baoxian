import asyncio
import json
import os
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx

from baoxian_api.company_disclosures import CHINALIFE_SOLVENCY_URL, ChinaLifeCompanyDisclosures
from baoxian_api.company_gateway import CompanyHttpGateway
from baoxian_api.company_refresh import AXA, CompanyRefresh, SOURCES, REFRESH_JOB
from baoxian_api.company_upstream import SourceObservation
from baoxian_api.tasks import _retry_upstream_source


class CompanyRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_scheduled_source_retries_failed_company_and_starts_new_work_for_other_company(self):
        aia = dict(id=71, name='友邦人寿保险有限公司', officialSiteUrl='https://www.aia.com.cn')
        axa = dict(id=72, name=AXA, officialSiteUrl='https://www.icbc-axa.com')
        tasks = SimpleNamespace(
            latest_source_refresh=lambda company_id, category: (
                dict(id=1, status='partial_failed', parent_task_id=None) if company_id == 71 else None),
            retry_failed=AsyncMock(), create_company_upstream_task=AsyncMock(),
        )
        upstream = SimpleNamespace(storage=None, list=lambda: [aia, axa], tasks=tasks)
        refresh = CompanyRefresh(None, upstream, 'mysql://localhost/test', enabled=True)
        queue = SimpleNamespace(upsertJobScheduler=AsyncMock())
        await refresh.schedule(queue)
        self.assertEqual(queue.upsertJobScheduler.await_count, len(SOURCES))
        self.assertEqual(queue.upsertJobScheduler.await_args.kwargs['job_name'], REFRESH_JOB)
        await refresh.enqueue('solvency', 'tick-1')
        tasks.retry_failed.assert_awaited_once_with(1)
        company, source = tasks.create_company_upstream_task.await_args.args
        self.assertEqual(company, axa)
        self.assertEqual(next(iter(source.values()))['live_refresh'], 'solvency')

    def test_plans_include_solvency_for_all_registered_insurers(self):
        refresh = CompanyRefresh(None, None, 'mysql://localhost/test', enabled=False)
        for name, site, expect_div, expect_sec in (
            ('中国太平洋人寿保险股份有限公司', 'https://www.cpic.com.cn', True, True),
            ('新华人寿保险股份有限公司', 'https://www.newchinalife.com', True, True),
            ('中国平安人寿保险股份有限公司', 'https://life.pingan.com', True, True),
            ('中国人民人寿保险股份有限公司', 'https://www.picclife.com', False, True),
            ('中邮人寿保险股份有限公司', 'https://www.chinapost-life.com', True, True),
            ('泰康人寿保险有限责任公司', 'https://www.taikanglife.com', True, True),
            ('阳光人寿保险股份有限公司', 'https://life.sinosig.com', False, False),
        ):
            plans = refresh.plans({'id': 1, 'name': name, 'officialSiteUrl': site})
            self.assertIn('solvency', plans)
            if expect_div:
                self.assertIn('dividend', plans)
            if expect_sec:
                self.assertIn('securities_quarterly_report', plans)
            if name == '新华人寿保险股份有限公司':
                self.assertIn('institution_event', plans)

    def test_retry_scope_preserves_only_failed_items(self):
        source = {'live_refresh': 'solvency'}
        retry = _retry_upstream_source(source, {'failures': [{'reason': 'timeout', 'target': 'https://a.test/r.pdf'}]})
        self.assertEqual(retry['refresh_retry'], {'targets': ['https://a.test/r.pdf']})
        request = _retry_upstream_source({'live_refresh': 'dividend'}, {'failures': [
            {'reason': 'timeout', 'productCode': 'SJJ', 'reportYear': 2025},
        ]})
        self.assertEqual(request['refresh_retry'], {'selections': [('SJJ', 2025)]})

    async def test_china_life_discovers_historical_report_through_official_post(self):
        root = CHINALIFE_SOLVENCY_URL
        name = '/tzzgx/tzzgx/dqbg/cfnljbzy/'
        def row(year):
            return dict(title=f'{year}年3季度偿付能力报告摘要', date=f'{year}-10-31', url=f'/{year}.pdf')

        first = dict(active=True, url=name, catalogList=[row(2026)], total='2', getListUrl='/pagination')

        def respond(request):
            if str(request.url) == root:
                return httpx.Response(200, text='<script>$("#items").secondPage({data:{"obj":' +
                                      json.dumps([first], ensure_ascii=False) +
                                      ',"currentPage":1,"pageSize":1}});</script>')
            self.assertEqual((request.method, request.content), ('POST', b'currentPage=2&pageSize=1'))
            return httpx.Response(200, json=[dict(active=True, catalogList=[row(2025)], total='2')])

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            gateway = CompanyHttpGateway(client, lambda: {
                'retryAttempts': 1, 'requestTimeoutMs': 3000, 'domainIntervalMs': 0,
            }, AsyncMock())
            with TemporaryDirectory() as folder:
                source = ChinaLifeCompanyDisclosures(2, gateway=gateway, output_dir=folder)
                receipt = await source.discover(kind='solvency', periods=['2025-Q3'])
                candidate, = receipt['candidates']
                self.assertEqual(candidate['disclosure']['page'], 2)
                self.assertTrue((Path(folder) / candidate['disclosure']['path']).is_file())
        self.assertEqual(receipt['listingScope']['declaredTotal'], 2)
        self.assertEqual(receipt['unmatchedPeriods'], [])

    async def test_worker_publishes_live_observation_and_retries_failed_item(self):
        required = ('TEST_DATABASE_URL', 'TEST_CRAWL_DATABASE_URL', 'TEST_REDIS_URL', 'MINIO_PORT')
        if not all(os.environ.get(key) for key in required):
            self.skipTest('requires isolated MySQL, Redis, and MinIO')
        from baoxian_api.companies import MySQLCompanyService
        from baoxian_api.company_material_acquisition import CompanyMaterialAcquisition
        from baoxian_api.company_upstream import CompanyUpstream
        from baoxian_api.queue import BullMQTaskQueue
        from baoxian_api.storage import MinioStorage
        from baoxian_api.tasks import MySQLTaskService, UPSTREAM_TASK
        from baoxian_api.worker import create_worker

        product, crawl, redis, port = (os.environ[key] for key in required)
        hosts = MySQLCompanyService(product)
        name = 'up16-' + uuid4().hex
        company = hosts.create({'name': name})
        queue = BullMQTaskQueue(redis, name)
        self.addAsyncCleanup(queue.close)
        self.addAsyncCleanup(queue.queue.obliterate, {'force': True})
        storage = MinioStorage('127.0.0.1', int(port), False, os.environ['MINIO_ACCESS_KEY'],
                               os.environ['MINIO_SECRET_KEY'], name)
        tasks = MySQLTaskService(crawl, queue=queue, product_database_url=product)
        upstream = CompanyUpstream(product, tasks, storage)
        recovery = []
        url = 'https://example.test/public-notice'
        body = b'<html>test notice</html>'
        next_body = body
        healthy = False

        async def process(company_row, category, publish, retry):
            recovery.append(retry)
            self.assertEqual(company_row['id'], company['id'])
            record = SourceObservation(category=category, source='notice', source_scope='test', source_url=url,
                                       fetched_at=datetime.now(timezone.utc), unit='notice', body=next_body,
                                       content_type='text/html', facts={'name': name})
            await publish(record)
            failures = [{'reason': 'timeout', 'target': 'https://example.test/second'}] if not (healthy or retry) else []
            return {'failures': failures}

        upstream.refresh = SimpleNamespace(process=process)
        worker = create_worker(name, redis, tasks, {UPSTREAM_TASK: upstream},
                               company_lock=SimpleNamespace(acquire=AsyncMock(return_value=AsyncMock())))
        self.addAsyncCleanup(worker.close)

        async def finish(task):
            async with asyncio.timeout(15):
                while await queue.get_job_state(f"crawl-{task['id']}") not in {'completed', 'failed'}:
                    await asyncio.sleep(.05)
            return await asyncio.to_thread(tasks.get, task['id'])

        item = dict(category='legal_entity', source='test', source_scope='test', source_url=url,
                    report_period=None, live_refresh='legal_entity')
        first = await finish(await tasks.create_company_upstream_task(company, {'test': item}))
        self.assertEqual(first['status'], 'partial_failed')
        self.assertEqual(tasks.latest_source_refresh(company['id'], 'legal_entity')['id'], first['id'])
        receipt = await CompanyMaterialAcquisition(hosts, None, tasks, None).read(first['id'])
        self.assertEqual(receipt['sources'][0]['sha256'], sha256(body).hexdigest())
        self.assertEqual(receipt['failures'][0]['target'], 'https://example.test/second')
        gap, = tasks.company_upstream_gaps(company['id'])
        self.assertEqual(gap['target'], 'https://example.test/second')
        retry = await finish(await tasks.retry_failed(first['id']))
        self.assertEqual(retry['status'], 'completed')
        self.assertEqual(recovery, [{}, {'targets': ['https://example.test/second']}])
        version, = upstream.versions(company['id'])
        self.assertEqual((await upstream.original(company['id'], version['id']))['body'], body)

        scheduler = CompanyRefresh(None, upstream, product, enabled=True)
        scheduler.plans = lambda issuer: {'legal_entity': url} if issuer['id'] == company['id'] else {}
        healthy = True
        for revision in (1, 2):
            next_body = f'<html>revision {revision}</html>'.encode()
            await scheduler.enqueue('legal_entity', f'round-{revision}')
            scheduled = tasks.latest_source_refresh(company['id'], 'legal_entity')
            self.assertEqual((await finish(scheduled))['status'], 'completed')
            current, = [row for row in upstream.versions(company['id']) if row['current']]
            self.assertEqual(current['sha256'], sha256(next_body).hexdigest())
        self.assertEqual(len(upstream.versions(company['id'])), 3)
        self.assertEqual(upstream.reviews.list(company['id']), [])
        self.assertEqual((await upstream.original(company['id'], version['id']))['body'], body)
