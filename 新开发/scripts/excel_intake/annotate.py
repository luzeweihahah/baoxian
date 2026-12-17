"""Derived annotations from parser grid and adjacent page text only."""
from common import *
from baoxian_api.independent_audit.labels import compact,year,axis
from baoxian_api.independent_audit.candidate import _headers
from baoxian_api.independent_audit.repair import revise
from copy import deepcopy
def annotate(layout):
    data=deepcopy(layout)
    findings=[]
    prior=None
    for t in sorted(data['tables'],key=lambda t:(t['page'],t['bbox'][1])):
        g=t.get('grid')
        if not g or len(g)<2:continue
        width=t['column_count']
        header=next((i for i,r in enumerate(g[:7]) if isinstance(r[0],list) and axis([compact(r[0][0])])=='year'),None)
        if header is None:continue
        h=next((i for i in range(header+1,len(g)) if isinstance(g[i][0],list) and year(g[i][0][0]) is not None),None)
        if h is None:continue
        raw=[compact(r[0][0]) if isinstance(r[0],list) else '' for r in g[h:]]
        if not raw or any(year(x) is None for x in raw):continue
        try:paths=_headers(g[header:],h-header,width)
        except (ValueError,TypeError,IndexError):continue
        if not all(paths): continue
        title=[c[0] for row in g[:header] for c in row if isinstance(c,list)]
        if header:
            t['grid']=g[header:]
            t['y_edges']=t['y_edges'][header:]
            t['row_count']-=header
            t['bbox'][1]=t['y_edges'][0]
        t['header_rows']=list(range(h-header))
        info=dict(column_header_paths=paths,row_axis=[x.split('/') for x in raw],
                source_method='native_grid_axes',context={'scenario_lines':title,'units':[s for s in title if '单位' in s]})
        if raw[-1].endswith('及以上'):
            info['open_ended_row_axis']=dict(row_label=raw[-1],from_year=year(raw[-1]),inclusive=True)
            info['row_axis'][-1]=[str(year(raw[-1]))]
        if prior and prior['page']+1==t['page'] and paths==prior['illustration_review']['column_header_paths']:
            end=int(prior['illustration_review']['row_axis'][-1][0])
            if year(raw[0])==end+1:
                t['continuation_of']=prior['table_id']
        t['illustration_review']=info
        findings.append(dict(table=t['table_id'],header_rows=t['header_rows'],title=title,rows=len(raw)))
        prior=t
    return data,findings

def propose(i):
    f=prod(i)
    body=gzip.decompress((f/'brochure.layout.json.gz').read_bytes())
    a,notes=annotate(json.loads(body))
    from baoxian_api.codex_checks import encode,digest
    annotated=encode(a)
    r=revise((f/'brochure.pdf').read_bytes(),annotated)
    r['annotated_input_sha256']=r['input_sha256']
    r['input_sha256']=digest(body)
    r['annotation_evidence']=notes
    dump(f/'brochure.v2.revision.json',r)
    return len(notes)
if __name__=='__main__':
    import logging,gc
    logging.disable(logging.WARNING)
    for i in (sys.argv[1:] or products()):
        try:print(i,propose(i))
        except Exception as e:print(i,'error',type(e).__name__,str(e)[:170])
        gc.collect()

