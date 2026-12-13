"""Seal a new, detached copy of a completed export. No legacy DB or bucket mounts."""
from pathlib import Path
import shutil
import json
import sys
import live
from build import COHORT, APP
from export_reviewed import checksum, check, encode


def seal(root):
    metadata = json.loads((root/'manifest.json').read_bytes())
    check(metadata['engine'] == live.PINNED_ENGINE, 'engine changed')
    for path, expected in metadata['files'].items():
        check(checksum(root/path) == expected, path)
    for pid,(schema,rid,reg) in live.TARGETS.items():
        info = metadata['products'][str(pid)]
        check((info['schema'],info['release'],info['registration']) == (schema,rid,reg), 'version mismatch')
    dest = root/'app'
    dest.mkdir()
    for name in ('live.py','build.py','dividend_curve.py','dividend_curve_sources.py','evidence_policy.py',
                 'dividend_methods.py','dividend_prices.py','tk360_prices.py','tk360_prices.json',
                 'payment_options.py','payment_rules.json','normal_display.py','paired.py','product17.py','product20.py','product17-rules.json',
                 'index.html','app.js','style.css','published_server.py','published_mcp.py'):
        shutil.copyfile(APP/name,dest/name)
    js = dest/'app.js'
    js.write_text(js.read_text(encoding='utf-8').replace('正在读取隔离登记','正在读取已发布版本'),encoding='utf-8')
    # All note_layouts inputs, including supplementary prospectus versions.
    for folder in ('current-text-20261211-195538','prospectus-current-20261211'):
        for src in (COHORT/folder/'layouts').glob('*.json'):
            pid,doc,*_ = src.stem.split('-')
            allowed=metadata['products'].get(pid,{}).get('documents',{})
            if doc not in allowed:
                continue
            layout=json.loads(src.read_bytes())
            if str(layout.get('document_id'))!=doc or layout.get('source_sha256')!=allowed[doc]:
                continue
            target = root/'citations'/folder/'layouts'/src.name
            target.parent.mkdir(exist_ok=True,parents=True)
            shutil.copyfile(src,target)
            check(checksum(src)==checksum(target),'citation copy mismatch')
    shutil.copytree(live.ENGINE/'baoxian_api',root/live.ENGINE.name/'baoxian_api',
                    ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    seal = root/'seal.json'
    check(not seal.exists(), 'already sealed')
    seal.write_bytes(encode({p.relative_to(root).as_posix():checksum(p) for p in root.rglob('*') if p.is_file()}))
    print(checksum(seal))


if __name__ == '__main__':
    seal(Path(sys.argv[1]).resolve())
