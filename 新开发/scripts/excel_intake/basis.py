"""Supplementary evidence only. Never infer a unit from a numerical fit."""
from common import *
from zipfile import ZipFile
from xml.etree import ElementTree as ET
def audit(r):
    f=desk/r['excel'][0]['file']
    with ZipFile(f) as z:
        wb=ET.fromstring(z.read('xl/workbook.xml'))
        sheets=wb.findall('.//{*}sheet')
        rel=ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
        links={a.get('Id'):a.get('Target') for a in rel}
        occurrences={}
        for s in sheets:
            target=links[next(v for k,v in s.attrib.items() if k.endswith('}id'))]
            path=target[1:]if target.startswith('/')else 'xl/'+target
            if path not in z.namelist() or z.getinfo(path).file_size>3500000:continue
            node=ET.fromstring(z.read(path))
            for cell in node.iterfind('.//{*}c'):
                formula=cell.findtext('{*}f')
                if not formula or not re.search(r"(?:现金价值表?|CV_SYS|CV table)'?!",formula,re.I):continue
                amounts=sorted(set(re.findall(r'/\s*(10000|1000|100)(?![\d.])',formula)))
                key=s.get('name')+' / '+(','.join(amounts) or 'indirect')
                item=occurrences.setdefault(key,dict(sheet=s.get('name'),cell=cell.get('r'),formula=formula,count=0,divisors=amounts))
                item['count']+=1
    evidence=list(occurrences.values())
    pdf=read(prod(r['id'])/r['excel'][0]['audit'])['sheets'][0]['pdf_basis']
    unique={int(v) for entry in evidence for v in entry['divisors']}
    findings=dict(workbook_sha256=sha(f),pdf_basis=pdf,divisors=sorted(unique),evidence=evidence,
                  matching_factor_only=bool(pdf and unique=={pdf}),basis_approved=False)
    dump(prod(r['id'])/'basis-evidence.json',findings)
    print(r['id'],pdf,sorted(unique))
if __name__=='__main__':
    for r in read(out/'audit.json')['products']:
        if r['nominal']:audit(r)
