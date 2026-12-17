"""Recover the exact #114 numeric input locally, validate it and reproject the refreshed registration."""
from collections import Counter
from decimal import Decimal
import gzip
import hashlib
import json
from pathlib import Path
import sys

import pdfplumber
import evidence as ev

sys.path.insert(0,str(ev.ENGINE))
import brochure
import numeric
from baoxian_api.agent_runtime.numeric_tables import normalize_layout
from baoxian_api.clause_coefficients import dependency_issue, _lookup
from baoxian_api.numeric_contract import canonical_json, digest, validate_numeric_publication
from baoxian_api.full_illustration_runtime import project_registration
from baoxian_api.illustration_tools import FullConditions, full_illustration

OUT=ev.RUN/'review-refresh-31/coeff114'
FIX=ev.ENGINE/'tests/fixtures/clause-coefficients-114'
TARGET='1266467f113445c9e0c68998ffd13bed814e0589c8f42f3129e56f0c33e8060d'
FILE=OUT/'coefficient-layout.json'
check=ev.check


def read_fixture():
    provenance=ev.read(FIX/'provenance.json')
    check((provenance['product_id'],provenance['clause_document_id'],provenance['coefficient_document_page'])==(114,573,9),'fixture provenance')
    data={}
    for item in provenance['files']:
        raw=gzip.decompress((FIX/item['file']).read_bytes())
        check(len(raw)==item['original_bytes'] and digest(raw)==item['original_sha256'],item['file'])
        data[item['file'].removesuffix('.json.gz')]=raw
    return data


def layout_bytes():
    """The caller must index these bytes by the original coefficient layout_key."""
    body=FILE.read_bytes()
    check(digest(body)==TARGET,'coefficient byte drift')
    return body


def rectangle(table,i,j):
    x,y=table['x_edges'],table['y_edges']
    return [x[j],y[i],x[j+1],y[i+1]]


def page9(layout):
    table,=[t for t in layout['tables'] if t['page']==9]
    check((len(table['grid']),len(table['grid'][0]))==(41,15),'page 9 shape')
    return table


def verify_cells(snapshot,binding,gold,body,doc):
    pdf=ev.BATCH/doc['pdf']
    check(ev.sha(pdf)==doc['sha256']==gold['pdf_sha256'],'PDF')
    prior=ev.BATCH/'text-batch/publication/previous/573.json'
    check(gold['source_layout_byte_sha256']==ev.sha(prior),'independent reference layout')
    staged=ev.BATCH/doc['layout']
    numeric_table=page9(json.loads(body))
    old=ev.read(prior)
    new=ev.read(staged)
    for layout in (old,new):
        check(layout['source_sha256']==doc['sha256'] and layout['document_id']==573,'clause identity')
    tables=[numeric_table,page9(new),page9(old)]
    with pdfplumber.open(pdf,pages=[9]) as pdf_file:
        page,=pdf_file.pages
        table,=page.find_tables()
        native=table.extract()
        boxes=[r.cells for r in table.rows]
        check(page.page_number==9 and len(native)==41,'native page')
    counts=Counter()
    rows=[]
    keys=set()
    seen=set()
    delta=0
    flat=lambda t: ''.join((t or '').split())
    check(gold['coordinate_max_tolerance']=='.001pt','coordinate policy')
    for item in gold['cells']:
        src=item['source_ref']
        i,j=src['row'],src['column']
        check(src['page']==9 and src['document_id']==573 and src['source_sha256']==doc['sha256'],i,j)
        age=int(native[i][0])
        sex={'男性':'male','女性':'female'}[next(native[1][k] for k in range(j,0,-1) if native[1][k])]
        pay=flat(native[2][j])
        years=0 if pay=='一次性交付' else int(pay.removesuffix('年交'))
        expected=dict(age=age,sex=sex,payment_years=years,payment_mode='annual' if years else 'single',
                      coverage_end_age=75,coverage_years=75-age)
        key=tuple(expected.values())
        check(key not in keys and (i,j) not in seen,'duplicate',i,j)
        keys.add(key)
        seen.add((i,j))
        check(flat(native[0][0])=='保险期间至75周岁' and pay==item['payment_label'] and
              all(item[k]==v for k,v in expected.items()),'coordinates',i,j)
        value,receipt=_lookup(114,snapshot,binding,dict(issue_age=age,**expected))
        cell=receipt['original_cell']
        check(cell['page']==9 and cell['table_id']==numeric_table['table_id'] and
              (cell['row'],cell['column'])==(i,j) and receipt['coordinates']==expected and
              receipt['unit']=='1' and receipt['artifact_id']==binding['artifact_id'],'lookup location',i,j)
        check(all(receipt['source'][k]==v for k,v in binding['source'].items() if k!='document_version_id')
              and receipt['document_version_id']==binding['source']['document_version_id'],'lookup source',i,j)
        raw=native[i][j]
        check(raw==receipt['raw']==item['raw']==item['independent']['raw'] and
              all(t['grid'][i][j][0]==raw and t['grid'][i][0][0]==str(age) and
                  flat(t['grid'][2][j][0])==pay for t in tables),'exact printed cell',i,j)
        for bbox in [src['bbox'],item['independent']['bbox'],cell['bbox'],*(rectangle(t,i,j) for t in tables)]:
            delta=max(delta,max(abs(a-b) for a,b in zip(bbox,boxes[i][j],strict=True)))
        check(delta<=.001,'original bbox',i,j,delta)
        status=receipt['source_status']
        check(status==item['status'] and value==item['value'],'golden value',i,j)
        if raw:
            check(status=='value' and Decimal(raw)==Decimal(value) and item['independent']['glyph_count']>0,i,j)
        else:
            check(status=='blank' and value is None and item['independent']['glyph_count']==0 and
                  receipt['reason']=='clause_coefficient_blank','empty coefficient',i,j)
        counts[status]+=1
        rows.append(dict(**expected,source=cell,status=status,raw=raw,value=value))
    check(counts==dict(value=449,blank=83) and seen=={(i,j) for i in range(3,41) for j in range(1,15)},'coverage')
    ev.save(OUT/'cells.json.gz',rows)
    return dict(counts=dict(counts),total=len(rows),unique_keys=len(keys),page=9,
                max_bbox_delta_pt=delta,tolerance_pt=.001,
                table_ids=[t['table_id'] for t in tables],previous_clause_sha256=ev.sha(prior),
                staged_clause_sha256=ev.sha(staged),sample=[next(x for x in rows if x['status']==k) for k in ('value','blank')],
                cells_sha256=ev.sha(OUT/'cells.json.gz'))


def trials(snapshot,gold):
    results=[]
    for case in gold['cases']:
        raw,out=full_illustration(114,snapshot,FullConditions(**case['conditions']),None)
        check(out['guarantee_status']=='complete','guarantee',case['conditions'])
        tables=raw['publication_tables']['tables']
        check(len(tables)>0,'no table')
        for row,target in zip(raw['rows'],case['rows'],strict=True):
            check(row['policy_year']==target['policy_year'],'policy year')
            for metric,field in [('benefit','maturity_benefit'),('cumulative_benefit','cumulative_benefit')]:
                check(Decimal(row['guaranteed'][metric]['amount'])==Decimal(target[field]),target,metric)
        for table in tables:
            col,=[c['column_key'] for c in table['columns'] if c['label']=='满期给付']
            for row,target in zip(table['rows'],case['rows'],strict=True):
                check(row['policy_year']==target['policy_year'] and
                      Decimal(row['cells'][col]['amount'])==Decimal(target['maturity_benefit']),'registered maturity',target)
        benefit=raw['rows'][-1]['guaranteed']['benefit']
        receipt=benefit['coefficient_inputs']['ratio']
        reference=case['coefficient_source']
        check(receipt['source']['layout_sha256']==TARGET and receipt['raw']==reference['raw'] and
              benefit['used_facts']['ratio']==reference['value'] and all(receipt['original_cell'][k]==reference['source_ref'][k]
              for k in ('page','row','column')),'trial coefficient')
        results.append(dict(conditions=case['conditions'],years=len(raw['rows']),tables=len(tables),
                            source=receipt['original_cell'],ratio=receipt['raw'],maturity=benefit['amount']))
    return results


def main():
    OUT.mkdir(exist_ok=True,parents=True)
    data=read_fixture()
    body=data['coefficient-layout.candidate']
    check(digest(body)==TARGET,'input sha256')
    items,docs,_,_,index,seal=ev.inputs()
    doc=docs[114]['clause']
    name='published/114.json.gz'
    check(ev.sha(ev.REL/name)==seal[name],'sealed snapshot')
    with gzip.open(ev.REL/name,'rb') as stream:
        snapshot=json.load(stream)['snapshot']
    numeric.apply(114,snapshot)
    brochure.apply(114,snapshot)
    ev.apply(114,snapshot)
    r=ev.registration(snapshot)
    facts=r['coefficient_facts']
    check(facts==snapshot['coefficient_fact_bindings'],'ratio binding')
    binding=facts['ratio']
    artifact=snapshot['coefficient_artifacts'][str(binding['artifact_id'])]
    source=artifact['source']
    coeff=r['sources']['coefficient']
    clause=r['sources']['clause']
    layout=json.loads(body)
    check(source['layout_sha256']==source['layout_revision_id']==coeff['layout_sha256']==TARGET and
          source['layout_key']==coeff['layout_key'] and layout['schema']==coeff['layout_version']=='mapping-input-v1',
          'numeric registration')
    check(all(layout[k]==coeff[k]==clause[k] for k in ('document_version_id','source_sha256'))
          and layout['source_sha256']==doc['sha256'] and doc['id']==source['document_id']==coeff['document_id']==clause['document_id']==573
          and layout['document_version_id']==snapshot['coefficient_binding_edition']==snapshot['edition']
          and snapshot['release_id']==snapshot['coefficient_binding_release_id'],'same edition')
    check(clause['layout_sha256']==index[doc['layout']]['sha256'] and
          r['sources']['brochure']['layout_sha256']==items[114]['merged_sha256'],'new text layouts')
    check(dependency_issue(binding,artifact) is None,'coefficient dependency')
    result=normalize_layout(layout,revision_id=TARGET,**json.loads(data['coefficient-bindings.candidate']))
    validate_numeric_publication(source,body,result)
    check(result==artifact['result'] and digest(canonical_json(result))==source['payload_sha256'],'payload reproduction')
    # Only the engine's JSON key restoration is needed. No patch to any coefficient.
    snapshot['coefficient_artifacts']={int(k):v for k,v in snapshot['coefficient_artifacts'].items()}
    audit=verify_cells(snapshot,binding,json.loads(data['page9-independent-golden']),body,doc)
    blobs={v['layout_key']:(body if k=='coefficient' else (ev.ROOT/v['layout_key']).read_bytes()) for k,v in r['sources'].items()}
    projected=project_registration(r,blobs)
    check(projected['registration']==r and projected['published_tables']==snapshot['full_illustration_registration']['published_tables'],
          'joint projection drift')
    plans={p['result_key']:p['definition_sha256'] for p in snapshot['benefit_registry']['bindings']}
    check(all(plans[k]==h for k,h in binding['result_keys'].items()),'maturity plan')
    retrials=trials(snapshot,json.loads(data['new-condition-independent-golden']))
    # Preserve the exact bytes, including whitespace and key order.
    FILE.write_bytes(body)
    check(layout_bytes()==body,'write verification')
    report=dict(pid=114,status='verified',issues=[],summary='同摘要原字节已找回。449 个系数及 83 个原空白核验通过，联合登记与两张投影表一致。',
                provenance=(FIX/'provenance.json').relative_to(ev.ROOT).as_posix(),
                fixture=(FIX/'coefficient-layout.candidate.json.gz').relative_to(ev.ROOT).as_posix(),
                snapshot_sha256=seal[name],layout_path=FILE.relative_to(ev.ROOT).as_posix(),
                layout_bytes=len(body),layout_sha256=TARGET,layout_key=coeff['layout_key'],
                source=source,clause=clause,brochure=r['sources']['brochure'],art_id=binding['artifact_id'],
                binding_evidence={k:r['evidence'][k] for k in binding['evidence_refs']},
                same_payload=True,cell_audit=audit,registration_equal=True,published_tables_equal=True,
                projected=[dict(case=t['case_id'],rows=len(t['rows']),sha256=ev.digest(t)) for t in projected['published_tables']],
                trials=retrials)
    ev.save(OUT/'114.json',report)
    print(report['layout_path'],TARGET,audit['counts'],report['projected'],retrials)


if __name__=='__main__':
    main()
