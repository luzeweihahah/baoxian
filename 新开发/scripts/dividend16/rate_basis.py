"""Extract a product-wide display basis from the sealed material, never a trial result."""
from decimal import Decimal as D
from pathlib import Path
import gzip, hashlib, json, re, unicodedata

HERE=Path(__file__).resolve().parent
DEV=HERE.parents[1]
CUT=DEV/'.runtime/codex-cutover-20261212'
OUT=DEV/'.runtime/product-annual-rate'
BASE=CUT/'release-10'
# Existing demonstration benchmarks, in percent. Never resolve ambiguous cases by proximity.
BENCHMARKS=(D('1.75'),D('2'))
def read(f):return json.loads(f.read_bytes())
def clean(s):return re.sub(r'\s+','',unicodedata.normalize('NFKC',s))
def inspect_pdf(path):
    import pypdfium2 as pdf
    found=[];support=[]
    with pdf.PdfDocument(path) as book:
        for n in range(len(book)):
            page=book[n];text=page.get_textpage()
            body=clean(text.get_text_bounded())
            text.close();page.close()
            for match in re.finditer('累积生息|累计生息',body):
                nearby=body[max(0,match.start()-24):match.end()+32]
                if any(k in nearby for k in ('红利留存','红利保留','红利领取','红利实现','红利累积利率','年复利方式','红利分配方式')):
                    support.append(dict(page=n+1,quote=nearby))
                    break
            for match in re.finditer(r'(?:红利累积利率|累积红利的累积利率)(?:假设)?为(?:年利率)?(\d+(?:\.\d+)?)%',body):
                found.append(dict(page=n+1,rate=float(match[1]),quote=match.group()))
    return found,support

def columns(headers):
    annual=[];closing=[]
    for key,raw in headers.items():
        label=clean(raw)
        if '保证' in label or '增额' in label or '交清' in label or '年度红利保险金额' in label:continue
        if '累积红利' in label:closing.append(key)
        elif re.search(r'(?:当年(?:度)?(?:末)?|周年|年度)(?:现金)?红利',label):annual.append(key)
    if len(annual)==len(closing)==1:return annual[0],closing[0]

def amount(x):
    if x is None:return None
    s=str(x).replace(',','').strip()
    return D(s) if re.fullmatch(r'\d+(?:\.\d+)?',s) else None

def tables(root,pid,meta):
    if 'source_id' in meta:
        p=root/'materials'/'candidates'/meta['source_id']/'brochure.semantics.json'
        for n,t in enumerate(read(p)):
            keys=columns(dict(enumerate(t['cols'])))
            if keys:
                flow,close=keys
                yield str(n),keys,{int(r[0]):(amount(r[flow]),amount(r[close]),t['page']) for r in t['rows']}
    else:
        with gzip.open(root/'published'/f'{pid}.json.gz','rt',encoding='utf8') as f:
            reg=json.load(f)['snapshot']['full_illustration_registration']
        specs={(s['case_id'],s['table_key']):s for s in reg['registration']['tables']}
        for t in reg['published_tables']:
            spec=specs[t['case_id'],t['table_key']]
            keys=columns({c['column_key']:''.join(c.get('headers') or [c['label']])
                          for c in spec['columns'] if c['category']=='non_guaranteed'})
            if keys:
                flow,close=keys
                rows={}
                for r in t['rows']:
                    f=r['cells'].get(flow,{})
                    b=r['cells'].get(close,{})
                    rows[r['policy_year']]=amount(f.get('amount')),amount(b.get('amount')),b.get('location',{}).get('page')
                yield t['case_id'],keys,rows

def infer(cases):
    # Only adjacent physical observations. A missing year must not be treated as zero.
    pairs=[];lower=D(0);upper=D(100);half=D('0.5')
    for case,keys,rows in cases:
        for year,(flow,balance,page) in sorted(rows.items()):
            prior=rows.get(year-1,(None,None,None))[1]
            if None in (prior,flow,balance) or prior<=half:continue
            if any(v!=v.to_integral_value() for v in (prior,flow,balance)):
                raise ValueError('需另核小数列精度')
            # Allow half a displayed yuan for each of the three independently rounded amounts.
            low=((balance-flow-1)/(prior+half)-1)*100
            high=((balance-flow+1)/(prior-half)-1)*100
            lower=max(lower,low);upper=min(upper,high)
            pairs.append(dict(case=case,page=page,year=year,columns=keys,prior=int(prior),flow=int(flow),balance=int(balance)))
    if not pairs:return dict(rateMode='unavailable',rate=None,pairs=[])
    fit=100*sum(D(p['prior'])*(p['balance']-p['flow']-p['prior']) for p in pairs)/sum(D(p['prior'])**2 for p in pairs)
    compatible=[v for v in BENCHMARKS if lower<=v<=upper]
    rate=compatible[0] if len(compatible)==1 else None
    if not compatible and lower<=fit<=upper and upper-lower<D('.01'):
        rounded=fit.quantize(D('.01'))
        if lower<=rounded<=upper:rate=rounded
    return dict(rateMode='implied' if rate is not None else 'unresolved',
                rate=float(rate) if rate is not None else None,fitPct=float(fit),lowPct=float(lower),
                highPct=float(upper),pairs=pairs)

def build():
    OUT.mkdir(exist_ok=True,parents=True)
    seal=read(BASE/'seal.json')
    manifest=read(BASE/'manifest.json')
    rows={}
    for item in read(BASE/'data/catalog.json'):
        pid=str(item['id'])
        if '分红型' not in item['name']:continue
        info=manifest['products'][pid]
        doc=next(x for x in read(BASE/f'data/{pid}.json')['documents'] if x['type']=='prospectus')
        path=BASE/'originals'/f"{doc['id']}.pdf"
        assert hashlib.sha256(path.read_bytes()).hexdigest()==doc['sha']==info['documents'][str(doc['id'])]
        for f in ([f"materials/candidates/{info['source_id']}/brochure.semantics.json"] if 'source_id' in info else [f'published/{pid}.json.gz']):
            assert hashlib.sha256((BASE/f).read_bytes()).hexdigest()==seal[f],f
        terms=next(x for x in read(BASE/f'data/{pid}.json')['documents'] if x['type']=='clause')
        term_path=BASE/f"originals/{terms['id']}.pdf"
        assert hashlib.sha256(term_path.read_bytes()).hexdigest()==terms['sha']==info['documents'][str(terms['id'])]
        explicit,book_support=inspect_pdf(path)
        _,term_support=inspect_pdf(term_path)
        if not book_support and not term_support:
            data=dict(rateMode='unsupported',rate=None)
        elif explicit:
            rates=set(x['rate'] for x in explicit)
            if len(rates)!=1:raise ValueError('多利率，须先区分适用条件 '+pid)
            data=dict(rateMode='disclosed',rate=explicit[0]['rate'],ratePage=explicit[0]['page'],quote=explicit[0]['quote'])
        else:data=infer(tables(BASE,pid,info))
        if data['rateMode']=='unavailable':data['rateMode']='assumption'
        rows[pid]=dict(data,brochureSupport=book_support,termsSupport=term_support,documentId=doc['id'],sha256=doc['sha'],product=item['name'])
        print(pid,data['rateMode'],data.get('rate'),len(data.get('pairs',[])),flush=True)
    (OUT/'evidence.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf8')
    selected={i:{k:r[k] for k in ('rateMode','rate','ratePage','documentId','sha256') if k in r}
              for i,r in rows.items() if r['rateMode']!='unsupported'}
    (OUT/'annual_rates.json').write_text(json.dumps(selected,ensure_ascii=False,indent=2),encoding='utf8')
if __name__=='__main__':build()
