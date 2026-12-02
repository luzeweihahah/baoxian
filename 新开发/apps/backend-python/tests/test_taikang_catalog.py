import unittest
from pathlib import Path

from baoxian_api.company_gateway import CompanyHttpError
from baoxian_api.official_catalog import CatalogQuery, CatalogReader
from baoxian_api.product_catalog import ProductCatalog
from baoxian_api.taikang_adapter import TaikangAdapter, MAIN_URL, INTERNET_URL

FIXTURE = Path(__file__).parent / 'fixtures' / 'taikang' / 'list.html'


class FixtureGateway:
    def __init__(self):
        self.html = FIXTURE.read_text(encoding='utf-8')
        self.error = None

    async def fetch_page(self, url):
        if self.error:
            raise self.error
        return {'url': url, 'html': self.html, 'contentType': 'text/html'}


class TaikangCatalogTest(unittest.IsolatedAsyncioTestCase):
    async def test_reads_real_internet_tables_without_claiming_main_coverage(self):
        gateway = FixtureGateway()
        adapter = TaikangAdapter(gateway)
        roots = adapter.list_catalogs()
        self.assertEqual([e.key for e in roots], ['main', 'internet_on_sale', 'internet_off_sale'])
        self.assertEqual(roots[0].url, MAIN_URL)
        result = await CatalogReader(adapter).walk()
        self.assertFalse(result.complete)
        self.assertEqual(result.coverage[0].failures[0].code, 'unsupported_catalog_protocol')
        self.assertEqual([scope.observed_rows for scope in result.coverage[1:]], [19, 69])
        self.assertTrue(all(scope.complete for scope in result.coverage[1:]))
        sale, stopped = result.rows[0], result.rows[19]
        self.assertEqual(sale.name, '泰康百万药无忧D款（庆典版）医疗保险（互联网）')
        self.assertEqual(stopped.name, '泰康瑞享一生PLUS养老年金保险（互联网）')
        self.assertEqual(sale.version_status, 'unknown')
        self.assertEqual(sale.raw['filingNumber'], '泰康人寿[2025]医疗保险130号')
        self.assertEqual(sale.raw['reportNumber'], '泰康人寿报[2025]403号-2')
        self.assertEqual(sale.source.url, INTERNET_URL)
        self.assertEqual(sale.source.snapshot, gateway.html)
        attachment, = sale.attachments
        self.assertEqual((attachment.kind, attachment.status), ('clause', 'available'))
        self.assertTrue(attachment.url.endswith('/dde1f4c6-328d-46bc-8777-c0689f9b7837.pdf'))
        self.assertNotEqual(sale.ref.catalog_key, stopped.ref.catalog_key)
        self.assertEqual(len({row.ref for row in result.rows}), 88)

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
        self.assertEqual({f.code for f in result.failures}, {'unsupported_catalog_protocol', 'invalid_response'})

    async def test_empty_exception_message_still_records_failure_type(self):
        gateway = FixtureGateway()
        gateway.error = TimeoutError()
        result = await CatalogReader(TaikangAdapter(gateway)).walk()
        self.assertTrue(all(f.message for f in result.failures))
        self.assertEqual({f.details['errorType'] for f in result.failures}, {'TimeoutError'})

    async def test_blank_or_malformed_href_does_not_become_page_url(self):
        for replacement in ('', '#', 'https://['):
            with self.subTest(href=replacement):
                gateway = FixtureGateway()
                gateway.html = gateway.html.replace(
                    'https://www.taikanglife.com/uploader/interProductFile/2026/06/25/dde1f4c6-328d-46bc-8777-c0689f9b7837.pdf', replacement)
                adapter = TaikangAdapter(gateway)
                page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[1]))
                self.assertEqual(page.rows[0].attachments[0].status, 'invalid')
                self.assertIsNone(page.rows[0].attachments[0].url)

    async def test_identity_survives_serial_changes_and_keyword_filter_is_local(self):
        gateway = FixtureGateway()
        reader = CatalogReader(TaikangAdapter(gateway))
        entry = reader.adapter.list_catalogs()[1]
        first = await reader.read_page(CatalogQuery(entry))
        gateway.html = gateway.html.replace('<td>1</td>', '<td>999</td>')
        second = await reader.read_page(CatalogQuery(entry, keyword=first.rows[0].name), refresh=True)
        self.assertEqual(len(second.rows), 1)
        self.assertEqual(second.rows[0].ref, first.rows[0].ref)
        self.assertEqual(second.observed_count, 19)
        self.assertEqual(second.keyword_mode, 'local')

    async def test_invalid_attachments_and_schema_drift_remain_visible(self):
        gateway = FixtureGateway()
        adapter = TaikangAdapter(gateway)
        entry = adapter.list_catalogs()[1]
        gateway.html = gateway.html.replace('href="https://www.taikanglife.com/uploader/interProductFile/2026/06/25/dde1f4c6-328d-46bc-8777-c0689f9b7837.pdf"', 'href="javascript:void(0)"')
        page = await adapter.read_page(CatalogQuery(entry))
        self.assertEqual(page.rows[0].attachments[0].status, 'invalid')
        gateway.html = gateway.html.replace('<th>报备文件编号</th>', '<th>changed</th>')
        page = await adapter.read_page(CatalogQuery(entry))
        self.assertEqual(page.failures[0].code, 'invalid_response')

    async def test_rejects_unverified_pagination(self):
        gateway = FixtureGateway()
        adapter = TaikangAdapter(gateway)
        entry = adapter.list_catalogs()[1]
        with self.assertRaises(ValueError):
            await adapter.read_page(CatalogQuery(entry, cursor=2))
        gateway.html += '<div class="h-pagenums"><a href="list_423_2.html">下一页</a></div>'
        page = await adapter.read_page(CatalogQuery(entry))
        self.assertIn('unsupported_pagination', {f.code for f in page.failures})

    async def test_common_query_projects_source_refs_and_main_failure_blocks_negative_result(self):
        gateway = FixtureGateway()
        product = {'id': 16, 'name': '泰康百万药无忧D款（庆典版）医疗保险（互联网）'}
        catalog = ProductCatalog(TaikangAdapter(gateway), {'id': 16}, [product])
        receipt = await catalog.query('在售', 0, 100, product['name'], {16})
        candidate, = receipt['candidates']
        self.assertEqual(candidate['productIds'], [16])
        self.assertEqual(candidate['attachmentRef']['row']['catalog_key'], 'internet_on_sale')
        self.assertEqual(candidate['snapshotHtml'], gateway.html)
        self.assertEqual(candidate['sourcePageUrl'], INTERNET_URL)
        receipt = await catalog.query('产品基本信息（协议待核）', 0, 100, '', {16})
        self.assertEqual(receipt['status'], 'failed')
        self.assertEqual(receipt['notFoundProductIds'], [])
        self.assertEqual(receipt['failure']['code'], 'unsupported_catalog_protocol')
