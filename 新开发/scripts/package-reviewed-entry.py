"""Package maintained web and business sources against approved product data and a pinned engine."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys

dev = Path(__file__).resolve().parents[1]
state = dev/'.runtime/codex-cutover-20261212'
area = dev/'.runtime/ordinary33'
backend = dev/'apps/backend-python/baoxian_api'
web = dev/'apps/illustration-review'
candidate = dev/'scripts/ordinary33'


def load(path):
    return json.loads(path.read_bytes())


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def save(path, data):
    path.parent.mkdir(exist_ok=True,parents=True)
    with path.open('x',encoding='utf8') as f:
        json.dump(data,f,ensure_ascii=False,separators=(',',':'))


def package(name):
    if not re.fullmatch('release-[0-9]+',name):
        raise ValueError('Invalid release name')
    base = load(state/'active.json')
    prior = state/base['release']
    if digest(prior/'seal.json') != base['sha256'] or load(state/('accepted-'+base['sha256']))['edition'] != base['sha256']:
        raise ValueError('Expected a verified active edition')
    root = state/name
    checks = state/('checks-'+name)
    preview = area/('preview-'+name)
    old = load(area/'active.json') if (area/'active.json').exists() else dict(release='bundle',sha256=digest(area/'bundle/seal.json'))
    origin = area/old['release']
    if origin.parent!=area or digest(origin/'seal.json') != old['sha256']:
        raise ValueError('Candidate changed')
    if any(x.exists() for x in (root,checks,preview)):
        raise FileExistsError('Choose a new edition. Never replace a sealed version.')
    sys.path.insert(0,str(web))
    from calculation import routing
    engine = next(prior.glob('engine-*/baoxian_api')).relative_to(prior)
    # The fixed engine is an input dependency. Maintained sources take precedence.
    sources = {'app/'+p.name:p for p in web.iterdir() if p.name in {
        'app.js','style.css','index.html','published_server.py','published_mcp.py','product_chat.js',
        'product_chat.css','product_tools.js','published_chat.py','annual_rates.json','build.py','live.py','product17.py',
        'product20.py','product17-rules.json','payment_rules.json','tk360_prices.json','tk360_prices.py',
        'dividend_curve.py','dividend_curve_sources.py','dividend_methods.py','dividend_prices.py',
        'evidence_policy.py','normal_display.py','paired.py','payment_options.py','calculation.py',
        'registered_rules.py','registered_snapshot.py','brochure_basis.py','settlement_review.py','edition_notes.py'}}
    sources.update({(engine/p.name).as_posix():p for p in (web/'engine').glob('*.py')})
    sources.update({(engine/n).as_posix():backend/n for n in
                    ('insurance_conversation.py','insurance_gateway.py','published_turn.py')})
    sources[(engine/'agent_runtime/numeric_table_model.py').as_posix()]=backend/'agent_runtime/numeric_table_model.py'
    sources['app/local_delivery.py']=backend/'local_delivery.py'
    manifest=load(prior/'manifest.json')
    manifest['previous_edition']=base
    modules={item['module'] for item in manifest['products'].values() if 'module' in item}
    for file in ['bridge.py',*(m+'/module.py' for m in modules)]:
        sources['app/dividend16/'+file]=dev/'scripts/dividend16'/file
    hashes={k:v for k,v in load(prior/'seal.json').items() if k!='manifest.json' and not k.startswith('app/')}
    for file in sorted(hashes.keys()|sources.keys()):
        dst=root/file
        dst.parent.mkdir(exist_ok=True,parents=True)
        shutil.copyfile(sources.get(file,prior/file),dst)
        if file in sources:
            hashes[file]=digest(dst)
    manifest['routing']=routing(root,manifest['products'])
    manifest['files']=hashes
    save(root/'manifest.json',manifest)
    save(root/'seal.json',{**hashes,'manifest.json':digest(root/'manifest.json')})
    pin=dict(release=name,sha256=digest(root/'seal.json'))
    save(checks/'pin.json',pin)
    save(checks/'prior/active.json',base)
    save(checks/'prior/candidate.json',old)
    for file in load(origin/'seal.json'):
        if not file.startswith(('worker/','data/')) and file!='inputs.json':
            continue
        dst=preview/file
        dst.parent.mkdir(exist_ok=True,parents=True)
        shutil.copyfile(origin/file,dst)
    sys.path.insert(0,str(candidate))
    from ui import render
    render(preview/'web')
    preview_sources(preview)
    save(preview/'seal.json',{f.relative_to(preview).as_posix():digest(f)
                             for f in sorted(preview.rglob('*')) if f.is_file()})
    save(checks/'candidate.json',dict(release=preview.name,sha256=digest(preview/'seal.json')))
    print(pin)


def preview_sources(preview):
    from calculation import routing
    items=load(preview/'inputs.json')['products']
    save(preview/'routing.json',routing(preview,items,preview=True))
    app=preview/'app'
    app.mkdir(exist_ok=True)
    for p in (candidate/'serve.py',backend/'local_delivery.py',web/'calculation.py'):
        shutil.copyfile(p,app/p.name)
    for file in ['bridge.py',*(k+'/module.py' for k in {x['module'] for x in items.values()})]:
        dst=app/'ordinary33'/file
        dst.parent.mkdir(exist_ok=True,parents=True)
        shutil.copyfile(candidate/file,dst)


if __name__=='__main__':
    package(sys.argv[1])
