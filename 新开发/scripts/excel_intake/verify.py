"""Read back every captured PDF, score detail row, and frozen layout. Never changes a candidate."""
from common import *
from decimal import Decimal
from collections import Counter,defaultdict
from baoxian_api.codex_checks import digest,encode,check_text
import csv, gc
def terms(i):
    p=prod(i)
    a=read(p/'terms.audit.json')
    raw=read(p/'terms.anchors.json')
    valid=raw['saved_sections']+len(raw['side_headings'])>0
    check(valid and all(z[0]=='no_section'and raw['side_headings'] for z in a['structural_issues']),i)
    return dict(sections=a['sections'],anchors=len(raw['side_headings']),chunks=a['chunks'],chars=a['source_characters'],
                missing=a['missing'],extra=a['extra'],char_pages=a['exact_multiset_pages'])
def brochure(i):
    p=prod(i)
    if (p/'brochure.visual.audit.json').exists():
        a=read(p/'brochure.visual.audit.json')
        f=p/'brochure.visual.merged.json'
        vr=read(p/'visual-reference.json')
        check(sha(p/'visual-reference.json')==a['visual']and sha(p/'ocr-v2-0.json')==a['ocr'],i)
        t=read(f)['tables'][-1]
        body=t['grid'][len(t['header_rows']):]
        check(len(body)==a['rows'] and [[int(c[0])for c in row]for row in body]==vr['rows'],i)
        stats=dict(mode='visual',amounts=a['amounts'],positions=a['checked_positions'],corrections=len(a['corrections']),tables=1)
    else:
        a=read(p/'brochure.v3.audit.json')
        f=p/'brochure.v3.merged.json'
        witness=read(p/'brochure.v3.witness.json')
        check(a['status']=='pass'and sha(p/'brochure.v3.witness.json')==a['reference'],i)
        scopes={'tables':[[t['page'],t['facts'],t['paths']] for t in witness['tables']]}
        counts=check_text(witness,read(f),'native',scopes)
        check(a['counts']==counts and counts['source_slots']==counts['unique_key_and_position'] and counts['source_numbers']==counts['same_position_value'],i)
        stats=dict(mode='native',amounts=counts['source_numbers'],positions=counts['source_slots'],tables=counts['source_tables'])
    check(sha(f)==a['merged'] and a['source']==sha(p/'brochure.pdf'),i)
    return dict(stats,layout=f.name,sha256=a['merged'])
def validate_pdf(i,k):
    p=prod(i)
    src=p/(k+'.pdf')
    s=read(src.with_suffix('.source.json'))
    r=read(src.with_suffix('.parse.json'))
    check(s['status']=='ok' and sha(src)==s['sha256']==r['source_sha256'],(i,k,'original'))
    layout=src.with_suffix('.layout.json.gz')
    check(sha(layout)==r['layout_gz_sha256'],(i,k,'layout'))
    with gzip.open(layout,'rb') as stream:obj=json.load(stream)
    check(obj['source_sha256']==s['sha256'] and len(obj['pages'])==r['pages'],(i,k,'pages'))
    record=dict(url=s['url'],sha256=s['sha256'],layout=layout.name,layout_sha256=r['layout_gz_sha256'],
                pages=r['pages'],tables=r['tables'],generation=r.get('mode','fresh'),parse_status=r.get('status'))
    if k in ('rate','cash'):
        chk=src.with_suffix('.objects.grid-check.json')
        if not chk.exists():chk=src.with_suffix('.grid-check.json')
        z=read(chk)
        c=z['counts']
        check(z['layout_sha256']==r['layout_gz_sha256'] and z['source_sha256']==s['sha256'] and
             len(z['pages'])==r['pages'] and c.get('equal_numeric',0)>0 and
             not any(c.get(key)for key in ('disputed','no_grid_page','invalid_geometry','dimension_mismatch')), (i,k,'grid',c))
        verified=Counter()
        for n,row in enumerate(z['pages'],1):
            check(row['page']==n,i)
            verified.update({key:count for key,count in row.items() if key!='page'})
        check(dict(verified)==c,i)
        record.update(grid_counts=c,grid_file=chk.name)
        if z.get('bounds_layout_sha256'):
            revised=src.with_suffix('.bounds.layout.json.gz')
            check(sha(revised)==z['bounds_layout_sha256'],i)
            fixed=read(revised)
            check(len(fixed['tables'])==len(obj['tables']) and all(t['grid']==u['grid'] and t['table_id']==u['table_id'] for t,u in zip(fixed['tables'],obj['tables'])),i)
            record.update(corrected_layout=revised.name,corrected_sha256=sha(revised))
        if k=='rate':
            rr=read(p/'rate.axes.json')
            check(rr['source_sha256']==s['sha256']and len(rr['tables'])==r['tables'],i)
            record['axis_reviews']=[t['page']for t in rr['tables'] if t['checks']]
    return record
def check_details(r,p):
    f=p/r['detail']
    check(sha(f)==r['detail_sha256'],r['id'])
    keyed={(s['sheet'],str(s['component']) if s['component'] is not None else ''):s for s in r['sheets']}
    check(len(keyed)==len(r['sheets']),r['workbook'])
    statuses=defaultdict(Counter)
    last={}
    total=0
    with gzip.open(f,'rt',encoding='utf-8-sig',newline='') as handle:
        it=csv.reader(handle)
        check(len(next(it))==19,str(f))
        for line in it:
            total+=1
            a,b,term,pay,age,sex,year,status,x,raw,scaled,diff,location,multiplicity,page,table,row,col,text=line
            k=a,b
            spec=keyed[k]
            c=statuses[k]
            c[status]+=1
            check(last.get(k)!=(term,pay,age,sex,year),(r['id'],'duplicate detail'))
            last[k]=term,pay,age,sex,year
            if status=='exact':
                check(x and raw and scaled and location and table and page and row and col and multiplicity=='1',line[:10])
                check(Decimal(x)==Decimal(scaled) and Decimal(diff)==0 and (Decimal(x)==Decimal(raw) if spec['nominal']
                      else Decimal(x)*Decimal(spec['pdf_basis'])==Decimal(raw)*Decimal(spec['excel_basis'])),(r['id'],line))
            elif status=='missing_pdf_key':
                check(not raw and not page and x and multiplicity=='0',line[:9])
            elif status=='pdf_only_zero':check(not x and Decimal(raw)==0,line[:10])
            elif status=='pdf_only_blank':check(not x and not raw,line[:9])
            else:raise ValueError((r['id'],status))
            if '|' in location:c['duplicate_excel_keys']+=1
    for k,u in keyed.items():
        c=statuses[k]
        check(all(c[a]==u['counts'].get(a,0) for a in ('exact','pdf_only_zero','pdf_only_blank','duplicate_excel_keys','missing_pdf_key')),k)
        check(c['exact']+c['missing_pdf_key']==u['counts']['excel_numeric_keys'] and c['exact']+c['pdf_only_zero']==u['counts']['pdf_numeric_keys']
              and not u['reference_unreadable'] and not u['unmapped'],k)
    return total
def run():
    raw=products()
    books=read(out/'workbooks.json')
    check(len(raw)==49 and len(books)==58,'input scope')
    unreconciled=read(sup/'unbound-results.json')['workbooks']
    pending={s['workbook_sha256']:s for s in unreconciled}
    for x in books:
        check(sha(desk/x['file'])==x['sha256'],x['file'])
        if x['status']=='unbound':x['reason']=pending[x['sha256']]['conclusion']
        if x['status']=='excluded_by_user':x['reason']='按用户指示排除信泰冲突副本。'
    summaries=[]
    totals=Counter()
    groups=defaultdict(Counter)
    source_hashes=set()
    for i,entry in raw.items():
        p=prod(i)
        documents={k:validate_pdf(i,k)for k in kinds}
        check({k:v['url']for k,v in documents.items()}==entry['urls'] and entry['source_sha256']==documents['cash']['sha256'],i)
        source_hashes.update(t['sha256']for t in documents.values())
        bykey={}
        evaluated=[]
        counts=Counter()
        nominal=set()
        for x in books:
            if x['id']!=i or x['status']!='bound':continue
            r=read(p/('excel-'+x['sha256'][:12]+'.json'))
            check(r['sha256']==x['sha256']and r['layout_gz_sha256']==documents['cash']['layout_sha256'],i)
            totals['csv_rows']+=check_details(r,p)
            totals['workbooks']+=1
            evaluated.append(dict(file=x['file'],detail=r['detail'],sha256=x['sha256'],audit=r['detail'].split('.')[0]+'.json'))
            for q in r['sheets']:
                k=q['sheet'],str(q['component'])
                totals['sheet_entries']+=1
                if k in bykey:
                    check(q['reference_digest']==bykey[k]['reference_digest']and q['counts']==bykey[k]['counts'],i)
                    totals['repeated_reference']+=1
                    continue
                bykey[k]=q
                counts.update(q['counts'])
                nominal.add(q['nominal'])
        check(evaluated and len(nominal)==1,(i,'scope'))
        term=terms(i);br=brochure(i)
        row=dict(id=i,name=entry['name'],termsno=entry['termsno'],disclosure=entry['disclosure'],documents=documents,
                 terms=term,brochure=br,excel=evaluated,unique_sheets=len(bykey),nominal=next(iter(nominal)),cash_counts=counts)
        summaries.append(row)
        totals['products']+=1
        totals['reference_keys']+=counts['excel_numeric_keys']
        totals['exact']+=counts['exact']
        totals['fully_covered']+=int(counts['excel_numeric_keys']==counts['exact'])
        totals['brochure_'+br['mode']]+=1
        totals['brochure_amounts_'+br['mode']]+=br['amounts']
        totals['brochure_positions_'+br['mode']]+=br['positions']
        totals['image_corrections']+=br.get('corrections',0)
        totals['terms_extra']+=term['extra']
        totals['terms_missing']+=term['missing']
        totals['terms_matched_pages']+=term['char_pages']
        for k,v in documents.items():
            totals[k+'_pages']+=v['pages']
            totals[k+'_tables']+=v['tables']
            totals[v['generation']]+=1
            if k in ('cash','rate'):totals[k+'_numbers']+=v['grid_counts']['equal_numeric']
        group=groups['nominal' if row['nominal']else 'basis']
        group.update(counts);group['products']+=1
        print(i,counts['exact'],counts['excel_numeric_keys'],flush=True)
        gc.collect()
    check(len(source_hashes)==196 and totals['workbooks']==50,'not all documents')
    summary=dict(schema='excel-pdf-isolated-assessment-v1',production_published=False,products=summaries,totals=totals,by_basis=groups,workbooks=books)
    dump(out/'audit.json',summary)
    print(totals)
if __name__=='__main__':run()

