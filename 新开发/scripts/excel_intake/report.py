from common import *
import csv
from html import escape
from html.parser import HTMLParser
def link(url,title):
    return f'<a href="{escape(url)}" target="_blank" rel="noopener">{escape(title)}</a>'
def n(x):return format(x,',')
def rate(x,y):return f'{x/y*100:.4f}%'
def report():
    data=read(out/'audit.json')
    t=data['totals'];raw=data['products']
    page="""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Excel 对应产品 · 解析与核验</title>
<style>
:root{--ink:#18324a;--dim:#405d72;--green:#00685a;--bg:#f4f6f8;--line:#d8e2e5}
*{box-sizing:border-box}body{font:15px/1.7 system-ui,"Microsoft YaHei",sans-serif;margin:0;color:var(--ink);background:var(--bg)}main{max-width:1480px;margin:auto;padding:26px 3% 70px}h1{font-size:30px;letter-spacing:1px;margin:9px 0}h2{font-size:20px;margin:26px 0 9px}p{margin:7px 0}small{display:block;color:var(--dim);font-size:13px}a{color:var(--green);text-decoration:none;margin-right:9px}a:hover{text-decoration:underline}section,.pane,details{background:#fff;border:1px solid var(--line);border-radius:10px}section{padding:18px 24px}.pane{overflow:auto}table{border-collapse:collapse;width:100%;text-align:left;font-size:14px}th,td{vertical-align:top;padding:12px;border-bottom:1px solid var(--line)}th{white-space:nowrap;background:var(--ink);color:white;letter-spacing:.3px}td:first-child{min-width:90px}tr:hover td{background:#f7fbfb}.w{color:#944600;font-weight:600}.m{font-variant-numeric:tabular-nums;text-align:right;white-space:nowrap}.pill{color:var(--green);font-weight:600}nav{display:flex;gap:15px;align-items:center;flex-wrap:wrap;margin:16px 0}select,input{font:inherit;color:var(--ink);padding:6px 12px;border-radius:5px;border:1px solid #bdcacc;background:white}input{min-width:245px}summary{cursor:pointer;font-weight:600}details{padding:8px;margin-top:9px;font-size:13px}.grid td:nth-child(2){min-width:236px;max-width:290px}.grid td:last-child{min-width:246px}.grid td:nth-last-child(2){min-width:136px}.grid td a{display:inline-block}.bar{display:flex;flex-wrap:wrap;gap:14px;margin:16px 0}.bar section{flex:1;min-width:206px}.metric{font-size:27px;font-weight:680;color:#005c54;display:block}.foot{margin:12px 0;color:var(--dim)}article{padding:10px 0 18px}code{overflow-wrap:anywhere}button{cursor:pointer}hr{border:0;border-top:1px solid var(--line)}
</style></head><body><main>
<small>2026-12-12　·　协会公开披露原件　·　隔离评测　·　未写入生产库</small>
<h1>Excel 对应产品解析与核验</h1>
<p>58 份工作簿中，50 份可对照 49 款同版产品。另有 7 份未绑定，1 份按要求排除。泰康两份工作簿的现价参考内容相同，逐份比对、汇总计一次。</p>
<div class="bar">"""
    for name,num,note in [('原件', '196 份','四类 PDF 共 11,192 页'),('全部 Excel 键覆盖',str(t['fully_covered'])+' / 49 款','仅指找到对应现价格'),('已配对精确相等',n(t['exact']),'含仅核对原值的 15 款'),('按全部参考键计算',rate(t['exact'],t['reference_keys']),'缺失键保留在分母')]:
        page+=f'<section>{name}<span class="metric">{num}</span><small>{note}</small></section>'
    page+='</div><section><h2 style="margin:0">现价表全量对照</h2><p>以适用期间或起领年龄、交费期、投保年龄、性别、保单年度及金额部分匹配。金额用十进制精确对照。缺失、空白和零分别保留。</p><div class="pane"><table><thead><tr><th>对照口径</th><th>产品</th><th>Excel 数值键</th><th>相等</th><th>配对差异</th><th>缺项</th><th>含缺项相等率</th></tr></thead><tbody>'
    for key,label in [('basis','按配置基数换算'),('nominal','原值比较，计价待核')]:
        r=data['by_basis'][key]
        page+=f"""<tr><td>{label}</td><td>{r['products']} 款</td><td>{n(r['excel_numeric_keys'])}</td><td>{n(r['exact'])}</td><td>{r.get('value_mismatch',0)}</td><td>{n(r.get('missing_pdf_key',0))}</td><td>{rate(r['exact'],r['excel_numeric_keys'])}</td></tr>"""
    page+="""</tbody></table></div>
<p><b>缺项集中在两款。</b>和谐财富安心的 15 年交、20 年交共 14,244 键在原件中没有对应组合。泰康长寿人生 3.0 的 772 键包括投保年龄 66 至 70 岁的 760 键及第 106 年的 12 键。按约定保留披露范围差异，不插值、不补零。</p>
<p>反向检查另见 PDF 独有 22,804 个零值及 587,788 个空白位置，没有独有非零金额。#522 同一键在 Excel 的 G2925、G2926 两格重复且同值。去重后的配对金额零差异不代表全部产品通过业务验收。</p>
<p>15 款的基数尚未完全核实。已补充公式线索，#550、#551 的公式中同时存在除以 100 和 1,000 的用法，未擅自选取。#552 的条款为一次性支付，表上以年交保险费标示，口径仍需核实。</p>
</section><h2>逐产品查阅</h2>
<nav><input type="search" id="find" placeholder="产品名、编号或工作簿名" aria-label="查找产品"><select id="filter" aria-label="筛选产品"><option value="">全部产品</option><option value="gap">有 Excel 缺项</option><option value="basis">计价基数待核</option><option value="picture">图片表</option><option value="reuse">复用现价格网</option></select><span id="total">49 款</span><a href="#pending">查看未计入的工作簿</a></nav>
<div class="pane"><table class="grid"><thead><tr><th>编号</th><th>产品与工作簿</th><th class="m">Excel 键</th><th class="m">精确相等</th><th class="m">缺项</th><th>对照方式</th><th>演示表</th><th>原件与核验产物</th></tr></thead><tbody id="products">"""
    for p in sorted(raw,key=lambda a:int(a['id']) if a['id'].isdigit() else 9999):
        pid=p['id'];docs=p['documents'];co=p['cash_counts']; gap=co.get('missing_pdf_key',0)
        visual=p['brochure']['mode']=='visual'
        reuse=docs['cash']['generation']!='fresh'
        cat=' '.join(flag for flag,ok in [('gap',gap),('basis',p['nominal']),('picture',visual),('reuse',reuse)]if ok)
        def local(file,title):return link('products/'+pid+'/'+file,title)
        ident='#'+pid if pid.isdigit() else '协会 '+pid[:8]
        page+=f"""<tr data-cat="{cat}"><td>{ident}<small>{link(p['disclosure'],'协会披露')}</small></td><td><b>{escape(p['name'])}</b>"""
        for idx,w in enumerate(p['excel'],1):
            page+=f"<small>{escape(w['file'])}</small>"+local(w['detail'],'逐格明细'+(str(idx)if len(p['excel'])>1 else ''))+local(w['audit'],'对账回执')
        badge='仅原值' if p['nominal'] else '按基数'
        page+=f"""</td><td class="m">{n(co['excel_numeric_keys'])}</td><td class="m">{n(co['exact'])}</td><td class="m {'w' if gap else ''}">{n(gap)}</td><td>{badge}"""
        if p['nominal']:page+='<small>'+local('basis-evidence.json','公式线索')+'</small>'
        if co.get('pdf_only_zero'):page+=f"<small>PDF 独有 {n(co['pdf_only_zero'])} 个零</small>"
        page+=f"""</td><td>{'图片逐格复核' if visual else '原生独立重建'}<small>{p['brochure']['amounts']} 个金额</small>"""
        if visual:page+=f"<small>复核订正 {p['brochure']['corrections']} 格</small>"
        page+='</td><td>'+''.join(local(k+'.pdf',label) for k,label in [('cash','现价'),('rate','费率'),('terms','条款'),('brochure','说明书')])
        page+='<small>'+('复用同摘要现价格网，已复验' if reuse else '本轮解析')+'</small><details><summary>查看解析与核验证据</summary>'
        for k,label in [('cash','现价'),('rate','费率')]:
            z=docs[k]
            page+='<div>'+local(z.get('corrected_layout',z['layout']),label+'布局')+local(z['grid_file'],'坐标复核')
            if k=='rate':page+=local('rate.axes.json','表头与轴')
            page+='</div>'
        page+='<div>'+local('terms.layout.json.gz','条款布局')+local('terms.anchors.json','章节定位')+local('terms.audit.json','原文比对')+'</div>'
        page+=local(p['brochure']['layout'],'说明书修订')+local(('brochure.visual' if visual else 'brochure.v3')+'.audit.json','验收')
        if visual:page+=local('visual-reference.json','目视转录')+local('ocr-v2-0.json','OCR')+local('page-'+str(read(prod(pid)/'visual-reference.json')['page'])+'.png','原页')
        else:page+=local('brochure.v3.witness.json','独立参照')+local('brochure.v3.after.json','复验')
        page+='</details></td></tr>'
    page+="""</tbody></table></div><h2>核验范围与限制</h2>
<section>
<p><b>原件与版本</b>　每款按同一协会披露编号绑定四类 PDF。187 份本轮解析，9 份采用相同原件 SHA-256 的既有完整现价格网并重新核验。全批仍处于隔离评测阶段。</p>
<p><b>现价与费率</b>　按 PDFium 字形或文字对象复取表格内的数字，分别核对 3,494,546 和 152,364 个数值位置，包含年龄和年度等条件。复取使用解析格网定位，未将此结果当作独立的全表业务语义证明。对 112 个费率表段补充表头、行轴和续页检查。未拿 Excel 现价成绩替代费率的业务核验。</p>
<p><b>说明书</b>　43 份原生表共 3,889 个金额按原件独立重建与双向业务键核对。6 份图片表经全页目视转录、原图线条复查和 OCR 对照，1,034 个位置含 840 个金额，10 格涉及字母 O 与数字 0 的视觉辨认。两次 OCR 使用同一模型。图片表未通过原自动像素冻结流程，另存目视核验记录。核验在同一会话完成，不构成两位人员独立盲审。</p>
<p><b>条款</b>　460 页按去空白标点后的字母、数字与汉字频次比较，453 页完全相同；另 7 页集中于 #555，包含 40 个额外 CID 标记字符。5 款首次没有章节索引，另存右侧标题与编号的坐标配对。文字频次和坐标检查不证明语序、责任或计算公式正确。</p>
<p><b>交付边界</b>　此次交付覆盖解析、任务内修订、核验和原件追溯，未新增生产演示登记、公式发布或修改 Hermes。逐格明细为 CSV 压缩文件，解压后可用 Excel 打开。编号为隔离批次引用，不代表上线状态。</p></section>
<h2 id="pending">未计入的工作簿</h2>
<div class="pane"><table><thead><tr><th>状态</th><th>工作簿</th><th>原因</th></tr></thead><tbody>"""
    for x in data['workbooks']:
        if x['status']!='bound':
            page+=f"""<tr><td class="w">{'未绑定' if x['status']=='unbound' else '排除'}</td><td>{escape(x['file'])}</td><td>{escape(x['reason'])}</td></tr>"""
    page+="""</tbody></table></div><footer class="foot"><a href="audit.json">批次核验回执</a><a href="products.json">同版原件清单</a><a href="checksums.json">文件摘要</a><a href="prior-regression.json">原 50 款回归</a></footer></main>
<script>
const q=document.querySelector('#find'),f=document.querySelector('#filter')
function apply(){let n=0
for(const tr of document.querySelectorAll('#products tr')){
tr.hidden=!tr.textContent.toLowerCase().includes(q.value.toLowerCase().trim())||(f.value!==''&&!tr.dataset.cat.split(' ').includes(f.value))
if(!tr.hidden)n++}
document.querySelector('#total').textContent=n+' 款'}
q.oninput=apply
f.onchange=apply
</script></body></html>"""
    controls=read(out/'negative-controls.json')
    check({z['id'] for z in controls}=={p['id']for p in raw if p['brochure']['mode']=='native'} and
          all(len(c['controls'])==3 and all(a['status']!='pass' for a in c['controls'].values()) for c in controls),'mutation coverage')
    page=page.replace('相同；另','相同，另').replace('<h2 id="pending">','<p class="foot">43 份原生说明书逐份做了金额改写、投保年龄冲突、删除表段三种反例测试，129 项均被拦截。'+link('negative-controls.json','测试明细')+'</p><h2 id="pending">')
    (out/'index.html').write_text(page,encoding='utf8')
    manifest={p.relative_to(out).as_posix():sha(p) for p in out.rglob('*') if p.is_file() and p.name!='checksums.json'}
    dump(out/'checksums.json',manifest)
    class Inspector(HTMLParser):
        links=0
        def handle_starttag(self,tag,attrs):
            if tag=='a':
                url=dict(attrs)['href']
                if not url.startswith(('https:','#')):
                    check((out/url).is_file(),url)
                self.links+=1
    checklinks=Inspector();checklinks.feed(page)
    check(page.count('data-cat=')==49 and len([p for p in manifest if p.endswith('.pdf')])==196,'render coverage')
    print('links',checklinks.links,'manifest',len(manifest),sha(out/'checksums.json'))
if __name__=='__main__':report()

