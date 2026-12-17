"""Loopback development preview only. No database, external requests or publication."""
from hashlib import file_digest
import json
import sys
from pathlib import Path
from fastapi import FastAPI,HTTPException,Request
from fastapi.responses import FileResponse,JSONResponse,Response
import uvicorn
from ordinary33.bridge import Candidate
from calculation import Calculation
from local_delivery import catalog_rows, search as search_catalog

ROOT=Path(__file__).resolve().parents[1]
PORT=int(sys.argv[1])
def read(f):return json.loads(f.read_bytes())
def digest(f):
    with f.open('rb') as stream:return file_digest(stream,'sha256').hexdigest()
fingerprint=digest(ROOT/'seal.json')
if fingerprint!=sys.argv[2]:raise RuntimeError('候选封装摘要已更改。')
for name,h in read(ROOT/'seal.json').items():
    if digest(ROOT/name)!=h:raise RuntimeError('封装文件有更新 '+name)
materials=ROOT.parent/'inputs'
records=read(ROOT/'inputs.json')['products']
pdf={}
for item in records.values():
    for file,h in item['assets'].items():
        if digest(materials/file)!=h:raise RuntimeError('同版输入摘要不符 '+file)
    for d in item['documents']:pdf[d['id']]=materials/d['path']
calc=Calculation(read(ROOT/'routing.json'), {'ordinary':Candidate(materials,records)})
catalog=catalog_rows(read(ROOT/'data/catalog.json'),records,ROOT.name,fingerprint,preview=True)
directory_by_id={str(item['id']):item['delivery'] for item in catalog}
app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)

@app.middleware('http')
async def boundary(request:Request,call_next):
    host=request.headers.get('host','')
    if host not in (f'127.0.0.1:{PORT}',f'localhost:{PORT}'):return Response(status_code=403)
    if request.headers.get('origin','http://'+host)!='http://'+host:return Response(status_code=403)
    if request.method=='POST':
        length=request.headers.get('content-length','')
        if not length.isdigit() or int(length)>16000 or request.headers.get('content-type','').split(';')[0]!='application/json':
            return Response(status_code=400)
    response=await call_next(request)
    response.headers['X-Candidate-Edition']=fingerprint
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Cache-Control']='no-store'
    return response

def known(i):
    if i not in records:raise HTTPException(404,'本轮候选无该产品')
def response(value):
    return Response(json.dumps(value,ensure_ascii=False,allow_nan=False,default=str,separators=(',',':')),media_type='application/json')
@app.get('/health')
def health():
    return dict(status='ok',candidate=fingerprint,products=len(catalog),read_only=True,
                independent_review='not_performed',published=False)
@app.get('/api/products')
def search(q:str=''):
    return search_catalog(catalog,q)
@app.get('/data/catalog.json')
def directory():return catalog
@app.get('/data/{i}.json')
def item(i:str):
    known(i)
    return FileResponse(ROOT/'data'/f'{i}.json')
@app.get('/api/products/{i}')
def detail(i:str):
    known(i)
    data=read(ROOT/'data'/f'{i}.json')
    data.pop('scenarios')
    return dict(data, delivery=directory_by_id[i])
@app.get('/api/trial/{i}/options')
def options(i:str):
    known(i)
    return response(calc.request(int(i),'options'))
@app.get('/originals/{doc}.pdf')
def original(doc:int):
    if doc not in pdf:raise HTTPException(404)
    return FileResponse(pdf[doc],media_type='application/pdf')
@app.post('/api/trial/{i}/term')
def term(i:str,args:dict):
    known(i)
    try:return response(calc.request(int(i),'term',args))
    except ValueError as e:return JSONResponse({'message':str(e)},status_code=422)
@app.post('/api/trial/{i}')
def trial(i:str,args:dict):
    known(i)
    try:return response(calc.request(int(i),'trial',args))
    except (ArithmeticError,ValueError,TypeError) as e:
        msg=str(e) if isinstance(e,ValueError) and any('一'<=c<='龥' for c in str(e)) else '请核对输入条件。'
        return JSONResponse({'message':msg},status_code=422)
@app.get('/api/trial/{i}/sources')
@app.get('/api/products/{i}/evidence')
def evidence(i:str,formula_id:int|None=None,offset:int=0,limit:int=10,page:int|None=None):
    known(i)
    try:return response(calc.request(int(i),'evidence',dict(formula_id=formula_id,offset=offset,limit=limit,page=page)))
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc

@app.post('/api/products/{i}/illustration/{action}')
def projection(i:str,action:str,args:dict):
    known(i)
    if action not in ('premium','years','full','trial','page'):raise HTTPException(404)
    try:return response(calc.request(int(i),action,args))
    except (ArithmeticError,ValueError,TypeError) as exc:raise HTTPException(422,'请核对候选投保条件与年度。') from exc

@app.get('/')
@app.get('/{file}')
def static(file:str='index.html'):
    if file not in ('index.html','app.js','style.css','product_tools.js'):raise HTTPException(404)
    return FileResponse(ROOT/'web'/file)
if __name__=='__main__':
    uvicorn.run(app,host='127.0.0.1',port=PORT,access_log=False,proxy_headers=False)
