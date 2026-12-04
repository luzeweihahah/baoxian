import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient

from baoxian_api.app import create_app
from baoxian_api.company_materials import CompanyMaterials, RetainedSolvencyReports
from baoxian_api.insurance_conversation import ConversationService
from baoxian_api.tasks import TaskNotFoundError
from test_dividend_queries import COMPANY_ID, DividendProducts, HistoryFixture, companies
from test_insurance_conversation import ControlledRunner, lookup, read


PATH = f'/api/insurance/companies/{COMPANY_ID}/materials'
ORIGINAL = b'official original'
DIGEST = sha256(ORIGINAL).hexdigest()


class QueryProducts(DividendProducts):
    def list_catalog_products(self, company_id, *, product_id=None, include_records=False):
        ids = [1, 2] if product_id is None else [product_id]
        return [dict(item, salesStatus='off_sale') for item_id in ids
                for item in super().list_catalog_products(company_id, product_id=item_id)]

    def list_material_checks(self, company_id, *, product_id=None):
        return {}


class QueryRunner(ControlledRunner):
    def __call__(self, message, instructions, conversation_id, turn_id, checkpoint, tools, **kwargs):
        handlers = {item['schema']['name']: item['handler'] for item in tools}
        result = handlers['get_insurance_company_materials']({
            'company_id': COMPANY_ID, 'query': {'categories': ['product_catalog'], 'receipt_id': 4},
        })
        return self.complete(conversation_id, checkpoint, message, json.dumps(result, ensure_ascii=False))


def query_sources():
    return [dict(documentId=52, productId=1, type='clause', sha256=DIGEST,
                 storageKey='internal', mimeType='application/pdf', size=len(ORIGINAL), linkStatus='historical',
                 productUrl='https://example.test/product', filename='clause.pdf',
                 sourceUrl='https://example.test/disclosure', downloadUrl='https://example.test/clause.pdf',
                 snapshotKind='html', snapshotKey='internal-snapshot', pageTitle='disclosure',
                 supportingText='historical version', sourceId=18, taskId=4, fetchedAt='2026-10-03T00:00:00Z',
                 productIds=[1])]


def query_services():
    fixture = HistoryFixture()
    products = QueryProducts()
    documents = SimpleNamespace(
        list_product_material_sources=AsyncMock(return_value=query_sources()),
        get_product_material_original=AsyncMock(return_value={
            'body': ORIGINAL, 'contentType': 'application/pdf', 'filename': 'clause.pdf',
        }),
        list_task_material_sources=AsyncMock(return_value=query_sources()),
        list_failures=AsyncMock(return_value=[]),
    )
    documents.storage = SimpleNamespace(get=AsyncMock(return_value={'body': ORIGINAL}))
    tasks = Mock()
    receipt = dict(id=4, type='company_documents', status='completed', config={'private': True},
                   scope=dict(company={'id': COMPANY_ID}, acquisition={'categories': ['clause'], 'source': 'official_documents'},
                              products=[{'id': 1}], _insuranceSubmission={'owner_key': 'private'}))
    def get_task(task_id):
        if task_id != 4:
            raise TaskNotFoundError(task_id)
        return receipt

    tasks.get.side_effect = get_task
    return products, documents, tasks, fixture


class CompanyMaterialsQueryTests(unittest.TestCase):
    def test_http_and_conversation_return_the_same_retained_versions_and_receipt(self):
        products, documents, tasks, fixture = query_services()
        runner = QueryRunner()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        registry = companies()
        service = CompanyMaterials(registry, products, documents, tasks, fixture)
        conversation = ConversationService(root, runner, runner, company_materials=service)
        app = create_app(internal_api_token='test', company_service=registry, product_service=products,
                         document_service=documents, task_service=tasks, dividend_history=fixture,
                         illustration_reader=read, illustration_lookup=lookup, conversation_service=conversation,
                         company_materials=service)
        with TestClient(app, headers={'Authorization': 'Bearer test'}) as api:
            response = api.get(PATH, params={'categories': 'product_catalog', 'receipt_id': 4})
            self.assertEqual(response.status_code, 200, response.text)
            materials = response.json()
            self.assertEqual(materials['company']['id'], COMPANY_ID)
            self.assertEqual(materials['receipt']['task_id'], 4)
            self.assertNotIn('config', materials['receipt'])
            original = materials['product_archive']['originals'][DIGEST]
            self.assertNotIn('storage_key', original)
            self.assertEqual(api.get(f'{PATH}/originals/52').content, ORIGINAL)
            self.assertIn('product_catalog', {scope['category'] for scope in materials['coverage']['scopes']})
            chat = api.post('/api/insurance/chat', json={'request_id': 'up-06', 'message': 'Find the retained clause'})
            self.assertEqual(chat.status_code, 200, chat.text)
            turn = chat.json()
            self.assertEqual(json.loads(turn['answer']), materials)
            self.assertIn(DIGEST, json.dumps(turn['evidence']))
            saved = api.get('/api/insurance/conversations/' + turn['conversation_id']).json()
            self.assertEqual(saved['turns'][0]['evidence'], turn['evidence'])
            self.assertEqual(api.get(PATH, params={'receipt_id': 9}).status_code, 404)
            self.assertEqual(api.get('/api/insurance/companies/72/materials', params={
                'receipt_id': 4, 'categories': 'product_catalog',
            }).status_code, 404)
            self.assertEqual(api.get(PATH, params={
                'receipt_id': 4, 'product_id': 2, 'categories': 'product_catalog',
            }).status_code, 404)
            self.assertEqual(api.get(PATH, params={'product_id': 999}).status_code, 404)
            self.assertEqual(api.get(PATH, params={'report_year': 1111}).status_code, 400)
            self.assertEqual(api.get(PATH, params={'categories': 'unknown'}).status_code, 400)
            self.assertEqual(api.get(PATH, headers={'Authorization': 'Bearer wrong'}).status_code, 401)
        tasks.create_company_task.assert_not_called()

    def test_pinned_dividend_and_solvency_originals_are_exact_and_company_scoped(self):
        products, documents, tasks, fixture = query_services()
        old = next(item for item in fixture.snapshots if item['id'] == 12)
        old['source'].update(sha256=DIGEST, bytes=len(ORIGINAL))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / 'a').mkdir()
        (root / 's').mkdir()
        retained = root / 's' / 'corrected.pdf'
        retained.write_bytes(ORIGINAL)
        for version, date, digest, name in [
            ('original', '2026-10-30', '0' * 64, 'original.pdf'),
            ('corrected', '2026-11-02', DIGEST, retained.name),
        ]:
            report = dict(companyId=COMPANY_ID, resultPath=f'a/{version}.json', status='acquired',
                          capturedAt=f'{date}T00:00:00Z',
                          candidate=dict(kind='solvency', reportPeriod='2026-Q3', version=version, disclosedOn=date),
                          original=dict(sha256=digest, url='https://example.test/reports/' + name,
                                        path='s/' + name, sizeBytes=len(ORIGINAL)),
                          facts=dict(coreSolvencyRatio={'raw': '225.02%', 'page': 2},
                                     comprehensiveSolvencyRatio={'raw': '317.40%', 'page': 2}))
            (root / report['resultPath']).write_text(json.dumps(report), encoding='utf-8')
        registry = companies()
        service = CompanyMaterials(registry, products, documents, tasks, fixture,
                                   solvency=RetainedSolvencyReports([root]))
        app = create_app(internal_api_token='test', company_service=registry, product_service=products,
                         document_service=documents, dividend_history=fixture, company_materials=service)
        with TestClient(app, headers={'Authorization': 'Bearer test'}) as api:
            dividend = api.get(PATH, params={'report_year': 2025, 'dividend_snapshot_id': 12}).json()
            citation, = dividend['citations']
            self.assertEqual((citation['snapshot_id'], citation['version'], citation['current']), (12, 1, False))
            self.assertEqual(api.get(citation['original_url']).content, ORIGINAL)
            self.assertEqual(api.get(citation['original_url'].replace('/71/', '/72/')).status_code, 404)
            dedicated = api.get(f'/api/insurance/companies/{COMPANY_ID}/dividends/series',
                                params={'series_name': old['productName'], 'snapshot_id': 12, 'report_year': 2025})
            self.assertEqual(dedicated.status_code, 200, dedicated.text)
            self.assertEqual(dedicated.json()['disclosures'][0]['source']['sha256'], citation['sha256'])
            solvency = api.get(PATH, params={'report_period': '2026-Q3'}).json()
            reports = {item['version']: item for item in solvency['citations']}
            self.assertFalse(reports['original']['current'])
            self.assertTrue(reports['corrected']['current'])
            url = reports['corrected']['original_url']
            self.assertEqual(api.get(url).content, ORIGINAL)
            self.assertEqual(api.get(url.replace('/71/', '/72/')).status_code, 404)
            retained.write_bytes(b'tampered')
            self.assertEqual(api.get(url).json()['code'], 'original_integrity_error')
            self.assertEqual(api.get(PATH, params={'report_period': '2026-Q2'}).json()
                             ['coverage']['scopes'][0]['status'], 'coverage_unknown')
