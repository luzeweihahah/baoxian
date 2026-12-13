"""Serve one sealed review edition on loopback. No staging or persistence credentials."""
import hashlib
import hmac
import json
from pathlib import Path
import sys
import os
from fastapi import FastAPI, HTTPException, Request
from local_delivery import catalog_rows, search as search_catalog
from published_chat import bind_chat
from fastapi.responses import FileResponse, Response
import uvicorn

APP = Path(__file__).resolve().parent
ROOT = APP.parent
seal = (ROOT/'seal.json').read_bytes()
version = hashlib.sha256(seal).hexdigest()
if not hmac.compare_digest(version, sys.argv[1]):
    raise SystemExit('edition mismatch')
files = json.loads(seal)
for name, expected in files.items():
    with (ROOT/name).open('rb') as stream:
        if hashlib.file_digest(stream,'sha256').hexdigest() != expected:
            raise SystemExit('damaged component '+name)

import build
import live
from calculation import Calculation
from registered_snapshot import manifest, products
from dividend16.bridge import Adapter
from registered_rules import RegisteredRules

catalog = build.read(ROOT/'data/catalog.json')
token = os.environ.pop('PUBLISHED_CLIENT_TOKEN')
if len(token)<32 or set(map(int,products)) != {i['id'] for i in catalog}:
    raise SystemExit('invalid production configuration')
catalog = catalog_rows(catalog, products, ROOT.name, version)
directory = {row['id']:row for row in catalog}
calculations = Calculation(manifest['routing'], {
    'snapshot':RegisteredRules(), 'participating':Adapter(ROOT,products),
})
if calculations.providers.keys() != directory.keys():
    raise SystemExit('missing or unexpected calculator')
for pid, item in directory.items():
    item['delivery']['capabilities']['benefits'] = manifest['routing'][str(pid)]['benefits']

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
chat = bind_chat(app, directory, version)


@app.middleware('http')
async def boundary(request: Request, call_next):
    host = request.headers.get('host')
    if (host not in {f'{address}:{port}' for address in ('localhost','127.0.0.1') for port in ports}
            or request.headers.get('origin', 'http://'+host) != 'http://'+host
            or request.headers.get('sec-fetch-site') == 'cross-site'):
        return Response(status_code=403)
    authorized = hmac.compare_digest(request.headers.get('authorization','').encode(), ('Bearer '+token).encode())
    if not authorized:
        if request.url.path.startswith('/api/products'):
            return Response(status_code=401)
        if request.url.path != '/health' and not (ROOT.parent/f'accepted-{version}').is_file():
            return Response(status_code=503)
    if request.headers.get('x-product-edition',version)!=version:
        return Response(status_code=409)
    if request.method=='POST' and (request.headers.get('content-type','').split(';')[0]!='application/json'
            or not request.headers.get('content-length','').isdigit()
            or int(request.headers['content-length'])>16384):
        return Response(status_code=400)
    if request.url.path.startswith('/api/insurance/'):
        if not chat or not chat.identify(request):
            return Response(status_code=401)
        if request.method == 'POST' and request.headers.get('x-product-edition') != version:
            return Response('{"message":"请刷新页面后重新选择产品"}',status_code=409,media_type='application/json')
    response = await call_next(request)
    if chat and request.url.path in ('/', '/index.html','/insurance','/insurance/'):
        chat.ensure_browser(request,response)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Cache-Control']='no-store'
    response.headers['X-Product-Edition']=version
    return response


def reply(data):
    return Response(json.dumps(data,ensure_ascii=False,default=str,allow_nan=False,separators=(',',':')),
                    media_type='application/json')


def product(pid):
    if str(pid) not in products:
        raise HTTPException(404,'没有该产品的发布版本')
    return products[str(pid)]


@app.get('/health')
def health():
    return dict(status='ok',edition=version,products=len(products),read_only=True)


@app.get('/api/products')
def search(q: str=''):
    return search_catalog(catalog,q)


@app.get('/data/catalog.json')
def delivered_catalog():
    return catalog


@app.get('/api/products/{pid}')
def detail(pid:int):
    info = product(pid)
    record = build.read(ROOT/f'data/{pid}.json')
    record.pop('scenarios')
    return dict(**record, delivery=directory[pid]['delivery'], edition=info['edition'],release=info['release'],registration=info['registration'])


@app.get('/api/trial/{pid}/sources')
@app.get('/api/products/{pid}/evidence')
def evidence(pid:int, formula_id:int|None=None, offset:int=0, limit:int=10, page:int|None=None):
    return compute(pid,'evidence',dict(formula_id=formula_id,offset=offset,limit=limit,page=page))


@app.get('/api/trial/{pid}/options')
def trial_options(pid:int):
    return compute(pid,'options',{})


@app.get('/api/trial/{pid}/requirements')
@app.get('/api/products/{pid}/illustration/benefits/schema')
def benefit_schema(pid:int):
    return compute(pid,'requirements',{})


@app.post('/api/trial/{pid}/benefits')
def benefit_calculation(pid:int,args:dict):
    return compute(pid,'benefits',args)


def compute(pid,action,args):
    product(pid)
    try:
        return reply(calculations.request(pid,action,args))
    except (ValueError,TypeError,ArithmeticError) as exc:
        text=str(exc)
        reason=text if type(exc) is ValueError and len(text)<160 and any('一'<=c<='龥' for c in text) else '请检查本版的年龄、金额、交费与保障期间等适用条件。'
        return Response(json.dumps(dict(message=reason),ensure_ascii=False),status_code=422,media_type='application/json')


@app.post('/api/products/{pid}/illustration/{action}')
def projection(pid:int, action:str, args:dict):
    if action not in ('premium','years','trial','full','page','benefits'):
        raise HTTPException(404)
    return compute(pid,action,args)


@app.post('/api/trial/{pid}')
def trial(pid:int,args:dict):
    return compute(pid,'trial',args)


@app.post('/api/trial/{pid}/term')
def term(pid:int,args:dict):
    return compute(pid,'term',args)


@app.get('/{path:path}')
def asset(path:str):
    if path in ('insurance','insurance/'):
        path='index.html'
    if path in ('','index.html','style.css','app.js','product_chat.js','product_chat.css','product_tools.js'):
        return FileResponse(APP/(path or 'index.html'))
    if path in files and path.startswith(('data/','originals/')):
        return FileResponse(ROOT/path)
    raise HTTPException(404)


if __name__=='__main__':
    import socket
    ports=list(map(int,sys.argv[2:]))
    sockets=[]
    for port in ports:
        s=socket.socket()
        s.bind(('127.0.0.1',port))
        sockets.append(s)
    uvicorn.Server(uvicorn.Config(app,access_log=False,proxy_headers=False)).run(sockets=sockets)
