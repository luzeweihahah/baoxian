"""Create a source-only review tree. Copy ordinary bytes without candidate metadata."""
import argparse
from pathlib import Path
import json
import re
import shutil

def digest(p):
    with p.open('rb') as f:
        import hashlib
        return hashlib.file_digest(f,'sha256').hexdigest()

def stage(src,dst):
    if dst.exists() or not src.is_dir():
        raise ValueError('use an existing PDF input tree and a fresh output directory')
    records=[]
    for path in sorted(src.glob('*/*.pdf')):
        product=path.parent.name
        if not re.fullmatch(r'[a-zA-Z0-9_-]+',product) or path.stem not in ('cash','rate','terms','brochure'):
            raise ValueError('ambiguous source name')
        out=dst/product/path.name
        out.parent.mkdir(parents=True,exist_ok=True)
        h=digest(path)
        shutil.copyfile(path,out)
        with out.open('rb') as inp:
            header=inp.read(1024)
        if h!=digest(out) or b'%PDF-' not in header:
            raise ValueError(path)
        records.append(dict(id=product,type=path.stem,sha256=h))
    if not records:raise ValueError('empty batch')
    f=dst/'sources.json'
    f.write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding='utf8')
    print(len(records),digest(f))
if __name__=='__main__':
    a=argparse.ArgumentParser()
    a.add_argument('src',type=Path)
    a.add_argument('dst',type=Path)
    p=a.parse_args()
    stage(p.src,p.dst)

