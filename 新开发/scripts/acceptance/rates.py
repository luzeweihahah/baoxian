"""Derive rate columns from native grid headers, surrounding titles and labelled column groups."""
from support import *
import statistics
def cell(c):
    return tidy(c[0]) if isinstance(c,list)else ''
digits={'三':3,'五':5,'六':6,'十':10,'十五':15,'二十':20,'一':1}
def body_start(t):
    g=t['grid']
    if '保险期间' in cell(g[0][0]) and any('保单年度' in cell(q)for q in g[0]):return 1
    for j,row in enumerate(g):
        if re.fullmatch(r'\d{1,3}(?:\(须出生.*\))?',cell(row[0])) and any(re.fullmatch('[0-9,.]+',cell(x))for x in row[1:]):return j
    raise ValueError('no body')
def tiers(t,d):
    width=t['column_count']
    header=[[]for j in range(width)];titles=[]
    for row in t['grid'][:d]:
        for j,entry in enumerate(row):
            s=cell(entry)
            if not s:continue
            if entry[2]==width:titles.append(s);continue
            for col in range(j,j+entry[2]):header[col].append(s)
    return header,titles
def outside(x,t):
    out=[]
    for c in x['contexts']:
        if c['page']!=t['page']:continue
        if c.get('relations') and not any(r['table_id']==t['table_id'] for r in c['relations']):continue
        out.append(c)
    return out
def extend_blank_columns(i,t,prior,headers):
    import pdfplumber
    with pdfplumber.open(ORIG/i/'rate.pdf')as pdf:
        p=pdf.pages[t['page']-1]
        xs=prior['x_edges']
        _,top,_,end=t['bbox']
        check(len(xs)==len(headers)+1 and all(abs(a-b)<3 for a,b in zip(xs[2:],t['x_edges'][2:])),'column edges shifted')
        check(any(abs(e['x0']-xs[-1])<3 and e['top']<top+3 and e['bottom']>=end-2 for e in p.vertical_edges),'no printed edge')
        cells=p.extract_words(x_tolerance=1,y_tolerance=1)
        for j in range(t['column_count'],len(headers)):
            above=''.join(c['text'] for c in cells if xs[j]<(c['x0']+c['x1'])/2<xs[j+1] and top-30<c['top']<top)
            check(tidy(headers[j][-1])in tidy(above),('no header',j,above))
        check(not any(ch['text'].strip() and xs[t['column_count']]<(ch['x0']+ch['x1'])/2<xs[-1]
                      and top<(ch['top']+ch['bottom'])/2<end for ch in p.chars),'nonempty omitted column')
        return xs
def stacked(h,t,ctx):
    # Stacked header lines separated from the cell grid by the extraction engine.
    flat=[(a,(c['bbox'][0]+c['bbox'][2])/2,c['bbox'][1]+(z+.5)*(c['bbox'][3]-c['bbox'][1])/len(lines))
             for c in ctx for lines in [c['text'].splitlines()] for z,a in enumerate(map(tidy,lines))]
    if not any(z[0]=='保险期间' for z in flat) or not any(z[0]=='交费期间' for z in flat):return
    tiers=[]
    for title in ('交费期间','保险期间'):
        y=next(q[2]for q in flat if q[0]==title)
        values=sorted((x,s) for s,x,cy in flat if abs(cy-y)<3 and re.fullmatch(r'\d+年',s))
        if not values:raise ValueError('orphan group header')
        tiers.append(values)
    xs=t['x_edges']
    # First assign each leaf to its printed period center, then group periods by pay center.
    for j in range(1,len(h)):
        x=(xs[j]+xs[j+1])/2
        w,term=min(tiers[1],key=lambda k:abs(k[0]-x))
        _,pay=min(tiers[0],key=lambda k:abs(k[0]-w))
        h[j]=[pay+'交','保险期间'+term]+h[j]
def details(col,rows,notes,default_period,assume_single):
    sex=next((a[0]for a in col if a in ('男','女','男性','女性')),'?')
    if sex=='?':
        sexes=set(re.findall(r'([男女])性',notes))
        if len(sexes)==1:sex=next(iter(sexes))
    pay='1' if assume_single else '?'
    period=default_period
    for n,v in enumerate(col):
        title=rows[n] if n<len(rows) else ''
        if re.search(r'一次|趸',v):pay='1'
        if (m:=re.search(r'(\d+|[一二三四五六七八九十]+)年[交缴]',v)):pay=str(digits.get(m[1],m[1]))
        if (m:=re.search(r'保险期间:?(\d+)年',v)):period=m[1]
        if (m:=re.fullmatch(r'(\d+)周岁',v)):period=m[1]
        if (m:=re.fullmatch(r'(\d+)年',v)):
            if '保险期间'in title:period=m[1]
            elif '交费' in title or '缴费' in title or any('交费'in z for z in rows):pay=m[1]
        if '终身' in v:period='终身'
    return sex,pay,period
def extract(i):
    l=grid(i,'rate')
    old=read(raw(i)/'rate.axes.json')
    original=grid(i,'terms')
    contract=tidy(''.join(z['raw_text']for z in original['pages']))
    single=bool(re.search('本合同的保险费(?:在投保时由您)?一次性(?:交纳|支付)',contract))
    issues=[];counts=Counter();previous=None
    output=JOB/'rate-revision'/i
    output.mkdir(exist_ok=True,parents=True)
    file=output/'rate.rows.tsv.gz';meta=[]
    heading='|'.join(tidy(z['text']) for z in l['contexts'] if z['page']==1)
    lifetime=bool(re.search('终身(?:寿险|护理保险).*?(?:金额表|费率表)',heading))
    with gzip.open(file,'wt',encoding='utf8',compresslevel=1,newline='')as stream:
        for j,t in enumerate(l['tables']):
            g=t['grid'];n=t['column_count'];d=body_start(t)
            h,titles=tiers(t,d); ctx=outside(l,t)
            notes='|'.join([tidy(c['text'])for c in ctx]+titles)
            if not d:
                # Pre-existing geometric link is independently verified on this pass.
                link=old['tables'][j]
                check(link['table_id']==t['table_id'] and not link['checks'] and previous and link['inherited_from']==previous['id'],(i,j,'unlinked continuation'))
                if n<len(previous['header']):
                    oldn=n
                    xs=extend_blank_columns(i,t,previous,previous['header'])
                    n=len(previous['header'])
                    for rr in g:rr.extend([None]*(n-oldn))
                    t['x_edges']=xs
                    t['column_count']=n
                    t['bbox'][0]=xs[0]
                    t['bbox'][2]=xs[-1]
                    counts['recovered_blank_positions']+=len(g)*(n-oldn)
                h=previous['header'][:n]
            stacked(h,t,ctx)
            if '健康加费' in notes:kind=re.search(r'健康加费\([^)]*\)',notes)[0]
            elif '交清增额费率表' in notes:kind='paidup'
            elif re.search(r'元基本保险金额对应的(?:一次性|保险费|年交)',notes):kind='premium'
            elif '基本保险金额' in notes or '基本保额' in notes:kind='basic'
            else:kind=previous['kind'] if previous else '?'
            if '终身' in notes or lifetime:term='终身'
            elif previous and not d:term=previous['period']
            elif previous and int(re.match(r'\d+',cell(g[d][0]))[0])>0:term=previous['period']
            else:term='-'
            if (m:=re.search(r'(?:起领年龄|保险期间):?(\d+)(?:周岁|年)',notes)):term=m[1]
            if (m:=re.search(r'保险期间:至被保险人年满(\d+)周岁',notes)):term='至'+m[1]+'周岁'
            if '合同生效后的首个保单周年日' in notes:term='合同生效后的首个保单周年日'
            units=re.findall(r'([\d,]+|千|万|百)元',notes)
            factor=[{'千':'1000','万':'10000','百':'100'}.get(s,s.replace(',',''))for s in units]
            factor=sorted(set(z for z in factor if z in ('100','1000','10000')))
            if not factor and previous and previous['kind']==kind:factor=previous['basis']
            xs,ys=t['x_edges'],t['y_edges']
            check(len(xs)==n+1 and len(ys)==len(g)+1,(i,j,'bounds'))
            axes={0}|{q for q in range(1,n) if any('年龄' in x for x in h[q])}
            def emit(key,r,c):
                val=cell(g[r][c])
                if val and not re.fullmatch(r'(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?',val):
                    if val not in ('-','—','/','–'):issues.append(['unreadable',j,r,c,val])
                    counts['marker']+=1
                else:
                    val=val.replace(',','')
                    counts['amount' if val else 'blank']+=1
                x=(xs[c]+xs[c+1])/2;y=(ys[r]+ys[r+1])/2
                stream.write('\t'.join(map(str,[*key,val,t['page'],round(x,3),round(y,3),f'{j}:{r}:{c}']))+'\n')
            fields=[]
            if kind=='paidup':
                for r,row in enumerate(g[d:],d):
                    period,pay,age,sex=map(cell,row[:4])
                    for c in range(4,n):
                        yr=re.search(r'第(\d+)保单年度',h[c][0])[1]
                        emit((kind,sex,age,pay,period,yr),r,c)
            else:
                for c in range(n):
                    if c in axes:continue
                    axis=max(x for x in axes if x<c)
                    sex,pay,period=details(h[c],h[0],notes,term,single or '一次交清保险费' in notes)
                    fields.append([c,axis,sex,pay,period])
                    if '?' in (kind,sex,pay):issues.append(['unknown',j,c,kind,sex,pay,h[c]])
                    for r in range(d,len(g)):
                        v=cell(g[r][axis])
                        if not v and not cell(g[r][c]):continue
                        age=re.fullmatch(r'(\d+)(?:\(须出生.*\))?',v)
                        if not age:
                            issues.append(['invalid_axis',j,r,c,v]);continue
                        emit((kind,sex,age[1],pay,period,'-'),r,c)
            previous=dict(id=t['table_id'],page=t['page'],header=h,x_edges=xs,y_edges=ys,depth=d,notes=notes,fields=fields,kind=kind,period=term,basis=factor,parent=old['tables'][j].get('inherited_from'))
            meta.append(previous)
            t['header_rows']=list(range(d))
    write(output/'rate.revised.json.gz',l)
    write(output/'rate.metadata.json',dict(source=l['source_sha256'],digest=sha(file),counts=counts,issues=issues,segments=meta,document_title=heading[:200]))
    print(i,counts['amount'],counts['blank'],len(issues),str(issues[:1])[:90])
if __name__=='__main__':
    import traceback
    for i in sys.argv[1:] or IDS:
        try:extract(i)
        except Exception:print(i,traceback.format_exc()[-310:])
