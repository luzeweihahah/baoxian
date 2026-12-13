import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from pymysql.err import OperationalError

from baoxian_api.companies import CompanyNotFoundError
from baoxian_api.dividend.aia import CATALOG_URL
from baoxian_api.products import ProductNotFoundError
from test_dividend_queries import COMPANY, COMPANY_ID, PRODUCT, SERIES, block, snapshot
from test_dividend_product_matching import FILING_A, product


OTHER = 72


class CompanyMaterialCoverageTest(unittest.TestCase):
    def setUp(self):
        from baoxian_api.company_material_coverage import CompanyMaterialCoverage

        self.companies = SimpleNamespace(list=lambda: [
            {'id': COMPANY_ID, 'name': COMPANY}, {'id': OTHER, 'name': '中国人寿保险股份有限公司'},
        ])
        self.identities = {
            COMPANY_ID: [product(1, PRODUCT, company=COMPANY_ID), product(2, PRODUCT, company=COMPANY_ID)],
            OTHER: [product(3, PRODUCT, company=OTHER, filing=FILING_A)],
        }
        self.products = Mock()
        self.products.list_catalog_products.side_effect = lambda company_id: self.identities[company_id]
        self.products.get.side_effect = self.detail
        self.store = Mock()
        self.store.read.return_value = []
        self.coverage = CompanyMaterialCoverage(self.companies, self.products, self.store)

    @staticmethod
    def detail(product_id):
        status = {1: 'attribution_pending', 2: 'search_failed', 3: 'not_run'}[product_id]
        return {
            'id': product_id, 'companyId': OTHER if product_id == 3 else COMPANY_ID,
            'associationRecords': [{'associationRecordId': f'R{product_id}', 'sourceUrl': 'https://example.org/index',
                                    'detailEvidence': {'disclosures': {'clause': {
                                        'status': 'not_disclosed', 'evidence': [{'field': 'attachment'}],
                                    }}}}] if product_id == 1 else [],
            'materials': [{'type': 'clause', 'officialResult': {'status': status, 'taskId': 17}}],
            'sources': [{'type': 'clause', 'documentId': 4, 'downloadUrl': 'https://example.org/file.pdf',
                         'fetchedAt': '2026-01-01', 'snapshotKey': 'snapshot-key'}] if product_id == 3 else [],
            'history': [],
        }

    def test_two_legal_entities_keep_same_names_and_missing_filing_visible(self):
        first = self.coverage.read(COMPANY_ID, categories=['product_catalog', 'clause'])
        scopes = {item['source']: item for item in first['scopes']}
        master = scopes['product_master']
        self.assertEqual(master['observed_count'], 2)
        self.assertIsNone(master['declared_total'])
        self.assertEqual(
            [(item['product_id'], item['status'], item['reason']) for item in master['items']],
            [(1, 'pending_identity', 'same_name_unresolved'), (2, 'pending_identity', 'same_name_unresolved')],
        )
        self.assertEqual(scopes['official_documents']['counts'], {'pending_identity': 1, 'failed': 1})
        self.assertEqual(scopes['official_documents']['items'][1]['evidence']['taskId'], 17)
        self.assertEqual(scopes['association_detail']['counts'], {'not_disclosed': 1, 'coverage_unknown': 1})
        second = self.coverage.read(OTHER, product_id=3, categories=['product_catalog', 'clause'])
        scopes = {item['source']: item for item in second['scopes']}
        self.assertEqual(scopes['product_master']['items'][0]['evidence']['filing_number'], FILING_A)
        self.assertEqual(scopes['official_documents']['items'][0]['evidence']['documentId'], 4)
        with self.assertRaises(ProductNotFoundError):
            self.coverage.read(OTHER, product_id=1)
        with self.assertRaises(CompanyNotFoundError):
            self.coverage.read(999)

    def test_uncollected_dividend_and_storage_failure_do_not_look_undisclosed(self):
        result = self.coverage.read(OTHER, report_year=2025, categories=['dividend'])
        scope, = result['scopes']
        self.assertEqual((scope['report_year'], scope['status'], scope['observed_count'], scope['declared_total']),
                         (2025, 'coverage_unknown', 0, None))
        error = OperationalError(2003, 'fixture storage unavailable')
        self.store.read.side_effect = error
        with self.assertRaises(OperationalError) as caught:
            self.coverage.read(OTHER, categories=['dividend'])
        self.assertIs(caught.exception, error)

    def test_current_dividend_inventory_and_annual_cells_have_distinct_denominators(self):
        current = snapshot(11, SERIES, [block([
            {'accountYear': '2025', 'bonusRate': '—'},
            {'accountYear': '2024', 'bonusRate': '50%'},
        ], productName=SERIES)])
        current['source']['catalogSnapshotId'] = 10
        current['association'][0].update(status='ambiguous', productIds=[])
        self.store.read.return_value = [current, {
            'id': 10, 'companyId': COMPANY_ID, 'productName': None, 'current': True, 'version': 1,
            'source': {'url': CATALOG_URL}, 'capturedAt': current['capturedAt'], 'association': [],
            'rows': [{'product_name': name, 'locator': f'/productList/{index}/productName'}
                     for index, name in enumerate([SERIES, PRODUCT])],
        }]
        result = self.coverage.read(COMPANY_ID, report_year=2025)
        inventory, rates = result['scopes']
        self.assertEqual((inventory['unit'], inventory['observed_count'], inventory['declared_total']),
                         ('disclosure_option', 2, 2))
        self.assertEqual(inventory['counts'], {'stored': 1, 'not_acquired': 1})
        self.assertEqual((rates['report_year'], rates['declared_total']), (2025, None))
        item, = rates['items']
        self.assertEqual((item['status'], item['evidence']['snapshot_id']), ('not_disclosed', 11))
        self.assertEqual(item['identity_status'], 'pending_identity')
        self.assertEqual(self.coverage.read(COMPANY_ID, series_name=SERIES, report_year=2024)['scopes'][0]
                         ['counts'], {'stored': 1})

    def test_retained_catalog_keeps_sales_scopes_and_source_failures_separate(self):
        self.coverage.catalog_reports = {COMPANY_ID: [{
            'observedAt': '2026-12-01', 'binding': {'company': COMPANY},
            'manifest': 'manifest.json', 'manifestSha256': 'proof', 'snapshotGaps': [],
            'coverage': [
                {'entry': {'key': 'current', 'url': 'https://example.org/current', 'sales_status': 'on_sale'},
                 'parent': None, 'observed_rows': 5, 'reported_total': 10, 'reported_pages': 2,
                 'observed_pages': 1, 'complete': False, 'failures': [{'code': 'request_error'}]},
                {'entry': {'key': 'stopped', 'url': 'https://example.org/stopped', 'sales_status': 'off_sale'},
                 'parent': None, 'observed_rows': 2, 'reported_total': None, 'reported_pages': None,
                 'observed_pages': 1, 'complete': True, 'failures': []},
            ],
        }]}
        _, current, stopped = self.coverage.read(COMPANY_ID, categories=['product_catalog'])['scopes']
        self.assertEqual((current['status'], current['unit'], current['observed_count'], current['declared_total']),
                         ('failed', 'directory_row', 5, 10))
        self.assertEqual(current['evidence']['failures'][0]['code'], 'request_error')
        self.assertEqual((stopped['scope']['sales_status'], stopped['denominator_status']), ('off_sale', 'unknown'))

    def test_missing_annual_field_and_unverified_exact_product_stay_distinct(self):
        current = snapshot(21, PRODUCT, [block([{'accountYear': '2025'}])])
        current['association'][0].update(status='ambiguous', productIds=[], members=[{
            'status': 'ambiguous', 'productIds': [], 'reason': 'multiple_local_versions',
            'candidates': [{'productId': 1}, {'productId': 2}],
        }])
        self.store.read.return_value = [current]
        scope, = self.coverage.read(COMPANY_ID, report_year=2025)['scopes']
        item, = scope['items']
        self.assertEqual(item['status'], 'coverage_unknown')
        self.assertEqual(scope['observed_count'], 0)
        scope, = self.coverage.read(COMPANY_ID, product_id=1, report_year=2025)['scopes']
        item, = scope['items']
        self.assertEqual(item['status'], 'pending_identity')
        self.assertIsNone(item['evidence']['rate'])

    def test_single_missing_filing_is_visible_without_reclassifying_linked_original(self):
        self.identities[OTHER] = [product(3, PRODUCT, company=OTHER)]
        result = self.coverage.read(OTHER, product_id=3, categories=['product_catalog', 'clause'])
        scopes = {item['source']: item for item in result['scopes']}
        identity, = scopes['product_master']['items']
        self.assertEqual((identity['status'], identity['reason']),
                         ('pending_identity', 'association_filing_missing'))
        self.assertEqual(scopes['official_documents']['counts'], {'stored': 1})
