"""Pure-stdlib tests for bounded projection over annual cash-value curves."""

from decimal import Decimal
from copy import deepcopy
import unittest

from baoxian_api.cash_value_model import evaluate
from baoxian_api.cash_value_projection import project_piecewise_linear_age


def curves():
    return {
        '1': {'ages': [0, 10], 'values': ['100', '200']},
        '6': {'ages': [0, 10], 'values': ['350', '450']},
    }


def policy(*, age=None, year=None):
    return {'version': 1, **({'age': age} if age is not None else {}),
            **({'year': year} if year is not None else {})}


class CashValueProjectionTest(unittest.TestCase):
    def test_stored_nodes_are_exact_without_any_projection_policy(self):
        result = project_piecewise_linear_age({'years': curves()}, 10, 1)
        self.assertEqual(result.value, Decimal('200'))
        self.assertEqual(result.derivation, 'exact_node')
        self.assertFalse(result.estimated)

    def test_no_policy_never_invents_skipped_or_external_points(self):
        parameters = {'years': curves()}
        for age, year in ((5, 1), (0, 3), (12, 1), (0, 7)):
            with self.subTest(age=age, year=year):
                self.assertIsNone(project_piecewise_linear_age(parameters, age, year))

    def test_age_interpolation_is_bounded_and_marked_estimated(self):
        parameters = {'years': curves(), 'projection': policy(age={'interpolation_max_gap': 10})}
        result = project_piecewise_linear_age(parameters, 4, 1)
        self.assertEqual(result.value, Decimal('140'))
        self.assertEqual(result.derivation, 'age_interpolation')
        self.assertTrue(result.estimated)

        too_wide = {'years': curves(), 'projection': policy(age={'interpolation_max_gap': 9})}
        self.assertIsNone(project_piecewise_linear_age(too_wide, 4, 1))

    def test_missing_year_bridges_two_supported_curves(self):
        parameters = {
            'years': {
                '1': {'ages': [0, 5, 10], 'values': ['100', '140', '200']},
                '2': {'ages': [0, 10], 'values': ['999', '9999']},  # partial anchors are not a complete curve
                '3': {'ages': [0, 5, 10], 'values': ['300', '340', '400']},
            },
            'projection': policy(year={'interpolation_max_gap': 2}),
        }
        # The partial year has no usable age-5 support, so years 1 and 3 cover it.
        result = project_piecewise_linear_age(parameters, 5, 2)
        self.assertEqual(result.value, Decimal('240'))
        self.assertEqual(result.derivation, 'year_interpolation')
        self.assertEqual(result.boundary_age_method, 'exact')
        self.assertTrue(result.estimated)
        # An observed anchor still wins exactly.
        anchor = project_piecewise_linear_age(parameters, 0, 2)
        self.assertEqual((anchor.value, anchor.derivation, anchor.estimated), (Decimal('999'), 'exact_node', False))

    def test_year_bridge_can_use_age_interpolated_boundaries_but_says_so(self):
        parameters = {
            'years': {'1': curves()['1'], '3': {'ages': [0, 10], 'values': ['300', '400']}},
            'projection': policy(age={'interpolation_max_gap': 10}, year={'interpolation_max_gap': 2}),
        }
        result = project_piecewise_linear_age(parameters, 5, 2)
        self.assertEqual(result.value, Decimal('250'))
        self.assertEqual(result.derivation, 'year_age_interpolation')
        self.assertEqual(result.boundary_age_method, 'interpolated')

    def test_year_gap_beyond_limit_is_refused(self):
        parameters = {'years': curves(), 'projection': policy(year={'interpolation_max_gap': 4})}
        self.assertIsNone(project_piecewise_linear_age(parameters, 0, 3))

    def test_age_extrapolation_requires_exact_year_and_respects_distance(self):
        parameters = {
            'years': {'1': {'ages': [0, 5, 10], 'values': ['100', '150', '200']}},
            'projection': policy(age={'extrapolate_above': 2, 'extrapolate_below': 1}),
        }
        above = project_piecewise_linear_age(parameters, 12, 1)
        self.assertEqual(above.value, Decimal('220'))
        self.assertEqual((above.derivation, above.estimated), ('age_extrapolation', True))
        below = project_piecewise_linear_age(parameters, -1, 1)
        self.assertEqual(below.value, Decimal('90'))
        self.assertEqual(below.derivation, 'age_extrapolation')
        self.assertIsNone(project_piecewise_linear_age(parameters, 13, 1))

    def test_two_node_partial_anchor_curve_is_never_extrapolated(self):
        parameters = {
            'years': curves(),
            'projection': policy(age={'extrapolate_above': 5, 'extrapolate_below': 5}),
        }
        self.assertIsNone(project_piecewise_linear_age(parameters, 12, 1))
        self.assertIsNone(project_piecewise_linear_age(parameters, -1, 1))

    def test_age_extrapolation_is_clamped_at_zero_and_still_estimated(self):
        parameters = {
            'years': {'1': {'ages': [0, 5, 10], 'values': ['100', '60', '20']}},
            'projection': policy(age={'extrapolate_above': 10}),
        }
        result = project_piecewise_linear_age(parameters, 20, 1)
        self.assertEqual(result.value, Decimal('0'))
        self.assertEqual(result.derivation, 'age_extrapolation')
        self.assertTrue(result.estimated)

    def test_year_extrapolation_uses_boundary_trend_and_distance_limit(self):
        parameters = {'years': curves(), 'projection': policy(year={'extrapolate_above': 1, 'extrapolate_below': 1})}
        above = project_piecewise_linear_age(parameters, 0, 7)
        self.assertEqual(above.value, Decimal('400'))
        self.assertEqual((above.derivation, above.boundary_age_method, above.estimated),
                         ('year_extrapolation', 'exact', True))
        below = project_piecewise_linear_age(parameters, 0, 0)
        self.assertEqual(below.value, Decimal('50'))
        self.assertEqual(below.derivation, 'year_extrapolation')
        self.assertIsNone(project_piecewise_linear_age(parameters, 0, 8))

    def test_year_extrapolation_can_bridge_age_within_observed_range(self):
        parameters = {
            'years': curves(),
            'projection': policy(age={'interpolation_max_gap': 10}, year={'extrapolate_above': 1}),
        }
        result = project_piecewise_linear_age(parameters, 4, 7)
        self.assertEqual(result.boundary_age_method, 'interpolated')
        self.assertEqual(result.derivation, 'year_extrapolation')
        self.assertEqual(result.value, Decimal('440'))

    def test_joint_age_and_year_extrapolation_is_refused(self):
        parameters = {
            'years': curves(),
            'projection': policy(age={'extrapolate_above': 10}, year={'extrapolate_above': 5}),
        }
        self.assertIsNone(project_piecewise_linear_age(parameters, 12, 7))

    def test_invalid_policy_is_rejected(self):
        for invalid in (
            {'version': 2}, {'age': {'interpolation_max_gap': -1}},
            {'year': {'extrapolate_above': True}}, {'unknown': {}}, {'year': {'typo': 1}},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                project_piecewise_linear_age({'years': curves(), 'projection': invalid}, 0, 1)


class CashValueModelProjectionStatusTest(unittest.TestCase):
    def model(self, projection=None):
        parameters = {'years': curves()}
        if projection is not None:
            parameters['projection'] = projection
        source = dict(document_id=1, source_sha256='a' * 64, layout_sha256='c' * 64)
        table = {
            'unit': '每1000元保险费', 'basis': {'denominator': 'annual_premium', 'amount': '1000'},
            'source': source, 'timing': 'year_end', 'domain': {'0': [[1, 6]], '10': [[1, 6]]},
            'calculation': 'piecewise_linear_age', 'parameters': parameters,
            'original_cells': {'0,1': dict(value=101, row=1, column=1, **source)},
            'printed_zero': [], 'blanks': {},
        }
        return dict(kind='cash_value_model', version=1, source_sha256='a' * 64,
                    layout_sha256='c' * 64, parameter_sha256='b' * 64, tables={'T': table},
                    tolerance=dict(absolute_tolerance='2', relative_tolerance='0.005'))

    def test_original_anchor_precedes_projection_and_reports_exact(self):
        model = self.model(policy(age={'extrapolate_above': 5}))
        result = evaluate(model, table_key='T', age=0, year=1)
        self.assertEqual((result['value'], result['quality'], result['derivation'], result['estimated']),
                         (101, 'original_cell', 'original_cell', False))

    def test_exact_curve_node_is_not_labeled_estimated(self):
        model = self.model(policy(age={'interpolation_max_gap': 2}))
        result = evaluate(model, table_key='T', age=10, year=1)
        self.assertEqual((result['value'], result['derivation'], result['estimated']),
                         (Decimal('200'), 'exact_node', False))

    def test_missing_interior_node_returns_estimated_value(self):
        model = self.model(policy(age={'interpolation_max_gap': 10}))
        result = evaluate(model, table_key='T', age=5, year=1)
        self.assertEqual((result['value'], result['status'], result['derivation'], result['estimated']),
                         (Decimal('150'), 'value', 'age_interpolation', True))

    def test_outside_domain_requires_enabled_estimated_projection(self):
        without = evaluate(self.model(), table_key='T', age=0, year=7)
        self.assertEqual(without['status'], 'outside_domain')
        with_extrapolation = evaluate(self.model(policy(year={'extrapolate_above': 1})), table_key='T', age=0, year=7)
        self.assertEqual((with_extrapolation['status'], with_extrapolation['value'], with_extrapolation['derivation'],
                          with_extrapolation['estimated']),
                         ('value', Decimal('400'), 'year_extrapolation', True))
        beyond = evaluate(self.model(policy(year={'extrapolate_above': 1})), table_key='T', age=0, year=8)
        self.assertEqual(beyond['status'], 'outside_domain')


if __name__ == '__main__':
    unittest.main()
