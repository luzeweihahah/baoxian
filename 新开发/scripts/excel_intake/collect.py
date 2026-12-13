from common import *
import csv,shutil,concurrent.futures,time,random
from urllib.parse import urlsplit
import httpx
def index():
    maps={x['file']:x for x in read(aud/'workbook-product-matches.json')}
    cov=list(csv.DictReader((sup/'协会附件覆盖清单.csv').open(encoding='utf-8-sig')))
    blind=read(aud/'multi-native-blind-20261211/xintai/worker/excel-score.json')
    check(len(cov)==len(maps)==58,'inventory')
    check({p.name for p in desk.rglob('*.xls*') if not p.name.startswith('~$')}==set(maps),'desktop changed')
    result={}
    for c in cov:
        m=maps[c['Excel 文件']]
        check(sha(desk/m['file'])==m['workbook_sha256'],m['file'])
        if not c['本地附件'] or not c['协会记录 ID']: continue
        t=c['协会记录 ID']
        pid=str(m.get('product_id') or t)
        check(not m.get('termsno') or t==m['termsno'],pid)
        if pid in result:
            check(result[pid]['termsno']==t,pid)
            continue
        src=Path(c['本地附件'])
        page=src.parent/'source-page.html'
        txt=page.read_text(encoding='utf8',errors='replace')
        urls={}
        for kind,part,code in [('terms','03','TERMS'),('rate','04','RATE'),('cash','05','VALUE'),('brochure','06','EXPLAIN')]:
            names=set(re.findall(r'[a-f0-9-]{36}_'+code+r'\.PDF',txt,re.I))
            check(len(names)==1,(pid,kind,names))
            urls[kind]='https://www.iachina.cn/IC/tkk/'+part+'/'+names.pop()
        check(urls['cash'].lower()==c['协会 PDF'].lower() and sha(src)==c['PDF SHA256'],pid)
        dest=input_file(pid,'cash')
        dest.parent.mkdir(parents=True,exist_ok=True)
        if not dest.exists(): shutil.copyfile(src,dest)
        check(sha(dest)==c['PDF SHA256'],pid)
        if not (dest.parent/'disclosure.html').exists():shutil.copyfile(page,dest.parent/'disclosure.html')
        result[pid]=dict(id=pid,name=c['识别产品'],termsno=t,disclosure=c['协会详情页'],urls=urls,source_sha256=c['PDF SHA256'],pages=int(c['PDF 页数']))
        dump(prod(pid)/'cash.source.json',dict(sha256=c['PDF SHA256'],url=urls['cash'],bytes=dest.stat().st_size,status='ok',origin='verified_local'))
    check(len(result)==49,len(result))
    dump(out/'products.json',result)
    bindings=[]
    for c in cov:
        m=maps[c['Excel 文件']]
        pid=next((i for i,x in result.items() if x['termsno']==c['协会记录 ID']),None)
        status='unbound' if not pid else 'bound'
        if pid and any(w['workbook_sha256']==blind['workbook_sha256'] and w.get('termsno')==c['协会记录 ID'] for w in maps.values()) and m['workbook_sha256']!=blind['workbook_sha256']:status='excluded_by_user'
        bindings.append(dict(file=m['file'],sha256=m['workbook_sha256'],id=pid,status=status,note=c['说明']))
    dump(out/'workbooks.json',bindings)
    print(len(result),collections.Counter(b['status'] for b in bindings))
def fetch(pair):
    i,kind=pair
    f=input_file(i,kind)
    path=f.with_suffix('.source.json')
    link=records[i]['urls'][kind]
    if path.exists() and f.is_file() and read(path).get('sha256')==sha(f):return 'cached'
    attempts=[]
    for a in range(3):
        try:
            with client.stream('GET',link,headers={'Referer':records[i]['disclosure']}) as r:
                r.raise_for_status()
                check(urlsplit(str(r.url)).hostname=='www.iachina.cn','unexpected host')
                tmp=f.with_suffix('.part')
                with tmp.open('wb') as fp:
                    for c in r.iter_bytes(131072):
                        if fp.tell()==0: check(b'%PDF-' in c[:1024], 'not PDF')
                        fp.write(c)
                check(tmp.stat().st_size>500,'truncated')
                tmp.replace(f)
                dump(path,dict(url=link,sha256=sha(f),bytes=f.stat().st_size,status='ok',attempts=attempts))
                print(i,kind,f.stat().st_size)
                return 'downloaded'
        except Exception as e:
            attempts.append(str(e)[:170])
            if a<2:time.sleep(1.5*(a+1))
    print(i,kind,attempts[-1])
    dump(path,dict(status='error',url=link,attempts=attempts))
    return 'failed'
if __name__=='__main__':
    if not (out/'workbooks.json').exists():index()
    records=products()
    with httpx.Client(timeout=40,follow_redirects=False) as client, concurrent.futures.ThreadPoolExecutor(3) as pool:
        print(collections.Counter(pool.map(fetch,[(i,k) for i in records for k in ('terms','brochure','rate')])))

