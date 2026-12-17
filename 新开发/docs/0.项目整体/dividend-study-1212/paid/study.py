"""只读现行原格和受限费率切片。指标中 WAPE 为百分数。"""
import json,statistics,math
from pathlib import Path
O=Path(__file__).resolve().parent
D=O.parents[3]/'.runtime/illustration-review/review-mapping'
R=json.loads((O/'rates.json').read_text('utf8'))
def score(pairs):
    v=list(pairs)
    if not v:return [0,None,None,None]
    errs=[abs(a-b) for a,b in v]
    total=sum(abs(a) for a,b in v)
    return [len(v),round(sum(errs)/len(v),4),round(sum(errs)*100/total,5) if total else None,round(max(errs),4)]
def interp(y,l,r,x,z):
    w=(y-l)/(r-l)
    return x*(z/x)**w if min(x,z)>0 else (1-w)*x+w*z
def extract(i,j,t,p,h):
    c=t['conditions'];pay=c['payment_years'];limit=max(1,pay)
    annual=h['reference_case']['annual_cash_column'] or h['reference_case']['annual_addition_column']
    B=float(c['basic_amount'])
    ys=[r['policy_year'] for r in p['rows']]
    def get(k):
        cells=[r['cells'][k] for r in p['rows']]
        assert all(a['status'] in ['original','valid_zero'] for a in cells)
        return {y:float(a['raw'].replace(',','')) for y,a in zip(ys,cells)}
    A=get(annual)
    P=get('c03' if i==17 else 'cumulative_premium')
    V=get({17:'c06',265:'published_cash_g'}.get(i,'basic_cash'))
    prev={y:V.get(y-1,0) for y in ys if y==1 or y-1 in V}
    bases={'已交':P,'基本保额':{y:B for y in ys},'年初':prev,'年末':V,
        '平均':{y:(v+V[y])/2 for y,v in prev.items()},'进度':{y:B*min(y/limit,1) for y in ys}}
    zero=get('c07' if i==17 else annual[:-1]+'g')
    assert not any(zero.values())
    row=dict(案=t['case_id'],条件=c,年度=ys,年度列=annual,保证年度全零=len(zero),页码=sorted({r['cells'][annual]['location']['page'] for r in p['rows']}))
    paid=c['dividend_method']=='paid_up'
    F=A.copy();Q={};W={};Cum={};CV={}
    if paid:
        Cum=get('c10' if i==17 else 'cumulative_addition_d')
        if i!=265:CV=get('c12' if i==17 else 'addition_cash_d')
        else:
            T=get('published_cash_d')
            CV={y:T[y]-V[y] for y in ys if y<18}
        key=f'{i}.{j}.{pay}'
        years,q,w=R[key];assert ys==years
        for idx,role,values,dest in [(1,'purchase',q,Q),(2,'cash_value',w,W)]:
            measure=h[role]['measure']
            assert measure['denominator']=='paid_up_addition' and measure['unit']=='CNY'
            dest.update({y:x/float(measure['basis']) for y,x in zip(ys,values) if x is not None})
            row[role]=[h[role]['source']['document_id'],measure['basis'],len(dest)]
        assert len(Q)==len(ys) and len(W)==len(ys)
        F={y:A[y]*Q[y] for y in ys}
        row['年一净费率及现价单价']=[Q[1],W[1]]
        row['不同价年度']=[y for y in ys if Q[y]!=W[y]]
        row['增额现价核对_累计乘现价']=score((CV[y],Cum[y]*W[y]) for y in CV)
        row['增额现价误用新增乘现价']=score((CV[y],A[y]*W[y]) for y in CV)
        row['累计差核对']=score((Cum[y],Cum.get(y-1,0)+A[y]) for y in ys if y==1 or y-1 in Cum)
    stop=17 if i==265 else max(ys)+1
    inner=[y for l,y,r in zip(ys,ys[1:],ys[2:]) if r<stop or (i==265 and l>=18 and r<max(ys))]
    if i==412: inner=[y for y in inner if y<5]
    def loo(keys):
        pred={}
        for y in keys:
            k=ys.index(y);l,r=ys[k-1],ys[k+1]
            def est(a):return interp(y,l,r,a[l],a[r])
            out={'左点':A[l],'流量等比':est(A),'已交左点':A[l]*P[y]/P[l]}
            for name,X in bases.items():
                if all(X.get(b,0)>0 for b in [l,y,r]):
                    out[name]=interp(y,l,r,A[l]/X[l],A[r]/X[r])*X[y]
            if paid:out['现金等比再购']=est(F)/Q[y]
            pred[y]=out
        return {m:score((A[y],z[m]) for y,z in pred.items() if m in z) for m in sorted(set().union(*(z.keys() for z in pred.values())))}
    row['逐点留出']={n:{'测试年':g,'误差':loo(g)} for n,g in [('缴费',[y for y in inner if y<=limit]),('缴清',[y for y in inner if limit<y<stop]),('领取',[y for y in inner if y>=18 and i==265])] if g}
    if paid:
        seq=list(range(1,6 if i==412 else 11))
        test=[y for y in seq[1:-1] if y%2==0]
        sim={y:interp(y,y-1,y+1,A[y-1],A[y+1]) if y in test else A[y] for y in seq}
        roll={y:sum(sim[k] for k in range(1,y+1)) for y in test}
        row['同时遮偶数年']={'测试年':test,'累计':score((Cum[y],roll[y]) for y in test),'增额现价':score((CV[y],roll[y]*W[y]) for y in test)}
        adjusted={y:P[y]*interp(y,y-1,y+1,A[y-1]/P[y-1],A[y+1]/P[y+1]) if y in test else A[y] for y in seq}
        alt={y:sum(adjusted[k] for k in range(1,y+1)) for y in test}
        row['同时遮偶数年']['按已交归一累计']=score((Cum[y],alt[y]) for y in test)
        row['同时遮偶数年']['按已交归一现价']=score((CV[y],alt[y]*W[y]) for y in test)
    return row,dict(Y=ys,A=A,P=P,V=V,B=bases,Q=Q,W=W,F=F,C=Cum,CV=CV,pay=limit)

def cross(i,S,T):
    # 目标年度和累计仅在 score、明确列出的校准点使用。
    lo=min(S['pay'],T['pay']);hi=max(S['pay'],T['pay'])
    years=sorted(set(S['Y'])&set(T['Y']))
    if i==265:years=[y for y in years if y<25]
    groups={'均缴': [y for y in years if y<=lo],
            '一方缴清':[y for y in years if lo<y<=hi],
            '均清':[y for y in years if hi<y and (i!=265 or y<18)]}
    if i==265:groups['均清领取']=[y for y in years if y>=18]
    A=T['A']
    def ratio(m,y):
        a,b=S['B'][m],T['B'][m]
        if not a.get(y) or not b.get(y):return None
        return b[y]/a[y]
    def to_target(cash,y): return cash/T['Q'].get(y,1)
    def direct(m,y):
        d=ratio(m,y)
        if not d:return None
        return to_target(S['F'][y]*d,y)
    def curve(m,y):
        k=min(hi,y)
        d=ratio(m,k)
        if not d:return None
        return to_target(S['F'][y]*d,y)
    def annual(m,y):
        if m=='原流量已交':
            if i==265:return S['A'][y]*ratio('已交',y)
            return direct('已交',y)
        if m=='原流量锚':
            return T['A'][hi]*S['A'][y]/S['A'][hi]
        if m.startswith('锚'):
            k=int(m[1:])
            return to_target(T['F'][k]*S['F'][y]/S['F'][k],y)
        return curve(m,y)
    models=['原流量已交'] if i==265 else []
    models+=list(S['B'])+['锚1',f'锚{hi}']
    if i==265:models+=['原流量锚']
    def train(m):
        if m=='原流量锚':return hi
        if m.startswith('锚'):return int(m[1:])
        return 0
    ans={}
    for group,yy in groups.items():
        out={}
        for m in models:
            vals=[(A[y],annual(m,y)) for y in yy if y>train(m) and annual(m,y)!=None]
            if vals:out[m]=score(vals)
        ans[group]={'测试年':yy,'年度误差':out}
    if i==265:
        roll={}
        for m in models:
            vals={y:A[y] if y==train(m) else annual(m,y) if y>train(m) else direct('已交',y) for y in range(1,11)}
            if None in vals.values():continue
            running={y:sum(vals[k] for k in range(1,y+1)) for y in range(4,11)}
            roll[m]={'累计':score((T['C'][y],v) for y,v in running.items()),
                     '增额现价':score((T['CV'][y],v*T['W'][y]) for y,v in running.items())}
        ans['第4到10年滚动']=roll
    return ans

def process(i):
    m=json.loads((D/f'{i}.json').read_text('utf-8-sig'))
    cases=[];inputs=[]
    for j,(t,p,h) in enumerate(zip(m['tables'],m['published'],m['fixed_cash_profiles']),1):
        assert p['case_id']==t['case_id']==h['reference_case']['case_id']
        row,d=extract(i,j,t,p,h)
        def read(k):return {r['policy_year']:float(r['cells'][k]['raw'].replace(',','')) for r in p['rows']}
        if i==23 and j==1:
            notes=json.loads((D.parent/'data/23.json').read_text('utf-8-sig'))['scenarios'][0]['tables'][0]['footnote_text']
            assert any(n['page']==7 and '1.75%' in n['text'] for n in notes)
            observed=read('accumulated_cash_d')
            tests={}
            for name,interest,advance in [('年末',.0175,False),('年初',.0175,True),('零息',0,False)]:
                bal=0;pred={}
                for y in range(1,11):
                    bal=bal*(1+interest)+d['A'][y]*(1+interest if advance else 1)
                    pred[y]=bal
                tests[name]=score((observed[y],v) for y,v in pred.items())
            row['累息核对1至10']=tests
            # 第2、4、6、8年同时遮蔽，余额按各自历史滚算
            for tag,X in [('等比',{y:1 for y in d['Y']}),('归一已交',d['P'])]:
                bal=0;check=[]
                for y in range(1,11):
                    a=d['A']
                    hide=y in (2,4,6,8)
                    flow=X[y]*interp(y,y-1,y+1,a[y-1]/X[y-1],a[y+1]/X[y+1]) if hide else a[y]
                    bal=bal*1.0175+flow
                    if hide:check.append((observed[y],bal))
                row['同时遮偶数年累息'+tag]=score(check)
        if i==265:
            total=read('published_cash_d');base=read('published_cash_g')
            sg=read('survival_g');sd=read('survival_d')
            yr=[y for y in d['Y'] if y>=18]
            row['领取期现价扣当年给付']=score((total[y]-base[y]-sd[y]+sg[y],d['C'][y]*d['W'][y]) for y in yr)
            row['领取期未扣给付']=score((total[y]-base[y],d['C'][y]*d['W'][y]) for y in yr)
        if i==363:
            ys,q,v=R['363.1.3']
            sim=sum(d['A'][y]*10000/r for y,r in zip(ys[:10],q[:10]))
            row['同额现金三年交模拟_年10累计和现价无真值']=[round(sim,3),round(sim*v[9]/10000,3)]
        cases.append(row);inputs.append(d)
    rec={17:'仅同案插值。3、5、10年交的增额现价折减长度不同，另需35岁女性同额3或10年交的交清案例。',
        23:'3年累息只核假设入账，6年交清独立。另需相同年龄、方式、性别与保费的第二年期。',
        265:'方案、给付和期限共同变化，补同方案同终龄另一期交全表，特别是第11至17年和领取期。',
        363:'仅5年交现金。交清是费率模拟，补同龄男性3年交现金及配套交清披露。',
        412:'只见6年保障趸交，补同版另一条件独立表，未证支持其他缴费期。'}[i]
    prices={}
    for key,(ys,q,v) in R.items():
        if not key.startswith(f'{i}.'):continue
        prices[key]=dict(首年净费率及现价=[q[0],v[0]],不同价年度=[y for y,a,b in zip(ys,q,v) if a!=b],末点=[ys[-1],q[-1],v[-1]])
    ans=dict(id=i,产品=m['tables'][0]['title'].split(' 出版案例')[0],版次=[m['options']['release'],m['options']['registration']],说明书=m['fixed_cash_profiles'][0]['reference_case']['source']['document_id'],案例=cases,价格切片=prices,建议=rec)
    if i in (23,265):ans['混杂压力测试']={f'案{j+1}到案{2-j}':cross(i,inputs[j],inputs[1-j]) for j in range(2)}
    if i==265:
        # 扰动目标非锚定年度，所有只读源案与单锚定预测的误差不应改变其他年份。
        from copy import deepcopy
        altered=deepcopy(inputs[1])
        altered['A'][9]+=5000
        altered['F'][9]+=5000*altered['Q'][9]
        altered['C'][9]+=20000
        alter=cross(i,inputs[0],altered)
        evidence=ans['混杂压力测试']['案1到案2']
        assert alter['均清领取']==evidence['均清领取']
        assert alter['均清']!=evidence['均清']
        assert evidence['均清']['年度误差']['锚3'][2]<0.1
        assert evidence['均清领取']['年度误差']['锚3'][2]>20
    return ans
report={'指标':['n','MAE元','WAPE百分数','最大绝对偏差元'],'训练':'逐点留出只取两侧相邻披露年度流量。跨案只取来源年度流量及目标保证列和同条件费率，带锚方法另取所指单年目标流量并排除当年及以前。','限制':'纯缴费期跨案真值0对。混杂压力测试见报告。','products':[process(i) for i in [17,23,265,363,412]]}
cases=[c for m in report['products'] for c in m['案例']]
assert len(cases)==7 and sum(len(c['年度']) for c in cases)==122
assert sum(len(c['年度']) for c in cases if 'purchase' in c)==88
assert all(float(c['purchase'][1])==float(c['cash_value'][1])==(10000 if m['id']==412 else 1000) for m in report['products'] for c in m['案例'] if 'purchase' in c)
assert report['products'][1]['案例'][0]['累息核对1至10']['年末'][3]<0.5
assert all(c['领取期现价扣当年给付'][3]<1 for c in report['products'][2]['案例'])
(O/'results.json').write_text(json.dumps(report,ensure_ascii=False,separators=(',',':'))+'\n','utf8')

