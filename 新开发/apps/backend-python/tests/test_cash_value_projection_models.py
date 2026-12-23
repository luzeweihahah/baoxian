"""Regression checks against the models shipped on the cash-value branch."""

from decimal import Decimal
import json
from pathlib import Path
import unittest

from baoxian_api.cash_value_projection import _policy, _years


MODELS = Path(__file__).resolve().parents[3] / 'models' / 'cash-value'


def load(product_id):
    data = json.loads((MODELS / f'product-{product_id}.json').read_text(encoding='utf-8'))
    formula = next(item for item in data['formulas'] if item['definition'].get('kind') == 'cash_value_model')
    return data, formula


def raw_values(formula, table):
    grid = next(item['entry']['grid'] for item in formula['evidence_pages']
                if item.get('entry') and item['entry'].get('table_id') == table['table_id'] and item['entry'].get('grid'))
    ages = [int(cell[0]) for cell in grid[0][1:]]
    result = {}
    for row in range(1, len(grid)):
        year = int(grid[row][0][0])
        for column, age in enumerate(ages, 1):
            text = grid[row][column][0]
            if isinstance(text, str) and text.replace('.', '', 1).isdigit():
                result[f'{age},{year}'] = text
    return result


class ShippedCashValueModelsTest(unittest.TestCase):
    def test_all_models_have_valid_policies_and_nodes_inside_observed_domains(self):
        files = sorted(MODELS.glob('product-*.json'), key=lambda path: int(path.stem.split('-')[1]))
        self.assertEqual(len(files), 25)
        for path in files:
            data = json.loads(path.read_text(encoding='utf-8'))
            model = next(item for item in data['formulas'] if item['definition'].get('kind') == 'cash_value_model')
            for key, table in model['definition']['tables'].items():
                _policy(table['parameters'])  # raises on invalid/typo policy values
                for year, curve in _years(table['parameters']):
                    self.assertEqual(len(curve['ages']), len(curve['values']), (path.name, key, year))
                    self.assertEqual(curve['ages'], sorted(set(curve['ages'])), (path.name, key, year))
                    ranges = table['domain'].get(str(curve['ages'][0]), [])
                    self.assertTrue(any(lo <= year <= hi for lo, hi in ranges), (path.name, key, year))

    def test_repaired_tables_equal_every_numeric_cell_in_cited_source_grid(self):
        cases = ((148, lambda key: '男' in key and '趸交' in key and '105年' in key),
                 (198, lambda key: True),
                 (882, lambda key: '男' in key and '10年交' in key and '至75周岁' in key))
        for product_id, select in cases:
            with self.subTest(product_id=product_id):
                _, formula = load(product_id)
                key, = [key for key in formula['definition']['tables'] if select(key)]
                table = formula['definition']['tables'][key]
                source = raw_values(formula, table)
                stored = {f"{age},{year}": str(value)
                          for year, curve in _years(table['parameters'])
                          for age, value in zip(curve['ages'], curve['values'])}
                self.assertEqual(stored, source)
                self.assertEqual(sum(sum(b - a + 1 for a, b in ranges)
                                     for ranges in table['domain'].values()), len(source))
                for coordinate, cell in table['original_cells'].items():
                    self.assertEqual(str(cell['value']), source[coordinate])


if __name__ == '__main__':
    unittest.main()
