from pathlib import Path
import re
import tempfile
import unittest

from baoxian_api.cpic_adapter import CpicLifeAdapter
from baoxian_api.official_catalog import CatalogQuery, CatalogReader
from baoxian_api.product_catalog import ProductCatalog
from baoxian_api.catalog_acceptance import _manifest, _report, _save_receipt

FIXTURES = Path(__file__).parent / 'fixtures' / 'cpic'


class Gateway:
    def __init__(self, name='zbcp-sx'):
        self.name = name
        self.requests = []

    async def fetch_page(self, url, request=None):
        self.requests.append(url)
        name = 'prospectus' if '/c/2023-06-15/' in url else self.name
        return {'url': url, 'html': (FIXTURES / (name + '.html')).read_text(encoding='utf8')}


class BrokenDetailGateway(Gateway):
    def __init__(self, broken_id='108506'):
        super().__init__()
        self.broken_id = broken_id

    async def fetch_page(self, url, request=None):
        if '/c/' in url:
            return {'url': url, 'html': '<html>历史版本信息<table id="example"></table></html>'}
        page = await super().fetch_page(url)
        page['html'] = re.sub(r'href="[^"]*' + self.broken_id + r'[^"]*"',
                              'href="/c/2025-09-04/1875130.shtml"', page['html'])
        page['html'] = page['html'].replace('<a href="index_2.shtml">下一页</a> 第 /2页', ' 第 /1页')
        return page


class OneRootAdapter(CpicLifeAdapter):
    def list_catalogs(self):
        return super().list_catalogs()[:1]

    async def read_filing(self, url):
        code = 'A' if '/108503.pdf' in url else 'B'
        return {'status': 'homepage_only', 'normalized': code, 'homepage': {'sha256': code * 64}}


class CpicCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_attachment_intermediate_requires_the_official_file_template(self):
        class HistoryWithRedirect(BrokenDetailGateway):
            async def fetch_page(self, url, request=None):
                if '/c/' in url:
                    return {'url': url, 'html': '<title>历史版本信息</title>'
                            '<script>window.location.href="/upload/another-product.pdf"</script>'}
                return await super().fetch_page(url)

        adapter = OneRootAdapter(HistoryWithRedirect())
        result = await CatalogReader(adapter).walk()
        self.assertTrue(result.complete)
        prospectus = next(a for a in result.rows[0].attachments if a.kind == 'prospectus')
        self.assertEqual(prospectus.status, 'invalid')
        self.assertIsNone(prospectus.url)
        self.assertEqual(prospectus.raw['diagnostic']['code'], 'attachment_resolution_error')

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
            async def fetch_page(self, url, request=None):
                if '/c/2023-06-15/' in url:
                    self_request = {'followRedirects': False}
                    assert request == self_request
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
            async def fetch_page(self, url, request=None):
                return {'url': url, 'html': '<html>Access denied</html>'}
        adapter = CpicLifeAdapter(BadGateway())
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))
        self.assertEqual(page.failures[0].code, 'invalid_response')

    async def test_untruncated_name_and_request_failure_receipt(self):
        class TruncatedTitleGateway(Gateway):
            async def fetch_page(self, url, request=None):
                page = await super().fetch_page(url)
                page['html'] = page['html'].replace(
                    'title="太保鑫福相伴（优享26A）终身寿险（分红型）"', 'title="太保鑫福相伴"')
                return page
        adapter = CpicLifeAdapter(TruncatedTitleGateway())
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))
        self.assertEqual(page.rows[0].name, '太保鑫福相伴（优享26A）终身寿险（分红型）')
        class RejectedGateway:
            async def fetch_page(self, url, request=None):
                raise RuntimeError('官网页面读取失败 HTTP 403')
        rejected = CpicLifeAdapter(RejectedGateway())
        result = await CatalogReader(rejected).walk()
        self.assertFalse(result.complete)
        self.assertEqual(len(result.failures), 8)
        self.assertTrue(all('403' in failure.message for failure in result.failures))

    async def test_site_legacy_filename_parameter_and_failed_detail(self):
        class LegacyGateway(Gateway):
            async def fetch_page(self, url, request=None):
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
        self.assertEqual(page.failures, ())
        diagnostic = page.rows[0].attachments[3].raw['diagnostic']
        self.assertEqual(diagnostic['code'], 'attachment_resolution_error')
        self.assertIn('403', diagnostic['message'])

    async def test_public_walk_retains_parent_links_and_detects_repeated_pages(self):
        class HistoryGateway(Gateway):
            async def fetch_page(self, url, request=None):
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
            async def fetch_page(self, url, request=None):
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

    async def test_product_catalog_scopes_nonclause_failures_and_original_gaps(self):
        adapter = OneRootAdapter(BrokenDetailGateway())
        rows = (await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0]))).rows
        products = [{'id': index, 'name': row.name, 'filingEvidence': [
            {'filing': {'status': 'verified', 'normalized': code}}]}
            for index, row, code in zip((1, 2), rows, ('A', 'B'))]
        catalog = ProductCatalog(adapter, {'id': 35}, products)
        receipt = await catalog.resolve()
        self.assertTrue(receipt['coverageComplete'])
        self.assertEqual(receipt['pageFailures'], [])
        normal = [c for c in receipt['candidates'] if c['productIds'] == [2]]
        self.assertTrue(normal)
        self.assertTrue(all(c['matchStatus'] == 'matched' and
                            c['matchEvidence']['reason'] == 'exact_filing_match' for c in normal))
        failure, = receipt['attachmentFailures']
        self.assertEqual((failure['productIds'], failure['type'], failure['fieldStatus']),
                         ([1], 'prospectus', 'invalid'))
        self.assertEqual(failure['raw']['detailUrl'], 'https://www.cpic.com.cn/c/2025-09-04/1875130.shtml')
        self.assertEqual(failure['raw']['diagnostic']['code'], 'attachment_resolution_error')
        self.assertIn('历史版本信息', failure['raw']['snapshot'])
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            result = await CatalogReader(adapter).walk()
            manifest = _manifest(result, {'company': 'CP'}, directory)
            invalid, = [r for r in manifest['references'] if r['attachment']['status'] == 'invalid']
            _save_receipt(directory, invalid, {'status': 'unresolved', 'reason': 'invalid'})
            report = _report(directory, manifest)
            self.assertTrue(report['catalogComplete'])
            self.assertFalse(report['complete'])
            self.assertIn({'id': invalid['id'], 'reason': 'invalid',
                           'receipt': 'receipts/' + invalid['id'] + '.json'}, report['unresolved'])

    async def test_clause_redirect_failure_still_blocks_catalog_identity(self):
        adapter = OneRootAdapter(BrokenDetailGateway('108503'))
        result = await CatalogReader(adapter).walk()
        self.assertFalse(result.complete)
        self.assertEqual(result.failures[0].code, 'attachment_resolution_error')
        normal = result.rows[1]
        catalog = ProductCatalog(adapter, {'id': 35}, [{'id': 2, 'name': normal.name,
            'filingEvidence': [{'filing': {'status': 'verified', 'normalized': 'B'}}]}])
        receipt = await catalog.resolve()
        self.assertTrue(receipt['pageFailures'])
        self.assertTrue(all(c['matchEvidence']['reason'] == 'incomplete_catalog'
                            for c in receipt['candidates']))


if __name__ == '__main__':
    unittest.main()
