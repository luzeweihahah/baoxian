"""PDF-only witness. Detect regions on pixels before reading any business labels."""
from bisect import bisect_right
from collections import defaultdict
import ctypes
from hashlib import sha256
import re

import cv2
import numpy as np
import pypdfium2 as pdf

from .labels import axis, compact, facts, value, year

SCALE = 3
SCHEMA = 'independent-illustration-v2'


def _runs(indices, gap):
    groups = []
    for i in indices:
        if not groups or i - groups[-1][-1] > gap:
            groups.append([])
        groups[-1].append(int(i))
    return groups


def _edges(mask, length):
    active = np.flatnonzero(np.count_nonzero(mask, axis=1) >= length)
    return [(g[0] + g[-1]) // 2 for g in _runs(active, SCALE * 2)]


def _regions(image):
    # Blue/grey header fills must not become solid rules.
    ink = cv2.threshold(image, 180, 255, cv2.THRESH_BINARY_INV)[1]

    def rules(arr):
        closed = cv2.morphologyEx(arr, cv2.MORPH_CLOSE, np.ones((1, SCALE), np.uint8))
        return cv2.morphologyEx(closed, cv2.MORPH_OPEN, np.ones((1, SCALE * 13), np.uint8))

    h, v = rules(ink), rules(ink.T).T
    contours = cv2.findContours(cv2.bitwise_or(h, v), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    for x, y, w, height in sorted(map(cv2.boundingRect, contours), key=lambda r: (r[1], r[0])):
        if w < 45 * SCALE or height < 12 * SCALE:
            continue
        xs = [x + i for i in _edges(v[y:y+height, x:x+w].T, max(10*SCALE, height*.20))]
        ys = [y + i for i in _edges(h[y:y+height, x:x+w], max(20*SCALE, w*.10))]
        # Dense text can look like a short horizontal rule. A real divider must
        # reach vertical rules at both ends or span most of the table.
        ys = [edge for edge in ys if (
            np.any(h[max(0, edge-2):edge+3, x:x+w], axis=0).mean() >= .65
            or sum(bool(h[max(0, edge-2):edge+3, max(0, col-3):col+4].any())
                   for col in xs) >= 2)]
        # Open-top continuations: require a common start of the vertical rules and a
        # normal row pitch. Never borrow a missing edge from the candidate grid.
        if len(xs) >= 3 and len(ys) >= 2 and ys[0]-y >= 8*SCALE:
            starts = []
            for edge in xs:
                vertical = v[y:y+height, max(0, edge-SCALE):edge+SCALE+1]
                indices = np.flatnonzero(np.any(vertical, axis=1))
                if len(indices):
                    starts.append(y+int(indices[0]))
            if (len(starts) == len(xs) and max(starts)-min(starts) <= 2*SCALE
                    and .75 <= (ys[0]-max(starts))/(ys[1]-ys[0]) <= 1.25):
                ys.insert(0, max(starts))
        if len(xs) >= 3 and len(ys) >= 2:
            yield xs, ys, v, h


def _glyphs(page, bitmap):
    conv = bitmap.get_posconv(page)
    text = page.get_textpage()
    ox, oy = ctypes.c_double(), ctypes.c_double()
    try:
        for i in range(text.count_chars()):
            c = chr(pdf.raw.FPDFText_GetUnicode(text, i))
            if not ord(c) or (c.isspace() and (c != ' ' or pdf.raw.FPDFText_IsGenerated(text, i))):
                continue
            l, b, r, t = text.get_charbox(i)
            x, y = conv.to_bitmap((l+r)/2, (t+b)/2)
            baseline = y
            if pdf.raw.FPDFText_GetCharOrigin(text, i, ctypes.byref(ox), ctypes.byref(oy)):
                _, baseline = conv.to_bitmap(ox.value, oy.value)
            yield x, y, c, baseline
    finally:
        text.close()


def _lines(chars):
    lines = []
    for x, y, c, baseline in sorted(chars, key=lambda p: p[3]):
        if not lines or baseline - lines[-1][0][3] > 3 * SCALE:
            lines.append([])
        lines[-1].append((x, y, c, baseline))
    return [sorted(line, key=lambda p: p[0]) for line in lines]


def _text(chars, numeric=False):
    labels = []
    for line in _lines(chars):
        buf = ''
        for i, (x, _, c, _) in enumerate(line):
            if numeric and i and x - line[i-1][0] > 11*SCALE:
                buf += ' '
            buf += c
        if buf.strip():
            labels.append(buf.strip())
    return (' ' if numeric else '').join(labels)


def _grid(chars, xs, ys, v, h):
    """Identify local vertical separators per band, expand merged parents over children."""
    cells = defaultdict(list)
    for x, y, c, baseline in chars:
        cells[bisect_right(ys, y)-1, bisect_right(xs, x)-1].append((x, y, c, baseline))
    paths = [[] for _ in xs[1:]]
    rows, problems = [], []
    owners = {}
    header_chars = {}
    first = None
    for i, (top, bottom) in enumerate(zip(ys, ys[1:])):
        cuts = [0]
        for j, x in enumerate(xs[1:-1], 1):
            stripe = v[top:bottom, x-SCALE:x+SCALE+1]
            if np.any(stripe, axis=1).mean() > .55:
                cuts.append(j)
        cuts.append(len(paths))
        row = [_text(cells[i, j], True) for j in range(len(paths))]
        if first is None and year(row[0]) is not None and any(
                value(s)[0] in ('number', 'marker') for s in row[1:]):
            first = i
        if first is not None:
            if len(cuts) != len(xs):
                problems.append(['body_span', i])
            if year(row[0]) is None:
                problems.append(['unresolved_row', i])
            rows.append(row)
            continue
        for a, b in zip(cuts, cuts[1:]):
            joined = i and np.any(h[top-SCALE:top+SCALE+1, xs[a]:xs[b]], axis=0).mean() < .5
            prior = header_chars.get((a, b), []) if joined else []
            full = prior + [c for j in range(a, b) for c in cells[i, j]]
            header_chars[a, b] = full
            label = compact(_text(full))
            for j in range(a, b):
                if joined and owners.get(j) != (a, b):
                    problems.append(['ambiguous_header_span', i, j])
                if joined and prior and paths[j] and compact(_text(prior)):
                    paths[j][-1] = label
                elif label:
                    paths[j].append(label)
                owners[j] = (a, b)
    return first, paths, rows, problems


def _outside(chars):
    """Secondary search for unruled numeric rows, independent of titles and column count."""
    for line in _lines(chars):
        line = [p for p in line if p[2].strip()]
        s = ''.join(c for _, _, c, _ in line)
        if re.fullmatch(r'[\d.,%+\-—/]+', compact(s)) and len(s) >= 3:
            jumps = sum(b[0]-a[0] > SCALE*13 for a, b in zip(line, line[1:]))
            if jumps >= 2 and sum(c.isdigit() for c in s) >= 3:
                yield [round(line[0][1]/SCALE, 1), s[:90]]


def _scope(lines):
    """Keep assumptions explicitly linked to the nearest example, outside the grid."""
    for pos in range(len(lines)-1, -1, -1):
        if re.search(r'利益示例表|投保示例:|投保举例|^(?:示例|案例)[一二三四五六七八九\d]|^[一二三四五六七八九十]+、利益演示',
                     compact(lines[pos])):
            earlier = compact(''.join(lines[max(0, pos-24):pos]))
            if '利益示例表' in lines[pos]:
                earlier = re.split(r'(?:示例|案例)[一二三四五六七八九\d]+:', earlier)[-1]
                extra = re.findall(r'保险期间:?为?终身|(?:选择了?|领取方式为)(?:购买交清保额|累积生息|现金领取)', earlier)
            else:
                extra = re.findall(r'假设红利领取方式(?:选择)?为(?:购买交清增额保险|累积生息|现金领取)', earlier[-140:])
            return extra + lines[pos:]
    return lines


def _edge_gap(previous, context, rows, paths):
    """Allow sparse disclosed years only with empty page margins and a second age axis."""
    if 'trailing' not in previous:
        return False
    for line in previous['trailing'] + context:
        if not re.fullmatch(r'(?:第\s*\d{1,4}\s*页|\d{1,3}-\d{1,3}|-\s*\d{1,3}\s*-)', line.strip()):
            return False
    if context and facts(context):
        return False
    def age(row):
        if '/年龄' in ''.join(paths[0]) and '/' in row[0]:
            return compact(row[0]).split('/')[-1]
        if axis(paths[1]) == 'age':
            return compact(row[1])
        return ''
    left, right = previous['rows'][-1], rows[0]
    return (age(left).isdigit() and age(right).isdigit()
            and int(age(right))-int(age(left)) == year(right[0])-year(left[0]))


def _page(page, number, state):
    tables, issues = state['tables'], state['issues']
    if page.get_width()*page.get_height()*SCALE**2 > 32_000_000:
        raise ValueError('page exceeds rendering budget')
    bitmap = page.render(scale=SCALE, grayscale=True)
    try:
        glyphs = list(_glyphs(page, bitmap))
        image = bitmap.to_numpy().reshape(bitmap.height, bitmap.width)
        # A native caption does not establish that a large embedded figure has been read.
        for obj in page.get_objects(filter=[pdf.raw.FPDF_PAGEOBJ_IMAGE]):
            l, b, r, t = obj.get_bounds()
            if abs((r-l)*(t-b)) >= .12 * page.get_width() * page.get_height():
                issues.append(['image_requires_review', number, [l, b, r, t]])
        free = glyphs
        last = 0
        regions = 0
        for xs, ys, v, h in _regions(image):
            regions += 1
            inside = [c for c in free if xs[0] < c[0] < xs[-1] and ys[0] < c[1] < ys[-1]]
            start, paths, rows, problems = _grid(inside, xs, ys, v, h)
            # A ruled caption spanning the full width is outside the column hierarchy.
            # Re-extract below it only when genuine full rows precede a year header.
            if rows and start and start > 1 and axis(paths[0]) != 'year':
                skip = 0
                for a, z in zip(ys[:start-1], ys[1:start]):
                    if any(np.any(v[a:z,x-SCALE:x+SCALE+1],axis=1).mean() > .55 for x in xs[1:-1]):
                        break
                    skip += 1
                if skip:
                    filtered = [g for g in inside if g[1]>ys[skip]]
                    trial = _grid(filtered,xs,ys[skip:],v,h)
                    if trial[0] == start-skip and trial[2] == rows and axis(trial[1][0]) == 'year':
                        ys, inside = ys[skip:], filtered
                        start, paths, rows, problems = trial
            if not rows:
                # A tiny isolated stroke in a title can have line intersections
                # but cannot contain both an annual heading and a body row.
                if not inside and len(ys)==2 and ys[-1]-ys[0] < 6*SCALE and xs[-1]-xs[0] < 24*SCALE:
                    continue
                if not inside or any(axis(leaf) == 'year' for leaf in paths):
                    issues.append(['unreadable_grid', number, ys[0]/SCALE])
                continue
            context = [s for line in _lines([c for c in free if last < c[1] < ys[0]]) if (s := _text(line))]
            prev = tables[-1] if tables else None
            parent = None
            labels = facts(context)
            if prev and not last and prev['page'] == number-1:
                old_year = year(prev['rows'][-1][0])
                new_year = year(rows[0][0])
                shift = xs[0]/SCALE - prev['xs'][0]
                aligned = len(xs) == len(prev['xs']) and abs(shift) <= 12 and all(
                    abs(x/SCALE - old - shift) <= 1.5 for x, old in zip(xs, prev['xs']))
                if (aligned and old_year is not None and new_year > old_year
                        and (not start or paths == prev['paths'])
                        and all(prev['facts'].get(k) == vals for k, vals in labels.items())):
                    recent = [year(r[0]) for r in prev['rows'][-3:]]
                    periodic = (len(recent) == 3 and None not in recent and
                                recent[1]-recent[0] == old_year-recent[1] == new_year-old_year)
                    if new_year != old_year + 1 and not periodic:
                        if _edge_gap(prev, context, rows, prev['paths']):
                            state['disclosed_jumps'].append([prev['id'], number, old_year, new_year])
                        else:
                            problems.append(['continuation_gap', old_year, new_year])
                    parent = prev['id']
                    paths = prev['paths']
                    labels = prev['facts']
            if not parent and not last and not labels.keys() & {'age', 'case', 'sex', 'insured_role'}:
                context = state['prior'] + context
            if not parent:
                context = _scope(context)
                labels = facts(context)
                if (not context and prev and prev['page'] == number and 0 <= ys[0]/SCALE-prev['ys'][-1] < 30
                        and paths[0] == prev['paths'][0] and paths[1] and paths[1][0].startswith('合计')
                        and [r[0] for r in rows] == [r[0] for r in prev['rows'][:len(rows)]]):
                    labels = prev['facts']
                    context = prev['context']
            if not start and not parent:
                problems.append(['no_header_or_parent'])
            if ('insured_role' not in labels and
                    re.search('(?:(?<!受益人)为.{0,10}(?:儿子|女儿|父亲|母亲)|两名被保险人)', ''.join(context))):
                problems.append(['ambiguous_insured_role'])
            if any(c.strip() and ((x in xs and v[y, x]) or (y in ys and h[y, x]))
                   for x, y, c, _ in inside):
                problems.append(['glyph_on_boundary'])
            if axis(paths[0]) != 'year':
                problems.append(['unknown_year_axis', paths[0]])
            if not parent and year(rows[0][0]) not in (0, 1):
                problems.append(['unresolved_start', rows[0][0]])
            if any(not p for p in paths):
                problems.append(['incomplete_header'])
            table_id = f'p{number}-{regions}'
            tables.append(dict(id=table_id, page=number, parent=parent,
                               xs=[round(x/SCALE, 2) for x in xs],
                               ys=[round(y/SCALE, 2) for y in ys[start:]],
                               top=round(ys[0]/SCALE, 2), header_count=start,
                               paths=paths, rows=rows, context=context, facts=labels))
            issues.extend([kind, number, table_id, *details] for kind, *details in problems)
            free = [c for c in free if not (xs[0] < c[0] < xs[-1] and ys[0] < c[1] < ys[-1])]
            last = ys[-1]
        if sum(bool(c.strip()) for _, _, c, _ in glyphs) < 10 and not last and np.mean(image < 215) > .003:
            issues.append(['insufficient_text', number])
        outside = list(_outside(free))
        if outside:
            issues.append(['unassigned_numeric_rows', number, outside])
        state['prior'] = [s for line in _lines([c for c in free if c[1] > last]) if (s := _text(line))][-24:]
        if last:
            tables[-1]['trailing'] = state['prior']
        state['pages'].append(dict(page=number, glyphs=len(glyphs), grids=regions))
    finally:
        bitmap.close()


def rebuild(data: bytes):
    result = dict(schema=SCHEMA, source_sha256=sha256(data).hexdigest(), tables=[], pages=[], issues=[],
                  prior=[], disclosed_jumps=[])
    document = pdf.PdfDocument(data)
    try:
        for number, page in enumerate(document, 1):
            try:
                _page(page, number, result)
            except Exception as exc:
                result['issues'].append(['page_failure', number, str(exc)])
                result['prior'] = []
            finally:
                page.close()
    finally:
        document.close()
    del result['prior']
    if not result['tables']:
        result['issues'].append(['no_independent_table'])
    return result
