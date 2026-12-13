"""Read-only workbook scoring after candidate freeze. Reuse workbook column maps as evaluation data only."""
from common import *
import csv, gc,traceback
from decimal import Decimal,InvalidOperation
from unicodedata import normalize
from collections import Counter,defaultdict
sys.path.insert(0,str(aud))
import compare_cash as c
# Format-specific mappings here describe Excel references, never used in PDF parsing.
def strict(value):
    raw=normalize('NFKC',str(value)).strip().replace('−','-') if value is not None else ''
    if raw in c.DASHES:return None
    if not re.fullmatch(r'[-+]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?',raw):
        raise InvalidOperation()
    return Decimal(raw.replace(',',''))
c.money=strict
def mappings(path,product):
    existing=(c.PICC|c.EXTRA).get(product)
    if existing:return existing
    for token,config in c.FILES.items():
        if token in path.name:
            if '步步高3.0' in path.name:
                return [(*config,'base'),('交清增额对应部分',4,(2,3,5,4,6,8),10000,'added')]
            return [(*config,105 if '长寿人生' in path.name else '终身')]
    book=c.CalamineWorkbook.from_path(str(path))
    for name in book.sheet_names:
        if name!='CV_SYS':continue
        sh=book.get_sheet_by_name(name)
        heads={str(s).lower():n+1+sh.start[1] for n,s in enumerate(next(iter(sh.iter_rows())))}
        if {'ppp','bp','age','gender','py','cv'}<=heads.keys():
            return [(name,2,tuple(heads[x] for x in ('bp','ppp','age','gender','py','cv')),None,'baseline')]
    raise ValueError('unidentified reference format')
def scoped(layout,fixed,has_term):
    out=defaultdict(list)
    flags=Counter()
    diagnostics=[]
    for t in layout['tables']:
        if 'section_scope' not in t:
            diagnostics.append([t['page'],t['table_id'],'missing_section_scope'])
            continue
        info={k:z['value']for k,z in t['section_scope'].items()}
        start=info.get('start_age') or info.get('term')
        anniversary=t['section_scope'].get('start_age',{}).get('policy_anniversary')
        term=c.dimension(start) if start and has_term and anniversary is None else fixed
        if term in (None,106) and fixed:term=fixed
        sex=c.gender(info['sex'])
        pay=c.dimension(info['payment'])
        flags['context_bound_segments']+=1
        for r,cells in enumerate(t['grid']):
            if r in t['header_rows']:continue
            y=int(cells[0][0])
            for col,(age,cell) in enumerate(zip(t['age_axis'],cells[1:],strict=True),1):
                raw=cell[0] if isinstance(cell,list) else None
                try:value=strict(raw)
                except InvalidOperation:
                    flags['unreadable_pdf_money']+=1
                    value=None
                scope=(age+anniversary if anniversary is not None else term,pay,age,sex,y)
                out[scope].append((value,t['page'],t['table_id'],r,col,raw))
    return out,flags,diagnostics
def age_columns(t):
    if not t.get('grid'):return False
    head=t['grid'][0]
    if len(head)<4 or not isinstance(head[0],list):return False
    title=c.clean(head[0][0])
    return ('投保年龄' in title and '保单年度' in title and
            all(isinstance(x,list) and re.match(str(j)+r'(?:\D|$)',c.clean(x[0])) for j,x in enumerate(head[1:4])))
def evaluate_pdf(layout,columns,portion,sheet,single_evidence):
    comp={'tai_base':'基本保险金额','tai_red':'红利保险金额'}.get(portion)
    if comp:
        layout={**layout,'tables':[t for t in layout['tables'] if comp+'现金价值表' in c.clean(c.preceding_text(t,layout['contexts']))]}
    if portion in ('base','added'):
        pages={p['page'] for p in layout['contexts'] if (('交清增额现金价值全表' if portion=='added' else '》现金价值全表') in c.clean(p['text']))}
        layout={**layout,'tables':[t for t in layout['tables'] if t['page'] in pages],'contexts':[t for t in layout['contexts']if t['page'] in pages]}
    term=portion
    if comp or portion=='baseline':term=105 if sheet=='CV_SYS' else '终身'
    if portion in ('base','added','age_matrix'):term='终身'
    basis=c.pdf_basis(layout)
    tables=layout['tables']
    if any(t.get('section_scope') for t in tables):
        found,flags,diag=scoped(layout,term,bool(columns[0]))
    elif any(c.identify_wide(t,Counter()) for t in tables[:3] if t.get('grid')):
        found,flags,diag=c.wide_observations(layout)
    elif any(age_columns(t) for t in tables[:3]):
        found,flags,diag=c.age_column_observations(layout,columns)
    else:
        default_pay=1 if single_evidence else None
        found,flags,diag=c.picc_observations(layout,term,(bool(columns[0]) and term is None) or type(term) is int and sheet!='CV_SYS',default_pay)
    if portion=='age_matrix':
        found={k:v for k,v in found.items()if k[1]==int(sheet[1:]) and k[3]==sheet[0]}
    if type(term)is int and sheet.rsplit('_',1)[-1] in ('男','女'):
        found={k:v for k,v in found.items() if k[0]==term and k[3]==sheet.rsplit('_',1)[-1]}
    return found,flags,diag,basis,term
def score(i,wb):
    f=prod(i)
    pin=read(f/'cash.parse.json')
    layout_path=f/'cash.layout.json.gz'
    check(pin['layout_gz_sha256']==sha(layout_path) and pin['source_sha256']==sha(f/'cash.pdf'),'changed')
    layout=read(layout_path)
    terms=read(f/'terms.layout.json.gz')
    single_evidence=[pg['page_number'] for pg in terms['pages']
                     if re.search(r'本合同的保险费(?:为)?一次性(?:支付|交清|缴清)',c.clean(pg['raw_text']))]
    path=desk/wb['file']
    check(sha(path)==wb['sha256'],'excel changed')
    product=products()[i]['name']
    detail=f/('excel-'+wb['sha256'][:12]+'.csv.gz')
    summary=[]
    with gzip.open(detail,'wt',encoding='utf-8-sig',compresslevel=2,newline='') as dest:
        w=csv.writer(dest)
        w.writerow(['工作表','部分','期间或起领年龄','缴费期间','投保年龄','性别','保单年度','状态','Excel金额','PDF原值','换算金额','差额','Excel单元格','PDF同键数','PDF页','表ID','行','列','PDF原文'])
        for sheet,first,cols,xbasis,portion in mappings(path,product):
            observed,flags,diag,basis,term=evaluate_pdf(layout,cols,portion,sheet,single_evidence)
            if portion=='age_matrix':expected,invalid,bad=c.age_matrix_reference(path,sheet)
            else:expected,invalid,bad=c.entry(path,sheet,first,cols,term)
            if sheet=='CV_SYS':
                adjusted=defaultdict(list)
                for k,v in expected.items():
                    adjusted[((105 if k[0]==105-k[2] else k[0]),*k[1:])].extend(v)
                expected=adjusted
            nominal=not basis or not xbasis
            ratio=Decimal(1) if nominal else Decimal(xbasis)/Decimal(basis)
            class Rows:
                def writerow(self,row):w.writerow([sheet,portion,*row])
            res=c.compare(expected,observed,ratio,Rows())
            sig=hashlib.sha256()
            for key in sorted(expected,key=str):
                sig.update(json.dumps([key,[str(t[0].normalize()) if t[0]!=None else None for t in expected[key]]],ensure_ascii=False).encode())
            res.update(sheet=sheet,component=portion,excel_basis=xbasis,pdf_basis=basis,terms_single_payment_pages=single_evidence,
                       nominal=nominal,reference_unreadable=invalid,invalid_examples=bad,structure=flags,
                       diagnostics=diag[:30],unmapped=len(diag),reference_digest=sig.hexdigest())
            summary.append(res)
            print(i,sheet,portion,res['counts'].get('exact',0),res['counts']['excel_numeric_keys'],res['counts']['pdf_numeric_keys'],nominal,len(diag))
            del expected,observed
    payload=dict(id=i,product=product,workbook=wb['file'],sha256=wb['sha256'],detail=detail.name,detail_sha256=sha(detail),
              source_sha256=pin['source_sha256'],layout_gz_sha256=pin['layout_gz_sha256'],sheets=summary)
    dump(f/('excel-'+wb['sha256'][:12]+'.json'),json.loads(json.dumps(payload,ensure_ascii=False,default=str)))
if __name__=='__main__':
    for w in read(out/'workbooks.json'):
        i=w['id']
        if w['status']!='bound' or (len(sys.argv)>1 and i not in sys.argv[1:]):continue
        if not (prod(i)/'cash.layout.json.gz').exists():continue
        if len(sys.argv)==1 and (prod(i)/('excel-'+w['sha256'][:12]+'.json')).exists():continue
        try:score(i,w)
        except Exception:print(i,traceback.format_exc()[-800:])
        gc.collect()

