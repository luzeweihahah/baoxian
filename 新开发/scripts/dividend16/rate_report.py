"""Render the measured coverage of the accumulation form."""
from pathlib import Path
from freeze import read, DEV, CUT, sha
import sys,os
W=DEV/'.runtime/accumulation-20261213'
def render(name):
    root=CUT/name
    pin=read(CUT/('checks-'+name)/'pin.json')
    assert sha(root/'seal.json')==pin['sha256']
    live=read(CUT/'active.json')==pin and (CUT/('accepted-'+pin['sha256'])).is_file()
    port=5173 if live else 8734
    page=f'http://127.0.0.1:{port}/'
    file=DEV/'docs/0.项目整体/红利累积生息试算与逐款检查-20261213.md'
    tests=read(W/f'form-{name}-18719.json')
    items={str(p['id']):p for p in read(root/'data/catalog.json')}
    assert len(tests)==28
    def where(p):
        return Path(os.path.relpath(p,file.parent)).as_posix()
    state='正式版' if live else '隔离预览'
    lines=['# 红利累积生息试算与逐款检查','',
           f'本轮使用{state} `{name}`。在 [#511 试算]({page}?product=511&mode=live) 中选择“累积生息”，再选 2%、1.75% 或自定义，点击“试算并出表”。第 7 列是当年度末累积红利。原始演示存档保留原案条件。','',
           '## 复现与修正','',
           '此前 #511 使用原案条件改为累积生息并指定 1.75% 时，曲线试算已能计算，但余额在表尾。旧版的仅披露模式会将红利领取方式或利率变化当作不同案例，导致当年红利和余额整列留缺。已删除该试算模式。分红假设默认为 100%，API 省略 dividend_factor 也使用 100%。年累息率单独输入，0% 表示红利不计息。','',
           '年末累积红利 = 上年末余额 ×（1 + 年累息率）+ 本年现金红利。无上年余额时首年不提前计息。原案仅披露交清增额时，先依据本年对应净费率折算现金红利。缺少同版计价依据时保留缺因。','',
           '同条件原案的披露余额仍可追溯。指定利率后，按本次年利率重算累积红利及相关合计。实际分红和实际利率以适用的保单条款及保司公告为准。','',
           '## 页面测试','',
           '用 jsdom 加载候选页面并调用同版试算服务，在 28 款产品上完成 39 次表单出表。测试逐年度对照页面与接口的累积列。选用不同利率的案例还核对了首年余额和保证金额。覆盖范围限于所测条件。','',
           '| 产品 | 年度 | 年累息率 | 末年累积红利（元） |','|---|---:|---:|---:|']
    for r in tests['511']:
        lines.append(f"| #511 泰康步步高 3.0 版 B 款 | {r['years']} | {r['rate']}% | {r['last']:,} |")
    lines+=['','## 累积列位置','',
            '按从左至右的表体列序计数，包含保单年度。未明确给出演示利率且无法反推时，页面预选 2% 作为试算假设，可切换到 1.75% 或自定义利率。#16 的储存按假设处理。','',
            '| 产品 | 初始取值 | 表中列名 | 列序 |','|---|---|---|---:|']
    for i,rs in sorted(tests.items(),key=lambda kv:int(kv[0])):
        r=rs[0]
        mode='2% 试算假设' if r['rate']==2 else '按余额分段推算' if r['intervals'] else ('说明书 1.75%' if i in ('23','364') else '说明书 2%')
        label=' / '.join(''.join(t.split()) for t in r['header'])
        lines.append(f"| [#{i} {items[i]['name']}]({page}?product={i}&mode=live) | {mode} | {label} | {r['column']+1} |")
    lines+=['','## 复查记录','']
    for label,path in [('28 款表单明细',W/f'form-{name}-18719.json'),('实际预览抽测',W/f'form-{name}-8734.json'),
        ('现有产品基准回放',CUT/f'checks-{name}/http-18716.json'),('正式开放回执',CUT/f'checks-{name}/accepted.json')]:
        if path.is_file():lines.append(f'- [{label}]({where(path)})')
    file.write_text('\n'.join(lines)+'\n',encoding='utf8')
    print(file)
if __name__=='__main__':render(sys.argv[1])

