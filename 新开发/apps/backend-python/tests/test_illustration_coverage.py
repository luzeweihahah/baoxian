import unittest
from copy import deepcopy

from baoxian_api.illustration import read_external
from baoxian_api.illustration_coverage import illustration_conditions
from baoxian_api.insurance_conversation import ConversationTools
from test_cash_value_model import sample


class Products:
    def list(self, **filters):
        rows = [
            dict(id=9, companyId=1, name='在售产品', companyName='甲公司', salesStatus='on_sale'),
            dict(id=8, companyId=2, name='试算样本', companyName='乙公司', salesStatus='off_sale',
                 confirmedSalesStatus='on_sale'),
            dict(id=7, companyId=1, name='停售产品', companyName='甲公司', salesStatus='off_sale'),
        ]
        return [row for row in rows if all(row[field] == value for field, value in
                [('companyId' if k == 'company_id' else 'id', v) for k, v in filters.items()])]

    def illustration_candidate_ids(self):
        return {8}


class IllustrationCoverageTest(unittest.TestCase):
    def test_agent_tool_counts_before_paging_and_preserves_selected_product(self):
        _, _, snapshot = sample()
        reads = []

        def read(product_id):
            reads.append(product_id)
            return snapshot

        tools = ConversationTools(Products(), read, read_external, 7, {'age': 40})
        handler = next(tool['handler'] for tool in tools.definitions()
                       if tool['schema']['name'] == 'get_insurance_product_coverage')
        summary = handler({})
        self.assertEqual((summary['product_count'], summary['company_count'], summary['illustration_count']), (3, 2, 1))
        self.assertEqual(summary['sales_status_counts'], {'on_sale': 2, 'off_sale': 1})
        self.assertEqual([c['illustration_count'] for c in summary['companies']], [0, 1])
        available = summary['items'][0]['conditions'][0]
        self.assertEqual(available['ages'], [21])
        self.assertEqual(available['conditions'], {'sex': 'male', 'payment_years': 3, 'payment_mode': 'annual'})
        self.assertEqual(available['policy_year_ranges'], [[1, 3], [5, 5]])
        self.assertEqual(reads, [8])
        self.assertEqual((tools.product_id, tools.conditions), (7, {'age': 40}))

        first = handler({'view': 'catalog', 'company_id': 1, 'limit': 1})
        self.assertEqual((first['product_count'], first['next_offset']), (2, 1))
        self.assertEqual(first['items'][0]['product_id'], 9)
        last = handler({'view': 'catalog', 'company_id': 1, 'limit': 1, 'offset': 1})
        self.assertEqual(last['items'][0]['product_id'], 7)
        self.assertIsNone(last['next_offset'])
        self.assertIn('error', handler({'limit': 200}))
        self.assertEqual(reads, [8])

    def test_coverage_excludes_wrong_rate_coordinates_and_unread_evidence(self):
        _, _, snapshot = sample()
        extra_rate = deepcopy(snapshot['rates'][0])
        extra_rate['artifact_id'] = 11
        snapshot['rates'].append(extra_rate)
        self.assertTrue(illustration_conditions(8, snapshot, read_external))

        extra_rate['artifact_id'] = 10
        self.assertEqual(illustration_conditions(8, snapshot, read_external), [])

        snapshot['rates'].pop()
        rate_conditions = snapshot['rates'][0]['result']['segments'][0]['conditions']
        rate_conditions['age'] = 40
        self.assertEqual(illustration_conditions(8, snapshot, read_external), [])

        rate_conditions['age'] = 21
        snapshot['formulas'][0]['evidence_pages'][0]['status'] = 'unavailable'
        self.assertEqual(illustration_conditions(8, snapshot, read_external), [])
