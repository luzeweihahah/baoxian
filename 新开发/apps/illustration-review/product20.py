"""友邦盛世经典众享版 2026，成人正常年度演示的本地预览。"""
from copy import deepcopy
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
import json

from build import COHORT


@lru_cache(maxsize=1)
def excerpts(layout_sha):
    from build import SEALED, read
    if SEALED:
        from edition_notes import paths, OUT
        if paths()['20']['brochure']['layout_sha256'] != layout_sha:
            raise ValueError('说明书版次不符')
        return read(OUT/'20.excerpts.json')
    path = COHORT / 'current-text-20261211-195538/layouts/20-202-prospectus.json'
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != layout_sha:
        raise ValueError('友邦说明书版次有变，请重新定位公式。')
    layout = json.loads(raw)
    blocks = {(b['page_number'], b['reading_order']): b for b in layout['blocks']}

    def quote(page, lines, part=None):
        picked = [blocks[page, line] for line in lines]
        text = ''.join(b['raw_text'] for b in picked)
        if part == 'death':
            text = text.split('；')[1]
        if part == 'cash':
            text = text.split('；')[0].removeprefix('6、本利益演示表中，') + '。'
        return dict(source_ref='brochure', page=page, quote=text,
                    reference=dict(block_ids=[b['block_id'] for b in picked]))

    ratios = next(t for t in layout['tables'] if t['table_id']=='88f988806ba83bbcf24f7b26c622744a67247a08f6d0b60285496ebdb2bf8eb6')
    return {
        'base_before': quote(2, range(2,6)),
        'base_paid': quote(2, range(6,11)),
        'ratio': dict(source_ref='brochure', page=2, reference=dict(table_id=ratios['table_id'], rows=[1,2,3]),
                      quote='　'.join(f'{a[0]} {b[0]}' for a,b in ratios['grid'][1:4])),
        'addition_before': quote(3, range(30,34)),
        # The exponent was parsed above the first factor in this PDF.
        'addition_paid': quote(3, [34,35,37,36,38,39,40]),
        'death_sum': quote(8, [46,47], 'death'),
        'cash_sum': quote(8, [46], 'cash')
    }


def apply_preview(snapshot):
    """Keep the registered amount expressions and use only the applicable payment branch."""
    from baoxian_api.illustration_rules import digest

    projected = deepcopy(snapshot['full_illustration_registration'])
    reg = projected['registration']
    source = reg['sources']['brochure']
    refs = excerpts(source['layout_sha256'])
    registry = deepcopy(snapshot['benefit_registry'])
    formulas = list(snapshot['formulas'])
    index = {f['id']:i for i,f in enumerate(formulas)}
    plans = {p['result_key']:p for p in registry['bindings'] if p['product_id']==20}
    keys = {'normal.adult_death': ['base_before','base_paid','ratio'],
            'addition.adult_death': ['addition_before','addition_paid'],
            'normal.total_death_with_addition': ['death_sum']}
    for key, names in keys.items():
        plan = plans[key]
        i = index[plan['formula_id']]
        old = formulas[i]
        amount = plan['branches'][0]['amount']
        adult = ['gte',['fact','20_issue_age','integer'],18]
        if key == 'normal.total_death_with_addition':
            branches = [dict(id='base_plus_addition',when=adult,amount=amount)]
        else:
            # The pinned plans already carry both maxima. Drop the separate speculative
            # test that refused years n and n+1 if the third term won the comparison.
            op, paid, after, before = amount
            if op != 'if' or paid != ['gte',['fact','20_year','integer'],['fact','20_pay','integer']]:
                raise ValueError('交费时点已变，请重新核对身故给付分支。')
            branches = [dict(id='adult_from_payment_end',when=['and',adult,paid],amount=after),
                        dict(id='adult_before_payment_end',when=adult,amount=before)]
        citations = [{**{k:source[k] for k in ('document_id','layout_key','source_sha256','layout_sha256','layout_version')},
                      **{k:refs[name][k] for k in ('page','quote','reference')},'role':'primary'} for name in names]
        definition = {**old['definition'],'branches':branches}
        plan.update(document_id=202,branches=branches,definition_sha256=digest(definition),evidence_sha256=digest(citations))
        formulas[i] = {**old,'document_id':202,'definition':definition,'evidence':citations,
                       'source_text':'\n'.join(e['quote'] for e in citations),
                       'evidence_pages':[dict(document_id=202,page_number=e['page'],layout_key=e['layout_key'],
                                              reference=e['reference'],status='read') for e in citations]}
    for adapter in reg['annual_adapters']:
        if adapter['result_key']=='normal.adult_death':
            plan = plans[adapter['result_key']]
            adapter.update(definition_sha256=plan['definition_sha256'],
                           evidence=formulas[index[plan['formula_id']]]['evidence'])
            adapter['facts'].pop('20_normal',None)
            adapter['facts']['20_event_age'] = ['fact','policy_year_start_age','integer']
    for table in reg['tables']:
        for col in table['columns']:
            if col['column_key']=='total_death_d':
                facts = col['binding']['facts']
                for name in ('20_normal','20_cash','20_paid','20_event_age','20_basic'):
                    facts.pop(name,None)
    return {**snapshot,'benefit_registry':registry,'formulas':formulas,
            'full_illustration_registration':projected,'illustration_adapters':reg['annual_adapters'],
            'review_preview':dict(revision='20-normal-adult-v1')}


def explain(case, result):
    """Attach only the current branch, after formatting, for both archive and trial."""
    case['evidence'] = excerpts(case['sources']['brochure']['layout_sha256'])
    base = {r['policy_year']:r for r in result['rows']}
    # This is a scope note, not a discrepancy with the original case.
    case['pending'] = [x for x in case['pending'] if x.get('reason') != 'direct_addition_original_conditions_only']
    if case.get('scenario_reason') == 'direct_addition_conditions_outside_registered_scope':
        case['scenario_page'] = 5
        case['scenario_note'] = '说明书第 5–8 页的增额红利仅披露了男性 40 岁、5 年交、年交 10 万元的金额。当前条件下可算保证利益，缺少对应的增额红利，红利栏及其合计留空。'
    additions = {r['policy_year']:r for r in (result.get('direct_addition') or {}).get('rows',[])}
    for table in case['tables']:
        for col in table['columns']:
            col.pop('evidence_refs',None)
            if col['column_key'] in ('premium','cumulative_premium'):
                col['display_decimals'] = 2
        for row in table['rows']:
            n = row['year']
            data = base[n]
            death = (data.get('guaranteed') or {}).get('death_benefit') or {}
            cells = {c['column_key']:v for c,v in zip(table['columns'],row['cells'],strict=True)}
            for v in cells.values():
                v.pop('evidence_refs',None)
            for key in ('annual_addition_d','cumulative_addition_d'):
                cell = cells[key]
                if cell.get('amount') is not None and cell.get('original'):
                    cell['display_origin'] = 'published_same_conditions'
                    cell['status'] = 'original'
            paid = n >= (case['conditions'].get('payment_years') or 0)
            stage = 'paid' if paid else 'before'
            factor = f' × 1.0175^{n-1}' if n > 1 else ''
            if death.get('amount') is not None:
                age = data['policy_year_start_age']
                ratio = 160 if age<=40 else 140 if age<=60 else 120
                formula = f'保证现金价值、累计保费 × {ratio}%'
                if paid:
                    formula += '、基本保额' + factor
                cells['total_death_g'].update(
                    formula=f'本年到达年龄 {age} 岁。{formula}，取最大值。',
                    evidence_refs=['base_'+stage,'ratio'],
                    formula_trace=dict(branch_id='adult_from_payment_end' if paid else 'adult_before_payment_end'))
            if not cells['total_death_d']['gap'] and death.get('amount') is not None:
                formula = '增额现金价值、累计增额红利 ÷ 基本保额 × 保证身故金额'
                if paid:
                    formula += '、累计增额红利' + factor
                cells['total_death_d'].update(
                    formula='保证身故金额 ＋ 增额给付。\n'+formula+'，取最大值作为增额给付。',
                    evidence_refs=['death_sum','addition_'+stage])
            if not cells['total_cash_d']['gap']:
                cells['total_cash_d'].update(formula='保证现金价值 ＋ 累计增额红利的现金价值。',evidence_refs=['cash_sum'])
            addition = additions.get(n) or {}
            valuation = (addition.get('addition_cash_value') or {}).get('valuation') or {}
            source = valuation.get('source') or {}
            if source.get('page') and valuation.get('amount') is not None:
                cumulative = addition['cumulative_addition']['amount']
                cells['addition_cash_d'].update(
                    formula=f'累计增额红利 × 每千元现价值 ÷ 1,000\n{Decimal(cumulative):,f} × {valuation["amount"]} ÷ 1,000',
                    original_cell=dict(kind='addition_cash',document_id=source['document_id'],page=source['page']))
