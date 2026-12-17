"""Check annual benefit vs cumulative amount semantically via linked outputs."""
from benchmark import *
def additional(i,increment):
    sa,div,cv={ },defaultdict(dict),defaultdict(dict)
    names=list(books[i]['sheets'])
    assert hashlib.sha256((ROOT/books[i]['name']).read_bytes()).hexdigest()==books[i]['sha256']
    for r,x in rows(i,names.index('费率表')):
        if r==1:
            terms={c:int(x[c][0]) for c in 'BCDEFG'}
            continue
        if x.get('H',('',))[0] not in ('男','女') or 'A' not in x:continue
        for col,p in terms.items():
            val=x.get(col,(None,))[0]
            if not val or float(val)<=0:continue
            sa[int(x['A'][0]),'M' if x['H'][0]=='男' else 'F','-',p]=100*float(val)
    for s,col,d in [('现价数据','H',cv),('累计红利保额','I',div)]:
        for n,row in rows(i,names.index(s)):
            if n<2 or col not in row:continue
            a,g,p,y=int(row['D'][0]),row['E'][0],int(row['B'][0]),int(row['F'][0])
            if a+y>105 or (a,g,'-',p) not in sa:continue
            series=d[a,g,'-',p]
            assert y not in series
            series[y]=float(row[col][0])*100
    a,g,p,scale,col=(40,'F',3,0.1,'K') if increment else (50,'F',5,100,'J')
    path=div[a,g,'-',p]
    cells={n-10:x[col][0] for n,x in rows(i,names.index('计算器'),130) if n>=11 and x.get(col,(None,))[0]}
    assert len(cells)==len(path)
    error=max(abs(v*scale-float(cells[y])) for y,v in path.items())
    assert error<0.001
    assert not set(div)-set(cv)
    if increment:
        for k,x in list(div.items()):
            div[k]={y:round(x[y]-x.get(y-1,0),6) for y in x}
            assert min(div[k].values())>=0
    result=compare(div,cv,sa)
    return dict(name=books[i]['name'],metric='annual paid-up face increment from cumulative' if increment else 'annual cash dividend',cache_check=dict(cached=len(cells),max_error=round(error,8)),cases=len(div),terms=sorted(set(k[-1] for k in div)),source_rows=sum(map(len,div.values())),from_five=result)
if __name__=='__main__':
    out={}
    for h,inc in [('33db6fd9ce',True),('09906bf970',False)]:
        i=next(i for i,b in enumerate(books) if b['sha256'].startswith(h))
        result=out[h]=additional(i,inc)
        print(i,result['terms'],result['cache_check'],result['cases'],flush=True)
        save('additional.json',out)

