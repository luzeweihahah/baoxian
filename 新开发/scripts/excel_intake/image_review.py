"""Match a separate full-page visual reading to recognized cells and native image rules."""
from common import *
import numpy as np
import pypdfium2 as pdf
from baoxian_api.codex_ingestion import merge_revision
from baoxian_api.codex_checks import digest,encode
def runs(m):
    q=np.flatnonzero(m)
    return [int(round(np.mean(g))) for g in np.split(q,np.where(np.diff(q)>1)[0]+1) if len(g)]
def split_headers(columns):
    # A slash in the printed heading itself need not delimit semantic levels.
    groups=collections.Counter(s.split('/')[0] for s in columns if '/' in s)
    return [s.split('/',1) if groups[s.split('/')[0]]>1 else [s] for s in columns]
def inspect(f):
    v=read(f);p=f.parent
    source=p/'brochure.pdf'
    body=gzip.decompress((p/'brochure.layout.json.gz').read_bytes())
    original=json.loads(body)
    check(sha(source)==original['source_sha256'],'input changed')
    o=read(p/'ocr-v2-0.json')
    cols=split_headers(v['columns'])
    n,m=len(cols),len(v['rows'])
    check(o['page']==v['page'] and n==o['columns'] and m==o['rows']-len(o['estimated_header_rows']),'dimensions')
    with pdf.PdfDocument(str(source)) as d:
        pg=d[v['page']-1]
        img=max(pg.get_objects(filter=[pdf.raw.FPDF_PAGEOBJ_IMAGE]),key=lambda o:o.get_px_size()[0])
        a,b,c,e=img.get_bounds()
        h=pg.get_height()
        ink=np.array(img.get_bitmap(render=False).to_pil().convert('L'))<155
        xs=runs(ink.mean(axis=0)>.70)
        ys=runs(ink.mean(axis=1)>.70)
        check(len(xs)==n+1 and m+2<=len(ys)<=m+3,'native rules')
        top=ys[0]
        body_y=ys[-m-1:]
        depth=max(map(len,cols))
        header=[[None]*n for _ in range(depth)]
        j=0
        while j<n:
            if len(cols[j])==1:
                header[0][j]=[cols[j][0],depth,1]
                if depth==2:header[1][j]=-1
                j+=1
                continue
            k=j+1
            while k<n and cols[k][0]==cols[j][0]:k+=1
            check(k-j>=2,'parent span')
            header[0][j]=[cols[j][0],1,k-j]
            for q in range(j,k):
                if q>j:header[0][q]=-1
                header[1][q]=[cols[q][1],1,1]
            j=k
        head_y=[top]
        if depth==2:
            j=next(q for q,path in enumerate(cols)if len(path)>1)
            mask=ink[top+4:body_y[0]-3,xs[j]+2:xs[-1]-2].mean(axis=1)
            lines=runs(mask>.85)
            check(len(lines)==1,'header separator')
            head_y.append(top+4+lines[0])
        xs=[a+x/ink.shape[1]*(c-a) for x in xs]
        ys=[h-e+y/ink.shape[0]*(e-b)for y in head_y+body_y]
    check(len(set(v['columns']))==n and len(set(row[0] for row in v['rows']))==m,'nonunique')
    cells={(x['row'],x['column']):x for x in o['cells']}
    fixes=[]; rows=[]; max_d=0
    for r,line in enumerate(v['rows']):
        row=[]
        for j,expected in enumerate(line):
            rec=cells[r+len(o['estimated_header_rows']),j]
            max_d=max(max_d,max(abs(x-y) for x,y in zip([xs[j],ys[r+depth],xs[j+1],ys[r+1+depth]],rec['bbox'])))
            raw=[rec.get(key,[''])[0].strip().replace(',','') for key in ('ocr_rgb','ocr_binary')]
            # Only documented visual disagreements may be corrected. No blanket letter-to-digit substitution.
            if raw!=[str(expected)]*2:
                fixes.append(dict(year=line[0],column=cols[j],bbox=rec['bbox'],reads=raw,visual=expected))
                check(expected==0 and all(z in ('0','O') for z in raw),'new visual exception')
            row.append([str(expected),1,1])
        rows.append(row)
    check(max_d<=1.8,('cell displacement',max_d))
    check(all(r[1]-r[0]==v['rows'][0][1]-1 for r in v['rows']),'age progression')
    grid=header+rows
    tid=digest(encode([original['source_sha256'],v['page'],xs,ys]))
    declared=dict(source_method='pdf_visual_and_dual_raster_ocr',column_header_paths=cols,
                 context=dict(scenario_lines=[v['conditions']],units=['单位:'+v['unit']],column_header_paths=cols,
                              row_axis=cols[0][0],row_axis_values=[r[0] for r in v['rows']],columns=n,body_rows=m,
                              semantic_header_levels=depth,header_grid_rows=depth),
                 numeric_slots_verified=n*m)
    table=dict(table_id=tid,page=v['page'],row_count=m+depth,column_count=n,header_rows=list(range(depth)),grid=grid,
            bbox=[xs[0],ys[0],xs[-1],ys[-1]],x_edges=xs,y_edges=ys,continuation_of=None,
            structure_status='complete',illustration_review=declared)
    rev=dict(source_sha256=original['source_sha256'],input_sha256=digest(body),tables=original['tables']+[table],
             revision_issues=[],page_count=original['page_count'])
    merged=merge_revision(body,rev)
    (p/'brochure.visual.merged.json').write_bytes(merged)
    check([[int(z[0])for z in r] for r in read(p/'brochure.visual.merged.json')['tables'][-1]['grid'][depth:]]==v['rows'],'readback')
    result=dict(mode='visual_readback',page=v['page'],status='reviewed_visual',source=sha(source),visual=sha(f),ocr=sha(p/'ocr-v2-0.json'),
          merged=digest(merged),checked_positions=n*m,amounts=(n-2)*m,rows=m,columns=n,header_depth=depth,max_body_bbox_delta=max_d,
          corrections=fixes,not_independent_pixel_freeze=True)
    dump(p/'brochure.visual.audit.json',result)
    print(p.name,n*m,len(fixes),round(max_d,3))
for f in out.glob('products/*/visual-reference.json'):
    try:inspect(f)
    except Exception as e:print(f.parent.name,'review',repr(e)[:180])

