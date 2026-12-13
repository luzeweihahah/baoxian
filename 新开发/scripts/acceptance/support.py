from pathlib import Path
import json,os,gzip,sys,hashlib,collections,re,logging
from unicodedata import normalize
from decimal import Decimal
from collections import Counter,defaultdict
DEV=Path(__file__).resolve().parents[2]
SRC=DEV/'verified-materials/excel-batch-20261212'
JOB=DEV/'verified-materials/acceptance-20261212'
ORIG=JOB/'originals'
sys.path[:0]=[str(DEV/'apps/backend-python'),str(DEV/'scripts/excel_intake')]
def check(v,m):
    if not v:raise ValueError(m)
def read(p):
    with (gzip.open(p,'rt',encoding='utf8') if p.name.endswith('.gz') else p.open(encoding='utf-8-sig')) as f:return json.load(f)
def write(p,x):
    p.parent.mkdir(exist_ok=True,parents=True)
    tmp=p.with_suffix(p.suffix+'.new')
    with (gzip.open(tmp,'wt',encoding='utf8',compresslevel=2) if p.name.endswith('.gz') else tmp.open('w',encoding='utf8')) as f:json.dump(x,f,ensure_ascii=False,default=str,allow_nan=False,separators=(',',':'))
    tmp.replace(p)
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def tidy(s):return ''.join(normalize('NFKC',s or '').split())
def raw(i):return SRC/'products'/i
def cand(i):
    d=JOB/'candidates'/i
    d.mkdir(parents=True,exist_ok=True)
    return d
check(sha(ORIG/'sources.json')=='cb227222174374221a7016917e6db7120177147bc787ca32584ed845503d64d5','inputs changed')
SOURCES={(r['id'],r['type']):r['sha256']for r in read(ORIG/'sources.json')}
IDS=sorted(set(k[0]for k in SOURCES))
logging.disable(logging.WARNING)
def grid(i,k):
    loc=cand(i)/(k+'.layout.json.gz')
    if not loc.exists():loc=raw(i)/(k+'.layout.json.gz')
    r=read(loc)
    check(r['source_sha256']==SOURCES[i,k],(i,k))
    return r

