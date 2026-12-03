import unittest
from pathlib import Path
from baoxian_api.official_catalog import CatalogQuery, CatalogEntry, CatalogReader, RowRef
from baoxian_api.official_identity import resolve_catalog
from baoxian_api.nci_adapter import NciAdapter


class Gateway:
    async def fetch_page(self, url):
        return {'url': url, 'html': (Path(__file__).parent / 'fixtures/nci_catalog.html').read_text(encoding='utf-8')}


class NciTests(unittest.IsolatedAsyncioTestCase):
    async def test_historical_terms_match_their_own_filing_record_and_preserve_status(self):
        from baoxian_api.product_catalog import ProductCatalog
        from baoxian_api.official_identity import candidate_terms_checks

        class VersionDirectory:
            async def fetch_page(self, url):
                if '/node/372' in url:
                    body = ('<div class="basicInfo-productList"><table><tbody><tr>'
                            '<td>1</td><td>产品A</td><td>寿险</td><td>在售</td><td>'
                            '<a href="/node/670?riskCode=A&status=1">条款</a>'
                            '</td></tr></tbody></table></div>')
                else:
                    body = ('<div class="insuranceTable"><table><tbody>'
                            '<tr><td>1</td><td><a href="/new.pdf">产品A</a></td><td></td></tr>'
                            '<tr><td>2</td><td><a href="/old.pdf">产品A</a></td><td>2026-11-26</td></tr>'
                            '</tbody></table></div>')
                return {'url': url, 'html': body}

        adapter = NciAdapter(VersionDirectory())
        async def read_filing(url):
            old = url.endswith('/old.pdf')
            return {'status': 'homepage_only', 'normalized': '080' if old else '134',
                    'homepage': {'sha256': ('b' if old else 'a') * 64}}

        adapter.read_filing = read_filing
        products = [
            {'id': number, 'name': '产品A', 'filingEvidence': [
                {'filing': {'status': 'verified', 'normalized': code}},
            ]}
            for number, code in [(1, '134'), (2, '080')]
        ]
        result = await ProductCatalog(adapter, {'id': 3}, products).resolve(writable_ids={2})
        self.assertEqual(len(result['candidates']), 1)
        historic, = result['candidates']
        self.assertEqual(historic['productIds'], [2])
        self.assertEqual(historic['matchStatus'], 'matched')
        self.assertEqual(historic['versionStatus'], 'historical')
        self.assertEqual(historic['salesStatus'], '在售')
        self.assertEqual({proof['sha256'] for proof in candidate_terms_checks(historic)},
                         {'a' * 64, 'b' * 64})
        duplicate = {**products[1], 'id': 4}
        disputed = await ProductCatalog(adapter, {'id': 3}, [*products, duplicate]).resolve(writable_ids={2})
        historic, = disputed['candidates']
        self.assertEqual(historic['matchStatus'], 'ambiguous')
        self.assertFalse(candidate_terms_checks(historic))

    async def test_explicit_no_materials_retains_empty_fields(self):
        class Empty:
            async def fetch_page(self, url):
                return {'url': url, 'html': '<div class="basicInfo-productList"><table><tbody><tr><td>1</td><td>产品B</td><td>健康险</td><td>停售</td><td>暂无披露材料</td></tr></tbody></table></div>'}
        adapter = NciAdapter(Empty())
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))
        self.assertEqual(len(page.rows[0].attachments), 4)
        self.assertEqual({a.status for a in page.rows[0].attachments}, {'empty'})

    async def test_historical_subdirectory_keeps_parent_and_kind(self):
        class Detail:
            async def fetch_page(self, url):
                return {'url': url, 'html': '<div class="insuranceTable"><table><tbody><tr><td>1</td><td><a href="/old.pdf"></a></td><td>2026-11-26</td></tr></tbody></table></div>'}
        adapter = NciAdapter(Detail())
        parent = RowRef('all', 'product', 'v1')
        entry = CatalogEntry('detail', '条款', 'https://www.newchinalife.com/node/670?riskCode=A', params={'kind': 'clause', 'productName': '产品A'})
        page = await adapter.read_page(CatalogQuery(entry, parent=parent))
        self.assertEqual(page.rows[0].parent, parent)
        self.assertEqual(page.rows[0].name, '产品A')
        self.assertEqual(page.rows[0].version_status, 'historical')
        self.assertEqual(page.rows[0].attachments[0].kind, 'clause')
        self.assertEqual(page.rows[0].attachments[0].url, 'https://www.newchinalife.com/old.pdf')

    async def test_current_subdirectory_version(self):
        class Detail:
            async def fetch_page(self, url):
                return {"url": url, "html": '<div class="insuranceTable"><table><tbody><tr><td>1</td><td><a href="/new.pdf"></a></td><td></td></tr></tbody></table></div>'}
        adapter = NciAdapter(Detail())
        page = await adapter.read_page(CatalogQuery(CatalogEntry("detail", "条款", "https://www.newchinalife.com/node/670", params={"kind": "clause", "productName": "产品"}), parent=RowRef("all", "p", "v")))
        self.assertEqual(page.rows[0].version_status, "current")

    async def test_current_materials_share_root_identity_and_keep_their_sources(self):
        class VersionDirectory:
            async def fetch_page(self, url):
                if '/node/372' in url:
                    html = ('<div class="basicInfo-productList"><table><tbody><tr>'
                            '<td>1</td><td>产品A</td><td>寿险</td><td>在售</td><td>'
                            '<a href="/node/670?riskCode=A">条款</a>'
                            '<a href="/node/2430?riskCode=A">产品说明书</a>'
                            '<a href="/rate.pdf">费率表</a></td></tr></tbody></table></div>')
                else:
                    document = 'terms' if '/node/670' in url else 'brochure'
                    html = ('<div class="insuranceTable"><table><tbody><tr><td>1</td>'
                            f'<td><a href="/{document}.pdf">产品A</a></td>'
                            '<td></td></tr></tbody></table></div>')
                return {'url': url, 'html': html}

        async def filing(url):
            self.assertTrue(url.endswith('/terms.pdf'))
            return {'status': 'homepage_only', 'normalized': 'A2026', 'homepage': {'sha256': 'a' * 64}}

        catalog = await CatalogReader(NciAdapter(VersionDirectory())).walk()
        product = {'id': 1, 'name': '产品A', 'filingEvidence': [
            {'filing': {'status': 'verified', 'normalized': 'A2026'}},
        ]}
        result = await resolve_catalog(catalog, [product], filing)
        self.assertTrue(result['coverageComplete'])
        candidates = {item['type']: item for item in result['candidates']}
        self.assertEqual(set(candidates), {'clause', 'rate_table', 'prospectus'})
        for kind, path in [('clause', '/node/670'), ('rate_table', '/node/372'), ('prospectus', '/node/2430')]:
            self.assertIn(path, candidates[kind]['sourcePageUrl'])
            self.assertEqual(candidates[kind]['matchEvidence']['reason'], 'exact_filing_match')
            self.assertEqual(candidates[kind]['rowTerms']['sha256'], 'a' * 64)
        self.assertTrue(all(item['matchStatus'] == 'matched' for item in result['materials']))

    async def test_public_directory_and_children(self):
        adapter = NciAdapter(Gateway())
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0], 1))
        self.assertEqual(page.reported_total, 852)
        self.assertEqual(page.next_cursor, 2)
        self.assertEqual(page.rows[0].name, '新华人寿保险股份有限公司宏安世家锦泰版终身寿险（分红型）')
        self.assertEqual(page.rows[0].attachments[1].kind, 'cash_value_table')
        self.assertEqual(len(page.child_queries), 2)
        self.assertIn('riskCode=00S52000', page.child_queries[0].entry.url)

    async def test_child_pagination_preserves_query(self):
        class Paging:
            async def fetch_page(self, url):
                self.url = url
                return {"url": url, "html": '<div class="insuranceTable"><table><tbody></tbody></table></div><div class="selectPage">2</div><span>共2页，0条</span>'}
        gateway = Paging()
        adapter = NciAdapter(gateway)
        entry = CatalogEntry("detail", "条款", "https://www.newchinalife.com/node/670?riskCode=A&status=2")
        page = await adapter.read_page(CatalogQuery(entry, 2, parent=RowRef("all", "p", "v")))
        self.assertEqual(gateway.url, "https://www.newchinalife.com/node/670_2?riskCode=A&status=2")
        self.assertEqual(page.observed_cursor, 2)
        self.assertIsNone(page.next_cursor)

    async def test_request_failure_is_not_empty_catalog(self):
        class Broken:
            async def fetch_page(self, url):
                raise RuntimeError('HTTP 403')
        adapter = NciAdapter(Broken())
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0], 1))
        self.assertEqual(page.failures[0].code, 'request_error')
        self.assertIn('403', page.failures[0].message)
