"""瑞鑫（尊享版）计算规则回归：与官网利益演示逐点对拍。"""

import unittest
from pathlib import Path

from baoxian_api.calculation import Calculator
from baoxian_api.calculation.models import load_product

RULES = Path(__file__).resolve().parents[1] / "rules" / "RX-ZXB-2025"

# 官网《产品说明书》利益演示：基本保额 100,000 元，退保金（现金价值）
OFFICIAL_CASH_VALUE = {
    "male": {1: 29310, 2: 67750, 3: 113420, 4: 164230, 5: 208430, 6: 255060,
             7: 304210, 8: 355990, 9: 410510, 10: 467860, 20: 545120,
             30: 647890, 40: 800000},
    "female": {1: 28430, 2: 65740, 3: 110090, 4: 159460, 5: 202150, 6: 247230,
               7: 294800, 8: 344950, 9: 397810, 10: 453480, 20: 531380,
               30: 639390, 40: 800000},
}
OFFICIAL_PREMIUM = {"male": 82070, "female": 81260}


class RuixinCalculationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.calc = Calculator(RULES)

    def inputs(self, sex="male", premium=None, age=40, years=10):
        return {
            "sex": sex,
            "entry_age": age,
            "payment_years": years,
            "annual_premium": premium if premium is not None else OFFICIAL_PREMIUM[sex],
        }

    # ---------- 基础 ----------
    def test_rules_loaded(self):
        self.assertEqual(self.calc.product["product_code"], "RX-ZXB-2025")
        self.assertEqual(len(self.calc.tables["cash_value"]), 40010)
        self.assertEqual(len(self.calc.tables["premium_rate"]), 749)
        self.assertEqual(len(self.calc.metrics), 7)

    def test_from_dicts_matches_directory_loader(self):
        # 数据库读出的 product/formulas 字典走同一条构造路径
        product, formulas = load_product(RULES)
        calculator = Calculator.from_dicts(product, formulas, RULES)
        inputs = self.inputs()
        self.assertEqual(calculator.compute("cash_value", inputs, 20), 545120)
        self.assertEqual(calculator.compute("death_benefit", inputs, 1), 82070)

    def test_premium_derives_base_amount(self):
        for sex, premium in OFFICIAL_PREMIUM.items():
            self.assertEqual(
                self.calc.compute("base_amount", self.inputs(sex, premium)), 100000,
                f"{sex} 保费 {premium} 应反推基本保额 100000")

    # ---------- 与官网演示对拍（26 点）----------
    def test_cash_value_matches_official(self):
        checked = 0
        for sex in OFFICIAL_CASH_VALUE:
            inputs = self.inputs(sex)
            for year, expected in OFFICIAL_CASH_VALUE[sex].items():
                actual = self.calc.compute("cash_value", inputs, year)
                self.assertEqual(actual, expected, f"{sex} 第{year}年现金价值")
                checked += 1
        self.assertEqual(checked, 26)

    # ---------- 条款侧结构断言 ----------
    def test_coverage_years(self):
        # 不同交费期的可投保年龄上限不同，这里按费率表覆盖情况取组合
        for age, years in ((0, 1), (30, 10), (40, 10), (60, 1)):
            series = self.calc.series("cash_value", self.inputs(age=age, years=years))
            self.assertEqual(len(series), 80 - age)
            self.assertEqual(series[-1][0], 80 - age)

    def test_maturity_benefit_is_eight_times_base(self):
        for age, years in ((0, 1), (40, 10), (60, 1)):
            inputs = self.inputs(age=age, years=years)
            base = self.calc.compute("base_amount", inputs)
            last = 80 - age
            self.assertEqual(self.calc.compute("maturity_benefit", inputs, last), base * 8)
            self.assertEqual(self.calc.compute("maturity_benefit", inputs, last - 1), 0)

    def test_annuity_starts_year_five_and_stops_before_maturity(self):
        inputs = self.inputs(age=40)
        self.assertEqual(self.calc.compute("annual_annuity", inputs, 4), 0)
        self.assertEqual(self.calc.compute("annual_annuity", inputs, 5), 10000)
        self.assertEqual(self.calc.compute("annual_annuity", inputs, 39), 10000)
        self.assertEqual(self.calc.compute("annual_annuity", inputs, 40), 0)

    def test_cumulative_premium_caps_at_payment_term(self):
        inputs = self.inputs()
        self.assertEqual(self.calc.compute("cumulative_premium", inputs, 1), 82070)
        self.assertEqual(self.calc.compute("cumulative_premium", inputs, 10), 820700)
        self.assertEqual(self.calc.compute("cumulative_premium", inputs, 20), 820700)

    def test_death_benefit_is_max_of_premium_and_cash_value(self):
        inputs = self.inputs()
        self.assertEqual(self.calc.compute("death_benefit", inputs, 1), 82070)
        self.assertEqual(self.calc.compute("death_benefit", inputs, 20), 820700)
        self.assertEqual(self.calc.compute("death_benefit", inputs, 40), 820700)

    def test_surrender_value_equals_cash_value(self):
        inputs = self.inputs()
        for year in (1, 10, 40):
            self.assertEqual(self.calc.compute("surrender_value", inputs, year),
                             self.calc.compute("cash_value", inputs, year))

    # ---------- 边界 ----------
    def test_policy_year_beyond_coverage_is_rejected(self):
        with self.assertRaises(ValueError):
            self.calc.compute("cash_value", self.inputs(age=40), 41)

    def test_unsupported_payment_term_is_rejected(self):
        with self.assertRaises(ValueError):
            self.calc.compute("cash_value", self.inputs(years=2))

    def test_entry_age_out_of_range_is_rejected(self):
        with self.assertRaises(ValueError):
            self.calc.compute("cash_value", self.inputs(age=61))

    def test_missing_rate_for_age_is_reported(self):
        # 费率表里 10 年交只到 48 岁
        with self.assertRaises((KeyError, ValueError)):
            self.calc.compute("base_amount", self.inputs(age=49))


if __name__ == "__main__":
    unittest.main()
