import unittest
import gzip
import json
import sys
import os
from unittest.mock import Mock
from decimal import Decimal as D
from statistics import mean

from build import OUTPUT, read
from dividend_curve import SUPPORTED, curve, payment_curve, estimate
from dividend_curve_sources import profiles_for, source_columns, curve_registration


def anchors(pid, annual, accumulated):
    table=read(OUTPUT/f'data/{pid}.json')['scenarios'][0]['tables'][0]
    return [{row['year']:D(row['cells'][i]['original']['amount']) for row in table['rows']
             if row['cells'][i].get('original')} for i in (annual,accumulated)]


class CurveTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('ILLUSTRATION_CURVE_LOCAL_READ'),'requires explicit read-only local snapshot access')
    def test_local_readonly_all_profiles(self):
        from live import snapshot
        from baoxian_api.illustration_tools import FullConditions,full_illustration
        selected=os.environ.get('ILLUSTRATION_CURVE_PRODUCTS')
        for pid in sorted(map(int,selected.split(','))) if selected else sorted(SUPPORTED):
            frozen=snapshot(pid)
            for p in profiles_for(pid,frozen):
                if pid==363 and p.get('method')=='paid_up':continue
                ref=p['reference_case']['conditions']
                fields={k:v for k,v in ref.items() if k in FullConditions.model_fields}
                fields['scenario_axes']={k:v for k,v in ref.items() if k not in FullConditions.model_fields}
                from baoxian_api.scenario_axes import _contracts
                for key,contract in _contracts(frozen).items():
                    if key not in fields['scenario_axes'] and len(contract['allowed_values'])==1:
                        fields['scenario_axes'][key]=contract['allowed_values'][0]
                if pid==415:
                    fields['scenario_axes']['payment_term_kind']='fixed_years'
                fields.update(dividend_scenario_id=p['scenario_id'],dividend_method=p.get('method') or 'addition',
                              dividend_scenario='brochure_fixed_cash' if p.get('method') else 'brochure_direct_addition')
                if ref['payment_years']==0:fields.pop('payment_years',None)
                for multiplier in (D(1),D('1.2')):
                    premium='single_premium' if ref['payment_years']==0 else 'annual_premium'
                    fields.pop('basic_amount',None)
                    fields[premium]=str(D(str(ref[premium]))*multiplier)
                    with self.subTest(pid=pid,scenario=p['scenario_id'],premium=fields[premium]):
                        data=FullConditions.model_validate(fields)
                        raw,result=full_illustration(pid,frozen,data,Mock())
                        try:
                            case=estimate(pid,frozen,data,raw,result,100)
                        except Exception as exc:
                            print('curve ERROR',pid,p['scenario_id'],repr(exc),flush=True)
                            from dividend_curve import select_source
                            profile,a,c,_=select_source(pid,frozen,data)
                            print('source anchors',profile['curve_columns'],sorted(a.items()),sorted(c.items()),flush=True)
                            raise
                        from live import finish_trial
                        finish_trial(pid, case, data, frozen, raw, result, 100)
                        if pid == 23 and p['method']=='paid_up':
                            self.assertEqual(case['tables'][0]['missing'], 0)
                        self.assertTrue(case['tables'][0]['rows'])
                        self.assertTrue(case['curve'])
                        missing=[c.get('reason') for row in case['tables'][0]['rows'] for col,c in zip(case['tables'][0]['columns'],row['cells'])
                                 if col.get('scenario')!='guaranteed' and col.get('category') in ('non_guaranteed','total') and c['gap']]
                        print('curve',pid,p['scenario_id'],multiplier,'missing',len(missing),sorted(set(str(x) for x in missing)),flush=True)
                        if missing:
                            print('first gaps',[(row['year'],col['column_key'],c.get('reason'),c.get('missing_components'))
                                for row in case['tables'][0]['rows'] for col,c in zip(case['tables'][0]['columns'],row['cells'])
                                if c['gap'] and col.get('scenario')!='guaranteed' and col.get('category') in ('non_guaranteed','total')][:5],flush=True)

    def test_all_sixteen_registered_sources(self):
        self.assertEqual(len(SUPPORTED),16)
        for pid in sorted(SUPPORTED):
            mapping=OUTPUT/f'review-mapping/{pid}.json'
            if not mapping.exists():continue
            registration=read(mapping)
            frozen={**registration,'full_illustration_registration':dict(registration=registration)}
            for p in profiles_for(pid,frozen):
                if pid==363 and p.get('method')=='paid_up':continue
                with self.subTest(pid=pid,scenario=p['scenario_id']):
                    ref=p['reference_case']
                    spec=next(t for t in registration['tables'] if (t['table_key'],t['case_id'])==(ref['table_key'],ref['case_id']))
                    a,c=source_columns(p,spec)
                    self.assertIn(a,{col['column_key'] for col in spec['columns']})
                    profile={**p,'curve_cash':bool(ref.get('annual_cash_column')),'curve_columns':(a,c)}
                    patched=curve_registration(frozen['full_illustration_registration'],profile,pid)
                    # No guaranteed binding is changed by curve adaptation.
                    for before,after in zip(registration['tables'],patched['registration']['tables']):
                        for old,new in zip(before['columns'],after['columns']):
                            if old.get('scenario')=='guaranteed' or old.get('category')=='guaranteed':self.assertEqual(old,new)

    def test_cash_headers_do_not_select_guaranteed_zero_column(self):
        table = {'columns': [
            dict(column_key='guaranteed_total', category='total', scenario='guaranteed',
                 label='累积红利', binding={'path': ['accumulated_cash_value']}),
            dict(column_key='annual', category='non_guaranteed', label='当年红利'),
            dict(column_key='accumulated', category='non_guaranteed',
                 headers=['非保证利益', '累计红利'], label='期末余额'),
        ]}
        profile = {'reference_case': {'annual_cash_column': 'annual'}}

        self.assertEqual(source_columns(profile, table), ('annual', 'accumulated'))

    def test_offline_412_independent_addition_benefits(self):
        engine=OUTPUT/'engine-7391c75630e41488b38e5fb4b30a3155ee33d418'
        fixture=engine/'tests/fixtures/full-illustration-412-snapshot.json.gz'
        if not fixture.exists():self.skipTest('local pinned engine fixture unavailable')
        sys.path.insert(0,str(engine))
        from baoxian_api.illustration_tools import FullConditions,full_illustration
        frozen=json.loads(gzip.decompress(fixture.read_bytes()))
        data=FullConditions(age=40,sex='male',payment_mode='single',single_premium='120000',coverage_years=6,
             dividend_method='paid_up',dividend_scenario='brochure_fixed_cash',dividend_scenario_id='412-six-year-implicit-cash-case1')
        raw,result=full_illustration(412,frozen,data,Mock())
        case=estimate(412,frozen,data,raw,result,100)
        rows=raw['fixed_cash_dividend']['rows']
        self.assertGreater(D(rows[-1]['addition_maturity_benefit']['amount']),0)
        self.assertEqual(D(rows[0]['addition_maturity_benefit']['amount']),0)
        self.assertTrue(all(r['addition_death_benefit'].get('amount') is not None for r in rows))
        self.assertEqual(case['curve']['premium'],'120000')
        self.assertTrue(all('fixed_cash' in r for r in raw['rows']))
        base=D(rows[-1]['cumulative_addition']['amount'])
        for factor in (0,200):
            raw,result=full_illustration(412,frozen,data,Mock())
            other=estimate(412,frozen,data,raw,result,factor)
            self.assertEqual(D(raw['fixed_cash_dividend']['rows'][-1]['cumulative_addition']['amount']),base*factor/100)
            self.assertEqual(other['curve']['factor'],factor)
        reference=data.model_copy(update=dict(single_premium=D('100000')))
        raw,result=full_illustration(412,frozen,reference,Mock())
        original=estimate(412,frozen,reference,raw,result,100)
        self.assertTrue(original['tables'][0]['conditions_match'])
        for row in original['tables'][0]['rows']:
            for col,cell in zip(original['tables'][0]['columns'],row['cells']):
                if col['category']=='non_guaranteed' and cell.get('original',{}).get('amount') is not None:
                    self.assertEqual(cell['amount'],cell['original']['amount'])
                    self.assertEqual(cell['status'],'original')

    def test_missing_interior_preserves_endpoints(self):
        values=curve({1:D(10),4:D(16)},{1:D(10),4:D(53)},5)
        self.assertEqual(values[1][:2],(10,10))
        self.assertEqual(values[4][:2],(16,53))
        self.assertEqual(values[2][0]+values[3][0],27)
        self.assertEqual(values[5],(16,69,4,None))

    def test_paid_to_date_not_total_premium(self):
        original = {y:(D(100),D(y*100),y,y) for y in range(1,7)}
        shorter = payment_curve(original,5,3)
        self.assertEqual([shorter[y][0] for y in range(1,7)],[100,100,100,75,60,60])
        self.assertEqual(shorter[5][1],435)
        self.assertEqual(payment_curve(original,3,5)[4][0],D(400)/3)
        self.assertEqual(payment_curve(original,0,3)[4][:2],(300,900))
        self.assertEqual(payment_curve(original,5,0)[2][:2],(50,150))
        self.assertIs(payment_curve(original,5,5),original)

    def test_cash_balance_carried_across_payment_change(self):
        c=curve({1:D(100),2:D(100)},{1:D(100),2:D(201)},3,True)
        self.assertEqual(c[3][:2],(100,D('303.01')))
        self.assertEqual(payment_curve(c,2,1,True)[3][:2],(50,D('202.51')))

    def test_zero_and_reversal(self):
        self.assertEqual(curve({1:D(0),3:D(0)},{1:D(0),3:D(0)},3)[2][:2],(0,0))
        with self.assertRaises(ValueError):
            curve({1:D(1),3:D(2)},{1:D(1),3:D(1)},3)

    def test_accumulation(self):
        c=curve({1:D(100),3:D(100)},{1:D(100),3:D('303.01')},3,True)
        self.assertLess(abs(c[2][1]-201),D('0.000001'))

    def test_disclosed_assumption_controls_extension_after_balance_fit(self):
        c=curve({1:D(100),3:D(100)},{1:D(100),3:D('303.01')},4,True,D('0.0175'))
        self.assertEqual(c[4][1],D('303.01')*D('1.0175')+100)

    @unittest.skipUnless((OUTPUT/'data/20.json').exists(),'requires local illustration archive')
    def test_mask_49_years(self):
        annual,total=anchors(20,6,7)
        keep=set(range(1,11))|{20,30,40,50,60,65}
        values=curve({k:annual[k] for k in keep},{k:total[k] for k in keep},65)
        for i,series in enumerate((annual,total)):
            errors=[abs(values[y][i]-series[y]) for y in series if y not in keep]
            self.assertEqual(len(errors),49)
            print('annual' if i==0 else 'cumulative','MAE',round(mean(errors),3),'max',round(max(errors),3))
            self.assertLess(max(errors),5)

    def test_disclosed_points(self):
        for pid,a,c in [(17,8,10),(214,10,12),(220,13,15),(264,7,9),(411,11,12)]:
            if not (OUTPUT/f'data/{pid}.json').exists():continue
            annual,total=anchors(pid,a,c)
            values=curve(annual,total,max(annual),pid==220)
            for y in annual:
                self.assertEqual(values[y][:2],(annual[y],total[y]))


if __name__=='__main__':
    unittest.main()
