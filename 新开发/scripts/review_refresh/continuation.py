"""Test every restored cash-value coordinate against a retained physical table."""
import argparse
from collections import Counter
from decimal import Decimal
from pathlib import Path
import sys

from replay_run import APP, DEV, OUT, REL, digest, guard, read, save, sha
import evidence

BASE = OUT.parent
sys.path.insert(0, str(APP))


def request(pid, p):
    q = dict(age=p['age'], sex=p['sex'], payment_mode='annual',
             payment_years=p['pay'], annual_premium=str(p['premium']),
             coverage_years=p['new_years'], scenario_axes={})
    if pid == 415:
        q.update(scenario_axes={'payment_term_kind':p['axis']}, dividend_factor=100,
                 dividend_scenario_id='415-published-accumulate')
    return q


def clean_amount(x):
    return Decimal(str(x).replace(',', '').strip())


def values(case, key):
    tables = case.get('tables', [])
    if not tables:
        return {}
    index, = [i for i, col in enumerate(tables[0]['columns']) if col['column_key'] == key]
    return {r['year']: r['cells'][index] for r in tables[0]['rows']}


def run(pid, stage):
    import live
    candidate = stage != 'before'
    numeric = read(BASE / 'numeric' / f'{pid}.json')
    cv = numeric['documents']['cash_values']
    projection, = cv['projections'].values()
    keys = {tuple(k): (loc, raw) for _, k, loc, raw in read(DEV / projection['path'])}
    layout = cv['source']['physical_layout']
    assert sha(DEV / layout['path']) == layout['sha256']
    grids = {t['table_id']:t for t in read(DEV / layout['path'])['tables']}
    old = read(BASE / 'continuation' / f'{pid}-before.json')['runs'] if candidate else None
    checks = []
    counts = Counter()
    for n, p in enumerate(numeric['impact']['probes']):
        fields = request(pid,p)
        result = live.run_trial(pid,fields)
        case = result['case']
        cells = values(case, 'basic_cash' if pid == 315 else 'c07')
        record = dict(request=fields, status=result['status'], guarantee=case.get('guarantee_status'),
                      tables=len(case['tables']), row_count=len(cells), missing=result.get('missing'),
                      table_digest=digest(case['tables']),
                      cash_values=[cells.get(y,{}).get('amount') for y in range(1,p['new_years']+1)])
        counts['requests'] += 1
        counts['with_table'] += bool(cells)
        counts['guarantee_complete'] += record['guarantee']=='complete'
        counts['all_columns_available'] += bool(cells) and not any(
            c.get('gap') for t in case['tables'] for r in t['rows'] for c in r['cells'])
        if candidate:
            assert fields == old[n]['request'] and set(cells)==set(range(1,p['new_years']+1)), (pid,fields)
            record.update(before_status=old[n]['status'], before_rows=old[n]['row_count'],restored=[])
            for year,cell in cells.items():
                key=('cash',p['age'],p['sex'],p['pay'],year,p['axis'])
                loc,unit = keys[key]
                raw = cell.get('original_cell') or {}
                expected = clean_amount(unit)*p['premium']/1000
                assert clean_amount(cell['amount']) == expected, (key,expected,cell)
                before=old[n]['cash_values'][year-1]
                if before is not None:
                    assert clean_amount(before)==expected, (key,before,expected)
                    counts['existing_amounts_equal'] += 1
                counts['cash_checked'] += 1
                if not p['restored'][0]<=year<=p['restored'][1]:
                    continue
                assert before is None, (key,before)
                t=grids[raw['table_id']]
                physical=t['grid'][raw['row']][raw['column']][0]
                assert (t['page']==loc[0]==raw['page'] and clean_amount(physical)==clean_amount(unit)
                        and raw['document_id']==cv['source']['document_id']), (key,raw,loc,unit)
                counts['restored_amounts'] += 1
                record['restored'].append(dict(year=year,page=t['page'],row=raw['row'],column=raw['column'],
                                               raw=physical,amount=cell['amount']))
        checks.append(record)
    if candidate:
        assert counts['restored_amounts']==numeric['impact']['added']*2
    save(BASE / 'continuation' / f"{pid}-{stage}.json",
         dict(pid=pid, counts=counts, runs=checks, source=layout))
    print(pid,dict(counts),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage',choices=['before','after','final'])
    args=parser.parse_args()
    sys.addaudithook(guard)
    import build, live, refresh_cases
    if args.stage=='final':
        from final_replay import install, CANDIDATE
        install()
        path = CANDIDATE
    elif args.stage=='after':
        evidence.install()
        path = BASE / 'candidate'
    else:
        path = REL
    refresh_cases.use_snapshots(path)
    for pid in (315,415):
        run(pid,args.stage)


if __name__=='__main__':
    main()
