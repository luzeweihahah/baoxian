"""Read back the sealed release, including the previously accepted 31 products."""
from freeze import *
import sys
HERE=Path(__file__).resolve().parent

def first_hash(table):
    items=[]
    for row in table['rows']:
        for col,c in zip(table['columns'],row['cells'],strict=True):
            v=(c.get('approximation') or {}).get('amount',c.get('amount'))
            if v is not None and not c.get('gap'):items.append((row['year'],col['column_key'],str(v)))
    return hashlib.sha256(json.dumps(items).encode()).hexdigest()
def checks(case,query):
    return dict(request=query,digest=digest(case['tables']),prior_hash=first_hash(case['tables'][0]),
                tables=len(case['tables']),guarantee=case['guarantee_status'],display=case['publication_status'])

import httpx, os, time, secrets, subprocess, socket
from contextlib import contextmanager
@contextmanager
def staging(name,port):
    pin=read(CUT/('checks-'+name)/'pin.json')
    token=secrets.token_urlsafe(48)
    with socket.socket() as sock:sock.bind(('127.0.0.1',port))
    with (OUT/(name+'-stage.log')).open('ab') as log:
        proc=subprocess.Popen([sys.executable,'-B','-X','utf8',str(CUT/name/'app/published_server.py'),pin['sha256'],str(port)],
            stdout=log,stderr=log,env=dict(os.environ,PUBLISHED_CLIENT_TOKEN=token),creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            for _ in range(150):
                if proc.poll() is not None:raise RuntimeError('staging boot failure')
                try:
                    r=httpx.get(f'http://127.0.0.1:{port}/health',trust_env=False,timeout=3)
                    if r.json()['edition']==pin['sha256']:break
                except httpx.HTTPError:time.sleep(.5)
            else:raise TimeoutError
            yield token
        finally:
            import psutil
            if proc.poll() is None:
                for child in psutil.Process(proc.pid).children():
                    if pin['sha256'] in child.cmdline():child.terminate()
                proc.terminate()
                proc.wait(20)
def verify(name,port,token,scope='full'):
    checksdir=CUT/('checks-'+name)
    pin=read(checksdir/'pin.json')
    folder=CUT/name
    data=read(folder/'manifest.json')['products']
    assert len(data)==47
    report=dict(edition=pin['sha256'],errors=[],products={})
    base=f'http://127.0.0.1:{port}'
    client=httpx.Client(trust_env=False,base_url=base,timeout=180,headers={'Authorization':'Bearer '+token})
    def get(url,q=None):
        r=client.get(url) if q==None else client.post(url,json=q)
        assert r.headers.get('x-product-edition')==pin['sha256']
        r.raise_for_status()
        return r.json()
    assert get('/health')['read_only']
    assert httpx.get(base+'/api/products',trust_env=False).status_code==401
    assert client.post('/api/tasks',json={}).status_code in (404,405)
    for path in ('/manifest.json','/seal.json','/published/510.json.gz','/api/products/29','/api/products/266','/api/products/267'):
        assert client.get(path).status_code==404
    assert set(data)=={str(r['id']) for r in get('/api/products')}=={str(r['id']) for r in get('/data/catalog.json')}
    for pid,p in sorted(data.items(),key=lambda x:'source_id' not in x[1]):
        if scope=='new' and 'source_id' not in p:continue
        detail=get(f'/api/products/{pid}')
        assert all(detail[k]==p[k] for k in ('edition','registration','release'))
        assert {str(d['id']):d['sha'] for d in detail['documents']}==p['documents']
        assert get(f'/data/{pid}.json')==read(folder/f'data/{pid}.json')
        for no,h in p['documents'].items():
            resp=client.get('/originals/'+no+'.pdf').raise_for_status()
            assert hashlib.sha256(resp.content).hexdigest()==h and resp.headers['x-product-edition']==pin['sha256']
        opts=get(f'/api/trial/{pid}/options')
        ev=get(f'/api/products/{pid}/evidence')
        row=dict(originals=len(p['documents']),formulas=len(ev['formulas']),tests=[])
        if 'source_id' in p:
            assert any(str(r['id'])==pid for r in get('/api/products?q='+p['source_id']))
            assert opts['dividendPolicy']['methods'] and ev['formulas']
            first=opts['example']
            premium=get(f'/api/products/{pid}/illustration/premium',first)
            assert D(premium['basic_amount'])>0
            vals=get(f'/api/products/{pid}/illustration/years',dict(conditions=first,years=[1],metrics=['cash_value']))
            flat=get(f'/api/products/{pid}/illustration/years',dict(first,years=[1],metrics=['cash_value']))
            assert flat==vals and D(vals['rows'][0]['cash_value'])>=0
            invalid=client.post(f'/api/trial/{pid}',json=dict(first,age=123))
            assert invalid.status_code==422
        for test in p['checks']:
            case=get(f'/api/trial/{pid}',test['request'])['case']
            actual=checks(case,test['request'])
            assert all(test[k]==v for k,v in actual.items()),(pid,{k:v for k,v in actual.items() if v!=test[k]})
            cells=[c for line in case['tables'][0]['rows'] for c in line['cells']]
            actual.pop('request')
            row['tests'].append(dict(actual,first_cells=len(cells),first_amounts=sum(not c.get('gap') and
                (c.get('approximation') or {}).get('amount',c.get('amount'))!=None for c in cells),gaps=sum(bool(c.get('gap')) for c in cells)))
        report['products'][pid]=row
        print(pid,end=' ',flush=True)
    print('passed',len(report['products']))
    write(checksdir/f'http-{port}.json',report)
    if port==3001:
        assert read(CUT/'active.json')==pin and len(report['products'])==47
        write(CUT/'http-verification.json',report)
if __name__=='__main__':
    name=sys.argv[1]
    if 'live' in sys.argv:verify(name,3001,read(CUT/'private/keys.json')['reader'])
    else:
        port=18717 if 'form' in sys.argv else 18716
        with staging(name,port) as token:
            if 'form' in sys.argv:
                subprocess.run(['node',str(HERE/'form16.mjs'),str(port),name],env=dict(os.environ,STAGE_TOKEN=token),check=True)
            else:verify(name,port,token,'new' if 'new' in sys.argv else 'full')
