"""Recount both sides from the saved comparison, including items not present in Excel."""
from support import *
import csv
def run():
    p=JOB/'excel'
    vals=read(p/'summary.json')
    seen=set();actual=Counter();checks=[]
    for item in vals['workbooks']:
        i=item['id'];file=p/item['detail']
        check(sha(file)==item['detail_sha256'] and sha(cand(i)/'cash.rows.tsv.gz')==item['pdf_digest'],i)
        counts=Counter()
        specs={(s['name'],s['component']):s for s in item['sheets']}
        with gzip.open(file,'rt',encoding='utf-8-sig',newline='')as stream:
            data=csv.reader(stream)
            check(len(next(data))==15,i)
            for row in data:
                tab,x,comp,term,pay,age,sex,yr,state,excel,raw_num,scaled,page,loc,origin=row
                if state=='exact':
                    check(x and page and loc and Decimal(excel)==Decimal(scaled),(i,row))
                    cfg=specs[tab,comp]
                    check((Decimal(excel)==Decimal(raw_num) if cfg['nominal'] else Decimal(excel)*cfg['pdf']==Decimal(raw_num)*cfg['configured']),(i,row))
                    if '|'in x:counts['repeat_excel_key']+=1
                elif state=='missing_pdf':
                    check(not raw_num and not page and not loc and x and excel,(i,row))
                elif state=='pdf_only_zero' or state=='pdf_only_nonzero':
                    check(not x and page and loc and not excel and ((Decimal(raw_num)==0)==(state=='pdf_only_zero')),(i,row))
                else:raise ValueError((i,state))
                counts[state]+=1
        pdf=read(cand(i)/'cash.metadata.json')['counts']
        check(counts['exact']+counts['pdf_only_zero']+counts['pdf_only_nonzero']==pdf['amounts'],i)
        counts['pdf_blank']=pdf.get('blank',0)
        check(counts==Counter(item['counts']),i)
        fingerprint=(i,tuple(z['digest']for z in item['sheets']))
        check((fingerprint in seen)==item['duplicate'],i)
        if not item['duplicate']:actual.update(counts)
        seen.add(fingerprint)
        checks.append(dict(id=i,counts=counts,source=item['sha256'],verified=sha(file)))
    check(len(seen)==49 and actual==Counter(vals['totals']),'total')
    write(p/'readback.json',dict(summary=sha(p/'summary.json'),checks=checks,totals=actual))
    print(actual)
if __name__=='__main__':run()

