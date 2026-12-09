"""Publication contract for evidence-backed numeric tables."""

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation

from .agent_runtime.numeric_tables import _decimal as _parse_cell_decimal


_SHA = re.compile(r'[0-9a-f]{64}')
_DECIMAL = re.compile(r'-?[0-9]+(?:\.[0-9]+)?')
QUANTITIES = frozenset(('cash_value', 'annual_premium', 'single_premium', 'sum_assured', 'increased_dividend'))
DENOMINATORS = QUANTITIES - {'cash_value'}
STATUSES = frozenset(('value', 'blank', 'missing', 'not_applicable', 'unresolved'))


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                      allow_nan=False).encode('utf-8')


def digest(body):
    return hashlib.sha256(body).hexdigest()


def _positive_id(value):
    return type(value) is int and 0 < value < 2**64


def _measure(measure, document_type):
    quantity, denominator, basis, unit = (measure[k] for k in ('quantity', 'denominator', 'basis', 'unit'))
    if (quantity not in QUANTITIES or unit != 'CNY' or
            (document_type == 'cash_value') != (quantity == 'cash_value')):
        raise ValueError('invalid_canonical_measure')
    if denominator is None and basis is None:
        return
    if denominator not in DENOMINATORS or type(basis) not in (str, int, float):
        raise ValueError('invalid_canonical_basis')
    try:
        scale = Decimal(str(basis))
    except InvalidOperation as exc:
        raise ValueError('invalid_canonical_basis') from exc
    if not scale.is_finite() or scale <= 0:
        raise ValueError('invalid_canonical_basis')


def _conditions(conditions):
    if 'entry_age' in conditions:
        raise ValueError('use_canonical_age')
    if 'sex' in conditions and conditions['sex'] not in ('male', 'female', None):
        raise ValueError('invalid_canonical_sex')
    for name in ('age', 'policy_year', 'payment_years', 'coverage_years', 'coverage_to_age'):
        value = conditions.get(name)
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(f'invalid_canonical_{name}')


def validate_numeric_publication(source, layout_body, result):
    """Validate the immutable input snapshot and declared output contract.

    The caller supplies source identity from the trusted handoff. Business evidence
    interpretation remains with the producer and its acceptance checks.
    """
    if not all(_positive_id(source.get(key)) for key in ('product_id', 'document_id')):
        raise ValueError('invalid_numeric_source_identity')
    for key in ('source_sha256', 'layout_sha256', 'layout_revision_id'):
        if not isinstance(source.get(key), str) or not _SHA.fullmatch(source[key]):
            raise ValueError(f'invalid_{key}')
    layout = json.loads(layout_body)
    if (source.get('layout_version') != 'mapping-input-v1' or layout['schema'] != source['layout_version']
            or digest(layout_body) != source['layout_sha256']
            or source['source_sha256'] != layout['source_sha256']
            or result['source_sha256'] != layout['source_sha256']
            or result['version_id'] != source['layout_revision_id']
            or result['document_version_id'] != layout['document_version_id']
            or result['document_type'] != layout['document_type']
            or result['document_type'] not in ('cash_value', 'premium_rate')
            or result['schema'] != 'numeric-table-v1'):
        raise ValueError('numeric_snapshot_mismatch')

    segments = {segment['id']: segment for segment in result['segments']}
    if len(segments) != len(result['segments']):
        raise ValueError('duplicate_numeric_segment')
    tables = {table['table_id']: table for table in layout['tables']}
    expected_count = 0
    for segment in segments.values():
        _measure(segment['measure'], result['document_type'])
        _conditions(segment['conditions'])
        for region in segment['regions']:
            table = tables[region['table_id']]
            for field, limit in (('rows', table['row_count']), ('columns', table['column_count'])):
                start, end = region[field]
                if type(start) is not int or type(end) is not int or not 0 <= start < end <= limit:
                    raise ValueError('invalid_numeric_region')
            r0, r1 = region['rows']
            c0, c1 = region['columns']
            excluded = set(region['exclude_rows'])
            if any(type(row) is not int or not r0 <= row < r1 for row in excluded):
                raise ValueError('invalid_numeric_excluded_row')
            expected_count += (r1 - r0 - len(excluded)) * (c1 - c0)
    pending = result['unresolved']
    if result['status'] != ('partial' if pending else 'complete'):
        raise ValueError('invalid_numeric_status')
    seen = set()
    for row in result['observations']:
        segment = segments[row['segment']]
        region_index = row['region_index']
        if type(region_index) is not int or not 0 <= region_index < len(segment['regions']):
            raise ValueError('invalid_numeric_region_reference')
        region = segment['regions'][region_index]
        anchor = row['source']
        table_id, page, y, x = (anchor[k] for k in ('table_id', 'page', 'row', 'column'))
        if (table_id != region['table_id'] or tables[table_id]['page'] != page
                or type(y) is not int or type(x) is not int
                or not region['rows'][0] <= y < region['rows'][1]
                or not region['columns'][0] <= x < region['columns'][1]
                or y in region['exclude_rows']):
            raise ValueError('invalid_numeric_cell_reference')
        slot = tables[table_id]['grid'][y][x]
        raw = slot[0] if isinstance(slot, list) else None
        inference = tables[table_id].get('empty_cell_inference') or {}
        if slot == ['', 1, 1] and (
            inference.get('method') == 'inherited_continuation_axis' and inference.get('count', 0) > 0
        ):
            raw = None
        if row['raw'] != raw:
            raise ValueError('numeric_raw_source_mismatch')
        location = (row['segment'], table_id, y, x)
        if location in seen:
            raise ValueError('duplicate_numeric_observation')
        seen.add(location)
        measure = segment['measure']
        if row['measure'] != measure or row['direction'] != {'from': measure['denominator'], 'to': measure['quantity']}:
            raise ValueError('numeric_measure_mismatch')
        _conditions(row['conditions'])
        status, value = row['status'], row['value']
        if status not in STATUSES or (status == 'unresolved' and not pending):
            raise ValueError('invalid_numeric_observation_status')
        if status == 'value':
            if not isinstance(value, str) or not _DECIMAL.fullmatch(value):
                raise ValueError('invalid_numeric_observation_value')
            source_value = _parse_cell_decimal(raw.strip()) if isinstance(raw, str) else None
            if source_value != Decimal(value):
                raise ValueError('numeric_observation_value_mismatch')
        elif value is not None:
            raise ValueError('invalid_numeric_observation_value')
    if len(seen) != expected_count:
        raise ValueError('incomplete_numeric_region')
    if not seen and not pending:
        raise ValueError('numeric_publication_requires_coverage')



def numeric_source_from_handoff(handoff, product_id, layout_body, revision_id):
    """Map a verified upstream acquisition to a publication snapshot."""
    layout = json.loads(layout_body)
    if (handoff.get('status') != 'ready' or handoff.get('versionStatus') != 'current'
            or product_id not in handoff.get('productIds', ())
            or handoff.get('documentVersionId') != layout.get('document_version_id')
            or handoff.get('layoutSha256') != digest(layout_body)):
        raise ValueError('invalid_numeric_handoff')
    return {
        'product_id': product_id, 'document_id': handoff.get('documentId'),
        'source_sha256': handoff.get('sha256'), 'layout_version': layout.get('schema'),
        'layout_sha256': handoff['layoutSha256'], 'layout_revision_id': revision_id,
    }
