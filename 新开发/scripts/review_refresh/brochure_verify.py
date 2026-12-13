"""Optional integration check once the evidence and numeric maps are ready."""
import gc
import gzip
import json
import sys

sys.dont_write_bytecode=True
from brochure import OUT,ROOT,SAVED,RUN,REL,HAND,ENGINE,FIR,apply,read,sha,dump,require,PRIORITY


def check(pid, catalog):
    import numeric
    import evidence
    from baoxian_api.full_illustration_runtime import project_registration,validate_registration
    with gzip.open(REL/f'published/{pid}.json.gz') as f:
        snap=json.load(f)['snapshot']
    numeric.apply(pid,snap)
    apply(pid,snap)
    evidence.apply(pid,snap)
    reg=snap[FIR]['registration']
    validate_registration(reg)
    bodies={}
    missing=[]
    for name,src in reg['sources'].items():
        p=ROOT/src['layout_key']
        if (pid,name)==(114,'coefficient'):
            p=OUT.parent/'coeff114/coefficient-layout.json'
        if not p.is_file():
            doc=next(v for v in catalog.values() if v['id']==src['document_id'])
            p=SAVED/doc['layout']
        if not p.is_file() or sha(p.read_bytes())!=src['layout_sha256']:
            missing.append(dict(name=name,layout_sha256=src['layout_sha256']))
            continue
        bodies[src['layout_key']]=p.read_bytes()
    require(reg['sources']['brochure']['layout_key'] in bodies,pid)
    layout=json.loads(bodies[reg['sources']['brochure']['layout_key']])
    raw={z['table_id']:z for z in layout['tables']}
    cells=0
    for pt in snap[FIR]['published_tables']:
        for row in pt['rows']:
            for k,cell in row['cells'].items():
                loc=cell['location']
                item=raw[loc['table_id']]
                require(item['page']==loc['page'] and item['grid'][loc['row']][loc['column']][0]==cell['raw'],(pid,k))
                cells+=1
    if not missing:
        result=project_registration(reg,bodies)
        require(result['published_tables']==snap[FIR]['published_tables'],pid)
    return dict(pid=pid,registration_valid=True,brochure_cells=cells,full_reprojection=not missing,
                unavailable_auxiliary_layouts=missing)


if __name__=='__main__':
    sys.path.insert(0,str(ROOT/'apps/illustration-review'))
    sys.path.insert(0,str(RUN/'illustration-review'/ENGINE))
    catalog={p['id']:p['documents'] for p in read(SAVED/'catalog.json')['products']}
    ids=list(dict.fromkeys([*PRIORITY,*(p['product_id'] for p in read(HAND/'manifest.json')['products'])]))
    gc.disable()
    reports=[]
    for pid in ids:
        reports.append(check(pid,catalog[pid]))
        gc.collect()
        print(pid,reports[-1]['full_reprojection'],flush=True)
    dump(OUT/'integration.json',dict(products=reports,total_cells=sum(p['brochure_cells'] for p in reports),
        full_reprojection=sum(p['full_reprojection'] for p in reports)))

