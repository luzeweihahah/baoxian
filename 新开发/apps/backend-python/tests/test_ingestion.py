import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient

from test_company_api import test_database_url
from test_product_api import test_crawl_url
from baoxian_api.app import create_app
from baoxian_api.association_detail import inspect_association_detail
from baoxian_api.companies import MySQLCompanyService
from baoxian_api.ingestion import ProductIngestionService
from baoxian_api.products import MySQLProductService
from baoxian_api.review_reporter import InvalidReviewResolutionError, MySQLReviewReporter


class ProductIngestionTests(unittest.TestCase):
    def setUp(self):
        self.database_url = test_database_url()
        self.service = ProductIngestionService(self.database_url)
        self.conn = MySQLCompanyService(self.database_url)._connect()
        self.cursor = self.conn.cursor()
        self.company = 'python-ingestion-' + uuid4().hex
        self.category = {'code': 'PubNewProdTypeCode_00', 'name': '人寿保险'}

    def tearDown(self):
        self.cursor.execute('SELECT id FROM company WHERE name = %s', (self.company,))
        company = self.cursor.fetchone()
        if company:
            self.cursor.execute('DELETE FROM product_index_record WHERE company_id = %s', (company['id'],))
            self.cursor.execute('DELETE FROM product WHERE company_id = %s', (company['id'],))
            self.cursor.execute('DELETE FROM company WHERE id = %s', (company['id'],))
        self.cursor.close()
        self.conn.close()

    def record(self, name, record_id=None):
        result = {'companyName': self.company, 'productName': name, 'salesStatus': 'on_sale', 'salesStatusRaw': '在售', 'sourceUrl': 'https://example.test', 'fetchedAt': '2026-11-07T05:00:00.000Z'}
        if record_id is not None:
            result['sourceRecordId'] = self.company + '-' + record_id
        return result

    def test_identity_rules_preserve_distinct_ids_and_do_not_merge_ambiguous(self):
        first = self.service.upsert(self.record('原名', 'R1'), self.category)
        changed = self.service.upsert(self.record('同名产品', 'R1'), self.category)
        second = self.service.upsert(self.record('同名产品', 'R2'), self.category)
        ambiguous = self.service.upsert(self.record('同名产品'), self.category)
        self.assertEqual(first['status'], 'inserted')
        self.assertEqual(changed, {'status': 'updated', 'productId': first['productId']})
        self.assertEqual(second['status'], 'inserted')
        self.assertNotEqual(first['productId'], second['productId'])
        self.assertEqual(ambiguous['status'], 'ambiguous')
        self.assertEqual({row['id'] for row in ambiguous['candidates']}, {first['productId'], second['productId']})
        self.cursor.execute('SELECT id FROM product WHERE company_id = %s', (ambiguous['incoming']['companyId'],))
        self.assertEqual(len(self.cursor.fetchall()), 2)

    def test_company_name_whitespace_is_cleaned_without_folding_case(self):
        display_name = self.company[:6].upper() + ' ' + self.company[6:]
        record = self.record('规范化名称产品', 'R1')
        record['companyName'] = '  ' + self.company[:6].upper() + '   ' + self.company[6:] + '  '
        try:
            self.service.upsert(record, self.category)
            self.cursor.execute('SELECT name FROM company WHERE name=%s', (display_name,))
            self.assertEqual(self.cursor.fetchone()['name'], display_name)
        finally:
            self.cursor.execute('SELECT id FROM company WHERE name=%s', (display_name,))
            company = self.cursor.fetchone()
            if company:
                self.cursor.execute('DELETE FROM product_index_record WHERE company_id=%s', (company['id'],))
                self.cursor.execute('DELETE FROM product WHERE company_id=%s', (company['id'],))
                self.cursor.execute('DELETE FROM company WHERE id=%s', (company['id'],))

    def test_missing_id_with_same_name_does_not_update_identified_product(self):
        known = self.record('测试（A）', 'R1')
        created = self.service.upsert(known, self.category)
        missing = self.record('测试(A)')
        missing.update(salesStatus='off_sale', salesStatusRaw='停售')
        outcome = self.service.upsert(missing, self.category)
        self.assertEqual(outcome['status'], 'ambiguous')
        self.assertEqual([row['id'] for row in outcome['candidates']], [created['productId']])
        product = MySQLProductService(self.database_url, test_crawl_url()).get(created['productId'])
        self.assertEqual((product['name'], product['salesStatus']), ('测试（A）', 'on_sale'))
        self.assertEqual([row['associationRecordId'] for row in product['associationRecords']], [known['sourceRecordId']])

    def test_new_identifier_gets_own_product_even_with_unidentified_same_name(self):
        fallback = self.record('同名')
        old = self.service.upsert(fallback, self.category)
        created = self.service.upsert(self.record('同名', 'R1'), self.category)
        self.assertEqual(created['status'], 'inserted')
        self.assertNotEqual(old['productId'], created['productId'])
        self.assertEqual(self.service.upsert(fallback, self.category), {
            'status': 'updated', 'productId': old['productId'],
        })

    def test_updated_source_reports_differences_without_losing_confirmed_values(self):
        class Reporter:
            def __init__(self): self.diffs = []; self.source_diffs = []
            def record_correction_diff(self, *args): self.diffs.append(args)
            def record_source_value_change(self, *args): self.source_diffs.append(args)
        reporter = Reporter()
        service = ProductIngestionService(self.database_url, reporter)
        initial = self.record('原名', 'R1')
        initial['saleDateRaw'] = '2026-01-02'
        item = service.upsert(initial, self.category)
        self.cursor.execute("UPDATE product SET confirmed_name = '确认名', confirmed_sales_status = 'off_sale' WHERE id = %s", (item['productId'],))
        changed = self.record('新名', 'R1')
        changed['salesStatusRaw'] = '停用'
        changed['salesStatus'] = 'disabled'
        service.upsert(changed, self.category, 123)
        self.cursor.execute('SELECT confirmed_name, confirmed_sales_status, sale_date_raw, previous_sales_status_raw FROM product WHERE id = %s', (item['productId'],))
        self.assertEqual(self.cursor.fetchone(), {'confirmed_name': '确认名', 'confirmed_sales_status': 'off_sale', 'sale_date_raw': '2026-01-02', 'previous_sales_status_raw': '在售'})
        self.assertEqual(set(reporter.diffs), {
            (123, item['productId'], 'name', '确认名', '新名'),
            (123, item['productId'], 'salesStatus', 'off_sale', 'disabled'),
        })
        self.assertEqual(reporter.source_diffs, [(123, item['productId'], '在售', '停用')])

    def test_same_name_stopped_records_read_back_independent_products(self):
        products = MySQLProductService(self.database_url, test_crawl_url())
        results = []
        for ident, status, raw, date in (
            ('S1', 'disabled', '停用', '2020-01-01'),
            ('S2', 'off_sale', '停售', '2022-01-01'),
            ('A1', 'on_sale', '在售', '2025-01-01'),
        ):
            record = self.record('同名保障产品', ident)
            record.update(salesStatus=status, salesStatusRaw=raw, saleDateRaw=date)
            result = self.service.upsert(record, self.category)
            self.assertEqual(result['status'], 'inserted')
            self.assertIsInstance(result['productId'], int)
            self.assertEqual(self.service.upsert(record, self.category), {
                'status': 'updated', 'productId': result['productId'],
            })
            results.append((result['productId'], record['sourceRecordId'], status, raw, date))

        self.assertEqual(len({row[0] for row in results}), 3)
        for product_id, ident, status, raw, date in results:
            product = products.get(product_id)
            self.assertEqual((product['salesStatus'], product['salesStatusRaw'], product['sameNameCount']),
                             (status, raw, 3))
            row, = product['associationRecords']
            self.assertEqual((row['associationRecordId'], row['salesStatus'], row['saleDateRaw']),
                             (ident, status, date))

    def test_status_change_updates_only_matching_product_and_keeps_its_id(self):
        products = MySQLProductService(self.database_url, test_crawl_url())
        first = self.record('状态变更产品', 'A1')
        second = self.record('状态变更产品', 'S1')
        second.update(salesStatus='disabled', salesStatusRaw='停用')
        first_id = self.service.upsert(first, self.category)['productId']
        second_id = self.service.upsert(second, self.category)['productId']
        first.update(salesStatus='off_sale', salesStatusRaw='停售', sourceUrl='https://example.test/new')
        self.assertEqual(self.service.upsert(first, self.category), {'status': 'updated', 'productId': first_id})
        product = products.get(first_id)
        self.assertEqual((product['salesStatus'], product['previousSalesStatusRaw']), ('off_sale', '在售'))
        self.assertEqual(product['associationRecords'][0]['sourceUrl'], 'https://example.test/new')
        self.assertEqual(products.get(second_id)['salesStatus'], 'disabled')
        self.assertEqual([row['id'] for row in products.list(company_id=product['companyId'], status='off_sale')], [first_id])
        self.assertEqual([row['id'] for row in products.list(company_id=product['companyId'], status='disabled')], [second_id])

    def test_detail_evidence_round_trips_and_survives_index_retry_and_failed_attempt(self):
        products = MySQLProductService(self.database_url, test_crawl_url())
        record = self.record('详情产品', 'R1')
        product_id = self.service.upsert(record, self.category)['productId']
        self.assertIsNone(products.get(product_id)['associationRecords'][0]['detailEvidence'])
        evidence = {
            'latestAttempt': {'status': 'ok', 'sourceUrl': 'https://example.test/detail/R1', 'fetchedAt': '2026-11-07T06:00:00Z'},
            'filing': {'raw': '某某人寿〔2026〕123号', 'normalized': '某某人寿[2026]123号'},
            'disclosures': {'clause': {'status': 'disclosed', 'raw': '附件 A'}},
        }
        saved = self.service.upsert(record, self.category, detail_evidence=evidence)
        self.assertEqual(saved['productId'], product_id)
        self.service.upsert(record, self.category)
        self.assertEqual(products.get(product_id)['associationRecords'][0]['detailEvidence'], evidence)

        failure = {'status': 'failed', 'sourceUrl': 'https://example.test/detail/R1', 'fetchedAt': '2026-11-08T06:00:00Z'}
        self.service.upsert(record, self.category, detail_evidence={'latestAttempt': failure})
        with TestClient(create_app(internal_api_token='token', product_service=products)) as client:
            response = client.get(f'/api/products/{product_id}', headers={'Authorization': 'Bearer token'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['associationRecords'][0]['detailEvidence'],
                         {**evidence, 'latestAttempt': failure})

    def test_concurrent_first_ingestion_and_retry_share_a_product_id(self):
        record = self.record('并发索引', 'R1')
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.service.upsert(record, self.category), range(4)))
        self.assertEqual(len({row['productId'] for row in results}), 1)
        self.assertEqual(sum(row['status'] == 'inserted' for row in results), 1)

    def detail_attempt(self, termsno, *company_names, filing='甲公司[2026]终身寿险100号', clause='terms-a.pdf'):
        payload = {
            'termsno': termsno,
            'prodVo': {'base': [
                *({'name': '公司名称：', 'value': name} for name in company_names),
                {'name': '产品条款文字编码：', 'value': filing},
            ]},
            'termsVo': {'termsfiletype': '03', 'termsfilename': clause, 'file': []},
        }
        snapshot = inspect_association_detail(
            termsno, payload, source_url='https://example.test/detail', fetched_at='2026-11-07T06:00:00Z',
        )
        return {'termsno': termsno, 'latestAttempt': {
            **snapshot['detail'], 'company': snapshot['company'], 'filing': snapshot['filing'],
            'disclosures': snapshot['disclosures'],
        }}

    def test_first_detail_company_conflict_is_effective_and_missing_is_distinct(self):
        products = MySQLProductService(self.database_url, test_crawl_url())
        missing = self.record('公司字段缺失', 'missing')
        missing_id = self.service.upsert(
            missing, self.category, detail_evidence=self.detail_attempt(missing['sourceRecordId']),
        )['productId']
        detail = products.get(missing_id)['associationRecords'][0]['detailEvidence']
        self.assertEqual(detail['company']['status'], 'missing')
        self.assertEqual(detail['filing']['status'], 'structured_only')

        record = self.record('公司字段冲突', 'conflict')
        other = self.company + '-other'
        evidence = self.detail_attempt(record['sourceRecordId'], self.company, other)
        product_id = self.service.upsert(record, self.category, detail_evidence=evidence)['productId']
        product = products.get(product_id)
        detail = product['associationRecords'][0]['detailEvidence']
        company = detail['company']
        self.assertEqual(company['status'], 'conflict')
        self.assertIsNone(company['raw'])
        self.assertEqual([item['raw'] for item in company['evidence']], [self.company, other])
        self.assertNotIn('filing', detail)
        self.assertEqual(detail['latestAttempt']['filing']['status'], 'structured_only')
        catalog = {item['id']: item for item in products.list_catalog_products(product['companyId'])}
        self.assertEqual(catalog[product_id]['filingEvidence'][0]['filing']['status'], 'company_conflict')

    def test_detail_company_conflict_stays_effective_until_owner_is_confirmed(self):
        products = MySQLProductService(self.database_url, test_crawl_url())
        record = self.record('复核公司产品', 'R1')
        termsno = record['sourceRecordId']
        prior = self.detail_attempt(termsno, self.company)
        product_id = self.service.upsert(record, self.category, detail_evidence=prior)['productId']
        product = products.get(product_id)
        previous = product['associationRecords'][0]['detailEvidence']

        other = self.company + '-other'
        conflict = self.detail_attempt(
            termsno, self.company, other, filing='乙公司[2026]终身寿险200号', clause='terms-b.pdf',
        )
        self.service.upsert(record, self.category, detail_evidence=conflict)
        conflicted = products.get(product_id)['associationRecords'][0]['detailEvidence']
        self.assertEqual(conflicted['company']['status'], 'conflict')
        self.assertEqual(conflicted['company']['raw'], self.company)
        self.assertEqual(conflicted['company']['confirmed'], previous['company'])
        self.assertEqual(conflicted['filing'], previous['filing'])
        self.assertEqual(conflicted['disclosures'], previous['disclosures'])

        failed = {'termsno': termsno, 'latestAttempt': {'status': 'failed', 'reason': 'timeout'}}
        for patch in (failed, self.detail_attempt(termsno)):
            self.service.update_association_detail(termsno, patch)
            detail = products.get(product_id)['associationRecords'][0]['detailEvidence']
            self.assertEqual(detail['latestAttempt'], patch['latestAttempt'])
            self.assertEqual(detail['company'], conflicted['company'])
        # A manual refresh naming only the other entity still contradicts the indexed owner.
        self.service.update_association_detail(termsno, self.detail_attempt(termsno, other))
        detail = products.get(product_id)['associationRecords'][0]['detailEvidence']
        self.assertEqual(detail['company']['status'], 'conflict')
        self.assertEqual(detail['company']['confirmed'], previous['company'])
        self.assertEqual(detail['filing'], previous['filing'])
        with self.assertRaisesRegex(ValueError, '详情编号与协会索引不一致'):
            self.service.update_association_detail(termsno, self.detail_attempt('other-record', self.company))
        self.assertEqual(products.get(product_id)['associationRecords'][0]['detailEvidence'], detail)

        resolved = self.detail_attempt(termsno, self.company, f' {self.company} ', clause='terms-a-v2.pdf')
        self.service.update_association_detail(termsno, resolved)
        product = products.get(product_id)
        detail = product['associationRecords'][0]['detailEvidence']
        self.assertEqual(detail['company']['status'], 'confirmed')
        self.assertEqual(detail['company']['raw'], self.company)
        self.assertEqual(detail['disclosures']['clause']['attachments'][0]['attachment_id'], 'terms-a-v2.pdf')
        catalog, = products.list_catalog_products(product['companyId'])
        self.assertEqual(catalog['filingEvidence'][0]['filing']['status'], 'structured_only')

    def test_same_termsno_company_change_only_enters_identity_review(self):
        products = MySQLProductService(self.database_url, test_crawl_url())
        reporter = MySQLReviewReporter(test_crawl_url(), self.database_url)
        record = self.record('公司更名产品', 'R1')
        termsno = record['sourceRecordId']
        product_id = self.service.upsert(
            record, self.category, detail_evidence=self.detail_attempt(termsno, self.company),
        )['productId']
        corrected_company = self.company + '-corrected'
        self.service.update_association_detail(termsno, self.detail_attempt(termsno, corrected_company))
        self.cursor.execute(
            'INSERT INTO document (sha256,filename,mime_type,size,storage_key,product_id,type) VALUES (%s,%s,%s,%s,%s,%s,%s)',
            (uuid4().hex, 'terms-a.pdf', 'application/pdf', 10, 'terms-a', product_id, 'clause'),
        )
        document_id = self.cursor.lastrowid
        task_id = int(uuid4().int % 1000000000000) + 1000000000000
        with reporter._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                'INSERT INTO document_snapshot (document_id, product_ids, source_url, download_url, snapshot_key, fetched_at) '
                'VALUES (%s,%s,%s,%s,%s,UTC_TIMESTAMP())',
                (document_id, json.dumps([product_id]), 'https://a.example.test/terms',
                 'https://a.example.test/terms.pdf', 'terms-a-snapshot'),
            )
            snapshot_id = cursor.lastrowid
            try:
                cursor.execute('SELECT * FROM document_snapshot WHERE id=%s', (snapshot_id,))
                original_snapshot = cursor.fetchone()
                self.cursor.execute('SELECT * FROM document WHERE id=%s', (document_id,))
                original_document = self.cursor.fetchone()
                original = products.get(product_id)
                original_catalog = products.list_catalog_products(original['companyId'])
                self.assertEqual(original['sources'][0]['id'], snapshot_id)
                self.assertEqual([row['id'] for row in original_catalog], [product_id])
                self.assertEqual(original_catalog[0]['filingEvidence'][0]['filing']['status'], 'company_conflict')
                changed = self.service.upsert(
                    {**record, 'companyName': corrected_company, 'sourceUrl': 'https://b.example.test/list'},
                    self.category, detail_evidence=self.detail_attempt(termsno, corrected_company, clause='terms-b.pdf'),
                )
                self.assertEqual(changed['status'], 'ambiguous')
                self.assertEqual(changed['incoming']['sourceRecordId'], termsno)
                self.assertEqual([candidate['id'] for candidate in changed['candidates']], [product_id])
                self.cursor.execute('SELECT id FROM company WHERE name=%s', (corrected_company,))
                self.assertIsNone(self.cursor.fetchone())
                self.assertIsNone(changed['incoming']['companyId'])
                item = reporter.record_product_identity(task_id, changed['incoming'], changed['candidates'])

                app = create_app(internal_api_token='token', review_service=reporter)
                headers = {'Authorization': 'Bearer token'}
                url = f"/api/review-items/{item['id']}/resolve"
                with TestClient(app) as client:
                    for resolution in ({'action': 'merge', 'productId': product_id},
                                       {'action': 'new'}, {'action': 'ignore'},
                                       {'action': 'keep', 'productId': product_id + 1}):
                        rejected = client.post(url, headers=headers, json=resolution)
                        self.assertEqual((rejected.status_code, rejected.json()['code']), (400, 'invalid_resolution'))

                    kept = client.post(url, headers=headers, json={'action': 'keep'})
                    self.assertEqual(kept.status_code, 200, kept.text)
                    self.assertEqual(kept.json()['product']['id'], product_id)
                    resolved = kept.json()['item']
                    self.assertEqual(resolved['status'], 'resolved')
                    self.assertEqual(resolved['resolution'], 'keep')
                    self.assertEqual(resolved['resolvedProductId'], product_id)
                    self.assertEqual(resolved['resolvedBy'], 'internal-token')
                    self.assertTrue(resolved['resolvedAt'])
                    self.assertEqual(resolved['payload'], item['payload'])

                    repeated = client.post(url, headers=headers, json={'action': 'keep'})
                    self.assertEqual((repeated.status_code, repeated.json()['code']), (409, 'review_resolved'))
                    for status, expected in (('pending', []), ('resolved', [resolved])):
                        rows = client.get('/api/review-items', headers=headers, params={'status': status}).json()['items']
                        self.assertEqual([row for row in rows if row['id'] == item['id']], expected)

                self.cursor.execute('INSERT INTO company (name) VALUES (%s)', (corrected_company,))
                other_id = self.cursor.lastrowid
                replay = self.service.upsert({**record, 'companyName': corrected_company}, self.category)
                self.assertEqual(replay['status'], 'ambiguous')
                self.assertEqual(replay['incoming']['companyId'], other_id)
                self.assertEqual(replay['incoming']['identityConflict'], 'company_conflict')
                self.assertEqual(replay['candidates'], item['payload']['candidates'])
                reopened = reporter.record_product_identity(task_id, replay['incoming'], replay['candidates'])
                self.assertNotEqual(reopened['id'], item['id'])
                self.assertEqual(reopened['status'], 'pending')
                self.assertEqual(products.get(product_id), original)
                self.assertEqual(products.list_catalog_products(original['companyId']), original_catalog)
                self.assertEqual(products.list_catalog_products(other_id), [])
                cursor.execute('SELECT * FROM document_snapshot WHERE id=%s', (snapshot_id,))
                self.assertEqual(cursor.fetchone(), original_snapshot)
                self.cursor.execute('SELECT * FROM document WHERE id=%s', (document_id,))
                self.assertEqual(self.cursor.fetchone(), original_document)
            finally:
                cursor.execute('DELETE FROM review_item WHERE task_id=%s', (task_id,))
                cursor.execute('DELETE FROM document_snapshot WHERE id=%s', (snapshot_id,))
                self.cursor.execute('DELETE FROM document WHERE id=%s', (document_id,))
                self.cursor.execute('SELECT id FROM company WHERE name=%s', (corrected_company,))
                if company := self.cursor.fetchone():
                    self.cursor.execute('DELETE FROM product_index_record WHERE product_id=%s', (product_id,))
                    self.cursor.execute('DELETE FROM product WHERE id=%s', (product_id,))
                    self.cursor.execute('DELETE FROM company WHERE id=%s', (company['id'],))

    def test_manual_missing_id_merge_cannot_replace_a_termsno(self):
        reporter = MySQLReviewReporter(test_crawl_url(), self.database_url)
        record = self.record('待确认产品', 'R1')
        product_id = self.service.upsert(record, self.category)['productId']
        outcome = self.service.upsert(self.record('待确认产品'), self.category)
        task_id = int(uuid4().int % 1000000000000) + 1000000000000
        item = reporter.record_product_identity(task_id, outcome['incoming'], outcome['candidates'])
        try:
            with self.assertRaises(InvalidReviewResolutionError):
                reporter.resolve(item['id'], {'action': 'keep'})
            with self.assertRaises(InvalidReviewResolutionError):
                reporter.resolve(item['id'], {'action': 'merge', 'productId': product_id})
            product = MySQLProductService(self.database_url, test_crawl_url()).get(product_id)
            self.assertEqual([row['associationRecordId'] for row in product['associationRecords']], [record['sourceRecordId']])
        finally:
            with reporter._connect() as connection, connection.cursor() as cursor:
                cursor.execute('DELETE FROM review_item WHERE task_id=%s', (task_id,))
