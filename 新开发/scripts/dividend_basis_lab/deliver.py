"""Create the standalone annual lookup and a compact, source-addressed reconciliation."""
from pathlib import Path
from collections import Counter
from zipfile import ZipFile, ZIP_DEFLATED
from evaluate import load,through
from inputs import DEV,LAB,read
HERE=Path(__file__).resolve().parent
import json, gzip, os

DOC=DEV/'docs/0.项目整体/不同交费期红利基准实验-20261213.md'
HTML=LAB/'16款年度红利基准对照.html'
ZIP=LAB/'16款Excel重算与误差明细.zip'
NOTE={
    'single_term':'按性别、年龄、保险期间和年度读取每千元趸交保费的年度红利。',
    'mixed_life':'按性别、年龄、交费期及保单年度读取每千元保费的红利。',
    'mixed_term':'按性别、年龄、交费期、保险期间及年度读取每千元保费的红利。',
    'single_matrix':'每万元趸交保费取对应保险期间和保单年度的红利利益演示值。',
    'base_cash':'每万元保费按交费期与年度读取基本保额对应红利。交清增额部分的再分红不在本表。',
    'year_cash':'按交费期与年度读取每万元保费中档基础红利。两个计划版本分别重算，展示一次。',
    'hundred_term':'按保险期间与年度读取每百元保费的周年红利率。',
    'hundred_life':'按交费期与年度读取每百元保费的周年红利率。',
    'reserve':'期初评估准备金与当年评估净保费相加，乘以（3.5% − 2%）× 70%，再按每千元保费折算。按起领年龄分开取值。',
    'cd':'按每千元保费读取 DIV_SYS 的 cd，代表当年现金红利。',
    'rb':'按每千元保费读取 DIV_SYS 的 rb，代表当年新增红利保额。',
    'amount_cum':'每千元保费按本年末累计红利保额减上年末累计额，首年期初为零。',
    'amount_cash':'“累计红利保额”表中的取值经计算器用于当年现金红利。按每千元保费折算，不作差分。',
}
def sums(items):
    return Counter({k:sum(i.get(k,0) for i in items) for k in ['cases','requested','match','mismatch','no_output','old_missing']})
def ratio(vals):
    amount=sum(v['scale'] for v in vals)
    return 100*sum(v['absolute']for v in vals)/amount if amount else None
def pct(x):return f'{x:.3f}%' if x is not None else '—'
def archive(jobs,report):
    with ZipFile(ZIP,'w',compression=ZIP_DEFLATED) as z:
        for src,name in [('verified.csv.gz','Excel逐格重算.csv'),('leave-pay-out.csv.gz','按交费期与年度留出验证.csv')]:
            with gzip.open(LAB/src,'rb')as f:z.writestr(name,f.read())
        z.writestr('工作簿定位与试算条件.json',json.dumps([{k:v for k,v in j.items()if k!='source'} for j in jobs],ensure_ascii=False,indent=2))
        z.write(LAB/'verified.json','逐本汇总.json')
        z.writestr('读我.txt','表序从 1 开始。年份为保单年度。每万基准按每万元趸交或年交保费归一。原取数工作表名详见年度基准对照页。#528 底表净保费和准备金按相同条件联合定位。#541 累计额按相邻年度作差。未覆盖或没有输出的原算法值为空。')
def output():
    prior=read(LAB/'prior.json')
    jobs=read(LAB/'cases.json');report=read(LAB/'verified.json')
    remaining={j['key'] for j in read(LAB/'remaining.json')}
    data={};detail=[];scope=[]
    for j in jobs:
        key=j['key'];pid=j['pid'];s=report[key];r=s['recalc'];c=r['stats'];fam=j['family']
        if c['requested']!=c.get('match',0):raise ValueError((key,r['diff']))
        scope.append([pid,j['title'],j['file'],c])
        if pid in data:
            if s.get('repeat_diff',1)>1e-8:raise ValueError('同一产品的不同工作簿基准有差异')
            data[pid]['source']+='；'+j['file']
            data[pid]['stats']['n']+=c['requested']
            data[pid]['stats']['match']+=c['match']
            continue
        md,t=load(j)
        if md['sha256']!=j['sha256']:raise ValueError('source mismatch')
        keys={}; sheets=set()
        for axis,(curve,coords) in t.items():
            sex,age,pay,term=axis
            end=through(fam,axis)
            if len(curve)<end:raise ValueError('year gap')
            for seg in coords[0].split('+'):sheets.add(int(seg.split('!')[0]))
            keys.setdefault(sex,{}).setdefault(age,{}).setdefault(term,{})[pay]=[curve[:end],coords[:end]]
        source_sheet='，'.join(str(k)+' 为 '+md['sheets'][k-1]for k in sorted(sheets))
        examples=prior[pid]['example']
        normal=r['errors'].get('跨交费',{}).get('wape')
        prev,new=(v.get('wape')for v in s['holdout'].get('all',[{},{}]))
        stats=dict(axes=s['axes'],n=c['requested'],match=c['match'],old=normal,near=prev,inter=new)
        data[pid]=dict(keys=keys,name=j['title'].replace('新华人寿保险股份有限公司','新华'),metric=md['metric'],
                       source=j['file'],sheet=source_sheet,stats=stats,note=NOTE[fam],digits=r['rounding'],
                       scope='起领年龄' if fam=='reserve' else '保险期间',age=examples['age'],sex='女' if examples['sex']=='female' else '男',term=examples['term'])
        detail.append((j,s))
    all_counts=sums([v['recalc']['stats']for v in report.values()])
    more=sums([report[k]['recalc']['stats']for k in remaining])
    unique=sums([s['recalc']['stats'] for _,s in detail])
    bounded=next(s['recalc']['coverage'] for j,s in detail if j['family']=='reserve')
    totalaxes=sum(s['axes'] for j,s in detail)
    covered=sum(s['years']-s['downstream_excluded'] for j,s in detail)
    assert len(data)==16 and all_counts['cases']==sum(len(j['cases']) for j in jobs)
    intro=f"17 本工作簿共 {all_counts['cases']} 组请求，{all_counts['match']:,} 个年度金额在工作簿精度下匹配。#514 两本分别计入重算总数。"
    template=(HERE/'viewer.html').read_text(encoding='utf8')
    payload=json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(',',':')).replace('</','<\\/')
    HTML.write_text(template.replace('__DATA__',payload).replace('__COUNT__',intro+' #528 有 '+str(bounded['bounded_only'])+' 组仅在缩小空白查找范围的副本中重算。'),encoding='utf8')
    archive(jobs,report)
    def link(p):return Path(os.path.relpath(p,DOC.parent)).as_posix()
    lines=['# 交费期与年度红利基准实验','',
           '> 状态：离线研究与工作簿复核完成，未接入正式试算。2026-12-13。',
           '',f'[打开 16 款交费期对照页]({link(HTML)}) · [下载逐格结果及留出误差]({link(ZIP)})','',
           '## 结论','',
           f"本次续跑 6 款、7 本、{more['cases']} 组请求。{more['match']:,} 个年度结果全部匹配，未出现缺输出或超差。"+intro,
           f"两本长寿人生共用相同基础红利表。按唯一产品条件计共 {unique['cases']} 组、{unique['match']:,} 个年度结果。离线页面含 {totalaxes:,} 个有同版费率的投保组合、{covered:,} 个可展示年度值。",
           '',
           '交费期必须单独参与取数。宏耀世家以 40 岁女性、每期 10 万元为例，趸交、3 年、5 年和 10 年交的首年红利分别为 945、777、651、441 元。旧算法以 3 年交案例为来源，按累计保费缩放时首年全部得到 777 元。','',
           '## 续跑的六款','',
           '| 产品 | 工作簿 | 案例 | 匹配格 / 年度格 |','|---|---|---:|---:|']
    for (pid,title,f,c),j in zip(scope,jobs,strict=True):
        if j['key'] in remaining:lines.append(f"| #{pid} {title} | {f} | {c['cases']} | {c['match']:,} / {c['requested']:,} |")
    lines+=['',f"人保岁悦风华的 {bounded['bounded']} 组均在 Microsoft Excel 独立进程中重算。临时副本把 318 个单格数组公式的整列查询改为第 1 至 18,569 行，包含全部有值行。索引、匹配条件、金额公式和输入不变。另用未改公式副本复算其中 {bounded['overlap']} 组，输出逐格一致。其余 {bounded['bounded_only']} 组只有缩小查询范围的重算。副本只读打开，禁用宏、事件与外链更新，不保存修改。",'',
           '重算检验取数、计价单位与工作簿公式页能否一致复现。使用了同一本工作簿的底表，不能据此断言未见产品或保司实际分红可用同一公式。金额按 Excel 对应公式的舍入位数比较，未显式舍入的列保留原精度，容差为 0.000001 元。未将空白当作零。','',
           '## 基准规则','',
           '固定产品版次、性别、投保年龄、交费期、保险期间或起领年龄、保单年度。趸交按一次付款处理。年度试算金额 = 同条件每万元基准 × 本次趸交或年交保费 ÷ 10,000。红利实现率按演示档 100%，正常交费，不含减保、退保、增额部分再分红和万能账户。现金红利与新增红利保额分别比较。','',
           '| 产品 | 交费期（年） | 取数与计算 |','|---|---|---|']
    for j,s in sorted(detail,key=lambda p:int(p[0]['pid'])):
        pays='、'.join('趸交'if n==1 else str(n)for n in s['payments'])
        lines.append(f"| {data[j['pid']]['name']} | {pays} | {NOTE[j['family']]} |")
    lines+=['','## 隐藏中间交费期的检验','',
            '每次从同产品、同年龄、同性别、同保障条件的可用交费期中隐藏一个中间档。最近档法按已交期数之比缩放，等距时用较短期。双侧法先把两侧各年的基准分别除以当年已交期数，再按交费年数做线性插值，最后乘回目标已交期数。已交期数为交费年数和当前保单年度中较小者。没有两侧样本时不预测。','',
            '误差为绝对差之和除以 Excel 对应金额绝对值之和。下表的原算法误差另取同年龄、性别、保障条件、10 万元保费且偏离原案例交费期的实际重算请求，不能与隐藏期试验直接比较。原算法取固定 release-12 的三个产品计算模块离线调用。收尾时 release-16 的对应模块与 16 款登记一致，分派代码已有变化，本实验不代表正式页面联验。','',
            '| 指标 | 款数 | 隐藏年度点 | 最近档 | 双侧插值 | 原算法跨交费期 |','|---|---:|---:|---:|---:|---:|']
    for metric in ('年度现金红利','当年新增红利保额'):
        sub=[s for j,s in detail if s['metric']==metric and 'all' in s['holdout']]
        a,b=([s['holdout']['all'][k]for s in sub]for k in (0,1))
        c=[s['recalc']['errors']['跨交费']for s in sub]
        lines.append(f"| {metric} | {len(sub)} | {sum(x['n'] for x in a):,} | {pct(ratio(a))} | {pct(ratio(b))} | {pct(ratio(c))} |")
    lines+=['','| 产品 | 原算法跨交费期 | 最近档 | 双侧插值 |','|---|---:|---:|---:|']
    for pid,v in data.items():
        st=v['stats']
        if st['near']!=None:lines.append(f"| {v['name']} | {pct(st['old'])} | {pct(st['near'])} | {pct(st['inter'])} |")
    lines+=['','11 款有中间交费期的产品均在汇总误差上改善。其余 5 款仅有趸交，可验证不同保障期限，不能推断期交。双侧插值只作缺表研究，不能用于外推端点或代替具有完整底表的查值。','',
            '## 年度与来源边界','',
            '- #514 两本各有 18 个原算法未输出的末年点，工作簿在年初年龄 105 岁的最后一行显示零。它们计入 Excel 对账，但不强填原算法误差。原表另有各 760 个点不属于现有费率组合，未开放选择。',
            '- #528、#541、#542、#554 底表含到达年龄 106 岁的记录，工作簿展示只到 105 岁。保留底表记录，展示与重算按实际有效区间。#541 逐年差分后再比较，#542 的同名底表按年度现金红利读取。','',
            '具体取数表序和坐标见试算页下方及压缩包。提取代码、回执生成和复跑说明见[实验目录](../../scripts/dividend_basis_lab/README.md)。未改动正式服务、原工作簿和产品资料。']
    DOC.write_text('\n'.join(lines)+'\n',encoding='utf8')
    print(HTML,HTML.stat().st_size,ZIP.stat().st_size,all_counts,unique)
if __name__=='__main__':output()

