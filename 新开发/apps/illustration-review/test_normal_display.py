"""Local, read-only display checks against the frozen brochures and small cases."""
import json
from copy import deepcopy
from decimal import Decimal as D
from pathlib import Path
import unittest

from normal_display import complete_normal


ROOT = Path(__file__).resolve().parents[2] / '.runtime' / 'illustration-review'


def case_for(keys, years, *, matched=False):
    return dict(tables=[dict(conditions_match=matched, columns=[dict(column_key=k) for k in keys],
                            rows=[dict(year=y, cells=[dict(gap=True, status='unverified') for k in keys]) for y in years])])


def at(case, year, key):
    table = case['tables'][0]
    return next(r for r in table['rows'] if r['year'] == year)['cells'][[c['column_key'] for c in table['columns']].index(key)]


def run(pid, case, conditions, rows=(), basic='100000', factor=None):
    result = dict(conditions=conditions, rows=list(rows), basic_amount=basic)
    complete_normal(pid, case, None, {}, result, result, factor)


class NormalDisplayTests(unittest.TestCase):
    def test_integer_precision_does_not_hide_larger_gaps(self):
        from evidence_policy import align_display_amount
        cell = dict(reason='display_rounding_rule_unverified',original=dict(raw='1000元',amount='1000'))
        for value,label in [('999.6','matched'),('999.4','within_yuan'),('998.4','different')]:
            info=align_display_amount(dict(cell,calculated_amount=value),None)
            self.assertEqual(info['comparison'],label)

    def test_minor_death_and_effective(self):
        case = case_for(['basic_death', 'effective_amount'], [1, 2])
        rows = [dict(policy_year=y, cash_value=110*y, cumulative_premium=100*y) for y in (1, 2)]
        run(23, case, dict(age=1), rows, basic='1000')
        self.assertEqual(at(case, 1, 'basic_death')['amount'], '110')
        self.assertEqual(at(case, 2, 'effective_amount')['amount'], '1018')

    def test_minor_totals_wait_for_both_inputs(self):
        case = case_for(['basic_death','addition_death_g','addition_death_d','total_death_g','total_death_d'], [11,12])
        at(case,11,'addition_death_g').update(gap=False,amount='0')
        at(case,11,'addition_death_d').update(gap=False,amount='44',estimate={'left':10,'right':15})
        rows=[dict(policy_year=y,cash_value='210',cumulative_premium='200') for y in (11,12)]
        run(23,case,dict(age=1),rows,factor=100)
        self.assertEqual(at(case,11,'total_death_g')['amount'],'210')
        self.assertEqual(at(case,11,'total_death_d')['amount'],'254')
        self.assertTrue(at(case,12,'total_death_d')['gap'])

    def test_minor_paid_up_death_uses_its_own_value(self):
        case=case_for(['basic_death','addition_death_d','total_death_d'],[11])
        rows=[dict(policy_year=11,cash_value='210.2',cumulative_premium='200',
                   fixed_cash={'addition_cash_value':{'amount':'44.4'}})]
        run(23,case,dict(age=1),rows,factor=100)
        self.assertEqual(at(case,11,'addition_death_d')['amount'],'44')
        self.assertEqual(at(case,11,'total_death_d')['amount'],'255')
        self.assertEqual(case['evidence']['minor-addition']['page'],4)

    def test_original_only_when_matching(self):
        for pid, key in [(115, 'critical_illness'), (217, 'dignity')]:
            for matched in (True, False):
                case = case_for([key], [1], matched=matched)
                at(case, 1, key)['original'] = dict(amount='51576', status='original')
                run(pid, case, dict(age=45))
                self.assertEqual(at(case, 1, key)['gap'], not matched)
                if not matched:
                    self.assertIn('缺同版同条件主险', at(case, 1, key)['reason'])

    def test_dash_is_not_numeric_zero(self):
        keys = ['single_premium', 'maturity', 'basic_cash', 'annual_cash_g']
        case = case_for(keys, [1, 2, 5])
        run(164, case, dict(coverage_years=5))
        for year, key in [(2, 'single_premium'), (1, 'maturity'), (5, 'basic_cash'), (1, 'annual_cash_g')]:
            cell = at(case, year, key)
            self.assertEqual(cell['value'], '—')
            self.assertFalse(cell['gap'])
            self.assertNotIn('amount', cell)

    def test_traffic_boundaries_are_independent_events(self):
        case = case_for(['traffic_extra'], [2, 3, 64, 65])
        run(363, case, dict(age=16), basic='12345')
        self.assertEqual([at(case, y, 'traffic_extra')['amount'] for y in (2, 3, 64, 65)],
                         ['0', '12345', '12345', '0'])

    def test_415_uses_current_normal_death_not_original(self):
        case = case_for(['c06'], [18], matched=False)
        at(case, 18, 'c06')['original'] = dict(amount='100398')
        run(415, case, dict(age=4), [dict(policy_year=18, guaranteed=dict(death_benefit=dict(amount='120000')))])
        self.assertEqual(at(case, 18, 'c06')['amount'], '120000')

    def test_265_integer_running_sum_and_no_skipped_year_restart(self):
        keys = ['annual_addition_g', 'annual_addition_d', 'cumulative_addition_g', 'cumulative_addition_d',
                'survival_g', 'survival_d', 'cumulative_survival_g', 'cumulative_survival_d',
                'published_cash_g', 'published_cash_d', 'published_death_g', 'published_death_d']
        case = case_for(keys, range(1, 31))
        rows = []
        for y in range(1, 31):
            at(case, y, 'cumulative_addition_d').update(amount=str(100*y), gap=False)
            rows.append(dict(policy_year=y, cash_value='350000' if y<30 else '0', cumulative_premium='300000',
                             fixed_cash=dict(addition_cash_value=dict(amount='1000'))))
        run(265, case, dict(age=0, scenario_axes=dict(plan=2, coverage_to_age=30)), rows, basic='19978', factor=100)
        self.assertEqual(at(case, 20, 'cumulative_survival_g')['amount'], '17979')
        self.assertEqual(at(case, 18, 'survival_d')['amount'], '6503')  # 5993.4 + 1700*.3
        self.assertEqual(at(case, 18, 'published_death_d')['amount'], '357503')
        self.assertEqual(at(case, 30, 'survival_d')['amount'], '322633')
        self.assertEqual(at(case, 30, 'cumulative_survival_d')['amount'],
                         str(sum(int(at(case,y,'survival_d')['amount']) for y in range(1,31))))
        # An unavailable intervening dividend must propagate to a cumulative gap.
        at(case, 17, 'cumulative_addition_d').pop('amount')
        at(case, 17, 'cumulative_addition_d')['gap'] = True
        fresh = case_for(keys, range(1,31))
        for y in range(1,31):
            if y != 17:
                at(fresh,y,'cumulative_addition_d').update(amount=str(y*100),gap=False)
        run(265, fresh, dict(age=0,scenario_axes=dict(plan=2,coverage_to_age=30)), rows,basic='19978',factor=100)
        self.assertTrue(at(fresh,18,'survival_d')['gap'])
        self.assertTrue(at(fresh,19,'cumulative_survival_d')['gap'])

    def test_no_completion_for_event_or_midyear_input(self):
        case = case_for(['traffic_extra'], [1])
        original = deepcopy(case)
        run(363,case,dict(age=30,exit_timing='year_start'))
        self.assertEqual(case, original)

    def test_265_published_totals_require_same_conditions_and_100_percent(self):
        keys = ['annual_addition_g', 'cumulative_addition_g', 'cumulative_addition_d',
                'survival_g', 'survival_d', 'cumulative_survival_g', 'cumulative_survival_d',
                'published_cash_g', 'published_cash_d', 'published_death_g', 'published_death_d']
        for matched, factor, expected in [(True,100,'101013'),(False,100,'100999'),(True,0,'100000')]:
            case = case_for(keys,[1],matched=matched)
            at(case,1,'published_death_d')['original'] = dict(amount='101013',status='original')
            at(case,1,'cumulative_addition_d').update(amount='201',gap=False)
            rows = [dict(policy_year=1,cash_value='48055',cumulative_premium='100000',
                         fixed_cash=dict(addition_cash_value=dict(amount='0' if factor==0 else '999')))]
            run(265,case,dict(age=0,scenario_axes=dict(plan=2,coverage_to_age=30)),rows,basic='19978',factor=factor)
            self.assertEqual(at(case,1,'published_death_d')['amount'],expected)

    @unittest.skipUnless((ROOT/'review-mapping'/'265.json').exists(), 'local frozen evidence unavailable')
    def test_independent_frozen_tables_support_265_timing(self):
        # Both distinct published examples support prior-year amounts for regular
        # survival, and current-year amounts for maturity. Allow source integer
        # rounding (the brochure does not publish its unrounded annual additions).
        mapping = json.loads((ROOT/'review-mapping'/'265.json').read_text(encoding='utf8'))
        for definition, published in zip(mapping['tables'], mapping['published']):
            terminal = definition['conditions']['coverage_to_age']
            for row in published['rows']:
                y, cells = row['policy_year'], row['cells']
                if y < 18:
                    continue
                rate = D('.985') if y==terminal else D('.3') if y<=21 else D('.5') if y<=24 else D('.8')
                total = D(cells['cumulative_addition_d']['amount'])
                if y != terminal:
                    total -= D(cells['annual_addition_d']['amount'])
                expected = D(cells['survival_g']['amount']) + total*rate
                self.assertLessEqual(abs(expected-D(cells['survival_d']['amount'])), D('1.5'), (terminal,y))

    @unittest.skipUnless((ROOT/'review-mapping'/'363.json').exists(), 'local frozen evidence unavailable')
    def test_traffic_rule_against_frozen_observations(self):
        m = json.loads((ROOT/'review-mapping'/'363.json').read_text(encoding='utf8'))
        terms = m['tables'][0]['conditions']
        years = [r['policy_year'] for r in m['published'][0]['rows']]
        case = case_for(['traffic_extra'], years)
        run(363,case,terms,basic=terms['basic_amount'])
        for row in m['published'][0]['rows']:
            self.assertEqual(at(case,row['policy_year'],'traffic_extra')['amount'],row['cells']['traffic_extra']['amount'])


if __name__ == '__main__':
    unittest.main()
