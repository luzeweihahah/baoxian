import json
import unittest

from baoxian_api.numeric_contract import canonical_json, digest, validate_numeric_publication


def publication(raw='0', value='0', *, status='value'):
    pdf_sha = 'a' * 64
    document = {'document_id': 1, 'product_id': 1, 'source_sha256': pdf_sha,
                'layout_version': 'mapping-input-v1'}
    body = canonical_json({
        'schema': 'mapping-input-v1', 'source_sha256': pdf_sha, 'document_version_id': 'fixture',
        'document_type': 'cash_value',
        'tables': [{'table_id': 'table', 'page': 1, 'row_count': 1, 'column_count': 1,
                    'grid': [[[raw, 1, 1] if raw is not None else None]]}],
    })
    snapshot = digest(body)
    document.update(layout_sha256=snapshot, layout_revision_id=snapshot)
    measure = {'quantity': 'cash_value', 'denominator': 'sum_assured', 'basis': 1000, 'unit': 'CNY'}
    conditions = {'age': 34, 'sex': 'female', 'payment_years': 0, 'policy_year': 0}
    result = {
        'schema': 'numeric-table-v1', 'source_sha256': pdf_sha, 'document_type': 'cash_value',
        'document_version_id': 'fixture', 'version_id': snapshot, 'status': 'complete',
        'segments': [{'id': 's', 'measure': measure, 'conditions': conditions, 'regions': [
            {'table_id': 'table', 'rows': [0, 1], 'columns': [0, 1], 'exclude_rows': []},
        ]}],
        'observations': [{'segment': 's', 'region_index': 0, 'conditions': conditions.copy(),
                          'measure': measure, 'direction': {'from': 'sum_assured', 'to': 'cash_value'},
                          'source': {'table_id': 'table', 'page': 1, 'row': 0, 'column': 0},
                          'raw': raw, 'status': status, 'value': value}],
        'unresolved': [],
    }
    return document, body, result


class NumericPublicationContractTests(unittest.TestCase):
    def test_serialized_publication_preserves_zero_and_single_payment(self):
        source, layout, payload = publication()
        validate_numeric_publication(source, layout, json.loads(canonical_json(payload)))
        self.assertEqual(payload['observations'][0]['conditions']['payment_years'], 0)
        self.assertEqual(payload['observations'][0]['value'], '0')

    def test_rejects_layout_substitution_and_unapproved_business_vocabulary(self):
        source, layout, payload = publication()
        with self.assertRaisesRegex(ValueError, 'numeric_snapshot_mismatch'):
            validate_numeric_publication(source, layout + b' ', payload)
        payload['observations'][0]['conditions']['sex'] = '女性'
        with self.assertRaisesRegex(ValueError, 'invalid_canonical_sex'):
            validate_numeric_publication(source, layout, payload)

    def test_observation_cannot_claim_a_different_page_or_excluded_slot(self):
        source, layout, payload = publication()
        payload['observations'][0]['source']['page'] = 2
        with self.assertRaisesRegex(ValueError, 'invalid_numeric_cell_reference'):
            validate_numeric_publication(source, layout, payload)

    def test_value_must_equal_its_source_cell(self):
        for raw, value in [('0', '999999'), ('1,234.50', '123450'), (' ', '0'), (None, '0'), ('—', '0')]:
            with self.subTest(raw=raw, value=value):
                source, layout, payload = publication(raw, value)
                with self.assertRaisesRegex(ValueError, 'numeric_observation_value_mismatch'):
                    validate_numeric_publication(source, layout, payload)

    def test_value_comparison_uses_the_normalizer_decimal_semantics(self):
        for raw, value in [('  +1,234.500  ', '1234.50'), ('　−１，２３４．５０　', '-1234.50')]:
            with self.subTest(raw=raw, value=value):
                validate_numeric_publication(*publication(raw, value))

    def test_blank_missing_unresolved_and_not_applicable_remain_publishable(self):
        for raw, status in [(' ', 'blank'), (None, 'missing'), ('0', 'unresolved'), ('—', 'not_applicable')]:
            with self.subTest(raw=raw, status=status):
                source, layout, payload = publication(raw, None, status=status)
                if status == 'unresolved':
                    payload.update(status='partial', unresolved=[{'reason': 'unbound_axis'}])
                validate_numeric_publication(source, layout, payload)
