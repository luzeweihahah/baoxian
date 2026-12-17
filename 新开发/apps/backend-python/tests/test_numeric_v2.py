import asyncio
from copy import deepcopy
import json
import unittest
from unittest.mock import AsyncMock, patch

from baoxian_api.agent_runtime.numeric_tables import normalize_layout
from baoxian_api.agent_runtime.numeric_table_model import iter_observations
from baoxian_api.numeric_artifacts import NumericTableArtifactRepository
from baoxian_api.numeric_contract import canonical_json, layout_snapshot, validate_numeric_publication
from test_numeric_contract import publication


def native():
    source, body, baseline = publication()
    layout = json.loads(body)
    layout.update(pages=[{'page': 1, 'width': 100, 'height': 100}], contexts=[])
    body = canonical_json(layout)
    snapshot = layout_snapshot(body)
    source.update(layout_sha256=snapshot.sha256, layout_revision_id=snapshot.sha256)
    result = normalize_layout(layout, revision_id=snapshot.sha256, segments=[dict(
        id='s', measure=baseline['segments'][0]['measure'], conditions=baseline['segments'][0]['conditions'],
        regions=[dict(table_id='table', mode='enumerated', rows=[0, 1], columns=[0, 1])])])
    return source, body, result, snapshot


class NativeNumericTests(unittest.TestCase):
    def test_cell_statuses_cannot_be_substituted(self):
        cases = [('0', [], 'value'), ('', [], 'blank'), (None, [], 'missing'),
                 ('—', ['—'], 'not_applicable'), ('unreadable', [], 'unresolved')]
        for raw, markers, expected in cases:
            source, body, result, snapshot = native()
            layout = json.loads(body)
            layout['tables'][0]['grid'][0][0] = None if raw is None else [raw, 1, 1]
            body = canonical_json(layout)
            snapshot = layout_snapshot(body)
            source.update(layout_sha256=snapshot.sha256, layout_revision_id=snapshot.sha256)
            segment = result['segments'][0]
            result = normalize_layout(layout, revision_id=snapshot.sha256, segments=[dict(
                id='s', conditions=segment['conditions'], measure=segment['measure'], not_applicable=markers,
                regions=[dict(table_id='table', mode='enumerated', rows=[0, 1], columns=[0, 1])])])
            validate_numeric_publication(source, body, result, snapshot=snapshot)
            for status in ('value', 'blank', 'missing', 'not_applicable', 'unresolved'):
                if status == expected:
                    continue
                with self.subTest(raw=raw, status=status):
                    tampered = deepcopy(result)
                    # A pending item for another segment must not authorize a
                    # readable cell being relabeled unresolved.
                    tampered.update(status='partial', unresolved=[dict(reason='other', segment='other',
                        source=dict(table_id='table', page=1, row=0, column=0))])
                    tampered['segments'][0]['regions'][0]['cells'][0][0] = [status, raw, '0' if status == 'value' else None]
                    with self.assertRaisesRegex(ValueError, 'numeric_cell_status_mismatch'):
                        validate_numeric_publication(source, body, tampered, snapshot=snapshot)

    def test_axes_declared_scopes_and_explicit_ambiguity_require_unresolved(self):
        for cause in ('axis', 'scope', 'ambiguity'):
            source, body, result, snapshot = native()
            region = result['segments'][0]['regions'][0]
            pending = dict(reason='known ambiguity', segment='s', source=dict(table_id='table', page=1, row=0, column=0))
            if cause == 'axis':
                region['row_axes'] = ['plan']
                region['axis_values']['rows'] = {'plan': [[None, dict(table_id='table', page=1, row=0, column=0, raw='0')]]}
            elif cause == 'scope':
                pending = dict(reason='known ambiguity', table_id='table', rows=[0, 1], columns=[0, 1])
            result.update(status='partial', unresolved=[pending])
            region['cells'][0][0] = ['unresolved', '0', None]
            validate_numeric_publication(source, body, result, snapshot=snapshot)
            region['cells'][0][0] = '0'
            with self.assertRaisesRegex(ValueError, 'numeric_cell_status_mismatch'):
                validate_numeric_publication(source, body, result, snapshot=snapshot)

    def test_continuation_inference_cannot_be_hidden_or_forged(self):
        source, body, result, snapshot = native()
        layout = json.loads(body)
        layout['tables'][0].update(grid=[[['', 1, 1]]], empty_cell_inference=dict(method='inherited_continuation_axis', count=1))
        body = canonical_json(layout)
        snapshot = layout_snapshot(body)
        source.update(layout_sha256=snapshot.sha256, layout_revision_id=snapshot.sha256)
        result['version_id'] = snapshot.sha256
        region = result['segments'][0]['regions'][0]
        region['cells'][0][0] = ['missing', None, None, True]
        validate_numeric_publication(source, body, result, snapshot=snapshot)
        for cell in (None, ['blank', None, None, True], ['missing', None, None, False]):
            region['cells'][0][0] = cell
            with self.assertRaisesRegex(ValueError, 'invalid_numeric_cell_inference|numeric_cell_status_mismatch'):
                validate_numeric_publication(source, body, result, snapshot=snapshot)

    def test_native_cell_view_and_one_layout_digest(self):
        source, body, result, snapshot = native()
        self.assertNotIn('observations', result)
        self.assertEqual(result['segments'][0]['regions'][0]['cells'], [['0']])
        with patch('baoxian_api.numeric_contract.digest', side_effect=AssertionError('rehash')):
            validate_numeric_publication(source, body, result, snapshot=snapshot)
        self.assertEqual(next(iter_observations(result))['value'], '0')

    def test_bad_matrix_value_shape_and_foreign_receipt(self):
        source, body, result, _ = native()
        with self.assertRaisesRegex(ValueError, 'numeric_snapshot_mismatch'):
            validate_numeric_publication(source, body, result, snapshot={'trusted': True})
        for cell, error in [('999', 'numeric_raw_source_mismatch'), (False, 'invalid_numeric_cell')]:
            source, body, result, snapshot = native()
            result['segments'][0]['regions'][0]['cells'][0][0] = cell
            with self.assertRaisesRegex(ValueError, error):
                validate_numeric_publication(source, body, result, snapshot=snapshot)
        source, body, result, snapshot = native()
        result['segments'][0]['regions'][0]['cells'] = []
        with self.assertRaisesRegex(ValueError, 'numeric_matrix_shape_mismatch'):
            validate_numeric_publication(source, body, result, snapshot=snapshot)
        with self.assertRaisesRegex(ValueError, 'numeric_snapshot_mismatch'):
            validate_numeric_publication(source, body+b' ', result, snapshot=snapshot)

    def test_wrong_version_precheck_prevents_object_write_and_v1_write_rejected(self):
        repository = NumericTableArtifactRepository(None)
        source, body, result, snapshot = native()
        with patch.object(repository, '_precheck', side_effect=ValueError('numeric_document_not_current')), patch(
                'baoxian_api.numeric_artifacts._put_verified_object', new_callable=AsyncMock) as put:
            with self.assertRaisesRegex(ValueError, 'numeric_document_not_current'):
                asyncio.run(repository.save(source, body, result, snapshot=snapshot))
            put.assert_not_called()
        with self.assertRaisesRegex(ValueError, 'v2_required'):
            asyncio.run(repository.save(source, body, dict(result, schema='numeric-table-v1')))

    def test_common_bindings_validate_fields_without_deciding_semantics(self):
        from baoxian_api.product_formulas import _formula_payload, FormulaSourceError
        base = dict(document_id=1, topic='death', title='death', source_text='amount',
                    definition={'version': 1, 'common_formula_bindings': [{'id': 'payout_branch'}]})
        with self.assertRaisesRegex(FormulaSourceError, 'binding fields'):
            _formula_payload(base, {1: {}})
