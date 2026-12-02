import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from baoxian_api.official_catalog import (
    CatalogEntry, CatalogPage, CatalogQuery, CatalogReader, CatalogRow, CatalogSource, RowRef,
)
from baoxian_api.product_catalog import ProductCatalog
from baoxian_api.agent_runtime.upstream import ProductScope, _ProductTask


SOURCE = CatalogSource('https://example.test/catalog', 'snapshot')


class Adapter:
    def __init__(self, page, *, server=False):
        self.page = page
        self.entry = CatalogEntry('sale', '在售', SOURCE.url, first_cursor=1,
                                  sales_status='在售', supports_keyword=server)
        self.calls = []

    def list_catalogs(self):
        return (self.entry,)

    async def read_page(self, query):
        self.calls.append(query)
        return self.page


class CatalogCompletenessRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_terminal_nonzero_count_fails_single_page_and_walk(self):
        adapter = Adapter(CatalogPage(SOURCE, reported_total=10, reported_pages=1))
        receipt = await ProductCatalog(adapter, {'id': 42}, [{'id': 1, 'name': 'missing'}]).query(
            '在售', 0, 20, '', {1})
        self.assertEqual(receipt['status'], 'failed')
        self.assertEqual(receipt['notFoundProductIds'], [])
        self.assertEqual(receipt['catalogFailures'][0]['code'], 'terminal_count_mismatch')
        self.assertEqual(receipt['catalogFailures'][0]['details']['observedRows'], 0)
        result = await CatalogReader(adapter).walk()
        self.assertFalse(result.complete)
        self.assertEqual([f.code for f in result.failures], ['terminal_count_mismatch'])

    async def test_first_terminal_page_must_match_reported_pages(self):
        adapter = Adapter(CatalogPage(SOURCE, reported_total=0, reported_pages=2))
        page = await CatalogReader(adapter).read_page(CatalogQuery(adapter.entry, 1))
        self.assertEqual([f.code for f in page.failures], ['terminal_count_mismatch'])

    async def test_later_empty_terminal_page_cannot_satisfy_nonzero_count(self):
        adapter = Adapter(CatalogPage(SOURCE, reported_total=10, reported_pages=2))
        receipt = await ProductCatalog(adapter, {'id': 42}, [{'id': 1, 'name': 'missing'}]).query(
            '在售', 1, 20, 'missing', {1})
        self.assertEqual(receipt['status'], 'failed')
        self.assertEqual(receipt['notFoundProductIds'], [])
        self.assertEqual(receipt['catalogFailures'][0]['code'], 'terminal_count_mismatch')

    async def test_valid_single_pages_and_keyword_filter_counts(self):
        rows = tuple(CatalogRow(RowRef('sale', str(i), 'current'), name, SOURCE)
                     for i, name in enumerate(('target', 'other')))
        for server in (False, True):
            with self.subTest(server=server):
                adapter = Adapter(CatalogPage(SOURCE, rows, reported_total=2, reported_pages=1), server=server)
                page = await CatalogReader(adapter).read_page(CatalogQuery(adapter.entry, 1, keyword='target'))
                self.assertFalse(page.failures)
                self.assertEqual(page.keyword_mode, 'server' if server else 'local')
                self.assertEqual(len(page.rows), 2 if server else 1)
                self.assertEqual(adapter.calls[0].keyword, 'target' if server else '')
        for total, pages in ((0, 0), (0, 1), (None, None)):
            adapter = Adapter(CatalogPage(SOURCE, reported_total=total, reported_pages=pages))
            receipt = await ProductCatalog(adapter, {'id': 42}, [{'id': 1, 'name': 'missing'}]).query(
                '在售', 0, 20, '', {1})
            self.assertEqual(receipt['status'], 'complete')
            self.assertEqual(receipt['notFoundProductIds'], [1])

    async def test_keyword_receipts_only_establish_absence_with_valid_counts(self):
        for server in (False, True):
            for invalid in (False, True):
                with self.subTest(server=server, invalid=invalid):
                    adapter = Adapter(CatalogPage(SOURCE, reported_total=10 if invalid else 0,
                                                   reported_pages=1), server=server)
                    services = Mock(catalog=adapter, products=Mock(list_catalog_products=Mock(
                        return_value=[{'id': 1, 'name': 'missing'}])))
                    services.processor.record_catalog_outcomes = AsyncMock()
                    task = _ProductTask(ProductScope({'id': 42}, (1,)), services, Path('.'))
                    receipt = await task.query_product_catalog('在售', keyword='missing')
                    self.assertEqual(receipt['status'], 'failed' if invalid else 'complete')
                    self.assertEqual(receipt['notFoundProductIds'], [] if invalid else [1])
                    self.assertEqual(task._catalog_gaps()[0], [
                        {'productId': 1, 'status': 'query_failed' if invalid else 'not_found'}])


if __name__ == '__main__':
    unittest.main()
