"""只读盘点指定目录。按文件内容去重，匹配文件名、工作表名和表内文本。"""
from pathlib import Path
import hashlib, re, json, zipfile, sys, unicodedata
from xml.etree import ElementTree as ET
from collections import Counter
from html import unescape

HERE=Path(__file__).resolve().parent
DEV=HERE.parents[3]
sys.path.insert(0,str(DEV/'.runtime/dividend-study-1212/libs'))
ROOT=Path(sys.argv[1]) if __name__=='__main__' and len(sys.argv)>1 else Path.home()/'Desktop/要计算产品20250509'
DATA=DEV/'.runtime/illustration-review/data'
def clean(s):
    return re.sub(r'[^\w]','',unicodedata.normalize('NFKC',s).lower())
def sheets(z):
    wb=ET.fromstring(z.read('xl/workbook.xml'))
    targets={e.attrib['Id']:e.attrib['Target'] for e in ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))}
    return {e.attrib['name']:(lambda p:p.lstrip('/') if p.startswith('/') else 'xl/'+p)(targets[next(v for k,v in e.attrib.items() if k.endswith('}id'))]) for e in wb.findall('.//{*}sheet')}
def shared(z):
    if 'xl/sharedStrings.xml' not in z.namelist():return []
    return [''.join(n.text or '' for n in si.iterfind('.//{*}t')) for si in ET.fromstring(z.read('xl/sharedStrings.xml'))]
def scan(p):
    texts=[p.stem]
    fs={}
    data=dict(sha256=hashlib.sha256(p.read_bytes()).hexdigest(),name=str(p.relative_to(ROOT)),size=p.stat().st_size)
    try:
        if not zipfile.is_zipfile(p) or p.suffix.lower()=='.xlsb':
            from python_calamine import CalamineWorkbook
            wb=CalamineWorkbook.from_path(str(p))
            for name in wb.sheet_names:
                fs[name]=None
                for r in wb.get_sheet_by_name(name).iter_rows():
                    texts.extend(x for x in r if isinstance(x,str))
            wb.close()
            data['format']='xlsb' if p.suffix.lower()=='.xlsb' else 'xls'
        else:
            with zipfile.ZipFile(p) as z:
                data['format']='xlsx'
                texts.extend(shared(z))
                for name,path in sheets(z).items():
                    xml=z.read(path)
                    fs[name]=len(re.findall(br'<f(?=[ />])',xml))
                    texts.extend(unescape(x.decode('utf8')) for x in re.findall(br'<t(?: [^>]*)?>([^<>]+)</t>',xml))
                data['external_or_macro']=any('externalLinks/' in s or 'vbaProject' in s for s in z.namelist())
        data['read']='ok'
    except Exception as ex:
        data['read']=type(ex).__name__
    texts.extend(fs)
    text='\n'.join(map(clean,texts))
    data['sheets']=fs
    data['dividend_clue']=[w for w in ('分红型','保单红利','年度红利','现金红利','交清增额','累积红利','红利演示','增额红利','累计红利') if w in text]
    data['matches']=[i for i,n in products.items() if clean(n) in text]
    data['clues']={i:sorted(set(n[k:k+4] for k in range(len(n)-3) if n[k:k+4] in text)) for i,n in short.items() if any(n[k:k+4] in text for k in range(len(n)-3))}
    return data
def save(p,x):
    (HERE/p).write_text(json.dumps(x,indent=2,ensure_ascii=False),encoding='utf8')
if __name__=='__main__':
    products={int(f.stem):json.loads(f.read_bytes())['name'] for f in DATA.glob('*.json') if f.stem.isdigit()}
    short={i:clean(re.sub('股份有限公司|人寿保险|人寿|终身寿险|养老年金保险|两全保险|分红型|年金保险|保险|附加|定期寿险','',n)) for i,n in products.items()}
    files=sorted(f for f in ROOT.rglob('*') if f.suffix.lower() in {'.xls','.xlsb','.xlsx','.xlsm'} and not f.name.startswith('~$'))
    books=[scan(f) for f in files]
    summary=dict(file_count=len(books),unique=len(set(b['sha256'] for b in books)),read=dict(Counter(b['read'] for b in books)),formulas=sum(any(b['sheets'].values()) for b in books),matches=sum(bool(b['matches']) for b in books))
    print(summary)
    print('clues',[(b['name'][:16],b['clues']) for b in books if b['clues']])
    save('inventory.json',dict(summary=summary,products=[dict(id=i,name=n,exact=[b['name'] for b in books if i in b['matches']],check=[b['name'] for b in books if i in b['clues']]) for i,n in sorted(products.items())],books=books))

