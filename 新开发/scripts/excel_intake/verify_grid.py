"""Read back cells with PDFium, independent of pdfminer's text and stage. Not a proof of semantics."""
from common import *
import pypdfium2 as pdf
from pypdfium2 import raw
from bisect import bisect_right
from decimal import Decimal
from unicodedata import normalize
import ctypes,logging,gc,time
logging.disable(logging.WARNING)
num=re.compile(r'[-+]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?')
def amount(s):
    a=normalize('NFKC',s).strip().replace('−','-')
    if num.fullmatch(a):return Decimal(a.replace(',',''))
    if not a:return ''
    if re.fullmatch(r'#+',a):return '#'
    return 'text'
def point(page,words=False):
    t=page.get_textpage()
    l,b,r,u=page.get_bbox()
    rot=page.get_rotation()
    box=raw.FPDFText_GetCharBox
    ucode=raw.FPDFText_GetUnicode
    left,right,bt,top=[ctypes.c_double() for _ in range(4)]
    by=ctypes.byref
    ref=(by(left),by(right),by(bt),by(top))
    pending=[]
    def group():
        if len(pending)>1 and num.fullmatch(''.join(r[2] for r in pending)):
            yield (sum(a for a,b,c in pending)/len(pending),sum(b for a,b,c in pending)/len(pending),''.join(c for _,_,c in pending))
        else:yield from pending
    oid=None
    for n in range(t.count_chars()):
        val=ucode(t,n)
        if words:
            current=ctypes.cast(raw.FPDFText_GetTextObject(t,n),ctypes.c_void_p).value
            if not current or oid!=current or val<=32 or chr(val).isspace():
                yield from group()
                pending=[]
            oid=current
        if val<=32:continue
        c=chr(val)
        if c.isspace() or not box(t,n,*ref):continue
        x=(left.value+right.value)*.5
        y=(bt.value+top.value)*.5
        if rot==0:a,d=x-l,u-y
        elif rot==90:a,d=y-b,x-l
        elif rot==180:a,d=r-x,y-b
        elif rot==270:a,d=u-y,r-x
        else:raise ValueError('rotation')
        if words:pending.append((a,d,c))
        else:yield a,d,c
    if pending:yield from group()
    t.close()
def run_page(page,tables,meta,words=False):
    counts=collections.Counter()
    cells=collections.defaultdict(list)
    rows=[]
    boxes=[]
    for j,t in enumerate(tables):
        if not t.get('grid'):
            counts['fragment']+=1
            continue
        xs,ys=t['x_edges'],t['y_edges']
        if len(xs)!=t['column_count']+1 or len(ys)!=t['row_count']+1 or any(b<=a for arr in (xs,ys) for a,b in zip(arr,arr[1:])):
            counts['invalid_geometry']+=1
            continue
        boxes.append((j,xs,ys))
    if not boxes:
        counts['no_grid_page']+=1
        return counts,[]
    if max(abs(page.get_width()-meta['width']),abs(page.get_height()-meta['height']))>1:counts['dimension_mismatch']+=1
    seen=set()
    for x,y,c in point(page,words):
        found=False
        for j,xs,ys in boxes:
            if x<xs[0] or x>=xs[-1] or y<ys[0] or y>=ys[-1]:continue
            a,b=bisect_right(xs,x)-1,bisect_right(ys,y)-1
            key=(j,round(x,2),round(y,2),c)
            if key in seen:
                counts['overprint']+=1
                found=True
                break
            seen.add(key)
            cells[j,b,a].append((x,c))
            found=True
        if not found and c.isdigit():counts['digits_outside']+=1
    for j,xs,ys in boxes:
        t=tables[j]
        for r,row in enumerate(t['grid']):
            for c,cell in enumerate(row):
                if cell==-1 or (isinstance(cell,list) and cell[1:]!=[1,1]):
                    counts['spanned']+=1
                    continue
                text=cell[0] if isinstance(cell,list) else ''
                target=amount(text)
                source=''.join(z[1] for z in sorted(cells.get((j,r,c),[])))
                rawval=amount(source)
                # An axis heading may overhang the first data column in a tight header.
                # Accept the age-zero label only with the full adjacent title and consecutive ages.
                if (words and r in t['header_rows'] and c==1 and target==0
                        and isinstance(row[0],list) and '投保年龄' in row[0][0]
                        and t.get('age_axis',[])[:3]==[0,1,2] and source.endswith('0')
                        and source[:-1] and row[0][0].endswith(source[:-1])
                        and ''.join(ch for ch in source if ch.isdigit())=='0'):
                    counts['overhanging_axis_title']+=1
                    counts['equal_numeric']+=1
                    continue
                if target=='text' and rawval=='text':
                    counts['text']+=1
                    continue
                if target==rawval:
                    counts['blank' if rawval=='' else 'source_missing' if rawval=='#' else 'equal_numeric']+=1
                elif target in ('text','') and rawval in ('text',''):
                    counts['text_or_empty']+=1
                else:
                    counts['disputed']+=1
                    rows.append([t['page'],t['table_id'],r,c,text,source])
    return counts,rows
def audit(i,k,words=False,rerun=False):
    f=input_file(i,k)
    rec=read(f.with_suffix('.parse.json'))
    g=f.with_suffix('.layout.json.gz')
    h=sha(f)
    check(h==rec['source_sha256'] and sha(g)==rec['layout_gz_sha256'],(i,k,'stale'))
    layout=read(g)
    fixes=[]
    for t in layout['tables']:
        if t['row_count']==1 and not t.get('y_edges') and t.get('continuation_of') and len(t['x_edges'])>1:
            import pdfplumber
            x0,x1=t['x_edges'][0],t['x_edges'][-1]
            a,b=t['bbox'][1],t['bbox'][3]
            with pdfplumber.open(f) as original:
                rules=[r['top'] for r in original.pages[t['page']-1].horizontal_edges if
                       r['x0']<x0+2 and r['x1']>x1-2 and a-6<r['top']<b+6]
            hi=[n for n in rules if n<a]
            lo=[n for n in rules if n>b]
            if hi and lo and max(hi)-min(hi)<1.5 and max(lo)-min(lo)<1.5:
                xs=t['x_edges']
                ys=[sum(hi)/len(hi),sum(lo)/len(lo)]
                fixes.append(dict(page=t['page'],table=t['table_id'],original_bbox=t['bbox'],full_width_rules=rules,bounds=ys))
                t.update(y_edges=ys,bbox=[xs[0],ys[0],xs[-1],ys[-1]])
    bypage=collections.defaultdict(list)
    for t in layout['tables']:bypage[t['page']].append(t)
    res=collections.Counter()
    perpage=[]
    evidence=f.with_suffix('.objects.disputes.jsonl.gz' if words else '.disputes.jsonl.gz')
    with pdf.PdfDocument(str(f)) as doc,gzip.open(evidence,'wt',encoding='utf8',compresslevel=2) as stream:
        check(len(doc)==len(layout['pages']),i)
        for n,m in enumerate(layout['pages']):
            check(m['page']==n+1,k)
            page=doc[n]
            cnt,diffs=run_page(page,bypage[n+1],m,words)
            page.close()
            for row in diffs:stream.write(json.dumps(row,ensure_ascii=False)+'\n')
            res.update(cnt)
            perpage.append(dict(page=n+1,**cnt))
    result=dict(kind=k,product=i,source_sha256=h,layout_sha256=sha(g),disputes_sha256=sha(evidence),counts=res,pages=perpage)
    result['method']='pdfium_text_object' if words else 'pdfium_glyph'
    if fixes:
        revised=f.with_suffix('.bounds.layout.json.gz')
        dump(revised,layout)
        result.update(boundary_repairs=fixes,bounds_layout_sha256=sha(revised))
    dump(f.with_suffix('.objects.grid-check.json' if words else '.grid-check.json'),result)
    print(i,k,res['equal_numeric'],res['disputed'],res['no_grid_page'],flush=True)
if __name__=='__main__':
    for k in sys.argv[1].split(','):
        words='--objects' in sys.argv
        for i in [a for a in sys.argv[2:] if not a.startswith('--')] or products():
            f=input_file(i,k)
            rec=f.with_suffix('.parse.json')
            prev=f.with_suffix('.grid-check.json')
            if not rec.exists() or not read(rec).get('layout_gz_sha256'):continue
            if words:
                if not prev.exists() or not read(prev)['counts'].get('disputed'):continue
                prev=f.with_suffix('.objects.grid-check.json')
            if '--rerun' not in sys.argv and prev.exists() and read(prev)['layout_sha256']==read(rec)['layout_gz_sha256']:continue
            try:audit(i,k,words)
            except Exception as ex:print(i,k,'error',repr(ex)[:120])
            gc.collect()

