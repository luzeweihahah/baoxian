import asyncio
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
import os
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from minio.error import S3Error
from PIL import Image

from baoxian_api.app import create_app
from baoxian_api.association_layouts import AttachmentPage, RetainedAttachment
from baoxian_api.documents import DocumentService, NumericLayoutError, SavedLayoutNotFoundError, TextLayoutError
from baoxian_api.numeric_pdf.common import stable_hash
from baoxian_api.numeric_pdf.image_pdf import image_pdf
from baoxian_api.storage import MinioStorage


def minio_settings():
    env = {}
    path = Path(__file__).resolve().parents[3] / '.env'
    if path.exists():
        for line in path.read_text(encoding='utf-8').splitlines():
            key, sep, value = line.partition('=')
            if sep: env[key.strip()] = value.strip().strip('\"\'')
    env.update({key: value for key, value in os.environ.items() if key.startswith('MINIO_')})
    return env


class StorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.minio_env = minio_settings()
        self.bucket = 'python-tdd-' + uuid4().hex
        self.storage = self._new_storage()
        self.addAsyncCleanup(self._remove_test_bucket)

    def _new_storage(self):
        env = self.minio_env
        return MinioStorage(env.get('MINIO_ENDPOINT', '127.0.0.1'), int(env.get('MINIO_PORT', '9000')),
                            env.get('MINIO_USE_SSL') == 'true', env['MINIO_ACCESS_KEY'],
                            env['MINIO_SECRET_KEY'], self.bucket)

    async def _remove_test_bucket(self):
        def cleanup():
            client, bucket = self.storage.client, self.bucket
            if client.bucket_exists(bucket):
                for obj in client.list_objects(bucket, recursive=True):
                    client.remove_object(bucket, obj.object_name)
                client.remove_bucket(bucket)
        await asyncio.to_thread(cleanup)

    async def test_isolated_bucket_preserves_bytes_and_content_type(self):
        key = 'documents/test.pdf'
        await self.storage.put(key, b'%PDF-example', 'application/pdf')
        result = await self.storage.get(key)
        self.assertEqual(result, {'body': b'%PDF-example', 'contentType': 'application/pdf'})

        racers = (b'first', b'second')
        outcomes = await asyncio.gather(*(self.storage.put_if_absent('winner', value, 'text/plain') for value in racers))
        self.assertEqual(outcomes.count(True), 1)
        self.assertEqual((await self.storage.get('winner'))['body'], racers[outcomes.index(True)])

    async def test_conditional_replacement_uses_object_etag(self):
        key = 'layout.json'
        other = self._new_storage()
        await self.storage.put(key, b'old', 'application/json')
        first = await self.storage.get_if_present(key)
        self.assertEqual(first['body'], b'old')
        self.assertEqual(first['contentType'], 'application/json')
        self.assertTrue(await other.put_if_match(key, b'new', 'text/plain', first['etag']))
        self.assertFalse(await self.storage.put_if_match(key, b'stale', 'application/json', first['etag']))
        self.assertEqual(await self.storage.get(key), {'body': b'new', 'contentType': 'text/plain'})
        await asyncio.to_thread(other.client.remove_object, self.bucket, key)
        self.assertFalse(await self.storage.put_if_match(key, b'stale', 'application/json', first['etag']))
        self.assertIsNone(await self.storage.get_if_present(key))
        with self.assertRaises(S3Error) as error:
            await self.storage.get(key)
        self.assertEqual(error.exception.code, 'NoSuchKey')

    async def test_cross_instance_nonforce_save_reuses_association_winner(self):
        image_file = BytesIO()
        with Image.new('RGB', (36, 48), 'white') as image:
            image.save(image_file, 'PNG')
            pdf = image_pdf([image])
        pixels = image_file.getvalue()
        page = AttachmentPage(1, sha256(pixels).hexdigest(), pixels)
        digest = sha256(pdf).hexdigest()
        source_key = f'documents/{digest}.pdf'
        await self.storage.put(source_key, pdf, 'application/pdf')

        ordinary_storage = self._new_storage()
        ordinary = DocumentService('mysql://localhost/unused', 'mysql://localhost/unused', ordinary_storage)
        association = DocumentService('mysql://localhost/unused', 'mysql://localhost/unused', self.storage)

        def association_layout(_body, identity, kind, source_hash):
            return {'schema': 'document-content-v1', 'status': 'completed_with_warnings',
                    'document_type': kind, 'source_sha256': source_hash,
                    'document_version_id': stable_hash(['document-version-v1', str(identity), source_hash]),
                    'pages': [{'page_number': 1, 'status': 'completed', 'width': 18, 'height': 24}]}

        for index, (candidate_status, batch) in enumerate((
            ('completed', False), ('failed', False), ('completed', True), ('failed', True),
        ), 401):
            with self.subTest(candidate_status=candidate_status, batch=batch):
                row = dict(id=index, type='clause', sha256=digest, mime_type='application/pdf',
                           storage_key=source_key)
                official_key = f'layouts/v1/{index}/clause/{digest}.json'
                attachment = RetainedAttachment('controlled', 'retained.pdf', 'clause', 1, (page,),
                                                document_id=index, pdf_sha256=digest)
                paused, resume = asyncio.Event(), asyncio.Event()
                read = ordinary_storage.get

                async def pause_source_read(key):
                    if key == source_key:
                        paused.set()
                        await resume.wait()
                    return await read(key)

                def ordinary_layout(*args):
                    layout = association_layout(*args)
                    layout['status'] = candidate_status
                    if candidate_status == 'failed':
                        layout['pages'][0]['status'] = 'needs_ocr'
                    return layout

                with patch.object(ordinary_storage, 'get', side_effect=pause_source_read), patch.object(
                    ordinary, '_query', return_value=[row],
                ), patch.object(association, '_query', return_value=[row]), patch(
                    'baoxian_api.association_layouts._parse_text_layout', side_effect=association_layout,
                ) as parse_association, patch(
                    'baoxian_api.documents._parse_text_layout', side_effect=ordinary_layout,
                ) as parse_ordinary:
                    pending = asyncio.create_task(ordinary.parse_product_documents(12) if batch else
                                                  ordinary.parse_document(index))
                    try:
                        await asyncio.wait_for(paused.wait(), 5)
                        self.assertFalse(await self.storage.exists(official_key))
                        saved, = await association.parse_association_attachments([attachment])
                        self.assertEqual((saved['state'], saved['saved_layout_key']), ('saved', official_key))
                        winner = await association.get_saved_layout(index)
                    finally:
                        resume.set()
                        result = await pending
                    expected = [{'documentId': index, 'type': 'clause', 'state': 'reused',
                                 'layoutStatus': 'completed_with_warnings'}] if batch else winner
                    self.assertEqual(result, expected)
                    self.assertEqual(json.loads(winner)['status'], 'completed_with_warnings')
                    self.assertEqual(await ordinary.get_saved_layout(index), winner)
                    self.assertEqual((await self.storage.get(saved['layout_key']))['body'], winner)
                    self.assertEqual((await association.get_association_layout(saved['evidence_key']))['layout'],
                                     json.loads(winner))
                    reused, = await association.parse_association_attachments([attachment])
                    self.assertEqual(reused, {**saved, 'state': 'reused'})
                    parse_ordinary.assert_called_once()
                    parse_association.assert_called_once()

    async def test_cross_instance_force_save_preserves_usable_winner(self):
        image_file = BytesIO()
        with Image.new('RGB', (36, 48), 'white') as image:
            image.save(image_file, 'PNG')
            pdf = image_pdf([image])
        pixels = image_file.getvalue()
        page = AttachmentPage(1, sha256(pixels).hexdigest(), pixels)
        digest = sha256(pdf).hexdigest()
        source_key = f'documents/{digest}.pdf'
        await self.storage.put(source_key, pdf, 'application/pdf')

        other_storage = self._new_storage()
        first = DocumentService('mysql://localhost/unused', 'mysql://localhost/unused', other_storage)
        other = DocumentService('mysql://localhost/unused', 'mysql://localhost/unused', self.storage)
        loop = asyncio.get_running_loop()

        def layout(_body, identity, kind, source_hash, status, marker):
            return {'schema': 'mapping-input-v1' if kind == 'premium_rate' else 'document-content-v1',
                    'status': status, 'document_type': kind, 'source_sha256': source_hash,
                    'review_reasons': [marker], 'tables': [],
                    'document_version_id': stable_hash(['document-version-v1', str(identity), source_hash]),
                    'pages': [{'page_number': 1, 'status': 'needs_ocr' if status == 'failed' else 'completed',
                               'width': 18, 'height': 24}]}

        for index, (initial, damage, kind) in enumerate((
            ('missing', 'partial', 'clause'), ('missing', 'failed', 'clause'),
            ('failed', 'partial', 'clause'), ('failed', 'failed', 'clause'),
            ('failed', 'partial', 'rate_table'),
        ), 601):
            with self.subTest(initial=initial, damage=damage, kind=kind):
                key = f'layouts/v1/{index}/{kind}/{digest}.json'
                row = dict(id=index, type=kind, sha256=digest, mime_type='application/pdf', storage_key=source_key)
                attachment = RetainedAttachment('force-controlled', 'retained.pdf', 'clause', 1, (page,),
                                                document_id=index, pdf_sha256=digest)
                paused, resume = asyncio.Event(), Event()
                read, stat = other_storage.client.get_object, other_storage.client.stat_object

                def pause(method, bucket, object_key, *args, **kwargs):
                    try:
                        response = method(bucket, object_key, *args, **kwargs)
                    except S3Error as error:
                        if object_key == key and initial == 'missing' and error.code == 'NoSuchKey':
                            wait_for_winner()
                        raise
                    if object_key == key and initial == 'failed' and method == read:
                        wait_for_winner()
                    return response

                def wait_for_winner():
                    if not resume.is_set():
                        loop.call_soon_threadsafe(paused.set)
                        if not resume.wait(10):
                            raise TimeoutError('force race did not resume')

                def better(*args):
                    return layout(*args, 'completed', 'other-instance')

                parser = ('baoxian_api.documents._parse_numeric_layout' if kind == 'rate_table'
                          else 'baoxian_api.documents._parse_text_layout')
                error_type = NumericLayoutError if kind == 'rate_table' else TextLayoutError
                if kind == 'rate_table':
                    reason = 'numeric_ocr_partial_previous_layout_retained'
                else:
                    prefix = '本次仅解析了部分页面' if damage == 'partial' else '本次未能解析任何页面'
                    reason = f'{prefix}，已保留之前的结果'

                with patch.object(first, '_query', return_value=[row]), patch.object(
                    other, '_query', return_value=[row],
                ), patch('baoxian_api.association_layouts._parse_text_layout', side_effect=better):
                    if initial == 'failed':
                        await self.storage.put(key, b'{"status":"failed"}', 'application/json')
                    with patch.object(other_storage.client, 'get_object', side_effect=lambda *a, **kw: pause(read, *a, **kw)), patch.object(
                        other_storage.client, 'stat_object', side_effect=lambda *a, **kw: pause(stat, *a, **kw),
                    ), patch(parser, side_effect=lambda *a: layout(*a, damage, 'late-force')) as parse_late:
                        pending = asyncio.create_task(first.parse_document(index, force=True))
                        try:
                            await asyncio.wait_for(paused.wait(), 5)
                            if initial == 'missing':
                                saved, = await other.parse_association_attachments([attachment])
                                self.assertEqual((saved['state'], saved['saved_layout_key']), ('saved', key))
                                await other.get_association_layout(saved['evidence_key'])
                            else:
                                with patch(parser, side_effect=better):
                                    await other.parse_document(index, force=True)
                            winner = await other.get_saved_layout(index)
                        finally:
                            resume.set()
                            try:
                                await pending
                            except error_type as error:
                                rejected = str(error)
                            else:
                                rejected = None
                        parse_late.assert_called_once()
                    final = await first.get_saved_layout(index)
                    print(json.dumps(dict(key=key, observed=initial, forced=damage, rejected=rejected,
                                          winner_sha256=sha256(winner).hexdigest(),
                                          final_sha256=sha256(final).hexdigest(),
                                          final_status=json.loads(final)['status'])), flush=True)
                    self.assertEqual(json.loads(winner)['status'], 'completed')
                    self.assertEqual(final, winner)
                    self.assertEqual(rejected, reason)
                    if initial == 'missing':
                        self.assertEqual((await self.storage.get(saved['layout_key']))['body'], winner)
                        self.assertEqual((await other.get_association_layout(saved['evidence_key']))['layout'],
                                         json.loads(winner))
                        reused, = await other.parse_association_attachments([attachment])
                        self.assertEqual(reused, {**saved, 'state': 'reused'})
                        print(json.dumps(dict(evidence_key=saved['evidence_key'], association_retry=reused['state'],
                                              layout_key=reused['layout_key'], saved_layout_key=key)), flush=True)

    async def test_force_save_rechecks_deleted_or_changed_failed_object(self):
        first = DocumentService('mysql://localhost/unused', 'mysql://localhost/unused', self.storage)
        other = self._new_storage()
        source_key = 'documents/test.pdf'
        digest = sha256(b'pdf').hexdigest()
        await self.storage.put(source_key, b'pdf', 'application/pdf')
        for index, (change, status, expected_matches) in enumerate((
            ('missing', 'partial', 0), ('missing', 'failed', 0),
            ('same_failed', 'partial', 1), ('same_failed', 'failed', 1),
            ('deleted', 'partial', 1), ('changed_failed', 'partial', 2),
        ), 701):
            with self.subTest(change=change, status=status):
                key = f'layouts/v1/{index}/clause/{digest}.json'
                row = dict(id=index, type='clause', sha256=digest, mime_type='application/pdf', storage_key=source_key)
                if change != 'missing':
                    await other.put(key, b'{"status":"failed","review_reasons":["original"]}', 'application/json')
                attempted_etags = []
                put_if_match = self.storage.put_if_match

                async def change_before_write(object_key, body, content_type, etag):
                    if not attempted_etags:
                        if change == 'deleted':
                            await asyncio.to_thread(other.client.remove_object, self.bucket, key)
                        elif change == 'changed_failed':
                            await other.put(key, b'{"status":"failed","review_reasons":["new"]}', content_type)
                    attempted_etags.append(etag)
                    return await put_if_match(object_key, body, content_type, etag)

                layout = {'schema': 'document-content-v1', 'status': status, 'source_sha256': digest,
                          'document_type': 'terms', 'pages': [],
                          'document_version_id': stable_hash(['document-version-v1', str(index), digest])}
                with patch.object(first, '_query', return_value=[row]), patch.object(
                    self.storage, 'put_if_match', side_effect=change_before_write,
                ), patch('baoxian_api.documents._parse_text_layout', return_value=layout) as parse:
                    saved = await first.parse_document(index, force=True)
                    self.assertEqual(await first.get_saved_layout(index), saved)
                    parse.assert_called_once()
                self.assertEqual(json.loads(saved), layout)
                self.assertEqual(len(attempted_etags), expected_matches)
                self.assertEqual(len(set(attempted_etags)), len(attempted_etags))

    @unittest.skipUnless(os.getenv('ASSOCIATION_OCR_RETAINED_ROOT'), 'retained association image directory required')
    async def test_association_ocr_retained_inputs_write_and_read_in_isolated_bucket(self):
        root = Path(__file__).parent / 'fixtures/association_ocr_eval'
        retained = Path(os.environ['ASSOCIATION_OCR_RETAINED_ROOT'])
        manifest = json.loads((root / 'manifest.json').read_bytes())
        types = {'terms': 'clause', 'premium_rate': 'rate_table', 'cash_value': 'cash_value_table', 'brochure': 'prospectus'}

        def attachment(doc):
            source = retained if doc['group'] == 'retained' else root
            pages = tuple(AttachmentPage(p['source_page'], p['image_sha256'], (source / p['image']).read_bytes())
                          for p in manifest['pages'] if p['document_id'] == doc['document_id'])
            return RetainedAttachment(doc.get('termsno', 'controlled'), doc.get('attachment_id', doc['document_id']),
                                      types[doc['document_type']], doc['original_page_count'], pages)

        inputs = {doc['document_id']: attachment(doc) for doc in manifest['source_documents']}
        clause, rate, real_cash, brochure, cash = (inputs[name] for name in
            ('taiping-03', 'taiping-04', 'taiping-05', 'taiping-06', 'continuation'))

        with Image.open(BytesIO(rate.pages[0].image)) as image:
            source_pdf = image_pdf([image.convert('RGB')])
        source_hash = sha256(source_pdf).hexdigest()
        source_key = f'documents/{source_hash}.pdf'
        await self.storage.put(source_key, source_pdf, 'application/pdf')
        rate = replace(rate, document_id=401, pdf_sha256=source_hash)
        row = dict(id=401, type=rate.type, sha256=source_hash, mime_type='application/pdf', storage_key=source_key)
        service = DocumentService('mysql://localhost/unused', 'mysql://localhost/unused', self.storage)
        official_key = f'layouts/v1/401/rate_table/{source_hash}.json'
        original_put = self.storage.client._put_object

        def reject_put(bucket, key, *args, suffix):
            if key.endswith(suffix):
                # Send the matched write to a nonexistent bucket on the isolated server.
                bucket += '-missing'
            return original_put(bucket, key, *args)

        with patch.object(service, '_query', return_value=[row]) as document_query:
            with patch.object(self.storage.client, '_put_object',
                              side_effect=lambda *args: reject_put(*args, suffix='/evidence.json')), self.assertLogs():
                evidence_failed, = await service.parse_association_attachments([rate])
            staged_key = evidence_failed['failed_object_key']
            self.assertEqual(evidence_failed['reason'], 'storage_error')
            self.assertTrue(staged_key.endswith('/evidence.json'))
            self.assertFalse(await self.storage.exists(staged_key))
            self.assertFalse(await self.storage.exists(official_key))
            with patch.object(self.storage.client, '_put_object',
                              side_effect=lambda *args: reject_put(*args, suffix=official_key)), self.assertLogs():
                publication_failed, = await service.parse_association_attachments([rate])
            self.assertEqual(publication_failed['failed_object_key'], official_key)
            self.assertTrue(await self.storage.exists(staged_key))
            for failed in (evidence_failed, publication_failed):
                self.assertEqual((failed['state'], failed['reason']), ('failed', 'storage_error'))
                self.assertNotIn('saved_layout_key', failed)
                self.assertNotIn('evidence_key', failed)
                self.assertEqual(failed['layout_key'].rsplit('/layouts/', 1)[0], staged_key.rsplit('/', 1)[0])
                obj = await self.storage.get(failed['layout_key'])
                self.assertEqual(sha256(obj['body']).hexdigest(), failed['layout_sha256'])
            with self.assertRaises(SavedLayoutNotFoundError):
                await service.get_association_layout(staged_key)
            with self.assertRaises(SavedLayoutNotFoundError):
                await service.get_saved_layout(401)
            rate_result, = await service.parse_association_attachments([rate])
            self.assertEqual((rate_result['state'], rate_result['evidence_key']), ('saved', staged_key))
            self.assertEqual(rate_result['saved_layout_key'], official_key)
            self.assertEqual(rate_result['layout_key'], publication_failed['layout_key'])
            terms, unreadable, prospectus = await service.parse_association_attachments([clause, real_cash, brochure])
            self.assertEqual([r['status'] for r in (terms, rate_result, unreadable, prospectus)],
                             ['partial', 'completed_with_warnings', 'failed', 'partial'])
            self.assertEqual(unreadable['attempted_pages'], [1, 2, 3])
            self.assertEqual(unreadable['reason'], 'ocr_grid_missing')
            self.assertNotIn('layout_key', unreadable)
            replay, = await service.parse_association_attachments([rate])
            self.assertEqual(replay, {**rate_result, 'state': 'reused'})
            query_before_http = document_query.call_count
            with TestClient(create_app(internal_api_token='test-token', document_service=service)) as client:
                response = client.get('/api/documents/401/saved-layout', headers={'Authorization': 'Bearer test-token'})
            self.assertEqual(document_query.call_count, query_before_http + 1)
            self.assertEqual(response.status_code, 200, response.text)

            wrong_document = replace(rate, pdf_sha256='0' * 64)
            wrong_page = replace(rate, pages=(replace(clause.pages[0], number=1),))
            binding_failures = await service.parse_association_attachments([wrong_document, wrong_page])
            self.assertEqual([item['reason'] for item in binding_failures],
                             ['document_source_mismatch', 'pdf_page_image_mismatch'])

            incomplete_rate = replace(rate, expected_pages=2)
            with patch('baoxian_api.numeric_pdf.ocr.get_engine', side_effect=RuntimeError('ocr_model_missing: test')):
                model_failed, = await service.parse_association_attachments([incomplete_rate])
            self.assertTrue(model_failed['reason'].startswith('ocr_model_missing'))
            self.assertEqual(model_failed['missing_pages'], [2])
            self.assertEqual(model_failed['processed_pages'], [])
            self.assertNotIn('saved_layout_key', model_failed)
            self.assertEqual(await service.get_saved_layout(401), response.content)

            rate_evidence = (await service.get_association_layout(staged_key))['evidence']
            integrity_failures = []
            for kind, key in (('pdf', source_key), ('image', rate_evidence['pages'][0]['image_key'])):
                original = await self.storage.get(key)
                for fault in ('hash_mismatch', 'missing'):
                    if fault == 'missing':
                        await asyncio.to_thread(self.storage.client.remove_object, self.bucket, key)
                    else:
                        await self.storage.put(key, b'tampered', original['contentType'])
                    try:
                        reason = f'source_{kind}_{fault}'
                        with self.assertRaisesRegex(ValueError, reason):
                            await service.get_association_layout(staged_key)
                        rejected, = await service.parse_association_attachments([rate])
                        self.assertEqual((rejected['state'], rejected['reason']), ('failed', reason))
                        integrity_failures.append(rejected)
                    finally:
                        await self.storage.put(key, original['body'], original['contentType'])
            self.assertEqual(await service.get_saved_layout(401), response.content)

        with patch.object(self.storage.client, '_put_object',
                          side_effect=lambda *args: reject_put(*args, suffix='/evidence.json')):
            with self.assertLogs('baoxian_api.documents', level='ERROR'):
                failed_write, = await service.parse_association_attachments([cash])
        self.assertEqual(failed_write['reason'], 'storage_error')
        self.assertFalse(await self.storage.exists(failed_write['failed_object_key']))
        self.assertNotIn('evidence_key', failed_write)
        self.assertEqual(failed_write['processed_pages'], [1, 2, 3])
        cash_result, = await service.parse_association_attachments([cash])
        self.assertEqual(cash_result['evidence_key'], failed_write['failed_object_key'])
        self.assertEqual(cash_result['state'], 'saved')

        readbacks = {}
        for item, original, schema in (
            (terms, clause, 'document-content-v1'), (rate_result, rate, 'mapping-input-v1'),
            (prospectus, brochure, 'document-content-v1'), (cash_result, cash, 'mapping-input-v1'),
        ):
            fetched = await service.get_association_layout(item['evidence_key'])
            layout, evidence = fetched['layout'], fetched['evidence']
            self.assertEqual(layout['schema'], schema)
            self.assertEqual(layout['source_sha256'], evidence['source_sha256'])
            self.assertEqual([p['source_page'] for p in evidence['pages']], [p.number for p in original.pages])
            for page, original_page in zip(evidence['pages'], original.pages, strict=True):
                image = await self.storage.get(page['image_key'])
                self.assertEqual(sha256(image['body']).hexdigest(), original_page.sha256)
                self.assertTrue(all(d > 0 for d in page['layout_size']))
            obj = await self.storage.get(item['layout_key'])
            self.assertEqual(sha256(obj['body']).hexdigest(), item['layout_sha256'])
            source_obj = await self.storage.get(evidence['source_pdf_key'])
            self.assertEqual(sha256(source_obj['body']).hexdigest(), item['source_sha256'])
            if schema == 'mapping-input-v1':
                self.assertTrue(layout['tables'])
                self.assertTrue(all(table['grid'] for table in layout['tables']))
                self.assertTrue(all(table['bbox'][2] > table['bbox'][0] for table in layout['tables']))
            else:
                self.assertTrue(layout['chunks'])
                self.assertTrue(any(block['native_bounding_box'][2] > block['native_bounding_box'][0]
                                    for block in layout['blocks'] if block.get('native_bounding_box')))
            readbacks[item['type']] = fetched
        self.assertEqual(await self.storage.get(rate_result['saved_layout_key']),
                         {'body': response.content, 'contentType': 'application/json'})
        self.assertIsNone((await service.get_association_layout(model_failed['evidence_key']))['layout'])
        self.assertIsNone((await service.get_association_layout(unreadable['evidence_key']))['layout'])
        if report := os.getenv('ASSOCIATION_OCR_STORAGE_REPORT'):
            objects = await asyncio.to_thread(lambda: list(self.storage.client.list_objects(self.bucket, recursive=True)))
            stored = {}
            for obj in objects:
                hit = await self.storage.get(obj.object_name)
                stored[obj.object_name] = {'sha256': sha256(hit['body']).hexdigest(), 'size': len(hit['body']),
                                           'content_type': hit['contentType']}
            Path(report).write_text(json.dumps({
                'endpoint': f'{os.getenv("MINIO_ENDPOINT")}:{os.getenv("MINIO_PORT")}', 'bucket': self.bucket,
                'receipts': [terms, rate_result, unreadable, prospectus, cash_result, replay, model_failed,
                             failed_write, *binding_failures, evidence_failed, publication_failed,
                             *integrity_failures], 'objects': stored,
                'page_evidence': {name: value['evidence']['pages'] for name, value in readbacks.items()},
            }, ensure_ascii=False, indent=2), encoding='utf-8')
