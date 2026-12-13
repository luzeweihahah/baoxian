import asyncio
from hashlib import sha256
import json
import tempfile
import unittest

from fastapi.testclient import TestClient

from baoxian_api.app import create_app
from baoxian_api.conversation_materials import ProductDocumentRead
from baoxian_api.documents import DocumentService
from baoxian_api.insurance_conversation import ConversationService, ConversationTools
from baoxian_api.insurance_service import InsuranceService
from test_conversation_crawl import CrawlProducts
from test_insurance_conversation import ControlledRunner, lookup, read
from test_numeric_pdf_layout import pdf_with_content


class MaterialProducts(CrawlProducts):
    def get(self, product_id):
        product = super().get(product_id)
        if product_id != 382:
            return product
        return dict(product, associationRecords=[{
            'associationRecordId': 'TERMS001', 'filingNumber': '保险备案第021号',
            'sourceUrl': 'https://example.test/association/TERMS001',
            'detailEvidence': {'detail': {'status': 'complete'}, 'latestAttempt': {'status': 'failed', 'reason': 'timeout'},
                               'filing': {'status': 'structured_only', 'raw': '保险备案第021号'}},
        }], materials=[
            dict(type=kind, label=label, status='not_run' if kind != 'clause' else 'downloaded',
                 associationDisclosure={'status': disclosure, 'records': []},
                 officialResult={'status': result, 'reason': reason, 'taskId': 56})
            for kind, label, disclosure, result, reason in (
                ('clause', '条款', 'disclosed', 'download_failed', '新版附件 HTTP 502'),
                ('rate_table', '费率表', 'not_disclosed', 'not_provided', '协会未披露且官网查全未见'),
                ('cash_value_table', '现金价值表', 'unknown', 'not_run', '待查证官网资料'),
                ('prospectus', '说明书', 'disclosed', 'attribution_pending', '同名异备案'),
            )
        ], sources=[dict(id=17, documentId=51, type='clause', linkStatus='current', mimeType='application/pdf',
                         downloadUrl='https://example.test/current.pdf')],
                    history=[dict(id=18, documentId=52, type='clause', linkStatus='historical',
                                  mimeType='application/pdf', downloadUrl='https://example.test/historical.pdf')])


def tools_by_name(tools):
    return {item['schema']['name']: item['handler'] for item in tools.definitions()}


class MaterialDocuments(DocumentService):
    def __init__(self, *, saved=None):
        self.pdf = pdf_with_content(b'''
            BT /F1 12 Tf 40 165 Td (1.1 Coverage) Tj ET
            BT /F1 10 Tf 40 145 Td (Coverage starts after 30 days.) Tj ET
            BT /F1 12 Tf 40 110 Td (1.2 Exclusions) Tj ET
            BT /F1 10 Tf 40 90 Td (No payment for the excluded events.) Tj ET
        ''')
        self.digest = sha256(self.pdf).hexdigest()
        from baoxian_api.documents import _parse_text_layout
        from baoxian_api.published_materials import pointer, object_key, SCHEMA
        layout = saved or json.dumps(_parse_text_layout(self.pdf,51,'terms',self.digest)).encode()
        key = sha256(layout).hexdigest()
        release = json.dumps(dict(schema=SCHEMA, product_id=382, documents={'51':['clause',self.digest]},
                                  texts={'51':key})).encode()
        sha = sha256(release).hexdigest()
        objects = {pointer(382):json.dumps({'release':sha}).encode(),
                   object_key(382,sha):release, object_key(382,key):layout}

        class Storage:
            async def get_if_present(self, key):
                return {'body': objects[key]} if key in objects else None

        super().__init__('mysql://localhost/product', 'mysql://localhost/crawl', Storage())

    async def _current_layout_documents(self, product_id):
        return [dict(id=51, type='clause', sha256=self.digest)]



class ConversationMaterialsTests(unittest.TestCase):
    def test_direct_reads_are_scoped_to_the_explicit_product_version(self):
        documents = MaterialDocuments()
        products = MaterialProducts()
        service = InsuranceService(products, documents=documents)
        self.assertEqual(service.get_product(382), products.get(382))
        diagnosis = service.diagnose_product_materials(382)
        self.assertEqual(diagnosis['current_documents'][0]['document_id'], 51)
        self.assertEqual(diagnosis['historical_documents'][0]['document_id'], 52)
        read_args = dict(document_id=51, section='1.2', page=1)
        request = ProductDocumentRead(**read_args)
        self.assertEqual(asyncio.run(service.read_product_document(383, request))['code'], 'document_outside_product')
        direct = asyncio.run(service.read_product_document(382, request))
        handlers = tools_by_name(ConversationTools(products, None, None, 382, {}, documents=documents))
        self.assertEqual(direct, handlers['read_product_document'](read_args))
        self.assertEqual(diagnosis, handlers['diagnose_product_materials']({}))
        self.assertEqual(direct['source_sha256'], documents.digest)
        self.assertEqual(direct['document']['snapshot_id'], 17)
        self.assertEqual(direct['chunks'][0]['file_url'], '/api/documents/51/file#page=1')

    def test_diagnosis_keeps_disclosure_official_result_and_document_versions_separate(self):
        tools = ConversationTools(MaterialProducts(), None, None, None, {})
        handlers = tools_by_name(tools)
        diagnose = handlers['diagnose_product_materials']
        self.assertEqual(diagnose({})['code'], 'product_required')
        handlers['select_insurance_product']({'product_id': 382})
        receipt = diagnose({})
        self.assertEqual(receipt['product_id'], 382)
        record, = receipt['association_records']
        self.assertEqual((record['association_record_id'], record['filing_number']), ('TERMS001', '保险备案第021号'))
        self.assertEqual(record['latest_attempt']['reason'], 'timeout')
        materials = {material['type']: material for material in receipt['materials']}
        self.assertEqual(materials['clause']['status'], 'downloaded')
        self.assertEqual(materials['clause']['officialResult'], {
            'status': 'download_failed', 'reason': '新版附件 HTTP 502', 'taskId': 56,
        })
        self.assertEqual(materials['rate_table']['officialResult']['status'], 'not_provided')
        self.assertEqual(materials['cash_value_table']['associationDisclosure']['status'], 'unknown')
        self.assertEqual(materials['prospectus']['officialResult']['status'], 'attribution_pending')
        self.assertEqual(receipt['current_documents'][0]['document_id'], 51)
        self.assertEqual(receipt['historical_documents'][0]['snapshot_id'], 18)

    def test_document_reads_published_pdf_and_cites_the_exact_page(self):
        documents = MaterialDocuments()
        tools = ConversationTools(MaterialProducts(), None, None, 382, {}, documents=documents)
        handlers = tools_by_name(tools)
        read = handlers['read_product_document']
        self.assertEqual(read({'document_id': 990})['code'], 'document_outside_product')
        receipt = read({'document_id': 51, 'section': '1.2', 'page': 1})
        self.assertEqual((receipt['document']['version_status'], receipt['source_sha256']),
                         ('current', documents.digest))
        chunk, = receipt['chunks']
        self.assertIn('No payment for the excluded events.', chunk['raw_text'])
        self.assertEqual(chunk['file_url'], '/api/documents/51/file#page=1')
        self.assertTrue(chunk['source_spans'])
        self.assertEqual(tools.receipt()['evidence'][0]['pages'], [1])
        self.assertEqual(read({'document_id': 51, 'page': 2})['code'], 'page_out_of_range')
        handlers['select_insurance_product']({'product_id': 383})
        self.assertEqual(read({'document_id': 51})['code'], 'document_outside_product')
        self.assertEqual(tools.receipt()['evidence'], [])

    def test_embedded_chat_readback_preserves_citation_and_rejects_wrong_saved_hash(self):
        class Runner(ControlledRunner):
            def __call__(self, message, instructions, conversation_id, turn_id, checkpoint, tools, **kwargs):
                handlers = {item['schema']['name']: item['handler'] for item in tools}
                versions = handlers['diagnose_product_materials']({})
                document_id = versions['current_documents'][0]['document_id']
                result = handlers['read_product_document']({'document_id': document_id, 'page': 1})
                return self.complete(conversation_id, checkpoint, message, json.dumps(result, ensure_ascii=False))

        saved = json.dumps(dict(schema='document-content-v1', document_id=51, source_sha256='0' * 64)).encode()
        documents = MaterialDocuments(saved=saved)
        runner = Runner()
        with tempfile.TemporaryDirectory() as directory:
            service = ConversationService(directory, runner, runner, documents=documents)
            app = create_app(internal_api_token='test', product_service=MaterialProducts(), illustration_reader=read,
                             illustration_lookup=lookup, conversation_service=service)
            with TestClient(app, headers={'Authorization': 'Bearer test'}) as api:
                response = api.post('/api/insurance/chat', json={'request_id': 'materials', 'product_id': 382,
                                                                'message': '查当前版本 PDF 第一页'})
                self.assertEqual(response.status_code, 200, response.text)
                turn = response.json()
                content = json.loads(turn['answer'])
                self.assertEqual(content['code'], 'document_storage_unavailable')
                self.assertFalse(turn['evidence'])
                repeat = api.get(f"/api/insurance/conversations/{turn['conversation_id']}").json()
                self.assertEqual(repeat['turns'][0]['evidence'], turn['evidence'])
