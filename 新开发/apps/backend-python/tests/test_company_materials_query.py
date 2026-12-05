import asyncio
import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi.testclient import TestClient

from baoxian_api.app import create_app
from baoxian_api.company_dossier import RetainedSecuritiesFilings
from baoxian_api.company_materials import CompanyMaterials, RetainedSolvencyReports
from baoxian_api.conversation_crawl import TenantCrawlAccess
from baoxian_api.identity import TenantPrincipal, tenant_owner_key
from baoxian_api.insurance_conversation import ConversationService, ConversationTools
from baoxian_api.insurance_mcp import build_server
from baoxian_api.tasks import TaskNotFoundError
from test_dividend_queries import COMPANY_ID, DividendProducts, HistoryFixture, companies
from test_insurance_conversation import ControlledRunner, lookup, read
from test_company_disclosure_analytics import report
from test_up14_identity_dividends import OFFICIAL_NAME, chinalife_snapshots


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
    def __init__(self, query=None):
        super().__init__()
        self.query = query if query is not None else {'categories': ['product_catalog'], 'receipt_id': 4}
        self.detail_args = {}

    def __call__(self, message, instructions, conversation_id, turn_id, checkpoint, tools, **kwargs):
        handlers = {item['schema']['name']: item['handler'] for item in tools}
        result = handlers['get_insurance_company_materials']({
            'company_id': COMPANY_ID, 'query': self.query, **self.detail_args,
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
    owner_key = tenant_owner_key(TenantPrincipal(tenant_id='A', principal_id='person-a', client_id='workbuddy'))

    receipt = dict(id=4, type='company_documents', status='completed', config={'private': True},
                   scope=dict(company={'id': COMPANY_ID}, acquisition={'categories': ['clause'], 'source': 'official_documents'},
                              products=[{'id': 1}], _insuranceSubmission={'owner_key': owner_key}))
    def get_task(task_id, *, owner_key=None):
        allowed_owner = receipt['scope']['_insuranceSubmission']['owner_key']
        if task_id != 4 or owner_key not in (None, allowed_owner):
            raise TaskNotFoundError(task_id)
        return receipt

    tasks.get.side_effect = get_task
    return products, documents, tasks, fixture


class CompanyMaterialsQueryTests(unittest.TestCase):
    def test_agent_keeps_current_quarter_inline_for_large_retained_archive(self):
        products, documents, tasks, history = query_services()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / 'a').mkdir()
        (root / 's').mkdir()
        period = '2025-Q2'
        for index in range(26):
            if index == 25:
                version, core, comprehensive = 'corrected', '143.27', '219.54'
            else:
                version, core, comprehensive = 'original', '121.39', '183.41'
            original = f'published original {index}'.encode()
            digest = sha256(original).hexdigest()
            path = f's/report-{index}.pdf'
            (root / path).write_bytes(original)
            item = report(period, version, company_id=COMPANY_ID, value=core)
            item['resultPath'] = f'a/{index:02d}.json'
            item['original'].update(sha256=digest, path=path, sizeBytes=len(original))
            item['facts']['comprehensiveSolvencyRatio'].update(value=comprehensive, rawValue=comprehensive + '%')
            for field in ('coreSolvencyRatio', 'comprehensiveSolvencyRatio'):
                item['facts'][field]['evidence'] = {**item['original'], 'page': 7, 'row': field, 'column': '本季度数'}
            (root / item['resultPath']).write_text(json.dumps(item, ensure_ascii=False), encoding='utf-8')
        later = report('2025-Q3', 'original', company_id=COMPANY_ID, value='199.77')
        (root / later['resultPath']).write_text(json.dumps(later), encoding='utf-8')
        query = {'categories': ['solvency'], 'report_period': period}
        runner = QueryRunner(query)
        service = CompanyMaterials(companies(), products, documents, tasks, history, solvency=RetainedSolvencyReports([root]))
        conversation = ConversationService(root / 'chat', runner, runner, company_materials=service)
        app = create_app(internal_api_token='test', conversation_service=conversation, company_materials=service)
        current_url = f'{PATH}/solvency-originals/{digest}'
        with TestClient(app, headers={'Authorization': 'Bearer test'}) as api:
            full = api.get(PATH, params={'categories': 'solvency', 'report_period': period})
            self.assertEqual(full.status_code, 200, full.text)
            scope, = full.json()['coverage']['scopes']
            self.assertEqual(len(scope['items']), 26)

            response = api.post('/api/insurance/chat', json={'request_id': 'large-solvency', 'message': '查看本季偿付'})
            self.assertEqual(response.status_code, 200, response.text)
            turn = response.json()
            preview = turn['answer'][:1500]
            self.assertTrue(all(value in preview for value in ('143.27', '219.54', current_url)),
                            f"Current ratios and original missing from preview (total {len(turn['answer'])} chars)")
            self.assertLessEqual(len(turn['answer']), 8000)
            projection = json.loads(turn['answer'])
            self.assertNotIn('121.39', turn['answer'])
            self.assertEqual(api.get(projection['full_result_url']).json(), full.json())
            self.assertEqual(api.get(current_url).content, original)
            self.assertEqual(api.get(current_url, headers={'Authorization': 'Bearer wrong'}).status_code, 401)
            self.assertEqual(api.get(current_url.replace(f'/companies/{COMPANY_ID}/', '/companies/72/')).status_code, 404)
            saved = api.get('/api/insurance/conversations/' + turn['conversation_id']).json()
            self.assertEqual(saved['turns'][0]['evidence'], turn['evidence'])
            self.assertEqual({citation['original_url'] for citation in turn['evidence']},
                             {citation['original_url'] for citation in full.json()['citations']})

            self.assertEqual(projection['current_solvency'][0]['facts']['coreSolvencyRatio']['evidence']['page'], 7)
            self.assertEqual(projection['current_solvency'][0]['version'], 'corrected')

            def agent_reply(request_id):
                response = api.post('/api/insurance/chat', json={'request_id': request_id, 'message': '按范围取证'})
                self.assertEqual(response.status_code, 200, response.text)
                answer = response.json()['answer']
                self.assertLessEqual(len(answer), 8000)
                return json.loads(answer)

            historical = []
            offset = 0
            while offset is not None:
                runner.detail_args = {'detail': 'solvency_history', 'offset': offset}
                detail = agent_reply(f'solvency-history-{offset}')
                historical.extend(detail['solvency_history'])
                next_offset = detail['page']['next_offset']
                if next_offset is not None:
                    self.assertGreater(next_offset, offset)
                offset = next_offset
            self.assertEqual(len(historical), 25)
            expected_urls = {citation['original_url'] for citation in full.json()['citations'] if not citation['current']}
            self.assertEqual({row['original_url'] for row in historical}, expected_urls)
            self.assertTrue(all(not row['current'] and row['report_period'] == period for row in historical))
            self.assertEqual(historical[0]['facts']['coreSolvencyRatio']['value'], '121.39')

            runner.detail_args = {'detail': 'coverage'}
            coverage, = agent_reply('solvency-coverage')['coverage']
            self.assertEqual(coverage['report_period'], period)
            self.assertEqual(coverage['status'], scope['status'])
            self.assertEqual(coverage['item_count'], 26)

            runner.detail_args = {}
            runner.query = {'view': 'dossier', 'start_period': period, 'end_period': period}
            dossier = agent_reply('solvency-dossier')
            current, = dossier['current_solvency']
            self.assertEqual((current['report_period'], current['original_url']), (period, current_url))
            quarters = api.get(dossier['full_result_url']).json()['quarters']
            self.assertEqual(len(quarters[0]['reports']), 26)
            runner.detail_args = {'detail': 'coverage'}
            period_coverage = agent_reply('dossier-coverage')['coverage'][0]
            self.assertEqual(period_coverage['report_period'], period)
            self.assertEqual(period_coverage['missing_fields'], quarters[0]['missing_fields'])

        async def read_business_mcp():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test',
                                         headers={'Authorization': 'Bearer test'}) as http:
                return await build_server(http).call_tool('get_insurance_company_materials', {
                    'company_id': COMPANY_ID, 'query': query,
                })

        business_mcp = asyncio.run(read_business_mcp())
        self.assertEqual(business_mcp.structuredContent, full.json())

    def test_official_dividend_name_preserves_agent_result_and_pinned_original(self):
        products, documents, tasks, history = query_services()
        snapshots = chinalife_snapshots(company_id=COMPANY_ID, product_id=None, name=OFFICIAL_NAME)
        snapshots[1]['source'].update(sha256=DIGEST, bytes=len(ORIGINAL), storageKey='dividend-original')
        history.snapshots.extend(snapshots)
        query = {'official_product_name': OFFICIAL_NAME, 'dividend_snapshot_id': 22}
        runner = QueryRunner(query)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        registry = companies()
        service = CompanyMaterials(registry, products, documents, tasks, history)
        conversation = ConversationService(root, runner, runner, company_materials=service)
        app = create_app(internal_api_token='test', company_service=registry, product_service=products,
                         document_service=documents, task_service=tasks, dividend_history=history,
                         illustration_reader=read, illustration_lookup=lookup, conversation_service=conversation,
                         company_materials=service)
        with TestClient(app, headers={'Authorization': 'Bearer test'}) as api:
            response = api.get(PATH, params=query)
            self.assertEqual(response.status_code, 200, response.text)
            materials = response.json()
            self.assertTrue(materials['coverage']['official_product_match']['has_retained_result'])
            chat = api.post('/api/insurance/chat', json={'request_id': 'official-dividend', 'message': OFFICIAL_NAME})
            self.assertEqual(chat.status_code, 200, chat.text)
            turn = chat.json()
            self.assertEqual(json.loads(turn['answer']), materials)
            self.assertIn(DIGEST, json.dumps(turn['evidence']))
            pinned = next(citation for citation in materials['citations'] if citation['snapshot_id'] == 22)
            self.assertEqual(api.get(pinned['original_url']).content, ORIGINAL)
            self.assertEqual(api.get(pinned['original_url'].replace('/71/', '/72/')).status_code, 404)
        tasks.create_company_task.assert_not_called()

    def test_original_and_dossier_survive_individual_retained_source_failures(self):
        products, documents, tasks, history = query_services()
        documents.get_product_material_original.return_value['filename'] = None
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        manifest = root / 'securities.json'
        manifest.write_text(json.dumps([{
            'company_id': COMPANY_ID, 'period': '2026-Q3', 'original': {
                'path': 'missing.pdf', 'url': 'https://example.test/missing.pdf', 'sha256': DIGEST,
            },
        }]), encoding='utf-8')
        service = CompanyMaterials(companies(), products, documents, tasks, history,
                                   catalog_roots=[root / 'missing'], securities=RetainedSecuritiesFilings(manifest))
        app = create_app(internal_api_token='test', company_materials=service)
        with TestClient(app, headers={'Authorization': 'Bearer test'}, raise_server_exceptions=False) as api:
            response = api.get(f'{PATH}/originals/52')
            self.assertEqual(response.status_code, 200)
            self.assertIn('document-52.pdf', response.headers['Content-Disposition'])
            response = api.get(PATH, params={'view': 'dossier'})
            self.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            catalog = next(row for row in result['coverage']['scopes'] if row['source'] == 'official_catalog')
            self.assertEqual(catalog['status'], 'failed')
            self.assertEqual(result['quarters'][0]['securities_status'], 'failed')
            self.assertTrue(result['product_archive']['series'])

    def test_dossier_shows_securities_filing_and_unacquired_solvency_separately(self):
        products, documents, tasks, history = query_services()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / 'd').mkdir()
        (root / 'd' / 'discovery.json').write_text(json.dumps({
            'companyId': COMPANY_ID, 'kind': 'solvency', 'periods': ['2026-Q3'], 'status': 'searched',
            'candidates': [{'candidateId': 'retained-listing', 'reportPeriod': '2026-Q3'}],
        }), encoding='utf-8')
        (root / 'securities.pdf').write_bytes(ORIGINAL)
        manifest = root / 'manifest.json'
        manifest.write_text(json.dumps([{
            'company_id': COMPANY_ID, 'period': '2026-Q3', 'original': {
                'path': 'securities.pdf', 'url': 'https://example.test/securities.pdf', 'sha256': DIGEST,
            },
        }]), encoding='utf-8')
        registry = companies()
        company = next(row for row in registry.list() if row['id'] == COMPANY_ID)
        cover = SimpleNamespace(extract_text=lambda: f"{company['name']} 2026 年第三季度报告")
        service = CompanyMaterials(registry, products, documents, tasks, history,
                                   solvency=RetainedSolvencyReports([root]), securities=RetainedSecuritiesFilings(manifest))
        app = create_app(internal_api_token='test', company_materials=service)
        with patch('baoxian_api.company_securities_filing.PdfReader', return_value=SimpleNamespace(pages=[cover])), \
                TestClient(app, headers={'Authorization': 'Bearer test'}) as api:
            response = api.get(PATH, params={'view': 'dossier'})
            self.assertEqual(response.status_code, 200, response.text)
            quarter, = response.json()['quarters']
            self.assertEqual((quarter['period'], quarter['status'], quarter['securities_status']),
                             ('2026-Q3', 'not_acquired', 'partial'))
            filing, = quarter['securities_filings']
            self.assertNotIn('path', filing['original'])
            url = filing['original']['original_url']
            self.assertEqual(api.get(url).content, ORIGINAL)
            self.assertEqual(api.get(url.replace('/71/', '/72/')).status_code, 404)
            (root / 'securities.pdf').write_bytes(b'tampered')
            self.assertEqual(api.get(url).json()['code'], 'original_integrity_error')

    def test_dossier_agent_cites_profile_events_revised_report_and_dividend_snapshots(self):
        products, documents, tasks, history = query_services()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / 'a').mkdir()
        (root / 's').mkdir()
        (root / 's' / 'current.pdf').write_bytes(ORIGINAL)
        for label, value in [('original', '120'), ('corrected', '125.20')]:
            item = report('2026-Q3', label, company_id=COMPANY_ID, value=value)
            item['original'].update(sha256=DIGEST, path='s/current.pdf', sizeBytes=len(ORIGINAL))
            (root / item['resultPath']).write_text(json.dumps(item), encoding='utf-8')
        source = dict(url='https://example.test/profile', sha256=DIGEST, objectKey='internal-key',
                      capturedAt='2026-01-01T00:00:00Z', contentType='application/pdf')
        company = {'id': COMPANY_ID, 'name': companies().list()[0]['name']}

        def profile_read(company_id, *, as_of, institution_key):
            self.assertIsNone(institution_key)
            self.assertEqual(company_id, COMPANY_ID)
            facts = [dict(kind=kind, id=number, value={'name': kind}, temporalStatus='effective',
                          locator={'page': number}, source=source.copy()) for number, kind in enumerate(
                              ('legal_entity', 'shareholding'), 1)]
            return dict(company=company, asOf=as_of.isoformat(), facts=facts, priorObservations=[], undatedFacts=[],
                        supersededFacts=[], expiredFacts=[], futureFacts=[], priorEvents=[dict(id=3, kind='institution_event', value={'event': 'rename'},
                            temporalStatus='prior_event', locator={'page': 4}, source=source.copy())], coverage={})

        async def profile_original(company_id, fact_id):
            if company_id != COMPANY_ID or fact_id not in (1, 2, 3):
                raise LookupError(fact_id)
            return {'body': ORIGINAL, 'contentType': 'application/pdf'}

        query = {'view': 'dossier', 'as_of': '2025-12-31', 'product_id': 1,
                 'start_period': '2026-Q3', 'end_period': '2026-Q3', 'start_year': 2025, 'end_year': 2025}
        runner = QueryRunner(query)
        service = CompanyMaterials(companies(), products, documents, tasks, history, solvency=RetainedSolvencyReports([root]),
                                   profile=SimpleNamespace(read=profile_read, read_original=profile_original))
        conversation = ConversationService(root / 'chat', runner, runner, company_materials=service)
        app = create_app(internal_api_token='test', conversation_service=conversation, company_materials=service)
        with TestClient(app, headers={'Authorization': 'Bearer test'}) as api:
            response = api.get(PATH, params=query)
            self.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            event, = result['profile']['priorEvents']
            self.assertEqual(event['kind'], 'institution_event')
            self.assertNotIn('objectKey', event['source'])
            url = event['source']['original_url']
            self.assertEqual(api.get(url).content, ORIGINAL)
            self.assertEqual(api.get(url.replace('/71/', '/72/')).status_code, 404)
            reports = result['quarters'][0]['reports']
            self.assertEqual({row['candidate']['version']: (row['current'], row['facts']['coreSolvencyRatio']['value'])
                              for row in reports}, {'original': (False, '120'), 'corrected': (True, '125.20')})
            current, = [row for row in reports if row['current']]
            self.assertEqual(api.get(current['original']['original_url']).content, ORIGINAL)
            filtered = api.get(PATH, params={'view': 'dossier', 'report_period': '2026-Q3',
                                             'as_of': '2025-12-31'}).json()
            self.assertTrue(all(item['company_id'] == COMPANY_ID for item in filtered['citations']))
            solvency, = [item for item in filtered['citations'] if item['category'] == 'solvency']
            self.assertTrue(solvency['current'])
            citation = next(row for row in result['citations'] if row['category'] == 'dividend_statistics')
            self.assertTrue(citation['source_url'].startswith('https://'))
            turn = api.post('/api/insurance/chat', json={'request_id': 'up-12', 'message': '查看全景'}).json()
            answer = json.loads(turn['answer'])
            self.assertEqual(answer['current_solvency'][0]['original_url'], current['original']['original_url'])
            self.assertEqual(api.get(answer['full_result_url']).json(), result)
            self.assertIn(citation, turn['evidence'])
            self.assertIn(url, json.dumps(turn['evidence']))

    def test_dossier_combines_temporal_profile_periods_and_exact_product_version(self):
        products, documents, tasks, history = query_services()
        service = CompanyMaterials(companies(), products, documents, tasks, history)
        app = create_app(internal_api_token='test', company_materials=service)
        with TestClient(app, headers={'Authorization': 'Bearer test'}) as api:
            response = api.get(PATH, params={
                'view': 'dossier', 'as_of': '2025-12-31', 'product_id': 1,
                'start_period': '2026-Q2', 'end_period': '2026-Q3',
                'start_year': 2024, 'end_year': 2025,
            })
            self.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            self.assertEqual(result['company']['id'], COMPANY_ID)
            self.assertEqual(result['profile']['asOf'], '2025-12-31')
            self.assertEqual(result['profile']['coverage']['shareholding']['status'], 'unknown')
            self.assertEqual([(row['period'], row['status']) for row in result['quarters']], [
                ('2026-Q2', 'coverage_unknown'), ('2026-Q3', 'coverage_unknown'),
            ])
            self.assertEqual([row['report_year'] for row in result['dividend_statistics']['years']], [2024, 2025])
            series, = result['product_archive']['series']
            version, = series['versions']
            self.assertEqual(version['product_id'], 1)
            self.assertEqual(api.get(result['product_archive']['series'][0]['versions'][0]['attachments'][0]
                                     ['originals'][0]['original_url']).content, ORIGINAL)
            self.assertEqual(api.get(PATH, params={'view': 'dossier', 'start_period': '2026-Q2'}).status_code, 400)
            self.assertEqual(api.get(PATH, params={'view': 'dossier', 'product_id': 999}).status_code, 404)
        tasks.create_company_task.assert_not_called()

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

    def test_tenant_submission_receipt_uses_the_authenticated_owner(self):
        products, documents, tasks, fixture = query_services()
        products.list = lambda *, company_id: [products.get(1)] if company_id == COMPANY_ID else []
        registry = SimpleNamespace(list=lambda: [
            dict(id=COMPANY_ID, name=companies().list()[0]['name'], officialSiteUrl='https://example.test'),
            dict(id=72, name='another company'),
        ])
        service = CompanyMaterials(registry, products, documents, tasks, fixture)
        owner = TenantPrincipal(tenant_id='first', principal_id='owner', client_id='web')
        other = TenantPrincipal(tenant_id='second', principal_id='owner', client_id='web')
        peer = TenantPrincipal(tenant_id='first', principal_id='peer', client_id='web')
        credentials = Mock()
        credentials.resolve.side_effect = {'owner': owner, 'other': other, 'peer': peer}.get
        receipts = {}

        async def create(company, selected, *, submission):
            receipt = dict(id=4, type='company_documents', status='queued',
                           scope=dict(company=company, products=selected))
            receipts[4] = (submission.owner_key, receipt)
            return receipt

        def get(task_id, *, owner_key=None):
            stored_owner, receipt = receipts.get(task_id, (None, None))
            if receipt is None or owner_key not in (None, stored_owner):
                raise TaskNotFoundError(task_id)
            return receipt

        tasks.create_company_task = AsyncMock(side_effect=create)
        tasks.replay_company_submission = AsyncMock(return_value=None)
        tasks.get.side_effect = get
        access = TenantCrawlAccess(tasks, registry, products, {'first': {'web'}}, credentials=credentials)
        app = create_app(internal_api_token='test', company_materials=service,
                         client_credentials=credentials, crawl_access=access)

        with TestClient(app) as api:
            response = api.post('/api/insurance/crawl-tasks', headers={'Authorization': 'Bearer owner'},
                                json={'product_ids': [1], 'request_id': 'test-batch'})
            self.assertEqual(response.status_code, 202, response.text)
            task_id = response.json()['task_id']
            params = {'receipt_id': task_id, 'categories': 'product_catalog'}
            response = api.get(PATH, params=params, headers={'Authorization': 'Bearer owner'})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['receipt']['task_id'], task_id)
            self.assertIn('clause', response.json()['receipt']['categories'])
            self.assertEqual(api.get(PATH, params=params, headers={'Authorization': 'Bearer test'}).status_code, 200)
            for token in ('other', 'peer'):
                response = api.get(PATH, params=params, headers={'Authorization': f'Bearer {token}'})
                self.assertEqual(response.status_code, 404, response.text)
            self.assertEqual(api.get('/api/insurance/companies/72/materials', params=params,
                                     headers={'Authorization': 'Bearer owner'}).status_code, 404)

        for principal, available in ((owner, True), (peer, False), (None, False)):
            tools = ConversationTools(products, read, lookup, None, {}, company_materials=service,
                                      principal=principal)
            result = tools._company_materials({
                'company_id': COMPANY_ID, 'query': {'categories': ['product_catalog'], 'receipt_id': task_id},
            })
            self.assertEqual('receipt' in result, available)
            if not available:
                self.assertEqual(result['code'], 'not_found')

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
