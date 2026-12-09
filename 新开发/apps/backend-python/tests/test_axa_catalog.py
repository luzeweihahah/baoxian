import unittest
from pathlib import Path

from baoxian_api.company_gateway import CompanyHttpError
from baoxian_api.official_catalog import CatalogQuery, CatalogReader


FIXTURE = Path(__file__).parent / 'fixtures' / 'axa' / 'catalog.html'
DIRECTORY = 'https://www.icbc-axa.com/public/public_base/public_base_3/publicIndex.jsp'
ACTIVE = '工银安盛人寿盛长红养老年金保险（分红型）'
STOPPED = '工银安盛人寿鑫享如意2025终身寿险（分红型）'


class FixtureGateway:
    def __init__(self):
        self.html = FIXTURE.read_text(encoding='utf-8')
        self.error = None
        self.calls = []

    async def fetch_page(self, url):
        self.calls.append(url)
        if self.error:
            raise self.error
        return {'url': url, 'html': self.html, 'contentType': 'text/html'}


class AxaCatalogTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from baoxian_api.axa_adapter import IcbcAxaLifeAdapter

        self.gateway = FixtureGateway()
        self.adapter = IcbcAxaLifeAdapter(self.gateway)

    async def test_reads_both_tables_and_keeps_historical_attachments_on_their_own_versions(self):
        reader = CatalogReader(self.adapter)
        result = await reader.walk(page_size=1)
        entries = self.adapter.list_catalogs()
        self.assertEqual([entry.label for entry in entries], ['在售保险产品', '停售及变更产品'])
        self.assertEqual([entry.sales_status for entry in entries], ['在售', None])
        self.assertTrue(result.complete, result.failures)
        self.assertEqual([coverage.observed_rows for coverage in result.coverage], [4, 5])
        self.assertTrue(all(len(scope.pages) == 1 and scope.reported_total is None and scope.reported_pages is None
                            for scope in result.coverage))
        self.assertEqual(self.gateway.calls, [DIRECTORY, DIRECTORY])

        current, history = [row for row in result.rows if row.name == ACTIVE]
        self.assertEqual((current.version_status, history.version_status), ('current', 'historical'))
        self.assertEqual(history.parent, current.ref)
        self.assertNotEqual(history.ref, current.ref)
        self.assertEqual(current.source.snapshot, self.gateway.html)
        self.assertIn('2024年3月1日后', current.version_evidence['disclosureNote'])
        self.assertEqual(history.version_evidence['discontinuedMaterialDate'], '2026年6月30日')
        self.assertEqual({item.kind for item in current.attachments}, {
            'clause', 'rate_table', 'prospectus', 'cash_value_table', 'other_material',
        })
        self.assertEqual({item.kind for item in history.attachments}, {'clause', 'prospectus'})
        classification, = [item for item in current.attachments if item.kind == 'other_material']
        self.assertEqual(classification.source_category, '产品分类分级')
        self.assertTrue(all(a.url.startswith('https://www.icbc-axa.com/') for a in current.attachments))
        self.assertTrue(all('停用' in item.source_category for item in history.attachments))

        stopped, old = [row for row in result.rows if row.name == STOPPED]
        self.assertEqual(stopped.raw['stopSaleDate'], '2026年10月10日24时')
        self.assertIn('停售产品的停售时间', stopped.version_evidence['disclosureNote'])
        self.assertEqual(old.parent, stopped.ref)
        self.assertEqual(old.version_evidence['discontinuedMaterialDate'], '2026年7月1日')
        undated = [row for row in result.rows if row.version_status == 'historical'
                   and row.name == '工银安盛人寿鑫福金终身寿险（分红型）']
        self.assertEqual(len(undated), 2)
        self.assertTrue(all('discontinuedMaterialDate' not in row.version_evidence for row in undated))
        legacy = next(row for row in result.rows if row.name == '金盛盛世添财两全保险（分红型）')
        self.assertEqual(legacy.raw['stopSaleDate'], '')
        self.assertEqual(len({row.ref for row in result.rows}), len(result.rows))

    async def test_option_formats_and_keyword_use_the_normal_product_catalog(self):
        from baoxian_api.product_catalog import ProductCatalog

        product = {'id': 12, 'name': ACTIVE}
        catalog = ProductCatalog(self.adapter, {'id': 7}, [product])
        receipt = await catalog.query('在售', 0, 1, ACTIVE, {12})
        self.assertEqual(receipt['status'], 'complete')
        self.assertEqual(receipt['keywordMode'], 'local')
        self.assertEqual(receipt['totalPages'], 1)
        self.assertIsNone(receipt['nextPageIndex'])
        self.assertEqual(len(receipt['candidates']), 6)
        self.assertEqual({item['versionStatus'] for item in receipt['candidates']}, {'current', 'historical'})
        self.assertTrue(all(item['productIds'] == [12] for item in receipt['candidates']))
        self.assertEqual({item['sourcePageUrl'] for item in receipt['candidates']}, {DIRECTORY})

        result = await CatalogReader(self.adapter).walk()
        archive = next(item for row in result.rows for item in row.attachments if item.url and item.url.endswith('.zip'))
        self.assertEqual((archive.status, archive.kind), ('available', 'prospectus'))
        spreadsheet = next(item for row in result.rows for item in row.attachments if item.url and item.url.endswith('.xls'))
        self.assertEqual((spreadsheet.status, spreadsheet.kind), ('available', 'cash_value_table'))
        relative = next(row for row in result.rows if row.name == '金盛团体一年定期寿险(2006.05)')
        self.assertEqual(relative.attachments[0].url,
                         DIRECTORY.rsplit('/', 1)[0] + '/attachmentDir/file/201704/261644534ik3.pdf')

    async def test_invalid_attachment_link_stays_visible_without_candidate(self):
        self.gateway.html = self.gateway.html.replace('/attachmentDir/file/202305/231946049uq7.pdf',
                                                      'https://www.icbc-axa.com.example.org/file.pdf')
        result = await CatalogReader(self.adapter).walk()
        self.assertTrue(result.complete)
        terms = result.rows[0].attachments[0]
        self.assertEqual((terms.kind, terms.status, terms.url), ('clause', 'invalid', None))
        self.assertIn('example.org', terms.raw)

    async def test_transport_schema_and_unverified_pagination_do_not_claim_coverage(self):
        entry = self.adapter.list_catalogs()[0]
        with self.assertRaises(ValueError):
            await self.adapter.read_page(CatalogQuery(entry, cursor=2))
        self.gateway.error = CompanyHttpError(403)
        result = await CatalogReader(self.adapter).walk()
        self.assertFalse(result.complete)
        self.assertEqual({failure.details['httpStatus'] for failure in result.failures}, {403})

        self.gateway.error = None
        original = self.gateway.html
        self.gateway.html = original.replace('<th>历史版本</th>', '<th>其他</th>', 1)
        result = await CatalogReader(self.adapter).walk()
        self.assertEqual(result.coverage[0].failures[0].code, 'invalid_response')
        self.assertFalse(result.coverage[0].terminal)
        self.assertTrue(result.coverage[1].complete)

        self.gateway.html = original.replace('</table>', '</table><a rel="next" href="?page=2">下一页</a>', 1)
        result = await CatalogReader(self.adapter).walk()
        self.assertEqual(result.coverage[0].failures[0].code, 'unsupported_pagination')
        self.assertFalse(result.coverage[0].terminal)
