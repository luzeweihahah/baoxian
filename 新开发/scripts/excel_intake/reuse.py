"""Import immutable, same-PDF complete cash grids for large documents and revalidate separately."""
from common import *
import pypdfium2 as pdf
def materialize(i,record):
    f=input_file(i,'cash')
    dest=f.with_suffix('.parse.json')
    if dest.exists() or (record['pages']<300 and '--dense' not in sys.argv):return
    h=sha(f)
    check(h==record['source_sha256'],i)
    # Any cash job currently inside the parser owns its own result.
    running=set()
    for l in ('cash','long','medium','matrices','cash-small','compact','tail'):
        log=out/(l+'.log')
        if log.exists():
            last=log.read_text('utf8',errors='ignore').strip().splitlines()[-1:]
            if last and last[0].endswith(' cash start'):running.add(last[0].split()[0])
    if i in running:return
    t=record['termsno']
    for x in [*sorted((aud/'general-table-fixes-20261211').glob('*-full.json'),key=lambda p:p.stat().st_size),
              aud/'parsed'/t/'layout.json',aud/'association-watermark-rerun-20261211/association-isolated'/t/'layout.json']:
        if not x.exists():continue
        obj=read(x)
        if obj['source_sha256']!=h or obj['schema']!='mapping-input-v1':continue
        with pdf.PdfDocument(str(f)) as doc:count=len(doc)
        check([p['page'] for p in obj['pages']]==list(range(1,count+1)),i)
        if set(t['page'] for t in obj['tables']if t['grid'])!=set(range(1,count+1)):continue
        layout=f.with_suffix('.layout.json.gz')
        if dest.exists():return
        dump(layout,obj)
        dump(dest,dict(product=i,kind='cash',source_sha256=h,layout_gz_sha256=sha(layout),
               original_mapping_sha256=sha(x),original_path=x.relative_to(dev).as_posix(),mode='reused_hash_bound_mapping',
               pages=count,tables=len(obj['tables']),grids=sum(bool(t.get('grid'))for t in obj['tables']),status=obj.get('status')))
        print(i,count,x.name)
        return
if __name__=='__main__':
    for i,rec in products().items():materialize(i,rec)

