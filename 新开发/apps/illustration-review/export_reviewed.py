"""External cutover job. Freeze only exact reviewed versions and their matching files."""
import asyncio
import datetime
import gc
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import sys

import live
from audit_illustrations import request_for
from build import OUTPUT


def encode(value):
    def normalize(v):
        if isinstance(v, datetime.datetime):
            return v.isoformat()
        raise TypeError(type(v).__name__)
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), default=normalize).encode()


def check(ok, message):
    if not ok:
        raise ValueError(message)


def checksum(path):
    with path.open('rb') as fp:
        return hashlib.file_digest(fp, 'sha256').hexdigest()


def export(root):
    root.mkdir(parents=True, exist_ok=False)
    for sub in ('data', 'originals', 'published'):
        (root/sub).mkdir()
    archives = OUTPUT/'review-current'
    if not (archives/'catalog.json').is_file():
        archives = OUTPUT/'data'
    catalog = json.loads((archives/'catalog.json').read_bytes())
    check(sorted(i['id'] for i in catalog) == sorted(live.TARGETS), 'catalog mismatch')
    shutil.copyfile(archives/'catalog.json', root/'data/catalog.json')
    manifest = dict(engine=live.PINNED_ENGINE, products={}, files={})
    for pid, (schema, release, registration) in live.TARGETS.items():
        src = archives/f'{pid}.json'
        item = json.loads(src.read_bytes())
        check(item['id'] == pid, 'archive mismatch')
        shutil.copyfile(src, root/f'data/{pid}.json')
        for doc in item['documents']:
            name = f"originals/{int(doc['id'])}.pdf"
            check(doc['available'] and checksum(OUTPUT/name) == doc['sha'], name)
            shutil.copyfile(OUTPUT/name, root/name)
            check(checksum(root/name) == doc['sha'], 'copy mismatch')
        snapshot = live.snapshot(pid)
        opts = live.options(pid)
        check(snapshot['product_id'] == pid and snapshot['release_id'] == release
              and opts['release'] == release and opts['registration'] == registration
              and snapshot['publication']['status'] == 'published', 'version mismatch')
        payload = dict(options=opts, snapshot=snapshot)
        with gzip.open(root/f'published/{pid}.json.gz','wb', compresslevel=2) as stream:
            stream.write(encode(payload))
        info = dict(schema=schema, release=release, registration=registration, edition=snapshot['edition'],
                    documents={str(x['id']):x['sha'] for x in item['documents']},
                    rates=len(snapshot['rates']), cash=len(snapshot['cash_values']), checks=[])
        for doubled in (False,True):
            args = request_for(pid,0,doubled)
            result = live.run_trial(pid,args)
            case = result['case']
            check(case['tables'] and case['tables'][0]['rows'], 'empty trial')
            info['checks'].append(dict(request=args, tables=len(case['tables']),
                digest=hashlib.sha256(encode(case['tables'])).hexdigest(),
                guarantee=case.get('guarantee_status'), display=case.get('publication_status')))
            del result,case
        manifest['products'][str(pid)] = info
        print(pid,info['rates'],info['cash'],flush=True)
        del payload,snapshot
        live.snapshot.cache_clear()
        gc.collect()
    manifest['files'] = {p.relative_to(root).as_posix():checksum(p) for p in root.rglob('*') if p.is_file()}
    (root/'manifest.json').write_bytes(encode(manifest))
    print(checksum(root/'manifest.json'))


if __name__ == '__main__':
    export(Path(sys.argv[1]).resolve())

