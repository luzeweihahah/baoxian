from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from baoxian_api.app import create_app
from baoxian_api.company_materials import CompanyMaterials
from test_company_disclosure_analytics import dividend_row, dividend_snapshot
from test_dividend_queries import HistoryFixture, PRODUCT, SERIES
from test_dividend_product_matching import product, FILING_A


OFFICIAL_NAME = '国寿鑫鸿福养老年金保险（分红型）'


def chinalife_snapshots(company_id=2, product_id=99, *, name='国寿选项'):
    snapshots = []
    for sid, current, value in [(21, True, '118'), (22, False, '60')]:
        detail = dividend_snapshot(sid, name, [
            {**dividend_row(2025, value, account=None, kind='dividend'), 'locator': '/rate'},
            {**dividend_row(None, '300', account=None, kind='dividend', period_kind='since_2013_cumulative'),
             'period_start_year': 2013, 'period_end_year': 2025, 'locator': '/cumulativeRate'},
        ], code='SJJ', current=current)
        detail.update(companyId=company_id, productName='chinalife-rates:SJJ:2025')
        detail['source']['request'] = {'insurance_code': 'SJJ', 'year': 2025}
        detail['association'][0].pop('locator')
        detail['association'][0].update(companyId=company_id, members=[],
                                       status='unmatched' if product_id is None else 'matched',
                                       productIds=[] if product_id is None else [product_id])
        snapshots.append(detail)
    snapshots.append(dict(id=20, companyId=company_id, productName='chinalife-years', current=True, version=1,
                          source={'key': 'chinalife-years', 'url': 'https://www.e-chinalife.com/service'},
                          capturedAt='2026-12-05T00:00:00Z', rows=[2024, 2025], association=[]))
    return snapshots


def chinalife_catalog(company_id=2, *, options=(('SJJ', OFFICIAL_NAME),), snapshot_id=23, current=True):
    return dict(id=snapshot_id, companyId=company_id, productName=None, current=current, version=1,
                source={'key': 'chinalife-products', 'url': 'https://www.e-chinalife.com/service'},
                capturedAt='2026-12-05T00:00:00Z', association=[],
                rows=[dict(product_code=code, product_name=name, locator=f'/products/{index}')
                      for index, (code, name) in enumerate(options)])


class IdentityAndDividendTest(unittest.TestCase):
    def setUp(self):
        self.identities = {
            1: [
                product(10, '同名缺备案', company=1, filing=FILING_A),
                product(11, '同名缺备案', company=1),
                product(12, '同名异版', company=1, filing=FILING_A + '2'),
                product(13, '同名异版', company=1, filing=FILING_A + '3'),
                product(14, '跨名甲', company=1, filing=FILING_A + '4'),
                product(15, '跨名乙', company=1, filing=FILING_A + '4'),
            ],
            2: [product(99, '国寿选项', company=2, filing=FILING_A + '4')],
        }
        self.identities[1].append(product(16, '归属冲突', company=1, filing=FILING_A + '4'))
        self.identities[1][-1]['filingEvidence'][0]['company'] = {'status': 'conflict'}
        companies = SimpleNamespace(list=lambda: [
            {'id': 1, 'name': '友邦人寿保险有限公司'},
            {'id': 2, 'name': '中国人寿保险股份有限公司'},
        ])
        products = SimpleNamespace(
            get=lambda pid: {'id': pid, 'companyId': 2, 'name': '国寿选项', 'materials': []},
            list_catalog_products=lambda cid, **kwargs: self.identities[cid],
            list_material_checks=lambda cid, **kwargs: {},
        )
        documents = SimpleNamespace(list_product_material_sources=AsyncMock(return_value=[]))
        store = HistoryFixture()
        for snapshot in store.snapshots:
            snapshot['companyId'] = 1
            for association in snapshot['association']:
                association['companyId'] = 1
        store.snapshots.extend(chinalife_snapshots())
        self.store = store
        materials = CompanyMaterials(companies, products, documents, None, store)
        self.api = self.enterContext(TestClient(create_app(
            internal_api_token='test-token', product_service=products, company_service=companies,
            dividend_history=store, company_materials=materials,
        ), headers={'Authorization': 'Bearer test-token'}))

    def get(self, path, **params):
        response = self.api.get('/api/insurance/' + path, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_identity_is_consistent_across_views_and_scoped_to_company(self):
        expected = {10: 'same_name_unresolved', 11: 'same_name_unresolved', 12: None, 13: None,
                    14: 'duplicate_filing_version', 15: 'duplicate_filing_version', 16: 'association_company_conflict'}
        report = self.get('companies/1/materials', categories='product_catalog')
        coverage = {item['product_id']: item['reason'] for item in report['coverage']['scopes'][0]['items']}
        archive = {item['product_id']: item['identity_reason']
                   for series in report['product_archive']['series'] for item in series['versions']}
        self.assertEqual(coverage, expected)
        self.assertEqual(archive, expected)
        product_report = self.get('companies/1/materials', categories='product_catalog', product_id=10)
        self.assertEqual(product_report['coverage']['scopes'][0]['items'][0]['reason'], 'same_name_unresolved')
        other = self.get('companies/2/materials', categories='product_catalog')
        self.assertIsNone(other['coverage']['scopes'][0]['items'][0]['reason'])

    def test_chinalife_disclosures_use_identical_snapshot_and_annual_denominator(self):
        summary = self.get('companies/2/dividends/summary', report_year=2025)
        group, = summary['groups']
        self.assertEqual((group['sample_count'], group['mean_percent']), (1, '118'))
        history = self.get('products/99/dividends/history', snapshot_id=22, report_year=2025)
        disclosure, = history['disclosures']
        self.assertEqual((disclosure['snapshot_id'], disclosure['current']), (22, False))
        report = self.get('companies/2/materials', view='dossier', product_id=99, dividend_snapshot_id=22)
        rates = [item for scope in report['coverage']['scopes'] for item in scope['items']]
        self.assertEqual({(item['status'], item['evidence']['snapshot_id']) for item in rates}, {('stored', 22)})
        analytics = report['dividend_statistics']
        sample, = analytics['groups'][0]['years'][0]['samples']
        self.assertEqual((sample['percent'], sample['product_code']), ('60', 'SJJ'))
        cumulative, = analytics['cumulative_disclosures']
        self.assertEqual((cumulative['snapshot_id'], cumulative['period_kind'],
                          cumulative['period_start_year'], cumulative['period_end_year']),
                         (22, 'since_2013_cumulative', 2013, 2025))
        self.assertEqual(analytics['groups'][0]['years'][0]['sample_count'], 1)
        current = self.get('companies/2/materials', view='dossier')['dividend_statistics']
        self.assertEqual({row['snapshot_id'] for row in current['cumulative_disclosures']}, {21})
        years = self.get('companies/2/materials', view='dossier', dividend_snapshot_id=20)
        self.assertEqual(years['dividend_statistics']['groups'], [])
        self.assertEqual(years['dividend_statistics']['year_catalogs'][0]['available_report_years'], [2024, 2025])
        self.assertEqual(years['coverage']['scopes'][0]['scope']['available_report_years'], [2024, 2025])

    def test_aia_series_filter_cannot_leak_other_options_or_current_version(self):
        report = self.get('companies/1/materials', view='dossier', series_name=SERIES, dividend_snapshot_id=12)
        analytics = report['dividend_statistics']
        self.assertEqual([item['name'] for item in analytics['products']], [SERIES])
        self.assertEqual([item['snapshot_id'] for item in analytics['sources']], [12])
        self.assertEqual(analytics['groups'][0]['years'][0]['samples'][0]['percent'], '10')
        current = self.get('companies/1/materials', view='dossier', series_name=SERIES)
        self.assertEqual({row['period_kind'] for row in current['dividend_statistics']['cumulative_disclosures']},
                         {'five_year_cumulative'})

    def test_official_product_name_finds_unmatched_chinalife_disclosure(self):
        self.store.snapshots[-3:] = chinalife_snapshots(product_id=None, name=OFFICIAL_NAME)
        self.store.snapshots.append(chinalife_catalog())
        report = self.get('companies/2/materials', official_product_name=OFFICIAL_NAME)
        match = report['coverage']['official_product_match']
        self.assertEqual((match['status'], match['has_retained_result']), ('matched', True))
        candidate, = match['candidates']
        self.assertEqual({item['query_key'] for item in candidate['evidence']}, {'chinalife-rates:SJJ:2025', None})
        annual, cumulative = report['coverage']['scopes']
        self.assertEqual((annual['report_year'], cumulative['scope']['period_kind']),
                         (2025, 'since_2013_cumulative'))
        observation, = annual['items']
        self.assertEqual((observation['status'], observation['identity_status'], observation['product_id']),
                         ('stored', 'pending_identity', None))
        self.assertEqual((observation['product_code'], observation['evidence']['rate']['percent']), ('SJJ', '118'))
        self.assertEqual(observation['evidence']['original_url'], '/api/insurance/companies/2/materials/dividend-originals/21')
        window = cumulative['items'][0]['evidence']
        self.assertEqual((window['period_start_year'], window['period_end_year'], window['locator']),
                         (2013, 2025, '/cumulativeRate'))
        pinned = self.get('companies/2/materials', official_product_name=OFFICIAL_NAME,
                          dividend_snapshot_id=22, report_year=2025)
        scope, = pinned['coverage']['scopes']
        evidence = scope['items'][0]['evidence']
        self.assertEqual((evidence['snapshot_id'], evidence['current'], evidence['rate']['percent']), (22, False, '60'))
        empty = self.get('companies/2/materials', official_product_name=OFFICIAL_NAME, report_year=2024)
        self.assertFalse(empty['coverage']['official_product_match']['has_retained_result'])
        self.assertEqual(empty['coverage']['scopes'][0]['items'], [])

    def test_wrong_name_keeps_candidate_evidence_without_sharing_rates(self):
        self.store.snapshots[-3:] = chinalife_snapshots(product_id=None, name=OFFICIAL_NAME)
        self.store.snapshots.append(chinalife_catalog())
        result = self.get('companies/2/materials', view='dossier',
                          official_product_name=OFFICIAL_NAME.replace('鑫鸿福', '鑫洪福'))
        match = result['coverage']['official_product_match']
        self.assertEqual((match['status'], match['has_retained_result']), ('unmatched', False))
        option, = match['candidates']
        self.assertEqual(option['official_product_name'], OFFICIAL_NAME)
        self.assertTrue(all(evidence['original_url'] for evidence in option['evidence']))
        self.assertEqual(result['dividend_statistics']['groups'], [])
        self.assertEqual(result['dividend_statistics']['cumulative_disclosures'], [])
        for company_id, name in [(1, OFFICIAL_NAME), (2, 'chinalife-rates:SJJ:2025'), (1, SERIES)]:
            response = self.get(f'companies/{company_id}/materials', official_product_name=name)
            self.assertEqual(response['coverage']['official_product_match']['candidates'], [])
            self.assertFalse(response['coverage']['official_product_match']['has_retained_result'])

    def test_same_official_name_in_pinned_catalog_preserves_both_product_codes(self):
        self.store.snapshots[-3:] = chinalife_snapshots(product_id=None, name=OFFICIAL_NAME)
        self.store.snapshots[-2]['source']['catalogSnapshotId'] = 24
        self.store.snapshots.extend([chinalife_catalog(), chinalife_catalog(
            options=(('SJJ', OFFICIAL_NAME), ('OTHER', OFFICIAL_NAME)), snapshot_id=24, current=False)])
        result = self.get('companies/2/materials', official_product_name=OFFICIAL_NAME, dividend_snapshot_id=22)
        match = result['coverage']['official_product_match']
        self.assertEqual((match['status'], match['has_retained_result']), ('ambiguous', False))
        self.assertEqual({option['product_code'] for option in match['candidates']}, {'SJJ', 'OTHER'})
        self.assertEqual(result['coverage']['scopes'][0]['items'], [])
        self.assertIn(24, {citation['snapshot_id'] for citation in result['citations']})

    def test_official_name_is_an_alternative_to_other_identity_filters(self):
        for other in ({'product_id': 99}, {'series_name': SERIES}, {'report_period': '2025-Q1'},
                      {'categories': 'clause'}):
            response = self.api.get('/api/insurance/companies/2/materials',
                                    params=dict(other, official_product_name=OFFICIAL_NAME))
            self.assertEqual(response.status_code, 400, response.text)

    def test_aia_official_product_name_reads_single_product_and_keeps_zero(self):
        result = self.get('companies/1/materials', official_product_name=PRODUCT, report_year=2025)
        self.assertTrue(result['coverage']['official_product_match']['has_retained_result'])
        scope, = result['coverage']['scopes']
        item, = scope['items']
        self.assertEqual((item['name'], item['evidence']['snapshot_id'], item['evidence']['rate']['percent']),
                         (PRODUCT, 13, '0'))

    def test_product_filter_keeps_pending_ownership_out_of_rates_and_statistics(self):
        self.identities[2].append(product(100, '跨名另一产品', company=2, filing=FILING_A + '4'))
        history = self.get('products/99/dividends/history', snapshot_id=22)
        self.assertEqual(history['status'], 'no_verified_product_disclosure')
        report = self.get('companies/2/materials', view='dossier', product_id=99, dividend_snapshot_id=22)
        self.assertEqual(report['dividend_statistics']['groups'], [])
        self.assertEqual(report['dividend_statistics']['cumulative_disclosures'], [])
        items = [item for scope in report['coverage']['scopes'] for item in scope['items']]
        self.assertEqual({(item['status'], item['evidence']['rate']) for item in items}, {('pending_identity', None)})
