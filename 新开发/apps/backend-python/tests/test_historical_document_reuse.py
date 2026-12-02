"""Historical references must not withdraw an identical current original."""
import asyncio
import hashlib
import html
import json
import unittest
from uuid import uuid4

import test_document_ingestion as ingestion_tests
from test_company_api import test_database_url
from test_product_api import test_crawl_url
from test_storage import minio_settings

from baoxian_api.document_ingestion import DocumentIngestionService
from baoxian_api.documents import DocumentService
from baoxian_api.products import MySQLProductService
from baoxian_api.review_reporter import MySQLReviewReporter
from baoxian_api.storage import MinioStorage


class HistoricalDocumentReuseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await ingestion_tests.DocumentIngestionTests.asyncSetUp(self)
        self.addAsyncCleanup(ingestion_tests.DocumentIngestionTests.asyncTearDown, self)
        env = minio_settings()
        self.bucket = 'python-tdd-' + uuid4().hex
        self.storage = MinioStorage(
            env.get('MINIO_ENDPOINT', '127.0.0.1'), int(env.get('MINIO_PORT', '9000')),
            env.get('MINIO_USE_SSL') == 'true', env['MINIO_ACCESS_KEY'],
            env['MINIO_SECRET_KEY'], self.bucket,
        )
        self.addAsyncCleanup(self._remove_bucket)
        self.service = DocumentIngestionService(
            test_database_url(), test_crawl_url(), self.storage, self.service.download,
        )
        self.documents = DocumentService(test_database_url(), test_crawl_url(), self.storage)

    async def _remove_bucket(self):
        def cleanup():
            if self.storage.client.bucket_exists(self.bucket):
                for obj in self.storage.client.list_objects(self.bucket, recursive=True):
                    self.storage.client.remove_object(self.bucket, obj.object_name)
                self.storage.client.remove_bucket(self.bucket)
        await asyncio.to_thread(cleanup)

    async def _ingest(self, candidate, *, linked=True):
        return await self.service.ingest_candidate(
            self.company_id, candidate, product_id=self.product_id if linked else None,
            task_id=self.task_id,
        )

    def _detail(self):
        return MySQLProductService(test_database_url(), test_crawl_url()).get(self.product_id)

    def _history_candidate(self):
        return {
            **self.candidate, 'versionStatus': 'historical',
            'officialProductUrl': 'https://example.test/history/product',
            'downloadUrl': self.candidate['downloadUrl'] + '?history=1',
            'snapshotHtml': '<html>历史披露引用</html>',
            'matchEvidence': {'rowKey': 'historical-child', 'parentRowKey': 'current-parent',
                              'versionStatus': 'historical'},
        }

    async def _assert_current_and_sources(self, current, historical, candidate):
        detail = self._detail()
        self.assertEqual([row['documentId'] for row in detail['sources']], [current['documentId']])
        self.assertEqual(detail['history'], [])
        self.assertEqual(detail['officialProductUrl'], self.candidate['officialProductUrl'])
        self.assertEqual(detail['materials'][0]['status'], 'downloaded')
        self.assertEqual(historical['versionStatus'], 'current')
        sources = await self.documents.list_sources(current['documentId'])
        self.assertIn(current['sourceId'], [row['id'] for row in sources])
        copied = [row for row in sources if row['downloadUrl'] == candidate['downloadUrl']]
        self.assertTrue(copied)
        snapshot = await self.documents.get_snapshot(copied[0]['id'])
        self.assertIn(candidate['snapshotHtml'], snapshot)
        self.assertIn(html.escape(json.dumps(candidate['matchEvidence'], ensure_ascii=False, sort_keys=True)), snapshot)
        body = (await self.documents.get_file(current['documentId']))['body']
        self.assertEqual(body, b'%PDF-example')
        self.assertEqual(hashlib.sha256(body).hexdigest(), current['sha256'])
        self.pc.execute('SELECT COUNT(*) AS count FROM document WHERE product_id=%s', (self.product_id,))
        self.assertEqual(self.pc.fetchone()['count'], 1)

    async def test_automatic_identical_history_retains_current_and_real_storage_evidence(self):
        current = await self._ingest(self.candidate)
        candidate = self._history_candidate()
        for _ in range(2):
            historical = await self._ingest(candidate)
            self.assertEqual(historical['documentId'], current['documentId'])
            self.assertNotEqual(historical['sourceId'], current['sourceId'])
            await self._assert_current_and_sources(current, historical, candidate)

    async def test_shared_identical_history_copies_evidence_to_current(self):
        current = await self._ingest(self.candidate)
        candidate = {**self._history_candidate(), 'shared': True, 'productIds': []}
        retained = await self._ingest(candidate, linked=False)
        try:
            self.assertNotEqual(retained['documentId'], current['documentId'])
            status = await self.service.link_to_product(
                self.product_id, retained['documentId'], retained['sourceId'], candidate,
                task_id=self.task_id,
            )
            await self._assert_current_and_sources(current, {**retained, 'versionStatus': status}, candidate)
            self.assertEqual((await self.documents.get_file(retained['documentId']))['body'], b'%PDF-example')
        finally:
            self.pc.execute('DELETE FROM document WHERE id=%s AND product_id IS NULL', (retained['documentId'],))

    async def test_different_hash_history_stays_historical(self):
        current = await self._ingest(self.candidate)
        async def download(url, **kwargs):
            return {'ok': True, 'body': b'%PDF-history', 'contentType': 'application/pdf'}
        self.service.download = download
        historical = await self._ingest(self._history_candidate())
        self.assertEqual(historical['versionStatus'], 'historical')
        detail = self._detail()
        self.assertEqual([row['documentId'] for row in detail['sources']], [current['documentId']])
        self.assertEqual([row['documentId'] for row in detail['history']], [historical['documentId']])
        self.assertEqual((await self.documents.get_file(historical['documentId']))['body'], b'%PDF-history')

    async def test_manual_explicit_history_keeps_existing_current(self):
        current = await self._ingest(self.candidate)
        candidate = self._history_candidate()
        retained = await self._ingest(candidate, linked=False)
        try:
            reporter = MySQLReviewReporter(test_crawl_url(), test_database_url())
            item = reporter.record_document_attribution(
                self.task_id, candidate, retained['documentId'], retained['sourceId'],
            )
            reporter.resolve(item['id'], {'action': 'assign', 'productId': self.product_id})
            self.assertEqual([row['documentId'] for row in self._detail()['sources']], [current['documentId']])
            self.assertEqual(self._detail()['history'], [])
        finally:
            self.pc.execute('DELETE FROM document WHERE id=%s AND product_id IS NULL', (retained['documentId'],))
