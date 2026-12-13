"""Local preview of the product-specific normal death rules for 太保鑫福相伴."""
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

from build import COHORT, read


RULES = Path(__file__).with_name('product17-rules.json')
PLAIN_COLUMNS = frozenset(('c00','c01','c02','c03','c04','c06','c15','c16','c17','c18'))
FORMULA_COLUMNS = {'c05':'normal.death','c14':'normal.addition_death'}


@lru_cache(maxsize=2)
def read_layout(document_id,digest):
    from build import SEALED
    if SEALED:
        from edition_notes import paths, loaded
        for name,item in paths()['17'].items():
            if (item.get('document_id'),item.get('layout_sha256')) == (document_id,digest):
                return loaded(17,name)
        raise ValueError('发布版未提供该原件布局')
    path = COHORT / 'current-text-20261211-195538/layouts' / f"17-{document_id}-{'prospectus' if document_id == 241 else 'clause'}.json"
    body = path.read_bytes()
    if sha256(body).hexdigest() != digest:
        raise ValueError('产品预览引用的说明书或条款布局版次不一致。')
    return json.loads(body)


def citations(source, entries):
    layout = read_layout(source['document_id'],source['layout_sha256'])
    blocks = {b['block_id']:b for b in layout['blocks']}
    by_line = {(b['page_number'],b['reading_order']):b for b in layout['blocks']}
    tables = {t['table_id']:t for t in layout['tables']}
    for item in entries:
        page = item['page']
        if table_id := item.get('table_id'):
            reference = {'table_id':table_id}
            quote = '\n'.join('　'.join(cell[0] for cell in row if isinstance(cell,list)) for row in tables[table_id]['grid'])
        else:
            selected = ([blocks[key] for key in item['blocks']] if 'blocks' in item else
                        [by_line[page,line] for line in item['lines']])
            reference = {'block_ids':[b['block_id'] for b in selected]}
            quote = '\n'.join(b['raw_text'] for b in selected)
            if item.get('first_sentence'):
                quote = quote.split('。',1)[0] + '。'
        yield item['key'], {**{k:source[k] for k in ('document_id','layout_key','source_sha256','layout_sha256','layout_version')},
                            'source_ref':item['source'],'page':page,'quote':quote,'reference':reference,'role':'primary'}


def rule_citations(spec,sources):
    return [next(citations(sources[item['source']], [item])) for item in spec['evidence']]


def compact_archive_sources(publication):
    config = read(RULES)
    refs = {}
    for key,spec in config['rules'].items():
        picked = rule_citations(spec,publication['sources'])
        refs[key] = [ref for ref,_ in picked]
        for ref,citation in picked:
            publication['evidence'][ref] = {k:citation[k] for k in ('source_ref','page','quote','reference')}
    for key,item in config['column_evidence'].items():
        if not item:
            continue
        [(ref,citation)] = citations(publication['sources'][item['source']], [item])
        publication['evidence'][ref] = {k:citation[k] for k in ('source_ref','page','quote','reference')}
        refs[key] = [ref]
    for table in publication['tables']:
        for col in table['columns']:
            key = col['column_key']
            if key in PLAIN_COLUMNS or key in FORMULA_COLUMNS or key in config['column_evidence']:
                links = refs.get(FORMULA_COLUMNS.get(key,key), [])
                col['evidence_refs'] = links
                for row in table['rows']:
                    row['cells'][key]['evidence_refs'] = links


def apply_preview(snapshot):
    from baoxian_api.illustration_rules import digest

    config = read(RULES)
    projected = deepcopy(snapshot['full_illustration_registration'])
    registration = projected['registration']
    registry = deepcopy(snapshot['benefit_registry'])
    formulas = list(snapshot['formulas'])
    sources = registration['sources']
    indexes = {f['id']:i for i,f in enumerate(formulas)}
    plans = {p['result_key']:p for p in registry['bindings'] if p['product_id']==17}
    evidence_refs = {}
    for key, spec in config['rules'].items():
        plan = plans[key]
        index = indexes[plan['formula_id']]
        old = formulas[index]
        picked = rule_citations(spec,sources)
        evidence = [{k:v for k,v in citation.items() if k!='source_ref'} for _,citation in picked]
        evidence_refs[key] = [ref for ref,_ in picked]
        for ref,citation in picked:
            registration['evidence'][ref] = {k:citation[k] for k in ('source_ref','page','quote','reference')}
        definition = {**old['definition'],'branches':spec['branches'],'preview_revision':config['revision']}
        plan.update(document_id=241,branches=spec['branches'],definition_sha256=digest(definition),evidence_sha256=digest(evidence))
        formulas[index] = {**old,'document_id':241,'definition':definition,'title':spec['title'],
                           'source_text':'\n'.join(c['quote'] for c in evidence),'evidence':evidence,
                           'evidence_pages':[dict(document_id=c['document_id'],page_number=c['page'],layout_key=c['layout_key'],
                                                  reference=c['reference'],status='read') for c in evidence]}
    age = ['fact','policy_year_start_age','integer']
    pay = ['fact','payment_years','integer']
    for adapter in registration['annual_adapters']:
        if adapter['result_key']=='normal.death':
            adapter['facts'].pop('eligible',None)
            adapter['facts'].pop('paid_complete',None)
            adapter['facts'].update(age=age,payment_years=pay)
            adapter.update(evidence=formulas[indexes[plans['normal.death']['formula_id']]]['evidence'],
                           definition_sha256=plans['normal.death']['definition_sha256'],scope='正常年度末身故演示')
    # Use the same renderer and cash-role adapter with the product-specific plan.
    profiles = deepcopy(snapshot.get('fixed_cash_profiles',[]))
    for profile in profiles:
        facts = profile['result_bindings']['addition_death_benefit']['facts']
        facts.pop('eligible',None)
        facts.pop('paid_complete',None)
        facts.update(age=age,payment_years=pay)
    for table in registration['tables']:
        for col in table['columns']:
            key = col['column_key']
            if key in PLAIN_COLUMNS:
                col['evidence_refs'] = []
            if key == 'c04':
                col['binding'].update(kind='metric',path=['conditions','basic_amount'],result_key=None,facts={})
            if key == 'c06':
                col['binding']['path'] = ['guaranteed','cash_value']
            if key in FORMULA_COLUMNS:
                col['evidence_refs'] = evidence_refs[FORMULA_COLUMNS[key]]
    return {**snapshot,'formulas':formulas,'benefit_registry':registry,'fixed_cash_profiles':profiles,
            'illustration_adapters':registration['annual_adapters'],'full_illustration_registration':projected,
            'review_preview':{'revision':config['revision'],'rule_sha256':sha256(RULES.read_bytes()).hexdigest()}}


def add_calculation_trace(case,result):
    base = {r['policy_year']:(r.get('guaranteed') or {}).get('death_benefit') or {} for r in result['rows']}
    cash = {r['policy_year']:r.get('addition_death_benefit') or {}
            for r in (result.get('fixed_cash_dividend') or {}).get('rows',[])}
    for table in case['tables']:
        for col_index,col in enumerate(table['columns']):
            if col['column_key'] not in ('c05','c14'):
                continue
            traces = base if col['column_key']=='c05' else cash
            for row in table['rows']:
                trace = traces.get(row['year'],{})
                if trace.get('branch_id'):
                    row['cells'][col_index]['formula_trace'] = {k:trace[k] for k in ('result_key','branch_id','used_facts') if k in trace}


def add_dividend_sources(case,result):
    cash = {r['policy_year']:r for r in (result.get('fixed_cash_dividend') or {}).get('rows',[])}
    for table in case['tables']:
        for row in table['rows']:
            data = cash.get(row['year'],{})
            for col,cell in zip(table['columns'],row['cells']):
                key = col['column_key']
                if key in ('c08','c12'):
                    field, part, kind = (('new_addition','rate','purchase_rate') if key=='c08'
                                         else ('addition_cash_value','valuation','cash_value'))
                    value = data.get(field) or {}
                    source = ((value.get(part) or {}).get('source') or {})
                    if value.get('amount') is not None and source.get('page'):
                        cell['original_cell'] = dict(kind=kind,document_id=source['document_id'],page=source['page'])
