import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from baoxian_api import formula_workflow
from baoxian_api.agent_runtime.formula_extraction import _FormulaTask
from baoxian_api.numeric_contract import numeric_source_from_handoff
from baoxian_api.xinshu_numeric import adapt_xinshu_cash_value
from test_numeric_contract import publication


class NumericHandoffTests(unittest.IsolatedAsyncioTestCase):
    def test_same_handoff_can_publish_using_the_exact_layout_bytes(self):
        source, layout, result = publication()
        handoff = {'status': 'ready', 'versionStatus': 'current', 'productIds': [1],
                   'documentId': 1, 'documentVersionId': 'fixture', 'sha256': source['source_sha256'],
                   'layoutSha256': source['layout_sha256']}
        self.assertEqual(numeric_source_from_handoff(handoff, 1, layout, result['version_id']), source)
        with self.assertRaisesRegex(ValueError, 'invalid_numeric_handoff'):
            numeric_source_from_handoff(handoff, 1, layout + b' ', result['version_id'])
        with self.assertRaisesRegex(ValueError, 'invalid_numeric_handoff'):
            numeric_source_from_handoff(handoff, 2, layout, result['version_id'])

    async def test_verified_artifact_can_be_consumed_and_read_back_by_formula_workflow(self):
        source, body, result = publication()
        layout = json.loads(body)
        document = {'document_id': 1, 'type': 'cash_value_table', 'original_verified': True,
                    'source_sha256': source['source_sha256'], 'layout_schema': source['layout_version'],
                    'layout_sha256': source['layout_sha256'], 'layout_key': 'fixture-layout',
                    'document_version_id': 'fixture', 'layout': layout, 'coverage': {'readable_pages': [1]}}
        prepared = {'product_id': 1, 'documents': [document]}
        artifact = {'source': {**source, 'payload_sha256': 'c' * 64}, 'result': result, 'artifact_id': 42, 'layout': layout}
        numeric = SimpleNamespace(read=AsyncMock(return_value=artifact))
        prepared['published_numeric'] = await formula_workflow._published_numeric(prepared, numeric, [42])
        task = _FormulaTask(prepared, None, None, 'numeric-reference')
        read = task.read_published_numeric_table(42, 's')
        self.assertEqual(read['observations'][0]['value'], '0')
        ref = task.published_dependencies[read['normalization_id']]
        self.assertEqual(ref['artifact_id'], 42)
        with self.assertRaisesRegex(ValueError, 'numeric_artifact_outside_task'):
            task.read_published_numeric_table(43, 's')

        scope = {1: {'source_sha256': source['source_sha256'], 'layout_version': source['layout_version'],
                     'layout_sha256': source['layout_sha256'], 'layout_key': 'fixture-layout',
                     'pages': [1], 'complete': False}}
        candidate = {'definition': {'version': 1, 'numeric_artifacts': [ref]}, 'evidence': []}
        extraction = {'sources': {'product_id': 1}, 'draft': {
            'product_id': 1, 'formulas': [candidate], 'reading_scope': scope}}
        _, rules, _ = formula_workflow._writeback_batch(prepared, extraction, True)
        saved = Mock(list_by_product=Mock(return_value=rules))
        retrieved = await formula_workflow.read_product_formulas(
            SimpleNamespace(), saved, 1, numeric_repository=numeric,
        )
        self.assertEqual(retrieved[0]['numeric_artifact_readback'][0]['status'], 'read')

        candidate['definition']['numeric_artifacts'] = [{**ref, 'layout_revision_id': 'd' * 64}]
        with self.assertRaisesRegex(ValueError, 'numeric_artifact_writeback_mismatch'):
            formula_workflow._writeback_batch(prepared, extraction, True)
        numeric.read.return_value = {**artifact, 'source': {**artifact['source'], 'source_sha256': 'e' * 64}}
        with self.assertRaisesRegex(ValueError, 'numeric_artifact_snapshot_mismatch'):
            await formula_workflow._published_numeric(prepared, numeric, [42])

    def test_xinshu_projection_retains_confirmed_axes_and_artifact_identity(self):
        source, _, result = publication()
        artifact = {'artifact_id': 42, 'source': source, 'result': result}
        projection = adapt_xinshu_cash_value(
            artifact, external_product='matched name', confirmed={'gd': 1, 'ia': 34, 'ppp': 3, 'pt': 65},
            annual_premium=3315, scenario={'data': [[0, 34, 0], [2, 36, '3491.00']]},
            coverage_dimension='coverage_to_age',
        )
        self.assertEqual(projection['artifact_id'], 42)
        self.assertEqual(projection['comparison_scope'], 'candidate')
        self.assertEqual(projection['conditions'], {'sex': 'female', 'age': 34,
                                                     'payment_years': 3, 'coverage_to_age': 65})
        self.assertEqual(projection['observations'][1], {'policy_year': 2, 'attained_age': 36, 'value': '3491.00'})
