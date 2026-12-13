"""Run the real review trial, separating the disclosed case from estimates."""
from decimal import Decimal, ROUND_HALF_UP

import live

from materials267 import CONDITIONS, PID, SCENARIO


DIVIDEND = (7, 9, 11, 13, 15, 17)
GUARANTEED = [i for i in range(18) if i not in DIVIDEND]


def yuan(value):
    return int(value.quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def amounts(row):
    return [None if cell['gap'] else int(cell.get('amount') if cell.get('amount') is not None else cell['value'])
            for cell in row['cells']]


def assert_calculation(table, fields, raw, scenario_prices):
    age, pay = fields['age'], fields['payment_years']
    premium = Decimal(raw['annual_premium'])
    basic = Decimal(raw['basic_amount'])
    source = {row.get('policy_year', row.get('source_year')):row for row in raw['rows']}
    for row in table['rows']:
        year = row['year']
        start_age = age + year - 1
        paid = min(year,pay)*premium
        factor = Decimal('1.0175')**(year-1)
        cash = Decimal(source[year]['original_cash_value_cell']['raw'])*premium/1000
        ratio = (Decimal(1) if start_age < 18 else Decimal('1.6') if start_age <= 40 else
                 Decimal('1.4') if start_age <= 60 else Decimal('1.2'))
        death = max(paid*ratio,cash)
        deferred = start_age >= 18 and year > pay
        if deferred:
            death = max(death,basic*factor)
        displayed = amounts(row)
        expected = [year,start_age,yuan(premium) if year <= pay else 0,yuan(paid),yuan(cash),yuan(death),
                    0,0,0,0,yuan(cash),yuan(death)]
        assert [displayed[i] for i in GUARANTEED] == expected, (fields, year, displayed, expected)
        if raw_add := source[year].get('direct_addition'):
            if raw_add['cumulative_addition'].get('amount') is not None:
                total = Decimal(raw_add['cumulative_addition']['amount'])
                assert Decimal(raw_add['addition_cash_value']['amount']) == total*scenario_prices['cash_value'][year]
                assert scenario_prices['purchase'][year] > 0


def verify(package):
    from dividend_prices import prices as review_prices

    opts = live.options(PID)
    assert [v['id'] for v in opts['dividends']] == [SCENARIO]
    assert [(m['id'],m['page']) for m in opts['dividendPolicy']['methods']] == [('paid_up',5)]
    for row in opts['paymentChoices']:
        assert row['ages'] == {p:list(range(end + 1)) for p,end in [('3',63),('5',62),('10',60)]}
    snapshot = package['snapshot']
    projection = snapshot['full_illustration_registration']
    original = projection['published_tables'][0]['rows']
    printed = {row['policy_year']:[int(row['cells'][f'c{i:02}']['value']) for i in range(18)] for row in original}
    trials = []
    cases = [
        ('disclosed_only', {}),
        ('disclosed_equivalent_basic', {'annual_premium':None,'basic_amount':'438400'}),
        ('reference_curve', {'dividend_factor':100}),
        ('zero_curve', {'dividend_factor':0}),
        ('three_year', {'payment_years':3,'dividend_factor':100}),
        ('ten_year', {'payment_years':10,'dividend_factor':100}),
        ('different_premium', {'annual_premium':'156789.12','dividend_factor':100}),
        ('minor_branch', {'age':16,'sex':'male','payment_years':3,'annual_premium':'1000','dividend_factor':100}),
        ('upper_age_basic_amount', {'age':62,'sex':'female','annual_premium':None,'basic_amount':'450000','dividend_factor':100}),
    ]
    tables = {}
    for label, overrides in cases:
        fields = {**CONDITIONS,'dividend_option':'paid_up','dividend_scenario_id':SCENARIO,**overrides}
        fields = {k:v for k,v in fields.items() if v is not None}
        result = live.run_trial(PID, fields)
        case = result['case']
        table, = case['tables']
        rows = table['rows']
        tables[label] = {row['year']:amounts(row) for row in rows}
        assert case['guarantee_status'] == 'complete' and result['term']['kind'] == 'whole_life'
        assert len(table['columns']) == 18 and result['trace']['reference'] == SCENARIO
        assert case['dividendMethod']['id'] == 'paid_up' and case['dividendMethod']['documentId'] == 1390
        assert [n['page'] for n in table['footnote_text'] if n.get('page')] == [7]*6+[8]
        assert table['missing'] == sum(cell['gap'] for row in rows for cell in row['cells'])
        if label == 'disclosed_only':
            data, frozen, _, _, raw = live._calculate(PID, dict(CONDITIONS, dividend_scenario_id=SCENARIO), include_raw=True)
            scenario_prices = review_prices(PID, frozen, data)
            assert len(scenario_prices['purchase']) == len(scenario_prices['cash_value']) == 65
            assert_calculation(table, fields, raw, scenario_prices)
            assert table['missing'] == (len(rows) - len(printed))*len(DIVIDEND) == 294
            assert result['status'] == 'partial' and not case.get('curve')
        elif label == 'disclosed_equivalent_basic':
            assert tables[label] == tables['disclosed_only'] and table['missing'] == 294
            assert result['status'] == 'partial'
        else:
            assert table['missing'] == 0 and result['status'] == 'estimated'
            assert case['curve']['factor'] == fields['dividend_factor']
        if label == 'minor_branch':
            for row in rows[:3]:
                vals = amounts(row)
                assert vals[1] == fields['age'] + row['year'] - 1
                ratio = Decimal(1) if vals[1] < 18 else Decimal('1.6')
                assert vals[5] == max(vals[3]*ratio,vals[4]) and vals[11] == vals[13], (row['year'],vals)
        if label in ('disclosed_only','reference_curve'):
            assert all(tables[label][year] == values for year,values in printed.items())
        trials.append(dict(name=label, fields=fields, first_table=dict(rows=len(rows), columns=18,
            gaps=table['missing'], first=amounts(rows[0]),last=amounts(rows[-1])), all_tables=dict(count=1,
            rows=len(rows),cells=len(rows)*18,gaps=table['missing']), guarantee_status=case['guarantee_status'],
            publication_status=result['status'], dividend=case['dividendMethod']['id'],
            curve=case.get('curve'), reference=result['trace']['reference']))
    for year, row in tables['disclosed_only'].items():
        assert all(row[j] == tables['zero_curve'][year][j] == tables['reference_curve'][year][j] for j in GUARANTEED)
        zero = tables['zero_curve'][year]
        assert all(zero[j] == 0 for j in DIVIDEND[:4]) and zero[15] == zero[14] and zero[17] == zero[16]
    rejected = []
    for fields in ({'payment_mode':'single','payment_years':0}, {'payment_years':1}, {'payment_years':10,'age':61},
                   {'dividend_option':'cash'}, {'dividend_option':'paid_up','accumulation_rate':1},
                   {'dividend_factor':201}, {'dividend_scenario_id':'unknown'}):
        try:
            live.run_trial(PID, dict(CONDITIONS,**fields))
        except ValueError as error:
            rejected.append(dict(overrides=fields, reason=str(error).splitlines()[0]))
        else:
            raise AssertionError(fields)
    return dict(original=dict(rows=len(printed),columns=18,matched=len(printed)*18,source='1390 p7'),
                trials=trials, rejected=rejected,
                numeric={str(a['source']['document_id']):a['verified_mapping']['projection']['cells']
                         for a in snapshot['rates']+snapshot['cash_values']})
