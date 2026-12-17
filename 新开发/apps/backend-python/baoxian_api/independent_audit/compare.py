"""Two independent joins. Business keys never include page or ordinal coordinates."""
from collections import Counter, defaultdict
from hashlib import sha256
import json

from .candidate import adapt
from .labels import axis, compact, value, year

TOLERANCE_PT = 1.5


def _same(a, b):
    return len(a) == len(b) and all(abs(x-y) <= TOLERANCE_PT for x, y in zip(a, b))


def _pairs(source, candidate, issues):
    mapping = {}
    for t in source:
        # Coarse correspondence for diagnosis only. Test every boundary separately below.
        matches = [c for c in candidate if t['page'] == c['page']
                   and abs(t['xs'][0]-c['xs'][0]) <= 6 and abs(t['top']-c['top']) <= 6]
        if len(matches) != 1 or matches[0]['id'] in mapping:
            issues.append(['missing_or_ambiguous_region', t['id'], [c['id'] for c in matches]])
            continue
        c = matches[0]
        mapping[c['id']] = t['id']
        if abs(t['top']-c['top']) > TOLERANCE_PT:
            issues.append(['boundaries', t['id'], 'top', t['top'], c['top']])
        for k in ('xs', 'ys'):
            if not _same(t[k], c[k]):
                issues.append(['boundaries', t['id'], k, t[k], c[k]])
        for k in ('paths', 'facts', 'header_count'):
            if t[k] != c[k]:
                issues.append([k, t['id'], t[k], c[k]])
    for c in candidate:
        if c['id'] not in mapping:
            issues.append(['extra_region', c['id']])
            continue
        t = next(t for t in source if t['id'] == mapping[c['id']])
        if (c['parent'] and c['parent'] not in mapping or mapping.get(c['parent']) != t['parent']
                or any(mapping.get(d) != t['parent'] for d in c['donors'])):
            issues.append(['continuation', t['id'], t['parent'], c['parent'], c['donors']])
    return mapping


def _index(tables, side, issues, mapping=None):
    by_key, by_slot = defaultdict(list), {}
    for t in tables:
        tid = t['id']
        ident = tid if mapping is None else mapping.get(tid, 'extra:' + tid)
        facts = t['facts']
        if len(facts.get('unit', [])) != 1 or not facts.keys() & {'case', 'age', 'insured', 'premium'}:
            issues.append(['unresolved_context', side, tid, facts])
        if any(len(v) != 1 for v in facts.values()) or ('payment_years' in facts and 'single_pay' in facts):
            issues.append(['ambiguous_context', side, tid, facts])
        scenario = tuple(sorted((k, tuple(v)) for k, v in facts.items()))
        paths = t['paths']
        # A second check within each side catches a common normalization error
        # even if the same incorrect premium were extracted on both sides.
        if year(t['rows'][0][0]) == 1 and len(facts.get('premium', [])) == 1:
            for j, path in enumerate(paths):
                if ''.join(path) in {'年初保费', '年交保险费', '当年度保险费', '期交保险费',
                                     '年度保费', '年度保险费', '保险费年交保险费'}:
                    if value(facts['premium'][0]) != value(t['rows'][0][j]):
                        issues.append(['premium_conflict', side, tid, j, facts['premium'][0], t['rows'][0][j]])
        axes = [j for j, p in enumerate(paths) if axis(p)]
        if not axes or axes[0] != 0 or axis(paths[0]) != 'year' or len(axes) == len(paths):
            issues.append(['axis_roles', side, tid])
        last = -1
        offsets = set()
        for i, row in enumerate(t['rows']):
            y = year(row[0])
            if y is None or y <= last:
                issues.append(['year_order', side, tid, i])
            else:
                last = y
                if '/年龄' in ''.join(paths[0]):
                    parts = compact(row[0]).split('/')
                    if len(parts) != 2 or not parts[1].isdigit():
                        issues.append(['invalid_age', side, tid, i, 0])
                    else:
                        offsets.add(int(parts[1])-y)
            coords = tuple((tuple(paths[j]), compact(row[j])) for j in axes)
            for j, raw in enumerate(row):
                if j in axes:
                    if axis(paths[j]) == 'age':
                        if not compact(raw).isdigit():
                            issues.append(['invalid_age', side, tid, i, j])
                        elif y is not None:
                            offsets.add(int(compact(raw))-y)
                    continue
                key = (scenario, coords, tuple(paths[j]))
                slot = (ident, i, j)
                parsed = value(raw)
                if parsed[0] == 'unknown':
                    issues.append(['unresolved_amount', side, slot, raw])
                by_key[key].append(slot)
                by_slot[slot] = (key, parsed)
        if len(offsets) > 1:
            issues.append(['inconsistent_age_year', side, tid, sorted(offsets)])
        if offsets and len(facts.get('age', [])) == 1:
            age = int(facts['age'][0])
            if not offsets.issubset({age, age-1}):
                issues.append(['age_scenario_conflict', side, tid, age, sorted(offsets)])
    return by_key, by_slot


def compare(reference, layout):
    if reference.get('schema') != 'independent-illustration-v2':
        raise ValueError('unknown reference')
    source = reference['tables']
    issues = list(reference['issues'])
    if (not reference['pages'] or reference['source_sha256'] != layout.get('source_sha256')
            or len(reference['pages']) != layout.get('page_count')):
        issues.append(['scope_or_source'])
    candidate, errors = adapt(layout)
    issues.extend(errors)
    issues.extend(layout.get('revision_issues', []))
    mapping = _pairs(source, candidate, issues)
    keys, slots = _index(source, 'pdf', issues)
    actual, saved = _index(candidate, 'candidate', issues, mapping)
    counts = Counter(source_tables=len(source), candidate_tables=len(candidate),
                     source_slots=len(slots), candidate_slots=len(saved),
                     source_numbers=0, same_position_value=0, unique_key_and_position=0)
    # Physical -> semantic. An amount at the same place under another key is an error.
    for loc, (key, amount) in slots.items():
        if amount[0] == 'number':
            counts['source_numbers'] += 1
        if loc not in saved:
            issues.append(['missing_slot', loc])
            continue
        other_key, other_amount = saved[loc]
        if amount != other_amount:
            issues.append(['value', loc, str(amount[1]), str(other_amount[1])])
        elif amount[0] == 'number':
            counts['same_position_value'] += 1
        if key != other_key:
            issues.append(['wrong_binding', loc, key, other_key])
    for loc in sorted(saved.keys() - slots.keys()):
        issues.append(['extra_slot', loc])
    # Semantic -> physical. No zipping or set deduplication, even for equal amounts.
    for key in sorted(keys.keys() | actual.keys()):
        left, right = keys.get(key, []), actual.get(key, [])
        if not right or not left:
            issues.append(['missing_key' if left else 'extra_key', key, left, right])
        if len(left) > 1 or len(right) > 1:
            issues.append(['duplicate_key', key, left, right])
        elif left and right:
            if left != right:
                issues.append(['relocated_key', key, left, right])
            elif slots[left[0]][1] == saved[right[0]][1]:
                counts['unique_key_and_position'] += 1
    if not counts['source_numbers']:
        issues.append(['no_numeric_evidence'])
    return dict(status='review' if issues else 'pass', counts=dict(counts),
                disclosed_jumps=reference.get('disclosed_jumps', []),
                issue_counts=dict(Counter(i[0] for i in issues)), issues=issues)


def check_frozen(witness: bytes, digest: str, candidate: bytes):
    if sha256(witness).hexdigest() != digest:
        raise ValueError('independent witness digest mismatch')
    report = compare(json.loads(witness), json.loads(candidate))
    report.update(reference_sha256=digest, candidate_sha256=sha256(candidate).hexdigest())
    return report
