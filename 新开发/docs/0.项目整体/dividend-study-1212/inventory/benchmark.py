"""Use same-age, same-sex rows to hide whole target pay periods, not individual years."""
from read_book import *
from collections import defaultdict
from math import isclose
from statistics import median
from itertools import product
IDS={h:next(i for i,b in enumerate(books) if b['sha256'].startswith(h)) for h in ['05fb6d9c9d','d41527a89d','6eb4ad807e','6c4c8782af']}
def load_book(i):
    f=books[i]
    assert hashlib.sha256((ROOT/f['name']).read_bytes()).hexdigest()==f['sha256']
    is_l='DIV_SYS' in f['sheets']
    term='稳如意' in f['name']
    scale=100 if is_l else 1000  # 100,000 premium / 1000 or 100
    div,cv,sa=defaultdict(dict),defaultdict(dict),{}
    sheets_=list(f['sheets'])
    def table(s,skip=1):
        for n,cols in rows(i,sheets_.index(s)):
            if n<=skip or 'A' not in cols:continue
            yield {k:v[0] for k,v in cols.items()}
    for x in table('SA_SYS' if is_l else '基本保额',1 if is_l else 2):
        if is_l:
            a,g,p,t,v=x['E'],x['F'],int(x['C']),'-',x['G']
        else:
            a,g,p,t,v=x['A'],x['B'],1 if x['C']=='趸交' else int(re.search(r'\d+',x['C'])[0]),x['D'] if term else '-',x['F' if term else 'E']
        sa[int(a),g,t,p]=float(v)*scale
    for dataset,sheet in ((div,'DIV_SYS' if is_l else '周年红利（中）'),(cv,'CV_SYS' if is_l else '现金价值')):
        for x in table(sheet):
            if is_l:
                p=int(x['C']);t='-';v=x['H']
                a,g,y=(x['F'],x['G'],x['E']) if dataset is div else (x['E'],x['F'],x['G'])
            elif term:
                p=int(x['A']);a,g,t,y,v=x['B'],x['C'],x['D'],x['E'],x['G']
            else:
                t='-';y,v=x['D'],x['F']
                a,g,p=(x['C'],x['A'],int(x['B'])) if dataset is div else (x['B'],x['C'],int(x['A']))
            if v in (None,''):continue
            # On the terminal-age worksheets the printed year stops at age 105, even
            # where a lookup matrix retains an unused extra position.
            if not term and int(a)+int(y)>105:continue
            series=dataset[int(a),g,t,p]
            assert int(y) not in series
            series[int(y)]=float(v)*scale
    assert all(x in cv and x in sa for x in div)
    return div,cv,sa

def score(pairs):
    if not pairs:return None
    norm=sum(abs(y) for p,y in pairs)
    errors=[abs(p-y) for p,y in pairs]
    return dict(n=len(errors),wape=round(100*sum(errors)/norm,5) if norm else None,mae=round(sum(errors)/len(errors),3),worst=round(max(errors),3))
def compare(div,cv,sa):
    scores=defaultdict(list)
    counts=Counter()
    for a,g,t,p in sorted(div):
        if p==5:continue
        ref=(a,g,t,5);target=(a,g,t,p)
        if ref not in div:continue
        r,d=div[ref],div[target]
        end=max(p,5)
        ys=sorted(set(r)&set(d))
        counts[p]+=1
        for y in ys:
            progress=min(p,y)/min(5,y)
            k1=sa[target]/sa[ref]*progress*5/p
            phase='both_paying' if y<=min(5,p) else 'transition' if y<=end else 'paid'
            estimates={'premium':progress,'sa_progress':k1}
            cy=min(y,end)
            if cy in cv[target] and cy in cv[ref] and cv[ref][cy]:
                estimates['cv_at_cutoff']=cv[target][cy]/cv[ref][cy]
            if phase=='paid' and r.get(end):
                estimates['one_point']=d[end]/r[end]
            if y>end+1 and r.get(end+1) and r.get(end):
                for label,coef in [('premium',progress),('sa_progress',k1),('one_point',d[end]/r[end]),('post_anchor',d[end+1]/r[end+1])]:
                    scores[p,'post_comparable',label].append((r[y]*coef,d[y]))
            for name,k in estimates.items():
                for bucket in (phase,'all') if name!='one_point' else ('paid',):
                    scores[p,bucket,name].append((r[y]*k,d[y]))
    return {str(p):dict(cases=counts[p],metrics={ph:{method:score(pairs) for (q,h,method),pairs in scores.items() if q==p and h==ph} for ph in ['all','both_paying','transition','paid','post_comparable']}) for p in sorted(counts)}
def cached(i,div):
    h=books[i]['sha256'][:10]
    sheet,start,col,scenario,premium={
        '05fb6d9c9d':(2,8,'N',(43,'F','-',5),600000),
        'd41527a89d':(3,8,'M',(40,'F','-',3),1000000),
        '6eb4ad807e':(0,27,'I',(15,'男','5年',1),13000),
        '6c4c8782af':(0,28,'I',(40,'女','-',5),100000)}[h]
    cells={n-start+1:row[col][0] for n,row in rows(i,sheet,140) if n>=start and col in row}
    errors=[abs(float(cells[y])-v*premium/100000) for y,v in div[scenario].items() if cells.get(y) not in (None,'')]
    return dict(cached=len(errors),source=len(div[scenario]),max_error=round(max(errors),9))
if __name__=='__main__':
    output={}
    for h,i in IDS.items():
        div,cv,sa=load_book(i)
        anchor=cached(i,div)
        print(i,len(div),sorted({k[-1] for k in div}),anchor,flush=True)
        assert anchor['max_error']<0.001 and anchor['cached']>0
        results=compare(div,cv,sa)
        report=output[h]=dict(name=books[i]['name'],cache_check=anchor,source_rows=sum(map(len,div.values())),cases=len(div),terms=sorted(set(k[-1] for k in div)),from_five=results)
        report['example40F']={str((t,p)):dict(annual={y:d.get(y) for y in [1,3,5,6,10,11,20,30,50] if y in d},basic=sa[a,g,t,p]) for (a,g,t,p),d in div.items() if a==40 and g in ('F','女')}
        save('benchmark.json',output)

