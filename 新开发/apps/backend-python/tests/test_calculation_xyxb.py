"""鑫耀相伴（2025版）计算规则回归。"""

import unittest
from fractions import Fraction
from pathlib import Path

from baoxian_api.calculation import Calculator
from baoxian_api.calculation.models import load_product

RULES = Path(__file__).resolve().parents[1] / "rules" / "XYXB-2025"


class XinyaoCalculationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.calc = Calculator(RULES)

    def inputs(self, sex="male", premium="14112", age=40, years=10, period=60):
        return {
            "sex": sex,
            "entry_age": age,
            "payment_years": years,
            "insurance_period": period,
            "annual_premium": premium,
        }

    # ---------- 基础 ----------
    def test_rules_loaded(self):
        self.assertEqual(self.calc.product["product_code"], "XYXB-2025")
        self.assertEqual(len(self.calc.tables["premium_rate"]), 4515)
        self.assertEqual(len(self.calc.tables["cash_value"]), 150915)
        self.assertEqual(len(self.calc.metrics), 6)

    def test_from_dicts_matches_directory_loader(self):
        product, formulas = load_product(RULES)
        calculator = Calculator.from_dicts(product, formulas, RULES)
        inputs = self.inputs()
        self.assertEqual(calculator.compute("base_amount", inputs), 30000)
        self.assertEqual(calculator.compute("cash_value", inputs, 20), 171120)

    # ---------- 官方演示 ----------
    def test_official_demo(self):
        inputs = self.inputs()
        self.assertEqual(self.calc.compute("base_amount", inputs), 30000)
        self.assertEqual(self.calc.compute("cash_value", inputs, 1), 5685)
        self.assertEqual(self.calc.compute("cash_value", inputs, 20), 171120)
        self.assertEqual(self.calc.compute("death_benefit", inputs, 1),
                         Fraction("22579.2"))
        self.assertEqual(self.calc.compute("maturity_benefit", inputs, 19), 0)
        self.assertEqual(self.calc.compute("maturity_benefit", inputs, 20), 171120)

    # ---------- 期间与年龄分段 ----------
    def test_dynamic_policy_year_limit(self):
        self.assertEqual(self.calc.max_policy_year(self.inputs(period=15, age=40)), 15)
        self.assertEqual(self.calc.max_policy_year(self.inputs(period=60, age=40)), 20)
        self.assertEqual(self.calc.max_policy_year(self.inputs(period=80, age=60)), 20)
        self.assertEqual(self.calc.max_policy_year(self.inputs(period=70, age=0)), 70)

    def test_death_benefit_before_and_after_18(self):
        inputs = self.inputs(sex="female", premium="44501", age=4, years=1, period=15)
        self.assertEqual(self.calc.compute("cash_value", inputs, 14), 52407)
        self.assertEqual(self.calc.compute("death_benefit", inputs, 14), 52407)
        self.assertEqual(self.calc.compute("death_benefit", inputs, 15),
                         Fraction("71201.6"))

    def test_cumulative_premium_caps_at_payment_term(self):
        inputs = self.inputs()
        self.assertEqual(self.calc.compute("cumulative_premium", inputs, 1), 14112)
        self.assertEqual(self.calc.compute("cumulative_premium", inputs, 10), 141120)
        self.assertEqual(self.calc.compute("cumulative_premium", inputs, 20), 141120)

    def test_surrender_value_equals_cash_value(self):
        inputs = self.inputs()
        for year in (1, 10, 20):
            self.assertEqual(self.calc.compute("surrender_value", inputs, year),
                             self.calc.compute("cash_value", inputs, year))

    # ---------- 边界 ----------
    def test_policy_year_beyond_period_is_rejected(self):
        with self.assertRaises(ValueError):
            self.calc.compute("cash_value", self.inputs(), 21)

    def test_unsupported_period_is_rejected(self):
        with self.assertRaises(ValueError):
            self.calc.compute("cash_value", self.inputs(period=25))

    def test_unsupported_payment_term_is_rejected(self):
        with self.assertRaises(ValueError):
            self.calc.compute("cash_value", self.inputs(years=2))

    def test_entry_age_out_of_range_is_rejected(self):
        with self.assertRaises(ValueError):
            self.calc.compute("cash_value", self.inputs(age=69))


if __name__ == "__main__":
    unittest.main()
