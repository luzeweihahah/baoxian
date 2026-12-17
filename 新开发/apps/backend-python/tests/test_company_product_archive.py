import unittest
from hashlib import sha256
import json
from uuid import uuid4

from baoxian_api.companies import MySQLCompanyService
from baoxian_api.document_ingestion import DocumentIngestionService
from baoxian_api.documents import DocumentNotFoundError, DocumentOriginalIntegrityError, DocumentService
from baoxian_api.ingestion import ProductIngestionService
from baoxian_api.products import MySQLProductService
from test_company_api import test_database_url
from test_document_ingestion import MemoryStorage
from test_product_api import test_crawl_url


class CompanyProductArchiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        product_url, crawl_url = test_database_url(), test_crawl_url()
        self.name = f'产品档案 {uuid4().hex}'
        self.companies = MySQLCompanyService(product_url)
        self.crawl = MySQLCompanyService(crawl_url)
        self.products = MySQLProductService(product_url, crawl_url)
        self.company = self.companies.create({'name': self.name, 'officialSiteUrl': 'https://example.test'})
        self.company_id = self.company['id']
        self.ingestion = ProductIngestionService(product_url)
        self.storage = MemoryStorage()
        self.documents = DocumentService(product_url, crawl_url, self.storage)
        self.document_ingestion = DocumentIngestionService(product_url, crawl_url, self.storage, None)
        self.product_ids = []
        self.task_ids = []
        self.addCleanup(self.remove_records)

    def add_product(self, key, status, filing=None, *, evidence=None):
        source_url = f'https://association.test/detail/{self.name[-32:]}-{key}'
        result = self.ingestion.upsert({
            'companyName': self.name, 'productName': '安心年金（分红型）',
            'salesStatus': status, 'sourceRecordId': f'{self.name[-32:]}-{key}',
            'fetchedAt': '2026-12-01T00:00:00Z', 'sourceUrl': source_url, 'filingNumber': filing,
        }, {'code': 'test', 'name': '年金'}, detail_evidence=evidence)
        self.product_ids.append(result['productId'])
        return result['productId'], source_url

    def remove_records(self):
        with self.crawl._connect() as connection, connection.cursor() as cursor:
            pending = []
            if self.task_ids:
                cursor.execute('SELECT DISTINCT document_id FROM document_snapshot WHERE task_id IN %s',
                               (tuple(self.task_ids),))
                pending = [item['document_id'] for item in cursor.fetchall()]
                cursor.execute('DELETE FROM document_snapshot WHERE task_id IN %s', (tuple(self.task_ids),))
                cursor.execute('DELETE FROM crawl_task WHERE id IN %s', (tuple(self.task_ids),))
            if self.product_ids:
                cursor.execute('DELETE FROM document_snapshot WHERE JSON_OVERLAPS(product_ids, %s)',
                               (json.dumps(self.product_ids),))
                cursor.execute('DELETE FROM product_document_status WHERE product_id IN %s',
                               (tuple(self.product_ids),))
        with self.companies._connect() as connection, connection.cursor() as cursor:
            if pending:
                cursor.execute('DELETE FROM document WHERE product_id IS NULL AND id IN %s', (tuple(pending),))
            if self.product_ids:
                cursor.execute('DELETE FROM document WHERE product_id IN %s', (tuple(self.product_ids),))
            cursor.execute('DELETE FROM product_index_record WHERE company_id=%s', (self.company_id,))
            cursor.execute('DELETE FROM product WHERE company_id=%s', (self.company_id,))
            cursor.execute('DELETE FROM company WHERE id=%s', (self.company_id,))

    def archive(self):
        from baoxian_api.company_product_archive import CompanyProductArchive

        return CompanyProductArchive(self.companies, self.products, self.documents)

    async def test_same_name_keeps_filing_versions_sales_status_and_missing_evidence_separate(self):
        current, current_url = self.add_product('current', 'on_sale', '示例人寿〔2026〕年金保险1号')
        retired, retired_url = self.add_product('retired', 'off_sale', '示例人寿〔2023〕年金保险2号')
        confirmed = await self.archive().read(self.company_id)
        self.assertEqual([item['identity_status'] for item in confirmed['series'][0]['versions']],
                         ['confirmed', 'confirmed'])
        unresolved, unresolved_url = self.add_product('unknown', 'unknown')

        result = await self.archive().read(self.company_id)
        self.assertEqual(result['company']['id'], self.company_id)
        series, = result['series']
        self.assertEqual(series['name'], '安心年金（分红型）')
        versions = {version['product_id']: version for version in series['versions']}
        self.assertEqual(
            {key: (item['filing_number'], item['sales_status'], item['identity_status'])
             for key, item in versions.items()},
            {current: ('示例人寿[2026]年金保险1号', 'on_sale', 'pending_identity'),
             retired: ('示例人寿[2023]年金保险2号', 'off_sale', 'pending_identity'),
             unresolved: (None, 'unknown', 'pending_identity')},
        )
        self.assertEqual([versions[key]['association_records'][0]['sourceUrl']
                          for key in (current, retired, unresolved)], [current_url, retired_url, unresolved_url])
        self.assertEqual({version['identity_reason'] for version in versions.values()}, {'same_name_unresolved'})
        self.assertEqual({item['type']: item['status'] for item in versions[current]['attachments']}, {
            'clause': 'not_acquired', 'rate_table': 'not_acquired', 'cash_value_table': 'not_acquired',
            'prospectus': 'not_acquired',
        })

    async def save_clause(self, product_id, source_url, download_url, body, *, snapshot_kind='webpage',
                          source_ref=None):
        return await self.document_ingestion.ingest_candidate(
            self.company_id, {
                'productIds': [product_id], 'type': 'clause', 'title': '保险条款',
                'sourcePageUrl': source_url, 'downloadUrl': download_url, 'snapshotHtml': '<html>条款</html>',
                'snapshotKind': snapshot_kind, 'sourceRef': source_ref,
            }, product_id=product_id,
            downloaded={'ok': True, 'body': body, 'contentType': 'application/pdf', 'finalUrl': download_url},
        )

    async def test_same_original_reuses_bytes_and_retains_all_source_references_on_reimport(self):
        product_id, association_url = self.add_product('current', 'on_sale', '示例人寿〔2026〕年金保险1号')
        another_product_id, _ = self.add_product('retired', 'off_sale', '示例人寿〔2023〕年金保险2号')
        body = b'%PDF-shared-clause'
        first = await self.save_clause(product_id, association_url, 'https://association.test/clause.pdf', body,
                                       snapshot_kind='association')
        official_url = 'https://example.test/product'
        for _ in range(2):
            await self.save_clause(product_id, official_url, 'https://example.test/clause.pdf', body)
        second = await self.save_clause(another_product_id, official_url, 'https://example.test/clause.pdf', body)

        report = await self.archive().read(self.company_id)
        digest = sha256(body).hexdigest()
        self.assertEqual(set(report['originals']), {digest})
        self.assertEqual(set(key for key in self.storage.objects if key.startswith('documents/')),
                         {f'documents/{digest}.pdf'})
        current, retired = report['series'][0]['versions']
        for version, document in ((current, first), (retired, second)):
            clause = next(item for item in version['attachments'] if item['type'] == 'clause')
            original, = clause['originals']
            self.assertEqual((clause['status'], original['sha256'], original['document_id']),
                             ('downloaded', digest, document['documentId']))
        clause = next(item for item in current['attachments'] if item['type'] == 'clause')
        sources = {source['source_url']: source for source in clause['originals'][0]['sources']}
        self.assertEqual(set(sources), {association_url, official_url})
        self.assertEqual(sources[association_url]['snapshot_kind'], 'association')
        self.assertEqual(len(sources[official_url]['observations']), 2)

    async def test_corrected_attachment_and_prior_original_can_both_be_read_by_company(self):
        product_id, _ = self.add_product('current', 'on_sale', '示例人寿〔2026〕年金保险1号')
        first_body, corrected_body = b'%PDF-before', b'%PDF-corrected'
        page, download = 'https://example.test/product', 'https://example.test/clause.pdf'
        first = await self.save_clause(product_id, page, download, first_body)
        correction = await self.save_clause(product_id, page, download, corrected_body)
        await self.save_clause(product_id, page, download, first_body)

        archive = self.archive()
        report = await archive.read(self.company_id, product_id=product_id)
        attachment = next(item for item in report['series'][0]['versions'][0]['attachments']
                          if item['type'] == 'clause')
        self.assertEqual({item['document_id']: item['status'] for item in attachment['originals']},
                         {first['documentId']: 'historical', correction['documentId']: 'current'})
        for saved, expected in ((first, first_body), (correction, corrected_body)):
            original = await archive.read_original(self.company_id, saved['documentId'])
            self.assertEqual(original['body'], expected)
        with self.assertRaises(DocumentNotFoundError):
            await archive.read_original(self.company_id + 1_000_000, first['documentId'])
        await self.storage.put(f"documents/{correction['sha256']}.pdf", b'corrupt', 'application/pdf')
        with self.assertRaises(DocumentOriginalIntegrityError):
            await archive.read_original(self.company_id, correction['documentId'])

    async def test_unassigned_original_is_visible_without_attaching_it_to_same_name_versions(self):
        first, _ = self.add_product('current', 'on_sale', '示例人寿〔2026〕年金保险1号')
        second, _ = self.add_product('retired', 'off_sale')
        with self.crawl._connect() as connection, connection.cursor() as cursor:
            cursor.execute("INSERT INTO crawl_task (type,status,scope) VALUES ('company_documents','completed',%s)",
                           (json.dumps({'company': {'id': self.company_id}}),))
            task_id = cursor.lastrowid
        self.task_ids.append(task_id)
        body = b'%PDF-unassigned'
        saved = await self.document_ingestion.ingest_candidate(
            self.company_id, {'productIds': [first, second], 'type': 'clause', 'title': '保险条款',
                              'sourcePageUrl': 'https://example.test/catalog',
                              'downloadUrl': 'https://example.test/unknown-version.pdf',
                              'snapshotHtml': '<html>条款</html>'},
            task_id=task_id, downloaded={'ok': True, 'body': body, 'contentType': 'application/pdf'},
        )
        archive = self.archive()
        report = await archive.read(self.company_id, product_id=first)
        pending, = report['pending_attachments']
        self.assertEqual((pending['document_id'], pending['status'], pending['type']),
                         (saved['documentId'], 'pending_identity', 'clause'))
        self.assertEqual(pending['sources'][0]['observations'][0]['product_ids'], [first, second])
        clause = next(item for item in report['series'][0]['versions'][0]['attachments'] if item['type'] == 'clause')
        self.assertEqual(clause['originals'], [])
        self.assertEqual((await archive.read_original(self.company_id, pending['document_id']))['body'], body)

    async def test_catalog_fields_sharing_one_url_and_original_keep_distinct_locators(self):
        product_id, _ = self.add_product('current', 'on_sale', '示例人寿〔2026〕年金保险1号')
        for field in ('mainTerms', 'commonTerms'):
            await self.save_clause(product_id, 'https://example.test/catalog', 'https://example.test/clause.pdf',
                                   b'%PDF-same-clause', source_ref={'rowKey': 'row-1', 'field': field})

        report = await self.archive().read(self.company_id)
        clause = next(item for item in report['series'][0]['versions'][0]['attachments'] if item['type'] == 'clause')
        original, = clause['originals']
        sources = original['sources']
        self.assertEqual(len(sources), 2)
        snapshots = [await self.documents.get_snapshot(source['observations'][0]['source_id']) for source in sources]
        self.assertIn('"field": "mainTerms"', snapshots[0].replace('&quot;', '"'))
        self.assertIn('"field": "commonTerms"', snapshots[1].replace('&quot;', '"'))
