"""Restore ruled grids blurred by shadow rectangles and synthetic column separators."""
from common import *
from bisect import bisect_right
from statistics import median
import pdfplumber
from baoxian_api.independent_audit.labels import axis,compact,year,value
from baoxian_api.independent_audit.repair import _clusters
from baoxian_api.codex_checks import encode,digest
from annotate import annotate
def reconstruct(page,t,parent):
    x0,y0,x1,y1=t['bbox']
    rules=[e for e in page.rects if e['non_stroking_color'] in (0,0.0,(0,0,0)) and x0-10<=e['x0'] and e['x1']<=x1+10 and e['top']>=y0-95 and e['bottom']<=y1+6]
    v=[e for e in rules if 0<e['width']<1.3 and e['height']>=5]
    h=[e for e in rules if 0<e['height']<1.3 and e['width']>=8]
    xs=_clusters(e['x0']+e['width']/2 for e in v)
    ys=_clusters(e['top']+e['height']/2 for e in h)
    if len(xs)<5 or len(ys)<4 or abs(ys[-1]-y1)>6:return
    for a,b in zip(ys,ys[1:]):
        edges=_clusters(e['x0']+e['width']/2 for e in v if e['top']<(a+b)/2<e['bottom'])
        if len(edges)!=len(xs) or max(abs(a-b) for a,b in zip(edges,xs))>1.0:return
    buckets=collections.defaultdict(list)
    for ch in page.chars:
        x=(ch['x0']+ch['x1'])/2
        y=(ch['top']+ch['bottom'])/2
        if xs[0]<x<xs[-1] and ys[0]<y<ys[-1]:
            buckets[bisect_right(ys,y)-1,bisect_right(xs,x)-1].append(ch)
    def cell(r,c):
        chars=buckets[r,c]
        return ''.join(s['text'] for s in sorted(chars,key=lambda z:(round(z['top']/4),z['x0']))).strip()
    g=[[[cell(r,c),1,1] for c in range(len(xs)-1)]for r in range(len(ys)-1)]
    header=axis([compact(g[0][0][0])])=='year'
    if not header and not parent:return
    if any(year(row[0][0]) is None or any(value(i[0])[0] not in ('number','marker') for i in row[1:]) for row in g[int(header):]):return
    if not header:
        if parent['page']+1!=t['page'] or len(xs)!=len(parent['x_edges']) or any(abs(a-b)>1.0 for a,b in zip(xs,parent['x_edges'])):return
        if year(g[0][0][0])<=year(parent['grid'][-1][0][0]):return
    return dict(t,grid=g,header_rows=[0] if header else [],row_count=len(g),column_count=len(xs)-1,x_edges=xs,y_edges=ys,
             bbox=[xs[0],ys[0],xs[-1],ys[-1]],continuation_of=None if header else parent['table_id'],structure_status='complete')
def improve(x,pdf):
    parent=None
    with pdfplumber.open(pdf) as doc:
        for n,t in enumerate(x['tables']):
            if not t.get('grid') or t['row_count']<3 or t['column_count']<4:continue
            if not any(isinstance(r[0],list) and (axis([compact(r[0][0])])=='year' or year(r[0][0])!=None) for r in t['grid'][:4]) and not parent:continue
            fixed=reconstruct(doc.pages[t['page']-1],t,parent)
            if fixed:
                parent=x['tables'][n]=fixed
    a,notes=annotate(x)
    byid={t['table_id']:t for t in a['tables']}
    for t in a['tables']:
        if not t.get('header_rows') and t.get('continuation_of') and 'illustration_review' not in t:
            first=byid[t['continuation_of']]
            if 'illustration_review' not in first:continue
            t['illustration_review']=dict(column_header_paths=first['illustration_review']['column_header_paths'],
                row_axis=[[r[0][0]]for r in t['grid']],context=dict(scenario_lines=[],units=[]),
                inherited_context_from=first['table_id'],inherited_unit_from=first['table_id'],source_method='native_vector_continuation')
    return a,notes
def run(i):
    from baoxian_api.independent_audit.repair import revise
    folder=prod(i)
    body=gzip.decompress((folder/'brochure.layout.json.gz').read_bytes())
    a,notes=improve(json.loads(body),folder/'brochure.pdf')
    revision=revise((folder/'brochure.pdf').read_bytes(),encode(a))
    revision['annotated_input_sha256']=revision['input_sha256']
    revision['input_sha256']=digest(body)
    revision['annotation_evidence']=notes
    dump(folder/'brochure.v3.revision.json',revision)
    print(i,len(notes))
if __name__=='__main__':
    for i in products():
        p=prod(i)
        if (p/'visual-reference.json').exists():continue
        # Alternate extraction only if no year axis was annotated despite the presence of grids.
        previous=read(p/'brochure.v2.revision.json')
        if not previous['annotation_evidence'] and previous['tables']:run(i)
        else:dump(p/'brochure.v3.revision.json',previous)
