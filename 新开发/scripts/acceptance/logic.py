"""Recompute local branch arithmetic and check independent rule locations against candidate pages.
This routine does not adjudicate benefit eligibility, nor export approved formulas.
"""
from support import *
import ast
from decimal import localcontext
from clauses import glyphs
from operator import add,sub,mul
def calc(expr,inputs):
    def walk(t):
        if isinstance(t,ast.Name) and re.fullmatch('[A-Z]',t.id):
            return Decimal(str(inputs[t.id]))
        if isinstance(t,ast.Constant) and type(t.value)in (int,float):return Decimal(ast.get_source_segment(expr,t))
        if isinstance(t,ast.BinOp):
            x,y=walk(t.left),walk(t.right)
            if isinstance(t.op,ast.Pow) and y==int(y) and 0<=y<=150:return x**int(y)
            return {ast.Mult:mul,ast.Add:add,ast.Sub:sub}[type(t.op)](x,y)
        if isinstance(t,ast.Call) and isinstance(t.func,ast.Name)and not t.keywords:
            return {'max':max,'min':min}[t.func.id](walk(k) for k in t.args)
        raise ValueError('unexpected expression')
    with localcontext() as ctx:
        ctx.prec=128
        return walk(ast.parse(expr,mode='eval').body)
def evidence(item):
    return {k:item[k] for k in ['title','number','part','page','line','end_page','end_line']}
def evaluate(z,doc,case):
    t=case['inputs']
    if case.get('expression'):
        return 'arithmetic',calc(case['expression'],t)==Decimal(str(case['expected']))
    group=case['group']
    rows=[x for x in doc[group]if evidence(x)==case['evidence']]
    if len(rows)!=1:return 'not_bound',False
    item=rows[0]
    content=tidy(item['text'])
    if case['expected'] is None:
        if '事件时点'in t and '零时前'in content and '零时后'not in content and '零时之后'not in content:
            return 'exclusive_cutoff_only',True
        return 'unknown_boundary',False
    if 'value'in t:
        age=t['value']
        tiers=item['age_schedule']['tiers']
        matching=[row['rate']for row in tiers if (row['start_inclusive']==None or row['start_inclusive']<=age)and (row['end_exclusive']==None or row['end_exclusive']>age)]
        return 'age_schedule',matching==[case['expected']]
    if group=='exclusions':
        return 'exclusion_scope',case['expected']==0 and '不承担'in t['原文范围'] and tidy(t['经审核符合且无例外']) in content
    if group=='waiting':
        first=item['branches'][0]
        if t['day']>first['days']:return 'after_waiting',case['expected'].startswith('转入通常分支')
        return 'within_waiting',bool(first.get('inclusive')) and first.get('effect')==case['expected']
    if group=='surrender':
        br=item['branches'][0]
        if set(t)=={'F'}:return 'over_fee_cap',t['F']>br['fee_cap'] and '上限' in case['expected']
        return 'free_look',t['day']<=br['days'] and t['P']-t.get('F',0)==case['expected']
    if '结果发生于事故后第181天'in t:
        return 'late_event',bool(re.search('180日|180天|一百八十日',content))and case['expected'].startswith('不触发')
    if '观察期结束时已恢复'in t:
        return 'recovery_needed',('观察期'in content or '护理状态'in content) and case['expected'].startswith('不触发')
    return 'unclassified',False
def matches(block,rules):
    checks={}
    remaining=[]
    for branch in rules:
        match=re.fullmatch(r'min\([^,]+,max\((\d+)-H,0\)\)',branch.get('expression',''))
        if not match:
            remaining.append(branch)
            continue
        # A cumulative ceiling is written as a cap, not as two textual comparisons.
        expected=Decimal(match[1])
        limits={Decimal(v)*(10000 if unit else 1) for v,unit in
                re.findall(r'累计给付[^。]{0,90}?以(?:人民币)?(\d+(?:\.\d+)?)(万?)元为限',block)}
        checks['cumulative_ceiling']=limits=={expected}
        if checks['cumulative_ceiling']:
            inputs={'B':100,'E':100,'H':expected}
            checks['ceiling_zero']=calc(branch['expression'],inputs)==0
            inputs['H']=expected-1
            checks['ceiling_remaining']=calc(branch['expression'],inputs)==1
            inputs['H']=expected+1
            checks['ceiling_exhausted']=calc(branch['expression'],inputs)==0
    rules=remaining
    for op,pat in [('max','较大|较高|最大|最高|取大|大者|高者'),('min','较小|较低|最小|最低|取小|小者|低者|不超过|限额|上限|不得超过')]:
        if any(op+'('in t.get('expression','')for t in rules):
            checks[op]=bool(re.search(pat,block))
    return checks
def run():
    root=JOB/'blind-logic'
    m=root/'manifest.json'
    check(sha(m)=='4bebacd7591d4f0eaae926218445c63d1f72e20b11120d7b39b6f0ddebb64852','logic freeze')
    for name,h in read(m)['files'].items():check(sha(root/name)==h,name)
    output=[]
    for i in IDS:
        doc=read(root/(i+'.json'))
        pages=grid(i,'terms')['pages']
        s=read(JOB/'terms-revision'/(i+'.json'))['sections']
        check(doc['sha256']==SOURCES[i,'terms'],i)
        examples=[];anchored=[];negative=[]
        for kind in ('benefits','waiting','exclusions','surrender','basis'):
            for entry in doc[kind]:
                page,end=entry['page'],entry['end_page']
                pool=[r for r in s if r['number']==entry['number'] and r['page']<=page and end<=r['end_page']+1]
                raw=''.join(tidy(p['raw_text'])for p in pages[page-1:end])
                present=not bool(Counter(glyphs(entry['raw_text']))-Counter(glyphs(raw)))
                # Operator cues are supporting evidence only. Agreement is not a legal equivalence proof.
                op=matches(raw,entry['branches'])
                anchored.append(dict(kind=kind,title=entry['title'],page=page,end=end,number=entry['number'],article_matches=len(pool),
                                 source_glyphs=present,operators=op,branches=len(entry['branches'])))
        for a in doc['examples']:
            category,ok=evaluate(pages,doc,a)
            examples.append(dict(scope=a['scope'],category=category,ok=ok,location=a['evidence'],state=a['status']))
        arithmetic=next(z for z in doc['examples'] if z.get('expression'))
        bad=dict(arithmetic,expected=str(Decimal(str(arithmetic['expected']))+1))
        negative.append(not evaluate(pages,doc,bad)[1])
        record=dict(id=i,confirmed_contract_semantics=False,examples=examples,anchors=anchored,mutated_amount_rejected=all(negative))
        write(JOB/f'logic-audit/{i}.json',record)
        output.append(dict(id=i,examples=len(examples),kinds=Counter(v['category']for v in examples),review=Counter(v['category']for v in examples if not v['ok']),
                           spans=len(anchored),mismatch=sum(v['article_matches']!=1 or not v['source_glyphs'] or not all(v['operators'].values()) for v in anchored)))
    write(JOB/'logic-result.json',output)
    print(sum(z['examples']for z in output),sum(z['spans']for z in output),sum(z['mismatch']for z in output),sum((Counter(z['review'])for z in output),Counter()))
if __name__=='__main__':run()

