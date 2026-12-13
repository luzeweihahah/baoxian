"""Score only frozen, source-derived keys. No worksheet may filter the PDF-side denominator."""
from support import *
import gc,csv
import reconcile
from reconcile import c
desk=Path('C:/Users/zx/Desktop/要计算产品20250509')
folder=JOB/'excel'
folder.mkdir(exist_ok=True)
def score(i,w,name,cache,totals):
    original=desk/w['file']
    check(sha(original)==w['sha256'],'workbook changed')
    p=cand(i)/'cash.rows.tsv.gz'
    meta=read(cand(i)/'cash.metadata.json')
    check(sha(p)==meta['digest'] and sha(p)==pins[i+'/cash.rows.tsv.gz'] and sha(cand(i)/'cash.metadata.json')==pins[i+'/cash.metadata.json'],'changed after lock')
    result=Counter()
    source={}
    portions=Counter()
    with gzip.open(p,'rt',encoding='utf8')as f:
        for line in f:
            component,term,pay,age,sex,yr,value,page,loc=line.rstrip().split('\t')
            if term=='首个保单周年日起领':term=str(int(age)+1)
            comp='main' if component.startswith('计划')else component
            key=(comp,term,pay,age,sex,yr)
            if not value:result['pdf_blank']+=1;continue
            check(key not in source,(i,key,'ambiguous collapsed dimensions'))
            source[key]=(Decimal(value),page,loc,component)
    check(len(source)==meta['counts']['amounts'],i)
    sheets=[]
    dest=folder/(i+'-'+w['sha256'][:12]+'.csv.gz')
    with gzip.open(dest,'wt',encoding='utf-8-sig',compresslevel=1,newline='')as fp:
        writer=csv.writer(fp)
        writer.writerow(['工作表','Excel格','金额部分','适用期间或起领年龄','缴费期限','投保年龄','性别','年度','状态','Excel金额','PDF金额','折算金额','页码','表段行列(0基)','原计划或部分'])
        for sheet,first,cols,basis,portion in reconcile.mappings(original,name):
            comp='added' if portion in ('added','tai_red') else 'main'
            if portion=='age_matrix':
                expected,invalid,_=c.age_matrix_reference(original,sheet)
            else:
                fixed=(105 if sheet=='CV_SYS' else '终身') if portion in ('base','added','tai_red','tai_base','baseline')else portion
                expected,invalid,_=c.entry(original,sheet,first,cols,fixed)
            check(not invalid,(w['file'],sheet,invalid))
            counts=Counter();sig=hashlib.sha256()
            unit=meta['unit'].get(comp)
            ratio=Decimal(basis)/unit if basis and unit else Decimal(1)
            for dims,values in sorted(expected.items(),key=lambda pair:str(pair[0])):
                term,pay,age,sex,year=dims
                if sheet=='CV_SYS' and term==105-age:term=105
                key=tuple(map(str,(comp,term,pay,age,sex,year)))
                numbers={v[0] for v in values}
                check(len(numbers)==1 and None not in numbers,(i,'reference ambiguous'))
                v=numbers.pop()
                sig.update(json.dumps([key,str(v.normalize())]).encode())
                if len(values)>1:counts['repeat_excel_key']+=1
                pos='|'.join(v[1] for v in values)
                found=source.pop(key,None)
                if found:
                    num,page,loc,plan=found
                    scaled=num*ratio
                    state='exact' if scaled==v else 'different'
                else:
                    state='missing_pdf'
                    num=scaled=page=loc=plan=None
                counts[state]+=1
                writer.writerow([sheet,pos,*key,state,v,num,scaled,page,loc,plan])
            del expected
            result.update(counts)
            sheets.append(dict(name=sheet,component=comp,configured=basis,pdf=unit,digest=sig.hexdigest(),counts=counts,nominal=not (basis and unit)))
        for key,(num,page,loc,plan)in source.items():
            state='pdf_only_zero' if num==0 else 'pdf_only_nonzero'
            result[state]+=1
            portions[str((key[0],key[2],state))]+=1
            writer.writerow(['','',*key,state,'',num,'',page,loc,plan])
    fingerprint=(i,tuple((j['name'],j['component'],j['digest'])for j in sheets))
    duplicate=fingerprint in cache
    if duplicate:check(result==cache[fingerprint],i)
    else:cache[fingerprint]=result;totals.update(result)
    print(i,dict(result),duplicate)
    return dict(id=i,file=w['file'],sha256=w['sha256'],pdf_digest=sha(p),sheets=sheets,detail=dest.name,detail_sha256=sha(dest),duplicate=duplicate,counts=result,extra=portions)
if __name__=='__main__':
    pins=read(JOB/'pins/candidate-v1.json')['files']
    check(sha(JOB/'pins/candidate-v1.json')=='4f9383fc5dd53fcade6eed9fff628c6fabc33255f3d76cc73c256b032aa91241','pin')
    raw_products=read(SRC/'products.json')
    wb=read(SRC/'workbooks.json')
    seen={};totals=Counter();items=[]
    for w in wb:
        if w['status']=='bound':
            items.append(score(w['id'],w,raw_products[w['id']]['name'],seen,totals))
            gc.collect()
        else:check(sha(desk/w['file'])==w['sha256'],w['file'])
    check(len(items)==50 and len(seen)==len(IDS),'unscored')
    write(folder/'summary.json',dict(workbooks=items,totals=totals))
    print(totals)

