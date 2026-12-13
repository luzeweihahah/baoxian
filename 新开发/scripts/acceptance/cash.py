"""Derive the candidate directly from the document grids. No workbook, reference or score reads."""
from support import *
import gc
from reconcile import c, scoped, age_columns
def amount_text(row):
    return ''.join(tidy(z[0]) for z in row if isinstance(z,list))
def extract(i):
    layout=grid(i,'cash')
    if (raw(i)/'cash.bounds.layout.json.gz').exists():
        fixed=read(raw(i)/'cash.bounds.layout.json.gz')
        check(layout['source_sha256']==fixed['source_sha256'] and [t['grid']for t in fixed['tables']]==[t['grid'] for t in layout['tables']],i)
        layout=fixed
    context=defaultdict(list)
    for x in layout['contexts']:context[x['page']].append(x)
    tables=layout['tables']
    text=tidy('|'.join(p['raw_text'] for p in grid(i,'terms')['pages']))
    titles='|'.join(tidy(z['text']) for z in context[1])+'|'+amount_text(tables[0]['grid'][0])
    term='终身' if '终身' in titles or re.search(r'保险期间为(?:被保险人)?终身',text) else None
    age=re.search(r'本合同的保险期间自.{0,32}至被保险人年满(\d+)周岁',text)
    if age and not term:term=int(age[1])
    pay=1 if re.search('本合同的保险费(?:为)?一次性(?:支付|交清|缴清)',text) else None
    prefixes={};index={};segments=[]
    for j,t in enumerate(tables):
        head=c.preceding_text(t,context[t['page']])
        if not head:head=' '.join(tidy(q['text']) for q in context[t['page']])[:250]
        prefix='added' if re.search(r'(交清增额|红利保险金额)现金价值',head) else 'main'
        prefixes[t['table_id']]=prefix
        index[t['table_id']]=(j,t)
        segments.append([j,t['table_id'],t['page'],prefix,t.get('continuation_of'),head[:180],t.get('section_scope')])
    counts=Counter()
    flags=Counter()
    errors=[]
    dest=cand(i)/'cash.rows.tsv.gz'
    unit={}
    with gzip.open(dest,'wt',encoding='utf-8',compresslevel=1,newline='')as stream:
        for comp in sorted(set(prefixes.values())):
            subset=[t for t in tables if prefixes[t['table_id']]==comp]
            active={t['page']for t in subset}
            contexts=[x for x in layout['contexts'] if x['page'] in active]
            sub={**layout,'contexts':contexts,'tables':subset}
            unit[comp]=c.pdf_basis(sub)
            if any(t.get('section_scope')for t in subset):
                values,tag,issues=scoped(sub,term,True)
            elif any(c.identify_wide(t,Counter()) for t in subset[:3]):
                values,tag,issues=c.wide_observations(sub)
            elif any(age_columns(t) for t in subset[:3]):
                values,tag,issues=c.age_column_observations(sub,(None,None))
            else:
                values,tag,issues=c.picc_observations(sub,term,False,pay)
            flags.update(tag)
            errors.extend(issues)
            for key,group in values.items():
                for val,pg,tid,r,col,s in group:
                    j,t=index[tid]
                    condition,payment,entry,sex,yr=key
                    component=comp
                    first=t['grid'][r][0]
                    if isinstance(first,list)and re.fullmatch('计划[一二三四五六七八九十0-9]+',tidy(first[0])):
                        component=tidy(first[0])
                    start=t.get('section_scope',{}).get('start_age',{})
                    if start.get('policy_anniversary')==1:condition='首个保单周年日起领'
                    if val is None:
                        counts['blank' if not tidy(s)else 'marker']+=1
                        value='' if not tidy(s)else tidy(s)
                    else:
                        value=str(val)
                        counts['amounts']+=1
                    stream.write(f'{component}\t{condition}\t{payment}\t{entry}\t{sex}\t{yr}\t{value}\t{pg}\t{j}:{r}:{col}\n')
            del values
    counts['segments']=len(tables)
    write(cand(i)/'cash.metadata.json',dict(source=layout['source_sha256'],digest=sha(dest),unit=unit,term=term,single_pay=pay,
          counts=counts,flags=flags,diagnostics=errors,segments=segments))
    print(i,counts['amounts'],unit,len(errors),flags.get('unmapped_pdf_body_rows',0))
if __name__=='__main__':
    import traceback
    for i in sys.argv[1:]or IDS:
        try:extract(i)
        except Exception:print(i,traceback.format_exc()[-450:])
        gc.collect()
