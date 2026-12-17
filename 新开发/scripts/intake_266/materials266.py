"""Bind only verified #266 sources and check every revised native cell."""
from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import gzip
import json
import re

from baoxian_api.agent_runtime.numeric_table_model import (
    build_numeric_table, cell_source, iter_observations, pack_cell,
)

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / 'verified-materials/batch50-20261212'
OUT = ROOT / '.runtime/intake-266'
CATALOG = json.loads((BASE / 'catalog.json').read_bytes())
PRODUCT, = [p for p in CATALOG['products'] if p['id'] == 266]
DOCS = PRODUCT['documents']


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def sha(data):
    return sha256(data).hexdigest()


def receipt(path):
    return dict(path=path.relative_to(ROOT).as_posix(), sha256=sha(path.read_bytes()))


def read_sources():
    sources, bodies, layouts = {}, {}, {}
    for kind, doc in DOCS.items():
        assert sha((BASE / doc['pdf']).read_bytes()) == doc['sha256']
        path = BASE / doc['layout']
        body = path.read_bytes()
        layout = json.loads(body)
        ref = 'brochure' if kind == 'prospectus' else kind
        assert layout['source_sha256'] == doc['sha256']
        assert layout.get('document_id', doc['id']) == doc['id']
        key = path.relative_to(ROOT).as_posix()
        layouts[ref], bodies[key] = layout, body
        sources[ref] = dict(document_id=doc['id'], document_version_id=layout['document_version_id'],
                            layout_key=key, layout_sha256=sha(body), source_sha256=doc['sha256'],
                            layout_version=layout['schema'], layout_semantic_sha256=layout.get('layout_sha256'))
    review = json.loads((BASE / DOCS['prospectus']['review']).read_bytes())
    assert review['product_id'] == 266 and review['source_sha256'] == sources['brochure']['source_sha256']
    return sources, bodies, layouts


def parse_axes(key, cash):
    role, sex, pay, end, age, *year = key
    assert role == ('insured_amount_cash' if cash else 'insured_amount_premium')
    assert len(year) == int(cash)
    years = {'一次交清': 0, '3年交': 3, '5年交': 5, '10年交': 10}[pay]
    terminal = {'至25周岁': 25, '至30周岁': 30}[end]
    age = 0 if age == '出生满30日且不满1周岁' else int(age)
    assert 0 <= age <= 17
    common = dict(sex={'男': 'male', '女': 'female'}[sex], payment_years=years,
                  payment_mode='annual' if years else 'single', coverage_to_age=terminal)
    row = dict(age=age)
    if cash:
        common.update(cash_component='base', timing='year_end')
        row.update(policy_year=int(year[0]))
    return common, row


def numeric(kind, source, layout):
    cash = kind == 'cash_value_table'
    doc = DOCS[kind]
    revision, = [BASE / item for item in doc['revisions']]
    structure = BASE / doc['structure']
    proof = json.loads(structure.read_bytes())
    assert proof['source_sha256'] == doc['sha256'] and proof['product_id'] == 266
    assert not proof['structure_replay_issues'] and not proof['structural_key_box_differences']
    assert proof['measure_intervals'] == [dict(pages=[1, len(layout['tables'])],
        basis_declaration_page=1, source_basis=['每10000元基本保险金额'])]
    assert '每10000元基本保险金额' in layout['tables'][0]['grid'][0][0][0]
    with gzip.open(revision) as fh:
        records = [json.loads(line) for line in fh]
    assert len(records) == doc['readable'] and doc['missing'] == 0
    # The first row on continuation pages contains data despite the layout's header flag.
    rows = [(t, i, [re.sub(r'\s+', '', c[0]) for c in cells])
            for t in layout['tables'] for i, cells in enumerate(t['grid'])
            if isinstance(cells[0], list) and cells[0][0] in ('男', '女')]
    segments, index = {}, {}
    for (table, i, raw), item in zip(rows, records, strict=True):
        assert table['page'] == item['page'] and raw[:-1] == item['key'][1:]
        assert Decimal(raw[-1]) == Decimal(item['value'])
        fixed, axes = parse_axes(item['key'], cash)
        name = f"{kind}-{fixed['sex']}-{fixed['payment_years']}-{fixed['coverage_to_age']}"
        measure = dict(basis=10000, denominator='sum_assured', unit='CNY',
                       quantity='cash_value' if cash else fixed['payment_mode'] + '_premium')
        if name not in segments:
            segments[name] = dict(id=name, conditions=fixed, regions=[], measure=measure,
                                  evidence=[cell_source(layout['tables'][0], 0, 0, colspan=len(raw))],
                                  not_applicable=[])
        regions = segments[name]['regions']
        col = len(raw) - 1
        if not regions or regions[-1]['table_id'] != table['table_id'] or regions[-1]['rows'][1] != i:
            regions.append(dict(table_id=table['table_id'], mode='cross', rows=[i, i],
                columns=[col, col+1], cells=[], row_axes=list(axes), column_axes=[],
                axis_values=dict(rows={a: [] for a in axes}, columns={}), column_conditions={},
                spans={}, exclude_rows=[], evidence=[dict(cell_source(table, i, j), raw=raw[j]) for j in range(3)]))
        region = regions[-1]
        region['rows'][1] += 1
        region['cells'].append([pack_cell('value', raw[-1], item['value'])])
        for j, (axis, value) in enumerate(axes.items(), 3):
            region['axis_values']['rows'][axis].append([value, dict(cell_source(table, i, j), raw=raw[j])])
        key = tuple(sorted((fixed | axes).items()))
        assert key not in index
        index[key] = (item['value'], item['page'], i, col)
    version = source['layout_sha256']
    result = build_numeric_table(layout, version, version, list(segments.values()), [])
    seen = {tuple(sorted(c['conditions'].items())): (c['value'], c['source']['page'], c['source']['row'],
            c['source']['column']) for c in iter_observations(result)}
    assert seen == index
    mapping = dict(revision=receipt(revision), structure=receipt(structure), projection=dict(
        **receipt(BASE / doc['layout']), cells=len(seen)))
    metadata = dict(product_id=266, document_id=doc['id'], source_sha256=doc['sha256'],
                    layout_revision_id=version, layout_version=source['layout_version'],
                    layout_sha256=version, layout_key=source['layout_key'], payload_sha256=sha(encode(result)))
    return dict(artifact_id=2 if cash else 1, source=metadata, storage_key=mapping['revision']['path'],
                result=result, verified_mapping=mapping)


def choices(rate, cash):
    groups = defaultdict(lambda: defaultdict(list))
    expected = set()
    for cell in iter_observations(rate['result']):
        a = cell['conditions']
        assert Decimal(cell['value']) > 0
        key = (a['sex'], a['coverage_to_age'])
        groups[key][str(a['payment_years'])].append(a['age'])
        for year in range(1, a['coverage_to_age'] - a['age'] + 1):
            expected.add((*key, a['payment_years'], a['age'], year))
    for cell in iter_observations(cash['result']):
        a = cell['conditions']
        expected.remove((a['sex'], a['coverage_to_age'], a['payment_years'], a['age'], a['policy_year']))
    assert not expected
    return [dict(axes=dict(sex=sex, coverage_to_age=end), ages=dict(ages))
            for (sex, end), ages in groups.items()]
