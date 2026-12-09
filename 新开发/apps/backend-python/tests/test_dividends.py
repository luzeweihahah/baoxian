from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import httpx

from baoxian_api.app import create_app
from baoxian_api.dividend.brochure import read_amount
from baoxian_api.dividend.notices import AXA, NOTICES, NoticeReader, parse_notice, parse_qualifier
from baoxian_api.dividend.preview import DividendRequest, anniversary_for


NAME = '工银安盛人寿盛长红养老年金保险（分红型）'
FILING = '工银安盛人寿〔2026〕养老年金保险 028 号'
GROUP = 'axa-2026:202664'
BROCHURE_HASH = 'b' * 64
HTML = f'''
<p>现将我公司2026年度红利实现率进行披露，该实现率适用于保单周年日在
 2026 年 7 月 1 日至 2027 年 6 月 30 日之间分红保单。</p>
<div class="product-content" id="202657">
 <div class="product-detail-title">{NAME}【投保单签署日2026年6月30日（不含）前】</div>
 <table><tr><th>现金红利实现率</th><th>增额红利实现率</th><th>终了红利实现率</th></tr>
 <tr><td>106%</td><td>不适用</td><td></td></tr></table>
</div>
<div class="product-content" id="202664">
 <div class="product-detail-title">{NAME}【投保单签署日2026年6月30日（含）后】</div>
 <table><tr><th>终了红利实现率</th><th>现金红利实现率</th><th>增额红利实现率</th></tr>
 <tr><td>0%</td><td>118%</td><td>不适用</td></tr></table>
</div>
'''.encode()


class NoticeTests(unittest.TestCase):
    def test_cells_remain_independent(self):
        before, after = parse_notice(NOTICES['axa-2026'], HTML)
        self.assertEqual(before['rates']['terminal']['status'], 'not_disclosed')
        self.assertEqual(after['rates']['terminal']['percent'], '0')
        self.assertEqual(after['rates']['increased']['status'], 'not_applicable')
        self.assertEqual(after['rates']['cash']['percent'], '118')
        self.assertEqual(after['denominator']['status'], 'not_stated')
        self.assertEqual(before['batch']['operator'], 'lt')
        self.assertEqual(after['batch']['operator'], 'ge')
        self.assertEqual(after['anniversary_period']['through'], '2027-06-30')

    def test_group_qualifiers_and_decimal_cells(self):
        self.assertEqual(parse_qualifier('样例【2021年1月1日（不含）前生效】')[2],
                         {'basis': 'effective_on', 'date': '2021-01-01', 'operator': 'lt'})
        self.assertEqual(parse_qualifier('样例【账户：甲】')[3], '甲')
        self.assertIsNone(read_amount('')['value'])
        self.assertEqual(read_amount('0')['value'], '0')
        self.assertEqual(read_amount('1,021.88')['value'], '1021.88')

    def test_multiple_years_with_shared_product_row(self):
        html = '''<div class="presentationList"><table><thead>
          <tr><th>产品名称</th><th>分红年度</th><th>增额红利实现率</th><th>终了红利实现率</th></tr>
          </thead><tbody><tr><td rowspan="3">样例</td><td>2025</td><td>105%</td><td>127%</td></tr>
          <tr><td>2024</td><td>105%</td><td>55%</td></tr></tbody></table></div>
          <div class="note"><p>实际派发的红利保额与红利利益演示的红利保额之比。</p></div>'''
        current, previous = parse_notice(NOTICES['nci'], html.encode())
        self.assertEqual([current['product_name'], previous['product_name']], ['样例', '样例'])
        self.assertEqual([current['report_year'], previous['report_year']], [2025, 2024])
        self.assertEqual([current['rates']['terminal']['percent'], previous['rates']['terminal']['percent']],
                         ['127', '55'])
        self.assertEqual(current['denominator']['status'], 'definition_only')
        self.assertIsNone(current['anniversary_period'])


class DividendHttpTests(unittest.TestCase):
    def setUp(self):
        self.product = {'id': 10, 'name': NAME, 'filingNumber': FILING, 'companyName': AXA, 'sources': [
            {'type': 'clause', 'linkStatus': 'current',
             'downloadUrl': 'https://www.icbc-axa.com/attachmentDir/file/202606/29172647m0xp.pdf'},
        ]}
        self.headers = {'Authorization': 'Bearer example-token'}
        self.endpoint = '/api/products/10/dividends/preview'
        self.body = {'notice_keys': ['axa-2026', 'axa-2026'], 'policy_year': 1, 'case_id': 'test-case',
                     'kind': 'cash', 'group_id': GROUP, 'signed_on': '2026-06-30',
                     'effective_on': '2026-06-30', 'anniversary': '2027-06-30'}
        self.observation = {'tier': 'dividend', 'dividend_kind': 'cash', 'unit': 'currency_amount',
                            'quantity': 'cash_current', 'status': 'printed', 'value': '101.25',
                            'source': {'page': 5}}
        self.illustration = {'status': 'available', 'case_id': 'test-case', 'method': 'take_cash',
                             'conditions': {'currency': 'CNY'}, 'source': {'sha256': BROCHURE_HASH},
                             'observations': [self.observation, {**self.observation, 'dividend_kind': None,
                                                                 'quantity': 'cash_balance'}]}
        client = create_app(internal_api_token='example-token', product_service=self, document_service=object(),
                            dividend_notices=NoticeReader(fetch=AsyncMock(return_value=HTML)))
        self.client = TestClient(client)

    def get(self, product_id):
        return self.product

    def preview(self, **changes):
        with patch('baoxian_api.dividend.routes.get_illustration', new=AsyncMock(return_value=self.illustration)):
            response = self.client.post(self.endpoint, headers=self.headers, json={**self.body, **changes})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def denominator(self):
        return {
            'amount': '101.25', 'currency': 'CNY', 'unit': 'currency_amount', 'kind': 'cash',
            'method': 'take_cash', 'group_id': GROUP, 'notice_sha256': sha256(HTML).hexdigest(),
            'brochure_sha256': BROCHURE_HASH, 'case_id': 'test-case', 'policy_year': 1,
            'anniversary': '2027-06-30', 'basis': 'same_sale_illustration',
            'decimals': 2, 'rounding': 'half_up', 'posting': 'at_policy_anniversary',
            'source_url': 'https://example.test/confirmed-case',
            'value_evidence': 'Test fixture day-one sales illustration at full precision.',
            'applicability_evidence': 'Test fixture verifies this group factor for this scenario.',
            'precision_timing_evidence': 'Test fixture records cent rounding at the anniversary.',
        }

    def test_reference_only_without_denominator(self):
        result = self.preview()
        self.assertEqual(len(result['disclosure_reads']), 1)
        self.assertEqual(len(result['historical_disclosures']), 2)
        self.assertEqual(result['historical_scenario']['issues'], ['same_sale_denominator_unverified'])
        self.assertEqual(result['illustration']['observations'][0]['value'], '101.25')
        self.assertIn('notice_filing_mismatch', result['historical_disclosures'][0]['issues'])
        self.assertEqual(result['historical_disclosures'][1]['issues'], [])
        self.assertFalse(self.client.get('/api/dividends/disclosures').is_success)

    def test_verified_single_period_exact_decimal(self):
        result = self.preview(denominator=self.denominator())['historical_scenario']
        self.assertEqual(result['status'], 'estimated')
        self.assertEqual(result['scope'], 'historical_scenario')
        self.assertEqual(result['amount'], '119.48')
        self.assertEqual(result['timing']['date'], '2027-06-30')
        self.assertEqual(result['references']['group_id'], GROUP)
        # The output uses the current-period observation only.
        self.assertEqual(result['references']['cell']['page'], 5)
        for field, value in [('method', 'paid_up'), ('unit', 'sum_assured'), ('currency', 'USD'),
                             ('notice_sha256', 'a' * 64), ('amount', '101.24')]:
            with self.subTest(field=field):
                denominator = {**self.denominator(), field: value}
                self.assertEqual(self.preview(denominator=denominator)['historical_scenario']['issues'],
                                 ['denominator_context_mismatch'])

    def test_temporal_boundaries_accounts_and_measurement_kind(self):
        for changes, issue in (
            ({'group_id': 'axa-2026:202657'}, 'notice_filing_mismatch'),
            ({'signed_on': '2026-06-29'}, 'notice_batch_mismatch'),
            ({'signed_on': None}, 'signed_on_required'),
            ({'effective_on': None, 'anniversary': '2026-07-01'}, 'policy_dates_out_of_order'),
            ({'effective_on': None, 'anniversary': '2026-06-30'}, 'anniversary_outside_notice_period'),
            ({'effective_on': None, 'anniversary': '2027-07-01'}, 'anniversary_outside_notice_period'),
            ({'anniversary': '2027-06-29'}, 'anniversary_effective_date_mismatch'),
            ({'account': 'private'}, 'account_mismatch'),
            ({'filing': 'different filing'}, 'product_filing_mismatch'),
            ({'kind': 'increased'}, 'same_kind_brochure_amount_unavailable'),
        ):
            with self.subTest(changes=changes):
                result = self.preview(**changes)['historical_scenario']
                if issue is None:
                    self.assertEqual(result['issues'], ['same_sale_denominator_unverified'])
                else:
                    self.assertIn(issue, result['issues'])
                self.assertIsNone(result['amount'])
        lower = self.preview(effective_on=None, anniversary='2026-07-01', signed_on=None)
        self.assertNotIn('anniversary_outside_notice_period', lower['historical_scenario']['issues'])

    def test_leap_year_rule_requires_verified_anniversary(self):
        request = DividendRequest(policy_year=1, kind='cash', effective_on='2024-02-29')
        self.assertEqual(anniversary_for(request), (None, 'anniversary_date_required'))

    def test_filing_text_without_official_clause_link_is_insufficient(self):
        self.product['sources'] = []
        result = self.preview(denominator=self.denominator())['historical_scenario']
        self.assertEqual(result['issues'], ['official_clause_link_unverified'])


class SnapshotTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_falls_back_to_unchanged_snapshot(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'axa-2026.html').write_bytes(HTML)
            reader = NoticeReader(root, fetch=AsyncMock(side_effect=httpx.ConnectTimeout('timeout')))
            result, failure = await reader.read('axa-2026', 'auto')
            self.assertIsNone(failure)
            self.assertEqual(result['source']['mode'], 'snapshot')
            self.assertEqual(result['source']['live_failure'], 'ConnectTimeout')
            self.assertEqual(result['source']['sha256'], sha256(HTML).hexdigest())
            self.assertEqual((root / 'axa-2026.html').read_bytes(), HTML)
            self.assertEqual((await reader.read('axa-2026', 'live'))[1]['status'], 'live_unavailable')
