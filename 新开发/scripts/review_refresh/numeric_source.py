"""Adapters for the archived source schemas. Keys are independent of v2 values."""
import gzip
import json
import re
from functools import lru_cache


@lru_cache(None)
def number(x):
    if isinstance(x, int):
        return x
    if '出生满' in x and ('不满1' in x or x.startswith('0')):
        return 0
    if x in ('三年交', '五年交'):
        return {'三年交': 3, '五年交': 5}[x]
    m = re.search(r'\d+', x)
    if not m:
        raise ValueError(x)
    return int(m[0])


@lru_cache(None)
def sex(x):
    if '男' in x:
        return 'male'
    if '女' in x:
        return 'female'
    raise ValueError(x)


@lru_cache(None)
def pay(x):
    if '趸' in str(x) or '一次' in str(x):
        return 0
    return number(x)


def keyed(i, cash, k):
    role = 'cash' if cash else 'rate'
    year = None
    extra = ()
    heading = str(k[0])
    if 'paid_up' in heading or '交清增额' in heading or '净保' in heading or '增额红利' in heading:
        role = 'addition' if cash else 'net'
    if i == 17:
        if cash:
            _, age, coverage, term, year, gender = k
            assert coverage == '终身'
        elif len(k) == 5:
            _, age, year, gender, term = k
        else:
            _, age, gender, term = k
    elif i in (213, 214, 317):
        if i == 317 and cash:
            _, term, coverage, gender, age, year = k
            assert coverage == '终身'
        elif len(k) == 5:
            _, age, gender, term, year = k
        elif cash:
            age, gender, term, year = k
        else:
            age, gender, term = k
    elif i in (264, 262):
        gender, term, age, *years = k[1:] if i == 264 else k
        year = years[0] if years else None
    elif i == 16:
        if cash:
            _, term, gender, age, year = k
        else:
            term, gender, age = k
    elif i == 20:
        if cash:
            _, year, age = k
            term, gender = re.search(r'交费期间[：:](.*?)（性别[：:]([男女])', heading).groups()
        else:
            _, age, term, gender = k
    elif i == 23:
        if cash:
            _, coverage, term, age, gender, year = k
            assert coverage == '终身'
        elif len(k) == 5:
            _, age, term, year, gender = k
        else:
            _, age, gender, term = k
    elif i == 114:
        if cash:
            end, gender, term, year, age = k
        else:
            end, age, gender, term = k
        extra = (number(end),)
    elif i == 115:
        end, gender, term, age, *years = k
        year = years[0] if years else None
        extra = (number(end),)
    elif i == 122:
        if cash:
            _, year, age = k
            gender, term = heading.split('|')[-1][:2], heading.split('|')[-1][2:]
        else:
            _, age, gender, term = k
        extra = ('to100' if '100周岁' in heading else 'annuity14',)
    elif i == 163:
        if cash:
            gender, term, age, year = k
        else:
            _, age, gender, term = k
    elif i == 165:
        if cash:
            _, age, year = k
            _, gender, term = heading.split('，')
        else:
            _, age, gender, term = k
        extra = ('可选' in heading,)
    elif i in (265, 268):
        if i == 265 and role in ('addition', 'net'):
            _, gender, end, age, year = k
            term = None
            extra = (number(end),)
        else:
            _, *plan, gender, term, end, age = k[:-1] if cash else k
            year = k[-1] if cash else None
            extra = (number(end),)
            if plan:
                extra += ({'保障方案一': 1, '保障方案二': 2}[plan[0]],)
    elif i == 315:
        if cash:
            _, term, coverage, gender, age, year = k
        else:
            _, age, gender, term, coverage = k
        extra = (number(coverage),)
    elif i == 360:
        if len(k) == 4:
            start, gender, term, age = k
        else:
            _, year, coverage, term, age, gender, start = k
            assert number(coverage) == 106
            if term == '1':
                term = 0
        extra = (number(start),)
    elif i == 412:
        if len(k) == 3:
            coverage, age, gender = k
        else:
            _, age, gender, coverage, year = k
        term = 0
        extra = (number(coverage),)
    elif i == 415:
        if cash:
            _, gender, age, term, year = k
        else:
            _, age, gender, term = k
        if '至' in term:
            extra = ('to_age18',)
            term = number(term) - number(age)
        else:
            extra = ('fixed_years' if pay(term) else 'single',)
    else:
        raise KeyError(i)
    return (role, number(age), sex(gender), pay(term) if term is not None else None,
            number(year) if year is not None else None, *extra)


def grid_cells(i, cash, data, structure):
    scopes = {v['table_id']: v['printed_scope'] for v in structure['context_assignments']}
    prior = {}
    for idx, table in enumerate(data['tables']):
        page, tid = table['page'], table['table_id']
        context = [v['text'] for v in data.get('contexts', []) if v['page'] == page]
        grid = [[v[0].strip() if isinstance(v, list) else '' for v in row] for row in table['grid']]
        scope = scopes.get(table.get('continuation_of') or tid, table.get('context'))
        role = 'cash' if cash else 'rate'
        if i == 411:
            section = next(v for v in structure['sections'] if v['start_page'] <= page <= v['end_page'])
            if '交清增额' in section['output_measure']:
                role = 'addition' if cash else 'net'
        def emit(r, c, age, gender, term, year=None, *extra):
            return ((role, number(age), sex(gender), pay(term), number(year) if year is not None else None, *extra),
                    grid[r][c], [page, idx, r, c])
        if not cash and role == 'rate':
            start = {112: 5, 162: 4, 164: 2, 217: 1, 316: 3, 411: 1}.get(i, 2)
            for row in grid[:start]:
                for j in range(1, len(row)):
                    if not row[j]:
                        row[j] = row[j-1]
            for r, row in enumerate(grid[start:], start):
                for c in range(1, len(row)):
                    if i == 411:
                        if c % 3 and row[c]:
                            end = number(next(v.split('保险期间')[-1] for v in context if '保险期间' in v))
                            yield emit(r, c, row[c-c%3], grid[0][c], 0, None, end)
                        continue
                    age = row[0]
                    if not age or not age[0].isdigit():
                        continue
                    if i == 112:
                        yield emit(r, c, age, grid[3][c], grid[4][c], None, number(grid[1][0]))
                    elif i == 162:
                        yield emit(r, c, age, grid[0][c], grid[3][c], None, number(grid[1][c]), '犹豫期' in grid[2][c])
                    elif i == 164:
                        yield emit(r, c, age, grid[1][c], 0)
                    elif i == 217:
                        yield emit(r, c, age, next(v for v in context if v in ('男性', '女性')), grid[0][c])
                    elif i == 316:
                        yield emit(r, c, age, grid[0][c], grid[1][c], None, number(grid[2][c]))
                    else:
                        yield emit(r, c, age, grid[0][c], grid[1][c])
        elif i in (215, 217, 220, 316, 411):
            for r, row in enumerate(grid):
                if i == 411:
                    if row[0] in ('男', '女'):
                        yield emit(r, 4, row[1], row[0], 0, row[3], number(row[2]))
                elif i == 316:
                    if len(row)==6 and row[2] in ('男性','女性'):
                        yield emit(r, 5, row[3], row[2], row[0], row[4], number(row[1]))
                    elif len(row)>6 and row[3] in ('男性', '女性'):
                        yield emit(r, 6, row[4], row[3], row[1], row[5], number(row[2]))
                elif row[0] and row[0][0].isdigit():
                    yield emit(r, 4, row[0], row[1], row[2], row[3])
        else:
            if i == 164:
                scope = table['context_role']['性别']
            if i == 112:
                end = number(next(v.split('保险期间')[-1] for v in context if '保险期间' in v))
            header = prior[table['continuation_of']] if table.get('continuation_of') else grid[0]
            prior[tid] = header
            for r, row in enumerate(grid):
                if not row[0].isdigit():
                    continue
                for c in range(1, len(row)):
                    if i == 112:
                        yield emit(r, c, header[c], scope, scope, row[0], end)
                    elif i == 162:
                        yield emit(r, c, row[0], scope, scope.split('，')[1], header[c],
                                   number(scope.split('至')[-1]), '犹豫期' in scope)
                    elif i == 167:
                        yield emit(r, c, row[0], scope, scope, header[c])
                    elif i == 164:
                        yield emit(r, c, row[0], scope, 0, header[c])


def wide(i, cash, page):
    p = page['page']
    if i == 363:
        above = page['other']['above']
        role = 'cash' if cash else 'rate'
        if '交清增额' in str(above[0]):
            role = 'addition' if cash else 'net'
        for table in page['native']:
            labels = [v['text'] for v in table['rows'][0]]
            for r, row in enumerate(table['rows'][1:], 1):
                vals = [v['text'] for v in row]
                if role == 'rate':
                    for c in range(1,len(row)):
                        yield (role, number(vals[0]), sex(labels[c-1]), pay(above[3][(c-1)//2]), None), vals[c], [p, r, c]
                else:
                    assert vals[0] == '终身'
                    term = 0 if vals[1] == '1' else pay(vals[1])
                    for c in range(4,len(row)):
                        yield (role, number(vals[2]), sex(vals[3]), term, number(labels[c])), vals[c], [p,r,c]
    else:
        context = [a['text'] for a in page['context']]
        responsibility = next(v.split('：')[1].split('单位')[0] for v in context if v.startswith('投保责任'))
        start = page['n_dimensions']
        for r, row in enumerate(page['rows']):
            vals = row['values']
            if cash:
                term, age, gender = vals[start-3:start]
                term = 0 if term == '1' else pay(term)
                extra = (responsibility,) + ((number(vals[1]),) if start == 5 else ())
            else:
                extra = (responsibility,) + tuple(number(v) for v in context if v.startswith('祝寿保险金领取日'))
            for c in range(start,len(vals)):
                if cash:
                    key = 'cash', number(age), sex(gender), term, number(page['labels'][c]), *extra
                else:
                    term, gender = page['labels'][c]
                    key = 'rate', number(vals[0]), sex(gender), pay(term), None, *extra
                yield key, vals[c], [p,r,c]


def source_cells(i, cash, path, structure):
    if path.suffix != '.gz':
        data = json.loads(path.read_bytes())
        assert data['source_sha256'] == structure['source_sha256']
        yield from grid_cells(i, cash, data, structure)
        return
    with gzip.open(path, 'rt', encoding='utf8') as f:
        if '.jsonl.' in path.name:
            lines = map(json.loads, f)
        else:
            data = json.load(f)
            lines = data if isinstance(data, list) else [data]
        for line, x in enumerate(lines, 1):
            if i in (363, 364):
                yield from wide(i, cash, x)
                continue
            for a in x.get('cells', (x,)):
                k = a.get('key')
                if i == 262:
                    d = a['dimensions']
                    k = [d['性别'], d['交费方式'], d['投保年龄（单位：周岁）']]
                    if cash:
                        k.append(d['保单年度末'])
                if not k:
                    continue
                yield keyed(i,cash,k), a.get('value',a.get('text')), [
                    a.get('page', x.get('page')),line,a.get('row'),a.get('col',a.get('column')),
                    a.get('bbox',a.get('amount_bbox',a.get('source_boxes')))]
