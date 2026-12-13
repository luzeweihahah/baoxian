"""Trace one registered leaf to its formula, brochure cell and optional saved display."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path


def select(items, description):
    matches = list(items)
    if len(matches) != 1:
        raise ValueError(f'{description} 匹配 {len(matches)} 条，需要唯一匹配。')
    return matches[0]


def pick(row, *keys):
    return {k: row[k] for k in keys if k in row and row[k] is not None}


def table_for(tables, key, case_id):
    return select((t for t in tables if t['table_key'] == key
                   and (case_id is None or t.get('case_id') == case_id)),
                  f'表 {key}，案例 {case_id or "未指定"}')


def find_year(rows, key, year):
    found = [r for r in rows if r[key] == year]
    return select(found, f'年度 {year}') if found else None


def fact_names(expr):
    if isinstance(expr, list):
        if len(expr) > 1 and expr[0] == 'fact':
            yield expr[1]
        else:
            for item in expr:
                yield from fact_names(item)


def formula(snapshot, binding, branch_id, default_scenario, table):
    result_key = binding.get('result_key')
    source = 'column'
    profile_id = None
    if binding.get('kind') == 'metric':
        path = binding.get('scenario_paths', {}).get(default_scenario, binding['path'])
        # The profile's result binding supplies the actual facts, which can differ
        # from an older registration copied into the same snapshot.
        if len(path) == 3 and path[:2] == ['row', 'fixed_cash']:
            scenario_id = table['conditions'].get('dividend_scenario_id')
            profiles = [p for p in snapshot.get('fixed_cash_profiles', [])
                        if scenario_id and p['scenario_id'] == scenario_id]
            if profiles:
                profile = select(profiles, '固定现金情景')
                nested = (profile.get('result_bindings') or {}).get(path[-1])
                if nested and nested.get('kind') == 'benefit_result':
                    binding = nested
                    result_key = nested['result_key']
                    source = 'fixed_cash_profile'
                    profile_id = scenario_id
        if len(path) == 2 and path[0] == 'guaranteed' and path[1] in (
                'benefit', 'cumulative_benefit', 'death_benefit'):
            options = [a for a in snapshot.get('illustration_adapters') or []
                       if a.get('product_id', snapshot['product_id']) == snapshot['product_id']
                       and a.get('edition') == snapshot.get('edition') and a['metric'] == path[1]]
            if options:
                binding = select(options, '同版年度适配')
                result_key = binding['result_key']
                source = 'annual_adapter'
    if not result_key:
        if branch_id:
            raise ValueError('该列未直接绑定给付结果。请先沿 path 或 components 查直接依赖列。')
        return None
    plans = snapshot['benefit_registry']['bindings']
    plan = select((p for p in plans if p['result_key'] == result_key
                   and p['product_id'] == snapshot['product_id']), f'结果 {result_key}')
    form = select((f for f in snapshot['formulas'] if f['id'] == plan['formula_id']),
                  f'公式 {plan["formula_id"]}')
    info = pick(form, 'id', 'title', 'document_id')
    info.update(via=source, result_key=result_key)
    if profile_id:
        info['profile_id'] = profile_id
        rules = snapshot['full_illustration_registration']['registration']['cash_scenarios']
        rule = select((r for r in rules if r['scenario_id'] == profile_id), '固定现金登记')
        origin = (rule.get('result_bindings') or {}).get(path[-1]) or {}
        info['same_registered_facts'] = origin.get('facts') == binding.get('facts')
    info['pages'] = sorted({p['page_number'] for p in form.get('evidence_pages', [])
                            if p.get('page_number') is not None})
    info['branches'] = [b['id'] for b in plan['branches']]
    if branch_id:
        branch = select((b for b in plan['branches'] if b['id'] == branch_id), '公式分支')
        info['branch'] = pick(branch, 'when', 'amount')
        names = set(fact_names([branch['when'], branch['amount']]))
        info['bound_facts'] = pick(binding.get('facts', {}), *sorted(names))
        info['other_facts'] = sorted(names - info['bound_facts'].keys())
    return info


def source_check(directory, pid, source):
    manifest = json.loads((directory / 'manifest.json').read_bytes())
    row = select((r for r in manifest['products'] if r['product_id'] == pid), '交接清单')
    path = (directory / row['file']).resolve()
    if not path.is_relative_to(directory.resolve()):
        raise ValueError('交接文件超出清单所在目录。')
    if hashlib.sha256(path.read_bytes()).hexdigest() != row['merged_sha256']:
        raise ValueError('交接布局文件内容与清单不符。')
    if (row['document_id'], row['source_sha256']) != (source['document_id'], source['source_sha256']):
        state = 'different_document'
    elif source['layout_sha256'] == row['merged_sha256']:
        state = 'merged_layout'
    elif source['layout_sha256'] == row.get('previous_registration_layout_sha256'):
        state = 'previous_layout'
    else:
        state = 'other_layout'
    out = dict(document=row['document_id'], mode=row['mode'], layout_relation=state,
               merged_sha256=row['merged_sha256'])
    if state == 'previous_layout':
        out['previous_layout_check'] = row.get('registered_check')
    return out


def archived(directory, pid, scenario, table, column, year, snapshot):
    item = json.loads((directory / f'{pid}.json').read_bytes())
    if item['id'] != pid or not 1 <= scenario <= len(item['scenarios']):
        raise ValueError('存档产品或场景序号不匹配。')
    case = item['scenarios'][scenario - 1]
    key, cid = table['table_key'], table.get('case_id')
    result = dict(scenario=scenario, **pick(case, 'release_id', 'trialInputs', 'publication_status'))
    ref = table['source_ref']
    src = snapshot['full_illustration_registration']['registration']['sources'][ref]
    observed = case.get('sources', {}).get(ref) or {}
    keys = ('document_id', 'source_sha256', 'layout_sha256')
    result['same_release_and_source'] = (
        case.get('release_id') == snapshot['release_id']
        and all(src.get(k) and observed.get(k) == src[k] for k in keys))
    matches = [t for t in case['tables'] if (t['table_key'], t.get('case_id')) == (key, cid)]
    if not matches:
        return {**result, 'status': 'table_not_in_scenario'}
    target = select(matches, '存档表')
    positions = [i for i, col in enumerate(target['columns']) if col['column_key'] == column['column_key']]
    if not positions:
        return {**result, 'status': 'column_not_in_scenario'}
    idx = select(positions, '存档列')
    result['label'] = target['columns'][idx]['label']
    row = find_year(target['rows'], 'year', year)
    if row is None:
        return {**result, 'status': 'year_not_in_scenario'}
    cell = row['cells'][idx]
    result['cell'] = pick(cell, 'amount', 'value', 'status', 'gap', 'reason', 'display_origin')
    if cell.get('calculation'):
        result['calculation'] = pick(cell['calculation'], 'status', 'amount', 'difference', 'reason')
    if cell.get('ordinary_comparison'):
        result['ordinary_comparison'] = pick(cell['ordinary_comparison'], 'result_key', 'amount')
    if cell.get('formula_trace'):
        result['formula_trace'] = pick(cell['formula_trace'], 'result_key', 'branch_id', 'used_facts')
    return result


def trace(snapshot, args):
    reg = snapshot['full_illustration_registration']
    spec = reg['registration']
    pid = args.product
    if snapshot['product_id'] != pid or spec['product_id'] != pid:
        raise ValueError('快照或登记产品编号不匹配。')
    out = dict(product=pid, release=snapshot['release_id'], registration=reg['receipt']['id'])
    if not args.table:
        out['tables'] = [dict(table=t['table_key'], case=t.get('case_id'),
                              columns=len(t['columns']), pages=sorted({r['page'] for r in t['regions']}))
                         for t in spec['tables']]
        return out
    table = table_for(spec['tables'], args.table, args.case)
    out.update(pick(table, 'table_key', 'case_id', 'conditions'))
    source = spec['sources'][table['source_ref']]
    out['source'] = pick(source, 'document_id', 'layout_sha256')
    if args.handoff:
        out['handoff'] = source_check(args.handoff, pid, source)
    if not args.column:
        out['columns'] = [pick(c, 'column_key', 'label') for c in table['columns']]
        return out
    col = select((c for c in table['columns'] if c['column_key'] == args.column), '登记列')
    out['column'] = pick(col, 'column_key', 'headers', 'category', 'rounding')
    b = col['binding']
    out['binding'] = {k: v for k, v in pick(b, 'kind', 'path', 'components', 'result_key',
                                             'scenario_paths', 'reason').items() if v}
    if b.get('published_display'):
        out['binding']['published_display'] = b['published_display'].get('strategy', 'fallback')
    scenario = table['conditions'].get('dividend_scenario') or 'published'
    if b.get('scenario_paths'):
        out['binding']['registered_path'] = b['scenario_paths'].get(scenario, b['path'])
    plan = formula(snapshot, b, args.branch, scenario, table)
    if plan:
        out['formula'] = plan
    if args.year is not None:
        original = table_for(reg['published_tables'], args.table, table.get('case_id'))
        row = find_year(original['rows'], 'policy_year', args.year)
        out['policy_year'] = args.year
        if row is None:
            out['registered_cell'] = {'status': 'year_not_registered'}
        else:
            cell = row['cells'].get(args.column)
            out['registered_cell'] = (pick(cell, 'raw', 'location', 'status')
                                      if cell else {'status': 'cell_not_registered'})
        if args.archive_root:
            out['archive'] = archived(args.archive_root, pid, args.scenario, table, col, args.year, snapshot)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot-root', type=Path, required=True, help='Directory containing published/')
    parser.add_argument('--product', required=True, type=int)
    parser.add_argument('--table', help='Exact table_key. Omit to list tables.')
    parser.add_argument('--case', help='Exact case_id for a repeated table key')
    parser.add_argument('--column', help='Exact column_key. Omit to list columns.')
    parser.add_argument('--branch', help='Expand one branch and only the facts used by that branch')
    parser.add_argument('--year', type=int, help='Policy year, including an explicitly requested year zero')
    parser.add_argument('--archive-root', type=Path, help='Separate saved display directory with <id>.json')
    parser.add_argument('--scenario', type=int, help='Saved display scenario number from 1')
    parser.add_argument('--handoff', type=Path, help='Directory containing the merged brochure manifest')
    args = parser.parse_args()
    if (args.case or args.column or args.handoff) and not args.table:
        parser.error('--case, --column and --handoff require --table')
    if (args.branch or args.year is not None) and not args.column:
        parser.error('--branch and --year require --column')
    if args.archive_root is not None or args.scenario is not None:
        if not args.archive_root or args.scenario is None or args.year is None:
            parser.error('use --archive-root, --scenario and --year together')
    path = args.snapshot_root / 'published' / f'{args.product}.json.gz'
    try:
        with gzip.open(path, 'rb') as stream:
            bundle = json.load(stream)
        result = trace(bundle['snapshot'], args)
        if bundle.get('comparison', {}).get('mode') == 'isolated_overlay':
            result['version'] = 'isolated_overlay'
            result['base_release'] = result.pop('release')
            result['base_registration'] = result.pop('registration')
            result['candidate_registration_sha256'] = bundle['comparison']['candidate_registration']
            root = args.snapshot_root.resolve()
            if (root / 'seal.json').is_file():
                seal = (root / 'seal.json').read_bytes()
                expected = json.loads(seal).get(f'published/{args.product}.json.gz')
                if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                    raise ValueError('产品快照与正式封装摘要不一致。')
                edition = hashlib.sha256(seal).hexdigest()
                result.update(version='sealed_snapshot', bundle=root.name, edition=edition)
                pointer = root.parent / 'active.json'
                if pointer.is_file():
                    active = json.loads(pointer.read_bytes())
                    result['active_and_accepted'] = (
                        (active.get('release'), active.get('sha256')) == (root.name, edition)
                        and (root.parent / ('accepted-' + edition)).is_file())
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, separators=(',', ':')))


if __name__ == '__main__':
    main()
