"""Adapter for saved document-content layouts. Never see the reference in this module."""
from math import isfinite

from .labels import axis, compact, facts


def _headers(grid, n, width):
    paths = [[] for _ in range(width)]
    covered = set()
    for i, row in enumerate(grid[:n]):
        for j, cell in enumerate(row):
            if (i, j) in covered:
                if cell != -1:
                    raise ValueError('overlapping header')
                continue
            label, height, span = cell
            if not (0 < height <= n-i and 0 < span <= width-j):
                raise ValueError('invalid span')
            for k in range(j, j+span):
                if compact(label):
                    paths[k].append(compact(label))
                for r in range(i, i+height):
                    if (r, k) in covered:
                        raise ValueError('overlapping span')
                    covered.add((r, k))
    return paths


def _facts(review, previous, issues, tid):
    raw = review.get('context') or {}
    verified = review.get('verified_context') or {}
    lines = raw.get('scenario_lines', []) + raw.get('units', [])
    lines = lines + verified.get('lines', [])
    if verified.get('scenario'):
        lines.append(verified['scenario'])
    if verified.get('title'):
        lines.append(verified['title'])
    if verified.get('unit'):
        lines.append('单位:' + verified['unit'])
    result = facts(lines)
    for unit in raw.get('units', []):
        if not facts(['单位:' + unit]).get('unit'):
            issues.append(['unknown_unit_declaration', tid, unit])
    for field in ('inherited_unit_from', 'inherited_context_from'):
        donor = review.get(field)
        if donor:
            if donor not in previous:
                issues.append(['missing_donor', tid, donor])
                continue
            for k, vals in previous[donor]['facts'].items():
                if (field == 'inherited_unit_from') == (k == 'unit'):
                    if k in result and vals != result[k]:
                        issues.append(['inconsistent_inheritance', tid, k])
                    result.setdefault(k, vals)
    return result


def _table(t, previous, issues):
    tid, grid, review = t['table_id'], t['grid'], t['illustration_review']
    xs, ys = t['x_edges'], t['y_edges']
    n, width = len(t['header_rows']), t['column_count']
    if (not grid or width < 2 or len(grid) != t['row_count'] or n >= len(grid)
            or t['header_rows'] != list(range(n)) or any(len(row) != width for row in grid)
            or len(xs) != width+1 or len(ys) != len(grid)+1
            or any(not isfinite(x) or not isfinite(y) or x >= y
                   for edges in (xs, ys) for x, y in zip(edges, edges[1:]))):
        raise ValueError('invalid matrix or boundaries')
    paths = [[compact(s) for s in p] for p in review['column_header_paths']]
    if len(paths) != width or any(not p for p in paths):
        raise ValueError('missing column paths')
    if n and paths != _headers(grid, n, width):
        issues.append(['header_declaration', tid])
    rows = []
    for row in grid[n:]:
        if any(cell is not None and (not isinstance(cell, list) or cell[1:] != [1, 1]) for cell in row):
            raise ValueError('unresolved body span')
        rows.append(['' if cell is None else cell[0] for cell in row])
    coordinates = [compact(r[0]).split('/') for r in rows]
    if coordinates[-1][0].endswith('及以上'):
        label = coordinates[-1][0]
        start = int(label.removesuffix('及以上'))
        if review.get('open_ended_row_axis') != dict(row_label=label, from_year=start, inclusive=True):
            issues.append(['open_ended_axis', tid])
        coordinates[-1][0] = str(start)
    elif review.get('open_ended_row_axis'):
        issues.append(['open_ended_axis', tid])
    if coordinates != [[compact(v) for v in r] for r in review['row_axis']]:
        issues.append(['row_declaration', tid])
    return dict(id=tid, page=t['page'], parent=t.get('continuation_of'), xs=xs, ys=ys[n:],
                top=ys[0], header_count=n, paths=paths, rows=rows, facts=_facts(review, previous, issues, tid),
                donors=[review[k] for k in ('inherited_context_from', 'inherited_unit_from') if review.get(k)])


def adapt(layout):
    tables, issues = {}, []
    for t in layout['tables']:
        if 'illustration_review' not in t:
            if any(isinstance(cell, list) and cell and axis([compact(cell[0])]) == 'year'
                   for row in t.get('grid', [])[:3] for cell in row):
                issues.append(['unclassified_year_table', t.get('table_id')])
            continue
        try:
            table = _table(t, tables, issues)
            if table['id'] in tables:
                raise ValueError('duplicate table ID')
            tables[table['id']] = table
        except (TypeError, ValueError, KeyError, IndexError, AttributeError) as exc:
            issues.append(['invalid_candidate', t.get('page'), t.get('table_id'), str(exc)])
    return list(tables.values()), issues
