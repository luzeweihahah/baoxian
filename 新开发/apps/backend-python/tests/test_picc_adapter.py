import re
import unittest
from pathlib import Path

from baoxian_api.picc_adapter import PiccLifeCatalogAdapter
from baoxian_api.company_gateway import CompanyHttpError
from baoxian_api.official_catalog import CatalogEntry, CatalogQuery, CatalogReader, RowRef


FIXTURES = Path(__file__).with_name('fixtures') / 'picc'


class Gateway:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.urls = []

    async def fetch_page(self, url):
        self.urls.append(url)
        value = next(self.responses)
        if isinstance(value, Exception):
            raise value
        return {'url': url, 'html': value, 'contentType': 'text/html'}


class PiccTests(unittest.IsolatedAsyncioTestCase):
    async def test_latest_version_statement_is_separate_from_sales_status(self):
        text = '说明：本页面产品材料为最新版本的材料'
        body = FIXTURES.joinpath('stopped.html').read_text(encoding='utf8') + f'<p>{text}。</p>'
        adapter = PiccLifeCatalogAdapter(Gateway(body))
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[1]))
        self.assertEqual(page.rows[0].version_status, 'current')
        self.assertEqual(page.rows[0].version_evidence['sourceText'], text)
        self.assertEqual(adapter.list_catalogs()[1].sales_status, '停售')

    async def test_public_catalogs_parse_real_onclick_and_source_paging(self):
        gateway = Gateway(*(FIXTURES.joinpath(name + '.html').read_text(encoding='utf8')
                            for name in ('on-sale', 'stopped')))
        adapter = PiccLifeCatalogAdapter(gateway)
        entries = adapter.list_catalogs()
        self.assertEqual([e.sales_status for e in entries], ['在售', '停售'])
        for entry, total in zip(entries, (40, 91)):
            page = await CatalogReader(adapter).read_page(CatalogQuery(entry, page_size=100))
            self.assertEqual(page.failures, ())
            self.assertEqual((len(page.rows), page.reported_pages, page.next_cursor), (8, total, 2))
            self.assertEqual(page.observed_cursor, 1)
            self.assertEqual(page.source.snapshot_kind, 'html')
            self.assertEqual({a.kind for a in page.rows[0].attachments},
                             {'clause', 'prospectus', 'rate_table', 'cash_value_table'})
            self.assertTrue(all(a.url.startswith('https://www.picclife.com/picclifewebsite/webfile/upload/')
                                for a in page.rows[0].attachments))
            self.assertEqual(page.rows[0].version_status, 'unknown')
            self.assertEqual(page.rows[0].ref, (await PiccLifeCatalogAdapter(Gateway(page.source.snapshot))
                                              .read_page(CatalogQuery(entry))).rows[0].ref)

    async def test_transport_and_invalid_document_are_not_empty_catalogs(self):
        for response, code in [(CompanyHttpError(403), 'http_error'), ('<html>验证码</html>', 'invalid_response')]:
            adapter = PiccLifeCatalogAdapter(Gateway(response))
            page = await CatalogReader(adapter).read_page(CatalogQuery(adapter.list_catalogs()[0]))
            self.assertEqual(page.failures[0].code, code)
            self.assertEqual(page.rows, ())

    async def test_local_keyword_filter_keeps_source_counts(self):
        adapter = PiccLifeCatalogAdapter(Gateway(FIXTURES.joinpath('on-sale.html').read_text(encoding='utf8')))
        page = await CatalogReader(adapter).read_page(CatalogQuery(adapter.list_catalogs()[0], keyword='岁悦金生'))
        self.assertEqual((len(page.rows), page.observed_count, page.keyword_mode), (1, 8, 'local'))

    async def test_row_reference_survives_display_markup_changes(self):
        body = FIXTURES.joinpath('on-sale.html').read_text(encoding='utf8')
        adapter = PiccLifeCatalogAdapter(Gateway(body, body.replace('class="a_b"', 'class="restyled"')))
        query = CatalogQuery(adapter.list_catalogs()[0])
        first, second = await adapter.read_page(query), await adapter.read_page(query)
        self.assertEqual([r.ref for r in first.rows], [r.ref for r in second.rows])

    async def test_group_company_attachment_is_not_acquirable(self):
        body = FIXTURES.joinpath('on-sale.html').read_text(encoding='utf8')
        body = body.replace('/picclifewebsite/webfile/upload/', 'https://www.picchealth.com/upload/')
        adapter = PiccLifeCatalogAdapter(Gateway(body))
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))
        self.assertTrue(page.rows)
        self.assertTrue(all(a.status == 'invalid' and a.url is None for r in page.rows for a in r.attachments))

    async def test_real_history_table_is_a_complete_single_document_with_parent(self):
        url = ('https://www.picclife.com/picclifewebsite/picclife/channel/history_productPayment.html'
               '?id=8a07e6956c83bb6f016c94f6548e09fe&contentId=ff8080819933941901993d9e3fc200ae')
        parent = RowRef('picc_on_sale', 'parent', 'unspecified')
        entry = CatalogEntry('picc_history_test', '历史版本', url, first_cursor=1,
                             sales_status='在售', params={'historical': True})
        adapter = PiccLifeCatalogAdapter(Gateway(FIXTURES.joinpath('history.html').read_text(encoding='utf8')))
        page = await adapter.read_page(CatalogQuery(entry, parent=parent))
        self.assertEqual(page.failures, ())
        self.assertEqual((len(page.rows), page.reported_pages, page.next_cursor), (1, 1, None))
        self.assertEqual((page.rows[0].parent, page.rows[0].version_status), (parent, 'historical'))
        self.assertEqual(page.rows[0].attachments[0].kind, 'clause')

    async def test_distinct_history_disclosure_dates_keep_distinct_references(self):
        body = FIXTURES.joinpath('history.html').read_text(encoding='utf8')
        other = body.replace('2026-07-01', '2025-07-01')
        adapter = PiccLifeCatalogAdapter(Gateway(body, other))
        entry = CatalogEntry('picc_history_test', '历史版本',
                             'https://www.picclife.com/picclifewebsite/picclife/channel/history_productPayment.html'
                             '?id=8a07e6956c83bb6f016c94f6548e09fe&contentId=ff8080819933941901993d9e3fc200ae',
                             first_cursor=1, params={'historical': True})
        query = CatalogQuery(entry, parent=RowRef('picc_on_sale', 'parent', 'unspecified'))
        first, second = await adapter.read_page(query), await adapter.read_page(query)
        self.assertNotEqual(first.rows[0].ref, second.rows[0].ref)

    async def test_source_page_two_and_public_history_link(self):
        gateway = Gateway(*(FIXTURES.joinpath(name + '.html').read_text(encoding='utf8')
                            for name in ('page-two', 'history-link')))
        adapter = PiccLifeCatalogAdapter(gateway)
        entry = adapter.list_catalogs()[0]
        page = await adapter.read_page(CatalogQuery(entry, cursor=2, page_size=10))
        self.assertEqual(gateway.urls[0], entry.url.replace('.html', '_2.html'))
        self.assertEqual((page.observed_cursor, page.next_cursor), (2, 3))
        linked = await adapter.read_page(CatalogQuery(entry))
        self.assertTrue(linked.child_queries)
        for child in linked.child_queries:
            self.assertIn(child.parent, {row.ref for row in linked.rows})
            self.assertIn('/channel/history_productPayment.html?', child.entry.url)
            self.assertTrue(child.entry.params['historical'])

    async def test_history_scope_rejects_non_history_pages_and_synthetic_second_page(self):
        from baoxian_api.product_catalog import ProductCatalog

        html = FIXTURES.joinpath('history-link.html').read_text(encoding='utf8')
        history = FIXTURES.joinpath('history.html').read_text(encoding='utf8')
        gateway = Gateway(html, history)
        adapter = PiccLifeCatalogAdapter(gateway)
        catalog = ProductCatalog(adapter, {'id': 1}, [{'id': 1, 'name': '样本'}])
        root = await catalog.query('在售', 0, 10, '', {1})
        child = root['childCatalogs'][0]
        receipt = await catalog.query(child['salesStatus'], 0, 10, '', {1}, child['catalogRef'])
        self.assertIsNone(receipt['nextPageIndex'])
        with self.assertRaises(ValueError):
            await catalog.query(child['salesStatus'], 1, 10, '', {1}, child['catalogRef'])
        self.assertEqual(len(gateway.urls), 2)

        outside = 'https://www.picclife.com/picclifewebsite/webfile/company/index.html'
        mismatch = re.sub(r'(?<=href=")[^"]*history_productPayment\.html[^"]*', outside, html)
        adapter = PiccLifeCatalogAdapter(Gateway(mismatch))
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))
        self.assertEqual(page.child_queries, ())
        self.assertIn('unresolved_history', {f.code for f in page.failures})


if __name__ == '__main__':
    unittest.main()
