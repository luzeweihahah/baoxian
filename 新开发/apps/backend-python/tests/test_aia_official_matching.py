import json
import unittest
from unittest.mock import AsyncMock, Mock

from baoxian_api.aia_adapter import AiaAdapter


def product(product_id, code, status='on_sale'):
    filing = {'status': 'verified', 'normalized': code} if code else {'status': 'missing'}
    return {'id': product_id, 'name': '友邦测试保险', 'salesStatus': status,
            'filingEvidence': [{'termsno': f'T{product_id}', 'filing': filing}]}


def row(terms):
    return {'productName': '友邦测试保险', 'productItem': f'terms/{terms}',
            'ratesTable': f'rates/{terms}'}


class OfficialMatchingTests(unittest.IsolatedAsyncioTestCase):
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
