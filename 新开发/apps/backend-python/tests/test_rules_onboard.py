"""规则接入工具的单元测试：抽取、模板、审批闸门。"""

import json
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

from baoxian_api.rules_onboard import extract, store, templates, workflow

ROOT = Path(__file__).resolve().parents[1]
TEST_DIR = ROOT / "rules" / "_test_rules_onboard"


class ExtractTests(unittest.TestCase):
    def test_period_and_pay(self):
        self.assertEqual(extract.period_from_text("（保险期间15年，每10000元）"), 15)
        self.assertEqual(extract.period_from_text("保险期间：至60周岁"), 60)
        self.assertEqual(extract.pay_from_label("一次性交付"), 1)
        self.assertEqual(extract.pay_from_label("20年交"), 20)

    def test_basis(self):
        self.assertEqual(extract.detect_basis("每10000元基本保险金额"),
                         {"amount": 10000, "kind": "sum_assured"})
        self.assertEqual(extract.detect_basis("每年交1000元保险费"),
                         {"amount": 1000, "kind": "premium"})


class TemplateTests(unittest.TestCase):
    def spec(self):
        return {
            "product_id": 1,
            "rule_key": "TST-1",
            "product_name": "测试产品",
            "company": "测试公司",
            "profile": "endowment_sum_assured",
            "period_input": True,
            "periods": {"15": {"years": 15}},
            "payment_years": [1, 3],
            "entry_age": {"min": 0, "max": 60},
            "rate_basis": {"amount": 10000, "kind": "sum_assured"},
            "cash_basis": {"amount": 10000, "kind": "sum_assured"},
            "formula_params": {
                "death": {"bands": [{"lt": 18, "mode": "max_cum_cv"},
                                    {"lt": 41, "rate": "1.6"}],
                          "otherwise": "1.2", "max_with_cv": True},
                "maturity": {"type": "base_plus_cum"},
                "waiting_period_days": 180,
            },
        }

    def test_product_and_formulas(self):
        product = templates.build_product(self.spec(), {(15, "male", 0, 1): 100},
                                          {(15, "male", 1, 0, 1): 100})
        self.assertEqual(product["product_code"], "TST-1")
        self.assertEqual(product["inputs"]["insurance_period"]["options"], [15])
        formulas = templates.build_formulas(self.spec())
        self.assertEqual(set(formulas["metrics"]),
                         {"base_amount", "cash_value", "cumulative_premium",
                          "death_benefit", "maturity_benefit", "surrender_value"})

    def test_unknown_profile_rejected(self):
        spec = self.spec()
        spec["profile"] = "unknown"
        with self.assertRaises(ValueError):
            templates.build_formulas(spec)

    def test_premium_profile_fixed_period(self):
        spec = self.spec()
        spec["profile"] = "endowment_premium"
        spec["period_input"] = False
        spec["fixed_period"] = 15
        spec["formula_params"]["death"]["max_with_cv"] = False
        spec["formula_params"]["maturity"] = {"type": "cum_times_rate", "rate": "1.05"}
        product = templates.build_product(spec, {("male", 18, 3): 100},
                                          {("male", 3, 18, 1): 100})
        self.assertNotIn("insurance_period", product["inputs"])
        self.assertEqual(product["constraints"]["insurance_period"], 15)
        formulas = templates.build_formulas(spec)
        self.assertEqual(len(formulas["metrics"]), 6)

    def test_survival_benefit_metric(self):
        spec = self.spec()
        spec["formula_params"]["survival"] = {
            "start_year": 6, "rate_by_period": {"15": "0.01"}, "default_rate": "0.02"}
        formulas = templates.build_formulas(spec)
        self.assertIn("annual_survival_benefit", formulas["metrics"])


class ApprovalGateTests(unittest.TestCase):
    def setUp(self):
        self.dir = TEST_DIR
        if self.dir.exists():
            shutil.rmtree(self.dir)
        (self.dir / "tables").mkdir(parents=True)
        (self.dir / "tables" / "x.csv").write_text("a,value\n1,1\n", encoding="utf-8")
        product = {
            "product_id": 1,
            "product_code": "TST-1",
            "product_name": "测试产品",
            "company": "",
            "currency": "CNY",
            "version": 1,
            "status": "review",
            "sources": [],
            "inputs": {"sex": {"type": "enum", "options": ["male"]},
                       "entry_age": {"type": "integer", "min": 0, "max": 60},
                       "payment_years": {"type": "enum", "options": [1]},
                       "annual_premium": {"type": "money", "min_exclusive": 0}},
            "constraints": {"insurance_period": 15},
            "tables": {"x": {"file": "tables/x.csv", "axes": ["a"],
                             "value_column": "value", "rows": 1}},
        }
        formulas = {"product_code": "TST-1", "version": 1, "dsl": "formula-dsl-v1",
                    "metrics": {"base_amount": {"title": "基本保额", "unit": "CNY",
                                                "mode": "expression", "expr": {"num": 1}}}}
        (self.dir / "product.json").write_text(json.dumps(product), encoding="utf-8")
        (self.dir / "formulas.json").write_text(json.dumps(formulas), encoding="utf-8")
        (self.dir / "verification.json").write_text(
            json.dumps({"summary": {"status": "passed"}}), encoding="utf-8")
        (self.dir / "issues.json").write_text("[]", encoding="utf-8")

    def tearDown(self):
        if self.dir.exists():
            shutil.rmtree(self.dir)

    def test_commit_requires_approval(self):
        with patch.dict("os.environ", {"DATABASE_URL": ""}):
            with self.assertRaises(ValueError):
                store.commit(self.dir, 1, dry_run=True)

    def test_approve_then_dry_run(self):
        with patch.dict("os.environ", {"DATABASE_URL": ""}):
            approval = store.approve(self.dir, "tester", "ok")
            self.assertEqual(approval["reviewer"], "tester")
            result = store.commit(self.dir, 1, dry_run=True)
            self.assertTrue(result["dry_run"])
            self.assertEqual(result["product_id"], 1)

    def test_modified_after_approval_rejected(self):
        with patch.dict("os.environ", {"DATABASE_URL": ""}):
            store.approve(self.dir, "tester")
            (self.dir / "formulas.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                store.commit(self.dir, 1, dry_run=True)


if __name__ == "__main__":
    unittest.main()
