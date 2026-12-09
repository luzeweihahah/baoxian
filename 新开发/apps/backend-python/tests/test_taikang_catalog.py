import unittest
from pathlib import Path

from baoxian_api.company_gateway import CompanyHttpError
from baoxian_api.official_catalog import CatalogEntry, CatalogQuery, CatalogReader
from baoxian_api.product_catalog import ProductCatalog
from baoxian_api.taikang_adapter import TaikangAdapter, MAIN_URL

FIXTURE = Path(__file__).parent / 'fixtures' / 'taikang' / 'desktop.html'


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


class TaikangCatalogTest(unittest.IsolatedAsyncioTestCase):
    async def test_walk_only_fetches_the_basic_product_directory(self):
        gateway = FixtureGateway()
        adapter = TaikangAdapter(gateway)
        self.assertEqual([e.key for e in adapter.list_catalogs()], ['main_on_sale', 'main_off_sale'])
        result = await CatalogReader(adapter).walk()
        self.assertTrue(result.complete)
        self.assertEqual([scope.observed_rows for scope in result.coverage], [2, 2])
        self.assertEqual(set(gateway.calls), {MAIN_URL})
        excluded = CatalogEntry('internet_on_sale', '互联网保险',
                                'https://www.taikanglife.com/publicinfonew/specialinfo/internetinfonew/protermsnew/list_423_1.html')
        with self.assertRaises(ValueError):
            await adapter.read_page(CatalogQuery(excluded))
        self.assertEqual(set(gateway.calls), {MAIN_URL})

    async def test_http_and_schema_failures_do_not_claim_empty_catalog(self):
        gateway = FixtureGateway()
        gateway.error = CompanyHttpError(403)
        result = await CatalogReader(TaikangAdapter(gateway)).walk()
        self.assertFalse(result.complete)
        self.assertTrue(all(not scope.terminal for scope in result.coverage))
        self.assertTrue(all(f.details['httpStatus'] == 403 for f in result.failures))
        gateway.error = None
        gateway.html = '<html><body>verification</body></html>'
        result = await CatalogReader(TaikangAdapter(gateway)).walk()
        self.assertFalse(result.complete)
        self.assertEqual({f.code for f in result.failures}, {'invalid_response'})

    async def test_empty_exception_message_still_records_failure_type(self):
        gateway = FixtureGateway()
        gateway.error = TimeoutError()
        result = await CatalogReader(TaikangAdapter(gateway)).walk()
        self.assertTrue(all(f.message for f in result.failures))
        self.assertEqual({f.details['errorType'] for f in result.failures}, {'TimeoutError'})

    async def test_identity_survives_serial_changes_and_keyword_filter_is_local(self):
        gateway = FixtureGateway()
        reader = CatalogReader(TaikangAdapter(gateway))
        entry = reader.adapter.list_catalogs()[0]
        first = await reader.read_page(CatalogQuery(entry))
        gateway.html = gateway.html.replace('<td>1</td>', '<td>999</td>')
        second = await reader.read_page(CatalogQuery(entry, keyword=first.rows[0].name), refresh=True)
        self.assertEqual(len(second.rows), 1)
        self.assertEqual(second.rows[0].ref, first.rows[0].ref)
        self.assertEqual(second.observed_count, 2)
        self.assertEqual(second.keyword_mode, 'local')

    async def test_rejects_unverified_pagination(self):
        gateway = FixtureGateway()
        adapter = TaikangAdapter(gateway)
        entry = adapter.list_catalogs()[0]
        with self.assertRaises(ValueError):
            await adapter.read_page(CatalogQuery(entry, cursor=2))
        gateway.html += '<div class="h-pagenums"><a href="list_542_2.html">下一页</a></div>'
        page = await adapter.read_page(CatalogQuery(entry))
        self.assertIn('unsupported_pagination', {f.code for f in page.failures})

    async def test_common_query_projects_source_refs_and_main_failure_blocks_negative_result(self):
        gateway = FixtureGateway()
        product = {'id': 16, 'name': '泰康优享安康A款终身护理保险'}
        catalog = ProductCatalog(TaikangAdapter(gateway), {'id': 16}, [product])
        receipt = await catalog.query('在售', 0, 100, product['name'], {16})
        candidate = next(item for item in receipt['candidates'] if item['type'] == 'clause')
        self.assertEqual(candidate['productIds'], [16])
        self.assertEqual(candidate['attachmentRef']['row']['catalog_key'], 'main_on_sale')
        self.assertEqual(candidate['snapshotHtml'], gateway.html)
        self.assertEqual(candidate['sourcePageUrl'], MAIN_URL)
        gateway.html = '<html>不可用</html>'
        receipt = await catalog.query('在售', 0, 100, '', {16})
        self.assertEqual(receipt['status'], 'failed')
        self.assertEqual(receipt['notFoundProductIds'], [])
        self.assertEqual(receipt['failure']['code'], 'invalid_response')
