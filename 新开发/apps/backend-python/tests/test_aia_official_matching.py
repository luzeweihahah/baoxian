import json
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock

from baoxian_api.aia_adapter import AiaAdapter
from baoxian_api.aia_identity import expand_catalog_products
from baoxian_api.official_catalog import CatalogReader
from baoxian_api.official_identity import resolve_catalog
from baoxian_api.products import list_company_catalog_products


def product(product_id, code, status='on_sale'):
    filing = {'status': 'verified', 'normalized': code} if code else {'status': 'missing'}
    return {'id': product_id, 'name': '友邦测试保险', 'salesStatus': status,
            'filingEvidence': [{'termsno': f'T{product_id}', 'filing': filing}]}


def row(terms):
    return {'productName': '友邦测试保险', 'productItem': f'terms/{terms}',
            'ratesTable': f'rates/{terms}'}


class OfficialMatchingTests(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_rejects_explicit_effective_and_latest_company_conflicts(self):
        company = {'name': '友邦人寿保险有限公司'}
        code = '友邦人寿[2026]寿险字001号'
        effective = {'raw': company['name']}
        explicit = {'status': 'conflict', 'raw': None, 'candidates': [
            {'raw': company['name'], 'field': 'name'}, {'raw': '其他保险有限公司', 'field': 'fullName'},
        ]}
        observed = {'raw': None, 'evidence': [
            {'raw': company['name'], 'field': 'name'}, {'raw': '其他保险有限公司', 'field': 'fullName'},
        ]}
        for detail in ({'company': explicit},
                       {'company': {**explicit, 'raw': company['name'], 'confirmed': effective},
                        'latestAttempt': {'company': {'status': 'missing'}}},
                       {'latestAttempt': {'company': observed}},
                       {'company': effective, 'latestAttempt': {'company': observed}}):
            with self.subTest(detail=detail):
                cursor = Mock(fetchall=Mock(return_value=[{
                    'id': 1, 'name': '友邦测试保险', 'salesStatus': 'on_sale', 'company_name': company['name'],
                    'index_record_id': 2, 'association_record_id': 'T1', 'source_url': 'https://example.test/T1',
                    'filing_number': code, 'detail_evidence': json.dumps({
                        'filing': {'status': 'verified', 'normalized': code}, **detail,
                    }),
                }]))
                connection = Mock()
                connection.cursor.return_value = MagicMock()
                connection.cursor.return_value.__enter__.return_value = cursor
                database = MagicMock()
                database._connect.return_value.__enter__.return_value = connection
                products = list_company_catalog_products(database, 1)
                evidence = AsyncMock(return_value=self.filing(code))
                result = await AiaAdapter(self.gateway([row('one')], [])).discover_documents(
                    company, products, read_filing=evidence)
                for candidate in result['candidates']:
                    self.assertEqual(candidate['matchStatus'], 'ambiguous')
                    self.assertEqual(candidate['matchEvidence']['reason'], 'association_company_conflict')
                evidence.assert_not_awaited()

    async def test_directory_expansion_uses_current_owners_and_does_not_reuse_frozen_identity(self):
        given = [product(1, 'OLD'), product(2, 'REASSIGNED')]
        live = [{'id': 1, 'name': '当期名称', 'salesStatus': 'off_sale'},
                {'id': 3, 'name': '当期名称', 'salesStatus': 'on_sale'}]
        self.assertEqual(await expand_catalog_products(given, lambda: live), live)

    async def test_nonempty_unreadable_attachments_keep_row_and_type_evidence(self):
        broken = {**row('one'), 'ratesTable': {'id': 'unknown'}, 'cashValueTable': 'javascript:bad',
                  'productInstruction': ''}
        result = await AiaAdapter(self.gateway([broken], [])).discover_documents({}, [product(1, None)])
        self.assertEqual([c['type'] for c in result['candidates']], ['clause'])
        self.assertEqual(result['pageFailures'], [])
        self.assertEqual(
            [(item['type'], item['sourceRef']['field'], item['raw'], item['productIds'])
             for item in result['attachmentFailures']],
            [('rate_table', 'ratesTable', {'id': 'unknown'}, [1]),
             ('cash_value_table', 'cashValueTable', 'javascript:bad', [1])],
        )

    async def test_cross_directory_unique_code_assigns_all_attachments_to_the_exact_product(self):
        code_on = '友邦人寿[2026]寿险字001号'
        code_off = '友邦人寿[2026]寿险字002号'
        gateway = self.gateway([row('one')], [row('two')])
        adapter = AiaAdapter(gateway)
        evidence = AsyncMock(side_effect=[self.filing(code_off), self.filing(code_on)])
        result = await adapter.discover_documents({}, [product(1, code_on), product(2, code_off, 'stopped')],
                                                  read_filing=evidence)
        self.assertEqual([(c['productIds'], c['matchStatus']) for c in result['candidates']],
                         [([2], 'matched'), ([2], 'matched'), ([1], 'matched'), ([1], 'matched')])
        self.assertEqual(result['candidates'][0]['matchEvidence']['reason'], 'exact_filing_match')
        self.assertEqual(result['candidates'][0]['expectedSha256'], 'a' * 64)
        self.assertEqual(evidence.await_count, 2)

    async def test_common_catalog_replays_cross_directory_identity_and_writable_scope(self):
        code_on = '友邦人寿[2026]寿险字001号'
        code_off = '友邦人寿[2026]寿险字002号'
        products = [product(1, code_on), product(2, code_off, 'stopped')]
        rows = ([row('one')], [row('two')])
        filing = AsyncMock(side_effect=[self.filing(code_off), self.filing(code_on)])
        legacy = await AiaAdapter(self.gateway(*rows)).discover_documents({}, products, read_filing=filing)
        filing.reset_mock(side_effect=True)
        filing.side_effect = [self.filing(code_off), self.filing(code_on)]
        catalog = await CatalogReader(AiaAdapter(self.gateway(*rows))).walk()
        self.assertTrue(catalog.complete)
        self.assertEqual([entry.observed_rows for entry in catalog.coverage], [1, 1])
        self.assertEqual([entry.reported_pages for entry in catalog.coverage], [1, 1])
        self.assertTrue(all(entry.terminal for entry in catalog.coverage))
        self.assertEqual(len({item.ref for item in catalog.rows}), 2)
        filing.assert_not_awaited()
        result = await resolve_catalog(catalog, products, filing, writable_ids={1})

        def candidate_evidence(candidate):
            return (candidate['type'], candidate['productIds'], candidate['matchStatus'],
                    candidate['downloadUrl'], candidate['matchEvidence']['reason'],
                    candidate['versionStatus'], candidate['versionEvidence'])

        candidates = result['candidates']
        self.assertEqual([candidate_evidence(item) for item in candidates],
                         [candidate_evidence(item) for item in legacy['candidates'] if item['productIds'] == [1]])
        self.assertEqual(len(candidates), 2)
        self.assertTrue(all(item['attachmentRef']['row']['catalog_key'] == '停售' for item in candidates))
        self.assertEqual(candidates[0]['expectedSha256'], 'a' * 64)
        self.assertEqual(filing.await_count, 2)

    async def test_duplicate_filing_rows_or_unread_candidate_cannot_assign(self):
        code = '友邦人寿[2026]寿险字001号'
        for other in (self.filing(code), self.filing(None)):
            with self.subTest(other=other):
                adapter = AiaAdapter(self.gateway([row('one')], [row('two')]))
                result = await adapter.discover_documents({}, [product(1, code)],
                                                          read_filing=AsyncMock(side_effect=[self.filing(code), other]))
                self.assertTrue(result['candidates'])
                self.assertTrue(all(c['matchStatus'] == 'ambiguous' for c in result['candidates']))

    async def test_unique_name_rejects_known_conflict_and_incomplete_catalog(self):
        code = '友邦人寿[2026]寿险字001号'
        for rows, reason in (([], 'filing_conflict'), (TimeoutError('catalog'), 'incomplete_catalog')):
            with self.subTest(reason=reason):
                adapter = AiaAdapter(self.gateway([row('one')], rows))
                evidence = AsyncMock(return_value=self.filing('友邦人寿[2026]寿险字009号'))
                result = await adapter.discover_documents({}, [product(1, code)], read_filing=evidence)
                self.assertTrue(result['candidates'])
                self.assertTrue(all(c['matchStatus'] == 'ambiguous' for c in result['candidates']))
                self.assertEqual(result['candidates'][0]['matchEvidence']['reason'], reason)
                self.assertEqual(evidence.await_count, int(not isinstance(rows, Exception)))

    async def test_unambiguous_name_with_no_association_code_needs_no_terms_probe(self):
        evidence = AsyncMock()
        result = await AiaAdapter(self.gateway([row('one')], [])).discover_documents(
            {}, [product(1, None)], read_filing=evidence)
        self.assertEqual([c['productIds'] for c in result['candidates']], [[1], [1]])
        self.assertEqual(result['candidates'][0]['matchEvidence']['reason'], 'unique_name')
        evidence.assert_not_awaited()

    @staticmethod
    def filing(code):
        return {'status': 'homepage_only' if code else 'missing', 'normalized': code,
                'homepage': {'sha256': 'a' * 64, 'page': 1, 'source_url': 'https://www.aia.com.cn/terms.pdf'}}

    @staticmethod
    def gateway(on, off):
        async def fetch(url, request):
            query = json.loads(request['body'])
            rows = on if query['status'] == '在售' else off
            if isinstance(rows, Exception):
                raise rows
            return {'url': url, 'html': json.dumps({'success': True, 'product_publish': {
                'records': rows, 'totalPage': int(bool(rows)),
            }})}
        return Mock(fetch_page=AsyncMock(side_effect=fetch))
