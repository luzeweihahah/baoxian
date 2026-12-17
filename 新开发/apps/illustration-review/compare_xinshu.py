"""Live comparison for the published example or alternative payment terms. No third-party data saved."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
from statistics import mean
import sys
import urllib.parse
import urllib.request

from build import OUTPUT,read


def local():
    original=read(OUTPUT/'data/264.json')['scenarios'][0]['tables'][0]
    known={r['year']:int(r['cells'][11]['original']['amount']) for r in original['rows']
           if r['cells'][11].get('original')}
    args=dict(age=40,sex='female',payment_mode='single',single_premium='100000',
              dividend_scenario_id='264-case1-direct',dividend_factor=100)
    req=urllib.request.Request('http://127.0.0.1:8765/api/trial/264',data=json.dumps(args).encode(),
                               headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=150) as r:
        table=json.load(r)['case']['tables'][0]
    estimates={r['year']:int(r['cells'][11]['amount']) for r in table['rows'] if r['cells'][11].get('estimate')}
    if len(known)!=16 or len(estimates)!=49: raise ValueError('本地演示范围已改变')
    return known,estimates


def local_payment(pay):
    """Same age, gender, premium per instalment and dividend assumption throughout."""
    args=dict(age=40,sex='female',dividend_factor=100)
    if pay==1:
        args.update(payment_mode='single',single_premium='100000',dividend_scenario_id='264-case1-direct')
    else:
        args.update(payment_mode='annual',payment_years=pay,annual_premium='100000',
                    dividend_scenario_id='264-case2-direct')
    req=urllib.request.Request('http://127.0.0.1:8765/api/trial/264',data=json.dumps(args).encode(),
                               headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=150) as r:
        case=json.load(r)['case']
    table=case['tables'][0]
    indexes={v['column_key']:i for i,v in enumerate(table['columns'])}
    def number(row,key):
        c=row['cells'][indexes[key]]
        return float(c.get('approximation',{}).get('amount',c.get('amount')))
    if table['missing'] or not case.get('curve'):
        raise ValueError('local data unavailable')
    return {r['year']:tuple(number(r,k) for k in ('c11','c15','c04')) for r in table['rows']}


def compare_payments(call,product,local_rows):
    """Print aggregate differences. No third-party tables or credentials persisted."""
    for pay,rows in local_rows.items():
        prep=call('prepare_invest_insurance',tcvf=product['tcvf'],ia=40,gd='女',ppp=str(pay))
        if not prep.get('ready'):
            print(pay,'unavailable in Xinshu')
            continue
        div,=[item for item in prep['divlist'] if item[2]==3]
        response=call('detail_invest_insurance',tcvf=product['tcvf'],tcd=prep['tcd'],pm=100000,
                      condition={**prep['condition']['confirmed'],'div':div[0],'factor':100},intent=False)
        result=response['results'][0]
        if not result.get('data'):
            print(pay,'no data')
            continue
        ref={r[0]:(r[8],r[12],r[12]-r[8]) for r in result['data']}
        years=sorted(rows.keys() & ref.keys())
        print('pay',pay,'local/xinshu/overlap',len(rows),len(ref),len(years),flush=True)
        if not years:continue
        for idx,key in enumerate(('dividend_cash_value','total_cash_value','guarantee_cash_value')):
            diff={y:rows[y][idx]-ref[y][idx] for y in years}
            worst=max(diff,key=lambda y:abs(diff[y]))
            total=sum(abs(ref[y][idx]) for y in years)
            print(key,'MAE',round(mean(map(abs,diff.values())),2),'max/year',round(abs(diff[worst]),2),worst,
                  'WAPE%',round(100*sum(map(abs,diff.values()))/total,3) if total else None,
                  'end diff',round(diff[years[-1]],2),flush=True)
        print('year,local div,Xinshu div,diff,diff %,total diff %',
              [(y,rows[y][0],ref[y][0],round(rows[y][0]-ref[y][0],2),
                *[round(100*(rows[y][i]/ref[y][i]-1),3) if ref[y][i] else None for i in (0,1)])
               for y in (1,3,5,10,20,30,50,65) if y in ref and y in rows],flush=True)
    print('绩效新书 · 保险数据中心 https://xinshu.co',datetime.now().astimezone().isoformat(timespec='seconds'))


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--client-dir',required=True,type=Path)
    parser.add_argument('--cross-pay',action='store_true',help='Compare #264 at 1, 5, 3 and 10 payments')
    opts=parser.parse_args()
    if opts.cross_pay:
        local_rows={}
        for pay in (1,5,3,10):
            local_rows[pay]=local_payment(pay)
            print('local ready',pay,len(local_rows[pay]),flush=True)
    else:
        known,estimates=local()
    sys.path.insert(0,str(opts.client_dir.resolve(strict=True)))
    import xinshu_client as xs
    # The original token file can be read-only. Never overwrite it or log secrets.
    source=Path(os.environ['TEMP'])/'tok_full.json'
    private=source.parent/'xinshu_illustration_review'/'tok_full.json'
    if not private.exists() or source.stat().st_mtime>private.stat().st_mtime:
        private.parent.mkdir(exist_ok=True)
        private.write_bytes(source.read_bytes())
    xs.TOKEN_FILE=str(private)
    client=xs.Client()
    client.initialize()
    def call(name,**args):
        args['request_time']=datetime.now().astimezone().isoformat(timespec='seconds')
        return client.call(name,args)
    query=call('search_invest_insurance',keyword='臻享一生2025')
    product,=[p for p in query['items'] if p['name']=='中邮臻享一生2025终身寿险（分红型）']
    if opts.cross_pay:
        return compare_payments(call,product,local_rows)
    prep=call('prepare_invest_insurance',tcvf=product['tcvf'],ia=40,gd='女',ppp='1')
    if not prep['ready']:raise ValueError('需核对投保条件')
    div,=[item for item in prep['divlist'] if item[2]==3]

    def trial(premium,factor):
        response=call('detail_invest_insurance',tcvf=product['tcvf'],tcd=prep['tcd'],pm=premium,
                      condition={**prep['condition']['confirmed'],'div':div[0],'factor':factor},intent=False)
        return {row[0]:(row[8],row[12]-row[8]) for row in response['results'][0]['data']}
    ref=trial(100000,100)
    if set(ref)!=set(known)|set(estimates):raise ValueError('新书年域不同')
    for name,sample in [('披露',known),('估算',estimates)]:
        errors=[abs(ref[y][0]-v) for y,v in sample.items()]
        print(name,len(errors),'same',errors.count(0),'MAE',round(mean(errors),3),'max',max(errors))
    for pm,factor in [(150000,100),(100000,80)]:
        result=trial(pm,factor)
        maximum=[max(abs(result[y][i]-ref[y][i]*pm/100000*(factor/100 if i==0 else 1)) for y in ref)
                 for i in (0,1)]
        print('premium',pm,'factor',factor,'max error (dividend, guarantee)',[round(v,4) for v in maximum])
    print('示例年份',[(y,estimates[y],ref[y][0]) for y in (11,15,19)])
    print('绩效新书 · 保险数据中心 https://xinshu.co',datetime.now().astimezone().isoformat(timespec='seconds'))


if __name__=='__main__':
    try: main()
    except (Exception,SystemExit) as e:
        if isinstance(e,SystemExit) and e.code==0:raise
        sys.exit(f'未完成对照，请检查本地服务、OAuth 或产品匹配。{type(e).__name__}')
