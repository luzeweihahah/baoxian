"""Replay the export checks through the actual HTTP entry point."""
import json
import sys
from hashlib import sha256
from pathlib import Path

import httpx

state = Path(__file__).resolve().parents[2]/'.runtime/codex-cutover-20261212'
pin = json.loads((state/'active.json').read_bytes())
root = state/pin['release']
manifest = json.loads((root/'manifest.json').read_bytes())
auth = json.loads((state/'private/keys.json').read_bytes())
report = dict(edition=pin['sha256'], products={}, errors=[])
archive = {(str(r['product']),r['variant']):r for group in ('a','b')
           for r in json.loads((state.parent/f'illustration-review/review-final-{group}.json').read_bytes())}
base = 'http://127.0.0.1:'+ (sys.argv[1] if len(sys.argv)>1 else '3001')
client = httpx.Client(base_url=base, trust_env=False, timeout=300, headers={'Authorization':'Bearer '+auth['reader']})


def check(ok, detail):
    if not ok:
        raise ValueError(detail)


def get(path,data=None):
    resp = client.get(path) if data is None else client.post(path,json=data)
    resp.raise_for_status()
    check(resp.headers['x-product-edition']==pin['sha256'], 'wrong edition')
    return resp.json()


def verify(pid, info):
    meta = get(f'/api/products/{pid}')
    check(meta['edition']==info['edition'] and meta['registration']==info['registration']
          and meta['release']==info['release'], 'registration drift')
    check({str(d['id']):d['sha'] for d in meta['documents']}==info['documents'], 'archive mismatch')
    for doc_id, digest in info['documents'].items():
        pdf = client.get(f'/originals/{doc_id}.pdf').raise_for_status().content
        check(sha256(pdf).hexdigest()==digest, 'original mismatch')
    opt=get(f'/api/trial/{pid}/options')
    check(opt['release']==info['release'] and opt['registration']==info['registration'],'options mismatch')
    evidence=get(f'/api/products/{pid}/evidence')
    row=dict(originals=len(info['documents']),formulas=len(evidence['formulas']),tests=[])
    for index, test in enumerate(info['checks']):
        args=test['request']
        out=get(f'/api/trial/{pid}',args)
        case=out['case']
        tables=case['tables']
        digest=sha256(json.dumps(tables,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
        check(digest==test['digest'] and len(tables)==test['tables'], f'table discrepancy {index}')
        check(case.get('guarantee_status')==test['guarantee'] and case.get('publication_status')==test['display'],
              'status mismatch')
        first=tables[0]
        old=archive[pid,bool(index)]
        amounts=[]
        for line in first['rows']:
            for col,cell in zip(first['columns'],line['cells'],strict=True):
                number=(cell.get('approximation') or {}).get('amount',cell.get('amount'))
                if number is not None and not cell.get('gap'):
                    amounts.append((line['year'],col['column_key'],str(number)))
        check(old['request']==args and old['amounts_sha256']==sha256(json.dumps(amounts).encode()).hexdigest(),
              'prior acceptance differs '+str(index))
        row['tests'].append(dict(digest=digest,tables=len(tables),first_amounts=len(amounts),prior_hash=old['amounts_sha256'],
                                  first_cells=sum(len(x['cells']) for x in first['rows']),
                                  gaps=sum(bool(c.get('gap')) for x in first['rows'] for c in x['cells']),
                                  guarantee=test['guarantee'],display=test['display']))
    return row


def run():
    check(get('/health')['read_only'], 'non-readonly service')
    check(sorted(str(x['id']) for x in get('/api/products'))==sorted(manifest['products']), 'unexpected catalog')
    check(httpx.get(base+'/api/products',trust_env=False).status_code==401,'missing auth')
    for path in ('/api/products/29','/data/29.json','/manifest.json','/published/16.json.gz','/seal.json'):
        check(client.get(path).status_code==404,path)
    check(client.post('/api/trial/29',json={}).status_code==404,'old product')
    check(client.post('/api/tasks',json={}).status_code in (404,405),'write access')
    for pid, info in sorted(manifest['products'].items(),key=lambda pair:pair[0]):
        try:
            report['products'][pid]=verify(pid,info)
            print(pid,'ok',flush=True)
        except Exception as exc:
            report['errors'].append([pid,str(exc)])
            print(pid,str(exc)[:130],flush=True)
        (state/'http-verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    check(not report['errors'],'verification failed')


if __name__=='__main__':
    run()

