import unittest
from dataclasses import replace

from baoxian_api.dividend.product_matching import match_dividend_product
from baoxian_api.official_catalog import (
    Attachment, CatalogEntry, CatalogPage, CatalogReader, CatalogRow, CatalogSource, RowRef,
)


COMPANY = 71
SOURCE = 'https://example.test/dividends'
CATALOG = CatalogSource('https://example.test/catalog')
NAME = '甲安终身寿险（分红型）'
FILING_A = '甲安人寿[2024]终身寿险1号'
FILING_B = '甲安人寿[2025]终身寿险2号'


def product(product_id, name=NAME, *, company=COMPANY, filing=None, sales='active'):
    return {'id': product_id, 'companyId': company, 'name': name, 'salesStatus': sales,
            'filingEvidence': [{'termsno': f'index-{product_id}', 'filing': {
                'normalized': filing, 'status': 'verified' if filing else 'missing',
            }}]}


def row(key, name=NAME, *, sales='在售'):
    url = f'https://example.test/terms/{key}.pdf'
    clause = Attachment('terms', '0', 'clause', 'available', url=url)
    return CatalogRow(RowRef(sales, key, 'current'), name, CATALOG, (clause,),
                      version_status='current', sales_status=sales)


def terms(catalog_row, filing, *, clause=None):
    return {catalog_row.attachments[0].url: {'status': 'homepage_only', 'normalized': filing,
            'homepage': {'sha256': 'a' * 64, 'page': 1}, 'clauseNumber': clause}}


class FixtureCatalog:
    def __init__(self, rows):
        self.rows = rows

    def list_catalogs(self):
        return tuple(CatalogEntry(sales, sales, CATALOG.url, sales_status=sales) for sales in ('在售', '停售'))

    async def read_page(self, query):
        rows = tuple(row for row in self.rows if row.ref.catalog_key == query.entry.key)
        return CatalogPage(CATALOG, rows, reported_total=len(rows))


class DividendProductMatchingTests(unittest.IsolatedAsyncioTestCase):
    async def match(self, products, rows=(), *, company=COMPANY, terms_evidence=None, complete=True, **disclosure):
        reader = CatalogReader(FixtureCatalog(rows))
        catalog = await reader.walk(entry_keys=None if complete else {'在售'})
        return match_dividend_product(
            {'companyId': company, 'productName': NAME, 'sourceUrl': SOURCE, **disclosure}, products,
            company_id=COMPANY, catalog=catalog, terms_evidence=terms_evidence,
        )

    async def test_unique_exact_name_reports_catalog_and_disclosure_references(self):
        official = row('A')
        result = await self.match([product(1)], [official], productName=' 甲安终身寿险(分红型) ')
        self.assertEqual((result['status'], result['productIds']), ('matched', [1]))
        self.assertEqual(result['reason'], 'unique_name')
        self.assertEqual(result['sourceUrl'], SOURCE)
        self.assertEqual(result['members'][0]['catalogRows'][0]['rowKey'], official.ref.identity_key())
        self.assertEqual(result['members'][0]['candidates'][0]['productId'], 1)

    async def test_same_name_versions_remain_pending_even_with_catalog_filing_evidence(self):
        a, b = row('A'), row('B')
        result = await self.match([product(1, filing=FILING_A), product(2, filing=FILING_B)], [a, b],
                            terms_evidence=terms(a, FILING_A) | terms(b, FILING_B))
        self.assertEqual((result['status'], result['productIds']), ('ambiguous', []))
        self.assertEqual([c['productId'] for c in result['members'][0]['candidates']], [1, 2])
        self.assertEqual(result['members'][0]['reason'], 'multiple_catalog_versions')

    async def test_single_official_version_does_not_resolve_a_historical_same_name_collision(self):
        official = row('B')
        result = await self.match([product(1, filing=FILING_A, sales='stopped'), product(2, filing=FILING_B)],
                                  [official], terms_evidence=terms(official, FILING_B))
        self.assertEqual((result['status'], result['productIds'], result['reason']),
                         ('ambiguous', [], 'multiple_local_versions'))

    async def test_explicit_filing_resolves_same_name_without_guessing_by_sales_status(self):
        a, b = row('A', sales='停售'), row('B')
        result = await self.match([product(1, filing=FILING_A, sales='stopped'), product(2, filing=FILING_B)], [a, b],
                            filingNumber=FILING_A.replace('[', '〔').replace(']', '〕'),
                            terms_evidence=terms(a, FILING_A) | terms(b, FILING_B))
        self.assertEqual((result['status'], result['productIds'], result['reason']),
                         ('matched', [1], 'exact_filing_match'))
        self.assertEqual(result['members'][0]['candidates'][0]['filingEvidence'][0]['termsno'], 'index-1')

    async def test_clause_evidence_resolves_a_sales_name_to_the_index_version(self):
        official = row('A', '甲安销售名')
        result = await self.match([product(1, filing=FILING_A), product(2, filing=FILING_B)], [official],
                            productName=official.name, clauseNumber='L-A01',
                            terms_evidence=terms(official, FILING_A, clause='L-A01'))
        self.assertEqual((result['productIds'], result['reason']), ([1], 'exact_clause_match'))
        self.assertEqual(result['members'][0]['catalogRows'][0]['terms'][0]['filing']['homepage']['page'], 1)

    async def test_series_associates_two_explicit_remark_members_as_one_disclosure(self):
        a, b = '甲安金福十年保险（分红型）', '甲安金福二十年保险（分红型）'
        remark = f'包含：{a}、{b}。'
        result = await self.match([product(1, a), product(2, b), product(3, '甲安金福三十年保险（分红型）')],
                            [row('A', a), row('B', b)], productName='甲安金福系列', seriesRemark=remark)
        self.assertEqual((result['scope'], result['status'], result['productIds']), ('series', 'matched', [1, 2]))
        self.assertEqual(result['seriesRemark'], remark)
        self.assertEqual([m['name'] for m in result['members']], [a, b])

    async def test_series_retains_the_unmatched_member_and_confirmed_link(self):
        a, b = '甲安金福十年保险', '甲安金福二十年保险'
        result = await self.match([product(1, a)], [row('A', a)], productName='甲安金福系列',
                            seriesRemark=f'{a}；{b}')
        self.assertEqual((result['status'], result['productIds']), ('partial', [1]))
        self.assertEqual((result['members'][1]['name'], result['members'][1]['reason']),
                         (b, 'no_local_match'))

    async def test_stopped_catalog_product_is_eligible(self):
        result = await self.match([product(1, sales='stopped')], [row('A', sales='停售')])
        self.assertEqual(result['productIds'], [1])
        self.assertEqual(result['members'][0]['catalogRows'][0]['salesStatus'], '停售')

    async def test_catalog_name_without_local_product_is_unmatched(self):
        result = await self.match([product(1, '另一产品')], [row('A')])
        self.assertEqual((result['status'], result['productIds'], result['reason']),
                         ('unmatched', [], 'no_local_match'))
        self.assertEqual(result['members'][0]['catalogRows'][0]['name'], NAME)

    async def test_cross_company_disclosure_and_products_are_rejected(self):
        result = await self.match([product(1)], [row('A')], company=72)
        self.assertEqual((result['status'], result['productIds'], result['reason']),
                         ('rejected', [], 'company_mismatch'))
        result = await self.match([product(2, company=72), product(3, company=None)], [row('A')])
        self.assertEqual((result['status'], result['productIds'], result['reason']),
                         ('unmatched', [], 'no_local_match'))
        self.assertEqual(result['members'][0]['candidates'], [])

    async def test_incomplete_catalog_does_not_prove_a_unique_name(self):
        result = await self.match([product(1)], [row('A')], complete=False)
        self.assertEqual((result['status'], result['productIds'], result['reason']),
                         ('ambiguous', [], 'incomplete_catalog'))

    async def test_explicit_filing_conflict_does_not_fall_back_to_a_name(self):
        result = await self.match([product(1, filing=FILING_A)], [row('A')], filingNumber=FILING_B)
        self.assertEqual((result['status'], result['productIds'], result['reason']),
                         ('ambiguous', [], 'filing_unconfirmed'))
        self.assertEqual(result['members'][0]['candidates'][0]['productId'], 1)

    async def test_conflicting_catalog_terms_prevent_name_only_association(self):
        a, b = row('A'), row('B')
        official = replace(a, attachments=(a.attachments[0], replace(b.attachments[0], item_key='1')))
        result = await self.match([product(1)], [official], terms_evidence=terms(a, FILING_A) | terms(b, FILING_B))
        self.assertEqual((result['status'], result['productIds'], result['reason']),
                         ('ambiguous', [], 'catalog_terms_conflict'))

    async def test_negated_series_remark_does_not_link_list_items(self):
        a, b = '甲安金福十年保险', '甲安金福二十年保险'
        result = await self.match([product(1, a), product(2, b)], [row('A', a), row('B', b)],
                                  productName='甲安金福系列', seriesRemark=f'本系列不包括：{a}、{b}')
        self.assertEqual((result['status'], result['productIds'], result['reason']),
                         ('ambiguous', [], 'series_members_missing'))


if __name__ == '__main__':
    unittest.main()
