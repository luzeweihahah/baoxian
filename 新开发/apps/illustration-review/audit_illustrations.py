"""Test the same read-only application entry as the local review UI, without HTTP."""
from collections import Counter
from decimal import Decimal
import argparse
import json
import hashlib
from time import perf_counter

import live
from build import OUTPUT, PRODUCTS, read


def request_for(pid, scenario, variant=False, source=False):
    s = read(OUTPUT/f'data/{pid}.json')['scenarios'][scenario]
    opts = live.options(pid)
    d = {k:v for k,v in s['conditions'].items() if k in live.KEYS and v is not None}
    d['scenario_axes'] = {k:v for k,v in d.get('scenario_axes',{}).items() if k in opts['axes']}
    if 'annual_premium' in d or 'single_premium' in d:
        d.pop('basic_amount',None)
    if pid==115:
        d['partner_basic_amount']='100000'
    if d.get('payment_mode')=='single' or d.get('single_premium'):
        d.pop('payment_years',None)
    if opts['curve'] and not source:
        d['dividend_scenario_id'] = d.get('dividend_scenario_id') or opts.get('defaultDividend') or opts['dividends'][0]['id']
        d['dividend_factor'] = 100
    if variant:
        name = next(k for k in ('annual_premium','single_premium','basic_amount') if k in d)
        d[name] = str(Decimal(d[name])*2)
    return d


def measure(pid,scenario=0,variant=False,source=False):
    start = perf_counter()
    d = request_for(pid,scenario,variant,source)
    result = live.run_trial(pid,d)
    case = result['case']
    tables = case['tables']
    if not tables:
        raise ValueError('No table for supplied conditions')
    t = tables[0]
    gaps=Counter()
    counts=Counter()
    amounts=[]
    for row in t['rows']:
        for c,v in zip(t['columns'],row['cells'],strict=True):
            n = (v.get('approximation') or {}).get('amount',v.get('amount'))
            if v.get('gap'):
                gaps[c['column_key']+' '+str(v.get('reason') or v.get('status'))]+=1
            elif n is not None:
                amounts.append((row['year'],c['column_key'],str(n)))
                counts['amounts']+=1
                if v.get('estimate'):counts['estimates']+=1
            elif v.get('value') is not None:counts['labels']+=1
            elif v.get('status')=='not_applicable':counts['not_applicable']+=1
            else: counts['empty']+=1
    return dict(product=pid,scenario=scenario,variant=variant,request=d,years=len(t['rows']),
                table=t['table_key'],tables=len(tables),columns=len(t['columns']),**counts,
                gaps=sum(gaps.values()),reasons=dict(gaps),guarantee=case.get('guarantee_status'),
                amounts_sha256=hashlib.sha256(json.dumps(amounts).encode()).hexdigest(),
                trace=result.get('trace'),curve=case.get('curve'),display=case.get('publication_status'),
                seconds=round(perf_counter()-start,2))


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('products',type=int,nargs='*')
    parser.add_argument('--variant',action='store_true')
    parser.add_argument('--source',action='store_true')
    parser.add_argument('--scenario',type=int,default=0)
    parser.add_argument('--out')
    args=parser.parse_args()
    rows=[]
    for pid in args.products or sorted(PRODUCTS):
        for variant in ([False,True] if args.variant else [False]):
            try:
                r=measure(pid,args.scenario,variant,args.source)
                if variant and 'amounts_sha256' in rows[-1]:
                    r['changed'] = rows[-1]['amounts_sha256'] != r['amounts_sha256']
                print(pid,variant,r['years'],r['gaps'],r.get('empty',0),r.get('not_applicable',0),r['seconds'],flush=True)
            except Exception as e:
                import traceback
                r=dict(product=pid,variant=variant,error=type(e).__name__,line=traceback.extract_tb(e.__traceback__)[-1].lineno)
                print(r,flush=True)
            rows.append(r)
        live.snapshot.cache_clear()
        if args.out:
            (OUTPUT/(args.out+'.json')).write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf8')
    if any(r.get('error') or r.get('empty') or r.get('changed') is False or not r.get('amounts') for r in rows):
        raise SystemExit(1)


if __name__=='__main__':
    main()
