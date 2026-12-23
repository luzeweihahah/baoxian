from copy import deepcopy
from decimal import Decimal
import unittest
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from baoxian_api.app import create_app

from baoxian_api.external_cash_value import lookup
from baoxian_api.illustration import Conditions, illustration, read_external
from baoxian_api.illustration_tools import YearsInput, query_years
from numeric_fixtures import rate_result


def sample():
    key = '任意配置'
    source = dict(document_id=1, source_sha256='a'*64, layout_sha256='c'*64)
    rate_ref = dict(artifact_id=10, source_sha256='d'*64)
    chart = dict(axis='policy_year', intervals=[[1, 6]], slices={
        '1': dict(starts=[20], segments=[[30, 20, 1, [10, 2]]]),
        '3': dict(starts=[20], segments=[[30, '20.0', '1.0', ['30.0', '2.0']]])},
        interpolation=dict(phases=[[1, 3, 1, 3, False]], nodes=[1, 3], points=2))
    table = dict(unit='每100元年交保险费', basis=dict(denominator='annual_premium', amount=100, unit='CNY'),
                 source=source, page=1, table_id='original_page_1', timing='year_end',
                 table_type='现金价值', sex='男', payment_years=3, requires_rate=True,
                 domain={'21': [[1, 3], [5, 6]]}, blanks={'21': [[4, 4]]},
                 calculation='sliced_polynomial', parameters=dict(charts=[chart]),
                 original_cells={'21,3': dict(value=31, row=2, column=3, **source)},
                 printed_zero=[dict(axis='attained_age', intervals=[[26, 26]])])
    definition = dict(version=1, kind='cash_value_model', parameter_sha256='b'*64,
                      source_sha256=source['source_sha256'], layout_sha256=source['layout_sha256'],
                      rate_source=rate_ref, tables={key: table},
                      tolerance=dict(absolute_tolerance=2.0, relative_tolerance=.005))
    rule = dict(id=9, product_id=8, document_id=1, review_status='supported', definition=definition,
                evidence=[source], evidence_pages=[dict(status='read')])
    rate = dict(artifact_id=10, source=dict(product_id=8, source_sha256='d'*64),
                result=rate_result([(dict(age=21, sex='male', payment_years=3), '2')]))
    return key, definition, dict(formulas=[rule], rates=[rate])


class CashValueModelTest(unittest.TestCase):
    def test_exact_age_curve_uses_decimal_and_is_selected_with_registered_cash_table(self):
        key, model, snapshot = sample()
        table = model['tables'][key]
        table.update(calculation='piecewise_linear_age', parameters={'years': {
            '1': {'ages': [20, 22], 'values': ['12.10', '12.30']},
            '2': {'ages': [20, 22], 'values': ['14.00', '14.06']},
        }, 'projection': {'version': 1, 'age': {'interpolation_max_gap': 2}}},
        domain={'21': [[1, 2]]}, original_cells={})
        snapshot['cash_values'] = [{'artifact_id': 30}]
        regular = lookup(model, table_key=key, age=21, year=1)
        self.assertEqual(regular['value'], Decimal('12.20'))
        self.assertEqual(lookup(model, table_key=key, age=22, year=1)['status'], 'outside_domain')
        data = YearsInput(age=21, sex='male', payment_years=3, annual_premium='200',
                          years=[1, 2], metrics=['cash_value'])
        raw, output = query_years(8, snapshot, data, read_external)
        self.assertEqual(raw['source']['formula_id'], 9)
        self.assertEqual([row['cash_value'] for row in output['rows']], ['24.4', '28.1'])
        self.assertEqual([row['cash_value'] for row in raw['rows']], ['24.40', '28.06'])
        self.assertEqual([row['derivation'] for row in raw['rows']], ['age_interpolation'] * 2)
        self.assertTrue(all(row['estimated'] for row in raw['rows']))

    def test_configuration_drives_interpolation_and_classification(self):
        key, model, _ = sample()
        entries = [lookup(model, table_key=key, age=21, year=y) for y in range(1, 8)]
        self.assertEqual([entry['value'] for entry in entries], [12, 22, 31, None, 0, None, None])
        self.assertEqual([entry['status'] for entry in entries],
                         ['value', 'value', 'value', 'blank', 'value', 'prediction_unavailable', 'outside_domain'])
        self.assertEqual([entry['quality'] for entry in entries],
                         ['external_fit', 'external_fit', 'original_cell', None, 'printed_zero', None, None])
        self.assertEqual(entries[2]['original_cell']['source_sha256'], 'a'*64)
        model['tables'][key]['parameters']['charts'][0]['slices']['3']['segments'][0][-1][0] = 38
        self.assertEqual(lookup(model, table_key=key, age=21, year=2)['value'], 26)
        self.assertEqual(lookup(model, table_key='missing', age=21, year=2)['status'], 'unknown_table')

    def test_shared_entry_scales_current_rate_and_keeps_event_day_unknown(self):
        _, _, snapshot = sample()
        fields = dict(age=21, sex='male', payment_years=3, basic_amount=1000, exit_year=3)
        for scenario, timing in [('surrender', 'year_end'), ('surrender', 'event_day'), ('death', 'year_end')]:
            with self.subTest(scenario=scenario, timing=timing):
                data = YearsInput(years=[3], metrics=['cash_value', 'death_benefit'],
                                  scenario=scenario, exit_timing=timing, **fields)
                full, focused = query_years(8, snapshot, data, read_external)
                self.assertEqual(full['annual_premium'], '200')
                self.assertEqual(Decimal(full['rows'][0]['cash_value']), Decimal(62))
                self.assertEqual(focused['calculation']['cash_value']['timing'], 'year_end')
                expected = '62.0' if (scenario, timing) == ('surrender', 'year_end') else None
                self.assertEqual(focused['exit']['amount'], expected)

    def test_wrong_versions_do_not_supply_model_or_premium(self):
        _, _, snapshot = sample()
        conditions = Conditions(age=21, sex='male', payment_years=3, basic_amount=1000)
        changed = deepcopy(snapshot)
        changed['rates'][0]['source']['source_sha256'] = 'e'*64
        result = illustration(8, changed, conditions, years=[3])
        self.assertNotIn('rate_source', result)
        self.assertIsNone(result['rows'][0]['cash_value'])
        self.assertEqual(result['rows'][0]['source_value'], '31')
        changed['formulas'][0]['evidence'][0]['source_sha256'] = 'f'*64
        result = illustration(8, changed, conditions, years=[3])
        self.assertNotIn('source', result)

    def test_selected_table_preserves_extra_rate_condition(self):
        key, model, snapshot = sample()
        model['tables'][key]['rate_conditions'] = {'care_max_years': 5}
        snapshot['rates'][0]['result'] = rate_result([
            (dict(age=21, sex='male', payment_years=3, care_max_years=n), value)
            for n, value in ((3, '2'), (5, '4'))])
        conditions = Conditions(table_key=key, age=21, sex='male', payment_years=3, basic_amount=1000)
        result = illustration(8, snapshot, conditions, years=[3])
        self.assertEqual(result['rate_source']['conditions']['care_max_years'], 5)
        self.assertEqual(result['annual_premium'], '400')
        self.assertEqual(Decimal(result['rows'][0]['cash_value']), Decimal(124))

    def test_care_term_in_http_premium_and_years(self):
        key, model, snapshot = sample()
        template = model['tables'][key]
        model['tables'] = {f'care-{n}': dict(template, rate_conditions={'care_max_years': n})
                           for n in (3, 5)}
        snapshot['rates'][0]['result'] = rate_result([
            (dict(age=21, sex='male', payment_years=3, care_max_years=n), value)
            for n, value in ((3, '2'), (5, '4'))])
        _, _, ordinary_product = sample()
        ordinary_product['rates'][0]['source']['product_id'] = 9
        ordinary_product['formulas'][0]['product_id'] = 9
        reader = AsyncMock(side_effect=lambda pid: {8: snapshot, 9: ordinary_product}[pid])
        app = create_app(internal_api_token='test', illustration_reader=reader)
        client = TestClient(app, headers={'Authorization': 'Bearer test'})
        base = dict(age=21, sex='male', payment_years=3, basic_amount='1000')

        def post(path, params, product=8):
            response = client.post(f'/api/products/{product}/illustration/{path}', json=base | params)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        missing = post('premium', {})
        self.assertEqual(missing['missing'], ['care_max_years'])
        self.assertEqual(missing['status'], 'needs_conditions')
        self.assertIsNone(missing['total_premium'])
        self.assertEqual(post('premium', {'care_max_years': 5})['annual_premium'], '400')
        self.assertEqual(post('premium', {'care_max_years': 3})['annual_premium'], '200')
        self.assertEqual(post('premium', {'care_max_years': 4})['issue'], 'rate_unavailable')
        self.assertEqual(post('premium', {'care_max_years': 5}, product=9)['issue'], 'rate_unavailable')

        query = dict(years=[3], metrics=['premium', 'cash_value'])
        matching = post('years', dict(query, care_max_years=5))
        self.assertEqual(matching['conditions']['table_key'], 'care-5')
        self.assertEqual(matching['rows'], [{'year': 3, 'premium': '400', 'cash_value': '124.0'}])
        inferred = post('years', dict(query, table_key='care-5'))
        self.assertEqual(inferred['rows'], matching['rows'])
        for product, params in ((8, {}), (8, {'care_max_years': 4}),
                                (8, {'care_max_years': 3, 'table_key': 'care-5'}),
                                (9, {'care_max_years': 5, 'table_key': key})):
            with self.subTest(product=product, params=params):
                denied = post('years', query | params, product=product)
                self.assertEqual(denied['rows'], [{'year': 3, 'premium': None, 'cash_value': None}])

    def test_paid_up_basis_scales_only_its_own_explicit_amount(self):
        key, model, snapshot = sample()
        table = model['tables'][key]
        table.update(table_type='交清增额现金价值', requires_rate=False,
                     basis=dict(denominator='paid_up_addition_amount', amount=100, unit='CNY'))
        data = YearsInput(table_key=key, age=21, paid_up_addition_amount='500',
                          years=[3], metrics=['cash_value'], scenario='surrender', exit_year=3)
        result, view = query_years(8, snapshot, data, read_external)
        self.assertEqual(view['calculation']['cash_value']['basis']['input'], 'paid_up_addition_amount')
        self.assertEqual(Decimal(result['rows'][0]['cash_value']), Decimal(155))
        self.assertIsNone(view['exit']['amount'])
