from hashlib import sha256
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from baoxian_api.dividend.aia import AiaDividendReader, CATALOG_URL, DISCLOSURE_URL, RATES_URL


PRODUCT = '友邦样例A款年金保险（分红型）'
SERIES = '友邦样例系列产品'


def body(value):
    return json.dumps(value, ensure_ascii=False).encode('utf-8')


def block(years, **fields):
    return {'productName': PRODUCT, 'displayType': '1', 'distribution': '现金红利',
            'bonusSource': '利差', 'specialRemarks': [], 'yearAccountList': years, **fields}


class AiaDividendTests(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_returns_query_options_with_source_evidence(self):
        original = body({'success': 'true', 'error_message': '', 'productList': [
            {'productName': PRODUCT}, {'productName': SERIES},
        ]})
        fetch = AsyncMock(return_value=original)

        result, failure = await AiaDividendReader(fetch=fetch).read_catalog()

        fetch.assert_awaited_once_with(CATALOG_URL, {})
        self.assertIsNone(failure)
        self.assertEqual(result['source']['url'], CATALOG_URL)
        self.assertEqual(result['source']['page_url'], DISCLOSURE_URL)
        self.assertEqual(result['source']['sha256'], sha256(original).hexdigest())
        self.assertEqual(result['source']['bytes'], len(original))
        self.assertEqual(result['options'], [
            {'product_name': name, 'scope': 'query_option', 'locator': f'/productList/{index}/productName'}
            for index, name in enumerate((PRODUCT, SERIES))
        ])

    async def test_yearly_cumulative_and_series_evidence(self):
        second_member = '友邦样例B款年金保险（分红型）'
        remark = f'“样例”系列产品包括{PRODUCT}，{second_member}。'
        note = '本表的适用范围见官网说明。'
        original = body([
            block([{'accountYear': '2025', 'bonusRate': ' 0.00％ '}, {'accountYear': '2024'},
                   {'accountYear': '2023', 'bonusRate': ''}, {'accountYear': '1111', 'bonusRate': '128%'}],
                  productName=SERIES, specialRemarks=[remark, note]),
            block([{'accountYear': 2025, 'bonusRate': '76%'}], productName=SERIES,
                  displayType=1, distribution='增额红利', bonusSource='全差'),
        ])
        fetch = AsyncMock(return_value=original)

        result, failure = await AiaDividendReader(fetch=fetch).read_rates(SERIES)

        fetch.assert_awaited_once_with(RATES_URL, {'productName': SERIES})
        self.assertIsNone(failure)
        zero, missing, blank, cumulative, increased = result['rows']
        self.assertEqual(result['source']['sha256'], sha256(original).hexdigest())
        self.assertEqual(zero['layout'], 'yearly')
        self.assertEqual(zero['scope'], 'product_disclosure')
        self.assertEqual(zero['product_name'], SERIES)
        self.assertEqual(zero['notes'], [remark, note])
        self.assertEqual(zero['series_members'], [
            {'product_name': name, 'locator': '/0/specialRemarks/0', 'raw': remark}
            for name in (PRODUCT, second_member)
        ])
        self.assertEqual(zero['bonus_source'], '利差')
        self.assertEqual(zero['distribution'], '现金红利')
        self.assertEqual(zero['display_type_raw'], '1')
        self.assertEqual(zero['account_year_raw'], '2025')
        self.assertEqual(zero['locator'], '/0/yearAccountList/0/bonusRate')
        self.assertEqual(zero['rates']['cash'], {'status': 'published', 'percent': '0.00', 'raw': ' 0.00％ '})
        self.assertEqual(zero['report_year'], 2025)
        self.assertIsNone(zero['policy_effective_year'])
        self.assertEqual(missing['rates']['cash'], {'status': 'not_disclosed', 'percent': None, 'raw': None})
        self.assertEqual(blank['rates']['cash'], {'status': 'not_disclosed', 'percent': None, 'raw': ''})
        self.assertFalse(missing['source_field_present'])
        self.assertTrue(blank['source_field_present'])
        self.assertEqual(cumulative['period_kind'], 'five_year_cumulative')
        self.assertEqual(cumulative['period_years'], 5)
        self.assertEqual(cumulative['account_year_raw'], '1111')
        self.assertIsNone(cumulative['report_year'])
        self.assertIsNone(cumulative['policy_effective_year'])
        self.assertEqual(cumulative['rates']['cash']['percent'], '128')
        self.assertEqual(increased['bonus_source'], '全差')
        self.assertEqual(increased['rates']['increased']['percent'], '76')
        self.assertEqual(increased['denominator']['status'], 'definition_only')
        self.assertEqual(len({row['group_id'] for row in result['rows']}), len(result['rows']))

    async def test_matrix_retains_both_axes_and_missing_cells(self):
        fetch = AsyncMock(return_value=body([block([
            {'accountYear': '2026', 'bonusRate2025': '不适用', 'bonusRate2026': '114%'},
            {'accountYear': '2025', 'bonusRate2025': '143%'},
            {'accountYear': '2024', 'bonusRate2026': None},
        ], displayType='2')]))

        result, failure = await AiaDividendReader(fetch=fetch).read_rates(PRODUCT)

        self.assertIsNone(failure)
        cells = {(row['policy_effective_year'], row['report_year']): row for row in result['rows']}
        self.assertEqual(len(cells), 6)
        self.assertEqual(cells[2026, 2025]['rates']['cash'],
                         {'status': 'not_applicable', 'percent': None, 'raw': '不适用'})
        self.assertEqual(cells[2025, 2025]['rates']['cash']['percent'], '143')
        self.assertEqual(cells[2025, 2026]['rates']['cash']['status'], 'not_disclosed')
        self.assertFalse(cells[2025, 2026]['source_field_present'])
        self.assertTrue(cells[2024, 2026]['source_field_present'])
        self.assertEqual(cells[2024, 2026]['locator'], '/0/yearAccountList/2/bonusRate2026')
        self.assertEqual(cells[2024, 2026]['layout'], 'matrix')

    async def test_empty_official_list_is_distinct_from_unavailable(self):
        reader = AiaDividendReader(fetch=AsyncMock(return_value=b'[]'))
        result, failure = await reader.read_rates(PRODUCT)
        self.assertIsNone(failure)
        self.assertEqual(result['rows'], [])

    async def test_unexpected_responses_have_no_disclosure_result(self):
        for original, reason in (
            (b'<html>error</html>', 'invalid_aia_json'),
            (body({'success': 'false'}), 'unexpected_aia_rates_shape'),
            (body([block([], displayType='3')]), 'unknown_aia_display_type'),
            (body([block([], productName='其他产品')]), 'aia_product_name_mismatch'),
            (body([block([{'accountYear': '202X'}])]), 'invalid_aia_account_year'),
            (body([block([{'accountYear': '2025', 'bonusRate': []}])]), 'invalid_aia_rate'),
            (body([block([{'accountYear': '2025'}], displayType='2')]), 'missing_aia_matrix_columns'),
        ):
            with self.subTest(reason=reason):
                result, failure = await AiaDividendReader(fetch=AsyncMock(return_value=original)).read_rates(PRODUCT)
                self.assertIsNone(result)
                self.assertEqual(failure['status'], 'live_unavailable')
                self.assertEqual(failure['reason'], reason)
                self.assertEqual(failure['sha256'], sha256(original).hexdigest())

    async def test_transport_failure_has_endpoint_and_request(self):
        request = httpx.Request('POST', RATES_URL)
        response = httpx.Response(503, request=request)
        fetch = AsyncMock(side_effect=httpx.HTTPStatusError('unavailable', request=request, response=response))

        result, failure = await AiaDividendReader(fetch=fetch).read_rates(PRODUCT)

        self.assertIsNone(result)
        self.assertEqual(failure['reason'], 'http_503')
        self.assertEqual(failure['url'], RATES_URL)
        self.assertEqual(failure['request'], {'productName': PRODUCT})

    async def test_default_transport_posts_json_and_checks_response_type(self):
        requests = []

        def respond(request):
            requests.append(request)
            if request.url == CATALOG_URL:
                return httpx.Response(200, json={'success': 'true', 'productList': []})
            return httpx.Response(200, text='<html>error</html>')

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch('baoxian_api.dividend.aia.httpx.AsyncClient', return_value=client):
            result, failure = await AiaDividendReader().read_catalog()
        self.assertEqual(result['options'], [])
        self.assertIsNone(failure)

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch('baoxian_api.dividend.aia.httpx.AsyncClient', return_value=client):
            result, failure = await AiaDividendReader().read_rates(PRODUCT)
        self.assertIsNone(result)
        self.assertEqual(failure['reason'], 'unexpected_aia_content_type')
        self.assertEqual([(request.method, str(request.url), json.loads(request.content)) for request in requests],
                         [('POST', CATALOG_URL, {}), ('POST', RATES_URL, {'productName': PRODUCT})])
