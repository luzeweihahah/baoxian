"""Pin named inputs or a complete directory. Keep the reported digest outside this directory."""
from pathlib import Path
from hashlib import file_digest
import sys,json,argparse
def sha(p):
    with p.open('rb')as f:return file_digest(f,'sha256').hexdigest()
def snapshot(root,globs):
    files=set(f for g in globs for f in root.glob(g) if f.is_file())
    if not files:raise ValueError('empty set')
    if any(f.is_symlink() or not f.resolve().is_relative_to(root.resolve())for f in files):raise ValueError('unexpected link')
    return {f.relative_to(root).as_posix():sha(f)for f in sorted(files)}
def make(root,globs,dst):
    if dst.resolve().is_relative_to(root.resolve()):raise ValueError('store pin separately')
    payload=dict(patterns=globs,files=snapshot(root,globs))
    dst.parent.mkdir(parents=True,exist_ok=True)
    with dst.open('x',encoding='utf8')as f:json.dump(payload,f,sort_keys=True,ensure_ascii=False)
    return sha(dst)
def verify(root,dst,pin):
    if sha(dst)!=pin:raise ValueError('freeze receipt changed')
    meta=json.loads(dst.read_bytes())
    if snapshot(root,meta['patterns'])!=meta['files']:raise ValueError('frozen inputs changed')
    return len(meta['files'])
if __name__=='__main__':
    a=argparse.ArgumentParser()
    a.add_argument('root',type=Path)
    a.add_argument('receipt',type=Path)
    a.add_argument('--match',action='append')
    a.add_argument('--verify')
    n=a.parse_args()
    print(verify(n.root,n.receipt,n.verify) if n.verify else make(n.root,n.match or ['**/*'],n.receipt))

