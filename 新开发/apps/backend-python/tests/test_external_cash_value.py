import os
from pathlib import Path
import unittest

from baoxian_api.external_cash_import import prepare

from baoxian_api import external_cash_value as cv


class ExternalCashValueTest(unittest.TestCase):
    def test_verified_domain_and_fit_quality(self):
        definition = {'form': 'F3', 'tables': {'男 趸交': {
            'domain': {'0': [[0, 1]]}, 'unit': '每1000元年交保险费',
            'parameters': {'zero_rows': [0], 'head_rows': [], 'seq': {
                't0': 1, 'C': 1000, 'lam': 1, 'p': 1, 'g': [2]}}}}}
        def lookup(year):
            return cv.lookup(definition, table_key='男 趸交', age=0, year=year)
        self.assertEqual(lookup(1)['value'], 1002)
        self.assertEqual(lookup(0)['quality'], 'external_fit')
        with self.assertRaises(ValueError):
            lookup(2)
        with self.assertRaises(ValueError):
            lookup(True)


    @unittest.skipUnless(os.getenv('CASH_RELEASE_ZIP') and os.getenv('CASH_RELEASE_LAYOUTS'),
                         'requires the external v1.0 archive and audited layouts')
    def test_real_release_decodes_against_each_verified_source_cell(self):
        for case, count, term, official in ((355, 20980, 65, 2823), (363, 30246, 105, 422),
                                             (370, 54372, 105, 474), (382, 3768, 24, 613)):
            with self.subTest(case=case):
                model = prepare(Path(os.environ['CASH_RELEASE_ZIP']),
                                Path(os.environ['CASH_RELEASE_LAYOUTS']) / f'{case}.layout.json', case)
                cells = sum(t['verification']['cells'] for t in model['tables'].values())
                self.assertEqual(cells, count)
                result = cv.lookup(model, table_key=f'现金价值|男|趸交|至{term}周岁', age=0, year=0)
                self.assertLessEqual(abs(result['value']-official), max(2, official*0.005))
                self.assertEqual(result['quality'], 'external_fit')
                with self.assertRaises(ValueError):
                    cv.lookup(model, table_key=f'现金价值|男|趸交|至{term}周岁', age=0, year=term+1)
