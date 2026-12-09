import unittest
from pathlib import Path
from baoxian_api.taikang_adapter import TaikangAdapter
from baoxian_api.official_catalog import CatalogQuery
from baoxian_api.product_catalog import ProductCatalog


class DesktopTest(unittest.IsolatedAsyncioTestCase):
    async def test_off_sale_notice_is_retained_as_row_linked_disclosure(self):
        name = '泰康财富有约B款终身寿险（投资连结型）'
        notice = 'https://www.taikanglife.com/uploader/pubProductFile/2026/08/15/01d30d9d-2eae-4f8a-9710-84b0f632361a.pdf'

        class Gateway:
            async def fetch_page(self, url):
                body = ('<table id="tb_tab_2"><tr><th>产品名称</th><th>产品材料</th>'
                        '<th>停售时间</th><th>停售原因及后续服务措施</th></tr>'
                        f'<tr><td>{name}</td><td><select name="stopSaleFile">'
                        f'<option filetype="clause" name="2190" productname="{name}" value="/terms.pdf">'
                        '产品条款</option></select></td>'
                        f'<td>2026年08月15日</td><td><a href="{notice}">附件下载</a></td></tr></table>')
                return {'url': url, 'html': body}

        adapter = TaikangAdapter(Gateway())
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[1]))
        notices = [a for a in page.rows[0].attachments if a.kind == 'discontinuation_notice']
        self.assertEqual([(a.url, a.status) for a in notices], [(notice, 'available')])
        self.assertEqual(notices[0].raw['label'], '附件下载')
        self.assertEqual(page.rows[0].version_evidence['offSaleDate'], '2026年08月15日')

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
        receipt = await catalog.query('在售', 0, 100, row.name, {1})
        self.assertEqual({c['type'] for c in receipt['candidates']}, {'clause', 'prospectus', 'rate_table', 'cash_value_table'})
        page = await adapter.read_page(CatalogQuery(stop))
        self.assertEqual(page.rows[0].raw['salesStatus'], '停售')
        self.assertEqual(page.rows[0].attachments[0].raw['enabled'], 'N')
        self.assertEqual(page.rows[0].version_status, 'unknown')
        value, = [a for a in page.rows[0].attachments if a.kind == 'cash_value_table']
        self.assertEqual(value.status, 'missing')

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
