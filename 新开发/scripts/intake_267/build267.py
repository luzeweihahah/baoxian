"""Rebuild and verify the independent #267 snapshot with release-04."""
from pathlib import Path
import gzip
import json
import sys

RELEASE = Path(__file__).resolve().parents[2] / '.runtime/codex-cutover-20261212/release-04'
sys.path.insert(0, str(RELEASE / 'app'))
import build as review_build
review_build.OUTPUT = RELEASE
review_build.COHORT = RELEASE / 'citations'
import live
import published_hooks

from baoxian_api.direct_addition import registered_addition_profiles
from baoxian_api.full_illustration_runtime import project_registration
from baoxian_api.illustration_rules import digest

from materials267 import (BASE, CONDITIONS, DISCLOSURE, DOCS, EXAMPLE, OUT, PID, PRODUCT, SCENARIO,
                          choices, compact, encode, numeric, read_sources, receipt, role)
from rules267 import block, formulas, grid_evidence

PACKAGE = OUT / 'published/267.json.gz'


def case_table(layouts, evidence, formulas_by_name, scope, footnotes):
    table, = [table for table in layouts['brochure']['tables'] if table['page'] == 7]
    rows = table['grid']
    assert len(rows) == 18 and all(len(row) == 18 for row in rows) and table['header_rows'] == [0, 1]
    parents = ['保单年度', '到达年龄', '当年度保险费', '累计保险费', '基本保险金额对应的现金价值',
               '基本保险金额对应的身故或全残保险金', '当年度交清增额基本保险金额', '累计交清增额基本保险金额',
               '交清增额现金价值', '交清增额身故或全残保险金', '总现金价值（退保金）', '总身故或全残保险金']
    assert [compact(c[0]) for c in rows[0] if isinstance(c, list)] == parents
    assert [compact(c[0]) for c in rows[1][6:]] == ['保证利益','红利利益'] * 6
    assert all(cell[0].isdigit() for row in rows[2:] for cell in row)
    specs = {
        0: ('row', 'policy_year'), 1: ('row', 'policy_year_start_age'), 2: ('guaranteed', 'premium'),
        3: ('guaranteed', 'cumulative_premium'), 4: ('guaranteed', 'cash_value'),
        7: ('row', 'direct_addition', 'annual_addition'), 9: ('row', 'direct_addition', 'cumulative_addition'),
        11: ('row', 'direct_addition', 'addition_cash_value'),
    }
    results = {5: 'base_death', 6: 'zero', 8: 'zero', 10: 'zero', 12: 'zero', 13: 'addition_death'}
    totals = {14: ['c04','c10'], 15: ['c04','c11'], 16: ['c05','c12'], 17: ['c05','c13']}
    columns = []
    for j in range(len(rows[0])):
        headers = [parents[j if j < 6 else (j-6)//2+6]]
        refs = [grid_evidence(evidence, 'brochure', table, 0, j if j < 6 else j-j%2)]
        illustrated = j >= 6 and j%2 == 1
        if j >= 6:
            headers.append(compact(rows[1][j][0]))
            refs.append(grid_evidence(evidence, 'brochure', table, 1, j))
        if j in specs:
            binding = dict(kind='metric', path=list(specs[j]))
        elif j in results:
            rule = formulas_by_name[results[j]]
            binding = dict(rule['binding'])
            refs.extend(rule['refs'])
        else:
            binding = dict(kind='sum', components=totals[j])
        if j == 1:
            refs.append(footnotes[0])
        if j == 4:
            refs.extend(['brochure-89', footnotes[1], footnotes[2]])
        if j in (7, 9, 11):
            refs.extend(['brochure-144', 'brochure-145', 'brochure-146', footnotes[2]])
        if j >= 14:
            refs.append(footnotes[3 if j < 16 else 4])
        if j in (11, 13, 15, 17):
            # Rounded disclosed inputs can yield a one-yuan difference. Keep calculated figures in the trace.
            binding['published_display'] = dict(version=1, strategy='published_primary', condition_scope=scope,
                evidence_refs=['brochure-193', 'brochure-194', footnotes[5]])
        rounding = dict(quantum='1', mode='ROUND_HALF_UP', evidence_ref=footnotes[5]) if j >= 2 else None
        category = 'axis' if j < 2 else 'total' if j >= 14 else 'non_guaranteed' if illustrated else 'guaranteed'
        period = 'label' if j < 2 else 'annual' if j in (2, 6, 7) else 'cumulative' if j in (3, 8, 9) else 'point'
        unit = 'year' if j < 2 else 'sum_assured_CNY' if 6 <= j <= 9 else 'CNY'
        columns.append(dict(column_key=f'c{j:02}', label=headers[0], headers=headers, unit=unit, period=period,
            value_type='integer' if j < 2 else 'amount', category=category, rounding=rounding,
            timing='policy_year' if j == 0 else 'policy_year_start' if j < 4 else 'year_end',
            scenario='illustrated' if illustrated else 'guaranteed', semantic_key=' / '.join(headers),
            evidence_refs=list(dict.fromkeys(refs)), binding=binding))
    region = dict(page=7, table_id=table['table_id'], rows=[2, len(rows)], year_column=0,
                  columns={col['column_key']:j for j, col in enumerate(columns)})
    return dict(table_key='case-1:page-7', case_id='case-1', title='保险利益演示', source_ref='brochure',
                conditions=EXAMPLE, columns=columns, regions=[region], footnotes=footnotes)


def build():
    sources, bodies, layouts = read_sources()
    rate, cash = [numeric(k, sources[k], layouts[k]) for k in ('rate_table', 'cash_value_table')]
    payment_choices = choices(rate, cash)
    identity = dict(product_id=PID, release_id=1, edition=sources['clause']['document_version_id'])
    evidence = {}
    rules, bindings = formulas(identity, sources, layouts, evidence)
    term_evidence = [block(evidence, layouts, ref, i) for ref, i in [('clause',108), ('clause',109), ('brochure',23), ('brochure',24)]]
    for i in (18, 19, 21, 142, 144, 145, 146, 147, 193, 194, 195):
        block(evidence, layouts, 'brochure', i)
    footnotes = [block(evidence, layouts, 'brochure', i) for i in [*range(213, 219), 220, 221]]
    intro = compact(evidence['brochure-193']['quote'] + evidence['brochure-194']['quote'])
    assert all(s in intro for s in ('40周岁的张女士', '5年交', '年交保险费10万元', '438400元', '保至终身'))
    term = dict(kind='whole_life', evidence_refs=term_evidence)
    scope = dict(EXAMPLE, dividend_scenario=DISCLOSURE, dividend_scenario_id=SCENARIO)
    table = case_table(layouts, evidence, bindings, scope, footnotes)
    scenario = dict(version=1, product_id=PID, edition=identity['edition'], scenario_id=SCENARIO,
        reference_case=dict(table_key=table['table_key'], case_id=table['case_id'], source_ref='brochure',
                            annual_addition_column='c07', cumulative_addition_column='c09'),
        cash_value=role(cash, 'cash_values', 'paid_up_addition'),
        required_sources={str(src['document_id']):src['source_sha256'] for src in sources.values()},
        timing='as_published_year_end', timing_evidence_refs=[footnotes[2]],
        condition_scope=CONDITIONS, scope_evidence_refs=['brochure-193','brochure-194'])
    definition = dict(**identity, schema='full-illustration-registration-v1', pending=[],
        release_package_sha256=rules['publication']['package_sha256'],
        sources={k:sources[k] for k in ('clause','brochure')}, evidence=evidence, tables=[table],
        contract_term=term, annual_adapters=rules['illustration_adapters'], addition_scenarios=[scenario])
    projected = project_registration(definition, bodies)
    reg = projected['registration']
    projected['receipt'] = dict(**identity, id=1, payload_sha256=digest(reg))
    snapshot = dict(**identity, **rules, gaps=[], rates=[rate], cash_values=[cash],
        full_illustration_registration=projected, scenario_axis_contracts={}, contract_term=reg['contract_term'],
        direct_addition_profiles=registered_addition_profiles(projected),
        paid_up_purchase_role=role(rate, 'rates', 'net_premium'))
    from hooks267 import policy
    options = dict(axes={}, dividends=[dict(kind=DISCLOSURE, id=SCENARIO, pay=5, method='addition')],
        defaultDividend=None, dividendPolicy=policy(), curve=True, contract=reg['contract_term'], relationship=None,
        release=1, registration=1, paymentChoices=payment_choices)
    original, = projected['published_tables']
    comparison = dict(mode='initial_registration', product=PID, original_snapshot_sha256=None,
        base_receipt=receipt(BASE / 'catalog.json'), merged_brochure=sources['brochure']['layout_sha256'],
        mapping_sha256={s['layout_key']:s['layout_sha256'] for s in sources.values()}, prior_registration=None,
        candidate_registration=digest(reg), prior_cells=None, candidate_cells=digest([original]),
        table_count=1, rows=len(original['rows']), source_cells=sum(len(r['cells']) for r in original['rows']),
        full_projection=True, missing_layouts={}, review=receipt(BASE / DOCS['prospectus']['review']))
    return dict(options=options, snapshot=snapshot, comparison=comparison)


def attach(package):
    import hooks267
    published_hooks.install()
    live.TARGETS[PID] = ('intake_267', 1, 1)
    live.published_data = {PID:package}.__getitem__
    live.snapshot.cache_clear()
    hooks267.install()


if __name__ == '__main__':
    from verify267 import verify
    package = build()
    blob = gzip.compress(encode(package), compresslevel=4, mtime=0)
    package = json.loads(gzip.decompress(blob))
    attach(package)
    report = verify(package)
    PACKAGE.parent.mkdir(exist_ok=True, parents=True)
    temp = PACKAGE.with_suffix('.gz.tmp')
    temp.write_bytes(blob)
    temp.replace(PACKAGE)
    report.update(package=receipt(PACKAGE), engine=live.PINNED_ENGINE, product=PRODUCT['name'])
    (OUT / 'verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(report['package']['sha256'], 'trials', len(report['trials']), 'original cells', report['original']['matched'])
