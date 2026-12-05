from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from baoxian_api.app import create_app
from baoxian_api.company_materials import CompanyMaterials
from test_company_disclosure_analytics import dividend_row, dividend_snapshot
from test_dividend_queries import HistoryFixture, SERIES
from test_dividend_product_matching import product, FILING_A


def chinalife_snapshots(company_id=2, product_id=99):
    snapshots = []
    for sid, current, value in [(21, True, '118'), (22, False, '60')]:
        detail = dividend_snapshot(sid, '国寿选项', [
            {**dividend_row(2025, value, account=None, kind='dividend'), 'locator': '/rate'},
            {**dividend_row(None, '300', account=None, kind='dividend', period_kind='since_2013_cumulative'),
             'period_start_year': 2013, 'period_end_year': 2025, 'locator': '/cumulativeRate'},
        ], code='SJJ', current=current)
        detail.update(companyId=company_id, productName='chinalife-rates:SJJ:2025')
        detail['source']['request'] = {'insurance_code': 'SJJ', 'year': 2025}
        detail['association'][0].pop('locator')
        detail['association'][0].update(companyId=company_id, status='matched', productIds=[product_id], members=[])
        snapshots.append(detail)
    snapshots.append(dict(id=20, companyId=company_id, productName='chinalife-years', current=True, version=1,
                          source={'key': 'chinalife-years', 'url': 'https://www.e-chinalife.com/service'},
                          capturedAt='2026-12-05T00:00:00Z', rows=[2024, 2025], association=[]))
    return snapshots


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

    def test_product_filter_keeps_pending_ownership_out_of_rates_and_statistics(self):
        self.identities[2].append(product(100, '跨名另一产品', company=2, filing=FILING_A + '4'))
        history = self.get('products/99/dividends/history', snapshot_id=22)
        self.assertEqual(history['status'], 'no_verified_product_disclosure')
        report = self.get('companies/2/materials', view='dossier', product_id=99, dividend_snapshot_id=22)
        self.assertEqual(report['dividend_statistics']['groups'], [])
        self.assertEqual(report['dividend_statistics']['cumulative_disclosures'], [])
        items = [item for scope in report['coverage']['scopes'] for item in scope['items']]
        self.assertEqual({(item['status'], item['evidence']['rate']) for item in items}, {('pending_identity', None)})
