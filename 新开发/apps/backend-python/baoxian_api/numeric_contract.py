"""Publication contract for evidence-backed numeric tables."""

import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .agent_runtime.numeric_tables import _decimal as _parse_cell_decimal, _value
from .agent_runtime.numeric_table_model import SCHEMA, unpack_cell, region_rows, matching_scopes, require_numeric_v2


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


@dataclass(frozen=True, init=False)
class LayoutSnapshot:
    body: bytes
    sha256: str
    layout: dict

    def __init__(self, body):
        object.__setattr__(self, 'body', body)
        object.__setattr__(self, 'sha256', digest(body))
        object.__setattr__(self, 'layout', json.loads(body))


def layout_snapshot(body):
    return LayoutSnapshot(body)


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


def validate_numeric_publication(source, layout_body, result, *, snapshot=None):
    """Validate the immutable input snapshot and declared output contract.

    The caller supplies source identity from the trusted handoff. Business evidence
    interpretation remains with the producer and its acceptance checks.
    """
    require_numeric_v2(result)
    if not all(_positive_id(source.get(key)) for key in ('product_id', 'document_id')):
        raise ValueError('invalid_numeric_source_identity')
    for key in ('source_sha256', 'layout_sha256', 'layout_revision_id'):
        if not isinstance(source.get(key), str) or not _SHA.fullmatch(source[key]):
            raise ValueError(f'invalid_{key}')
    if snapshot is None:
        snapshot = layout_snapshot(layout_body)
    elif not isinstance(snapshot, LayoutSnapshot) or snapshot.body is not layout_body:
        raise ValueError('numeric_snapshot_mismatch')
    layout = snapshot.layout
    if (source.get('layout_version') != 'mapping-input-v1' or layout['schema'] != source['layout_version']
            or snapshot.sha256 != source['layout_sha256']
            or source['source_sha256'] != layout['source_sha256']
            or result['source_sha256'] != layout['source_sha256']
            or result['version_id'] != source['layout_revision_id']
            or result['document_version_id'] != layout['document_version_id']
            or result['document_type'] != layout['document_type']
            or result['document_type'] not in ('cash_value', 'premium_rate')
            or result['schema'] != SCHEMA):
        raise ValueError('numeric_snapshot_mismatch')

    segments = {segment['id']: segment for segment in result['segments']}
    if len(segments) != len(result['segments']):
        raise ValueError('duplicate_numeric_segment')
    tables = {table['table_id']: table for table in layout['tables']}
    fields = ('page', 'row_count', 'column_count', 'x_edges', 'y_edges')
    physical = {table['table_id']: table for table in result['physical_tables']}
    if (len(physical) != len(result['physical_tables']) or physical.keys() != tables.keys()
            or any(table.get(field) != physical[key].get(field)
                   for key, table in tables.items() for field in fields)):
        raise ValueError('numeric_physical_table_mismatch')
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
            height, width = r1 - r0 - len(excluded), c1 - c0
            if len(region['cells']) != height or any(len(row) != width for row in region['cells']):
                raise ValueError('numeric_matrix_shape_mismatch')
            for axis, size in (('row', height), ('column', width)):
                vectors = region['axis_values'][f'{axis}s']
                if (set(region[f'{axis}_axes']) != vectors.keys()
                        or any(len(vector) != size for vector in vectors.values())):
                    raise ValueError('numeric_axis_shape_mismatch')
            if any(len(vector) != width for vector in region['column_conditions'].values()):
                raise ValueError('numeric_axis_shape_mismatch')
            expected_count += height * width
    pending = result['unresolved']
    if result['status'] != ('partial' if pending else 'complete'):
        raise ValueError('invalid_numeric_status')
    _validate_matrix(result, tables, pending, expected_count)


def _validate_matrix(result, tables, pending, expected_count):
    """Check compact records directly; never reconstruct observation objects."""
    seen = set()
    scopes, cell_pending = {}, set()
    for item in pending:
        if not isinstance(item.get('reason'), str) or not item['reason'].strip():
            raise ValueError('invalid_numeric_unresolved')
        if 'rows' in item:
            scopes.setdefault(item['table_id'], []).append(item)
        elif 'source' in item:
            source = item['source']
            cell_pending.add((item.get('segment'), source['table_id'], source['page'],
                              source['row'], source['column']))
    for segment in result['segments']:
        markers = segment.get('not_applicable', [])
        if not isinstance(markers, list) or any(not isinstance(marker, str) for marker in markers):
            raise ValueError('invalid_numeric_not_applicable')
        for region in segment['regions']:
            table = tables[region['table_id']]
            for vectors in region['axis_values'].values():
                for name, vector in vectors.items():
                    for value, source in vector:
                        _conditions({name: value})
                        origin = tables[source['table_id']]
                        if source['page'] != origin['page'] or not (0 <= source['row'] < origin['row_count'] and 0 <= source['column'] < origin['column_count']):
                            raise ValueError('invalid_numeric_axis_reference')
                        slot = origin['grid'][source['row']][source['column']]
                        if source.get('raw') != (slot[0] if isinstance(slot, list) else None):
                            raise ValueError('numeric_axis_raw_mismatch')
            for name, vector in region['column_conditions'].items():
                for value in vector:
                    _conditions({name: value})
            for yi, (y, row) in enumerate(zip(region_rows(region), region['cells'], strict=True)):
                for xi, (x, cell) in enumerate(zip(range(*region['columns']), row, strict=True)):
                    location = (segment['id'], table['table_id'], y, x)
                    if location in seen:
                        raise ValueError('duplicate_numeric_observation')
                    seen.add(location)
                    if not (cell is None or isinstance(cell, str) or isinstance(cell, list) and len(cell) in (3, 4)):
                        raise ValueError('invalid_numeric_cell')
                    status, raw, value = unpack_cell(cell)
                    slot = table['grid'][y][x]
                    if region.get('spans', {}).get(f'{y},{x}', [1, 1]) != (slot[1:] if isinstance(slot, list) else [1, 1]):
                        raise ValueError('numeric_cell_span_mismatch')
                    expected_raw = slot[0] if isinstance(slot, list) else None
                    inference = table.get('empty_cell_inference') or {}
                    inferred = (slot == ['', 1, 1] and inference.get('method') == 'inherited_continuation_axis'
                                and type(inference.get('count')) is int and inference['count'] > 0)
                    if inferred:
                        expected_raw = None
                    if raw != expected_raw:
                        raise ValueError('numeric_raw_source_mismatch')
                    has_inference = isinstance(cell, list) and len(cell) == 4
                    if has_inference != inferred or has_inference and cell[3] is not True:
                        raise ValueError('invalid_numeric_cell_inference')
                    expected_status, _, _ = _value(None if inferred else slot, markers)
                    missing_axis = any(vector[yi][0] is None for vector in region['axis_values']['rows'].values()) or any(
                        vector[xi][0] is None for vector in region['axis_values']['columns'].values())
                    declared = bool(matching_scopes(scopes.get(table['table_id'], ()), y, x))
                    # An explicit cell-level ambiguity can override a readable
                    # value, but an unrelated pending item cannot justify it.
                    ambiguity = (segment['id'], table['table_id'], table['page'], y, x) in cell_pending
                    if missing_axis or declared or ambiguity:
                        expected_status = 'unresolved'
                    if status != expected_status:
                        raise ValueError('numeric_cell_status_mismatch')
                    if status not in STATUSES or status == 'unresolved' and not pending:
                        raise ValueError('invalid_numeric_observation_status')
                    if status == 'value':
                        if not isinstance(value, str) or not _DECIMAL.fullmatch(value):
                            raise ValueError('invalid_numeric_observation_value')
                        if not isinstance(raw, str) or _parse_cell_decimal(raw.strip()) != Decimal(value):
                            raise ValueError('numeric_observation_value_mismatch')
                    elif value is not None:
                        raise ValueError('invalid_numeric_observation_value')
    if len(seen) != expected_count:
        raise ValueError('incomplete_numeric_region')
    if not seen and not pending:
        raise ValueError('numeric_publication_requires_coverage')



def numeric_source_from_handoff(handoff, product_id, layout_body, revision_id, *, snapshot=None):
    """Map a verified upstream acquisition to a publication snapshot."""
    if snapshot is None:
        snapshot = layout_snapshot(layout_body)
    elif not isinstance(snapshot, LayoutSnapshot) or snapshot.body is not layout_body:
        raise ValueError('invalid_numeric_handoff')
    layout = snapshot.layout
    if (handoff.get('status') != 'ready' or handoff.get('versionStatus') != 'current'
            or product_id not in handoff.get('productIds', ())
            or handoff.get('documentVersionId') != layout.get('document_version_id')
            or handoff.get('sha256') != layout.get('source_sha256')
            or handoff.get('layoutSha256') != snapshot.sha256):
        raise ValueError('invalid_numeric_handoff')
    return {
        'product_id': product_id, 'document_id': handoff.get('documentId'),
        'source_sha256': handoff.get('sha256'), 'layout_version': layout.get('schema'),
        'layout_sha256': handoff['layoutSha256'], 'layout_revision_id': revision_id,
    }
