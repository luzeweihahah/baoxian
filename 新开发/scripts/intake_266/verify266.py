"""Check the live UI path against original brochure cells and independent source-key arithmetic."""
from decimal import Decimal, ROUND_HALF_UP
from copy import deepcopy
import gzip
import json

import live
from materials266 import BASE, DOCS


def source_index(kind):
    # Work from native strings, independently of the normalized artifact or formula registry.
    with gzip.open(BASE / DOCS[kind]['revisions'][0]) as fh:
        rows = [json.loads(line) for line in fh]
    return {tuple(r['key'][1:]): (Decimal(r['value']), r['page']) for r in rows}


def inputs(age, sex, pay, end, amount, premium=False):
    result = dict(age=age, sex=sex, payment_mode='annual' if pay else 'single',
                  scenario_axes=dict(coverage_to_age=end))
    if pay:
        result['payment_years'] = pay
    result[('annual_premium' if pay else 'single_premium') if premium else 'basic_amount'] = str(amount)
    return result


def verify(package):
    brochure = json.loads((BASE / DOCS['prospectus']['layout']).read_bytes())
    rates, cash = source_index('rate_table'), source_index('cash_value_table')
    choices = live.options(266)['paymentChoices']
    count = sum(len(a) for group in choices for a in group['ages'].values())
    assert count == len(rates) == 222 and len(cash) == 4650
    report = dict(rates=count, cash=len(cash), trials=[], original_columns={}, negative=[])
    for age, sex, pay, end, basic, premium in [
        (0, 'male', 0, 25, 200000, 3424), (0, 'male', 5, 30, 200000, 834),
        (0, 'male', 0, 25, 200000, None), (0, 'male', 5, 30, 200000, None),
        (0, 'male', 0, 25, 300000, None), (0, 'male', 5, 30, 300000, None),
        (0, 'male', 0, 30, 200000, None), (0, 'male', 5, 25, 200000, None),
        (8, 'female', 10, 25, 150000, None), (17, 'female', 3, 30, 123456, None),
        (12, 'male', 3, 25, 170000, None), (8, 'male', 10, 30, 240000, None),
    ]:
        submitted = inputs(age, sex, pay, end, premium or basic, premium is not None)
        response = live.run_trial(266, submitted)
        term = response['term']
        assert term['kind'] == 'to_age' and term['years'] == end - age and not term['native_input']
        case = response['case']
        assert response['status'] == 'ok' and not response.get('issue') and not response['missing'], response.get('issue')
        assert case['guarantee_status'] == case['publication_status'] == 'complete'
        table, = case['tables']
        page = 6 if end == 25 else 7
        grid = brochure['tables'][page-6]['grid']
        original = {int(r[0][0]):r for r in grid[1:]}
        is_original = (age,sex,pay,basic) == (0,'male',0 if end == 25 else 5,200000)
        assert table['conditions_match'] == is_original and table['case_id'] == f'case-{page-5}'
        assert [c['label'] for c in table['columns']] == [''.join(c[0].split()) for c in grid[0]]
        assert not table['missing'] and len(table['rows']) == end-age
        assert len(table['footnote_text']) == page - 2
        assert all(n['page']==page and n['text'].endswith('。') for n in table['footnote_text'])
        assert ('180 日' if page == 7 else '等待期') in table['footnote_text'][-2]['text']
        native = ('男' if sex == 'male' else '女', f'{pay}年交' if pay else '一次交清',
                  f'至{end}周岁', str(age) if age else '出生满30日且不满1周岁')
        scale = Decimal(basic) / 10000
        rate, rate_page = rates[native]
        annual = rate * scale
        if premium:
            assert annual == premium
        matched = [0] * 8
        for year, row in enumerate(table['rows'], 1):
            assert row['year'] == year
            cells = row['cells']
            cv, cv_page = cash[native+(str(year),)]
            age_now = age + year - 1
            paid = annual * min(year, pay or 1)
            expected = [year, age_now, annual if year <= (pay or 1) else 0, paid, cv * scale,
                        basic * (2 if age_now < 18 else 1), Decimal('0.6') * basic if age_now < 18 else 0,
                        max(paid, cv * scale)]
            assert cells[2]['original_cell']['page'] == rate_page and cells[2]['original_cell']['document_id'] == 1368
            assert cells[4]['original_cell']['page'] == cv_page and cells[4]['original_cell']['document_id'] == 1371
            assert all(case['evidence'][c['formulaRef']]['page'] == p for c,p in zip(cells[5:], (2,3,3), strict=True))
            for j, (cell, target) in enumerate(zip(cells, expected, strict=True)):
                value = Decimal(str(cell['value']))
                assert value == Decimal(target).quantize(Decimal(1), rounding=ROUND_HALF_UP), (submitted,year,j,value,target)
                assert not cell['gap'] and not cell.get('display_origin')
                assert cell['status'] in ('calculated','valid_zero')
                if is_original and year in original:
                    assert value == Decimal(original[year][j][0]), (year,j,value,original[year][j])
                    location = cell['original']['location']
                    assert location['page'] == page and location['column'] == j
                    matched[j] += 1
                else:
                    assert not cell.get('original')
        if is_original:
            assert matched == [len(original)] * 8
            report['original_columns'][table['case_id']] = dict(zip([c['label'] for c in table['columns']], matched))
        report['trials'].append(dict(fields=submitted, rows=len(table['rows']), matched=sum(matched),
            page=page, rate_page=rate_page, missing=table['missing'], table=table['table_key'],
            guarantee_status=case['guarantee_status'], publication_status=case['publication_status'],
            trace=response['trace']))
    for fields in (inputs(9,'male',10,25,200000), inputs(13,'female',5,25,200000),
                   inputs(0,'male',1,30,200000), inputs(18,'male',0,30,200000),
                   inputs(0,'male',0,28,200000), dict(inputs(0,'male',0,25,200000), scenario_axes={}),
                   dict(inputs(8,'female',3,30,200000), coverage_years=23)):
        try:
            response = live.run_trial(266, fields)
        except ValueError as error:
            reason = str(error)
        else:
            assert not response['case']['tables'], fields
            reason = response.get('issue') or response.get('missing')
        assert reason
        report['negative'].append(dict(fields=fields, reason=reason))
    assert package['comparison']['source_cells'] == 328
    report['missing_cell_test'] = check_missing(package)
    return report


def check_missing(package):
    # Isolate the negative control. Even for an exact original case the engine must not
    # substitute brochure amounts for either the missing cash value or its dependent benefit.
    original = live.published_data
    incomplete = deepcopy(package)
    segment, = [s for s in incomplete['snapshot']['cash_values'][0]['result']['segments']
                if s['conditions']['sex'] == 'male' and s['conditions']['coverage_to_age'] == 25
                and s['conditions']['payment_years'] == 0]
    region = segment['regions'][0]
    assert all(region['axis_values']['rows'][k][0][0] == v for k,v in [('age',0),('policy_year',1)])
    region['cells'][0][0] = None
    live.snapshot.cache_clear()
    try:
        live.published_data = {266:incomplete}.__getitem__
        case = live.run_trial(266, inputs(0, 'male', 0, 25, 200000))['case']
        table, = case['tables']
        assert table['conditions_match'] and table['missing'] == 2
        assert case['guarantee_status'] == case['publication_status'] == 'partial'
        cells = table['rows'][0]['cells']
        assert [j for j,c in enumerate(cells) if c['gap']] == [4,7]
        assert all(cells[j].get('amount') is None and cells[j].get('reason') for j in [4,7])
        return dict(simulated=True, year=1, reasons=[cells[j]['reason'] for j in [4,7]])
    finally:
        live.published_data = original
        live.snapshot.cache_clear()
