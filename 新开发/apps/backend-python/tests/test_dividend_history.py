import asyncio
from copy import deepcopy
from hashlib import sha256
import json
import os
import unittest
from uuid import uuid4
from unittest.mock import AsyncMock

import httpx

from baoxian_api.dividend.aia import CATALOG_URL, COMPANY, RATES_URL
from baoxian_api.dividend.history import AiaDividendHistoryProcessor, read_dividend_original
from baoxian_api.dividend.history_store import MySQLDividendHistory
from baoxian_api.dividend.history_worker import _storage, dividend_worker, enqueue_dividend_history
from baoxian_api.official_catalog import CatalogReader
from baoxian_api.queue import BullMQTaskQueue
from test_aia_adapter import catalog_page
from test_dividend_aia import PRODUCT, SERIES, block, body
from test_dividend_product_matching import FixtureCatalog, product, row, terms, FILING_A


COMPANY_ID = 71
SECOND = '友邦样例B款年金保险（分红型）'
REMARK = f'“样例”系列产品包括{PRODUCT}，{SECOND}。'


class MemoryStore:
    def __init__(self):
        self.objects = {}

    async def put_if_absent(self, key, data, content_type):
        self.objects.setdefault(key, {'body': data, 'contentType': content_type})

    async def get(self, key):
        return self.objects[key]


class AiaDividendHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_partial_collection_preserves_the_same_response_with_attribution(self):
        catalog = body({'success': True, 'productList': [
            {'productName': SERIES}, {'productName': SECOND},
        ]})
        original = body([block([{'accountYear': '2025', 'bonusRate': '40%'}],
                               productName=SERIES, specialRemarks=[REMARK])])
        rejected = body({'error': 'upstream'})
        fetch = AsyncMock(side_effect=[catalog, original, rejected])
        official = row('A', PRODUCT)
        identity = await CatalogReader(FixtureCatalog([official])).walk()
        read_identity = AsyncMock(return_value=(
            [product(1, PRODUCT, filing=FILING_A), product(2, SECOND, company=87)],
            identity, terms(official, FILING_A),
        ))
        storage = MemoryStore()
        snapshots = []

        def publish(company_id, name, source, rows, association):
            snapshots.append(deepcopy(dict(companyId=company_id, name=name, source=source,
                                           rows=rows, association=association)))
            return {'id': len(snapshots), 'created': True}

        processor = AiaDividendHistoryProcessor(publish, storage, read_identity, fetch=fetch)
        receipt = await processor.process(COMPANY_ID)

        self.assertEqual([call.args for call in fetch.await_args_list], [
            (CATALOG_URL, {}), (RATES_URL, {'productName': SERIES}), (RATES_URL, {'productName': SECOND}),
        ])
        self.assertEqual(receipt['status'], 'partial')
        self.assertEqual(receipt['failures'][0]['productName'], SECOND)
        stored_catalog, disclosure = snapshots
        self.assertEqual(await read_dividend_original(storage, stored_catalog['source']), catalog)
        self.assertEqual(await read_dividend_original(storage, disclosure['source']), original)
        self.assertEqual(await read_dividend_original(storage, receipt['failures'][0]), rejected)
        self.assertEqual(disclosure['source']['sha256'], sha256(original).hexdigest())
        self.assertEqual(disclosure['source']['company'], COMPANY)
        self.assertEqual(disclosure['source']['catalogSnapshotId'], 1)
        self.assertEqual(disclosure['source']['catalogOptionLocator'], '/productList/0/productName')
        self.assertEqual(json.loads(original)[0]['yearAccountList'][0]['bonusRate'],
                         disclosure['rows'][0]['rates']['cash']['raw'])
        self.assertEqual(disclosure['rows'][0]['locator'], '/0/yearAccountList/0/bonusRate')
        association, = disclosure['association']
        self.assertEqual((association['status'], association['productIds']), ('partial', [1]))
        self.assertEqual(association['seriesRemark'], REMARK)
        self.assertEqual(association['members'][0]['reason'], 'catalog_filing_match')
        self.assertEqual(association['members'][1]['status'], 'unmatched')
        self.assertEqual(disclosure['rows'][0]['series_members'][0]['locator'], '/0/specialRemarks/0')

        storage.objects[disclosure['source']['storageKey']]['body'] = rejected
        with self.assertRaisesRegex(ValueError, 'dividend_source_hash_mismatch'):
            await read_dividend_original(storage, disclosure['source'])


@unittest.skipUnless(os.getenv('TEST_DIVIDEND_DATABASE_URL'), 'requires isolated dividend schema, Redis, and MinIO')
class DividendWorkerIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_queue_publishes_versions_and_retains_the_last_good_query(self):
        suffix = uuid4().hex[:12]
        env = {**os.environ, 'DATABASE_URL': os.environ['TEST_DIVIDEND_DATABASE_URL'],
               'REDIS_URL': os.environ['TEST_DIVIDEND_REDIS_URL'], 'DIVIDEND_QUEUE_NAME': f'xs04-{suffix}',
               'MINIO_BUCKET': f"{os.environ['TEST_DIVIDEND_BUCKET_PREFIX']}-{suffix}"}
        store = MySQLDividendHistory(env['DATABASE_URL'])
        storage = _storage(env)
        names = [f'友邦联验{suffix}{label}年金保险（分红型）' for label in ('甲', '乙')]
        series = f'友邦联验{suffix}系列'
        remark = f'系列产品包括{names[0]}、{names[1]}。'
        catalog = body({'success': True, 'productList': [{'productName': name} for name in [series, names[1]]]})

        def series_response(rate):
            return body([block([{'accountYear': '2025', 'bonusRate': rate}],
                               productName=series, specialRemarks=[remark]),
                         block([{'accountYear': '2025', 'bonusRate': '23%'}],
                               productName=series, distribution='增额红利')])

        first = series_response(' 40% ')
        revised = series_response('42%')
        second = body([block([{'accountYear': '2025', 'bonusRate2025': '114%', 'bonusRate2024': '不适用'}],
                             productName=names[1], displayType='2')])
        responses = {series: first, names[1]: second}
        received = []

        async def fetch(url, payload):
            received.append((url, dict(payload)))
            return catalog if url == CATALOG_URL else responses[payload['productName']]

        async def product_catalog(request):
            scope = json.loads(request.content)
            rows = [{'productName': name} for name in names] if scope['status'] == '在售' else []
            return httpx.Response(200, json=catalog_page(rows))

        with store._connect() as connection, connection.cursor() as cursor:
            cursor.execute('''INSERT INTO company (name, official_site_url) VALUES (%s, %s)
                ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)''', (COMPANY, 'https://www.aia.com.cn'))
            company_id = cursor.lastrowid

        def add_products():
            product_ids = []
            with store._connect() as connection, connection.cursor() as cursor:
                for name in names:
                    cursor.execute('''INSERT INTO product (company_id, name, normalized_name, sales_status,
                        status_fetched_at, source_url, category_code, category_name)
                        VALUES (%s,%s,%s,'on_sale',UTC_TIMESTAMP(),'https://example.test','test','联验')''',
                                   (company_id, name, name))
                    product_ids.append(cursor.lastrowid)
            return product_ids

        queue = BullMQTaskQueue(env['REDIS_URL'], env['DIVIDEND_QUEUE_NAME'])

        async def collect():
            job = await enqueue_dividend_history(queue, company_id)
            async with asyncio.timeout(30):
                while await job.getState() not in {'completed', 'failed'}:
                    await asyncio.sleep(.05)
            finished = await queue.queue.getJob(job.id)
            self.assertEqual(await finished.getState(), 'completed', finished.failedReason)
            return finished.returnvalue

        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(product_catalog)) as client:
                async with dividend_worker(env, client=client, fetch=fetch):
                    initial = await collect()
                    self.assertEqual(initial['status'], 'completed')
                    unresolved, = store.read(company_id, name=series)
                    self.assertEqual(unresolved['association'][0]['productIds'], [])
                    product_ids = add_products()
                    self.assertEqual(store.read(company_id, product_id=product_ids[0]), [])

                    associated = await collect()
                    self.assertEqual(associated['status'], 'completed')
                    self.assertEqual([item['id'] for item in store.read(company_id, product_id=product_ids[0])],
                                     [associated['snapshots'][0]['id']])
                    self.assertEqual([item['created'] for item in associated['snapshots']], [True, True])
                    linked, old = store.read(company_id, name=series, history=True)
                    self.assertEqual((linked['version'], old['version']), (2, 1))
                    self.assertEqual((linked['current'], old['current']), (True, False))
                    self.assertEqual(old['id'], unresolved['id'])
                    self.assertEqual(old['association'], unresolved['association'])
                    self.assertEqual(linked['association'][0]['productIds'], product_ids)
                    self.assertEqual(linked['source']['sha256'], old['source']['sha256'])
                    self.assertEqual(linked['source']['storageKey'], old['source']['storageKey'])
                    self.assertEqual(await read_dividend_original(storage, linked['source']), first)

                    repeat = await collect()
                    self.assertFalse(repeat['catalog']['created'])
                    self.assertEqual([item['created'] for item in repeat['snapshots']], [False, False])
                    self.assertEqual([item['id'] for item in repeat['snapshots']],
                                     [item['id'] for item in associated['snapshots']])
                    responses.update({series: revised, names[1]: body({'error': 'unavailable'})})
                    partial = await collect()
                    self.assertEqual(partial['status'], 'partial')
                    self.assertEqual(partial['failures'][0]['productName'], names[1])
                    latest, previous, old = store.read(company_id, name=series, history=True)
                    self.assertEqual((latest['version'], previous['version'], old['version']), (3, 2, 1))
                    self.assertEqual((latest['current'], previous['current']), (True, False))
                    self.assertEqual(latest['source']['url'], previous['source']['url'])
                    self.assertNotEqual(latest['source']['storageKey'], previous['source']['storageKey'])
                    self.assertEqual(await read_dividend_original(storage, latest['source']), revised)
                    self.assertEqual(await read_dividend_original(storage, previous['source']), first)
                    self.assertEqual(await read_dividend_original(storage, partial['failures'][0]), responses[names[1]])
                    matched, = store.read(company_id, product_id=product_ids[0])
                    kept, = store.read(company_id, name=names[1])
                    self.assertEqual(matched['id'], latest['id'])
                    self.assertEqual(matched['association'][0]['productIds'], product_ids)
                    self.assertEqual(len(matched['rows']), 1)
                    self.assertEqual(len(latest['rows']), 2)
                    self.assertEqual(latest['association'][1]['status'], 'ambiguous')
                    self.assertEqual(matched['rows'][0]['locator'], '/0/yearAccountList/0/bonusRate')
                    self.assertEqual(json.loads(revised)[0]['yearAccountList'][0]['bonusRate'],
                                     matched['rows'][0]['rates']['cash']['raw'])
                    self.assertEqual(kept['version'], 2)
                    self.assertEqual(await read_dividend_original(storage, kept['source']), second)
                    self.assertEqual([record['rates']['cash']['status'] for record in kept['rows']],
                                     ['published', 'not_applicable'])
                    responses[series] = first
                    await collect()
                    active, = store.read(company_id, name=series)
                    self.assertEqual(active['id'], previous['id'])
        finally:
            await queue.close()
        self.assertEqual(received, [(CATALOG_URL, {}), (RATES_URL, {'productName': series}),
                                    (RATES_URL, {'productName': names[1]})] * 5)
