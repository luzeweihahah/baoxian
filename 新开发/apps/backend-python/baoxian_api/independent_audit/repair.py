"""Produce an audit-only candidate from PDFMiner vector rules and saved tables.

No reference, score, reference geometry or PDFium imports are accepted here.
"""
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import re
from statistics import median

import pdfplumber

from .candidate import adapt
from .labels import compact, value, year


def _clusters(values):
    groups = []
    for x in sorted(values):
        if not groups or x-groups[-1][0] > 1.25:
            groups.append([])
        groups[-1].append(x)
    return [round(median(g), 3) for g in groups]


def _snap(page, t):
    """Resolve synthetic display cuts only where vector lines corroborate the entire grid."""
    xs, ys = t['x_edges'], t['y_edges']
    head = len(t['header_rows'])
    if len(ys) <= head+1 or not xs:
        return False
    left, right = xs[0]-8, xs[-1]+8
    cuts = []
    for e in page.edges:
        if e['orientation'] == 'v' and left <= e['x0'] <= right and _visible(e):
            cuts.append((e['top'], e['bottom'], e['x0']))
    bands = []
    for a, b in zip(ys[head:], ys[head+1:]):
        row = _clusters(x for top, bottom, x in cuts if top < (a+b)/2 < bottom)
        if len(row) != len(xs) or any(abs(x-y) > 9 for x, y in zip(row, xs)):
            return False
        bands.append(row)
    grid = [median(col) for col in zip(*bands)]
    if any(abs(x-y) > 1 for row in bands for x, y in zip(row, grid)):
        return False
    horizontal = [e for e in page.edges if e['orientation'] == 'h' and e['width'] > 6
                  and left <= e['x0'] < e['x1'] <= right and _visible(e)]
    lines = _clusters(e['top'] for e in horizontal)
    new_y = list(ys)
    for i in sorted({0, *range(head, len(ys))}):
        near = [z for z in lines if abs(z-ys[i]) <= 4]
        if len(near) != 1:
            return False
        z = near[0]
        intervals = [(e['x0'], e['x1']) for e in horizontal if abs(e['top']-z) < 1]
        reach = grid[0]
        for start, end in sorted(intervals):
            if start-reach <= 2:
                reach = max(end, reach)
        if reach < grid[-1]-2:
            return False
        new_y[i] = z
    if any(a >= b for a, b in zip(new_y, new_y[1:])):
        return False
    if max(abs(x-y) for x, y in zip(xs+ys, grid+new_y)) < 1:
        return False
    t.update(x_edges=grid, y_edges=new_y, bbox=[grid[0], new_y[0], grid[-1], new_y[-1]])
    return True


def _visible(edge):
    color = edge.get('non_stroking_color')
    return edge.get('object_type') != 'rect_edge' or color not in (1, (1, 1, 1))


def _lines(page, low, high):
    chars = [c for c in page.chars if low < (c['top']+c['bottom'])/2 < high]
    return [s for s in pdfplumber.utils.extract_text(chars, y_tolerance=3).splitlines() if s.strip()]


def _context(page, start, end, prior):
    lines = _lines(page, start, end)
    from_previous = False
    if start == 0 and not re.search(r'年龄|岁|案例|性别', ''.join(lines)):
        if prior:
            prev, low = prior
            history = _lines(prev, low, prev.height)[-30:]
            lines = history + lines
            from_previous = True
    for k in reversed(range(len(lines))):
        if re.search(r'利益示例表|^投保示例:|投保举例|^(案例|示例)[一二三四五六七八九\d]|^[一二三四五六七八九十]+、利益演示',
                     compact(lines[k])):
            extra = []
            for j in range(k-1, max(-1, k-26), -1):
                if '利益示例表' not in lines[k] and j < k-3:
                    break
                if re.match(r'^(示例|案例)[一二三四五六七八九\d]+:', compact(lines[j])):
                    break
                extra.extend(re.findall(
                    r'假设红利领取方式(?:选择)?为(?:累积生息|购买交清增额保险)|保险期间:?为?终身|'
                    r'(?:选择了?|领取方式为)(?:累积生息|购买交清保额|现金领取)', compact(''.join(lines[j:min(k, j+2)]))))
            lines = extra + lines[k:]
            break
    return lines, from_previous


def _tail(page, previous, stop):
    """Require one distinct vector table before any new scenario, never synthesize rows."""
    prev = previous[-1]
    if len(prev['grid']) <= len(prev['header_rows']):
        return None
    prior_year = year(prev['grid'][-1][0][0])
    if prior_year is None:
        return None
    matches = []
    for area in page.find_tables():
        x0, top, x1, bottom = area.bbox
        if top > page.height*.3 or bottom > stop or len(area.rows) > 3:
            continue
        if any(cell is None for cell in area.rows[0].cells):
            continue
        xs = [cell[0] for cell in area.rows[0].cells] + [x1]
        if len(xs) != len(prev['x_edges']) or any(abs(a-b) > 2 for a, b in zip(xs, prev['x_edges'])):
            continue
        if any(re.search(r'岁|示例|投保|案例|保费|保险金|单位', s) for s in _lines(page, 0, top)):
            continue
        rows = area.extract()
        years = [year(r[0]) for r in rows]
        if any(y is None for y in years) or any(a >= b for a, b in zip([prior_year]+years, years)):
            continue
        if any(value(s)[0] not in ('number', 'blank', 'marker') for row in rows for s in row[1:]):
            continue
        if not all(any(value(s)[0] == 'number' for s in row[1:]) for row in rows):
            continue
        # Avoid assigning a short independent table to a previous case with the same width.
        axis = prev['illustration_review']['column_header_paths']
        if '年龄' in ''.join(axis[1]):
            age = compact(prev['grid'][-1][1][0])
            if not age.isdigit() or any(not compact(row[1]).isdigit() or
                                        int(row[1])-y != int(age)-prior_year for row, y in zip(rows, years)):
                continue
        ys = [row.bbox[1] for row in area.rows] + [bottom]
        donor = prev['table_id']
        tid = sha256(json.dumps([donor, area.bbox, rows]).encode()).hexdigest()
        review = dict(column_header_paths=deepcopy(axis), row_axis=[r[0].split('/') for r in rows],
                      inherited_context_from=donor, inherited_unit_from=donor,
                      source_method='vector_tail', context=dict(scenario_lines=[], units=[]))
        matches.append(dict(table_id=tid, page=page.page_number, bbox=list(area.bbox), x_edges=xs, y_edges=ys,
                            header_rows=[], row_count=len(rows), column_count=len(xs)-1, continuation_of=donor,
                            grid=[[[s, 1, 1] for s in row] for row in rows], illustration_review=review))
    return matches[0] if len(matches) == 1 else None


def revise(data, saved):
    original = json.loads(saved)
    if sha256(data).hexdigest() != original['source_sha256']:
        raise ValueError('source mismatch')
    tables = defaultdict(list)
    for t in original['tables']:
        tables[t['page']].append(deepcopy(t))
    changes, result = [], []
    with pdfplumber.open(BytesIO(data)) as pdf:
        if len(pdf.pages) != original['page_count']:
            raise ValueError('page count mismatch')
        previous, prior = [], None
        for page in pdf.pages:
            number = page.page_number
            items = tables[number]
            native = [t for t in items if 'row_axis' in (t.get('illustration_review') or {})]
            native.sort(key=lambda t: t['bbox'][1])
            if previous:
                stop = native[0]['bbox'][1] if native else page.height
                if stop > 50:
                    tail = _tail(page, previous, stop)
                    if tail:
                        items.insert(0, tail)
                        native.insert(0, tail)
                        changes.append(['insert_tail', number, tail['table_id'], tail['bbox']])
            last = 0
            for n, t in enumerate(native):
                review = t['illustration_review']
                if _snap(page, t):
                    changes.append(['vector_edges', number, t['table_id']])
                if (t.get('continuation_of') and previous and n == 0 and
                        previous[-1]['table_id'] == t['continuation_of'] and
                        previous[-1]['illustration_review']['column_header_paths'] == review['column_header_paths']):
                    for field in ('inherited_context_from', 'inherited_unit_from'):
                        if not review.get(field):
                            review[field] = t['continuation_of']
                            changes.append([field, number, t['table_id'], t['continuation_of']])
                if not t.get('continuation_of'):
                    lines, earlier = _context(page, last, t['bbox'][1], prior)
                    if (not lines and n and 0 <= t['bbox'][1]-last <= 25 and
                            all(path[0].startswith('合计') for path in review['column_header_paths'][1:])):
                        prev = native[n-1]['illustration_review']
                        if review['row_axis'] == prev['row_axis'][:len(review['row_axis'])]:
                            lines = list(prev['context']['scenario_lines'])
                            changes.append(['adjacent_summary', number, t['table_id'], native[n-1]['table_id']])
                    if lines and any(re.search('周?岁|年交|交费|保险费|案例', line) for line in lines):
                        ctx = dict(review.get('context') or {})
                        ctx['scenario_lines'] = lines
                        ctx['units'] = [line for line in lines if '单位' in line]
                        review.update(context=ctx, verified_context=None)
                        changes.append(['native_context', number, t['table_id'], earlier])
                last = t['bbox'][3]
            prior = (page, last)
            previous = native
            result.extend(items)
    revised = dict(schema='audit-candidate-only-v1', source_sha256=original['source_sha256'],
                   input_sha256=sha256(saved).hexdigest(), page_count=original['page_count'],
                   tables=result, changes=changes, revision_issues=[])
    new = {t['id']: t for t in adapt(revised)[0]}
    for t in adapt(original)[0]:
        tid = t['id']
        if tid not in new:
            revised['revision_issues'].append(['lost_table', tid])
            continue
        after = new[tid]['facts']
        lost = t['facts'].keys() - after.keys()
        if 'insured' in lost and 'policy_amounts' in after:
            pairs = [p.rsplit('=', 1) for p in after['policy_amounts'][0].split('|')]
            if (all(len(pair) == 2 and pair[0] for pair in pairs)
                    and len({p[0] for p in pairs}) == len(pairs)
                    and sorted(p[1] for p in pairs) == sorted(t['facts']['insured'])):
                lost.remove('insured')
                changes.append(['attributed_amounts', tid, pairs])
        if lost:
            revised['revision_issues'].append(['lost_dimensions', tid, sorted(lost)])
        if t['rows'] != new[tid]['rows']:
            revised['revision_issues'].append(['changed_body', tid])
    return revised
