import unittest

from dataclasses import replace

from baoxian_api.official_catalog import (
    Attachment, CatalogEntry, CatalogFailure, CatalogPage, CatalogQuery, CatalogReader,
    CatalogRow, CatalogSource, ChildCatalogRef, RowRef,
)
from baoxian_api.official_identity import resolve_catalog
from baoxian_api.product_catalog import ProductCatalog


SOURCE = CatalogSource('https://example.com/catalog', 'snapshot')


def row(key, attachments=(), *, catalog='sale', name='同名保险', version='current', parent=None):
    return CatalogRow(RowRef(catalog, key, version), name, SOURCE, attachments,
                      version_status=version, parent=parent)


def attachment(field, key, kind, url):
    return Attachment(field, key, kind, 'available', url, url)


def product(key, code):
    return {'id': key, 'name': '同名保险', 'filingEvidence': [
        {'filing': {'normalized': code, 'status': 'verified'}},
    ]}


async def filing(url):
    code = url.rsplit('/', 1)[-1]
    return {'status': 'homepage_only', 'normalized': code,
            'homepage': {'sha256': code * 64}}


class FakeAdapter:
    def __init__(self, entries, pages):
        self.entries, self.pages, self.calls = entries, pages, []

    def list_catalogs(self):
        return self.entries

    async def read_page(self, query):
        key = query.entry.key, query.cursor
        self.calls.append((key, query.keyword))
        return self.pages[key]


class OfficialCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_archive_reference_is_acquirable_when_the_site_leaves_its_type_unclassified(self):
        entry = CatalogEntry('sale', '在售', SOURCE.url, sales_status='在售')
        archive = attachment('history', '0', 'other_material', 'https://example.com/history.ZIP?file=1')
        other = attachment('notice', '0', 'other_material', 'https://example.com/notice.pdf')
        page = CatalogPage(SOURCE, (row('1', (archive, other)),))
        products = [{'id': 1, 'name': '同名保险'}]
        catalog = ProductCatalog(FakeAdapter((entry,), {('sale', None): page}), {'id': 1}, products)
        full = await catalog.resolve()
        queried = await catalog.query('在售', 0, 20, '', {1})
        for receipt in (full, queried):
            self.assertEqual([item['downloadUrl'] for item in receipt['candidates']], [archive.url])

    async def test_empty_main_library_still_traverses_both_origins_and_children(self):
        sale = CatalogEntry('sale', '在售', SOURCE.url, first_cursor=0)
        stopped = CatalogEntry('stop', '停售', SOURCE.url, first_cursor=1)
        current = row('1')
        child = CatalogEntry('versions:1', '历史版本', SOURCE.url, first_cursor=1)
        history = row('1', catalog=child.key, version='historical', parent=current.ref)
        adapter = FakeAdapter((sale, stopped), {
            ('sale', 0): CatalogPage(SOURCE, (current,), (ChildCatalogRef(child, current.ref),),
                                     next_cursor=1, reported_pages=2, reported_total=2),
            ('sale', 1): CatalogPage(SOURCE, (row('2'),), reported_pages=2, reported_total=2),
            ('stop', 1): CatalogPage(SOURCE, reported_pages=0, reported_total=0),
            (child.key, 1): CatalogPage(SOURCE, (history,), reported_total=1),
        })
        reader = CatalogReader(adapter)
        result = await reader.walk()
        self.assertTrue(result.complete)
        self.assertEqual([item.ref for item in result.rows], [current.ref, row('2').ref, history.ref])
        self.assertEqual(len(adapter.calls), 4)
        self.assertEqual((await resolve_catalog(result, [], filing))['candidates'], [])
        await reader.walk()
        self.assertEqual(len(adapter.calls), 4)

    async def test_partial_catalog_preserves_rows_and_scopes_child_failure(self):
        sale = CatalogEntry('sale', '在售', SOURCE.url, first_cursor=0)
        child = CatalogEntry('child', '历史版本', SOURCE.url)
        current = row('1', (attachment('terms', '0', 'clause', 'https://example.com/A'),))
        adapter = FakeAdapter((sale,), {
            ('sale', 0): CatalogPage(SOURCE, (current,), (ChildCatalogRef(child, current.ref),),
                                     next_cursor=1, reported_pages=2),
            ('sale', 1): CatalogPage(SOURCE, (current,), next_cursor=1, reported_pages=3),
            ('child', None): CatalogPage(SOURCE, failures=(CatalogFailure('http_error', 'source unavailable'),)),
        })
        result = await CatalogReader(adapter).walk()
        self.assertFalse(result.complete)
        self.assertEqual(result.rows, (current,))
        self.assertEqual({(f.entry_key, f.code) for f in result.failures},
                         {('sale', 'repeated_page'), ('sale', 'pagination_mismatch'),
                          ('sale', 'cursor_not_advanced'), ('child', 'http_error')})
        receipt = await resolve_catalog(result, [product(1, 'A')], filing)
        self.assertEqual(receipt['candidates'][0]['matchEvidence']['reason'], 'incomplete_catalog')
        self.assertEqual(receipt['notFoundProductIds'], [])

    async def test_local_keyword_only_filters_visible_rows_and_bounded_walk_is_partial(self):
        sale = CatalogEntry('sale', '在售', SOURCE.url, first_cursor=1)
        adapter = FakeAdapter((sale,), {
            ('sale', 1): CatalogPage(SOURCE, (row('1'), row('2', name='其他')), next_cursor=2, reported_pages=2),
        })
        reader = CatalogReader(adapter)
        page = await reader.read_page(CatalogQuery(sale, 1, keyword='同名'))
        self.assertEqual(page.keyword_mode, 'local')
        self.assertEqual([item.ref.row_key for item in page.rows], ['1'])
        self.assertEqual(page.next_cursor, 2)
        self.assertFalse((await reader.walk(page_limit=1)).complete)
        self.assertEqual(adapter.calls, [(('sale', 1), '')])

    async def test_jump_and_same_key_changes_leave_evidence(self):
        sale = CatalogEntry('sale', '在售', SOURCE.url, first_cursor=1)
        adapter = FakeAdapter((sale,), {
            ('sale', 1): CatalogPage(SOURCE, (row('1'),), next_cursor=2),
            ('sale', 2): CatalogPage(SOURCE, (row('1', name='更名保险'),), next_cursor=4),
        })
        result = await CatalogReader(adapter).walk()
        self.assertFalse(result.complete)
        self.assertEqual([item.name for item in result.rows], ['同名保险', '更名保险'])
        self.assertEqual({f.code for f in result.failures}, {'row_identity_conflict', 'cursor_jump'})

    async def test_cross_status_names_write_scope_and_multiple_same_kind_references(self):
        sale = CatalogEntry('sale', '在售', SOURCE.url, sales_status='在售')
        stop = CatalogEntry('stop', '停售', SOURCE.url)
        cash = 'https://example.com/cash'
        current = row('1', (
            attachment('terms', '0', 'clause', 'https://example.com/A'),
            attachment('tables', '0', 'cash_value_table', cash),
            attachment('tables', '1', 'cash_value_table', cash),
            Attachment('prospectus', '0', 'prospectus', 'empty', ''),
            Attachment('rates', '0', 'rate_table', 'missing'),
            Attachment('other', '0', 'announcement', 'invalid', {'unexpected': 1}),
        ))
        other = row('1', (attachment('terms', '0', 'clause', 'https://example.com/B'),), catalog='stop')
        adapter = FakeAdapter((sale, stop), {
            ('sale', None): CatalogPage(SOURCE, (current,)),
            ('stop', None): CatalogPage(SOURCE, (other,)),
        })
        result = await CatalogReader(adapter).walk()
        receipt = await resolve_catalog(result, [product(1, 'A'), product(2, 'B')], filing, writable_ids={1})
        self.assertEqual(receipt['searchedProductIds'], [1])
        self.assertEqual(len(receipt['candidates']), 3)
        self.assertTrue(all(c['productIds'] == [1] for c in receipt['candidates']))
        cash_candidates = [c for c in receipt['candidates'] if c['type'] == 'cash_value_table']
        self.assertEqual({c['attachmentRef']['item_key'] for c in cash_candidates}, {'0', '1'})
        self.assertEqual({c['downloadUrl'] for c in cash_candidates}, {cash})
        self.assertEqual(receipt['candidates'][0]['expectedSha256'], 'A' * 64)
        self.assertEqual({f['type']: f['code'] for f in receipt['attachmentFailures']}, {'rate_table': 'missing_attachment'})
        self.assertEqual({m['status'] for m in receipt['materials']}, {'available', 'empty', 'missing', 'invalid'})

    async def test_attachment_free_detail_does_not_compete_with_parent_identity(self):
        sale = CatalogEntry('sale', '在售', SOURCE.url, sales_status='在售')
        detail = CatalogEntry('details', '附属分类', SOURCE.url)
        parent = row('1', (attachment('terms', '0', 'clause', 'https://example.com/A'),))
        child = row('1-detail', catalog=detail.key, version='unknown', parent=parent.ref)
        adapter = FakeAdapter((sale,), {
            ('sale', None): CatalogPage(SOURCE, (parent,), (ChildCatalogRef(detail, parent.ref),)),
            ('details', None): CatalogPage(SOURCE, (child,)),
        })
        catalog = await CatalogReader(adapter).walk()
        receipt = await resolve_catalog(catalog, [{'id': 1, 'name': parent.name}], filing)
        self.assertTrue(catalog.complete)
        self.assertIn(child, catalog.rows)
        candidate, = receipt['candidates']
        self.assertEqual(candidate['matchStatus'], 'matched')
        self.assertEqual(candidate['matchEvidence']['reason'], 'unique_name')

    async def test_navigation_row_keeps_source_and_excludes_itself_from_filing_comparison(self):
        root = CatalogEntry('sale', '在售', SOURCE.url, sales_status='在售')
        details = CatalogEntry('details', '材料详情', SOURCE.url)
        pointer = replace(row('link'), identity_role='navigation')
        detail = row('detail', (attachment('terms', '0', 'clause', 'https://example.com/A'),),
                     catalog=details.key, parent=pointer.ref)
        adapter = FakeAdapter((root,), {
            ('sale', None): CatalogPage(SOURCE, (pointer,), (ChildCatalogRef(details, pointer.ref),)),
            ('details', None): CatalogPage(SOURCE, (detail,)),
        })
        result = await resolve_catalog(await CatalogReader(adapter).walk(), [product(1, 'A')], filing)
        candidate, = result['candidates']
        self.assertEqual(candidate['matchEvidence']['reason'], 'exact_filing_match')
        self.assertEqual(result['rowOccurrences'][0]['rowRef']['row_key'], 'link')

    async def test_history_requires_verified_parent_and_consistent_filing(self):
        sale = CatalogEntry('sale', '在售', SOURCE.url, sales_status='在售')
        history = CatalogEntry('history', '历史版本', SOURCE.url)
        parent = row('1', (attachment('terms', '0', 'clause', 'https://example.com/A'),))
        versions = tuple(
            row(code, (attachment('terms', '0', 'clause', f'https://example.com/history/{code}'),),
                catalog=history.key, version='historical', parent=parent.ref)
            for code in ('A', 'B')
        )
        adapter = FakeAdapter((sale,), {
            ('sale', None): CatalogPage(SOURCE, (parent,), (ChildCatalogRef(history, parent.ref),)),
            ('history', None): CatalogPage(SOURCE, versions),
        })
        receipt = await resolve_catalog(await CatalogReader(adapter).walk(), [product(1, 'A')], filing)
        current, verified, conflict = receipt['candidates']
        self.assertEqual(current['salesStatus'], '在售')
        self.assertEqual((verified['matchStatus'], verified['versionStatus']), ('matched', 'historical'))
        self.assertEqual(len(verified['rowTermsChecks']), 2)
        self.assertEqual(conflict['matchEvidence']['reason'], 'historical_filing_unconfirmed')

    async def test_partial_page_overlap_and_invalid_rows_never_prove_full_coverage(self):
        sale = CatalogEntry('sale', '在售', SOURCE.url, first_cursor=1)
        adapter = FakeAdapter((sale,), {
            ('sale', 1): CatalogPage(SOURCE, (row('1'), row('2')), next_cursor=2, reported_total=5),
            ('sale', 2): CatalogPage(SOURCE, (row('2'), row('3')), reported_total=5, observed_count=3,
                                    failures=(CatalogFailure('invalid_row', 'missing name'),)),
        })
        result = await CatalogReader(adapter).walk()
        self.assertFalse(result.complete)
        self.assertEqual(result.coverage[0].observed_rows, 5)
        self.assertEqual([item.ref.row_key for item in result.rows], ['1', '2', '3'])
        self.assertEqual({f.code for f in result.failures}, {'invalid_row'})

    async def test_history_without_parent_keeps_same_name_ownership_pending(self):
        entry = CatalogEntry('sale', '停售', SOURCE.url, sales_status='停售')
        attachment_ = attachment('terms', '0', 'clause', 'https://example.com/A')
        history = row('historical', (attachment_,), version='historical', parent=RowRef('sale', 'absent', 'current'))
        adapter = FakeAdapter((entry,), {('sale', None): CatalogPage(SOURCE, (history,))})
        receipt = await resolve_catalog(await CatalogReader(adapter).walk(), [product(1, 'A')], filing)
        self.assertEqual(receipt['historicalUnconfirmed'][0]['matchEvidence']['reason'], 'historical_parent_unconfirmed')
        self.assertEqual(receipt['candidates'][0]['matchStatus'], 'ambiguous')
        self.assertEqual(receipt['notFoundProductIds'], [])


class EquivalentOverlapTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_entry_merges_overlap_but_retains_both_positions(self):
        from baoxian_api.product_catalog import ProductCatalog
        entry = CatalogEntry('sale', '在售', SOURCE.url, first_cursor=1, sales_status='在售')
        target = row('target', (attachment('terms', '0', 'clause', 'https://example.com/A'),))
        adapter = FakeAdapter((entry,), {
            ('sale', 1): CatalogPage(SOURCE, (target, row('other', name='其他')), next_cursor=2,
                                     reported_pages=2, reported_total=4),
            ('sale', 2): CatalogPage(SOURCE, (row('third', name='其他三'), target),
                                     reported_pages=2, reported_total=4),
        })
        adapter.read_filing = filing
        public = ProductCatalog(adapter, {'id': 1}, [product(1, 'A')])
        receipt = await public.resolve()
        self.assertTrue(receipt['coverageComplete'])
        self.assertEqual(receipt['pageFailures'], [])
        self.assertEqual(len(receipt['candidates']), 1)
        self.assertEqual(receipt['candidates'][0]['matchStatus'], 'matched')
        positions = receipt['rowOccurrences'][0]['positions']
        self.assertEqual([(p['cursor'], p['rowIndex']) for p in positions], [(1, 0), (2, 1)])

    async def test_overlap_does_not_hide_counts_conflicts_whole_pages_or_truncation(self):
        entry = CatalogEntry('sale', '在售', SOURCE.url, first_cursor=1)
        target = row('target', (attachment('terms', '0', 'clause', 'https://example.com/A'),))
        for kind in ('counts', 'conflict', 'whole_page', 'cursor', 'truncated', 'same_page'):
            with self.subTest(kind=kind):
                first = CatalogPage(SOURCE, (target, row('other', name='其他')), next_cursor=2,
                                    reported_total=4, reported_pages=2)
                second = CatalogPage(SOURCE, (target, row('third', name='其他三')),
                                     reported_total=4, reported_pages=2)
                if kind == 'counts': second = replace(second, observed_count=1)
                if kind == 'conflict': second = replace(second, rows=(replace(target, name='改变'), row('third')))
                if kind == 'whole_page': second = replace(second, rows=first.rows)
                if kind == 'cursor': second = replace(second, observed_cursor=1)
                if kind == 'truncated': second = replace(second, failures=(CatalogFailure('request_error', 'cut'),))
                if kind == 'same_page': second = replace(second, rows=(target, target))
                result = await CatalogReader(FakeAdapter((entry,), {('sale', 1): first, ('sale', 2): second})).walk()
                self.assertFalse(result.complete)
                receipt = await resolve_catalog(result, [product(1, 'A'), {'id': 2, 'name': '缺失'}], filing)
                self.assertEqual(receipt['notFoundProductIds'], [])
                self.assertTrue(all(c['matchStatus'] == 'ambiguous' for c in receipt['candidates']))

    async def test_page_reassembled_from_earlier_rows_cannot_prove_coverage(self):
        entry = CatalogEntry('sale', '在售', SOURCE.url, first_cursor=1)
        first, second, third = (row(key) for key in ('first', 'second', 'third'))
        adapter = FakeAdapter((entry,), {
            ('sale', 1): CatalogPage(SOURCE, (first, second), next_cursor=2, reported_pages=3),
            ('sale', 2): CatalogPage(SOURCE, (third,), next_cursor=3, reported_pages=3),
            ('sale', 3): CatalogPage(SOURCE, (first, third), reported_pages=3),
        })
        result = await CatalogReader(adapter).walk()
        self.assertFalse(result.complete)
        self.assertEqual([failure.code for failure in result.failures], ['repeated_row'])
