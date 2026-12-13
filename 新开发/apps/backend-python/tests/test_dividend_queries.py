from types import SimpleNamespace
import unittest

from fastapi.testclient import TestClient

from baoxian_api.app import create_app
from baoxian_api.dividend.aia import COMPANY, RATES_URL, _disclosures
from baoxian_api.products import ProductNotFoundError
from test_dividend_aia import PRODUCT, SERIES, block
from test_dividend_history import REMARK, SECOND
from test_dividend_product_matching import FILING_A, product


COMPANY_ID = 71
SERIES_PATH = '/api/insurance/companies/71/dividends/series'
SUMMARY_PATH = '/api/insurance/companies/71/dividends/summary'
PRODUCT_PATH = '/api/insurance/products/{}/dividends/history'


def snapshot(snapshot_id, name, blocks, *, version=1, current=True, company_id=COMPANY_ID):
    rows = _disclosures(blocks, name)
    associations = []
    for index, ids in enumerate([[1, 2]] * len(blocks) if name == SERIES else [[3]] * len(blocks)):
        associations.append({
            'locator': f'/{index}', 'companyId': company_id, 'scope': 'series' if name == SERIES else 'product',
            'status': 'matched', 'productIds': ids, 'productName': name, 'sourceUrl': RATES_URL,
            'members': [{'status': 'matched', 'productIds': [pid], 'reason': 'catalog_filing_match',
                         'candidates': [dict(productId=pid, filingNumber=FILING_A)]} for pid in ids],
        })
    return dict(id=snapshot_id, companyId=company_id, productName=name, version=version,
                current=current, source=dict(url=RATES_URL, key='aia-rates', company=COMPANY,
                                             request={'productName': name}, sha256=f'{snapshot_id:064x}',
                                             storageKey='internal-blob-key', catalogSnapshotId=10,
                                             catalogOptionLocator='/productList/0/productName'),
                capturedAt='2026-12-01T00:00:00.000000Z', rows=rows, association=associations)


class HistoryFixture:
    def __init__(self):
        annual = [{'accountYear': '2025', 'bonusRate': '40%'}, {'accountYear': '1111', 'bonusRate': '800%'}]
        series = block(annual, productName=SERIES, specialRemarks=[REMARK])
        self.snapshots = [
            snapshot(11, SERIES, [series, series], version=2),
            snapshot(12, SERIES, [dict(series, yearAccountList=[{'accountYear': '2025', 'bonusRate': '10%'}])],
                     current=False),
            snapshot(13, PRODUCT, [block([{'accountYear': '2025', 'bonusRate': '0%'}])]),
            snapshot(14, SECOND, [block([{'accountYear': '2025', 'bonusRate': '100%'}], productName=SECOND)]),
            snapshot(15, PRODUCT + '矩阵', [block([
                {'accountYear': '2024', 'bonusRate2025': '不适用', 'bonusRate2026': '25%'},
                {'accountYear': '2023', 'bonusRate2026': '55%'},
            ], displayType='2', productName=PRODUCT + '矩阵')]),
            snapshot(16, SECOND, [block([{'accountYear': '2025', 'bonusRate': '600%'}], productName=SECOND)],
                     company_id=72),
            snapshot(17, '待核披露', [block([{'accountYear': '2025', 'bonusRate': '—'}], productName='待核披露')]),
            snapshot(18, '增额披露', [block([{'accountYear': '2025', 'bonusRate': '95%'}],
                                            productName='增额披露', distribution='增额红利')]),
        ]
        self.snapshots[6]['association'][0].update(status='ambiguous', productIds=[4])

    def read(self, company_id, *, name=None, product_id=None, snapshot_id=None):
        return [s for s in self.snapshots if s['companyId'] == company_id
                and (s['id'] == snapshot_id if snapshot_id else s['current'])
                and (name is None or s['productName'] == name)
                and (product_id is None or any(product_id in a['productIds'] for a in s['association']))]


class DividendProducts:
    def get(self, product_id):
        if product_id not in range(1, 7):
            raise ProductNotFoundError(product_id)
        return dict(id=product_id, name=PRODUCT, companyId=72 if product_id == 5 else COMPANY_ID,
                    companyName=COMPANY, filingNumber=FILING_A)

    def list_catalog_products(self, company_id, *, product_id=None):
        ids = (product_id,) if product_id is not None else range(1, 7)
        return [product(pid, PRODUCT if pid in (1, 2) else f'{PRODUCT} {pid}', company=company_id,
                        filing=FILING_A if pid == 1 else FILING_A + str(pid))
                for pid in ids if self.get(pid)['companyId'] == company_id]


def companies():
    return SimpleNamespace(list=lambda: [dict(id=COMPANY_ID, name=COMPANY), dict(id=72, name='另一法人')])


class DividendQueryHttpTest(unittest.TestCase):
    def setUp(self):
        self.store = HistoryFixture()
        self.client = self.enterContext(TestClient(create_app(
            internal_api_token='test-token', product_service=DividendProducts(), company_service=companies(),
            dividend_history=self.store,
        ), headers={'Authorization': 'Bearer test-token'}))

    def get(self, path, **params):
        response = self.client.get(path, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_product_series_and_versions(self):
        result = self.get(PRODUCT_PATH.format(1))
        self.assertEqual(result['data_kind'], 'public_historical_disclosure')
        self.assertEqual([item['locator'] for item in result['disclosures']], ['/0', '/1'])
        current = result['disclosures'][0]
        self.assertEqual((current['snapshot_id'], current['version'], current['scope']), (11, 2, 'series'))
        self.assertEqual({row['period_kind'] for row in current['rows']}, {'annual', 'five_year_cumulative'})
        self.assertEqual(current['rows'][0]['locator'], '/0/yearAccountList/0/bonusRate')
        self.assertNotIn('storageKey', current['source'])
        old, = self.get(PRODUCT_PATH.format(1), snapshot_id=12, report_year=2025)['disclosures']
        self.assertEqual([(row['rates']['cash']['percent'], row['report_year']) for row in old['rows']], [('10', 2025)])
        self.assertFalse(old['current'])
        for product_id, params in [(2, {}), (4, {}), (5, {'snapshot_id': 11}), (6, {}),
                                   (1, {'snapshot_id': 16}), (1, {'report_year': 2020})]:
            empty = self.get(PRODUCT_PATH.format(product_id), **params)
            self.assertEqual((empty['status'], empty['disclosures']), ('no_verified_product_disclosure', []))
        series = self.get(SERIES_PATH, series_name=SERIES, report_year=2025)['disclosures'][0]
        self.assertEqual(series['query_name'], SERIES)
        self.assertEqual(series['rows'][0]['series_members'][0]['locator'], '/0/specialRemarks/0')
        self.assertEqual(self.get(SERIES_PATH, series_name=SERIES + ' ')['status'], 'no_series_disclosure')
        self.assertEqual(self.get(SERIES_PATH, series_name=PRODUCT)['disclosures'], [])
        self.assertEqual(self.client.get(PRODUCT_PATH.format(999)).status_code, 404)
        self.assertEqual(self.client.get(SUMMARY_PATH, params={'report_year': 1111}).status_code, 400)
        self.assertEqual(self.client.get(PRODUCT_PATH.format(1), params={'report_year': 1111}).status_code, 400)
        self.assertEqual(self.get(SUMMARY_PATH, report_year=2020)['status'], 'no_annual_disclosures')

    def test_company_mean_uses_only_eligible_disclosure_units(self):
        result = self.get(SUMMARY_PATH, report_year=2025)
        self.assertEqual(result['sample_unit'], 'official_query_option_per_classification')
        self.assertEqual(result['coverage'], 'stored_current_snapshots_only')
        groups = {(g['scope'], g['kind'], g['basis'], g['policy_effective_year']): g for g in result['groups']}
        annual = groups['product', 'cash', 'yearly', None]
        self.assertEqual((annual['observed_count'], annual['sample_count'], annual['mean_percent']), (3, 2, '50'))
        self.assertEqual(annual['exclusions'], {'not_disclosed': 1})
        series = groups['series', 'cash', 'yearly', None]
        self.assertEqual((series['observed_count'], series['sample_count'], series['mean_percent']), (1, 1, '40'))
        self.assertEqual(len(series['samples'][0]['evidence']), 2)
        for year, status in [(2024, 'not_applicable'), (2023, 'not_disclosed')]:
            group = groups['product', 'cash', 'matrix', year]
            self.assertEqual((group['sample_count'], group['mean_percent'], group['exclusions']), (0, None, {status: 1}))
        self.assertEqual(groups['product', 'increased', 'yearly', None]['mean_percent'], '95')

    def test_product_without_own_disclosure_can_read_previous_editions(self):
        def name(year):
            return f'友邦样例{year}荣耀版年金保险（分红型）'
        class Editions(DividendProducts):
            def get(self, product_id):
                return dict(super().get(product_id), name=name(2023 + product_id))

        self.store.snapshots = [
            snapshot(21 + i, name(year), [block([{'accountYear': '2025', 'bonusRate': rate}],
                                                productName=name(year))])
            for i, (year, rate) in enumerate([(2024, '105%'), (2025, '110%'), (2027, '120%')])
        ]
        for item in self.store.snapshots:
            item['association'][0]['productIds'] = []
        self.store.snapshots[1]['association'][0]['productIds'] = [2]

        async def formulas(product_id):
            return {'formulas': [dict(product_id=product_id, id=10 + product_id, document_id=product_id,
                                      title='现金红利计算', review_status='supported',
                                      definition=dict(result_key='cash_dividend', dependencies=[],
                                                      expression='现金红利' if product_id == 3 else '保额 × 红利率'))]}

        with TestClient(create_app(internal_api_token='test-token', product_service=Editions(),
                                   dividend_history=self.store, illustration_reader=formulas),
                        headers={'Authorization': 'Bearer test-token'}) as client:
            response = client.get(PRODUCT_PATH.format(3), params={'report_year': 2025})
            self.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            self.assertEqual(result['status'], 'no_verified_product_disclosure')
            self.assertEqual(result['disclosures'], [])
            self.assertEqual([(r['edition_year'], r['disclosures'][0]['rows'][0]['rates']['cash']['raw'])
                              for r in result['previous_editions']], [(2025, '110%'), (2024, '105%')])
            latest, older = result['previous_editions']
            self.assertEqual(latest['formula_comparison']['changes'], [
                dict(result_key='cash_dividend', changed_fields=['expression'],
                     current_formula_id=13, previous_formula_id=12),
            ])
            self.assertEqual(older['formula_comparison']['status'], 'insufficient_formula_evidence')
            pinned = client.get(PRODUCT_PATH.format(3), params={'snapshot_id': 21}).json()
            self.assertEqual(pinned['previous_editions'], [])

    def test_conflicting_duplicate_keeps_raw_evidence_and_has_no_weight(self):
        series = self.store.snapshots[0]
        series['rows'][2]['rates'] = {'cash': {'status': 'published', 'percent': '60', 'raw': '60%'}}
        group, = [g for g in self.get(SUMMARY_PATH, report_year=2025)['groups'] if g['scope'] == 'series']
        self.assertEqual((group['observed_count'], group['sample_count'], group['mean_percent']), (1, 0, None))
        self.assertEqual(group['exclusions'], {'conflicting_disclosure': 1})
        self.assertEqual([e['rate']['raw'] for e in group['samples'][0]['evidence']], ['40%', '60%'])
        self.assertEqual(self.get(SUMMARY_PATH, report_year=2020)['status'], 'no_annual_disclosures')
        self.assertEqual(self.client.get(SUMMARY_PATH.replace('/71/', '/999/'), params={'report_year': 2025}).status_code, 404)
