"""Normal-year illustration for the documented 康宁保 main/rider pair."""
from decimal import Decimal
import re

from build import OUTPUT, read


PAIR = {114,115}
RIDER_RELATIONSHIPS = {
    114: dict(main=114,rider=115,plan='demonstration.critical_illness_combination',evidence_document=577,page=5),
    115: dict(main=114,rider=115,plan='demonstration.critical_illness_combination',evidence_document=577,page=5),
    217: dict(main_name='平安御享禧越终身寿险（分红型）',rider=217,evidence_document=881,page=8,
              reason='说明书已明确主险，当前隔离登记缺主险同版可执行发布，生命尊严金缺主险保证身故金额与现价。'),
}


def amount(row, key):
    cell = (row.get('guaranteed') or {}).get(key) or {}
    if cell.get('status') in ('calculated','value','valid_zero') and cell.get('amount') is not None:
        return str(cell['amount'])
    return None


def display_cell(value, ref, reason='paired_source_amount_unavailable'):
    if value is None:
        return dict(status='missing_input',gap=True,reason=reason,source_ref=ref)
    return dict(status='calculated',gap=False,amount=value,source_ref=ref)


def combine(main, rider, rider_snapshot, fields):
    from baoxian_api.benefits import BenefitInput, calculate_benefits

    relationship = RIDER_RELATIONSHIPS[115]
    plans = [p for p in rider_snapshot.get('benefit_registry',{}).get('bindings',[])
             if p['product_id'] == 115 and p['result_key'] == relationship['plan']]
    plan = plans[0] if len(plans) == 1 else None
    main_rows = {r['policy_year']:r for r in main.get('rows',[])}
    rider_rows = {r['policy_year']:r for r in rider.get('rows',[])}
    columns = [dict(column_key=key,label=label,unit='CNY',category='guaranteed') for key,label in
               [('main_death','主险身故保障'),('main_cash','主险现金价值'),('rider_death','附险身故保障'),
                ('rider_cash','附险现金价值'),('combined_ci','主附险重大疾病保障')]]
    rows = []
    for year in sorted(main_rows.keys() | rider_rows.keys()):
        m, r = main_rows.get(year,{}), rider_rows.get(year,{})
        main_death, main_cash = amount(m,'death_benefit'), amount(m,'cash_value')
        rider_death, rider_cash = amount(r,'death_benefit'), amount(r,'cash_value')
        paid = r.get('cumulative_premium')
        basic = rider.get('basic_amount')
        result = None
        if plan and all(v is not None for v in (main_death,rider_death,rider_cash,paid,basic)):
            request = BenefitInput(group_keys=[plan['group_key']],mode='normal',facts={
                '115_main_demo_death':main_death,'115_rider_demo_death':rider_death,'115_cash':rider_cash,
                '115_basic':str(basic),'115_paid':str(paid),'115_age':fields['age'],'115_year':year,
                '115_pay':fields['payment_years'],'115_terminal':fields['terminal'],'115_normal':True})
            group = calculate_benefits(115,rider_snapshot,request)['groups'][0]
            result = next((c for c in group['components'] if c['result_key']==plan['result_key']),None)
        combined = result.get('amount') if result and result.get('status') in ('calculated','valid_zero') else None
        combined_cell = display_cell(combined,'rider_clause',(result or {}).get('reason') or 'paired_critical_illness_inputs_missing')
        combined_cell['evidence_refs'] = ['pair-ci']
        cells = [display_cell(main_death,'main_brochure'),display_cell(main_cash,'main_brochure'),
                 display_cell(rider_death,'rider_brochure'),display_cell(rider_cash,'rider_brochure'),combined_cell]
        rows.append(dict(year=year,cells=cells))
    missing = sum(c['gap'] for row in rows for c in row['cells'])
    return dict(table_key='main-rider-pair',title='主险与附险联合演示',source_ref='rider_clause',paired=True,
                columns=columns,rows=rows,missing=missing,footnote_text=[dict(
                    text='重疾保障按附险基本保额与主险、附险身故金额之和两者取大。本列展示独立的重疾情景。',
                    page=5,source_ref='rider_clause')])


def paired_documents(product_id):
    return read(OUTPUT / 'data' / f'{product_id}.json')['documents']


def paired_cash_display(table,main_case,rider_case):
    for case,index,ref in ((main_case,1,'main_brochure'),(rider_case,3,'rider_brochure')):
        candidates = [tab for tab in case['tables'] if tab['rows']]
        if not candidates:
            continue
        source = next((tab for tab in candidates if tab.get('conditions_match')),candidates[0])
        matching = [i for i,c in enumerate(source['columns']) if re.search('退保金|现金价值',c['label'])]
        if len(matching) != 1:
            continue
        exact = {row['year']:row['cells'][matching[0]].get('approximation') for row in source['rows']}
        for row in table['rows']:
            cell = row['cells'][index]
            if (approx := exact.get(row['year'])) and cell.get('amount') is not None and Decimal(approx['exact']) == Decimal(cell['amount']):
                cell['approximation'] = {**approx,'source_ref':ref}
