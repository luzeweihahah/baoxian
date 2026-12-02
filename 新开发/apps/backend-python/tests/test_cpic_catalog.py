from pathlib import Path
import re
import unittest

from baoxian_api.cpic_adapter import CpicLifeAdapter
from baoxian_api.official_catalog import CatalogQuery, CatalogReader

FIXTURES = Path(__file__).parent / 'fixtures' / 'cpic'


class Gateway:
    def __init__(self, name='zbcp-sx'):
        self.name = name
        self.requests = []

    async def fetch_page(self, url):
        self.requests.append(url)
        name = 'prospectus' if '/c/2023-06-15/' in url else self.name
        return {'url': url, 'html': (FIXTURES / (name + '.html')).read_text(encoding='utf8')}


class CpicCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_roots_and_site_pagination(self):
        adapter = CpicLifeAdapter(Gateway())
        roots = adapter.list_catalogs()
        self.assertEqual(len(roots), 8)
        self.assertEqual({r.sales_status for r in roots}, {'在售', '停售'})
        self.assertTrue(all('/xrsbx/' in r.url for r in roots))
        page = await CatalogReader(adapter).read_page(CatalogQuery(roots[0]))
        self.assertEqual(len(page.rows), 2)
        self.assertEqual(page.next_cursor, 2)
        self.assertEqual(page.reported_pages, 2)
        row = page.rows[0]
        self.assertEqual(row.name, '太保鑫福相伴（优享26A）终身寿险（分红型）')
        self.assertEqual([a.kind for a in row.attachments],
                         ['clause', 'rate_table', 'cash_value_table', 'prospectus'])
        self.assertTrue(row.attachments[0].url.endswith('/108503.pdf'))
        self.assertIn('基本保险金额表', row.attachments[1].raw)
        self.assertEqual(row.version_evidence['产品分类'], 'P3')

    async def test_stop_date_and_redirected_attachment(self):
        gateway = Gateway('tbcp-sx')
        adapter = CpicLifeAdapter(gateway)
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[4]))
        self.assertEqual(page.rows[0].version_evidence['停售日期'], '2026-6-30')
        gateway.name = 'history'
        # The observed history row has a prospectus redirect at another date;
        # use the observed 2023 redirect to independently check resolution.
        source = (FIXTURES / 'history.html').read_text(encoding='utf8')
        class RedirectGateway(Gateway):
            async def fetch_page(self, url):
                if '/c/2023-06-15/' in url:
                    return await super().fetch_page(url)
                return {'url': url, 'html': source.replace('/c/2024-02-27/1859379.shtml',
                                                          '/c/2023-06-15/1639826.shtml')}
        adapter = CpicLifeAdapter(RedirectGateway())
        parent_page = await CpicLifeAdapter(Gateway('zbcp-ywx')).read_page(
            CatalogQuery(adapter.list_catalogs()[2]))
        child = parent_page.child_queries[0]
        historical = await adapter.read_page(CatalogQuery(child.entry, parent=child.parent))
        row, = historical.rows
        self.assertEqual(row.parent, child.parent)
        self.assertEqual(row.version_status, 'historical')
        self.assertEqual(row.version_evidence['停用日期'], '2026-9-30')
        self.assertTrue(row.attachments[3].url.endswith('/71861.pdf'))
        self.assertEqual(row.attachments[2].status, 'empty')

    async def test_failure_is_not_empty_catalog(self):
        class BadGateway:
            async def fetch_page(self, url):
                return {'url': url, 'html': '<html>Access denied</html>'}
        adapter = CpicLifeAdapter(BadGateway())
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))
        self.assertEqual(page.failures[0].code, 'invalid_response')

    async def test_untruncated_name_and_request_failure_receipt(self):
        class TruncatedTitleGateway(Gateway):
            async def fetch_page(self, url):
                page = await super().fetch_page(url)
                page['html'] = page['html'].replace(
                    'title="太保鑫福相伴（优享26A）终身寿险（分红型）"', 'title="太保鑫福相伴"')
                return page
        adapter = CpicLifeAdapter(TruncatedTitleGateway())
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))
        self.assertEqual(page.rows[0].name, '太保鑫福相伴（优享26A）终身寿险（分红型）')
        class RejectedGateway:
            async def fetch_page(self, url):
                raise RuntimeError('官网页面读取失败 HTTP 403')
        rejected = CpicLifeAdapter(RejectedGateway())
        result = await CatalogReader(rejected).walk()
        self.assertFalse(result.complete)
        self.assertEqual(len(result.failures), 8)
        self.assertTrue(all('403' in failure.message for failure in result.failures))

    async def test_site_legacy_filename_parameter_and_failed_detail(self):
        class LegacyGateway(Gateway):
            async def fetch_page(self, url):
                if '/c/' in url:
                    raise RuntimeError('HTTP 403')
                page = await super().fetch_page(url)
                page['html'] = page['html'].replace('.pdf?oldName=', '.pdf&amp;OldName=')
                page['html'] = re.sub(r'href="[^"]*108506[^"]*"',
                                      'href="/c/2023-06-15/1639826.shtml"', page['html'])
                return page
        adapter = CpicLifeAdapter(LegacyGateway())
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))
        self.assertEqual(page.rows[0].attachments[1].status, 'available')
        self.assertIn('.pdf?oldName=', page.rows[0].attachments[1].url)
        self.assertEqual(page.rows[0].attachments[3].status, 'invalid')
        self.assertEqual(page.failures[0].code, 'attachment_resolution_error')
        self.assertIn('403', page.failures[0].message)

    async def test_public_walk_retains_parent_links_and_detects_repeated_pages(self):
        class HistoryGateway(Gateway):
            async def fetch_page(self, url):
                name = 'history' if '/c/' in url else 'zbcp-ywx'
                text = (FIXTURES / (name + '.html')).read_text(encoding='utf8')
                if name == 'history':
                    # Explicitly empty this field to keep this test focused on parent links.
                    text = re.sub(r'<a[^>]*1859379[^>]*>.*?</a>', '', text)
                else:
                    text += ' 第 /1页'
                return {'url': url, 'html': text}
        class OneRoot(CpicLifeAdapter):
            def list_catalogs(self):
                return super().list_catalogs()[2:3]
        result = await CatalogReader(OneRoot(HistoryGateway())).walk()
        self.assertTrue(result.complete, result.failures)
        self.assertEqual(len(result.coverage), 3)
        self.assertEqual(result.rows[2].parent, result.rows[0].ref)
        repeated = await CatalogReader(CpicLifeAdapter(Gateway())).walk(entry_keys={'zbcp_sx'})
        self.assertFalse(repeated.complete)
        self.assertIn('repeated_page', {f.code for f in repeated.failures})

    async def test_unresolved_detail_retains_actual_response(self):
        class HtmlDetailGateway(Gateway):
            async def fetch_page(self, url):
                if '/c/' in url:
                    return {'url': url, 'html': '<html>历史版本信息<table id="example"></table></html>'}
                page = await super().fetch_page(url)
                page['html'] = re.sub(r'href="[^"]*108506[^"]*"',
                                      'href="/c/2025-09-04/1875130.shtml"', page['html'])
                return page
        adapter = CpicLifeAdapter(HtmlDetailGateway())
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))
        attachment = page.rows[0].attachments[3]
        self.assertEqual(attachment.status, 'invalid')
        self.assertIn('历史版本信息', attachment.raw['snapshot'])


if __name__ == '__main__':
    unittest.main()
