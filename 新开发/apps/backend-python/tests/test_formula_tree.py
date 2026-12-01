import unittest

from baoxian_api.formula_tree import build_formula_tree


def rule(i, key, *dependencies):
    return {'id': i, 'product_id': 8, 'document_id': 2, 'title': key, 'review_status': 'supported',
            'definition': {'result_key': key, 'dependencies': list(dependencies)}}


def link(key):
    return {'kind': 'formula', 'result_key': key}


class FormulaTreeTests(unittest.TestCase):
    def test_shared_lookup_and_policy_input(self):
        cash = rule(3, 'cash')
        ref = {'artifact_id': 4, 'segment': 'a', 'payload_sha256': 'abc'}
        cash['definition']['numeric_artifacts'] = [ref]
        cash['numeric_artifact_readback'] = [{**ref, 'status': 'read'}]
        rows = [rule(1, 'death', link('cash'), {'kind': 'policy_input', 'name': 'annual premium'}),
                rule(2, 'surrender', link('cash')), cash]
        tree = build_formula_tree(8, rows)
        self.assertEqual(tree['roots'], [1, 2])
        self.assertTrue(tree['dependencies_resolved'])
        self.assertEqual(tree['nodes'][1]['dependencies'][0]['formula_id'], 3)
        cash['numeric_artifact_readback'][0]['payload_sha256'] = 'other'
        tree = build_formula_tree(8, rows)
        self.assertIn('incomplete_dependency', tree['nodes'][0]['issues'])
        self.assertIn('table_unavailable', tree['nodes'][2]['issues'])

    def test_cycle_missing_ambiguous_and_historical(self):
        rows = [rule(1, 'a', link('b')), rule(2, 'b', link('a')), rule(3, 'same'), rule(4, 'same'),
                rule(5, 'c', link('absent'), link('same')), rule(6, 'old')]
        rows[-1]['definition'] = {'version': 1}
        tree = build_formula_tree(8, rows)
        self.assertFalse(tree['dependencies_resolved'])
        self.assertIn('cycle_in_dependency_chain', tree['nodes'][0]['issues'])
        self.assertEqual(tree['nodes'][4]['issues'], ['missing_formula', 'ambiguous_formula'])
        self.assertIn('dependency_inventory_missing', tree['nodes'][-1]['issues'])
        with self.assertRaisesRegex(ValueError, 'product_mismatch'):
            build_formula_tree(9, rows)
