"""Create hash-bound deterministic candidates only from captured PDFs. No workbook data."""
from common import *
import logging,gc,time,traceback
logging.disable(logging.WARNING)
import pypdfium2 as pdfium
def process(i,k):
    from baoxian_api.documents import _parse_numeric_layout,_parse_text_layout
    f=input_file(i,k)
    rec=read(f.with_suffix('.source.json'))
    h=sha(f)
    check(rec['sha256']==h,f)
    docid=int(h[:12],16)
    begin=time.time()
    with pdfium.PdfDocument(str(f)) as doc:
        pages=len(doc)
    fn=_parse_numeric_layout if k in ('rate','cash') else _parse_text_layout
    obj=fn(f.read_bytes(),docid,kinds[k],h)
    check(obj['source_sha256']==h and len(obj['pages'])==pages,'source/pages')
    dst=prod(i)/(k+'.layout.json.gz')
    dump(dst,obj)
    data=dict(product=i,kind=k,local_document_id=docid,source_sha256=h,layout_gz_sha256=sha(dst),
             status=obj.get('status'),pages=pages,tables=len(obj['tables']),grids=sum(bool(t.get('grid')) for t in obj['tables']),
             page_status=collections.Counter(p.get('status') for p in obj['pages']),
             seconds=round(time.time()-begin,1))
    dump(prod(i)/(k+'.parse.json'),data)
    return data
def run(todo):
    for i,k in todo:
        f=input_file(i,k)
        dest=prod(i)/(k+'.parse.json')
        if not f.exists() or not f.with_suffix('.source.json').exists():continue
        if dest.exists() and read(dest).get("layout_gz_sha256") and sha(prod(i)/(k+'.layout.json.gz'))==read(dest)['layout_gz_sha256']:continue
        try:
            print(i,k,'start',flush=True)
            rec=process(i,k)
            print(i,k,rec['status'],rec['pages'],rec['tables'],rec['seconds'],flush=True)
        except Exception as ex:
            print(i,k,repr(ex)[:140],flush=True)
            dump(dest,dict(product=i,kind=k,status='error',exception=type(ex).__name__,why=str(ex)[:220],trace=traceback.format_exc()[-1300:]))
        gc.collect()
if __name__=='__main__':
    args=sys.argv[1:]
    records=products()
    jobs=[(i,k)for k in args[0].split(',') for i in records if len(args)==1 or i in args[1:]]
    if args==['cash']:
        jobs=sorted(jobs,key=lambda x:-records[x[0]]['pages'])
    run(jobs)

