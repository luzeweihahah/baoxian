"""Read local OOXML cells, including cached values. No Excel execution or updates."""
from inventory import *
books=json.loads((HERE/'inventory.json').read_bytes())['books']
def rows(i, sheet, stop=0, path=ROOT):
    with zipfile.ZipFile(path/books[i]['name']) as z:
        st=shared(z)
        paths=sheets(z)
        k=list(paths)[sheet]
        with z.open(paths[k]) as f:
            for _,row in ET.iterparse(f):
                if not row.tag.endswith('}row'):continue
                n=int(row.get('r'))
                if stop and n>stop:return
                values={}
                for c in row.findall('{*}c'):
                    key=c.get('r').rstrip('0123456789')
                    v=c.findtext('{*}v')
                    if c.get('t')=='s' and v is not None:v=st[int(v)]
                    if c.get('t')=='inlineStr':v=''.join(j.text or '' for j in c.iterfind('.//{*}t'))
                    formula=c.findtext('{*}f')
                    if v is None and formula is None:continue
                    values[key]=(v,formula)
                row.clear()
                yield n,values
def show(i,k,stop=6,limit=9,form=False,start=0):
    print(i,list(books[i]['sheets'])[k])
    for n,v in rows(i,k,stop):
        if n<start:continue
        print(n,' '.join(c+'='+str(a)[:24]+('['+b[:120]+']' if b and form else '') for c,(a,b) in list(v.items())[:limit]))

