"""Canonical numeric table and a cell view for consumers that need one row at a time."""

from collections import Counter


SCHEMA = 'numeric-table-v2'


def require_numeric_v2(result):
    if not isinstance(result, dict) or result.get('schema') != SCHEMA or 'observations' in result:
        raise ValueError('numeric_table_v2_required')
    return result


def pack_cell(status, raw, value, inferred=False):
    if status == 'value' and raw == value:
        return value
    if status == 'missing' and not inferred:
        return None
    return [status, raw, value, True] if inferred else [status, raw, value]


def unpack_cell(cell):
    if isinstance(cell, str):
        return 'value', cell, cell
    if cell is None:
        return 'missing', None, None
    return cell[:3]


def matching_scopes(scopes, row, column):
    return [scope for scope in scopes if scope['rows'][0] <= row < scope['rows'][1]
            and scope['columns'][0] <= column < scope['columns'][1]]


def region_rows(region):
    excluded = set(region['exclude_rows'])
    return [row for row in range(*region['rows']) if row not in excluded]


def cell_source(table, row, column, *, rowspan=1, colspan=1):
    source = dict(table_id=table['table_id'], page=table['page'], row=row, column=column)
    xs, ys = table.get('x_edges', []), table.get('y_edges', [])
    if len(xs) == table['column_count'] + 1 and len(ys) == table['row_count'] + 1:
        if column + colspan < len(xs) and row + rowspan < len(ys):
            source['bbox'] = [xs[column], ys[row], xs[column + colspan], ys[row + rowspan]]
    return source


def _regions(result, segment_id):
    for segment in result['segments']:
        if segment_id is None or segment['id'] == segment_id:
            for index, region in enumerate(segment['regions']):
                yield segment, index, region


def observation_count(result, segment_id=None):
    require_numeric_v2(result)
    return sum(len(row) for _, _, region in _regions(result, segment_id) for row in region['cells'])


def observation_statuses(result):
    require_numeric_v2(result)
    return Counter(unpack_cell(cell)[0] for _, _, region in _regions(result, None)
                   for row in region['cells'] for cell in row)


def iter_observations(result, segment_id=None, *, conditions=None, offset=0, limit=None, compatible=None):
    """Yield matching native cells, building only the requested page of row views."""
    require_numeric_v2(result)
    if (type(offset) is not int or offset < 0 or limit is not None and (type(limit) is not int or limit < 0)
            or conditions is not None and not isinstance(conditions, dict)):
        raise ValueError('invalid_numeric_query')
    if limit == 0:
        return
    selected, emitted = 0, 0
    tables = {item['table_id']: item for item in result['physical_tables']}
    scopes = {}
    for item in result.get('unresolved', ()):
        if 'rows' in item:
            scopes.setdefault(item['table_id'], []).append(item)
    for segment, index, region in _regions(result, segment_id):
        table = tables[region['table_id']]
        measure = segment['measure']
        # Discard known mismatches before allocating per-cell evidence. Ambiguous scopes
        # still use the complete original path, including missing/overridden axes.
        common_evidence = segment['evidence'] + region['evidence']
        match = conditions or compatible
        selected_columns = None
        row_filter = {}
        if match and not scopes.get(table['table_id']):
            varying = set(region['column_axes']) | set(region['column_conditions'])
            if any(name in match and name not in varying and name not in region['row_axes']
                   and value != match[name] for name,value in segment['conditions'].items()):
                continue
            row_filter = {name:match[name] for name in region['row_axes'] if name in match and name not in varying}
            if varying.intersection(match):
                selected_columns=[]
                for xi,column in enumerate(range(*region['columns'])):
                    fields={name:vs[xi] for name,vs in region['column_conditions'].items()}
                    fields.update({name:region['axis_values']['columns'][name][xi][0] for name in region['column_axes']})
                    if all(name not in match or v is None or v==match[name] for name,v in fields.items()):
                        selected_columns.append((xi,column))
                if not selected_columns:
                    continue
        for yi, (row, values) in enumerate(zip(region_rows(region), region['cells'], strict=True)):
            row_axes = {name: region['axis_values']['rows'][name][yi] for name in region['row_axes']}
            if any(row_axes[k][0] is not None and row_axes[k][0]!=v for k,v in row_filter.items()):
                continue
            columns = range(*region['columns'])
            if len(columns)!=len(values):
                raise ValueError('numeric row width mismatch')
            for xi,column in (enumerate(columns) if selected_columns is None else selected_columns):
                cell = values[xi]
                axes = {**row_axes, **{name: region['axis_values']['columns'][name][xi]
                                      for name in region['column_axes']}}
                matches = matching_scopes(scopes.get(table['table_id'], ()), row, column)
                missing = list(dict.fromkeys([name for name, (value, _) in axes.items() if value is None] + [
                    name for scope in matches for name in scope['unknown_conditions']
                ]))
                cell_conditions = {**segment['conditions'], **{name: values[xi] for name, values
                              in region['column_conditions'].items()}, **{name: value for name, (value, _)
                              in axes.items() if value is not None}}
                for name in missing:
                    cell_conditions.pop(name, None)
                if conditions and any(name not in cell_conditions or cell_conditions[name] != value
                                      or type(cell_conditions[name]) is not type(value)
                                      for name, value in conditions.items()):
                    continue
                if selected < offset:
                    selected += 1
                    continue
                rowspan, colspan = region.get('spans', {}).get(f'{row},{column}', (1, 1))
                status, raw, value = unpack_cell(cell)
                observation = {
                    'segment': segment['id'], 'region_index': index, 'conditions': cell_conditions,
                    'source': cell_source(table, row, column, rowspan=rowspan, colspan=colspan),
                    'axis_sources': {name: source for name, (_, source) in axes.items()},
                    'status': status, 'raw': raw, 'value': value, 'measure': measure,
                    'direction': {'from': measure['denominator'], 'to': measure['quantity']},
                    'evidence': common_evidence + [ref for scope in matches for ref in scope['evidence']],
                }
                if missing or matches:
                    observation['unknown_conditions'] = missing
                if matches:
                    observation['candidates'] = [candidate for scope in matches for candidate in scope['candidates']]
                if isinstance(cell, list) and len(cell) == 4:
                    observation['empty_cell_inference'] = {'method': 'inherited_continuation_axis'}
                yield observation
                emitted += 1
                if limit is not None and emitted >= limit:
                    return


def build_numeric_table(layout, base_version_id, version_id, segments, unresolved):
    """Keep the source inventory separate from accepted business scopes."""
    regions = [region for segment in segments for region in segment["regions"]]
    context_ids = {
        reference["context_id"]
        for scope in [*segments, *regions, *unresolved]
        for reference in scope["evidence"]
        if "context_id" in reference
    }
    physical_tables = [
        {
            key: table[key] for key in (
                "table_id", "page", "bbox", "row_count", "column_count", "structure_status",
                "continuation_of", "continuation_status", "continuation_candidates", 'x_edges', 'y_edges',
            ) if key in table
        }
        for table in layout["tables"]
    ]
    contexts = [
        {key: context[key] for key in ("context_id", "page", "bbox", "text") if key in context}
        for context in layout["contexts"] if context["context_id"] in context_ids
    ]
    return {
        "schema": SCHEMA,
        "source_sha256": layout["source_sha256"],
        "document_type": layout.get("document_type"),
        "document_version_id": layout.get("document_version_id"),
        "base_version_id": base_version_id,
        "version_id": version_id,
        "status": "partial" if unresolved else "complete",
        "physical_tables": physical_tables,
        "contexts": contexts,
        "segments": segments,
        "unresolved": unresolved,
    }
