"""Cross-document sample verification with independently reconstructed illustration cases."""
from support import *
from decimal import ROUND_HALF_UP
from bs4 import BeautifulSoup
from urllib.parse import urlsplit
def num(v):
    s=tidy(str(v)).replace(',','')
    return Decimal(s) if re.fullmatch(r'-?\d+(?:\.\d+)?',s) else None
def classify(calc,printed):
    if calc is None or printed is None:return 'unavailable'
    if calc==printed:return 'exact'
    if calc.quantize(Decimal('1'),rounding=ROUND_HALF_UP)==printed:return 'whole_yuan_only'
    return 'diff'
def capture(i):
    x=read(SRC/'products.json')[i]
    page=(raw(i)/'disclosure.html')
    html=BeautifulSoup(page.read_bytes(),'html.parser')
    labels=[tidy(tr.get_text())for tr in html.select('tr') if '产品名称'in tidy(tr.get_text())]
    name=tidy(x['name'])
    source_keys={}
    for kind,selector in [('cash','#xj_pd_old'),('rate','#flv_pd_old'),('brochure','#sm_pd_old'),('terms','#canvas_pd_old')]:
        url=x['urls'][kind]
        node=html.select_one(selector)
        source_keys[kind]=bool(node and urlsplit(url).hostname=='www.iachina.cn' and url.split('/')[-1] in node.get_text()
            and sha(ORIG/i/(kind+'.pdf'))==SOURCES[i,kind]==read(raw(i)/(kind+'.source.json'))['sha256'])
    return dict(id=i,product=x['name'],page=x['disclosure'],disclosure_pin=sha(page),name_match=any(v.endswith(name) for v in labels),attachments=source_keys,headings=labels)
def trial(i):
    from collections import defaultdict
    cases=read(JOB/f'blind-text/{i}.brochure.json')['tables']
    rates=defaultdict(list);prices=defaultdict(list)
    combos={(str(z['dimensions']['age']),z['dimensions']['sex'],str(z['dimensions'].get('pay_years',1)))for z in cases}
    with gzip.open(JOB/f'rate-revision/{i}/rate.rows.tsv.gz','rt',encoding='utf8')as fp:
        for line in fp:
            k,sex,age,pay,period,year,val,page,x,y,source=line.strip().split('\t')
            if k in ('basic','premium') and num(val)!=None and (age,sex,pay) in combos:
                rates[age,sex,pay].append((period,k,num(val),page,source))
    with gzip.open(cand(i)/'cash.rows.tsv.gz','rt',encoding='utf8')as fp:
        for line in fp:
            comp,term,pay,age,sex,year,v,page,source=line.strip().split('\t')
            if comp!='added' and (age,sex,pay) in combos and num(v)!=None:
                prices[age,sex,pay,year].append((term,num(v),page,source,comp))
    scope=read(JOB/f'blind-cash/{i}.metadata.json')['bases']['main']
    unit=scope['amount']
    base=read(JOB/f'rate-revision/{i}/rate.metadata.json')['segments'][0]['basis']
    base=Decimal(base[0]) if len(base)==1 else None
    out=[]
    for case in cases:
        d=case['dimensions']
        attrs=str(d['age']),d['sex'],str(d.get('pay_years',1))
        term=str(d.get('pension_start_age',d.get('term',''))).rstrip('年')
        start=re.search('年满(\\d+)',term)
        if start:term=start[1]
        allowed={term,'至'+term+'周岁'}
        if '终身'in term:allowed={'终身'}
        def locate(options):
            choices=[v for v in options if v[0] in allowed]
            if len(choices)==1:return choices[0]
            if len(options)==1 and (not term or options[0][0]=='-'):return options[0]
            return None
        rr=locate(rates[attrs])
        price=num(d.get('stated_premium_yuan',d.get('first_row_premium_yuan')))
        basic=num(d.get('basic_amount_yuan'))
        if basic is None and '基本保险金额' in case['columns']:
            col=case['columns'].index('基本保险金额')
            printed={num(z[col])for z in case['rows']}
            if len(printed)==1:basic=printed.pop()
        if price is not None and not price and d.get('single_premium'):price=num(d.get('first_row_premium_yuan'))
        expected=rr[2]*(basic if rr[1]=='premium' else price)/base if rr and base and basic and price else None
        ref=price if rr and rr[1]=='premium'else basic
        rate_check=classify(expected,ref)
        if d.get('approximate_basic_amount'):rate_check='approximate_source'
        cols=[n for n,c in enumerate(case['columns']) if '现金价值' in c and '红利利益' not in c]
        benefit=basic if '基本保险金额' in scope['object']else price
        if scope is not None and not d.get('term') and d.get('pension_start_age') and '保至约定周岁' in read(JOB/f'blind-cash/{i}.metadata.json')['axis']:
            # When pension starts earlier, the cash axis still represents the contract end age.
            duration=re.search(r'本合同的保险期间自.{0,32}至被保险人年满(\d+)周岁',tidy(''.join(p['raw_text'] for p in grid(i,'terms')['pages'])))
            if duration:allowed={duration[1]}
        by_year=[]
        if len(cols)==1:
            for row in case['rows']:
                year=str(row[0]).split('/')[0]
                line=locate(prices[(*attrs,year)])
                src=num(row[cols[0]])
                calculated=line[1]*benefit/Decimal(unit) if line and unit and benefit else None
                probe=line[1]*price/1000 if line and not unit and price else None
                by_year.append(dict(year=year,source=line,calculated=calculated,printed=src,status=classify(calculated,src),
                                    unapproved_per_1000_premium=probe,hypothetical_check=classify(probe,src) if probe is not None else None))
        out.append(dict(page=case['page'],case=case['case'],conditions=d,rate=rr,priced=expected,stated=ref,rate_check=rate_check,
                        cash=by_year,cash_counts=Counter(a['status']for a in by_year)))
    return out
if __name__=='__main__':
    metadata=[];controls=Counter()
    for i in IDS:
        a=capture(i);metadata.append(a)
        r=trial(i)
        counts=Counter(z['status'] for part in r for z in part['cash'])
        rates=Counter(part['rate_check'] for part in r)
        controls.update(counts)
        write(JOB/f'cross-doc/{i}.json',r)
        if counts.get('diff') or rates.get('diff') or not a['name_match'] or not all(a['attachments'].values()):print(i,counts,rates,a['name_match'],a['attachments'])
    write(JOB/'bindings.json',metadata)
    print(controls)

