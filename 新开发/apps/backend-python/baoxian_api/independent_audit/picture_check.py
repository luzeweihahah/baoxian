"""Compare image witnesses against saved illustration tables without reusing facts()."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite
import re


def _near(a, b, tolerance=.8):
    return len(a)==len(b) and all(isfinite(x) and abs(x-y)<=tolerance for x,y in zip(a,b))


def _read_grid(t, issues):
    tid, grid = t['table_id'], t['grid']
    review = t['illustration_review']
    context = review['context']
    m, n = len(grid), t['column_count']
    if (m < 3 or n < 2 or t['row_count'] != m or any(len(row)!=n for row in grid)
            or t['header_rows'] != [0,1] or t.get('continuation_of')):
        raise ValueError('invalid matrix or continuation')
    paths, covered = [[] for _ in range(n)], set()
    for i,row in enumerate(grid[:2]):
        for j,cell in enumerate(row):
            if (i,j) in covered:
                if cell != -1:
                    raise ValueError('overlap')
                continue
            text, height, width = cell
            if not (text and 0 < height <= 2-i and 0 < width <= n-j):
                raise ValueError('invalid span')
            for col in range(j,j+width):
                paths[col].append(''.join(text.split()))
                for k in range(i,i+height):
                    if (k,col) in covered:
                        raise ValueError('duplicate span')
                    covered.add((k,col))
    if paths != review['column_header_paths'] or paths != context['column_header_paths']:
        issues.append(['header_declaration',tid])
    rows = []
    for row in grid[2:]:
        if any(not isinstance(cell,list) or cell[1:]!=[1,1] for cell in row):
            raise ValueError('unresolved body span')
        rows.append([str(cell[0]) for cell in row])
    if (context['row_axis'] != paths[0][0] or [str(y) for y in context['row_axis_values']] != [r[0] for r in rows]
            or context['columns']!=n or context['body_rows']!=len(rows)
            or context['semantic_header_levels']!=2 or context['header_grid_rows']!=2
            or review['numeric_slots_verified']!=n*len(rows)):
        issues.append(['declaration',tid])
    case = dict(age=context['age'], sex=context.get('sex'), years=context['payment_years'],
                premium=context['annual_premium_yuan'], insured=context['basic_sum_insured_yuan'],
                payout=context['dividend_option'], unit=context['unit'])
    return dict(id=tid, page=t['page'], paths=paths, rows=rows, case=case,
                context_page=context['scenario_source_page'], bbox=t['bbox'],
                xs=t['x_edges'], ys=t['y_edges'], evidence=t['ocr_cell_evidence'])


def _geometry(src, t, issues):
    tid = t['id']
    x, y = src['bbox'][:2]
    xs = [x+v/5 for v in src['xs']]
    ys = [y+v/5 for v in [src['ys'][0],src['split'],*src['ys'][1:]]]
    if not _near(t['bbox'],src['bbox']) or not _near(t['xs'],xs) or not _near(t['ys'],ys):
        issues.append(['geometry',tid])
    seen = set()
    for e in t['evidence']:
        i,j = e['row'],e['column']
        if not (2<=i<len(ys)-1 and 0<=j<len(xs)-1) or (i,j) in seen:
            issues.append(['invalid_coordinate',tid,i,j])
            continue
        seen.add((i,j))
        if not _near(e['source_bbox'],[xs[j],ys[i],xs[j+1],ys[i+1]]):
            issues.append(['wrong_source_bbox',tid,i,j])
    if len(seen)!=len(src['cells']):
        issues.append(['coordinate_coverage',tid,len(seen),len(src['cells'])])


def _indices(tables, pairing, issues):
    slots, reverse = {}, defaultdict(list)
    for t in tables:
        tid = t['id']
        region = pairing.get(tid,'extra:'+tid)
        scenario = tuple(sorted(t['case'].items()))
        for i,row in enumerate(t['rows']):
            for j,raw in enumerate(row):
                if not re.fullmatch(r'0|[1-9][0-9]*',raw):
                    issues.append(['invalid_digits',tid,i,j,raw])
                pos = (region,i,j)
                key = (scenario,row[0],tuple(t['paths'][j]))
                slots[pos] = (key,raw)
                reverse[key].append(pos)
    return slots, reverse


def check_picture(witness, digest, candidate):
    if sha256(witness).hexdigest()!=digest:
        raise ValueError('picture witness digest mismatch')
    ref, layout = json.loads(witness),json.loads(candidate)
    if ref.get('schema')!='picture-witness-v1' or not ref.get('tables'):
        raise ValueError('missing picture witness')
    issues, found, pairing = [],[],{}
    if any(ref[k]!=layout.get(k) for k in ('source_sha256','page_count')):
        issues.append(['source_mismatch'])
    sources = ref['tables']
    for t in layout['tables']:
        if not ('ocr_cell_evidence' in t or 'illustration_review' in t):
            continue
        try:
            parsed = _read_grid(t,issues)
            if any(c['id']==parsed['id'] for c in found):
                raise ValueError('duplicate table id')
            found.append(parsed)
        except (TypeError,ValueError,KeyError,IndexError,AttributeError) as exc:
            issues.append(['invalid_table',t.get('page'),str(exc)])
    for src in sources:
        matches = [t for t in found if t['page']==src['page'] and _near(t['bbox'],src['bbox'],4)]
        if len(matches)!=1 or matches[0]['id'] in pairing:
            issues.append(['missing_or_ambiguous_region',src['id']])
            continue
        t = matches[0]
        pairing[t['id']] = src['id']
        _geometry(src,t,issues)
        for field in ('paths','case','context_page'):
            if src[field]!=t[field]:
                issues.append([field,src['id'],src[field],t[field]])
    for t in found:
        if t['id'] not in pairing:
            issues.append(['extra_region',t['id']])
    left, source_keys = _indices(sources,{t['id']:t['id'] for t in sources},issues)
    right, saved_keys = _indices(found,pairing,issues)
    counts = Counter(tables=len(sources),candidate_tables=len(found),positions=len(left),
                     amounts=0,years=0,same_amount=0,same_year=0,unique_key_position_value=0)
    details = []
    for pos,(key,expected) in left.items():
        is_amount = bool(pos[2])
        counts['amounts' if is_amount else 'years'] += 1
        actual_key,actual = right.get(pos,(None,None))
        if actual!=expected:
            issues.append(['missing_slot' if actual is None else 'value',pos,expected,actual])
        else:
            counts['same_amount' if is_amount else 'same_year'] += 1
        if actual_key!=key:
            issues.append(['wrong_binding',pos])
        details.append([*pos,expected,actual,actual_key==key])
    for pos in sorted(right.keys()-left.keys()):
        issues.append(['extra_slot',pos])
    for key in source_keys.keys() | saved_keys.keys():
        a,c = source_keys.get(key,[]),saved_keys.get(key,[])
        if not a or not c:
            issues.append(['missing_key' if a else 'extra_key',a,c])
        if len(a)>1 or len(c)>1:
            issues.append(['duplicate_key',a,c])
        elif a and c:
            if a!=c:
                issues.append(['relocated_key',a,c])
            elif left[a[0]]==right[c[0]]:
                counts['unique_key_position_value'] += 1
    if not counts['amounts']:
        issues.append(['empty_scope'])
    return dict(status='review' if issues else 'pass',scope='picture_tables_only',
                witness_sha256=digest,candidate_sha256=sha256(candidate).hexdigest(),counts=dict(counts),
                issue_counts=dict(Counter(s[0] for s in issues)),issues=issues,details=details)
