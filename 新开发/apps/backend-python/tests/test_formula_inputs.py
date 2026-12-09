import hashlib
from io import BytesIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image

from baoxian_api.documents import DocumentService
from baoxian_api.formula_inputs import FormulaInputError, FormulaInputService
from test_numeric_pdf_layout import table_pdf
from test_saved_layouts import MemoryStorage


def _missing(path):
    raise FileNotFoundError(path)


class FormulaInputsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.storage = MemoryStorage()
        self.documents = DocumentService('mysql://localhost/product', 'mysql://localhost/crawl', self.storage)
        self.inputs = FormulaInputService(self.documents)
        self.index = {
            'record-021': dict(index_record_id=3, product_id=21, company_id=7, company_name='友邦人寿保险有限公司',
                               name='同名产品', filing_number='友邦人寿[2026]养老年金保险021号',
                               detail_evidence=None, source_url='https://example.test/index/021'),
            'record-094': dict(index_record_id=4, product_id=94, company_id=7, company_name='友邦人寿保险有限公司',
                               name='同名产品', filing_number='友邦人寿[2025]养老年金保险094号',
                               detail_evidence=None, source_url='https://example.test/index/094'),
        }
        self.rows = []
        for doc_id, product_id, kind, status in (
            (1, 21, 'clause', 'current'), (2, 21, 'rate_table', 'current'), (3, 94, 'clause', 'current'),
            (4, None, 'clause', 'current'), (5, 21, 'clause', 'historical'),
        ):
            body = table_pdf()
            key = f'documents/{doc_id}.pdf'
            self.storage.objects[key] = body
            self.rows.append(dict(id=doc_id, type=kind, product_id=product_id, link_status=status,
                                  mime_type='application/pdf', sha256=hashlib.sha256(body).hexdigest(),
                                  storage_key=key))
        self.enterContext(patch.object(self.documents, '_query', side_effect=self.query))

    def query(self, _, sql, args):
        if 'product_index_record' in sql:
            self.assertEqual('association:' + args[1], args[0])
            self.assertIn('p.association_record_id=r.association_record_id', sql)
            self.assertIn('NOT EXISTS', sql)
            return [self.index[args[1]]] if args[1] in self.index else []
        if 'LEFT JOIN document' in sql:
            self.assertIn("d.link_status='current'", sql)
            return [row for row in self.rows if row['product_id'] == args[-1] and row['link_status'] == 'current']
        return [row for row in self.rows if row['id'] == args[0]]

    async def test_exact_record_and_current_document_ownership(self):
        result = await self.inputs.prepare('record-021')
        self.assertEqual(result['product_id'], 21)
        self.assertEqual(result['index_record_id'], 3)
        self.assertEqual([item['document_id'] for item in result['documents']], [1, 2])
        self.assertEqual([item['layout_schema'] for item in result['documents']],
                         ['document-content-v1', 'mapping-input-v1'])
        for item in result['documents']:
            self.assertEqual(item['coverage']['readable_pages'], [1])
            self.assertEqual(item['coverage']['missing_pages'], [])
            self.assertEqual(item['source_sha256'], item['layout']['source_sha256'])
            self.assertEqual(await self.inputs.read_layout(item['layout_key'], item['layout_sha256']), item['layout'])

        for document_id in (1, 2, 4, 5):
            with self.assertRaisesRegex(FormulaInputError, 'document_outside_formula_scope'):
                await self.inputs.prepare('record-094', document_ids=[document_id])
        self.assertEqual((await self.inputs.prepare('record-094'))['product_id'], 94)
        with self.assertRaisesRegex(FormulaInputError, 'association_record_unverified'):
            await self.inputs.prepare('unknown')

    async def test_replay_retained_manifest_reports_gap_and_has_no_formal_document_id(self):
        root = Path('retained-bundle')
        manifest = root / 'manifest.json'
        files = {}
        with patch.object(Path, 'read_bytes', autospec=True, side_effect=lambda path: files.get(path) or _missing(path)):
            file_id = '30ad_TERMS.PDF'
            page_dir = root / '03-30ad'
            image = Image.new('RGB', (20, 30), 'white')
            png = BytesIO()
            image.save(png, format='PNG')
            files[page_dir / 'p001.png'] = png.getvalue()
            pdf = BytesIO()
            image.save(pdf, format='PDF')
            digest = hashlib.sha256(pdf.getvalue()).hexdigest()
            pdf_key = f'documents/{digest}.pdf'
            self.storage.objects[pdf_key] = pdf.getvalue()
            data = {
                'termsno': 'record-021', 'source': 'tiaokuan.iachina.cn',
                'product': {'公司名称': self.index['record-021']['company_name'],
                            '产品条款文字编码': self.index['record-021']['filing_number']},
                'attachments': [{'type': '03', 'fileId': file_id, 'totalPages': 3, 'fetchedPages': 1,
                                 'pdfKey': pdf_key, 'pdfSha256': digest}],
            }
            files[manifest] = json.dumps(data).encode()
            with self.assertRaisesRegex(FormulaInputError, 'retained_record_mismatch'):
                await self.inputs.prepare('record-094', retained_manifest=manifest)
            files[manifest] = json.dumps({**data, 'termsno': 'record-094'}).encode()
            with self.assertRaisesRegex(FormulaInputError, 'retained_filing_mismatch'):
                await self.inputs.prepare('record-094', retained_manifest=manifest)
            files[manifest] = json.dumps(data).encode()

            def parse(_, document_id, kind, digest):
                return {'schema': 'document-content-v1', 'status': 'completed',
                        'pages': [{'page_number': 1, 'status': 'completed'}], 'source_sha256': digest,
                        'document_version_id': document_id, 'document_type': kind}

            with patch('baoxian_api.association_layouts._parse_text_layout', side_effect=parse):
                handoff = await self.inputs.prepare('record-021', document_ids=[], retained_manifest=manifest)
            attachment, = handoff['retained_attachments']
            self.assertEqual(handoff['documents'], [])
            self.assertIsNone(attachment['document_id'])
            self.assertEqual(attachment['coverage'], {
                'expected_pages': 3, 'readable_pages': [1], 'missing_pages': [2, 3],
                'unreadable_pages': [], 'status': 'partial',
            })
            self.assertEqual(attachment['retained_pdf']['sha256'], digest)
            self.assertEqual(attachment['retained_pdf']['page_count'], 1)
            self.assertEqual([page['source_page'] for page in attachment['original_pages']], [1])
            self.assertEqual(await self.inputs.read_layout(attachment['layout_key'], attachment['layout_sha256']),
                             attachment['layout'])

    async def test_preserves_old_evidence_after_ordinary_layout_changes_and_detects_tampering(self):
        first, = (await self.inputs.prepare('record-021', document_ids=[1]))['documents']
        row = self.rows[0]
        cached_key = f"layouts/v1/1/clause/{row['sha256']}.json"
        self.storage.objects[cached_key] = json.dumps({**first['layout'], 'review_reasons': ['updated']}).encode()
        second, = (await self.inputs.prepare('record-021', document_ids=[1]))['documents']
        self.assertNotEqual(second['layout_key'], first['layout_key'])
        self.assertEqual(await self.inputs.read_layout(first['layout_key'], first['layout_sha256']), first['layout'])
        self.storage.objects[first['layout_key']] = b'{}'
        with self.assertRaisesRegex(ValueError, 'layout_hash_mismatch'):
            await self.inputs.read_layout(first['layout_key'], first['layout_sha256'])

    async def test_reports_unreadable_pages_and_detects_document_supersession(self):
        row = self.rows[0]
        first, = (await self.inputs.prepare('record-021', document_ids=[1]))['documents']
        cached_key = f"layouts/v1/1/clause/{row['sha256']}.json"
        layout = first['layout']
        layout['status'] = 'failed'
        layout['pages'][0]['status'] = 'needs_ocr'
        self.storage.objects[cached_key] = json.dumps(layout).encode()
        failed, = (await self.inputs.prepare('record-021', document_ids=[1]))['documents']
        self.assertEqual(failed['coverage'], {
            'expected_pages': 1, 'readable_pages': [], 'missing_pages': [],
            'unreadable_pages': [1], 'status': 'failed',
        })
        self.assertTrue(failed['original_verified'])

        read = self.documents.get_saved_layout

        async def change_version(document_id):
            result = await read(document_id)
            row['link_status'] = 'historical'
            return result

        with patch.object(self.documents, 'get_saved_layout', side_effect=change_version):
            with self.assertRaisesRegex(FormulaInputError, 'formula_source_changed'):
                await self.inputs.prepare('record-021', document_ids=[1])
