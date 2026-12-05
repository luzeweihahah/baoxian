import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from baoxian_api.company_gateway import CompanyHttpGateway
from baoxian_api.company_material_coverage import CompanyMaterialCoverage
from baoxian_api.company_materials import CompanyMaterials, CompanyMaterialsQuery
from baoxian_api.dividend.history import read_dividend_original


COMPANY = '中国人寿保险股份有限公司'
PRODUCT = '国寿鑫耀呈祥年金保险（分红型）（2024版）'
ROOT = 'https://www.e-chinalife.com'
DIVIDEND = ROOT + '/xxpl/fhxhlsxlpl/'
SOLVENCY = ROOT + '/tzzgx/tzzgx/dqbg/cfnljbzy/'
SERVICE = '/jw/web/json/plugin/com.smartoffice.bonusrate.BonusRateWebPlugin/service'


class MemoryHistory:
    def __init__(self):
        self.snapshots = []

    def list(self):
        return [{'id': 9, 'name': COMPANY}]

    def publish(self, company_id, name, source, rows, association):
        item = dict(id=len(self.snapshots) + 1, companyId=company_id, productName=name or None,
                    version=1, current=True, source=source, rows=rows, association=association,
                    capturedAt='2026-12-04T00:00:00Z')
        self.snapshots.append(item)
        return {'id': item['id'], 'version': 1, 'created': True}

    def read(self, company_id, *, snapshot_id=None):
        return [item for item in self.snapshots if item['companyId'] == company_id
                and (item['current'] if snapshot_id is None else item['id'] == snapshot_id)]


class MemoryObjects:
    def __init__(self):
        self.objects = {}

    async def put_if_absent(self, key, body, mime):
        self.objects.setdefault(key, body)

    async def get(self, key):
        return {'body': self.objects[key]}


class ChinaLifeDividendTest(unittest.IsolatedAsyncioTestCase):
    async def test_dedicated_worker_passes_selections_to_legal_entity_dispatch(self):
        from baoxian_api.worker import DIVIDEND_JOB, create_dividend_worker

        acquisition = SimpleNamespace(process=AsyncMock(return_value={'status': 'completed'}))
        release = AsyncMock()
        lock = SimpleNamespace(acquire=AsyncMock(return_value=release))
        with patch('baoxian_api.worker.Worker') as constructor:
            create_dividend_worker('test', 'redis://test', acquisition, lock)
        consume = constructor.call_args.args[1]
        selection = {'productCode': 'SJJ', 'reportYear': 2025}
        job = SimpleNamespace(name=DIVIDEND_JOB, data={'companyId': 9, 'productSelections': [selection]})
        self.assertEqual(await consume(job, None), {'status': 'completed'})
        acquisition.process.assert_awaited_once_with(9, names=None, selections=[('SJJ', 2025)])
        release.assert_awaited_once()

    def test_dividend_scope_is_validated_against_the_legal_issuer(self):
        from baoxian_api.dividend.acquisition import dividend_request
        from baoxian_api.dividend.chinalife import COMPANY

        company = {'name': COMPANY, 'officialSiteUrl': 'https://www.e-chinalife.com'}
        with self.assertRaisesRegex(ValueError, 'productSelections'):
            dividend_request(company, names=['试点'])
        self.assertEqual(dividend_request(company, selections=[('SJJ', 2025), ('SJJ', 2025)]),
                         {'selections': [('SJJ', 2025)]})
        with self.assertRaisesRegex(ValueError, 'dividend_company_not_registered'):
            dividend_request(dict(company, officialSiteUrl='https://www.aia.com.cn'), selections=[('SJJ', 2025)])

    async def test_publishes_bounded_product_year_and_separate_cumulative_basis(self):
        from baoxian_api.dividend.chinalife import ChinaLifeDividendHistoryProcessor

        store, storage, searches = MemoryHistory(), MemoryObjects(), []

        def respond(request):
            if str(request.url) == DIVIDEND:
                return httpx.Response(200, text='<iframe class="tl-iframe" src="/public/bonus"></iframe>')
            if request.url.path == '/public/bonus':
                return httpx.Response(200, text=(f'<div class="bonus-public-page" data-service-url="{SERVICE}" '
                    'data-public-api-key="fixture" data-active-table-token="fixture-context" '
                    'data-public-remark-text="实际派发的红利金额/利益演示的红利金额；2013年至2025年"></div>'))
            self.assertEqual(request.url.path, SERVICE)
            action = request.url.params['action']
            if action == 'products':
                return httpx.Response(200, json={'products': [
                    {'insuranceCode': 'SDG', 'insuranceName': PRODUCT, 'sellStatus': '停售'},
                    {'insuranceCode': 'B', 'insuranceName': '另一官方选项'},
                ]})
            if action == 'years':
                return httpx.Response(200, json={'years': [2013, 2025]})
            code, year = request.url.params['insurance_code'], int(request.url.params['year'])
            searches.append((code, year))
            return httpx.Response(200, json={'insuranceCode': code, 'year': year, 'insuranceName': PRODUCT,
                'rate': '114%' if year == 2025 else '不适用', 'cumulativeRate': '115%', 'applicable': year == 2025})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            processor = ChinaLifeDividendHistoryProcessor(store, storage, client)
            receipt = await processor.process(9, [('SDG', 2025), ('SDG', 2013), ('B', 2026)])
        self.assertEqual(searches, [('SDG', 2025), ('SDG', 2013)])
        self.assertEqual(receipt['status'], 'partial')
        self.assertEqual(receipt['failures'][0]['reason'], 'query_option_or_year_missing')
        saved = store.read(9)
        raw = json.loads(await read_dividend_original(storage, saved[2]['source']))
        self.assertEqual(raw['rate'], '114%')
        annual, cumulative = saved[2]['rows']
        self.assertEqual((annual['report_year'], annual['locator'], annual['rates']['dividend']['percent']),
                         (2025, '/rate', '114'))
        self.assertEqual((cumulative['period_kind'], cumulative['report_year'], cumulative['period_start_year'],
                          cumulative['period_end_year']), ('since_2013_cumulative', None, 2013, 2025))
        coverage = CompanyMaterialCoverage(store, SimpleNamespace(), store)
        result = coverage.read(9, categories=['dividend'], report_year=2025)
        inventory, rates = result['scopes']
        self.assertEqual((inventory['declared_total'], inventory['counts']), (2, {'stored': 1, 'not_acquired': 1}))
        self.assertIsNone(rates['declared_total'])
        item, = rates['items']
        self.assertEqual((item['identity_status'], item['evidence']['rate']['percent']), ('pending_identity', '114'))
        rates = coverage.read(9, categories=['dividend'], report_year=2013)['scopes'][1]
        self.assertEqual(rates['counts'], {'not_applicable': 1})
        cumulative, = [part for part in coverage.read(9, categories=['dividend'])['scopes']
                       if part.get('scope', {}).get('period_kind') == 'since_2013_cumulative']
        self.assertEqual(cumulative['observed_count'], 1)
        self.assertEqual(cumulative['items'][0]['evidence']['also_observed'][0]['snapshot_id'], saved[3]['id'])

        materials = CompanyMaterials(store, SimpleNamespace(), SimpleNamespace(storage=storage), None, store)
        named = await materials.read(9, CompanyMaterialsQuery(official_product_name=PRODUCT))
        match = named['coverage']['official_product_match']
        self.assertEqual((match['status'], match['has_retained_result']), ('matched', True))
        candidate, = match['candidates']
        self.assertEqual(candidate['product_code'], 'SDG')
        self.assertEqual([scope['counts'] for scope in named['coverage']['scopes']],
                         [{'stored': 1}, {'stored': 1}, {'not_applicable': 1}])
        self.assertEqual(json.loads(await materials.read_dividend_original(9, saved[2]['id'])), raw)


class ChinaLifeSolvencyTest(unittest.IsolatedAsyncioTestCase):
    async def test_follows_disclosed_candidate_and_keeps_period_and_financial_basis(self):
        from baoxian_api.company_disclosures import ChinaLifeCompanyDisclosures
        body = b'%PDF-1.7\nfixture'
        report_url = ROOT + '/upload/report.pdf'
        article_url = ROOT + '/c/report.shtml'
        pages = {
            SOLVENCY: '<script>$("#items").secondPage({data:{"obj":'
              '[{"active":true,"url":"/tzzgx/tzzgx/dqbg/cfnljbzy/","catalogList":'
              '[{"title":"2026年3季度偿付能力季度报告摘要","date":"2026-10-31","url":"/c/report.shtml"}]}]}});</script>',
            article_url: ('<script>window.location.href = "/generic/web/viewer.html?file=%2Fupload%2Freport.pdf"; '
                          'window.location = "/upload/report.pdf";</script>'),
            report_url: body,
        }

        def respond(request):
            data = pages[str(request.url)]
            return httpx.Response(200, text=data) if isinstance(data, str) else httpx.Response(200, content=data)

        async def wait(host, interval):
            pass

        with tempfile.TemporaryDirectory() as output:
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                gateway = CompanyHttpGateway(client, lambda: {
                    'retryAttempts': 1, 'domainIntervalMs': 0, 'requestTimeoutMs': 3000,
                }, wait)
                service = ChinaLifeCompanyDisclosures(9, gateway=gateway, output_dir=output)
                found = await service.discover(kind='solvency', periods=['2026-Q3'])
                candidate, = found['candidates']
                with patch('baoxian_api.company_disclosures.PdfReader') as reader:
                    reader.return_value.pages = [Mock(**{'extract_text.return_value': page}) for page in [
                        '保险公司偿付能力报告摘要\n中国人寿保险股份有限公司\n2026 年\n第 3 季度',
                        '偿付能力充足率指标\n项目 本季度数 上季度数\n基本情景下\n的下季度\n预测数\n'
                        '核心偿付能力充足率 156.29% 156.80% 145.98%\n综合偿付能力充足率 197.56% 197.78% 183.03%',
                        '主要经营指标\n单位：人民币百万元\n指标名称 本季度数 本年度累计数\n'
                        '保险业务收入 139,510 676,144\n净利润 -44,072\n88,729\n总 资产 7,924,893 7,924,893',
                        '五、 风险综合评级 （ 分类监管）\n（一 ） 公司风险综合评级信息\n'
                        '截至目前 ， 本公司2026 年 1 季度及 2 季 度风 险 综 合评级结果 均为AA级。',
                    ]]
                    result = await service.acquire(candidate['candidateId'])
            facts = result['facts']
            self.assertEqual(result['status'], 'partial')
            self.assertEqual({issue['field'] for issue in result['issues']}, {'netAssets', 'insuranceContractLiabilities'})
            self.assertEqual([(fact['period'], fact['value']) for fact in facts['riskRatings']],
                             [('2026-Q1', 'AA'), ('2026-Q2', 'AA')])
            self.assertEqual(facts['coreSolvencyRatio']['value'], '156.29')
            self.assertEqual(facts['comprehensiveSolvencyRatio']['value'], '197.56')
            self.assertEqual([(fact['basis'], fact['value']) for fact in facts['netProfit']],
                             [('quarter', '-44072'), ('year_to_date', '88729')])
            assets, = facts['totalAssets']
            self.assertEqual((assets['basis'], assets['value'], assets['unit'], assets['evidence']['page']),
                             ('period_end', '7924893', '人民币百万元', 3))
            original = result['original']
            self.assertEqual(original['sha256'], hashlib.sha256(body).hexdigest())
            self.assertEqual((Path(output) / original['path']).read_bytes(), body)
            self.assertEqual(result['article']['url'], article_url)
            coverage = CompanyMaterialCoverage(MemoryHistory(), None, None, solvency_reports={9: [result]})
            scope, = coverage.read(9, categories=['solvency'], report_period='2026-Q3')['scopes']
            self.assertIsNone(scope['declared_total'])
            item, = scope['items']
            self.assertTrue(item['current'])
            self.assertEqual(item['evidence']['original']['sha256'], original['sha256'])
            unknown, = coverage.read(9, categories=['solvency'], report_period='2025-Q1')['scopes']
            self.assertEqual((unknown['status'], unknown['observed_count']), ('coverage_unknown', 0))
