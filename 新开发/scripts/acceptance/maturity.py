"""Supplement an untitled rate axis with same-issue contract and explicit workbook field labels."""
from support import *
from xml.etree import ElementTree as ET
from zipfile import ZipFile

def validate(i):
    review=read(JOB/f'blind-logic/{i}.json')
    proof=[b for b in review['benefits'] if '届满'in b['text'] and '生存保险金的数额为本合同的基本保险金额'in tidy(b['text'])]
    check(len(proof)==1,'missing contract link')
    book=next(z for z in read(SRC/'workbooks.json')if z['id']==i)
    path=Path('C:/Users/zx/Desktop/要计算产品20250509')/book['file']
    check(sha(path)==book['sha256'],'changed')
    prices={}
    with gzip.open(JOB/f'rate-revision/{i}/rate.rows.tsv.gz','rt',encoding='utf8')as fp:
        for l in fp:
            typ,sex,age,pay,term,year,v,page,x,y,where=l.rstrip().split('\t')
            key=age,sex,pay,term
            check(typ=='basic'and key not in prices,'duplicate')
            prices[key]=(Decimal(v),page,where)
    reference={}
    with ZipFile(path)as z:
        rel=ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
        links={a.get('Id'):a.get('Target') for a in rel}
        sh=next(n for n in ET.fromstring(z.read('xl/workbook.xml')).findall('.//{*}sheet')if n.get('name')=='基础数据')
        fi=links[next(v for k,v in sh.attrib.items()if k.endswith('}id'))]
        texts=[''.join(a.itertext())for a in ET.fromstring(z.read('xl/sharedStrings.xml'))]
        with z.open(fi.lstrip('/') if fi.startswith('/')else 'xl/'+fi)as stream:
            for _,row in ET.iterparse(stream):
                if not row.tag.endswith('}row'):continue
                cells={re.sub('[0-9]+','',s.get('r')):texts[int(s.findtext('{*}v'))]if s.get('t')=='s' else s.findtext('{*}v')for s in row if s.tag.endswith('}c')}
                rowno=int(row.get('r'))
                if rowno==2:
                    check([tidy(cells[k])for k in 'BCDEFHK']==['被保人投保年龄','被保人性别','保险期间','交费期间','保单年度','当年度保险费','当年度末生存给付'],'headers')
                    headers=cells
                if rowno>2 and cells.get('D') and cells.get('F'):
                    key=cells['B'],{'0':'男','1':'女'}[cells['C']],cells['E'],cells['D']
                    if cells['F']=='1':check(Decimal(cells['H'])==1000,key)
                    if cells['F']==cells['D']:
                        check(key not in reference,'duplicate maturity')
                        reference[key]=Decimal(cells['K']),'K'+str(rowno)
                row.clear()
    diffs=[k for k in prices.keys()|reference.keys()if k not in prices or k not in reference or prices[k][0]!=reference[k][0]]
    result=dict(id=i,book=book,headers=headers,contract=proof[0]['text'],page=proof[0]['page'],excel=len(reference),rate=len(prices),issues=diffs,values=[[k,prices.get(k),reference.get(k)]for k in sorted(prices.keys()|reference.keys())])
    write(JOB/f'excel/{i}-age-column.json',result)
    print(i,len(prices),len(reference),len(diffs))
if __name__=='__main__':
    for row in read(JOB/'blind-rate/manifest.json')['unresolved']:
        if any(z['field']=='age_axis'for z in row['issues']):validate(row['id'])

