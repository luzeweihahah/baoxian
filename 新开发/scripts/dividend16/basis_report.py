"""Summarize the product-level rate decision with links to the same-edition PDFs."""
from rate_basis import DEV,CUT,OUT,read
from pathlib import Path
import sys,os,json
def report(name):
    root=CUT/name
    checks=CUT/('checks-'+name)
    pin=read(checks/'pin.json')
    live=pin==read(CUT/'active.json') and (checks/'accepted.json').is_file()
    port=5173 if live else 8734
    base=f'http://127.0.0.1:{port}'
    out=DEV/'docs/0.项目整体/分红险累积生息资格与基准利率-20261213.md'
    data=read(OUT/'evidence.json')
    active=read(root/'app/annual_rates.json')
    assert len(data)==32 and len(active)==27
    def link(p):return Path(os.path.relpath(p,out.parent)).as_posix()
    lines=['# 分红险累积生息资格与基准利率','',
      f"2026-12-13 · {'正式版' if live else '开发预览'} {name} · 覆盖目录中的 32 款分红险。", '',
      '27 款支持累积生息。选择该方式后，年度表显示累积红利列。19 款按固定演示基准计算，其余 8 款保留利率选择。现金领取、交清增额等方式分别按其选项出表。','',
      '| 分类 | 数量 | 页面行为 |','|---|---:|---|',
      '| 说明书明示 | 11 | 2 款用 1.75%，9 款用 2%，只读 |',
      '| 同版余额推算 | 8 | 5 款用 1.75%，3 款用 2%，标明推算，只读 |',
      '| 具备领取资格，缺少累息依据 | 8 | 首选 1.75%，另可选 2% 或自定义 |',
      '| 不支持 | 5 | 无累积生息选项 |','',
      '## 逐款依据','',
      '说明书链接定位到原始 PDF 物理页。推算产品的链接指向相邻年度的红利表，资格另按原件的领取方式确认。','',
      '| 产品与试算入口 | 基准或选项 | 依据 |','|---|---|---|']
    for mode in ('disclosed','implied','assumption','unsupported'):
        for i,r in data.items():
            if r['rateMode']!=mode:continue
            pid=i if i.isdigit() else int(i.replace('-','')[:12],16)
            title=r['product']
            if mode=='disclosed':
                label=f"{r['rate']:g}% · 明示"
                pg=r['ratePage']; reason='累积利率表注'
            elif mode=='implied':
                label=f"{r['rate']:g}% · 推算"
                pg=r['pairs'][0]['page'];reason=f"{len(r['pairs'])} 组相邻年度"
            elif mode=='assumption':
                label='可选利率'
                pg=r['brochureSupport'][0]['page'];reason='明确支持，无可反推余额'
            else:
                label='不提供累积生息'
                pg=3 if i=='16' else 5 if i in ('264','267') else 1
                reason='仅写明储存，未约定计息' if i=='16' else '仅购买交清增额' if i in ('264','267') else '增额分红'
            doc=f"{base}/originals/{r['documentId']}.pdf#page={pg}"
            lines.append(f"| [#{pid} {title}]({base}/?product={pid}&mode=live) | {label} | [{reason} · 第 {pg} 页]({doc}) |")
    lines+=['','## 反推方法与限制','',
        '从原始表中找同一案例的当年现金红利与年末累积红利。上一年余额大于零时，隐含年利率 =（本年末余额 − 本年红利）÷ 上年末余额 − 1。跨页只连接连续年度，跳年、缺失值、累计领取金额和增额保额都不参与反推。','',
        '表中金额按元显示，每个金额允许半元舍入误差。逐组计算可行区间并取交集。8 款共有 71 组相邻观测，每款在 1.75% 和 2% 中只有一档落在所有观测的共同区间。这个筛选给出演示基准。取整数据无法证明唯一的精确年利率，也不能代替保司实际公告。','',
        '| 产品 | 观测组数 | 估计值 | 取整可行区间 | 采用基准 |','|---|---:|---:|---:|---:|']
    for i,r in data.items():
        if r['rateMode']=='implied':
            lines.append(f"| #{i} | {len(r['pairs'])} | {r['fitPct']:.4f}% | {r['lowPct']:.4f}% 至 {r['highPct']:.4f}% | {r['rate']:g}% |")
    lines+=['','已披露的同条件原案余额保留原值。需要补年的余额、跨交费期试算及涉及累息的合计按固定基准递推或联动。仅有年度红利、没有计息余额时，无法依据该列推断利率。#16 的储存条款不构成计息约定。','',
            f"[9 款未明示利率的说明书原件](9款未明示累息率的产品说明书.zip) · [逐年度测算依据]({link(OUT/'evidence.json')})"]
    for title,file in [('隔离表单',DEV/f'.runtime/accumulation-20261213/form-{name}-18719.json'),('正式端摘要',checks/'rate-readback.json'),('正式验收回执',checks/'accepted.json')]:
        if file.is_file():lines+=['',f'[{title}]({link(file)})']
    out.write_text('\n'.join(lines)+'\n',encoding='utf8')
    print(out)
if __name__=='__main__':report(sys.argv[1])

