"""Register base and incremental year-end benefits from this edition."""
from baoxian_api.benefits import validate_registry
from baoxian_api.illustration_rules import digest

from materials267 import PID, compact


def fact(name, kind='decimal'):
    return ['fact', name, kind]


def decimal(value):
    return ['decimal', value]


NORMAL = ['and', *[fact(name, 'boolean') for name in ('normal_contract', 'normal_waiting', 'no_changes', 'no_deductions')]]
AGE = fact('age', 'integer')
YEAR = fact('year', 'integer')
PAY = fact('pay', 'integer')
TIMING = dict(age=fact('policy_year_start_age', 'integer'), year=fact('policy_year', 'integer'),
              pay=fact('payment_years', 'integer'))
YOUNG = ['lt', AGE, 18]
PAYING = ['lte', YEAR, PAY]
FACTOR = ['pow', decimal('1.0175'), ['sub', YEAR, 1]]
CASH, PAID, BASIC = (fact(key) for key in ('cash', 'paid', 'basic'))
ADD_CASH, ADD_BASIC = (fact(key) for key in ('addition_cash', 'addition_basic'))
PROPORTION = ['if', ['lte', AGE, 40], decimal('1.6'),
              ['if', ['lte', AGE, 60], decimal('1.4'), decimal('1.2')]]
ADULT_BASE = ['mul', PAID, PROPORTION]


def block(evidence, layouts, source, number):
    entry = layouts[source]['blocks'][number]
    key = f'{source}-{number}'
    evidence[key] = dict(source_ref=source, page=entry['page_number'], quote=entry['raw_text'],
                         reference=dict(block_id=entry['block_id']))
    return key


def grid_evidence(evidence, source, table, row, col):
    key = f'{source}-p{table["page"]}-t{table["table_id"][:8]}-{row}-{col}'
    evidence[key] = dict(source_ref=source, page=table['page'], quote=table['grid'][row][col][0],
                         reference=dict(table_id=table['table_id'], row=row, column=col))
    return key


def formula_rules(evidence, layouts):
    def blocks(source, indexes):
        return [block(evidence, layouts, source, i) for i in indexes]

    def cells(source, table, rows):
        return [grid_evidence(evidence, source, layouts[source]['tables'][table], i, 1) for i in rows]

    for source in ('clause', 'brochure'):
        assert [compact(row[1][0]) for row in layouts[source]['tables'][0]['grid'][1:]] == ['160%', '140%', '120%']
        assert all('1.75%' in layouts[source]['tables'][i]['grid'][2][1][0] for i in (1, 2))
    base = blocks('clause', [*range(131, 144), *range(145, 149), 150, 151, *range(153, 157)])
    base += cells('clause', 0, range(1, 4)) + cells('clause', 1, [2])
    base += blocks('brochure', [*range(27, 40), 41, *range(43, 48), *range(49, 53), 213, 214, 215])
    base += cells('brochure', 0, range(1, 4)) + cells('brochure', 1, [2])
    additional = blocks('clause', [*range(196, 208), 209]) + cells('clause', 2, [2])
    additional += blocks('brochure', [*range(151, 162), 164, 215]) + cells('brochure', 2, [2])
    cash = blocks('clause', [218, 219, 220, 221]) + blocks('brochure', [88, 89, 90, 91, 92, 93, 94, 215])
    zero = blocks('brochure', [6, 7, 8, 9, 214, 220, 221])
    return {
        'base_death': (dict(TIMING, basic=fact('basic_amount'), paid=fact('cumulative_premium'), cash=fact('cash_value')),
            ['if', YOUNG, ['max', PAID, CASH], ['if', PAYING, ['max', ADULT_BASE, CASH],
                                                ['max', ADULT_BASE, ['mul', BASIC, FACTOR], CASH]]], base),
        'addition_death': (dict(TIMING, addition_basic=fact('direct_cumulative_addition'),
                                addition_cash=fact('direct_addition_cash_value')),
            ['if', ['or', YOUNG, PAYING], ADD_CASH, ['max', ['mul', ADD_BASIC, FACTOR], ADD_CASH]], additional),
        'zero': ({}, decimal('0'), zero),
    }, cash


def formulas(identity, sources, layouts, evidence):
    rules, cash_refs = formula_rules(evidence, layouts)
    source_hashes = {str(src['document_id']): src['source_sha256'] for src in sources.values()}
    package_sha = digest(dict(rules=rules, normal=NORMAL, sources=sources, identity=identity))
    bindings, settlements, adapters, formulas, nodes = [], [], [], [], []
    columns = {}
    pages_read = {'clause': set(), 'brochure': set()}
    rounding = dict(mode='ROUND_HALF_UP', scale=8)

    def citations(refs):
        quoted, pages = [], []
        for key in refs:
            cite = evidence[key]
            ref, page, position = cite['source_ref'], cite['page'], cite['reference']
            source = sources[ref]
            pages_read[ref].add(page)
            quoted.append(dict(document_id=source['document_id'], layout_key=source['layout_key'],
                layout_version=source['layout_version'], layout_sha256=source['layout_sha256'],
                source_sha256=source['source_sha256'], page=page, quote=cite['quote'], reference=position,
                role='primary' if ref=='clause' else 'supporting'))
            pages.append(dict(status='read', document_id=source['document_id'], layout_key=source['layout_key'],
                              page_number=page, reference=position, page=layouts[ref]['pages'][page-1]))
        return quoted, pages

    for number, (name, (inputs, value, refs)) in enumerate(rules.items(), 1):
        key = 'normal.' + name
        quoted, pages = citations(refs)
        facts = dict(inputs, eligible=NORMAL)
        branches = [dict(id='normal', when=fact('eligible', 'boolean'), amount=value)]
        deps = [dict(kind='policy_input', name=name) for name in facts]
        definition = dict(kind='product_adaptation', custom=True, version=1, edition=identity['edition'],
            result_key=key, group_key=key, group_result=key, dependencies=deps, branches=branches,
            output=dict(kind='decimal', unit='CNY'), rounding=rounding,
            adaptation_sha256=digest(dict(branches=branches, facts=facts, sources=source_hashes)),
            external_publication=dict(package_id=1, package_sha256=package_sha))
        doc = quoted[0]['document_id']
        first = evidence[refs[0]]
        source_text = ''.join(cite['quote'] for cite in quoted if cite['document_id']==doc)
        position = dict(block_id=first['reference']['block_id'])
        formulas.append(dict(id=number, product_id=PID, document_id=doc, title=key, topic=key,
            source_position=dict(page=first['page'], location=position, result_location=position),
            source_text=source_text, review_status='supported', definition=definition,
            evidence=quoted, evidence_pages=pages))
        nodes.append(dict(formula_id=number, document_id=doc, title=key, definition=definition,
                          dependencies=deps, evidence=quoted, issues=[]))
        bindings.append(dict(product_id=PID, document_id=doc, formula_id=number, result_key=key, group_key=key,
            definition_sha256=digest(definition), evidence_sha256=digest(quoted), branches=branches, rounding=rounding))
        settlements.append(dict(product_id=PID, group_key=key, rounding=rounding,
                                branches=[dict(id='declared_result', amount=['result', key])]))
        columns[name] = dict(binding=dict(kind='benefit_result', result_key=key, facts=facts), refs=refs)
        if name == 'base_death':
            adapters.append(dict(version=1, product_id=PID, edition=identity['edition'], metric='death_benefit',
                result_key=key, definition_sha256=digest(definition), adaptation_sha256=definition['adaptation_sha256'],
                applicable_when=NORMAL, required_sources=source_hashes, facts=facts, evidence=quoted,
                cash_equivalence=citations(cash_refs)[0], timing_facts=['age', 'year', 'pay'],
                not_applicable_metrics=['benefit','cumulative_benefit'],
                scope='按正常合同保单年度末演示基础身故或全残保险金。'))
    registry = dict(version=1, bindings=bindings, settlements=settlements)
    validate_registry(registry)
    ids = {f['title']: f['id'] for f in formulas}
    scope = dict(included=list(ids), pending=[], complete=False)
    reading = {str(sources[k]['document_id']): dict(sources[k], pages=sorted(v), complete=False)
               for k, v in pages_read.items()}
    coverage = {k:dict(unresolved=[], missing_pages=[], source_unit_ids=[k], correct_unit_ids=[k]) for k in ids}
    publication = dict(**identity, status='candidate', registry=registry, package_id=1, package_sha256=package_sha,
        release_sequence=1, formula_ids=list(ids.values()), result_ids=ids, execution_ready=True,
        group_results={k:k for k in ids}, declared_scope=scope, published_scope=scope, reading_scope=reading,
        extraction_coverage=coverage, template_versions={}, external_models={}, approved_result_keys=list(ids),
        uncovered_result_keys=[], dependency_formula_ids=[])
    tree = dict(**identity, roots=list(ids.values()), dependencies_resolved=True, nodes=nodes,
                scope=scope, template_versions={})
    return dict(formulas=formulas, benefit_registry=registry, publication=publication, tree=tree,
                illustration_adapters=adapters), columns
