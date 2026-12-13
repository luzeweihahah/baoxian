"""Call install() once after live.published_data and the common review hooks are set."""
import re


def explain(case, table, rate_source):
    # Combine only consecutive lines on the same brochure page for the detail dialog.
    citations = {'critical': (31, 39), 'specific': (41, 45), 'death': (46, 48)}
    refs = case['evidence'] = dict(case['evidence'])
    for name, (first, end) in citations.items():
        lines = [refs[f'brochure-{i}'] for i in range(first, end)]
        refs[name] = dict(page=lines[0]['page'], source_ref='brochure',
                          quote=''.join(line['quote'] for line in lines),
                          reference=dict(block_ids=[line['reference']['block_id'] for line in lines]))
    for row in table['rows']:
        cells = row['cells']
        age = int(cells[1]['value'])
        if rate_source.get('cell'):
            cells[2]['original_cell'] = dict(rate_source['cell'], document_id=rate_source['document_id'],
                                              artifact_id=rate_source['artifact_id'])
        cells[4]['formula'] = '同条件年度末现价表数值 × 基本保险金额 ÷ 10,000'
        formulas = [
            f'到达年龄 {age} 岁，基本保险金额 × 200%' if age < 18 else f'到达年龄 {age} 岁，按基本保险金额给付',
            f'到达年龄 {age} 岁，额外给付基本保险金额的 60%' if age < 18 else f'到达年龄 {age} 岁，已满 18 周岁，无额外给付',
            '取累计已交保险费与该保单年度末现金价值的较大值',
        ]
        for cell, name, formula in zip(cells[5:], citations, formulas, strict=True):
            cell.update(formulaRef=name, formula=formula)


def notes(spec, evidence):
    result = []
    for key in spec['footnotes']:
        entry = evidence[key]
        text = entry['quote']
        if re.match(r'^注\s*\d+', text):
            result.append(dict(text=text, source_ref=entry['source_ref'], page=entry['page']))
        else:
            result[-1]['text'] += text
    return result


def install():
    import live
    import payment_options

    if getattr(live.finish_trial, '_intake266', False):
        return
    # Register only this candidate's rate-derived groups in this process.
    payment_options._catalog()['266'] = live.published_data(266)['options']['paymentChoices']
    live.options.cache_clear()
    previous = live.finish_trial

    def finish_trial(pid, case, data, frozen, raw, result, factor):
        if pid == 266 and case['tables']:
            target = data.scenario_axes.get('coverage_to_age')
            reg = frozen['full_illustration_registration']['registration']
            matches = {(t['table_key'], t['case_id']):t for t in reg['tables']
                       if t['conditions']['coverage_to_age'] == target}
            case['tables'] = [t for t in case['tables'] if (t['table_key'], t['case_id']) in matches]
            for t in case['tables']:
                spec = matches[t['table_key'], t['case_id']]
                t['footnote_text'] = notes(spec, reg['evidence'])
                explain(case, t, raw.get('rate_source') or {})
        return previous(pid, case, data, frozen, raw, result, factor)

    finish_trial._intake266 = True
    live.finish_trial = finish_trial
