"""Grade three different questions separately: Excel replication, old engine error and missing-pay inference."""
import csv,math
from decimal import Decimal as D, ROUND_HALF_UP
from collections import Counter,defaultdict
from inputs import *
from extract import load

def through(family,axis):
    # Distinct horizons of the *presentation*, including the pension/maturity convention.
    if family in ('single_term','mixed_term','single_matrix','hundred_term'):return int(axis[3])
    if family=='year_cash':return 106-axis[1]
    return 105-axis[1]

def fixed(j):
    return '新增保额' if j['family'] in ('rb','amount_cum') else '现金红利'

def policy(tab,family,key,premium):
    if key not in tab:raise KeyError(f'所选条件没有对应的交费基准 {key}')
    if not math.isfinite(premium) or premium<=0:raise ValueError('保费须为正数')
    v=tab[key][0]
    return [D(str(x))*D(str(premium))/10000 for x in v[:through(family,key)]]

def digits(j):
    # Read the target precision from the actual ROUND formula, not the expected amounts.
    if j['family'] not in ('mixed_life','mixed_term','single_term'):return None
    import openpyxl
    book=openpyxl.load_workbook(LAB/j['source'],read_only=True,keep_links=False)
    try:
        formula=book.worksheets[j['outputSheet']-1][j['columns'][1]+str(j['first'])].value
        match=re.search(r'\*份数,\s*(\d+)\)',formula)
        if not match:raise ValueError(formula)
        return int(match[1])
    finally:book.close()

class Errors:
    def __init__(self):
        self.n=0; self.absolute=0.; self.scale=0.; self.peak=0.; self.within=0
    def add(self,estimate,actual):
        delta=abs(estimate-actual)
        self.n+=1;self.absolute+=delta;self.scale+=abs(actual)
        self.peak=max(self.peak,delta);self.within+=int(delta<=1+1e-7)
    def result(self):
        return dict(n=self.n,absolute=self.absolute,scale=self.scale,within=self.within,
                    wape=100*self.absolute/self.scale if self.scale else None,max=self.peak)

def withheld(j,tab):
    # Never use the middle payment duration to construct its own estimate.
    groups=defaultdict(dict)
    for (sex,age,n,term),(values,_) in tab.items():
        groups[sex,age,term][n]=values[:through(j['family'],(sex,age,n,term))]
    parts=defaultdict(lambda:[Errors(),Errors()])
    detail=defaultdict(lambda:[Errors(),Errors()])
    for key,grid in groups.items():
        pays=sorted(grid)
        for lo,mid,hi in zip(pays,pays[1:],pays[2:]):
            near=min((lo,hi),key=lambda p:abs(p-mid))
            weight=(mid-lo)/(hi-lo)
            for t,(left,actual,right) in enumerate(zip(grid[lo],grid[mid],grid[hi],strict=True),1):
                paid=min(t,mid)
                old=grid[near][t-1]*paid/min(t,near)
                new=((1-weight)*left/min(t,lo)+weight*right/min(t,hi))*paid
                for ix in ['all','single_edge' if lo==1 else 'annual_edges','in' if t<=mid else 'after']:
                    p=parts[ix];p[0].add(old,actual);p[1].add(new,actual)
                d=detail[key[2],mid,lo,hi,t];d[0].add(old,actual);d[1].add(new,actual)
    return {k:[z.result()for z in v]for k,v in parts.items()},detail

def receipts(j,folder=LAB):
    """Original native outputs take priority. Never fill an absent result with a model value."""
    def indexed(suffix):
        path=folder/(j['key']+suffix)
        records=read(path) if path.is_file() else []
        rows={str(r['id']):r for r in records}
        if len(rows)!=len(records):raise ValueError('duplicate case in '+str(path))
        return rows
    original=indexed('.actual.json')
    bounded=indexed('.bounded.json')
    planned={c['id']:c for c in j['cases']}
    if bounded and j['family']!='reserve':raise ValueError('unexpected range-limited copy')
    for group in (original,bounded):
        for k,row in group.items():
            if k not in planned or row.get('inputs',planned[k]['write'])!=planned[k]['write']:
                raise ValueError((j['key'],k,'changed inputs'))
    shared=original.keys()&bounded.keys()
    if bounded and not shared:raise ValueError('range-limited copy needs an original control')
    for key in shared:
        if not original[key].get('output') or original[key]['output']!=bounded[key].get('output'):
            raise ValueError((j['key'],key,'Excel calculation differs between copies'))
    actual={**bounded,**original}
    if set(actual)!=set(planned):return None,None
    return actual,dict(original=len(original),bounded=len(bounded),overlap=len(shared),
                       bounded_only=len(bounded)-len(shared))

def compare(j,tab,prior):
    actual,coverage=receipts(j)
    if actual is None:return None
    old={str(x['case']):x for x in prior['answers']}
    rounding=digits(j)
    stats=Counter()
    errs=defaultdict(Errors)
    details=[]
    bad=[]
    for q in j['cases']:
        row=actual.get(q['id'],{})
        key=q['sex'],q['age'],q['pay'],q['term']
        curve=policy(tab,j['family'],key,q['premium'])
        if len(curve)!=through(j['family'],key):raise ValueError(key)
        stats['cases']+=1
        base=prior['example']
        typ='跨年龄性别' if q['purpose']=='跨年龄性别' else '变额' if q['purpose']=='变额' else '同条件' if base['term']==q['term'] and base['pay']==q['pay'] else '跨交费' if base['term']==q['term'] else '跨期限'
        predicted=old[q['id']].get('values',[])
        years,out=(row.get('output',{}).get(c,[])for c in j['columns'])
        cumulative=j['family']=='amount_cum'
        for t,amt in enumerate(curve,1):
            stats['requested']+=1
            coord=j['columns'][1]+str(j['first']+t-1)
            a=out[t-1] if t<=len(out) and years[t-1]==t else None
            if cumulative and t>1 and isinstance(a,(float,int)):
                a=a-out[t-2] if isinstance(out[t-2],(float,int)) else None
            if not isinstance(a,(int,float)) or a<0:
                stats['no_output']+=1
                bad.append([q['id'],key,t,coord,row.get('error',a)])
                continue
            value=float(amt if rounding is None else amt.quantize(D(1).scaleb(-rounding),rounding=ROUND_HALF_UP))
            residual=abs(value-a)
            if residual>1e-6:
                bad.append([q['id'],key,t,coord,value,a]);stats['mismatch']+=1
            else:stats['match']+=1
            stats['peak']=max(stats['peak'],residual)
            before=predicted[t-1] if t<=len(predicted) else None
            if before is None:stats['old_missing']+=1
            else:
                for cat in ('all',typ,'交费期内' if t<=q['pay'] else '交费期后'):
                    errs[cat].add(float(before),a)
            details.append([j['pid'],j['key'],q['id'],typ,*key,q['premium'],t,tab[key][1][t-1],tab[key][0][t-1],j['outputName'],coord,a,value,residual,before,
                            abs(before-a) if before is not None else ''])
    return dict(stats=dict(stats),diff=bad[:8],rounding=rounding,coverage=coverage,
                errors={k:v.result()for k,v in errs.items()}),details

def run():
    jobs=read(LAB/'cases.json')
    prior=read(LAB/'prior.json')
    report={}
    exported=set()
    with gzip.open(LAB/'comparison.csv.gz','wt',encoding='utf-8-sig',newline='') as f, gzip.open(LAB/'leave-pay-out.csv.gz','wt',encoding='utf-8-sig',newline='') as g:
        comparison=csv.writer(f);test=csv.writer(g)
        comparison.writerow('产品编号 工作簿键 案例 组别 性别 投保年龄 交费年数 期间或起领年龄 每期保费 年度 来源表序与坐标 每万基准 演示页 结果格 Excel重算 按键提取 绝对差 现行公式 现行绝对差'.split())
        test.writerow('产品编号 期间或起领年龄 隐藏交费期 较短交费期 较长交费期 保单年度 年度点数 近邻缩放WAPE百分数 双侧插值WAPE百分数'.split())
        for j in jobs:
            md,tab=load(j)
            pid=j['pid']; key=j['key']
            extra=sum(max(0,len(v[0])-through(j['family'],k)) for k,v in tab.items())
            summary=dict(axes=len(tab),years=sum(len(v[0]) for v in tab.values()),downstream_excluded=extra,
                         payments=sorted(set(k[2]for k in tab)),outside=md['outside'],missing=len(md['missing']),metric=md['metric'])
            if pid not in exported:
                summary['holdout'],detail=withheld(j,tab)
                for k,(old,new)in sorted(detail.items()):test.writerow([pid,*k,old.n,old.result()['wape'],new.result()['wape']])
                exported.add(pid)
            else:
                main=next(x for x in jobs if x['pid']==pid)
                _,first=load(main)
                assert set(first)==set(tab)
                summary['repeat_diff']=max(abs(a-b)for k,v in tab.items()for a,b in zip(first[k][0],v[0],strict=True))
            cmp=compare(j,tab,prior[pid])
            if cmp:
                summary['recalc'],rows=cmp
                comparison.writerows(rows)
                print(key,summary['recalc']['stats'],summary['recalc']['diff'][:1],flush=True)
            else:print('pending',key,flush=True)
            report[key]=summary
    save(LAB/'report.json',report)
def resume():
    # Keep the completed first batch and the existing leave-pay-out experiment unchanged.
    prior=read(LAB/'prior.json')
    report=read(LAB/'report.json')
    with gzip.open(LAB/'comparison.csv.gz','rt',encoding='utf-8-sig',newline='') as old, gzip.open(
            LAB/'verified.csv.gz.writing','wt',encoding='utf-8-sig',newline='') as output:
        writer=csv.writer(output)
        todo=read(LAB/'remaining.json')
        keys={j['key'] for j in todo}
        for row in csv.reader(old):
            if row[1] not in keys:writer.writerow(row)
        for j in todo:
            _,tab=load(j)
            cmp=compare(j,tab,prior[j['pid']])
            if not cmp:raise ValueError(j['key']+' still incomplete')
            rec,details=cmp
            report[j['key']]['recalc']=rec
            print(j['key'],rec['stats'],rec['coverage'],rec['diff'][:2],flush=True)
            writer.writerows(details)
    (LAB/'verified.csv.gz.writing').replace(LAB/'verified.csv.gz')
    save(LAB/'verified.json',report)

if __name__=='__main__':
    if '--resume' in sys.argv:resume()
    else:run()


