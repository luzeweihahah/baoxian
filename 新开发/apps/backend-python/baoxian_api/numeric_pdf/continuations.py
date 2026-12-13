"""Bind headerless page-boundary tables to physical predecessors."""
from collections import defaultdict
from copy import deepcopy
from statistics import median
import re

from .common import stable_hash
from .preflight import transform_bbox

POLICY = 'physical-continuation-v1'


def _box(item):
    return item.get('native_bounding_box') or item.get('bounding_box')


def _axis(table):
    if table.get('column_edges_native'):
        return table['column_edges_native']
    cells = table.get('cells', [])
    if not cells:
        return []
    edges = sorted({round(v, 3) for c in cells if _box(c) for v in (_box(c)[0], _box(c)[2])})
    return edges if len(edges) == table.get('column_count', 0) + 1 else []


def _row_head_cell(table, last=False):
    cells = [c for c in table.get('cells', []) if c.get('column_index') == 0 and str(c.get('raw_text', '')).strip()]
    select = max if last else min
    return select(cells, key=lambda c: c['row_index'], default=None)


def _row_head(table, last=False):
    cell = _row_head_cell(table, last)
    if cell:
        return str(cell['raw_text']).strip()
    tokens = table.get('tokens', [])
    if tokens:
        row = max(t['row_index'] for t in tokens) if last else min(t['row_index'] for t in tokens)
        return min((t for t in tokens if t['row_index'] == row), key=lambda t: _box(t)[0])['text'].strip()
    return ''


def _progresses(previous, current):
    if not previous or not current:
        return False
    if re.fullmatch(r'\d+(?:\.\d+)?', previous) and re.fullmatch(r'\d+(?:\.\d+)?', current):
        return float(current) >= float(previous)
    return re.sub(r'\s+', '', previous) == re.sub(r'\s+', '', current)


def _has_header_or_context(table):
    # Only above-table context with horizontally overlapping geometry belongs here.
    box = _box(table)
    for context in table.get('context_candidates', []):
        if context.get('position') != 'above' or not str(context.get('raw_text', '')).strip():
            continue
        cb = _box(context)
        if not cb or not box or min(cb[2], box[2]) > max(cb[0], box[0]):
            return True
    cells = table.get('cells', [])
    if not cells:
        return False
    first = min(c['row_index'] for c in cells)
    row = [c for c in cells if c['row_index'] == first]
    return any(re.search(r'年度|年龄|性别|保险期间|保障期间|缴费|交费', str(c.get('raw_text', ''))) for c in row)


def _enumerated_axes(table):
    labels = {
        'sex': r'(?:被保险人)?性别|sex',
        'year': r'保单年度(?:末)?|保单年数|year',
        'payment': r'(?:交费|缴费)(?:期间|期|年期)(?:[（(]年交[)）])?|paymentterm',
        'age': r'投保年龄(?:[（(]周?岁[)）])?|age',
    }
    axes = {}
    for cell in table.get('cells', []):
        if cell['row_index'] not in table.get('header_rows_candidate', ()):
            continue
        text = re.sub(r'\s+', '', cell['raw_text'])
        for axis, pattern in labels.items():
            if re.fullmatch(pattern, text, re.I):
                axes[axis] = cell['column_index']
    return axes if axes.keys() == labels.keys() and len(set(axes.values())) == len(labels) else None


def _year_restarts_at_condition_switch(parent, child, axes):
    if not axes or 'ocr_min_confidence' in parent or 'ocr_min_confidence' in child:
        return False
    fields = []
    for table, row in ((parent, parent['row_count']-1), (child, 0)):
        cells = {cell['column_index']: cell['raw_text'].strip() for cell in table.get('cells', [])
                 if cell['row_index'] == row}
        values = {name: cells.get(column, '') for name, column in axes.items()}
        if (not re.fullmatch(r'[男女]性?|[mf]|male|female', values['sex'], re.I)
                or not all(re.fullmatch(r'\d+(?:年交|岁)?', values[name])
                           for name in ('year', 'payment', 'age'))):
            return False
        fields.append(values)
    before, after = fields
    return after['year'] == '1' and any(before[name] != after[name] for name in ('sex', 'payment', 'age'))


def _match(parent, child, scale, axes=None):
    edges = _axis(parent)
    before, after = _row_head(parent, True), _row_head(child)
    if not edges or not (_progresses(before, after) or _year_restarts_at_condition_switch(parent, child, axes)):
        return None
    if 'ocr_min_confidence' in parent or 'ocr_min_confidence' in child:
        # OCR continuations require an observed numeric row axis on both sides.
        # An empty or weak endpoint cannot establish a page-boundary link.
        if not all(re.fullmatch(r'\d+(?:\.\d+)?', head) for head in (before, after)):
            return None
        if float(after) <= float(before):
            return None
        for table, last in ((parent, True), (child, False)):
            if 'ocr_min_confidence' in table:
                cell = _row_head_cell(table, last)
                confidence = (cell or {}).get('extraction_confidence')
                endpoint = table['row_count'] - 1 if last else 0
                if not cell or cell['row_index'] != endpoint:
                    return None
                if cell.get('source_method') != 'native' and (confidence is None or confidence < table['ocr_min_confidence']):
                    return None
    edges = [x * scale for x in edges]
    if child.get('tokens') and not child.get('cells'):
        locations = [_box(t) for t in child['tokens']]
        if not all(locations):
            return None
        centers = [(b[0] + b[2]) / 2 for b in locations]
        matches = [next((i for i in range(len(edges)-1) if edges[i] <= x < edges[i+1]), None) for x in centers]
        if any(i is None for i in matches):
            return None
        # The first source column must align with the parent's first column.
        if matches[centers.index(min(centers))] != 0:
            return None
        score = abs(centers[0] - (edges[matches[0]] + edges[matches[0]+1])/2)
        return score, edges
    child_edges = _axis(child)
    if len(child_edges) != len(edges):
        return None
    tolerance = max(2.0, median(b-a for a, b in zip(edges, edges[1:])) * .1)
    differences = [abs(a-b) for a, b in zip(edges, child_edges)]
    if max(differences) > tolerance:
        return None
    return sum(differences)/len(differences), edges


def _recover(table, edges, matrix, *, temporary=False):
    groups = defaultdict(list)
    for index, token in enumerate(table['tokens']):
        b = _box(token); x = (b[0]+b[2])/2
        col = next(i for i in range(len(edges)-1) if edges[i] <= x < edges[i+1])
        groups[(token['row_index'], col)].append((index, token))
    cells = []
    for (row, col), tokens in sorted(groups.items()):
        tokens.sort(key=lambda item: _box(item[1])[0])
        boxes = [_box(t) for _, t in tokens]
        box = [edges[col], min(b[1] for b in boxes), edges[col+1], max(b[3] for b in boxes)]
        text = ' '.join(t['text'] for _, t in tokens)
        cell = {'row_index': row,
                      'column_index': col, 'row_span': 1, 'column_span': 1, 'raw_text': text,
                      'native_bounding_box': box, 'source_token_indices': [i for i, _ in tokens],
                      'header_candidate': False}
        if not temporary:
            cell.update(cell_id=stable_hash([POLICY, table['table_id'], row, col]), normalized_text=text,
                        numeric_tokens=[], bounding_box=transform_bbox(box, matrix), source_block_ids=[],
                        extraction_confidence=None,
                        original_reference={'page_number': table['page_number'], 'native_bbox': box})
        cells.append(cell)
    result = {**table, 'cells': cells, 'column_count': len(edges)-1,
              'structure_status': 'recovered_continuation', 'header_rows_candidate': [],
              'column_edges_native': edges}
    if temporary:
        # A uniquely bound token continuation occupies the full inherited axis.
        # Empty slots are materialized when constructing the output grid; do not
        # fabricate per-cell geometry or temporary cell records for them.
        result['fill_empty_from_continuation_axis'] = True
    return result


def _restore_linked_body_rows(parent, child):
    marked = child.get('header_rows_candidate', [])
    if not marked or 0 not in marked:
        return
    last = _row_head_cell(parent, last=True)
    if (not last or last['row_index'] != parent['row_count'] - 1
            or not re.fullmatch(r'\d+', last['raw_text'].strip())):
        return
    heads, numeric_rows = {}, set()
    for cell in child.get('cells', []):
        row, column = cell['row_index'], cell['column_index']
        value = cell['raw_text'].strip()
        if column == 0 and re.fullmatch(r'\d+', value):
            heads[row] = int(value)
        elif column and re.fullmatch(r'[-+]?\d+(?:[,.]\d+)*[%％]?', value):
            numeric_rows.add(row)
    next_value = int(last['raw_text']) + 1
    following = min(2, child['row_count'])
    if following < 2 or not all(heads.get(i) == next_value + i and i in numeric_rows for i in range(following)):
        return
    restored = {i for i in marked if heads.get(i) == next_value + i and i in numeric_rows}
    child['header_rows_candidate'] = [i for i in marked if i not in restored]
    for cell in child['cells']:
        if cell['row_index'] in restored:
            cell['header_candidate'] = False


def bind_continuations(layout, *, temporary=False):
    """Use adjacent physical pages; preserve uncertain candidates without binding."""
    # Compact extraction owns these temporary tables and can bind in place.
    out = layout if temporary else deepcopy(layout)
    tables = out.get('tables', [])
    pages = {p['page_number']: p for p in out.get('pages', [])}
    enumerated_axes = {t['table_id']: axes for t in tables if (axes := _enumerated_axes(t))}
    for number in sorted(pages):
        if number-1 not in pages:
            continue
        parents = [t for t in tables if t['page_number'] == number-1 and t.get('cells') and _axis(t)]
        children = [t for t in tables if t['page_number'] == number and not t.get('continuation_of') and not _has_header_or_context(t)]
        # Continuations must be the first table in their horizontal lane on the new page.
        current = [t for t in tables if t['page_number'] == number and _box(t)]
        children = [c for c in children if not any(q is not c and _box(q)[1] < _box(c)[1] and
                    min(_box(q)[2], _box(c)[2]) > max(_box(q)[0], _box(c)[0]) for q in current)]
        if not parents or not children:
            continue
        # A predecessor must be the lowest table in its own horizontal lane.
        parents = [p for p in parents if not any(q is not p and _box(q)[1] > _box(p)[1] and
                   min(_box(q)[2], _box(p)[2]) > max(_box(q)[0], _box(p)[0]) for q in parents)]
        old_width = pages[number-1].get('width') or 1
        width = pages[number].get('width') or old_width
        scale = width / old_width
        candidates = {}
        for child in children:
            matches = []
            for parent in parents:
                if ('ocr_min_confidence' in parent or 'ocr_min_confidence' in child) and (
                        pages[number - 1].get('rotation') != pages[number].get('rotation')):
                    continue
                match = _match(parent, child, scale, enumerated_axes.get(parent['table_id']))
                if match is not None:
                    matches.append((match[0], parent, match[1]))
            if matches:
                matches.sort(key=lambda x: x[0]); candidates[child['table_id']] = matches
        # Do not assign either side when a plausible competing match exists.
        for child in children:
            matches = candidates.get(child['table_id'], [])
            if not matches:
                continue
            if len(matches) != 1 or sum(any(p['table_id'] == matches[0][1]['table_id'] for _, p, _ in other)
                                        for other in candidates.values()) != 1:
                child['continuation_status'] = 'ambiguous'
                child['continuation_candidates'] = [p['table_id'] for _, p, _ in matches]
                continue
            _, parent, edges = matches[0]
            if child.get('tokens') and not child.get('cells'):
                recovered = _recover(child, edges, pages[number].get('native_to_standard', [1, 0, 0, 1, 0, 0]), temporary=temporary)
                child.clear(); child.update(recovered)
            child['continuation_of'] = parent['table_id']
            if parent['table_id'] in enumerated_axes:
                enumerated_axes[child['table_id']] = enumerated_axes[parent['table_id']]
            if 'ocr_min_confidence' in child:
                child['header_rows_candidate'] = []
            else:
                _restore_linked_body_rows(parent, child)
            child['continuation_status'] = 'linked'
            child['continuation_evidence'] = {'policy': POLICY, 'parent_page': number-1,
                'previous_row_head': _row_head(parent, True), 'current_row_head': _row_head(child),
                'column_alignment': 'parent_grid', 'page_width_scale': scale}
    out['continuation_policy'] = POLICY
    return out
