import unittest
from pathlib import Path
from baoxian_api.taikang_adapter import TaikangAdapter
from baoxian_api.official_catalog import CatalogQuery
from baoxian_api.product_catalog import ProductCatalog


class DesktopTest(unittest.IsolatedAsyncioTestCase):
    async def test_real_options_keep_product_and_material_status_separate(self):
        class Gateway:
            async def fetch_page(self, url):
                return {'url': url, 'html': Path(__file__).with_name('fixtures').joinpath('taikang/desktop.html').read_text(encoding='utf-8')}
        adapter = TaikangAdapter(Gateway())
        sale, stop = adapter.list_catalogs()[:2]
        self.assertEqual([sale.key, stop.key], ['main_on_sale', 'main_off_sale'])
        page = await adapter.read_page(CatalogQuery(sale))
        row = page.rows[0]
        self.assertEqual(row.name, '泰康优享安康A款终身护理保险')
        self.assertEqual([a.kind for a in row.attachments], ['clause', 'prospectus', 'rate_table', 'cash_value_table'])
        self.assertEqual(row.ref.row_key, '2654')
        catalog = ProductCatalog(adapter, {'id': 1}, [{'id': 1, 'name': row.name}])
        receipt = await catalog.query('main_on_sale', 0, 100, row.name, {1})
        self.assertEqual({c['type'] for c in receipt['candidates']}, {'clause', 'prospectus', 'rate_table', 'cash_value_table'})
        page = await adapter.read_page(CatalogQuery(stop))
        self.assertEqual(page.rows[0].raw['salesStatus'], '停售')
        self.assertEqual(page.rows[0].attachments[0].raw['enabled'], 'N')
        self.assertEqual(page.rows[0].version_status, 'unknown')
        self.assertEqual(page.rows[0].attachments[-1].status, 'missing')

    async def test_field_states_identity_versions_and_schema_failure(self):
        class Gateway:
            html = Path(__file__).with_name('fixtures').joinpath('taikang/desktop.html').read_text(encoding='utf-8')
            async def fetch_page(self, url):
                return {'url': url, 'html': self.html}
        g = Gateway()
        adapter = TaikangAdapter(g)
        entry = adapter.list_catalogs()[0]
        original = await adapter.read_page(CatalogQuery(entry))
        link = original.rows[0].attachments[0].url
        g.html = g.html.replace(link, '')
        changed = await adapter.read_page(CatalogQuery(entry))
        self.assertEqual(changed.rows[0].attachments[0].status, 'empty')
        self.assertEqual(changed.rows[0].ref.row_key, original.rows[0].ref.row_key)
        self.assertNotEqual(changed.rows[0].ref.version_key, original.rows[0].ref.version_key)
        g.html = g.html.replace('filetype="clause"', 'filetype="unexpected"', 1)
        changed = await adapter.read_page(CatalogQuery(entry))
        self.assertEqual(changed.failures[0].code, 'unknown_material')
        g.html = '<html>verification</html>'
        changed = await adapter.read_page(CatalogQuery(entry))
        self.assertEqual(changed.failures[0].code, 'invalid_response')
