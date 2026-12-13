"""Regression tests for a single, source-bound accumulation basis."""
import unittest
from decimal import Decimal as D
from rate_basis import infer, columns, OUT, read

def derive(rows):
    return infer([('A',('annual','balance'),{y:(D(f),D(b),5) for y,f,b in rows})])

class RateTests(unittest.TestCase):
    def test_annual_flows_alone_are_not_balances(self):
        self.assertIsNone(columns({1:'当年度现金红利',2:'累计现金红利'}))
        self.assertIsNone(columns({1:'当年度现金红利',2:'累积交清增额保额'}))
        self.assertIsNone(columns({1:'年度红利',2:'累积红利/保证利益'}))
        self.assertEqual(columns({1:'年度红利/红利利益',2:'累积红利/红利利益'}),(1,2))

    def test_joint_fit_and_no_compression_of_missing_years(self):
        x=derive([(1,4000,4000),(2,4000,8070),(4,4000,17500)])
        self.assertEqual(x['rate'],1.75)
        self.assertEqual(len(x['pairs']),1)
        self.assertIsNone(derive([(1,4000,4000),(3,4000,8080)])['rate'])

    def test_zero_ambiguous_and_inconsistent(self):
        self.assertIsNone(derive([(1,0,0),(2,50,50)])['rate'])
        self.assertIsNone(derive([(1,10,10),(2,10,20)])['rate'])
        self.assertIsNone(derive([(1,4000,4000),(2,4000,8070),(3,4000,13000)])['rate'])

    def test_binding_to_source(self):
        evidence=read(OUT/'evidence.json')
        self.assertEqual(len(evidence),32)
        self.assertEqual(evidence['16']['rateMode'],'unsupported')
        for record in evidence.values():
            if record['rateMode']=='unsupported':continue
            self.assertTrue(record['brochureSupport'] or record['termsSupport'])
            if record['rateMode']=='implied':
                self.assertLessEqual(record['lowPct'],record['rate'])
                self.assertLessEqual(record['rate'],record['highPct'])
                for obs in record['pairs']:
                    expected=obs['prior']*(1+record['rate']/100)+obs['flow']
                    self.assertLessEqual(abs(obs['balance']-expected),1.5+record['rate']/200)

if __name__=='__main__':unittest.main()
