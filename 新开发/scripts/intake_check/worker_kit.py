"""Shared I/O and registration wiring for isolated new-product builds. No benefit rules."""
import gzip
import hashlib
import importlib
import json
from pathlib import Path
import sys

DEV = Path(__file__).resolve().parents[2]
BATCH = DEV / 'verified-materials/batch50-20261212'
RELEASE = DEV / '.runtime/codex-cutover-20261212/release-04'
HANDOFF = DEV / '.runtime/lineage-review-20261212/handoff-31'
ENGINE = RELEASE / ('engine-' + json.loads((RELEASE / 'manifest.json').read_bytes())['engine']) / 'baoxian_api'


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def receipt(path):
    return dict(path=path.relative_to(DEV).as_posix(), sha256=sha(path.read_bytes()))


def block(evidence, layouts, source, index):
    b = layouts[source]['blocks'][index]
    key = f'{source}-{index}'
    evidence[key] = dict(source_ref=source, page=b['page_number'], quote=b['raw_text'],
                         reference=dict(block_id=b['block_id']))
    return key


def cell(evidence, source, table, row, col):
    key = f'{source}-p{table["page"]}-t{table["table_id"][:8]}-{row}-{col}'
    evidence[key] = dict(source_ref=source, page=table['page'], quote=table['grid'][row][col][0],
                         reference=dict(table_id=table['table_id'], row=row, column=col))
    return key


def role(artifact, collection, segment_id, coordinates):
    segment, = [s for s in artifact['result']['segments'] if s['id'] == segment_id]
    return dict(collection=collection, segment=segment_id, conditions=segment['conditions'],
                measure=segment['measure'], coordinate_keys=list(coordinates),
                source={k: artifact['source'][k] for k in
                        ('document_id', 'source_sha256', 'layout_sha256', 'payload_sha256')})


def load_live():
    """Run in a new process so the local, frozen review engine is unambiguous."""
    sys.path.insert(0, str(RELEASE / 'app'))
    import build
    if Path(build.__file__).resolve().parent != RELEASE / 'app':
        raise RuntimeError('请在独立进程导入候选引擎')
    build.OUTPUT, build.COHORT = RELEASE, RELEASE / 'citations'
    import live
    import published_hooks
    if Path(live.__file__).resolve().parent != RELEASE / 'app' or ENGINE.parent.name != 'engine-' + live.PINNED_ENGINE:
        raise RuntimeError('候选引擎与预览版不一致')
    published_hooks.install()
    return live


class Product:
    """Resolve the verified batch once per process. Use the merged brochure for refreshed products."""
    def __init__(self, pid):
        self.pid = int(pid)
        self.out = DEV / f'.runtime/intake-{self.pid}'
        catalog = json.loads((BATCH / 'catalog.json').read_bytes())
        self.product, = [p for p in catalog['products'] if p['id'] == self.pid]
        self.docs = {('brochure' if k == 'prospectus' else k): d
                     for k, d in self.product['documents'].items()}
        self.paths = {k: BATCH / d['layout'] for k, d in self.docs.items()}
        self.review = BATCH / self.docs['brochure']['review']
        self.merged = None
        manifest = HANDOFF / 'manifest.json'
        if manifest.exists():
            for m in json.loads(manifest.read_bytes())['products']:
                if m['product_id'] != self.pid:
                    continue
                d = self.docs['brochure']
                if (m['document_id'], m['source_sha256']) != (d['id'], d['sha256']):
                    raise ValueError('合并说明书的原件身份不匹配')
                self.paths['brochure'] = HANDOFF / m['file']
                self.merged = m['merged_sha256']
        if not self.merged and (RELEASE / f'published/{self.pid}.json.gz').exists():
            raise ValueError('已有登记缺少同版合并说明书，先核实换版来源')
        self.sources, self.bodies, self.layouts = {}, {}, {}

    def layout(self, ref):
        if ref not in self.layouts:
            doc, path = self.docs[ref], self.paths[ref]
            key = path.relative_to(DEV).as_posix()
            body = path.read_bytes()
            digest = sha(body)
            if ref == 'brochure' and self.merged and digest != self.merged:
                raise ValueError('合并说明书摘要不匹配')
            layout = json.loads(body)
            if (layout['source_sha256'], layout.get('document_id', doc['id'])) != (doc['sha256'], doc['id']):
                raise ValueError(f'{ref} 布局原件身份不匹配')
            self.layouts[ref], self.bodies[key] = layout, body
            self.sources[ref] = dict(document_id=doc['id'], document_version_id=layout['document_version_id'],
                                     layout_key=key, layout_sha256=digest, source_sha256=doc['sha256'],
                                     layout_version=layout['schema'], layout_semantic_sha256=layout.get('layout_sha256'))
        return self.layouts[ref]

    def read_sources(self):
        review = json.loads(self.review.read_bytes())
        if (review['product_id'], review['source_sha256']) != (self.pid, self.docs['brochure']['sha256']):
            raise ValueError('说明书复核身份不匹配')
        for ref, doc in self.docs.items():
            if sha((BATCH / doc['pdf']).read_bytes()) != doc['sha256']:
                raise ValueError(f'{ref} 文件摘要错误')
            self.layout(ref)
        self.identity = dict(product_id=self.pid, release_id=1, edition=self.sources['clause']['document_version_id'])
        return self.sources, self.bodies, self.layouts

    def project(self, rules, evidence, tables, rates, cash_values, options, *,
                registration=None, snapshot=None, source_refs=('clause', 'brochure')):
        """Project from the locked layouts. Pass product-specific settings explicitly."""
        from baoxian_api.full_illustration_runtime import project_registration
        from baoxian_api.illustration_rules import digest
        from baoxian_api.direct_addition import registered_addition_profiles

        definition = dict(**self.identity, schema='full-illustration-registration-v1',
                          release_package_sha256=rules['publication']['package_sha256'],
                          sources={k: self.sources[k] for k in source_refs}, evidence=evidence, tables=tables,
                          annual_adapters=rules['illustration_adapters'], **(registration or {}))
        definition.setdefault('pending', [])
        projected = project_registration(definition, self.bodies)
        reg = projected['registration']
        projected['receipt'] = dict(**self.identity, id=1, payload_sha256=digest(reg))
        snap = dict(**self.identity, **rules, rates=rates, cash_values=cash_values,
                    full_illustration_registration=projected, **(snapshot or {}))
        snap.setdefault('gaps', [])
        snap['scenario_axis_contracts'] = reg.get('scenario_axis_contracts') or {}
        if reg.get('addition_scenarios'):
            snap['direct_addition_profiles'] = registered_addition_profiles(projected)
        opts = dict(release=1, registration=1, **options)
        if reg.get('contract_term'):
            opts['contract'] = snap['contract_term'] = reg['contract_term']
        original = projected['published_tables']
        comparison = dict(mode='initial_registration', product=self.pid, original_snapshot_sha256=None,
                          base_receipt=receipt(BATCH / 'catalog.json'), merged_brochure=self.sources['brochure']['layout_sha256'],
                          mapping_sha256={s['layout_key']: s['layout_sha256'] for s in self.sources.values()},
                          prior_registration=None, candidate_registration=digest(reg), prior_cells=None,
                          candidate_cells=digest(original), table_count=len(original),
                          rows=sum(len(t['rows']) for t in original),
                          source_cells=sum(len(r['cells']) for t in original for r in t['rows']),
                          full_projection=True, missing_layouts={}, review=receipt(self.review))
        return dict(options=opts, snapshot=snap, comparison=comparison)

    def verify_and_save(self, live, package, verify, *, compresslevel=4):
        """Install hooks in the current process, run the product checks, then write the isolated files."""
        if not __debug__:
            raise RuntimeError('启用自测断言后再运行')
        pid = self.pid
        if (RELEASE / f'published/{pid}.json.gz').exists():
            raise ValueError('已有正式登记，换版走 review_refresh')
        if package['snapshot']['product_id'] != pid:
            raise ValueError('候选产品不匹配')
        blob = gzip.compress(encode(package), compresslevel=compresslevel, mtime=0)
        frozen = json.loads(gzip.decompress(blob))
        live.TARGETS[pid] = (f'intake_{pid}', 1, 1)
        live.published_data = {pid: frozen}.__getitem__
        live.snapshot.cache_clear()
        importlib.import_module(f'hooks{pid}').install()
        result = verify(frozen)
        if not result.get('trials'):
            raise ValueError('未提供试算结果')
        path = self.out / f'published/{pid}.json.gz'
        path.parent.mkdir(parents=True, exist_ok=True)
        result.update(package=dict(path=path.relative_to(DEV).as_posix(), sha256=sha(blob)),
                      engine=live.PINNED_ENGINE, product=self.product['name'])
        for file, data in ((path, blob), (self.out / 'verification.json', encode(result) + b'\n')):
            tmp = file.with_suffix(file.suffix + '.tmp')
            tmp.write_bytes(data)
            tmp.replace(file)
        print(f"#{pid} 自测 {len(result['trials'])} 组，投影 {package['comparison']['source_cells']} 格，{sha(blob)[:12]}")
