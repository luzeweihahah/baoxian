"""Resolve physical clause ranges, retain quoted branch/condition evidence; no inferred payouts."""
from support import *
from unicodedata import normalize
HEAD=re.compile(r'^\s*(第\s*[一二三四五六七八九十百零〇两0-9]+\s*条|[1-9]\d?\s*\.\s*\d{1,2}(?:\.\d{1,2})?)(?![.\d%％])\s*(.{1,})$')
SCOPE={'coverage':'保险责任|保障责任|保险金的给付|保险责任的开始','exclude':'责任免除|免责条款|除外责任','surrender':'退保|解除合同|合同解除','cash':'现金价值|减保|减少基本保险金额','term':'保险期间|保障期间|投保范围|交费期间','premium':'保险费的|宽限期|保险费支付|交纳保险费','dividend':'红利|分红|利益分配','loan':'保单贷款|保险单贷款|借款','amount':'基本保险金额|有效保险金额|保险金额|给付比例|年金领取'}
TRIGGERS={'waiver':'不给付|不承担|不予|不负责|除外|免除','max':'较大|较高|最大|取大|高者','min':'较小|较低|最低|低者','surrender':'退还|退保|返还','amount':'基本保险金额|有效保险金额|现金价值|累计已交|保险费之和|所交保险费|已支付保险费','payout':'给付|领取|保险金为|赔付|返还','time':'周岁|保单周年|合同生效|犹豫期|交费期|保险期间|周年日|等待期','arithmetic':'乘以|之和|扣除|四舍五入|计算|按月|按年|[=×÷%％]|[0-9]倍'}
def run(i):
    layout=grid(i,'terms')
    pgtext={r['page_number']:r['raw_text'] for r in layout['pages']}
    rows=[];seen=[]
    for pg,rawtext in pgtext.items():
        for idx,s in enumerate(rawtext.splitlines()):
            if tidy(s):rows.append((pg,idx,normalize('NFKC',s).strip()))
    numbers=[]
    indexes={n for n,s in pgtext.items() if n<=3 and re.search('(?:条款)?目\\s*录',s)}
    catalogs=tidy('|'.join(pgtext[n] for n in sorted(indexes)))
    for ordinal,(pg,n,s) in enumerate(rows):
        if pg in indexes:continue
        if re.fullmatch(r'附件[:：]?\s*.*表|附表[:：]?',s):
            title=tidy(s).strip(':')
            if title=='附表' and ordinal+1<len(rows):title=tidy(rows[ordinal+1][2])
            numbers.append((ordinal,s[:2],title))
            continue
        if ordinal and re.fullmatch(r'[\uf000-\uf8ff]+',rows[ordinal-1][2]) and re.fullmatch(r'[\u4e00-\u9fff]{3,23}',s):
            tag=ord(rows[ordinal-1][2][0])-0xf074
            if 1<=tag<=9 and str(tag)+'.'+s in catalogs and str(tag)+'.1' not in catalogs:
                numbers.append((ordinal,str(tag),s))
                continue
        a=HEAD.match(s)
        if not a:continue
        code=tidy(a[1]);tail=a[2].strip()
        if tail.startswith(('的规定','规定的','约定的','所列','所述','的约定','所指','规定,','约定,','规定。')):continue
        if re.match(r'^(?:万元|元/|均以|的机动车|的本合同|的有效)',tail):continue
        if not re.match(r'^[\u4e00-\u9fff“《(]',tail) and not re.match(r'\d+种\S+',tail):continue
        if re.search(r'[.·…]{3,}',tail):continue
        first=re.split(r'\s+|本合同|本保险|是指|在本|自您|如果|我们将|本公司|被保险人于|条款中',tail,maxsplit=1)[0]
        if len(first)<2:first=tidy(tail)[:12]
        if len(first)>23:continue
        numbers.append((ordinal,code,first))
    sections=[];topics=Counter()
    for j,(start,num,title) in enumerate(numbers):
        end=numbers[j+1][0]if j+1<len(numbers)else len(rows)
        corpus=rows[start:end]
        page,lineno,_=corpus[0]
        names=[k for k,pat in SCOPE.items() if re.search(pat,tidy(corpus[0][-1])[:18])]
        topics.update(names)
        sections.append(dict(page=page,line=lineno,end_page=rows[end-1][0],number=num,title=title,topics=names,text='\n'.join(r[2] for r in corpus)))
    rules=[]
    for n,(p,idx,text)in enumerate(rows):
        if p in indexes:continue
        line=tidy(text)
        types=[k for k,pat in TRIGGERS.items() if re.search(pat,line)]
        if not types:continue
        expressions=re.findall(r'[0-9]+(?:\.\d+)?(?:%|周岁|万元|元|日|个月|年|倍)|[×÷=]|较大者|较小者|较高者|较低者|不承担',line)
        rules.append(dict(page=p,line=idx,topics=types,raw=text,operators=expressions,
                   nearby=[r[2] for r in rows[max(0,n-1):n+2] if r[0]==p]))
    write(JOB/'terms-revision'/(i+'.json'),dict(source=layout['source_sha256'],sections=sections,topics=topics,rule_evidence=rules,
               formula_status='source_spans_only',formulas_approved=False))
    print(i,len(sections),len(rules),[t for t in ['coverage','exclude','surrender','cash']if not topics[t]])
if __name__=='__main__':
    for i in IDS:run(i)

