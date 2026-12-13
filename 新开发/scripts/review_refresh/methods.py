"""Audit one request per available dividend option, separately with a 2% interest probe."""
from collections import Counter
import sys

from final_replay import FINAL, CANDIDATE, install
from replay_run import APP, guard, read, save, sha, digest


def main():
    sys.addaudithook(guard)
    sys.path.insert(0,str(APP))
    import build, live, refresh_cases, dividend_methods
    install()
    refresh_cases.use_snapshots(CANDIDATE)
    rows = []
    for pid in sorted(map(int, read(FINAL/'sources.json')['products'])):
        policy = dividend_methods.describe(pid)
        if not policy:
            continue
        cases = read(FINAL/f'replacement/{pid}.json')['cases']
        by_tag = {tag:case['candidate'] for case in cases for tag in case['tags']}
        requests = {t['id']:t['request'] for t in read(FINAL/f'inputs/{pid}.json')}
        for method in policy['methods']:
            option = method['id']
            tag = 'method-' + option
            query = requests[tag]
            original = by_tag[tag]
            assert original['state'] == 'tables' and query['dividend_option'] == option
            row = dict(product=pid, method=option, request=query, gaps=original['gaps'],
                       source=policy['documentId'], page=policy['page'], input_key=digest(query),
                       snapshot=sha(CANDIDATE/f'published/{pid}.json.gz'))
            if any('累息率未披露' in k for k in row['gaps']):
                trial = dict(query, accumulation_rate='2')
                hit = next((k for k, v in requests.items() if v == trial), None)
                if hit:
                    assert by_tag[hit]['state']=='tables'
                    gaps = by_tag[hit]['gaps']
                else:
                    result = live.run_trial(pid,trial)
                    assert result['case']['tables']
                    gaps = Counter(c.get('reason') or c.get('status') for t in result['case']['tables']
                                   for r in t['rows'] for c in r['cells'] if c.get('gap'))
                    row['extra_trial_tables_sha256'] = digest(result['case']['tables'])
                row.update(probe=trial, probe_origin=hit or 'extra', probe_gaps=gaps)
            rows.append(row)
    counts = dict(products=len(set(r['product'] for r in rows)), pairs=len(rows),
                  complete_without_input=sum(not r['gaps'] for r in rows),
                  rate_probes=sum('probe' in r for r in rows), extra=sum(r.get('probe_origin')=='extra' for r in rows),
                  complete_with_input=sum(not r.get('probe_gaps',r['gaps']) for r in rows))
    save(FINAL/'method-audit.json', dict(counts=counts,methods=rows))
    print(counts)
    print([(r['product'],r['method']) for r in rows if r.get('probe_gaps',r['gaps'])])


if __name__=='__main__':
    main()
