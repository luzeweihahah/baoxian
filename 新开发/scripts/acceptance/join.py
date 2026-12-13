from support import *
import gc,itertools
sys.path.insert(0,str(DEV/'skills/insurance-intake-audit/scripts'))
import keycheck as kc
from pin import verify
pins={'cash':'d61749f57dabe9688225b6534a563ed02278452bc2ed5c681e895a3f5ceb4270','rate':'bc1e25e5de17f4d8bb72616ac8560475b8eb7a570ab7baada42133c334e8576b'}
def blank_keys(meta,st):
    result={}
    gaps=meta.get('age_axis_gaps',{})
    for page,line,comp,term,pay,sex,axis,row,count,last,size,end in st['matrix_extent']:
        if not size:continue
        missing=gaps.get('|'.join([comp,term,pay,sex]),[])
        trailing=[x for x in range(int(last)+1,int(end)+1) if axis!='year' or x not in missing]
        check(len(trailing)==size,(meta['id'],line,'sparse axis',last,size,end))
        for index in trailing:
            age,yr=(str(index),row)if axis=='year' else(row,str(index))
            key=tuple(map(kc.label,[comp,term,pay,age,sex,yr]))
            check(key not in result,key)
            result[key]=('blank','',page,str(line))
    return result
def cash_measure(i,meta,info):
    result=[]
    layout=grid(i,'cash')
    heads=defaultdict(set)
    groups={t[0]:t[3]for t in meta['segments']}
    for j,t in enumerate(layout['tables']):
        group=groups[j];text=meta['segments'][j][5]
        if len(heads[group])<80:heads[group].add(text)
        for r in t['grid'][:4]:
            if isinstance(r[0],list)and r[0][2]>=t['column_count']-1:heads[group].add(tidy(r[0][0]))
    for kind,basis in meta['unit'].items():
        src=info['bases'][kind]
        obj=src['object']
        ref='保费' if obj and all('保险费' in k or '保费'in k for k in obj) else ('保额' if obj and all('金额'in k or '保额'in k for k in obj) else None)
        basis_text=tidy(' '.join(heads[kind]))
        is_sum=bool(re.search(r'元(?:交清增额)?(?:基本|红利)?(?:保险金额|保额)',basis_text))
        is_premium=bool(re.search(r'元(?:趸交或年交|趸交或|趸交|年交|一次性支付或年交|一次性支付|交清增额)?(?:保险费|保费)|保险费:\d+元',basis_text))
        inferred='保额' if is_sum and not is_premium else '保费' if is_premium and not is_sum else None
        ok=bool(basis and src.get('amount')==basis and inferred and ref==inferred)
        result.append(dict(group=kind,reference=src.get('amount'),candidate=basis,object_reference=ref,object_candidate=inferred,ok=ok,evidence=src.get('evidence',[])[:3]))
    return result
def rate_measure(meta,info):
    results=[]
    for ref in info['pages']:
        m=ref['measurement']
        for z in meta['segments']:
            if z['page']!=ref['page']:continue
            typ={'basic':'保险费','premium':'基本保险金额','paidup':'交清增额基本保险金额'}.get(z['kind'],'基本保险金额' if '健康加费' in z['kind'] else None)
            ok=bool(z['basis']==[str(m['denominator_yuan'])] and typ and typ==m['denominator_object'] and kc.clean(z['kind'])==kc.clean(m['amount_kind']) and m['amount_unit'] in ('元','人民币元'))
            results.append(dict(page=z['page'],kind=z['kind'],unit=m['amount_unit'],object=typ,reference=m['denominator_yuan'],candidate=z['basis'],ok=ok,reference_kind=m['amount_kind'],ref_object=m['denominator_object']))
    return results
def single(i,k,folder):
    loc=JOB/'rate-revision'/i if k=='rate' else cand(i)
    a=folder/f'{i}.rows.tsv.gz';b=loc/(k+'.rows.tsv.gz')
    meta=read(loc/(k+'.metadata.json'))
    check(sha(b)==meta['digest'] and meta['source']==SOURCES[i,k],i)
    left,unprinted,dups,invalid=kc.load(a,k)
    right,empty,dups2,invalid2=kc.load(b,k)
    locator=None
    if k=='cash':
        details=read(folder/f'{i}.metadata.json')
        check(details['sha256']==meta['source'],i)
        w=read(folder/f'{i}.structure.json.gz')
        check(not unprinted,i)
        unprinted=blank_keys(details,w)
        measures=cash_measure(i,meta,details)
    else:
        details=read(folder/f'{i}.details.json')
        check(details['rate_sha256']==meta['source'],i)
        def locator(src,dst):
            try:
                j,r,c=map(int,dst[-1].split(':'))
                g=meta['segments'][j]
                x,y=float(src[3]),float(src[4])
                return g['x_edges'][c]-.1<=x<=g['x_edges'][c+1]+.1 and g['y_edges'][r]-.1<=y<=g['y_edges'][r+1]+.1
            except Exception:return False
        measures=rate_measure(meta,details)
    directory=JOB/'diff'/('rate-v2' if k=='rate' else k)
    directory.mkdir(exist_ok=True,parents=True)
    controls=kc.controls(left,right,locator)
    with gzip.open(directory/f'{i}.jsonl.gz','wt',encoding='utf8',compresslevel=1) as f:
        line=lambda t:f.write(json.dumps(t,ensure_ascii=False,default=str)+'\n')
        observed=kc.compare(left,right,locator,line)
        blank=kc.compare(unprinted,empty,locator,line)
    equal=kc.passed(observed)and(not blank or kc.passed(blank))and not any([dups,dups2,invalid,invalid2])
    outcome=dict(id=i,kind=k,source=meta['source'],independent=sha(a),candidate=sha(b),numbers=observed,other_slots=blank,
                unique_left=len(left),unique_right=len(right),blanks_left=len(unprinted),blanks_right=len(empty),
                duplicate=[len(dups),len(dups2)],invalid=[len(invalid),len(invalid2)],examples=(dups+dups2+invalid+invalid2)[:2],
                measures=measures,key_pass=equal,controls=controls,measure_pass=bool(measures)and all(m['ok']for m in measures))
    write(directory/f'{i}.json',outcome)
    print(i,observed,blank,'OK' if equal else 'diff','basis-ok'if outcome['measure_pass'] else 'basis-check',flush=True)
def main(k):
    d=JOB/('blind-'+k);m=d/'manifest.json'
    check(sha(m)==pins[k],k)
    for path,ref in read(m)['files'].items():
        check(sha(d/path)==(ref if isinstance(ref,str)else ref['sha256']),path)
    verify(JOB/'candidates',JOB/'pins/candidate-v1.json','4f9383fc5dd53fcade6eed9fff628c6fabc33255f3d76cc73c256b032aa91241')
    for i in sys.argv[2:]or IDS:
        try:single(i,k,d)
        except Exception as e:print(i,'ERROR',type(e).__name__,str(e)[:230],flush=True)
        gc.collect()
if __name__=='__main__':main(sys.argv[1])

