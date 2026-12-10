import asyncio
from contextlib import closing
import hashlib
from dataclasses import replace
from io import BytesIO
import json
import sqlite3
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from pypdf import PdfReader, PdfWriter
from PIL import Image

from baoxian_api.app import create_app
from baoxian_api.documents import DocumentService, SavedLayoutNotFoundError
from baoxian_api.numeric_pdf.common import stable_hash
from baoxian_api.numeric_pdf.image_pdf import image_pdf
from test_numeric_pdf_layout import pdf_with_content, scanned_tables, table_pdf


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

    async def get_if_present(self, key):
        if key not in self.objects:
            return None
        result = await self.get(key)
        return {**result, 'etag': hashlib.md5(result['body']).hexdigest()}

    async def put(self, key, body, content_type):
        if self.reject_type and f'/{self.reject_type}/' in key:
            raise OSError('storage write failed')
        self.objects[key] = body

    async def put_if_absent(self, key, body, content_type):
        if key in self.objects:
            return False
        await self.put(key, body, content_type)
        return True

    async def put_if_match(self, key, body, content_type, etag):
        existing = self.objects.get(key)
        if existing is None or hashlib.md5(existing).hexdigest() != etag:
            return False
        await self.put(key, body, content_type)
        return True


class SavedLayoutsTests(unittest.TestCase):
    def setUp(self):
        self.storage = MemoryStorage()
        self.body = table_pdf()
        digest = hashlib.sha256(self.body).hexdigest()
        self.rows = [
            dict(id=index, type=kind, mime_type=mime_type, sha256=digest,
                 storage_key=f'documents/{index}.pdf')
            for index, (kind, mime_type) in enumerate((
                ('clause', 'application/pdf;charset=UTF-8'),
                ('rate_table', 'application/pdf; charset=UTF-8'),
                ('cash_value_table', ' Application/PDF '),
                ('prospectus', 'application/pdf'),
            ), 1)
        ]
        for row in self.rows:
            self.storage.objects[row['storage_key']] = self.body
        self.service = DocumentService('mysql://localhost/product', 'mysql://localhost/crawl', self.storage)
        self.auth = {'Authorization': 'Bearer test-token'}
        self.batch = '/api/products/12/parsed-layouts'

        def query(_, sql, args):
            if 'LEFT JOIN document' in sql:
                self.assertIn("d.link_status='current'", sql)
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

    def test_batch_pdf_media_types_are_filtered_by_the_selection_query(self):
        rows = self.rows + [
            dict(self.rows[0], id=5, mime_type='application/pdfx'),
            dict(self.rows[0], id=6, mime_type='text/html'),
            dict(self.rows[0], id=7, mime_type=None),
            dict(self.rows[0], id=8, mime_type='application/pdf', link_status='historical'),
        ]

        def query(_, sql, args):
            with closing(sqlite3.connect(':memory:')) as db:
                db.row_factory = sqlite3.Row
                db.create_function('SUBSTRING_INDEX', 3, lambda value, delimiter, count:
                                   None if value is None else delimiter.join(value.split(delimiter)[:count]))
                db.execute('CREATE TABLE product (id INTEGER PRIMARY KEY)')
                db.execute('INSERT INTO product VALUES (12)')
                db.execute(
                    'CREATE TABLE document (id INTEGER, product_id INTEGER, type TEXT, mime_type TEXT,'
                    ' sha256 TEXT, storage_key TEXT, link_status TEXT)'
                )
                db.executemany(
                    'INSERT INTO document VALUES (:id, 12, :type, :mime_type, :sha256, :storage_key, :link_status)',
                    [{'link_status': 'current', **row} for row in rows],
                )
                selected = [dict(row) for row in db.execute(sql.replace('%s', '?'), args)]
                self.assertEqual([row['id'] for row in selected], [1, 2, 3, 4])
                return selected

        with patch.object(self.service, '_query', side_effect=query):
            response = self.client.post(self.batch, headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([item['state'] for item in response.json()['items']], ['saved'] * 4)

    def test_saved_layout_rejects_corruption_and_uses_the_latest_source(self):
        row = self.rows[1]
        path = '/api/documents/2/saved-layout'
        saved_key = f'layouts/v1/2/rate_table/{row["sha256"]}.json'
        saved = self.client.post(path, headers=self.auth)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.get(path, headers=self.auth).content, saved.content)
        for field, corrupted in (
            ('json', b'invalid JSON'),
            ('source_sha256', json.dumps({**saved.json(), 'source_sha256': '0' * 64}).encode()),
            ('document_version_id', json.dumps({**saved.json(), 'document_version_id': '0' * 64}).encode()),
        ):
            with self.subTest(field=field):
                self.storage.objects[saved_key] = corrupted
                self.storage.reads.clear()
                self.assertEqual(self.client.get(path, headers=self.auth).status_code, 503)
                self.assertEqual(self.storage.reads, [saved_key])
        self.assertEqual(self.client.post(path + '?force=true', headers=self.auth).content, saved.content)
        self.assertEqual(self.client.get(path, headers=self.auth).content, saved.content)

        # A new source uses a different saved key even while the previous object still exists.
        source = self.body + b'\n'
        self.storage.objects[row['storage_key']] = source
        row['sha256'] = hashlib.sha256(source).hexdigest()
        self.assertEqual(self.client.get(path, headers=self.auth).status_code, 404)
        updated = self.client.post(path + '?force=true', headers=self.auth)
        self.assertEqual(updated.status_code, 200, updated.text[:500])
        self.assertEqual(updated.json()['source_sha256'], row['sha256'])
        self.assertEqual(self.client.get(path, headers=self.auth).content, updated.content)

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
            complete = json.dumps({**partial.json(), 'status': 'completed_with_warnings'}).encode()
            for prior in (complete, partial.content):
                with self.subTest(prior_status=prior[:80]):
                    self.storage.objects[key] = prior
                    failed = self.client.post(f'{path}?force=true', headers=self.auth)
                    self.assertEqual(failed.status_code, 422, failed.text)
                    self.assertEqual(failed.json()['reason'], 'numeric_ocr_partial_previous_layout_retained')
                    self.assertEqual(self.client.get(path, headers=self.auth).content, prior)

    def test_force_text_reparse_preserves_complete_and_partial_saved_results(self):
        native = pdf_with_content(
            b'BT /F1 12 Tf 40 160 Td (1.1 Coverage terms and exclusions for the first page) Tj ET'
        )
        scanned = scanned_tables(grid=False)
        writer = PdfWriter()
        for source in (native, scanned):
            writer.add_page(PdfReader(BytesIO(source)).pages[0])
        output = BytesIO()
        writer.write(output)
        with patch('baoxian_api.numeric_pdf.ocr.get_engine', side_effect=RuntimeError('ocr_model_missing: test')):
            for row in (self.rows[0], self.rows[3]):
                path = f'/api/documents/{row["id"]}/saved-layout'
                for body, expected_status in ((output.getvalue(), 'partial'), (scanned, 'failed')):
                    row['sha256'] = hashlib.sha256(body).hexdigest()
                    self.storage.objects[row['storage_key']] = body
                    key = f'layouts/v1/{row["id"]}/{row["type"]}/{row["sha256"]}.json'
                    initial = self.client.post(path, headers=self.auth)
                    self.assertEqual(initial.status_code, 200, initial.text)
                    self.assertEqual(initial.json()['status'], expected_status)
                    self.assertEqual(self.client.post(path, headers=self.auth).content, initial.content)
                    batch = self.client.post(self.batch, headers=self.auth)
                    self.assertEqual(batch.status_code, 200, batch.text)
                    item = next(item for item in batch.json()['items'] if item['documentId'] == row['id'])
                    self.assertEqual(item, {'documentId': row['id'], 'type': row['type'],
                                            'state': 'reused', 'layoutStatus': expected_status})
                    for prior_status in ('completed', 'completed_with_warnings', 'partial'):
                        with self.subTest(kind=row['type'], new=expected_status, prior=prior_status):
                            prior = json.dumps({**initial.json(), 'status': prior_status}).encode()
                            self.storage.objects[key] = prior
                            response = self.client.post(f'{path}?force=true', headers=self.auth)
                            self.assertEqual(response.status_code, 422)
                            reason = ('本次未能解析任何页面' if expected_status == 'failed' else '本次仅解析了部分页面')
                            self.assertEqual(response.json()['reason'], f'{reason}，已保留之前的结果')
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

    async def bind_attachment(self):
        with Image.open(BytesIO(self.page.image)) as source:
            pdf = image_pdf([source.convert('RGB')])
        digest = hashlib.sha256(pdf).hexdigest()
        row = dict(id=401, type='clause', mime_type='application/pdf', sha256=digest,
                   storage_key='documents/source.pdf')
        await self.storage.put(row['storage_key'], pdf, 'application/pdf')
        self.enterContext(patch.object(self.service, '_query', return_value=[row]))
        attachment = replace(self.attachment, document_id=row['id'], pdf_sha256=digest)
        return attachment, f'layouts/v1/401/clause/{digest}.json'

    @staticmethod
    def completed_layout(_body, identity, kind, digest):
        return {
            'schema': 'document-content-v1', 'status': 'completed', 'document_type': kind,
            'document_version_id': stable_hash(['document-version-v1', str(identity), digest]),
            'source_sha256': digest,
            'pages': [{'page_number': 1, 'status': 'completed', 'width': 18, 'height': 24}],
        }

    async def test_bound_evidence_write_failure_keeps_official_key_absent_until_retry(self):
        attachment, saved_key = await self.bind_attachment()
        put = self.storage.put_if_absent

        async def fail_evidence(key, *args):
            if key.endswith('/evidence.json'):
                raise OSError('evidence write failed')
            return await put(key, *args)

        with patch('baoxian_api.association_layouts._parse_text_layout', side_effect=self.completed_layout):
            with patch.object(self.storage, 'put_if_absent', side_effect=fail_evidence), self.assertLogs():
                failed, = await self.service.parse_association_attachments([attachment])
            self.assertEqual(failed['reason'], 'storage_error')
            self.assertNotIn('saved_layout_key', failed)
            self.assertNotIn('evidence_key', failed)
            self.assertFalse(await self.storage.exists(failed['failed_object_key']))
            with self.assertRaises(SavedLayoutNotFoundError):
                await self.service.get_saved_layout(401)
            saved, = await self.service.parse_association_attachments([attachment])
        self.assertEqual(saved['evidence_key'], failed['failed_object_key'])
        self.assertEqual(saved['layout_key'], failed['layout_key'])
        self.assertEqual(saved['saved_layout_key'], saved_key)
        self.assertEqual(await self.service.get_saved_layout(401), self.storage.objects[saved['layout_key']])

    async def test_bound_official_write_failure_resumes_staged_evidence_under_same_key(self):
        attachment, saved_key = await self.bind_attachment()
        put = self.storage.put_if_absent
        staged = None

        async def fail_official(key, *args):
            nonlocal staged
            if key == saved_key:
                staged = next((name for name in self.storage.objects if name.endswith('/evidence.json')), None)
                raise OSError('official write failed')
            return await put(key, *args)

        with patch('baoxian_api.association_layouts._parse_text_layout', side_effect=self.completed_layout) as parse:
            with patch.object(self.storage, 'put_if_absent', side_effect=fail_official), self.assertLogs():
                failed, = await self.service.parse_association_attachments([attachment])
            self.assertIsNotNone(staged)
            self.assertEqual(failed['failed_object_key'], saved_key)
            self.assertNotIn('saved_layout_key', failed)
            self.assertNotIn('evidence_key', failed)
            with self.assertRaises(SavedLayoutNotFoundError):
                await self.service.get_association_layout(staged)
            with self.assertRaises(SavedLayoutNotFoundError):
                await self.service.get_saved_layout(401)
            saved, = await self.service.parse_association_attachments([attachment])
            reused, = await self.service.parse_association_attachments([attachment])
        self.assertEqual(parse.call_count, 1)
        self.assertEqual(saved['state'], 'saved')
        self.assertEqual(saved['evidence_key'], staged)
        self.assertEqual(reused, {**saved, 'state': 'reused'})
        evidence = json.loads(self.storage.objects[staged])
        evidence['saved_layout_key'] = evidence.pop('publication_target')
        self.storage.objects[staged] = json.dumps(evidence).encode()
        self.assertEqual((await self.service.get_association_layout(staged))['evidence']['saved_layout_key'], saved_key)

    async def test_association_and_ordinary_entry_share_official_key_lock(self):
        attachment, saved_key = await self.bind_attachment()
        reached_evidence, unblock = asyncio.Event(), asyncio.Event()
        ordinary_requested, ordinary_parsing = asyncio.Event(), asyncio.Event()
        put = self.storage.put_if_absent
        loop = asyncio.get_running_loop()

        async def pause_evidence(key, *args):
            if key.endswith('/evidence.json'):
                reached_evidence.set()
                await unblock.wait()
            return await put(key, *args)

        async def ordinary():
            ordinary_requested.set()
            return await self.service.parse_document(401, force=True)

        def ordinary_layout(*args):
            loop.call_soon_threadsafe(ordinary_parsing.set)
            return {**self.completed_layout(*args), 'review_reasons': ['ordinary_run']}

        with patch.object(self.storage, 'put_if_absent', side_effect=pause_evidence), patch(
            'baoxian_api.association_layouts._parse_text_layout', side_effect=self.completed_layout,
        ), patch('baoxian_api.documents._parse_text_layout', side_effect=ordinary_layout):
            association_task = asyncio.create_task(self.service.parse_association_attachments([attachment]))
            await asyncio.wait_for(reached_evidence.wait(), 5)
            ordinary_task = asyncio.create_task(ordinary())
            await ordinary_requested.wait()
            try:
                with self.assertRaises(TimeoutError):
                    await asyncio.wait_for(ordinary_parsing.wait(), 0.2)
                self.assertFalse(await self.storage.exists(saved_key))
            finally:
                unblock.set()
                (association_result,), ordinary_body = await asyncio.gather(association_task, ordinary_task)
        self.assertEqual(association_result['state'], 'saved')
        self.assertEqual(await self.service.get_saved_layout(401), ordinary_body)
        with self.assertRaisesRegex(ValueError, 'existing_saved_layout_conflict'):
            await self.service.get_association_layout(association_result['evidence_key'])
        rejected, = await self.service.parse_association_attachments([attachment])
        self.assertEqual((rejected['state'], rejected['reason']), ('failed', 'existing_saved_layout_conflict'))
        self.assertNotIn('saved_layout_key', rejected)
        self.assertEqual(await self.service.get_saved_layout(401), ordinary_body)

    async def test_association_binds_layout_first_saved_by_ordinary_entry(self):
        attachment, saved_key = await self.bind_attachment()
        ordinary = DocumentService('mysql://localhost/product', 'mysql://localhost/crawl', self.storage)
        with patch.object(ordinary, '_query', self.service._query), patch(
            'baoxian_api.documents._parse_text_layout', side_effect=self.completed_layout,
        ) as parse_ordinary, patch('baoxian_api.association_layouts._parse_text_layout') as parse_association:
            first, = await ordinary.parse_product_documents(12)
            self.assertEqual(first, {'documentId': 401, 'type': 'clause', 'state': 'saved',
                                     'layoutStatus': 'completed'})
            ordinary_body = await ordinary.parse_document(401)
            saved, = await self.service.parse_association_attachments([attachment])
            self.assertEqual((saved['state'], saved['saved_layout_key']), ('saved', saved_key))
            self.assertEqual(self.storage.objects[saved['layout_key']], ordinary_body)
            self.assertEqual(self.storage.objects[saved_key], ordinary_body)
            read = await self.service.get_association_layout(saved['evidence_key'])
            self.assertEqual(read['layout'], json.loads(ordinary_body))
            reused, = await self.service.parse_association_attachments([attachment])
            self.assertEqual(reused, {**saved, 'state': 'reused'})
            parse_ordinary.assert_called_once()
            parse_association.assert_not_called()

    async def test_independent_read_and_reuse_check_pdf_and_page_object_bytes(self):
        attachment, _ = await self.bind_attachment()
        with patch('baoxian_api.association_layouts._parse_text_layout', side_effect=self.completed_layout) as parse:
            saved, = await self.service.parse_association_attachments([attachment])
            read = await self.service.get_association_layout(saved['evidence_key'])
            for name, key in (('pdf', saved['source_pdf_key']),
                              ('image', read['evidence']['pages'][0]['image_key'])):
                original = self.storage.objects[key]
                for fault in ('hash_mismatch', 'missing'):
                    with self.subTest(source=name, fault=fault):
                        if fault == 'missing':
                            del self.storage.objects[key]
                        else:
                            self.storage.objects[key] = b'corrupted'
                        reason = f'source_{name}_{fault}'
                        try:
                            with self.assertRaisesRegex(ValueError, reason):
                                await self.service.get_association_layout(saved['evidence_key'])
                            failed, = await self.service.parse_association_attachments([attachment])
                            self.assertEqual((failed['state'], failed['reason']), ('failed', reason))
                        finally:
                            self.storage.objects[key] = original
        self.assertEqual(parse.call_count, 1)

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
