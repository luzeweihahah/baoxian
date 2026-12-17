"""Build a local comparison bundle. No publication, credentials, or database access."""
import argparse
import gc
import gzip
import hashlib
import json
import os
from pathlib import Path
import sys

import brochure
import evidence
import numeric
import pin

ROOT = pin.DEV
OUT = pin.OUT.parent
BASE = pin.CUT / "release-03"
ARCHIVE = ROOT / "verified-materials/batch50-20261212"
sys.path.insert(0, str(evidence.ENGINE))
from baoxian_api.full_illustration_contract import validate_registration
from baoxian_api.full_illustration_runtime import project_registration


def read(path):
    return json.loads(path.read_bytes())


def digest(obj):
    data = json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def check(value, reason):
    if not value:
        raise ValueError(reason)


def layout_files(pid, registration, documents):
    bodies, missing = {}, {}
    for ref, source in registration['sources'].items():
        key = source['layout_key']
        options = [ROOT / key]
        options.extend(ARCHIVE / d['layout'] for d in documents.values()
                       if d['id'] == source['document_id'] and d.get('layout'))
        if (pid, ref) == (114, 'coefficient'):
            options.append(OUT / 'coeff114/coefficient-layout.json')
        for opt in options:
            if opt.is_file() and pin.sha(opt) == source['layout_sha256']:
                bodies[key] = opt.read_bytes()
                break
        else:
            missing[ref] = source['layout_sha256']
    return bodies, missing


def rebind_preview(snapshot):
    """Keep the preview's plan arguments on the registration, before deriving cash profiles."""
    preview = snapshot.get('review_preview') or {}
    if preview.get('revision') != '17-normal-illustration-preview-v3':
        return
    check(snapshot['product_id'] == 17, 'wrong preview product')
    reg = snapshot['full_illustration_registration']['registration']
    base, = [a['facts'] for a in reg['annual_adapters'] if a['result_key'] == 'normal.death']
    plan, = [p for p in snapshot['benefit_registry']['bindings']
             if p['product_id'] == 17 and p['result_key'] == 'normal.addition_death']
    def inputs(expr):
        if isinstance(expr, dict):
            for item in expr.values():
                yield from inputs(item)
        elif isinstance(expr, list):
            if expr and expr[0] == 'fact':
                yield expr[1]
            for item in expr:
                yield from inputs(item)
    required = set(inputs(plan['branches']))
    # Both formulas use policy-year start age and the same payment term.
    # Preserve the addition-specific cash and cumulative result paths.
    for profile in reg['cash_scenarios']:
        binding = profile['result_bindings']['addition_death_benefit']
        check(binding['result_key'] == plan['result_key'], 'unexpected addition plan')
        available = {**binding['facts'], **base}
        facts = {k: available[k] for k in sorted(required)}
        prior, = [x for x in snapshot['fixed_cash_profiles'] if x['scenario_id'] == profile['scenario_id']]
        check(prior['result_bindings']['addition_death_benefit']['facts'] == facts,
              'cash preview disagrees with the registered annual facts')
        binding['facts'] = facts


def rebind(pid, snapshot):
    """Repeat the derived projections of FullIllustrationPublication.wrap_reader."""
    import fixaxis
    from baoxian_api.full_illustration_cash import registered_cash_profiles
    from baoxian_api.direct_addition import registered_addition_profiles
    fir = snapshot['full_illustration_registration']
    reg = fir['registration']
    rebind_preview(snapshot)
    snapshot['contract_term'] = reg.get('contract_term')
    snapshot['scenario_axis_contracts'] = reg.get('scenario_axis_contracts', {})
    if reg['annual_adapters']:
        snapshot['illustration_adapters'] = reg['annual_adapters']
    result = {}
    for field, derive in [('fixed_cash_profiles', registered_cash_profiles),
                          ('direct_addition_profiles', registered_addition_profiles)]:
        old = snapshot.get(field, [])
        profiles = derive(fir)
        check(sorted(x['scenario_id'] for x in old) == sorted(x['scenario_id'] for x in profiles),
              ('scenario coverage', pid, field))
        if profiles:
            result[field] = dict(count=len(profiles), before=digest(old), after=digest(profiles))
            if pid == 264 and field == 'direct_addition_profiles':
                fixaxis.apply(pid, snapshot)
                check(snapshot[field] == profiles, ('independent profile check', pid))
            snapshot[field] = profiles
    return result


def rebuild(pid, dest, documents, pins):
    path = BASE / f"published/{pid}.json.gz"
    source_sha = pin.sha(path)
    check(source_sha == pins['files'][path.relative_to(ROOT).as_posix()], ('source changed', pid))
    with gzip.open(path, 'rb') as stream:
        package = json.load(stream)
    snapshot = package['snapshot']
    fir = snapshot['full_illustration_registration']
    old = fir['registration']
    old_reg = digest(old)
    old_cells = digest(fir['published_tables'])
    receipt = dict(fir['receipt'])
    for module in (numeric, brochure, evidence):
        module.apply(pid, snapshot)
    rebuilt = rebind(pid, snapshot) if dest.name != 'candidate' else {}
    reg = validate_registration(fir['registration'])
    check(reg['product_id'] == pid and reg['release_id'] == receipt['release_id'], ('release', pid))
    bodies, missing = layout_files(pid, reg, documents)
    check(not missing, ('unknown layout', pid, missing))
    tables = fir['published_tables']
    projected = project_registration(reg, bodies)
    check(projected['published_tables'] == tables, ('projection', pid))
    layout = json.loads(bodies[reg['sources']['brochure']['layout_key']])
    grids = {x['table_id']: x for x in layout['tables']}
    slots = 0
    for table in tables:
        for row in table['rows']:
            for value in row['cells'].values():
                loc = value['location']
                grid = grids[loc['table_id']]
                check((grid['page'], grid['grid'][loc['row']][loc['column']][0]) ==
                      (loc['page'], value['raw']), ('raw cell mismatch', pid, loc))
                slots += 1
    maps = [OUT / group / f"{pid}.map.json.gz" for group in ('brochure','evidence')]
    maps.append(OUT/'numeric'/f'{pid}.json')
    # The production receipt remains the lookup identity for the old snapshot.
    # An isolated overlay has its own hashes, never a fabricated approval.
    change = dict(mode='isolated_overlay', product=pid, original_snapshot_sha256=source_sha,
                  base_receipt=receipt, merged_brochure=reg['sources']['brochure']['layout_sha256'],
                  mapping_sha256={p.relative_to(OUT).as_posix():pin.sha(p) for p in maps},
                  prior_registration=old_reg, candidate_registration=digest(fir['registration']),
                  prior_cells=old_cells, candidate_cells=digest(tables), table_count=len(tables),
                  rows=sum(len(t['rows']) for t in tables), source_cells=slots,
                  full_projection=not missing, missing_layouts=missing)
    if rebuilt:
        change['profiles'] = rebuilt
    package['comparison'] = change
    final = dest / 'published' / path.name
    tmp = final.with_suffix('.building')
    # Preserve insertion order: some consumers iterate registered columns and references.
    with tmp.open('wb') as stream:
        with gzip.GzipFile(filename='', mode='wb', fileobj=stream, compresslevel=2, mtime=0) as gz:
            gz.write(json.dumps(package, allow_nan=False, ensure_ascii=False, separators=(',', ':')).encode())
    os.replace(tmp, final)
    return dict(change, candidate_sha256=pin.sha(final))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--products', type=int, nargs='+')
    parser.add_argument('--name', default='candidate-final')
    args = parser.parse_args()
    if not args.name.startswith('candidate') or not args.name.replace('-', '').isalnum():
        parser.error('Use a candidate name, e.g. candidate-v2')
    pin.freeze()
    pins = read(pin.OUT / 'pins.json')
    dest = OUT / args.name
    (dest / 'published').mkdir(exist_ok=True, parents=True)
    ids = pins['products']
    order = list(dict.fromkeys([315,415,317,162,262,167,264,17,214,215,220,114,115,*ids]))
    selected = args.products or order
    check(set(selected).issubset(ids), 'unexpected product')
    docs = {v['id']: v['documents'] for v in read(ARCHIVE / 'catalog.json')['products']}
    mapping = {r['product_id']:r for r in read(evidence.HAND / 'manifest.json')['products']}
    gc.disable()
    for pid in selected:
        rec = rebuild(pid, dest, docs[pid], pins)
        check(rec['merged_brochure']==mapping[pid]['merged_sha256'], ('stale brochure', pid))
        (dest/f'{pid}.json').write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding='utf8')
        print(pid, rec['source_cells'], list(rec['missing_layouts']), flush=True)
        gc.collect()
    if all((dest/f'{p}.json').exists() for p in ids):
        result = {pid:read(dest/f'{pid}.json') for pid in ids}
        for pid, rec in result.items():
            check(rec['candidate_sha256']==pin.sha(dest/f'published/{pid}.json.gz'), ('candidate drift',pid))
        totals = {k:sum(r[k] for r in result.values()) for k in ['table_count','rows','source_cells','full_projection']}
        audit = dict(mode='offline_only', base=pins['active'], pins=pin.sha(pin.OUT/'pins.json'),
                     handoff=evidence.PIN, products=result, totals=totals)
        (dest/'comparison.json').write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding='utf8')
        print(len(ids), totals)


if __name__ == '__main__':
    main()
