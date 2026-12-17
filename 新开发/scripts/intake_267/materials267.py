"""Check the same-edition numerical revisions against their physical rows."""
from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import gzip
import json

from baoxian_api.agent_runtime.numeric_table_model import build_numeric_table, cell_source, iter_observations, pack_cell
from baoxian_api.numeric_contract import _measure

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / 'verified-materials/batch50-20261212'
OUT = ROOT / '.runtime/intake-267'
PID = 267
PRODUCT, = [p for p in json.loads((BASE / 'catalog.json').read_bytes())['products'] if p['id'] == PID]
DOCS = PRODUCT['documents']
SCENARIO = '267-case1-direct'
DISCLOSURE = 'brochure_direct_addition'
CONDITIONS = dict(sex='female', age=40, payment_mode='annual', payment_years=5, annual_premium='100000')
EXAMPLE = dict(CONDITIONS, basic_amount='438400', dividend_method='addition')

SEXES = {'男': 'male', '女': 'female'}
PAYMENTS = {'3年交': 3, '5年交': 5, '10年交': 10}
AGE_ZERO = '出生满30日且不满1周岁'
ROLES = {
    'lifetime_basic_amount': ('base-annual', {}, 'sum_assured', 'annual_premium'),
    'lifetime_paid_up_net_premium': ('net_premium', {'rate_role': 'paid_up_purchase_net', 'payment_mode': 'annual'},
                                     'paid_up_net_premium', 'paid_up_addition'),
    'lifetime_cash': ('base-annual', {'cash_component': 'base', 'timing': 'year_end'}, 'cash_value', 'annual_premium'),
    'lifetime_paid_up_cash': ('paid_up_addition', {'cash_component': 'paid_up_addition', 'timing': 'year_end',
                                                  'payment_mode': 'annual'}, 'cash_value', 'paid_up_addition'),
}
SECTIONS = {
    'rate_table': [(1, 7, '年交保险费1000元', 'lifetime_basic_amount'),
                   (8, 457, '每1000元交清增额基本保险金额', 'lifetime_paid_up_net_premium')],
    'cash_value_table': [(1, 498, '年交保险费1000元', 'lifetime_cash'),
                         (499, 996, '交清增额基本保险金额1000元', 'lifetime_paid_up_cash')],
}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def sha(data):
    return sha256(data).hexdigest()


def receipt(path):
    return dict(path=path.relative_to(ROOT).as_posix(), sha256=sha(path.read_bytes()))


def compact(value):
    return ''.join(value.split())


def read_sources():
    sources, bodies, layouts = {}, {}, {}
    for kind, doc in DOCS.items():
        assert sha((BASE / doc['pdf']).read_bytes()) == doc['sha256']
        path = BASE / doc['layout']
        body = path.read_bytes()
        layout = json.loads(body)
        assert layout['source_sha256'] == doc['sha256'] and layout.get('document_id', doc['id']) == doc['id']
        ref = 'brochure' if kind == 'prospectus' else kind
        key = path.relative_to(ROOT).as_posix()
        layouts[ref], bodies[key] = layout, body
        sources[ref] = dict(document_id=doc['id'], document_version_id=layout['document_version_id'],
                            layout_key=key, layout_sha256=sha(body), source_sha256=doc['sha256'],
                            layout_version=layout['schema'], layout_semantic_sha256=layout.get('layout_sha256'))
    review = json.loads((BASE / DOCS['prospectus']['review']).read_bytes())
    assert review['product_id'] == PID and review['source_sha256'] == sources['brochure']['source_sha256']
    return sources, bodies, layouts


def section_rows(layout, first, last, basis):
    start = layout['tables'][first-1]
    assert start['page'] == first and basis in compact(start['grid'][0][0][0])
    for page, table in enumerate(layout['tables'][first-1:last], first):
        assert table['page'] == page
        for i, cells in enumerate(table['grid']):
            if isinstance(cells[0], list) and cells[0][0] in SEXES:
                yield table, i, [compact(c[0]) for c in cells]


def native_axis(table, row, col, raw, value):
    return [value, dict(cell_source(table, row, col), raw=raw)]


def numeric(kind, source, layout):
    doc = DOCS[kind]
    revision, = [BASE / name for name in doc['revisions']]
    structure = BASE / doc['structure']
    proof = json.loads(structure.read_bytes())
    sections = SECTIONS[kind]
    assert proof['product_id'] == PID and proof['source_sha256'] == doc['sha256']
    assert not proof['structure_replay_issues'] and not proof['structural_key_box_differences']
    assert proof['measure_intervals'] == [dict(pages=[a, b], basis_declaration_page=a, source_basis=[basis])
                                          for a, b, basis, _ in sections]
    with gzip.open(revision) as reader:
        records = iter(json.loads(line) for line in reader)
        segments, index = [], {}
        for first, last, basis, role in sections:
            name, fixed, quantity, denominator = ROLES[role]
            measure = dict(basis=1000, denominator=denominator, unit='CNY', quantity=quantity)
            _measure(measure, 'cash_value' if kind == 'cash_value_table' else 'premium_rate')
            header = cell_source(layout['tables'][first-1], 0, 0,
                                 colspan=layout['tables'][first-1]['column_count'])
            regions = []
            for table, row, raw in section_rows(layout, first, last, basis):
                item = next(records)
                assert table['page'] == item['page'] and [role, *raw[:-1]] == item['key']
                assert Decimal(raw[-1]) == Decimal(item['value']) >= 0
                sex, pay, age, *year = raw[:-1]
                axes = dict(sex=SEXES[sex], payment_years=PAYMENTS[pay], age=0 if age == AGE_ZERO else int(age))
                if year:
                    axes['policy_year'] = int(year[0])
                col = len(raw)-1
                if not regions or regions[-1]['table_id'] != table['table_id'] or regions[-1]['rows'][1] != row:
                    regions.append(dict(table_id=table['table_id'], mode='cross', rows=[row, row],
                        columns=[col, col+1], cells=[], row_axes=list(axes), column_axes=[],
                        axis_values=dict(rows={key: [] for key in axes}, columns={}), column_conditions={},
                        spans={}, exclude_rows=[], evidence=[]))
                region = regions[-1]
                region['rows'][1] += 1
                region['cells'].append([pack_cell('value', raw[-1], item['value'])])
                for j, (axis, value) in enumerate(axes.items()):
                    region['axis_values']['rows'][axis].append(native_axis(table, row, j, raw[j], value))
                key = name, tuple(sorted((fixed | axes).items()))
                assert key not in index
                index[key] = (item['value'], item['page'], row, col)
            segments.append(dict(id=name, conditions=fixed, regions=regions, measure=measure,
                                 evidence=[header], not_applicable=[]))
        assert next(records, None) is None and len(index) == doc['readable'] and doc['missing'] == 0
    version = source['layout_sha256']
    result = build_numeric_table(layout, version, version, segments, [])
    seen = {(c['segment'], tuple(sorted(c['conditions'].items()))):
            (c['value'], c['source']['page'], c['source']['row'], c['source']['column'])
            for c in iter_observations(result)}
    assert seen == index
    mapping = dict(revision=receipt(revision), structure=receipt(structure),
                   projection=dict(**receipt(BASE / doc['layout']), cells=len(seen)))
    metadata = dict(product_id=PID, document_id=doc['id'], source_sha256=doc['sha256'],
                    layout_revision_id=version, layout_version=source['layout_version'],
                    layout_sha256=version, layout_key=source['layout_key'], payload_sha256=sha(encode(result)))
    return dict(artifact_id=1 if kind == 'rate_table' else 2, source=metadata,
                storage_key=mapping['revision']['path'], result=result, verified_mapping=mapping)


def choices(rate, cash):
    groups = defaultdict(lambda: defaultdict(list))
    combos = set()
    for cell in iter_observations(rate['result'], 'base-annual'):
        a = cell['conditions']
        assert Decimal(cell['value']) > 0
        groups[a['sex']][str(a['payment_years'])].append(a['age'])
        combos.add((a['sex'], a['payment_years'], a['age']))
    def domain(artifact, segment):
        by_selection = defaultdict(set)
        for cell in iter_observations(artifact['result'], segment):
            a = cell['conditions']
            assert Decimal(cell['value']) > 0
            by_selection[a['sex'], a['payment_years'], a['age']].add(a['policy_year'])
        return by_selection
    base = domain(cash, 'base-annual')
    assert set(base) == combos and all(years == set(range(1, max(years)+1)) for years in base.values())
    assert base == domain(cash, 'paid_up_addition') == domain(rate, 'net_premium')
    return [dict(axes=dict(sex=sex), ages={pay: sorted(ages) for pay, ages in rows.items()})
            for sex, rows in groups.items()]


def role(artifact, collection, segment_id):
    segment, = [s for s in artifact['result']['segments'] if s['id'] == segment_id]
    return dict(collection=collection,
                source={key: artifact['source'][key] for key in ('document_id', 'source_sha256', 'layout_sha256', 'payload_sha256')},
                segment=segment_id, conditions=segment['conditions'], measure=segment['measure'],
                coordinate_keys=['age', 'sex', 'payment_years'])
