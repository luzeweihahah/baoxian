"""Run from 新开发. Scan local source, sealed code and archive flags only."""
from pathlib import Path
from collections import Counter
import hashlib, json, ast, gzip
root=Path(__file__).resolve().parents[3]
def read(f):
    return json.loads(f.read_bytes())
dev=root/'apps/backend-python/baoxian_api'
cut=root/'.runtime/codex-cutover-20261212'
pin=read(cut/'active.json')
pub=cut/pin['release']
if hashlib.sha256((pub/'seal.json').read_bytes()).hexdigest()!=pin['sha256']:
    raise ValueError('Active release hash mismatch')
engine=next(pub.glob('engine-*/baoxian_api'))
def scan(path,suffixes=('.py',)):
    result={}
    for p in path.rglob('*'):
        if p.suffix in suffixes and p.is_file():
            b=p.read_bytes()
            result[p.relative_to(path).as_posix()]=(hashlib.sha256(b).hexdigest(),len(b.splitlines()))
    return result
def diff(a,b):
    shared=set(a)&set(b)
    different=[i for i in sorted(shared) if a[i]!=b[i]]
    return dict(source_files=len(a),sealed_files=len(b),shared=len(shared),same=len(shared)-len(different),
                source_only=sorted(set(a)-set(b)),sealed_only=sorted(set(b)-set(a)),different=different)
def tools(p):
    d={}
    for f in ast.walk(ast.parse(p.read_bytes())):
        if isinstance(f,(ast.FunctionDef,ast.AsyncFunctionDef)):
            for decorator in f.decorator_list:
                if isinstance(decorator,ast.Call) and ast.unparse(decorator.func).endswith('tool'):
                    d.setdefault(ast.unparse(decorator.func),[]).append(f.name)
    return d
def templates(p):
    return dict(templates=Counter(t['status'] for t in read(p/'formula_templates.json')['templates']),
                benefit_bindings=Counter(t['product_id'] for t in read(p/'benefit_bindings.json')['bindings']),
                settlements=len(read(p/'benefit_bindings.json')['settlements']))
out=dict(pin=pin,engine=engine.parent.name,python=diff(scan(dev),scan(engine)))
ext=('.py','.js','.css','.html')
out.update(app=diff(scan(root/'apps/illustration-review',ext),scan(pub/'app',ext)),
           tools=dict(source=tools(dev/'insurance_mcp.py'),sealed=tools(pub/'app/published_mcp.py')),
           catalogs=dict(source=templates(dev),sealed=templates(engine)))
out['python_inventory']={}
for p in [dev,engine,root/'apps/illustration-review',pub/'app',root/'scripts',root/'scripts/dividend16',
          root/'scripts/review_refresh',root/'scripts/ordinary33',root/'apps/backend-python/build/lib/baoxian_api']:
    a={i:n for i,(_,n) in scan(p).items() if not Path(i).name.startswith('test_')}
    out['python_inventory'][p.relative_to(root).as_posix()]=dict(files=len(a),lines=sum(a.values()))
cat=read(pub/'data/catalog.json')
counts=Counter()
products={}
for r in cat:
    item=read(pub/f'data/{r["id"]}.json')
    vals=Counter(scenarios=len(item['scenarios']),current=int(r['current']),partial=int(r['partial']),refreshed=int(r.get('refreshed',False)))
    for c in item['scenarios']:
        vals['tables']+=len(c['tables'])
        vals['guarantee_'+str(c.get('guarantee_status'))]+=1
        vals['publication_'+str(c.get('publication_status'))]+=1
        vals['pending_rows']+=len(c.get('pending',[]))
        vals['pending_cases']+=int(bool(c.get('pending')))
        for t in c['tables']:
            vals['marked_missing']+=t.get('missing',0)
            vals['gap_cells']+=sum(bool(v.get('gap')) for row in t['rows'] for v in row['cells'])
    vals['pending_products']=int(vals['pending_rows']>0)
    counts.update(vals)
    products[str(r['id'])]=dict(company=r['company'],**vals)
out['archive']=dict(aggregate=counts,companies=Counter(r['company'] for r in cat),products=products)
s=json.loads(gzip.decompress((pub/'published/215.json.gz').read_bytes()))['snapshot']
out['215_formulas']=[dict(id=f['id'],kind=f['definition']['kind'],status=f['review_status'],pages=len(f['evidence_pages']),read=all(i['status']=='read' for i in f['evidence_pages'])) for f in s['formulas']]
print(json.dumps(out,ensure_ascii=False,indent=2))

