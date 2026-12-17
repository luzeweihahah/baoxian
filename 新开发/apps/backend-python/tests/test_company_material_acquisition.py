import asyncio
from hashlib import sha256
import os
import unittest
from uuid import uuid4

import httpx

from baoxian_api.companies import MySQLCompanyService
from baoxian_api.documents import DocumentOriginalIntegrityError, DocumentService, DocumentSourceNotFoundError
from baoxian_api.products import MySQLProductService
from baoxian_api.queue import BullMQTaskQueue
from baoxian_api.settings import MySQLSettingsService
from baoxian_api.storage import MinioStorage
from baoxian_api.tasks import MySQLTaskService, TaskSubmissionConflictError
from baoxian_api.worker_runtime import create_runtime


class CompanyMaterialAcquisitionTests(unittest.IsolatedAsyncioTestCase):
    async def test_scoped_submission_partial_retry_and_original_revisions(self):
        from baoxian_api.company_material_acquisition import CompanyMaterialAcquisition

        required = ('TEST_DATABASE_URL', 'TEST_CRAWL_DATABASE_URL', 'TEST_REDIS_URL', 'MINIO_PORT')
        if any(not os.environ.get(name) for name in required):
            self.skipTest('requires explicitly configured isolated MySQL, Redis and MinIO')
        product_url, crawl_url, redis_url, minio_port = (os.environ[name] for name in required)
        marker = uuid4().hex
        companies = MySQLCompanyService(product_url)
        products = MySQLProductService(product_url, crawl_url)
        company = companies.create({'name': marker, 'officialSiteUrl': 'https://example.test'})
        self.addCleanup(self._remove_test_records, companies, MySQLCompanyService(crawl_url), company['id'])
        names = [f'{marker} {label}' for label in ('A', 'B')]
        product_ids = []
        with companies._connect() as conn, conn.cursor() as cursor:
            for name in names:
                cursor.execute(
                    "INSERT INTO product (company_id,name,normalized_name,sales_status,status_fetched_at,"
                    "source_url,category_code,category_name) VALUES (%s,%s,%s,'on_sale',UTC_TIMESTAMP(),"
                    "'https://example.test','test','测试')", (company['id'], name, name),
                )
                product_ids.append(cursor.lastrowid)

        queue_name = f'up04-{marker}'
        queue = BullMQTaskQueue(redis_url, queue_name)
        self.addAsyncCleanup(queue.close)
        self.addAsyncCleanup(queue.queue.obliterate, {'force': True})
        tasks = MySQLTaskService(crawl_url, MySQLSettingsService(crawl_url), queue, product_url)
        storage = MinioStorage('127.0.0.1', int(minio_port), False,
                               os.environ['MINIO_ACCESS_KEY'], os.environ['MINIO_SECRET_KEY'], queue_name)
        self.addCleanup(self._remove_test_bucket, storage)
        documents = DocumentService(product_url, crawl_url, storage)
        acquisition = CompanyMaterialAcquisition(companies, products, tasks, documents)
        downloads = []
        original = f'%PDF-{marker}-A'.encode()
        revised = original + b'-revision'
        bodies = {'a': original, 'b': None}

        def respond(request):
            self.assertEqual(request.url.host, 'example.test')
            if request.url.path == '/':
                return httpx.Response(200, text='<a href="/catalog">产品基本信息</a>')
            self.assertEqual(request.url.path, '/catalog')
            rows = ''.join(f'<tr><td>{name}</td><td><a href="/{key}.pdf">条款</a>'
                           f'<a href="/{key}-rate.pdf">费率表</a></td></tr>'
                           for key, name in zip(('a', 'b'), names))
            return httpx.Response(200, text=f'<table>{rows}</table>')

        async def download(url, **kwargs):
            key = url.rsplit('/', 1)[1].removesuffix('.pdf')
            downloads.append(key)
            body = bodies[key]
            if body is None:
                return {'ok': False, 'reason': 'http', 'message': 'HTTP 503'}
            return {'ok': True, 'body': body, 'contentType': 'application/pdf', 'finalUrl': url}

        async def wait(task_id):
            async with asyncio.timeout(20):
                while await queue.get_job_state(f'crawl-{task_id}') not in ('completed', 'failed'):
                    await asyncio.sleep(.05)
            return await acquisition.read(task_id)

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            runtime = await create_runtime(
                {'DATABASE_URL': product_url, 'CRAWL_DATABASE_URL': crawl_url, 'REDIS_URL': redis_url,
                 'CRAWL_QUEUE_NAME': queue_name, 'ASSOCIATION_SOURCE': 'fixture'},
                client=client, storage=storage, download=download, enable_refresh=False, enable_recovery=False,
            )
            try:
                receipt, replay = await asyncio.gather(*(
                    acquisition.submit(company['id'], product_ids=ids, categories=['clause'], request_id=marker)
                    for ids in (product_ids, list(reversed(product_ids)))
                ))
                self.assertEqual(receipt['taskId'], replay['taskId'])
                with self.assertRaises(TaskSubmissionConflictError):
                    await acquisition.submit(company['id'], product_ids=product_ids,
                                             categories=['rate_table'], request_id=marker)
                first = await wait(receipt['taskId'])
                self.assertEqual(first['status'], 'partial_failed')
                self.assertEqual(first['scope']['acquisition'], {
                    'source': 'official_documents', 'categories': ['clause'],
                })
                catalog, = first['scope']['catalogCoverage']
                self.assertEqual((catalog['unit'], catalog['observedCount'], catalog['declaredTotal']),
                                 ('directory_row', 0, None))
                from baoxian_api.company_materials import CompanyMaterials, CompanyMaterialsQuery
                from baoxian_api.company_upstream import CompanyUpstream

                materials = CompanyMaterials(companies, products, documents, tasks, None,
                                             upstream=CompanyUpstream(product_url, tasks, storage))
                result = await materials.read(company['id'], CompanyMaterialsQuery(categories=['product_catalog']))
                captured, = [scope for scope in result['coverage']['scopes'] if scope['source'] == 'official_catalog']
                self.assertEqual(captured['evidence']['task_id'], first['taskId'])
                self.assertIsNone(captured['declared_total'])
                self.assertEqual(set(downloads), {'a', 'b'})
                self.assertEqual(downloads.count('a'), 1)
                failed_attempts = downloads.count('b')
                source, = first['sources']
                self.assertEqual(source['productId'], product_ids[0])
                self.assertEqual(source['sha256'], sha256(original).hexdigest())
                self.assertEqual(source['sourceUrl'], 'https://example.test/catalog')
                self.assertEqual((await acquisition.read_original(first['taskId'], source['sourceId']))['body'],
                                 original)
                self.assertEqual(first['failures'][0]['downloadUrl'], 'https://example.test/b.pdf')
                replay = await acquisition.submit(company['id'], product_ids=product_ids,
                                                  categories=['clause'], request_id=marker)
                self.assertEqual(replay, first)

                bodies['b'] = f'%PDF-{marker}-B'.encode()
                child, duplicate = await asyncio.gather(*(acquisition.retry_failed(first['taskId']) for _ in range(2)))
                self.assertEqual(child['taskId'], duplicate['taskId'])
                retried = await wait(child['taskId'])
                self.assertEqual((retried['parentTaskId'], retried['status']), (first['taskId'], 'completed'))
                self.assertEqual(downloads.count('a'), 1)
                self.assertEqual(downloads.count('b'), failed_attempts + 1)
                self.assertEqual((await acquisition.read(first['taskId']))['status'], 'partial_failed')
                with self.assertRaises(DocumentSourceNotFoundError):
                    await acquisition.read_original(child['taskId'], source['sourceId'])

                bodies['a'] = revised
                next_run = await acquisition.submit(company['id'], product_ids=product_ids[:1],
                                                    categories=['clause'], request_id=marker + '-refresh')
                latest = await wait(next_run['taskId'])
                current, = latest['sources']
                self.assertEqual(current['linkStatus'], 'current')
                historical, = (await acquisition.read(first['taskId']))['sources']
                self.assertEqual(historical['linkStatus'], 'historical')
                self.assertEqual((await acquisition.read_original(first['taskId'], source['sourceId']))['body'],
                                 original)
                self.assertEqual((await acquisition.read_original(next_run['taskId'], current['sourceId']))['body'],
                                 revised)
                await storage.put(current['storageKey'], b'corrupted', 'application/pdf')
                with self.assertRaises(DocumentOriginalIntegrityError):
                    await acquisition.read_original(next_run['taskId'], current['sourceId'])
            finally:
                await runtime.close()

    @staticmethod
    def _remove_test_records(product_db, crawl_db, company_id):
        with crawl_db._connect() as conn, conn.cursor() as cursor:
            cursor.execute("SELECT id FROM crawl_task WHERE scope->'$.company.id'=%s", (company_id,))
            task_ids = tuple(row['id'] for row in cursor.fetchall())
            if task_ids:
                for table in ('document_failure', 'document_snapshot', 'product_document_status',
                              'review_item', 'crawl_task'):
                    column = 'id' if table == 'crawl_task' else 'task_id'
                    cursor.execute(f'DELETE FROM {table} WHERE {column} IN %s', (task_ids,))
        with product_db._connect() as conn, conn.cursor() as cursor:
            cursor.execute('DELETE d FROM document d JOIN product p ON p.id=d.product_id WHERE p.company_id=%s',
                           (company_id,))
            cursor.execute('DELETE FROM product WHERE company_id=%s', (company_id,))
            cursor.execute('DELETE FROM company WHERE id=%s', (company_id,))

    @staticmethod
    def _remove_test_bucket(storage):
        client, bucket = storage.client, storage.bucket
        if client.bucket_exists(bucket):
            for obj in client.list_objects(bucket, recursive=True):
                client.remove_object(bucket, obj.object_name)
            client.remove_bucket(bucket)
