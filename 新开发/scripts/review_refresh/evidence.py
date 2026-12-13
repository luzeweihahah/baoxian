"""Rebind release-03 formula evidence offline. No service, database or publishing imports.
Run from 新开发 with .venv-python/Scripts/python.exe -X utf8 -B scripts/review_refresh/evidence.py
"""
from __future__ import annotations
from collections import Counter, defaultdict
from copy import deepcopy
from functools import lru_cache
import gzip
import hashlib
import json
from pathlib import Path
import re
import sys
import unicodedata

ROOT = Path(__file__).resolve().parents[2]
RUN = ROOT/'.runtime'
OUT = RUN/'review-refresh-31/evidence'
LINE = RUN/'lineage-review-20261212'
HAND = LINE/'handoff-31'
REL = RUN/'codex-cutover-20261212/release-03'
BATCH = ROOT/'verified-materials/batch50-20261212'
APP = ROOT/'apps/illustration-review'
ENGINE = RUN/'illustration-review/engine-7391c75630e41488b38e5fb4b30a3155ee33d418'
PIN = 'e84fb21c68d1f80f394c8970c2b52c5fab3c36fe76f6b1ccad9a5330c1aa9548'
FIRST = [17,214,215,220,264]


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def encode(obj):
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def digest(obj):
    return hashlib.sha256(encode(obj)).hexdigest()


def save(path,obj):
    tmp = path.with_suffix(path.suffix+'.tmp')
    tmp.write_bytes(gzip.compress(encode(obj),compresslevel=4,mtime=0) if path.suffix=='.gz'
                    else json.dumps(obj,ensure_ascii=False,indent=2).encode())
    tmp.replace(path)


def check(ok, *context):
    if not ok:
        raise ValueError(context)


def compact(t):
    return ''.join(t.split())


def registration(snapshot):
    return snapshot['full_illustration_registration']['registration']


def box(entry):
    return entry.get('bounding_box') or entry.get('bbox')


def entry_text(t,r):
    grid=t['grid']
    # The display preview uses an explicit list of ratio rows.
    rows=r.get('rows',[r['row']] if 'row' in r else range(len(grid)))
    return '\n'.join('　'.join(str(grid[i][j][0]) for j in
                       ([r['column']] if 'column' in r else range(len(grid[i])))
                       if isinstance(grid[i][j],list)) for i in rows)


class Layout:
    def __init__(self,path,d,expected):
        data=read(path)
        check(sha(path)==expected and data['source_sha256']==d['sha256'] and
              data['document_id']==d['id'] and data['schema']=='document-content-v1',path)
        self.id=d['id']
        self.source=dict(document_id=self.id,source_sha256=d['sha256'],
                         document_version_id=data['document_version_id'],
                         layout_key=path.relative_to(ROOT).as_posix(),layout_sha256=expected,
                         layout_version=data['schema'])
        self.semantic=data['layout_sha256']
        self.blocks={b['block_id']:b for b in data['blocks']}
        self.tables={t['table_id']:t for t in data['tables']}
        self.pages={p['page_number']:p for p in data['pages']}
        check(len(self.blocks)==len(data['blocks']) and len(self.tables)==len(data['tables']),path)
        self.previous={}

    def index_old(self,data):
        check(data['source_sha256']==self.source['source_sha256'],self.id)
        for typ,key in [('blocks','block_id'),('tables','table_id')]:
            self.previous.update({item[key]:item for item in data[typ]})

    def block(self,old,page,q):
        if old in self.blocks:
            b=self.blocks[old]
            check(b['page_number']==page and q in compact(b['raw_text']),old,page,q)
            return b
        candidates=[b for b in self.blocks.values() if b['page_number']==page and q in compact(b['raw_text'])]
        # Same-PDF geometry disambiguates identical snippets in distinct clauses or cases.
        original=self.previous.get(old)
        if original:
            check(original['page_number']==page and q in compact(original['raw_text']),old,q)
            exact=[b for b in candidates if box(original)==box(b)]
            if exact:
                candidates=exact
        check(len(candidates)==1,'block',old,page,q,len(candidates))
        return candidates[0]

    def table(self,ref,page,q):
        tid=ref['table_id']
        old=self.previous.get(tid)
        targets=[t for t in self.tables.values() if t['page']==page and t['grid']]
        if tid in self.tables:
            targets=[self.tables[tid]]
        if old:
            check(old['page']==page and q in compact(entry_text(old,ref)),'old cell',tid,page,q)
            near=[t for t in targets if box(old) and all(abs(x-y)<1 for x,y in zip(box(t),box(old),strict=True))]
            if near:
                targets=near
        options=[]
        for t in targets:
            if t['page']!=page:
                continue
            r=dict(ref,table_id=t['table_id'])
            extra=len(t['grid'])-len(old['grid']) if old else 0
            if extra and 'row' in ref and ref['row']>=len(t['header_rows'])-extra:
                r['row']+=extra
            elif extra and 'row' in ref:
                # A flattened header became a parent + child. Require the entire column's
                # disclosed values, including blanks, to agree before taking its leaf.
                col=ref['column']
                def column(tab):
                    return [compact(str(row[col][0])).replace(',','') if isinstance(row[col],list) else ''
                            for k,row in enumerate(tab['grid']) if k >= len(t['header_rows']) - (extra if tab is old else 0)]
                check(column(old)==column(t),'header data mismatch',tid,col)
                r['row']=max(x for x in t['header_rows'] if isinstance(t['grid'][x][col],list))
                options.append((r,t,entry_text(t,r)))
                continue
            try:
                text=entry_text(t,r)
            except IndexError:
                continue
            if unicodedata.normalize("NFKC",q) in unicodedata.normalize("NFKC",compact(text)):
                options.append((r,t,text))
        check(len(options)==1,'table',page,ref,q,len(options))
        return options[0]

    def locate(self,e):
        r=e['reference']
        page=e['page']
        q=compact(e['quote'])
        check(q and page in self.pages,'empty quote or bad page',page,r)
        if 'table_id' in r:
            ref,t,text=self.table(r,page,q)
            # Keep exact excerpt for a whole row. Registered cells need their literal text.
            return ref,t,(text if 'column' in r else e['quote'])
        if 'block_ids' in r:
            entries=[self.blocks[k] for k in r['block_ids']]
            check(all(b['page_number']==page for b in entries) and
                  q in compact(''.join(b['raw_text'] for b in entries)),'multi-line',r,page)
            return r,entries[0],e['quote']
        b=self.block(r['block_id'],page,q)
        return dict(block_id=b['block_id']),b,e['quote'] if e['quote'] in b['raw_text'] else b['raw_text']


def citation_source(layout):
    return {k:v for k,v in layout.source.items() if k!='document_version_id'}


def position(entry,ref,page):
    bbox=box(entry)
    if 'column' in ref and entry.get('x_edges') and entry.get('y_edges'):
        x,y=entry['x_edges'],entry['y_edges']
        i,j=ref['row'],ref['column']
        cell=entry['grid'][i][j]
        if len(y)>i+cell[1] and len(x)>j+cell[2]:
            bbox=[x[j],y[i],x[j+cell[2]],y[i+cell[1]]]
    check(bbox and bbox[0]<bbox[2] and bbox[1]<bbox[3],ref,bbox)
    return dict(page=page,location=dict(bbox=bbox),result_location=dict(bbox=bbox))


def adapter_refs(adapter):
    equivalence=adapter.get('cash_equivalence')
    if isinstance(equivalence,dict):
        yield from equivalence.get('evidence',[])
    if isinstance(equivalence,list):
        yield from equivalence
    yield from (adapter.get('standard_premium_equivalence') or {}).get('source',[])


def rebind(snapshot,layouts,report):
    pid=snapshot['product_id']
    reg=registration(snapshot)
    docs={a.id:a for a in layouts.values()}
    old_scope=snapshot['publication']['reading_scope']
    used=defaultdict(set)
    old_refs={}
    for f in snapshot['formulas']:
        for e,p in zip(f['evidence'],f['evidence_pages'],strict=True):
            check(p['reference']==e['reference'] and p['document_id']==e['document_id'] and
                  p['page_number']==e['page'],pid,f['id'])
            if 'entry' in p:
                item=p['entry']
                docs[e['document_id']].previous[item.get('block_id') or item['table_id']]=item
    for name,a in layouts.items():
        if name in reg['sources']:
            source=reg['sources'][name]
            check(all(source[k]==a.source[k] for k in ('document_id','document_version_id','source_sha256')),pid,name)
            source.update(a.source,layout_semantic_sha256=a.semantic,revision_review=None)
    stats=Counter()
    links={}
    def bind(e,kind,source=None):
        nonlocal stats
        a=source or docs[e['document_id']]
        if 'source_sha256' in e:
            check(e['source_sha256']==a.source['source_sha256'],pid,e['document_id'])
        ref,entry,text=a.locate(e)
        changed=ref!=e['reference'] or e['quote']!=text
        if not source:
            if 'input_byte_sha256' in e:
                e['input_byte_sha256']=a.source['layout_sha256']
                if 'layout_sha256' in e:
                    e['layout_sha256']=a.semantic
            else:
                e.update(citation_source(a))
            used[a.id].add(e['page'])
        info=dict(document_id=a.id,page=e['page'],reference=ref,quote=text,bbox=box(entry))
        if changed:
            info.update(old_reference=e['reference'],old_quote=e['quote'])
            stats['relocated']+=1
        stats[kind]+=1
        key=digest(info)
        if key not in links:
            links[key]=dict(number=len(links)+1,**info)
        e.update(reference=ref,quote=text)
        return entry,links[key]['number']

    # The preview renderer can read several blocks at once. The formal projector
    # resolves only individual blocks and cells. Preserve every part in order.
    groups={}
    for name,e in list(reg['evidence'].items()):
        if e['source_ref'] not in layouts:
            continue
        a=layouts[e['source_ref']]
        ref=e['reference']
        parts=[]
        if 'block_ids' in ref:
            parts=[(dict(block_id=b),a.blocks[b]['raw_text']) for b in ref['block_ids']]
        elif 'table_id' in ref and 'column' not in ref:
            t=a.tables[ref['table_id']]
            parts=[(dict(table_id=t['table_id'],row=i,column=j),cell[0])
                   for i,row in enumerate(t['grid']) for j,cell in enumerate(row)
                   if isinstance(cell,list) and cell[0].strip()]
        if parts:
            check(compact(e['quote'])==compact(''.join(q for _,q in parts)),pid,name,'preview excerpt')
            groups[name]=[]
            for i,(part,quote) in enumerate(parts):
                partkey=name if not i else f'{name}-part-{i+1}'
                groups[name].append(partkey)
                reg['evidence'][partkey]=dict(e,reference=part,quote=quote)
    report['preview_groups']=groups
    report['registration']={}
    for key,e in reg['evidence'].items():
        if e['source_ref'] in layouts:
            _,n=bind(e,'registration',layouts[e['source_ref']])
            report['registration'][key]=n
    formulas={f['id']:f for f in snapshot['formulas']}
    bykey={f['definition']['result_key']:f for f in formulas.values()}
    for f in formulas.values():
        old_refs[f['id']]=digest(f['evidence'])
    for adapter in reg['annual_adapters']:
        check(adapter['evidence']==bykey[adapter['result_key']]['evidence'],pid,'adapter',adapter['result_key'])
    joined_before={f['id']:f['source_text']=='\n'.join(e['quote'] for e in f['evidence']) for f in formulas.values()}
    from evidence_probes import clauses
    clauses(pid,snapshot,layouts['clause'],report)
    report['formulas']=[]
    for f in formulas.values():
        key=f['definition']['result_key']
        primary=next(e for e in f['evidence'] if e['role']=='primary')
        oldpos=f['source_position']
        joined=joined_before[f['id']]
        check(joined or f['source_text']==primary['quote'],pid,key,'source_text')
        pages=[]
        numbers=[]
        for e in f['evidence']:
            entry,n=bind(e,'formula')
            numbers.append(n)
            a=docs[e['document_id']]
            if e is primary:
                check(f['document_id']==a.id,key)
                f['source_position']=position(entry,e['reference'],e['page'])
            pages.append(dict(document_id=a.id,page_number=e['page'],layout_key=e['layout_key'],
                              reference=e['reference'],status='read',entry=entry,page=a.pages[e['page']]))
        f['source_text']='\n'.join(e['quote'] for e in f['evidence']) if joined else primary['quote']
        f['evidence_pages']=pages
        report['formulas'].append(dict(id=f['id'],result_key=key,old_position=oldpos,
             position=f['source_position'],primary=[n for e,n in zip(f['evidence'],numbers) if e['role']=='primary'],
             citations=numbers,definition_sha256=digest(f['definition']),branches=f['definition']['branches'],
             old_evidence_sha256=old_refs[f['id']],evidence_sha256=digest(f['evidence'])))
    # release-03 already applied product preview rules. The active registry, not
    # the stale publication copy, determines which version of the branches is used.
    for plan in snapshot['benefit_registry']['bindings']:
        f=formulas[plan['formula_id']]
        check(plan['definition_sha256']==digest(f['definition']) and
              plan['evidence_sha256']==old_refs[f['id']] and plan['branches']==f['definition']['branches'],pid,plan['result_key'])
        plan['evidence_sha256']=digest(f['evidence'])
    snapshot['publication']['registry']=deepcopy(snapshot['benefit_registry'])
    report['tree_reconciled']=[]
    for node in snapshot['tree']['nodes']:
        f=formulas[node['formula_id']]
        if node['definition']!=f['definition']:
            report['tree_reconciled'].append(node['formula_id'])
        node.update(definition=f['definition'],document_id=f['document_id'],evidence=f['evidence'],
                    dependencies=f['definition'].get('dependencies',node['dependencies']))
    report['adapters']=[]
    for adapter in reg['annual_adapters']:
        f=bykey[adapter['result_key']]
        adapter['evidence']=f['evidence']
        eq=adapter.get('cash_equivalence')
        if isinstance(eq,dict):
            # Some release adapters contain a page plus an English scope only.
            # Keep the interpretation separate from the literal supporting clauses.
            a=docs[eq['document_id']]
            lines={20:[42,46,47],23:[5,6,7],115:[2,3],164:[2,3,4],
                   215:[360,361,363,364,365,366],217:[1,20,21],315:[2,3],363:[18]}[pid]
            selected=[b for b in a.blocks.values() if b['page_number']==eq['page'] and b['reading_order'] in lines]
            check(len(selected)==len(lines) and '现金价值' in ''.join(b['raw_text'] for b in selected),pid,'cash')
            eq['evidence']=[dict(page=eq['page'],document_id=a.id,reference=dict(block_id=b['block_id']),
                                 quote=b['raw_text']) for b in selected]
        ids=[bind(e,'equivalence',layouts.get(e.get('source_ref')))[1] for e in adapter_refs(adapter)]
        report['adapters'].append(dict(result_key=adapter['result_key'],formula_id=f['id'],metric=adapter['metric'],
                                       facts=adapter['facts'],equivalence=ids))
    snapshot['illustration_adapters']=reg['annual_adapters']
    for did,pages in used.items():
        previous=old_scope.get(str(did),{})
        old_scope[str(did)]=dict(docs[did].source,pages=sorted(pages | set(previous.get('pages',[]))),complete=False)
    report.update(counts=dict(stats),links=list(links.values()))


def projection(s):
    """Exclude mutable tables, numeric bindings, historical receipts and non-text evidence."""
    r=registration(s)
    return dict(sources={k:v for k,v in r['sources'].items() if k in ('brochure','clause')},
                evidence={k:v for k,v in r['evidence'].items() if v['source_ref'] in ('brochure','clause')},
                formulas=s['formulas'],registry=s['benefit_registry'],scope=s['publication']['reading_scope'],
                publication_registry=s['publication']['registry'],nodes=s['tree']['nodes'],
                adapters=r['annual_adapters'],illustration_adapters=s['illustration_adapters'])


def apply(pid:int,snapshot:dict):
    """Apply only the audited projection to a release-03 snapshot in memory."""
    patch=json.loads(gzip.decompress((OUT/f'{pid}.map.json.gz').read_bytes()))
    check(pid==patch['pid']==snapshot['product_id'] and patch['manifest']==PIN and
          patch['edition']==snapshot['edition'],'wrong snapshot',pid)
    state=digest(projection(snapshot))
    if state==patch['after']:
        return
    check(state==patch['before'],'unexpected text inputs',pid)
    p=patch['projection']
    check(digest(p)==patch['after'],'projection integrity',pid)
    r=registration(snapshot)
    r['sources'].update(p['sources'])
    r['evidence'].update(p['evidence'])
    r['annual_adapters']=p['adapters']
    snapshot.update(formulas=p['formulas'],benefit_registry=p['registry'],
                    illustration_adapters=p['illustration_adapters'])
    snapshot['publication'].update(reading_scope=p['scope'],registry=p['publication_registry'])
    snapshot['tree']['nodes']=p['nodes']


@lru_cache(maxsize=1)
def paths():
    return read(OUT/'note_layouts.json')


@lru_cache(maxsize=4)
def loaded(pid,name):
    item=paths()[str(pid)][name]
    path=ROOT/item['layout_key']
    check(sha(path)==item['layout_sha256'],'layout drift',path)
    return read(path)


def note_layouts(product_id,document_id,digest):
    item=paths().get(str(product_id),{}).get('brochure',{})
    if (item.get('document_id'),item.get('source_sha256'))!=(document_id,digest):
        return []
    return [loaded(product_id,'brochure')]


@lru_cache(maxsize=4)
def notes(pid):
    return read(OUT/f'{pid}.notes.json')


def scoped_notes(product_id,table,publication):
    source=table['source_ref']
    ref=publication['sources'][source]
    check(note_layouts(product_id,ref['document_id'],ref['source_sha256']),'note version',product_id)
    groups=notes(product_id)
    if len(groups)>1:
        pages={cell['original']['location']['page'] for row in table['rows'] for cell in row['cells'].values()
               if (cell.get('original') or {}).get('source_ref')==source and
               ((cell.get('original') or {}).get('location') or {}).get('page')}
        for attr,field in [('case_id','case_ids'),('table_key','table_keys')]:
            if len(groups)>1 and table.get(attr):
                matches=[g for g in groups if table[attr] in g[field]]
                if matches:
                    groups=matches
        if len(groups)>1 and pages:
            groups=[g for g in groups if pages.intersection(g['table_pages'])]
    check(len(groups)==1,'ambiguous note source',product_id,table.get('case_id'),table.get('table_key'))
    return [dict(text=n['text'],page=n['page'],source_ref=source) for n in groups[0]['notes']]


def install():
    """In-process hooks for the offline candidate. No changes to the app or frozen engine."""
    import build,product17,product20
    if getattr(build,'_evidence31',False):
        return
    previous=build.footnote_text
    previous17=product17.read_layout
    previous20=product20.excerpts

    def text(pid,table,publication):
        source=publication.get('sources',{}).get(table.get('source_ref'),{})
        layout=paths().get(str(pid),{}).get('brochure',{})
        if layout and source.get('layout_sha256')==layout['layout_sha256']:
            return scoped_notes(pid,table,publication)
        return previous(pid,table,publication)

    def read17(document_id,digest):
        for name in ('brochure','clause'):
            item=paths()['17'][name]
            if (item['document_id'],item['layout_sha256'])==(document_id,digest):
                return loaded(17,name)
        return previous17(document_id,digest)

    def read20(layout_sha):
        if layout_sha==paths()['20']['brochure']['layout_sha256']:
            loaded(20,'brochure')
            return read(OUT/'20.excerpts.json')
        return previous20(layout_sha)

    build.note_layouts=note_layouts
    build.footnote_text=text
    product17.read_layout=read17
    product20.excerpts=read20
    build._evidence31=True


def inputs():
    check(sha(HAND/'manifest.json')==PIN,'handoff drift')
    manifest=read(HAND/'manifest.json')
    check(manifest['baseline']['release']=='release-03' and
          sha(REL/'seal.json')==manifest['baseline']['sha256'],'release drift')
    items={row['product_id']:row for row in manifest['products']}
    catalog=read(BATCH/'catalog.json')
    check(sha(BATCH/'files.sha256.json')==catalog['archive_index_sha256'],'index drift')
    index=read(BATCH/'files.sha256.json')
    docs={row['id']:row['documents'] for row in catalog['products']}
    lineage={row['id']:row for row in read(LINE/'release-03-lineage.json')['products']}
    checks={row['id']:row for row in read(LINE/'brochure-checks.json')['products']}
    check(len(items)==31 and items.keys()==lineage.keys()==checks.keys(),'scope')
    return items,docs,lineage,checks,index,read(REL/'seal.json')


def files(pid,items,docs,lineage,checks,index):
    row=items[pid]
    layouts={}
    for name,kind in [('brochure','prospectus'),('clause','clause')]:
        d=docs[pid][kind]
        trace=lineage[pid]['documents'][kind]
        check(sha(BATCH/d['pdf'])==d['sha256']==trace['source_sha256'] and d['id']==trace['id'],pid,kind)
        if kind=='prospectus':
            path=HAND/row['file']
            h=row['merged_sha256']
            check(h==checks[pid]['merged_sha256'] and checks[pid]['merged']['text_gate']=='pass'
                  and row['source_sha256']==d['sha256'] and row['document_id']==d['id'],pid,kind)
        else:
            path=BATCH/d['layout']
            h=index[d['layout']]['sha256']
            check(h==trace['batch_published_sha256'],pid,kind)
        layouts[name]=Layout(path,d,h)
    candidates=[*(REL/'citations').glob(f"*/layouts/{pid}-{row['document_id']}-*.json"),
                *LINE.glob(f'{pid}-registered.json')]
    old=next(p for p in candidates if sha(p)==row['previous_registration_layout_sha256'])
    layouts['brochure'].index_old(read(old))
    return layouts


def load_release(pid,seal):
    name=f'published/{pid}.json.gz'
    check(sha(REL/name)==seal[name],'snapshot drift',pid)
    with gzip.open(REL/name,'rb') as stream:
        s=json.load(stream)['snapshot']
    check(s['product_id']==pid,'snapshot',pid)
    del s['rates'],s['cash_values']
    return s


def inspect_bound(s,layouts):
    from baoxian_api.benefits import _official_source
    r=registration(s)
    pid=s['product_id']
    rules={f['id']:f for f in s['formulas']}
    docs={a.id:a for a in layouts.values()}
    for p in s['benefit_registry']['bindings']:
        _,issue=_official_source(pid,p,rules)
        check(not issue,pid,p['result_key'],issue)
        f=rules[p['formula_id']]
        for e,page in zip(f['evidence'],f['evidence_pages'],strict=True):
            a=docs[e['document_id']]
            ref=e['reference']
            entry=a.tables[ref['table_id']] if 'table_id' in ref else a.blocks[
                ref['block_id'] if 'block_id' in ref else ref['block_ids'][0]]
            check(page['entry']==entry and page['page']==a.pages[e['page']] and
                  all(e[k]==v for k,v in citation_source(a).items()),pid,f['id'],'evidence page')
            check(e['page'] in s['publication']['reading_scope'][str(a.id)]['pages'],pid,f['id'],'scope')
    for ad in s['illustration_adapters']:
        f=next(f for f in rules.values() if f['definition']['result_key']==ad['result_key'])
        check(ad['evidence']==f['evidence'] and (ad.get('definition_sha256')==digest(f['definition'])
            or f['definition']['adaptation_sha256'] in [ad.get('adaptation_sha256'),*ad.get('compatible_adaptations',[])]),
            pid,ad['result_key'],'adapter')
    for k,e in r['evidence'].items():
        if e['source_ref'] not in layouts:
            continue
        a=layouts[e['source_ref']]
        ref=e['reference']
        if 'table_id' in ref:
            text=entry_text(a.tables[ref['table_id']],ref)
        else:
            text=''.join(a.blocks[b]['raw_text'] for b in ref.get('block_ids',[ref.get('block_id')]))
        check(compact(e['quote']) in compact(text),pid,'unresolvable',k)
    return dict(official_sources=len(rules),annual_adapters=len(s['illustration_adapters']),
                evidence_pages=sum(len(f['evidence']) for f in rules.values()))


def build_one(pid,inputs_):
    from evidence_notes import note_groups
    items,docs,lineage,checks,index,seal=inputs_
    layouts=files(pid,items,docs,lineage,checks,index)
    s=load_release(pid,seal)
    r=registration(s)
    check(r['sources']['brochure']['layout_sha256']==items[pid]['previous_registration_layout_sha256'],pid)
    sources={k:dict(a.source,layout_semantic_sha256=a.semantic,pdf=docs[pid][
        'clause' if k=='clause' else 'prospectus']['pdf']) for k,a in layouts.items()}
    report=dict(pid=pid,manifest=PIN,snapshot=seal[f'published/{pid}.json.gz'],sources=sources,
        original_sources={k:v['layout_sha256'] for k,v in r['sources'].items()},
        original_formula_layouts={k:sorted({e['layout_sha256'] for f in s['formulas']
            for e in f['evidence'] if e['document_id']==a.id}) for k,a in layouts.items()},
        issues=[],notes=note_groups(pid,layouts['brochure'],r['tables']))
    before=digest(projection(s))
    original=deepcopy(projection(s))
    if pid==20:
        import product20
        excerpts=deepcopy(product20.excerpts(r['sources']['brochure']['layout_sha256']))
        # The preview ends this excerpt with a full stop where the source has a semicolon.
        excerpts['cash_sum']['quote']=excerpts['cash_sum']['quote'].removesuffix('。')
        for e in excerpts.values():
            layouts['brochure'].locate(e)
        save(OUT/'20.excerpts.json',excerpts)
    rebind(s,layouts,report)
    after=digest(projection(s))
    save(OUT/f'{pid}.notes.json',report['notes'])
    save(OUT/f'{pid}.map.json.gz',dict(pid=pid,edition=s['edition'],manifest=PIN,before=before,
                                       after=after,projection=projection(s)))
    # Independently round-trip the on-disk patch with the original evidence and tables.
    s.update(formulas=original['formulas'],benefit_registry=original['registry'],
             illustration_adapters=original['illustration_adapters'])
    s['publication'].update(reading_scope=original['scope'],registry=original['publication_registry'])
    s['tree']['nodes']=original['nodes']
    for keys in report['preview_groups'].values():
        for key in keys[1:]:
            del r['evidence'][key]
    r['evidence'].update(original['evidence'])
    r['sources'].update(original['sources'])
    r['annual_adapters']=original['adapters']
    apply(pid,s)
    apply(pid,s)
    check(digest(projection(s))==after,pid,'round trip')
    from evidence_probes import probes,operands
    operands(s,report)
    from evidence_check import projection_check
    report['tests']=inspect_bound(s,layouts)
    report['tests']['projection']=projection_check(pid,s,report,ROOT)
    report['probes']=probes(s,layouts)
    report['tests']['boundary_probes']=len(report['probes'])
    report['tests'].update(idempotent=True,formula_definitions_unchanged=True)
    for f,g in zip(original['formulas'],s['formulas'],strict=True):
        check(f['definition']==g['definition'],pid,f['id'])
    c=report['counts']
    impact={
        17:'按第2页身故年龄表及第4页增额规则核对，18岁和交费期边界验证通过。原多块登记拆成单块单格，显示层仍用完整引文。',
        20:'原预览的身故三条公式与树中旧定义不一致。按活跃给付登记同步树及第2、3、8页坐标。',
        23:'分开第7页累积生息与第9至10页交清增额说明，身故和增额分别补有效金额增幅与条款系数。',
        114:'条款第9页三处给付系数已逐格匹配年龄与男女列，coefficient 的 mapping-input-v1 单独保留。',
        165:'原公式仅引说明书。一般身故、基本保额、航空、轨道交通及全残补条款第2至3页，交通额外给付独立。',
        214:'案例2原表注误引第8页交清增额口径，改按第9页累积红利。案例1维持第8页。未据此补推利率。',
        215:'第7页单层旧引文拆到两层表头叶格。条款第2页特别领取日及第3页常规领取日独立复核，1.75%只用于生存给付。以第2页所交保费定义替代目录引文。',
        220:'第7至8页跨页表注已接，四种交费期均核对首领前、当日及下一年。未把生存给付比例用于红利累积。',
        264:'第7至8页与第9页表注分案，按到达年龄和交费期满日核对身故分支。',
        317:'身故公式补条款第4页分档系数，年度末说明同时核对布局字节及内部语义摘要。',
        360:'第5页增加两行表头，原第0行数据引用移动到第2行。保留第6页续注。',
        364:'第5页新增两层表头，原数据引用下移两行。仅基本责任口径，1.2倍在当前年度适配与列中均不可达。'
    }
    report['impact']=impact.get(pid,'相同原件内按页核对引文、公式及表注，未观察到由引文变更引起的金额表达式变化。')
    report['retained_limits']={
        162:'现价原件80处井号。',167:'现价原件2处井号。',
        217:'主险保证身故或现价缺项，护理年领与疾病终末期分别展示。',
        265:'红利缺年、增额责任绑定及累计取整仍待核。',
        363:'非保证现金缺年，累息与新条件独立事件金额未证。'
    }.get(pid)
    if pid==114:
        report['coefficient']=dict(source=r['sources']['coefficient'],artifact=s['coefficient_artifacts']['5']['source'],
                                   clause_evidence=[x for x in report['links'] if x['document_id']==layouts['clause'].id and
                                                    x['page']==9 and 'table_id' in x['reference']])
        check(report['coefficient']['source']['layout_version']=='mapping-input-v1' and
              report['coefficient']['source']['layout_sha256']==report['coefficient']['artifact']['layout_sha256'] and
              len(report['coefficient']['clause_evidence'])==3,pid,'coefficient')
    report['status']='pending' if report['issues'] else 'changed'
    report['summary']=(f"{len(s['formulas'])} 条公式，{c['formula']} 处公式引文，"
                       f"{c['registration']} 处文字布局登记证据，{c.get('relocated',0)} 处重定位或原文规范化。"
                       "给付分支和金额表达式未变，表注按合并说明书原页接入。")
    save(OUT/f'{pid}.json',report)
    return sources,{k:report[k] for k in ('pid','status','summary','issues','tests','counts')}


def main():
    sys.path[:0]=[str(APP),str(ENGINE)]
    OUT.mkdir(parents=True,exist_ok=True)
    data=inputs()
    maps={}
    results=[]
    for pid in FIRST+sorted(set(data[0])-set(FIRST)):
        maps[str(pid)],result=build_one(pid,data)
        results.append(result)
        print(pid,result['summary'],flush=True)
    save(OUT/'note_layouts.json',maps)
    from evidence_check import hooks
    tested=hooks(sys.modules[__name__])
    save(OUT/'summary.json',dict(manifest=PIN,products=results,hooks=tested,
         tests=dict(sum((Counter({k:v for k,v in r['tests'].items() if k!='projection'}) for r in results),Counter())),
         counts=dict(sum((Counter(r['counts']) for r in results),Counter()))))


if __name__=='__main__':
    main()
