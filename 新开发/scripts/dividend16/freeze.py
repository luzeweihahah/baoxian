"""Freeze the source-side baseline without loading a calculator or preview."""
from pathlib import Path
import json, hashlib, gzip, csv
from collections import Counter
from bisect import bisect_right
from decimal import Decimal as D
DEV=Path(__file__).resolve().parents[2]
OUT=DEV/'.runtime/dividend16'
SRC=DEV/'verified-materials/acceptance-20261212'
CUT=DEV/'.runtime/codex-cutover-20261212'
BASE=CUT/'release-04'
UUID='e45a119e-54de-4799-9afb-cfa1f315f107'
def public(i):
    # Transport key only. Keep the association id intact, including in the manifest.
    return int(i) if i.isdecimal() else int(i.replace('-','')[:12],16)
def sha(p):
    with p.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()
def read(p):return json.loads(p.read_bytes())
def encode(v):return json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False,default=str).encode()
def digest(v):return hashlib.sha256(encode(v)).hexdigest()
def write(p,v):
    p.parent.mkdir(exist_ok=True,parents=True)
    p.write_bytes(encode(v))
def team(i):
    if i in ('510','511','512','513','514'):return 'taikang'
    if i in ('519','520','521','526','552','554'):return 'xinhua'
    if i in ('528','538','541','542',UUID):return 'taiping'
    raise ValueError(i)
def freeze():
    import pdfplumber
    pins=read(SRC.with_suffix('.pin.json'))['files']
    def checked(f):
        p=SRC/f
        assert sha(p)==pins[f],f
        return p
    sources={(r['id'],r['type']):r['sha256'] for r in read(checked('originals/sources.json'))}
    products={r['id']:r for r in read(checked('acceptance.json'))['products'] if '分红型' in r['name']}
    names={r['id']:r for r in read(checked('bindings.json'))}
    assert len(products)==16 and len(set(map(public,products)))==16
    assert not set(map(public,products))&set(map(int,read(BASE/'manifest.json')['products']))
    receipts={r['id']:r for r in read(checked('brochure-result.json'))}
    refs={}
    for i,r in products.items():
        assert names[i]['name_match'] and all(names[i]['attachments'].values())
        assert receipts[i]['status']=='pass' and not receipts[i]['issues']
        docs={}
        for k in ['brochure','cash','rate','terms']:
            p=checked(f'originals/{i}/{k}.pdf')
            assert sha(p)==sources[i,k]
            docs[k]=sources[i,k]
        for k in ('rate','cash'):
            f=('rate-revision' if k=='rate' else 'candidates')+f'/{i}/{k}.rows.tsv.gz'
            checked(f)
            assert pins[f]==r['pdf'][k]['pin']
            comparison=read(checked(f"diff/{'rate-v2' if k=='rate' else 'cash'}/{i}.json"))
            assert comparison['source']==docs[k] and comparison['candidate']==pins[f] and comparison['key_pass']
            checked(f'blind-{k}/{i}.rows.tsv.gz')
            assert comparison['independent']==pins[f'blind-{k}/{i}.rows.tsv.gz']
        checked(f'terms-revision/{i}.json')
        tables=read(checked(f'candidates/{i}/brochure.semantics.json'))
        rows={}; coords={}; issues=[]; modes=Counter()
        with pdfplumber.open(SRC/f'originals/{i}/brochure.pdf') as pdf:
            for s in tables:
                xs,ys=s['xs'],s['ys']
                page=pdf.pages[s['page']-1]
                grid=[[[] for _ in xs[:-1]] for _ in ys[:-1]]
                for ch in page.chars:
                    x=bisect_right(xs,(ch['x0']+ch['x1'])/2)-1
                    y=bisect_right(ys,(ch['top']+ch['bottom'])/2)-1
                    if 0<=x<len(xs)-1 and 0<=y<len(ys)-1:grid[y][x].append(ch)
                for j,line in enumerate(s['rows']):
                    yr=int(line[0])
                    assert yr not in rows and len(line)==len(s['cols'])
                    rows[yr]=line
                    coords[yr]=[s['page'],j]
                    for k,raw in enumerate(line):
                        if s['source_method'].startswith('native'):
                            actual=''.join(ch['text'] for ch in sorted(grid[j][k],key=lambda a:a['x0'])).replace(',','').strip()
                            if actual!=raw.replace(',','').strip():issues.append([yr,k,actual,raw])
                            modes['pdf_native']+=1
                        else:modes['image_receipt']+=1
        assert len(rows)>0 and sum(modes.values())==receipts[i]['counts']['slots']
        refs[i]=dict(name=r['name'],public_id=public(i),docs=docs,team=team(i),conditions=tables[0]['conditions'],
                     cols=tables[0]['cols'],rows=rows,coords=coords,modes=modes,native_issues=issues,source=names[i]['page'])
        print(i,public(i),modes,len(issues),issues[:2])
    dest=OUT/'independent/reference.json'
    if dest.exists():assert read(dest)==json.loads(encode(refs))
    else:write(dest,refs)
    print('source seal',sha(dest))
if __name__=='__main__':freeze()
