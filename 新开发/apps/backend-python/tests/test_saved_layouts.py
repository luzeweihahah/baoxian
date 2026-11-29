import hashlib
from dataclasses import replace
from io import BytesIO
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from pypdf import PdfReader, PdfWriter
from PIL import Image

from baoxian_api.app import create_app
from baoxian_api.documents import DocumentService
from test_numeric_pdf_layout import scanned_tables, table_pdf


class MemoryStorage:
    def __init__(self):
        self.objects = {}
        self.reads = []
        self.reject_type = None

    async def exists(self, key):
        return key in self.objects

    async def get(self, key):
        self.reads.append(key)
        return {'body': self.objects[key]}

    async def put(self, key, body, content_type):
        if self.reject_type and f'/{self.reject_type}/' in key:
            raise OSError('storage write failed')
        self.objects[key] = body

    async def put_if_absent(self, key, body, content_type):
        if key in self.objects:
            return False
        await self.put(key, body, content_type)
        return True


class SavedLayoutsTests(unittest.TestCase):
    def setUp(self):
        self.storage = MemoryStorage()
        self.body = table_pdf()
        digest = hashlib.sha256(self.body).hexdigest()
        self.rows = [
            dict(id=index, type=kind, mime_type='application/pdf', sha256=digest,
                 storage_key=f'documents/{index}.pdf')
            for index, kind in enumerate(('clause', 'rate_table', 'cash_value_table', 'prospectus'), 1)
        ]
        for row in self.rows:
            self.storage.objects[row['storage_key']] = self.body
        self.service = DocumentService('mysql://localhost/product', 'mysql://localhost/crawl', self.storage)
        self.auth = {'Authorization': 'Bearer test-token'}
        self.batch = '/api/products/12/parsed-layouts'

        def query(_, sql, args):
            if 'LEFT JOIN document' in sql:
                self.assertIn("d.link_status='current' AND d.mime_type='application/pdf'", sql)
                if args[-1] == 12:
                    return self.rows
                return [{'id': None}] if args[-1] == 13 else []
            return [row for row in self.rows if row['id'] == args[0]]

        query_patch = patch.object(self.service, '_query', side_effect=query)
        self.addCleanup(query_patch.stop)
        query_patch.start()
        self.client = self.enterContext(TestClient(create_app(internal_api_token='test-token', document_service=self.service)))

    def test_batch_persists_four_layouts_and_reuses_them(self):
        self.assertEqual(self.client.post(self.batch).status_code, 401)
        self.assertEqual(self.client.get(self.batch, headers=self.auth).json(), {'items': []})
        self.assertEqual(self.client.get('/api/documents/2/saved-layout', headers=self.auth).status_code, 404)
        first = self.client.post(self.batch, headers=self.auth)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual([item['state'] for item in first.json()['items']], ['saved'] * 4)
        self.assertEqual(len(self.client.get(self.batch, headers=self.auth).json()['items']), 4)
        self.assertEqual(len(self.storage.reads), 4)

        for row in self.rows:
            path = f'/api/documents/{row["id"]}/saved-layout'
            stored = self.client.get(path, headers=self.auth)
            key = f'layouts/v1/{row["id"]}/{row["type"]}/{row["sha256"]}.json'
            self.assertEqual(stored.status_code, 200)
            self.assertEqual(stored.content, self.storage.objects[key])
            self.assertEqual(stored.json()['source_sha256'], row['sha256'])
            is_numeric = row['type'] in ('rate_table', 'cash_value_table')
            self.assertEqual(stored.json()['schema'], 'mapping-input-v1' if is_numeric else 'document-content-v1')
            if is_numeric:
                self.assertEqual(stored.json()['tables'][0]['grid'][0], [['Amount', 1, 2], -1])
        replay = self.client.post(self.batch, headers=self.auth)
        self.assertEqual([item['state'] for item in replay.json()['items']], ['reused'] * 4)
        self.assertEqual(sum(key.startswith('documents/') for key in self.storage.reads), 4)

    def test_batch_continues_after_parse_and_object_write_failures(self):
        self.rows[0]['sha256'] = '0' * 64
        self.storage.reject_type = 'cash_value_table'
        with self.assertLogs('baoxian_api.documents', level='ERROR'):
            response = self.client.post(self.batch, headers=self.auth)
        items = response.json()['items']
        self.assertEqual([item['state'] for item in items], ['failed', 'saved', 'failed', 'saved'])
        self.assertEqual(items[0]['reason'], 'file_hash_mismatch')
        self.assertEqual([item['documentId'] for item in self.client.get(self.batch, headers=self.auth).json()['items']], [2, 4])

        self.storage.reject_type = None
        saved = self.client.post('/api/documents/3/saved-layout', headers=self.auth)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.storage.objects[self.rows[2]['storage_key']] = b'invalid'
        self.assertEqual(self.client.post('/api/documents/3/saved-layout?force=true', headers=self.auth).status_code, 422)
        self.assertEqual(self.client.get('/api/documents/3/saved-layout', headers=self.auth).content, saved.content)

    def test_empty_product_and_missing_product_have_distinct_results(self):
        self.assertEqual(self.client.post('/api/products/13/parsed-layouts', headers=self.auth).json(), {'items': []})
        self.assertEqual(self.client.post('/api/products/14/parsed-layouts', headers=self.auth).status_code, 404)

    def test_ocr_failure_does_not_save_or_replace_numeric_layout(self):
        row = self.rows[1]
        path = '/api/documents/2/saved-layout'
        scanned = scanned_tables(grid=False)
        row.update(sha256=hashlib.sha256(scanned).hexdigest())
        self.storage.objects[row['storage_key']] = scanned
        with patch('baoxian_api.numeric_pdf.ocr.get_engine', side_effect=RuntimeError('ocr_model_missing: local')):
            failed = self.client.post(path, headers=self.auth)
        self.assertEqual(failed.status_code, 422, failed.text)
        self.assertEqual(failed.json()['reason'], 'ocr_model_missing')
        self.assertEqual(self.client.get(path, headers=self.auth).status_code, 404)

        writer = PdfWriter()
        for source in (table_pdf(), scanned):
            writer.add_page(PdfReader(BytesIO(source)).pages[0])
        output = BytesIO()
        writer.write(output)
        body = output.getvalue()
        row.update(sha256=hashlib.sha256(body).hexdigest())
        self.storage.objects[row['storage_key']] = body
        key = f'layouts/v1/2/rate_table/{row["sha256"]}.json'
        with patch('baoxian_api.numeric_pdf.ocr.get_engine', side_effect=RuntimeError('ocr_model_missing: local')):
            partial = self.client.post(path, headers=self.auth)
            self.assertEqual(partial.status_code, 200, partial.text)
            self.assertEqual(partial.json()['status'], 'partial')
            self.assertEqual([page['status'] for page in partial.json()['pages']], ['completed', 'needs_ocr'])
            for prior in (b'{"status":"completed_with_warnings","tables":[]}', partial.content):
                with self.subTest(prior_status=prior[:80]):
                    self.storage.objects[key] = prior
                    failed = self.client.post(f'{path}?force=true', headers=self.auth)
                    self.assertEqual(failed.status_code, 422, failed.text)
                    self.assertEqual(self.client.get(path, headers=self.auth).content, prior)


class AssociationSavedLayoutsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from baoxian_api.association_layouts import AttachmentPage, RetainedAttachment

        image = BytesIO()
        Image.new('RGB', (36, 48), color='white').save(image, 'PNG')
        data = image.getvalue()
        self.page = AttachmentPage(1, hashlib.sha256(data).hexdigest(), data)
        self.attachment = RetainedAttachment('source-record', 'retained.PDF', 'clause', 1, (self.page,))
        self.storage = MemoryStorage()
        self.service = DocumentService('mysql://localhost/product', 'mysql://localhost/crawl', self.storage)

    async def test_complete_layout_is_bound_to_verified_ordered_pixels_and_reused(self):
        response = {
            'schema': 'document-content-v1', 'status': 'completed_with_warnings',
            'pages': [{'page_number': 1, 'status': 'completed', 'width': 18, 'height': 24}],
            'review_reasons': ['ocr_low_confidence'],
        }
        with patch('baoxian_api.association_layouts._parse_text_layout',
                   side_effect=lambda body, _, kind, digest: {
                       **response, 'source_sha256': digest, 'document_type': kind,
                   }) as parser:
            first, = await self.service.parse_association_attachments([self.attachment])
            again, = await self.service.parse_association_attachments([self.attachment])
        self.assertEqual(parser.call_count, 1)
        self.assertEqual(first['state'], 'saved')
        self.assertEqual(again, {**first, 'state': 'reused'})
        self.assertEqual(first['processed_pages'], [1])
        self.assertTrue(first['review_required'])
        saved = await self.service.get_association_layout(first['evidence_key'])
        self.assertEqual(saved['layout']['schema'], 'document-content-v1')
        self.assertEqual(saved['evidence']['pages'][0]['sha256'], self.page.sha256)
        self.assertEqual(saved['evidence']['pages'][0]['image_size'], [36, 48])
        self.assertEqual(saved['evidence']['pages'][0]['layout_page'], 1)
        self.assertEqual(saved['evidence']['pages'][0]['layout_size'], [18, 24])
        self.assertEqual(saved['evidence']['covered_pages'], 1)
        self.storage.objects[first['layout_key']] = b'{}'
        with self.assertRaisesRegex(ValueError, 'layout_hash_mismatch'):
            await self.service.get_association_layout(first['evidence_key'])

    async def test_invalid_input_fails_before_writes_and_continues_to_missing_page_review(self):
        invalid = replace(self.attachment, pages=(replace(self.page, sha256='0' * 64),))
        reversed_pages = replace(self.attachment, expected_pages=2,
                                 pages=(replace(self.page, number=2), self.page))
        missing = replace(self.attachment, expected_pages=3, pages=(replace(self.page, number=2),))
        layout = {'schema': 'document-content-v1', 'status': 'completed',
                  'pages': [{'page_number': 1, 'status': 'needs_ocr'},
                            {'page_number': 2, 'status': 'completed', 'width': 18, 'height': 24}]}
        with patch('baoxian_api.association_layouts._parse_text_layout',
                   side_effect=lambda body, _, kind, digest: {
                       **layout, 'source_sha256': digest, 'document_type': kind,
                   }) as parser:
            bad_hash, bad_order, partial = await self.service.parse_association_attachments(
                [invalid, reversed_pages, missing])
            retry, = await self.service.parse_association_attachments([missing])
        self.assertEqual(parser.call_count, 1)
        self.assertEqual([bad_hash['reason'], bad_order['reason']], ['image_hash_mismatch', 'invalid_page_order'])
        self.assertNotIn('evidence_key', bad_hash)
        self.assertEqual(partial['status'], 'partial')
        self.assertEqual(partial['missing_pages'], [1, 3])
        self.assertEqual(partial['processed_pages'], [2])
        self.assertEqual(retry, {**partial, 'state': 'reused'})
        self.assertNotIn('saved_layout_key', partial)
        readback = await self.service.get_association_layout(partial['evidence_key'])
        self.assertEqual(readback['evidence']['pages'][0]['source_page'], 2)
