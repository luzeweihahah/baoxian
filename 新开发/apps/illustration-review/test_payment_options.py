"""交费约束回归，从本目录执行 python -B -m unittest test_payment_options。"""
import json
from pathlib import Path
import unittest

from payment_options import for_product, validate


# 同版基础费率可供试算的年限。部分登记不能据此倒推完整销售范围。
GROUPS = {
    (0, 3, 5): [16, 112],
    (0, 3, 5, 10, 15): [17],
    (0, 3, 5, 10): [20, 162, 163, 167, 213, 214, 215, 220, 262, 264, 268, 363],
    (0, 3, 5, 6, 10): [23, 265, 317],
    (0, 3, 5, 6, 8, 10, 20): [114],
    (20,): [115],
    (0, 3, 5, 6, 8, 10): [122],
    (0,): [164, 411, 412],
    (0, 5, 10, 15, 20, 30): [165],
    (10,): [217],
    (0, 3): [315],
    (3,): [316],
    (5,): [360, 364],
    (0, 3, *range(5, 19)): [415],
}
PIDS = [pid for group in GROUPS.values() for pid in group]


class PaymentOptionTests(unittest.TestCase):
    def rejected(self, pid, **fields):
        with self.assertRaisesRegex(ValueError, '交费|缴费|费率'):
            validate(pid, fields)

    def test_all_products_and_base_terms(self):
        self.assertEqual(len(set(PIDS)), 31)
        for terms, pids in GROUPS.items():
            for pid in pids:
                with self.subTest(product=pid):
                    rows = for_product(pid)
                    self.assertEqual({int(t) for row in rows for t in row['ages']}, set(terms))
                    for row in rows:
                        self.assertFalse(set(row['axes']) & {'rate_role', 'policy_year', 'timing'})
                        for t, ages in row['ages'].items():
                            self.assertEqual(sorted(set(ages)), ages)
                            self.assertTrue(ages)
                            for age in (ages[0], ages[-1]):
                                validate(pid, dict(age=age, **row['axes'], payment_years=int(t),
                                                   payment_mode='single' if t == '0' else 'annual'))
                    for bad in (1, 2, 31):
                        self.rejected(pid, payment_mode='annual', payment_years=bad)

    def test_xinanying_full_native_range(self):
        rows = for_product(112)
        self.assertEqual(len(rows), 4)
        for years in (10, 15):
            for sex, ends in [('male', (60, 57, 55)), ('female', (55, 52, 50))]:
                axes = dict(sex=sex, coverage_years=years)
                row, = [r for r in rows if r['axes'] == axes]
                self.assertEqual(row['ages'], {str(t): list(range(18, end + 1))
                                               for t, end in zip((0, 3, 5), ends)})
                for t, end in zip((0, 3, 5), ends):
                    fields = dict(**axes, payment_mode='annual' if t else 'single', payment_years=t)
                    validate(112, dict(**fields, age=end))
                    self.rejected(112, **fields, age=end + 1)
                    self.rejected(112, **fields, age=17)
        with self.assertRaisesRegex(ValueError, '一次性交清.*3年交.*5年交'):
            validate(112, {'payment_years': 2})

    def test_missing_selectors_and_missing_years(self):
        validate(112, {})
        validate(112, {'payment_mode': 'annual', 'age': 60})
        validate(112, {'payment_mode': 'annual', 'payment_years': None})
        validate(112, {'payment_years': '5', 'scenario_axes': {'unexpected': True}})
        validate(112, {'payment_years': 3, 'coverage_years': 99})
        validate(265, {'payment_years': 5})
        validate(115, {'payment_years': 20})
        validate(112, {'payment_mode': 'single', 'payment_years': 1})
        self.rejected(112, payment_mode='annual', payment_years=0)
        self.rejected(112, payment_mode='single', payment_years=3)
        self.rejected(112, payment_mode='monthly')
        for bad in (-1, True, False, 3.1, '5.3', 'xyz'):
            self.rejected(112, payment_years=bad)

    def test_product_specific_axes_and_age(self):
        self.rejected(315, coverage_years=8, payment_mode='single')
        validate(315, dict(coverage_years=6, payment_mode='single'))
        self.rejected(316, payment_mode='single')
        self.rejected(411, payment_mode='annual', payment_years=3)
        self.rejected(122, age=69, sex='male', coverage_years=31, payment_years=10)
        validate(122, dict(age=69, sex='male', coverage_years=15, payment_years=10))
        self.rejected(114, age=33, sex='male', coverage_years=27, payment_years=20)
        validate(114, dict(age=33, sex='male', coverage_years=32, payment_years=20))
        self.rejected(165, age=60, sex='female', payment_years=15,
                      scenario_axes={'optional_disability': True})
        validate(165, dict(age=60, sex='female', payment_years=15,
                           scenario_axes={'optional_disability': False}))
        self.rejected(264, age=61, sex='male', payment_years=10)

    def test_to_age18_and_fixed_years_are_distinct(self):
        valid = dict(age=4, sex='male', payment_years=14)
        validate(415, dict(**valid, scenario_axes={'payment_term_kind':'to_age18'}))
        self.rejected(415, **valid, scenario_axes={'payment_term_kind':'fixed_years'})
        self.rejected(415, age=5, payment_years=14, scenario_axes={'payment_term_kind':'to_age18'})
        validate(415, dict(age=10, payment_years=8, scenario_axes={'payment_term_kind':'fixed_years'}))
        validate(415, dict(age=10, payment_years=8, scenario_axes={'payment_term_kind':'to_age18'}))

    def test_missing_rates_and_row_isolation(self):
        for pid in (115, 217, 360, 364):
            with self.assertRaisesRegex(ValueError, '仅覆盖部分'):
                validate(pid, {'payment_years': 3})
        rows = for_product(112)
        rows[0]['ages']['0'].clear()
        self.assertTrue(for_product(112)[0]['ages']['0'])
        self.assertEqual(for_product(99999), [])
        validate(99999, {'payment_years': 2})

    def test_available_review_cases(self):
        root = Path(__file__).resolve().parents[2] / '.runtime/illustration-review/data'
        if not root.is_dir():
            self.skipTest('本机没有可核验的冻结演示案')
        count = 0
        for pid in PIDS:
            data = json.loads((root / f'{pid}.json').read_text(encoding='utf-8-sig'))
            for scenario in data['scenarios']:
                with self.subTest(product=pid):
                    validate(pid, scenario['conditions'])
                count += 1
        self.assertGreaterEqual(count, 31)


if __name__ == '__main__':
    unittest.main()
