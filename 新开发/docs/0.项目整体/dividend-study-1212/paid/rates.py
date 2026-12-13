"""读取已隔离固定引擎匹配版次及条件的两个角色，不计算红利。"""
import json,sys
from pathlib import Path
out=Path(__file__).resolve().parent
dev=out.parents[3]
sys.path.insert(0,str(dev/'apps/illustration-review'))
import live
from baoxian_api.illustration_tools import FullConditions
from baoxian_api.fixed_cash_dividend import _cells,_value
assert live.published_data is None
result={}
for i in [17,23,265,363,412]:
    m=json.loads((live.OUTPUT/f'review-mapping/{i}.json').read_text('utf-8-sig'))
    assert live.TARGETS[i][1:]==(m['options']['release'],m['options']['registration'])
    snap=live.snapshot(i)
    for j,t in enumerate(m['tables']):
        cond=t['conditions']
        h=m['fixed_cash_profiles'][2 if i==363 else j]
        if not h['purchase']: continue
        years=[r['policy_year'] for r in m['published'][j]['rows']]
        axes={k:v for k,v in cond.items() if k in m['options']['axes']}
        terms={17:[5,3,10],23:[6,3,5,10],265:[cond['payment_years'],5],363:[5,3,10],412:[0]}[i]
        for pay in terms:
            data=FullConditions(age=cond['age'],sex=cond['sex'],payment_years=pay or None,
                payment_mode='annual' if pay else 'single',coverage_years=cond.get('coverage_years'),
                scenario_axes=axes,**({'annual_premium':'100000'} if pay else {'single_premium':'100000'}))
            pair=[]
            for name in ('purchase','cash_value'):
                role=h[name]
                cells,_=_cells(snap,i,data,role)
                vals=[_value(cells,y,name)[0] for y in years]
                pair.append([float(x) if x is not None else None for x in vals])
            key=f'{i}.{j+1}.{pay}'
            print(key,[(sum(x!=None for x in v),v[:2]) for v in pair],flush=True)
            if any(any(v) for v in pair): result[key]=[years,*pair]
(out/'rates.json').write_text(json.dumps(result,separators=(',',':')),'utf8')
