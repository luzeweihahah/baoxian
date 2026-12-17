from support import *
from baoxian_api.documents import _parse_numeric_layout,_parse_text_layout
import gc,time
for k in sys.argv[1].split(','):
    for i in (sys.argv[2:] or IDS):
        doc=ORIG/i/(k+'.pdf')
        h=SOURCES[i,k]
        check(sha(doc)==h,(i,k))
        folder=cand(i)
        dest=folder/(k+'.layout.json.gz')
        if (folder/(k+'.parse.json')).exists() and dest.exists():continue
        try:
            start=time.time()
            old=read(raw(i)/(k+'.parse.json'))
            docid=old.get('local_document_id',int(h[:12],16))
            if k in ('terms','brochure'):a=_parse_text_layout(doc.read_bytes(),docid,k,h)
            else:a=_parse_numeric_layout(doc.read_bytes(),docid,{'rate':'premium_rate','cash':'cash_value'}[k],h)
            check(a['source_sha256']==h and len(a['pages'])==old['pages'],(k,i,'pages'))
            write(dest,a)
            earlier=read(raw(i)/dest.name)
            record=dict(source=h,candidate=sha(dest),same_layout=earlier==a,pages=len(a['pages']),tables=len(a['tables']),seconds=round(time.time()-start,1))
            print(k,i,record['same_layout'],record['seconds'])
            write(folder/(k+'.parse.json'),record)
            del a,earlier
        except Exception as e:print(k,i,'ERR',type(e).__name__,str(e)[:150])
        gc.collect()

