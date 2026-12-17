"""Write the published inventory and per-product review from measured results."""
from freeze import *
import os,sys
from datetime import datetime
findings={
'510':('保险期间有两个可选值，仅复测 5 年案例不能覆盖另一档。','已按年龄与性别重查 5、6 年的同版费率，满期给付与年末现价分列。'),
'511':('现金领取案例没有给出转累息所需的利率，也没有增额部分再分红的贡献度。','补测跨交费期缩放和抵交首年。累息及抵交转累息缺率时留缺，输入假设后可算。交清增额以原案现金红利估算，未推定额外再分红。'),
'512':('与另一款两全险的演示表结构相近，费率、现价与满期给付不同。','单独绑定本款费率及现价。覆盖 5、6 年两档和期满退保值，原案复算无差异。'),
'513':('原案只披露现金领取，不能直接推定抵交后余额和交清增额再分红。','按年度累计保费比例跨期重算，检验 3 年、10 年交和交清增额。无累息率时保留缺因，额外再分红未计。'),
'514':('两段表跨页，生存金及保证期内身故给付起初引用的短句未能直接定位。','合并连续年度，修正条款第 4 页引用。65 岁投保时犹豫期后的首笔另列，末次保证给付按同版现价归零点处理。'),
'519':('第 2 至 8 年当年保费在原表留空，初版计算展示为零。','保留 7 个原件空白并用横线显示，点击可追溯。应交保费仍按趸交后零元计算。另验 6、8、10 年保障。'),
'520':('趸交后原表当年保费明确写零，不能照搬同类产品的空白。','保留原表有效零值，复核 7 年和 8 年两档的满期及交通意外责任列。'),
'521':('身故列初始引用短句不便从条款原页复取，交通给付和身故给付的适用条件也不同。','修订引文，单列交通额外责任，区分交费期间内外。终身合同按现价可验证范围演示至 105 岁。'),
'526':('15 年案例只披露部分年度，且不能直接作为 20 年保障的给付依据。','核对两档费率与满期时点，保证列按投保条件重算。缺年的非保证现金流按参考情景估算。'),
'528':('55、60、65 是起领年龄。原件不能确认年领现价是否适用于月领。','将起领年龄与保障至 106 岁分开。年领原案无缺项。月领按月给付汇总，原案改为月领时有 89 个现价及依赖格暂缺。'),
'538':('图片表的红利利益含保证利益，初版特别关爱金引文受脚注干扰。','重看第 5 页图片，修正引文，核对年龄分界及增额现价。终了红利金额未披露，未加入合计。'),
'541':('图片披露基本保额是近似数，身故条款的引文含脚注。','按费率还原基本保额，修订引文并单验交通给付上限。终了红利无金额可用。'),
'542':('身故引文夹有脚注，图片表有累积余额但未明确演示利率。','修正引文，原案保留披露余额，缺年按流量与余额推算区间假设，也可输入年利率。'),
'552':('期满年为满期保险金给付后时点，直接沿用前一年度身故逻辑会多计。','按表注处理满期后的身故列，验证 5、6 年期。有效年利率仅用于年度演示，不能据此推得实际每日利率。'),
'554':('第 65 年身故或全残保险金原件 778,843 元，公式计算 778,842 元。','219,300 × 1.02⁶⁴ 约为 778,842.468 元。未披露逐年中间取整规则，保留公式结果和 1 元差异提示。另验抵交及交费期满转累息。'),
UUID:('协会 UUID 无法直接传入原有整数接口。图片案例没有给出明确的演示累息率。','从 UUID 生成本机路由编号，并保留协会原编号及来源。复核图片第 5 页，按披露余额反推的区间利率只用于估算。')}
def report(name):
    folder=CUT/name
    checks=CUT/('checks-'+name)
    pin=read(checks/'pin.json')
    assert pin==read(CUT/'active.json')
    acceptance=read(checks/'accepted.json')
    assert acceptance['edition']==pin['sha256'] and acceptance['products']==47
    assert (CUT/('accepted-'+pin['sha256'])).is_file()
    audit=read(OUT/'independent'/f'audit-{name}.json')
    mcp=read(checks/'mcp16.json')
    forms=read(OUT/'independent'/f'form-{name}-5173.json')
    assert len(audit)==len(mcp)==len(forms)==16
    result=DEV/'docs/0.项目整体/分红险16款接入与逐款验收-20261213.md'
    def link(label,path):
        assert path.is_file(),path
        return '['+label+']('+Path(os.path.relpath(path,result.parent)).as_posix().replace(' ','%20')+')'
    lines=['# 16 款分红险接入与逐款验收','',f"2026-12-13 已在本机正式服务开放 {name}。正式目录 47 款，其中本次新增 16 款。原有 31 款的登记和输出对照均保持一致。#266、#267 按用户要求标记为待接入，保留历史验收资料。",'',
    '## 本轮覆盖','',
    '按协会验收批次产品名中的分红型选取 16 款，核验 64 份原件。3 个 GPT-6.2-Sol High 构建任务分别负责泰康、新华与国华、人保与太平。协调端独立从封存原件、既有盲审数值表和结构回执建立对照，未使用 Excel 作为答案。','',
    '- 17 个说明书表段共 2,308 个位置。12 款文字表按原 PDF 字符坐标重新读取 1,498 个位置。4 款图片表复用此前双重图像核验回执的 810 个位置，并回看原图表头及代表行，本轮未对图片重新盲录。2,300 个位置直接一致，7 个原表空白保留，1 个值相差 1 元。',
    '- 比对 9,732 个有效费率组合，选 312 组原案与分组边界核对保额和 18,170 个年末现价值。另测 144 组无效请求、35 个产品与红利实现方式组合、0% 和 200% 假设、仅用披露数据及变更保费。金额核对范围以这些输入为限。',
    '- 16 款共 708 行年度存档。100% 情景含未披露年度的估算，未来红利不保证。仅披露模式保留未披露年度的缺项。原额和双倍保费首表均无缺项，其他条件的限制见下表。',
    '- 47 款通过本机 HTTP 原额及双倍回放，94 次试算，核实 188 份不重复的原件。原有 #217 和 #415 的既有缺项仍在。已核对 6 个 MCP 工具，新款逐一验证详情、证据、报价、查年及分页出表。页面通过实际服务和 jsdom 表单测试。','',
    '## 共同问题与整改','',
    '首轮封装中，#519 的趸交后保费空白显示为零，部分跨页附注也未带入。返修后保留原表空白和计算口径，按末段位置收集本页与续页附注。正式端复验发现 MCP 查年工具把投保条件作为平级字段传递，原适配器只接受嵌套条件。该版未开放。最终适配器兼容两种格式，逐款核对两路结果及 MCP 实际返回。','',
    '## 逐款记录','',
    '点击产品查看正式存档。下表列出验收发现的不足和各款复核重点。通过的结论仅适用于已测条件。','',
    '| 产品 | 费率组合 | 边界及原案试算 | 现价核对格 | 验收发现或复核重点 | 处理与保留限制 |','|---|---:|---:|---:|---|---|']
    for i,r in audit.items():
        issue,solution=findings[i]
        pid=public(i)
        lines.append(f"| [#{pid} {r['name']}](http://127.0.0.1:5173/?product={pid}&mode=archive) | {r['axes']} | {r['rate_cases']} | {r['cash_cells']} | {issue} | {solution} |")
    lines+=['','## 版本与证据','',f"太平乐享一生的原编号为 `{UUID}`，本机整数路由使用其前 12 位十六进制对应的十进制值 `{public(UUID)}`，仅供本机演示服务使用。", '',
    '产品计算模块和四类原件适配按本批单独封装，随本机服务只读加载。未写入旧生产数据库或对象桶。三组 Worker 自测与协调端验收分开留档。','',
    ' · '.join(link(label,p) for label,p in [('原件基准',OUT/'independent/reference.json'),('独立验收',OUT/'independent'/f'audit-{name}.json'),('正式表单',OUT/'independent'/f'form-{name}-5173.json'),('正式 HTTP',checks/'http-verification.json'),('新款 MCP',checks/'mcp16.json'),('正式开放',checks/'accepted.json')]),'',
    ' · '.join(link(k,OUT/p) for k,p in [('泰康自测','taikang/selftest.json'),('新华与国华自测','xinhua/selftest.json'),('人保与太平自测','taiping/selftest-result.json')]),'',
    f"正式封装 SHA-256 为 `{pin['sha256']}`。上一版本及{link('回退指针',checks/'prior/active.json')}均保留。",'']
    result.write_text('\n'.join(lines),encoding='utf8')
    print(result)
    catalog=read(folder/'data/catalog.json')
    live={str(r['id']):r for r in catalog}
    small=read(DEV/'verified-materials/batch50-20261212/catalog.json')['products']
    larger=read(SRC/'acceptance.json')['products']
    inventory=DEV/'docs/0.项目整体/产品解析与演示清单-20261213.md'
    rows=[]
    for batch,products in [('原50款',small),('协会49款',larger)]:
        for product in products:
            sid=str(product['id'])
            pid=str(public(sid))
            if pid in live:assert live[pid]['name']==product['name']
            rows.append((batch,sid,pid,product['name'],pid in live))
    assert len(rows)==len(set(r[1] for r in rows))==99
    assert sum(r[4] for r in rows)==47
    text=['# 已解析产品与演示接入状态','',f'2026-12-13 · 本机 {name} · 99 款已解析，47 款正式发布，52 款待接入。','',
      '| 资料范围 | 已解析 | 正式发布 | 待接入 |','|---|---:|---:|---:|','| 原50款 | 50 | 31 | 19 |','| 协会49款 | 49 | 16 | 33 |','| 合计 | 99 | 47 | 52 |','',
      '按本次确认，#266 和 #267 标记为待接入。两款原有的隔离预览和历史验收记录仍保留。详情见 '+link('16 款分红险逐款验收',result)+'。','']
    for published in (False,True):
        text+=['## '+('已正式发布' if published else '待接入'),'','| 来源 | 原编号 | 产品 | 状态 |','|---|---|---|---|']
        for batch,sid,pid,title,done in rows:
            if done!=published:continue
            label=f'[{title}](http://127.0.0.1:5173/?product={pid}&mode=archive)' if done else title
            status='正式发布' if done else '待接入'
            if sid in ('266','267'):status+=' · '+link('仅保留历史验收',DEV/f'.runtime/intake-{sid}/independent/验收报告.md')
            text.append(f'| {batch} | {sid} | {label} | {status} |')
        text.append('')
    inventory.write_text('\n'.join(text),encoding='utf8')
    print(inventory)
if __name__=='__main__':report(sys.argv[1])
