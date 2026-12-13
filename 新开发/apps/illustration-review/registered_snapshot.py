"""Decode immutable registered data only after verifying the edition at startup."""
from functools import lru_cache
from build import OUTPUT as ROOT, read
import gzip
import json

manifest=read(ROOT/'manifest.json')
products=manifest['products']
basis=read(ROOT/'cases167/cases.json') if (ROOT/'cases167/cases.json').exists() else {}


@lru_cache(maxsize=2)
def unpack(pid):
    info = products[str(pid)]
    data = (ROOT/f'published/{pid}.json.gz').read_bytes()
    record = json.loads(gzip.decompress(data))
    s = record['snapshot']
    # JSON object names are strings. These two engine indexes use integer artifact ids.
    for key in ('coefficient_artifacts','coefficient_artifact_issues'):
        if key in s:
            items = s[key]
            if any(str(int(k)) != k or int(k)<1 for k in items):
                raise RuntimeError('invalid coefficient reference')
            s[key] = {int(k):v for k,v in items.items()}
    if any(v is not None and v['artifact_id']!=k for k,v in s.get('coefficient_artifacts',{}).items()):
        raise RuntimeError('coefficient reference mismatch')
    receipt = s['full_illustration_registration']['receipt']
    if (s['edition'] != info['edition'] or s['product_id'] != pid
            or receipt['id'] != info['registration'] or receipt['release_id'] != info['release']):
        raise RuntimeError('version mismatch')
    if s.get('edition') == basis.get('edition'):
        s['_brochure_basis']=basis
    return record
