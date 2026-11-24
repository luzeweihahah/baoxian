"""嘉享保（2026版）计算规则回归：15 年期、3/5 年交。"""

import unittest
from pathlib import Path

from baoxian_api.calculation import Calculator
from baoxian_api.calculation.models import load_product

RULES = Path(__file__).resolve().parents[1] / "rules" / "JXB-2026"


class JiaxiangbaoCalculationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.calc = Calculator(RULES)

    def inputs(self, sex="male", premium="10000", age=40, years=5):
        return {
            "sex": sex,
            "entry_age": age,
            "payment_years": years,
            "annual_premium": premium,
        }

    # ---------- 基础 ----------
    def test_rules_loaded(self):
        self.assertEqual(self.calc.product["product_code"], "JXB-2026")
        self.assertEqual(len(self.calc.tables["base_amount"]), 172)
        self.assertEqual(len(self.calc.tables["cash_value"]), 2580)
        self.assertEqual(len(self.calc.metrics), 8)

    def test_from_dicts_matches_directory_loader(self):
        product, formulas = load_product(RULES)
        calculator = Calculator.from_dicts(product, formulas, RULES)
        inputs = self.inputs()
        self.assertEqual(calculator.compute("base_amount", inputs), 85400)
        self.assertEqual(calculator.compute("cash_value", inputs, 15), 52500)

    # ---------- 查表与公式 ----------
    def test_base_amount_and_cash_value(self):
        inputs = self.inputs()
        self.assertEqual(self.calc.compute("base_amount", inputs), 85400)
        self.assertEqual(self.calc.compute("cash_value", inputs, 1), 4920)
        self.assertEqual(self.calc.compute("cash_value", inputs, 15), 52500)

    def test_cumulative_premium_caps_at_payment_term(self):
        inputs = self.inputs()
        self.assertEqual(self.calc.compute("cumulative_premium", inputs, 1), 10000)
        self.assertEqual(self.calc.compute("cumulative_premium", inputs, 5), 50000)
        self.assertEqual(self.calc.compute("cumulative_premium", inputs, 15), 50000)

    def test_death_benefit_age_segments(self):
        # 40 岁：第 1 年 160%，第 2 年起 140%
        inputs = self.inputs()
        self.assertEqual(self.calc.compute("death_benefit", inputs, 1), 16000)
        self.assertEqual(self.calc.compute("death_benefit", inputs, 2), 28000)
        # 60 岁：第 1 年 140%，第 2 年满 61 岁起 120%
        older = self.inputs(age=60, years=3)
        self.assertEqual(self.calc.compute("death_benefit", older, 1), 14000)
        self.assertEqual(self.calc.compute("death_benefit", older, 2), 24000)

    def test_accident_and_major_disaster_add_base_multiples(self):
        inputs = self.inputs()
        base = self.calc.compute("base_amount", inputs)
        death = self.calc.compute("death_benefit", inputs, 1)
        self.assertEqual(self.calc.compute("accidental_death_benefit", inputs, 1), death + base * 5)
        self.assertEqual(self.calc.compute("major_disaster_death_benefit", inputs, 1), death + base * 10)

    def test_maturity_benefit(self):
        inputs = self.inputs()
        self.assertEqual(self.calc.compute("maturity_benefit", inputs, 14), 0)
        self.assertEqual(self.calc.compute("maturity_benefit", inputs, 15), 52500)

    def test_surrender_value_equals_cash_value(self):
        inputs = self.inputs()
        for year in (1, 8, 15):
            self.assertEqual(self.calc.compute("surrender_value", inputs, year),
                             self.calc.compute("cash_value", inputs, year))

    def test_coverage_years(self):
        series = self.calc.series("cash_value", self.inputs(age=60, years=3))
        self.assertEqual(len(series), 15)
        self.assertEqual(series[-1][0], 15)

    # ---------- 边界 ----------
    def test_policy_year_beyond_coverage_is_rejected(self):
        with self.assertRaises(ValueError):
            self.calc.compute("cash_value", self.inputs(), 16)

    def test_unsupported_payment_term_is_rejected(self):
        with self.assertRaises(ValueError):
            self.calc.compute("cash_value", self.inputs(years=10))

    def test_entry_age_out_of_range_is_rejected(self):
        with self.assertRaises(ValueError):
            self.calc.compute("cash_value", self.inputs(age=17))
        with self.assertRaises(ValueError):
            self.calc.compute("cash_value", self.inputs(age=61))

    def test_pending_periods_not_registered(self):
        constraints = self.calc.product["constraints"]
        self.assertEqual(constraints["insurance_period"], 15)
        self.assertEqual(constraints["pending_insurance_periods"], [20, 30])
        self.assertNotIn("base_amount_20", self.calc.tables)
        self.assertNotIn("base_amount_30", self.calc.tables)


if __name__ == "__main__":
    unittest.main()
