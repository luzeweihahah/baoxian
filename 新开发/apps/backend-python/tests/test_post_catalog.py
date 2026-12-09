import unittest
from pathlib import Path
from baoxian_api.post_adapter import PostLifeAdapter
from baoxian_api.official_catalog import CatalogQuery, CatalogReader
from baoxian_api.official_identity import resolve_catalog
from bs4 import BeautifulSoup

FIXTURES = Path(__file__).parent / 'fixtures' / 'post'

class Gateway:
    def __init__(self):
        self.requests = []
        self.body = None
    async def fetch_page(self, url):
        self.requests.append(url)
        name = 'detail.html' if '/202611/' in url else 'off_sale.html' if 'publish1_3_2' in url else 'on_sale.html'
        return {'url': url, 'html': self.body if self.body is not None else (FIXTURES / name).read_text(encoding='utf-8'), 'contentType': 'text/html'}

class PostCatalogTest(unittest.IsolatedAsyncioTestCase):
    async def _identity_catalog(self, *, peer=False, broken_detail=False):
        root = BeautifulSoup((FIXTURES / 'on_sale.html').read_text(encoding='utf-8'), 'html.parser')
        items = root.select('.side02 .list li')
        for item in items[1:]:
            item.decompose()
        if peer:
            from copy import deepcopy
            extra = deepcopy(items[0])
            extra.select_one('a')['href'] = './202611/another-product.html'
            items[0].parent.append(extra)
        root_html = str(root).replace('10, 0,', '1, 0,')
        class IdentityGateway:
            async def fetch_page(self, url):
                body = ('unavailable' if broken_detail else (FIXTURES / 'detail.html').read_text(encoding='utf-8')) if url.endswith('.html') else root_html
                return {'url': url, 'html': body, 'contentType': 'text/html'}
        class OneCatalog(PostLifeAdapter):
            def list_catalogs(self):
                return super().list_catalogs()[:1]
        return await CatalogReader(OneCatalog(IdentityGateway())).walk()

    async def test_navigation_root_preserves_audit_and_unique_detail_identity(self):
        catalog = await self._identity_catalog()
        self.assertTrue(catalog.complete, catalog.failures)
        async def no_filing(url):
            self.fail('A unique name with no association filing needs no PDF download')
        resolved = await resolve_catalog(catalog, [{'id': 1, 'name': catalog.rows[0].name}], no_filing)
        self.assertEqual({c['matchEvidence']['reason'] for c in resolved['candidates']}, {'unique_name'})
        self.assertEqual({c['matchStatus'] for c in resolved['candidates']}, {'matched'})
        root, detail = catalog.rows
        self.assertEqual((root.identity_role, detail.identity_role), ('navigation', 'product'))
        self.assertEqual(detail.parent, root.ref)
        self.assertEqual(len(catalog.coverage), 2)
        self.assertEqual(len(resolved['searchedPages']), 2)
        self.assertTrue(root.source.snapshot)
        for candidate in resolved['candidates']:
            self.assertEqual(candidate['sourcePageUrl'], detail.source.url)
            self.assertEqual(candidate['snapshotHtml'], detail.source.snapshot)
            self.assertEqual(candidate['sourceRef']['parentRef']['row_key'], root.ref.row_key)
        self.assertFalse(resolved['unconfirmedOfficialIdentities'])

    async def test_navigation_root_does_not_block_exact_filing_match(self):
        catalog = await self._identity_catalog()
        products = [{'id': 1, 'name': catalog.rows[0].name, 'filingEvidence': [
            {'filing': {'status': 'verified', 'normalized': 'POST-001'}}]}]
        probes = []
        async def read_filing(url):
            probes.append(url)
            return {'status': 'homepage_only', 'normalized': 'POST-001', 'homepage': {'sha256': 'a' * 64}}
        resolved = await resolve_catalog(catalog, products, read_filing)
        self.assertEqual({c['matchEvidence']['reason'] for c in resolved['candidates']}, {'exact_filing_match'})
        self.assertEqual({c['matchStatus'] for c in resolved['candidates']}, {'matched'})
        self.assertEqual(len(probes), 1)
        self.assertTrue(all(c['rowTerms']['sha256'] == 'a' * 64 for c in resolved['candidates']))

    async def test_navigation_does_not_hide_detail_peers_or_missing_detail(self):
        async def no_filing(url):
            return {'status': 'missing'}
        for options, reason in [({'peer': True}, 'filing_evidence_incomplete'),
                                ({'broken_detail': True}, None)]:
            with self.subTest(options=options):
                catalog = await self._identity_catalog(**options)
                resolved = await resolve_catalog(catalog, [{'id': 1, 'name': catalog.rows[0].name}], no_filing)
                self.assertFalse(any(c['matchStatus'] == 'matched' for c in resolved['candidates']))
                if reason:
                    self.assertEqual({c['matchEvidence']['reason'] for c in resolved['candidates']}, {reason})
                else:
                    self.assertFalse(catalog.complete)
                    self.assertTrue(resolved['pageFailures'])

    async def test_lists_official_rows_and_follows_reverse_numbered_pages(self):
        gateway = Gateway()
        adapter = PostLifeAdapter(gateway)
        sale, stopped = adapter.list_catalogs()
        self.assertEqual([sale.sales_status, stopped.sales_status], ['在售', '停售'])
        first = await adapter.read_page(CatalogQuery(sale))
        self.assertEqual((len(first.rows), first.reported_pages, first.next_cursor), (10, 10, 9))
        self.assertEqual(first.rows[0].name, '中邮附加邮颐安顺护理保险')
        self.assertEqual(len(first.child_queries), 10)
        self.assertEqual(first.rows[0].version_status, 'unknown')
        self.assertIsNone(first.reported_total)
        gateway.body = (FIXTURES / 'on_sale.html').read_text(encoding='utf-8').replace('10, 0,', '10, 9,')
        second = await adapter.read_page(CatalogQuery(sale, 9))
        self.assertTrue(gateway.requests[-1].endswith('/index_9.html'))
        self.assertEqual((second.next_cursor, second.observed_cursor), (8, 9))
        gateway.body = gateway.body.replace('10, 9,', '10, 1,')
        last = await adapter.read_page(CatalogQuery(sale, 1))
        self.assertIsNone(last.next_cursor)
        self.assertFalse(last.failures)

    async def test_detail_uses_own_attachment_labels_and_retains_source(self):
        adapter = PostLifeAdapter(Gateway())
        root = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))
        child = root.child_queries[0]
        detail = await adapter.read_page(CatalogQuery(child.entry, parent=child.parent))
        row, = detail.rows
        self.assertEqual(row.parent, root.rows[0].ref)
        self.assertEqual([a.kind for a in row.attachments], ['clause', 'rate_table', 'prospectus', 'cash_value_table'])
        self.assertTrue(all(a.status == 'available' for a in row.attachments))
        self.assertEqual(row.attachments[0].url, 'https://www.chinapost-life.com/publish/publish1/publish1_3/publish1_3_1/202611/P020261120511778290201.pdf')
        self.assertIn('appendix="true"', row.source.snapshot)
        self.assertEqual(len({a.ref_for(row.ref) for a in row.attachments}), 4)

    async def test_product_description_pdf_is_a_prospectus(self):
        from baoxian_api.official_catalog import CatalogEntry

        class DescriptionGateway:
            async def fetch_page(self, url):
                body = ('<div class="side02"><h1>在售产品</h1><div class="txt">'
                        '<a href="./产品说明.pdf">产品说明.pdf</a></div></div>')
                return {'url': url, 'html': body}

        entry = CatalogEntry('on_sale:detail', '在售产品',
                             'https://www.chinapost-life.com/sample/index.html',
                             params={'detail': True})
        page = await PostLifeAdapter(DescriptionGateway()).read_page(CatalogQuery(entry))
        description, = [a for a in page.rows[0].attachments if a.kind == 'prospectus']
        self.assertEqual((description.status, description.source_category), ('available', '产品说明.pdf'))
        value, = [a for a in page.rows[0].attachments if a.kind == 'cash_value_table']
        self.assertEqual(value.status, 'missing')

    async def test_rejected_or_changed_html_is_a_gap(self):
        gateway = Gateway()
        adapter = PostLifeAdapter(gateway)
        gateway.body = '<html>请完成人机验证</html>'
        result = await CatalogReader(adapter).walk()
        self.assertFalse(result.complete)
        self.assertEqual({f.code for f in result.failures}, {'invalid_response'})
        async def rejected(url):
            raise RuntimeError('官网页面读取失败 HTTP 403')
        gateway.fetch_page = rejected
        result = await CatalogReader(adapter).walk()
        self.assertFalse(result.complete)
        self.assertIn('403', result.failures[0].message)

    async def test_details_missing_invalid_multiple_and_unclassified_links(self):
        gateway = Gateway()
        adapter = PostLifeAdapter(gateway)
        parent = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))
        child = parent.child_queries[0]
        gateway.body = '<div class="side02"><h1>产品</h1><div class="txt"><a href="a.pdf">旧版条款</a><a href="b.pdf">新版条款</a><a href="javascript:alert(1)">费率表</a><a href="c.zip">其他材料</a></div></div>'
        page = await adapter.read_page(CatalogQuery(child.entry, parent=child.parent))
        attachments = page.rows[0].attachments
        self.assertEqual([a.status for a in attachments if a.kind == 'clause'], ['available', 'available'])
        self.assertEqual([a.status for a in attachments if a.kind == 'rate_table'], ['invalid'])
        self.assertEqual([a.status for a in attachments if a.kind == 'prospectus'], ['missing'])
        self.assertIn('other_material', [a.kind for a in attachments])
        self.assertEqual(len({a.ref_for(page.rows[0].ref) for a in attachments}), len(attachments))

    async def test_escaped_group_links_and_cursor_mismatch_are_failures(self):
        gateway = Gateway()
        adapter = PostLifeAdapter(gateway)
        gateway.body = '<div class="side02"><div class="list"><li><a href="https://evil.example/detail.html"><h3>其他公司</h3></a></li></div></div><script>createPageHTML(1,0,"index","html","");</script>'
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))
        self.assertEqual([f.code for f in page.failures], ['invalid_row'])
        gateway.body = None
        result = await CatalogReader(adapter).walk(page_limit=2)
        self.assertIn('unexpected_page', {f.code for f in result.failures})

    async def test_full_walk_reconciles_each_catalog_and_detail(self):
        adapter = PostLifeAdapter(Gateway())
        class CompleteGateway:
            async def fetch_page(self, url):
                if 'detail-' in url:
                    body = '<div class="side02"><h1>产品</h1><div class="txt"><a href="terms.pdf">条款</a></div></div>'
                else:
                    cursor = 1 if url.endswith('index_1.html') else 0
                    body = ('<div class="side02"><div class="list"><li><a href="detail-' + str(cursor) + '.html"><h3>产品</h3></a></li></div></div>'
                            + '<script>createPageHTML(2,' + str(cursor) + ',"index","html","");</script>')
                return {'url': url, 'html': body}
        adapter.gateway = CompleteGateway()
        result = await CatalogReader(adapter).walk()
        self.assertTrue(result.complete, result.failures)
        self.assertEqual([c.observed_rows for c in result.coverage[:2]], [2, 2])
        self.assertEqual(len(result.coverage), 6)
        self.assertEqual(len({r.ref for r in result.rows}), 8)
    async def test_trusted_registration_dispatches_only_exact_legal_entity(self):
        from baoxian_api.company_registry import CatalogRegistration, CompanyRegistry
        gateway = Gateway()
        registry = CompanyRegistry(gateway, registrations=(
            CatalogRegistration('中邮人寿保险股份有限公司', ('chinapost-life.com',), PostLifeAdapter),))
        company = {'name': '中邮人寿保险股份有限公司', 'officialSiteUrl': 'http://www.chinapost-life.com'}
        self.assertIsInstance(registry.catalog_for(company, []), PostLifeAdapter)
        for name, site in [('中邮保险资产管理有限公司', company['officialSiteUrl']),
                           (company['name'], 'https://chinapost-life.com.evil.example')]:
            self.assertNotIsInstance(registry.catalog_for({'name': name, 'officialSiteUrl': site}, []), PostLifeAdapter)
    async def test_out_of_range_pagination_is_explicit_failure(self):
        adapter = PostLifeAdapter(Gateway())
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0], 10))
        self.assertIn('invalid_response', {f.code for f in page.failures})
