"""Mount verified offline intakes alongside a frozen read-only catalog in a separate process."""
from functools import lru_cache
from hashlib import sha256
import importlib
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
import argparse
import json
import sys

APP = Path(__file__).resolve().parent
DEV = APP.parents[1]
CUTOVER = DEV / '.runtime/codex-cutover-20261212'


def read(path):
    return json.loads(path.read_bytes())


class Preview:
    """A separate trial namespace. No writes to the edition, database, or real service."""
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.files = self.root/'preview'
        self.spec = spec = read(self.files/'intake.json')
        self.pid = pid = spec['product']
        self.base = base = CUTOVER/spec['base']['release']
        if sha256((base/'seal.json').read_bytes()).hexdigest() != spec['base']['sha256']:
            raise ValueError('基础版本已变更，请重新验收候选。')
        if 'live' in sys.modules:
            raise RuntimeError('请在独立进程挂载候选。')
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(base/'app'))
        import build
        build.OUTPUT, build.COHORT = base, base/'citations'
        import live
        import published_hooks
        published_hooks.install()
        self.live = live
        self.catalog = build.read(base/'data/catalog.json')
        self.path = self.root/f'published/{pid}.json.gz'
        self.overlays = {}
        candidates = {}
        for n in [*spec.get('include', []),pid]:
            if type(n) is not int or n in live.TARGETS:
                raise ValueError('新增产品不可覆盖原目录中的登记。')
            folder = self.root if n==pid else DEV/f'.runtime/intake-{n}'
            entry = read(folder/'preview/intake.json')
            path = folder/f'published/{n}.json.gz'
            if (entry['base']!=spec['base'] or entry['product']!=n or entry['entry']['id']!=n
                    or sha256(path.read_bytes()).hexdigest()!=entry['snapshot_sha256']):
                raise ValueError(f'候选包 #{n} 已变化，请重建演示存档。')
            candidates[n] = build.read(path)
            snapshot = candidates[n]['snapshot']
            receipt = snapshot['full_illustration_registration']['receipt']
            if (n, snapshot['release_id']) != (snapshot['product_id'], receipt['release_id']):
                raise ValueError('产品编号或登记版次不一致。')
            live.TARGETS[n] = ('offline_preview', receipt['release_id'], receipt['id'])
            build.PRODUCTS[n] = ('preview', '', True, '')
            self.overlays[n] = (folder/'preview',entry)
            self.catalog.append(entry['entry'])
        # Limit the original lookup to snapshots packaged with this edition.
        @lru_cache(maxsize=2)
        def load(product_id):
            if product_id not in live.TARGETS:
                raise ValueError('产品不在演示目录')
            item = candidates[product_id] if product_id in candidates else build.read(base/f'published/{product_id}.json.gz')
            s = item['snapshot']
            for key in ('coefficient_artifacts', 'coefficient_artifact_issues'):
                if key in s:
                    s[key] = {int(k):v for k,v in s[key].items()}
            return item
        live.published_data = load
        live.snapshot = getattr(live.snapshot, '__wrapped__', live.snapshot)
        for n in candidates:
            sys.path.insert(0, str(DEV/f'scripts/intake_{n}'))
            importlib.import_module(f'hooks{n}').install()
        self.catalog.sort(key=lambda p:p['id'])

    def search(self, query):
        return [item for item in self.catalog if query.casefold() in
                f"{item['id']}{item['company']}{item['name']}".casefold()]

    def item_path(self, pid):
        return (self.overlays[pid][0] if pid in self.overlays else self.base)/f'data/{pid}.json'

    def run_trial(self, pid, fields):
        result = self.live.run_trial(pid, fields)
        if pid in self.overlays:
            self.describe(result['case'], self.overlays[pid][1])
        return result

    def describe(self, case, spec):
        """Attach short formula text and document links without changing calculated values."""
        case['scopeNote'] = spec['scope']
        if not spec.get('cumulative'):
            return
        for table in case['tables']:
            for row in table['rows']:
                cells = dict(zip((col['column_key'] for col in table['columns']),row['cells'],strict=True))
                # Annual and cumulative premiums use the same rate row.
                annual = cells[spec['premium']]
                cumulative = cells[spec['cumulative']]
                if annual.get('original_cell') and not cumulative.get('gap'):
                    cumulative.setdefault('original_cell',annual['original_cell'])

    def serve(self, port):
        import serve
        # Reuse the same bounded, loopback-only handler and form as the other products.
        serve.run_trial = self.run_trial
        assets = {'/data/catalog.json':self.files/'data/catalog.json',
                  '/app.js':APP/'app.js','/style.css':APP/'style.css',
                  '/':self.files/'index.html', '/index.html':self.files/'index.html'}
        for pid, (folder, spec) in self.overlays.items():
            assets[f'/data/{pid}.json'] = self.item_path(pid)
            for doc in spec['documents']:
                assets[f"/originals/{doc['id']}.pdf"] = folder/f"originals/{doc['id']}.pdf"

        class Handler(serve.ReviewHandler):
            def translate_path(self, path):
                target = assets.get(urlsplit(path).path)
                return str(target) if target else super().translate_path(path)

        with ThreadingHTTPServer(('127.0.0.1',port), Handler) as server:
            print(f'http://127.0.0.1:{server.server_port}/?product={self.pid}',flush=True)
            server.serve_forever()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--port',type=int,default=8766)
    args = parser.parse_args()
    Preview(args.root).serve(args.port)
