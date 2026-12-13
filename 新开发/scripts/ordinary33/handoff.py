"""Summarize developer receipts. This is not an independent review."""
from materials import *
from collections import Counter
import os

def main():
    out=DEV/'docs/0.项目整体/非分红险33款候选与开发自测-20261213.md'
    preview=AREA/'bundle'
    records=read(preview/'inputs.json')['products']
    directory=read(preview/'data/catalog.json')
    groups={g:read(preview/f'worker/{g}.json')['products'] for g in TEAMS}
    port=read(AREA/'preview.json')['port']
    url=f'http://127.0.0.1:{port}/'
    def link(label,p):
        return '['+label+']('+Path(os.path.relpath(p,out.parent)).as_posix().replace(' ','%20')+')'
    def axes(r):return r.get('valid_rate_axes',r.get('axes',r.get('rate_axes')))
    def cells(r):return r.get('disclosed_cells',r.get('exact_disclosed_cells'))
    name={'taiping':'泰康、人保、太平','xinhua':'新华、信泰、和谐、国华、农银','taikang':'百年、瑞众、国华、大家'}
    lines=['# 非分红险 33 款候选与开发自测','',
       f'2026-12-13 · [在本机查看候选预览]({url}) · 33 款，37 个案例，39 个说明书表段。','',
       '**仅完成开发接入和 Worker 自测，未开展独立验收，未正式发布。** 本轮来源为协会 49 款中的剩余产品。正式服务仍为 release-07 的 47 款。此前的 #266、#267 不在本批，仍为待接入。','',
       '## Worker 自测汇总','',
       '3 个 GPT-6.2-Sol High Worker 各负责 11 款。下列数据来自各组开发自测回执，分组内的有效费率组合和说明书原案位置分别计数。','',
       '| 产品范围及回执 | 产品数 | 有效费率组合 | 原案位置数 |','|---|---:|---:|---:|']
    counts=Counter()
    for team,products in groups.items():
        info=link(name[team],preview/f'worker/{team}.json')
        n=sum(axes(x) for x in products.values())
        c=sum(cells(x) for x in products.values())
        counts.update(axes=n,cells=c)
        lines.append(f'| {info} | {len(products)} | {n:,} | {c:,} |')
    lines.extend([f"| 合计 | 33 | {counts['axes']:,} | {counts['cells']:,} |",'',
      '## 需要留意的限制','',
      '- #529 第 9 年现价相差 1 元。#530 第 30 年身故或全残保险金及现价分别相差 1 元。保留计算值，逐格差异见对应回执。',
      '- #533 第 10 年原案例的身故给付直接展示说明书披露值。缺少满期给付前可比较的现价，变更条件后保留缺因。',
      '- 瑞众 #532 至 #537 的现金价值表未明列计价基数。只有同版原案能支持的连续表段使用推算的每千元保费口径。#532 另有 20 个首周年日起领的费率组合缺对应现价。',
      '- #527、#532、#543、#548、#549、#555 的月领现价适用性有限。能按合同计算的项目照常显示，相关现价及依赖给付缺少依据时留缺。',
      '- #546、#547 护理险的年度表按进入护理状态和观察结束落在同一保单年度演示。#556 按标准费率处理，不含核保健康加费。','',
      '## 逐款预览','',
      '点击产品名查看原案，点击“试算”进入自填表单。表中“自测”只表示构建端回执状态。','',
      '| 编号 | 产品 | 案例数 | 自测 | 入口 |','|---|---|---:|---|---|'])
    more=[]
    for row in directory:
        i=str(row['id']);item=records[i]
        test=groups[item['module']][i]
        status='通过' if test['status']=='passed' else test['status']
        if test.get('within_one_yuan'):status+='，有取整差异'
        if test.get('disclosure_only_cells'):status+='，含原格展示'
        lines.append(f"| {i} | [{item['name']}]({url}?product={i}&mode=archive) | {row['cases']} | {status} | [试算]({url}?product={i}&mode=live) |")
        more.extend([f"### #{i} {item['name']}",'',f"有效费率组合 {axes(test):,} 个，原案位置 {cells(test):,} 个。",''])
        for t in test['notes']:
            if t.startswith('以下单元'):continue
            more.append('- '+t.replace('；','。'))
        for d in test.get('within_one_yuan',[]):
            more.append(f"- 第 {d['row']} 年第 {d['column']+1} 列，原案 {d['published']:,} 元，计算 {d['computed']:,} 元。")
        more.append('')
    lines.extend(['','## 适用范围与处理记录','',*more,'## 开发交接','',
       '使用 '+link('启动入口',HERE/'start.py')+' 启动已有候选。'+link('候选清单',preview/'inputs.json')+' 保留资料和修订摘要，'+link('代码及存档清单',preview/'seal.json')+' 固定计算模块、输入关联和出表存档。','',
       '候选 SHA-256 为 `'+sha(preview/'seal.json')+'`。',''])
    out.write_text('\n'.join(lines),encoding='utf8')
    index=out.parent/'产品解析与演示清单-20261213.md'
    text=index.read_text(encoding='utf8')
    if out.name not in text:
        text=text.replace('47 款正式发布，52 款待接入。','47 款正式发布，33 款候选待独立验收，19 款待接入。')
        text=text.replace('| 正式发布 | 待接入 |','| 正式发布 | 候选待验收 | 待接入 |').replace('|---|---:|---:|---:|','|---|---:|---:|---:|---:|',1)
        text=text.replace('| 50 | 31 | 19 |','| 50 | 31 | 0 | 19 |').replace('| 49 | 16 | 33 |','| 49 | 16 | 33 | 0 |').replace('| 99 | 47 | 52 |','| 99 | 47 | 33 | 19 |')
        pending,archive=text.split('## 已正式发布',1)
        main=[x for x in pending.splitlines() if not x.startswith('| 协会49款 | ') or '| 49 | 16 |' in x]
        main.extend(['','## 候选待独立验收','',link('33 款逐款记录与开发自测',out)+'。仅在本机开发预览提供，尚未发布。','',
                     '| 来源 | 原编号 | 产品 | 状态 |','|---|---|---|---|'])
        for i,p in records.items():main.append(f"| 协会49款 | {i} | [{p['name']}]({url}?product={i}&mode=archive) | 候选待独立验收 |")
        index.write_text('\n'.join(main)+'\n\n## 已正式发布'+archive,encoding='utf8')
    print(out)
if __name__=='__main__':main()
