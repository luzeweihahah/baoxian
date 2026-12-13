"""只读冻结说明书映射。标准库运行，输出仅在本文件夹。"""
import json
from pathlib import Path
from collections import defaultdict

OUT = Path(__file__).resolve().parent
SRC = OUT.parents[3] / ".runtime/illustration-review"
# 年红利、累计、基础现价、当年生存给付、保证红利列。按已核对叶列读取。
SPEC = {
    16: ("c08","c10","c06","c04",["c09","c11"]),
    164: ("annual_cash_d","accumulated_cash_d","basic_cash",None,["annual_cash_g","accumulated_cash_g"]),
    215: ("annual_cash_d","accumulated_cash_d","basic_cash","survival",["annual_cash_g","accumulated_cash_g"]),
    220: ("c13","c15","c11","c07",["c12","c14"]),
    360: ("c05",None,"c09","c06",["c04"]),
    364: ("c05","c07","c11","c08",["c04","c06"]),
    415: ("c10","c11","c07","c03",["c08","c09"])
}
NOTES = {
    16:"第5年开始给付，第6至70年当年红利均为3675元。累计现金按年相加，不能加计利息。末年给付含满期，勿将固定红利延伸到更年轻案例的第71至85年。",
    164:"两案均为5年期。说明书第4页说明公司每年公布累积利率并按年复利，第5页数值取整。末年退保金与保证红利横线均保留缺项。仅可检验男女互推。",
    215:"第6年首领13240元，红利7384元，第7年回落至7351元。第3页为每年确定利率，第8页假定未发生红利领取。保证生存给付的1.75%不能当作累息率。5年交配置仍指向3年交原案。",
    220:"第6年首领18800元，红利7451元，第7年回落至7351元。第7页现价不含当年生存给付，第8页有取整说明。与#215仅作走势观察，各自单独估计。",
    360:"第20年满60岁开始领取，红利从948元降至第65年的24元。第50、60、65年现价为零而红利为正。仅披露当年现金，无法验证累计或累息。65年后合同边界待核。",
    364:"第5年起已见生存给付，60岁对应第20年，不能当作首次给付。第6年红利656元见顶后下降，第50、60、65年现价为零但红利为正。说明书第6页1.75%为累积演示假设，条款第5页为每年确定、年复利。",
    415:"第5年首领，第18年给付14928元，当年红利1209元，第20年降至997元。第5页说明是假定累积利率，未核得数值，另有年末次日口径。现金与累息配置共用同一原案，不能算两次。"
}
def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def score(pairs):
    if not pairs: return None
    errors=[abs(v-y) for v,y in pairs]
    denom=sum(abs(y) for v,y in pairs)
    return [len(errors),round(sum(errors)/len(errors),4),round(sum(errors)*100/denom,5) if denom else None,round(max(errors),4)]

def summary(group):
    return {key:score(pairs) for key,pairs in group.items() if pairs}

def cash_cases(pid):
    f=read(SRC/f"review-mapping/{pid}.json")
    d=read(SRC/f"data/{pid}.json")
    doc=next(i for i in d["documents"] if i["type"]=="prospectus")
    assert doc["sha"]==d["scenarios"][0]["sources"]["brochure"]["source_sha256"]
    if pid==364:
        assert "1.75%" in d["scenarios"][0]["evidence"]["accumulation-rate"]["quote"]
    a,b,c,h,g=SPEC[pid]
    data=[]
    for t,r in zip(f["tables"],f["published"],strict=True):
        assert (t["table_key"], t["case_id"])==(r["table_key"], r["case_id"])
        cols={k["column_key"]:k for k in t["columns"]}
        for key in [a,b]:
            if not key: continue
            name="".join(cols[key]["headers"]).replace("\n","")
            assert "红利" in name and "保证" not in name and "总" not in name and cols[key]["unit"]=="CNY"
            assert ("累" in name)==(key==b)
        cond=t["conditions"]
        pay=cond["payment_years"] or 1
        annual,bal,cv,give={},{},{},{}
        pages=set()
        for row in r["rows"]:
            y=row["policy_year"]
            cells=row["cells"]
            assert all(cells[k]["status"]==("source_missing" if pid==164 else "valid_zero") for k in g)
            for key,target in [(a,annual),(b,bal),(c,cv),(h,give)]:
                if not key: continue
                cell=cells[key]
                if cell["status"]=="source_missing":
                    assert pid==164 and key==c and y==5
                    continue
                assert cell["status"] in ("original","valid_zero")
                assert y not in target
                target[y]=float(cell["amount"])
            pages.add(cells[a]["location"]["page"])
        start=min((y for y,v in give.items() if v>0),default=None)
        data.append(dict(case=t["case_id"],table=t["table_key"],conditions=cond,pages=sorted(pages),pay=pay,start=start,A=annual,B=bal,V=cv))
    return dict(id=pid,name=d["name"],doc=doc["id"],sha256=doc["sha"],columns=SPEC[pid],methods=sorted(set(q["method"] for q in f["fixed_cash_profiles"])),note=NOTES[pid],cases=[]),data

def geo(x,z,t):
    return x*(z/x)**t if x>0 and z>0 else x+(z-x)*t

def interpolate(d,y,linear=False):
    if y in d:return d[y]
    lo=max(t for t in d if t<y)
    hi=min(t for t in d if t>y)
    w=(y-lo)/(hi-lo)
    return d[lo]+(d[hi]-d[lo])*w if linear else geo(d[lo],d[hi],w)

def phase(case,y):
    return ("交费" if y<=case["pay"] else "缴清")+("无年金" if not case["start"] else "首领前" if y<case["start"] else "首领起")

def test_annual(case):
    a,v,n=case["A"],case["V"],case["pay"]
    years=sorted(a)
    stats=defaultdict(list)
    matched=defaultdict(list)
    seg=defaultdict(lambda:defaultdict(list))
    for i,y in enumerate(years[1:-1],1):
        left=years[i-1]
        train={t:x for t,x in a.items() if t!=y}
        l=train[left]
        pred={"premium":l*min(n,y)/min(n,left),"flat":l,
              "geo":interpolate(train,y),"linear":interpolate(train,y,True)}
        unit_train={t:d/min(t,n) for t,d in train.items()}
        pred["progress_linear"]=interpolate(unit_train,y,True)*min(n,y)
        if left in v and v[left]>0 and y in v:
            pred["close"]=l*v[y]/v[left]
        if left-1 in v and v[left-1]>0 and y-1 in v:
            pred["opening_proxy"]=l*v[y-1]/v[left-1]
            if left in v and y in v:
                pred["mean"]=l*(v[y-1]+v[y])/(v[left-1]+v[left])
        # 同一基本保额比为1，缴费进度比等于累计保费比。
        for key,value in pred.items():
            stats[key].append((value,a[y]))
            if key in ("close","opening_proxy","mean"):
                matched[key].append((pred["premium"],a[y]))
            seg[phase(case,y)][key].append((value,a[y]))
    return dict(all=summary(stats),matched_premium=summary(matched),segments={k:summary(z) for k,z in seg.items()})

def infer_rate(a,b,end=3):
    den=sum(b[j-1]**2 for j in range(2,end+1))
    return sum(b[j-1]*(b[j]-b[j-1]-a[j]) for j in range(2,end+1))/den

def roll(a,rate):
    total=0
    out={}
    for y in range(1,max(a)+1):
        total=total*(1+rate)+interpolate(a,y)
        out[y]=total
    return out

def test_balance(pid,case):
    a,b=case["A"],case["B"]
    if not b: return None
    r=0 if pid==16 else .0175 if pid==364 else infer_rate(a,b)
    hidden=sorted(a)[3:-1:2]
    train={y:v for y,v in a.items() if y not in hidden}
    report=dict(rate_pct=round(100*r,6),rate_type="累计现金" if pid==16 else "说明书假设" if pid==364 else "前三年推估",held=hidden)
    for key,series,hold in [("strict",train,hidden),("conditional",a,[t for t in a if t>3])]:
        pred=roll(series,r)
        zero=roll(series,0)
        segments=defaultdict(list)
        for y in hold:
            segments[("连续" if y<=10 or pid==16 else "稀疏")].append(y)
        report[key]={}
        for seg,ys in [("全部",hold),*segments.items()]:
            report[key][seg]={method:score([(values[y],b[y]) for y in ys]) for method,values in [("roll",pred),("zero",zero)]}
    report["late"]=check_late(a,b,pid)
    return report
def check_late(a,b,pid):
    """相同的第11年后披露集合，仅用前k年余额推估。"""
    late=[y for y in a if y>10]
    if not late or pid==16:return {}
    report={}
    for k in (3,5,10):
        rate=infer_rate(a,b,k)
        pred=roll(a,rate)
        # 若每个整数有±0.5元取整误差，各年单步约束的交集是必要条件。
        lo=max((b[t]-a[t]-1)/(b[t-1]+.5)-1 for t in range(2,k+1))
        hi=min((b[t]-a[t]+1)/(b[t-1]-.5)-1 for t in range(2,k+1))
        report[str(k)]=dict(rate_pct=round(rate*100,6),rounded_bounds_pct=[round(lo*100,6),round(hi*100,6)],error=score([(pred[t],b[t]) for t in late]))
    if pid==364:
        pred=roll(a,.0175)
        report["disclosed"]=dict(rate_pct=1.75,error=score([(pred[t],b[t]) for t in late]))
    return report

def leaking_check(pid,case):
    """目标年与后续余额被扰动后，训练分支必须给出原预测。"""
    a,b=case["A"],case["B"]
    if not b:return
    held=sorted(a)[3:-1:2]
    def path(annual,bal):
        train={y:v for y,v in annual.items() if y not in held}
        rate=0 if pid==16 else .0175 if pid==364 else infer_rate(train,bal)
        return roll(train,rate)
    assert path(a,b)==path({k:v+777*(k in held) for k,v in a.items()},{k:v+888*(k>3) for k,v in b.items()})
def stress(pid,case):
    a,b,n=case["A"],case["B"],case["pay"]
    held=sorted(a)[3:-1:2]
    train={k:v for k,v in a.items() if k not in held}
    rate=0 if pid in (16,360) else .0175 if pid==364 else infer_rate(train,b)
    unit={k:v/min(k,n) for k,v in train.items()}
    income={j:interpolate(unit,j,True)*min(n,j) for j in range(1,max(a)+1)}
    balance=roll(income,rate)
    return dict(held=held,
        geo=score([(interpolate(train,y),a[y]) for y in held]),
        progress_linear=score([(income[y],a[y]) for y in held]),
        balance_progress=score([(balance[y],b[y]) for y in held]) if b else None)

def simulate_215(source):
    """只演示缴费分段的数学后果，不使用任何目标试算结果。"""
    cond=read(SRC/"data/215.json")["scenarios"][1]["conditions"]
    target={k:cond[k] for k in ("age","sex","payment_years","annual_premium")}
    a=source["A"]
    assert target["payment_years"]==5 and source["pay"]==3 and target["annual_premium"]=="100000"
    assert target["age"]==40 and target["sex"]=="female"
    rate=infer_rate(a,source["B"],10)
    ratio=lambda y:float(target["annual_premium"])*min(5,y)/(float(source["conditions"]["annual_premium"])*min(3,y))
    base={t:a[t]*ratio(t) for t in range(1,11)}
    early={t:a[t]*ratio(min(t,3)) for t in range(1,11)}
    bal=roll(base,rate)
    eb=roll(early,rate)
    return dict(status="模拟，零独立真值",target=target,rate_pct=round(rate*100,6),
        columns=["年","累计保费比","逐年红利","过早固定比率红利","逐年滚动余额","过早固定比率余额"],
        rows=[[t,round(ratio(t),5),round(base[t],2),round(early[t],2),round(bal[t],2),round(eb[t],2)] for t in [1,3,4,5,6,10]])

def gender_pair(cases):
    # 两方向独立执行。目标累计只用于评分。
    out={}
    for j,source in enumerate(cases):
        target=cases[1-j]
        x,y=source["A"],target["A"]
        rate=infer_rate(x,source["B"],5)
        results={}
        for m in [0,1,2]:
            scale=y[m]/x[m] if m else 1
            prediction={k:(y[k] if k<=m else scale*x[k]) for k in x}
            balance=roll(prediction,rate)
            test=[k for k in y if k>m]
            results[f"Y{m}"]=dict(
                train_target_years=list(range(1,m+1)),held=test,
                annual=score([(prediction[k],y[k]) for k in test]),
                baseline=score([(x[k],y[k]) for k in test]),
                balance=score([(balance[k],target["B"][k]) for k in test]),
                balance_baseline=score([(roll(x,rate)[k],target["B"][k]) for k in test]),
                paid=score([(prediction[k],y[k]) for k in test if k>1]),
                paying=score([(prediction[k],y[k]) for k in test if k==1]))
        rates={}
        for mode in ["close","opening_proxy","mean"]:
            def val(v,t):
                if mode=="close":return v.get(t)
                if mode=="opening_proxy":return v.get(t-1)
                if t in v and t-1 in v:return (v[t]+v[t-1])/2
            pairs=[(k,val(source["V"],k),val(target["V"],k)) for k in x]
            valid=[(k,s,d) for k,s,d in pairs if s and d]
            rates[mode]=dict(held=[k for k,s,d in valid],
                cv=score([(x[k]*d/s,y[k]) for k,s,d in valid]),
                baseline=score([(x[k],y[k]) for k,s,d in valid]))
        out[source["case"]+"→"+target["case"]]=dict(source_rate_pct=round(rate*100,6),tests=results,cv=rates)
    return out

def analyse():
    result={"metric":["样本数","MAE元","WAPE%","最大绝对偏差元"],"currency":"CNY",
            "split":"annual 每次留一个内点，balance.strict 同时隐藏第4个起隔点至末点之前的年红利及全部第4年起余额，conditional 给定披露年度流量。#164 另做男女互推，Y0无目标红利，Y1或Y2以目标前1或2年作锚。",
            "method":"premium 上一披露年×累计保费比，flat 延续，geo 双侧等比，linear 双侧线性，close 期末现价比，opening_proxy 上年末现价比，mean 期初末均值比，progress_linear 按已缴期数归一化再线性插值。roll 先计息后加当年红利，zero 仅加总。",
            "limits":"所有跨缴费期三阶段真值均缺失。单案留点限于同案内插，不支持变更条件。#360缺累计。其余说明见note和报告。",
            "products":[]}
    for pid in SPEC:
        info,cases=cash_cases(pid)
        for case in cases:
            data={k:v for k,v in case.items() if k not in ("A","V","B")}
            leaking_check(pid,case)
            data.update(years=sorted(case["A"]),stress=stress(pid,case),annual=test_annual(case),balance=test_balance(pid,case))
            info["cases"].append(data)
        if pid==215: info["simulation"]=simulate_215(cases[0])
        if pid==164: info["gender"]=gender_pair(cases)
        result["products"].append(info)
    return result

def fmt(m):
    if not m:return "—"
    return f"{m[0]}/{m[1]:.2f}/{m[2]:.3f}/{m[3]:.2f}"

def report(result):
    products=result["products"]
    cases=[(p["id"],c) for p in products for c in p["cases"]]
    def title(pid,c):
        return str(pid)+("男" if c["conditions"]["sex"]=="male" else "女") if pid==164 else str(pid)
    lines=["""# 现金红利与累积生息｜7款公开原案

**结论**　8 个原案共 165 个年红利格、149 个累计格。仅 #164 有同版双案，两案同为趸交。跨缴费期真值为 0 组，双方在交、一方已缴清、双方已缴清三段均不能报跨期误差。#164 的男女互推只检验同缴费方式。原案补年可试用按已缴期数归一化后的线性插值，领取转折附近应优先补采原格。

以人民币元计，每格依次为 **样本数 / MAE / WAPE百分数 / 最大绝对偏差**，WAPE 为绝对偏差总和除以真值绝对值总和。按原格整数评分，计算中不提前取整。不同案例金额量级不同，不合并比较金额均值。无目标红利锚点的独立实验只有下一节。全表为红利利益演示，未取历史实现率或保证利率。

## 同版同缴费方式整案留出，#164

各方向只用另一性别的 5 年年度曲线和余额。无锚按累计保费比复用，比例恰为 1。锚到第 m 年时，目标前 m 年用自身历史，以第 m 年目标与来源年红利之比缩放剩余曲线，即逐年照搬来源变动率。余额从零逐年滚动，利率仅用来源 5 年估计。基线在同一测试集比对，不用目标余额校准。

|训练→留出|目标年红利锚|评分年|年红利|无锚基线|余额|无锚余额基线|
|---|---|---|---|---|---|---|"""]
    gender=products[1]["gender"]
    for j,item in enumerate(gender.values()):
        for m,row in enumerate(item["tests"].values()):
            held=row["held"]
            lines.append("|"+"|".join(["男→女" if j==0 else "女→男",("无","第1年","前2年")[m],str(held[0])+"–5"]+[fmt(row[k]) for k in ["annual","baseline","balance","balance_baseline"]])+"|")
    lines.append("""
首年两案均为 1186 元，首年锚不能消除第 2–5 年每年 1 元的差异。第 2 年锚后每向仅余 3 个点，改善幅度小于原表 1 元显示精度。按年末现价比互推，第 1–4 年双向 WAPE 均约 0.070%，同样本保费基线约 0.062%。前一年末现价比在第 2–5 年约 0.051%，同样本基线约 0.081%。基本保额未在原案条件中核实，未用满期金代替。

## #215 三年交转五年交，仅作分段模拟

以 50 岁女、年交 20 万元的原案转至已有条件 40 岁女、年交 10 万元。只读目标条件，未取任何试算结果。第 1–3 年双方都交，第 4–5 年仅目标仍交，第 6 年起都已缴清。逐年法先按当年累计保费比换算，第 5 年末形成基准，此后直接沿用原案年度变化率。对照在第 3 年末提前固定比例。两者均用来源前 10 年推估利率逐年滚动。年龄及首领差异未校正，不能说明哪种接近目标真值。

|年|累计保费比|逐年红利|提前固定红利|逐年余额|提前固定余额|
|---|---|---|---|---|---|""")
    sim=next(p["simulation"] for p in products if p["id"]==215)
    for row in sim["rows"]:
        lines.append("|"+"|".join(map(str,row))+"|")
    lines.append("""
逐年法在双方缴清后等价于把第 5 年按保费比生成的红利乘以参考案相对第 5 年的变动倍数。这一等价关系无法独立验证第 5 年基准是否准确。若要核验，至少需要独立的第 5 年目标锚和后续未参与校准的测试年。

## 当年现金红利，同案逐个留内点

共 149 次，每次仅移除 1 个非首末披露点。仅用剩余年红利和独立保证现价，完全排除累计、合计和其他情景结果。相邻点按实际相隔年数插值，允许右侧已披露年，不能解释为未来预测。记缴费年数 n，趸交按 1 次，已缴期数 q(y)=min(y,n)。保费基线以上个披露点红利乘 q 比，等同固定年交额下的缴费进度比。基本保额同案不变，其比例等于平推。进度线性将 D/q 两侧插值后乘回 q，已缴清区间退化为直接线性。它在这 8 案整体 WAPE 均低于直接等比，属探索性同案检验。

|案|保费基线|直接等比|直接线性|进度线性|期末现价比|
|---|---|---|---|---|---|""")
    for pid,c in cases:
        a=c["annual"]["all"]
        lines.append("|"+"|".join([title(pid,c)]+[fmt(a[k]) for k in ["premium","geo","linear","progress_linear","close"]])+"|")
    lines.append("""
现价比同样从左侧披露点起算。上年末现价仅为年初代理，期初末均值用两者简单平均。仅当两年所需保证现价格齐备且基准分母为正时计分。各法的同样本保费基线见 JSON 的 matched_premium。#360、#364 零现价时仍有正红利，禁止将该比例套用全期。

|案|给付阶段|保费基线|进度线性|
|---|---|---|---|""")
    for pid,c in cases:
        for seg,s in c["annual"]["segments"].items():
            lines.append("|"+"|".join([title(pid,c),seg,fmt(s["premium"]),fmt(s["progress_linear"])])+"|")
    lines.append("""
以首笔正生存给付所在披露年为首领，含当年。交费阶段含最后一次交费所在年度。#360 第 20 年被留出时，两侧第 10 年 817 元、第 30 年 717 元给出 767 元，低于原格 948 元整整 181 元。领取转折应单独取锚，尤其是 #360 第 20 年、#415 第 18 年。

## 累计余额与现金累计

从零按 B(y)=B(y−1)×(1+r)+D(y) 递推，各自滚动，不复用来源累计。#16 为已领取现金加总，r 取 0。#364 用明示假设，其余用前三年训练区间最小二乘估计固定 r，将 B(y)−B(y−1)−D(y) 对 B(y−1) 作过原点回归。数字接近 1.75% 不能证明条款保证。#360 缺累计列。

严格留出同时隐去第 4、6、8…个披露点年红利，末点保留，且第 4 年起全部余额仅评分。缺年按可见年度流量等比补齐，仅评这些隐去年。条件检验则给定所有已披露年红利，仍仅用前三年余额训练，评第 4 年起全部披露余额，缺年仍须插值。二者测试集不同。零息对照同样从各自历史滚动。

|案|采用年率 %|严格留出|严格零息|给定年红利|给定年红利零息|
|---|---|---|---|---|---|""")
    for pid,c in cases:
        b=c["balance"]
        if not b:continue
        lines.append("|"+"|".join([title(pid,c),str(b["rate_pct"])+" "+b["rate_type"]]+[fmt(b[mode]["全部"][method]) for mode in ["strict","conditional"] for method in ["roll","zero"]])+"|")
    lines.append("""
### 同时隐藏多点的复核

改用严格留出同一组年度点，同时比较年红利和余额。下表含 #360 的年度点，流量合计 69 点，余额合计 63 点。两种方法均从头逐年补齐，包括原先未披露的各年。隐去的原格与上一节逐点试验重叠。这个检验只用于了解结果对删点方式的敏感性。

|案|年红利等比|年红利进度线性|余额等比补年|余额进度线性补年|
|---|---|---|---|---|""")
    for pid,c in cases:
        z=c["stress"]
        base=c["balance"]["strict"]["全部"]["roll"] if c["balance"] else None
        lines.append("|"+"|".join([title(pid,c),fmt(z["geo"]),fmt(z["progress_linear"]),fmt(base),fmt(z["balance_progress"])])+"|")
    lines.append("""
#16、#215、#220 在本组同时删点时，进度线性的年红利误差略高于等比。#364 余额 WAPE 从 2.421% 降至 0.300%，#415 从 1.711% 降至 0.797%。不宜把逐点优势当成所有年份或任意缺口的统一规律。

### 取整与训练长度

下表各列固定使用第 10 年后的全部披露余额评分，给定已披露年红利，以不同长度的连续前缀估率。单步范围假设流量与余额均有 ±0.5 元取整误差，取各年可行区间的交集，仅为必要条件，非统计置信区间。

|案|前3年估率下误差|前10年估率 %|前10年单步范围 %|前10年估率下误差|
|---|---|---|---|---|""")
    for pid,c in cases:
        b=c["balance"]
        if not b or not b["late"]:continue
        z=b["late"]
        top=z["10"]
        lines.append("|"+"|".join([title(pid,c),fmt(z["3"]["error"]),str(top["rate_pct"]),"–".join(str(x) for x in top["rounded_bounds_pct"]),fmt(top["error"])])+"|")
    lines.append("""
#364 在同 6 个远期点采用披露假设的误差为 6/211.40/0.752/351.41，缺年流量仍会影响余额。#220 用前 3 年估计的点值偏差会放大到两千余元。优先取同版说明书假设，缺失时只展示估计和敏感性。

## 原案依据及缺口
""")
    for p in products:
        c=p["cases"][0]
        d=c["conditions"]
        info="趸交" if d["payment_mode"]=="single" else str(c["pay"])+"年交"
        money=int(d.get("annual_premium") or d.get("single_premium"))
        sex="男女各一案" if p["id"]==164 else ("男" if d["sex"]=="male" else "女")
        lines.append(f"- **#{p['id']} {p['name']}**　说明书 {p['doc']}，表页 {','.join(map(str,c['pages']))}。{d['age']}岁{sex}，{info}{money}元，每案{len(c['years'])}点。{p['note']}")
    lines.append("""
七款均直接取年现金红利列，无交清增额反推。除 #164 横线外，保证红利列均为零。#415 现金和累息仅统计一次年度列。测试未将其他年龄、缴费期的引擎结果作为真值，也未将未经同版核实的外部精算表纳入。

每个有其他缴费期的产品至少需要同版、同年龄性别和领取条件的第二缴费期样表，核实年交额、基本保额、缴费年限、可比的保证现价。至少覆盖分歧前、其中一方缴清后及双方缴清后，并各留独立非锚测试点。加测首领前后、末期及余额时还需要对应逐年年红利和独立余额，或明确累积利率与计息时点。趸交单一产品若无其他年期，保留同条件差异检验。

## 本地复跑

在 `新开发/` 执行以下命令。只读 `.runtime/illustration-review/review-mapping/<id>.json` 的原格与 `data/<id>.json` 的说明书身份、证据，核对说明书哈希及列口径。输出本目录 README.md 和 results.json，后者含原案坐标、分段对照、训练长度和留出年份。

```powershell
& ./.venv-python/Scripts/python.exe -B ./docs/0.项目整体/dividend-study-1212/cash/study.py
```
""")
    return "\n".join(lines)

if __name__=="__main__":
    result=analyse()
    cases=[c for p in result["products"] for c in p["cases"]]
    assert len(cases)==8 and sum(len(c["years"]) for c in cases)==165
    assert sum(c["annual"]["all"]["premium"][0] for c in cases)==149
    assert sum(len(c["years"]) for c in cases if c["balance"])==149
    assert sum(len(c["stress"]["held"]) for c in cases)==69
    assert sum(len(c["stress"]["held"]) for c in cases if c["balance"])==63
    assert cases[0]["balance"]["conditional"]["全部"]["roll"][3]==0
    assert all(c["annual"]["all"]["progress_linear"][2]<c["annual"]["all"]["geo"][2] for c in cases)
    (OUT/"results.json").write_text(json.dumps(result,ensure_ascii=False,separators=(",",":"))+"\n",encoding="utf-8")
    (OUT/"README.md").write_text(report(result),encoding="utf-8")
    print("7 款，8 案，165 个年度点，149 个累计点，149 次同案年红利留出。")
