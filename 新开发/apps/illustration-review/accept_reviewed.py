"""Gate the local web page on this edition's complete replay and MCP readback."""
import json
import hashlib
from pathlib import Path

import httpx

state=Path(__file__).resolve().parents[2]/'.runtime/codex-cutover-20261212'


def read(name):
    return json.loads((state/name).read_bytes())


def check(ok,msg):
    if not ok:
        raise ValueError(msg)


def accept():
    pin=read('active.json')
    sha=pin['sha256']
    release=state/pin['release']
    check(hashlib.sha256((release/'seal.json').read_bytes()).hexdigest()==sha,'bad seal')
    for name,digest in read(release/'seal.json').items():
        with (release/name).open('rb') as fp:
            check(hashlib.file_digest(fp,'sha256').hexdigest()==digest,'file changed '+name)
    source=read(release/'manifest.json')['products']
    http=read('http-verification.json')
    check(http['edition']==sha and not http['errors'] and http['products'].keys()==source.keys(),'HTTP replay incomplete')
    trials=[]
    originals=set()
    for pid,info in source.items():
        verified=http['products'][pid]
        check(len(verified['tests'])==len(info['checks'])==2 and verified['originals']==len(info['documents']),pid)
        originals.update(info['documents'])
        for expected,actual in zip(info['checks'],verified['tests']):
            check(expected['digest']==actual['digest'] and expected['guarantee']==actual['guarantee']
                  and expected['display']==actual['display'] and actual['prior_hash'],pid)
            trials.append(actual)
    mcp=read('mcp-verification.json')
    tools=read('gateway-tools.json')
    check(mcp['health']=='ok' and not mcp['tools_enabled'] and tools['selected']==['baoxian'],'gateway tools')
    expected={'calculate_insurance_premium','query_insurance_years','get_product','search_products',
              'read_insurance_evidence','full_illustration'}
    check(expected==set(mcp['tools']) and all(mcp[k] is True for k in expected),'MCP smoke')
    enabled=set(tools['enabled'])
    check({'mcp__baoxian__'+name for name in expected} <= enabled <=
          {'mcp__baoxian__'+name for name in expected | {'list_resources','read_resource','list_prompts','get_prompt'}},
          'unexpected gateway capabilities')
    check(sha in (state/'private/hermes/config.yaml').read_text(encoding='utf-8'),'gateway release')
    with httpx.Client(timeout=30,trust_env=False) as client:
        for port in (3001,5173):
            status=client.get(f'http://127.0.0.1:{port}/health').raise_for_status().json()
            check(status['edition']==sha and status['products']==len(source) and status['read_only'],'endpoint mismatch')
        auth={'Authorization':'Bearer '+read('private/keys.json')['gateway']}
        client.get('http://127.0.0.1:8642/health/detailed',headers=auth).raise_for_status()
        check(len(client.get('http://127.0.0.1:8765/data/catalog.json').raise_for_status().json())==31,'source')
    summary=dict(edition=sha,products=len(source),originals=len(originals),trials=len(trials),
                 all_tables=sum(t['tables'] for t in trials),first_cells=sum(t['first_cells'] for t in trials),
                 first_amounts=sum(t['first_amounts'] for t in trials),
                 first_gaps={p:[t['gaps'] for t in r['tests']] for p,r in http['products'].items()
                             if any(t['gaps'] for t in r['tests'])},
                 tools=sorted(expected),prior_db_imported=False)
    manifest=read(release/'manifest.json')
    if manifest.get('format')=='canonical-review-dividend-v1':
        # Verify both the original registration set and the exact input identities
        # of the independently audited extension before enabling public readback.
        prior=manifest['base']
        check(prior['release']=='release-04' and
              hashlib.sha256((state/'release-04/seal.json').read_bytes()).hexdigest()==prior['sha256'] and
              (state/('accepted-'+prior['sha256'])).is_file(),'unaccepted base')
        base=read('release-04/manifest.json')['products']
        check(len(base)==31 and all(source.get(k)==v for k,v in base.items()),'prior registrations changed')
        directory=state.parent/'dividend16/independent'
        check(hashlib.sha256((directory/'reference.json').read_bytes()).hexdigest()==manifest['source_reference'],
              'source-side reference mismatch')
        refs=read(directory/'reference.json')
        audit=read(directory/f"audit-{pin['release']}.json")
        forms=read(directory/f"form-{pin['release']}-18717.json")
        extra=set(source)-set(base)
        check(set(refs)==set(audit) and extra==set(forms)=={str(x['public_id']) for x in refs.values()},
              'independent scope')
        for sid,ref in refs.items():
            pid=str(ref['public_id'])
            item=source[pid]
            result=audit[sid]
            check(item['source_id']==sid and set(item['documents'].values())==set(ref['docs'].values())
                  and result['archive_gaps']==0 and result['rate_cases'] and result['cash_cells']
                  and result['negative']>=9 and not result['variant_gaps']
                  and all(abs(int(x[2])-int(x[3]))<=1 for x in result['differences'])
                  and result['matched']+len(result['blanks'])+len(result['differences'])==sum(ref['modes'].values())
                  and forms[pid]['years']==result['years'] and forms[pid]['originals']==4
                  and not any(t['gaps'] for t in http['products'][pid]['tests']),pid+' incomplete')
        check(len(source)==47 and len(originals)==188 and len(trials)==94,'unexpected dividend scope')
    else:
        check(len(source)==31 and len(originals)==124 and len(trials)==62,'unexpected handover scope')
    marker=state/f'accepted-{sha}'
    marker.write_text(json.dumps(summary,indent=2),encoding='utf-8')
    try:
        with httpx.Client(base_url='http://127.0.0.1:5173',trust_env=False,timeout=150) as client:
            for path in ('/','/app.js','/style.css','/data/catalog.json','/data/112.json','/api/trial/112/options'):
                check(client.get(path).raise_for_status().headers['x-product-edition']==sha,path)
            result=client.post('/api/trial/112',json=source['112']['checks'][0]['request']).raise_for_status().json()
            check(result['case']['tables'][0]['rows'],'page test failed')
    except Exception:
        marker.rename(state/f'failed-{sha}')
        raise
    print(json.dumps(summary))


if __name__=='__main__':
    accept()

