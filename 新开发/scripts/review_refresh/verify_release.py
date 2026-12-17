"""Check the sealed refresh against the independently recorded candidate replay."""
import hashlib
import sys
from pathlib import Path

import pin
from replay_run import APP
from final_replay import CANDIDATE
ROOT=pin.CUT
RR=CANDIDATE.parent
TARGET=ROOT/'release-04'
CHECKS=ROOT/'checks-release-04'

def condition(ok, detail):
    if not ok:
        raise ValueError(detail)


def first_hash(table):
    data = []
    for line in table['rows']:
        for col,cell in zip(table['columns'],line['cells'],strict=True):
            number=(cell.get('approximation') or {}).get('amount',cell.get('amount'))
            if number is not None and not cell.get('gap'):
                data.append((line['year'],col['column_key'],str(number)))
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()



from replay_run import read, digest, sha, save
from final_replay import FINAL
sys.path.insert(0, str(APP))
import verify_reviewed as http


def verify(pid, info):
    archived = read(CANDIDATE/f'review-current/{pid}.json')
    item = http.get(f'/data/{pid}.json')
    condition(archived['scenarios']==item['scenarios'],pid+' archive')
    meta=http.get(f'/api/products/{pid}')
    condition(all(meta[k]==info[k] for k in ('edition','registration','release')),pid+' identity')
    condition({str(d['id']):d['sha'] for d in meta['documents']}==info['documents'],pid+' document list')
    for doc_id,h in info['documents'].items():
        r=http.client.get(f'/originals/{doc_id}.pdf').raise_for_status()
        condition(hashlib.sha256(r.content).hexdigest()==h and r.headers['x-product-edition']==http.pin['sha256'],
                  'wrong original '+doc_id)
    recorded=read(FINAL/'candidate'/f'{pid}.json.gz')
    condition(recorded['stamp']['sources'][pid]==info['snapshot_sha256'],pid+' source')
    options=http.get(f'/api/trial/{pid}/options')
    condition(options==recorded['options'],pid+' options')
    evidence=http.get(f'/api/products/{pid}/evidence')
    row=dict(originals=len(info['documents']), formulas=len(evidence['formulas']),tests=[],
             archives=len(item['scenarios']), snapshot_sha256=info['snapshot_sha256'])
    for i,expected in enumerate(info['checks']):
        query=expected['request']
        before=recorded['results'][digest(query)]['case']
        prior=first_hash(before['tables'][0])
        condition(prior==expected['prior_hash'],pid+' prior amount reference')
        response=http.get(f'/api/trial/{pid}',query)
        case=response['case']
        tables=case['tables']
        actual=digest(tables)
        if actual!=expected['digest'] or tables!=before['tables']:
            save(CHECKS/f'diff-{pid}-{i}.json.gz',response)
            raise ValueError(f'#{pid} full-table discrepancy {i}')
        condition(len(tables)==expected['tables'] and case['guarantee_status']==expected['guarantee']
                  and case['publication_status']==expected['display'],pid+' state')
        first=tables[0]
        condition(prior==first_hash(first),pid+' displayed amounts')
        cells=[c for line in first['rows'] for c in line['cells']]
        row['tests'].append(dict(digest=actual,tables=len(tables),prior_hash=prior,
            first_cells=len(cells),first_amounts=sum(not c.get('gap') and
            (c.get('approximation') or {}).get('amount', c.get('amount')) is not None for c in cells),
            gaps=sum(bool(c.get('gap')) for c in cells),guarantee=case['guarantee_status'],
            display=case['publication_status']))
    return row


if __name__=='__main__':
    condition(http.root==TARGET and http.pin==read(CHECKS/'pin.json') and
              http.manifest['format']=='canonical-review-v1','wrong edition')
    condition(sha(CANDIDATE/'comparison.json')==http.manifest['review_manifest'],'review drift')
    # Reuse the common authentication, product-boundary and read-only checks.
    # The comparison here uses canonical JSON because replay_run stores sorted objects.
    http.report['comparison']='review-refresh-31/replay-final/candidate'
    http.verify=verify
    http.run()
    save(CHECKS/'http-verification.json',http.report)
