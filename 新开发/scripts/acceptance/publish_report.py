"""Publish only a local review index, never a business release."""
from support import *
from html import escape
from html.parser import HTMLParser

def a(path,title):
    return f'<a href="{escape(path)}" target="_blank" rel="noopener">{escape(title)}</a>'

def render():
    x=read(JOB/'acceptance.json')
    totals=x['refs']
    summary=read(JOB/'excel/summary.json')
    books=read(SRC/'audit.json')['workbooks']
    html="""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>保险产品独立验收</title>
<style>
:root{font:15px/1.65 "Microsoft YaHei",system-ui,sans-serif;color:#172e43;background:#f1f5f7}
body{max-width:1450px;margin:2vw auto;padding:0 3vw 40px}a{color:#006c69;text-decoration:none;margin-right:10px;display:inline-block}a:hover{text-decoration:underline}
h1{font-size:29px;margin:6px 0 10px}h2{font-size:20px;margin:22px 0 8px}h3{font-size:16px;margin:8px 0}p{margin:6px 0}small,.sub{color:#475e72;font-size:13px}
section,.wrap,article{background:white;border:1px solid #dbe4eb;border-radius:10px;padding:16px 20px}section,article{margin:12px 0}nav,.tiles{display:flex;align-items:stretch;flex-wrap:wrap;gap:12px}article{flex:1;margin-bottom:2px;min-width:180px}.big{font-size:26px;color:#00625e;display:block}
.wrap{overflow:auto;padding:0}table{border-collapse:collapse;width:100%;font-size:14px}td,th{padding:10px;text-align:left;border-bottom:1px solid #e0e8eb;vertical-align:top}th{background:#183b50;color:white;white-space:nowrap}td.num{text-align:right;font-variant-numeric:tabular-nums}td b{display:block}td small{display:block}summary{cursor:pointer;color:#006c69}tr:hover td{background:#f6fbfa}
nav{margin:13px 0}input,select{font:inherit;color:#183b50;background:white;border:1px solid #b8c7d1;padding:5px 10px;border-radius:6px}input{min-width:255px}.flag{color:#943708}.yes{color:#00625e}#tbl td:nth-child(2){min-width:190px}#tbl td:nth-child(6){min-width:230px;max-width:430px}#tbl td:last-child{min-width:170px}
</style>
<small>保险资料验收　/　2026 年 12 月 12 日　/　协会公开资料隔离评测</small>
<h1>49 款保险产品独立验收</h1>
<p>本次完成资料解析与核验。共 22 款有计价、条款边界或跨文档复算待核项，另有工作簿口径与披露范围限制。所有产品均未在本轮新增生产演示登记。</p>
<div class="tiles">
<article>现价金额键<b class="big">2,038,781</b>49 份原件双向匹配</article>
<article>费率金额键<b class="big">144,017</b>含交清费率与健康加费</article>
<article>演示表位置<b class="big">5,980</b>53 个案例、56 个表段</article>
<article>条款章节<b class="big">1,709</b>460 页，114 个责任及等待期分项</article>
</div>
<section>
<h3>本次怎样验证</h3>
<p>三位独立复核者分别只读 PDF。保留独立证据与散列后，将候选与原件按业务键双向比对。协调者接触过旧批次，未把历史成绩交给复核者。条款、说明书和费率共 147 份重新解析，与原初稿一致。现价表复用 49 份同摘要候选格网，重新生成业务键，再与独立重建的 10,406 页全量核对。</p>
<p>现价金额另核 593,266 个空白位置。费率另核 49,577 个空白及 160 个横线。核验发现年龄 0 行、续页空列和跨页保险期间问题，修订了候选与比较逻辑。#534 费率表跨性别分页时遗漏“终身”条件，原有 401 个未匹配数值键已重新对齐。</p>
<p>43 份原生和 6 份图片说明书按独立列路径、行轴、情景与原始读数比对。5,980 个位置包括 4,529 个金额、189 个横线、7 个空白，其余为年度和年龄。图片由独立复核者目读原图并检查数字字形，另与原 OCR 修订结果逐格比较。</p>
<p>条款按条号、标题原文片段、起止页定位，保留分页页眉与跨页标题的修订证据。候选与独立提取的 460 页规范字符频次均一致，但文本顺序仅 12 页逐字相同，频次不能证明原文顺序。1,238 个责任、免责、退保及计量等证据范围已交叉定位。188 个给付分支中 75 个局部表达式可直接计算，113 个需要额外状态。合成案例共 1,036 项，676 项金额计算、162 项年龄边界均已复验。14 个起初未决的时点中有 1 个能凭原文“零时前”确定排除零时整，其余 13 项保留。未验收完整的理赔状态机。</p>
<p>金额、维度、增删、页码、单位、案例、列、条款定位及公式等反例共 1,169 项，均被拒绝。反例使用内存副本或代表子集，不覆盖所有可能的故障。无依据的原件单位仍待核。</p>
</section>
<h2>Excel 全量对照</h2>
<section><p>58 份工作簿中 50 份对应 49 款，7 份缺同版或访问证据，另按用户要求排除信泰冲突副本。两份泰康工作簿均已测，汇总按参考内容去重。配对 2,005,661 个金额全部精确一致，按全部 2,020,677 个 Excel 数值键计算为 99.2569%。其中 34 款按已配置基数核对，15 款仅比较原值。</p>
<p>Excel 独有 15,016 键。#546 的 15 年、20 年交共 14,244 键；#514 的 66–70 岁或第 106 年共 772 键，均不补造。PDF 独有 22,804 个零值和 10,316 个非零值。非零值来自 #540 太平臻爱一生 2.0 的趸交表，旧评分仅按工作簿的 3、5、10 年交筛选，遗漏这一方向的差异。#522 工作簿同键重复同值，计一次。</p>
<p>跨资料对照用 742 个披露年度反查说明书现价，596 个精确相符、74 个按整数元显示相符、70 个缺明确计量基数。另有 #529 第 9 年和 #530 第 30 年各 1 处，使用展示基本保额计算并按整数元舍入后与说明书差 1 元。两款原件均提示舍入误差，保留差异。</p>
<p>瑞众 6 款的 70 个示例按每千元保费假设试算均吻合，仅作旁证。#509 未标首列已通过条款与 Excel 的 660 个满期给付值核对。#513 的交清增额结果单位、#552 条款一次性支付与表头年交口径仍待确认。更换源件、映射或公式后须重新验收。</p></section>
<h2>产品明细</h2>
<nav><input id="search" type="search" placeholder="编号或产品名称" aria-label="查找产品"><select id="filter" aria-label="选择范围"><option value="">全部</option><option value="issue">业务待核</option><option value="excel">Excel 单侧缺项</option><option value="picture">图片说明书</option><option value="nominal">仅核对原值</option></select><span id="count">49 款</span></nav>
<div class="wrap"><table><thead><tr><th>编号</th><th>产品及原件</th><th>费率金额</th><th>现价金额</th><th>演示 / 条款</th><th>核验结论与限制</th><th>证据</th></tr></thead><tbody id="tbl">"""
    for p in x['products']:
        i=p['id'];o=p['pdf'];xl=p['excel'];review=p['review']
        cat=' '.join(z for z,yes in [('issue',review),('picture',p['source_type']=='visual'),('excel',xl.get('missing_pdf')or xl.get('pdf_only_nonzero')or xl.get('pdf_only_zero')),('nominal',p['nominal'])]if yes)
        files=''.join(a(f'originals/{i}/{k}.pdf',t)for k,t in [('terms','条款'),('brochure','说明书'),('rate','费率'),('cash','现价')])
        head=''.join('<div class="flag">'+escape(t)+'</div>'for t in review)or '<div class="yes">无本轮主要待核项</div>'
        head+=''.join('<small>'+escape(t)+'</small>'for t in p['qualifications'])
        links=[('diff/rate-v2/'+i+'.json','费率双验'),('diff/cash/'+i+'.json','现价双验'),('blind-text/'+i+'.brochure.json','演示盲审'),('candidates/'+i+'/brochure.semantics.json','候选情景'),('clause-audit/'+i+'.json','条款核验'),('blind-logic/'+i+'.json','公式与边界'),('logic-audit/'+i+'.json','算例复验'),('cross-doc/'+i+'.json','跨表试算'),('rate-revision/'+i+'/rate.rows.tsv.gz','费率逐格'),('candidates/'+i+'/cash.rows.tsv.gz','现价逐格'),('blind-rate/'+i+'.details.json','费率原件证据'),('blind-cash/'+i+'.metadata.json','现价原件证据')]
        links.extend(('excel/'+z['detail'],'Excel 对照 '+str(k+1)) for k,z in enumerate(z for z in summary['workbooks']if z['id']==i))
        html+=f"""<tr data-cat="{cat}"><td>{i[:8]}</td><td><b>{escape(p['name'])}</b>{files}</td><td class="num">{o['rate']['amounts']:,}</td><td class="num">{o['cash']['amounts']:,}<small>Excel 配对 {xl.get('exact',0):,}</small></td><td>{p['segments']} 段 · {p['rows']} 行<small>条款 {p['terms']['sections']} 节</small></td><td>{head}</td><td><details><summary>逐项查阅</summary>{''.join(a(*z)for z in links)}</details></td></tr>"""
    html+='</tbody></table></div><h2>未计入的工作簿</h2><section>'
    for w in books:
        if w['status']!='bound':html+='<p><b>'+escape(w['file'])+'</b><br>'+escape(w['reason'])+'</p>'
    html+='</section><section>'+''.join(a(p,t)for p,t in [('acceptance.json','总回执'),('excel/readback.json','Excel 读回'),('terms-result.json','章节'),('logic-result.json','公式'),('brochure-result.json','说明书'),('bindings.json','版次'),('blind-cash/manifest.json','现价冻结'),('blind-rate/manifest.json','费率冻结'),('blind-text/manifest.json','正文冻结'),('blind-logic/manifest.json','规则冻结'),('../../skills/insurance-intake-audit/SKILL.md','验收 Skill')])+'</section>'
    html+="""<script>const q=document.querySelector('#search'),f=document.querySelector('#filter')
function screenRows(){let n=0
for(const r of document.querySelectorAll('#tbl tr')){r.hidden=!r.textContent.toLowerCase().includes(q.value.trim().toLowerCase())||!!f.value&&!r.dataset.cat.split(' ').includes(f.value)
if(!r.hidden)n++}document.querySelector('#count').textContent=n+' 款'}
q.oninput=f.onchange=screenRows</script></html>"""
    html=html.replace('键；#514','键。#514')
    (JOB/'index.html').write_text(html,encoding='utf8')
    class Check(HTMLParser):
        n=0
        def handle_starttag(self,tag,attrs):
            if tag=='a':
                path=JOB/dict(attrs)['href']
                check(path.is_file(),path);self.n+=1
    c=Check();c.feed(html)
    print(c.n)
if __name__=='__main__':render()
