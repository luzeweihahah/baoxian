"""Compare the displayed amounts in each matched example with the actual handoff grid."""
from collections import Counter
from decimal import Decimal
import gc
import sys

from replay_run import APP, guard, read, save, sha, digest
from final_replay import BASE, CANDIDATE, FINAL, install
from evidence import HAND

RR = BASE.parent


def display(cell):
    if cell.get('approximation'):
        return Decimal(cell['approximation']['amount'])
    if cell.get('gap'):
        return None
    if cell.get('amount') is not None:
        return Decimal(cell['amount'])
    return None


def matches(tab, expected):
    return (tab.get('conditions_match') and tab.get('table_key') == expected['table_key']
            and tab.get('case_id') == expected['case_id'])


def select(pid, rec, tests, info):
    approved = ('archive-', 'registered-', 'direct-', 'pay-', 'age-')
    picks = []
    for test in tests:
        tag = test['id']
        if not tag.startswith(approved) or 'double' in tag or 'outside' in tag:
            continue
        data = rec['results'][digest(test['request'])]
        for table in data.get('case', {}).get('tables', []):
            if matches(table, info):
                idx = next(i for i,prefix in enumerate(approved) if tag.startswith(prefix))
                picks.append((idx, test, table))
    if picks:
        return min(picks,key=lambda x:x[0])[1:]
    # Some old archived requests omitted their annual mode. Use the registration's
    # exact conditions rather than treating a non-matching display as the example.
    import live
    q = dict(info['candidate_trial']['request'])
    if rec['options'].get('curve'):
        if not q.get('dividend_scenario_id'):
            q['dividend_scenario_id'] = rec['options']['defaultDividend']
        q['dividend_factor'] = 100
    if pid == 115:
        q['partner_basic_amount'] = '100000'
    output = live.run_trial(pid,q)
    table, = [t for t in output['case']['tables'] if matches(t,info)]
    return dict(id='exact-registration',request=q),table


def compare(table, original, grids):
    cells = {(row['year'],col['column_key']):val for row in table['rows']
             for col,val in zip(table['columns'],row['cells'],strict=True)}
    counts, sources, differences = Counter(), Counter(), []
    for row in original['rows']:
        year = row['policy_year']
        for key,src in row['cells'].items():
            if src.get('amount') is None:
                continue
            loc = src['location']
            grid = grids[loc['table_id']]
            raw = grid['grid'][loc['row']][loc['column']][0]
            assert grid['page']==loc['page'] and raw==src['raw']
            expected = Decimal(src['amount'])
            cell = cells.get((year,key), {})
            value = display(cell)
            reason = cell.get('reason')
            if value is None:
                state='unavailable' if cell else 'not_shown'
            elif value == expected:
                state='equal'
            elif abs(expected-value) <= Decimal(1):
                state='within_one'
            else:
                state='over_one'
            counts[state] += 1
            sources[cell.get('status','absent')] += 1
            if state!='equal':
                differences.append(dict(year=year,column=key,location=loc,raw=raw,expected=str(expected),
                                        actual=str(value) if value is not None else None,state=state,reason=reason))
    return counts,sources,differences


def audit(item):
    pid=item['product_id']
    sample=read(RR/f'brochure/{pid}.json')['tables']
    tables=read(RR/f'brochure/{pid}.map.json.gz')['published_tables']
    assert len(tables)==len(sample)
    layout = HAND / item['file']
    assert sha(layout)==item['merged_sha256']
    grids={t['table_id']:t for t in read(layout)['tables']}
    tests=read(FINAL/f'inputs/{pid}.json')
    run=read(FINAL/f'candidate/{pid}.json.gz')
    assert run['stamp']['sources'][str(pid)]==sha(CANDIDATE/f'published/{pid}.json.gz')
    counts,origins,details=Counter(),Counter(),[]
    for proof,orig in zip(sample,tables,strict=True):
        assert (proof['table_key'],proof['case_id']) == (orig['table_key'],orig['case_id'])
        request,table = select(pid,run,tests,proof)
        c,o,d = compare(table,orig,grids)
        counts.update(c)
        origins.update(o)
        details.append(dict(table=orig['table_key'],case=orig['case_id'],input=request,counts=c,origins=o,
                            differences=d,table_digest=digest(table)))
    count = item['counts'].get('amounts',item['counts'].get('source_numbers'))
    assert sum(counts.values())==count,(pid,count,counts)
    save(RR/f'disclosed/{pid}.json',dict(pid=pid,counts=counts,origins=origins,tables=details,
                                      layout_sha256=sha(layout),snapshot=run['stamp']['sources'][str(pid)]))
    return dict(product=pid,counts=dict(counts),origins=dict(origins),tables=len(tables),
                extra=sum(d['input']['id']=='exact-registration' for d in details))


def main():
    sys.addaudithook(guard)
    sys.path.insert(0,str(APP))
    import build,live,refresh_cases
    install()
    refresh_cases.use_snapshots(CANDIDATE)
    summary,totals,status=[],Counter(),Counter()
    for item in read(HAND/'manifest.json')['products']:
        result = audit(item)
        summary.append(result)
        totals.update(result['counts'])
        status.update(result['origins'])
        if set(result['counts']) - {'equal'}:
            print(result['product'],result['counts'],flush=True)
        gc.collect()
    assert len(summary)==31 and sum(totals.values())==9578
    save(RR/'disclosed/summary.json',dict(products=summary,counts=totals,origins=status,
        tables=sum(i['tables'] for i in summary), extra=sum(i['extra'] for i in summary)))
    print(len(summary),totals,status)


if __name__ == '__main__':
    main()
