"""Read the review UI's archive and optionally run one in-process illustration."""
import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

DEV = Path(__file__).resolve().parents[3]
APP = DEV / 'apps/illustration-review'
RUNTIME = DEV / '.runtime/illustration-review'
CANDIDATE = DEV / '.runtime/review-refresh-31/candidate-final'
sys.path.insert(0, str(APP))
PRODUCTION = DEV / '.runtime/codex-cutover-20261212'


def online(pin, path, fields=None):
    import httpx
    url = 'http://127.0.0.1:5173' + path
    try:
        with httpx.Client(trust_env=False, timeout=300) as client:
            response = client.get(url) if fields is None else client.post(url, json=fields)
            if response.headers.get('x-product-edition') != pin['sha256']:
                raise ValueError('正式服务未开放或版本已切换。请重新核实活动版本。')
            response.raise_for_status()
            return response.json()
    except httpx.HTTPError as exc:
        raise ValueError(f'正式服务读取失败，未回退到开发试算。{exc}') from exc


def production():
    pin = json.loads((PRODUCTION / 'active.json').read_bytes())
    root = (PRODUCTION / pin['release']).resolve()
    if root.parent != PRODUCTION or sha256((root / 'seal.json').read_bytes()).hexdigest() != pin['sha256']:
        raise ValueError('正式指针与封装不一致。')
    if not (PRODUCTION / ('accepted-' + pin['sha256'])).is_file():
        raise ValueError('当前封装尚未开放。')
    health = online(pin, '/health')
    if not health.get('read_only') or health['edition'] != pin['sha256'] or health['status'] != 'ok':
        raise ValueError('正式服务未就绪。')
    return pin, root


def inventory(cases):
    tables = [table for case in cases for table in case['tables']]
    first = [case['tables'][0] for case in cases if case['tables'] and case['tables'][0]['rows']]

    def gaps(table):
        return sum(bool(cell.get('gap')) for row in table['rows'] for cell in row['cells'])

    main = [gaps(table) for table in first]
    return dict(cases=len(cases), tables=len(tables),
                columns=sum(len(t['columns']) for t in tables), rows=sum(len(t['rows']) for t in tables),
                missing_first_tables=len(cases)-len(first), first_tables_without_gaps=main.count(0),
                first_table_gaps=sum(main), gaps=sum(map(gaps, tables)))


def gap_examples(cases):
    # Return a few starting coordinates rather than sending all affected years to the model.
    counts, first = Counter(), {}
    for number, case in enumerate(cases, 1):
        for index, table in enumerate(case['tables'], 1):
            for row in table['rows']:
                for column, cell in zip(table['columns'], row['cells'], strict=True):
                    if cell.get('gap'):
                        key = column['column_key'], str(cell.get('reason') or cell.get('status'))[:180]
                        counts[key] += 1
                        first.setdefault(key, dict(scenario=number, table=index, year=row['year']))
    return [dict(column=key[0], reason=key[1], count=n, first=first[key])
            for key, n in counts.most_common(3)]


def periods_for(rows, age, sex):
    """Keep each rate row intact so one plan cannot borrow another plan's periods."""
    choices = []
    for row in rows:
        axes = row['axes']
        if axes.get('sex') not in (None, sex):
            continue
        years = sorted(int(n) for n, ages in row['ages'].items() if age in ages)
        if not years:
            continue
        labels = ['一次性交清' if n == 0 else
                  f'交至18岁（{n}年）' if axes.get('payment_term_kind') == 'to_age18' else
                  f'{n}年交' for n in years]
        choices.append(dict(axes=axes, payment_periods=labels, native_payment_years=years))
    return dict(age=age, sex=sex, combinations=choices,
                status='rate_rows_found' if choices else 'no_registered_rate_row')


def current_rules(pid, age=None, sex=None, options=None):
    # Product-wide inventory only. Actual choices require matching age, sex and axes.
    from dividend_methods import describe
    from payment_options import for_product
    rows = for_product(pid) if options is None else options['paymentChoices']
    terms = sorted({int(n) for row in rows if row['axes'].get('payment_term_kind') != 'to_age18'
                    for n in row['ages']})
    periods = ['一次性交清' if n == 0 else f'{n}年交' for n in terms]
    if any(r['axes'].get('payment_term_kind') == 'to_age18' for r in rows):
        periods.append('交至18岁')
    policy = describe(pid) if options is None else options['dividendPolicy']
    result = dict(dividend_policy=None if not policy else dict(
        distribution=policy['distribution'], methods={m['id']:m['label'] for m in policy['methods']},
        default=policy['default'], default_source=policy.get('defaultSource', '试算初选'),
        document=policy['documentId'], page=policy['page'], default_page=policy.get('defaultPage')))
    if age is None:
        result['payment_periods_before_filtering'] = periods
    else:
        result['payment_by_rate_row'] = periods_for(rows, age, sex)
    return result


def review_connection():
    # Preserve the direct --trial entry. start-live.ps1 usually sets these in the child process.
    for container, mappings in [
        ('baoxian-tf03-verify-mysql-1', {'MYSQL_ROOT_PASSWORD':'ILLUSTRATION_REVIEW_MYSQL_PASSWORD'}),
        ('baoxian-tf03-verify-minio-1', {'MINIO_ROOT_USER':'ILLUSTRATION_REVIEW_MINIO_USER',
                                       'MINIO_ROOT_PASSWORD':'ILLUSTRATION_REVIEW_MINIO_PASSWORD'})]:
        if all(os.environ.get(k) for k in mappings.values()):
            continue
        try:
            spec = json.loads(subprocess.check_output(['docker', 'inspect', container], stderr=subprocess.PIPE))[0]
            values = dict(entry.split('=', 1) for entry in spec['Config']['Env'])
            for source, target in mappings.items():
                os.environ[target] = values[source]
        except (subprocess.CalledProcessError, OSError, KeyError):
            return False
    return True


def trial(pid, args, cases):
    if not args.pin:
        import live
        import refresh_cases
    if args.snapshot_root:
        if args.snapshot_root.resolve() == CANDIDATE.resolve():
            sys.path.insert(0, str(DEV / 'scripts/review_refresh'))
            from final_replay import install
            install()
        elif (args.snapshot_root / 'comparison.json').is_file():
            raise ValueError('试验中间快照需要对应展示逻辑。请用 --archive candidate 读取最终隔离候选。')
        refresh_cases.use_snapshots(args.snapshot_root)
    elif not args.pin and not args.preview and not review_connection():
        return dict(product=pid, status='blocked', reason='docker_inspect_unavailable',
                    hint=f'./apps/illustration-review/start-live.ps1 -InspectProduct {pid}',
                    business_entry_executed=False)
    if args.probe:
        rows = json.loads((CANDIDATE.parent / f'replay-final/inputs/{pid}.json').read_bytes())
        selected = [row['request'] for row in rows if row['id'] == args.probe]
        if len(selected) != 1:
            raise ValueError('无法唯一定位输入。可选编号有 ' + '、'.join(row['id'] for row in rows))
        fields = selected[0]
        origin = 'probe/' + args.probe
    elif args.request:
        fields = json.loads(args.request.read_text(encoding='utf-8-sig'))
        origin = 'request'
    else:
        i = args.scenario - 1
        fields = cases[i].get('trialInputs')
        origin = 'trialInputs'
        if not fields:
            if args.pin or args.preview:
                raise ValueError('当前存档无本次输入，请传 --request 指定完整条件。')
            fields = refresh_cases.request(pid, i)
            origin = 'reconstructed'
    if args.preview:
        result = args.preview.run_trial(pid, fields)
    else:
        result = online(args.pin, f'/api/trial/{pid}', fields) if args.pin else live.run_trial(pid, fields)
    case = result['case']
    # The four-document adapter exposes document sources in each case. Its
    # registration is stored alongside the sealed edition, not in trial JSON.
    if args.pin and 'trace' not in result:
        root = PRODUCTION / args.pin['release']
        seal = (root / 'seal.json').read_bytes()
        manifest = (root / 'manifest.json').read_bytes()
        if (sha256(seal).hexdigest() != args.pin['sha256']
                or sha256(manifest).hexdigest() != json.loads(seal)['manifest.json']):
            raise ValueError('当前试算对应的发布清单摘要不符。')
        entry = json.loads(manifest)['products'][str(pid)]
        if (entry.get('schema') != 'dividend-20261213-v1' or result.get('product_id') != pid
                or case.get('release_id') != entry['release']
                or {k:v['document_id'] for k,v in case['sources'].items()} != entry['ids']):
            raise ValueError('实际试算与四类原件登记不一致。')
        result.update(registration=entry['registration'], trace=dict(
            source='sealed_manifest', source_id=entry['source_id'], release=entry['release'],
            documents=entry['ids'], snapshot_sha256=entry['snapshot_sha256']))
    report = dict(product=pid, business_entry_executed=True, gap_examples=gap_examples([case]),
                source=('candidate' if args.snapshot_root and args.snapshot_root.resolve()==CANDIDATE.resolve()
                        else 'snapshot' if args.snapshot_root else 'review'), input_source=origin, conditions=fields,
                status=result.get('status'), issue=result.get('issue'), missing=result.get('missing'),
                guarantee=case.get('guarantee_status'), display=case.get('publication_status'),
                method=case.get('dividendMethod'), trace=result['trace'],
                release=result['trace']['release'], registration=result['registration'], **inventory([case]))
    if args.preview:
        report.update(source='intake', base=args.preview.spec['base']['release'])
        if pid == args.preview.pid:
            report['snapshot_sha256'] = args.preview.spec['snapshot_sha256']
    elif args.pin:
        report.update(source='production', edition=args.pin['sha256'])
    elif report['source'] == 'candidate':
        revision = json.loads((CANDIDATE / f'{pid}.json').read_bytes())
        report.update(version=revision['mode'], base_release=report.pop('release'),
                      base_registration=report.pop('registration'),
                      candidate_registration_sha256=revision['candidate_registration'])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', choices=('served', 'original', 'candidate', 'production', 'intake'), default='served',
                        help='Use the review UI archive, preserved input, isolated candidate, or live release')
    parser.add_argument('--intake-root', type=Path, help='Offline preview directory for --archive intake')
    parser.add_argument('--summary', action='store_true', help='Omit individual product rows')
    parser.add_argument('--product', type=int)
    parser.add_argument('--age', type=int, help='Issue age for the current rate-row inventory')
    parser.add_argument('--sex', choices=('male', 'female'), help='Sex used with --age and --product')
    parser.add_argument('--trial', type=int, help='Run one product using its saved request or --request')
    parser.add_argument('--snapshot-root', type=Path, help='Use an existing matching frozen edition for --trial')
    select = parser.add_mutually_exclusive_group()
    select.add_argument('--scenario', type=int, help='Archive scenario number, starting at 1')
    select.add_argument('--request', type=Path, help='Complete live.run_trial conditions, UTF-8 JSON')
    select.add_argument('--probe', help='Replay a named offline candidate input, e.g. registered-2')
    args = parser.parse_args()
    if args.age is not None or args.sex is not None:
        if args.age is None or args.age < 0 or args.sex is None or args.product is None or args.trial is not None:
            parser.error('Use --age (0 or greater) and --sex together with --product, without --trial')
    if args.probe is not None and (not args.probe or args.archive != 'candidate' or args.trial is None):
        parser.error('--probe requires --archive candidate --trial PRODUCT')
    if args.trial is None and (args.snapshot_root or args.request or args.scenario is not None):
        parser.error('--snapshot-root, --request and --scenario require --trial')
    if args.trial is not None and args.product not in (None, args.trial):
        parser.error('Select one product for inspection and trial')
    pid = args.product if args.product is not None else args.trial
    current = RUNTIME / 'review-current'
    data = current if args.archive == 'served' and (current / 'catalog.json').is_file() else RUNTIME / 'data'
    args.pin = None
    args.preview = None
    if args.archive == 'intake':
        if not args.intake_root or args.snapshot_root:
            parser.error('Use --intake-root alone with --archive intake.')
        from intake_preview import Preview
        args.preview = Preview(args.intake_root)
        data = args.preview.files / 'data'
    elif args.intake_root:
        parser.error('--intake-root requires --archive intake.')
    if args.archive == 'production':
        if args.snapshot_root:
            parser.error('正式服务不使用外部快照。')
        try:
            args.pin, root = production()
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        data = root / 'data'
    if args.archive == 'candidate':
        data = CANDIDATE / 'review-current'
        if args.snapshot_root and args.snapshot_root.resolve() != CANDIDATE.resolve():
            parser.error('The isolated candidate requires its own snapshot and display logic.')
        if args.trial is not None:
            args.snapshot_root = CANDIDATE
    if not (data / 'catalog.json').is_file():
        parser.error(f'No catalog at {data}. Check the review archive before counting products.')
    catalog = online(args.pin, '/data/catalog.json') if args.pin else json.loads((data / 'catalog.json').read_bytes())
    ids = sorted(row['id'] for row in catalog)
    if pid is not None and pid not in ids:
        parser.error(f'#{pid} is absent from {data.name}/catalog.json')
    rows = []
    for product in ids if pid is None else [pid]:
        item_path = args.preview.item_path(product) if args.preview else data / f'{product}.json'
        obj = (online(args.pin, f'/data/{product}.json') if args.pin
               else json.loads(item_path.read_bytes()))
        if obj['id'] != product:
            parser.error(f'Wrong product in {product}.json')
        cases = obj['scenarios']
        rows.append(dict(product=product, **inventory(cases)))
    output = dict(archive='candidate' if args.archive == 'candidate' else data.name,
                  directory_count=len(ids), selected_count=len(rows),
                  totals={k:sum(row[k] for row in rows) for k in inventory([])})
    if not args.summary:
        output['products'] = rows
    if args.pin:
        output.update(archive='production', pin=args.pin)
    if args.preview:
        output.update(archive='intake', new_product=args.preview.pid, base=args.preview.spec['base']['release'])
    if pid is not None:
        options = online(args.pin, f'/api/trial/{pid}/options') if args.pin else None
        output['current_rules'] = current_rules(pid, args.age, args.sex, options)
        if not args.summary:
            output['gap_examples'] = gap_examples(cases)
    elif not args.pin:
        from dividend_methods import describe
        policies = [policy for product in ids if (policy := describe(product))]
        output['current_rules'] = dict(dividend_products=len(policies),
                                       product_method_pairs=sum(len(p['methods']) for p in policies))
    if args.trial is not None:
        if args.scenario is None:
            args.scenario = 1
        if not args.request and not args.probe and not 1 <= args.scenario <= len(cases):
            parser.error(f'--scenario must be between 1 and {len(cases)}')
        try:
            output['trial'] = trial(pid, args, cases)
        except (ValueError, FileNotFoundError) as exc:
            parser.error(str(exc))
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
