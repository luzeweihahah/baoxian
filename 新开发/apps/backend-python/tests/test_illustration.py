import unittest
from unittest.mock import AsyncMock, patch
from baoxian_api.illustration_rules import digest
from fastapi.testclient import TestClient
from baoxian_api.app import create_app


KEY = '现金价值|男|1年交|至24周岁'
TABLE = dict(unit='每1000元年交保险费为单位', domain={'0': [[0, 1]]},
             payment_years=1, table_type='现金价值', page=2, table_id='table-A')
RULE = dict(product_id=7, id=12, document_id=41, review_status='supported',
            evidence_pages=[dict(status='read', page_number=2)], evidence=[],
            definition=dict(kind='external_cash_value_fit', version=1, tables={KEY: TABLE}))


class IllustrationTest(unittest.TestCase):
    def setUp(self):
        self.read = AsyncMock(return_value=[RULE])
        def lookup(definition, *, table_key, age, year):
            self.assertEqual((table_key, age), (KEY, 0))
            return dict(value=[612.75, 625][year], quality='external_fit', unit=TABLE['unit'],
                        absolute_tolerance=2.0, relative_tolerance=0.005)
        app = create_app(internal_api_token='test', illustration_reader=self.read,
                         illustration_lookup=lookup)
        self.client = TestClient(app, headers={'Authorization': 'Bearer test'})

    def run_case(self, **conditions):
        response = self.client.post('/api/products/7/illustration', json=conditions)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_prepare_and_scale(self):
        prepare = self.run_case()
        self.assertEqual(prepare['table_keys'], [KEY])
        self.assertIn('age', prepare['missing'])
        result = self.run_case(table_key=KEY, age=0, annual_premium='2000')
        row = result['rows'][0]
        self.assertEqual(row['source_year'], 0)
        self.assertEqual(row['cash_value'], '1225.50')
        self.assertEqual(row['quality'], 'external_fit')
        self.assertEqual(row['absolute_tolerance'], '4.0')
        self.assertEqual(result['source']['cash_value_basis'],
                         {'input': 'annual_premium', 'amount': '2000', 'table_unit_amount': '1000'})
        self.assertIsNone(row['benefit'])
        self.assertTrue(result['gaps'])

    def test_official_rate_without_cash_value(self):
        rate = dict(artifact_id=9, source=dict(product_id=7, document_id=40),
                    result=dict(document_type='premium_rate', observations=[dict(
                        conditions=dict(age=0, sex='male', payment_years=1), status='value',
                        value='1891.0', source=dict(page=1, row=3, column=1),
                        measure=dict(quantity='sum_assured', denominator='annual_premium', basis=1000, unit='CNY'))]))
        self.read.return_value = dict(formulas=[], rates=[rate])
        result = self.run_case(age=0, sex='male', payment_years=1, annual_premium='2000')
        self.assertEqual(result['basic_amount'], '3782.0')
        self.assertEqual(result['rate_source']['artifact_id'], 9)
        self.assertEqual(result['rows'][0]['premium'], '2000')
        self.assertIsNone(result['rows'][0]['cash_value'])

    def test_anniversary_guarantee_outlives_payments(self):
        event = dict(kind='survival_payment', basis='sum_assured', ratio='0.10',
                     first_age=18, last_age=21, frequency='annual', event_time='anniversary')
        self.read.return_value = [dict(RULE, definition=dict(version=1, illustration_event=event))]
        plan = dict(term_age=21, evidence_sha256=digest([]), events=[
            dict(min_age=18, max_age=21, basis='sum_assured', ratio='0.10')])
        key = digest(self.read.return_value[0]['definition'])
        self.read.return_value[0]['title'] = '周年领取'
        with patch('baoxian_api.illustration_rules._registry', return_value={key:plan}):
            result = self.run_case(age=17, basic_amount='10000', payment_years=1)
            self.read.return_value[0]['definition']['version'] += 1
            self.assertFalse(self.run_case(age=17, basic_amount='10000')['rows'])
            self.read.return_value[0]['definition']['version'] -= 1
            self.read.return_value[0]['evidence'] = [{'source_sha256':'changed'}]
            self.assertFalse(self.run_case(age=17, basic_amount='10000')['rows'])
        self.assertEqual([r['benefit'] for r in result['rows']], ['1000.00'] * 4)
        self.assertEqual(result['rows'][-1]['cumulative_benefit'], '4000.00')
        self.assertEqual(result['rows'][-1]['events'][0]['formula_id'], 12)
        self.assertIsNone(result['rows'][-1]['death_benefit'])

    def test_surrender_stops_the_scenario_with_its_own_payment(self):
        result = self.run_case(table_key=KEY, age=0, annual_premium='2000',
                               scenario='surrender', exit_year=0)
        self.assertEqual(len(result['rows']), 1)
        self.assertEqual(result['exit']['amount'], '1225.50')
        self.assertEqual(result['exit']['quality'], 'external_fit')

    def test_legacy_lump_sum_annual_unit_keeps_only_per_unit_value(self):
        single_key = '现金价值|男|趸交|至24周岁'
        bonus_key = '增额红利现金价值|男|趸交|至24周岁'
        bonus_table = dict(TABLE, unit='每1000元增额红利为单位', table_type='增额红利现金价值')
        rule = dict(RULE, definition=dict(RULE['definition'], tables={single_key: TABLE, bonus_key: bonus_table}))
        app = create_app(internal_api_token='test', illustration_reader=AsyncMock(return_value=[rule]),
                         illustration_lookup=lambda *_args, **_axes: dict(
                             value=625, quality='external_fit', absolute_tolerance=2, relative_tolerance=0.005))
        client = TestClient(app, headers={'Authorization': 'Bearer test'})
        base = dict(age=0, table_key=single_key, scenario='surrender', exit_year=1)
        for payment in (dict(annual_premium='2000', payment_years=1),
                        dict(single_premium='2000', payment_mode='single')):
            with self.subTest(payment=payment):
                request = {**base, **payment}
                ordinary = client.post('/api/products/7/illustration', json=request).json()
                self.assertIsNone(ordinary['rows'][-1]['cash_value'])
                self.assertEqual(ordinary['rows'][-1]['source_value'], '625')
                self.assertIsNone(ordinary['exit']['amount'])
                self.assertNotIn('amount_kind', ordinary['exit'])
                response = client.post('/api/products/7/illustration/years',
                                       json=dict(request, years=[1], metrics=['cash_value']))
                self.assertEqual(response.status_code, 200, response.text)
                focused = response.json()
                cash = focused['calculation']['cash_value']
                self.assertEqual(cash['basis']['status'], 'unverified_payment_basis')
                self.assertIn('实际保单现价', cash['basis']['gap'])
                self.assertEqual(cash['values_per_unit'][0]['amount'], '625')
                self.assertIsNone(focused['exit']['amount'])
        bonus = client.post('/api/products/7/illustration/years', json=dict(
            age=0, table_key=bonus_key, payment_mode='single', single_premium='2000',
            bonus_amount='100', years=[1], metrics=['cash_value'])).json()
        self.assertEqual(bonus['rows'], [{'year': 1, 'cash_value': '62.5'}])
        self.assertEqual(bonus['calculation']['cash_value']['basis']['input'], 'bonus_amount')

    def test_foreign_product_is_excluded(self):
        self.read.return_value = [dict(RULE, product_id=8)]
        self.assertFalse(self.run_case()['table_keys'])
