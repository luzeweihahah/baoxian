"""Attach #267 after the frozen edition's public hooks are installed."""
from re import match

from materials267 import PID, SCENARIO


def policy():
    source = '本合同的红利实现方式为购买交清增额保险'
    return dict(distribution='现金红利', documentId=1390, page=5,
                quote='本产品采用现金红利的方式进行红利分配。',
                methods=[dict(id='paid_up', label='购买交清增额保险', page=5, quote=source)],
                default='paid_up', defaultSource='仅此方式', defaultPage=5, defaultQuote=source)


def cell_source(source, kind):
    return dict(kind=kind, **{key:source[key] for key in
                ('document_id','artifact_id','table_id','page','row','column','raw','bbox') if key in source})


def explain(case, table, data, raw):
    evidence = case['evidence'] = dict(case['evidence'])
    rate_source = raw.get('rate_source') or {}
    rate_cell = rate_source.get('cell') or {}
    raw_rows = {row.get('policy_year', row.get('source_year')):row for row in raw['rows']}
    for alias, key in [('illustrated_purchase','brochure-144'), ('normal_age','brochure-213'),
                       ('normal_cash_total','brochure-216'), ('normal_death_total','brochure-217')]:
        evidence[alias] = evidence[key]
    for row in table['rows']:
        year, cells = row['year'], row['cells']
        age = data.age + year - 1
        raw_row = raw_rows[year]
        if rate_cell and year <= data.payment_years:
            cells[2]['original_cell'] = cell_source(dict(rate_cell, document_id=rate_source['document_id'],
                artifact_id=rate_source['artifact_id']), 'basic_rate')
        if cash_cell := raw_row.get('original_cash_value_cell'):
            cells[4]['original_cell'] = cell_source(cash_cell, 'base_cash_value')
        if age < 18:
            base_death = '累计已交保费与基础现价取较大值'
            base_rule = 'brochure-28'
        else:
            proportion = 160 if age <= 40 else 140 if age <= 60 else 120
            base_death = f'累计已交保费 × {proportion}% 与基础现价取较大值'
            base_rule = 'brochure-36'
            if year > data.payment_years:
                base_death = f'取累计已交保费 × {proportion}%、基本保额 × 1.0175^({year}−1)、基础现价的最大值'
                base_rule = 'brochure-43'
        add_death = (f'取交清增额现价与累计交清保额 × 1.0175^({year}−1) 的较大值'
                     if age >= 18 and year > data.payment_years else '按累计交清增额的年末现价给付')
        add_rule = 'brochure-152' if age < 18 else 'brochure-157' if year <= data.payment_years else 'brochure-159'
        add_formula = '累计交清保额 × 同条件年末增额现价表数值 ÷ 1,000'
        addition = raw_row.get('direct_addition') or {}
        if valuation := (addition.get('addition_cash_value') or {}).get('valuation'):
            if source := valuation.get('source'):
                cells[11]['original_cell'] = cell_source(source, 'paid_up_addition_cash')
                add_formula += f'。本年每千元交清保额现价 {valuation["amount"]} 元'
        if case.get('curve') and cells[7].get('status') == 'estimated':
            add_flow = '参考年度新增交清保额 × 同年度累计实交保费比 × 红利假设百分比'
            add_balance = '沿用适用的参考累计锚点，其余年度由上年估算累计加本年新增交清保额'
        else:
            add_flow = '读取说明书同条件当年度新增交清保额'
            add_balance = '读取说明书同条件累计交清保额'
        formulas = {1: '投保年龄 ＋ 保单年度 − 1', 4: '同条件年末基础现价表数值 × 年交保费 ÷ 1,000',
            5: base_death, 6: '零红利时无新增交清保额', 7: add_flow, 8: '零红利时无累计交清保额',
            9: add_balance, 10: '零红利时无交清增额现价', 11: add_formula,
            12: '零红利时无交清增额给付', 13: add_death, 14: '基础现价 ＋ 保证交清增额现价',
            15: '基础现价 ＋ 交清增额现价', 16: '基础身故或全残给付 ＋ 保证交清增额给付',
            17: '基础身故或全残给付 ＋ 交清增额身故或全残给付'}
        for j, formula in formulas.items():
            cells[j]['formula'] = formula
        for j, ref in {1:'normal_age', 5:base_rule, 7:'illustrated_purchase', 9:'illustrated_purchase',
                       11:'illustrated_purchase', 13:add_rule, 14:'normal_cash_total', 15:'normal_cash_total',
                       16:'normal_death_total', 17:'normal_death_total'}.items():
            cells[j]['formulaRef'] = ref
        if not case.get('curve'):
            for j in (7, 9, 11, 13, 15, 17):
                cell = cells[j]
                if not cell.get('gap'):
                    continue
                cell['reason'] = ('说明书未披露该年度的红利利益' if table['conditions_match'] else
                                  '本次投保条件未在说明书中披露红利利益')
    if rate_source:
        case['sources'].setdefault('rate', dict(document_id=rate_source['document_id'], source_sha256=rate_source['source_sha256']))


def notes(table, evidence, case, factor):
    result = []
    for key in table['footnotes']:
        entry = evidence[key]
        text = entry['quote']
        if match(r'^注\s*\d+', text):
            result.append(dict(text=text, source_ref=entry['source_ref'], page=entry['page']))
        else:
            result[-1]['text'] += text
    if factor is None:
        text = ('仅展示说明书披露年度的红利。其余年度仍按同条件费率、现价和条款计算保证利益。'
                if table['conditions_match'] else '本次条件未披露红利利益。保证利益按本次试算条件计算。')
    elif factor == 0:
        text = '本次按 0% 红利假设演示，交清增额利益为零。'
    else:
        text = ('红利按说明书参考案例和所选假设演示。未披露年度按累计锚点补年，末次披露后沿用末年新增参考值。'
                '换交费期或金额时按各年累计实交保费比例调整，增额现价用本次条件的原格换算。')
    result.append(dict(text=text, kind='method_assumption'))
    return result


def install():
    import live
    import dividend_curve
    import dividend_methods
    import dividend_prices
    import payment_options
    from baoxian_api import direct_addition
    from baoxian_api.fixed_cash_dividend import _cells, _value
    from decimal import Decimal

    if getattr(live.finish_trial, '_intake267', False):
        return
    payment_options._catalog()[str(PID)] = live.published_data(PID)['options']['paymentChoices']
    live.options.cache_clear()
    live.SUPPORTED.add(PID)
    dividend_curve.SUPPORTED.add(PID)
    dividend_curve.DIRECT.add(PID)
    dividend_methods._FLOW[PID] = ('paid_up','c07',None)
    previous_describe = dividend_methods.describe
    previous_finish = live.finish_trial
    previous_trial = live.run_trial
    previous_prices = dividend_prices.prices
    previous_compose = direct_addition.compose_direct_addition

    def describe(pid):
        return policy() if pid == PID else previous_describe(pid)

    def prices(pid, frozen, data):
        if pid != PID:
            return previous_prices(pid, frozen, data)
        roles = [('purchase', frozen['paid_up_purchase_role']),
                 ('cash_value', frozen['direct_addition_profiles'][0]['cash_value'])]
        result = {}
        for name, role in roles:
            cells, _ = _cells(frozen, pid, data, role)
            basis = Decimal(str(role['measure']['basis']))
            result[name] = {year:value/basis for year in cells if (value := _value(cells, year, name)[0]) is not None}
        return result

    def compose(pid, frozen, data, result):
        if pid == PID and data.basic_amount is not None and data.annual_premium is None and result.get('rate_source'):
            # Check a basic-amount input against the implied premium from the same-version rate.
            # The engine still validates the original scenario and all bound sources.
            data = data.model_copy(update={'annual_premium': Decimal(result['annual_premium'])})
        return previous_compose(pid, frozen, data, result)

    def finish_trial(pid, case, data, frozen, raw, result, factor):
        if pid == PID and case['tables']:
            for table in case['tables']:
                table['footnote_text'] = notes(table, case['evidence'], case, factor)
                explain(case, table, data, raw)
            nonguaranteed = (i for i, col in enumerate(case['tables'][0]['columns']) if col['scenario'] == 'illustrated')
            if any(row['cells'][i]['gap'] for i in nonguaranteed for row in case['tables'][0]['rows']):
                case['non_guaranteed_status'] = 'partial'
            elif factor is None:
                case['non_guaranteed_status'] = 'complete'
        return previous_finish(pid, case, data, frozen, raw, result, factor)

    def run_trial(pid, supplied):
        if pid != PID or not isinstance(supplied, dict):
            return previous_trial(pid, supplied)
        values = dict(supplied)
        values.setdefault('dividend_option', 'paid_up')
        response = previous_trial(pid, values)
        if response['case']['tables']:
            response['trace']['reference'] = SCENARIO
        return response

    finish_trial._intake267 = True
    dividend_methods.describe = describe
    dividend_prices.prices = prices
    direct_addition.compose_direct_addition = compose
    live.finish_trial = finish_trial
    live.run_trial = run_trial
