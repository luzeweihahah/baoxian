"""仅使用冻结原格与同版归档布局。运行 python -B study.py，无数据库和网络访问。"""
from pathlib import Path
from hashlib import sha256
from itertools import accumulate
import json, gzip

HERE = Path(__file__).resolve().parent
DEV = HERE.parents[3]
R = DEV / '.runtime/illustration-review'
ARC = DEV.parent.parent/'illustration50-data-b/新开发/接入物料/full-illustration-50/data-b'
FIELDS = {20:('annual_addition_d','cumulative_addition_d','total_cash_g','annual_addition_g'),
          214:('c10','c12','c08','c09'),264:('c07','c09','c04','c06'),411:('c11','c12','c05','c06')}
def read(p):
    b=p.read_bytes()
    if p.suffix=='.gz': b=gzip.decompress(b)
    return json.loads(b.decode('utf-8-sig'))

def native(pid,doc,kind='rate_table'):
    root=ARC/str(pid)
    layout, = root.rglob(kind+'.layout.json.gz')
    bindings, = root.rglob(kind+'.bindings.json')
    j=read(layout)
    assert j['source_sha256']==sha256((R/f'originals/{doc}.pdf').read_bytes()).hexdigest()
    segments=read(bindings)['segments']
    assert segments[-1]['id']==('net_premium' if kind=='rate_table' else 'paid_up_addition')
    assert segments[-1]['measure']['basis']==(10000 if pid==411 else 1000)
    pages={x['table_id'] for x in segments[-1]['regions']}
    for t in j['tables']:
        for line in t['grid']:
            if all(isinstance(c,list) for c in line):
                yield t['table_id'] in pages,t['page'],[c[0] for c in line]

def metric(pairs):
    if not pairs: return None
    err=[abs(pred-truth) for pred,truth in pairs]
    return dict(n=len(err),MAE=round(sum(err)/len(err),3),
                WAPE_pct=round(100*sum(err)/sum(abs(t) for _,t in pairs),5),
                max_abs=round(max(err),3))

def interp(a,b,w):
    return a*(b/a)**w if a*b>0 else a+(b-a)*w

def same(flow,n):
    # 每折仅见两侧最近年度值，所有累计、合计和现价均不可见
    years=list(flow)
    result={}
    for mode in ['prev','geo','progress_geo']:
        parts={'all':[],'paying':[],'after':[]}
        for l,y,h in zip(years,years[1:],years[2:]):
            a,b=flow[l],flow[h]
            if mode=='prev': v=a
            elif mode=='geo': v=interp(a,b,(y-l)/(h-l))
            else: v=interp(a/min(l,n),b/min(h,n),(y-l)/(h-l))*min(y,n)
            parts['all'].append((v,flow[y]))
            parts['paying' if y<=n else 'after'].append((v,flow[y]))
        result[mode]={k:metric(v) for k,v in parts.items()}
    return result

def cases(pid):
    j=read(R/f'review-mapping/{pid}.json')
    source={20:202,214:839,264:1406,411:1357}[pid]
    assert sha256((R/f'originals/{source}.pdf').read_bytes()).hexdigest()==j['direct_addition_profiles'][0]['required_sources'][str(source)]
    out=[]
    for t,p in zip(j['tables'],j['published'],strict=True):
        assert t['table_key']==p['table_key']
        def col(key):
            rows={r['policy_year']:r['cells'][key] for r in p['rows']}
            assert all(c['status'] in ('original','valid_zero') for c in rows.values())
            return {y:float(c['value']) for y,c in rows.items()}
        f,c,g,z=map(col,FIELDS[pid])
        assert not any(z.values())
        cond=t['conditions']
        cash=cond['dividend_method']=='accumulate'
        if not cash:
            assert all(abs(c[y]-c.get(y-1,0)-f[y])<=1 for y in f if y==1 or y-1 in f)
        pages=sorted({r['cells'][FIELDS[pid][0]]['location']['page'] for r in p['rows']})
        entry=dict(id=pid,source=source,pages=pages,conditions=cond,years=list(f),
                   unit='元',measure='当年现金红利' if cash else ('当年度增额红利保额' if pid==20 else '当年交清增额保额'),
                   first_last=[f[1],f[max(f)]],loo=same(f,cond['payment_years'] or 1))
        if cash:
            # 从连续年度推算隐含增长。只作描述，不参与留出。
            ratios=[(c[y]-f[y])/c[y-1]-1 for y in range(2,11)]
            entry['implied_balance_rate_pct_range']=[round(100*v,4) for v in (min(ratios),max(ratios))]
        if pid in (214,411) and not cash:
            key=['45','女','3年交'] if pid==214 else ['男','40','6年']
            doc=835 if pid==214 else 1353
            unit=1000 if pid==214 else 10000
            rates={int(row[3]):(page,float(row[4])) for net,page,row in native(pid,doc) if net and row[:3]==key}
            entry['inferred_cash']=dict(source=doc,basis=unit,pages=sorted({rates[y][0] for y in f}),
                n=len(f),first_last=[round(f[y]*rates[y][1]/unit,4) for y in [1,max(f)]])
        out.append((entry,f,c,g,col('c11') if pid==264 else None))
    return out

def features():
    labels={'一次交清':1,'3年交':3,'5年交':5,'10年交':10}
    base={}; cv={n:{} for n in labels.values()}; net={n:{} for n in labels.values()}; add={n:{} for n in labels.values()}
    for document,kind in [(1405,'rate_table'),(1407,'cash_value_table')]:
        for extra,page,row in native(264,document,kind):
            if len(row)<4 or row[0]!='女' or row[1] not in labels or row[2]!='40':continue
            n=labels[row[1]]
            if document==1405 and not extra:
                base[n]=float(row[3])*100
            else:
                dest=net if document==1405 else (add if extra else cv)
                dest[n][int(row[3])]=float(row[4])/(1000 if extra else .01)
    for n in cv:
        assert all(set(series[n])==set(range(1,66)) for series in [cv,net,add])
    return base,cv,net,add

def expand(f,c):
    # 只在来源案内部扣除右端当年值，按等比权重分摊中间年度
    out=dict(f)
    for l,h in zip(f,list(f)[1:]):
        if h==l+1:continue
        weights={y:interp(f[l],f[h],(y-l)/(h-l)) for y in range(l+1,h)}
        for y,w in weights.items():out[y]=(c[h]-c[l]-f[h])*w/sum(weights.values())
    return dict(sorted(out.items()))

def ratio(method,n,y):
    if method=='paid':return min(n,y)*100000
    if method=='base':return B[n]
    if method=='progress':return B[n]*min(y,n)/n
    start=V[n].get(y-1,0)
    if method=='opening':return start if y>1 else 100000
    if method=='end':return V[n][y]
    if method=='average':return (start+V[n][y])/2
    if method=='premium_open':return start+100000*(y<=n)
    raise ValueError(method)

METHODS=['paid','base','progress','opening','end','average','premium_open','progress_stock']
def predict(src,a,b,method,anchor=None,first=None):
    stop=max(a,b)
    out={}
    for y,v in src.items():
        k=min(y,stop)
        if method=='progress_stock':
            # 截止双方缴清之年当年，按各自已形成保额和以前年度新增额建模。
            if y<=stop:
                factor=(ratio('progress',b,y)+sum(out.values()))/(ratio('progress',a,y)+sum(src[i] for i in range(1,y)))
            if y==stop+1:
                factor=(B[b]+sum(out.values()))/(B[a]+sum(src[i] for i in range(1,y)))
        else:
            factor=ratio(method,b,k)/ratio(method,a,k)
        if anchor and y>=stop:factor=anchor/src[stop]
        out[y]=first if first is not None and y==1 else v*factor
    return out

def score(pred,target,n,years):
    e,f,c,g,add=target
    roll=dict(enumerate(accumulate(pred.values()),1))
    return {k:metric([(estimate[y],actual[y]) for y in years]) for k,estimate,actual in [
        ('annual',pred,f),('cumulative',roll,c),('add_cv',{y:roll[y]*A[n][y] for y in years},add)]}

def cross(a,b):
    source=published[a]; target=published[b]
    full=expand(source[1],source[2])
    years=list(target[1])
    groups={'both_paying':[1],'mixed':[2,3,4,5],'both_paid':years[5:]}
    assert years==list(source[1]) and years[:5]==[1,2,3,4,5]
    tests={}
    for m in METHODS:
        pred=predict(full,a,b,m)
        tests[m]=dict(full=score(pred,target,b,years),
                      segments={s:metric([(pred[y],target[1][y]) for y in ys]) for s,ys in groups.items()},
                      freeze_ratio=round(pred[6]/full[6],7))
    for m in ['paid','progress']:
        pred=predict(full,a,b,m,target[1][5])
        tests[m+'_target_y5']={'after_only':score(pred,target,b,years[5:]),
                               'freeze_ratio':round(pred[5]/full[5],7)}
    pred=predict(full,a,b,'progress_stock',first=target[1][1])
    tests['stock_target_y1']=dict(after_only=score(pred,target,b,years[1:]),
        segments={s:metric([(pred[y],target[1][y]) for y in ys]) for s,ys in groups.items() if s!='both_paying'})
    # 仅用目标1、5年年度额校准，不读取目标累计。中间年度线性插值。
    pred=predict(full,a,b,'progress',target[1][5],first=target[1][1])
    for y in (2,3,4):pred[y]=pred[1]+(pred[5]-pred[1])*(y-1)/4
    tests['linear_target_y1_y5']=dict(after_only=score(pred,target,b,years[5:]),
        interior=score(pred,target,b,years[1:4]))
    return dict(train=a,test=b,groups=groups,models=tests)

def simulate(n):
    src=expand(*published[5][1:3]); years=[1,3,5,6,10,11,65]
    return dict(years=years,base=B[n],guaranteed_cv=[V[n][y] for y in years],
                annual={m:[round(v,2) for y,v in predict(src,5,n,m).items() if y in years] for m in METHODS})

def cash_holdout(f,c):
    # 仅用1—5年余额与现金预估固定增长，6年后另留出8个年度点。
    a=sum(c[y-1]*(c[y]-f[y]-c[y-1]) for y in range(2,6))/sum(c[y-1]**2 for y in range(2,6))
    test=[6,8,10,20,30,40,50]
    known=[y for y in f if y not in test]
    flows={y:f[y] for y in known}
    for l,h in zip(known,known[1:]):
        for y in range(l+1,h):flows[y]=interp(f[l],f[h],(y-l)/(h-l))
    out=dict(train_balance=[1,2,3,4,5],train_annual=known,test=test,
             annual=metric([(flows[y],f[y]) for y in test]),estimated_rate_pct=round(a*100,6))
    for label,rate in [('simple_sum',0),('roll',a)]:
        value=c[5]; pairs=[]
        for y in range(6,56):
            value=value*(1+rate)+flows[y]
            if y in test:pairs.append((value,c[y]))
        out[label]=metric(pairs)
    return out

NOTES={
    20:'仅5年交整张年表。无同版异期真实年度增额，无独立净费率证据。限表内验证。',
    214:'两案方式、年龄和性别不同。分别补年，现金余额隐含增长需核实。需同群体同领取方式异期案例。',
    264:'仅趸交与5年交可双向留案。优先另取首年与缴清年年度额。3、10年交需同版独立年度增额。',
    411:'仅6年期趸交。可检验内点，满期终止。需同保障期限其他缴费案例。'}

if __name__=='__main__':
    B,V,N,A=features()
    all_cases={pid:cases(pid) for pid in FIELDS}
    published={1:all_cases[264][0],5:all_cases[264][1]}
    for n,(e,f,c,g,h) in published.items():
        assert all(V[n][y]==g[y] for y in g)
        e['conditions']['basic_amount_native']=B[n]
        e['inferred_cash']=dict(source=1405,basis=1000,n=len(f),first_last=[round(f[y]*N[n][y],3) for y in [1,max(f)]])
        e['cv_reproduction']=metric([(c[y]*A[n][y],h[y]) for y in h])
    result=dict(cases=[v[0] for vs in all_cases.values() for v in vs],cross=[cross(5,1),cross(1,5)],
        simulation={n:simulate(n) for n in (3,10)},base=B,
        same_net_rate=all(N[n]==N[1] for n in N),same_addition_cv=all(A[n]==A[1] for n in A))
    result.update(
        metrics='n为披露点数，MAE及max_abs为元，WAPE_pct为绝对误差和除绝对原值和乘100，缺样本为null。',
        same_case_split='各案逐次遮住一个非首尾披露年度。prev用前值，geo为左右年度等比，progress_geo先按已交次数归一。全程不读累计、合计。',
        cross_split='以train整案为来源，test整案为留出。1表示趸交。target_y1、target_y5分支仅额外使用标示年份的目标年度额，校准点不计分。',
        methods='paid累计已交；base基本保额；progress基本保额乘已交比例；opening年初现价，首年用保费；end年末现价；average期初末均值；premium_open年初现价加当期保费；progress_stock在progress上加各自以前年度增额，双方缴清后固定形成保额比。详见README。',
        limitations=NOTES,
        cash214=cash_holdout(*all_cases[214][1][1:3]))
    assert [len(x['years']) for x in result['cases']]==[65,20,19,16,16,6]
    assert all(x[0]['cv_reproduction']['max_abs']<=0.51 for x in published.values())
    assert all(x['models']['progress_stock']['segments']['both_paid']['n']==11 for x in result['cross'])
    (HERE/'results.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print('cash214',result['cash214'])
    for d in result['cases']:
        print(d['id'],d['pages'],d['measure'],[x['all']['WAPE_pct'] for x in d['loo'].values()],d.get('inferred_cash'),d.get('cv_reproduction'))
    for test in result['cross']:
        print('source',test['train'])
        for m,v in test['models'].items():
            print(m, [v['full'][k]['WAPE_pct'] for k in ['annual','cumulative','add_cv']] if 'full' in v else v['after_only']['annual'], [x['WAPE_pct'] for x in v.get('segments',{}).values()])
