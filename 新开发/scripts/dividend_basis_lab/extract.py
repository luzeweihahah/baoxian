"""Derive the per-policy-year baseline, retaining the exact workbook key and cell."""
from inputs import *
from decimal import Decimal as D
from itertools import islice
from collections import Counter
import math

def gender(x):
    return {0:'男',1:'女','M':'男','F':'女','男':'男','女':'女'}[x]

def period(x):
    return str(int(x)) if isinstance(x,(float,int)) else x.removesuffix('年')

def req(x):
    if isinstance(x,bool) or not isinstance(x,(int,float)) or not math.isfinite(x):raise ValueError(f'Invalid source value {x!r}')
    return D(str(x))

def annual_rows(b,fam):
    """Yield axis, year, value per 10,000 CNY regular/single premium, cell reference."""
    if fam=='reserve':
        # Two independently indexed tables. Never join by row position alone.
        def index(sheet):
            for n,r in enumerate(islice(b.get_sheet_by_index(sheet-1).iter_rows(),1,None),2):
                start,sex,pay,age,year,scale,v=r
                yield (gender(sex),int(age),int(pay),period(start),int(year)),req(v)/req(scale),n
        net={}
        for key,value,n in index(12):
            if key in net:raise ValueError(key)
            net[key]=(value,n)
        for key,reserve,n in index(11):
            value,j=net.pop(key)
            yield key[:-1],key[-1],(reserve+value)*(D('0.035')-D('.02'))*D('.70')*10000,f'11!G{n}+12!G{j}'
        if net:raise ValueError('unmatched net premiums')
        return
    if fam.startswith('mixed') or fam=='single_term':
        sheet,skip,base,col=3,4,1000,'N'
    elif fam=='base_cash':sheet,skip,base,col=3,3,10000,'K'
    elif fam=='single_matrix':sheet,skip,base,col=2,4,10000,'K'
    elif fam=='year_cash':sheet,skip,base,col=3,3,10000,'J'
    elif fam.startswith('hundred_'):
        sheet=b.sheet_names.index('周年红利（中）')+1
        skip,base,col=1,100,'G' if fam=='hundred_term' else 'F'
    elif fam in ('cd','rb'):sheet,skip,base,col=b.sheet_names.index('DIV_SYS')+1,1,1000,'H'
    elif fam.startswith('amount_'):sheet,skip,base,col=b.sheet_names.index('累计红利保额')+1,1,1000,'I'
    else:raise ValueError(fam)
    tab=b.get_sheet_by_index(sheet-1)
    prior={}
    for n,r in enumerate(islice(tab.iter_rows(),skip,None),skip+1):
        if not any(str(v).strip() for v in r[1:]):continue
        if fam=='single_term':sex,age,term,year=r[1:5];pay=1
        elif fam=='mixed_life':sex,age,pay,_,year=r[1:6];term='终身'
        elif fam=='mixed_term':sex,age,pay,term,_,year=r[1:7]
        elif fam=='base_cash':_,pay,sex,age,year=r[1:6];term='终身'
        elif fam=='year_cash':pay,sex,age,year=r[1:5];term='105'
        elif fam=='single_matrix':pay,term,sex,age,year=r[1:6]
        elif fam=='hundred_term':pay,age,sex,term,year=r[:5]
        elif fam=='hundred_life':sex,pay,age,year=r[:4];term='终身'
        elif fam in ('cd','rb'):pay,_,year,age,sex=r[2:7];term='105'
        elif fam.startswith('amount_'):pay,_,age,sex,year=r[1:6];term='终身'
        key=gender(sex),int(age),int(pay),period(term)
        year=int(year)
        v=req(r[ord(col)-65])
        coordinate=f'{sheet}!{col}{n}'
        if fam=='amount_cum':
            before,prev_n,prev_year=prior.get(key,(D(0),None,0))
            if year!=prev_year+1:raise ValueError((key,year))
            prior[key]=v,n,year
            v-=before
            if prev_n:coordinate+=f'-{col}{prev_n}'
        yield key,year,v*10000/base,coordinate

def extract(job):
    sid=job['sid']
    bk=CalamineWorkbook.from_path(str(LAB/job['source']))
    axes=set(axis_rows(sid))
    fam=job['family']
    if layout(bk)[0]!=fam:raise ValueError(job['file'])
    series=defaultdict(list)
    cells=defaultdict(list)
    outside=Counter()
    for key,y,v,loc in annual_rows(bk,fam):
        if key not in axes:outside['not_in_rate_table']+=1;continue
        if y!=len(series[key])+1:raise ValueError((job['file'],key,loc,y,len(series[key])))
        if v<0:raise ValueError((key,y,v))
        series[key].append(float(v))
        cells[key].append(loc)
    missing=axes-set(series)
    result={'pid':job['pid'],'source_id':sid,'name':job['title'],'family':fam,'sha256':job['sha256'],
            'file':job['file'],'sheets':bk.sheet_names,'missing':sorted(missing),'outside':dict(outside),
            'unit':10000,'metric':'当年新增红利保额' if fam in ('rb','amount_cum') else '年度现金红利',
            'keys':[list(k)+[series[k],cells[k]] for k in sorted(series)]}
    with gzip.open(LAB/(job['key']+'.series.json.gz'),'wt',encoding='utf8',compresslevel=3) as f:
        json.dump(result,f,ensure_ascii=False,separators=(',',':'))
    print(job['pid'],fam,len(series),sum(map(len,series.values())),len(missing),outside,flush=True)

def load(job):
    with gzip.open(LAB/(job['key']+'.series.json.gz'),'rt',encoding='utf8') as f:
        data=json.load(f)
    tab={tuple(r[:4]):r[4:] for r in data.pop('keys')}
    return data,tab

if __name__=='__main__':
    for j in read(LAB/'cases.json'):
        if sys.argv[1:] and j['pid'] not in sys.argv[1:]:continue
        try:extract(j)
        except Exception:
            import traceback
            traceback.print_exc(limit=3)

