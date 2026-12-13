"""Independent contract examples; synthetic editions, no production resources."""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from baoxian_api.formula_templates import (
    TemplateCatalog, TemplateContractError, content_digest, validate_adaptation, evaluate_adaptation,
)


def evidence():
    return dict(document_id=7, source_sha256='a' * 64, layout_version='layout-1',
                layout_sha256='b' * 64, page=2, reference={'section': 'test-clause'},
                quote='Controlled contract example', role='primary')


def package(ratio='1.60', product=101):
    catalog = TemplateCatalog.builtin()
    ref = 'death.max_scaled_paid_premium_or_cash@1'
    template = catalog.resolve(ref)
    specs = template['inputs']
    return dict(version=1, product_id=product, edition='synthetic-2026',
                documents=[dict(document_id=7, source_sha256='a' * 64, layout_version='layout-1',
                                layout_sha256='b' * 64, pages=[2])],
                facts=deepcopy(specs),
                scope=dict(complete=False, included=['death.gross'], pending=['other responsibilities']),
                bindings=[dict(result_key='death.gross', group_key='death',
                               use=ref, content_sha256=template['content_sha256'],
                               params={'ratio': ratio}, bind={key: {'fact': key} for key in specs},
                               evidence=[evidence()], parameter_evidence={'ratio': [0]})])


def select_template(ref, params=None):
    data = package()
    template = TemplateCatalog.builtin().resolve(ref)
    data['facts'] = deepcopy(template['inputs'])
    binding = data['bindings'][0]
    binding.update(use=ref, content_sha256=template['content_sha256'], params=params or {},
                   bind={key: {'fact': key} for key in template['inputs']},
                   parameter_evidence={key: [0] for key in template['params']})
    return data


def resign(template):
    template['content_sha256'] = content_digest({k: v for k, v in template.items()
                                                if k not in ('status', 'content_sha256')})


class TemplateContractTest(unittest.TestCase):
    def assert_rejected(self, data, code, catalog=None):
        with self.assertRaises(TemplateContractError) as caught:
            validate_adaptation(data, catalog)
        self.assertEqual(caught.exception.as_dict()['code'], code)

    def test_two_products_pin_one_template_with_distinct_parameters(self):
        fixture = json.loads((Path(__file__).parent / 'fixtures/formula_templates/controlled-v1.json').read_bytes())
        for case in fixture['cases']:
            data = package(case['params']['ratio'], case['product_id'])
            self.assertEqual(data['edition'], case['edition'])
            self.assertEqual(data['bindings'][0]['use'], fixture['template_ref'])
            self.assertEqual(data['bindings'][0]['content_sha256'], fixture['content_sha256'])
            bound = validate_adaptation(data)
            result = evaluate_adaptation(bound, case['inputs'])['death.gross']
            self.assertEqual({key: result[key] for key in case['expected']}, case['expected'])
            self.assertEqual(result['evidence'], [evidence()])

    def test_deduction_order_is_a_variant_not_an_override(self):
        for variant, expected in [('deduct_cash_then_max', '100.00'), ('max_then_deduct', '90.00')]:
            data = select_template(f'death.{variant}@1')
            trace = evaluate_adaptation(data, dict(eligible=True, paid_premium='100', event_cash='120',
                                                   paid_benefits='30'))['death.gross']
            self.assertEqual(trace['amount'], expected)

    def test_maturity_exact_date_alive_and_in_force(self):
        data = select_template('maturity.stated_amount@1')
        facts = dict(in_force=True, alive=True, event_date='2066-01-01', maturity_date='2066-01-01',
                     agreed_amount='1234.565')
        trace = evaluate_adaptation(data, facts)['death.gross']
        self.assertEqual((trace['amount'], trace['branch_id']), ('1234.57', 'maturity'))
        for change in [dict(alive=False), dict(in_force=False), dict(event_date='2065-12-31'),
                       dict(event_date='2066-01-02')]:
            trace = evaluate_adaptation(data, {**facts, **change})['death.gross']
            self.assertEqual((trace['status'], trace['amount']), ('not_applicable', None))

    def test_cooling_endpoints_and_post_cooling_do_not_require_unused_cash(self):
        data = select_template('surrender.cooling_then_cash@1', {'end_inclusive': True})
        facts = dict(eligible=True, event_date='2026-12-01', cooling_start='2026-12-01',
                     cooling_end='2026-12-15', paid_premium='100', verified_fee='5')
        for day in ('2026-12-01', '2026-12-15'):
            trace = evaluate_adaptation(data, {**facts, 'event_date': day})['death.gross']
            self.assertEqual((trace['amount'], trace['branch_id']), ('95.00', 'cooling_off'))
        facts.update(event_date='2026-12-16', event_cash='120')
        del facts['paid_premium']
        del facts['verified_fee']
        trace = evaluate_adaptation(data, facts)['death.gross']
        self.assertEqual((trace['amount'], trace['branch_id']), ('120.00', 'after_cooling'))
        facts['event_date'] = '2026-11-30'
        self.assertEqual(evaluate_adaptation(data, facts)['death.gross']['status'], 'not_applicable')
        data['bindings'][0]['params']['end_inclusive'] = False
        facts['event_date'] = '2026-12-15'
        self.assertEqual(evaluate_adaptation(data, facts)['death.gross']['branch_id'], 'after_cooling')

    def test_missing_zero_unknown_and_ineligible_are_distinct(self):
        data = package()
        cases = [({'eligible': True, 'paid_premium': '0', 'event_cash': '0'}, 'calculated', '0.00'),
                 ({'eligible': False}, 'not_applicable', None),
                 ({'eligible': True, 'paid_premium': None, 'event_cash': '0'}, 'missing_input', None),
                 ({'eligible': True, 'paid_premium': 'unknown', 'event_cash': '0'}, 'unverified', None)]
        for facts, status, amount in cases:
            trace = evaluate_adaptation(data, facts)['death.gross']
            self.assertEqual((trace['status'], trace['amount']), (status, amount))

    def test_unknown_frozen_and_digest_pins(self):
        for ref in ['death.max_scaled_paid_premium_or_cash@2', 'death.fake@1',
                    'death.max_scaled_paid_premium_or_cash@latest']:
            data = package()
            data['bindings'][0]['use'] = ref
            self.assert_rejected(data, 'unknown_template_version')
        data = package()
        data['bindings'][0]['content_sha256'] = '0' * 64
        self.assert_rejected(data, 'template_digest_mismatch')
        catalog_data = TemplateCatalog.builtin().directory()
        catalog_data['templates'][0]['status'] = 'frozen'
        catalog = TemplateCatalog(catalog_data)
        self.assert_rejected(package(), 'frozen_template_version', catalog)
        self.assertEqual(catalog.resolve(package()['bindings'][0]['use'], historical=True)['status'], 'frozen')

    def test_new_versions_and_return_mutations_do_not_change_old_binding(self):
        data = package()
        catalog_data = TemplateCatalog.builtin().directory()
        newer = deepcopy(catalog_data['templates'][0])
        newer['version'] = 2
        newer['branches'][0]['amount'] = ['input', 'event_cash']
        resign(newer)
        catalog_data['templates'].append(newer)
        catalog = TemplateCatalog(catalog_data)
        template = catalog.resolve(data['bindings'][0]['use'])
        template['branches'][0]['amount'] = ['input', 'event_cash']
        trace = evaluate_adaptation(data, dict(eligible=True, paid_premium='100', event_cash='120'), catalog)
        self.assertEqual(trace['death.gross']['amount'], '160.00')

    def test_missing_extra_and_bad_parameters(self):
        data = package()
        del data['bindings'][0]['params']['ratio']
        self.assert_rejected(data, 'missing_parameter')
        for value in [True, 1.6, 2, 'NaN', 'Infinity', '1e2', '-1', '101']:
            data = package()
            data['bindings'][0]['params']['ratio'] = value
            self.assert_rejected(data, 'invalid_parameter')
        data = package()
        data['bindings'][0]['params']['amount'] = '500'
        self.assert_rejected(data, 'illegal_override')

    def test_types_units_timing_and_binding_bypasses(self):
        for spec, code in [({'kind': 'decimal', 'unit': '1'}, 'unit_mismatch'),
                           ({'kind': 'integer', 'unit': 'count'}, 'unit_mismatch'),
                           ({'kind': 'decimal', 'unit': 'CNY', 'timing': 'year_end'}, 'timing_mismatch')]:
            data = package()
            data['facts']['event_cash'] = spec
            self.assert_rejected(data, code)
        for value in [{'literal': '100'}, {'fact': 'paid_premium', 'amount': '100'},
                      {'expression': ['decimal', '100']}]:
            data = package()
            data['bindings'][0]['bind']['paid_premium'] = value
            self.assert_rejected(data, 'illegal_input_binding')
        data = package()
        del data['bindings'][0]['bind']['paid_premium']
        self.assert_rejected(data, 'missing_input_binding')

    def test_no_overrides_at_any_contract_level(self):
        for target, field in [('root', 'expression'), ('binding', 'branches'), ('binding', 'when'),
                              ('binding', 'output'), ('binding', 'variant'), ('binding', 'dependencies')]:
            data = package()
            (data if target == 'root' else data['bindings'][0])[field] = ['decimal', '500']
            self.assert_rejected(data, 'illegal_override')

    def test_evidence_and_scope_are_exact_and_parameter_specific(self):
        for field, value, code in [('source_sha256', 'c' * 64, 'evidence_snapshot_mismatch'),
                                   ('page', 3, 'invalid_evidence'), ('quote', '', 'invalid_evidence')]:
            data = package()
            data['bindings'][0]['evidence'][0][field] = value
            self.assert_rejected(data, code)
        data = package()
        data['bindings'][0]['parameter_evidence'] = {}
        self.assert_rejected(data, 'parameter_evidence_required')
        data = package()
        data['scope']['included'] = []
        self.assert_rejected(data, 'declaration_mismatch')
        data = package()
        data['scope']['complete'] = True
        self.assert_rejected(data, 'incomplete_declaration')

    def test_dependency_closure_cycles_and_unrounded_dependencies(self):
        data = package('1.00')
        first = data['bindings'][0]
        second = deepcopy(first)
        second['result_key'] = 'death.second'
        first['bind']['paid_premium'] = {'result': 'death.second'}
        second['bind']['paid_premium'] = {'result': 'death.gross'}
        data['bindings'].append(second)
        data['scope']['included'].append('death.second')
        self.assert_rejected(data, 'cyclic_dependency')
        second['bind']['paid_premium'] = {'fact': 'paid_premium'}
        first['params']['ratio'] = '2'
        trace = evaluate_adaptation(data, dict(eligible=True, paid_premium='0.004', event_cash='0'))
        self.assertEqual((trace['death.second']['amount'], trace['death.gross']['amount']), ('0.00', '0.01'))
        first['bind']['paid_premium'] = {'result': 'not.there'}
        self.assert_rejected(data, 'unknown_reference')

    def test_illegal_unsafe_and_dimensionally_bad_catalog_expressions(self):
        for expression, expected in [(['eval', 'x'], 'illegal_expression'),
                                     (['__import__', 'os'], 'illegal_expression'),
                                     (['add', ['input', 'paid_premium'], ['param', 'ratio']], 'unit_mismatch'),
                                     (['input', 'unknown'], 'unknown_reference')]:
            data = TemplateCatalog.builtin().directory()
            template = data['templates'][0]
            template['branches'][0]['amount'] = expression
            resign(template)
            with self.assertRaises(TemplateContractError) as caught:
                TemplateCatalog(data)
            self.assertEqual(caught.exception.code, expected)

    def test_malformed_untrusted_shapes_produce_structured_errors(self):
        for change in [('scope', None), ('facts', []), ('documents', None), ('bindings', 'bad')]:
            data = package()
            data[change[0]] = change[1]
            with self.assertRaises(TemplateContractError):
                validate_adaptation(data)
        for value in [[], {}, True, None]:
            data = package()
            data['bindings'][0]['bind']['paid_premium'] = {'fact': value}
            with self.assertRaises(TemplateContractError):
                validate_adaptation(data)

    def test_year_end_cash_is_pinned_and_cannot_substitute_event_day_cash(self):
        data = select_template('cash_value_at.year_end@1')
        data['facts'] = {}
        data['bindings'][0]['bind']['cash'] = {'year_end_cash': dict(
            target='cash.year_end', definition_sha256='c' * 64, evidence_sha256='d' * 64)}
        calls = []

        def year_end_cash(target, definition, evidence_hash):
            from decimal import Decimal
            calls.append((target, definition, evidence_hash))
            return Decimal('123.456'), {'timing': 'year_end', 'matched': True}

        trace = evaluate_adaptation(data, {}, year_end_cash=year_end_cash)['death.gross']
        self.assertEqual(trace['amount'], '123.46')
        self.assertEqual(calls, [('cash.year_end', 'c' * 64, 'd' * 64)])
        self.assertEqual(trace['valuations']['cash.year_end']['timing'], 'year_end')
        self.assertEqual(evaluate_adaptation(data, {})['death.gross']['status'], 'unverified')
        event = select_template('cash_value_at.event_day@1')
        event['bindings'][0]['bind']['cash'] = data['bindings'][0]['bind']['cash']
        self.assert_rejected(event, 'timing_mismatch')

    def test_unhashable_identifiers_are_structured_rejections(self):
        for mutate in [lambda d: d['documents'][0].update(document_id=[]),
                       lambda d: d['bindings'][0].update(result_key=[]),
                       lambda d: d['scope'].update(included=[[]]),
                       lambda d: d['bindings'][0]['evidence'][0].update(document_id=[])]:
            data = package()
            mutate(data)
            with self.assertRaises(TemplateContractError):
                validate_adaptation(data)

    def test_cash_resolver_invalid_numeric_value_is_unverified(self):
        from decimal import Decimal
        data = select_template('cash_value_at.year_end@1')
        data['facts'] = {}
        data['bindings'][0]['bind']['cash'] = {'year_end_cash': dict(
            target='cash.year_end', definition_sha256='c' * 64, evidence_sha256='d' * 64)}
        for value in [float('inf'), Decimal('NaN'), '12', Decimal('1e150'), Decimal('1e501')]:
            trace = evaluate_adaptation(data, {}, year_end_cash=lambda *args: (value, {}))['death.gross']
            self.assertEqual((trace['status'], trace['amount']), ('unverified', None))

    def test_declared_money_parameter_preserves_its_unit_on_substitution(self):
        catalog_data = TemplateCatalog.builtin().directory()
        template = catalog_data['templates'][0]
        template['params'] = {'floor': {'kind': 'decimal', 'unit': 'CNY'}}
        template['branches'][0]['amount'] = ['max', ['param', 'floor'], ['input', 'event_cash']]
        resign(template)
        catalog = TemplateCatalog(catalog_data)
        data = package()
        data['bindings'][0].update(content_sha256=template['content_sha256'], params={'floor': '200'},
                                   parameter_evidence={'floor': [0]})
        trace = evaluate_adaptation(data, {'eligible': True, 'event_cash': '120'}, catalog)['death.gross']
        self.assertEqual(trace['amount'], '200.00')


if __name__ == '__main__':
    unittest.main()
