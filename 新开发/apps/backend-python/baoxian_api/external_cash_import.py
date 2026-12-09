"""Offline decoder for the audited v1.0 release. No code from the zip is executed."""
import hashlib
import json
import re
import zipfile

from .external_cash_value import lookup


RELEASE = '8d8d338322016dc149091c9bbf50981a6be665015f385a3fd3320175b74e10ee'
# External case labels are identifiers in this release, independent of local document IDs.
CASES = {
    355: ('06ef8417-cf5b-4292-bdd6-6e99a6643ecd', '54c3f4c943de6b05dd4e646c1e47a4a86b9aa4740cccdd8fa9042d57344d18e8', 'hybrid', 'params_355_混合.json'),
    363: ('03473e64-b885-4689-a53a-389ba24c4ed8', '20cccc837f9a636eb02ea84bf2945f9c2dcabea6dcc79b3174c0cc8682c46c82', 'F3', 'params_363_F3.json'),
    370: ('928ac4fd-d4b1-43e1-9935-3e768b648ca4', '1e801cffd8f9fdc2b3e73a07004c53eb94b439b416d64d322618251e9f6e1507', 'F5', 'params_370_F5.json'),
    382: ('aea93737-d6f6-4529-b337-6560960690cd', 'dcde3e9c9ab5d7270d93b408d26584c1c7d2ae4ed1902ef43b31eb36fc821366', 'F4', 'params_382_F4.json'),
}


# These are hashes of the original audited layout *bytes*, not local document IDs.
LAYOUT_HASHES = {
    355: '07a0ef9d832b080af6bb107a5d714f8b77d288513d540d0de81dd9be2c12357e',
    363: 'e1144c3e21ac1895508fcc2f62637e185ea3bd9e31fb216817f85ef0afffb3e8',
    370: 'faae3493a527c71374fb6a54826c7543ab540451956c06b2d6009062b8a3e450',
    382: 'cd4a746b4197cd96202bf5493072c98a675e487dc03cde26a8bd080ede03d422',
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _text(cell):
    return str(cell[0]).strip() if isinstance(cell, list) else ''


def _points(grid, start, stop):
    header = next(i for i,row in enumerate(grid) if '年度末' in _text(row[start]) or '单年度末' in _text(row[start]))
    ages = [int(re.search(r'\d+$', _text(c))[0]) if _text(c) else None for c in grid[header][start+1:stop]]
    result = {}
    for row in grid[header+1:]:
        year = _text(row[start])
        if not year.isdecimal():
            continue
        for age, c in zip(ages, row[start+1:stop], strict=True):
            value = _text(c).replace(',', '')
            if age is not None and value and value not in ('-', '—'):
                coord = (int(year), age)
                if coord in result:
                    raise ValueError('Duplicate cell in source table')
                result[coord] = float(value)
    return result


def _hybrid(model, label, n):
    p, tables = model['product_level'], model['table_level']
    r = tables['residual'].get(label)
    if r:
        r = {**r, 'V': r.get('V') or tables['residual_shared_V']}
    return dict(payment_years=n, term_age=model['basis']['term_age'], i=p['i'], A=p['A'],
                premium=tables['premium'][label], c=p['c_ppp'][str(n)], kappa=p['kappa'].get(str(n)),
                theta=p['theta'].get(str(n)), h_coef=p['h_coef'], zero=model['zero_rule'].get(label),
                residual=r)


def _f4(model, key):
    blocks = {b['name']: [b['scale'] * v for v in b['ints']] for b in model['quant']['blocks']}
    i,row = next((i,r) for i,r in enumerate(model['tables']) if r['key']==key)
    return dict(q=row['q'], zero_t0=row['zero_t0'], S=model['S'], c=blocks['c'][i],
                beta=blocks['beta'][i], alpha=blocks['alpha'][0], D=row.get('D') or [1]+blocks['D'],
                chi=blocks.get('chi:'+str(row['chi_profile'])))


def _f5(model, sex, n, points):
    rec, = (r for r in model['tables'] if r['n']==n and f' {sex} ' in r['key'])
    blocks = {k: [v/b['sc']+b['off'] for v in b['q']] for k,b in rec['blocks'].items() if b}
    exceptions = {f"{rec['years'][i]},{rec['ages'][j]}":v for i,j,v in rec['exceptions']}
    return dict(n=n, nodes=rec['nodes'], blocks=blocks, exceptions=exceptions,
                terminal=max(t+a for (t,a),v in points.items() if v>0))


def _verify(definition, key, table, points):
    domain = {}
    for t,a in sorted(points):
        ranges = domain.setdefault(str(a), [])
        if ranges and ranges[-1][1] == t-1:
            ranges[-1][1] = t
        else:
            ranges.append([t,t])
    table['domain'] = domain
    definition['tables'][key] = table
    worst = 0
    for (t,a),expected in points.items():
        actual = lookup(definition, table_key=key, age=a, year=t)['value']
        error = abs(actual-expected)
        if error > max(2, abs(expected)*0.005):
            raise ValueError(f'{key} age={a} year={t}: {actual} differs from {expected}')
        worst = max(worst, error)
    table['verification'] = dict(cells=len(points), max_abs_error=worst)


def prepare(archive, layout_path, case):
    record, source_sha, form, filename = CASES[case]
    if digest(archive.read_bytes()) != RELEASE:
        raise ValueError('Unexpected external release')
    layout_bytes = layout_path.read_bytes()
    if digest(layout_bytes) != LAYOUT_HASHES[case]:
        raise ValueError('Unexpected audited layout file')
    layout = json.loads(layout_bytes)
    if layout['source_sha256'] != source_sha:
        raise ValueError('Unexpected original PDF hash')
    with zipfile.ZipFile(archive) as bundle:
        raw = bundle.read('params/' + filename)
        model = json.loads(raw, parse_constant=lambda unused: None)
        logical = json.loads(bundle.read('data/tables_382.json')) if form=='F4' else None
    definition = dict(version=1, kind='external_cash_value_fit', form=form, tables={},
                      release_sha256=RELEASE, parameter_file=filename, parameter_sha256=digest(raw),
                      source_sha256=source_sha, layout_sha256=digest(layout_bytes), association_record_id=record)
    for physical in layout['tables']:
        tid, grid = physical['table_id'], physical['grid']
        if logical:
            parts = [(s['descriptor']+' '+tab['table_type']+'表 '+tab['unit'], *s['col_span']) for tab in logical
                     for s in tab['provenance']['segments'] if s['table_id']==tid]
        else:
            labels = [c['text'] for c in layout['contexts'] if any(r.get('table_id')==tid for r in c['relations'])]
            labels += [_text(c) for row in grid[:6] for c in row if isinstance(c,list)]
            parts = [(' '.join(labels), 0, len(grid[0]))]
        for desc,start,stop in parts:
            sex = re.search(r'性别\s*[:：]\s*([男女])',desc)[1]
            payment = re.search(r'交费期间\s*[:：]\s*(趸交|\d+年交(?:清)?)',desc)[1]
            n = 1 if payment=='趸交' else int(re.search(r'\d+',payment)[0])
            normal = '趸交' if n==1 else f'{n}年交'
            term = re.search(r'至\s*(\d+)\s*周岁',desc)[1]
            kind = '增额红利现金价值' if '增额红利现金价值表' in desc else '现金价值'
            unit = re.search(r'每\s*1000\s*元[^（）()\n]*?为单位',desc)[0]
            key = '|'.join((kind,sex,normal,f'至{term}周岁'))
            if key in definition['tables']:
                raise ValueError(f'Ambiguous external table: {key}')
            points = _points(grid,start,stop)
            if form=='F5':
                # The published F5 validator covers positive source cells only.
                points = {k:v for k,v in points.items() if v>0}
                p = _f5(model,sex,n,points)
            elif form=='F4':
                p = _f4(model,key)
            elif form=='F3':
                p = model['tables'][f'{sex} {normal}']
            else:
                p = _hybrid(model,f'{sex} {payment}',n)
            table = dict(parameters=p, unit=unit, page=physical['page'], table_id=tid,
                         column_span=[start,stop], sex=sex, payment_years=n, term_age=int(term), table_type=kind)
            _verify(definition,key,table,points)
    expected = len(logical or model.get('tables') or model['table_level']['premium'])
    if len(definition['tables']) != expected:
        raise ValueError('Incomplete external table set')
    return definition
