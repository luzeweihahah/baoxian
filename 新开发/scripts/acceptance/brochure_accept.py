"""Cross-check raw-source review against actual final grids. No reparsing witness fields as candidate."""
from support import *
from copy import deepcopy
sys.path.insert(0,str(DEV/'skills/insurance-intake-audit/scripts'))
from keycheck import number
from baoxian_api.independent_audit.labels import facts
from baoxian_api.codex_checks import encode
def canonical(v):
    return tidy(str(v)).replace('被保险人终身','终身').replace('人民币元','元')
def candidate(i):
    img=(raw(i)/'brochure.visual.merged.json').exists()
    path=raw(i)/('brochure.visual.merged.json' if img else 'brochure.v3.merged.json')
    data=read(path)
    parse=read(cand(i)/'brochure.parse.json')
    check(parse['same_layout'] and data['source_sha256']==SOURCES[i,'brochure'],i)
    check(sha(path)==read(raw(i)/('brochure.visual.audit.json' if img else 'brochure.v3.audit.json'))['merged'],i)
    results=[];parents={};units={}
    for t in data['tables']:
        if 'illustration_review' not in t:continue
        rv=t['illustration_review'];h=len(t['header_rows'])
        rows=[[str(c[0])if isinstance(c,list)else ''for c in row]for row in t['grid'][h:]]
        ctx=rv['context']
        lines=ctx.get('scenario_lines',[])+ctx.get('units',[])
        text=tidy(''.join(lines))
        ff=facts(lines)
        attr=dict(single_premium=bool(re.search(r'一次(?:性)?(?:支付|交清|交纳)|趸[缴交]',text)))
        for key,label in [('age','age'),('sex','sex'),('payment_years','pay_years'),('start_age','pension_start_age'),('premium','stated_premium_yuan'),('insured','basic_amount_yuan'),('payout','dividend_option')]:
            if len(ff.get(key,[]))==1:attr[label]=ff[key][0]
        for name,pattern in [('term',r'保险期间[:为]*(至被保险人年满\d+周岁后的首个保单周年日止|(?:被保险人)?终身|\d+年)'),('plan',r'保障计划[:为]*(计划[一二三四五六])'),('pay_years',r'[,;]交(\d+)年'),('term',r'[,;]保(\d+年)'),('pension_frequency','(按年领取|按月领取)'),('dividend_option','(累积生息|现金领取)')]:
            m=re.search(pattern,text)
            if m:attr[name]=m[1]
        for name,pattern in [('basic_amount_yuan',r'基本保(?:险金)?额'),('stated_premium_yuan',r'(?:交|一次性|一次交清|趸交)?保险费')]:
            m=re.search(pattern+r'[:为约]*([\d,.]+)(万?)元',text)
            if m:
                attr[name]=format((Decimal(m[1].replace(',',''))*(10000 if m[2] else 1)).normalize(),'f')
        if 'basic_amount_yuan' in attr:attr['approximate_basic_amount']='约' in text and bool(re.search('基本保险金额[:为]*约',text))
        if t.get('continuation_of') in parents:
            attr=parents[t['continuation_of']].copy()
        else:
            premium=next((j for j,col in enumerate(rv['column_header_paths']) if '保险费' in ''.join(col)and '累计'not in ''.join(col)),None)
            if premium is not None:attr['first_row_premium_yuan']=rows[0][premium].replace(',','')
        parents[t['table_id']]=attr
        unit=ff.get('unit',[''])[0]
        if rv.get('inherited_unit_from'):
            source=rv['inherited_unit_from']
            check(source==t.get('continuation_of') and source in units and (not unit or unit==units[source]),'unit conflict')
            unit=units[source]
        units[t['table_id']]=unit
        results.append(dict(page=t['page'],rows=rows,cols=['/'.join(x)for x in rv['column_header_paths']],unit=unit,
                 conditions=attr,xs=t['x_edges'],ys=t['y_edges'][h:],source_method=rv.get('source_method'),table=t['table_id']))
    return results
def check_pair(src,dst):
    issues=[];a={};b={};counts=Counter()
    if len(src)!=len(dst):issues.append('segment_count')
    for at,ct in zip(src,dst):
        if ct['page']!=at['page']:issues.append('page')
        fr=lambda d:tuple(sorted((k,format(Decimal(v).normalize(),'f') if k.endswith('_yuan') else canonical(v))for k,v in d.items()if v is not None))
        if fr(at['dimensions'])!=fr(ct['conditions']):issues.append(['conditions',list(set(fr(at['dimensions']))^set(fr(ct['conditions'])))])
        if canonical(at['unit'])!=canonical(ct['unit']):issues.append('unit')
        if list(map(canonical,at['columns']))!=list(map(canonical,ct['cols'])):issues.append(['headings',[(a,b)for a,b in zip(at['columns'],ct['cols'])if canonical(a)!=canonical(b)][:5]])
        if len(at['rows'])!=len(ct['rows']):issues.append('row_count')
        for table,headers,scope,side in [(at,at['columns'],at['dimensions'],a),(ct,ct['cols'],ct['conditions'],b)]:
            case=(fr(scope),canonical(table['unit']))
            for r,row in enumerate(table['rows']):
                if len(row)!=len(headers):issues.append('width')
                for c,(name,val) in enumerate(zip(headers,row)):
                    key=case,canonical(row[0]),canonical(name)
                    if key in side:issues.append(['repeated',r,c])
                    try:parsed=number(str(val))
                    except ValueError:parsed=('label',canonical(val))
                    side[key]=(table['page'],r,c,parsed)
        for r,(left,right) in enumerate(zip(at['rows'],ct['rows'])):
            for c,(x,y) in enumerate(zip(left,right)):
                counts['slots']+=1
                try:ok=number(str(x))==number(str(y))
                except ValueError:ok=canonical(x)==canonical(y)
                if not ok:issues.append(['value',r,c,x,y])
                else:counts['same_position']+=1
                if at.get('cell_bboxes'):
                    x0,y0,x1,y1=at['cell_bboxes'][r][c]
                    if not(ct['xs'][c]<(x0+x1)/2<ct['xs'][c+1] and ct['ys'][r]<(y0+y1)/2<ct['ys'][r+1]):issues.append(['position',r,c])
                    else:counts['centers']+=1
    counts['equal_by_key']=sum(k in b and b[k]==v for k,v in a.items())
    if a!=b or not a or len(a)!=counts['slots']:issues.append('two_way')
    return dict(status='review'if issues else 'pass',issues=issues[:6],counts=counts)
def run():
    folder=JOB/'blind-text'
    mf=folder/'brochures-manifest.json'
    check(sha(mf)==read(JOB/'pins/brochures.json')['pin'],'pin')
    out=[]
    for f in read(mf)['evidence']:
        i=str(f['id'])
        check(f['sha256']==sha(folder/f['file'])and f['source_sha256']==SOURCES[i,'brochure'],i)
        a=read(folder/f['file'])['tables'];b=candidate(i)
        write(cand(i)/'brochure.semantics.json',b)
        report=check_pair(a,b)
        checks={}
        if report['status']=='pass':
            for why in ['age','value','removed','unit','columns','row']:
                altered=deepcopy(b)
                t=altered[0]
                if why=='age':t['conditions']['age']='129'
                if why=='value':t['rows'][0][-1]='123456789.12'
                if why=='removed':altered.pop()
                if why=='unit':t['unit']='万元'
                if why=='columns':t['cols'][-2:]=t['cols'][-2:][::-1]
                if why=='row':t['rows'].pop(0)
                checks[why]=check_pair(a,altered)['status']!='pass'
        out.append(dict(id=i,controls=checks,**report))
        if report['status']!='pass':print(i,str(report['issues'])[:240])
    print(len(out),Counter(z['status']for z in out))
    write(JOB/'brochure-result.json',out)
if __name__=='__main__':run()

