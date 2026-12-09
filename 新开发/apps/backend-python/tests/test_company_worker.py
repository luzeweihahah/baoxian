import asyncio
import hashlib
import json
import threading
import unittest
from dataclasses import replace
from io import BytesIO
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
from unittest.mock import AsyncMock, Mock, patch
from zipfile import ZIP_DEFLATED, ZipFile

import httpx
import redis.asyncio as redis
from bullmq import Queue
from baoxian_api.worker import create_worker
from baoxian_api.worker_runtime import create_runtime
from baoxian_api.rate_limit import RedisCompanyLock
from test_queue import test_redis_url
from baoxian_api.company_adapter import CompanyAdapter
from baoxian_api.company_gateway import CompanyHttpGateway
from baoxian_api.company_registry import REGISTRATIONS

from test_company_api import test_database_url
from test_product_api import test_crawl_url
from test_document_ingestion import MemoryStorage
from baoxian_api.companies import MySQLCompanyService
from baoxian_api.document_ingestion import DocumentIngestionService
from baoxian_api.products import MySQLProductService
from baoxian_api.tasks import MySQLTaskService
from baoxian_api.review_reporter import MySQLReviewReporter
from baoxian_api.company_worker import CompanyDocumentProcessor, CompanyTaskCancelled


AIA_REGISTRATION = next(item for item in REGISTRATIONS if item.legal_name == '友邦人寿保险有限公司')
CHINALIFE_REGISTRATION = next(item for item in REGISTRATIONS if item.legal_name == '中国人寿保险股份有限公司')


def china_product(name, clause):
    return {'id': 'official-row', 'productname': name, 'clause': clause,
            'productdescription': '', 'ratestable': '', 'cashvalue': ''}


class CompanyWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.product = MySQLCompanyService(test_database_url())._connect(); self.pc = self.product.cursor()
        self.crawl = MySQLCompanyService(test_crawl_url())._connect(); self.cc = self.crawl.cursor()
        self.name = 'python-company-worker-' + uuid4().hex
        self.pc.execute('INSERT INTO company (name,official_site_url) VALUES (%s,%s)', (self.name, 'https://example.test'))
        self.company_id = self.pc.lastrowid
        self.pc.execute("INSERT INTO product (company_id,name,normalized_name,sales_status,status_fetched_at,source_url,category_code,category_name) VALUES (%s,%s,%s,'on_sale',UTC_TIMESTAMP(),'https://example.test','test','测试')", (self.company_id, self.name, self.name))
        self.product_id = self.pc.lastrowid
        self.scope = {'category': {'code': f'company:{self.company_id}', 'name': self.name}, 'company': {'id': self.company_id, 'name': self.name, 'officialSiteUrl': 'https://example.test'}, 'products': [{'id': self.product_id, 'name': self.name, 'salesStatus': 'on_sale'}]}
        self.cc.execute("INSERT INTO crawl_task (type,status,scope,config) VALUES ('company_documents','queued',%s,%s)", (json.dumps(self.scope), json.dumps({'retryAttempts': 1, 'domainIntervalMs': 100, 'requestTimeoutMs': 3000})))
        self.task_id = self.cc.lastrowid
        self.cc.execute("INSERT INTO crawl_task_unit (task_id,unit_key,page,state) VALUES (%s,%s,1,'pending')", (self.task_id, f'company:{self.company_id}:product:{self.product_id}'))
        self.tasks = MySQLTaskService(test_crawl_url())
        self.review = MySQLReviewReporter(test_crawl_url())
        self.other_product_id = None
        async def download(url, **kwargs): return {'ok': True, 'body': b'%PDF-example', 'contentType': 'application/pdf', 'finalUrl': url}
        self.ingestion = DocumentIngestionService(test_database_url(), test_crawl_url(), MemoryStorage(), download)
        self.candidate = {'productIds': [self.product_id], 'type': 'clause', 'title': '条款', 'downloadUrl': 'https://example.test/' + self.name + '.pdf', 'sourcePageUrl': 'https://example.test/list', 'snapshotHtml': '<html>产品资料</html>'}

    async def test_company_changes_during_download_prevent_any_new_document_or_snapshot(self):
        processor = CompanyDocumentProcessor(test_crawl_url(), None, self.ingestion, self.review)
        before = await processor.acquire_candidate(self.company_id, self.candidate, task_id=self.task_id)
        old_objects = dict(self.ingestion.storage.objects)
        self.pc.execute('INSERT INTO company (name) VALUES (%s)', (self.name + '-new-owner',))
        new_owner = self.pc.lastrowid

        async def download(url, **kwargs):
            self.pc.execute('UPDATE product SET company_id=%s WHERE id=%s', (new_owner, self.product_id))
            return {'ok': True, 'body': b'%PDF-different', 'contentType': 'application/pdf'}

        self.ingestion.download = download
        try:
            outcome = await processor.acquire_candidate(self.company_id, self.candidate, task_id=self.task_id)
            self.assertEqual(outcome['reason'], 'product_company_changed')
            self.assertEqual(self.ingestion.storage.objects, old_objects)
            self.pc.execute('SELECT id FROM document WHERE product_id=%s', (self.product_id,))
            self.assertEqual(self.pc.fetchall(), [{'id': before['documentId']}])
            self.cc.execute('SELECT id FROM document_snapshot WHERE task_id=%s', (self.task_id,))
            self.assertEqual(self.cc.fetchall(), [{'id': before['sourceId']}])
        finally:
            self.pc.execute('UPDATE product SET company_id=%s WHERE id=%s', (self.company_id, self.product_id))
            self.pc.execute('DELETE FROM company WHERE id=%s', (new_owner,))

    async def test_old_task_does_not_search_or_update_a_reassigned_product(self):
        self.pc.execute('INSERT INTO company (name) VALUES (%s)', (self.name + '-new-owner',))
        new_owner = self.pc.lastrowid
        self.pc.execute('UPDATE product SET company_id=%s WHERE id=%s', (new_owner, self.product_id))
        adapter = Mock(discover_documents=AsyncMock(return_value={
            'candidates': [], 'searchedPages': [], 'pageFailures': [],
        }))
        try:
            await CompanyDocumentProcessor(test_crawl_url(), adapter, self.ingestion, self.review).process(self.task_id)
            adapter.discover_documents.assert_not_awaited()
            task = self.tasks.get(self.task_id)
            self.assertEqual(task['scope']['outOfScopeProductIds'], [self.product_id])
            self.assertEqual(task['units'][0]['state'], 'failed')
            detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.product_id)
            self.assertEqual(detail['integrationStatus'], 'not_started')
            self.assertTrue(all(item['status'] == 'not_run' for item in detail['materials']))
        finally:
            self.pc.execute('UPDATE product SET company_id=%s WHERE id=%s', (self.company_id, self.product_id))
            self.pc.execute('DELETE FROM company WHERE id=%s', (new_owner,))

    async def test_concurrent_document_acquisitions_reuse_the_same_verified_row_terms(self):
        processor = CompanyDocumentProcessor(test_crawl_url(), None, self.ingestion, self.review)
        terms = b'%PDF-one-terms-version'
        expected = hashlib.sha256(terms).hexdigest()
        clause = {**self.candidate, 'expectedSha256': expected, 'matchStatus': 'matched',
                  'rowTerms': {'url': self.candidate['downloadUrl'], 'sha256': expected},
                  'matchEvidence': {'rowKey': 'row-one', 'reason': 'exact_filing_match'}}
        rate = {**clause, 'type': 'rate_table', 'downloadUrl': clause['downloadUrl'] + '?rates=1'}
        del rate['expectedSha256']
        entered, release = asyncio.Event(), asyncio.Event()

        async def download(url, **kwargs):
            if url == clause['downloadUrl']:
                entered.set()
                await release.wait()
            return {'ok': True, 'body': terms if url == clause['downloadUrl'] else b'%PDF-rates',
                    'contentType': 'application/pdf'}

        self.ingestion.download = AsyncMock(side_effect=download)
        row_checks = {}
        attachment_task = asyncio.create_task(processor.acquire_candidate(
            self.company_id, rate, task_id=self.task_id, row_checks=row_checks,
        ))
        await asyncio.wait_for(entered.wait(), timeout=5)
        terms_task = asyncio.create_task(processor.acquire_candidate(
            self.company_id, clause, task_id=self.task_id, row_checks=row_checks,
        ))
        release.set()
        attachment, retained_terms = await asyncio.gather(attachment_task, terms_task)
        duplicate = await processor.acquire_candidate(
            self.company_id, clause, task_id=self.task_id, row_checks=row_checks,
        )
        self.assertEqual(attachment['attributionStatus'], 'linked')
        self.assertEqual(retained_terms['sha256'], expected)
        self.assertEqual(duplicate['documentId'], retained_terms['documentId'])
        self.assertEqual(sum(call.args[0] == clause['downloadUrl']
                             for call in self.ingestion.download.await_args_list), 1)
        self.assertEqual(self.ingestion.storage.objects[f'documents/{expected}.pdf']['body'], terms)

    async def test_worker_process_blocks_attachment_after_a_clause_has_changed(self):
        expected = 'a' * 64
        clause = {**self.candidate, 'expectedSha256': expected, 'matchStatus': 'matched',
                  'rowTerms': {'url': self.candidate['downloadUrl'], 'sha256': expected},
                  'matchEvidence': {'rowKey': 'row-one', 'reason': 'exact_filing_match'}}
        rate = {**clause, 'type': 'rate_table', 'downloadUrl': clause['downloadUrl'] + '?rates=1'}
        del rate['expectedSha256']
        adapter = Mock(discover_documents=AsyncMock(return_value={
            'candidates': [clause, rate], 'searchedPages': [clause['sourcePageUrl']], 'pageFailures': [],
        }))
        self.ingestion.download = AsyncMock(return_value={
            'ok': True, 'body': b'%PDF-changed-terms', 'contentType': 'application/pdf',
        })
        processor = CompanyDocumentProcessor(test_crawl_url(), adapter, self.ingestion, self.review)
        await processor.process(self.task_id)

        self.ingestion.download.assert_awaited_once()
        self.assertFalse(self.ingestion.storage.objects)
        product = MySQLProductService(test_database_url(), test_crawl_url()).get(self.product_id)
        reasons = {item['type']: item['officialResult'] for item in product['materials']}
        for kind in ('clause', 'rate_table'):
            self.assertEqual(reasons[kind]['status'], 'attribution_pending')
        self.cc.execute('SELECT payload FROM review_item WHERE task_id=%s', (self.task_id,))
        candidates = [json.loads(row['payload'])['candidate'] for row in self.cc.fetchall()]
        self.assertEqual({candidate['type'] for candidate in candidates}, {'clause', 'rate_table'})
        self.assertTrue(all(candidate['matchEvidence']['actualSha256'] ==
                            hashlib.sha256(b'%PDF-changed-terms').hexdigest() for candidate in candidates))

    async def test_changed_verified_terms_never_link_and_enter_review(self):
        processor = CompanyDocumentProcessor(test_crawl_url(), None, self.ingestion, self.review)
        expected = 'a' * 64
        candidate = {**self.candidate, 'matchStatus': 'matched', 'expectedSha256': expected,
                     'matchEvidence': {'reason': 'exact_filing_match'}}
        result = await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)

        self.assertEqual(result['reason'], 'identity_changed')
        self.assertEqual(result['attributionStatus'], 'pending')
        self.assertNotIn('documentId', result)
        self.assertFalse(self.ingestion.storage.objects)
        self.cc.execute('SELECT payload FROM review_item WHERE id=%s', (result['reviewItemId'],))
        payload = json.loads(self.cc.fetchone()['payload'])['candidate']
        self.assertEqual(payload['matchEvidence']['reason'], 'identity_changed')
        self.assertEqual(payload['matchEvidence']['expectedSha256'], expected)
        self.assertEqual(payload['matchEvidence']['actualSha256'], hashlib.sha256(b'%PDF-example').hexdigest())
        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.product_id)
        self.assertEqual(detail['materials'][0]['officialResult'], {
            'status': 'attribution_pending',
            'reason': '下载条款的哈希与归属核验时不同',
            'taskId': self.task_id,
        })

    async def test_first_receipt_decides_worker_and_review_versions_in_both_completion_orders(self):
        reporter = MySQLReviewReporter(test_crawl_url(), test_database_url())
        processor = CompanyDocumentProcessor(test_crawl_url(), None, self.ingestion, reporter)
        products = MySQLProductService(test_database_url(), test_crawl_url())
        for kind, review_first in (('clause', True), ('prospectus', False)):
            with self.subTest(review_first=review_first):
                candidate = {**self.candidate, 'type': kind, 'versionStatus': 'current'}
                older = {**candidate, 'officialProductUrl': 'https://example.test/product/old'}
                newer = {**candidate, 'officialProductUrl': 'https://example.test/product/new', 'productIds': []}
                self.ingestion.download = AsyncMock(side_effect=[
                    {'ok': True, 'body': b'%PDF-' + version, 'contentType': 'application/pdf'}
                    for version in (b'older', b'newer', b'older')
                ])
                recorded, release = threading.Event(), threading.Event()
                real_link = self.ingestion._link_existing

                def pause_after_retention(*args):
                    recorded.set()
                    if not release.wait(10):
                        raise TimeoutError('Worker was not released')
                    return real_link(*args)

                with patch.object(self.ingestion, '_link_existing', side_effect=pause_after_retention):
                    worker = asyncio.create_task(processor.acquire_candidate(
                        self.company_id, older, task_id=self.task_id,
                    ))
                    try:
                        self.assertTrue(await asyncio.to_thread(recorded.wait, 10))
                        before = products.get(self.product_id)
                        self.assertFalse(any(row['type'] == kind for row in before['sources']))
                        saved_new = await processor.acquire_candidate(self.company_id, newer, task_id=self.task_id)
                        assignment = {'action': 'assign', 'productId': self.product_id}
                        if review_first:
                            reporter.resolve(saved_new['reviewItemId'], assignment)
                    finally:
                        release.set()
                        saved_old = await worker
                if not review_first:
                    self.assertEqual(saved_old['versionStatus'], 'current')
                    reporter.resolve(saved_new['reviewItemId'], assignment)
                else:
                    self.assertEqual(saved_old['versionStatus'], 'historical')
                self.assertLess(saved_old['sourceId'], saved_new['sourceId'])
                replay = await processor.acquire_candidate(self.company_id, older, task_id=self.task_id)
                self.assertEqual(replay['documentId'], saved_old['documentId'])
                self.assertGreater(replay['sourceId'], saved_new['sourceId'])
                self.assertEqual(replay['versionStatus'], 'historical')
                detail = products.get(self.product_id)
                self.assertEqual(detail['officialProductUrl'], newer['officialProductUrl'])
                self.assertEqual([row['documentId'] for row in detail['sources'] if row['type'] == kind],
                                 [saved_new['documentId']])
                self.assertEqual([row['documentId'] for row in detail['history'] if row['type'] == kind],
                                 [saved_old['documentId']])

    async def test_review_historical_website_stays_with_its_source_evidence(self):
        reporter = MySQLReviewReporter(test_crawl_url(), test_database_url())
        processor = CompanyDocumentProcessor(test_crawl_url(), None, self.ingestion, reporter)
        products = MySQLProductService(test_database_url(), test_crawl_url())
        self.ingestion.download = AsyncMock(side_effect=[
            {'ok': True, 'body': b'%PDF-' + version, 'contentType': 'application/pdf'}
            for version in (b'old', b'new', b'archive')
        ])
        receipts = {}
        for tag in ('old', 'new', 'archive'):
            candidate = {
                **self.candidate, 'productIds': [], 'officialProductUrl': f'https://example.test/product/{tag}',
                'sourcePageUrl': f'https://example.test/catalog/{tag}', 'snapshotHtml': f'<html>{tag}</html>',
                'versionStatus': 'historical' if tag == 'archive' else 'current',
            }
            receipts[tag] = await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)
        assignment = {'action': 'assign', 'productId': self.product_id}
        for tag in ('new', 'old', 'archive'):
            resolved = reporter.resolve(receipts[tag]['reviewItemId'], assignment)
            self.assertEqual(resolved['item']['payload']['candidate']['officialProductUrl'],
                             f'https://example.test/product/{tag}')
            self.assertEqual(products.get(self.product_id)['officialProductUrl'], 'https://example.test/product/new')
        detail = products.get(self.product_id)
        self.assertEqual([row['documentId'] for row in detail['sources']], [receipts['new']['documentId']])
        self.assertEqual({row['documentId']: row['sourceUrl'] for row in detail['history']}, {
            receipts[tag]['documentId']: f'https://example.test/product/{tag}' for tag in ('old', 'archive')
        })

    async def test_unassigned_first_receipt_keeps_replayed_pdf_historical(self):
        from baoxian_api.documents import DocumentService

        reporter = MySQLReviewReporter(test_crawl_url(), test_database_url())
        processor = CompanyDocumentProcessor(test_crawl_url(), None, self.ingestion, reporter)
        products = MySQLProductService(test_database_url(), test_crawl_url())
        documents = DocumentService(test_database_url(), test_crawl_url(), self.ingestion.storage)
        self.ingestion.download = AsyncMock(side_effect=[
            {'ok': True, 'body': b'%PDF-' + version + self.name.encode(), 'contentType': 'application/pdf'}
            for version in (b'old', b'new', b'old')
        ])
        candidates = [
            {**self.candidate, 'versionStatus': 'current', 'productIds': ids,
             'officialProductUrl': f'https://example.test/product/{version}',
             'sourcePageUrl': f'https://example.test/catalog/{page}', 'snapshotHtml': f'<p>{page}</p>'}
            for version, page, ids in (
                ('old', 'first', []), ('new', 'next', [self.product_id]), ('old', 'replay', [self.product_id]),
            )
        ]
        pending, new, replay = [
            await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)
            for candidate in candidates
        ]
        self.assertEqual(pending['attributionStatus'], 'pending')
        self.assertEqual(pending['reviewSourceId'], pending['sourceId'])
        self.assertNotEqual(pending['documentId'], replay['documentId'])
        source_ids = [receipt['sourceId'] for receipt in (pending, new, replay)]
        self.assertLess(source_ids[0], source_ids[1])
        self.assertLess(source_ids[1], source_ids[2])
        self.assertEqual(replay['versionStatus'], 'historical')

        item = next(item for item in reporter.list(status='pending') if item['id'] == pending['reviewItemId'])
        self.assertEqual(item['payload']['candidate']['productIds'], [])
        self.assertEqual(item['payload']['sourceId'], pending['sourceId'])
        for confirm in (False, True):
            with self.subTest(after_confirmation=confirm):
                if confirm:
                    result = reporter.resolve(item['id'], {'action': 'assign', 'productId': self.product_id})
                    self.assertEqual(result['item']['resolvedProductId'], self.product_id)
                detail = products.get(self.product_id)
                self.assertEqual([row['documentId'] for row in detail['sources']], [new['documentId']])
                self.assertEqual([row['documentId'] for row in detail['history']], [replay['documentId']])
                self.assertEqual(detail['officialProductUrl'], candidates[1]['officialProductUrl'])
                snapshots = await documents.list_task_snapshots(self.task_id)
                # Confirmation copies the first receipt to the existing product document.
                self.assertEqual(len(snapshots), 4 if confirm else 3)
                self.assertEqual([row['id'] for row in snapshots[-3:]], source_ids[::-1])
                for source_id, candidate in zip(source_ids, candidates):
                    self.assertEqual(await documents.get_snapshot(source_id), candidate['snapshotHtml'])

    async def test_pending_receipt_with_different_url_type_or_hash_does_not_backdate_pdf(self):
        reporter = MySQLReviewReporter(test_crawl_url(), test_database_url())
        processor = CompanyDocumentProcessor(test_crawl_url(), None, self.ingestion, reporter)
        products = MySQLProductService(test_database_url(), test_crawl_url())
        cases = (
            ('url', 'clause', {'downloadUrl': self.candidate['downloadUrl'].removesuffix('.pdf') + '.PDF'}),
            ('type', 'prospectus', {'type': 'rate_table'}),
            ('hash', 'cash_value_table', {}),
        )
        for mismatch, kind, pending_fields in cases:
            with self.subTest(mismatch=mismatch):
                candidate = {**self.candidate, 'type': kind, 'versionStatus': 'current'}
                pending_version = 'unrelated' if mismatch == 'hash' else 'replacement'
                self.ingestion.download = AsyncMock(side_effect=[
                    {'ok': True, 'body': f'%PDF-{self.name}-{kind}-{version}'.encode(),
                     'contentType': 'application/pdf'}
                    for version in (pending_version, 'current', 'replacement')
                ])
                pending = await processor.acquire_candidate(
                    self.company_id, {**candidate, **pending_fields, 'productIds': []}, task_id=self.task_id,
                )
                current = await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)
                replacement = await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)
                self.assertEqual(pending['attributionStatus'], 'pending')
                self.assertEqual(replacement['versionStatus'], 'current')
                detail = products.get(self.product_id)
                self.assertEqual([row['documentId'] for row in detail['sources'] if row['type'] == kind],
                                 [replacement['documentId']])
                self.assertEqual([row['documentId'] for row in detail['history'] if row['type'] == kind],
                                 [current['documentId']])

    async def asyncTearDown(self):
        self.cc.execute('DELETE FROM review_item WHERE task_id=%s', (self.task_id,))
        self.cc.execute('DELETE FROM document_snapshot WHERE task_id=%s', (self.task_id,))
        self.cc.execute('DELETE FROM document_failure WHERE task_id=%s', (self.task_id,))
        self.cc.execute('DELETE FROM product_document_status WHERE product_id=%s', (self.product_id,))
        self.cc.execute('DELETE FROM crawl_task_unit WHERE task_id=%s', (self.task_id,))
        self.cc.execute('DELETE FROM crawl_task WHERE id=%s', (self.task_id,))
        self.pc.execute('DELETE FROM product_index_record WHERE product_id=%s', (self.product_id,))
        self.pc.execute('DELETE FROM document WHERE product_id=%s OR (product_id IS NULL AND download_url=%s)', (self.product_id, self.candidate['downloadUrl']))
        self.pc.execute('DELETE FROM product WHERE id=%s', (self.product_id,))
        if self.other_product_id is not None:
            self.cc.execute('DELETE FROM product_document_status WHERE product_id=%s', (self.other_product_id,))
            self.pc.execute('DELETE FROM document WHERE product_id=%s', (self.other_product_id,))
            self.pc.execute('DELETE FROM product WHERE id=%s', (self.other_product_id,))
        self.pc.execute('DELETE FROM company WHERE id=%s AND name=%s', (self.company_id, self.name))
        self.cc.close(); self.crawl.close(); self.pc.close(); self.product.close()

    async def test_acquire_rejects_invalid_bound_task_before_candidate_io(self):
        limiter = AsyncMock()
        self.ingestion.download = AsyncMock(return_value={'ok': False, 'reason': 'cancelled', 'message': 'cancelled'})
        processor = CompanyDocumentProcessor(test_crawl_url(), None, self.ingestion, self.review, limiter)
        for task_type, status, company_id, product_ids, error in (
            ('company_site_discovery', 'queued', self.company_id, [self.product_id], ValueError),
            ('company_documents', 'queued', self.company_id + 1, [self.product_id], ValueError),
            ('company_documents', 'queued', self.company_id, [self.product_id, self.product_id + 1], ValueError),
            ('company_documents', 'cancelled', self.company_id, [self.product_id], CompanyTaskCancelled),
        ):
            with self.subTest(task_type=task_type, status=status, company_id=company_id, product_ids=product_ids):
                self.cc.execute('UPDATE crawl_task SET type=%s,status=%s WHERE id=%s', (task_type, status, self.task_id))
                with self.assertRaises(error):
                    await processor.acquire_candidate(
                        company_id, {**self.candidate, 'productIds': product_ids}, task_id=self.task_id,
                    )
        limiter.wait.assert_not_awaited()
        self.ingestion.download.assert_not_awaited()
        self.assertEqual(self.ingestion.storage.objects, {})

        independent = await processor.acquire_candidate(self.company_id, self.candidate, task_id=None)
        self.assertEqual(independent, {'status': 'failed', 'reason': 'cancelled', 'message': 'cancelled'})
        limiter.wait.assert_awaited_once()
        self.ingestion.download.assert_awaited_once()

    async def test_acquire_cash_value_candidate_reuses_pdf_and_reads_same_source_layout(self):
        from baoxian_api.app import create_app
        from baoxian_api.documents import DocumentService
        from fastapi.testclient import TestClient
        from test_numeric_pdf_layout import table_pdf

        body = table_pdf()
        digest = hashlib.sha256(body).hexdigest()
        requests, waits = [], []

        async def download(url, *, timeout_ms, max_bytes):
            requests.append((url, timeout_ms, max_bytes))
            return {'ok': True, 'body': body, 'contentType': 'application/pdf'}

        class Limiter:
            async def wait(self, host, interval):
                waits.append((host, interval))

        self.ingestion.download = download
        processor = CompanyDocumentProcessor(test_crawl_url(), None, self.ingestion, self.review, Limiter())
        candidate = {**self.candidate, 'type': 'cash_value_table', 'versionStatus': 'current'}
        saved = await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)
        replay = await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)

        self.assertEqual(saved['status'], 'stored')
        self.assertEqual(saved['attributionStatus'], 'linked')
        self.assertEqual(saved['sha256'], digest)
        self.assertEqual(saved['versionStatus'], 'current')
        self.assertEqual(saved['linkedProductIds'], [self.product_id])
        self.assertEqual(replay['documentId'], saved['documentId'])
        self.assertEqual(requests, [(candidate['downloadUrl'], 3000, 104857600)] * 2)
        self.assertEqual(waits, [('example.test', 100)] * 2)
        self.assertEqual(len(self.ingestion.storage.objects), 2)
        self.pc.execute("SELECT COUNT(*) AS n FROM document WHERE product_id=%s AND type='cash_value_table'", (self.product_id,))
        self.assertEqual(self.pc.fetchone()['n'], 1)

        documents = DocumentService(test_database_url(), test_crawl_url(), self.ingestion.storage)
        with TestClient(create_app(internal_api_token='token', document_service=documents)) as client:
            headers = {'Authorization': 'Bearer token'}
            url = f"/api/documents/{saved['documentId']}"
            pdf = client.get(f'{url}/file', headers=headers)
            layout = client.get(f'{url}/layout', headers=headers)
            page = client.get(f"/api/document-sources/{saved['sourceId']}/snapshot", headers=headers)
            self.assertEqual((pdf.status_code, hashlib.sha256(pdf.content).hexdigest()), (200, digest))
            self.assertEqual(layout.status_code, 200, layout.text)
            self.assertEqual((layout.json()['schema'], layout.json()['document_type'], layout.json()['source_sha256']),
                             ('mapping-input-v1', 'cash_value', digest))
            self.assertEqual((page.status_code, page.text), (200, candidate['snapshotHtml']))

    async def test_acquire_ambiguous_candidate_reuses_pending_item_and_retains_source(self):
        processor = CompanyDocumentProcessor(test_crawl_url(), None, self.ingestion, self.review)
        self.pc.execute("INSERT INTO product (company_id,name,normalized_name,sales_status,status_fetched_at,source_url,category_code,category_name) VALUES (%s,%s,%s,'stopped',UTC_TIMESTAMP(),'https://example.test','test','测试')",
                        (self.company_id, self.name, self.name))
        self.other_product_id = self.pc.lastrowid
        self.scope['products'].append({'id': self.other_product_id, 'name': self.name, 'salesStatus': 'stopped'})
        self.cc.execute('UPDATE crawl_task SET scope=%s WHERE id=%s', (json.dumps(self.scope), self.task_id))
        candidate = {**self.candidate, 'productIds': [self.product_id, self.other_product_id]}
        saved = await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)
        replay = await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)

        self.assertEqual(saved['status'], 'stored')
        self.assertEqual(saved['attributionStatus'], 'pending')
        self.assertEqual(replay['reviewItemId'], saved['reviewItemId'])
        self.assertEqual(replay['documentId'], saved['documentId'])
        self.assertNotEqual(replay['sourceId'], saved['sourceId'])
        self.assertEqual(saved['reviewSourceId'], saved['sourceId'])
        self.assertEqual(replay['reviewSourceId'], saved['sourceId'])
        self.pc.execute('SELECT product_id FROM document WHERE id=%s', (saved['documentId'],))
        self.assertIsNone(self.pc.fetchone()['product_id'])
        self.cc.execute('SELECT document_id,product_ids FROM document_snapshot WHERE id=%s', (saved['sourceId'],))
        source = self.cc.fetchone()
        self.assertEqual((source['document_id'], json.loads(source['product_ids'])),
                         (saved['documentId'], candidate['productIds']))
        self.cc.execute('SELECT status,payload FROM review_item WHERE id=%s', (saved['reviewItemId'],))
        item = self.cc.fetchone()
        self.assertEqual(item['status'], 'pending')
        self.assertEqual(json.loads(item['payload'])['sourceId'], saved['sourceId'])

    async def test_acquire_ambiguous_candidate_with_one_writable_product_stays_pending(self):
        processor = CompanyDocumentProcessor(test_crawl_url(), None, self.ingestion, self.review)
        self.pc.execute("INSERT INTO product (company_id,name,normalized_name,sales_status,status_fetched_at,source_url,category_code,category_name) VALUES (%s,%s,%s,'on_sale',UTC_TIMESTAMP(),'https://example.test','test','测试')",
                        (self.company_id, self.name, self.name))
        self.other_product_id = self.pc.lastrowid
        identity_ids = [self.product_id, self.other_product_id]
        candidate = {**self.candidate, 'matchStatus': 'ambiguous', 'identityCandidateProductIds': identity_ids,
                     'shared': True}
        saved = await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)

        self.assertEqual(saved['attributionStatus'], 'pending')
        self.assertNotIn('linkedProductIds', saved)
        self.pc.execute('SELECT product_id FROM document WHERE id=%s', (saved['documentId'],))
        self.assertIsNone(self.pc.fetchone()['product_id'])
        self.cc.execute('SELECT payload FROM review_item WHERE id=%s', (saved['reviewItemId'],))
        evidence = json.loads(self.cc.fetchone()['payload'])['candidate']
        self.assertEqual(evidence['productIds'], [self.product_id])
        self.assertEqual(evidence['identityCandidateProductIds'], identity_ids)
        self.assertFalse(evidence.get('shared', False))
        self.cc.execute('SELECT product_id,status FROM product_document_status WHERE task_id=%s', (self.task_id,))
        self.assertEqual(self.cc.fetchall(), [{'product_id': self.product_id, 'status': 'attribution_pending'}])

    async def test_acquire_changed_pending_document_and_evidence_can_resolve_new_version(self):
        from baoxian_api.documents import DocumentService

        reporter = MySQLReviewReporter(test_crawl_url(), test_database_url())
        processor = CompanyDocumentProcessor(test_crawl_url(), None, self.ingestion, reporter)
        candidate = {**self.candidate, 'productIds': []}
        first_body = b'%PDF-first-' + self.name.encode()
        new_body = b'%PDF-updated-' + self.name.encode()
        self.ingestion.download = AsyncMock(side_effect=[
            {'ok': True, 'body': body, 'contentType': 'application/pdf'}
            for body in (first_body, new_body, new_body)
        ])
        first = await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)
        new = await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)
        revised_evidence = {**candidate, 'sourceText': '新版归属证据', 'snapshotHtml': '<html>新归属证据</html>'}
        revised = await processor.acquire_candidate(self.company_id, revised_evidence, task_id=self.task_id)

        self.assertNotEqual(first['documentId'], new['documentId'])
        self.assertEqual(new['documentId'], revised['documentId'])
        self.assertEqual(len({item['reviewItemId'] for item in (first, new, revised)}), 3)
        for result in (first, new, revised):
            self.assertEqual(result['reviewSourceId'], result['sourceId'])
        item = reporter.resolve(revised['reviewItemId'], {'action': 'assign', 'productId': self.product_id})['item']
        self.assertEqual(item['payload']['candidate'], revised_evidence)
        self.assertEqual(item['payload']['documentId'], revised['documentId'])
        self.assertEqual(item['payload']['sourceId'], revised['sourceId'])
        self.pc.execute('SELECT product_id FROM document WHERE id=%s', (first['documentId'],))
        self.assertIsNone(self.pc.fetchone()['product_id'])
        self.pc.execute('SELECT product_id FROM document WHERE id=%s', (revised['documentId'],))
        self.assertEqual(self.pc.fetchone()['product_id'], self.product_id)
        documents = DocumentService(test_database_url(), test_crawl_url(), self.ingestion.storage)
        pdf = await documents.get_file(item['payload']['documentId'])
        snapshot = await documents.get_snapshot(item['payload']['sourceId'])
        self.assertEqual(pdf['body'], new_body)
        self.assertEqual(snapshot, revised_evidence['snapshotHtml'])

    async def test_acquire_oversize_records_latest_failure_and_preserves_current_material(self):
        from baoxian_api.downloader import download_pdf

        processor = CompanyDocumentProcessor(test_crawl_url(), None, self.ingestion, self.review)
        candidate = {**self.candidate, 'type': 'cash_value_table'}
        await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)
        products = MySQLProductService(test_database_url(), test_crawl_url())
        original = products.get(self.product_id)['sources']
        self.assertEqual(len(original), 1)
        stored_keys = set(self.ingestion.storage.objects)
        large_url = candidate['downloadUrl'] + '?large=1'
        requests = []

        def respond(request):
            requests.append(str(request.url))
            return httpx.Response(200, headers={'content-length': '104857601'})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            async def download(url, **kwargs):
                return await download_pdf(url, client=client, **kwargs)
            self.ingestion.download = download
            failed = await processor.acquire_candidate(
                self.company_id, {**candidate, 'downloadUrl': large_url}, task_id=self.task_id,
                config={'retryAttempts': 3},
            )

        self.assertEqual(requests, [large_url])
        self.assertEqual((failed['status'], failed['reason'], failed['maxBytes'], failed['declaredBytes']),
                         ('failed', 'too_large', 104857600, 104857601))
        self.assertEqual(set(self.ingestion.storage.objects), stored_keys)
        self.cc.execute('SELECT reason,message,download_url,source_page_url FROM document_failure WHERE id=%s', (failed['failureId'],))
        self.assertIn('104857601', failed['message'])
        self.assertEqual(self.cc.fetchone(), {'reason': 'too_large', 'message': failed['message'],
                                             'download_url': large_url, 'source_page_url': candidate['sourcePageUrl']})
        detail = products.get(self.product_id)
        self.assertEqual(detail['sources'], original)
        result = detail['materials'][2]['officialResult']
        self.assertEqual((result['status'], result['taskId']), ('download_failed', self.task_id))
        self.assertTrue(result['reason'].startswith('too_large: '))

    async def test_zip_ingestion_stores_pdf_members_and_links_only_a_typed_single_pdf(self):
        from pypdf import PdfWriter
        from baoxian_api.documents import DocumentService
        from baoxian_api.downloader import download_official_material

        writer = PdfWriter()
        writer.add_blank_page(width=72, height=72)
        file = BytesIO()
        writer.write(file)
        pdf = file.getvalue()

        def archive(*names):
            buffer = BytesIO()
            with ZipFile(buffer, 'w', ZIP_DEFLATED) as bundle:
                for name in names:
                    bundle.writestr(name, pdf)
            return buffer.getvalue()

        single = archive('现金价值.pdf')
        multiple = archive('旧版/条款.pdf', '旧版/现价.pdf')
        responses = iter((single, multiple))
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=next(responses)))
        processor = CompanyDocumentProcessor(test_crawl_url(), None, self.ingestion, self.review)
        candidate = {**self.candidate, 'type': 'cash_value_table'}
        async with httpx.AsyncClient(transport=transport) as client:
            async def download(url, **kwargs):
                return await download_official_material(url, client=client, **kwargs)
            self.ingestion.download = download
            linked = await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)
            pending = await processor.acquire_candidate(self.company_id, candidate, task_id=self.task_id)
        self.assertEqual((linked['status'], linked['attributionStatus']), ('stored', 'linked'))
        self.assertEqual((pending['status'], pending['attributionStatus']), ('stored', 'pending'))
        self.assertTrue(pending['archiveOnly'])
        self.assertEqual([member['entryIndex'] for member in pending['archiveMembers']], [0, 1])
        documents = DocumentService(test_database_url(), test_crawl_url(), self.ingestion.storage)
        self.assertEqual((await documents.get_file(linked['documentId']))['body'], pdf)
        for receipt, body in ((linked, single), (pending, multiple)):
            self.assertEqual(receipt['archive']['sha256'], hashlib.sha256(body).hexdigest())
            self.assertNotIn('documentId', receipt['archive'])
            for member in receipt['archiveMembers']:
                file = await documents.get_file(member['documentId'])
                self.assertEqual((file['body'], file['contentType']), (pdf, 'application/pdf'))
                snapshot = await documents.get_snapshot(member['sourceId'])
                self.assertIn(receipt['archive']['sha256'], snapshot)
                self.assertIn(member['sha256'], snapshot)
        self.assertTrue(all(key.endswith('.pdf') for key in self.ingestion.storage.objects
                            if key.startswith('documents/')))
        product = MySQLProductService(test_database_url(), test_crawl_url()).get(self.product_id)
        self.assertEqual([source['documentId'] for source in product['sources']], [linked['documentId']])

    async def test_cancel_inflight_candidate_stops_download_before_persistence(self):
        started, stopped = asyncio.Event(), asyncio.Event()
        candidate = self.candidate

        class Adapter:
            async def discover_documents(self, company, products):
                return {'candidates': [candidate], 'searchedPages': [candidate['sourcePageUrl']]}

        async def download(url, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        self.ingestion.download = download
        worker = CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review)
        running = asyncio.create_task(worker.process(self.task_id))
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            await asyncio.to_thread(self.tasks.cancel, self.task_id)
            await asyncio.wait_for(running, timeout=3)
        finally:
            if not running.done():
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)

        self.assertTrue(stopped.is_set())
        self.assertEqual(self.tasks.get(self.task_id)['status'], 'cancelled')
        self.assertEqual(self.ingestion.storage.objects, {})
        self.cc.execute('SELECT COUNT(*) AS n FROM document_failure WHERE task_id=%s', (self.task_id,))
        self.assertEqual(self.cc.fetchone()['n'], 0)

    async def test_api_to_worker_company_document_flow_for_aia_and_chinalife(self):
        from baoxian_api.app import create_app
        from baoxian_api.conversation_crawl import ConversationCrawlTasks
        from baoxian_api.insurance_conversation import ConversationTools
        from baoxian_api.queue import BullMQTaskQueue
        from baoxian_api.settings import MySQLSettingsService
        aia_payload = {'success': True, 'product_publish': {'totalPage': 1, 'records': [
            {'productName': self.name, 'productItem': self.candidate['downloadUrl']},
        ]}}
        cases = [
            ('https://www.aia.com.cn', aia_payload, 'cws.aia.com.cn', False),
            ('https://www.e-chinalife.com', {'count': 1, 'list': [china_product(self.name, '/example.pdf')]}, 'www.e-chinalife.com', False),
            ('https://www.aia.com.cn', aia_payload, 'cws.aia.com.cn', True),
        ]
        for site, payload, expected_host, ambiguous in cases:
            with self.subTest(site=site, ambiguous=ambiguous):
                if ambiguous:
                    self.pc.execute(
                        "INSERT INTO product (company_id,name,normalized_name,sales_status,status_fetched_at,source_url,category_code,category_name,confirmed_name,confirmed_sales_status) "
                        "VALUES (%s,'原名称','原名称','off_sale',UTC_TIMESTAMP(),'https://example.test','test','测试',%s,'on_sale')",
                        (self.company_id, self.name),
                    )
                    self.other_product_id = self.pc.lastrowid
                registration = AIA_REGISTRATION if expected_host == 'cws.aia.com.cn' else CHINALIFE_REGISTRATION
                self.pc.execute('UPDATE company SET official_site_url=%s WHERE id=%s', (site, self.company_id))
                queue_name = 'python-tdd-' + uuid4().hex
                queue = BullMQTaskQueue(test_redis_url(), queue_name)
                settings = MySQLSettingsService(test_crawl_url())
                tasks = MySQLTaskService(test_crawl_url(), settings=settings, queue=queue)
                products = MySQLProductService(test_database_url(), test_crawl_url())
                app = create_app(internal_api_token='token', company_service=MySQLCompanyService(test_database_url()), product_service=products, task_service=tasks,
                                 review_service=MySQLReviewReporter(test_crawl_url(), test_database_url()))
                headers = {'Authorization': 'Bearer token'}
                hosts = []
                def respond(request):
                    hosts.append(request.url.host)
                    if request.url.host == 'cws.aia.com.cn' and json.loads(request.content)['status'] != '在售':
                        return httpx.Response(200, json={'success': True, 'product_publish': {'totalPage': 0, 'records': []}})
                    if request.url.params.get('type') == '2':
                        return httpx.Response(200, json={'count': 0, 'list': []})
                    return httpx.Response(200, json=payload)
                created_id = None
                try:
                    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as source_client:
                        with patch('baoxian_api.company_registry.REGISTRATIONS',
                                   (replace(registration, legal_name=self.name),)):
                            runtime = await create_runtime({'DATABASE_URL': test_database_url(), 'CRAWL_DATABASE_URL': test_crawl_url(), 'REDIS_URL': test_redis_url(), 'CRAWL_QUEUE_NAME': queue_name}, client=source_client, storage=MemoryStorage(), download=self.ingestion.download, enable_refresh=False, enable_recovery=False)
                        try:
                            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as api:
                                loop = asyncio.get_running_loop()

                                def task_api(request):
                                    response = api.request(request.method, request.url.path, content=request.content,
                                                           headers=request.headers)
                                    reply = asyncio.run_coroutine_threadsafe(response, loop).result(5)
                                    return httpx.Response(reply.status_code, headers=reply.headers, content=reply.content)

                                crawl = ConversationCrawlTasks('http://127.0.0.1:3001', 'token',
                                                              transport=httpx.MockTransport(task_api))
                                tools = ConversationTools(products, None, None, self.product_id, {}, crawl_tasks=crawl)
                                handlers = {tool['schema']['name']: tool['handler'] for tool in tools.definitions()}
                                created = await asyncio.to_thread(handlers['submit_company_document_task'], {})
                                self.assertIn('task_id', created, created)
                                created_id = created['task_id']
                                async def wait_done():
                                    while True:
                                        response = await api.get(f'/api/crawl-tasks/{created_id}', headers=headers)
                                        task = response.json()
                                        if task['status'] in ('completed', 'failed', 'partial_failed', 'cancelled'): return task
                                        await asyncio.sleep(.05)
                                task = await asyncio.wait_for(wait_done(), 12)
                                self.assertEqual((task['status'], task['readCount']), ('completed', 1))
                                readback = await asyncio.to_thread(handlers['get_crawl_task'], {'task_id': created_id})
                                self.assertEqual((readback['status'], readback['read_count']), ('completed', 1))
                                self.assertEqual(hosts, [expected_host] * 2)
                                if ambiguous:
                                    self.assertEqual(task['scope']['searchedProductIds'], [self.product_id])
                                    self.assertEqual(task['scope']['notFoundProductIds'], [])
                                    self.assertEqual(len(task['units']), 1)
                                    reviews = await api.get('/api/review-items?status=pending&type=document_attribution', headers=headers)
                                    items = [item for item in reviews.json()['items'] if item['taskId'] == created_id]
                                    self.assertEqual(len(items), 1)
                                    review = items[0]
                                    candidate = review['payload']['candidate']
                                    self.assertEqual(candidate['productIds'], [self.product_id])
                                    self.assertEqual(candidate['identityCandidateProductIds'], [self.product_id, self.other_product_id])
                                    self.assertEqual(candidate['matchStatus'], 'ambiguous')
                                    document_id = review['payload']['documentId']
                                    self.pc.execute('SELECT product_id FROM document WHERE id=%s', (document_id,))
                                    self.assertIsNone(self.pc.fetchone()['product_id'])
                                    self.cc.execute('SELECT document_id, product_ids FROM document_snapshot WHERE id=%s',
                                                    (review['payload']['sourceId'],))
                                    snapshot = self.cc.fetchone()
                                    self.assertEqual(snapshot['document_id'], document_id)
                                    self.assertEqual(json.loads(snapshot['product_ids']), [self.product_id])
                                    selected_materials = {material['type']: material['status'] for material in products.get(self.product_id)['materials']}
                                    self.assertEqual(selected_materials['clause'], 'attribution_pending')
                                    outside = products.get(self.other_product_id)
                                    self.assertEqual(outside['integrationStatus'], 'not_started')
                                    self.assertEqual({material['status'] for material in outside['materials']}, {'not_run'})
                                    resolved = await api.post(f"/api/review-items/{review['id']}/resolve", headers=headers,
                                                              json={'action': 'assign', 'productId': self.other_product_id})
                                    self.assertEqual(resolved.status_code, 200)
                                    self.pc.execute('SELECT product_id FROM document WHERE id=%s', (document_id,))
                                    self.assertEqual(self.pc.fetchone()['product_id'], self.other_product_id)
                                self.cc.execute('SELECT COUNT(*) AS n FROM document_snapshot WHERE task_id=%s', (created_id,))
                                self.assertEqual(self.cc.fetchone()['n'], 1)
                                self.pc.execute('SELECT COUNT(*) AS n FROM document WHERE product_id=%s', (self.product_id,))
                                self.assertEqual(self.pc.fetchone()['n'], 0 if ambiguous else 1)
                        finally:
                            await runtime.close()
                finally:
                    await queue.queue.obliterate(force=True)
                    await queue.close()
                    if created_id:
                        self.cc.execute('DELETE FROM review_item WHERE task_id=%s', (created_id,))
                        self.cc.execute('DELETE FROM document_snapshot WHERE task_id=%s', (created_id,))
                        self.cc.execute('DELETE FROM document_failure WHERE task_id=%s', (created_id,))
                        self.cc.execute('DELETE FROM crawl_task_unit WHERE task_id=%s', (created_id,))
                        self.cc.execute('DELETE FROM crawl_task WHERE id=%s', (created_id,))
                    self.cc.execute('DELETE FROM product_document_status WHERE product_id=%s', (self.product_id,))
                    self.pc.execute('DELETE FROM document WHERE product_id=%s', (self.product_id,))

    async def test_later_page_failure_keeps_first_page_document_for_both_adapters(self):
        from baoxian_api.aia_adapter import AiaAdapter
        from baoxian_api.chinalife_adapter import ChinaLifeAdapter
        for kind in ('aia', 'chinalife'):
            with self.subTest(kind=kind):
                name = self.name
                class Gateway:
                    def __init__(self): self.calls = 0
                    async def fetch_page(self, url, request=None):
                        self.calls += 1
                        if kind == 'aia' and json.loads(request['body'])['status'] != '在售':
                            return {'url': url, 'html': json.dumps({'success': True, 'product_publish': {
                                'totalPage': 0, 'records': [],
                            }})}
                        if parse_qs(urlsplit(url).query).get('type') == ['2']:
                            return {'url': url, 'html': json.dumps({'count': 0, 'list': []})}
                        if self.calls == 2: raise RuntimeError('第二页不可用')
                        if kind == 'aia':
                            payload = {'success': True, 'product_publish': {'totalPage': 2, 'records': [{'productName': name, 'productItem': 'terms/test'}]}}
                        else:
                            payload = {'count': 101, 'list': [china_product(name, '/terms/test.pdf')]}
                        return {'url': url, 'html': json.dumps(payload, ensure_ascii=False)}
                gateway = Gateway()
                adapter = AiaAdapter(gateway) if kind == 'aia' else ChinaLifeAdapter(gateway)
                await CompanyDocumentProcessor(test_crawl_url(), adapter, self.ingestion, self.review).process(self.task_id)
                task = self.tasks.get(self.task_id)
                self.assertEqual((task['status'], task['readCount'], task['units'][0]['state']), ('partial_failed', 1, 'failed'))
                self.assertIn('第二页不可用', task['units'][0]['lastError'])
                self.pc.execute('SELECT COUNT(*) AS n FROM document WHERE product_id=%s', (self.product_id,))
                self.assertEqual(self.pc.fetchone()['n'], 0)
                self.cc.execute('SELECT type,status FROM product_document_status WHERE product_id=%s', (self.product_id,))
                status = 'attribution_pending'
                self.assertEqual({row['type']: row['status'] for row in self.cc.fetchall()}, {
                    'clause': status,
                    'rate_table': 'search_failed',
                    'cash_value_table': 'search_failed',
                    'prospectus': 'search_failed',
                })
                self.cc.execute('SELECT payload FROM review_item WHERE task_id=%s', (self.task_id,))
                payload = json.loads(self.cc.fetchone()['payload'])
                self.assertEqual(payload['candidate']['matchEvidence']['reason'], 'incomplete_catalog')
                self.pc.execute('DELETE FROM document WHERE id=%s', (payload['documentId'],))
                self.cc.execute('DELETE FROM review_item WHERE task_id=%s', (self.task_id,))
                self.cc.execute('DELETE FROM document_snapshot WHERE task_id=%s', (self.task_id,))
                self.cc.execute('DELETE FROM product_document_status WHERE product_id=%s', (self.product_id,))
                self.pc.execute('DELETE FROM document WHERE product_id=%s', (self.product_id,))
                self.cc.execute("UPDATE crawl_task SET status='queued',scope=%s WHERE id=%s", (json.dumps(self.scope), self.task_id))
                self.cc.execute("UPDATE crawl_task_unit SET state='pending',last_error=NULL WHERE task_id=%s", (self.task_id,))

    async def test_cancel_during_startup_does_not_revive_task(self):
        tasks, ingestion = self.tasks, self.ingestion
        older_task_id = self.task_id - 1
        self.pc.execute("UPDATE product SET integration_status='failed',integration_status_reason='旧失败',integration_last_task_id=%s WHERE id=%s", (older_task_id, self.product_id))
        assert_started = self.assertIsNotNone
        class Ingestion:
            product = ingestion.product

            async def begin_product_integration(self, product_id, task_id, **kwargs):
                previous = await ingestion.begin_product_integration(product_id, task_id, **kwargs)
                assert_started(previous)
                tasks.cancel(task_id)
                return previous
            async def restore_product_integration(self, *args):
                await ingestion.restore_product_integration(*args)
        class Adapter:
            async def discover_documents(self, company, products):
                raise AssertionError('已取消任务不应请求官网')
        await CompanyDocumentProcessor(test_crawl_url(), Adapter(), Ingestion(), self.review).process(self.task_id)
        self.assertEqual(self.tasks.get(self.task_id)['status'], 'cancelled')
        self.pc.execute('SELECT integration_status,integration_status_reason,integration_last_task_id FROM product WHERE id=%s', (self.product_id,))
        self.assertEqual(self.pc.fetchone(), {'integration_status': 'failed', 'integration_status_reason': '旧失败', 'integration_last_task_id': older_task_id})

    async def test_discovered_pdf_is_saved_and_missing_types_are_recorded(self):
        candidate = self.candidate
        class Adapter:
            async def discover_documents(self, company, products):
                return {'candidates': [candidate], 'searchedPages': ['https://example.test/list'], 'pageFailures': []}
        processor = CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review)
        await processor.process(self.task_id)
        task = self.tasks.get(self.task_id)
        self.assertEqual((task['status'], task['readCount'], task['uniqueCount']), ('completed', 1, 1))
        self.assertEqual(task['units'][0]['state'], 'completed')
        self.assertEqual(task['scope']['searchedPages'], ['https://example.test/list'])
        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.product_id)
        self.assertEqual(detail['integrationStatus'], 'partial_failed')
        self.assertEqual([material['status'] for material in detail['materials']], ['downloaded','not_found','not_found','not_found'])
        self.cc.execute("SELECT COUNT(*) AS n FROM review_item WHERE task_id=%s AND type='document_attribution'", (self.task_id,))
        self.assertEqual(self.cc.fetchone()['n'], 0)

    async def test_detail_reads_four_association_and_official_outcomes_after_collection(self):
        from fastapi.testclient import TestClient
        from baoxian_api.app import create_app

        evidence = {'disclosures': {
            'clause': {'status': 'not_disclosed'},
            'rate_table': {'status': 'disclosed'},
            'cash_value_table': {'status': 'not_disclosed'},
            'prospectus': {'status': 'unknown', 'reason': 'field_missing'},
        }}
        self.pc.execute(
            "INSERT INTO product_index_record (product_id,company_id,source_key,association_record_id,name,normalized_name,"
            "sales_status,status_fetched_at,source_url,category_code,category_name,detail_evidence) "
            "VALUES (%s,%s,%s,%s,%s,%s,'on_sale',UTC_TIMESTAMP(),'https://example.test/index','test','测试',%s)",
            (self.product_id, self.company_id, self.name, self.name, self.name, self.name, json.dumps(evidence)),
        )
        missing_pdf = {**self.candidate, 'type': 'prospectus', 'downloadUrl': 'https://example.test/missing.pdf'}
        candidates = [self.candidate, missing_pdf]
        download_success = self.ingestion.download

        async def download(url, **kwargs):
            if url == missing_pdf['downloadUrl']:
                return {'ok': False, 'reason': 'http', 'message': 'HTTP 503'}
            return await download_success(url, **kwargs)

        class Adapter:
            async def discover_documents(self, company, products):
                return {'candidates': candidates, 'searchedPages': ['https://example.test/list'], 'pageFailures': []}

        self.ingestion.download = download
        await CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review).process(self.task_id)
        products = MySQLProductService(test_database_url(), test_crawl_url())
        with TestClient(create_app(internal_api_token='token', product_service=products)) as client:
            response = client.get(f'/api/products/{self.product_id}', headers={'Authorization': 'Bearer token'})
        self.assertEqual(response.status_code, 200)
        detail = response.json()
        self.assertEqual([
            (row['type'], row['associationDisclosure']['status'], row['officialResult']['status'])
            for row in detail['materials']
        ], [
            ('clause', 'not_disclosed', 'downloaded'),
            ('rate_table', 'disclosed', 'disclosed_not_found'),
            ('cash_value_table', 'not_disclosed', 'not_provided'),
            ('prospectus', 'unknown', 'download_failed'),
        ])
        self.assertEqual(detail['materials'][3]['officialResult']['reason'], 'http: HTTP 503')
        self.assertEqual(detail['materials'][3]['officialResult']['taskId'], self.task_id)
        self.assertEqual([source['type'] for source in detail['sources']], ['clause'])

    async def test_first_directory_page_failure_is_reported_on_product_and_task(self):
        class Adapter:
            async def discover_documents(self, company, products): raise RuntimeError('目录超时')
        with self.assertRaisesRegex(RuntimeError, '目录超时'):
            await CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review).process(self.task_id)
        task = self.tasks.get(self.task_id)
        self.assertEqual((task['status'], task['units'][0]['state']), ('failed', 'failed'))
        self.assertIn('目录超时', task['units'][0]['lastError'])
        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.product_id)
        self.assertEqual((detail['integrationStatus'], detail['integrationStatusReason']), ('failed', '目录超时'))

    async def test_historical_disclosure_pdf_is_not_linked_as_current(self):
        candidate = {**self.candidate, 'versionStatus': 'historical'}
        class Adapter:
            async def discover_documents(self, company, products):
                return {'candidates': [candidate], 'searchedPages': [candidate['sourcePageUrl']], 'pageFailures': []}
        await CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review).process(self.task_id)
        self.pc.execute('SELECT type,link_status FROM document WHERE product_id=%s', (self.product_id,))
        self.assertEqual(self.pc.fetchall(), [{'type': 'clause', 'link_status': 'historical'}])
        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.product_id)
        self.assertEqual(detail['sources'], [])
        self.assertEqual(detail['materials'][0]['officialResult'],
                         {'status': 'downloaded', 'reason': '已获取历史版本', 'taskId': self.task_id})

    async def test_unassigned_pdf_creates_review_without_guessing_owner(self):
        candidate = {**self.candidate, 'productIds': []}
        class Adapter:
            async def discover_documents(self, company, products):
                return {'candidates': [candidate], 'searchedPages': [candidate['sourcePageUrl']], 'pageFailures': []}
        await CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review).process(self.task_id)
        self.cc.execute("SELECT payload FROM review_item WHERE task_id=%s AND type='document_attribution'", (self.task_id,))
        row = self.cc.fetchone()
        self.assertIsNotNone(row)
        payload = json.loads(row['payload'])
        self.assertEqual(payload['candidate']['productIds'], [])
        self.pc.execute('SELECT product_id FROM document WHERE download_url=%s', (candidate['downloadUrl'],))
        self.assertIsNone(self.pc.fetchone()['product_id'])

    async def test_page_failure_does_not_mark_unsearched_materials_not_found(self):
        class Adapter:
            async def discover_documents(self, company, products):
                return {'candidates': [], 'searchedPages': ['https://example.test/'], 'pageFailures': [{'url': 'https://example.test/page2', 'message': '读取失败'}]}
        await CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review).process(self.task_id)
        task = self.tasks.get(self.task_id)
        self.assertEqual((task['status'], task['units'][0]['state']), ('partial_failed', 'failed'))
        self.assertIn('page2', task['units'][0]['lastError'])
        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.product_id)
        self.assertEqual(detail['integrationStatus'], 'partial_failed')
        self.assertEqual([row['officialResult']['status'] for row in detail['materials']], ['search_failed'] * 4)
        self.assertTrue(all('page2' in row['officialResult']['reason'] for row in detail['materials']))

    async def test_complete_empty_search_replaces_prior_download_failure_with_not_found(self):
        class Adapter:
            async def discover_documents(self, company, products):
                return {'candidates': [], 'searchedPages': ['https://example.test/list'], 'pageFailures': []}
        for previous_task in (None, self.task_id):
            with self.subTest(previous_task=previous_task):
                self.cc.execute('DELETE FROM product_document_status WHERE product_id=%s', (self.product_id,))
                self.cc.execute("INSERT INTO product_document_status (product_id,type,status,reason,task_id) VALUES (%s,'clause','download_failed','上次下载失败',%s)", (self.product_id, previous_task))
                self.cc.execute("UPDATE crawl_task SET status='queued' WHERE id=%s", (self.task_id,))
                await CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review).process(self.task_id)
                self.cc.execute("SELECT status,reason,task_id FROM product_document_status WHERE product_id=%s AND type='clause'", (self.product_id,))
                self.assertEqual(self.cc.fetchone(), {'status': 'not_found', 'reason': None, 'task_id': self.task_id})
                detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.product_id)
                self.assertEqual(next(item['status'] for item in detail['materials'] if item['type'] == 'clause'), 'not_found')
                self.assertEqual(self.tasks.get(self.task_id)['status'], 'completed')

    async def test_cancel_during_postprocessing_does_not_complete_task_unit(self):
        tasks, ingestion = self.tasks, self.ingestion
        class Adapter:
            async def discover_documents(self, company, products):
                return {'candidates': [], 'searchedPages': ['https://example.test/list'], 'pageFailures': []}
        class CancelAfterNotFound:
            def __init__(self): self.cancelled = False
            def __getattr__(self, name): return getattr(ingestion, name)
            async def mark_not_found(self, product_id, kind, task_id=None, **kwargs):
                await ingestion.mark_not_found(product_id, kind, task_id, **kwargs)
                if not self.cancelled:
                    self.cancelled = True
                    tasks.cancel(task_id)
        await CompanyDocumentProcessor(test_crawl_url(), Adapter(), CancelAfterNotFound(), self.review).process(self.task_id)
        task = self.tasks.get(self.task_id)
        self.assertEqual(task['status'], 'cancelled')
        self.assertTrue(all(unit['state'] != 'completed' for unit in task['units']))

    async def test_cancellation_during_discovery_stops_before_download(self):
        started = asyncio.Event()
        class Adapter:
            async def discover_documents(self, company, products):
                started.set()
                await asyncio.Event().wait()
        worker = CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review)
        running = asyncio.create_task(worker.process(self.task_id))
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            self.tasks.cancel(self.task_id)
            await asyncio.wait_for(running, timeout=3)
            self.assertEqual(self.tasks.get(self.task_id)['status'], 'cancelled')
            self.pc.execute('SELECT COUNT(*) AS n FROM document WHERE product_id=%s', (self.product_id,))
            self.assertEqual(self.pc.fetchone()['n'], 0)
        finally:
            if not running.done():
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)

    async def test_cancel_after_worker_exit_restores_persisted_previous_status(self):
        older_task_id = self.task_id - 1
        self.pc.execute("UPDATE product SET integration_status='failed',integration_status_reason='旧失败',integration_last_task_id=%s WHERE id=%s", (older_task_id, self.product_id))
        self.assertIsNotNone(await self.ingestion.begin_product_integration(self.product_id, self.task_id))
        self.assertNotIn('_integrationBefore', self.tasks.get(self.task_id)['scope'])
        service = MySQLTaskService(test_crawl_url(), product_database_url=test_database_url())
        from baoxian_api.app import create_app
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(internal_api_token='token', task_service=service)), base_url='http://test') as client:
            response = await client.post(f'/api/crawl-tasks/{self.task_id}/cancel', headers={'Authorization': 'Bearer token'})
        self.assertEqual(response.status_code, 200)
        self.pc.execute('SELECT integration_status,integration_status_reason,integration_last_task_id FROM product WHERE id=%s', (self.product_id,))
        self.assertEqual(self.pc.fetchone(), {'integration_status': 'failed', 'integration_status_reason': '旧失败', 'integration_last_task_id': older_task_id})
        self.assertEqual(service.get(self.task_id)['status'], 'cancelled')

    async def test_cancel_rollback_preserves_task_and_product_when_restore_fails(self):
        await self.ingestion.begin_product_integration(self.product_id, self.task_id)
        service = MySQLTaskService(test_crawl_url(), product_database_url=test_database_url())
        original_connect = service._connect
        class Cursor:
            def __init__(self, inner): self.inner = inner
            def __enter__(self): self.inner.__enter__(); return self
            def __exit__(self, *args): return self.inner.__exit__(*args)
            def __getattr__(self, name): return getattr(self.inner, name)
            def execute(self, sql, args=None):
                if sql.startswith('UPDATE `') and '.product SET integration_status=' in sql:
                    raise RuntimeError('restore failed')
                return self.inner.execute(sql, args)
        class Connection:
            def __init__(self, inner): self.inner = inner
            def __enter__(self): self.inner.__enter__(); return self
            def __exit__(self, *args): return self.inner.__exit__(*args)
            def __getattr__(self, name): return getattr(self.inner, name)
            def cursor(self): return Cursor(self.inner.cursor())
        with patch.object(service, '_connect', side_effect=lambda: Connection(original_connect())):
            with self.assertRaisesRegex(RuntimeError, 'restore failed'):
                service.cancel(self.task_id)
        self.assertEqual(service.get(self.task_id)['status'], 'queued')
        self.pc.execute('SELECT integration_status,integration_last_task_id FROM product WHERE id=%s', (self.product_id,))
        self.assertEqual(self.pc.fetchone(), {'integration_status': 'running', 'integration_last_task_id': self.task_id})

    async def test_cancel_after_worker_exit_preserves_other_task_status(self):
        await self.ingestion.begin_product_integration(self.product_id, self.task_id)
        newer_task_id = self.task_id + 1
        self.pc.execute("UPDATE product SET integration_status='running',integration_last_task_id=%s WHERE id=%s", (newer_task_id, self.product_id))
        service = MySQLTaskService(test_crawl_url(), product_database_url=test_database_url())
        service.cancel(self.task_id)
        self.pc.execute('SELECT integration_status,integration_last_task_id FROM product WHERE id=%s', (self.product_id,))
        self.assertEqual(self.pc.fetchone(), {'integration_status': 'running', 'integration_last_task_id': newer_task_id})

    async def test_cancellation_restores_previous_product_status(self):
        older_task_id = self.task_id - 1
        self.pc.execute("UPDATE product SET integration_status='failed',integration_status_reason='旧失败',integration_last_task_id=%s WHERE id=%s", (older_task_id, self.product_id))
        started = asyncio.Event()
        class Adapter:
            async def discover_documents(self, company, products):
                started.set()
                await asyncio.Event().wait()
        worker = CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review)
        running = asyncio.create_task(worker.process(self.task_id))
        try:
            await asyncio.wait_for(started.wait(), 3)
            self.tasks.cancel(self.task_id)
            await asyncio.wait_for(running, 3)
            self.pc.execute('SELECT integration_status,integration_status_reason,integration_last_task_id FROM product WHERE id=%s', (self.product_id,))
            self.assertEqual(self.pc.fetchone(), {'integration_status': 'failed', 'integration_status_reason': '旧失败', 'integration_last_task_id': older_task_id})
        finally:
            if not running.done():
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)

    async def test_cancellation_does_not_overwrite_newer_product_status(self):
        started = asyncio.Event()
        class Adapter:
            async def discover_documents(self, company, products):
                started.set()
                await asyncio.Event().wait()
        worker = CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review)
        running = asyncio.create_task(worker.process(self.task_id))
        try:
            await asyncio.wait_for(started.wait(), 3)
            newer_task_id = self.task_id + 1
            self.pc.execute("UPDATE product SET integration_status='running',integration_last_task_id=%s WHERE id=%s", (newer_task_id, self.product_id))
            self.tasks.cancel(self.task_id)
            await asyncio.wait_for(running, 3)
            self.pc.execute('SELECT integration_status,integration_last_task_id FROM product WHERE id=%s', (self.product_id,))
            self.assertEqual(self.pc.fetchone(), {'integration_status': 'running', 'integration_last_task_id': newer_task_id})
        finally:
            if not running.done():
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)

    async def test_http_adapter_processor_and_ingestion_work_together(self):
        html = f'<table><tr><td>{self.name}</td><td><a href="/{self.name}.pdf">条款</a></td></tr></table>'
        waits = []
        async def wait(host, interval): waits.append((host, interval))
        def respond(request):
            if request.url.path == '/':
                return httpx.Response(200, text='<a href="/catalog">产品基本信息</a>')
            self.assertEqual(request.url.path, '/catalog')
            return httpx.Response(200, text=html)

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            gateway = CompanyHttpGateway(client, lambda: {'retryAttempts': 1, 'domainIntervalMs': 100, 'requestTimeoutMs': 3000}, wait)
            adapter = CompanyAdapter('generic', gateway)
            await CompanyDocumentProcessor(test_crawl_url(), adapter, self.ingestion, self.review).process(self.task_id)
        self.assertEqual(waits, [('example.test', 100), ('example.test', 100)])
        task = self.tasks.get(self.task_id)
        self.assertEqual((task['status'], task['readCount']), ('completed', 1))
        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.product_id)
        self.assertEqual(detail['materials'][0]['status'], 'downloaded')
        self.assertEqual(detail['sources'][0]['downloadUrl'], self.candidate['downloadUrl'])

    async def test_download_failure_marks_product_and_task_failed(self):
        async def download(url, **kwargs): return {'ok': False, 'reason': 'http', 'message': 'HTTP 404'}
        self.ingestion.download = download
        candidate = self.candidate
        class Adapter:
            async def discover_documents(self, company, products):
                return {'candidates': [candidate], 'searchedPages': [candidate['sourcePageUrl']], 'pageFailures': []}
        await CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review).process(self.task_id)
        task = self.tasks.get(self.task_id)
        self.assertEqual((task['status'], task['units'][0]['state']), ('failed', 'failed'))
        self.assertIn('HTTP 404', task['units'][0]['lastError'])
        self.cc.execute('SELECT status FROM product_document_status WHERE product_id=%s AND type=%s', (self.product_id, 'clause'))
        self.assertEqual(self.cc.fetchone()['status'], 'download_failed')
        detail = MySQLProductService(test_database_url(), test_crawl_url()).get(self.product_id)
        self.assertEqual(detail['integrationStatus'], 'failed')

    async def test_shared_candidate_links_multiple_products(self):
        second_name = self.name + '-2'
        self.pc.execute("INSERT INTO product (company_id,name,normalized_name,sales_status,status_fetched_at,source_url,category_code,category_name) VALUES (%s,%s,%s,'on_sale',UTC_TIMESTAMP(),'https://example.test','test','测试')", (self.company_id, second_name, second_name))
        second_id = self.pc.lastrowid
        self.scope['products'].append({'id': second_id, 'name': second_name})
        self.cc.execute('UPDATE crawl_task SET scope=%s WHERE id=%s', (json.dumps(self.scope), self.task_id))
        self.cc.execute("INSERT INTO crawl_task_unit (task_id,unit_key,page,state) VALUES (%s,%s,1,'pending')", (self.task_id, f'company:{self.company_id}:product:{second_id}'))
        candidate = {**self.candidate, 'productIds': [self.product_id, second_id], 'shared': True}
        class Adapter:
            async def discover_documents(self, company, products):
                return {'candidates': [candidate], 'searchedPages': [candidate['sourcePageUrl']], 'pageFailures': []}
        try:
            await CompanyDocumentProcessor(test_crawl_url(), Adapter(), self.ingestion, self.review).process(self.task_id)
            self.assertEqual(self.tasks.get(self.task_id)['status'], 'completed')
            self.pc.execute('SELECT product_id,storage_key FROM document WHERE product_id IN (%s,%s) ORDER BY product_id', (self.product_id, second_id))
            docs = self.pc.fetchall()
            self.assertEqual([row['product_id'] for row in docs], [self.product_id, second_id])
            self.assertEqual(len({row['storage_key'] for row in docs}), 1)
        finally:
            self.cc.execute('DELETE FROM product_document_status WHERE product_id=%s', (second_id,))
            self.pc.execute('DELETE FROM document WHERE product_id=%s', (second_id,))
            self.pc.execute('DELETE FROM product WHERE id=%s', (second_id,))

    async def _check_registered_company_chain(self, site, payload, expected_host):
        registration = AIA_REGISTRATION if expected_host == 'cws.aia.com.cn' else CHINALIFE_REGISTRATION
        self.scope['company']['officialSiteUrl'] = site
        self.cc.execute('UPDATE crawl_task SET scope=%s WHERE id=%s', (json.dumps(self.scope), self.task_id))
        requested = []
        def respond(request):
            requested.append(request)
            if request.url.host == 'cws.aia.com.cn' and json.loads(request.content)['status'] != '在售':
                return httpx.Response(200, json={'success': True, 'product_publish': {'totalPage': 0, 'records': []}})
            if request.url.params.get('type') == '2':
                return httpx.Response(200, json={'count': 0, 'list': []})
            return httpx.Response(200, json=payload)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            queue_name = 'python-tdd-' + uuid4().hex
            queue = Queue(queue_name, {'connection': test_redis_url()})
            with patch('baoxian_api.company_registry.REGISTRATIONS', (replace(registration, legal_name=self.name),)):
                runtime = await create_runtime({'DATABASE_URL': test_database_url(), 'CRAWL_DATABASE_URL': test_crawl_url(), 'REDIS_URL': test_redis_url(), 'CRAWL_QUEUE_NAME': queue_name}, client=client, storage=MemoryStorage(), download=self.ingestion.download, enable_refresh=False, enable_recovery=False)
            try:
                await queue.add('association_index', {'taskId': self.task_id})
                async def wait_until_done():
                    while True:
                        task = await asyncio.to_thread(self.tasks.get, self.task_id)
                        if task['status'] in ('completed', 'failed', 'partial_failed', 'cancelled'):
                            return
                        await asyncio.sleep(.05)
                await asyncio.wait_for(wait_until_done(), timeout=10)
            finally:
                await runtime.close()
                await queue.obliterate(force=True)
                await queue.close()
        self.assertEqual([request.url.host for request in requested],
                         [expected_host] * 2)
        task = self.tasks.get(self.task_id)
        self.assertEqual((task['status'], task['readCount'], task['units'][0]['state']), ('completed', 1, 'completed'))
        self.pc.execute('SELECT type FROM document WHERE product_id=%s', (self.product_id,))
        self.assertEqual([row['type'] for row in self.pc.fetchall()], ['clause'])
        self.cc.execute('SELECT snapshot_kind FROM document_snapshot WHERE task_id=%s', (self.task_id,))
        self.assertEqual(self.cc.fetchone()['snapshot_kind'], 'api_response')
        self.cc.execute("SELECT status FROM product_document_status WHERE product_id=%s AND type='clause'", (self.product_id,))
        self.assertEqual(self.cc.fetchone()['status'], 'downloaded')

    async def test_aia_registry_through_document_ingestion(self):
        payload = {'success': True, 'product_publish': {'totalPage': 1, 'records': [{'productName': self.name, 'productItem': 'terms/example'}]}}
        await self._check_registered_company_chain('https://www.aia.com.cn', payload, 'cws.aia.com.cn')

    async def test_chinalife_registry_through_document_ingestion(self):
        payload = {'count': 1, 'list': [china_product(self.name, '/example.pdf')]}
        await self._check_registered_company_chain('https://www.e-chinalife.com', payload, 'www.e-chinalife.com')
