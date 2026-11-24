"""计算接口：鉴权、产品清单与测算结果。"""

import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from baoxian_api.app import create_app


class CalculationApiTests(unittest.TestCase):
    def setUp(self):
        # 固定走 rules/ 回退路径，避免本机 DATABASE_URL 影响断言
        env = patch.dict(os.environ, {"DATABASE_URL": ""}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(create_app(internal_api_token="test-token"))
        self.auth = {"Authorization": "Bearer test-token"}

    def test_requires_internal_token(self):
        response = self.client.get("/api/calculation/products")
        self.assertEqual(response.status_code, 401)

    def test_lists_rule_products(self):
        response = self.client.get("/api/calculation/products", headers=self.auth)
        self.assertEqual(response.status_code, 200)
        codes = [item["product_code"] for item in response.json()["items"]]
        self.assertIn("RX-ZXB-2025", codes)

    def test_product_detail_exposes_metrics(self):
        response = self.client.get("/api/calculation/products/RX-ZXB-2025", headers=self.auth)
        self.assertEqual(response.status_code, 200)
        codes = [item["code"] for item in response.json()["metrics"]]
        self.assertEqual(codes[0], "base_amount")
        self.assertIn("cash_value", codes)

    def test_quote_matches_official_demo(self):
        body = {
            "product_code": "RX-ZXB-2025",
            "sex": "male",
            "entry_age": 40,
            "payment_years": 10,
            "annual_premium": "82070",
        }
        response = self.client.post("/api/calculation/quote", json=body, headers=self.auth)
        self.assertEqual(response.status_code, 200)
        data = response.json()

        cash = {row["policy_year"]: row["value"] for row in data["metrics"]["cash_value"]}
        self.assertEqual(cash[1], "29310")
        self.assertEqual(cash[20], "545120")
        self.assertEqual(cash[40], "800000")
        self.assertEqual(len(cash), 40)
        self.assertEqual(data["verification"]["matched"], 26)

    def test_quote_xyxb_with_insurance_period(self):
        body = {
            "product_code": "XYXB-2025",
            "sex": "male",
            "entry_age": 40,
            "payment_years": 10,
            "insurance_period": 60,
            "annual_premium": "14112",
        }
        response = self.client.post("/api/calculation/quote", json=body, headers=self.auth)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        cash = {row["policy_year"]: row["value"] for row in data["metrics"]["cash_value"]}
        self.assertEqual(cash[1], "5685")
        self.assertEqual(cash[20], "171120")
        self.assertEqual(len(cash), 20)
        self.assertEqual(data["verification"]["status"], "passed")

    def test_quote_rejects_unsupported_payment_term(self):
        body = {
            "product_code": "RX-ZXB-2025",
            "sex": "male",
            "entry_age": 40,
            "payment_years": 2,
            "annual_premium": "82070",
        }
        response = self.client.post("/api/calculation/quote", json=body, headers=self.auth)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["code"], "quote_rejected")

    def test_unknown_product_returns_404(self):
        response = self.client.get("/api/calculation/products/NOT-EXIST", headers=self.auth)
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
