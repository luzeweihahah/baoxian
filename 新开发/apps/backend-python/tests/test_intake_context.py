import unittest

from baoxian_api.independent_audit.labels import axis, facts
from baoxian_api.independent_audit.source import _edge_gap


class ContextBoundaryTests(unittest.TestCase):
    def test_separate_payment_period_from_insurance_period(self):
        f = facts(['保险期间：10年', '交费期间：3年'])
        self.assertEqual(f['payment_years'], ['3'])
        self.assertEqual(f['duration'], ['10年'])

    def test_age_of_issue_is_not_age_at_first_payout(self):
        for label in ('领取起始年龄为', '起领年龄', '开始领取年龄：'):
            with self.subTest(label=label):
                f = facts(['被保险人40周岁，男性，养老年金'+label+'60周岁，3年交'])
                self.assertEqual(f['age'], ['40'])
                self.assertEqual(f['start_age'], ['60'])
                self.assertEqual(f['payment_years'], ['3'])

    def test_keep_conflicting_declarations(self):
        f = facts(['投保年龄35岁，另一投保年龄40岁，起领年龄55岁，起领年龄60岁，交10年，交费期间：5年'])
        self.assertEqual(f['age'], ['35', '40'])
        self.assertEqual(f['start_age'], ['55', '60'])
        self.assertCountEqual(f['payment_years'], ['5','10'])

    def test_sparse_continuation_requires_corresponding_age_increment(self):
        title = [['保单年度末'], ['保单年度末已达年龄(周岁)']]
        self.assertEqual(axis(title[1]), 'age')
        earlier = dict(rows=[['10','55']], trailing=[])
        self.assertTrue(_edge_gap(earlier, [], [['20','65']], title))
        self.assertFalse(_edge_gap(earlier, [], [['20','64']], title))
        self.assertFalse(_edge_gap(earlier, ['新示例'], [['20','65']], title))

