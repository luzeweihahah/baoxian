from pathlib import Path
import json,sys,hashlib,os,re,gzip,collections
dev=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(dev/'apps/backend-python'))
aud=dev/'.runtime/cash-pdf-excel-audit-20261210'
sup=aud/'association-attachments-supplement-20261211'
out=dev/'verified-materials/excel-batch-20261212'
out.mkdir(exist_ok=True,parents=True)
desk=Path('C:/Users/zx/Desktop/要计算产品20250509')
def read(f):
    with (gzip.open(f,'rt',encoding='utf-8') if f.suffix=='.gz' else f.open('rt',encoding='utf-8-sig')) as inp:
        return json.load(inp)
def dump(f,x):
    f.parent.mkdir(exist_ok=True,parents=True)
    tmp=f.with_name(f.name+'.writing')
    with (gzip.open(tmp,'wt',encoding='utf-8',compresslevel=2) if f.suffix=='.gz' else tmp.open('w',encoding='utf-8')) as dest:
        json.dump(x,dest,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    tmp.replace(f)
def sha(f):
    with f.open('rb') as fp:return hashlib.file_digest(fp,'sha256').hexdigest()
def check(ok,reason):
    if not ok:raise ValueError(str(reason))
def products():
    return read(out/'products.json')
def prod(i):
    return out/'products'/str(i)
kinds={'cash':'cash_value','rate':'premium_rate','terms':'terms','brochure':'brochure'}
def input_file(i,kind):
    return prod(i)/(kind+'.pdf')

