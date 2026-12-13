"""Read-only view of product delivery. Each service exposes its own approved scope."""
import json
import re
from collections import Counter
from pathlib import Path

import httpx


def search(rows, query):
    key = query.strip().removeprefix('#').strip().casefold()
    if not key:
        return rows if not query.strip() else []
    if key.isdecimal() or re.match(r'^[0-9a-f]{8}-', key):
        return [p for p in rows if key in (str(p['id']), str(p.get('source_id', '')).casefold())]
    return [p for p in rows if any(key in p[k].casefold() for k in ('name', 'company'))]


def catalog_rows(catalog, registrations, version, edition, *, preview=False):
    rows = []
    for item in catalog:
        p = registrations[str(item['id'])]
        info = dict(state='candidate' if preview else 'published',
                    label='候选待独立验收' if preview else '正式发布',
                    version=version, bundle=edition, sourceId=str(item.get('source_id', item['id'])),
                    productEdition=None if preview else p['edition'],
                    registration=None if preview else p['registration'],
                    capabilities=dict(illustration='conditional', evidence='originals',
                                      benefits='not_offered', quote='conditional',
                                      years='table_only' if preview else 'conditional'),
                    archivePartial=bool(item.get('partial')))
        rows.append(dict(item, delivery=info))
    return rows


def _read(p):
    return json.loads(p.read_bytes())


def _channel(folder, pin, port, preview):
    edition = pin['sha256']
    rows = _read(folder/'data/catalog.json')
    records = _read(folder/('inputs.json' if preview else 'manifest.json'))['products']
    rows = catalog_rows(rows, records, pin['release'], edition, preview=preview)
    with httpx.Client(trust_env=False, timeout=1.5) as client:
        try:
            status = client.get(f'http://127.0.0.1:{port}/health').raise_for_status().json()
            ready = (status['status'] == 'ok' and status['products'] == len(rows)
                     and status['candidate' if preview else 'edition'] == edition
                     and (status.get('published') is False if preview else
                          (folder.parent/('accepted-'+edition)).is_file()))
        except (httpx.HTTPError, ValueError, KeyError):
            ready = False
    for item in rows:
        item['delivery']['ready'] = ready
        if ready:
            item['delivery']['url'] = f"http://127.0.0.1:{port}/?product={item['id']}&mode=archive"
    return rows


def delivery_view(dev, items, storage):
    """Join active pointers to their actual listeners, never merge their availability flags."""
    state = dev/'.runtime/codex-cutover-20261212'
    preview = dev/'.runtime/ordinary33'
    active = _read(state/'active.json')
    candidate = _read(preview/'active.json')
    published = _channel(state/active['release'], active, 5173, False)
    candidates = _channel(preview/candidate['release'], candidate, 8733, True)
    index = {r['id']:r for r in published + candidates}
    if len(index) != len(published)+len(candidates):
        raise ValueError('正式和候选目录编号重复')
    for row in _read(dev/'verified-materials/batch50-20261212/catalog.json')['products']:
        index.setdefault(row['id'], dict(row, delivery=dict(state='pending', label='待接入',
                                                          sourceId=str(row['id']), ready=False)))
    if active != _read(state/'active.json') or candidate != _read(preview/'active.json'):
        raise ValueError('正在换版，请刷新')
    ptrs = storage.published_ids()
    for item in items:
        rec = index.get(item['id'])
        info = dict(state='outside', label='两批外', ready=False)
        if rec:
            if rec['name'].strip() != item['name'].strip() or rec['company'].strip() != item['companyName'].strip():
                info = dict(state='conflict', label='编号与名称或法人不一致，需核对', ready=False)
            else:
                info = dict(rec['delivery'])
        info['development'] = '有发布指针，按条件核验' if item['id'] in ptrs else '未发布'
        item['delivery'] = info
    return dict(counts=dict(Counter(v['delivery']['state'] for v in index.values())),
                release=active['release'], pointerCount=len(ptrs),
                available=sum(bool(v['delivery']['ready']) for v in published),
                candidateAvailable=sum(bool(v['delivery']['ready']) for v in candidates),
                mapped=[dict(id=r['id'], name=r['name'], **r['delivery']) for r in published
                        if r['delivery']['sourceId'] != str(r['id'])])
