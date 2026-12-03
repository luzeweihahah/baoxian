"""Opt-in read-only verification of the four audited catalog records on a running API."""
from decimal import Decimal
import os
import unittest
import httpx


@unittest.skipUnless(os.getenv('ILLUSTRATION_TEST_API'), 'requires the four audited records and running API')
class IllustrationLiveTests(unittest.TestCase):
    def calculate(self, pid, term=3, **amount):
        response = httpx.post(f"{os.environ['ILLUSTRATION_TEST_API']}/api/products/{pid}/illustration",
                              headers={'Authorization': 'Bearer ' + os.environ['ILLUSTRATION_TEST_TOKEN']},
                              json=dict(age=0, sex='male', payment_years=term, **amount), timeout=30)
        response.raise_for_status()
        data = response.json()
        self.assertEqual(len(data['rate_source']['source_sha256']), 64)
        return data, {r['source_year']:r for r in data['rows']}

    def test_monthly_through_month_before_maturity(self):
        data, rows = self.calculate(1, basic_amount='10000')
        self.assertEqual(Decimal(data['annual_premium']), 23560)
        self.assertEqual([e['month'] for e in rows[5]['events']], [60])
        self.assertEqual(Decimal(rows[5]['benefit']), 100)
        self.assertEqual(Decimal(rows[6]['benefit']), 1200)
        self.assertEqual(Decimal(rows[65]['benefit']), Decimal('85209.20'))
        self.assertEqual(Decimal(rows[65]['events'][-1]['amount']), Decimal('84109.20'))

    def test_annuity_special_and_maturity(self):
        data, rows = self.calculate(2, annual_premium='1000')
        self.assertEqual(Decimal(data['basic_amount']), Decimal('3106.4'))
        for year, expected in [(5,0),(6,'37.5'),(10,'115.5'),(105,'3143.9')]:
            self.assertEqual(Decimal(rows[year]['benefit']), Decimal(expected))

    def test_age_boundary_and_unresolved_maturity(self):
        _, rows = self.calculate(3, annual_premium='1000')
        self.assertEqual(Decimal(rows[64]['benefit']), Decimal('41.72'))
        self.assertEqual(Decimal(rows[65]['benefit']), Decimal('83.44'))
        self.assertIsNone(rows[105]['benefit'])
        self.assertTrue(all(event['gap'] for event in rows[105]['events']))
        _, single = self.calculate(3, term=1, annual_premium='1000')
        self.assertIn(Decimal(1000), [Decimal(e['amount']) for e in single[105]['events'] if e['amount']])

    def test_education_and_external_source_zero(self):
        _, rows = self.calculate(4, annual_premium='1000')
        self.assertEqual(Decimal(rows[17]['benefit']), 0)
        self.assertEqual([Decimal(rows[y]['benefit']) for y in range(18,25)], [Decimal('535.42')]*7)
        self.assertEqual(Decimal(rows[24]['cumulative_benefit']), Decimal('3747.94'))
        _, single = self.calculate(4, term=1, annual_premium='2000', table_key='现金价值|男|趸交|至24周岁')
        self.assertEqual(single[0]['quality'], 'external_fit')
        self.assertIsNone(single[0]['cash_value'])
        self.assertLess(abs(Decimal(single[0]['source_value']) - Decimal(613)), Decimal(2))
