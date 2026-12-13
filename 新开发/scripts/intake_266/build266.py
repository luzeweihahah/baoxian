"""Rebuild and run the isolated #266 candidate against the pinned review engine."""
from pathlib import Path
import sys
import gzip
import json

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'apps/illustration-review'))
import live
import hooks266
from materials266 import BASE, DOCS, OUT, PRODUCT, choices, encode, numeric, read_sources, receipt, sha
from rules266 import block, formulas
from baoxian_api.full_illustration_runtime import project_registration
from baoxian_api.illustration_rules import digest

PACKAGE = OUT / 'published/266.json.gz'
EXAMPLES = [
    dict(age=0, sex='male', payment_mode='single', payment_years=0,
         single_premium='3424', basic_amount='200000', coverage_to_age=25),
    dict(age=0, sex='male', payment_mode='annual', payment_years=5,
         annual_premium='834', basic_amount='200000', coverage_to_age=30),
]
LABELS = ['保单年度', '到达年龄', '当年度保险费', '累计保险费', '现金价值（退保金）', '重大疾病保险金', '特定疾病保险金', '身故保险金']


def tables(layouts, refs, bindings):
    def blocks(start, stop):
        return [block(refs, layouts, 'brochure', i) for i in range(start, stop)]
    result = []
    for idx, (table, cond) in enumerate(zip(layouts['brochure']['tables'], EXAMPLES, strict=True)):
        p = 6 + idx
        assert table['page'] == p and table['header_rows'] == [0]
        grid = table['grid']
        assert [''.join(c[0].split()) for c in grid[0]] == LABELS
        start = 153 if idx else 141
        intro = blocks(start, start+3)
        context = ''.join(''.join(refs[k]['quote'].split()) for k in intro)
        assert all(word in context for word in ('刚满百天的儿子', '20万元', '人民币元',
            f"保至小张{cond['coverage_to_age']}周岁", '5年交，年交保险费834元' if idx else '一次交清保险费3424元'))
        footnotes = blocks(start+4, 167 if idx else 152)
        columns = []
        paths = [('row', 'policy_year'), ('row', 'policy_year_start_age'), ('guaranteed', 'premium'),
                 ('guaranteed', 'cumulative_premium'), ('guaranteed', 'cash_value')]
        for j, label in enumerate(LABELS):
            key = f'p{p}-header-{j}'
            def cell(row):
                return dict(source_ref='brochure', page=p, quote=grid[row][j][0],
                            reference=dict(table_id=table['table_id'], row=row, column=j))
            refs[key] = cell(0)
            evidence = [key]
            if j < len(paths):
                binding = dict(kind='metric', path=list(paths[j]))
            else:
                rule = bindings[['critical', 'specific', 'death'][j-5]]
                binding = rule['binding']
                evidence.extend(rule['refs'])
            if j == 1:
                evidence += footnotes[:2]
            if j >= 4:
                evidence.append(footnotes[2])
            if j == 4:
                evidence += blocks(136, 138)
            rounding = None
            if j >= 2:
                # Display only. The brochure shows whole yuan, without contractual rounding instructions.
                assert all(row[j][0].isdigit() for row in grid[1:])
                precision = f'p{p}-precision-{j}'
                refs[precision] = cell(1)
                rounding = dict(quantum='1', mode='ROUND_HALF_UP', evidence_ref=precision)
            columns.append(dict(column_key=f'c{j:02}', label=label, headers=[label],
                value_type='integer' if j < 2 else 'amount', category='axis' if j < 2 else 'guaranteed',
                timing='policy_year' if j == 0 else 'policy_year_start' if j < 4 else 'year_end',
                unit='year' if j < 2 else 'CNY', period=['label','label','annual','cumulative','point','point','point','point'][j],
                scenario='guaranteed', semantic_key=label, evidence_refs=evidence, binding=binding, rounding=rounding))
        region = dict(page=p, table_id=table['table_id'], rows=[1, len(grid)], year_column=0,
                      columns={col['column_key']:j for j, col in enumerate(columns)})
        result.append(dict(table_key=f"to_age_{cond['coverage_to_age']}", case_id=f'case-{idx+1}',
            title=f"示例 {idx+1} · 保至 {cond['coverage_to_age']} 周岁", source_ref='brochure',
            conditions=cond, columns=columns, regions=[region], footnotes=footnotes))
    return result


def build():
    sources, bodies, layouts = read_sources()
    rate, cash = [numeric(k, sources[k], layouts[k]) for k in ('rate_table', 'cash_value_table')]
    payment = choices(rate, cash)
    identity = dict(product_id=266, release_id=1, edition=sources['clause']['document_version_id'])
    refs = {}
    rules, bindings = formulas(sources, layouts, refs, identity)
    term_refs = [block(refs, layouts, 'clause', i) for i in range(115, 119)]
    term_refs += [block(refs, layouts, 'brochure', i) for i in range(18, 22)]
    for i in (13, 14, 16):
        block(refs, layouts, 'brochure', i)
    term = dict(kind='to_age', terminal_age_axis='coverage_to_age', boundary='policy_year_end_at_terminal_age',
                evidence_refs=term_refs)
    axis = dict(kind='integer', required=True, allowed_values=[25, 30])
    axes = dict(coverage_to_age=dict(axis, numeric_uses=['rates','cash_values'], evidence_refs=term_refs))
    definition = dict(**identity, schema='full-illustration-registration-v1', pending=[],
        release_package_sha256=rules['publication']['package_sha256'],
        sources={k:sources[k] for k in ('clause','brochure')}, evidence=refs,
        tables=tables(layouts, refs, bindings), scenario_axis_contracts=axes, contract_term=term,
        annual_adapters=rules['illustration_adapters'])
    projected = project_registration(definition, bodies)
    reg = projected['registration']
    projected['receipt'] = dict(**identity, id=1, payload_sha256=digest(reg))
    snapshot = dict(**identity, **rules, gaps=[], rates=[rate], cash_values=[cash],
        full_illustration_registration=projected, scenario_axis_contracts=axes, contract_term=reg['contract_term'])
    options = dict(axes=dict(coverage_to_age=axis), dividends=[], defaultDividend=None, curve=False,
        contract=reg['contract_term'], relationship=None, release=1, registration=1, paymentChoices=payment)
    original = projected['published_tables']
    comparison = dict(mode='initial_registration', product=266, original_snapshot_sha256=None,
        base_receipt=receipt(BASE / 'catalog.json'), merged_brochure=sources['brochure']['layout_sha256'],
        mapping_sha256={s['layout_key']:s['layout_sha256'] for s in sources.values()}, prior_registration=None,
        candidate_registration=digest(reg), prior_cells=None, candidate_cells=digest(original),
        table_count=len(original), rows=sum(len(t['rows']) for t in original),
        source_cells=sum(len(r['cells']) for t in original for r in t['rows']), full_projection=True,
        missing_layouts={}, review=receipt(BASE / DOCS['prospectus']['review']))
    return dict(options=options, snapshot=snapshot, comparison=comparison)


def attach(package):
    live.TARGETS[266] = ('intake_266', 1, 1)
    live.published_data = {266:package}.__getitem__
    live.snapshot.cache_clear()
    hooks266.install()


if __name__ == '__main__':
    blob = gzip.compress(encode(build()), mtime=0)
    package = json.loads(gzip.decompress(blob))
    attach(package)
    from verify266 import verify
    report = verify(package)
    PACKAGE.parent.mkdir(exist_ok=True, parents=True)
    PACKAGE.write_bytes(blob)
    report.update(package=receipt(PACKAGE), engine=live.PINNED_ENGINE, product=PRODUCT['name'])
    (OUT / 'verification.json').write_bytes(json.dumps(report, ensure_ascii=False, indent=2).encode())
    print(sha(blob), 'trials', len(report['trials']), 'negative', len(report['negative']),
          'original cells', sum(t['matched'] for t in report['trials'][:2]))
