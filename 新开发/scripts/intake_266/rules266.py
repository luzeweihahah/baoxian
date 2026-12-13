"""Normal illustration formulas with directly verifiable evidence and scoped registry."""
from baoxian_api.benefits import validate_registry
from baoxian_api.illustration_rules import digest

from materials266 import DOCS


def fact(name, kind='decimal'):
    return ['fact', name, kind]


NORMAL = ['and', *[fact(n, 'boolean') for n in ('normal_contract', 'normal_waiting', 'no_changes', 'no_deductions')]]
AGE = fact('policy_year_start_age', 'integer')
YOUNG = ['lt', fact('age', 'integer'), 18]
BASIC = fact('basic')
RULES = {
    'critical': (dict(age=AGE, basic=fact('basic_amount')),
                 ['if', YOUNG, ['mul', BASIC, ['decimal', '2']], BASIC],
                 [*range(139, 147)], [*range(31, 39)]),
    'specific': (dict(age=AGE, basic=fact('basic_amount')),
                 ['if', YOUNG, ['mul', BASIC, ['decimal', '0.6']], ['decimal', '0']],
                 [*range(145, 153)], [*range(40, 45)]),
    'death': (dict(paid=fact('cumulative_premium'), cash=fact('cash_value')),
              ['max', fact('paid'), fact('cash')],
              [153, 154, 156, 217], [45, 46, 47, 147, 159]),
}


def block(evidence, layouts, ref, i):
    entry = layouts[ref]['blocks'][i]
    key = f'{ref}-{i}'
    evidence[key] = dict(source_ref=ref, page=entry['page_number'], quote=entry['raw_text'],
                         reference=dict(block_id=entry['block_id']))
    return key


def formulas(sources, layouts, evidence, identity):
    registration = {}
    bindings, settlements, formulas, adapters, nodes = [], [], [], [], []
    source_hashes = {str(doc['id']): doc['sha256'] for doc in DOCS.values()}
    package = digest(dict(rules=RULES, normal=NORMAL, sources=sources, identity=identity))
    registry = dict(version=1, bindings=bindings, settlements=settlements)
    rounding = dict(mode='ROUND_HALF_UP', scale=8)
    pages_read = {'clause': set(), 'brochure': set()}
    for number, (name, (inputs, amount, clause_ids, brochure_ids)) in enumerate(RULES.items(), 1):
        key = 'normal.' + name
        refs, citations, pages = [], [], []
        for ref, indexes in [('clause', clause_ids), ('brochure', brochure_ids)]:
            src, layout = sources[ref], layouts[ref]
            for i in indexes:
                label = block(evidence, layouts, ref, i)
                refs.append(label)
                cite = evidence[label]
                page = cite['page']
                pages_read[ref].add(page)
                citations.append(dict(document_id=src['document_id'], layout_key=src['layout_key'],
                    layout_version=src['layout_version'], layout_sha256=src['layout_sha256'],
                    source_sha256=src['source_sha256'], page=page, quote=cite['quote'],
                    reference=cite['reference'], role='primary' if ref == 'clause' else 'supporting'))
                pages.append(dict(status='read', document_id=src['document_id'], layout_key=src['layout_key'],
                    page_number=page, page=layout['pages'][page-1], reference=cite['reference'], entry=layout['blocks'][i]))
        facts = dict(inputs, eligible=NORMAL)
        registration[name] = dict(binding=dict(kind='benefit_result', result_key=key, facts=facts), refs=refs)
        branches = [dict(id='normal', when=fact('eligible', 'boolean'), amount=amount)]
        deps = [dict(kind='policy_input', name=n) for n in facts]
        definition = dict(kind='product_adaptation', custom=True, version=1, edition=identity['edition'],
            result_key=key, group_key=key, group_result=key, dependencies=deps, branches=branches,
            output=dict(kind='decimal', unit='CNY'), rounding=rounding,
            adaptation_sha256=digest(dict(branches=branches, facts=facts, sources=source_hashes)),
            external_publication=dict(package_id=1, package_sha256=package))
        doc = sources['clause']['document_id']
        position = dict(bbox=pages[0]['entry']['bounding_box'])
        formulas.append(dict(id=number, product_id=266, document_id=doc, title=key, topic=key,
            source_position=dict(page=pages[0]['page_number'], location=position, result_location=position),
            source_text=''.join(c['quote'] for c in citations if c['document_id'] == doc),
            review_status='supported', definition=definition, evidence=citations, evidence_pages=pages))
        nodes.append(dict(formula_id=number, document_id=doc, title=key, definition=definition,
                          dependencies=deps, evidence=citations, issues=[]))
        bindings.append(dict(product_id=266, document_id=doc, formula_id=number, result_key=key, group_key=key,
            definition_sha256=digest(definition), evidence_sha256=digest(citations), branches=branches, rounding=rounding))
        settlements.append(dict(product_id=266, group_key=key, rounding=rounding,
                                branches=[dict(id='declared_result', amount=['result', key])]))
        if name == 'death':
            adapters.append(dict(version=1, product_id=266, edition=identity['edition'], metric='death_benefit',
                result_key=key, definition_sha256=digest(definition), adaptation_sha256=definition['adaptation_sha256'],
                applicable_when=NORMAL, required_sources=source_hashes, facts=facts, evidence=citations,
                cash_equivalence=citations[-2:], not_applicable_metrics=['benefit', 'cumulative_benefit'],
                scope='正常演示，身故独立按年度末计算，无定期生存给付。'))
    validate_registry(registry)
    ids = {f['title']: f['id'] for f in formulas}
    scope = dict(included=list(ids), pending=[], complete=False)
    reading = {str(sources[k]['document_id']): dict(sources[k], pages=sorted(v), complete=False)
               for k, v in pages_read.items()}
    coverage = {k: dict(unresolved=[], missing_pages=[], source_unit_ids=[k], correct_unit_ids=[k]) for k in ids}
    publication = dict(**identity, status='candidate', registry=registry, package_id=1, package_sha256=package,
        release_sequence=1, formula_ids=list(ids.values()), result_ids=ids, execution_ready=True,
        group_results={k:k for k in ids}, declared_scope=scope, published_scope=scope, reading_scope=reading,
        extraction_coverage=coverage, template_versions={}, external_models={}, approved_result_keys=list(ids),
        uncovered_result_keys=[], dependency_formula_ids=[])
    tree = dict(**identity, roots=list(ids.values()), dependencies_resolved=True, nodes=nodes,
                scope=scope, template_versions={})
    return dict(formulas=formulas, benefit_registry=registry, publication=publication, tree=tree,
                illustration_adapters=adapters), registration
