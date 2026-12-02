import json
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from baoxian_api.pa_adapter import PingAnLifeAdapter
from baoxian_api.official_catalog import CatalogQuery, CatalogReader


ROW = {'planCode': '1859/1859H', 'actualPlanCode': '1859', 'versionNo': '1859-2',
       'clauseName': '平安御享禧越养老年金保险（分红型）', 'versionCount': '2',
       'clauseContent': '1', 'premAttachment': '0', 'productInstruction': '1',
       'existResvAttachment': '1', 'startDate': '2026-11-08'}


class Gateway:
    def __init__(self, data=None, error=None):
        self.data = data if data is not None else {'CODE': '00', 'DATA': [ROW]}
        self.error = error
        self.calls = []

    async def fetch_page(self, url, request=None):
        self.calls.append((url, request))
        if self.error:
            raise self.error
        return {'url': url, 'html': json.dumps(self.data, ensure_ascii=False), 'contentType': 'application/json'}


class PaTests(unittest.IsolatedAsyncioTestCase):
    async def test_equivalence_cannot_hide_status_url_or_historical_competitors(self):
        from dataclasses import replace
        from baoxian_api.product_catalog import ProductCatalog
        from baoxian_api.official_catalog import CatalogPage, CatalogSource
        for difference in ('sales', 'url', 'history', 'no_attestation'):
            with self.subTest(difference=difference):
                class Adapter(PingAnLifeAdapter):
                    async def read_page(self, query):
                        if query.entry.key not in ('products_Y', 'new_Y', 'products_N'):
                            return CatalogPage(CatalogSource(query.entry.url))
                        if (query.entry.key == 'products_N') != (difference == 'sales'):
                            return CatalogPage(CatalogSource(query.entry.url))
                        page = await super().read_page(query)
                        row = replace(page.rows[0], equivalence_key='same')
                        if query.entry.key == 'new_Y':
                            if difference == 'url':
                                row = replace(row, attachments=tuple(replace(a, url=a.url + '&different=1')
                                              if a.kind == 'clause' else a for a in row.attachments))
                            elif difference == 'history':
                                row = replace(row, equivalence_key=None)  # history current echo is not attested
                            elif difference == 'no_attestation':
                                row = replace(row, equivalence_key=None)
                        return replace(page, rows=(row,), child_queries=())
                # Always retain at least two competitors; sales spans Y and N.
                class Both(Adapter):
                    async def read_page(self, query):
                        if difference == 'sales' and query.entry.key == 'products_Y':
                            page = await PingAnLifeAdapter.read_page(self, query)
                            return replace(page, rows=(replace(page.rows[0], equivalence_key='same'),), child_queries=())
                        return await super().read_page(query)
                adapter = Both(Gateway())
                async def filing(url):
                    return {'status': 'homepage_only', 'normalized': 'TEST', 'homepage': {'sha256': 'same'}}
                adapter.read_filing = filing
                products = [{'id': 1, 'name': ROW['clauseName'], 'filingEvidence': [{'filing': {'status': 'verified', 'normalized': 'TEST'}}]}]
                result = await ProductCatalog(adapter, {'id': 1}, products).resolve()
                self.assertEqual({c['matchEvidence']['reason'] for c in result['candidates']}, {'multiple_filing_matches'})

    async def test_equivalent_current_directories_resolve_without_losing_materials(self):
        from baoxian_api.product_catalog import ProductCatalog
        class ScopedGateway(Gateway):
            async def fetch_page(self, url, request=None):
                params = json.loads(request['body'])
                rows = [{**ROW, 'versionCount': '1'}] if params.get('isOrNotSale') == 'Y' else []
                return {'url': url, 'html': json.dumps({'CODE': '00', 'DATA': rows})}
        adapter = PingAnLifeAdapter(ScopedGateway())
        async def filing(url):
            return {'status': 'homepage_only', 'normalized': 'TEST', 'homepage': {'sha256': 'same'}}
        adapter.read_filing = filing
        products = [{'id': 1, 'name': ROW['clauseName'], 'filingEvidence': [{'filing': {'status': 'verified', 'normalized': 'TEST'}}]}]
        result = await ProductCatalog(adapter, {'id': 1}, products).resolve()
        self.assertTrue(result['coverageComplete'])
        self.assertEqual(len(result['candidates']), 9)
        self.assertEqual({c['matchEvidence']['reason'] for c in result['candidates']}, {'exact_filing_match'})
        self.assertEqual({c['sourceRef']['catalogKey'] for c in result['candidates']}, {'products_Y', 'new_Y', 'internet_Y'})

    async def test_public_catalog_and_history(self):
        gateway = Gateway()
        adapter = PingAnLifeAdapter(gateway)
        entries = adapter.list_catalogs()
        self.assertEqual(len(entries), 6)
        page = await adapter.read_page(CatalogQuery(entries[0], page_size=1))
        self.assertEqual(page.observed_count, 1)
        self.assertIsNone(page.reported_total)  # API returns a complete array, no count.
        self.assertIsNone(page.next_cursor)
        row = page.rows[0]
        self.assertEqual(row.ref.row_key, '1859/1859H')
        self.assertEqual(row.ref.version_key, '1859-2')
        self.assertEqual(row.version_status, 'current')
        by_kind = {a.kind: a for a in row.attachments}
        self.assertEqual(by_kind['rate_table'].status, 'empty')
        self.assertEqual(by_kind['prospectus'].status, 'available')
        self.assertEqual(parse_qs(urlsplit(by_kind['cash_value_table'].url).query),
                         {'planCode': ['1859'], 'versionNo': ['1859-2'], 'attachmentType': ['12']})
        self.assertEqual(len(page.child_queries), 1)
        child = page.child_queries[0]
        history = await adapter.read_page(CatalogQuery(child.entry, parent=child.parent))
        self.assertEqual(history.rows[0].parent, row.ref)
        self.assertEqual(history.rows[0].version_status, 'current')  # history API includes latest version too
        self.assertIsNone(history.rows[0].equivalence_key)
        self.assertEqual(json.loads(gateway.calls[-1][1]['body']), {'planCode': ROW['planCode'], 'isOnlyNew': 'N'})

    async def test_channels_and_status_are_sent_to_site(self):
        gateway = Gateway({'CODE': '00', 'DATA': []})
        adapter = PingAnLifeAdapter(gateway)
        for entry in adapter.list_catalogs():
            page = await adapter.read_page(CatalogQuery(entry))
            self.assertFalse(page.failures)
            params = json.loads(gateway.calls[-1][1]['body'])
            self.assertEqual(params['isOrNotSale'], 'N' if entry.sales_status == '停售' else 'Y')
            self.assertEqual(params['planSalesStatus'], params['isOrNotSale'])
        self.assertEqual(json.loads(gateway.calls[-1][1]['body'])['planSalesChannel'], '8')

    async def test_denial_and_bad_rows_remain_failures(self):
        entry = PingAnLifeAdapter(Gateway()).list_catalogs()[0]
        for data in ({'CODE': '31019888', 'DATA': []}, {'CODE': '00', 'DATA': {}}, {'CODE': '00', 'DATA': [{}]}):
            page = await PingAnLifeAdapter(Gateway(data)).read_page(CatalogQuery(entry))
            self.assertTrue(page.failures)
            self.assertIsNotNone(page.source.snapshot)
        page = await PingAnLifeAdapter(Gateway(error=RuntimeError('HTTP 403'))).read_page(CatalogQuery(entry))
        self.assertEqual(page.failures[0].code, 'request_error')

    async def test_reader_walk_empty_arrays_is_complete(self):
        result = await CatalogReader(PingAnLifeAdapter(Gateway({'CODE': '00', 'DATA': []}))).walk()
        self.assertTrue(result.complete)
        self.assertEqual(len(result.coverage), 6)

    async def test_older_version_and_missing_flags_are_preserved(self):
        adapter = PingAnLifeAdapter(Gateway())
        root = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))
        child = root.child_queries[0]
        gateway = Gateway({'CODE': '00', 'DATA': [{**ROW, 'versionNo': '1859-1'}]})
        page = await PingAnLifeAdapter(gateway).read_page(CatalogQuery(child.entry, parent=child.parent))
        self.assertEqual(page.rows[0].version_status, 'historical')
        self.assertIsNone(page.rows[0].equivalence_key)
        self.assertEqual(next(a for a in page.rows[0].attachments if a.field == 'approveList').status, 'missing')
        self.assertIn('1859-1', page.rows[0].attachments[0].url)

    async def test_registration_contract_excludes_other_group_entities(self):
        from baoxian_api.company_registry import CatalogRegistration, CompanyRegistry
        registry = CompanyRegistry(Gateway(), registrations=(CatalogRegistration(
            '中国平安人寿保险股份有限公司', ('life.pingan.com',), PingAnLifeAdapter),))
        company = {'name': '中国平安人寿保险股份有限公司', 'officialSiteUrl': 'https://life.pingan.com'}
        self.assertIsInstance(registry.catalog_for(company, []), PingAnLifeAdapter)
        for name, site in [('平安健康保险股份有限公司', 'https://life.pingan.com'),
                           ('中国平安人寿保险股份有限公司', 'https://health.pingan.com'),
                           ('平安养老保险股份有限公司', 'https://yl.pingan.com')]:
            self.assertNotIsInstance(registry.catalog_for({'name': name, 'officialSiteUrl': site}, []), PingAnLifeAdapter)

    async def test_real_history_fixture_retains_versions(self):
        data = json.loads((Path(__file__).parent / 'fixtures/pa/history.json').read_text(encoding='utf-8'))
        latest = data['DATA'][-1]
        adapter = PingAnLifeAdapter(Gateway({'CODE': '00', 'DATA': [latest]}))
        root = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))
        child = root.child_queries[0]
        history = await PingAnLifeAdapter(Gateway(data)).read_page(CatalogQuery(child.entry, parent=child.parent))
        self.assertEqual([r.version_status for r in history.rows], ['historical', 'current'])
        self.assertEqual([r.ref.version_key for r in history.rows], ['L0611-1', 'L0611-2'])
